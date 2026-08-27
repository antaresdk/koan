"""Prediction Layer — замыкание трёх слоёв через предсказания.

Phase 0: только метрики. Реализация predictor-ов — Phase 4.

Архитектурные ограничения:
- НЕ импортирует actuator-ы (predictor никогда сам не действует — это
  забота вышестоящего initiative-движка в Phase 6).
- Импортирует контракты `activity/`, `goals/`, `koan_self/` для построения
  контекста (читает, не пишет).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# Окна метрики `prediction_hit_rate`.
HIT_RATE_WINDOWS_SEC: tuple[int, ...] = (30, 300, 3600, 86400)


@dataclass(frozen=True, slots=True)
class PredictionRecord:
    """Запись об одном предсказании (для последующего сравнения с фактом)."""
    prediction_id: str
    ts: float
    predicted_action: str         # формализованное описание ожидаемого действия
    confidence: float             # 0.0..1.0
    time_window_sec: int          # из HIT_RATE_WINDOWS_SEC
    area_id: str = ""
    activity_id: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HitRateSnapshot:
    """Текущее значение `prediction_hit_rate` по окнам."""
    ts: float
    by_window_sec: dict[int, float] = field(default_factory=dict)
    sample_size: dict[int, int] = field(default_factory=dict)
    false_proactive_rate: float = 0.0


__all__ = [
    "HIT_RATE_WINDOWS_SEC",
    "PredictionRecord",
    "HitRateSnapshot",
]
