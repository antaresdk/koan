"""Shared no-op base for open-source projection stubs.

This module is a *projection artifact*: it is injected into the public tree by
the exporter and has no counterpart in the upstream source. It provides a
permissive placeholder used by the stub modules that stand in for Excluded-tier
subsystems (identity/PII graph, resource connectors, credential store, etc.).

Anything backed by ``OSSStub`` is a no-op: construction succeeds, attribute
access yields a function that returns ``None``, and the object is falsy. This
lets the public package import and start without shipping the excluded code,
while making it obvious that the feature is unavailable in the open build.
"""

from __future__ import annotations


class OSSStub:
    """Permissive no-op object.

    Not available in the open-source build. Constructing and poking at this
    object never raises; it simply does nothing.
    """

    #: Marker so callers can detect a stubbed subsystem if they choose to.
    __oss_stub__ = True

    def __init__(self, *args, **kwargs) -> None:  # noqa: D401 - no-op
        pass

    def __getattr__(self, name: str):
        def _noop(*args, **kwargs):
            return None

        return _noop

    def __call__(self, *args, **kwargs):
        return None

    def __bool__(self) -> bool:
        return False

    def __iter__(self):
        return iter(())

    def __repr__(self) -> str:
        return f"<OSSStub {type(self).__name__}: not available in open-source build>"


def oss_noop(*args, **kwargs):
    """Module-level no-op callable for stubbed free functions."""
    return None
