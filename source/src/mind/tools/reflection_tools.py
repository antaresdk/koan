"""
ReflectionToolsMixin — Self-*, Reflection, Skill tool implementations.

Extracted from tools/__init__.py to reduce file size.
Mixed into ToolsManager via MRO.
"""


class ReflectionToolsMixin:
    """Self-analysis, reflections, and skill tools."""

    # ─── Self-* Tools (Самоанализ и саморазвитие) ───

    def _self_test(self, **kwargs):
        """Полная диагностика всех подсистем."""
        return self.introspection.run_diagnostics()

    def _self_reflect(self, **kwargs):
        """Рефлексия: анализ логов, ошибок, паттернов."""
        return self.introspection.reflect()

    def _self_assess(self, **kwargs):
        """Оценка текущей ситуации: здоровье, незавершённые дела, рекомендации."""
        return self.introspection.assess_situation()

    def _self_decide(self, **kwargs):
        """Решить что делать дальше: приоритетный список действий."""
        return self.introspection.decide()

    def _self_goal_add(self, **kwargs):
        """Создать цель улучшения."""
        title = kwargs.get("title", "")
        if not title:
            return {"success": False, "error": "Нужен аргумент title"}
        return self.introspection.add_goal(
            title,
            description=kwargs.get("description", ""),
            priority=kwargs.get("priority", "normal"),
            category=kwargs.get("category", "improvement"),
        )

    def _self_goal_list(self, **kwargs):
        """Список целей улучшения."""
        return self.introspection.list_goals(status=kwargs.get("status"))

    def _self_goal_done(self, **kwargs):
        """Отметить цель выполненной."""
        goal_id = kwargs.get("id")
        if goal_id is None:
            return {"success": False, "error": "Нужен аргумент id"}
        return self.introspection.complete_goal(int(goal_id), result=kwargs.get("result", ""))

    def _self_insight_add(self, **kwargs):
        """Записать инсайт / урок / наблюдение."""
        text = kwargs.get("text", "")
        if not text:
            return {"success": False, "error": "Нужен аргумент text"}
        return self.introspection.add_insight(
            text,
            category=kwargs.get("category", "general"),
            importance=kwargs.get("importance", "normal"),
        )

    def _self_insight_list(self, **kwargs):
        """Список инсайтов."""
        return self.introspection.list_insights(
            category=kwargs.get("category"),
            last_n=int(kwargs.get("last_n", 20)),
        )

    def _self_journal(self, **kwargs):
        """Читать журнал интроспекции."""
        return self.introspection.get_journal(
            last_n=int(kwargs.get("last_n", 20)),
            category=kwargs.get("category"),
        )

    # ─── Размышления ───

    def _reflection_list(self, **kwargs):
        """Список размышлений. Параметры: category, quality, last_n."""
        return self.reflections.list_reflections(
            category=kwargs.get("category"),
            quality=kwargs.get("quality"),
            last_n=int(kwargs.get("last_n", 20)),
        )

    def _reflection_get(self, **kwargs):
        """Получить размышление по ID. Параметры: id (целое число)."""
        entry_id = kwargs.get("id")
        if entry_id is None:
            return {"success": False, "error": "Укажите id размышления"}
        try:
            return self.reflections.get_reflection(int(entry_id))
        except (ValueError, TypeError):
            return {"success": False, "error": f"ID должен быть целым числом (1, 2, 3...), получено: '{entry_id}'"}

    def _reflection_edit(self, **kwargs):
        """Редактировать размышление. Параметры: id (int), title, description, category, quality."""
        entry_id = kwargs.get("id")
        if entry_id is None:
            return {"success": False, "error": "Укажите id размышления"}
        try:
            numeric_id = int(entry_id)
        except (ValueError, TypeError):
            return {"success": False, "error": f"ID должен быть целым числом, получено: '{entry_id}'"}
        return self.reflections.edit_reflection(
            numeric_id,
            title=kwargs.get("title"),
            description=kwargs.get("description"),
            category=kwargs.get("category"),
            quality=kwargs.get("quality"),
        )

    def _reflection_delete(self, **kwargs):
        """Удалить размышление. Параметры: id (int)."""
        entry_id = kwargs.get("id")
        if entry_id is None:
            return {"success": False, "error": "Укажите id размышления"}
        try:
            return self.reflections.delete_reflection(int(entry_id))
        except (ValueError, TypeError):
            return {"success": False, "error": f"ID должен быть целым числом, получено: '{entry_id}'"}

    def _reflection_search(self, **kwargs):
        """Поиск по размышлениям. Параметры: query."""
        query = kwargs.get("query", "")
        if not query:
            return {"success": False, "error": "Укажите запрос для поиска"}
        return self.reflections.search_reflections(query)

    def _reflection_stats(self, **kwargs):
        """Статистика размышлений по категориям."""
        return self.reflections.get_categories_stats()

    def _reflection_status(self, **kwargs):
        """Статус системы размышлений (вкл/выкл, активно ли, кол-во)."""
        return self.reflections.get_status()

    def _reflection_toggle(self, **kwargs):
        """Вкл/выкл систему размышлений. Параметры: enabled (true/false)."""
        enabled = kwargs.get("enabled", "true")
        val = str(enabled).lower() in ("true", "1", "yes", "on")
        self.reflections.enabled = val
        if val:
            self.reflections.start()
        return {"success": True, "enabled": val}

    def _digest_run(self, **kwargs):
        """Запустить полноценный дайджест — тот же самый, что и фоновый.

        Временно снимает interrupt-флаг (chat_hold), вызывает _do_digest()
        на движке reflections, восстанавливает interrupt.
        Результат берётся из последней записи entity type 'digest'.
        """
        from logger import log
        refl = self.reflections
        em = self.entity_manager

        if not refl:
            return {"success": False, "error": "Reflections engine недоступен"}

        # ── Снимаем interrupt на время дайджеста ──
        interrupt_was_set = False
        if hasattr(refl, '_interrupt_event'):
            interrupt_was_set = refl._interrupt_event.is_set()
            refl._interrupt_event.clear()

        try:
            # Переключаем LLM-провайдер если нужно
            switched = refl._activate_mode_provider("digest")
            try:
                refl._do_digest()
            finally:
                if switched:
                    refl._restore_default_provider()

            # Достаём результат из последнего дайджеста
            if em:
                try:
                    result = em.list_entries("digest", limit=1,
                                            sort_by="created_at",
                                            sort_order="desc",
                                            fields=["*"])
                    items = result.get("items", [])
                    if items:
                        d = items[0].get("data", {})
                        return {
                            "success": True,
                            "status": "done",
                            "period": d.get("period", ""),
                            "summary": d.get("summary", ""),
                            "full_text": d.get("full_text", ""),
                        }
                except Exception:
                    pass

            return {"success": True, "status": "done",
                    "message": "Дайджест составлен и сохранён в ленту."}

        except Exception as e:
            log.warn("digest_run", f"Ошибка дайджеста: {e}")
            return {"success": False, "error": str(e)[:300]}
        finally:
            if interrupt_was_set and hasattr(refl, '_interrupt_event'):
                refl._interrupt_event.set()

    # ─── Скиллы (паттерны задач) ───

    def _get_skill_manager(self):
        """Получить SkillManager (подключается через wire())."""
        return self.skill_manager

    def _skill_list(self, **kwargs):
        """Список скиллов (паттернов задач). Параметры: skill_type (опционально)."""
        sm = self._get_skill_manager()
        if sm is None:
            return {"success": False, "error": "SkillManager не инициализирован"}
        skills = sm.list_skills()
        skill_type = kwargs.get("skill_type")
        if skill_type:
            skills = [s for s in skills if s.get("skill_type") == skill_type]
        return {"success": True, "count": len(skills), "skills": skills}

    def _skill_get(self, **kwargs):
        """Получить скилл по ID. Параметры: id (int)."""
        sm = self._get_skill_manager()
        if sm is None:
            return {"success": False, "error": "SkillManager не инициализирован"}
        entry_id = kwargs.get("id")
        if entry_id is None:
            return {"success": False, "error": "Укажите id скилла"}
        try:
            skill = sm.get_skill(int(entry_id))
            if skill:
                return {"success": True, "skill": skill}
            return {"success": False, "error": f"Скилл #{entry_id} не найден"}
        except (ValueError, TypeError):
            return {"success": False, "error": f"ID должен быть целым числом, получено: '{entry_id}'"}

    def _skill_stats(self, **kwargs):
        """Статистика скиллов: количество, использование, успешность."""
        sm = self._get_skill_manager()
        if sm is None:
            return {"success": False, "error": "SkillManager не инициализирован"}
        skills = sm.list_skills()
        total_uses = sum(s.get("uses", 0) for s in skills)
        total_successes = sum(s.get("successes", 0) for s in skills)
        builtin = [s for s in skills if s.get("builtin")]
        learned = [s for s in skills if not s.get("builtin")]
        return {
            "success": True,
            "total": len(skills),
            "builtin": len(builtin),
            "learned": len(learned),
            "total_uses": total_uses,
            "total_successes": total_successes,
            "success_rate": round(total_successes / total_uses, 2) if total_uses > 0 else 0,
            "skills_summary": [
                {"id": s.get("id"), "title": s.get("title"), "type": s.get("skill_type"),
                 "uses": s.get("uses", 0), "successes": s.get("successes", 0)}
                for s in skills
            ],
        }
