"""Main runtime polls only classified operational state and canonical connectors."""
from __future__ import annotations
import json
from pathlib import Path
import time


def tick(engine, log):
    flags = getattr(engine, "_feature_flags", None) or getattr(engine, "feature_flags", {})
    if not flags.get("perception_global_enabled", True):
        return
    tools = getattr(engine, "_tools_manager", None) or getattr(engine, "tools", None)
    services = getattr(engine, "domain_services", None) or getattr(tools, "domain_services", None)
    if services is None:
        log.warn("perception", "domain services unavailable")
        return
    data_root = getattr(engine, "_data_root", None) or getattr(engine, "data_root", None) or getattr(tools, "data_root", None) or getattr(engine, "workspace", None)
    if data_root:
        from perception.operational_transport import OperationalClient
        for ack in OperationalClient(data_root).poll(services):
            if ack.status not in {"accepted", "duplicate"}:
                log.warn("perception", f"operational delivery {ack.status}: {ack.reason}")
    # Exact connector facts persist in the existing canonical DB; no identities are guessed.
    manager = getattr(tools, "entity_manager", None)
    db = getattr(manager, "db", None)
    fact_importers = None
    if db is not None:
        from perception.connector_facts import ConnectorFacts
        fact_importers = ConnectorFacts(db)
    def importer(name):
        return getattr(engine, f"_perception_{name}", None) or getattr(fact_importers, name, None)
    # Explicit connector importers own their canonical resource schemas.
    if flags.get("enable_perception_file_watch", False) and data_root:
        from perception.file_watch import FileWatchProcessor
        path = Path(data_root) / "_config" / "perception_file_watch.json"
        if path.exists():
            _scan(engine, log, "file_watch", FileWatchProcessor, lambda: {
                "on_file_change": importer("on_file_change"),
                **_file_options(path)})
    if flags.get("enable_perception_inbox", False):
        from perception.inbox import InboxProcessor
        sources = _option(engine, "inbox_sources")
        if sources:
            _scan(engine, log, "inbox", InboxProcessor, lambda: {
                "on_inbox_message": importer("on_inbox_message"), "sources": sources, **_connector_options(engine, "inbox")})
    if flags.get("enable_perception_calendar", False):
        from perception.calendar import CalendarProcessor
        fetch = _option(engine, "calendar_fetch_fn")
        if fetch:
            _scan(engine, log, "calendar", CalendarProcessor, lambda: {
                "on_calendar_event": importer("on_calendar_event"), "fetch_fn": fetch, **_connector_options(engine, "calendar")})
    # PTT is a ready button event, never an audio frame or probe sample.
    if flags.get("enable_wake_word_router", False):
        from perception.wake_word import WakeWordRouter
        event_fn = getattr(engine, "_wake_word_ptt_event_fn", None)
        if event_fn:
            event = event_fn()
            if event:
                ts = event.get("ts", time.time()) if isinstance(event, dict) else time.time()
                result = WakeWordRouter(domain_services=services).on_ptt_pressed(ts=ts)
                if not result.accepted:
                    log.warn("perception", "PTT wake delivery unavailable")


def _scan(engine, log, name, cls, kwargs_fn):
    try:
        attribute = f"_perception_{name}"
        processor = getattr(engine, attribute, None)
        if processor is None:
            kwargs = kwargs_fn()
            callback = next(value for key, value in kwargs.items() if key.startswith("on_"))
            if callback is None:
                raise RuntimeError(f"{name} canonical importer unavailable")
            processor = cls(**kwargs)
            setattr(engine, attribute, processor)
        processor.scan_once(now_ts=time.time())
    except Exception as exc:
        log.warn("perception", f"{name} failed: {type(exc).__name__}")


def _option(engine, name):
    return getattr(engine, f"_perception_{name}", None) or getattr(engine, f"perception_{name}", None)


def _connector_options(engine, subject):
    result = {}
    options = ("max_events_per_scan", "source_device_id") if subject == "inbox" else ("imminent_window_sec", "source_device_id")
    for option in options:
        value = _option(engine, f"{subject}_{option}")
        if value is not None:
            result[option] = value
    return result


def _file_options(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    return {"watched_paths": config.get("paths", []), "allowed_extensions": config.get("extensions"),
            "max_events_per_scan": int(config.get("max_events_per_scan", 200)),
            "max_depth": int(config.get("max_depth", 6)), "source_device_id": str(config.get("source_device_id", "host"))}
