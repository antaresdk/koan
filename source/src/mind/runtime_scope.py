"""Phase 4 slice 4b — runtime scope helpers for internal-only tool dispatch.

The dispatcher's Phase 2b enforcement (``graph_internal_only_enforced``) blocks
any LLM/agent call to ``internal``-classified raw executors. Legitimate
runtime callers (channel adapters, surface detectors, perception probes) need
a way to declare *"this dispatch is happening on behalf of a runtime, not on
behalf of the LLM"* so the dispatcher can let them through.

Two scopes are exposed here:

* :func:`runtime_probe_scope(target)` — sets ``_runtime_probe_active = True``
  on the dispatcher-like target for the duration of the ``with`` block. This
  is the existing escape hatch the dispatcher already checks via
  ``DispatcherMixin._internal_call_allowed``. Phase 4 just gives callers a
  proper context manager so the flag is always restored, including on
  exception paths and nested usage.
* :func:`call_through_runtime_probe(target, tool_name, **kwargs)` —
  convenience wrapper for adapters that just need to dispatch a single tool
  from inside a runtime probe. Returns whatever ``target.call`` returns.

The helpers are deliberately minimal: they do not own the dispatcher and do
not interact with the GraphGateway envelope/evidence pipeline. Adapters that
want full graph evidence should call through ``GraphGateway.execute`` once
gateway wiring is plumbed (Phase 6). For now, the runtime scope keeps
internal-only tools callable for already-trusted runtime paths once the
``graph_internal_only_enforced`` flag flips on.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator


_FLAG = "_runtime_probe_active"


@contextmanager
def runtime_probe_scope(target: Any) -> Iterator[Any]:
    """Mark ``target`` as a legitimate runtime probe for the duration of the block.

    Restores the previous value (which may have been unset entirely, ``True``
    in nested scopes, or any other truthy value) on exit, even when the
    enclosed code raises.
    """
    if target is None:
        # Nothing to flag — yield to keep the with-statement contract.
        yield target
        return
    sentinel = object()
    previous = getattr(target, _FLAG, sentinel)
    try:
        setattr(target, _FLAG, True)
        yield target
    finally:
        if previous is sentinel:
            try:
                delattr(target, _FLAG)
            except AttributeError:
                pass
        else:
            setattr(target, _FLAG, previous)


def call_through_runtime_probe(target: Any, tool_name: str, **kwargs: Any) -> Any:
    """Dispatch ``target.call(tool_name, **kwargs)`` inside a runtime probe scope.

    Convenience for raw_executor adapters whose only need is to bypass
    Phase 2b enforcement. The caller is responsible for the actual return
    type — whatever ``target.call`` returns is forwarded as-is.
    """
    with runtime_probe_scope(target):
        return target.call(tool_name, **kwargs)


__all__ = [
    "call_through_runtime_probe",
    "runtime_probe_scope",
]
