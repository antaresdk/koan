"""MVP-6 — predict mode + daily gate evaluation, wired into housekeep.

Two pure helpers (no engine state):

- ``run_predict_step(em, feature_flags, *, now_ts=None, ...)``:
  per-tick silent predictor. For each non-archived ``life_area`` it picks
  the most-frequent ``activity.kind`` from the recent window and writes
  one ``prediction`` entity (``predicted_action=kind``,
  ``target_ts=now+window``, ``confidence=share``). It also matches
  expired predictions (target_ts <= now and ``matched != True``) against
  observed activities — sets ``matched=True``, ``hit=True/False``,
  ``actual_kind=...``.

- ``run_gate_evaluation_step(em, *, run_index, every_n=24, ...)``:
  throttled gate evaluator. Aggregates matched predictions in the
  window, builds ``GateMetrics`` (single-user defaults), calls
  ``evaluate_gate`` and writes a ``prediction_gate_verdict`` entity.

Both helpers are silent (no feed pushes) — predictions must remain
hypothesis-mode until gate explicitly passes.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from feature_flags import PREDICTION_ENABLED


# ── tunables ─────────────────────────────────────────────────────

PREDICT_WINDOW_SEC = 3600        # Look ahead 1h for the prediction.
PREDICT_LOOKBACK_SEC = 24 * 3600  # Look back 24h for activity history.
PREDICT_MIN_ACTIVITIES = 2       # Need at least this many activities.
PREDICT_MAX_PER_TICK = 5         # Hard cap on predictions per tick.
PREDICT_DEFAULT_TIME_WINDOW = 3600  # Stored on prediction entity.

GATE_DEFAULT_EVERY_N = 24        # Approx daily on a 1h housekeep cadence.
GATE_DEFAULT_WINDOW_DAYS = 1
GATE_MIN_USERS = 1               # Single-user (Koan dev) — relax min_users.
GATE_MIN_PREDICTIONS = 10        # Plan: ≥10 матчах.


# ── small helpers ────────────────────────────────────────────────

def _flag_enabled(feature_flags: Any) -> bool:
    """Return True when the prediction feature is enabled (default True)."""
    if feature_flags is None:
        return True
    try:
        return bool(feature_flags.get(PREDICTION_ENABLED, True))
    except Exception:  # pragma: no cover - defensive
        return True


def _list_items(em: Any, type_id: str) -> List[Dict[str, Any]]:
    """list_entries with fields=["*"] → list of items, or empty on error."""
    if em is None:
        return []
    try:
        result = em.list_entries(type_id, fields=["*"])
    except Exception:
        return []
    if not isinstance(result, dict):
        return []
    items = result.get("items")
    if not isinstance(items, list):
        return []
    return items


def _add_entry(
    em: Any,
    type_id: str,
    title: str,
    *,
    description: str = "",
    data: Optional[Dict[str, Any]] = None,
) -> Optional[int]:
    if em is None:
        return None
    try:
        result = em.add_entry(
            type_id, title, description=description, data=dict(data or {}),
        )
    except Exception:
        return None
    if isinstance(result, dict):
        rid = result.get("id")
        if isinstance(rid, int):
            return rid
    return None


def _update_entry(
    em: Any,
    type_id: str,
    entry_id: int,
    *,
    data: Dict[str, Any],
) -> bool:
    if em is None:
        return False
    try:
        em.update_entry(type_id, entry_id, data=data)
        return True
    except Exception:
        return False


# ── predict step ─────────────────────────────────────────────────

def _frequency_table(activities: List[Dict[str, Any]]) -> Dict[str, int]:
    table: Dict[str, int] = {}
    for item in activities:
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        kind = str(data.get("kind") or "").strip()
        if not kind:
            continue
        table[kind] = table.get(kind, 0) + 1
    return table


def _recent_activities(
    em: Any, *, now_ts: float, lookback_sec: int,
) -> List[Dict[str, Any]]:
    items = _list_items(em, "activity")
    cutoff = now_ts - lookback_sec
    out: List[Dict[str, Any]] = []
    for item in items:
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        ts = data.get("started_ts") or data.get("ended_ts") or 0
        try:
            ts_f = float(ts)
        except (TypeError, ValueError):
            continue
        if ts_f >= cutoff:
            out.append(item)
    return out


def _candidate_areas(em: Any) -> List[Dict[str, Any]]:
    """Return non-archived life_area entries (status active|hypothesis)."""
    out: List[Dict[str, Any]] = []
    for item in _list_items(em, "life_area"):
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        status = str(data.get("status") or "active").lower()
        if status in ("archived", "rejected"):
            continue
        out.append(item)
    return out


def _existing_active_predictions(
    em: Any, *, now_ts: float,
) -> Dict[str, Dict[str, Any]]:
    """Return {area_id -> latest active prediction} for in-flight items."""
    latest: Dict[str, Dict[str, Any]] = {}
    for item in _list_items(em, "prediction"):
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        if data.get("matched"):
            continue
        target_ts = float(data.get("target_ts") or 0.0)
        if target_ts <= now_ts:
            continue  # expired — handled by matcher path
        area_id = str(data.get("area_id") or "")
        if not area_id:
            continue
        prev = latest.get(area_id)
        if prev is None or float(
            (prev.get("data") or {}).get("target_ts") or 0.0,
        ) < target_ts:
            latest[area_id] = item
    return latest


def _expired_predictions(
    em: Any, *, now_ts: float,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in _list_items(em, "prediction"):
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        if data.get("matched"):
            continue
        target_ts = float(data.get("target_ts") or 0.0)
        if target_ts and target_ts <= now_ts:
            out.append(item)
    return out


def _match_against_activities(
    prediction: Dict[str, Any],
    activities: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Decide hit/miss + actual_kind for a single expired prediction."""
    pdata = prediction.get("data") or {}
    predicted = str(pdata.get("predicted_action") or "")
    ts = float(pdata.get("ts") or 0.0)
    target_ts = float(pdata.get("target_ts") or 0.0)
    actual_kind = ""
    hit = False
    for item in activities:
        adata = item.get("data") if isinstance(item.get("data"), dict) else {}
        a_started = float(adata.get("started_ts") or 0.0)
        if a_started < ts or a_started > target_ts:
            continue
        kind = str(adata.get("kind") or "")
        if not kind:
            continue
        if not actual_kind:
            actual_kind = kind
        if predicted and kind == predicted:
            hit = True
            actual_kind = kind
            break
    return {
        "matched": True,
        "hit": hit,
        "actual_kind": actual_kind,
        "matched_ts": time.time(),
    }


