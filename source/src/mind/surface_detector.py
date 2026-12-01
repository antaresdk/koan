from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import hashlib
import json


def _slug(value: str) -> str:
    safe = []
    for char in str(value or "").lower():
        if char.isalnum():
            safe.append(char)
        elif char in {"-", "_", "."}:
            safe.append(char)
        elif char in {"@", ":", "/", "\\", " "}:
            safe.append("_")
    return "".join(safe).strip("_")


def _flatten_markers(value: Any, *, limit: int = 12) -> tuple[str, ...]:
    markers: list[str] = []

    def _push(item: Any):
        if len(markers) >= limit:
            return
        if isinstance(item, str):
            text = item.strip()
            if text and text not in markers:
                markers.append(text)
            return
        if isinstance(item, Mapping):
            for sub_value in item.values():
                _push(sub_value)
            return
        if isinstance(item, Sequence) and not isinstance(item, (str, bytes, bytearray)):
            for sub_value in item:
                _push(sub_value)

    _push(value)
    return tuple(markers)


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _hash_ui_tree(payload: Any) -> str:
    """Стабильный SHA-1 хэш ui-tree payload (детерминирован, 16 hex chars)."""
    if not payload:
        return ""
    try:
        text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    except Exception:
        text = str(payload)
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:16]


@dataclass(slots=True, frozen=True)
class Surface:
    surface_id: str
    label: str
    kind: str
    confidence: float
    resource_id: int = 0
    resource_label: str = ""
    access_point_id: str = ""
    capability_id: str = ""
    session_hint: str = "unknown"
    page_hint: str = ""
    url: str = ""
    title: str = ""
    markers: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)

    def to_record(self) -> dict[str, Any]:
        return {
            "surface_id": self.surface_id,
            "label": self.label,
            "kind": self.kind,
            "confidence": self.confidence,
            "resource_id": self.resource_id,
            "resource_label": self.resource_label,
            "access_point_id": self.access_point_id,
            "capability_id": self.capability_id,
            "session_hint": self.session_hint,
            "page_hint": self.page_hint,
            "url": self.url,
            "title": self.title,
            "markers": list(self.markers),
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True, frozen=True)
class ObservationPacket:
    goal: str
    capability_id: str
    resource_id: int = 0
    resource_label: str = ""
    access_point_id: str = ""
    current_surface_guess: str = "unknown"
    session_hint: str = "unknown"
    url: str = ""
    title: str = ""
    page_hint: str = ""
    dom_excerpt: tuple[str, ...] = ()
    ui_excerpt: tuple[str, ...] = ()
    vision_excerpt: tuple[str, ...] = ()
    available_actions: tuple[str, ...] = ()
    request: str = ""
    action_blocked: bool = False
    blocker_kind: str = ""
    occlusion_score: float = 0.0
    modality_hint: str = ""
    dom_visual_conflict: bool = False
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)

    def to_record(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "capability_id": self.capability_id,
            "resource_id": self.resource_id,
            "resource_label": self.resource_label,
            "access_point_id": self.access_point_id,
            "current_surface_guess": self.current_surface_guess,
            "session_hint": self.session_hint,
            "url": self.url,
            "title": self.title,
            "page_hint": self.page_hint,
            "dom_excerpt": list(self.dom_excerpt),
            "ui_excerpt": list(self.ui_excerpt),
            "vision_excerpt": list(self.vision_excerpt),
            "available_actions": list(self.available_actions),
            "request": self.request,
            "action_blocked": self.action_blocked,
            "blocker_kind": self.blocker_kind,
            "occlusion_score": self.occlusion_score,
            "modality_hint": self.modality_hint,
            "dom_visual_conflict": self.dom_visual_conflict,
            "metadata": dict(self.metadata),
        }


