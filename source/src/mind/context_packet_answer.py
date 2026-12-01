from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from contracts.context_packet import ContextPacket, TargetRef


DEFAULT_BLACKLIST_MESSAGE = "По этому человеку есть ограничения приватности; деталей нет в доступном контексте."


def render_context_packet_answer(packet: Mapping[str, Any] | ContextPacket) -> str:
    """Render a strict answer from a capability context packet.

    This is the MVP packet-only answer path: it intentionally ignores raw graph
    internals and unknown packet fields. A weak LLM can later be placed behind
    the same contract, but smoke tests start with deterministic rendering.
    """
    packet = _packet_mapping(packet)
    if not isinstance(packet, Mapping):
        raise TypeError("packet must be a mapping")
    capability = _capability(packet)
    if capability == "person_status":
        return _render_person_status(packet)
    if capability == "check_email":
        return _render_check_email(packet)
    if capability == "add_email_channel":
        return _render_add_email_channel(packet)
    if capability == "read_channel":
        return _render_read_channel(packet)
    if capability == "answer_with_evidence":
        return _render_answer_with_evidence(packet)
    if capability == "send_message":
        return _render_send_message(packet)
    if capability == "user_location":
        return _render_user_location(packet)
    return "В доступном context packet нет поддерживаемого ответа."


def _capability(packet: Mapping[str, Any]) -> str:
    capability = _text(packet.get("capability") or packet.get("capability_id"))
    if capability:
        return capability
    schema = _text(packet.get("schema_version"))
    if ".person_status." in schema or schema.endswith(".person_status.v1"):
        return "person_status"
    if ".check_email." in schema or schema.endswith(".check_email.v1"):
        return "check_email"
    if ".add_email_channel." in schema or schema.endswith(".add_email_channel.v1"):
        return "add_email_channel"
    if ".read_channel." in schema or schema.endswith(".read_channel.v1"):
        return "read_channel"
    if ".answer_with_evidence." in schema or schema.endswith(".answer_with_evidence.v1"):
        return "answer_with_evidence"
    if ".send_message." in schema or schema.endswith(".send_message.v1"):
        return "send_message"
    if ".user_location." in schema or schema.endswith(".user_location.v1"):
        return "user_location"
    return ""


def _render_person_status(packet: Mapping[str, Any]) -> str:
    cap_data = _capability_data(packet, "person_status")
    target_label = _text(packet.get("target_label") or cap_data.get("target_label")) or "этому человеку"
    answer_policy = _mapping(packet.get("answer_policy") or cap_data.get("answer_policy"))
    person = _mapping(packet.get("person") or cap_data.get("person"))
    if bool(person.get("conversation_blacklisted")):
        return _text(answer_policy.get("if_blacklisted_only_say")) or DEFAULT_BLACKLIST_MESSAGE

    status = _mapping(packet.get("status") or cap_data.get("status"))
    summary = _text(status.get("summary"))
    item_texts = [_text(item.get("text")) for item in _mapping_items(packet.get("items") or cap_data.get("items"))]
    item_texts = [text for text in item_texts if text]
    uncertainty = _uncertainty(packet)

    parts: list[str] = []
    if summary:
        parts.append(f"По {target_label}: {summary}")
    if item_texts:
        prefix = "Факты: " if parts else f"По {target_label}: "
        parts.append(prefix + "; ".join(item_texts[:5]))
    if not parts:
        parts.append(f"В доступном context packet нет свежей информации о {target_label}.")
    if uncertainty:
        parts.append("Ограничения: " + "; ".join(uncertainty[:3]))
    return " ".join(parts)


