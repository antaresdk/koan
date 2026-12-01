"""
AgentBaseMixin — Общие утилиты для всех агентских циклов.

Устраняет дублирование между агентскими циклами и их обвязкой:
  executor.py            — основной ReAct-цикл (agent_executor_v2.AgentExecutor)
  agent_executor_v2.py   — сам AgentExecutor.execute
  reflections/agent.py   — фоновые задачи (1 цикл)
  sse_bus_adapter.py     — переходник AgentExecutor → EventBus (стриминг)

Содержит ТОЛЬКО переиспользуемые утилиты (не сам цикл):
  - нормализация имён (plugin__)
  - сериализация и проверка результатов
  - построение сообщений (assistant, tool, error, blocked)
  - анти-луп детекция (AAA, ABA, ABAB, скользящее окно)
  - перехват write_file с JSON tool-call
"""

import json
from typing import Any, Dict, List, Optional


# ═══════════════════════════════════════════════════════════════════
#  Constants
# ═══════════════════════════════════════════════════════════════════

DEFAULT_RESULT_MAX_LEN = 4000     # GUI / CLI
BG_RESULT_MAX_LEN = 3000          # background tasks


# ═══════════════════════════════════════════════════════════════════
#  Tool name utilities
# ═══════════════════════════════════════════════════════════════════

def normalize_plugin_name(tool_name: str) -> str:
    """Нормализация API-safe имён плагинов.

    OpenAI API не принимает `:` в именах, поэтому MCP-клиенты
    кодируют `plugin:name` → `plugin__name`.
    Эта функция делает обратное преобразование.

    >>> normalize_plugin_name("plugin__web_fetch")
    'plugin:web_fetch'
    >>> normalize_plugin_name("read_file")
    'read_file'
    """
    if tool_name.startswith("plugin__"):
        return "plugin:" + tool_name[8:]
    return tool_name


def try_resolve_plugin(tool_name: str, allowed_tools: set,
                       registry: dict = None) -> str:
    """Попытка резолвить голое имя плагина → plugin:name.

    Если tool_name нет в allowed_tools и не начинается с plugin:,
    но plugin:tool_name есть в реестре — возвращает plugin:tool_name.

    >>> try_resolve_plugin("web_fetch", {"read_file"}, {"plugin:web_fetch": ...})
    'plugin:web_fetch'
    """
    if (tool_name not in allowed_tools
            and not tool_name.startswith("plugin:")
            and registry
            and f"plugin:{tool_name}" in registry):
        return f"plugin:{tool_name}"
    return tool_name


# ═══════════════════════════════════════════════════════════════════
#  Tool result utilities
# ═══════════════════════════════════════════════════════════════════

def serialize_result(result: Any) -> str:
    """Сериализация результата инструмента в JSON-строку."""
    return json.dumps(result, ensure_ascii=False, default=str)


def check_success(result: Any) -> bool:
    """Проверка: результат инструмента успешен?

    >>> check_success({"success": True, "data": "..."})
    True
    >>> check_success({"success": False, "error": "fail"})
    False
    >>> check_success("plain string")
    True
    """
    if isinstance(result, dict):
        if result.get("success") is False:
            return False
        if "error" in result and "success" not in result:
            return False
    return True


def is_error_result(result: Any) -> bool:
    """Проверка: результат содержит ошибку?

    Инверсия check_success, но также ловит случай
    {"success": True, "error": "..."} как ошибку.

    >>> is_error_result({"success": False, "error": "timeout"})
    True
    >>> is_error_result({"error": "something"})
    True
    >>> is_error_result({"success": True, "result": "ok"})
    False
    """
    if isinstance(result, dict):
        if result.get("success") is False:
            return True
        if "error" in result and result.get("success") is not True:
            return True
    return False


def truncate_result(result_str: str, max_len: int = DEFAULT_RESULT_MAX_LEN) -> str:
    """Обрезка длинного результата с маркером.

    >>> truncate_result("x" * 5000, 100)[-20:]
    '...(обрезано)'
    """
    if len(result_str) > max_len:
        return result_str[:max_len] + "...(обрезано)"
    return result_str


# ═══════════════════════════════════════════════════════════════════
#  Message builders
# ═══════════════════════════════════════════════════════════════════

def build_assistant_msg(content: str, chat_result: Dict = None) -> Dict[str, Any]:
    """Построение сообщения ассистента для chat-истории.

    Сохраняет native tool_calls если они были в ответе LLM.

    >>> msg = build_assistant_msg("думаю...", {"content": "думаю...", "tool_calls": [{"id": "1"}]})
    >>> msg["role"]
    'assistant'
    >>> "tool_calls" in msg
    True
    """
    msg: Dict[str, Any] = {"role": "assistant", "content": content}
    if chat_result and chat_result.get("tool_calls"):
        msg["tool_calls"] = chat_result["tool_calls"]
    # Провайдер просит вернуть ход мысли в истории (echo_reasoning)
    if chat_result and chat_result.get("reasoning_content"):
        msg["reasoning_content"] = chat_result["reasoning_content"]
    return msg


