"""Неизменяемые контракты данных для идентификации участников и атрибуции действий.
Модуль обеспечивает безопасную сериализацию и валидацию PII-данных через `to_dict` и `from_dict`.
Главные точки входа: `IdentifierSighting`, `ParticipantEvidence`, `SurfaceEvent`, `PersonAttribution`.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Mapping


_PARTICIPANT_EVIDENCE_TYPES = frozenset(
    {
        "voice_embedding",
        "displayed_name",
        "phone_number_redacted",
        "handle",
        "video_face_embedding",
    }
)
_FORBIDDEN_EXTRA_KEYS = frozenset({
    "raw",
    "raw_value",
    "raw_pii",
    "identifier_value",
    "phone_number",
    "email",
})
_FORBIDDEN_SURFACE_SNAPSHOT_KEYS = frozenset({
    "person_id",
    "raw_screenshot",
    "raw_image",
    "image_bytes",
    "screenshot_bytes",
})


def _validate_confidence(value: float) -> None:
    if not 0.0 <= float(value) <= 1.0:
        raise ValueError("confidence must be between 0.0 and 1.0")


def _coerce_from_dict(cls, data: Mapping[str, Any]):
    if not isinstance(data, Mapping):
        raise TypeError(f"{cls.__name__}.from_dict expects a mapping")
    allowed = {meta.name for meta in fields(cls)}
    incoming = dict(data)
    extras = set(incoming) - allowed
    if extras:
        forbidden = sorted(extras & _FORBIDDEN_EXTRA_KEYS)
        if forbidden:
            raise ValueError(f"raw PII fields are not allowed: {', '.join(forbidden)}")
        raise ValueError(f"unexpected fields for {cls.__name__}: {', '.join(sorted(extras))}")
    return cls(**incoming)


@dataclass(frozen=True, slots=True)
class IdentifierSighting:
    identifier_type: str
    value_redacted: str
    value_hmac: str
    role_hint: str | None
    evidence_refs: tuple[str, ...] = field(default_factory=tuple)
    surface_id: str = ""
    recorded_action_id: str = ""
    ts: float = field(default_factory=time.time)
    confidence: float = 0.0
    person_id: str | None = None
    pii_ref: str | None = None

    def __post_init__(self) -> None:
        if not str(self.identifier_type or "").strip():
            raise ValueError("identifier_type is required")
        if not str(self.value_redacted or "").strip():
            raise ValueError("value_redacted is required")
        if not str(self.value_hmac or "").strip():
            raise ValueError("value_hmac is required")
        _validate_confidence(self.confidence)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IdentifierSighting":
        return _coerce_from_dict(cls, data)


@dataclass(frozen=True, slots=True)
class ParticipantEvidence:
    activity_id: str
    speaker_id: str
    evidence_type: str
    evidence_payload: dict[str, Any]
    ts: float = field(default_factory=time.time)
    confidence: float = 0.0
    person_id: str | None = None

    def __post_init__(self) -> None:
        if self.evidence_type not in _PARTICIPANT_EVIDENCE_TYPES:
            allowed = ", ".join(sorted(_PARTICIPANT_EVIDENCE_TYPES))
            raise ValueError(f"unsupported evidence_type '{self.evidence_type}', expected one of: {allowed}")
        if not isinstance(self.evidence_payload, dict):
            raise TypeError("evidence_payload must be a dict")
        _validate_confidence(self.confidence)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ParticipantEvidence":
        return _coerce_from_dict(cls, data)


@dataclass(frozen=True, slots=True)
class SurfaceEvent:
    event_id: str
    timestamp: float
    source: str
    surface_id: str
    event_type: str
    state_snapshot: dict[str, Any]
    evidence_refs: tuple[str, ...] = field(default_factory=tuple)
    confidence: float = 0.0

    def __post_init__(self) -> None:
        if not str(self.event_id or "").strip():
            raise ValueError("event_id is required")
        if not str(self.source or "").strip():
            raise ValueError("source is required")
        if not str(self.event_type or "").strip():
            raise ValueError("event_type is required")
        if not isinstance(self.state_snapshot, dict):
            raise TypeError("state_snapshot must be a dict")
        forbidden = sorted(set(self.state_snapshot) & _FORBIDDEN_SURFACE_SNAPSHOT_KEYS)
        if forbidden:
            raise ValueError(f"raw surface payload fields are not allowed: {', '.join(forbidden)}")
        _validate_confidence(self.confidence)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SurfaceEvent":
        if not isinstance(data, Mapping):
            raise TypeError("SurfaceEvent.from_dict expects a mapping")
        if "person_id" in data:
            raise ValueError("SurfaceEvent must not contain person_id")
        incoming = dict(data)
        if "evidence_refs" in incoming:
            incoming["evidence_refs"] = tuple(incoming.get("evidence_refs") or ())
        if "state_snapshot" in incoming:
            incoming["state_snapshot"] = dict(incoming.get("state_snapshot") or {})
        return _coerce_from_dict(cls, incoming)


@dataclass(frozen=True, slots=True)
class PersonAttribution:
    person_id: str
    target_kind: str
    target_id: str
    confidence: float
    reason: str
    ts: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if not str(self.person_id or "").strip():
            raise ValueError("person_id is required")
        if not str(self.target_kind or "").strip():
            raise ValueError("target_kind is required")
        if not str(self.target_id or "").strip():
            raise ValueError("target_id is required")
        _validate_confidence(self.confidence)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PersonAttribution":
        return _coerce_from_dict(cls, data)


__all__ = [
    "IdentifierSighting",
    "ParticipantEvidence",
    "SurfaceEvent",
    "PersonAttribution",
]