"""CC Phase 7 — Recovery v1.

Bounded recovery policy для observe→act→verify→recover цикла.
Решает что делать после неудачной верификации:

- RECOVERY_RETRY     — повторить тот же шаг (transient failure).
- RECOVERY_REOBSERVE — пересобрать SurfaceState перед retry.
- RECOVERY_DISMISS   — отправить Esc / закрыть модалку, потом re-observe.
- RECOVERY_REROUTE   — переключиться на следующий доступный route.
- RECOVERY_ABORT     — поднять attention_required, пользователь нужен.

Слой **pure-policy**: ничего не исполняет, только возвращает решение.
Применение (Esc, переключение route, refocus) — задача runtime.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import VerificationResult

# ════════════════════════════════════════════════════════════════════
#  Recovery actions
# ════════════════════════════════════════════════════════════════════

RECOVERY_RETRY = "retry"
RECOVERY_REOBSERVE = "reobserve"
RECOVERY_DISMISS = "dismiss"
RECOVERY_REROUTE = "reroute"
RECOVERY_ABORT = "abort"

RECOVERY_ACTIONS: tuple[str, ...] = (
    RECOVERY_RETRY,
    RECOVERY_REOBSERVE,
    RECOVERY_DISMISS,
    RECOVERY_REROUTE,
    RECOVERY_ABORT,
)

# ════════════════════════════════════════════════════════════════════
#  Reason classification
# ════════════════════════════════════════════════════════════════════

# Reason'ы, которые считаем transient — стоит ретраить тот же путь.
TRANSIENT_REASONS: frozenset[str] = frozenset({
    "transient",
    "timeout",
    "backend_busy",
    "stale_surface",
    "fingerprint_mismatch",
})

# Reason'ы, означающие что есть модалка / blocker — нужно dismiss.
DISMISS_REASONS: frozenset[str] = frozenset({
    "modal_blocking",
    "accessibility_modal",
    "confirm_dialog",
    "keyword_blocker",
})

# Reason'ы, при которых смысла повторять route нет — сразу reroute.
ROUTE_FATAL_REASONS: frozenset[str] = frozenset({
    "no_backend",
    "route_not_connected",
    "capability_unavailable_on_route",
    "browser_dom_no_structured_evidence",
    "editor_file_no_structured_evidence",
    "backend_error",
})

# Reason'ы, при которых нужен пользователь — сразу abort.
ATTENTION_REASONS: frozenset[str] = frozenset({
    "attention_required",
    "auth_required",
    "captcha_required",
    "user_input_required",
})


def _reason_in(reason: str, bag: frozenset[str]) -> bool:
    """`reason` либо точно совпадает, либо начинается с `<bag_item>:`."""
    if not reason:
        return False
    if reason in bag:
        return True
    head = reason.split(":", 1)[0]
    return head in bag


# ════════════════════════════════════════════════════════════════════
#  RecoveryPolicy
# ════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class RecoveryPolicy:
    """Конфигурация recovery лимитов."""
    max_retries_per_route: int = 1
    max_route_switches: int = 2
    max_total_attempts: int = 6
    transient_reasons: frozenset[str] = TRANSIENT_REASONS
    dismiss_reasons: frozenset[str] = DISMISS_REASONS
    route_fatal_reasons: frozenset[str] = ROUTE_FATAL_REASONS
    attention_reasons: frozenset[str] = ATTENTION_REASONS


@dataclass(frozen=True, slots=True)
class RecoveryDecision:
    """Что делать дальше после неудачи шага.

    Поля:
        action      — одно из RECOVERY_*.
        reason      — почему именно это решение.
        next_route  — для REROUTE: следующий route или None.
        attention   — True если нужен пользователь (только для ABORT).
        evidence    — служебные поля для журнала/телеметрии.
    """
    action: str
    reason: str = ""
    next_route: Optional[str] = None
    attention: bool = False
    evidence: dict[str, object] = field(default_factory=dict)


# ════════════════════════════════════════════════════════════════════
#  RecoveryPlanner
# ════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class RecoveryContext:
    """Состояние цикла, которое нужно planner'у для решения.

    Поля:
        current_route        — какой route выполнялся сейчас.
        attempt_on_route     — сколько раз уже пробовали на этом route (включая текущий).
        route_switches       — сколько раз уже переключали route.
        total_attempts       — общее число attempts с начала step().
        available_routes     — упорядоченный tuple оставшихся route-ов
                               (без current_route, в порядке предпочтения).
    """
    current_route: str
    attempt_on_route: int
    route_switches: int = 0
    total_attempts: int = 1
    available_routes: tuple[str, ...] = ()


class RecoveryPlanner:
    """Pure planner. Решает следующий шаг recovery, ничего не выполняет."""

    def __init__(self, policy: Optional[RecoveryPolicy] = None) -> None:
        self._policy = policy or RecoveryPolicy()

    @property
    def policy(self) -> RecoveryPolicy:
        return self._policy

    def decide(
        self,
        result: VerificationResult,
        context: RecoveryContext,
    ) -> RecoveryDecision:
        if result.success:
            return RecoveryDecision(
                action=RECOVERY_RETRY,
                reason="already_succeeded",
                evidence={"note": "decide() called on success"},
            )

        reason = (result.reason or "").strip()
        policy = self._policy

        # 1. Жёсткий attention-stop.
        if _reason_in(reason, policy.attention_reasons):
            return RecoveryDecision(
                action=RECOVERY_ABORT,
                reason=reason or "attention_required",
                attention=True,
                evidence={"trigger": "attention_reason"},
            )

        # 2. Превышен глобальный бюджет.
        if context.total_attempts >= policy.max_total_attempts:
            return RecoveryDecision(
                action=RECOVERY_ABORT,
                reason="bounded_retries_exhausted",
                attention=True,
                evidence={"total_attempts": context.total_attempts},
            )

        # 3. Модалка / blocker → dismiss перед следующим attempt.
        if _reason_in(reason, policy.dismiss_reasons):
            return RecoveryDecision(
                action=RECOVERY_DISMISS,
                reason=reason,
                evidence={"trigger": "dismiss_reason"},
            )

        # 4. Route фатально не подходит → reroute (если есть куда).
        if _reason_in(reason, policy.route_fatal_reasons):
            return self._reroute_or_abort(context, base_reason=reason)

        # 5. Лимит retry на route исчерпан → reroute.
        if context.attempt_on_route > policy.max_retries_per_route:
            return self._reroute_or_abort(context, base_reason="route_retries_exhausted")

        # 6. Transient → re-observe + retry.
        if _reason_in(reason, policy.transient_reasons):
            return RecoveryDecision(
                action=RECOVERY_REOBSERVE,
                reason=reason,
                evidence={"trigger": "transient_reason"},
            )

        # 7. По умолчанию — пересобрать SurfaceState и повторить.
        return RecoveryDecision(
            action=RECOVERY_REOBSERVE,
            reason=reason or "unknown_failure",
            evidence={"trigger": "default_reobserve"},
        )

    # ── internals ─────────────────────────────────────────────────
    def _reroute_or_abort(self, context: RecoveryContext, *, base_reason: str) -> RecoveryDecision:
        policy = self._policy
        if context.route_switches >= policy.max_route_switches:
            return RecoveryDecision(
                action=RECOVERY_ABORT,
                reason="route_switches_exhausted",
                attention=True,
                evidence={
                    "trigger": "route_budget",
                    "base_reason": base_reason,
                    "route_switches": context.route_switches,
                },
            )
        if not context.available_routes:
            return RecoveryDecision(
                action=RECOVERY_ABORT,
                reason="no_alternative_route",
                attention=True,
                evidence={
                    "trigger": "no_alt_route",
                    "base_reason": base_reason,
                },
            )
        return RecoveryDecision(
            action=RECOVERY_REROUTE,
            reason=base_reason,
            next_route=context.available_routes[0],
            evidence={
                "trigger": "reroute",
                "from_route": context.current_route,
                "to_route": context.available_routes[0],
            },
        )


def decision_to_record(decision: RecoveryDecision) -> dict[str, object]:
    """Сериализация RecoveryDecision в plain dict (для журналов/SSE)."""
    return {
        "action": decision.action,
        "reason": decision.reason,
        "next_route": decision.next_route,
        "attention": bool(decision.attention),
        "evidence": dict(decision.evidence),
    }


__all__ = [
    "RECOVERY_RETRY",
    "RECOVERY_REOBSERVE",
    "RECOVERY_DISMISS",
    "RECOVERY_REROUTE",
    "RECOVERY_ABORT",
    "RECOVERY_ACTIONS",
    "TRANSIENT_REASONS",
    "DISMISS_REASONS",
    "ROUTE_FATAL_REASONS",
    "ATTENTION_REASONS",
    "RecoveryPolicy",
    "RecoveryContext",
    "RecoveryDecision",
    "RecoveryPlanner",
    "decision_to_record",
]
