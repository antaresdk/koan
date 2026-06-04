"""Self-calibration of curiosity weights (autonomy phase 15).

Pure module that scans existing ``curiosity_candidate`` entries, computes
per-``gap_kind`` hit-rate (fraction with ``data.last_outcome == "info_gained"``)
and updates a single ``service_config`` row keyed by ``curiosity_weights``.

The output is consumed by :mod:`world_importance` via per-gap-kind multipliers
that callers can blend into ``DEFAULT_WEIGHTS`` when scoring future candidates.
This module is intentionally simple: per-gap_kind hit-rate is a robust signal,
no full linear regression — the roadmap explicitly notes «no RL».

Contract:
    - Read ``curiosity_candidate`` entries; each carries ``data.gap_kind``
      and either ``data.last_outcome`` (after a probe) or ``data.attempts == 0``.
    - Hit-rate per gap_kind = info_gained / max(attempted, 1).
    - Skip gap_kinds with fewer than ``min_samples`` attempted probes.
    - Persist ``{"weights_per_gap_kind": {<kind>: <hit_rate>}, "updated_at": iso}``
      into ``service_config`` (key=``curiosity_weights``). Insert if absent,
      update otherwise. Idempotent on re-run.

The module never raises on missing/empty data; callers can invoke it
unconditionally during housekeep.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, Optional


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    per_gap_hit_rate: Dict[str, float] = field(default_factory=dict)
    samples_per_gap: Dict[str, int] = field(default_factory=dict)
    config_id: Optional[int] = None
    skipped_reason: Optional[str] = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _find_config(
    list_entries: Callable[..., dict],
    type_id: str,
    config_key: str,
) -> Optional[dict]:
    res = list_entries(type_id, fields=["*"])
    for item in res.get("items", []):
        data = item.get("data") or {}
        if data.get("key") == config_key:
            return item
    return None


def calibrate_curiosity_weights(
    *,
    list_entries: Callable[..., dict],
    add_entry: Callable[..., dict],
    update_entry: Callable[..., dict],
    candidate_type_id: str = "curiosity_candidate",
    config_type_id: str = "service_config",
    config_key: str = "curiosity_weights",
    min_samples: int = 5,
) -> CalibrationResult:
    """Recompute per-gap_kind hit-rate and persist into ``service_config``.

    Args:
        list_entries: EntityManager.list_entries-shaped callable.
        add_entry: EntityManager.add_entry-shaped callable.
        update_entry: EntityManager.update_entry-shaped callable.
        candidate_type_id: Source entity type for curiosity candidates.
        config_type_id: Destination entity type for service config.
        config_key: ``data.key`` value identifying the config row.
        min_samples: Minimum attempted probes per gap_kind required to record
            a hit-rate. gap_kinds below this threshold are excluded from the
            output but still counted in ``samples_per_gap``.

    Returns:
        :class:`CalibrationResult` with per-gap hit rates and the config id.
    """
    res = list_entries(candidate_type_id, fields=["*"])
    items = res.get("items", []) if isinstance(res, dict) else []

    attempted: Dict[str, int] = {}
    hits: Dict[str, int] = {}
    for item in items:
        data = item.get("data") or {}
        gk = str(data.get("gap_kind") or "")
        if not gk:
            continue
        outcome = str(data.get("last_outcome") or "").strip()
        attempts = int(data.get("attempts") or 0)
        if attempts <= 0 and not outcome:
            continue  # never probed — irrelevant for calibration
        attempted[gk] = attempted.get(gk, 0) + max(1, attempts)
        if outcome == "info_gained":
            hits[gk] = hits.get(gk, 0) + 1

    if not attempted:
        return CalibrationResult(skipped_reason="no_probes")

    per_gap: Dict[str, float] = {}
    samples: Dict[str, int] = {}
    for gk, total in attempted.items():
        samples[gk] = total
        if total < min_samples:
            continue
        per_gap[gk] = round(hits.get(gk, 0) / total, 4)

    if not per_gap:
        return CalibrationResult(
            samples_per_gap=samples,
            skipped_reason="below_min_samples",
        )

    payload = {
        "key": config_key,
        "weights_per_gap_kind": per_gap,
        "updated_at": _now_iso(),
        "samples_per_gap_kind": samples,
    }
    existing = _find_config(list_entries, config_type_id, config_key)
    if existing is None:
        out = add_entry(config_type_id, config_key, "Curiosity calibration weights", payload)
        config_id = out.get("entry", {}).get("id") if out.get("success") else None
    else:
        config_id = int(existing.get("id"))
        update_entry(config_type_id, config_id, data=payload)

    return CalibrationResult(
        per_gap_hit_rate=per_gap,
        samples_per_gap=samples,
        config_id=config_id,
    )


__all__ = ["CalibrationResult", "calibrate_curiosity_weights"]
