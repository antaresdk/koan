"""UGVL-2 — emotional / overload signals fed into area health.

Pure-functional, observe-only. Looks at recent activity records (the same
shape ``activity.classifier`` produces — ``{kind, ts, duration_sec}``) and
extracts two coarse stress markers:

* **short-switch density** — many short activities (<2 min) within a short
  window indicates fragmented attention / overload.
* **late-night activity** — activity timestamps that fall into late-night
  hours (default 23:00–05:00 local) indicate sleep-cost overload.

Both feed into a single normalised ``score`` in ``[0.0, 1.0]`` and a discrete
``level`` (``calm``/``elevated``/``high``). The caller can pass the resulting
:class:`StressSignals` to :func:`apply_stress_signals` to upgrade an existing
``AreaHealth`` snapshot one notch (green→yellow, yellow→red) when overload is
detected — never downgrade.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from . import AreaHealth


# ─── Defaults ────────────────────────────────────────────────────────────

DEFAULT_LOOKBACK_SEC = 4 * 3600.0          # 4h window
DEFAULT_SHORT_DURATION_SEC = 120.0         # <2 min counts as a "short switch"
DEFAULT_LATE_NIGHT_HOURS = (23, 0, 1, 2, 3, 4)
DEFAULT_HIGH_SHORT_RATE = 8.0              # ≥8 short switches/hour → max
DEFAULT_HIGH_LATE_NIGHT = 4                # ≥4 late-night activities → max
ELEVATED_THRESHOLD = 0.33
HIGH_THRESHOLD = 0.66

LEVEL_CALM = "calm"
LEVEL_ELEVATED = "elevated"
LEVEL_HIGH = "high"


# ─── Data ────────────────────────────────────────────────────────────────

@dataclass(frozen=True, slots=True)
class StressSignals:
    """Aggregated overload markers over the recent window."""
    score: float
    level: str
    short_switch_count: int
    short_switch_rate_per_hour: float
    late_night_count: int
    lookback_sec: float
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


# ─── Helpers ─────────────────────────────────────────────────────────────

def _coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _is_late_night(ts: float, hours: Iterable[int]) -> bool:
    if ts <= 0.0:
        return False
    try:
        local_hour = datetime.fromtimestamp(ts).hour
    except (OverflowError, OSError, ValueError):
        # Fall back to UTC if local time is unrepresentable.
        local_hour = datetime.fromtimestamp(ts, tz=timezone.utc).hour
    return local_hour in set(hours)


def _level_from_score(score: float) -> str:
    if score >= HIGH_THRESHOLD:
        return LEVEL_HIGH
    if score >= ELEVATED_THRESHOLD:
        return LEVEL_ELEVATED
    return LEVEL_CALM


# ─── Public API ──────────────────────────────────────────────────────────

def compute_stress_signals(
    activities: Sequence[dict],
    *,
    now_ts: float | None = None,
    lookback_sec: float = DEFAULT_LOOKBACK_SEC,
    short_duration_sec: float = DEFAULT_SHORT_DURATION_SEC,
    late_night_hours: Iterable[int] = DEFAULT_LATE_NIGHT_HOURS,
    high_short_rate_per_hour: float = DEFAULT_HIGH_SHORT_RATE,
    high_late_night_count: int = DEFAULT_HIGH_LATE_NIGHT,
) -> StressSignals:
    """Compute overload markers from recent activity records.

    ``activities``: iterable of dicts with ``ts`` (seconds-since-epoch) and
    ``duration_sec`` (seconds). Other keys are ignored. Records outside the
    ``lookback_sec`` window or with non-positive ``ts`` are dropped.
    """
    now = float(now_ts if now_ts is not None else time.time())
    window_start = now - max(0.0, float(lookback_sec))
    short_count = 0
    late_count = 0
    total = 0
    late_hours = tuple(int(h) for h in late_night_hours)

    for record in activities or ():
        if not isinstance(record, dict):
            continue
        ts = _coerce_float(record.get("ts"))
        if ts <= 0.0 or ts < window_start or ts > now:
            continue
        total += 1
        duration = _coerce_float(record.get("duration_sec"))
        if 0.0 < duration < short_duration_sec:
            short_count += 1
        if _is_late_night(ts, late_hours):
            late_count += 1

    hours = max(lookback_sec / 3600.0, 1e-6)
    short_rate = short_count / hours
    short_component = min(1.0, short_rate / max(high_short_rate_per_hour, 1e-6))
    late_component = min(1.0, late_count / max(high_late_night_count, 1))
    score = max(short_component, late_component)
    level = _level_from_score(score)

    note_bits: list[str] = []
    if short_count:
        note_bits.append(f"short_switches={short_count}")
    if late_count:
        note_bits.append(f"late_night={late_count}")
    notes = ",".join(note_bits)

    return StressSignals(
        score=round(score, 3),
        level=level,
        short_switch_count=short_count,
        short_switch_rate_per_hour=round(short_rate, 3),
        late_night_count=late_count,
        lookback_sec=float(lookback_sec),
        notes=notes,
        extra={"activity_count": total},
    )


_RISK_ORDER = ("green", "yellow", "red")


def apply_stress_signals(
    health: AreaHealth,
    stress: StressSignals | None,
) -> AreaHealth:
    """Optionally upgrade ``health.risk_level`` based on overload markers.

    Rules:
        * ``high``     → escalate one notch (green→yellow, yellow→red).
        * ``elevated`` → escalate green→yellow, leave yellow/red as-is.
        * ``calm``     → no change.

    The function never downgrades, never escalates past ``red``, and always
    returns a fresh :class:`AreaHealth` with a merged ``notes`` field plus
    ``extra['stress_*']`` keys for downstream UI / feed messages.
    """
    if stress is None:
        return health

    current = health.risk_level if health.risk_level in _RISK_ORDER else "green"
    idx = _RISK_ORDER.index(current)
    if stress.level == LEVEL_HIGH:
        idx = min(idx + 1, len(_RISK_ORDER) - 1)
    elif stress.level == LEVEL_ELEVATED and current == "green":
        idx = 1

    new_risk = _RISK_ORDER[idx]
    merged_notes = health.notes
    if stress.notes:
        prefix = f"stress[{stress.level}]: {stress.notes}"
        merged_notes = f"{merged_notes}; {prefix}" if merged_notes else prefix

    new_extra = dict(health.extra)
    new_extra.update({
        "stress_score": stress.score,
        "stress_level": stress.level,
        "stress_short_switch_count": stress.short_switch_count,
        "stress_late_night_count": stress.late_night_count,
        "stress_lookback_sec": stress.lookback_sec,
    })

    return AreaHealth(
        area_id=health.area_id,
        risk_level=new_risk,
        last_meaningful_touch_at=health.last_meaningful_touch_at,
        cadence_satisfied=health.cadence_satisfied,
        pending_debts=health.pending_debts,
        notes=merged_notes,
        extra=new_extra,
    )


__all__ = [
    "DEFAULT_LOOKBACK_SEC",
    "DEFAULT_SHORT_DURATION_SEC",
    "DEFAULT_LATE_NIGHT_HOURS",
    "DEFAULT_HIGH_SHORT_RATE",
    "DEFAULT_HIGH_LATE_NIGHT",
    "ELEVATED_THRESHOLD",
    "HIGH_THRESHOLD",
    "LEVEL_CALM",
    "LEVEL_ELEVATED",
    "LEVEL_HIGH",
    "StressSignals",
    "compute_stress_signals",
    "apply_stress_signals",
]