def _render_check_email(packet: Mapping[str, Any]) -> str:
    cap_data = _capability_data(packet, "check_email")
    target_label = _text(packet.get("target_label") or cap_data.get("target_label")) or "почте"
    freshness = _mapping(packet.get("freshness") or cap_data.get("freshness"))
    mail_state = _mapping(packet.get("mail_state") or cap_data.get("mail_state"))
    answer_policy = _mapping(packet.get("answer_policy") or cap_data.get("answer_policy"))
    max_items = _positive_int(answer_policy.get("max_items_to_summarize"), default=5)

    unread_count = _non_negative_int(mail_state.get("unread_count"), default=0)
    important_count = _non_negative_int(mail_state.get("important_count"), default=0)
    items = _mapping_items(packet.get("items") or cap_data.get("items"))[:max_items]
    uncertainty = _uncertainty(packet)

    parts: list[str] = [_freshness_sentence(target_label, freshness)]
    if important_count:
        parts.append(f"Непрочитанных: {unread_count}, важных: {important_count}.")
    else:
        parts.append(f"Непрочитанных: {unread_count}.")

    if items:
        summaries = [_email_item_summary(item) for item in items]
        summaries = [summary for summary in summaries if summary]
        if summaries:
            parts.append("Письма: " + " ".join(summaries))
    elif unread_count:
        parts.append("Темы писем не переданы в packet, поэтому пересказывать их нельзя.")
    else:
        parts.append("Новых писем в доступном packet нет.")

    if uncertainty:
        parts.append("Ограничения: " + "; ".join(uncertainty[:3]))
    return " ".join(parts)


def _render_add_email_channel(packet: Mapping[str, Any]) -> str:
    cap_data = _capability_data(packet, "add_email_channel")
    status = _text(cap_data.get("status")) or "registered"
    channel_key = _text(cap_data.get("channel_key")) or "email channel"
    mailbox_count = _non_negative_int(cap_data.get("mailbox_count"), default=0)
    read_check = _mapping(cap_data.get("read_check"))
    if status == "read_ok" or bool(read_check.get("ok")):
        return f"Email channel {channel_key} is connected read-only; folders found: {mailbox_count}."
    if status == "missing_account":
        return "Нужен email-адрес для подключения read-only почты."
    if status == "app_password_required":
        return f"Email channel {channel_key} зарегистрирован, но нужен read-only app password."
    if status == "failed":
        return f"Email channel {channel_key} не удалось подключить."
    return f"Email channel {channel_key}: {status}."


def _render_read_channel(packet: Mapping[str, Any]) -> str:
    cap_data = _capability_data(packet, "read_channel")
    target_label = _text(cap_data.get("target_label")) or "каналу"
    count = _non_negative_int(cap_data.get("count"), default=0)
    messages = _mapping_items(cap_data.get("messages"))[:5]
    parts = [f"В {target_label}: {count} сообщений в доступной истории."]
    summaries = []
    for item in messages:
        sender = _text(item.get("sender")) or "?"
        text = _text(item.get("text"))
        if text:
            summaries.append(f"{sender}: {text}")
    if summaries:
        parts.append("Последние: " + " | ".join(summaries))
    uncertainty = _uncertainty(packet)
    if uncertainty:
        parts.append("Ограничения: " + "; ".join(uncertainty[:3]))
    return " ".join(parts)


def _render_answer_with_evidence(packet: Mapping[str, Any]) -> str:
    cap_data = _capability_data(packet, "answer_with_evidence")
    target_label = _text(cap_data.get("target_label")) or "этому человеку"
    answer = _text(cap_data.get("answer"))
    evidence_summary = _mapping_items(cap_data.get("evidence_summary"))
    evidence_refs = [
        _text(item) for item in cap_data.get("evidence_refs")
    ] if isinstance(cap_data.get("evidence_refs"), Sequence) and not isinstance(cap_data.get("evidence_refs"), (str, bytes, bytearray)) else []
    parts = [answer or f"По {target_label} нет готового ответа в evidence packet."]
    if evidence_summary:
        first = evidence_summary[0]
        summary = _text(first.get("summary") or first.get("title"))
        if summary:
            parts.append(f"Источник: {summary}.")
    if evidence_refs:
        parts.append("Refs: " + ", ".join(evidence_refs[:3]))
    uncertainty = _uncertainty(packet)
    if uncertainty:
        parts.append("Ограничения: " + "; ".join(uncertainty[:3]))
    return " ".join(parts)


