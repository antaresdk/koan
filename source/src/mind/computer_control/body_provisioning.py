"""Reviewed artifact pins for the private Body production composition.

The accepted inventory digest is operator configuration, never a request field.
Hashing a file does not accept it: the caller must provide an independently
accepted digest. Acquisition performs no process launch, capture or input.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import threading


class ProvisioningRefused(ValueError):
    pass


@dataclass(frozen=True)
class LaunchSpec:
    role: str
    executable: str
    argv: tuple[str, ...]


try:
    from mind.block_refs import is_digest as _digest
except ModuleNotFoundError:
    from block_refs import is_digest as _digest


def _path(value):
    if type(value) is not str or not value or '\x00' in value:
        raise ProvisioningRefused('artifact_path')
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts or str(path).startswith('\\\\'):
        raise ProvisioningRefused('artifact_path')
    for part in (path, *path.parents):
        facts = part.lstat()
        if part.is_symlink() or getattr(facts, 'st_file_attributes', 0) & 0x400:
            raise ProvisioningRefused('artifact_reparse')
    return path


class ReviewedArtifacts:
    """One retained file closure; close only after confirmed child exit.

    Inventory entries are absolute paths with exact hashes. Launch arguments
    must name inventoried files or fixed isolation flags. This primitive pins
    the declared closure; the operator review must cover its completeness and
    the child must enforce controlled import resolution. The local installing
    account, bundle directories, Windows and the installed .NET framework are
    trusted. Files are held against modification/replacement, but directories
    need not be read-only: pins do not prevent a same-user process from adding
    a new dependency after validation. This is local installation integrity,
    not isolation from hostile processes using the same account.
    """
    def __init__(self, inventory_path, accepted_digest):
        inspection = type(self) is ReviewedInspectionArtifacts
        if not inspection and type(self) is not ReviewedArtifacts:
            raise ProvisioningRefused('artifact_type')
        self._handles = []
        self._directories = set()
        self._lock = threading.RLock()
        self._users = 0
        self._closed = False
        self.digest = accepted_digest
        try:
            if not _digest(accepted_digest):
                raise ProvisioningRefused('inventory_acceptance_required')
            inventory_path = _path(inventory_path)
            self.inventory_path = str(inventory_path)
            raw = self._pin(inventory_path)
            if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != accepted_digest:
                raise ProvisioningRefused('inventory_mismatch')
            def pairs(rows):
                result = {}
                for key, value in rows:
                    if key in result:
                        raise ProvisioningRefused('inventory_duplicate')
                    result[key] = value
                return result
            document = json.loads(raw, object_pairs_hook=pairs)
            if (type(document) is not dict or set(document) != {'schema', 'files', 'launch'}
                    or document['schema'] != ('koan.body.inspection.inventory.v1' if inspection else 'koan.body.inventory.v2')
                    or type(document['files']) is not list or not 1 <= len(document['files']) <= 4096
                    or type(document['launch']) is not list or len(document['launch']) != (1 if inspection else 2)):
                raise ProvisioningRefused('inventory_schema')
            files = {}
            for row in document['files']:
                if type(row) is not dict or set(row) != {'path', 'sha256'} or not _digest(row['sha256']):
                    raise ProvisioningRefused('artifact_schema')
                path = _path(row['path'])
                key = os.path.normcase(str(path))
                if key in files:
                    raise ProvisioningRefused('artifact_duplicate')
                if hashlib.sha256(self._pin(path)).hexdigest() != row['sha256']:
                    raise ProvisioningRefused('artifact_mismatch')
                files[key] = row['sha256']
            specs = []
            for row in document['launch']:
                if (type(row) is not dict or set(row) != {'role', 'executable', 'argv'}
                        or row['role'] not in ({'inspection'} if inspection else {'observer', 'sender'}) or type(row['argv']) is not list
                        or len(row['argv']) > 16):
                    raise ProvisioningRefused('launch_schema')
                executable = str(_path(row['executable']))
                if os.path.normcase(executable) not in files:
                    raise ProvisioningRefused('launch_unpinned')
                for argument in row['argv']:
                    if inspection and argument == '--koan-body-target-inspection-v1':
                        continue
                    if argument not in ('-I', '-S', '-B', '-u'):
                        if os.path.normcase(str(_path(argument))) not in files:
                            raise ProvisioningRefused('launch_unpinned')
                specs.append(LaunchSpec(row['role'], executable, tuple(row['argv'])))
            if {spec.role for spec in specs} != ({'inspection'} if inspection else {'observer', 'sender'}):
                raise ProvisioningRefused('launch_roles')
            if inspection:
                if specs[0].argv != ('--koan-body-target-inspection-v1',):
                    raise ProvisioningRefused('inspection_selector')
            else:
                sender = next(spec for spec in specs if spec.role == 'sender')
                if sender.argv[:3] != ('-I', '-S', '-B') or len(sender.argv) != 4:
                    raise ProvisioningRefused('python_isolation_required')
            self.launch = tuple(sorted(specs, key=lambda spec: spec.role))
            self.files = frozenset(files)
            from .body_fence import verify_fence, verify_inspection_fence
            (verify_inspection_fence if inspection else verify_fence)(
                inventory_path.parent, self.launch, self.files, self._pin_directory, inventory_path)
        except BaseException:
            self.close()
            raise

    def _pin_directory(self, path):
        key = os.path.normcase(str(path))
        if key not in self._directories:
            self._open_pin(path, directory=True)
            self._directories.add(key)

    def _pin(self, path):
        for parent in reversed(path.parents):
            key = os.path.normcase(str(parent))
            if key not in self._directories:
                self._open_pin(parent, directory=True)
                self._directories.add(key)
        return self._open_pin(path)

    def _open_pin(self, path, *, directory=False):
        if os.name != 'nt':
            raise ProvisioningRefused('windows_required')
        import ctypes as c
        from ctypes import wintypes as w
        kernel = c.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
        kernel.CreateFileW.restype = w.HANDLE
        kernel.CloseHandle.argtypes = [w.HANDLE]
        kernel.CloseHandle.restype = w.BOOL
        kernel.GetFinalPathNameByHandleW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD]
        kernel.GetFinalPathNameByHandleW.restype = w.DWORD
        kernel.ReadFile.argtypes = [w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.c_void_p]
        kernel.ReadFile.restype = w.BOOL
        # Share READ only: every successfully acquired file denies write/delete
        # until this owner's close, including the independently accepted manifest.
        handle = kernel.CreateFileW(str(path), 0x80 if directory else 0x80000000,
            3 if directory else 1, None, 3, 0x00200000 | (0x02000000 if directory else 0), None)
        if handle in (None, c.c_void_p(-1).value):
            raise ProvisioningRefused('artifact_pin_failed')
        self._handles.append((kernel, handle))
        final = c.create_unicode_buffer(32768)
        size = kernel.GetFinalPathNameByHandleW(handle, final, len(final), 0)
        actual_path = os.path.normcase(final.value.removeprefix('\\\\?\\'))
        if not 0 < size < len(final) or actual_path != os.path.normcase(str(path)):
            raise ProvisioningRefused('artifact_redirected')
        kernel.GetFileInformationByHandle.argtypes = [w.HANDLE, c.c_void_p]
        kernel.GetFileInformationByHandle.restype = w.BOOL
        facts = c.create_string_buffer(52)
        if not kernel.GetFileInformationByHandle(handle, facts):
            raise ProvisioningRefused('artifact_identity_failed')
        attributes = int.from_bytes(facts.raw[:4], 'little')
        if attributes & 0x400 or bool(attributes & 0x10) != directory:
            raise ProvisioningRefused('artifact_reparse')
        if directory:
            return b''
        # Read the pinned handle itself, never resolve its pathname a second time.
        chunks = []
        total = 0
        while True:
            block = c.create_string_buffer(1024 * 1024)
            count = w.DWORD()
            if not kernel.ReadFile(handle, block, len(block), c.byref(count), None):
                raise ProvisioningRefused('artifact_read_failed')
            if not count.value:
                break
            total += count.value
            if total > 128 * 1024 * 1024:
                raise ProvisioningRefused('artifact_too_large')
            chunks.append(block.raw[:count.value])
        return b''.join(chunks)

    def close(self):
        with self._lock:
            if self._users:
                return False
            failed = []
            for kernel, handle in reversed(self._handles):
                if not kernel.CloseHandle(handle):
                    failed.append((kernel, handle))
            self._handles = failed
            self._closed = not failed
            if failed and self not in _RETAINED:
                # Keep handles owned; no claim of release on failed close.
                _RETAINED.append(self)
            return self._closed

    def _acquire(self):
        with self._lock:
            if self._closed:
                raise ProvisioningRefused('artifacts_closed')
            self._users += 1

    def _release(self):
        with self._lock:
            self._users -= 1


_RETAINED = []


class ReviewedInspectionArtifacts(ReviewedArtifacts):
    """Exact one-child inspection closure; still requires an accepted digest."""
