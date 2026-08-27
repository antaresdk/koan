"""PRED-4 — actuated initiative.

Phase 6 introduced *silent* surfacing: Koan only proposes context chips.
PRED-4 graduates a subset of those proposals to *actuated* actions
(open a file, show a note overlay) when the system has earned trust
through observed accuracy.

Decision gate:

- `prediction_hit_rate > HIT_RATE_THRESHOLD` (default 0.6) — global signal
  that predictions tend to be correct.
- `false_proactive_rate < FALSE_PROACTIVE_THRESHOLD` (default 0.03) —
  global signal that mistimed actions are rare.
- Per-action `ActuatorPolicy` allows (whitelist + `mode != silent`).
- Optional per-area trust gate (mirrors Phase 6 area suppression).
- Suppressing activity kinds (meeting/call/DND) → never actuate.

Output is `ActuationDecision(actuate, mode, action, reason, evidence)`.
The actual side-effect (open file, emit overlay) is delegated to the
caller — this module decides only whether and at what confidence.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from .initiative import (
    ALLOWED_SURFACE_ACTIONS,
    SUPPRESSING_ACTIVITY_KINDS,
)
from .predictors import Candidate


# ── tunables ────────────────────────────────────────────────────────


HIT_RATE_THRESHOLD = 0.60
FALSE_PROACTIVE_THRESHOLD = 0.03

# Below this many global samples we never actuate (no statistical floor).
MIN_GLOBAL_SAMPLES = 30

# Per-action confidence floor for actuation (stricter than silent surfacing).
ACTUATE_MIN_CONFIDENCE = 0.70


# ── modes ───────────────────────────────────────────────────────────


MODE_SILENT = "silent"
MODE_NOTIFY = "notify"           # show chip, do not perform side-effect
MODE_ACTUATE = "actuate"         # perform real action

ALLOWED_MODES: frozenset[str] = frozenset({MODE_SILENT, MODE_NOTIFY, MODE_ACTUATE})


# ── reason codes ────────────────────────────────────────────────────


REASON_ACTUATE = "actuate"
REASON_FALLBACK_NOTIFY = "fallback_notify"
REASON_LOW_HIT_RATE = "low_hit_rate"
REASON_HIGH_FALSE_PROACTIVE = "high_false_proactive_rate"
REASON_LOW_SAMPLES = "low_global_samples"
REASON_LOW_CONFIDENCE = "low_confidence"
REASON_NOT_ACTUATABLE = "action_not_actuatable"
REASON_SUPPRESSED_ACTIVITY = "suppressed_activity_kind"
REASON_AREA_DISABLED = "area_disabled"
REASON_POLICY_SILENT = "policy_silent"
REASON_POLICY_NOTIFY = "policy_notify"


# ── policies ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ActuatorPolicy:
    """Per-action mode override.

    `mode=silent` always wins (cannot escalate).
    `mode=notify` permits chip but never side-effect.
    `mode=actuate` permits real action when global gates pass.
    """
    action: str
    mode: str = MODE_SILENT


def normalize_mode(value: str | None) -> str:
    if not value:
        return MODE_SILENT
    v = value.strip().lower()
    return v if v in ALLOWED_MODES else MODE_SILENT


# ── inputs ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GlobalMetrics:
    """Global predictor health snapshot."""
    hit_rate: float = 0.0
    false_proactive_rate: float = 0.0
    samples: int = 0


@dataclass(frozen=True, slots=True)
class ActuationContext:
    """Per-decision context."""
    activity_kind: str = ""
    area_id: str = ""
    area_disabled: bool = False        # from Phase 5 should_surface_in_area
    suppressed_activity: bool = False  # caller may pre-compute or leave default


# ── decision ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ActuationDecision:
    """Outcome of `decide_actuation()`."""
    actuate: bool
    mode: str
    action: str
    confidence: float
    reason: str
    evidence: dict = field(default_factory=dict)


# ── core ────────────────────────────────────────────────────────────


def decide_actuation(
    candidate: Candidate,
    *,
    metrics: GlobalMetrics,
    context: ActuationContext | None = None,
    policies: Mapping[str, ActuatorPolicy] | None = None,
    hit_rate_threshold: float = HIT_RATE_THRESHOLD,
    false_proactive_threshold: float = FALSE_PROACTIVE_THRESHOLD,
    min_global_samples: int = MIN_GLOBAL_SAMPLES,
    min_confidence: float = ACTUATE_MIN_CONFIDENCE,
    allowed_actions: frozenset[str] = ALLOWED_SURFACE_ACTIONS,
) -> ActuationDecision:
    """Decide whether to actuate, notify, or stay silent for a candidate."""
    ctx = context or ActuationContext()
    action = candidate.predicted_action

    base_evidence = {
        "hit_rate": metrics.hit_rate,
        "false_proactive_rate": metrics.false_proactive_rate,
        "samples": metrics.samples,
        "confidence": candidate.confidence,
    }

    # 1. Hard suppression (meeting/call/DND).
    if ctx.suppressed_activity or _is_suppressing(ctx.activity_kind):
        return _silent(candidate, REASON_SUPPRESSED_ACTIVITY, base_evidence)

    # 2. Whitelist check — only known surfaceable actions can ever actuate.
    if action not in allowed_actions:
        return _silent(candidate, REASON_NOT_ACTUATABLE, base_evidence)

    # 3. Per-action policy.
    policy = (policies or {}).get(action)
    policy_mode = normalize_mode(policy.mode if policy else MODE_SILENT)
    if policy_mode == MODE_SILENT:
        return _silent(candidate, REASON_POLICY_SILENT, base_evidence)

    # 4. Per-area gate (Phase 5 area suppression).
    if ctx.area_disabled:
        return _silent(candidate, REASON_AREA_DISABLED, base_evidence)

    # 5. Confidence floor for any non-silent surfacing.
    if candidate.confidence < min_confidence:
        # Below actuation floor → at most notify if policy allows.
        if policy_mode == MODE_NOTIFY:
            return ActuationDecision(
                actuate=False,
                mode=MODE_NOTIFY,
                action=action,
                confidence=candidate.confidence,
                reason=REASON_POLICY_NOTIFY,
                evidence=base_evidence,
            )
        return _silent(candidate, REASON_LOW_CONFIDENCE, base_evidence)

    # 6. Global metrics gates.
    if metrics.samples < min_global_samples:
        return _notify(candidate, REASON_LOW_SAMPLES, base_evidence)
    if metrics.hit_rate <= hit_rate_threshold:
        return _notify(candidate, REASON_LOW_HIT_RATE, base_evidence)
    if metrics.false_proactive_rate >= false_proactive_threshold:
        return _notify(candidate, REASON_HIGH_FALSE_PROACTIVE, base_evidence)

    # 7. Policy explicitly said notify-only → respect it.
    if policy_mode == MODE_NOTIFY:
        return _notify(candidate, REASON_POLICY_NOTIFY, base_evidence)

    # 8. All gates passed → actuate.
    return ActuationDecision(
        actuate=True,
        mode=MODE_ACTUATE,
        action=action,
        confidence=candidate.confidence,
        reason=REASON_ACTUATE,
        evidence=base_evidence,
    )


# ── helpers ─────────────────────────────────────────────────────────


def _is_suppressing(activity_kind: str) -> bool:
    if not activity_kind:
        return False
    return activity_kind.strip().lower() in SUPPRESSING_ACTIVITY_KINDS


def _silent(candidate: Candidate, reason: str, evidence: dict) -> ActuationDecision:
    return ActuationDecision(
        actuate=False,
        mode=MODE_SILENT,
        action=candidate.predicted_action,
        confidence=candidate.confidence,
        reason=reason,
        evidence=dict(evidence),
    )


def _notify(candidate: Candidate, reason: str, evidence: dict) -> ActuationDecision:
    return ActuationDecision(
        actuate=False,
        mode=MODE_NOTIFY,
        action=candidate.predicted_action,
        confidence=candidate.confidence,
        reason=reason,
        evidence=dict(evidence),
    )


__all__ = [
    "HIT_RATE_THRESHOLD",
    "FALSE_PROACTIVE_THRESHOLD",
    "MIN_GLOBAL_SAMPLES",
    "ACTUATE_MIN_CONFIDENCE",
    "MODE_SILENT",
    "MODE_NOTIFY",
    "MODE_ACTUATE",
    "ALLOWED_MODES",
    "REASON_ACTUATE",
    "REASON_FALLBACK_NOTIFY",
    "REASON_LOW_HIT_RATE",
    "REASON_HIGH_FALSE_PROACTIVE",
    "REASON_LOW_SAMPLES",
    "REASON_LOW_CONFIDENCE",
    "REASON_NOT_ACTUATABLE",
    "REASON_SUPPRESSED_ACTIVITY",
    "REASON_AREA_DISABLED",
    "REASON_POLICY_SILENT",
    "REASON_POLICY_NOTIFY",
    "ActuatorPolicy",
    "GlobalMetrics",
    "ActuationContext",
    "ActuationDecision",
    "decide_actuation",
    "normalize_mode",
]
