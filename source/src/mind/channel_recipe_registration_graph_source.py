"""Closed historical fixed-recipe registration facts. No runtime access claims."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import uuid

if __package__:
    from .channels.generic_web.graph_registration_descriptors import MANIFEST_JSON
    from .channel_graph_source import _trusted_root, _safe_path
    from .browser_graph_source import _publish
    from .satellite_graph_source import _check_runtime_ignore
else:
    from channels.generic_web.graph_registration_descriptors import MANIFEST_JSON
    from channel_graph_source import _trusted_root, _safe_path
    from browser_graph_source import _publish
    from satellite_graph_source import _check_runtime_ignore

ENABLE_ENV = 'KOAN_CHANNEL_RECIPE_REGISTRATION_GRAPH_OUTBOX'
SCHEMA = 'koan.channel.recipe-registration.v1'
BINDING_SCHEMA = 'koan.channel.recipe-registration.binding.v1'
REVISION = 'koan.bundled-web-registration.20261105.v1'
ADAPTER = 'channel_adapter_generic_web'
TRANSPORT = 'generic_web_recipe'
SLOT = 'graph_recipe_registration'
IDENTITY = re.compile(r'channel-recipe-registration:[0-9a-f]{32}')
PAIRS = {'hackernews_front': ('hackernews', '0a6a76e874304c3d60dcfa88e17c3e16ccdf961c2c81f805799af8d18803fb61'),
         'habr_feed': ('habr', 'e07372ea291057c5ad30da3ca337f700fee3d14f88653192f7ff90f38d6b3cb0')}
FIELDS = {'adapter', 'transport', 'recipe_id', 'service_id', 'descriptor_revision', 'descriptor_sha256'}


def canonical(value):
    def check(item):
        if type(item) is dict:
            if any(type(key) is not str for key in item):
                raise ValueError('Invalid JSON keys')
            for child in item.values():
                check(child)
        elif type(item) is list:
            for child in item:
                check(child)
        elif type(item) not in (str, int, float, bool, type(None)):
            raise ValueError('Invalid JSON types')
    check(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _manifest():
    value = json.loads(MANIFEST_JSON)
    if type(value) is not dict or set(value.get('recipes', {})) != set(PAIRS):
        raise ValueError('Invalid descriptor manifest')
    for key, (service, digest) in PAIRS.items():
        entry = value['recipes'][key]
        if (entry['descriptor_revision'] != REVISION or entry['service_id'] != service
                or entry['descriptor_sha256'] != digest
                or hashlib.sha256(canonical(entry['loaded_recipe_to_dict'])).hexdigest() != digest):
            raise ValueError('Invalid descriptor manifest')
    return value['recipes']


def trusted_descriptor(value):
    """Full canonical equality distinguishes native JSON types (including bool/int)."""
    if type(value) is not dict or type(value.get('id')) is not str or value['id'] not in PAIRS:
        raise ValueError('Unsupported descriptor')
    entry = _manifest()[value['id']]
    if canonical(value) != canonical(entry['loaded_recipe_to_dict']):
        raise ValueError('Unsupported descriptor')
    return deepcopy(entry)


class RegistryEvidence:
    """Short lived internal registry guard; caller metadata is never evidence."""
    def __init__(self, descriptor, unchanged):
        self._descriptor = deepcopy(descriptor)
        self._unchanged = unchanged
        self._open = True

    @property
    def descriptor(self):
        return deepcopy(self._descriptor)

    def valid(self):
        try:
            return self._open and self._unchanged() is True
        except Exception:
            return False

    def close(self):
        self._open = False


def _stamp(value):
    valid = False
    if type(value) is str:
        try:
            valid = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').strftime('%Y-%m-%dT%H:%M:%SZ') == value
        except (ValueError, OverflowError):
            pass
    if not valid:
        raise ValueError('Invalid timestamp')


def _pair(value):
    if any(type(value[k]) is not str for k in FIELDS):
        raise ValueError('Invalid registration types')
    recipe = value['recipe_id']
    if recipe not in PAIRS or (value['service_id'], value['descriptor_sha256']) != PAIRS[recipe] \
            or value['descriptor_revision'] != REVISION or value['adapter'] != ADAPTER or value['transport'] != TRANSPORT:
        raise ValueError('Invalid registration pair')


def normalize_binding(value):
    if type(value) is not dict or set(value) != FIELDS | {'schema', 'id', 'observed_at', 'descriptor'}:
        raise ValueError('Invalid binding')
    _pair(value)
    if type(value['schema']) is not str or value['schema'] != BINDING_SCHEMA or type(value['id']) is not str or not IDENTITY.fullmatch(value['id']):
        raise ValueError('Invalid binding identity')
    _stamp(value['observed_at'])
    entry = trusted_descriptor(value['descriptor'])
    if value['recipe_id'] != entry['loaded_recipe_to_dict']['id']:
        raise ValueError('Invalid binding descriptor')
    return deepcopy(value)


def new_binding(descriptor):
    entry = trusted_descriptor(descriptor)
    return normalize_binding(dict(schema=BINDING_SCHEMA, id='channel-recipe-registration:' + uuid.uuid4().hex,
        observed_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), adapter=ADAPTER, transport=TRANSPORT,
        recipe_id=descriptor['id'], service_id=entry['service_id'], descriptor_revision=REVISION,
        descriptor_sha256=entry['descriptor_sha256'], descriptor=deepcopy(descriptor)))


def recipe_slot(data, previous_data, intended, evidence):
    """Preserve a protected epoch on reset; only explicit guarded switches replace it."""
    metadata = data['metadata']
    metadata.pop(SLOT, None)
    previous = previous_data.get('metadata') or {}
    status = dict(status='disabled', reason='not_enabled')
    if data['adapter'] != ADAPTER:
        return status
    same_adapter = previous_data.get('adapter') == ADAPTER
    if same_adapter and SLOT in previous:
        metadata[SLOT] = deepcopy(previous[SLOT])
    if not intended:
        if same_adapter:
            for key in ('transport', 'recipe_id', 'recipe_path'):
                if key in previous:
                    metadata.setdefault(key, previous[key])
        return status
    if type(evidence) is not RegistryEvidence or not evidence.valid():
        # A stale module cannot establish whether a previous binding remains active.
        return dict(status='deferred', reason='snapshot_unavailable')
    descriptor = evidence.descriptor
    if metadata.get('recipe_id') != descriptor.get('id') or metadata.get('transport') != TRANSPORT:
        metadata.pop(SLOT, None)
        return dict(status='deferred', reason='descriptor_mismatch')
    old = None
    if SLOT in metadata:
        try:
            old = normalize_binding(metadata[SLOT])
        except Exception:
            return dict(status='deferred', reason='invalid_binding')
        if (previous.get('recipe_id') != old['recipe_id'] or previous.get('transport') != TRANSPORT
                or canonical(old['descriptor']) != canonical(descriptor)):
            metadata.pop(SLOT, None)
            old = None
    try:
        trusted_descriptor(descriptor)
    except Exception:
        metadata.pop(SLOT, None)
        return dict(status='deferred', reason='unsupported_descriptor')
    if os.environ.get(ENABLE_ENV) != '1':
        return status
    metadata[SLOT] = old if old is not None else new_binding(descriptor)
    return dict(status='bound', reason='saved')


def normalize_observation(value):
    if type(value) is not dict or set(value) != {'schema', 'source', 'id', 'observed_at', 'payload'}:
        raise ValueError('Invalid observation')
    if any(type(value[key]) is not str for key in ('schema', 'source', 'id')) or value['schema'] != SCHEMA or value['source'] != 'channels' or not IDENTITY.fullmatch(value['id']):
        raise ValueError('Invalid observation identity')
    _stamp(value['observed_at'])
    payload = value['payload']
    if type(payload) is not dict or set(payload) != FIELDS | {'evidence'} or type(payload['evidence']) is not str or payload['evidence'] != 'registered_recipe':
        raise ValueError('Invalid observation payload')
    _pair(payload)
    return deepcopy(value)


def observation(binding):
    binding = normalize_binding(binding)
    return normalize_observation(dict(schema=SCHEMA, source='channels', id=binding['id'],
        observed_at=binding['observed_at'], payload={**{key: binding[key] for key in FIELDS}, 'evidence': 'registered_recipe'}))


def export_registration(binding, data_root_provider=None):
    if os.environ.get(ENABLE_ENV) != '1':
        return dict(status='disabled', reason='not_enabled')
    if not callable(data_root_provider):
        return dict(status='deferred', reason='missing_data_root_provider')
    try:
        value = observation(binding)
        folder = _trusted_root(data_root_provider)
        for name in ('_graph_sources', 'channels', 'recipe-registrations', 'outbox'):
            folder = _safe_path(folder / name)
            _check_runtime_ignore(folder / 'observation.json')
            folder.mkdir(exist_ok=True)
        target = _safe_path(folder / (value['id'].split(':')[1] + '.json'))
        if not _publish(target, value):
            expected = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1) + '\n').replace('\n', os.linesep).encode('utf-8')
            if target.read_bytes() != expected:
                return dict(status='deferred', reason='conflict')
            return dict(status='already_exported', reason='same_observation')
        return dict(status='exported', reason='saved')
    except Exception:
        return dict(status='deferred', reason='outbox_error')
