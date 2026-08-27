"""
Parent Chain — Этап G: Tree traversal utilities on top of EntityManager.

Higher-level operations for parent-child entity trees:
  - get_subtree:       Recursive descendants up to max_depth
  - get_root:          Walk ancestor chain to topmost entry
  - get_siblings:      Other children sharing the same parent
  - tree_summary:      Stats: children_count, total_descendants, depth
  - build_chain_context: LLM-ready context string from ancestor chain

All methods accept an EntityManager (or any object with get_entry,
get_children, get_ancestor_chain returning the standard dicts).

Usage:
    from parent_chain import get_subtree, get_root, build_chain_context

    subtree = get_subtree(em, entry_id=42, max_depth=3)
    root = get_root(em, entry_id=42)
    context = build_chain_context(em, entry_id=42)
"""
from __future__ import annotations

from typing import Any, Optional


# ════════════════════════════════════════════
#  Ancestor operations
# ════════════════════════════════════════════

def get_root(em, entry_id: int) -> Optional[dict[str, Any]]:
    """Walk ancestor chain to the topmost entry (no parent_id).

    Args:
        em:       EntityManager-like object with get_ancestor_chain().
        entry_id: Starting entry ID.

    Returns:
        The root entry dict, or None if entry_id not found.
    """
    result = em.get_ancestor_chain(entry_id)
    if not result or not result.get("success"):
        return None
    chain = result.get("chain", [])
    return chain[-1] if chain else None


def get_ancestor_ids(em, entry_id: int) -> list[int]:
    """Get ordered list of ancestor IDs: [self, parent, grandparent, ...].

    Args:
        em:       EntityManager-like object.
        entry_id: Starting entry ID.

    Returns:
        List of integer IDs from self to root.
    """
    result = em.get_ancestor_chain(entry_id)
    if not result or not result.get("success"):
        return []
    return [e["id"] for e in result.get("chain", [])]


# ════════════════════════════════════════════
#  Descendant operations
# ════════════════════════════════════════════

def get_subtree(
    em,
    entry_id: int,
    *,
    max_depth: int = 5,
    type_id: Optional[str] = None,
    include_root: bool = True,
) -> list[dict[str, Any]]:
    """Recursively collect all descendants of an entry.

    Returns a flat list in breadth-first order.
    Each entry gets an extra ``_depth`` field (0 = root).

    Args:
        em:           EntityManager-like object with get_entry(), get_children().
        entry_id:     Root entry ID of the subtree.
        max_depth:    Maximum tree depth to traverse (0 = root only).
        type_id:      Optional filter: only include children of this type.
        include_root: Whether to include the root entry itself.

    Returns:
        Flat list of entry dicts with ``_depth`` field.
    """
    result_list: list[dict[str, Any]] = []

    # Get root entry
    root_result = em.get_entry_by_id(entry_id) if hasattr(em, 'get_entry_by_id') else None
    if root_result is None:
        # Try to find root via type-agnostic lookup
        root_result = _get_entry_any_type(em, entry_id)

    if root_result is None:
        return []

    if include_root:
        root_result["_depth"] = 0
        result_list.append(root_result)

    # BFS traversal
    queue: list[tuple[int, int]] = [(entry_id, 0)]  # (id, depth)
    seen: set[int] = {entry_id}

    while queue:
        current_id, depth = queue.pop(0)
        if depth >= max_depth:
            continue

        children_result = em.get_children(current_id, type_id=type_id)
        if not children_result or not children_result.get("success"):
            continue

        for child in children_result.get("children", []):
            child_id = child["id"]
            if child_id in seen:
                continue
            seen.add(child_id)
            child["_depth"] = depth + 1
            result_list.append(child)
            queue.append((child_id, depth + 1))

    return result_list


def get_descendants_count(
    em,
    entry_id: int,
    *,
    max_depth: int = 10,
    type_id: Optional[str] = None,
) -> int:
    """Count total descendants (excluding root).

    More efficient than get_subtree() if only the count is needed.
    """
    count = 0
    queue: list[tuple[int, int]] = [(entry_id, 0)]
    seen: set[int] = {entry_id}

    while queue:
        current_id, depth = queue.pop(0)
        if depth >= max_depth:
            continue

        children_result = em.get_children(current_id, type_id=type_id)
        if not children_result or not children_result.get("success"):
            continue

        for child in children_result.get("children", []):
            child_id = child["id"]
            if child_id in seen:
                continue
            seen.add(child_id)
            count += 1
            queue.append((child_id, depth + 1))

    return count


# ════════════════════════════════════════════
#  Siblings
# ════════════════════════════════════════════

def get_siblings(
    em,
    entry_id: int,
    *,
    type_id: Optional[str] = None,
    include_self: bool = False,
) -> list[dict[str, Any]]:
    """Get other entries sharing the same parent.

    Args:
        em:           EntityManager-like object.
        entry_id:     Entry whose siblings to find.
        type_id:      Optional type filter (only match siblings of this type).
        include_self: If True, include the entry itself in results.

    Returns:
        List of sibling entry dicts. Empty if entry has no parent.
    """
    entry = _get_entry_any_type(em, entry_id)
    if entry is None:
        return []

    parent_id = entry.get("parent_id")
    if not parent_id:
        return []

    children_result = em.get_children(parent_id, type_id=type_id)
    if not children_result or not children_result.get("success"):
        return []

    siblings = children_result.get("children", [])
    if not include_self:
        siblings = [s for s in siblings if s["id"] != entry_id]

    return siblings


