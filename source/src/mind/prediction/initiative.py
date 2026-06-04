"""Phase 6 — лёгкая инициатива (proactive context surfacing).

Один-единственный путь подачи наружу: `proactive_context_surfacing` —
Koan молча подкладывает заметку «вот pending tasks и последние reflections
по этому проекту». Никаких внешних side-effects: только структурированный
payload + лог события.

Слой строго **observe + decide**. Доставка чипа в UI делегируется
вызывающему коду (gui_server / feed). Здесь — pure-функции, которые
говорят: «можно/нельзя, вот почему, вот calibrated confidence».

Контракт безопасности:
- per-area policy `initiative ∈ {allowed, on_request, off}`, default `on_request`.
- AUL-state suppression: `meeting`, `call`, `do_not_disturb` глушат всё.
- Per-area trust gate (Phase 5 `should_surface_in_area`).
- Глобальный `false_proactive_rate` ≤ порога (иначе откат).
- Calibrated confidence ≥ `MIN_SURFACE_CONFIDENCE`.
- Только predicted_action из whitelist `ALLOWED_SURFACE_ACTIONS`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from prediction.calibration import (
    AreaStats,
    RuleStats,
    calibrate_confidence,
    should_surface_in_area,
)
from prediction.predictors import Candidate


# ── policy values ──────────────────────────────────────────────────


POLICY_ALLOWED = "allowed"
POLICY_ON_REQUEST = "on_request"
POLICY_OFF = "off"
DEFAULT_POLICY = POLICY_ON_REQUEST

ALLOWED_POLICIES: frozenset[str] = frozenset({POLICY_ALLOWED, POLICY_ON_REQUEST, POLICY_OFF})


def normalize_policy(value: str | None) -> str:
    """Привести policy к каноничному виду или DEFAULT_POLICY если invalid."""
    if not value:
        return DEFAULT_POLICY
    v = value.strip().lower()
    return v if v in ALLOWED_POLICIES else DEFAULT_POLICY


# ── AUL state suppression ─────────────────────────────────────────


SUPPRESSING_ACTIVITY_KINDS: frozenset[str] = frozenset({
    "meeting", "call", "do_not_disturb", "video_call", "voice_call",
})


# ── allowed surface actions (safety whitelist) ─────────────────────


ALLOWED_SURFACE_ACTIONS: frozenset[str] = frozenset({
    "surface_context_for_coding_resume",
    "surface_related_knowledge_for_reading",
})


# ── thresholds ─────────────────────────────────────────────────────


MIN_SURFACE_CONFIDENCE = 0.4
# Если глобальный fp_rate выше этого — инициатива откатывается полностью
# (см. roadmap 6.6).
MAX_FALSE_PROACTIVE_RATE = 0.05


# ── outcomes ───────────────────────────────────────────────────────


OUTCOME_SURFACED = "surfaced"
OUTCOME_SUPPRESSED = "suppressed"


# Reasons (стабильные строки — для тестов и для аудита).
REASON_OK = "ok"
REASON_OFF = "policy_off"
REASON_ON_REQUEST = "policy_on_request"
REASON_SUPPRESSING_ACTIVITY = "suppressing_activity"
REASON_AREA_GATE = "area_gate_blocked"
REASON_LOW_CONFIDENCE = "low_confidence"
REASON_FP_RATE = "global_fp_rate_exceeded"
REASON_NOT_WHITELISTED = "action_not_whitelisted"
REASON_NO_AREA = "no_area"


# ── inputs ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SurfaceContext:
    """Что слой видит в момент решения."""
    activity_kind: str = ""
    area_id: str = ""
    area_policy: str = DEFAULT_POLICY        # из area_policy entity
    global_false_proactive_rate: float = 0.0


@dataclass(frozen=True, slots=True)
class SurfaceDecision:
    """Решение surface gate. Не сайд-эффект."""
    allowed: bool
    reason: str
    calibrated_confidence: float
    predicted_action: str
    area_id: str = ""
    activity_id: str = ""
    prediction_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


# ── core gate ──────────────────────────────────────────────────────


def evaluate_surface(
    *,
    candidate: Candidate,
    ctx: SurfaceContext,
    rule_stats: RuleStats | None = None,
    area_stats: AreaStats | None = None,
    prediction_id: str = "",
    payload: dict[str, Any] | None = None,
) -> SurfaceDecision:
    """Решить, можно ли surface этого predicted_action.

    Порядок проверок (от дешёвых и категоричных к мягким):
    1. action в whitelist?
    2. area_id есть?
    3. area_policy == off → блок.
    4. activity_kind suppressing → блок.
    5. global fp_rate > порога → блок.
    6. per-area gate (`should_surface_in_area`) → блок если нет.
    7. calibrated_confidence ≥ MIN_SURFACE_CONFIDENCE?
    8. policy == on_request → блок (но возвращаем calibrated confidence).
    9. policy == allowed → разрешить.
    """
    payload = payload or {}
    calibrated = calibrate_confidence(candidate.confidence, rule_stats)

    def _no(reason: str) -> SurfaceDecision:
        return SurfaceDecision(
            allowed=False,
            reason=reason,
            calibrated_confidence=calibrated,
            predicted_action=candidate.predicted_action,
            area_id=ctx.area_id or candidate.area_id,
            activity_id=candidate.activity_id,
            prediction_id=prediction_id,
            payload=dict(payload),
        )

    if candidate.predicted_action not in ALLOWED_SURFACE_ACTIONS:
        return _no(REASON_NOT_WHITELISTED)

    area_id = ctx.area_id or candidate.area_id
    if not area_id:
        return _no(REASON_NO_AREA)

    policy = normalize_policy(ctx.area_policy)
    if policy == POLICY_OFF:
        return _no(REASON_OFF)

    if ctx.activity_kind in SUPPRESSING_ACTIVITY_KINDS:
        return _no(REASON_SUPPRESSING_ACTIVITY)

    if ctx.global_false_proactive_rate > MAX_FALSE_PROACTIVE_RATE:
        return _no(REASON_FP_RATE)

    area_ok, area_reason = should_surface_in_area(area_stats)
    if not area_ok:
        return _no(REASON_AREA_GATE)

    if calibrated < MIN_SURFACE_CONFIDENCE:
        return _no(REASON_LOW_CONFIDENCE)

    if policy == POLICY_ON_REQUEST:
        return _no(REASON_ON_REQUEST)

    # policy == POLICY_ALLOWED
    return SurfaceDecision(
        allowed=True,
        reason=REASON_OK,
        calibrated_confidence=calibrated,
        predicted_action=candidate.predicted_action,
        area_id=area_id,
        activity_id=candidate.activity_id,
        prediction_id=prediction_id,
        payload=dict(payload),
    )


def decision_to_event_kwargs(decision: SurfaceDecision) -> dict[str, Any]:
    """Подготовить data dict для записи в `proactive_surface_event` entity."""
    return {
        "prediction_id": decision.prediction_id,
        "area_id": decision.area_id,
        "activity_id": decision.activity_id,
        "calibrated_confidence": round(decision.calibrated_confidence, 4),
        "outcome": OUTCOME_SURFACED if decision.allowed else OUTCOME_SUPPRESSED,
        "reason": decision.reason,
        "payload": dict(decision.payload),
    }


def filter_decisions(
    decisions: Iterable[SurfaceDecision],
) -> tuple[SurfaceDecision, ...]:
    """Оставить только разрешённые decisions, отсортировать по confidence ↓."""
    allowed = [d for d in decisions if d.allowed]
    allowed.sort(key=lambda d: d.calibrated_confidence, reverse=True)
    return tuple(allowed)


__all__ = [
    "POLICY_ALLOWED",
    "POLICY_ON_REQUEST",
    "POLICY_OFF",
    "DEFAULT_POLICY",
    "ALLOWED_POLICIES",
    "normalize_policy",
    "SUPPRESSING_ACTIVITY_KINDS",
    "ALLOWED_SURFACE_ACTIONS",
    "MIN_SURFACE_CONFIDENCE",
    "MAX_FALSE_PROACTIVE_RATE",
    "OUTCOME_SURFACED",
    "OUTCOME_SUPPRESSED",
    "REASON_OK",
    "REASON_OFF",
    "REASON_ON_REQUEST",
    "REASON_SUPPRESSING_ACTIVITY",
    "REASON_AREA_GATE",
    "REASON_LOW_CONFIDENCE",
    "REASON_FP_RATE",
    "REASON_NOT_WHITELISTED",
    "REASON_NO_AREA",
    "SurfaceContext",
    "SurfaceDecision",
    "evaluate_surface",
    "decision_to_event_kwargs",
    "filter_decisions",
]
