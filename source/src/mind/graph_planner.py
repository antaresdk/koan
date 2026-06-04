"""Stub: graph planner (Excluded-tier; not shipped publicly).

The resource/identity graph planner is not part of the open-source build.
"""

from __future__ import annotations

from _oss_stub import OSSStub


class PlanResult(OSSStub):
    """No-op plan result."""


def plan_path(*args, **kwargs):
    """No-op planner: returns an empty plan result."""
    return PlanResult()
