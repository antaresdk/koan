"""Phase 4.5 — matcher: сравнение `prediction` ↔ реальное действие.

Pure-функция. Не пишет в storage и не зовёт metrics — возвращает
`MatchResult`, чтобы вызывающий код решил, как пометить запись.

Матчинг по 4 признакам (4.5 roadmap):
- тип действия (predicted_action ↔ action.kind);
- surface (файл/окно/url);
- area_id;
- participant.

Каждый признак даёт долю в score. Порог `MATCH_THRESHOLD` определяет
итоговый matched=True/False.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# Веса признаков. Сумма = 1.0.
WEIGHT_ACTION = 0.5
WEIGHT_SURFACE = 0.2
WEIGHT_AREA = 0.2
WEIGHT_PARTICIPANT = 0.1

MATCH_THRESHOLD = 0.5

# Алиасы action-типов: predicted_action → допустимые action.kind.
ACTION_ALIASES: dict[str, frozenset[str]] = {
    "surface_context_for_coding_resume": frozenset(
        {"open_file", "read_file", "edit_file", "activity_start:coding_session"}
    ),
}


@dataclass(frozen=True, slots=True)
class ObservedAction:
    """Наблюдаемое реальное действие (следующая activity или ручное действие)."""
    kind: str
    ts: float
    surface: str = ""
    area_id: str = ""
    participants: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MatchResult:
    """Итог сравнения предсказание ↔ действие."""
    matched: bool
    score: float                                # 0.0..1.0
    feature_scores: dict[str, float] = field(default_factory=dict)
    expired: bool = False
    false_proactive: bool = False
    reason: str = ""


def _action_score(predicted_action: str, observed_kind: str) -> float:
    if not predicted_action or not observed_kind:
        return 0.0
    if predicted_action == observed_kind:
        return 1.0
    aliases = ACTION_ALIASES.get(predicted_action)
    if aliases and observed_kind in aliases:
        return 1.0
    return 0.0


def _surface_score(predicted_surfaces: tuple[str, ...], observed_surface: str) -> float:
    if not observed_surface or not predicted_surfaces:
        return 0.0
    obs = observed_surface.strip().lower()
    for surface in predicted_surfaces:
        if not surface:
            continue
        s = surface.strip().lower()
        if not s:
            continue
        if s == obs or s in obs or obs in s:
            return 1.0
    return 0.0


def _area_score(predicted_area: str, observed_area: str) -> float:
    if not predicted_area or not observed_area:
        return 0.0
    return 1.0 if predicted_area == observed_area else 0.0


def _participant_score(
    predicted_participants: tuple[str, ...],
    observed_participants: tuple[str, ...],
) -> float:
    if not predicted_participants or not observed_participants:
        return 0.0
    pred = {p.strip().lower() for p in predicted_participants if p}
    obs = {p.strip().lower() for p in observed_participants if p}
    return 1.0 if pred & obs else 0.0


def match_prediction_to_action(
    *,
    prediction: dict[str, Any],
    action: ObservedAction,
    threshold: float = MATCH_THRESHOLD,
) -> MatchResult:
    """Сравнить запись прогноза (dict из jsonl или PredictionRecord.asdict)
    с наблюдаемым действием.

    Возвращает MatchResult со score, разбивкой по признакам и флагами.
    """
    pred_ts = float(prediction.get("ts") or 0.0)
    window = int(prediction.get("time_window_sec") or 0)
    expired = window > 0 and (action.ts - pred_ts) > window

    pred_action = str(prediction.get("predicted_action") or "")
    pred_area = str(prediction.get("area_id") or "")
    evidence = prediction.get("evidence") or {}
    pred_surfaces: tuple[str, ...] = ()
    if isinstance(evidence, dict):
        surfaces = evidence.get("surfaces")
        if isinstance(surfaces, (list, tuple)):
            pred_surfaces = tuple(str(s) for s in surfaces if s)
    pred_participants_raw = prediction.get("participants") or ()
    pred_participants: tuple[str, ...] = (
        tuple(str(p) for p in pred_participants_raw)
        if isinstance(pred_participants_raw, (list, tuple))
        else ()
    )

    feature_scores = {
        "action": _action_score(pred_action, action.kind),
        "surface": _surface_score(pred_surfaces, action.surface),
        "area": _area_score(pred_area, action.area_id),
        "participant": _participant_score(pred_participants, action.participants),
    }

    score = (
        feature_scores["action"] * WEIGHT_ACTION
        + feature_scores["surface"] * WEIGHT_SURFACE
        + feature_scores["area"] * WEIGHT_AREA
        + feature_scores["participant"] * WEIGHT_PARTICIPANT
    )

    matched = (not expired) and score >= threshold
    false_proactive = expired and score >= threshold  # совпало, но «не вовремя»

    reason = (
        "expired" if expired
        else ("matched" if matched else "below_threshold")
    )

    return MatchResult(
        matched=matched,
        score=round(score, 4),
        feature_scores=feature_scores,
        expired=expired,
        false_proactive=false_proactive,
        reason=reason,
    )


__all__ = [
    "WEIGHT_ACTION",
    "WEIGHT_SURFACE",
    "WEIGHT_AREA",
    "WEIGHT_PARTICIPANT",
    "MATCH_THRESHOLD",
    "ACTION_ALIASES",
    "ObservedAction",
    "MatchResult",
    "match_prediction_to_action",
]
