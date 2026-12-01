"""Curiosity loop (autonomy phase 8) — read-only selection skeleton.

This module provides the *selector* for read-only curiosity probes.
Actual probe execution is delegated to a caller-supplied ``probe_fn``
contract so this module never touches the network or browser by itself.

Default behaviour: disabled. Caller must explicitly pass
``enabled=True`` (gated behind ``service_config.metadata.curiosity.enabled``
in production) before any probe is dispatched.

Budget enforcement is purely arithmetic on a daily counter dict supplied
by the caller. The selector never mutates the budget directly — it only
observes the current consumption and reports whether a probe is allowed.

Selection: UCB1-style with a fixed exploration constant. Candidates with
no attempts are always considered first.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, List, Mapping, Optional

UCB_C = 1.4
CONSCIOUS_PRIORITY_BOOST = 10.0
HIGH_COLLECTION_BOOST = 100.0
URGENT_COLLECTION_BOOST = 1000.0

DEFAULT_DAILY_BUDGET: Mapping[str, int] = {
    "tokens": 10_000,
    "wallclock_sec": 1_800,
    "network_calls": 200,
}


@dataclass(frozen=True, slots=True)
class ProbeOutcome:
    candidate_id: int
    outcome: str  # info_gained / no_change / blocked / failed
    tokens: int = 0
    wallclock_sec: int = 0
    network_calls: int = 0
    notes: str = ""


@dataclass(frozen=True, slots=True)
class CycleResult:
    selected: tuple[int, ...]
    skipped: int
    budget_blocked: bool
    outcomes: tuple[ProbeOutcome, ...]


def _budget_exhausted(used: Mapping[str, int], budget: Mapping[str, int]) -> bool:
    for key, cap in budget.items():
        if int(used.get(key, 0)) >= int(cap):
            return True
    return False


def _priority_boost(candidate: dict) -> float:
    data = candidate.get("data") or {}
    if str(data.get("priority_source") or "").strip().lower() != "conscious":
        return 0.0
    collection_priority = str(data.get("collection_priority") or "").strip().lower()
    if collection_priority == "urgent":
        return URGENT_COLLECTION_BOOST
    if collection_priority == "high":
        return HIGH_COLLECTION_BOOST
    return CONSCIOUS_PRIORITY_BOOST


def _ucb_score(candidate: dict, total_attempts: int) -> float:
    data = candidate.get("data") or {}
    base = float(data.get("score", 0.0))
    attempts = int(data.get("attempts", 0))
    if attempts == 0:
        score = base + 1.0  # exploration bonus for never-tried candidates
    elif total_attempts <= 0:
        score = base
    else:
        score = base + UCB_C * math.sqrt(math.log(total_attempts + 1) / attempts)
    return score + _priority_boost(candidate)


def _select_candidates(
    candidates: List[dict], *, k: int,
) -> List[dict]:
    total_attempts = sum(int((c.get("data") or {}).get("attempts", 0)) for c in candidates)
    ranked = sorted(
        candidates,
        key=lambda c: _ucb_score(c, total_attempts),
        reverse=True,
    )
    return ranked[:max(0, int(k))]


def run_cycle(
    *,
    enabled: bool,
    list_entries: Callable[..., dict],
    update_entry: Callable[..., dict],
    probe_fn: Callable[[dict], ProbeOutcome],
    used_budget: Dict[str, int],
    daily_budget: Mapping[str, int] = DEFAULT_DAILY_BUDGET,
    candidate_type_id: str = "curiosity_candidate",
    max_probes_per_cycle: int = 3,
    write_only_check: Optional[Callable[[dict], bool]] = None,
    is_subject_fresh: Optional[Callable[[str], bool]] = None,
) -> CycleResult:
    """Run one curiosity selection + probe cycle.

    Args:
        enabled: Master kill switch. ``False`` → returns immediately.
        list_entries: EntityManager.list_entries-shaped callable.
        update_entry: EntityManager.update_entry-shaped callable.
        probe_fn: Caller-supplied probe executor returning :class:`ProbeOutcome`.
        used_budget: Mutable dict tracking today's consumption (mutated in-place).
        daily_budget: Daily caps per resource.
        candidate_type_id: Source curiosity_candidate type.
        max_probes_per_cycle: Hard ceiling on probes per call.
        write_only_check: Optional veto returning ``True`` if the candidate
            would require a write action — such candidates are skipped
            (the loop is read-only by contract).
        is_subject_fresh: Optional RG-7 lifecycle-aware veto. Получает
            ``candidate.data.subject`` (например ``resource_node:42``,
            ``surface:home``, ``runtime_path:/foo``). Если возвращает
            ``True`` — subject уже подтверждён `fresh` rg7-verify в текущем
            окне housekeep, probe пропускается и candidate помечается
            ``last_outcome="skipped_fresh"``. Экономит daily budget на
            свежих ресурсах (см. AUTONOMY_ROADMAP_2026-04-25 «Что
            делается дальше после закрытия RG»).
    """
    if not enabled:
        return CycleResult((), 0, False, ())
    if _budget_exhausted(used_budget, daily_budget):
        return CycleResult((), 0, True, ())

    res = list_entries(candidate_type_id, fields=["*"])
    pending: List[dict] = []
    for item in res.get("items", []):
        data = item.get("data") or {}
        if data.get("last_outcome") in ("blocked", "info_gained"):
            continue
        pending.append(item)

    if not pending:
        return CycleResult((), 0, False, ())

    selected = _select_candidates(pending, k=max_probes_per_cycle)
    selected_ids: List[int] = []
    skipped = 0
    outcomes: List[ProbeOutcome] = []

    for candidate in selected:
        cand_id = int(candidate["id"])
        if write_only_check is not None and write_only_check(candidate):
            skipped += 1
            continue
        if is_subject_fresh is not None:
            subject = str((candidate.get("data") or {}).get("subject") or "")
            try:
                fresh = bool(is_subject_fresh(subject))
            except Exception:
                fresh = False
            if fresh:
                # Lifecycle-aware skip: rg7 уже verify'нул subject в этом
                # окне housekeep — probe не даст новой инфы.
                data = dict(candidate.get("data") or {})
                data["last_outcome"] = "skipped_fresh"
                data["last_probed_ts"] = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
                update_entry(candidate_type_id, cand_id, data=data)
                skipped += 1
                continue
        if _budget_exhausted(used_budget, daily_budget):
            break

        outcome = probe_fn(candidate)
        outcomes.append(outcome)
        used_budget["tokens"] = int(used_budget.get("tokens", 0)) + max(0, outcome.tokens)
        used_budget["wallclock_sec"] = int(used_budget.get("wallclock_sec", 0)) + max(0, outcome.wallclock_sec)
        used_budget["network_calls"] = int(used_budget.get("network_calls", 0)) + max(0, outcome.network_calls)

        data = dict(candidate.get("data") or {})
        data["attempts"] = int(data.get("attempts", 0)) + 1
        data["last_outcome"] = outcome.outcome
        data["last_probed_ts"] = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
        if update_entry(candidate_type_id, cand_id, data=data).get("success"):
            selected_ids.append(cand_id)

    return CycleResult(
        selected=tuple(selected_ids),
        skipped=skipped,
        budget_blocked=_budget_exhausted(used_budget, daily_budget),
        outcomes=tuple(outcomes),
    )


__all__ = [
    "CONSCIOUS_PRIORITY_BOOST",
    "CycleResult",
    "DEFAULT_DAILY_BUDGET",
    "ProbeOutcome",
    "UCB_C",
    "run_cycle",
]
