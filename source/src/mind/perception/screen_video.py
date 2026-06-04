"""Screen-video perception processor (autonomy phase 9).

Polls a screenshot-producing callable on each ``scan_once`` and emits
``external_signal`` events into the supplied ``SignalWindow`` whenever
the perceptual hash of the current frame differs from the previous one
by at least ``hamming_threshold`` bits.

Design notes:
    - Pure DI: caller supplies ``screenshot_fn`` (returns raw bytes,
      anything PIL can decode) and optional ``caption_fn`` (bytes → str).
      No imports of vision providers / screencap libs at module level —
      keeps the module testable and free of platform deps.
    - First call = baseline (zero events). Subsequent calls compare to
      the cached hash.
    - Optional ``caption_fn`` is invoked only when a scene change is
      detected. Failures (any exception, empty / non-string return) are
      silently swallowed — the event is still emitted with no caption.
    - ``min_interval_sec`` provides a hard floor between emissions to
      avoid flooding ``signal_window`` during animations.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


# ── perceptual hash (8x8 dHash, no PIL — pure-python fallback) ──

def _phash_bytes(data: bytes) -> Optional[int]:
    """Return a 64-bit dHash for the screenshot bytes, or None if undecodable.

    Uses Pillow if available; falls back to ``None`` so callers can still
    emit a generic scene-change event from raw byte length comparison.
    """
    try:
        from io import BytesIO

        from PIL import Image  # type: ignore[import-untyped]
    except Exception:
        return None
    try:
        with Image.open(BytesIO(data)) as img:
            small = img.convert("L").resize((9, 8), Image.BILINEAR)
            if hasattr(small, "get_flattened_data"):
                pixels = list(small.get_flattened_data())
            else:
                pixels = list(small.getdata())
    except Exception:
        return None
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            left = pixels[base + col]
            right = pixels[base + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return bits


def _hamming(a: int, b: int) -> int:
    return bin((a ^ b) & ((1 << 64) - 1)).count("1")


@dataclass(slots=True)
class ScreenScanResult:
    is_baseline: bool = False
    scene_changed: bool = False
    hamming_distance: int = 0
    emitted_signal_id: Optional[str] = None
    caption: Optional[str] = None
    skipped_reason: Optional[str] = None


class ScreenVideoProcessor:
    """Perceptual-hash polling over screenshots.

    Args:
        signal_window: Object with a ``write(kind, ts, source_device_id,
            payload, provenance)`` method.
        screenshot_fn: Callable returning ``bytes`` of an encoded image
            (PNG/JPEG). May raise — exceptions are caught and reported
            via ``skipped_reason``.
        caption_fn: Optional callable ``(bytes) -> str``. Invoked only on
            scene change. Failures silently fall back to no caption.
        hamming_threshold: Minimum Hamming distance (0..64) on the 8x8
            dHash to count as a scene change. Default 6 — empirically
            stable against subtle anti-aliasing differences.
        min_interval_sec: Hard floor between emissions; calls within this
            window after a scene change are reported as
            ``skipped_reason="rate_limited"``.
        source_device_id: Device id stamped on emitted events.
    """

    def __init__(
        self,
        *,
        signal_window,
        screenshot_fn: Callable[[], bytes],
        caption_fn: Optional[Callable[[bytes], str]] = None,
        hamming_threshold: int = 6,
        min_interval_sec: float = 1.5,
        source_device_id: str = "host",
    ):
        self._sw = signal_window
        self._shot = screenshot_fn
        self._caption = caption_fn
        self._threshold = max(1, min(64, int(hamming_threshold)))
        self._min_interval = max(0.0, float(min_interval_sec))
        self._device = str(source_device_id)
        self._last_hash: Optional[int] = None
        self._last_size: Optional[int] = None
        self._last_emit_ts: float = 0.0
        self._baseline_done = False

    def scan_once(self, *, now_ts: float) -> ScreenScanResult:
        result = ScreenScanResult(is_baseline=not self._baseline_done)

        try:
            data = self._shot()
        except Exception:
            result.skipped_reason = "screenshot_failed"
            return result
        if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
            result.skipped_reason = "empty_screenshot"
            return result

        h = _phash_bytes(bytes(data))
        size = len(data)

        if not self._baseline_done:
            self._last_hash = h
            self._last_size = size
            self._baseline_done = True
            return result

        # Determine scene change
        if h is not None and self._last_hash is not None:
            dist = _hamming(self._last_hash, h)
        else:
            # No PIL — fall back to crude size-delta heuristic
            dist = (
                64 if self._last_size is None else
                min(64, abs(size - self._last_size) * 64 // max(self._last_size, 1))
            )
        result.hamming_distance = dist

        if dist < self._threshold:
            return result

        # Rate-limit
        if (now_ts - self._last_emit_ts) < self._min_interval:
            result.skipped_reason = "rate_limited"
            self._last_hash = h
            self._last_size = size
            return result

        # Emit
        caption = None
        if self._caption is not None:
            try:
                cap = self._caption(bytes(data))
                if isinstance(cap, str):
                    cap = cap.strip()
                    caption = cap or None
            except Exception:
                caption = None

        payload: dict[str, object] = {
            "event_type": "screen_scene_changed",
            "hamming_distance": int(dist),
            "size_bytes": int(size),
        }
        if caption:
            payload["caption"] = caption[:240]

        try:
            ev = self._sw.write(
                "external_signal",
                float(now_ts),
                self._device,
                payload,
                {"source": "screen_video"},
            )
            sig_id = getattr(ev, "signal_id", None)
            if sig_id:
                result.emitted_signal_id = str(sig_id)
        except Exception:
            result.skipped_reason = "signal_window_rejected"
            self._last_hash = h
            self._last_size = size
            return result

        result.scene_changed = True
        result.caption = caption
        self._last_hash = h
        self._last_size = size
        self._last_emit_ts = now_ts
        return result


__all__ = ["ScreenVideoProcessor", "ScreenScanResult"]
