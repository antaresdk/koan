"""KSL-2 — autonomous `self_action`.

When `SelfEvaluator` reports a degraded health verdict with a concrete
proposal, `SelfActionEngine` may run that proposal autonomously
(housekeep / reindex / restart_component) and append a structured entry
to `<data_root>/_health/self_journal.jsonl`.

Strict safety contract:

- Disabled by default (`enabled=False`). Caller flips on once KSL-1 is
  stable.
- Only proposals from a fixed whitelist may run; any other → recorded as
  `skipped` with reason `not_actuatable`.
- Per-action cooldown — a kind cannot fire twice within the cooldown
  window.
- Daily cap — at most `MAX_ACTIONS_PER_DAY` autonomous actions per UTC
  day.
- Action handlers are caller-injected callables; this module never
  imports `vector_store` etc.
- Every attempt (run, skip, fail) is journalled — no silent recovery.

Pure I/O surface: the JSONL journal. No entity_store writes, no LLM.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from .self_evaluator import (
    PROPOSAL_HOUSEKEEP,
    PROPOSAL_REINDEX,
    PROPOSAL_RESTART_COMPONENT,
    SelfEvaluation,
    SelfProposal,
    VERDICT_DEGRADED,
)


# ── feature flag ────────────────────────────────────────────────────


KSL_SELF_ACTION_FLAG_ENV = "KSL_SELF_ACTION_ENABLED"


def _flag_default() -> bool:
    raw = os.environ.get(KSL_SELF_ACTION_FLAG_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


KSL_SELF_ACTION_ENABLED = _flag_default()


# ── tunables ────────────────────────────────────────────────────────


# Per-kind cooldown window. Same kind cannot run again until elapsed.
DEFAULT_COOLDOWN_SEC = 30 * 60      # 30 min
# Daily cap on autonomous actions.
MAX_ACTIONS_PER_DAY = 6
# Hard timeout for each handler (caller may also enforce its own).
HANDLER_TIMEOUT_SEC = 120.0
# Journal filename inside <data_root>/_health.
JOURNAL_FILENAME = "self_journal.jsonl"
HEALTH_DIRNAME = "_health"


# ── status enums ────────────────────────────────────────────────────


STATUS_RUN_OK = "run_ok"
STATUS_RUN_FAIL = "run_fail"
STATUS_SKIPPED = "skipped"

REASON_DISABLED = "disabled"
REASON_NOT_DEGRADED = "not_degraded"
REASON_NO_PROPOSAL = "no_proposal"
REASON_NOT_ACTUATABLE = "not_actuatable"
REASON_COOLDOWN = "cooldown"
REASON_DAILY_CAP = "daily_cap"
REASON_NO_HANDLER = "no_handler"
REASON_HANDLER_ERROR = "handler_error"
REASON_OK = "ok"


# Whitelist of proposal kinds that may run autonomously.
ACTUATABLE_KINDS: frozenset[str] = frozenset({
    PROPOSAL_HOUSEKEEP,
    PROPOSAL_REINDEX,
    PROPOSAL_RESTART_COMPONENT,
})


# ── result ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SelfActionRecord:
    """One self-journal line."""
    ts: float
    status: str
    reason: str
    kind: str
    target_component: str
    health_level: str
    duration_sec: float = 0.0
    error: str = ""
    extra: dict = field(default_factory=dict)

    def to_jsonable(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "status": self.status,
            "reason": self.reason,
            "kind": self.kind,
            "target_component": self.target_component,
            "health_level": self.health_level,
            "duration_sec": round(self.duration_sec, 4),
            "error": self.error,
            "extra": dict(self.extra),
        }


# ── engine ──────────────────────────────────────────────────────────


HandlerFn = Callable[[SelfProposal], None]


class SelfActionEngine:
    """Apply autonomous `housekeep`/`reindex`/`restart_component`.

    `handlers` maps a proposal kind to a callable that performs the
    side-effect. Missing handlers are recorded as `skipped`/`no_handler`.
    """

    def __init__(
        self,
        data_root: str | Path,
        *,
        handlers: Optional[Mapping[str, HandlerFn]] = None,
        enabled: Optional[bool] = None,
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
        max_per_day: int = MAX_ACTIONS_PER_DAY,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._root = Path(data_root) / HEALTH_DIRNAME
        self._journal_path = self._root / JOURNAL_FILENAME
        self._handlers: dict[str, HandlerFn] = dict(handlers or {})
        self._enabled = (
            KSL_SELF_ACTION_ENABLED if enabled is None else bool(enabled)
        )
        self._cooldown = float(cooldown_sec)
        self._max_per_day = int(max_per_day)
        self._clock = clock or time.time
        self._lock = threading.RLock()
        # In-memory bookkeeping built lazily from existing journal.
        self._last_runs: dict[str, float] = {}
        self._counts_per_day: dict[str, int] = {}
        self._loaded = False

    # ── public surface ─────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    def register_handler(self, kind: str, handler: HandlerFn) -> None:
        with self._lock:
            self._handlers[kind] = handler

    def journal_path(self) -> Path:
        return self._journal_path

    def maybe_actuate(
        self, evaluation: SelfEvaluation, *, now_ts: Optional[float] = None
    ) -> SelfActionRecord:
        """Run the proposal carried by `evaluation` if all gates pass."""
        ts = float(now_ts) if now_ts is not None else float(self._clock())
        with self._lock:
            self._ensure_loaded()
            record = self._decide_and_run(evaluation, ts)
            self._append(record)
            self._update_bookkeeping(record)
            return record

    def read_journal(self, *, limit: int = 100) -> list[SelfActionRecord]:
        """Return the last `limit` journal records (newest first)."""
        with self._lock:
            self._ensure_loaded()
            if not self._journal_path.exists():
                return []
            try:
                with open(self._journal_path, "r", encoding="utf-8-sig") as f:
                    lines = f.readlines()
            except OSError:
                return []
            out: list[SelfActionRecord] = []
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                out.append(_record_from_dict(data))
                if len(out) >= max(0, limit):
                    break
            return out

    def reset_state(self) -> None:
        """For tests: drop in-memory bookkeeping and reload from disk."""
        with self._lock:
            self._last_runs.clear()
            self._counts_per_day.clear()
            self._loaded = False

    # ── core decision ──────────────────────────────────────────

    def _decide_and_run(
        self, evaluation: SelfEvaluation, now_ts: float
    ) -> SelfActionRecord:
        proposal = evaluation.proposal
        kind = proposal.kind if proposal else ""
        target = proposal.target_component if proposal else ""

        if not self._enabled:
            return SelfActionRecord(
                ts=now_ts, status=STATUS_SKIPPED, reason=REASON_DISABLED,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
            )
        if evaluation.verdict != VERDICT_DEGRADED:
            return SelfActionRecord(
                ts=now_ts, status=STATUS_SKIPPED, reason=REASON_NOT_DEGRADED,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
            )
        if proposal is None or not kind:
            return SelfActionRecord(
                ts=now_ts, status=STATUS_SKIPPED, reason=REASON_NO_PROPOSAL,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
            )
        if kind not in ACTUATABLE_KINDS:
            return SelfActionRecord(
                ts=now_ts, status=STATUS_SKIPPED, reason=REASON_NOT_ACTUATABLE,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
            )

        # Cooldown.
        last = self._last_runs.get(kind, 0.0)
        if last > 0.0 and (now_ts - last) < self._cooldown:
            return SelfActionRecord(
                ts=now_ts, status=STATUS_SKIPPED, reason=REASON_COOLDOWN,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
                extra={"cooldown_remaining_sec":
                       round(self._cooldown - (now_ts - last), 2)},
            )

        # Daily cap.
        day_key = _date_key(now_ts)
        if self._counts_per_day.get(day_key, 0) >= self._max_per_day:
            return SelfActionRecord(
                ts=now_ts, status=STATUS_SKIPPED, reason=REASON_DAILY_CAP,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
            )

        handler = self._handlers.get(kind)
        if handler is None:
            return SelfActionRecord(
                ts=now_ts, status=STATUS_SKIPPED, reason=REASON_NO_HANDLER,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
            )

        # Run the handler.
        started = self._clock()
        try:
            handler(proposal)
        except Exception as exc:                   # noqa: BLE001
            duration = max(0.0, float(self._clock()) - float(started))
            return SelfActionRecord(
                ts=now_ts, status=STATUS_RUN_FAIL, reason=REASON_HANDLER_ERROR,
                kind=kind, target_component=target,
                health_level=evaluation.health_level,
                duration_sec=duration, error=str(exc)[:500],
            )
        duration = max(0.0, float(self._clock()) - float(started))
        return SelfActionRecord(
            ts=now_ts, status=STATUS_RUN_OK, reason=REASON_OK,
            kind=kind, target_component=target,
            health_level=evaluation.health_level, duration_sec=duration,
        )

    # ── persistence ────────────────────────────────────────────

    def _append(self, record: SelfActionRecord) -> None:
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            with open(self._journal_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record.to_jsonable(), ensure_ascii=False))
                f.write("\n")
        except OSError:
            # Disk problems must not crash the engine.
            pass

    def _update_bookkeeping(self, record: SelfActionRecord) -> None:
        if record.status != STATUS_RUN_OK:
            return
        self._last_runs[record.kind] = record.ts
        day_key = _date_key(record.ts)
        self._counts_per_day[day_key] = self._counts_per_day.get(day_key, 0) + 1

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._journal_path.exists():
            return
        try:
            with open(self._journal_path, "r", encoding="utf-8-sig") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if str(data.get("status") or "") != STATUS_RUN_OK:
                        continue
                    kind = str(data.get("kind") or "")
                    ts = float(data.get("ts") or 0.0)
                    if not kind or ts <= 0.0:
                        continue
                    if ts > self._last_runs.get(kind, 0.0):
                        self._last_runs[kind] = ts
                    day_key = _date_key(ts)
                    self._counts_per_day[day_key] = (
                        self._counts_per_day.get(day_key, 0) + 1
                    )
        except OSError:
            return


# ── helpers ─────────────────────────────────────────────────────────


def _date_key(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()


def _record_from_dict(data: dict) -> SelfActionRecord:
    return SelfActionRecord(
        ts=float(data.get("ts") or 0.0),
        status=str(data.get("status") or ""),
        reason=str(data.get("reason") or ""),
        kind=str(data.get("kind") or ""),
        target_component=str(data.get("target_component") or ""),
        health_level=str(data.get("health_level") or ""),
        duration_sec=float(data.get("duration_sec") or 0.0),
        error=str(data.get("error") or ""),
        extra=dict(data.get("extra") or {}),
    )


__all__ = [
    "KSL_SELF_ACTION_FLAG_ENV",
    "KSL_SELF_ACTION_ENABLED",
    "DEFAULT_COOLDOWN_SEC",
    "MAX_ACTIONS_PER_DAY",
    "JOURNAL_FILENAME",
    "STATUS_RUN_OK",
    "STATUS_RUN_FAIL",
    "STATUS_SKIPPED",
    "REASON_DISABLED",
    "REASON_NOT_DEGRADED",
    "REASON_NO_PROPOSAL",
    "REASON_NOT_ACTUATABLE",
    "REASON_COOLDOWN",
    "REASON_DAILY_CAP",
    "REASON_NO_HANDLER",
    "REASON_HANDLER_ERROR",
    "REASON_OK",
    "ACTUATABLE_KINDS",
    "SelfActionRecord",
    "SelfActionEngine",
]
