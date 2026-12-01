"""Классифицирует ошибки доставки и управляет circuit breaker по каналам.
Модуль сопоставляет текст ошибок с категориями `FAILURE_REASONS` и формирует структурированные failure-объекты.
Класс `DeliveryCircuitBreaker` отслеживает повторные неудачи и открывает контур при превышении порога.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping


FAILURE_REASONS = frozenset({
    "auth_required",
    "permission_denied",
    "target_not_found",
    "rate_limited",
    "transport_unavailable",
    "network_error",
    "payload_invalid",
    "verification_failed",
})

FAILURE_WINDOW_SECONDS = 5 * 60
CIRCUIT_OPEN_SECONDS = 10 * 60
CIRCUIT_THRESHOLD = 3

_NEXT_ACTIONS: dict[str, dict[str, Any]] = {
    "auth_required": {
        "label": "Reconnect channel credentials",
        "kind": "user_request",
        "retryable": False,
        "message": "Channel authorization is required before Koan can send this message.",
    },
    "permission_denied": {
        "label": "Choose a writable destination or ask for permission",
        "kind": "change_target",
        "retryable": False,
        "message": "Koan does not have permission to write to this destination.",
    },
    "target_not_found": {
        "label": "Refresh the target and choose a valid channel",
        "kind": "refresh_target",
        "retryable": False,
        "message": "The destination could not be found or is no longer valid.",
    },
    "rate_limited": {
        "label": "Wait for the provider cooldown, then retry",
        "kind": "retry_later",
        "retryable": True,
        "message": "The channel provider rate-limited this send.",
    },
    "transport_unavailable": {
        "label": "Connect or enable the channel transport",
        "kind": "connect_transport",
        "retryable": True,
        "message": "The channel transport is not available yet.",
    },
    "network_error": {
        "label": "Check network/proxy connectivity, then retry",
        "kind": "retry_later",
        "retryable": True,
        "message": "The channel transport could not reach the provider.",
    },
    "payload_invalid": {
        "label": "Edit the draft and retry",
        "kind": "edit_draft",
        "retryable": False,
        "message": "The send payload is invalid.",
    },
    "verification_failed": {
        "label": "Open the channel to verify delivery or retry",
        "kind": "verify_or_retry",
        "retryable": True,
        "message": "Koan sent the message but could not verify it in channel history.",
    },
}

_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("rate_limited", (
        "floodwait", "flood wait", "too many requests", "rate limit", "rate_limited",
        "a wait of", "retry after",
    )),
    ("auth_required", (
        "auth required", "authorization required", "not authorized", "not authenticated",
        "no credentials", "credentials not found", "sessionpasswordneeded",
        "session password", "two-factor", "2fa", "phone_code", "auth_key_unregistered",
        "login required", "password not provided",
    )),
    ("permission_denied", (
        "permission denied", "no permission", "forbidden", "write forbidden", "chatwriteforbidden",
        "userprivacyrestricted", "privacy restricted", "not enough rights", "banned",
        "can't write", "cannot write",
    )),
    ("verification_failed", (
        "verification failed", "message not found in read-back", "read-back", "read returned no result",
        "channel read failed", "channel read is unavailable",
    )),
    ("target_not_found", (
        "target not found", "not found", "peeridinvalid", "peer id invalid", "username_not_occupied",
        "channel_invalid", "channelprivate", "no user", "invalid peer", "invalid chat",
    )),
    ("transport_unavailable", (
        "has no transport", "transport unavailable", "transport is unavailable",
        "channel_router.send is unavailable", "telethon not installed",
        "adapter does not support", "gateway dispatch failed", "transport raised",
    )),
    ("network_error", (
        "timeout", "timed out", "connectionerror", "connection error", "network", "proxy",
        "connection refused", "connection reset", "temporary failure", "unreachable",
    )),
    ("payload_invalid", (
        "text is required", "channel_id", "chat is required", "payload invalid", "invalid payload",
        "empty text", "missing", "no channel or text",
    )),
)


def classify_delivery_failure(
    *,
    channel: str = "",
    error: Any = "",
    status: str = "",
    result: Mapping[str, Any] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    raw = _safe_error_text(error or (result or {}).get("error") or status)
    mapped = _normalize_reason(reason) or _reason_from_text(raw) or _reason_from_status(status) or "payload_invalid"
    action = dict(_NEXT_ACTIONS[mapped])
    if mapped == "auth_required" and _looks_like_2fa(raw):
        action["label"] = "Complete channel 2FA or refresh the stored session"
        action["message"] = "The channel needs a two-factor confirmation before Koan can send."
    failure = {
        "reason": mapped,
        "channel": str(channel or (result or {}).get("channel") or ""),
        "user_message": str(action["message"]),
        "next_action": {
            "kind": str(action["kind"]),
            "label": str(action["label"]),
            "retryable": bool(action["retryable"]),
        },
        "retryable": bool(action["retryable"]),
        "raw_error": raw,
    }
    return {key: value for key, value in failure.items() if value not in ("", None, [], {})}


def failure_from_reason(*, channel: str = "", reason: str, raw_error: str = "") -> dict[str, Any]:
    return classify_delivery_failure(channel=channel, reason=reason, error=raw_error or reason)


def attach_failure_to_result(result: Mapping[str, Any] | None, *, channel: str = "") -> dict[str, Any]:
    payload = dict(result or {})
    if payload.get("success") is True:
        return payload
    failure = payload.get("delivery_failure") if isinstance(payload.get("delivery_failure"), Mapping) else None
    if failure is None:
        failure = classify_delivery_failure(
            channel=channel,
            error=payload.get("raw_error") or payload.get("error") or "",
            status=str(payload.get("status") or ""),
            result=payload,
            reason=str(payload.get("failure_reason") or ""),
        )
    payload["success"] = False
    payload["error"] = str(failure.get("user_message") or payload.get("error") or "Send failed")
    payload["raw_error"] = str(failure.get("raw_error") or payload.get("raw_error") or "")
    payload["failure_reason"] = str(failure.get("reason") or "")
    payload["delivery_failure"] = dict(failure)
    if channel and not payload.get("channel"):
        payload["channel"] = channel
    return payload


def route_explanation_for_delivery(*, channel: str, result: Mapping[str, Any] | None = None) -> str:
    name = str(channel or (result or {}).get("channel") or "").strip().lower()
    if name == "telegram":
        return "Sent via Telegram service route (Telethon/Gateway), independent of the native Desktop client."
    return ""


def create_auth_recovery_request(
    entity_manager: Any,
    *,
    request_id: int | str,
    target_ref: str,
    failure: Mapping[str, Any],
) -> str:
    if entity_manager is None or str(failure.get("reason") or "") != "auth_required":
        return ""
    source_hash = hashlib.sha1(f"{request_id}|{target_ref}|auth_required".encode("utf-8")).hexdigest()[:12]
    source_id = f"mvp.delivery_recovery.auth_required.{source_hash}"
    existing = _find_pending_user_request(entity_manager, source_id)
    if existing:
        return str(existing.get("id") or "")
    raw = str(failure.get("raw_error") or "")
    question = _auth_question(target_ref=target_ref, raw_error=raw)
    result = entity_manager.add_entry(
        "user_requests",
        "Channel authorization required",
        f"[mvp_delivery_recovery#{request_id}] {question}",
        {
            "source_type": "mvp_delivery_recovery",
            "source_id": source_id,
            "kind": "channel_auth_recovery",
            "schema_version": "channel_auth_recovery.v1",
            "question": question,
            "status": "pending",
            "context": "A send approval failed because the channel requires authorization. Retry the original approval after reconnecting the channel.",
            "target_ref": target_ref,
            "approval_request_id": str(request_id),
            "failure_reason": "auth_required",
            "next_action": dict(failure.get("next_action") or {}),
        },
    )
    entry = result.get("entry") if isinstance(result, Mapping) else None
    return str((entry or {}).get("id") or "")


class DeliveryCircuitBreaker:
    def __init__(
        self,
        path: str | Path | None,
        *,
        now_fn: Callable[[], float] | None = None,
        threshold: int = CIRCUIT_THRESHOLD,
        window_seconds: int = FAILURE_WINDOW_SECONDS,
        open_seconds: int = CIRCUIT_OPEN_SECONDS,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.now_fn = now_fn or time.time
        self.threshold = int(threshold)
        self.window_seconds = int(window_seconds)
        self.open_seconds = int(open_seconds)

    def check(self, *, target_ref: str, reason: str = "") -> dict[str, Any]:
        data = self._load()
        now = self.now_fn()
        changed = False
        for key, item in list(dict(data.get("open") or {}).items()):
            until = float(item.get("open_until", 0) or 0)
            if until <= now:
                del data["open"][key]
                changed = True
                continue
            if str(item.get("target_ref") or "") != target_ref:
                continue
            if reason and str(item.get("reason") or "") != reason:
                continue
            if changed:
                self._save(data)
            return {
                "open": True,
                "target_ref": target_ref,
                "reason": str(item.get("reason") or ""),
                "opened_at": float(item.get("opened_at", 0) or 0),
                "open_until": until,
                "next_action": dict(item.get("next_action") or {}),
            }
        if changed:
            self._save(data)
        return {"open": False}

    def record_failure(self, *, target_ref: str, reason: str, failure: Mapping[str, Any] | None = None) -> dict[str, Any]:
        mapped = _normalize_reason(reason) or "payload_invalid"
        data = self._load()
        now = self.now_fn()
        cutoff = now - self.window_seconds
        failures = [
            item for item in list(data.get("failures") or [])
            if float(item.get("ts", 0) or 0) >= cutoff
        ]
        failures.append({"target_ref": target_ref, "reason": mapped, "ts": now})
        data["failures"] = failures
        count = sum(1 for item in failures if item.get("target_ref") == target_ref and item.get("reason") == mapped)
        state = {"open": False, "failure_count": count, "threshold": self.threshold, "reason": mapped}
        if count >= self.threshold:
            key = self._key(target_ref, mapped)
            item = {
                "target_ref": target_ref,
                "reason": mapped,
                "opened_at": now,
                "open_until": now + self.open_seconds,
                "next_action": dict((failure or {}).get("next_action") or _NEXT_ACTIONS[mapped]),
            }
            data.setdefault("open", {})[key] = item
            state = {"open": True, **item, "failure_count": count, "threshold": self.threshold}
        self._save(data)
        return state

    def record_success(self, *, target_ref: str) -> None:
        data = self._load()
        data["failures"] = [item for item in list(data.get("failures") or []) if item.get("target_ref") != target_ref]
        for key, item in list(dict(data.get("open") or {}).items()):
            if item.get("target_ref") == target_ref:
                del data["open"][key]
        self._save(data)

    def _key(self, target_ref: str, reason: str) -> str:
        return hashlib.sha1(f"{target_ref}|{reason}".encode("utf-8")).hexdigest()[:20]

    def _load(self) -> dict[str, Any]:
        if self.path is None or not self.path.exists():
            return {"failures": [], "open": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"failures": [], "open": {}}
        if not isinstance(data, Mapping):
            return {"failures": [], "open": {}}
        return {
            "failures": list(data.get("failures") or []),
            "open": dict(data.get("open") or {}),
        }

    def _save(self, data: Mapping[str, Any]) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(dict(data), ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            return


def circuit_breaker_for_data_root(data_root: str | Path | None) -> DeliveryCircuitBreaker:
    if data_root is None:
        return DeliveryCircuitBreaker(None)
    return DeliveryCircuitBreaker(Path(data_root) / "_channel_delivery" / "circuit_breaker.json")


def _find_pending_user_request(entity_manager: Any, source_id: str) -> dict[str, Any] | None:
    try:
        result = entity_manager.list_entries("user_requests", fields=["*"], limit=0) or {}
    except TypeError:
        try:
            result = entity_manager.list_entries("user_requests", fields=["*"]) or {}
        except Exception:
            return None
    except Exception:
        return None
    for item in result.get("items", []) or []:
        data = item.get("data") if isinstance(item, Mapping) else None
        if isinstance(data, Mapping) and str(data.get("source_id") or "") == source_id and str(data.get("status") or "") == "pending":
            return dict(item)
    return None


def _auth_question(*, target_ref: str, raw_error: str) -> str:
    if "telegram" in target_ref.lower() or "sessionpassword" in raw_error.lower() or "2fa" in raw_error.lower():
        return f"Telegram: reconnect the Telethon session or complete 2FA for {target_ref}, then retry the approval."
    if "email" in target_ref.lower() or "password not provided" in raw_error.lower():
        return f"Email: provide or refresh the app password for {target_ref}, then retry the approval."
    return f"Reconnect credentials for {target_ref}, then retry the approval."


def _normalize_reason(reason: str) -> str:
    text = str(reason or "").strip()
    return text if text in FAILURE_REASONS else ""


def _reason_from_status(status: str) -> str:
    token = str(status or "").strip()
    if token == "verification_failed":
        return "verification_failed"
    return ""


def _reason_from_text(raw: str) -> str:
    text = raw.lower()
    for reason, needles in _PATTERNS:
        if any(needle in text for needle in needles):
            return reason
    return ""


def _looks_like_2fa(raw: str) -> bool:
    text = raw.lower()
    return any(token in text for token in ("2fa", "two-factor", "sessionpasswordneeded", "session password", "phone_code"))


def _safe_error_text(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:500]


__all__ = [
    "CIRCUIT_OPEN_SECONDS",
    "CIRCUIT_THRESHOLD",
    "FAILURE_REASONS",
    "FAILURE_WINDOW_SECONDS",
    "DeliveryCircuitBreaker",
    "attach_failure_to_result",
    "circuit_breaker_for_data_root",
    "classify_delivery_failure",
    "create_auth_recovery_request",
    "failure_from_reason",
    "route_explanation_for_delivery",
]