# ════════════════════════════════════════════
#  Tree summary
# ════════════════════════════════════════════

def tree_summary(
    em,
    entry_id: int,
    *,
    max_depth: int = 10,
) -> dict[str, Any]:
    """Compute tree statistics for an entry.

    Returns:
        Dict with: entry_id, children_count, total_descendants,
        depth (from root), max_child_depth, sibling_count, has_parent.
    """
    # Ancestor chain → depth from root
    ancestor_result = em.get_ancestor_chain(entry_id)
    chain = []
    if ancestor_result and ancestor_result.get("success"):
        chain = ancestor_result.get("chain", [])
    depth_from_root = len(chain) - 1 if chain else 0

    # Direct children
    children_result = em.get_children(entry_id)
    children_count = 0
    if children_result and children_result.get("success"):
        children_count = children_result.get("count", 0)

    # Total descendants
    total_descendants = get_descendants_count(em, entry_id, max_depth=max_depth)

    # Max child depth (deepest descendant level)
    max_child_depth = 0
    if total_descendants > 0:
        subtree = get_subtree(em, entry_id, max_depth=max_depth, include_root=False)
        if subtree:
            max_child_depth = max(e.get("_depth", 0) for e in subtree)

    # Siblings
    entry = chain[0] if chain else None
    sibling_count = 0
    has_parent = False
    if entry:
        parent_id = entry.get("parent_id")
        has_parent = parent_id is not None and parent_id != 0
        if has_parent:
            siblings = get_siblings(em, entry_id)
            sibling_count = len(siblings)

    return {
        "entry_id": entry_id,
        "children_count": children_count,
        "total_descendants": total_descendants,
        "depth_from_root": depth_from_root,
        "max_child_depth": max_child_depth,
        "sibling_count": sibling_count,
        "has_parent": has_parent,
    }


# ════════════════════════════════════════════
#  Context builder
# ════════════════════════════════════════════

def build_chain_context(
    em,
    entry_id: int,
    *,
    max_depth: int = 10,
    max_chars: int = 4000,
    include_children: bool = False,
    children_depth: int = 1,
) -> str:
    """Build an LLM-ready context string from the entry's ancestor chain.

    Walks from root → ... → parent → self, rendering each entry as a
    compact block. Optionally includes direct children.

    Args:
        em:               EntityManager-like object.
        entry_id:         Entry to build context for.
        max_depth:        Max ancestors to include.
        max_chars:        Truncate context to this length.
        include_children: Also include direct children summary.
        children_depth:   How many levels of children to include.

    Returns:
        Context string. Empty string if entry not found.
    """
    ancestor_result = em.get_ancestor_chain(entry_id)
    if not ancestor_result or not ancestor_result.get("success"):
        return ""

    chain = ancestor_result.get("chain", [])
    if not chain:
        return ""

    # Reverse: root → ... → self
    chain_reversed = list(reversed(chain))

    parts: list[str] = []
    parts.append("=== Ancestor Chain ===")

    for i, entry in enumerate(chain_reversed):
        indent = "  " * i
        icon = "└─" if i > 0 else "●"
        title = entry.get("title", "?")
        type_id = entry.get("type_id", "?")
        status = entry.get("status", "?")
        eid = entry.get("id", "?")

        line = f"{indent}{icon} [{type_id}] #{eid}: {title} ({status})"
        parts.append(line)

        # Add description for the target entry (last in chain_reversed)
        if i == len(chain_reversed) - 1:
            desc = entry.get("description", "")
            if desc:
                parts.append(f"{indent}   {desc[:500]}")

    if include_children and children_depth > 0:
        children_result = em.get_children(entry_id)
        if children_result and children_result.get("success"):
            children = children_result.get("children", [])
            if children:
                parts.append("")
                parts.append("=== Children ===")
                for child in children[:20]:  # limit
                    title = child.get("title", "?")
                    type_id = child.get("type_id", "?")
                    status = child.get("status", "?")
                    cid = child.get("id", "?")
                    parts.append(f"  ├─ [{type_id}] #{cid}: {title} ({status})")

    context = "\n".join(parts)
    if len(context) > max_chars:
        context = context[:max_chars - 3] + "..."
    return context


# ════════════════════════════════════════════
#  Internals
# ════════════════════════════════════════════

def _get_entry_any_type(em, entry_id: int) -> Optional[dict[str, Any]]:
    """Get entry by ID without knowing its type_id.

    Uses get_ancestor_chain (which is type-agnostic) as a fallback.
    """
    # Try ancestor chain — first element is self
    result = em.get_ancestor_chain(entry_id)
    if result and result.get("success"):
        chain = result.get("chain", [])
        if chain and chain[0].get("id") == entry_id:
            return chain[0]
    return None
