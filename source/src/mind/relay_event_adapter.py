"""relay_event_adapter.py — RG-7 event-driven discovery adapter.

Принимает envelopes от relay (`screen_changed`, `unlock_succeeded`,
`app_launched`) и преобразует в graph mutations:
    - screen_changed → ensure_device_surface() + current active surface + invalidate projection
  - unlock_succeeded → mark lockscreen surface as inactive (хотя бы временно)
  - app_launched → ensure resource_node(application) + parent edge

Это thin адаптер: реальный matching/reconciliation делегируется
surface_identity и существующему collector_adapter pipeline.

API:
    handle_envelope(em, envelope, *, push_task=None) → AdapterResult
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional


# Опциональный callback: push_task("describe_screen", payload) — для
# создания resource_graph_task если surface новая.
PushTaskFn = Callable[[str, Mapping[str, Any]], None]


@dataclass(frozen=True, slots=True)
class AdapterResult:
    success: bool
    event_kind: str
    surface_id: str = ""
    created: bool = False
    actions: tuple = ()
    reason: str = ""


def _data(envelope: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(envelope, Mapping):
        return {}
    payload = envelope.get("payload")
    if isinstance(payload, Mapping):
        return dict(payload)
    return dict(envelope)


def _device_node_id(envelope: Mapping[str, Any]) -> str:
    payload = _data(envelope)
    for key in ("device_node_id", "device_id"):
        v = payload.get(key) or envelope.get(key)
        if v:
            v = str(v)
            return v if v.startswith("device:") else f"device:{v}"
    return ""


def _emit_signal(signal_window: Any, event_type: str, device_node_id: str,
                 extra: Mapping[str, Any]) -> bool:
    """Tolerant write to live SignalWindow.

    Уrapping всё в kind="external_signal" с payload.event_type=<sub_kind>,
    чтобы соответствовать LIVE_SIGNAL_KINDS whitelist. Любая ошибка
    проглатывается — write никогда не должен ронять hot-path event handler.
    """
    if signal_window is None or not hasattr(signal_window, "write"):
        return False
    try:
        payload: Dict[str, Any] = {
            "event_type": event_type,
            "modality": "relay",
            "source": "satellite_relay",
            "device_node_id": device_node_id,
        }
        for k, v in (extra or {}).items():
            if v is None:
                continue
            if k in payload:
                continue
            payload[k] = v
        signal_window.write(
            kind="external_signal",
            ts=time.time(),
            source_device_id=device_node_id or "satellite_relay",
            payload=payload,
            provenance={"relay_kind": "rg7_event_adapter",
                        "event_type": event_type},
        )
        return True
    except Exception:
        return False


def _intern_event_node(registry: Any, event_type: str, device_node_id: str,
                       discriminator: str) -> str:
    """Tolerant wrapper around GraphIdentityRegistry.register().

    Использует kind='koan_operation' (общий catch-all из GRAPH_NODE_KINDS,
    нет нужды расширять whitelist). operation_id строится детерминистически
    из (event_type, device_node_id, discriminator), так что одно и то же
    событие интернится в одну и ту же signature.

    Возвращает строковую signature (`kind:digest`) или "" при отсутствии
    реестра / ошибке.
    """
    if registry is None or not hasattr(registry, "register"):
        return ""
    parts = [str(event_type or ""), str(device_node_id or ""),
             str(discriminator or "")]
    operation_id = "device_event|" + "|".join(p for p in parts if p)
    try:
        node = registry.register(
            "koan_operation",
            operation_id=operation_id,
            attributes={
                "event_type": event_type,
                "device_node_id": device_node_id,
                "discriminator": discriminator,
                "source": "relay_event_adapter",
            },
        )
        return node.id.as_str()
    except Exception:
        return ""


def _stamp_device_signature(em: Any, device_node_id: str,
                            signature: str) -> bool:
    """Запишет graph_signature в data соответствующего device-entity."""
    if not signature or em is None:
        return False
    try:
        for dev in _safe_list(em, "devices"):
            d = dev.get("data") or {}
            if not isinstance(d, dict):
                continue
            node_id = str(d.get("node_id") or d.get("device_node_id") or "")
            if node_id != device_node_id:
                continue
            eid = dev.get("id") or dev.get("entry_id")
            if eid is None:
                return False
            new_data = dict(d)
            new_data["graph_signature"] = signature
            try:
                em.update_entry("devices", eid, data=new_data)
                return True
            except Exception:
                return False
    except Exception:
        return False
    return False


def handle_envelope(em: Any, envelope: Mapping[str, Any], *,
                    push_task: Optional[PushTaskFn] = None,
                    invalidate_projection: Optional[Callable[[str], None]] = None,
                    signal_window: Any = None,
                    graph_identity_registry: Any = None
                    ) -> AdapterResult:
    """Обрабатывает один envelope от relay."""
    if not isinstance(envelope, Mapping):
        return AdapterResult(False, event_kind="", reason="non_mapping")
    kind = str(envelope.get("kind") or envelope.get("event_kind") or "")
    if not kind:
        return AdapterResult(False, event_kind="", reason="missing_kind")

    payload = _data(envelope)
    device_node_id = _device_node_id(envelope)
    if not device_node_id:
        return AdapterResult(False, event_kind=kind,
                             reason="missing_device_node_id")

    if kind == "screen_changed":
        return _handle_screen_changed(em, kind, device_node_id, payload,
                                      push_task=push_task,
                                      invalidate_projection=invalidate_projection,
                                      signal_window=signal_window,
                                      graph_identity_registry=graph_identity_registry)
    if kind == "unlock_succeeded":
        return _handle_unlock_succeeded(em, kind, device_node_id,
                                        invalidate_projection=invalidate_projection,
                                        signal_window=signal_window,
                                        graph_identity_registry=graph_identity_registry)
    if kind == "app_launched":
        return _handle_app_launched(em, kind, device_node_id, payload,
                                    invalidate_projection=invalidate_projection,
                                    signal_window=signal_window,
                                    graph_identity_registry=graph_identity_registry)
    if kind == "device_state_changed":
        return _handle_device_state_changed(em, kind, device_node_id, payload,
                                            invalidate_projection=invalidate_projection,
                                            signal_window=signal_window,
                                            graph_identity_registry=graph_identity_registry)
    if kind == "power_button":
        return _handle_power_button(em, kind, device_node_id, payload,
                                    invalidate_projection=invalidate_projection,
                                    signal_window=signal_window,
                                    graph_identity_registry=graph_identity_registry)
    if kind == "auth_attempt":
        return _handle_auth_attempt(em, kind, device_node_id, payload,
                                    invalidate_projection=invalidate_projection,
                                    signal_window=signal_window,
                                    graph_identity_registry=graph_identity_registry)
    if kind == "keyguard_state_changed":
        return _handle_keyguard_state_changed(em, kind, device_node_id, payload,
                                              invalidate_projection=invalidate_projection,
                                              signal_window=signal_window,
                                              graph_identity_registry=graph_identity_registry)
    return AdapterResult(False, event_kind=kind, reason="unsupported_kind")


def _handle_screen_changed(em: Any, kind: str, device_node_id: str,
                           payload: Mapping[str, Any], *,
                           push_task: Optional[PushTaskFn],
                           invalidate_projection: Optional[Callable[[str], None]],
                           signal_window: Any = None,
                           graph_identity_registry: Any = None
                           ) -> AdapterResult:
    package = str(payload.get("package") or "")
    activity = str(payload.get("activity") or "")
    sig_hint = str(payload.get("sig_hint") or activity or package or "")
    surface_kind = str(payload.get("surface_kind") or "app_main")
    incoming_fingerprint = payload.get("fingerprint")
    fingerprint = dict(incoming_fingerprint) if isinstance(incoming_fingerprint, Mapping) else {}
    channels = dict(fingerprint.get("channels") or {})
    channels.setdefault("package", package)
    channels.setdefault("activity", activity)
    channels.setdefault("title_pattern", payload.get("title") or "")
    screenshot_path = str(
        payload.get("screenshot_path")
        or payload.get("path")
        or channels.get("screenshot_path")
        or ""
    )
    if screenshot_path:
        channels["screenshot_path"] = screenshot_path
    fingerprint["version"] = fingerprint.get("version") or "1"
    fingerprint["channels"] = channels
    try:
        from surface_identity import ensure_device_surface
    except Exception:
        return AdapterResult(False, event_kind=kind,
                             reason="surface_identity_unavailable")
    actions: List[str] = []
    pre_count = _count_surfaces(em)
    try:
        sid = ensure_device_surface(
            em, belongs_to_node_id=device_node_id,
            surface_kind=surface_kind,
            discriminator=sig_hint,
            fingerprint=fingerprint,
            reference_screenshot=screenshot_path,
        )
    except Exception as exc:
        return AdapterResult(False, event_kind=kind,
                             reason=f"ensure_surface_failed:{exc!s}")
    post_count = _count_surfaces(em)
    created = post_count > pre_count
    actions.append("ensure_surface")

    # Event-driven path owns current/active surface for the device.
    _mark_current_surface(em, device_node_id, sid)
    actions.append("touch_last_verified")
    actions.append("set_current_surface")

    if invalidate_projection:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass

    if _emit_signal(signal_window, "screen_changed", device_node_id, {
        "surface_id": sid,
        "surface_kind": surface_kind,
        "package": package,
        "activity": activity,
        "created": created,
    }):
        actions.append("signal_emitted")

    discriminator = sig_hint or activity or package
    signature = _intern_event_node(graph_identity_registry,
                                   "screen_changed", device_node_id,
                                   discriminator)
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")

    if created and push_task:
        try:
            push_task("describe_screen", {
                "device_node_id": device_node_id,
                "surface_id": sid, "surface_kind": surface_kind,
                "fingerprint": fingerprint,
            })
            actions.append("queue_describe_screen")
        except Exception:
            pass

    return AdapterResult(success=True, event_kind=kind, surface_id=sid,
                         created=created, actions=tuple(actions),
                         reason="ok")


def _handle_unlock_succeeded(em: Any, kind: str, device_node_id: str, *,
                             invalidate_projection: Optional[Callable[[str], None]],
                             signal_window: Any = None,
                             graph_identity_registry: Any = None
                             ) -> AdapterResult:
    """Mark lockscreen surface as inactive (temporary), invalidate projection."""
    surfaces = _safe_list(em, "surfaces")
    actions: List[str] = []
    for s in surfaces:
        d = s.get("data") or {}
        if not isinstance(d, dict):
            continue
        if str(d.get("belongs_to_node_id") or "") != device_node_id:
            continue
        if d.get("surface_kind") != "lock":
            continue
        eid = s.get("id") or s.get("entry_id")
        if eid is None:
            continue
        new_data = dict(d)
        new_data["status"] = "inactive_after_unlock"
        new_data["last_seen"] = _utc_iso()
        try:
            em.update_entry("surfaces", eid, data=new_data)
            actions.append("mark_lock_inactive")
        except Exception:
            pass
    if invalidate_projection:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass
    if _emit_signal(signal_window, "unlock_succeeded", device_node_id, {}):
        actions.append("signal_emitted")
    signature = _intern_event_node(graph_identity_registry,
                                   "unlock_succeeded", device_node_id, "")
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


def _handle_app_launched(em: Any, kind: str, device_node_id: str,
                         payload: Mapping[str, Any], *,
                         invalidate_projection: Optional[Callable[[str], None]],
                         signal_window: Any = None,
                         graph_identity_registry: Any = None
                         ) -> AdapterResult:
    package = str(payload.get("package") or "")
    if not package:
        return AdapterResult(False, event_kind=kind, reason="missing_package")
    actions: List[str] = []
    try:
        from resource_identity import ensure_application_node
        node_id = ensure_application_node(
            em, package_or_exe=package, device_node_id=device_node_id,
        )
        actions.append("ensure_application_node")
    except Exception as exc:
        return AdapterResult(False, event_kind=kind,
                             reason=f"ensure_app_failed:{exc!s}")
    if invalidate_projection:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass
    if _emit_signal(signal_window, "app_launched", device_node_id, {
        "package": package,
        "node_id": node_id,
    }):
        actions.append("signal_emitted")
    signature = _intern_event_node(graph_identity_registry,
                                   "app_launched", device_node_id, package)
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")
    return AdapterResult(success=True, event_kind=kind, surface_id=node_id,
                         actions=tuple(actions), reason="ok")


_VALID_DEVICE_STATES = {"user_present", "screen_on", "screen_off"}


def _handle_device_state_changed(em: Any, kind: str, device_node_id: str,
                                 payload: Mapping[str, Any], *,
                                 invalidate_projection: Optional[Callable[[str], None]],
                                 signal_window: Any = None,
                                 graph_identity_registry: Any = None
                                 ) -> AdapterResult:
    """Handle ACTION_USER_PRESENT / SCREEN_ON / SCREEN_OFF broadcasts.

    Updates the device entity's `last_state` / `last_state_at` / `is_locked`
    so background loops can react instantly without polling. On
    `user_present` we additionally invalidate cached lock-screen surfaces
    (same effect as an unlock_succeeded envelope) — a USER_PRESENT
    broadcast is the canonical "unlock done" signal on Android.
    """
    state = str(payload.get("state") or "").strip()
    if state not in _VALID_DEVICE_STATES:
        return AdapterResult(False, event_kind=kind,
                             reason=f"unknown_state:{state or '<empty>'}")
    is_locked = bool(payload.get("is_locked", False))
    actions: List[str] = []
    # Update the device entity.
    try:
        devices = _safe_list(em, "devices")
        for dev in devices:
            d = dev.get("data") or {}
            if not isinstance(d, dict):
                continue
            node_id = str(d.get("node_id") or d.get("device_node_id") or "")
            if node_id != device_node_id:
                continue
            eid = dev.get("id") or dev.get("entry_id")
            if eid is None:
                continue
            new_data = dict(d)
            new_data["last_state"] = state
            new_data["last_state_at"] = _utc_iso()
            new_data["is_locked"] = is_locked
            try:
                em.update_entry("devices", eid, data=new_data)
                actions.append("update_device_state")
            except Exception:
                pass
            break
    except Exception:
        pass
    # USER_PRESENT === unlock done → mark lock surfaces inactive.
    if state == "user_present":
        for s in _safe_list(em, "surfaces"):
            d = s.get("data") or {}
            if not isinstance(d, dict):
                continue
            if str(d.get("belongs_to_node_id") or "") != device_node_id:
                continue
            if d.get("surface_kind") != "lock":
                continue
            eid = s.get("id") or s.get("entry_id")
            if eid is None:
                continue
            new_data = dict(d)
            new_data["status"] = "inactive_after_unlock"
            new_data["last_seen"] = _utc_iso()
            try:
                em.update_entry("surfaces", eid, data=new_data)
                actions.append("mark_lock_inactive")
            except Exception:
                pass
    if invalidate_projection:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass
    if _emit_signal(signal_window, "device_state_changed", device_node_id, {
        "state": state,
        "is_locked": is_locked,
    }):
        actions.append("signal_emitted")
    signature = _intern_event_node(graph_identity_registry,
                                   "device_state_changed", device_node_id,
                                   state)
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


# ── Slice C: power_button / auth_attempt / keyguard_state_changed ──────────


_VALID_AUTH_OUTCOMES = {"in_progress", "failed", "success"}
_VALID_KEYGUARD_STATES = {"locked", "unlocked"}


def _handle_power_button(em: Any, kind: str, device_node_id: str,
                         payload: Mapping[str, Any], *,
                         invalidate_projection: Optional[Callable[[str], None]],
                         signal_window: Any = None,
                         graph_identity_registry: Any = None
                         ) -> AdapterResult:
    """User pressed the physical power button.

    Carries optional ``edge`` ∈ {"down", "up"}. Edge defaults to ``"down"``
    when missing. Pure signal — does not mutate device entity state, only
    emits a signal_window event and interns identity. Subsequent
    ``device_state_changed`` envelopes carry the actual state transition.
    """
    edge = str(payload.get("edge") or "down").strip().lower() or "down"
    actions: List[str] = []
    if _emit_signal(signal_window, "power_button", device_node_id,
                    {"edge": edge}):
        actions.append("signal_emitted")
    signature = _intern_event_node(graph_identity_registry,
                                   "power_button", device_node_id, edge)
    if signature:
        actions.append("identity_interned")
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


def _handle_auth_attempt(em: Any, kind: str, device_node_id: str,
                         payload: Mapping[str, Any], *,
                         invalidate_projection: Optional[Callable[[str], None]],
                         signal_window: Any = None,
                         graph_identity_registry: Any = None
                         ) -> AdapterResult:
    """Authentication attempt against the device keyguard.

    ``outcome`` ∈ {"in_progress", "failed", "success"}. Optional ``method``
    (pin/pattern/biometric). Increments device-level ``auth_attempts``
    counter on ``failed``; on ``success`` resets it.
    """
    outcome = str(payload.get("outcome") or "").strip().lower()
    if outcome not in _VALID_AUTH_OUTCOMES:
        return AdapterResult(False, event_kind=kind,
                             reason=f"unknown_outcome:{outcome or '<empty>'}")
    method = str(payload.get("method") or "").strip()
    actions: List[str] = []

    # Update device entity counter (best-effort).
    try:
        for dev in _safe_list(em, "devices"):
            d = dev.get("data") or {}
            if not isinstance(d, dict):
                continue
            node_id = str(d.get("node_id") or d.get("device_node_id") or "")
            if node_id != device_node_id:
                continue
            eid = dev.get("id") or dev.get("entry_id")
            if eid is None:
                continue
            new_data = dict(d)
            prev = int(new_data.get("auth_attempts") or 0)
            if outcome == "failed":
                new_data["auth_attempts"] = prev + 1
                new_data["last_auth_failure_at"] = _utc_iso()
            elif outcome == "success":
                new_data["auth_attempts"] = 0
                new_data["last_auth_success_at"] = _utc_iso()
            else:  # in_progress
                new_data["last_auth_in_progress_at"] = _utc_iso()
            try:
                em.update_entry("devices", eid, data=new_data)
                actions.append("update_auth_counters")
            except Exception:
                pass
            break
    except Exception:
        pass

    extra: Dict[str, Any] = {"outcome": outcome}
    if method:
        extra["method"] = method
    if _emit_signal(signal_window, "auth_attempt", device_node_id, extra):
        actions.append("signal_emitted")
    discriminator = f"{outcome}|{method}" if method else outcome
    signature = _intern_event_node(graph_identity_registry,
                                   "auth_attempt", device_node_id,
                                   discriminator)
    if signature:
        actions.append("identity_interned")
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


def _handle_keyguard_state_changed(em: Any, kind: str, device_node_id: str,
                                   payload: Mapping[str, Any], *,
                                   invalidate_projection: Optional[Callable[[str], None]],
                                   signal_window: Any = None,
                                   graph_identity_registry: Any = None
                                   ) -> AdapterResult:
    """Keyguard locked/unlocked transition (typically from polling)."""
    state = str(payload.get("state") or "").strip().lower()
    if state not in _VALID_KEYGUARD_STATES:
        return AdapterResult(False, event_kind=kind,
                             reason=f"unknown_keyguard_state:{state or '<empty>'}")
    is_locked = state == "locked"
    actions: List[str] = []
    # Update device.is_locked; do not touch last_state (that belongs to
    # device_state_changed semantics).
    try:
        for dev in _safe_list(em, "devices"):
            d = dev.get("data") or {}
            if not isinstance(d, dict):
                continue
            node_id = str(d.get("node_id") or d.get("device_node_id") or "")
            if node_id != device_node_id:
                continue
            eid = dev.get("id") or dev.get("entry_id")
            if eid is None:
                continue
            new_data = dict(d)
            new_data["is_locked"] = is_locked
            new_data["last_keyguard_at"] = _utc_iso()
            try:
                em.update_entry("devices", eid, data=new_data)
                actions.append("update_keyguard_state")
            except Exception:
                pass
            break
    except Exception:
        pass
    if invalidate_projection and not is_locked:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass
    if _emit_signal(signal_window, "keyguard_state_changed", device_node_id,
                    {"state": state, "is_locked": is_locked}):
        actions.append("signal_emitted")
    signature = _intern_event_node(graph_identity_registry,
                                   "keyguard_state_changed",
                                   device_node_id, state)
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


# ── helpers ─────────────────────────────────────────────────────────────────

def _safe_list(em: Any, type_id: str) -> List[Dict[str, Any]]:
    if em is None or not hasattr(em, "list_entries"):
        return []
    try:
        result = em.list_entries(type_id, fields=["*"])
    except TypeError:
        try:
            result = em.list_entries(type_id)
        except Exception:
            return []
    except Exception:
        return []
    if not isinstance(result, dict):
        return []
    return [i for i in result.get("items") or [] if isinstance(i, dict)]


def _count_surfaces(em: Any) -> int:
    return len(_safe_list(em, "surfaces"))


def _utc_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(tz=timezone.utc).isoformat()


def _touch_surface(em: Any, surface_id: str) -> None:
    if not surface_id:
        return
    items = _safe_list(em, "surfaces")
    for item in items:
        d = item.get("data") or {}
        if not isinstance(d, dict):
            continue
        if str(d.get("surface_id") or "") != surface_id:
            continue
        eid = item.get("id") or item.get("entry_id")
        if eid is None:
            return
        new_data = dict(d)
        now = _utc_iso()
        new_data["last_verified_at"] = now
        new_data["last_seen"] = now
        new_data["lifecycle_state"] = "fresh"
        try:
            em.update_entry("surfaces", eid, data=new_data)
        except Exception:
            pass
        return


def _mark_current_surface(em: Any, device_node_id: str, surface_id: str) -> None:
    if not device_node_id or not surface_id:
        return
    now = _utc_iso()
    for item in _safe_list(em, "surfaces"):
        data = item.get("data") or {}
        if not isinstance(data, dict):
            continue
        if str(data.get("belongs_to_node_id") or "") != device_node_id:
            continue
        sid = str(data.get("surface_id") or "")
        if not sid:
            continue
        new_data = dict(data)
        changed = False
        if sid == surface_id:
            if new_data.get("status") != "active":
                new_data["status"] = "active"
                changed = True
            if new_data.get("last_verified_at") != now:
                new_data["last_verified_at"] = now
                changed = True
            if new_data.get("last_seen") != now:
                new_data["last_seen"] = now
                changed = True
            if new_data.get("lifecycle_state") != "fresh":
                new_data["lifecycle_state"] = "fresh"
                changed = True
        elif new_data.get("status") == "active":
            new_data["status"] = "inactive"
            changed = True
        if not changed:
            continue
        eid = item.get("id") or item.get("entry_id")
        if eid is None:
            continue
        try:
            em.update_entry("surfaces", eid, data=new_data)
        except Exception:
            pass


__all__ = ["AdapterResult", "PushTaskFn", "handle_envelope"]
