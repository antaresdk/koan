"""Canonical connector facts with exact schemas, durable content deduplication.

These facts never create resource identities or infer who caused a change.
"""
import hashlib
import json
import math


class ConnectorFacts:
    def __init__(self, db):
        self.db = db

    def on_file_change(self, change, *, ts, device_id):
        required = {"event_type", "path", "ext"}
        optional = {"size", "mtime_ns"}
        if change.get("event_type") not in {"file_added", "file_modified", "file_removed"}:
            raise ValueError("invalid file fact")
        return self._store("file", change, required, optional, ts, device_id)

    def on_inbox_message(self, change, *, ts, device_id):
        required = {"event_type", "source", "kind", "message_id"}
        optional = {"sender", "subject", "thread_id", "priority", "unread"}
        if change.get("event_type") != "inbox_message_seen":
            raise ValueError("invalid inbox fact")
        return self._store("inbox", change, required, optional, ts, device_id)

    def on_calendar_event(self, change, *, ts, device_id):
        required = {"event_type", "calendar_event_id", "start_ts"}
        optional = {"title", "location", "calendar", "end_ts"}
        if change.get("event_type") not in {"calendar_event_added", "calendar_event_changed", "calendar_event_started", "calendar_event_imminent"}:
            raise ValueError("invalid calendar fact")
        return self._store("calendar", change, required, optional, ts, device_id)

    def current_context(self, *, now=None, limit=12):
        """Read exact canonical facts for the context consumer, bounded by count."""
        result = []
        for subject in ("file", "inbox", "calendar"):
            table = f"perception_{subject}_facts"
            exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not exists:
                continue
            rows = self.db.execute(f"SELECT origin_id,device_id,observed_at,fact_json FROM {table} ORDER BY observed_at DESC LIMIT ?", (min(12, max(1, int(limit))),)).fetchall()
            result.extend({"origin_id": row[0], "device_id": row[1], "observed_at": row[2], "subject": subject, "fact": json.loads(row[3]), "actor": "unknown", "causality": "unknown"} for row in rows)
        return sorted(result, key=lambda row: row["observed_at"], reverse=True)[:min(12, max(1, int(limit)))]

    def _store(self, subject, change, required, optional, ts, device_id):
        if type(change) is not dict or not required <= set(change) or set(change) - required - optional:
            raise ValueError("unexpected connector fact fields")
        if type(device_id) is not str or not device_id or len(device_id) > 128:
            raise ValueError("invalid device identity")
        if type(ts) not in (float, int) or not math.isfinite(ts):
            raise ValueError("invalid observation time")
        for key, value in change.items():
            if key in {"size", "mtime_ns"}:
                valid = type(value) is int and 0 <= value <= 2**63 - 1
            elif key in {"start_ts", "end_ts"}:
                valid = type(value) in (float, int) and math.isfinite(value)
            elif key == "unread":
                valid = type(value) is bool
            else:
                valid = type(value) is str and len(value) <= (4096 if key == "path" else 512)
            if not valid:
                raise ValueError(f"invalid connector field {key}")
        canonical = json.dumps(change, sort_keys=True, ensure_ascii=True, allow_nan=False)
        origin = hashlib.sha256((device_id + ":" + repr(float(ts)) + ":" + canonical).encode()).hexdigest()
        table = {"file": "perception_file_facts", "inbox": "perception_inbox_facts", "calendar": "perception_calendar_facts"}[subject]
        with self.db.atomic_write():
            self.db.execute(f"CREATE TABLE IF NOT EXISTS {table} (origin_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, observed_at REAL NOT NULL, fact_json TEXT NOT NULL)")
            self.db.execute(f"INSERT OR IGNORE INTO {table} VALUES (?,?,?,?)", (origin, device_id, ts, canonical))
        return f"{subject}:{origin}"
