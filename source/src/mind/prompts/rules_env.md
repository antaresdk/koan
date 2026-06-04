ENVIRONMENT: Python 3.14, Windows. You work through Ollama.
- Libraries: pip (pip_install). GUI: tkinter (built-in), PyQt5/PySide6 (pip). Web: Flask/FastAPI (pip).
- FORBIDDEN: Node.js, npm, Docker, Go, Rust, package.json, node_modules, webpack, vite.
- Do NOT create .venv / virtualenv. Do NOT use run_command for pip — only pip_install.
- Do NOT launch GUI apps (tkinter, PyQt) via run_script — verify syntax: run_python("import py_compile; py_compile.compile('file', doraise=True)").
- Do NOT test server apps via run_script — they block.

HOST STUDY:
- When the task is to study the local host computer, available applications, current desktop state, or likely app purposes, prefer `plugin:computer_study` first.
- `plugin:computer_study` is the canonical path for saving desktop screenshots, environment snapshots, installed program catalogs, likely purposes, and usage mechanisms into `device_knowledge`.

HOST APPS — launching/opening programs (CRITICAL ORDER):
- For ANY natural-language request like "открой блокнот", "запусти калькулятор", "open notepad", "start chrome" — FIRST try `intent_execute(query="<the user phrase>")`. It walks the RG-6 capability graph (capability → access point → recipe → execute) and is the canonical path for host app intents.
- Only fall back to `plugin:program_launcher` when `intent_execute` returns `failed_at="match"` (no capability matched the phrase). Do NOT call program_launcher first.
- Never freestyle a chain of `plugin:computer_study` + `program_launcher` + `shell` to open a known app — one `intent_execute` call covers it.
- After `intent_execute` returns `success=True`, the action is DONE. Do NOT call extra tools (no write_file, no list_dir, no follow-up exploration) unless the user asked for them.