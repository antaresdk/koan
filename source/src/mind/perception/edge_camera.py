"""Camera edge processor (autonomy phase 10).

Privacy-gated visual perception. When ``enabled=False`` the capture handle is
*never opened*. All visual analysis (motion detection, person presence,
captioning) runs locally; raw frames never leave the host.

Public surface:

* ``CameraProcessor.start()`` / ``stop()`` — manage the capture handle. Safe
  to call when disabled (no-op).
* ``CameraProcessor.process_frame(frame, ts, variance, mean_intensity)`` —
  feed one image frame from the camera backend. The processor:
    1. updates HardwareHealthProbe (fan-in into phase 11);
    2. computes inter-frame motion via `motion_fn(prev, curr)` (returns
       a 0..1 score). When motion crosses ``motion_threshold`` the
       processor emits ``motion_detected``;
    3. when ``person_detector_fn`` is provided and a person becomes
       present/absent across frames, emits ``person_present`` /
       ``person_absent``;
    4. when ``caption_fn`` is provided and motion is significant, emits
       ``frame_caption`` with a local-vision caption (truncated).

Rate-limited: at most one ``motion_detected`` and one ``frame_caption`` per
``min_interval_sec`` (default 2.0). Pure DI: no OpenCV / no vision model
dependency in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from perception.hardware_health import HardwareHealthProbe, Sample
from signal_window import SignalEvent, SignalWindow

# ── Defaults ─────────────────────────────────────────────────────────────

DEFAULT_MOTION_THRESHOLD = 0.15
DEFAULT_MIN_INTERVAL_SEC = 2.0
CAPTION_TRUNCATE_CHARS = 240


# ── Result ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FrameResult:
    motion_score: float
    motion_emitted: bool
    person_changed: bool
    caption_emitted: bool
    emitted_signal_ids: tuple[str, ...]


# ── Processor ────────────────────────────────────────────────────────────


class CameraProcessor:
    """Privacy-gated camera perception."""

    def __init__(
        self,
        *,
        signal_window: SignalWindow,
        motion_fn: Callable[[Any, Any], float],
        enabled: bool = False,
        person_detector_fn: Optional[Callable[[Any], bool]] = None,
        caption_fn: Optional[Callable[[Any], str]] = None,
        health_probe: Optional[HardwareHealthProbe] = None,
        capture_open_fn: Optional[Callable[[], Any]] = None,
        capture_close_fn: Optional[Callable[[Any], None]] = None,
        source_device_id: str = "host",
        motion_threshold: float = DEFAULT_MOTION_THRESHOLD,
        min_interval_sec: float = DEFAULT_MIN_INTERVAL_SEC,
    ) -> None:
        self._sw = signal_window
        self._motion_fn = motion_fn
        self._enabled = bool(enabled)
        self._person_fn = person_detector_fn
        self._caption_fn = caption_fn
        self._probe = health_probe
        self._open_fn = capture_open_fn
        self._close_fn = capture_close_fn
        self._device_id = source_device_id
        self._motion_threshold = float(motion_threshold)
        self._min_interval = float(min_interval_sec)

        self._handle: Any = None
        self._prev_frame: Any = None
        self._last_motion_emit_ts: float = -1e9
        self._last_caption_emit_ts: float = -1e9
        self._last_person_state: Optional[bool] = None

    # ── lifecycle ──

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    @property
    def has_capture_handle(self) -> bool:
        return self._handle is not None

    def start(self) -> None:
        if not self._enabled:
            return
        if self._handle is not None:
            return
        if self._open_fn is None:
            return
        self._handle = self._open_fn()

    def stop(self) -> None:
        if self._handle is None:
            return
        if self._close_fn is not None:
            try:
                self._close_fn(self._handle)
            except Exception:
                pass
        self._handle = None
        self._prev_frame = None
        self._last_person_state = None

    def set_enabled(self, value: bool) -> None:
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
        variance: Optional[float] = None,
        mean_intensity: Optional[float] = None,
    ) -> FrameResult:
        if not self._enabled:
            return FrameResult(0.0, False, False, False, ())

        # Health probe fan-in.
        if self._probe is not None and variance is not None:
            self._probe.probe(
                Sample(
                    modality="camera",
                    ts=ts,
                    variance=variance,
                    mean_intensity=mean_intensity,
                )
            )

        emitted: list[str] = []
        motion_score = 0.0
        motion_emitted = False
        caption_emitted = False
        person_changed = False

        if self._prev_frame is None:
            self._prev_frame = frame
        else:
            try:
                motion_score = float(self._motion_fn(self._prev_frame, frame))
            except Exception:
                motion_score = 0.0
            self._prev_frame = frame

            if (
                motion_score >= self._motion_threshold
                and ts - self._last_motion_emit_ts >= self._min_interval
            ):
                sig = self._emit_motion(ts, motion_score)
                if sig is not None:
                    emitted.append(sig)
                    motion_emitted = True
                    self._last_motion_emit_ts = ts

                if (
                    self._caption_fn is not None
                    and ts - self._last_caption_emit_ts >= self._min_interval
                ):
                    sig2 = self._emit_caption(frame, ts)
                    if sig2 is not None:
                        emitted.append(sig2)
                        caption_emitted = True
                        self._last_caption_emit_ts = ts

        # Person presence transitions (independent of motion).
        if self._person_fn is not None:
            try:
                present = bool(self._person_fn(frame))
            except Exception:
                present = self._last_person_state or False
            if present != self._last_person_state:
                sig = self._emit_person(ts, present)
                if sig is not None:
                    emitted.append(sig)
                    person_changed = True
                self._last_person_state = present

        return FrameResult(
            motion_score=motion_score,
            motion_emitted=motion_emitted,
            person_changed=person_changed,
            caption_emitted=caption_emitted,
            emitted_signal_ids=tuple(emitted),
        )

    # ── emit helpers ──

    def _emit_motion(self, ts: float, score: float) -> Optional[str]:
        try:
            ev = self._sw.write(
                kind="external_signal",
                ts=ts,
                source_device_id=self._device_id,
                payload={
                    "event_type": "motion_detected",
                    "modality": "camera",
                    "score": round(score, 4),
                },
                provenance={"source": "camera_processor"},
            )
        except ValueError:
            return None
        return _signal_id(ev)

    def _emit_caption(self, frame: Any, ts: float) -> Optional[str]:
        if self._caption_fn is None:
            return None
        try:
            raw = self._caption_fn(frame)
        except Exception:
            return None
        if not raw:
            return None
        if len(raw) > CAPTION_TRUNCATE_CHARS:
            raw = raw[: CAPTION_TRUNCATE_CHARS - 1] + "…"
        try:
            ev = self._sw.write(
                kind="external_signal",
                ts=ts,
                source_device_id=self._device_id,
                payload={
                    "event_type": "frame_caption",
                    "modality": "camera",
                    "caption": raw,
                },
                provenance={"source": "camera_processor"},
            )
        except ValueError:
            return None
        return _signal_id(ev)

    def _emit_person(self, ts: float, present: bool) -> Optional[str]:
        try:
            ev = self._sw.write(
                kind="external_signal",
                ts=ts,
                source_device_id=self._device_id,
                payload={
                    "event_type": "person_present" if present else "person_absent",
                    "modality": "camera",
                },
                provenance={"source": "camera_processor"},
            )
        except ValueError:
            return None
        return _signal_id(ev)


def _signal_id(ev: SignalEvent) -> str:
    sid = getattr(ev, "signal_id", None) or getattr(ev, "id", None)
    if sid is not None:
        return str(sid)
    return f"{ev.kind}:{ev.ts}"
