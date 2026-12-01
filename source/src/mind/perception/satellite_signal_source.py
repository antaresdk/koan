"""Paired satellite call adapter to typed latest state and classifier inputs."""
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
        domain_services: Any | None = None,
        aggregator: Any | None = None,
        device_id: str = "satellite",
        active_ttl_sec: float = 30.0,
    ) -> None:
        from domain_services import DomainServices
        self._services = domain_services or DomainServices(aggregator=aggregator)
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

        ts = envelope.get("ts", time.time())
        if type(ts) not in (float, int):
            return False
        device_id = str(envelope.get("device_id") or self._device_id)

        from domain_services import CallStateSnapshot, DeliveryMeta
        message_id = str(envelope.get("message_id") or envelope.get("id") or f"{device_id}:{event_type}:{ts}")
        ack = self._services.apply_call_state(CallStateSnapshot(
            DeliveryMeta(message_id, device_id, ts, time.time(), envelope.get("sequence")),
            event_type != PHONE_CALL_ENDED, 0.95 if event_type != PHONE_CALL_ENDED else 0.0,
            ("explicit_call_ended" if event_type == PHONE_CALL_ENDED else "explicit_call_started",), ts + self._active_ttl_sec))
        if ack.status == "duplicate":
            return True
        if ack.status != "accepted":
            return False
        if event_type == PHONE_CALL_STARTED:
            self._last_started_ts = ts
            self._last_active_ts = ts
        elif event_type == PHONE_CALL_ENDED:
            self._last_ended_ts = ts
        elif event_type == PHONE_CALL_ACTIVE:
            self._last_active_ts = ts
            # Heartbeat extends typed current-state lifetime.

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



__all__ = [
    "SatelliteSignalSource",
    "PHONE_CALL_STARTED",
    "PHONE_CALL_ENDED",
    "PHONE_CALL_ACTIVE",
]
