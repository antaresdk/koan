"""
Koan Logger — Логирование процессов сознания.

Все модули используют этот логгер для вывода информации
о происходящих процессах в терминал И в лог-файлы.
KOAN_LOG_ROOT задаёт явный каталог журналов, в том числе при импорте модуля;
без него сохраняется выбор каталога исходников или установленной сборки.
"""

import os
import re
import sys
import atexit
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional


def _safe_print(*args, **kwargs):
    """Print с защитой от UnicodeEncodeError на Windows."""
    try:
        print(*args, **kwargs)
    except UnicodeEncodeError:
        safe_args = []
        for a in args:
            if isinstance(a, str):
                enc = sys.stdout.encoding or 'utf-8'
                safe_args.append(a.encode(enc, errors='replace').decode(enc, errors='replace'))
            else:
                safe_args.append(a)
        print(*safe_args, **kwargs)


# Цвета ANSI
class C:
    RESET   = "\033[0m"
    BOLD    = "\033[1m"
    DIM     = "\033[2m"

    RED     = "\033[91m"
    GREEN   = "\033[92m"
    YELLOW  = "\033[93m"
    BLUE    = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN    = "\033[96m"
    GRAY    = "\033[90m"
    WHITE   = "\033[97m"


# Regex для удаления ANSI-кодов из строки (для файлового лога)
_ANSI_RE = re.compile(r'\033\[[0-9;]*m')


def _strip_ansi(text: str) -> str:
    """Удалить все ANSI escape-последовательности из строки."""
    return _ANSI_RE.sub('', text)


# Иконки и цвета по модулям
MODULE_STYLES = {
    "mind":      ("🧠", C.CYAN),
    "ollama":    ("🔮", C.MAGENTA),
    "tools":     ("🔧", C.YELLOW),
    "planner":   ("📋", C.BLUE),
    "memory":    ("💾", C.GREEN),
    "context":   ("🎯", C.MAGENTA),
    "agent":     ("🤖", C.CYAN),
    "cli":       ("⌨️",  C.WHITE),
    "system":    ("⚙️",  C.GRAY),
}


# Максимальный размер лог-файла (5 МБ), после которого создаётся новый
MAX_LOG_SIZE = 5 * 1024 * 1024

# Максимальное количество лог-файлов (старые удаляются автоматически)
MAX_LOG_FILES = 20


