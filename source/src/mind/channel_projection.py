"""
ChannelProjection — Этап D Stage 2: Dual-write feed events to koan:self channel.

Hooks into FeedManager.push() and mirrors selected feed events as
`channel_message` entities in the `koan:self` channel. Satellite clients
receive these via:
    1. `channel.message.new` SSE bus event (for GUI / web clients).
  2. `channel.message` WS envelope forwarded to connected Satellites by
     relay_connect when a relay_send callback is registered.

Only active when the `use_unified_channel` feature flag is True.

Kind mapping (feed event_type → kind stored in channel message metadata):

    koan_response, user_message  → skipped (streaming path handles these)
    reflection, reflection_live  → "reflection"
    task_started / task_done
      / task_failed / task_created
      / task_deleted / task_aborted
      / task_reviewing / task_paused → "task_event"
    digest_done, digest_live     → "digest"
    learn_done, learn_live       → "learn"
    review_done, review_created
      / review_live              → "review"
    resource_connect
      / resource_check
      / resource_login_step      → "resource"
    self_review, audit_done
      / housekeep, rebalance_done
      / context_process_done
      / plan_generated, plan_review
      / insight_saved            → "system_event"
    koan_response_screenshot     → "screenshot"
    (any event with screenshots
     in data dict)               → "screenshot"
    everything else              → "system_event"

Usage::
    projection = ChannelProjection(channel_store, feature_flags)
    feed_manager.set_channel_projection(projection)
    # Wire relay broadcaster once relay_connect connects:
    projection.set_relay_send(relay_connect.broadcast_channel_message)
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

from feature_flags import USE_UNIFIED_CHANNEL
from logger import log


# ── Kind mapping ────────────────────────────────────────────────────────────

# Feed event types that should be skipped entirely (handled elsewhere)
_SKIP_EVENTS = frozenset({
    "user_message",
    "koan_response",
    "user_request",
    "user_answer",
})

# event_type → kind
_KIND_MAP: Dict[str, str] = {
    "reflection":        "reflection",
    "reflection_live":   "reflection",
    "task_started":      "task_event",
    "task_done":         "task_event",
    "task_failed":       "task_event",
    "task_created":      "task_event",
    "task_deleted":      "task_event",
    "task_aborted":      "task_event",
    "task_reviewing":    "task_event",
    "task_paused":       "task_event",
    "digest_done":       "digest",
    "digest_live":       "digest",
    "learn_done":        "learn",
    "learn_live":        "learn",
    "learn_start":       "learn",
    "learn_fail":        "learn",
    "review_done":       "review",
    "review_created":    "review",
    "review_live":       "review",
    "resource_connect":  "resource",
    "resource_check":    "resource",
    "resource_login_step": "resource",
    "resource_login_failed": "resource",
    "resource_login_notify": "resource",
    "self_review":       "system_event",
    "audit_done":        "system_event",
    "housekeep":         "system_event",
    "housekeep_live":    "system_event",
    "rebalance_done":    "system_event",
    "rebalance_live":    "system_event",
    "context_process_done": "system_event",
    "context_process_live": "system_event",
    "plan_generated":    "system_event",
    "plan_review":       "system_event",
    "insight_saved":     "system_event",
    "system":            "system_event",
    "skill_learned":     "system_event",
}

_KOAN_SELF_CHANNEL_KEY = "koan:self"


# ── ChannelProjection ────────────────────────────────────────────────────────

class ChannelProjection:
    """Dual-writes selected feed events to the koan:self channel.

    Lifecycle
    ---------
    1. Instantiated in ToolsManager.__init__() alongside ChannelStore.
    2. Registered on FeedManager via ``feed.set_channel_projection(self)``.
    3. relay_connect plugin calls ``set_relay_send(fn)`` after WS connects;
       ``fn`` is ``relay_connect.broadcast_channel_message``.

    Thread safety
    -------------
    ``on_feed_push`` is called from FeedManager.push() which may run on any
    thread.  ChannelStore.append_message() is thread-safe; relay_send is
    fire-and-forget (no return value expected).
    """

    def __init__(self, channel_store, feature_flags):
        """
        Args:
            channel_store:  ChannelStore instance.
            feature_flags:  FeatureFlags instance.
        """
        self._store = channel_store
        self._flags = feature_flags
        self._relay_send: Optional[Callable] = None

    # ── Configuration ────────────────────────────────────────────────

    def set_relay_send(self, fn: Callable) -> None:
        """Register relay broadcast callback.

        Called by relay_connect plugin after successful WS connection.

        Signature of fn::

            fn(channel_key: str, msg_id: str, role: str,
               content: str, created_at: str, metadata: dict) -> None
        """
        self._relay_send = fn
        log.ok("relay", "✓ relay_send callback зарегистрирован → broadcast готов")

    # ── Main hook ────────────────────────────────────────────────────

    def on_feed_push(
        self,
        event_type: str,
        title: str,
        body: str,
        data: Dict[str, Any],
        source: str,
        **_kwargs: Any,
    ) -> None:
        """Called by FeedManager.push() after each successful feed entry.

        Args:
            event_type: Feed event type string (e.g. "reflection").
            title:      Entry title.
            body:       Entry body text.
            data:       Arbitrary dict attached to the feed entry.
            source:     Who produced this entry (e.g. "reflection_engine").
        """
        try:
            if not self._flags.get(USE_UNIFIED_CHANNEL, False):
                log.log("relay",
                        f"skip (flag off): event={event_type}")
                return

            kind, content = self._resolve_kind_and_content(event_type, title, body, data)
            if kind is None:
                return  # skipped event type (user_message, koan_response etc.)

            msg_ext_id = f"feed_{event_type}_{int(time.time() * 1000)}"
            metadata: Dict[str, Any] = {
                "kind": kind,
                "feed_event": event_type,
                "source": source,
                "title": title,
                "body": body,
                "feed_data": dict(data or {}),
            }
            if data:
                # Forward useful payload fields
                for key in ("screenshots", "entry_id", "type_id", "status"):
                    if key in data:
                        metadata[key] = data[key]

            content_preview = content[:80].replace('\n', ' ') if content else ''
            log.log("relay",
                    f"→ PUSH event={event_type} kind={kind} src={source} "
                    f"len={len(content)} [{content_preview}]")

            result = self._store.append_message(
                channel_key=_KOAN_SELF_CHANNEL_KEY,
                text=content,
                sender="koan",
                direction="out",
                external_id=msg_ext_id,
                metadata=metadata,
                mark_unread=False,
            )

            if not result.get("success"):
                log.warn("relay",
                         f"✗ append_message FAILED event={event_type}: {result.get('error')}")
                return

            # Relay push to connected Satellites
            relay_fn = self._relay_send
            if relay_fn is not None:
                msg = result.get("message", {})
                try:
                    relay_fn(
                        channel_key=_KOAN_SELF_CHANNEL_KEY,
                        msg_id=str(msg.get("id", msg_ext_id)),
                        role="assistant",
                        content=content,
                        created_at=msg.get("created_at", ""),
                        metadata=metadata,
                    )
                    log.log("relay",
                            f"✓ SENT event={event_type} kind={kind} len={len(content)} → satellites")
                except Exception as relay_err:
                    log.error("relay", f"✗ BROADCAST FAILED event={event_type}: {relay_err}")
            else:
                log.warn("relay",
                         f"✗ NO RELAY — event={event_type} kind={kind} — relay_send не зарегистрирован")

        except Exception as exc:
            # Never raise from a hook — guard the FeedManager caller
            log.error("relay", f"✗ on_feed_push CRASH event={event_type}: {exc}")

    # ── Kind resolution ──────────────────────────────────────────────

    def _resolve_kind_and_content(
        self,
        event_type: str,
        title: str,
        body: str,
        data: Dict[str, Any],
    ) -> tuple[Optional[str], str]:
        """Return (kind, content) or (None, "") if the event should be skipped."""
        if event_type in _SKIP_EVENTS:
            return None, ""

        # Screenshot events: detected by data.screenshots
        if data and data.get("screenshots"):
            kind = "screenshot"
            content = title or body or "screenshot"
            return kind, content

        kind = _KIND_MAP.get(event_type, "system_event")
        content = _build_content(event_type, title, body, data)
        return kind, content


# ── Content builder ──────────────────────────────────────────────────────────

def _build_content(event_type: str, title: str, body: str, data: Dict[str, Any]) -> str:
    """Compose a human-readable text for the channel message."""
    parts = []
    if title:
        parts.append(title)
    # Add first 300 chars of body if it adds new information
    if body and body != title:
        snippet = body.strip()[:300]
        if snippet:
            parts.append(snippet)
    return "\n".join(parts) if parts else event_type
