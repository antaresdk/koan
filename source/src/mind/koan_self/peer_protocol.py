"""KSL-3 — peer_directory + peer_protocol.

A minimal six-verb protocol for Koan-to-Koan negotiation on top of a
Sangha Relay transport: ``discover``, ``propose``, ``accept``,
``reject``, ``schedule``, ``abort``.

This module is the *logic* layer. It does not import the live relay
client — callers inject any object that implements
:class:`RelayTransport` (a Protocol). Production wiring will pass the
real Sangha Relay client; tests pass a mock.

Two entity types are introduced for persistence:

- ``peer_directory_entry`` — a known peer (peer_id + public profile +
  last seen).
- ``peer_handshake`` — the state machine of one negotiation attempt
  (``proposed → accepted | rejected | aborted``;
  ``accepted → scheduled | aborted``;
  ``scheduled → completed | aborted``).

Every state transition is validated; invalid transitions raise
:class:`PeerProtocolError`. The engine never silently drops a request.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol


# ── feature flag ────────────────────────────────────────────────────


KSL_PEER_PROTOCOL_FLAG_ENV = "KSL_PEER_PROTOCOL_ENABLED"


def _flag_default() -> bool:
    raw = os.environ.get(KSL_PEER_PROTOCOL_FLAG_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


KSL_PEER_PROTOCOL_ENABLED = _flag_default()


# ── entity type identifiers ─────────────────────────────────────────


ENTITY_TYPE_DIRECTORY = "peer_directory_entry"
ENTITY_TYPE_HANDSHAKE = "peer_handshake"


# ── handshake state machine ─────────────────────────────────────────


STATE_PROPOSED = "proposed"
STATE_ACCEPTED = "accepted"
STATE_REJECTED = "rejected"
STATE_SCHEDULED = "scheduled"
STATE_COMPLETED = "completed"
STATE_ABORTED = "aborted"

# Map: from_state → set of allowed next states.
_TRANSITIONS: dict[str, frozenset[str]] = {
    STATE_PROPOSED: frozenset({STATE_ACCEPTED, STATE_REJECTED, STATE_ABORTED}),
    STATE_ACCEPTED: frozenset({STATE_SCHEDULED, STATE_ABORTED}),
    STATE_SCHEDULED: frozenset({STATE_COMPLETED, STATE_ABORTED}),
    STATE_REJECTED: frozenset(),
    STATE_COMPLETED: frozenset(),
    STATE_ABORTED: frozenset(),
}

TERMINAL_STATES: frozenset[str] = frozenset({
    STATE_REJECTED, STATE_COMPLETED, STATE_ABORTED,
})


# ── relay transport contract ────────────────────────────────────────


class RelayTransport(Protocol):
    """Subset of Sangha Relay we actually need.

    All methods are synchronous and may raise on transport errors.
    """

    def list_peers(
        self, *, query: str = "", limit: int = 50
    ) -> Iterable[Mapping[str, Any]]:
        """Return iterable of peer descriptors (dicts with at least
        ``peer_id``)."""
        ...

    def send(
        self, *, peer_id: str, kind: str, payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Deliver an envelope to ``peer_id``. Returns relay ack."""
        ...


# Envelope kinds (match the six verbs minus discover, which is local).
KIND_PROPOSE = "peer.propose"
KIND_ACCEPT = "peer.accept"
KIND_REJECT = "peer.reject"
KIND_SCHEDULE = "peer.schedule"
KIND_ABORT = "peer.abort"


# ── data classes ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PeerDescriptor:
    """One discovery hit."""
    peer_id: str
    display_name: str = ""
    profile_summary: str = ""
    capabilities: tuple[str, ...] = ()
    last_seen_ts: float = 0.0


@dataclass(slots=True)
class PeerHandshake:
    """Mutable record of a negotiation attempt."""
    handshake_id: str
    peer_id: str
    state: str
    direction: str            # "outbound" or "inbound"
    topic: str = ""
    proposed_at: float = 0.0
    last_update_ts: float = 0.0
    scheduled_at_ts: float = 0.0
    note: str = ""
    payload: dict = field(default_factory=dict)
    history: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "handshake_id": self.handshake_id,
            "peer_id": self.peer_id,
            "state": self.state,
            "direction": self.direction,
            "topic": self.topic,
            "proposed_at": self.proposed_at,
            "last_update_ts": self.last_update_ts,
            "scheduled_at_ts": self.scheduled_at_ts,
            "note": self.note,
            "payload": dict(self.payload),
            "history": list(self.history),
        }


# ── store contract ──────────────────────────────────────────────────


