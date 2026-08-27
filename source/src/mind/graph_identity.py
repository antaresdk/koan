"""Stub: graph identity registry (Excluded-tier; not in the open-source build).

The identity/resource graph is not part of the public build. This stub exposes
just the names that Core read-models (working_set, working_set_resolver) import
so the package stays import-clean.
"""

from __future__ import annotations

from _oss_stub import OSSStub


class GraphIdentityError(Exception):
    """No-op error type for the absent identity graph."""


GraphNodeId = str


class GraphNode(OSSStub):
    """No-op graph node."""


class GraphIdentityRegistry(OSSStub):
    """No-op identity registry. The identity graph is not shipped publicly."""


def canonicalize_path(path=None, *args, **kwargs):
    """No-op path canonicalizer: echoes the input unchanged."""
    return path
