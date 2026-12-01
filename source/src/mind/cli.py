"""
Koan CLI - Интерфейс командной строки для сознания Koan.

Использование:
    python cli.py              # Интерактивный режим
    python cli.py compile file.koan
    python cli.py analyze file.koan
    python cli.py think "вопрос"
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from difflib import get_close_matches


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Koan CLI - интерфейс командной строки для сознания Koan",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры:
  python cli.py                    # Интерактивный режим
  python cli.py status             # Проверить статус
  python cli.py gui                # Веб-интерфейс на порту 3000
  python cli.py gui --port 8080   # Веб-интерфейс на порту 8080
  python cli.py compile main.koan  # Скомпилировать файл
  python cli.py think "Что такое рекурсия?"
        """
    )

    parser.add_argument("command", nargs="?",
                        help="Команда (app, gui, popup, compile, analyze, think, status, diag, reset-flags, seed-mvp)")
    parser.add_argument("args", nargs="*", help="Аргументы команды")
    parser.add_argument("-v", "--version", action="version", version="Koan CLI v0.1")
    parser.add_argument("--port", type=int, default=3000, help="Порт для GUI (default: 3000)")
    parser.add_argument("--no-browser", action="store_true", help="Не открывать браузер (GUI)")
    parser.add_argument("--allow-lan", action="store_true",
                        help="GUI: слушать 0.0.0.0 с токеном сессии "
                             "(по умолчанию только 127.0.0.1; то же — KOAN_GUI_ALLOW_LAN=1)")
    parser.add_argument("--data-root", default="", help="Data root for diag")
    parser.add_argument("--output", default="", help="Output zip path for diag")
    parser.add_argument("--json", action="store_true", help="Print diag result as JSON")

    return parser.parse_args()


def _admit_cli_startup(parsed: argparse.Namespace) -> None:
    # These commands do not instantiate KoanConsciousness.
    if parsed.command not in {"diag", "reset-flags", "seed-mvp", "meeting_transcribe", "popup"}:
        from single_instance import require_single_instance

        require_single_instance()


if __name__ == "__main__":
    _launch_args = _parse_args()
    _admit_cli_startup(_launch_args)


if getattr(sys, "frozen", False):
    # Общие пакеты ядра (recording_format) в exe не входят: они лежат файлами в
    # build/source/src, откуда их берут и ядро, и тело (ARCH-3437 С3, Q-163 а).
    import instruments_path
    instruments_path.ensure_shared_source_on_path()
    # Активная сборка каждого базового проекта проверяется по манифесту; сломанная возвращается к
    # базовой копии из build/instruments/base, причина — в журнал (ARCH-3437 С15, Q-167 а).
    try:
        import project_activation
        project_activation.ensure_active()
    except Exception:
        pass

# Import the runtime only after the startup guard and frozen path setup.
from api.consciousness import KoanConsciousness  # noqa: E402
from logger import log, _safe_print  # noqa: E402
from subprocess_utf8 import patch_subprocess_text_encoding  # noqa: E402


def _enable_ansi_colors():
    """Включить поддержку ANSI-цветов и UTF-8 в Windows CMD."""
    if os.name == 'nt':
        # Переключаем консоль на UTF-8
        try:
            os.system("chcp 65001 > nul 2>&1")
        except Exception:
            pass

        # Переключаем stdout/stderr на UTF-8
        try:
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass

        # Включаем ANSI escape-коды
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # STD_OUTPUT_HANDLE = -11
            handle = kernel32.GetStdHandle(-11)
            # Получаем текущий режим
            mode = ctypes.c_ulong()
            kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass


_enable_ansi_colors()


patch_subprocess_text_encoding()


def _default_cli_repo_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path.cwd().resolve()


def _default_cli_data_root() -> Path:
    override = os.environ.get("KOAN_DATA_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, 'frozen', False):
        exe_dir = Path(sys.executable).resolve().parent
        packaged_data = exe_dir / "data"
        legacy_build_data = exe_dir.parent.parent / "data"
        if packaged_data.exists() or not legacy_build_data.exists():
            return packaged_data
        return legacy_build_data

    cwd = Path.cwd().resolve()
    if cwd.name == "mind" and (cwd.parent / "data").exists():
        return cwd.parent / "data"
    if (cwd / "data").exists() and (cwd / "mind").is_dir():
        return cwd / "data"
    if (cwd / "source" / "src" / "mind").is_dir():
        return cwd / "source" / "src" / "data"
    return cwd / "data"


def _default_diag_output_path() -> Path:
    user_root = Path(os.environ.get("USERPROFILE") or Path.home()).expanduser()
    desktop = user_root / "Desktop"
    base = desktop if desktop.exists() else user_root
    timestamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    return base / f"koan-diag-{timestamp}.zip"


def _parse_diag_args(
    args: list[str],
    *,
    data_root: str | Path | None = None,
    output_path: str | Path | None = None,
    json_output: bool = False,
) -> dict:
    parsed = {
        "data_root": Path(data_root) if data_root not in (None, "") else _default_cli_data_root(),
        "output_path": Path(output_path) if output_path not in (None, "") else None,
        "json_output": bool(json_output),
    }
    i = 0
    while i < len(args):
        item = args[i]
        if item in {"--data-root", "-d"}:
            if i + 1 >= len(args):
                raise ValueError("--data-root requires a path")
            parsed["data_root"] = Path(args[i + 1])
            i += 2
        elif item.startswith("--data-root="):
            parsed["data_root"] = Path(item.split("=", 1)[1])
            i += 1
        elif item in {"--output", "-o"}:
            if i + 1 >= len(args):
                raise ValueError("--output requires a path")
            parsed["output_path"] = Path(args[i + 1])
            i += 2
        elif item.startswith("--output="):
            parsed["output_path"] = Path(item.split("=", 1)[1])
            i += 1
        elif item == "--json":
            parsed["json_output"] = True
            i += 1
        elif item.startswith("-"):
            raise ValueError(f"unknown diag option: {item}")
        elif parsed["output_path"] is None:
            parsed["output_path"] = Path(item)
            i += 1
        else:
            raise ValueError(f"unexpected diag argument: {item}")
    if parsed["output_path"] is None:
        parsed["output_path"] = _default_diag_output_path()
    return parsed


def run_diag_command(
    args: list[str] | None = None,
    *,
    data_root: str | Path | None = None,
    output_path: str | Path | None = None,
    json_output: bool = False,
    repo_root: str | Path | None = None,
) -> int:
    try:
        options = _parse_diag_args(
            list(args or []),
            data_root=data_root,
            output_path=output_path,
            json_output=json_output,
        )
        from diagnostics_bundle import build_diagnostics_bundle, assert_diagnostics_bundle_clean

        bundle = build_diagnostics_bundle(
            options["data_root"],
            output_path=options["output_path"],
            repo_root=Path(repo_root) if repo_root not in (None, "") else _default_cli_repo_root(),
        )
        scan = assert_diagnostics_bundle_clean(bundle["path"])
        result = {**bundle, "pii_scan": scan}
        if options["json_output"]:
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        else:
            print(f"Diagnostics bundle: {result['path']}")
            print(f"  schema: {result['schema']}")
            print(f"  sha256: {result['sha256']}")
            print(f"  size_bytes: {result['size_bytes']}")
            print(f"  entries: {len(result.get('entries', []))}")
            print(f"  pii_hits: {scan.get('match_count', 0)}")
        return 0
    except Exception as exc:
        if json_output or "--json" in set(args or []):
            print(json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False, sort_keys=True))
        else:
            print(f"[!] Diagnostics bundle failed: {exc}")
        return 1


