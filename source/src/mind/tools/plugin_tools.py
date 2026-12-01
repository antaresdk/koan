"""
Koan Tools — управление плагинами (Mixin).

Создание, удаление, просмотр и построчное редактирование Python-плагинов.
Самонаращивание инструментария: LLM может создавать плагины для себя.
"""

import json
import re as _re
from pathlib import Path

from logger import log
from .tool_access import created_text_violations


class PluginToolsMixin:
    """Mixin: управление плагинами (самонаращивание инструментария)."""

    # Запрещённые импорты/конструкции для безопасности
    _PLUGIN_BLACKLIST = [
        "os.system", "subprocess", "eval(", "exec(", "compile(",
        "__import__", "importlib", "ctypes", "shutil.rmtree",
        "pathlib",  # файловые операции — только через kwargs
    ]

    # Regex-паттерны: запрет файлового open(), но НЕ urlopen()/json.load()
    _PLUGIN_BLACKLIST_RE = [
        (r'(?<!url)\bopen\s*\(', 'open() — файловые операции запрещены, используй koan.call("read_file"/"write_file")'),
    ]

    # Прямые вызовы инструментов Koan — запрещены в плагинах
    # (entity_add и т.д. доступны через мост: koan = kwargs.get('koan'); koan.call(...))
    _PLUGIN_KOAN_CALLS = [
        "write_file", "delete", "mkdir",
        "run_command", "run_script", "run_python", "shell",
        "memory_save", "context_add", "task_add",
        "self_reflect", "self_test", "self_assess", "self_decide",
        "plugin_create", "plugin_remove",
        "pip_install", "bridge_write", "clipboard_write",
    ]

    # Минимальное кол-во значимых строк в run() для прохождения валидации
    _PLUGIN_MIN_BODY_LINES = 3

    # Паттерны стабов — если run() содержит ТОЛЬКО такое, это заглушка
    _PLUGIN_STUB_RETURNS = (
        'return {"success": True}',
        'return {"success": true}',
        "return {}",
        "pass",
    )

    def _plugin_list(self, **kwargs):
        """Список всех загруженных плагинов с описаниями и слоями."""
        plugins = self.plugin_loader.list_plugins()
        if not plugins:
            return {"success": True, "count": 0, "plugins": []}

        result = []
        for name, desc in sorted(plugins.items()):
            info = self.plugin_loader.get_plugin_info(name)
            entry = {
                "name": name,
                "description": desc,
                "layer": info.get("layer", "unknown") if info else "unknown",
            }
            if info:
                if info.get("tags"):
                    entry["tags"] = info["tags"]
                if info.get("has_base") and info.get("layer") == "extension":
                    entry["overrides_base"] = True
            result.append(entry)

        return {"success": True, "count": len(result), "plugins": result}

    def _plugin_create(self, **kwargs):
        """Создать новый Python-плагин.

        Параметры:
            name:        Уникальное имя (snake_case, без пробелов)
            description: Описание для AI (что инструмент делает)
            args:        Словарь аргументов {имя: описание} или JSON-строка
            code:        Тело функции run() (Python-код). Все аргументы — через **kwargs.
                         Можно использовать стандартные импорты (json, re, math, datetime, urllib...).
                         Функция ОБЯЗАТЕЛЬНО возвращает dict с ключом "success".
            instruction: (опционально) Markdown-текст инструкции для AI
        """
        name = kwargs.get("name", "").strip()
        description = kwargs.get("description", "").strip()
        args = kwargs.get("args", {})
        code = kwargs.get("code", "").strip()
        instruction = kwargs.get("instruction", "").strip()

        # ── Валидация ──
        if not name:
            return {"success": False, "error": "Нужен аргумент name (snake_case, без пробелов)"}
        if not description:
            return {"success": False, "error": "Нужен аргумент description"}
        if not code:
            return {"success": False, "error": "Нужен аргумент code (тело функции run)"}

        # Имя: только a-z, 0-9, _
        if not _re.match(r'^[a-z][a-z0-9_]*$', name):
            return {"success": False, "error": f"Имя '{name}' невалидно. Только a-z, 0-9, _ (начинается с буквы)"}

        # Проверка уникальности
        if self.plugin_loader.has_plugin(name):
            return {"success": False, "error": (
                f"Плагин '{name}' уже существует."
                " Удалите (plugin_remove) и создайте заново"
            )}

        # Проверка — не конфликтует ли с встроенными инструментами
        _full_tool_name = f"plugin:{name}"
        if name in self._registry and not name.startswith("plugin:"):
            return {"success": False, "error": f"Имя '{name}' конфликтует с встроенным инструментом"}

        # Парсинг args если строка
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (json.JSONDecodeError, TypeError):
                return {"success": False, "error": "args должен быть JSON-словарём {имя: описание}"}
        if not isinstance(args, dict):
            args = {}

        # Допуск к сущностям (ARCH-3437 С12): какие типы плагин читает и пишет.
        # Ключей и личных типов людей созданный плагин не получает, что бы ни объявил.
        access = kwargs.get("access")
        if isinstance(access, str) and access.strip():
            try:
                access = json.loads(access)
            except (json.JSONDecodeError, TypeError):
                return {"success": False, "error": 'access должен быть JSON {"read": [...], "write": [...]}'}
        if access in (None, ""):
            access = {}
        if not isinstance(access, dict):
            return {"success": False, "error": 'access должен быть словарём {"read": [...], "write": [...]}'}
        access = {k: [str(t) for t in (v if isinstance(v, list) else [v]) if str(t).strip()]
                  for k, v in access.items() if k in ("read", "write")}

        # Проверка безопасности кода
        for forbidden in self._PLUGIN_BLACKLIST:
            if forbidden in code:
                return {
                    "success": False,
                    "error": (
                        f"Запрещённая конструкция в коде: '{forbidden}'. "
                        "Плагины не могут напрямую обращаться к файловой системе, "
                        "запускать процессы или использовать eval/exec. "
                        "Используй urllib.request для HTTP, json для данных."
                    )
                }
        for pattern, msg in self._PLUGIN_BLACKLIST_RE:
            if _re.search(pattern, code):
                return {
                    "success": False,
                    "error": (
                        f"Запрещённая конструкция: {msg}. "
                        "Используй мост koan.call('read_file'/...) вместо прямого доступа."
                    )
                }

        # ── Генерация файла плагина ──
        # Собираем импорты из кода (строки, начинающиеся с import/from)
        code_lines = code.split('\n')
        imports = []
        body_lines = []

        # Если LLM обернул код в def run(...): — снимаем обёртку (рекурсивно)
        def _strip_def_run(lines):
            """Рекурсивно снимает def run() обёртки и docstring'и."""
            if not lines:
                return lines
            first = lines[0].strip()
            if not (first.startswith('def run(') or first.startswith('def run (')):
                return lines
            # Убираем строку def run(...)
            lines = lines[1:]
            # Убираем docstring если есть
            if lines and lines[0].strip().startswith(('"""', "'''")):
                if lines[0].strip().endswith(('"""', "'''")) and len(lines[0].strip()) > 3:
                    lines = lines[1:]
                else:
                    for i in range(1, len(lines)):
                        if '"""' in lines[i] or "'''" in lines[i]:
                            lines = lines[i + 1:]
                            break
            # Снимаем один уровень отступа (4 пробела или 1 таб)
            dedented = []
            for line in lines:
                if line.startswith('    '):
                    dedented.append(line[4:])
                elif line.startswith('\t'):
                    dedented.append(line[1:])
                else:
                    dedented.append(line)
            # Рекурсивно — LLM иногда вкладывает def run() в def run()
            return _strip_def_run(dedented)

        code_lines = _strip_def_run(code_lines)

        for line in code_lines:
            stripped = line.strip()
            if stripped.startswith('import ') or stripped.startswith('from '):
                imports.append(line.strip())  # импорты всегда без отступа
            else:
                body_lines.append(line)

        # Убираем ведущие пустые строки из body
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)

        # Строим параметры функции run
        run_params = []
        for arg_name in args:
            run_params.append(f'{arg_name}="", ')
        run_signature = "".join(run_params) + "**kwargs"

        # Формируем .py файл
        plugin_lines = [
            '"""',
            f'Плагин: {name}',
            f'{description}',
            '',
            'Создан автоматически через plugin_create.',
            '"""',
            '',
            f'TOOL_NAME = "{name}"',
            f'TOOL_DESCRIPTION = "{description}"',
            f'TOOL_SHORT_DESCRIPTION = "{description[:80]}"',
            f'TOOL_ARGS = {json.dumps(args, ensure_ascii=False, indent=4)}',
            'TOOL_TAGS = []',
            *([f'TOOL_ACCESS = {json.dumps(access, ensure_ascii=False)}'] if access else []),
            '',
        ]
        # Добавляем импорты
        if imports:
            for imp in imports:
                plugin_lines.append(imp)
            plugin_lines.append('')

        # Функция run
        plugin_lines.append(f'def run({run_signature}) -> dict:')
        plugin_lines.append(f'    """{description}"""')
        # Добавляем тело функции — ВСЕГДА с отступом 4 пробела
        # Код LLM содержит относительные отступы (0 = верхний уровень внутри run)
        # Мы добавляем 4 пробела ко ВСЕМ непустым строкам
        for line in body_lines:
            if line.strip():  # Не пустая строка
                plugin_lines.append(f'    {line}')
            else:
                plugin_lines.append('')

        # Проверяем что есть return
        full_code = '\n'.join(plugin_lines)
        if 'return' not in full_code:
            plugin_lines.append('    return {"success": True}')
        plugin_lines.append('')  # Пустая строка в конце

        file_content = '\n'.join(plugin_lines)

        # ── Проверяем синтаксис перед записью ──
        try:
            compile(file_content, f'{name}.py', 'exec')
        except SyntaxError as e:
            # Показываем LLM конкретно что сломалось
            lines = file_content.split('\n')
            err_line = (e.lineno or 1) - 1
            start = max(0, err_line - 3)
            end = min(len(lines), err_line + 3)
            context_lines = []
            for i in range(start, end):
                marker = " >>>" if i == err_line else "    "
                context_lines.append(f"{marker} {i+1:3d}| {lines[i]}")
            code_context = "\n".join(context_lines)
            return {
                "success": False,
                "error": (
                    f"Синтаксическая ошибка в коде: {e.msg} (строка {e.lineno}).\n"
                    f"Сгенерированный файл:\n{code_context}\n\n"
                    f"ПОДСКАЗКА: Аргумент 'code' — это ТЕЛО функции run(), БЕЗ 'def run():'. "
                    f"Пиши код БЕЗ отступов на верхнем уровне. "
                    f"Внутренние блоки (if/try/for) отступай на 4 пробела."
                )
            }

        # ── Проверка качества: стаб-детекция ──
        meaningful_lines = [line for line in body_lines if line.strip() and not line.strip().startswith('#')]
        if len(meaningful_lines) < self._PLUGIN_MIN_BODY_LINES:
            return {
                "success": False,
                "error": (
                    f"Код слишком короткий ({len(meaningful_lines)} строк). "
                    f"Минимум {self._PLUGIN_MIN_BODY_LINES} значимых строк в теле run(). "
                    f"Плагин должен содержать РЕАЛЬНУЮ логику, а не заглушку. "
                    f"Напиши полноценный рабочий код: обработку аргументов, "
                    f"логику, обработку ошибок, и return с результатом."
                )
            }

        # Проверка: не является ли код стабом (только return {})
        stripped_body = "\n".join(line.strip() for line in meaningful_lines)
        for stub_pat in self._PLUGIN_STUB_RETURNS:
            if stripped_body.strip() == stub_pat:
                return {
                    "success": False,
                    "error": (
                        f"Код — это заглушка ('{stub_pat}'). "
                        f"Плагин должен РЕАЛЬНО делать что-то полезное. "
                        f"Обработай входные аргументы, выполни логику, верни результат."
                    )
                }

        # Созданный плагин не обходит мост (ARCH-3437 С12): та же проверка, что при загрузке.
        violations = created_text_violations(file_content)
        if violations:
            return {"success": False, "error": (
                "Код обходит мост Koan: " + "; ".join(violations) + ". Файл НЕ сохранён. "
                "Сущности — через koan.call('entity_*') в пределах access, файлы — через "
                "koan.call('read_file'/'write_file'); ключи созданному плагину недоступны.")}

        # Проверка: нет ли прямых вызовов запрещённых инструментов Koan
        for koan_call in self._PLUGIN_KOAN_CALLS:
            # Ищем вызов функции: write_file( или shell(
            if _re.search(rf'\b{_re.escape(koan_call)}\s*\(', code):
                return {
                    "success": False,
                    "error": (
                        f"Запрещённый вызов '{koan_call}()' в коде плагина. "
                        f"Этот инструмент недоступен даже через мост koan. "
                        f"Для работы с сущностями используй мост: "
                        f"koan = kwargs.get('koan'); koan.call('entity_add', type='...', data={{...}}). "
                        f"Для HTTP используй urllib.request, для данных — json."
                    )
                }

        # ── Записываем файл ──
        plugin_path = Path(self.plugins_dir) / f"{name}.py"
        try:
            plugin_path.write_text(file_content, encoding='utf-8')
        except Exception as e:
            return {"success": False, "error": f"Ошибка записи файла: {e}"}

        # ── Тестовая загрузка — если ошибка, удаляем файл ──
        try:
            test_plugin = self.plugin_loader._load_file(plugin_path)
            if not test_plugin:
                plugin_path.unlink(missing_ok=True)
                return {"success": False, "error": "Плагин не прошёл валидацию (нет TOOL_NAME, run() или непустого TOOL_DESCRIPTION — без описания плагин не регистрируется). Файл удалён."}
        except Exception as e:
            plugin_path.unlink(missing_ok=True)
            # Показываем контекст ошибки из сгенерированного файла
            lines = file_content.split('\n')
            err_lineno = getattr(e, 'lineno', None)
            code_context = ""
            if err_lineno:
                start = max(0, err_lineno - 4)
                end = min(len(lines), err_lineno + 2)
                ctx = []
                for i in range(start, end):
                    marker = " >>>" if i == err_lineno - 1 else "    "
                    ctx.append(f"{marker} {i+1:3d}| {lines[i]}")
                code_context = "\nСгенерированный файл:\n" + "\n".join(ctx)
            return {
                "success": False,
                "error": (
                    f"Ошибка загрузки плагина: {e}. Файл удалён.{code_context}\n\n"
                    f"ПОДСКАЗКА: Аргумент 'code' — это ТЕЛО функции run(), БЕЗ 'def run():'. "
                    f"Пиши код БЕЗ отступов на верхнем уровне."
                )
            }

        # ── Тестовый запуск — run() должна вернуть dict с 'success' ──
        try:
            test_result = test_plugin["run"]()
            if not isinstance(test_result, dict):
                plugin_path.unlink(missing_ok=True)
                return {
                    "success": False,
                    "error": (
                        f"run() вернула {type(test_result).__name__} вместо dict. "
                        f"Функция run() ОБЯЗАНА возвращать словарь, например: "
                        f'return {{"success": True, "result": "данные"}}'
                    )
                }
            if "success" not in test_result:
                plugin_path.unlink(missing_ok=True)
                return {
                    "success": False,
                    "error": (
                        f"run() вернула dict без ключа 'success': {list(test_result.keys())}. "
                        f'Добавь ключ "success": True/False в return.'
                    )
                }
        except Exception as e:
            # Ошибка при run() без аргументов — допустимо если аргументы обязательные
            # Но не должно быть NameError (undefined function)
            if isinstance(e, NameError):
                plugin_path.unlink(missing_ok=True)
                return {
                    "success": False,
                    "error": (
                        f"NameError при тестовом запуске: {e}. "
                        f"В коде используется неопределённая функция/переменная. "
                        f"Плагин — изолированный Python-модуль. Нельзя вызывать "
                        f"инструменты Koan (entity_add, write_file и т.д.). "
                        f"Используй только стандартные библиотеки Python."
                    )
                }
            # Другие ошибки — ок, аргументы пустые
            pass

        # ── Валидация дескрипторов ──
        _desc_warnings = self._validate_descriptors(test_plugin, name)

        # ── Загружаем в систему ──
        self.plugin_loader.reload()
        # Перерегистрируем плагины в _registry
        old_keys = [k for k in self._registry if k.startswith("plugin:")]
        for k in old_keys:
            del self._registry[k]
        self._register_plugins()

        # ── Создаём инструкцию (.md) если передана, иначе генерируем базовую ──
        md_path = Path(self.plugins_dir) / f"{name}.md"
        if instruction:
            try:
                md_path.write_text(instruction, encoding='utf-8')
            except Exception:
                pass  # Некритично
        elif not md_path.exists():
            # Авто-генерация базовой .md из метаданных плагина
            try:
                args_lines = ""
                for aname, adesc in args.items():
                    args_lines += f"- `{aname}` — {adesc}\n"
                basic_md = (
                    f"# Плагин {name}\n\n"
                    f"{description}\n\n"
                    f"## Аргументы\n\n"
                    f"{args_lines if args_lines else '- Нет аргументов\n'}\n"
                    f"## Возвращает\n\n"
                    f"- `success` (bool) — результат выполнения\n"
                )
                md_path.write_text(basic_md, encoding='utf-8')
            except Exception:
                pass

        log.ok("plugins", f"Плагин создан: {name} → plugin:{name}")

        _result = {
            "success": True,
            "plugin_name": name,
            "tool_name": f"plugin:{name}",
            "description": description,
            "args": args,
            "file": str(plugin_path),
            "message": (
                f"Плагин '{name}' создан и загружен! "
                f"Вызывай его как инструмент: plugin:{name}(аргументы). "
                f"Плагин будет доступен после перезагрузки."
            ),
        }
        if _desc_warnings:
            _result["descriptor_warnings"] = _desc_warnings
            _result["message"] += (
                f"\n\n⚠️ ДЕСКРИПТОРЫ ТРЕБУЮТ ДОРАБОТКИ ({len(_desc_warnings)} замечаний). "
                f"Без качественных дескрипторов плагин НЕ будет найден через RAG. "
                f"Используй plugin_edit чтобы заполнить TOOL_TAGS, TOOL_DESCRIPTION, TOOL_INSTRUCTIONS."
            )
        return _result

    def _plugin_remove(self, **kwargs):
        """Удалить плагин.

        Параметры:
            name: Имя плагина для удаления
        """
        name = kwargs.get("name", "").strip()
        if not name:
            available = self.plugin_loader.names
            return {"success": False, "error": "Нужен аргумент name", "available_plugins": available}

        if not self.plugin_loader.has_plugin(name):
            available = self.plugin_loader.names
            return {"success": False, "error": f"Плагин '{name}' не найден", "available_plugins": available}

        # ── Защита base-слоя: base-плагины нельзя удалить ──
        if self.plugin_loader.is_base(name) and self.plugin_loader.has_base(name):
            return {
                "success": False,
                "error": (
                    f"Плагин '{name}' — base-версия (неизменяемый, вкомпилирован в exe). "
                    f"Нельзя удалить. Используй plugin_edit для создания extension-копии."
                )
            }

        # Если extension с base-fallback — удаляем extension, восстанавливаем base
        has_base = self.plugin_loader.has_base(name)

        # Удаляем файлы (только из extension dir)
        plugin_path = Path(self.plugins_dir) / f"{name}.py"
        md_path = Path(self.plugins_dir) / f"{name}.md"

        deleted_files = []
        if plugin_path.exists():
            plugin_path.unlink()
            deleted_files.append(str(plugin_path))
        if md_path.exists():
            md_path.unlink()
            deleted_files.append(str(md_path))

        # Перезагружаем плагины (base version восстановится при scan)
        old_keys = [k for k in self._registry if k.startswith("plugin:")]
        for k in old_keys:
            del self._registry[k]
        self.plugin_loader.reload()
        self._register_plugins()

        if has_base:
            log.ok("plugins", f"Extension удалён: {name} → fallback на base-версию")
            message = f"Extension-версия '{name}' удалена. Восстановлена base-версия."
        else:
            log.ok("plugins", f"Плагин удалён: {name}")
            message = f"Плагин '{name}' удалён."

        return {
            "success": True,
            "deleted": name,
            "deleted_files": deleted_files,
            "remaining_plugins": self.plugin_loader.names,
            "fallback_to_base": has_base,
            "message": message,
        }

    def _plugin_quarantine_list(self, **kwargs):
        """Список плагинов в карантине (_plugins/_quarantine/).

        Возвращает список плагинов, перемещённых аудитом в карантин,
        с причинами и датами. Плагины можно восстановить через plugin_quarantine_restore.
        """
        quarantine_dir = Path(self.plugins_dir) / "_quarantine"
        if not quarantine_dir.exists():
            return {"success": True, "plugins": [], "message": "Карантин пуст"}

        # Читаем метаданные
        meta_path = quarantine_dir / "_meta.json"
        meta = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                pass

        plugins = []
        for py_file in sorted(quarantine_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            name = py_file.stem
            info = meta.get(name, {})
            plugins.append({
                "name": name,
                "reason": info.get("reason", "неизвестно"),
                "quarantined_at": info.get("quarantined_at", "?"),
                "type": info.get("type", "?"),
                "lines": info.get("lines", 0),
                "has_md": (quarantine_dir / f"{name}.md").exists(),
            })

        return {
            "success": True,
            "count": len(plugins),
            "plugins": plugins,
        }

    def _plugin_quarantine_restore(self, **kwargs):
        """Восстановить плагин из карантина обратно в _plugins/.

        Параметры:
            name: Имя плагина для восстановления
        """
        name = kwargs.get("name", "").strip()
        if not name:
            # Показать что есть в карантине
            result = self._plugin_quarantine_list()
            available = [p["name"] for p in result.get("plugins", [])]
            return {"success": False, "error": "Нужен аргумент name", "quarantined": available}

        quarantine_dir = Path(self.plugins_dir) / "_quarantine"
        src_file = quarantine_dir / f"{name}.py"

        if not src_file.exists():
            result = self._plugin_quarantine_list()
            available = [p["name"] for p in result.get("plugins", [])]
            return {"success": False, "error": f"Плагин '{name}' не найден в карантине", "quarantined": available}

        dest_file = Path(self.plugins_dir) / f"{name}.py"
        if dest_file.exists():
            return {"success": False, "error": f"Плагин '{name}' уже существует в _plugins/. Удалите сначала."}

        try:
            # Перемещаем обратно
            src_file.replace(dest_file)
            restored_files = [f"{name}.py"]

            # .md тоже
            md_src = quarantine_dir / f"{name}.md"
            md_dest = Path(self.plugins_dir) / f"{name}.md"
            if md_src.exists() and not md_dest.exists():
                md_src.replace(md_dest)
                restored_files.append(f"{name}.md")

            # Убираем из метаданных
            meta_path = quarantine_dir / "_meta.json"
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    meta.pop(name, None)
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

            # Перезагружаем
            old_keys = [k for k in self._registry if k.startswith("plugin:")]
            for k in old_keys:
                del self._registry[k]
            self.plugin_loader.reload()
            self._register_plugins()

            log.ok("plugins", f"Плагин восстановлен из карантина: {name}")

            return {
                "success": True,
                "restored": name,
                "restored_files": restored_files,
                "loaded_plugins": self.plugin_loader.names,
            }
        except Exception as e:
            return {"success": False, "error": f"Ошибка восстановления: {e}"}

    def _plugin_source(self, **kwargs):
        """Просмотреть исходный код плагина.

        Параметры:
            name: Имя плагина (без plugin: префикса)
        """
        name = kwargs.get("name", "").strip()
        if not name:
            available = self.plugin_loader.names
            return {"success": False, "error": "Нужен аргумент name", "available_plugins": available}

        info = self.plugin_loader.get_plugin_info(name)
        if not info:
            available = self.plugin_loader.names
            return {"success": False, "error": f"Плагин '{name}' не найден", "available_plugins": available}

        try:
            source = Path(info["path"]).read_text(encoding='utf-8')
        except Exception as e:
            return {"success": False, "error": f"Ошибка чтения: {e}"}

        # Инструкция (.md) если есть
        instruction = None
        md_path = Path(self.plugins_dir) / f"{name}.md"
        if md_path.exists():
            try:
                instruction = md_path.read_text(encoding='utf-8')
            except Exception:
                pass

        # Нумерованный исходник для построчного редактирования
        src_lines = source.split('\n')
        width = len(str(len(src_lines)))
        numbered = "\n".join(f"{i+1:>{width}}| {line}" for i, line in enumerate(src_lines))

        layer = info.get("layer", "unknown")
        has_base = info.get("has_base", False)

        return {
            "success": True,
            "name": info["name"],
            "description": info["description"],
            "args": info["args"],
            "file": info["path"],
            "source": numbered,
            "total_lines": len(src_lines),
            "instruction": instruction,
            "has_instruction": info.get("has_instruction", False),
            "layer": layer,
            "has_base": has_base,
            "base_path": info.get("base_path"),
            "editable": layer != "base",
            "note": (
                "⚠️ Это base-плагин (неизменяемый). "
                "Для изменения используй plugin_edit — будет создана extension-копия."
                if layer == "base" else
                f"Extension-плагин (наращиваемый). "
                f"{'Base-версия доступна для сброса через plugin_reset.' if has_base else ''}"
            ),
        }

    def _plugin_new(self, **kwargs):
        """Создать шаблон нового плагина (пустой каркас для построчного редактирования).

        Параметры:
            name:        Уникальное имя (snake_case, без пробелов)
            description: Описание инструмента
            args:        Словарь аргументов {имя: описание} или JSON-строка
        """
        name = kwargs.get("name", "").strip()
        description = kwargs.get("description", "").strip()
        args = kwargs.get("args", {})

        if not name:
            return {"success": False, "error": "Нужен аргумент name (snake_case)"}
        if not description:
            return {"success": False, "error": "Нужен аргумент description"}

        if not _re.match(r'^[a-z][a-z0-9_]*$', name):
            return {"success": False, "error": f"Имя '{name}' невалидно. Только a-z, 0-9, _"}

        if self.plugin_loader.has_plugin(name):
            return {"success": False, "error": f"Плагин '{name}' уже существует. Удали (plugin_remove) и создай заново"}

        if name in self._registry and not name.startswith("plugin:"):
            return {"success": False, "error": f"Имя '{name}' конфликтует с встроенным инструментом"}

        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (json.JSONDecodeError, TypeError):
                return {"success": False, "error": "args должен быть JSON-словарём {имя: описание}"}
        if not isinstance(args, dict):
            args = {}

        # Строим параметры функции run
        run_params = [f'{a}="", ' for a in args]
        run_signature = "".join(run_params) + "**kwargs"

        # Собираем шаблон файла
        plugin_lines = [
            '"""',
            f'Плагин: {name}',
            f'{description}',
            '',
            'Создан через plugin_new. Используй plugin_edit для написания кода.',
            '"""',
            '',
            f'TOOL_NAME = "{name}"',
            f'TOOL_DESCRIPTION = "{description}"',
            f'TOOL_SHORT_DESCRIPTION = "{description[:80]}"',
        ]
        # TOOL_ARGS может быть многострочным
        args_json = json.dumps(args, ensure_ascii=False, indent=4)
        args_json_lines = args_json.split('\n')
        plugin_lines.append(f'TOOL_ARGS = {args_json_lines[0]}')
        for ajl in args_json_lines[1:]:
            plugin_lines.append(ajl)
        plugin_lines.append('TOOL_TAGS = []')
        # ARCH-3437 С12: без объявления мост не даёт ни одного типа сущностей.
        plugin_lines.append('# Допуск к сущностям: TOOL_ACCESS = {"read": ["тип"], "write": ["тип"]}')
        plugin_lines.append('')

        # Функция run
        plugin_lines.append(f'def run({run_signature}) -> dict:')
        plugin_lines.append(f'    """{description}"""')
        todo_line = len(plugin_lines) + 1  # 1-based — строка с TODO
        plugin_lines.append('    # TODO: реализуй логику плагина')
        if args:
            plugin_lines.append(f'    # Аргументы: {", ".join(args.keys())}')
        plugin_lines.append('    # Мост Koan: koan = kwargs.get("koan")')
        end_line = len(plugin_lines) + 1
        plugin_lines.append('    return {"success": False, "error": "Плагин ещё не реализован"}')
        plugin_lines.append('')

        file_content = '\n'.join(plugin_lines)

        # Синтаксис-проверка
        try:
            compile(file_content, f'{name}.py', 'exec')
        except SyntaxError as e:
            return {"success": False, "error": f"Ошибка в шаблоне: {e}"}

        # Записываем файл
        plugin_path = Path(self.plugins_dir) / f"{name}.py"
        try:
            plugin_path.write_text(file_content, encoding='utf-8')
        except Exception as e:
            return {"success": False, "error": f"Ошибка записи: {e}"}

        # Загружаем шаблон в систему
        self.plugin_loader.reload()
        old_keys = [k for k in self._registry if k.startswith("plugin:")]
        for k in old_keys:
            del self._registry[k]
        self._register_plugins()

        # Нумерованный исходник
        width = len(str(len(plugin_lines)))
        numbered = "\n".join(f"{i+1:>{width}}| {line}" for i, line in enumerate(plugin_lines))

        log.ok("plugins", f"Шаблон плагина создан: {name}")

        return {
            "success": True,
            "plugin_name": name,
            "tool_name": f"plugin:{name}",
            "source": numbered,
            "total_lines": len(plugin_lines),
            "message": (
                f"Шаблон плагина '{name}' создан ({len(plugin_lines)} строк). "
                f"Используй plugin_edit чтобы заменить строки {todo_line}–{end_line} "
                f"(тело run()) на реальный код."
            ),
        }

    def _plugin_edit(self, **kwargs):
        """Построчный редактор плагина.

        Параметры:
            name:     Имя плагина (без plugin: префикса)
            action:   "insert" | "replace" | "delete"
            line:     Номер строки (1-based).
                      Для insert: вставка ПОСЛЕ этой строки (0 = в самое начало файла).
                      Для replace/delete: начальная строка диапазона.
            end_line: Конечная строка диапазона (включительно). По умолчанию = line.
                      Для insert не используется.
            content:  Новый текст (строка с \\n для нескольких строк, или список строк).
                      Для delete не нужен.
        """
        name = kwargs.get("name", "").strip()
        action = kwargs.get("action", "").strip().lower()
        line_num = kwargs.get("line")
        end_num = kwargs.get("end_line")
        content = kwargs.get("content", "")

        if not name:
            return {"success": False, "error": "Нужен аргумент name"}
        if action not in ("insert", "replace", "delete"):
            return {
                "success": False,
                "error": (
                    "action должен быть: insert, replace, delete.\n"
                    "Обязательные аргументы: name, action, line (1-based), content.\n"
                    "Опциональные: end_line (для replace/delete диапазона).\n"
                    "Пример: plugin_edit(name='my_plugin', action='replace', "
                    "line=1, end_line=24, content='...')"
                ),
            }

        # Ищем файл плагина
        info = self.plugin_loader.get_plugin_info(name)
        if info:
            plugin_path = Path(info["path"])
        else:
            plugin_path = Path(self.plugins_dir) / f"{name}.py"
            if not plugin_path.exists():
                available = self.plugin_loader.names
                return {"success": False, "error": f"Плагин '{name}' не найден", "available_plugins": available}

        # ── Защита base-слоя: если это base-плагин, копируем в extension ──
        layer = info.get("layer", "unknown") if info else "unknown"
        if layer == "base":
            # Копируем base → extension, редактируем extension-копию
            import shutil
            ext_path = Path(self.plugins_dir) / plugin_path.name
            if not ext_path.exists():
                shutil.copy2(str(plugin_path), str(ext_path))
                # Копируем .md инструкцию тоже
                base_md = plugin_path.with_suffix(".md")
                ext_md = ext_path.with_suffix(".md")
                if base_md.exists() and not ext_md.exists():
                    shutil.copy2(str(base_md), str(ext_md))
                log.ok("plugins", f"[layer] {name}: base → extension копия для редактирования")
            plugin_path = ext_path

        # Читаем текущий исходник
        try:
            source = plugin_path.read_text(encoding='utf-8')
        except Exception as e:
            return {"success": False, "error": f"Ошибка чтения: {e}"}

        src_lines = source.split('\n')
        total = len(src_lines)

        # Парсинг content (нужен ДО auto-fix)
        if isinstance(content, list):
            new_lines = content
        elif isinstance(content, str) and content:
            new_lines = content.split('\n')
        else:
            new_lines = []

        # Auto-fix: если line не указан при replace — заменяем тело run()
        if line_num is None and action == "replace" and new_lines:
            for _i, _l in enumerate(src_lines):
                if 'def run(' in _l:
                    _body = _i + 1
                    # Пропуск одностроковой docstring
                    if _body < total and ('"""' in src_lines[_body] or "'''" in src_lines[_body]):
                        _body += 1
                    line_num = _body + 1  # 1-based
                    end_num = total
                    log.data("plugins", "plugin_edit",
                        f"auto-fix: line={line_num}, end_line={end_num} (тело run())")
                    break

        # Парсинг номеров строк
        try:
            line_num = int(line_num)
        except (TypeError, ValueError):
            return {"success": False, "error": "line должен быть числом (номер строки, 1-based)"}

        if end_num is None:
            end_num = line_num
        else:
            try:
                end_num = int(end_num)
            except (TypeError, ValueError):
                return {"success": False, "error": "end_line должен быть числом"}

        # Применяем действие
        if action == "insert":
            if line_num < 0 or line_num > total:
                return {"success": False, "error": (
                f"line={line_num} вне диапазона (0..{total})."
                " 0 = вставить в начало."
            )}
            if not new_lines:
                return {"success": False, "error": "Для insert нужен аргумент content"}
            result_lines = src_lines[:line_num] + new_lines + src_lines[line_num:]

        elif action == "replace":
            if line_num < 1 or line_num > total:
                return {"success": False, "error": f"line={line_num} вне диапазона (1..{total})"}
            if end_num < line_num or end_num > total:
                return {"success": False, "error": f"end_line={end_num} невалидно (должно быть {line_num}..{total})"}
            if not new_lines:
                return {"success": False, "error": "Для replace нужен аргумент content"}
            result_lines = src_lines[:line_num - 1] + new_lines + src_lines[end_num:]

        elif action == "delete":
            if line_num < 1 or line_num > total:
                return {"success": False, "error": f"line={line_num} вне диапазона (1..{total})"}
            if end_num < line_num or end_num > total:
                return {"success": False, "error": f"end_line={end_num} невалидно (должно быть {line_num}..{total})"}
            result_lines = src_lines[:line_num - 1] + src_lines[end_num:]

        new_content = '\n'.join(result_lines)

        # ── Auto-fix синтаксиса (до compile) ──
        new_content, result_lines, _was_fixed = self._try_fix_syntax(new_content, name)

        # Проверка синтаксиса
        try:
            compile(new_content, f'{name}.py', 'exec')
        except SyntaxError as e:
            err_line = (e.lineno or 1) - 1
            start = max(0, err_line - 3)
            end_ctx = min(len(result_lines), err_line + 3)
            ctx = []
            for i in range(start, end_ctx):
                marker = ">>>" if i == err_line else "   "
                ctx.append(f"{marker} {i+1:3d}| {result_lines[i]}")
            return {
                "success": False,
                "error": f"Синтаксическая ошибка: {e.msg} (строка {e.lineno})",
                "context": "\n".join(ctx),
                "hint": "Файл НЕ сохранён. Исправь ошибку и повтори plugin_edit.",
            }

        # Проверка безопасности — чёрный список
        for forbidden in self._PLUGIN_BLACKLIST:
            if forbidden in new_content:
                return {"success": False, "error": f"Запрещённая конструкция: '{forbidden}'. Файл НЕ сохранён."}
        violations = created_text_violations(new_content)  # ARCH-3437 С12
        if violations:
            return {"success": False, "error": "Код обходит мост Koan: " + "; ".join(violations) + ". Файл НЕ сохранён."}
        for pattern, msg in self._PLUGIN_BLACKLIST_RE:
            if _re.search(pattern, new_content):
                return {"success": False, "error": f"Запрещённая конструкция: {msg}. Файл НЕ сохранён."}

        # Проверка — запрещённые вызовы Koan
        for koan_call in self._PLUGIN_KOAN_CALLS:
            if _re.search(rf'\b{_re.escape(koan_call)}\s*\(', new_content):
                return {
                    "success": False,
                    "error": (
                        f"Запрещённый вызов '{koan_call}()'. Файл НЕ сохранён. "
                        f"Используй мост: koan = kwargs.get('koan'); koan.call(...)."
                    )
                }

        # Записываем файл
        try:
            plugin_path.write_text(new_content, encoding='utf-8')
        except Exception as e:
            return {"success": False, "error": f"Ошибка записи: {e}"}

        # ── Тестовая загрузка — если ошибка, откатываем ──
        try:
            test_plugin = self.plugin_loader._load_file(plugin_path)
            if not test_plugin:
                # Откат: восстанавливаем предыдущий код
                plugin_path.write_text(source, encoding='utf-8')
                return {
                    "success": False,
                    "error": "Плагин не прошёл валидацию (нет TOOL_NAME, run() или непустого TOOL_DESCRIPTION — без описания плагин не регистрируется). Изменения откачены.",
                }
        except Exception as e:
            plugin_path.write_text(source, encoding='utf-8')
            err_lineno = getattr(e, 'lineno', None)
            code_context = ""
            if err_lineno:
                start = max(0, err_lineno - 4)
                end_ctx = min(len(result_lines), err_lineno + 2)
                ctx = []
                for i in range(start, end_ctx):
                    marker = " >>>" if i == err_lineno - 1 else "    "
                    ctx.append(f"{marker} {i+1:3d}| {result_lines[i]}")
                code_context = "\nКод:\n" + "\n".join(ctx)
            return {
                "success": False,
                "error": f"Ошибка загрузки плагина: {e}. Изменения откачены.{code_context}",
            }

        # ── Тестовый запуск — run() должна вернуть dict с 'success' ──
        try:
            test_result = test_plugin["run"]()
            if not isinstance(test_result, dict):
                plugin_path.write_text(source, encoding='utf-8')
                return {
                    "success": False,
                    "error": (
                        f"run() вернула {type(test_result).__name__} вместо dict. "
                        f"Функция run() ОБЯЗАНА возвращать словарь: "
                        f'{{"success": True, "result": "..."}}'
                        f"\nИзменения откачены."
                    ),
                }
            if "success" not in test_result:
                plugin_path.write_text(source, encoding='utf-8')
                return {
                    "success": False,
                    "error": (
                        f"run() вернула dict без ключа 'success': {list(test_result.keys())}. "
                        f'Добавь "success": True/False в return.'
                        f"\nИзменения откачены."
                    ),
                }
        except NameError as e:
            plugin_path.write_text(source, encoding='utf-8')
            return {
                "success": False,
                "error": (
                    f"NameError при тестовом запуске: {e}. "
                    f"В коде используется неопределённая функция/переменная. "
                    f"Используй только стандартные библиотеки и мост koan. "
                    f"\nИзменения откачены."
                ),
            }
        except Exception:
            # Другие ошибки — допустимо (аргументы пустые при тесте)
            pass

        # ── Валидация дескрипторов ──
        _desc_warnings = self._validate_descriptors(test_plugin, name)

        # Перезагружаем плагины
        self.plugin_loader.reload()
        old_keys = [k for k in self._registry if k.startswith("plugin:")]
        for k in old_keys:
            del self._registry[k]
        self._register_plugins()

        # Нумерованный исходник
        width = len(str(len(result_lines)))
        numbered = "\n".join(f"{i+1:>{width}}| {line}" for i, line in enumerate(result_lines))

        log.ok("plugins", f"Плагин отредактирован: {name} ({action} строки {line_num}–{end_num})")

        # Детекция заглушки: content без реального кода
        _real_lines = [line for line in new_lines
                       if line.strip()
                       and not line.strip().startswith('#')
                       and not line.strip().startswith('\"\"\"')
                       and line.strip() not in ('pass', '...', '')]
        _content_lower = '\n'.join(new_lines).lower()
        _is_stub = (
            (len(_real_lines) <= 1 and any(
                p in _content_lower for p in ['placeholder', 'todo', 'stub', 'заглушка']))
            or (action == "replace" and len(new_lines) >= 1 and len(_real_lines) == 0)
        )

        _result = {
            "success": True,
            "name": name,
            "action": action,
            "lines_affected": f"{line_num}–{end_num}",
            "total_lines": len(result_lines),
            "source": numbered,
            "message": f"Плагин '{name}' обновлён ({action}, теперь {len(result_lines)} строк)",
        }
        if _is_stub:
            _result["warning"] = (
                "⚠️ Контент похож на заглушку! Напиши НАСТОЯЩИЙ рабочий код: "
                "логику, обработку kwargs, return dict. "
                "Заглушки НЕ принимаются как результат задачи."
            )
            log.warn("plugins", f"plugin_edit {name}: контент похож на заглушку")
        if _desc_warnings:
            _result["descriptor_warnings"] = _desc_warnings
            _result["message"] += (
                f"\n\n⚠️ ДЕСКРИПТОРЫ ТРЕБУЮТ ДОРАБОТКИ ({len(_desc_warnings)} замечаний). "
                f"Без качественных дескрипторов плагин НЕ будет найден через RAG-поиск "
                f"и AI не поймёт когда его вызывать. Исправь с plugin_edit."
            )
        return _result

    # ── Валидация дескрипторов плагина ──

    # Слова-заполнители, которые не несут информации о функционале
    _DESCRIPTOR_GENERIC_WORDS = {
        "плагин", "plugin", "инструмент", "tool", "утилита", "utility",
        "скрипт", "script", "модуль", "module", "хелпер", "helper",
        "работа", "work", "функция", "function", "действие", "action",
    }

    @staticmethod
    def _validate_descriptors(plugin_info: dict, name: str) -> list:
        """Проверка качества дескрипторов плагина.

        Возвращает список предупреждений (пустой = всё ок).
        Плагин без качественных дескрипторов не будет найден через RAG
        и LLM не поймёт когда и как его вызывать.
        """
        warnings = []
        desc = (plugin_info.get("description") or "").strip()
        short = (plugin_info.get("short") or "").strip()
        tags = plugin_info.get("tags") or []
        instructions = (plugin_info.get("instructions") or "").strip()

        # 1. TOOL_DESCRIPTION — обязательный, минимум 30 символов, не generic
        if len(desc) < 30:
            warnings.append(
                f"⚠️ TOOL_DESCRIPTION слишком короткий ({len(desc)} символов, нужно ≥30). "
                f"Опиши ЧТО КОНКРЕТНО делает плагин, какие данные обрабатывает, какой результат возвращает."
            )
        else:
            # Проверяем что описание не состоит только из generic слов
            desc_words = set(w.lower().strip('.,!?()') for w in desc.split())
            meaningful = desc_words - PluginToolsMixin._DESCRIPTOR_GENERIC_WORDS
            # Вычитаем имя плагина и его части
            name_parts = set(name.lower().split('_'))
            meaningful -= name_parts
            if len(meaningful) < 3:
                warnings.append(
                    "⚠️ TOOL_DESCRIPTION слишком общий — нет конкретики. "
                    "Напиши ЧТО делает плагин (какой API, какие данные, какой формат результата)."
                )

        # 2. TOOL_TAGS — обязательно ≥3 тега для RAG-поиска
        if len(tags) < 3:
            warnings.append(
                f"⚠️ TOOL_TAGS пустой или слишком мало тегов ({len(tags)}, нужно ≥3). "
                f"Добавь 3-10 ключевых слов: технологии, типы данных, use-cases. "
                f'Пример: TOOL_TAGS = ["email", "gmail", "imap", "inbox", "messages"]'
            )

        # 3. TOOL_SHORT_DESCRIPTION — должен отличаться от TOOL_DESCRIPTION
        if short and desc and short == desc[:len(short)]:
            warnings.append(
                "⚠️ TOOL_SHORT_DESCRIPTION — просто обрезка TOOL_DESCRIPTION. "
                "Напиши отдельную краткую фразу (≤50 токенов): что делает плагин в одном предложении."
            )

        # 4. TOOL_INSTRUCTIONS — рекомендация для сложных плагинов
        if not instructions and len(desc) > 100:
            warnings.append(
                "💡 Рекомендация: добавь TOOL_INSTRUCTIONS — Markdown-инструкция "
                "для AI: когда вызывать, примеры параметров, формат ответа. "
                "Без этого AI может вызывать плагин неправильно."
            )

        return warnings

    # ── Авто-исправление синтаксических ошибок ──

    @staticmethod
    def _try_fix_syntax(content: str, name: str) -> tuple:
        """Попытка авто-починки частых синтаксических ошибок от LLM.

        Возвращает (fixed_content, fixed_lines, was_fixed).
        Если починить не удалось — возвращает оригинал.
        """
        lines = content.split('\n')
        fixed = False

        # 1) Замена табов → 4 пробела (смешанные отступы — #1 ошибка)
        new_lines = []
        for ln in lines:
            expanded = ln.replace('\t', '    ')
            if expanded != ln:
                fixed = True
            new_lines.append(expanded)
        lines = new_lines

        # 2) Нормализация отступов: если строка внутри def/class имеет
        #    нечётный отступ (5,6,7 пробелов) — округляем до ближайших 4
        new_lines = []
        for ln in lines:
            stripped = ln.lstrip(' ')
            n_spaces = len(ln) - len(stripped)
            if n_spaces > 0 and n_spaces % 4 != 0 and stripped:
                # Округляем к ближайшему кратному 4
                rounded = round(n_spaces / 4) * 4
                if rounded == 0:
                    rounded = 4
                new_ln = ' ' * rounded + stripped
                if new_ln != ln:
                    fixed = True
                new_lines.append(new_ln)
            else:
                new_lines.append(ln)
        lines = new_lines

        # 3) Закрытие незавершённых тройных кавычек
        content2 = '\n'.join(lines)
        triple_dq = content2.count('\"\"\"')
        triple_sq = content2.count("'''")
        if triple_dq % 2 != 0:
            lines.append('\"\"\"')
            fixed = True
        if triple_sq % 2 != 0:
            lines.append("'''")
            fixed = True

        # 4) Закрытие незакрытых скобок/круглых/фигурных
        content2 = '\n'.join(lines)
        # Удаляем строки и комментарии для подсчёта скобок
        _clean = _re.sub(r'#.*$', '', content2, flags=_re.MULTILINE)
        _clean = _re.sub(r'\"\"\"[\s\S]*?\"\"\"', '', _clean)
        _clean = _re.sub(r"'''[\s\S]*?'''", '', _clean)
        _clean = _re.sub(r'"[^"\n]*"', '', _clean)
        _clean = _re.sub(r"'[^'\n]*'", '', _clean)
        for opener, closer in [('(', ')'), ('[', ']'), ('{', '}')]:
            diff = _clean.count(opener) - _clean.count(closer)
            if diff > 0:
                lines.append(closer * diff)
                fixed = True

        # 5) unexpected indent после def/if/for/while/try/except/class/with — добавить :
        new_lines = []
        for i, ln in enumerate(lines):
            s = ln.rstrip()
            if (s and not s.endswith(':') and not s.endswith('\\') and not s.endswith(',')
                    and _re.match(r'^\s*(def |if |elif |else|for |while |try|except|finally|class |with )', s)
                    and not s.endswith(':')):
                # Добавляем : если забыли
                new_lines.append(s + ':')
                fixed = True
            else:
                new_lines.append(ln)
        lines = new_lines

        if fixed:
            content = '\n'.join(lines)
            # Финальная проверка — починка помогла?
            try:
                compile(content, f'{name}.py', 'exec')
                log.ok("plugins", f"plugin_edit {name}: авто-починка синтаксиса ✓")
            except SyntaxError:
                # Починка не помогла — тоже ладно, хуже не сделали
                log.data("plugins", "plugin_edit",
                    f"{name}: авто-починка не решила все ошибки")

        return content, lines, fixed

    def _plugin_validate(self, **kwargs):
        """Проверить плагин без перезагрузки Koan.

        Запускает полную валидацию: синтаксис, дескрипторы, безопасность, сигнатура run().
        Полезно перед коммитом или после ручного редактирования файла.

        Параметры:
            name: Имя плагина (TOOL_NAME)
        """
        name = kwargs.get("name", "").strip()
        if not name:
            available = self.plugin_loader.names
            return {"success": False, "error": "Нужен аргумент name", "available_plugins": available}

        info = self.plugin_loader.get_plugin_info(name)
        if not info:
            available = self.plugin_loader.names
            return {"success": False, "error": f"Плагин '{name}' не найден", "available_plugins": available}

        plugin_path = Path(info["path"])
        try:
            source = plugin_path.read_text(encoding='utf-8')
        except Exception as e:
            return {"success": False, "error": f"Ошибка чтения файла: {e}"}

        errors = []
        warnings = []

        # ── 1. Синтаксис ──
        try:
            compile(source, f'{name}.py', 'exec')
        except SyntaxError as e:
            src_lines = source.split('\n')
            err_line = (e.lineno or 1) - 1
            start = max(0, err_line - 2)
            end_ctx = min(len(src_lines), err_line + 2)
            ctx = []
            for i in range(start, end_ctx):
                marker = ">>>" if i == err_line else "   "
                ctx.append(f"{marker} {i+1:3d}| {src_lines[i]}")
            errors.append(f"Синтаксическая ошибка: {e.msg} (строка {e.lineno})\n" + "\n".join(ctx))

        # ── 2. Безопасность: чёрный список ──
        for forbidden in self._PLUGIN_BLACKLIST:
            if forbidden in source:
                errors.append(f"Запрещённая конструкция: '{forbidden}'")
        for pattern, msg in self._PLUGIN_BLACKLIST_RE:
            if _re.search(pattern, source):
                errors.append(f"Запрещённая конструкция: {msg}")
        for koan_call in self._PLUGIN_KOAN_CALLS:
            if _re.search(rf'\b{_re.escape(koan_call)}\s*\(', source):
                errors.append(
                    f"Запрещённый прямой вызов '{koan_call}()'. "
                    f"Используй мост: koan = kwargs.get('koan'); koan.call('{koan_call}', ...)"
                )

        # ── 3. Обязательные атрибуты ──
        required_attrs = ["TOOL_NAME", "TOOL_DESCRIPTION", "TOOL_ARGS"]
        for attr in required_attrs:
            if attr not in source:
                errors.append(f"Отсутствует обязательный атрибут {attr}")

        # ── 4. Функция run() ──
        if 'def run(' not in source and 'def run (' not in source:
            errors.append("Отсутствует функция run(). Плагин не будет работать.")
        else:
            # Проверяем что run принимает **kwargs
            run_match = _re.search(r'def run\s*\(([^)]*)\)', source)
            if run_match:
                params = run_match.group(1)
                if '**kwargs' not in params and '**kw' not in params:
                    warnings.append("run() не принимает **kwargs — может пропустить аргументы")

            # Проверяем наличие return
            # Ищем return внутри тела run (после def run)
            run_idx = source.find('def run(')
            if run_idx == -1:
                run_idx = source.find('def run (')
            if run_idx >= 0:
                run_body = source[run_idx:]
                if 'return' not in run_body:
                    errors.append("Функция run() не содержит return. Должна возвращать dict.")

            # Проверяем заглушки
            body_lines = []
            in_run = False
            for line in source.split('\n'):
                stripped = line.strip()
                if stripped.startswith('def run(') or stripped.startswith('def run ('):
                    in_run = True
                    continue
                if in_run:
                    if stripped and not stripped.startswith('#') \
                and not stripped.startswith('"""') \
                and not stripped.startswith("'''"):
                        body_lines.append(stripped)
                    # Если новый def — конец run()
                    if stripped.startswith('def ') and not stripped.startswith('def run'):
                        in_run = False
            significant = [line for line in body_lines if line not in ('pass', '') and not line.startswith('#')]
            if len(significant) < self._PLUGIN_MIN_BODY_LINES:
                warnings.append(
                    f"Тело run() слишком короткое"
            f" ({len(significant)} значимых строк, мин. {self._PLUGIN_MIN_BODY_LINES})."
            " "
                    f"Возможно это заглушка."
                )
            for stub in self._PLUGIN_STUB_RETURNS:
                if any(stub in line for line in body_lines):
                    if len(significant) <= 1:
                        warnings.append(f"run() содержит только заглушку: {stub}")
                        break

        # ── 5. Дескрипторы (качество) ──
        desc_warnings = self._validate_descriptors(info, name)
        warnings.extend(desc_warnings)

        # ── Итог ──
        valid = len(errors) == 0
        result = {
            "success": True,
            "valid": valid,
            "name": name,
            "layer": info.get("layer", "unknown"),
            "errors": errors,
            "warnings": warnings,
            "total_lines": len(source.split('\n')),
        }

        if valid and not warnings:
            result["summary"] = f"✅ Плагин '{name}' полностью валиден."
        elif valid:
            result["summary"] = f"⚠️ Плагин '{name}' работоспособен, но есть {len(warnings)} предупреждений."
        else:
            result["summary"] = f"❌ Плагин '{name}' невалиден: {len(errors)} ошибок, {len(warnings)} предупреждений."

        return result

    def _plugin_reset(self, **kwargs):
        """Сбросить extension-плагин к base-версии.

        Удаляет extension-файл и восстанавливает неизменяемую base-версию.
        Используй, если плагин сломан после редактирования.

        Параметры:
            name: Имя плагина (TOOL_NAME) для сброса
        """
        name = kwargs.get("name", "").strip()
        if not name:
            # Показать плагины, у которых есть base
            resetable = [n for n in self.plugin_loader.names
                         if self.plugin_loader.has_base(n)]
            return {"success": False, "error": "Нужен аргумент name",
                    "resetable_plugins": resetable}

        result = self.plugin_loader.reset_to_base(name)
        if result.get("success"):
            # Перерегистрируем плагины в _registry
            old_keys = [k for k in self._registry if k.startswith("plugin:")]
            for k in old_keys:
                del self._registry[k]
            self._register_plugins()
        return result

    def _plugin_layers(self, **kwargs):
        """Показать слои (base/extension) всех плагинов.

        Для каждого плагина: текущий слой, наличие base и extension версий.
        """
        return {
            "success": True,
            "layers": self.plugin_loader.list_layers(),
        }

    # ────────────────────────────────────────────────
    #  M2.4: Channel adapter generator
    # ────────────────────────────────────────────────

    def _channel_adapter_create(self, **kwargs):
        """Создать плагин-адаптер канала из спецификации.

        В отличие от plugin_create, генерирует полноценный CHANNEL_ADAPTER
        плагин: CHANNEL_KEY/TYPE/TITLE, класс адаптера, create_channel_adapter
        factory, stubs для fetch_events/execute. Применяется Koan по запросам
        "подключи мне X" / "напиши адаптер для Y".

        Параметры:
            name              — snake_case, начинается с channel_adapter_
            channel_key       — '<type>:<variant>', например 'mastodon:main'
            channel_title     — человеко-читаемое имя
            channel_type      — snake_case тип
            channel_category  — messaging | feeds | email | social | resources
            channel_icon      — эмодзи
            description       — описание плагина (TOOL_DESCRIPTION)
            can_fetch         — bool (default True)
            can_send          — bool (default False)
            needs_auth        — bool (default False)
            tool_args         — dict {arg: описание} для одноразовых вызовов
            tags              — list[str], авто-добавляется ['channel','adapter',channel_type]
            fetch_body        — (опц.) тело fetch_events, должен собрать events/next_cursor
            send_body         — (опц.) тело execute('send'), должен выставить _send_result
            instructions      — (опц.) содержимое TOOL_INSTRUCTIONS
        """
        from channel_adapter_skeleton import build_channel_adapter_plugin, SpecError

        spec = dict(kwargs)
        # Позволяем вложенный dict в args — normalize ключей.
        name = (spec.get("name") or "").strip()
        if name and not name.startswith("channel_adapter_"):
            return {
                "success": False,
                "error": (
                    f"Имя '{name}' должно начинаться с 'channel_adapter_' "
                    "(например: channel_adapter_mastodon)"
                ),
            }
        if self.plugin_loader.has_plugin(name):
            return {
                "success": False,
                "error": f"Плагин '{name}' уже существует. Удали (plugin_remove) или выбери другое имя.",
            }

        try:
            code = build_channel_adapter_plugin(spec)
        except SpecError as e:
            return {"success": False, "error": f"Невалидная спецификация: {e}"}
        except Exception as e:
            return {"success": False, "error": f"Ошибка генерации: {e}"}

        # Синтаксический сэнити-чек сгенерированного файла.
        try:
            compile(code, f"{name}.py", "exec")
        except SyntaxError as e:
            return {
                "success": False,
                "error": (
                    f"Сгенерированный код не проходит компиляцию: {e.msg} "
                    f"(строка {e.lineno}). Проверь fetch_body/send_body — "
                    "они должны быть корректным Python без def/class на верхнем уровне."
                ),
            }

        # Пишем в extension-плагины.
        plugin_path = Path(self.plugins_dir) / f"{name}.py"
        try:
            plugin_path.write_text(code, encoding="utf-8")
        except Exception as e:
            return {"success": False, "error": f"Ошибка записи файла: {e}"}

        # Проверяем что плагин грузится и содержит channel_adapter-метаданные.
        try:
            test_plugin = self.plugin_loader._load_file(plugin_path)
        except Exception as e:
            plugin_path.unlink(missing_ok=True)
            return {"success": False, "error": f"Ошибка загрузки плагина: {e}. Файл удалён."}

        if not test_plugin or not test_plugin.get("channel_adapter"):
            plugin_path.unlink(missing_ok=True)
            return {
                "success": False,
                "error": "Плагин загружен, но CHANNEL_ADAPTER не обнаружен. Файл удалён.",
            }

        # Перезагружаем plugin_loader и регистрируем адаптеры.
        self.plugin_loader.reload()
        old_keys = [k for k in self._registry if k.startswith("plugin:")]
        for k in old_keys:
            del self._registry[k]
        self._register_plugins()

        registered_adapter = False
        try:
            channel_registry = getattr(self, "channel_registry", None)
            channel_store = getattr(self, "channel_store", None)
            if channel_registry is not None and channel_store is not None:
                self.plugin_loader.register_channel_adapters(channel_registry, channel_store)
                registered_adapter = True
        except Exception as e:
            log.warn("plugins", f"channel_adapter_create: регистрация адаптера '{name}' отложена: {e}")

        # Инструкция .md (если передана).
        md_path = Path(self.plugins_dir) / f"{name}.md"
        instruction_md = (kwargs.get("instruction_md") or "").strip()
        if instruction_md:
            try:
                md_path.write_text(instruction_md, encoding="utf-8")
            except Exception:
                pass

        log.ok("plugins", f"Channel adapter создан: {name} ({spec.get('channel_key')})")

        return {
            "success": True,
            "plugin_name": name,
            "tool_name": f"plugin:{name}",
            "channel_key": spec.get("channel_key"),
            "file": str(plugin_path),
            "registered_in_registry": registered_adapter,
            "message": (
                f"Channel adapter '{name}' создан. "
                f"CHANNEL_KEY={spec.get('channel_key')}. "
                "Дополни fetch_body/send_body через plugin_edit если остались TODO."
            ),
        }
