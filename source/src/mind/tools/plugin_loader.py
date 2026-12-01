"""
Koan Plugin & Instruction Loader

Динамическая загрузка из папки _plugins/:
  - Плагины (.py) — внешние инструменты с форматом TOOL_NAME/run()
  - Инструкции (.md) — внешние инструкции, подключаемые к системному промпту

Формат плагина (.py):
    # ── Обязательные ──
    TOOL_NAME = "имя_инструмента"         # уникальное имя (snake_case)
    TOOL_DESCRIPTION = "Описание для AI"   # полное описание (Level 2: ≤500 токенов)
    TOOL_ARGS = {                          # словарь аргументов
        "arg1": "описание аргумента",
    }
    def run(**kwargs) -> dict:
        '''Основная функция. Возвращает dict с success и результатом.'''
        return {"success": True, "result": "..."}

    # ── Опциональные (дескриптор) ──
    TOOL_SHORT_DESCRIPTION = "Короткое описание в одну строку"  # Level 1: ≤50 токенов
    TOOL_TAGS = ["тег1", "тег2", "тег3"]                       # Level 0: RAG-поиск, keywords
    TOOL_INSTRUCTIONS = "Markdown-инструкции по использованию"  # Level 3: полные инструкции
    TOOL_TIMEOUT = 60                                           # таймаут выполнения (секунды)
    TOOL_GRAPH_PROCESSING_MODE = "bounded_sync"                 # ingress_only | bounded_sync | full_world_loop
    TOOL_VISIBILITY = "public"                                  # public | internal (Phase 2a: additive metadata)
    TOOL_EXECUTION_CLASS = "general"                            # general | raw_executor | gateway_facade

Формат инструкции (.md):
    Любой markdown-текст. Имя файла = имя инструкции.
    Если совпадает с плагином (foo.py + foo.md) — привязанная инструкция.
    Если .md без .py — самостоятельная инструкция (workflow, правило, гайд).

Файлы с _ в начале (_example.py, _template.md) игнорируются.
"""

import importlib.util
import json
import sys
import traceback
import concurrent.futures
from pathlib import Path
from typing import Dict, Any, Optional, List

from logger import log
from credentials import is_system_secret, service_from_ref
from .tool_access import (
    LAYER_CREATED, ToolAccess, created_code_violations, scoped,
)


class KoanBridge:
    """Мост для плагинов: контролируемый доступ к инструментам Koan.

    Плагин получает объект koan через kwargs['koan'] и может вызывать
    ограниченный набор инструментов Koan:
        result = koan.call('entity_add', type='notes', title='My Note', description='...')
        items  = koan.call('entity_list', type='notes')
    Или через хелперы:
        koan.entity_add('notes', 'My Note', description='...', data={'key': 'value'})
        koan.credential_get('gmail')
        koan.net_http('https://api.example.com/data')
    """

    # Белый список инструментов, доступных плагинам через мост
    ALLOWED_TOOLS = frozenset({
        # Сущности — чтение и запись
        "entity_add", "entity_update", "entity_remove",
        "entity_list", "entity_detail", "entity_search",
        "entity_type_list",
        # Файлы — чтение и запись
        "read_file", "write_file", "list_dir", "tree", "find", "file_info",
        "grep", "count_lines",
        # Терминал и HTTP
        "shell", "net_http",
        # Память и контекст — чтение
        "memory_recall",
        # Конфигурация
        "config_get",
        # Буфер обмена
        "clipboard_read", "clipboard_write",
        # Процессы
        "process_list",
        # Credentials (только чтение)
        "credential_get", "credential_list",
        "credential_save", "credential_update",
        # Scheduler (чтение)
        "schedule_list",
        # GUI уведомления + лента
        "gui_toast", "gui_suggest",
        "feed_push", "feed_read",
        # Мониторинг активности (чтение)
        "activity_status", "activity_summary",
        # Зрение — единый инструмент look (target × mode)
        "look",
        # Управление процессами/программами
        "process_list",
    })

    def __init__(self, tools_call_fn, tools_manager=None):
        """tools_call_fn — ToolsManager.call(tool_name, **kwargs)."""
        self._call = tools_call_fn
        self._tools_manager = tools_manager
        self._entity_manager = None

    def call(self, tool_name: str, **kwargs) -> dict:
        """Вызвать инструмент Koan (только из белого списка)."""
        # Allow plugin-to-plugin calls (plugin:* prefix) — plugins can compose with other plugins
        if not tool_name.startswith("plugin:") and tool_name not in self.ALLOWED_TOOLS:
            return {
                "success": False,
                "error": (
                    f"Инструмент '{tool_name}' недоступен через мост. "
                    f"Доступные: {', '.join(sorted(self.ALLOWED_TOOLS))}"
                )
            }
        try:
            return self._call(tool_name, **kwargs)
        except Exception as e:
            return {"success": False, "error": f"Ошибка моста: {e}"}

    def entity_add(self, type: str, title: str, description: str = "", data: dict = None, **kw) -> dict:
        """Добавить сущность.

        Args:
            type: тип сущности (e.g. 'knowledge_base', 'notes')
            title: заголовок (обязательный!)
            description: описание (опционально)
            data: dict с дополнительными данными (опционально)
        """
        args = {"type": type, "title": title}
        if description:
            args["description"] = description
        if data:
            args["data"] = data
        args.update(kw)
        return self.call("entity_add", **args)

    def entity_update(self, type: str, id: str, **kw) -> dict:
        """Обновить сущность (title=, description=, data=)."""
        return self.call("entity_update", type=type, id=id, **kw)

    def get_data_root(self):
        """Return the configured local data root without dispatching a tool."""
        return self._tools_manager.data_root

    def entity_list(self, type: str, **kw) -> dict:
        """Список сущностей."""
        return self.call("entity_list", type=type, **kw)

    def entity_search(self, type: str, query: str, **kw) -> dict:
        """Поиск сущностей."""
        return self.call("entity_search", type=type, query=query, **kw)

    def entity_detail(self, type: str, id: str, **kw) -> dict:
        """Детали сущности."""
        return self.call("entity_detail", type=type, id=id, **kw)

    def entity_remove(self, type: str, id: str, **kw) -> dict:
        """Удалить сущность."""
        return self.call("entity_remove", type=type, id=id, **kw)

    def read_file(self, path: str, **kw) -> dict:
        """Прочитать файл."""
        return self.call("read_file", path=path, **kw)

    def write_file(self, path: str, content: str, **kw) -> dict:
        """Записать файл."""
        return self.call("write_file", path=path, content=content, **kw)

    def memory_recall(self, query: str = "", **kw) -> dict:
        """Вспомнить из памяти."""
        return self.call("memory_recall", query=query, **kw)

    def grep(self, pattern: str, **kw) -> dict:
        """Поиск текста в файлах."""
        return self.call("grep", pattern=pattern, **kw)

    def find(self, pattern: str, **kw) -> dict:
        """Поиск файлов."""
        return self.call("find", pattern=pattern, **kw)

    def credential_get(self, name: str, **kw) -> dict:
        """Получить сохранённые учётные данные."""
        return self.call("credential_get", service=name, **kw)

    def credential_resolve(self, ref_or_service: str) -> str:
        """Приватный путь значения (T-1092): пароль по ref/имени сервиса.

        Мимо `self.call` — то есть мимо `dispatcher.call` и всех точек эмиссии,
        которые он кормит (лента, журнал, SSE, `failure_lessons`). НЕ инструмент:
        не проходит белый список `ALLOWED_TOOLS`, потому что вызывается не через
        `call()`, а напрямую методом моста (план ARCH-1092 §«Фасад для плагинов»).

        Системный секрет рантайма (класс `koan.*`, план ARCH-1093) фасад не
        разворачивает — пустая строка. Ключ псевдонимизации плагину выдаётся
        атрибутом `koan.device_hmac_key`, это и есть легитимный канал.
        """
        if is_system_secret(service_from_ref(ref_or_service)):
            return ""
        cs = getattr(self._tools_manager, "credential_store", None)
        if cs is None or not hasattr(cs, "resolve_ref"):
            return ""
        try:
            return cs.resolve_ref(ref_or_service)
        except Exception:
            return ""

    def credential_resolve_extra(self, ref_or_service: str) -> dict:
        """Приватный путь значения (T-1092): полный `extra` по ref/имени сервиса.

        Нужен плагинам, читающим секреты не из `password`, а из `extra`
        (`hmac_key`, `access_token`, `refresh_token`, `api_hash`). Те же два
        запрета, что и у `credential_resolve`, и тот же гейт класса `koan.*`
        (план ARCH-1093) — пустой dict.
        """
        if is_system_secret(service_from_ref(ref_or_service)):
            return {}
        cs = getattr(self._tools_manager, "credential_store", None)
        if cs is None or not hasattr(cs, "resolve_extra"):
            return {}
        try:
            return cs.resolve_extra(ref_or_service)
        except Exception:
            return {}

    def net_http(self, url: str, **kw) -> dict:
        """HTTP-запрос (GET/POST)."""
        return self.call("net_http", url=url, **kw)

    def shell(self, command: str, **kw) -> dict:
        """Выполнить shell-команду."""
        return self.call("shell", command=command, **kw)

    @property
    def tools(self) -> list:
        """Список доступных инструментов."""
        return sorted(self.ALLOWED_TOOLS)


