"""Koan Self Layer (KSL) — собственные цели Koan.

В Phase 0 включена ТОЛЬКО сервисная половина:

- entity-тип ``self_goal`` (см. entity_registry);
- сигнал ``self_health_signal`` (через предметные сервисы);
- процессор `self_health_processor` (см. self_health.py);
- метрика ``self_health_red_minutes_per_day``.

Остальное (`self_evaluator`, автономные `self_action`, peer-протокол)
кодом присутствует, но выключено feature-flag'ами:
- KSL_SELF_EVALUATOR_ENABLED
- KSL_PEER_ENABLED

См. docs/strategy/KOAN_SELF_LAYER_2026-04-27.md, раздел
«Шаги встраивания в роадмап».
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# Виды self_goal (Фаза 0: активен только serve_user_goal).
SELF_GOAL_KINDS: tuple[str, ...] = (
    "serve_user_goal",   # активен с фазы 0
    "self_health",       # активен с фазы 0 (сервисная половина)
    "self_knowledge",    # резерв
    "peer_interaction",  # активен с фазы 9 (после gate)
)

# Канонические health-уровни (совпадают с UGVL для единообразия).
SELF_HEALTH_LEVELS: tuple[str, ...] = ("green", "yellow", "red")


@dataclass(frozen=True, slots=True)
class SelfGoal:
    """Собственная цель Koan."""
    goal_id: str
    kind: str                     # один из SELF_GOAL_KINDS
    title: str
    status: str = "active"        # "active" | "paused" | "done" | "dropped"
    priority: float = 0.5
    health: str = "green"         # для kind=self_health
    linked_user_goal_id: str = ""
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SelfHealthSample:
    """Один замер собственного здоровья (пишется в предметные сервисы)."""
    ts: float
    component: str                # "vector_store" | "agent_executor" | "prediction" | "cpu" | "ram"
    metric: str                   # "error_rate" | "latency_ms" | "drift" | "load_pct"
    value: float
    level: str = "green"          # один из SELF_HEALTH_LEVELS
    notes: str = ""


__all__ = [
    "SELF_GOAL_KINDS",
    "SELF_HEALTH_LEVELS",
    "SelfGoal",
    "SelfHealthSample",
]
