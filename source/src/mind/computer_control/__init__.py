"""Computer Control Layer (CCL) — единый runtime для observe→act→verify→recover.

Partial implementation: runtime, verifier, route_selector, recovery (см. compass/system/layers.md).

Слой переиспользует существующие actuator-ы (`device_click`, `clipboard`,
`browser plugin`, Satellite) и sensor-ы (`active_window_get`, `smart_look`),
не дублирует их.

Архитектурные ограничения:
- НЕ импортирует ничего из `activity/`, `goals/`, `koan_self/`, `prediction/`.
- НЕ знает про идентификаторы зон или виды активностей (это верхние слои).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass(frozen=True, slots=True)
class SurfaceState:
    """Снимок поверхности (окна/документа/таба) перед действием."""
    surface_id: str = ""
    kind: str = ""          # "editor" | "browser" | "shell" | "system"
    title: str = ""
    fingerprint: str = ""   # хеш визуального/DOM-состояния (для verify)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """Декларативное описание действия для runtime."""
    capability: str         # "focus" | "edit" | "click" | "type" | "navigate" | "save"
    target: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    timeout_sec: float = 10.0


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Итог верификации после действия."""
    success: bool
    reason: str = ""
    surface_after: Optional[SurfaceState] = None
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ControlSession:
    """Связка observe→act→verify в одном вызове."""
    session_id: str
    started_ts: float
    backend: str = ""       # "filesystem" | "browser_dom" | "pointer_vision"
    notes: str = ""


__all__ = [
    "SurfaceState",
    "ActionSpec",
    "VerificationResult",
    "ControlSession",
]
