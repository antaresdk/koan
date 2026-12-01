"""Calendar perception processor (autonomy phase 9, slice 4).

Polls a calendar provider via DI and emits ``external_signal`` events for:

* ``calendar_event_added``    — first time this event id is seen
* ``calendar_event_imminent`` — once when the event start is within the
                                imminent window (default 10 minutes)
* ``calendar_event_started``  — once when ``now >= start_ts``
* ``calendar_event_changed``  — when start/title/location of a known event
                                changes between scans

Pure DI: no HTTP, no calendar SDK. ``fetch_fn`` returns the upcoming events
that the caller already loaded from Google/Outlook/CalDAV.

Each row should provide: ``id``, ``start_ts`` (epoch sec), and any of
``end_ts``, ``title``, ``location``, ``calendar``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

DEFAULT_IMMINENT_WINDOW_SEC = 600  # 10 minutes
TITLE_TRUNCATE_CHARS = 200
LOCATION_TRUNCATE_CHARS = 200


@dataclass
class _CalEventState:
    start_ts: float
    title: str = ""
    location: str = ""
    imminent_emitted: bool = False
    started_emitted: bool = False


@dataclass(frozen=True)
class CalendarScanResult:
    is_baseline: bool
    added: int
    changed: int
    imminent: int
    started: int
    fetch_failed: bool = False
    emitted_signal_ids: list[str] = field(default_factory=list)


class CalendarProcessor:
    """Tracks upcoming calendar events and emits transition signals."""

    def __init__(
        self,
        *,
        on_calendar_event,
        fetch_fn: Callable[[], Iterable[dict[str, Any]]],
        imminent_window_sec: float = DEFAULT_IMMINENT_WINDOW_SEC,
        source_device_id: str = "host",
    ) -> None:
        self._deliver = on_calendar_event
        self._fetch_fn = fetch_fn
        self._imminent_window = float(imminent_window_sec)
        self._device_id = source_device_id
        self._state: dict[str, _CalEventState] = {}
        self._baseline_done = False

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

    def _scan_once(self, *, now_ts: float) -> CalendarScanResult:
        try:
            rows = list(self._fetch_fn() or [])
        except Exception:
            return CalendarScanResult(
                is_baseline=not self._baseline_done,
                added=0, changed=0, imminent=0, started=0,
                fetch_failed=True,
            )

        is_baseline = not self._baseline_done
        emitted: list[str] = []
        added = changed = imminent = started = 0
        seen_ids: set[str] = set()

        for row in rows:
            ev_id = self._coerce_id(row.get("id"))
            if not ev_id:
                continue
            try:
                start_ts = float(row.get("start_ts", 0.0))
            except (TypeError, ValueError):
                continue
            seen_ids.add(ev_id)
            title = self._truncate(row.get("title", ""), TITLE_TRUNCATE_CHARS)
            location = self._truncate(row.get("location", ""), LOCATION_TRUNCATE_CHARS)

            cur = self._state.get(ev_id)
            if cur is None:
                self._state[ev_id] = _CalEventState(
                    start_ts=start_ts, title=title, location=location,
                )
                if not is_baseline:
                    sid = self._emit(
                        event_type="calendar_event_added",
                        ts=now_ts, ev_id=ev_id, row=row,
                        title=title, location=location, start_ts=start_ts,
                    )
                    if sid:
                        emitted.append(sid)
                    added += 1
            else:
                # Detect change: start_ts shift, title or location edit.
                drift = abs(cur.start_ts - start_ts) > 1.0
                if drift or cur.title != title or cur.location != location:
                    cur.start_ts = start_ts
                    cur.title = title
                    cur.location = location
                    # Reset imminent/started flags when start_ts moves.
                    if drift:
                        cur.imminent_emitted = False
                        cur.started_emitted = False
                    if not is_baseline:
                        sid = self._emit(
                            event_type="calendar_event_changed",
                            ts=now_ts, ev_id=ev_id, row=row,
                            title=title, location=location, start_ts=start_ts,
                        )
                        if sid:
                            emitted.append(sid)
                        changed += 1

        # Per-event imminent / started transitions.
        for ev_id, state in list(self._state.items()):
            if ev_id not in seen_ids:
                # Event removed from upstream — drop tracking, no signal.
                continue
            until_start = state.start_ts - now_ts

            if (
                not state.started_emitted
                and now_ts >= state.start_ts
            ):
                if not is_baseline:
                    sid = self._emit(
                        event_type="calendar_event_started",
                        ts=now_ts, ev_id=ev_id, row={},
                        title=state.title, location=state.location,
                        start_ts=state.start_ts,
                    )
                    if sid:
                        emitted.append(sid)
                    started += 1
                state.started_emitted = True
                # Started implies imminent already passed.
                state.imminent_emitted = True
                continue

            if (
                not state.imminent_emitted
                and 0.0 <= until_start <= self._imminent_window
            ):
                if not is_baseline:
                    sid = self._emit(
                        event_type="calendar_event_imminent",
                        ts=now_ts, ev_id=ev_id, row={},
                        title=state.title, location=state.location,
                        start_ts=state.start_ts,
                    )
                    if sid:
                        emitted.append(sid)
                    imminent += 1
                state.imminent_emitted = True

        if is_baseline:
            self._baseline_done = True
            # Drop stale flags so first non-baseline scan can fire imminent
            # for events whose start window already overlaps now_ts.
            for state in self._state.values():
                if now_ts >= state.start_ts:
                    state.started_emitted = True
                    state.imminent_emitted = True

        return CalendarScanResult(
            is_baseline=is_baseline,
            added=added, changed=changed,
            imminent=imminent, started=started,
            fetch_failed=False,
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
        event_type: str,
        ts: float,
        ev_id: str,
        row: dict[str, Any],
        title: str,
        location: str,
        start_ts: float,
    ) -> Optional[str]:
        if self._deliver is None:
            raise RuntimeError("canonical importer unavailable")
        payload: dict[str, Any] = {
            "event_type": event_type,
            "calendar_event_id": ev_id,
            "start_ts": start_ts,
        }
        if title:
            payload["title"] = title
        if location:
            payload["location"] = location
        if row.get("calendar"):
            payload["calendar"] = self._truncate(row["calendar"], 80)
        if row.get("end_ts") is not None:
            try:
                payload["end_ts"] = float(row["end_ts"])
            except (TypeError, ValueError):
                pass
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
    "CalendarProcessor",
    "CalendarScanResult",
    "DEFAULT_IMMINENT_WINDOW_SEC",
    "TITLE_TRUNCATE_CHARS",
    "LOCATION_TRUNCATE_CHARS",
]
