"""UGVL-1 — auto-area inference from recent episodes.

Pure-functional, observe-only module: groups recent episodes (episode payloads
emitted by ``autonomy.episode_compressor``) into candidate life-areas based on
shared participants, topics and surfaces.

No LLM, no embeddings, no I/O — the caller passes already-loaded episode dicts
and known areas. The result is a list of :class:`InferredArea` proposals that
the caller can persist as ``life_area`` entries with
``data["status"] = "hypothesis"`` and surface to the user for confirmation.

Algorithm (deterministic, transparent):

1. Drop episodes already linked to a known area (``payload.area_id`` set).
2. Build per-episode *token bag* from ``participants`` ∪ ``topics`` ∪ ``surfaces``
   plus a sanitised projection of ``summary``.
3. Greedy clustering: two episodes belong to the same cluster when their token
   bags share at least ``min_overlap`` tokens (default 2). Connected components
   merge transitively.
4. Clusters smaller than ``min_episodes`` (default 3) are discarded.
5. For each accepted cluster, derive:
     - ``keywords``  — most frequent tokens (excluding pure participant names);
     - ``members``   — participants present in ≥ 50% of cluster episodes;
     - ``area_id``   — slug ``auto_<top1>[_<top2>]``, deduped against known
                       areas;
     - ``confidence`` — ``min(1.0, episode_count / 10)``.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence


# ─── Token extraction ────────────────────────────────────────────────────

_WORD_RE = re.compile(r"[a-zа-я0-9_]{3,}", re.IGNORECASE)
_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "this", "that", "from", "into", "out",
    "did", "had", "has", "have", "but", "are", "was", "were", "your",
    "his", "her", "its", "their", "they", "them", "you", "our", "ours",
    "и", "в", "на", "по", "не", "что", "для", "это", "так", "как", "из",
    "то", "же", "ли", "бы", "то", "от", "до", "при", "мы", "вы", "он",
    "она", "оно", "они",
    # Generic episode/activity markers — too noisy for area discovery.
    "episode", "activity", "session", "block", "untitled", "unknown",
    "user", "device", "default", "main", "window", "browser", "chrome",
    "firefox", "edge", "vs", "code",
})


# ─── Noise guard: tool names & status verbs are not life-area keywords ───
# Episodes routinely carry tool-call traces ("append_file", "shell") and
# status words ("succeeded", "failed") in topics/surfaces/summary. Without
# this filter they leak into the token bag and spawn spurious hypotheses such
# as `auto_append_file_succeeded`, which can never be a real life area.
_STATUS_TOKENS = frozenset({
    "succeeded", "success", "failed", "failure", "error", "errors",
    "done", "ok", "okay", "finished", "started", "stopped", "cancelled",
    "canceled", "skipped", "timeout", "timed", "out", "retry", "retries",
})

_TOOL_TOKENS = frozenset({
    "append_file", "write_file", "read_file", "replace_in_file", "edit_file",
    "multi_replace_in_file", "insert_at_line", "run_command", "run_script",
    "run_python", "shell", "plugin", "plugins", "plugin_create", "grep", "find",
    "list_dir", "tree", "mkdir", "move", "copy", "delete", "file_info",
    "count_lines", "extract_functions", "diff", "build", "pip_install",
    "process_list", "process_detail", "process_kill", "process_start",
    "reflection_list", "task_done", "task_detail", "feed_push", "feed_read",
    "feed_search", "web_search", "web_fetch", "web_browser", "api_call",
    "intent_execute", "look", "device_click", "inventory_lookup",
    "curiosity_propose", "koan_status", "episodes_for_subject",
})

# Tool-ish identifiers: snake_case verbs, or anything with a known tool suffix.
_TOOL_TOKEN_RE = re.compile(
    r"^(?:[a-z0-9]*_)?(?:file|dir|list|detail|status|command|script|python|"
    r"search|fetch|install|edit|lines|push|read|start|kill|click)$"
)
_STATUS_SUFFIX_RE = re.compile(r"_(?:succeeded|failed|ok|done|error)$")


def _is_noise_token(token: str) -> bool:
    """True when a token is a tool name / status verb rather than a topic."""
    t = _norm(token)
    if not t:
        return True
    if t in _STATUS_TOKENS or t in _TOOL_TOKENS:
        return True
    if _STATUS_SUFFIX_RE.search(t):
        return True
    if "_" in t and _TOOL_TOKEN_RE.match(t):
        return True
    return False


def _norm(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().lower()


def _tokenize(text: str) -> tuple[str, ...]:
    if not isinstance(text, str) or not text:
        return ()
    return tuple(t.lower() for t in _WORD_RE.findall(text)
                 if t.lower() not in _STOPWORDS and len(t) > 2
                 and not _is_noise_token(t))


# ─── Public dataclasses ──────────────────────────────────────────────────

@dataclass(frozen=True, slots=True)
class InferredArea:
    """Candidate life-area derived from an episode cluster."""
    area_id: str
    keywords: tuple[str, ...]
    members: tuple[str, ...]
    evidence_episode_ids: tuple[Any, ...]
    confidence: float
    status: str = "hypothesis"
    extra: dict[str, Any] = field(default_factory=dict)


# ─── Internal helpers ────────────────────────────────────────────────────

def _episode_token_bag(ep: dict) -> tuple[set[str], set[str], list[str]]:
    """Return (token_bag, participants, raw_keyword_tokens) for one episode."""
    raw_participants = ep.get("participants") or ()
    raw_topics = ep.get("topics") or ()
    raw_surfaces = ep.get("surfaces") or ()
    summary = ep.get("summary") or ""

    participants: set[str] = {p for p in (_norm(x) for x in raw_participants) if p}
    keyword_tokens: list[str] = []
    for collection in (raw_topics, raw_surfaces):
        for value in collection:
            n = _norm(value)
            if n and not _is_noise_token(n):
                keyword_tokens.append(n)
            keyword_tokens.extend(_tokenize(value if isinstance(value, str) else ""))
    keyword_tokens.extend(_tokenize(summary))

    # Participants may be tool identifiers; they still help clustering, but
    # they must not surface as keywords for the inferred area.
    bag = set(participants)
    bag.update(keyword_tokens)
    bag.discard("")
    return bag, participants, keyword_tokens


def _cluster_episodes(
    episodes: Sequence[dict],
    *,
    min_overlap: int,
) -> list[list[int]]:
    """Greedy connected-components clustering by token-bag intersection."""
    bags = [_episode_token_bag(ep)[0] for ep in episodes]
    n = len(bags)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        if not bags[i]:
            continue
        for j in range(i + 1, n):
            if not bags[j]:
                continue
            if len(bags[i] & bags[j]) >= min_overlap:
                union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        if not bags[i]:
            continue
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _slugify(token: str) -> str:
    s = re.sub(r"[^a-z0-9_]+", "_", token.lower()).strip("_")
    return s or "area"


# ─── Public API ──────────────────────────────────────────────────────────

def infer_areas(
    episodes: Iterable[dict],
    *,
    known_area_ids: Iterable[str] = (),
    min_episodes: int = 3,
    min_overlap: int = 2,
    max_keywords: int = 5,
    member_share_threshold: float = 0.5,
) -> list[InferredArea]:
    """Cluster ``episodes`` into candidate areas.

    ``episodes``: iterable of episode payload dicts (as produced by
        ``autonomy.episode_compressor``). Each may carry
        ``participants``, ``topics``, ``surfaces``, ``summary`` and an
        ``episode_id`` / ``id`` to cite as evidence.
    ``known_area_ids``: existing area slugs to avoid colliding with.
    ``min_episodes``: minimum cluster size to surface as a hypothesis.
    ``min_overlap``: token overlap required to merge two episodes.
    """
    eps = [ep for ep in episodes if isinstance(ep, dict)]
    if not eps:
        return []
    # Drop episodes already attached to an area — they are already explained.
    unattached = [ep for ep in eps if not _norm(ep.get("area_id"))]
    if not unattached:
        return []

    clusters = _cluster_episodes(unattached, min_overlap=min_overlap)
    known = {_norm(a) for a in known_area_ids if a}
    proposals: list[InferredArea] = []
    used_ids: set[str] = set()

    for indices in clusters:
        if len(indices) < min_episodes:
            continue

        keyword_counter: Counter[str] = Counter()
        participant_counter: Counter[str] = Counter()
        evidence: list[Any] = []

        for idx in indices:
            ep = unattached[idx]
            _, participants, keyword_tokens = _episode_token_bag(ep)
            for kw in keyword_tokens:
                keyword_counter[kw] += 1
            for member in participants:
                participant_counter[member] += 1
            ep_id = ep.get("episode_id") or ep.get("id")
            if ep_id is not None:
                evidence.append(ep_id)

        # Drop participant names from the keyword pool — they belong to members.
        for member in list(participant_counter):
            keyword_counter.pop(member, None)
        if not keyword_counter and not participant_counter:
            continue

        top_keywords = tuple(
            kw for kw, _ in keyword_counter.most_common(max_keywords)
        )
        threshold = max(1, int(len(indices) * member_share_threshold))
        members = tuple(
            sorted(m for m, c in participant_counter.items() if c >= threshold)
        )

        # Slug from top keywords (fall back to top member name).
        seed_tokens: list[str] = list(top_keywords[:2])
        if not seed_tokens and members:
            seed_tokens = [members[0]]
        if not seed_tokens:
            continue
        base_slug = "_".join(_slugify(t) for t in seed_tokens if t)
        area_id = f"auto_{base_slug}" if base_slug else "auto_area"
        # Disambiguate against known + previously emitted ids.
        candidate = area_id
        suffix = 2
        while candidate in known or candidate in used_ids:
            candidate = f"{area_id}_{suffix}"
            suffix += 1
        used_ids.add(candidate)

        confidence = min(1.0, len(indices) / 10.0)
        proposals.append(InferredArea(
            area_id=candidate,
            keywords=top_keywords,
            members=members,
            evidence_episode_ids=tuple(evidence),
            confidence=confidence,
            extra={"episode_count": len(indices)},
        ))

    proposals.sort(key=lambda p: (-p.confidence, p.area_id))
    return proposals


__all__ = [
    "InferredArea",
    "infer_areas",
]
