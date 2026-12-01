"""Единое MVP-ядро для резолва intent и диспатча capabilities.
Модуль обрабатывает текстовые запросы через `MVPRuntime`, используя `CapabilityRegistry` и `RouteMemory`.
Главные точки входа: `execute_text` для полного цикла и `execute_capability` для прямых вызовов.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from capability_registry import CapabilityRegistry, CapabilitySpec
from context_packet_answer import (
    build_add_email_channel_packet,
    build_answer_with_evidence_packet,
    build_check_email_packet,
    build_person_status_packet,
    build_read_channel_packet,
    build_send_message_packet,
    build_user_location_packet,
    render_context_packet_answer,
)
from user_location_view import build_user_location, graph_location
from contracts.context_packet import ContextPacket, TargetRef
from email_connection_flow import connect_readonly_email_channel, safe_email_connection_result
from intent_orchestrator import resolve_mvp_intent
from product_scenarios import (
    build_scenario_a_context,
    build_scenario_b_context,
    choose_scenario_a_action,
    choose_scenario_b_action,
    default_scenario_a_answer,
    is_scenario_a_request,
    is_scenario_b_request,
)
from route_memory import RouteMemory


# I17: замок захвата отправки запроса пользователя. Им владеет рантайм, который
# создаёт запросы: GUI («Принять», правка, отказ) берёт тот же замок
# (``gui_server._MVP_SEND_CLAIM_LOCK``), поэтому повтор просьбы ассистенту не
# переписывает запрос между чтением и записью захвата. Держится только на
# чтение-проверку-запись, не на время отправки.
SEND_CLAIM_LOCK = threading.Lock()


class MVPRuntimeError(RuntimeError):
    pass


class CapabilityNotRegistered(MVPRuntimeError):
    pass


class TargetTypeMismatch(MVPRuntimeError):
    pass


class MVPRuntime:
    """Single MVP kernel entrypoint for the two accepted capabilities."""

    def __init__(
        self,
        *,
        registry: CapabilityRegistry | None = None,
        route_memory: RouteMemory | None = None,
        data_root: str | Path | None = None,
        entity_manager: Any = None,
        credential_store: Any = None,
        mailbox_provider: Any = None,
        connection_tools: Any = None,
        person_provider: Any = None,
        channel_provider: Any = None,
        channel_target_provider: Any = None,
        operation_ledger: Any = None,
        feed_projection: Any = None,
        weak_llm: Any = None,
        koan_root: str | Path | None = None,
    ) -> None:
        self.registry = registry or CapabilityRegistry()
        if route_memory is None:
            path = Path(data_root) / "_route_memory.json" if data_root is not None else None
            route_memory = RouteMemory(path)
        self.route_memory = route_memory
        self.entity_manager = entity_manager
        # The koan folder whose graphs and live eyes answer user_location; None keeps the old graph.
        self.koan_root = koan_root
        self.credential_store = credential_store
        self.mailbox_provider = mailbox_provider
        self.connection_tools = connection_tools
        self.person_provider = person_provider
        self.channel_provider = channel_provider
        self.channel_target_provider = channel_target_provider
        self.operation_ledger = operation_ledger
        self.feed_projection = feed_projection
        self.weak_llm = weak_llm

    def execute_text(self, text: str) -> ContextPacket:
        intent = resolve_mvp_intent(text, registry=self.registry)
        scenario_packet = self._execute_product_scenario_text(text, intent)
        if scenario_packet is not None:
            return scenario_packet
        return self.execute_capability(
            intent.capability_id,
            intent.target,
            intent_summary=intent.intent_summary,
        )

    def execute_capability(
        self,
        capability_id: str,
        target: TargetRef | Mapping[str, Any] | str,
        *,
        intent_summary: str = "",
    ) -> ContextPacket:
        try:
            spec = self.registry.require_spec(capability_id)
        except KeyError as exc:
            raise CapabilityNotRegistered(str(exc)) from exc
        target_ref = TargetRef.from_value(target)
        self._validate_target(spec, target_ref)
        route = self.route_memory.get_order(
            spec.capability_id,
            target_ref,
            spec.fallback_routes,
            limit=1,
        )[0]
        if spec.capability_id == "person_status":
            packet = self._person_status(target_ref, intent_summary=intent_summary)
        elif spec.capability_id == "check_email":
            packet = self._check_email(target_ref, intent_summary=intent_summary)
        elif spec.capability_id == "add_email_channel":
            packet = self._add_email_channel(target_ref, intent_summary=intent_summary)
        elif spec.capability_id == "read_channel":
            packet = self._read_channel(target_ref, intent_summary=intent_summary)
        elif spec.capability_id == "send_message":
            packet = self._send_message_request(target_ref, intent_summary=intent_summary)
        elif spec.capability_id == "user_location":
            packet = self._user_location(target_ref, intent_summary=intent_summary)
        else:  # pragma: no cover - guarded by registry specs.
            raise CapabilityNotRegistered(spec.capability_id)
        self.route_memory.record(spec.capability_id, target_ref, route, "ok")
        if packet.schema_version != spec.packet_schema:
            raise MVPRuntimeError("capability returned wrong packet schema")
        self._append_operation(spec, target_ref, route, "ok", packet)
        return packet

    def answer_with_weak_llm(self, packet: ContextPacket, weak_llm: Any = None) -> str:
        """Send only the typed packet to a weak model; never raw graph/entity blobs."""
        payload = {"packet": packet.to_dict()}
        if weak_llm is None:
            return render_context_packet_answer(packet)
        generate = getattr(weak_llm, "generate", None)
        if callable(generate):
            return str(generate(**payload))
        if callable(weak_llm):
            return str(weak_llm(**payload))
        return render_context_packet_answer(packet)

    def _execute_product_scenario_text(self, text: str, intent) -> ContextPacket | None:
        message_text = _message_text_from_intent(intent.intent_summary)
        if is_scenario_a_request(
            text,
            target_ref=str(intent.target.ref),
            message_text=message_text,
        ):
            resolved_target = self._resolve_product_scenario_target(intent.target)
            target_identity = resolved_target.get("target_identity") if isinstance(resolved_target, Mapping) else {}
            if not isinstance(target_identity, Mapping):
                target_identity = {}
            person_lookup = str(target_identity.get("display_label") or "").strip() or str(intent.target.ref).split(":", 1)[1]
            context = build_scenario_a_context(
                entity_manager=self.entity_manager,
                person_query=person_lookup,
                user_request=str(text or "").strip(),
                message_text=message_text,
                person_id_hint=str(target_identity.get("person_id") or "").strip(),
                target_label_hint=str(target_identity.get("display_label") or "").strip(),
            )
            if context is None:
                return None
            decision = choose_scenario_a_action(context, self.weak_llm)
            tool_called = str(decision.get("tool") or "").strip()
            llm_trace = {
                "contour": str(decision.get("contour") or "conscious"),
                "model_profile": str(decision.get("model_profile") or ""),
                "tool_called": tool_called,
                "conscious_turn": context.promptpack,
                "evidence_refs": list(decision.get("evidence_refs") or context.telegram_evidence_refs),
            }
            if tool_called == "answer_with_evidence":
                answer = str(decision.get("answer") or "").strip() or default_scenario_a_answer(context)
                evidence_summary = [
                    {"summary": item, "title": "Telegram evidence", "source_family": "telegram"}
                    for item in context.telegram_evidence_summary
                ]
                return build_answer_with_evidence_packet(
                    target=TargetRef("person", context.person_id or context.person_query),
                    target_label=context.target_label,
                    answer=answer,
                    evidence_refs=decision.get("evidence_refs") or context.telegram_evidence_refs,
                    evidence_summary=evidence_summary,
                    llm_trace=llm_trace,
                    intent_summary=str(text or "").strip(),
                )
            if tool_called == "create_telegram_draft":
                packet = self.execute_capability(
                    intent.capability_id,
                    intent.target,
                    intent_summary=intent.intent_summary,
                )
                try:
                    payload = packet.data.get("send_message") if isinstance(packet.data, Mapping) else None
                except Exception:
                    payload = None
                if isinstance(payload, Mapping):
                    payload["llm_trace"] = llm_trace
                    payload["tool_called"] = tool_called
                    request_id = str(payload.get("approval_request_id") or "").strip()
                    if request_id:
                        self._annotate_user_request(request_id, {
                            "contour": "conscious",
                            "model_profile": str(decision.get("model_profile") or ""),
                            "tool_called": tool_called,
                            "llm_trace": llm_trace,
                        })
                return packet
        account = _email_account_from_text(str(intent.target.ref)) or _email_account_from_text(str(text or ""))
        if not is_scenario_b_request(
            text,
            target_ref=str(intent.target.ref),
            account=account,
        ):
            return None
        secrets_ref = _email_secrets_ref_from_intent(intent.intent_summary)
        if not secrets_ref:
            secrets_ref = self._persist_email_secret_ref(
                account=account,
                password=_email_password_from_intent(intent.intent_summary),
            )
        recovery_question = ""
        if not secrets_ref:
            recovery_question = f"Email: provide a read-only app password for {account}."
        context = build_scenario_b_context(
            account=account,
            user_request=str(text or "").strip(),
            secrets_ref=secrets_ref,
            recovery_request={"kind": "app_password", "question": recovery_question} if recovery_question else {},
            read_check={"ok": False, "reason": "app_password_required"} if recovery_question else {},
        )
        if context is None:
            return None
        decision = choose_scenario_b_action(context, self.weak_llm)
        tool_called = str(decision.get("tool") or "").strip()
        llm_trace = {
            "contour": str(decision.get("contour") or "conscious"),
            "model_profile": str(decision.get("model_profile") or ""),
            "tool_called": tool_called,
            "conscious_turn": context.promptpack,
            "secrets_ref": context.secrets_ref,
        }
        if tool_called in {"add_email_channel", "test_read_email_route"} and context.secrets_ref:
            packet = self.execute_capability(
                "add_email_channel",
                TargetRef("mailbox", context.account),
                intent_summary=_scenario_b_intent_summary(intent.intent_summary, context.secrets_ref),
            )
            self._annotate_add_email_packet(packet, llm_trace=llm_trace, tool_called=tool_called)
            return packet
        if tool_called == "ask_user_recovery":
            question = str(decision.get("question") or recovery_question or f"Email: provide a read-only app password for {context.account}.").strip()
            request_id = self._create_user_request(
                source_id=f"mvp.add_email_channel.recovery.{hashlib.sha1(context.account.encode('utf-8')).hexdigest()[:12]}",
                title="Email credential required",
                question=question,
                context="Stage A add_email_channel needs a read-only app password or equivalent credential reference before connecting the mailbox.",
                data_extra={
                    "kind": "channel_auth_recovery",
                    "schema_version": "channel_auth_recovery.v1",
                    "target_ref": f"email:{context.account}",
                    "recovery_kind": "app_password",
                },
            )
            packet = build_add_email_channel_packet(
                target=TargetRef("mailbox", context.account),
                account=context.account,
                channel_key=f"email:{context.account}",
                status="app_password_required",
                credential_saved=False,
                secrets_ref=context.secrets_ref,
                recovery_request={
                    "request_id": request_id or "",
                    "kind": "app_password",
                    "question": question,
                },
                uncertainty=[question],
                intent_summary=_redact_email_secret_intent(intent.intent_summary),
            )
            self._annotate_add_email_packet(packet, llm_trace=llm_trace, tool_called=tool_called)
            return packet
        return None

    def _annotate_add_email_packet(self, packet: ContextPacket, *, llm_trace: Mapping[str, Any], tool_called: str) -> None:
        try:
            payload = packet.data.get("add_email_channel") if isinstance(packet.data, Mapping) else None
        except Exception:
            payload = None
        if not isinstance(payload, Mapping):
            return
        payload["llm_trace"] = dict(llm_trace or {})
        payload["tool_called"] = str(tool_called or "")
        payload["model_profile"] = str((llm_trace or {}).get("model_profile") or "")

    def _persist_email_secret_ref(self, *, account: str, password: str) -> str:
        safe_account = str(account or "").strip().lower()
        secret = str(password or "").strip()
        if not safe_account or not secret or self.credential_store is None:
            return ""
        saver = getattr(self.credential_store, "save", None)
        if not callable(saver):
            return ""
        try:
            result = saver(
                safe_account,
                username=safe_account,
                password=secret,
                notes="Read-only IMAP app password for MVP add_email_channel scenario.",
                extra={"kind": "email_imap", "read_only": True},
            )
        except Exception:
            return ""
        if isinstance(result, Mapping) and not result.get("success", True):
            return ""
        return f"credential:{safe_account}"

    def _resolve_product_scenario_target(self, target: TargetRef) -> Mapping[str, Any]:
        provider = self.channel_target_provider
        if provider is None:
            return {}
        resolver = getattr(provider, "resolve_send_target", None)
        if not callable(resolver):
            return {}
        try:
            resolved = resolver(target)
        except Exception:
            return {}
        return resolved if isinstance(resolved, Mapping) else {}

    def _annotate_user_request(self, request_id: str, patch: Mapping[str, Any]) -> None:
        em = self.entity_manager
        if em is None or not request_id:
            return
        # Под замком захвата: запись целиком из прочитанного снимка иначе
        # затёрла бы захват ``sending``, записанный между чтением и записью.
        with SEND_CLAIM_LOCK:
            data = self._read_user_request_data(request_id)
            if data is None:
                return
            try:
                em.update_entry("user_requests", int(request_id), data={**data, **dict(patch or {})})
            except Exception:
                return

    def _read_user_request_data(self, request_id: Any) -> dict[str, Any] | None:
        em = self.entity_manager
        try:
            result = em.get_entry("user_requests", int(request_id))
        except Exception:
            return None
        entry = result.get("entry") if isinstance(result, Mapping) else None
        data = entry.get("data") if isinstance(entry, Mapping) else None
        return dict(data) if isinstance(data, Mapping) else None

    @staticmethod
    def _validate_target(spec: CapabilitySpec, target: TargetRef) -> None:
        if target.type not in spec.accepted_target_types:
            allowed = ", ".join(spec.accepted_target_types)
            raise TargetTypeMismatch(f"{spec.capability_id} expects target type {allowed}, got {target.type}")

    def _person_status(self, target: TargetRef, *, intent_summary: str) -> ContextPacket:
        payload: Mapping[str, Any] = {}
        if self.person_provider is not None and hasattr(self.person_provider, "status"):
            value = self.person_provider.status(target.ref)
            if isinstance(value, Mapping):
                payload = value
        candidates = payload.get("candidates")
        if isinstance(candidates, list) and len(candidates) > 1:
            question = f"Which person did you mean by {target.ref}?"
            self._create_user_request(
                source_id=f"mvp.person_status.ambiguity.{target.ref}",
                title="Person clarification required",
                question=question,
                context="MVP person_status found multiple candidate persons and must not guess.",
            )
            return build_person_status_packet(
                target=target,
                target_label=str(payload.get("target_label") or target.ref),
                summary="person reference is ambiguous; waiting for clarification",
                items=[],
                uncertainty=[question],
                intent_summary=intent_summary,
            )
        return build_person_status_packet(
            target=target,
            target_label=str(payload.get("target_label") or target.ref),
            summary=str(payload.get("summary") or "status is available through the MVP kernel"),
            items=payload.get("items") if isinstance(payload.get("items"), list) else [],
            uncertainty=payload.get("uncertainty") if isinstance(payload.get("uncertainty"), list) else [],
            conversation_blacklisted=bool(payload.get("conversation_blacklisted")),
            intent_summary=intent_summary,
        )

    def _user_location(self, target: TargetRef, *, intent_summary: str) -> ContextPacket:
        location = build_user_location(self.entity_manager, graph_location=graph_location(self.koan_root))
        uncertainty: dict[str, Any] = {"level": "low", "reason": ""}
        open_questions: tuple[str, ...] = ()
        where = location.get("where") or {}
        if location.get("source") == "graph":
            # The eyes answered: an old or unrecognised answer is said as such, nothing is collected.
            if where.get("stale") or where.get("outcome") != "known":
                uncertainty = {"level": "medium",
                               "reason": "where_stale" if where.get("stale") else "where_not_known"}
        elif not location.get("devices"):
            uncertainty = {
                "level": "high",
                "reason": "resource_graph_empty",
            }
            open_questions = ("resource_graph_empty",)
        packet = build_user_location_packet(
            target=target,
            location=location,
            intent_summary=intent_summary,
        )
        if uncertainty.get("reason"):
            packet = ContextPacket(
                schema_version=packet.schema_version,
                capability_id=packet.capability_id,
                target=packet.target,
                intent_summary=packet.intent_summary,
                data=dict(packet.data),
                uncertainty=uncertainty,
                open_questions=open_questions,
            )
        return packet

    def _check_email(self, target: TargetRef, *, intent_summary: str) -> ContextPacket:
        uncertainty: list[str] = []
        if self.credential_store is not None and not self._has_mailbox_credentials(target):
            question = f"Mail credentials are missing for {target.ref}."
            self._create_user_request(
                source_id=f"mvp.check_email.credentials.{target.ref}",
                title="Mailbox credentials required",
                question=question,
                context="MVP check_email cannot read mailbox without credentials.",
            )
            uncertainty.append(question)

        payload: Mapping[str, Any] = {}
        if self.mailbox_provider is not None and hasattr(self.mailbox_provider, "check_email"):
            value = self.mailbox_provider.check_email(target.ref)
            if isinstance(value, Mapping):
                payload = value
        return build_check_email_packet(
            target=target,
            target_label=str(payload.get("target_label") or target.ref),
            unread_count=int(payload.get("unread_count") or 0),
            important_count=int(payload.get("important_count") or 0),
            items=payload.get("items") if isinstance(payload.get("items"), list) else [],
            freshness=payload.get("freshness") if isinstance(payload.get("freshness"), Mapping) else {},
            uncertainty=uncertainty,
            intent_summary=intent_summary,
        )

    def _has_mailbox_credentials(self, target: TargetRef) -> bool:
        services = [target.ref, "mailbox", "email"]
        for service in services:
            getter = getattr(self.credential_store, "get", None)
            if getter is None:
                return False
            try:
                result = getter(service)
            except Exception:
                continue
            if isinstance(result, Mapping) and result.get("success"):
                return True
        return False

    def _add_email_channel(self, target: TargetRef, *, intent_summary: str) -> ContextPacket:
        account = _email_account_from_text(target.ref) or _email_account_from_text(intent_summary)
        sanitized_intent = _redact_email_secret_intent(intent_summary)
        if not account:
            question = "Which email account should I connect?"
            request_id = self._create_user_request(
                source_id=f"mvp.add_email_channel.account.{hashlib.sha1(target.key.encode('utf-8')).hexdigest()[:12]}",
                title="Email account required",
                question=question,
                context="MVP add_email_channel needs an email address before it can register a read-only IMAP channel.",
            )
            return build_add_email_channel_packet(
                target=target,
                account="",
                channel_key="",
                status="missing_account",
                recovery_request={"request_id": request_id} if request_id else {},
                uncertainty=[question],
                intent_summary=sanitized_intent,
            )

        if self.connection_tools is None:
            reason = "connection tools are unavailable"
            return build_add_email_channel_packet(
                target=TargetRef("mailbox", account),
                account=account,
                channel_key=f"email:{account}",
                status="unavailable",
                uncertainty=[reason],
                intent_summary=sanitized_intent,
            )

        result = connect_readonly_email_channel(
            tools=self.connection_tools,
            entity_manager=self.entity_manager,
            account=account,
            channel_key=f"email:{account}",
            app_password=_email_password_from_intent(intent_summary),
            secrets_ref=_email_secrets_ref_from_intent(intent_summary),
        )
        safe = safe_email_connection_result(result)
        status = str(safe.get("next_step") or "registered").strip() or "registered"
        if not safe.get("success"):
            status = "failed"
        uncertainty: list[str] = []
        if safe.get("error"):
            uncertainty.append(str(safe.get("error")))
        if status == "app_password_required":
            uncertainty.append("read-only app password required or rejected")
        return build_add_email_channel_packet(
            target=TargetRef("mailbox", account),
            account=account,
            channel_key=str(safe.get("channel_key") or f"email:{account}"),
            status=status,
            credential_saved=bool(safe.get("credential_saved")),
            secrets_ref=str(safe.get("secrets_ref") or ""),
            auth=safe.get("auth") if isinstance(safe.get("auth"), Mapping) else {},
            health=safe.get("health") if isinstance(safe.get("health"), Mapping) else {},
            mailboxes=safe.get("mailboxes") if isinstance(safe.get("mailboxes"), list) else [],
            read_check=safe.get("read_check") if isinstance(safe.get("read_check"), Mapping) else {},
            recovery_request=safe.get("recovery_request") if isinstance(safe.get("recovery_request"), Mapping) else {},
            uncertainty=uncertainty,
            intent_summary=sanitized_intent,
        )

    def _read_channel(self, target: TargetRef, *, intent_summary: str) -> ContextPacket:
        channel, channel_id = _channel_parts(target.ref)
        uncertainty: list[str] = []
        messages: list[Mapping[str, Any]] = []
        reader = getattr(self.channel_provider, "read", None)
        if callable(reader):
            try:
                result = reader(channel=channel, channel_id=channel_id, limit=20)
            except Exception as exc:
                result = {"success": False, "error": str(exc)}
            if isinstance(result, Mapping) and result.get("success"):
                raw_messages = result.get("messages") or []
                messages = [item for item in raw_messages if isinstance(item, Mapping)]
            else:
                error = str(result.get("error") if isinstance(result, Mapping) else "channel read failed")
                uncertainty.append(error)
        else:
            uncertainty.append("channel read provider is unavailable")
        return build_read_channel_packet(
            target=target,
            channel=channel,
            channel_id=channel_id,
            messages=messages,
            uncertainty=uncertainty,
            intent_summary=intent_summary,
        )

    def _send_message_request(self, target: TargetRef, *, intent_summary: str) -> ContextPacket:
        channel, channel_id = _channel_parts(target.ref)
        text = _message_text_from_intent(intent_summary)
        uncertainty: list[str] = []
        status = "pending_approval"
        target_policy = self._resolve_send_target_policy(target)
        resolved_target_ref = _resolved_send_target_ref(target_policy)
        if resolved_target_ref and resolved_target_ref != target.ref:
            target = TargetRef("channel", resolved_target_ref)
            channel, channel_id = _channel_parts(target.ref)
        target_identity = _safe_target_identity(target_policy.get("target_identity") or target_policy)
        target_label = str(target_policy.get("target_label") or channel_id or channel)
        approval_display = _safe_approval_display(target_label, target_identity, target)
        person_policy = self._resolve_person_policy(target_identity)
        person_context = self._resolve_person_context_fragment(target_identity)
        policy_evaluation = _evaluate_person_send_policy(person_policy, capability_id="send_message")
        if _target_policy_is_ambiguous(target_policy):
            source_hash = hashlib.sha1(f"{target.key}\n{text}\nambiguous".encode("utf-8")).hexdigest()[:12]
            question = f"Which person should receive the message for {target_label}?"
            request_id = self._create_user_request(
                source_id=f"mvp.send_message.disambiguation.{source_hash}",
                title="Message target clarification required",
                question=question,
                context="MVP send_message found multiple candidate persons and must not guess.",
                data_extra={
                    "kind": "person_target_disambiguation",
                    "schema_version": "person_target_disambiguation.v1",
                    "target": target.to_dict(),
                    "target_identity": target_identity,
                    "approval_display": approval_display,
                    "person_policy": person_policy,
                    "candidates": _safe_person_candidates(target_policy.get("candidates")),
                    "blocked_action": {
                        "type": "channel_send",
                        "capability_id": "send_message",
                        "channel": channel,
                        "channel_id": channel_id,
                        "text": text,
                    },
                },
            )
            uncertainty.append("target person is ambiguous; waiting for disambiguation")
            return build_send_message_packet(
                target=target,
                target_label=target_label,
                text=text,
                status="target_disambiguation_required",
                approval_request_id=request_id or "",
                uncertainty=uncertainty,
                intent_summary=intent_summary,
            )
        if _target_policy_is_readonly(target_policy):
            source_hash = hashlib.sha1(f"{target.key}\n{text}\nreadonly".encode("utf-8")).hexdigest()[:12]
            reason = _target_policy_readonly_reason(target_policy)
            request_id = self._create_user_request(
                source_id=f"mvp.send_message.readonly.{source_hash}",
                title="Message target is read-only",
                question=f"Choose a writable destination before messaging {target_label}.",
                context=reason,
                data_extra={
                    "kind": "channel_send_readonly_target",
                    "schema_version": "channel_send_readonly_target.v1",
                    "target": target.to_dict(),
                    "target_identity": target_identity,
                    "approval_display": approval_display,
                    "person_policy": person_policy,
                    "target_health": _safe_target_health(target_policy.get("target_health")),
                    "blocked_action": {
                        "type": "channel_send",
                        "capability_id": "send_message",
                        "channel": channel,
                        "channel_id": channel_id,
                        "text": text,
                    },
                },
            )
            uncertainty.append(reason)
            return build_send_message_packet(
                target=target,
                target_label=target_label,
                text=text,
                status="readonly_target",
                approval_request_id=request_id or "",
                uncertainty=uncertainty,
                intent_summary=intent_summary,
            )
        if not text:
            source_hash = hashlib.sha1(f"{target.key}\nmissing_text".encode("utf-8")).hexdigest()[:12]
            question = f"What message should Koan draft for {target_label}?"
            request_id = self._create_user_request(
                source_id=f"mvp.send_message.missing_text.{source_hash}",
                title="Message text required",
                question=question,
                context="MVP send_message received a target but no message text; only the missing text is required.",
                data_extra={
                    "kind": "channel_send_missing_text",
                    "schema_version": "channel_send_missing_text.v1",
                    "target": target.to_dict(),
                    "target_identity": target_identity,
                    "approval_display": approval_display,
                    "person_policy": person_policy,
                    "missing": "text",
                    "blocked_action": {
                        "type": "channel_send",
                        "capability_id": "send_message",
                        "channel": channel,
                        "channel_id": channel_id,
                    },
                },
            )
            uncertainty.append("message text is missing")
            return build_send_message_packet(
                target=target,
                target_label=target_label,
                text="",
                status="missing_text",
                approval_request_id=request_id or "",
                uncertainty=uncertainty,
                intent_summary=intent_summary,
            )
        if policy_evaluation.get("blocked"):
            source_hash = hashlib.sha1(f"{target.key}\n{text}\npolicy".encode("utf-8")).hexdigest()[:12]
            reason = str(policy_evaluation.get("reason") or "person policy blocks this side-effect")
            request_id = self._create_user_request(
                source_id=f"mvp.send_message.policy_block.{source_hash}",
                title="Message blocked by person policy",
                question=f"Should Koan change policy before messaging {target_label}?",
                context=reason,
                data_extra={
                    "kind": "person_policy_blocked_side_effect",
                    "schema_version": "person_policy_blocked_side_effect.v1",
                    "target": target.to_dict(),
                    "target_identity": target_identity,
                    "approval_display": approval_display,
                    "person_policy": person_policy,
                    "blocked_action": {
                        "type": "channel_send",
                        "capability_id": "send_message",
                        "channel": channel,
                        "channel_id": channel_id,
                        "text": text,
                    },
                },
            )
            uncertainty.append(reason)
            return build_send_message_packet(
                target=target,
                target_label=target_label,
                text=text,
                status="policy_blocked",
                approval_request_id=request_id or "",
                uncertainty=uncertainty,
                intent_summary=intent_summary,
            )
        source_hash = hashlib.sha1(f"{target.key}\n{text}".encode("utf-8")).hexdigest()[:12]
        idempotency_key = hashlib.sha256(f"{target.key}\n{text}\n0".encode("utf-8")).hexdigest()[:16]
        attachments = _safe_draft_attachments(target_policy.get("attachments"))
        sender_account = _safe_sender_account(target_policy.get("account_identity"))
        route_summary = _safe_send_route_summary(
            target=target,
            channel=channel,
            channel_id=channel_id,
            approval_display=approval_display,
        )
        risk = _send_draft_risk(target_identity=target_identity, person_policy=person_policy, uncertainty=uncertainty)
        revision = {
            "index": 0,
            "text": text,
            "attachments": attachments,
            "created_at": time.time(),
        }
        data_extra: dict[str, Any] = {
            "kind": "channel_send_draft",
            "schema_version": "channel_send_draft.v1",
            "approval_status": "pending",
            "idempotency_key": idempotency_key,
            "revisions": [revision],
            "target_identity": target_identity,
            "approval_display": approval_display,
            "sender_account": sender_account,
            "route": route_summary,
            "attachments": attachments,
            "risk": risk,
            "person_policy": person_policy,
            "approval_action": {
                "type": "channel_send",
                "capability_id": "send_message",
                "target": target.to_dict(),
                "channel": channel,
                "channel_id": channel_id,
                "text": text,
                "attachments": attachments,
                "revision_index": 0,
                "idempotency_key": idempotency_key,
            },
        }
        if person_context:
            data_extra["person_context"] = person_context
        request_id, settled = self._upsert_user_request(
            source_id=f"mvp.send_message.approval.{source_hash}",
            title="Message send approval required",
            question=f"Confirm sending message to {channel_id or channel}: {text or '[message text missing]'}",
            context="send_message is a side-effect capability and must go through user approval.",
            data_extra=data_extra,
        )
        if settled is None:
            self._project_channel_send_state(
                request_id,
                {
                    "source_type": "mvp_runtime",
                    "source_id": f"mvp.send_message.approval.{source_hash}",
                    "status": "pending",
                    **data_extra,
                },
                status="waiting_approval",
            )
        else:
            # Тот же черновик уже в руках человека или отправки: ответ говорит
            # его настоящий статус и текст, лента не перекрашивается в «ждёт».
            status, text = _settled_send_status_and_text(settled, status=status, text=text)
        return build_send_message_packet(
            target=target,
            target_label=target_label,
            text=text,
            status=status,
            approval_request_id=request_id or "",
            person_context=person_context,
            uncertainty=uncertainty,
            intent_summary=intent_summary,
        )

    def _create_user_request(
        self,
        *,
        source_id: str,
        title: str,
        question: str,
        context: str,
        data_extra: Mapping[str, Any] | None = None,
    ) -> str | None:
        request_id, _settled = self._upsert_user_request(
            source_id=source_id,
            title=title,
            question=question,
            context=context,
            data_extra=data_extra,
        )
        return request_id

    def _upsert_user_request(
        self,
        *,
        source_id: str,
        title: str,
        question: str,
        context: str,
        data_extra: Mapping[str, Any] | None = None,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Создать запрос или освежить ждущий с тем же ``source_id``: (id, решённый).

        Повтор той же просьбы (тот же ``source_id``) освежает только нетронутый
        ждущий запрос. Запрос, который отправляется, отправлен, закрыт решением
        или исправлен человеком (``_user_request_settled``), возвращается как
        есть — вторым элементом идёт его свежая запись; иначе ``None``.
        Проверка и запись — под ``SEND_CLAIM_LOCK``, тем же, что у захвата.
        """
        em = self.entity_manager
        if em is None:
            return None, None
        try:
            existing = em.list_entries("user_requests", fields=["*"]).get("items", []) or []
        except Exception:
            existing = []
        for item in existing:
            data = item.get("data") if isinstance(item, Mapping) else None
            if isinstance(data, Mapping) and data.get("source_id") == source_id and data.get("status") == "pending":
                entry_id = item.get("id")
                with SEND_CLAIM_LOCK:
                    fresh = (self._read_user_request_data(entry_id) if entry_id else None) or dict(data)
                    if _user_request_settled(fresh):
                        return str(entry_id or ""), fresh
                    if isinstance(data_extra, Mapping) and entry_id:
                        try:
                            em.update_entry("user_requests", int(entry_id or 0), data={**fresh, **dict(data_extra)})
                        except Exception:
                            pass
                return str(entry_id or ""), None
        try:
            data: dict[str, Any] = {
                "source_type": "mvp_runtime",
                "source_id": source_id,
                "question": question,
                "status": "pending",
                "context": context,
            }
            if isinstance(data_extra, Mapping):
                data.update(dict(data_extra))
            result = em.add_entry(
                "user_requests",
                title=title,
                description=f"[mvp_runtime#{source_id}] {question}",
                data=data,
            )
        except Exception:
            return None, None
        if isinstance(result, Mapping):
            entry = result.get("entry")
            if isinstance(entry, Mapping):
                return str(entry.get("id") or ""), None
            return str(result.get("id") or ""), None
        return (str(result) if result else None), None

    def _append_operation(
        self,
        spec: CapabilitySpec,
        target: TargetRef,
        route: str,
        outcome: str,
        packet: ContextPacket,
    ) -> None:
        writer = getattr(self.operation_ledger, "append_call", None)
        if not callable(writer):
            return
        try:
            writer(
                operation_id=f"mvp_runtime|{uuid.uuid4()}",
                source="mvp_runtime",
                event_type="capability_call",
                capability_id=spec.capability_id,
                target=target.to_dict(),
                route=route,
                outcome=outcome,
                packet_schema=packet.schema_version,
                side_effects=spec.side_effects,
                requires_approval=spec.requires_approval,
                recorded_at=time.time(),
            )
        except Exception:
            return

    def _project_channel_send_state(self, request_id: str | None, entry_data: Mapping[str, Any], *, status: str) -> None:
        if not request_id:
            return
        projector = getattr(self.feed_projection, "project_channel_send_state", None)
        if not callable(projector):
            return
        try:
            projector(request_id=request_id, entry_data=entry_data, status=status)
        except Exception:
            return

    def _resolve_send_target_policy(self, target: TargetRef) -> Mapping[str, Any]:
        provider = self.channel_target_provider
        resolver = getattr(provider, "resolve_send_target", None)
        if not callable(resolver):
            return {}
        try:
            result = resolver(target)
        except TypeError:
            try:
                result = resolver(target.ref)
            except Exception:
                return {}
        except Exception:
            return {}
        return result if isinstance(result, Mapping) else {}

    def _resolve_person_policy(self, target_identity: Mapping[str, Any]) -> dict[str, Any]:
        person_id = str((target_identity or {}).get("person_id") or "").strip()
        if not person_id or self.entity_manager is None:
            return {}
        try:
            result = self.entity_manager.list_entries("person_policy", fields=["*"], limit=0) or {}
        except TypeError:
            try:
                result = self.entity_manager.list_entries("person_policy", fields=["*"]) or {}
            except Exception:
                return {}
        except Exception:
            return {}
        for item in result.get("items", []) or []:
            data = item.get("data") if isinstance(item, Mapping) else None
            if isinstance(data, Mapping) and str(data.get("person_id") or "").strip() == person_id:
                return _safe_person_policy(data)
        return {}

    def _resolve_person_context_fragment(self, target_identity: Mapping[str, Any]) -> dict[str, Any]:
        person_id = str((target_identity or {}).get("person_id") or "").strip()
        if not person_id or bool((target_identity or {}).get("conversation_blacklisted")):
            return {}
        em = self.entity_manager
        if em is None:
            return {}
        db_search = getattr(getattr(em, "db", None), "search_person_search", None)
        get_entry = getattr(em, "get_entry", None)
        list_entries = getattr(em, "list_entries", None)
        if not callable(db_search) or not callable(get_entry) or not callable(list_entries):
            return {}
        try:
            from tools import person_read_model

            context = person_read_model.person_context_for(
                person_id,
                db_search=db_search,
                get_entry=get_entry,
                list_entries=list_entries,
                budget_tokens=500,
            )
        except Exception:
            return {}
        if context is None:
            return {}
        packet = context.to_dict()
        profile = packet.get("profile") if isinstance(packet.get("profile"), Mapping) else {}
        if bool(profile.get("conversation_blacklisted")):
            return {}
        relationship_facts = _safe_person_context_profile(profile)
        recent_context = _safe_recent_person_context(packet)
        open_asks = self._person_context_open_asks(person_id)
        uncertainty: list[str] = []
        if packet.get("truncated"):
            uncertainty.append("context truncated")
        if not recent_context.get("summary") and not recent_context.get("episodes") and not recent_context.get("supporting_world_facts"):
            uncertainty.append("no recent safe context")
        fragment = {
            "schema_version": "person_context_fragment.v1",
            "person_id": person_id,
            "relationship_facts": relationship_facts,
            "recent_safe_context": recent_context,
            "open_asks": open_asks,
            "uncertainty": uncertainty,
        }
        return {key: value for key, value in fragment.items() if key in {"open_asks", "uncertainty"} or value not in ({}, [], "")}

    def _person_context_open_asks(self, person_id: str) -> list[dict[str, Any]]:
        em = self.entity_manager
        if em is None or not person_id:
            return []
        try:
            result = em.list_entries("user_requests", fields=["*"], limit=0) or {}
        except TypeError:
            try:
                result = em.list_entries("user_requests", fields=["*"]) or {}
            except Exception:
                return []
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for item in result.get("items", []) or []:
            data = item.get("data") if isinstance(item, Mapping) else None
            if not isinstance(data, Mapping) or str(data.get("status") or "") != "pending":
                continue
            if str(data.get("kind") or "") == "channel_send_draft":
                continue
            if not _mapping_mentions_person(data, person_id):
                continue
            question = _safe_context_text(data.get("question"), limit=180)
            safe = {
                "kind": _safe_context_text(data.get("kind") or data.get("type"), limit=80),
                "question": question,
                "status": "pending",
            }
            safe = {key: value for key, value in safe.items() if value}
            if safe:
                out.append(safe)
            if len(out) >= 3:
                break
        return out


