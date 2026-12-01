"""Validate a reviewed local installation without changing filesystem policy.

File pins protect accepted bytes and directory identity for the cohort lifetime.
The installing account and its writable directories remain trusted: this check
rejects unexpected files present at acquisition, not later hostile additions by
another process running as that account. It is not a filesystem sandbox.
"""
from __future__ import annotations

import os
from pathlib import Path

from .body_provisioning import ProvisioningRefused, _path


def _inside(path, root):
    return os.path.normcase(str(path)).startswith(os.path.normcase(str(root)) + os.sep)


def _platform(path):
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                       r'SOFTWARE\Microsoft\Windows\CurrentVersion') as key:
        program_files = Path(winreg.QueryValueEx(key, 'ProgramFilesDir')[0])
    root = _path(str(program_files / 'dotnet'))
    if not _inside(path, root):
        return False
    relative = tuple(part.lower() for part in path.relative_to(root).parts)
    # Same reviewed sets as signal-timer/body_bundle.py, which pins only the
    # version the apphost loads.
    return (len(relative) >= 4 and
            ((relative[:2] == ('shared', 'microsoft.netcore.app')
              and relative[2] in {'8.0.13', '8.0.33'}) or
             (relative[:2] == ('shared', 'microsoft.windowsdesktop.app')
              and relative[2] in {'8.0.13', '8.0.33'}) or
             (relative[:2] == ('host', 'fxr') and relative[2] in {'8.0.13', '8.0.33', '9.0.17'})))


def _verify_common(root, launch, files, pin_directory, inventory_path):
    if os.name != 'nt':
        raise ProvisioningRefused('windows_required')
    root = _path(str(root))
    for filename in files:
        path = _path(filename)
        if not _inside(path, root):
            if not _platform(path):
                raise ProvisioningRefused('artifact_outside_fence')
    for spec in launch:
        if not _inside(Path(spec.executable), root):
            raise ProvisioningRefused('launch_outside_fence')
    inventory_key = os.path.normcase(str(inventory_path))
    for directory, subdirs, filenames in os.walk(root, followlinks=False):
        path = _path(directory)
        pin_directory(path)
        for name in subdirs:
            _path(str(path / name))
        for filename in filenames:
            key = os.path.normcase(str(_path(str(path / filename))))
            if key not in files and key != inventory_key:
                raise ProvisioningRefused('uninventoried_bundle_file')


def verify_fence(root, launch, files, pin_directory, inventory_path):
    """Ordinary two-child bundle, including its isolated Python sender."""
    _verify_common(root, launch, files, pin_directory, inventory_path)
    sender = next(spec for spec in launch if spec.role == 'sender')
    python_root = Path(sender.executable).parent
    expected = {os.path.normcase(str(python_root / part)) for part in ('Lib', 'DLLs')}
    for filename in ('python._pth', 'python314._pth'):
        path = python_root / filename
        if os.path.normcase(str(path)) not in files:
            raise ProvisioningRefused('python_path_unpinned')
        entries = [line.strip() for line in path.read_text(encoding='utf8').splitlines()
                   if line.strip() and not line.lstrip().startswith('#')]
        if len(entries) != 2 or {os.path.normcase(entry) for entry in entries} != expected:
            raise ProvisioningRefused('python_path_uncontrolled')


def verify_inspection_fence(root, launch, files, pin_directory, inventory_path):
    """Closed single native child, with no Python bootstrap surface."""
    if type(launch) is not tuple or len(launch) != 1 or launch[0].role != 'inspection':
        raise ProvisioningRefused('inspection_launch')
    _verify_common(root, launch, files, pin_directory, inventory_path)
