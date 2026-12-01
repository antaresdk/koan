"""
Koan External Entity Manager Loader

Загрузка внешних менеджеров сущностей из _managers/:
  Каждый .py файл = менеджер одного типа сущности.
  Менеджер определяет тип, схему, кастомные инструменты и хуки.
  Стандартные 5 CRUD-инструментов генерируются автоматически (EntityManager).
  Кастомные инструменты добавляются поверх CRUD.
  Хуки (on_add, on_update, on_delete) модифицируют стандартное поведение.

Формат менеджера (.py):

    # Обязательные атрибуты
    ENTITY_TYPE = "bookmarks"                  # уникальный snake_case ID
    ENTITY_TITLE = "Закладки"                  # отображаоане имя
    ENTITY_DESCRIPTION = "Описание менеджера"  # для LLM и UI
    ENTITY_ICON = "🔖"                         # emoji

    # Опциональные
    ENTITY_SCHEMA = {                          # схема полей
        "url":  {"type": "string", "required": True, "description": "URL ресурса"},
        "tags": {"type": "list", "description": "Теги"},
    }

    # Кастомные инструменты (в дополнение к стандартным 5 CRUD)
    TOOLS = {
        "bookmarks_import": {
            "description": "Импорт закладок из HTML",
            "args": {"path": "Путь к файлу"},
        },
    }

    # Хуки жизненного цикла (все опциональные):
    def on_add(entry, koan=None):
        '''Перед добавлением. Вернуть entry (модифицированный) или None (отмена).'''
        return entry

    def on_update(entry, koan=None):
        '''Перед обновлением. Вернуть entry или None.'''
        return entry

    def on_delete(entry_id, type_id, koan=None):
        '''Перед удалением. Вернуть True (разрешить) или False (отмена).'''
        return True

    # Реализация кастомных инструментов:
    def bookmarks_import(koan=None, **kwargs):
        '''Каждый инструмент из TOOLS должен иметь одноимённую функцию.'''
        return {"success": True, "result": "..."}

Файлы с _ в начале (_example.py) игнорируются.
"""

import importlib.util
import traceback
from pathlib import Path
from typing import Dict, Any, Optional, List

from logger import log


