"""Closed, inert authority values for one passive target inspection attempt.

The serial Host integration supplies the original continuation capability. Merely
constructing any of these values does not register or authorize a request.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import base64
import binascii
import json
import re
import secrets
import threading
import time


_HEX64 = re.compile(r'[0-9a-f]{64}\Z')
_REQUEST = re.compile(r'[0-9a-f]{32}\Z')


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


from functools import partial as _digest_partial
try:
    from mind.block_refs import digest as _block_digest
except ModuleNotFoundError:
    from block_refs import digest as _block_digest
_digest = _digest_partial(_block_digest, profile='py-compact-ascii')


@dataclass(frozen=True, eq=False)
class InspectionTargetSnapshot:
    """Immutable public-free descriptor with retained exact resolver custody."""
    catalog_sha256: str
    candidate_sha256: str
    node_sha256: str
    node_key: str
    element_key: str
    sample_sha256: str
    resolver_generation: int
    native_target: tuple = field(repr=False)
    tracker: object = field(repr=False)
    epoch: object = field(repr=False)
    verified: object = field(repr=False)
    resolver_snapshot: object = field(repr=False)
    fixture_owner: object = field(repr=False)

    def descriptor(self):
        return dict(catalog_sha256=self.catalog_sha256,
                    candidate_sha256=self.candidate_sha256,
                    node_sha256=self.node_sha256, node_key=self.node_key,
                    element_key=self.element_key, sample_sha256=self.sample_sha256,
                    resolver_generation=self.resolver_generation,
                    native_target=self.native_target)

    def valid(self):
        try:
            evidence = self.resolver_snapshot
            return (self.tracker._valid_inspection(self.verified) is True
                    and evidence.tracker is self.tracker
                    and evidence.epoch is self.epoch
                    and evidence.verified is self.verified
                    and self.verified._inspection_epoch is self.epoch
                    and (evidence.catalog_sha256, evidence.candidate_sha256,
                         evidence.node_sha256, evidence.node_key,
                         evidence.element_key, evidence.sample_sha256,
                         evidence.resolver_generation) ==
                        (self.catalog_sha256, self.candidate_sha256,
                         self.node_sha256, self.node_key, self.element_key,
                         self.sample_sha256, self.resolver_generation)
                    and type(self.native_target) is tuple and len(self.native_target) == 7
                    and type(self.native_target[0]) is int and self.native_target[0] > 0
                    and all(type(v) is int for v in self.native_target[1:4])
                    and all(type(v) is str for v in self.native_target[4:6])
                    and type(self.native_target[6]) is tuple
                    and len(self.native_target[6]) == 4
                    and all(type(v) is int for v in self.native_target[6]))
        except (AttributeError, TypeError, ValueError):
            return False


@dataclass(frozen=True, eq=False)
class PreparedTargetInspection:
    snapshot: InspectionTargetSnapshot = field(repr=False)
    artifacts: object = field(repr=False)
    launch_owner: object = field(repr=False)
    namespace_owner: object = field(repr=False)
    hands_owner: object = field(repr=False)
    coordinator: object = field(repr=False)
    budget_ms: int
    deadline: float
    prepared_digest: str = field(repr=False)
    launch_selector: str = field(repr=False)


@dataclass(frozen=True, eq=False)
class InspectionRequestContext:
    host_owner: object = field(repr=False)
    continuation_authority: object = field(repr=False)
    capability: object = field(repr=False)
    action_item: object = field(repr=False)
    operation: object = field(repr=False)
    launch_owner: object = field(repr=False)
    namespace_owner: object = field(repr=False)
    hands_owner: object = field(repr=False)
    coordinator: object = field(repr=False)
    request_id: str
    scope: str


@dataclass(frozen=True, eq=False)
class InspectionBinding:
    prepared: PreparedTargetInspection = field(repr=False)
    context: InspectionRequestContext = field(repr=False)
    request_id: str
    descriptor: bytes = field(repr=False)
    wire_ref: str
    action: object = field(repr=False)
    action_bytes: bytes = field(repr=False)


class InspectionRegistry:
    """Single owner registry; all authority checks use identity, never equality."""

    def __init__(self, hands_owner, *, clock=time.monotonic):
        self._hands = hands_owner
        self._clock = clock
        self._lock = threading.RLock()
        self._prepared = {}
        self._contexts = {}
        self._bindings = {}
        self._prepared_seals = {}
        self._context_seals = {}
        self._context_markers = {}
        self._binding_seals = {}
        self._reserved = set()
        self._binding_pending = set()
        self._retired = set()
        self._all_selectors = set()
        self._all_refs = set()

    def prepare(self, snapshot, artifacts, launch_owner, namespace_owner,
                coordinator, budget_ms):
        from .body_provisioning import ReviewedInspectionArtifacts
        if (type(snapshot) is not InspectionTargetSnapshot or not snapshot.valid()
                or type(artifacts) is not ReviewedInspectionArtifacts or artifacts._closed
                or type(budget_ms) is not int or not 0 < budget_ms <= 60000
                or launch_owner is None or namespace_owner is None or coordinator is None):
            raise ValueError('inspection_preparation_required')
        descriptor = dict(version='target-template-inspection:v1',
                          snapshot=snapshot.descriptor(), artifact_digest=artifacts.digest,
                          budget_ms=budget_ms)
        prepared = PreparedTargetInspection(snapshot, artifacts, launch_owner,
            namespace_owner, self._hands, coordinator, budget_ms,
            self._clock() + budget_ms / 1000, _digest(descriptor), secrets.token_hex(32))
        with self._lock:
            if prepared.launch_selector in self._all_selectors:
                raise ValueError('inspection_selector_collision')
            self._prepared[prepared.launch_selector] = prepared
            self._all_selectors.add(prepared.launch_selector)
            self._prepared_seals[id(prepared)] = self._prepared_seal(prepared)
        return prepared

    def _prepared_seal(self, prepared):
        snapshot = prepared.snapshot
        return (snapshot, snapshot.tracker, snapshot.epoch, snapshot.verified,
                snapshot.resolver_snapshot, snapshot.fixture_owner,
                _canonical(snapshot.descriptor()), prepared.artifacts,
                prepared.artifacts.digest, prepared.launch_owner,
                prepared.namespace_owner, prepared.hands_owner,
                prepared.coordinator, prepared.budget_ms, prepared.deadline,
                prepared.prepared_digest, prepared.launch_selector,
                prepared.artifacts.launch, prepared.artifacts.files,
                prepared.artifacts.inventory_path)

    def _prepared_sealed_local(self, prepared):
        try:
            sealed = self._prepared_seals.get(id(prepared))
            current = self._prepared_seal(prepared)
            return (type(prepared) is PreparedTargetInspection
                    and sealed is not None
                    and all(sealed[i] is current[i]
                            for i in (0,1,2,3,4,5,7,9,10,11,12,17,18))
                    and all(sealed[i] == current[i]
                            for i in (6,8,13,14,15,16,19))
                    and prepared.hands_owner is self._hands)
        except (AttributeError, TypeError, ValueError):
            return False

    def _prepared_valid(self, prepared):
        try:
            return (self._prepared_sealed_local(prepared)
                    and _digest(dict(version='target-template-inspection:v1',
                        snapshot=prepared.snapshot.descriptor(),
                        artifact_digest=prepared.artifacts.digest,
                        budget_ms=prepared.budget_ms)) == prepared.prepared_digest
                    and prepared.snapshot.valid()
                    and not prepared.artifacts._closed
                    and self._clock() < prepared.deadline)
        except (AttributeError, TypeError, ValueError):
            return False

    @staticmethod
    def _snapshot_epoch_live_local(prepared):
        # Only retained in-memory owner fields: no tracker lock, hashing or I/O
        # while the registry reservation is held.
        try:
            snapshot = prepared.snapshot
            tracker, verified, epoch = snapshot.tracker, snapshot.verified, snapshot.epoch
            return (not tracker.closed and tracker._inspection_epoch is epoch
                    and verified._inspection_epoch is epoch
                    and tracker.generation == epoch.generation
                    and tracker._inspection_verified.get(id(verified)) is verified)
        except (AttributeError, TypeError):
            return False

    def _context_seal(self, context):
        capability = context.capability
        return (context.host_owner, context.continuation_authority,
                context.capability, context.action_item, context.operation,
                context.launch_owner, context.namespace_owner,
                context.hands_owner, context.coordinator, context.request_id,
                context.scope, capability._issuer, capability._action,
                capability._owner, capability._generation,
                capability._restored)

    @staticmethod
    def _same_context_seal(sealed, current):
        return (all(sealed[i] is current[i] for i in range(9))
                and sealed[9:11] == current[9:11]
                and all(sealed[i] is current[i] for i in (11, 12, 13))
                and sealed[14:] == current[14:])

    def _context_valid(self, context):
        try:
            sealed = self._context_seals.get(id(context))
            current = self._context_seal(context)
            return (type(context) is InspectionRequestContext
                    and self._contexts.get(id(context)) is context
                    and sealed is not None
                    and self._same_context_seal(sealed, current)
                    and context.hands_owner is self._hands
                    and context.capability._issuer is context.continuation_authority
                    and context.capability._action is context.action_item)
        except (AttributeError, TypeError):
            return False

    def register_context(self, context):
        from body_continuation import _Capability
        if (type(context) is not InspectionRequestContext
                or type(context.capability) is not _Capability
                or context.capability._issuer is not context.continuation_authority
                or context.capability._action is not context.action_item
                or context.hands_owner is not self._hands
                or type(context.request_id) is not str
                or _REQUEST.fullmatch(context.request_id) is None
                or type(context.scope) is not str or not context.scope):
            raise ValueError('inspection_context_required')
        scope, request_id, marker = self._live_context(context)
        if scope != context.scope or request_id != context.request_id:
            raise ValueError('inspection_context_required')
        with self._lock:
            if id(context) in self._contexts or context.request_id in self._reserved:
                raise ValueError('inspection_context_used')
            self._contexts[id(context)] = context
            self._context_seals[id(context)] = self._context_seal(context)
            self._context_markers[id(context)] = marker
        return context

    @staticmethod
    def _live_context(context):
        # Both calls may enter the original Host/continuation DB. Never make
        # them while holding the inspection registry or Hands/Body pass lock.
        if (context.host_owner.host is not context.coordinator
                or context.host_owner.cap is not context.capability
                or context.host_owner.action is not context.action_item
                or context.host_owner.request != context.request_id
                or context.host_owner.scope != context.scope
                or context.coordinator.authority is not context.continuation_authority
                or context.coordinator.validate(context.host_owner) is False):
            raise ValueError('inspection_context_required')
        scope, request_id, marker = context.continuation_authority.request_identity(
            context.capability)
        if (type(scope) is not str or type(request_id) is not str
                or type(marker) is not str or not marker):
            raise ValueError('inspection_context_required')
        return scope, request_id, marker

    def _context_live(self, context, marker):
        try:
            return self._live_context(context) == (
                context.scope, context.request_id, marker)
        except Exception:
            return False

    def bind(self, request_id, prepared, context):
        try:
            return self._bind(request_id, prepared, context)
        except BaseException:
            # The first attempt consumes both originals whatever its outcome:
            # a refused selector or context never mints a later binding.
            self._consume(prepared, context)
            raise

    def _consume(self, prepared, context):
        with self._lock:
            if (type(prepared) is PreparedTargetInspection
                    and self._prepared.get(prepared.launch_selector) is prepared):
                del self._prepared[prepared.launch_selector]
                self._prepared_seals.pop(id(prepared), None)
            if (type(context) is InspectionRequestContext
                    and self._contexts.get(id(context)) is context):
                del self._contexts[id(context)]
                self._context_seals.pop(id(context), None)
                self._context_markers.pop(id(context), None)
                # Its request id was admitted at registration: a fresh prepared
                # plus a fresh context can never mint it later either.
                self._reserved.add(context.request_id)

    def _bind(self, request_id, prepared, context):
        from .body_provisioning import ReviewedInspectionArtifacts
        if (type(prepared) is not PreparedTargetInspection
                or type(context) is not InspectionRequestContext
                or type(request_id) is not str or _REQUEST.fullmatch(request_id) is None):
            raise ValueError('inspection_binding_required')
        with self._lock:
            marker = self._context_markers.get(id(context))
        if marker is None or not self._context_live(context, marker):
            raise ValueError('inspection_binding_required')
        with self._lock:
            if (self._prepared.get(prepared.launch_selector) is not prepared
                    or not self._context_valid(context)
                    or request_id != context.request_id or request_id in self._reserved
                    or request_id in self._binding_pending
                    or prepared.hands_owner is not self._hands
                    or prepared.launch_owner is not context.launch_owner
                    or prepared.namespace_owner is not context.namespace_owner
                    or prepared.coordinator is not context.coordinator
                    or self._clock() >= prepared.deadline
                    or type(prepared.artifacts) is not ReviewedInspectionArtifacts
                    or prepared.artifacts._closed):
                raise ValueError('inspection_binding_required')
            self._binding_pending.add(request_id)
        try:
            # Snapshot validation can hash catalog/sample files and enter the
            # tracker lock. It must never run under the registry lock.
            if (not self._prepared_valid(prepared)
                    or not self._context_live(context, marker)):
                raise ValueError('inspection_binding_required')
            with self._lock:
                if (request_id not in self._binding_pending
                        or self._prepared.get(prepared.launch_selector) is not prepared
                        or not self._prepared_sealed_local(prepared)
                        or not self._snapshot_epoch_live_local(prepared)
                        or not self._context_valid(context)
                        or self._context_markers.get(id(context)) != marker
                        or request_id in self._reserved
                        or prepared.artifacts._closed
                        or self._clock() >= prepared.deadline):
                    raise ValueError('inspection_binding_required')
            # Burn both objects and request id before anything can leave this lock.
                context_seal = self._context_seals[id(context)]
                context_marker = self._context_markers.pop(id(context))
                self._reserved.add(request_id)
                del self._prepared[prepared.launch_selector]
                del self._contexts[id(context)]
                del self._context_seals[id(context)]
                value = dict(request_id=request_id, tool='hands', op='run',
                    space_scope=self._hands.scope, device_scope='self',
                    route='body_target_inspection', capability='inspect_target_template',
                    prepared_digest=prepared.prepared_digest,
                    snapshot=prepared.snapshot.descriptor(),
                    launch_selector=prepared.launch_selector,
                    artifact_digest=prepared.artifacts.digest,
                    timeout_ms=prepared.budget_ms)
                canonical = _canonical(value)
                wire_ref = hashlib.sha256(canonical).hexdigest()
                from . import ActionSpec
                action = ActionSpec('inspect_target_template',
                    target={'kind': 'body_target_inspection', 'device': 'self'},
                    payload={'wire_ref': wire_ref}, timeout_sec=prepared.budget_ms / 1000)
                action_bytes = _canonical(dict(capability=action.capability,
                    target=action.target, payload=action.payload,
                    timeout_sec=action.timeout_sec))
                binding = InspectionBinding(prepared, context, request_id, canonical,
                                            wire_ref, action, action_bytes)
                self._bindings[request_id] = binding
                self._all_refs.add(wire_ref)
                self._binding_seals[id(binding)] = (binding.prepared,
                    binding.context, binding.request_id, binding.descriptor,
                    binding.wire_ref, binding.action, binding.action_bytes,
                    context_seal, context_marker)
                return binding
        finally:
            with self._lock:
                self._binding_pending.discard(request_id)

    def valid(self, binding):
        if type(binding) is not InspectionBinding:
            return False
        with self._lock:
            try:
                action_bytes = _canonical(dict(capability=binding.action.capability,
                    target=binding.action.target, payload=binding.action.payload,
                    timeout_sec=binding.action.timeout_sec))
                sealed = self._binding_seals.get(id(binding))
                local = (self._bindings.get(binding.request_id) is binding
                    and sealed is not None
                    and sealed[0] is binding.prepared
                    and sealed[1] is binding.context
                    and sealed[5] is binding.action
                    and sealed[2:5] == (binding.request_id, binding.descriptor,
                                        binding.wire_ref)
                    and sealed[6] == binding.action_bytes
                    and self._same_context_seal(sealed[7],
                                                self._context_seal(binding.context))
                    and binding.request_id not in self._retired
                    and action_bytes == binding.action_bytes
                    and hashlib.sha256(binding.descriptor).hexdigest() == binding.wire_ref)
                marker = sealed[8] if sealed is not None and len(sealed) == 9 else None
            except (AttributeError, TypeError, ValueError):
                return False
        if (not local or marker is None
                or not self._context_live(binding.context, marker)
                or not self._prepared_valid(binding.prepared)):
            return False
        with self._lock:
            return (self._bindings.get(binding.request_id) is binding
                    and binding.request_id not in self._retired
                    and self._binding_seals.get(id(binding)) is sealed)

    def lookup(self, request_id, wire_ref):
        with self._lock:
            binding = self._bindings.get(request_id)
        if (binding is None or type(wire_ref) is not str
                or binding.wire_ref != wire_ref or not self.valid(binding)):
            return None
        return binding

    def is_inspection_ref(self, value):
        with self._lock:
            return (type(value) is str
                    and (value in self._all_selectors or value in self._all_refs))

    def retire(self, binding):
        if type(binding) is not InspectionBinding:
            return
        with self._lock:
            if self._bindings.get(binding.request_id) is binding:
                self._retired.add(binding.request_id)


@dataclass(frozen=True, eq=False)
class CapturedTargetFrame:
    origin: tuple[int, int]
    width: int
    height: int
    stride: int
    start_qpc: int
    end_qpc: int
    pixels: bytes = field(repr=False)


@dataclass(frozen=True, eq=False)
class _InspectionPreparation:
    action: object = field(repr=False)
    binding: InspectionBinding = field(repr=False)
    authorized: object = field(repr=False)


class _FrameAssembler:
    """One strict top-down BGRA transfer; never logs or persists pixel bytes."""

    def __init__(self, generation, request_id, descriptor_digest):
        self._base = dict(v=1, generation=generation, seq=1,
                          request_id=request_id, descriptor_digest=descriptor_digest)
        self._total = None
        self._size = None
        self._hash = None
        self._origin = None
        self._qpc = None
        self._buffer = bytearray()
        self._chunks = 0

    def _bound(self, packet, kind, additional):
        if (type(packet) is not dict or set(packet) != set(self._base) | {'kind'} | additional
                or packet.get('kind') != kind
                or any(type(packet.get(key)) is not type(value) or packet[key] != value
                       for key, value in self._base.items())):
            raise ValueError('inspection_frame_binding')

    def begin(self, packet):
        self._bound(packet, 'frame_begin', {'origin', 'width', 'height', 'stride',
            'total', 'start_qpc', 'end_qpc', 'sha256'})
        if self._total is not None:
            raise ValueError('inspection_frame_duplicate')
        width, height, stride, total = (packet[k] for k in ('width','height','stride','total'))
        origin = packet['origin']
        start, end = packet['start_qpc'], packet['end_qpc']
        sha = packet['sha256']
        if (any(type(v) is not int for v in (width,height,stride,total,start,end))
                or not 1 <= width <= 1024 or not 1 <= height <= 1024
                or stride != width * 4 or total != stride * height
                or type(origin) is not list or len(origin) != 2
                or any(type(v) is not int for v in origin)
                or not 0 <= start <= end or type(sha) is not str
                or _HEX64.fullmatch(sha) is None):
            raise ValueError('inspection_frame_shape')
        self._total, self._size, self._hash = total, (width,height,stride), sha
        self._origin, self._qpc = tuple(origin), (start,end)

    def chunk(self, packet):
        self._bound(packet, 'frame_chunk', {'offset', 'data'})
        if (self._total is None or type(packet['offset']) is not int
                or packet['offset'] != len(self._buffer)
                or type(packet['data']) is not str or self._chunks >= 1024):
            raise ValueError('inspection_frame_order')
        try:
            data = base64.b64decode(packet['data'], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError('inspection_frame_encoding') from exc
        if (not data or len(data) > 4096
                or base64.b64encode(data).decode('ascii') != packet['data']
                or len(self._buffer) + len(data) > self._total):
            raise ValueError('inspection_frame_size')
        self._buffer.extend(data)
        self._chunks += 1

    def finish(self):
        if (self._total is None or len(self._buffer) != self._total
                or hashlib.sha256(self._buffer).hexdigest() != self._hash):
            raise ValueError('inspection_frame_incomplete')
        width,height,stride = self._size
        start,end = self._qpc
        return CapturedTargetFrame(self._origin,width,height,stride,start,end,
                                   bytes(self._buffer))


_RETAINED_INSPECTIONS = []  # Exact workers/handles survive an UNKNOWN result.


class BodyInspectionCohort:
    """Single passive native child with one admitted capture and exact drain."""

    def __init__(self, artifacts):
        from .body_process import BodyProcessCohort
        from .body_provisioning import ReviewedInspectionArtifacts
        if type(artifacts) is not ReviewedInspectionArtifacts or artifacts._closed:
            raise ValueError('reviewed_inspection_artifacts_required')
        # Reuse the established Windows handle owner without its twin protocol.
        self._owner = BodyProcessCohort()
        self._artifacts = artifacts
        self._lease = False
        self._running = False
        self._closed = False
        self._drain_ack = False
        self._process_exit = False
        self._inspect_possible = False
        self._frame_started = False
        self._frame_complete = False
        self._frame_invalid = False
        self._frame_assembler = None
        self._launch_attempted = False
        self._published_pair = None
        self._channel = None
        self._process = None
        self._parent_handle = None
        self._job_handle = None
        self._ownership_uncertain = False
        self._gate = None
        self._ticket = None
        self._diagnostic = {'phase': 'idle', 'cleanup_pending': False}
        self._lock = threading.RLock()

    @property
    def generation(self):
        return self._owner.generation

    def diagnostic_snapshot(self):
        with self._lock:
            return dict(self._diagnostic)

    def _phase(self, value):
        with self._lock:
            self._diagnostic['phase'] = value

    def drained(self):
        with self._lock:
            return (self._closed and not self._owner._handles
                    and not self._owner._cleanup_pending and self._ticket is None)

    def retire(self):
        # The native command owner performs all I/O and join work. Cancellation
        # only closes admission, without waiting for PrintWindow or pipe I/O.
        self._owner._retired.set()
        if self._gate is not None:
            self._gate.revoke()

    def _authorized(self, binding, authorized):
        if (self._owner._retired.is_set() or authorized() is not True
                or not binding.prepared.snapshot.valid()
                or self._artifacts._closed):
            raise ValueError('owner_word_required')
        from instruments.body.core.hands_runtime import _inspection_target
        snapshot = binding.prepared.snapshot
        if _inspection_target(snapshot.native_target[0]) != snapshot.native_target:
            raise ValueError('target_changed')

    def _target_current(self, binding):
        from instruments.body.core.hands_runtime import _inspection_target
        native = binding.prepared.snapshot.native_target
        try:
            return _inspection_target(native[0]) == native
        except Exception:
            return False

    def _packet(self, channel, value, deadline, *, cancellation=None):
        from .body_process import _frame
        self._owner._os.write(channel[1], _frame(value), deadline,
                              self._owner._retired if cancellation is None else cancellation)

    def _receive(self, channel, deadline, *, cancellation=None, terminal=False):
        from .body_process import _decode
        reader = (self._owner._os.read_terminal_frame if terminal
                  else self._owner._os.read_frame)
        if terminal:
            return _decode(reader(channel[0], deadline, cancellation))
        return _decode(reader(channel[0], deadline,
                              self._owner._retired if cancellation is None else cancellation))

    def _start(self, binding, authorized):
        from pathlib import Path
        from .body_process import _LaunchSpec, _identity, _ACCESS
        owner, osapi = self._owner, self._owner._os
        self._authorized(binding, authorized)
        self._phase('parent_open')
        parent = osapi.open_parent()
        self._parent_handle = parent
        self._ownership_uncertain = True
        owner._own(parent)
        self._ownership_uncertain = False
        parent_identity = _identity(osapi.identity(parent))
        job = osapi.create_job()
        self._job_handle = job
        self._ownership_uncertain = True
        owner._job = owner._own(job)
        self._ownership_uncertain = False
        channel = osapi.create_channel()
        self._channel = channel
        self._ownership_uncertain = True
        for handle in channel:
            owner._own(handle)
        owner._channels.append(channel)
        self._ownership_uncertain = False
        spec = self._artifacts.launch[0]
        environment = osapi.controlled_environment()
        if spec.argv != ('--koan-body-target-inspection-v1',):
            raise ValueError('inspection_launch_selector')
        launch = _LaunchSpec(spec.executable, (),
            '--koan-body-target-inspection-v1', environment,
            str(Path(spec.executable).parent))
        self._authorized(binding, authorized)
        self._phase('child_start')
        def publish(process, thread):
            # Retain the exact pair before list growth or any other fallible
            # post-CreateProcess continuation. The launch owner never retries.
            self._published_pair = (process, thread)
            self._process = process
            self._ownership_uncertain = True
            owner._own(process)
            owner._own(thread)
            owner._children.append((process, thread))
            self._ownership_uncertain = False
        self._launch_attempted = True
        process, thread = osapi.spawn_suspended(launch, channel[2:], parent,
                                                publish=publish)
        if self._published_pair != (process, thread):
            raise ValueError('spawn_publication')
        owner._close(channel[2])
        owner._close(channel[3])
        osapi.assign(owner._job, process)
        child_identity = _identity(osapi.identity(process))
        if any(child_identity[k] != parent_identity[k]
               for k in ('session_id', 'sid', 'authentication_luid')):
            raise ValueError('process_identity')
        self._authorized(binding, authorized)
        osapi.resume(thread)
        descriptor = binding.wire_ref
        deadline = min(binding.prepared.deadline, time.monotonic() + 5)
        hello = dict(v=1, kind='hello', generation=self.generation,
                     role='inspection', parent=parent_identity, child=child_identity,
                     descriptor_digest=descriptor, inventory_digest=self._artifacts.digest,
                     manifest_path=self._artifacts.inventory_path)
        self._phase('hello')
        self._packet(channel, hello, deadline)
        ready = self._receive(channel, deadline)
        expected = dict(v=1, kind='ready', generation=self.generation,
                        role='inspection', child=child_identity,
                        descriptor_digest=descriptor, inventory_digest=self._artifacts.digest)
        if ready != expected or type(ready) is not dict or type(ready.get('v')) is not int:
            raise ValueError('bootstrap_identity')
        self._authorized(binding, authorized)
        target = binding.prepared.snapshot.native_target
        c,w,k,*_ = osapi._load()
        target_process = osapi._ok(k.OpenProcess(_ACCESS, False, target[1]))
        self._target_handle_original = target_process
        self._ownership_uncertain = True
        owner._own(target_process)
        self._ownership_uncertain = False
        if _identity(osapi.identity(target_process)) != dict(
                pid=target[1], creation_filetime=target[2], session_id=target[3],
                sid=target[4], authentication_luid=target[5]):
            raise ValueError('target_changed')
        target_handle = osapi.duplicate_peer(target_process, process)
        owner._close(target_process)
        self._phase('ready')
        return channel, process, target_handle

    def _capture(self, binding, channel, target_handle, authorized):
        owner = self._owner
        snapshot = binding.prepared.snapshot
        # Parent gate is a child of the original tracker gate. Ticket stays
        # charged through native worker drain and actual child exit.
        parent_gate = snapshot.tracker._capture_gate
        self._gate = type(parent_gate)(parent_gate)
        self._authorized(binding, authorized)
        self._ticket = self._gate.admit()
        native = snapshot.native_target
        request = dict(v=1, kind='inspect', generation=self.generation, seq=1,
            request_id=binding.request_id, descriptor_digest=binding.wire_ref,
            target_handle=target_handle, hwnd=native[0],
            target=dict(pid=native[1], creation_filetime=native[2],
                        session_id=native[3], sid=native[4],
                        authentication_luid=native[5]), rect=list(native[6]),
            budget_ms=binding.prepared.budget_ms)
        deadline = binding.prepared.deadline
        self._authorized(binding, authorized)
        self._inspect_possible = True  # uncertain partial write counts as admission
        self._phase('inspect')
        self._packet(channel, request, deadline)
        assembler = _FrameAssembler(self.generation, binding.request_id, binding.wire_ref)
        self._frame_assembler = assembler
        first = self._receive(channel, deadline)
        if (type(first) is dict and first.get('kind') == 'capture_error'
                and first == dict(v=1, kind='capture_error', generation=self.generation,
                                  seq=1, request_id=binding.request_id,
                                  descriptor_digest=binding.wire_ref,
                                  code='capture_failed')):
            self._frame_invalid = True
            raise ValueError('capture_failed')
        assembler.begin(first)
        self._frame_started = True
        while len(assembler._buffer) < assembler._total:
            assembler.chunk(self._receive(channel, deadline))
        frame = assembler.finish()
        self._frame_complete = True
        if (frame.origin != native[6][:2]
                or (frame.width, frame.height) != native[6][2:]):
            raise ValueError('target_changed')
        self._authorized(binding, authorized)
        from importlib import import_module
        package = type(snapshot.tracker).__module__.rsplit('.', 1)[0]
        observer = import_module(package + '.body_target_observer')
        result = observer.observe_pixels_once(snapshot.resolver_snapshot.sample,
            frame.pixels, frame.width, frame.height, origin=frame.origin,
            cancelled=lambda: owner._retired.is_set(), gate=self._gate)
        del frame
        self._authorized(binding, authorized)
        if type(result) is not dict or type(result.get('found')) is not bool:
            raise ValueError('observer_result')
        return result['found']

    def _stop(self, binding, channel, process):
        from .body_process import _QUARANTINE
        from threading import Event
        if channel is None or process is None or _QUARANTINE:
            raise ValueError('cleanup_pending')
        command = dict(v=1, kind='revoke', generation=self.generation,
                       seq=1, descriptor_digest=binding.wire_ref)
        deadline = max(time.monotonic() + 2, binding.prepared.deadline + 2)
        self._phase('revoke')
        self._packet(channel, command, deadline, cancellation=Event())
        late_count = 0
        while True:
            reply = self._receive(channel, deadline, cancellation=Event())
            if type(reply) is dict and reply.get('kind') in (
                    'frame_begin', 'frame_chunk', 'capture_error'):
                # A capture already admitted before revoke may finish. Its
                # bytes have no authority after revoke, but still must drain.
                late_count += 1
                if late_count > 1025:
                    raise ValueError('late_frame_bound')
                if reply['kind'] == 'frame_begin':
                    if (self._frame_started or self._frame_complete
                            or self._frame_invalid):
                        self._frame_invalid = True
                        # Still validate the bound packet and continue toward
                        # native drain; it can never restore public success.
                        _FrameAssembler(self.generation, binding.request_id,
                                        binding.wire_ref).begin(reply)
                    else:
                        self._frame_assembler = _FrameAssembler(self.generation,
                            binding.request_id, binding.wire_ref)
                        self._frame_assembler.begin(reply)
                        self._frame_started = True
                elif reply['kind'] == 'frame_chunk':
                    late = self._frame_assembler
                    if self._frame_complete or self._frame_invalid:
                        self._frame_invalid = True
                        _FrameAssembler(self.generation, binding.request_id,
                                        binding.wire_ref)._bound(reply,
                                            'frame_chunk', {'offset', 'data'})
                    elif late is not None and late._total is not None:
                        late.chunk(reply)
                        if len(late._buffer) == late._total:
                            late.finish()
                            self._frame_complete = True
                    else:
                        self._frame_invalid = True
                        _FrameAssembler(self.generation, binding.request_id,
                                        binding.wire_ref)._bound(reply,
                                            'frame_chunk', {'offset', 'data'})
                        offset, encoded = reply['offset'], reply['data']
                        if (type(offset) is not int or not 0 <= offset < 4194304
                                or type(encoded) is not str):
                            raise ValueError('late_frame_shape')
                        try:
                            raw = base64.b64decode(encoded, validate=True)
                        except (binascii.Error, ValueError) as exc:
                            raise ValueError('late_frame_shape') from exc
                        if (not 0 < len(raw) <= 4096
                                or base64.b64encode(raw).decode('ascii') != encoded):
                            raise ValueError('late_frame_shape')
                else:
                    if self._frame_started or self._frame_complete:
                        self._frame_invalid = True
                    _FrameAssembler(self.generation, binding.request_id,
                                    binding.wire_ref)._bound(reply,
                                        'capture_error', {'code'})
                    if reply['code'] != 'capture_failed':
                        raise ValueError('late_frame_shape')
                continue
            if (type(reply) is not dict or set(reply) != set(command)
                    or reply.get('v') != 1 or type(reply.get('v')) is not int
                    or reply.get('generation') != self.generation
                    or reply.get('seq') != 1
                    or reply.get('descriptor_digest') != binding.wire_ref):
                raise ValueError('drain_binding')
            if reply['kind'] == 'stopping':
                continue
            if reply['kind'] != 'drained':
                raise ValueError('drain_binding')
            self._drain_ack = True
            break
        self._phase('process_wait')
        if self._owner._os.wait(process, max(0, deadline-time.monotonic())) is not True:
            raise ValueError('process_exit_unconfirmed')
        self._process_exit = True

    def _stop_before_inspect(self):
        # No inspect command could have reached the child. Termination is safe
        # here, but only an actual wait proves exit. An uncertain CreateProcess
        # exception has no process handle and remains retained UNKNOWN.
        if not self._launch_attempted:
            self._process_exit = True
            return
        process = self._process
        if process is None:
            raise ValueError('launch_outcome_unknown')
        self._owner._os.terminate(process)
        if self._owner._os.wait(process, 2.0) is not True:
            raise ValueError('process_exit_unconfirmed')
        self._process_exit = True

    def _close_proven(self):
        owner = self._owner
        if self._ownership_uncertain:
            raise ValueError('ownership_publication_unknown')
        for handle in list(reversed(owner._handles)):
            owner._close(handle)
        if owner._handles or owner._cleanup_pending or owner._os.cleanup_pending:
            raise ValueError('cleanup_pending')
        if self._ticket is not None:
            self._ticket.__exit__(None, None, None)
            self._ticket = None
        if self._lease:
            self._artifacts._release()
            self._lease = False
        with self._lock:
            self._closed = True
            self._diagnostic['cleanup_pending'] = False

    def _retain_unknown(self):
        from .body_process import _QUARANTINE
        with self._lock:
            self._diagnostic['cleanup_pending'] = True
            self._diagnostic['phase'] = 'unknown'
        self._owner._cleanup_pending = True
        if self not in _RETAINED_INSPECTIONS:
            _RETAINED_INSPECTIONS.append(self)
        if not _QUARANTINE:
            _QUARANTINE.append(dict(generation=self.generation,
                artifacts=self._artifacts, backend=self._owner._os,
                handles=list(self._owner._handles), observer_cleanup_owner=True))

    def execute(self, binding, *, authorized):
        from . import VerificationResult
        from .body_process import _QUARANTINE, _ALLOCATION_GATE
        from .body_provisioning import ReviewedInspectionArtifacts
        if (type(binding) is not InspectionBinding or binding.prepared.artifacts is not self._artifacts
                or type(self._artifacts) is not ReviewedInspectionArtifacts):
            return VerificationResult(False, 'route_required', evidence={'applied': False})
        with self._lock:
            if self._running or self._closed or self._owner._retired.is_set():
                return VerificationResult(False, 'cohort_retired', evidence={'applied': False})
            self._running = True
        found = None
        terminal_authorized = False
        error = 'production_step_failed'
        try:
            self._authorized(binding, authorized)
            with _ALLOCATION_GATE:
                if _QUARANTINE:
                    raise ValueError('cleanup_pending')
            self._artifacts._acquire()
            self._lease = True
            channel, process, target_handle = self._start(binding, authorized)
            found = self._capture(binding, channel, target_handle, authorized)
        except Exception as exc:
            safe = {'owner_word_required', 'cleanup_pending', 'cohort_retired',
                    'capture_failed', 'target_changed'}
            error = str(exc) if str(exc) in safe else 'production_step_failed'
        finally:
            self.retire()
            try:
                if self._inspect_possible:
                    if self._channel is None or self._process is None:
                        raise ValueError('partial_start')
                    self._stop(binding, self._channel, self._process)
                    terminal_authorized = (found is not None
                        and not self._frame_invalid and authorized() is True
                        and binding.prepared.snapshot.valid()
                        and self._gate is not None
                        and self._gate.parent.current()
                        and self._target_current(binding)
                        and time.monotonic() < binding.prepared.deadline)
                else:
                    self._stop_before_inspect()
                self._close_proven()
                binding.prepared.snapshot.tracker._release_inspection(
                    binding.prepared.snapshot.verified)
            except Exception:
                self._retain_unknown()
            # No frame byte has a use past this point, while the cohort itself
            # may stay referenced as a witness or as retained UNKNOWN custody.
            self._frame_assembler = None
            with self._lock:
                self._running = False
        if not self.drained():
            return VerificationResult(False, 'cleanup_pending', evidence={'applied': False,
                                                           'cleanup_pending': True})
        if found is None or not terminal_authorized or not self._drain_ack or not self._process_exit:
            return VerificationResult(False, error, evidence={'applied': False})
        return VerificationResult(True, 'verified', evidence={'applied': False,
            'target_alive': True, 'identity_match': True, 'found': found})
