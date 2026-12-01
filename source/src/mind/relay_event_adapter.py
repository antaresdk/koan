"""relay_event_adapter.py — события устройств от relay.

Принимает envelopes от relay (`unlock_succeeded`, `app_launched`,
`device_state_changed`, `power_button`, `auth_attempt`,
`keyguard_state_changed`): интернирует операцию устройства, обновляет
активность устройства и пишет подтверждённые исходы в журнал исходов.
`screen_changed` отклоняется до независимого распознавания.

Старый граф ресурсов адаптер больше не пишет (ГР-13): ни узлов приложений,
ни поверхностей экрана блокировки. Исход устройства привязан к записи
`satellite_device`, которую `relay_connect` заводит на каждый спутник.

API:
    handle_envelope(em, envelope, *, push_task=None) → AdapterResult
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional


# Опциональный callback push_task(kind, payload). Его звал только триггер
# сбора графа для нового устройства; сбор снят (ГР-13), и вызовов нет.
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


def handle_envelope(em: Any, envelope: Mapping[str, Any], *, domain_services=None,
                    push_task=None, invalidate_projection=None, graph_identity_registry=None) -> AdapterResult:
    """Apply a validated connector update and record confirmed device outcomes."""
    if not isinstance(envelope, Mapping):
        return AdapterResult(False, event_kind="", reason="non_mapping")
    payload = _data(envelope)
    kind = envelope.get("kind") or envelope.get("event_kind")
    enums = {"method": {"pin", "pattern", "biometric", "password", "unknown", ""},
             "edge": {"up", "down"}, "outcome": {"in_progress", "failed", "success"}}
    for name, values in enums.items():
        if name in payload and (type(payload[name]) is not str or payload[name] not in values):
            return AdapterResult(False, event_kind="", reason="invalid_connector_schema")
    import re
    for name in ("package", "activity"):
        if name in payload and (type(payload[name]) is not str or not re.fullmatch(r"[A-Za-z0-9_.:+/$-]{1,256}", payload[name])):
            return AdapterResult(False, event_kind="", reason="invalid_connector_schema")
    if "state" in payload:
        states = {"locked", "unlocked"} if kind == "keyguard_state_changed" else {"screen_on", "screen_off", "user_present"}
        if type(payload["state"]) is not str or payload["state"] not in states:
            return AdapterResult(False, event_kind="", reason="invalid_connector_schema")
    if "is_locked" in payload and type(payload["is_locked"]) is not bool:
        return AdapterResult(False, event_kind="", reason="invalid_connector_schema")
    if domain_services is not None and isinstance(envelope, Mapping):
        payload = _data(envelope)
        kind = envelope.get("kind") or envelope.get("event_kind")
        outcome = None
        if kind == "auth_attempt" and payload.get("outcome") in {"success", "failed"}:
            outcome = "authenticated" if payload["outcome"] == "success" else "authentication_failed"
        elif kind == "unlock_succeeded":
            outcome = "unlocked"
        elif kind == "keyguard_state_changed" and payload.get("state") in {"locked", "unlocked"}:
            outcome = payload["state"]
            if "is_locked" in payload and (type(payload["is_locked"]) is not bool or payload["is_locked"] != (outcome == "locked")):
                return AdapterResult(False, event_kind=str(kind), reason="inconsistent_keyguard_state")
        if outcome:
            entry_id = _satellite_entry_id(em, _device_node_id(envelope))
            if type(entry_id) is not int or not envelope.get("event_id") or type(envelope.get("observed_at")) not in {int, float}:
                return AdapterResult(False, event_kind=str(kind), reason="device_outcome_unavailable: missing_proof_identity")
            from domain_services import DeviceOutcome
            result = domain_services.record_device_outcome(DeviceOutcome(
                event_id=envelope["event_id"], device_entry_id=entry_id,
                observed_at=envelope["observed_at"], outcome=outcome,
                reason="unknown" if outcome == "authentication_failed" else "confirmed", actor="unknown"))
            if result.status == "duplicate":
                return AdapterResult(True, event_kind=str(kind), reason="device_outcome_duplicate")
            if result.status != "accepted":
                return AdapterResult(False, event_kind=str(kind), reason="device_outcome_" + result.status)
    return _apply_envelope(em, envelope, push_task=push_task,
        invalidate_projection=invalidate_projection, graph_identity_registry=graph_identity_registry)


def _apply_envelope(em: Any, envelope: Mapping[str, Any], *,
                    push_task: Optional[PushTaskFn] = None,
                    invalidate_projection: Optional[Callable[[str], None]] = None,
                    graph_identity_registry: Any = None
                    ) -> AdapterResult:
    """Обрабатывает один envelope от relay."""
    if not isinstance(envelope, Mapping):
        return AdapterResult(False, event_kind="", reason="non_mapping")
    kind = str(envelope.get("kind") or envelope.get("event_kind") or "")
    if not kind:
        return AdapterResult(False, event_kind="", reason="missing_kind")

    if kind == "screen_changed":
        return AdapterResult(False, event_kind=kind,
                             reason="unsupported_evidence: independent recognition required")

    payload = _data(envelope)
    device_node_id = _device_node_id(envelope)
    if not device_node_id:
        return AdapterResult(False, event_kind=kind,
                             reason="missing_device_node_id")

    if kind == "unlock_succeeded":
        return _handle_unlock_succeeded(em, kind, device_node_id,
                                        invalidate_projection=invalidate_projection,
                                        graph_identity_registry=graph_identity_registry)
    if kind == "app_launched":
        return _handle_app_launched(em, kind, device_node_id, payload,
                                    invalidate_projection=invalidate_projection,
                                    graph_identity_registry=graph_identity_registry)
    if kind == "device_state_changed":
        return _handle_device_state_changed(em, kind, device_node_id, payload,
                                            invalidate_projection=invalidate_projection,
                                            graph_identity_registry=graph_identity_registry)
    if kind == "power_button":
        return _handle_power_button(em, kind, device_node_id, payload,
                                    invalidate_projection=invalidate_projection,
                                    graph_identity_registry=graph_identity_registry)
    if kind == "auth_attempt":
        return _handle_auth_attempt(em, kind, device_node_id, payload,
                                    invalidate_projection=invalidate_projection,
                                    graph_identity_registry=graph_identity_registry)
    if kind == "keyguard_state_changed":
        return _handle_keyguard_state_changed(em, kind, device_node_id, payload,
                                              invalidate_projection=invalidate_projection,
                                              graph_identity_registry=graph_identity_registry)
    return AdapterResult(False, event_kind=kind, reason="unsupported_kind")




def _handle_unlock_succeeded(em: Any, kind: str, device_node_id: str, *,
                             invalidate_projection: Optional[Callable[[str], None]],
                             graph_identity_registry: Any = None
                             ) -> AdapterResult:
    """Unlock done: invalidate the projection and intern the operation."""
    actions: List[str] = []
    if invalidate_projection:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass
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
                         graph_identity_registry: Any = None
                         ) -> AdapterResult:
    package = str(payload.get("package") or "")
    if not package:
        return AdapterResult(False, event_kind=kind, reason="missing_package")
    actions: List[str] = []
    if invalidate_projection:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass
    signature = _intern_event_node(graph_identity_registry,
                                   "app_launched", device_node_id, package)
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


_VALID_DEVICE_STATES = {"user_present", "screen_on", "screen_off"}


def _handle_device_state_changed(em: Any, kind: str, device_node_id: str,
                                 payload: Mapping[str, Any], *,
                                 invalidate_projection: Optional[Callable[[str], None]],
                                 graph_identity_registry: Any = None
                                 ) -> AdapterResult:
    """Handle ACTION_USER_PRESENT / SCREEN_ON / SCREEN_OFF broadcasts.

    Updates the device entity's `last_state` / `last_state_at` / `is_locked`
    so background loops can react instantly without polling.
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
    if invalidate_projection:
        try:
            invalidate_projection(device_node_id)
            actions.append("invalidate_projection")
        except Exception:
            pass
    signature = _intern_event_node(graph_identity_registry,
                                   "device_state_changed", device_node_id,
                                   state)
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")
    _sync_device_activity(em, device_node_id, state, payload)
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