class SurfaceDetector:
    """Infer a stable surface label from a resource result packet."""

    def detect_device_surface(self, *,
                              ui_tree: Any,
                              screenshot_path: str = "",
                              device_node_id: str = "",
                              package: str = "",
                              activity: str = "",
                              title: str = "",
                              anchors: Sequence[str] = (),
                              text_tokens: Sequence[str] = (),
                              visual_embedding_ref: str = "") -> dict[str, Any]:
        """RG-4: классифицирует device-наблюдение в (surface_kind, fingerprint).

        Возвращает dict с полями:
          - surface_kind: lock | launcher | app_main | app_inner | dialog | system_overlay
          - fingerprint: multichannel dict (см. surfaces.schema.fingerprint)
          - blocks_input_to: список node_id (для lockscreen — ['*'])
          - action_inventory: подсказки control_primitives для этой поверхности
          - belongs_to_node_id: device_node_id (входной аргумент, для удобства)

        Не пишет в БД. Это pure-функция; её звал surface_identity, снятый вместе
        со старым графом (ГР-13), и вызывающих в ядре у неё нет.
        """
        pkg_l = (package or "").lower()
        act_l = (activity or "").lower()
        anchors_l = tuple(str(a).lower() for a in anchors)

        is_lock = (
            "keyguard" in pkg_l or "keyguard" in act_l
            or any("keyguard" in a or "pin_pad" in a or "lock" in a for a in anchors_l)
        )
        is_launcher = (
            "launcher" in pkg_l or "launcher" in act_l or pkg_l.endswith(".launcher")
        )
        is_dialog = any("dialog" in a or "alert" in a for a in anchors_l)
        is_overlay = any("overlay" in a or "system_alert" in a for a in anchors_l)

        if is_lock:
            surface_kind = "lock"
            blocks_input_to = ["*"]
            action_inventory = ["unlock_swipe_pin", "unlock_biometric"]
        elif is_launcher:
            surface_kind = "launcher"
            blocks_input_to = []
            action_inventory = ["open_app", "open_settings"]
        elif is_overlay:
            surface_kind = "system_overlay"
            blocks_input_to = []
            action_inventory = ["dismiss_overlay"]
        elif is_dialog:
            surface_kind = "dialog"
            blocks_input_to = []
            action_inventory = ["dialog_confirm", "dialog_cancel"]
        elif package:
            surface_kind = "app_main"
            blocks_input_to = []
            action_inventory = []
        else:
            surface_kind = "app_inner"
            blocks_input_to = []
            action_inventory = []

        fingerprint = {
            "version": 1,
            "channels": {
                "package": package or "",
                "activity": activity or "",
                "title_pattern": title or "",
                "text_tokens": list(text_tokens),
                "anchors": list(anchors),
                "ui_tree_hash": _hash_ui_tree(ui_tree),
                "visual_embedding_ref": visual_embedding_ref or "",
                "action_inventory": list(action_inventory),
            },
        }
        return {
            "surface_kind": surface_kind,
            "fingerprint": fingerprint,
            "blocks_input_to": blocks_input_to,
            "action_inventory": action_inventory,
            "belongs_to_node_id": device_node_id,
            "screenshot_path": screenshot_path,
        }

    def detect(self, *, target: Mapping[str, Any], result: Any,
               capability_id: str = "",
               extra_signals: Mapping[str, Any] | None = None) -> Surface:
        resource = dict(target.get("resource") or {})
        access_point = dict(target.get("access_point") or {})
        content = dict(getattr(result, "content", {}) or {})
        raw_feed = dict(getattr(result, "raw_feed", {}) or {})
        page_info = dict(content.get("page_info") or {})
        signals = dict(extra_signals or {})
        status = getattr(getattr(result, "status", None), "value", "unknown")
        url = str(raw_feed.get("url") or target.get("url") or page_info.get("url") or "")
        title = str(
            raw_feed.get("title") or page_info.get("title") or content.get("title") or target.get("label") or ""
        )
        page_hint = str(
            content.get("page_hint") or page_info.get("observation_mode") or page_info.get("page_hint") or ""
        )
        markers = _flatten_markers((
            page_info,
            content.get("ui"),
            raw_feed,
            getattr(result, "screenshots", []),
            signals,
        ))
        session_hint = self._session_hint(status=status, page_hint=page_hint, markers=markers)
        kind, label, confidence, surface_metadata = self._classify_surface(
            status=status,
            page_hint=page_hint,
            title=title,
            markers=markers,
            session_hint=session_hint,
            extra_signals=signals,
        )

        resource_key = (
            _slug(str(resource.get("domain") or resource.get("label") or resource.get("id") or "resource"))
            or "resource"
        )
        access_point_id = str(access_point.get("access_point_id") or "")
        surface_id = f"{resource_key}:{label}"
        if access_point_id:
            surface_id = f"{surface_id}:{_slug(access_point_id)}"
        return Surface(
            surface_id=surface_id,
            label=label,
            kind=kind,
            confidence=confidence,
            resource_id=int(resource.get("id") or 0),
            resource_label=str(resource.get("label") or target.get("label") or ""),
            access_point_id=access_point_id,
            capability_id=capability_id,
            session_hint=session_hint,
            page_hint=page_hint,
            url=url,
            title=title,
            markers=markers,
            metadata={
                "status": status,
                "items_count": len(getattr(result, "items", []) or []),
                **surface_metadata,
            },
        )

    def build_observation_packet(self, *, goal: str, capability_id: str,
                                 target: Mapping[str, Any], result: Any,
                                 surface: Surface) -> ObservationPacket:
        resource = dict(target.get("resource") or {})
        content = dict(getattr(result, "content", {}) or {})
        page_info = dict(content.get("page_info") or {})
        ui_payload = content.get("ui") or {}
        dom_excerpt = _flatten_markers(
            (page_info.get("dom_markers"), page_info.get("locators"), page_info.get("selectors"))
        )
        ui_excerpt = _flatten_markers(ui_payload)
        vision_excerpt = _flatten_markers((page_info.get("vision_markers"), getattr(result, "vision_description", "")))
        available_actions = self._available_actions(surface, target=target)
        request = self._build_request(goal=goal, capability_id=capability_id, surface=surface)
        surface_meta = dict(surface.metadata or {})
        return ObservationPacket(
            goal=goal,
            capability_id=capability_id,
            resource_id=int(resource.get("id") or 0),
            resource_label=str(resource.get("label") or target.get("label") or ""),
            access_point_id=str((target.get("access_point") or {}).get("access_point_id") or ""),
            current_surface_guess=surface.label,
            session_hint=surface.session_hint,
            url=surface.url,
            title=surface.title,
            page_hint=surface.page_hint,
            dom_excerpt=dom_excerpt,
            ui_excerpt=ui_excerpt,
            vision_excerpt=vision_excerpt,
            available_actions=available_actions,
            request=request,
            action_blocked=bool(surface_meta.get("blocks_actions")),
            blocker_kind=str(surface_meta.get("blocker_kind") or ""),
            occlusion_score=_as_float(surface_meta.get("occlusion_score"), 0.0),
            modality_hint=str(surface_meta.get("modality") or ""),
            dom_visual_conflict=bool(surface_meta.get("dom_visual_conflict")),
            metadata={
                "surface_id": surface.surface_id,
                "surface_kind": surface.kind,
                "surface_confidence": surface.confidence,
                "blocked_surface_label": str(surface_meta.get("blocked_surface_label") or ""),
                "confidence_by_channel": dict(surface_meta.get("confidence_by_channel") or {}),
            },
        )

    def _session_hint(self, *, status: str, page_hint: str,
                      markers: Sequence[str]) -> str:
        text = " ".join(markers).lower()
        if status in {"available", "connected"}:
            return "logged_in"
        if status == "auth_required":
            if any(token in text for token in ("qr", "qr code", "qr-код")):
                return "needs_qr"
            if any(token in text for token in ("captcha", "recaptcha", "не робот")):
                return "blocked_captcha"
            if any(token in text for token in ("подтверд", "confirm", "device confirmation", "2fa", "totp")):
                return "needs_user_confirmation"
            return "logged_out"
        if status == "no_credentials":
            return "no_credentials"
        if status == "error":
            return "error"
        if "satellite" in page_hint and any(token in text for token in ("login", "sign in", "войти")):
            return "logged_out"
        return "unknown"

    def _classify_surface(self, *, status: str, page_hint: str, title: str,
                          markers: Sequence[str], session_hint: str,
                          extra_signals: Mapping[str, Any] | None = None) -> tuple[str, str, float, dict[str, Any]]:
        base_kind, base_label, base_confidence = self._classify_base_surface(
            status=status,
            page_hint=page_hint,
            title=title,
            markers=markers,
            session_hint=session_hint,
        )
        blocking = self._classify_blocking_surface(
            status=status,
            page_hint=page_hint,
            title=title,
            markers=markers,
            session_hint=session_hint,
            extra_signals=extra_signals,
            blocked_surface_label=base_label,
        )
        metadata = {
            "modality": str(
                (extra_signals or {}).get("modality_hint")
                or ("visual" if "satellite" in page_hint else "dom")
            ),
            "blocks_actions": False,
            "blocked_surface_label": "",
            "occlusion_score": _as_float((extra_signals or {}).get("occlusion_score"), 0.0),
            "confidence_by_channel": dict((extra_signals or {}).get("confidence_by_channel") or {}),
            "blocker_kind": str((extra_signals or {}).get("blocker_kind") or ""),
            "dom_visual_conflict": bool((extra_signals or {}).get("dom_visual_conflict")),
        }
        if blocking is not None:
            kind, label, confidence, blocking_meta = blocking
            metadata.update(blocking_meta)
            return kind, label, confidence, metadata
        return base_kind, base_label, base_confidence, metadata

    def _classify_base_surface(self, *, status: str, page_hint: str, title: str,
                               markers: Sequence[str], session_hint: str) -> tuple[str, str, float]:
        text = " ".join(markers).lower()
        title_norm = title.lower()
        if status == "error":
            return "error_page", "error_page", 0.98
        if session_hint in {"logged_out", "needs_qr", "blocked_captcha", "needs_user_confirmation"}:
            if session_hint == "needs_qr":
                return "login_surface", "login_qr", 0.93
            if session_hint == "blocked_captcha":
                return "login_surface", "login_captcha", 0.92
            if session_hint == "needs_user_confirmation":
                return "auth_challenge", "auth_challenge", 0.9
            return "login_surface", "login_form", 0.9
        if any(token in text for token in ("dialog", "modal", "role='dialog'", "sheet")):
            return "modal", "modal_dialog", 0.84
        if "satellite_snapshot" in page_hint:
            return "device_snapshot", "device_snapshot", 0.82
        if any(token in title_norm for token in ("dashboard", "inbox", "feed", "home", "chat")):
            return "workspace", "workspace", 0.88
        if status in {"available", "connected"}:
            return "workspace", "content_surface", 0.78
        return "unknown", "unknown", 0.5

    def _classify_blocking_surface(self, *, status: str, page_hint: str, title: str,
                                   markers: Sequence[str], session_hint: str,
                                   extra_signals: Mapping[str, Any] | None = None,
                                   blocked_surface_label: str = "") -> tuple[str, str, float, dict[str, Any]] | None:
        signals = dict(extra_signals or {})
        signal_markers = _flatten_markers((
            signals.get("blockers"),
            signals.get("signals"),
            signals.get("visual_blockers"),
            signals.get("overlay_tokens"),
            signals.get("screenshot_hints"),
            signals.get("vision_markers"),
            signals.get("ui_markers"),
        ))
        text = " ".join((*markers, *signal_markers, str(signals.get("blocker_kind") or ""), title, page_hint)).lower()
        blocker_kind = str(signals.get("blocker_kind") or "").strip().lower()
        occlusion_score = _as_float(signals.get("occlusion_score"), 0.0)
        blocks_actions = bool(
            signals.get("blocks_actions")
            or signals.get("effect_failure")
            or occlusion_score >= 0.6
        )
        dom_visual_conflict = bool(signals.get("dom_visual_conflict"))
        modality = str(signals.get("modality_hint") or ("visual" if signal_markers else "dom"))
        confidence_by_channel = dict(signals.get("confidence_by_channel") or {})
        blocked_label = str(
            signals.get("blocked_surface_label")
            or signals.get("blocked_underlying_surface")
            or blocked_surface_label
            or ""
        )

        if blocker_kind in {"transient_challenge", "security_challenge", "captcha_challenge"} or any(
            token in text
            for token in (
                "security challenge",
                "checking your browser",
                "verify you are human",
                "captcha challenge",
            )
        ):
            return (
                "transient_challenge",
                "transient_challenge",
                max(0.88, 0.55 + min(occlusion_score, 1.0) * 0.2),
                {
                    "modality": modality,
                    "blocks_actions": True,
                    "blocked_surface_label": blocked_label,
                    "occlusion_score": max(occlusion_score, 0.75),
                    "confidence_by_channel": confidence_by_channel,
                    "blocker_kind": blocker_kind or "security_challenge",
                    "dom_visual_conflict": dom_visual_conflict,
                },
            )

        inferred_blocker_kind = blocker_kind
        if not inferred_blocker_kind:
            if any(token in text for token in ("cookie consent", "cookie banner", "accept cookies")):
                inferred_blocker_kind = "cookie_consent"
            elif any(token in text for token in ("paywall", "subscribe to continue")):
                inferred_blocker_kind = "paywall"
            elif any(token in text for token in ("allow notifications", "enable notifications")):
                inferred_blocker_kind = "notification_prompt"
            elif any(token in text for token in ("age gate", "confirm your age")):
                inferred_blocker_kind = "age_gate"
            elif any(
                token in text
                for token in (
                    "antibot overlay",
                    "ddos-guard",
                    "are you human",
                    "modal",
                    "dialog",
                    "popup",
                )
            ):
                inferred_blocker_kind = "modal_dialog"

        if inferred_blocker_kind:
            return (
                "blocking_overlay",
                "blocking_overlay",
                max(0.86, 0.55 + min(occlusion_score, 1.0) * 0.25),
                {
                    "modality": modality,
                    "blocks_actions": True if blocks_actions or inferred_blocker_kind else False,
                    "blocked_surface_label": blocked_label,
                    "occlusion_score": max(occlusion_score, 0.65 if inferred_blocker_kind else 0.0),
                    "confidence_by_channel": confidence_by_channel,
                    "blocker_kind": inferred_blocker_kind,
                    "dom_visual_conflict": dom_visual_conflict,
                },
            )
        return None

    def _available_actions(self, surface: Surface, *, target: Mapping[str, Any]) -> tuple[str, ...]:
        actions: list[str] = []
        access_point = dict(target.get("access_point") or {})
        client = str(access_point.get("client") or "")
        transport = str(access_point.get("transport") or "")
        if transport == "web":
            actions.extend(["open_url", "check_session", "fetch_content"])
        if transport == "android_app" or client == "satellite_browser":
            actions.extend(["launch_app", "inspect_ui", "capture_screenshot"])
        if surface.kind == "login_surface":
            actions.append("login")
        if surface.kind == "blocking_overlay":
            actions.append("dismiss_overlay")
        if surface.kind == "transient_challenge":
            actions.append("switch_access_point")
        if surface.kind == "workspace":
            actions.append("read_items")
        seen: list[str] = []
        for action in actions:
            if action not in seen:
                seen.append(action)
        return tuple(seen)

    def _build_request(self, *, goal: str, capability_id: str, surface: Surface) -> str:
        if surface.kind == "unknown":
            return f"Identify the current surface and next step for {capability_id or goal}".strip()
        if surface.kind == "blocking_overlay":
            return (
                f"Confirm the blocking overlay and how to clear the blocker "
                f"for {capability_id or goal}"
            ).strip()
        if surface.kind == "transient_challenge":
            return (
                f"Confirm the transient challenge and the next recovery step "
                f"for {capability_id or goal}"
            ).strip()
        if surface.kind == "login_surface":
            return f"Confirm the login surface and sign-in method for {capability_id or goal}".strip()
        return f"Confirm surface '{surface.label}' for {capability_id or goal}".strip()
