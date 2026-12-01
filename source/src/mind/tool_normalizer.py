"""
Tool Normalizer — единственное место нормализации вызовов инструментов.

Все агентские циклы (executor.py, reflections/agent.py — через
mind.tools.call/_tools_manager.call) используют эти функции для приведения
tool_calls к каноническому виду:
  1. write_file redirect  — если content содержит JSON tool call
  2. Tool redirects       — screenshot → screen_look и т.д.
  3. Cloud API rename     — plugin__ → plugin:
  4. Fuzzy name resolve   — tool_list_dir → list_dir
  5. Arg reroute          — run_python(packages=...) → pip_install
  6. Filter unregistered  — убирает вызовы несуществующих инструментов
"""

import json

from logger import log

# ═══════════════════════════════════════════════════════════
#  Constants
# ═══════════════════════════════════════════════════════════

# Tool name redirects: старые имена (screenshot / screen_look / describe_image /
# device_screenshot) удалены — всё маршрутизируется в единый `look`.
TOOL_REDIRECTS: dict[str, str] = {}

# Argument-based reroutes: if tool X has arg Y → redirect to tool Z
TOOL_ARG_REROUTE = {
    ("run_python", "packages"):  "pip_install",
    ("run_python", "package"):   "pip_install",
    ("run_command", "packages"): "pip_install",
    ("shell", "packages"):       "pip_install",
    ("pip_install", "code"):     "run_python",
}


# ═══════════════════════════════════════════════════════════
#  Fuzzy name resolution
# ═══════════════════════════════════════════════════════════

_TOOL_NAME_PREFIXES = ("tool_", "tool:", "tool.", "tools:", "tools_", "tools.")


def strip_tool_name_prefixes(name: str) -> str:
    """Имя без обёрток, которые модель ставит перед инструментом.

    ``tool_x`` / ``tools.x`` / ``koan.x`` → ``x``. Это первая ступень
    :func:`resolve_tool_name`; её же читает гейт отправки цикла агента
    (``agent_executor_v2.forbidden_side_effect_reason``), чтобы сверять то имя,
    к которому диспетчер сведёт вызов, а не сырое (I17, T-2037).
    """
    bare = name
    for prefix in _TOOL_NAME_PREFIXES:
        if bare.startswith(prefix):
            bare = bare[len(prefix):]
            break

    # namespace.function → function
    if "." in bare:
        bare = bare.rsplit(".", 1)[-1]
    return bare


def resolve_tool_name(name: str, registry: dict) -> str | None:
    """Нормализация имени инструмента из нативных tool_calls.

    Модель может генерировать неточные имена:
      tool_list_dir → list_dir,  web_search → plugin:web_search,
      python → run_python,  tool:pip_install → pip_install, и т.д.
    """
    bare = strip_tool_name_prefixes(name)

    for candidate in (
        bare,
        f"plugin:{bare}",
        f"run_{bare}",
    ):
        if candidate in registry:
            return candidate

    matches = [k for k in registry if k.endswith(f"_{bare}") or k == f"plugin:{bare}"]
    if len(matches) == 1:
        return matches[0]

    if len(bare) >= 4:
        matches = [k for k in registry
                   if bare in k.replace("plugin:", "") and k != bare]
        if len(matches) == 1:
            return matches[0]

    return None


# ═══════════════════════════════════════════════════════════
#  Unified normalization pipeline
# ═══════════════════════════════════════════════════════════

