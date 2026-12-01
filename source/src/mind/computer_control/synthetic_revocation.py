"""Executable synthetic model of ARCH-2962 revocation contract r2.

No production adapter imports this module. All dependencies below are memory-only
fixtures; phase methods are scheduler barriers, not production RPCs. One broker
models one actuator domain and deliberately cannot reopen after a terminal stop.
Python object identity models trusted wiring, not a security boundary for callers.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from math import isfinite
from threading import RLock


def _finite(value):
    return type(value) in (int, float) and isfinite(value)


@dataclass(frozen=True)
class Primitive:
    kind: str
    key: str = ''

    def __post_init__(self):
        if self.kind not in ('press', 'release', 'tap'):
            raise ValueError('synthetic primitive required')
        if not isinstance(self.key, str):
            raise ValueError('key must be immutable')


def script_digest(primitives):
    return sha256(json.dumps([(p.kind, p.key) for p in primitives],
                             separators=(',', ':')).encode()).hexdigest()


@dataclass(frozen=True)
class Binding:
    action: str
    request: str
    scope: str
    device: str
    target: str
    digest: str
    tool: str = 'synthetic_hands'
    operation: str = 'synthetic_run'
    version: str = 'r2'


class FakeOwner:
    """Composition-root identity; never a live owner authorization source."""


class FakeStore:
    """Durable-memory fixture. lost_ack saves the record but loses its ACK."""
    def __init__(self):
        self.records = {}
        self.healthy = True
        self.lost_ack = False
        self.epochs = set()

    def write(self, key, value):
        if not self.healthy:
            return None
        if key in self.records and self.records[key] != value:
            return None
        self.records[key] = value
        return None if self.lost_ack else (key, value)


class FakeActuator:
    """Records synthetic calls only. A broker registers exact ticket identities."""
    def __init__(self):
        self.calls = []
        self.releases = []
        self._permits = set()
        self._source = None

    def enter(self, ticket, *, source=None):
        if source is not self._source or source is None or ticket not in self._permits:
            raise PermissionError('no synthetic admission')
        self._permits.remove(ticket)
        self.calls.append((ticket.action.binding.action, ticket.seq,
                           ticket.action.primitives[ticket.seq]))

    def _release_owned(self, action, keys):
        self.releases.extend((action.binding.action, action.binding.device, k)
                             for k in sorted(keys))


@dataclass(eq=False)
class _Grant:
    binding: Binding
    deadline: float
    generation: int
    state: str = 'issued'


@dataclass(eq=False)
class _Action:
    binding: Binding
    primitives: tuple
    grant: _Grant
    generation: int
    observer_generation: int
    state: str = 'prepared'
    guard: object = None
    pending_guard: object = None
    guard_issued: bool = False
    started: bool = False
    attempt: int | None = None
    next_seq: int = 0
    stop_latched: bool = False
    reason: str = ''
    admitted_ever: bool = False
    applied: str = 'false'
    held: set = field(default_factory=set)
    ledger_known: bool = True
    cleanup: str = 'pending'
    terminal_ack: bool = False
    terminal_identity: object = field(default_factory=object)
    terminal_receipt: object = None


@dataclass(eq=False, frozen=True)
class _Ticket:
    action: _Action
    seq: int


@dataclass(eq=False, frozen=True)
class _Guard:
    action: _Action
    seq: int
    generation: int
    observer_generation: int
    arm_identity: object
    evidence_seq: int
    evidence_at: float
    clock_epoch: str
    deadline: float


@dataclass(frozen=True)
class RevokeAck:
    revoke_id: str
    scope: str
    old_epoch: tuple
    new_epoch: tuple
    outstanding: tuple


class SyntheticBroker:
    """Deterministic phase model. Only gate methods mutate trusted snapshots.

    Clock is explicitly advanced by the fixture: this is not a live clock and
    does not prove admission freshness in real elapsed time. Store writes and
    actuator entry are separate phases outside the shared serialization gate.
    """
    def __init__(self, *, epoch, owner, store, actuator):
        if type(owner) is not FakeOwner or type(store) is not FakeStore or type(actuator) is not FakeActuator:
            raise TypeError('only exact memory fixtures allowed')
        if epoch in store.epochs:
            raise ValueError('issuer epoch must be fresh')
        store.epochs.add(epoch)
        self.epoch, self._owner, self.store, self.actuator = epoch, owner, store, actuator
        if actuator._source is not None:
            raise ValueError('actuator domain already bound')
        actuator._source = self
        self._gate = RLock()
        self.generation = 0
        self.closed = False
        self.journal_healthy = store.healthy
        self.now, self.clock_epoch, self.clock_known = 0., None, False
        self.observer_generation = 0
        self.observer_identity = None
        self.arm_identity = None
        self.armed = self.observer_healthy = self.watchdog_armed = self.watchdog_healthy = False
        self.period = 0.
        self.pulse_seq = self.evidence_seq = -1
        self.pulse_at = self.evidence_at = 0.
        self.heartbeat_deadline = self.watchdog_deadline = 0.
        self.actions, self.grants, self.revokes = {}, [], {}
        self.slot = None
        self._entered = False
        self._cleanup_busy = False
        self._scope = None
        self.recovered = {}
        # Recovery returns receipts/status only; it creates neither grants nor actions.
        for key in store.records:
            if key[0] != epoch and key[1] in ('started', 'attempt'):
                terminal = (key[0], 'terminal', key[2])
                stopped = (key[0], 'stop_terminal', key[2])
                self.recovered[(key[0], key[2])] = (
                    'receipt_only' if terminal in store.records or stopped in store.records else 'uncertain')
        if 'uncertain' in self.recovered.values():
            self.closed = True  # No synthetic API silently settles unknown old effects.

    def clock(self, now, *, epoch='clock', known=True):
        with self._gate:
            valid = (known is True and _finite(now)
                     and now >= self.now and (self.clock_epoch is None or epoch == self.clock_epoch))
            self.clock_known = valid
            if valid:
                self.now, self.clock_epoch = now, epoch
                self._expire()
            else:
                self._stop_all('clock_unknown')

    def arm(self, *, observer='observer', generation=1, period=10., heartbeat=20., watchdog=20.,
            watchdog_present=True, watchdog_healthy=True):
        with self._gate:
            self._expire()  # An old lease cannot be renewed after it has expired.
            values = (period, heartbeat, watchdog)
            if (self.closed or not self.clock_known or not all(_finite(v) and v > 0 for v in values)
                    or watchdog_present is not True or watchdog_healthy is not True):
                self._stop_all('arm_failed')
                return False
            if not all(_finite(v) for v in (2 * period, self.now + heartbeat, self.now + watchdog)):
                self._stop_all('arm_failed')
                return False
            if self.armed and (generation, observer) != (self.observer_generation, self.observer_identity):
                self._stop_all('observer_changed')
                return False
            self.observer_identity, self.observer_generation = observer, generation
            # Each successful arm is a new incarnation even when all public
            # generation/sequence/clock values repeat. Retained guard references
            # keep the old object alive, so identity cannot undergo ABA.
            self.arm_identity = object()
            for action in self.actions.values():
                action.pending_guard = action.guard = None
            self.period, self.armed, self.observer_healthy = period, True, True
            self.watchdog_armed = self.watchdog_healthy = True
            self.pulse_at = self.evidence_at = self.now
            self.pulse_seq = self.evidence_seq = 0
            self.heartbeat_deadline = self.now + heartbeat
            self.watchdog_deadline = self.now + watchdog
            return True

    def observation(self, *, seq, at, epoch='clock', generation=1, pulse=True, lease=20.):
        with self._gate:
            self._expire()
            if self.closed:
                return False
            if (not self.armed or epoch != self.clock_epoch or generation != self.observer_generation
                    or not _finite(at) or at > self.now or not _finite(lease) or lease <= 0
                    or not _finite(at + lease) or type(seq) is not int or seq < 0):
                self._stop_all('observation_invalid')
                return False
            old_seq = self.pulse_seq if pulse else self.evidence_seq
            old_at = self.pulse_at if pulse else self.evidence_at
            if seq <= old_seq:
                if seq == old_seq and at != old_at:
                    self._stop_all('observation_conflict')
                return False
            if at < old_at:
                self._stop_all('observation_regression')
                return False
            if pulse:
                self.pulse_seq, self.pulse_at = seq, at
                self.heartbeat_deadline = at + lease
            else:
                self.evidence_seq, self.evidence_at = seq, at
            return True

    def watchdog(self, *, healthy=True, armed=True, lease=20.):
        with self._gate:
            self._expire()
            if self.closed:
                return False
            if (healthy is not True or armed is not True or not _finite(lease) or lease <= 0
                    or not _finite(self.now + lease)):
                self._stop_all('watchdog_failed')
                return False
            self.watchdog_healthy, self.watchdog_armed = True, True
            self.watchdog_deadline = self.now + lease
            return True

    def lose_observer(self):
        with self._gate:
            self.observer_healthy = False
            self._stop_all('observer_lost')

    def journal(self, healthy):
        with self._gate:
            self.journal_healthy = healthy is True
            if not self.journal_healthy:
                self._stop_all('journal_unavailable')

    def issue(self, source, binding, *, deadline):
        with self._gate:
            if type(binding) is not Binding or any(type(v) is not str for v in vars(binding).values()):
                raise ValueError('immutable string binding required')
            if source is not self._owner or self.closed or not self._health() or not _finite(deadline) or deadline <= self.now:
                raise PermissionError('grant denied')
            if self._scope is not None and binding.scope != self._scope:
                raise ValueError('model has one scope per domain')
            self._scope = binding.scope
            grant = _Grant(binding, deadline, self.generation)
            self.grants.append(grant)
            return grant

    def submit(self, binding, primitives, grant):
        primitives = tuple(primitives)
        if not primitives or any(type(p) is not Primitive for p in primitives):
            raise ValueError('bounded synthetic primitives required')
        with self._gate:
            if binding.action in self.actions:
                old = self.actions[binding.action]
                if old.binding != binding or old.primitives != primitives or old.grant is not grant:
                    raise ValueError('duplicate identity conflict')
                return old
            if (self.closed or grant not in self.grants or grant.state != 'issued'
                    or grant.binding != binding or binding.digest != script_digest(primitives)
                    or grant.generation != self.generation or not self._health()
                    or self.now >= grant.deadline):
                raise PermissionError('submit denied')
            # One immutable binding includes both request and action identities.
            if any(a.binding.request == binding.request for a in self.actions.values()):
                raise ValueError('request identity conflict')
            action = _Action(binding, primitives, grant, self.generation, self.observer_generation)
            self.actions[binding.action] = action
            return action

    def _owns(self, action):
        return self.actions.get(action.binding.action) is action

    def begin_guard(self, action):
        """Issue a phase identity for this primitive and current target evidence."""
        with self._gate:
            self._expire()
            if (not self._owns(action) or action.stop_latched or self.closed
                    or self.slot is not None or action.next_seq >= len(action.primitives)
                    or action.state not in ('prepared', 'running')):
                return None
            deadline = min(action.grant.deadline, self.evidence_at + 2 * self.period,
                           self.pulse_at + 2 * self.period, self.heartbeat_deadline,
                           self.watchdog_deadline)
            ticket = _Guard(action, action.next_seq, self.generation,
                            self.observer_generation, self.arm_identity,
                            self.evidence_seq, self.evidence_at,
                            self.clock_epoch, deadline)
            action.guard_issued = True
            action.pending_guard, action.guard = ticket, None
            return ticket

    def _guard_current(self, action, ticket):
        return (type(ticket) is _Guard and ticket is action.pending_guard
                and ticket.action is action and ticket.seq == action.next_seq
                and ticket.generation == self.generation
                and ticket.observer_generation == self.observer_generation
                and ticket.arm_identity is self.arm_identity
                and ticket.evidence_seq == self.evidence_seq
                and ticket.evidence_at == self.evidence_at
                and ticket.clock_epoch == self.clock_epoch and self.now < ticket.deadline)

    def guard_result(self, action, accepted, *, ticket=None):
        """Accept only the issued guard phase, once per primitive.

        Ticketless initial seq=0 is retained solely for existing synthetic fixture
        setup. After any phase has been issued it cannot represent a late callback;
        every subsequent primitive/retry must carry begin_guard's exact identity.
        """
        with self._gate:
            self._expire()
            if not self._owns(action) or action.stop_latched or self.closed:
                return False
            if ticket is None:
                if action.next_seq != 0 or action.admitted_ever or action.guard_issued:
                    return False
                ticket = self.begin_guard(action)
            if not self._guard_current(action, ticket):
                return False
            if accepted is not True:
                self._stop_all('target_denied')
                return False
            action.guard = ticket
            return True

    def _write_ack(self, action, kind, seq=None):
        if not self._owns(action):
            return False
        key = (self.epoch, kind, action.binding.action) + (() if seq is None else (seq,))
        value = (action.binding, seq)
        # Deliberately outside gate. The scheduler can call store.write separately
        # and then deliver_ack after revoke to model an indefinitely paused store.
        ack = self.store.write(key, value)
        return self.deliver_ack(action, kind, seq, ack)

    def started(self, action):
        return self._write_ack(action, 'started')

    def attempt(self, action):
        return self._write_ack(action, 'attempt', action.next_seq)

    def deliver_ack(self, action, kind, seq, ack):
        key = (self.epoch, kind, action.binding.action) + (() if seq is None else (seq,))
        with self._gate:
            if (not self._owns(action) or action.stop_latched or kind not in ('started', 'attempt')
                    or ack != (key, (action.binding, seq))):
                return False
            if kind == 'started':
                action.started = True
            elif seq == action.next_seq:
                action.attempt = seq
            else:
                return False
            return True

    def _health(self):
        return (self.clock_known and self.armed and self.observer_healthy
                and self.watchdog_armed and self.watchdog_healthy and self.journal_healthy
                and _finite(self.period) and self.period > 0
                and self.now < self.evidence_at + 2 * self.period
                and self.now < self.pulse_at + 2 * self.period
                and self.now < self.heartbeat_deadline and self.now < self.watchdog_deadline)

    def _expire(self):
        # Accepted trusted time and all renewals first validate the PREVIOUS
        # leases. No late update/re-arm can erase an already observed timeout.
        if self.armed and (not self._health() or any(
                a.state not in ('completed', 'stopped') and self.now >= a.grant.deadline
                for a in self.actions.values())):
            self._stop_all('lease_expired')

    def admit(self, action):
        with self._gate:
            if not self._owns(action):
                return None
            if (self.closed or action.stop_latched or action.generation != self.generation
                    or action.observer_generation != self.observer_generation
                    or not self._health() or self.now >= action.grant.deadline
                    or action.binding != action.grant.binding
                    or script_digest(action.primitives) != action.binding.digest):
                self._stop_all('admission_denied')
                return None
            if (self.slot is not None or not self._guard_current(action, action.guard) or not action.started
                    or action.attempt != action.next_seq or action.next_seq >= len(action.primitives)
                    or action.state not in ('prepared', 'running')):
                return None
            if action.grant.state != ('issued' if action.next_seq == 0 else 'consumed'):
                self._stop_all('grant_denied')
                return None
            # L-start: no external code, callbacks, I/O or waits under this gate.
            action.grant.state = 'consumed'
            action.guard = action.pending_guard = None
            action.admitted_ever = True
            action.applied = 'unknown'
            action.state = 'admitted'
            self.slot, self._entered = _Ticket(action, action.next_seq), False
            self.actuator._permits.add(self.slot)
            return self.slot

    def enter(self, ticket):
        with self._gate:
            if ticket is not self.slot or self._entered:
                raise PermissionError('slot not owned')
            self._entered = True
            ticket.action.state = 'inflight'
        # A revoke may be accepted here. Already admitted entry remains allowed.
        try:
            self.actuator.enter(ticket, source=self)
        except Exception:
            self.drain(ticket, outcome='backend_error')
            return False
        return True

    def drain(self, ticket, *, outcome='success'):
        with self._gate:
            if ticket is not self.slot or not self._entered:
                raise PermissionError('no inflight primitive')
            action = ticket.action
            primitive = action.primitives[ticket.seq]
            if outcome == 'success':
                action.applied = 'true'
                if primitive.kind == 'press':
                    action.held.add(primitive.key)
                elif primitive.kind == 'release':
                    action.held.discard(primitive.key)
            else:
                action.applied, action.ledger_known = 'unknown', False
                self._stop_all('backend_error')
            self.slot = None
            self.actuator._permits.discard(ticket)
            action.next_seq += 1
            action.attempt = None
            action.state = 'stopping' if action.stop_latched else (
                'completed' if action.next_seq == len(action.primitives) else 'running')

    def _stop_all(self, reason):
        if not self.closed:
            self.generation += 1
        self.closed = True
        for grant in self.grants:
            if grant.state == 'issued':
                grant.state = 'revoked'
        for action in self.actions.values():
            if action.state != 'stopped':
                if not action.stop_latched:
                    # A success receipt can never acknowledge the later stop.
                    # Repeated stop signals share the same immutable transition.
                    action.terminal_identity = object()
                    action.terminal_ack, action.terminal_receipt = False, None
                action.stop_latched, action.reason = True, action.reason or reason
                action.state = 'stopping'
                action.guard = action.pending_guard = None

    def revoke(self, revoke_id, scope):
        with self._gate:
            if revoke_id in self.revokes:
                old = self.revokes[revoke_id]
                if old.scope != scope:
                    raise ValueError('revoke identity conflict')
                return old
            if any(a.binding.scope != scope for a in self.actions.values()):
                raise ValueError('model has one scope per domain')
            old = (self.epoch, self.generation)
            self._stop_all('revoked')
            outstanding = (() if self.slot is None else
                           ((self.slot.action.binding.action, self.slot.seq, self._entered),))
            ack = RevokeAck(revoke_id, scope, old, (self.epoch, self.generation), outstanding)
            self.revokes[revoke_id] = ack
            return ack

    def record_revoke(self, ack):
        if self.revokes.get(ack.revoke_id) is not ack:
            return False
        key = (self.epoch, 'revoke', ack.revoke_id)
        return self.store.write(key, ack) == (key, ack)

    def cleanup(self, action, *, outcome='success'):
        with self._gate:
            if not self._owns(action) or not action.stop_latched or self.slot is not None or self._cleanup_busy:
                return False
            if action.cleanup == 'done':
                return True
            if not action.ledger_known or outcome != 'success':
                action.cleanup, action.state = 'cleanup_failed', 'uncertain'
                action.ledger_known = False
                return False
            # Sole cleanup payload is the action/device ledger, never caller keys.
            keys = frozenset(action.held)
            self._cleanup_busy = True
        try:
            self.actuator._release_owned(action, keys)
        except Exception:
            with self._gate:
                self._cleanup_busy = False
                action.ledger_known = False
                action.cleanup, action.state = 'cleanup_failed', 'uncertain'
            return False
        with self._gate:
            self._cleanup_busy = False
            action.held.clear()
            action.cleanup = 'done'
            return True

    def terminal(self, action):
        with self._gate:
            if (not self._owns(action) or self.slot is not None
                    or (action.stop_latched and action.cleanup != 'done')
                    or (not action.stop_latched and action.state != 'completed')):
                return False
            value = (action.binding, action.applied, action.cleanup, action.reason)
            generation = self.generation
            stopped = action.stop_latched
            kind = 'stop_terminal' if stopped else 'terminal'
            identity = action.terminal_identity
            key = (self.epoch, kind, action.binding.action)
        ack = self.store.write(key, value)
        with self._gate:
            if (generation != self.generation or stopped != action.stop_latched
                    or identity is not action.terminal_identity
                    or value != (action.binding, action.applied, action.cleanup, action.reason)):
                return False  # A late completion ACK cannot acknowledge a newer stop.
            if ack == (key, value):
                action.terminal_ack = True
                action.terminal_receipt = (identity, key, value)
                if action.stop_latched:
                    action.state = 'stopped'
                return True
            return False

    def stop_complete(self, action):
        with self._gate:
            return (self._owns(action) and action.stop_latched and self.slot is None
                    and action.cleanup == 'done' and action.state == 'stopped'
                    and action.terminal_receipt == (
                        action.terminal_identity,
                        (self.epoch, 'stop_terminal', action.binding.action),
                        (action.binding, action.applied, action.cleanup, action.reason)))

    def replay_receipt(self, key):
        """Receipt-only replay: cannot recover a ticket or invoke an actuator."""
        return self.store.records.get(key)
