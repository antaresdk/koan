"""Background autonomy step — invoked from `_do_housekeep`.

Gated by feature flag ``ENABLE_WORLD_AUTONOMY``. When enabled, runs:

1. ``inventory_bootstrap`` — once per process (idempotent regardless,
   but we skip after first success to avoid scanning sources every cycle).
2. ``episode_compressor.compress`` over the live ``signal_window`` slice
   (last 1 hour). Requires ``ENABLE_SIGNAL_WINDOW`` to also be on.
3. ``consolidate_facts.consolidate`` over accumulated episodes so
    ``world_fact`` becomes populated automatically.
4. ``housekeep_world_facts`` — decay confidence, prune stale unused.
5. ``gap_detector.detect_gaps`` — add curiosity candidates.

All errors are isolated; failures of one step never break housekeep.

The wiring intentionally lives outside ``mode_registry`` for the first
landing — it piggy-backs on the existing ``housekeep`` cadence so we
don't need a new background scheduler entry, mode dropdown, or
heartbeat plumbing. A future migration can promote any of the four
steps into a standalone ModeHandler if cadence needs to differ.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Mapping


def _run_inventory_bootstrap(em, log) -> None:
    try:
        from autonomy.inventory_bootstrap import bootstrap

        # Minimal source set: read installed_programs + active windows
        # via tools_manager helpers when available. We keep the source
        # surface tiny on purpose — bootstrap is idempotent and adding
        # noisy sources risks polluting inventory. Operators wire richer
        # sources via plugin/manager extensions.
        sources: Dict[str, Any] = {}
        result = bootstrap(
            sources,
            add_entry=em.add_entry,
            list_entries=em.list_entries,
            update_entry=em.update_entry,
        )
        log.ok(
            "autonomy",
            f"inventory_bootstrap: added={len(result.added)} "
            f"updated={len(result.updated)} errors={len(result.errors)}",
        )
    except Exception as exc:
        log.warn("autonomy", f"inventory_bootstrap failed: {exc}")


def _build_llm_summarize(llm_provider):
    """Return a (session, rule_summary) -> str callable, or None."""
    if llm_provider is None:
        return None

    def _summarize(session, rule_summary: str) -> str:
        # Compact event view: kind + process — keeps prompt under ~500 tokens
        lines = []
        for ev in session[:80]:  # hard cap
            proc = (ev.get("payload") or {}).get("process") or ""
            lines.append(f"- {ev.get('kind', '?')}{(' ' + proc) if proc else ''}")
        events_blob = "\n".join(lines)
        prompt = (
            "Опиши одной-двумя фразами, чем занимался пользователь в этой сессии. "
            "Не добавляй вводных фраз. Опирайся на типы событий и процессы.\n\n"
            f"Эвристическое резюме: {rule_summary}\n\n"
            f"События:\n{events_blob}\n"
        )
        try:
            return str(llm_provider.complete(prompt, max_tokens=120) or "").strip()
        except Exception:
            try:
                return str(llm_provider.generate(prompt) or "").strip()
            except Exception:
                return ""

    return _summarize


def _run_episode_compressor(em, signal_window, log, llm_provider=None) -> None:
    if signal_window is None:
        return
    try:
        from autonomy.episode_compressor import compress

        # Take the last hour of signals.
        try:
            now_ts = signal_window.now()  # type: ignore[attr-defined]
        except Exception:
            try:
                events_tail = list(getattr(signal_window, "events", []) or [])
                now_ts = float(events_tail[-1].ts) if events_tail else 0.0
            except Exception:
                import time as _t
                now_ts = _t.time()
        events = list(signal_window.range(now_ts - 3600, now_ts))
        if not events:
            return
        result = compress(
            events, add_entry=em.add_entry,
            list_entries=getattr(em, "list_entries", None),
            llm_summarize=_build_llm_summarize(llm_provider),
        )
        log.ok(
            "autonomy",
            f"episode_compressor: episodes={len(result.episode_ids)} "
            f"blockers={result.blocker_episodes} skipped={result.skipped_events}",
        )
    except Exception as exc:
        log.warn("autonomy", f"episode_compressor failed: {exc}")


def _run_consolidate_facts(em, log) -> None:
    try:
        from autonomy.consolidate_facts import consolidate

        episodes = list((em.list_entries("episode", fields=["*"]) or {}).get("items", []))
        if not episodes:
            return
        result = consolidate(
            episodes,
            add_entry=em.add_entry,
            list_entries=em.list_entries,
            update_entry=em.update_entry,
        )
        log.ok(
            "autonomy",
            f"consolidate_facts: added={len(result.added)} "
            f"updated={len(result.updated)} skipped={result.skipped}",
        )
    except Exception as exc:
        log.warn("autonomy", f"consolidate_facts failed: {exc}")


def _run_housekeep_world_facts(em, log) -> None:
    try:
        from autonomy.housekeep_world_facts import housekeep_world_facts

        result = housekeep_world_facts(
            list_entries=em.list_entries,
            update_entry=em.update_entry,
            delete_entry=em.remove_entry,
        )
        log.ok(
            "autonomy",
            f"housekeep_world_facts: decayed={len(result.decayed)} "
            f"pruned={len(result.pruned)} protected={len(result.protected)}",
        )
    except Exception as exc:
        log.warn("autonomy", f"housekeep_world_facts failed: {exc}")


def _run_gap_detector(em, log) -> None:
    try:
        from autonomy.gap_detector import detect_gaps

        result = detect_gaps(
            list_entries=em.list_entries,
            add_entry=em.add_entry,
        )
        log.ok(
            "autonomy",
            f"gap_detector: added={len(result.added)} skipped={result.skipped}",
        )
    except Exception as exc:
        log.warn("autonomy", f"gap_detector failed: {exc}")


def _find_runtime_service_config(em) -> dict | None:
    try:
        items = (em.list_entries("service_config", limit=200, fields=["*"]) or {}).get("items", [])
    except Exception:
        return None
    for item in items:
        data = item.get("data") or {}
        if data.get("service") == "runtime" or item.get("title") == "runtime":
            return item
    return None


def _load_curiosity_runtime_state(em) -> dict:
    from autonomy.curiosity import DEFAULT_DAILY_BUDGET

    runtime_entry = _find_runtime_service_config(em)
    runtime_data = dict((runtime_entry or {}).get("data") or {})
    raw_curiosity = runtime_data.get("curiosity")
    if not isinstance(raw_curiosity, Mapping):
        metadata = runtime_data.get("metadata") or {}
        raw_curiosity = metadata.get("curiosity") if isinstance(metadata, Mapping) else {}
    if not isinstance(raw_curiosity, Mapping):
        raw_curiosity = {}

    daily_budget = {key: int(value) for key, value in DEFAULT_DAILY_BUDGET.items()}
    raw_daily_budget = raw_curiosity.get("daily_budget")
    if isinstance(raw_daily_budget, Mapping):
        for key in tuple(daily_budget.keys()):
            if key not in raw_daily_budget:
                continue
            try:
                daily_budget[key] = max(0, int(raw_daily_budget[key]))
            except Exception:
                continue

    today = datetime.now(timezone.utc).date().isoformat()
    used_budget = {key: 0 for key in daily_budget.keys()}
    raw_budget_state = raw_curiosity.get("budget_state")
    if isinstance(raw_budget_state, Mapping) and raw_budget_state.get("day") == today:
        raw_used = raw_budget_state.get("used")
        if isinstance(raw_used, Mapping):
            for key in tuple(used_budget.keys()):
                try:
                    used_budget[key] = max(0, int(raw_used.get(key, 0)))
                except Exception:
                    used_budget[key] = 0

    max_probes_per_cycle = 3
    try:
        max_probes_per_cycle = max(1, int(raw_curiosity.get("max_probes_per_cycle", 3)))
    except Exception:
        max_probes_per_cycle = 3

    return {
        "entry": runtime_entry,
        "runtime_data": runtime_data,
        "curiosity_data": dict(raw_curiosity),
        "enabled": bool(raw_curiosity.get("enabled", False)),
        "policy": dict(raw_curiosity.get("policy") or {}),
        "daily_budget": daily_budget,
        "used_budget": used_budget,
        "today": today,
        "max_probes_per_cycle": max_probes_per_cycle,
    }


def _persist_curiosity_runtime_state(em, state: Mapping[str, Any]) -> None:
    entry = state.get("entry")
    payload = dict(state.get("runtime_data") or {})
    curiosity_data = dict(state.get("curiosity_data") or {})
    curiosity_data["budget_state"] = {
        "day": state.get("today"),
        "used": dict(state.get("used_budget") or {}),
    }
    payload.setdefault("service", "runtime")
    payload["curiosity"] = curiosity_data
    description = (entry or {}).get("description") or "Runtime autonomy config"
    if entry is None:
        em.add_entry("service_config", "runtime", description, payload)
    else:
        em.update_entry(
            "service_config",
            int(entry["id"]),
            title="runtime",
            description=description,
            data=payload,
        )


def _curiosity_candidate_requires_write(candidate: Mapping[str, Any]) -> bool:
    data = candidate.get("data") or {}
    if data.get("requires_write") or data.get("write_required"):
        return True
    read_only = data.get("read_only")
    if read_only is False:
        return True
    if isinstance(read_only, str) and read_only.strip().lower() in {"false", "0", "no"}:
        return True
    probe_mode = str(data.get("probe_mode") or "").strip().lower()
    return probe_mode in {"write", "write_only", "mutating"}


def _normalise_curiosity_policy_values(values: Any) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple, set)):
        return ()
    normalised = []
    for value in values:
        text = str(value or "").strip().lower()
        if text:
            normalised.append(text)
    return tuple(normalised)


def _curiosity_policy_block_reason(candidate: Mapping[str, Any], policy: Mapping[str, Any]) -> str | None:
    if _curiosity_candidate_requires_write(candidate):
        return "write_required"

    data = candidate.get("data") or {}
    subject = str(data.get("subject") or "").strip().lower()
    gap_kind = str(data.get("gap_kind") or "").strip().lower()

    deny_gap_kinds = set(_normalise_curiosity_policy_values(policy.get("deny_gap_kinds")))
    if gap_kind and gap_kind in deny_gap_kinds:
        return "gap_kind_denied"

    deny_subject_prefixes = _normalise_curiosity_policy_values(policy.get("deny_subject_prefixes"))
    if subject and any(subject.startswith(prefix) for prefix in deny_subject_prefixes):
        return "subject_denied"

    allow_subject_prefixes = _normalise_curiosity_policy_values(policy.get("allow_subject_prefixes"))
    if allow_subject_prefixes and (not subject or not any(subject.startswith(prefix) for prefix in allow_subject_prefixes)):
        return "subject_not_allowlisted"

    return None


def _push_curiosity_feed(engine, *, title: str, body: str, data: Mapping[str, Any]) -> None:
    push_feed = getattr(engine, "_push_feed", None)
    if not callable(push_feed):
        return
    try:
        push_feed(
            "runtime_event",
            title,
            body,
            data=dict(data or {}),
            source="curiosity",
        )
    except Exception:
        pass


def _mirror_curiosity_outcome_to_signal_window(
    engine,
    *,
    outcome: Any,
    candidate_data: Mapping[str, Any],
    probe_source: str,
) -> None:
    """Mirror each curiosity probe outcome into the live ``signal_window``.

    This closes the phase-8 end-to-end read-only execution path: probe
    outcomes flow back into the canonical autonomy signal stream as
    ``external_signal`` events with ``source=curiosity``, where they can
    be picked up by ``episode_compressor`` and ``consolidate_facts`` like
    any other phase-2 raw event.
    """
    sw = getattr(engine, "signal_window", None) or getattr(engine, "_signal_window", None)
    if sw is None:
        return
    write = getattr(sw, "write", None)
    if not callable(write):
        return
    now = getattr(sw, "now", None)
    try:
        ts = float(now()) if callable(now) else 0.0
    except Exception:
        ts = 0.0
    if ts <= 0.0:
        try:
            ts = datetime.now(timezone.utc).timestamp()
        except Exception:
            ts = 0.0
    notes = str(getattr(outcome, "notes", "") or "")[:240]
    payload = {
        "kind": "curiosity_probe",
        "source": "curiosity",
        "subject": str(candidate_data.get("subject") or ""),
        "gap_kind": str(candidate_data.get("gap_kind") or ""),
        "outcome": str(getattr(outcome, "outcome", "") or ""),
        "candidate_id": int(getattr(outcome, "candidate_id", 0) or 0),
        "probe_source": str(probe_source or ""),
        "notes": notes,
    }
    try:
        write(
            "external_signal",
            ts,
            "host",
            payload,
            {"source": "curiosity", "probe_source": str(probe_source or "")},
        )
    except Exception:
        # Signal_window is best-effort — never break curiosity loop on
        # write/policy errors.
        pass


def _parse_curiosity_subject(candidate: Mapping[str, Any]) -> dict[str, str]:
    data = candidate.get("data") or {}
    subject = str(data.get("subject") or "").strip()
    parsed = {
        "raw": subject,
        "query": subject,
        "predicate_hint": "",
        "resource_key": "",
    }
    if subject.startswith("inventory:"):
        parts = subject.split(":", 2)
        parsed["query"] = parts[-1].strip() if parts else subject
        return parsed
    if subject.startswith("resource:"):
        parsed["query"] = subject.split(":", 1)[1].strip()
        parsed["resource_key"] = parsed["query"]
        return parsed
    if subject.startswith("topic:"):
        parsed["query"] = subject.split(":", 1)[1].strip()
        return parsed
    if "/" in subject:
        left, right = subject.split("/", 1)
        parsed["query"] = left.strip()
        parsed["predicate_hint"] = right.strip()
    return parsed


def _build_default_curiosity_probe_fn(engine, em):
    try:
        from autonomy.curiosity import ProbeOutcome
        from runtime_projections import (
            aggregate_by_access_point,
            aggregate_by_blocker,
            aggregate_by_runtime_path,
            iter_observations,
            list_unstable_access_points,
            list_unstable_runtime_paths,
        )
        from autonomy.world_tools import (
            episodes_for_subject,
            inventory_lookup,
            world_context_for,
            world_facts_about,
        )
    except Exception:
        return None

    def _resource_status_matches(status: Mapping[str, Any], subject: str) -> bool:
        subject_text = str(subject or "").strip().lower()
        if not subject_text.startswith("resource:"):
            return False
        suffix = subject_text.split(":", 1)[1].strip()
        if ":" in suffix:
            return False
        status_id = str(status.get("id") or "").strip().lower()
        if status_id and suffix == status_id:
            return True
        candidates = (
            status.get("label"),
            status.get("domain"),
            status.get("service_type"),
            status.get("selected_access_point_id"),
            status.get("selected_transport"),
            status.get("selected_client"),
        )
        for candidate_value in candidates:
            text = str(candidate_value or "").strip().lower()
            if not text:
                continue
            if subject_text == text or suffix == text:
                return True
        return False

    def _resource_status_notes(status: Mapping[str, Any], subject: str) -> str:
        label = str(status.get("label") or status.get("domain") or subject or "resource").strip()
        enabled = "yes" if bool(status.get("enabled", True)) else "no"
        has_credentials = "yes" if bool(status.get("has_credentials", False)) else "no"
        access_points = int(status.get("access_points_count", 0) or 0)
        selected = str(status.get("selected_access_point_id") or "").strip() or "none"
        transport = str(status.get("selected_transport") or "").strip() or "unknown"
        client = str(status.get("selected_client") or "").strip() or "unknown"
        return (
            f"resource={label}; enabled={enabled}; creds={has_credentials}; "
            f"access_points={access_points}; selected={selected}; "
            f"transport={transport}; client={client}"
        )

    def _resource_subject_id(subject: str) -> int:
        suffix = str(subject or "").strip().lower().split(":", 1)[1].strip()
        resource_id = suffix.split(":", 1)[0].strip()
        try:
            return int(resource_id)
        except Exception:
            return 0

    def _resource_subject_access_point(subject: str) -> str:
        subject_text = str(subject or "").strip()
        if not subject_text.startswith("resource:"):
            return ""
        suffix = subject_text.split(":", 1)[1].strip()
        if ":" not in suffix:
            return ""
        return subject_text

    def _access_point_matches(point: Mapping[str, Any], subject: str) -> bool:
        subject_text = str(subject or "").strip().lower()
        access_point_id = str(point.get("access_point_id") or "").strip().lower()
        if not access_point_id:
            return False
        return subject_text == access_point_id

    def _access_point_notes(point: Mapping[str, Any]) -> str:
        access_point_id = str(point.get("access_point_id") or "").strip() or "unknown"
        resource_id = int(point.get("resource_id", 0) or 0)
        enabled = "yes" if bool(point.get("enabled", True)) else "no"
        transport = str(point.get("transport") or "").strip() or "unknown"
        client = str(point.get("client") or "").strip() or "unknown"
        device_id = str(point.get("device_id") or "").strip() or "unknown"
        return (
            f"access_point={access_point_id}; resource_id={resource_id}; enabled={enabled}; "
            f"transport={transport}; client={client}; device={device_id}"
        )

    def _resource_content_probe(candidate_id: int, subject: str, rc: Any) -> ProbeOutcome | None:
        def _resource_state_outcome(prefix: str, result_obj: Any, *, allow_error: bool = False) -> tuple[ProbeOutcome | None, int]:
            status_value = str(
                getattr(getattr(result_obj, "status", None), "value", getattr(result_obj, "status", "error"))
                or "error"
            ).strip() or "error"
            content = dict(getattr(result_obj, "content", {}) or {})
            items = list(content.get("items") or getattr(result_obj, "items", []) or [])
            page_info = dict(content.get("page_info") or {})
            page_hint = str(content.get("page_hint") or page_info.get("page_hint") or "unknown").strip() or "unknown"
            page_title = str(page_info.get("title") or content.get("title") or "").strip() or "unknown"
            has_text = "yes" if str(content.get("text") or "").strip() else "no"
            error_text = str(getattr(result_obj, "error", "") or "").strip()
            if status_value == "error":
                if not allow_error:
                    return None, -1
                has_error_signal = bool(items or error_text or has_text == "yes" or page_hint != "unknown" or page_title != "unknown")
                if not has_error_signal:
                    return None, -1
            elif status_value not in {"available", "connected", "auth_required", "no_credentials"}:
                return None, -1
            error_suffix = f"; error={error_text[:120]}" if status_value == "error" and error_text else ""
            status_score = {
                "available": 3,
                "connected": 3,
                "auth_required": 2,
                "no_credentials": 2,
                "error": 0,
            }.get(status_value, 0)
            info_score = status_score
            if items:
                info_score += 2
            if page_hint != "unknown":
                info_score += 2
            if page_title != "unknown":
                info_score += 1
            if has_text == "yes":
                info_score += 1
            if error_text:
                info_score += 1
            return (
                ProbeOutcome(
                    candidate_id=candidate_id,
                    outcome="info_gained",
                    notes=(
                        f"{prefix}={label}; status={status_value}; items={len(items)}; "
                        f"page_hint={page_hint}; page_title={page_title}; text={has_text}{error_suffix}"
                    )[:500],
                ),
                info_score,
            )

        if not subject.startswith("resource:"):
            return None
        fetch_content = getattr(rc, "fetch_content", None)
        check_resource = getattr(rc, "check", None)
        if not callable(fetch_content) and not callable(check_resource):
            return None
        subject_access_point = _resource_subject_access_point(subject)
        label = ""
        url = ""
        if subject_access_point:
            resolve_target = getattr(rc, "resolve_resource_target", None)
            if not callable(resolve_target):
                return None
            try:
                resolved_target = dict(resolve_target(access_point_id=subject_access_point) or {})
            except Exception:
                resolved_target = {}
            if not bool(resolved_target.get("success", False)):
                return None
            url = str(resolved_target.get("url") or "").strip()
            label = str(resolved_target.get("label") or subject_access_point or "resource").strip()
        else:
            resolve_resource = getattr(rc, "resolve_resource", None)
            resource_id = _resource_subject_id(subject)
            if resource_id <= 0:
                return None
            resource = {}
            if callable(resolve_resource):
                try:
                    resource = dict(resolve_resource(resource_id) or {})
                except Exception:
                    resource = {}
            if resource:
                url = str(resource.get("inbox_url") or resource.get("url") or "").strip()
                label = str(resource.get("label") or subject or "resource").strip()
            else:
                resolve_target = getattr(rc, "resolve_resource_target", None)
                if not callable(resolve_target):
                    return None
                try:
                    resolved_target = dict(resolve_target(resource_id=resource_id) or {})
                except Exception:
                    resolved_target = {}
                if not bool(resolved_target.get("success", False)):
                    return None
                url = str(resolved_target.get("url") or "").strip()
                label = str(resolved_target.get("label") or subject or "resource").strip()
        if not url:
            return None
        label = label or "resource"
        result = None
        if callable(fetch_content):
            try:
                result = fetch_content(url, label=label)
            except Exception:
                result = None
        if not bool(getattr(result, "ok", False)):
            fetch_outcome, fetch_score = _resource_state_outcome("resource_fetch", result, allow_error=True)
            if callable(check_resource):
                try:
                    check_result = check_resource(url, label=label)
                except Exception:
                    check_result = None
                check_outcome, check_score = _resource_state_outcome("resource_check", check_result, allow_error=True)
                if check_outcome is not None and check_score >= fetch_score:
                    return check_outcome
            return fetch_outcome
        content = dict(getattr(result, "content", {}) or {})
        items = list(content.get("items") or getattr(result, "items", []) or [])
        navigation = list(content.get("navigation") or [])
        page_info = dict(content.get("page_info") or {})
        page_hint = str(content.get("page_hint") or page_info.get("page_hint") or "unknown").strip() or "unknown"
        page_title = str(page_info.get("title") or "").strip() or "unknown"
        has_text = "yes" if str(content.get("text") or "").strip() else "no"
        return ProbeOutcome(
            candidate_id=candidate_id,
            outcome="info_gained",
            notes=(
                f"resource_content={label}; content_items={len(items)}; navigation={len(navigation)}; "
                f"page_hint={page_hint}; page_title={page_title}; text={has_text}"
            )[:500],
        )

    def _summarise_counts(counts: Mapping[str, Any], *, limit: int = 4) -> str:
        rows: list[tuple[str, int]] = []
        for key, value in dict(counts or {}).items():
            text = str(key or "").strip()
            if not text:
                continue
            try:
                count = int(value or 0)
            except Exception:
                count = 0
            rows.append((text, count))
        rows.sort(key=lambda item: (-item[1], item[0]))
        return ",".join(f"{key}:{count}" for key, count in rows[:limit]) or "none"

    def _merge_probe_outcomes(primary: ProbeOutcome | None, secondary: ProbeOutcome | None) -> ProbeOutcome | None:
        if primary is not None and secondary is not None:
            if primary.outcome == "info_gained" and secondary.outcome == "info_gained":
                merged_notes = f"{primary.notes} || {secondary.notes}".strip()
                return primary.__class__(
                    candidate_id=primary.candidate_id,
                    outcome="info_gained",
                    notes=merged_notes[:500],
                )
            if primary.outcome == "info_gained":
                return primary
            return secondary
        if primary is not None:
            return primary
        if secondary is not None:
            return secondary
        return None

    def _resource_local_probe(candidate_id: int, subject: str) -> ProbeOutcome | None:
        if not subject.startswith("resource:"):
            return None
        resource_id = _resource_subject_id(subject)
        if resource_id <= 0:
            return None
        subject_access_point = _resource_subject_access_point(subject)
        subject_access_point_lower = subject_access_point.lower()

        matching_nodes = []
        for node in _graph_items("resource_nodes"):
            data = node.get("data") or {}
            node_id = str(data.get("node_id") or data.get("target_ref") or "").strip()
            if node_id == subject:
                matching_nodes.append(node)

        matching_edges = []
        for edge in _graph_items("resource_edges"):
            data = edge.get("data") or {}
            source_node_id = str(data.get("source_node_id") or "").strip()
            target_node_id = str(data.get("target_node_id") or data.get("target_ref") or "").strip()
            if source_node_id == subject or target_node_id == subject:
                matching_edges.append(edge)

        observation_count = 0
        access_points: list[str] = []
        capabilities: list[str] = []
        for obs in iter_observations(em):
            if not isinstance(obs, Mapping):
                continue
            try:
                current_resource_id = int(obs.get("resource_id") or 0)
            except Exception:
                current_resource_id = 0
            if current_resource_id != resource_id:
                continue
            access_point_id = str(obs.get("access_point_id") or "").strip()
            if subject_access_point and access_point_id.lower() != subject_access_point_lower:
                continue
            observation_count += 1
            if access_point_id:
                access_points.append(access_point_id)
            text = str(obs.get("capability_id") or "").strip()
            if text:
                capabilities.append(text)

        if not matching_nodes and not matching_edges and observation_count <= 0:
            return None

        try:
            blocker_counts = aggregate_by_blocker(
                em,
                resource_id=resource_id,
                access_point_id=subject_access_point or None,
            )
        except Exception:
            blocker_counts = {}
        try:
            access_point_aggregates = aggregate_by_access_point(em, resource_id=resource_id)
        except Exception:
            access_point_aggregates = {}
        try:
            unstable_access_points = list_unstable_access_points(
                em,
                resource_id=resource_id,
                min_attempts=2,
                max_success_rate=0.95,
            )
        except Exception:
            unstable_access_points = []
        if subject_access_point:
            unstable_access_points = [
                row for row in unstable_access_points
                if str(row.get("access_point_id") or "").strip().lower() == subject_access_point_lower
            ]

        access_point_summary = ",".join(sorted({item for item in access_points if item})[:4]) or "none"
        capability_summary = ",".join(sorted({item for item in capabilities if item})[:4]) or "none"
        blocker_summary = _summarise_counts(blocker_counts)
        top_unstable = dict(unstable_access_points[0] or {}) if unstable_access_points else {}
        unstable_access_point = str(top_unstable.get("access_point_id") or "none")
        unstable_reasons = _summarise_counts(top_unstable.get("controlled_fail_reasons") or {})
        if subject_access_point:
            aggregate_access_points = 1 if dict(access_point_aggregates or {}).get(subject_access_point) else 0
        else:
            aggregate_access_points = len([key for key in access_point_aggregates.keys() if str(key or "").strip()])
        return ProbeOutcome(
            candidate_id=candidate_id,
            outcome="info_gained",
            notes=(
                f"resource_subject={subject}; graph_nodes={len(matching_nodes)}; "
                f"graph_edges={len(matching_edges)}; observations={observation_count}; "
                f"access_points={access_point_summary}; capabilities={capability_summary}; "
                f"aggregate_access_points={aggregate_access_points}; blockers={blocker_summary}; "
                f"unstable_access_point={unstable_access_point}; unstable_reasons={unstable_reasons}"
            )[:500],
        )

    def _graph_items(type_id: str) -> list[dict[str, Any]]:
        try:
            return [
                dict(item)
                for item in (em.list_entries(type_id, fields=["*"]) or {}).get("items", [])
                if isinstance(item, Mapping)
            ]
        except Exception:
            return []

    def _graph_probe(candidate_id: int, subject: str) -> ProbeOutcome | None:
        if not subject.startswith(("surface:", "runtime_path:")):
            return None

        matching_nodes = []
        for node in _graph_items("resource_nodes"):
            data = node.get("data") or {}
            node_id = str(data.get("node_id") or data.get("target_ref") or "").strip()
            if node_id == subject:
                matching_nodes.append(node)

        matching_edges = []
        for edge in _graph_items("resource_edges"):
            data = edge.get("data") or {}
            target_node_id = str(data.get("target_node_id") or data.get("target_ref") or "").strip()
            source_node_id = str(data.get("source_node_id") or "").strip()
            if target_node_id == subject or source_node_id == subject:
                matching_edges.append(edge)

        if not matching_nodes and not matching_edges:
            return None

        source_refs: list[str] = []
        edge_kinds: list[str] = []
        node_kind = subject.split(":", 1)[0]
        for node in matching_nodes:
            data = node.get("data") or {}
            node_kind = str(data.get("node_kind") or node_kind or "").strip() or node_kind
            source_node_ids = data.get("source_node_ids") or []
            if isinstance(source_node_ids, (list, tuple)):
                for item in source_node_ids:
                    text = str(item or "").strip()
                    if text:
                        source_refs.append(text)
            node_edge_kinds = data.get("edge_kinds") or []
            if isinstance(node_edge_kinds, (list, tuple)):
                for item in node_edge_kinds:
                    text = str(item or "").strip()
                    if text:
                        edge_kinds.append(text)

        for edge in matching_edges:
            data = edge.get("data") or {}
            text = str(data.get("source_node_id") or "").strip()
            if text:
                source_refs.append(text)
            text = str(data.get("edge_kind") or "").strip()
            if text:
                edge_kinds.append(text)

        source_summary = ",".join(sorted({item for item in source_refs if item})[:4]) or "none"
        edge_summary = ",".join(sorted({item for item in edge_kinds if item})[:4]) or "none"
        return ProbeOutcome(
            candidate_id=candidate_id,
            outcome="info_gained",
            notes=(
                f"graph_subject={subject}; kind={node_kind}; nodes={len(matching_nodes)}; "
                f"edges={len(matching_edges)}; sources={source_summary}; edge_kinds={edge_summary}"
            )[:500],
        )

    def _observation_probe(candidate_id: int, subject: str) -> ProbeOutcome | None:
        if subject.startswith("runtime_path:"):
            path_id = subject.split(":", 1)[1].strip()
            try:
                bucket = dict((aggregate_by_runtime_path(em) or {}).get(path_id) or {})
            except Exception:
                bucket = {}
            if bucket:
                try:
                    unstable_rows = list_unstable_runtime_paths(
                        em,
                        min_attempts=2,
                        max_success_rate=0.95,
                        max_recovery_success_rate=1.0,
                    )
                except Exception:
                    unstable_rows = []
                unstable_match = next((row for row in unstable_rows if row.get("path_id") == path_id), None)
                blocker_summary = _summarise_counts(bucket.get("blocker_kinds") or {})
                fail_reason_summary = _summarise_counts(bucket.get("controlled_fail_reasons") or {})
                return ProbeOutcome(
                    candidate_id=candidate_id,
                    outcome="info_gained",
                    notes=(
                        f"observation_subject={subject}; attempts={int(bucket.get('attempts', 0) or 0)}; "
                        f"success_rate={float(bucket.get('success_rate', 0.0) or 0.0):.2f}; "
                        f"blockers={int(bucket.get('blocker_count', 0) or 0)}; "
                        f"access_point={str(bucket.get('access_point_id') or 'unknown')}; "
                        f"capability={str(bucket.get('capability_id') or 'unknown')}; "
                        f"unstable={'yes' if unstable_match else 'no'}; "
                        f"blocker_kinds={blocker_summary}; "
                        f"controlled_fail_reasons={fail_reason_summary}"
                    )[:500],
                )
            return ProbeOutcome(
                candidate_id=candidate_id,
                outcome="no_change",
                notes=f"observation_subject={subject}; matches=0",
            )

        if subject.startswith("surface:"):
            surface_key = subject.split(":", 1)[1].strip().lower()
            matches = 0
            blocker_kinds: list[str] = []
            access_points: list[str] = []
            aggregate_blocker_counts: dict[str, int] = {}
            aggregate_fail_reasons: dict[str, int] = {}
            matched_access_point_stats: dict[str, dict[str, int]] = {}
            for obs in iter_observations(em):
                if not isinstance(obs, Mapping):
                    continue
                candidates = []
                blocker_kind = ""
                for field in ("surface_label", "surface_kind"):
                    value = str(obs.get(field) or "").strip().lower()
                    if value:
                        candidates.append(value)
                blocker = obs.get("blocker") or {}
                if isinstance(blocker, Mapping):
                    value = str(blocker.get("surface_label") or "").strip().lower()
                    if value:
                        candidates.append(value)
                    blocker_kind = str(blocker.get("kind") or "").strip()
                for snapshot_key in ("before", "after"):
                    snapshot = obs.get(snapshot_key) or {}
                    if not isinstance(snapshot, Mapping):
                        continue
                    for field in ("surface_label", "surface_kind"):
                        value = str(snapshot.get(field) or "").strip().lower()
                        if value:
                            candidates.append(value)
                if surface_key not in candidates:
                    continue
                matches += 1
                access_point = str(obs.get("access_point_id") or "").strip()
                if access_point:
                    access_points.append(access_point)
                    stats = matched_access_point_stats.setdefault(access_point, {"attempts": 0, "successes": 0})
                    stats["attempts"] += 1
                    if str(obs.get("verdict") or "").strip().lower() == "success":
                        stats["successes"] += 1
                if blocker_kind:
                    blocker_kinds.append(blocker_kind)
                    aggregate_blocker_counts[blocker_kind] = aggregate_blocker_counts.get(blocker_kind, 0) + 1
                if str(obs.get("recovery_outcome") or "").strip().lower() == "failed":
                    decision = obs.get("decision") or {}
                    if isinstance(decision, Mapping):
                        reason = str(decision.get("reason") or "").strip()
                        if reason:
                            aggregate_fail_reasons[reason] = aggregate_fail_reasons.get(reason, 0) + 1

            if matches > 0:
                blocker_summary = ",".join(sorted({item for item in blocker_kinds if item})[:4]) or "none"
                access_point_summary = ",".join(sorted({item for item in access_points if item})[:4]) or "none"
                unstable_matches = []
                for access_point_id, stats in matched_access_point_stats.items():
                    attempts = int(stats.get("attempts") or 0)
                    successes = int(stats.get("successes") or 0)
                    if attempts < 2:
                        continue
                    success_rate = float(successes) / float(attempts) if attempts > 0 else 0.0
                    if success_rate < 0.95:
                        unstable_matches.append(access_point_id)
                aggregate_blocker_summary = _summarise_counts(aggregate_blocker_counts)
                aggregate_fail_summary = _summarise_counts(aggregate_fail_reasons)
                unstable_access_point_summary = ",".join(
                    item for item in sorted({text.strip() for text in unstable_matches if str(text or "").strip()})[:4]
                ) or "none"
                return ProbeOutcome(
                    candidate_id=candidate_id,
                    outcome="info_gained",
                    notes=(
                        f"observation_subject={subject}; matches={matches}; blockers={blocker_summary}; "
                        f"access_points={access_point_summary}; aggregate_blockers={aggregate_blocker_summary}; "
                        f"unstable_access_points={unstable_access_point_summary}; "
                        f"unstable_reasons={aggregate_fail_summary}"
                    )[:500],
                )
            return ProbeOutcome(
                candidate_id=candidate_id,
                outcome="no_change",
                notes=f"observation_subject={subject}; matches=0",
            )

        return None

    def _probe(candidate):
        candidate_id = int(candidate.get("id") or 0)
        data = candidate.get("data") or {}
        gap_kind = str(data.get("gap_kind") or "").strip().lower()
        parsed = _parse_curiosity_subject(candidate)
        query = parsed.get("query") or parsed.get("raw") or ""
        predicate_hint = parsed.get("predicate_hint") or ""
        subject = parsed.get("raw") or ""

        graph_outcome = _graph_probe(candidate_id, subject)
        observation_outcome = _observation_probe(candidate_id, subject)
        merged_subject_outcome = _merge_probe_outcomes(graph_outcome, observation_outcome)
        if merged_subject_outcome is not None:
            return merged_subject_outcome

        if subject.startswith("resource:"):
            rc = getattr(engine, "_resource_connector", None) or getattr(engine, "resource_connector", None)
            local_resource_outcome = _resource_local_probe(candidate_id, subject)
            content_resource_outcome = _resource_content_probe(candidate_id, subject, rc)
            resource_statuses = []
            get_statuses = getattr(rc, "get_resources_status", None)
            if callable(get_statuses):
                try:
                    resource_statuses = [
                        dict(item)
                        for item in (get_statuses() or [])
                        if isinstance(item, Mapping) and _resource_status_matches(item, subject)
                    ]
                except Exception:
                    resource_statuses = []
            if resource_statuses:
                status_outcome = ProbeOutcome(
                    candidate_id=candidate_id,
                    outcome="info_gained",
                    notes=_resource_status_notes(resource_statuses[0], subject)[:500],
                )
                merged_resource_outcome = _merge_probe_outcomes(status_outcome, content_resource_outcome)
                merged_resource_outcome = _merge_probe_outcomes(merged_resource_outcome, local_resource_outcome)
                if merged_resource_outcome is not None:
                    return merged_resource_outcome
            list_access_points = getattr(rc, "list_access_points", None)
            if callable(list_access_points):
                resource_id = _resource_subject_id(subject)
                if resource_id > 0:
                    try:
                        access_points = [
                            dict(item)
                            for item in list_access_points(
                                resource_id=resource_id,
                                enabled_only=False,
                                synthesize_defaults=True,
                            ) or []
                            if isinstance(item, Mapping) and _access_point_matches(item, subject)
                        ]
                    except Exception:
                        access_points = []
                    if access_points:
                        access_point_outcome = ProbeOutcome(
                            candidate_id=candidate_id,
                            outcome="info_gained",
                            notes=_access_point_notes(access_points[0])[:500],
                        )
                        merged_resource_outcome = _merge_probe_outcomes(access_point_outcome, content_resource_outcome)
                        merged_resource_outcome = _merge_probe_outcomes(merged_resource_outcome, local_resource_outcome)
                        if merged_resource_outcome is not None:
                            return merged_resource_outcome
            merged_resource_outcome = _merge_probe_outcomes(content_resource_outcome, local_resource_outcome)
            if merged_resource_outcome is not None:
                return merged_resource_outcome
            if local_resource_outcome is not None:
                return local_resource_outcome
            return ProbeOutcome(
                candidate_id=candidate_id,
                outcome="no_change",
                notes=f"resource={query or subject}; matches=0",
            )

        facts = world_facts_about(query, list_entries=em.list_entries)
        if predicate_hint:
            facts = [
                fact for fact in facts
                if str((fact.get("data") or {}).get("predicate") or "").strip().lower() == predicate_hint.lower()
            ]
        episodes = episodes_for_subject(query, list_entries=em.list_entries)
        inventory = inventory_lookup(query, list_entries=em.list_entries)

        supporting_facts = []
        for fact in facts:
            fact_data = fact.get("data") or {}
            confidence = float(fact_data.get("confidence", 0.0) or 0.0)
            use_count = int(fact_data.get("use_count", 0) or 0)
            if confidence >= 0.5 or use_count > 0:
                supporting_facts.append(fact)

        confirmed_inventory = [
            item for item in inventory
            if (item.get("data") or {}).get("surface_label")
        ]

        if gap_kind == "unconfirmed_inventory":
            info_gained = bool(confirmed_inventory or episodes or supporting_facts)
        elif gap_kind in {"stale_confidence", "expired_ttl"}:
            info_gained = bool(supporting_facts or episodes or confirmed_inventory)
        else:
            info_gained = bool(facts or episodes or inventory)

        notes = ""
        if info_gained and query:
            ctx = world_context_for(query, list_entries=em.list_entries, budget_tokens=400)
            notes = (ctx.summary or "").strip()
        if not notes:
            notes = (
                f"query={query or parsed.get('raw') or '?'}; "
                f"facts={len(supporting_facts)}/{len(facts)}; "
                f"episodes={len(episodes)}; "
                f"inventory={len(confirmed_inventory)}/{len(inventory)}"
            )

        # Phase 8 wider safe-reader path: when the subject is a generic
        # topic/url that local world-model evidence cannot confirm, give a
        # DI-supplied read-only safe reader (e.g. web_fetch / web_search
        # bridge) one chance to contribute evidence. The reader is purely
        # additive — it can promote no_change → info_gained and append its
        # notes, but never erases local notes.
        safe_reader = (
            getattr(engine, "_autonomy_safe_reader_fn", None)
            or getattr(engine, "_curiosity_safe_reader_fn", None)
        )
        if callable(safe_reader) and (subject.startswith("topic:") or subject.startswith("url:")):
            try:
                reader_result = safe_reader(subject, query) or {}
            except Exception:
                reader_result = {}
            if isinstance(reader_result, Mapping) and bool(reader_result.get("ok", False)):
                reader_notes = str(reader_result.get("notes") or "").strip()
                if reader_notes:
                    notes = f"{notes} || safe_reader={reader_notes}".strip(" |")
                info_gained = True

        return ProbeOutcome(
            candidate_id=candidate_id,
            outcome="info_gained" if info_gained else "no_change",
            notes=notes[:500],
        )

    return _probe


def _run_curiosity(engine, em, log) -> None:
    state = _load_curiosity_runtime_state(em)
    if not state.get("enabled", False):
        return

    probe_source = "engine_hook"
    probe_fn = (
        getattr(engine, "_curiosity_probe_fn", None)
        or getattr(engine, "_autonomy_curiosity_probe_fn", None)
    )
    if not callable(probe_fn):
        probe_fn = _build_default_curiosity_probe_fn(engine, em)
        probe_source = "default_executor"
    if not callable(probe_fn):
        log.ok("autonomy", "curiosity: skipped (no probe_fn)")
        return

    policy = dict(state.get("policy") or {})
    policy_blocked: list[dict[str, Any]] = []

    engine_check = getattr(engine, "_curiosity_write_only_check", None)
    if callable(engine_check):
        def write_only_check(candidate):
            reason = _curiosity_policy_block_reason(candidate, policy)
            if reason is None and bool(engine_check(candidate)):
                reason = "engine_veto"
            if reason is not None:
                data = candidate.get("data") or {}
                policy_blocked.append({
                    "candidate_id": int(candidate.get("id") or 0),
                    "title": str(candidate.get("title") or "curiosity_candidate"),
                    "subject": str(data.get("subject") or ""),
                    "gap_kind": str(data.get("gap_kind") or ""),
                    "reason": reason,
                })
                return True
            return False
    else:
        def write_only_check(candidate):
            reason = _curiosity_policy_block_reason(candidate, policy)
            if reason is not None:
                data = candidate.get("data") or {}
                policy_blocked.append({
                    "candidate_id": int(candidate.get("id") or 0),
                    "title": str(candidate.get("title") or "curiosity_candidate"),
                    "subject": str(data.get("subject") or ""),
                    "gap_kind": str(data.get("gap_kind") or ""),
                    "reason": reason,
                })
                return True
            return False

    try:
        from autonomy.curiosity import run_cycle

        result = run_cycle(
            enabled=True,
            list_entries=em.list_entries,
            update_entry=em.update_entry,
            probe_fn=probe_fn,
            used_budget=state["used_budget"],
            daily_budget=state["daily_budget"],
            max_probes_per_cycle=state["max_probes_per_cycle"],
            write_only_check=write_only_check,
        )
        engine._autonomy_curiosity_budget_state = {  # type: ignore[attr-defined]
            "day": state["today"],
            "used": dict(state["used_budget"]),
        }
        _persist_curiosity_runtime_state(em, state)
        for blocked in policy_blocked:
            reason = blocked.get("reason") or "blocked"
            _push_curiosity_feed(
                engine,
                title=f"Curiosity skipped: {blocked.get('title') or 'candidate'}",
                body=f"Probe blocked by curiosity policy ({reason}).",
                data={
                    "kind": "curiosity_policy_blocked",
                    **blocked,
                },
            )
        selected_rows = {
            int(item.get("id") or 0): item
            for item in (em.list_entries("curiosity_candidate", fields=["*"]) or {}).get("items", [])
        }
        for outcome in result.outcomes:
            candidate = selected_rows.get(int(outcome.candidate_id)) or {}
            candidate_data = candidate.get("data") or {}
            if candidate:
                updated_data = dict(candidate_data)
                updated_data["last_probe_notes"] = outcome.notes
                updated_data["last_probe_source"] = probe_source
                em.update_entry(
                    "curiosity_candidate",
                    int(outcome.candidate_id),
                    data=updated_data,
                )
                candidate_data = updated_data
            _push_curiosity_feed(
                engine,
                title=f"Curiosity probe: {candidate.get('title') or outcome.candidate_id}",
                body=f"Outcome: {outcome.outcome}",
                data={
                    "kind": "curiosity_probe",
                    "candidate_id": int(outcome.candidate_id),
                    "subject": str(candidate_data.get("subject") or ""),
                    "gap_kind": str(candidate_data.get("gap_kind") or ""),
                    "outcome": outcome.outcome,
                    "probe_source": probe_source,
                    "tokens": int(outcome.tokens),
                    "wallclock_sec": int(outcome.wallclock_sec),
                    "network_calls": int(outcome.network_calls),
                    "notes": outcome.notes,
                },
            )
            _mirror_curiosity_outcome_to_signal_window(
                engine,
                outcome=outcome,
                candidate_data=candidate_data,
                probe_source=probe_source,
            )
        outcome_counts: Dict[str, int] = {}
        for outcome in result.outcomes:
            outcome_counts[outcome.outcome] = outcome_counts.get(outcome.outcome, 0) + 1
        outcomes_blob = ",".join(
            f"{key}={outcome_counts[key]}" for key in sorted(outcome_counts)
        ) or "none"
        log.ok(
            "autonomy",
            f"curiosity: selected={len(result.selected)} skipped={result.skipped} "
            f"budget_blocked={result.budget_blocked} outcomes={outcomes_blob}",
        )
    except Exception as exc:
        log.warn("autonomy", f"curiosity failed: {exc}")


def _run_curiosity_calibrator(em, log) -> None:
    try:
        from autonomy.curiosity_calibrator import calibrate_curiosity_weights

        result = calibrate_curiosity_weights(
            list_entries=em.list_entries,
            add_entry=em.add_entry,
            update_entry=em.update_entry,
        )
        if result.skipped_reason:
            log.ok(
                "autonomy",
                f"curiosity_calibrator: skipped ({result.skipped_reason})",
            )
        else:
            log.ok(
                "autonomy",
                f"curiosity_calibrator: gap_kinds={len(result.per_gap_hit_rate)} "
                f"config_id={result.config_id}",
            )
    except Exception as exc:
        log.warn("autonomy", f"curiosity_calibrator failed: {exc}")


def run_autonomy_step(engine) -> None:
    """Run all autonomy substeps. Safe to call from `_do_housekeep`.

    No-op unless ``feature_flags.get(ENABLE_WORLD_AUTONOMY)``. Each
    substep is independent and isolates its own errors.
    """
    em = getattr(engine, "_entity_manager", None)
    if em is None:
        return

    flags = getattr(engine, "_feature_flags", None) or getattr(engine, "feature_flags", None)
    if flags is None:
        return
    try:
        from feature_flags import ENABLE_WORLD_AUTONOMY, ENABLE_SIGNAL_WINDOW
    except Exception:
        return
    if not flags.get(ENABLE_WORLD_AUTONOMY, False):
        return

    from logger import log

    if not getattr(engine, "_autonomy_inventory_bootstrapped", False):
        _run_inventory_bootstrap(em, log)
        engine._autonomy_inventory_bootstrapped = True  # type: ignore[attr-defined]

    if flags.get(ENABLE_SIGNAL_WINDOW, False):
        sw = getattr(engine, "signal_window", None) or getattr(engine, "_signal_window", None)
        llm = getattr(engine, "_llm_provider", None) or getattr(engine, "llm_provider", None)
        _run_episode_compressor(em, sw, log, llm_provider=llm)

        # Phase 9 wiring: host-perception poll (file_watch и т.д.).
        # Внутри сам проверяет per-модальность feature-флаги, и no-op
        # без _config/perception_file_watch.json — безопасно дёргать
        # каждый autonomy-тик.
        try:
            from autonomy.perception_runtime import tick as perception_tick
            perception_tick(engine, log)
        except Exception as exc:
            log.warn("autonomy", f"perception_runtime failed: {exc}")

    _run_consolidate_facts(em, log)
    _run_housekeep_world_facts(em, log)
    _run_gap_detector(em, log)
    _run_curiosity(engine, em, log)
    _run_curiosity_calibrator(em, log)
