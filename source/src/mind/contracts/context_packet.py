"""Определяет неизменяемые структуры `TargetRef` и `ContextPacket` для передачи контекста.
Модуль обеспечивает строгую валидацию схемы и нормализацию данных при создании объектов.
Главные точки входа: классы `TargetRef` и `ContextPacket`.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _dict(value: Mapping[str, Any] | None) -> dict[str, Any]:
    return dict(value or {})


@dataclass(frozen=True, slots=True)
class TargetRef:
    type: str
    ref: str

    def __post_init__(self) -> None:
        if not _text(self.type):
            raise ValueError("target.type is required")
        if not _text(self.ref):
            raise ValueError("target.ref is required")
        object.__setattr__(self, "type", _text(self.type))
        object.__setattr__(self, "ref", _text(self.ref))

    @property
    def key(self) -> str:
        return f"{self.type}:{self.ref}"

    def to_dict(self) -> dict[str, str]:
        return {"type": self.type, "ref": self.ref}

    @classmethod
    def from_value(cls, value: "TargetRef | Mapping[str, Any] | str") -> "TargetRef":
        if isinstance(value, TargetRef):
            return value
        if isinstance(value, Mapping):
            return cls(type=_text(value.get("type")), ref=_text(value.get("ref")))
        text = _text(value)
        if ":" not in text:
            raise ValueError("target string must have '<type>:<ref>' shape")
        target_type, target_ref = text.split(":", 1)
        return cls(type=target_type, ref=target_ref)


@dataclass(frozen=True, slots=True)
class ContextPacket:
    schema_version: str
    capability_id: str
    target: TargetRef
    intent_summary: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    evidence: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    trust_signal: dict[str, Any] = field(default_factory=dict)
    freshness_s: float = 0.0
    uncertainty: dict[str, Any] = field(default_factory=dict)
    open_questions: tuple[str, ...] = field(default_factory=tuple)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        schema = _text(self.schema_version)
        capability = _text(self.capability_id)
        if not schema:
            raise ValueError("schema_version is required")
        if not capability:
            raise ValueError("capability_id is required")
        if not schema.startswith("context_packet."):
            raise ValueError("schema_version must start with 'context_packet.'")
        target = TargetRef.from_value(self.target)
        object.__setattr__(self, "schema_version", schema)
        object.__setattr__(self, "capability_id", capability)
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "intent_summary", _text(self.intent_summary))
        object.__setattr__(self, "data", _dict(self.data))
        object.__setattr__(self, "evidence", _tuple_of_dicts(self.evidence))
        object.__setattr__(self, "trust_signal", _dict(self.trust_signal))
        object.__setattr__(self, "freshness_s", _non_negative_float(self.freshness_s))
        object.__setattr__(self, "uncertainty", _dict(self.uncertainty))
        object.__setattr__(self, "open_questions", _tuple_of_text(self.open_questions))
        object.__setattr__(self, "metadata", _dict(self.metadata))

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["target"] = self.target.to_dict()
        return result

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ContextPacket":
        if not isinstance(data, Mapping):
            raise TypeError("ContextPacket.from_dict expects a mapping")
        return cls(
            schema_version=_text(data.get("schema_version")),
            capability_id=_text(data.get("capability_id") or data.get("capability")),
            target=TargetRef.from_value(data.get("target") or {}),
            intent_summary=_text(data.get("intent_summary")),
            data=_dict(data.get("data") if isinstance(data.get("data"), Mapping) else {}),
            evidence=_tuple_of_dicts(data.get("evidence")),
            trust_signal=_dict(data.get("trust_signal") if isinstance(data.get("trust_signal"), Mapping) else {}),
            freshness_s=_non_negative_float(data.get("freshness_s")),
            uncertainty=_dict(data.get("uncertainty") if isinstance(data.get("uncertainty"), Mapping) else {}),
            open_questions=_tuple_of_text(data.get("open_questions")),
            metadata=_dict(data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}),
        )


def _tuple_of_dicts(value: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()
    return tuple(dict(item) for item in value if isinstance(item, Mapping))


def _tuple_of_text(value: Any) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()
    return tuple(text for item in value if (text := _text(item)))


def _non_negative_float(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, number)


__all__ = ["ContextPacket", "TargetRef"]