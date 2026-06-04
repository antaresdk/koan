"""Infrastructure readiness — numeric assessment of Koan's surroundings.

Scores Koan's "habitability" on a 0..1 scale and decides whether the
agent should focus on bootstrapping its environment (tools, plugins,
resources, knowledge, channels, peers) or proceed with user tasks.

Design rationale (per user mandate, 2026-04-28):

> Koan must first set up its surroundings, learn what is usable and
> how fast, and only then start working on user tasks. Until
> infrastructure is sufficient, infrastructure-bootstrap and
> world-learning tasks take precedence.

Key types:

- :class:`ReadinessSnapshot` — caller-provided observable counts.
- :class:`ComponentScore` — per-component sub-score and weight.
- :class:`ReadinessReport` — final score, mode, gaps, proposals,
  priority modulators applied to a queue.

Three readiness modes (with hysteresis to avoid flapping):

- ``bootstrap`` — score < ``EXIT_READY`` → user tasks deprioritised,
  bootstrap proposals fast-tracked.
- ``developing`` — score between thresholds → mixed.
- ``ready``     — score ≥ ``ENTER_READY`` → user tasks unblocked.

This module is pure logic. No imports of vector_store / entity_store /
relay clients. Callers populate the snapshot from real probes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional


# ── modes & thresholds ──────────────────────────────────────────────


MODE_BOOTSTRAP = "bootstrap"
MODE_DEVELOPING = "developing"
MODE_READY = "ready"

# Hysteresis band — gap prevents oscillation around the boundary.
ENTER_READY = 0.70           # need this much to claim "ready"
EXIT_READY = 0.45            # falling below this drops back to bootstrap

# Priority modulators applied per mode.
# Multipliers <1 deprioritise; additive boosts elevate bootstrap items.
BOOTSTRAP_USER_TASK_MULT = 0.30
BOOTSTRAP_INFRA_TASK_BOOST = 0.50
DEVELOPING_USER_TASK_MULT = 0.75
DEVELOPING_INFRA_TASK_BOOST = 0.20
READY_USER_TASK_MULT = 1.0
READY_INFRA_TASK_BOOST = 0.0


# ── component identifiers ──────────────────────────────────────────


COMPONENT_TOOLS = "tools"
COMPONENT_PLUGINS = "plugins"
COMPONENT_RESOURCES = "resources"
COMPONENT_KNOWLEDGE = "knowledge"
COMPONENT_MEMORY = "memory"
COMPONENT_CHANNELS = "channels"
COMPONENT_PEERS = "peers"
COMPONENT_SATELLITES = "satellites"
# CC-F: opt-in component for ControlRuntime health. Not in DEFAULT_WEIGHTS
# / DEFAULT_TARGETS — surfaces only when ``snapshot.cc_runtime_enabled``
# is True (i.e. ControlRuntime is wired). Backward-compatible with
# existing readiness tests that enumerate DEFAULT_TARGETS components.
COMPONENT_CC_RUNTIME = "cc_runtime"
CC_RUNTIME_DEFAULT_WEIGHT = 0.6
# Below this many handler-steps we treat success_rate as “not enough
# data” and assign a neutral 0.5 sub-score (so an idle runtime doesn't
# distort readiness in either direction).
CC_RUNTIME_MIN_SAMPLES = 20
# Penalty multiplier when at least one capability is in active cooldown.
CC_RUNTIME_OPEN_CIRCUIT_MULT = 0.5


# Default weights (sum doesn't have to equal 1; we normalise on use).
DEFAULT_WEIGHTS: dict[str, float] = {
    COMPONENT_TOOLS:      1.5,    # most critical — without tools nothing works
    COMPONENT_PLUGINS:    1.0,
    COMPONENT_RESOURCES:  1.2,    # email / satellite / relay matter a lot
    COMPONENT_KNOWLEDGE:  1.0,
    COMPONENT_MEMORY:     0.8,
    COMPONENT_CHANNELS:   0.8,
    COMPONENT_PEERS:      0.5,
    COMPONENT_SATELLITES: 0.5,
}

# Per-component target counts to reach saturation (sub-score = 1.0).
DEFAULT_TARGETS: dict[str, int] = {
    COMPONENT_TOOLS:      30,
    COMPONENT_PLUGINS:    8,
    COMPONENT_RESOURCES:  3,
    COMPONENT_KNOWLEDGE:  100,
    COMPONENT_MEMORY:     200,
    COMPONENT_CHANNELS:   2,
    COMPONENT_PEERS:      3,
    COMPONENT_SATELLITES: 1,
}


# Bootstrap-task labels suggested when a component is the weakest gap.
PROPOSAL_LABELS: dict[str, str] = {
    COMPONENT_TOOLS:
        "Audit available tools and add missing core capabilities.",
    COMPONENT_PLUGINS:
        "Install or repair extension plugins.",
    COMPONENT_RESOURCES:
        "Connect outstanding resources (email, satellite, relay).",
    COMPONENT_KNOWLEDGE:
        "Research and ingest knowledge on user's topics.",
    COMPONENT_MEMORY:
        "Build out memory: collect more user context and reflections.",
    COMPONENT_CHANNELS:
        "Configure additional channels (Telegram, voice, satellite).",
    COMPONENT_PEERS:
        "Discover peer Koans via Sangha Relay.",
    COMPONENT_SATELLITES:
        "Pair at least one satellite device.",
    COMPONENT_CC_RUNTIME:
        "Stabilise Computer Control runtime (escalations or circuit open).",
}


# ── inputs ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ReadinessSnapshot:
    """Counts observed by caller probes.

    Each *available* count contributes to the sub-score; *required*
    counts can override the per-component target for this snapshot
    (use 0 to keep default).
    """
    tools_available: int = 0
    tools_failing: int = 0           # broken / quarantined
    plugins_loaded: int = 0
    plugins_failed: int = 0
    resources_connected: int = 0
    resources_known: int = 0
    knowledge_entries: int = 0
    memory_entries: int = 0
    channels_operational: int = 0
    peers_known: int = 0
    satellites_paired: int = 0
    # CC-F: ControlRuntime stats (opt-in). When ``cc_runtime_enabled``
    # is False the component is **not** added to the report — score
    # is computed exactly as before, kill-switch path stays neutral.
    cc_runtime_enabled: bool = False
    cc_runtime_total_steps: int = 0
    cc_runtime_success_rate: float = 1.0
    cc_runtime_circuits_open: int = 0
    cc_runtime_total_escalations: int = 0
    extra: Mapping[str, float] = field(default_factory=dict)


# ── outputs ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ComponentScore:
    component: str
    sub_score: float                 # 0..1
    weight: float
    available: int
    target: int
    note: str = ""


@dataclass(frozen=True, slots=True)
class BootstrapProposal:
    component: str
    title: str
    rationale: str
    priority: float                  # 0..1, higher = more urgent


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    score: float                                 # 0..1 weighted aggregate
    mode: str
    components: tuple[ComponentScore, ...]
    proposals: tuple[BootstrapProposal, ...]
    user_task_priority_multiplier: float
    infra_task_priority_boost: float
    notes: Mapping[str, float] = field(default_factory=dict)


# ── public helpers ──────────────────────────────────────────────────


def _clamp01(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return float(value)


def _saturating_ratio(available: int, target: int, *, penalty: int = 0) -> float:
    """available / target, clamped to [0, 1]; penalty subtracted first."""
    if target <= 0:
        return 1.0 if available > 0 else 0.0
    effective = max(0, int(available) - max(0, int(penalty)))
    return _clamp01(effective / float(target))


def evaluate_readiness(
    snapshot: ReadinessSnapshot,
    *,
    weights: Optional[Mapping[str, float]] = None,
    targets: Optional[Mapping[str, int]] = None,
    previous_mode: Optional[str] = None,
) -> ReadinessReport:
    """Compute the readiness report for a snapshot.

    `previous_mode` enables hysteresis: if currently `ready`, we stay in
    `ready` until score < EXIT_READY; if currently `bootstrap`, we don't
    promote to `ready` until score ≥ ENTER_READY.
    """
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        for k, v in weights.items():
            if k in w:
                w[k] = float(v)
    t = dict(DEFAULT_TARGETS)
    if targets:
        for k, v in targets.items():
            if k in t:
                t[k] = max(0, int(v))

    components = _score_components(snapshot, weights=w, targets=t)
    score = _aggregate(components)
    mode = _select_mode(score, previous_mode=previous_mode)
    proposals = _build_proposals(components)
    user_mult, infra_boost = _modulators(mode)
    notes = {
        "weighted_total": round(score, 4),
        "component_count": float(len(components)),
        "weakest_sub_score":
            round(min((c.sub_score for c in components), default=1.0), 4),
    }
    return ReadinessReport(
        score=score,
        mode=mode,
        components=tuple(components),
        proposals=tuple(proposals),
        user_task_priority_multiplier=user_mult,
        infra_task_priority_boost=infra_boost,
        notes=notes,
    )


def apply_priority_modulators(
    items: Iterable[Mapping[str, object]],
    report: ReadinessReport,
    *,
    user_kind: str = "user",
    infra_kind: str = "infrastructure",
    priority_field: str = "priority",
    kind_field: str = "kind",
) -> list[dict]:
    """Return new dicts with `priority` adjusted per current mode.

    Items are dicts (or Mapping) carrying at least `priority` and
    `kind` ∈ {user_kind, infra_kind, ...}. Unknown kinds are passed
    through unchanged.
    """
    out: list[dict] = []
    for raw in items:
        item = dict(raw)
        kind = str(item.get(kind_field) or "").lower()
        try:
            base = float(item.get(priority_field) or 0.0)
        except (TypeError, ValueError):
            base = 0.0
        if kind == user_kind:
            adjusted = base * report.user_task_priority_multiplier
        elif kind == infra_kind:
            adjusted = base + report.infra_task_priority_boost
        else:
            adjusted = base
        item[priority_field] = round(adjusted, 6)
        out.append(item)
    return out


# ── internals ───────────────────────────────────────────────────────


def _score_components(
    snap: ReadinessSnapshot,
    *,
    weights: Mapping[str, float],
    targets: Mapping[str, int],
) -> list[ComponentScore]:
    out: list[ComponentScore] = []

    # tools — penalise failing ones explicitly.
    out.append(ComponentScore(
        component=COMPONENT_TOOLS,
        sub_score=_saturating_ratio(
            snap.tools_available, targets[COMPONENT_TOOLS],
            penalty=snap.tools_failing,
        ),
        weight=weights[COMPONENT_TOOLS],
        available=int(snap.tools_available),
        target=int(targets[COMPONENT_TOOLS]),
        note=(
            f"failing={snap.tools_failing}" if snap.tools_failing else ""
        ),
    ))

    # plugins.
    out.append(ComponentScore(
        component=COMPONENT_PLUGINS,
        sub_score=_saturating_ratio(
            snap.plugins_loaded, targets[COMPONENT_PLUGINS],
            penalty=snap.plugins_failed,
        ),
        weight=weights[COMPONENT_PLUGINS],
        available=int(snap.plugins_loaded),
        target=int(targets[COMPONENT_PLUGINS]),
        note=(
            f"failed={snap.plugins_failed}" if snap.plugins_failed else ""
        ),
    ))

    # resources — connected vs known. Soft target.
    res_target = max(targets[COMPONENT_RESOURCES], snap.resources_known)
    out.append(ComponentScore(
        component=COMPONENT_RESOURCES,
        sub_score=_saturating_ratio(snap.resources_connected, res_target),
        weight=weights[COMPONENT_RESOURCES],
        available=int(snap.resources_connected),
        target=int(res_target),
        note=f"known={snap.resources_known}",
    ))

    # knowledge & memory — straight ratio.
    out.append(ComponentScore(
        component=COMPONENT_KNOWLEDGE,
        sub_score=_saturating_ratio(
            snap.knowledge_entries, targets[COMPONENT_KNOWLEDGE],
        ),
        weight=weights[COMPONENT_KNOWLEDGE],
        available=int(snap.knowledge_entries),
        target=int(targets[COMPONENT_KNOWLEDGE]),
    ))
    out.append(ComponentScore(
        component=COMPONENT_MEMORY,
        sub_score=_saturating_ratio(
            snap.memory_entries, targets[COMPONENT_MEMORY],
        ),
        weight=weights[COMPONENT_MEMORY],
        available=int(snap.memory_entries),
        target=int(targets[COMPONENT_MEMORY]),
    ))

    out.append(ComponentScore(
        component=COMPONENT_CHANNELS,
        sub_score=_saturating_ratio(
            snap.channels_operational, targets[COMPONENT_CHANNELS],
        ),
        weight=weights[COMPONENT_CHANNELS],
        available=int(snap.channels_operational),
        target=int(targets[COMPONENT_CHANNELS]),
    ))

    out.append(ComponentScore(
        component=COMPONENT_PEERS,
        sub_score=_saturating_ratio(
            snap.peers_known, targets[COMPONENT_PEERS],
        ),
        weight=weights[COMPONENT_PEERS],
        available=int(snap.peers_known),
        target=int(targets[COMPONENT_PEERS]),
    ))

    out.append(ComponentScore(
        component=COMPONENT_SATELLITES,
        sub_score=_saturating_ratio(
            snap.satellites_paired, targets[COMPONENT_SATELLITES],
        ),
        weight=weights[COMPONENT_SATELLITES],
        available=int(snap.satellites_paired),
        target=int(targets[COMPONENT_SATELLITES]),
    ))

    # CC-F: ControlRuntime health — добавляется только при
    # ``cc_runtime_enabled`` (рунтайм выведен из kill-switch).
    # Без этого флага компонент НЕ влияет на score и не
    # появляется в components — backward compat для всех
    # существующих readiness-тестов.
    if snap.cc_runtime_enabled:
        cc_weight = float(
            weights.get(COMPONENT_CC_RUNTIME, CC_RUNTIME_DEFAULT_WEIGHT)
        )
        if snap.cc_runtime_total_steps < CC_RUNTIME_MIN_SAMPLES:
            base_score = 0.5
            note = (
                f"insufficient_samples "
                f"({snap.cc_runtime_total_steps}/{CC_RUNTIME_MIN_SAMPLES})"
            )
        else:
            base_score = _clamp01(snap.cc_runtime_success_rate)
            note = f"success_rate={base_score:.2f}"
        if snap.cc_runtime_circuits_open > 0:
            base_score *= CC_RUNTIME_OPEN_CIRCUIT_MULT
            note += f"; circuits_open={snap.cc_runtime_circuits_open}"
        if snap.cc_runtime_total_escalations > 0:
            note += f"; escalations={snap.cc_runtime_total_escalations}"
        out.append(ComponentScore(
            component=COMPONENT_CC_RUNTIME,
            sub_score=_clamp01(base_score),
            weight=cc_weight,
            available=int(snap.cc_runtime_total_steps),
            target=int(CC_RUNTIME_MIN_SAMPLES),
            note=note,
        ))

    return out


def _aggregate(components: list[ComponentScore]) -> float:
    total_weight = sum(max(0.0, c.weight) for c in components)
    if total_weight <= 0.0:
        return 0.0
    weighted = sum(
        max(0.0, c.weight) * _clamp01(c.sub_score) for c in components
    )
    return _clamp01(weighted / total_weight)


def _select_mode(
    score: float, *, previous_mode: Optional[str],
) -> str:
    if previous_mode == MODE_READY:
        # Stay ready until we drop below EXIT_READY.
        if score < EXIT_READY:
            return MODE_BOOTSTRAP
        if score < ENTER_READY:
            return MODE_DEVELOPING
        return MODE_READY
    if previous_mode == MODE_BOOTSTRAP:
        # Bootstrap doesn't jump straight to ready.
        if score >= ENTER_READY:
            return MODE_READY
        if score >= EXIT_READY:
            return MODE_DEVELOPING
        return MODE_BOOTSTRAP
    # First evaluation or developing — use raw thresholds.
    if score >= ENTER_READY:
        return MODE_READY
    if score >= EXIT_READY:
        return MODE_DEVELOPING
    return MODE_BOOTSTRAP


def _build_proposals(
    components: list[ComponentScore],
) -> list[BootstrapProposal]:
    # Components below saturation, sorted by deficit * weight.
    gaps: list[tuple[float, ComponentScore]] = []
    for c in components:
        if c.sub_score >= 1.0:
            continue
        deficit = 1.0 - c.sub_score
        gaps.append((deficit * max(0.0, c.weight), c))
    gaps.sort(key=lambda pair: pair[0], reverse=True)

    proposals: list[BootstrapProposal] = []
    for urgency, comp in gaps:
        title = PROPOSAL_LABELS.get(
            comp.component, f"Improve {comp.component}",
        )
        rationale = (
            f"{comp.component}: {comp.available}/{comp.target} "
            f"(sub_score={comp.sub_score:.2f})"
        )
        if comp.note:
            rationale += f"; {comp.note}"
        # Map urgency back to a 0..1 priority. Highest gap*weight
        # caps at 1.0; we normalise against the max in the list.
        max_urgency = gaps[0][0] if gaps else 1.0
        priority = (urgency / max_urgency) if max_urgency > 0.0 else 0.0
        proposals.append(BootstrapProposal(
            component=comp.component,
            title=title,
            rationale=rationale,
            priority=round(_clamp01(priority), 4),
        ))
    return proposals


def _modulators(mode: str) -> tuple[float, float]:
    if mode == MODE_BOOTSTRAP:
        return BOOTSTRAP_USER_TASK_MULT, BOOTSTRAP_INFRA_TASK_BOOST
    if mode == MODE_DEVELOPING:
        return DEVELOPING_USER_TASK_MULT, DEVELOPING_INFRA_TASK_BOOST
    return READY_USER_TASK_MULT, READY_INFRA_TASK_BOOST


__all__ = [
    "MODE_BOOTSTRAP",
    "MODE_DEVELOPING",
    "MODE_READY",
    "ENTER_READY",
    "EXIT_READY",
    "BOOTSTRAP_USER_TASK_MULT",
    "BOOTSTRAP_INFRA_TASK_BOOST",
    "DEVELOPING_USER_TASK_MULT",
    "DEVELOPING_INFRA_TASK_BOOST",
    "READY_USER_TASK_MULT",
    "READY_INFRA_TASK_BOOST",
    "COMPONENT_TOOLS",
    "COMPONENT_PLUGINS",
    "COMPONENT_RESOURCES",
    "COMPONENT_KNOWLEDGE",
    "COMPONENT_MEMORY",
    "COMPONENT_CHANNELS",
    "COMPONENT_PEERS",
    "COMPONENT_SATELLITES",
    "DEFAULT_WEIGHTS",
    "DEFAULT_TARGETS",
    "PROPOSAL_LABELS",
    "ReadinessSnapshot",
    "ComponentScore",
    "BootstrapProposal",
    "ReadinessReport",
    "evaluate_readiness",
    "apply_priority_modulators",
]
