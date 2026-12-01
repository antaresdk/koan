"""Session-local Body capability authority; no persistence or network admission."""
import hashlib
import hmac
import json
import re
import secrets
import threading
import time


def body_arguments(action):
    return {'capability':action.capability,'target':action.target,'payload':action.payload,
            'timeout_sec':action.timeout_sec}


def binding_digest(**binding):
    return hashlib.sha256(json.dumps(binding,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


class BodyAuthority:
    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self._key = secrets.token_bytes(32)
        self._passes = {}
        self._lock = threading.Lock()

    def issue(self, *, request_id,tool,op,space_scope,device_scope,route,args,script_version,budget_ms):
        if (tool != 'hands' or op != 'run' or route != 'pointer_vision'
                or not isinstance(request_id,str) or not re.fullmatch('[0-9a-f]{32}',request_id)
                or not space_scope or not device_scope or not script_version):
            raise ValueError('invalid capability binding')
        if type(budget_ms) is not int or not 0 < budget_ms <= 60000:
            raise ValueError('invalid capability budget')
        binding = dict(request_id=request_id,tool=tool,op=op,space_scope=space_scope,
                       device_scope=device_scope,route=route,args=args,script_version=script_version)
        digest = binding_digest(**binding)
        pass_id = secrets.token_hex(24)
        signature = hmac.new(self._key,(pass_id+digest).encode(),hashlib.sha256).hexdigest()
        with self._lock:
            self._passes[pass_id] = [digest,self.clock()+budget_ms/1000,'issued']
        return pass_id+'.'+signature

    def _issue_inspection(self, binding, registry):
        """Closed variant: a registered binding, never caller-selected route text."""
        from .body_inspection import InspectionBinding, InspectionRegistry
        if (type(binding) is not InspectionBinding or type(registry) is not InspectionRegistry
                or not registry.valid(binding)):
            raise ValueError('inspection_binding_required')
        budget_ms = binding.prepared.budget_ms
        if type(budget_ms) is not int or not 0 < budget_ms <= 60000:
            raise ValueError('inspection_budget')
        digest = hashlib.sha256(binding.descriptor).hexdigest()
        pass_id = secrets.token_hex(24)
        signature = hmac.new(self._key,(pass_id+digest).encode(),hashlib.sha256).hexdigest()
        with self._lock:
            self._passes[pass_id] = [digest, min(self.clock()+budget_ms/1000,
                binding.prepared.deadline), 'issued', binding, registry]
        if not registry.valid(binding):
            self.revoke(pass_id+'.'+signature)
            raise ValueError('inspection_binding_required')
        return pass_id+'.'+signature

    def _inspection_row(self, token, binding, registry):
        from .body_inspection import InspectionBinding, InspectionRegistry
        if (type(binding) is not InspectionBinding or type(registry) is not InspectionRegistry
                or type(token) is not str
                or not re.fullmatch('[0-9a-f]{48}\\.[0-9a-f]{64}', token)):
            return None
        pass_id, signature = token.split('.')
        row = self._passes.get(pass_id)
        if (row is None or len(row) != 5 or row[3] is not binding or row[4] is not registry
                or row[2] != 'issued' or row[1] <= self.clock()):
            return None
        digest = hashlib.sha256(binding.descriptor).hexdigest()
        expected = hmac.new(self._key,(pass_id+digest).encode(),hashlib.sha256).hexdigest()
        return row if digest == row[0] and hmac.compare_digest(signature, expected) else None

    def _validate_inspection(self, token, binding, registry):
        if not registry.valid(binding):
            return False
        with self._lock:
            found = self._inspection_row(token, binding, registry) is not None
        return found and registry.valid(binding)

    def _consume_inspection(self, token, binding, registry):
        if not registry.valid(binding):
            return False
        with self._lock:
            row = self._inspection_row(token, binding, registry)
            if row is None:
                return False
            row[2] = 'consumed'
        return registry.valid(binding)

    def _valid(self,token,binding):
        if not isinstance(token,str) or not re.fullmatch('[0-9a-f]{48}\\.[0-9a-f]{64}',token):
            return None
        pass_id,signature = token.split('.')
        row = self._passes.get(pass_id)
        try:
            digest = binding_digest(**binding)
        except (TypeError,ValueError):
            return None
        if row is None or row[0] != digest or row[1] <= self.clock() or row[2] != 'issued':
            return None
        expected = hmac.new(self._key,(pass_id+digest).encode(),hashlib.sha256).hexdigest()
        return row if hmac.compare_digest(signature,expected) else None

    def validate(self,token,**binding):
        with self._lock:
            return self._valid(token,binding) is not None

    def consume(self,token,**binding):
        with self._lock:
            row = self._valid(token,binding)
            if row is None:
                return False
            row[2] = 'consumed'
            return True

    def revoke(self,token):
        with self._lock:
            row = self._passes.get(str(token).split('.')[0])
            if row:
                row[2] = 'revoked'
