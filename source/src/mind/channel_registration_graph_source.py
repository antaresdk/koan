"""Closed, opt-in historical Telegram transport registration observations."""
from datetime import datetime, timezone
import json
import os
import re
import uuid
if __package__:
    from .channel_graph_source import _trusted_root, _safe_path
    from .browser_graph_source import _publish
    from .satellite_graph_source import _check_runtime_ignore
else:
    from channel_graph_source import _trusted_root, _safe_path
    from browser_graph_source import _publish
    from satellite_graph_source import _check_runtime_ignore

ENABLE_ENV = 'KOAN_CHANNEL_REGISTRATION_GRAPH_OUTBOX'
SCHEMA = 'koan.channel.registration.v1'
BINDING_SCHEMA = 'koan.channel.registration.binding.v1'
IDENTITY = re.compile(r'channel-registration:[0-9a-f]{32}')


def _stamp(value):
    valid = False
    if type(value) is str:
        try:
            valid = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').strftime('%Y-%m-%dT%H:%M:%SZ') == value
        except (ValueError, OverflowError):
            pass
    # Raise outside the handler so the raw parser exception is not retained.
    if not valid:
        raise ValueError('Invalid timestamp')


def normalize_binding(value):
    if type(value) is not dict or set(value) != {'schema','id','observed_at','adapter','service_id'}:
        raise ValueError('Invalid binding')
    if any(type(v) is not str for v in value.values()):
        raise ValueError('Invalid binding types')
    if value['schema'] != BINDING_SCHEMA or value['adapter'] != 'telegram_monitor_adapter' or value['service_id'] != 'telegram':
        raise ValueError('Invalid binding')
    if type(value['id']) is not str or not IDENTITY.fullmatch(value['id']):
        raise ValueError('Invalid identity')
    _stamp(value['observed_at'])
    return dict(value)


def new_binding():
    return normalize_binding(dict(schema=BINDING_SCHEMA,id='channel-registration:'+uuid.uuid4().hex,
        observed_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),adapter='telegram_monitor_adapter',service_id='telegram'))


def normalize_observation(value):
    if type(value) is not dict or set(value) != {'schema','source','id','observed_at','payload'}:
        raise ValueError('Invalid observation')
    if any(type(value[k]) is not str for k in ('schema','source','id','observed_at')):
        raise ValueError('Invalid observation types')
    if value['schema'] != SCHEMA or value['source'] != 'channels':
        raise ValueError('Invalid observation')
    if type(value['id']) is not str or not IDENTITY.fullmatch(value['id']):
        raise ValueError('Invalid identity')
    _stamp(value['observed_at'])
    if type(value['payload']) is not dict or value['payload'] != dict(adapter='telegram_monitor',service_id='telegram',evidence='registered_transport'):
        raise ValueError('Invalid payload')
    if any(type(v) is not str for v in value['payload'].values()):
        raise ValueError('Invalid payload types')
    return dict(value,payload=dict(value['payload']))


def observation(binding):
    binding=normalize_binding(binding)
    return normalize_observation(dict(schema=SCHEMA,source='channels',id=binding['id'],observed_at=binding['observed_at'],
        payload=dict(adapter='telegram_monitor',service_id='telegram',evidence='registered_transport')))


def export_registration(binding, data_root_provider=None):
    if os.environ.get(ENABLE_ENV) != '1':
        return dict(status='disabled',reason='not_enabled')
    if not callable(data_root_provider):
        return dict(status='deferred',reason='missing_data_root_provider')
    try:
        value=observation(binding)
        folder=_trusted_root(data_root_provider)
        for name in ('_graph_sources','channels','registrations','outbox'):
            folder=_safe_path(folder/name)
            _check_runtime_ignore(folder/'observation.json')
            folder.mkdir(exist_ok=True)
        target=_safe_path(folder/(value['id'].split(':')[1]+'.json'))
        if not _publish(target,value):
            # Require exact canonical bytes, not merely equivalent parsed JSON.
            expected=(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=1)+'\n').replace('\n', os.linesep).encode('utf-8')
            if target.read_bytes()!=expected:
                return dict(status='deferred',reason='conflict')
            return dict(status='already_exported',reason='same_observation')
        return dict(status='exported',reason='saved')
    except Exception:
        return dict(status='deferred',reason='outbox_error')