def _render_send_message(packet: Mapping[str, Any]) -> str:
    cap_data = _capability_data(packet, "send_message")
    target_label = _text(cap_data.get("target_label")) or "канал"
    status = _text(cap_data.get("status")) or "pending_approval"
    if status == "pending_approval":
        return f"Отправка сообщения в {target_label} ожидает подтверждения пользователя."
    if status == "missing_text":
        return f"Для отправки в {target_label} нужен текст сообщения."
    return f"Статус отправки в {target_label}: {status}."


def _freshness_sentence(target_label: str, freshness: Mapping[str, Any]) -> str:
    observed_at = _text(freshness.get("observed_at"))
    stale = bool(freshness.get("stale"))
    age_seconds = freshness.get("age_seconds")
    age_text = ""
    if isinstance(age_seconds, (int, float)) and age_seconds >= 0:
        age_text = f", возраст {int(age_seconds)} сек."
    if observed_at:
        marker = "устарели" if stale else "свежие"
        return f"Данные по {target_label} {marker}: снимок от {observed_at}{age_text}."
    return f"Данные по {target_label} без отметки свежести."


def _email_item_summary(item: Mapping[str, Any]) -> str:
    sender = _mapping(item.get("from"))
    sender_name = _text(sender.get("display")) or _text(sender.get("identifier_redacted")) or "неизвестный отправитель"
    subject = _text(item.get("subject")) or "без темы"
    snippet = _text(item.get("snippet"))
    received_at = _text(item.get("received_at"))
    action_hint = _text(item.get("action_hint")) if bool(item.get("requires_action")) else ""
    pieces = [f"{sender_name}: {subject}"]
    if snippet:
        pieces.append(snippet)
    if received_at:
        pieces.append(f"получено {received_at}")
    if action_hint:
        pieces.append(f"нужно: {action_hint}")
    return "(" + "; ".join(pieces) + ")."


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _packet_mapping(packet: Mapping[str, Any] | ContextPacket) -> Mapping[str, Any] | Any:
    if isinstance(packet, ContextPacket):
        return packet.to_dict()
    return packet


def _capability_data(packet: Mapping[str, Any], capability_id: str) -> Mapping[str, Any]:
    data = _mapping(packet.get("data"))
    nested = _mapping(data.get(capability_id))
    return nested or data


