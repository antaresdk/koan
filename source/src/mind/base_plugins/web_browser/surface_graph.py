"""RG-10: surface_transitions recording for the web_browser plugin.

When a successful `action=open` transitions the page from one URL to
another, we mirror that transition into the resource graph as a
`surface_transitions` entry. Surfaces are auto-registered as
`SURFACE_KIND_WEB_PAGE` keyed by host (path-insensitive) so that
``vk.com/feed`` and ``vk.com/groups/X`` share a single surface.

Side-effect-tolerant: any exception is swallowed so the user-visible
browse flow is never blocked by graph bookkeeping.
"""
from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urlparse

try:
    from surface_identity import (
        SURFACE_KIND_WEB_PAGE,
        ensure_device_surface,
        ensure_surface_transition,
    )
except Exception:  # pragma: no cover
    SURFACE_KIND_WEB_PAGE = "web_page"  # type: ignore
    ensure_device_surface = None  # type: ignore
    ensure_surface_transition = None  # type: ignore

try:
    from host_resource_emitter import _host_device_id
except Exception:  # pragma: no cover
    def _host_device_id() -> str:
        return "local-host:unknown"

try:
    from resource_identity import ensure_device_node
except Exception:  # pragma: no cover
    ensure_device_node = None  # type: ignore


# Per-process state: last surface_id we landed on (so we can record
# the transition on the next successful open). Keyed by id(page) is
# unreliable across reloads, so we keep it simple — single-page model.
_LAST_SURFACE_ID: Optional[str] = None


def _host(url: str) -> str:
    try:
        parsed = urlparse(url or "")
        host = (parsed.netloc or parsed.path or url or "").lower()
    except Exception:
        host = (url or "").lower()
    return host.split("/")[0].strip(".") or "unknown"


def _ensure_host_node(em: Any) -> str:
    """Ensure host device_node exists and return its id."""
    device_id = _host_device_id()
    if ensure_device_node is None:
        return device_id
    try:
        return ensure_device_node(
            em, device_id=device_id, label=device_id) or device_id
    except Exception:
        return device_id


def record_open_transition(em: Any, *, url: str,
                           trigger: str = "open") -> None:
    """Record web_browser open() as a surface_transition.

    ``url`` — the URL the page successfully landed on.
    ``trigger`` — how the navigation happened (``open``, ``click_link``).
    """
    global _LAST_SURFACE_ID
    if em is None:
        return
    if ensure_device_surface is None or ensure_surface_transition is None:
        return
    try:
        host = _host(url)
        host_node_id = _ensure_host_node(em)
        new_surface = ensure_device_surface(
            em,
            belongs_to_node_id=host_node_id,
            surface_kind=SURFACE_KIND_WEB_PAGE,
            discriminator=host,
            label=f"web · {host}",
            fingerprint={"host": host},
            summary=f"Web page on {host}",
            source_mode="web_browser",
        )
        if not new_surface:
            return
        prior = _LAST_SURFACE_ID
        if prior and prior != new_surface:
            ensure_surface_transition(
                em,
                from_surface_id=prior,
                to_surface_id=new_surface,
                action_primitive_ref=f"web_browser.{trigger}",
                evidence={"url": url, "trigger": trigger},
            )
        _LAST_SURFACE_ID = new_surface
    except Exception:
        return


def reset_state() -> None:
    """Reset transition tracking (for tests / browser close)."""
    global _LAST_SURFACE_ID
    _LAST_SURFACE_ID = None


__all__ = ["record_open_transition", "reset_state"]
