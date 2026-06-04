"""voice_activity processor — AU-1.

Consumes upstream ``external_signal`` events of type
``speech_segment_started`` / ``speech_segment_ended`` (e.g. emitted by
``perception.edge_audio.MicProcessor``) and produces a periodic
``voice_activity`` aggregate signal:

    payload = {
        "speaking_now": bool,        # active segment overlaps `now`
        "speech_density": float,     # voiced fraction of the lookback window
        "segment_count": int,        # ended segments inside lookback
        "total_speech_sec": float,   # cumulative voiced time
        "lookback_sec": float,
    }

Pure: no I/O outside ``signal_window``. ``tick`` returns the emitted
``SignalEvent`` (or ``None`` when the kind is not allowed by policy).
"""
from __future__ import annotations

from typing import Any, Optional

from signal_window import SignalEvent, SignalWindow


VOICE_ACTIVITY_KIND = "voice_activity"


class VoiceActivityProcessor:
    """Aggregates speech-segment signals into a single voice_activity tick."""

    def __init__(self, *, source_device_id: str = "host",
                 lookback_sec: float = 30.0) -> None:
        self._device_id = source_device_id
        self._lookback_sec = float(max(1.0, lookback_sec))

    def tick(self, window: SignalWindow, *,
             now: float) -> Optional[SignalEvent]:
        """Emit one ``voice_activity`` signal summarising recent speech."""
        t_from = now - self._lookback_sec
        events = window.range(t_from, now)

        active = False
        active_start: float = 0.0
        ended_count = 0
        total_voiced = 0.0

        for ev in events:
            if ev.kind != "external_signal":
                continue
            payload = ev.payload or {}
            etype = str(payload.get("event_type") or "")
            if etype == "speech_segment_started":
                active = True
                active_start = ev.ts
            elif etype == "speech_segment_ended":
                ended_count += 1
                duration = float(payload.get("duration_sec") or 0.0)
                total_voiced += duration
                active = False
                active_start = 0.0

        if active and active_start > 0.0:
            total_voiced += max(0.0, now - active_start)

        density = total_voiced / self._lookback_sec if self._lookback_sec else 0.0
        density = max(0.0, min(1.0, density))

        payload: dict[str, Any] = {
            "speaking_now": bool(active),
            "speech_density": round(density, 4),
            "segment_count": int(ended_count),
            "total_speech_sec": round(total_voiced, 3),
            "lookback_sec": self._lookback_sec,
        }
        try:
            return window.write(
                kind=VOICE_ACTIVITY_KIND,
                ts=now,
                source_device_id=self._device_id,
                payload=payload,
                provenance={"source": "voice_activity_processor"},
            )
        except ValueError:
            return None


__all__ = ["VoiceActivityProcessor", "VOICE_ACTIVITY_KIND"]
