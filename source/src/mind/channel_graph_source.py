"""Opt-in immutable observations of authenticated, persisted preset email accounts.

Only closed public service IDs and random local identities cross this boundary.
The caller proves authentication; this module performs no channel or graph calls.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import uuid

if __package__:
    from .browser_graph_source import _publish
    from .satellite_graph_source import _check_runtime_ignore
else:
    from browser_graph_source import _publish
    from satellite_graph_source import _check_runtime_ignore

ENABLE_ENV = 'KOAN_CHANNEL_GRAPH_OUTBOX'
SCHEMA = 'koan.channel.observation.v1'
DEVICE_SCHEMA = 'koan.channel.device.v1'
SERVICES = frozenset(('imap.gmail.com', 'imap.mail.ru', 'imap.yandex.ru',
                      'imap.yandex.com', 'outlook.office365.com'))
HEX = re.compile(r'^[0-9a-f]{32}$')
DEVICE = re.compile(r'^channel-host:[0-9a-f]{32}$')
ACCOUNT = re.compile(r'^channel-account:[0-9a-f]{32}$')


def normalize_observation(value):
    """Strict closed envelope; shared with the offline adapter."""
    if not isinstance(value, dict) or set(value) != {'schema', 'source', 'id', 'observed_at', 'device_id', 'payload'}:
        raise ValueError('Invalid observation fields')
    if value['schema'] != SCHEMA or value['source'] != 'channels':
        raise ValueError('Unsupported observation')
    for key, pattern in (('id', HEX), ('device_id', DEVICE)):
        if not isinstance(value[key], str) or not pattern.fullmatch(value[key]):
            raise ValueError('Invalid identity')
    stamp = value['observed_at']
    if not isinstance(stamp, str) or datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ').strftime('%Y-%m-%dT%H:%M:%SZ') != stamp:
        raise ValueError('Invalid timestamp')
    payload = value['payload']
    if not isinstance(payload, dict) or set(payload) != {'adapter', 'service_id', 'account_id', 'evidence'}:
        raise ValueError('Invalid payload fields')
    if payload['adapter'] != 'email_imap' or payload['evidence'] != 'registered_and_imap_authenticated' \
            or not isinstance(payload['service_id'], str) or payload['service_id'] not in SERVICES \
            or not isinstance(payload['account_id'], str) or not ACCOUNT.fullmatch(payload['account_id']):
        raise ValueError('Invalid payload')
    # Copy without retaining arbitrary mutable input references.
    return dict(value, payload=dict(payload))


def _safe_path(path):
    """Reject reparse points on every existing component, including the root."""
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Redirected path')
    if path.absolute() != path.resolve():
        raise ValueError('Redirected path')
    return path


def _trusted_root(provider):
    value = provider()
    if not isinstance(value, (str, os.PathLike)) or not str(value) or str(value).startswith(('\\\\', '//')):
        raise ValueError('Invalid root')
    root = Path(value)
    if not root.is_absolute() or '..' in root.parts or not root.is_dir():
        raise ValueError('Invalid root')
    _safe_path(root)
    if os.name == 'nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) == 4:
            raise ValueError('Network root')
    return root


def export_authenticated_email(service_id, account_id, data_root_provider=None, *, observation_id=None, observed_at=None):
    """Never change connection success; diagnostics are bounded codes without PII."""
    if os.environ.get(ENABLE_ENV) != '1':
        return dict(status='disabled', reason='not_enabled')
    if not callable(data_root_provider):
        return dict(status='deferred', reason='missing_data_root_provider')
    try:
        # Validate caller fields before creating either identity or directories.
        stamp = observed_at if observed_at is not None else datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        identity = observation_id if observation_id is not None else uuid.uuid4().hex
        value = dict(schema=SCHEMA, source='channels', id=identity, observed_at=stamp,
                     device_id='channel-host:' + '0' * 32, payload=dict(adapter='email_imap',
                     service_id=service_id, account_id=account_id, evidence='registered_and_imap_authenticated'))
        normalize_observation(value)
        root = _trusted_root(data_root_provider)
        folder = root
        for name in ('_graph_sources', 'channels', 'outbox'):
            folder = _safe_path(folder / name)
            _check_runtime_ignore(folder / 'observation.json')
            folder.mkdir(exist_ok=True)
        binding = _safe_path(folder.parent / 'device.json')
        if not binding.exists():
            _publish(binding, dict(schema=DEVICE_SCHEMA, device_id='channel-host:' + uuid.uuid4().hex))
        device = json.loads(binding.read_text(encoding='utf-8'))
        if not isinstance(device, dict) or set(device) != {'schema', 'device_id'} or device['schema'] != DEVICE_SCHEMA \
                or not isinstance(device['device_id'], str) or not DEVICE.fullmatch(device['device_id']):
            raise ValueError('Invalid device binding')
        value['device_id'] = device['device_id']
        target = _safe_path(folder / (identity + '.json'))
        if not _publish(target, value):
            existing = normalize_observation(json.loads(target.read_text(encoding='utf-8')))
            if existing != value:
                return dict(status='deferred', reason='conflict')
            return dict(status='already_exported', reason='same_observation')
        return dict(status='exported', reason='saved')
    except Exception:
        return dict(status='deferred', reason='outbox_error')
