"""User Goals & Values Layer (UGVL) — карта зон жизни и health.

Identity substrate реализован в `ugvl/` (person_resolver). Life areas/goals — design
(см. compass/system/layers.md).

Архитектурные ограничения:
- НЕ импортирует actuator-ы (только наблюдает).
- НЕ инициирует действий (Phase 6 разрешает initiative=allowed только
  через явный per-area policy).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# Канонический slice (Фаза 0.5): три зоны для bootstrapping.
SLICE_AREA_IDS: tuple[str, ...] = (
    "work",
    "family",
    "infra",
)


@dataclass(frozen=True, slots=True)
class AreaHealth:
    """Снимок здоровья зоны жизни."""
    area_id: str
    risk_level: str               # "green" | "yellow" | "red"
    last_meaningful_touch_at: float = 0.0
    cadence_satisfied: bool = True
    pending_debts: int = 0
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "SLICE_AREA_IDS",
    "AreaHealth",
]
