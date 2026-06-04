"""
Koan Tools: Code

Инструменты сознания для работы с кодом.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Any, List, Optional


def _find_python() -> str:
    """Найти реальный Python-интерпретатор (не koan.exe)."""
    if getattr(sys, 'frozen', False):
        for name in ('python', 'python3'):
            path = shutil.which(name)
            if path:
                return path
        return 'python'
    return sys.executable


class CodeTools:
    """Инструменты для работы с кодом."""

    def __init__(self, workspace: Optional[str] = None):
        self.workspace = Path(workspace) if workspace else Path.cwd()

    def _resolve(self, path: str) -> Path:
        p = Path(path)
        if p.is_absolute():
            return p
        return self.workspace / p

    # --- Выполнение ---

    def run_command(self, command: str, timeout: int = 120) -> Dict[str, Any]:
        """Выполнить shell-команду."""
        try:
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                cwd=str(self.workspace),
                timeout=timeout
            )
            out = result.stdout.strip()
            err = result.stderr.strip()
            if result.returncode == 0:
                return {"success": True, "exit_code": 0, "stdout": out, "stderr": err}
            else:
                return {
                    "success": False,
                    "error": err or f"Код выхода: {result.returncode}",
                    "exit_code": result.returncode, "stdout": out, "stderr": err,
                }
        except subprocess.TimeoutExpired:
            return {"success": False, "error": f"Таймаут ({timeout}с)"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def run_python(self, code: str, timeout: int = 30) -> Dict[str, Any]:
        """Выполнить Python-код."""
        try:
            python = _find_python()
            result = subprocess.run(
                [python, "-c", code],
                capture_output=True,
                text=True,
                cwd=str(self.workspace),
                timeout=timeout
            )
            out = result.stdout.strip()
            err = result.stderr.strip()
            if result.returncode == 0:
                return {"success": True, "exit_code": 0, "stdout": out, "stderr": err}
            else:
                return {
                    "success": False,
                    "error": err or f"Код выхода: {result.returncode}",
                    "exit_code": result.returncode, "stdout": out, "stderr": err,
                }
        except subprocess.TimeoutExpired:
            return {"success": False, "error": f"Таймаут ({timeout}с)"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def run_script(self, path: str, args: List[str] = None, timeout: int = 15) -> Dict[str, Any]:
        """Запустить скрипт. Таймаут 15с — НЕ для GUI-приложений."""
        filepath = self._resolve(path)

        if not filepath.exists():
            return {"success": False, "error": f"Файл не найден: {path}"}

        python = _find_python()
        cmd = [python, str(filepath)] + (args or [])

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                cwd=str(self.workspace),
                timeout=timeout
            )
            out = result.stdout.strip()
            err = result.stderr.strip()
            if result.returncode == 0:
                return {"success": True, "exit_code": 0, "stdout": out, "stderr": err}
            else:
                return {
                    "success": False,
                    "error": err or f"Код выхода: {result.returncode}",
                    "exit_code": result.returncode, "stdout": out, "stderr": err,
                }
        except subprocess.TimeoutExpired:
            return {"success": False, "error": (
                f"Таймаут ({timeout}с) — скрипт не завершился"
                " (GUI-приложения нельзя запускать через run_script)"
            )}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # --- Поиск в коде ---

    def grep(self, pattern: str, path: str = ".", file_pattern: str = "*",
             is_regex: bool = False, ignore_case: bool = True) -> Dict[str, Any]:
        """Поиск текста/regex в файлах."""
        dirpath = self._resolve(path)
        results = []

        try:
            flags = re.IGNORECASE if ignore_case else 0
            if is_regex:
                regex = re.compile(pattern, flags)
            else:
                regex = re.compile(re.escape(pattern), flags)

            for filepath in dirpath.rglob(file_pattern):
                if filepath.is_file() and not any(
                        p in str(filepath)
                        for p in ['.git', '__pycache__', '.venv', 'node_modules']):
                    try:
                        content = filepath.read_text(encoding='utf-8', errors='ignore')
                        for i, line in enumerate(content.splitlines(), 1):
                            if regex.search(line):
                                results.append({
                                    "file": str(filepath.relative_to(dirpath)),
                                    "line": i,
                                    "text": line.strip()
                                })
                    except (PermissionError, OSError):
                        continue

            return {"success": True, "pattern": pattern, "matches": results, "count": len(results)}
        except re.error as e:
            return {"success": False, "error": f"Ошибка regex: {e}"}

    # --- Анализ кода ---

    def count_lines(self, path: str = ".", extensions: List[str] = None) -> Dict[str, Any]:
        """Подсчитать строки кода."""
        dirpath = self._resolve(path)
        if extensions is None:
            extensions = ['.py', '.koan', '.js', '.ts', '.c', '.h', '.rs', '.go']

        stats = {}
        total = 0

        for ext in extensions:
            count = 0
            files = 0
            for filepath in dirpath.rglob(f"*{ext}"):
                if any(p in str(filepath) for p in ['.git', '__pycache__', '.venv']):
                    continue
                try:
                    lines = len(filepath.read_text(encoding='utf-8', errors='ignore').splitlines())
                    count += lines
                    files += 1
                except (PermissionError, OSError):
                    continue
            if files > 0:
                stats[ext] = {"files": files, "lines": count}
                total += count

        return {"success": True, "stats": stats, "total_lines": total}

    def extract_functions(self, path: str) -> Dict[str, Any]:
        """Извлечь определения функций/классов из Python-файла."""
        filepath = self._resolve(path)

        if not filepath.exists():
            return {"success": False, "error": f"Файл не найден: {path}"}

        try:
            content = filepath.read_text(encoding='utf-8')
            items = []

            for i, line in enumerate(content.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("def "):
                    paren_idx = stripped.find("(")
                    if paren_idx == -1:
                        continue
                    name = stripped[4:paren_idx]
                    items.append({"type": "function", "name": name, "line": i})
                elif stripped.startswith("class "):
                    name = stripped[6:].split("(")[0].split(":")[0].strip()
                    items.append({"type": "class", "name": name, "line": i})

            return {"success": True, "path": str(filepath), "items": items}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def diff(self, file_a: str, file_b: str) -> Dict[str, Any]:
        """Сравнить два файла."""
        import difflib

        path_a = self._resolve(file_a)
        path_b = self._resolve(file_b)

        if not path_a.exists():
            return {"success": False, "error": f"Не найден: {file_a}"}
        if not path_b.exists():
            return {"success": False, "error": f"Не найден: {file_b}"}

        try:
            lines_a = path_a.read_text(encoding='utf-8').splitlines()
            lines_b = path_b.read_text(encoding='utf-8').splitlines()

            diff = list(difflib.unified_diff(lines_a, lines_b,
                                              fromfile=file_a, tofile=file_b,
                                              lineterm=""))
            return {
                "success": True,
                "different": len(diff) > 0,
                "diff": "\n".join(diff)
            }
        except Exception as e:
            return {"success": False, "error": str(e)}
