"""
Koan GUI Server — Веб-интерфейс для сознания Koan.

Запуск:  koan gui [--port 3000] [--no-browser]
Или:     python gui_server.py [--port 3000] [--no-browser]
"""

import collections
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import sys
import threading
import time
import webbrowser
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from pathlib import Path
from urllib.parse import urlparse, parse_qs

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Koan GUI Server")
    parser.add_argument("--port", type=int, default=3000, help="Port (default: 3000)")
    parser.add_argument("--no-browser", action="store_true", help="Don't open browser")
    parser.add_argument("--allow-lan", action="store_true",
                        help="Listen on 0.0.0.0 with a session token (default: 127.0.0.1 only)")
    parser.add_argument("--managed-body-images", action="store_true",
                        help="Request managed images (requires provisioned runtime)")
    args = parser.parse_args()
    from single_instance import require_single_instance

    require_single_instance()


from api.consciousness import KoanConsciousness
from context_processor import ContextStore
from channel_delivery_recovery import (
    attach_failure_to_result,
    circuit_breaker_for_data_root,
    create_auth_recovery_request,
    failure_from_reason,
    route_explanation_for_delivery,
)
from logger import log, _safe_print
# I17: замок захвата отправки общий с рантаймом, создающим запросы (повтор просьбы).
from mvp_runtime import SEND_CLAIM_LOCK as _MVP_SEND_CLAIM_LOCK
from priority_queue import Priority, KoanPriorityQueue
from sse_bus import SSEBus
from event_bus import LegacyQueueBridge, ask_projection, ask_close_projection, SubscriptionOverflow, _project_telemetry
from presence_bus import PresenceBus
from task_visibility import is_resource_recheck_feed_entry, normalize_task_for_visibility
from executor import UnifiedExecutor
from beta_feedback import BETA_FEEDBACK_BATCH_INTERVAL_SECONDS, BetaFeedbackBatcher
from gui_handlers.calibration import CalibrationHandlersMixin
from gui_handlers import (
    InboxHandlersMixin,
    MonitoringHandlersMixin,
    SettingsHandlersMixin,
    EntityHandlersMixin,
    StackHandlersMixin,
    ConversationsHandlersMixin,
    OnboardingHandlersMixin,
    ConnectionHandlersMixin,
    ResourceGraphHandlersMixin,
    IdentityGraphHandlersMixin,
    BetaFeedbackHandlersMixin,
    PrivacyHandlersMixin,
    BodyServicesHandlersMixin,
    ToolCardHandlersMixin,
)


def _run_digest_sync(mind) -> dict:
    """Запуск дайджеста синхронно (заменил run_digest_sync из agent_service.py, удалённого в b756829)."""
    refl = getattr(mind.tools, 'reflections', None)
    if not refl:
        return {"error": "reflections engine not available"}
    try:
        refl._do_digest()
        return {"status": "done"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def _connection_health_interval_seconds(mind) -> float:
    import os

    candidates = [os.environ.get("KOAN_CONNECTION_HEALTH_INTERVAL_SECONDS")]
    config = getattr(mind, "config", None)
    if isinstance(config, dict):
        candidates.extend([
            config.get("connection_health_interval_seconds"),
            config.get("connection_health_interval_s"),
        ])
    for value in candidates:
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return seconds
    return 15 * 60


def _beta_feedback_interval_seconds(mind) -> float:
    import os

    candidates = [os.environ.get("KOAN_BETA_FEEDBACK_INTERVAL_SECONDS")]
    config = getattr(mind, "config", None)
    if isinstance(config, dict):
        candidates.extend([
            config.get("beta_feedback_interval_seconds"),
            config.get("beta_feedback_interval_s"),
        ])
    for value in candidates:
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return seconds
    return BETA_FEEDBACK_BATCH_INTERVAL_SECONDS


def _beta_feedback_relay_config(mind) -> dict:
    """`access_token` — секрет (T-1092): публичный `get()` его прячет в
    `extra_hidden_keys`. Если `extra` из `get()` уже несёт токен (старое
    хранилище / тестовый дубль) — берём как есть; иначе достаём приватным
    `resolve_extra`, методом хранилища, мимо диспетчера."""
    credential_store = getattr(mind, "credential_store", None)
    if credential_store is None or not hasattr(credential_store, "get"):
        return {}
    try:
        result = credential_store.get("sangha_relay")
    except Exception:
        return {}
    if not isinstance(result, dict) or not result.get("success"):
        return {}
    extra = result.get("extra") or {}
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except Exception:
            return {}
    if not isinstance(extra, dict):
        return {}
    if not extra.get("access_token"):
        resolver = getattr(credential_store, "resolve_extra", None)
        if callable(resolver):
            try:
                full_extra = resolver(result.get("credential_ref") or "sangha_relay")
            except Exception:
                full_extra = None
            if isinstance(full_extra, dict) and full_extra.get("access_token"):
                extra = full_extra
    return {
        "relay_url": str(extra.get("relay_url") or ""),
        "access_token": str(extra.get("access_token") or ""),
        "device_id": str(extra.get("device_id") or ""),
    }


def _run_mvp_runtime_command(mind, body: dict) -> dict:
    """Execute a GUI command-palette MVP capability via MVPRuntime."""
    from context_packet_answer import render_context_packet_answer
    from contracts.context_packet import TargetRef
    from mvp_bootstrap import build_runtime

    data_root = getattr(mind, "data_root", None) or getattr(mind, "store_dir", None) or Path.cwd()
    tools = getattr(mind, "tools", None)
    entity_manager = getattr(mind, "entity_manager", None) or getattr(tools, "entity_manager", None)
    credential_store = getattr(mind, "credentials", None) or getattr(tools, "credentials", None)
    if credential_store is None:
        credential_store = getattr(tools, "credential_store", None)
    runtime = build_runtime(
        data_root=data_root,
        entity_manager=entity_manager,
        credential_store=credential_store,
        connection_tools=tools,
        person_provider=getattr(mind, "person_resolver", None),
        channel_provider=getattr(tools, "channel_router", None),
        channel_target_provider=_build_mvp_channel_target_provider(mind),
        operation_ledger=getattr(tools, "resource_operations", None),
        feed_projection=getattr(tools, "feed_projection", None),
        weak_llm=getattr(mind, "llm_provider", None),
    )

    capability_id = str(body.get("capability_id") or "").strip()
    if not capability_id:
        cmd = str(body.get("command") or "").strip()
        if cmd in ("person_status", "check_email", "read_channel", "send_message", "add_email_channel"):
            capability_id = cmd

    if capability_id:
        target = body.get("target")
        if target is None:
            target_type = str(body.get("target_type") or "").strip()
            target_ref = str(body.get("target_ref") or body.get("target_id") or body.get("ref") or "").strip()
            if not target_type:
                target_type = "channel" if capability_id in {"read_channel", "send_message"} else "mailbox" if capability_id in {"check_email", "add_email_channel"} else "person"
            if not target_ref:
                target_ref = "telegram:primary" if target_type == "channel" else str(body.get("account") or body.get("email") or "primary") if capability_id in {"check_email", "add_email_channel"} else "unknown"
            target = TargetRef(target_type, target_ref)
        intent_summary = str(
            body.get("intent_summary")
            or body.get("text")
            or body.get("message")
            or body.get("query")
            or ""
        )
        if capability_id == "add_email_channel":
            if body.get("secrets_ref") or body.get("secret_ref"):
                intent_summary = (intent_summary + f" secrets_ref={body.get('secrets_ref') or body.get('secret_ref')}").strip()
            if body.get("app_password") or body.get("password"):
                intent_summary = (intent_summary + f" app_password={body.get('app_password') or body.get('password')}").strip()
        packet = runtime.execute_capability(
            capability_id,
            target,
            intent_summary=intent_summary,
        )
    else:
        text = str(body.get("text") or body.get("message") or body.get("query") or "").strip()
        if not text:
            return {"ok": False, "error": "mvp_runtime requires text or capability_id"}
        packet = runtime.execute_text(text)

    return {
        "ok": True,
        "result": {
            "via": "mvp_runtime",
            "packet": packet.to_dict(),
            "answer": render_context_packet_answer(packet),
        },
    }


def _is_mvp_send_approval(entry_data: dict) -> bool:
    action = entry_data.get("approval_action")
    return (
        entry_data.get("source_type") == "mvp_runtime"
        and isinstance(action, dict)
        and action.get("type") == "channel_send"
    )


def _is_mvp_inbound_followup_candidate(entry_data: dict) -> bool:
    return (
        isinstance(entry_data, dict)
        and entry_data.get("draft_origin") == "inbound_followup"
        and isinstance(entry_data.get("inbound_followup"), dict)
    )


def _mvp_approval_verdict(decision: str, response: str) -> str:
    token = str(decision or "").strip().lower()
    text = str(response or "").strip().lower()
    if token in {"approve", "approved", "send"}:
        return "approved"
    if token in {"reject", "rejected", "skip", "cancel"}:
        return "rejected"
    if text in {"approve", "approved", "yes", "y", "ok", "send", "да", "отправить", "подтверждаю"}:
        return "approved"
    if text in {"reject", "rejected", "no", "n", "cancel", "skip", "нет", "отклонить", "отмена", "[пропущено пользователем]"}:
        return "rejected"
    return ""


def _mvp_approval_now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time()))


def _mvp_send_target_ref(action: dict, channel: str, channel_id: str) -> str:
    target = action.get("target") if isinstance(action, dict) else None
    if isinstance(target, dict) and target.get("ref"):
        return str(target.get("ref") or "")
    return f"{channel}:{channel_id}" if channel_id else channel


def _mvp_send_idempotency_key(action: dict, target_ref: str) -> str:
    existing = str(action.get("idempotency_key") or "").strip()
    if existing:
        return existing
    text = str(action.get("text") or "")
    revision = str(action.get("revision_index") or action.get("revision") or 0)
    return hashlib.sha256(f"{target_ref}\n{text}\n{revision}".encode("utf-8")).hexdigest()[:16]


def _mvp_parse_timestamp(value) -> float:
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return time.mktime(time.strptime(text, fmt))
        except ValueError:
            continue
    return 0.0


def _mvp_active_send_revision(entry_data: dict) -> dict:
    revisions = entry_data.get("revisions") if isinstance(entry_data, dict) else None
    if not isinstance(revisions, list) or not revisions:
        return {}
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    raw_index = action.get("revision_index", entry_data.get("active_revision_index", len(revisions) - 1))
    try:
        index = int(raw_index)
    except (TypeError, ValueError):
        index = len(revisions) - 1
    for revision in revisions:
        if not isinstance(revision, dict):
            continue
        try:
            revision_index = int(revision.get("index", -1))
        except (TypeError, ValueError):
            revision_index = -1
        if revision_index == index:
            return dict(revision)
    last = revisions[-1]
    return dict(last) if isinstance(last, dict) else {}


def _mvp_send_terminal_status(entry_data: dict) -> bool:
    status = str((entry_data or {}).get("approval_status") or (entry_data or {}).get("status") or "").strip()
    if status in {"sent", "verified", "rejected", "expired"}:
        return True
    delivery = (entry_data or {}).get("delivery_result")
    if not isinstance(delivery, dict):
        return False
    delivery_status = str(delivery.get("status") or "").strip()
    return delivery_status in {"sent", "verified"} or (delivery.get("success") is True and bool(delivery.get("message_id")))


def _mvp_edit_send_draft(entry_data: dict, *, text: str, attachments: list | None = None) -> dict:
    if _mvp_send_terminal_status(entry_data):
        raise ValueError("Cannot edit a sent, verified, rejected, or expired draft")
    action = dict(entry_data.get("approval_action") or {})
    message = str(text or "").strip()
    if not message:
        raise ValueError("Draft text is required")
    revisions = [dict(item) for item in entry_data.get("revisions", []) if isinstance(item, dict)]
    if attachments is None:
        active = _mvp_active_send_revision(entry_data)
        attachments = list(active.get("attachments") or entry_data.get("attachments") or action.get("attachments") or [])
    revision_indexes: list[int] = []
    for item in revisions:
        try:
            revision_indexes.append(int(item.get("index", -1)))
        except (TypeError, ValueError):
            revision_indexes.append(-1)
    next_index = max(revision_indexes or [-1]) + 1
    target_ref = _mvp_send_target_ref(action, str(action.get("channel") or ""), str(action.get("channel_id") or ""))
    idempotency_key = hashlib.sha256(f"{target_ref}\n{message}\n{next_index}".encode("utf-8")).hexdigest()[:16]
    revision = {
        "index": next_index,
        "text": message,
        "attachments": list(attachments or []),
        "created_at": time.time(),
    }
    action.update({
        "text": message,
        "attachments": list(attachments or []),
        "revision_index": next_index,
        "idempotency_key": idempotency_key,
    })
    updated = {
        **entry_data,
        "status": "pending",
        "approval_status": "pending",
        "response": "",
        "decision": "",
        "error": "",
        "delivery_result": {},
        "draft_staleness": {},
        "idempotency_key": idempotency_key,
        "active_revision_index": next_index,
        "revisions": [*revisions, revision],
        "attachments": list(attachments or []),
        "approval_action": action,
        "edited_at": _mvp_approval_now_iso(),
    }
    return updated


def _mvp_refresh_send_draft_target(mind, entry_data: dict) -> dict:
    action = dict(entry_data.get("approval_action") or {})
    if not action:
        raise ValueError("approval_action is missing")
    from contracts.context_packet import TargetRef
    from mvp_runtime import (
        _safe_approval_display,
        _safe_draft_attachments,
        _safe_send_route_summary,
        _safe_sender_account,
        _safe_target_identity,
        _send_draft_risk,
    )

    target = TargetRef.from_value(action.get("target") or {
        "type": "channel",
        "ref": _mvp_send_target_ref(action, str(action.get("channel") or ""), str(action.get("channel_id") or "")),
    })
    policy = _build_mvp_channel_target_provider(mind).resolve_send_target(target)
    if not isinstance(policy, dict) or not policy:
        raise ValueError("target could not be refreshed")
    channel = str(action.get("channel") or "").strip()
    channel_id = str(action.get("channel_id") or "").strip()
    target_identity = _safe_target_identity(policy.get("target_identity") or policy)
    target_label = str(policy.get("target_label") or channel_id or channel or target.ref)
    approval_display = _safe_approval_display(target_label, target_identity, target)
    attachments = _safe_draft_attachments(entry_data.get("attachments") or action.get("attachments") or [])
    refreshed = {
        **entry_data,
        "approval_status": "pending" if str(entry_data.get("approval_status") or "") in {"send_failed", "stale", "refresh_required"} else entry_data.get("approval_status", "pending"),
        "error": "",
        "draft_staleness": {},
        "delivery_result": {} if str(entry_data.get("approval_status") or "") in {"send_failed", "stale", "refresh_required"} else entry_data.get("delivery_result", {}),
        "target_identity": target_identity,
        "approval_display": approval_display,
        "sender_account": _safe_sender_account(policy.get("account_identity")),
        "route": _safe_send_route_summary(target=target, channel=channel, channel_id=channel_id, approval_display=approval_display),
        "attachments": attachments,
        "risk": _send_draft_risk(
            target_identity=target_identity,
            person_policy=entry_data.get("person_policy") if isinstance(entry_data.get("person_policy"), dict) else {},
            uncertainty=[],
        ),
        "target_refreshed_at": _mvp_approval_now_iso(),
    }
    return refreshed


def _mvp_delivery_result(
    raw: dict,
    *,
    status: str,
    channel: str,
    target_ref: str,
    sent_at: str = "",
    verified_at: str = "",
    error: str = "",
    idempotency_key: str = "",
    verification: dict | None = None,
) -> dict:
    result = dict(raw or {})
    message_id = str(
        result.get("message_id")
        or result.get("id")
        or ""
    )
    sender = str(
        result.get("sender")
        or result.get("sender_account")
        or result.get("account")
        or ""
    )
    normalized = {
        "success": bool(result.get("success")) if "success" in result else status in {"sent", "verified"},
        "status": status,
        "channel": str(result.get("channel") or channel),
        "target_ref": str(result.get("target_ref") or target_ref),
        "message_id": message_id,
        "sender": sender,
        "sent_at": str(result.get("sent_at") or sent_at or ""),
        "verified_at": str(result.get("verified_at") or verified_at or ""),
        "error": str(error or result.get("error") or ""),
        "idempotency_key": str(result.get("idempotency_key") or idempotency_key or ""),
    }
    if verification:
        normalized["verification"] = dict(verification)
    explanation = str(result.get("route_explanation") or route_explanation_for_delivery(channel=normalized["channel"], result=result) or "")
    if explanation:
        normalized["route_explanation"] = explanation
    verification_failed = bool(verification and not dict(verification).get("verified")) or status == "verification_failed"
    terminal_failed = (not normalized["success"] and status == "send_failed")
    if verification_failed or terminal_failed:
        reason = "verification_failed" if verification_failed else str(result.get("failure_reason") or "")
        raw_error = str(result.get("raw_error") or result.get("error") or error or "")
        failed = attach_failure_to_result(
            {"success": False, "status": status, "error": raw_error, "failure_reason": reason},
            channel=normalized["channel"],
        )
        failure = dict(failed.get("delivery_failure") or {})
        if terminal_failed:
            normalized["success"] = False
        normalized["error"] = str(failure.get("user_message") or normalized.get("error") or "Send failed")
        normalized["failure_reason"] = str(failure.get("reason") or "")
        normalized["next_action"] = dict(failure.get("next_action") or {})
        normalized["diagnostics"] = {
            "raw_error": str(failure.get("raw_error") or raw_error),
            "mapped_reason": str(failure.get("reason") or ""),
            "next_action": dict(failure.get("next_action") or {}),
        }
    return normalized


def _mvp_delivery_circuit_breaker(mind):
    tools = getattr(mind, "tools", None)
    breaker = getattr(tools, "channel_delivery_circuit", None)
    is_mock = breaker is not None and str(getattr(type(breaker), "__module__", "")) == "unittest.mock"
    if (
        breaker is not None
        and not is_mock
        and all(callable(getattr(breaker, name, None)) for name in ("check", "record_failure", "record_success"))
    ):
        return breaker
    data_root = getattr(tools, "data_root", None)
    if str(data_root or "").strip() in {"", "."}:
        return circuit_breaker_for_data_root(None)
    return circuit_breaker_for_data_root(data_root)


def _mvp_delivery_circuit_open_result(*, channel: str, target_ref: str, circuit: dict, idempotency_key: str) -> dict:
    reason = str(circuit.get("reason") or "transport_unavailable")
    failure = failure_from_reason(channel=channel, reason=reason, raw_error="delivery circuit is open")
    result = _mvp_delivery_result(
        {"success": False, "error": failure.get("raw_error") or "delivery circuit is open", "failure_reason": reason},
        status="send_failed",
        channel=channel,
        target_ref=target_ref,
        error=str(failure.get("user_message") or "Delivery is temporarily paused."),
        idempotency_key=idempotency_key,
    )
    result.setdefault("diagnostics", {})["circuit"] = dict(circuit)
    result["error"] = "Delivery is temporarily paused after repeated failures."
    return result


def _mvp_record_delivery_recovery(mind, *, request_id: int, target_ref: str, delivery_result: dict) -> None:
    reason = str((delivery_result or {}).get("failure_reason") or "")
    if not reason:
        return
    tools = getattr(mind, "tools", None)
    breaker = _mvp_delivery_circuit_breaker(mind)
    circuit = breaker.record_failure(
        target_ref=target_ref,
        reason=reason,
        failure={
            "next_action": dict((delivery_result or {}).get("next_action") or {}),
        },
    )
    delivery_result.setdefault("diagnostics", {})["circuit"] = circuit
    try:
        create_auth_recovery_request(
            getattr(tools, "entity_manager", None),
            request_id=request_id,
            target_ref=target_ref,
            failure={
                "reason": reason,
                "raw_error": str((delivery_result.get("diagnostics") or {}).get("raw_error") or delivery_result.get("error") or ""),
                "next_action": dict((delivery_result or {}).get("next_action") or {}),
            },
        )
    except Exception:
        return


def _mvp_record_delivery_success(mind, *, target_ref: str) -> None:
    try:
        _mvp_delivery_circuit_breaker(mind).record_success(target_ref=target_ref)
    except Exception:
        return


def _mvp_existing_delivery(entry_data: dict, *, channel: str, target_ref: str, idempotency_key: str) -> dict | None:
    existing = entry_data.get("delivery_result") if isinstance(entry_data, dict) else None
    if not isinstance(existing, dict):
        return None
    status = str(existing.get("status") or "").strip()
    already_sent = status in {"sent", "verified"} or (existing.get("success") is True and bool(existing.get("message_id")))
    if not already_sent:
        return None
    normalized = _mvp_delivery_result(
        existing,
        status=status or "sent",
        channel=channel,
        target_ref=str(existing.get("target_ref") or target_ref),
        idempotency_key=str(existing.get("idempotency_key") or idempotency_key),
    )
    return normalized


def _mvp_message_matches(message: dict, *, message_id: str, text: str) -> bool:
    if not isinstance(message, dict):
        return False
    if message_id:
        candidates = (
            message.get("message_id"),
            message.get("id"),
            message.get("external_id"),
        )
        if any(str(value or "") == str(message_id) for value in candidates):
            return True
    return bool(text and str(message.get("text") or message.get("description") or "") == text)


def _mvp_verify_delivery(router, *, channel: str, channel_id: str, message_id: str, text: str) -> dict:
    read = getattr(router, "read", None)
    if not callable(read):
        return {"verified": False, "reason": "channel read is unavailable"}
    try:
        result = read(channel=channel, channel_id=channel_id, limit=20)
    except Exception as exc:
        return {"verified": False, "reason": str(exc)}
    if not isinstance(result, dict):
        return {"verified": False, "reason": "channel read returned no result"}
    if not result.get("success"):
        return {"verified": False, "reason": str(result.get("error") or "channel read failed")}
    for message in result.get("messages") or []:
        if isinstance(message, dict) and _mvp_message_matches(message, message_id=message_id, text=text):
            return {
                "verified": True,
                "matched_message_id": str(message.get("message_id") or message.get("id") or message.get("external_id") or message_id),
                "matched_at": _mvp_approval_now_iso(),
            }
    return {"verified": False, "reason": "message not found in read-back"}