class PluginLoader:
    """Загрузчик плагинов и инструкций.

    Двухуровневая архитектура:
      BASE     — неизменяемые плагины из папки инструментов: base_plugins/ и plugins/
                 (koan/instruments из исходников, build/instruments в сборке; не exe)
      EXTENSION — наращиваемые плагины в plugins_dir (Koan может редактировать;
                 в сборке это build/instruments/created, ребилд его обнуляет)

    Порядок загрузки: base → extension (одноимённые TOOL_NAME — extension перекрывает base).
    Если extension ломается — автоматический откат на base-версию.
    Плагин без описания TOOL_DESCRIPTION не регистрируется (T-3460).
    """

    def __init__(self, plugins_dir: str, workspace: str = None,
                 base_plugins_dir: str = None):
        self.plugins_dir = Path(plugins_dir)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self._workspace = Path(workspace) if workspace else None

        # EntityManager reference — set via set_entity_manager() during wiring
        self._entity_manager = None

        # ── BASE plugins dirs — папки инструментов, а не exe (ARCH-3437 С2, T-3440) ──
        # Из исходников: koan/instruments/base_plugins и koan/instruments/plugins;
        # в сборке: build/instruments/base_plugins и build/instruments/plugins.
        # Пакет base_plugins становится импортируемым — плагины зовут его по имени.
        from instruments_path import base_plugin_dirs, ensure_instruments_on_path
        ensure_instruments_on_path()
        if base_plugins_dir:
            self._base_dirs = [Path(base_plugins_dir)]
        else:
            self._base_dirs = base_plugin_dirs()
        self._base_dir = self._base_dirs[0]
        # Плагины, которым отказано в регистрации: путь -> {name, reason} (T-3460).
        self._unregistered: Dict[str, Dict[str, str]] = {}

        self._plugins: Dict[str, Dict[str, Any]] = {}      # name -> {module, description, args, path, layer}
        self._base_plugins: Dict[str, Dict[str, Any]] = {}  # name -> base version (для fallback)
        self._instructions: Dict[str, str] = {}             # name -> markdown text (merged)
        self._base_instructions: Dict[str, str] = {}        # name -> base markdown

        # M2.1: Channel adapter plugins — channel_key -> adapter metadata + live adapter instance
        # Populated by _load_file when a module exposes CHANNEL_KEY + factory.
        self._channel_adapters: Dict[str, Dict[str, Any]] = {}
        # Filled in by register_channel_adapters(); used for reload/unregister.
        self._channel_registry = None
        self._channel_store = None

        self._ensure_stdlib()

    def _ensure_stdlib(self):
        """В frozen-режиме (exe) найти системный Python и добавить stdlib + site-packages в sys.path.
        Без этого плагины не смогут импортировать модули, которые PyInstaller не включил."""
        if not getattr(sys, 'frozen', False):
            return  # Не frozen — stdlib уже доступен

        # workspace передаётся явно при инициализации
        if self._workspace:
            workspace = self._workspace
        else:
            # Fallback: exe = build/mind/koan/koan.exe → workspace = 4 уровня вверх
            workspace = Path(sys.executable).parent.parent.parent.parent
        venv_dir = workspace / '.venv'
        venv_cfg = venv_dir / 'pyvenv.cfg'

        if not venv_cfg.exists():
            log.warn("plugins", f"Не найден .venv/pyvenv.cfg: {venv_cfg}")
            return

        # 1) Добавляем site-packages из .venv (pip-пакеты: playwright, telethon, etc.)
        venv_sp = venv_dir / "Lib" / "site-packages"
        if venv_sp.exists() and str(venv_sp) not in sys.path:
            sys.path.insert(0, str(venv_sp))
            log.ok("plugins", f"venv site-packages подключён: {venv_sp}")

        # 2) Читаем pyvenv.cfg → home = C:\...\Python314 (путь к базовому Python)
        try:
            for line in venv_cfg.read_text(encoding="utf-8").splitlines():
                if line.strip().lower().startswith("home"):
                    # home = C:\Users\...\Python314   или   home = C:\...\Python314\Scripts
                    home_dir = Path(line.split("=", 1)[1].strip())
                    # home может указывать на Scripts/ или на корень Python
                    if home_dir.name.lower() == "scripts":
                        base_dir = home_dir.parent
                    else:
                        base_dir = home_dir

                    # Stdlib
                    stdlib_dir = base_dir / "Lib"
                    if stdlib_dir.exists() and str(stdlib_dir) not in sys.path:
                        sys.path.insert(0, str(stdlib_dir))
                        log.ok("plugins", f"Stdlib подключён: {stdlib_dir}")

                    # Базовые site-packages (для глобально установленных пакетов)
                    base_sp = base_dir / "Lib" / "site-packages"
                    if base_sp.exists() and str(base_sp) not in sys.path:
                        sys.path.append(str(base_sp))
                        log.ok("plugins", f"Base site-packages подключён: {base_sp}")
                    return
        except Exception as e:
            log.warn("plugins", f"Ошибка чтения pyvenv.cfg: {e}")

    # ─── Сканирование и загрузка ───

    def scan(self) -> int:
        """Сканировать base + extension — загрузить плагины (.py) и инструкции (.md).

        Порядок: base_plugins/ → _plugins/ (extension).
        Одноимённый TOOL_NAME в extension перекрывает base.
        Если extension не загрузился — fallback на base.

        Возвращает количество итоговых плагинов.
        """
        loaded_base = 0
        loaded_ext = 0
        loaded_instructions = 0

        self.__dict__.setdefault("_unregistered", {}).clear()

        # ═══════ Фаза 1: BASE — неизменяемый слой ═══════
        for base_dir in self._existing_base_dirs():
            for py_file in self._iter_plugin_paths(base_dir):
                try:
                    plugin = self._load_file(py_file)
                    if plugin:
                        name = plugin["name"]
                        if name in self._base_plugins:
                            log.warn(
                                "plugins",
                                f"[base] {py_file} повторяет имя {name} из "
                                f"{self._base_plugins[name]['path']} — оставлен первый",
                            )
                            continue
                        plugin["layer"] = "base"
                        self._base_plugins[name] = plugin
                        self._plugins[name] = plugin
                        log.ok("plugins", f"[base] Плагин: {name} ({py_file.name})")
                        loaded_base += 1
                except Exception as e:
                    log.error("plugins", f"[base] Ошибка загрузки {py_file.name}: {e}")

            # Base инструкции (.md)
            for md_file in sorted(base_dir.glob("*.md")):
                if md_file.name.startswith("_"):
                    continue
                if md_file.stem in self._base_instructions:
                    continue
                try:
                    text = md_file.read_text(encoding="utf-8").strip()
                    if text:
                        name = md_file.stem
                        self._base_instructions[name] = text
                        self._instructions[name] = text
                        loaded_instructions += 1
                except Exception as e:
                    log.error("plugins", f"[base] Ошибка чтения {md_file.name}: {e}")

        # ═══════ Фаза 2: EXTENSION — наращиваемый слой ═══════
        if self.plugins_dir.exists():
            for py_file in self._iter_plugin_paths(self.plugins_dir):
                try:
                    plugin = self._load_file(py_file, layer="extension")
                    if plugin:
                        name = plugin["name"]
                        plugin["layer"] = "extension"
                        is_override = name in self._base_plugins
                        self._plugins[name] = plugin
                        label = "override" if is_override else "ext"
                        log.ok("plugins", f"[{label}] Плагин: {name} ({py_file.name})")
                        loaded_ext += 1
                except Exception as e:
                    # ── Fallback: если extension сломался — откат на base ──
                    stem = py_file.stem
                    # Попытаемся найти base-плагин с тем же stem (filename-based)
                    fallback_name = None
                    for bname, bplugin in self._base_plugins.items():
                        if Path(bplugin["path"]).stem == stem:
                            fallback_name = bname
                            break
                    if fallback_name and fallback_name in self._base_plugins:
                        self._plugins[fallback_name] = self._base_plugins[fallback_name]
                        log.warn("plugins", f"[fallback] {py_file.name} сломан → base-версия {fallback_name}")
                    else:
                        log.error("plugins", f"[ext] Ошибка загрузки {py_file.name}: {e}")

            # Extension инструкции (.md) — дополняют или перекрывают base
            for md_file in sorted(self.plugins_dir.glob("*.md")):
                if md_file.name.startswith("_"):
                    continue
                try:
                    text = md_file.read_text(encoding="utf-8").strip()
                    if text:
                        name = md_file.stem
                        if name in self._base_instructions:
                            # Merge: base + extension (разделитель)
                            self._instructions[name] = (
                                self._base_instructions[name]
                                + "\n\n---\n## Расширение (extension)\n\n"
                                + text
                            )
                        else:
                            self._instructions[name] = text
                        loaded_instructions += 1
                except Exception as e:
                    log.error("plugins", f"[ext] Ошибка чтения {md_file.name}: {e}")

        total = len(self._plugins)
        ext_count = sum(1 for p in self._plugins.values() if p.get("layer") == "extension")
        base_only = total - ext_count
        log.data("plugins", "Итого",
                 f"{total} плагинов ({base_only} base, {ext_count} extension), "
                 f"{loaded_instructions} инструкций")

        # Sync plugin metadata to EntityManager (if wired)
        self._sync_to_entities()

        return total

    def _existing_base_dirs(self) -> List[Path]:
        """Папки базового слоя, которые есть на диске, по порядку."""
        return [folder for folder in self._base_dirs if folder and folder.exists()]

    def _iter_plugin_paths(self, directory: Path):
        """Итератор по путям плагинов в директории.

        Возвращает как single-file плагины (`*.py`), так и package-plagins
        (поддиректории с `__init__.py`). Игнорирует пути с префиксом `_`.
        """
        if not directory.exists():
            return
        for entry in sorted(directory.iterdir()):
            if entry.name.startswith("_") or entry.name == "__pycache__":
                continue
            if entry.is_file() and entry.suffix == ".py":
                yield entry
            elif entry.is_dir() and (entry / "__init__.py").is_file():
                yield entry

    def _load_file(self, path: Path, layer: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Загрузить один плагин. `path` — файл `*.py` или директория-пакет.

        Для пакета (директории с `__init__.py`) модуль загружается так,
        чтобы внутри работали относительные импорты (`from . import x`).

        Плагин, созданный собранным Koan (`layer="extension"`), до исполнения проходит
        проверку кода: обход моста — к базе, ключам, файлам, внутренностям моста —
        отказ в регистрации (ARCH-3437 С12, T-3449).
        """
        if layer == LAYER_CREATED:
            violations = created_code_violations(path)
            if violations:
                reason = "код обходит мост: " + "; ".join(violations[:5])
                self.__dict__.setdefault("_unregistered", {})[str(path)] = {
                    "name": path.stem, "reason": reason}
                log.warn("plugins", f"{path.name}: не зарегистрирован — {reason}")
                return None
        is_package = path.is_dir()
        module_name = f"koan_plugin_{path.stem if is_package else path.stem}"

        if is_package:
            init_file = path / "__init__.py"
            spec = importlib.util.spec_from_file_location(
                module_name,
                str(init_file),
                submodule_search_locations=[str(path)],
            )
        else:
            spec = importlib.util.spec_from_file_location(module_name, str(path))

        if not spec or not spec.loader:
            log.warn("plugins", f"Не удалось создать spec для {path.name}")
            return None

        module = importlib.util.module_from_spec(spec)
        # Регистрируем в sys.modules ДО exec — чтобы relative imports работали
        sys.modules[module_name] = module

        try:
            spec.loader.exec_module(module)
        except Exception as e:
            sys.modules.pop(module_name, None)
            log.error("plugins", f"Ошибка исполнения {path.name}: {e}")
            return None

        # Проверяем обязательные атрибуты
        name = getattr(module, "TOOL_NAME", None)
        description = getattr(module, "TOOL_DESCRIPTION", None)
        args_spec = getattr(module, "TOOL_ARGS", {})
        run_func = getattr(module, "run", None)

        if not name or not isinstance(name, str):
            log.warn("plugins", f"{path.name}: отсутствует TOOL_NAME")
            return None
        if not callable(run_func):
            log.warn("plugins", f"{path.name}: отсутствует функция run()")
            return None
        # Жёсткая регистрация (слово владельца 2026-11-13, T-3460): описание — условие
        # регистрации. По нему строится индекс подбора инструментов, и по нему слабая
        # модель находит инструмент; без описания плагина нет в списке инструментов.
        if not isinstance(description, str) or not description.strip():
            reason = "нет описания TOOL_DESCRIPTION" if description is None else "пустое описание TOOL_DESCRIPTION"
            self.__dict__.setdefault("_unregistered", {})[str(path)] = {"name": name, "reason": reason}
            sys.modules.pop(module_name, None)
            log.warn("plugins", f"{path.name}: не зарегистрирован — {reason}")
            return None
        description = description.strip()

        # Опциональный кастомный таймаут
        tool_timeout = getattr(module, "TOOL_TIMEOUT", None)

        # Опциональная глубина graph ingress routing
        tool_graph_processing_mode = getattr(module, "TOOL_GRAPH_PROCESSING_MODE", "")
        if tool_graph_processing_mode not in {"ingress_only", "bounded_sync", "full_world_loop"}:
            tool_graph_processing_mode = ""

        # Phase 2a: visibility и execution class — additive метаданные.
        # Дефолты сохраняют текущее поведение и не влияют на dispatcher (Phase 2b enforce'ит их).
        tool_visibility = getattr(module, "TOOL_VISIBILITY", "public")
        if tool_visibility not in {"public", "internal"}:
            log.warn(
                "plugins",
                f"{path.name}: неподдерживаемый TOOL_VISIBILITY={tool_visibility!r}, использую 'public'",
            )
            tool_visibility = "public"
        tool_execution_class = getattr(module, "TOOL_EXECUTION_CLASS", "general")
        if tool_execution_class not in {"general", "raw_executor", "gateway_facade"}:
            log.warn(
                "plugins",
                f"{path.name}: неподдерживаемый TOOL_EXECUTION_CLASS={tool_execution_class!r}, использую 'general'",
            )
            tool_execution_class = "general"

        # Опциональные теги для поиска по теме
        tool_tags = getattr(module, "TOOL_TAGS", [])
        if not isinstance(tool_tags, (list, tuple)):
            tool_tags = []

        # Опциональное короткое описание (Level 1 дескриптора, ≤50 токенов)
        tool_short = getattr(module, "TOOL_SHORT_DESCRIPTION", "")
        if not isinstance(tool_short, str):
            tool_short = ""

        # Опциональные инструкции по использованию (Level 3 дескриптора)
        tool_instructions = getattr(module, "TOOL_INSTRUCTIONS", "")
        if not isinstance(tool_instructions, str):
            tool_instructions = ""

        # Опциональный список обязательных аргументов
        tool_required_args = getattr(module, "TOOL_REQUIRED_ARGS", None)
        if tool_required_args is not None and not isinstance(tool_required_args, (list, tuple)):
            tool_required_args = None

        # Опциональный автозапуск при старте Koan
        tool_autostart = getattr(module, "TOOL_AUTOSTART", False)
        tool_autostart_action = getattr(module, "TOOL_AUTOSTART_ACTION", "connect")

        # M2.1: Channel-adapter metadata (optional).
        channel_info = self._extract_channel_info(module, path)

        return {
            "name": name,
            "description": description,
            "short": tool_short,
            "instructions": tool_instructions,
            "args": args_spec if isinstance(args_spec, dict) else {},
            "required_args": list(tool_required_args) if tool_required_args is not None else None,
            "tags": [t.strip().lower() for t in tool_tags if isinstance(t, str) and t.strip()],
            "module": module,
            "run": run_func,
            "path": str(path),
            "filename": path.name,
            **({"timeout": int(tool_timeout)} if tool_timeout else {}),
                **({"graph_processing_mode": tool_graph_processing_mode}
                    if tool_graph_processing_mode else {}),
            "visibility": tool_visibility,
            "execution_class": tool_execution_class,
            **({"autostart": True, "autostart_action": str(tool_autostart_action)}
               if tool_autostart else {}),
            **({"channel_adapter": channel_info} if channel_info else {}),
        }

    # ─── Channel adapter helpers (M2.1) ───

    def _extract_channel_info(self, module, path: Path) -> Optional[Dict[str, Any]]:
        """Detect and validate channel-adapter metadata inside a plugin module.

        A plugin becomes a channel adapter if the module exposes ``CHANNEL_KEY``
        plus a factory (``create_channel_adapter`` callable, or ``CHANNEL_ADAPTER``
        class/callable). Missing key → returns ``None`` silently (the plugin stays
        a tool-only plugin). Missing factory → warning + ``None``.
        """
        key = getattr(module, "CHANNEL_KEY", None)
        if not key or not isinstance(key, str):
            return None

        factory = getattr(module, "create_channel_adapter", None)
        if factory is None:
            factory = getattr(module, "CHANNEL_ADAPTER", None)
        if factory is None or not callable(factory):
            log.warn(
                "plugins",
                f"{path.name}: CHANNEL_KEY={key} задан, но нет create_channel_adapter()/CHANNEL_ADAPTER",
            )
            return None

        return {
            "channel_key":  key.strip(),
            "title":        str(getattr(module, "CHANNEL_TITLE", key) or key),
            "channel_type": str(getattr(module, "CHANNEL_TYPE", "") or ""),
            "category":     str(getattr(module, "CHANNEL_CATEGORY", "") or ""),
            "icon":         str(getattr(module, "CHANNEL_ICON", "") or ""),
            "factory":      factory,
            "instance":     None,   # filled in by register_channel_adapters()
        }

    def set_channel_wiring(self, channel_registry, channel_store) -> None:
        """Remember registry/store so reload operations can re-register adapters."""
        self._channel_registry = channel_registry
        self._channel_store = channel_store

    def register_channel_adapters(self, channel_registry, channel_store) -> int:
        """Instantiate + register every plugin-declared ChannelAdapter.

        Idempotent: if an adapter for a channel_key is already tracked with a
        live instance, it is re-registered (unregister → register) so that a
        reloaded plugin replaces the live adapter atomically.

        Returns the number of adapters registered.
        """
        self.set_channel_wiring(channel_registry, channel_store)
        count = 0
        for name, plugin in self._plugins.items():
            info = plugin.get("channel_adapter")
            if not info:
                continue
            if self._register_single_adapter(name, plugin):
                count += 1
        if count:
            log.ok("plugins", f"Channel adapters: зарегистрировано {count}")
        return count

    def _register_single_adapter(self, plugin_name: str, plugin: Dict[str, Any]) -> bool:
        """Instantiate adapter via factory and register in registry + store.

        Returns True on success.
        """
        if self._channel_registry is None or self._channel_store is None:
            return False

        info = plugin.get("channel_adapter")
        if not info:
            return False

        key = info["channel_key"]
        factory = info["factory"]
        bridge = self.bridge_for(plugin_name, plugin)

        # Build adapter instance: try factory(koan=bridge), then factory().
        try:
            try:
                adapter = factory(koan=bridge)
            except TypeError:
                adapter = factory()
        except Exception as e:
            log.error("plugins", f"{plugin_name}: не удалось создать адаптер для '{key}': {e}")
            return False

        if adapter is None:
            log.warn("plugins", f"{plugin_name}: factory вернул None для '{key}'")
            return False

        # Persist channel record (idempotent — preserves counters/cursor).
        try:
            self._channel_store.register_channel(
                channel_key=key,
                title=info["title"],
                category=info["category"] or "resources",
                adapter=plugin_name,
                icon=info["icon"] or "",
            )
        except Exception as e:
            log.warn("plugins", f"{plugin_name}: register_channel('{key}') failed: {e}")

        # Replace any previous runtime adapter atomically.
        try:
            self._channel_registry.unregister(key)
        except Exception as e:
            log.debug("plugins", f"{plugin_name}: unregister('{key}') noop: {e}")
        try:
            self._channel_registry.register(
                key, adapter, channel_type=info["channel_type"]
            )
        except Exception as e:
            log.error("plugins", f"{plugin_name}: registry.register('{key}') failed: {e}")
            return False

        info["instance"] = adapter
        self._channel_adapters[key] = info
        return True

    def _unregister_plugin_adapters(self, plugin_name: str) -> None:
        """Remove any runtime adapters linked to a plugin that was unloaded."""
        if self._channel_registry is None:
            return
        plugin = self._plugins.get(plugin_name) or {}
        info = plugin.get("channel_adapter") or {}
        key = info.get("channel_key")
        if not key:
            return
        try:
            self._channel_registry.unregister(key)
        except Exception as e:
            log.debug("plugins", f"{plugin_name}: unregister('{key}') on unload noop: {e}")
        self._channel_adapters.pop(key, None)

    @property
    def channel_adapters(self) -> Dict[str, Dict[str, Any]]:
        """Read-only view of loaded channel adapters (channel_key → info)."""
        return dict(self._channel_adapters)

    # ─── Entity sync ───

    def set_entity_manager(self, em):
        """Set EntityManager reference for plugin metadata sync.

        Плагины найдены `scan()` раньше, чем появилось хранилище, поэтому здесь же они
        пишутся в сущности `plugins`: без записи `_increment_call_stats` вызовы не считает,
        и карточка инструмента в окне не знает, сколько раз его звали (T-3467).
        """
        self._entity_manager = em
        if self._koan_bridge is not None:
            self._koan_bridge._entity_manager = em
        if em is not None and self._plugins:
            try:
                self._sync_to_entities()
            except Exception as e:
                log.warn("plugins", f"Сущности plugins при старте не записаны: {e}")

    def _sync_to_entities(self):
        """Sync loaded plugin metadata to EntityManager ('plugins' type).

        Filesystem is source of truth for CODE.
        EntityManager stores METADATA for search/stats/indexing.

        Called after scan() and reload().
        """
        em = self._entity_manager
        if em is None:
            return

        # Ensure 'plugins' type exists
        if not em.has_type("plugins"):
            em.create_type(
                type_id="plugins",
                title="Plugins",
                description="Loaded plugins with metadata, layer info, and call stats.",
                icon="🔌",
                schema={
                    "layer": "Plugin layer: base / extension",
                    "filename": "Source file name",
                    "tags": "Plugin search tags",
                    "call_count": "Total number of calls",
                    "last_called": "Timestamp of last call",
                },
            )

        # Build name→entity_id index from existing entries
        existing = em.list_entries("plugins", fields=["*"], limit=500)
        name_to_id = {}
        for item in existing.get("items", []):
            pname = item.get("data", {}).get("name", "") or item.get("title", "")
            if pname:
                name_to_id[pname] = item["id"]

        # Upsert each loaded plugin
        synced = 0
        for name, p in self._plugins.items():
            entity_data = {
                "name": name,
                "layer": p.get("layer", "unknown"),
                "filename": p.get("filename", ""),
                "path": p.get("path", ""),
                "args": p.get("args", {}),
                "tags": p.get("tags", []),
                "has_instruction": name in self._instructions or Path(p.get("path", "")).stem in self._instructions,
                "has_base": name in self._base_plugins,
                "call_count": 0,
                "last_called": "",
            }

            if name in name_to_id:
                # Update existing — preserve call stats
                eid = name_to_id[name]
                old = em.get_entry("plugins", eid)
                if old and old.get("success"):
                    old_data = old["entry"].get("data", {})
                    entity_data["call_count"] = old_data.get("call_count", 0)
                    entity_data["last_called"] = old_data.get("last_called", "")
                em.update_entry("plugins", eid,
                                title=name,
                                description=p.get("description", ""),
                                data=entity_data)
            else:
                em.add_entry("plugins", title=name,
                             description=p.get("description", ""),
                             data=entity_data)
            synced += 1

        # Remove entities for plugins that no longer exist on disk
        for pname, eid in name_to_id.items():
            if pname not in self._plugins:
                em.remove_entry("plugins", eid)

        if synced:
            log.ok("plugins", f"Entity sync: {synced} plugins → EntityManager")

    def _increment_call_stats(self, plugin_name: str):
        """Increment call_count and update last_called for a plugin entity."""
        em = self._entity_manager
        if em is None:
            return
        try:
            existing = em.list_entries("plugins", fields=["*"],
                                       filter_field="title", filter_value=plugin_name,
                                       limit=1)
            items = existing.get("items", [])
            if items:
                eid = items[0]["id"]
                old_data = items[0].get("data", {})
                import time as _time
                em.update_entry("plugins", eid, data={
                    "call_count": old_data.get("call_count", 0) + 1,
                    "last_called": _time.strftime("%Y-%m-%d %H:%M:%S"),
                })
        except Exception:
            pass  # Non-critical — don't break plugin calls

    # ─── Аудит плагинов ───

    # Минимальный размер run() — плагин меньше этого считается стабом
    AUDIT_MIN_RUN_LINES = 3
    # Минимальный размер для безусловного пропуска проверки на стаб
    AUDIT_STUB_EXEMPT_LINES = 10
    # Паттерны стабов в коде run()
    AUDIT_STUB_PATTERNS = (
        "return {}",
        'return {"success": true}',
        'return {"success": true, "result"',
        "pass",
        "result = {}",
    )

    def audit(self) -> Dict[str, Any]:
        """Аудит загруженных плагинов: найти стабы, сломанные и без документации.

        Проверяет ОБА слоя: base + extension.
        Base-плагины помечаются layer="base", extension — layer="extension".

        Проверки:
        1. run() тело < AUDIT_MIN_RUN_LINES значимых строк → стаб
        2. run() содержит ТОЛЬКО стаб-паттерны (все строки) и < AUDIT_STUB_EXEMPT_LINES → стаб
        3. Файл не загружается / ошибка при import → сломанный
        4. Нет .md файла инструкций → undocumented

        НЕ удаляет ничего — только отчёт (удаление через plugin_remove).

        Returns:
            {"total": N, "healthy": [...], "stubs": [...], "broken": [...],
             "undocumented": [...], "base_count": N, "extension_count": N}
        """
        stubs = []
        broken = []
        healthy = []
        undocumented = []

        # Собираем все плагины (файлы и пакеты) из обоих слоёв
        all_files = []
        for base_dir in self._existing_base_dirs():
            for py_file in self._iter_plugin_paths(base_dir):
                all_files.append((py_file, "base"))
        if self.plugins_dir.exists():
            for py_file in self._iter_plugin_paths(self.plugins_dir):
                all_files.append((py_file, "extension"))

        for py_file, layer in all_files:
            name = py_file.stem
            # Для package-plugin читаем __init__.py
            source_path = (py_file / "__init__.py") if py_file.is_dir() else py_file

            # Проверка 1: файл загружается?
            try:
                source = source_path.read_text(encoding="utf-8")
            except Exception as e:
                broken.append({"name": name, "file": py_file.name, "layer": layer,
                               "reason": f"не читается: {e}"})
                continue

            # Проверка 2: есть ли run() и достаточно ли в ней кода?
            import re as _re
            # Находим тело run() — поддерживает multi-line signature
            # (def run(\n    a=1,\n    b=2,\n) -> ...:). Захватываем тело
            # до следующего def/class на нулевом отступе.
            run_match = _re.search(
                r'^def\s+run\s*\([\s\S]*?\)[^:\n]*:\s*\n((?:(?:[ \t]+.*|\s*)\n)*)',
                source, _re.MULTILINE)
            if not run_match:
                broken.append({"name": name, "file": py_file.name, "layer": layer,
                               "reason": "нет def run()"})
                continue

            run_body = run_match.group(1)
            # Значимые строки — не пустые, не только комментарии, не docstrings
            meaningful = [line.strip() for line in run_body.split("\n")
                          if line.strip() and not line.strip().startswith("#")
                          and not line.strip().startswith('"""') and not line.strip().startswith("'''")]

            if len(meaningful) < self.AUDIT_MIN_RUN_LINES:
                stubs.append({
                    "name": name, "file": py_file.name, "layer": layer,
                    "reason": f"run() слишком мал ({len(meaningful)} строк)",
                    "lines": len(meaningful)
                })
                continue

            # Проверка 3: тело состоит ТОЛЬКО из стаб-паттернов?
            # Плагины >= AUDIT_STUB_EXEMPT_LINES строк — пропускаем (не стабы)
            if len(meaningful) < self.AUDIT_STUB_EXEMPT_LINES:
                # Проверяем: ВСЕ ли значимые строки — стаб-паттерны
                stub_lines = 0
                for line in meaningful:
                    line_lower = line.lower()
                    if any(pat in line_lower for pat in self.AUDIT_STUB_PATTERNS):
                        stub_lines += 1
                # Стаб только если БОЛЬШИНСТВО строк (>60%) — стаб-паттерны
                if stub_lines > 0 and stub_lines >= len(meaningful) * 0.6:
                    stubs.append({
                        "name": name, "file": py_file.name, "layer": layer,
                        "reason": f"run() содержит только стаб-паттерны ({stub_lines}/{len(meaningful)} строк)",
                        "lines": len(meaningful)
                    })
                    continue

            healthy.append({"name": name, "layer": layer})

        # Проверка 4: есть ли .md документация?
        for item in healthy:
            name = item["name"]
            has_md = (
                (self.plugins_dir / f"{name}.md").exists()
                or any((base_dir / f"{name}.md").exists() for base_dir in self._existing_base_dirs())
            )
            if not has_md:
                undocumented.append(name)

        base_count = sum(1 for h in healthy if h["layer"] == "base")
        ext_count = sum(1 for h in healthy if h["layer"] == "extension")

        result = {
            "total": len(stubs) + len(broken) + len(healthy),
            "healthy": healthy,
            "stubs": stubs,
            "broken": broken,
            "undocumented": undocumented,
            "base_count": base_count,
            "extension_count": ext_count,
            # Отказано в регистрации при последнем scan(): их нет в списке инструментов (T-3460).
            "unregistered": [
                {"path": path, **info}
                for path, info in sorted(getattr(self, "_unregistered", {}).items())
            ],
        }

        if stubs or broken:
            log.ok("audit", f"Аудит плагинов: {len(healthy)} ОК, "
                   f"{len(stubs)} стабов, {len(broken)} сломанных, "
                   f"{len(undocumented)} без документации")
        else:
            extra = f", {len(undocumented)} без .md" if undocumented else ""
            log.action("audit", f"Аудит плагинов: {len(healthy)} — всё ОК{extra}")

        return result

    def reload(self) -> int:
        """Перезагрузить всё (hot reload). Возвращает количество плагинов."""
        # Сначала снимаем live-адаптеры, чтобы после пересканирования
        # они были пересозданы фабриками заново.
        if self._channel_registry is not None:
            for key in list(self._channel_adapters.keys()):
                try:
                    self._channel_registry.unregister(key)
                except Exception as e:
                    log.debug("plugins", f"reload: unregister('{key}') noop: {e}")
        self._channel_adapters.clear()

        self._plugins.clear()
        self._base_plugins.clear()
        self._instructions.clear()
        self._base_instructions.clear()
        count = self.scan()  # scan() calls _sync_to_entities()

        # Re-register channel adapters if wiring is available.
        if self._channel_registry is not None and self._channel_store is not None:
            self.register_channel_adapters(self._channel_registry, self._channel_store)
        return count

    def reload_one(self, name: str) -> bool:
        """Перезагрузить один плагин и его инструкцию.
        Если extension сломался — fallback на base.

        ⚠️ Caveat (M2 audit, LOW): для плагинов-каналов фабрика создаёт
        НОВЫЙ инстанс адаптера. Любое transient-state живущее на старом
        инстансе (открытые WebSocket-сессии Matrix, persistent IMAP-коннекшны,
        активные nio.AsyncClient'ы и т.п.) теряется. ChannelStore переживёт
        перезагрузку, runtime-сессии — нет. Если адаптеру нужно сохранять
        connection между reload, фабрика должна кэшировать инстанс по
        (channel_type, account_key) во внешнем registry.
        """
        result = False

        # Перезагрузить extension-версию
        if name in self._plugins:
            plugin = self._plugins[name]
            path = Path(plugin["path"])
            if path.exists() and plugin.get("layer") == "extension":
                try:
                    new_plugin = self._load_file(path, layer="extension")
                    if new_plugin:
                        new_plugin["layer"] = "extension"
                        self._plugins[name] = new_plugin
                        # Re-register channel adapter if plugin has one.
                        if new_plugin.get("channel_adapter"):
                            self._register_single_adapter(name, new_plugin)
                        log.ok("plugins", f"Перезагружен: {name} (extension)")
                        result = True
                except Exception as e:
                    # Fallback на base
                    if name in self._base_plugins:
                        self._plugins[name] = self._base_plugins[name]
                        log.warn("plugins", f"[fallback] Перезагрузка {name} не удалась → base")
                        result = True
                    else:
                        log.error("plugins", f"Ошибка перезагрузки {name}: {e}")
            elif path.exists() and plugin.get("layer") == "base":
                # Base плагины не перезагружаются (immutable)
                log.warn("plugins", f"Base-плагин {name} не подлежит перезагрузке")
                return False

        # Перезагрузка инструкции
        # Extension .md
        md_ext = self.plugins_dir / f"{name}.md"
        _md_base = self._base_dir / f"{name}.md" if self._base_dir else None

        base_text = self._base_instructions.get(name, "")
        ext_text = ""
        if md_ext.exists():
            try:
                ext_text = md_ext.read_text(encoding="utf-8").strip()
            except Exception as e:
                log.warn("plugins", f"reload_one({name}): cannot read {md_ext.name}: {e}")

        if base_text and ext_text:
            self._instructions[name] = (
                base_text + "\n\n---\n## Расширение (extension)\n\n" + ext_text
            )
        elif ext_text:
            self._instructions[name] = ext_text
        elif base_text:
            self._instructions[name] = base_text

        return result

    # ─── Мост Koan для плагинов ───

    _koan_bridge: Optional[KoanBridge] = None

    def set_bridge(self, tools_call_fn, tools_manager=None):
        """Установить мост Koan (вызывается из ToolsManager после инициализации)."""
        self._koan_bridge = KoanBridge(tools_call_fn, tools_manager=tools_manager)
        self._koan_bridge._entity_manager = self._entity_manager
        log.ok("plugins", f"Мост Koan активирован ({len(KoanBridge.ALLOWED_TOOLS)} инструментов)")

    def access_for(self, plugin_name: str, plugin: Optional[Dict[str, Any]] = None) -> ToolAccess:
        """Список допуска плагина: объявление `TOOL_ACCESS` и правила его слоя (С12)."""
        plugin = plugin if plugin is not None else self._plugins.get(plugin_name) or {}
        return ToolAccess.for_module(plugin_name, plugin.get("module"), plugin.get("layer") or "")

    def bridge_for(self, plugin_name: str, plugin: Optional[Dict[str, Any]] = None):
        """Мост одного плагина — общий мост, суженный по его списку допуска (С12)."""
        return scoped(getattr(self, "_koan_bridge", None), self.access_for(plugin_name, plugin))

    def run_autostart_plugins(self):
        """Запустить плагины с TOOL_AUTOSTART=True в фоновом потоке.

        Вызывается из ToolsManager.wire() ПОСЛЕ подключения credential_store,
        чтобы плагины могли загружать credentials при старте.
        """
        import threading as _th
        for name, plugin in self._plugins.items():
            if not plugin.get("autostart"):
                continue
            autostart_action = plugin.get("autostart_action", "connect")
            def _start(n=name, act=autostart_action):
                try:
                    result = self.call(n, action=act)
                    if isinstance(result, dict) and result.get("success"):
                        log.ok("plugins", f"[autostart] {n} action={act}")
                    else:
                        err = result.get("error", result) if isinstance(result, dict) else result
                        log.warn("plugins", f"[autostart] {n} action={act}: {err}")
                except Exception as e:
                    log.warn("plugins", f"[autostart] {n} failed: {e}")
            _th.Thread(target=_start, daemon=True,
                       name=f"autostart-{name}").start()

    # ─── Вызов плагинов ───

    # Таймаут выполнения плагина (секунды)
    PLUGIN_TIMEOUT = 30
    # Максимальный размер результата плагина (символов JSON)
    PLUGIN_MAX_OUTPUT = 32_000

    def call(self, plugin_name: str, **kwargs) -> Dict[str, Any]:
        """Вызвать плагин по имени (с таймаутом + изоляцией). Инжектит koan-мост в kwargs."""
        if plugin_name not in self._plugins:
            available = list(self._plugins.keys())
            return {
                "success": False,
                "error": f"Плагин не найден: {plugin_name}",
                "available_plugins": available,
            }

        # Убираем plugin_name из kwargs если LLM передал его (дублирует позиционный аргумент)
        kwargs.pop("plugin_name", None)

        # Инжектим мост Koan, суженный по списку допуска плагина (ARCH-3437 С12)
        if self._koan_bridge is not None:
            kwargs["koan"] = self.bridge_for(plugin_name)

        plugin = self._plugins[plugin_name]
        # Per-plugin timeout: если плагин объявил TOOL_TIMEOUT, используем его
        plugin_timeout = plugin.get("timeout", self.PLUGIN_TIMEOUT)
        try:
            executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix=f"plugin_{plugin_name}",
            )
            try:
                future = executor.submit(plugin["run"], **kwargs)
                result = future.result(timeout=plugin_timeout)
            finally:
                executor.shutdown(wait=False)

            if not isinstance(result, dict):
                result = {"success": True, "result": result}

            # Track call stats in entity
            self._increment_call_stats(plugin_name)

            # Ограничение размера вывода плагина
            try:
                result_json = json.dumps(result, ensure_ascii=False, default=str)
                if len(result_json) > self.PLUGIN_MAX_OUTPUT:
                    for key in ("result", "output", "data", "content"):
                        val = result.get(key)
                        if isinstance(val, str) and len(val) > self.PLUGIN_MAX_OUTPUT // 2:
                            half = self.PLUGIN_MAX_OUTPUT // 2
                            result[key] = val[:half] + f"\n... [обрезано, всего {len(val)} символов]"
                            break
                        if key in result and isinstance(result[key], list) and len(result[key]) > 100:
                            original_len = len(result[key])
                            result[key] = result[key][:100]
                            result[f"_{key}_note"] = f"Показано 100 из {original_len}"
                            break
            except Exception:
                pass

            return result
        except concurrent.futures.TimeoutError:
            log.error("plugins", f"⏱ Таймаут ({plugin_timeout}с) плагина {plugin_name}")
            return {
                "success": False,
                "error": f"⏱ Плагин {plugin_name} превысил таймаут ({plugin_timeout}с). Возможно зацикливание.",
            }
        except MemoryError:
            log.error("plugins", f"💥 MemoryError в плагине {plugin_name}")
            return {
                "success": False,
                "error": f"💥 Плагин {plugin_name} исчерпал память (MemoryError)",
            }
        except Exception as e:
            tb = traceback.format_exc()
            log.error("plugins", f"Ошибка выполнения {plugin_name}: {e}\n{tb}")
            return {
                "success": False,
                "error": f"Ошибка плагина {plugin_name}: {e}",
                "traceback": tb,
            }

    # ─── Информация ───

    def has_plugin(self, name: str) -> bool:
        """Есть ли плагин с таким именем."""
        return name in self._plugins

    def list_plugins(self) -> Dict[str, str]:
        """Список плагинов: имя → описание."""
        return {name: p["description"] for name, p in self._plugins.items()}

    def get_plugin_info(self, name: str) -> Optional[Dict[str, Any]]:
        """Подробная информация о плагине (с указанием слоя)."""
        if name not in self._plugins:
            return None
        p = self._plugins[name]
        stem = Path(p["path"]).stem
        has_instruction = stem in self._instructions
        has_base = name in self._base_plugins
        return {
            "name": p["name"],
            "description": p["description"],
            "short": p.get("short", ""),
            "instructions": p.get("instructions", ""),
            "args": p["args"],
            "tags": p.get("tags", []),
            "filename": p["filename"],
            "path": p["path"],
            "has_instruction": has_instruction,
            "layer": p.get("layer", "unknown"),
            "has_base": has_base,
            "base_path": self._base_plugins[name]["path"] if has_base else None,
        }

    def get_all_info(self) -> List[Dict[str, Any]]:
        """Информация обо всех плагинах + standalone-инструкциях."""
        result = [self.get_plugin_info(n) for n in self._plugins]
        # Добавляем standalone инструкции (без .py)
        plugin_stems = {Path(p["path"]).stem for p in self._plugins.values()}
        for iname in self._instructions:
            if iname not in plugin_stems:
                result.append({
                    "name": iname,
                    "description": f"[инструкция] {iname}",
                    "args": {},
                    "filename": f"{iname}.md",
                    "path": str(self.plugins_dir / f"{iname}.md"),
                    "has_instruction": True,
                    "standalone_instruction": True,
                })
        return result  # type: ignore[return-value]

    def search_by_tags_and_desc(self, query: str) -> List[Dict[str, Any]]:
        """Найти плагины по тегам и описанию (для topic_search).

        Ищет совпадения query-слов в TOOL_TAGS и TOOL_DESCRIPTION.
        """
        keywords = [w.strip().lower() for w in query.split() if len(w.strip()) >= 2]
        if not keywords:
            return []

        results = []
        for name, p in self._plugins.items():
            score = 0
            plugin_tags = p.get("tags", [])
            desc_lower = p.get("description", "").lower()
            short_lower = p.get("short", "").lower()

            matched_tags = []
            for kw in keywords:
                # Совпадение с тегами (точное или вхождение)
                for tag in plugin_tags:
                    if kw in tag or tag in kw:
                        score += 10
                        if tag not in matched_tags:
                            matched_tags.append(tag)
                # Совпадение с описанием
                if kw in desc_lower:
                    score += 3
                # Совпадение с коротким описанием
                if kw in short_lower:
                    score += 5
                # Совпадение с именем
                if kw in name.lower():
                    score += 5

            if score > 0:
                results.append({
                    "name": name,
                    "description": p.get("description", ""),
                    "tags": plugin_tags,
                    "matched_tags": matched_tags,
                    "score": score,
                    "layer": p.get("layer", "unknown"),
                })

        results.sort(key=lambda x: x["score"], reverse=True)
        return results

    def get_plugins_for_prompt(self) -> str:
        """Описание плагинов для системного промпта AI."""
        if not self._plugins:
            return ""

        lines = ["\nПЛАГИНЫ (внешние инструменты):"]
        for name, p in self._plugins.items():
            args_desc = ", ".join(f"{k}: {v}" for k, v in p["args"].items())
            if args_desc:
                lines.append(f"  {name}: {p['description']} ({args_desc})")
            else:
                lines.append(f"  {name}: {p['description']}")
        return "\n".join(lines)

    # ─── Инструкции ───

    def get_instructions_for_prompt(self) -> str:
        """Все загруженные инструкции для инжекции в системный промпт.
        Инструкции обрезаются до 2000 символов каждая."""
        if not self._instructions:
            return ""

        parts = ["\n== ВНЕШНИЕ ИНСТРУКЦИИ =="]
        for name, text in self._instructions.items():
            truncated = text[:2000]
            if len(text) > 2000:
                truncated += "\n... (обрезано)"
            parts.append(f"\n--- [{name}] ---\n{truncated}")
        parts.append("\n== КОНЕЦ ИНСТРУКЦИЙ ==")
        return "\n".join(parts)

    def list_instructions(self) -> Dict[str, str]:
        """Список инструкций: имя → первая строка (превью)."""
        result = {}
        for name, text in self._instructions.items():
            first_line = text.split("\n")[0].strip().lstrip("#").strip()
            result[name] = first_line[:80]
        return result

    @property
    def count(self) -> int:
        """Количество загруженных плагинов."""
        return len(self._plugins)

    @property
    def instruction_count(self) -> int:
        """Количество загруженных инструкций."""
        return len(self._instructions)

    @property
    def names(self) -> List[str]:
        """Имена загруженных плагинов."""
        return list(self._plugins.keys())

    # ─── Управление слоями (base / extension) ───

    def is_base(self, name: str) -> bool:
        """Является ли текущая версия плагина base (неизменяоанй)."""
        p = self._plugins.get(name)
        return p is not None and p.get("layer") == "base"

    def has_base(self, name: str) -> bool:
        """Есть ли base-версия для этого плагина."""
        return name in self._base_plugins

    def has_extension(self, name: str) -> bool:
        """Есть ли extension-версия (расширение) для этого плагина."""
        p = self._plugins.get(name)
        return p is not None and p.get("layer") == "extension"

    def get_layer(self, name: str) -> Optional[str]:
        """Текущий слой плагина: 'base', 'extension' или None."""
        p = self._plugins.get(name)
        return p.get("layer") if p else None

    def reset_to_base(self, name: str) -> Dict[str, Any]:
        """Сбросить extension-плагин к base-версии.
        Удаляет файл расширения из _plugins/ и перезагружает base.

        Returns:
            {"success": True/False, ...}
        """
        if name not in self._base_plugins:
            return {"success": False, "error": f"Нет base-версии для '{name}'"}

        # Удаляем extension-файл (или директорию для package-plugin)
        ext_path = self.plugins_dir / f"{Path(self._base_plugins[name]['path']).name}"
        # Ищем по stem (имя файла/директории без .py)
        for py_file in self._iter_plugin_paths(self.plugins_dir):
            try:
                plugin = self._load_file(py_file, layer="extension")
                if plugin and plugin["name"] == name:
                    ext_path = py_file
                    break
            except Exception:
                # Файл может быть сломан — удаляем его
                if py_file.stem == Path(self._base_plugins[name]["path"]).stem:
                    ext_path = py_file
                    break

        deleted_files = []
        if ext_path.exists():
            if ext_path.is_dir():
                import shutil as _shutil
                _shutil.rmtree(ext_path)
            else:
                ext_path.unlink()
            deleted_files.append(str(ext_path))
        # Удаляем extension .md тоже
        ext_md = self.plugins_dir / f"{ext_path.stem}.md"
        if ext_md.exists():
            ext_md.unlink()
            deleted_files.append(str(ext_md))

        # Восстанавливаем base-версию
        self._plugins[name] = self._base_plugins[name]
        # Восстанавливаем base-инструкцию
        if name in self._base_instructions:
            self._instructions[name] = self._base_instructions[name]

        log.ok("plugins", f"[reset] {name} → base-версия (удалено: {len(deleted_files)} файлов)")
        return {
            "success": True,
            "plugin": name,
            "layer": "base",
            "deleted_files": deleted_files,
            "message": f"Плагин '{name}' сброшен к base-версии.",
        }

    def list_layers(self) -> Dict[str, Dict[str, Any]]:
        """Информация о слоях всех плагинов.

        Returns:
            {name: {"layer": "base"/"extension", "has_base": bool, "has_extension": bool}}
        """
        result = {}
        all_names = set(list(self._plugins.keys()) + list(self._base_plugins.keys()))
        for name in sorted(all_names):
            current = self._plugins.get(name)
            result[name] = {
                "current_layer": current.get("layer") if current else None,
                "has_base": name in self._base_plugins,
                "has_extension": (
                    current is not None and current.get("layer") == "extension"
                ),
                "base_path": self._base_plugins[name]["path"] if name in self._base_plugins else None,
                "extension_path": current["path"] if current and current.get("layer") == "extension" else None,
            }
        return result

    @property
    def base_dir(self) -> Optional[Path]:
        """Путь к директории base-плагинов (read-only)."""
        return self._base_dir if self._base_dir and self._base_dir.exists() else None
