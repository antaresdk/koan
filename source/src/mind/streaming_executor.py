"""
Streaming Executor — Этап F2: Unified streaming with callback pattern.

Replaces ~118-line iter_lines loops in mode files with a single reusable
executor that handles:
    - Token-by-token iteration over LLM response chunks
    - Callbacks: on_token, on_progress, on_feed_update
    - Interrupt checking (per-chunk)
    - Wall-clock timeout (optional threading.Timer)
    - Degradation detection (repetition / stuck patterns)
    - Heartbeat (periodic callback for LifecycleManager)
    - Clean result accumulation

The executor is LLM-agnostic: it takes any iterable of chunk dicts
(Ollama generate/chat format) and a chunk_parser function.

Usage:
    from streaming_executor import StreamingExecutor, StreamingResult

    se = StreamingExecutor(
        interrupt_fn=lambda: self._interrupted(),
        heartbeat_fn=lambda: lm.heartbeat("reflections", entry_id),
    )
    result = se.execute(
        response_iter,
        chunk_parser=parse_generate_chunk,
        on_token=lambda tok: sse.event({"token": tok}),
        on_feed_update=lambda text, n: feed.update(body=text),
    )
    if result.ok:
        print(result.response)
"""
from __future__ import annotations

import json
import time
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Optional


# ═══════════════════════════════════════════════════════════════════════
#  Result Types
# ═══════════════════════════════════════════════════════════════════════

@dataclass
class StreamingResult:
    """Result of a streaming execution.

    Attributes:
        ok:               True if streaming completed normally.
        response:         Accumulated machine-text (full LLM output).
        display_response: Accumulated display-text (for GUI rendering).
        token_count:      Number of tokens received.
        error:            Error message (if not ok).
        cancelled:        True if interrupted or timed out.
        elapsed:          Wall-clock seconds from start to finish.
        data:             Arbitrary metadata from callbacks.
        context_meta:     LLM context composition metadata (model, tokens, prompt sizes).
    """
    ok: bool = True
    response: str = ""
    display_response: str = ""
    token_count: int = 0
    error: str = ""
    cancelled: bool = False
    elapsed: float = 0.0
    data: Dict[str, Any] = field(default_factory=dict)
    context_meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChunkResult:
    """Parsed result from a single LLM response chunk.

    Returned by chunk_parser functions.

    Attributes:
        machine_text: Raw model output (accumulated for final response).
        display_text: Text for rendering (may differ from machine_text
                      when thinking tags are present).
        thinking:     Content from <think> blocks (separate accumulator).
        done:         True if this is the final chunk.
    """
    machine_text: str = ""
    display_text: str = ""
    thinking: str = ""
    done: bool = False


# ═══════════════════════════════════════════════════════════════════════
#  Degradation Detector
# ═══════════════════════════════════════════════════════════════════════