def normalize_tool_calls(tool_calls: list, registry: dict,
                         *, log_prefix: str = "tools") -> list:
    """Единый пайплайн нормализации tool_calls.

    Принимает tool_calls в формате executor'а:
        [{"tool": "name", "args": {...}}, ...]

    Возвращает отфильтрованный список с нормализованными именами.

    Этапы:
        1. write_file redirect  (content содержит JSON tool call)
        2. Tool redirects       (screenshot → screen_look)
        3. Cloud API rename     (plugin__ → plugin:)
        4. Fuzzy name resolve   (tool_list_dir → list_dir)
        5. Arg reroute          (run_python(packages=...) → pip_install)
        6. Filter unregistered
    """
    # ── Phase 1: write_file redirect ──
    phase1 = []
    for tc in tool_calls:
        if tc["tool"] == "write_file" and isinstance(tc.get("args"), dict):
            content = tc["args"].get("content", "")
            if isinstance(content, list):
                content = "\n".join(str(s) for s in content)
            if isinstance(content, str) and '{"tool"' in content:
                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, dict) and "tool" in parsed:
                        real_tool = parsed["tool"]
                        real_args = parsed.get("args", {})
                        if isinstance(real_args, dict):
                            log.data(log_prefix, "normalize",
                                     f"write_file redirect → {real_tool}")
                            phase1.append({
                                "tool": real_tool, "args": real_args,
                            })
                            continue
                except (json.JSONDecodeError, TypeError):
                    pass
        phase1.append(tc)

    # ── Phase 2: Tool redirects ──
    for tc in phase1:
        redirected_name = TOOL_REDIRECTS.get(tc["tool"])
        if redirected_name and redirected_name in registry:
            log.data(log_prefix, "normalize",
                     f"tool redirect: {tc['tool']} → {redirected_name}")
            tc["tool"] = redirected_name

    # ── Phase 3: Cloud API rename (plugin__ → plugin:) ──
    for tc in phase1:
        name = tc["tool"]
        if name.startswith("plugin__"):
            tc["tool"] = name.replace("plugin__", "plugin:", 1)

    # ── Phase 4: Fuzzy name resolve ──
    for tc in phase1:
        name = tc["tool"]
        if name not in registry:
            resolved = resolve_tool_name(name, registry)
            if resolved:
                log.data(log_prefix, "normalize",
                         f"name resolve: {name} → {resolved}")
                tc["tool"] = resolved

    # ── Phase 5: Arg reroute ──
    for tc in phase1:
        args = tc.get("args", {})
        if isinstance(args, dict):
            for arg_name in list(args.keys()):
                reroute_key = (tc["tool"], arg_name)
                if reroute_key in TOOL_ARG_REROUTE:
                    new_tool = TOOL_ARG_REROUTE[reroute_key]
                    if new_tool in registry:
                        log.data(log_prefix, "normalize",
                                 f"arg reroute: {tc['tool']}({arg_name})"
                                 f" → {new_tool}")
                        tc["tool"] = new_tool
                    break

    # ── Phase 6: Filter unregistered ──
    result = [tc for tc in phase1 if tc["tool"] in registry]

    if len(result) < len(phase1):
        dropped = [tc["tool"] for tc in phase1 if tc["tool"] not in registry]
        if dropped:
            log.warn(log_prefix, f"unregistered tools dropped: {dropped}")

    return result


def normalize_native_tool_calls(native_tool_calls: list,
                                registry: dict,
                                *, log_prefix: str = "tools") -> list:
    """Конвертирует Ollama native format → unified format + нормализует.

    native_tool_calls из Ollama/OpenAI:
        [{"function": {"name": ..., "arguments": {...}}}]

    Возвращает:
        [{"tool": "name", "args": {...}}]  — нормализованный список.
    """
    # Convert to unified format
    unified = []
    for tc in native_tool_calls:
        fn = tc.get("function", {})
        name = fn.get("name", "")
        args = fn.get("arguments", {})
        if not name:
            continue
        # Clean up args: remove stray "tool" key, unwrap {"args": {...}}
        if isinstance(args, dict):
            args.pop("tool", None)
            if ("args" in args
                    and isinstance(args["args"], dict)
                    and len(args) == 1):
                args = args["args"]
        unified.append({"tool": name, "args": args})

    return normalize_tool_calls(unified, registry, log_prefix=log_prefix)
