"""
InstructionIndex — RAG-driven instruction selection for LLM system prompts.

Instead of keyword-matching prompt sections (DYNAMIC_SECTIONS in prompts/base.py),
uses semantic similarity to select the most relevant instructions for a given query.

Each instruction source becomes an InstructionCard indexed in UniversalIndex:
  - Prompt sections (.md files from prompts/)         → kind="rule"
  - Tool descriptions (from tool_schemas.py)          → kind="tool"
  - Plugin instructions (.md from base_plugins/)      → kind="plugin"
  - Entity type definitions (from entity_registry)    → kind="entity_type"
  - Knowledge entries (knowledge_base, skills, ...)   → kind="knowledge"

Architecture:
    InstructionCard = searchable unit of knowledge
    ├── index_text  (≤2000 chars) — for embedding/search
    ├── instruction (full text)   — for inclusion in prompt
    ├── priority    (core/standard/low)
    └── tokens      (pre-estimated)

    build_dynamic(query, budget_tokens) →
        1. Always include CORE cards (identity, rules_core, format_tool)
        2. RAG search → rank remaining cards by similarity
        3. Fill budget with highest-scoring cards
        4. Fallback to keyword matching if no embeddings available

Usage:
    idx = InstructionIndex(universal_index)
    idx.index_all(prompt_builder, plugin_loader, entity_registry)
    cards = idx.select(query="как создать плагин?", budget=4000)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from descriptor import KoanDescriptor, auto_tags


# ════════════════════════════════════════════
#  Constants
# ════════════════════════════════════════════

# Approximate tokens per char for Russian+English mixed text
_CHARS_PER_TOKEN = 3.5

# Max chars for index_text (embedding input limit for nomic-embed-text)
MAX_INDEX_TEXT = 1800

# Default token budget for matched (non-core) instructions
DEFAULT_MATCHED_BUDGET = 4000

# Priority weights for scoring
PRIORITY_WEIGHT = {
    "core": 10.0,      # always included, not scored
    "standard": 1.0,
    "low": 0.5,
}

# Sections that are ALWAYS included (core priority)
CORE_SECTIONS = frozenset({
    "identity", "language", "rules_core", "rules_speed",
    "rules_privacy", "format_tool",
})

# Sections with standard priority (semantic match)
STANDARD_SECTIONS = frozenset({
    "rules_answer", "rules_code", "rules_files", "rules_plugins",
    "rules_entities", "rules_build", "rules_gui", "rules_env",
    "rules_search", "rules_clarification", "self_awareness",
    "format_plan", "reasoning", "rules_general", "rules_web",
    "rules_login_algorithm", "rules_channels", "rules_channel_adapters",
    "rules_research", "rules_selfgui",
})

# Kind prefix for InstructionIndex refs (distinct from UniversalIndex)
_INSTRUCTION_KIND = "instruction"


# ════════════════════════════════════════════
#  InstructionCard
# ════════════════════════════════════════════

@dataclass(slots=True)
class InstructionCard:
    """A unit of knowledge that can be included in an LLM system prompt.

    Attributes:
        id:          Unique identifier (e.g. "rule:rules_plugins", "plugin:web_browser")
        kind:        Category: rule, tool, plugin, entity_type, knowledge
        priority:    core (always) | standard | low
        index_text:  Short text for embedding search (≤2000 chars)
        instruction: Full instruction text for the prompt
        tokens:      Estimated token count of instruction
        tags:        Keywords for fallback matching
    """
    id: str
    kind: str
    priority: str = "standard"
    index_text: str = ""
    instruction: str = ""
    tokens: int = 0
    tags: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.tokens and self.instruction:
            self.tokens = max(1, int(len(self.instruction) / _CHARS_PER_TOKEN))


# ════════════════════════════════════════════
#  InstructionIndex
# ════════════════════════════════════════════

class InstructionIndex:
    """RAG-driven instruction selection for system prompts.

    Wraps UniversalIndex for instruction-specific indexing and retrieval.
    Falls back to keyword matching when embeddings are unavailable.
    """

    def __init__(self, universal_index=None):
        """
        Args:
            universal_index: UniversalIndex instance (or None for keyword-only mode)
        """
        self._uidx = universal_index
        self._cards: Dict[str, InstructionCard] = {}  # id → card
        self._indexed = False

    @property
    def ready(self) -> bool:
        """True if semantic search is available."""
        return self._uidx is not None and self._uidx.ready

    @property
    def card_count(self) -> int:
        return len(self._cards)

    # ── Card Registration ──

    def register(self, card: InstructionCard) -> None:
        """Register an instruction card (adds to local registry)."""
        self._cards[card.id] = card

    def get_card(self, card_id: str) -> Optional[InstructionCard]:
        return self._cards.get(card_id)

    # ── Indexing Sources ──

    def index_rules(self, prompt_builder) -> int:
        """Index prompt .md sections as instruction cards.

        Args:
            prompt_builder: PromptBuilder instance

        Returns:
            Number of cards registered
        """
        count = 0
        all_sections = CORE_SECTIONS | STANDARD_SECTIONS

        for section_name in all_sections:
            text = prompt_builder._load(section_name)
            if not text:
                continue

            priority = "core" if section_name in CORE_SECTIONS else "standard"

            # index_text: section name + first ~1500 chars for embedding
            idx_text = f"{section_name}: {text[:MAX_INDEX_TEXT]}"
            tags = auto_tags(text, max_tags=15)

            card = InstructionCard(
                id=f"rule:{section_name}",
                kind="rule",
                priority=priority,
                index_text=idx_text,
                instruction=text,
                tags=tags,
            )
            self.register(card)
            count += 1

        return count

    def index_tools(self, tool_schemas: dict) -> int:
        """Index builtin tool descriptions as instruction cards.

        Groups tools by category for efficiency — one card per ~5 tools.

        Args:
            tool_schemas: dict of {name: schema_dict} from tool_schemas.py

        Returns:
            Number of cards registered
        """
        count = 0
        # Index each tool individually (compact instructionless cards)
        for name, schema in tool_schemas.items():
            desc = ""
            if isinstance(schema, dict):
                fn = schema.get("function", schema)
                desc = fn.get("description", "")

            idx_text = f"tool {name}: {desc[:500]}"
            card = InstructionCard(
                id=f"tool:{name}",
                kind="tool",
                priority="low",
                index_text=idx_text,
                instruction="",  # tools don't add prompt text, just selection
                tokens=0,
                tags=auto_tags(f"{name} {desc}", max_tags=8),
            )
            self.register(card)
            count += 1

        return count

    def index_plugins(self, plugin_loader) -> int:
        """Index plugin instructions (.md files) as instruction cards.

        Args:
            plugin_loader: PluginLoader instance with loaded plugins

        Returns:
            Number of cards registered
        """
        count = 0
        for name in plugin_loader.names:
            info = plugin_loader.get_plugin_info(name)
            if not info:
                continue

            desc = info.get("description", "")
            instructions = info.get("instructions", "")
            short_desc = info.get("short_description", "")
            plugin_tags = info.get("tags", [])

            # Build index text from available metadata
            idx_parts = [f"plugin {name}"]
            if short_desc:
                idx_parts.append(short_desc)
            elif desc:
                idx_parts.append(desc[:300])
            if plugin_tags:
                idx_parts.append(" ".join(str(t) for t in plugin_tags))
            idx_text = ": ".join(idx_parts)[:MAX_INDEX_TEXT]

            # Instruction is the full .md content (if available)
            instruction = instructions or desc or ""

            card = InstructionCard(
                id=f"plugin:{name}",
                kind="plugin",
                priority="standard" if instruction else "low",
                index_text=idx_text,
                instruction=instruction,
                tags=auto_tags(f"{name} {desc} {' '.join(str(t) for t in plugin_tags)}",
                               max_tags=10),
            )
            self.register(card)
            count += 1

        return count

    def index_entity_types(self, entity_registry) -> int:
        """Index entity type definitions as instruction cards.

        Args:
            entity_registry: EntityTypeRegistry instance

        Returns:
            Number of cards registered
        """
        count = 0
        try:
            known_types = entity_registry.known_types()
        except Exception:
            return 0

        for type_def in known_types:
            type_id = type_def.type_id
            title = getattr(type_def, 'title', type_id)
            desc_parts = [f"entity type {type_id} ({title})"]

            # Include schema fields if available
            fields = getattr(type_def, 'fields', None)
            if fields:
                field_names = [f.get("name", "") for f in fields if isinstance(f, dict)]
                desc_parts.append(f"fields: {', '.join(field_names)}")

            idx_text = " ".join(desc_parts)[:MAX_INDEX_TEXT]

            card = InstructionCard(
                id=f"entity_type:{type_id}",
                kind="entity_type",
                priority="low",
                index_text=idx_text,
                instruction="",  # entity types are listed in tools prompt
                tokens=0,
                tags=auto_tags(idx_text, max_tags=8),
            )
            self.register(card)
            count += 1

        return count

    # ── Batch Indexing ──

    def index_all(self, *, prompt_builder=None, plugin_loader=None,
                  tool_schemas=None, entity_registry=None) -> Dict[str, int]:
        """Index all available sources. Returns per-source counts.

        After registering cards locally, pushes them to UniversalIndex
        for semantic search.
        """
        stats = {}

        if prompt_builder:
            stats["rules"] = self.index_rules(prompt_builder)
        if tool_schemas:
            stats["tools"] = self.index_tools(tool_schemas)
        if plugin_loader:
            stats["plugins"] = self.index_plugins(plugin_loader)
        if entity_registry:
            stats["entity_types"] = self.index_entity_types(entity_registry)

        stats["total"] = sum(stats.values())

        # Push to UniversalIndex for semantic search
        if self._uidx and self._uidx.ready:
            self._push_to_index()
            self._indexed = True

        return stats

    def reindex_plugins(self, plugin_loader) -> Dict[str, int]:
        """Re-index plugin cards after reload (create/edit/remove/reset).

        Removes stale plugin cards (both local registry and UniversalIndex),
        re-scans the plugin_loader, then pushes fresh descriptors.

        Returns:
            {"registered": N, "removed": M} counts
        """
        # 1. Snapshot old plugin card ids
        old_ids = [cid for cid, c in self._cards.items() if c.kind == "plugin"]

        # 2. Remove from UniversalIndex (if indexed previously)
        removed = 0
        if self._uidx and self._uidx.ready:
            for cid in old_ids:
                try:
                    if self._uidx.remove(cid):
                        removed += 1
                except Exception:
                    pass

        # 3. Drop from local registry
        for cid in old_ids:
            self._cards.pop(cid, None)

        # 4. Re-index from plugin_loader
        registered = self.index_plugins(plugin_loader)

        # 5. Push fresh cards to UniversalIndex
        if self._uidx and self._uidx.ready:
            self._push_to_index()
            self._indexed = True

        return {"registered": registered, "removed": removed}

    def _push_to_index(self) -> Dict[str, int]:
        """Push registered cards to UniversalIndex as descriptors."""
        descriptors = []
        for card in self._cards.values():
            if not card.index_text:
                continue
            desc = KoanDescriptor(
                kind=_INSTRUCTION_KIND,
                ref=card.id,
                tags=card.tags,
                short=card.index_text[:200],
                full=card.index_text,
            )
            descriptors.append(desc)

        if descriptors:
            return self._uidx.index_batch(descriptors)
        return {"indexed": 0, "skipped": 0, "failed": 0}

    # ── Selection (Main API) ──

    def select(self, query: str, *,
               budget: int = DEFAULT_MATCHED_BUDGET,
               mode: str = "chat") -> List[InstructionCard]:
        """Select relevant instruction cards for a query.

        1. Always includes CORE cards (identity, rules_core, etc.)
        2. Finds relevant cards via RAG search (or keyword fallback)
        3. Fills remaining token budget with highest-scoring cards

        Args:
            query: User's question or task description
            budget: Maximum total tokens for the result
            mode: Operating mode (chat, task, reflect, etc.)

        Returns:
            Ordered list of InstructionCards to include in system prompt
        """
        result: List[InstructionCard] = []
        used_budget = 0
        selected_ids: set[str] = set()

        # Step 1: Always include core cards
        for card_id, card in self._cards.items():
            if card.priority == "core" and card.instruction:
                result.append(card)
                used_budget += card.tokens
                selected_ids.add(card_id)

        remaining_budget = budget - used_budget
        if remaining_budget <= 0:
            return result

        # Step 2: Find relevant cards
        scored_cards = self._search(query, selected_ids)

        # Step 3: Fill budget
        for score, card in scored_cards:
            if card.id in selected_ids:
                continue
            # Tool cards have empty `instruction` but their `id` is used
            # downstream to look up tool schemas — keep them.
            if not card.instruction and card.kind != "tool":
                continue
            if card.tokens > remaining_budget:
                continue
            result.append(card)
            used_budget += card.tokens
            remaining_budget -= card.tokens
            selected_ids.add(card.id)
            if remaining_budget <= 0:
                break

        return result

    def _search(self, query: str,
                exclude: set[str]) -> List[tuple[float, InstructionCard]]:
        """Search for relevant cards. Returns (score, card) pairs sorted desc.

        Uses semantic search if available, falls back to keyword matching.
        """
        scored: List[tuple[float, InstructionCard]] = []

        if self.ready and self._indexed:
            # Semantic search via UniversalIndex.
            # NOTE: cards are stored under per-kind type_ids (__rule, __tool,
            # __plugin, __type) — not "__instruction" — so we can't use
            # kind_filter here. Instead we filter post-hoc by looking up
            # refs in our local card registry.
            results = self._uidx.search(
                query,
                top_k=40,
                min_score=0.20,
            )
            for r in results:
                ref = r.get("ref", "")
                card = self._cards.get(ref)
                if card and card.id not in exclude and card.priority != "core":
                    sim = r.get("score", 0)
                    weight = PRIORITY_WEIGHT.get(card.priority, 1.0)
                    scored.append((sim * weight, card))
        else:
            # Fallback: keyword matching (equivalent to DYNAMIC_SECTIONS)
            scored = self._keyword_match(query, exclude)

        scored.sort(key=lambda x: x[0], reverse=True)
        return scored

    def _keyword_match(self, query: str,
                       exclude: set[str]) -> List[tuple[float, InstructionCard]]:
        """Fallback keyword-based matching when embeddings unavailable.

        Uses card tags to score against query words.
        """
        scored = []
        query_lower = query.lower() if query else ""
        if not query_lower:
            return scored

        query_words = set(query_lower.split())

        for card in self._cards.values():
            if card.id in exclude or card.priority == "core":
                continue
            if not card.instruction and card.kind != "tool":
                continue

            # Score by tag overlap
            tag_overlap = sum(1 for t in card.tags if t in query_lower)
            word_overlap = sum(1 for t in card.tags if t in query_words)

            if tag_overlap > 0:
                # Normalize to 0-1 range, max ~0.8 for keyword match
                score = min(0.8, (tag_overlap * 0.15 + word_overlap * 0.1))
                weight = PRIORITY_WEIGHT.get(card.priority, 1.0)
                scored.append((score * weight, card))

        return scored

    # ── Prompt Assembly ──

    def build_prompt(self, query: str, *,
                     budget: int = DEFAULT_MATCHED_BUDGET,
                     mode: str = "chat",
                     extra_sections: Optional[List[str]] = None,
                     **kwargs) -> str:
        """Build a system prompt from selected instruction cards.

        Convenience method combining select() + text assembly.

        Args:
            query: User's question or task description
            budget: Token budget for instructions
            mode: Operating mode
            extra_sections: Additional section names to force-include
            **kwargs: Variable substitutions ({workspace}, {model}, etc.)

        Returns:
            Assembled system prompt text
        """
        cards = self.select(query, budget=budget, mode=mode)

        # Force-include extra sections
        if extra_sections:
            selected_ids = {c.id for c in cards}
            for section in extra_sections:
                card_id = f"rule:{section}"
                if card_id not in selected_ids:
                    card = self._cards.get(card_id)
                    if card and card.instruction:
                        cards.append(card)

        # Assemble prompt text
        parts = []
        for card in cards:
            text = card.instruction
            if text:
                for k, v in kwargs.items():
                    text = text.replace(f"{{{k}}}", str(v))
                parts.append(text)

        return "\n\n".join(parts)
