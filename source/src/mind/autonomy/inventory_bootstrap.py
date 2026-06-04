"""Inventory bootstrap (autonomy phase 4).

Pure data-collection module: given a small set of source providers (sync
callables returning iterables of dicts), it seeds ``inventory_item``
entries de-duplicated by ``(kind, key)``.

Source provider contract:
    () -> Iterable[dict] where each dict has at least:
        kind:           str
        title:          str
        key:            str  (stable identifier for dedup)
        surface_label:  str  (optional)
        discovered_via: str  (optional, default "bootstrap_scan")
        extra:          dict (optional, merged into data)

The function never raises on a single source failure — failures are
returned in the result so callers can log them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

DiscoveryRecord = Dict[str, Any]
SourceProvider = Callable[[], Iterable[DiscoveryRecord]]


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    added: tuple[int, ...]
    updated: tuple[int, ...]
    skipped: int
    errors: tuple[str, ...]


def _iso_now() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


def _existing_index(list_entries: Callable[..., dict], type_id: str) -> Dict[Tuple[str, str], dict]:
    res = list_entries(type_id, fields=["*"])
    index: Dict[Tuple[str, str], dict] = {}
    for item in res.get("items", []):
        data = item.get("data", {}) or {}
        key = (str(data.get("kind", "")), str(data.get("dedup_key", "")))
        if key[1]:
            index[key] = item
    return index


def bootstrap(
    sources: Dict[str, SourceProvider],
    *,
    add_entry: Callable[..., dict],
    list_entries: Callable[..., dict],
    update_entry: Optional[Callable[..., dict]] = None,
    type_id: str = "inventory_item",
    user_relevance_default: float = 0.5,
) -> BootstrapResult:
    """Scan all sources and seed inventory_item entries idempotently.

    Args:
        sources: Mapping of source-name → provider callable.
        add_entry: ``EntityManager.add_entry`` shaped callable.
        list_entries: ``EntityManager.list_entries`` shaped callable.
        update_entry: Optional updater for existing entries (no-op if missing).
        type_id: Target entity type (default ``inventory_item``).
        user_relevance_default: Initial relevance hint when none provided.
    """
    existing = _existing_index(list_entries, type_id)
    added: List[int] = []
    updated: List[int] = []
    skipped = 0
    errors: List[str] = []
    now = _iso_now()

    for source_name, provider in sources.items():
        try:
            items = list(provider())
        except Exception as exc:
            errors.append(f"{source_name}: {exc!r}")
            continue

        for record in items:
            kind = str(record.get("kind") or "").strip()
            key = str(record.get("key") or "").strip()
            title = str(record.get("title") or key or kind).strip()
            if not kind or not key or not title:
                skipped += 1
                continue

            data = {
                "kind": kind,
                "dedup_key": key,
                "surface_label": record.get("surface_label", ""),
                "linked_resource_id": record.get("linked_resource_id"),
                "linked_capability_ids": record.get("linked_capability_ids", []),
                "discovered_via": record.get("discovered_via") or "bootstrap_scan",
                "first_seen_ts": now,
                "last_seen_ts": now,
                "seen_count": 0,
                "user_relevance_hint": float(record.get("user_relevance_hint", user_relevance_default)),
                "gateway": bool(record.get("gateway", False)),
                "source": source_name,
            }
            extra = record.get("extra") or {}
            if isinstance(extra, dict):
                data.update(extra)

            idx_key = (kind, key)
            if idx_key in existing:
                if update_entry is not None:
                    entry = existing[idx_key]
                    merged = dict(entry.get("data") or {})
                    merged.update({
                        "last_seen_ts": now,
                        "discovered_via": data["discovered_via"],
                        "surface_label": data["surface_label"] or merged.get("surface_label", ""),
                    })
                    res = update_entry(type_id, entry["id"], data=merged)
                    if res.get("success"):
                        updated.append(int(entry["id"]))
                continue

            res = add_entry(type_id, title, "", data)
            if res.get("success"):
                added.append(int(res["entry"]["id"]))
                existing[idx_key] = res["entry"]
            else:
                skipped += 1

    return BootstrapResult(
        added=tuple(added),
        updated=tuple(updated),
        skipped=skipped,
        errors=tuple(errors),
    )


def increment_seen(
    inventory_item_ids: Iterable[int],
    *,
    get_entry: Callable[..., dict],
    update_entry: Callable[..., dict],
    type_id: str = "inventory_item",
) -> int:
    """Bump ``seen_count`` and ``last_seen_ts`` for the given items."""
    now = _iso_now()
    bumped = 0
    for item_id in inventory_item_ids:
        cur = get_entry(type_id, int(item_id))
        if not cur.get("success"):
            continue
        data = dict(cur["entry"].get("data") or {})
        data["seen_count"] = int(data.get("seen_count", 0)) + 1
        data["last_seen_ts"] = now
        res = update_entry(type_id, int(item_id), data=data)
        if res.get("success"):
            bumped += 1
    return bumped


__all__ = [
    "BootstrapResult",
    "DiscoveryRecord",
    "SourceProvider",
    "bootstrap",
    "increment_seen",
]
