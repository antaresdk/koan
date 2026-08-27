"""
Koan Tools — центральный диспетчер вызовов (Mixin).

Маршрутизация call(), автокоррекция параметров, фиксинг путей,
логирование в activity/GUI.

Включает ToolGuard — circuit breaker для защиты от зависших/крашащихся инструментов:
- Универсальный таймаут на все вызовы (TOOL_CALL_TIMEOUT)
- Трекинг consecutive failures per tool
- Авто-отключение (circuit open) после CIRCUIT_BREAKER_THRESHOLD последовательных ошибок
- Авто-восстановление через CIRCUIT_RECOVERY_SEC секунд
- Ограничение размера ответа (MAX_RESULT_SIZE)
"""

import time
import json
import concurrent.futures
from pathlib import Path
from typing import Dict, Any, Optional

from feature_flags import GRAPH_GATEWAY_ENABLED, GRAPH_INGRESS_ENABLED, GRAPH_INTERNAL_ONLY_ENFORCED
from gateway_policy import is_gateway_mandatory
from logger import log


class DispatcherMixin:
    """Mixin: вызов инструментов по имени с автокоррекцией, логированием и защитой (ToolGuard)."""

    # ── ToolGuard: защита от зависших и крашащихся инструментов ──
    TOOL_CALL_TIMEOUT = 120          # Универсальный таймаут на любой call() (секунды)
    CIRCUIT_BREAKER_THRESHOLD = 3    # После N последовательных ошибок — отключить инструмент
    CIRCUIT_RECOVERY_SEC = 600       # Через сколько секунд попробовать снова (10 мин)
    MAX_RESULT_SIZE = 64_000         # Макс размер результата (символов JSON), обрезка
    _AUTO_SUBTASK_DEDUPE_SEC = 24 * 60 * 60
    # Инструменты, которые НЕЛЬЗЯ отключать circuit breaker'ом
    _CRITICAL_TOOLS = frozenset({
        "read_file", "write_file", "list_dir", "tree", "shell",
        "task_add", "task_list", "task_done", "task_fail", "task_detail",
        "reflection_list", "reflection_status", "reflection_toggle",
        "tool_categories", "tools_in_category",
    })
    # Инструменты с увеличенным таймаутом (содержат внутренние циклы/ожидания)
    _LONG_RUNNING_TOOLS: Dict[str, int] = {
        "resource_connect": 600,   # vision login + user wait (до 5 мин)
        "resource_check": 300,     # browser open + auth check
        "resource_fetch": 300,     # page load + extract
        "refresh_session_state": 300,  # refresh via runtime probe or credential inference
        "intent_execute": 300,     # graph match + recipe execution
        "capability_execute": 600,  # delegated capability execution may include connect/fetch
        "surface_detect": 300,     # runtime probe + observation packet
        "check_and_fetch": 600,    # check + connect + fetch
    }

    def _init_tool_guard(self):
        """Инициализация ToolGuard (вызывается из ToolsManager.__init__ или лениво)."""
        if not hasattr(self, '_tg_failures'):
            self._tg_failures: Dict[str, int] = {}      # tool → consecutive failure count
            self._tg_disabled: Dict[str, float] = {}     # tool → timestamp when disabled
            self._tg_circuit_opens: Dict[str, int] = {}  # tool → how many times circuit opened
            self._tg_total_errors: Dict[str, int] = {}   # tool → total error count (stats)
            self._tg_total_timeouts: Dict[str, int] = {} # tool → total timeout count
            self._tg_total_calls: Dict[str, int] = {}    # tool → total call count
            self._tg_total_successes: Dict[str, int] = {} # tool → total success count
        if not hasattr(self, '_task_context'):
            self._task_context = ""  # контекст текущей задачи (для ErrorLearner)

    def _tg_emit_circuit_open(self, tool_name: str, *, count: int,
                              error: str, is_timeout: bool = False) -> None:
        """Emit a feed event when a tool circuit opens."""
        feed = getattr(self, 'feed', None)
        if feed is None or not hasattr(feed, 'push'):
            return
        try:
            feed.push(
                "tool_circuit_open",
                f"Tool disabled: {tool_name}",
                body=(
                    f"ToolGuard opened circuit for '{tool_name}' after {count} consecutive failures. "
                    f"Recovery in {self.CIRCUIT_RECOVERY_SEC}s. "
                    f"Last error: {error[:200]}"
                ),
                source="koan",
                data={
                    "tool_name": tool_name,
                    "consecutive_failures": count,
                    "recovery_sec": self.CIRCUIT_RECOVERY_SEC,
                    "is_timeout": bool(is_timeout),
                    "error": error[:200],
                },
            )
        except Exception:
            pass

    def _record_error_lesson(self, tool_name: str, kwargs: Dict, error: str):
        """Записать ошибку в ErrorLearner (если подключён)."""
        el = getattr(self, 'error_learner', None)
        if el:
            try:
                el.record_tool_error(
                    tool_name, kwargs, error,
                    task_context=getattr(self, '_task_context', ''),
                )
            except Exception:
                pass  # ErrorLearner не должен ломать диспетчер

    def _emit_runtime_action(self, tool_name: str, kwargs: Dict[str, Any]) -> None:
        """Best-effort runtime_action signal for autonomy phase 2.

        The payload intentionally contains only structural metadata so tool
        calls feed the short-lived signal window without leaking full user
        content or secrets into autonomy raw events.
        """
        sw = getattr(self, 'signal_window', None)
        if sw is None:
            return
        try:
            sw.write(
                kind='runtime_action',
                ts=time.time(),
                source_device_id='host',
                payload={
                    'tool_name': tool_name,
                    'arg_count': len(kwargs),
                    'args_keys': sorted(str(key) for key in kwargs.keys())[:20],
                    'process': 'koan',
                },
                provenance={'emitter': 'dispatcher'},
            )
        except Exception:
            pass

    def _graph_ingress_is_enabled(self) -> bool:
        flags = getattr(self, 'feature_flags', None)
        if flags is None or not hasattr(flags, 'get'):
            return False
        try:
            return bool(flags.get(GRAPH_INGRESS_ENABLED, default=False))
        except Exception:
            return False

    def _internal_only_enforcement_enabled(self) -> bool:
        flags = getattr(self, 'feature_flags', None)
        if flags is None or not hasattr(flags, 'get'):
            return False
        try:
            return bool(flags.get(GRAPH_INTERNAL_ONLY_ENFORCED, default=False))
        except Exception:
            return False

    def _graph_gateway_enabled(self) -> bool:
        """Phase 4: returns True iff ``graph_gateway_enabled`` flag is on.

        When the flag is off (default), gateway enforcement is dormant and
        every tool runs as before — this preserves the opt-in rollout
        contract established in Phase 3.
        """
        flags = getattr(self, 'feature_flags', None)
        if flags is None or not hasattr(flags, 'get'):
            return False
        try:
            return bool(flags.get(GRAPH_GATEWAY_ENABLED, default=False))
        except Exception:
            return False

    def _is_internal_only_tool(self, tool_name: str) -> bool:
        getter = getattr(self, 'get_tool_visibility', None)
        if not callable(getter):
            return False
        try:
            return getter(tool_name) == "internal"
        except Exception:
            return False

    def _internal_call_allowed(self) -> bool:
        """Phase 2b: gateway / runtime контекст пропускает internal-only вызовы.

        Проверяет два маркера: явный ``_graph_gateway_active`` (поднимает GraphGateway)
        и ``_runtime_probe_active`` (поднимает channel runtime / surface detector).
        """
        if getattr(self, '_graph_gateway_active', False):
            return True
        if getattr(self, '_runtime_probe_active', False):
            return True
        return False

    def _graph_processing_mode_for_tool(self, tool_name: str) -> str:
        modes = getattr(self, '_graph_processing_modes', None)
        if isinstance(modes, dict):
            mode = modes.get(tool_name)
            if isinstance(mode, str) and mode:
                return mode
        classifier = getattr(self, '_classify_graph_processing_mode', None)
        if callable(classifier):
            try:
                mode = classifier(tool_name)
            except Exception:
                mode = None
            if isinstance(mode, str) and mode:
                return mode
        return "ingress_only"

    def _enter_graph_ingress(
        self,
        tool_name: str,
        kwargs: Dict[str, Any],
        *,
        outcome: str = "started",
        set_current: bool = True,
    ) -> Optional[str]:
        if not self._graph_ingress_is_enabled():
            return None
        ingress = getattr(self, 'graph_ingress', None)
        if ingress is None or not hasattr(ingress, 'before_call'):
            return None
        try:
            record = ingress.before_call(
                tool_name=tool_name,
                kwargs=dict(kwargs),
                actor=str(getattr(self, '_current_actor', None) or "koan"),
                graph_processing_mode=self._graph_processing_mode_for_tool(tool_name),
                action_id=getattr(self, '_current_action_id', None),
                correlation_id=getattr(self, '_current_correlation_id', None),
                outcome=outcome,
            )
        except Exception:
            return None
        operation_id = getattr(record, 'operation_id', None)
        if operation_id and set_current:
            self._current_operation_id = operation_id
        # Section 2 wiring: best-effort target resolution for bounded_sync
        # tools — registers file/repository/process node and touches working
        # set. Never raises; resolver is constructed in ToolsManager.
        self._resolve_working_set_targets(tool_name, kwargs)
        return operation_id

    def _resolve_working_set_targets(
        self,
        tool_name: str,
        kwargs: Dict[str, Any],
    ) -> None:
        """Best-effort: call WorkingSetResolver for bounded_sync tools.

        Silent — any failure (missing resolver, unknown tool, malformed
        kwargs) is swallowed. The resolver itself never raises; this guard
        catches construction-time issues only.
        """
        resolver = getattr(self, 'working_set_resolver', None)
        if resolver is None:
            return
        try:
            mode = self._graph_processing_mode_for_tool(tool_name)
            if mode != "bounded_sync":
                return
            resolver.resolve(tool_name, kwargs)
        except Exception:
            return

    def _tg_check_circuit(self, tool_name: str) -> bool:
        """Проверить: можно ли вызвать инструмент (circuit breaker).
        Returns True если инструмент доступен, False если отключён."""
        self._init_tool_guard()
        if tool_name not in self._tg_disabled:
            return True
        # Проверяем: может уже прошло время восстановления?
        disabled_at = self._tg_disabled[tool_name]
        if time.monotonic() - disabled_at >= self.CIRCUIT_RECOVERY_SEC:
            # Half-open: даём шанс
            del self._tg_disabled[tool_name]
            self._tg_failures[tool_name] = 0
            log.action("tool_guard", f"🔄 {tool_name} — попытка восстановления (circuit half-open)")
            return True
        return False

    def _tg_record_success(self, tool_name: str):
        """Записать успех — сбрасывает счётчик ошибок."""
        self._init_tool_guard()
        self._tg_failures[tool_name] = 0
        self._tg_total_successes[tool_name] = self._tg_total_successes.get(tool_name, 0) + 1
        # Если был в half-open и преуспел — полное восстановление
        self._tg_disabled.pop(tool_name, None)

    def _tg_clear_failure_streak(self, tool_name: str):
        """Reset a failure streak without counting the call as a success."""
        self._init_tool_guard()
        self._tg_failures[tool_name] = 0
        self._tg_disabled.pop(tool_name, None)

    def _tg_should_ignore_failure(self, tool_name: str, result: Any) -> bool:
        """Expected misses should not contribute to ToolGuard failure counts."""
        if tool_name != "credential_get" or not isinstance(result, dict):
            return False
        error = str(result.get("error") or "").lower()
        return "не найден" in error or "not found" in error

    def _tg_record_failure(self, tool_name: str, error: str, is_timeout: bool = False):
        """Записать ошибку — может отключить инструмент."""
        self._init_tool_guard()
        count = self._tg_failures.get(tool_name, 0) + 1
        self._tg_failures[tool_name] = count
        self._tg_total_errors[tool_name] = self._tg_total_errors.get(tool_name, 0) + 1
        if is_timeout:
            self._tg_total_timeouts[tool_name] = self._tg_total_timeouts.get(tool_name, 0) + 1
        # Circuit breaker: отключаем если слишком много ошибок подряд
        if (
            count >= self.CIRCUIT_BREAKER_THRESHOLD
            and tool_name not in self._CRITICAL_TOOLS
            and tool_name not in self._tg_disabled
        ):
            self._tg_disabled[tool_name] = time.monotonic()
            self._tg_circuit_opens[tool_name] = self._tg_circuit_opens.get(tool_name, 0) + 1
            log.warn("tool_guard",
                f"🔴 {tool_name} ОТКЛЮЧЁН (circuit open): "
                f"{count} ошибок подряд, последняя: {error[:80]}. "
                f"Авто-восстановление через {self.CIRCUIT_RECOVERY_SEC}с")
            self._tg_emit_circuit_open(
                tool_name,
                count=count,
                error=error,
                is_timeout=is_timeout,
            )

    def _tg_truncate_result(self, result: Any) -> Any:
        """Обрезать слишком большой результат."""
        if not isinstance(result, dict):
            return result
        try:
            result_json = json.dumps(result, ensure_ascii=False, default=str)
            if len(result_json) > self.MAX_RESULT_SIZE:
                # Пытаемся обрезать content/output/stdout поля
                for key in ("content", "output", "stdout", "result", "data", "items"):
                    if key in result and isinstance(result[key], str) and len(result[key]) > self.MAX_RESULT_SIZE // 2:
                        half = self.MAX_RESULT_SIZE // 2
                        result[key] = result[key][:half] + f"\n... [обрезано, всего {len(result[key])} символов]"
                        return result
                    if key in result and isinstance(result[key], list) and len(result[key]) > 200:
                        original_len = len(result[key])
                        result[key] = result[key][:200]
                        result[f"_{key}_truncated"] = f"Показано 200 из {original_len}"
                        return result
        except Exception:
            pass
        return result

    def tool_guard_status(self) -> Dict[str, Any]:
        """Статус ToolGuard: отключённые инструменты, статистика ошибок."""
        self._init_tool_guard()
        now = time.monotonic()
        disabled = {}
        for tool, ts in self._tg_disabled.items():
            remaining = max(0, self.CIRCUIT_RECOVERY_SEC - (now - ts))
            disabled[tool] = {
                "consecutive_failures": self._tg_failures.get(tool, 0),
                "circuit_open_count": self._tg_circuit_opens.get(tool, 0),
                "recovery_in_sec": round(remaining),
                "total_errors": self._tg_total_errors.get(tool, 0),
                "total_timeouts": self._tg_total_timeouts.get(tool, 0),
            }
        # Топ инструментов с ошибками (не отключённых)
        problematic = {}
        for tool, count in sorted(self._tg_total_errors.items(), key=lambda x: -x[1])[:10]:
            if tool not in self._tg_disabled:
                problematic[tool] = {
                    "total_errors": count,
                    "total_timeouts": self._tg_total_timeouts.get(tool, 0),
                    "circuit_open_count": self._tg_circuit_opens.get(tool, 0),
                    "consecutive_failures": self._tg_failures.get(tool, 0),
                }
        # Top tools by call count
        top_tools = {}
        for tool, count in sorted(self._tg_total_calls.items(), key=lambda x: -x[1])[:20]:
            successes = self._tg_total_successes.get(tool, 0)
            errors = self._tg_total_errors.get(tool, 0)
            top_tools[tool] = {
                "calls": count,
                "successes": successes,
                "errors": errors,
                "timeouts": self._tg_total_timeouts.get(tool, 0),
                "error_rate": round(errors / count, 3) if count > 0 else 0.0,
            }
        return {
            "disabled_tools": disabled,
            "problematic_tools": problematic,
            "top_tools": top_tools,
            "total_calls": sum(self._tg_total_calls.values()),
            "total_circuit_opens": sum(self._tg_circuit_opens.values()),
            "total_successes": sum(self._tg_total_successes.values()),
            "total_errors": sum(self._tg_total_errors.values()),
            "timeout_sec": self.TOOL_CALL_TIMEOUT,
            "circuit_threshold": self.CIRCUIT_BREAKER_THRESHOLD,
            "recovery_sec": self.CIRCUIT_RECOVERY_SEC,
        }

    # ── Автокоррекция параметров (LLM часто путает имена) ──
    _PARAM_ALIASES = {
        "grep":              {"files": "file_pattern", "file": "path", "dir": "path"},
        "extract_functions": {"file": "path", "filename": "path"},
        "read_file":         {"lines": None, "file": "path", "filename": "path"},
        "count_lines":       {"file": "path", "filename": "path"},
        "file_info":         {"file": "path", "filename": "path"},
        "diff":              {"a": "file_a", "b": "file_b"},
        "find":              {"name": "pattern", "glob": "pattern"},
        "tree":              {"depth": "max_depth", "level": "max_depth", "levels": "max_depth"},
        "shell":             {"cmd": "command", "exec": "command", "run": "command"},
        "run_command":       {"cmd": "command", "exec": "command", "run": "command"},
    }

    def _fix_project_path(self, path: str) -> str:
        """Исправить путь если он ведёт не в папку проекта."""
        if not self._project_dir:
            return path

        p = Path(path)
        project_dir = Path(self._project_dir)
        projects_base = Path(self.projects_dir)

        try:
            # Нормализуем для сравнения
            norm_path = str(p.resolve()).replace("\\", "/").lower()
            norm_proj = str(project_dir.resolve()).replace("\\", "/").lower()

            # Если путь уже внутри project_dir — не трогаем
            if norm_path.startswith(norm_proj):
                return path

            # Если путь ведёт в projects/ но не в нашу подпапку — перенаправить
            norm_projects = str(projects_base.resolve()).replace("\\", "/").lower()
            if norm_path.startswith(norm_projects):
                # Часть после projects/
                after = str(p)[len(str(projects_base)):]
                after = after.lstrip("/\\")
                if after:
                    parts = Path(after).parts
                    project_name = project_dir.name
                    if parts[0] != project_name:
                        # Файл в чужой подпапке или прямо в projects/ — в нашу папку
                        fixed = str(project_dir / after)
                        log.warn("tools", f"Путь исправлен: {path} → {fixed}")
                        return fixed
                else:
                    return str(project_dir)

            # Если путь вообще не в projects/ — перенаправить
            if not norm_path.startswith(norm_projects) and not norm_path.startswith(norm_proj):
                # Относительный путь или путь вне projects — подставляем project_dir
                if not p.is_absolute():
                    fixed = str(project_dir / path)
                    log.warn("tools", f"Путь исправлен: {path} → {fixed}")
                    return fixed

        except Exception:
            pass

        return path

    # ── Anti-recursion: track subtasks created by unknown-tool handler ──
    _MAX_AUTO_SUBTASKS = 2  # Max auto-created tasks per parent task before aborting

    def _find_tools_by_intent(self, name: str, max_results: int = 3):
        """Найти инструменты по НАМЕРЕНИЮ (семантический поиск по описаниям).

        Вместо fuzzy matching по имени — ищем по описаниям инструментов.
        'plugin_list' → intent: "list plugins" → находит инструменты
        у которых в описании есть "list" + "plugin".

        Returns: (matches, is_confident)
            matches: [(tool_name, description, score), ...]
            is_confident: True = matches closely cover the original intent,
                          False = vague/partial matches (caller should also
                          create a subtask for missing functionality)
        """
        if not hasattr(self, '_registry') or not self._registry:
            return [], False

        # Extract intent keywords from tool name
        bare = name.lower().replace("plugin:", "").replace("plugin__", "")
        keywords = [w for w in bare.replace("-", "_").split("_") if len(w) >= 2]
        if not keywords:
            return [], False

        # Expand common intent words
        _INTENT_SYNONYMS = {
            "list": ["list", "show", "all", "enumerate", "status"],
            "get": ["get", "read", "detail", "info", "view", "show"],
            "add": ["add", "create", "new", "push"],
            "delete": ["delete", "remove", "drop"],
            "edit": ["edit", "update", "modify", "change", "replace"],
            "search": ["search", "find", "query", "lookup", "grep"],
            "run": ["run", "execute", "start", "launch"],
        }

        expanded = set(keywords)
        for kw in keywords:
            if kw in _INTENT_SYNONYMS:
                expanded.update(_INTENT_SYNONYMS[kw])

        # Get all tool descriptions
        try:
            all_descriptions = self.list_tools()  # {name: description}
        except Exception:
            all_descriptions = {k: k for k in self._registry}

        scored = []
        for tool_name, desc in all_descriptions.items():
            desc_lower = (desc or "").lower()
            tool_lower = tool_name.lower().replace("plugin:", "")

            score = 0
            orig_hits = 0  # count of ORIGINAL keywords found in description

            for kw in expanded:
                if kw in desc_lower:
                    score += 3
                if kw in tool_lower:
                    score += 1

            # Count original (non-expanded) keyword coverage
            for kw in keywords:
                if kw in desc_lower:
                    orig_hits += 1

            # Bonus: ALL original keywords present in description
            if orig_hits == len(keywords):
                score += 5  # perfect intent match

            if score >= 4:  # minimum threshold
                scored.append((tool_name, desc[:100], score, orig_hits))

        scored.sort(key=lambda x: -x[2])
        top = scored[:max_results]

        if not top:
            return [], False

        # ── Confidence check ──
        # Confident = top match covers ALL original keywords in its description
        # AND score is high enough (not just synonym noise)
        top_orig_hits = top[0][3]
        top_score = top[0][2]
        # All original keywords found AND strong score → confident
        is_confident = (top_orig_hits == len(keywords) and top_score >= 6)

        # Strip internal orig_hits from output
        matches = [(n, d, s) for n, d, s, _ in top]

        log.data("tools", "intent_search",
                 f"'{name}' → keywords={keywords}, "
                 f"top={matches[0][0]}(score={matches[0][2]}), "
                 f"orig_coverage={top_orig_hits}/{len(keywords)}, "
                 f"confident={is_confident}")

        return matches, is_confident

    def _track_auto_subtask(self, tool_name: str) -> bool:
        """Track auto-created subtasks. Returns False if limit reached (should abort)."""
        if not hasattr(self, '_auto_subtask_count'):
            self._auto_subtask_count = 0
        self._auto_subtask_count += 1
        if self._auto_subtask_count > self._MAX_AUTO_SUBTASKS:
            log.warn("tools", f"Anti-recursion: {self._auto_subtask_count} "
                     f"auto-subtasks created for unknown tools, aborting")
            return False
        return True

    @staticmethod
    def _parse_created_at_ts(value: Any) -> float:
        if isinstance(value, (int, float)):
            return float(value)
        if not value:
            return 0.0
        text = str(value).strip()
        if not text:
            return 0.0
        text = text.replace("T", " ")
        if text.endswith("Z"):
            text = text[:-1]
        if "." in text:
            text = text.split(".", 1)[0]
        try:
            return time.mktime(time.strptime(text[:19], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            return 0.0

    def _find_recent_auto_subtask(self, task_title: str) -> Dict[str, Any]:
        ts = getattr(self, "task_stack", None)
        if ts is None or not hasattr(ts, "list_tasks"):
            return {}
        cutoff_ts = time.time() - self._AUTO_SUBTASK_DEDUPE_SEC
        try:
            tasks = ts.list_tasks()
        except Exception:
            return {}
        for task in reversed(tasks or []):
            if str(task.get("title") or "").strip() != task_title:
                continue
            if str(task.get("source") or "").strip() != "auto_missing_tool":
                continue
            created_ts = self._parse_created_at_ts(
                task.get("created_at") or task.get("created") or task.get("updated_at")
            )
            if created_ts <= 0 or created_ts >= cutoff_ts:
                return task
        return {}

    def _handle_unknown_tool(self, tool_name: str, kwargs: dict) -> Dict[str, Any]:
        """Умная обработка несуществующего инструмента.

        3 уровня реакции:
        1. Confident match → подсказка (ЛЛМ ошиблась названием, инструмент есть)
        2. Weak match → подсказка + создание задачи + pause parent
           (может подойдёт существующий, но скорее всего нужен новый)
        3. No match → создание задачи + pause parent
           (функционала точно нет)

        Anti-recursion: не более _MAX_AUTO_SUBTASKS автозадач.
        """
        # ── Phase 1: Intent-based search ──
        matches, is_confident = self._find_tools_by_intent(tool_name)

        if matches and is_confident:
            # ── Tier 1: Confident match — just suggest, no subtask ──
            # All original keywords found with high score → likely a name typo
            suggestions = []
            for name, desc, score in matches:
                suggestions.append(f"  • {name}: {desc}")
            hint = (
                f"Инструмент '{tool_name}' не существует. "
                f"По функционалу подходят:\n"
                + "\n".join(suggestions)
                + "\n\nВызови один из предложенных инструментов."
            )
            log.warn("tools", f"Unknown tool '{tool_name}', "
                     f"confident match: {[m[0] for m in matches]}")
            return {
                "success": False,
                "error": hint,
                "similar_tools": [m[0] for m in matches],
            }

        # ── Tier 2 & 3: Need a subtask (with or without weak suggestions) ──
        # Check anti-recursion limit
        if not self._track_auto_subtask(tool_name):
            return {
                "success": False,
                "error": (
                    f"Инструмент '{tool_name}' не существует и достигнут "
                    f"лимит автосоздания задач ({self._MAX_AUTO_SUBTASKS}). "
                    f"Заверши текущую задачу — нужные инструменты будут "
                    f"реализованы отдельно."
                ),
                "similar_tools": [],
                "abort_recommended": True,
            }

        # ── Guard: не создавать задачи для внешних/MCP/Copilot инструментов ──
        _SKIP_AUTO_TASK_PREFIXES = (
            "copilot_", "mcp_", "vscode_", "github_", "gitlens_",
            "koan_",  # MCP endpoint names, not internal tools
        )
        if any(tool_name.lower().startswith(p) for p in _SKIP_AUTO_TASK_PREFIXES):
            log.warn("tools", f"Skip auto-task for external tool name: {tool_name}")
            return {
                "success": False,
                "error": (
                    f"Инструмент '{tool_name}' не существует. "
                    f"Это похоже на внешний инструмент (MCP/Copilot), "
                    f"а не внутренний инструмент Koan."
                ),
                "similar_tools": [m[0] for m in matches] if matches else [],
            }

        task_title = f"Реализовать инструмент: {tool_name}"
        existing = self._find_recent_auto_subtask(task_title)
        if existing:
            existing_id = existing.get("id", 0)
            log.warn(
                "tools",
                f"Skip duplicate auto-task for missing tool: {tool_name} "
                f"(existing #{existing_id})",
            )
            return {
                "success": False,
                "error": (
                    f"Инструмент '{tool_name}' не существует. "
                    f"Задача на реализацию уже создана за последние 24 часа"
                    + (f" (#{existing_id})." if existing_id else ".")
                ),
                "similar_tools": [m[0] for m in matches] if matches else [],
                "existing_task_id": existing_id,
            }

        # Create task to implement the missing tool
        task_desc = (
            f"ЛЛМ вызвала несуществующий инструмент '{tool_name}' "
            f"с аргументами: {json.dumps(kwargs, ensure_ascii=False, default=str)[:300]}.\n"
            f"Нужно определить: можно ли добавить этот функционал как "
            f"встроенный инструмент или плагин."
        )
        subtask_id = 0
        try:
            ts = getattr(self, 'task_stack', None)
            if ts:
                parent_id = getattr(self, '_current_bg_task_id', 0)
                ctx_ref = f"task#{parent_id}" if parent_id else ""
                task = ts.add(task_title, task_desc,
                              source="auto_missing_tool", priority="low",
                              context_ref=ctx_ref)
                subtask_id = task.get("id", 0)
                task_info = f" Создана задача #{subtask_id}: '{task_title}'."
                log.action("tools", f"Auto-task #{subtask_id} created for "
                           f"missing tool: {tool_name} (parent=#{parent_id})")
            else:
                task_info = ""
        except Exception as e:
            task_info = ""
            log.warn("tools", f"Failed to create auto-task: {e}")

        should_pause = bool(subtask_id)

        if matches:
            # ── Tier 2: Weak match — suggest + create subtask + pause ──
            # Partial keyword coverage → might help, but probably need new tool
            suggestions = []
            for name, desc, score in matches:
                suggestions.append(f"  • {name}: {desc}")
            hint = (
                f"Инструмент '{tool_name}' не существует. "
                f"Возможно, подойдут (неточное совпадение):\n"
                + "\n".join(suggestions)
                + "\n\nНо скорее всего нужный функционал отсутствует."
                + (f"{task_info}" if task_info else "")
                + ("\nТекущая задача будет приостановлена до реализации."
                   if should_pause else "")
            )
            log.warn("tools", f"Unknown tool '{tool_name}', "
                     f"weak match: {[m[0] for m in matches]}, "
                     f"creating subtask #{subtask_id}")
        else:
            # ── Tier 3: No match at all ──
            hint = (
                f"Инструмент '{tool_name}' не существует и аналогов не найдено. "
                f"Такого функционала пока нет."
                + (f"{task_info}" if task_info else "")
                + ("\nТекущая задача будет приостановлена до реализации."
                   if should_pause else
                   "\nПродолжи выполнение задачи другими доступными "
                   "инструментами или заверши с описанием того, что не "
                   "удалось сделать.")
            )

        return {
            "success": False,
            "error": hint,
            "similar_tools": [m[0] for m in matches],
            "missing_tool_task_created": bool(task_info),
            "pause_parent": should_pause,
            "subtask_id": subtask_id,
        }

    def call(self, tool_name: str, **kwargs) -> Dict[str, Any]:
        """Вызвать инструмент по имени (с ToolGuard: таймаут + circuit breaker)."""
        self._init_tool_guard()

        # API-safe нормализация: LLM видит plugin__name (OpenAI не любит ':'),
        # но в реестре инструмент зарегистрирован как plugin:name. Поддерживаем оба.
        if tool_name.startswith("plugin__"):
            tool_name = "plugin:" + tool_name[len("plugin__"):]

        # Поддержка вызова плагинов: plugin:name или просто name если плагин
        if tool_name not in self._registry and not tool_name.startswith("plugin:"):
            # Проверяем — может это имя плагина без префикса
            if self.plugin_loader.has_plugin(tool_name):
                tool_name = f"plugin:{tool_name}"
            else:
                # ── Smart unknown tool response ──
                # Вместо провала задачи — помогаем ЛЛМ найти правильный инструмент
                from tool_normalizer import resolve_tool_name
                resolved = resolve_tool_name(tool_name, self._registry)
                if resolved:
                    log.warn("tools", f"Автокоррекция: {tool_name} → {resolved}")
                    tool_name = resolved
                else:
                    return self._handle_unknown_tool(tool_name, kwargs)

        # ── Circuit breaker: проверяем не отключён ли инструмент ──
        if not self._tg_check_circuit(tool_name):
            # Phase 1 invariant: trace circuit-open even though the tool body never runs.
            # The ledger row gets ``outcome="circuit_open"`` and does not pin
            # ``_current_operation_id``, so subsequent calls stay clean.
            self._enter_graph_ingress(
                tool_name, kwargs, outcome="circuit_open", set_current=False,
            )
            remaining = max(0, self.CIRCUIT_RECOVERY_SEC - (time.monotonic() - self._tg_disabled.get(tool_name, 0)))
            return {
                "success": False,
                "error": (
                    f"⛔ Инструмент '{tool_name}' временно отключён (circuit breaker): "
                    f"{self._tg_failures.get(tool_name, 0)} ошибок подряд. "
                    f"Авто-восстановление через {int(remaining)}с. "
                    f"Используй другой инструмент."
                ),
                "circuit_breaker": True,
            }

        # ── Phase 2b: internal-only enforcement (под флагом) ──
        if (
            self._internal_only_enforcement_enabled()
            and self._is_internal_only_tool(tool_name)
            and not self._internal_call_allowed()
        ):
            # Trace отказ доступа в ledger, но не контаминируем _current_operation_id.
            self._enter_graph_ingress(
                tool_name, kwargs, outcome="internal_only_blocked", set_current=False,
            )
            return {
                "success": False,
                "error": (
                    f"⛔ Инструмент '{tool_name}' помечен как internal — "
                    f"прямой вызов запрещён под флагом graph_internal_only_enforced. "
                    f"Используй public-обёртку (channel_*/intent_execute/capability_execute) "
                    f"через GraphGateway."
                ),
                "internal_only_blocked": True,
            }

        # ── Phase 4: gateway-mandatory enforcement (под флагом) ──
        # Узкий список (Telegram + один web-resource fetch) обязан проходить
        # через GraphGateway. Когда флаг graph_gateway_enabled выключен —
        # проверка спит. Когда включён, но вызов идёт мимо gateway
        # (нет _graph_gateway_active=True), возвращаем структурированный отказ.
        if (
            self._graph_gateway_enabled()
            and not getattr(self, '_graph_gateway_active', False)
            and is_gateway_mandatory(tool_name, registry=self._registry)
        ):
            self._enter_graph_ingress(
                tool_name, kwargs, outcome="gateway_required", set_current=False,
            )
            return {
                "success": False,
                "error": (
                    f"⛔ Инструмент '{tool_name}' обязан проходить через GraphGateway "
                    f"под флагом graph_gateway_enabled. Прямой вызов запрещён. "
                    f"Используй gateway.execute(tool_name, actor=..., intent=...)."
                ),
                "gateway_required": True,
            }

        # ── Unwrap: LLM иногда оборачивает все параметры в {"args": {...}} ──
        if "args" in kwargs and isinstance(kwargs["args"], dict) and len(kwargs) == 1:
            log.warn("tools", f"{tool_name}: unwrap лишнего 'args' dict")
            kwargs = kwargs["args"]

        # ── Автокоррекция параметров ──
        if tool_name in self._PARAM_ALIASES:
            aliases = self._PARAM_ALIASES[tool_name]
            for bad_name, good_name in aliases.items():
                if bad_name in kwargs:
                    val = kwargs.pop(bad_name)
                    if good_name is None:
                        # Особый случай: read_file(lines=[1,50]) → start_line/end_line
                        if isinstance(val, (list, tuple)) and len(val) >= 2:
                            kwargs.setdefault("start_line", val[0])
                            kwargs.setdefault("end_line", val[1])
                    elif good_name not in kwargs:
                        # Если LLM передал список вместо строки — берём первый элемент
                        if isinstance(val, (list, tuple)):
                            val = val[0] if val else ""
                        kwargs[good_name] = val

        # Исправляем пути для файловых операций
        _file_tools = ("mkdir", "write_file", "append_file", "replace_in_file",
                        "multi_replace_in_file", "insert_at_line", "move", "copy", "delete")
        if self._project_dir and tool_name in _file_tools:
            if "path" in kwargs:
                kwargs["path"] = self._fix_project_path(kwargs["path"])
            if "src" in kwargs:
                kwargs["src"] = self._fix_project_path(kwargs["src"])
            if "dst" in kwargs:
                kwargs["dst"] = self._fix_project_path(kwargs["dst"])

        previous_operation_id = getattr(self, '_current_operation_id', None)
        operation_id = self._enter_graph_ingress(tool_name, kwargs)

        call_timeout = self.TOOL_CALL_TIMEOUT  # может быть увеличен для плагинов с TOOL_TIMEOUT
        try:
            args_str = ", ".join(f"{k}={v}" for k, v in kwargs.items())[:60]
            log.action("tools", tool_name, args_str)
            self._tg_total_calls[tool_name] = self._tg_total_calls.get(tool_name, 0) + 1
            self._emit_runtime_action(tool_name, kwargs)

            # Push to activity log for GUI
            if hasattr(self, '_activity_log') and self._activity_log is not None:
                self._activity_log.push("tool_call", tool_name, {"args": args_str})
                # Also push via SSE
                if self._gui_events is not None:
                    self._gui_events.put({"event": "activity", "data": {
                        "type": "tool_call", "tool": tool_name, "args": args_str
                    }})

            # Presence: announce tool_call state
            try:
                from presence_bus import PresenceBus
                PresenceBus.instance().publish(
                    "tool_call",
                    detail=tool_name,
                    correlation_id=getattr(self, '_current_correlation_id', None),
                )
            except Exception:
                pass

            # ── Вызов с таймаутом (ToolGuard) ──
            # Быстрые safe-инструменты без ThreadPool overhead
            _FAST_TOOLS = {
                "task_add", "task_list", "task_detail", "task_done", "task_fail",
                "tool_categories", "tools_in_category",
                "reflection_status", "reflection_toggle",
                "credential_list", "credential_list_by_service", "credential_get",
                "schedule_list",
                "activity_summary", "activity_status", "activity_toggle",
                "gui_toast", "gui_suggest",
                "feed_read", "feed_search", "feed_push",
                "koan_status", "token_stats", "balance_info",
                "project_list", "project_info",
                "tool_guard_status", "tool_guard_reset",
            }
            if tool_name in _FAST_TOOLS:
                # Быстрые инструменты — прямой вызов без ThreadPool
                result = self._registry[tool_name](**kwargs)
            else:
                # Долгие встроенные инструменты — увеличенный таймаут
                if tool_name in self._LONG_RUNNING_TOOLS:
                    call_timeout = self._LONG_RUNNING_TOOLS[tool_name]

                # Плагины могут иметь кастомный TOOL_TIMEOUT — учитываем
                if tool_name.startswith("plugin:"):
                    pname = tool_name[len("plugin:"):]
                    try:
                        plugin_meta = self.plugin_loader._plugins.get(pname)
                    except Exception:
                        plugin_meta = None
                    if plugin_meta and isinstance(plugin_meta, dict):
                        custom_to = plugin_meta.get("timeout")
                        if custom_to and custom_to > call_timeout:
                            call_timeout = custom_to + 10  # +10с запас для plugin_loader overhead

                # Все остальные — через ThreadPool с таймаутом
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(self._registry[tool_name], **kwargs)
                    result = future.result(timeout=call_timeout)

            # ── Ограничение размера результата ──
            result = self._tg_truncate_result(result)

            # Проверяем реальный статус результата
            if isinstance(result, dict) and result.get("success") is False:
                _err = result.get("error", "unknown error")
                log.warn("tools", f"{tool_name} → fail: {_err[:60]}")
                if self._tg_should_ignore_failure(tool_name, result):
                    self._tg_clear_failure_streak(tool_name)
                else:
                    if hasattr(self, '_activity_log') and self._activity_log is not None:
                        self._activity_log.push("tool_error", f"{tool_name}: {_err[:60]}")
                    self._tg_record_failure(tool_name, _err)
                    self._record_error_lesson(tool_name, kwargs, _err)
            else:
                log.ok("tools", f"{tool_name} → ok")
                if hasattr(self, '_activity_log') and self._activity_log is not None:
                    self._activity_log.push("tool_done", f"{tool_name} → ok")
                self._tg_record_success(tool_name)

            # Presence: restore to thinking (agent loop will switch to typing/idle)
            try:
                from presence_bus import PresenceBus
                PresenceBus.instance().publish(
                    "thinking",
                    correlation_id=getattr(self, '_current_correlation_id', None),
                )
            except Exception:
                pass

            return result

        except concurrent.futures.TimeoutError:
            _err = f"Таймаут {call_timeout}с — инструмент завис"
            log.error("tool_guard", f"⏱ {tool_name}: {_err}")
            if hasattr(self, '_activity_log') and self._activity_log is not None:
                self._activity_log.push("tool_timeout", f"{tool_name}: {_err}")
            self._tg_record_failure(tool_name, _err, is_timeout=True)
            self._record_error_lesson(tool_name, kwargs, _err)
            return {"success": False, "error": f"⏱ {tool_name}: {_err}"}

        except TypeError as e:
            _err = f"Неверные аргументы: {e}"
            log.error("tools", f"{tool_name}: {_err}")
            if hasattr(self, '_activity_log') and self._activity_log is not None:
                self._activity_log.push("tool_error", f"{tool_name}: {_err}")
            # TypeError — это ошибка вызова, не ошибка инструмента, не считаем для circuit breaker
            return {"success": False, "error": _err}

        except Exception as e:
            _err = str(e)
            log.error("tools", f"{tool_name}: {_err}")
            if hasattr(self, '_activity_log') and self._activity_log is not None:
                self._activity_log.push("tool_error", f"{tool_name}: {_err}")
            self._tg_record_failure(tool_name, _err)
            self._record_error_lesson(tool_name, kwargs, _err)
            return {"success": False, "error": _err}
        finally:
            if operation_id is not None:
                if previous_operation_id is None:
                    try:
                        delattr(self, '_current_operation_id')
                    except Exception:
                        self._current_operation_id = None
                else:
                    self._current_operation_id = previous_operation_id
