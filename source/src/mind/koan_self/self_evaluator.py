"""KSL-1 — `self_evaluator` on.

Active half of the Koan Self Layer. Reads `SelfHealthProcessor` state and
recent `SelfHealthSample`s, decides whether Koan is "well", and — when
not — produces a `SelfEvaluation` with a structured `proposal` the caller
can surface to the user (e.g. as a feed chip "Koan is degraded → run
housekeep?").

Pure logic with feature-flag gating: when `KSL_SELF_EVALUATOR_ENABLED` is
False (default), `evaluate()` returns a "disabled" outcome with no
proposal. The caller flips the flag once stability is established.

NOT a side-effect engine: actuation (running `housekeep`/`reindex`) is
KSL-2's job. KSL-1 only observes, scores, and proposes.
"""
from __future__ import annotations

import os
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Optional

from . import SELF_HEALTH_LEVELS, SelfHealthSample
from .self_health import SelfHealthProcessor


# ── feature flag ────────────────────────────────────────────────────


# Read once at import; tests mutate the constant directly via monkey-patch.
KSL_SELF_EVALUATOR_FLAG_ENV = "KSL_SELF_EVALUATOR_ENABLED"


def _flag_default() -> bool:
    raw = os.environ.get(KSL_SELF_EVALUATOR_FLAG_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


KSL_SELF_EVALUATOR_ENABLED = _flag_default()


# ── tunables ────────────────────────────────────────────────────────


# Window for fresh-sample analysis.
DEFAULT_LOOKBACK_SEC = 30 * 60      # 30 min
# Daily red-minutes thresholds.
RED_MINUTES_YELLOW = 5.0
RED_MINUTES_RED = 15.0
# Sliding window: ratio of red samples that triggers degradation.
RED_RATIO_DEGRADED = 0.30
# Min samples in window to even emit a verdict.
MIN_SAMPLES = 3


# ── verdict / proposal ──────────────────────────────────────────────


VERDICT_HEALTHY = "healthy"
VERDICT_DEGRADED = "degraded"
VERDICT_DISABLED = "disabled"
VERDICT_UNKNOWN = "unknown"

PROPOSAL_HOUSEKEEP = "housekeep"
PROPOSAL_REINDEX = "reindex"
PROPOSAL_RESTART_COMPONENT = "restart_component"
PROPOSAL_NONE = ""


@dataclass(frozen=True, slots=True)
class SelfProposal:
    """A suggested fix Koan offers the user (KSL-1 never actuates itself)."""
    kind: str                                   # PROPOSAL_*
    title: str
    rationale: str
    target_component: str = ""
    extra: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SelfEvaluation:
    """Outcome of one evaluator run."""
    verdict: str
    health_level: str                            # green|yellow|red
    red_minutes_today: float
    sample_count: int
    red_ratio: float
    worst_component: str
    proposal: Optional[SelfProposal] = None
    notes: dict = field(default_factory=dict)


# ── core ────────────────────────────────────────────────────────────


class SelfEvaluator:
    """Active evaluator. Reads processor state + recent samples → verdict.

    `samples_provider` is a zero-arg callable returning an iterable of
    `SelfHealthSample` (typically a small in-memory ring buffer fed by the
    same code that calls `processor.record(...)`). Kept pluggable so tests
    can inject lists.
    """

    def __init__(
        self,
        processor: SelfHealthProcessor,
        *,
        samples_provider: Optional[callable] = None,
        lookback_sec: float = DEFAULT_LOOKBACK_SEC,
        enabled: Optional[bool] = None,
    ) -> None:
        self._processor = processor
        self._samples_provider = samples_provider or (lambda: ())
        self._lookback_sec = float(lookback_sec)
        self._enabled = (
            KSL_SELF_EVALUATOR_ENABLED if enabled is None else bool(enabled)
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    def evaluate(self, *, now_ts: Optional[float] = None) -> SelfEvaluation:
        """Run one evaluation pass."""
        ts = float(now_ts) if now_ts is not None else time.time()

        if not self._enabled:
            return SelfEvaluation(
                verdict=VERDICT_DISABLED,
                health_level="green",
                red_minutes_today=0.0,
                sample_count=0,
                red_ratio=0.0,
                worst_component="",
                proposal=None,
                notes={"reason": "feature_flag_off"},
            )

        red_minutes = self._processor.red_minutes_today(now_ts=ts)
        recent = self._collect_recent(ts)

        if len(recent) < MIN_SAMPLES and red_minutes < RED_MINUTES_YELLOW:
            return SelfEvaluation(
                verdict=VERDICT_UNKNOWN,
                health_level="green",
                red_minutes_today=red_minutes,
                sample_count=len(recent),
                red_ratio=0.0,
                worst_component="",
                proposal=None,
                notes={"reason": "insufficient_samples"},
            )

        red_count = sum(1 for s in recent if _norm_level(s.level) == "red")
        yellow_count = sum(1 for s in recent if _norm_level(s.level) == "yellow")
        total = len(recent) or 1
        red_ratio = red_count / total

        # Per-component severity tally (red=2, yellow=1).
        severity: Counter[str] = Counter()
        for s in recent:
            lvl = _norm_level(s.level)
            if lvl == "red":
                severity[s.component] += 2
            elif lvl == "yellow":
                severity[s.component] += 1
        worst_component, _ = severity.most_common(1)[0] if severity else ("", 0)

        # Decide health level.
        if red_minutes >= RED_MINUTES_RED or red_ratio >= 2 * RED_RATIO_DEGRADED:
            health_level = "red"
        elif (red_minutes >= RED_MINUTES_YELLOW
              or red_ratio >= RED_RATIO_DEGRADED
              or yellow_count >= total // 2):
            health_level = "yellow"
        else:
            health_level = "green"

        if health_level == "green":
            return SelfEvaluation(
                verdict=VERDICT_HEALTHY,
                health_level=health_level,
                red_minutes_today=red_minutes,
                sample_count=len(recent),
                red_ratio=red_ratio,
                worst_component=worst_component,
                proposal=None,
                notes={},
            )

        proposal = _build_proposal(
            worst_component=worst_component,
            red_minutes=red_minutes,
            red_ratio=red_ratio,
            health_level=health_level,
        )
        return SelfEvaluation(
            verdict=VERDICT_DEGRADED,
            health_level=health_level,
            red_minutes_today=red_minutes,
            sample_count=len(recent),
            red_ratio=red_ratio,
            worst_component=worst_component,
            proposal=proposal,
            notes={
                "red_count": red_count,
                "yellow_count": yellow_count,
                "total": total,
            },
        )

    def _collect_recent(self, now_ts: float) -> list[SelfHealthSample]:
        cutoff = now_ts - self._lookback_sec
        out: list[SelfHealthSample] = []
        try:
            samples = self._samples_provider() or ()
        except Exception:
            return out
        for s in samples:
            if not isinstance(s, SelfHealthSample):
                continue
            if s.ts <= 0 or s.ts < cutoff:
                continue
            out.append(s)
        return out


# ── helpers ─────────────────────────────────────────────────────────


def _norm_level(value: str) -> str:
    v = (value or "").strip().lower()
    return v if v in SELF_HEALTH_LEVELS else "green"


def _build_proposal(
    *,
    worst_component: str,
    red_minutes: float,
    red_ratio: float,
    health_level: str,
) -> SelfProposal:
    comp = (worst_component or "").lower()
    if comp == "vector_store":
        kind = PROPOSAL_REINDEX
        title = "Rebuild vector store index"
        rationale = (
            f"vector_store has been unhealthy "
            f"(red_minutes_today={red_minutes:.1f}, red_ratio={red_ratio:.2f})."
        )
    elif comp in ("agent_executor", "prediction"):
        kind = PROPOSAL_RESTART_COMPONENT
        title = f"Restart {comp}"
        rationale = (
            f"{comp} repeatedly reported degraded health "
            f"(red_ratio={red_ratio:.2f})."
        )
    else:
        kind = PROPOSAL_HOUSEKEEP
        title = "Run housekeep cycle"
        rationale = (
            f"Self-health has been {health_level} "
            f"(red_minutes_today={red_minutes:.1f})."
        )
    return SelfProposal(
        kind=kind,
        title=title,
        rationale=rationale,
        target_component=worst_component,
    )


__all__ = [
    "KSL_SELF_EVALUATOR_FLAG_ENV",
    "KSL_SELF_EVALUATOR_ENABLED",
    "DEFAULT_LOOKBACK_SEC",
    "RED_MINUTES_YELLOW",
    "RED_MINUTES_RED",
    "RED_RATIO_DEGRADED",
    "MIN_SAMPLES",
    "VERDICT_HEALTHY",
    "VERDICT_DEGRADED",
    "VERDICT_DISABLED",
    "VERDICT_UNKNOWN",
    "PROPOSAL_HOUSEKEEP",
    "PROPOSAL_REINDEX",
    "PROPOSAL_RESTART_COMPONENT",
    "PROPOSAL_NONE",
    "SelfProposal",
    "SelfEvaluation",
    "SelfEvaluator",
]