class KoanCLI:
    """Интерфейс командной строки для Koan."""

    BANNER = r"""
    ╔═══════════════════════════════════════════════════════════╗
    ║                                                           ║
    ║   ██╗  ██╗ ██████╗  █████╗ ███╗   ██╗                     ║
    ║   ██║ ██╔╝██╔═══██╗██╔══██╗████╗  ██║                     ║
    ║   █████╔╝ ██║   ██║███████║██╔██╗ ██║                     ║
    ║   ██╔═██╗ ██║   ██║██╔══██║██║╚██╗██║                     ║
    ║   ██║  ██╗╚██████╔╝██║  ██║██║ ╚████║                     ║
    ║   ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝                     ║
    ║                                                           ║
    ║   Consciousness v0.1 | Qwen 3.5 | Ollama                  ║
    ╚═══════════════════════════════════════════════════════════╝
    """

    COMMANDS = {
        "help":     "Показать справку",
        "status":   "Проверить статус сознания",
        "focus":    "Фокус на контексте: focus <тема>",
        "unfocus":  "Выйти из контекста (вверх)",
        "contexts": "Список всех контекстов",
        "recap":    "Вспомнить что было в текущем контексте",
        "note":     "Добавить заметку: note <текст>",
        "notes":    "Показать заметки контекста",
        "history":  "Показать историю контекста",
        "compile":  "Скомпилировать файл: compile <file.koan>",
        "analyze":  "Анализировать код: analyze <file.koan>",
        "optimize": "Оптимизировать: optimize <file.koan> [level]",
        "think":    "Задать вопрос: think <вопрос>",
        "memory":   "Показать память: memory [id]",
        "memories": "Список всех файлов памяти",
        "projects": "Реестр проектов (статусы, очистка)",
        "plugins":  "Плагины: plugins [reload]",
        "tasks":    "Стек задач: tasks [add <описание>] [clear]",
        "selftest": "Диагностика всех подсистем",
        "assess":   "Оценка ситуации и здоровья системы",
        "goals":    "Цели улучшения: goals [add <текст>] [done <id>]",
        "journal":  "Журнал интроспекции: journal [category]",
        "tool":     "Вызвать инструмент: tool <имя> [аргументы]",
        "tools":    "Список инструментов",
        "tree":     "Дерево файлов: tree [путь]",
        "ls":       "Список файлов: ls [путь]",
        "cat":      "Прочитать файл: cat <путь>",
        "grep":     "Поиск: grep <паттерн> [путь]",
        "run":      "Запустить команду: run <команда>",
        "reflect":  "Размышления: reflect [on|off|list|stats|get <id>|del <id>]",
        "gui":      "Веб-интерфейс: gui [--port 3000] [--no-browser] [--allow-lan]",
        "app":      "Десктоп-приложение: app [--port 3000]",
        "popup":    "Всплывающее окно поверх всех: popup [--port 3000]",
        "diag":     "Diagnostics bundle: diag [--data-root path] [--output zip]",
        "clear":    "Очистить экран",
        "exit":     "Выход",
    }

    def __init__(self):
        self.mind: KoanConsciousness = None
        self.running = True

    def connect(self) -> bool:
        """Подключение к сознанию."""
        try:
            self.mind = KoanConsciousness()
            return self.mind.is_alive()
        except Exception as e:
            print(f"[!] Ошибка подключения: {e}")
            return False

    def print_banner(self):
        """Вывод баннера."""
        print("\033[96m" + self.BANNER + "\033[0m")

    def print_help(self):
        """Вывод справки."""
        print("\n  Доступные команды:\n")
        for cmd, desc in self.COMMANDS.items():
            print(f"    \033[93m{cmd:12}\033[0m {desc}")
        print()

    def print_status(self):
        """Проверка статуса."""
        if self.mind and self.mind.is_alive():
            _safe_print("\n  \033[92m✓ Сознание активно\033[0m")
            _safe_print(f"    Модель: {self.mind.model}")
            _safe_print(f"    Сервер: {self.mind.base_url}\n")
        else:
            _safe_print("\n  \033[91m✗ Сознание недоступно\033[0m")
            _safe_print("    Запустите: ollama serve\n")

    def cmd_diag(self, args: list):
        """Build the PM5 diagnostics bundle without starting a chat loop."""
        run_diag_command(args)

    def cmd_compile(self, args: list):
        """Компиляция файла."""
        if not args:
            print("  [!] Укажите файл: compile <file.koan>")
            return

        filepath = Path(args[0])
        if not filepath.exists():
            print(f"  [!] Файл не найден: {filepath}")
            return

        print(f"  [*] Компиляция {filepath}...")
        source = filepath.read_text(encoding='utf-8')
        result = self.mind.compile(source)

        if result.get("success"):
            _safe_print("  \033[92m[✓] Компиляция успешна\033[0m")
            if result.get("output"):
                _safe_print(f"  Выход: {result['output']}")
        else:
            _safe_print("  \033[91m[✗] Ошибка компиляции\033[0m")
            for err in result.get("errors", []):
                print(f"      {err}")

    def cmd_analyze(self, args: list):
        """Анализ файла."""
        if not args:
            print("  [!] Укажите файл: analyze <file.koan>")
            return

        filepath = Path(args[0])
        if not filepath.exists():
            print(f"  [!] Файл не найден: {filepath}")
            return

        print(f"  [*] Анализ {filepath}...")
        source = filepath.read_text(encoding='utf-8')
        result = self.mind.analyze(source)

        issues = result.get("issues", [])
        if not issues:
            _safe_print("  \033[92m[✓] Проблем не найдено\033[0m")
        else:
            print(f"  Найдено проблем: {len(issues)}")
            for issue in issues:
                severity = issue.get("severity", "INFO")
                color = {"ERROR": "91", "WARNING": "93", "INFO": "94"}.get(severity, "0")
                print(f"    \033[{color}m[{severity}]\033[0m {issue.get('message')}")

    def cmd_think(self, args: list):
        """Свободный вопрос к сознанию."""
        if not args:
            print("  [!] Задайте вопрос: think <вопрос>")
            return

        query = " ".join(args)
        print(f"  [*] Думаю над: {query}\n")
        print("  \033[96m", end="")

        # Стриминг — ответ выводится по мере генерации
        self.mind.think(query, stream=True)

        print("\033[0m")

    def cmd_optimize(self, args: list):
        """Оптимизация кода."""
        if not args:
            print("  [!] Укажите файл: optimize <file.koan> [O0|O1|O2|O3]")
            return

        filepath = Path(args[0])
        level = args[1] if len(args) > 1 else "O2"

        if not filepath.exists():
            print(f"  [!] Файл не найден: {filepath}")
            return

        print(f"  [*] Оптимизация {filepath} (уровень {level})...")
        source = filepath.read_text(encoding='utf-8')

        # Сначала компилируем для получения AST
        compiled = self.mind.compile(source)
        if not compiled.get("success"):
            print("  [!] Сначала исправьте ошибки компиляции")
            return

        ast = compiled.get("ast", {})
        result = self.mind.optimize(ast, level)

        improvements = result.get("improvements", [])
        _safe_print("  \033[92m[✓] Оптимизация завершена\033[0m")
        for imp in improvements:
            _safe_print(f"    • {imp}")

    def cmd_gui(self, args: list):
        """Запуск веб-интерфейса GUI."""
        port = 3000
        no_browser = False
        allow_lan = False  # LAN-доступ выключен по умолчанию (ARCH-1533); env KOAN_GUI_ALLOW_LAN=1 читает start_gui
        i = 0
        while i < len(args):
            if args[i] == "--port" and i + 1 < len(args):
                try:
                    port = int(args[i + 1])
                except ValueError:
                    pass
                i += 2
            elif args[i] == "--no-browser":
                no_browser = True
                i += 1
            elif args[i] == "--allow-lan":
                allow_lan = True
                i += 1
            else:
                i += 1

        # Останавливаем CLI-размышления перед запуском GUI
        if self.mind:
            self.mind.tools.reflections.stop()

        from gui_server import start_gui
        start_gui(port=port, no_browser=no_browser, workspace=self.mind.tools.workspace if self.mind else None,  # type: ignore[arg-type]
                  allow_lan=allow_lan)

    def cmd_app(self, args: list):
        """Запуск десктоп-приложения (нативное окно без браузера)."""
        port = 0
        i = 0
        while i < len(args):
            if args[i] == "--port" and i + 1 < len(args):
                try:
                    port = int(args[i + 1])
                except ValueError:
                    pass
                i += 2
            else:
                i += 1

        # Останавливаем CLI-размышления перед запуском GUI
        if self.mind:
            self.mind.tools.reflections.stop()

        from gui_app import start_app
        start_app(port=port, workspace=self.mind.tools.workspace if self.mind else None)  # type: ignore[arg-type]

    def cmd_popup(self, args: list):
        """Запуск всплывающего PyQt-окна поверх всех.

        Подключается к /api/chat уже запущенного GUI-сервера.
        """
        port = 3000
        i = 0
        while i < len(args):
            if args[i] == "--port" and i + 1 < len(args):
                try:
                    port = int(args[i + 1])
                except ValueError:
                    pass
                i += 2
            else:
                i += 1

        from desktop_popup import run_popup
        run_popup(port=port)

    def cmd_memory(self, args: list):
        """Показать содержимое файла памяти."""
        if not args:
            # Показать список памятей
            self.cmd_memories()
            return

        memory_id = args[0]
        text = self.mind.memory.get_memory_for_prompt(memory_id)
        print(f"\n{text}\n")

    def cmd_memories(self):
        """Список всех файлов памяти."""
        memories = self.mind.memory.list_memories()

        if not memories:
            print("\n  \033[93mПамять пуста\033[0m\n")
            return

        print("\n  \033[95m[Файлы памяти]\033[0m\n")
        for m in memories:
            status_icon = {"planned": "📋", "in_progress": "🔄", "completed": "✅"}.get(m["status"], "⬜")
            complexity_color = {"low": "92", "medium": "93", "high": "91", "extreme": "95"}.get(m["complexity"], "0")

            _safe_print(f"  {status_icon} \033[96m{m['id']}\033[0m")
            _safe_print(f"      Задача: {m['task'][:60]}")
            _safe_print(
                f"      Прогресс: {m['progress']} | Сложность: "
                f"\033[{complexity_color}m{m['complexity']}\033[0m"
            )
            _safe_print()
        print(f"  Всего: {len(memories)} | memory <id> — подробнее\n")

    def cmd_projects(self, args: list):
        """Реестр проектов: просмотр и управление."""
        if args and args[0] == "clean":
            # Очистка незавершённых
            _safe_print("\n  \033[93m🗑 Очистка незавершённых проектов...\033[0m\n")
            self.mind.registry.sync(stream=True)
            removed = self.mind.registry.cleanup_stale(stream=True)
            if removed:
                print(f"\n  Удалено: {len(removed)} проект(ов)\n")
            else:
                print("\n  Нечего удалять — всё чисто.\n")
            return

        if args and args[0] == "sync":
            # Принудительная синхронизация
            _safe_print("\n  \033[94m🔄 Синхронизация реестра...\033[0m\n")
            self.mind.registry.sync(stream=True)
            print()
            return

        # По умолчанию — показать реестр
        self.mind.registry.sync(stream=False)
        summary = self.mind.registry.get_summary()
        print("\n  \033[95m[Реестр проектов]\033[0m\n")
        print(f"  {summary}")
        print("\n  projects sync  — синхронизация с диском")
        print("  projects clean — удалить незавершённые\n")

    def cmd_focus(self, args: list):
        """Войти в контекст."""
        if not args:
            # Показать текущий фокус
            info = self.mind.context.get_focus()
            if info["active"]:
                print(f"\n  \033[95m[Контекст]\033[0m {' > '.join(info['path'])}")
                print(f"    Заметок: {info['notes_count']} | История: {info['history_count']}")
                print(f"    Последняя активность: {info['last_active']}\n")
            else:
                print("\n  Контекст не выбран. Используйте: focus <тема>\n")
            return

        topic = " ".join(args)
        result = self.mind.context.focus(topic)

        _safe_print(f"\n  \033[92m→\033[0m Контекст: \033[95m{' > '.join(result['path'])}\033[0m")
        if result.get("has_history"):
            print("    Есть история — используйте 'recap' чтобы вспомнить")
        if result.get("notes_count", 0) > 0:
            print(f"    Заметок: {result['notes_count']}")
        print()

    def cmd_unfocus(self):
        """Выйти из контекста."""
        result = self.mind.context.unfocus()

        if result.get("removed"):
            _safe_print(f"\n  \033[93m←\033[0m Вышел из: {result['removed']}")
            if result["path"]:
                print(f"    Теперь: \033[95m{' > '.join(result['path'])}\033[0m\n")
            else:
                print("    Контекст сброшен\n")
        else:
            print(f"\n  {result.get('message', 'Уже в корне')}\n")

    def cmd_contexts(self):
        """Список всех контекстов."""
        contexts = self.mind.context.list_contexts()

        if not contexts:
            print("\n  \033[93mНет сохранённых контекстов\033[0m\n")
            return

        print("\n  \033[95m[Контексты]\033[0m\n")
        for c in contexts:
            path_str = " > ".join(c.get("path", [c["topic"]]))
            print(f"    \033[96m{path_str}\033[0m")
            print(f"      Заметок: {c['notes']} | История: {c['history']} | Активен: {c['last_active'][:10]}")
        print()

    def cmd_recap(self):
        """Вспомнить что было в контексте."""
        text = self.mind.context.recap()
        print(f"\n{text}")

    def cmd_note(self, args: list):
        """Добавить заметку."""
        if not args:
            print("  [!] Укажите текст: note <заметка>")
            return

        note = " ".join(args)
        result = self.mind.context.add_note(note)

        if "error" in result:
            print(f"  [!] {result['error']}")
        else:
            _safe_print(f"  \033[92m✓\033[0m Заметка добавлена (всего: {result['notes_count']})")

    def cmd_notes(self):
        """Показать заметки контекста."""
        notes = self.mind.context.get_notes()

        if not notes:
            print("\n  \033[93mЗаметок нет\033[0m\n")
            return

        print("\n  \033[95m[Заметки]\033[0m\n")
        for n in notes:
            time_str = n["time"][:16].replace("T", " ")
            print(f"    \033[90m{time_str}\033[0m {n['text']}")
        print()

    def cmd_history(self, args: list):
        """Показать историю контекста."""
        limit = int(args[0]) if args and args[0].isdigit() else 10
        history = self.mind.context.get_history(limit)

        if not history:
            print("\n  \033[93mИстория пуста\033[0m\n")
            return

        print(f"\n  \033[95m[История]\033[0m (последние {len(history)})\n")
        for h in history:
            role = "👤" if h["role"] == "user" else "🤖"
            time_str = h["time"][:16].replace("T", " ")
            msg = h["message"][:150]
            print(f"    {role} \033[90m{time_str}\033[0m {msg}")
        print()

    def cmd_tool(self, args: list):
        """Прямой вызов инструмента."""
        if not args:
            print("  [!] Укажите инструмент: tool <имя> [аргументы]")
            return

        import json as _json
        tool_name = args[0]
        kwargs = {}

        # Парсим аргументы: key=value
        for arg in args[1:]:
            if "=" in arg:
                key, val = arg.split("=", 1)
                kwargs[key] = val
            else:
                kwargs["path"] = arg

        result = self.mind.use_tool(tool_name, **kwargs)
        print(f"  {_json.dumps(result, ensure_ascii=False, indent=2)}")

    def cmd_tools(self):
        """Показать список инструментов."""
        print("\n  Доступные инструменты:\n")
        for name, desc in self.mind.tools.list_tools().items():
            print(f"    \033[93m{name:20}\033[0m {desc}")
        print()

    def cmd_plugins(self, args: list):
        """Управление плагинами."""
        if args and args[0] == "reload":
            count = self.mind.tools.reload_plugins()
            instr = self.mind.tools.plugin_loader.instruction_count
            _safe_print(f"\n  \033[94m\U0001F50C Перезагружено: {count} плагин(ов), {instr} инструкций\033[0m\n")
            return

        plugins = self.mind.tools.plugin_loader.get_all_info()
        instructions = self.mind.tools.plugin_loader.list_instructions()

        if not plugins and not instructions:
            print("\n  \033[93mПлагины и инструкции не загружены\033[0m")
            print(f"  Папка: {self.mind.tools.plugins_dir}")
            print("  Создай плагин: 'сделай плагин для ...'\n")
            return

        if plugins:
            plugin_count = sum(1 for p in plugins if not p.get('standalone_instruction'))
            print(f"\n  \033[95m[\U0001F50C Плагины]\033[0m ({plugin_count} шт.)\n")
            for p in plugins:
                if p.get('standalone_instruction'):
                    continue
                _safe_print(f"    \033[93m{p['name']:20}\033[0m {p['description']}")
                if p.get('args'):
                    for aname, adesc in p['args'].items():
                        _safe_print(f"      \033[90m{aname}: {adesc}\033[0m")
                instr_mark = " \033[94m[+инструкция]\033[0m" if p.get('has_instruction') else ""
                _safe_print(f"      \033[90mФайл: {p['filename']}{instr_mark}\033[0m")

        if instructions:
            print(f"\n  \033[95m[\U0001F4DC Инструкции]\033[0m ({len(instructions)} шт.)\n")
            for iname, preview in instructions.items():
                _safe_print(f"    \033[93m{iname:20}\033[0m {preview}")

        print("\n  plugins reload — перезагрузить\n")

    def cmd_tasks(self, args: list):
        """Управление стеком задач."""
        ts = self.mind.tools.task_stack

        if not args:
            # Показать стек
            summary = ts.summary()
            tasks = ts.list_tasks()

            _safe_print("\n  \033[95m[📋 Стек задач]\033[0m")
            _safe_print(
                f"  pending: {summary['pending']} | in_progress: {summary['in_progress']}"
                f" | done: {summary['done']} | failed: {summary['failed']}\n"
            )

            if not tasks:
                _safe_print("  \033[90mСтек пуст\033[0m\n")
                return

            status_icons = {"pending": "⬜", "in_progress": "🔄", "done": "✅", "failed": "❌"}
            for t in tasks:
                icon = status_icons.get(t["status"], "❔")
                pri = f" [{t['priority']}]" if t.get("priority", "normal") != "normal" else ""
                src = f" ({t['source']})" if t.get("source") else ""
                title = t.get("title", t.get("description", ""))[:70]
                _safe_print(f"    {icon} #{t['id']}{pri}{src} {title}")
            print()
            return

        subcmd = args[0].lower()

        if subcmd == "add" and len(args) > 1:
            text = " ".join(args[1:])
            task = ts.add(text, source="user")
            _safe_print(f"\n  \033[92m✓ Задача #{task['id']} добавлена\033[0m\n")
        elif subcmd == "clear":
            removed = ts.clear_done()
            _safe_print(f"\n  \033[92m✓ Очищено {removed} завершённых задач\033[0m\n")
        else:
            _safe_print("\n  Использование:")
            _safe_print("    tasks             — показать стек")
            _safe_print("    tasks add <текст>  — добавить задачу")
            _safe_print("    tasks clear        — очистить завершённые\n")

    def cmd_selftest(self):
        """Диагностика всех подсистем."""
        _safe_print("\n  \033[95m[🪞 Диагностика]\033[0m\n")
        result = self.mind.tools.introspection.run_diagnostics()
        report = result.get("report", {})

        health = report.get("health", "unknown")
        health_colors = {"excellent": "92", "good": "92", "degraded": "93", "critical": "91", "unknown": "90"}
        hc = health_colors.get(health, "0")
        _safe_print(
            f"  Здоровье: \033[{hc}m{health.upper()}\033[0m"
            f" (✓{report.get('passed', 0)}"
            f" ⚠{report.get('warnings', 0)}"
            f" ✗{report.get('failed', 0)})\n"
        )

        for check in report.get("checks", []):
            status = check.get("status", "?")
            icon = {"ok": "\033[92m✓\033[0m", "warn": "\033[93m⚠\033[0m", "fail": "\033[91m✗\033[0m"}.get(status, "?")
            _safe_print(f"    {icon} {check.get('name', '?')}: {check.get('message', '')}")
        print()

    def cmd_assess(self):
        """Оценка ситуации."""
        _safe_print("\n  \033[95m[🪞 Оценка ситуации]\033[0m\n")
        result = self.mind.tools.introspection.assess_situation()
        assessment = result.get("assessment", {})

        score = assessment.get("health_score", 0)
        sc = "92" if score >= 80 else "93" if score >= 50 else "91"
        _safe_print(f"  Здоровье: \033[{sc}m{score}/100\033[0m\n")

        pending = assessment.get("pending_work", [])
        if pending:
            _safe_print("  Незавершённые дела:")
            for p in pending:
                _safe_print(f"    {p}")
            print()

        recs = assessment.get("recommendations", [])
        if recs:
            _safe_print("  Рекомендации:")
            for r in recs:
                _safe_print(f"    {r}")
            print()

    def cmd_goals(self, args: list):
        """Управление целями улучшения."""
        intro = self.mind.tools.introspection

        if not args:
            result = intro.list_goals(status="active")
            goals = result.get("goals", [])
            _safe_print(f"\n  \033[95m[🎯 Цели улучшения]\033[0m ({result.get('count', 0)} активных)\n")
            if not goals:
                _safe_print("  \033[90mНет активных целей\033[0m\n")
                return
            for g in goals:
                pri_icon = {"high": "🔴", "normal": "🟡", "low": "🟢"}.get(g.get("priority", "normal"), "⬜")
                _safe_print(f"    {pri_icon} #{g['id']} {g['title']}")
            print()
            return

        subcmd = args[0].lower()
        if subcmd == "add" and len(args) > 1:
            title = " ".join(args[1:])
            result = intro.add_goal(title)
            if result.get("success"):
                _safe_print(f"\n  \033[92m✓ Цель #{result['goal']['id']} создана\033[0m\n")
            else:
                _safe_print(f"\n  \033[91m✗ {result.get('error', '?')}\033[0m\n")
        elif subcmd == "done" and len(args) > 1:
            try:
                goal_id = int(args[1])
            except ValueError:
                _safe_print("\n  [!] id должен быть числом\n")
                return
            result_text = " ".join(args[2:]) if len(args) > 2 else ""
            result = intro.complete_goal(goal_id, result=result_text)
            if result.get("success"):
                _safe_print(f"\n  \033[92m✓ Цель #{goal_id} выполнена\033[0m\n")
            else:
                _safe_print(f"\n  \033[91m✗ {result.get('error', '?')}\033[0m\n")
        elif subcmd == "all":
            result = intro.list_goals()
            goals = result.get("goals", [])
            _safe_print(f"\n  \033[95m[🎯 Все цели]\033[0m ({result.get('count', 0)})\n")
            status_icons = {"active": "🎯", "done": "✅", "cancelled": "❌"}
            for g in goals:
                icon = status_icons.get(g.get("status", ""), "⬜")
                _safe_print(f"    {icon} #{g['id']} [{g.get('status', '?')}] {g['title']}")
            print()
        else:
            _safe_print("\n  Использование:")
            _safe_print("    goals             — активные цели")
            _safe_print("    goals add <текст>  — создать цель")
            _safe_print("    goals done <id>    — завершить цель")
            _safe_print("    goals all          — все цели\n")

    def cmd_journal(self, args: list):
        """Журнал интроспекции."""
        category = args[0] if args else None
        last_n = 20
        result = self.mind.tools.introspection.get_journal(last_n=last_n, category=category)  # type: ignore[arg-type]
        entries = result.get("entries", [])
        total = result.get("total", 0)

        cat_label = f" ({category})" if category else ""
        _safe_print(f"\n  \033[95m[📓 Журнал{cat_label}]\033[0m ({len(entries)} из {total})\n")

        if not entries:
            _safe_print("  \033[90mЖурнал пуст\033[0m\n")
            return

        cat_icons = {
            "diagnostics": "🩺", "reflection": "💭", "assessment": "📊",
            "decision": "🧭", "goal_created": "🎯", "goal_done": "✅",
            "insight": "💡", "task_completion": "📋",
        }
        for e in entries:
            icon = cat_icons.get(e.get("category", ""), "📝")
            time_str = e.get("time", "")[:16].replace("T", " ")
            _safe_print(f"    {icon} \033[90m{time_str}\033[0m {e.get('text', '')[:120]}")
        print()

    def cmd_reflect(self, args: list):
        """Управление размышлениями."""
        refl = self.mind.tools.reflections

        if not args:
            # Показать статус + последние размышления
            status = refl.get_status()
            state = "\033[92mвкл\033[0m" if status["enabled"] else "\033[91mвыкл\033[0m"
            mode_labels = {"reflect": "💭 думает...", "task": "⚡ выполняет задачу..."}
            mode_str = mode_labels.get(status.get("current_mode"), "")  # type: ignore[arg-type]
            active = f" ({mode_str})" if status["active"] and mode_str else ""
            _safe_print(f"\n  \033[95m[💭 Размышления]\033[0m {state}{active}")
            _safe_print(f"    Всего размышлений: {status['total_reflections']}")
            _safe_print(f"    Задач от размышлений: {status.get('pending_tasks', 0)} pending")
            _safe_print(f"    Idle: {status['idle_delay']}с | Пауза: {status['pause_between']}с")
            stats = status.get("stats", {})
            if any(v > 0 for v in stats.values()):
                _safe_print(f"    Сессия: {stats.get('reflections_generated', 0)} размышлений, "
                            f"{stats.get('plans_generated', 0)} планов, "
                            f"{stats.get('tasks_spawned', 0)} задач создано, "
                            f"{stats.get('tasks_completed', 0)} выполнено, "
                            f"{stats.get('tasks_failed', 0)} провалено")
            print()

            result = refl.list_reflections(last_n=10)
            items = result.get("items", [])
            if items:
                _safe_print("  Последние размышления:")
                for it in items:
                    q_icon = {"important": "🔴", "normal": "🟡", "minor": "⚪"}.get(it["quality"], "🟡")
                    task_mark = f" → 📋#{it['spawned_task']}" if it.get("spawned_task") else ""
                    _safe_print(
                        f"    {q_icon} \033[90m#{it['id']}\033[0m"
                        f" [{it['category']}] {it['title'][:70]}{task_mark}"
                    )
                print()
            else:
                _safe_print("  \033[90mРазмышлений пока нет\033[0m\n")

            _safe_print("  Использование:")
            _safe_print("    reflect on         — включить")
            _safe_print("    reflect off        — выключить")
            _safe_print("    reflect list [cat]  — список (фильтр по категории)")
            _safe_print("    reflect stats      — статистика по категориям")
            _safe_print("    reflect get <id>   — прочитать размышление")
            _safe_print("    reflect del <id>   — удалить")
            _safe_print("    reflect search <q> — поиск\n")
            return

        sub = args[0].lower()

        if sub == "on":
            refl.enabled = True
            refl.start()
            _safe_print("\n  \033[92m[✓] Размышления включены\033[0m\n")

        elif sub == "off":
            refl.stop()
            refl.enabled = False
            _safe_print("\n  \033[93m[✓] Размышления выключены\033[0m\n")

        elif sub == "list":
            cat = args[1] if len(args) > 1 else None
            result = refl.list_reflections(category=cat, last_n=30)
            items = result.get("items", [])
            total = result.get("total", 0)
            cat_label = f" ({cat})" if cat else ""
            _safe_print(f"\n  \033[95m[💭 Размышления{cat_label}]\033[0m ({len(items)} из {total})\n")
            if not items:
                _safe_print("  \033[90mНет размышлений\033[0m\n")
                return
            for it in items:
                q_icon = {"important": "🔴", "normal": "🟡", "minor": "⚪"}.get(it["quality"], "🟡")
                time_str = it.get("created", "")[:16].replace("T", " ")
                _safe_print(f"    {q_icon} \033[90m#{it['id']} {time_str}\033[0m [{it['category']}] {it['title'][:80]}")
            print()

        elif sub == "stats":
            result = refl.get_categories_stats()
            cats = result.get("categories", {})
            total = result.get("total", 0)
            _safe_print(f"\n  \033[95m[💭 Статистика размышлений]\033[0m (всего: {total})\n")
            if not cats:
                _safe_print("  \033[90mНет данных\033[0m\n")
                return
            for cat, count in sorted(cats.items(), key=lambda x: -x[1]):
                bar = "█" * min(count, 30)
                _safe_print(f"    {cat:20} {count:3} {bar}")
            print()

        elif sub == "get":
            if len(args) < 2:
                _safe_print("  [!] Укажите ID: reflect get <id>\n")
                return
            try:
                entry_id = int(args[1])
            except ValueError:
                _safe_print("  [!] ID должен быть числом\n")
                return
            result = refl.get_reflection(entry_id)
            if result.get("success"):
                entry = result.get("entry", {})
                data = entry.get("data", {})
                _safe_print(f"\n  \033[95m[💭 Размышление #{entry.get('id', '?')}]\033[0m")
                _safe_print(f"    Категория: {data.get('category', '?')}")
                _safe_print(f"    Оценка:    {data.get('quality', '?')}")
                _safe_print(f"    Создано:   {entry.get('created_at', '?')[:19]}")
                _safe_print(f"\n    {entry.get('title', '')}")
                desc = entry.get("description", "")
                if desc and desc != entry.get("title", ""):
                    _safe_print(f"\n    {desc}\n")
                else:
                    print()
            else:
                _safe_print(f"  [!] {result.get('error', 'Не найдено')}\n")

        elif sub == "del" or sub == "delete":
            if len(args) < 2:
                _safe_print("  [!] Укажите ID: reflect del <id>\n")
                return
            try:
                entry_id = int(args[1])
            except ValueError:
                _safe_print("  [!] ID должен быть числом\n")
                return
            result = refl.delete_reflection(entry_id)
            if result.get("success"):
                _safe_print(f"\n  \033[92m[✓] Размышление #{entry_id} удалено\033[0m\n")
            else:
                _safe_print(f"  [!] {result.get('error', 'Ошибка')}\n")

        elif sub == "search":
            query = " ".join(args[1:])
            if not query:
                _safe_print("  [!] Укажите запрос: reflect search <запрос>\n")
                return
            result = refl.search_reflections(query)
            items = result.get("results", result.get("items", []))
            _safe_print(f"\n  \033[95m[💭 Поиск: {query}]\033[0m ({len(items)} результатов)\n")
            for it in items:
                _safe_print(f"    \033[90m#{it.get('id', '?')}\033[0m {it.get('title', '')[:80]}")
            print()

        else:
            _safe_print(f"  [!] Неизвестная подкоманда: {sub}. Введите 'reflect' для справки.\n")

    def process_command(self, line: str):
        """Обработка команды."""
        parts = line.strip().split()
        if not parts:
            return

        cmd = parts[0].lower()
        args = parts[1:]

        if cmd == "exit" or cmd == "quit" or cmd == "q":
            self.running = False
            log.close()
            print("  До свидания!\n")
        elif cmd == "help" or cmd == "?":
            self.print_help()
        elif cmd == "status":
            self.print_status()
        elif cmd == "diag":
            self.cmd_diag(args)
        elif cmd == "clear" or cmd == "cls":
            print("\033[2J\033[H")
            self.print_banner()
        elif cmd == "focus":
            self.cmd_focus(args)
        elif cmd == "unfocus":
            self.cmd_unfocus()
        elif cmd == "contexts":
            self.cmd_contexts()
        elif cmd == "recap":
            self.cmd_recap()
        elif cmd == "note":
            self.cmd_note(args)
        elif cmd == "notes":
            self.cmd_notes()
        elif cmd == "history":
            self.cmd_history(args)
        elif cmd == "compile":
            self.cmd_compile(args)
        elif cmd == "analyze":
            self.cmd_analyze(args)
        elif cmd == "optimize":
            self.cmd_optimize(args)
        elif cmd == "think":
            self.cmd_think(args)
        elif cmd == "memory":
            self.cmd_memory(args)
        elif cmd == "memories":
            self.cmd_memories()
        elif cmd == "projects":
            self.cmd_projects(args)
        elif cmd == "plugins":
            self.cmd_plugins(args)
        elif cmd == "tasks":
            self.cmd_tasks(args)
        elif cmd == "selftest" or cmd == "диагностика":
            self.cmd_selftest()
        elif cmd == "assess" or cmd == "оценка":
            self.cmd_assess()
        elif cmd == "goals" or cmd == "цели":
            self.cmd_goals(args)
        elif cmd == "journal" or cmd == "журнал":
            self.cmd_journal(args)
        elif cmd == "reflect" or cmd == "размышления":
            self.cmd_reflect(args)
        elif cmd == "tool":
            self.cmd_tool(args)
        elif cmd == "tools":
            self.cmd_tools()
        elif cmd == "tree":
            path = args[0] if args else "."
            print(self.mind.tools.file.tree(path))
        elif cmd == "ls":
            path = args[0] if args else "."
            result = self.mind.tools.file.list_dir(path)
            if result["success"]:
                for item in result["items"]:
                    icon = "📁" if item["type"] == "dir" else "📄"
                    print(f"  {icon} {item['name']}")
            else:
                print(f"  [!] {result['error']}")
        elif cmd == "cat":
            if not args:
                print("  [!] Укажите файл: cat <путь>")
            else:
                result = self.mind.tools.file.read_file(args[0])
                if result["success"]:
                    print(result["content"])
                else:
                    print(f"  [!] {result['error']}")
        elif cmd == "grep":
            if not args:
                print("  [!] Укажите паттерн: grep <паттерн> [путь]")
            else:
                pattern = args[0]
                path = args[1] if len(args) > 1 else "."
                result = self.mind.tools.code.grep(pattern, path)
                if result["success"]:
                    for m in result["matches"]:
                        print(f"  \033[93m{m['file']}:{m['line']}\033[0m {m['text']}")
                    print(f"  Найдено: {result['count']}")
                else:
                    print(f"  [!] {result['error']}")
        elif cmd == "run":
            if not args:
                print("  [!] Укажите команду: run <команда>")
            else:
                command = " ".join(args)
                result = self.mind.tools.terminal.shell(command)
                if result["stdout"]:
                    print(result["stdout"])
                if result["stderr"]:
                    print(f"\033[91m{result['stderr']}\033[0m")
        elif cmd == "gui":
            self.cmd_gui(args)
        elif cmd == "app":
            self.cmd_app(args)
        elif cmd == "popup":
            self.cmd_popup(args)
        else:
            # Проверяем на опечатку: fuzzy match по известным командам
            close = get_close_matches(cmd, self.COMMANDS.keys(), n=1, cutoff=0.6)
            if close:
                _safe_print(
                    f"  \033[93m[?] Неизвестная команда '{cmd}'."
                    f" Возможно, вы имели в виду: {close[0]}\033[0m\n"
                )
            else:
                _safe_print(f"  \033[93m[?] Неизвестная команда '{cmd}'. Введите 'help' для списка команд.\033[0m\n")

    def interactive(self):
        """Интерактивный режим с фоновыми размышлениями при бездействии."""
        self.print_banner()

        if not self.connect():
            print("  \033[91m[!] Не удалось подключиться к сознанию\033[0m")
            print("  Запустите Ollama: ollama serve && ollama pull qwen3.5:9b  (она же vision-модель)\n")
            return

        print("  \033[92m[✓] Сознание активно\033[0m")
        print("  Введите 'help' для списка команд")
        print("  \033[90m💭 Размышления запустятся автоматически при бездействии\033[0m\n")

        # Запускаем фоновый поток размышлений
        reflections = self.mind.tools.reflections
        reflections.start()
        self.mind.tools.activity_monitor.start()

        while self.running:
            try:
                # Прерываем текущее размышление и даём пользователю ввести команду
                # Reflections loop продолжит отсчёт idle заново после resume
                reflections.interrupt()

                prompt_label = self.mind.context.get_focus().get("prompt_label", "koan")
                line = input(f"  \033[95m{prompt_label}>\033[0m ")

                # Пользователь ввёл команду — прерываем размышление (если ещё идёт)
                reflections.interrupt()

                if line.strip():
                    self.process_command(line)

            except KeyboardInterrupt:
                # Ctrl+C — если идёт размышление, просто прерываем его
                if reflections.is_active:
                    reflections.interrupt()
                    print("\n")
                    continue
                # Иначе — выходим
                print("\n")
                reflections.stop()
                self.mind.tools.activity_monitor.stop()
                log.close()
                self.running = False
            except EOFError:
                reflections.stop()
                self.mind.tools.activity_monitor.stop()
                log.close()
                self.running = False
            except Exception as e:
                log.error("cli", f"Ошибка: {e}")
                print(f"\n  \033[91m[!] Ошибка: {e}\033[0m")
                print("  Koan продолжает работу. Введите команду.\n")

    def run_single(self, command: str, args: list):
        """Выполнение одной команды."""
        if command == "diag":
            sys.exit(run_diag_command(args))

        if not self.connect():
            print("[!] Сознание недоступно")
            sys.exit(1)

        if command == "compile":
            self.cmd_compile(args)
        elif command == "analyze":
            self.cmd_analyze(args)
        elif command == "optimize":
            self.cmd_optimize(args)
        elif command == "think":
            self.cmd_think(args)
        elif command == "status":
            self.print_status()
        elif command == "gui":
            self.cmd_gui(args)
        else:
            print(f"[!] Неизвестная команда: {command}")


