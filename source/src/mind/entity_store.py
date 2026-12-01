"""
Koan Entity Manager — Универсальная система сущностей.

ВСЁ в Koan — это сущности: память, контексты, задачи, журнал, логи, конфиг,
и любые новые типы данных, которые Koan создаёт на лету.

Каждый тип сущности имеет:
  - type_id     — уникальный идентификатор
  - title       — отображаоане имя
  - description — описание назначения и поведения
  - icon        — эмодзи
  - schema      — определение полей (для валидации и генерации инструментов)
  - builtin     — встроенный ли тип (управляется специализированным модулем)

Для динамических (не builtin) типов автоматически генерируются инструменты:
  {type}_add, {type}_list, {type}_get, {type}_search, {type}_delete
Эти инструменты регистрируются в ToolsManager и немедленно доступны LLM.

Хранение:
  SQLite + FTS5 (koan.db в store_dir).
  Миграция: JSON файлы автоматически мигрируются в SQLite при первом запуске.
"""

import json
import time
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable, Tuple

from logger import log
from sqlite_store import KoanDatabase
from core_store_owner import (
    CoreStoreUnavailable, _acquire_for_database, _assert_admission_owned,
    _acquire_auxiliary_directory, _assert_auxiliary_owned, _safe_leaf,
)
from entity_registry import build_default_registry, EntityRegistry


# ─── Встроенные типы сущностей (метаданные; управляются специализированными модулями) ───

BUILTIN_ENTITY_TYPES = {
    "memory": {
        "title": "Memory",
        "icon": "💾",
        "description": "File memory for complex multi-step tasks. Stores plans, subtasks, progress and notes.",
        "storage": "_memory",
    },
    "context": {
        "title": "Contexts",
        "icon": "🎯",
        "description": (
            "Consciousness focus on project/area. Hierarchy: project > module > task."
            " Stores dialog history and notes."
        ),
        "storage": "_context",
    },
    # "tasks" — removed from builtins (Stage D/E: migrated to EntityQueue → SQLite)
    # Managed by EntityQueue + QueueAdapter. Type ensured in entity_setup.py.
    "journal": {
        "title": "Journal",
        "icon": "📓",
        "description": "Introspection journal: diagnostic events, reflections, insights, goals.",
        "storage": "_journal",
    },
    "logs": {
        "title": "Logs",
        "icon": "📜",
        "description": "Consciousness operation log files. Records of all actions, errors, LLM requests.",
        "storage": "_logs",
    },
    "config": {
        "title": "Configuration",
        "icon": "⚙️",
        "description": "User settings: tool categories and other parameters.",
        "storage": "_config",
    },
    # reflections — НЕ встроенный тип! Управляется модулем reflections.py через _ensure_entity_type()
}


_PERSON_GRAPH_TYPES = {
    "person_profile",
    "person_identifier",
    "person_episode_link",
    "person_link",
    "identifier_sighting",
    "participant_observation",
}
_PERSON_GRAPH_RAW_PII_KEYS = {
    "raw",
    "raw_value",
    "raw_pii",
    "identifier_value",
    "phone_number",
    "email",
    "address",
}


