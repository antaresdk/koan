"""
Koan Tools — управление сущностями (Mixin).

Навигация по встроенным/динамическим типам сущностей и CRUD-операции.
"""

import hashlib
import json
from typing import Any, Dict, List, Mapping

from logger import log
from . import person_read_model as _person_tools


class EntityToolsMixin:
    """Mixin: навигация по сущностям и управление динамическими типами."""

    # ─── Entity Navigation (built-in + custom types) ───

    def _get_available_entity_types(self) -> List[str]:
        """Все доступные типы сущностей: встроенные + пользовательские."""
        # Навигационные алиасы для встроенных
        builtin_nav = ["tasks", "memories", "contexts", "projects"]
        # Все динамические из реестра
        dynamic = self.entity_manager.get_dynamic_types()
        return builtin_nav + dynamic

    @staticmethod
    def _person_tool_fail(msg: str) -> Dict[str, object]:
        return {"success": False, "error": msg}

    def _entity_list(self, **kwargs):
        """Список сущностей определённого типа (компактный вид)."""
        entity_type = kwargs.get("type", "")
        if not entity_type:
            return {"success": False, "error": "Нужен аргумент type",
                    "available": self._get_available_entity_types()}

        # Нормализация единственного числа → множественное
        SINGULAR_TO_PLURAL = {"task": "tasks", "memory": "memories", "context": "contexts", "project": "projects"}
        if entity_type in SINGULAR_TO_PLURAL:
            entity_type = SINGULAR_TO_PLURAL[entity_type]

        # Встроенные типы
        if entity_type == "tasks":
            titles = self.task_stack.list_titles()
            return {"success": True, "type": "tasks", "items": titles, "count": len(titles)}

        if entity_type == "memories":
            memory = self._entity_providers.get("memories")
            if not memory:
                return {"success": False, "error": "Провайдер memories не зарегистрирован"}
            items = memory.list_memories()
            return {"success": True, "type": "memories", "items": items, "count": len(items)}

        if entity_type == "contexts":
            context = self._entity_providers.get("contexts")
            if not context:
                return {"success": False, "error": "Провайдер contexts не зарегистрирован"}
            items = context.list_contexts()
            return {"success": True, "type": "contexts", "items": items, "count": len(items)}

        if entity_type == "projects":
            registry = self._entity_providers.get("projects")
            if not registry:
                return {"success": False, "error": "Провайдер projects не зарегистрирован"}
            all_projects = registry.list_all()
            items = [
                {"name": p["name"], "status": p["status"], "task": p.get("task", "")[:80]}
                for p in all_projects
            ]
            return {"success": True, "type": "projects", "items": items, "count": len(items)}

        # Пользовательские типы из EntityManager
        if self.entity_manager.is_dynamic(entity_type):
            result = self.entity_manager.list_entries(entity_type)
            return self.entity_manager._sanitize_for_llm(result)

        return {"success": False, "error": f"Неизвестный тип: {entity_type}",
                "available": self._get_available_entity_types()}

    def _entity_detail(self, **kwargs):
        """Полная информация о конкретной сущности."""
        entity_type = kwargs.get("type", "")
        entity_id = kwargs.get("id")
        if not entity_type or entity_id is None:
            return {"success": False, "error": "Нужны аргументы type и id"}

        # Нормализация единственного числа → множественное
        SINGULAR_TO_PLURAL = {"task": "tasks", "memory": "memories", "context": "contexts", "project": "projects"}
        if entity_type in SINGULAR_TO_PLURAL:
            entity_type = SINGULAR_TO_PLURAL[entity_type]

        # Встроенные типы
        if entity_type == "tasks":
            task = self.task_stack.get_task(int(entity_id))
            if task is None:
                return {"success": False, "error": f"Задача #{entity_id} не найдена"}
            return {"success": True, "type": "tasks", "data": task}

        if entity_type == "memories":
            memory = self._entity_providers.get("memories")
            if not memory:
                return {"success": False, "error": "Провайдер memories не зарегистрирован"}
            data = memory.load(str(entity_id))
            if "error" in data:
                return {"success": False, "error": data["error"]}
            return {"success": True, "type": "memories", "data": data}

        if entity_type == "contexts":
            context = self._entity_providers.get("contexts")
            if not context:
                return {"success": False, "error": "Провайдер contexts не зарегистрирован"}
            data = context.get_context(str(entity_id))
            if data is None:
                return {"success": False, "error": f"Контекст '{entity_id}' не найден"}
            return {"success": True, "type": "contexts", "data": data}

        if entity_type == "projects":
            registry = self._entity_providers.get("projects")
            if not registry:
                return {"success": False, "error": "Провайдер projects не зарегистрирован"}
            data = registry.get(str(entity_id))
            if data is None:
                return {"success": False, "error": f"Проект '{entity_id}' не найден"}
            return {"success": True, "type": "projects", "data": data}

        # Пользовательские типы из EntityManager
        if self.entity_manager.is_dynamic(entity_type):
            try:
                result = self.entity_manager.get_entry(entity_type, int(entity_id))
            except (ValueError, TypeError):
                result = self.entity_manager.get_entry(entity_type, entity_id)
            # Strip internal fields so the LLM doesn't leak IDs/timestamps
            if result.get("success"):
                result = self.entity_manager._sanitize_for_llm(result)
            return result

        return {"success": False, "error": f"Неизвестный тип: {entity_type}",
                "available": self._get_available_entity_types()}

    # ─── Entity Management (создание типов + CRUD записей) ───

    def _entity_type_list(self, **kwargs):
        """Список всех типов сущностей: встроенных и пользовательских."""
        all_types = self.entity_manager.list_types(include_builtin=True)
        return {"success": True, "types": all_types}

    def _entity_type_create(self, **kwargs):
        """Создать новый тип сущности со схоанй и автоинструментами."""
        type_id = kwargs.get("type", "")
        title = kwargs.get("title", "")
        if not type_id or not title:
            return {"success": False, "error": "Нужны аргументы type и title"}
        description = kwargs.get("description", "")
        icon = kwargs.get("icon", "📦")
        schema = kwargs.get("schema")
        if isinstance(schema, str):
            try:
                schema = json.loads(schema)
            except (json.JSONDecodeError, TypeError):
                schema = None
        result = self.entity_manager.create_type(type_id, title, description, icon, schema)
        # Авторегистрация инструментов для нового типа
        if result.get("success"):
            self._register_entity_tools_for(result["type"])
            # SSE → GUI обновит список сущностей
            if hasattr(self, '_gui_events') and self._gui_events is not None:
                self._gui_events.put({"event": "activity", "data": {
                    "type": "entity_type_created", "detail": f"{icon} {title}",
                    "extra": {"type_id": type_id}
                }})
        return result

    def _entity_type_update(self, **kwargs):
        """Обновить определение типа сущности (title, description, icon, schema)."""
        type_id = kwargs.get("type", "")
        if not type_id:
            return {"success": False, "error": "Нужен аргумент type"}
        schema = kwargs.get("schema")
        if isinstance(schema, str):
            try:
                schema = json.loads(schema)
            except (json.JSONDecodeError, TypeError):
                schema = None
        result = self.entity_manager.update_type(
            type_id,
            title=kwargs.get("title"),
            description=kwargs.get("description"),
            icon=kwargs.get("icon"),
            schema=schema,
        )
        # Перерегистрируем инструменты (описания могли измениться из-за schema)
        if result.get("success") and self.entity_manager.is_dynamic(type_id):
            self._unregister_entity_tools_for(type_id)
            self._register_entity_tools_for(type_id)
        return result

    def _entity_type_remove(self, **kwargs):
        """Удалить пользовательский тип сущности."""
        type_id = kwargs.get("type", "")
        if not type_id:
            return {"success": False, "error": "Нужен аргумент type"}
        if type_id in ("tasks", "memories", "contexts", "projects",
                       "memory", "context", "journal", "logs", "config"):
            return {"success": False, "error": f"Тип '{type_id}' встроенный — нельзя удалить"}
        drop_entries = kwargs.get("drop_entries") in (True, "true", "True", 1, "1")
        result = self.entity_manager.remove_type(type_id, drop_entries=drop_entries)
        # Авто-инструменты снимаются только за удалённым типом: при отказе
        # (реестровый тип, записи без drop_entries) тип жив и инструменты нужны.
        if result.get("success"):
            self._unregister_entity_tools_for(type_id)
        return result

    def _entity_add(self, **kwargs):
        """Добавить запись в сущность (пользовательские типы)."""
        entity_type = kwargs.get("type", "")
        title = kwargs.get("title", "")
        if not entity_type or not title:
            return {"success": False, "error": "Нужны аргументы type и title"}

        # Для встроенных типов — перенаправляем или даём подсказку
        if entity_type == "tasks" or entity_type == "task":
            return self._task_add(**{k: v for k, v in kwargs.items() if k != "type"})

        # Встроенные типы (и единственное, и множественное число)
        BUILTIN_TYPES = {
            "memories": "memories", "memory": "memories",
            "contexts": "contexts", "context": "contexts",
            "projects": "projects", "project": "projects",
        }
        if entity_type in BUILTIN_TYPES:
            canonical = BUILTIN_TYPES[entity_type]
            return {
                "success": False,
                "error": (
                    f"Тип '{entity_type}' ВСТРОЕННЫЙ — entity_add не поддерживает его. "
                    f"Для чтения: entity_list(type='{canonical}'). "
                    f"Если нужно создать НОВЫЙ тип данных, используй "
            f"entity_type_create(type='мой_тип', title='Название') — "
                    f"это создаст 5 авто-инструментов: "
            f"мой_тип_add, мой_тип_list, мой_тип_get, мой_тип_search, мой_тип_delete."
                )
            }

        # Автосоздание типа, если он ещё не зарегистрирован
        if not self.entity_manager.has_type(entity_type):
            auto_title = entity_type.replace("_", " ").title()
            create_result = self.entity_manager.create_type(
                entity_type, auto_title,
                description="Автосоздано при первом entity_add",
            )
            if create_result.get("success"):
                self._register_entity_tools_for(create_result["type"])
                log.ok("entities", f"Автосоздан тип '{entity_type}' при entity_add")
                # SSE → GUI обновит список сущностей
                if hasattr(self, '_gui_events') and self._gui_events is not None:
                    self._gui_events.put({"event": "activity", "data": {
                        "type": "entity_type_created", "detail": auto_title,
                        "extra": {"type_id": entity_type}
                    }})
            else:
                return create_result

        description = kwargs.get("description", "")
        data = kwargs.get("data")
        result = self.entity_manager.add_entry(entity_type, title, description, data)
        # Strip internal fields so the LLM doesn't leak IDs/timestamps
        if result.get("success"):
            result = self.entity_manager._sanitize_for_llm(result, strip_id=True)
        # SSE → GUI обновит счётчики
        if result.get("success") and hasattr(self, '_gui_events') and self._gui_events is not None:
            self._gui_events.put({"event": "activity", "data": {
                "type": "entity_changed", "detail": title[:60],
                "extra": {"type_id": entity_type}
            }})
        return result

    def _entity_update(self, **kwargs):
        """Обновить запись в пользовательской сущности."""
        entity_type = kwargs.get("type", "")
        entity_id = kwargs.get("id")
        if not entity_type or entity_id is None:
            return {"success": False, "error": "Нужны аргументы type и id"}

        # tasks — теперь dynamic (Stage D/E), доступ через entity_update разрешён.
        # memory/context/projects остаются builtin со своими хранилищами.
        if entity_type in ("memories", "memory", "contexts", "context", "projects", "project"):
            return {"success": False, "error": (
                f"Тип '{entity_type}' встроенный — entity_update не поддерживает его."
            )}

        result = self.entity_manager.update_entry(
            entity_type, int(entity_id),
            title=kwargs.get("title"),
            description=kwargs.get("description"),
            data=kwargs.get("data")
        )
        # Strip internal fields so the LLM doesn't leak IDs/timestamps
        if result.get("success"):
            result = self.entity_manager._sanitize_for_llm(result)
        return result

    def _entity_remove(self, **kwargs):
        """Удалить запись из пользовательской сущности."""
        entity_type = kwargs.get("type", "")
        entity_id = kwargs.get("id")
        if not entity_type or entity_id is None:
            return {"success": False, "error": "Нужны аргументы type и id"}

        # tasks — теперь dynamic (Stage D/E), доступ через entity_remove разрешён.
        # Удаление tasks делегируется EntityManager.remove_entry → SQLite + хуки on_delete.
        if entity_type in ("memories", "memory", "contexts", "context", "projects", "project"):
            return {"success": False, "error": f"Тип '{entity_type}' встроенный — entity_remove не поддерживает его."}

        owns_files = getattr(self.entity_manager, "_owns_files", None)
        if callable(owns_files) and owns_files(entity_type) is True:
            # ARCH-3437 С11, «Q-170 в»: запись с файлами Koan только просит удалить, удаляет человек.
            return self.entity_manager.request_delete(entity_type, int(entity_id), kwargs.get("reason", ""))
        return self.entity_manager.remove_entry(entity_type, int(entity_id))

    # ─── External Entity Managers ───

    def _manager_list(self, **kwargs):
        """Список внешних менеджеров сущностей."""
        managers = self.manager_loader.list_managers()
        if not managers:
            return {
                "success": True,
                "managers": [],
                "count": 0,
                "hint": "Нет внешних менеджеров. Создай через manager_create(type, title, ...).",
                "managers_dir": self.managers_dir,
            }
        return {"success": True, "managers": managers, "count": len(managers)}

    def _manager_create(self, **kwargs):
        """Создать новый внешний менеджер сущностей (генерирует .py файл)."""
        type_id = kwargs.get("type", "")
        title = kwargs.get("title", "")
        if not type_id or not title:
            return {"success": False, "error": "Нужны аргументы type и title"}

        description = kwargs.get("description", "")
        icon = kwargs.get("icon", "📦")
        schema = kwargs.get("schema")
        if isinstance(schema, str):
            try:
                import json as _json
                schema = _json.loads(schema)
            except (ValueError, TypeError):
                schema = None

        result = self.manager_loader.create_manager(type_id, title, description, icon, schema)
        if result.get("success"):
            # Регистрируем тип в EntityManager
            safe_id = result["type_id"]
            self.manager_loader.register_types(self.entity_manager)
            # Регистрируем стандартные CRUD-инструменты
            if self.entity_manager.is_dynamic(safe_id):
                self._register_entity_tools_for(safe_id)
            # Регистрируем кастомные инструменты (если есть)
            self._register_manager_custom_tools()
        return result

    def _manager_remove(self, **kwargs):
        """Удалить внешний менеджер (тип и данные сохраняются)."""
        type_id = kwargs.get("type", "")
        if not type_id:
            return {"success": False, "error": "Нужен аргумент type"}

        # Снимаем хуки
        self.entity_manager.unregister_hooks(type_id)
        # Удаляем кастомные инструменты менеджера
        custom = self.manager_loader.get_custom_tools(type_id)
        for name in custom:
            self._registry.pop(name, None)
        # Удаляем файл менеджера
        return self.manager_loader.remove_manager(type_id)

    def _manager_source(self, **kwargs):
        """Исходный код менеджера (с номерами строк для редактирования)."""
        type_id = kwargs.get("type", "")
        if not type_id:
            return {"success": False, "error": "Нужен аргумент type"}
        return self.manager_loader.get_manager_source(type_id)

    def _manager_reload(self, **kwargs):
        """Перезагрузить все внешние менеджеры (hot reload)."""
        # Удаляем старые кастомные инструменты
        for type_id in self.manager_loader.get_managed_types():
            custom = self.manager_loader.get_custom_tools(type_id)
            for name in custom:
                self._registry.pop(name, None)
            self.entity_manager.unregister_hooks(type_id)

        count = self.manager_loader.reload()
        self.manager_loader.register_types(self.entity_manager)
        # Мост для хуков
        self.entity_manager.set_bridge(self.plugin_loader._koan_bridge)
        self._register_manager_custom_tools()
        return {
            "success": True,
            "reloaded": count,
            "managed_types": self.manager_loader.get_managed_types(),
        }

    def _manager_reset(self, **kwargs):
        """Сбросить extension-менеджер к base-версии.

        Параметры:
            type_id: ID типа менеджера для сброса
        """
        type_id = kwargs.get("type_id", "").strip()
        if not type_id:
            return {"success": False, "error": "Нужен аргумент type_id"}
        result = self.manager_loader.reset_to_base(type_id)
        if result.get("success"):
            # Перерегистрируем типы и хуки
            self.manager_loader.register_types(self.entity_manager)
            self.entity_manager.set_bridge(self.plugin_loader._koan_bridge)
        return result

    def _manager_layers(self, **kwargs):
        """Показать слои (base/extension) всех менеджеров."""
        return {
            "success": True,
            "layers": self.manager_loader.list_layers(),
        }

    # ─── Tags & Topic Search (unified) ───

    def _topic_search(self, **kwargs):
        """Единый кросс-типовой поиск: сущности + плагины + лента по теме.

        Ищет по 4 источникам:
        1. FTS5 по всем сущностям
        2. Теги сущностей (OR)
        3. Плагины (теги + описания)
        4. Лента событий (теги + текст)
        """
        query = kwargs.get("query", "").strip()
        if not query:
            return {"success": False, "error": "Нужен аргумент query"}

        types_filter = kwargs.get("types")
        if isinstance(types_filter, str):
            types_filter = [t.strip() for t in types_filter.split(",") if t.strip()]
        limit = int(kwargs.get("limit", 30))
        # Source filter: entities, plugins, feed (default: all)
        sources_raw = kwargs.get("sources", "")
        if isinstance(sources_raw, str) and sources_raw.strip():
            sources = set(s.strip() for s in sources_raw.split(","))
        else:
            sources = {"entities", "plugins", "feed"}

        entities: dict = {}
        total = 0
        seen_keys = set()
        feed_items = []

        # 1. FTS5 кросс-типовой поиск
        if "entities" in sources:
            try:
                fts_results, fts_total = self.entity_manager.search_global(
                    query, type_ids=types_filter, limit=limit,
                )
                for item in fts_results:
                    tid = item.get("type_id", "unknown")
                    key = (tid, item.get("id"))
                    if key not in seen_keys:
                        seen_keys.add(key)
                        entities.setdefault(tid, []).append(item)
                        total += 1
            except Exception:
                pass

        # 2. Поиск по тегам сущностей
        keywords = [w.strip().lower() for w in query.split() if len(w.strip()) >= 2]
        if keywords and "entities" in sources:
            try:
                tag_results = self.entity_manager.search_by_tags(
                    keywords, type_ids=types_filter, limit=limit,
                )
                for item in tag_results:
                    tid = item.get("type_id", "unknown")
                    key = (tid, item.get("id"))
                    if key not in seen_keys:
                        seen_keys.add(key)
                        entities.setdefault(tid, []).append(item)
                        total += 1
            except Exception:
                pass

        # 3. Поиск плагинов по тегам и описаниям
        plugin_matches = []
        if "plugins" in sources:
            try:
                plugin_matches = self.plugin_loader.search_by_tags_and_desc(query)
            except Exception:
                pass

        # 4. Поиск по ленте событий (теги + текст)
        if "feed" in sources:
            try:
                feed_mgr = getattr(self, 'feed', None)
                if feed_mgr:
                    feed_items = feed_mgr.search(
                        query=query, tags=keywords or None, limit=min(limit, 20),
                    )
            except Exception:
                pass

        # 5. Сбор всех связанных тегов
        all_tags = set()
        for items in entities.values():
            for item in items:
                for t in item.get("tags", []):
                    all_tags.add(t)
        for p in plugin_matches:
            for t in p.get("tags", []):
                all_tags.add(t)
        for f in feed_items:
            for t in f.get("tags", []):
                all_tags.add(t)

        return {
            "success": True,
            "query": query,
            "entities": entities,
            "plugins": plugin_matches[:10],
            "feed": feed_items[:20],
            "related_tags": sorted(all_tags)[:30],
            "total": total + len(plugin_matches[:10]) + len(feed_items[:20]),
        }

    def _person_search(self, **kwargs):
        em = getattr(self, "entity_manager", None)
        db = getattr(em, "db", None)
        if em is None or db is None or not hasattr(db, "search_person_search"):
            return self._person_tool_fail("person_search unavailable: entity_manager.db not available")
        query = str(kwargs.get("query") or "").strip()
        if not query:
            return self._person_tool_fail("query is required")
        try:
            results = _person_tools.person_search(
                query,
                db_search=db.search_person_search,
                get_entry=em.get_entry,
                limit=int(kwargs.get("limit") or _person_tools.DEFAULT_SEARCH_LIMIT),
            )
            return {"success": True, "query": query, "results": results, "count": len(results)}
        except Exception as e:
            return self._person_tool_fail(f"person_search failed: {e}")

    def _person_get(self, **kwargs):
        em = getattr(self, "entity_manager", None)
        if em is None:
            return self._person_tool_fail("entity_manager not available")
        person_id = kwargs.get("person_id")
        if person_id is None:
            return self._person_tool_fail("person_id is required")
        try:
            payload = _person_tools.person_get(person_id, get_entry=em.get_entry, list_entries=em.list_entries)
        except Exception as e:
            return self._person_tool_fail(f"person_get failed: {e}")
        if payload is None:
            return self._person_tool_fail(f"person#{person_id} not found")
        return {"success": True, **payload}

    def _person_context_for(self, **kwargs):
        em = getattr(self, "entity_manager", None)
        db = getattr(em, "db", None)
        if em is None or db is None or not hasattr(db, "search_person_search"):
            return self._person_tool_fail("person_context_for unavailable: entity_manager.db not available")
        person = str(kwargs.get("person") or kwargs.get("query") or kwargs.get("person_id") or "").strip()
        if not person:
            return self._person_tool_fail("person is required")
        try:
            if not person.lstrip("#").isdigit():
                candidates = _person_tools.person_search(
                    person,
                    db_search=db.search_person_search,
                    get_entry=em.get_entry,
                    limit=3,
                )
                if len(candidates) > 1:
                    request_id = self._create_person_reference_disambiguation_request(
                        person,
                        candidates,
                        blocked_tool="person_context_for",
                    )
                    return {
                        "success": False,
                        "status": "person_disambiguation_required",
                        "error": "person reference is ambiguous; waiting for user disambiguation",
                        "query": person,
                        "request_id": request_id,
                        "candidates": self._safe_person_disambiguation_candidates(candidates),
                    }
            ctx = _person_tools.person_context_for(
                person,
                db_search=db.search_person_search,
                get_entry=em.get_entry,
                list_entries=em.list_entries,
                budget_tokens=int(kwargs.get("budget_tokens") or _person_tools.DEFAULT_CONTEXT_BUDGET_TOKENS),
            )
        except Exception as e:
            return self._person_tool_fail(f"person_context_for failed: {e}")
        if ctx is None:
            return self._person_tool_fail(f"person context not found for '{person}'")
        return {"success": True, **ctx.to_dict()}

    def _create_person_reference_disambiguation_request(
        self,
        query: str,
        candidates: List[Mapping[str, Any]],
        *,
        blocked_tool: str,
    ) -> str:
        em = getattr(self, "entity_manager", None)
        if em is None or not hasattr(em, "add_entry"):
            return ""
        safe_candidates = self._safe_person_disambiguation_candidates(candidates)
        candidate_ids = [str(item.get("person_id") or "").strip() for item in safe_candidates if str(item.get("person_id") or "").strip()]
        source_hash = hashlib.sha1("\n".join([query, blocked_tool, *candidate_ids]).encode("utf-8")).hexdigest()[:12]
        source_id = f"person.disambiguation.{source_hash}"
        existing = self._pending_user_request_by_source_id(source_id)
        if existing:
            return str(existing.get("id") or "")
        question = f"Which person did you mean by {query}?"
        try:
            result = em.add_entry(
                "user_requests",
                "Person clarification required",
                question,
                {
                    "source_type": "person_disambiguation",
                    "source_id": source_id,
                    "kind": "person_reference_disambiguation",
                    "schema_version": "person_reference_disambiguation.v1",
                    "question": question,
                    "status": "pending",
                    "query": query,
                    "context": "A person reference matched multiple profiles. Koan must not pick a candidate without user confirmation.",
                    "blocked_tool": {"tool": blocked_tool, "args": {"person": query}},
                    "candidates": safe_candidates,
                },
            )
        except Exception:
            return ""
        entry = result.get("entry") if isinstance(result, Mapping) else None
        return str((entry or {}).get("id") or "")

    def _pending_user_request_by_source_id(self, source_id: str) -> Mapping[str, Any] | None:
        em = getattr(self, "entity_manager", None)
        if em is None or not hasattr(em, "list_entries"):
            return None
        try:
            result = em.list_entries("user_requests", fields=["*"], limit=0) or {}
        except TypeError:
            try:
                result = em.list_entries("user_requests", fields=["*"]) or {}
            except Exception:
                return None
        except Exception:
            return None
        for item in result.get("items", []) or []:
            if not isinstance(item, Mapping):
                continue
            data = item.get("data") if isinstance(item.get("data"), Mapping) else {}
            if str(data.get("source_id") or "") == source_id and str(data.get("status") or "") == "pending":
                return item
        return None

    @staticmethod
    def _safe_person_disambiguation_candidates(candidates: List[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in candidates[:5]:
            if not isinstance(item, Mapping):
                continue
            candidate = {
                "person_id": str(item.get("person_id") or "").strip(),
                "display_name": str(item.get("display_name") or "").strip(),
                "status": str(item.get("status") or "").strip(),
                "identity_confidence": float(item.get("identity_confidence") or 0.0),
                "summary_short": str(item.get("summary_short") or "").strip(),
                "redacted_identifier": str(item.get("value_redacted") or "").strip(),
            }
            out.append({key: value for key, value in candidate.items() if value not in ("", None, [], {})})
        return out

    def _person_episodes(self, **kwargs):
        em = getattr(self, "entity_manager", None)
        if em is None:
            return self._person_tool_fail("entity_manager not available")
        person_id = kwargs.get("person_id")
        if person_id is None:
            return self._person_tool_fail("person_id is required")
        try:
            episodes = _person_tools.person_episodes(
                person_id,
                list_entries=em.list_entries,
                get_entry=em.get_entry,
                since=str(kwargs.get("since") or ""),
                limit=int(kwargs.get("limit") or _person_tools.DEFAULT_EPISODE_LIMIT),
            )
            return {"success": True, "person_id": str(person_id), "episodes": episodes, "count": len(episodes)}
        except Exception as e:
            return self._person_tool_fail(f"person_episodes failed: {e}")

    def _person_explain(self, **kwargs):
        em = getattr(self, "entity_manager", None)
        if em is None:
            return self._person_tool_fail("entity_manager not available")
        person_id = kwargs.get("person_id")
        if person_id is None:
            return self._person_tool_fail("person_id is required")
        try:
            payload = _person_tools.person_explain(person_id, get_entry=em.get_entry, list_entries=em.list_entries)
        except Exception as e:
            return self._person_tool_fail(f"person_explain failed: {e}")
        if payload is None:
            return self._person_tool_fail(f"person#{person_id} not found")
        return {"success": True, **payload}

    def _tag_add(self, **kwargs):
        """Добавить теги к записи сущности."""
        entity_type = kwargs.get("type", "")
        entry_id = kwargs.get("id")
        tags = kwargs.get("tags", [])
        if not entity_type or entry_id is None:
            return {"success": False, "error": "Нужны аргументы type и id"}
        if not tags:
            return {"success": False, "error": "Нужен аргумент tags (список строк)"}
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        return self.entity_manager.add_tags(entity_type, int(entry_id), tags)

    def _tag_remove(self, **kwargs):
        """Удалить теги с записи сущности."""
        entity_type = kwargs.get("type", "")
        entry_id = kwargs.get("id")
        tags = kwargs.get("tags")
        if not entity_type or entry_id is None:
            return {"success": False, "error": "Нужны аргументы type и id"}
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        return self.entity_manager.remove_tags(entity_type, int(entry_id), tags or None)

    def _tag_list(self, **kwargs):
        """Список тегов: все теги с кол-вом записей или теги конкретной записи."""
        entity_type = kwargs.get("type", "")
        entry_id = kwargs.get("id")

        # Если указан id — вернуть теги конкретной записи
        if entity_type and entry_id is not None:
            return self.entity_manager.get_tags(entity_type, int(entry_id))

        # Иначе — список всех тегов (опционально по типу)
        tags = self.entity_manager.list_all_tags(type_id=entity_type or None)
        return {
            "success": True,
            "tags": tags,
            "count": len(tags),
            "filter_type": entity_type or None,
        }
