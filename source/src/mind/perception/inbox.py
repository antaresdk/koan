"""Inbox perception processor (autonomy phase 9, slice 3).

Polls existing messaging connectors (email / IM / push) and emits
``external_signal`` events with ``event_type="inbox_message_seen"`` for
every new message since the last scan. Pure DI: callers supply a list of
``InboxSource`` configurations whose ``fetch_fn`` returns the current
unread items. The processor handles dedup, baseline initialisation, and
per-scan emission caps.

Per-message PII is intentionally NOT included in the signal payload — the
processor stores only the message id, source connector, sender (truncated),
subject (truncated to ``SUBJECT_TRUNCATE_CHARS``) and arrival timestamp.
The actual body is fetched lazily by downstream tools when an episode
chooses to act.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

DEFAULT_MAX_EVENTS_PER_SCAN = 100
SUBJECT_TRUNCATE_CHARS = 200
SENDER_TRUNCATE_CHARS = 120


@dataclass(frozen=True)
class InboxSource:
    """Description of a single inbox connector.

    ``fetch_fn`` returns an iterable of dict-like rows. Each row must have
    a stable ``id`` (string-coercible) and a ``ts`` (epoch seconds). Optional
    fields used by the processor: ``sender``, ``subject``, ``unread`` (bool),
    ``thread_id``, ``priority``.
    """

    name: str
    kind: str  # "email" | "telegram" | "slack" | "push" | …
    fetch_fn: Callable[[], Iterable[dict[str, Any]]]


@dataclass(frozen=True)
class ScanResult:
    is_baseline: bool
    new_messages: int
    skipped_capped: int
    sources_failed: list[str] = field(default_factory=list)
    emitted_signal_ids: list[str] = field(default_factory=list)


class InboxProcessor:
    """Polls inbox connectors and emits new-message signals."""

    def __init__(
        self,
        *,
        on_inbox_message,
        sources: Iterable[InboxSource],
        max_events_per_scan: int = DEFAULT_MAX_EVENTS_PER_SCAN,
        source_device_id: str = "host",
    ) -> None:
        self._deliver = on_inbox_message
        self._sources = list(sources)
        self._cap = max_events_per_scan
        self._device_id = source_device_id
        # Per-source dedup state: name → set of seen message ids.
        self._seen: dict[str, set[str]] = {s.name: set() for s in self._sources}
        # Per-source baseline flag.
        self._baseline_done: dict[str, bool] = {s.name: False for s in self._sources}
        self._scan_count = 0

    # ── public API ──

    def scan_once(self, *, now_ts):
        from copy import deepcopy
        attributes = ("_snapshots", "_baseline_done", "_state", "_seen", "_scan_count")
        saved = {key: deepcopy(getattr(self, key)) for key in attributes if hasattr(self, key)}
        delivery_ts = getattr(self, "_pending_scan_ts", None)
        if delivery_ts is None:
            delivery_ts = now_ts
        self._pending_scan_ts = delivery_ts
        try:
            result = self._scan_once(now_ts=delivery_ts)
            self._pending_scan_ts = None
            return result
        except Exception:
            for key, value in saved.items():
                setattr(self, key, value)
            raise

    def _scan_once(self, *, now_ts: float) -> ScanResult:
        scan_is_first_overall = self._scan_count == 0
        self._scan_count += 1

        new_msgs = 0
        emitted: list[str] = []
        failed: list[str] = []
        skipped_cap = 0
        global_emitted = 0

        for src in self._sources:
            try:
                rows = list(src.fetch_fn() or [])
            except Exception:
                failed.append(src.name)
                continue

            seen = self._seen.setdefault(src.name, set())
            is_baseline = not self._baseline_done.get(src.name, False)

            for row in rows:
                msg_id = self._coerce_id(row.get("id"))
                if not msg_id or msg_id in seen:
                    continue
                if is_baseline:
                    seen.add(msg_id)
                    # Baseline pass: never emit, just record ids so the next
                    # scan only fires on truly new arrivals.
                    continue
                if global_emitted >= self._cap:
                    skipped_cap += 1
                    continue
                sid = self._emit(src=src, row=row, now_ts=now_ts)
                if sid is not None:
                    emitted.append(sid)
                seen.add(msg_id)
                global_emitted += 1
                new_msgs += 1

            self._baseline_done[src.name] = True

        return ScanResult(
            is_baseline=scan_is_first_overall,
            new_messages=new_msgs,
            skipped_capped=skipped_cap,
            sources_failed=failed,
            emitted_signal_ids=emitted,
        )

    # ── internals ──

    def _coerce_id(self, raw: Any) -> str:
        if raw is None:
            return ""
        try:
            return str(raw).strip()
        except Exception:
            return ""

    def _emit(
        self,
        *,
        src: InboxSource,
        row: dict[str, Any],
        now_ts: float,
    ) -> Optional[str]:
        if self._deliver is None:
            raise RuntimeError("canonical importer unavailable")
        ts = float(row.get("ts", now_ts) or now_ts)
        sender = self._truncate(row.get("sender", ""), SENDER_TRUNCATE_CHARS)
        subject = self._truncate(row.get("subject", ""), SUBJECT_TRUNCATE_CHARS)
        payload = {
            "event_type": "inbox_message_seen",
            "source": src.name,
            "kind": src.kind,
            "message_id": self._coerce_id(row.get("id")),
        }
        if sender:
            payload["sender"] = sender
        if subject:
            payload["subject"] = subject
        if row.get("thread_id"):
            payload["thread_id"] = self._coerce_id(row.get("thread_id"))
        if row.get("priority"):
            payload["priority"] = self._coerce_id(row.get("priority"))
        if "unread" in row:
            payload["unread"] = bool(row.get("unread"))
        delivery_id = self._deliver(payload, ts=ts, device_id=self._device_id)
        if not delivery_id:
            raise RuntimeError("canonical import failed")
        return str(delivery_id)

    @staticmethod
    def _truncate(value: Any, limit: int) -> str:
        if value is None:
            return ""
        text = str(value)
        if len(text) <= limit:
            return text
        return text[: limit - 1] + "…"


__all__ = [
    "InboxProcessor",
    "InboxSource",
    "ScanResult",
    "DEFAULT_MAX_EVENTS_PER_SCAN",
    "SUBJECT_TRUNCATE_CHARS",
    "SENDER_TRUNCATE_CHARS",
]
