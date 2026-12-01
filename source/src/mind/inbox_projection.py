"""Projection helpers for the product Inbox surface."""
from __future__ import annotations

from datetime import datetime, timezone


INBOX_CARD_SCHEMA = "inbox.card.v1"
INBOX_FEED_SCHEMA = "inbox.feed.v1"
_VERIFIED_RETENTION_SECONDS = 24 * 60 * 60
_FEEDBACK_FAILURE_KINDS = frozenset({
    "wrong_tool_selected",
    "missed_evidence",
    "answered_when_should_have_drafted",
    "drafted_when_should_have_answered",
    "bad_packet_summary",
    "leaked_secret",
})

_STATUS_CHIP_BY_RAW = {
    "pending": "waiting",
    "waiting_approval": "waiting",
    "refresh_required": "waiting",
    "stale": "waiting",
    "auth_required": "waiting",
    "approved": "sending",
    "dispatching": "sending",
    "in_progress": "sending",
    "queued": "sending",
    "sending": "sending",
    "sent": "sent",
    "answered": "completed",
    "done": "completed",
    "verified": "verified",
    "read_back_verified": "verified",
    "failed": "failed",
    "failure": "failed",
    "send_failed": "failed",
    "rejected": "rejected",
    "ignored": "ignored",
    "cancelled": "cancelled",
}
_CLOSED_WITHOUT_SEND = frozenset({"rejected", "ignored", "cancelled", "converted", "completed"})


def _entry_data(item: dict) -> dict:
    data = item.get("data") if isinstance(item, dict) else None
    return dict(data) if isinstance(data, dict) else {}


def _coerce_timestamp(value) -> float:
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
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def _active_revision(entry_data: dict) -> dict:
    revisions = entry_data.get("revisions") if isinstance(entry_data, dict) else None
    if not isinstance(revisions, list) or not revisions:
        return {}
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    raw_index = action.get("revision_index", entry_data.get("active_revision_index", len(revisions) - 1))
    try:
        wanted = int(raw_index)
    except (TypeError, ValueError):
        wanted = len(revisions) - 1
    for revision in revisions:
        if not isinstance(revision, dict):
            continue
        try:
            index = int(revision.get("index", -1))
        except (TypeError, ValueError):
            index = -1
        if index == wanted:
            return dict(revision)
    last = revisions[-1]
    return dict(last) if isinstance(last, dict) else {}


def _first_non_empty(*values) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _bool_from_any(value) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "y", "on"}


def _mvp_send_approval(entry_data: dict) -> bool:
    action = entry_data.get("approval_action")
    return (
        entry_data.get("source_type") == "mvp_runtime"
        and isinstance(action, dict)
        and action.get("type") == "channel_send"
    )


def _inbound_followup(entry_data: dict) -> bool:
    return (
        isinstance(entry_data, dict)
        and entry_data.get("draft_origin") == "inbound_followup"
        and isinstance(entry_data.get("inbound_followup"), dict)
    )


def _auth_recovery(entry_data: dict) -> bool:
    return (
        isinstance(entry_data, dict)
        and (
            entry_data.get("kind") == "channel_auth_recovery"
            or entry_data.get("schema_version") == "channel_auth_recovery.v1"
        )
    )


def _status_raw(entry_data: dict) -> str:
    delivery = entry_data.get("delivery_result") if isinstance(entry_data.get("delivery_result"), dict) else {}
    return _first_non_empty(delivery.get("status"), entry_data.get("approval_status"), entry_data.get("status"), "pending")


def _status_chip(entry_data: dict) -> str:
    raw = _status_raw(entry_data).strip().lower()
    # Actual delivery evidence takes precedence; a closed request alone is not
    # evidence of sending. A later rejection must not resurrect an old failure.
    if raw in {"sent", "verified", "read_back_verified"}:
        return _STATUS_CHIP_BY_RAW[raw]
    approval = str(entry_data.get("approval_status") or "").strip().lower()
    if approval in {"rejected", "ignored", "cancelled"}:
        return approval
    state = str(entry_data.get("status") or "").strip().lower()
    if state == "cancelled":
        return "cancelled"
    if state == "answered":
        decision = str(entry_data.get("decision") or "").strip().lower()
        if decision == "convert_to_task":
            return "converted"
        if raw in {"pending", "answered", "done"}:
            return "completed"
    return _STATUS_CHIP_BY_RAW.get(raw, "waiting")


