"""
Enricher — Этап H: LLM-powered auto-enrichment of entity descriptors.

Background enrichment that replaces mechanical text extraction with
intelligent LLM-generated summaries and keyword extraction:

  1. Candidate selection: find entities without enrichment (_enriched flag)
  2. LLM call: generate quality short summary + semantic tags
  3. Store results: persist in entity data._short, data._tags, data._enriched
  4. Re-index: rebuild KoanDescriptor → update UniversalIndex hash → re-embed

The LLM interaction is abstracted via a callable `llm_fn(prompt) -> str`,
making the module fully testable without a real model.

Usage:
    from enricher import Enricher, EnrichResult

    enricher = Enricher(
        entity_manager=em,
        llm_fn=lambda prompt: call_ollama(prompt),
    )
    results = enricher.enrich_batch(limit=3)
    for r in results:
        print(f"#{r.entry_id}: {r.short} | tags={r.tags}")
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence


# ════════════════════════════════════════════
#  Result types
# ════════════════════════════════════════════

@dataclass(slots=True)
class EnrichResult:
    """Result of enriching a single entity.

    Attributes:
        entry_id:   Entity entry ID.
        type_id:    Entity type.
        short:      LLM-generated summary (≤20 words).
        tags:       LLM-generated semantic keywords.
        success:    Whether enrichment completed without errors.
        error:      Error message if failed.
        reindexed:  Whether the universal index was updated.
        elapsed:    Time spent on this entry (seconds).
    """
    entry_id: int = 0
    type_id: str = ""
    short: str = ""
    tags: list[str] = field(default_factory=list)
    success: bool = False
    error: str = ""
    reindexed: bool = False
    elapsed: float = 0.0


@dataclass(slots=True)
class BatchResult:
    """Result of a batch enrichment run.

    Attributes:
        results:     Individual EnrichResult per entry.
        enriched:    Count of successfully enriched entries.
        failed:      Count of failed enrichments.
        skipped:     Count of entries skipped (already enriched).
        elapsed:     Total time for the batch (seconds).
    """
    results: list[EnrichResult] = field(default_factory=list)
    enriched: int = 0
    failed: int = 0
    skipped: int = 0
    elapsed: float = 0.0


# ════════════════════════════════════════════
#  Prompt template
# ════════════════════════════════════════════

ENRICH_PROMPT = """Analyze the following entity and produce:
1. SUMMARY: A concise one-sentence summary (max 20 words) capturing the key meaning.
2. TAGS: 5-10 semantic keywords separated by commas. Include domain, topic, and action words.

Entity type: {type_id}
Title: {title}
Description: {description}
Content: {content}

Respond in EXACTLY this format (no extra text):
SUMMARY: <your summary here>
TAGS: <tag1>, <tag2>, <tag3>, ...
"""

# Types that benefit most from enrichment (ordered by priority)
ENRICHABLE_TYPES = (
    "knowledge_base", "reflections", "skills", "failure_lessons",
    "tasks", "reviews", "journal", "digest",
)

# Types to never enrich (system/transient)
SKIP_TYPES = frozenset({
    "logs", "active_window", "service_config",
    "user_requests",
})

# Minimum content length to bother enriching
MIN_CONTENT_LEN = 20


# ════════════════════════════════════════════
#  Parsing
# ════════════════════════════════════════════

def parse_enrichment(response: str) -> tuple[str, list[str]]:
    """Parse LLM enrichment response into (short, tags).

    Expected format:
        SUMMARY: <text>
        TAGS: <tag1>, <tag2>, ...

    Returns:
        Tuple of (summary_string, list_of_tags).
        Both may be empty if parsing fails.
    """
    short = ""
    tags: list[str] = []

    for line in response.strip().splitlines():
        line = line.strip()
        upper = line.upper()

        if upper.startswith("SUMMARY:"):
            short = line[len("SUMMARY:"):].strip()
            # Enforce length
            if len(short) > 200:
                short = short[:197] + "…"

        elif upper.startswith("TAGS:"):
            raw_tags = line[len("TAGS:"):].strip()
            for tag in raw_tags.split(","):
                tag = tag.strip().lower()
                if tag and len(tag) >= 2:
                    tags.append(tag)
            tags = tags[:15]  # cap

    return short, tags


def build_enrich_input(entry: dict) -> str:
    """Build the content string for the enrichment prompt.

    Concatenates title + description + selected data fields.
    Truncated to ~2000 chars to keep LLM calls cheap.
    """
    parts: list[str] = []

    title = entry.get("title", "")
    if title:
        parts.append(title)

    desc = entry.get("description", "")
    if desc:
        parts.append(desc)

    data = entry.get("data", {})
    if isinstance(data, dict):
        # Include useful data fields
        for key in ("result", "content", "body", "text", "summary",
                    "code", "source", "url", "topic"):
            val = data.get(key)
            if val and isinstance(val, str):
                parts.append(f"{key}: {val}")

    content = "\n".join(parts)
    if len(content) > 2000:
        content = content[:1997] + "..."
    return content


# ════════════════════════════════════════════
#  Enricher
# ════════════════════════════════════════════

class Enricher:
    """LLM-powered auto-enrichment engine for entity descriptors.

    Args:
        entity_manager: EntityManager with add_entry/update_entry/list_entries.
        llm_fn:         Callable that takes a prompt string and returns
                        the LLM's text response. May raise on failure.
        descriptor_builder: Optional DescriptorBuilder for re-indexing.
        universal_index:    Optional UniversalIndex for re-indexing.
        registry:           Optional EntityRegistry for type lookups.
    """

    __slots__ = (
        "_em", "_llm_fn", "_builder", "_index", "_registry",
    )

    def __init__(
        self,
        entity_manager,
        llm_fn: Callable[[str], str],
        *,
        descriptor_builder=None,
        universal_index=None,
        registry=None,
    ):
        self._em = entity_manager
        self._llm_fn = llm_fn
        self._builder = descriptor_builder
        self._index = universal_index
        self._registry = registry

    # ════════════════════════════════════════
    #  Candidate selection
    # ════════════════════════════════════════

    def find_candidates(
        self,
        *,
        type_id: Optional[str] = None,
        limit: int = 5,
        types: Optional[Sequence[str]] = None,
    ) -> list[dict[str, Any]]:
        """Find entities that need enrichment.

        Selection criteria:
        - data._enriched is not set (or False)
        - Entry has enough content (title + description >= MIN_CONTENT_LEN)
        - Type is not in SKIP_TYPES

        Args:
            type_id: Specific type to search. None = scan ENRICHABLE_TYPES.
            limit:   Maximum candidates to return.
            types:   Override list of types to search.

        Returns:
            List of entry dicts suitable for enrichment.
        """
        candidates: list[dict[str, Any]] = []

        if type_id:
            search_types = [type_id]
        elif types:
            search_types = list(types)
        else:
            search_types = list(ENRICHABLE_TYPES)

        for tid in search_types:
            if tid in SKIP_TYPES:
                continue
            if len(candidates) >= limit:
                break

            result = self._em.list_entries(tid, limit=limit * 3, fields=["*"])
            if not result or not result.get("success"):
                continue

            for item in result.get("items", []):
                if len(candidates) >= limit:
                    break

                # Skip already enriched
                data = item.get("data", {})
                if isinstance(data, dict) and data.get("_enriched"):
                    continue

                # Skip very short entries
                content = build_enrich_input(item)
                if len(content) < MIN_CONTENT_LEN:
                    continue

                candidates.append(item)

        return candidates

    # ════════════════════════════════════════
    #  Single entry enrichment
    # ════════════════════════════════════════

    def enrich_entry(self, entry: dict) -> EnrichResult:
        """Enrich a single entity entry via LLM.

        Steps:
        1. Build prompt from entry content
        2. Call LLM
        3. Parse response → (short, tags)
        4. Store in entity data
        5. Optionally re-index

        Returns:
            EnrichResult with success/failure info.
        """
        t0 = time.monotonic()
        entry_id = entry.get("id", 0)
        type_id = entry.get("type_id", "")

        result = EnrichResult(entry_id=entry_id, type_id=type_id)

        try:
            # 1. Build prompt
            content = build_enrich_input(entry)
            prompt = ENRICH_PROMPT.format(
                type_id=type_id,
                title=entry.get("title", ""),
                description=entry.get("description", ""),
                content=content,
            )

            # 2. Call LLM
            response = self._llm_fn(prompt)
            if not response:
                result.error = "Empty LLM response"
                result.elapsed = time.monotonic() - t0
                return result

            # 3. Parse
            short, tags = parse_enrichment(response)
            if not short and not tags:
                result.error = "Could not parse LLM response"
                result.elapsed = time.monotonic() - t0
                return result

            result.short = short
            result.tags = tags

            # 4. Store enrichment data
            enrich_data: dict[str, Any] = {"_enriched": True}
            if short:
                enrich_data["_short"] = short
            if tags:
                enrich_data["_tags"] = tags

            self._em.update_entry(type_id, entry_id, data=enrich_data)

            # 5. Re-index if infrastructure available
            if self._builder and self._index:
                result.reindexed = self._reindex_entry(entry, enrich_data)

            result.success = True

        except Exception as e:
            result.error = str(e)

        result.elapsed = time.monotonic() - t0
        return result

    # ════════════════════════════════════════
    #  Batch enrichment
    # ════════════════════════════════════════

    def enrich_batch(
        self,
        *,
        type_id: Optional[str] = None,
        limit: int = 3,
        interrupt_fn: Optional[Callable[[], bool]] = None,
    ) -> BatchResult:
        """Enrich multiple entities in one call.

        Args:
            type_id:      Specific type to enrich (None = auto-select).
            limit:        Max entries to enrich.
            interrupt_fn: Optional callable returning True to stop early.

        Returns:
            BatchResult with per-entry results and stats.
        """
        t0 = time.monotonic()
        batch = BatchResult()

        candidates = self.find_candidates(type_id=type_id, limit=limit)

        for entry in candidates:
            if interrupt_fn and interrupt_fn():
                break

            r = self.enrich_entry(entry)
            batch.results.append(r)

            if r.success:
                batch.enriched += 1
            else:
                batch.failed += 1

        batch.elapsed = time.monotonic() - t0
        return batch

    # ════════════════════════════════════════
    #  Stats
    # ════════════════════════════════════════

    def enrichment_stats(
        self,
        *,
        type_id: Optional[str] = None,
        types: Optional[Sequence[str]] = None,
    ) -> dict[str, Any]:
        """Get enrichment statistics across entity types.

        Returns:
            Dict with total, enriched, pending counts per type.
        """
        if type_id:
            search_types = [type_id]
        elif types:
            search_types = list(types)
        else:
            search_types = list(ENRICHABLE_TYPES)

        stats: dict[str, dict[str, int]] = {}
        total_enriched = 0
        total_pending = 0
        total_count = 0

        for tid in search_types:
            if tid in SKIP_TYPES:
                continue

            result = self._em.list_entries(tid, limit=10000, fields=["*"])
            if not result or not result.get("success"):
                continue

            items = result.get("items", [])
            enriched = sum(
                1 for i in items
                if isinstance(i.get("data"), dict) and i["data"].get("_enriched")
            )
            count = len(items)
            pending = count - enriched

            stats[tid] = {
                "total": count,
                "enriched": enriched,
                "pending": pending,
            }
            total_enriched += enriched
            total_pending += pending
            total_count += count

        return {
            "types": stats,
            "total": total_count,
            "enriched": total_enriched,
            "pending": total_pending,
        }

    # ════════════════════════════════════════
    #  Internal
    # ════════════════════════════════════════

    def _reindex_entry(
        self,
        entry: dict,
        enrich_data: dict,
    ) -> bool:
        """Rebuild descriptor and update universal index.

        Returns True if re-indexing succeeded.
        """
        try:
            # Merge enrichment into entry for descriptor building
            merged = dict(entry)
            data = dict(merged.get("data", {}) or {})
            data.update(enrich_data)
            merged["data"] = data

            # Get type def if registry available
            type_def = None
            if self._registry:
                type_def = self._registry.get(merged.get("type_id", ""))

            # Build updated descriptor
            desc = self._builder.from_entity(merged, type_def)

            # Index it (hash will differ → triggers re-embed)
            self._index.index_one(desc)
            return True
        except Exception:
            return False
