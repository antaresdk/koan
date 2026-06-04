"""Rule-based episode compressor (autonomy phase 3).

Reads a contiguous slice of SignalWindow events and emits one or more
``episode`` entries via the supplied ``add_entry`` callable. Pure rule logic:
no LLM. Designed to be invoked periodically (every ~5 minutes idle) and on
emergency overflow signals.

Sessionization:
    A new session boundary is created when the gap between two adjacent
    events exceeds ``IDLE_GAP_SEC`` (10 minutes by default).

Credit assignment:
    For every "effect" signal (window_switch, fullscreen change, blocker
    observation, runtime_observation) the compressor walks back at most
    ``CAUSE_LOOKBACK_SEC`` seconds and forward at most
    ``CAUSE_LOOKAHEAD_SEC`` seconds searching for the most likely cause
    using the priority order:

        runtime_action > user_action > external_signal > mouse_event > key_event

    The cause's signal_id is recorded in ``data.cause_signal_id`` and the
    delay is stored in ``data.effect_lag_ms``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional, Sequence

IDLE_GAP_SEC = 600  # 10 minutes
CAUSE_LOOKBACK_SEC = 2
CAUSE_LOOKAHEAD_SEC = 30

_EFFECT_KINDS = {
    "system_event",          # window_switch / fullscreen_changed
    "runtime_observation",   # ProbeSnapshot upstream
    "url_event",             # browser navigation / route transition
    "dom_event",             # browser DOM mutation / marker delta
    "blocker_observed",
}

_CAUSE_PRIORITY = (
    "runtime_action",
    "user_action",
    "external_signal",
    "mouse_event",
    "key_event",
)


@dataclass(frozen=True, slots=True)
class CompressionResult:
    episode_ids: tuple[int, ...]
    sessions: int
    blocker_episodes: int
    skipped_events: int


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _kind_priority(kind: str) -> int:
    try:
        return _CAUSE_PRIORITY.index(kind)
    except ValueError:
        return 99


def _events_to_dicts(events: Iterable[Any]) -> list[dict]:
    """Normalise SignalEvent dataclasses (or dict-like rows) to plain dicts."""
    out: list[dict] = []
    for ev in events:
        if isinstance(ev, dict):
            out.append(dict(ev))
            continue
        out.append({
            "signal_id": getattr(ev, "signal_id", ""),
            "kind": getattr(ev, "kind", ""),
            "ts": float(getattr(ev, "ts", 0.0)),
            "source_device_id": getattr(ev, "source_device_id", ""),
            "payload": dict(getattr(ev, "payload", {}) or {}),
            "provenance": dict(getattr(ev, "provenance", {}) or {}),
        })
    out.sort(key=lambda e: e["ts"])
    return out


def split_sessions(events: Sequence[dict], *, idle_gap_sec: float = IDLE_GAP_SEC) -> list[list[dict]]:
    """Split a sorted event stream into sessions by idle gap."""
    if not events:
        return []
    sessions: list[list[dict]] = [[events[0]]]
    for prev, cur in zip(events, events[1:]):
        if cur["ts"] - prev["ts"] > idle_gap_sec:
            sessions.append([cur])
        else:
            sessions[-1].append(cur)
    return sessions


def find_cause(
    events: Sequence[dict],
    effect_index: int,
    *,
    lookback_sec: float = CAUSE_LOOKBACK_SEC,
    lookahead_sec: float = CAUSE_LOOKAHEAD_SEC,
) -> Optional[dict]:
    """Return the best causal candidate for events[effect_index] (or None)."""
    effect = events[effect_index]
    ts_eff = effect["ts"]

    candidates: list[dict] = []
    for j, candidate in enumerate(events):
        if j == effect_index:
            continue
        if not (ts_eff - lookback_sec <= candidate["ts"] <= ts_eff + lookahead_sec):
            continue
        if candidate["kind"] not in _CAUSE_PRIORITY:
            continue
        candidates.append(candidate)

    if not candidates:
        return None

    def rank(c: dict) -> tuple[int, int, float, float]:
        direction = 0 if c["ts"] <= ts_eff else 1
        return (
            direction,
            _kind_priority(c["kind"]),
            abs(ts_eff - c["ts"]),
            -c["ts"] if c["ts"] <= ts_eff else c["ts"],
        )

    return min(candidates, key=rank)


def _kind_counts(events: Sequence[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ev in events:
        counts[ev["kind"]] = counts.get(ev["kind"], 0) + 1
    return counts


def _url_change_count(session: Sequence[dict]) -> int:
    previous_url = ""
    changes = 0
    for ev in session:
        if ev.get("kind") != "url_event":
            continue
        url = str(ev.get("payload", {}).get("url") or "").strip()
        if not url:
            continue
        if previous_url and url != previous_url:
            changes += 1
        previous_url = url
    return changes


def _summary_text(session: Sequence[dict], counts: dict[str, int]) -> str:
    first_proc = ""
    last_proc = ""
    for ev in session:
        proc = ev.get("payload", {}).get("process") or ""
        if proc and not first_proc:
            first_proc = proc
        if proc:
            last_proc = proc
    parts: list[str] = []
    if first_proc and last_proc and first_proc != last_proc:
        parts.append(f"Switch from {first_proc} to {last_proc}")
    elif first_proc:
        parts.append(f"Active in {first_proc}")
    parts.append(f"{counts.get('mouse_event', 0)} clicks")
    parts.append(f"{counts.get('key_event', 0)} key events")
    url_changes = _url_change_count(session)
    if url_changes:
        parts.append(f"url changes: {url_changes}")
    dom_snapshots = counts.get("dom_event", 0)
    if dom_snapshots:
        parts.append(f"DOM snapshots: {dom_snapshots}")
    win = sum(
        1
        for ev in session
        if ev["kind"] == "system_event"
        and ev.get("payload", {}).get("event_type") == "window_switch"
    )
    if win:
        parts.append(f"{win} window switches")
    return ", ".join(parts)


def _extract_context_id(ev: dict, key: str) -> str:
    """Pull ``area_id``/``activity_id`` from payload or provenance.

    AU-2: signals can tag themselves with the area/activity they belong to in
    either ``payload`` (most common) or ``provenance`` (when written by a
    classifier). Returns ``""`` when the field is missing or empty.
    """
    payload = ev.get("payload") or {}
    val = payload.get(key)
    if val is None or val == "":
        prov = ev.get("provenance") or {}
        val = prov.get(key)
    if val is None or val == "":
        return ""
    return str(val)


def _build_evidence_refs(session: Sequence[dict]) -> list[dict[str, str]]:
    """AU-2: per-signal evidence refs carrying area_id/activity_id.

    Only signals that contribute area/activity context are included to keep
    payload small; the signal_id alone is already implicit via cause/lag.
    """
    refs: list[dict[str, str]] = []
    for ev in session:
        area_id = _extract_context_id(ev, "area_id")
        activity_id = _extract_context_id(ev, "activity_id")
        if not area_id and not activity_id:
            continue
        ref: dict[str, str] = {"signal_id": str(ev.get("signal_id") or "")}
        if area_id:
            ref["area_id"] = area_id
        if activity_id:
            ref["activity_id"] = activity_id
        refs.append(ref)
    return refs


def _dominant_context(session: Sequence[dict], key: str) -> str:
    """Pick the most frequent area_id/activity_id across session signals."""
    counts: dict[str, int] = {}
    for ev in session:
        val = _extract_context_id(ev, key)
        if not val:
            continue
        counts[val] = counts.get(val, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _episode_payload(
    session: Sequence[dict],
    *,
    kind: str,
    cause: Optional[dict],
    parent_episode_id: Optional[int],
) -> dict:
    counts = _kind_counts(session)
    ts_start = session[0]["ts"]
    ts_end = session[-1]["ts"]
    devices = sorted({ev.get("source_device_id", "") for ev in session if ev.get("source_device_id")})
    payload: dict[str, Any] = {
        "ts_start": _iso(ts_start),
        "ts_end": _iso(ts_end),
        "duration_ms": int(round((ts_end - ts_start) * 1000)),
        "kind": kind,
        "device_id": devices[0] if devices else "",
        "device_ids": devices,
        "cross_device": len(devices) > 1,
        "summary": _summary_text(session, counts),
        "signals": {"counts": counts, "total": len(session)},
    }
    if parent_episode_id is not None:
        payload["parent_episode_id"] = parent_episode_id
    if cause is not None:
        payload["cause_signal_id"] = cause["signal_id"]
        # First effect ts in session for lag computation
        first_effect_ts = next(
            (ev["ts"] for ev in session if ev["kind"] in _EFFECT_KINDS),
            ts_start,
        )
        payload["effect_lag_ms"] = int(round((first_effect_ts - cause["ts"]) * 1000))
    # AU-2: trace episode back to area/activity context.
    area_id = _dominant_context(session, "area_id")
    activity_id = _dominant_context(session, "activity_id")
    if area_id:
        payload["area_id"] = area_id
    if activity_id:
        payload["activity_id"] = activity_id
    refs = _build_evidence_refs(session)
    if refs:
        payload["evidence_refs"] = refs
    # Slice C: detect phone unlock sequence and surface readable summary +
    # structured fields used by world_facts derivation downstream.
    unlock = detect_unlock_sequence(session)
    if unlock is not None:
        payload["unlock_sequence"] = True
        payload["unlock_device_id"] = unlock["device_id"]
        payload["unlock_attempts"] = unlock["attempts"]
        payload["unlock_outcome"] = unlock["outcome"]
        if unlock.get("last_app"):
            payload["unlock_last_app"] = unlock["last_app"]
        if unlock.get("last_activity"):
            payload["unlock_last_activity"] = unlock["last_activity"]
        # Replace generic summary with the human-readable unlock description.
        payload["summary"] = _unlock_summary_text(unlock)
    return payload


_PERSON_ROLE_PRIORITY = ("recipient", "sender", "participant", "mentioned", "observer")
_PERSON_ROLE_BONUS = {
    "recipient": 0.25,
    "sender": 0.15,
    "participant": 0.10,
    "mentioned": 0.05,
    "observer": 0.0,
}


def _safe_list_entries(list_entries: Optional[Callable[..., dict]], type_id: str) -> list[dict[str, Any]]:
    if list_entries is None:
        return []
    try:
        result = list_entries(type_id, fields=["*"])
    except TypeError:
        result = list_entries(type_id)
    except Exception:
        return []
    if not isinstance(result, dict):
        return []
    items = result.get("items")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _iter_person_ids(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        stripped = value.strip()
        return (stripped,) if stripped else ()
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            out.extend(_iter_person_ids(item))
        return tuple(out)
    return ()


def _normalize_person_role(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in _PERSON_ROLE_PRIORITY:
        return raw
    if raw in {"to", "counterparty", "payee"}:
        return "recipient"
    if raw in {"from", "author", "speaker"}:
        return "sender"
    if raw:
        return "participant"
    return "observer"


def _event_recorded_action_id(event: dict[str, Any]) -> str:
    payload = event.get("payload") or {}
    provenance = event.get("provenance") or {}
    for key in ("recorded_action_id", "action_id", "recorded_action_ref"):
        value = str(payload.get(key) or provenance.get(key) or "").strip()
        if value:
            return value
    return ""


def _commitment_person_ids(payload: dict[str, Any]) -> tuple[str, ...]:
    commitment = payload.get("commitment")
    if not isinstance(commitment, dict):
        return ()
    ids: list[str] = []
    for key in ("participant_ref", "person_id", "recipient_person_id", "person_ids"):
        ids.extend(_iter_person_ids(commitment.get(key)))
    return tuple(ids)


def _money_person_ids(payload: dict[str, Any]) -> tuple[str, ...]:
    ids: list[str] = []
    for key in ("money_operation", "payment", "transaction"):
        value = payload.get(key)
        if not isinstance(value, dict):
            continue
        for nested_key in ("counterparty_person_id", "recipient_person_id", "person_id", "person_ids"):
            ids.extend(_iter_person_ids(value.get(nested_key)))
    return tuple(ids)


def _primary_person_role(roles: set[str]) -> str:
    for role in _PERSON_ROLE_PRIORITY:
        if role in roles:
            return role
    return "observer"


def _materialize_person_episode_links(
    session: Sequence[dict],
    *,
    episode_id: int,
    add_entry: Callable[..., dict],
    list_entries: Optional[Callable[..., dict]],
) -> None:
    participant_refs_by_activity: dict[str, dict[str, set[str]]] = {}
    sightings_by_action: dict[str, dict[str, dict[str, Any]]] = {}
    stats: dict[str, dict[str, Any]] = {}

    def ensure_person(person_id: str) -> dict[str, Any]:
        return stats.setdefault(person_id, {
            "hits": 0,
            "roles": set(),
            "source_refs": set(),
            "commitment": False,
            "money": False,
        })

    for item in _safe_list_entries(list_entries, "participant_observation"):
        data = item.get("data") or {}
        person_id = str(data.get("person_id") or "").strip()
        activity_id = str(data.get("activity_id") or "").strip()
        if not person_id or not activity_id:
            continue
        ref = f"participant_observation#{item.get('id')}"
        participant_refs_by_activity.setdefault(activity_id, {}).setdefault(person_id, set()).add(ref)
        bucket = ensure_person(person_id)
        bucket["roles"].add("participant")
        bucket["source_refs"].add(ref)

    for item in _safe_list_entries(list_entries, "identifier_sighting"):
        data = item.get("data") or {}
        person_id = str(data.get("person_id") or "").strip()
        recorded_action_id = str(data.get("recorded_action_id") or "").strip()
        if not person_id or not recorded_action_id:
            continue
        ref = f"identifier_sighting#{item.get('id')}"
        role = _normalize_person_role(data.get("role_hint"))
        action_bucket = sightings_by_action.setdefault(recorded_action_id, {})
        info = action_bucket.setdefault(person_id, {"role": role, "source_refs": set()})
        info["source_refs"].add(ref)
        bucket = ensure_person(person_id)
        bucket["roles"].add(role)
        bucket["source_refs"].add(ref)

    if not stats:
        return

    for event in session:
        payload = event.get("payload") or {}
        activity_id = _extract_context_id(event, "activity_id")
        if activity_id:
            for person_id, refs in participant_refs_by_activity.get(activity_id, {}).items():
                bucket = stats.get(person_id)
                if bucket is None:
                    continue
                bucket["hits"] += 1
                bucket["roles"].add("participant")
                bucket["source_refs"].update(refs)

        recorded_action_id = _event_recorded_action_id(event)
        if recorded_action_id:
            for person_id, info in sightings_by_action.get(recorded_action_id, {}).items():
                bucket = stats.get(person_id)
                if bucket is None:
                    continue
                bucket["hits"] += 1
                bucket["roles"].add(info.get("role") or "mentioned")
                bucket["source_refs"].update(info.get("source_refs") or ())

        for role, key in (
            ("recipient", "recipient_person_id"),
            ("sender", "sender_person_id"),
            ("participant", "person_id"),
            ("participant", "participant_person_ids"),
            ("mentioned", "mentioned_person_ids"),
            ("observer", "observer_person_ids"),
        ):
            for person_id in _iter_person_ids(payload.get(key)):
                bucket = stats.get(person_id)
                if bucket is None:
                    continue
                bucket["hits"] += 1
                bucket["roles"].add(role)

        for person_id in _commitment_person_ids(payload):
            bucket = stats.get(person_id)
            if bucket is None:
                continue
            bucket["commitment"] = True
            bucket["roles"].add("participant")

        for person_id in _money_person_ids(payload):
            bucket = stats.get(person_id)
            if bucket is None:
                continue
            bucket["money"] = True
            bucket["roles"].add("recipient")

    total_hits = sum(max(int(bucket.get("hits") or 0), 1) for bucket in stats.values())
    if total_hits <= 0:
        return

    for person_id, bucket in stats.items():
        role = _primary_person_role(bucket["roles"])
        effective_hits = max(int(bucket.get("hits") or 0), 1)
        relevance = (effective_hits / float(total_hits)) + _PERSON_ROLE_BONUS.get(role, 0.0)
        if bucket.get("commitment"):
            relevance += 0.15
        if bucket.get("money"):
            relevance += 0.15
        relevance = round(min(1.0, relevance), 3)
        add_entry(
            "person_episode_link",
            f"{person_id} -> episode#{episode_id}",
            "",
            {
                "person_id": person_id,
                "episode_id": str(episode_id),
                "role_in_episode": role,
                "relevance_score": relevance,
                "source_refs": sorted(str(ref) for ref in bucket["source_refs"] if str(ref).strip()),
            },
        )


def _is_blocker(event: dict) -> bool:
    if event["kind"] == "blocker_observed":
        return True
    payload = event.get("payload", {})
    blockers = payload.get("blockers_detected") or ()
    return bool(
        payload.get("blocker")
        or payload.get("is_blocker")
        or payload.get("blocker_count")
        or blockers
    )


# ── Slice C (live ingest acceptance): phone unlock sequence detection ──────


_UNLOCK_EVENT_TYPES = (
    "power_button",
    "auth_attempt",
    "keyguard_state_changed",
    "unlock_succeeded",
    "device_state_changed",
    "screen_changed",
    "app_launched",
)


def _signal_event_type(ev: dict) -> str:
    """Return ``payload.event_type`` for ``external_signal`` events, else ""."""
    if ev.get("kind") != "external_signal":
        return ""
    payload = ev.get("payload") or {}
    return str(payload.get("event_type") or "")


def detect_unlock_sequence(session: Sequence[dict]) -> Optional[dict]:
    """Detect phone-unlock sequence in a session of signal events.

    Recognises the Slice C envelope chain emitted by the satellite:
    power_button → auth_attempt(*) → keyguard_state_changed(unlocked)
    → unlock_succeeded → app_launched.

    Returns a dict ``{device_id, attempts, outcome, last_app, last_activity,
    started_at, ended_at}`` when at least 2 unlock-related events occur for
    the same device. Returns ``None`` otherwise.

    Tolerant: malformed events are ignored. Multiple devices in one session
    pick the device with the most unlock-related events.
    """
    if not session:
        return None
    by_device: dict[str, list[dict]] = {}
    for ev in session:
        et = _signal_event_type(ev)
        if et not in _UNLOCK_EVENT_TYPES:
            continue
        payload = ev.get("payload") or {}
        device_id = str(payload.get("device_node_id") or "")
        if not device_id:
            continue
        by_device.setdefault(device_id, []).append(ev)
    if not by_device:
        return None
    device_id, evs = max(by_device.items(), key=lambda kv: len(kv[1]))
    if len(evs) < 2:
        return None
    attempts = 0
    outcome = ""
    last_app = ""
    last_activity = ""
    for ev in evs:
        payload = ev.get("payload") or {}
        et = _signal_event_type(ev)
        if et == "auth_attempt":
            o = str(payload.get("outcome") or "")
            if o == "failed":
                attempts += 1
                if outcome != "success":
                    outcome = "failed"
            elif o == "success":
                attempts += 1
                outcome = "success"
        elif et == "unlock_succeeded":
            outcome = outcome or "success"
        elif et in ("app_launched", "screen_changed"):
            pkg = str(payload.get("package") or "")
            if pkg:
                last_app = pkg
                act = str(payload.get("activity") or "")
                if act:
                    last_activity = act
    if not outcome and any(_signal_event_type(e) == "keyguard_state_changed"
                           and (e.get("payload") or {}).get("state") == "unlocked"
                           for e in evs):
        outcome = "success"
    if not outcome:
        outcome = "in_progress"
    return {
        "device_id": device_id,
        "attempts": attempts,
        "outcome": outcome,
        "last_app": last_app,
        "last_activity": last_activity,
        "started_at": _iso(evs[0]["ts"]),
        "ended_at": _iso(evs[-1]["ts"]),
        "event_count": len(evs),
    }


def _unlock_summary_text(seq: dict) -> str:
    """Render a human-readable single-line summary of an unlock sequence."""
    device = seq.get("device_id", "")
    attempts = int(seq.get("attempts", 0))
    outcome = seq.get("outcome", "")
    last_app = seq.get("last_app", "")
    parts = ["Phone unlock"]
    if device:
        parts.append(f"on {device}")
    if attempts:
        parts.append(f"{attempts} PIN attempt{'s' if attempts != 1 else ''}")
    if outcome:
        parts.append(outcome)
    if last_app and outcome == "success":
        parts.append(f"→ opened {last_app}")
    return ", ".join(parts).replace(", →", " →")


def _unlock_world_facts(seq: dict) -> list[dict]:
    """Build world_fact payloads describing the post-unlock device state."""
    from world_fact_policy import validate_world_fact_predicate

    device = seq.get("device_id", "")
    if not device:
        return []
    facts: list[dict] = []
    state = "unlocked" if seq.get("outcome") == "success" else "locked"
    facts.append({
        "subject": device,
        "predicate": validate_world_fact_predicate("state"),
        "value": state,
        "ts": seq.get("ended_at", ""),
        "source": "episode_compressor:unlock_sequence",
    })
    facts.append({
        "subject": device,
        "predicate": validate_world_fact_predicate("auth_attempts"),
        "value": int(seq.get("attempts", 0)),
        "ts": seq.get("ended_at", ""),
        "source": "episode_compressor:unlock_sequence",
    })
    last_app = seq.get("last_app", "")
    if last_app:
        facts.append({
            "subject": device,
            "predicate": validate_world_fact_predicate("last_app"),
            "value": last_app,
            "ts": seq.get("ended_at", ""),
            "source": "episode_compressor:unlock_sequence",
        })
    return facts



LLM_SUMMARY_MIN_EVENTS = 3
LLM_SUMMARY_MAX_CHARS = 240  # ~60 tokens — well under per-episode budget


def _maybe_llm_summary(
    session: Sequence[dict],
    rule_summary: str,
    llm_summarize: Optional[Callable[[Sequence[dict], str], str]],
) -> str:
    """Wrap LLM call with strict fallback on any failure.

    Roadmap §Phase 14: tokens/episode ≤ 500. We trim to LLM_SUMMARY_MAX_CHARS.
    """
    if llm_summarize is None or len(session) < LLM_SUMMARY_MIN_EVENTS:
        return rule_summary
    try:
        llm_text = llm_summarize(list(session), rule_summary)
    except Exception:
        return rule_summary
    if not llm_text or not isinstance(llm_text, str):
        return rule_summary
    cleaned = llm_text.strip()
    if not cleaned:
        return rule_summary
    if len(cleaned) > LLM_SUMMARY_MAX_CHARS:
        cleaned = cleaned[: LLM_SUMMARY_MAX_CHARS - 1].rstrip() + "…"
    return cleaned


def compress(
    events: Iterable[Any],
    *,
    add_entry: Callable[..., dict],
    list_entries: Optional[Callable[..., dict]] = None,
    type_id: str = "episode",
    parent_episode_id: Optional[int] = None,
    idle_gap_sec: float = IDLE_GAP_SEC,
    llm_summarize: Optional[Callable[[Sequence[dict], str], str]] = None,
    world_fact_type_id: Optional[str] = None,
) -> CompressionResult:
    """Compress signal events into ``episode`` entries.

    Args:
        events: Iterable of SignalEvent dataclasses or dicts.
        add_entry: ``EntityManager.add_entry``-shaped callable.
        list_entries: Optional ``EntityManager.list_entries``-shaped callable
            used to materialize ``person_episode_link`` rows from related
            ``participant_observation`` and ``identifier_sighting`` evidence.
        type_id: Target entity type id (default ``"episode"``).
        parent_episode_id: If provided, attached to every produced episode.
        idle_gap_sec: Sessionization gap.
        llm_summarize: Optional callable ``(session_events, rule_summary) -> str``.
            When provided and session has ≥ ``LLM_SUMMARY_MIN_EVENTS`` events,
            replaces the rule-based template summary with an LLM-generated one
            (1-2 sentences, trimmed to ``LLM_SUMMARY_MAX_CHARS``). Any failure
            (exception, empty/non-string return) silently falls back to the
            rule-based summary. Per Phase 14 of AUTONOMY_ROADMAP.

    Returns:
        CompressionResult summarising what was written.
    """
    norm = _events_to_dicts(events)
    if not norm:
        return CompressionResult((), 0, 0, 0)

    sessions = split_sessions(norm, idle_gap_sec=idle_gap_sec)
    episode_ids: list[int] = []
    blockers = 0
    skipped = 0

    for session in sessions:
        # Blockers get their own dedicated episode with cause_signal_id.
        for idx, ev in enumerate(session):
            if not _is_blocker(ev):
                continue
            cause = find_cause(session, idx)
            payload = _episode_payload(
                [ev], kind="blocker_episode",
                cause=cause, parent_episode_id=parent_episode_id,
            )
            title = f"Blocker @ {payload['ts_start']}"
            res = add_entry(type_id, title, "", payload)
            if res.get("success"):
                episode_id = int(res["entry"]["id"])
                episode_ids.append(episode_id)
                try:
                    _materialize_person_episode_links(
                        [ev],
                        episode_id=episode_id,
                        add_entry=add_entry,
                        list_entries=list_entries,
                    )
                except Exception:
                    pass
                blockers += 1
            else:
                skipped += 1

        # Main session episode
        main_kind = "task_session" if len(session) > 1 else "context_changed"
        # Pick first effect in session as the credit-assignment target
        effect_idx = next(
            (i for i, ev in enumerate(session) if ev["kind"] in _EFFECT_KINDS),
            None,
        )
        cause = find_cause(session, effect_idx) if effect_idx is not None else None
        payload = _episode_payload(
            session, kind=main_kind,
            cause=cause, parent_episode_id=parent_episode_id,
        )
        # Phase 14: optionally enrich summary via LLM (with rule-based fallback)
        rule_sum = payload["summary"]
        enriched = _maybe_llm_summary(session, rule_sum, llm_summarize)
        if enriched != rule_sum:
            payload["summary"] = enriched
            payload["summary_source"] = "llm"
        else:
            payload["summary_source"] = "rule"
        title = payload["summary"][:120] or f"Session @ {payload['ts_start']}"
        res = add_entry(type_id, title, "", payload)
        if res.get("success"):
            episode_id = int(res["entry"]["id"])
            episode_ids.append(episode_id)
            try:
                _materialize_person_episode_links(
                    session,
                    episode_id=episode_id,
                    add_entry=add_entry,
                    list_entries=list_entries,
                )
            except Exception:
                pass
        else:
            skipped += 1

        # Slice C: derive world_facts from detected unlock sequences.
        if world_fact_type_id and payload.get("unlock_sequence"):
            try:
                seq = {
                    "device_id": payload.get("unlock_device_id", ""),
                    "attempts": payload.get("unlock_attempts", 0),
                    "outcome": payload.get("unlock_outcome", ""),
                    "last_app": payload.get("unlock_last_app", ""),
                    "ended_at": payload.get("ts_end", ""),
                }
                for fact in _unlock_world_facts(seq):
                    fact_title = (
                        f"{fact['subject']} {fact['predicate']}={fact['value']}"
                    )
                    try:
                        add_entry(world_fact_type_id, fact_title, "", fact)
                    except Exception:
                        pass
            except Exception:
                pass

    return CompressionResult(
        episode_ids=tuple(episode_ids),
        sessions=len(sessions),
        blocker_episodes=blockers,
        skipped_events=skipped,
    )


__all__ = [
    "CAUSE_LOOKAHEAD_SEC",
    "CAUSE_LOOKBACK_SEC",
    "CompressionResult",
    "IDLE_GAP_SEC",
    "LLM_SUMMARY_MAX_CHARS",
    "LLM_SUMMARY_MIN_EVENTS",
    "compress",
    "detect_unlock_sequence",
    "find_cause",
    "split_sessions",
]

