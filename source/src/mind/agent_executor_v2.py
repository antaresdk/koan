"""
Agent Executor — Этап F3: Unified ReAct multi-step loop.

Replaces ~600-line agent loop patterns in reflections/agent.py and
agent_service.py with a single configurable ReAct executor.

Core pattern: LLM → parse tool_calls → execute → append results → LLM

The executor is:
    - LLM-agnostic: takes a callable for LLM calls
    - Tool-agnostic: takes a callable for tool execution
    - Output-agnostic: uses callbacks for SSE/console/null
    - Context-agnostic: uses pluggable trim strategy

Leverages existing utilities from agent_base.py:
    - detect_loop / make_call_signature (anti-loop)
    - trim_messages (context management)
    - build_assistant_msg / build_tool_msg (message formatting)
    - serialize_result / truncate_result (result formatting)

Usage:
    from agent_executor import AgentExecutor, AgentConfig, AgentResult

    config = AgentConfig(max_steps=20, wall_timeout=600)
    executor = AgentExecutor(
        llm_fn=lambda msgs, tools: provider.chat(msgs, tools=tools),
        tool_fn=lambda name, args: tools_manager.call(name, **args),
        config=config,
    )
    result = executor.execute(
        messages=[system_msg, user_msg],
        tools=tool_schemas,
        interrupt_fn=lambda: interrupted,
        on_tool_call=lambda name, args: sse.event({"tool_call": name}),
    )
"""
from __future__ import annotations

import concurrent.futures
import inspect
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


# ═══════════════════════════════════════════════════════════════════════
#  Import shared utilities from agent_base (with fallbacks)
# ═══════════════════════════════════════════════════════════════════════

try:
    from agent_base import (
        make_call_signature,
        detect_loop,
        trim_messages,
        build_assistant_msg,
        build_tool_msg,
        build_error_msg,
        serialize_result,
        truncate_result,
        check_success,
    )
except ImportError:
    # Minimal fallbacks for standalone testing
    import json as _json

    def make_call_signature(tool_calls):  # type: ignore[misc]
        parts = []
        for c in tool_calls:
            args_str = _json.dumps(
                c.get("args", {}), sort_keys=True, ensure_ascii=False)
            parts.append(f"{c['tool']}:{args_str}")
        return "|".join(parts)

    def detect_loop(signatures, window=6, max_same=3,  # type: ignore[misc]
                    check_aba=True, check_abab=False):
        if len(signatures) < 2:
            return None
        last = signatures[-1]
        win = signatures[-window:]
        same_count = win.count(last)
        if same_count >= max_same:
            return f"AAA: {same_count}x repeats in window {len(win)}"
        if check_aba and len(signatures) >= 3:
            s = signatures
            if s[-1] == s[-3] and s[-1] != s[-2]:
                return "ABA: oscillation"
        if check_abab and len(signatures) >= 4:
            s = signatures
            if s[-1] == s[-3] and s[-2] == s[-4] and s[-1] != s[-2]:
                return "ABAB: alternation"
        return None

    def trim_messages(messages, max_total_chars=48000, keep_first=1):  # type: ignore[misc]
        total = sum(len(m.get("content", "")) for m in messages)
        removed = 0
        while total > max_total_chars and len(messages) > keep_first + 1:
            old = messages.pop(keep_first)
            total -= len(old.get("content", ""))
            removed += 1
        return removed

    def build_assistant_msg(content, chat_result=None):  # type: ignore[misc]
        return {"role": "assistant", "content": content}

    def build_tool_msg(tool_name, result_str, **kwargs):  # type: ignore[misc]
        return {"role": "tool", "content": f"[{tool_name}]: {result_str}"}

    def build_error_msg(tool_name, error):  # type: ignore[misc]
        return {"role": "tool", "content": f"[{tool_name}] ERROR: {error}"}

    def serialize_result(result):  # type: ignore[misc]
        if isinstance(result, str):
            return result
        try:
            return _json.dumps(result, ensure_ascii=False, default=str)
        except Exception:
            return str(result)

    def truncate_result(result_str, max_len=4000):  # type: ignore[misc]
        if len(result_str) <= max_len:
            return result_str
        return result_str[:max_len] + "... (truncated)"

    def check_success(result):  # type: ignore[misc]
        if isinstance(result, dict):
            return result.get("success", True)
        return True


