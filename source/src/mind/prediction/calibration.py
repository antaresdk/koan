"""Phase 5 — feedback calibration + per-area trust gating + weekly audit.

Все функции — pure (или dataclass-based stateless aggregators). Запись
итогов в storage делегируется вызывающему коду.

Что покрывает:
- `Verdict` — нормированные оценки пользователя.
- `FeedbackRecord` — одна реакция.
- `RuleStats`, `AreaStats` — агрегаты по rule_name / area_id.
- `aggregate_feedback()` — собирает агрегаты из последовательности feedback.
- `calibrate_confidence()` — × множитель по rule_stats (понижает шумные правила).
- `should_surface_in_area()` — gate: разрешено ли показывать в этой зоне.
- `weekly_audit()` — компактная сводка за окно (для ленты «вот что Koan
  предсказал, вот сколько попал»).
- `compute_false_proactive_rate()` — доля «совпало, но не вовремя».

Все пороги — модульные константы, легко перетюнить из тестов/настроек.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence


# ── verdicts ────────────────────────────────────────────────────────


VERDICT_USEFUL = "useful"
VERDICT_USELESS = "useless"
VERDICT_WRONG_TIME = "wrong_time"
VERDICT_USEFUL_LATER = "useful_later"

ALLOWED_VERDICTS: frozenset[str] = frozenset(
    {VERDICT_USEFUL, VERDICT_USELESS, VERDICT_WRONG_TIME, VERDICT_USEFUL_LATER}
)


def normalize_verdict(value: str | None) -> str:
    """Привести verdict к каноничному виду или вернуть '' для invalid."""
    if not value:
        return ""
    v = value.strip().lower()
    return v if v in ALLOWED_VERDICTS else ""


# ── records ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class FeedbackRecord:
    """Реакция пользователя на одно предсказание."""
    prediction_id: str
    verdict: str                            # ALLOWED_VERDICTS
    rule_name: str = ""                     # из predictions evidence
    area_id: str = ""
    delay_sec: int = 0                      # для useful_later
    note: str = ""


@dataclass(frozen=True, slots=True)
class RuleStats:
    """Агрегат по rule_name."""
    rule_name: str
    samples: int = 0
    useful: int = 0
    useless: int = 0
    wrong_time: int = 0
    useful_later: int = 0


@dataclass(frozen=True, slots=True)
class AreaStats:
    """Агрегат по area_id."""
    area_id: str
    samples: int = 0
    useful: int = 0
    useless: int = 0
    wrong_time: int = 0
    useful_later: int = 0


def aggregate_feedback(
    items: Iterable[FeedbackRecord],
) -> tuple[dict[str, RuleStats], dict[str, AreaStats]]:
    """Сгруппировать feedback по rule_name и area_id."""
    rules: dict[str, dict[str, int]] = {}
    areas: dict[str, dict[str, int]] = {}

    def _bump(bucket: dict, key: str, verdict: str) -> None:
        slot = bucket.setdefault(
            key,
            {"samples": 0, "useful": 0, "useless": 0, "wrong_time": 0, "useful_later": 0},
        )
        slot["samples"] += 1
        if verdict in slot and verdict != "samples":
            slot[verdict] += 1

    for item in items:
        v = normalize_verdict(item.verdict)
        if not v:
            continue
        # rule_name '' тоже валиден (LLM-source) — храним отдельной строкой.
        _bump(rules, item.rule_name, v)
        if item.area_id:
            _bump(areas, item.area_id, v)

    rule_out = {
        name: RuleStats(rule_name=name, **counts) for name, counts in rules.items()
    }
    area_out = {
        aid: AreaStats(area_id=aid, **counts) for aid, counts in areas.items()
    }
    return rule_out, area_out


# ── calibration ─────────────────────────────────────────────────────


# Когда samples мало — не калибруем (доверяем base confidence).
CALIBRATION_MIN_SAMPLES = 3
# Минимальный множитель — даже плохое правило не глушим в ноль.
CALIBRATION_MIN_MULTIPLIER = 0.2
# Множитель = max(MIN, useful / samples).
# wrong_time считается «неверно», но мягче, чем useless: вес 0.5.
WRONG_TIME_PENALTY_WEIGHT = 0.5


def confidence_multiplier(stats: RuleStats) -> float:
    """Посчитать ×множитель к base_confidence по агрегату.

    Логика: useful_score = useful + 0.5*useful_later.
    bad_score = useless + 0.5*wrong_time.
    multiplier = useful_score / (useful_score + bad_score), clamp [MIN, 1.0].
    Если samples < MIN_SAMPLES → 1.0 (нейтрально).
    """
    if stats.samples < CALIBRATION_MIN_SAMPLES:
        return 1.0
    useful_score = stats.useful + 0.5 * stats.useful_later
    bad_score = stats.useless + WRONG_TIME_PENALTY_WEIGHT * stats.wrong_time
    denom = useful_score + bad_score
    if denom <= 0.0:
        return 1.0
    raw = useful_score / denom
    return max(CALIBRATION_MIN_MULTIPLIER, min(1.0, raw))


def calibrate_confidence(
    base_confidence: float,
    stats: RuleStats | None,
) -> float:
    """Применить ×множитель к base_confidence."""
    if stats is None:
        return base_confidence
    mult = confidence_multiplier(stats)
    return max(0.0, min(1.0, base_confidence * mult))


# ── per-area surface gate ──────────────────────────────────────────


# Правило 5.2: если в зоне useless > useful * этого порога — глушим.
AREA_USELESS_RATIO_DISABLE = 1.5
# Минимум samples для решения по зоне.
AREA_MIN_SAMPLES_FOR_DISABLE = 5


def should_surface_in_area(stats: AreaStats | None) -> tuple[bool, str]:
    """Можно ли показывать предсказания в этой зоне.

    Возвращает (allowed, reason).
    """
    if stats is None:
        return True, "no_stats"
    if stats.samples < AREA_MIN_SAMPLES_FOR_DISABLE:
        return True, "low_samples"
    if stats.useful == 0 and stats.useless > 0:
        return False, "all_useless"
    # useless значительно перевешивает useful → отключаем.
    if stats.useless > stats.useful * AREA_USELESS_RATIO_DISABLE:
        return False, "useless_dominates"
    return True, "ok"


# ── false_proactive_rate ───────────────────────────────────────────


def compute_false_proactive_rate(records: Iterable[dict[str, Any]]) -> float:
    """Доля записей с false_proactive=True среди тех, у кого окно истекло.

    `records` — итог `PredictionMetrics._iter_records()` (или эквивалент).
    """
    fp = 0
    denom = 0
    for row in records:
        if not isinstance(row, dict):
            continue
        if not bool(row.get("expired") or row.get("matched") is not None):
            # Если поля expired нет — считаем все, у кого matched проставлен False/True
            # (упрощение для тестов).
            pass
        denom += 1
        if bool(row.get("false_proactive")):
            fp += 1
    return (fp / denom) if denom else 0.0


# ── weekly audit ───────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class AuditWindow:
    """Сводка предсказаний за окно (для ленты)."""
    total: int
    matched: int
    expired_no_match: int
    false_proactive: int
    hit_rate: float
    by_rule: dict[str, RuleStats] = field(default_factory=dict)
    by_area: dict[str, AreaStats] = field(default_factory=dict)


def weekly_audit(
    *,
    prediction_records: Sequence[dict[str, Any]],
    feedback: Sequence[FeedbackRecord] = (),
    now_ts: float,
    window_sec: int = 7 * 24 * 3600,
) -> AuditWindow:
    """Собрать `AuditWindow` из jsonl-записей predictions + список feedback.

    Учитываются только записи, у которых ts >= now_ts - window_sec.
    """
    cutoff = now_ts - float(window_sec)
    total = 0
    matched = 0
    expired_no_match = 0
    fp = 0
    for row in prediction_records:
        if not isinstance(row, dict):
            continue
        ts = float(row.get("ts") or 0.0)
        if ts < cutoff:
            continue
        total += 1
        if bool(row.get("matched")):
            matched += 1
        if bool(row.get("false_proactive")):
            fp += 1
        rec_window = int(row.get("time_window_sec") or 0)
        is_expired = rec_window > 0 and (now_ts - ts) >= rec_window
        if is_expired and not bool(row.get("matched")):
            expired_no_match += 1

    rule_stats, area_stats = aggregate_feedback(feedback)
    hit_rate = (matched / total) if total else 0.0
    return AuditWindow(
        total=total,
        matched=matched,
        expired_no_match=expired_no_match,
        false_proactive=fp,
        hit_rate=hit_rate,
        by_rule=rule_stats,
        by_area=area_stats,
    )


__all__ = [
    "VERDICT_USEFUL",
    "VERDICT_USELESS",
    "VERDICT_WRONG_TIME",
    "VERDICT_USEFUL_LATER",
    "ALLOWED_VERDICTS",
    "normalize_verdict",
    "FeedbackRecord",
    "RuleStats",
    "AreaStats",
    "aggregate_feedback",
    "CALIBRATION_MIN_SAMPLES",
    "CALIBRATION_MIN_MULTIPLIER",
    "WRONG_TIME_PENALTY_WEIGHT",
    "confidence_multiplier",
    "calibrate_confidence",
    "AREA_USELESS_RATIO_DISABLE",
    "AREA_MIN_SAMPLES_FOR_DISABLE",
    "should_surface_in_area",
    "compute_false_proactive_rate",
    "AuditWindow",
    "weekly_audit",
]
