"""Обрабатывает inbound-сообщения после verified MVP send с привязкой к активным watch.
Модуль обеспечивает приватность и идентификацию входящих данных, создавая draft следующего действия.
Основной класс `ChannelInboundFollowupProcessor` управляет жизненным циклом watch и классификацией.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import time
from typing import Any, Callable, Mapping

from contracts.context_packet import TargetRef
from route_memory import RouteMemory


FOLLOWUP_WINDOW_SECONDS = 30 * 60
MAX_CLASSIFIER_SNIPPET_CHARS = 240


class ChannelInboundFollowupProcessor:
    """P5 inbound loop for replies after verified MVP sends.

    The processor is deliberately mechanical: it attributes an incoming
    channel_message to an active verified-send watch, runs privacy and identity
    gates before classification, then creates at most one user-approved next
    action draft for that watch.
    """

    def __init__(
        self,
        *,
        entity_manager: Any,
        channel_store: Any = None,
        route_memory: RouteMemory | None = None,
        data_root: str | None = None,
        person_resolver_getter: Callable[[], Any] | None = None,
        device_hmac_key_getter: Callable[[], str] | None = None,
        classifier: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.entity_manager = entity_manager
        self.channel_store = channel_store
        self.route_memory = route_memory or RouteMemory(None)
        self.person_resolver_getter = person_resolver_getter or (lambda: None)
        self.device_hmac_key_getter = device_hmac_key_getter or (lambda: "")
        self.classifier = classifier or classify_inbound_followup
        self.now_fn = now_fn or time.time
        self.data_root = data_root or ""

    def register_verified_send(
        self,
        *,
        request_id: int | str,
        entry_data: Mapping[str, Any],
        delivery_result: Mapping[str, Any],
    ) -> dict[str, Any]:
        delivery = dict(delivery_result or {})
        if str(delivery.get("status") or "").strip() != "verified":
            return {"success": False, "skipped": True, "reason": "delivery is not verified"}
        verified_at = _parse_timestamp(delivery.get("verified_at")) or self.now_fn()
        action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), Mapping) else {}
        target = action.get("target") if isinstance(action, Mapping) else {}
        target_ref = str(delivery.get("target_ref") or (target or {}).get("ref") or "").strip()
        channel = str(delivery.get("channel") or action.get("channel") or "").strip()
        channel_id = str(action.get("channel_id") or "").strip()
        channel_key = _channel_key_for_target(target_ref, channel, channel_id)
        if not channel_key or not target_ref:
            return {"success": False, "skipped": True, "reason": "target is unavailable"}

        self._ensure_subchannel_watch_type()
        source_id = f"mvp.inbound_followup.{request_id}"
        existing = self._find_watch_by_source(source_id)
        expires_at = verified_at + FOLLOWUP_WINDOW_SECONDS
        data = {
            "kind": "mvp_inbound_followup",
            "schema_version": "mvp_inbound_followup_watch.v1",
            "source_id": source_id,
            "approval_request_id": str(request_id),
            "channel_key": channel_key,
            "target_ref": target_ref,
            "ledger_operation_id": str(entry_data.get("ledger_operation_id") or delivery.get("ledger_operation_id") or ""),
            "verified_at": verified_at,
            "expires_at": expires_at,
            "window_seconds": FOLLOWUP_WINDOW_SECONDS,
            "status": "active",
            "enabled": True,
            "hits_count": 0,
            "last_hit_at": 0,
            "last_hit_preview": "",
            "metadata": {
                "message_id": str(delivery.get("message_id") or ""),
                "idempotency_key": str(delivery.get("idempotency_key") or entry_data.get("idempotency_key") or ""),
            },
        }
        if existing:
            merged = {**dict(existing.get("data") or {}), **data}
            result = self.entity_manager.update_entry("subchannel_watch", int(existing.get("id") or 0), data=merged)
            return {"success": True, "watch_id": str(existing.get("id") or ""), "updated": True, "result": result}
        result = self.entity_manager.add_entry(
            "subchannel_watch",
            f"Inbound follow-up: {channel_key}",
            "Bounded reply watch after a verified MVP send.",
            data,
        )
        entry = result.get("entry") if isinstance(result, Mapping) else None
        return {"success": True, "watch_id": str((entry or {}).get("id") or ""), "created": True, "result": result}

    def process_channel_message(self, message_entry: Mapping[str, Any]) -> dict[str, Any]:
        message = dict(message_entry or {})
        data = dict(message.get("data") or {})
        if str(data.get("direction") or "").strip().lower() != "in":
            return {"success": True, "skipped": True, "reason": "not inbound"}
        channel_key = str(data.get("channel_key") or "").strip()
        if not channel_key:
            return {"success": True, "skipped": True, "reason": "missing channel_key"}
        for watch in self._active_watches(channel_key):
            watch_data = dict(watch.get("data") or {})
            if not self._matches_attribution_gate(watch_data, message):
                continue
            return self._process_matched_message(watch, message)
        return {"success": True, "skipped": True, "reason": "no matching follow-up watch"}

    def convert_candidate_to_task(self, request_id: int | str, entry_data: Mapping[str, Any], *, title: str = "", description: str = "") -> dict[str, Any]:
        data = dict(entry_data or {})
        inbound = dict(data.get("inbound_followup") or {})
        snippet = str(inbound.get("snippet") or "").strip()
        task_title = _safe_text(title, limit=120) or "Follow up on channel reply"
        task_description = _safe_text(description, limit=1000) or snippet or str(data.get("context") or "")
        self._ensure_tasks_type()
        result = self.entity_manager.add_entry(
            "tasks",
            task_title,
            task_description,
            {
                "source_type": "mvp_inbound_followup",
                "source_id": str(data.get("source_id") or request_id),
                "status": "pending",
                "channel_key": inbound.get("channel_key", ""),
                "channel_message_id": inbound.get("channel_message_id", ""),
                "approval_request_id": inbound.get("approval_request_id", ""),
            },
        )
        task_entry = result.get("entry") if isinstance(result, Mapping) else None
        updated = {
            **data,
            "status": "answered",
            "decision": "convert_to_task",
            "converted_task_id": str((task_entry or {}).get("id") or ""),
            "answered_at": _iso(self.now_fn()),
        }
        self.entity_manager.update_entry("user_requests", int(request_id), data=updated)
        self._mark_watch_outcome(inbound, "task_candidate")
        return {"success": True, "task_id": updated["converted_task_id"], "request_data": updated}

    def ignore_candidate_thread(self, request_id: int | str, entry_data: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(entry_data or {})
        inbound = dict(data.get("inbound_followup") or {})
        updated = {
            **data,
            "status": "answered",
            "decision": "ignore_thread",
            "approval_status": "ignored",
            "answered_at": _iso(self.now_fn()),
        }
        self.entity_manager.update_entry("user_requests", int(request_id), data=updated)
        self._record_route_memory(inbound, "ignored")
        self._mark_watch_outcome(inbound, "ignored")
        return {"success": True, "request_data": updated}

    def _process_matched_message(self, watch: Mapping[str, Any], message: Mapping[str, Any]) -> dict[str, Any]:
        watch_id = str(watch.get("id") or "")
        watch_data = dict(watch.get("data") or {})
        if watch_data.get("candidate_request_id"):
            return {"success": True, "skipped": True, "reason": "candidate already exists"}
        message_id = str(message.get("id") or "")
        data = dict(message.get("data") or {})
        identity = self._resolve_sender_identity(data)
        if identity.get("ambiguous"):
            request_id = self._create_sender_ambiguity_request(watch_id, watch_data, message, identity)
            self._update_watch(watch, {
                "status": "sender_ambiguous",
                "candidate_request_id": request_id,
                "matched_message_id": message_id,
                "hits_count": int(watch_data.get("hits_count", 0) or 0) + 1,
                "last_hit_at": self.now_fn(),
                "last_hit_preview": _redacted_snippet(message.get("description") or ""),
            })
            return {"success": True, "action": "sender_ambiguity_request", "request_id": request_id}
        if identity.get("conversation_blacklisted"):
            sighting_id = self._store_identifier_sighting(watch_id, watch_data, message, identity)
            self._update_watch(watch, {
                "status": "privacy_restricted",
                "matched_message_id": message_id,
                "identifier_sighting_id": sighting_id,
                "hits_count": int(watch_data.get("hits_count", 0) or 0) + 1,
                "last_hit_at": self.now_fn(),
                "last_hit_preview": "privacy restricted",
            })
            return {"success": True, "action": "privacy_restricted", "identifier_sighting_id": sighting_id}

        classifier_input = self._classifier_input(watch_id, watch_data, message, identity)
        classification = dict(self.classifier(classifier_input) or {})
        kind = str(classification.get("kind") or "ignore").strip()
        request_id = ""
        if kind != "ignore":
            request_id = self._create_next_action_request(watch_id, watch_data, message, identity, classification)
        self._update_watch(watch, {
            "status": "candidate_created" if request_id else "ignored",
            "candidate_request_id": request_id,
            "classification": _safe_classification(classification),
            "matched_message_id": message_id,
            "hits_count": int(watch_data.get("hits_count", 0) or 0) + 1,
            "last_hit_at": self.now_fn(),
            "last_hit_preview": classifier_input.get("snippet", ""),
        })
        return {"success": True, "action": kind, "request_id": request_id}

    def _classifier_input(self, watch_id: str, watch_data: Mapping[str, Any], message: Mapping[str, Any], identity: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(message.get("data") or {})
        metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
        return {
            "watch_id": watch_id,
            "approval_request_id": str(watch_data.get("approval_request_id") or ""),
            "ledger_operation_id": str(watch_data.get("ledger_operation_id") or ""),
            "channel_key": str(data.get("channel_key") or watch_data.get("channel_key") or ""),
            "target_ref": str(watch_data.get("target_ref") or ""),
            "channel_message_id": str(message.get("id") or ""),
            "message_external_id": str(data.get("external_id") or ""),
            "received_at": float(data.get("received_at", 0) or 0),
            "snippet": _redacted_snippet(message.get("description") or ""),
            "sender_redacted": _sender_redacted(data),
            "sender_identity": _safe_identity(identity),
            "metadata": _safe_metadata_summary(metadata),
        }

    def _create_next_action_request(
        self,
        watch_id: str,
        watch_data: Mapping[str, Any],
        message: Mapping[str, Any],
        identity: Mapping[str, Any],
        classification: Mapping[str, Any],
    ) -> str:
        classifier_input = self._classifier_input(watch_id, watch_data, message, identity)
        source_id = f"mvp.inbound_followup.candidate.{watch_id}.{classifier_input['channel_message_id']}"
        existing = self._find_user_request_by_source(source_id)
        if existing:
            return str(existing.get("id") or "")
        target_ref = str(watch_data.get("target_ref") or classifier_input.get("channel_key") or "")
        channel, channel_id = _channel_parts(target_ref)
        reply_text = _suggested_reply(classifier_input, classification)
        action = {
            "type": "channel_send",
            "capability_id": "send_message",
            "target": {"type": "channel", "ref": target_ref},
            "channel": channel,
            "channel_id": channel_id,
            "text": reply_text,
            "reply_to": classifier_input.get("message_external_id", ""),
            "revision_index": 0,
            "idempotency_key": hashlib.sha256(f"{target_ref}\n{reply_text}\ninbound:{watch_id}:{classifier_input['channel_message_id']}".encode("utf-8")).hexdigest()[:16],
        }
        revision = {"index": 0, "text": reply_text, "attachments": [], "created_at": self.now_fn()}
        inbound = {**classifier_input, "classification": _safe_classification(classification)}
        question = f"Approve a reply draft for {target_ref}?"
        result = self.entity_manager.add_entry(
            "user_requests",
            "Inbound reply candidate",
            f"[mvp_inbound_followup#{watch_id}] {question}",
            {
                "source_type": "mvp_runtime",
                "source_id": source_id,
                "kind": "channel_send_draft",
                "schema_version": "channel_send_draft.v1",
                "draft_origin": "inbound_followup",
                "question": question,
                "status": "pending",
                "approval_status": "pending",
                "context": f"Inbound message snippet: {classifier_input.get('snippet', '')}",
                "idempotency_key": action["idempotency_key"],
                "revisions": [revision],
                "active_revision_index": 0,
                "target_identity": _safe_identity(identity),
                "approval_display": {
                    "target_label": target_ref,
                    "route_label": target_ref,
                    "identity_label": str(identity.get("display_label") or identity.get("person_state") or ""),
                },
                "attachments": [],
                "risk": {"level": "low", "reasons": ["reply requires approval"]},
                "approval_action": action,
                "inbound_followup": inbound,
            },
        )
        entry = result.get("entry") if isinstance(result, Mapping) else None
        return str((entry or {}).get("id") or "")

    def _create_sender_ambiguity_request(
        self,
        watch_id: str,
        watch_data: Mapping[str, Any],
        message: Mapping[str, Any],
        identity: Mapping[str, Any],
    ) -> str:
        data = dict(message.get("data") or {})
        source_id = f"mvp.inbound_followup.sender_ambiguity.{watch_id}.{message.get('id')}"
        existing = self._find_user_request_by_source(source_id)
        if existing:
            return str(existing.get("id") or "")
        question = f"Which person sent the new message in {watch_data.get('channel_key', 'the channel')}?"
        result = self.entity_manager.add_entry(
            "user_requests",
            "Inbound sender clarification required",
            f"[mvp_inbound_followup#{watch_id}] {question}",
            {
                "source_type": "mvp_inbound_followup",
                "source_id": source_id,
                "kind": "inbound_sender_ambiguity",
                "schema_version": "inbound_sender_ambiguity.v1",
                "question": question,
                "status": "pending",
                "context": "A new inbound message matched a verified send, but sender identity is ambiguous. Koan must not guess.",
                "channel_key": data.get("channel_key", ""),
                "channel_message_id": str(message.get("id") or ""),
                "approval_request_id": str(watch_data.get("approval_request_id") or ""),
                "sender_redacted": _sender_redacted(data),
                "candidates": identity.get("candidates", []),
            },
        )
        entry = result.get("entry") if isinstance(result, Mapping) else None
        return str((entry or {}).get("id") or "")

    def _store_identifier_sighting(
        self,
        watch_id: str,
        watch_data: Mapping[str, Any],
        message: Mapping[str, Any],
        identity: Mapping[str, Any],
    ) -> str:
        self._ensure_identifier_sighting_type()
        data = dict(message.get("data") or {})
        metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
        value_redacted = str(identity.get("value_redacted") or metadata.get("value_redacted") or _sender_redacted(data)).strip()
        value_hmac = str(identity.get("value_hmac") or metadata.get("value_hmac") or self._hmac_sender(data)).strip()
        payload = {
            "identifier_type": str(identity.get("identifier_type") or metadata.get("identifier_type") or "channel_sender"),
            "value_redacted": value_redacted or "unknown",
            "value_hmac": value_hmac,
            "role_hint": "inbound_sender",
            "evidence_refs": [f"channel_message#{message.get('id')}", f"subchannel_watch#{watch_id}"],
            "surface_id": str(data.get("channel_key") or watch_data.get("channel_key") or ""),
            "recorded_action_id": f"channel_message#{message.get('id')}",
            "ts": float(data.get("received_at", 0) or self.now_fn()),
            "confidence": float(identity.get("confidence") or 0.5),
            "person_id": str(identity.get("person_id") or "") or None,
            "pii_ref": str(identity.get("pii_ref") or metadata.get("pii_ref") or "") or None,
        }
        result = self.entity_manager.add_entry(
            "identifier_sighting",
            f"inbound sender: {payload['value_redacted']}",
            "",
            payload,
        )
        entry = result.get("entry") if isinstance(result, Mapping) else None
        return str((entry or {}).get("id") or "")

    def _resolve_sender_identity(self, data: Mapping[str, Any]) -> dict[str, Any]:
        metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
        for key in ("sender_identity", "target_identity"):
            value = metadata.get(key)
            if isinstance(value, Mapping):
                identity = dict(value)
                identity["ambiguous"] = _identity_is_ambiguous(identity, metadata)
                return identity
        resolver = self.person_resolver_getter()
        method = getattr(resolver, "channel_target_identity", None)
        if callable(method):
            try:
                identity = method(
                    kind=str(metadata.get("kind") or "dm"),
                    title=str(data.get("sender") or ""),
                    metadata=metadata,
                )
                if isinstance(identity, Mapping):
                    resolved = dict(identity)
                    resolved["ambiguous"] = _identity_is_ambiguous(resolved, metadata)
                    return resolved
            except Exception:
                pass
        candidates = metadata.get("person_candidates") if isinstance(metadata.get("person_candidates"), list) else []
        return {
            "person_state": "ambiguous" if len(candidates) > 1 else "unknown",
            "display_label": _sender_redacted(data),
            "ambiguous": len(candidates) > 1,
            "candidates": _safe_candidates(candidates),
            "conversation_blacklisted": bool(metadata.get("conversation_blacklisted")),
            "value_redacted": str(metadata.get("value_redacted") or ""),
            "value_hmac": str(metadata.get("value_hmac") or ""),
            "identifier_type": str(metadata.get("identifier_type") or ""),
            "pii_ref": str(metadata.get("pii_ref") or ""),
        }

    def _matches_attribution_gate(self, watch_data: Mapping[str, Any], message: Mapping[str, Any]) -> bool:
        data = dict(message.get("data") or {})
        if str(data.get("channel_key") or "") != str(watch_data.get("channel_key") or ""):
            return False
        received_at = float(data.get("received_at", 0) or self.now_fn())
        verified_at = float(watch_data.get("verified_at", 0) or 0)
        if verified_at <= 0:
            return False
        delta = received_at - verified_at
        if delta < 0 or delta > FOLLOWUP_WINDOW_SECONDS:
            return False
        metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
        target_ref = str(watch_data.get("target_ref") or "")
        message_refs = {
            str(data.get("channel_key") or ""),
            str(metadata.get("target_ref") or ""),
            str(metadata.get("thread_target_ref") or ""),
        }
        return target_ref in message_refs

    def _active_watches(self, channel_key: str) -> list[dict[str, Any]]:
        self._ensure_subchannel_watch_type()
        try:
            result = self.entity_manager.list_entries("subchannel_watch", fields=["*"], limit=0) or {}
        except TypeError:
            result = self.entity_manager.list_entries("subchannel_watch", fields=["*"]) or {}
        except Exception:
            return []
        now = self.now_fn()
        out: list[dict[str, Any]] = []
        for item in result.get("items", []) or []:
            data = item.get("data") if isinstance(item, Mapping) else None
            if not isinstance(data, Mapping):
                continue
            if str(data.get("kind") or "") != "mvp_inbound_followup":
                continue
            if str(data.get("channel_key") or "") != channel_key:
                continue
            if data.get("enabled") is False or str(data.get("status") or "active") not in {"active"}:
                continue
            if float(data.get("expires_at", 0) or 0) < now:
                continue
            out.append(dict(item))
        return out

    def _find_watch_by_source(self, source_id: str) -> dict[str, Any] | None:
        try:
            result = self.entity_manager.list_entries("subchannel_watch", fields=["*"], limit=0) or {}
        except Exception:
            return None
        for item in result.get("items", []) or []:
            data = item.get("data") if isinstance(item, Mapping) else None
            if isinstance(data, Mapping) and str(data.get("source_id") or "") == source_id:
                return dict(item)
        return None

    def _find_user_request_by_source(self, source_id: str) -> dict[str, Any] | None:
        try:
            result = self.entity_manager.list_entries("user_requests", fields=["*"], limit=0) or {}
        except Exception:
            return None
        for item in result.get("items", []) or []:
            data = item.get("data") if isinstance(item, Mapping) else None
            if isinstance(data, Mapping) and str(data.get("source_id") or "") == source_id and str(data.get("status") or "") == "pending":
                return dict(item)
        return None

    def _update_watch(self, watch: Mapping[str, Any], patch: Mapping[str, Any]) -> None:
        data = {**dict(watch.get("data") or {}), **dict(patch or {})}
        try:
            self.entity_manager.update_entry("subchannel_watch", int(watch.get("id") or 0), data=data)
        except Exception:
            pass

    def _mark_watch_outcome(self, inbound: Mapping[str, Any], status: str) -> None:
        watch_id = str(inbound.get("watch_id") or "").strip()
        if not watch_id:
            return
        try:
            entry = self.entity_manager.get_entry("subchannel_watch", int(watch_id))
            watch = entry.get("entry") if isinstance(entry, Mapping) else None
            if isinstance(watch, Mapping):
                self._update_watch(watch, {"status": status, "completed_at": self.now_fn()})
        except Exception:
            pass

    def _record_route_memory(self, inbound: Mapping[str, Any], outcome: str) -> None:
        target_ref = str(inbound.get("target_ref") or inbound.get("channel_key") or "").strip()
        if not target_ref:
            return
        try:
            self.route_memory.record("send_message", TargetRef("channel", target_ref), "channel_followup", outcome)
        except Exception:
            pass

    def _hmac_sender(self, data: Mapping[str, Any]) -> str:
        raw = str(data.get("sender") or data.get("channel_key") or "unknown")
        key = str(self.device_hmac_key_getter() or "koan-inbound-followup").encode("utf-8")
        return hmac.new(key, raw.encode("utf-8"), hashlib.sha256).hexdigest()

    def _ensure_subchannel_watch_type(self) -> None:
        self._ensure_type("subchannel_watch", "Subchannel watches", "Inbound follow-up watches")

    def _ensure_identifier_sighting_type(self) -> None:
        self._ensure_type("identifier_sighting", "Identifier Sightings", "Safe identifier evidence")

    def _ensure_tasks_type(self) -> None:
        self._ensure_type("tasks", "Tasks", "Task queue")

    def _ensure_type(self, type_id: str, title: str, description: str) -> None:
        has_type = getattr(self.entity_manager, "has_type", None)
        create_type = getattr(self.entity_manager, "create_type", None)
        try:
            if callable(has_type) and has_type(type_id):
                return
            if callable(create_type):
                create_type(type_id, title, description=description)
        except Exception:
            return


def classify_inbound_followup(payload: Mapping[str, Any]) -> dict[str, Any]:
    snippet = str(payload.get("snippet") or "").strip().lower()
    if not snippet:
        return {"kind": "ignore", "confidence": 0.0, "reason": "empty snippet"}
    task_markers = ("todo", "task", "сделай", "надо", "нужно", "please", "пожалуйста")
    remember_markers = ("remember", "запомни", "важно", "note")
    ask_markers = ("?", "как", "что", "когда", "where", "what", "when", "how")
    if any(marker in snippet for marker in task_markers):
        return {"kind": "task_candidate", "confidence": 0.7, "reason": "task marker in redacted snippet"}
    if any(marker in snippet for marker in remember_markers):
        return {"kind": "remember", "confidence": 0.65, "reason": "memory marker in redacted snippet"}
    if any(marker in snippet for marker in ask_markers):
        return {"kind": "reply_candidate", "confidence": 0.62, "reason": "question in redacted snippet"}
    return {"kind": "reply_candidate", "confidence": 0.55, "reason": "new reply in verified-send window"}


def _channel_key_for_target(target_ref: str, channel: str, channel_id: str) -> str:
    text = str(target_ref or "").strip()
    if text:
        return text
    if channel and channel_id:
        return f"{channel}:{channel_id}"
    return channel


def _channel_parts(target_ref: str) -> tuple[str, str]:
    text = str(target_ref or "").strip()
    if ":" not in text:
        return text or "telegram", ""
    channel, rest = text.split(":", 1)
    return channel.strip() or "telegram", rest.strip()


def _parse_timestamp(value: Any) -> float:
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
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


def _iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time()))


def _redacted_snippet(text: Any, *, limit: int = MAX_CLASSIFIER_SNIPPET_CHARS) -> str:
    snippet = re.sub(r"\s+", " ", str(text or "")).strip()
    snippet = re.sub(r"[\w.+-]+@[\w.-]+", "[email]", snippet)
    snippet = re.sub(r"@([A-Za-z0-9_]{2})[A-Za-z0-9_]+", r"@\1***", snippet)
    snippet = re.sub(r"\+?\d[\d\s().-]{7,}\d", "[phone]", snippet)
    return snippet[: max(1, int(limit))]


def _sender_redacted(data: Mapping[str, Any]) -> str:
    metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
    explicit = str(metadata.get("value_redacted") or "").strip()
    if explicit:
        return explicit
    sender = str(data.get("sender") or "unknown").strip()
    return _redacted_snippet(sender, limit=80) or "unknown"


def _safe_metadata_summary(metadata: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {
        "kind", "subject", "folder", "value_redacted", "value_hmac", "identifier_type",
        "person_id", "person_state", "conversation_blacklisted", "target_ref", "thread_target_ref",
    }
    out: dict[str, Any] = {}
    for key, value in dict(metadata or {}).items():
        if key not in allowed:
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[key] = value
    return out


def _safe_identity(identity: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {
        "person_state", "display_label", "person_id", "conversation_blacklisted",
        "confidence", "redacted_identifier", "identifier_type", "pii_ref", "value_hmac",
        "source", "candidate_count",
    }
    out: dict[str, Any] = {}
    for key, value in dict(identity or {}).items():
        if key not in allowed or value in ("", None, [], {}):
            continue
        if key in {"display_label", "redacted_identifier"}:
            out[key] = _redacted_snippet(value, limit=100)
        else:
            out[key] = value
    return out


def _identity_is_ambiguous(identity: Mapping[str, Any], metadata: Mapping[str, Any]) -> bool:
    state = str(identity.get("person_state") or "").strip().lower()
    candidates = metadata.get("person_candidates") if isinstance(metadata.get("person_candidates"), list) else []
    return state == "ambiguous" or int(identity.get("candidate_count") or 0) > 1 or len(candidates) > 1


def _safe_candidates(candidates: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in candidates[:5]:
        if not isinstance(item, Mapping):
            continue
        safe = {
            "person_id": str(item.get("person_id") or ""),
            "display_name": _safe_text(item.get("display_name") or item.get("title"), limit=100),
            "confidence": float(item.get("identity_confidence") or item.get("confidence") or 0.0),
        }
        out.append({key: value for key, value in safe.items() if value not in ("", None)})
    return out


def _safe_classification(classification: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": _safe_text(classification.get("kind"), limit=80),
        "confidence": float(classification.get("confidence") or 0.0),
        "reason": _safe_text(classification.get("reason"), limit=160),
    }


def _safe_text(value: Any, *, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[: max(1, int(limit))]


def _suggested_reply(payload: Mapping[str, Any], classification: Mapping[str, Any]) -> str:
    kind = str(classification.get("kind") or "reply_candidate")
    if kind == "task_candidate":
        return "Принял, оформлю это как задачу и вернусь с результатом."
    if kind == "remember":
        return "Принял, запомню это."
    return "Принял, посмотрю и отвечу."


__all__ = [
    "ChannelInboundFollowupProcessor",
    "FOLLOWUP_WINDOW_SECONDS",
    "classify_inbound_followup",
]