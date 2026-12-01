"""Private v2 process supervisor; no callback backend can supply attestation."""
from __future__ import annotations

import time
import threading
import re
from pathlib import Path

from . import VerificationResult
from .body_authorization import body_arguments, binding_digest
from .body_process import (BodyProcessCohort, _LaunchSpec, _ALLOCATION_GATE,
                           _QUARANTINE, _frame, _decode, _identity)
from .body_provisioning import ReviewedArtifacts

SELECTOR = '--koan-body-bootstrap-v2'
_DIAGNOSTIC_ERRORS = frozenset({
    'owner_word_required', 'cleanup_pending', 'cohort_retired', 'process_exit',
    'process_identity', 'bootstrap_identity', 'production_deadline',
    'observer_heartbeat', 'protocol_result', 'protocol_relay', 'relay_capacity',
    'execution_result', 'sender_exit_unconfirmed', 'observer_exit',
    'cleanup_deadline', 'cleanup_unconfirmed', 'cancelled', 'deadline',
    'bootstrap_failure', 'sender_failure',
})
_NATIVE_PHASES = frozenset({'channels', 'hello', 'identity', 'artifact_authority', 'broker_start',
                            'artifact_recheck', 'ready_send', 'command_loop'})
_NATIVE_ERRORS = frozenset({'inventory_mismatch', 'inventory_schema', 'inventory_duplicate',
    'artifact_path', 'artifact_reparse', 'loaded_artifact_unpinned', 'loaded_artifact_mismatch',
    'dynamic_assembly', 'artifact_load_failure', 'identity', 'peer_handle', 'role', 'native_failure',
    'process_handle', 'inherited_pipe', 'pipe_rights', 'metadata_cleanup_pending',
    'overlapped_pipe_rights', 'platform_or_cleanup_pending'})
_NATIVE_EXCEPTION_TYPES = frozenset({'InvalidDataException', 'Win32Exception', 'IOException',
                                    'ArgumentException', 'InvalidOperationException', 'Exception'})
_REPORT_CODES = frozenset({'journal_unavailable', 'eyes_blind', 'window_not_ready', 'target_covered',
    'target_ambiguous', 'target_not_found', 'effect_not_seen', 'layout_not_switched', 'no_reaction',
    'screen_geometry', 'focus_changed', 'person_took_over', 'target_window_mismatch', 'target_moved',
    'unsupported_layout_switch', 'input_error', 'deadline_missed',
    'action_blocked', 'action_unverified', 'physical_input_conflict', 'redacted'})
_BROKER_OPS = frozenset({'heartbeat', 'bind_target', 'enroll', 'pulse', 'cleanup_pulse', 'arm',
                         'state', 'disarm', 'presend', 'cleanup', 'revoke', 'stop', 'abandon'})
_BROKER_ERRORS = frozenset({'terminal', 'enrollment', 'arm', 'unknown_observer', 'unknown_op',
    'already_bound', 'target_identity', 'target_process', 'rect', 'target_window', 'target_replaced',
    'capture_excluded', 'target_size', 'target_changed', 'capture_pending', 'capture_size',
    'capture_failed', 'capture_surface_unavailable', 'region_outside_target', 'presend',
    'cleanup_unowned', 'release_unowned', 'cleanup_pending', 'deadline', 'abandon_refused'})
_STOP_REASONS = frozenset({'none', 'requested', 'watchdog_peer', 'watchdog_contact', 'watchdog_error',
    'pending_deadline', 'process_dead', 'capture_pending', 'hook_unmarked', 'hook_physical',
    'hook_foreign_tag', 'hook_unowned_release', 'hook_unreserved', 'hook_early', 'hook_late', 'hook_target',
    'hook_mismatch', 'hook_exception', 'dispatch_failed', 'emergency_send_failed', 'owner_failure'})


def _diagnostic_exception(exc):
    # Exception messages may contain paths, window content or other owner data.
    # Only exact local protocol codes and fixed built-in type names survive.
    error = exc.args[0] if len(exc.args) == 1 and type(exc.args[0]) is str else None
    name = type(exc).__name__
    winerror = getattr(exc, 'winerror', None)
    return dict(error=error if error in _DIAGNOSTIC_ERRORS else 'redacted',
                exception_type=name if type(exc) in {
                    ValueError, TimeoutError, OSError, PermissionError,
                    FileNotFoundError, BrokenPipeError, RuntimeError,
                } else 'Exception',
                winerror=winerror if type(winerror) is int and 0 <= winerror <= 65535 else None)


