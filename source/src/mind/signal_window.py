"""Short-lived in-memory signal window for autonomy phase 1.

The signal window stores a compact, recent stream of raw events so later
compressors can do local credit assignment without persisting the whole stream
into long-lived entities.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Callable, Iterable, Optional

WINDOW_DURATION_SEC = 600
WINDOW_MAX_EVENTS = 50_000
DEFAULT_PIN_RADIUS_SEC = 120
MAX_SESSION_RETAIN_MIN = 60

_SENSITIVE_FIELD_TYPES = {"password", "secret", "pin"}
_SENSITIVE_VALUE_FIELDS = {
    "value", "text", "content", "characters", "character", "char", "length",
}
_CLIPBOARD_EVENT_TYPES = {"clipboard_changed"}
_DEFAULT_KIND_PRIORITY = {
    "runtime_action": 0,
    "mouse_event": 1,
    "key_event": 2,
    "user_action": 3,
    "external_signal": 4,
    "system_event": 5,
}


@dataclass(frozen=True, slots=True)
class SignalEvent:
    signal_id: str
    kind: str
    ts: float
    source_device_id: str
    payload: dict[str, object] = field(default_factory=dict)
    provenance: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PinWindow:
    pin_id: str
    start_ts: float
    end_ts: float
    reason: str = ""


@dataclass(frozen=True, slots=True)
class CompressionSummary:
    reason: str
    dropped_count: int
    first_ts: float
    last_ts: float
    kinds: tuple[str, ...]


class SignalWindow:
    """In-memory ring buffer for recent raw events.

    The class is intentionally standalone in phase 1. Event admission is
    controlled through an injected allow-list policy instead of binding to a
    concrete runtime config API that does not exist yet.
    """

    def __init__(
        self,
        *,
        window_duration_sec: int = WINDOW_DURATION_SEC,
        max_events: int = WINDOW_MAX_EVENTS,
        allowed_kinds: Optional[Iterable[str]] = None,
        allow_kind: Optional[Callable[[str], bool]] = None,
        dump_dir: str | Path | None = None,
        dump_enabled: bool = False,
    ):
        self.window_duration_sec = window_duration_sec
        self.max_events = max_events
        self._allowed_kinds = set(allowed_kinds) if allowed_kinds is not None else None
        self._allow_kind = allow_kind
        self._events: list[SignalEvent] = []
        self._pins: dict[str, PinWindow] = {}
        self._next_id = 0
        self.emergency_compressions: list[CompressionSummary] = []
        self.dump_enabled = dump_enabled
        self.dump_dir = Path(dump_dir) if dump_dir is not None else None
        self._listeners: list[Callable[[SignalEvent], None]] = []

    def add_listener(
        self, listener: Callable[[SignalEvent], None]
    ) -> Callable[[], None]:
        """Register a callable invoked after every successful write.

        Listener receives the SignalEvent. Exceptions are swallowed so a
        misbehaving subscriber never breaks producers. Returns a detach
        callable that removes the listener.
        """
        if listener is None or not callable(listener):
            return lambda: None
        self._listeners.append(listener)

        def _detach() -> None:
            try:
                self._listeners.remove(listener)
            except ValueError:
                pass

        return _detach

    @property
    def listener_count(self) -> int:
        return len(self._listeners)

    @property
    def events(self) -> list[SignalEvent]:
        return list(self._events)

    @property
    def pin_count(self) -> int:
        return len(self._pins)

    def write(
        self,
        kind: str,
        ts: float,
        source_device_id: str,
        payload: Optional[dict[str, object]] = None,
        provenance: Optional[dict[str, object]] = None,
    ) -> SignalEvent:
        if not self._is_kind_allowed(kind):
            raise ValueError(f"Signal kind '{kind}' is not allowed by current policy")

        event = SignalEvent(
            signal_id=f"sig_{self._next_id}",
            kind=kind,
            ts=float(ts),
            source_device_id=source_device_id,
            payload=self._sanitize_payload(kind, payload or {}),
            provenance=dict(provenance or {}),
        )
        self._next_id += 1
        self._insert_event(event)
        self._write_dump(event)
        self._prune(event.ts)
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception:
                pass
        return event

    def range(self, t_from: float, t_to: float) -> list[SignalEvent]:
        return [event for event in self._events if t_from <= event.ts <= t_to]

    def find_cause(
        self,
        ts_effect: float,
        *,
        lookback_sec: int = 2,
        lookahead_sec: int = 30,
    ) -> SignalEvent | None:
        candidates = self.range(ts_effect - lookback_sec, ts_effect + lookahead_sec)
        if not candidates:
            return None

        def rank(event: SignalEvent) -> tuple[int, int, float, float]:
            direction_rank = 0 if event.ts <= ts_effect else 1
            kind_rank = _DEFAULT_KIND_PRIORITY.get(event.kind, 99)
            delta = abs(ts_effect - event.ts)
            tie_breaker = -event.ts if event.ts <= ts_effect else event.ts
            return (direction_rank, kind_rank, delta, tie_breaker)

        return min(candidates, key=rank)

    def pin(self, ts_center: float, *, radius_sec: int = DEFAULT_PIN_RADIUS_SEC,
            reason: str = "") -> str:
        pin_id = f"pin_{len(self._pins)}"
        self._pins[pin_id] = PinWindow(
            pin_id=pin_id,
            start_ts=float(ts_center) - radius_sec,
            end_ts=float(ts_center) + radius_sec,
            reason=reason,
        )
        return pin_id

    def unpin(self, pin_id: str) -> None:
        self._pins.pop(pin_id, None)

    def pin_around_blocker(self, ts_center: float, *, radius_sec: int = DEFAULT_PIN_RADIUS_SEC) -> str:
        return self.pin(ts_center, radius_sec=radius_sec, reason="blocker")

    def _insert_event(self, event: SignalEvent) -> None:
        if not self._events or event.ts >= self._events[-1].ts:
            self._events.append(event)
            return

        idx = bisect_right([existing.ts for existing in self._events], event.ts)
        self._events.insert(idx, event)

    def _prune(self, latest_ts: float) -> None:
        expiry_ts = latest_ts - self.window_duration_sec
        self._events = [
            event for event in self._events
            if event.ts >= expiry_ts or self._is_pinned(event)
        ]
        self._drop_overflow_if_needed()

    def _drop_overflow_if_needed(self) -> None:
        overflow = len(self._events) - self.max_events
        if overflow <= 0:
            return

        droppable = [event for event in self._events if not self._is_pinned(event)]
        if not droppable:
            return

        to_drop = droppable[:overflow]
        self.emergency_compressions.append(
            CompressionSummary(
                reason="overflow",
                dropped_count=len(to_drop),
                first_ts=to_drop[0].ts,
                last_ts=to_drop[-1].ts,
                kinds=tuple(sorted({event.kind for event in to_drop})),
            )
        )
        drop_ids = {event.signal_id for event in to_drop}
        self._events = [event for event in self._events if event.signal_id not in drop_ids]

    def _is_pinned(self, event: SignalEvent) -> bool:
        return any(pin.start_ts <= event.ts <= pin.end_ts for pin in self._pins.values())

    def _is_kind_allowed(self, kind: str) -> bool:
        if self._allow_kind is not None:
            return bool(self._allow_kind(kind))
        if self._allowed_kinds is None:
            return True
        return kind in self._allowed_kinds

    def _sanitize_payload(self, kind: str, payload: dict[str, object]) -> dict[str, object]:
        sanitized = dict(payload)
        field_type = str(sanitized.get("field_type") or sanitized.get("input_type") or "").lower()
        if kind == "key_event" and field_type in _SENSITIVE_FIELD_TYPES:
            for key in _SENSITIVE_VALUE_FIELDS:
                sanitized.pop(key, None)
            sanitized["redacted"] = True
            sanitized.setdefault("field_type", field_type)

        event_type = str(sanitized.get("event_type") or "")
        if event_type in _CLIPBOARD_EVENT_TYPES:
            value = sanitized.get("value")
            content = sanitized.get("content")
            text = value if isinstance(value, str) else content if isinstance(content, str) else None
            if text is not None:
                sanitized["length"] = len(text)
            for key in ("value", "content", "text"):
                sanitized.pop(key, None)
            sanitized["redacted"] = True

        return sanitized

    def _write_dump(self, event: SignalEvent) -> None:
        if not self.dump_enabled or self.dump_dir is None:
            return
        self.dump_dir.mkdir(parents=True, exist_ok=True)
        dump_path = self.dump_dir / "signal_window.jsonl"
        with dump_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(event), ensure_ascii=False) + "\n")


__all__ = [
    "CompressionSummary",
    "DEFAULT_PIN_RADIUS_SEC",
    "MAX_SESSION_RETAIN_MIN",
    "PinWindow",
    "SignalEvent",
    "SignalWindow",
    "WINDOW_DURATION_SEC",
    "WINDOW_MAX_EVENTS",
]