class EntityManager:
    """Универсальная система сущностей Koan.

    Управляет реестром всех типов сущностей (встроенных и динамических),
    данными динамических типов, и генерирует инструменты для них.

    Бэкенд: SQLite + FTS5 (koan.db в store_dir).
    """

    def __init__(self, store_dir: str, db: KoanDatabase = None):
        self.store_dir = Path(store_dir)
        if db is None:
            admission = _acquire_for_database(str(self.store_dir / "koan.db"))
            self._db = KoanDatabase(admission.db_path)
        else:
            if not isinstance(db, KoanDatabase):
                raise CoreStoreUnavailable()
            _assert_admission_owned(db._owner_admission)
            self._db = db
        self._owner_binding = _acquire_auxiliary_directory(
            self._db._owner_admission, store_dir)
        self._owned_store_dir = Path(self._owner_binding.directory)
        self._owned_store_dir.mkdir(parents=True, exist_ok=True)

        self._hooks: Dict[str, Dict[str, Callable]] = {}  # type_id → {on_add, on_update, on_delete}
        self._on_transition_callbacks: list = []  # post-transition observers
        self._koan_bridge = None  # KoanBridge для хуков (инжектится извне)
        # Файлы сущностей (ARCH-3437 С11): ставит project_entities.start_for; None — у типов файлов нет.
        self.files = None

        # Architecture registry (Stage B) — декларативные определения всех типов
        self._registry: EntityRegistry = build_default_registry()

        # Миграция JSON → SQLite (один раз при первом запуске)
        self._db.migrate_from_json(str(self._owned_store_dir))

        # Инициализация встроенных типов
        self._ensure_builtin_types()

        # Синхронизация типов из EntityRegistry в DB
        self._sync_registry_types()

        # Миграция legacy JSON файлов в реестр
        self._migrate_legacy_files()

        # Миграция тегов из data.tags/data.category в таблицу entity_tags
        self._db.migrate_tags_from_data()

        # Счётчики для статистики
        types = self._db.list_types(include_builtin=True)
        dynamic_count = sum(1 for t in types if not t.get("builtin"))
        log.ok("entities", f"Entity manager: {self.store_dir} ({len(types)} types, {dynamic_count} dynamic) [SQLite]")

    @property
    def db(self) -> KoanDatabase:
        """Доступ к KoanDatabase (для VectorStore и др.)."""
        return self._db

    # ══════════════════════════════════════════════════════════════
    #  Реестр типов
    # ══════════════════════════════════════════════════════════════

    def _ensure_builtin_types(self):
        """Гарантировать наличие встроенных типов в БД."""
        for type_id, meta in BUILTIN_ENTITY_TYPES.items():
            existing = self._db.get_type(type_id)
            if not existing:
                self._db.upsert_type(
                    type_id=type_id,
                    title=meta.get("title", type_id),
                    description=meta.get("description", ""),
                    icon=meta.get("icon", "📦"),
                    builtin=True,
                    storage=meta.get("storage", ""),
                )
            else:
                # Обновляем метаданные встроенных если изменились
                needs_update = False
                for k in ("title", "icon", "description", "storage"):
                    if meta.get(k) and existing.get(k) != meta.get(k):
                        needs_update = True
                        break
                if not existing.get("builtin"):
                    needs_update = True
                if needs_update:
                    self._db.upsert_type(
                        type_id=type_id,
                        title=meta.get("title", type_id),
                        description=meta.get("description", ""),
                        icon=meta.get("icon", "📦"),
                        builtin=True,
                        storage=meta.get("storage", ""),
                    )

        # Миграция: reflections раньше был builtin, теперь dynamic
        refl = self._db.get_type("reflections")
        if refl and refl.get("builtin"):
            self._db.upsert_type(
                type_id="reflections",
                title=refl.get("title", "reflections"),
                description=refl.get("description", ""),
                icon=refl.get("icon", "📦"),
                builtin=False,
            )
            log.ok("entities", "Migration: reflections → dynamic")

        # Migration: tasks was builtin (JSON Stack), now dynamic (EntityQueue → SQLite)
        tasks_t = self._db.get_type("tasks")
        if tasks_t and tasks_t.get("builtin"):
            self._db.upsert_type(
                type_id="tasks",
                title=tasks_t.get("title", "Tasks"),
                description=tasks_t.get("description", ""),
                icon=tasks_t.get("icon", "📋"),
                builtin=False,
            )
            log.ok("entities", "Migration: tasks → dynamic (EntityQueue)")

    def _sync_registry_types(self):
        """Sync types from EntityRegistry (Stage B) into SQLite DB.

        Creates missing dynamic types and updates metadata for existing ones.
        Builtin types (memory, context, etc.) are skipped — they are
        managed by _ensure_builtin_types() with their own storage paths.
        """
        synced = 0
        for td in self._registry.all_types():
            type_id = td.type_id
            # Skip builtin types — managed separately
            if type_id in BUILTIN_ENTITY_TYPES:
                continue
            existing = self._db.get_type(type_id)
            if not existing:
                self._db.upsert_type(
                    type_id=type_id,
                    title=td.title,
                    description=td.description,
                    icon=td.icon,
                    builtin=False,
                )
                synced += 1
            else:
                # Update metadata if registry has better info
                needs_update = False
                if td.title and existing.get("title") != td.title:
                    needs_update = True
                if td.icon and existing.get("icon") != td.icon:
                    needs_update = True
                if td.description and not existing.get("description"):
                    needs_update = True
                if needs_update:
                    self._db.upsert_type(
                        type_id=type_id,
                        title=td.title or existing.get("title", type_id),
                        description=td.description or existing.get("description", ""),
                        icon=td.icon or existing.get("icon", "📦"),
                        builtin=False,
                    )
                    synced += 1
        if synced:
            log.ok("entities", f"Registry sync: {synced} types updated/created")

    def _migrate_legacy_files(self):
        """Миграция старых .json файлов (до реестра) — типы, которых нет в БД."""
        _assert_auxiliary_owned(self._owner_binding)
        for filepath in self._owned_store_dir.glob("*.json"):
            if filepath.name.startswith("_"):
                continue
            type_id = filepath.stem
            if self._db.get_type(type_id):
                continue
            try:
                data = json.loads(filepath.read_text(encoding="utf-8"))
                self._db.upsert_type(
                    type_id=type_id,
                    title=data.get("title", type_id),
                    description=data.get("description", ""),
                    icon=data.get("icon", "📦"),
                    builtin=False,
                    schema=data.get("schema", {}),
                )
                # Мигрируем записи из этого файла
                entries = data.get("entries", [])
                for entry in entries:
                    self._db.add_entry(
                        type_id=type_id,
                        title=entry.get("title", ""),
                        description=entry.get("description", ""),
                        data=entry.get("data"),
                    )
                log.ok("entities", f"Migrated type from JSON: {type_id} ({len(entries)} entries)")
            except (json.JSONDecodeError, OSError):
                continue

    def _replace_entry_data(self, type_id: str, entry_id: int, data: Optional[Dict[str, Any]]) -> bool:
        """Replace entry data_json wholesale without merge semantics."""
        if not self._db.get_entry(type_id, entry_id):
            return False
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            self._db.execute(
                "UPDATE entity_entries SET data_json=?, updated_at=? WHERE type_id=? AND id=?",
                (json.dumps(data or {}, ensure_ascii=False), now, type_id, entry_id),
            )
            self._db.commit()
            return True
        except CoreStoreUnavailable:
            raise
        except Exception as exc:
            log.warn("entities", f"entry data replace failed for {type_id}#{entry_id}: {exc}")
            return False

    # ══════════════════════════════════════════════════════════════
    #  Управление типами
    # ══════════════════════════════════════════════════════════════

    def list_types(self, include_builtin: bool = True) -> List[Dict[str, Any]]:
        """Список всех типов сущностей."""
        types = self._db.list_types(include_builtin=include_builtin)
        result = []
        for t in types:
            tid = t["type_id"]
            is_builtin = t.get("builtin", False)
            info = {
                "type": tid,
                "icon": t.get("icon", "📦"),
                "title": t.get("title", tid),
                "description": t.get("description", ""),
                "builtin": is_builtin,
            }
            if not is_builtin:
                info["entries_count"] = self._db.count_entries(tid)
                schema = t.get("schema", {})
                if schema:
                    info["fields"] = list(schema.keys())
            result.append(info)
        return result

    def get_type(self, type_id: str) -> Optional[Dict[str, Any]]:
        """Получить полное определение типа."""
        return self._db.get_type(type_id)

    def has_type(self, type_id: str) -> bool:
        """Проверить существование типа."""
        return self._db.get_type(type_id) is not None

    def is_dynamic(self, type_id: str) -> bool:
        """Является ли тип динамическим (не встроенным)."""
        t = self._db.get_type(type_id)
        return t is not None and not t.get("builtin")

    # ══════════════════════════════════════════════════════════════
    #  Хуки внешних менеджеров
    # ══════════════════════════════════════════════════════════════

    def register_hooks(self, type_id: str, hooks: Dict[str, Optional[Callable]]):
        """Зарегистрировать хуки для типа сущности.

        hooks — dict с ключами on_add, on_update, on_delete (значения — callable или None).
        """
        active = {k: v for k, v in hooks.items() if v is not None}
        if active:
            self._hooks[type_id] = active
            log.ok("entities", f"Hooks for '{type_id}': {', '.join(active.keys())}")

    def unregister_hooks(self, type_id: str):
        """Снять хуки для типа."""
        self._hooks.pop(type_id, None)

    def has_hooks(self, type_id: str) -> bool:
        """Есть ли хуки для типа."""
        return type_id in self._hooks

    def register_transition_callback(self, callback) -> None:
        """Зарегистрировать post-transition observer.

        Callback вызывается ПОСЛЕ успешного transition():
            callback(type_id, entry_id, old_status, new_status, entry_dict)

        Используется FeedProjection для автоматической проекции
        lifecycle событий в ленту.
        """
        self._on_transition_callbacks.append(callback)

    def set_bridge(self, bridge):
        """Установить KoanBridge для хуков (передаётся при вызове on_add/on_update/on_delete)."""
        self._koan_bridge = bridge

    def _call_hook(self, type_id: str, hook_name: str, *args, **kwargs):
        """Вызвать хук если зарегистрирован. Возвращает результат хука или None."""
        hooks = self._hooks.get(type_id)
        if not hooks:
            return None
        fn = hooks.get(hook_name)
        if not fn:
            return None
        try:
            return fn(*args, koan=self._koan_bridge, **kwargs)
        except CoreStoreUnavailable:
            raise
        except Exception as e:
            log.error("entities", f"Hook error {hook_name} for '{type_id}': {e}")
            return None

    def create_type(self, type_id: str, title: str, description: str = "",
                    icon: str = "📦", schema: Optional[Dict] = None) -> Dict[str, Any]:
        """Создать новый динамический тип сущности.

        schema — определение полей:
        {
            "language": {"type": "string", "required": true, "description": "Язык программирования"},
            "code":     {"type": "string", "required": true, "description": "Исходный код"},
            "tags":     {"type": "list",   "description": "Теги для поиска"}
        }

        Автоматически генерирует 5 инструментов: {type}_add, {type}_list,
        {type}_get, {type}_search, {type}_delete.
        """
        safe_id = "".join(c if c.isalnum() or c == "_" else "_" for c in type_id).lower().strip("_")
        if not safe_id:
            return {"success": False, "error": "Invalid type_id"}

        existing = self._db.get_type(safe_id)
        if existing:
            if existing.get("builtin"):
                return {"success": False, "error": f"Type '{safe_id}' is builtin — cannot redefine"}
            return {"success": False, "error": f"Type '{safe_id}' already exists"}

        self._db.upsert_type(
            type_id=safe_id,
            title=title,
            description=description,
            icon=icon,
            builtin=False,
            schema=schema,
        )

        log.ok("entities", f"Created type: {icon} {safe_id} ({title})")

        tools = self.tool_names_for_type(safe_id)
        return {
            "success": True,
            "type": safe_id,
            "title": title,
            "schema": schema or {},
            "auto_tools": tools,
            "message": f"Type '{title}' created. Available tools: {', '.join(tools)}"
        }

    def update_type(self, type_id: str, title: Optional[str] = None,
                    description: Optional[str] = None, icon: Optional[str] = None,
                    schema: Optional[Dict] = None) -> Dict[str, Any]:
        """Обновить определение типа (title, description, icon, schema)."""
        existing = self._db.get_type(type_id)
        if not existing:
            return {"success": False, "error": f"Type '{type_id}' not found"}
        if existing.get("builtin"):
            return {"success": False, "error": f"Type '{type_id}' is builtin — cannot modify"}

        self._db.upsert_type(
            type_id=type_id,
            title=title if title is not None else existing.get("title", type_id),
            description=description if description is not None else existing.get("description", ""),
            icon=icon if icon is not None else existing.get("icon", "📦"),
            builtin=False,
            schema=schema if schema is not None else existing.get("schema", {}),
        )
        log.ok("entities", f"Updated type: {type_id}")
        return {"success": True, "type": type_id}

    def remove_type(self, type_id: str, *, drop_entries: bool = False) -> Dict[str, Any]:
        """Удалить динамический тип сущности.

        Отказ (T-2590):
        - тип объявлен в ``EntityRegistry`` — его читает код, и молча удалённый
          тип молча выключает поведение (так пропал ``service_config`` вместе с
          признаками рантайма); реестровый тип к тому же восстанавливается при
          следующем старте, то есть удаление лишь рвёт работу до перезапуска;
        - у типа есть записи, а ``drop_entries`` не выставлен явно — удалить
          тип вместе с данными можно только осознанно.
        """
        existing = self._db.get_type(type_id)
        if not existing:
            return {"success": False, "error": f"Type '{type_id}' not found"}
        if existing.get("builtin"):
            return {"success": False, "error": f"Type '{type_id}' is builtin — cannot delete"}
        if type_id in self._registry:
            return {"success": False,
                    "error": f"Type '{type_id}' is declared in EntityRegistry — code depends on it, cannot delete"}
        entries = self._db.count_entries(type_id)
        if entries and self._owns_files(type_id):
            return {"success": False, "entries": entries,
                    "error": (f"Type '{type_id}' keeps files of its entries — delete the entries "
                              f"in the Koan window first")}
        if entries and not drop_entries:
            return {"success": False,
                    "error": (f"Type '{type_id}' has {entries} entries — delete them first "
                              f"or pass drop_entries=True to delete the type with its data"),
                    "entries": entries}

        _safe_leaf(type_id + ".json")
        tools = self.tool_names_for_type(type_id)
        _assert_auxiliary_owned(self._owner_binding)
        self._db.remove_type(type_id)

        # Удалить JSON файл данных (если ещё есть — legacy)
        data_file = self._owned_store_dir / f"{type_id}.json"
        if data_file.exists():
            _assert_auxiliary_owned(self._owner_binding)
            try:
                data_file.unlink()
            except OSError:
                pass

        log.ok("entities", f"Deleted type: {type_id}")
        return {"success": True, "deleted": type_id, "removed_tools": tools}

    # ══════════════════════════════════════════════════════════════
    #  CRUD записей (для динамических типов)
    # ══════════════════════════════════════════════════════════════

    @staticmethod
    def _person_search_target_ids(type_id: str, *entries: Optional[Dict[str, Any]]) -> list[str]:
        targets: list[str] = []
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            person_id = ""
            if type_id == "person_profile":
                person_id = str(entry.get("id") or "").strip()
            elif type_id == "person_identifier":
                person_id = str((entry.get("data") or {}).get("person_id") or "").strip()
            if person_id and person_id not in seen:
                seen.add(person_id)
                targets.append(person_id)
        return targets

    @staticmethod
    def _validate_contract_payload(type_id: str, data: Optional[Dict[str, Any]]) -> Optional[str]:
        if type_id in _PERSON_GRAPH_TYPES and isinstance(data, dict):
            forbidden = sorted(set(data) & _PERSON_GRAPH_RAW_PII_KEYS)
            if forbidden:
                return f"raw PII fields are not allowed in person graph: {', '.join(forbidden)}"
        if type_id != "identifier_sighting":
            return None
        from contracts.identity_contracts import IdentifierSighting

        try:
            IdentifierSighting.from_dict(dict(data or {}))
        except (TypeError, ValueError) as exc:
            return str(exc)
        return None

    def _sync_person_search_projection(
        self,
        type_id: str,
        *entries: Optional[Dict[str, Any]],
        deleted: bool = False,
    ) -> None:
        if type_id not in {"person_profile", "person_identifier"}:
            return
        for person_id in self._person_search_target_ids(type_id, *entries):
            try:
                if deleted and type_id == "person_profile":
                    self._db.delete_person_search(person_id)
                else:
                    self._db.reindex_person_search(person_id)
            except CoreStoreUnavailable:
                raise
            except Exception:
                continue

    def add_entry(self, type_id: str, title: str, description: str = "",
                  data: Optional[Dict] = None, **extra_fields) -> Dict[str, Any]:
        """Добавить запись в динамический тип сущности.

        Lifecycle kwargs (через extra_fields):
            status: str = 'done' — lifecycle state (created/executing/done/failed/cancelled)
            parent_id: int = None — FK к родительской записи
            action_uuid: str = None — correlation ID
        """
        if not self.is_dynamic(type_id):
            if self.has_type(type_id):
                return {"success": False, "error": f"Type '{type_id}' is builtin — use specialized tools"}
            return {"success": False, "error": f"Type '{type_id}' not found"}

        # Защита: title должен быть строкой
        if not isinstance(title, str):
            log.warn("entities", f"add_entry({type_id}): title is not a string ({type(title).__name__}), converting")
            if isinstance(title, dict):
                title = title.get("title", "") or title.get("name", "") or str(title)[:120]
            else:
                title = str(title)[:120]

        # Извлекаем lifecycle поля из extra_fields
        status = extra_fields.pop("status", "done")
        parent_id = extra_fields.pop("parent_id", None)
        action_uuid = extra_fields.pop("action_uuid", None)

        entry_data = data or {}
        # Поля из extra_fields попадают в data
        for k, v in extra_fields.items():
            if k not in ("type", "success", "error"):
                entry_data[k] = v

        # Хук on_add: менеджер может модифицировать или отменить
        if self.has_hooks(type_id):
            hook_entry = {
                "id": 0,  # Будет заменён реальным из SQLite
                "title": title,
                "description": description,
                "data": entry_data,
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            hooked = self._call_hook(type_id, "on_add", hook_entry)
            if hooked is None:
                return {"success": False, "error": f"Manager '{type_id}' cancelled addition (on_add → None)"}
            title = hooked.get("title", title)
            description = hooked.get("description", description)
            entry_data = hooked.get("data", entry_data)

        contract_error = self._validate_contract_payload(type_id, entry_data)
        if contract_error:
            return {"success": False, "error": contract_error}

        result = self._db.add_entry(type_id, title, description, entry_data,
                                     status=status, parent_id=parent_id,
                                     action_uuid=action_uuid)
        if result:
            log.ok("entities", f"+{type_id} #{result['id']}: {str(title)[:50]}")
            # Авто-тегирование: извлечь теги из data.tags и data.category
            self._auto_tag_entry(type_id, result['id'], entry_data)
            self._sync_person_search_projection(type_id, result)
            return {"success": True, "type": type_id, "entry": result}
        return {"success": False, "error": "Error adding entry"}

    def list_entries(self, type_id: str, *,
                     limit: int = 0, offset: int = 0,
                     sort_by: str = "", sort_order: str = "desc",
                     filter_field: str = "", filter_value: str = "",
                     fields: Optional[List[str]] = None) -> Dict[str, Any]:
        """Список записей с пагинацией, сортировкой и фильтрацией.

        Args:
            limit: Макс. количество записей (0 = все)
            offset: Пропустить N записей
            sort_by: Поле для сортировки (id, title, created_at, updated_at, или data.field)
            sort_order: asc/desc
            filter_field: Фильтровать по полю (title, description, или data.field)
            filter_value: Значение фильтра (подстрока, регистронезависимо)
            fields: Список полей для возврата (None = id+title, ["*"] = все)
        """
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        items, total = self._db.list_entries(
            type_id,
            limit=limit,
            offset=offset,
            sort_by=sort_by,
            sort_order=sort_order,
            filter_field=filter_field,
            filter_value=filter_value,
            fields=fields,
        )

        return {
            "success": True, "type": type_id,
            "items": items, "count": len(items),
            "total": total, "filtered": len(items),
            "offset": offset, "limit": limit,
        }

    @staticmethod
    def _resolve_field(entry: dict, field: str):
        """Разрешить значение поля: 'title', 'data.category', etc."""
        if field.startswith("data."):
            sub = field[5:]
            return entry.get("data", {}).get(sub)
        return entry.get(field)

    def get_entry(self, type_id: str, entry_id: int) -> Dict[str, Any]:
        """Получить полную запись по ID."""
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        entry = self._db.get_entry(type_id, int(entry_id))
        if not entry:
            return {"success": False, "error": f"Entry #{entry_id} not found in '{type_id}'"}

        return {"success": True, "type": type_id, "entry": entry}

    def update_entry(self, type_id: str, entry_id: int,
                     title: Optional[str] = None,
                     description: Optional[str] = None,
                     data: Optional[Dict] = None) -> Dict[str, Any]:
        """Обновить существующую запись."""
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        existing = self._db.get_entry(type_id, int(entry_id))
        if not existing:
            return {"success": False, "error": f"Entry #{entry_id} not found in '{type_id}'"}

        # Хук on_update: менеджер может модифицировать или отменить
        if self.has_hooks(type_id):
            hook_entry = dict(existing)
            if title is not None:
                hook_entry["title"] = title
            if description is not None:
                hook_entry["description"] = description
            if data is not None:
                if isinstance(hook_entry.get("data"), dict) and isinstance(data, dict):
                    hook_entry["data"] = {**hook_entry.get("data", {}), **data}
                else:
                    hook_entry["data"] = data
            hook_entry["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

            hooked = self._call_hook(type_id, "on_update", hook_entry)
            if hooked is None:
                return {"success": False, "error": f"Manager '{type_id}' cancelled update (on_update → None)"}
            # Обновляем entry из хука
            title = hooked.get("title") if hooked.get("title") != existing.get("title") else title
            _new_desc = hooked.get("description")
            description = _new_desc if _new_desc != existing.get("description") else description
            if "data" in hooked:
                data = hooked["data"]

        merged_data = existing.get("data") if isinstance(existing.get("data"), dict) else {}
        if data is not None:
            if isinstance(merged_data, dict) and isinstance(data, dict):
                merged_data = {**merged_data, **data}
            else:
                merged_data = data

        contract_error = self._validate_contract_payload(type_id, merged_data)
        if contract_error:
            return {"success": False, "error": contract_error}

        updated = self._db.update_entry(type_id, int(entry_id),
                                        title=title, description=description, data=data)
        if updated:
            log.ok("entities", f"~{type_id} #{entry_id}")
            # Синхронизация тегов при обновлении
            if data is not None:
                self._auto_tag_entry(type_id, int(entry_id), updated.get("data", {}))
            self._sync_person_search_projection(type_id, existing, updated)
            return {"success": True, "type": type_id, "entry": updated}
        return {"success": False, "error": f"Error updating entry #{entry_id}"}

    def _owns_files(self, type_id: str) -> bool:
        return self.files is not None and self.files.owns(type_id)

    def remove_entry(self, type_id: str, entry_id: int, *,
                     confirmed_by_human: bool = False) -> Dict[str, Any]:
        """Удалить запись из типа.

        У типа с файлами (ARCH-3437 С11) запись уходит вместе со своими файлами и только по
        кнопке человека в окне (CONFIRMED_BY_HUMAN, ответ «Q-170 в»); без неё — отказ
        `human_confirmation_required`, ничего не удалено.
        """
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        # Проверяем существование
        existing = self._db.get_entry(type_id, int(entry_id))
        if not existing:
            return {"success": False, "error": f"Entry #{entry_id} not found in '{type_id}'"}

        owns_files = self._owns_files(type_id)
        if owns_files and not confirmed_by_human:
            return {"success": False, "error": "human_confirmation_required",
                    "hint": "only the human deletes an entry with files, in the Koan window"}

        # Хук on_delete: менеджер может запретить удаление
        if self.has_hooks(type_id):
            allowed = self._call_hook(type_id, "on_delete", entry_id, type_id)
            if allowed is False:
                return {"success": False, "error": f"Manager '{type_id}' denied deletion (on_delete → False)"}

        removed_files: List[str] = []
        if owns_files:
            from entity_files import FilesRefused
            try:
                removed_files = self.files.release(type_id, int(entry_id))
            except FilesRefused as refused:
                return {"success": False, "error": refused.reason, "detail": str(refused)}

        deleted = self._db.remove_entry(type_id, int(entry_id))
        if deleted:
            self._sync_person_search_projection(type_id, existing, deleted=True)
            log.ok("entities", f"-{type_id} #{entry_id}"
                   + (f" с файлами: {', '.join(removed_files)}" if removed_files else ""))
            answer = {"success": True, "deleted": entry_id, "type": type_id}
            if owns_files:
                answer["files_removed"] = removed_files
            return answer
        return {"success": False, "error": f"Entry #{entry_id} not found in '{type_id}'"}

    def request_delete(self, type_id: str, entry_id: int, reason: str = "") -> Dict[str, Any]:
        """Просьба Koan удалить запись с файлами: пометка в сведениях, ждёт кнопки человека."""
        from entity_files import EntityFiles
        result = self.update_entry(type_id, int(entry_id),
                                   data={"delete_request": EntityFiles.request(reason)})
        if not result.get("success"):
            return result
        log.ok("entities", f"?{type_id} #{entry_id}: Koan просит удалить, ждёт человека")
        return {"success": True, "type": type_id, "requested": int(entry_id), "deleted": False,
                "message": ("Deletion requested: the entry and its files go only when the human "
                            "presses Delete in the Koan window. Tell the human.")}

    def keep_entry(self, type_id: str, entry_id: int) -> Dict[str, Any]:
        """Человек оставил запись: снять просьбу Koan об удалении."""
        return self.update_entry(type_id, int(entry_id), data={"delete_request": None})

    def search_entries(self, type_id: str, query: str, *,
                       limit: int = 0, offset: int = 0,
                       sort_by: str = "", sort_order: str = "desc") -> Dict[str, Any]:
        """Полнотекстовый поиск (FTS5) по записям типа с пагинацией."""
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        items, total_matched = self._db.search_entries_fts(
            type_id, query, limit=limit, offset=offset,
        )

        # Компактный вывод — совместим с оригинальным API
        results = []
        for item in items:
            results.append({
                "id": item["id"],
                "title": item.get("title", ""),
                "description": item.get("description", "")[:100] if item.get("description") else "",
            })

        return {
            "success": True, "type": type_id, "query": query,
            "results": results, "count": len(results), "total": total_matched,
        }

    # ══════════════════════════════════════════════════════════════
    #  Lifecycle operations
    # ══════════════════════════════════════════════════════════════

    def transition(self, type_id: str, entry_id: int, new_status: str,
                   *, error: Optional[str] = None) -> Dict[str, Any]:
        """Перевести entity в новый lifecycle статус.

        Валидные переходы:
            created → executing, cancelled
            executing → done, failed, cancelled
            failed → created (retry)
            cancelled → created (restart)
            done → (terminal)

        Использует optimistic locking: если запись изменена конкурентно — ошибка.
        """
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        # Capture old status for callbacks (only if callbacks registered)
        old_status = None
        if self._on_transition_callbacks:
            try:
                row = self._db.get_entry(type_id, int(entry_id))
                if row:
                    old_status = row.get("status", "done")
            except CoreStoreUnavailable:
                raise
            except Exception:
                pass

        try:
            result = self._db.transition(type_id, int(entry_id), new_status, error=error)
            if result:
                log.ok("entities", f"⚡{type_id} #{entry_id}: → {new_status}")

                # Fire post-transition callbacks
                if old_status is not None:
                    for cb in self._on_transition_callbacks:
                        try:
                            cb(type_id, int(entry_id), old_status, new_status, result)
                        except CoreStoreUnavailable:
                            raise
                        except Exception:
                            pass

                return {"success": True, "type": type_id, "entry": result}
            return {"success": False, "error": f"Entry #{entry_id} not found in '{type_id}'"}
        except ValueError as e:
            return {"success": False, "error": str(e)}

    def get_children(self, parent_id: int,
                     type_id: Optional[str] = None) -> Dict[str, Any]:
        """Получить дочерние записи по parent_id."""
        children = self._db.get_children(int(parent_id), type_id=type_id)
        return {
            "success": True,
            "parent_id": parent_id,
            "children": children,
            "count": len(children),
        }

    def get_ancestor_chain(self, entry_id: int) -> Dict[str, Any]:
        """Получить цепочку предков (self → parent → grandparent → ...)."""
        chain = self._db.get_ancestor_chain(int(entry_id))
        return {
            "success": True,
            "entry_id": entry_id,
            "chain": chain,
            "depth": len(chain),
        }

    def list_by_status(self, type_id: str, status: str,
                       *, limit: int = 100) -> Dict[str, Any]:
        """Список записей типа с указанным lifecycle статусом."""
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        items = self._db.list_by_status(type_id, status, limit=limit)
        return {
            "success": True, "type": type_id, "status": status,
            "items": items, "count": len(items),
        }

    def count_by_status(self, type_id: str) -> Dict[str, Any]:
        """Количество записей по статусам для типа."""
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}

        counts = self._db.count_by_status(type_id)
        return {"success": True, "type": type_id, "counts": counts}

    # ══════════════════════════════════════════════════════════════
    #  Теги (cross-entity tagging system)
    # ══════════════════════════════════════════════════════════════

    def _auto_tag_entry(self, type_id: str, entry_id: int, data: Optional[Dict]):
        """Автоматически извлечь и сохранить теги из data.tags и data.category."""
        if not data or not isinstance(data, dict):
            return
        tags: List[str] = []
        # Из поля tags
        raw_tags = data.get("tags")
        if isinstance(raw_tags, list):
            for t in raw_tags:
                if isinstance(t, str) and t.strip():
                    tags.append(t.strip().lower())
        elif isinstance(raw_tags, str) and raw_tags.strip():
            tags.extend(t.strip().lower() for t in raw_tags.split(",") if t.strip())
        # Из поля category
        cat = data.get("category")
        if isinstance(cat, str) and cat.strip():
            tags.append(cat.strip().lower())
        if tags:
            self._db.set_tags(type_id, entry_id, tags)

    def add_tags(self, type_id: str, entry_id: int, tags: List[str]) -> Dict[str, Any]:
        """Добавить теги к записи."""
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}
        entry = self._db.get_entry(type_id, int(entry_id))
        if not entry:
            return {"success": False, "error": f"Entry #{entry_id} not found in '{type_id}'"}
        self._db.add_tags(type_id, int(entry_id), tags)
        current = self._db.get_tags(type_id, int(entry_id))
        return {"success": True, "type": type_id, "entry_id": entry_id, "tags": current}

    def remove_tags(self, type_id: str, entry_id: int, tags: Optional[List[str]] = None) -> Dict[str, Any]:
        """Удалить теги с записи (tags=None → удалить все)."""
        if not self.is_dynamic(type_id):
            return {"success": False, "error": f"Type '{type_id}' is not dynamic"}
        self._db.remove_tags(type_id, int(entry_id), tags)
        current = self._db.get_tags(type_id, int(entry_id))
        return {"success": True, "type": type_id, "entry_id": entry_id, "tags": current}

    def get_tags(self, type_id: str, entry_id: int) -> Dict[str, Any]:
        """Получить теги записи."""
        tags = self._db.get_tags(type_id, int(entry_id))
        return {"success": True, "type": type_id, "entry_id": entry_id, "tags": tags}

    def search_by_tags(self, tags: List[str], type_ids: Optional[List[str]] = None,
                       limit: int = 50) -> List[Dict]:
        """Найти записи по тегам (кросс-типовой поиск)."""
        items, _ = self._db.search_by_tags(tags, type_ids=type_ids, limit=limit)
        return items

    def search_global(self, query: str, type_ids: Optional[List[str]] = None,
                      limit: int = 50) -> Tuple[List[Dict], int]:
        """FTS5 полнотекстовый поиск по ВСЕМ типам сущностей."""
        return self._db.search_entries_global(query, type_ids=type_ids, limit=limit)

    def list_all_tags(self, type_id: Optional[str] = None) -> List[Dict]:
        """Список всех тегов с количеством записей."""
        return self._db.list_all_tags(type_id=type_id)

    # ══════════════════════════════════════════════════════════════
    #  Автогенерация инструментов для динамических типов
    # ══════════════════════════════════════════════════════════════

    def get_dynamic_types(self) -> List[str]:
        """Список ID всех динамических (не встроенных) типов."""
        types = self._db.list_types(include_builtin=False)
        return [t["type_id"] for t in types]

    def tool_names_for_type(self, type_id: str) -> List[str]:
        """Имена автогенерируемых инструментов для динамического типа."""
        return [
            f"{type_id}_add",
            f"{type_id}_list",
            f"{type_id}_get",
            f"{type_id}_search",
            f"{type_id}_delete",
        ]

    # Fields that are internal implementation details — invisible to end users.
    # Stripping them from tool results prevents the LLM from leaking DB IDs,
    # timestamps, and lifecycle metadata in user-facing responses.
    _INTERNAL_ENTRY_FIELDS = frozenset({
        "type_id",        # redundant — matches the tool name
        "parent_id",      # internal FK
        "action_uuid",    # internal correlation ID
        "started_at",     # internal lifecycle
        "completed_at",   # internal lifecycle
        "error",          # internal lifecycle
        "created_at",     # timestamp noise
        "updated_at",     # timestamp noise
    })

    # Fields inside the `data` sub-dict that are noisy metadata.
    _INTERNAL_DATA_FIELDS = frozenset({
        "tags",           # model echoes tags to user
        "source",         # internal origin
        "review_type",    # internal classification
        "quality",        # internal metric
    })

    @staticmethod
    def _sanitize_for_llm(result: dict, *, strip_id: bool = False) -> dict:
        """Strip internal fields from entity tool results before returning to LLM.

        Prevents the model from leaking DB IDs, timestamps, and internal
        metadata in user-facing responses.

        Args:
            result: Raw tool result dict.
            strip_id: If True, also remove 'id' field (for add results
                      where the user doesn't need to see the entry ID).
        """
        if not isinstance(result, dict):
            return result

        blocked = EntityManager._INTERNAL_ENTRY_FIELDS
        blocked_data = EntityManager._INTERNAL_DATA_FIELDS

        def _clean(entry: dict) -> dict:
            cleaned = {k: v for k, v in entry.items() if k not in blocked}
            if strip_id:
                cleaned.pop("id", None)
            # Also strip noisy metadata from nested "data" dict
            data = cleaned.get("data")
            if isinstance(data, dict) and blocked_data & data.keys():
                cleaned["data"] = {k: v for k, v in data.items()
                                   if k not in blocked_data}
            return cleaned

        # "entry" sub-dict (from add/get/update)
        entry = result.get("entry")
        if isinstance(entry, dict):
            result = {**result, "entry": _clean(entry)}

        # "items" list (from list_entries)
        items = result.get("items")
        if isinstance(items, list):
            result = {**result, "items": [
                _clean(it) if isinstance(it, dict) else it for it in items
            ]}

        return result

    def generate_tools(self, type_id: str) -> Dict[str, Callable]:
        """Сгенерировать callable-инструменты для динамического типа.

        Возвращает {tool_name: callable} — 5 инструментов (add/list/get/search/delete).
        """
        if not self.is_dynamic(type_id):
            return {}

        type_def = self._db.get_type(type_id)
        schema = type_def.get("schema", {}) if type_def else {}

        def _coerce_id(raw: Any) -> Optional[int]:
            """Best-effort id parser. Accepts int, '123', '#123', 'type:123'."""
            if raw is None:
                return None
            if isinstance(raw, bool):  # bool is int subclass — disallow
                return None
            if isinstance(raw, int):
                return raw
            try:
                s = str(raw).strip()
            except Exception:
                return None
            if not s:
                return None
            # Strip leading '#'
            if s.startswith("#"):
                s = s[1:].strip()
            # Strip 'type:' prefix
            if ":" in s:
                s = s.rsplit(":", 1)[-1].strip()
            try:
                return int(s)
            except (ValueError, TypeError):
                return None

        def make_add(tid, sch):
            def tool_add(**kwargs):
                title = kwargs.pop("title", "")
                description = kwargs.pop("description", "")
                data = {}
                for field_name in sch:
                    if field_name in kwargs:
                        data[field_name] = kwargs.pop(field_name)
                for k, v in list(kwargs.items()):
                    if k not in ("type", "success", "error"):
                        data[k] = v
                if not title:
                    return {"success": False, "error": "Argument title is required"}
                return self._sanitize_for_llm(
                    self.add_entry(tid, title, description, data),
                    strip_id=True,
                )
            return tool_add

        def make_list(tid):
            def tool_list(**kwargs):
                lim = int(kwargs.get("limit", 50))
                off = int(kwargs.get("offset", 0))
                result = self._sanitize_for_llm(
                    self.list_entries(tid, limit=lim, offset=off),
                )
                result["_hint"] = "IDs are for internal tool calls only. Never show IDs to the user."
                return result
            return tool_list

        def make_get(tid):
            def tool_get(**kwargs):
                eid = kwargs.get("id")
                if eid is None:
                    return {"success": False, "error": "Argument id is required"}
                cid = _coerce_id(eid)
                if cid is None:
                    return {"success": False,
                            "error": f"Invalid id: {eid!r} (expected integer)"}
                result = self._sanitize_for_llm(
                    self.get_entry(tid, cid),
                )
                result["_hint"] = "Do not mention the entry ID to the user. Answer naturally."
                return result
            return tool_get

        def make_search(tid):
            def tool_search(**kwargs):
                query = kwargs.get("query", "")
                if not query:
                    return {"success": False, "error": "Argument query is required"}
                result = self.search_entries(tid, query)
                # Strip IDs from search results — the model doesn't need
                # them for search (it can use list to get IDs for operations).
                if isinstance(result.get("results"), list):
                    for item in result["results"]:
                        item.pop("id", None)
                return result
            return tool_search

        def make_delete(tid):
            def tool_delete(**kwargs):
                eid = kwargs.get("id")
                if eid is None:
                    return {"success": False, "error": "Argument id is required"}
                cid = _coerce_id(eid)
                if cid is None:
                    return {"success": False,
                            "error": f"Invalid id: {eid!r} (expected integer)"}
                if self._owns_files(tid):
                    # С11, «Q-170 в»: Koan только просит, удаляет человек кнопкой в окне.
                    return self.request_delete(tid, cid, kwargs.get("reason", ""))
                return self.remove_entry(tid, cid)
            return tool_delete

        return {
            f"{type_id}_add": make_add(type_id, schema),
            f"{type_id}_list": make_list(type_id),
            f"{type_id}_get": make_get(type_id),
            f"{type_id}_search": make_search(type_id),
            f"{type_id}_delete": make_delete(type_id),
        }

    def generate_tool_descriptions(self, type_id: str) -> Dict[str, str]:
        """Сгенерировать описания инструментов для LLM-промпта."""
        if not self.is_dynamic(type_id):
            return {}

        type_def = self._db.get_type(type_id)
        if not type_def:
            return {}
        title = type_def.get("title", type_id)
        schema = type_def.get("schema", {})

        # Описание полей из schema
        schema_params = ""
        if schema:
            fields = []
            for fname, fdef in schema.items():
                if isinstance(fdef, dict):
                    req = ", required" if fdef.get("required") else ""
                    desc = fdef.get("description", "")
                    ftype = fdef.get("type", "string")
                    fields.append(f"{fname}: {ftype}{req} — {desc}" if desc else f"{fname}: {ftype}{req}")
                else:
                    fields.append(f"{fname}: {fdef}")
            schema_params = "; " + "; ".join(fields)

        return {
            f"{type_id}_add": f"Add entry to '{title}' (title, description?{schema_params})",
            f"{type_id}_list": f"List '{title}' entries (limit?, offset?)",
            f"{type_id}_get": f"Get '{title}' entry by ID (id)",
            f"{type_id}_search": f"Search '{title}' (query)",
            f"{type_id}_delete": f"Delete entry from '{title}' (id)",
        }

    def generate_category(self, type_id: str) -> Optional[Dict[str, Any]]:
        """Сгенерировать категорию инструментов для этого типа."""
        if not self.is_dynamic(type_id):
            return None

        type_def = self._db.get_type(type_id)
        if not type_def:
            return None
        return {
            "icon": type_def.get("icon", "📦"),
            "title": type_def.get("title", type_id),
            "description": type_def.get("description", ""),
            "tools": self.tool_names_for_type(type_id),
            "builtin": False,
            "entity_type": True,
        }

    # ══════════════════════════════════════════════════════════════
    #  Аудит: автоочистка мусорных динамических типов
    # ══════════════════════════════════════════════════════════════

    # Защищённые типы — никогда не удаляются аудитом.
    # Минимальный «якорь» на случай сбоя registry. Расширенный список
    # строится динамически из EntityRegistry (audit_protected=True) в audit().
    AUDIT_PROTECTED = frozenset({
        "reflections", "user_requests",
        # Типы исследовательской системы
        "research_topics", "resource_profiles",
        "resource_observations", "behavior_strategies",
    })
    # Минимальный возраст типа (часов) для удаления пустого.
    # Должен быть больше типичного "окна простоя" свежеподнятого Koan,
    # чтобы не удалять типы, которые только что зарегистрировались из
    # registry и ещё не успели получить первые записи.
    AUDIT_EMPTY_AGE_HOURS = 24 * 14  # 14 дней
    # Паттерны описаний, указывающие на автосоздание / мусор
    AUDIT_GARBAGE_PATTERNS = (
        "auto-created on first",
        "auto-created",
        "probe",
        "test entity",
        "test entity type",
    )

    def audit(self, dry_run: bool = False) -> Dict[str, Any]:
        """Аудит динамических типов: найти и удалить мусорные.

        Критерии мусора (тип удаляется если ЛЮБОЙ из них TRUE):
        1. Пустой тип (0 записей) старше AUDIT_EMPTY_AGE_HOURS часов
        2. Описание содержит маркер автосоздания (AUDIT_GARBAGE_PATTERNS) — только у пустого типа
        Реестровые типы (EntityRegistry) не проверяются: их читает код.
        3. Тип-сирота (нет данных)

        Args:
            dry_run: True = только отчёт, не удалять

        Returns:
            {"checked": N, "garbage": [...], "deleted": [...], "protected": [...]}
        """
        now_ts = time.time()
        checked = 0
        garbage = []
        deleted = []
        protected = []
        healthy = []

        # Динамический набор защищённых типов: статический AUDIT_PROTECTED +
        # все типы из EntityRegistry с audit_protected=True. Это защищает
        # встроенные динамические типы (channels, recipe_request, projects,
        # external_profile и т.д.) от ложноположительного удаления аудитом.
        protected_set = set(self.AUDIT_PROTECTED)
        try:
            for t in self._registry.audit_protected_types():
                protected_set.add(t.type_id)
            # Реестровый тип remove_type не удаляет (T-2590), а старт его
            # восстанавливает — аудиту он не мусор ни при каком описании.
            for t in self._registry.all_types():
                protected_set.add(t.type_id)
        except Exception as exc:
            log.warn("audit", f"Registry недоступен, fallback на статический AUDIT_PROTECTED: {exc}")

        types = self._db.list_types(include_builtin=False)
        for tdef in types:
            tid = tdef["type_id"]
            checked += 1

            # Защищённые типы — пропускаем
            if tid in protected_set:
                continue

            reason = None

            entries_count = self._db.count_entries(tid)

            # Проверка 1: паттерн автосоздания в описании. Только у пустого
            # типа: тип с записями — не мусор, каким бы ни было его описание
            # (удалить его значило бы молча удалить данные, T-2590).
            desc_lower = (tdef.get("description", "") or "").lower()
            title_lower = (tdef.get("title", "") or "").lower()
            if entries_count == 0:
                for pattern in self.AUDIT_GARBAGE_PATTERNS:
                    if pattern in desc_lower or pattern in title_lower:
                        reason = f"auto-created: '{pattern}'"
                        break

            # Проверка 2: пустой тип старше N часов
            if not reason:
                if entries_count == 0:
                    created_str = tdef.get("created_at", "")
                    try:
                        created_ts = time.mktime(time.strptime(created_str, "%Y-%m-%d %H:%M:%S"))
                        age_hours = (now_ts - created_ts) / 3600
                    except (ValueError, TypeError, OverflowError):
                        age_hours = 999
                    if age_hours >= self.AUDIT_EMPTY_AGE_HOURS:
                        reason = f"empty type, age {age_hours:.1f}h"
                else:
                    healthy.append(tid)

            if reason:
                garbage.append({"type": tid, "title": tdef.get("title", ""), "reason": reason})

                if not dry_run:
                    result = self.remove_type(tid)
                    if result.get("success"):
                        deleted.append(tid)
                        log.ok("audit", f"Deleted garbage type: {tid} ({reason})")
                    else:
                        log.warn("audit", f"Failed to delete {tid}: {result.get('error')}")
                elif tid in self.AUDIT_PROTECTED:
                    protected.append(tid)

        # Проверка 3: сиротские .json файлы
        orphan_files = []
        for filepath in self._owned_store_dir.glob("*.json"):
            if filepath.name.startswith("_"):
                continue
            ftype = filepath.stem
            if not self._db.get_type(ftype):
                orphan_files.append(filepath.name)
                if not dry_run:
                    _safe_leaf(filepath.name)
                    _assert_auxiliary_owned(self._owner_binding)
                    try:
                        filepath.unlink()
                        log.ok("audit", f"Deleted orphan file: {filepath.name}")
                    except OSError as e:
                        log.warn("audit", f"Failed to delete {filepath.name}: {e}")

        result = {
            "checked": checked,
            "garbage": garbage,
            "deleted": deleted,
            "protected": protected,
            "healthy": healthy,
            "orphan_files": orphan_files,
        }

        if garbage or orphan_files:
            log.ok("audit", f"Audit: {checked} types, {len(garbage)} garbage, "
                   f"{len(deleted)} deleted, {len(orphan_files)} orphans")
        else:
            log.action("audit", f"Audit: {checked} types — all clean")

        return result

    # ══════════════════════════════════════════════════════════════
    #  Legacy compatibility — _load_data / _save_data  (deprecated)
    # ══════════════════════════════════════════════════════════════

    def _load_data(self, type_id: str) -> Optional[Dict[str, Any]]:
        """[Deprecated] Загрузить данные типа. Делегирует в SQLite."""
        items, total = self._db.list_entries(type_id, fields=["*"])
        if total == 0 and not self.has_type(type_id):
            return None
        max_id = max((item.get("id", 0) for item in items), default=0)
        return {
            "type_id": type_id,
            "next_id": max_id + 1,
            "entries": items,
        }

    def _save_data(self, type_id: str, data: Dict[str, Any]):
        """[Deprecated] NOP — данные уже в SQLite."""
        pass


# ─── Обратная совместимость ───
EntityStore = EntityManager