class BodyProductionCohort(BodyProcessCohort):
    """A single terminal production generation, created only by local composition."""
    def __init__(self, artifacts):
        if type(artifacts) is not ReviewedArtifacts or artifacts._closed:
            raise ValueError('reviewed_artifacts_required')
        super().__init__()
        self._artifacts = artifacts
        self._identities = []
        self._parent = None
        self._sequence = [0, 0]
        self._observer_ready = False
        self._observer_activated = False
        self._observer_pending = []
        self._unforwarded = {}
        self._sender_unconfirmed = False
        self._run_started = False
        self._heartbeat_at = 0
        self._revoke_command = None
        self._terminal_owner = None
        self._terminal_receipt = False
        self._terminal_reaped = False
        self._artifact_lease = False
        self._running = threading.Event()
        self._diagnostic_lock = threading.Lock()
        self._diagnostic = dict(generation=self.generation, phase='idle', error=None,
                                exception_type=None, winerror=None)

    def diagnostic_snapshot(self):
        """Private bounded local diagnostics; never transport evidence."""
        with self._diagnostic_lock:
            return dict(self._diagnostic)

    def _phase(self, value):
        with self._diagnostic_lock:
            self._diagnostic['phase'] = value

    def _record_error(self, exc):
        with self._diagnostic_lock:
            self._diagnostic.update(_diagnostic_exception(exc))

    def _bootstrap_failure(self, reply):
        keys = {'v', 'kind', 'generation', 'role', 'phase', 'error', 'exception_type', 'winerror'}
        if (type(reply) is not dict or set(reply) != keys or type(reply['v']) is not int
                or reply['v'] != 2 or reply['kind'] != 'bootstrap_failure'
                or type(reply['phase']) is not str
                or (reply['generation'] != self.generation and not (
                    reply['generation'] == '' and reply['phase'] in {'channels', 'hello'}))
                or reply['role'] != 'observer'
                or type(reply['phase']) is not str or reply['phase'] not in _NATIVE_PHASES
                or type(reply['error']) is not str or reply['error'] not in _NATIVE_ERRORS
                or type(reply['exception_type']) is not str or reply['exception_type'] not in _NATIVE_EXCEPTION_TYPES
                or not (reply['winerror'] is None or type(reply['winerror']) is int
                        and 0 <= reply['winerror'] <= 65535)):
            raise ValueError('bootstrap_identity')
        with self._diagnostic_lock:
            self._diagnostic.update({f'native_{key}': reply[key]
                                     for key in ('phase', 'error', 'exception_type', 'winerror')})
        raise ValueError('bootstrap_failure')

    def _sender_failure(self, reply, *, terminal=True):
        phases = {'command', 'validate', 'imports', 'module_audit', 'marks', 'enroll',
                  'desktop', 'target', 'bind_target', 'player', 'result', 'input_pulse',
                  'input_encode', 'input_presend', 'input_send', 'input_echo', 'input_pointer'}
        errors = {'sender_failed', 'action', 'script', 'unsupported_script', 'unsupported_expectation',
            'action_digest', 'unreviewed_module', 'revoked_or_expired', 'observer_refused', 'stale_frame',
            'arm_failed', 'effect_not_seen', 'effect_timeout', 'target_changed', 'presend_ack',
            'presend_expired', 'send_uncertain', 'echo_missing', 'echo_late', 'pointer_not_seen', 'hand_not_seen',
            'target_identity', 'target_scope', 'command', 'run_args'}
        types = {'ValueError', 'TypeError', 'KeyError', 'AttributeError', 'ImportError',
                 'ModuleNotFoundError', 'OSError', 'PermissionError', 'FileNotFoundError',
                 'BrokenPipeError', 'RuntimeError', 'Exception'}
        if (type(reply) is not dict or set(reply) != {
                'v', 'kind', 'generation', 'sequence', 'phase', 'error', 'exception_type', 'winerror'}
                or type(reply['v']) is not int or reply['v'] != 2 or reply['kind'] != 'sender_failure'
                or reply['generation'] != self.generation
                or type(reply['sequence']) is not int or reply['sequence'] != 1
                or type(reply['phase']) is not str or reply['phase'] not in phases
                or type(reply['error']) is not str or reply['error'] not in errors
                or type(reply['exception_type']) is not str or reply['exception_type'] not in types
                or not (reply['winerror'] is None or type(reply['winerror']) is int
                        and 0 <= reply['winerror'] <= 65535)):
            raise ValueError('protocol_result')
        with self._diagnostic_lock:
            self._diagnostic.update({f'sender_{key}': reply[key]
                                     for key in ('phase', 'error', 'exception_type', 'winerror')})
        if terminal:
            raise ValueError('sender_failure')

    def drained(self):
        if not self._running.is_set():
            self._recover_terminal()
        return not self._handles and not self._cleanup_pending

    def retire(self):
        # The executing owner alone drains native reservations. Concurrent
        # cancellation only latches; it must never tear down the broker first.
        self._retired.set()
        if self._running.is_set():
            return
        if self._terminal_reaped:
            return
        if self._terminal_owner is not None:
            self._recover_terminal()
            return
        if self._observer_activated and self._children:
            self._stop_sender()
            self._revoke_native()
            self._retain_terminal()
            self._children[:] = [pair for pair in self._children
                                 if pair[0] not in self._confirmed_exits]
        super().retire()

    def _authorized(self, authorized):
        self._check()
        if self._artifacts._closed or authorized() is not True:
            raise ValueError('owner_word_required')
        if self._parent is not None:
            if not self._os.alive(self._parent):
                raise ValueError('process_exit')
            for (process, _), identity in zip(self._children, self._identities):
                if not self._os.alive(process) or self._os.identity(process) != identity:
                    raise ValueError('process_exit')

    def _start(self, authorized):
        self._phase('parent_open')
        self._authorized(authorized)
        self._parent = self._own(self._os.open_parent())
        parent_identity = _identity(self._os.identity(self._parent))
        self._job = self._own(self._os.create_job())
        environment = self._os.controlled_environment()
        for spec in self._artifacts.launch:
            self._phase('observer_launch' if spec.role == 'observer' else 'sender_launch')
            self._authorized(authorized)
            channel = self._os.create_channel()
            for handle in channel:
                self._own(handle)
            self._channels.append(channel)
            process, thread = self._os.spawn_suspended(
                _LaunchSpec(spec.executable, spec.argv, SELECTOR, environment,
                            str(Path(spec.executable).parent)), channel[2:], self._parent)
            self._own(process)
            self._own(thread)
            self._children.append((process, thread))
            self._close(channel[2])
            self._close(channel[3])
            # Parent death kills the sender; the observer must survive long
            # enough to observe that exit and drain its reserved releases.
            if spec.role == 'sender':
                self._os.assign(self._job, process)
            identity = _identity(self._os.identity(process))
            if any(identity[key] != parent_identity[key] for key in ('session_id', 'sid', 'authentication_luid')):
                raise ValueError('process_identity')
            self._identities.append(identity)
        peers = [self._os.duplicate_peer(self._children[1-i][0], process)
                 for i, (process, _) in enumerate(self._children)]
        self._phase('children_resume')
        for _, thread in self._children:
            self._authorized(authorized)
            self._os.resume(thread)
        deadline = time.monotonic() + 5
        for i, channel in enumerate(self._channels):
            self._phase('observer_hello' if i == 0 else 'sender_hello')
            self._authorized(authorized)
            hello = dict(v=2, kind='hello', generation=self.generation,
                         parent=parent_identity, child=self._identities[i],
                         peer=self._identities[1-i], peer_handle=peers[i],
                         role=self._artifacts.launch[i].role, inventory=self._artifacts.digest,
                         manifest_path=self._artifacts.inventory_path)
            if i == 0:
                # A partial hello write can activate native authority even if
                # ready is lost. From this point generic termination is unsafe.
                self._observer_activated = True
            self._os.write(channel[1], _frame(hello), deadline, self._retired)
        for i, channel in enumerate(self._channels):
            self._phase('observer_ready' if i == 0 else 'sender_ready')
            reply = self._receive(i, deadline, authorized)
            if i == 0 and type(reply) is dict and reply.get('kind') == 'bootstrap_failure':
                self._bootstrap_failure(reply)
            expected = dict(v=2, kind='identity', generation=self.generation,
                            child=self._identities[i], role=self._artifacts.launch[i].role,
                            inventory=self._artifacts.digest, status='ready')
            if type(reply) is not dict or type(reply.get('v')) is not int or reply != expected:
                raise ValueError('bootstrap_identity')
            if i == 0:
                self._observer_ready = True
            self._authorized(authorized)

    def _command(self, index, op, args, deadline, authorized):
        self._authorized(authorized)
        self._sequence[index] += 1
        packet = dict(v=2, kind='command', generation=self.generation,
                      sequence=self._sequence[index], op=op, args=args)
        channel = self._channels[index]
        if index == 0:
            self._observer_pending.append(packet)
        self._os.write(channel[1], _frame(packet), deadline, self._retired)
        return packet

    def _receive(self, index, deadline, authorized):
        handle = self._channels[index][0]
        if self._os.available_frame(handle):
            return self._read_available_frame(handle)
        def service():
            self._authorized(authorized)
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError('production_deadline')
            if index == 1 and self._observer_ready and now - self._heartbeat_at >= .5:
                heartbeat = self._command(0, 'heartbeat', {'budget_ms': 1000}, deadline, authorized)
                answer = self._result(self._receive(0, deadline, authorized), heartbeat)
                if not answer['ok'] or answer['data'].get('status') != 'alive':
                    raise ValueError('observer_heartbeat')
                self._heartbeat_at = time.monotonic()
        return _decode(self._os.await_frame(handle, deadline, self._retired, service))

    def _read_available_frame(self, handle, *, retained=False):
        # Peek has established that the entire bounded frame is buffered. Finish
        # its header and payload as metadata even if action authority is revoked
        # between the two reads. Parsing does not confer input authority.
        read = self._os.read_terminal_frame if retained else self._os.read_frame
        return _decode(read(handle, time.monotonic() + 1, threading.Event()))

    def _result(self, reply, command, *, kind='result'):
        keys = {'v', 'kind', 'generation', 'sequence', 'op', 'ok', 'data', 'error'}
        if (type(reply) is not dict or set(reply) != keys or type(reply['v']) is not int
                or reply['v'] != 2 or reply['kind'] != kind or reply['generation'] != self.generation
                or type(reply['sequence']) is not int or reply['sequence'] != command['sequence']
                or reply['op'] != command['op'] or type(reply['ok']) is not bool
                or type(reply['data']) is not dict
                or (reply['error'] is not None and type(reply['error']) is not str)):
            raise ValueError('protocol_result')
        if command in self._observer_pending:
            self._observer_pending.remove(command)
        if command['op'] in {'presend', 'cleanup'} and reply['ok']:
            data = reply['data']
            seq, token = data.get('event_sequence'), data.get('ack')
            if (type(seq) is not int or not 0 < seq < 0x80000000 or type(token) is not str
                    or re.fullmatch('[0-9a-f]{32}', token) is None):
                raise ValueError('protocol_result')
            self._unforwarded[seq] = token
        if command['op'] == 'abandon' and reply['ok']:
            seq = command['args']['event_sequence']
            if reply['data'] != dict(status='abandoned', event_sequence=seq):
                raise ValueError('protocol_result')
            self._unforwarded.pop(seq, None)
        if command['op'] in _BROKER_OPS:
            error = reply['error']
            stop_reason = reply['data'].get('stop_reason')
            if 'stop_reason' in reply['data'] and (type(stop_reason) is not str or stop_reason not in _STOP_REASONS):
                raise ValueError('protocol_result')
            drain = {}
            for key in ('held', 'pending', 'observed_sequence', 'emergency_sent', 'emergency_attempts'):
                if key in reply['data']:
                    value = reply['data'][key]
                    if type(value) is int and 0 <= value <= 2147483647:
                        drain[f'native_{key}'] = value
            for key in ('capture_pending', 'sender_alive', 'emergency_started', 'emergency_inflight'):
                if key in reply['data']:
                    value = reply['data'][key]
                    if type(value) is not bool:
                        raise ValueError('protocol_result')
                    drain[f'native_{key}'] = value
            # Optional hook metadata is private observation, never cleanup proof
            # or authority. Replace absent/invalid values to avoid stale facts.
            for key in ('input_custody_drained', 'hook_detach_requested',
                        'hook_keyboard_installed', 'hook_mouse_installed',
                        'hook_keyboard_removed', 'hook_mouse_removed',
                        'hook_custody_uncertain', 'hook_observation_continuity'):
                value = reply['data'].get(key)
                drain[f'native_{key}'] = value if type(value) is bool else None
            for key in ('hook_detach_failures', 'hook_callbacks_inflight', 'hook_callback_exceptions'):
                value = reply['data'].get(key)
                drain[f'native_{key}'] = (
                    value if type(value) is int and 0 <= value <= 2147483647 else None)
            value = reply['data'].get('hook_callback_last_fault')
            drain['native_hook_callback_last_fault'] = (
                value if type(value) is int and value in (0, 1, 2) else None)
            with self._diagnostic_lock:
                self._diagnostic.update(drain)
                if stop_reason is not None:
                    self._diagnostic['native_stop_reason'] = stop_reason
                self._diagnostic.update(native_op=command['op'], native_ok=reply['ok'],
                    native_result_error=error if error is None or error in _BROKER_ERRORS else 'redacted')
                if command['op'] != 'revoke':
                    self._diagnostic.update(relay_op=command['op'], relay_ok=reply['ok'],
                        relay_error=error if error is None or error in _BROKER_ERRORS else 'redacted')
                if command['op'] == 'revoke':
                    self._diagnostic.update(cleanup_ack=reply['ok'])
                    for key in ('held', 'pending', 'observed_sequence'):
                        value = reply['data'].get(key)
                        self._diagnostic[f'cleanup_{key}'] = (
                            value if type(value) is int and 0 <= value <= 2147483647 else None)
                    value = reply['data'].get('cleanup_confirmed')
                    self._diagnostic['cleanup_confirmed'] = value if type(value) is bool else None
        return reply

    def _sender_report(self, value):
        if (type(value) is not dict or set(value) not in ({'status', 'problem'},
                                                        {'status', 'problem', 'input_failure'})
                or type(value['status']) is not str or value['status'] not in {'done', 'stopped', 'refused', 'redacted'}
                or not (value['problem'] is None or type(value['problem']) is str
                        and value['problem'] in _REPORT_CODES)):
            raise ValueError('execution_result')
        if 'input_failure' in value:
            self._sender_failure(value['input_failure'], terminal=False)
        with self._diagnostic_lock:
            self._diagnostic.update(sender_status=value['status'], sender_problem=value['problem'])

    def _preserve_observer(self):
        if len(self._children) < 2 or (self._children[1][0] in self._confirmed_exits
                                      and not self._cleanup_pending):
            return
        observer = self._children.pop(0)
        handles = [*observer, *self._channels[0][:2]]
        for handle in handles:
            if handle in self._handles:
                self._handles.remove(handle)
        # Neither an unconfirmed revoke nor ACK before actual exit permits
        # terminating the native owner. Native disposal may still be running
        # after the sender exits. Quarantine owns process/channel handles.
        _QUARANTINE.append(dict(generation=self.generation, backend=self._os,
                               observer_cleanup_owner=True, handles=handles,
                               artifacts=self._artifacts))
        self._cleanup_pending = True

    def _terminal_command(self, op, args, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError('cleanup_deadline')
        cancel = threading.Event()
        process = self._children[0][0]
        if not self._os.alive(process) or self._os.identity(process) != self._identities[0]:
            raise ValueError('observer_exit')
        self._sequence[0] += 1
        command = dict(v=2, kind='command', generation=self.generation,
                       sequence=self._sequence[0], op=op, args=args)
        self._observer_pending.append(command)
        if op == 'revoke':
            self._revoke_command = command
        self._os.write(self._channels[0][1], _frame(command), deadline, cancel)
        while True:
            while not self._os.available_frame(self._channels[0][0]):
                if time.monotonic() >= deadline:
                    raise TimeoutError('cleanup_deadline')
                time.sleep(.01)
            packet = self._read_available_frame(self._channels[0][0])
            pending = next((item for item in self._observer_pending
                            if type(packet) is dict and packet.get('sequence') == item['sequence']
                            and packet.get('op') == item['op']), None)
            if pending is not None and pending is not command:
                self._result(packet, pending)
                continue
            return self._result(packet, command)

    def _abandon(self, sequence, ack, deadline):
        result = self._terminal_command('abandon', dict(budget_ms=1000,
            event_sequence=sequence, ack=ack), deadline)
        if not result['ok'] or result['data'] != dict(status='abandoned', event_sequence=sequence):
            raise ValueError('cleanup_unconfirmed')
        self._unforwarded.pop(sequence, None)

    def _uninserted(self, packet, deadline):
        if (type(packet) is not dict or set(packet) != {
                'v', 'kind', 'generation', 'sequence', 'event_sequence', 'ack'}
                or type(packet['v']) is not int or packet['v'] != 2
                or packet['kind'] != 'uninserted' or packet['generation'] != self.generation
                or type(packet['sequence']) is not int or packet['sequence'] != 1
                or type(packet['event_sequence']) is not int
                or not 0 < packet['event_sequence'] < 0x80000000
                or type(packet['ack']) is not str
                or re.fullmatch('[0-9a-f]{32}', packet['ack']) is None):
            raise ValueError('protocol_result')
        # Keep the exact sender proof before any native I/O. A temporary
        # deadline cannot discard the only attestation of no insertion.
        self._unforwarded[packet['event_sequence']] = packet['ack']
        self._abandon(packet['event_sequence'], packet['ack'], deadline)

    def _stop_sender(self):
        if len(self._children) < 2:
            return
        process = self._children[1][0]
        try:
            if not self._run_started:
                # A parked sender has never received action authority.
                self._os.terminate(process)
                if self._os.wait(process, .25) is not True:
                    raise ValueError('sender_exit_unconfirmed')
                self._confirmed_exits.add(process)
                return
            # Six seconds covers ordinary bounded exchange/effect/cleanup work.
            # Grace provides an exit opportunity, never a quiescence proof.
            deadline = time.monotonic() + 6
            # The sender exchanges one reservation at a time. Share one second
            # of actual proof service across at most the native pending cap;
            # idle grace and bounded frame reads do not consume this allowance.
            proof_budget, proof_attempts = 1., 0
            def service_proof(operation):
                nonlocal proof_budget, proof_attempts
                started = time.monotonic()
                allowance = max(0., proof_budget) if proof_attempts < 64 else 0.
                proof_attempts += 1
                try:
                    operation(started + allowance)
                finally:
                    proof_budget -= max(0., time.monotonic() - started)
            if self._observer_ready:
                stopped = self._terminal_command('stop', {'budget_ms': 1000}, deadline)
                if not stopped['ok'] or stopped['data'] != {'status': 'stopping'}:
                    raise ValueError('cleanup_unconfirmed')
                for seq, token in tuple(self._unforwarded.items()):
                    try:
                        service_proof(lambda until: self._abandon(seq, token, until))
                    except Exception:
                        # A lost abandon reply is not proof of sender liveness
                        # or insertion. Still offer cooperative cancellation;
                        # only the exact final revoke can confirm global drain.
                        pass
            exited = self._os.wait(process, 0) is True
            if not exited:
                try:
                    self._os.write(self._channels[1][1], _frame(dict(v=2, kind='cancel',
                        generation=self.generation)), deadline, threading.Event())
                except Exception:
                    # A normal result may race the cancellation write and close
                    # its pipe. Actual exit still requires buffered-proof drain;
                    # the failed write itself proves neither exit nor insertion.
                    exited = self._os.wait(process, 0) is True
                    # Handles close before process termination is signalled.
                    # Keep the bounded exit opportunity even if EOF wins that
                    # race; no write failure is an exit/insertion proof.
            def available():
                try:
                    return self._os.available_frame(self._channels[1][0])
                except OSError as exc:
                    # Windows reports drained pipe EOF as ERROR_BROKEN_PIPE.
                    # EOF means no buffered proof, not process exit. The loop
                    # still requires an actual signalled process handle and
                    # never erases a native pending reservation on this result.
                    if getattr(exc, 'winerror', None) == 109:
                        return False
                    raise
            while True:
                while available():
                    packet = self._read_available_frame(self._channels[1][0])
                    if type(packet) is dict and packet.get('kind') == 'uninserted':
                        # A bounded metadata read may finish just beyond sender
                        # grace. Service its exact no-insertion proof under a
                        # fresh terminal bound before revoke; grace is neither
                        # authority for input nor a reason to discard proof.
                        service_proof(lambda until: self._uninserted(packet, until))
                    elif type(packet) is dict and packet.get('kind') == 'sender_failure':
                        self._sender_failure(packet, terminal=False)
                    elif type(packet) is dict and packet.get('kind') == 'observer':
                        # No forward action is serviced after stop. A queued
                        # exchange is interrupted by the cancel already sent.
                        continue
                    elif not (type(packet) is dict and packet.get('kind') == 'result'):
                        raise ValueError('protocol_result')
                if exited or self._os.wait(process, min(.02, max(0, deadline - time.monotonic()))) is True:
                    # Exit follows all sender writes; drain buffered proofs first.
                    if available():
                        continue
                    break
                if time.monotonic() >= deadline:
                    raise ValueError('sender_exit_unconfirmed')
            self._confirmed_exits.add(process)
        except Exception:
            self._sender_unconfirmed = True
            self._cleanup_pending = True
            _QUARANTINE.append(dict(generation=self.generation,
                                   sender_exit_unconfirmed=True, artifacts=self._artifacts))

    def _preserve_sender(self):
        if not self._sender_unconfirmed:
            return
        # Preserve the kill-on-close job too: expiry cannot kill a sender whose
        # syscall completion is unknown, or erase the native owner's evidence.
        handles = [handle for pair in self._children for handle in pair]
        if len(self._channels) > 1:
            handles.extend(self._channels[1][:2])
        if self._job is not None:
            handles.append(self._job)
            self._job = None
        for handle in handles:
            if handle in self._handles:
                self._handles.remove(handle)
        _QUARANTINE.append(dict(generation=self.generation, backend=self._os,
            sender_cleanup_owner=True, handles=handles, artifacts=self._artifacts))
        self._children.clear()

    def _revoke_native(self):
        if not self._observer_ready:
            if (self._observer_activated and self._children
                    and self._children[0][0] not in self._confirmed_exits):
                self._cleanup_pending = True
            return
        # Cleanup is a distinct, bounded terminal authority: the broker may
        # release only input it already reserved. It cannot capture or act anew.
        deadline = time.monotonic() + 1.25
        try:
            reply = self._terminal_command('revoke', {'budget_ms': 1000}, deadline)
            if not self._valid_revoke(reply):
                raise ValueError('cleanup_unconfirmed')
            self._terminal_receipt = True
            # The ACK precedes native drain/disposal and artifact-authority
            # release. Only the signalled process proves those finalizers have
            # finished; the parked-cohort terminator must never cut them short.
            observer = self._children[0][0]
            if self._os.wait(observer, max(0, deadline - time.monotonic())) is not True:
                raise ValueError('observer_exit')
            self._confirmed_exits.add(observer)
        except Exception as exc:
            # Even an unparseable ACK must not cut short the broker's owned
            # release grace. Quarantine remains mandatory without proof.
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            with self._diagnostic_lock:
                self._diagnostic.update({f'cleanup_{key}': value
                                         for key, value in _diagnostic_exception(exc).items()})
            self._cleanup_pending = True
            _QUARANTINE.append(dict(generation=self.generation,
                                   unconfirmed_input_cleanup=True, artifacts=self._artifacts))
        finally:
            self._observer_ready = False

    def _retain_terminal(self):
        if self._cleanup_pending and len(self._children) == 2:
            self._terminal_owner = dict(observer=self._children[0][0], sender=self._children[1][0],
                                        read=self._channels[0][0], handles=[], closed=set())
        self._preserve_observer()
        self._preserve_sender()
        if self._terminal_owner is not None:
            # Preserve the entire ownership tree until exact receipt AND both
            # exits, including the job and parent handle. Generic retire must
            # neither terminate a child nor close a retained resource.
            _QUARANTINE.append(dict(generation=self.generation, backend=self._os,
                observer_cleanup_owner=True, artifacts=self._artifacts,
                handles=list(self._handles)))
            self._handles.clear()
            self._children.clear()
            self._channels.clear()
            self._job = None
            self._terminal_owner['handles'] = list(dict.fromkeys(
                handle for row in _QUARANTINE
                if row.get('generation') == self.generation and row.get('artifacts') is self._artifacts
                for handle in row.get('handles', [])))

    @staticmethod
    def _valid_revoke(reply):
        data = reply['data']
        keys = {'status', 'held', 'pending', 'cleanup_confirmed', 'observed_sequence'}
        return (reply['ok'] and set(data) in (keys, keys | {'stop_reason'})
                and data['status'] == 'revoked' and type(data['held']) is int and data['held'] == 0
                and type(data['pending']) is int and data['pending'] == 0
                and data['cleanup_confirmed'] is True
                and type(data['observed_sequence']) is int and data['observed_sequence'] >= 0)

    def _recover_terminal(self):
        """Reap this generation only after exact receipt AND actual exit."""
        with self._gate, _ALLOCATION_GATE:
            state = self._terminal_owner
            if state is None or state.get('invalid') or not self._revoke_command:
                return
            from .body_process import _terminal_reads_safe
            if not _terminal_reads_safe():
                return
            try:
                while self._os.available_frame(state['read']):
                    packet = self._read_available_frame(state['read'], retained=True)
                    kind = packet.get('kind') if type(packet) is dict else None
                    if kind not in {'result', 'drained'}:
                        raise ValueError('protocol_result')
                    # Earlier terminal commands may have completed while the
                    # original close timed out. Consume only exact issued ones.
                    command = next((item for item in self._observer_pending
                                    if type(packet) is dict
                                    and packet.get('sequence') == item['sequence']
                                    and packet.get('op') == item['op']), self._revoke_command)
                    if kind == 'drained' and command is not self._revoke_command:
                        raise ValueError('protocol_result')
                    result = self._result(packet, command, kind=kind)
                    if command is self._revoke_command and result['ok']:
                        if not self._valid_revoke(result):
                            raise ValueError('cleanup_unconfirmed')
                        self._terminal_receipt = True
            except TimeoutError:
                return  # backend retains partial frame progress for next close
            except OSError as exc:
                if getattr(exc, 'winerror', None) != 109:
                    state['invalid'] = True
                    return
            except Exception:
                state['invalid'] = True
                return
            if not self._terminal_receipt:
                return
            try:
                for process in (state['sender'], state['observer']):
                    if process not in self._confirmed_exits:
                        if self._os.wait(process, 0) is not True:
                            return
                        self._confirmed_exits.add(process)
                for handle in state['handles']:
                    if handle not in state['closed']:
                        self._os.close(handle)
                        state['closed'].add(handle)
            except Exception:
                return
            # Identity includes the artifact owner object, not just a string
            # generation. Never clear another owner or unknown native I/O.
            _QUARANTINE[:] = [row for row in _QUARANTINE
                             if not (row.get('generation') == self.generation
                                     and row.get('artifacts') is self._artifacts)]
            self._cleanup_pending = False
            self._sender_unconfirmed = False
            self._terminal_owner = None
            self._terminal_reaped = True
            if self._artifact_lease:
                self._artifacts._release()
                self._artifact_lease = False

    def execute(self, action, *, request_id, authorized):
        """One admitted command, bounded relay, terminal retirement; no retries."""
        applied = False
        with self._gate, _ALLOCATION_GATE:
            self._running.set()
            retained = False
            try:
                self._phase('artifact_acquire')
                self._artifacts._acquire()
                self._artifact_lease = True
                retained = True
                if _QUARANTINE:
                    raise ValueError('cleanup_pending')
                self._start(authorized)
                self._phase('sender_run')
                budget_ms = min(60000, max(1, int(action.timeout_sec * 1000)))
                deadline = time.monotonic() + budget_ms / 1000
                self._run_started = True
                command = self._command(1, 'run', dict(request_id=request_id,
                    action_digest=binding_digest(**body_arguments(action)),
                    action=body_arguments(action), budget_ms=budget_ms), deadline, authorized)
                relay_sequence = 0
                while True:
                    self._phase('sender_receive')
                    self._authorized(authorized)
                    reply = self._receive(1, deadline, authorized)
                    if type(reply) is dict and reply.get('kind') == 'uninserted':
                        self._uninserted(reply, time.monotonic() + 1)
                        continue
                    if type(reply) is dict and reply.get('kind') == 'sender_failure':
                        self._sender_failure(reply)
                    if type(reply) is dict and reply.get('kind') == 'observer':
                        keys = {'v', 'kind', 'generation', 'sequence', 'relay_sequence', 'op', 'args'}
                        if (set(reply) != keys or type(reply['v']) is not int or reply['v'] != 2
                                or reply['generation'] != self.generation
                                or type(reply['sequence']) is not int or reply['sequence'] != command['sequence']
                                or type(reply['relay_sequence']) is not int
                                or reply['relay_sequence'] != relay_sequence + 1
                                or type(reply['op']) is not str or type(reply['args']) is not dict):
                            raise ValueError('protocol_relay')
                        relay_sequence += 1
                        if relay_sequence > 4096:
                            raise ValueError('relay_capacity')
                        native = self._command(0, reply['op'], reply['args'], deadline, authorized)
                        self._phase('observer_relay')
                        answer = self._result(self._receive(0, deadline, authorized), native)
                        self._authorized(authorized)
                        forwarded = dict(v=2, kind='observer_result', generation=self.generation,
                            sequence=command['sequence'], relay_sequence=relay_sequence,
                            op=reply['op'], ok=answer['ok'], data=answer['data'], error=answer['error'])
                        # Once an armed ACK crosses to the sender delivery may
                        # become uncertain; never report a proven no-effect.
                        if reply['op'] == 'presend' and answer['ok']:
                            applied = None
                        if reply['op'] in {'presend', 'cleanup'} and answer['ok']:
                            # Delivery uncertainty starts BEFORE the write attempt.
                            self._unforwarded.pop(answer['data']['event_sequence'], None)
                        self._os.write(self._channels[1][1], _frame(forwarded), deadline, self._retired)
                        continue
                    result = self._result(reply, command)
                    self._phase('sender_result')
                    data = result['data']
                    if (set(data) not in ({'success', 'reason', 'applied', 'evidence'},
                                         {'success', 'reason', 'applied', 'evidence', 'private_diagnostic'})
                            or type(data['success']) is not bool or type(data['reason']) is not str
                            or not (data['applied'] is None or type(data['applied']) is bool)
                            or type(data['evidence']) is not dict
                            or data['success'] != result['ok']
                            or (data['success'] and data['applied'] is not True)):
                        raise ValueError('execution_result')
                    if 'private_diagnostic' in data:
                        self._sender_report(data['private_diagnostic'])
                    applied = data['applied']
                    result_value = VerificationResult(data['success'], data['reason'], evidence={
                        **data['evidence'], 'applied': applied, 'generation': self.generation,
                        'inventory': self._artifacts.digest})
                    break
            except Exception as exc:
                self._record_error(exc)
                safe_reasons = {'owner_word_required', 'cleanup_pending', 'cohort_retired', 'process_exit'}
                reason = str(exc) if str(exc) in safe_reasons else 'production_step_failed'
                result_value = VerificationResult(False, reason, evidence={'applied': applied})
            finally:
                # Fence future SendInput before asking the living broker to
                # drain hooks and release its reserved owned inputs.
                self._stop_sender()
                self._revoke_native()
                self._retain_terminal()
                self._children[:] = [pair for pair in self._children
                                     if pair[0] not in self._confirmed_exits]
                super().retire()
                self._running.clear()
                if retained and self.drained():
                    if self._artifact_lease:
                        self._artifacts._release()
                        self._artifact_lease = False
            if not self.drained():
                return VerificationResult(False, 'cleanup_pending', evidence={'applied': applied})
            return result_value
