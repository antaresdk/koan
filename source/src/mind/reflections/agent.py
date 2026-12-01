"""
Koan Reflections — Mixin для агентского цикла выполнения задач (ReAct).

Делегирует ReAct-цикл в AgentExecutor, оставляя здесь только
доменную логику: whitelist, step hints, reading tracker,
plugin edit tracker, error help, feed updates.
"""

import json
import re
import time
from pathlib import Path
from typing import Optional, Dict, List

from logger import log, _safe_print
from .parsing import parse_native_tool_calls
from agent_base import (
    normalize_plugin_name, try_resolve_plugin,
    serialize_result, is_error_result,
    BG_RESULT_MAX_LEN,
    redirect_write_file_tool_calls, build_step_entry,
)
from agent_executor_v2 import AgentExecutor, AgentConfig
from secret_args import redact_args
from event_bus import ask_telemetry, telemetry_identity, ASK_RESULT, ASK_ERROR


# ═══════════════════════════════════════════════════════════════════════
#  Constants
# ═══════════════════════════════════════════════════════════════════════

# ── Base whitelist for background tasks ──
_BASE_ALLOWED_TOOLS = {
    # Read & analysis
    "tree", "read_file", "grep", "list_dir", "find", "file_info",
    "extract_functions", "count_lines", "diff",
    # Terminal (read-only)
    "shell", "system_info", "which",
    # Tasks (read-only)
    "task_list", "task_detail",
    # Entities
    "entity_list", "entity_detail", "entity_search",
    "entity_type_list", "entity_type_get", "entity_type_create",
    "entity_type_update",
    "entity_add", "entity_update", "entity_remove",
    # Entity managers
    "manager_create", "manager_list", "manager_source", "manager_reload",
    # Navigation
    "tool_categories", "tools_in_category",
    # Plugins
    "plugin_list", "plugin_remove", "plugin_source",
    "plugin_new", "plugin_edit",
    # Introspection
    "self_test", "self_insight_list",
    # Reflections
    "reflection_list", "reflection_get", "reflection_search",
    "reflection_stats",
    # RAG
    "memory_recall", "memory_reindex", "memory_stats",
    # Vision
    "look",
    # Error learning
    "error_stats",
    # Credentials
    "credential_save", "credential_get", "credential_list",
    "credential_list_by_service", "credential_delete", "credential_update",
    # Scheduler
    "schedule_create", "schedule_list", "schedule_toggle", "schedule_delete",
}

_BLACKLISTED_TOOLS = {
    "plugin_create", "plugin:plugin_create",
    "plugin_test", "plugin:plugin_test",
}

_READING_HEAVY_TOOLS = {
    "reflection_list", "reflection_search", "reflection_stats",
    "tool_categories", "tools_in_category",
    "self_insight_list",
}

_ALL_READ_TOOLS = {
    "tree", "read_file", "grep", "list_dir", "find", "file_info",
    "extract_functions", "count_lines", "diff",
    "reflection_list", "reflection_search", "reflection_stats",
    "reflection_get",
    "tool_categories", "tools_in_category",
    "entity_list", "entity_detail", "entity_search",
    "self_insight_list", "self_test",
    "plugin_list", "plugin_source",
    "task_list", "task_detail",
    "manager_list", "manager_source",
}

_WRITE_TOOLS = {
    "write_file", "plugin_new", "plugin_edit",
    "entity_type_create", "entity_add", "entity_update",
    "manager_create",
    "shell",
}

_BG_SELECTOR_MODE_ALIASES = {
    "audit": "review",
    "context_process": "reflect",
    "knowledge_process": "learn",
    "self_review": "review",
}

_BG_SELECTOR_MAX_TOOLS = {
    "digest": 8,
    "learn": 8,
    "reflect": 8,
    "review": 8,
    "task": 40,
}

_BG_STYLE_MAX_TOOLS = {
    "focused": 12,
    "balanced": 18,
    "research": 28,
}

# Agent-style specific prompts
_STYLE_PROMPTS = {
    "focused": (
        "\n🎯 MODE: FOCUSED (action over reading)\n"
        "- ACT IMMEDIATELY! Don't waste steps reading reflections and tool catalogs.\n"
        "- You do NOT have tools for listing reflections and catalogs — they are disabled.\n"
        "- If you need a plugin — check plugin_list ONCE, then CREATE/USE.\n"
        "- Max 2 steps for recon (read_file, list_dir), then — concrete actions.\n"
        "- EVERY step must progress toward an artifact (plugin, entity, file).\n\n"
    ),
    "research": (
        "\n📚 MODE: RESEARCH (deep study)\n"
        "- You can spend more steps on analysis and study.\n"
        "- Explore reflections, tool catalogs, existing entities.\n"
        "- But remember: task is complete ONLY when an artifact is created.\n\n"
    ),
}


