"""Нормализует и классифицирует задачи ресурсной перепроверки для отображения в интерфейсе.
Модуль определяет события `resource_recheck` и формирует структурированные поля для их визуализации.
Главные точки входа: `is_resource_recheck_task`, `is_resource_recheck_feed_entry`, `normalize_task_for_visibility`.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List


_RESOURCE_RECHECK_PREFIX = "resource_recheck|"
_RESOURCE_RECHECK_TTL_DAYS = 30
_TASK_FEED_EVENTS = frozenset({
    "task_created",
    "task_started",
    "task_done",
    "task_failed",
    "task_aborted",
})

RESOURCE_RECHECK_TASK_FIELD_KEYS = (
    "target",
    "trigger",
    "cascade_plan",
    "cascade_used",
    "llm_calls",
    "estimated_cost",
    "actual_cost",
    "result",
    "repair_scheduled",
    "ttl_days",
)


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        if value in (None, ""):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        if value in (None, ""):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _unique_texts(values: Iterable[Any]) -> List[str]:
    seen: set[str] = set()
    rows: List[str] = []
    for value in values:
        text = _clean_text(value)
        if not text or text in seen:
            continue
        seen.add(text)
        rows.append(text)
    return rows


def _list_of_dicts(values: Any) -> List[Dict[str, Any]]:
    if not isinstance(values, list):
        return []
    return [dict(item) for item in values if isinstance(item, dict)]


def _list_of_values(values: Any) -> List[Any]:
    if isinstance(values, list):
        return list(values)
    if values in (None, ""):
        return []
    return [values]


def flatten_task(task: Dict[str, Any] | None) -> Dict[str, Any]:
    if not isinstance(task, dict):
        return {}
    flat = dict(task)
    data = flat.get("data")
    if isinstance(data, dict):
        for key, value in data.items():
            flat.setdefault(key, value)
    return flat


def is_resource_recheck_task(task: Dict[str, Any] | None) -> bool:
    flat = flatten_task(task)
    task_kind = _clean_text(flat.get("task_kind"))
    signature = _clean_text(flat.get("signature"))
    if task_kind == "resource_recheck":
        return True
    return signature.startswith(_RESOURCE_RECHECK_PREFIX)


def is_resource_recheck_feed_entry(entry: Dict[str, Any] | None) -> bool:
    if not isinstance(entry, dict):
        return False
    event_type = _clean_text(entry.get("type") or entry.get("event_type"))
    if event_type and event_type not in _TASK_FEED_EVENTS:
        return False
    data = entry.get("data")
    if not isinstance(data, dict):
        return False
    if is_resource_recheck_task(data):
        return True
    return _clean_text(data.get("source")) == "resource_learn"


def _resource_recheck_target_label(flat: Dict[str, Any]) -> str:
    target = flat.get("target")
    if isinstance(target, dict):
        label = _clean_text(target.get("label"))
        if label:
            return label

    target_type = _clean_text(flat.get("target_type"))
    target_id = _clean_text(flat.get("target_id"))
    access_point_id = _clean_text(flat.get("access_point_id"))
    capability_id = _clean_text(flat.get("capability_id"))
    recipe_id = _clean_text(flat.get("recipe_id"))
    step_id = _clean_text(flat.get("step_id"))
    surface_label = _clean_text(flat.get("surface_label"))

    if target_type == "surface":
        return surface_label or target_id or "surface"
    if target_type == "runtime_path":
        if recipe_id and step_id:
            return f"{recipe_id}/{step_id}"
        if target_id:
            return target_id
        if capability_id and access_point_id:
            return f"{capability_id} via {access_point_id}"
    if target_type == "access_point":
        return access_point_id or target_id or "access point"
    if target_type == "capability":
        return capability_id or target_id or "capability"
    return target_id or target_type or "resource"


def _build_target(flat: Dict[str, Any]) -> Dict[str, Any]:
    target = dict(flat.get("target") or {})
    target_type = _clean_text(target.get("type") or flat.get("target_type"))
    target_id = _clean_text(target.get("id") or flat.get("target_id"))
    target["type"] = target_type
    target["id"] = target_id

    resource_ids = [
        value
        for value in _list_of_values(target.get("resource_ids") or flat.get("resource_ids"))
        if value is not None and _clean_text(value)
    ]
    resource_id = target.get("resource_id", flat.get("resource_id"))
    if not resource_ids and resource_id is not None and _clean_text(resource_id):
        resource_ids = [resource_id]
    if resource_id is not None and _clean_text(resource_id):
        target.setdefault("resource_id", resource_id)
    if resource_ids:
        target["resource_ids"] = resource_ids

    for key in (
        "access_point_id",
        "capability_id",
        "recipe_id",
        "step_id",
        "step_type",
        "surface_label",
        "surface_kind",
    ):
        value = target.get(key)
        if not _clean_text(value):
            source_value = flat.get(key)
            if _clean_text(source_value):
                target[key] = source_value

    target["label"] = _resource_recheck_target_label(flat)
    return target


def _build_trigger(flat: Dict[str, Any]) -> Dict[str, Any]:
    trigger = dict(flat.get("trigger") or {})
    reasons = _unique_texts(flat.get("reasons") or [])
    kind = (
        _clean_text(trigger.get("kind"))
        or _clean_text(flat.get("reason"))
        or (reasons[0] if reasons else "resource_signal")
    )
    evidence = _unique_texts(trigger.get("evidence") or [])
    if not evidence:
        evidence = [item for item in reasons if item != kind]
    signal_count = _coerce_int(flat.get("signal_count"), 0)
    if signal_count > 1:
        evidence.append(f"signals={signal_count}")
    age_hours = _coerce_float(flat.get("age_hours"), 0.0)
    if age_hours > 0:
        evidence.append(f"stale={int(round(age_hours))}h")
    max_occlusion_score = _coerce_float(flat.get("max_occlusion_score"), 0.0)
    if max_occlusion_score > 0:
        evidence.append(f"occlusion={max_occlusion_score:.2f}")
    surface_kind = _clean_text(flat.get("surface_kind"))
    if surface_kind:
        evidence.append(f"surface_kind={surface_kind}")
    last_seen_ts = _clean_text(flat.get("last_seen_ts"))
    if last_seen_ts:
        evidence.append(f"last_seen={last_seen_ts}")
    trigger["kind"] = kind
    trigger["evidence"] = _unique_texts(evidence)
    return trigger


def _plan_step_kind(step_name: str) -> str:
    step_lower = step_name.lower()
    if "vision" in step_lower:
        return "vision"
    if "overlay" in step_lower or "expanded" in step_lower:
        return "expensive"
    return "cheap"


def _normalize_estimated_cost(cost: Dict[str, Any] | None, *, cost_class: str) -> Dict[str, Any]:
    cost = dict(cost or {})
    return {
        "cost_class": _clean_text(cost.get("cost_class")) or cost_class,
        "tokens": _coerce_int(cost.get("tokens"), 0),
        "gpu_ms": _coerce_int(cost.get("gpu_ms"), 0),
        "network_calls": _coerce_int(cost.get("network_calls"), 0),
        "wallclock_ms": _coerce_int(cost.get("wallclock_ms"), 0),
    }


def _build_cascade_plan(flat: Dict[str, Any]) -> List[Dict[str, Any]]:
    existing = _list_of_dicts(flat.get("cascade_plan"))
    rows: List[Dict[str, Any]] = []
    if existing:
        for item in existing:
            step = _clean_text(item.get("step") or item.get("name") or item.get("id"))
            kind = _clean_text(item.get("kind")) or _plan_step_kind(step)
            row = dict(item)
            row["step"] = step or kind
            row["kind"] = kind
            row["estimated_cost"] = _normalize_estimated_cost(
                item.get("estimated_cost") or item.get("cost") or {},
                cost_class=kind,
            )
            rows.append(row)
        return rows

    contract = dict(flat.get("recheck_contract") or {})
    for step in _unique_texts(contract.get("cheap_checks") or []):
        rows.append({
            "step": step,
            "kind": "cheap",
            "estimated_cost": _normalize_estimated_cost({}, cost_class="cheap"),
        })
    for step in _unique_texts(contract.get("expensive_probes") or []):
        kind = _plan_step_kind(step)
        rows.append({
            "step": step,
            "kind": kind,
            "estimated_cost": _normalize_estimated_cost({}, cost_class=kind),
        })

    if rows:
        return rows

    return [{
        "step": "cheap_first",
        "kind": "cheap",
        "estimated_cost": _normalize_estimated_cost({}, cost_class="cheap"),
    }]


def _normalize_used_steps(values: Any) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for item in _list_of_dicts(values):
        step = _clean_text(item.get("step") or item.get("name") or item.get("id"))
        kind = _clean_text(item.get("kind")) or _plan_step_kind(step)
        row = dict(item)
        row["step"] = step or kind
        row["kind"] = kind
        rows.append(row)
    return rows


def _normalize_llm_calls(values: Any) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for item in _list_of_dicts(values):
        row = dict(item)
        row["model"] = _clean_text(item.get("model"))
        row["tokens_in"] = _coerce_int(item.get("tokens_in"), 0)
        row["tokens_out"] = _coerce_int(item.get("tokens_out"), 0)
        row["latency_ms"] = _coerce_int(item.get("latency_ms"), 0)
        row["decided"] = _clean_text(item.get("decided"))
        rows.append(row)
    return rows


def _plan_cost_class(plan: List[Dict[str, Any]]) -> str:
    kinds = [_clean_text(item.get("kind")) for item in plan if _clean_text(item.get("kind"))]
    if not kinds:
        return "cheap"
    if "vision" in kinds:
        return "vision"
    if any(kind != "cheap" for kind in kinds):
        return "expensive"
    return "cheap"


def _build_estimated_cost(flat: Dict[str, Any], plan: List[Dict[str, Any]]) -> Dict[str, Any]:
    provided = flat.get("estimated_cost")
    if isinstance(provided, dict) and provided:
        return _normalize_estimated_cost(provided, cost_class=_plan_cost_class(plan))

    total_tokens = 0
    total_gpu_ms = 0
    total_network_calls = 0
    total_wallclock_ms = 0
    for item in plan:
        estimated = _normalize_estimated_cost(
            item.get("estimated_cost") or {},
            cost_class=_clean_text(item.get("kind")) or "cheap",
        )
        total_tokens += estimated["tokens"]
        total_gpu_ms += estimated["gpu_ms"]
        total_network_calls += estimated["network_calls"]
        total_wallclock_ms += estimated["wallclock_ms"]
    return {
        "cost_class": _plan_cost_class(plan),
        "tokens": total_tokens,
        "gpu_ms": total_gpu_ms,
        "network_calls": total_network_calls,
        "wallclock_ms": total_wallclock_ms,
    }


def _build_actual_cost(flat: Dict[str, Any], estimated_cost: Dict[str, Any]) -> Dict[str, Any]:
    actual = dict(flat.get("actual_cost") or {})
    actual.setdefault("estimated_tokens", estimated_cost.get("tokens", 0))
    actual.setdefault("estimated_gpu_ms", estimated_cost.get("gpu_ms", 0))
    actual.setdefault("estimated_network_calls", estimated_cost.get("network_calls", 0))
    actual.setdefault("estimated_wallclock_ms", estimated_cost.get("wallclock_ms", 0))
    actual["tokens"] = _coerce_int(actual.get("tokens"), 0)
    actual["gpu_ms"] = _coerce_int(actual.get("gpu_ms"), 0)
    actual["network_calls"] = _coerce_int(actual.get("network_calls"), 0)
    actual["wallclock_ms"] = _coerce_int(actual.get("wallclock_ms"), 0)
    return actual


def _plan_summary(plan: List[Dict[str, Any]]) -> str:
    kinds = [_clean_text(item.get("kind")) for item in plan if _clean_text(item.get("kind"))]
    if not kinds:
        return "cheap-first"
    if all(kind == "cheap" for kind in kinds):
        return "cheap-only"
    first_non_cheap = next((kind for kind in kinds if kind != "cheap"), "expensive")
    if any(kind == "cheap" for kind in kinds):
        return f"cheap-first -> {first_non_cheap}"
    return f"{first_non_cheap}-only"


def _first_llm_model(flat: Dict[str, Any], llm_calls: List[Dict[str, Any]], used_steps: List[Dict[str, Any]]) -> str:
    for row in llm_calls:
        model = _clean_text(row.get("model"))
        if model:
            return model
    for row in used_steps:
        model = _clean_text(row.get("model"))
        if model:
            return model
    return _clean_text(flat.get("model"))


def _build_compact_body(
    flat: Dict[str, Any],
    trigger: Dict[str, Any],
    plan: List[Dict[str, Any]],
    actual_cost: Dict[str, Any],
    llm_calls: List[Dict[str, Any]],
    used_steps: List[Dict[str, Any]],
) -> str:
    parts: List[str] = []
    kind = _clean_text(trigger.get("kind"))
    if kind:
        parts.append(f"trigger:{kind}")
    summary = _plan_summary(plan)
    if summary:
        parts.append(summary)
    wallclock_ms = _coerce_int(actual_cost.get("wallclock_ms"), 0)
    if wallclock_ms > 0:
        parts.append(f"{wallclock_ms}ms")
    model = _first_llm_model(flat, llm_calls, used_steps)
    result = _clean_text(flat.get("result"))
    if model:
        parts.append(model)
    elif result:
        parts.append("no LLM")
    if result:
        parts.append(f"result:{result.replace('_', ' ')}")
    if bool(flat.get("repair_scheduled")):
        parts.append("repair scheduled")
    return " | ".join(parts)


def build_resource_recheck_task_fields(task: Dict[str, Any] | None) -> Dict[str, Any]:
    flat = flatten_task(task)
    if not is_resource_recheck_task(flat):
        return {}

    target = _build_target(flat)
    trigger = _build_trigger(flat)
    cascade_plan = _build_cascade_plan(flat)
    estimated_cost = _build_estimated_cost(flat, cascade_plan)
    fields = {
        "target": target,
        "trigger": trigger,
        "cascade_plan": cascade_plan,
        "cascade_used": _normalize_used_steps(flat.get("cascade_used")),
        "llm_calls": _normalize_llm_calls(flat.get("llm_calls")),
        "estimated_cost": estimated_cost,
        "actual_cost": _build_actual_cost(flat, estimated_cost),
        "result": _clean_text(flat.get("result")),
        "repair_scheduled": bool(flat.get("repair_scheduled")),
        "ttl_days": max(1, _coerce_int(flat.get("ttl_days"), _RESOURCE_RECHECK_TTL_DAYS)),
    }
    return fields


def normalize_task_for_visibility(task: Dict[str, Any] | None) -> Dict[str, Any]:
    flat = flatten_task(task)
    if not flat:
        return {}

    normalized = dict(flat)
    if not is_resource_recheck_task(flat):
        normalized.setdefault("is_resource_recheck", False)
        return normalized

    fields = build_resource_recheck_task_fields(flat)
    normalized.update(fields)
    normalized["is_resource_recheck"] = True
    normalized["target_label"] = fields["target"].get("label", "")
    normalized["trigger_label"] = fields["trigger"].get("kind", "")
    normalized["plan_summary"] = _plan_summary(fields["cascade_plan"])
    normalized["compact_title"] = f"Recheck {normalized['target_label'] or 'resource'}"
    normalized["compact_body"] = _build_compact_body(
        normalized,
        fields["trigger"],
        fields["cascade_plan"],
        fields["actual_cost"],
        fields["llm_calls"],
        fields["cascade_used"],
    )
    return normalized
