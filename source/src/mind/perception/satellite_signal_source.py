"""Satellite signal source — AUL-3.

Bridge between Koan's Sangha-Relay envelope channel for paired satellites
(phone, watch) and the local perception pipeline:

* writes ``external_signal`` events into ``signal_window`` so AU-1
  aggregators (notably ``CallStateProcessor``) see explicit
  ``call_started`` / ``call_ended`` events;
* feeds a new ``satellite_signal`` kind into ``PerceptionAggregator``
  so ``state.extra["phone_call_active"]`` and ``state.extra["call_state"]``
  reflect the latest known state — the inputs read by
  ``activity.classifier.phone_call_detector``.

The source is deliberately decoupled from the relay transport. Callers
(typically the satellite_pairing layer when an envelope arrives) push
already-decrypted dicts into ``ingest(envelope)``. The source treats
unknown event types as no-ops.

Supported phone events (envelope ``payload.event_type``):
    - ``phone.call_started``  → emits ``external_signal{event_type="call_started"}``
    - ``phone.call_ended``    → emits ``external_signal{event_type="call_ended"}``
    - ``phone.call_active``   → heartbeat: keeps ``phone_call_active=True``
"""
from __future__ import annotations

import time
from typing import Any, Optional

# Satellite phone event types exposed by the OTA satellite app.
PHONE_CALL_STARTED = "phone.call_started"
PHONE_CALL_ENDED = "phone.call_ended"
PHONE_CALL_ACTIVE = "phone.call_active"

_PHONE_EVENT_TYPES = frozenset({
    PHONE_CALL_STARTED, PHONE_CALL_ENDED, PHONE_CALL_ACTIVE,
})


class SatelliteSignalSource:
    """Ingest satellite envelopes and dispatch into perception pipeline."""

    def __init__(
        self,
        *,
        window: Any | None = None,
        aggregator: Any | None = None,
        device_id: str = "satellite",
        active_ttl_sec: float = 30.0,
    ) -> None:
        self._window = window
        self._agg = aggregator
        self._device_id = device_id
        self._active_ttl_sec = float(active_ttl_sec)
        self._last_started_ts: float = 0.0
        self._last_ended_ts: float = 0.0
        self._last_active_ts: float = 0.0
        self._last_event_count = 0

    # ── public API ────────────────────────────────────────────────────────
    @property
    def in_call(self) -> bool:
        """Best-effort current call state (used by tests / debug UI)."""
        return self._compute_in_call(time.time())

    def ingest(self, envelope: dict[str, Any]) -> bool:
        """Process a single satellite envelope. Returns True when handled.

        Envelope shape (subset):
            {
                "ts": <float seconds-since-epoch, optional>,
                "device_id": <str, optional>,
                "payload": {
                    "event_type": "phone.call_started" | "phone.call_ended"
                                 | "phone.call_active",
                    "peer": <str, optional>,
                    ...
                }
            }
        """
        if not isinstance(envelope, dict):
            return False
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return False
        event_type = str(payload.get("event_type") or "").strip()
        if event_type not in _PHONE_EVENT_TYPES:
            return False

        ts = float(envelope.get("ts") or time.time())
        device_id = str(envelope.get("device_id") or self._device_id)

        if event_type == PHONE_CALL_STARTED:
            self._last_started_ts = ts
            self._last_active_ts = ts
            self._emit_external(ts, device_id, "call_started", payload)
            self._feed_aggregator(ts, in_call=True, confidence=0.95)
        elif event_type == PHONE_CALL_ENDED:
            self._last_ended_ts = ts
            self._emit_external(ts, device_id, "call_ended", payload)
            self._feed_aggregator(ts, in_call=False, confidence=0.0)
        elif event_type == PHONE_CALL_ACTIVE:
            self._last_active_ts = ts
            # Heartbeat doesn't write a signal_window event (avoid noise) but
            # keeps the perception state hot.
            self._feed_aggregator(ts, in_call=True, confidence=0.9)

        self._last_event_count += 1
        return True

    # ── internals ─────────────────────────────────────────────────────────
    def _compute_in_call(self, now_ts: float) -> bool:
        if self._last_ended_ts >= self._last_started_ts \
                and self._last_ended_ts >= self._last_active_ts:
            return False
        latest = max(self._last_started_ts, self._last_active_ts)
        if latest <= 0.0:
            return False
        return (now_ts - latest) <= self._active_ttl_sec

    def _emit_external(self, ts: float, device_id: str,
                       event_type: str, payload: dict[str, Any]) -> None:
        if self._window is None or not hasattr(self._window, "write"):
            return
        sig_payload = {
            "event_type": event_type,
            "modality": "phone",
            "source": "satellite",
        }
        peer = payload.get("peer")
        if peer:
            sig_payload["peer"] = str(peer)
        try:
            self._window.write(
                kind="external_signal",
                ts=ts,
                source_device_id=device_id,
                payload=sig_payload,
                provenance={"source": "satellite_signal_source"},
            )
        except Exception:
            # Allow-list rejection / store full / etc. — not fatal.
            pass

    def _feed_aggregator(self, ts: float, *,
                         in_call: bool, confidence: float) -> None:
        if self._agg is None or not hasattr(self._agg, "feed"):
            return
        payload = {
            "phone_call_active": bool(in_call),
            "call_state": {
                "in_call": bool(in_call),
                "confidence": float(confidence),
                "source": "satellite",
            },
        }
        try:
            self._agg.feed(kind="satellite_signal", ts=ts, payload=payload)
        except Exception:
            pass


__all__ = [
    "SatelliteSignalSource",
    "PHONE_CALL_STARTED",
    "PHONE_CALL_ENDED",
    "PHONE_CALL_ACTIVE",
]
