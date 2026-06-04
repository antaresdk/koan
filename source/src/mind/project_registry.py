"""
Koan Project Registry — Реестр проектов.

Хранит информацию о всех проектах: имя, статус, дата создания/завершения.
Синхронизируется с содержимым папки projects/ — удаляет мусор,
отслеживает незавершённые и завершённые проекты.

Backend: EntityManager (SQLite) when available, JSON _registry.json as fallback.
"""

import json
import os
import shutil
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional
from logger import log, _safe_print


class ProjectRegistry:
    """Реестр проектов Koan.

    Dual backend: EntityManager (SQLite) primary, JSON fallback.
    """

    # Статусы проектов
    STATUS_CREATING = "creating"     # В процессе создания
    STATUS_DONE = "done"             # Успешно завершён
    STATUS_FAILED = "failed"         # Не завершён (ошибка/прерывание)
    STATUS_ORPHAN = "orphan"         # Папка без записи в реестре

    PROJECTS_TYPE = "projects"

    def __init__(self, projects_dir: str, build_dir: Optional[str] = None,
                 entity_manager=None):
        self.projects_dir = Path(projects_dir)
        self.build_dir = Path(build_dir) if build_dir else None
        self.registry_path = self.projects_dir / "_registry.json"
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self._entity_manager = entity_manager
        self._data: Dict[str, Any] = {"projects": {}}
        self._name_to_eid: Dict[str, int] = {}  # project name → entity ID
        self._load()

    def set_entity_manager(self, em):
        """Set or replace EntityManager. Re-syncs data."""
        self._entity_manager = em
        if em is not None:
            self._ensure_type()
            self._migrate_json_to_entities()
            self._load_from_entities()

    # ─── Загрузка / сохранение ───

    def _ensure_type(self):
        """Ensure 'projects' entity type exists."""
        em = self._entity_manager
        if em is None:
            return
        if not em.has_type(self.PROJECTS_TYPE):
            em.create_type(
                type_id=self.PROJECTS_TYPE,
                title="Projects",
                description="Managed projects with status tracking and file counts.",
                icon="📁",
                schema={
                    "status": "Project status: creating / done / failed / orphan",
                    "task": "Original task description",
                    "path": "Project directory path",
                    "file_count": "Number of files in project",
                    "subtasks_total": "Total subtasks",
                    "subtasks_done": "Completed subtasks",
                },
            )

    def _load(self):
        """Load registry from EntityManager or JSON fallback."""
        if self._entity_manager:
            self._ensure_type()
            self._migrate_json_to_entities()
            self._load_from_entities()
        else:
            self._load_from_json()

    def _load_from_json(self) -> Dict[str, Any]:
        """Load from JSON file (fallback)."""
        if self.registry_path.exists():
            try:
                self._data = json.loads(
                    self.registry_path.read_text(encoding='utf-8'))
                return self._data
            except (json.JSONDecodeError, OSError):
                log.warn("registry", "Повреждённый реестр, создаю новый")
        self._data = {"projects": {}}
        return self._data

    def _load_from_entities(self):
        """Load projects from EntityManager into _data cache."""
        em = self._entity_manager
        if em is None:
            return
        result = em.list_entries(self.PROJECTS_TYPE, fields=["*"], limit=500)
        self._data = {"projects": {}}
        self._name_to_eid = {}
        for item in result.get("items", []):
            name = item.get("title", "")
            if not name:
                continue
            data = item.get("data", {})
            eid = item["id"]
            self._data["projects"][name] = {
                "name": name,
                "task": data.get("task", item.get("description", "")),
                "status": data.get("status", self.STATUS_DONE),
                "created_at": item.get("created_at"),
                "updated_at": item.get("updated_at"),
                "completed_at": data.get("completed_at"),
                "subtasks_total": data.get("subtasks_total", 0),
                "subtasks_done": data.get("subtasks_done", 0),
                "path": data.get("path", str(self.projects_dir / name)),
                "file_count": data.get("file_count", 0),
            }
            self._name_to_eid[name] = eid

    def _migrate_json_to_entities(self):
        """One-time migration: JSON _registry.json → EntityManager."""
        em = self._entity_manager
        if em is None or not self.registry_path.exists():
            return
        # Skip if EntityManager already has projects
        existing = em.list_entries(self.PROJECTS_TYPE, limit=1)
        if existing.get("items"):
            return
        try:
            # Tolerate UTF-8 BOM (some editors add it on save)
            json_data = json.loads(
                self.registry_path.read_text(encoding='utf-8-sig'))
            projects = json_data.get("projects", {})
            if not projects:
                return
            migrated = 0
            for name, entry in projects.items():
                em.add_entry(
                    self.PROJECTS_TYPE,
                    title=name,
                    description=entry.get("task", ""),
                    data={
                        "status": entry.get("status", self.STATUS_DONE),
                        "task": entry.get("task", ""),
                        "path": entry.get("path", str(self.projects_dir / name)),
                        "file_count": entry.get("file_count", 0),
                        "subtasks_total": entry.get("subtasks_total", 0),
                        "subtasks_done": entry.get("subtasks_done", 0),
                        "completed_at": entry.get("completed_at"),
                        "actions_count": entry.get("actions_count", 0),
                    },
                )
                migrated += 1
            if migrated:
                log.ok("registry",
                       f"Migrated {migrated} projects from JSON → EntityManager")
                # Rename JSON as backup
                bak = self.registry_path.with_suffix('.json.bak')
                try:
                    self.registry_path.rename(bak)
                except OSError:
                    pass
        except Exception as e:
            log.warn("registry", f"JSON migration error: {e}")

    def _save(self):
        """Save registry. EntityManager saves are immediate; JSON is fallback."""
        if self._entity_manager:
            return  # EntityManager mutations are immediate
        # JSON fallback
        tmp_path = self.registry_path.with_suffix('.tmp')
        tmp_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding='utf-8'
        )
        os.replace(str(tmp_path), str(self.registry_path))

    # ─── CRUD ───

    def register(self, name: str, task: str, subtasks_count: int = 0) -> Dict[str, Any]:
        """Зарегистрировать новый проект (статус: creating)."""
        entry = {
            "name": name,
            "task": task,
            "status": self.STATUS_CREATING,
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "completed_at": None,
            "subtasks_total": subtasks_count,
            "subtasks_done": 0,
            "path": str(self.projects_dir / name),
        }
        self._data["projects"][name] = entry

        if self._entity_manager:
            result = self._entity_manager.add_entry(
                self.PROJECTS_TYPE, title=name, description=task,
                data={
                    "status": self.STATUS_CREATING,
                    "task": task,
                    "path": str(self.projects_dir / name),
                    "file_count": 0,
                    "subtasks_total": subtasks_count,
                    "subtasks_done": 0,
                })
            if result.get("success"):
                self._name_to_eid[name] = result["entry"]["id"]
        else:
            self._save()

        log.ok("registry", f"Проект зарегистрирован: {name} ({task[:50]})")
        return entry

    def mark_done(self, name: str, actions_count: int = 0):
        """Отметить проект как завершённый."""
        if name in self._data["projects"]:
            self._data["projects"][name]["status"] = self.STATUS_DONE
            self._data["projects"][name]["completed_at"] = datetime.now().isoformat()
            self._data["projects"][name]["updated_at"] = datetime.now().isoformat()
            if actions_count:
                self._data["projects"][name]["actions_count"] = actions_count

            if self._entity_manager and name in self._name_to_eid:
                self._entity_manager.update_entry(
                    self.PROJECTS_TYPE, self._name_to_eid[name],
                    data={
                        "status": self.STATUS_DONE,
                        "completed_at": datetime.now().isoformat(),
                        "actions_count": actions_count,
                    })
            else:
                self._save()
            log.ok("registry", f"Проект завершён: {name}")

    def mark_failed(self, name: str, reason: str = ""):
        """Отметить проект как неудачный."""
        if name in self._data["projects"]:
            self._data["projects"][name]["status"] = self.STATUS_FAILED
            self._data["projects"][name]["updated_at"] = datetime.now().isoformat()
            if reason:
                self._data["projects"][name]["fail_reason"] = reason

            if self._entity_manager and name in self._name_to_eid:
                self._entity_manager.update_entry(
                    self.PROJECTS_TYPE, self._name_to_eid[name],
                    data={
                        "status": self.STATUS_FAILED,
                        "fail_reason": reason,
                    })
            else:
                self._save()
            log.warn("registry", f"Проект неудачен: {name} ({reason})")

    def get(self, name: str) -> Optional[Dict[str, Any]]:
        """Получить запись о проекте."""
        return self._data["projects"].get(name)

    def list_all(self) -> List[Dict[str, Any]]:
        """Список всех проектов из реестра."""
        return list(self._data["projects"].values())

    def list_by_status(self, status: str) -> List[Dict[str, Any]]:
        """Список проектов по статусу."""
        return [p for p in self._data["projects"].values() if p["status"] == status]

    # ─── Синхронизация с файловой систоанй ───

    def sync(self, stream: bool = True) -> Dict[str, Any]:
        """
        Синхронизировать реестр с содержимым папки projects/.

        1. Находит папки-сироты (есть на диске, нет в реестре) → orphan
        2. Находит мёртвые записи (есть в реестре, нет на диске) → удаляет из реестра
        3. Обновляет file_count для существующих

        Возвращает отчёт о синхронизации.
        """
        log.action("registry", "Синхронизация реестра с файловой систоанй")
        report = {
            "orphans_found": [],
            "dead_entries": [],
            "updated": [],
            "junk_files": [],
            "build_junk": [],
        }

        # 0. Удалить мусорные файлы прямо в projects/ (только известные мусорные паттерны)
        _junk_suffixes = {'.tmp', '.pyc', '.pyo', '.bak', '.swp', '.swo'}
        _junk_names = {'Thumbs.db', '.DS_Store', 'desktop.ini'}
        if self.projects_dir.exists():
            for f in self.projects_dir.iterdir():
                if f.is_file() and f.name != "_registry.json":
                    if f.suffix in _junk_suffixes or f.name in _junk_names:
                        try:
                            f.unlink()
                            report["junk_files"].append(f.name)
                            log.warn("registry", f"Удалён мусорный файл: {f.name}")
                            if stream:
                                _safe_print(f"    \033[91m🗑 Мусорный файл:\033[0m {f.name}")
                        except Exception as e:
                            log.error("registry", f"Не удалось удалить {f.name}: {e}")

        # 0.1 Удалить мусорные файлы в build/projects/ (только известные паттерны)
        if self.build_dir and self.build_dir.exists():
            for f in self.build_dir.iterdir():
                if f.is_file() and (f.suffix in _junk_suffixes or f.name in _junk_names):
                    try:
                        f.unlink()
                        report["build_junk"].append(f.name)
                        log.warn("registry", f"Удалён мусорный файл (build): {f.name}")
                        if stream:
                            _safe_print(f"    \033[91m🗑 Мусорный файл (build):\033[0m {f.name}")
                    except Exception as e:
                        log.error("registry", f"Не удалось удалить {f.name}: {e}")

        # 1. Папки на диске (папки с _ в начале — служебные, не трогаем)
        disk_dirs = set()
        if self.projects_dir.exists():
            for d in self.projects_dir.iterdir():
                if d.is_dir() and d.name != "__pycache__" and not d.name.startswith("_"):
                    disk_dirs.add(d.name)

        registry_names = set(self._data["projects"].keys())

        # 2. Сироты — папки без записи
        orphans = disk_dirs - registry_names
        for name in orphans:
            folder = self.projects_dir / name
            file_count = len([f for f in folder.rglob("*") if f.is_file()])
            entry_data = {
                "name": name,
                "task": "(обнаружен на диске)",
                "status": self.STATUS_ORPHAN,
                "created_at": None,
                "updated_at": datetime.now().isoformat(),
                "completed_at": None,
                "subtasks_total": 0,
                "subtasks_done": 0,
                "path": str(folder),
                "file_count": file_count,
            }
            self._data["projects"][name] = entry_data
            if self._entity_manager:
                r = self._entity_manager.add_entry(
                    self.PROJECTS_TYPE, title=name,
                    description="(обнаружен на диске)",
                    data={"status": self.STATUS_ORPHAN, "path": str(folder),
                          "file_count": file_count})
                if r.get("success"):
                    self._name_to_eid[name] = r["entry"]["id"]
            report["orphans_found"].append(name)
            log.warn("registry", f"Сирота: {name} ({file_count} файлов)")

        # 3. Мёртвые записи — в реестре, но нет на диске
        dead = registry_names - disk_dirs
        for name in dead:
            del self._data["projects"][name]
            if self._entity_manager and name in self._name_to_eid:
                self._entity_manager.remove_entry(
                    self.PROJECTS_TYPE, self._name_to_eid.pop(name))
            report["dead_entries"].append(name)
            log.data("registry", "Удалена мёртвая запись", name)

        # 4. Обновить file_count
        for name in disk_dirs & registry_names:
            folder = self.projects_dir / name
            file_count = len([f for f in folder.rglob("*") if f.is_file()])
            self._data["projects"][name]["file_count"] = file_count
            if self._entity_manager and name in self._name_to_eid:
                self._entity_manager.update_entry(
                    self.PROJECTS_TYPE, self._name_to_eid[name],
                    data={"file_count": file_count})
            report["updated"].append(name)

        self._save()
        log.ok("registry", f"Синхронизация: +{len(orphans)} сирот, -{len(dead)} мёртвых")

        if stream:
            if orphans:
                for name in orphans:
                    fc = self._data["projects"][name].get("file_count", 0)
                    _safe_print(f"    \033[93m⚠ Сирота:\033[0m {name} ({fc} файлов)")
            if dead:
                for name in dead:
                    _safe_print(f"    \033[90m✗ Удалена запись:\033[0m {name}")

        return report

    def cleanup_stale(self, stream: bool = True) -> List[str]:
        """
        Удалить с диска проекты со статусом failed, orphan, creating (зависшие).
        Также удаляет соответствующие билды из build/projects/.
        Возвращает список удалённых имён.
        """
        log.action("registry", "Очистка незавершённых проектов")
        removed = []
        stale_statuses = {self.STATUS_FAILED, self.STATUS_ORPHAN, self.STATUS_CREATING}

        for name, entry in list(self._data["projects"].items()):
            if entry["status"] in stale_statuses:
                # Удаляем исходники проекта
                folder = self.projects_dir / name
                if folder.exists():
                    try:
                        shutil.rmtree(folder)
                        log.ok("registry", f"Удалён: {name}")
                        if stream:
                            _safe_print(f"    \033[91m🗑\033[0m Удалён проект: {name}")
                    except Exception as e:
                        log.error("registry", f"Не удалось удалить {name}: {e}")
                        continue

                # Удаляем билд проекта (build/projects/{name})
                if self.build_dir:
                    build_folder = self.build_dir / name
                    if build_folder.exists():
                        try:
                            shutil.rmtree(build_folder)
                            log.ok("registry", f"Удалён билд: {name}")
                            if stream:
                                _safe_print(f"    \033[91m🗑\033[0m Удалён билд: {name}")
                        except Exception as e:
                            log.error("registry", f"Не удалось удалить билд {name}: {e}")

                    # Удаляем временные файлы сборки (build/projects/_temp/{name})
                    temp_folder = self.build_dir / "_temp" / name
                    if temp_folder.exists():
                        try:
                            shutil.rmtree(temp_folder)
                            log.ok("registry", f"Удалён _temp: {name}")
                            if stream:
                                _safe_print(f"    \033[91m🗑\033[0m Удалён _temp: {name}")
                        except Exception as e:
                            log.error("registry", f"Не удалось удалить _temp {name}: {e}")

                del self._data["projects"][name]
                if self._entity_manager and name in self._name_to_eid:
                    self._entity_manager.remove_entry(
                        self.PROJECTS_TYPE, self._name_to_eid.pop(name))
                removed.append(name)

        # Очистка осиротевших билдов (есть в build/, нет в source/)
        if self.build_dir and self.build_dir.exists():
            source_names = set()
            if self.projects_dir.exists():
                source_names = {d.name for d in self.projects_dir.iterdir()
                               if d.is_dir() and d.name != "__pycache__"}

            for d in self.build_dir.iterdir():
                if d.is_dir() and d.name not in ("_temp", "__pycache__"):
                    if d.name not in source_names and d.name not in self._data["projects"]:
                        try:
                            shutil.rmtree(d)
                            log.ok("registry", f"Удалён осиротевший билд: {d.name}")
                            if stream:
                                _safe_print(f"    \033[91m🗑\033[0m Удалён осиротевший билд: {d.name}")
                            removed.append(f"build:{d.name}")
                        except Exception as e:
                            log.error("registry", f"Не удалось удалить билд {d.name}: {e}")

            # Очистка осиротевших _temp
            temp_dir = self.build_dir / "_temp"
            if temp_dir.exists():
                for d in temp_dir.iterdir():
                    if d.is_dir() and d.name not in source_names and d.name not in self._data["projects"]:
                        try:
                            shutil.rmtree(d)
                            log.ok("registry", f"Удалён осиротевший _temp: {d.name}")
                            if stream:
                                _safe_print(f"    \033[91m🗑\033[0m Удалён осиротевший _temp: {d.name}")
                        except Exception as e:
                            log.error("registry", f"Не удалось удалить _temp {d.name}: {e}")

        self._save()
        log.ok("registry", f"Очистка: удалено {len(removed)} проектов")
        return removed

    # ─── Поиск похожих ───

    def find_similar(self, query: str) -> List[Dict[str, Any]]:
        """
        Найти проекты с похожим описанием задачи.
        Возвращает список совпадений с полем 'match_type':
        - 'name' — совпадение по имени папки
        - 'task' — совпадение по описанию задачи
        """
        query_lower = query.lower()
        # Значимые слова из запроса (>3 символов, без стоп-слов)
        skip = {
            "создай", "сделай", "напиши", "создать", "сделать", "написать",
            "нужно", "надо", "хочу", "пожалуйста", "которая", "которое",
            "которые", "который", "простой", "простое", "простая", "новый",
            "новое", "новая", "проект", "нужен",
            "create", "make", "build", "write", "please", "should", "would",
            "simple", "basic", "new", "project",
        }
        words = set(w for w in query_lower.split() if len(w) > 2 and w not in skip)

        matches = []
        for name, entry in self._data["projects"].items():
            score = 0
            match_type = None

            # Проверка по имени
            name_words = set(name.lower().replace("_", " ").replace("-", " ").split())
            name_overlap = words & name_words
            if name_overlap:
                score += len(name_overlap) * 3
                match_type = "name"

            # Проверка по имени (частичное вхождение)
            for w in words:
                if w in name.lower():
                    score += 2
                    match_type = match_type or "name"

            # Проверка по описанию задачи
            task_text = entry.get("task", "").lower()
            for w in words:
                if w in task_text:
                    score += 1
                    match_type = match_type or "task"

            if score > 0:
                matches.append({
                    **entry,
                    "score": score,
                    "match_type": match_type,
                })

        # Сортировка по релевантности
        matches.sort(key=lambda x: x["score"], reverse=True)
        return matches

    # ─── Для вывода ───

    def get_summary(self) -> str:
        """Текстовый отчёт для CLI."""
        projects = self._data["projects"]
        if not projects:
            return "Реестр пуст — проектов нет."

        icons = {
            self.STATUS_CREATING: "🔄",
            self.STATUS_DONE: "✅",
            self.STATUS_FAILED: "❌",
            self.STATUS_ORPHAN: "❓",
        }

        lines = [f"Проектов: {len(projects)}"]
        for name, entry in projects.items():
            status = entry.get("status", "?")
            icon = icons.get(status, "❔")
            task = entry.get("task", "")[:50]
            fc = entry.get("file_count", "")
            fc_str = f" ({fc} файлов)" if fc else ""
            lines.append(f"  {icon} {name}{fc_str} — {task}")

        return "\n".join(lines)
