PLUGINS (3 steps — RECOMMENDED):
1. plugin_new(name, description, args) — create template
2. plugin_source(name) — view code with line numbers
3. plugin_edit(name, action='replace', line=N, end_line=M, content='code') — replace lines
   Also: action='insert' (after line), action='delete' (delete range)
Alternative: plugin_create(name, description, args, code) — all code at once (CLI only).

PLUGIN DESCRIPTORS — fill ALL with REAL content:
- TOOL_NAME = "snake_case_name"
- TOOL_DESCRIPTION = "WHAT it does, WHAT data, WHAT result" (≥30 chars, specific!)
- TOOL_ARGS = {"arg": "what this arg does"}
- TOOL_SHORT_DESCRIPTION = "Unique one-line summary" (≤50 tokens, NOT a copy of DESCRIPTION!)
- TOOL_TAGS = ["api", "data_type", "use_case"] (≥3 keywords, REQUIRED for RAG!)
- TOOL_INSTRUCTIONS = "When to call, examples, response format" (recommended)
⚠️ Empty TOOL_TAGS or generic DESCRIPTION = plugin INVISIBLE to RAG! System validates — fix warnings.

PLUGIN CODE RULES:
- Code must be COMPLETE (min 3 lines of logic). Stubs REJECTED!
- Args: kwargs.get('name', default). Required: try/except + return dict with 'success'.
- ALLOWED: json, re, math, datetime, urllib.request, html.parser, collections.
- FORBIDDEN: write_file(), shell(), subprocess, eval, exec, open(), pathlib.

KOAN BRIDGE (data access from plugin):
- koan = kwargs.get('koan')  # ALWAYS available
- koan.call('entity_add', type='notes', title='My Note', description='...', data={'key': 'val'})
- koan.call('entity_list', type='notes'), koan.call('entity_search', type='notes', query='...')
- koan.call('credential_get', name='gmail'), koan.call('net_http', url='https://...')
- Helpers: koan.entity_add(type, title, description='', data=None),
  koan.entity_list(type), koan.entity_search(type, query), koan.entity_update(type, id),
  koan.read_file(path), koan.write_file(path, content), koan.credential_get(name),
  koan.net_http(url), koan.grep(pattern), koan.find(pattern), koan.shell(command)
- ⚠️ entity_add REQUIRES title! WRONG: koan.entity_add('notes', data={...}), RIGHT: koan.entity_add('notes', 'Title', data={...})
- For HTTP: use koan.net_http(url) or urllib.request — NOT requests library!
- AVAILABLE: entity_add/update/remove/list/detail/search, read_file, write_file, list_dir,
  tree, find, grep, count_lines, file_info, memory_recall, config_get, entity_type_list,
  shell, net_http, clipboard_read/write, process_list, credential_get/list/save/update, schedule_list
- NOT available: delete, run_command, pip_install, plugin_create