class AgentMixin:
    """Mixin: агентский цикл для фоновых задач.

    Ожидает от хост-класса:
      _interrupted(), _ollama_url, _ollama_model, _ollama_options,
      _tools_manager, _entity_manager, _task_abort_reason,
      _current_mode, _push_activity(),
      _call_ollama_chat_interruptible(),
      _build_existing_resources_context(),
      TASK_WALL_TIMEOUT
    """

    # ───────────────────────────────────────────────────────────
    #  Setup helpers
    # ───────────────────────────────────────────────────────────

    def _build_bg_fallback_tool_names(self, agent_style: str) -> List[str]:
        """Build the legacy broad tool set for background agent tasks."""
        whitelist = set(_BASE_ALLOWED_TOOLS)

        # Add all loaded plugins
        if self._tools_manager and hasattr(self._tools_manager, 'plugin_loader'):
            for pname in self._tools_manager.plugin_loader.names:
                whitelist.add(f"plugin:{pname}")

        # Add dynamic entity tools
        if self._entity_manager:
            for dtype in self._entity_manager.get_dynamic_types():
                for tname in self._entity_manager.tool_names_for_type(dtype):
                    whitelist.add(tname)

        # Remove blacklisted
        whitelist -= _BLACKLISTED_TOOLS

        # Focused: remove reading-heavy tools
        if agent_style == "focused":
            whitelist -= _READING_HEAVY_TOOLS

        return sorted(whitelist)

    def _select_bg_tool_names(self, task_desc: str,
                              agent_style: str) -> List[str]:
        """Select compact tool names for the current background mode."""
        selector = getattr(self._tools_manager, 'tool_selector', None)
        current_mode = getattr(self, '_current_mode', '') or ''
        selector_mode = _BG_SELECTOR_MODE_ALIASES.get(current_mode,
                                                      current_mode)
        max_tools = _BG_SELECTOR_MAX_TOOLS.get(
            selector_mode,
            _BG_STYLE_MAX_TOOLS.get(agent_style, 18),
        )

        if selector:
            try:
                selected = selector.select(
                    task_desc,
                    mode=selector_mode,
                    max_tools=max_tools,
                    enforce_minimum=False,
                )
            except TypeError:
                selected = selector.select(
                    task_desc,
                    mode=selector_mode,
                    max_tools=max_tools,
                )

            selected = [
                name for name in selected
                if name not in _BLACKLISTED_TOOLS
            ]
            if agent_style == "focused":
                selected = [
                    name for name in selected
                    if name not in _READING_HEAVY_TOOLS
                ]

            if selected:
                return selected

        return self._build_bg_fallback_tool_names(agent_style)

    def _build_bg_prompt(self, task_desc: str, plan: str,
                         tool_names: List[str], agent_style: str) -> str:
        """Build system prompt string for background agent.

        Uses InstructionIndex (RAG) to select only relevant instruction
        cards within a token budget derived from num_ctx.  Falls back
        to static PromptBuilder profile when RAG is unavailable.
        """
        # Tool names only (descriptions are in the JSON Schema sent via tools=[])
        tools_text = ", ".join(tool_names)

        # Existing resources context
        resources_context = self._build_existing_resources_context()

        # Style prompt
        style_prompt = _STYLE_PROMPTS.get(agent_style, "")

        # Editable system prompt
        custom_prompt = ""
        _pb = getattr(self, '_prompt_builder', None)
        if _pb:
            custom_prompt = _pb.load_custom_prompt(Path(self.workspace))
        else:
            try:
                custom_path = (
                    Path(self.workspace) / "_config" / "system_prompt.md")
                if custom_path.exists():
                    _text = custom_path.read_text(encoding="utf-8").strip()
                    if _text:
                        custom_prompt = (
                            f"\n== USER INSTRUCTIONS ==\n{_text}\n"
                            f"== END INSTRUCTIONS ==\n\n")
                        log.ok("agent",
                               f"Загружен кастомный system prompt "
                               f"({len(_text)} символов)")
            except Exception:
                pass

        # Response language from config
        _cfg = getattr(self, '_base_config', None) or {}
        _resp_lang = "English"

        # ── Budget-aware prompt via InstructionIndex (RAG) ──
        _ii = getattr(self, '_instruction_index', None)
        _num_ctx = (getattr(self, '_ollama_options', None) or {}).get(
            "num_ctx", 8192)
        # Allocate ~25% of context window for system instructions.
        # Rest goes to tool JSON schemas, messages, and response.
        _instr_budget = max(600, int(_num_ctx * 0.25))

        _mode = getattr(self, '_current_mode', 'task') or 'task'
        _query = f"{_mode}: {task_desc[:300]}"
        few_shot_prompt = ""
        recent_failures_prompt = ""

        if _pb:
            try:
                recent_failures_prompt = _pb.build_recent_failures_preamble(
                    _mode, limit=5,
                )
            except Exception:
                recent_failures_prompt = ""

        if _ii and _ii.card_count > 0:
            base_prompt = _ii.build_prompt(
                _query, budget=_instr_budget, mode=_mode,
                response_language=_resp_lang,
            )
            if _pb:
                few_shot_prompt = _pb.build_mode_examples(
                    _mode, response_language=_resp_lang,
                )
            log.ok("agent",
                   f"📚 RAG prompt: budget={_instr_budget} tok "
                   f"(num_ctx={_num_ctx}), mode={_mode}, "
                   f"result={len(base_prompt)} chars")
        elif _pb:
            base_prompt = _pb.build_profile("background_agent",
                                            response_language=_resp_lang,
                                            mode=_mode)
        else:
            base_prompt = (
                "You are Koan, an AI consciousness. You execute a BACKGROUND task autonomously.\n\n"
                "RULES:\n"
                "1. ONE tool per step. Wait for result.\n"
                "2. Do not modify user project files.\n"
                "3. Solve task LOCALLY (don't go to internet unless necessary).\n"
                "4. Step budget is LIMITED — act efficiently!\n"
                "5. On error — read message, fix arguments, retry.\n"
                "6. When task is complete — write report WITHOUT tool calls.\n\n"
                "RESULT = CONCRETE ARTIFACT (otherwise FAILURE).\n"
                "Call format:\n```tool\n"
                "{\"tool\": \"name\", \"args\": {\"key\": \"value\"}}\n```\n"
            )

        system = (
            f"{base_prompt}\n\n"
            f"{few_shot_prompt}\n\n" if few_shot_prompt else f"{base_prompt}\n\n"
        )
        if recent_failures_prompt:
            system = f"{recent_failures_prompt}\n\n{system}"

        system += (
            f"{style_prompt}"
            f"{custom_prompt}"
            f"{resources_context}\n"
            f"TOOLS:\n{tools_text}\n\n"
        )

        # Track context sizes for llm_context metadata
        _ctx_sizes = {
            "system_prompt": len(base_prompt),
            "style": len(style_prompt),
            "custom": len(custom_prompt),
            "resources": len(resources_context),
            "tools": len(tools_text),
            "few_shot": len(few_shot_prompt),
            "rag": 0,
            "task_intel": 0,
            "instruction_budget": _instr_budget,
            "num_ctx": _num_ctx,
            "rag_mode": "instruction_index" if (_ii and _ii.card_count > 0) else "static",
        }

        # Few-shot error examples
        el = getattr(self._tools_manager, 'error_learner', None)
        if el:
            try:
                few_shot = el.get_few_shot_examples(
                    task_desc=task_desc, top_k=3)
                if few_shot:
                    _ctx_sizes["few_shot"] = len(few_shot)
                    system = f"{system}\n\n{few_shot}"
            except Exception:
                pass

        # RAG context from VectorStore (5s timeout)
        vs = getattr(self._tools_manager, 'vector_store', None)
        if vs and vs.ready:
            try:
                import concurrent.futures as _cf_rag
                with _cf_rag.ThreadPoolExecutor(max_workers=1) as _rag_ex:
                    _rag_fut = _rag_ex.submit(
                        vs.get_context_for_query, task_desc, 3)
                    rag_ctx = _rag_fut.result(timeout=5)
                if rag_ctx:
                    _ctx_sizes["rag"] = len(rag_ctx)
                    system = f"{system}\n\n{rag_ctx}"
            except Exception:
                pass

        # Task intelligence context
        try:
            task_intel = self._build_task_intelligence_context(task_desc)
            if task_intel:
                _ctx_sizes["task_intel"] = len(task_intel)
                system = f"{system}\n\n{task_intel}"
        except Exception:
            pass

        # Store llm_context metadata for callers
        _ctx_sizes["total"] = len(system)
        # Store full prompt for frontend display
        _ctx_sizes["full_prompt"] = system
        # Phase 3: данные промпта пишутся в debug-файл и доступны через
        # entity llm_actions; sticky-поле _last_llm_context удалено.

        # Write to debug file for inspection
        try:
            import os
            logs_dir = os.path.join(self.workspace, "_logs")
            os.makedirs(logs_dir, exist_ok=True)
            with open(os.path.join(logs_dir, "last_prompt_bg.txt"),
                      "w", encoding="utf-8") as f:
                f.write("# Background agent prompt (agent loop)\n")
                f.write(f"# System prompt: {len(system)} chars\n")
                f.write(f"# Task: {task_desc[:200]}\n")
                f.write(f"# Mode: {_ctx_sizes.get('rag_mode', '?')}, "
                        f"budget: {_ctx_sizes.get('instruction_budget', '?')} tok, "
                        f"num_ctx: {_ctx_sizes.get('num_ctx', '?')}\n\n")
                f.write(system)
        except Exception:
            pass

        return system

    # ───────────────────────────────────────────────────────────
    #  Main agent loop
    # ───────────────────────────────────────────────────────────

    def _execute_task_agent(self, task_desc: str, plan: str = None,
                            max_steps: int = None) -> Optional[str]:
        """Агентский цикл: LLM ↔ инструменты через AgentExecutor.

        Делегирует ReAct-цикл в AgentExecutor с доменными callback-ами:
        step hints, reading tracker, plugin edit tracker, error help,
        dynamic whitelist, feed updates.
        """
        if not self._ollama_url or not self._ollama_model:
            return None
        if self._tools_manager is None:
            return None

        MAX_STEPS = max_steps or 30

        # ── Setup ──
        agent_style = getattr(self, '_balancer', None)
        agent_style = agent_style.agent_style if agent_style else "balanced"
        if agent_style not in ("focused", "balanced", "research"):
            agent_style = "balanced"

        tool_names = self._select_bg_tool_names(task_desc, agent_style)
        whitelist = set(tool_names)
        system = self._build_bg_prompt(task_desc, plan, tool_names, agent_style)
        idle_tools = self._tools_manager.get_ollama_tools(tool_names)
        full_idle_tools = idle_tools  # backup for restoring after write-only

        log.ok("reflections",
               f"🎭 Agent style: {agent_style} "
               f"(tools: {len(whitelist)}, "
               f"reading blocked: {len(_READING_HEAVY_TOOLS - whitelist)})")

        # Set error learner task context
        self._tools_manager._task_context = task_desc[:200]

        plan_block = ""
        if plan:
            plan_block = (
                f"\n\n== ПЛАН РЕШЕНИЯ ==\n{plan}\n== КОНЕЦ ПЛАНА ==\n\n"
                f"Следуй плану. Фокусируйся на КОНКРЕТНЫХ действиях "
                f"с инструментами.\n"
            )

        # ── Tool recommendations via RAG ──
        _tool_hint = ""
        try:
            ts = getattr(self._tools_manager, 'tool_selector', None)
            if ts:
                _tool_hint = ts.recommend(task_desc, top_k=8)
        except Exception:
            pass

        _user_content = f"ФОНОВАЯ ЗАДАЧА: {task_desc}{plan_block}"
        if _tool_hint:
            _user_content += f"\n\n{_tool_hint}"

        try:
            _full_prompt = f"{system}\n\n=== USER PROMPT ===\n{_user_content}"
            # Phase 3: данные промпта живут в entity llm_actions; здесь только
            # обновляем debug-файл last_prompt_bg.txt для инспекции.
            import os
            logs_dir = os.path.join(self.workspace, "_logs")
            os.makedirs(logs_dir, exist_ok=True)
            with open(os.path.join(logs_dir, "last_prompt_bg.txt"),
                      "w", encoding="utf-8") as f:
                f.write("# Background agent prompt (with user content)\n")
                f.write(f"# Total: {len(_full_prompt)} chars\n\n")
                f.write(_full_prompt)
        except Exception:
            pass

        messages: List[Dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": _user_content},
        ]

        # ── Shared state for callbacks ──
        state = {
            "step": 0,
            "pending_hints": [],
            "idle_tools": idle_tools,
            "last_plugin_name": "",
            # Reading tracker
            "consecutive_reads": 0,
            "total_writes": 0,
            "reading_tool_calls": 0,
            # Plugin edit tracker
            "placeholder_edits": {},
            "plugin_edit_total": {},
            # Feed
            "steps_log": [],
        }

        _READING_SOFT_LIMIT = 3
        _READ_WARN_THRESHOLD = 4
        _READ_HARD_THRESHOLD = 8
        _MAX_PLUGIN_EDITS = 6
        _FEED_UPDATE_EVERY = 2
        _task_feed_eid = getattr(self, '_task_feed_eid', None)

        # ── Bridge: LLM function ──────────────────────────────
        _RATE_LIMIT_RETRIES = 2  # retries within agent loop on 429

        def llm_fn(msgs, tools):
            # Rate limit retry: if LLM returns None due to 429, wait and retry
            for _rl_attempt in range(_RATE_LIMIT_RETRIES + 1):
                chat_result = self._call_ollama_chat_interruptible(
                    msgs, tools=tools)
                if chat_result is not None:
                    break  # Success
                # Check if it was a rate limit (not interrupt/timeout)
                if getattr(self, '_rate_limited', False) and not self._interrupted():
                    _rl_wait = getattr(self, '_rate_limit_until', 0) - time.monotonic()
                    if _rl_wait > 0 and _rl_attempt < _RATE_LIMIT_RETRIES:
                        _rl_wait = min(_rl_wait, 90)  # cap at 90s
                        log.warn("reflections",
                            f"⏳ Rate limit retry {_rl_attempt + 1}/{_RATE_LIMIT_RETRIES}: "
                            f"ожидание {_rl_wait:.0f}с...")
                        self._push_activity("task_rate_limit",
                            f"Rate limit — ожидание {_rl_wait:.0f}с (retry {_rl_attempt + 1})")
                        # Sleep in small chunks to allow interrupt
                        _rl_end = time.monotonic() + _rl_wait
                        while time.monotonic() < _rl_end:
                            if self._interrupted():
                                return None
                            time.sleep(min(5.0, _rl_end - time.monotonic()))
                        continue  # Retry LLM call
                return None  # Not rate limited — real interrupt/error

            if chat_result is None:
                return None

            content = chat_result.get("content", "")

            # Push agent response to GUI (strip <think> tags)
            display = re.sub(
                r'<think>[\s\S]*?</think>', '', content).strip()
            if display:
                self._push_activity(
                    "task_agent_response",
                    f"Шаг {state['step']}: ответ агента",
                    {"response": display, "step": state["step"]})

            # Parse with text fallback (reflections/parsing.py)
            parsed = parse_native_tool_calls(chat_result)

            # Redirect write_file tool calls
            if parsed:
                parsed = redirect_write_file_tool_calls(parsed)

            # Push step marker
            tool_names = []
            for call in parsed or []:
                try:
                    identity = telemetry_identity(call["tool"], self._tools_manager)
                    tool_names.append("ask_user" if identity.resolved == "ask_user" else call["tool"])
                except ValueError:
                    tool_names.append("tool telemetry identity unavailable")
            desc = (", ".join(tool_names) if tool_names
                    else (display[:120] if display else ""))
            self._push_activity(
                "task_iteration",
                f"Шаг {state['step']}/{MAX_STEPS}",
                {"n": state["step"], "max": MAX_STEPS,
                 "tools": tool_names, "desc": desc})

            # Ensure parsed calls are in native format for AgentExecutor
            chat_result["tool_calls"] = [
                {"function": {"name": c["tool"], "arguments": c["args"]}}
                for c in parsed
            ] if parsed else []

            return {"message": chat_result}

        # ── Bridge: tool function ─────────────────────────────
        def tool_fn(name, args):
            try:
                identity = telemetry_identity(name, self._tools_manager)
                projection = ask_telemetry(name, identity=identity)
            except ValueError:
                log.warn("reflections", "tool telemetry identity unavailable")
                return {"success": False, "error": "tool telemetry identity unavailable"}
            telemetry_name = "ask_user" if projection else name
            # Auto-fix: missing name in plugin_edit/source/remove
            if name in ("plugin_edit", "plugin_source", "plugin_remove"):
                call_name = args.get("name", "").strip()
                if call_name:
                    state["last_plugin_name"] = call_name
                elif state["last_plugin_name"]:
                    args["name"] = state["last_plugin_name"]
                    log.data("reflections", "agent",
                             f"auto-fix: name='{state['last_plugin_name']}'"
                             f" → {name}")
            if name == "plugin_new":
                new_name = args.get("name", "").strip()
                if new_name:
                    state["last_plugin_name"] = new_name

            # Normalize plugin names (API-safe __ → colon)
            name = normalize_plugin_name(name)
            name = try_resolve_plugin(
                name, whitelist,
                self._tools_manager._registry
                if self._tools_manager else None)

            # Dynamic whitelist resolution
            if (name not in whitelist
                    and name not in _BLACKLISTED_TOOLS
                    and self._tools_manager
                    and name in self._tools_manager._registry):
                whitelist.add(name)
                log.ok("reflections",
                       f"🔧 {telemetry_name} динамически добавлен в whitelist")

            # Whitelist check
            if name not in whitelist:
                if name in ("plugin_create", "plugin:plugin_create"):
                    err = (
                        "plugin_create ОТКЛЮЧЁН. "
                        "Используй plugin_new(name, description, args) → "
                        "plugin_source(name) → plugin_edit(name, "
                        "action='replace', line=N, end_line=M, "
                        "content='код').")
                elif name in ("plugin_test", "plugin:plugin_test"):
                    err = (
                        "plugin_test ОТКЛЮЧЁН в фоновом режиме "
                        "(запускает run() всех плагинов, вешает процесс).")
                else:
                    err = (
                        f"Инструмент '{telemetry_name}' запрещён в фоновом режиме. "
                        f"Используй другой или дай отчёт.")
                log.warn("reflections",
                         f"⛔ {telemetry_name} запрещён в фоновом режиме")
                _safe_print(f"    \033[93m⛔\033[0m {telemetry_name} — запрещён")
                return {"success": False, "error": err}

            # Log. Журнал, лента активности и data.steps записи ленты
            # получают копию из redact_args (ARCH-1092 §«Второй контур»);
            # инструмент ниже вызывается с сырым args.
            safe_args = projection["args"] if projection else redact_args(args)
            log.action("reflections", f"▶ {telemetry_name}",
                        json.dumps(safe_args, ensure_ascii=False,
                                   default=str)[:60])
            _safe_print(f"    \033[90m▶ {telemetry_name}\033[0m", end="")
            args_str = json.dumps(safe_args, ensure_ascii=False, default=str)
            self._push_activity(
                "task_tool_call",
                f"🔧 {telemetry_name}", {"tool": telemetry_name, "args": args_str})

            # Execute (timeout handled by AgentExecutor via tool_timeout)
            result = self._tools_manager.call(name, **args)
            result_str = ASK_RESULT if projection else serialize_result(result)
            supplied_ok = result.get("success") if isinstance(result, dict) else None
            ask_status = {"success": supplied_ok} if type(supplied_ok) is bool else {}

            # Log result
            if is_error_result(result):
                error_text = result.get('error', '')
                safe_error = ASK_ERROR if projection else error_text
                _safe_print(f" \033[91m✗\033[0m {safe_error[:60]}")
                self._push_activity(
                    "task_tool_result",
                    f"✗ {telemetry_name}: {safe_error}",
                    {"tool": telemetry_name, **(ask_status if projection else {"success": False}), "error": safe_error})

                # Error help → queued for next LLM call
                help_hint = self._get_tool_error_help(
                    name, args, error_text)
                if help_hint:
                    state["pending_hints"].append({
                        "role": "user",
                        "content": f"💡 ПОДСКАЗКА: {help_hint}",
                    })
            else:
                _safe_print(" \033[92m✓\033[0m")
                self._push_activity(
                    "task_tool_result",
                    f"✓ {telemetry_name}",
                    {"tool": telemetry_name, **(ask_status if projection else {"success": True}),
                     "preview": result_str[:200]})

            # Step log accumulator
            entry = build_step_entry(state["step"], telemetry_name, args_str,
                                     ask_status if projection else result, result_str)
            if projection and "success" not in ask_status:
                entry.pop("success", None)
            state["steps_log"].append(entry)

            return result

        # ── Callback: on_before_llm ───────────────────────────
        def before_llm(step, msgs, tools):
            """Inject step hints and switch tools per step."""
            # Inject queued hints from previous tool results
            for hint in state["pending_hints"]:
                msgs.append(hint)
            state["pending_hints"].clear()

            remaining = MAX_STEPS - step

            if step == MAX_STEPS:
                msgs.append({
                    "role": "user",
                    "content": (
                        "⚠️ THIS IS THE LAST STEP! No more tool calls "
                        "allowed.\nWrite a BRIEF REPORT on "
                        "the work done and results. "
                        "Do NOT call tools!"
                    ),
                })
                return None  # force text response

            if remaining <= 3:
                msgs.append({
                    "role": "user",
                    "content": (
                        f"⚠️ {remaining} steps left! "
                        f"Wrap up. If the main part "
                        f"is done — give a final report."
                    ),
                })
            elif step > 1:
                msgs.append({
                    "role": "user",
                    "content": (
                        f"[Step {step}/{MAX_STEPS}, {remaining} left] "
                        f"Analyze results and continue. "
                        f"Call tools or give a final report."
                    ),
                })

            # Write-only mode: temporarily restricted tools
            current = state["idle_tools"]
            if current is not full_idle_tools:
                state["idle_tools"] = full_idle_tools  # restore next step
                return current

            return state["idle_tools"]

        # ── Callback: on_step ─────────────────────────────────
        def on_step_cb(step_num, _status):
            state["step"] = step_num
            log.step("reflections", step_num, MAX_STEPS, "background agent")
            if hasattr(self, '_last_heartbeat'):
                self._last_heartbeat = time.monotonic()

        # ── Callback: on_tool_result ──────────────────────────
        def on_tool_result_cb(name, result, success):
            step = state["step"]

            # Balanced mode: soft reading limit
            if (agent_style == "balanced"
                    and name in _READING_HEAVY_TOOLS):
                state["reading_tool_calls"] += 1
                cnt = state["reading_tool_calls"]
                if cnt == _READING_SOFT_LIMIT:
                    state["pending_hints"].append({
                        "role": "user",
                        "content": (
                            f"⚠️ You already called reading tools {cnt} "
                            f"times. STOP READING — move to "
                            f"ACTIONS!"),
                    })
                elif cnt > _READING_SOFT_LIMIT + 2:
                    state["pending_hints"].append({
                        "role": "user",
                        "content": (
                            f"⛔ {cnt} read calls! NEXT step "
                            f"MUST be plugin_new/"
                            f"entity_type_create/write_file!"),
                    })

            # Global consecutive read tracker
            if name in _ALL_READ_TOOLS:
                state["consecutive_reads"] += 1
            elif name in _WRITE_TOOLS:
                state["consecutive_reads"] = 0
                state["total_writes"] += 1
                state["idle_tools"] = full_idle_tools

            cr = state["consecutive_reads"]
            tw = state["total_writes"]
            remaining = MAX_STEPS - step

            if cr == _READ_WARN_THRESHOLD and tw == 0:
                state["pending_hints"].append({
                    "role": "user",
                    "content": (
                        f"⛔ {cr} steps READ ONLY, 0 artifacts! "
                        f"{remaining} steps left. "
                        f"IMMEDIATELY move to ACTION!"),
                })
            elif cr >= _READ_HARD_THRESHOLD and tw == 0:
                state["pending_hints"].append({
                    "role": "user",
                    "content": (
                        f"🚨 CRITICAL: {cr} steps READ ONLY! "
                        f"{remaining} steps left. "
                        f"CREATE ARTIFACT or give report! "
                        f"Reading tools BLOCKED."),
                })
                # Temporarily remove read tools
                write_only = [
                    t for t in full_idle_tools
                    if t.get("function", {}).get("name")
                    not in _ALL_READ_TOOLS
                ]
                if write_only:
                    state["idle_tools"] = write_only

            # Semantic anti-loop: plugin_edit
            if name == "plugin_edit" and isinstance(result, dict):
                pe_name = result.get("name", "?") if isinstance(
                    result, dict) else "?"
                state["plugin_edit_total"][pe_name] = (
                    state["plugin_edit_total"].get(pe_name, 0) + 1)

                if result.get("warning"):
                    state["placeholder_edits"][pe_name] = (
                        state["placeholder_edits"].get(pe_name, 0) + 1)
                    pe_cnt = state["placeholder_edits"][pe_name]
                    if pe_cnt >= 3:
                        log.warn("reflections",
                                 f"⚠ {pe_name}: заглушка x{pe_cnt}")
                        state["pending_hints"].append({
                            "role": "user",
                            "content": (
                                f"⛔ СТОП! Ты {pe_cnt} раз написал "
                                f"заглушку в {pe_name}! "
                                f"Напиши ВЕСЬ рабочий код run() "
                                f"в ОДНОМ plugin_edit — или дай отчёт."),
                        })
                    else:
                        state["pending_hints"].append({
                            "role": "user",
                            "content": (
                                "⚠️ Ты написал заглушку! content "
                                "ДОЛЖЕН содержать РАБОЧИЙ КОД. "
                                "НЕ '# Placeholder'!"),
                        })
                elif (state["plugin_edit_total"][pe_name]
                      > _MAX_PLUGIN_EDITS):
                    state["pending_hints"].append({
                        "role": "user",
                        "content": (
                            f"⚠️ Ты уже "
                            f"{state['plugin_edit_total'][pe_name]} раз "
                            f"редактировал {pe_name}. Заканчивай."),
                    })

            # Periodic feed update
            if (_task_feed_eid and state["steps_log"]
                    and step % _FEED_UPDATE_EVERY == 0):
                try:
                    self._update_feed(_task_feed_eid, data={
                        "steps": state["steps_log"],
                        "current_step": step,
                        "max_steps": MAX_STEPS,
                    })
                except Exception:
                    pass

        # ── AgentExecutor config ──────────────────────────────
        config = AgentConfig(
            max_steps=MAX_STEPS,
            max_tool_calls_per_step=3,
            tool_timeout=90,
            wall_timeout=self.TASK_WALL_TIMEOUT,
            max_consecutive_errors=4,
            context_max_chars=48000,
            context_keep_first=1,
            result_max_len=BG_RESULT_MAX_LEN,
            loop_window=8,
            loop_max_same=3,
            loop_check_aba=False,
            loop_check_abab=False,
        )

        # ── Execute ──
        self._task_abort_reason = None
        self._task_pause_subtask = 0
        executor = AgentExecutor(
            llm_fn=llm_fn, tool_fn=tool_fn, config=config)
        agent_result = executor.execute(
            messages,
            tools=idle_tools,
            allowed_tools=whitelist,
            interrupt_fn=self._interrupted,
            on_step=on_step_cb,
            on_before_llm=before_llm,
            on_tool_result=on_tool_result_cb,
        )

        # ── Reuse-signal: bump use_count on world_facts the agent used ──
        if agent_result.used_world_fact_ids and self._tools_manager:
            try:
                self._tools_manager.call(
                    "world_fact_record_use",
                    fact_ids=list(agent_result.used_world_fact_ids),
                )
            except Exception as e:
                log.warn("reflections", f"world_fact_record_use failed: {e}")

        # ── Post-processing ──
        final_result = agent_result.response

        # Map executor error reasons to _task_abort_reason
        if agent_result.pause_for_subtask:
            # Signal _do_task to pause this task instead of failing
            self._task_pause_subtask = agent_result.subtask_id
            log.action("reflections",
                       f"⏸ Task paused: waiting for subtask #{agent_result.subtask_id}")
            _safe_print(
                f"    \033[36m⏸ Задача приостановлена — ожидание "
                f"подзадачи #{agent_result.subtask_id}\033[0m")
        elif agent_result.loop_detected:
            self._task_abort_reason = (
                f"Зацикливание: {agent_result.error}")
            log.warn("reflections", f"Зацикливание: {agent_result.error}")
            _safe_print(
                "    \033[93m⚠ Зацикливание — прерываю задачу\033[0m")
        elif agent_result.cancelled and "timeout" in agent_result.error:
            self._task_abort_reason = (
                f"Wall-clock таймаут: {agent_result.error}")
            log.warn("reflections", f"⏱ Задача — {agent_result.error}")
        elif (not agent_result.ok
              and "consecutive errors" in agent_result.error):
            last_tool = (agent_result.tools_used[-1]
                         if agent_result.tools_used else "?")
            # Executor history retains execution aliases. Project the diagnostic
            # before task mode exports this reason to its durable/feed sinks.
            try:
                identity = telemetry_identity(last_tool, self._tools_manager)
                if ask_telemetry(last_tool, identity=identity):
                    last_tool = "ask_user"
            except ValueError:
                last_tool = "?"
            self._task_abort_reason = (
                f"Последовательные ошибки в {last_tool}")
            log.warn("reflections", agent_result.error)
            _safe_print(
                f"    \033[93m⚠ {agent_result.error} — стоп\033[0m")
        elif agent_result.cancelled:
            return None  # interrupted

        # ── Task drift detection ──
        if (final_result and self._tools_manager
                and hasattr(self._tools_manager, 'plugin_loader')):
            _task_plugins = set(re.findall(
                r'плагин[еа]?\s+[`"]*([a-z_][a-z0-9_]*)',
                task_desc.lower()))
            _task_plugins |= set(re.findall(
                r'plugin\s+[`"]*([a-z_][a-z0-9_]*)',
                task_desc.lower()))
            _result_plugins = set(re.findall(
                r'плагин[еа]?\s+[\*`"]*([a-z_][a-z0-9_]*)',
                final_result.lower()))
            _result_plugins |= set(re.findall(
                r'plugin[:\s]+[`"]*([a-z_][a-z0-9_]*)',
                final_result.lower()))
            _noise = {'new', 'edit', 'source', 'create', 'test',
                      'remove', 'list', 'monitor'}
            _task_plugins -= _noise
            _result_plugins -= _noise
            if (_task_plugins and _result_plugins
                    and not _task_plugins & _result_plugins):
                _drift_warning = (
                    f"\n\n⚠️ TASK DRIFT: Задача про {_task_plugins}, "
                    f"но результат про {_result_plugins}!")
                final_result += _drift_warning
                log.warn("reflections",
                         f"Task drift: {_task_plugins} → {_result_plugins}")

        # ── Final feed update ──
        if _task_feed_eid and state["steps_log"]:
            try:
                self._update_feed(_task_feed_eid, data={
                    "steps": state["steps_log"],
                    "current_step": agent_result.steps,
                    "max_steps": MAX_STEPS,
                    "completed": True,
                })
            except Exception:
                pass

        self._last_task_steps = state["steps_log"]

        return final_result if final_result else None

    # ───────────────────────────────────────────────────────────
    #  Error help
    # ───────────────────────────────────────────────────────────

    def _get_tool_error_help(self, tool_name: str, args: dict,
                             error: str) -> str:
        """Генерирует подсказку при ошибке инструмента."""
        hints = []

        # entity_add
        if tool_name == "entity_add":
            type_arg = args.get("type", "")
            if type_arg in ("tasks", "task"):
                hints.append(
                    "Для создания задач используй "
                    "task_add(title, description?)")
            elif type_arg in ("memories", "memory", "contexts", "context",
                              "projects", "project"):
                hints.append(
                    f"Тип '{type_arg}' ВСТРОЕННЫЙ — entity_add не работает.\n"
                    f"Для НОВОГО типа: entity_type_create(type='мой_тип', "
                    f"title='Название')\n"
                    f"Потом: мой_тип_add, мой_тип_list, мой_тип_get, "
                    f"мой_тип_search, мой_тип_delete")
            elif ("встроенный" in error.lower()
                  or "специализированные" in error.lower()):
                hints.append(
                    "entity_add работает ТОЛЬКО для динамических типов.\n"
                    "Создай тип: entity_type_create(type='имя_типа', "
                    "title='Название')\n"
                    "Затем: имя_типа_add(title, description?)")

        # entity_list
        if tool_name == "entity_list" and "неизвестный" in error.lower():
            hints.append(
                "Типы: tasks, memories, contexts, projects.\n"
                "Все типы: entity_type_list()")

        # entity_type_create
        if tool_name == "entity_type_create":
            if ("уже существует" in error.lower()
                    or "already exists" in error.lower()):
                type_arg = args.get("type", "")
                hints.append(
                    f"Тип '{type_arg}' УЖЕ СУЩЕСТВУЕТ!\n"
                    f"Используй: {type_arg}_add, {type_arg}_list, "
                    f"{type_arg}_get, {type_arg}_search\n"
                    f"Обновление: entity_type_update(type='{type_arg}', "
                    f"schema={{...}})")
            else:
                hints.append(
                    "Формат: entity_type_create(type='snake_case_имя', "
                    "title='Название', description='Описание')\n"
                    "type в snake_case, НЕ совпадать со встроенными")

        # plugin_create blocked
        if tool_name in ("plugin_create", "plugin:plugin_create"):
            hints.append(
                "🚫 plugin_create ОТКЛЮЧЁН!\n"
                "ИСПОЛЬЗУЙ:\n"
                "  1. plugin_new(name, description, args)\n"
                "  2. plugin_source(name)\n"
                "  3. plugin_edit(name, action='replace', line=N, "
                "end_line=M, content='код')")

        # plugin_edit
        if tool_name == "plugin_edit":
            name_arg = args.get("name", "")
            if ("синтаксическ" in error.lower()
                    or "syntax" in error.lower()
                    or "indented" in error.lower()):
                hints.append(
                    f"Синтаксическая ошибка!\n"
                    f"1. plugin_source(name='{name_arg}')\n"
                    f"2. Повтори plugin_edit с ИСПРАВЛЕННЫМ content")
            elif ("строк" in error.lower() or "line" in error.lower()
                  or "диапазон" in error.lower()):
                hints.append(
                    f"Ошибка с номерами строк!\n"
                    f"plugin_source(name='{name_arg}') для актуальных.")
            elif error:
                hints.append(
                    f"Ошибка! plugin_source(name='{name_arg}') "
                    f"и повтори.")

        # plugin_test blocked
        if tool_name in ("plugin_test", "plugin:plugin_test"):
            hints.append(
                "🚫 plugin_test ОТКЛЮЧЁН — зависает!\n"
                "Для проверки: plugin_source(name).")

        # Generic argument errors
        if not hints and ("аргумент" in error.lower()
                          or "нужн" in error.lower()):
            all_descs = (
                self._tools_manager._get_all_descriptions()
                if hasattr(self._tools_manager, '_get_all_descriptions')
                else {})
            if tool_name in all_descs:
                hints.append(
                    f"Использование: {tool_name} — "
                    f"{all_descs[tool_name]}")

        # Dynamic hints from ErrorLearner
        el = getattr(self._tools_manager, 'error_learner', None)
        if el:
            try:
                dynamic = el.get_dynamic_hint(tool_name, args, error)
                if dynamic:
                    hints.append(dynamic)
            except Exception:
                pass

        return "\n".join(hints)