__all__ = [
    "CapabilityNotRegistered",
    "MVPRuntime",
    "MVPRuntimeError",
    "TargetTypeMismatch",
]


def _user_request_settled(data: Mapping[str, Any]) -> bool:
    """Запрос, который повтор той же просьбы не переписывает.

    Освежать можно только нетронутый ждущий запрос. Решённый — тот, что
    отправляется (захват ``sending``), отправлен или подтверждён, закрыт
    решением (отказ, «Игнорировать», «В задачу»), получил ответ человека или
    исправлен человеком (ревизия после исходной): перезапись сняла бы захват
    (второй «Принять» — второе сообщение) или откатила бы правку.
    """
    if str(data.get("status") or "pending").strip() != "pending":
        return True
    if str(data.get("approval_status") or "").strip() not in {"", "pending"}:
        return True
    if str(data.get("decision") or "").strip():
        return True
    revisions = [item for item in data.get("revisions") or [] if isinstance(item, Mapping)]
    if len(revisions) > 1:
        return True
    action = data.get("approval_action") if isinstance(data.get("approval_action"), Mapping) else {}
    for index in (data.get("active_revision_index"), action.get("revision_index")):
        try:
            if int(index or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _settled_send_status_and_text(settled: Mapping[str, Any], *, status: str, text: str) -> tuple[str, str]:
    approval_status = str(settled.get("approval_status") or "").strip()
    if approval_status and approval_status != "pending":
        status = approval_status
    action = settled.get("approval_action") if isinstance(settled.get("approval_action"), Mapping) else {}
    return status, str(action.get("text") or text)


def _channel_parts(ref: str) -> tuple[str, str]:
    text = str(ref or "").strip()
    if ":" not in text:
        return text or "telegram", ""
    channel, channel_id = text.split(":", 1)
    return channel.strip() or "telegram", channel_id.strip()


def _message_text_from_intent(intent_summary: str) -> str:
    text = str(intent_summary or "").strip()
    for marker in ("text=", "message="):
        if text.startswith(marker):
            return text[len(marker):].strip()
    for marker in (" text=", " message=", " сказать ", " напиши ", " send "):
        if marker in text:
            return text.split(marker, 1)[1].strip()
    return ""


_EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
_EMAIL_SECRET_RE = re.compile(
    r"(?:app[_\s-]?password|password|парол[ья]?)\s*[:=]?\s*([\"']?[^\s,;\"']+[\"']?)",
    re.IGNORECASE,
)
_EMAIL_SECRET_REF_RE = re.compile(r"(?:secrets?_ref|secret_ref|credential_ref)\s*[:=]\s*([^\s,;]+)", re.IGNORECASE)


def _email_account_from_text(text: str) -> str:
    match = _EMAIL_RE.search(str(text or ""))
    return match.group(0).lower() if match else ""


def _email_password_from_intent(intent_summary: str) -> str:
    match = _EMAIL_SECRET_RE.search(str(intent_summary or ""))
    if not match:
        return ""
    return match.group(1).strip().strip("'\"")


def _email_secrets_ref_from_intent(intent_summary: str) -> str:
    match = _EMAIL_SECRET_REF_RE.search(str(intent_summary or ""))
    return match.group(1).strip() if match else ""


def _redact_email_secret_intent(intent_summary: str) -> str:
    text = str(intent_summary or "")
    text = _EMAIL_SECRET_RE.sub(lambda m: m.group(0).replace(m.group(1), "[secret_redacted]"), text)
    return text


def _scenario_b_intent_summary(intent_summary: str, secrets_ref: str) -> str:
    sanitized = _redact_email_secret_intent(intent_summary)
    safe_ref = str(secrets_ref or "").strip()
    if not safe_ref:
        return sanitized
    if _email_secrets_ref_from_intent(sanitized):
        return sanitized
    return (sanitized + f" secrets_ref={safe_ref}").strip()


def _target_policy_is_ambiguous(policy: Mapping[str, Any]) -> bool:
    identity = policy.get("target_identity") if isinstance(policy.get("target_identity"), Mapping) else policy
    state = str((identity or {}).get("person_state") or policy.get("person_state") or "").strip().lower()
    return bool(policy.get("ambiguous")) or state == "ambiguous"


def _resolved_send_target_ref(policy: Mapping[str, Any]) -> str:
    for key in ("resolved_target_ref", "target_ref", "channel_target_ref"):
        value = str((policy or {}).get(key) or "").strip()
        if value:
            return value
    target = policy.get("resolved_target") if isinstance(policy, Mapping) else None
    if isinstance(target, Mapping):
        value = str(target.get("ref") or "").strip()
        target_type = str(target.get("type") or "channel").strip()
        if value and target_type == "channel":
            return value
    return ""


def _target_policy_is_readonly(policy: Mapping[str, Any]) -> bool:
    if not isinstance(policy, Mapping):
        return False
    health = policy.get("target_health") if isinstance(policy.get("target_health"), Mapping) else {}
    capabilities = policy.get("capabilities") if isinstance(policy.get("capabilities"), Mapping) else {}
    status = str((health or {}).get("status") or "").strip().lower()
    return (
        bool(policy.get("readonly") or policy.get("read_only") or policy.get("is_readonly"))
        or policy.get("can_send") is False
        or capabilities.get("can_send") is False
        or status == "readonly"
    )


def _target_policy_readonly_reason(policy: Mapping[str, Any]) -> str:
    health = policy.get("target_health") if isinstance(policy.get("target_health"), Mapping) else {}
    reason = str((health or {}).get("reason") or policy.get("readonly_reason") or "").strip()
    return reason or "target is read-only for send_message"


def _safe_target_health(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in ("status", "reason", "stale", "last_message_at", "refreshed_at"):
        item = value.get(key)
        if item not in (None, "", [], {}):
            out[key] = item
    return out


def _safe_target_identity(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    allowed = {
        "candidate_count",
        "confidence",
        "conversation_blacklisted",
        "display_label",
        "identifier_type",
        "is_single_person",
        "kind",
        "person_id",
        "person_state",
        "pii_ref",
        "redacted_identifier",
        "source",
        "value_hmac",
    }
    return {key: value.get(key) for key in allowed if key in value and value.get(key) not in (None, "")}


def _safe_approval_display(target_label: str, target_identity: Mapping[str, Any], target: TargetRef) -> dict[str, Any]:
    identity = target_identity if isinstance(target_identity, Mapping) else {}
    person_state = _safe_context_text(identity.get("person_state"), limit=40)
    identity_label = identity.get("display_label") if person_state in ("known_person", "ambiguous") else ""
    display_label = _safe_context_text(identity_label or target_label, limit=100) or "Target"
    redacted = _safe_context_text(identity.get("redacted_identifier") or identity.get("value_redacted"), limit=80)
    route_label = _safe_context_text(target.ref, limit=140)
    if redacted:
        route_label = f"{display_label} ({redacted})"
    elif display_label and not _context_text_has_raw_identifier(display_label):
        route_label = display_label
    out = {
        "target_label": display_label,
        "route_label": route_label,
        "person_state": person_state,
        "redacted_identifier": redacted,
    }
    return {key: value for key, value in out.items() if value}


def _safe_sender_account(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    allowed = {"channel_key", "display_label", "root_label", "preference"}
    out: dict[str, Any] = {}
    for key in allowed:
        text = _safe_context_text(value.get(key), limit=120)
        if text:
            out[key] = text
    return out


def _safe_send_route_summary(*, target: TargetRef, channel: str, channel_id: str, approval_display: Mapping[str, Any]) -> dict[str, Any]:
    label = _safe_context_text((approval_display or {}).get("route_label"), limit=140)
    target_ref = _safe_context_text(target.ref, limit=160)
    out = {
        "type": "channel_send",
        "channel": _safe_context_text(channel, limit=40),
        "target": {"type": target.type, **({"ref": target_ref} if target_ref else {})},
        "target_ref": target_ref,
        "channel_id_hint": _safe_context_text(channel_id, limit=160),
        "label": label,
    }
    return {key: value for key, value in out.items() if value not in ({}, "", None)}


def _safe_draft_attachments(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    allowed = {"name", "type", "mime_type", "size", "url", "path"}
    out: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        safe: dict[str, Any] = {}
        for key in allowed:
            raw = item.get(key)
            if raw in (None, ""):
                continue
            if key == "size":
                try:
                    safe[key] = int(raw)
                except (TypeError, ValueError):
                    continue
            else:
                text = _safe_context_text(raw, limit=180)
                if text:
                    safe[key] = text
        if safe:
            out.append(safe)
        if len(out) >= 8:
            break
    return out


def _send_draft_risk(*, target_identity: Mapping[str, Any], person_policy: Mapping[str, Any], uncertainty: list[str]) -> dict[str, Any]:
    reasons = ["approval_required"]
    level = "low"
    state = str((target_identity or {}).get("person_state") or "").strip().lower()
    if state in {"unknown", "candidate_person"}:
        level = "medium"
        reasons.append(f"person_state:{state}")
    if bool((target_identity or {}).get("conversation_blacklisted")):
        level = "high"
        reasons.append("conversation_blacklisted")
    if person_policy and not (person_policy or {}).get("allowed_side_effects"):
        reasons.append("person_policy_without_explicit_side_effects")
    for item in uncertainty or []:
        text = _safe_context_text(item, limit=120)
        if text:
            reasons.append(text)
    return {"level": level, "reasons": reasons[:8]}


def _safe_person_candidates(value: Any) -> list[dict[str, Any]]:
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
    out: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        safe = {key: item.get(key) for key in allowed if key in item and item.get(key) not in (None, "")}
        if safe:
            out.append(safe)
    return out


def _safe_person_context_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, limit in (
        ("display_name", 80),
        ("status", 40),
        ("importance_tier", 40),
        ("summary_short", 180),
    ):
        value = _safe_context_text(profile.get(key), limit=limit)
        if value:
            out[key] = value
    for key in ("identity_confidence", "importance_score"):
        try:
            out[key] = float(profile.get(key) or 0.0)
        except (TypeError, ValueError):
            pass
    topics = _safe_context_string_list(profile.get("topics"), limit=8, item_limit=48)
    if topics:
        out["topics"] = topics
    return out


def _safe_recent_person_context(packet: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    summary = _safe_context_text(packet.get("summary"), limit=900)
    if summary:
        out["summary"] = summary
    episodes = _safe_context_mapping_list(
        packet.get("episodes"),
        allowed={"title", "summary", "role_in_episode", "relevance_score", "ts_end"},
        text_limits={"title": 80, "summary": 220, "role_in_episode": 40, "ts_end": 40},
        limit=3,
    )
    if episodes:
        out["episodes"] = episodes
    facts = _safe_context_mapping_list(
        packet.get("supporting_world_facts"),
        allowed={"predicate", "value", "confidence"},
        text_limits={"predicate": 80, "value": 160},
        limit=3,
    )
    if facts:
        out["supporting_world_facts"] = facts
    return out


def _safe_context_mapping_list(
    value: Any,
    *,
    allowed: set[str],
    text_limits: Mapping[str, int],
    limit: int,
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        safe: dict[str, Any] = {}
        for key in allowed:
            raw = item.get(key)
            if raw in (None, ""):
                continue
            if isinstance(raw, (int, float)):
                safe[key] = raw
                continue
            text = _safe_context_text(raw, limit=int(text_limits.get(key, 120)))
            if text:
                safe[key] = text
        if safe:
            out.append(safe)
        if len(out) >= limit:
            break
    return out


def _safe_context_string_list(value: Any, *, limit: int, item_limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = _safe_context_text(item, limit=item_limit)
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _safe_context_text(value: Any, *, limit: int) -> str:
    text = str(value or "").strip()
    if not text or _context_text_has_raw_identifier(text):
        return ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _context_text_has_raw_identifier(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text):
        return True
    if re.search(r"(?<!\w)@[A-Za-z0-9_]{3,}", text):
        return True
    if re.fullmatch(r"\+?\d[\d\s().-]{5,}\d", text):
        digits = re.sub(r"\D", "", text)
        return len(digits) >= 7
    return False


def _mapping_mentions_person(value: Any, person_id: str) -> bool:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key) == "person_id" and str(child) == str(person_id):
                return True
            if key in {"target_identity", "person_policy", "person_context"} and _mapping_mentions_person(child, person_id):
                return True
            if key == "candidates" and _mapping_mentions_person(child, person_id):
                return True
        return False
    if isinstance(value, list):
        return any(_mapping_mentions_person(item, person_id) for item in value)
    return False


def _evaluate_person_send_policy(policy: Mapping[str, Any], *, capability_id: str) -> dict[str, Any]:
    if not isinstance(policy, Mapping) or not policy:
        return {"blocked": False}
    status = str(policy.get("status") or "active").strip().lower()
    if status in {"disabled", "blocked", "archived"}:
        return {"blocked": True, "reason": f"person_policy status is {status}"}
    allowed = policy.get("allowed_side_effects")
    if isinstance(allowed, Mapping):
        value = allowed.get(capability_id)
        token = str(value).strip().lower() if value is not None else ""
        if value is False or token in {"false", "0", "no", "disabled", "blocked", "deny", "denied"}:
            return {"blocked": True, "reason": f"person_policy blocks {capability_id}"}
    elif isinstance(allowed, list) and allowed:
        normalized = {str(item).strip() for item in allowed if str(item).strip()}
        if capability_id not in normalized:
            return {"blocked": True, "reason": f"person_policy does not allow {capability_id}"}
    return {"blocked": False}


def _safe_person_policy(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    out: dict[str, Any] = {}
    person_id = str(value.get("person_id") or "").strip()
    if person_id:
        out["person_id"] = person_id
    status = str(value.get("status") or "active").strip()
    if status:
        out["status"] = status
    preferred = _safe_policy_preferred_channels(value.get("preferred_channels"))
    if preferred:
        out["preferred_channels"] = preferred
    side_effects = _safe_policy_allowed_side_effects(value.get("allowed_side_effects"))
    if side_effects:
        out["allowed_side_effects"] = side_effects
    route = _safe_policy_last_successful_route(value.get("last_successful_route"))
    if route:
        out["last_successful_route"] = route
    notes = str(value.get("notes") or "").strip()
    if notes and not _looks_like_raw_identifier(notes):
        out["notes"] = notes[:240]
    return out


def _safe_policy_preferred_channels(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    allowed_keys = {"channel", "channel_key", "target_kind", "label", "rank", "reason", "last_success_at"}
    for item in value:
        if not isinstance(item, Mapping):
            continue
        safe = {key: item.get(key) for key in allowed_keys if item.get(key) not in (None, "")}
        target_ref = str(item.get("target_ref") or "").strip()
        if target_ref and not _looks_like_raw_identifier(target_ref):
            safe["target_ref"] = target_ref
        if safe:
            out.append(safe)
    return out


def _safe_policy_allowed_side_effects(value: Any) -> dict[str, Any] | list[str]:
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, raw in value.items():
            capability = str(key or "").strip()
            if not capability:
                continue
            if isinstance(raw, bool):
                out[capability] = raw
            else:
                token = str(raw or "").strip().lower()
                if token in {"approval_required", "draft_required", "allowed", "disabled", "blocked"}:
                    out[capability] = token
        return out
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return {}


def _safe_policy_last_successful_route(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    allowed = {"capability_id", "route", "status", "sent_at", "verified_at", "target_kind"}
    out = {key: value.get(key) for key in allowed if value.get(key) not in (None, "")}
    target_ref = str(value.get("target_ref") or "").strip()
    if target_ref and not _looks_like_raw_identifier(target_ref):
        out["target_ref"] = target_ref
    return out


def _looks_like_raw_identifier(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text):
        return True
    if re.search(r"(?<!\w)@[A-Za-z0-9_]{3,}", text):
        return True
    digits = re.sub(r"\D", "", text)
    return len(digits) >= 7