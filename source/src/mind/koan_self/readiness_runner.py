"""TC-7b — readiness runner.

Pure-logic layer between :func:`build_readiness_snapshot` and Coan's
storage primitives (Stack / EntityManager). Caller injects:

* probe (или ready snapshot),
* persist_report — для сохранения ``ReadinessReport`` как entity,
* push_proposal — для добавления BootstrapProposal в Stack,
* existing_titles — текущие pending-инфраструктурные задачи (dedup).

Сам модуль не знает ни про engine, ни про потоки. Это даёт изоляцию
для тестов и переиспользование (engine, gui_handlers, CLI smoke).

Контракт:
    run_readiness_tick(
        snapshot,
        *,
        previous_mode=None,
        weights=None,
        targets=None,
        existing_titles=(),
        push_proposal=None,
        persist_report=None,
        max_proposals=5,
    ) -> RunnerResult
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

from koan_contour import ORIGIN_SYSTEM
from koan_self.infrastructure_readiness import (
    BootstrapProposal,
    ReadinessReport,
    ReadinessSnapshot,
    evaluate_readiness,
)


# ── result ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RunnerResult:
    """Outcome одного тика readiness."""
    report: ReadinessReport
    pushed: tuple[BootstrapProposal, ...]   # реально попавшие в Stack
    skipped: tuple[BootstrapProposal, ...]  # отброшены как дубликаты
    persisted: bool                          # удалось ли сохранить report


# ── helpers ─────────────────────────────────────────────────────────


def _normalize_title(title: str) -> str:
    return (title or "").strip().lower()


def _proposal_to_stack_kwargs(
    proposal: BootstrapProposal,
) -> dict[str, Any]:
    """BootstrapProposal → kwargs для ``Stack.add(...)``.

    Маркируем как infrastructure-задачу подсознания. Источник правды
    для contour — классификатор внутри Stack; мы лишь даём ему
    origin=ORIGIN_SYSTEM + kind="infrastructure".
    """
    pr = float(proposal.priority)
    if pr >= 0.66:
        priority = "high"
    elif pr >= 0.33:
        priority = "normal"
    else:
        priority = "low"
    return {
        "title": proposal.title,
        "description": proposal.rationale,
        "source": "system",
        "priority": priority,
        "origin": ORIGIN_SYSTEM,
        "kind": "infrastructure",
    }


def _safe_persist(
    persist_fn: Optional[Callable[[ReadinessReport], Any]],
    report: ReadinessReport,
) -> bool:
    if persist_fn is None:
        return False
    try:
        persist_fn(report)
        return True
    except Exception:
        return False


def _safe_push(
    push_fn: Callable[[BootstrapProposal, dict[str, Any]], Any],
    proposal: BootstrapProposal,
    kwargs: dict[str, Any],
) -> bool:
    try:
        push_fn(proposal, kwargs)
        return True
    except Exception:
        return False


# ── public API ─────────────────────────────────────────────────────


def run_readiness_tick(
    snapshot: ReadinessSnapshot,
    *,
    previous_mode: Optional[str] = None,
    weights: Optional[Mapping[str, float]] = None,
    targets: Optional[Mapping[str, int]] = None,
    existing_titles: Iterable[str] = (),
    push_proposal: Optional[
        Callable[[BootstrapProposal, dict[str, Any]], Any]
    ] = None,
    persist_report: Optional[Callable[[ReadinessReport], Any]] = None,
    max_proposals: int = 5,
) -> RunnerResult:
    """Один тик readiness: evaluate → dedup → push → persist.

    Args:
        snapshot: входной snapshot (см. ``build_readiness_snapshot``).
        previous_mode: для гистерезиса режима в evaluator.
        weights/targets: passthrough в ``evaluate_readiness``.
        existing_titles: коллекция титулов уже-pending задач (dedup).
            Сравнение case-insensitive по ``strip().lower()``.
        push_proposal: ``(BootstrapProposal, stack_kwargs) -> any``.
            Если None — proposals не пушатся (dry-run).
        persist_report: ``(ReadinessReport) -> any``. None — skip persist.
        max_proposals: макс. число BootstrapProposal к пушу за тик
            (защита от бури на пустой инсталляции). 0 → не пушим
            ничего.

    Returns:
        RunnerResult с отчётом, фактически запушенными и пропущенными
        proposals.
    """
    if max_proposals < 0:
        raise ValueError("max_proposals must be >= 0")

    report = evaluate_readiness(
        snapshot,
        weights=weights,
        targets=targets,
        previous_mode=previous_mode,
    )

    # Dedup vs существующие задачи (lower/strip).
    existing_norm = {
        _normalize_title(t) for t in existing_titles if t
    }

    pushed: list[BootstrapProposal] = []
    skipped: list[BootstrapProposal] = []
    push_budget = max_proposals
    for proposal in report.proposals:
        norm = _normalize_title(proposal.title)
        if norm and norm in existing_norm:
            skipped.append(proposal)
            continue
        if push_proposal is None or push_budget <= 0:
            skipped.append(proposal)
            continue
        kwargs = _proposal_to_stack_kwargs(proposal)
        if _safe_push(push_proposal, proposal, kwargs):
            pushed.append(proposal)
            existing_norm.add(norm)  # внутри тика тоже dedup
            push_budget -= 1
        else:
            skipped.append(proposal)

    persisted = _safe_persist(persist_report, report)

    return RunnerResult(
        report=report,
        pushed=tuple(pushed),
        skipped=tuple(skipped),
        persisted=persisted,
    )


__all__ = ["RunnerResult", "run_readiness_tick"]
