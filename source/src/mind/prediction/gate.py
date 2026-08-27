"""Phase 9 — Hypothesis Gate.

Roadmap §9: «не дата, а **gate**». Чисто decision-модуль, без actuator-ов и
без записи в storage. На вход — снимок агрегированных метрик за окно, на
выход — вердикт (`passed` / `failed`) + per-criterion флаги + рекомендация.

Принципы:
- Pure functions: входы/выходы — frozen dataclasses, никаких глобалов.
- Observe-only: не пишет в EntityManager, не вызывает плагины. Запись
  вердикта — обязанность вызывающего кода (через `entity_manager.add_entry`
  типа, который сам вызывающий выберет — мы этим не управляем).
- Соответствие roadmap §9 «честный gate»: если self_health красный — даже
  если hit_rate высокий, gate НЕ passed (нечестно списать на инфраструктуру
  тоже нельзя).

Критерии (из roadmap §9):
1. `prediction_hit_rate` ≥ MIN_HIT_RATE (0.30) на окне.
2. `false_proactive_rate` ≤ MAX_FP_RATE (0.05) за неделю.
3. `trust_signal_positive` (пользователи не отключают слой):
   — доля юзеров, выключивших prediction-слой за окно ≤ MAX_DISABLE_RATE.
4. `self_health_red_minutes_per_day` ≤ MAX_SELF_HEALTH_RED.
5. (доп.) `min_users` участвовало в окне ≥ MIN_USERS (3).
6. (доп.) `min_predictions` всего сделано ≥ MIN_PREDICTIONS_FOR_GATE (200).

Если все 6 критериев выполнены — `verdict="passed"`. Иначе — `verdict="failed"`
+ `weak_links` со списком провалившихся критериев + `recommendation`
из таблицы советов.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# ── thresholds (roadmap §9) ────────────────────────────────────────


MIN_HIT_RATE = 0.30
MAX_FP_RATE = 0.05
MAX_DISABLE_RATE = 0.20  # ≤20% юзеров выключили слой → ещё доверяют
MAX_SELF_HEALTH_RED_MINUTES_PER_DAY = 60.0  # ≤1ч красного в сутки
MIN_USERS = 3
MIN_PREDICTIONS_FOR_GATE = 200

VERDICT_PASSED = "passed"
VERDICT_FAILED = "failed"
VERDICT_INSUFFICIENT_DATA = "insufficient_data"

# Имена критериев — стабильные ключи для weak_links.
CRITERION_HIT_RATE = "hit_rate"
CRITERION_FP_RATE = "false_proactive_rate"
CRITERION_TRUST_SIGNAL = "trust_signal"
CRITERION_SELF_HEALTH = "self_health"
CRITERION_USERS = "min_users"
CRITERION_VOLUME = "min_predictions"

CRITERIA: tuple[str, ...] = (
    CRITERION_HIT_RATE,
    CRITERION_FP_RATE,
    CRITERION_TRUST_SIGNAL,
    CRITERION_SELF_HEALTH,
    CRITERION_USERS,
    CRITERION_VOLUME,
)


# ── inputs ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GateThresholds:
    """Перенастраиваемые пороги. Дефолты — из roadmap §9."""
    min_hit_rate: float = MIN_HIT_RATE
    max_fp_rate: float = MAX_FP_RATE
    max_disable_rate: float = MAX_DISABLE_RATE
    max_self_health_red_minutes_per_day: float = MAX_SELF_HEALTH_RED_MINUTES_PER_DAY
    min_users: int = MIN_USERS
    min_predictions: int = MIN_PREDICTIONS_FOR_GATE


@dataclass(frozen=True, slots=True)
class GateMetrics:
    """Агрегированный снимок за окно (обычно неделя)."""
    hit_rate: float = 0.0
    false_proactive_rate: float = 0.0
    n_predictions: int = 0
    n_users: int = 0
    n_users_disabled_layer: int = 0
    self_health_red_minutes_per_day: float = 0.0
    window_days: int = 7

    @property
    def disable_rate(self) -> float:
        if self.n_users <= 0:
            return 0.0
        return self.n_users_disabled_layer / self.n_users


# ── outputs ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GateVerdict:
    """Результат gate.

    `verdict` ∈ {passed, failed, insufficient_data}.
    `criteria_passed` — dict {criterion_name: bool}.
    `weak_links` — список не пройденных criterion_name (упорядочено как CRITERIA).
    `recommendation` — короткая текстовая подсказка из таблицы.
    `metrics`, `thresholds` — копии для аудита.
    """
    verdict: str
    criteria_passed: dict[str, bool]
    weak_links: tuple[str, ...]
    recommendation: str
    metrics: GateMetrics
    thresholds: GateThresholds


# ── recommendations table ─────────────────────────────────────────


# Таблица «что говорить пользователю/команде, если упал такой-то критерий».
# Roadmap §9: «честный анализ — что именно из слоёв оказалось слабым звеном».
RECOMMENDATIONS: dict[str, str] = {
    CRITERION_HIT_RATE: (
        "Hit-rate ниже порога. Слабое звено — Prediction Layer (predictors "
        "или calibration). Анализируй какие правила чаще всего срабатывают "
        "useless и понижай их confidence."
    ),
    CRITERION_FP_RATE: (
        "Слишком много ложно-проактивных. Проблема в Initiative gate или "
        "в калибровке. Подними MIN_SURFACE_CONFIDENCE или сделай area_policy "
        "по умолчанию on_request, а не allowed."
    ),
    CRITERION_TRUST_SIGNAL: (
        "Пользователи отключают слой — значит ценность не доехала. Прежде "
        "чем менять модель, сделай интервью: какие конкретные показы их "
        "раздражали."
    ),
    CRITERION_SELF_HEALTH: (
        "Self-health красный слишком долго — инфраструктура нестабильна. "
        "Низкий hit_rate нельзя списывать на гипотезу. Сначала почини "
        "сервисы (Phase 0+ KSL), потом перезапусти gate."
    ),
    CRITERION_USERS: (
        "Слишком мало активных пользователей — нет статистической мощности. "
        "Расширь группу тестеров до min_users (default 3)."
    ),
    CRITERION_VOLUME: (
        "Слишком мало предсказаний — gate статистически нечестный. Подожди "
        "ещё одно окно или расширь scope активностей."
    ),
}


GENERIC_PASS_RECOMMENDATION = (
    "Gate пройден: hit_rate стабилен, false-proactive в норме, доверие "
    "пользователей не падает, инфраструктура зелёная. Можно начинать Phase 10 "
    "(масштабирование слоёв до полной архитектуры из их базовых документов). "
    "Социальная половина KSL (peer_*) — отдельной фазой после."
)

INSUFFICIENT_DATA_RECOMMENDATION = (
    "Недостаточно данных для честного решения. Подожди следующее окно — "
    "не принимай gate-решение преждевременно."
)


# ── core logic ────────────────────────────────────────────────────


def _check_criteria(
    metrics: GateMetrics,
    thresholds: GateThresholds,
) -> dict[str, bool]:
    """Возвращает dict {criterion: passed?}. Pure."""
    return {
        CRITERION_HIT_RATE: metrics.hit_rate >= thresholds.min_hit_rate,
        CRITERION_FP_RATE: metrics.false_proactive_rate <= thresholds.max_fp_rate,
        CRITERION_TRUST_SIGNAL: metrics.disable_rate <= thresholds.max_disable_rate,
        CRITERION_SELF_HEALTH: (
            metrics.self_health_red_minutes_per_day
            <= thresholds.max_self_health_red_minutes_per_day
        ),
        CRITERION_USERS: metrics.n_users >= thresholds.min_users,
        CRITERION_VOLUME: metrics.n_predictions >= thresholds.min_predictions,
    }


def _build_recommendation(weak_links: tuple[str, ...]) -> str:
    if not weak_links:
        return GENERIC_PASS_RECOMMENDATION
    # Берём первое (самое приоритетное по порядку CRITERIA) для короткой подсказки,
    # остальные — добавляем компактным списком.
    primary = weak_links[0]
    text = RECOMMENDATIONS.get(primary, "Слабое звено: " + primary)
    if len(weak_links) > 1:
        text += " Ещё проблемы: " + ", ".join(weak_links[1:]) + "."
    return text


def _is_insufficient_data(metrics: GateMetrics, thresholds: GateThresholds) -> bool:
    """Не путать «не прошло» с «нет данных».

    Если объёма выборки или числа юзеров недостаточно — это не failed, а
    insufficient_data: ждать ещё одно окно, не принимать решение.
    """
    if metrics.n_users < thresholds.min_users:
        return True
    if metrics.n_predictions < thresholds.min_predictions:
        return True
    return False


def evaluate_gate(
    metrics: GateMetrics,
    thresholds: GateThresholds | None = None,
) -> GateVerdict:
    """Главная точка: метрики → вердикт.

    Pure. Не пишет ничего, не читает state. Все решения — на основе входов.
    """
    th = thresholds or GateThresholds()
    criteria = _check_criteria(metrics, th)
    weak_links = tuple(name for name in CRITERIA if not criteria[name])

    if _is_insufficient_data(metrics, th):
        return GateVerdict(
            verdict=VERDICT_INSUFFICIENT_DATA,
            criteria_passed=criteria,
            weak_links=weak_links,
            recommendation=INSUFFICIENT_DATA_RECOMMENDATION,
            metrics=metrics,
            thresholds=th,
        )

    verdict = VERDICT_PASSED if not weak_links else VERDICT_FAILED
    recommendation = _build_recommendation(weak_links)

    return GateVerdict(
        verdict=verdict,
        criteria_passed=criteria,
        weak_links=weak_links,
        recommendation=recommendation,
        metrics=metrics,
        thresholds=th,
    )


def metrics_from_audit_window(
    audit_window: Any,
    *,
    n_users: int,
    n_users_disabled_layer: int,
    self_health_red_minutes_per_day: float,
    window_days: int = 7,
) -> GateMetrics:
    """Helper: собрать GateMetrics из `prediction.calibration.AuditWindow`.

    `audit_window` должен иметь поля `hit_rate`, `false_proactive`, `total`.
    Не делает actuator-вызовов.
    """
    total = int(getattr(audit_window, "total", 0))
    fp = int(getattr(audit_window, "false_proactive", 0))
    return GateMetrics(
        hit_rate=float(getattr(audit_window, "hit_rate", 0.0)),
        false_proactive_rate=(fp / total) if total else 0.0,
        n_predictions=total,
        n_users=int(n_users),
        n_users_disabled_layer=int(n_users_disabled_layer),
        self_health_red_minutes_per_day=float(self_health_red_minutes_per_day),
        window_days=int(window_days),
    )


def verdict_to_record(verdict: GateVerdict) -> dict[str, Any]:
    """Сериализовать вердикт в plain dict для записи в журнал/ленту.

    Только числа/строки, без объектов. Не вызывает EntityManager.
    """
    return {
        "verdict": verdict.verdict,
        "criteria_passed": dict(verdict.criteria_passed),
        "weak_links": list(verdict.weak_links),
        "recommendation": verdict.recommendation,
        "metrics": {
            "hit_rate": verdict.metrics.hit_rate,
            "false_proactive_rate": verdict.metrics.false_proactive_rate,
            "n_predictions": verdict.metrics.n_predictions,
            "n_users": verdict.metrics.n_users,
            "n_users_disabled_layer": verdict.metrics.n_users_disabled_layer,
            "disable_rate": verdict.metrics.disable_rate,
            "self_health_red_minutes_per_day": verdict.metrics.self_health_red_minutes_per_day,
            "window_days": verdict.metrics.window_days,
        },
        "thresholds": {
            "min_hit_rate": verdict.thresholds.min_hit_rate,
            "max_fp_rate": verdict.thresholds.max_fp_rate,
            "max_disable_rate": verdict.thresholds.max_disable_rate,
            "max_self_health_red_minutes_per_day": (
                verdict.thresholds.max_self_health_red_minutes_per_day
            ),
            "min_users": verdict.thresholds.min_users,
            "min_predictions": verdict.thresholds.min_predictions,
        },
    }


__all__ = [
    "MIN_HIT_RATE",
    "MAX_FP_RATE",
    "MAX_DISABLE_RATE",
    "MAX_SELF_HEALTH_RED_MINUTES_PER_DAY",
    "MIN_USERS",
    "MIN_PREDICTIONS_FOR_GATE",
    "VERDICT_PASSED",
    "VERDICT_FAILED",
    "VERDICT_INSUFFICIENT_DATA",
    "CRITERION_HIT_RATE",
    "CRITERION_FP_RATE",
    "CRITERION_TRUST_SIGNAL",
    "CRITERION_SELF_HEALTH",
    "CRITERION_USERS",
    "CRITERION_VOLUME",
    "CRITERIA",
    "GateThresholds",
    "GateMetrics",
    "GateVerdict",
    "RECOMMENDATIONS",
    "evaluate_gate",
    "metrics_from_audit_window",
    "verdict_to_record",
]