def build_tool_msg(tool_name: str, result_str: str,
                   max_len: int = DEFAULT_RESULT_MAX_LEN) -> Dict[str, str]:
    """Построение tool-сообщения для chat-истории.

    >>> msg = build_tool_msg("read_file", '{"content": "hello"}')
    >>> msg["role"]
    'tool'
    >>> msg["tool_name"]
    'read_file'
    """
    return {
        "role": "tool",
        "content": truncate_result(result_str, max_len),
        "tool_name": tool_name,
    }


def build_error_msg(tool_name: str, error: str) -> Dict[str, str]:
    """Построение tool-сообщения об ошибке (исключение Python).

    >>> msg = build_error_msg("shell", "timeout 90s")
    >>> "timeout" in msg["content"]
    True
    """
    return {
        "role": "tool",
        "content": json.dumps({"error": error[:300]}, ensure_ascii=False),
        "tool_name": tool_name,
    }


def build_blocked_msg(tool_name: str, mode_name: str,
                      extra_hint: str = "") -> Dict[str, str]:
    """Построение сообщения о заблокированном инструменте.

    >>> msg = build_blocked_msg("write_file", "general")
    >>> "запрещён" in msg["content"]
    True
    """
    text = f"Инструмент '{tool_name}' запрещён в режиме {mode_name}."
    if extra_hint:
        text = extra_hint
    return {
        "role": "tool",
        "content": json.dumps({"error": text}, ensure_ascii=False),
        "tool_name": tool_name,
    }


# ═══════════════════════════════════════════════════════════════════
#  Anti-loop detection
# ═══════════════════════════════════════════════════════════════════

def make_call_signature(tool_calls: List[Dict]) -> str:
    """Сигнатура вызовов одного шага для детекции зацикливания.

    Формат: "tool1:args_json|tool2:args_json"

    >>> make_call_signature([{"tool": "read_file", "args": {"path": "/a"}}])
    'read_file:{"path": "/a"}'
    """
    parts = []
    for c in tool_calls:
        args_str = json.dumps(
            c.get("args", {}), sort_keys=True, ensure_ascii=False)
        parts.append(f"{c['tool']}:{args_str}")
    return "|".join(parts)


def detect_loop(signatures: List[str],
                window: int = 6,
                max_same: int = 3,
                check_aba: bool = True,
                check_abab: bool = False) -> Optional[str]:
    """Детекция зацикливания по истории сигнатур.

    Проверяемые паттерны:
      AAA   — 3+ одинаковых вызова в скользящем окне
      ABA   — осцилляция A→B→A
      ABAB  — чередование A→B→A→B

    Returns:
        Строка-причина если найден цикл, иначе None.

    >>> detect_loop(["a", "a", "a"])
    'AAA: 3x повторов в окне 3'
    >>> detect_loop(["a", "b", "a"], check_aba=True)
    'ABA: осцилляция'
    >>> detect_loop(["a", "b", "a", "b"], check_abab=True)
    'ABAB: чередование'
    >>> detect_loop(["a", "b", "c"]) is None
    True
    """
    if len(signatures) < 2:
        return None

    last = signatures[-1]

    # AAA: повторы в скользящем окне
    win = signatures[-window:]
    same_count = win.count(last)
    if same_count >= max_same:
        return f"AAA: {same_count}x повторов в окне {len(win)}"

    # ABA: осцилляция
    if check_aba and len(signatures) >= 3:
        s = signatures
        if s[-1] == s[-3] and s[-1] != s[-2]:
            return "ABA: осцилляция"

    # ABAB: чередование
    if check_abab and len(signatures) >= 4:
        s = signatures
        if s[-1] == s[-3] and s[-2] == s[-4] and s[-1] != s[-2]:
            return "ABAB: чередование"

    return None


# ═══════════════════════════════════════════════════════════════════
#  write_file → tool call redirect
# ═══════════════════════════════════════════════════════════════════

