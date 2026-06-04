"""Phase 5 slice 5c — target resolution for bounded_sync tools.

The :class:`WorkingSetResolver` is a non-invasive helper that, given a
``bounded_sync`` tool name and its kwargs, derives the graph node(s) the
call is operating on and updates the identity registry + working set
accordingly:

* For tools whose target is a **file or directory path** (``read_file``,
  ``write_file``, ``list_dir``, ``tree``, ``find``, ``file_info``,
  ``grep``, ``count_lines``) — registers a ``file`` node and touches it
  in the recency window.
* For tools whose target is a **repository working tree** (``git_*`` and
  ``project_*`` prefixes) — registers a ``repository`` node from the
  ``cwd``/``path``/``repo`` kwarg without touching recency.
* For ``process_*`` tools — registers a ``process`` node from ``pid`` and
  touches it.

Resolution is **best-effort and silent**: any failure (missing registry,
unknown tool, malformed kwargs) returns an empty list and never raises.
This is critical because the resolver runs on the hot path next to every
bounded_sync tool call. Callers must not depend on its side effects for
correctness — only for locality bookkeeping.

The resolver does **not** mutate kwargs and does **not** change tool
return values. Public surface of every tool stays untouched (constraint
from the Phase 5c plan item).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from graph_identity import (
    GraphIdentityError,
    GraphIdentityRegistry,
    GraphNode,
    GraphNodeId,
    canonicalize_path,
)
from working_set import PINNABLE_KINDS, RECENCY_KINDS, WorkingSet


__all__ = [
    "FILE_TARGET_TOOLS",
    "REPOSITORY_TARGET_PREFIXES",
    "PROCESS_TARGET_PREFIXES",
    "WorkingSetResolver",
]


# Tools that operate directly on a filesystem path. Keyword names listed are
# scanned in priority order; the first non-empty value wins.
FILE_TARGET_TOOLS: Mapping[str, Tuple[str, ...]] = {
    "read_file": ("path", "file", "target"),
    "write_file": ("path", "file", "target"),
    "list_dir": ("path", "directory", "target"),
    "tree": ("path", "directory", "target"),
    "find": ("path", "directory", "target"),
    "file_info": ("path", "file", "target"),
    "grep": ("path", "directory", "target"),
    "count_lines": ("path", "file", "target"),
}

# Tool-name prefixes that operate on a repository working tree.
REPOSITORY_TARGET_PREFIXES: Tuple[str, ...] = ("git_", "project_")
# Repository tools scan kwargs in this order.
_REPOSITORY_KEYS: Tuple[str, ...] = ("cwd", "path", "repo", "directory")

# Tool-name prefixes that operate on an OS process.
PROCESS_TARGET_PREFIXES: Tuple[str, ...] = ("process_",)
_PROCESS_KEYS: Tuple[str, ...] = ("pid", "process_id")


def _first_string(kwargs: Mapping[str, Any], keys: Iterable[str]) -> Optional[str]:
    for key in keys:
        value = kwargs.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _coerce_pid(kwargs: Mapping[str, Any], keys: Iterable[str]) -> Optional[int]:
    for key in keys:
        value = kwargs.get(key)
        if isinstance(value, bool):
            continue  # bool is an int subclass — reject explicitly
        if isinstance(value, int) and value >= 0:
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


class WorkingSetResolver:
    """Best-effort target resolver for bounded_sync tools.

    The resolver is constructed with a registry and a working set, both of
    which it shares with whoever wired it (typically ``ToolsManager``).
    """

    def __init__(
        self,
        registry: GraphIdentityRegistry,
        working_set: WorkingSet,
    ) -> None:
        if registry is None:
            raise GraphIdentityError("WorkingSetResolver requires a registry")
        if working_set is None:
            raise GraphIdentityError("WorkingSetResolver requires a WorkingSet")
        self._registry = registry
        self._working_set = working_set

    # -------- public API ------------------------------------------------ #

    @property
    def registry(self) -> GraphIdentityRegistry:
        return self._registry

    @property
    def working_set(self) -> WorkingSet:
        return self._working_set

    def resolve(
        self,
        tool_name: str,
        kwargs: Optional[Mapping[str, Any]] = None,
    ) -> List[GraphNodeId]:
        """Resolve targets for the call; return ids that were registered/touched.

        This method never raises. Errors during resolution are swallowed and
        the partial result (if any) is returned.
        """
        try:
            return self._resolve(tool_name, kwargs or {})
        except Exception:
            return []

    # -------- internals ------------------------------------------------- #

    def _resolve(
        self,
        tool_name: str,
        kwargs: Mapping[str, Any],
    ) -> List[GraphNodeId]:
        name = str(tool_name or "").strip()
        if not name:
            return []
        ids: List[GraphNodeId] = []

        if name in FILE_TARGET_TOOLS:
            path = _first_string(kwargs, FILE_TARGET_TOOLS[name])
            if path is not None:
                node = self._register_safe("file", path=canonicalize_path(path))
                if node is not None:
                    ids.append(node.id)
                    self._touch_safe(node.id)
            return ids

        if name.startswith(REPOSITORY_TARGET_PREFIXES):
            cwd = _first_string(kwargs, _REPOSITORY_KEYS)
            if cwd is not None:
                node = self._register_safe("repository", path=canonicalize_path(cwd))
                if node is not None:
                    ids.append(node.id)
                    # Pinnable kinds are not pushed into recency.
            return ids

        if name.startswith(PROCESS_TARGET_PREFIXES):
            pid = _coerce_pid(kwargs, _PROCESS_KEYS)
            if pid is not None:
                node = self._register_safe("process", pid=pid)
                if node is not None:
                    ids.append(node.id)
                    self._touch_safe(node.id)
            return ids

        return ids

    def _register_safe(self, kind: str, **payload: Any) -> Optional[GraphNode]:
        try:
            return self._registry.register(kind, **payload)
        except Exception:
            return None

    def _touch_safe(self, node_id: GraphNodeId) -> None:
        if node_id.kind not in RECENCY_KINDS:
            return
        try:
            self._working_set.touch(node_id)
        except Exception:
            pass
