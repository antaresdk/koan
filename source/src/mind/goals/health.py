"""UGVL health model — risk_level зоны на основе cadence + debts.

Pure-функции, observe-only. Не пишет ничего сама — возвращает `AreaHealth`,
который вызывающий код может сохранить как `area_health_log` запись.

Правила risk_level (минимальная модель):

- `red`   — pending_debts > red_debt_threshold ИЛИ просрочена cadence сильно
            (last_meaningful_touch_at старше cadence * 2).
- `yellow`— cadence не выполнена ИЛИ pending_debts > yellow_debt_threshold.
- `green` — cadence ok И debts <= yellow_threshold.
"""
from __future__ import annotations

import time

from . import AreaHealth


# Маппинг cadence → секунды (грубо).
CADENCE_SECONDS: dict[str, float] = {
    "daily": 24 * 3600.0,
    "weekly": 7 * 24 * 3600.0,
    "monthly": 30 * 24 * 3600.0,
    "adhoc": 0.0,  # 0 → cadence всегда satisfied
}

YELLOW_DEBT_THRESHOLD = 1
RED_DEBT_THRESHOLD = 3


def cadence_window_seconds(cadence_hint: str | None) -> float:
    """Получить окно cadence в секундах. Неизвестное → 0 (cadence satisfied)."""
    if not cadence_hint:
        return 0.0
    return CADENCE_SECONDS.get(cadence_hint.strip().lower(), 0.0)


def is_cadence_satisfied(
    *,
    last_meaningful_touch_at: float,
    cadence_hint: str | None,
    now_ts: float | None = None,
) -> bool:
    """True если последнее касание зоны не старше cadence-окна."""
    window = cadence_window_seconds(cadence_hint)
    if window <= 0.0:
        return True
    if last_meaningful_touch_at <= 0.0:
        return False
    now = now_ts if now_ts is not None else time.time()
    return (now - last_meaningful_touch_at) <= window


def compute_risk_level(
    *,
    cadence_satisfied: bool,
    pending_debts: int,
    last_meaningful_touch_at: float,
    cadence_hint: str | None,
    now_ts: float | None = None,
) -> str:
    """Вернуть green | yellow | red по простым правилам."""
    # Сильно просрочена cadence (старше 2× окна) → red.
    window = cadence_window_seconds(cadence_hint)
    if window > 0.0 and last_meaningful_touch_at > 0.0:
        now = now_ts if now_ts is not None else time.time()
        if (now - last_meaningful_touch_at) > 2.0 * window:
            return "red"

    if pending_debts > RED_DEBT_THRESHOLD:
        return "red"

    if not cadence_satisfied:
        return "yellow"
    if pending_debts > YELLOW_DEBT_THRESHOLD:
        return "yellow"
    return "green"


def assess_area_health(
    *,
    area_id: str,
    last_meaningful_touch_at: float,
    cadence_hint: str | None,
    pending_debts: int,
    now_ts: float | None = None,
    notes: str = "",
) -> AreaHealth:
    """Собрать снимок AreaHealth по зоне."""
    cadence_ok = is_cadence_satisfied(
        last_meaningful_touch_at=last_meaningful_touch_at,
        cadence_hint=cadence_hint,
        now_ts=now_ts,
    )
    risk = compute_risk_level(
        cadence_satisfied=cadence_ok,
        pending_debts=pending_debts,
        last_meaningful_touch_at=last_meaningful_touch_at,
        cadence_hint=cadence_hint,
        now_ts=now_ts,
    )
    return AreaHealth(
        area_id=area_id,
        risk_level=risk,
        last_meaningful_touch_at=last_meaningful_touch_at,
        cadence_satisfied=cadence_ok,
        pending_debts=pending_debts,
        notes=notes,
    )


__all__ = [
    "CADENCE_SECONDS",
    "YELLOW_DEBT_THRESHOLD",
    "RED_DEBT_THRESHOLD",
    "cadence_window_seconds",
    "is_cadence_satisfied",
    "compute_risk_level",
    "assess_area_health",
]