def _history_bucket(entry_data: dict, now: float) -> str:
    status = _status_chip(entry_data)
    if status not in {"verified", "sent"}:
        return "active"
    delivery = entry_data.get("delivery_result") if isinstance(entry_data.get("delivery_result"), dict) else {}
    last_ts = max(
        _coerce_timestamp(delivery.get("verified_at")),
        _coerce_timestamp(delivery.get("sent_at")),
        _coerce_timestamp(entry_data.get("answered_at")),
        _coerce_timestamp(entry_data.get("rejected_at")),
        _coerce_timestamp(entry_data.get("updated_at")),
    )
    if last_ts <= 0:
        return "active"
    return "history" if now - last_ts > _VERIFIED_RETENTION_SECONDS else "active"


def _diagnostics(entry_data: dict) -> dict:
    diag = entry_data.get("diagnostics") if isinstance(entry_data.get("diagnostics"), dict) else {}
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    llm = entry_data.get("llm_trace") if isinstance(entry_data.get("llm_trace"), dict) else {}
    turn = llm.get("conscious_turn") if isinstance(llm.get("conscious_turn"), dict) else {}
    return {
        "contour": _first_non_empty(entry_data.get("contour"), diag.get("contour"), llm.get("contour")),
        "model_profile": _first_non_empty(entry_data.get("model_profile"), diag.get("model_profile"), llm.get("model_profile")),
        "tool_called": _first_non_empty(entry_data.get("tool_called"), diag.get("tool_called"), action.get("tool_called"), llm.get("tool_called")),
        "escalation_used": _bool_from_any(entry_data.get("escalation_used") or diag.get("escalation_used") or llm.get("escalation_used")),
        "scenario_id": _first_non_empty(entry_data.get("scenario_id"), diag.get("scenario_id"), llm.get("scenario_id"), turn.get("scenario_id")),
        "failure_kind": _feedback_failure_kind(entry_data, diag, llm, turn),
    }


def _diagnostic_chips(diagnostics: dict) -> list[dict]:
    chips = []
    for key, label in (
        ("contour", "contour"),
        ("model_profile", "model"),
        ("tool_called", "tool"),
    ):
        value = str(diagnostics.get(key) or "").strip()
        if value:
            chips.append({"key": key, "label": label, "value": value})
    if bool(diagnostics.get("escalation_used")):
        chips.append({"key": "escalation_used", "label": "escalation", "value": "used", "tone": "warn"})
    return chips


def _feedback_context(diagnostics: dict) -> dict:
    return {
        "originating_contour": str(diagnostics.get("contour") or ""),
        "model_profile": str(diagnostics.get("model_profile") or ""),
        "scenario_id": str(diagnostics.get("scenario_id") or ""),
        "tool_called": str(diagnostics.get("tool_called") or ""),
        "escalation_used": bool(diagnostics.get("escalation_used")),
        "failure_kind": str(diagnostics.get("failure_kind") or ""),
    }


def _feedback_failure_kind(*sources: dict) -> str:
    for source in sources:
        value = str((source or {}).get("failure_kind") or "").strip()
        if value in _FEEDBACK_FAILURE_KINDS:
            return value
    return ""


def _send_actions(entry_data: dict) -> list[str]:
    if _status_chip(entry_data) in _CLOSED_WITHOUT_SEND:
        return ["open_channel"]
    status = _status_raw(entry_data).strip().lower()
    delivery = entry_data.get("delivery_result") if isinstance(entry_data.get("delivery_result"), dict) else {}
    actions = ["open_channel"]
    if status in {"pending", "waiting_approval", "send_failed", "refresh_required", "stale", "failed", "failure"}:
        actions = ["approve", "edit", "reject", "refresh", "open_channel"]
    elif status in {"approved", "dispatching", "in_progress", "queued", "sending"}:
        actions = ["refresh", "open_channel"]
    elif delivery.get("failure_reason") or isinstance(delivery.get("next_action"), dict):
        actions = ["refresh", "open_channel"]
    return actions


# I17 (T-2225): ответ на входящее без решений — пока уходит (захват «sending»:
# сервер отказывает и «Принять», и «В задачу», и «Игнорировать») и после решения,
# закрывшего его без отправки («Игнорировать» пишет ignored, «В задачу» оставляет
# approval_status=pending, но пишет decision).
_FOLLOWUP_CLOSED_STATUSES = frozenset({
    "answered", "rejected", "verified", "sent", "ignored", "cancelled", "expired",
    "approved", "dispatching", "in_progress", "queued", "sending",
})
_FOLLOWUP_CLOSING_DECISIONS = frozenset({"reject", "ignore_thread", "convert_to_task"})


def _followup_actions(entry_data: dict) -> list[str]:
    status = _status_raw(entry_data).strip().lower()
    decision = str(entry_data.get("decision") or "").strip().lower()
    if (_status_chip(entry_data) in _CLOSED_WITHOUT_SEND
            or status in _FOLLOWUP_CLOSED_STATUSES or decision in _FOLLOWUP_CLOSING_DECISIONS):
        return ["open_channel"]
    return ["approve", "convert_to_task", "ignore_thread", "open_channel"]