def _pii_value_for_ref(mind, pii_ref: str) -> str:
    ref = str(pii_ref or "").strip()
    if not ref:
        return ""
    for owner in (mind, getattr(mind, "tools", None)):
        getter = getattr(getattr(owner, "pii_store", None), "get", None)
        if not callable(getter):
            continue
        try:
            value = getter(ref)
        except Exception:
            value = None
        if value:
            return str(value)
    return ""


def _mvp_resolve_channel_id(mind, action: dict, channel_id: str) -> str:
    target = action.get("target") if isinstance(action, dict) else None
    target_ref = str((target or {}).get("ref") or "").strip() if isinstance(target, dict) else ""
    if not target_ref:
        return channel_id
    store = getattr(getattr(mind, "tools", None), "channel_store", None)
    getter = getattr(store, "get_subchannel", None)
    if not callable(getter):
        return channel_id
    try:
        subchannel = getter(target_ref)
    except Exception:
        return channel_id
    data = subchannel.get("data", {}) if isinstance(subchannel, dict) else {}
    metadata = data.get("metadata", {}) if isinstance(data.get("metadata"), dict) else {}
    direct = metadata.get("chat_ref") or metadata.get("username") or metadata.get("chat_id")
    if direct:
        return str(direct)
    raw = _pii_value_for_ref(mind, str(metadata.get("route_pii_ref") or metadata.get("pii_ref") or ""))
    return raw or channel_id


def _mvp_record_route_memory(mind, *, capability_id: str, target: dict, route: str, outcome: str) -> None:
    data_root = getattr(mind, "data_root", None) or getattr(mind, "store_dir", None)
    if not isinstance(data_root, (str, Path)):
        return
    try:
        from route_memory import RouteMemory

        RouteMemory(Path(data_root) / "_route_memory.json").record(
            capability_id,
            target,
            route,
            outcome,
        )
    except Exception:
        return


def _is_legacy_fake_mvp_send_approval(entry_data: dict) -> bool:
    if not _is_mvp_send_approval(entry_data):
        return False
    if str(entry_data.get("status") or "") != "pending":
        return False
    action = entry_data.get("approval_action") or {}
    target = action.get("target") if isinstance(action, dict) else None
    target_ref = str((target.get("ref") if isinstance(target, dict) else "") or "").strip()
    channel = str(action.get("channel") or "").strip()
    channel_id = str(action.get("channel_id") or "").strip()
    return (
        target_ref == "telegram:@koan"
        or target_ref.startswith("noop:")
        or channel == "noop"
        or channel_id.startswith("noop:")
    )


def _cleanup_legacy_mvp_send_approvals(entity_manager, *, dry_run: bool = True) -> dict:
    if entity_manager is None:
        return {"success": False, "error": "EntityManager is unavailable"}
    result = entity_manager.list_entries("user_requests", fields=["*"], limit=0)
    entries = result.get("items", []) if isinstance(result, dict) else []
    matches = []
    for item in entries:
        data = item.get("data") if isinstance(item, dict) else None
        if not isinstance(data, dict) or not _is_legacy_fake_mvp_send_approval(data):
            continue
        matches.append({"id": item.get("id"), "source_id": data.get("source_id"), "target": data.get("approval_action", {}).get("target")})
        if dry_run:
            continue
        try:
            entity_manager.update_entry(
                "user_requests",
                int(item.get("id")),
                data={
                    **data,
                    "status": "answered",
                    "decision": "reject",
                    "response": "migrated:legacy_schema",
                    "approval_status": "rejected",
                    "migration_reason": "migrated:legacy_schema",
                },
            )
        except Exception as exc:
            matches[-1]["error"] = str(exc)
    return {"success": True, "dry_run": bool(dry_run), "count": len(matches), "items": matches}


def _project_mvp_send_state(
    mind,
    request_id: int,
    entry_data: dict,
    *,
    status: str,
    delivery_result: dict | None = None,
    error: str = "",
) -> None:
    projector = getattr(getattr(mind, "tools", None), "feed_projection", None)
    project = getattr(projector, "project_channel_send_state", None)
    if not callable(project):
        return
    try:
        project(
            request_id=int(request_id),
            entry_data=entry_data,
            status=status,
            delivery_result=delivery_result or {},
            error=error,
        )
    except Exception:
        return


def _project_channel_pinned_message(mind, *, channel_key: str, body: dict) -> None:
    projector = getattr(getattr(mind, "tools", None), "feed_projection", None)
    project = getattr(projector, "project_channel_pinned_message", None)
    if not callable(project):
        return
    try:
        project(
            channel_key=channel_key,
            message_id=str(body.get("message_id") or ""),
            external_id=str(body.get("message_external_id") or body.get("external_id") or ""),
            title=str(body.get("message_title") or body.get("title") or channel_key),
        )
    except Exception:
        return


def _mvp_register_inbound_followup(mind, request_id: int, entry_data: dict, delivery_result: dict) -> None:
    if str((delivery_result or {}).get("status") or "") != "verified":
        return
    processor = getattr(getattr(mind, "tools", None), "channel_inbound_followup", None)
    register = getattr(processor, "register_verified_send", None)
    if not callable(register):
        return
    try:
        register(request_id=request_id, entry_data=entry_data, delivery_result=delivery_result)
    except Exception:
        return


# I17: захват отправки. Статус ``sending`` пишется в user_requests ДО вызова
# транспорта под общим замком; второй «Принять» на тот же запрос получает отказ.
# Замок держится только на чтение-проверку-запись, не на время отправки.
# Замок (``_MVP_SEND_CLAIM_LOCK``) — ``mvp_runtime.SEND_CLAIM_LOCK``: повтор той же
# просьбы ассистенту освежает запрос под ним же и захват не снимает.
# Захват, переживший процесс (падение посреди отправки), не держит черновик вечно.
_MVP_SEND_CLAIM_TTL_SECONDS = 10 * 60
_MVP_SEND_IN_FLIGHT_ERROR = "Сообщение уже отправляется, дождитесь результата."
_MVP_SEND_EMPTY_DRAFT_ERROR = "Текст черновика пуст: впишите сообщение или отклоните черновик."


def _mvp_draft_text_norm(value) -> str:
    return str(value or "").replace("\r\n", "\n").strip()


def _mvp_send_in_flight(entry_data: dict, *, now: float | None = None) -> bool:
    if str((entry_data or {}).get("approval_status") or "").strip() != "sending":
        return False
    started = _mvp_parse_timestamp((entry_data or {}).get("sending_started_at"))
    if started <= 0:
        return True
    current = float(now if now is not None else time.time())
    return current - started < _MVP_SEND_CLAIM_TTL_SECONDS


def _mvp_field_edit_text(entry_data: dict, *, decision: str, draft_text: str) -> str:
    """Текст поля черновика, если «Принять» пришло с правкой; иначе пусто.

    Источник правки — только явное поле черновика ``draft_text`` (его шлёт
    карточка черновика «Входящих»). ``response`` сюда не приходит никогда: в
    панели «Запросы» это заметка ассистенту, и получателю она не уходит.
    Правкой считается только решение ``approve`` с текстом, отличным от
    активной ревизии. У черновика без текста правки нет.
    """
    if str(decision or "").strip().lower() not in {"approve", "approved", "send"}:
        return ""
    field = _mvp_draft_text_norm(draft_text)
    if not field or _mvp_send_terminal_status(entry_data):
        return ""
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    active = _mvp_active_send_revision(entry_data)
    current = _mvp_draft_text_norm(active.get("text") or action.get("text"))
    if not current or field == current:
        return ""
    return field


_MVP_SEND_OUTCOME_UNKNOWN_ERROR = (
    "Исход прошлой отправки неизвестен: возможно, сообщение уже ушло. "
    "Проверьте канал и подтвердите повторную отправку."
)
# Сообщение в канале с тем же текстом — доказательство прерванной отправки,
# только если оно не старше захвата (с запасом на расхождение часов).
_MVP_STALE_PROBE_SLACK_SECONDS = 60


def _mvp_claim_send_approval(
    entity_manager,
    request_id: int,
    entry_data: dict,
    *,
    decision: str,
    draft_text: str,
    confirm_resend: bool = False,
) -> tuple[dict, str, dict]:
    """Захватить запрос под отправку: (данные с ``sending``, отказ, пометки).

    Под замком перечитывает запись и пишет ``approval_status=sending`` до вызова
    транспорта. Отказ (второй «Принять», пока отправка идёт; неизвестный исход
    прошлой отправки без подтверждения человека) — непустая строка. Правка
    ``draft_text`` становится новой ревизией (edit и approve одним действием).

    Захват старше срока (процесс упал посреди отправки) не снимается молча:
    запись перезахватывается, а пометка ``stale_claim`` велит вызывающему
    сверить историю канала до новой отправки (``_mvp_resolve_stale_send_claim``).
    """
    with _MVP_SEND_CLAIM_LOCK:
        data = _mvp_read_request_data(entity_manager, request_id, entry_data)
        if _mvp_send_in_flight(data):
            return {}, _MVP_SEND_IN_FLIGHT_ERROR, {"approval_status": "sending"}
        if _mvp_request_closed_by_decision(data):
            # Отказ, «Игнорировать», «В задачу»: «Принять» из старой карточки не шлёт.
            return {}, _MVP_SEND_DECIDED_ERROR, {"approval_status": str(data.get("approval_status") or "")}
        marks: dict = {}
        if str(data.get("approval_status") or "").strip() == "sending":
            marks = {"stale_claim": True, "stale_started_at": _mvp_parse_timestamp(data.get("sending_started_at"))}
        elif data.get("delivery_outcome_unknown"):
            if not confirm_resend:
                return {}, _MVP_SEND_OUTCOME_UNKNOWN_ERROR, {"confirm_resend_required": True}
            # update_entry сливает data: ключ снимается значением, а не удалением.
            data["delivery_outcome_unknown"] = False
        if not marks:
            edit_text = _mvp_field_edit_text(data, decision=decision, draft_text=draft_text)
            if edit_text:
                data = _mvp_edit_send_draft(data, text=edit_text)
        claimed = {**data, "approval_status": "sending", "sending_started_at": time.time()}
        if entity_manager is not None:
            entity_manager.update_entry("user_requests", int(request_id), data=claimed)
        return claimed, "", marks


def _mvp_read_request_data(entity_manager, request_id: int, fallback: dict | None = None) -> dict:
    data = dict(fallback or {})
    if entity_manager is not None:
        fresh = entity_manager.get_entry("user_requests", int(request_id))
        fresh_data = ((fresh or {}).get("entry") or {}).get("data")
        if isinstance(fresh_data, dict):
            data = dict(fresh_data)
    return data


# Решения, закрывающие запрос отправки без отправки: после них «Принять» и
# правка из старой карточки не отправляют и не открывают запрос заново.
_MVP_CLOSING_DECISIONS = frozenset({"reject", "ignore_thread", "convert_to_task"})
_MVP_CLOSING_APPROVAL_STATUSES = frozenset({"rejected", "ignored"})
_MVP_SEND_DECIDED_ERROR = "По запросу уже принято решение без отправки: отправлять нечего."


def _mvp_request_closed_by_decision(entry_data: dict) -> bool:
    data = entry_data or {}
    if str(data.get("approval_status") or "").strip() in _MVP_CLOSING_APPROVAL_STATUSES:
        return True
    return str(data.get("decision") or "").strip().lower() in _MVP_CLOSING_DECISIONS


def _mvp_guarded_request_action(entity_manager, request_id: int, act, *, allow_decided: bool = True):
    """Действие над запросом отправки под замком захвата: (итог ``act``, отказ).

    Любое действие, меняющее решение или статус запроса (правка, обновление
    цели, отказ, «В задачу», «Игнорировать»), читает свежую запись под тем же
    замком, что и захват «Принять», и отказывает, пока отправка идёт
    (``_mvp_send_in_flight``): иначе оно снимает захват (второй «Принять» шлёт
    второе сообщение) или закрывает запрос при ушедшем сообщении.
    ``allow_decided=False`` — ещё и отказ по запросу, закрытому решением без
    отправки (``_mvp_request_closed_by_decision``).
    """
    with _MVP_SEND_CLAIM_LOCK:
        data = _mvp_read_request_data(entity_manager, request_id)
        if _mvp_send_in_flight(data):
            return None, _MVP_SEND_IN_FLIGHT_ERROR
        if not allow_decided and _mvp_request_closed_by_decision(data):
            return None, _MVP_SEND_DECIDED_ERROR
        return act(data), ""


def _mvp_update_unless_sending(
    entity_manager, request_id: int, change, *, allow_decided: bool = True,
) -> tuple[dict, str]:
    """Правка, обновление цели или отказ — под замком захвата: (запись, отказ).

    ``change`` строит новую запись из свежей; исключение ``change``
    пробрасывается, запись не трогается. Несостоявшаяся запись — ``ValueError``.
    """
    def write(data: dict) -> dict:
        updated = change(data)
        written = entity_manager.update_entry("user_requests", int(request_id), data=updated)
        if isinstance(written, dict) and written.get("success") is False:
            raise ValueError(str(written.get("error") or "user request update failed"))
        return updated

    updated, refusal = _mvp_guarded_request_action(
        entity_manager, request_id, write, allow_decided=allow_decided,
    )
    return (updated or {}), refusal


def _mvp_edit_draft_marking_stale_claim(data: dict, *, text: str, attachments: list | None) -> dict:
    stale_claim = str(data.get("approval_status") or "").strip() == "sending"
    updated = _mvp_edit_send_draft(data, text=text, attachments=attachments)
    if stale_claim:
        # Захват истёк, а исход той отправки неизвестен: новая ревизия уйдёт
        # только после подтверждения человека (как повтор после сбоя).
        updated["delivery_outcome_unknown"] = True
    return updated


def _mvp_max_revision_index(entry_data: dict) -> int:
    indexes = [-1]
    for item in (entry_data or {}).get("revisions") or []:
        if not isinstance(item, dict):
            continue
        try:
            indexes.append(int(item.get("index", -1)))
        except (TypeError, ValueError):
            continue
    return max(indexes)


def _mvp_record_send_outcome(entity_manager, request_id: int, claimed: dict, outcome: dict) -> bool:
    """Записать итог отправки захваченной ревизии, не затирая то, что пришло позже.

    True — итог записан как итог запроса. False — после захвата появилась новая
    ревизия (правка после истёкшего захвата): она остаётся активной, а итог
    ушедшей ревизии ложится в ``previous_delivery``.
    """
    with _MVP_SEND_CLAIM_LOCK:
        fresh = _mvp_read_request_data(entity_manager, request_id, claimed)
        if _mvp_max_revision_index(fresh) > _mvp_max_revision_index(claimed):
            previous = {
                "revision_index": _mvp_active_send_revision(claimed).get("index"),
                "approval_status": outcome.get("approval_status", ""),
                "delivery_result": outcome.get("delivery_result") or {},
                "error": outcome.get("error", ""),
                "recorded_at": _mvp_approval_now_iso(),
            }
            entity_manager.update_entry("user_requests", int(request_id), data={**fresh, "previous_delivery": previous})
            return False
        entity_manager.update_entry("user_requests", int(request_id), data={**claimed, **outcome})
        return True


def _mvp_message_time(message: dict) -> float:
    """Время сообщения из прочитанной истории канала (UTC, секунды) или 0."""
    from datetime import datetime

    for key in ("timestamp", "date", "sent_at", "created_at", "ts", "time"):
        value = message.get(key)
        if value in (None, "") or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            try:
                parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
            except ValueError:
                continue
            if parsed.tzinfo is None:
                continue
            return parsed.timestamp()
        return number / 1000.0 if number > 1e12 else number
    return 0.0


def _mvp_probe_stale_send(mind, entry_data: dict, *, started_at: float) -> dict:
    """Ушло ли сообщение прерванной отправки: ищет текст ревизии в истории канала.

    Доказательство — сообщение с тем же текстом и временем не раньше захвата.
    То же сообщение без времени или старше захвата — не доказательство: такое
    «Ок» могло уйти раньше другим запросом.
    """
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    channel = str(action.get("channel") or "").strip()
    channel_id = str(action.get("channel_id") or "").strip()
    text = str(_mvp_active_send_revision(entry_data).get("text") or action.get("text") or "").strip()
    tools = getattr(mind, "tools", None)
    ensure_transport = getattr(tools, "_ensure_channel_transport", None)
    if channel and callable(ensure_transport):
        try:
            ensure_transport(channel)
        except Exception:
            pass
    read = getattr(getattr(tools, "channel_router", None), "read", None)
    if not channel or not text or not callable(read):
        return {"verified": False, "reason": "channel read is unavailable"}
    try:
        result = read(channel=channel, channel_id=_mvp_resolve_channel_id(mind, action, channel_id), limit=20)
    except Exception as exc:
        return {"verified": False, "reason": str(exc)}
    if not isinstance(result, dict) or not result.get("success"):
        return {"verified": False, "reason": str((result or {}).get("error") or "channel read failed")}
    for message in result.get("messages") or []:
        if not isinstance(message, dict) or not _mvp_message_matches(message, message_id="", text=text):
            continue
        sent = _mvp_message_time(message)
        if started_at > 0 and sent >= started_at - _MVP_STALE_PROBE_SLACK_SECONDS:
            matched_id = message.get("message_id") or message.get("id") or message.get("external_id") or ""
            return {
                "verified": True,
                "matched_message_id": str(matched_id),
                "matched_at": _mvp_approval_now_iso(),
                "matched_by": "text_after_interrupted_send",
            }
    return {"verified": False, "reason": "interrupted send not found in channel history"}


def _mvp_resolve_stale_send_claim(mind, request_id: int, entry_data: dict, *, started_at: float) -> dict:
    """Исход прерванной отправки: нашлась в канале — ``verified`` без отправки;
    иначе — ``send_failed`` с ``confirm_resend_required``: повтор только по
    подтверждению человека."""
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    channel = str(action.get("channel") or "").strip()
    target_ref = _mvp_send_target_ref(action, channel, str(action.get("channel_id") or "").strip())
    idempotency_key = str(entry_data.get("idempotency_key") or _mvp_send_idempotency_key(action, target_ref))
    verification = _mvp_probe_stale_send(mind, entry_data, started_at=started_at)
    if verification.get("verified"):
        delivery_result = _mvp_delivery_result(
            {"success": True, "message_id": verification.get("matched_message_id") or "", "channel": channel},
            status="verified",
            channel=channel,
            target_ref=target_ref,
            verified_at=str(verification.get("matched_at") or ""),
            idempotency_key=idempotency_key,
            verification=verification,
        )
        _project_mvp_send_state(mind, request_id, entry_data, status="verified", delivery_result=delivery_result)
        _mvp_register_inbound_followup(mind, request_id, entry_data, delivery_result)
        return {
            "success": True,
            "approval_status": "verified",
            "delivery_result": delivery_result,
            "error": "",
            "idempotent": True,
        }
    _project_mvp_send_state(mind, request_id, entry_data, status="send_failed", error=_MVP_SEND_OUTCOME_UNKNOWN_ERROR)
    return {
        "success": False,
        "approval_status": "send_failed",
        "confirm_resend_required": True,
        "verification": verification,
        "error": _MVP_SEND_OUTCOME_UNKNOWN_ERROR,
    }