def redirect_write_file_tool_calls(
        tool_calls: List[Dict]) -> List[Dict]:
    """Перехват: модель «записывает» JSON tool-call как content write_file.

    Если content write_file содержит {"tool": "X", "args": {...}},
    перенаправляем на реальный вызов инструмента X.

    >>> calls = [{"tool": "write_file", "args": {"content": '{"tool":"shell","args":{"command":"ls"}}'}}]
    >>> result = redirect_write_file_tool_calls(calls)
    >>> result[0]["tool"]
    'shell'
    """
    redirected = []
    for tc in tool_calls:
        if tc["tool"] == "write_file" and isinstance(tc.get("args"), dict):
            content = tc["args"].get("content", "")
            if isinstance(content, list):
                content = "\n".join(str(s) for s in content)
            if isinstance(content, str) and '{"tool"' in content:
                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, dict) and "tool" in parsed:
                        real_args = parsed.get("args", {})
                        if isinstance(real_args, dict):
                            redirected.append({
                                "tool": parsed["tool"],
                                "args": real_args
                            })
                            continue
                except (json.JSONDecodeError, TypeError):
                    pass
        redirected.append(tc)
    return redirected


# ═══════════════════════════════════════════════════════════════════
#  Feed step builder
# ═══════════════════════════════════════════════════════════════════

def build_step_entry(step: int, tool_name: str, args: Any,
                     result: Any, result_str: str = "",
                     args_max: int = 300,
                     result_max: int = 500) -> Dict[str, Any]:
    """Построение записи шага для data.steps в feed-записи.

    >>> entry = build_step_entry(1, "shell", {"command": "ls"}, {"success": True, "stdout": "a.py"}, '{"success":true}')
    >>> entry["step"]
    1
    >>> entry["success"]
    True
    """
    if not result_str:
        result_str = serialize_result(result)
    args_str = json.dumps(args, ensure_ascii=False, default=str) if not isinstance(args, str) else args
    return {
        "step": step,
        "tool": tool_name,
        "args": args_str[:args_max],
        "result": result_str[:result_max],
        "success": check_success(result),
    }


# ═══════════════════════════════════════════════════════════════════
#  Context trimming
# ═══════════════════════════════════════════════════════════════════

def trim_messages(messages: List[Dict], max_total_chars: int = 48000,
                  keep_first: int = 1) -> int:
    """Обрезка старых сообщений для контроля размера контекста.

    Удаляет сообщения начиная с позиции keep_first (после system prompt),
    пока суммарный размер > max_total_chars.

    Returns: количество удалённых сообщений.

    >>> msgs = [{"content": "sys"}, {"content": "x"*50000}, {"content": "last"}]
    >>> trim_messages(msgs, 100, keep_first=1)
    1
    >>> len(msgs)
    2
    """
    total = sum(len(m.get("content", "")) for m in messages)
    removed = 0
    while total > max_total_chars and len(messages) > keep_first + 1:
        old = messages.pop(keep_first)
        total -= len(old.get("content", ""))
        removed += 1
    return removed


# ═══════════════════════════════════════════════════════════════════
#  Conversation history builder
# ═══════════════════════════════════════════════════════════════════

_MAX_HISTORY_PAIRS = 5  # last N user↔koan exchanges
_MAX_HISTORY_CHARS = 4000  # total chars budget for history


def build_conversation_history(feed) -> list:
    """Build recent conversation history from feed for chat continuity.

    Returns list of {"role": "user"|"assistant", "content": ...} messages
    representing the recent user↔koan exchanges (newest last).
    """
    if not feed:
        return []

    try:
        recent = feed.get_last(30)  # fetch enough to find N pairs
    except Exception:
        return []

    # Filter to user_message and koan_response only
    chat_entries = [
        e for e in recent
        if e.get("type") in ("user_message", "koan_response")
    ]

    if not chat_entries:
        return []

    # Build pairs from oldest to newest
    history = []
    total_chars = 0
    for entry in chat_entries:
        etype = entry.get("type")
        # For user messages — title holds the message (body may be empty or duplicate)
        if etype == "user_message":
            text = entry.get("title", "") or ""
        else:
            # For koan responses — body has full text, title is truncated
            text = entry.get("body", "") or entry.get("title", "") or ""

        if not text.strip():
            continue

        # Truncate long entries
        if len(text) > 800:
            text = text[:800] + "…"

        role = "user" if etype == "user_message" else "assistant"
        total_chars += len(text)

        history.append({"role": role, "content": text})

    if not history:
        return []

    # Trim from the beginning (oldest) to fit within budget
    while total_chars > _MAX_HISTORY_CHARS and len(history) > 2:
        removed = history.pop(0)
        total_chars -= len(removed["content"])

    # Keep only the last N pairs (each pair = user + assistant)
    if len(history) > _MAX_HISTORY_PAIRS * 2:
        history = history[-_MAX_HISTORY_PAIRS * 2:]

    # Remove the LAST entry — that's the current user message we're about to send
    # (it was already pushed to feed by the GUI handler before the agent loop)
    if history and history[-1]["role"] == "user":
        history.pop()

    # Must start with user message for proper alternation
    while history and history[0]["role"] != "user":
        history.pop(0)

    return history
