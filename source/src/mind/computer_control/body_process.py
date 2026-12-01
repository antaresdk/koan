"""Closed, parked process ownership; this module grants no input or capture.

The executable provenance dependency is deliberately absent. Native operations
are lazy and are never needed by the production-default refusal path.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import struct
import threading
import time
import uuid

from . import VerificationResult

_ACCESS = 0x00101000  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
_SELECTOR = '--koan-observer-bootstrap-v1'
_MAX_PACKET = 8192
_QUARANTINE = []  # process-lifetime ownership, intentionally outside engine GC


def _terminal_reads_safe():
    """Lifecycle retention permits reads; unknown native I/O never does."""
    flags = {'unconfirmed_input_cleanup', 'sender_exit_unconfirmed',
             'observer_cleanup_owner', 'sender_cleanup_owner'}
    keys = flags | {'generation', 'artifacts', 'backend', 'handles'}
    return all(set(row) <= keys and any(row.get(flag) is True for flag in flags)
               for row in _QUARANTINE)
_ALLOCATION_GATE = threading.RLock()


def _quarantine_close(handle, backend):
    if not any(row.get('handle') == handle and row.get('backend') is backend
               for row in _QUARANTINE):
        _QUARANTINE.append(dict(handle=handle, backend=backend, close_failed=True))


@dataclass(frozen=True)
class _LaunchSpec:
    executable: str
    argv: tuple[str, ...]
    selector: str = _SELECTOR
    environment: tuple[tuple[str, str], ...] | None = None
    cwd: str | None = None


def _production_launch_plan():
    # No reviewed artifact/dependency provenance and launch-binding owner exists.
    return None


def _frame(value):
    data = json.dumps(value, separators=(',', ':'), allow_nan=False).encode('utf-8')
    if not 0 < len(data) <= _MAX_PACKET:
        raise ValueError('bootstrap_size')
    return struct.pack('<I', len(data)) + data


def _decode(data):
    if len(data) < 4:
        raise ValueError('bootstrap_eof')
    size, = struct.unpack('<I', data[:4])
    if not 0 < size <= _MAX_PACKET or len(data) != size + 4:
        raise ValueError('bootstrap_size')
    text = data[4:].decode('utf-8', errors='strict')
    # Bound nesting before the JSON decoder touches an attacker-controlled tree.
    depth, quoted, escaped = 0, False, False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            depth += 1
            if depth > 8:
                raise ValueError('bootstrap_depth')
        elif char in ']}':
            depth -= 1

    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError('bootstrap_duplicate')
            value[key] = item
        return value

    return json.loads(text, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('bootstrap_number')))


def _identity(value):
    if type(value) is not dict or set(value) != {
            'pid', 'creation_filetime', 'session_id', 'sid', 'authentication_luid'}:
        raise ValueError('process_identity')
    for key, minimum, maximum in (('pid', 1, 0xffffffff),
                                  ('session_id', 0, 0xffffffff),
                                  ('creation_filetime', 1, 0xffffffffffffffff)):
        if type(value[key]) is not int or not minimum <= value[key] <= maximum:
            raise ValueError('process_identity')
    if (type(value['sid']) is not str or len(value['sid']) > 256
            or not re.fullmatch(r'S-[0-9]+(?:-[0-9]+)+', value['sid'])
            or type(value['authentication_luid']) is not str
            or not re.fullmatch('[0-9a-f]{16}', value['authentication_luid'])):
        raise ValueError('process_identity')
    return value


class BodyProcessCohort:
    """One engine's inert, terminal generation; no public provisioning input."""

    def __init__(self):
        self.generation = uuid.uuid4().hex
        self._gate = threading.RLock()
        self._retired = threading.Event()
        self._os = _WindowsBackend()  # inert: no DLL or native call here
        self._handles = []
        self._children = []
        self._channels = []
        self._job = None
        self._confirmed_exits = set()
        self._cleanup_pending = False

    def _own(self, handle):
        self._handles.append(handle)
        return handle

    def _close(self, handle):
        if handle in self._handles:
            self._handles.remove(handle)
            try:
                self._os.close(handle)
            except Exception:
                # A failed native close is not proof of release. Keep ownership
                # process-wide and refuse additional allocation, without retry.
                _quarantine_close(handle, self._os)
                self._cleanup_pending = True
                raise

    def _check(self):
        if self._retired.is_set():
            raise ValueError('cohort_retired')

    def prepare(self):
        with self._gate, _ALLOCATION_GATE:
            reason = 'attestation_unavailable'
            try:
                self._check()
                plan = _production_launch_plan()
                if plan is None:
                    reason = 'executable_provisioning_unavailable'
                else:
                    if (type(plan) is not tuple or len(plan) != 2
                            or any(type(item) is not _LaunchSpec or type(item.argv) is not tuple
                                   or type(item.executable) is not str or not item.executable
                                   or not all(type(a) is str for a in item.argv)
                                   for item in plan)):
                        raise ValueError('launch_plan')
                    # Serialize allocation against process-wide pending-I/O poison.
                    self._check()
                    if _QUARANTINE:
                        self._cleanup_pending = True
                        raise ValueError('cleanup_pending')
                    self._prepare_owned(plan)
            except Exception as exc:
                reason = ('cohort_retired' if self._retired.is_set()
                          else 'cleanup_pending' if str(exc) == 'cleanup_pending'
                          else 'cohort_preparation_failed')
            finally:
                self.retire()
            if self._cleanup_pending:
                reason = 'cleanup_pending'
            return VerificationResult(False, reason, evidence={'applied': False,
                                      'cleanup_pending': self._cleanup_pending})

    def _prepare_owned(self, plan):
        self._check()
        parent = self._own(self._os.open_parent())
        self._check()
        parent_identity = _identity(self._os.identity(parent))
        self._check()
        self._job = self._own(self._os.create_job())
        identities = []
        for spec in plan:
            self._check()
            # parent-read, parent-write, child-read, child-write; all overlapped.
            channel = self._os.create_channel()
            for handle in channel:
                self._own(handle)
            self._channels.append(channel)
            self._check()
            process, thread = self._os.spawn_suspended(spec, channel[2:], parent)
            self._own(process)
            self._own(thread)
            self._children.append((process, thread))
            self._close(channel[2])
            self._close(channel[3])
            self._check()
            self._os.assign(self._job, process)
            self._check()
            identities.append(_identity(self._os.identity(process)))
        peers = []
        for index, (process, _) in enumerate(self._children):
            self._check()
            peers.append(self._os.duplicate_peer(self._children[1-index][0], process))
        for _, thread in self._children:
            self._check()
            self._os.resume(thread)
            self._check()
        deadline = time.monotonic() + 5.0
        for index, channel in enumerate(self._channels):
            self._check()
            hello = dict(v=1, kind='hello', generation=self.generation,
                         parent=parent_identity, child=identities[index],
                         peer=identities[1-index], peer_handle=peers[index])
            self._os.write(channel[1], _frame(hello), deadline, self._retired)
        for index, channel in enumerate(self._channels):
            self._check()
            process = self._children[index][0]
            if not self._os.alive(process) or not self._os.alive(parent):
                raise ValueError('process_exit')
            reply = _decode(self._os.read_frame(channel[0], deadline, self._retired))
            expected = dict(v=1, kind='identity', generation=self.generation,
                            child=identities[index], status='attestation_unavailable')
            if reply != expected or type(reply) is not dict or type(reply.get('v')) is not int:
                raise ValueError('bootstrap_identity')
            _identity(reply['child'])
            if (self._os.identity(process) != identities[index]
                    or not self._os.alive(parent)):
                raise ValueError('process_exit')
            self._check()

    def retire(self):
        # Latch before acquiring the gate, including a concurrent blocked prepare.
        self._retired.set()
        with self._gate, _ALLOCATION_GATE:
            if not self._handles:
                self._cleanup_pending = self._cleanup_pending or bool(_QUARANTINE)
                return
            # No new pipe operation starts after the retirement latch. Parked
            # children own no keys: terminate/wait and the kill-on-close job are
            # the bounded terminal path, including a broken bootstrap channel.
            for process, _ in self._children:
                try:
                    self._os.terminate(process)
                except Exception:
                    pass
            retained_job = self._job
            if self._job is not None:
                try:
                    self._close(self._job)
                    retained_job = None
                except Exception:
                    pass
                self._job = None
            for process, thread in self._children:
                try:
                    if self._os.wait(process, .25) is not True:
                        raise ValueError('process_exit_unconfirmed')
                    self._confirmed_exits.add(process)
                except Exception:
                    # Termination requested, job closed and wait elapsed are
                    # not exit acknowledgements. Transfer live ownership out of
                    # this terminal engine; never close away the only reference
                    # to an unassigned or still-exiting child, and never retry.
                    _QUARANTINE.append(dict(handle=process, thread=thread,
                        job=retained_job, backend=self._os, exit_unconfirmed=True))
                    for handle in (process, thread):
                        if handle in self._handles:
                            self._handles.remove(handle)
                    self._cleanup_pending = True
            for handle in list(reversed(self._handles)):
                try:
                    self._close(handle)
                except Exception:
                    pass  # a failed close cannot skip later owned resources
            self._cleanup_pending = (self._cleanup_pending or self._os.cleanup_pending
                                     or bool(_QUARANTINE))
            self._children.clear()
            self._channels.clear()


