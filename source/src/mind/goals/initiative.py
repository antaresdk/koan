"""UGVL-3 — initiative proposals when areas go red.

Pure-functional, observe-only. Translates ``AreaHealth`` snapshots into
human-facing :class:`InitiativeProposal` records that the caller can push
into the feed (with ``source="ugvl"``). Auto-execution is **not** allowed —
the proposal is informational only, the user decides.

Policy
------
* ``initiative="off"``        → never propose.
* ``initiative="on_request"`` → propose at most once per
  ``cooldown_sec`` (default 6h), only when area is ``red`` AND the previous
  proposal (by the caller's bookkeeping) is older than the cooldown.
* ``initiative="allowed"``    → same trigger as ``on_request`` but reduced
  cooldown (default 1h) — Phase 6 reserve.

The module does **not** read any state of its own. Callers pass:
    - ``health``: latest ``AreaHealth`` for the area;
    - ``area``: ``AreaSpec``-shaped dict (or :class:`AreaSpec` from
      ``area_linker``) carrying ``initiative`` + ``cadence_hint`` + members;
    - ``last_proposed_at`` (optional): unix-ts of the previous proposal
      surfaced for that area.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import AreaHealth


# ─── Defaults ────────────────────────────────────────────────────────────

DEFAULT_COOLDOWN_SEC = 6 * 3600.0          # 6h between proposals
ALLOWED_COOLDOWN_SEC = 3600.0              # 1h when area opted into "allowed"
INITIATIVE_OFF = "off"
INITIATIVE_ON_REQUEST = "on_request"
INITIATIVE_ALLOWED = "allowed"
_VALID_INITIATIVE = frozenset({INITIATIVE_OFF, INITIATIVE_ON_REQUEST,
                               INITIATIVE_ALLOWED})

# Why we propose — paired with a human-readable hint.
REASON_RED_RISK = "red_risk"
REASON_CADENCE_OVERDUE = "cadence_overdue"
REASON_DEBTS = "pending_debts"
REASON_STRESS_HIGH = "stress_high"


# ─── Data ────────────────────────────────────────────────────────────────

@dataclass(frozen=True, slots=True)
class InitiativeProposal:
    """Suggestion surfaced to the user — never executed automatically."""
    area_id: str
    reason: str
    action_hint: str
    risk_level: str
    confidence: float
    created_at: float
    auto_executable: bool = False  # ALWAYS False — informational only.
    extra: dict[str, Any] = field(default_factory=dict)


# ─── Helpers ─────────────────────────────────────────────────────────────

def _coerce_initiative(value: Any) -> str:
    if not isinstance(value, str):
        return INITIATIVE_ON_REQUEST
    v = value.strip().lower()
    return v if v in _VALID_INITIATIVE else INITIATIVE_ON_REQUEST


def _cooldown_for(initiative: str) -> float:
    if initiative == INITIATIVE_ALLOWED:
        return ALLOWED_COOLDOWN_SEC
    return DEFAULT_COOLDOWN_SEC


def _action_hint(area_id: str, reason: str, *, members: Iterable[str] = (),
                 cadence_hint: str = "") -> str:
    members_list = [m for m in (members or ()) if m]
    if reason == REASON_CADENCE_OVERDUE:
        if members_list:
            return (f"Reach out to {', '.join(members_list[:3])} — "
                    f"area '{area_id}' has not been touched in a while.")
        return (f"Set aside time for area '{area_id}' — "
                f"cadence '{cadence_hint or 'expected'}' is overdue.")
    if reason == REASON_DEBTS:
        return f"Clear pending debts in area '{area_id}'."
    if reason == REASON_STRESS_HIGH:
        return (f"Step away from area '{area_id}' for a short break — "
                f"high overload signals detected.")
    return f"Area '{area_id}' is in red risk — review what is blocking it."


def _pick_reason(health: AreaHealth) -> str:
    extra = health.extra if isinstance(health.extra, dict) else {}
    if extra.get("stress_level") == "high":
        return REASON_STRESS_HIGH
    if not health.cadence_satisfied:
        return REASON_CADENCE_OVERDUE
    if (health.pending_debts or 0) > 0:
        return REASON_DEBTS
    return REASON_RED_RISK


# ─── Public API ──────────────────────────────────────────────────────────

def should_propose(
    health: AreaHealth,
    area: dict[str, Any] | None,
    *,
    last_proposed_at: float | None = None,
    now_ts: float | None = None,
    default_initiative: str = INITIATIVE_ON_REQUEST,
) -> tuple[bool, str]:
    """Decide whether to surface a proposal for ``area``.

    Returns ``(decision, reason)`` where ``reason`` describes why the
    proposal was (not) emitted — useful for telemetry / tests.
    """
    if not isinstance(health, AreaHealth):
        return False, "no_health"
    if health.risk_level != "red":
        return False, "not_red"
    initiative = _coerce_initiative(
        (area or {}).get("initiative") if area else default_initiative
    )
    if initiative == INITIATIVE_OFF:
        return False, "initiative_off"

    now = float(now_ts if now_ts is not None else time.time())
    if last_proposed_at is not None:
        cooldown = _cooldown_for(initiative)
        if now - float(last_proposed_at) < cooldown:
            return False, "cooldown"
    return True, "ok"


def build_proposal(
    health: AreaHealth,
    area: dict[str, Any] | None = None,
    *,
    now_ts: float | None = None,
) -> InitiativeProposal:
    """Build an :class:`InitiativeProposal` for ``health`` (assumed eligible).

    Callers SHOULD gate this through :func:`should_propose` first.
    """
    now = float(now_ts if now_ts is not None else time.time())
    spec = area or {}
    members = spec.get("members") or ()
    cadence_hint = str(spec.get("cadence_hint") or "")
    initiative = _coerce_initiative(spec.get("initiative"))
    reason = _pick_reason(health)
    hint = _action_hint(
        health.area_id, reason,
        members=members if isinstance(members, (list, tuple)) else (),
        cadence_hint=cadence_hint,
    )
    confidence = 0.9 if reason in (REASON_CADENCE_OVERDUE, REASON_STRESS_HIGH) \
        else 0.7
    extra: dict[str, Any] = {
        "initiative_policy": initiative,
        "pending_debts": int(health.pending_debts or 0),
        "cadence_satisfied": bool(health.cadence_satisfied),
    }
    if isinstance(health.extra, dict) and "stress_level" in health.extra:
        extra["stress_level"] = health.extra["stress_level"]
    return InitiativeProposal(
        area_id=health.area_id,
        reason=reason,
        action_hint=hint,
        risk_level=health.risk_level,
        confidence=confidence,
        created_at=now,
        auto_executable=False,
        extra=extra,
    )


def propose_initiatives(
    healths: Iterable[AreaHealth],
    areas_by_id: dict[str, dict[str, Any]] | None = None,
    *,
    last_proposed_by_area: dict[str, float] | None = None,
    now_ts: float | None = None,
    default_initiative: str = INITIATIVE_ON_REQUEST,
) -> list[InitiativeProposal]:
    """Bulk variant: walk ``healths`` and return eligible proposals."""
    areas_by_id = areas_by_id or {}
    last_map = last_proposed_by_area or {}
    out: list[InitiativeProposal] = []
    for health in healths or ():
        if not isinstance(health, AreaHealth):
            continue
        area = areas_by_id.get(health.area_id)
        ok, _ = should_propose(
            health, area,
            last_proposed_at=last_map.get(health.area_id),
            now_ts=now_ts,
            default_initiative=default_initiative,
        )
        if not ok:
            continue
        out.append(build_proposal(health, area, now_ts=now_ts))
    return out


__all__ = [
    "DEFAULT_COOLDOWN_SEC",
    "ALLOWED_COOLDOWN_SEC",
    "INITIATIVE_OFF",
    "INITIATIVE_ON_REQUEST",
    "INITIATIVE_ALLOWED",
    "REASON_RED_RISK",
    "REASON_CADENCE_OVERDUE",
    "REASON_DEBTS",
    "REASON_STRESS_HIGH",
    "InitiativeProposal",
    "should_propose",
    "build_proposal",
    "propose_initiatives",
]
