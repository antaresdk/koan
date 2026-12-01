"""
ReflectionCRUDMixin — CRUD operations for reflections + status.

Extracted from reflections/engine.py to reduce file size.
Mixed into KoanReflections via MRO.
"""

import time
from typing import Dict, Any, Optional

import sys
from pathlib import Path
_mind_dir = str(Path(__file__).resolve().parent.parent)
if _mind_dir not in sys.path:
    sys.path.insert(0, _mind_dir)


class ReflectionCRUDMixin:
    """Reflection CRUD operations and status reporting."""

    #  Проверка размышлений (legacy — делегирует ReviewManager)
    # ═══════════════════════════════════════════

    def list_pending_reviews(self, last_n: int = 50) -> Dict[str, Any]:
        """Список размышлений, ожидающих проверки (legacy → ReviewManager)."""
        if self._review_manager:
            return self._review_manager.list_pending_reviews(
                review_type="reflection_review", last_n=last_n)
        return {"success": True, "items": [], "count": 0}

    def approve_reflection(self, entry_id: int) -> Dict[str, Any]:
        """Legacy: одобрить размышление напрямую (обход ReviewManager)."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}
        data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
        if data is None:
            return {"success": False, "error": "Данные не найдены"}
        for e in data.get("entries", []):
            if e["id"] == entry_id:
                e.setdefault("data", {})["review_status"] = "approved"
                self._entity_manager._save_data(self.ENTITY_TYPE_ID, data)
                return {"success": True, "review_status": "approved"}
        return {"success": False, "error": f"Размышление #{entry_id} не найдено"}

    def reject_reflection(self, entry_id: int, reason: str = "") -> Dict[str, Any]:
        """Legacy: отклонить размышление напрямую."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}
        data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
        if data is None:
            return {"success": False, "error": "Данные не найдены"}
        for e in data.get("entries", []):
            if e["id"] == entry_id:
                e.setdefault("data", {})["review_status"] = "rejected"
                if reason:
                    e["data"]["review_note"] = reason
                self._entity_manager._save_data(self.ENTITY_TYPE_ID, data)
                return {"success": True, "review_status": "rejected"}
        return {"success": False, "error": f"Размышление #{entry_id} не найдено"}

    # ═══════════════════════════════════════════
    #  Управление размышлениями (для инструментов)
    # ═══════════════════════════════════════════

    def list_reflections(self, category: Optional[str] = None,
                         quality: Optional[str] = None,
                         last_n: int = 20) -> Dict[str, Any]:
        """Список размышлений с фильтрацией."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}

        data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
        if data is None:
            return {"success": True, "items": [], "count": 0, "total": 0}

        entries = data.get("entries", [])
        if category:
            entries = [e for e in entries if e.get("data", {}).get("category") == category]
        if quality:
            entries = [e for e in entries if e.get("data", {}).get("quality") == quality]

        total = len(entries)
        entries = sorted(
            entries,
            key=lambda e: (e.get("created_at", ""), e.get("id", 0)),
            reverse=True,
        )[:max(last_n, 0)]

        items = []
        for e in entries:
            item = {
                "id": e["id"],
                "title": e.get("title", ""),
                "category": e.get("data", {}).get("category", "?"),
                "quality": e.get("data", {}).get("quality", "normal"),
                "created": e.get("created_at", ""),
            }
            spawned = e.get("data", {}).get("spawned_task")
            if spawned:
                item["spawned_task"] = spawned
            items.append(item)

        return {"success": True, "items": items, "count": len(items), "total": total}

    def get_reflection(self, entry_id: int) -> Dict[str, Any]:
        """Получить полное размышление по ID."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}
        return self._entity_manager.get_entry(self.ENTITY_TYPE_ID, entry_id)

    def edit_reflection(self, entry_id: int, title: Optional[str] = None,
                        description: Optional[str] = None,
                        category: Optional[str] = None,
                        quality: Optional[str] = None) -> Dict[str, Any]:
        """Редактировать размышление."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}
        data_update = {}
        if category is not None:
            data_update["category"] = category
        if quality is not None:
            data_update["quality"] = quality
        return self._entity_manager.update_entry(
            self.ENTITY_TYPE_ID, entry_id,
            title=title, description=description,
            data=data_update if data_update else None,
        )

    def delete_reflection(self, entry_id: int) -> Dict[str, Any]:
        """Удалить размышление."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}
        return self._entity_manager.remove_entry(self.ENTITY_TYPE_ID, entry_id)

    def search_reflections(self, query: str) -> Dict[str, Any]:
        """Поиск по размышлениям."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}
        return self._entity_manager.search_entries(self.ENTITY_TYPE_ID, query)

    def get_categories_stats(self) -> Dict[str, Any]:
        """Статистика по категориям размышлений."""
        if self._entity_manager is None:
            return {"success": False, "error": "EntityManager не подключён"}
        data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
        if data is None:
            return {"success": True, "categories": {}, "total": 0}
        entries = data.get("entries", [])
        stats = {}
        for e in entries:
            cat = e.get("data", {}).get("category", "без категории")
            stats[cat] = stats.get(cat, 0) + 1
        return {"success": True, "categories": stats, "total": len(entries)}

    def get_status(self) -> Dict[str, Any]:
        """Статус системы размышлений (включая балансировщик)."""
        total = 0
        if self._entity_manager:
            try:
                data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
                if data:
                    total = len(data.get("entries", []))
            except Exception:
                pass

        reflection_tasks = 0
        total_pending = 0
        if self._task_stack:
            reflection_tasks = self._task_stack.pending_by_source("reflection")
            total_pending = self._task_stack.pending_count()

        ctx_status = {}
        if self._context_processor:
            ctx_status = self._context_processor.get_status()

        # Статус балансировщика
        bal = self._balancer.get_status()

        current_strategy = {}
        try:
            if self._entity_manager and self._entity_manager.has_type("behavior_strategies"):
                st = self._entity_manager.list_entries("behavior_strategies", limit=20, fields=["*"])
                for item in reversed(st.get("items", [])):
                    data = item.get("data", {}) or {}
                    if data.get("status") == "active":
                        current_strategy = {
                            "id": item.get("id"),
                            "title": item.get("title", ""),
                            "focus_mode": data.get("focus_mode", ""),
                            "study_bias": data.get("study_bias", ""),
                            "rationale": data.get("rationale", ""),
                            "resource_priorities": data.get("resource_priorities", []),
                            "reflection_topics": data.get("reflection_topics", []),
                            "updated_at": data.get("updated_at", item.get("updated_at", "")),
                        }
                        break
        except Exception:
            pass

        counters = {}
        if self._entity_manager:
            for type_id in ("research_topics", "resource_profiles", "resource_observations"):
                try:
                    if self._entity_manager.has_type(type_id):
                        res = self._entity_manager.list_entries(type_id, limit=1)
                        counters[type_id] = res.get("total", res.get("count", 0))
                except Exception:
                    counters[type_id] = 0

        return {
            "enabled": self._enabled,
            "running": self._running,
            "active": self._active,
            "current_mode": self._current_mode,
            "watchdog_active": self._watchdog_thread is not None and self._watchdog_thread.is_alive(),
            "last_heartbeat_age": (
                round(time.monotonic() - self._last_heartbeat, 1) if self._last_heartbeat > 0 else None
            ),
            "total_reflections": total,
            "pending_tasks": reflection_tasks,
            "total_pending": total_pending,
            "balance_level": bal["balance_level"],
            "balance_weights": bal["weights"],
            "queue_order": bal["queue_order"],
            "rebalance_reason": bal["reason"],
            "cycle_counter": bal["cycle_counter"],
            "idle_delay": self.IDLE_DELAY,
            "pause_between": self.PAUSE_BETWEEN,
            "idle_power": self._idle_power,
            "last_chain_duration": round(self._last_chain_duration, 1),
            "rate_limit_backoff": max(0.0, round(self._rate_limit_until - time.monotonic(), 1)),
            "consecutive_errors": self._consecutive_errors,
            "error_backoff": self._error_backoff,
            "mode_models": self.mode_models,
            "copilot_modes": self.copilot_modes,
            "copilot_queue_size": len(self._copilot_queue),
            "default_model": self._default_ollama_model,
            "stats": dict(self._stats),
            "context_processor": ctx_status,
            "balancer": bal,
            "current_strategy": current_strategy,
            "research_counters": counters,
        }
