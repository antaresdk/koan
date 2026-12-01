"""Canonical episode receipts and confirmed device history.

Capture streams and timestamp-based causal heuristics are deliberately absent.
Transitions of the old resource graph are not read (ГР-13): only the removed
Cartographer bridge proved them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from threading import RLock
from typing import Any
from domain_services import ActionReceipt, DeliveryAck


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def make_action_writer(entity_manager):
    """Commit completed own actions; acknowledgement follows canonical commit.

    The stable key is action id + status, independent of transport retries.
    Started state is bounded by active actions and is not an episode history.
    """
    lock = RLock()
    active = {}

    def record(receipt: ActionReceipt) -> DeliveryAck:
        mid = receipt.meta.message_id
        if receipt.actor != "koan":
            return DeliveryAck(mid, "rejected", "actor_not_proven")
        if entity_manager is None:
            return DeliveryAck(mid, "unavailable", "canonical_database_missing", True)
        with lock:
            try:
                if receipt.status == "started":
                    active[receipt.action_id] = receipt.meta.observed_at
                    if len(active) > 256:
                        active.pop(next(iter(active)))
                    return DeliveryAck(mid, "accepted")
                with entity_manager.db.atomic_write():
                    key = f"{receipt.action_id}:{receipt.status}"
                    result = entity_manager.list_entries("episode", fields=["*"],
                        filter_field="data.action_id", filter_value=receipt.action_id)
                    if not result.get("success"):
                        return DeliveryAck(mid, "unavailable", "canonical_read_failed", True)
                    episodes = result.get("items", [])
                    for entry in episodes:
                        data = entry.get("data") or {}
                        if data.get("receipt_id") == key:
                            return DeliveryAck(mid, "duplicate")
                        if data.get("action_id") == receipt.action_id and data.get("status") in ("succeeded", "failed", "blocked"):
                            return DeliveryAck(mid, "rejected", "conflicting_terminal_receipt")
                    cause = None
                    if receipt.cause_action_id and receipt.cause_action_id != receipt.action_id:
                        previous = entity_manager.list_entries("episode", fields=["*"],
                            filter_field="data.action_id", filter_value=receipt.cause_action_id)
                        for entry in previous.get("items", []):
                            data = entry.get("data") or {}
                            if data.get("action_id") == receipt.cause_action_id and data.get("actor") == "koan" and data.get("receipt_id"):
                                cause = receipt.cause_action_id
                                break
                    start = active.get(receipt.action_id, receipt.meta.observed_at)
                    payload = {
                        "receipt_id": key, "delivery_id": mid, "action_id": receipt.action_id,
                        "actor": "koan", "status": receipt.status,
                        "kind": "blocker" if receipt.status == "blocked" else "action_receipt",
                        "primary_tool": receipt.tool_name,
                        "summary": f"{receipt.tool_name}: {receipt.status}",
                        "device_id": receipt.meta.device_id, "device_ids": [receipt.meta.device_id],
                        "ts_start": _iso(start), "ts_end": _iso(receipt.meta.observed_at),
                        "duration_ms": max(0, round((receipt.meta.observed_at-start)*1000)),
                        "evidence_refs": list(receipt.resource_refs),
                        "causality": "verified" if cause else "unknown",
                    }
                    if cause:
                        payload["cause_action_id"] = cause
                    result = entity_manager.add_entry("episode", payload["summary"], "", payload,
                        action_uuid=receipt.action_id)
                    if not result.get("success"):
                        return DeliveryAck(mid, "unavailable", "canonical_commit_failed", True)
                active.pop(receipt.action_id, None)
                return DeliveryAck(mid, "accepted")
            except Exception:
                return DeliveryAck(mid, "unavailable", "canonical_commit_failed", True)
    return record


def read_canonical_history(entity_manager, *, limit=20) -> dict[str, Any]:
    """Read prepared episodes and confirmed device outcomes from the main database.

    Ledger queries select only IDs. They cannot return capture payloads or PNG.
    """
    episodes = entity_manager.list_entries("episode", fields=["*"], limit=limit)
    if not episodes.get("success"):
        raise RuntimeError("canonical_episode_read_failed")
    from perception.device_outcomes import DeviceOutcomeLedger
    outcomes = DeviceOutcomeLedger(entity_manager.db).recent(limit=limit)
    # A confirmed lock/auth result proves the outcome only, not its actor or cause.
    outcomes = [{**item, "causality": "unknown"} for item in outcomes]
    return {"episodes": episodes.get("items", []), "device_outcomes": outcomes}
