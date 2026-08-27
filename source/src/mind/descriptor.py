"""
KoanDescriptor — Этап B2: Progressive disclosure for entities, tools, plugins.

4-level descriptor system:
  Level 0 (tags)     — keyword list for vector/FTS search (0 tokens)
  Level 1 (short)    — one-line scan summary (≤50 tokens)
  Level 2 (full)     — detailed description for decision-making (≤500 tokens)
  Level 3 (content)  — lazy-loaded full content (unlimited)

DescriptorBuilder creates KoanDescriptor from 4 sources:
  - Entity entries   (via EntityTypeDef.descriptor templates)
  - Builtin tools    (from tool_schemas)
  - Plugins          (from TOOL_NAME/TOOL_DESCRIPTION/TOOL_TAGS)
  - Entity types     (from EntityTypeDef metadata)

Usage:
    from descriptor import KoanDescriptor, DescriptorBuilder
    builder = DescriptorBuilder()

    # From entity entry
    desc = builder.from_entity(entry_dict, type_def)
    print(desc.short)

    # From tool schema
    desc = builder.from_tool("read_file", "Read file contents", schema_dict)
    print(desc.tags)

    # Lazy content loading
    if desc.content_fn:
        full_text = desc.content_fn()
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

# Lazy import to avoid circular dependency
# from entity_registry import EntityTypeDef, DescriptorConfig


# ════════════════════════════════════════════
#  Auto-tag extraction
# ════════════════════════════════════════════

# Common stop words (RU + EN) to skip during auto-tagging
_STOP_WORDS = frozenset({
    # Russian
    "для", "или", "при", "что", "это", "как", "все", "его", "она",
    "они", "мой", "был", "быть", "уже", "ещё", "нет", "так", "тоже",
    "если", "где", "чем", "тут", "там", "ему", "его", "без", "под",
    "над", "при", "между", "через", "после", "перед",
    # English
    "the", "and", "for", "with", "from", "that", "this", "not",
    "are", "was", "were", "been", "have", "has", "had", "but",
    "can", "will", "all", "any", "one", "two",
})

_WORD_RE = re.compile(r'[а-яёa-z]{3,}', re.IGNORECASE)


def auto_tags(text: str, *, max_tags: int = 10) -> tuple[str, ...]:
    """Extract meaningful keywords from text as tags.

    Filters stop words, deduplicates, lowercases.
    Returns up to max_tags unique tags.
    """
    if not text:
        return ()
    words = _WORD_RE.findall(text.lower())
    unique: list[str] = []
    seen: set[str] = set()
    for w in words:
        if w not in _STOP_WORDS and w not in seen:
            seen.add(w)
            unique.append(w)
    return tuple(unique[:max_tags])


# ════════════════════════════════════════════
#  KoanDescriptor
# ════════════════════════════════════════════

@dataclass(slots=True)
class KoanDescriptor:
    """Progressive disclosure descriptor for any Koan object.

    Attributes:
        kind:         Object type: "entity", "tool", "plugin", "type"
        ref:          Unique reference: "entity:42", "tool:read_file", etc.
        tags:         Level 0: keywords for search indexing
        short:        Level 1: one-line scan summary (≤50 tokens)
        full:         Level 2: detailed description (≤500 tokens)
        content_fn:   Level 3: lazy-loaded full content callable
        content_size: Estimated token count for budget planning
    """
    kind: str
    ref: str
    tags: tuple[str, ...] = ()
    short: str = ""
    full: str = ""
    content_fn: Optional[Callable[[], str]] = None
    content_size: int = 0

    @property
    def index_text(self) -> str:
        """Concatenated text for vector embedding (tags + short + full)."""
        parts = [" ".join(self.tags), self.short, self.full]
        return "\n".join(p for p in parts if p)


# ════════════════════════════════════════════
#  Template rendering
# ════════════════════════════════════════════

def _resolve_field(data: dict, path: str) -> str:
    """Resolve a dotted field path against a dict.

    Supports: "title", "data.topic", "data.nested.key"
    Returns "" if any part is missing.
    """
    parts = path.split(".")
    current = data
    for part in parts:
        if isinstance(current, dict):
            current = current.get(part, "")
        else:
            return ""
    if current is None:
        return ""
    if isinstance(current, (list, dict)):
        return str(current)
    return str(current)


# Pattern: {field} or {field:.500} (with optional truncation)
_TEMPLATE_RE = re.compile(r'\{([^}:]+)(?::\.(\d+))?\}')


def render_template(template: str, data: dict) -> str:
    """Render a template string with field substitution.

    Supported syntax:
      {field}       → resolve field path from data
      {field:.500}  → resolve and truncate to 500 chars

    Unknown fields resolve to empty string (no error).
    """
    def _replace(m: re.Match) -> str:
        field_path = m.group(1).strip()
        max_len = m.group(2)
        value = _resolve_field(data, field_path)
        if max_len and value:
            limit = int(max_len)
            if len(value) > limit:
                value = value[:limit] + "…"
        return value

    result = _TEMPLATE_RE.sub(_replace, template)
    # Clean up multiple newlines and trailing whitespace
    result = re.sub(r'\n{3,}', '\n\n', result)
    return result.strip()


# ════════════════════════════════════════════
#  DescriptorBuilder
# ════════════════════════════════════════════

def _estimate_tokens(text: str) -> int:
    """Rough token estimate: ~4 chars per token for mixed RU/EN."""
    return max(1, len(text) // 4) if text else 0


class DescriptorBuilder:
    """Builds KoanDescriptor from various sources.

    Stateless builder — safe to reuse across calls.
    """

    # ── Entity entries ──

    def from_entity(self, entry: dict, type_def=None) -> KoanDescriptor:
        """Build descriptor from an entity entry dict.

        Args:
            entry: Entity dict with id, title, description, data, type_id, etc.
            type_def: Optional EntityTypeDef for template-based rendering.
                      If None, uses default templates.
        """
        type_id = entry.get("type_id", "unknown")
        entry_id = entry.get("id", 0)
        ref = f"entity:{type_id}:{entry_id}"

        # Get descriptor config
        desc_cfg = None
        if type_def is not None:
            desc_cfg = getattr(type_def, 'descriptor', None)

        # Flatten entry for template rendering: merge data into top level
        flat = dict(entry)
        data = entry.get("data", {})
        if isinstance(data, dict):
            flat["data"] = data
        else:
            flat["data"] = {}

        # Tags
        tags_list: list[str] = []
        if desc_cfg:
            tags_list.extend(desc_cfg.tags)
            # From tag_sources
            for src in desc_cfg.tag_sources:
                value = _resolve_field(flat, src)
                if value:
                    tags_list.extend(auto_tags(value, max_tags=3))
            if desc_cfg.auto_tags:
                tags_list.extend(auto_tags(
                    f"{entry.get('title', '')} {entry.get('description', '')}",
                    max_tags=5,
                ))
        else:
            tags_list.extend(auto_tags(
                f"{entry.get('title', '')} {entry.get('description', '')}",
                max_tags=8,
            ))
        # Deduplicate preserving order
        seen: set[str] = set()
        unique_tags: list[str] = []
        for t in tags_list:
            tl = t.lower()
            if tl not in seen:
                seen.add(tl)
                unique_tags.append(tl)
        tags = tuple(unique_tags[:15])

        # Short (Level 1)
        if desc_cfg and desc_cfg.short_template != "{title}":
            short = render_template(desc_cfg.short_template, flat)
        else:
            short = entry.get("title", "")
        # Enforce budget
        if len(short) > 200:
            short = short[:197] + "…"

        # Full (Level 2)
        if desc_cfg and desc_cfg.full_template != "{title}\n{description}":
            full = render_template(desc_cfg.full_template, flat)
        else:
            title = entry.get("title", "")
            desc = entry.get("description", "")
            full = f"{title}\n{desc}" if desc else title

        # Content function (Level 3)
        content_parts: list[str] = []
        if desc_cfg and desc_cfg.content_fields:
            for cf in desc_cfg.content_fields:
                val = _resolve_field(flat, cf)
                if val:
                    content_parts.append(val)
        if not content_parts:
            # Default: description + data dump
            if entry.get("description"):
                content_parts.append(entry["description"])
            if data:
                content_parts.append(str(data))

        content_text = "\n\n".join(content_parts) if content_parts else ""
        content_fn = (lambda t=content_text: t) if content_text else None

        return KoanDescriptor(
            kind="entity",
            ref=ref,
            tags=tags,
            short=short,
            full=full,
            content_fn=content_fn,
            content_size=_estimate_tokens(content_text),
        )

    # ── Builtin tools ──

    def from_tool(self, name: str, description: str,
                  schema: Optional[dict] = None) -> KoanDescriptor:
        """Build descriptor from a builtin tool definition.

        Args:
            name: Tool function name (e.g., "read_file")
            description: Tool description text
            schema: Optional JSON Schema dict with parameters
        """
        ref = f"tool:{name}"

        # Tags from name + description
        name_parts = name.replace("_", " ").split()
        tags_list = list(auto_tags(" ".join(name_parts), max_tags=3))
        tags_list.extend(auto_tags(description, max_tags=7))
        tags = tuple(dict.fromkeys(tags_list))[:10]

        # Short: name + first sentence
        first_sentence = description.split(".")[0] if description else name
        short = f"{name}: {first_sentence}"
        if len(short) > 200:
            short = short[:197] + "…"

        # Full: name + description + params
        full_parts = [f"Tool: {name}", description]
        if schema and "properties" in schema:
            params = schema["properties"]
            param_lines = []
            for pname, pdef in params.items():
                pdesc = pdef.get("description", "")
                param_lines.append(f"  - {pname}: {pdesc}")
            if param_lines:
                full_parts.append("Parameters:\n" + "\n".join(param_lines))
        full = "\n".join(full_parts)

        # Content: full schema dump
        content = ""
        if schema:
            import json
            content = json.dumps(schema, ensure_ascii=False, indent=2)

        return KoanDescriptor(
            kind="tool",
            ref=ref,
            tags=tags,
            short=short,
            full=full,
            content_fn=(lambda c=content: c) if content else None,  # type: ignore[misc]
            content_size=_estimate_tokens(content),
        )

    # ── Plugins ──

    def from_plugin(self, info: dict) -> KoanDescriptor:
        """Build descriptor from a plugin info dict.

        Expected keys: name, description, args, tags (optional), short (optional).
        """
        name = info.get("name", "unknown")
        ref = f"plugin:{name}"

        # Tags: prefer TOOL_TAGS, fallback to auto-extract
        plugin_tags = info.get("tags", [])
        if isinstance(plugin_tags, str):
            plugin_tags = [t.strip() for t in plugin_tags.split(",")]
        tags_list = list(plugin_tags)
        tags_list.extend(auto_tags(
            info.get("description", ""),
            max_tags=max(0, 10 - len(tags_list)),
        ))
        tags = tuple(dict.fromkeys(t.lower() for t in tags_list if t))[:10]

        # Short: prefer TOOL_SHORT, fallback
        short = info.get("short", "")
        if not short:
            desc = info.get("description", "")
            short = f"{name}: {desc[:90]}" if desc else name
        if len(short) > 200:
            short = short[:197] + "…"

        # Full
        full_parts = [f"Plugin: {name}"]
        desc = info.get("description", "")
        if desc:
            full_parts.append(desc)
        args = info.get("args", {})
        if args:
            arg_lines = [f"  - {k}: {v}" for k, v in args.items()]
            full_parts.append("Arguments:\n" + "\n".join(arg_lines))
        full = "\n".join(full_parts)

        # Content: source code if available
        source = info.get("source", "")
        instructions = info.get("instructions", "")
        content = f"{source}\n\n{instructions}".strip() if source or instructions else ""

        return KoanDescriptor(
            kind="plugin",
            ref=ref,
            tags=tags,
            short=short,
            full=full,
            content_fn=(lambda c=content: c) if content else None,  # type: ignore[misc]
            content_size=_estimate_tokens(content),
        )

    # ── Entity types ──

    def from_type(self, type_def) -> KoanDescriptor:
        """Build descriptor from an EntityTypeDef.

        Useful for indexing type definitions themselves,
        enabling "what types exist?" search.
        """
        td = type_def
        ref = f"type:{td.type_id}"

        # Tags
        tags_list = [td.type_id]
        desc_cfg = getattr(td, 'descriptor', None)
        if desc_cfg and desc_cfg.tags:
            tags_list.extend(desc_cfg.tags)
        tags_list.extend(auto_tags(
            f"{td.title} {td.description}",
            max_tags=5,
        ))
        tags = tuple(dict.fromkeys(t.lower() for t in tags_list if t))[:10]

        # Short
        icon = f"{td.icon} " if td.icon else ""
        short = f"{icon}{td.title} ({td.type_id})"

        # Full
        full_parts = [f"Entity Type: {td.title} ({td.type_id})"]
        if td.description:
            full_parts.append(td.description)
        attrs: list[str] = []
        if td.builtin:
            attrs.append("builtin")
        if td.lifecycle.enabled:
            attrs.append(f"lifecycle (initial={td.lifecycle.initial_status})")
        if td.feed.enabled:
            attrs.append(f"feed ({len(td.feed.event_types)} events)")
        if td.queue.enabled:
            attrs.append(f"queue (mode={td.queue.mode})")
        if td.audit_protected:
            attrs.append("audit-protected")
        if attrs:
            full_parts.append("Properties: " + ", ".join(attrs))
        if td.schema:
            schema_fields = ", ".join(td.schema.keys())
            full_parts.append(f"Schema: {schema_fields}")
        full = "\n".join(full_parts)

        return KoanDescriptor(
            kind="type",
            ref=ref,
            tags=tags,
            short=short,
            full=full,
        )
