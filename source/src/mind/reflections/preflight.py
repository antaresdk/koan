"""Предварительные проверки перед маршрутизацией задач в LLM или Copilot.
Класс `PreflightGuards` с методом `check` анализирует состояние для режимов `digest`, `reflect`, `review` и `housekeep`.
Возвращает объект `PreflightDecision` с действием `allow`, `skip` или `handled`, автоматически одобрив задачи в режиме `review`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


@dataclass(slots=True)
class PreflightDecision:
    action: str = "allow"  # allow | skip | handled
    reason: str = ""


class PreflightGuards:
    """Cheap mode guards evaluated before routing work into LLM/Copilot."""

    RECENT_REFLECT_SECONDS = 30 * 60
    RECENT_DIGEST_SECONDS = 30 * 60
    HOUSEKEEP_LOG_BYTES_THRESHOLD = 512 * 1024
    HOUSEKEEP_HIT_RATE_THRESHOLD = 0.90
    HOUSEKEEP_MIN_SAMPLES = 10

    def __init__(self, owner):
        self._owner = owner

    def check(self, mode: str) -> PreflightDecision:
        if mode == "digest":
            return self._check_digest()
        if mode == "reflect":
            return self._check_reflect()
        if mode == "review":
            return self._check_review()
        if mode == "housekeep":
            return self._check_housekeep()
        return PreflightDecision()

    def _check_digest(self) -> PreflightDecision:
        age = self._latest_entry_age_seconds("digest")
        if age is None or age >= self.RECENT_DIGEST_SECONDS:
            return PreflightDecision()
        unread = self._cached_unread_channels()
        if unread is None or unread > 0:
            return PreflightDecision()
        return PreflightDecision(
            action="skip",
            reason="recent digest and no cached unread channels",
        )

    def _check_reflect(self) -> PreflightDecision:
        age = self._latest_entry_age_seconds("reflections")
        if age is None or age >= self.RECENT_REFLECT_SECONDS:
            return PreflightDecision()
        return PreflightDecision(
            action="skip",
            reason="recent reflection already exists",
        )

    def _check_review(self) -> PreflightDecision:
        owner = self._owner
        review = self._peek_review_item()
        if not review:
            return PreflightDecision()

        review_id = review.get("id")
        target_id = review.get("target_id")
        if not review_id or not target_id:
            return PreflightDecision()

        task_stack = getattr(owner, "_task_stack", None)
        task = task_stack.get_task(target_id) if task_stack and hasattr(task_stack, "get_task") else None
        if not task or str(task.get("status", "")).lower() != "done":
            return PreflightDecision()

        review_manager = getattr(owner, "_review_manager", None)
        if review_manager is None or not hasattr(review_manager, "complete_review"):
            return PreflightDecision()

        result = f"Auto-approved in preflight: task #{target_id} is already done."
        review_manager.complete_review(
            int(review_id),
            result,
            "approved",
            action_taken="preflight_auto_approved",
        )
        try:
            owner._push_feed(
                "review_done",
                f"🔍 Ревью #{review_id}: авто-одобрено",
                result,
                {
                    "review_id": int(review_id),
                    "target_id": int(target_id),
                    "result": "approved",
                    "status": "completed",
                    "preflight": True,
                },
                source="review_engine",
            )
        except Exception:
            pass
        return PreflightDecision(
            action="handled",
            reason=f"review #{review_id} auto-approved in preflight",
        )

    def _check_housekeep(self) -> PreflightDecision:
        log_bytes = self._workspace_log_bytes()
        hit_rate = self._housekeep_hit_rate()
        if log_bytes >= self.HOUSEKEEP_LOG_BYTES_THRESHOLD:
            return PreflightDecision()
        if hit_rate is None or hit_rate <= self.HOUSEKEEP_HIT_RATE_THRESHOLD:
            return PreflightDecision()
        return PreflightDecision(
            action="skip",
            reason=(
                f"housekeep logs are small ({log_bytes} bytes) and prediction hit rate is {hit_rate:.2f}"
            ),
        )

    def _peek_review_item(self) -> Optional[dict]:
        owner = self._owner
        try:
            stack = owner._balancer.get("review") if getattr(owner, "_balancer", None) else None
            if stack and hasattr(stack, "peek"):
                item = stack.peek()
                if item:
                    return item
        except Exception:
            pass

        review_manager = getattr(owner, "_review_manager", None)
        if review_manager and hasattr(review_manager, "list_pending_reviews"):
            try:
                result = review_manager.list_pending_reviews(last_n=1)
                items = result.get("items", []) if isinstance(result, dict) else []
                if items:
                    return items[0]
            except Exception:
                pass
        return None

    def _latest_entry_age_seconds(self, type_id: str) -> Optional[float]:
        owner = self._owner
        em = getattr(owner, "_entity_manager", None)
        if em is None or not hasattr(em, "list_entries"):
            return None
        try:
            if hasattr(em, "has_type") and not em.has_type(type_id):
                return None
            result = em.list_entries(
                type_id,
                limit=1,
                sort_by="created_at",
                sort_order="desc",
                fields=["*"],
            )
        except Exception:
            return None
        items = result.get("items", []) if isinstance(result, dict) else []
        if not items:
            return None
        created_at = items[0].get("created_at") or (items[0].get("data", {}) or {}).get("created_at")
        return self._age_seconds(created_at)

    def _cached_unread_channels(self) -> Optional[int]:
        owner = self._owner
        tools = getattr(owner, "_tools_manager", None) or getattr(owner, "tools", None)
        store = getattr(tools, "channel_store", None) if tools else None
        if store is None:
            return None
        total = 0
        try:
            for item in store.list_channels() or []:
                total += int(((item.get("data", {}) or {}).get("unread", 0)) or 0)
            for item in store.list_subchannels() or []:
                total += int(((item.get("data", {}) or {}).get("unread", 0)) or 0)
        except Exception:
            return None
        return total

    def _workspace_log_bytes(self) -> int:
        log_dir = Path(self._owner.workspace) / "_logs"
        if not log_dir.exists():
            return 0
        total = 0
        try:
            for path in log_dir.rglob("*"):
                if path.is_file():
                    total += path.stat().st_size
        except OSError:
            return total
        return total

    def _housekeep_hit_rate(self) -> Optional[float]:
        stats = getattr(self._owner, "_stats", {}) or {}
        hits = int(stats.get("predict_matched_hit", 0) or 0)
        misses = int(stats.get("predict_matched_miss", 0) or 0)
        total = hits + misses
        if total < self.HOUSEKEEP_MIN_SAMPLES:
            return None
        return hits / total if total else None

    @staticmethod
    def _age_seconds(raw_value) -> Optional[float]:
        if not raw_value:
            return None
        try:
            value = str(raw_value).replace("Z", "+00:00")
            parsed = datetime.fromisoformat(value)
        except Exception:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds())