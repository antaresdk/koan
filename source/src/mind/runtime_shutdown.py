"""Graceful runtime shutdown: WAL checkpoint, browser, logs."""
from __future__ import annotations

from typing import Any

from logger import log


def shutdown_runtime(mind: Any) -> None:
    """Best-effort cleanup so disk does not balloon until process exit."""
    tools = getattr(mind, "tools", None)
    if not tools:
        return

    em = getattr(tools, "entity_manager", None)
    db = getattr(em, "db", None) if em else None
    if db is not None:
        try:
            db.checkpoint_wal(truncate=True)
        except Exception as exc:
            log.warn("shutdown", f"SQLite WAL checkpoint: {exc}")
        try:
            db.close()
        except Exception as exc:
            log.warn("shutdown", f"SQLite close: {exc}")

    try:
        from base_plugins.web_browser import _close_browser

        _close_browser()
    except Exception:
        pass

    try:
        rc = getattr(tools, "resource_connector", None)
        if rc is not None and hasattr(rc, "_close_browser"):
            rc._close_browser()
    except Exception:
        pass
