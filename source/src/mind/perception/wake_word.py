"""Wake-word composition router (autonomy phase 13).

Composes three independent wake sources into a single ``wake_event`` stream:

1. **PC microphone** — local wake-word / VAD detector on the host.
2. **Phone microphone via Relay** — satellite-side wake-word arrives as a
   remote signal already classified by the phone agent.
3. **Keyboard PTT** — explicit user button press, always trusted.

Why composition. A single PC microphone can silently fail (privacy shutter,
hardware mute, OS-level toggle, application capturing the device, see
``hardware_health.py``). When the PC mic is in any non-``healthy`` state the
router still accepts phone-side wakes and PTT presses. PTT additionally drives
a health probe of the PC mic so the user can recover the channel manually.

Pure DI: no audio capture, no Relay client. Callers feed ready-to-use
detection samples; the router decides what becomes a unified ``wake_event``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from .hardware_health import (
    HardwareHealthProbe,
    Sample,
    STATE_HEALTHY,
)

WakeSource = Literal["pc_mic", "phone_mic", "ptt"]

# How long PC mic must have been healthy to suppress phone fallback. The
# router never *blocks* phone wakes outright — it only annotates them as
# redundant when the PC mic looks fine. Callers can use the ``reason`` field
# to deduplicate.
PC_HEALTHY_FALLBACK_GUARD_SEC = 30.0


@dataclass(frozen=True)
class WakeResult:
    accepted: bool
    source: WakeSource
    signal_id: Optional[str]
    reason: str  # "pc_healthy" | "pc_unhealthy_fallback" | "ptt_manual" |
    # "redundant_pc_healthy" | "low_confidence"


class WakeWordRouter:
    """Routes wake events from PC mic, phone mic, and PTT to signal_window."""

    def __init__(
        self,
        *,
        signal_window,
        health_probe: Optional[HardwareHealthProbe] = None,
        host_device_id: str = "host",
        min_confidence: float = 0.55,
    ) -> None:
        self._sw = signal_window
        self._health = health_probe
        self._host_id = host_device_id
        self._min_confidence = min_confidence

    # ── primary entry points ──

    def on_pc_mic_wake(
        self,
        *,
        ts: float,
        confidence: float,
        sample: Optional[Sample] = None,
    ) -> WakeResult:
        # PTT bypasses the confidence gate; PC wake-word detector does not.
        if confidence < self._min_confidence:
            return WakeResult(
                accepted=False, source="pc_mic", signal_id=None,
                reason="low_confidence",
            )
        # Opportunistic health update if a sample was provided alongside.
        if self._health is not None and sample is not None:
            self._health.probe(sample)
        sid = self._emit(
            source="pc_mic", ts=ts, device_id=self._host_id,
            payload={"confidence": confidence}, reason="pc_healthy",
        )
        return WakeResult(
            accepted=True, source="pc_mic", signal_id=sid, reason="pc_healthy",
        )

    def on_phone_mic_wake(
        self,
        *,
        ts: float,
        confidence: float,
        device_id: str,
    ) -> WakeResult:
        if confidence < self._min_confidence:
            return WakeResult(
                accepted=False, source="phone_mic", signal_id=None,
                reason="low_confidence",
            )
        # Always accept; tag intent based on whether PC mic looks healthy.
        pc_healthy = self._pc_mic_healthy()
        reason = "redundant_pc_healthy" if pc_healthy else "pc_unhealthy_fallback"
        sid = self._emit(
            source="phone_mic", ts=ts, device_id=device_id,
            payload={"confidence": confidence}, reason=reason,
        )
        return WakeResult(
            accepted=True, source="phone_mic", signal_id=sid, reason=reason,
        )

    def on_ptt_pressed(
        self,
        *,
        ts: float,
        sample: Optional[Sample] = None,
        device_id: Optional[str] = None,
    ) -> WakeResult:
        # PTT always triggers; if a probe sample was provided, also drive a
        # health-probe so silent PC mic gets re-evaluated immediately.
        if self._health is not None and sample is not None:
            self._health.probe(sample)
        sid = self._emit(
            source="ptt", ts=ts, device_id=device_id or self._host_id,
            payload={"manual": True}, reason="ptt_manual",
        )
        return WakeResult(
            accepted=True, source="ptt", signal_id=sid, reason="ptt_manual",
        )

    # ── helpers ──

    def _pc_mic_healthy(self) -> bool:
        if self._health is None:
            return True  # No probe wired → trust PC mic.
        return self._health.state_of("microphone") == STATE_HEALTHY

    def _emit(
        self,
        *,
        source: WakeSource,
        ts: float,
        device_id: str,
        payload: dict,
        reason: str,
    ) -> Optional[str]:
        if self._sw is None:
            return None
        full_payload = {
            "event_type": "wake_word",
            "source": source,
            "reason": reason,
        }
        full_payload.update(payload)
        try:
            ev = self._sw.write(
                kind="external_signal",
                ts=ts,
                source_device_id=device_id,
                payload=full_payload,
                provenance={"source": "wake_word_router"},
            )
            return getattr(ev, "signal_id", None)
        except Exception:
            return None


__all__ = [
    "WakeWordRouter",
    "WakeResult",
    "WakeSource",
    "PC_HEALTHY_FALLBACK_GUARD_SEC",
]