class KoanLogger:
    """Центральный логгер сознания Koan."""

    _instance: Optional["KoanLogger"] = None
    _lock = threading.Lock()

    def __init__(self):
        self.enabled = True
        self.show_time = True
        self.indent = 2  # отступ слева в пробелах
        self.file_logging = True
        self._log_file = None
        self._log_dir = None
        self._init_file_logging()
        atexit.register(self.close)

    def __del__(self):
        self.close()

    def _init_file_logging(self):
        """Инициализация файлового логирования."""
        try:
            log_root = os.environ.get("KOAN_LOG_ROOT")
            # Определяем директорию для логов
            build = None
            if not log_root and not getattr(sys, 'frozen', False):
                try:
                    import instruments_path
                    build = instruments_path.build_root()
                except Exception:
                    build = None
            if getattr(sys, 'frozen', False):
                # Запущен как .exe: build/mind/koan/koan.exe → build/data/_logs
                base_dir = Path(sys.executable).parent.parent.parent / "data"
            elif build is not None:
                # Исходники ядра из сборки (тело в трее, ARCH-3437 С6): лог туда же, куда у koan.exe,
                # а не рядом с кодом в build/source/src/mind.
                base_dir = build / "data"
            else:
                # Запущен как скрипт Python — логи рядом с модулем (временно, до set_log_dir)
                base_dir = Path(__file__).parent

            self._log_dir = Path(log_root) if log_root else (
                base_dir / "_logs" if (getattr(sys, 'frozen', False) or build is not None)
                else base_dir / "logs"
            )
            self._log_dir.mkdir(parents=bool(log_root), exist_ok=True)

            # Открываем лог-файл с датой
            log_name = f"koan_{datetime.now().strftime('%Y-%m-%d')}.log"
            log_path = self._log_dir / log_name

            # Ротация: если файл слишком большой — добавляем суффикс
            if log_path.exists() and log_path.stat().st_size > MAX_LOG_SIZE:
                idx = 1
                while True:
                    rotated = self._log_dir / f"koan_{datetime.now().strftime('%Y-%m-%d')}_{idx}.log"
                    if not rotated.exists() or rotated.stat().st_size <= MAX_LOG_SIZE:
                        log_path = rotated
                        break
                    idx += 1

            self._log_file = open(log_path, "a", encoding="utf-8")
            self._write_to_file(f"\n{'='*60}")
            self._write_to_file(f"  Koan Session Started: {datetime.now().isoformat()}")
            self._write_to_file(f"{'='*60}\n")

            # Удаляем старые лог-файлы если превышен лимит
            self._cleanup_old_logs()
        except Exception:
            # Если не удалось создать лог — продолжаем без файла
            self.file_logging = False
            self._log_file = None

    def _cleanup_old_logs(self):
        """Удалить старые лог-файлы если их больше MAX_LOG_FILES."""
        if not self._log_dir:
            return
        try:
            log_files = sorted(self._log_dir.glob("koan_*.log"), key=lambda f: f.stat().st_mtime)
            if len(log_files) > MAX_LOG_FILES:
                for old_file in log_files[:len(log_files) - MAX_LOG_FILES]:
                    try:
                        old_file.unlink()
                    except Exception:
                        pass
        except Exception:
            pass

    def set_log_dir(self, new_dir: str):
        """Переключить логирование в другую директорию (workspace/_logs/).

        Вызывается после определения workspace, чтобы логи лежали
        вне директории сборки и переживали ребилд .exe.
        """
        new_path = Path(new_dir)
        if new_path == self._log_dir:
            return  # Уже туда пишем

        try:
            new_path.mkdir(parents=True, exist_ok=True)

            # Закрываем старый файл
            if self._log_file and not self._log_file.closed:
                self._write_to_file(f"  → Переключение логов в: {new_path}")
                try:
                    self._log_file.close()
                except Exception:
                    pass
                self._log_file = None

            # Открываем новый
            self._log_dir = new_path
            log_name = f"koan_{datetime.now().strftime('%Y-%m-%d')}.log"
            log_path = self._log_dir / log_name

            if log_path.exists() and log_path.stat().st_size > MAX_LOG_SIZE:
                idx = 1
                while True:
                    rotated = self._log_dir / f"koan_{datetime.now().strftime('%Y-%m-%d')}_{idx}.log"
                    if not rotated.exists() or rotated.stat().st_size <= MAX_LOG_SIZE:
                        log_path = rotated
                        break
                    idx += 1

            self._log_file = open(log_path, "a", encoding="utf-8")
            self.file_logging = True
            self._write_to_file(f"\n{'='*60}")
            self._write_to_file(f"  Logs relocated to workspace: {new_path}")
            self._write_to_file(f"  {datetime.now().isoformat()}")
            self._write_to_file(f"{'='*60}\n")
            self._cleanup_old_logs()
        except Exception:
            pass  # Если не удалось — продолжаем со старым файлом

    def _maybe_rotate_log_file(self):
        """Ротация во время сессии (иначе один koan_*.log может раздуваться)."""
        if not self._log_file or not self._log_dir:
            return
        try:
            name = Path(self._log_file.name)
            if name.exists() and name.stat().st_size <= MAX_LOG_SIZE:
                return
        except Exception:
            return
        try:
            self._log_file.close()
        except Exception:
            pass
        self._log_file = None
        date = datetime.now().strftime("%Y-%m-%d")
        idx = 1
        while True:
            candidate = self._log_dir / f"koan_{date}_{idx}.log"
            if not candidate.exists() or candidate.stat().st_size <= MAX_LOG_SIZE:
                self._log_file = open(candidate, "a", encoding="utf-8")
                self._log_file.write(
                    f"[{self._file_time()}] system   → Log rotated: {candidate.name}\n"
                )
                self._log_file.flush()
                break
            idx += 1
        self._cleanup_old_logs()

    def _write_to_file(self, text: str):
        """Записать строку в лог-файл (без ANSI-кодов)."""
        if not self.file_logging or self._log_file is None:
            return
        try:
            self._maybe_rotate_log_file()
            if self._log_file is None:
                return
            clean = _strip_ansi(text)
            self._log_file.write(clean + "\n")
            self._log_file.flush()
        except Exception:
            pass

    @classmethod
    def get(cls) -> "KoanLogger":
        """Singleton (потокобезопасный)."""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def _time_str(self) -> str:
        if not self.show_time:
            return ""
        return f"{C.GRAY}{datetime.now().strftime('%H:%M:%S')}{C.RESET} "

    def _file_time(self) -> str:
        """Полная метка времени для файлового лога."""
        return datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    def _prefix(self, module: str) -> str:
        icon, color = MODULE_STYLES.get(module, ("•", C.WHITE))
        return f"{' ' * self.indent}{self._time_str()}{icon} {color}{module:8}{C.RESET}"

    def _file_prefix(self, module: str) -> str:
        """Префикс для файлового лога (без цветов)."""
        icon, _ = MODULE_STYLES.get(module, ("•", ""))
        return f"[{self._file_time()}] {icon} {module:8}"

    def log(self, module: str, message: str):
        """Основной лог."""
        if not self.enabled:
            return
        line = f"{self._prefix(module)} {message}"
        _safe_print(line, flush=True)
        self._write_to_file(f"{self._file_prefix(module)} {message}")

    def action(self, module: str, action: str, detail: str = ""):
        """Лог действия: модуль выполняет что-то."""
        if not self.enabled:
            return
        detail_str = f" {C.GRAY}→ {detail}{C.RESET}" if detail else ""
        _safe_print(f"{self._prefix(module)} {C.BOLD}{action}{C.RESET}{detail_str}", flush=True)
        file_detail = f" → {detail}" if detail else ""
        self._write_to_file(f"{self._file_prefix(module)} [ACTION] {action}{file_detail}")

    def ok(self, module: str, message: str):
        """Успех."""
        if not self.enabled:
            return
        _safe_print(f"{self._prefix(module)} {C.GREEN}✓{C.RESET} {message}", flush=True)
        self._write_to_file(f"{self._file_prefix(module)} [OK] ✓ {message}")

    def warn(self, module: str, message: str):
        """Предупреждение."""
        if not self.enabled:
            return
        _safe_print(f"{self._prefix(module)} {C.YELLOW}⚠{C.RESET} {message}", flush=True)
        self._write_to_file(f"{self._file_prefix(module)} [WARN] ⚠ {message}")

    def error(self, module: str, message: str):
        """Ошибка."""
        if not self.enabled:
            return
        _safe_print(f"{self._prefix(module)} {C.RED}✗{C.RESET} {message}", flush=True)
        self._write_to_file(f"{self._file_prefix(module)} [ERROR] ✗ {message}")

    def data(self, module: str, key: str, value: str):
        """Лог данных: ключ = значение."""
        if not self.enabled:
            return
        _safe_print(f"{self._prefix(module)} {C.GRAY}{key}:{C.RESET} {value}", flush=True)
        self._write_to_file(f"{self._file_prefix(module)} {key}: {value}")

    def step(self, module: str, current: int, total: int, message: str):
        """Лог шага: [1/5] что-то."""
        if not self.enabled:
            return
        _safe_print(f"{self._prefix(module)} {C.CYAN}[{current}/{total}]{C.RESET} {message}", flush=True)
        self._write_to_file(f"{self._file_prefix(module)} [{current}/{total}] {message}")

    def response_start(self, module: str, label: str = "Ответ"):
        """Начало записи ответа нейросети в лог-файл."""
        self._write_to_file(f"{self._file_prefix(module)} ┌─ {label} ─────────────────────────────")

    def response_chunk(self, text: str):
        """Записать кусочек ответа нейросети в лог-файл (без переноса строки)."""
        if not self.file_logging or self._log_file is None:
            return
        try:
            self._maybe_rotate_log_file()
            if self._log_file is None:
                return
            clean = _strip_ansi(text)
            self._log_file.write(clean)
            self._log_file.flush()
        except Exception:
            pass

    def response_end(self, module: str, length: int = 0):
        """Конец ответа нейросети."""
        # Убедимся что последний чанк закрыт переносом строки
        if self._log_file:
            try:
                self._log_file.write("\n")
                self._log_file.flush()
            except Exception:
                pass
        info = f" ({length} символов)" if length else ""
        self._write_to_file(f"{self._file_prefix(module)} └─ Конец ответа{info} ──────────────────")

    def response_full(self, module: str, text: str, label: str = "Ответ"):
        """Записать полный ответ нейросети в лог-файл (не в терминал)."""
        self._write_to_file(f"{self._file_prefix(module)} ┌─ {label} ─────────────────────────────")
        self._write_to_file(text)
        self._write_to_file(f"{self._file_prefix(module)} └─ Конец ({len(text)} символов) ──────────────────")

    def separator(self):
        """Разделительная линия."""
        if not self.enabled:
            return
        _safe_print(f"{' ' * self.indent}{C.GRAY}{'─' * 50}{C.RESET}", flush=True)
        self._write_to_file(f"{'─' * 60}")

    def close(self):
        """Закрыть лог-файл."""
        if self._log_file and not self._log_file.closed:
            self._write_to_file(f"\n{'='*60}")
            self._write_to_file(f"  Koan Session Ended: {datetime.now().isoformat()}")
            self._write_to_file(f"{'='*60}\n")
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None


# Глобальный экземпляр
log = KoanLogger.get()
