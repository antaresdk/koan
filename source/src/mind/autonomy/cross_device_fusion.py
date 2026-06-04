"""Cross-device signal fusion (autonomy phase 12).

Host-side merger for remote signal_window deltas arriving from satellite
agents over Sangha Relay. Pure DI: this module does not own a network
connection. It accepts already-parsed remote events and:

1. Tracks ``clock_offset_sec`` per remote device via NTP-style 4-stamp pings.
2. Converts remote local timestamps to host clock and writes events to the
   shared host ``signal_window`` with the original ``source_device_id``.
3. Supports out-of-order ingestion: the underlying ``SignalWindow`` uses
   ``bisect`` so events that were buffered on a satellite and arrive after a
   reconnect interleave correctly with already-ingested host events.

The episode_compressor already groups by time and exposes ``device_ids`` /
``cross_device`` per session, so once events for two devices land in the
same window they fuse into a cross-device episode automatically.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable, Iterable, Mapping, Optional

# ── Outbox ────────────────────────────────────────────────────────────────


@dataclass
class _OutboxEntry:
    kind: str
    ts_local: float
    payload: dict
    provenance: dict
    queued_at: float


class RemoteOutbox:
    """Bounded FIFO buffer for satellite-side replay during backhaul outage.

    Used by satellite agents (and in tests) to hold events while the relay
    is unreachable. Entries expire after 24 hours by default and the buffer
    is additionally bounded per-entry-count; overflow also drops from head.
    """

    def __init__(
        self,
        *,
        max_entries: int = 50_000,
        ttl_sec: float = 24 * 3600,
        now_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self._max = max_entries
        self._ttl_sec = float(ttl_sec)
        self._now_fn = now_fn or time.time
        self._buf: list[_OutboxEntry] = []
        self.dropped_count = 0

    def __len__(self) -> int:
        self._prune_expired()
        return len(self._buf)

    def append(self, *, kind: str, ts_local: float, payload: dict, provenance: dict) -> None:
        self._prune_expired()
        self._buf.append(_OutboxEntry(
            kind=kind, ts_local=float(ts_local),
            payload=dict(payload), provenance=dict(provenance),
            queued_at=float(self._now_fn()),
        ))
        while len(self._buf) > self._max:
            self._buf.pop(0)
            self.dropped_count += 1

    def drain(self) -> list[dict]:
        self._prune_expired()
        out = [
            {
                "kind": e.kind,
                "ts_local": e.ts_local,
                "payload": e.payload,
                "provenance": e.provenance,
            }
            for e in self._buf
        ]
        self._buf.clear()
        return out

    def _prune_expired(self) -> None:
        if self._ttl_sec <= 0:
            return
        cutoff = float(self._now_fn()) - self._ttl_sec
        while self._buf and self._buf[0].queued_at < cutoff:
            self._buf.pop(0)
            self.dropped_count += 1


# ── Fusion ────────────────────────────────────────────────────────────────


@dataclass
class _DeviceClock:
    offset_sec: float = 0.0
    samples: int = 0


@dataclass
class IngestionResult:
    device_id: str
    written: int
    rejected: int
    written_signal_ids: list[str] = field(default_factory=list)


class CrossDeviceFusion:
    """Merges remote events into the host signal_window with clock correction."""

    def __init__(
        self,
        *,
        signal_window,
        host_device_id: str = "host",
    ) -> None:
        self._sw = signal_window
        self._host_id = host_device_id
        self._clocks: dict[str, _DeviceClock] = {}

    # ── clock ──

    def record_clock_sample(
        self,
        device_id: str,
        *,
        t1_host_send: float,
        t2_remote_recv: float,
        t3_remote_send: float,
        t4_host_recv: float,
    ) -> float:
        """NTP-style 4-stamp ping. Returns the rolling offset in seconds.

        ``offset = ((t2 - t1) + (t3 - t4)) / 2`` — positive means the remote
        clock is *ahead* of the host clock by ``offset`` seconds; subtract it
        from a remote local timestamp to convert to host time.
        """
        sample_offset = ((t2_remote_recv - t1_host_send) + (t3_remote_send - t4_host_recv)) / 2.0
        clock = self._clocks.get(device_id)
        if clock is None:
            clock = _DeviceClock(offset_sec=sample_offset, samples=1)
            self._clocks[device_id] = clock
        else:
            # Simple incremental average — robust enough for skew tracking.
            clock.samples += 1
            clock.offset_sec += (sample_offset - clock.offset_sec) / clock.samples
        return clock.offset_sec

    def get_offset_sec(self, device_id: str) -> float:
        clock = self._clocks.get(device_id)
        return clock.offset_sec if clock is not None else 0.0

    # ── ingestion ──

    def ingest_remote_events(
        self,
        device_id: str,
        events: Iterable[Mapping[str, object]],
    ) -> IngestionResult:
        if device_id == self._host_id:
            # Host ingests its own events through normal write paths; refuse
            # accidental round-tripping through fusion.
            return IngestionResult(device_id=device_id, written=0, rejected=0)

        offset = self.get_offset_sec(device_id)
        result = IngestionResult(device_id=device_id, written=0, rejected=0)

        for raw in events:
            kind = str(raw.get("kind", ""))
            ts_local_raw = raw.get("ts_local", 0.0)
            ts_local = float(ts_local_raw) if isinstance(ts_local_raw, (int, float)) else 0.0
            payload_raw = raw.get("payload") or {}
            payload = dict(payload_raw) if isinstance(payload_raw, Mapping) else {}
            prov_raw = raw.get("provenance") or {}
            prov = dict(prov_raw) if isinstance(prov_raw, Mapping) else {}

            ts_host = ts_local - offset

            # Stamp provenance with original timestamp + offset for audit.
            prov.setdefault("ts_local", ts_local)
            prov.setdefault("clock_offset_sec", offset)
            prov.setdefault("ingested_via", "cross_device_fusion")

            try:
                ev = self._sw.write(
                    kind=kind,
                    ts=ts_host,
                    source_device_id=device_id,
                    payload=payload,
                    provenance=prov,
                )
                result.written += 1
                sig_id = getattr(ev, "signal_id", None)
                if sig_id is not None:
                    result.written_signal_ids.append(sig_id)
            except Exception:
                result.rejected += 1
                continue

        return result

    def reset_clock(self, device_id: Optional[str] = None) -> None:
        if device_id is None:
            self._clocks.clear()
        else:
            self._clocks.pop(device_id, None)


__all__ = [
    "CrossDeviceFusion",
    "IngestionResult",
    "RemoteOutbox",
]
