"""multi_speaker_voice processor — AU-1.

Aggregates speaker-tagged speech events into a ``multi_speaker_voice``
signal:

    payload = {
        "speaker_count": int,          # distinct speaker_ids in lookback
        "dominant_speaker": str,       # speaker with most voiced sec
        "speakers": list[dict],        # [{speaker_id, voiced_sec, segments}]
        "lookback_sec": float,
    }

Source events: ``external_signal`` with payload
``event_type=speech_segment_ended`` carrying ``speaker_id`` and
``duration_sec`` (set by upstream diarization). Events without a
``speaker_id`` are tagged as ``"unknown"``. If no events are present,
``speaker_count == 0`` and ``dominant_speaker == ""``.
"""
from __future__ import annotations

from typing import Any, Optional

from signal_window import SignalEvent, SignalWindow


MULTI_SPEAKER_KIND = "multi_speaker_voice"


class MultiSpeakerVoiceProcessor:
    def __init__(self, *, source_device_id: str = "host",
                 lookback_sec: float = 60.0) -> None:
        self._device_id = source_device_id
        self._lookback_sec = float(max(1.0, lookback_sec))

    def tick(self, window: SignalWindow, *,
             now: float) -> Optional[SignalEvent]:
        t_from = now - self._lookback_sec
        events = window.range(t_from, now)

        per_speaker: dict[str, dict[str, Any]] = {}
        for ev in events:
            if ev.kind != "external_signal":
                continue
            payload = ev.payload or {}
            if str(payload.get("event_type") or "") != "speech_segment_ended":
                continue
            speaker = str(payload.get("speaker_id") or "unknown")
            duration = float(payload.get("duration_sec") or 0.0)
            slot = per_speaker.setdefault(
                speaker, {"speaker_id": speaker, "voiced_sec": 0.0,
                          "segments": 0})
            slot["voiced_sec"] = float(slot["voiced_sec"]) + max(0.0, duration)
            slot["segments"] = int(slot["segments"]) + 1

        speakers = sorted(
            (
                {
                    "speaker_id": v["speaker_id"],
                    "voiced_sec": round(float(v["voiced_sec"]), 3),
                    "segments": int(v["segments"]),
                }
                for v in per_speaker.values()
            ),
            key=lambda s: (s["voiced_sec"], s["segments"]),
            reverse=True,
        )
        dominant = speakers[0]["speaker_id"] if speakers else ""

        payload_out: dict[str, Any] = {
            "speaker_count": len(speakers),
            "dominant_speaker": dominant,
            "speakers": speakers,
            "lookback_sec": self._lookback_sec,
        }
        try:
            return window.write(
                kind=MULTI_SPEAKER_KIND,
                ts=now,
                source_device_id=self._device_id,
                payload=payload_out,
                provenance={"source": "multi_speaker_voice_processor"},
            )
        except ValueError:
            return None


__all__ = ["MultiSpeakerVoiceProcessor", "MULTI_SPEAKER_KIND"]
