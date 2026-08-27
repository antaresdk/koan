"""
Koan Tools: File System

Инструменты сознания для работы с файловой систоанй.
"""

import os
import shutil
from pathlib import Path
from typing import Dict, Any, Optional


class FileTools:
    """Инструменты для работы с файлами и папками."""

    def __init__(self, workspace: Optional[str] = None,
                 projects_dir: Optional[str] = None,
                 build_dir: Optional[str] = None):
        self.workspace = Path(workspace) if workspace else Path.cwd()
        self.projects_dir = Path(projects_dir) if projects_dir else None
        self.build_dir = Path(build_dir) if build_dir else None
        # CC-C: bridge через ControlRuntime для capability=edit_file.
        # provider возвращает singleton runtime или None (kill-switch).
        # feed_emitter принимает dict и пушит в feed как cc_attention.
        # Оба None по умолчанию — backward compat для старых тестов.
        self._runtime_provider = None  # type: Optional[Any]
        self._feed_emitter = None      # type: Optional[Any]

    def set_control_runtime_provider(self, provider) -> None:
        """CC-C: подключить bridge ControlRuntime (вызов после wire())."""
        self._runtime_provider = provider

    def set_attention_feed_emitter(self, emitter) -> None:
        """CC-C/CC-D: подключить эмиттер cc_attention feed-event."""
        self._feed_emitter = emitter

    def _resolve(self, path: str) -> Path:
        """Разрешить путь относительно workspace."""
        p = Path(path)
        if p.is_absolute():
            return p
        return self.workspace / p

    def _safe_path(self, path: Path) -> bool:
        """Проверка что путь внутри workspace."""
        try:
            path.resolve().relative_to(self.workspace.resolve())
            return True
        except ValueError:
            return False

    def _normalize_content(self, content) -> str:
        """Нормализовать content: если список строк — склеить через \n."""
        if isinstance(content, list):
            return "\n".join(str(line) for line in content)
        return str(content) if content else ""

    # --- Чтение ---

    def read_file(self, path: str, start_line: int = None, end_line: int = None) -> Dict[str, Any]:
        """Прочитать файл целиком или диапазон строк. Строки нумеруются с 1."""
        filepath = self._resolve(path)

        if not filepath.exists():
            return {"success": False, "error": f"Файл не найден: {path}"}

        try:
            raw_content = filepath.read_text(encoding='utf-8')
            all_lines = raw_content.splitlines()
            total_lines = len(all_lines)

            # Определяем диапазон
            start = (start_line or 1) - 1  # 1-based → 0-based
            end = end_line or total_lines
            start = max(0, start)
            end = min(end, total_lines)

            selected = all_lines[start:end]
            content = "\n".join(selected)

            return {
                "success": True,
                "path": str(filepath),
                "content": content,
                "start_line": start + 1,
                "end_line": end,
                "lines_shown": len(selected),
                "total_lines": total_lines,
                "size": filepath.stat().st_size
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    # --- Запись ---

    def write_file(self, path: str, content) -> Dict[str, Any]:
        """Создать файл. content: строка или список строк. Перезаписывает если файл уже существует."""
        filepath = self._resolve(path)

        if not self._safe_path(filepath):
            return {"success": False, "error": f"Запись за пределы workspace запрещена: {path}"}

        overwritten = filepath.exists()

        content = self._normalize_content(content)

        try:
            filepath.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = filepath.with_suffix(filepath.suffix + '.tmp')
            tmp_path.write_text(content, encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))
            return {
                "success": True,
                "path": str(filepath),
                "overwritten": overwritten,
                "size": filepath.stat().st_size,
                "lines": len(content.splitlines())
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def append_file(self, path: str, content) -> Dict[str, Any]:
        """Дописать в конец файла. content: строка или список строк."""
        filepath = self._resolve(path)
        content = self._normalize_content(content)

        try:
            filepath.parent.mkdir(parents=True, exist_ok=True)
            existing = filepath.read_text(encoding='utf-8') if filepath.exists() else ""
            new_content = existing + content
            tmp_path = filepath.with_suffix(filepath.suffix + '.tmp')
            tmp_path.write_text(new_content, encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))
            return {"success": True, "path": str(filepath)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def replace_in_file(self, path: str, old: str, new: str) -> Dict[str, Any]:
        """Заменить ПЕРВОЕ вхождение текста в файле.

        CC-C: по дефолту идёт через ControlRuntime (capability=edit_file).
        Fallback на прямой путь — ТОЛЬКО когда:
          - runtime is None (kill-switch / init failed), либо
          - reason начинается с ``capability_not_allowed:``
            (на будущее — если whitelist сузят).
        Все остальные ошибки runtime → возвращаем error payload и
        эмиттим cc_attention feed-event (если эмиттер подключён).
        """
        filepath = self._resolve(path)
        runtime = self._get_runtime()

        # Прямая дорога (legacy / kill-switch).
        if runtime is None:
            return self._replace_in_file_direct(filepath, old, new)

        # Bridge: ControlRuntime.step.
        try:
            from computer_control import ActionSpec
            action = ActionSpec(
                capability="edit_file",
                target={"file_path": str(filepath)},
                payload={"anchor": old, "new_text": new},
            )
            result = runtime.step(action)
        except Exception as e:
            # Runtime сам сломался — fallback на прямую дорогу,
            # чтобы не блокировать пользователя из-за инфраструктуры.
            return self._replace_in_file_direct(filepath, old, new)

        if result.success:
            # Runtime уже записал файл через filesystem-handler;
            # читаем его обратно для построения context.
            try:
                new_content = filepath.read_text(encoding="utf-8")
                pos = new_content.find(new)
                context = (
                    self._get_replacement_context(new_content, pos, new)
                    if pos >= 0 else ""
                )
            except Exception:
                context = ""
            return {"success": True, "replacements": 1, "context": context,
                    "via": "control_runtime"}

        reason = (result.reason or "").strip()
        if reason.startswith("capability_not_allowed"):
            # Whitelist отрезал — fallback на прямую дорогу.
            return self._replace_in_file_direct(filepath, old, new)
        if reason.startswith("circuit_open"):
            # CC-E: capability в cooldown — fallback на прямую дорогу.
            # Не дублируем cc_attention (он уже эмиттится из engine
            # на circuit_breaker_open).
            return self._replace_in_file_direct(filepath, old, new)

        # Реальная ошибка верификации/handler — наверх + cc_attention.
        self._emit_attention(reason, str(filepath))
        return {
            "success": False,
            "error": (
                "Runtime отказал в правке файла."
                f" reason={reason}. Прочитай файл через read_file и"
                " проверь что текст найден."
            ),
            "reason": reason,
            "via": "control_runtime",
        }

    def _get_runtime(self):
        """Получить ControlRuntime через provider (или None)."""
        provider = self._runtime_provider
        if provider is None:
            return None
        try:
            return provider()
        except Exception:
            return None

    def _emit_attention(self, reason: str, file_path: str) -> None:
        """CC-C/CC-D: пуш cc_attention feed-event."""
        emitter = self._feed_emitter
        if emitter is None:
            return
        try:
            emitter({
                "kind": "cc_attention",
                "reason": reason,
                "file_path": file_path,
            })
        except Exception:
            pass

    def _replace_in_file_direct(self, filepath: Path, old: str, new: str) -> Dict[str, Any]:
        """Прямая замена в файле — старый путь, без runtime."""
        if not filepath.exists():
            return {"success": False, "error": f"Файл не найден: {filepath}"}

        try:
            content = filepath.read_text(encoding='utf-8')
            count = content.count(old)

            if count == 0:
                # Показать первые 500 символов файла для отладки
                preview = content[:500]
                return {
                    "success": False,
                    "error": (
            "Текст не найден в файле. Сначала прочитай файл через read_file"
            " чтобы увидеть точное содержимое."
        ),
                    "file_preview": preview,
                    "file_lines": len(content.splitlines())
                }

            # Находим позицию первого вхождения для контекста
            pos = content.find(old)

            # Заменяем только ПЕРВОЕ вхождение
            new_content = content[:pos] + new + content[pos + len(old):]
            tmp_path = filepath.with_suffix(filepath.suffix + '.tmp')
            tmp_path.write_text(new_content, encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))

            # Формируем контекст вокруг замены для валидации
            context = self._get_replacement_context(new_content, pos, new)

            result = {"success": True, "replacements": 1, "context": context}
            if count > 1:
                result["warning"] = (
                    f"Найдено {count} вхождений, заменено только первое."
                    " Вызови replace_in_file ещё раз для следующего."
                )
            return result
        except Exception as e:
            return {"success": False, "error": str(e)}

    def multi_replace_in_file(self, path: str, replacements: list) -> Dict[str, Any]:
        """
        Пакетная замена в одном файле. Замены применяются последовательно.
        replacements: [{"old": "текст", "new": "замена"}, ...]
        """
        filepath = self._resolve(path)

        if not filepath.exists():
            return {"success": False, "error": f"Файл не найден: {path}"}

        if not isinstance(replacements, list) or not replacements:
            return {"success": False, "error": (
                "replacements должен быть непустым списком"
                ' [{"old": ..., "new": ...}, ...]'
            )}

        try:
            content = filepath.read_text(encoding='utf-8')
            results = []
            total_replaced = 0

            for i, repl in enumerate(replacements, 1):
                old = repl.get("old", "")
                new = repl.get("new", "")

                if not old:
                    results.append({"index": i, "success": False, "error": "Пустой old"})
                    continue

                if old not in content:
                    results.append({"index": i, "success": False, "error": "Текст не найден", "old_preview": old[:80]})
                    continue

                content = content.replace(old, new, 1)
                total_replaced += 1
                results.append({"index": i, "success": True})

            # Записываем файл только если были успешные замены
            if total_replaced > 0:
                tmp_path = filepath.with_suffix(filepath.suffix + '.tmp')
                tmp_path.write_text(content, encoding='utf-8')
                os.replace(str(tmp_path), str(filepath))

            all_ok = all(r["success"] for r in results)
            return {
                "success": all_ok,
                "total": len(replacements),
                "replaced": total_replaced,
                "failed": len(replacements) - total_replaced,
                "results": results
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def insert_at_line(self, path: str, line: int, content: str) -> Dict[str, Any]:
        """
        Вставить текст ПЕРЕД указанной строкой (1-based).
        content: строка или список строк.
        Если line > количества строк — вставить в конец.
        """
        filepath = self._resolve(path)

        if not filepath.exists():
            return {"success": False, "error": f"Файл не найден: {path}"}

        content = self._normalize_content(content)

        try:
            file_content = filepath.read_text(encoding='utf-8')
            lines = file_content.splitlines(True)  # сохраняем переводы строк
            total = len(lines)

            # Нормализуем позицию
            insert_pos = max(0, min(line - 1, total))  # 1-based → 0-based

            # Убедимся что content заканчивается переводом строки
            if content and not content.endswith('\n'):
                content += '\n'

            lines.insert(insert_pos, content)
            new_content = ''.join(lines)
            tmp_path = filepath.with_suffix(filepath.suffix + '.tmp')
            tmp_path.write_text(new_content, encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))

            # Контекст для валидации
            new_lines = new_content.splitlines()
            inserted_count = len(content.splitlines())
            ctx_start = max(0, insert_pos - 2)
            ctx_end = min(len(new_lines), insert_pos + inserted_count + 2)
            context_lines = []
            for i in range(ctx_start, ctx_end):
                marker = ">>>" if insert_pos <= i < insert_pos + inserted_count else "   "
                context_lines.append(f"{i+1:4d} {marker} {new_lines[i]}")

            return {
                "success": True,
                "inserted_at": insert_pos + 1,
                "lines_inserted": inserted_count,
                "total_lines": len(new_lines),
                "context": "\n".join(context_lines)
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _get_replacement_context(self, content: str, pos: int, new_text: str) -> str:
        """
        Получить контекст вокруг замены: 3 строки до, заменённые строки, 3 строки после.
        Маркирует изменённые строки >>> для визуальной валидации.
        """
        lines = content.splitlines()

        # Определяем строку, на которой произошла замена
        line_start = content[:pos].count('\n')
        new_line_count = new_text.count('\n') + 1
        line_end = line_start + new_line_count

        # Контекст: 3 строки до и после
        ctx_before = max(0, line_start - 3)
        ctx_after = min(len(lines), line_end + 3)

        context_lines = []
        for i in range(ctx_before, ctx_after):
            marker = ">>>" if line_start <= i < line_end else "   "
            context_lines.append(f"{i+1:4d} {marker} {lines[i]}")

        return "\n".join(context_lines)

    # --- Листинг ---

    def list_dir(self, path: str = ".", recursive: bool = False) -> Dict[str, Any]:
        """Список файлов и папок."""
        dirpath = self._resolve(path)

        if not dirpath.exists():
            return {"success": False, "error": f"Папка не найдена: {path}"}

        try:
            items = []
            if recursive:
                for item in sorted(dirpath.rglob("*")):
                    rel = item.relative_to(dirpath)
                    items.append({
                        "path": str(rel),
                        "type": "dir" if item.is_dir() else "file",
                        "size": item.stat().st_size if item.is_file() else 0
                    })
            else:
                for item in sorted(dirpath.iterdir()):
                    items.append({
                        "name": item.name,
                        "type": "dir" if item.is_dir() else "file",
                        "size": item.stat().st_size if item.is_file() else 0
                    })

            return {"success": True, "path": str(dirpath), "items": items}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def tree(self, path: str = ".", max_depth: int = 3) -> str:
        """Дерево файлов (текстовое представление)."""
        dirpath = self._resolve(path)
        lines = [str(dirpath.name) + "/"]

        def _tree(dir_path: Path, prefix: str, depth: int):
            if depth >= max_depth:
                return
            entries = sorted(dir_path.iterdir(), key=lambda e: (e.is_file(), e.name))
            for i, entry in enumerate(entries):
                is_last = i == len(entries) - 1
                connector = "└── " if is_last else "├── "
                suffix = "/" if entry.is_dir() else ""
                lines.append(f"{prefix}{connector}{entry.name}{suffix}")
                if entry.is_dir():
                    ext = "    " if is_last else "│   "
                    _tree(entry, prefix + ext, depth + 1)

        _tree(dirpath, "", 0)
        return "\n".join(lines)

    # --- Удаление ---

    def delete(self, path: str) -> Dict[str, Any]:
        """Удалить файл или папку. Если удаляется папка проекта — удаляет и из build/."""
        filepath = self._resolve(path)

        if not self._safe_path(filepath):
            return {"success": False, "error": f"Удаление за пределами workspace запрещено: {path}"}

        if not filepath.exists():
            return {"success": False, "error": f"Не найден: {path}"}

        try:
            also_deleted = []
            if filepath.is_dir():
                shutil.rmtree(filepath)
                # Если удалили папку проекта — удалить и из build/
                if self.projects_dir and self.build_dir:
                    try:
                        filepath.resolve().relative_to(self.projects_dir.resolve())
                        # Это папка внутри projects/ — удаляем зеркало в build/
                        project_name = filepath.name
                        build_folder = self.build_dir / project_name
                        if build_folder.exists():
                            shutil.rmtree(build_folder)
                            also_deleted.append(str(build_folder))
                        # Удаляем temp-файлы сборки
                        temp_folder = self.build_dir / "_temp" / project_name
                        if temp_folder.exists():
                            shutil.rmtree(temp_folder)
                            also_deleted.append(str(temp_folder))
                    except ValueError:
                        pass  # Путь не внутри projects/ — обычное удаление
            else:
                filepath.unlink()

            result = {"success": True, "deleted": str(filepath)}
            if also_deleted:
                result["also_deleted"] = also_deleted
            return result
        except Exception as e:
            return {"success": False, "error": str(e)}

    def mkdir(self, path: str) -> Dict[str, Any]:
        """Создать папку."""
        dirpath = self._resolve(path)
        try:
            dirpath.mkdir(parents=True, exist_ok=True)
            return {"success": True, "path": str(dirpath)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def move(self, src: str, dst: str) -> Dict[str, Any]:
        """Переместить/переименовать."""
        src_path = self._resolve(src)
        dst_path = self._resolve(dst)

        if not self._safe_path(src_path) or not self._safe_path(dst_path):
            return {"success": False, "error": "Операция за пределами workspace запрещена"}

        if not src_path.exists():
            return {"success": False, "error": f"Не найден: {src}"}

        try:
            shutil.move(str(src_path), str(dst_path))
            return {"success": True, "from": str(src_path), "to": str(dst_path)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def copy(self, src: str, dst: str) -> Dict[str, Any]:
        """Скопировать файл или папку."""
        src_path = self._resolve(src)
        dst_path = self._resolve(dst)

        if not self._safe_path(dst_path):
            return {"success": False, "error": "Копирование за пределы workspace запрещено"}

        if not src_path.exists():
            return {"success": False, "error": f"Не найден: {src}"}

        try:
            if src_path.is_dir():
                shutil.copytree(str(src_path), str(dst_path))
            else:
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src_path), str(dst_path))
            return {"success": True, "from": str(src_path), "to": str(dst_path)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # --- Поиск ---

    def find(self, pattern: str, path: str = ".") -> Dict[str, Any]:
        """Найти файлы по glob-паттерну."""
        dirpath = self._resolve(path)

        try:
            matches = [str(p.relative_to(dirpath)) for p in dirpath.rglob(pattern)]
            return {"success": True, "pattern": pattern, "matches": matches}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def file_info(self, path: str) -> Dict[str, Any]:
        """Информация о файле."""
        filepath = self._resolve(path)

        if not filepath.exists():
            return {"success": False, "error": f"Не найден: {path}"}

        stat = filepath.stat()
        return {
            "success": True,
            "path": str(filepath),
            "name": filepath.name,
            "extension": filepath.suffix,
            "type": "dir" if filepath.is_dir() else "file",
            "size": stat.st_size,
            "modified": stat.st_mtime,
            "created": stat.st_ctime
        }