# ═══════════════════════════════════════════════════════════════════════
#  Configuration
# ═══════════════════════════════════════════════════════════════════════

@dataclass(frozen=True, slots=True)
class AgentConfig:
    """Configuration for an AgentExecutor run.

    Attributes:
        max_steps:           Maximum ReAct iterations.
        max_tool_calls_per_step: Max tools executed per LLM response.
        tool_timeout:        Seconds per tool call (0 = no timeout).
        wall_timeout:        Total execution wall-clock limit (0 = no limit).
        max_consecutive_errors: Errors before aborting.
        context_max_chars:   Max total chars before context trimming.
        context_keep_first:  Messages to preserve at start (system prompt).
        result_max_len:      Max chars per tool result in messages.
        loop_window:         Signature window for loop detection.
        loop_max_same:       Same-signature count to trigger loop detection.
        loop_check_aba:      Enable ABA oscillation detection.
        loop_check_abab:     Enable ABAB alternation detection.
        step_warning_at:     Steps remaining to inject warning hint.
    """
    max_steps: int = 20
    max_tool_calls_per_step: int = 3
    tool_timeout: float = 0
    wall_timeout: float = 0
    max_consecutive_errors: int = 4
    context_max_chars: int = 48000
    context_keep_first: int = 1
    result_max_len: int = 4000
    loop_window: int = 6
    loop_max_same: int = 3
    loop_check_aba: bool = True
    loop_check_abab: bool = False
    step_warning_at: int = 3


# ═══════════════════════════════════════════════════════════════════════
#  Result
# ═══════════════════════════════════════════════════════════════════════

@dataclass
class AgentResult:
    """Result of an agent execution.

    Attributes:
        ok:             True if completed without fatal error.
        response:       Final text response from LLM.
        steps:          Number of ReAct iterations completed.
        tools_used:     List of tool names invoked (with duplicates).
        tool_results:   List of per-step result summaries.
        error:          Error message (if not ok).
        cancelled:      True if interrupted/timed out.
        loop_detected:  True if anti-loop triggered.
        max_steps_hit:  True if max_steps reached.
        elapsed:        Wall-clock seconds.
        data:           Arbitrary metadata.
        context_meta:   LLM context composition metadata (model, tokens, prompt sizes).
        pause_for_subtask: True if task should be paused (missing tool → subtask created).
        subtask_id:     ID of the auto-created subtask (when pause_for_subtask is True).
    """
    ok: bool = True
    response: str = ""
    steps: int = 0
    tools_used: List[str] = field(default_factory=list)
    tool_results: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""
    cancelled: bool = False
    loop_detected: bool = False
    max_steps_hit: bool = False
    elapsed: float = 0.0
    data: Dict[str, Any] = field(default_factory=dict)
    context_meta: Dict[str, Any] = field(default_factory=dict)
    pause_for_subtask: bool = False
    subtask_id: int = 0
    used_world_fact_ids: List[int] = field(default_factory=list)


# ═══════════════════════════════════════════════════════════════════════
#  Tool Call Parser
# ═══════════════════════════════════════════════════════════════════════

