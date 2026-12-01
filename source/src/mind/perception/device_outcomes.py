"""Canonical proved device outcomes: no capture payload or inferred causality."""
import math
import re
from domain_services import DeviceOutcome, DeliveryAck


def valid_outcome(value):
    return (type(value) is DeviceOutcome and type(value.event_id) is str
        and re.fullmatch(r"[A-Za-z0-9_.:+\-]{1,256}", value.event_id) is not None
        and type(value.device_entry_id) is int and 0 < value.device_entry_id <= 2**63-1
        and type(value.observed_at) in (int,float) and math.isfinite(value.observed_at)
        and 0 <= value.observed_at <= 1e12
        and type(value.outcome) is str and value.outcome in {"authenticated","authentication_failed","unlocked","locked"}
        and type(value.reason) is str and value.reason in {"confirmed","unknown"}
        and type(value.actor) is str and value.actor == "unknown")


class DeviceOutcomeLedger:
    def __init__(self, db):
        self.db = db

    def record(self, value):
        if not valid_outcome(value):
            return DeliveryAck("", "rejected", "invalid_device_outcome")
        data = (value.event_id,value.device_entry_id,value.observed_at,value.outcome,value.reason,value.actor)
        try:
            with self.db.atomic_write():
                self.db.execute("CREATE TABLE IF NOT EXISTS device_outcomes (event_id TEXT PRIMARY KEY, device_entry_id INTEGER NOT NULL, observed_at REAL NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, actor TEXT NOT NULL)")
                previous=self.db.execute("SELECT event_id,device_entry_id,observed_at,outcome,reason,actor FROM device_outcomes WHERE event_id=?",(value.event_id,)).fetchone()
                if previous:
                    return DeliveryAck(value.event_id,"duplicate" if tuple(previous)==data else "rejected","" if tuple(previous)==data else "outcome_identity_conflict")
                self.db.execute("INSERT INTO device_outcomes VALUES (?,?,?,?,?,?)",data)
            return DeliveryAck(value.event_id,"accepted")
        except Exception as exc:
            return DeliveryAck(value.event_id,"unavailable",type(exc).__name__,True)

    def recent(self, *, limit=12, device_entry_id=None):
        exists=self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_outcomes'").fetchone()
        if not exists:
            return []
        bounded=min(100,max(1,int(limit)))
        query="SELECT event_id,device_entry_id,observed_at,outcome,reason,actor FROM device_outcomes"
        params=()
        if device_entry_id is not None:
            if type(device_entry_id) is not int or device_entry_id <= 0:
                raise ValueError("invalid device entry ID")
            query += " WHERE device_entry_id=?"
            params=(device_entry_id,)
        rows=self.db.execute(query+" ORDER BY observed_at DESC LIMIT ?",params+(bounded,)).fetchall()
        keys=("event_id","device_entry_id","observed_at","outcome","reason","actor")
        return [dict(zip(keys,row)) for row in rows]
