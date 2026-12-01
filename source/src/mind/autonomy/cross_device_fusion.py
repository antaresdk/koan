"""Clock-correct classified device states without a raw timeline or event buffer."""
from dataclasses import dataclass, replace
import math
from domain_services import (CallStateSnapshot, SpeechActivitySnapshot, SensorState, WakeRequest)


@dataclass
class IngestionResult:
    device_id: str
    written: int = 0
    rejected: int = 0


class CrossDeviceFusion:
    def __init__(self, *, domain_services, host_device_id="host"):
        self._services = domain_services
        self._host_id = host_device_id
        self._clocks = {}

    def record_clock_sample(self, device_id, *, t1_host_send, t2_remote_recv,
                            t3_remote_send, t4_host_recv):
        stamps = (t1_host_send, t2_remote_recv, t3_remote_send, t4_host_recv)
        if not all(type(v) in (int, float) and math.isfinite(v) for v in stamps):
            raise ValueError("invalid clock sample")
        if t4_host_recv < t1_host_send or t3_remote_send < t2_remote_recv:
            raise ValueError("invalid clock ordering")
        if device_id not in self._clocks and len(self._clocks) >= 128:
            raise ValueError("clock device capacity")
        sample = ((t2_remote_recv-t1_host_send)+(t3_remote_send-t4_host_recv))/2
        old, count = self._clocks.get(device_id, (0.0, 0))
        offset = old + (sample-old)/(count+1)
        self._clocks[device_id] = (offset, count+1)
        return offset

    def get_offset_sec(self, device_id):
        return self._clocks.get(device_id, (0.0, 0))[0]

    def ingest_remote_states(self, device_id, states):
        result = IngestionResult(device_id)
        if device_id == self._host_id:
            result.rejected = sum(1 for _ in states)
            return result
        for state in states:
            if type(state) not in {CallStateSnapshot, SpeechActivitySnapshot, SensorState, WakeRequest}:
                result.rejected += 1
                continue
            if state.meta.device_id != device_id:
                result.rejected += 1
                continue
            offset = self.get_offset_sec(device_id)
            updates = {"meta": replace(state.meta, observed_at=state.meta.observed_at-offset)}
            if hasattr(state, "valid_until"):
                updates["valid_until"] = state.valid_until-offset
            state = replace(state, **updates)
            method = (self._services.apply_call_state if type(state) is CallStateSnapshot else
                      self._services.apply_speech_state if type(state) is SpeechActivitySnapshot else
                      self._services.apply_sensor_state if type(state) is SensorState else self._services.submit_wake)
            ack = method(state)
            if ack.status in {"accepted", "duplicate"}:
                result.written += 1
            else:
                result.rejected += 1
        return result

    def reset_clock(self, device_id=None):
        if device_id is None:
            self._clocks.clear()
        else:
            self._clocks.pop(device_id, None)