def _execute_mvp_send_approval(mind, request_id: int, entry_data: dict) -> dict:
    action = entry_data.get("approval_action") if isinstance(entry_data, dict) else None
    if not isinstance(action, dict):
        delivery_result = _mvp_delivery_result(
            {"success": False, "error": "approval_action is missing", "failure_reason": "payload_invalid"},
            status="send_failed",
            channel="",
            target_ref="",
            error="approval_action is missing",
        )
        return {"success": False, "approval_status": "send_failed", "delivery_result": delivery_result, "error": delivery_result.get("error", "send failed")}

    channel = str(action.get("channel") or "").strip()
    channel_id = str(action.get("channel_id") or "").strip()
    text = str(action.get("text") or "").strip()
    active_revision = _mvp_active_send_revision(entry_data)
    if active_revision:
        text = str(active_revision.get("text") or text).strip()
    attachments = list(active_revision.get("attachments") or action.get("attachments") or []) if isinstance(active_revision, dict) else list(action.get("attachments") or [])
    if not channel or not text:
        delivery_result = _mvp_delivery_result(
            {"success": False, "error": "approval_action has no channel or text", "failure_reason": "payload_invalid"},
            status="send_failed",
            channel=channel,
            target_ref="",
            error="approval_action has no channel or text",
        )
        return {"success": False, "approval_status": "send_failed", "delivery_result": delivery_result, "error": delivery_result.get("error", "send failed")}
    target_ref = _mvp_send_target_ref(action, channel, channel_id)
    send_channel_id = _mvp_resolve_channel_id(mind, action, channel_id)
    idempotency_key = str(entry_data.get("idempotency_key") or _mvp_send_idempotency_key(action, target_ref))

    existing_delivery = _mvp_existing_delivery(
        entry_data,
        channel=channel,
        target_ref=target_ref,
        idempotency_key=idempotency_key,
    )
    if existing_delivery is not None:
        _project_mvp_send_state(
            mind,
            request_id,
            entry_data,
            status=str(existing_delivery.get("status") or "sent"),
            delivery_result=existing_delivery,
        )
        _mvp_register_inbound_followup(mind, request_id, entry_data, existing_delivery)
        return {
            "success": True,
            "approval_status": existing_delivery.get("status") or "sent",
            "delivery_result": existing_delivery,
            "error": "",
            "idempotent": True,
        }

    tools = getattr(mind, "tools", None)
    router = getattr(tools, "channel_router", None)
    ensure_transport = getattr(tools, "_ensure_channel_transport", None)
    if callable(ensure_transport):
        try:
            ensure_transport(channel)
        except Exception:
            pass
    send = getattr(router, "send", None)
    if not callable(send):
        delivery_result = _mvp_delivery_result(
            {"success": False, "error": "channel_router.send is unavailable"},
            status="send_failed",
            channel=channel,
            target_ref=target_ref,
            error="channel_router.send is unavailable",
            idempotency_key=idempotency_key,
        )
        _mvp_record_delivery_recovery(mind, request_id=request_id, target_ref=target_ref, delivery_result=delivery_result)
        return {
            "success": False,
            "approval_status": "send_failed",
            "delivery_result": delivery_result,
            "error": delivery_result.get("error", "send failed"),
        }

    circuit = _mvp_delivery_circuit_breaker(mind).check(target_ref=target_ref)
    if circuit.get("open"):
        delivery_result = _mvp_delivery_circuit_open_result(
            channel=channel,
            target_ref=target_ref,
            circuit=circuit,
            idempotency_key=idempotency_key,
        )
        _mvp_record_route_memory(
            mind,
            capability_id=str(action.get("capability_id") or "send_message"),
            target=action.get("target") if isinstance(action.get("target"), dict) else {"type": "channel", "ref": target_ref},
            route="channel_send",
            outcome="failed",
        )
        _project_mvp_send_state(
            mind,
            request_id,
            entry_data,
            status="send_failed",
            delivery_result=delivery_result,
            error=str(delivery_result.get("error") or "send failed"),
        )
        return {
            "success": False,
            "approval_status": "send_failed",
            "delivery_result": delivery_result,
            "error": delivery_result.get("error", "send failed"),
        }

    _project_mvp_send_state(mind, request_id, entry_data, status="sending")

    sent_at = _mvp_approval_now_iso()
    send_kwargs = {
        "channel": channel,
        "channel_id": send_channel_id,
        "text": text,
        "metadata": {
            "source": "mvp_runtime",
            "approval_request_id": int(request_id),
            "source_id": entry_data.get("source_id", ""),
        },
    }
    if attachments:
        send_kwargs["attachments"] = attachments
    reply_to = str(action.get("reply_to") or "").strip()
    if reply_to:
        send_kwargs["reply_to"] = reply_to
    # I17 «ровно один раз»: ключ доходит до роутера и транспорта. Ключ ревизии
    # (адресат, текст, номер) одинаков у разных запросов с одним текстом одному
    # адресату — роутеру он уходит ограниченным запросом, иначе второе «Ок»
    # не уйдёт, а получит результат первого.
    send_kwargs["idempotency_key"] = f"{int(request_id)}:{idempotency_key}"
    result = send(**send_kwargs)
    if not isinstance(result, dict):
        result = {"success": bool(result), "result": result}
    success = bool(result.get("success"))
    message_id = str(result.get("message_id") or result.get("id") or "")
    verification = None
    status = "sent" if success else "send_failed"
    verified_at = ""
    error = "" if success else str(result.get("error") or "send failed")
    if success:
        verification = _mvp_verify_delivery(
            router,
            channel=channel,
            channel_id=send_channel_id,
            message_id=message_id,
            text=text,
        )
        if verification.get("verified"):
            status = "verified"
            verified_at = str(verification.get("matched_at") or _mvp_approval_now_iso())
        else:
            error = str(verification.get("reason") or "")
    delivery_result = _mvp_delivery_result(
        result,
        status=status,
        channel=channel,
        target_ref=target_ref,
        sent_at=sent_at if success else "",
        verified_at=verified_at,
        error=error,
        idempotency_key=idempotency_key,
        verification=verification,
    )
    if success:
        _mvp_record_delivery_success(mind, target_ref=target_ref)
    else:
        _mvp_record_delivery_recovery(mind, request_id=request_id, target_ref=target_ref, delivery_result=delivery_result)
    _mvp_record_route_memory(
        mind,
        capability_id=str(action.get("capability_id") or "send_message"),
        target=action.get("target") if isinstance(action.get("target"), dict) else {"type": "channel", "ref": target_ref},
        route="channel_send",
        outcome="ok" if success else "fail",
    )
    _mvp_record_route_memory(
        mind,
        capability_id=str(action.get("capability_id") or "send_message"),
        target=action.get("target") if isinstance(action.get("target"), dict) else {"type": "channel", "ref": target_ref},
        route="channel_send",
        outcome="delivered" if status == "verified" else ("sent" if success else "failed"),
    )
    if success and str(entry_data.get("draft_origin") or "") == "inbound_followup":
        _mvp_record_route_memory(
            mind,
            capability_id=str(action.get("capability_id") or "send_message"),
            target=action.get("target") if isinstance(action.get("target"), dict) else {"type": "channel", "ref": target_ref},
            route="channel_followup",
            outcome="replied",
        )

    ledger = getattr(tools, "resource_operations", None)
    append_call = getattr(ledger, "append_call", None)
    if callable(append_call):
        try:
            append_call(
                operation_id=f"mvp_approval|{request_id}|{idempotency_key}",
                source="mvp_runtime",
                event_type="approved_side_effect",
                tool_name="channel_router.send",
                capability_id=str(action.get("capability_id") or "send_message"),
                target=action.get("target") or {"type": "channel", "ref": f"{channel}:{channel_id}"},
                route="channel_send",
                outcome="ok" if success else "failed",
                side_effects=True,
                requires_approval=True,
                approval_request_id=int(request_id),
                delivery_result=delivery_result,
                recorded_at=time.time(),
            )
        except Exception:
            pass

    _project_mvp_send_state(
        mind,
        request_id,
        entry_data,
        status=status,
        delivery_result=delivery_result,
        error=error,
    )
    _mvp_register_inbound_followup(mind, request_id, entry_data, delivery_result)

    return {
        "success": success,
        "approval_status": status,
        "delivery_result": delivery_result,
        "error": "" if success else delivery_result.get("error", "send failed"),
    }


# Chain source constants for feed entries
_CHAIN_USER = {"type": "user", "id": None, "title": "Пользователь"}


def _is_hidden_channel_key(channel_key: str) -> bool:
    return str(channel_key or "").strip().lower().startswith("max:")


_HUMAN_TARGET_KINDS = {"dm", "direct", "private", "contact", "person", "user"}
_NON_PERSON_TARGET_KINDS = {"group", "channel", "folder", "topic", "forum", "bot", "service"}
_RAW_HUMAN_METADATA_KEYS = {
    "chat_id",
    "chat_ref",
    "email",
    "handle",
    "phone",
    "phone_number",
    "raw",
    "raw_handle",
    "raw_pii",
    "raw_value",
    "telegram_id",
    "username",
    "user_id",
}
_SAFE_HUMAN_METADATA_KEYS = {
    "confidence",
    "conversation_blacklisted",
    "identifier_type",
    "identity_confidence",
    "person_id",
    "person_state",
    "pii_ref",
    "status",
    "value_hmac",
    "value_redacted",
}
_TARGET_STALE_SECONDS = 168 * 60 * 60


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_text(value):
    return str(value or "").strip()


def _channel_account_identity(channel_key, root):
    root_data = (root or {}).get("data", {}) if isinstance(root, dict) else {}
    metadata = root_data.get("metadata", {}) if isinstance(root_data.get("metadata"), dict) else {}
    title = _safe_text((root or {}).get("title") if isinstance(root, dict) else "")
    key = _safe_text(channel_key or root_data.get("channel_key"))
    display = (
        _safe_text(metadata.get("account_label"))
        or _safe_text(metadata.get("display_label"))
        or title
        or key
    )
    if not display:
        display = "Unknown account"
    return {
        "channel_key": key,
        "display_label": display,
        "root_label": title or key,
        "preference": _safe_text(metadata.get("account_preference") or metadata.get("selected_account")),
    }


def _normalized_channel_label(channel_key, display_label=""):
    key = _safe_text(channel_key)
    label = _safe_text(display_label)
    if key.startswith("telegram:"):
        parts = [part for part in key.split(":") if part]
        if len(parts) >= 3:
            return f"Telegram / {label or parts[-1]}"
        if len(parts) >= 2:
            return f"Telegram / {parts[1]}"
        return "Telegram"
    if label:
        return label
    return key


def _target_health_for_subchannel(data, root_data):
    d = data if isinstance(data, dict) else {}
    root = root_data if isinstance(root_data, dict) else {}
    metadata = d.get("metadata", {}) if isinstance(d.get("metadata"), dict) else {}
    root_meta = root.get("metadata", {}) if isinstance(root.get("metadata"), dict) else {}
    capabilities = d.get("capabilities", {}) if isinstance(d.get("capabilities"), dict) else {}
    last_message_at = _as_float(d.get("last_message_at"), 0.0)
    now = time.time()
    stale = last_message_at <= 0 or (now - last_message_at) > _TARGET_STALE_SECONDS
    root_auth = _safe_text(root_meta.get("auth_state") or root_meta.get("auth_status")).lower()
    target_state = _safe_text(metadata.get("health") or metadata.get("status")).lower()
    blocked = bool(d.get("blocked") or metadata.get("blocked") or target_state == "blocked")
    readonly = bool(d.get("is_readonly") or capabilities.get("can_send") is False)
    if blocked:
        status = "blocked"
        reason = "target is blocked"
    elif root_auth in {"auth_required", "needs_code", "no_credentials", "not_authenticated"}:
        status = "auth_required"
        reason = root_auth
    elif readonly:
        status = "readonly"
        reason = "target is read-only"
    elif stale:
        status = "stale"
        reason = "no recent activity" if last_message_at <= 0 else "last activity is older than 168h"
    elif capabilities.get("can_send") is True or d.get("kind") in {"group", "dm", "direct", "private", "chat"}:
        status = "available"
        reason = "ok"
    else:
        status = "unknown"
        reason = "sendability is unknown"
    return {
        "status": status,
        "reason": reason,
        "stale": bool(stale),
        "last_message_at": last_message_at,
        "refreshed_at": _as_float(root.get("subchannels_synced_at"), 0.0),
    }


def _is_human_target_kind(kind, metadata):
    normalized = _safe_text(kind).lower()
    if normalized in _HUMAN_TARGET_KINDS:
        return True
    if normalized in _NON_PERSON_TARGET_KINDS:
        return False
    if not isinstance(metadata, dict):
        return False
    human_markers = {"person_id", "person_candidates", "value_hmac", "pii_ref", "value_redacted"}
    return any(key in metadata for key in human_markers)


def _safe_human_metadata(metadata):
    if not isinstance(metadata, dict):
        return {}
    out = {}
    for key, value in metadata.items():
        normalized = _safe_text(key).lower()
        if normalized in _RAW_HUMAN_METADATA_KEYS:
            continue
        if normalized in _SAFE_HUMAN_METADATA_KEYS:
            out[key] = value
        elif normalized == "person_candidates" and isinstance(value, list):
            out[key] = _safe_person_target_candidates(value)
    return out


def _resolver_target_identity(mind, *, title, kind, metadata):
    resolver = getattr(mind, "person_resolver", None)
    resolve = getattr(resolver, "channel_target_identity", None)
    if not callable(resolve):
        return {}
    try:
        result = resolve(kind=kind, title=title, metadata=_safe_human_metadata(metadata))
    except Exception:
        return {}
    return result if isinstance(result, dict) else {}


def _target_identity_for_subchannel(mind, title, data):
    d = data if isinstance(data, dict) else {}
    metadata = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
    kind = _safe_text(d.get("kind")).lower()
    title_text = _safe_text(title) or _safe_text(d.get("channel_key")) or "Target"
    is_human = _is_human_target_kind(kind, metadata)

    if not is_human:
        state = "not_person"
        if kind == "bot":
            state = "bot"
        elif kind == "service":
            state = "service"
        return {
            "kind": kind or "channel",
            "person_state": state,
            "display_label": title_text,
            "is_single_person": False,
            "conversation_blacklisted": False,
            "confidence": 0.0,
            "source": "channel_metadata",
        }

    candidates = metadata.get("person_candidates") if isinstance(metadata.get("person_candidates"), list) else []
    if len(candidates) > 1:
        return {
            "kind": kind or "dm",
            "person_state": "ambiguous",
            "display_label": "Ambiguous person target",
            "is_single_person": True,
            "conversation_blacklisted": False,
            "confidence": 0.0,
            "candidate_count": len(candidates),
            "redacted_identifier": _safe_text(metadata.get("value_redacted")),
            "source": "person_resolver",
        }

    resolved = _resolver_target_identity(mind, title=title_text, kind=kind or "dm", metadata=metadata)
    if resolved:
        return resolved

    person_id = _safe_text(metadata.get("person_id"))
    if not person_id and len(candidates) == 1 and isinstance(candidates[0], dict):
        person_id = _safe_text(candidates[0].get("person_id"))
    confidence = max(_as_float(metadata.get("identity_confidence"), 0.0), _as_float(metadata.get("confidence"), 0.0))
    blacklisted = bool(metadata.get("conversation_blacklisted"))
    label = "Unknown person"
    state = "unknown"

    return {
        "kind": kind or "dm",
        "person_state": state,
        "display_label": label,
        "is_single_person": True,
        "person_id": person_id,
        "conversation_blacklisted": blacklisted,
        "confidence": confidence,
        "redacted_identifier": _safe_text(metadata.get("value_redacted")),
        "identifier_type": _safe_text(metadata.get("identifier_type")),
        "pii_ref": _safe_text(metadata.get("pii_ref")),
        "value_hmac": _safe_text(metadata.get("value_hmac")),
        "source": "person_resolver_unavailable" if person_id else "channel_metadata",
    }


def _safe_person_target_candidates(value):
    if not isinstance(value, list):
        return []
    allowed = {
        "confidence",
        "conversation_blacklisted",
        "display_label",
        "display_name",
        "identity_confidence",
        "person_id",
        "person_state",
        "status",
        "value_redacted",
    }
    out = []
    for item in value:
        if not isinstance(item, dict):
            continue
        safe = {key: item.get(key) for key in allowed if item.get(key) not in (None, "")}
        if safe:
            out.append(safe)
    return out


def _build_mvp_channel_target_provider(mind):
    class _Provider:
        def resolve_send_target(self, target):
            target_ref = _safe_text(getattr(target, "ref", target))
            if target_ref.startswith("person:"):
                resolved = _resolve_mvp_person_send_target(mind, target_ref.split(":", 1)[1])
                if resolved:
                    return resolved
            tools = getattr(mind, "tools", None)
            store = getattr(tools, "channel_store", None)
            getter = getattr(store, "get_subchannel", None)
            if not callable(getter) or not target_ref:
                return {}
            try:
                subchannel = getter(target_ref)
            except Exception:
                return {}
            if not isinstance(subchannel, dict):
                return {}
            data = subchannel.get("data", {}) or {}
            if not isinstance(data, dict):
                return {}
            identity = _target_identity_for_subchannel(mind, subchannel.get("title", ""), data)
            metadata = data.get("metadata", {}) if isinstance(data.get("metadata"), dict) else {}
            candidates = _safe_person_target_candidates(metadata.get("person_candidates"))
            parent_key = _safe_text(data.get("parent_channel_key"))
            if not parent_key:
                channel_key = _safe_text(data.get("channel_key") or subchannel.get("channel_key"))
                parts = channel_key.split(":")
                if len(parts) >= 2:
                    parent_key = f"{parts[0]}:{parts[1]}"
            root = None
            root_getter = getattr(store, "get_channel", None)
            if parent_key and callable(root_getter):
                try:
                    root = root_getter(parent_key)
                except Exception:
                    root = None
            root_data = root.get("data", {}) if isinstance(root, dict) else {}
            health = _target_health_for_subchannel(data, root_data)
            if identity.get("is_single_person"):
                target_label = identity.get("display_label") or subchannel.get("title") or target_ref
            else:
                target_label = _normalized_channel_label(target_ref, identity.get("display_label") or subchannel.get("title") or "")
            return {
                "target_label": target_label,
                "target_identity": identity,
                "account_identity": _channel_account_identity(parent_key, root) if parent_key else {},
                "target_health": health,
                "is_readonly": health.get("status") == "readonly",
                "capabilities": data.get("capabilities", {}) if isinstance(data.get("capabilities"), dict) else {},
                "candidates": candidates,
                "ambiguous": identity.get("person_state") == "ambiguous" or len(candidates) > 1,
            }

    return _Provider()


def _resolve_mvp_person_send_target(mind, person_query):
    query = _safe_text(person_query)
    if not query:
        return {}
    resolver = getattr(mind, "person_resolver", None)
    resolve_target = getattr(resolver, "resolve_channel_send_target", None)
    if callable(resolve_target):
        try:
            resolved = resolve_target(query)
        except Exception:
            resolved = None
        if isinstance(resolved, dict) and resolved:
            return resolved
    tools = getattr(mind, "tools", None)
    em = getattr(mind, "entity_manager", None) or getattr(tools, "entity_manager", None)
    if em is None:
        return {
            "target_label": query,
            "target_identity": {"person_state": "unknown", "display_label": query},
            "ambiguous": True,
            "candidates": [],
        }
    try:
        from tools import person_read_model

        db_search = getattr(getattr(em, "db", None), "search_person_search", None)
        get_entry = getattr(em, "get_entry", None)
        if callable(db_search) and callable(get_entry):
            candidates = person_read_model.person_search(query, db_search=db_search, get_entry=get_entry, limit=3)
        else:
            candidates = []
    except Exception:
        candidates = []
    if len(candidates) > 1:
        return {
            "target_label": query,
            "target_identity": {
                "person_state": "ambiguous",
                "display_label": query,
                "candidate_count": len(candidates),
            },
            "candidates": _safe_person_target_candidates(candidates),
            "ambiguous": True,
        }
    if len(candidates) == 1:
        candidate = candidates[0]
        person_id = _safe_text(candidate.get("person_id"))
        target_ref = _mvp_person_policy_target_ref(em, person_id)
        identity = {
            "person_state": "known_person",
            "display_label": _safe_text(candidate.get("display_name") or query),
            "person_id": person_id,
            "conversation_blacklisted": bool(candidate.get("conversation_blacklisted")),
            "confidence": _as_float(candidate.get("identity_confidence"), 0.0),
            "redacted_identifier": _safe_text(candidate.get("value_redacted")),
        }
        return {
            "target_label": identity["display_label"] or query,
            "target_identity": {key: value for key, value in identity.items() if value not in ("", None)},
            "resolved_target_ref": target_ref,
            "ambiguous": not bool(target_ref),
            "candidates": [] if target_ref else _safe_person_target_candidates(candidates),
        }
    return {
        "target_label": query,
        "target_identity": {"person_state": "unknown", "display_label": query},
        "ambiguous": True,
        "candidates": [],
    }


def _mvp_person_policy_target_ref(entity_manager, person_id):
    if entity_manager is None or not person_id:
        return ""
    try:
        result = entity_manager.list_entries("person_policy", fields=["*"], limit=0) or {}
    except TypeError:
        try:
            result = entity_manager.list_entries("person_policy", fields=["*"]) or {}
        except Exception:
            return ""
    except Exception:
        return ""
    for item in result.get("items", []) or []:
        data = item.get("data") if isinstance(item, dict) else None
        if not isinstance(data, dict) or _safe_text(data.get("person_id")) != _safe_text(person_id):
            continue
        for route in data.get("preferred_channels") or []:
            if isinstance(route, dict):
                target_ref = _safe_text(route.get("target_ref"))
                if target_ref and not target_ref.startswith("telegram:@"):
                    return target_ref
        route = data.get("last_successful_route")
        if isinstance(route, dict):
            target_ref = _safe_text(route.get("target_ref"))
            if target_ref and not target_ref.startswith("telegram:@"):
                return target_ref
    return ""


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ── Сетевая граница GUI (ARCH-1533, T-1538) ──
#
# По умолчанию сервер слушает только петлю. LAN-доступ включается явно
# (`--allow-lan` либо `KOAN_GUI_ALLOW_LAN=1`) и защищён токеном сессии,
# который минтится на процесс, печатается один раз в консоль и в log.* не пишется.

_LOOPBACK = frozenset({"127.0.0.1", "::1"})
_TOKEN_QUERY_RE = re.compile(r"(?i)(token=)[^&\s]*")


def _allow_lan_enabled(flag: bool = False) -> bool:
    """Логическое ИЛИ CLI-флага и переменной окружения KOAN_GUI_ALLOW_LAN=1."""
    return bool(flag) or os.environ.get("KOAN_GUI_ALLOW_LAN", "") == "1"


def _gui_bind_host(allow_lan: bool) -> str:
    """Хост бинда — ровно бинарный выбор, сырой --host не заводится намеренно."""
    return "0.0.0.0" if allow_lan else "127.0.0.1"


def _mint_session_token(allow_lan: bool):
    """Токен сессии для LAN-доступа; без allow_lan токена нет — подключиться неоткуда."""
    return secrets.token_urlsafe(32) if allow_lan else None


def _redact_token(text: str) -> str:
    """Скрыть значение token=... в строке запроса перед записью в лог."""
    return _TOKEN_QUERY_RE.sub(r"\1***", text)


class BoundedThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """HTTP server with a cap on concurrent handler threads.

    Prevents unbounded thread growth from GUI polling and avoids silent
    connection resets when ``threading.Thread.start()`` fails under memory
    pressure (``can't start new thread``).
    """

    daemon_threads = True
    allow_reuse_address = True
    thread_spawn_errors = 0

    def __init__(self, *args, max_workers: int = 48, **kwargs):
        super().__init__(*args, **kwargs)
        self._max_workers = max(8, int(max_workers))
        self._thread_semaphore = threading.BoundedSemaphore(self._max_workers)

    def process_request(self, request, client_address):
        if not self._thread_semaphore.acquire(blocking=False):
            try:
                request.close()
            except Exception:
                pass
            return
        try:
            t = threading.Thread(
                target=self._process_request_bounded,
                args=(request, client_address),
                daemon=self.daemon_threads,
            )
            t.start()
        except RuntimeError as exc:
            self._thread_semaphore.release()
            self.thread_spawn_errors += 1
            log.warn(
                "gui",
                f"HTTP handler thread spawn failed (#{self.thread_spawn_errors}): {exc}",
            )
            try:
                request.close()
            except Exception:
                pass

    def _process_request_bounded(self, request, client_address):
        try:
            self.process_request_thread(request, client_address)
        finally:
            self._thread_semaphore.release()


