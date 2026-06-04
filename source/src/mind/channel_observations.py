"""Phase 6 slice 6d — channel observation sink.

Side-effect layer that runs after every successful ``channel_send`` /
``channel_read`` dispatch from :class:`channel_router.ChannelToolRouter`
and records three things into the resource graph / runtime stores:

* a ``resource_observations`` entity entry with
  ``observation_type="channel_send"`` or ``"channel_read"``;
* a feed event (``channel_send`` / ``channel_read`` event type) with a
  ``channel`` content-context ref;
* a ``context`` entity note linking back to the channel and the feed
  entry, so downstream context retrieval can pick up channel activity
  alongside other graph-owned signals.

The sink is intentionally tolerant: each write is wrapped in
``try/except``, missing dependencies (no entity manager, no feed,
missing entity type) are silently skipped, and the sink never raises.
The router and dispatcher path stay correct even if the observation
side-effect fails.

This module has zero import-time side effects and does not touch the
runtime singletons; ``ToolsManager`` instantiates one sink and wires
its dependencies after ``self.feed`` has been constructed.
"""
from __future__ import annotations

import time
from typing import Any, Iterable, List, Mapping, Optional

import logger as _logger_module

log = _logger_module.log

__all__ = [
    "RESOURCE_OBSERVATIONS_TYPE",
    "CONTEXT_TYPE",
    "FEED_EVENT_SEND",
    "FEED_EVENT_READ",
    "ChannelObservationSink",
]


RESOURCE_OBSERVATIONS_TYPE = "resource_observations"
CONTEXT_TYPE = "context"
FEED_EVENT_SEND = "channel_send"
FEED_EVENT_READ = "channel_read"

_PREVIEW_LIMIT = 200
_BODY_LIMIT = 1000


def _truncate(value: Any, limit: int) -> str:
    s = "" if value is None else str(value)
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)] + "…"


