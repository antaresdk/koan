"""
Koan Planner — Планировщик задач сознания.

Оценивает сложность задачи, разбивает на подзадачи.
Если подзадач > 10, создаёт файлы памяти.
"""

import json
from pathlib import Path
from typing import Dict, Any, List, Optional
from logger import log


class TaskPlanner:
    """Планировщик задач сознания Koan."""

    MAX_SUBTASKS = 10

    def __init__(self, consciousness, memory):
        self.mind = consciousness
        self.memory = memory

    def evaluate(self, task: str) -> Dict[str, Any]:
        """
        Этап 1: Оценка объёма и сложности задачи.
        Возвращает оценку перед началом работы.
        """
        log.action("planner", "Task estimation", task[:60])
        prompt = f"""Evaluate the task. Respond STRICTLY in JSON:

{{
  "complexity": "low|medium|high|extreme",
  "estimated_subtasks": <number>,
  "summary": "brief description of what needs to be done",
  "requires_memory": true/false,
  "skills_needed": ["skill1", "skill2"],
  "risks": ["risk1"]
}}

Task: {task}"""

        response = self.mind._call_ollama_silent(prompt, think=False)

        # Парсим JSON из ответа
        if response:
            try:
                # Ищем JSON в ответе (raw_decode — точнее чем regex)
                decoder = json.JSONDecoder()
                idx = response.find('{')
                if idx != -1:
                    result, _ = decoder.raw_decode(response, idx)
                    est = result.get('estimated_subtasks', '?')
                    log.ok("planner", f"Estimate: {result.get('complexity', '?')} | ~{est} subtasks")
                    return result
            except (json.JSONDecodeError, ValueError):
                pass

        # Fallback
        return {
            "complexity": "medium",
            "estimated_subtasks": 5,
            "summary": task,
            "requires_memory": False,
            "skills_needed": [],
            "risks": [],
            "raw_response": response
        }

    def decompose(
        self, task: str, project_dir: Optional[str] = None, build_dir: Optional[str] = None,
        modify_mode: bool = False, project_context: str = "", plugin_mode: bool = False,
    ) -> Dict[str, Any]:
        """
        Этап 1: Разбиение задачи на подзадачи.
        Если подзадач <= 10 — возвращает список.
        Если > 10 — сохраняет в память и возвращает план.
        """
        log.action("planner", "Task decomposition")

        # Блок с указанием папки проекта
        project_hint = ""
        if project_dir and modify_mode:
            project_name = Path(project_dir).name
            build_base = build_dir if build_dir else str(
                Path(project_dir).parent.parent.parent.parent / "build" / "projects"
            )
            build_project_dir = str(Path(build_base) / project_name)
            # Вставляем реальную структуру проекта если есть
            context_block = ""
            if project_context:
                context_block = (
                    f"\n== CURRENT PROJECT STRUCTURE ==\n"
                    f"{project_context}\n"
                    f"== END OF STRUCTURE ==\n"
                    f"\nStructure is already known! CRITICALLY IMPORTANT:\n"
                    f"- Do NOT add a tree/list_dir subtask!\n"
                    f"- Do NOT read files that are NOT in the structure!"
                    f" If a file is not in the tree — it does not exist!\n"
                    f"- Work ONLY with files from the structure above!\n"
                )
            else:
                context_block = "FIRST subtask — tree or read_file to see the current project files.\n"

            project_hint = (
                f"\n\n⚠️ THIS IS MODIFICATION OF AN EXISTING PROJECT!\n"
                f"Project already exists in: {project_dir}\n"
                f"Do NOT recreate the project! Do NOT call mkdir for the root folder!\n"
                f"{context_block}"
                f"\n🔴 REQUIRED PLAN STRUCTURE FOR MODIFY:\n"
                f"1. read_file — read the file that needs to be changed (ALWAYS the first subtask!)\n"
                f"2. replace_in_file — replace a specific code fragment (old → new)\n"
                f"   OR multi_replace_in_file — multiple replacements at once\n"
                f"   OR delete → write_file — if the file needs to be completely rewritten\n"
                f"3. (optional) Syntax check: run_python → py_compile.compile(...)\n"
                f"4. (optional) Rebuild if dependencies changed\n"
                f"\n❌ FORBIDDEN in modify plan:\n"
                f"- pip_install WITHOUT read_file and replace_in_file!"
                f" Installing a package is USELESS without changing code!\n"
                f"- Plan with only 1 subtask! Minimum 2: read_file + replace_in_file.\n"
                f"- Subtasks without specifying WHICH file to read/modify!\n"
                f"Do NOT add subtask 'Run application' / 'Testing' / 'Run in debug mode'! GUI/servers WILL HANG!\n"
                f"For verification use ONLY: run_python → import py_compile; py_compile.compile(...)\n"
                f"Rebuild via PyInstaller — ONLY if dependencies or file structure changed.\n"
                f"Rebuild command: shell → cd {project_dir} && pyinstaller -y --onedir"
                f" --distpath {build_base}"
                f" --workpath {build_base}/_temp/{project_name}"
                f" --specpath {build_base}/_temp/{project_name}"
                f" --name {project_name} main.py\n"
            )
        elif project_dir and plugin_mode:
            project_hint = (
                f"\n\n🔌 CREATING PLUGIN (EXTERNAL TOOL) for Koan:\n"
                f"Plugins folder: {project_dir}/\n"
                f"Create a .py plugin file + .md instruction file with the SAME name.\n"
                f"File name = plugin name (snake_case, no spaces). Do NOT start with _!\n\n"
                f"REQUIRED PLUGIN FORMAT (.py):\n"
                f"  TOOL_NAME = \'...\'           # unique name\n"
                f"  TOOL_DESCRIPTION = \'...\'     # description\n"
                f"  TOOL_ARGS = {{\'arg\': \'desc\'}} # arguments\n"
                f"  def run(**kwargs) -> dict:    # main function\n\n"
                f"INSTRUCTION (.md) — describes WHEN and HOW to use the plugin (markdown).\n\n"
                f"PLAN for plugin (3-4 subtasks):\n"
                f"1. (optional) pip_install if external packages are needed\n"
                f"2. write_file — create .py plugin file with FULL code\n"
                f"3. write_file — create .md instruction with usage description\n"
                f"4. (optional) run_python — syntax check: py_compile.compile(...)\n"
                f"\nNOT needed: mkdir, PyInstaller, build, run, testing.\n"
                f"Plugin and instruction are picked up AUTOMATICALLY after creation.\n"
            )
        elif project_dir:
            project_name = Path(project_dir).name
            # build_dir передаётся из ToolsManager напрямую
            build_base = build_dir if build_dir else str(
                Path(project_dir).parent.parent.parent.parent / "build" / "projects"
            )
            build_project_dir = str(Path(build_base) / project_name)
            project_hint = (
                f"\n\nIMPORTANT! All project source files are created ONLY in folder: {project_dir}\n"
                f"First subtask MUST start with creating this folder.\n"
                f"All paths in subtask descriptions must start with {project_dir}/\n"
                f"Do NOT create .venv/virtualenv inside the project! Do NOT create duplicate files!\n"
                f"Do NOT add subtask 'Test application' for GUI/server projects — they will hang!\n"
                f"Instead of testing add subtask 'Syntax check'"
                f" — run_python: import py_compile; py_compile.compile(...)\n"
                f"Do NOT delete project files before build! main.py MUST exist for PyInstaller.\n"
                f"pip_install: packages argument — ALWAYS a LIST: [\"package\"]. NOT a string!\n"
                f"tkinter — BUILT-IN Python library, it does NOT need to be installed via pip_install!\n"
                f"Write ALL application code IN ONE subtask (single write_file, content — ARRAY OF STRINGS)."
                f" Do NOT split file creation into multiple subtasks!\n"
                f"Last subtask — BUILD project via PyInstaller to folder: {build_project_dir}/\n"
                f"Build command: shell → cd {project_dir} && pyinstaller -y --onedir"
                f" --distpath {build_base}"
                f" --workpath {build_base}/_temp/{project_name}"
                f" --specpath {build_base}/_temp/{project_name}"
                f" --name {project_name} main.py\n"
                f"After build delete temp files: shell → rmdir /s /q {build_base}/_temp/{project_name}\n"
            )

        # Добавляем информацию о плагинах если есть
        _plugins_hint = ""
        if hasattr(self.mind, 'tools') and self.mind.tools.plugin_loader.count > 0:
            plugin_list = ", ".join(self.mind.tools.plugin_loader.names)
            _plugins_hint = f"\nExisting plugins: {plugin_list}\n"
            # Для plugin_mode — расширенная информация чтобы не создавать дубликаты
            if plugin_mode:
                detailed_parts = ["\n⚠️ EXISTING PLUGINS (do NOT create duplicates!):"]
                for info in self.mind.tools.plugin_loader.get_all_info():
                    if info:
                        args_str = ", ".join(f"{k}: {v}" for k, v in info.get("args", {}).items())
                        detailed_parts.append(
                            f"  - {info['name']}: {info['description']}"
                            + (f" (args: {args_str})" if args_str else "")
                            + (" [+instruction]" if info.get("has_instruction") else "")
                        )
                detailed_parts.append("If new plugin duplicates functionality of an existing one — do NOT create it!\n")
                _plugins_hint = "\n".join(detailed_parts)

        prompt = f"""Break down the task into ATOMIC subtasks.
Each subtask = EXACTLY ONE action (one tool call).

AVAILABLE TOOLS:
- mkdir — create folder
- write_file — create file (content — ARRAY OF STRINGS ["line1","line2"]). Overwrites if exists.
- read_file — read file (returns plain text)
- replace_in_file — replace text in file (old → new, FIRST occurrence)
- multi_replace_in_file — multiple replacements in file at once
- insert_at_line — insert text before line N (content — string or array of strings)
- delete — delete file/folder
- pip_install — install pip packages
- shell — execute shell command
- run_python — execute Python code
- grep — search text in files

RULES:
- Each subtask is ONE specific action.
- In subtask description you MUST specify WHICH TOOL to use.
- Subtask "Write file" must contain FULL description of what should be in the file \
(which classes, methods, functionality).
- Do NOT combine multiple actions into one subtask!

PROHIBITIONS IN PLAN:
- NEVER add subtask "Run application" / "Run in debug mode" / "Testing"! GUI/server applications WILL HANG on launch!
- Instead of running use run_python: import py_compile; py_compile.compile(...) for syntax check.
- Do NOT read files that are not in the project structure! If file is not listed in the tree \
— it doesn't exist, don't try to read it.
- Do NOT invent files (requirements.txt, config.json, setup.py) if they are not in the structure!

WORKING WITH EXISTING FILES:
- If you need to MODIFY an existing file — that's TWO subtasks:
  1. read_file (read the file)
  2. replace_in_file or multi_replace_in_file (replace text)
- If you need to ADD code to a file — use insert_at_line (one subtask).
- NEVER use write_file to modify an existing file!
- For full rewrite: delete + write_file (two subtasks).

CONTEXT: You are working in Python 3.14 on Windows.
Use ONLY Python and pip libraries. Do NOT use Node.js, npm, Go, Rust, Docker.
For GUI: tkinter, PyQt5 or PySide6. For web: Flask or FastAPI. For WebSocket: websockets.
{project_hint}
Respond STRICTLY in JSON:
{{
  "subtasks": [
    {{
      "id": 1,
      "title": "short name",
      "description": "what exactly to do, WHICH TOOL to use, exact file path",
      "tool": "mkdir|write_file|read_file|replace_in_file|multi_replace_in_file\
|insert_at_line|delete|pip_install|shell|run_python|grep",
      "depends_on": [],
      "estimated_effort": "low"
    }}
  ]
}}

Task: {task}"""

        response = self.mind._call_ollama_silent(prompt, think=False)

        # Парсим
        subtasks = []
        if response:
            try:
                decoder = json.JSONDecoder()
                idx = response.find('{')
                if idx != -1:
                    data, _ = decoder.raw_decode(response, idx)
                    subtasks = data.get("subtasks", [])
            except (json.JSONDecodeError, ValueError):
                subtasks = [{"id": 1, "title": task, "description": task,
                              "depends_on": [], "estimated_effort": "medium"}]

        # Решаем: подзадачи или память
        if len(subtasks) <= self.MAX_SUBTASKS:
            log.ok("planner", f"Direct execution: {len(subtasks)} subtasks")
            return {
                "mode": "subtasks",
                "count": len(subtasks),
                "subtasks": subtasks
            }
        else:
            # Слишком много — сохраняем в память
            log.warn("planner", f"Too many subtasks ({len(subtasks)}), saving to memory")
            memory_id = self.memory.create_task_memory(task, {}, subtasks)
            return {
                "mode": "memory",
                "count": len(subtasks),
                "memory_id": memory_id,
                "message": f"Complex task ({len(subtasks)} subtasks). Memory file created: {memory_id}"
            }

    def review_subtasks(self, task: str, subtasks: List[Dict], project_dir: Optional[str] = None) -> Dict[str, Any]:
        """
        Этап 2: Ревью плана — AI оценивает подзадачи и может скорректировать.
        Возвращает оценку + (возможно скорректированный) список подзадач.
        """
        log.action("planner", "Plan review")

        subtasks_text = "\n".join(
            f"  [{s.get('id', i)}] {s.get('title', '?')}: {s.get('description', '')}"
            for i, s in enumerate(subtasks, 1)
        )

        project_hint = ""
        if project_dir:
            project_hint = f"\nAll project files are created ONLY in: {project_dir}/\n"

        prompt = f"""Evaluate the task execution plan. Check:
1. Are all steps logical and in correct order?
2. Are there any unnecessary or missing steps?
3. Are subtask descriptions specific enough?
4. NEVER ADD subtasks 'Testing' / 'Run' / 'Verify functionality' for GUI (tkinter, PyQt) \
or server (Flask, WebSocket) applications — they will hang forever!
5. For code verification use ONLY subtask 'Syntax check' via py_compile.
6. If the plan already has a GUI/server testing subtask — REMOVE it.
{project_hint}
If the plan is good — return it as is with approved: true.
If changes are needed — fix and return with approved: false.

Respond STRICTLY in JSON:
{{
  "assessment": "brief plan assessment",
  "complexity": "low|medium|high",
  "approved": true,
  "subtasks": [
    {{
      "id": 1,
      "title": "name",
      "description": "what exactly to do",
      "depends_on": [],
      "estimated_effort": "low|medium|high"
    }}
  ]
}}

Task: {task}

Current plan:
{subtasks_text}"""

        response = self.mind._call_ollama_silent(prompt, think=False)

        if response:
            try:
                decoder = json.JSONDecoder()
                idx = response.find('{')
                if idx != -1:
                    result, _ = decoder.raw_decode(response, idx)
                    approved = result.get("approved", True)
                    reviewed_subtasks = result.get("subtasks", subtasks)
                    assessment = result.get("assessment", "")
                    complexity = result.get("complexity", "medium")

                    status = "approved" if approved else "adjusted"
                    log.ok("planner", f"Review: plan {status} | {complexity} | {len(reviewed_subtasks)} subtasks")

                    return {
                        "approved": approved,
                        "assessment": assessment,
                        "complexity": complexity,
                        "subtasks": reviewed_subtasks
                    }
            except (json.JSONDecodeError, ValueError):
                pass

        # Fallback — оставляем план как есть
        log.warn("planner", "Failed to parse review, plan unchanged")
        return {
            "approved": True,
            "assessment": "Failed to evaluate",
            "complexity": "medium",
            "subtasks": subtasks
        }

    def plan(self, task: str, stream: bool = True) -> Dict[str, Any]:
        """
        Полный цикл планирования:
        1. Оценить задачу
        2. Разбить на подзадачи или создать память
        """
        if stream:
            print("  \033[93m[1/3] Decomposing into subtasks...\033[0m")

        result = self.decompose(task)

        if stream:
            if result["mode"] == "subtasks":
                for st in result["subtasks"]:
                    effort = st.get("estimated_effort", "?")
                    effort_icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(effort, "⚪")
                    print(f"    {effort_icon} [{st.get('id', '?')}] {st.get('title', '?')}")
            else:
                print(f"    Mode: \033[95mmemory\033[0m ({result['count']} subtasks)")
                print(f"    File: {result.get('memory_id', '?')}")
            print()

        if result["mode"] == "subtasks":
            if stream:
                print("  \033[93m[2/3] Reviewing plan...\033[0m")

            review = self.review_subtasks(task, result["subtasks"])
            result["subtasks"] = review["subtasks"]
            result["count"] = len(review["subtasks"])
            result["review"] = review

            if stream:
                complexity = review.get("complexity", "?")
                colors = {"low": "92", "medium": "93", "high": "91", "extreme": "95"}
                color = colors.get(complexity, "0")
                approved = review.get("approved", True)
                status = "✓ Approved" if approved else "⚡ Adjusted"
                print(f"    Complexity: \033[{color}m{complexity}\033[0m")
                print(f"    {status}: {review.get('assessment', '')}")
                if not approved:
                    print("    Updated plan:")
                    for st in review["subtasks"]:
                        effort = st.get("estimated_effort", "?")
                        icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(effort, "⚪")
                        print(f"      {icon} [{st.get('id', '?')}] {st.get('title', '?')}")
                print()

        return result

    def execute_plan(self, plan: Dict[str, Any], stream: bool = True) -> List[Dict[str, Any]]:
        """
        Выполнить план — последовательно по подзадачам.
        """
        log.action("planner", "Executing plan", f"mode: {plan['mode']}")
        results = []

        if plan["mode"] == "memory":
            # Загрузить из памяти
            memory_data = self.memory.load(plan["memory_id"])
            subtasks = memory_data.get("subtasks", [])
        else:
            subtasks = plan.get("subtasks", [])

        total = len(subtasks)

        for i, subtask in enumerate(subtasks, 1):
            title = subtask.get("title", f"Subtask {i}")
            description = subtask.get("description", title)

            if stream:
                print(f"  \033[96m[{i}/{total}] {title}\033[0m")

            # Исполнение подзадачи вынесено в единый pipeline
            # (priority_queue → executor.py → AgentExecutor). Планировщик
            # теперь только строит план; запуск подзадач делает вызывающий
            # код через priority_queue.
            response = f"[plan-only] {description}"

            result = {
                "subtask_id": subtask.get("id", i),
                "title": title,
                "status": "done",
                "response": response
            }
            results.append(result)

            # Обновляем память если используется
            if plan["mode"] == "memory":
                self.memory.update_progress(plan["memory_id"], subtask.get("id", i), "done")

        return results