# ── Activity Log (кольцевой буфер последних действий) ──
class ActivityLog:
    """Буфер последних действий Koan для отображения в GUI."""

    def __init__(self, maxlen=500):
        self._log = collections.deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def push(self, action_type: str, detail: str, extra: dict = None):
        entry = {
            "ts": time.time(),
            "time": time.strftime("%H:%M:%S"),
            "type": action_type,
            "detail": detail,
        }
        if extra:
            entry.update(extra)
        with self._lock:
            self._log.append(entry)

    def recent(self, n=20):
        with self._lock:
            return list(self._log)[-n:]

    def last(self):
        with self._lock:
            return self._log[-1] if self._log else None


class KoanGUIHandler(
    CalibrationHandlersMixin,
    InboxHandlersMixin,
    BetaFeedbackHandlersMixin,
    PrivacyHandlersMixin,
    BodyServicesHandlersMixin,
    ToolCardHandlersMixin,
    OnboardingHandlersMixin,
    ConnectionHandlersMixin,
    ResourceGraphHandlersMixin,
    IdentityGraphHandlersMixin,
    MonitoringHandlersMixin,
    SettingsHandlersMixin,
    EntityHandlersMixin,
    StackHandlersMixin,
    ConversationsHandlersMixin,
    BaseHTTPRequestHandler,
):
    """HTTP-обработчик для GUI Koan."""

    def log_message(self, fmt, *args):
        log.data("gui", "http", _redact_token(str(args[0])) if args else "")

    @property
    def mind(self) -> KoanConsciousness:
        return self.server.mind

    # ── Helpers ──

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse_start(self):
        self._sse_broken = False
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

    def _sse(self, data):
        if getattr(self, '_sse_broken', False):
            return
        try:
            msg = f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
            self.wfile.write(msg.encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            self._sse_broken = True
            log.data("gui", "feed", "клиент отключился")

    def _sse_keepalive(self):
        """Send SSE comment as keepalive to prevent client timeout."""
        if getattr(self, '_sse_broken', False):
            return
        try:
            self.wfile.write(b": keepalive\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            self._sse_broken = True

    def _sse_keepalive_ctx(self, interval=5):
        """Context manager: sends SSE keepalive every `interval` seconds in background."""
        import contextlib

        stop = threading.Event()

        def _heartbeat():
            while not stop.wait(interval):
                if getattr(self, '_sse_broken', False):
                    break
                self._sse_keepalive()

        t = threading.Thread(target=_heartbeat, daemon=True)

        @contextlib.contextmanager
        def _ctx():
            t.start()
            try:
                yield
            finally:
                stop.set()
                t.join(timeout=2)

        return _ctx()

    def _body(self):
        if urlparse(self.path).path == "/api/chat":
            from user_image_ingress import MAX_HTTP_BYTES, UserImageError
            # No read may precede framing validation, including duplicate headers.
            lengths = self.headers.get_all("Content-Length", [])
            if self.headers.get_all("Transfer-Encoding", []):
                self.close_connection = True
                raise UserImageError(400, "chat_framing")
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
                self.close_connection = True
                raise UserImageError(400, "chat_framing")
            # Bound digit count before int conversion as well as the body read.
            if len(lengths[0]) > 10 or int(lengths[0]) > MAX_HTTP_BYTES:
                self.close_connection = True
                raise UserImageError(413, "chat_too_large")
            length = int(lengths[0])
            raw = None
            try:
                raw = self.rfile.read(length)
                if len(raw) != length:
                    self.close_connection = True
                    raise UserImageError(400, "chat_json")
                def unique_object(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError("duplicate key")
                        result[key] = value
                    return result
                def invalid_constant(value):
                    raise ValueError("invalid JSON constant")
                return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                                  parse_constant=invalid_constant)
            except (UnicodeError, ValueError, RecursionError):
                raise UserImageError(400, "chat_json") from None
            finally:
                raw = None
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        return json.loads(raw)

    # ── Сетевая граница (ARCH-1533) ──
    #
    # CORS-заголовка нет ни в одном ответе намеренно: SPA раздаёт тот же
    # процесс (same-origin), а легитимного кросс-origin потребителя в дереве нет.
    # Появится — отдельная карточка с allowlist, не возврат «*».

    def _is_loopback_peer(self) -> bool:
        """Петлевая часть гейта — переиспользуется более строгими гейтами
        (credential reveal по ARCH-1092 зовёт ИМЕННО её, а не _gui_access_ok)."""
        try:
            return self.client_address[0] in _LOOPBACK
        except (AttributeError, IndexError, TypeError):
            return False

    def _gui_access_ok(self) -> bool:
        """Гейт сетевой границы: петля — всегда; LAN — только при allow_lan,
        статика без токена, /api/* — по токену сессии."""
        if self._is_loopback_peer():
            return True
        if not getattr(self.server, "allow_lan", False):
            return False
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            return True  # оболочка страницы и статика — чтобы было с чего ввести токен
        expected = getattr(self.server, "session_token", None)
        if not expected:
            return False
        presented = (self.headers.get("Authorization", "") or "").strip()
        presented = presented.removeprefix("Bearer ").strip()
        if not presented and getattr(self, "command", "") == "GET":
            # EventSource не умеет заголовков — для GET допускается ?token=…
            presented = (parse_qs(parsed.query).get("token") or [""])[0]
        if not presented:
            return False
        return hmac.compare_digest(
            presented.encode("utf-8", "replace"), str(expected).encode("utf-8")
        )

    def _redirect(self, location: str, status: int = 308):
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve_file(self, name, ctype):
        if getattr(sys, "frozen", False):
            gui_dir = Path(sys.executable).parent / "gui"
        else:
            gui_dir = Path(__file__).parent / "gui"
        fp = gui_dir / name
        if not fp.exists():
            self.send_error(404, f"Not found: {name}")
            return
        body = fp.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ── Routing ──

    def do_OPTIONS(self):
        if not self._gui_access_ok():
            self.send_error(403)
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        if not self._gui_access_ok():
            self.send_error(403)
            return
        p = urlparse(self.path).path
        if p in ("/calibration", "/calibration/queue", "/calibration/report",
                 "/calibration/propose", "/calibration/frame",):
            return self._h_calibration()
        qs = parse_qs(urlparse(self.path).query)
        routes = {
            "/": lambda: self._serve_file("index.html", "text/html"),
            "/index.html": lambda: self._serve_file("index.html", "text/html"),
            "/debug/kernel": lambda: self._serve_file("index.html", "text/html"),
            "/api/status": self._h_status,
            "/api/runtime/health": self._h_runtime_health,
            "/api/ui/manifest": self._h_ui_manifest,
            "/api/body/services": self._h_body_services,
            "/api/ui/bundle/manifest": self._h_ui_bundle_manifest,
            "/api/model/profiles": self._h_model_profiles,
            "/api/reflections": self._h_reflections,
            "/api/reflections/pending": self._h_reflections_pending,
            "/api/chat/mode": self._h_chat_mode,
            "/api/tasks": self._h_tasks,
            "/api/context": self._h_context,
            "/api/events": self._h_events,
            "/api/tools": self._h_tools,
            "/api/tools/schemas": self._h_tools_schemas,
            "/api/tools/card": self._h_tool_card,
            "/api/projects": self._h_projects,
            "/api/activity": self._h_activity,
            "/api/activity-log": self._h_activity_log,
            "/api/device-activity": self._h_device_activity,
            "/api/conversations": self._h_conversations_list,
            "/api/entities/types": self._h_entity_types,
            "/api/reviews": self._h_reviews,
            "/api/reviews/pending": self._h_reviews_pending,
            "/api/user-requests": self._h_user_requests,
            "/api/inbox/feed": self._h_inbox_feed,
            "/api/feed": self._h_feed,
            "/api/feed/tags": self._h_feed_tags,
            "/api/feed/widget": self._h_feed_widget,
            "/api/topic_search": self._h_topic_search,
            "/api/contexts": self._h_contexts,
            "/api/balance": self._h_balance_get,
            "/api/feature_flags": self._h_feature_flags_get,
            "/api/power": self._h_power_get,
            "/api/agent_style": self._h_agent_style_get,
            "/api/mode_models": self._h_mode_models_get,
            "/api/modes/list": self._h_modes_list,
            "/api/action_groups": self._h_action_groups_get,
            "/api/model_pools": self._h_model_pools_get,
            "/api/model_stats": self._h_model_stats,
            "/api/lifecycle_stats": self._h_lifecycle_stats,
            "/api/metrics/person": self._h_person_metrics,
            "/api/ollama/models": self._h_ollama_models,
            "/api/stacks": self._h_stacks,
            "/api/insights": self._h_insights,
            "/api/tool_guard": self._h_tool_guard,
            "/api/tool_stats": self._h_tool_stats,
            "/api/error_stats": self._h_error_stats,
            "/api/token_stats": self._h_token_stats,
            "/api/vector_stats": self._h_vector_stats,
            "/api/vector_config": self._h_vector_config_get,
            "/api/stt_config": self._h_stt_config_get,
            "/api/graph_model_policy": self._h_graph_model_policy_get,
            "/api/vector_recall": self._h_vector_recall,
            "/api/rag/status": self._h_rag_status,
            "/api/queue": self._h_queue_status,
            "/api/readiness/current": self._h_readiness_current, "/api/gui/screenshot": self._h_gui_screenshot,
            "/api/onboarding/state": self._h_onboarding_state,
            "/api/privacy/state": self._h_privacy_state,
            "/api/connections/health": self._h_connections_health,
            "/api/resource-graph/health": self._h_resource_graph_health,
            "/api/resource-graph/content-memory": self._h_resource_graph_content_memory,
            "/api/resource-graph/graph": self._h_resource_graph_view,
            "/api/resource-graph/surface-screenshots": self._h_resource_graph_surface_screenshots,
            "/api/resource-graph/picture": self._h_resource_graph_picture,
            "/api/resource-graph/candidate-picture": self._h_resource_graph_candidate_picture,
            "/api/resource-graph/candidate-history": self._h_resource_graph_candidate_history,
            "/api/identity-graph/health": self._h_identity_graph_health,
            "/api/data/file": self._h_data_file,
            "/api/last-prompt": self._h_last_prompt,
            "/api/copilot_queue": self._h_copilot_queue_get,
            "/api/copilot_context": self._h_copilot_context,
            "/api/channels": self._h_channels,
            "/api/channels/capabilities": self._h_channels_capabilities,
            "/api/channels/connection_status": self._h_channels_connection_status,
            "/api/presence/sse": self._h_presence_sse,
            "/api/presence/snapshot": self._h_presence_snapshot,
        }
        handler = routes.get(p)
        if handler:
            handler()
        elif p == "/api/world-facts/identity_migration_preview":
            self._h_world_fact_identity_migration_preview()
        elif p == "/api/persons":
            self._h_persons(qs)
        elif p.startswith("/api/person/") and p.endswith("/forget_preview"):
            self._h_person_forget_preview(p)
        elif p.startswith("/api/person/") and p.endswith("/state_history"):
            self._h_person_state_history(p)
        elif p.startswith("/api/person/"):
            self._h_person_detail(p)
        elif p.startswith("/api/channels/") and p.endswith("/subchannels"):
            self._h_channel_subchannels(p, qs)
        elif p.startswith("/api/subchannels/") and p.endswith("/actions"):
            self._h_subchannel_actions(p)
        elif p.startswith("/api/channels/") and p.endswith("/messages"):
            self._h_channel_messages(p, qs)
        elif p.startswith("/api/stacks/") and p.endswith("/items"):
            self._h_stack_items(p)
        elif p.startswith("/api/entities/"):
            self._route_entity_get(p, qs)
        elif p.startswith("/js/") or p.startswith("/css/") or p.startswith("/vendor/") or (
            "/" not in p[1:] and Path(p).suffix in (".js", ".css")
        ):
            name = p.lstrip("/")
            ext_map = {".js": "text/javascript", ".css": "text/css", ".md": "text/markdown"}
            ext = Path(name).suffix
            ctype = ext_map.get(ext, "application/octet-stream")
            self._serve_file(name, ctype)
        else:
            self.send_error(404)

    def do_POST(self):
        if not self._gui_access_ok():
            self.send_error(403)
            return
        p = urlparse(self.path).path
        if p in ("/calibration/label",):
            return self._h_calibration()
        routes = {
            "/api/resource-graph/temporary-delete": self._h_resource_graph_temporary_delete,
            "/api/chat": self._h_chat,
            "/api/chat/control": self._h_chat_control,
            "/api/chat/mode": self._h_chat_mode,
            "/api/act": self._h_act,
            "/api/feed/send": self._h_feed_send,
            "/api/model/switch": self._h_model_switch,
            "/api/cloud/check": self._h_cloud_check,
            "/api/cloud/add_profile": self._h_cloud_add_profile,
            "/api/focus": self._h_focus,
            "/api/unfocus": self._h_unfocus,
            "/api/command": self._h_command,
            "/api/tasks/create": self._h_task_create,
            "/api/tasks/update": self._h_task_update,
            "/api/tasks/delete": self._h_task_delete,
            "/api/reflections/approve": self._h_reflection_approve,
            "/api/reflections/reject": self._h_reflection_reject,
            "/api/conversations/save": self._h_conv_save,
            "/api/conversations/load": self._h_conv_load,
            "/api/conversations/delete": self._h_conv_delete,
            "/api/user-requests/answer": self._h_user_request_answer,
            "/api/user-requests/draft-action": self._h_user_request_draft_action,
            "/api/user-requests/cleanup-legacy-mvp-send-approvals": self._h_user_request_cleanup_legacy_mvp_send_approvals,
            "/api/person/channel-link-review": self._h_person_channel_link_review,
            "/api/digest/run": self._h_digest_run,
            "/api/modes/run": self._h_mode_run,
            "/api/balance": self._h_balance_set,
            "/api/feature_flags": self._h_feature_flags_set,
            "/api/power": self._h_power_set,
            "/api/agent_style": self._h_agent_style_set,
            "/api/mode_models": self._h_mode_models_set,
            "/api/group_models": self._h_group_models_set,
            "/api/model_pools": self._h_model_pools_set,
            "/api/model_pools/validate": self._h_model_pools_validate,
            "/api/settings/profile/delete": self._h_profile_delete,
            "/api/language": self._h_language_set,
            "/api/stacks/item/update": self._h_stack_item_update,
            "/api/stacks/item/delete": self._h_stack_item_delete,
            "/api/stacks/toggle": self._h_stack_toggle,
            "/api/stacks/weights": self._h_stack_weights,
            "/api/stacks/interval": self._h_stack_interval,
            "/api/vector_reindex": self._h_vector_reindex,
            "/api/vector_config": self._h_vector_config_set,
            "/api/stt_config": self._h_stt_config_set,
            "/api/graph_model_policy": self._h_graph_model_policy_set,
            "/api/idle": self._h_idle,
            "/api/ui/validate": self._h_ui_validate,
            "/api/body/services/eyes": self._h_body_eyes,
            "/api/body/services/assembly": self._h_body_assembly,
            "/api/tools/promote": self._h_tool_promote,
            "/api/tool_call": self._h_tool_call,
            "/api/ask_user/respond": self._h_ask_user_respond,
            "/api/copilot_queue/complete": self._h_copilot_queue_complete,
            "/api/onboarding/step": self._h_onboarding_step,
            "/api/onboarding/complete": self._h_onboarding_complete,
            "/api/connections/test": self._h_connections_test,
            "/api/connections/telegram-auth": self._h_connections_telegram_auth,
            "/api/connections/email-auth": self._h_connections_email_auth,
            "/api/connections/add-email-channel": self._h_connections_add_email_channel,
            "/api/connections/reconnect": self._h_connections_reconnect,
            "/api/connections/recovery-request": self._h_connections_recovery_request,
            "/api/connections/revoke": self._h_connections_revoke,
            "/api/relay/setup": self._h_relay_setup,
            "/api/privacy/forget-person": self._h_privacy_forget_person,
            "/api/privacy/forget-channel": self._h_privacy_forget_channel,
            "/api/privacy/revoke-channel": self._h_privacy_revoke_channel,
            "/api/privacy/export-diagnostics": self._h_privacy_export_diagnostics,
            "/api/beta-feedback/submit": self._h_beta_feedback_submit,
        }
        handler = routes.get(p)
        if handler:
            handler()
        elif p == "/api/world-facts/identity_migration_action":
            self._h_world_fact_identity_migration_action()
        elif p.startswith("/api/person/") and p.endswith("/action"):
            self._h_person_action(p)
        elif p.startswith("/api/channels/") and (p.endswith("/send") or p.endswith("/read")):
            self._h_channel_post(p)
        elif p.startswith("/api/subchannels/") and "/actions/" in p:
            self._h_subchannel_action_post(p)
        elif p.startswith("/api/entities/"):
            self._route_entity_post(p)
        else:
            self.send_error(404)

    # Status/diagnostics/vector handlers → gui_handlers/monitoring.py (MonitoringHandlersMixin)
    # Settings/model handlers → gui_handlers/settings.py (SettingsHandlersMixin)

    def _show_resource_learn_activity_enabled(self) -> bool:
        reflections = getattr(self.mind.tools, "reflections", None)
        balancer = getattr(reflections, "_balancer", None)
        return bool(getattr(balancer, "show_resource_learn_activity", True))

    def _h_tasks(self):
        try:
            qs = parse_qs(urlparse(self.path).query)
            source_filter = (qs.get("source", [""])[0] or "").strip()
            exclude_source = (qs.get("exclude_source", [""])[0] or "").strip()
            show_resource_learn = self._show_resource_learn_activity_enabled()
            tasks = [normalize_task_for_visibility(item) for item in self.mind.tools.task_stack.list_tasks()]
            if not show_resource_learn and source_filter != "resource_learn":
                tasks = [
                    item for item in tasks
                    if str(item.get("source") or "") != "resource_learn"
                    and not item.get("is_resource_recheck")
                ]
            if source_filter:
                tasks = [item for item in tasks if str(item.get("source") or "") == source_filter]
            if exclude_source:
                tasks = [item for item in tasks if str(item.get("source") or "") != exclude_source]
            summary = self.mind.tools.task_stack.summary()
            self._json({"tasks": tasks, "summary": summary})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_activity_log(self):
        """User activity sessions from passive observation (O4.3)."""
        try:
            from user_activity_log import list_activity_sessions
            em = getattr(self.mind, "entity_manager", None) or getattr(self.mind.tools, "entity_manager", None)
            limit = 50
            device_node_id = ""
            try:
                from urllib.parse import urlparse, parse_qs
                qs = parse_qs(urlparse(self.path).query)
                if qs.get("limit"):
                    limit = int(qs["limit"][0])
                if qs.get("device_node_id"):
                    device_node_id = str(qs["device_node_id"][0])
            except Exception:
                limit = 50
            sessions = (
                list_activity_sessions(em, limit=limit, device_node_id=device_node_id)
                if em is not None else []
            )
            self._json({"sessions": sessions, "count": len(sessions), "device_node_id": device_node_id or None})
        except Exception as exc:
            self._json({"error": str(exc), "sessions": [], "count": 0}, status=500)

    def _h_device_activity(self):
        """Per-device activity registry snapshot (D5.2)."""
        try:
            from device_activity import get_state, list_idle_devices, get_active_devices
            em = getattr(self.mind, "entity_manager", None) or getattr(self.mind.tools, "entity_manager", None)
            if em is None:
                self._json({"devices": [], "active_devices": []})
                return
            active = get_active_devices(em)
            idle = list_idle_devices(em, min_idle_sec=0)
            devices = []
            for row in idle:
                node_id = str(row.get("device_node_id") or "")
                if node_id in {d.get("device_node_id") for d in devices}:
                    continue
                devices.append({"device_node_id": node_id, **get_state(em, node_id)})
            for node_id in active:
                if node_id not in {d.get("device_node_id") for d in devices}:
                    devices.append({"device_node_id": node_id, **get_state(em, node_id)})
            self._json({"devices": devices, "active_devices": active})
        except Exception as exc:
            self._json({"error": str(exc), "devices": [], "active_devices": []}, status=500)

    def _h_activity(self):
        """Текущая активность Koan: процессы, рефлексия, последние действия."""
        try:
            r = self.mind.tools.reflections
            ts = self.mind.tools.task_stack

            # In-progress tasks
            in_progress = [t for t in ts.list_tasks() if t["status"] == "in_progress"]

            # Activity log
            activity_log = self.server.activity_log.recent(100)

            # Reflections status with balance info
            refl_status = r.get_status() if hasattr(r, 'get_status') else {}

            self._json({
                "reflections_active": r._running,
                "reflections_mode": r._current_mode,
                "reflections_busy": r._active if hasattr(r, '_active') else False,
                "in_progress_tasks": in_progress,
                "activity": activity_log,
                "balance_level": refl_status.get("balance_level", "light"),
                "total_pending": refl_status.get("total_pending", 0),
                "stats": refl_status.get("stats", {}),
                "current_strategy": refl_status.get("current_strategy", {}),
                "research_counters": refl_status.get("research_counters", {}),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_context(self):
        self._json(self.mind.context.get_focus())

    # Balance/Power/Style/Language/ModeModels/Ollama/Profile → gui_handlers/settings.py
    # Stacks → gui_handlers/stacks.py

    # ── API: GUI Events SSE ──

    def _ask_stream_route(self):
        tools = self.server.mind.tools
        bus, route = tools._ask_scope()
        if bus is not self.server.sse_bus:
            raise ValueError("ask route unavailable")
        return route

    def _event_wire(self, event, compat=False):
        if not event.is_for_route(self._ask_stream_route()):
            raise ValueError("ask route unavailable")
        wire = event.to_compat_dict() if compat else event.to_dict()
        if event.event == "ask_user_close":
            ask_close_projection(wire)
        return wire

    def _h_events(self):
        """SSE поток для GUI-уведомлений (тосты, статус, подсказки).

        Подписывается на SSEBus и транслирует все события клиенту.
        Также поддерживает legacy gui_events queue для обратной совместимости.
        """
        bus = getattr(self.server, 'sse_bus', None)
        if bus:
            sub = None
            try:
                route = self._ask_stream_route()
                sub = bus.subscribe(route=route, max_events=256)
                snapshot = self.server.mind.tools.ask_user_snapshot()
                if not isinstance(snapshot, dict) or set(snapshot) != {"event", "channel", "version", "watermark", "pending"}:
                    raise ValueError("ask bootstrap unavailable")
                watermark = snapshot["watermark"]
                if (snapshot.get("event") != "ask_user_snapshot" or snapshot.get("version") != 2
                        or type(watermark) is not int or watermark < 0 or not isinstance(snapshot.get("pending"), list)):
                    raise ValueError("ask bootstrap unavailable")
                if snapshot.get("channel") != "user" or type(snapshot.get("version")) is not int:
                    raise ValueError("ask bootstrap unavailable")
                seen_ids = set()
                previous_seq = 0
                previous_revision = 0
                for item in snapshot["pending"]:
                    if not isinstance(item, dict):
                        raise ValueError("ask bootstrap unavailable")
                    raw = {k: v for k, v in item.items() if k not in ("action_id", "open_seq", "revision")}
                    validated = ask_projection(raw, item.get("action_id"), item.get("open_seq"), item.get("revision"))
                    seq = validated["open_seq"]
                    if validated != item or seq <= previous_seq or validated["revision"] > watermark or validated["revision"] <= previous_revision or validated["request_id"] in seen_ids:
                        raise ValueError("ask bootstrap unavailable")
                    previous_seq = seq
                    previous_revision = validated["revision"]
                    seen_ids.add(validated["request_id"])
            except Exception:
                if sub is not None:
                    bus.unsubscribe(sub)
                self._sse_start()
                self._sse({"event": "ask_user_unavailable"})
                self.close_connection = True
                return
            self._sse_start()
            try:
                if sub.overflowed:
                    raise SubscriptionOverflow("subscription unavailable")
                self._sse(snapshot)
                while True:
                    event = sub.get(timeout=30)
                    if event is None:
                        self._sse_keepalive()
                        if getattr(self, '_sse_broken', False):
                            break
                        continue
                    if event.event in ("ask_user", "ask_user_close") and event.revision <= watermark:
                        continue
                    self._sse(self._event_wire(event))
                    if getattr(self, '_sse_broken', False):
                        break
            except (SubscriptionOverflow, ValueError):
                self.close_connection = True
                self._sse({"event": "ask_user_unavailable"})
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                bus.unsubscribe(sub)
        else:
            # Legacy fallback
            self._sse_start()
            try:
                while True:
                    try:
                        evt = self.server.gui_events.get(timeout=30)
                        if isinstance(evt, dict) and evt.get("event") in ("ask_user", "ask_user_close"):
                            continue
                        if not isinstance(evt, dict):
                            continue
                        try:
                            evt, _, _ = _project_telemetry(evt.get("event"), evt, manager=self.server.mind.tools)
                        except ValueError:
                            continue
                        self._sse(evt)
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def _h_presence_sse(self):
        """SSE поток живых состояний Koan (thinking / typing / tool_call / idle).

        Клиент получает события в реальном времени без сохранения в БД.
        Событие: {"correlation_id": "...", "state": "thinking", "detail": null, "ts": 1234}
        """
        pb = PresenceBus.instance()
        sub = pb.subscribe()
        self._sse_start()
        # Send current snapshot immediately so client has the latest state
        for snap in pb.snapshot().values():
            try:
                self._sse(snap.to_dict())
            except Exception:
                break
        try:
            while True:
                snap = sub.get(timeout=30)
                if snap is None:
                    self._sse_keepalive()
                    if getattr(self, '_sse_broken', False):
                        break
                    continue
                self._sse(snap.to_dict())
                if getattr(self, '_sse_broken', False):
                    break
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            pb.unsubscribe(sub)

    def _h_presence_snapshot(self):
        """Текущий снэпшот состояний (non-streaming, для инициализации UI)."""
        pb = PresenceBus.instance()
        return self._json({
            k: v.to_dict() for k, v in pb.snapshot().items()
        })

    # ── API: Chat (streaming) ──

    def _h_chat(self):
        from user_image_ingress import prepare_user_image, UserImageError

        lease = None
        data = images = None
        try:
            try:
                data = self._body()
                if not isinstance(data, dict) or not isinstance(data.get("message", ""), str):
                    raise UserImageError(400, "chat_schema")
                msg = data.get("message", "").strip()
                if not msg:
                    return self._json({"error": "Empty message"}, 400)
                if "context_images" in data:
                    if (type(data["context_images"]) is not list
                            or len(data["context_images"]) > 1
                            or any(type(image) is not str for image in data["context_images"])
                            or set(data) - {"message", "source_client", "context_images"}
                            or not isinstance(data.get("source_client", ""), str)):
                        raise UserImageError(400, "image_schema")
                source_client = str(data.get("source_client") or "").strip()[:40]
                images = data.pop("context_images", None)
                # Only the actual listener address supplies the expected origin.
                # Neither Host nor forwarded/source-client claims grant authority.
                address = getattr(self.server, "server_address", ())
                server_origin = None
                if len(address) >= 2 and address[0] in _LOOPBACK:
                    host = "[::1]" if address[0] == "::1" else address[0]
                    server_origin = f"http://{host}:{address[1]}"
                if images:
                    for name in ("Host", "Origin", "X-Koan-Image-Session"):
                        if len(self.headers.get_all(name, [])) > 1:
                            raise UserImageError(403, "image_origin")
                lease = prepare_user_image(images, mind=self.mind,
                    peer=getattr(self, "client_address", (None,))[0],
                    headers=self.headers, server_origin=server_origin)
                pq = getattr(self.server, 'priority_queue', None)
                bus = getattr(self.server, 'sse_bus', None)
                if lease is not None and (not pq or not bus):
                    raise UserImageError(503, "image_queue_unavailable")
            except UserImageError as exc:
                return self._json({"error": exc.reason}, exc.status)
            finally:
                # Parsed JSON and encoded image references die before feed/queue/SSE.
                images = None
                if isinstance(data, dict):
                    data.clear()
                data = None

            self.mind.tools.cancel_all_asks()
            log.action("gui", "chat", msg[:60])
            origin_device = self.headers.get("X-Origin-Device", "")
            origin_device_name = self.headers.get("X-Origin-Device-Name", "")
            feed = self.mind.tools.feed
            source_label = f"satellite:{origin_device_name}" if origin_device_name else "user"
            feed.push("user_message", msg, "", source=source_label,
                      data={"source_client": source_client} if source_client else None,
                      chain={"type": "user", "id": None,
                             "title": origin_device_name or "Пользователь"})

            if pq and bus:
                extra = {"user_image_lease": lease} if lease is not None else {}
                action = pq.push(
                    Priority.USER_IMMEDIATE, "user_message",
                    payload={"message": msg, "gui_prompt": self.server.gui_prompt,
                             "origin_device": origin_device,
                             "origin_device_name": origin_device_name},
                    channel="satellite" if origin_device else "user", **extra)
                sub = None
                try:
                    sub = bus.subscribe(action_id=action.id, route=self._ask_stream_route())
                    self._sse_start()
                    self.server._streaming_active = True
                    while True:
                        event = sub.get(timeout=30)
                        if event is None:
                            self._sse_keepalive()
                            if getattr(self, '_sse_broken', False):
                                break
                            continue
                        self._sse(self._event_wire(event, compat=True))
                        if getattr(self, '_sse_broken', False):
                            break
                        if event.event in ("done", "action_complete") or event.data.get("done"):
                            break
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                    log.data("gui", "chat", "клиент отключился")
                finally:
                    if sub is not None:
                        bus.unsubscribe(sub)
                    self.server._streaming_active = False
        finally:
            if lease is not None:
                lease.close()

    # ── API: Chat mode (feed stream or focus on the conversation) ──

    def _h_chat_mode(self):
        """GET: the chat's mode; POST {"mode": "feed" | "focus"}: set it and keep it in the config."""
        from chat_pipeline import CONFIG_KEY, MODES, chat_mode
        if self.command == "POST":
            mode = str(self._body().get("mode") or "").strip().lower()
            if mode not in MODES:
                return self._json({"error": f"mode is one of {', '.join(MODES)}"}, 400)
            self.mind.config[CONFIG_KEY] = mode
            self.mind._save_config()
            log.action("gui", "chat mode", mode)
        return self._json({"mode": chat_mode(self.mind.config), "modes": list(MODES)})

    # ── API: Control channel (interrupt / regenerate / edit_last) ──

    def _h_chat_control(self):
        data = self._body()
        action = data.get("action", "").strip()
        correlation_id = data.get("correlation_id", "")
        new_text = data.get("new_text", "").strip()

        if action == "interrupt":
            # 1. Interrupt reflections engine
            r = self.mind.tools.reflections
            r.interrupt(correlation_id=correlation_id)
            # 2. Broadcast idle presence so Satellite knows generation stopped
            try:
                PresenceBus.instance().publish(
                    "idle",
                    correlation_id=correlation_id or "global",
                    channel="satellite",
                )
            except Exception:
                pass
            return self._json({"ok": True, "action": "interrupt"})

        if action in ("regenerate", "edit_last"):
            # Find the last user message in chat history and re-push it
            pq = getattr(self.server, 'priority_queue', None)
            bus = getattr(self.server, 'sse_bus', None)
            if not pq or not bus:
                return self._json({"error": "Queue not available"}, 503)

            # For edit_last we use new_text; for regenerate we replay last msg
            last_msg = new_text
            if not last_msg:
                # Retrieve from chat history
                try:
                    history = self.mind.tools.call("entity_list",
                                                   type_id="user_requests",
                                                   limit=20) if not last_msg else {}
                    entries = history.get("items", []) if isinstance(history, dict) else []
                    for e in reversed(entries):
                        candidate = e.get("data", {}).get("message", "") or e.get("title", "")
                        if candidate:
                            last_msg = candidate
                            break
                except Exception:
                    pass

            if not last_msg:
                return self._json({"error": "No previous message to regenerate"}, 404)

            # Interrupt any ongoing generation first
            self.mind.tools.reflections.interrupt(correlation_id=correlation_id)

            action_obj = pq.push(
                Priority.USER_IMMEDIATE,
                "user_message",
                payload={
                    "message": last_msg,
                    "gui_prompt": getattr(self.server, 'gui_prompt', None),
                    "origin_device": "",
                    "regenerate": True,
                },
                channel="user",
            )
            log.action("gui", action, last_msg[:60])
            return self._json({"ok": True, "action": action, "action_id": action_obj.id})

        return self._json({"error": f"Unknown action: {action!r}"}, 400)

    # ── API: Agent (streaming + tool calls) ──

    def _h_act(self):
        data = self._body()
        task = data.get("message", "").strip()
        if not task:
            return self._json({"error": "Empty task"}, 400)

        source = data.get("source", "api")

        self.mind.tools.cancel_all_asks()  # abort pending ask_user
        log.action("gui", f"agent[{source}]", task[:60])

        feed = self.mind.tools.feed
        feed.push("user_message", task, task,
                  data={"source_client": source}, source=source,
                  chain=_CHAIN_USER)
        _user_eid = feed.get_last(1)[0]["id"] if feed.count() else 0
        _chain = {"type": "feed", "id": _user_eid, "title": task[:80]}

        # Push to priority queue → executor handles execution
        pq = getattr(self.server, 'priority_queue', None)
        bus = getattr(self.server, 'sse_bus', None)

        if pq and bus:
            action = pq.push(
                Priority.USER_IMMEDIATE,
                "user_message",
                payload={
                    "message": task,
                    "source": source,
                    "context_ref": f"feed#{_user_eid}",
                    "chain": _chain,
                    "gui_prompt": self.server.gui_prompt,
                },
                channel="user",
            )
            sub = bus.subscribe(action_id=action.id, route=self._ask_stream_route())
            self._sse_start()
            self.server._streaming_active = True
            try:
                while True:
                    event = sub.get(timeout=30)
                    if event is None:
                        self._sse_keepalive()
                        if getattr(self, '_sse_broken', False):
                            break
                        continue
                    self._sse(self._event_wire(event, compat=True))
                    if getattr(self, '_sse_broken', False):
                        break
                    if event.event in ("done", "action_complete"):
                        break
                    if event.data.get("done"):
                        break
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                log.data("gui", "agent", "клиент отключился")
            finally:
                bus.unsubscribe(sub)
                self.server._streaming_active = False

    # ── API: Feed (unified event feed) ──

    def _h_feed(self):
        """GET /api/feed — paginated event feed."""
        try:
            qs = parse_qs(urlparse(self.path).query)
            before_id = qs.get("before_id", [None])[0]
            limit = int(qs.get("limit", ["30"])[0])
            if before_id is not None:
                before_id = int(before_id)
            tags_raw = qs.get("tags", [None])[0]
            tags = [t.strip() for t in tags_raw.split(",") if t.strip()] if tags_raw else None
            show_all = qs.get("show_all", ["0"])[0] == "1"
            result = self.mind.tools.feed.get_page(
                before_id=before_id, limit=limit, tags=tags,
                hide_noise=not show_all)
            source_filter = (qs.get("source", [""])[0] or "").strip()
            items = list(result.get("items") or [])
            if source_filter == "resource_learn":
                items = [item for item in items if is_resource_recheck_feed_entry(item)]
            elif not self._show_resource_learn_activity_enabled():
                items = [item for item in items if not is_resource_recheck_feed_entry(item)]
            result["items"] = items
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_feed_tags(self):
        """GET /api/feed/tags — all tags with counts."""
        try:
            tags = self.mind.tools.feed.get_all_tags(limit=100)
            self._json({"tags": tags})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_feed_widget(self):
        """GET /api/feed/widget — universal feed renderer HTML."""
        self._serve_file("feed_widget.html", "text/html")

    def _h_topic_search(self):
        """GET /api/topic_search?query=...&sources=...&limit=N — unified topic search."""
        try:
            qs = parse_qs(urlparse(self.path).query)
            query = qs.get("query", [""])[0]
            sources = qs.get("sources", [""])[0]
            limit = int(qs.get("limit", ["30"])[0])
            types_filter = qs.get("types", [""])[0]
            result = self.mind.tools._topic_search(
                query=query, sources=sources,
                limit=limit, types=types_filter,
            )
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_contexts(self):
        """GET /api/contexts — list recent context objects."""
        try:
            qs = parse_qs(urlparse(self.path).query)
            limit = int(qs.get("limit", ["50"])[0])
            ctx_store = self.server.context_store
            self._json({"contexts": ctx_store.list_contexts(limit=limit)})
        except Exception as e:
            self._json({"error": str(e)}, 500)


    def _h_feed_send(self):
        """POST /api/feed/send — unified send (auto-mode, streaming)."""
        data = self._body()
        msg = data.get("message", "").strip()
        if not msg:
            return self._json({"error": "Empty message"}, 400)

        context_ids = data.get("context_ids", [])
        # Support multiple text/image contexts
        context_texts = data.get("context_texts", [])
        context_images = data.get("context_images", [])
        # Backward compat: single context_text / context_image
        if not context_texts:
            ct = data.get("context_text", "").strip()
            if ct:
                context_texts = [ct]
        if not context_images:
            ci = data.get("context_image", "").strip()
            if ci:
                context_images = [ci]
        feed = self.mind.tools.feed

        # Push user message to feed (with context refs if any)
        user_entry_data = {}
        if context_ids:
            user_entry_data["context_ids"] = context_ids
        if context_texts:
            user_entry_data["context_text"] = " | ".join(context_texts)
        if context_images:
            user_entry_data["has_image"] = True
            user_entry_data["image_count"] = len(context_images)
        self.mind.tools.cancel_all_asks()  # abort pending ask_user

        # ── Build content contexts list ──
        _content_contexts = []
        if context_ids:
            for cid in context_ids:
                _content_contexts.append({"type": "feed", "ref": str(cid), "title": f"Запись #{cid}"})
        if context_texts:
            for ct in context_texts:
                _content_contexts.append({"type": "text", "ref": "", "title": ct[:80]})
        if context_images:
            # Описание через VisionDescriber (если доступен)
            vd = getattr(self.mind.tools, '_vision_describer', None)
            if vd and len(context_images) <= 3:
                for i, ci in enumerate(context_images):
                    try:
                        b64 = ci.split(",", 1)[1] if "," in ci else ci
                        desc = vd.describe(image_base64=b64)
                        if desc:
                            _content_contexts.append({"type": "image", "ref": "", "title": desc[:120]})
                        else:
                            _content_contexts.append({"type": "image", "ref": "", "title": f"изображение {i+1}"})
                    except Exception:
                        _content_contexts.append({"type": "image", "ref": "", "title": f"изображение {i+1}"})
            else:
                _content_contexts.append({"type": "image", "ref": "", "title": f"{len(context_images)} изобр."})

        feed.push("user_message", msg, "", data=user_entry_data, source="user",
                  chain=_CHAIN_USER,
                  contexts=_content_contexts if _content_contexts else None)
        _user_feed_eid = feed.get_last(1)[0]["id"] if feed.count() else 0
        _chain = {"type": "feed", "id": _user_feed_eid, "title": msg[:80]}

        # Build context via ContextStore (from selected feed entries)
        context_prefix = ""
        if context_ids:
            ctx_store = self.server.context_store
            items = feed.get_entries_by_ids([int(i) for i in context_ids])
            created_ctx_ids = []
            for item in items:
                ctx = ctx_store.create_from_feed(item)
                created_ctx_ids.append(ctx["id"])
            if created_ctx_ids:
                # Немедленная обработка: суммаризируем контексты ДО агентского цикла
                cp = getattr(self.mind.tools.reflections, '_context_processor', None)
                if cp:
                    try:
                        _processed = cp.process_immediately(created_ctx_ids)
                        log.ok("gui", f"Контексты обработаны немедленно: {_processed}/{len(created_ctx_ids)}")
                    except Exception as e:
                        log.warn("gui", f"Ошибка немедленной обработки контекстов: {e}")
                # Теперь строим промпт-блок (контексты уже processed или fallback)
                context_prefix = ctx_store.build_prompt_block(
                    created_ctx_ids, include_unprocessed=True) + "\n\n"
                if context_prefix.strip():
                    log.ok("gui", f"Контекст из {len(created_ctx_ids)} записей: {len(context_prefix)} символов")

        # Handle text contexts — save each to entity store and prefix to prompt
        for context_text in context_texts:
            context_text = context_text.strip()
            if not context_text:
                continue
            try:
                ctx_store = self.server.context_store
                fake_entry = {
                    "id": 0,
                    "type": "user_context",
                    "title": context_text,
                    "body": context_text,
                    "data": {"content_type": "text"},
                    "time": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
                }
                ctx = ctx_store.create_from_feed(fake_entry)
                context_prefix = f"КОНТЕКСТ ПОЛЬЗОВАТЕЛЯ: {context_text}\n\n" + context_prefix
                log.ok("gui", f"Контекст сохранён: #{ctx['id']} '{context_text[:50]}'")
            except Exception as e:
                log.warn("gui", f"Ошибка сохранения контекста: {e}")
                context_prefix = f"КОНТЕКСТ ПОЛЬЗОВАТЕЛЯ: {context_text}\n\n" + context_prefix

        # Handle image contexts — save each to disk, keep base64 for vision LLM
        attached_images = []  # base64 images for vision models
        for context_image in context_images:
            if not context_image or not context_image.startswith("data:image/"):
                continue
            try:
                import base64
                import time as _time
                header, b64data = context_image.split(",", 1)
                ext = "png"
                if "jpeg" in header or "jpg" in header:
                    ext = "jpg"
                elif "gif" in header:
                    ext = "gif"
                elif "webp" in header:
                    ext = "webp"
                img_bytes = base64.b64decode(b64data)
                ctx_store = self.server.context_store
                img_dir = ctx_store._dir / "images"
                img_dir.mkdir(parents=True, exist_ok=True)
                fname = f"ctx_{int(_time.time())}_{ctx_store.count()}.{ext}"
                img_path = img_dir / fname
                img_path.write_bytes(img_bytes)
                # Keep base64 for vision model (without data: prefix — raw b64)
                attached_images.append(b64data)
                context_prefix += f"[Пользователь прикрепил изображение: {fname}, {len(img_bytes)} байт]\n\n"
                log.ok("gui", f"Изображение контекста сохранено: {fname} ({len(img_bytes)} б)")
            except Exception as e:
                log.warn("gui", f"Ошибка сохранения изображения: {e}")

        # Обогащаем контекст данными об активности пользователя
        try:
            am = self.mind.tools.activity_monitor
            if am and am._running:
                activity_digest = am.get_digest(15)
                if activity_digest and "Нет данных" not in activity_digest:
                    context_prefix = f"АКТИВНОСТЬ ПОЛЬЗОВАТЕЛЯ:\n{activity_digest}\n\n" + context_prefix
        except Exception:
            pass

        # Контекст текущей операции ResourceConnector (если ждёт помощи)
        try:
            rc = getattr(self.mind.tools.reflections, '_resource_connector', None)
            if rc:
                wfu = getattr(rc, 'waiting_for_user', None)
                if wfu:
                    rc_label = wfu.get("label", "?")
                    rc_reason = wfu.get("reason", "")
                    context_prefix = (
                        f"⚠️ ТЕКУЩАЯ ОПЕРАЦИЯ: Koan сейчас ждёт "
                        f"помощи с входом на {rc_label}.\n"
                        f"Причина: {rc_reason}\n"
                        f"Если пользователь говорит «готово», "
                        f"«ввёл», «продолжай» — это значит он "
                        f"выполнил действие в открытом окне.\n\n"
                    ) + context_prefix
        except Exception:
            pass

        task = context_prefix + msg

        log.action("gui", "feed", f"agent → {msg[:60]}")

        # Push to priority queue → executor handles execution
        pq = getattr(self.server, 'priority_queue', None)
        bus = getattr(self.server, 'sse_bus', None)

        if pq and bus:
            action = pq.push(
                Priority.USER_IMMEDIATE,
                "user_message",
                payload={
                    "message": task,
                    "user_message": msg,  # Чистое сообщение пользователя (без context_prefix)
                    "source": "user",
                    "context_ref": f"feed#{_user_feed_eid}",
                    "chain": _chain,
                    "contexts": _content_contexts,
                    "gui_prompt": self.server.gui_prompt,
                    "images": attached_images if attached_images else None,
                },
                channel="user",
            )
            sub = bus.subscribe(action_id=action.id, route=self._ask_stream_route())
            self._sse_start()
            self.server._streaming_active = True
            try:
                while True:
                    event = sub.get(timeout=30)
                    if event is None:
                        self._sse_keepalive()
                        if getattr(self, '_sse_broken', False):
                            break
                        continue
                    self._sse(self._event_wire(event, compat=True))
                    if getattr(self, '_sse_broken', False):
                        break
                    if event.event in ("done", "action_complete"):
                        break
                    if event.data.get("done"):
                        break
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                log.data("gui", "feed", "клиент отключился")
            finally:
                bus.unsubscribe(sub)
                self.server._streaming_active = False

    # ── API: Context ──

    def _h_focus(self):
        topic = self._body().get("topic", "").strip()
        if topic:
            self._json(self.mind.context.focus(topic))
        else:
            self._json({"error": "Empty topic"}, 400)

    def _h_unfocus(self):
        self._json(self.mind.context.unfocus())

    # ── API: Commands ──

    def _h_command(self):
        body = self._body()
        cmd = body.get("command", "").strip()

        if cmd == "switch_model":
            target = (body.get("model") or body.get("target") or body.get("profile") or "").strip()
            if not target:
                return self._json({"error": "switch_model требует model/target/profile"}, 400)
            force = bool(body.get("force", False))
            result = self.mind.switch_model(target, force=force)
            status = 200 if result.get("success") or result.get("requires_confirmation") else 400
            return self._json({"ok": bool(result.get("success")), "result": result}, status)

        if cmd == "check_cloud":
            cloud_name = (body.get("cloud_name") or body.get("provider") or "").strip()
            api_key = (body.get("api_key") or "").strip()
            if not cloud_name:
                return self._json({"error": "check_cloud requires cloud_name"}, 400)
            result = self.mind.check_cloud(cloud_name, api_key)
            return self._json({"ok": True, "result": result})

        if cmd == "add_cloud_profile":
            model = (body.get("model") or "").strip()
            cloud_name = (body.get("cloud_name") or body.get("provider") or "").strip()
            api_key = (body.get("api_key") or "").strip()
            name = (body.get("name") or body.get("profile_name") or "").strip()
            if not model or not cloud_name:
                return self._json({"error": "add_cloud_profile requires model + cloud_name"}, 400)
            result = self.mind.add_cloud_profile(
                name=name, model=model, cloud_name=cloud_name,
                api_key=api_key, folder_id=(body.get("folder_id") or "").strip())
            return self._json({"ok": True, "result": result})

        if cmd in ("mvp_runtime", "mvp_execute", "person_status", "check_email", "read_channel", "send_message", "add_email_channel"):
            result = _run_mvp_runtime_command(self.mind, body)
            return self._json(result, 200 if result.get("ok") else 400)

        cmds = {
            "status": lambda: {"alive": self.mind.is_alive(), "model": self.mind.model},
            "selftest": lambda: self.mind.tools.call("self_test"),
            "assess": lambda: self.mind.tools.call("self_assess"),
            "reflect_on": lambda: (self.mind.tools.reflections.start(), {"reflections": "started"})[1],
            "reflect_off": lambda: (self.mind.tools.reflections.stop(), {"reflections": "stopped"})[1],
            "digest": lambda: _run_digest_sync(self.mind),
        }
        if cmd in cmds:
            self._json({"ok": True, "result": cmds[cmd]()})
        else:
            self._json({"error": f"Unknown command: {cmd}"}, 400)

    # ── API: Direct tool call ──

    # Инструменты, которые запускаются асинхронно через /api/tool_call
    # (чтобы не блокировать HTTP-сервер)
    _ASYNC_TOOL_CALL = frozenset({
        "resource_connect", "resource_check", "resource_fetch",
        "refresh_session_state",
        "capability_execute",
        "surface_detect",
        "check_and_fetch",
    })

    def _h_tool_call(self):
        """POST /api/tool_call — прямой вызов инструмента. {tool, args}.

        Долгие инструменты (resource_connect и т.д.) запускаются в фоне,
        ответ возвращается сразу с job_id.
        """
        body = self._body()
        tool_name = body.get("tool", "").strip()
        args = body.get("args", {})
        if not tool_name:
            return self._json({"error": "tool is required"}, 400)

        # Долгие инструменты — запуск в фоне
        if tool_name in self._ASYNC_TOOL_CALL:
            import threading
            import uuid as _uuid
            job_id = _uuid.uuid4().hex[:12]

            def _run_async():
                try:
                    result = self.mind.tools.call(tool_name, **args)
                    log.ok("gui", f"async tool_call {tool_name} [{job_id}] → ok")
                    # Результат в фид
                    feed = getattr(self.mind.tools, 'feed', None)
                    if feed:
                        ok = result.get("success", True) if isinstance(result, dict) else True
                        feed.push(
                            "tool_call_result",
                            f"{'✅' if ok else '❌'} {tool_name} завершён",
                            str(result)[:500] if result else "",
                            {"tool": tool_name, "job_id": job_id,
                             "result": result},
                            source="system")
                except Exception as e:
                    log.error("gui", f"async tool_call {tool_name} [{job_id}]: {e}")

            t = threading.Thread(target=_run_async, daemon=True,
                                 name=f"tool_call_{tool_name}_{job_id}")
            t.start()
            return self._json({
                "ok": True, "async": True, "job_id": job_id,
                "tool": tool_name,
                "message": f"{tool_name} запущен в фоне. "
                           f"Результат появится в ленте."})

        try:
            result = self.mind.tools.call(tool_name, **args)
            self._json({"ok": True, "tool": tool_name, "result": result})
        except Exception as e:
            self._json({"ok": False, "tool": tool_name, "error": str(e)}, 500)

    # ── API: форма настройки Relay (ARCH-1092 «Вход пароля Relay», T-2229) ──

    _RELAY_SETUP_FIELDS = (
        "relay_url", "auth_mode", "email", "password", "display_name", "device_name",
        "relay_tls_sha256",
    )

    def _h_relay_setup(self):
        """POST /api/relay/setup — вход пароля владельца Relay формой GUI.

        Тело: {relay_url, auth_mode: login|register, email, password,
        display_name, device_name, relay_tls_sha256}; отпечаток необязателен,
        неверный формат — отказ до ``_do_setup`` (T-2323). Зовёт ``_do_setup``
        плагина ``relay_connect`` НАПРЯМУЮ — модулем из записи загрузчика с мостом ``KoanBridge`` — мимо
        ``ToolDispatcher.call``: пароля нет ни в журнале, ни в ленте активности,
        ни в SSE, потому что туда нечему попадать. Тело запроса не журналируется;
        в ответе — success, result / error, device_id, без пароля и без полей
        записи ``sangha_relay``. Инструмент модели ``relay_connect action=setup``
        отказывает (решение T-1694 по Q-043(а)).
        """
        try:
            body = self._body()
        except Exception:
            return self._json({"success": False, "error": "Некорректное тело запроса"}, 400)
        if not isinstance(body, dict):
            return self._json({"success": False, "error": "Некорректное тело запроса"}, 400)

        args = {k: str(body.get(k) or "") for k in self._RELAY_SETUP_FIELDS}
        password = args["password"]
        auth_mode = args["auth_mode"].strip().lower() or "login"
        if auth_mode not in ("login", "register"):
            return self._json({
                "success": False, "error": "auth_mode должен быть login или register",
            }, 400)
        args["auth_mode"] = auth_mode
        from instruments_path import ensure_instruments_on_path
        ensure_instruments_on_path()
        from base_plugins.relay_connect_tls import RELAY_TLS_TEXTS, _normalize_tls_sha256
        tls_sha256 = _normalize_tls_sha256(args["relay_tls_sha256"])
        if tls_sha256 is None:
            return self._json({"success": False, "error": RELAY_TLS_TEXTS["format"]}, 400)
        args["relay_tls_sha256"] = tls_sha256
        if not args["device_name"].strip():
            args["device_name"] = "Koan Primary"

        tools = getattr(self.mind, "tools", None)
        loader = getattr(tools, "plugin_loader", None)
        plugins = getattr(loader, "_plugins", None)
        plugin = plugins.get("relay_connect") if isinstance(plugins, dict) else None
        module = plugin.get("module") if isinstance(plugin, dict) else None
        do_setup = getattr(module, "_do_setup", None)
        if not callable(do_setup):
            return self._json({"success": False, "error": "Плагин relay_connect не загружен"}, 503)
        # Мост relay_connect — суженный по его списку допуска (ARCH-3437 С12).
        from tools.tool_access import ToolAccess, scoped
        bridge = scoped(getattr(loader, "_koan_bridge", None),
                        ToolAccess.for_module("relay_connect", module, plugin.get("layer") or ""))

        try:
            result = do_setup(bridge, args)
        except Exception as e:
            # Только тип: текст исключения мог бы нести фрагмент запроса.
            log.error("gui", f"relay setup: исключение {type(e).__name__}")
            return self._json({"success": False, "error": "Ошибка настройки Relay"}, 500)
        if not isinstance(result, dict):
            result = {}

        def _clean(text) -> str:
            text = str(text or "")
            if password and password in text:
                text = text.replace(password, "***")
            return text

        ok = bool(result.get("success"))
        (log.ok if ok else log.warn)("gui", f"relay setup: auth_mode={auth_mode} success={ok}")
        if ok:
            return self._json({
                "success": True,
                "result": _clean(result.get("result")),
                "device_id": _clean(result.get("device_id")),
            })
        return self._json({
            "success": False,
            "error": _clean(result.get("error")) or "Ошибка настройки Relay",
        })

    def _h_digest_run(self):
        """POST /api/digest/run — запустить дайджест.

        Параметры (JSON body):
          mode: "sync" | "async" (default: "async")

        sync  — блокирует до завершения, возвращает результат.
        async — ставит force_next_mode('digest'), возвращает сразу.
        """
        body = self._body()
        mode = (body.get("mode") or "async").strip().lower()
        refl = getattr(self.mind.tools, 'reflections', None)
        if not refl:
            return self._json({"ok": False, "error": "reflections не доступен"}, 500)

        if mode == "sync":
            result = _run_digest_sync(self.mind)
            return self._json({"ok": True, "result": result})

        # async: принудительно ставим digest на следующий цикл
        return self._schedule_background_mode("digest", scheduled_message="Дайджест запланирован на следующий цикл")

    def _schedule_background_mode(self, mode: str, *, scheduled_message: str | None = None):
        refl = getattr(self.mind.tools, 'reflections', None)
        if not refl:
            return self._json({"ok": False, "error": "reflections не доступен"}, 500)

        mode = (mode or "").strip()
        if not mode:
            return self._json({"ok": False, "error": "Пустой mode"}, 400)

        ok = refl._balancer.force_next_mode(mode)
        if not ok:
            return self._json({
                "ok": False,
                "error": f"Не удалось запланировать режим '{mode}'",
                "mode": mode,
            }, 400)

        refl.interrupt()
        return self._json({
            "ok": True,
            "status": "scheduled",
            "mode": mode,
            "message": scheduled_message or f"Режим '{mode}' запланирован на следующий цикл",
        })

    def _h_mode_run(self):
        """POST /api/modes/run — вручную запланировать background-режим на следующий цикл."""
        body = self._body()
        mode = (body.get("mode") or "").strip()
        return self._schedule_background_mode(mode)

    # ── API: Tasks CRUD ──

    def _h_task_create(self):
        """Создать задачу."""
        body = self._body()
        title = body.get("title", "").strip()
        if not title:
            return self._json({"error": "Empty title"}, 400)
        task = self.mind.tools.task_stack.add(
            title=title,
            description=body.get("description", ""),
            source=body.get("source", "user"),
            priority=body.get("priority", "normal"),
        )
        # Feed: пользователь создал задачу
        feed = self.mind.tools.feed
        if feed:
            feed.push("user_task_created", title,
                body.get("description", "") or title,
                {"task_id": task.get("id"), "source": "user",
                 "priority": body.get("priority", "normal")},
                source="user",
                chain={"type": "task", "id": task.get("id"), "title": title})
        self._json({"ok": True, "task": task})

    def _h_task_update(self):
        """Обновить задачу (title, description, priority, status)."""
        body = self._body()
        task_id = body.get("id")
        if not task_id:
            return self._json({"error": "No task id"}, 400)
        result = self.mind.tools.task_stack.update(
            int(task_id),
            title=body.get("title"),
            description=body.get("description"),
            priority=body.get("priority"),
            status=body.get("status"),
        )
        if result:
            self._json({"ok": True, "task": result})
        else:
            self._json({"error": f"Task #{task_id} not found"}, 404)

    def _h_task_delete(self):
        """Удалить задачу."""
        body = self._body()
        task_id = body.get("id")
        if not task_id:
            return self._json({"error": "No task id"}, 400)
        # Получаем title до удаления
        task_obj = self.mind.tools.task_stack.get_task(int(task_id))
        task_title = task_obj.get("title", f"#{task_id}") if task_obj else f"#{task_id}"
        ok = self.mind.tools.task_stack.remove(int(task_id))
        if ok:
            # Feed: пользователь удалил задачу
            feed = self.mind.tools.feed
            if feed:
                feed.push("task_deleted", f"Удалена: {task_title}",
                    f"Задача #{task_id} удалена пользователем",
                    {"task_id": task_id}, source="user",
                    chain={"type": "task", "id": task_id, "title": task_title})
            self._json({"ok": True})
        else:
            self._json({"error": f"Task #{task_id} not found"}, 404)

    # ── API: Reflections Review ──

    def _h_reflections_pending(self):
        """Список размышлений на проверку."""
        try:
            result = self.mind.tools.reflections.list_pending_reviews()
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_reflection_approve(self):
        """Одобрить размышление (и создать задачу, если proposed_task есть)."""
        body = self._body()
        entry_id = body.get("id")
        if not entry_id:
            return self._json({"error": "No entry id"}, 400)
        result = self.mind.tools.reflections.approve_reflection(int(entry_id))
        # Feed: пользователь одобрил размышление
        feed = self.mind.tools.feed
        if feed:
            feed.push("reflection_approved",
                f"Одобрено: размышление #{entry_id}",
                result.get("message", "") if isinstance(result, dict) else "",
                {"entry_id": entry_id}, source="user",
                chain={"type": "reflection", "id": entry_id, "title": f"Размышление #{entry_id}"})
        self._json(result)

    def _h_reflection_reject(self):
        """Отклонить размышление."""
        body = self._body()
        entry_id = body.get("id")
        if not entry_id:
            return self._json({"error": "No entry id"}, 400)
        reason = body.get("reason", "")
        result = self.mind.tools.reflections.reject_reflection(int(entry_id), reason)
        # Feed: пользователь отклонил размышление
        feed = self.mind.tools.feed
        if feed:
            feed.push("reflection_rejected",
                f"Отклонено: размышление #{entry_id}",
                reason or "Без причины",
                {"entry_id": entry_id, "reason": reason}, source="user",
                chain={"type": "reflection", "id": entry_id, "title": f"Размышление #{entry_id}"})
        self._json(result)

    # ── API: Reviews (Koan queue) ──

    def _h_reviews(self):
        """Все ревью (pending, in_progress, completed, paused)."""
        try:
            rm = self.mind.tools.review_manager
            result = rm.list_all_reviews()
            raw = result.get("items", []) if isinstance(result, dict) else []
            # Оборачиваем поля в data для фронтенда (item.data.status и т.д.)
            reviews = []
            for item in raw:
                reviews.append({
                    "id": item["id"],
                    "title": item.get("title", ""),
                    "description": item.get("description", ""),
                    "data": {
                        "review_type": item.get("review_type", ""),
                        "status": item.get("status", ""),
                        "result": item.get("result", ""),
                        "verdict": item.get("verdict", ""),
                        "action_taken": item.get("action_taken", ""),
                        "spawned_task_id": item.get("spawned_task_id", ""),
                        "user_question": item.get("user_question", ""),
                    },
                    "created": item.get("created", ""),
                })
            status = rm.get_status()
            self._json({"reviews": reviews, "status": status})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_reviews_pending(self):
        """Только pending ревью."""
        try:
            rm = self.mind.tools.review_manager
            reviews = rm.list_pending_reviews()
            self._json({"reviews": reviews})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: User Requests (user queue) ──

    def _h_user_requests(self):
        """Список запросов к пользователю (pending + answered)."""
        try:
            rm = self.mind.tools.review_manager
            result = rm.list_user_requests()
            # list_user_requests возвращает {"success":..,"items":[..],"count":N}
            items = result.get("items", []) if isinstance(result, dict) else []
            pending_count = rm.pending_user_requests_count()
            self._json({"requests": items, "pending_count": pending_count})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_user_request_answer(self):
        """Ответить на запрос пользователя → возобновить ревью."""
        body = self._body()
        request_id = body.get("id")
        decision = str(body.get("decision") or "").strip()
        response = body.get("response", "").strip()
        if not request_id:
            return self._json({"error": "No request id"}, 400)
        if not response and not decision:
            return self._json({"error": "Empty response"}, 400)
        try:
            rm = self.mind.tools.review_manager
            entry = self.mind.tools.entity_manager.get_entry(
                "user_requests", int(request_id),
            )
            entry_obj = ((entry or {}).get("entry") or {})
            entry_data = dict(entry_obj.get("data", {}) or {})
            request_type = str(entry_data.get("type") or "").strip().lower()
            label_map = {
                "same": "это один человек",
                "different": "это разные",
                "unknown": "пометь как неизвестно",
                "approve": "approve",
                "reject": "reject",
            }
            effective_response = response or label_map.get(decision, "")
            result = None
            if entry_data.get("source_type") == "ask_user":
                tool_request_id = entry_data.get("tool_request_id")
                row_id = entry_obj.get("id")
                # Inbox may answer only the exact currently published live ask.
                valid_id = (
                    not isinstance(request_id, bool)
                    and isinstance(request_id, (int, str))
                    and str(request_id).isdecimal() and int(request_id) > 0
                )
                if (entry.get("success") is False or entry.get("type", "user_requests") != "user_requests"
                        or not valid_id or type(row_id) is not int or row_id != int(request_id)
                        or entry_data.get("status") != "pending"
                        or not isinstance(tool_request_id, str) or not tool_request_id.strip()
                        or not self.mind.tools.respond_to_ask(
                            tool_request_id, effective_response, expected_entry_id=int(request_id),
                        )):
                    return self._json({"error": "Запрос не найден или истёк"}, 404)
                result = {"success": True, "answered": True, "resumed": False}
            elif _is_mvp_send_approval(entry_data):
                verdict = _mvp_approval_verdict(decision, effective_response)
                if not verdict:
                    return self._json({"success": False, "error": "Approval requires approve or reject"}, 400)
                if verdict == "approved":
                    # I17: правка поля черновика без «Изменить» не теряется (edit и
                    # approve одним действием) — но только из явного ``draft_text``
                    # карточки черновика; ``response`` (заметка ассистенту в панели
                    # «Запросы») текстом отправки не становится никогда. Второй
                    # «Принять» во время отправки — отказ.
                    raw_draft_text = body.get("draft_text")
                    draft_text = "" if raw_draft_text is None else str(raw_draft_text)
                    if raw_draft_text is not None and not _mvp_draft_text_norm(draft_text):
                        # Человек стёр поле: старого текста он не видел — не шлём его.
                        return self._json({"success": False, "error": _MVP_SEND_EMPTY_DRAFT_ERROR}, 400)
                    entry_data, refusal, marks = _mvp_claim_send_approval(
                        self.mind.tools.entity_manager,
                        int(request_id),
                        entry_data,
                        decision=decision,
                        draft_text=draft_text,
                        confirm_resend=body.get("confirm_resend") is True,
                    )
                    if refusal:
                        confirm_required = bool(marks.get("confirm_resend_required"))
                        refused = {
                            "success": False,
                            "approval_status": marks.get("approval_status") or "send_failed",
                            "error": refusal,
                        }
                        if confirm_required:
                            refused["confirm_resend_required"] = True
                        reply = {"success": False, "error": refusal, "mvp_approval": refused}
                        if confirm_required:
                            reply["confirm_resend_required"] = True
                        return self._json(reply, 409)
                    stale_claim = bool(marks.get("stale_claim"))
                    try:
                        if stale_claim:
                            # Захват пережил процесс: сначала история канала, не повтор вслепую.
                            approval_result = _mvp_resolve_stale_send_claim(
                                self.mind,
                                int(request_id),
                                entry_data,
                                started_at=float(marks.get("stale_started_at") or 0.0),
                            )
                        else:
                            approval_result = _execute_mvp_send_approval(self.mind, int(request_id), entry_data)
                    except Exception as exc:
                        # Захват не должен пережить сбой: иначе черновик заперт в «sending».
                        failed = {"approval_status": "send_failed", "error": str(exc)}
                        if stale_claim:
                            failed["delivery_outcome_unknown"] = True
                        _mvp_record_send_outcome(
                            self.mind.tools.entity_manager, int(request_id), entry_data, failed,
                        )
                        raise
                    if not approval_result.get("success"):
                        approval_status = approval_result.get("approval_status", "send_failed")
                        confirm_required = bool(approval_result.get("confirm_resend_required"))
                        failed = {
                            "status": "pending",
                            "response": effective_response,
                            "decision": "approve",
                            "approval_status": approval_status,
                            "delivery_result": approval_result.get("delivery_result", {}),
                            "draft_staleness": approval_result.get("draft_staleness", {}),
                            "error": approval_result.get("error", "send failed"),
                        }
                        if confirm_required:
                            failed["delivery_outcome_unknown"] = True
                        _mvp_record_send_outcome(
                            self.mind.tools.entity_manager, int(request_id), entry_data, failed,
                        )
                        reply = {
                            "success": False,
                            "error": approval_result.get("error", "send failed"),
                            "mvp_approval": approval_result,
                        }
                        if confirm_required:
                            reply["confirm_resend_required"] = True
                        conflict = approval_status == "refresh_required" or confirm_required
                        return self._json(reply, 409 if conflict else 500)
                    final = _mvp_record_send_outcome(
                        self.mind.tools.entity_manager,
                        int(request_id),
                        entry_data,
                        {
                            "status": "answered",
                            "response": effective_response,
                            "decision": "approve",
                            "approval_status": approval_result.get("approval_status", "sent"),
                            "delivery_result": approval_result.get("delivery_result", {}),
                            # Ц21: draft age never requires renewal. Clear old stored diagnostics.
                            "draft_staleness": {},
                            "error": "",
                        },
                    )
                    if not final:
                        # Правка пришла после истёкшего захвата: запрос не закрыт,
                        # новая ревизия ждёт решения человека.
                        return self._json({
                            "success": True,
                            "mvp_approval": approval_result,
                            "superseded_by_revision": True,
                        })
                    result = rm.answer_user_request(int(request_id), effective_response)
                    if isinstance(result, dict):
                        result = {**result, "mvp_approval": approval_result}
                else:
                    # Отказ, пока сообщение отправляется, — неправда: 409.
                    updated_data, refusal = _mvp_update_unless_sending(
                        self.mind.tools.entity_manager,
                        int(request_id),
                        lambda data: {
                            **data,
                            "status": "answered",
                            "response": effective_response,
                            "decision": "reject",
                            "approval_status": "rejected",
                            "reject_reason": response,
                            "rejected_at": _mvp_approval_now_iso(),
                        },
                    )
                    if refusal:
                        refused = {"success": False, "approval_status": "sending", "error": refusal}
                        return self._json({"success": False, "error": refusal, "mvp_approval": refused}, 409)
                    result = rm.answer_user_request(int(request_id), effective_response)
                    _project_mvp_send_state(self.mind, int(request_id), updated_data, status="rejected")
                    if isinstance(result, dict):
                        result = {**result, "mvp_approval": {"success": True, "approval_status": "rejected", "reject_reason": response}}
            else:
                result = rm.answer_user_request(int(request_id), effective_response)
            resolver_result = None
            if entry_data.get("source_type") != "ask_user" and request_type == "person_conflict":
                resolver = getattr(self.mind, "person_resolver", None)
                if resolver is not None and hasattr(resolver, "apply_user_conflict_resolution"):
                    resolver_result = resolver.apply_user_conflict_resolution(entry_obj, decision or effective_response, response)
                self.mind.tools.entity_manager.update_entry(
                    "user_requests",
                    int(request_id),
                    data={
                        **entry_data,
                        "status": "answered",
                        "response": effective_response,
                        "decision": decision or str(response or "").strip().lower(),
                        "resolver_result": {
                            "action": getattr(resolver_result, "action", ""),
                            "reason": getattr(resolver_result, "reason", ""),
                            "person_id": getattr(resolver_result, "person_id", None),
                            "target_kind": getattr(resolver_result, "target_kind", ""),
                            "target_id": getattr(resolver_result, "target_id", ""),
                        } if resolver_result is not None else {},
                    },
                )
                if isinstance(result, dict):
                    result = {
                        **result,
                        "resolver_result": {
                            "action": getattr(resolver_result, "action", ""),
                            "reason": getattr(resolver_result, "reason", ""),
                            "person_id": getattr(resolver_result, "person_id", None),
                            "target_kind": getattr(resolver_result, "target_kind", ""),
                            "target_id": getattr(resolver_result, "target_id", ""),
                        },
                    }
            # Feed: пользователь ответил на запрос
            feed = self.mind.tools.feed
            if feed:
                feed.push("user_answer",
                    f"Ответ на запрос #{request_id}",
                    effective_response,
                    {"request_id": request_id, "decision": decision}, source="user",
                    chain={"type": "request", "id": request_id, "title": f"Запрос #{request_id}"})
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_user_request_draft_action(self):
        body = self._body()
        request_id = body.get("id")
        action = str(body.get("action") or "").strip().lower()
        if not request_id:
            return self._json({"success": False, "error": "No request id"}, 400)
        if action not in {"edit", "refresh_target", "convert_to_task", "ignore_thread"}:
            return self._json({"success": False, "error": "Unsupported draft action"}, 400)
        try:
            em = self.mind.tools.entity_manager
            entry = em.get_entry("user_requests", int(request_id))
            entry_obj = ((entry or {}).get("entry") or {})
            entry_data = dict(entry_obj.get("data", {}) or {})
            if action in {"convert_to_task", "ignore_thread"}:
                if not _is_mvp_inbound_followup_candidate(entry_data):
                    return self._json({"success": False, "error": "Request is not an inbound follow-up candidate"}, 400)
                processor = getattr(self.mind.tools, "channel_inbound_followup", None)
                if processor is None:
                    return self._json({"success": False, "error": "Inbound follow-up processor is unavailable"}, 500)
                title = str(body.get("title") or "")
                description = str(body.get("description") or "")

                def decide(data):
                    # Процессор получает свежую запись, а не снимок до замка.
                    if action == "convert_to_task":
                        return processor.convert_candidate_to_task(
                            int(request_id), data, title=title, description=description,
                        )
                    return processor.ignore_candidate_thread(int(request_id), data)
                # I17: «В задачу» и «Игнорировать» во время отправки ответа — 409.
                result, refusal = _mvp_guarded_request_action(em, int(request_id), decide)
                if refusal:
                    return self._json({"success": False, "error": refusal, "approval_status": "sending"}, 409)
                return self._json(result, 200 if result.get("success") else 400)
            if not _is_mvp_send_approval(entry_data):
                return self._json({"success": False, "error": "Request is not a channel send draft"}, 400)
            if action == "edit":
                attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else None
                text = str(body.get("text") or body.get("message") or "")

                def change(data):
                    return _mvp_edit_draft_marking_stale_claim(data, text=text, attachments=attachments)
            else:
                def change(data):
                    return _mvp_refresh_send_draft_target(self.mind, data)
            # I17: правка и обновление цели во время отправки снимали бы захват,
            # а после «Игнорировать» / «В задачу» — открывали бы запрос заново.
            updated_data, refusal = _mvp_update_unless_sending(em, int(request_id), change, allow_decided=False)
            if refusal:
                in_flight = refusal == _MVP_SEND_IN_FLIGHT_ERROR
                return self._json({
                    "success": False,
                    "error": refusal,
                    "approval_status": "sending" if in_flight else str(entry_data.get("approval_status") or ""),
                }, 409)
            _project_mvp_send_state(self.mind, int(request_id), updated_data, status="waiting_approval")
            self._json({
                "success": True,
                "action": action,
                "request_id": int(request_id),
                "data": updated_data,
                "active_revision": _mvp_active_send_revision(updated_data),
            })
        except ValueError as e:
            self._json({"success": False, "error": str(e)}, 400)
        except Exception as e:
            self._json({"success": False, "error": str(e)}, 500)

    def _h_user_request_cleanup_legacy_mvp_send_approvals(self):
        body = self._body()
        dry_run = bool(body.get("dry_run", True))
        try:
            em = self.mind.tools.entity_manager
            result = _cleanup_legacy_mvp_send_approvals(em, dry_run=dry_run)
            self._json(result, 200 if result.get("success") else 500)
        except Exception as e:
            self._json({"success": False, "error": str(e)}, 500)

    def _h_person_channel_link_review(self):
        body = self._body()
        resolver = getattr(self.mind, "person_resolver", None)
        creator = getattr(resolver, "request_channel_person_link_review", None)
        if not callable(creator):
            return self._json({"success": False, "error": "person_resolver review path is unavailable"}, 500)
        try:
            result = creator(
                channel_ref=str(body.get("channel_ref") or body.get("target_ref") or ""),
                current_person_id=str(body.get("current_person_id") or body.get("person_id") or ""),
                target_label=str(body.get("target_label") or body.get("display_label") or ""),
                value_redacted=str(body.get("value_redacted") or body.get("redacted_identifier") or ""),
                value_hmac=str(body.get("value_hmac") or ""),
                pii_ref=str(body.get("pii_ref") or ""),
                suggested_person_id=str(body.get("suggested_person_id") or ""),
                reason=str(body.get("reason") or ""),
            )
            self._json(result, 200 if result.get("success") else 400)
        except Exception as e:
            self._json({"success": False, "error": str(e)}, 500)

    def _h_ask_user_respond(self):
        """POST /api/ask_user/respond — ответ пользователя на ask_user."""
        body = self._body()
        request_id = body.get("request_id", "")
        response = body.get("response", "")
        if not request_id:
            return self._json({"error": "request_id обязателен"}, 400)
        ok = self.mind.tools.respond_to_ask(request_id, response)
        if ok:
            self._json({"ok": True})
        else:
            self._json({"error": "Запрос не найден или истёк"}, 404)

    # Entity CRUD → gui_handlers/entities.py (EntityHandlersMixin)

    # ── API: Tools & Modules ──

    def _h_tools(self):
        """Список категорий с инструментами (оптимизировано — один проход)."""
        try:
            # Берём данные напрямую из реестра, без 25 вызовов tools_in_category
            tm = self.mind.tools
            cats_result = tm.call("tool_categories")
            cats = cats_result.get("categories", [])

            for cat in cats:
                cid = cat.get("category", "")
                if cid == "plugins":
                    # Плагины — из plugin_loader
                    cat["tools"] = sorted(
                        f"plugin:{n}" for n in tm.plugin_loader.names)
                elif cid in tm._categories:
                    cat["tools"] = sorted(
                        tm._categories[cid].get("tools", []))
                else:
                    cat["tools"] = []
                cat["tools_count"] = len(cat["tools"])

            self._json({"categories": cats})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_tools_schemas(self):
        """GET /api/tools/schemas — все инструменты с параметрами (для MCP/внешних агентов)."""
        try:
            tm = self.mind.tools
            # Получаем все ollama-совместимые схемы (builtin + entities + plugins)
            all_tools = tm.get_ollama_tools()
            flat = []
            for t in all_tools:
                fn = t.get("function", {})
                name = fn.get("name", "")
                desc = fn.get("description", "")
                params = fn.get("parameters", {}).get("properties", {})
                required = fn.get("parameters", {}).get("required", [])
                args = {}
                for pname, pdef in params.items():
                    args[pname] = {
                        "type": pdef.get("type", "string"),
                        "description": pdef.get("description", ""),
                        "required": pname in required,
                    }
                    if "enum" in pdef:
                        args[pname]["enum"] = pdef["enum"]
                flat.append({"name": name, "description": desc, "args": args})
            flat.sort(key=lambda x: x["name"])
            self._json({"tools": flat, "count": len(flat)})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Copilot Queue ──

    def _h_copilot_queue_get(self):
        """GET /api/copilot_queue — список заданий для Copilot."""
        try:
            r = self.mind.tools.reflections
            items = r.copilot_queue_list()
            self._json({
                "items": items,
                "count": len(items),
                "copilot_modes": r.copilot_modes,
                "copilot_auto_bridge": r.copilot_auto_bridge,
                "copilot_auto_bridge_cooldown": getattr(
                    r._balancer, "copilot_auto_bridge_cooldown", 120),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_copilot_queue_complete(self):
        """POST /api/copilot_queue/complete — завершить задание из Copilot.

        JSON: { "id": "abc12345", "result": "описание результата" }
        """
        try:
            body = self._body()
            item_id = body.get("id", "")
            result = body.get("result", "")
            if not item_id:
                self._json({"error": "id is required"}, 400)
                return
            r = self.mind.tools.reflections
            res = r.copilot_queue_complete(item_id, result)
            self._json(res)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_copilot_context(self):
        """GET /api/copilot_context?mode=X&query=Y&budget=N

        Returns system_prompt + tool_schemas built via InstructionIndex (RAG).
        Budget adapts to consumer's context window. Consumers call this
        on-demand instead of receiving embedded prompts in queue items.
        """
        try:
            qs = parse_qs(urlparse(self.path).query)
            mode = qs.get("mode", [""])[0] or "chat"
            query = qs.get("query", [""])[0] or ""
            budget = int(qs.get("budget", ["4000"])[0])

            ii = getattr(self.mind, 'instruction_index', None)
            if not ii:
                self._json({"error": "InstructionIndex not available"}, 503)
                return

            # Build system prompt via RAG
            cards = ii.select(query, budget=budget, mode=mode)
            prompt_parts = []
            tool_names = []
            for card in cards:
                if card.kind == "tool":
                    # tool cards → collect names for schema lookup
                    tool_name = card.id.removeprefix("tool:")
                    tool_names.append(tool_name)
                elif card.instruction:
                    prompt_parts.append(card.instruction)

            system_prompt = "\n\n".join(prompt_parts)

            # Build tool schemas from matched tool names
            tool_schemas = []
            if tool_names and hasattr(self.mind, 'tools'):
                tool_schemas = self.mind.tools.get_ollama_tools(
                    tool_names=tool_names)

            self._json({
                "system_prompt": system_prompt,
                "tool_schemas": tool_schemas,
                "stats": {
                    "prompt_chars": len(system_prompt),
                    "prompt_tokens_est": int(len(system_prompt) / 3.5),
                    "tool_count": len(tool_schemas),
                    "cards_total": len(cards),
                    "budget": budget,
                    "mode": mode,
                },
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Tool Stats & Error Stats ──

    def _h_tool_stats(self):
        """GET /api/tool_stats — статистика вызовов инструментов (calls, successes, errors, timeouts)."""
        try:
            self._json(self.mind.tools.tool_guard_status())
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_error_stats(self):
        """GET /api/error_stats — агрегированная статистика ошибок из ErrorLearner (failure_lessons)."""
        try:
            el = self.mind.tools.error_learner
            if el is None:
                self._json({"error": "ErrorLearner not initialized"}, 503)
                return
            self._json(el.get_error_stats())
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_projects(self):
        """Список проектов."""
        try:
            projects = self.mind.registry.list_all()
            self._json({"projects": projects})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Channels (M1) ──

    def _h_channels(self):
        """GET /api/channels — list of messenger channels.

        Optional query: ?category=koan|people|resources|services|koans
        """
        try:
            from channel_display import clip_channel_preview, sanitize_channel_icon

            qs = parse_qs(urlparse(self.path).query)
            category = (qs.get("category", [""])[0] or "").strip()
            store = self.mind.tools.channel_store
            items = store.list_channels(category=category)
            out = []
            for it in items:
                d = it.get("data", {}) or {}
                channel_key = d.get("channel_key", "")
                if _is_hidden_channel_key(channel_key):
                    continue
                ch_category = str(d.get("category", "") or "")
                out.append({
                    "id": it.get("id"),
                    "channel_key": channel_key,
                    "title": it.get("title", ""),
                    "normalized_label": _normalized_channel_label(channel_key, it.get("title", "")),
                    "account_identity": _channel_account_identity(channel_key, it),
                    "description": clip_channel_preview(it.get("description", ""), 200),
                    "category": ch_category,
                    "adapter": d.get("adapter", ""),
                    "icon": sanitize_channel_icon(d.get("icon", ""), ch_category),
                    "pinned": bool(d.get("pinned", False)),
                    "sort_weight": int(d.get("sort_weight", 0)),
                    "unread": int(d.get("unread", 0)),
                    "subchannel_count": len(store.list_subchannels(parent_channel_key=channel_key)),
                    "subchannels_synced_at": float(d.get("subchannels_synced_at", 0) or 0),
                    "last_message_at": float(d.get("last_message_at", 0) or 0),
                    "last_message_preview": clip_channel_preview(d.get("last_message_preview", ""), 200),
                })
            self._json({"success": True, "channels": out, "count": len(out)})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_channel_subchannels(self, path: str, qs):
        """GET /api/channels/<key>/subchannels — nested channels for a root channel."""
        from urllib.parse import unquote
        try:
            from channel_display import clip_channel_preview, sanitize_channel_icon

            key_raw = path[len("/api/channels/"):-len("/subchannels")]
            channel_key = unquote(key_raw)
            if _is_hidden_channel_key(channel_key):
                return self._json({
                    "success": True,
                    "channel_key": channel_key,
                    "subchannels": [],
                    "count": 0,
                })
            limit = int((qs.get("limit", ["0"])[0]) or 0)
            refresh = str((qs.get("refresh", ["0"])[0]) or "0").strip().lower() in {"1", "true", "yes", "refresh"}

            store = self.mind.tools.channel_store
            root = store.get_channel(channel_key)
            items = store.list_subchannels(parent_channel_key=channel_key, limit=limit)
            root_data = (root or {}).get("data", {}) or {}
            synced_at = float(root_data.get("subchannels_synced_at", 0) or 0)
            adapter = self.mind.tools.channel_registry.resolve(channel_key)
            can_refresh_empty = adapter is not None and hasattr(adapter, "list_sub_channels")
            if root and (refresh or (not items and (synced_at <= 0 or can_refresh_empty))):
                try:
                    self.mind.tools.call("channel_manage", action="refresh", channel_key=channel_key)
                    items = store.list_subchannels(parent_channel_key=channel_key, limit=limit)
                except Exception:
                    pass
            out = []
            for it in items:
                d = it.get("data", {}) or {}
                target_identity = _target_identity_for_subchannel(self.mind, it.get("title", ""), d)
                human_target = _is_human_target_kind(d.get("kind", ""), d.get("metadata", {}) or {})
                metadata = _safe_human_metadata(d.get("metadata", {}) or {}) if human_target else (d.get("metadata", {}) or {})
                display_title = target_identity.get("display_label") or it.get("title", "")
                health = _target_health_for_subchannel(d, root_data)
                normalized_label = _normalized_channel_label(d.get("channel_key", ""), display_title)
                sub_category = str(d.get("category", "") or "")
                root_category = str(root_data.get("category", "") or "")
                out.append({
                    "id": it.get("id"),
                    "channel_key": d.get("channel_key", ""),
                    "account_identity": _channel_account_identity(channel_key, root),
                    "parent_channel_id": int(d.get("parent_channel_id", 0) or 0),
                    "parent_channel_key": d.get("parent_channel_key", ""),
                    "title": display_title,
                    "normalized_label": normalized_label,
                    "stored_title": it.get("title", "") if not human_target else "",
                    "description": clip_channel_preview(it.get("description", ""), 200),
                    "category": sub_category,
                    "adapter": d.get("adapter", ""),
                    "icon": sanitize_channel_icon(d.get("icon", ""), sub_category or root_category),
                    "kind": d.get("kind", ""),
                    "is_admin": bool(d.get("is_admin", False)),
                    "is_readonly": bool(d.get("is_readonly", False)),
                    "pinned": bool(d.get("pinned", False)),
                    "sort_weight": int(d.get("sort_weight", 0)),
                    "unread": int(d.get("unread", 0)),
                    "last_message_at": float(d.get("last_message_at", 0) or 0),
                    "last_message_preview": clip_channel_preview(d.get("last_message_preview", ""), 200),
                    "refreshed_at": float(root_data.get("subchannels_synced_at", 0) or 0),
                    "stale": bool(health.get("stale")),
                    "health": health,
                    "capabilities": d.get("capabilities", {}) or {},
                    "metadata": metadata,
                    "target_identity": target_identity,
                })
            self._json({
                "success": True,
                "channel_key": channel_key,
                "subchannels": out,
                "count": len(out),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _get_subchannel(self, channel_key: str):
        if _is_hidden_channel_key(channel_key):
            return None
        store = getattr(self.mind.tools, "channel_store", None)
        getter = getattr(store, "get_subchannel", None)
        if callable(getter):
            return getter(channel_key)
        return None

    def _derive_subchannel_actions(self, item):
        """Build channel-level and message-level actions from subchannel capabilities."""
        data = (item or {}).get("data", {}) or {}
        caps = dict(data.get("capabilities") or {})
        kind = (data.get("kind") or "").strip().lower()
        is_admin = bool(data.get("is_admin", False))
        is_readonly = bool(data.get("is_readonly", False))

        can_send = bool(caps.get("can_send", not is_readonly)) and not is_readonly
        can_reply = bool(caps.get("can_reply", can_send)) and not is_readonly
        can_delete = bool(caps.get("can_delete", False)) or is_admin
        can_pin = bool(caps.get("can_pin", False)) or is_admin
        can_list_members = bool(caps.get("can_list_members", False)) or is_admin
        can_edit_members = bool(caps.get("can_edit_members", False)) or is_admin
        can_archive = bool(caps.get("can_archive", kind == "folder"))
        can_mark_read = bool(caps.get("read_markers", True))

        channel_actions = []
        message_actions = []

        if kind != "folder" and can_send:
            channel_actions.append({"id": "send_message", "label": "Отправить", "icon": "📝"})
        if can_mark_read:
            channel_actions.append({"id": "mark_read", "label": "Прочитать всё", "icon": "✓"})
        if can_list_members:
            channel_actions.append({"id": "list_members", "label": "Участники", "icon": "👥"})
        if can_edit_members:
            channel_actions.append({"id": "edit_member", "label": "Изменить участника", "icon": "✏️"})

        if can_reply:
            message_actions.append({"id": "reply_message", "label": "Ответить", "icon": "↩"})
        if can_pin:
            message_actions.append({"id": "pin_message", "label": "Закрепить", "icon": "📌"})
        if can_archive:
            message_actions.append({"id": "archive_message", "label": "Архивировать", "icon": "🗄"})
        if can_delete:
            message_actions.append({"id": "delete_message", "label": "Удалить", "icon": "🗑", "confirm": True})

        return {
            "channel_actions": channel_actions,
            "message_actions": message_actions,
        }

    def _h_subchannel_actions(self, path: str):
        """GET /api/subchannels/<key>/actions — capability-driven actions."""
        from urllib.parse import unquote
        try:
            key_raw = path[len("/api/subchannels/"):-len("/actions")]
            channel_key = unquote(key_raw)
            item = self._get_subchannel(channel_key)
            if not item:
                return self._json({"error": f"subchannel '{channel_key}' not found"}, 404)
            payload = self._derive_subchannel_actions(item)
            self._json({
                "success": True,
                "channel_key": channel_key,
                **payload,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_subchannel_action_post(self, path: str):
        """POST /api/subchannels/<key>/actions/<action> — generic action dispatch."""
        from urllib.parse import unquote
        try:
            prefix = "/api/subchannels/"
            rest = path[len(prefix):]
            key_raw, action = rest.split("/actions/", 1)
            channel_key = unquote(key_raw)
            action = (action or "").strip()
            item = self._get_subchannel(channel_key)
            if not item:
                return self._json({"error": f"subchannel '{channel_key}' not found"}, 404)

            allowed = {
                a.get("id")
                for bucket in self._derive_subchannel_actions(item).values()
                for a in (bucket or [])
            }
            if action not in allowed:
                return self._json({"error": f"action '{action}' not allowed"}, 400)

            body = self._body()
            store = self.mind.tools.channel_store
            if action == "mark_read":
                return self._json(store.mark_read(channel_key))

            adapter = self.mind.tools.channel_registry.resolve(channel_key)
            if adapter is None or not hasattr(adapter, "execute"):
                return self._json({"success": False, "error": "adapter does not support actions"}, 501)

            command_map = {
                "send_message": "send",
                "reply_message": "send",
                "delete_message": "delete",
                "archive_message": "archive",
                "pin_message": "pin",
                "list_members": "list_members",
                "edit_member": "edit_member",
            }
            command = command_map.get(action, action)
            args = dict(body or {})
            if "text" in args and "body" not in args:
                args["body"] = args.get("text")
            if action == "reply_message" and args.get("message_external_id") and not args.get("in_reply_to"):
                args["in_reply_to"] = args.get("message_external_id")

            result = adapter.execute(command, args)
            if hasattr(result, "to_dict"):
                result = result.to_dict()
            result = dict(result or {})
            result.setdefault("success", False)
            result["action"] = action
            if result.get("success") and action == "pin_message":
                _project_channel_pinned_message(self.mind, channel_key=channel_key, body=body)
            self._json(result, 200 if result.get("success") else 400)
        except ValueError:
            self._json({"error": "Malformed subchannel action path"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_channels_capabilities(self):
        """GET /api/channels/capabilities — describe all registered adapters."""
        try:
            reg = self.mind.tools.channel_registry
            adapters = {
                key: value
                for key, value in (reg.describe_all() or {}).items()
                if not _is_hidden_channel_key(key)
            }
            self._json({
                "success": True,
                "adapters": adapters,
                "count": len(adapters),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_channels_connection_status(self):
        """GET /api/channels/connection_status — per-channel auth/connection status.

        Merges:
        - ChannelRegistry.describe_all() → capabilities (configured, needs_auth, etc.)
        - ResourceConnector.get_resources_status() → has_credentials, enabled per domain
        Returns list[dict] sorted by channel_key.
        """
        try:
            reg = self.mind.tools.channel_registry
            caps = {
                key: value
                for key, value in (reg.describe_all() or {}).items()
                if not _is_hidden_channel_key(key)
            }

            # Gather resource statuses keyed by domain/label for matching
            resource_map: dict = {}
            rc = getattr(
                getattr(self.mind.tools, "reflections", None),
                "_resource_connector", None
            )
            if rc is not None:
                for rs in rc.get_resources_status():
                    resource_map[rs.get("domain", "")] = rs
                    resource_map[rs.get("label", "").lower()] = rs

            result = []
            for key, cap in caps.items():
                entry: dict = {"channel_key": key, **cap}
                # Try to find matching resource record
                domain_guess = key.split(":")[-1]  # e.g. "email" from "email:primary"
                rs = resource_map.get(domain_guess) or resource_map.get(key)
                if rs:
                    entry["has_credentials"] = rs.get("has_credentials", None)
                    entry["resource_enabled"] = rs.get("enabled", True)
                    entry["credential_service"] = rs.get("credential_service", "")
                    entry["resource_label"] = rs.get("label", "")
                # Derive a simple display status
                if cap.get("needs_auth"):
                    if rs and not rs.get("has_credentials"):
                        entry["connection_status"] = "auth_required"
                    else:
                        entry["connection_status"] = "configured"
                else:
                    entry["connection_status"] = "ok"
                result.append(entry)

            result.sort(key=lambda x: x["channel_key"])
            self._json({"success": True, "channels": result, "count": len(result)})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_channel_messages(self, path: str, qs):
        """GET /api/channels/<key>/messages — paginated messages.

        ``<key>`` is URL-encoded (e.g. ``koan%3Aself`` for ``koan:self``).
        Query params: limit (default 50), before_id (pagination).
        """
        from urllib.parse import unquote
        try:
            # /api/channels/<key>/messages
            key_raw = path[len("/api/channels/"):-len("/messages")]
            channel_key = unquote(key_raw)
            limit = int((qs.get("limit", ["50"])[0]) or 50)
            before_raw = (qs.get("before_id", [""])[0] or "").strip()
            before_id = int(before_raw) if before_raw else 0

            tools = self.mind.tools
            adapter = tools.channel_registry.resolve(channel_key)
            if adapter is not None and hasattr(adapter, "list_messages"):
                msgs = adapter.list_messages(limit=limit, before_id=before_id)
            else:
                # On-demand sync for adapters that expose fetch_events()
                # (e.g. EmailAdapter). Authenticates, pulls new events from the
                # remote source, deduplicates via external_id and stores them in
                # channel_store before returning the stored list.
                if adapter is not None and hasattr(adapter, "fetch_events") and hasattr(adapter, "authenticate"):
                    try:
                        auth = adapter.authenticate({})
                        if getattr(auth, "authenticated", False):
                            cursor = tools.channel_store.get_cursor(channel_key)
                            fetched = adapter.fetch_events(cursor=cursor, limit=limit)
                            for event in (getattr(fetched, "events", None) or []):
                                subject = event.get("subject", "")
                                body = event.get("body", "")
                                # Compose readable text: subject header + body preview
                                if subject:
                                    text = f"{subject}\n\n{body[:1000]}" if body else subject
                                else:
                                    text = (body or "")[:1000]
                                tools.channel_store.append_message(
                                    channel_key=channel_key,
                                    text=text,
                                    sender=event.get("from_name") or event.get("from", ""),
                                    direction="in",
                                    external_id=event.get("uid") or event.get("message_id") or "",
                                    received_at=event.get("timestamp"),
                                    metadata={
                                        "subject": subject,
                                        "from": event.get("from", ""),
                                        "from_name": event.get("from_name", ""),
                                        "folder": event.get("folder", ""),
                                    },
                                )
                            next_cursor = getattr(fetched, "next_cursor", None)
                            if next_cursor:
                                tools.channel_store.set_cursor(channel_key, next_cursor)
                    except Exception:  # noqa: BLE001 — best-effort sync
                        pass

                raw = tools.channel_store.list_messages(
                    channel_key, limit=limit, before_id=before_id,
                )
                msgs = []
                for m in raw:
                    d = m.get("data", {}) or {}
                    msgs.append({
                        "id": m.get("id"),
                        "title": m.get("title", ""),
                        "description": m.get("description", ""),
                        "created_at": m.get("created_at", ""),
                        "data": {
                            "channel_key": d.get("channel_key", channel_key),
                            "direction": d.get("direction", "in"),
                            "sender": d.get("sender", ""),
                            "external_id": d.get("external_id", ""),
                            "read": bool(d.get("read", False)),
                            "attachments": d.get("attachments", []),
                            "reply_to": d.get("reply_to", ""),
                            "metadata": d.get("metadata", {}) if isinstance(d.get("metadata", {}), dict) else {},
                            "received_at": float(d.get("received_at", 0) or 0),
                        },
                    })
            self._json({
                "success": True,
                "channel_key": channel_key,
                "messages": msgs,
                "count": len(msgs),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_channel_post(self, path: str):
        """POST /api/channels/<key>/send or /read.

        /send body: { "text": "...", "attachments": [...]? }
        /read body: { }  (marks all messages as read)
        """
        from urllib.parse import unquote
        try:
            if path.endswith("/send"):
                key_raw = path[len("/api/channels/"):-len("/send")]
                action = "send"
            elif path.endswith("/read"):
                key_raw = path[len("/api/channels/"):-len("/read")]
                action = "read"
            else:
                return self._json({"error": "Unknown channel action"}, 404)
            channel_key = unquote(key_raw)

            tools = self.mind.tools
            store = tools.channel_store

            if action == "read":
                r = store.mark_read(channel_key)
                return self._json(r)

            # action == "send"
            body = self._body()
            text = (body.get("text") or "").strip()
            if not text:
                return self._json({"error": "Empty text"}, 400)

            # For koan:self, delegate to the existing chat path so the agent
            # loop is reused unchanged. The GUI should stream /api/chat
            # directly for this case — we still accept /send for clients that
            # want a simple non-streaming write.
            if channel_key == "koan:self":
                return self._json({
                    "success": True,
                    "delegate": "/api/chat",
                    "note": "Для Koan используйте /api/chat (stream).",
                })

            adapter = tools.channel_registry.resolve(channel_key)
            attachments = body.get("attachments") or []
            sender = body.get("sender") or "user"

            # Persist the outgoing message locally first.
            local = store.append_message(
                channel_key=channel_key,
                text=text,
                direction="out",
                sender=sender,
                attachments=attachments,
                mark_unread=False,
            )
            if not local.get("success"):
                return self._json(local, 400)

            # Delegate delivery to the adapter if present.
            delivery = {"delivered": False}
            if adapter is not None and hasattr(adapter, "send"):
                try:
                    res = adapter.send(
                        text=text, channel_key=channel_key,
                        attachments=attachments,
                    )
                    delivery = {"delivered": True, "result": res}
                except Exception as e:
                    delivery = {"delivered": False, "error": str(e)}  # type: ignore[dict-item]

            return self._json({
                "success": True,
                "message": local.get("message"),
                "delivery": delivery,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # Conversations → gui_handlers/conversations.py (ConversationsHandlersMixin)


# ═══════════════════════════════════════════════════
#  Entry point
# ═══════════════════════════════════════════════════

def _announce_session_token(port: int, session_token: str) -> None:
    """Токен — только в консоль, один раз при старте; log.* его не видит."""
    _safe_print("  🔑 LAN-доступ включён. Токен сессии (только здесь, в лог не пишется):")
    _safe_print(f"     {session_token}")
    _safe_print(f"     С другого устройства: http://<адрес-этой-машины>:{port}/?token={session_token}")


@contextmanager
def _managed_body_runtime(mind, enabled):
    """Own the optional Body image lifetime across every GUI startup path."""
    runtime = None

    def close():
        nonlocal runtime
        owner, runtime = runtime, None
        if owner is not None:
            try:
                owner.close()
            except Exception:
                log.warn("gui", "Завершение канала изображений требует проверки")

    try:
        if enabled:
            from body_image_runtime import BodyImageRuntime

            runtime = BodyImageRuntime.start(mind)
        yield close
    finally:
        close()


def start_gui(port: int = 3000, no_browser: bool = False, workspace: str = None,
              allow_lan: bool = False, managed_body_images: bool = False,
              _production_launch=None):
    """Запуск GUI-сервера Koan.

    allow_lan=False (умолчание) — сервер слушает только 127.0.0.1.
    allow_lan=True (флаг --allow-lan либо KOAN_GUI_ALLOW_LAN=1) — 0.0.0.0, и каждый
    /api/* не с петли требует Authorization: Bearer <token>; токен минтится на процесс
    и печатается один раз в консоль (в log.* не пишется).
    """
    from single_instance import require_single_instance

    require_single_instance()

    allow_lan = _allow_lan_enabled(allow_lan)
    host = _gui_bind_host(allow_lan)
    session_token = _mint_session_token(allow_lan)
    _safe_print(f"\n  🌐 Запуск Koan GUI на порту {port} ({host})...")
    if session_token:
        _announce_session_token(port, session_token)

    # The launch is private process input, never an HTTP/CLI/config setting.
    publisher = None
    if _production_launch is not None:
        from body_policy_publisher import ProductionPublisher
        publisher = ProductionPublisher(_production_launch)
    if os.environ.get("KOAN_PRODUCT_INBOX_SMOKE") == "1":
        from product_inbox_smoke import install_product_inbox_smoke_model_refusal
        install_product_inbox_smoke_model_refusal()
    mind = KoanConsciousness(workspace=workspace)
    with _managed_body_runtime(mind, managed_body_images) as close_managed_images:
        try:
            try:
                return _run_gui(mind, port, no_browser, workspace, allow_lan, host,
                                session_token, close_managed_images, publisher)
            finally:
                if publisher is not None:
                    publisher.close()
        except BaseException:
            # This also covers failures before _run_gui reaches its serve finally.
            from runtime_shutdown import shutdown_runtime_with_retry
            shutdown_runtime_with_retry(mind)
            raise


def _close_http_server_after_loop(server):
    """Release the listening socket after either GUI request loop has exited."""
    server.server_close()


def _run_gui(mind, port, no_browser, workspace, allow_lan, host, session_token,
             close_managed_images, publisher=None):
    """Run the existing GUI after its optional image owner has been admitted."""
    try:
        from product_inbox_smoke import install_product_inbox_smoke_fixture

        fixture_result = install_product_inbox_smoke_fixture(mind)
        if fixture_result.get("enabled"):
            log.ok("gui", f"Product Inbox smoke fixture ready: {fixture_result}")
    except Exception as e:
        log.warn("gui", f"Product Inbox smoke fixture failed: {e}")

    # GUI prompt
    gui_prompt_file = Path(__file__).parent / "prompts" / "gui.md"
    gui_prompt = ""
    if gui_prompt_file.exists():
        gui_prompt = gui_prompt_file.read_text(encoding="utf-8")

    # Event queue для GUI-инструментов. /api/events читает только шину, поэтому
    # это мост на неё: обычную очередь здесь не разбирал бы никто.
    sse_bus = SSEBus.instance()
    gui_events = LegacyQueueBridge(sse_bus, tool_manager=mind.tools)
    mind.tools._bind_ask_bus(sse_bus)
    mind.tools._gui_events = gui_events
    # Канал toast-всплывашек: notifier.notify_user(...) пишет сюда же.
    try:
        import notifier as _notifier
        _notifier.bind_gui_events(gui_events)
    except Exception:
        pass

    # Activity log
    activity_log = ActivityLog()
    mind.tools._activity_log = activity_log

    # Reflections
    # The eyes context for the chat: eyes_now watches what the person does (eyes_context)
    try:
        import eyes_context
        eyes_context.start(mind.config)
    except Exception as e:
        log.warn("eyes", f"глаза не запущены: {e}")

    # Context store
    ctx_store = ContextStore(mind.tools.data_root)

    # ── Unified Architecture: Queue + SSEBus + Executor ──
    priority_queue = KoanPriorityQueue()
    sse_bus.set_feed(mind.tools.feed)

    # Wire SSEBus into tools (for ask_user SSE routing)
    mind.tools._sse_bus = sse_bus

    # Wire PresenceBus into SSEBus (so presence events multiplex into /api/events)
    presence_bus = PresenceBus.instance()
    presence_bus.wire(sse_bus=sse_bus)

    # M1.5: wire SSE bus into ChannelStore for live channel events.
    try:
        mind.tools.channel_store.set_sse_bus(sse_bus)
    except Exception:
        pass

    # Wire queue to reflections engine (producer mode)
    mind.tools.reflections._priority_queue = priority_queue

    executor = UnifiedExecutor(
        mind=mind,
        queue=priority_queue,
        bus=sse_bus,
        reflections=mind.tools.reflections,
    )
    if publisher is not None:
        publisher.start(executor)
    server = BoundedThreadingHTTPServer((host, port), KoanGUIHandler)
    server.allow_lan = allow_lan
    server.session_token = session_token
    server.mind = mind
    # ГР-15: the graph tab reads the general graph of the data root: the koan folder from
    # sources, build/entities in koan.exe (ARCH-3437 С3).
    try:
        from body_bridge import code_root, koan_root
        server.resource_graph_root = koan_root()
        graph_code_root = code_root()
    except Exception:
        server.resource_graph_root = graph_code_root = None
    graph_autobuild_stop = threading.Event()
    # koan.exe runs no .py itself: the autobuild pass needs the tools' Python (ARCH-3437 С6).
    if server.resource_graph_root is not None and not getattr(sys, 'frozen', False):
        def _graph_autobuild_loop():
            import subprocess
            from feature_flags import GRAPH_AUTOBUILD_ENABLED
            root = server.resource_graph_root
            script = graph_code_root / 'instruments/resource-graph' / 'graph_autobuild.py'
            while not graph_autobuild_stop.is_set():
                enabled = mind.feature_flags.get(GRAPH_AUTOBUILD_ENABLED)
                if enabled and script.is_file():
                    try:
                        subprocess.run([sys.executable, str(script), '--root', str(root), '--once'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=1800, check=False)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if graph_autobuild_stop.wait(1800 if enabled else 30):
                    break
        threading.Thread(target=_graph_autobuild_loop, name='graph-autobuild', daemon=True).start()
    # Eyes and the resource graph record their facts as entities through their adapters
    # (ARCH-3437 С9, Q-168 а): loaded into Koan, given a bridge narrowed to the project's types.
    import project_entities
    server.project_entities_stop = project_entities.start_for(mind)
    server.gui_prompt = gui_prompt
    server.gui_events = gui_events
    server.activity_log = activity_log
    server.context_store = ctx_store
    server.priority_queue = priority_queue
    server.sse_bus = sse_bus
    server.executor = executor
    if os.environ.get("KOAN_PRODUCT_INBOX_SMOKE") == "1":
        from product_inbox_smoke import ProductInboxSmokeModelRefused
        try:
            mind.tools.reflections.start()
        except ProductInboxSmokeModelRefused as exc:
            log.warn("product-smoke", str(exc))
    else:
        mind.tools.reflections.start()
    mind.tools.activity_monitor.start()
    executor.start()

    runtime_health_monitor = None
    try:
        from runtime_health import RuntimeHealthMonitor

        runtime_health_monitor = RuntimeHealthMonitor(
            mind=mind,
            server=server,
            executor=executor,
            interval_seconds=10.0,
        )
        server.runtime_health_monitor = runtime_health_monitor
    except Exception as e:
        log.warn("runtime_health", f"monitor failed to start: {e}")
        server.runtime_health_monitor = None

    connection_health_monitor = None
    try:
        from connection_health import ConnectionHealthMonitor

        connection_health_monitor = ConnectionHealthMonitor(
            tools=mind.tools,
            entity_manager=getattr(mind, "entity_manager", None) or getattr(mind.tools, "entity_manager", None),
            data_root=getattr(mind, "data_root", None) or getattr(mind.tools, "data_root", None),
            profile=str((getattr(mind, "config", {}) or {}).get("active_profile") or "") if isinstance(getattr(mind, "config", None), dict) else "",
            interval_seconds=_connection_health_interval_seconds(mind),
        )
        connection_health_monitor.start(run_immediately=True)
        server.connection_health_monitor = connection_health_monitor
    except Exception as e:
        log.warn("connections", f"Connection health monitor failed to start: {e}")
        server.connection_health_monitor = None

    beta_feedback_batcher = None
    try:
        beta_feedback_batcher = BetaFeedbackBatcher(
            entity_manager=getattr(mind, "entity_manager", None) or getattr(mind.tools, "entity_manager", None),
            data_root=getattr(mind, "data_root", None) or getattr(mind.tools, "data_root", None),
            relay_config_provider=lambda: _beta_feedback_relay_config(mind),
            interval_seconds=_beta_feedback_interval_seconds(mind),
        )
        beta_feedback_batcher.start(run_immediately=False)
        server.beta_feedback_batcher = beta_feedback_batcher
    except Exception as e:
        log.warn("beta_feedback", f"Beta feedback batcher failed to start: {e}")
        server.beta_feedback_batcher = None

    url = f"http://localhost:{port}"
    try:
        from relay_http_tunnel import publish_gui_port

        publish_gui_port(mind.tools.data_root, port)
    except Exception as e:
        log.warn("gui", f"gui port publish failed: {e}")
    log.ok("gui", f"GUI доступен: {url}")
    _safe_print(f"  ✓ GUI доступен: {url}")
    _safe_print("  Ctrl+C для остановки\n")

    # ── System tray icon ──
    tray = None
    try:
        from koan_tray import KoanTray

        def _tray_quit():
            """Остановка из трея — останавливаем HTTP-сервер."""
            _safe_print("\n  Остановка через системный трей...")
            try:
                server.shutdown()
            except Exception:
                pass

        tray = KoanTray(port=port, on_quit=_tray_quit)
        tray.start()
        tray.notify("Koan AI запущен", f"GUI доступен: {url}")
        _safe_print("  ✓ Иконка в системном трее")
    except Exception as e:
        _safe_print(f"  ⚠ Трей недоступен: {e}")
        tray = None

    if not no_browser:
        webbrowser.open(url)

    try:
        if runtime_health_monitor is not None:
            from runtime_health import serve_forever_with_health
            serve_forever_with_health(server, runtime_health_monitor)
        else:
            server.serve_forever()
    except KeyboardInterrupt:
        _safe_print("\n  Остановка GUI (Ctrl+C)...")
    except Exception as e:
        _safe_print(f"\n  ⚠ GUI упал с ошибкой: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
    except BaseException as e:
        _safe_print(f"\n  ⚠ GUI: BaseException: {type(e).__name__}: {e}")
    finally:
        graph_autobuild_stop.set()
        if publisher is not None and not publisher.close():
            log.warn('gui', 'Production Body cleanup pending; original owners retained')
        close_managed_images()
        _safe_print("  Остановка GUI...")
        if tray:
            try:
                tray.stop()
            except Exception:
                pass
        try:
            if connection_health_monitor is not None:
                connection_health_monitor.stop()
        except Exception:
            pass
        try:
            if beta_feedback_batcher is not None:
                beta_feedback_batcher.stop(flush=True)
        except Exception:
            pass
        try:
            from gui_handlers.body_services import shutdown_body_switches
            shutdown_body_switches(server)
        except Exception:
            pass
        try:
            executor.stop()
        except Exception:
            pass
        try:
            mind.tools.reflections.stop()
        except Exception:
            pass
        try:
            mind.tools.activity_monitor.stop()
        except Exception:
            pass
        try:
            import eyes_context
            eyes_context.stop()
        except Exception:
            pass
        try:
            mind.tools.feed.stop()
        except Exception:
            pass
        try:
            from runtime_shutdown import shutdown_runtime_with_retry

            shutdown_runtime_with_retry(mind)
        except Exception:
            pass
        try:
            _close_http_server_after_loop(server)
        except Exception:
            pass
        log.close()
        _safe_print("  ✓ GUI остановлен\n")


if __name__ == "__main__":
    start_gui(port=args.port, no_browser=args.no_browser, allow_lan=args.allow_lan,
              managed_body_images=args.managed_body_images)