class _WindowsBackend:
    """Concrete Windows operations. Construction/import performs no native I/O."""

    def __init__(self):
        self._api = None
        self._frame_progress = {}
        self._frame_readers = set()

    @property
    def cleanup_pending(self):
        return bool(_QUARANTINE)

    def _load(self):
        if self._api is not None:
            return self._api
        if os.name != 'nt':
            raise OSError('windows_required')
        import ctypes as c
        from ctypes import wintypes as w
        k = c.WinDLL('kernel32', use_last_error=True)
        a = c.WinDLL('advapi32', use_last_error=True)
        # All pointer-sized returns and arguments are explicitly declared.
        definitions = {
            'CloseHandle': ([w.HANDLE], w.BOOL),
            'GetCurrentProcess': ([], w.HANDLE),
            'GetCurrentProcessId': ([], w.DWORD),
            'OpenProcess': ([w.DWORD,w.BOOL,w.DWORD],w.HANDLE),
            'GetProcessId': ([w.HANDLE],w.DWORD),
            'GetProcessTimes': ([w.HANDLE,c.c_void_p,c.c_void_p,c.c_void_p,c.c_void_p],w.BOOL),
            'ProcessIdToSessionId': ([w.DWORD,c.POINTER(w.DWORD)],w.BOOL),
            'WaitForSingleObject': ([w.HANDLE,w.DWORD],w.DWORD),
            'CreateJobObjectW': ([c.c_void_p,w.LPCWSTR],w.HANDLE),
            'SetInformationJobObject': ([w.HANDLE,c.c_int,c.c_void_p,w.DWORD],w.BOOL),
            'AssignProcessToJobObject': ([w.HANDLE,w.HANDLE],w.BOOL),
            'DuplicateHandle': ([w.HANDLE,w.HANDLE,w.HANDLE,c.POINTER(w.HANDLE),w.DWORD,w.BOOL,w.DWORD],w.BOOL),
            'ResumeThread': ([w.HANDLE],w.DWORD),
            'TerminateProcess': ([w.HANDLE,w.UINT],w.BOOL),
            'SetHandleInformation': ([w.HANDLE,w.DWORD,w.DWORD],w.BOOL),
            'CreateNamedPipeW': ([w.LPCWSTR,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,w.DWORD,c.c_void_p],w.HANDLE),
            'CreateFileW': ([w.LPCWSTR,w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,w.HANDLE],w.HANDLE),
            'ConnectNamedPipe': ([w.HANDLE,c.c_void_p],w.BOOL),
            'GetNamedPipeClientProcessId': ([w.HANDLE,c.POINTER(w.ULONG)],w.BOOL),
            'GetNamedPipeServerProcessId': ([w.HANDLE,c.POINTER(w.ULONG)],w.BOOL),
            'CreateEventW': ([c.c_void_p,w.BOOL,w.BOOL,w.LPCWSTR],w.HANDLE),
            'ReadFile': ([w.HANDLE,c.c_void_p,w.DWORD,c.POINTER(w.DWORD),c.c_void_p],w.BOOL),
            'WriteFile': ([w.HANDLE,c.c_void_p,w.DWORD,c.POINTER(w.DWORD),c.c_void_p],w.BOOL),
            'GetOverlappedResult': ([w.HANDLE,c.c_void_p,c.POINTER(w.DWORD),w.BOOL],w.BOOL),
            'CancelIoEx': ([w.HANDLE,c.c_void_p],w.BOOL),
            'PeekNamedPipe': ([w.HANDLE,c.c_void_p,w.DWORD,c.POINTER(w.DWORD),c.POINTER(w.DWORD),c.c_void_p],w.BOOL),
            'LocalFree': ([c.c_void_p],c.c_void_p),
        }
        for name,(args,result) in definitions.items():
            fn = getattr(k,name); fn.argtypes=args; fn.restype=result
        for name,args,result in (
            ('OpenProcessToken',[w.HANDLE,w.DWORD,c.POINTER(w.HANDLE)],w.BOOL),
            ('GetTokenInformation',[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.POINTER(w.DWORD)],w.BOOL),
            ('ConvertSidToStringSidW',[c.c_void_p,c.POINTER(w.LPWSTR)],w.BOOL),
            ('ConvertStringSecurityDescriptorToSecurityDescriptorW',[w.LPCWSTR,w.DWORD,c.POINTER(c.c_void_p),c.POINTER(w.ULONG)],w.BOOL),
        ):
            fn=getattr(a,name); fn.argtypes=args; fn.restype=result

        class Overlapped(c.Structure):
            _fields_=[('Internal',c.c_size_t),('InternalHigh',c.c_size_t),
                      ('Offset',w.DWORD),('OffsetHigh',w.DWORD),('hEvent',w.HANDLE)]

        class Security(c.Structure):
            _fields_=[('nLength',w.DWORD),('lpSecurityDescriptor',c.c_void_p),('bInheritHandle',w.BOOL)]

        self._api=(c,w,k,a,Overlapped,Security)
        return self._api

    def _ok(self,value):
        if not value:
            c,*_=self._load()
            raise c.WinError(c.get_last_error())
        return value

    def close(self,handle):
        if any(row.get('handle')==handle and row.get('backend') is self
               for row in _QUARANTINE):
            return  # quarantine still owns this exact handle and all I/O storage
        try:
            self._ok(self._load()[2].CloseHandle(handle))
        except Exception:
            # Also covers handles acquired locally before cohort._own: token,
            # partially built job/channel, or per-operation completion event.
            _quarantine_close(handle, self)
            raise

    def open_parent(self):
        c,w,k,*_=self._load()
        return self._ok(k.OpenProcess(_ACCESS,True,k.GetCurrentProcessId()))

    def alive(self,handle):
        result=self._load()[2].WaitForSingleObject(handle,0)
        if result == 0xffffffff:
            self._ok(False)
        return result == 258

    def identity(self,handle):
        c,w,k,a,*_=self._load()
        if not self.alive(handle):
            raise ValueError('process_exit')
        pid=self._ok(k.GetProcessId(handle))
        times=[c.c_uint64() for _ in range(4)]
        self._ok(k.GetProcessTimes(handle,*(c.byref(v) for v in times)))
        session=w.DWORD(); self._ok(k.ProcessIdToSessionId(pid,c.byref(session)))
        token=w.HANDLE(); self._ok(a.OpenProcessToken(handle,8,c.byref(token)))
        try:
            def information(kind):
                size=w.DWORD()
                a.GetTokenInformation(token,kind,None,0,c.byref(size))
                if not 0 < size.value <= 65536:
                    raise ValueError('token_size')
                data=c.create_string_buffer(size.value)
                self._ok(a.GetTokenInformation(token,kind,data,size,c.byref(size)))
                return data
            user=information(1)
            sidptr=c.cast(user,c.POINTER(c.c_void_p))[0]
            sid=w.LPWSTR(); self._ok(a.ConvertSidToStringSidW(sidptr,c.byref(sid)))
            try:
                sidtext=sid.value
            finally:
                k.LocalFree(c.cast(sid,c.c_void_p))
            statistics=information(10)
            # TOKEN_STATISTICS starts with TokenId LUID then AuthenticationId LUID.
            auth=struct.unpack_from('<Q',statistics.raw,8)[0]
        finally:
            self.close(token)
        if not self.alive(handle):
            raise ValueError('process_exit')
        return _identity(dict(pid=pid,creation_filetime=times[0].value,
            session_id=session.value,sid=sidtext,authentication_luid=f'{auth:016x}'))

    def _logon_sid(self):
        c,w,k,a,*_=self._load()
        token=w.HANDLE(); self._ok(a.OpenProcessToken(k.GetCurrentProcess(),8,c.byref(token)))
        try:
            size=w.DWORD()
            a.GetTokenInformation(token,28,None,0,c.byref(size))  # TokenLogonSid
            if not 0<size.value<=65536: raise ValueError('token_size')
            data=c.create_string_buffer(size.value)
            self._ok(a.GetTokenInformation(token,28,data,size,c.byref(size)))
            if c.cast(data,c.POINTER(w.DWORD))[0]!=1: raise ValueError('logon_sid')
            offset=c.sizeof(c.c_void_p)  # TOKEN_GROUPS.Groups pointer alignment
            sidptr=c.cast(c.addressof(data)+offset,c.POINTER(c.c_void_p))[0]
            sid=w.LPWSTR(); self._ok(a.ConvertSidToStringSidW(sidptr,c.byref(sid)))
            try: return sid.value
            finally: k.LocalFree(c.cast(sid,c.c_void_p))
        finally:
            self.close(token)

    def create_job(self):
        c,w,k,*_=self._load()
        class Basic(c.Structure):
            _fields_=[('process_time',c.c_int64),('job_time',c.c_int64),('flags',w.DWORD),
                ('min_ws',c.c_size_t),('max_ws',c.c_size_t),('active',w.DWORD),
                ('affinity',c.c_size_t),('priority',w.DWORD),('scheduling',w.DWORD)]
        class Limits(c.Structure):
            _fields_=[('basic',Basic),('io',c.c_uint64*6),('process_memory',c.c_size_t),
                ('job_memory',c.c_size_t),('peak_process',c.c_size_t),('peak_job',c.c_size_t)]
        handle=self._ok(k.CreateJobObjectW(None,None))
        try:
            limits=Limits(); limits.basic.flags=0x2000  # KILL_ON_JOB_CLOSE, no breakaway
            self._ok(k.SetInformationJobObject(handle,9,c.byref(limits),c.sizeof(limits)))
            return handle
        except BaseException:
            self.close(handle); raise

    def create_channel(self):
        # Two private completed connections, one direction each. No name escapes.
        acquired=[]
        try:
            parent_write,child_read=self._pipe_pair(True)
            acquired.extend((parent_write,child_read))
            parent_read,child_write=self._pipe_pair(False)
            acquired.extend((child_write,parent_read))
            k=self._load()[2]
            self._ok(k.SetHandleInformation(child_read,1,1))
            self._ok(k.SetHandleInformation(child_write,1,1))
            return parent_read,parent_write,child_read,child_write
        except BaseException:
            for handle in reversed(acquired):
                try: self.close(handle)
                except Exception: pass
            raise

    def _pipe_pair(self, parent_writes):
        c,w,k,a,O,Security=self._load()
        sid=self._logon_sid()
        descriptor=c.c_void_p()
        # Protected DACL: only this logon and SYSTEM; no remote clients below.
        self._ok(a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f'D:P(A;;GA;;;SY)(A;;GA;;;{sid})',1,c.byref(descriptor),None))
        server=client=None
        try:
            security=Security(c.sizeof(Security),descriptor,False)
            name='\\\\.\\pipe\\koan-park-'+uuid.uuid4().hex
            server=k.CreateNamedPipeW(name,0x40080000 | (2 if parent_writes else 1),0x8,1,16384,16384,0,c.byref(security))
            if server in (None,c.c_void_p(-1).value): self._ok(False)
            client=k.CreateFileW(name,0x80000000 if parent_writes else 0x40000000,0,None,3,0x40000000,None)
            if client in (None,c.c_void_p(-1).value): self._ok(False)
            # CreateFile has completed the only connection; creator PID checks
            # below verify our own pair, never authenticate an inherited child.
            creator=k.GetCurrentProcessId()
            actual=w.ULONG()
            self._ok(k.GetNamedPipeClientProcessId(server,c.byref(actual)))
            if actual.value!=creator: raise ValueError('private_pair_creator')
            self._ok(k.GetNamedPipeServerProcessId(server,c.byref(actual)))
            if actual.value!=creator: raise ValueError('private_pair_creator')
            result=server,client; server=client=None
            return result
        finally:
            k.LocalFree(descriptor)
            for handle in (client,server):
                if handle not in (None,c.c_void_p(-1).value):
                    try: self.close(handle)
                    except Exception: pass

    def spawn_suspended(self,spec,ends,parent,*,publish=None):
        import _winapi
        import subprocess
        info=subprocess.STARTUPINFO()
        info.lpAttributeList={'handle_list':[*ends,parent]}
        argv=[spec.executable,*spec.argv,spec.selector,*(str(h) for h in (*ends,parent))]
        process,thread,_,_=_winapi.CreateProcess(spec.executable,
            subprocess.list2cmdline(argv),None,None,True,
            0x08080004,  # CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED
            dict(spec.environment) if spec.environment is not None else None,spec.cwd,info)
        # A caller with terminal custody may retain the pair before any
        # post-create work. A CreateProcess exception itself is still UNKNOWN:
        # this callback cannot prove that no process was created internally.
        if publish is not None:
            publish(process,thread)
        return process,thread

    def controlled_environment(self):
        c,w,k,*_=self._load()
        k.GetWindowsDirectoryW.argtypes=[w.LPWSTR,w.UINT]
        k.GetWindowsDirectoryW.restype=w.UINT
        buffer=c.create_unicode_buffer(32768)
        length=k.GetWindowsDirectoryW(buffer,len(buffer))
        if not 0 < length < len(buffer):
            raise ValueError('windows_directory')
        root=buffer.value
        return (('SystemRoot',root),('WINDIR',root),('PATH',os.path.join(root,'System32')))

    def available_frame(self, handle):
        saved = self._frame_progress.get(handle, b'')
        if len(saved) >= 4:
            size=struct.unpack('<I',saved[:4])[0]
            if not 0 < size <= _MAX_PACKET:
                raise ValueError('bootstrap_size')
            if len(saved) == size+4:
                return True  # a refused read may already have consumed the frame
        c,w,k,*_=self._load()
        prefix=c.create_string_buffer(4)
        copied = w.DWORD()
        total = w.DWORD()
        self._ok(k.PeekNamedPipe(handle,prefix,4,c.byref(copied),c.byref(total),None))
        header = (saved + prefix.raw[:copied.value])[:4]
        if len(header) < 4:
            return False
        size=struct.unpack('<I',header)[0]
        if not 0 < size <= _MAX_PACKET:
            raise ValueError('bootstrap_size')
        return total.value + len(saved) >= size+4

    def assign(self,job,process):
        self._ok(self._load()[2].AssignProcessToJobObject(job,process))

    def duplicate_peer(self,peer,target):
        c,w,k,*_=self._load(); remote=w.HANDLE()
        self._ok(k.DuplicateHandle(k.GetCurrentProcess(),peer,target,c.byref(remote),_ACCESS,False,0))
        return remote.value

    def resume(self,thread):
        if self._load()[2].ResumeThread(thread) != 1:
            raise ValueError('resume_state')

    def terminate(self,process):
        if self.alive(process): self._ok(self._load()[2].TerminateProcess(process,1))

    def wait(self,process,timeout):
        result=self._load()[2].WaitForSingleObject(process,max(0,int(timeout*1000)))
        if result == 258:
            return False  # live process; timeout never confirms exit
        if result!=0: raise ValueError('process_wait')
        return True  # only a signalled process handle confirms native exit

    def _io(self,handle,buffer,size,write,deadline,cancel,*,terminal=False,service=None):
        if write and service is not None:
            raise ValueError('read_service')
        if _QUARANTINE and (not terminal or write or not _terminal_reads_safe()):
            raise ValueError('cleanup_pending')
        c,w,k,a,O,_=self._load()
        ov=O(); ov.hEvent=self._ok(k.CreateEventW(None,True,False,None))
        row=dict(handle=handle,buffer=buffer,overlapped=ov,event=ov.hEvent,backend=self)
        done=w.DWORD()
        pending=False
        timed_out=None
        completed_read=0
        try:
            if service is not None:
                service()
            if time.monotonic()>=deadline or (cancel is not None and cancel.is_set()):
                raise TimeoutError('bootstrap_deadline')
            ok=(k.WriteFile if write else k.ReadFile)(handle,buffer,size,c.byref(done),c.byref(ov))
            if not ok and c.get_last_error()!=997: self._ok(False)
            pending=not ok
            while pending:
                if service is not None:
                    service()
                remaining=deadline-time.monotonic()
                if remaining<=0 or (cancel is not None and cancel.is_set()):
                    raise TimeoutError('bootstrap_deadline')
                interval=10 if service is not None else 25
                outcome=k.WaitForSingleObject(ov.hEvent,max(1,min(interval,int(remaining*1000))))
                if outcome==258: continue
                if outcome!=0: raise OSError('bootstrap_wait')
                ok=k.GetOverlappedResult(handle,c.byref(ov),c.byref(done),False)
                if ok:
                    pending=False
                elif c.get_last_error()!=996:
                    # Unknown query failures do not prove I/O completion.
                    # Only ERROR_OPERATION_ABORTED is accepted as a documented
                    # terminal failure; retain every other ambiguous operation.
                    if c.get_last_error()==995:
                        pending=False
                    self._ok(False)
            if not done.value: raise EOFError('bootstrap_eof')
            return done.value
        except TimeoutError as exc:
            timed_out=exc
        finally:
            if pending:
                k.CancelIoEx(handle,c.byref(ov))  # request only, never a completion assertion
                end=time.monotonic()+.25
                while time.monotonic()<end:
                    outcome=k.WaitForSingleObject(ov.hEvent,10)
                    if outcome==0:
                        ok=k.GetOverlappedResult(handle,c.byref(ov),c.byref(done),False)
                        if ok or c.get_last_error()==995:
                            if ok and not write:
                                completed_read=done.value
                            pending=False; break
                        if c.get_last_error()!=996:
                            break  # failed completion query: quarantine below
                    elif outcome!=258:
                        break
                if pending:
                    _QUARANTINE.append(row)
            if not pending: self.close(ov.hEvent)
        # CancelIoEx may lose to successful completion. These bytes were really
        # consumed, so the framer must retain them even after its deadline. A
        # cancelled write keeps its original uncertainty and never becomes a
        # not-sent proof. Action authority is checked after complete parsing.
        if completed_read:
            return completed_read
        raise timed_out

    def write(self,handle,data,deadline,cancel):
        if not 0 < len(data)<=_MAX_PACKET+4: raise ValueError('bootstrap_size')
        c,*_=self._load()
        offset=0
        while offset<len(data):
            buffer=c.create_string_buffer(data[offset:])
            offset+=self._io(handle,buffer,len(data)-offset,True,deadline,cancel)

    def read_frame(self,handle,deadline,cancel):
        return self._read_frame(handle,deadline,cancel,terminal=False)

    def await_frame(self,handle,deadline,cancel,service):
        return self._read_frame(handle,deadline,cancel,terminal=False,service=service)

    def read_terminal_frame(self,handle,deadline,cancel):
        # Read-only recovery of an exact retained observer receipt. Unknown
        # overlapped operations and failed closes still block all new I/O.
        return self._read_frame(handle,deadline,cancel,terminal=True)

    def _read_frame(self,handle,deadline,cancel,*,terminal,service=None):
        if handle in self._frame_readers:
            raise ValueError('frame_reader')
        if _QUARANTINE and (not terminal or not _terminal_reads_safe()):
            raise ValueError('cleanup_pending')
        c,*_=self._load()
        result = self._frame_progress.setdefault(handle, bytearray())
        failure = []
        def serviced():
            # Callback refusal uses the established cancellation/completion
            # path. Retain even a whole ACK before surfacing its original error.
            if not failure:
                try:
                    service()
                except Exception as exc:
                    failure.append(exc)
            if failure:
                raise TimeoutError('frame_service') from failure[0]
        def exact(size):
            while len(result)<size:
                buffer=c.create_string_buffer(size-len(result))
                kwargs = dict(terminal=terminal)
                if service is not None:
                    kwargs['service'] = serviced
                count=self._io(handle,buffer,len(buffer),False,deadline,cancel,**kwargs)
                result.extend(buffer.raw[:count])
                if failure:
                    serviced()
        self._frame_readers.add(handle)
        try:
            exact(4)
            size,=struct.unpack('<I',result[:4])
            if not 0<size<=_MAX_PACKET: raise ValueError('bootstrap_size')
            exact(size+4)
            if service is not None:
                serviced()
            self._frame_progress.pop(handle)
            return bytes(result)
        except TimeoutError:
            if failure:
                raise failure[0]
            raise
        finally:
            if not any(row.get('backend') is self and row.get('handle') == handle
                       and 'overlapped' in row for row in _QUARANTINE):
                self._frame_readers.remove(handle)
