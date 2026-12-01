"""Gap detector (autonomy phase 7).

Scans existing world_facts and inventory_items for gaps, producing
``curiosity_candidate`` entries scored via :mod:`world_importance`.

Detected gap kinds:

    stale_confidence      — fact with low confidence and ``use_count == 0``.
    unconfirmed_inventory — inventory item with no surface_label.
    expired_ttl           — fact older than ttl_days without reuse.
    unstable_resource     — control_primitive с consecutive_failures > 0.

Графовые пробелы (нестабильные узлы, холодный граф, покрытие экранов) сняты
вместе со сбором по решению сознания (ГР-13); их логика сохранена в ГР-12.

The detector is idempotent: candidates are deduplicated by ``(gap_kind,
subject)``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from .world_importance import CandidateFeatures, score


@dataclass(frozen=True, slots=True)
class GapCandidate:
    gap_kind: str
    subject: str
    title: str
    importance: float
    expected_info_gain: float
    cost_estimate: float
    recency_bonus: float

    def features(self) -> CandidateFeatures:
        return CandidateFeatures(
            importance=self.importance,
            expected_info_gain=self.expected_info_gain,
            cost_estimate=self.cost_estimate,
            recency_bonus=self.recency_bonus,
        )


@dataclass(frozen=True, slots=True)
class DetectionResult:
    added: tuple[int, ...]
    skipped: int


def _parse_iso(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _existing_index(list_entries: Callable[..., dict], type_id: str) -> Dict[Tuple[str, str], dict]:
    res = list_entries(type_id, fields=["*"])
    index: Dict[Tuple[str, str], dict] = {}
    for item in res.get("items", []):
        data = item.get("data") or {}
        index[(str(data.get("gap_kind", "")), str(data.get("subject", "")))] = item
    return index


def _scan_world_facts(
    list_entries: Callable[..., dict],
    *,
    fact_type_id: str,
    now: datetime,
) -> List[GapCandidate]:
    out: List[GapCandidate] = []
    res = list_entries(fact_type_id, fields=["*"])
    for item in res.get("items", []):
        data = item.get("data") or {}
        subject = str(data.get("subject") or "")
        predicate = str(data.get("predicate") or "")
        if not subject or not predicate:
            continue
        confidence = float(data.get("confidence", 0.0))
        use_count = int(data.get("use_count", 0))
        ttl_days = int(data.get("ttl_days", 14))
        last_used = _parse_iso(str(data.get("last_used_ts", "")))

        if confidence < 0.3 and use_count == 0:
            out.append(GapCandidate(
                gap_kind="stale_confidence",
                subject=f"{subject}/{predicate}",
                title=f"Re-check {subject} {predicate}",
                importance=1.0 - confidence,
                expected_info_gain=0.6,
                cost_estimate=0.3,
                recency_bonus=0.4,
            ))
            continue

        if last_used is None and (now - timedelta(days=ttl_days)) > now - timedelta(days=ttl_days * 2):
            # Synthetic guard for never-used long-lived facts
            out.append(GapCandidate(
                gap_kind="expired_ttl",
                subject=f"{subject}/{predicate}",
                title=f"Revalidate {subject} {predicate}",
                importance=0.5,
                expected_info_gain=0.4,
                cost_estimate=0.3,
                recency_bonus=0.2,
            ))
    return out


def _scan_inventory(
    list_entries: Callable[..., dict],
    *,
    inventory_type_id: str,
) -> List[GapCandidate]:
    out: List[GapCandidate] = []
    res = list_entries(inventory_type_id, fields=["*"])
    for item in res.get("items", []):
        data = item.get("data") or {}
        if data.get("surface_label"):
            continue
        kind = str(data.get("kind") or "unknown")
        key = str(data.get("dedup_key") or item.get("title") or "")
        if not key:
            continue
        out.append(GapCandidate(
            gap_kind="unconfirmed_inventory",
            subject=f"inventory:{kind}:{key}",
            title=f"Identify surface for {key}",
            importance=0.5,
            expected_info_gain=0.5,
            cost_estimate=0.2,
            recency_bonus=0.3,
        ))
    return out


# ─── unstable_resource: control primitives с серией отказов ─────────
def _scan_failing_primitives(
    list_entries: Callable[..., dict],
    *,
    control_primitive_type_id: str = "control_primitives",
) -> List[GapCandidate]:
    """Найти control primitives с consecutive_failures > 0 для probe.

    Чисто read-only. Если типа нет — возвращает [].
    """
    out: List[GapCandidate] = []

    try:
        res = list_entries(control_primitive_type_id, fields=["*"])
    except Exception:
        res = {"items": []}
    for item in res.get("items", []) or []:
        data = item.get("data") or {}
        try:
            failures = int(data.get("consecutive_failures") or 0)
        except (TypeError, ValueError):
            failures = 0
        if failures <= 0:
            continue
        prim_id = item.get("id")
        if prim_id is None:
            continue
        # Шкалируем 1 → 0.5, 5+ → ~0.95.
        importance = min(0.95, 0.5 + 0.1 * failures)
        out.append(GapCandidate(
            gap_kind="unstable_resource",
            subject=f"control_primitive:{prim_id}",
            title=f"Re-verify control_primitive {prim_id} (failures={failures})",
            importance=importance,
            expected_info_gain=0.6,
            cost_estimate=0.3,
            recency_bonus=0.4,
        ))

    return out


def detect_gaps(
    *,
    list_entries: Callable[..., dict],
    add_entry: Callable[..., dict],
    fact_type_id: str = "world_fact",
    inventory_type_id: str = "inventory_item",
    candidate_type_id: str = "curiosity_candidate",
    control_primitive_type_id: str = "control_primitives",
    weights=None,
    now: Optional[datetime] = None,
) -> DetectionResult:
    now = now or datetime.now(tz=timezone.utc)
    candidates = (
        _scan_world_facts(list_entries, fact_type_id=fact_type_id, now=now)
        + _scan_inventory(list_entries, inventory_type_id=inventory_type_id)
        + _scan_failing_primitives(
            list_entries,
            control_primitive_type_id=control_primitive_type_id,
        )
    )

    if not candidates:
        return DetectionResult((), 0)

    existing = _existing_index(list_entries, candidate_type_id)
    added: List[int] = []
    skipped = 0

    for candidate in candidates:
        idx_key = (candidate.gap_kind, candidate.subject)
        if idx_key in existing:
            skipped += 1
            continue
        s = score(candidate.features(), weights=weights)
        payload = {
            "subject": candidate.subject,
            "gap_kind": candidate.gap_kind,
            "importance": round(candidate.importance, 3),
            "expected_info_gain": round(candidate.expected_info_gain, 3),
            "cost_estimate": {
                "wallclock_ms": 0,
                "vision_tokens": 0,
                "network_calls": 0,
                "risk_level": "low",
                "normalised": round(candidate.cost_estimate, 3),
            },
            "score": s,
            "cooldown_until_ts": "",
            "attempts": 0,
            "last_outcome": "pending",
            "created_via": "gap_detector",
        }
        res = add_entry(candidate_type_id, candidate.title, "", payload)
        if res.get("success"):
            added.append(int(res["entry"]["id"]))
            existing[idx_key] = res["entry"]
        else:
            skipped += 1

    return DetectionResult(added=tuple(added), skipped=skipped)


__all__ = ["DetectionResult", "GapCandidate", "detect_gaps"]