class HandshakeStore(Protocol):
    """Persistent backing for peer_handshake records.

    A real implementation wraps `EntityManager`; tests use the in-memory
    :class:`InMemoryHandshakeStore`.
    """

    def add(self, handshake: PeerHandshake) -> None: ...
    def update(self, handshake: PeerHandshake) -> None: ...
    def get(self, handshake_id: str) -> Optional[PeerHandshake]: ...
    def list(
        self, *, peer_id: str = "", state: str = "",
    ) -> list[PeerHandshake]: ...


class InMemoryHandshakeStore:
    """Default in-memory store, sufficient for tests and tooling."""

    def __init__(self) -> None:
        self._items: dict[str, PeerHandshake] = {}
        self._lock = threading.RLock()

    def add(self, handshake: PeerHandshake) -> None:
        with self._lock:
            if handshake.handshake_id in self._items:
                raise PeerProtocolError(
                    f"handshake {handshake.handshake_id} already exists"
                )
            self._items[handshake.handshake_id] = handshake

    def update(self, handshake: PeerHandshake) -> None:
        with self._lock:
            if handshake.handshake_id not in self._items:
                raise PeerProtocolError(
                    f"handshake {handshake.handshake_id} not found"
                )
            self._items[handshake.handshake_id] = handshake

    def get(self, handshake_id: str) -> Optional[PeerHandshake]:
        with self._lock:
            return self._items.get(handshake_id)

    def list(
        self, *, peer_id: str = "", state: str = "",
    ) -> list[PeerHandshake]:
        with self._lock:
            out: list[PeerHandshake] = []
            for h in self._items.values():
                if peer_id and h.peer_id != peer_id:
                    continue
                if state and h.state != state:
                    continue
                out.append(h)
            return out


# ── exceptions ──────────────────────────────────────────────────────


class PeerProtocolError(RuntimeError):
    """Raised on protocol misuse (bad transition, unknown handshake)."""


# ── engine ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class HandshakeUpdate:
    """Result of a verb call."""
    handshake: PeerHandshake
    relay_ack: Mapping[str, Any] = field(default_factory=dict)