def parse_tool_calls(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract normalized tool calls from an LLM response message.

    Handles both Ollama native format and OpenAI format.
    Falls back to extracting {"tool": ..., "args": {...}} blocks from
    message content when no native tool_calls are present (e.g. vision
    models like qwen2.5vl that emit tool calls as JSON inside text).

    Returns:
        List of {"tool": name, "args": dict} entries.
    """
    import json as _json
    calls = []

    # Ollama native: message.tool_calls
    raw = message.get("tool_calls", [])
    for tc in raw:
        fn = tc.get("function", tc)
        name = fn.get("name", "")
        args = fn.get("arguments", {})
        if name:
            if isinstance(args, str):
                try:
                    args = _json.loads(args)
                except (_json.JSONDecodeError, ValueError):
                    args = {"raw": args}
            calls.append({"tool": name, "args": args})

    if calls:
        return calls

    # Fallback: parse embedded JSON tool calls from text content.
    # Some models (qwen2.5vl, deepseek-r1, etc.) don't emit native
    # tool_calls — they wrap the call in ```json {"tool": ..., "args": ...} ```.
    content = message.get("content", "") or ""
    if '"tool"' not in content:
        return calls

    decoder = _json.JSONDecoder()
    search_start = 0
    # Match both {"tool" and {"tool"  with whitespace variants
    while True:
        idx = content.find('{"tool"', search_start)
        if idx == -1:
            idx = content.find('{ "tool"', search_start)
            if idx == -1:
                break
        try:
            parsed, end_idx = decoder.raw_decode(content, idx)
            if isinstance(parsed, dict) and "tool" in parsed:
                name = parsed.get("tool", "")
                args = parsed.get("args", {})
                if name and isinstance(args, dict):
                    calls.append({"tool": name, "args": args})
            search_start = end_idx
        except (_json.JSONDecodeError, ValueError):
            search_start = idx + 1

    return calls


_PLAN_BLOCK_RE = re.compile(r"<plan>(.*?)</plan>", re.IGNORECASE | re.DOTALL)

_FORBIDDEN_AGENT_DIRECT_SIDE_EFFECT_TOOLS = frozenset({"channel_send"})


def extract_plan_steps(content: str) -> tuple[str, List[str]]:
    """Extract plan text and normalized steps from a <plan> block."""
    if not content:
        return "", []

    match = _PLAN_BLOCK_RE.search(content)
    if not match:
        return "", []

    plan_text = match.group(1).strip()
    if not plan_text:
        return "", []

    numbered_steps = [
        step.strip()
        for step in re.findall(
            r"\d+\.\s*(.*?)(?=(?:\s+\d+\.|$))",
            plan_text,
            re.DOTALL,
        )
        if step.strip()
    ]
    if numbered_steps:
        return plan_text, numbered_steps

    fallback_steps = []
    for raw_line in plan_text.splitlines():
        line = raw_line.strip().lstrip("-* ").strip()
        if line:
            fallback_steps.append(line)
    return plan_text, fallback_steps


def _accepts_kwarg(fn: Callable, name: str) -> bool:
    """Return True if *fn* accepts a keyword argument ``name``.

    Used to probe whether ``llm_fn`` supports streaming via ``on_token``
    without forcing every caller to advertise it.  Any function with
    **kwargs is also considered to accept the name.
    """
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == name:
            return True
    return False


# ═══════════════════════════════════════════════════════════════════════
#  AgentExecutor
# ═══════════════════════════════════════════════════════════════════════

class AgentExecutor:
    """Unified ReAct multi-step agent loop.

    Processes a conversation through repeated LLM → tool → LLM cycles
    until the LLM produces a response without tool calls (natural stop),
    max_steps is reached, or an interrupt/error occurs.

    The executor is decoupled from specific LLM providers, tool managers,
    and output channels — all interaction happens through callables and
    callbacks.
    """

    __slots__ = ("_llm_fn", "_tool_fn", "_config", "_llm_supports_streaming",
                 "_unified_executor", "_contour", "_task_model")

    def __init__(
        self,
        *,
        llm_fn: Callable[[List[Dict], Optional[List]], Dict[str, Any]],
        tool_fn: Callable[[str, Dict], Any],
        config: Optional[AgentConfig] = None,
        unified_executor: Optional[Any] = None,
        contour: str = "",
        task_model: str = "",
    ):
        """
        Args:
            llm_fn:  Callable(messages, tools) → LLM response dict.
                     Response must have "message" key with "content"
                     and optionally "tool_calls".
            tool_fn: Callable(tool_name, args_dict) → result.
                     Result can be dict, str, or any serializable type.
            config:  AgentConfig, or None for defaults.
            unified_executor:
                     Optional ``UnifiedExecutor`` (or compatible) — when
                     provided, every LLM call is dispatched through
                     ``run_in_contour(contour, worker, task_model=...)``
                     so cross-contour scheduling and same-model
                     serialization (ModelGate) take effect.  When ``None``
                     (default) the LLM is called directly — preserves
                     legacy behaviour.
            contour: Default contour to use with ``unified_executor``
                     ("conscious" | "subconscious"). Empty string falls
                     back to "conscious" (safe default for user-visible
                     work).  Ignored when ``unified_executor`` is None.
            task_model: Optional model pin forwarded to
                     ``run_in_contour(task_model=...)``.
        """
        self._llm_fn = llm_fn
        self._tool_fn = tool_fn
        self._config = config or AgentConfig()
        # Detect whether llm_fn accepts an `on_token` streaming callback.
        # This is done once at construction to avoid per-call overhead.
        self._llm_supports_streaming = _accepts_kwarg(llm_fn, "on_token")
        self._unified_executor = unified_executor
        self._contour = contour or "conscious"
        self._task_model = task_model

    @property
    def config(self) -> AgentConfig:
        return self._config

    def _dispatch_llm(self, worker: Callable[[], Any], *, step: int) -> Any:
        """Call ``worker`` either directly or through ``run_in_contour``.

        When a ``UnifiedExecutor`` was provided to the constructor, every
        LLM step is scheduled through ``run_in_contour(contour, worker,
        task_model=..., label=...)`` so cross-contour scheduling and
        same-model serialization (ModelGate) take effect.  Otherwise we
        invoke ``worker()`` directly — keeps existing call-sites that
        do not yet wire an executor working unchanged.
        """
        ex = self._unified_executor
        if ex is None:
            return worker()
        run = getattr(ex, "run_in_contour", None)
        if not callable(run):
            return worker()
        return run(
            self._contour, worker,
            task_model=self._task_model,
            label=f"agent_executor_v2.step{step}",
        )

    def execute(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[Dict]] = None,
        max_steps: Optional[int] = None,
        interrupt_fn: Optional[Callable[[], bool]] = None,
        heartbeat_fn: Optional[Callable[[], None]] = None,
        on_step: Optional[Callable[[int, str], None]] = None,
        on_tool_call: Optional[Callable[[str, Dict], None]] = None,
        on_tool_result: Optional[Callable[[str, Any, bool], None]] = None,
        on_content: Optional[Callable[[str], None]] = None,
        allowed_tools: Optional[set] = None,
        on_before_llm: Optional[Callable[
            [int, List[Dict], Optional[List]], Optional[List]
        ]] = None,
        on_no_tool_calls: Optional[Callable[
            [int, str, List[Dict]], Optional[str]
        ]] = None,
        on_token: Optional[Callable[[str], None]] = None,
    ) -> AgentResult:
        """Execute the ReAct agent loop.

        Args:
            messages:       Initial conversation (system + user messages).
                            Modified in-place (tool results appended).
            tools:          Tool schemas for the LLM.
            max_steps:      Optional per-call override for the configured
                            step budget. Uses the executor default when
                            omitted or non-positive.
            interrupt_fn:   Returns True to abort execution.
            heartbeat_fn:   Called each step for liveness.
            on_step:        Called at start of each step(step_num, status).
            on_tool_call:   Called before each tool execution(name, args).
            on_tool_result: Called after each tool execution(name, result, ok).
            on_content:     Called when LLM produces text content.
            allowed_tools:  Whitelist of tool names. When omitted, the
                            executor derives a per-step whitelist from the
                            tool schemas currently exposed to the LLM.
            on_before_llm:  Called before each LLM call with
                            (step, messages, tools).  The callback can
                            modify *messages* in-place (e.g. inject step
                            hints) and return the tools list to use for
                            this step.  Return ``None`` to force a text-
                            only response (tools disabled for that step).
                            Return the original *tools* parameter to keep
                            tools unchanged.
            on_no_tool_calls: Called when the LLM responds without any
                            tool calls (which normally ends the loop).
                            Signature: (step, content, messages).
                            Return a nudge string to inject as a user
                            message and continue the loop; return ``None``
                            to accept the natural stop.  Use this to
                            implement force-retry / intent-signal
                            heuristics without subclassing.
            on_token:       Called for each streaming token chunk as it
                            arrives from the LLM.  Signature: (chunk: str).
                            When provided, ``llm_fn`` is invoked with the
                            additional keyword ``on_token=...`` so it can
                            stream.  ``llm_fn`` implementations that do
                            not accept the kwarg are still supported —
                            they will be called without it (fallback to
                            whole-response mode).  ``on_content`` is still
                            fired once per step with the final accumulated
                            content (useful for persistence / logging).

        Returns:
            AgentResult with accumulated response and metadata.
        """
        cfg = self._config
        max_steps_limit = max_steps if isinstance(max_steps, int) and max_steps > 0 else cfg.max_steps
        result = AgentResult()
        start_time = time.monotonic()
        signatures: List[str] = []
        consecutive_errors = 0
        result.data.setdefault("plan_text", "")
        result.data.setdefault("plan_steps", [])
        result.data.setdefault("plan_progress_index", 0)
        plan_hint_step = 0

        try:
            for step in range(1, max_steps_limit + 1):
                result.steps = step

                # ── Interrupt check ──
                if interrupt_fn and interrupt_fn():
                    result.ok = False
                    result.cancelled = True
                    result.error = "interrupted"
                    break

                # ── Wall-clock timeout ──
                if cfg.wall_timeout > 0:
                    elapsed = time.monotonic() - start_time
                    if elapsed > cfg.wall_timeout:
                        result.ok = False
                        result.cancelled = True
                        result.error = (
                            f"wall timeout ({cfg.wall_timeout}s)")
                        break

                # ── Heartbeat ──
                if heartbeat_fn:
                    heartbeat_fn()

                # ── Step callback ──
                if on_step:
                    remaining = max_steps_limit - step
                    status = "running"
                    if remaining <= cfg.step_warning_at:
                        status = f"warning: {remaining} steps left"
                    on_step(step, status)

                # ── Pre-LLM hook ──
                step_tools = tools
                if on_before_llm:
                    step_tools = on_before_llm(step, messages, tools)

                plan_steps = result.data.get("plan_steps", [])
                if plan_steps and step > 1 and plan_hint_step != step:
                    current_index = int(result.data.get("plan_progress_index", 0) or 0)
                    current_index = min(max(current_index, 1), len(plan_steps))
                    current_step = plan_steps[current_index - 1]
                    next_step = (
                        plan_steps[current_index]
                        if current_index < len(plan_steps)
                        else "wrap up and report"
                    )
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[PLAN PROGRESS {current_index}/{len(plan_steps)}] "
                            f"Stay aligned with your plan. Current: {current_step}. "
                            f"Next: {next_step}."
                        ),
                    })
                    plan_hint_step = step

                step_allowed_tools = allowed_tools
                if step_allowed_tools is None:
                    if step_tools is None:
                        step_allowed_tools = set()
                    else:
                        derived_allowed = {
                            (schema.get("function") or {}).get("name", "")
                            for schema in step_tools
                            if isinstance(schema, dict)
                        }
                        derived_allowed.discard("")
                        step_allowed_tools = derived_allowed

                # ── LLM call ──
                try:
                    if on_token is not None and self._llm_supports_streaming:
                        def _worker_stream(
                            _msgs=messages, _tools=step_tools,
                            _on_token=on_token,
                        ):
                            return self._llm_fn(  # type: ignore[call-arg]
                                _msgs, _tools, on_token=_on_token)
                        llm_response = self._dispatch_llm(
                            _worker_stream, step=step)
                    else:
                        def _worker_sync(
                            _msgs=messages, _tools=step_tools,
                        ):
                            return self._llm_fn(_msgs, _tools)
                        llm_response = self._dispatch_llm(
                            _worker_sync, step=step)
                except Exception as e:
                    result.ok = False
                    result.error = f"LLM error at step {step}: {e}"
                    break

                if llm_response is None:
                    result.ok = False
                    result.cancelled = True
                    result.error = "LLM returned None (interrupted?)"
                    break

                message = llm_response.get("message", llm_response)
                content = message.get("content", "")
                tool_calls = parse_tool_calls(message)

                # ── Accumulate content ──
                if content:
                    if not result.data.get("plan_steps"):
                        plan_text, parsed_steps = extract_plan_steps(content)
                        if parsed_steps:
                            result.data["plan_text"] = plan_text
                            result.data["plan_steps"] = parsed_steps
                            result.data["plan_progress_index"] = 1
                    if result.response:
                        result.response += "\n"
                    result.response += content
                    if on_content:
                        on_content(content)

                # ── No tool calls → natural stop (with optional retry hook) ──
                if not tool_calls:
                    if on_no_tool_calls:
                        try:
                            nudge = on_no_tool_calls(step, content, messages)
                        except Exception:
                            nudge = None
                        if nudge:
                            # Inject nudge as a user message and continue the loop.
                            # The hook is responsible for bounding retries itself.
                            if content:
                                messages.append(
                                    build_assistant_msg(content, message))
                            messages.append({"role": "user", "content": nudge})
                            continue
                    break

                # ── Anti-loop detection ──
                sig = make_call_signature(tool_calls)
                signatures.append(sig)
                loop_reason = detect_loop(
                    signatures,
                    window=cfg.loop_window,
                    max_same=cfg.loop_max_same,
                    check_aba=cfg.loop_check_aba,
                    check_abab=cfg.loop_check_abab,
                )
                if loop_reason:
                    result.loop_detected = True
                    result.error = f"loop detected: {loop_reason}"
                    # Don't set ok=False — response may still be useful
                    break

                # ── Append assistant message ──
                messages.append(build_assistant_msg(content, message))

                # ── Execute tool calls ──
                calls_this_step = 0
                for tc in tool_calls:
                    if calls_this_step >= cfg.max_tool_calls_per_step:
                        break

                    tool_name = tc["tool"]
                    tool_args = tc["args"]

                    if tool_name in _FORBIDDEN_AGENT_DIRECT_SIDE_EFFECT_TOOLS:
                        messages.append(build_error_msg(
                            tool_name,
                            "direct side-effect sends are blocked; use MVPRuntime send_message approval flow",
                        ))
                        result.tool_results.append({
                            "tool": tool_name,
                            "success": False,
                            "error": "direct side-effect sends are blocked",
                        })
                        calls_this_step += 1
                        continue

                    # Whitelist check
                    if step_allowed_tools and tool_name not in step_allowed_tools:
                        msg = build_error_msg(
                            tool_name,
                            "not in allowed tools",
                        )
                        messages.append(msg)
                        continue

                    # Callback: before
                    if on_tool_call:
                        on_tool_call(tool_name, tool_args)

                    # Execute tool
                    try:
                        if cfg.tool_timeout > 0:
                            with concurrent.futures.ThreadPoolExecutor(
                                max_workers=1,
                            ) as pool:
                                fut = pool.submit(
                                    self._tool_fn, tool_name, tool_args)
                                try:
                                    tool_result = fut.result(
                                        timeout=cfg.tool_timeout)
                                except concurrent.futures.TimeoutError:
                                    tool_result = {
                                        "success": False,
                                        "error": (
                                            f"timeout ({cfg.tool_timeout}s)"
                                        ),
                                    }
                        else:
                            tool_result = self._tool_fn(
                                tool_name, tool_args)
                        success = check_success(tool_result)
                        # Unknown tool (name typo) — don't count as consecutive error,
                        # LLM got a hint with similar tools and should self-correct
                        is_name_error = (
                            not success
                            and isinstance(tool_result, dict)
                            and "similar_tools" in tool_result
                        )
                        if success:
                            consecutive_errors = 0
                        elif not is_name_error:
                            consecutive_errors += 1
                    except Exception as e:
                        tool_result = {"success": False, "error": str(e)}
                        success = False
                        consecutive_errors += 1

                    # Record
                    result.tools_used.append(tool_name)
                    # Reuse-signal: scan world reader results for world_fact_ids
                    if success and isinstance(tool_result, dict) and tool_name in (
                        "world_context_for", "world_facts_about",
                    ):
                        ids = tool_result.get("world_fact_ids")
                        if not ids and tool_name == "world_facts_about":
                            ids = [
                                int(f["id"]) for f in (tool_result.get("facts") or [])
                                if isinstance(f, dict) and f.get("id") is not None
                            ]
                        for fid in (ids or []):
                            try:
                                fid_i = int(fid)
                            except (TypeError, ValueError):
                                continue
                            if fid_i not in result.used_world_fact_ids:
                                result.used_world_fact_ids.append(fid_i)
                    result_str = truncate_result(
                        serialize_result(tool_result),
                        cfg.result_max_len,
                    )
                    result.tool_results.append({
                        "step": step,
                        "tool": tool_name,
                        "success": success,
                        "result_preview": result_str[:200],
                    })

                    # Callback: after
                    if on_tool_result:
                        on_tool_result(tool_name, tool_result, success)

                    # Check if abort is recommended (anti-recursion limit hit)
                    if (isinstance(tool_result, dict)
                            and tool_result.get("abort_recommended")):
                        result.ok = False
                        result.error = tool_result.get("error", "abort recommended")
                        break

                    # Check if parent task should be paused (missing tool → subtask created)
                    if (isinstance(tool_result, dict)
                            and tool_result.get("pause_parent")):
                        result.pause_for_subtask = True
                        result.subtask_id = tool_result.get("subtask_id", 0)
                        result.ok = False
                        result.error = "pause_for_subtask"
                        break

                    # Append to messages
                    messages.append(
                        build_tool_msg(tool_name, result_str))
                    calls_this_step += 1

                # ── Consecutive errors check ──
                if consecutive_errors >= cfg.max_consecutive_errors:
                    result.ok = False
                    result.error = (
                        f"too many consecutive errors "
                        f"({consecutive_errors})")
                    break

                # ── Context trimming ──
                if cfg.context_max_chars > 0:
                    trim_messages(
                        messages,
                        max_total_chars=cfg.context_max_chars,
                        keep_first=cfg.context_keep_first,
                    )

                if result.data.get("plan_steps") and calls_this_step > 0:
                    total_steps = len(result.data["plan_steps"])
                    progress_index = int(result.data.get("plan_progress_index", 0) or 0)
                    result.data["plan_progress_index"] = min(
                        total_steps,
                        max(progress_index, 1) + 1,
                    )

            else:
                # for-else: max steps exhausted
                result.max_steps_hit = True

        except Exception as e:
            result.ok = False
            result.error = f"agent error: {e}"

        finally:
            result.elapsed = time.monotonic() - start_time

        return result

    def __repr__(self) -> str:
        cfg = self._config
        return (
            f"AgentExecutor(max_steps={cfg.max_steps}, "
            f"wall_timeout={cfg.wall_timeout})"
        )
