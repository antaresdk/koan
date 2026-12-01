"""Graceful runtime shutdown: WAL checkpoint, browser, logs."""
from __future__ import annotations

import time
from typing import Any, Callable

from logger import log


def shutdown_runtime(mind: Any) -> bool:
    """Best-effort cleanup so disk does not balloon until process exit."""
    managed = getattr(mind, "body_image_runtime", None)
    if managed is not None:
        managed.close()
    tools = getattr(mind, "tools", None)
    if not tools:
        return True

    host = getattr(tools, '_body_continuation_host', None)
    if host is not None:
        try:
            if not host.close(timeout=1.0):
                log.warn('shutdown', 'Body continuation cleanup pending')
                return False
        except Exception:
            log.warn('shutdown', 'Body continuation cleanup unavailable')
            return False

    stop_body = getattr(tools, "stop_body_journals", None)
    if callable(stop_body):
        try:
            if not stop_body(timeout=1.0):
                log.warn("shutdown", "Body journal cleanup pending")
                return False
        except Exception:
            log.warn("shutdown", "Body journal cleanup unavailable")
            return False

    namespace = getattr(tools, "_body_namespace_owner", None)
    if namespace is not None:
        try:
            if not namespace.close(timeout=1.0):
                log.warn("shutdown", "Body namespace cleanup pending")
                return False
        except Exception:
            log.warn("shutdown", "Body namespace cleanup unavailable")
            return False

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
        from instruments_path import ensure_instruments_on_path
        ensure_instruments_on_path()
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

    return True


def shutdown_runtime_with_retry(mind: Any, *, attempts: int = 3, delay: float = 0.5,
                                sleep: Callable[[float], None] = time.sleep) -> bool:
    """Retry while a Body journal is live; past the bound SQLite stays open, never closed under it."""
    for attempt in range(1, attempts + 1):
        if shutdown_runtime(mind):
            tracker = getattr(mind, '_model_usage_tracker', None)
            if tracker is not None:
                try:
                    tracker.release_hourly_usage()
                except Exception:
                    log.warn('shutdown', 'Hourly model accounting handoff unavailable')
            return True
        if attempt < attempts:
            sleep(delay)
    log.warn("shutdown", f"Body journal still live after {attempts} attempts: "
                         "SQLite not checkpointed or closed, browsers left open")
    return False
