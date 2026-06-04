"""
strategy.py — периодическая сборка стратегии поведения и очереди исследований.
"""

import time
from typing import Any, Dict

from logger import log
from ..constants import MODE_STRATEGY, CHAIN_BALANCER


BEHAVIOR_STRATEGY_ENTITY_TYPE = "behavior_strategies"
BEHAVIOR_STRATEGY_SCHEMA = {
    "status":              {"type": "string", "required": False, "description": "active/history"},
    "focus_mode":          {"type": "string", "required": False, "description": "Главный текущий фокус"},
    "reflection_topics":   {"type": "list",   "required": False, "description": "Динамические темы для reflect"},
    "research_focus":      {"type": "list",   "required": False,
                             "description": "Приоритетные направления исследования"},
    "resource_priorities": {"type": "list",   "required": False, "description": "Какие ресурсы исследовать первыми"},
    "rationale":           {"type": "string", "required": False, "description": "Почему стратегия выбрана"},
    "updated_at":          {"type": "string", "required": False, "description": "Когда стратегия обновлена"},
}


class StrategyMixin:
    """Mixin: формирует стратегию поведения и стек исследований."""

    def _ensure_strategy_entities(self):
        em = getattr(self, '_entity_manager', None)
        if not em:
            return
        tm = getattr(self, '_tools_manager', None)
        try:
            if not em.has_type(BEHAVIOR_STRATEGY_ENTITY_TYPE):
                em.create_type(
                    type_id=BEHAVIOR_STRATEGY_ENTITY_TYPE,
                    title="Стратегии поведения",
                    description=(
        "Текущий и исторический фокус Koan по изучению пользователя,"
        " ресурсов и тем размышлений."
    ),
                    icon="🧠",
                    schema=BEHAVIOR_STRATEGY_SCHEMA,
                )
                if tm and hasattr(tm, '_register_entity_tools_for'):
                    tm._register_entity_tools_for(BEHAVIOR_STRATEGY_ENTITY_TYPE)
            else:
                em.update_type(BEHAVIOR_STRATEGY_ENTITY_TYPE, schema=BEHAVIOR_STRATEGY_SCHEMA)
        except Exception as e:
            log.warn("strategy", f"Не удалось создать/обновить {BEHAVIOR_STRATEGY_ENTITY_TYPE}: {e}")

    def _do_strategy(self):
        if self._interrupted():
            return
        self._active = True
        self._current_mode = MODE_STRATEGY
        self._stats["strategy_cycles"] = self._stats.get("strategy_cycles", 0) + 1
        self._push_activity("strategy_start", "Пересборка стратегии исследований")

        self._ensure_strategy_entities()
        if hasattr(self, '_ensure_research_entities'):
            self._ensure_research_entities()

        feed_entry = self._push_feed(
            "strategy_started",
            "🧠 Пересборка стратегии",
            "Анализирую активность пользователя, ресурсы и очередь исследований",
            {"status": "running"},
            source="strategy_engine",
            chain=CHAIN_BALANCER,
        )
        feed_eid = feed_entry["id"] if feed_entry else None

        try:
            plan = self._build_strategy_plan()
            self._save_strategy_plan(plan)
            self._seed_research_queue(plan)
            self._seed_research_topics(plan)

            body = plan.get("rationale", "")
            if plan.get("reflection_topics"):
                body += "\n\nТемы: " + "; ".join(plan["reflection_topics"][:3])
            self._push_activity("strategy_done", f"Стратегия обновлена: {plan.get('focus_mode', 'balanced')}")
            if feed_eid:
                self._update_feed(feed_eid,
                    title=f"🧠 Стратегия: {plan.get('focus_mode', 'balanced')}",
                    body=body[:1500],
                    data={"status": "done", "focus_mode": plan.get("focus_mode")})
        except Exception as e:
            log.warn("strategy", f"Ошибка пересборки стратегии: {e}")
            self._push_activity("strategy_done", f"Стратегия завершилась ошибкой: {e}")
            if feed_eid:
                self._update_feed(feed_eid, body=f"❌ {e}", data={"status": "failed"})
        finally:
            self._active = False
            self._current_mode = None

    def _build_strategy_plan(self) -> Dict[str, Any]:
        rc = getattr(self, '_resource_connector', None)
        resources = rc.list_resources(enabled_only=True) if rc else []
        am = getattr(self, '_activity_monitor', None)
        current_window = am.get_current_window() if am else {}
        digest = am.get_digest(12) if am else ""

        # ── Собираем контекст: что уже исследовано ──
        em = getattr(self, '_entity_manager', None)
        already_researched = set()
        if em and em.has_type("resource_profiles"):
            try:
                profiles = em.list_entries("resource_profiles", limit=100, fields=["*"])
                for p in profiles.get("items", []):
                    ref = (p.get("data") or {}).get("resource_ref", "")
                    if ref:
                        already_researched.add(ref)
            except Exception:
                pass

        # ── Какой ресурс сейчас активен ──
        active_resource = None
        title = (current_window.get("title") or "").lower()
        process = (current_window.get("process") or "").lower()
        for res in resources:
            label = (res.get("label") or "").lower()
            domain = (res.get("domain") or "").lower()
            if (label and label in title) or (domain and (domain in title or domain in process)):
                active_resource = res
                break

        # ── Выбираем фокус на основе реального состояния ──
        not_researched = [
            r for r in resources
            if f"resources#{r.get('id')}" not in already_researched
        ]

        if not_researched:
            focus_mode = "explore_new"
            rationale = (
                f"Есть {len(not_researched)} неисследованных ресурсов "
                f"(из {len(resources)}). Фокус на изучении новых."
            )
        elif active_resource:
            focus_mode = "deepen_active"
            rationale = (
                f"Все ресурсы базово исследованы. Пользователь активен в "
                f"{active_resource.get('label', active_resource.get('domain', 'ресурс'))} "
                f"— углубляем знания по нему."
            )
        else:
            focus_mode = "maintain"
            rationale = (
                f"Все {len(resources)} ресурсов исследованы, пользователь не в ресурсе. "
                f"Поддерживаем текущие знания."
            )

        # ── Приоритеты ресурсов (неисследованные первые) ──
        priority_resources = not_researched[:3] + [
            r for r in resources if r not in not_researched
        ][:2]
        resource_priorities = [
            f"resources#{res.get('id')}" for res in priority_resources
        ]

        # ── Темы для reflect (из стандартного пула, не захардкоженные) ──
        reflection_topics = []
        if active_resource:
            reflection_topics.append(
                f"Как пользователь использует {active_resource.get('label', 'ресурс')}? "
                f"Какие задачи он там решает?"
            )
        if digest:
            reflection_topics.append(
                "Какие паттерны поведения пользователя видны из последней активности?"
            )

        # Фокус исследований — только для неисследованных ресурсов
        research_focus = ["roles", "content_types"]
        if not_researched:
            research_focus.append("initial_map")

        return {
            "status": "active",
            "focus_mode": focus_mode,
            "reflection_topics": reflection_topics,
            "research_focus": research_focus,
            "resource_priorities": resource_priorities,
            "rationale": rationale,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _save_strategy_plan(self, plan: Dict[str, Any]):
        em = getattr(self, '_entity_manager', None)
        if not em:
            return
        current = None
        try:
            data = em.list_entries(BEHAVIOR_STRATEGY_ENTITY_TYPE, limit=20, fields=["*"])
            for item in reversed(data.get("items", [])):
                if (item.get("data", {}) or {}).get("status") == "active":
                    current = item
                    break
        except Exception:
            pass

        try:
            if current:
                em.update_entry(
                BEHAVIOR_STRATEGY_ENTITY_TYPE, current.get("id"),
                title="Текущая стратегия поведения", data=plan)
            else:
                em.add_entry(
                    BEHAVIOR_STRATEGY_ENTITY_TYPE,
                    title="Текущая стратегия поведения",
                    description=plan.get("rationale", "")[:400],
                    data=plan,
                )
        except Exception as e:
            log.warn("strategy", f"Не удалось сохранить стратегию: {e}")

    def _seed_research_queue(self, plan: Dict[str, Any]):
        """Добавляет ТОЛЬКО новые задачи исследования (неисследованные ресурсы)."""
        stack = getattr(self, '_research_stack', None)
        rc = getattr(self, '_resource_connector', None)
        if not stack or not rc:
            return

        # Собираем уже исследованные ресурсы
        em = getattr(self, '_entity_manager', None)
        already_researched = set()
        if em and em.has_type("resource_profiles"):
            try:
                profiles = em.list_entries("resource_profiles", limit=200, fields=["*"])
                for p in profiles.get("items", []):
                    ref = (p.get("data") or {}).get("resource_ref", "")
                    if ref:
                        already_researched.add(ref)
            except Exception:
                pass

        resources = rc.list_resources(enabled_only=True)

        # Ключи уже в очереди
        existing_keys = {
            (item.get("title"), item.get("resource_ref"))
            for item in stack.list_items() if item.get("status") in ("pending", "in_progress")
        }

        added = 0
        for res in resources[:5]:
            resource_ref = f"resources#{res.get('id')}"

            # Пропускаем уже исследованные — не засоряем очередь
            if resource_ref in already_researched:
                continue

            label = res.get('label', res.get('domain', 'ресурс'))
            title = f"Исследование: {label}"
            key = (title, resource_ref)
            if key in existing_keys:
                continue

            stack.add(
                title,
                description=f"Базовое исследование ресурса {label}: роли, контент, API.",
                priority="high" if resource_ref in (plan.get("resource_priorities") or []) else "normal",
                source="strategy",
                context_ref=resource_ref,
                resource_ref=resource_ref,
                research_kind="initial_map",
                role_hint="unknown",
            )
            existing_keys.add(key)
            added += 1

        if added:
            log.ok("strategy", f"Добавлено {added} задач исследования в очередь")

    def _seed_research_topics(self, plan: Dict[str, Any]):
        """Обновляет (не дублирует!) стратегические темы в research_topics."""
        em = getattr(self, '_entity_manager', None)
        if not em or not em.has_type("research_topics"):
            return
        # Стратегия не создаёт темы — они создаются research-режимом
        # на основе конкретных ресурсов. Стратегия лишь обновляет
        # reflection_topics в behavior_strategies (уже сохранены в _save_strategy_plan).
