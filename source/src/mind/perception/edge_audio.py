"""Microphone edge processor (autonomy phase 10).

Privacy-gated audio perception. When ``enabled=False`` the capture handle is
*never opened* — `capture_open_fn` is not called and `process_sample` is a
no-op. All audio analysis (VAD, STT) runs **locally**; raw frames never leave
the host.

Public surface:

* ``MicProcessor.start()`` / ``stop()`` — manage the capture handle. Safe to
  call when disabled (no-op).
* ``MicProcessor.process_frame(frame, ts, rms_db, spectral_entropy)`` — feed
  one captured frame from the audio backend. The processor:
    1. updates HardwareHealthProbe (fan-in into phase 11);
    2. runs VAD (`vad_fn(frame)` returning bool); when speech is detected
       and `stt_fn` is provided, transcribes locally and emits
       ``external_signal{event_type="speech_detected", transcript?}``;
    3. when speech ends, emits ``speech_segment_ended`` with duration.

The module is pure DI: no audio backend dependency, no STT model. Caller
wires `vad_fn` (e.g. webrtcvad), `stt_fn` (e.g. whisper.cpp / vosk),
`capture_open_fn` / `capture_close_fn` (e.g. PyAudio / sounddevice).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from perception.hardware_health import HardwareHealthProbe, Sample
from domain_services import DeliveryMeta, SpeechActivitySnapshot

# ── Defaults ─────────────────────────────────────────────────────────────

# Min consecutive VAD-positive frames before opening a speech segment.
DEFAULT_MIN_VOICED_FRAMES = 3
# Max consecutive VAD-negative frames before closing a speech segment.
DEFAULT_MAX_SILENCE_FRAMES = 8
# Hard cap on transcript length stored in payload (truncated with `…`).
TRANSCRIPT_TRUNCATE_CHARS = 400
# Hard cap on segment duration before forced flush (avoid endless segments).
MAX_SEGMENT_DURATION_SEC = 30.0


# ── Result + state ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class FrameResult:
    is_voiced: bool
    segment_started: bool
    segment_ended: bool
    emitted_signal_ids: tuple[str, ...]


@dataclass
class _SegmentState:
    started_ts: float = 0.0
    voiced_frames: int = 0
    silence_frames: int = 0
    pending_voiced: int = 0
    open: bool = False
    transcript_chunks: list[str] = field(default_factory=list)


# ── Processor ────────────────────────────────────────────────────────────


class MicProcessor:
    """Privacy-gated microphone perception."""

    def __init__(
        self,
        *,
        on_speech_state,
        on_transcript=None,
        vad_fn: Callable[[Any], bool],
        enabled: bool = False,
        stt_fn: Optional[Callable[[list[Any]], str]] = None,
        health_probe: Optional[HardwareHealthProbe] = None,
        capture_open_fn: Optional[Callable[[], Any]] = None,
        capture_close_fn: Optional[Callable[[Any], None]] = None,
        source_device_id: str = "host",
        min_voiced_frames: int = DEFAULT_MIN_VOICED_FRAMES,
        max_silence_frames: int = DEFAULT_MAX_SILENCE_FRAMES,
    ) -> None:
        self._on_speech_state = on_speech_state
        self._on_transcript = on_transcript
        self._vad_fn = vad_fn
        self._enabled = bool(enabled)
        self._stt_fn = stt_fn
        self._probe = health_probe
        self._open_fn = capture_open_fn
        self._close_fn = capture_close_fn
        self._device_id = source_device_id
        self._min_voiced = max(1, int(min_voiced_frames))
        self._max_silence = max(1, int(max_silence_frames))

        self._handle: Any = None
        self._seg = _SegmentState()
        self._segment_frames: list[Any] = []

    # ── lifecycle ──

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    @property
    def has_capture_handle(self) -> bool:
        return self._handle is not None

    def start(self) -> None:
        """Open the capture handle if enabled. No-op when disabled."""
        if not self._enabled:
            return
        if self._handle is not None:
            return
        if self._open_fn is None:
            return
        self._handle = self._open_fn()

    def stop(self) -> None:
        try:
            if self._seg.open:
                import time
                self._emit_speech_ended(time.time())
        finally:
            if self._handle is not None:
                try:
                    if self._close_fn is not None:
                        self._close_fn(self._handle)
                finally:
                    self._handle = None

    def set_enabled(self, value: bool) -> None:
        """Toggle privacy gate at runtime. Closes handle when going off."""
        if value == self._enabled:
            return
        self._enabled = bool(value)
        if not self._enabled:
            self.stop()

    # ── frame ingestion ──

    def process_frame(
        self,
        frame: Any,
        *,
        ts: float,
        rms_db: Optional[float] = None,
        spectral_entropy: Optional[float] = None,
    ) -> FrameResult:
        if not self._enabled:
            return FrameResult(False, False, False, ())

        # Health probe fan-in.
        if self._probe is not None and (rms_db is not None or spectral_entropy is not None):
            self._probe.probe(
                Sample(
                    modality="microphone",
                    ts=ts,
                    rms_db=rms_db,
                    spectral_entropy=spectral_entropy,
                )
            )

        is_voiced = bool(self._vad_fn(frame))
        seg_started = False
        seg_ended = False
        emitted: list[str] = []

        if is_voiced:
            self._seg.silence_frames = 0
            if not self._seg.open:
                self._seg.pending_voiced += 1
                if self._seg.pending_voiced >= self._min_voiced:
                    self._seg.open = True
                    self._seg.started_ts = ts
                    self._seg.voiced_frames = self._seg.pending_voiced
                    self._seg.pending_voiced = 0
                    seg_started = True
                    self._segment_frames = [frame]
                    sig = self._emit_speech_started(ts)
                    if sig is not None:
                        emitted.append(sig)
            else:
                self._seg.voiced_frames += 1
                self._segment_frames.append(frame)
                if ts - self._seg.started_ts >= MAX_SEGMENT_DURATION_SEC or len(self._segment_frames) >= 4096:
                    emitted.append(self._emit_speech_ended(ts))
                    seg_ended = True
        else:
            self._seg.pending_voiced = 0
            if self._seg.open:
                self._seg.silence_frames += 1
                self._segment_frames.append(frame)
                duration = ts - self._seg.started_ts
                if (
                    self._seg.silence_frames >= self._max_silence
                    or duration >= MAX_SEGMENT_DURATION_SEC
                ):
                    sig = self._emit_speech_ended(ts)
                    if sig is not None:
                        emitted.append(sig)
                    seg_ended = True

        return FrameResult(
            is_voiced=is_voiced,
            segment_started=seg_started,
            segment_ended=seg_ended,
            emitted_signal_ids=tuple(emitted),
        )

    # ── emit helpers ──

    def _emit_speech_started(self, ts: float) -> Optional[str]:
        return self._deliver_speech(ts, active=True, density=1.0)

    def _deliver_speech(self, ts, *, active, density):
        message_id = f"speech:{self._device_id}:{ts}:{int(active)}"
        value = SpeechActivitySnapshot(DeliveryMeta(message_id, self._device_id, ts, ts),
            active, density, 1 if density else 0, "unknown" if density else "", ts + 30)
        result = self._on_speech_state(value)
        if result is False or getattr(result, "status", "accepted") not in {"accepted", "duplicate"}:
            raise RuntimeError("speech delivery unavailable")
        return message_id

    def _emit_speech_ended(self, ts: float) -> Optional[str]:
        duration = max(0.0, ts - self._seg.started_ts)
        if self._stt_fn is not None and self._segment_frames:
            transcript = self._stt_fn(list(self._segment_frames))
            if transcript:
                if self._on_transcript is None:
                    raise RuntimeError("transcript canonical importer unavailable")
                # Standalone recognition pipeline owns evidence/comparison/durable import.
                result = self._on_transcript((transcript if len(transcript) <= TRANSCRIPT_TRUNCATE_CHARS else transcript[:TRANSCRIPT_TRUNCATE_CHARS - 1] + "…"),
                    started_at=self._seg.started_ts, ended_at=ts, device_id=self._device_id)
                if not result:
                    raise RuntimeError("transcript canonical import failed")
        message_id = self._deliver_speech(ts, active=False, density=min(1.0, duration / 30))
        self._seg = _SegmentState()
        self._segment_frames = []
        return message_id
