"""
Koan Tools: Terminal

Инструменты сознания для работы с терминалом и процессами.
"""

import shutil
import subprocess
import sys
import platform
from pathlib import Path
from typing import Dict, Any, Optional

from .command_safety import check_command as _check_dangerous


def _find_python() -> str:
    """Найти реальный Python-интерпретатор (не koan.exe)."""
    if getattr(sys, 'frozen', False):
        # PyInstaller: sys.executable = koan.exe, ищем настоящий Python
        for name in ('python', 'python3'):
            path = shutil.which(name)
            if path:
                return path
        return 'python'  # fallback
    return sys.executable


class TerminalTools:
    """Инструменты для работы с терминалом."""

    def __init__(self, workspace: Optional[str] = None):
        self.workspace = Path(workspace) if workspace else Path.cwd()

    # Текущий subprocess (для kill из watchdog)
    _current_process: Optional[subprocess.Popen] = None

    def shell(self, command: str, timeout: int = 90) -> Dict[str, Any]:
        """Выполнить shell-команду и вернуть результат.

        Использует Popen + communicate(timeout) для надёжного kill
        дерева процессов при таймауте (Windows: taskkill /T /F).
        """
        # ── Type coercion: MCP/LLM may pass timeout as str ──
        try:
            timeout = int(timeout)
        except (TypeError, ValueError):
            timeout = 90
        # ── Command Safety Layer: блокировка опасных команд ──
        danger = _check_dangerous(command)
        if danger:
            return {
                "success": False,
                "error": f"⛔ Команда заблокирована (Command Safety): {danger}. "
                         f"Команда: {command[:120]}",
                "blocked": True,
            }

        # Авто-фикс: если pyinstaller без -y — добавить, чтобы не зависать на "directory not empty"
        if 'pyinstaller' in command.lower() and ' -y ' not in command and ' -y' not in command:
            command = command.replace('pyinstaller', 'pyinstaller -y', 1)

        proc = None
        try:
            proc = subprocess.Popen(
                command,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(self.workspace),
            )
            self._current_process = proc
            try:
                stdout_bytes, stderr_bytes = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._kill_process_tree(proc)
                # Дочитываем остатки после kill
                try:
                    stdout_bytes, stderr_bytes = proc.communicate(timeout=5)
                except Exception:
                    stdout_bytes, stderr_bytes = b"", b""
                return {"success": False, "error": f"Таймаут ({timeout}с) — процесс убит"}
            finally:
                self._current_process = None

            out = stdout_bytes.decode('utf-8', errors='replace').strip()
            err = stderr_bytes.decode('utf-8', errors='replace').strip()
            if proc.returncode == 0:
                return {"success": True, "exit_code": 0, "stdout": out, "stderr": err}
            else:
                return {"success": False,
                        "error": err or f"Код выхода: {proc.returncode}",
                        "exit_code": proc.returncode, "stdout": out, "stderr": err}
        except Exception as e:
            if proc is not None:
                self._kill_process_tree(proc)
                self._current_process = None
            return {"success": False, "error": str(e)}

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen):
        """Принудительно убить процесс и всё дерево потомков."""
        if proc is None:
            return
        pid = proc.pid
        try:
            if platform.system() == "Windows":
                # taskkill /T /F убивает всё дерево процессов
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pid)],
                    capture_output=True, timeout=10)
            else:
                import signal
                import os
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def kill_current_process(self):
        """Убить текущий subprocess (вызывается watchdog при hang)."""
        proc = self._current_process
        if proc is not None:
            self._kill_process_tree(proc)
            self._current_process = None

    def pip_install(self, packages) -> Dict[str, Any]:
        """Установить Python-пакеты."""
        # Защита: если модель прислала строку вместо списка
        if isinstance(packages, str):
            packages = [packages]
        if not isinstance(packages, list):
            return {"success": False, "error": f"packages должен быть списком, получено: {type(packages).__name__}"}
        python = _find_python()
        cmd = [python, "-m", "pip", "install"] + packages
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=120)
            if result.returncode == 0:
                return {"success": True, "stdout": result.stdout, "stderr": result.stderr}
            else:
                return {"success": False,
                        "error": result.stderr.strip() or f"pip завершился с кодом {result.returncode}",
                        "stdout": result.stdout, "stderr": result.stderr}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def system_info(self) -> Dict[str, Any]:
        """Информация о системе."""
        return {
            "success": True,
            "os": platform.system(),
            "os_version": platform.version(),
            "architecture": platform.architecture()[0],
            "python": sys.version,
            "hostname": platform.node(),
            "cwd": str(self.workspace)
        }

    def which(self, program: str) -> Dict[str, Any]:
        """Найти программу в PATH."""
        import shutil
        path = shutil.which(program)
        return {
            "success": path is not None,
            "program": program,
            "path": path
        }