def run_predict_step(
    em: Any,
    feature_flags: Any,
    *,
    now_ts: Optional[float] = None,
    lookback_sec: int = PREDICT_LOOKBACK_SEC,
    window_sec: int = PREDICT_WINDOW_SEC,
    min_activities: int = PREDICT_MIN_ACTIVITIES,
    max_predictions: int = PREDICT_MAX_PER_TICK,
) -> Dict[str, Any]:
    """One predict pass. Silent (no feed). Returns structured summary.

    Keys: ``status`` ('skipped'|'noop'|'ran'), ``reason``, ``predicted``,
    ``matched_hit``, ``matched_miss``.
    """
    summary: Dict[str, Any] = {
        "status": "skipped",
        "reason": "",
        "predicted": 0,
        "matched_hit": 0,
        "matched_miss": 0,
    }

    if not _flag_enabled(feature_flags):
        summary["reason"] = "prediction_disabled"
        return summary
    if em is None:
        summary["reason"] = "no_em"
        return summary

    now = now_ts if now_ts is not None else time.time()

    # ── 1. Match expired predictions ───────────────────────────
    activities = _recent_activities(em, now_ts=now, lookback_sec=lookback_sec)
    for prediction in _expired_predictions(em, now_ts=now):
        update = _match_against_activities(prediction, activities)
        new_data = dict(prediction.get("data") or {})
        new_data.update(update)
        if _update_entry(
            em, "prediction", int(prediction.get("id") or 0), data=new_data,
        ):
            if update["hit"]:
                summary["matched_hit"] += 1
            else:
                summary["matched_miss"] += 1

    # ── 2. Generate new predictions ────────────────────────────
    if len(activities) < min_activities:
        if summary["matched_hit"] or summary["matched_miss"]:
            summary["status"] = "ran"
            summary["reason"] = "matched_only"
        else:
            summary["status"] = "noop"
            summary["reason"] = "no_recent_activity"
        return summary

    freq = _frequency_table(activities)
    if not freq:
        if summary["matched_hit"] or summary["matched_miss"]:
            summary["status"] = "ran"
            summary["reason"] = "matched_only"
        else:
            summary["status"] = "noop"
            summary["reason"] = "no_kinded_activity"
        return summary

    total = sum(freq.values())
    top_kind, top_count = max(freq.items(), key=lambda kv: kv[1])
    confidence = round(top_count / total, 3) if total else 0.0
    in_flight = _existing_active_predictions(em, now_ts=now)

    candidates = _candidate_areas(em)
    if not candidates:
        # Single fallback prediction without area binding.
        candidates = [{"id": 0, "data": {"area_id": "_global"}}]

    pushed = 0
    for area in candidates:
        if pushed >= max_predictions:
            break
        adata = area.get("data") if isinstance(area.get("data"), dict) else {}
        area_id = str(adata.get("area_id") or area.get("id") or "_global")
        if area_id in in_flight:
            continue  # already have an in-flight prediction for this area
        title = f"Predict {top_kind} for {area_id}"
        data = {
            "predicted_action": top_kind,
            "confidence": confidence,
            "time_window_sec": PREDICT_DEFAULT_TIME_WINDOW,
            "area_id": area_id,
            "activity_id": "",
            "evidence": {
                "rule": "freq_top_kind",
                "lookback_sec": lookback_sec,
                "freq": freq,
            },
            "source": "rule",
            "matched": False,
            "hit": False,
            "actual_kind": "",
            "ts": now,
            "target_ts": now + window_sec,
        }
        if _add_entry(em, "prediction", title, data=data) is not None:
            pushed += 1

    summary["predicted"] = pushed
    summary["status"] = "ran" if (
        pushed or summary["matched_hit"] or summary["matched_miss"]
    ) else "noop"
    if summary["status"] == "noop" and not summary["reason"]:
        summary["reason"] = "all_areas_in_flight"
    return summary


