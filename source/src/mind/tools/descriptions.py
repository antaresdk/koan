"""
Koan Tools — описания и схемы инструментов (Mixin).

Генерация описаний, JSON Schema для Ollama /api/chat,
компактного промпта для LLM.
"""

from typing import Dict, Optional, List

from .tool_schemas import get_ollama_tools as _get_ollama_tools_raw


class DescriptionsMixin:
    """Mixin: описания инструментов, JSON Schema, промпт для LLM."""

    def _get_all_descriptions(self) -> Dict[str, str]:
        """Все описания инструментов (полные, с аргументами)."""
        return {
            # Файлы
            "read_file": (
                "Read file (path, start_line?: int, end_line?: int). NOT 'lines'! "
                "Returns plain text + start_line/total_lines."
            ),
            "write_file": (
                "CREATE new file (path, content). content — LIST OF STRINGS "
                "['line1','line2',...]. ERROR if file exists!"
            ),
            "append_file":     "Append to end of file (path, content). content — string or list of strings.",
            "replace_in_file": (
                "Replace FIRST occurrence of text (path, old, new). Returns "
                "replacement context. read_file first!"
            ),
            "multi_replace_in_file": (
                "Batch replace in file (path, replacements: [{old, new}, ...]). "
                "Multiple replacements at once."
            ),
            "insert_at_line": "Insert text before line (path, line, content). content — string or list of strings.",
            "list_dir":        "List files (path?, recursive?)",
            "tree":            "File tree (path?, max_depth?)",
            "delete":          "Delete file/folder (path)",
            "mkdir":           "Create folder (path)",
            "move":            "Move (src, dst)",
            "copy":            "Copy (src, dst)",
            "find":            "Find files (pattern, path?)",
            "file_info":       "File info (path)",
            # Код
            "run_command":       "Execute command (command, timeout?)",
            "run_python":        "Execute Python code (code, timeout?)",
            "run_script":        "Run script (path, args?, timeout?)",
            "grep": (
                "Search file contents (pattern, path?: directory, file_pattern?: "
                "glob *.py). NOT 'files'!"
            ),
            "count_lines":       "Count lines of code (path?, extensions?)",
            "extract_functions": "Extract functions/classes from file (path — file path). NOT 'file'!",
            "diff":              "Compare files (file_a, file_b)",
            # Терминал
            "shell":        "Shell command (command, timeout?)",
            "pip_install":  "Install packages (packages[])",
            "system_info":  "System info",
            "which":        "Find program (program)",
            # Задачи
            "task_add":     "Add task (title, description?, source?, priority?)",
            "task_list":    "Compact task list — titles (status?)",
            "task_detail":  "Full task details (id)",
            "tasks_get":    "Get raw task entity entry by ID (id)",
            "task_done":    "Mark task as done (id, result?)",
            "task_fail":    "Mark task as failed (id, error?)",
            # Навигация
            "tool_categories":   "List tool categories",
            "tools_in_category": "Detailed tool descriptions in category (category)",
            "entity_list":       "List entities by type (type). Supports built-in and custom types",
            "entity_detail":     "Full entity details (type, id)",
            # Управление категориями
            "category_add":    "Create/update tool category (id, title, description?, icon?, tools?[])",
            "category_remove": "Remove custom category (id)",
            # Управление сущностями
            "entity_type_list":   "List ALL entity types (built-in: memory, tasks, contexts... + dynamic)",
            "entity_type_create": (
                "Create new entity type (type, title, description?, icon?, "
                "schema?{}). Auto-generates 5 tools: {type}_add/list/get/search/delete"
            ),
            "entity_type_update": (
                "Update entity type (type, title?, description?, icon?, "
                "schema?{}). Regenerates tools"
            ),
            "entity_type_remove": "Remove dynamic entity type (type)",
            "entity_add":         "Add entry to entity (type, title, description?, data?{})",
            "entity_update":      "Update entry (type, id, title?, description?, data?{})",
            "entity_remove":      "Remove entry from entity (type, id)",
            # Теги и поиск по теме
            "topic_search": (
                "Unified topic search: entities, plugins, feed — FTS5 + tags + "
                "text (query, types?, sources?, limit?)"
            ),
            "person_search":      "Search people via dedicated person_search FTS (query, limit?)",
            "person_get":         "Get person card by person_id: profile, identifiers, episode_count",
            "person_context_for": "Compact person-centric context (person, budget_tokens?) with top episodes and supporting world facts",
            "person_episodes":    "Top episodes for person ordered by relevance_score (person_id, since?, limit?)",
            "person_explain":     "Explain identity_confidence and importance for person (person_id)",
            "add_email_channel":  "Connect read-only email through the safe connection flow (account, secrets_ref?, app_password?) without returning raw credentials",
            "channel_read":       "Read recent messages/events from a channel route (channel, channel_id?, limit?)",
            "channel_send":       "Send via channel router. For user-facing sends prefer MVPRuntime send_message approval flow.",
            "tag_add":            "Add tags to entity entry (type, id, tags: ['tag1','tag2'])",
            "tag_remove":         "Remove tags from entry (type, id, tags?). Without tags — remove all tags",
            "tag_list":           "List tags: all tags with entry count (type?) or tags for specific entry (type, id)",
            # Внешние менеджеры сущностей
            "manager_list":       "List external entity managers (.py files with hooks and custom tools)",
            "manager_create": (
                "Create external manager for entity type (type, title, "
                "description?, icon?, schema?{}). Generates .py file with "
                "template: hooks on_add/on_update/on_delete + custom tools"
            ),
            "manager_remove":     "Remove external manager (type). Type and data preserved, standard CRUD still works",
            "manager_source":     "Manager source code with line numbers (type). For review and editing",
            "manager_reload":     "Reload all external managers (hot reload after editing files)",
            # Самоанализ
            "self_test":        "Full diagnostics of all subsystems (tools, Ollama, workspace, stores)",
            "self_reflect":     "Reflection: log analysis, errors, work patterns",
            "self_assess":      "Situation assessment: system health, pending items, recommendations",
            "self_decide":      "Decide what to do next: prioritized action list",
            "self_goal_add":    "Create improvement goal (title, description?, priority?, category?)",
            "self_goal_list":   "List improvement goals (status?: active/done/cancelled)",
            "self_goal_done":   "Mark goal as done (id, result?)",
            "self_insight_add": "Record insight/lesson/observation (text, category?, importance?)",
            "self_insight_list":"List insights (category?, last_n?)",
            "self_journal":     "Read introspection journal (last_n?, category?)",
            # Размышления
            "reflection_list":   "List reflections (category?, quality?, last_n?: int=20). ID is an integer.",
            "reflection_get":    "Get reflection by ID (id: int). ID is an integer (1, 2, 3...), NOT a string!",
            "reflections_get":   "Get raw reflection entity entry by ID (id: int)",
            "reflection_edit":   "Edit reflection (id: int, title?, description?, category?, quality?)",
            "reflection_delete": "Delete reflection (id: int)",
            "reflection_search": "Search reflections (query: string)",
            "reflection_stats":  "Reflection statistics by category",
            "reflection_status": "Reflection system status (on/off, count)",
            "reflection_toggle": "Enable/disable reflections (enabled: true/false)",
            "reviews_get":       "Get raw review entity entry by ID (id)",
            "digest_run": (
                "Collect data from ALL sources (email, social via browser, "
                "tasks, resources, reviews). REQUIRED when digest is requested."
            ),
            # Скиллы (паттерны задач)
            "skill_list":   "List skills/task patterns (skill_type?: filter by type)",
            "skill_get":    "Get skill by ID (id: int)",
            "skill_stats":  "Skill statistics: count, usage, success rate",
            # Лента событий
            "feed_read": (
                "Read activity feed entries (limit?, before_id?, tags?[], "
                "hide_noise?). Shows what happened: reflections, tasks, reviews, digests."
            ),
            "feed_search":  "Search feed by text + tags (query: str, tags?[], limit?)",
            "feed_push":    "Push entry to feed (event_type: str, title: str, body?, source?)",
            # Мета-статус Koan
            "koan_status":  "Full Koan status: current model, reflection mode, balance, health, tokens, uptime",
            "token_stats":  "Token usage stats: by model, context, cost. Summary of LLM usage.",
            "balance_info": "Background mode balance: weights, queues, last choice (verbose?: bool)",
            # Git (расширенные)
            "git_diff":     "Git diff: working tree or between refs (path?, staged?: bool, ref?: str, file?: str)",
            "git_log":      "Git log: commit history (path?, count?: int, author?, since?, file?, oneline?: bool)",
            "git_branch": (
                "Git branches: list/create/switch/delete (path?, action?: "
                "list|create|switch|delete, name?)"
            ),
            # Тестирование
            "test_run":     "Run pytest with structured JSON result (path?, pattern?, verbose?: bool, failfast?: bool)",
            # Сборка
            "build":        "Full build cycle: stop koan.exe → build.py → start koan.exe (start?: bool=true)",
            # Проекты
            "project_list": "List all projects in projects/ (sources and builds)",
            "project_info": "Project info: files, size, README (name: str)",
            "project_build": (
                "Rebuild a base project (eyes, body, resource-graph) of the built Koan from "
                "build/projects/<name> and make it active after the manifest check (name: str)"
            ),
            "project_reset": "Reset a base project of the built Koan to its base build (name: str)",
            # ToolGuard
            "tool_guard_status": "ToolGuard status: disabled tools, error stats, timeouts",
            "tool_guard_reset":  "Reset circuit breaker (tool?: str, all?: bool)",
            # ОС: Процессы
            "process_list": (
                "Process list (name?: filter, window?: by window title, "
                "sort_by?: memory|cpu|name). Top 50."
            ),
            "process_detail":  "Process details (pid: int). Memory, CPU, path, window, threads.",
            "process_kill":    "Kill process (pid?: int, name?: str). By PID or name. Use with caution!",
            "process_start":   "Start application (command: str, background?: bool=True). Background or blocking.",
            # ОС: Сервисы
            "service_list":    "List OS services (status?: running|stopped|all)",
            "service_control": "Control service (name: str, action?: status|start|stop|restart)",
            # ОС: Сеть
            "net_ports":       "Network ports/connections (port?: int, state?: listening|established|all)",
            "net_ping":        "Ping host (host: str, count?: int=4)",
            "net_dns":         "DNS resolution (hostname: str) → IP addresses",
            "net_http":        "HTTP request (url: str, method?: GET, timeout?: 10). Availability check.",
            # ОС: Окна
            "window_list":     "List visible windows (PID, process, title). Windows only.",
            "window_focus":    "Switch to window (pid?: int, title?: str). Windows only.",
            "window_close":    "Close application window gracefully (pid: int). Windows only.",
            # ОС: Пакеты
            "package_list":    "Installed packages (manager?: winget|choco|pip|npm)",
            "package_install": "Install package (name: str, manager?: winget|choco)",
            # ОС: Окружение
            "env_get":         "Environment variables (name?: str). Without name — important variables.",
            "env_set":         "Set env variable (name, value, persist?: bool). persist=True — permanent.",
            "sys_resources":   "Resource usage: CPU%, RAM, disks, GPU (VRAM, temp, utilization)",
            "scheduled_tasks": "OS scheduled tasks (name?: filter). Windows: Task Scheduler, Linux: cron.",
            # Буфер обмена и мост
            "clipboard_read":  "Read text from clipboard",
            "clipboard_write": "Write text to clipboard (text: str)",
            "bridge_write": (
                "Write to Koan↔VSCode bridge (channel: str, content: str, "
                "format?: text|json|markdown|code). Channels: response, code, plan, analysis."
            ),
            "bridge_read":     "Read from bridge (channel: str). Another agent (Opus) or Koan wrote data.",
            "bridge_list":     "List active bridge channels. Shows bridge_dir.",
            "bridge_clipboard":"Copy bridge channel to clipboard (channel?: response). For pasting into VS Code.",
            # Управление плагинами
            "plugin_create": (
                "🚫 DISABLED in background mode. Use: plugin_new(name, "
                "description, args) → plugin_source(name) → plugin_edit(name, "
                "action='replace', line=N, end_line=M, content='code')."
            ),
            "plugin_remove":   "Remove plugin (name: str). Removes .py and .md files, unloads from memory",
            "plugin_quarantine_list": "Show quarantined plugins (holding zone, can be restored)",
            "plugin_quarantine_restore": "Restore plugin from quarantine (name: str)",
            "plugin_source": (
                "View plugin source code with line numbers (name: str). For "
                "review and line-by-line editing"
            ),
            "plugin_new": (
                "Create plugin TEMPLATE (name: snake_case, description: str, "
                "args: {arg: desc}). Creates skeleton file with empty run(). "
                "Then use plugin_edit to write code line by line."
            ),
            "plugin_edit": (
                "Line-by-line plugin editor (name, action: insert|replace|delete, "
                "line: int, end_line?: int, content?: str). insert — insert AFTER "
                "line (line=0 = at start). replace — replace lines line..end_line "
                "with content. delete — delete lines line..end_line. Auto syntax check."
            ),
        }

    def list_tools(self) -> Dict[str, str]:
        """Список всех инструментов с описаниями."""
        from .constants import SPECIALIZED_ENTITY_TYPES
        descriptions = dict(self._get_all_descriptions())
        # Авто-инструменты динамических сущностей.
        # Specialized types (tasks, reviews, ...) have dedicated tools and
        # auto-CRUD names are NOT registered for them — exposing the
        # descriptions would mislead the LLM into calling missing tools.
        for type_id in self.entity_manager.get_dynamic_types():
            if type_id in SPECIALIZED_ENTITY_TYPES:
                continue
            descriptions.update(self.entity_manager.generate_tool_descriptions(type_id))
        # Кастомные инструменты внешних менеджеров
        descriptions.update(self.manager_loader.get_all_custom_descriptions())
        # Плагины
        for name, desc in self.plugin_loader.list_plugins().items():
            plugin_info = self.plugin_loader.get_plugin_info(name)
            args_str = ""
            if plugin_info and plugin_info.get("args"):
                args_str = " (" + ", ".join(f"{k}" for k in plugin_info["args"]) + ")"
            descriptions[f"plugin:{name}"] = f"[PLUGIN] {desc}{args_str}"
        return descriptions

    def get_ollama_tools(self, tool_names: Optional[List[str]] = None, *, _continuation_client=None) -> List[dict]:
        """Получить JSON Schema инструментов в формате Ollama tools[] для /api/chat.

        Включает: встроенные (из tool_schemas.py) + динамические сущности + плагины.

        Args:
            tool_names: фильтр по именам (None = все зарегистрированные)
        """
        if _continuation_client is not None:
            from body_bridge import _bound_schema
            if tool_names != ['body_request']:
                raise ValueError('body-bound-tools')
            return _bound_schema(_continuation_client)
        # Встроенные схемы
        if tool_names:
            tools = _get_ollama_tools_raw(tool_names)
        else:
            # Все встроенные
            tools = _get_ollama_tools_raw()

        # Отслеживаем уже добавленные имена — предотвращаем дубли
        # (например, active_window_get есть и в tool_schemas.py и как авто-инструмент сущности)
        seen_names: set = {t["function"]["name"] for t in tools}

        from .constants import SPECIALIZED_ENTITY_TYPES

        # Динамические сущности — генерируем схемы на лету
        for type_id in self.entity_manager.get_dynamic_types():
            # Specialized types use dedicated tools, not auto-CRUD.
            if type_id in SPECIALIZED_ENTITY_TYPES:
                continue
            tdef = self.entity_manager.get_type(type_id)
            if not tdef:
                continue
            title = tdef.get("title", type_id)
            # Генерируем 5 авто-инструментов для каждого типа
            for suffix, desc, params in [
                ("_add", f"Add entry to {title}", {"data": {"type": "object", "description": "Entry data"}}),
                ("_list", f"List {title} entries (up to 50, pagination)", {
                    "limit": {"type": "integer", "description": "Max entries (default 50)"},
                    "offset": {"type": "integer", "description": "Skip N entries (for pagination)"},
                }),
                ("_get", f"Get {title} entry by ID", {"id": {"type": "string", "description": "Entry ID"}}),
                ("_search", f"Search {title}", {"query": {"type": "string", "description": "Search query"}}),
                ("_delete", f"Delete entry from {title}", {"id": {"type": "string", "description": "Entry ID"}}),
            ]:
                tname = f"{type_id}{suffix}"
                if tool_names and tname not in tool_names:
                    continue
                if tname in seen_names:
                    continue  # Skip duplicates (e.g. active_window_get)
                seen_names.add(tname)
                properties = {}
                required = []
                for pname, pdef in params.items():
                    properties[pname] = pdef
                    required.append(pname)
                tools.append({
                    "type": "function",
                    "function": {
                        "name": tname,
                        "description": desc,
                        "parameters": {
                            "type": "object",
                            "properties": properties,
                            "required": required,
                        }
                    }
                })

        # Плагины — генерируем схемы из метаданных
        # Имя в схеме: plugin__name (двойное подчёркивание вместо двоеточия)
        # — двоеточие недопустимо в OpenAI function name spec (^[a-zA-Z0-9_-]+$)
        # Агент конвертирует plugin__name → plugin:name перед вызовом диспетчера
        for pname in self.plugin_loader.names:
            schema_name = f"plugin__{pname}"   # имя в JSON Schema для API
            filter_name = f"plugin:{pname}"     # внутреннее имя для фильтрации
            if tool_names and filter_name not in tool_names:
                continue
            if schema_name in seen_names:
                continue
            seen_names.add(schema_name)
            pinfo = self.plugin_loader.get_plugin_info(pname)
            pdesc = pinfo.get("description", pname) if pinfo else pname
            pargs = pinfo.get("args", {}) if pinfo else {}
            prequired = pinfo.get("required_args") if pinfo else None
            properties = {}
            required = []
            for aname, adesc in pargs.items():
                properties[aname] = {"type": "string", "description": str(adesc)}
                # If TOOL_REQUIRED_ARGS defined — use it, else mark all required
                if prequired is not None:
                    if aname in prequired:
                        required.append(aname)
                else:
                    required.append(aname)
            tools.append({
                "type": "function",
                "function": {
                    "name": schema_name,
                    "description": f"[PLUGIN] {pdesc}",
                    "parameters": {
                        "type": "object",
                        "properties": properties,
                        "required": required,
                    }
                }
            })

        # Кастомные инструменты внешних менеджеров
        for type_id in self.manager_loader.get_managed_types():
            mgr_info = self.manager_loader.get_manager_info(type_id)
            if not mgr_info:
                continue
            for tname in mgr_info.get("tools", []):
                if tool_names and tname not in tool_names:
                    continue
                if tname in seen_names:
                    continue
                seen_names.add(tname)
                descs = self.manager_loader.get_custom_tool_descriptions(type_id)
                tdesc = descs.get(tname, tname)
                mgr_data = self.manager_loader._managers.get(type_id, {})
                tool_meta = mgr_data.get("tools", {}).get(tname, {})
                properties = {}
                required = []
                for aname, adesc in tool_meta.get("args", {}).items():
                    properties[aname] = {"type": "string", "description": str(adesc)}
                    required.append(aname)
                tools.append({
                    "type": "function",
                    "function": {
                        "name": tname,
                        "description": f"[MANAGER] {tdesc}",
                        "parameters": {
                            "type": "object",
                            "properties": properties,
                            "required": required,
                        }
                    }
                })

        return tools

    def get_tools_for_prompt(self, allowed_tools: Optional[set] = None, *, _continuation_client=None) -> str:
        """Compact tool overview for LLM system prompt.

        Only: category names with tool lists + active dynamic entities + plugins.
        Detailed docs live in .md prompt sections (loaded dynamically by task keywords).

        Args:
            allowed_tools: optional whitelist (matches the set passed to
                get_ollama_tools). When provided, the overview is filtered
                so the system prompt mirrors the schemas actually offered
                to the LLM. Plugin names use the ``plugin:foo`` form here.
        """
        if _continuation_client is not None:
            from body_bridge import _bound_schema
            if allowed_tools != {'body_request'}:
                raise ValueError('body-bound-tools')
            schema = _bound_schema(_continuation_client)
            return 'TOOLS:\nbody_request: ' + schema[0]['function']['description']
        allowed = set(allowed_tools) if allowed_tools else None
        lines = ["TOOLS:"]

        # Categories — compact: icon Title: tool1, tool2, ...
        # When filtered: only show categories with at least one allowed tool,
        # and within each category list only the allowed names.
        for cat_id, cat in self._categories.items():
            cat_tools = list(cat.get("tools", []))
            if allowed is not None:
                cat_tools = [t for t in cat_tools if t in allowed]
                if not cat_tools:
                    continue
            tool_names = ", ".join(cat_tools)
            icon = cat.get("icon", "📦")
            title = cat.get("title", cat_id)
            lines.append(f"  {icon} {title}: {tool_names}")

        # Plugins — name + short description
        plugin_names = self.plugin_loader.names
        if plugin_names:
            if allowed is not None:
                plugin_names = [
                    pn for pn in plugin_names if f"plugin:{pn}" in allowed
                ]
            if plugin_names:
                plugin_parts = []
                for pn in plugin_names:
                    info = self.plugin_loader.get_plugin_info(pn)
                    desc = (info.get("description", "") if info else "")[:60]
                    if desc:
                        plugin_parts.append(f"plugin:{pn} ({desc})")
                    else:
                        plugin_parts.append(f"plugin:{pn}")
                lines.append(f"  🔌 Plugins: {', '.join(plugin_parts)}")

        # Dynamic entities — types, tools, title indices
        dynamic_types = self.entity_manager.get_dynamic_types()
        if dynamic_types:
            indexed_type_ids = set()
            try:
                from entity_registry import INDEX_MAX_ENTRIES
                for td in self.entity_manager._registry.with_index_in_prompt():
                    indexed_type_ids.add(td.type_id)
            except Exception:
                INDEX_MAX_ENTRIES = 50

            entity_lines: list[str] = []
            for tid in dynamic_types:
                tdef = self.entity_manager.get_type(tid)
                if not tdef:
                    continue
                type_tool_names = list(
                    self.entity_manager.tool_names_for_type(tid)
                )
                custom_tool_names: list[str] = []
                if self.manager_loader.has_manager(tid):
                    custom_descs = self.manager_loader.get_custom_tool_descriptions(tid)
                    if custom_descs:
                        custom_tool_names = list(custom_descs.keys())

                if allowed is not None:
                    type_tool_names = [t for t in type_tool_names if t in allowed]
                    custom_tool_names = [t for t in custom_tool_names if t in allowed]
                    # Drop the entity entirely if no tools survived the filter.
                    if not type_tool_names and not custom_tool_names:
                        continue

                icon = tdef.get("icon", "📦")
                title = tdef.get("title", tid)
                tools_str = ", ".join(type_tool_names)
                managed = " [mgr]" if self.manager_loader.has_manager(tid) else ""
                entity_lines.append(
                    f"  {icon} {title} ({tid}){managed}: {tools_str}"
                )
                if custom_tool_names:
                    entity_lines.append(f"     + {', '.join(custom_tool_names)}")
                # Title index for strategic types
                if tid in indexed_type_ids:
                    try:
                        count = self.entity_manager._db.count_entries(tid)
                        if 0 < count <= INDEX_MAX_ENTRIES:
                            result = self.entity_manager.list_entries(
                                tid, limit=INDEX_MAX_ENTRIES,
                                sort_by="id", sort_order="asc")
                            items = result.get("items", [])
                            if items:
                                titles = [f"#{it['id']} {it['title']}"
                                          for it in items if it.get("title")]
                                if titles:
                                    entity_lines.append(
                                        f"     Index: {' | '.join(titles)}"
                                    )
                    except Exception:
                        pass

            if entity_lines:
                lines.append("")
                lines.append("DYNAMIC ENTITIES:")
                lines.extend(entity_lines)

        return "\n".join(lines)