def _action_labels(kind: str, actions: list[str]) -> dict[str, str]:
    labels = {
        "approve": "Approve",
        "edit": "Edit",
        "reject": "Reject",
        "refresh": "Refresh",
        "open_channel": "Open channel",
        "convert_to_task": "Convert to task",
        "ignore_thread": "Ignore",
    }
    if kind == "inbound_followup":
        labels.update({
            "approve": "Approve reply",
            "convert_to_task": "Convert to task",
            "ignore_thread": "Ignore",
        })
    return {action: labels.get(action, action) for action in actions}


def _feedback_surface(kind: str, entry_data: dict) -> str:
    if kind == "channel_auth_recovery":
        return "recovery_dialog"
    if kind == "inbound_followup":
        return "follow_up_candidate"
    if kind == "send_draft" and _status_chip(entry_data) == "failed":
        return "send_failure_dialog"
    return "inbox_card"


def _target_label(entry_data: dict) -> str:
    display = entry_data.get("approval_display") if isinstance(entry_data.get("approval_display"), dict) else {}
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    route = entry_data.get("route") if isinstance(entry_data.get("route"), dict) else {}
    return _first_non_empty(
        display.get("target_label"),
        display.get("route_label"),
        entry_data.get("channel_key"),
        entry_data.get("target_ref"),
        route.get("label"),
        action.get("target", {}).get("ref") if isinstance(action.get("target"), dict) else "",
        ":".join(part for part in [str(action.get("channel") or "").strip(), str(action.get("channel_id") or "").strip()] if part),
        "channel",
    )


def _account_identity(entry_data: dict) -> str:
    display = entry_data.get("approval_display") if isinstance(entry_data.get("approval_display"), dict) else {}
    sender = entry_data.get("sender_account") if isinstance(entry_data.get("sender_account"), dict) else {}
    return _first_non_empty(
        sender.get("display_label"),
        entry_data.get("account_identity"),
        display.get("redacted_identifier"),
    )


def _draft_preview(entry_data: dict) -> str:
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    active = _active_revision(entry_data)
    inbound = entry_data.get("inbound_followup") if isinstance(entry_data.get("inbound_followup"), dict) else {}
    return _first_non_empty(active.get("text"), action.get("text"), inbound.get("snippet"))


def _reason_summary(entry_data: dict) -> str:
    return _first_non_empty(entry_data.get("reason_summary"))


def _next_action(entry_data: dict) -> str:
    delivery = entry_data.get("delivery_result") if isinstance(entry_data.get("delivery_result"), dict) else {}
    next_action = delivery.get("next_action") if isinstance(delivery.get("next_action"), dict) else {}
    return _first_non_empty(next_action.get("label"))


def _open_channel_ref(entry_data: dict) -> str:
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    target = action.get("target") if isinstance(action.get("target"), dict) else {}
    return _first_non_empty(
        entry_data.get("channel_key"),
        entry_data.get("target_ref"),
        target.get("ref"),
        ":".join(part for part in [str(action.get("channel") or "").strip(), str(action.get("channel_id") or "").strip()] if part),
    )


def _card_timestamp(item: dict, entry_data: dict) -> float:
    delivery = entry_data.get("delivery_result") if isinstance(entry_data.get("delivery_result"), dict) else {}
    active = _active_revision(entry_data)
    return max(
        _coerce_timestamp(delivery.get("verified_at")),
        _coerce_timestamp(delivery.get("sent_at")),
        _coerce_timestamp(entry_data.get("rejected_at")),
        _coerce_timestamp(entry_data.get("target_refreshed_at")),
        _coerce_timestamp(active.get("created_at")),
        _coerce_timestamp(item.get("created")),
        _coerce_timestamp(item.get("updated")),
    )


