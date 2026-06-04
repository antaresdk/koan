"""World importance scoring (autonomy phase 7).

Pure functions converting a candidate's gap signal into a normalised
score. Weights are configurable; defaults live here so callers can run
without any service config wired.

score = sum(weight_i * feature_i) / sum(weight_i)

Features (all in [0..1] after normalisation):

    importance_raw       — caller-provided base importance
    expected_info_gain   — caller-provided estimate
    cost_penalty         — 1 - normalised cost
    recency_bonus        — fresher gap kinds outrank stale ones
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional

DEFAULT_WEIGHTS: Mapping[str, float] = {
    "importance": 0.4,
    "expected_info_gain": 0.3,
    "cost_penalty": 0.2,
    "recency_bonus": 0.1,
}


@dataclass(frozen=True, slots=True)
class CandidateFeatures:
    importance: float = 0.0
    expected_info_gain: float = 0.0
    cost_estimate: float = 0.0     # in [0..1] where 1 = expensive
    recency_bonus: float = 0.0


def _clip(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


def score(
    features: CandidateFeatures,
    *,
    weights: Optional[Mapping[str, float]] = None,
) -> float:
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        for k, v in weights.items():
            if k in w:
                w[k] = float(v)
    weight_sum = sum(w.values()) or 1.0
    cost_penalty = 1.0 - _clip(features.cost_estimate)
    weighted = (
        w["importance"] * _clip(features.importance)
        + w["expected_info_gain"] * _clip(features.expected_info_gain)
        + w["cost_penalty"] * cost_penalty
        + w["recency_bonus"] * _clip(features.recency_bonus)
    )
    return round(weighted / weight_sum, 4)


__all__ = ["CandidateFeatures", "DEFAULT_WEIGHTS", "score"]
