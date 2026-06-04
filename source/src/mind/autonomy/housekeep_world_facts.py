"""Housekeep world facts (autonomy phase 6).

Daily decay + forgetting routine. Pure logic:

    confidence_new = confidence_old - decay_rate     (if not reused since)
    fact pruned    = confidence_new < PRUNE_CONFIDENCE_FLOOR
                     AND use_count == 0
                     AND last_used_ts older than PRUNE_AGE_DAYS

Facts with ``use_count > 0`` are protected from deletion regardless of
confidence — the reuse signal is authoritative.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional

PRUNE_CONFIDENCE_FLOOR = 0.2
PRUNE_AGE_DAYS = 30


@dataclass(frozen=True, slots=True)
class HousekeepResult:
    decayed: tuple[int, ...]
    pruned: tuple[int, ...]
    protected: tuple[int, ...]


def _parse_iso(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _freshness_ts(data: dict) -> Optional[datetime]:
    confirmed = _parse_iso(str(data.get("last_confirmed_ts", "")))
    if confirmed is not None:
        return confirmed
    return _parse_iso(str(data.get("last_used_ts", "")))


def housekeep_world_facts(
    *,
    list_entries: Callable[..., dict],
    update_entry: Callable[..., dict],
    delete_entry: Callable[..., dict],
    type_id: str = "world_fact",
    now: Optional[datetime] = None,
    prune_floor: float = PRUNE_CONFIDENCE_FLOOR,
    prune_age_days: int = PRUNE_AGE_DAYS,
) -> HousekeepResult:
    now = now or datetime.now(tz=timezone.utc)
    res = list_entries(type_id, fields=["*"])
    decayed: List[int] = []
    pruned: List[int] = []
    protected: List[int] = []

    for item in res.get("items", []):
        data = dict(item.get("data") or {})
        fact_id = int(item["id"])
        use_count = int(data.get("use_count", 0))
        decay_rate = float(data.get("decay_rate", 0.0))
        confidence = float(data.get("confidence", 0.0))
        last_fresh = _freshness_ts(data)

        if decay_rate > 0 and (last_fresh is None or (now - last_fresh).days >= 1):
            new_conf = max(0.0, round(confidence - decay_rate, 4))
            if new_conf != confidence:
                data["confidence"] = new_conf
                if update_entry(type_id, fact_id, data=data).get("success"):
                    decayed.append(fact_id)
                confidence = new_conf

        if use_count > 0:
            protected.append(fact_id)
            continue

        too_old = (
            last_fresh is None
            or (now - last_fresh) >= timedelta(days=prune_age_days)
        )
        if confidence < prune_floor and too_old:
            if delete_entry(type_id, fact_id).get("success"):
                pruned.append(fact_id)

    return HousekeepResult(
        decayed=tuple(decayed),
        pruned=tuple(pruned),
        protected=tuple(protected),
    )


__all__ = [
    "HousekeepResult",
    "PRUNE_AGE_DAYS",
    "PRUNE_CONFIDENCE_FLOOR",
    "housekeep_world_facts",
]