# ── gate evaluation step ─────────────────────────────────────────

def _aggregate_gate_metrics(
    em: Any, *, now_ts: float, window_days: int,
):
    """Walk matched predictions and return GateMetrics + sample stats."""
    from prediction.gate import GateMetrics  # late import — heavy module

    cutoff = now_ts - window_days * 86400.0
    total = 0
    hits = 0
    fp = 0
    for item in _list_items(em, "prediction"):
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        if not data.get("matched"):
            continue
        ts = float(data.get("ts") or 0.0)
        if ts and ts < cutoff:
            continue
        total += 1
        if data.get("hit"):
            hits += 1
        if data.get("false_proactive"):
            fp += 1
    hit_rate = (hits / total) if total else 0.0
    fp_rate = (fp / total) if total else 0.0
    return GateMetrics(
        hit_rate=hit_rate,
        false_proactive_rate=fp_rate,
        n_predictions=total,
        n_users=1,
        n_users_disabled_layer=0,
        self_health_red_minutes_per_day=0.0,
        window_days=window_days,
    )


def _verdict_to_alias(verdict: str) -> str:
    if verdict == "passed":
        return "allow"
    if verdict == "failed":
        return "block"
    return "insufficient_data"


def run_gate_evaluation_step(
    em: Any,
    *,
    run_index: int,
    every_n: int = GATE_DEFAULT_EVERY_N,
    now_ts: Optional[float] = None,
    window_days: int = GATE_DEFAULT_WINDOW_DAYS,
) -> Dict[str, Any]:
    """Throttled daily gate evaluator. Writes one prediction_gate_verdict.

    Keys: ``status`` ('skipped'|'ran'), ``reason``, ``verdict``,
    ``hit_rate``, ``fp_rate``, ``samples``.
    """
    summary: Dict[str, Any] = {
        "status": "skipped",
        "reason": "",
        "verdict": "",
        "hit_rate": 0.0,
        "fp_rate": 0.0,
        "samples": 0,
    }
    if em is None:
        summary["reason"] = "no_em"
        return summary
    if every_n <= 0 or run_index % every_n != 0:
        summary["reason"] = "throttled"
        return summary

    now = now_ts if now_ts is not None else time.time()
    metrics = _aggregate_gate_metrics(em, now_ts=now, window_days=window_days)

    from prediction.gate import GateThresholds, evaluate_gate
    thresholds = GateThresholds(
        min_users=GATE_MIN_USERS,
        min_predictions=GATE_MIN_PREDICTIONS,
    )
    verdict_obj = evaluate_gate(metrics, thresholds=thresholds)

    alias = _verdict_to_alias(verdict_obj.verdict)
    title = f"Gate verdict: {alias}"
    data = {
        "verdict": alias,
        "hit_rate": round(metrics.hit_rate, 3),
        "fp_rate": round(metrics.false_proactive_rate, 3),
        "samples": metrics.n_predictions,
        "window_days": window_days,
        "reason": verdict_obj.recommendation,
        "weak_links": list(verdict_obj.weak_links),
    }
    _add_entry(em, "prediction_gate_verdict", title, data=data)

    summary.update(
        status="ran",
        verdict=alias,
        hit_rate=data["hit_rate"],
        fp_rate=data["fp_rate"],
        samples=metrics.n_predictions,
    )
    return summary


__all__ = [
    "run_predict_step",
    "run_gate_evaluation_step",
    "PREDICT_WINDOW_SEC",
    "PREDICT_LOOKBACK_SEC",
    "PREDICT_MIN_ACTIVITIES",
    "PREDICT_MAX_PER_TICK",
    "GATE_DEFAULT_EVERY_N",
    "GATE_DEFAULT_WINDOW_DAYS",
    "GATE_MIN_USERS",
    "GATE_MIN_PREDICTIONS",
]