def _mapping_items(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def _uncertainty(packet: Mapping[str, Any]) -> list[str]:
    values = packet.get("uncertainty")
    if isinstance(values, Mapping):
        reason = _text(values.get("reason"))
        values = [reason] if reason else []
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        return []
    return [_text(item) for item in values if _text(item)]


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _positive_int(value: Any, *, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _non_negative_int(value: Any, *, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, number)


def build_person_status_packet(
    *,
    target: TargetRef,
    target_label: str = "",
    summary: str = "",
    items: Sequence[Mapping[str, Any]] | None = None,
    uncertainty: Sequence[str] | None = None,
    conversation_blacklisted: bool = False,
    intent_summary: str = "",
) -> ContextPacket:
    return ContextPacket(
        schema_version="context_packet.person_status.v1",
        capability_id="person_status",
        target=target,
        intent_summary=intent_summary,
        data={
            "person_status": {
                "target_label": target_label or target.ref,
                "person": {"conversation_blacklisted": bool(conversation_blacklisted)},
                "status": {"summary": summary},
                "items": [dict(item) for item in (items or [])],
            }
        },
        uncertainty={"level": "low", "reason": "; ".join(uncertainty or [])},
        open_questions=tuple(uncertainty or ()),
    )


def build_check_email_packet(
    *,
    target: TargetRef,
    target_label: str = "",
    unread_count: int = 0,
    important_count: int = 0,
    items: Sequence[Mapping[str, Any]] | None = None,
    freshness: Mapping[str, Any] | None = None,
    uncertainty: Sequence[str] | None = None,
    intent_summary: str = "",
) -> ContextPacket:
    return ContextPacket(
        schema_version="context_packet.check_email.v1",
        capability_id="check_email",
        target=target,
        intent_summary=intent_summary,
        data={
            "check_email": {
                "target_label": target_label or target.ref,
                "freshness": dict(freshness or {}),
                "mail_state": {
                    "unread_count": max(0, int(unread_count)),
                    "important_count": max(0, int(important_count)),
                },
                "items": [dict(item) for item in (items or [])],
                "answer_policy": {"max_items_to_summarize": 5, "include_freshness": True},
            }
        },
        uncertainty={"level": "low", "reason": "; ".join(uncertainty or [])},
        open_questions=tuple(uncertainty or ()),
    )


def build_add_email_channel_packet(
    *,
    target: TargetRef,
    account: str = "",
    channel_key: str = "",
    status: str = "registered",
    credential_saved: bool = False,
    secrets_ref: str = "",
    auth: Mapping[str, Any] | None = None,
    health: Mapping[str, Any] | None = None,
    mailboxes: Sequence[Mapping[str, Any]] | None = None,
    read_check: Mapping[str, Any] | None = None,
    recovery_request: Mapping[str, Any] | None = None,
    uncertainty: Sequence[str] | None = None,
    intent_summary: str = "",
) -> ContextPacket:
    mailbox_items = [dict(item) for item in (mailboxes or [])]
    payload = {
        "account": account,
        "channel_key": channel_key,
        "status": status,
        "credential_saved": bool(credential_saved),
        "secrets_ref": secrets_ref,
        "auth": dict(auth or {}),
        "health": dict(health or {}),
        "mailboxes": mailbox_items,
        "mailbox_count": len(mailbox_items),
        "read_check": dict(read_check or {}),
        "recovery_request": dict(recovery_request or {}),
        "answer_policy": {"do_not_reveal_credentials": True, "email_mode": "read_only"},
    }
    return ContextPacket(
        schema_version="context_packet.add_email_channel.v1",
        capability_id="add_email_channel",
        target=target,
        intent_summary=intent_summary,
        data={"add_email_channel": payload},
        uncertainty={"level": "low", "reason": "; ".join(uncertainty or [])},
        open_questions=tuple(uncertainty or ()),
    )


def build_read_channel_packet(
    *,
    target: TargetRef,
    channel: str = "",
    channel_id: str = "",
    messages: Sequence[Mapping[str, Any]] | None = None,
    uncertainty: Sequence[str] | None = None,
    intent_summary: str = "",
) -> ContextPacket:
    message_items = [dict(item) for item in (messages or [])]
    label = channel_id or channel or target.ref
    return ContextPacket(
        schema_version="context_packet.read_channel.v1",
        capability_id="read_channel",
        target=target,
        intent_summary=intent_summary,
        data={
            "read_channel": {
                "target_label": label,
                "channel": channel,
                "channel_id": channel_id,
                "count": len(message_items),
                "messages": message_items,
            }
        },
        uncertainty={"level": "low", "reason": "; ".join(uncertainty or [])},
        open_questions=tuple(uncertainty or ()),
    )


def build_send_message_packet(
    *,
    target: TargetRef,
    target_label: str = "",
    text: str = "",
    status: str = "pending_approval",
    approval_request_id: str = "",
    person_context: Mapping[str, Any] | None = None,
    uncertainty: Sequence[str] | None = None,
    intent_summary: str = "",
) -> ContextPacket:
    payload = {
        "target_label": target_label or target.ref,
        "text": text,
        "status": status,
        "approval_request_id": approval_request_id,
    }
    if isinstance(person_context, Mapping) and person_context:
        payload["person_context"] = dict(person_context)
    return ContextPacket(
        schema_version="context_packet.send_message.v1",
        capability_id="send_message",
        target=target,
        intent_summary=intent_summary,
        data={"send_message": payload},
        uncertainty={"level": "low", "reason": "; ".join(uncertainty or [])},
        open_questions=tuple(uncertainty or ()),
    )


def build_answer_with_evidence_packet(
    *,
    target: TargetRef,
    target_label: str = "",
    answer: str = "",
    evidence_refs: Sequence[str] | None = None,
    evidence_summary: Sequence[Mapping[str, Any]] | None = None,
    llm_trace: Mapping[str, Any] | None = None,
    uncertainty: Sequence[str] | None = None,
    intent_summary: str = "",
) -> ContextPacket:
    payload = {
        "target_label": target_label or target.ref,
        "answer": answer,
        "evidence_refs": [str(item) for item in (evidence_refs or []) if str(item or "").strip()],
        "evidence_summary": [dict(item) for item in (evidence_summary or []) if isinstance(item, Mapping)],
    }
    if isinstance(llm_trace, Mapping) and llm_trace:
        payload["llm_trace"] = dict(llm_trace)
        payload["tool_called"] = str(llm_trace.get("tool_called") or "answer_with_evidence")
        payload["contour"] = str(llm_trace.get("contour") or "conscious")
        payload["model_profile"] = str(llm_trace.get("model_profile") or "")
        if isinstance(llm_trace.get("conscious_turn"), Mapping):
            payload["conscious_turn"] = dict(llm_trace.get("conscious_turn") or {})
    return ContextPacket(
        schema_version="context_packet.answer_with_evidence.v1",
        capability_id="answer_with_evidence",
        target=target,
        intent_summary=intent_summary,
        data={"answer_with_evidence": payload},
        uncertainty={"level": "low", "reason": "; ".join(uncertainty or [])},
        open_questions=tuple(uncertainty or []),
    )


def build_user_location_packet(
    *,
    target: TargetRef,
    location: Mapping[str, Any],
    intent_summary: str = "",
) -> ContextPacket:
    payload = dict(location or {})
    return ContextPacket(
        schema_version="context_packet.user_location.v1",
        capability_id="user_location",
        target=target,
        intent_summary=intent_summary,
        data={"user_location": payload},
        uncertainty={"level": "low", "reason": ""},
        open_questions=(),
    )


def _render_user_location(packet: Mapping[str, Any]) -> str:
    cap_data = _capability_data(packet, "user_location")
    summary = _text(cap_data.get("summary"))
    if summary:
        return summary
    devices = cap_data.get("devices") or []
    if not isinstance(devices, Sequence) or not devices:
        return "В resource graph нет активных устройств."
    primary = devices[0] if isinstance(devices[0], Mapping) else {}
    active = primary.get("active_surface") if isinstance(primary, Mapping) else {}
    active = active if isinstance(active, Mapping) else {}
    device_label = _text(primary.get("device_label") or primary.get("device_node_id") or "device")
    package = _text(active.get("package") or active.get("surface_kind") or "unknown")
    activity = cap_data.get("activity") if isinstance(cap_data.get("activity"), Mapping) else {}
    parts = [f"Сейчас на {device_label}: {package}."]
    kind = _text(activity.get("activity_kind"))
    if kind:
        parts.append(f"Активность: {kind}.")
    vision = _text(active.get("vision_summary"))
    if vision:
        parts.append(f"Экран: {vision}.")
    return " ".join(parts)


__all__ = [
    "build_add_email_channel_packet",
    "build_answer_with_evidence_packet",
    "build_check_email_packet",
    "build_person_status_packet",
    "build_read_channel_packet",
    "build_send_message_packet",
    "build_user_location_packet",
    "render_context_packet_answer",
]