class DegradationDetector:
    """Detects repetitive/stuck LLM output patterns.

    Checks if the last N characters of accumulated text contain
    a substring repeated K+ times — indicating the model is stuck.
    """

    __slots__ = ("_window", "_min_repeats", "_min_pattern_len")

    def __init__(self, *, window: int = 200,
                 min_repeats: int = 4,
                 min_pattern_len: int = 10):
        """
        Args:
            window:          Number of trailing characters to analyze.
            min_repeats:     Minimum repetitions to flag degradation.
            min_pattern_len: Minimum length of the repeated pattern.
        """
        self._window = window
        self._min_repeats = min_repeats
        self._min_pattern_len = min_pattern_len

    def is_degraded(self, text: str) -> bool:
        """Check if the text shows repetitive degradation."""
        if len(text) < self._window:
            return False
        tail = text[-self._window:]
        # Check for patterns of various lengths
        for plen in range(self._min_pattern_len,
                          self._window // self._min_repeats + 1):
            pattern = tail[-plen:]
            count = tail.count(pattern)
            if count >= self._min_repeats:
                return True
        return False


# ═══════════════════════════════════════════════════════════════════════
#  Chunk Parsers — common formats
# ═══════════════════════════════════════════════════════════════════════

def parse_generate_chunk(chunk: Dict[str, Any]) -> ChunkResult:
    """Parse an Ollama /api/generate streaming chunk.

    Handles both plain text and thinking-enabled models.
    """
    done = chunk.get("done", False)
    response = chunk.get("response", "")

    # Check for thinking content (deepseek-style)
    thinking = ""
    if "<think>" in response or "</think>" in response:
        # Partial thinking tag handling
        thinking = response
        return ChunkResult(
            machine_text=response,
            display_text=response,
            thinking=thinking,
            done=done,
        )

    return ChunkResult(
        machine_text=response,
        display_text=response,
        done=done,
    )


def parse_chat_chunk(chunk: Dict[str, Any]) -> ChunkResult:
    """Parse an Ollama /api/chat streaming chunk.

    Extracts content from message.content field.
    """
    done = chunk.get("done", False)
    message = chunk.get("message", {})
    content = message.get("content", "")

    return ChunkResult(
        machine_text=content,
        display_text=content,
        done=done,
    )


# ═══════════════════════════════════════════════════════════════════════
#  Bridge helpers — provider response → StreamingExecutor
# ═══════════════════════════════════════════════════════════════════════

def response_to_chunks(resp) -> Iterable[Dict[str, Any]]:
    """Convert LLM provider response to iterable of parsed chunk dicts.

    Works with requests.Response (Ollama/OpenAI-compat) streaming.
    Each line is expected to be a JSON-encoded object.

    Args:
        resp: Response object with iter_lines() method.

    Yields:
        Parsed dict from each JSON line.
    """
    for line in resp.iter_lines():
        if line:
            try:
                yield json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue


def create_compat_chunk_parser(
    compat: Optional[Dict[str, Any]] = None,
) -> Callable[[Dict[str, Any]], ChunkResult]:
    """Create a chunk_parser that uses model_compat.extract_generate_parts.

    Handles thinking models (deepseek, qwen, etc.) by routing
    through the compatibility layer that separates display vs machine text.

    Args:
        compat: Model compatibility dict (from _ollama_compat).
                If None or model_compat unavailable, returns basic parser.

    Returns:
        Callable[[Dict], ChunkResult] suitable for StreamingExecutor.execute().
    """
    try:
        from model_compat import extract_generate_parts
    except ImportError:
        return parse_generate_chunk  # fallback to basic parser

    def _parser(chunk: Dict[str, Any]) -> ChunkResult:
        done = chunk.get("done", False)
        thinking_content, _thinking_display, display_text, machine_text = (
            extract_generate_parts(chunk, compat)
        )
        return ChunkResult(
            machine_text=machine_text,
            display_text=display_text,
            thinking=thinking_content,
            done=done,
        )

    return _parser


# ═══════════════════════════════════════════════════════════════════════
#  StreamingExecutor
# ═══════════════════════════════════════════════════════════════════════

class StreamingExecutor:
    """Unified streaming execution with callback pattern.

    Processes an iterable of LLM response chunks, accumulating text
    and firing callbacks at configurable intervals. Handles interrupts,
    wall-clock timeouts, and degradation detection.

    This class is LLM-agnostic: it takes any iterable producing dicts
    and a chunk_parser function to extract text.
    """

    __slots__ = (
        "_interrupt_fn", "_heartbeat_fn",
        "_degradation_detector",
    )

    def __init__(
        self,
        *,
        interrupt_fn: Optional[Callable[[], bool]] = None,
        heartbeat_fn: Optional[Callable[[], None]] = None,
        degradation_detector: Optional[DegradationDetector] = None,
    ):
        """
        Args:
            interrupt_fn:          Returns True if execution should stop.
            heartbeat_fn:          Called periodically to signal liveness.
            degradation_detector:  Custom detector, or None for default.
        """
        self._interrupt_fn = interrupt_fn
        self._heartbeat_fn = heartbeat_fn
        self._degradation_detector = (
            degradation_detector or DegradationDetector()
        )

    def execute(
        self,
        chunks: Iterable[Dict[str, Any]],
        *,
        chunk_parser: Callable[[Dict[str, Any]], ChunkResult] = parse_generate_chunk,
        on_token: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[str, int], None]] = None,
        on_feed_update: Optional[Callable[[str, int], None]] = None,
        on_complete: Optional[Callable[[StreamingResult], None]] = None,
        progress_interval: int = 10,
        feed_interval: float = 5.0,
        heartbeat_interval: int = 50,
        wall_timeout: Optional[float] = None,
        detect_degradation: bool = True,
        degradation_check_interval: int = 40,
        interrupt_fn: Optional[Callable[[], bool]] = None,
        heartbeat_fn: Optional[Callable[[], None]] = None,
    ) -> StreamingResult:
        """Process a stream of LLM chunks with callbacks.

        Args:
            chunks:           Iterable of raw chunk dicts from LLM API.
            chunk_parser:     Function to extract text from each chunk.
            on_token:         Called per display-token (for SSE streaming).
            on_progress:      Called every progress_interval tokens.
            on_feed_update:   Called every feed_interval seconds.
            on_complete:      Called once with final result.
            progress_interval: Tokens between on_progress calls.
            feed_interval:    Seconds between on_feed_update calls.
            heartbeat_interval: Tokens between heartbeat calls.
            wall_timeout:     Max seconds (None = no limit).
            detect_degradation: Enable repetition detection.
            degradation_check_interval: Tokens between degradation checks.
            interrupt_fn:     Per-call override of instance interrupt_fn.
            heartbeat_fn:     Per-call override of instance heartbeat_fn.

        Returns:
            StreamingResult with accumulated response and metadata.
        """
        # Per-call overrides (fall back to instance defaults)
        effective_interrupt = interrupt_fn or self._interrupt_fn
        effective_heartbeat = heartbeat_fn or self._heartbeat_fn

        result = StreamingResult()
        start_time = time.monotonic()
        last_feed_time = start_time
        timer: Optional[threading.Timer] = None
        timed_out = threading.Event()
        _first_token_seen = False

        # Presence: announce thinking state
        _pb = None
        try:
            from presence_bus import PresenceBus
            _pb = PresenceBus.instance()
            _pb.publish("thinking")
        except Exception:
            pass

        # Wall-clock timeout
        if wall_timeout is not None and wall_timeout > 0:
            def _on_timeout():
                timed_out.set()
            timer = threading.Timer(wall_timeout, _on_timeout)
            timer.daemon = True
            timer.start()

        try:
            for chunk in chunks:
                # ── Interrupt check ──
                if effective_interrupt and effective_interrupt():
                    result.ok = False
                    result.cancelled = True
                    result.error = "interrupted"
                    break

                # ── Timeout check ──
                if timed_out.is_set():
                    result.ok = False
                    result.cancelled = True
                    result.error = f"wall timeout ({wall_timeout}s)"
                    break

                # ── Parse chunk ──
                parsed = chunk_parser(chunk)

                if parsed.machine_text:
                    result.response += parsed.machine_text
                if parsed.display_text:
                    result.display_response += parsed.display_text
                    # Token callback
                    if on_token:
                        on_token(parsed.display_text)

                if parsed.machine_text or parsed.display_text:
                    result.token_count += 1
                    # Presence: first token → switch to typing
                    if not _first_token_seen and _pb is not None:
                        _first_token_seen = True
                        try:
                            _pb.publish("typing")
                        except Exception:
                            pass

                # ── Periodic callbacks ──
                tc = result.token_count

                # Progress
                if on_progress and tc > 0 and tc % progress_interval == 0:
                    on_progress(result.response, tc)

                # Heartbeat
                if (effective_heartbeat and tc > 0
                        and tc % heartbeat_interval == 0):
                    effective_heartbeat()

                # Feed update (time-based)
                if on_feed_update:
                    now = time.monotonic()
                    if now - last_feed_time >= feed_interval:
                        on_feed_update(result.response, tc)
                        last_feed_time = now

                # ── Degradation detection ──
                if (detect_degradation and tc > 0
                        and tc % degradation_check_interval == 0):
                    if self._degradation_detector.is_degraded(
                            result.response):
                        result.ok = False
                        result.error = "degradation detected (repetitive output)"
                        break

                # ── Done flag ──
                if parsed.done:
                    break

        except Exception as e:
            result.ok = False
            result.error = str(e)

        finally:
            if timer is not None:
                timer.cancel()
            result.elapsed = time.monotonic() - start_time
            # Presence: done → idle
            if _pb is not None:
                try:
                    _pb.publish("idle")
                except Exception:
                    pass

        # Final feed update
        if on_feed_update and result.token_count > 0:
            on_feed_update(result.response, result.token_count)

        # Completion callback
        if on_complete:
            on_complete(result)

        return result

    def __repr__(self) -> str:
        parts = ["StreamingExecutor("]
        if self._interrupt_fn:
            parts.append("interrupt=yes")
        if self._heartbeat_fn:
            parts.append("heartbeat=yes")
        parts.append(")")
        return " ".join(parts)
