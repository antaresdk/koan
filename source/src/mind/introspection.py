"""
Koan Introspection — Самоанализ, самотестирование и самоулучшение.

Ядро самосознания:
- Диагностика всех подсистем (инструменты, Ollama, воркспейс, хранилища)
- Журнал инсайтов и целей улучшения
- Ситуационная оценка (здоровье системы, незавершённые задачи, ошибки)
- Рефлексия: анализ лог-файлов за последнюю сессию
- Принятие решений: что делать дальше на основе оценки

Хранилище: {data_root}/_journal/
  journal.json — инсайты, рефлексии
  goals.json   — цели улучшения
"""

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, Optional, Callable

from logger import log


class KoanIntrospection:
    """Ядро самоанализа и самоулучшения Koan."""

    MAX_JOURNAL_ENTRIES = 500
    MAX_GOALS = 200

    def __init__(self, workspace: str):
        self.workspace = workspace  # data_root — корень персистентных данных
        self._journal_dir = Path(workspace) / "_journal"
        self._journal_dir.mkdir(parents=True, exist_ok=True)

        self._journal_file = self._journal_dir / "journal.json"
        self._goals_file = self._journal_dir / "goals.json"

        self._journal = self._load_json(self._journal_file, {"entries": []})
        self._goals = self._load_json(self._goals_file, {"goals": [], "next_id": 1})

        # Ссылки на подсистемы (устанавливаются через wire())
        self._tools = None       # ToolsManager
        self._memory = None      # Memory
        self._context = None     # ContextManager
        self._registry = None    # ProjectRegistry
        self._task_stack = None  # Stack("task")
        self._ollama_check: Optional[Callable] = None   # () -> bool
        self._ollama_call: Optional[Callable] = None     # (prompt, system, think) -> str|None

        log.ok("introspection",
               f"Журнал: {self._journal_dir}"
               f" ({len(self._journal['entries'])} записей, {len(self._goals['goals'])} целей)")

    def wire(self, *, tools=None, memory=None, context=None,
             registry=None, task_stack=None,
             ollama_check=None, ollama_call=None):
        """Подключить ссылки на подсистемы (вызывается после создания всех компонентов)."""
        if tools:
            self._tools = tools
            self._task_stack = tools.task_stack
        if memory:
            self._memory = memory
        if context:
            self._context = context
        if registry:
            self._registry = registry
        if task_stack:
            self._task_stack = task_stack
        if ollama_check:
            self._ollama_check = ollama_check
        if ollama_call:
            self._ollama_call = ollama_call

    # ═══════════════════════════════════════════
    #  ДИАГНОСТИКА (self_test)
    # ═══════════════════════════════════════════

    def run_diagnostics(self) -> Dict[str, Any]:
        """Полная диагностика всех подсистем. Возвращает отчёт о здоровье."""
        report = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "checks": [],
            "passed": 0,
            "failed": 0,
            "warnings": 0,
            "health": "unknown"
        }

        checks = [
            ("Ollama API", self._check_ollama),
            ("Воркспейс", self._check_workspace),
            ("Файловые инструменты", self._check_file_tools),
            ("Shell", self._check_shell),
            ("Стек задач", self._check_task_stack),
            ("Хранилище сущностей", self._check_entity_store),
            ("Память", self._check_memory),
            ("Контексты", self._check_context),
            ("Реестр проектов", self._check_registry),
            ("Плагины", self._check_plugins),
            ("Журнал интроспекции", self._check_journal),
            ("Дисковое пространство", self._check_disk),
        ]

        for name, check_fn in checks:
            try:
                result = check_fn()
                result["name"] = name
                report["checks"].append(result)
                if result["status"] == "ok":
                    report["passed"] += 1  # type: ignore[operator]
                elif result["status"] == "warn":
                    report["warnings"] += 1  # type: ignore[operator]
                else:
                    report["failed"] += 1  # type: ignore[operator]
            except Exception as e:
                report["checks"].append({
                    "name": name,
                    "status": "fail",
                    "message": f"Исключение: {e}"
                })
                report["failed"] += 1  # type: ignore[operator]

        total = report["passed"] + report["failed"] + report["warnings"]  # type: ignore[operator]
        if total == 0:
            report["health"] = "unknown"
        elif report["failed"] == 0 and report["warnings"] == 0:
            report["health"] = "excellent"
        elif report["failed"] == 0:
            report["health"] = "good"
        elif report["failed"] <= 2:  # type: ignore[operator]
            report["health"] = "degraded"
        else:
            report["health"] = "critical"

        # Записываем результат диагностики в журнал
        self._add_journal_entry(
            "diagnostics",
            f"Здоровье: {report['health']}"
            f" — ✓{report['passed']} ⚠{report['warnings']} ✗{report['failed']}")
        log.ok("introspection",
               f"Диагностика: {report['health']}"
               f" (✓{report['passed']} ⚠{report['warnings']} ✗{report['failed']})")

        return {"success": True, "report": report}

    def _check_ollama(self) -> Dict:
        if self._ollama_check and self._ollama_check():
            return {"status": "ok", "message": "Ollama доступна"}
        return {"status": "fail", "message": "Ollama недоступна"}

    def _check_workspace(self) -> Dict:
        ws = Path(self.workspace)  # data_root
        issues = []
        for subdir in ["_tasks", "_journal", "_config", "_entities", "_memory", "_context", "_logs"]:
            p = ws / subdir
            if not p.exists():
                issues.append(f"{subdir}/ не существует")
        if issues:
            return {"status": "warn", "message": f"Проблемы: {'; '.join(issues)}"}
        return {"status": "ok", "message": "Структура данных в норме"}

    def _check_file_tools(self) -> Dict:
        if not self._tools:
            return {"status": "warn", "message": "ToolsManager не подключён"}
        try:
            # Создаём и читаем тестовый файл
            test_file = Path(self.workspace) / "_journal" / "_test_probe.tmp"
            test_content = f"probe_{time.time()}"
            test_file.write_text(test_content, encoding='utf-8')
            readback = test_file.read_text(encoding='utf-8')
            test_file.unlink(missing_ok=True)
            if readback == test_content:
                return {"status": "ok", "message": "Запись/чтение работает"}
            return {"status": "fail", "message": "Данные не совпали при чтении"}
        except Exception as e:
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_shell(self) -> Dict:
        if not self._tools:
            return {"status": "warn", "message": "ToolsManager не подключён"}
        try:
            result = self._tools.call("shell", command="echo koan_probe")
            stdout = result.get("stdout", "") if isinstance(result, dict) else ""
            if "koan_probe" in stdout:
                return {"status": "ok", "message": "Shell работает"}
            return {"status": "fail", "message": f"Неожиданный вывод: {stdout[:80]}"}
        except Exception as e:
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_task_stack(self) -> Dict:
        if not self._task_stack:
            return {"status": "warn", "message": "Stack(task) не подключён"}
        try:
            summary = self._task_stack.summary()
            msg = f"Задач: {summary.get('total', 0)} (pending: {summary.get('pending', 0)})"
            return {"status": "ok", "message": msg}
        except Exception as e:
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_entity_store(self) -> Dict:
        if not self._tools:
            return {"status": "warn", "message": "ToolsManager не подключён"}
        try:
            types = self._tools.entity_manager.list_types()
            dynamic = self._tools.entity_manager.get_dynamic_types()
            # Тест CRUD: создать → добавить → прочитать → удалить
            test_type = "__test_probe__"
            self._tools.entity_manager.create_type(test_type, "Test", "probe")
            self._tools.entity_manager.add_entry(test_type, "Test Entry", "data")
            entries = self._tools.entity_manager.list_entries(test_type)
            self._tools.entity_manager.remove_type(test_type, drop_entries=True)
            if entries.get("success") and entries.get("count", 0) == 1:
                return {"status": "ok", "message": f"CRUD работает. Типов: {len(types)} (динамических: {len(dynamic)})"}
            return {"status": "warn", "message": "CRUD прошёл, но результат неожиданный"}
        except Exception as e:
            # Очистка на случай частичного создания
            try:
                self._tools.entity_manager.remove_type("__test_probe__", drop_entries=True)
            except Exception:
                pass
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_memory(self) -> Dict:
        if not self._memory:
            return {"status": "warn", "message": "Memory не подключена"}
        try:
            memories = self._memory.list_memories()
            return {"status": "ok", "message": f"Файлов памяти: {len(memories)}"}
        except Exception as e:
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_context(self) -> Dict:
        if not self._context:
            return {"status": "warn", "message": "ContextManager не подключён"}
        try:
            contexts = self._context.list_contexts()
            return {"status": "ok", "message": f"Контекстов: {len(contexts)}"}
        except Exception as e:
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_registry(self) -> Dict:
        if not self._registry:
            return {"status": "warn", "message": "ProjectRegistry не подключён"}
        try:
            all_projects = self._registry.list_all()
            done = len([p for p in all_projects if p.get("status") == "done"])
            failed = len([p for p in all_projects if p.get("status") == "failed"])
            return {"status": "ok", "message": f"Проектов: {len(all_projects)} (done: {done}, failed: {failed})"}
        except Exception as e:
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_plugins(self) -> Dict:
        if not self._tools:
            return {"status": "warn", "message": "ToolsManager не подключён"}
        try:
            names = self._tools.plugin_loader.names
            return {"status": "ok", "message": f"Плагинов: {len(names)}" + (f" ({', '.join(names)})" if names else "")}
        except Exception as e:
            return {"status": "fail", "message": f"Ошибка: {e}"}

    def _check_journal(self) -> Dict:
        entries = len(self._journal.get("entries", []))
        goals = len(self._goals.get("goals", []))
        return {"status": "ok", "message": f"Записей: {entries}, целей: {goals}"}

    def _check_disk(self) -> Dict:
        try:
            import shutil
            usage = shutil.disk_usage(self.workspace)
            free_gb = usage.free / (1024 ** 3)
            total_gb = usage.total / (1024 ** 3)
            pct = (usage.used / usage.total) * 100
            if free_gb < 1:
                return {"status": "fail", "message": f"Мало места: {free_gb:.1f} ГБ свободно ({pct:.0f}% занято)"}
            if free_gb < 5:
                return {
                    "status": "warn",
                    "message": f"Место заканчивается:"
                               f" {free_gb:.1f} ГБ свободно из {total_gb:.0f} ГБ"}
            return {"status": "ok", "message": f"Свободно {free_gb:.1f} ГБ из {total_gb:.0f} ГБ ({pct:.0f}% занято)"}
        except Exception as e:
            return {"status": "warn", "message": f"Не удалось проверить: {e}"}

    # ═══════════════════════════════════════════
    #  РЕФЛЕКСИЯ (self_reflect)
    # ═══════════════════════════════════════════

    def reflect(self) -> Dict[str, Any]:
        """Анализ недавней активности: ошибки, паттерны, инсайты из логов."""
        analysis = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "log_analysis": {},
            "task_analysis": {},
            "project_analysis": {},
            "insights": []
        }

        # 1. Анализ лог-файлов
        analysis["log_analysis"] = self._analyze_recent_logs()

        # 2. Анализ стека задач
        if self._task_stack:
            summary = self._task_stack.summary()
            failed_tasks = self._task_stack.list_tasks("failed")
            analysis["task_analysis"] = {
                "summary": summary,
                "recent_failures": [
                    {"id": t["id"], "title": t.get("title", ""), "error": t.get("error", "")[:200]}
                    for t in failed_tasks[-5:]
                ]
            }
            if summary.get("failed", 0) > summary.get("done", 0) and summary.get("total", 0) > 3:
                analysis["insights"].append("⚠️ Больше провалов чем успехов — стоит пересмотреть подход к задачам")
            if summary.get("pending", 0) > 10:
                analysis["insights"].append(
                    f"📋 Накопилось {summary['pending']}"
                    f" незавершённых задач — нужна приоритизация")

        # 3. Анализ проектов
        if self._registry:
            all_projects = self._registry.list_all()
            failed_projects = [p for p in all_projects if p.get("status") == "failed"]
            creating = [p for p in all_projects if p.get("status") == "creating"]
            analysis["project_analysis"] = {
                "total": len(all_projects),
                "done": len([p for p in all_projects if p.get("status") == "done"]),
                "failed": len(failed_projects),
                "creating": len(creating),
                "stale_creating": [p["name"] for p in creating],
            }
            if creating:
                analysis["insights"].append(
                    f"🔄 Есть {len(creating)} незавершённых проектов:"
                    f" {', '.join(p['name'] for p in creating)}")

        # 4. Инсайты из логов
        log_data = analysis["log_analysis"]
        if log_data.get("error_count", 0) > 10:
            analysis["insights"].append(
                f"🔴 Много ошибок в логах ({log_data['error_count']})."  # type: ignore[index]
                f" Частые модули: {log_data.get('error_modules', 'неизвестно')}")
        if log_data.get("loop_warnings", 0) > 0:
            analysis["insights"].append(f"🔁 Обнаружены зацикливания агента ({log_data['loop_warnings']} раз)")  # type: ignore[index]
        if log_data.get("timeout_count", 0) > 0:
            analysis["insights"].append(
                f"⏱ Таймауты Ollama ({log_data['timeout_count']} раз)"  # type: ignore[index]
                f" — возможно, нужна оптимизация промптов")

        if not analysis["insights"]:
            analysis["insights"].append("✅ Система работает стабильно, критических проблем не обнаружено")

        self._add_journal_entry("reflection", "; ".join(analysis["insights"]))
        log.ok("introspection", f"Рефлексия: {len(analysis['insights'])} инсайтов")
        return {"success": True, "analysis": analysis}

    def _analyze_recent_logs(self) -> Dict[str, Any]:
        """Анализ лог-файлов за последний день."""
        result = {
            "error_count": 0,
            "warn_count": 0,
            "error_modules": "",
            "loop_warnings": 0,
            "timeout_count": 0,
            "total_lines": 0,
            "log_files_found": 0,
        }

        # Ищем лог-файлы
        log_dirs = [
            Path(self.workspace) / "_logs",      # data_root/_logs (основное хранилище)
            Path(__file__).parent / "logs",       # fallback: рядом с модулем
        ]

        error_modules = {}
        for log_dir in log_dirs:
            if not log_dir.exists():
                continue
            for log_file in sorted(log_dir.glob("koan_*.log"), reverse=True)[:3]:
                result["log_files_found"] += 1  # type: ignore[operator]
                try:
                    lines = log_file.read_text(encoding='utf-8', errors='replace').splitlines()
                    result["total_lines"] += len(lines)  # type: ignore[operator]
                    for line in lines:
                        ll = line.lower()
                        if "✗" in line or "error" in ll or "ошибка" in ll:
                            result["error_count"] += 1  # type: ignore[operator]
                            # Извлекаем модуль: [модуль]
                            if "[" in line and "]" in line:
                                mod = line.split("[")[1].split("]")[0].strip() if "[" in line else "?"
                                error_modules[mod] = error_modules.get(mod, 0) + 1
                        if "⚠" in line or "warn" in ll:
                            result["warn_count"] += 1  # type: ignore[operator]
                        if "зацикл" in ll or "loop" in ll or "осциллир" in ll:
                            result["loop_warnings"] += 1  # type: ignore[operator]
                        if "таймаут" in ll or "timeout" in ll:
                            result["timeout_count"] += 1  # type: ignore[operator]
                except Exception:
                    continue

        if error_modules:
            top = sorted(error_modules.items(), key=lambda x: -x[1])[:5]
            result["error_modules"] = ", ".join(f"{m}({c})" for m, c in top)

        return result

    # ═══════════════════════════════════════════
    #  СИТУАЦИОННАЯ ОЦЕНКА (self_assess)
    # ═══════════════════════════════════════════

    def assess_situation(self) -> Dict[str, Any]:
        """Комплексная оценка текущей ситуации: что требует внимания."""
        assessment = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "system": {},
            "pending_work": [],
            "recent_activity": {},
            "recommendations": [],
            "health_score": 0,
        }

        score = 100  # Начинаем с идеала, вычитаем за проблемы

        # 1. Здоровье системы (быстрый чек без полной диагностики)
        sys_health = {}
        if self._ollama_check:
            sys_health["ollama"] = "ok" if self._ollama_check() else "fail"
            if sys_health["ollama"] == "fail":
                score -= 30
                assessment["recommendations"].append("🔴 Ollama недоступна — запустить ollama serve")

        if self._task_stack:
            summary = self._task_stack.summary()
            sys_health["tasks_pending"] = summary.get("pending", 0)
            sys_health["tasks_failed"] = summary.get("failed", 0)
            if summary.get("pending", 0) > 0:
                assessment["pending_work"].append(f"📋 {summary['pending']} задач в стеке ожидают обработки")
                score -= min(summary["pending"] * 2, 15)
            if summary.get("failed", 0) > 0:
                assessment["pending_work"].append(f"❌ {summary['failed']} проваленных задач требуют анализа")
                score -= min(summary["failed"] * 3, 15)

        if self._registry:
            all_projects = self._registry.list_all()
            creating = [p for p in all_projects if p.get("status") == "creating"]
            orphan = [p for p in all_projects if p.get("status") == "orphan"]
            sys_health["projects_creating"] = len(creating)
            sys_health["projects_orphan"] = len(orphan)
            if creating:
                assessment["pending_work"].append(f"🔄 {len(creating)} проектов в процессе создания")
                score -= len(creating) * 5
            if orphan:
                assessment["recommendations"].append(
                    f"🗑 {len(orphan)} осиротевших проектов"
                    f" — стоит очистить (projects clean)")
                score -= len(orphan) * 2

        # Неактивные цели
        active_goals = [g for g in self._goals["goals"] if g["status"] == "active"]
        stale_goals = []
        for g in active_goals:
            created = g.get("created_at", "")
            if created:
                try:
                    created_dt = datetime.strptime(created, "%Y-%m-%d %H:%M:%S")
                    if datetime.now() - created_dt > timedelta(days=7):
                        stale_goals.append(g)
                except ValueError:
                    pass
        if stale_goals:
            assessment["pending_work"].append(f"🎯 {len(stale_goals)} целей старше недели — нужна ревизия")
            score -= len(stale_goals) * 2

        if active_goals:
            sys_health["active_goals"] = len(active_goals)

        # Диск
        try:
            import shutil
            usage = shutil.disk_usage(self.workspace)
            free_gb = usage.free / (1024 ** 3)
            sys_health["disk_free_gb"] = round(free_gb, 1)
            if free_gb < 1:
                score -= 20
                assessment["recommendations"].append(f"💾 Критически мало места: {free_gb:.1f} ГБ")
            elif free_gb < 5:
                score -= 5
                assessment["recommendations"].append(f"💾 Место заканчивается: {free_gb:.1f} ГБ")
        except Exception:
            pass

        assessment["system"] = sys_health

        # Последняя активность из журнала
        recent = self._journal["entries"][-5:] if self._journal["entries"] else []
        assessment["recent_activity"] = {
            "journal_entries": len(self._journal["entries"]),
            "last_entries": [
                {"time": e.get("time", ""), "category": e.get("category", ""), "text": e.get("text", "")[:100]}
                for e in recent
            ]
        }

        # Рекомендации
        if not assessment["pending_work"] and not assessment["recommendations"]:
            assessment["recommendations"].append("✅ Всё в порядке. Можно заняться развитием или новыми проектами.")

        score = max(0, min(100, score))
        assessment["health_score"] = score

        self._add_journal_entry("assessment", f"Здоровье: {score}/100. Дел: {len(assessment['pending_work'])}")  # type: ignore[arg-type]
        log.ok("introspection",
               f"Оценка: {score}/100,"
               f" дел: {len(assessment['pending_work'])},"  # type: ignore[arg-type]
               f" рекомендаций: {len(assessment['recommendations'])}")  # type: ignore[arg-type]
        return {"success": True, "assessment": assessment}

    # ═══════════════════════════════════════════
    #  ПРИНЯТИЕ РЕШЕНИЙ (self_decide)
    # ═══════════════════════════════════════════

    def decide(self) -> Dict[str, Any]:
        """Решить, что делать дальше. Приоритизирует действия на основе оценки ситуации.

        Возвращает список приоритетных действий с обоснованием.
        Если подключён LLM — использует его для глубокого анализа.
        """
        # Сначала собираем оценку
        assess_result = self.assess_situation()
        assessment = assess_result.get("assessment", {})

        actions = []
        priority_counter = 0

        # Автоматические решения на основе правил
        health = assessment.get("health_score", 100)

        # Критическое: Ollama
        if assessment.get("system", {}).get("ollama") == "fail":
            priority_counter += 1
            actions.append({
                "priority": priority_counter,
                "action": "restore_ollama",
                "description": "Восстановить связь с Ollama (ollama serve)",
                "reason": "Без LLM сознание не функционирует",
                "urgency": "critical"
            })

        # Задачи в стеке
        pending = assessment.get("system", {}).get("tasks_pending", 0)
        if pending > 0:
            priority_counter += 1
            actions.append({
                "priority": priority_counter,
                "action": "process_task_stack",
                "description": f"Обработать {pending} задач из стека",
                "reason": "Накопленные задачи тормозят прогресс",
                "urgency": "high" if pending > 5 else "normal"
            })

        # Проваленные задачи
        failed = assessment.get("system", {}).get("tasks_failed", 0)
        if failed > 0:
            priority_counter += 1
            actions.append({
                "priority": priority_counter,
                "action": "analyze_failures",
                "description": f"Проанализировать {failed} проваленных задач",
                "reason": "Провалы указывают на проблемы, которые нужно решить",
                "urgency": "high"
            })

        # Очистка orphan проектов
        orphan = assessment.get("system", {}).get("projects_orphan", 0)
        if orphan > 0:
            priority_counter += 1
            actions.append({
                "priority": priority_counter,
                "action": "cleanup_orphans",
                "description": f"Очистить {orphan} осиротевших проектов",
                "reason": "Мусорные данные занимают место",
                "urgency": "low"
            })

        # Застоявшиеся цели
        active_goals = [g for g in self._goals["goals"] if g["status"] == "active"]
        if active_goals:
            priority_counter += 1
            actions.append({
                "priority": priority_counter,
                "action": "work_on_goals",
                "description": f"Продвинуть {len(active_goals)} активных целей",
                "reason": "Цели улучшения не должны застаиваться",
                "urgency": "normal"
            })

        # Регулярная диагностика
        last_diag = None
        for e in reversed(self._journal["entries"]):
            if e.get("category") == "diagnostics":
                last_diag = e.get("time", "")
                break
        if not last_diag:
            priority_counter += 1
            actions.append({
                "priority": priority_counter,
                "action": "run_diagnostics",
                "description": "Запустить полную диагностику (не было запусков)",
                "reason": "Нужна базовая проверка всех систем",
                "urgency": "normal"
            })
        else:
            try:
                last_dt = datetime.strptime(last_diag, "%Y-%m-%d %H:%M:%S")
                if datetime.now() - last_dt > timedelta(hours=24):
                    priority_counter += 1
                    actions.append({
                        "priority": priority_counter,
                        "action": "run_diagnostics",
                        "description": "Регулярная диагностика (>24ч с последней)",
                        "reason": "Периодическая проверка здоровья системы",
                        "urgency": "low"
                    })
            except ValueError:
                pass

        if not actions:
            actions.append({
                "priority": 1,
                "action": "explore",
                "description": "Всё в порядке — можно развиваться, учиться, оптимизировать",
                "reason": "Нет срочных задач",
                "urgency": "none"
            })

        decision = {
            "health_score": health,
            "actions_count": len(actions),
            "actions": actions
        }

        self._add_journal_entry("decision", f"Решение: {len(actions)} действий, здоровье {health}/100")
        return {"success": True, "decision": decision}

    # ═══════════════════════════════════════════
    #  ЦЕЛИ УЛУЧШЕНИЯ (goals)
    # ═══════════════════════════════════════════

    def add_goal(self, title: str, description: str = "",
                 priority: str = "normal", category: str = "improvement") -> Dict[str, Any]:
        """Создать цель улучшения."""
        goal_id = self._goals["next_id"]
        self._goals["next_id"] = goal_id + 1

        goal = {
            "id": goal_id,
            "title": title,
            "description": description,
            "priority": priority,
            "category": category,
            "status": "active",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "completed_at": None,
            "result": None,
        }

        self._goals["goals"].append(goal)
        self._prune_goals()
        self._save_goals()
        self._add_journal_entry("goal_created", f"Цель #{goal_id}: {title}")
        log.ok("introspection", f"Цель #{goal_id}: {title[:60]}")
        return {"success": True, "goal": goal}

    def list_goals(self, status: str = None) -> Dict[str, Any]:
        """Список целей (опционально по статусу: active, done, cancelled)."""
        goals = self._goals["goals"]
        if status:
            goals = [g for g in goals if g["status"] == status]
        items = [
            {"id": g["id"], "title": g["title"], "status": g["status"],
             "priority": g["priority"], "category": g.get("category", "")}
            for g in goals
        ]
        return {"success": True, "goals": items, "count": len(items)}

    def complete_goal(self, goal_id: int, result: str = "") -> Dict[str, Any]:
        """Отметить цель выполненной."""
        for g in self._goals["goals"]:
            if g["id"] == goal_id:
                g["status"] = "done"
                g["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                g["result"] = result
                self._save_goals()
                self._add_journal_entry("goal_done", f"Цель #{goal_id} выполнена: {g['title']}")
                log.ok("introspection", f"Цель #{goal_id} ✅")
                return {"success": True, "goal": g}
        return {"success": False, "error": f"Цель #{goal_id} не найдена"}

    # ═══════════════════════════════════════════
    #  ИНСАЙТЫ (insights — часть журнала)
    # ═══════════════════════════════════════════

    def add_insight(self, text: str, category: str = "general",
                    importance: str = "normal",
                    context_ref: str = "") -> Dict[str, Any]:
        """Записать инсайт / урок / наблюдение.

        Args:
            text:        Текст инсайта
            category:    Категория (general, reflection, task, ...)
            importance:  Важность (important, normal, minor)
            context_ref: Ссылка на контекст-источник (например reflection#12)
        """
        extra = {
            "category": category,
            "importance": importance,
        }
        if context_ref:
            extra["context_ref"] = context_ref
        entry = self._add_journal_entry("insight", text, extra=extra)
        log.ok("introspection", f"Инсайт ({category}): {text[:60]}")
        return {"success": True, "entry": entry}

    def list_insights(self, category: str = None, last_n: int = 20) -> Dict[str, Any]:
        """Получить последние инсайты."""
        insights = [e for e in self._journal["entries"] if e.get("category") == "insight"]
        if category:
            insights = [e for e in insights if e.get("extra", {}).get("category") == category]
        items = insights[-last_n:]
        return {"success": True, "insights": items, "count": len(items)}

    # ═══════════════════════════════════════════
    #  ЖУРНАЛ
    # ═══════════════════════════════════════════

    def get_journal(self, last_n: int = 20, category: str = None) -> Dict[str, Any]:
        """Читать журнал (последние N записей)."""
        entries = self._journal["entries"]
        if category:
            entries = [e for e in entries if e.get("category") == category]
        ordered = sorted(
            enumerate(entries),
            key=lambda indexed: (indexed[1].get("time", ""), indexed[0]),
        )
        items = [entry for _, entry in ordered[-last_n:]] if last_n > 0 else []
        return {"success": True, "entries": items, "count": len(items), "total": len(self._journal["entries"])}

    def _add_journal_entry(self, category: str, text: str,
                           extra: Optional[Dict] = None) -> Dict:
        """Внутренний: добавить запись в журнал."""
        entry = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "category": category,
            "text": text,
        }
        if extra:
            entry["extra"] = extra

        self._journal["entries"].append(entry)

        # Авто-обрезка
        if len(self._journal["entries"]) > self.MAX_JOURNAL_ENTRIES:
            self._journal["entries"] = self._journal["entries"][-self.MAX_JOURNAL_ENTRIES:]

        self._save_journal()
        return entry

    def _prune_goals(self):
        """Обрезать старые завершённые/отменённые цели."""
        done = [g for g in self._goals["goals"] if g["status"] in ("done", "cancelled")]
        if len(done) > self.MAX_GOALS // 2:
            done.sort(key=lambda g: g.get("completed_at", ""), reverse=True)
            keep_ids = {g["id"] for g in done[:self.MAX_GOALS // 4]}
            self._goals["goals"] = [
                g for g in self._goals["goals"]
                if g["status"] == "active" or g["id"] in keep_ids
            ]

    # ─── Persistence ───

    def _load_json(self, path: Path, default: Dict) -> Dict:
        if path.exists():
            try:
                return json.loads(path.read_text(encoding='utf-8'))
            except (json.JSONDecodeError, OSError):
                log.warn("introspection", f"Повреждённый файл: {path.name}")
        return dict(default)

    def _save_journal(self):
        self._atomic_write(self._journal_file, self._journal)

    def _save_goals(self):
        self._atomic_write(self._goals_file, self._goals)

    def _atomic_write(self, path: Path, data: Dict):
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(str(tmp), str(path))