class ExternalManagerLoader:
    """Загрузчик внешних менеджеров сущностей.

    Двухуровневая архитектура:
      BASE     — неизменяемые менеджеры из koan/entities (в сборке build/entities, не exe)
      EXTENSION — наращиваемые менеджеры в managers_dir (Koan может редактировать;
                 в сборке это build/entities/created, ребилд его обнуляет)

    Порядок загрузки: base → extension (одноимённый ENTITY_TYPE — extension перекрывает base).
    Если extension ломается — автоматический откат на base-версию.
    """

    def __init__(self, managers_dir: str, workspace: str = None,
                 base_managers_dir: str = None):
        self.managers_dir = Path(managers_dir)
        self.managers_dir.mkdir(parents=True, exist_ok=True)
        self._workspace = Path(workspace) if workspace else None

        # ── BASE managers dir — папка сущностей, а не exe (ARCH-3437 С2, T-3440) ──
        # Из исходников koan/entities, в сборке build/entities (сборка обнуляет её).
        if base_managers_dir:
            self._base_dir = Path(base_managers_dir)
        else:
            from instruments_path import entities_dir
            self._base_dir = entities_dir()

        # type_id → {module, type_id, title, description, icon, schema, tools, hooks, path, layer}
        self._managers: Dict[str, Dict[str, Any]] = {}
        # type_id → base version (для fallback)
        self._base_managers: Dict[str, Dict[str, Any]] = {}

    # ═══════════════════════════════════════════════════════
    #  Сканирование и загрузка
    # ═══════════════════════════════════════════════════════

    def scan(self) -> int:
        """Сканировать base + extension — загрузить все .py файлы менеджеров.

        Порядок: base_managers/ → _managers/ (extension).
        Одноимённый ENTITY_TYPE в extension перекрывает base.
        Если extension ломается — fallback на base.

        Возвращает количество итоговых менеджеров.
        """
        loaded_base = 0
        loaded_ext = 0

        # ═══════ Фаза 1: BASE — неизменяемый слой ═══════
        if self._base_dir and self._base_dir.exists():
            for py_file in sorted(self._base_dir.glob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                try:
                    mgr = self._load_file(py_file)
                    if mgr:
                        mgr["layer"] = "base"
                        self._base_managers[mgr["type_id"]] = mgr
                        self._managers[mgr["type_id"]] = mgr
                        tools_count = len(mgr.get("tools", {}))
                        hooks_count = sum(1 for h in ("on_add", "on_update", "on_delete")
                                          if mgr["hooks"].get(h))
                        log.ok("managers", f"[base] Менеджер: {mgr['icon']} {mgr['type_id']} "
                               f"({py_file.name}, {tools_count} инструментов, {hooks_count} хуков)")
                        loaded_base += 1
                except Exception as e:
                    log.error("managers", f"[base] Ошибка загрузки {py_file.name}: {e}")

        # ═══════ Фаза 2: EXTENSION — наращиваемый слой ═══════
        if self.managers_dir.exists():
            for py_file in sorted(self.managers_dir.glob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                try:
                    mgr = self._load_file(py_file, layer="extension")
                    if mgr:
                        mgr["layer"] = "extension"
                        is_override = mgr["type_id"] in self._base_managers
                        self._managers[mgr["type_id"]] = mgr
                        tools_count = len(mgr.get("tools", {}))
                        hooks_count = sum(1 for h in ("on_add", "on_update", "on_delete")
                                          if mgr["hooks"].get(h))
                        label = "override" if is_override else "ext"
                        log.ok("managers", f"[{label}] Менеджер: {mgr['icon']} {mgr['type_id']} "
                               f"({py_file.name}, {tools_count} инструментов, {hooks_count} хуков)")
                        loaded_ext += 1
                except Exception as e:
                    # Fallback на base если extension сломан
                    stem = py_file.stem
                    safe_id = "".join(c if c.isalnum() or c == "_" else "_" for c in stem).lower().strip("_")
                    if safe_id in self._base_managers:
                        self._managers[safe_id] = self._base_managers[safe_id]
                        log.warn("managers", f"[fallback] {py_file.name} сломан → base-версия {safe_id}")
                    else:
                        log.error("managers", f"[ext] Ошибка загрузки {py_file.name}: {e}")

        total = len(self._managers)
        if total:
            ext_count = sum(1 for m in self._managers.values() if m.get("layer") == "extension")
            base_only = total - ext_count
            log.data("managers", "Итого",
                     f"{total} менеджеров ({base_only} base, {ext_count} extension)")
        return total

    def _load_file(self, path: Path, layer: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Загрузить один файл менеджера. Возвращает dict или None.

        Менеджер, созданный собранным Koan (`layer="extension"`), до исполнения проходит
        ту же проверку кода, что созданный плагин (ARCH-3437 С12, T-3449).
        """
        if layer == "extension":
            from tools.tool_access import created_code_violations
            violations = created_code_violations(path)
            if violations:
                log.warn("managers", f"{path.name}: не загружен — код обходит мост: "
                         + "; ".join(violations[:5]))
                return None
        module_name = f"koan_manager_{path.stem}"

        spec = importlib.util.spec_from_file_location(module_name, str(path))
        if not spec or not spec.loader:
            log.warn("managers", f"Не удалось создать spec для {path.name}")
            return None

        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as e:
            log.error("managers", f"Ошибка исполнения {path.name}: {e}\n{traceback.format_exc()}")
            return None

        # Обязательные атрибуты
        type_id = getattr(module, "ENTITY_TYPE", None)
        title = getattr(module, "ENTITY_TITLE", None)
        if not type_id or not isinstance(type_id, str):
            log.warn("managers", f"{path.name}: отсутствует ENTITY_TYPE")
            return None
        if not title:
            log.warn("managers", f"{path.name}: отсутствует ENTITY_TITLE")
            return None

        # Нормализация type_id
        safe_id = "".join(c if c.isalnum() or c == "_" else "_" for c in type_id).lower().strip("_")
        if not safe_id:
            log.warn("managers", f"{path.name}: невалидный ENTITY_TYPE='{type_id}'")
            return None

        description = getattr(module, "ENTITY_DESCRIPTION", "") or ""
        icon = getattr(module, "ENTITY_ICON", "📦") or "📦"
        schema = getattr(module, "ENTITY_SCHEMA", {}) or {}

        # Кастомные инструменты
        tools_spec = getattr(module, "TOOLS", {}) or {}
        tools = {}
        for tool_name, tool_meta in tools_spec.items():
            fn = getattr(module, tool_name, None)
            if not callable(fn):
                log.warn("managers", f"{path.name}: TOOLS['{tool_name}'] без одноимённой функции")
                continue
            tools[tool_name] = {
                "description": tool_meta.get("description", f"Инструмент {tool_name}"),
                "args": tool_meta.get("args", {}),
                "fn": fn,
            }

        # Хуки
        hooks = {
            "on_add": getattr(module, "on_add", None) if callable(getattr(module, "on_add", None)) else None,
            "on_update": getattr(module, "on_update", None) if callable(getattr(module, "on_update", None)) else None,
            "on_delete": getattr(module, "on_delete", None) if callable(getattr(module, "on_delete", None)) else None,
        }

        return {
            "type_id": safe_id,
            "title": title,
            "description": description,
            "icon": icon,
            "schema": schema,
            "tools": tools,
            "hooks": hooks,
            "module": module,
            "path": str(path),
            "filename": path.name,
        }

    # ═══════════════════════════════════════════════════════
    #  Регистрация в EntityManager
    # ═══════════════════════════════════════════════════════

    def register_types(self, entity_manager) -> List[str]:
        """Зарегистрировать все загруженные типы в EntityManager.

        Для каждого менеджера:
        - Создаёт тип (если не существует) или обновляет метаданные
        - Регистрирует хуки в EntityManager

        Возвращает список зарегистрированных type_id.
        """
        registered = []
        for type_id, mgr in self._managers.items():
            # Создаём или обновляем тип в EntityManager
            if not entity_manager.has_type(type_id):
                result = entity_manager.create_type(
                    type_id, mgr["title"], mgr["description"],
                    mgr["icon"], mgr["schema"]
                )
                if not result.get("success"):
                    log.warn("managers", f"Не удалось создать тип '{type_id}': {result.get('error')}")
                    continue
            else:
                # Обновляем метаданные если тип уже есть
                entity_manager.update_type(
                    type_id,
                    title=mgr["title"],
                    description=mgr["description"],
                    icon=mgr["icon"],
                    schema=mgr["schema"],
                )

            # Регистрируем хуки; хуку созданного менеджера — мост только к своему типу (С12)
            if any(mgr["hooks"].values()):
                entity_manager.register_hooks(type_id, self._scoped_hooks(type_id, mgr))

            registered.append(type_id)
            log.ok("managers", f"Тип '{type_id}' зарегистрирован через внешний менеджер")

        return registered

    # ═══════════════════════════════════════════════════════
    #  Кастомные инструменты
    # ═══════════════════════════════════════════════════════

    def get_custom_tools(self, type_id: str) -> Dict[str, callable]:  # type: ignore[valid-type]
        """Получить callables кастомных инструментов для типа.

        Инструмент созданного менеджера получает мост только к своему типу: без ключей
        и без личных типов людей (ARCH-3437 С12, T-3449).
        """
        mgr = self._managers.get(type_id)
        if not mgr:
            return {}
        access = self._access(type_id, mgr)
        if access is None:
            return {name: meta["fn"] for name, meta in mgr["tools"].items()}
        from tools.tool_access import scope_callable
        return {name: scope_callable(meta["fn"], access) for name, meta in mgr["tools"].items()}

    @staticmethod
    def _access(type_id: str, mgr: Dict[str, Any]):
        from tools.tool_access import manager_access
        return manager_access(type_id, mgr.get("layer") or "")

    def _scoped_hooks(self, type_id: str, mgr: Dict[str, Any]) -> Dict[str, Any]:
        access = self._access(type_id, mgr)
        if access is None:
            return mgr["hooks"]
        from tools.tool_access import scope_callable
        return {k: (scope_callable(fn, access) if fn else fn) for k, fn in mgr["hooks"].items()}

    def get_custom_tool_descriptions(self, type_id: str) -> Dict[str, str]:
        """Описания кастомных инструментов для LLM."""
        mgr = self._managers.get(type_id)
        if not mgr:
            return {}
        result = {}
        for name, meta in mgr["tools"].items():
            args_str = ""
            if meta["args"]:
                args_str = " (" + ", ".join(f"{k}: {v}" for k, v in meta["args"].items()) + ")"
            result[name] = f"{meta['description']}{args_str}"
        return result

    def get_all_custom_tools(self) -> Dict[str, callable]:  # type: ignore[valid-type]
        """Все кастомные инструменты всех менеджеров."""
        result = {}
        for type_id in self._managers:
            result.update(self.get_custom_tools(type_id))
        return result

    def get_all_custom_descriptions(self) -> Dict[str, str]:
        """Все описания кастомных инструментов."""
        result = {}
        for type_id in self._managers:
            result.update(self.get_custom_tool_descriptions(type_id))
        return result

    # ═══════════════════════════════════════════════════════
    #  Управление менеджерами
    # ═══════════════════════════════════════════════════════

    def get_managed_types(self) -> List[str]:
        """Типы, для которых есть внешний менеджер."""
        return list(self._managers.keys())

    def has_manager(self, type_id: str) -> bool:
        """Есть ли внешний менеджер для этого типа."""
        return type_id in self._managers

    def get_manager_info(self, type_id: str) -> Optional[Dict[str, Any]]:
        """Информация о менеджере (с указанием слоя)."""
        mgr = self._managers.get(type_id)
        if not mgr:
            return None
        has_base = type_id in self._base_managers
        return {
            "type_id": mgr["type_id"],
            "title": mgr["title"],
            "description": mgr["description"],
            "icon": mgr["icon"],
            "schema": mgr["schema"],
            "tools": list(mgr["tools"].keys()),
            "hooks": [h for h, fn in mgr["hooks"].items() if fn is not None],
            "filename": mgr["filename"],
            "path": mgr["path"],
            "layer": mgr.get("layer", "unknown"),
            "has_base": has_base,
            "base_path": self._base_managers[type_id]["path"] if has_base else None,
        }

    def list_managers(self) -> List[Dict[str, Any]]:
        """Список всех загруженных менеджеров."""
        return [self.get_manager_info(tid) for tid in self._managers]  # type: ignore[misc]

    def reload(self) -> int:
        """Перезагрузить все менеджеры (hot reload)."""
        self._managers.clear()
        self._base_managers.clear()
        return self.scan()

    def reload_one(self, type_id: str) -> bool:
        """Перезагрузить один менеджер по type_id. Fallback на base при ошибке."""
        mgr = self._managers.get(type_id)
        if not mgr:
            return False
        if mgr.get("layer") == "base":
            log.warn("managers", f"Base-менеджер {type_id} не подлежит перезагрузке")
            return False
        path = Path(mgr["path"])
        if not path.exists():
            # Extension удалён → fallback на base
            if type_id in self._base_managers:
                self._managers[type_id] = self._base_managers[type_id]
                log.warn("managers", f"[fallback] {type_id}: файл удалён → base")
                return True
            return False
        try:
            new_mgr = self._load_file(path, layer="extension")
            if new_mgr and new_mgr["type_id"] == type_id:
                new_mgr["layer"] = "extension"
                self._managers[type_id] = new_mgr
                log.ok("managers", f"Перезагружен менеджер: {type_id} (extension)")
                return True
        except Exception as e:
            # Fallback на base
            if type_id in self._base_managers:
                self._managers[type_id] = self._base_managers[type_id]
                log.warn("managers", f"[fallback] Перезагрузка {type_id} не удалась → base")
                return True
            log.error("managers", f"Ошибка перезагрузки {type_id}: {e}")
        return False

    # ═══════════════════════════════════════════════════════
    #  Управление слоями (base / extension)
    # ═══════════════════════════════════════════════════════

    def is_base(self, type_id: str) -> bool:
        """Является ли текущая версия менеджера base."""
        m = self._managers.get(type_id)
        return m is not None and m.get("layer") == "base"

    def has_base(self, type_id: str) -> bool:
        """Есть ли base-версия менеджера."""
        return type_id in self._base_managers

    def reset_to_base(self, type_id: str) -> Dict[str, Any]:
        """Сбросить extension-менеджер к base-версии.
        Удаляет файл расширения из _managers/ и восстанавливает base.
        """
        if type_id not in self._base_managers:
            return {"success": False, "error": f"Нет base-версии для '{type_id}'"}

        current = self._managers.get(type_id)
        deleted_files = []
        if current and current.get("layer") == "extension":
            ext_path = Path(current["path"])
            if ext_path.exists():
                ext_path.unlink()
                deleted_files.append(str(ext_path))

        self._managers[type_id] = self._base_managers[type_id]
        log.ok("managers", f"[reset] {type_id} → base-версия")
        return {
            "success": True,
            "type_id": type_id,
            "layer": "base",
            "deleted_files": deleted_files,
            "message": f"Менеджер '{type_id}' сброшен к base-версии.",
        }

    def list_layers(self) -> Dict[str, Dict[str, Any]]:
        """Информация о слоях всех менеджеров."""
        result = {}
        all_ids = set(list(self._managers.keys()) + list(self._base_managers.keys()))
        for type_id in sorted(all_ids):
            current = self._managers.get(type_id)
            result[type_id] = {
                "current_layer": current.get("layer") if current else None,
                "has_base": type_id in self._base_managers,
                "has_extension": current is not None and current.get("layer") == "extension",
            }
        return result

    # ═══════════════════════════════════════════════════════
    #  Создание менеджера (Koan создаёт .py файл)
    # ═══════════════════════════════════════════════════════

    MANAGER_TEMPLATE = '''\
"""
Внешний менеджер сущностей: {title}
Тип: {type_id} | Иконка: {icon}

{description}
"""

ENTITY_TYPE = "{type_id}"
ENTITY_TITLE = "{title}"
ENTITY_DESCRIPTION = """{description}"""
ENTITY_ICON = "{icon}"

ENTITY_SCHEMA = {schema_str}

# ─── Кастомные инструменты ───
# Добавьте свои инструменты здесь.
# Каждый ключ TOOLS должен иметь одноимённую функцию ниже.

TOOLS = {{
    # "{type_id}_example": {{
    #     "description": "Пример кастомного инструмента",
    #     "args": {{"arg1": "описание аргумента"}},
    # }},
}}


# ─── Хуки жизненного цикла ───

def on_add(entry, koan=None):
    """Вызывается перед добавлением записи.
    Вернуть entry (возможно модифицированный) или None для отмены."""
    return entry


def on_update(entry, koan=None):
    """Вызывается перед обновлением записи.
    Вернуть entry или None для отмены."""
    return entry


def on_delete(entry_id, type_id, koan=None):
    """Вызывается перед удалением записи.
    Вернуть True (разрешить) или False (отменить)."""
    return True


# ─── Реализация кастомных инструментов ───
# Раскомментируйте и реализуйте:

# def {type_id}_example(koan=None, **kwargs):
#     """Пример. koan — мост для вызова инструментов Koan."""
#     return {{"success": True, "result": "..."}}
'''

    def create_manager(self, type_id: str, title: str,
                       description: str = "", icon: str = "📦",
                       schema: Optional[Dict] = None) -> Dict[str, Any]:
        """Создать файл нового менеджера из шаблона.

        Возвращает {"success": True, "path": "...", "type_id": "..."} или ошибку.
        """
        safe_id = "".join(c if c.isalnum() or c == "_" else "_" for c in type_id).lower().strip("_")
        if not safe_id:
            return {"success": False, "error": "Невалидный type_id"}

        filepath = self.managers_dir / f"{safe_id}.py"
        if filepath.exists():
            return {"success": False, "error": f"Файл менеджера уже существует: {filepath.name}"}

        if safe_id in self._managers:
            return {"success": False, "error": f"Менеджер '{safe_id}' уже загружен"}

        # Форматируем schema для вставки в шаблон
        if schema:
            import json
            schema_str = json.dumps(schema, ensure_ascii=False, indent=4)
        else:
            schema_str = "{}"

        content = self.MANAGER_TEMPLATE.format(
            type_id=safe_id,
            title=title,
            description=description or f"Менеджер сущностей «{title}»",
            icon=icon,
            schema_str=schema_str,
        )

        try:
            filepath.write_text(content, encoding="utf-8")
        except OSError as e:
            return {"success": False, "error": f"Не удалось создать файл: {e}"}

        log.ok("managers", f"Создан менеджер: {filepath.name}")

        # Загружаем созданный менеджер
        mgr = self._load_file(filepath, layer="extension")
        if mgr:
            mgr["layer"] = "extension"
            self._managers[safe_id] = mgr

        return {
            "success": True,
            "type_id": safe_id,
            "path": str(filepath),
            "filename": filepath.name,
            "message": (
                f"Менеджер '{title}' создан: {filepath.name}. "
                f"Стандартные CRUD-инструменты уже работают. "
                f"Отредактируй файл для добавления кастомных инструментов и хуков."
            ),
        }

    def remove_manager(self, type_id: str) -> Dict[str, Any]:
        """Удалить файл менеджера. Тип сущности и данные сохраняются."""
        mgr = self._managers.get(type_id)
        if not mgr:
            return {"success": False, "error": f"Менеджер '{type_id}' не найден"}

        filepath = Path(mgr["path"])
        try:
            if filepath.exists():
                filepath.unlink()
        except OSError as e:
            return {"success": False, "error": f"Не удалось удалить файл: {e}"}

        del self._managers[type_id]
        log.ok("managers", f"Удалён менеджер: {type_id}")

        return {
            "success": True,
            "deleted": type_id,
            "message": (
                f"Менеджер '{type_id}' удалён. "
                f"Тип сущности и данные сохранены — работают стандартные CRUD-инструменты."
            ),
        }

    def get_manager_source(self, type_id: str) -> Dict[str, Any]:
        """Исходный код файла менеджера (с номерами строк)."""
        mgr = self._managers.get(type_id)
        if not mgr:
            return {"success": False, "error": f"Менеджер '{type_id}' не найден"}

        filepath = Path(mgr["path"])
        try:
            lines = filepath.read_text(encoding="utf-8").splitlines()
            numbered = [f"{i+1:4d} | {line}" for i, line in enumerate(lines)]
            return {
                "success": True,
                "type_id": type_id,
                "filename": mgr["filename"],
                "lines": len(lines),
                "source": "\n".join(numbered),
            }
        except OSError as e:
            return {"success": False, "error": f"Не удалось прочитать файл: {e}"}

    @property
    def count(self) -> int:
        """Количество загруженных менеджеров."""
        return len(self._managers)
