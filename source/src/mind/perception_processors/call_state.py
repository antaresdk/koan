"""call_state processor — AU-1.

Detects whether the user is currently in a phone or video call by looking
at recent signals:

* ``external_signal{event_type="call_started"|"call_ended"}`` — explicit
  hints from a call/phone integration.
* ``user_action`` events with ``app=zoom|teams|meet|skype|telegram|...``
  in the foreground (see ``_CALL_APPS``) — heuristic fallback.
* multi-speaker speech in the same lookback (≥ 2 speakers AND
  ``speech_density >= 0.2``) — implicit hint.

Emits a ``call_state`` signal:

    payload = {
        "in_call": bool,
        "confidence": float,        # 0.0..1.0
        "reasons": list[str],       # which heuristics fired
        "lookback_sec": float,
    }
"""
from __future__ import annotations

from typing import Any, Optional

from signal_window import SignalEvent, SignalWindow


CALL_STATE_KIND = "call_state"

# Foreground apps that are strong call indicators.
_CALL_APPS = frozenset({
    "zoom", "teams", "meet", "google meet", "google_meet",
    "skype", "discord", "slack",
    "telegram", "whatsapp", "viber", "facetime",
    "webex", "jitsi", "msteams",
})


class CallStateProcessor:
    def __init__(self, *, source_device_id: str = "host",
                 lookback_sec: float = 60.0,
                 min_density_for_call: float = 0.2) -> None:
        self._device_id = source_device_id
        self._lookback_sec = float(max(1.0, lookback_sec))
        self._min_density = float(min_density_for_call)

    def tick(self, window: SignalWindow, *,
             now: float) -> Optional[SignalEvent]:
        t_from = now - self._lookback_sec
        events = window.range(t_from, now)

        call_started_ts = 0.0
        call_ended_ts = 0.0
        call_app_seen = False
        call_app_name = ""
        speakers: set[str] = set()
        total_voiced = 0.0
        active_start = 0.0
        active = False

        for ev in events:
            kind = ev.kind
            payload = ev.payload or {}
            etype = str(payload.get("event_type") or "")

            if kind == "external_signal":
                if etype == "call_started":
                    call_started_ts = max(call_started_ts, ev.ts)
                elif etype == "call_ended":
                    call_ended_ts = max(call_ended_ts, ev.ts)
                elif etype == "speech_segment_started":
                    active = True
                    active_start = ev.ts
                elif etype == "speech_segment_ended":
                    duration = float(payload.get("duration_sec") or 0.0)
                    total_voiced += max(0.0, duration)
                    speaker = str(payload.get("speaker_id") or "")
                    if speaker:
                        speakers.add(speaker)
                    active = False
                    active_start = 0.0

            elif kind == "user_action":
                app = str(payload.get("app") or payload.get("application")
                          or "").strip().lower()
                if app and (app in _CALL_APPS
                            or any(token in app for token in _CALL_APPS)):
                    call_app_seen = True
                    call_app_name = app

        if active and active_start > 0.0:
            total_voiced += max(0.0, now - active_start)

        density = (total_voiced / self._lookback_sec
                   if self._lookback_sec else 0.0)

        reasons: list[str] = []
        confidence = 0.0
        in_call = False

        if call_started_ts > call_ended_ts:
            reasons.append("explicit_call_started")
            confidence = max(confidence, 0.95)
            in_call = True

        if call_app_seen:
            reasons.append(f"foreground_app:{call_app_name}")
            confidence = max(confidence, 0.7)
            in_call = True

        if len(speakers) >= 2 and density >= self._min_density:
            reasons.append("multi_speaker_density")
            confidence = max(confidence, 0.5)
            if not in_call:
                in_call = True

        # Recent explicit end overrides any heuristic in the same window.
        if call_ended_ts > 0.0 and call_ended_ts >= call_started_ts:
            in_call = False
            confidence = 0.0
            reasons = ["explicit_call_ended"]

        payload_out: dict[str, Any] = {
            "in_call": bool(in_call),
            "confidence": round(confidence, 3),
            "reasons": reasons,
            "lookback_sec": self._lookback_sec,
        }
        try:
            return window.write(
                kind=CALL_STATE_KIND,
                ts=now,
                source_device_id=self._device_id,
                payload=payload_out,
                provenance={"source": "call_state_processor"},
            )
        except ValueError:
            return None


__all__ = ["CallStateProcessor", "CALL_STATE_KIND"]