# ── Slice C: power_button / auth_attempt / keyguard_state_changed ──────────


_VALID_AUTH_OUTCOMES = {"in_progress", "failed", "success"}
_VALID_KEYGUARD_STATES = {"locked", "unlocked"}


def _handle_power_button(em: Any, kind: str, device_node_id: str,
                         payload: Mapping[str, Any], *,
                         invalidate_projection: Optional[Callable[[str], None]],
                         graph_identity_registry: Any = None
                         ) -> AdapterResult:
    """User pressed the physical power button.

    Carries optional ``edge`` ∈ {"down", "up"}. Edge defaults to ``"down"``
    when missing. Pure signal — does not mutate device entity state, only
    interns the explicit device operation identity. Subsequent
    ``device_state_changed`` envelopes carry the actual state transition.
    """
    edge = str(payload.get("edge") or "down").strip().lower() or "down"
    actions: List[str] = []
    signature = _intern_event_node(graph_identity_registry,
                                   "power_button", device_node_id, edge)
    if signature:
        actions.append("identity_interned")
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


def _handle_auth_attempt(em: Any, kind: str, device_node_id: str,
                         payload: Mapping[str, Any], *,
                         invalidate_projection: Optional[Callable[[str], None]],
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
    signature = _intern_event_node(graph_identity_registry,
                                   "keyguard_state_changed",
                                   device_node_id, state)
    if signature:
        actions.append("identity_interned")
        if _stamp_device_signature(em, device_node_id, signature):
            actions.append("signature_stamped")
    _sync_device_activity(em, device_node_id, "keyguard_state_changed", payload)
    return AdapterResult(success=True, event_kind=kind,
                         actions=tuple(actions), reason="ok")


def _sync_device_activity(
    em: Any,
    device_node_id: str,
    kind: str,
    payload: Mapping[str, Any] | None = None,
) -> None:
    try:
        from device_activity import update_from_signal
        update_from_signal(em, device_node_id, kind, payload)
    except Exception:
        pass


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


def _utc_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(tz=timezone.utc).isoformat()


def _satellite_entry_id(em: Any, device_node_id: str) -> Optional[int]:
    """Entry of the paired satellite behind a relay device, or None.

    `relay_connect` keeps the relay id of every paired satellite in
    `satellite_device.relay_device_id`; a device outcome names that entry.
    """
    key = device_node_id[len("device:"):] if device_node_id.startswith("device:") else device_node_id
    key = key.strip().lower()
    if not key:
        return None
    for item in _safe_list(em, "satellite_device"):
        data = item.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                continue
        if not isinstance(data, dict):
            continue
        if str(data.get("relay_device_id") or "").strip().lower() == key:
            entry_id = item.get("id") or item.get("entry_id")
            return entry_id if type(entry_id) is int else None
    return None


__all__ = ["AdapterResult", "PushTaskFn", "handle_envelope"]