def _make_card(item: dict, entry_data: dict, *, now: float) -> dict | None:
    if _inbound_followup(entry_data):
        kind = "inbound_followup"
        actions = _followup_actions(entry_data)
    elif _mvp_send_approval(entry_data):
        kind = "send_draft"
        actions = _send_actions(entry_data)
    elif _auth_recovery(entry_data):
        kind = "channel_auth_recovery"
        actions = ["open_channel"] if _open_channel_ref(entry_data) else []
    else:
        return None
    risk = entry_data.get("risk") if isinstance(entry_data.get("risk"), dict) else {}
    delivery = entry_data.get("delivery_result") if isinstance(entry_data.get("delivery_result"), dict) else {}
    diagnostics = _diagnostics(entry_data)
    card = {
        "schema": INBOX_CARD_SCHEMA,
        "request_id": int(item.get("id") or 0),
        "kind": kind,
        "question": _first_non_empty(entry_data.get("question"), item.get("title")),
        "context": _first_non_empty(entry_data.get("context"), item.get("description")),
        "target_label": _target_label(entry_data),
        "account_identity": _account_identity(entry_data),
        "draft_preview": _draft_preview(entry_data),
        "reason_summary": _reason_summary(entry_data),
        "risk_chip": _first_non_empty(risk.get("level")),
        "status_chip": _status_chip(entry_data),
        "status_raw": _status_raw(entry_data),
        "next_action": _next_action(entry_data),
        "actions": actions,
        "action_labels": _action_labels(kind, actions),
        "diagnostics": diagnostics,
        "diagnostic_chips": _diagnostic_chips(diagnostics),
        "feedback_context": _feedback_context(diagnostics),
        "feedback_surface": _feedback_surface(kind, entry_data),
        "open_channel_ref": _open_channel_ref(entry_data),
        "filter": _history_bucket(entry_data, now),
        "created_at": _card_timestamp(item, entry_data),
        "delivery_summary": _first_non_empty(delivery.get("status"), delivery.get("failure_reason"), delivery.get("error")),
        "delivery_details": {
            "failure_reason": _first_non_empty(delivery.get("failure_reason")),
            "message_id": _first_non_empty(delivery.get("message_id")),
            "verified_at": _first_non_empty(delivery.get("verified_at")),
            "route_explanation": _first_non_empty(delivery.get("route_explanation")),
            "error": _first_non_empty(delivery.get("error")),
        },
    }
    return card


# Q-091 (б), T-2381: однократность держится на просьбу, а не на текст — повтор той
# же просьбы после отправки заводит новый запрос. Карточка, чей текст этому же
# адресату уже ушёл сегодня, несёт пометку со временем первой отправки; «Принять»
# по-прежнему отправляет — решение за человеком.
_REPEAT_MARK_KINDS = frozenset({"send_draft", "inbound_followup"})


def _sent_text(entry_data: dict) -> str:
    """Текст отправки (активная ревизия), без сниппета входящего; пробелы свёрнуты."""
    action = entry_data.get("approval_action") if isinstance(entry_data.get("approval_action"), dict) else {}
    return " ".join(_first_non_empty(_active_revision(entry_data).get("text"), action.get("text")).split())


def _send_signature(entry_data: dict) -> tuple[str, str]:
    return _open_channel_ref(entry_data).lower(), _sent_text(entry_data)


def _local_day(ts: float):
    return datetime.fromtimestamp(ts).date()


def _mark_repeat_sends(pairs: list[tuple[dict, dict]], now: float) -> None:
    today = _local_day(now)
    first_sent: dict[tuple[str, str], float] = {}
    for card, entry_data in pairs:
        if card.get("kind") not in _REPEAT_MARK_KINDS or card.get("status_chip") not in {"sent", "verified"}:
            continue
        signature = _send_signature(entry_data)
        delivery = entry_data.get("delivery_result") if isinstance(entry_data.get("delivery_result"), dict) else {}
        sent_ts = _coerce_timestamp(delivery.get("sent_at")) or _coerce_timestamp(delivery.get("verified_at"))
        if not all(signature) or sent_ts <= 0 or _local_day(sent_ts) != today:
            continue
        if signature not in first_sent or sent_ts < first_sent[signature]:
            first_sent[signature] = sent_ts
    if not first_sent:
        return
    for card, entry_data in pairs:
        if card.get("kind") not in _REPEAT_MARK_KINDS or "approve" not in (card.get("actions") or []):
            continue
        if card.get("status_chip") not in {"waiting", "failed"}:
            continue
        sent_ts = first_sent.get(_send_signature(entry_data))
        if sent_ts:
            card["repeat_of_sent"] = {
                "sent_at": sent_ts,
                "sent_time": datetime.fromtimestamp(sent_ts).strftime("%H:%M"),
                "target_label": card.get("target_label") or "",
            }


def build_inbox_feed(items: list[dict], *, now: float | None = None) -> dict:
    current = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    cards = []
    pairs = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        entry_data = _entry_data(item)
        card = _make_card(item, entry_data, now=current)
        if card is not None:
            cards.append(card)
            pairs.append((card, entry_data))
    _mark_repeat_sends(pairs, current)
    cards.sort(key=lambda card: float(card.get("created_at") or 0.0), reverse=True)
    counts = {
        "active": sum(1 for card in cards if card.get("filter") == "active"),
        "history": sum(1 for card in cards if card.get("filter") == "history"),
        "pending": sum(1 for card in cards if card.get("status_chip") in {"waiting", "failed"}),
    }
    return {
        "success": True,
        "schema": INBOX_FEED_SCHEMA,
        "cards": cards,
        "counts": counts,
    }