def main(parsed=None):
    if parsed is None:
        parsed = _parse_args()
    _admit_cli_startup(parsed)
    return _dispatch_cli(parsed)


def _dispatch_cli(parsed):
    if parsed.command == "diag":
        sys.exit(run_diag_command(
            parsed.args,
            data_root=parsed.data_root,
            output_path=parsed.output,
            json_output=parsed.json,
        ))

    if parsed.command == "reset-flags":
        # Reset every MVP-tracked flag to its built-in default. Used to
        # undo manual opt-outs. See feature_flags.DEFAULTS.
        from feature_flags import FeatureFlags, apply_mvp_profile, DEFAULTS
        if getattr(sys, 'frozen', False):
            _root = Path(sys.executable).parent.parent.parent / "data"
        else:
            _root = Path.cwd()
        if parsed.args:
            _root = Path(parsed.args[0])
        _root.mkdir(parents=True, exist_ok=True)
        flags = FeatureFlags(str(_root))
        diff = apply_mvp_profile(flags)
        print(f"Flags reset to defaults at {_root / '_config' / 'feature_flags.json'}")
        if not diff:
            print("  (no changes — already at defaults)")
        else:
            for key, change in diff.items():
                print(f"  {key}: {change['old']} -> {change['new']}")
        print(f"Total tracked flags: {len(DEFAULTS)}; changed: {len(diff)}")
        sys.exit(0)

    if parsed.command == "seed-mvp":
        # MVP-7: ensure required entity-types exist + seed one Default
        # hypothesis life_area when store is empty. Idempotent.
        from entity_store import EntityManager
        from mvp_bootstrap import (
            MVP_REQUIRED_TYPES,
            bootstrap_minimal,
            ensure_mvp_types,
        )
        if getattr(sys, 'frozen', False):
            _root = Path(sys.executable).parent.parent.parent / "data"
        else:
            _root = Path.cwd() / "data"
        if parsed.args:
            _root = Path(parsed.args[0])
        from core_store_owner import acquire_for_entities_dir
        _owner = acquire_for_entities_dir(_root)
        em = EntityManager(_owner.entities_dir)
        types_state = ensure_mvp_types(em)
        seed = bootstrap_minimal(em)
        print(f"MVP entity types ({len(MVP_REQUIRED_TYPES)} required) at {_root}:")
        for type_id, created in types_state.items():
            mark = "+" if created else "="
            print(f"  {mark} {type_id}")
        if seed.get("created_area_id"):
            print(f"Seed: created Default life_area id={seed['created_area_id']}")
        else:
            print(f"Seed: skipped (life_area count={seed.get('areas_existing', 0)})")
        sys.exit(0)

    if parsed.command == "meeting_transcribe":
        from audio.meeting_transcriber import (
            SUBPROCESS_ENV_KEY,
            transcribe_meeting_audio,
        )

        audio_path = parsed.args[0] if parsed.args else ""
        if not audio_path:
            print(json.dumps({
                "success": False,
                "reason": "no_audio",
                "error": "Audio path is required",
            }, ensure_ascii=False))
            sys.exit(2)

        result = transcribe_meeting_audio(
            audio_path,
            allow_subprocess=os.environ.get(SUBPROCESS_ENV_KEY) != "1",
        )
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(0 if result.get("success") else 1)

    cli = KoanCLI()

    if parsed.command:
        if parsed.command == "gui":
            # GUI: передаём аргументы напрямую
            cli.cmd_gui(["--port", str(parsed.port)] + (["--no-browser"] if parsed.no_browser else [])
                        + (["--allow-lan"] if parsed.allow_lan else []))
        elif parsed.command == "app":
            # Desktop app: нативное окно
            cli.cmd_app(["--port", str(parsed.port)])
        elif parsed.command == "popup":
            # Always-on-top попап
            cli.cmd_popup(["--port", str(parsed.port)])
        else:
            cli.run_single(parsed.command, parsed.args)
    else:
        # Frozen exe (koan.exe) без аргументов → app mode (нативное окно)
        # Dev-режим (python cli.py) без аргументов → interactive CLI
        if getattr(sys, 'frozen', False):
            cli.cmd_app(["--port", str(parsed.port)])
        else:
            cli.interactive()


if __name__ == "__main__":
    _dispatch_cli(_launch_args)