def _channel_ref(channel: str, channel_id: str) -> str:
    channel = (channel or "").strip()
    channel_id = (channel_id or "").strip()
    if not channel:
        return ""
    return f"channel:{channel}:{channel_id}" if channel_id else f"channel:{channel}"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class ChannelObservationSink:
    """Best-effort writer for channel send/read observations.

    Dependencies are optional and can be attached after construction via
    :meth:`attach`. Each ``record_*`` call returns a small dict with the
    ids of the entities/feed entries it actually wrote — useful for
    tests but never fed back to the public tool result.
    """

    def __init__(
        self,
        entity_manager: Any = None,
        feed: Any = None,
    ) -> None:
        self._em = entity_manager
        self._feed = feed

    # -- wiring ----------------------------------------------------- #

    def attach(
        self,
        *,
        entity_manager: Any = None,
        feed: Any = None,
    ) -> None:
        """Late-bind dependencies (called from ``ToolsManager.__init__``)."""
        if entity_manager is not None:
            self._em = entity_manager
        if feed is not None:
            self._feed = feed

    # -- public API ------------------------------------------------- #

    def record_send(
        self,
        *,
        channel: str,
        channel_id: str,
        text: Any,
        result: Mapping[str, Any] | None,
        reply_to: str = "",
    ) -> dict:
        result = dict(result or {})
        success = bool(result.get("success", True))
        preview = _truncate(text, _PREVIEW_LIMIT)
        title = f"-> {channel}:{channel_id}" if channel_id else f"-> {channel}"
        body = preview
        ref = _channel_ref(channel, channel_id)
        contexts = [
            {"type": "channel", "ref": ref, "title": f"{channel} {channel_id}".strip()},
        ]
        data = {
            "channel": channel,
            "channel_id": channel_id,
            "preview": preview,
            "reply_to": reply_to,
            "result": {
                "success": success,
                "message_id": result.get("message_id", ""),
                "error": result.get("error", ""),
            },
        }
        out: dict = {}
        observation_id = self._write_observation(
            observation_type=FEED_EVENT_SEND,
            channel=channel,
            channel_id=channel_id,
            summary=preview,
            content_text=preview,
            status="sent" if success else "failed",
            extra={
                "reply_to": reply_to,
                "message_id": result.get("message_id", ""),
                "error": result.get("error", ""),
            },
        )
        if observation_id is not None:
            out["observation_id"] = observation_id
            data["observation_ref"] = f"{RESOURCE_OBSERVATIONS_TYPE}#{observation_id}"
            contexts.append({
                "type": "entity",
                "ref": data["observation_ref"],
                "title": "channel observation",
            })
        feed_id = self._write_feed_event(
            event_type=FEED_EVENT_SEND,
            title=title,
            body=body,
            data=data,
            contexts=contexts,
        )
        if feed_id is not None:
            out["feed_id"] = feed_id
        note_id = self._write_context_note(
            title=f"channel send: {channel}:{channel_id}".strip(":"),
            body=preview,
            channel_ref=ref,
            feed_id=feed_id,
            observation_id=observation_id,
            direction="out",
        )
        if note_id is not None:
            out["context_id"] = note_id
        return out

    def record_read(
        self,
        *,
        channel: str,
        channel_id: str,
        result: Mapping[str, Any] | None,
        limit: Optional[int] = None,
    ) -> dict:
        result = dict(result or {})
        success = bool(result.get("success", True))
        items = result.get("messages") or result.get("items") or []
        if not isinstance(items, list):
            items = []
        count = len(items)
        last_preview = ""
        last_sender = ""
        if items:
            last = items[-1] or {}
            if isinstance(last, Mapping):
                last_preview = _truncate(
                    last.get("text") or last.get("body") or last.get("message") or "",
                    _PREVIEW_LIMIT,
                )
                last_sender = str(
                    last.get("sender")
                    or last.get("from")
                    or last.get("author")
                    or ""
                )
        title = f"<- {channel}:{channel_id} ({count})" if channel_id else f"<- {channel} ({count})"
        body = last_preview if last_preview else f"{count} messages"
        ref = _channel_ref(channel, channel_id)
        contexts = [
            {"type": "channel", "ref": ref, "title": f"{channel} {channel_id}".strip()},
        ]
        data = {
            "channel": channel,
            "channel_id": channel_id,
            "count": count,
            "limit": limit,
            "last_preview": last_preview,
            "last_sender": last_sender,
            "result": {
                "success": success,
                "error": result.get("error", ""),
            },
        }
        out: dict = {}
        observation_id = self._write_observation(
            observation_type=FEED_EVENT_READ,
            channel=channel,
            channel_id=channel_id,
            summary=f"{count} messages",
            content_text=last_preview,
            status="read" if success else "failed",
            extra={
                "count": count,
                "last_sender": last_sender,
                "error": result.get("error", ""),
            },
        )
        if observation_id is not None:
            out["observation_id"] = observation_id
            data["observation_ref"] = f"{RESOURCE_OBSERVATIONS_TYPE}#{observation_id}"
            contexts.append({
                "type": "entity",
                "ref": data["observation_ref"],
                "title": "channel observation",
            })
        feed_id = self._write_feed_event(
            event_type=FEED_EVENT_READ,
            title=title,
            body=body,
            data=data,
            contexts=contexts,
        )
        if feed_id is not None:
            out["feed_id"] = feed_id
        note_id = self._write_context_note(
            title=f"channel read: {channel}:{channel_id}".strip(":"),
            body=f"count={count}; last_from={last_sender}; preview={last_preview}",
            channel_ref=ref,
            feed_id=feed_id,
            observation_id=observation_id,
            direction="in",
        )
        if note_id is not None:
            out["context_id"] = note_id
        return out

    # -- internals -------------------------------------------------- #

    def _write_observation(
        self,
        *,
        observation_type: str,
        channel: str,
        channel_id: str,
        summary: str,
        content_text: str,
        status: str,
        extra: Mapping[str, Any] | None = None,
    ) -> Optional[Any]:
        em = self._em
        if em is None:
            return None
        try:
            if hasattr(em, "has_type") and not em.has_type(RESOURCE_OBSERVATIONS_TYPE):
                return None
        except Exception:
            return None
        ref = _channel_ref(channel, channel_id)
        title = f"{channel}:{channel_id}".strip(":") or channel or "channel"
        data = {
            "resource_ref": ref,
            "observation_type": observation_type,
            "source_kind": "programmatic",
            "url": "",
            "summary": _truncate(summary, _BODY_LIMIT),
            "content_text": _truncate(content_text, _BODY_LIMIT),
            "status": status,
            "observed_at": _now_iso(),
            "channel": channel,
            "channel_id": channel_id,
        }
        if extra:
            for k, v in extra.items():
                if k not in data:
                    data[k] = v
        try:
            res = em.add_entry(
                RESOURCE_OBSERVATIONS_TYPE,
                title=f"{observation_type}: {title}",
                description=_truncate(summary, _PREVIEW_LIMIT),
                data=data,
            )
        except Exception as e:
            log.warn("channel_obs", f"observation write failed: {e}")
            return None
        if isinstance(res, Mapping):
            return res.get("id") or res.get("entity_id")
        return res

    def _write_feed_event(
        self,
        *,
        event_type: str,
        title: str,
        body: str,
        data: Mapping[str, Any],
        contexts: Iterable[Mapping[str, Any]],
    ) -> Optional[Any]:
        feed = self._feed
        if feed is None or not hasattr(feed, "push"):
            return None
        try:
            entry = feed.push(
                event_type=event_type,
                title=_truncate(title, 300),
                body=_truncate(body, _BODY_LIMIT),
                data=dict(data),
                source="channel_router",
                contexts=list(contexts),
            )
        except Exception as e:
            log.warn("channel_obs", f"feed push failed: {e}")
            return None
        if isinstance(entry, Mapping):
            return entry.get("id")
        return None

    def _write_context_note(
        self,
        *,
        title: str,
        body: str,
        channel_ref: str,
        feed_id: Any,
        observation_id: Any,
        direction: str,
    ) -> Optional[Any]:
        em = self._em
        if em is None:
            return None
        try:
            if hasattr(em, "has_type") and not em.has_type(CONTEXT_TYPE):
                return None
        except Exception:
            return None
        data = {
            "channel_ref": channel_ref,
            "direction": direction,
            "feed_ref": f"feed#{feed_id}" if feed_id is not None else "",
            "observation_ref": (
                f"{RESOURCE_OBSERVATIONS_TYPE}#{observation_id}"
                if observation_id is not None
                else ""
            ),
            "noted_at": _now_iso(),
            "source": "channel_router",
        }
        try:
            res = em.add_entry(
                CONTEXT_TYPE,
                title=_truncate(title, 200),
                description=_truncate(body, _BODY_LIMIT),
                data=data,
            )
        except Exception as e:
            log.warn("channel_obs", f"context note write failed: {e}")
            return None
        if isinstance(res, Mapping):
            return res.get("id") or res.get("entity_id")
        return res
