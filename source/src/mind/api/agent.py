"""
AgentMixin — Ядро агентского цикла.

Включает:
    _get_agent_system_prompt   — системный промпт (в prompt.py)
    act                        — публичный вход с обёрткой Ctrl+C
    _act_internal              — основной цикл: планирование → выполнение подзадач
    _think_between_subtasks    — LLM-рефлексия между подзадачами
    _build_subtask_status      — блок статуса плана для промпта
"""

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Optional, Dict, List

import sys
from logger import log, _safe_print
from agent_base import (
    normalize_plugin_name,
    serialize_result, check_success,
    build_assistant_msg, build_tool_msg, build_error_msg, build_blocked_msg,
    detect_loop,
)
from .prompt import PromptMixin


class AgentMixin(PromptMixin):
    """Ядро агентского цикла Koan."""


    def act(self, query: str, stream: bool = True) -> str:
        """
        Агентский режим: автоконтекст → проверка повторов → планирование → выполнение.

        1. Автоматически фокусирует контекст на задаче
        2. Проверяет существующую работу (repeat detection)
        3. Оценивает и разбивает на подзадачи
        4. Выполняет каждую подзадачу, всегда помня весь план
        5. Записывает прогресс в контекст, выходит из фокуса
        """
        self.context.add_to_history("user", query)
        log.action("agent", "Starting agent", query[:60])
        log.separator()

        try:
            return self._act_internal(query, stream)
        except KeyboardInterrupt:
            _safe_print("\n\n  \033[93m⚡ Stopped by user (Ctrl+C)\033[0m")
            log.warn("agent", "Task interrupted by user")
            self.context.add_note("⚡ Task interrupted by user")
            self.context.unfocus()
            self.tools.set_project_dir(None)
            # Отмечаем проект как неудачный (прерван)
            # Нужно проверить наличие регистрации — могли прервать до неё
            try:
                # Синхронизируем реестр — пометим creating как failed
                for name, entry in list(self.registry._data["projects"].items()):
                    if entry["status"] == "creating":
                        self.registry.mark_failed(name, "interrupted by user")
            except Exception:
                pass
            return "Task interrupted by user."

    def _act_internal(self, query: str, stream: bool = True) -> str:
        """Внутренняя реализация агентского режима."""
        # ─── Автоконтекст: фокус на задаче ───
        log.action("agent", "Autocontext: focusing")
        focus_result = self.context.auto_focus_for_task(query)
        if stream:
            topic_path = " > ".join(focus_result.get("path", []))
            _safe_print(f"\n  \033[94m🎯 Context: {topic_path}\033[0m")
            if focus_result.get("has_history"):
                _safe_print(f"    📝 Has previous history ({focus_result.get('notes_count', 0)} notes)")

        # ─── Реестр проектов: синхронизация и очистка (не чаще раз в 60с) ───
        _now = time.time()
        _last = getattr(self, '_last_registry_sync', 0)
        if _now - _last > 60:
            log.action("registry", "Project registry sync")
            if stream:
                _safe_print("\n  \033[94m📦 Checking project registry...\033[0m")
            self.registry.sync(stream=stream)
            cleaned = self.registry.cleanup_stale(stream=stream)
            if cleaned and stream:
                _safe_print(f"  \033[91m🗑 Removed {len(cleaned)} stale project(s)\033[0m")
            self._last_registry_sync = _now

        # Поиск похожих проектов в реестре (для информации)
        similar_projects = self.registry.find_similar(query)
        if similar_projects:
            for sp in similar_projects:
                status = sp.get("status", "?")
                name = sp.get("name", "?")
                status_icons = {"done": "✅", "creating": "🔄", "failed": "❌", "orphan": "❓"}
                icon = status_icons.get(status, "❔")
                if stream:
                    _safe_print(f"    {icon} Similar project: {name} ({status})")

        # ─── Фаза 1: Планирование ───
        log.action("agent", "Phase 1: Planning")

        # ─── Определение типа задачи ───
        task_type, existing_project = self._detect_task_type(query)
        project_dir = None
        project_name = None
        is_modify = False

        modify_context = ""  # Автоконтекст для modify-режима

        if task_type == "modify":
            project_name = existing_project
            project_dir = str(Path(self.tools.projects_dir) / project_name)
            is_modify = True
            log.data("agent", "Mode", f"modify → {project_name}")
            if stream:
                _safe_print(f"\n  \033[93m🔧 Modifying project: {project_name}\033[0m")
                _safe_print(f"    📁 Folder: {project_dir}")
            self.tools.set_project_dir(project_dir)

            # ── Автосканирование проекта: собираем полный контекст ──
            if stream:
                _safe_print("    \033[90m📂 Scanning project structure...\033[0m")
            log.action("agent", "Auto-scanning project for modify")

            ctx_parts = []

            # 1. Дерево исходников
            try:
                src_tree = self.tools.file.tree(project_dir, max_depth=4)
                ctx_parts.append(f"📁 SOURCES ({project_dir}):\n{src_tree}")
            except Exception:
                ctx_parts.append(f"📁 SOURCES: failed to read {project_dir}")

            # 2. Дерево билда
            build_project = Path(self.tools.build_dir) / project_name
            if build_project.exists():
                try:
                    build_tree = self.tools.file.tree(str(build_project), max_depth=2)
                    ctx_parts.append(f"📦 BUILD ({build_project}):\n{build_tree}")
                    # Ищем exe
                    exes = list(build_project.glob("*.exe"))
                    if exes:
                        ctx_parts.append(f"🎯 EXE: {exes[0]}")
                except Exception:
                    pass
            else:
                ctx_parts.append(f"📦 BUILD: not built yet (folder {build_project} does not exist)")

            # 3. Инфо о билде
            build_base = self.tools.build_dir
            build_cmd = (
                f"cd {project_dir} && pyinstaller -y --onedir "
                f"--distpath {build_base} "
                f"--workpath {build_base}/_temp/{project_name} "
                f"--specpath {build_base}/_temp/{project_name} "
                f"--name {project_name} main.py"
            )
            ctx_parts.append(f"🔧 BUILD COMMAND: shell → {build_cmd}")

            modify_context = "\n\n".join(ctx_parts)
            log.data("agent", "Autocontext modify", f"{len(modify_context)} chars")
            if stream:
                _safe_print(f"    \033[90m✓ Context collected ({len(ctx_parts)} blocks)\033[0m")
        elif task_type == "create":
            if stream:
                _safe_print("\n  \033[93m⚙ Determining project name...\033[0m")
            project_name = self._generate_project_name(query)
            project_dir = str(Path(self.tools.projects_dir) / project_name)
            log.data("agent", "Project folder", project_dir)
            if stream:
                _safe_print(f"    📁 New project: {project_dir}")
            self.tools.set_project_dir(project_dir)
        elif task_type == "plugin":
            # ─── Создание плагина (внешнего инструмента) ───
            plugins_dir = self.tools.plugins_dir
            log.action("agent", "Creating plugin")
            if stream:
                _safe_print("\n  \033[93m🔌 Creating plugin\033[0m")
                _safe_print(f"    📁 Folder: {plugins_dir}")

            # Показываем существующие плагины
            existing_plugins = self.tools.plugin_loader.list_plugins()
            if existing_plugins:
                if stream:
                    _safe_print("    📋 Existing plugins:")
                    for pname, pdesc in existing_plugins.items():
                        _safe_print(f"      • {pname}: {pdesc}")

            # ─── PRE-CREATION EVALUATION ───
            # Перед созданием нового плагина — LLM оценивает, нет ли уже подходящего
            if existing_plugins:
                plugins_desc = "\n".join(f"  - {n}: {d}" for n, d in existing_plugins.items())
                eval_prompt = (
                    f"User request: {query}\n\n"
                    f"ALREADY EXISTING plugins:\n{plugins_desc}\n\n"
                    f"Question: is there an existing plugin that ALREADY DOES what the user asks?\n"
                    f"Or does the user want to FIX/MODIFY an existing plugin rather than create a new one?\n\n"
                    f"Answer STRICTLY in one line:\n"
                    f"  new — a NEW plugin is needed, nothing similar exists\n"
                    f"  exists:<plugin_name> — a suitable plugin already exists, creation NOT needed\n"
                    f"  fix:<plugin_name> — user wants to FIX/MODIFY an existing plugin\n"
                )
                eval_response = self._call_ollama_silent(eval_prompt, think=False)
                eval_result = (eval_response or "").strip().split("\n")[0].strip().lower()
                log.data("agent", "Pre-creation eval", eval_result)

                if eval_result.startswith("exists:"):
                    matched_plugin = eval_result[7:].strip()
                    msg = (
                        f"Plugin '{matched_plugin}' already exists and does what you ask."
                        f" Use plugin:{matched_plugin}."
                    )
                    if stream:
                        _safe_print(f"\n  \033[92m✓ {msg}\033[0m\n")
                    log.ok("agent", f"Pre-creation: already exists {matched_plugin}")
                    self.context.add_note(msg)
                    self.context.unfocus()
                    return msg
                elif eval_result.startswith("fix:"):
                    matched_plugin = eval_result[4:].strip()
                    log.ok("agent", f"Pre-creation: redirect to general (fix {matched_plugin})")
                    if stream:
                        _safe_print(f"\n  \033[93m🔄 Switching to fix plugin: {matched_plugin}\033[0m\n")
                    # Переопределяем на general-режим для исправления
                    task_type = "general"
                    # general обработается ниже
                else:
                    log.ok("agent", "Pre-creation: new plugin, no duplicates")

            if task_type == "plugin":
                # Устанавливаем project_dir на plugins_dir чтобы все write шли туда
                project_dir = plugins_dir
                self.tools.set_project_dir(project_dir)
        elif task_type == "run":
            # ─── Быстрый запуск проекта (без планирования) ───
            project_name = existing_project
            log.action("agent", f"Running project: {project_name}")
            if stream:
                _safe_print(f"\n  \033[93m🚀 Running project: {project_name}\033[0m")

            build_project = Path(self.tools.build_dir) / project_name
            exe_path = build_project / f"{project_name}.exe"

            # Если точного совпадения нет — ищем любой .exe в папке билда
            if not exe_path.exists() and build_project.exists():
                exes = list(build_project.glob("*.exe"))
                if exes:
                    exe_path = exes[0]

            if exe_path.exists():
                subprocess.Popen(
                    f'start "" "{exe_path}"',
                    shell=True,
                    cwd=str(exe_path.parent)
                )
                if stream:
                    _safe_print(f"    📂 Path: {exe_path}")
                    _safe_print("\n  \033[92m✓ Project launched!\033[0m\n")
                log.ok("agent", f"Launched: {exe_path}")
                self.context.add_note(f"🚀 Launched: {exe_path}")
                self.context.unfocus()
                return f"Project {project_name} launched: {exe_path}"
            else:
                if stream:
                    _safe_print(f"    \033[91m❌ Exe not found: {exe_path}\033[0m")
                    _safe_print(f"    💡 Build the project first: 'build {project_name}'")
                    _safe_print()
                log.warn("agent", f"Exe not found: {exe_path}")
                self.context.unfocus()
                return f"Exe not found: {exe_path}. Build the project first."
        elif task_type == "build":
            # ─── Быстрая сборка проекта (без планирования) ───
            project_name = existing_project
            project_dir = str(Path(self.tools.projects_dir) / project_name)
            log.action("agent", f"Building project: {project_name}")
            if stream:
                _safe_print(f"\n  \033[93m🔨 Building project: {project_name}\033[0m")
                _safe_print(f"    📁 Sources: {project_dir}")

            # Проверяем наличие main.py
            main_py = Path(project_dir) / "main.py"
            if not main_py.exists():
                if stream:
                    _safe_print(f"    \033[91m❌ main.py not found in {project_dir}\033[0m")
                    _safe_print()
                log.warn("agent", f"main.py not found: {project_dir}")
                self.context.unfocus()
                return f"main.py not found in {project_dir}. Project cannot be built."

            build_base = self.tools.build_dir
            build_cmd = (
                f"cd {project_dir} && pyinstaller -y --onedir "
                f"--distpath {build_base} "
                f"--workpath {build_base}/_temp/{project_name} "
                f"--specpath {build_base}/_temp/{project_name} "
                f"--name {project_name} main.py"
            )

            if stream:
                _safe_print("    ⚙ Running PyInstaller...")
            log.action("agent", "Build", build_cmd[:80])

            result = self.tools.call("shell", command=build_cmd, timeout=300)

            if result.get("success"):
                # Очистка временных файлов
                temp_dir = Path(build_base) / "_temp" / project_name
                if temp_dir.exists():
                    self.tools.call("shell", command=f'rmdir /s /q "{temp_dir}"')

                exe_path = Path(build_base) / project_name / f"{project_name}.exe"
                if stream:
                    _safe_print(f"    📦 Build: {exe_path}")
                    _safe_print("\n  \033[92m✓ Project built!\033[0m\n")
                log.ok("agent", f"Built: {exe_path}")
                self.context.add_note(f"🔨 Built: {exe_path}")
                self.context.unfocus()
                return f"Project {project_name} built: {exe_path}"
            else:
                err = result.get("error", "unknown")
                stderr = result.get("stderr", "")
                if stream:
                    _safe_print(f"    \033[91m❌ Build error: {err}\033[0m")
                    if stderr:
                        last_lines = stderr.strip().split("\n")[-5:]
                        for line in last_lines:
                            _safe_print(f"      {line}")
                    _safe_print()
                log.error("agent", f"Build error: {err}")
                self.context.unfocus()
                return f"Build error {project_name}: {err}"

        # ─── Delete: мгновенное удаление проекта (без планирования) ───
        if task_type == "delete":
            project_name = existing_project
            if not project_name:
                log.warn("agent", "Delete without project name")
                self.context.unfocus()
                return "Could not determine project name for deletion."
            project_dir_path = Path(self.tools.projects_dir) / project_name
            build_project = Path(self.tools.build_dir) / project_name
            build_temp = Path(self.tools.build_dir) / "_temp" / project_name

            log.action("agent", f"Deleting project: {project_name}")
            if stream:
                _safe_print(f"\n  \033[91m🗑 Deleting project: {project_name}\033[0m")

            deleted = []
            errors = []

            # 1. Удаляем исходники
            if project_dir_path.exists():
                try:
                    import shutil
                    shutil.rmtree(project_dir_path)
                    deleted.append(f"📁 Sources: {project_dir_path}")
                except Exception as e:
                    errors.append(f"Sources: {e}")

            # 2. Удаляем билд
            if build_project.exists():
                try:
                    import shutil
                    shutil.rmtree(build_project)
                    deleted.append(f"📦 Build: {build_project}")
                except Exception as e:
                    errors.append(f"Build: {e}")

            # 3. Удаляем temp
            if build_temp.exists():
                try:
                    import shutil
                    shutil.rmtree(build_temp)
                    deleted.append(f"🗑 Temp: {build_temp}")
                except Exception as e:
                    errors.append(f"Temp: {e}")

            # 4. Удаляем из реестра
            if project_name in self.registry._data.get("projects", {}):
                del self.registry._data["projects"][project_name]
                self.registry._save()
                deleted.append("📋 Registry: entry removed")

            if stream:
                for d in deleted:
                    _safe_print(f"    \033[92m✓\033[0m {d}")
                for e in errors:  # type: ignore[misc]
                    _safe_print(f"    \033[91m✗\033[0m {e}")  # type: ignore[misc]
                if deleted:
                    _safe_print(f"\n  \033[92m✓ Project {project_name} deleted\033[0m\n")
                else:
                    _safe_print("\n  \033[93m⚠ Nothing found to delete\033[0m\n")

            log.ok("agent", f"Deleted: {project_name} ({len(deleted)} items)")
            self.context.add_note(f"🗑 Deleted project: {project_name}")
            self.context.unfocus()
            return f"Project {project_name} deleted. Removed: {len(deleted)} items."

        # ─── Stack: обработка стека задач ───
        if task_type == "stack":
            return self._process_task_stack(query, stream)

        # ─── Self-GUI: модификация собственного интерфейса ───
        if task_type == "self_gui":
            log.action("agent", "Self-modifying GUI")
            if stream:
                _safe_print("\n  \033[95m🎨 Self-modifying GUI\033[0m")

            # Определяем gui_dir (аналогично gui_server.py)
            if getattr(sys, "frozen", False):
                _gui_dir = str(Path(sys.executable).parent / "gui")
            else:
                _gui_dir = str(Path(__file__).parent / "gui")

            if stream:
                _safe_print(f"    📁 GUI: {_gui_dir}")

            # Собираем контекст: структура gui/
            _gui_tree = self.tools.file.tree(_gui_dir, max_depth=3)
            _gui_context = f"📁 GUI STRUCTURE ({_gui_dir}):\n{_gui_tree}"

            system = self._get_agent_system_prompt(task_hint="gui")
            # rules_selfgui.md подключается через профиль; подставляем переменные
            if hasattr(self, "prompt_builder"):
                selfgui_section = self.prompt_builder._load("rules_selfgui")
                if selfgui_section:
                    system += "\n\n" + selfgui_section.format(gui_dir=_gui_dir, gui_context=_gui_context)
            else:
                system += f"\n\n⚠️ MODE: Self-modification of OWN GUI.\nPath: {_gui_dir}\n{_gui_context}\n"

            SELF_GUI_TOOLS = {
                "tree", "read_file", "grep", "list_dir", "find", "file_info",
                "write_file", "replace_in_file", "multi_replace_in_file", "insert_at_line", "append_file",
                "shell", "extract_functions",
                "self_insight_add",
            }
            # Плагины тоже (web_search для поиска дизайн-идей)
            for pname in self.tools.plugin_loader.names:
                SELF_GUI_TOOLS.add(f"plugin:{pname}")

            gui_tools = self.tools.get_ollama_tools(list(SELF_GUI_TOOLS))
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": query},
            ]
            gathered_context = {}
            recent_sigs = []
            final_response = ""
            MAX_GUI_ITERATIONS = 12

            for iteration in range(1, MAX_GUI_ITERATIONS + 1):
                log.step("agent", iteration, MAX_GUI_ITERATIONS, "self-gui-agent")

                if len(recent_sigs) >= 3:
                    last3 = recent_sigs[-3:]
                    loop_reason = detect_loop(last3, window=3, max_same=3,
                                             check_aba=True, check_abab=False)
                    if loop_reason:
                        log.warn("agent", f"Self-GUI looped: {loop_reason}")
                        break

                chat_result = self._call_ollama_chat(
                    messages, tools=gui_tools, think=True, stream=False
                )
                if not chat_result:
                    break

                content = chat_result.get("content", "")
                tool_calls = self._parse_native_tool_calls(chat_result)

                if not tool_calls:
                    final_response = content
                    break

                messages.append(build_assistant_msg(content, chat_result))

                iter_sig = []
                for call in tool_calls:
                    tool_name = call["tool"]
                    args = call["args"]

                    tool_name = normalize_plugin_name(tool_name)

                    if tool_name not in SELF_GUI_TOOLS:
                        log.warn("tools", f"⛔ {tool_name} blocked in self-gui mode")
                        if stream:
                            _safe_print(f"    \033[93m⛔\033[0m {tool_name} — blocked")
                        messages.append(
                            build_blocked_msg(tool_name, "self-gui"))
                        iter_sig.append(f"BLOCKED:{tool_name}")
                        continue

                    log.action("tools", f"▶ {tool_name}", json.dumps(args, ensure_ascii=False)[:80])
                    iter_sig.append(f"{tool_name}:{json.dumps(args, sort_keys=True)}")

                    if stream:
                        _safe_print(self._format_tool_call(tool_name, args))

                    try:
                        result = self.tools.call(tool_name, **args)
                        success = check_success(result)
                        if success:
                            log.ok("tools", f"✓ {tool_name}")
                            if stream:
                                _safe_print(f"    \033[92m✓\033[0m {tool_name}")
                        else:
                            err = result.get('error', 'unknown') if isinstance(result, dict) else ''
                            log.warn("tools", f"⚠ {tool_name}: {err}")
                            if stream:
                                _safe_print(f"    \033[93m⚠\033[0m {tool_name}: {err}")
                        result_str = serialize_result(result)
                        messages.append(build_tool_msg(tool_name, result_str))
                        if isinstance(result, dict) and result.get("success", True):
                            if tool_name == "read_file":
                                fpath = args.get("path", "?")
                                c = result.get("content", "")
                                if c:
                                    gathered_context[f"📄 {Path(fpath).name}"] = c[:3000]
                    except Exception as e:
                        log.error("tools", f"✗ {tool_name}: {e}")
                        if stream:
                            _safe_print(f"    \033[91m✗\033[0m {tool_name}: {e}")
                        messages.append(build_error_msg(tool_name, str(e)))

                recent_sigs.append("|".join(iter_sig))

            if not final_response and gathered_context:
                ctx_text = "\n".join(f"[{k}]:\n{v}" for k, v in gathered_context.items())
                fallback_messages = [
                    {"role": "system", "content": system},
                    {"role": "user", "content": (
                        f"Request: {query}\n\nGathered data:\n{ctx_text}"
                        "\n\nProvide an answer based on the data."
                    )},
                ]
                fr = self._call_ollama_chat(fallback_messages, tools=None, think=True, stream=False)
                if fr:
                    final_response = fr.get("content", "")

            if not final_response:
                final_response = "Failed to perform GUI modification."

            self.context.add_to_history("koan", final_response)
            if stream:
                _safe_print(f"\n{final_response}\n")
            log.ok("agent", f"Self-GUI: {len(final_response)} chars")
            self.context.unfocus()
            return final_response

        # ─── General: мини-агент с инструментами (без планировщика) ───
        if task_type == "general":
            log.action("agent", "General request — agent with tools")
            if stream:
                _safe_print("\n  \033[94m💭 Exploring...\033[0m")

            system = self._get_agent_system_prompt(task_hint=query)
            # Всегда подключаем rules_general для general-режима
            builder = self._get_prompt_builder()
            general_section = builder._load("rules_general")
            if general_section:
                system += "\n\n" + general_section

            # Динамический отбор инструментов через tool_selector (keyword + RAG)
            GENERAL_ALLOWED_TOOLS = set(
                self.tools.tool_selector.select(
                    query, mode="chat", max_tools=80,
                    include_all_entities_and_plugins=True,
                )
            )
            log.ok("agent", f"General tools: {len(GENERAL_ALLOWED_TOOLS)} selected by tool_selector")

            MAX_GENERAL_ITERATIONS = 8
            # JSON Schema инструментов для native tool calling
            general_tools = self.tools.get_ollama_tools(list(GENERAL_ALLOWED_TOOLS))
            # ── Tool recommendations via RAG ──
            _tool_hint = ""
            try:
                _tool_hint = self.tools.tool_selector.recommend(
                    query, top_k=8)
            except Exception:
                pass

            _user_content = query
            if _tool_hint:
                _user_content += f"\n\n{_tool_hint}"

            # Историк сообщений для /api/chat
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": _user_content},
            ]
            gathered_context = {}  # Накопленные данные из инструментов
            recent_sigs = []  # Для anti-loop
            final_response = ""

            for iteration in range(1, MAX_GENERAL_ITERATIONS + 1):
                log.step("agent", iteration, MAX_GENERAL_ITERATIONS, "general-agent")

                # Anti-loop: AAA, ABA
                if len(recent_sigs) >= 3:
                    loop_reason = detect_loop(recent_sigs, window=3, max_same=3,
                                             check_aba=True, check_abab=False)
                    if loop_reason:
                        log.warn("agent", f"General-agent: {loop_reason}")
                        break

                chat_result = self._call_ollama_chat(messages, tools=general_tools)
                if not chat_result:
                    break

                content = chat_result.get("content", "")
                tool_calls = self._parse_native_tool_calls(chat_result)

                # Нет вызовов инструментов → финальный ответ
                if not tool_calls:
                    final_response = content
                    break

                # Добавляем ответ ассистента в историю сообщений
                messages.append(build_assistant_msg(content, chat_result))

                # Выполняем инструменты (только из белого списка)
                iter_sig = []
                for call in tool_calls:
                    tool_name = call["tool"]
                    args = call["args"]

                    # API-safe формат: plugin__name → plugin:name
                    tool_name = normalize_plugin_name(tool_name)

                    # Блокируем write-инструменты в general-режиме
                    if tool_name not in GENERAL_ALLOWED_TOOLS and not tool_name.startswith("plugin:"):
                        log.warn("tools", f"⛔ {tool_name} blocked in general mode")
                        if stream:
                            _safe_print(f"    \033[93m⛔\033[0m {tool_name} — blocked (read only)")
                        messages.append(
                            build_blocked_msg(tool_name, "general"))
                        iter_sig.append(f"BLOCKED:{tool_name}")
                        continue

                    log.action("tools", f"▶ {tool_name}", json.dumps(args, ensure_ascii=False)[:80])
                    iter_sig.append(f"{tool_name}:{json.dumps(args, sort_keys=True)}")

                    if stream:
                        _safe_print(self._format_tool_call(tool_name, args))

                    try:
                        result = self.tools.call(tool_name, **args)
                        success = check_success(result)
                        if success:
                            log.ok("tools", f"✓ {tool_name}")
                            if stream:
                                _safe_print(f"    \033[92m✓\033[0m {tool_name}")
                        else:
                            err = result.get('error', 'unknown') if isinstance(result, dict) else ''
                            log.warn("tools", f"⚠ {tool_name}: {err}")
                            if stream:
                                _safe_print(f"    \033[93m⚠\033[0m {tool_name}: {err}")
                        # Добавляем результат как tool-сообщение
                        result_str = serialize_result(result)
                        messages.append(build_tool_msg(tool_name, result_str))
                        # Накапливаем контекст для fallback
                        if tool_name == "tree" and isinstance(result, str):
                            gathered_context["🌳 tree"] = result[:1500]
                        elif isinstance(result, dict) and result.get("success", True):
                            if tool_name == "read_file":
                                fpath = args.get("path", "?")
                                c = result.get("content", "")
                                if c:
                                    gathered_context[f"📄 {Path(fpath).name}"] = c[:3000]
                            elif tool_name == "grep":
                                gathered_context["🔍 grep"] = str(result.get("matches", result))[:1000]
                            elif tool_name == "shell":
                                stdout = result.get("stdout", "")
                                if stdout:
                                    gathered_context["💻 shell"] = stdout[:1000]
                    except Exception as e:
                        log.error("tools", f"✗ {tool_name}: {e}")
                        if stream:
                            _safe_print(f"    \033[91m✗\033[0m {tool_name}: {e}")
                        messages.append(build_error_msg(tool_name, str(e)))

                recent_sigs.append("|".join(iter_sig))

            # Если финального ответа нет (зацикливание) — генерируем из контекста
            if not final_response and gathered_context:
                ctx_text = "\n".join(f"[{k}]:\n{v}" for k, v in gathered_context.items())
                fallback_messages = [
                    {"role": "system", "content": system},
                    {"role": "user", "content": (
                        f"Request: {query}\n\nGathered data:\n{ctx_text}"
                        "\n\nProvide an answer based on the data."
                    )},
                ]
                fallback_result = self._call_ollama_chat(fallback_messages)
                content = fallback_result.get("content", "") if fallback_result else ""
                final_response = content or "Failed to generate response."
            elif not final_response:
                final_response = "Failed to get response."

            # Сохраняем в контекст
            self.context.add_note(f"📝 Request: {query[:80]}")
            self.context.add_note(f"💡 Response:\n{final_response[:2000]}")
            self.context.add_to_history("koan", final_response)

            if stream:
                _safe_print(f"\n{final_response}\n")

            log.ok("agent", f"Response: {len(final_response)} chars, saved to context")
            self.context.unfocus()
            return final_response

        # Переменная для отслеживания: регистрируем только НОВЫЕ проекты (не плагины)
        registered_project_name = project_name if project_dir and not is_modify and task_type != "plugin" else None

        # ─── Поиск существующих планов в памяти ───
        existing_plan_subtasks = None
        relevant_plans = self.memory.find_relevant_plans(query)

        if relevant_plans and stream:
            log.action("agent", f"Found {len(relevant_plans)} plan(s) in memory")
            _safe_print("\n  \033[95m📋 Found plans in memory:\033[0m\n")
            for idx, plan in enumerate(relevant_plans, 1):
                status_icon = {"planned": "📋", "in_progress": "🔄", "completed": "✅"}.get(plan["status"], "⬜")
                _safe_print(f"    {status_icon} [{idx}] {plan['task'][:70]}")
                relevance = int(plan['score'] * 100)
                subtasks_cnt = plan['subtasks_count']
                progress = plan['progress']
                _safe_print(f"        Subtasks: {subtasks_cnt} | Progress: {progress} | Relevance: {relevance}%")
                # Показываем краткий список подзадач
                for st in plan.get("subtasks", [])[:5]:
                    _safe_print(f"          • {st.get('title', '?')}")
                if plan["subtasks_count"] > 5:
                    _safe_print(f"          ... and {plan['subtasks_count'] - 5} more")
                _safe_print()

            _safe_print("    [0] Create new plan")
            _safe_print()

            try:
                choice = input(f"  \033[93mChoose plan (1-{len(relevant_plans)}) or 0 for new:\033[0m ")
                choice = choice.strip()
                if choice.isdigit():
                    choice_num = int(choice)
                    if 1 <= choice_num <= len(relevant_plans):
                        chosen = relevant_plans[choice_num - 1]
                        existing_plan_subtasks = chosen["subtasks"]
                        log.ok("agent", f"Selected plan from memory: {chosen['id']}")
                        if stream:
                            _safe_print(f"\n  \033[92m✓ Using plan: {chosen['task'][:60]}\033[0m\n")
                        # Удаляем план из памяти (будет выполнен)
                        self.memory.delete(chosen["id"])
            except (KeyboardInterrupt, EOFError):
                if stream:
                    _safe_print("\n  Using new plan.\n")

        # ─── Декомпозиция или использование выбранного плана ───
        if existing_plan_subtasks:
            subtasks = existing_plan_subtasks
            decomposition = {"mode": "subtasks", "count": len(subtasks), "subtasks": subtasks}
            if stream:
                for st in subtasks:
                    effort = st.get("estimated_effort", "?")
                    icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(effort, "⚪")
                    _safe_print(f"    {icon} [{st.get('id', '?')}] {st.get('title', '?')}")
                _safe_print()
        else:
            # Декомпозиция — разбить на подзадачи
            if stream:
                _safe_print("\n  \033[93m⚙ Breaking into subtasks...\033[0m")

            decomposition = self.planner.decompose(
                query, project_dir=project_dir, build_dir=self.tools.build_dir,
                modify_mode=is_modify, project_context=modify_context,
                plugin_mode=(task_type == "plugin"),
            )
            subtasks = decomposition.get("subtasks", [{"id": 1, "title": query, "description": query}])

            if stream:
                for st in subtasks:
                    effort = st.get("estimated_effort", "?")
                    icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(effort, "⚪")
                    _safe_print(f"    {icon} [{st.get('id', '?')}] {st.get('title', '?')}")
                _safe_print()

        # Если слишком много — сохранить в память
        if decomposition.get("mode") == "memory":
            memory_id = decomposition.get("memory_id", "")
            if stream:
                _safe_print(f"  \033[95m[Memory]\033[0m Complex task, saved: {memory_id}")
            self.context.add_to_history("koan", f"Task saved to memory: {memory_id}")
            self.context.unfocus()
            self.tools.set_project_dir(None)
            return f"Task saved to memory: {memory_id}. Use 'memory {memory_id}' to view."

        # Записать план в контекст
        plan_note = "📋 Plan: " + " → ".join(st.get("title", "?") for st in subtasks)
        self.context.add_note(plan_note)

        # Регистрация проекта в реестре
        if registered_project_name:
            self.registry.register(registered_project_name, query, subtasks_count=len(subtasks))

        # ─── Фаза 2: Выполнение подзадач ───
        log.action("agent", f"Phase 2: Execution ({len(subtasks)} subtasks)")
        system = self._get_agent_system_prompt()

        # Жёстко указываем папку проекта в системном промпте
        if project_dir and is_modify:
            system += (
                f"\n\n⚠️ THIS IS A MODIFICATION OF AN EXISTING PROJECT in folder: {project_dir}/\n"
                f"Files already exist — DO NOT recreate the project!\n"
                f"For changes: read_file → replace_in_file / multi_replace_in_file.\n"
                f"For full file rewrite: delete → write_file.\n"
                f"For adding code: insert_at_line.\n"
            )
            if modify_context:
                system += f"\n== PROJECT STRUCTURE ==\n{modify_context}\n== END OF STRUCTURE ==\n"
        elif project_dir and task_type == "plugin":
            plugins_dir = self.tools.plugins_dir
            # Собираем инфо о существующих плагинах для контекста агента
            existing_info_lines = []
            existing_plugins = self.tools.plugin_loader.list_plugins()
            if existing_plugins:
                existing_info_lines.append("EXISTING PLUGINS (DO NOT create duplicates!):")
                for pname, pdesc in existing_plugins.items():
                    existing_info_lines.append(f"  - {pname}: {pdesc}")
                existing_info_lines.append("")
            existing_block = "\n".join(existing_info_lines)
            system += (
                f"\n\n🔌 CREATING A PLUGIN for Koan.\n"
                f"Plugins folder: {plugins_dir}/\n\n"
                f"{existing_block}"
                f"⚠️ BEFORE CREATING — MANDATORY:\n"
                f"1. list_dir on {plugins_dir}/ — see what already exists\n"
                f"2. If you see a plugin with a similar name/function — read_file and check\n"
                f"3. ONLY if nothing suitable exists — create a new one\n"
                f"4. If a suitable one exists — REPORT it and DO NOT create a duplicate!\n\n"
                f"Create a .py file (e.g.: {plugins_dir}/my_tool.py)\n"
                f"DO NOT create subfolders, DO NOT create __init__.py — only .py and .md files!\n"
                f"Filename = plugin name (snake_case, no spaces, no hyphens).\n"
                f"DO NOT start filename with _ (underscore) — such files are ignored!\n\n"
                f"REQUIRED PLUGIN FORMAT (.py):\n"
                f"```python\n"
                f"TOOL_NAME = \"tool_name\"         # unique, snake_case\n"
                f"TOOL_DESCRIPTION = \"Description for AI\"   # what the tool does\n"
                f"TOOL_ARGS = {{                          # arguments\n"
                f"    \"arg1\": \"argument description\",\n"
                f"}}\n\n"
                f"def run(**kwargs) -> dict:\n"
                f"    '''Main function.'''\n"
                f"    arg1 = kwargs.get(\"arg1\", \"\")\n"
                f"    # ... logic ...\n"
                f"    return {{\"success\": True, \"result\": \"...\"}}\n"
                f"```\n\n"
                f"PLUGIN INSTRUCTION (.md) — MANDATORY:\n"
                f"Create a .md file with the SAME NAME next to .py (e.g.: my_tool.py + my_tool.md).\n"
                f"The instruction describes: WHEN to use the plugin, what arguments, examples.\n"
                f"Format — freeform markdown. The instruction is automatically included in the system prompt.\n\n"
                f"RULES:\n"
                f"- run() ALWAYS returns dict with 'success' key\n"
                f"- All imports inside the file (stdlib + pip packages allowed)\n"
                f"- If a pip package is needed — install via pip_install BEFORE creating the plugin\n"
                f"- For HTTP requests: urllib.request (built-in) or requests (pip)\n"
                f"- COMPLETE working code, no stubs!\n"
            )
        elif project_dir:
            system += (
                f"\n\n⚠️ MANDATORY: ALL files for this project create ONLY in folder: {project_dir}/\n"
                f"DO NOT use any other paths! Do not use source/, build/, src/ — ONLY {project_dir}/\n"
                f"Example: {project_dir}/main.py, {project_dir}/src/app.js, {project_dir}/package.json\n"
            )

        # Формируем подсказку для conversation
        project_hint = ""
        if project_dir and is_modify:
            project_hint = (
                f"\n⚠️ PROJECT MODIFICATION: {project_dir}/ — files already exist,"
                " modify via read_file + replace_in_file!\n"
            )
        elif project_dir and task_type == "plugin":
            project_hint = (
                f"\n🔌 PLUGIN: create .py file + .md instruction in {project_dir}/"
                " using format TOOL_NAME/TOOL_DESCRIPTION/TOOL_ARGS/run()!\n"
            )
        elif project_dir:
            project_hint = f"\n⚠️ PROJECT FOLDER: {project_dir}/  — ALL files ONLY here!\n"

        all_actions = []
        completed_summaries: Dict[int, str] = {}
        accumulated_context: Dict[str, str] = {}  # Контекст между подзадачами (файлы, tree, результаты)

        # Вспомогательная функция: краткий путь для ключей контекста
        def _short(fpath_str):
            """Относительный путь от project_dir или имя файла."""
            try:
                if project_dir:
                    rel = str(Path(fpath_str).relative_to(project_dir))
                    return rel.replace("\\", "/")
            except ValueError:
                pass
            return Path(fpath_str).name

        # Предзаполнение контекста для modify-режима
        if is_modify and modify_context:
            accumulated_context["🏗️ Project structure"] = modify_context

        # JSON Schema инструментов для native tool calling (подзадачи — все доступные)
        subtask_tools = self.tools.get_ollama_tools()

        for task_idx, subtask in enumerate(subtasks, 1):
            title = subtask.get("title", f"Subtask {task_idx}")
            description = subtask.get("description", title)

            if stream:
                _safe_print(f"  \033[95m━━━ [{task_idx}/{len(subtasks)}] {title} ━━━\033[0m")
            log.step("agent", task_idx, len(subtasks), title)

            # Статус всех подзадач (обновляется каждую итерацию)
            subtask_status = self._build_subtask_status(subtasks, task_idx, completed_summaries)

            # Записываем начало подзадачи в контекст
            self.context.add_note(f"▶ Start [{task_idx}]: {title}")

            # ── Шаг размышления: адаптация плана между подзадачами ──
            # Оптимизация: пропускаем LLM-вызов, если все предыдущие шаги прошли без ошибок
            _has_errors = any(
                "ошибк" in str(v).lower() or "error" in str(v).lower() or "fail" in str(v).lower()
                for v in completed_summaries.values()
            )
            if task_idx > 1 and accumulated_context and _has_errors:
                if stream:
                    _safe_print("    \033[90m🤔 Analyzing next step...\033[0m")
                think_action, think_result = self._think_between_subtasks(
                    query, subtasks, task_idx, accumulated_context,
                    completed_summaries, project_dir
                )
                if think_action == "skip":
                    log.ok("agent", f"Subtask {task_idx} skipped: {think_result}")
                    if stream:
                        _safe_print(f"    \033[93m⏭ Skip: {think_result}\033[0m")
                    completed_summaries[task_idx] = f"skipped: {think_result}"
                    self.context.add_note(f"⏭ [{task_idx}] {title} — skipped: {think_result}")
                    if stream:
                        _safe_print()
                    continue
                elif think_result and think_result != description:
                    log.action("agent", f"Subtask {task_idx} adjusted", think_result[:80])
                    if stream:
                        _safe_print(f"    \033[90m📝 Adjusted: {think_result[:60]}\033[0m")
                    description = think_result

            # Агентский цикл для одной подзадачи
            # Максимум 5 итераций: основной вызов + read_file для edit + 2 на ошибки + 1 запас
            MAX_SUBTASK_ITERATIONS = 5

            # Формируем блок накопленного контекста
            acc_block = ""
            if accumulated_context:
                acc_parts = []
                total_len = 0
                for key, val in accumulated_context.items():
                    if total_len > 6000:
                        acc_parts.append("... (rest truncated)")
                        break
                    acc_parts.append(f"[{key}]:\n{val}")
                    total_len += len(val)
                acc_block = (
                    "\n== KNOWN CONTEXT (from previous steps) ==\n"
                    + "\n\n".join(acc_parts)
                    + "\n== END OF CONTEXT ==\n"
                )

            no_reread = ""
            if accumulated_context:
                no_reread = "\nDO NOT read files that are already in KNOWN CONTEXT — use information from there."

            # Историк сообщений для /api/chat (подзадача)
            subtask_messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": (
                    f"OVERALL TASK: {query}\n"
                    f"{project_hint}"
                    f"{acc_block}"
                    f"{subtask_status}\n"
                    f"CURRENT SUBTASK [{task_idx}/{len(subtasks)}]: {description}\n\n"
                    f"Perform EXACTLY ONE action for this subtask. Call ONE tool."
                    f"{no_reread}"
                )},
            ]

            subtask_actions = []
            recent_tool_signatures = []  # Для детекции зацикливания

            for iteration in range(1, MAX_SUBTASK_ITERATIONS + 1):
                log.step("agent", iteration, MAX_SUBTASK_ITERATIONS, f"Subtask {task_idx} iteration")

                # Детекция зацикливания: AAA, ABA, ABAB
                loop_reason = detect_loop(
                    recent_tool_signatures, window=4, max_same=3,
                    check_aba=True, check_abab=True)
                if loop_reason:
                    log.warn("agent", f"Subtask {task_idx} looped. Skipping.")
                    if stream:
                        _safe_print("    \033[93m⚠ Loop detected — skipping subtask\033[0m")
                    break

                chat_result = self._call_ollama_chat(subtask_messages, tools=subtask_tools)

                if not chat_result:
                    log.error("agent", "Empty response from model")
                    break

                content = chat_result.get("content", "")
                tool_calls = self._parse_native_tool_calls(chat_result)

                # Нет вызовов инструментов → подзадача завершена
                if not tool_calls:
                    log.ok("agent", f"Subtask {task_idx} — no calls, completing")
                    break

                # Добавляем ответ ассистента в историю сообщений
                subtask_messages.append(build_assistant_msg(content, chat_result))

                # Выполняем инструменты
                tool_results = []
                iteration_signature = []  # Сигнатура вызовов этой итерации
                for call in tool_calls:
                    tool_name = call["tool"]
                    args = call["args"]

                    log.action("tools", f"▶ {tool_name}", json.dumps(args, ensure_ascii=False)[:80])
                    iteration_signature.append(f"{tool_name}:{json.dumps(args, sort_keys=True)}")

                    # Красивый вывод вызова инструмента
                    if stream:
                        _safe_print(self._format_tool_call(tool_name, args))

                    try:
                        result = self.tools.call(tool_name, **args)
                        success = check_success(result)

                        if success:
                            log.ok("tools", f"✓ {tool_name}")
                            if stream:
                                _safe_print(f"    \033[92m✓\033[0m {tool_name}")
                        else:
                            err = result.get('error', 'unknown') if isinstance(result, dict) else ''
                            log.warn("tools", f"⚠ {tool_name}: {err}")
                            if stream:
                                _safe_print(f"    \033[93m⚠\033[0m {tool_name}: {err}")

                        tool_results.append({"tool": tool_name, "args": args, "result": result})
                        status = 'ok' if success else err
                        action_desc = f"[{tool_name}] {json.dumps(args, ensure_ascii=False)[:100]} → {status}"
                        all_actions.append(action_desc)
                        subtask_actions.append(action_desc)
                        # Добавляем результат как tool-сообщение
                        subtask_messages.append(build_tool_msg(
                            tool_name, serialize_result(result)))
                    except Exception as e:
                        log.error("tools", f"✗ {tool_name}: {e}")
                        if stream:
                            _safe_print(f"    \033[91m✗\033[0m {tool_name}: {e}")
                        tool_results.append({"tool": tool_name, "args": args, "error": str(e)})
                        all_actions.append(f"[{tool_name}] → error: {e}")
                        subtask_messages.append(build_error_msg(tool_name, str(e)))

                # Сохраняем сигнатуру итерации для anti-loop
                recent_tool_signatures.append("|".join(iteration_signature))

                # ── Накопление контекста: сохраняем полезные результаты между подзадачами ──
                for tr in tool_results:
                    t_name = tr.get("tool", "")
                    t_args = tr.get("args", {})
                    t_result = tr.get("result", {})
                    t_error = tr.get("error")
                    # tree() returns str directly
                    if t_name == "tree" and isinstance(t_result, str) and not t_error:
                        accumulated_context["🌳 tree"] = t_result[:1500]
                    elif isinstance(t_result, dict) and t_result.get("success", True) and not t_error:
                        if t_name == "read_file":
                            fpath = t_args.get("path", "?")
                            content = t_result.get("content", "")
                            short = _short(fpath)
                            if content:
                                accumulated_context[f"📄 {short}"] = content[:3000]
                        elif t_name == "list_dir":
                            items = t_result.get("items", [])
                            listing = "\n".join(str(i) for i in items)
                            dpath = t_args.get("path", ".")
                            accumulated_context[f"📁 {_short(dpath)}/"] = listing[:1000]
                        elif t_name == "grep":
                            matches = t_result.get("matches", str(t_result))
                            query_str = t_args.get("pattern", t_args.get("query", "?"))
                            accumulated_context[f"🔍 grep({query_str[:20]})"] = str(matches)[:1000]
                        elif t_name == "extract_functions":
                            funcs = t_result.get("functions", str(t_result))
                            fpath = t_args.get("path", "?")
                            accumulated_context[f"📋 functions({_short(fpath)})"] = str(funcs)[:1000]
                        elif t_name == "find":
                            results = t_result.get("results", str(t_result))
                            pattern = t_args.get("pattern", "?")
                            accumulated_context[f"🔍 find({pattern})"] = str(results)[:1000]
                        elif t_name == "shell":
                            stdout = t_result.get("stdout", "")
                            if stdout:
                                cmd = t_args.get("command", "")[:30]
                                accumulated_context[f"💻 {cmd}"] = stdout[:1000]
                        # --- Write-операции: отмечаем что файл был изменён ---
                        elif t_name == "write_file":
                            fpath = t_args.get("path", "?")
                            short = _short(fpath)
                            accumulated_context[f"✏️ {short}"] = f"CREATED new file: {fpath}"
                            accumulated_context.pop(f"📄 {short}", None)
                        elif t_name == "replace_in_file":
                            fpath = t_args.get("path", "?")
                            short = _short(fpath)
                            old_text = t_args.get("old", "")[:80]
                            new_text = t_args.get("new", "")[:200]
                            mod_val = f"MODIFIED: {fpath}\nWas: {old_text}...\nNow: {new_text}..."
                            accumulated_context[f"✏️ {short}"] = mod_val
                            accumulated_context.pop(f"📄 {short}", None)
                        elif t_name == "multi_replace_in_file":
                            fpath = t_args.get("path", "?")
                            short = _short(fpath)
                            replacements = t_args.get("replacements", [])
                            accumulated_context[f"✏️ {short}"] = f"MODIFIED ({len(replacements)} replacements): {fpath}"
                            accumulated_context.pop(f"📄 {short}", None)
                        elif t_name == "insert_at_line":
                            fpath = t_args.get("path", "?")
                            short = _short(fpath)
                            line = t_args.get("line", "?")
                            content = t_args.get("content", "")[:200]
                            accumulated_context[f"✏️ {short}"] = f"INSERT at line {line}: {fpath}\nCode: {content}..."
                            accumulated_context.pop(f"📄 {short}", None)
                        elif t_name == "delete":
                            fpath = t_args.get("path", "?")
                            short = _short(fpath)
                            accumulated_context[f"🗑️ {short}"] = f"DELETED: {fpath}"
                            accumulated_context.pop(f"📄 {short}", None)

                # Автозавершение: если ВСЕ инструменты в этой итерации успешны — подзадача выполнена
                # НО: read_file, grep, list_dir, extract_functions — это подготовительные инструменты,
                # после них нужно продолжать (модель должна использовать результат)
                read_only_tools = {"read_file", "grep", "list_dir", "tree", "find", "file_info", "extract_functions"}
                is_read_only = all(r["tool"] in read_only_tools for r in tool_results)

                all_success = all(
                    (r.get("result", {}).get("success", True) if isinstance(r.get("result"), dict) else True)
                    and "error" not in r
                    for r in tool_results
                )

                # Проверка: если единственное действие = delete, а цель подзадачи = создание — НЕ завершать
                only_destructive = all(r["tool"] in {"delete"} for r in tool_results)
                creation_words = {
                    "создать", "написать", "сгенерировать", "добавить",
                    "create", "write", "generate", "add",
                }
                title_lower = subtask.get("title", "").lower()
                goal_is_creation = any(w in title_lower for w in creation_words)

                if all_success and not is_read_only and not (only_destructive and goal_is_creation):
                    log.ok("agent", f"Subtask {task_idx} — auto-complete (all tools successful)")
                    if stream:
                        _safe_print("    \033[92m✓ Subtask completed\033[0m")
                    break

                if all_success and only_destructive and goal_is_creation:
                    log.warn("agent", f"Subtask {task_idx} — delete instead of creation, continuing")
                    # Продолжаем итерацию — модель должна создать файл после удаления

                if all_success and is_read_only:
                    # Результаты чтения уже в subtask_messages — модель продолжит
                    log.data("agent", "read results → model will continue")  # type: ignore[call-arg]
                    continue

                # Если были ошибки — добавляем подсказку в историю сообщений
                error_hints = []
                for tr in tool_results:
                    if isinstance(tr.get("result"), dict) and not tr["result"].get("success", True):
                        err_msg = tr["result"].get("error", "")
                        if "Текст не найден" in err_msg and tr["tool"] == "replace_in_file":
                            error_hints.append(
                                "Text to replace not found! First call read_file to see the EXACT file content.\n"
                                "Then copy old EXACTLY from content."
                            )
                if error_hints:
                    subtask_messages.append({
                        "role": "user",
                        "content": "\n".join(error_hints) + "\nFix the error. Call ONE tool.",
                    })

            # Сохраняем описательное резюме завершённой подзадачи
            if subtask_actions:
                # Берём последние 2 действия как самые важные
                last_acts = subtask_actions[-2:]
                short_acts = []
                for act in last_acts:
                    # Формат: [tool_name] args → result
                    if act.startswith("["):
                        bracket_end = act.find("]")
                        if bracket_end > 0:
                            short_acts.append(act[:min(len(act), 80)])
                if short_acts:
                    completed_summaries[task_idx] = " ".join(short_acts)
                else:
                    completed_summaries[task_idx] = f"{len(subtask_actions)} actions"
            else:
                completed_summaries[task_idx] = "done"

            # Записываем завершение подзадачи в контекст
            self.context.add_note(f"✅ [{task_idx}] {title} — {completed_summaries[task_idx]}")

            if stream:
                _safe_print()

        # ─── Итог ───
        summary_text = (
            f"Completed {len(subtasks)} subtasks, {len(all_actions)} actions:\n"
            + "\n".join(all_actions[-10:])
        )
        self.context.add_to_history("koan", summary_text[:1000])
        self.context.add_note(f"📊 Total: {len(subtasks)} subtasks, {len(all_actions)} actions")

        # Автоконтекст: выход из фокуса
        self.context.unfocus()
        # Сбрасываем папку проекта
        self.tools.set_project_dir(None)
        # Отмечаем проект как завершённый или обновлённый
        if registered_project_name:
            self.registry.mark_done(registered_project_name, actions_count=len(all_actions))
        elif is_modify and project_name:
            log.ok("registry", f"Project updated: {project_name}")

        # Автоперезагрузка плагинов после создания/модификации плагина
        if task_type == "plugin":
            reloaded = self.tools.reload_plugins()
            instr_count = self.tools.plugin_loader.instruction_count
            log.ok("plugins", f"Plugins reloaded: {reloaded} plugins, {instr_count} instructions")
            if stream:
                _safe_print(f"  \033[94m🔌 Reloaded: {reloaded} plugins, {instr_count} instructions\033[0m")
                new_plugins = self.tools.plugin_loader.list_plugins()
                if new_plugins:
                    for pn, pd in new_plugins.items():
                        _safe_print(f"    ✓ {pn}: {pd}")

        log.ok("agent", f"Task completed: {len(subtasks)} subtasks, {len(all_actions)} actions")
        log.separator()

        # Автоматическая рефлексия после завершения задачи
        try:
            self.tools.introspection.add_insight(
                f"Task completed: {query[:100]} → {len(subtasks)} subtasks, {len(all_actions)} actions",
                category="task_completion",
                importance="normal"
            )
        except Exception:
            pass  # Рефлексия не должна ломать основной поток

        if stream:
            _safe_print(f"\n  \033[92m✓ Task completed: {len(subtasks)} subtasks, {len(all_actions)} actions\033[0m\n")

        return summary_text

    def _think_between_subtasks(self, query: str, subtasks: List[Dict], task_idx: int,
                                 accumulated_context: Dict[str, str],
                                 completed_summaries: Dict[int, str],
                                 project_dir: Optional[str] = None) -> tuple:
        """
        Шаг размышления между подзадачами.
        LLM анализирует накопленный контекст и решает: выполнять или пропустить подзадачу.
        Может скорректировать описание подзадачи.

        Returns: (action, text) — action: "execute"/"skip", text: описание или причина
        """
        current = subtasks[task_idx - 1]
        description = current.get("description", current.get("title", ""))

        # Формируем краткий контекст (сокращённый для быстрого анализа)
        ctx_parts = []
        for key, val in accumulated_context.items():
            preview = val[:300] + "..." if len(val) > 300 else val
            ctx_parts.append(f"  {key}: {preview}")
        ctx_block = "\n".join(ctx_parts) if ctx_parts else "  (empty)"

        # Формируем статус плана
        plan_lines = []
        for i, st in enumerate(subtasks, 1):
            t = st.get("title", f"#{i}")
            if i < task_idx:
                extra = completed_summaries.get(i, "")
                plan_lines.append(f"  ✅ [{i}] {t} — {extra}")
            elif i == task_idx:
                plan_lines.append(f"  ▶  [{i}] {t}  ← NEXT")
            else:
                plan_lines.append(f"  ⬜ [{i}] {t}")

        project_info = f"Project: {project_dir}\n" if project_dir else ""

        prompt = (
            f"Task: {query}\n"
            f"{project_info}\n"
            f"What is already known:\n{ctx_block}\n\n"
            f"Plan:\n" + "\n".join(plan_lines) + "\n\n"
            f"Next step [{task_idx}]: {description}\n\n"
            f"Think: is this step still relevant? For example:\n"
            f"- If the step requires a file that doesn't exist (not visible in tree/list_dir) — skip or adjust\n"
            f"- If the information was already obtained in previous steps — skip\n"
            f"- If the action needs to be changed given the actual structure — adjust the description\n\n"
            f"Answer STRICTLY in ONE line in format:\n"
            f"execute: description of what to do (adjusted if necessary)\n"
            f"skip: reason for skipping\n"
        )

        log.action("agent", f"Thinking before subtask {task_idx}", "")
        response = self._call_ollama_silent(prompt, think=False)
        if not response:
            return ("execute", description)
        result = response.strip()
        first_line = result.split("\n")[0].strip()

        # Пробуем JSON-формат (если модель вернула JSON)
        try:
            m = re.search(r'\{[^}]+\}', result)
            if m:
                data = json.loads(m.group())
                action = data.get("action", "execute")
                if action == "skip":
                    reason = data.get("reason", data.get("description", ""))
                    log.ok("agent", f"Thinking → skip: {reason[:60]}")
                    return ("skip", reason)
                new_desc = data.get("description", description)
                log.ok("agent", f"Thinking → execute: {new_desc[:60]}")
                return ("execute", new_desc)
        except (json.JSONDecodeError, AttributeError):
            pass

        # Пробуем текстовый формат
        fl = first_line.lower()
        if fl.startswith("skip"):
            reason = first_line[4:].strip(": -—")
            log.ok("agent", f"Thinking → skip: {reason[:60]}")
            return ("skip", reason if reason else "LLM decided to skip")
        elif fl.startswith("execute"):
            new_desc = first_line[7:].strip(": -—")
            log.ok("agent", f"Thinking → execute: {(new_desc or description)[:60]}")
            return ("execute", new_desc if new_desc else description)
        # Bilingual: Russian variants
        elif fl.startswith("пропуст") or fl.startswith("пропуск"):
            reason = first_line.split(":", 1)[-1].strip() if ":" in first_line else first_line
            log.ok("agent", f"Thinking → skip: {reason[:60]}")
            return ("skip", reason)
        elif fl.startswith("выполн"):
            new_desc = first_line.split(":", 1)[-1].strip() if ":" in first_line else description
            log.ok("agent", f"Thinking → execute: {(new_desc or description)[:60]}")
            return ("execute", new_desc if new_desc else description)

        # По умолчанию — выполнять как есть
        log.ok("agent", "Thinking → execute (default)")
        return ("execute", description)

    def _build_subtask_status(self, subtasks: List[Dict], current_idx: int,
                               completed_summaries: Optional[Dict[int, str]] = None) -> str:
        """Построить блок статуса всех подзадач для инжекции в промпт."""
        lines = ["\n== TASK PLAN =="]
        for i, st in enumerate(subtasks, 1):
            title = st.get("title", f"Subtask {i}")
            if i < current_idx:
                extra = ""
                if completed_summaries and i in completed_summaries:
                    extra = f" — {completed_summaries[i]}"
                lines.append(f"✅ [{i}] {title}{extra}")
            elif i == current_idx:
                lines.append(f"▶  [{i}] {title}  ← CURRENT")
            else:
                lines.append(f"⬜ [{i}] {title}")
        lines.append(f"\nProgress: {current_idx - 1}/{len(subtasks)} completed")
        lines.append("== END OF PLAN ==\n")
        return "\n".join(lines)