class PeerProtocolEngine:
    """Six-verb engine over a relay transport and a handshake store."""

    def __init__(
        self,
        transport: RelayTransport,
        store: Optional[HandshakeStore] = None,
        *,
        enabled: Optional[bool] = None,
        clock: Optional[Callable[[], float]] = None,
        id_factory: Optional[Callable[[], str]] = None,
    ) -> None:
        self._transport = transport
        self._store: HandshakeStore = store or InMemoryHandshakeStore()
        self._enabled = (
            KSL_PEER_PROTOCOL_ENABLED if enabled is None else bool(enabled)
        )
        self._clock = clock or time.time
        self._id_factory = id_factory or _default_id_factory
        self._lock = threading.RLock()

    # ── public surface ─────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    @property
    def store(self) -> HandshakeStore:
        return self._store

    # discover ────────────────────────────────────────────────

    def discover(
        self, *, query: str = "", limit: int = 50,
    ) -> list[PeerDescriptor]:
        """Query the relay for peers."""
        self._require_enabled("discover")
        items = self._transport.list_peers(query=query, limit=int(limit))
        out: list[PeerDescriptor] = []
        for item in items or ():
            if not isinstance(item, Mapping):
                continue
            peer_id = str(item.get("peer_id") or "").strip()
            if not peer_id:
                continue
            caps = item.get("capabilities") or ()
            if isinstance(caps, str):
                caps_tuple: tuple[str, ...] = (caps,)
            else:
                caps_tuple = tuple(str(c) for c in caps if str(c))
            out.append(PeerDescriptor(
                peer_id=peer_id,
                display_name=str(item.get("display_name") or ""),
                profile_summary=str(item.get("profile_summary") or ""),
                capabilities=caps_tuple,
                last_seen_ts=float(item.get("last_seen_ts") or 0.0),
            ))
        return out

    # propose ─────────────────────────────────────────────────

    def propose(
        self, *, peer_id: str, topic: str = "", note: str = "",
        payload: Optional[Mapping[str, Any]] = None,
    ) -> HandshakeUpdate:
        """Send a fresh handshake proposal to ``peer_id``."""
        self._require_enabled("propose")
        peer_id = self._require_peer_id(peer_id)
        with self._lock:
            now = float(self._clock())
            hs = PeerHandshake(
                handshake_id=self._id_factory(),
                peer_id=peer_id,
                state=STATE_PROPOSED,
                direction="outbound",
                topic=str(topic or ""),
                proposed_at=now,
                last_update_ts=now,
                note=str(note or ""),
                payload=dict(payload or {}),
            )
            self._append_history(hs, prev_state="", note="created")
            self._store.add(hs)
            ack = self._send(
                peer_id=peer_id, kind=KIND_PROPOSE,
                payload={
                    "handshake_id": hs.handshake_id,
                    "topic": hs.topic,
                    "note": hs.note,
                    "payload": dict(hs.payload),
                },
            )
            return HandshakeUpdate(handshake=hs, relay_ack=ack)

    # accept ──────────────────────────────────────────────────

    def accept(
        self, handshake_id: str, *, note: str = "",
    ) -> HandshakeUpdate:
        return self._transition(
            handshake_id, STATE_ACCEPTED, kind=KIND_ACCEPT, note=note,
        )

    # reject ──────────────────────────────────────────────────

    def reject(
        self, handshake_id: str, *, note: str = "",
    ) -> HandshakeUpdate:
        return self._transition(
            handshake_id, STATE_REJECTED, kind=KIND_REJECT, note=note,
        )

    # schedule ────────────────────────────────────────────────

    def schedule(
        self, handshake_id: str, *, when_ts: float, note: str = "",
    ) -> HandshakeUpdate:
        when = float(when_ts)
        if when <= 0.0:
            raise PeerProtocolError("schedule requires when_ts > 0")
        return self._transition(
            handshake_id, STATE_SCHEDULED, kind=KIND_SCHEDULE,
            note=note, scheduled_at_ts=when,
            extra_payload={"scheduled_at_ts": when},
        )

    # abort ───────────────────────────────────────────────────

    def abort(
        self, handshake_id: str, *, note: str = "",
    ) -> HandshakeUpdate:
        return self._transition(
            handshake_id, STATE_ABORTED, kind=KIND_ABORT, note=note,
        )

    # complete (local only — no relay envelope) ───────────────

    def complete_local(
        self, handshake_id: str, *, note: str = "",
    ) -> PeerHandshake:
        """Mark a scheduled handshake as completed without notifying the
        peer (used by the local executor when the meeting finishes)."""
        self._require_enabled("complete")
        with self._lock:
            hs = self._must_get(handshake_id)
            self._validate_transition(hs.state, STATE_COMPLETED)
            self._apply_state(hs, STATE_COMPLETED, note=note)
            self._store.update(hs)
            return hs

    # inbound ─────────────────────────────────────────────────

    def receive(
        self, *, kind: str, peer_id: str, payload: Mapping[str, Any],
    ) -> PeerHandshake:
        """Handle an inbound envelope from the relay."""
        self._require_enabled("receive")
        peer_id = self._require_peer_id(peer_id)
        kind = str(kind or "")
        if kind == KIND_PROPOSE:
            return self._receive_propose(peer_id=peer_id, payload=payload)
        if kind in {
            KIND_ACCEPT, KIND_REJECT, KIND_SCHEDULE, KIND_ABORT,
        }:
            return self._receive_update(
                kind=kind, peer_id=peer_id, payload=payload,
            )
        raise PeerProtocolError(f"unknown envelope kind: {kind!r}")

    # ── internal helpers ───────────────────────────────────────

    def _transition(
        self, handshake_id: str, target_state: str, *, kind: str,
        note: str = "", scheduled_at_ts: float = 0.0,
        extra_payload: Optional[Mapping[str, Any]] = None,
    ) -> HandshakeUpdate:
        self._require_enabled(target_state)
        with self._lock:
            hs = self._must_get(handshake_id)
            self._validate_transition(hs.state, target_state)
            self._apply_state(
                hs, target_state, note=note,
                scheduled_at_ts=scheduled_at_ts,
            )
            self._store.update(hs)
            envelope: dict[str, Any] = {
                "handshake_id": hs.handshake_id,
                "note": hs.note,
            }
            if extra_payload:
                envelope.update(dict(extra_payload))
            ack = self._send(
                peer_id=hs.peer_id, kind=kind, payload=envelope,
            )
            return HandshakeUpdate(handshake=hs, relay_ack=ack)

    def _receive_propose(
        self, *, peer_id: str, payload: Mapping[str, Any],
    ) -> PeerHandshake:
        handshake_id = str(payload.get("handshake_id") or "").strip()
        if not handshake_id:
            raise PeerProtocolError("inbound propose missing handshake_id")
        with self._lock:
            existing = self._store.get(handshake_id)
            if existing is not None:
                raise PeerProtocolError(
                    f"handshake {handshake_id} already exists"
                )
            now = float(self._clock())
            hs = PeerHandshake(
                handshake_id=handshake_id,
                peer_id=peer_id,
                state=STATE_PROPOSED,
                direction="inbound",
                topic=str(payload.get("topic") or ""),
                proposed_at=now,
                last_update_ts=now,
                note=str(payload.get("note") or ""),
                payload=dict(payload.get("payload") or {}),
            )
            self._append_history(hs, prev_state="", note="received")
            self._store.add(hs)
            return hs

    def _receive_update(
        self, *, kind: str, peer_id: str, payload: Mapping[str, Any],
    ) -> PeerHandshake:
        handshake_id = str(payload.get("handshake_id") or "").strip()
        if not handshake_id:
            raise PeerProtocolError(
                f"inbound {kind} missing handshake_id"
            )
        target_state = {
            KIND_ACCEPT: STATE_ACCEPTED,
            KIND_REJECT: STATE_REJECTED,
            KIND_SCHEDULE: STATE_SCHEDULED,
            KIND_ABORT: STATE_ABORTED,
        }[kind]
        with self._lock:
            hs = self._must_get(handshake_id)
            if hs.peer_id != peer_id:
                raise PeerProtocolError(
                    f"handshake {handshake_id} peer mismatch"
                )
            self._validate_transition(hs.state, target_state)
            scheduled = 0.0
            if kind == KIND_SCHEDULE:
                scheduled = float(payload.get("scheduled_at_ts") or 0.0)
                if scheduled <= 0.0:
                    raise PeerProtocolError(
                        "inbound schedule missing scheduled_at_ts"
                    )
            self._apply_state(
                hs, target_state,
                note=str(payload.get("note") or ""),
                scheduled_at_ts=scheduled,
            )
            self._store.update(hs)
            return hs

    def _apply_state(
        self, hs: PeerHandshake, target_state: str, *,
        note: str = "", scheduled_at_ts: float = 0.0,
    ) -> None:
        prev = hs.state
        hs.state = target_state
        hs.last_update_ts = float(self._clock())
        if note:
            hs.note = note
        if scheduled_at_ts > 0.0:
            hs.scheduled_at_ts = scheduled_at_ts
        self._append_history(hs, prev_state=prev, note=note)

    def _append_history(
        self, hs: PeerHandshake, *, prev_state: str, note: str,
    ) -> None:
        hs.history.append({
            "ts": float(self._clock()),
            "from_state": prev_state,
            "to_state": hs.state,
            "note": note,
        })

    def _validate_transition(self, current: str, target: str) -> None:
        allowed = _TRANSITIONS.get(current, frozenset())
        if target not in allowed:
            raise PeerProtocolError(
                f"invalid transition {current!r} -> {target!r}"
            )

    def _must_get(self, handshake_id: str) -> PeerHandshake:
        hs = self._store.get(handshake_id)
        if hs is None:
            raise PeerProtocolError(
                f"handshake {handshake_id} not found"
            )
        return hs

    def _send(
        self, *, peer_id: str, kind: str, payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        ack = self._transport.send(
            peer_id=peer_id, kind=kind, payload=dict(payload),
        )
        return dict(ack or {})

    def _require_enabled(self, verb: str) -> None:
        if not self._enabled:
            raise PeerProtocolError(
                f"peer protocol disabled (verb={verb!r})"
            )

    @staticmethod
    def _require_peer_id(peer_id: str) -> str:
        cleaned = str(peer_id or "").strip()
        if not cleaned:
            raise PeerProtocolError("peer_id is required")
        return cleaned


def _default_id_factory() -> str:
    return f"hs-{secrets.token_hex(8)}"


__all__ = [
    "KSL_PEER_PROTOCOL_FLAG_ENV",
    "KSL_PEER_PROTOCOL_ENABLED",
    "ENTITY_TYPE_DIRECTORY",
    "ENTITY_TYPE_HANDSHAKE",
    "STATE_PROPOSED",
    "STATE_ACCEPTED",
    "STATE_REJECTED",
    "STATE_SCHEDULED",
    "STATE_COMPLETED",
    "STATE_ABORTED",
    "TERMINAL_STATES",
    "KIND_PROPOSE",
    "KIND_ACCEPT",
    "KIND_REJECT",
    "KIND_SCHEDULE",
    "KIND_ABORT",
    "PeerDescriptor",
    "PeerHandshake",
    "PeerProtocolError",
    "RelayTransport",
    "HandshakeStore",
    "InMemoryHandshakeStore",
    "HandshakeUpdate",
    "PeerProtocolEngine",
]
