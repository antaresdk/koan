"""access_ranker.py — RG-6: ранжирование access_points для capability.

Учитывает (в порядке важности):
  1. readiness — готов ли access_point к работе (device online, не lock — если capability
     не lock-tolerant)
  2. session_active — есть ли активная сессия (logged in)
  3. recent_failures — счётчик последних неудач на этом access_point
  4. cost — стоимость recipe (длина, expensive_steps)

API:
  rank_access_points(capability, available_aps, *, status_provider=None) → list[RankedAP]
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence


# Возвращает {readiness, session_active, recent_failures, cost} для access_point.
StatusProviderFn = Callable[[Mapping[str, Any]], Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class RankedAP:
    access_point_id: str
    score: float
    components: Dict[str, float] = field(default_factory=dict)
    reason: str = ""


_W_READINESS = 0.45
_W_SESSION = 0.25
_W_FAILURES = 0.20  # вычитается
_W_COST = 0.10      # вычитается


def _ap_id(ap: Mapping[str, Any]) -> str:
    if not isinstance(ap, Mapping):
        return ""
    return str(
        ap.get("access_point_id")
        or (ap.get("data") or {}).get("access_point_id")
        or ap.get("id")
        or ""
    )


def _default_status(ap: Mapping[str, Any]) -> Dict[str, Any]:
    """Извлекает статус прямо из access_point dict (если provider не задан)."""
    data = dict(ap.get("data") or {}) if isinstance(ap, Mapping) else {}
    flat = dict(ap) if isinstance(ap, Mapping) else {}
    src = {**data, **flat}
    return {
        "readiness": float(src.get("readiness", 1.0)),
        "session_active": bool(src.get("session_active", False)),
        "recent_failures": int(src.get("recent_failures", 0) or 0),
        "cost": float(src.get("cost", 0.0)),
    }


def _normalize_failures(failures: int) -> float:
    """0..1: 0 fails → 0.0, 5+ → 1.0."""
    if failures <= 0:
        return 0.0
    return min(1.0, failures / 5.0)


def _normalize_cost(cost: float) -> float:
    """0..1: cost ∈ [0, 10] → [0, 1]."""
    if cost <= 0:
        return 0.0
    return min(1.0, cost / 10.0)


def rank_access_points(capability: Mapping[str, Any],
                       available_aps: Sequence[Mapping[str, Any]],
                       *,
                       status_provider: Optional[StatusProviderFn] = None
                       ) -> List[RankedAP]:
    """Ранжирует access_points под capability."""
    if not available_aps:
        return []
    capability_data = dict((capability or {}).get("data") or capability or {})
    lock_tolerant = bool(capability_data.get("lock_tolerant", False))

    ranked: List[RankedAP] = []
    for ap in available_aps:
        if not isinstance(ap, Mapping):
            continue
        ap_id = _ap_id(ap)
        if not ap_id:
            continue
        if status_provider is not None:
            try:
                status = dict(status_provider(ap) or {})
            except Exception:
                status = _default_status(ap)
        else:
            status = _default_status(ap)

        readiness = max(0.0, min(1.0, float(status.get("readiness", 1.0))))
        session = 1.0 if status.get("session_active") else 0.0
        failures_norm = _normalize_failures(int(status.get("recent_failures", 0) or 0))
        cost_norm = _normalize_cost(float(status.get("cost", 0.0)))

        # Если capability не lock_tolerant и device locked (readiness < 0.5) —
        # сильный штраф (но не disqualify, чтобы planner мог добавить unlock).
        lock_penalty = 0.0
        if not lock_tolerant and readiness < 0.5:
            lock_penalty = (0.5 - readiness) * 0.4

        score = (
            _W_READINESS * readiness
            + _W_SESSION * session
            - _W_FAILURES * failures_norm
            - _W_COST * cost_norm
            - lock_penalty
        )
        score = max(0.0, min(1.0, score))

        components = {
            "readiness": readiness,
            "session": session,
            "failures_penalty": _W_FAILURES * failures_norm,
            "cost_penalty": _W_COST * cost_norm,
            "lock_penalty": lock_penalty,
        }
        reason = (
            f"readiness={readiness:.2f} session={int(session)} "
            f"fails={failures_norm:.2f} cost={cost_norm:.2f}"
        )
        ranked.append(RankedAP(
            access_point_id=ap_id, score=score,
            components=components, reason=reason,
        ))

    ranked.sort(key=lambda r: r.score, reverse=True)
    return ranked


__all__ = ["RankedAP", "StatusProviderFn", "rank_access_points"]
