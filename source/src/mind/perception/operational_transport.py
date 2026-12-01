"""Strict latest-state files and wake request/ack mailbox, without capture data."""
from dataclasses import asdict, fields
import json
from pathlib import Path
import os
from domain_services import (DeliveryMeta, DeliveryAck, CallStateSnapshot,
                            SpeechActivitySnapshot, SensorState, WakeRequest)

_SCHEMAS = {"call": CallStateSnapshot, "speech": SpeechActivitySnapshot,
            "microphone": SensorState, "camera": SensorState}


def _decode(cls, data):
    if type(data) is not dict or set(data) != {f.name for f in fields(cls)}:
        raise ValueError("unexpected operational fields")
    data = dict(data)
    meta = data.pop("meta")
    if type(meta) is not dict or set(meta) != {f.name for f in fields(DeliveryMeta)}:
        raise ValueError("invalid operational metadata")
    data["meta"] = DeliveryMeta(**meta)
    if cls is CallStateSnapshot and type(data["reasons"]) is list:
        data["reasons"] = tuple(data["reasons"])
    return cls(**data)


def _read(path):
    if path.stat().st_size > 8192:
        raise ValueError("operational message exceeds limit")
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".pending")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps(data, ensure_ascii=True))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class OperationalPublisher:
    """Producer-side transport; never imported by the main autonomy runtime."""
    def __init__(self, data_root):
        self.root = Path(data_root) / "_operational" / "perception"

    def publish_call(self, value: CallStateSnapshot):
        self._publish("call", value)

    def publish_speech(self, value: SpeechActivitySnapshot):
        self._publish("speech", value)

    def publish_sensor(self, value: SensorState):
        self._publish(value.modality, value)

    def apply_call_state(self, value):
        self.publish_call(value)
        return DeliveryAck(value.meta.message_id, "accepted")

    def apply_speech_state(self, value):
        self.publish_speech(value)
        return DeliveryAck(value.meta.message_id, "accepted")

    def apply_sensor_state(self, value):
        self.publish_sensor(value)
        return DeliveryAck(value.meta.message_id, "accepted")

    def submit_wake(self, value):
        try:
            self.request_wake(value)
            return DeliveryAck(value.meta.message_id, "accepted")
        except (RuntimeError, OSError) as exc:
            return DeliveryAck(value.meta.message_id, "unavailable", type(exc).__name__, True)

    def _publish(self, name, value):
        from domain_services import DomainServices
        validator = DomainServices()
        method = "apply_call_state" if name == "call" else "apply_speech_state" if name == "speech" else "apply_sensor_state"
        ack = getattr(validator, method)(value)
        if ack.status != "accepted":
            raise ValueError(ack.reason)
        _atomic(self.root / f"{name}.json", asdict(value))

    def request_wake(self, request: WakeRequest):
        from domain_services import DomainServices
        validator = DomainServices(wake_handler=lambda _: True)
        ack = validator.submit_wake(request)
        if ack.status != "accepted":
            raise ValueError(ack.reason)
        # One outstanding request prevents queue overflow and retains failed delivery.
        path = self.root / "wake_request.json"
        if path.exists():
            previous = _decode(WakeRequest, _read(path))
            ack_path = self.root / "wake_ack.json"
            if not ack_path.exists():
                raise RuntimeError("wake delivery pending")
            result = _read(ack_path)
            if result.get("message_id") != previous.meta.message_id or result.get("status") not in {"accepted", "duplicate"}:
                raise RuntimeError("wake delivery pending")
        _atomic(path, asdict(request))


class OperationalClient:
    """Consumer only reads bounded classified values and acknowledges wake requests."""
    def __init__(self, data_root):
        self.root = Path(data_root) / "_operational" / "perception"

    def poll(self, services):
        acknowledgements = []
        for name, cls in _SCHEMAS.items():
            path = self.root / f"{name}.json"
            if not path.exists():
                continue
            try:
                value = _decode(cls, _read(path))
                method = services.apply_call_state if name == "call" else services.apply_speech_state if name == "speech" else services.apply_sensor_state
                acknowledgements.append(method(value))
            except (ValueError, TypeError, OSError) as exc:
                acknowledgements.append(DeliveryAck("", "rejected", type(exc).__name__))
        request_path = self.root / "wake_request.json"
        if request_path.exists():
            try:
                request = _decode(WakeRequest, _read(request_path))
                ack_path = self.root / "wake_ack.json"
                previous = _read(ack_path) if ack_path.exists() else None
                if previous and previous.get("message_id") == request.meta.message_id and previous.get("status") in {"accepted", "duplicate"}:
                    ack = DeliveryAck(request.meta.message_id, "duplicate")
                elif previous and previous.get("message_id") == request.meta.message_id and previous.get("status") == "dispatching":
                    # Crash between effect and acknowledgement is uncertain. Never
                    # execute twice; durable handler must reconcile this request.
                    ack = services.reconcile_wake(request)
                    if ack.status in {"accepted", "duplicate"}:
                        _atomic(ack_path, asdict(ack))
                else:
                    _atomic(ack_path, {"message_id": request.meta.message_id, "status": "dispatching"})
                    ack = services.submit_wake(request)
                    if ack.status != "unavailable" or ack.reason in {"wake_handler_missing", "handler_failed"} or services._wake_handler_durable:
                        _atomic(ack_path, asdict(ack))
                acknowledgements.append(ack)
            except (ValueError, TypeError, OSError) as exc:
                acknowledgements.append(DeliveryAck("", "rejected", type(exc).__name__))
        return acknowledgements
