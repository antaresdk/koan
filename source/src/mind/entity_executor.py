"""
Entity Executor — Этап F4: Unified entity execution router.

Central entry point for executing any active entity. Routes to the
appropriate executor (StreamingExecutor, AgentExecutor, or default)
based on LifecycleConfig.executor, and manages lifecycle transitions.

Architecture (from docs/architecture/03-lifecycle.md §6.2):

    EntityExecutor.execute(type_id, entity_id, **kwargs)
        1. transition: created → executing
        2. build context via registered context_builder
        3. route to executor (streaming / agent / default)
        4. transition: executing → done / failed
        5. return ExecutionResult

Context builders are registered per type_id via register_context_builder().
Executors are registered once via wire().

Usage:
    from entity_executor import EntityExecutor

    exe = EntityExecutor(entity_lifecycle, entity_manager, registry)
    exe.wire(
        streaming_executor=se,
        agent_executor=ae,
        llm_provider=provider,
        tools_manager=tools,
    )
    exe.register_context_builder("reflect", build_reflect_context)
    exe.register_context_builder("task", build_task_context)

    result = exe.execute("reflections", entry_id,
        on_token=lambda t: print(t, end=""),
        interrupt_fn=lambda: interrupted,
    )
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from logger import log

# Parent chain: build ancestry context for prompts.
#
# The guard below is against the MODULE being absent from a build — not against
# a typo in the name. `from parent_chain import <name>` also raises ImportError
# when the module is present and the name is not, and that shape of guard hid a
# misspelled import here for three years. A missing name is now reported at
# import time instead of being turned into a silent no-op (ROLES.md §0.5).
try:
    import parent_chain as _parent_chain
except ImportError:
    _parent_chain = None
    _build_chain_context = None
else:
    _build_chain_context = getattr(_parent_chain, "build_chain_context", None)
    if _build_chain_context is None:
        log.warn(
            "entity_executor",
            "parent_chain imported, but build_chain_context() is missing — "
            "parent chain enrichment is disabled",
        )


# ═══════════════════════════════════════════════════════════════════════
#  Context Meta — centralized LLM context composition tracking
# ═══════════════════════════════════════════════════════════════════════

def build_context_meta(
    *,
    mode: str = "",
    model: str = "",
    system_prompt: str = "",
    user_prompt: str = "",
    tools_count: int = 0,
    extra: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Build context composition metadata for feed entries.

    Called centrally by EntityExecutor after context building,
    NOT by each mode individually.

    Returns:
        Dict with keys: mode, model, system_prompt_chars, user_prompt_chars,
        tools_count, timestamp, and any extra fields.
    """
    meta: Dict[str, Any] = {
        "mode": mode,
        "model": model,
        "system_prompt_chars": len(system_prompt),
        "user_prompt_chars": len(user_prompt),
        "tools_count": tools_count,
        "ts": time.time(),
    }
    if extra:
        meta.update(extra)
    return meta


# ═══════════════════════════════════════════════════════════════════════
#  ExecutionResult — unified result across all executors
# ═══════════════════════════════════════════════════════════════════════

@dataclass
class ExecutionResult:
    """Unified result of entity execution.

    Returned by EntityExecutor.execute() regardless of the underlying
    executor used (streaming, agent, or default).
    """
    ok: bool = True
    response: str = ""
    display_response: str = ""
    error: str = ""
    cancelled: bool = False
    steps: int = 0
    tools_used: List[str] = field(default_factory=list)
    token_count: int = 0
    elapsed: float = 0.0
    data: Dict[str, Any] = field(default_factory=dict)
    context_meta: Dict[str, Any] = field(default_factory=dict)


# ═══════════════════════════════════════════════════════════════════════
#  Context Builder Protocol
# ═══════════════════════════════════════════════════════════════════════

# A context builder is a callable:
#   (entity: dict, env: Any, **kwargs) -> ActionContext
#
# Where ActionContext has at minimum: system_prompt, user_prompt, tools


# ═══════════════════════════════════════════════════════════════════════
#  EntityExecutor
# ═══════════════════════════════════════════════════════════════════════

class EntityExecutor:
    """Unified entity execution router.

    Looks up the entity type's LifecycleConfig.executor to decide
    which executor to use, builds context via registered builder,
    and manages lifecycle transitions (start → execute → done/failed).
    """

    __slots__ = (
        "_lifecycle", "_em", "_registry",
        "_streaming_executor", "_agent_executor",
        "_llm_provider", "_tools_manager",
        "_context_builders", "_default_context_builder",
        "_enricher",
    )

    def __init__(self, lifecycle, entity_manager, registry):
        """
        Args:
            lifecycle:       EntityLifecycle for transition management.
            entity_manager:  EntityManager for entity CRUD.
            registry:        EntityRegistry for type definitions.
        """
        self._lifecycle = lifecycle
        self._em = entity_manager
        self._registry = registry

        # Executors (set via wire())
        self._streaming_executor = None
        self._agent_executor = None
        self._llm_provider = None
        self._tools_manager = None

        # Post-execution enrichment (set via wire())
        self._enricher = None

        # Context builders: type_id → callable
        self._context_builders: Dict[str, Callable] = {}
        self._default_context_builder: Optional[Callable] = None

    # ════════════════════════════════════════════
    #  Wiring
    # ════════════════════════════════════════════

    def wire(self, *,
             streaming_executor=None,
             agent_executor=None,
             llm_provider=None,
             tools_manager=None,
             default_context_builder=None,
             enricher=None):
        """Wire dependencies after construction.

        Args:
            streaming_executor: StreamingExecutor instance.
            agent_executor:     AgentExecutor instance.
            llm_provider:       LLM provider (for default executor).
            tools_manager:      ToolsManager (for agent executor).
            default_context_builder: Fallback context builder.
            enricher:           Enricher instance for post-execution enrichment.
        """
        if streaming_executor is not None:
            self._streaming_executor = streaming_executor
        if agent_executor is not None:
            self._agent_executor = agent_executor
        if llm_provider is not None:
            self._llm_provider = llm_provider
        if tools_manager is not None:
            self._tools_manager = tools_manager
        if default_context_builder is not None:
            self._default_context_builder = default_context_builder
        if enricher is not None:
            self._enricher = enricher

    def register_context_builder(self, name: str, builder: Callable) -> None:
        """Register a context builder by name.

        The name matches LifecycleConfig.context_builder on entity types.

        Args:
            name:    Builder name (e.g. "reflect", "task", "review").
            builder: Callable(entity, env, **kwargs) → ActionContext.
        """
        self._context_builders[name] = builder

    # ════════════════════════════════════════════
    #  Main execute
    # ════════════════════════════════════════════

    def execute(self, type_id: str, entity_id: int, *,
                env=None,
                # Streaming callbacks
                on_token: Optional[Callable] = None,
                on_progress: Optional[Callable] = None,
                on_feed_update: Optional[Callable] = None,
                # Agent callbacks
                on_step: Optional[Callable] = None,
                on_tool_call: Optional[Callable] = None,
                on_tool_result: Optional[Callable] = None,
                on_content: Optional[Callable] = None,
                # Common
                interrupt_fn: Optional[Callable] = None,
                heartbeat_fn: Optional[Callable] = None,
                # Overrides
                plan: str = "",
                allowed_tools: Optional[List[str]] = None,
                extra_context: str = "",
                **kwargs) -> ExecutionResult:
        """Execute an entity through the appropriate executor.

        Flow:
            1. Fetch entity and type definition
            2. Transition: created → executing
            3. Build context via registered builder
            4. Route to executor
            5. Transition: executing → done/failed
            6. Return result

        Args:
            type_id:        Entity type (e.g. "reflections", "tasks").
            entity_id:      Entry ID.
            env:            Environment object (self from mode mixin).
            on_token:       Streaming: callback per token.
            on_progress:    Streaming: periodic progress callback.
            on_feed_update: Streaming: feed update callback.
            on_step:        Agent: callback per step.
            on_tool_call:   Agent: callback on tool call.
            on_tool_result: Agent: callback on tool result.
            on_content:     Agent: callback on content.
            interrupt_fn:   Callable that returns True to interrupt.
            heartbeat_fn:   Callable for heartbeat updates.
            plan:           Pre-computed plan (for agent tasks).
            allowed_tools:  Tool whitelist (for agent).
            extra_context:  Additional context to append.
            **kwargs:       Passed to context builder and executor.

        Returns:
            ExecutionResult with execution outcome.
        """
        start_time = time.monotonic()

        # 1. Fetch entity
        entity = self._get_entity(type_id, entity_id)
        if entity is None:
            return ExecutionResult(
                ok=False,
                error=f"Entity {type_id}#{entity_id} not found",
            )

        # Get type definition
        td = self._registry.get(type_id)
        executor_type = td.lifecycle.executor if td else "default"

        # 2. Transition: created → executing
        current_status = entity.get("status", "done")
        if current_status == "created":
            try:
                self._lifecycle.start(type_id, entity_id)
            except (ValueError, Exception) as e:
                return ExecutionResult(
                    ok=False,
                    error=f"Failed to start {type_id}#{entity_id}: {e}",
                )

        # Setup heartbeat
        if heartbeat_fn is None and self._lifecycle:
            def heartbeat_fn() -> None:
                self._lifecycle.heartbeat(type_id, entity_id)

        try:
            # 3. Build context
            context = self._build_context(
                type_id, entity, env,
                plan=plan, extra_context=extra_context, **kwargs,
            )

            # 3.1 Build context_meta (centralized — not per-mode)
            _model = ""
            if self._llm_provider and hasattr(self._llm_provider, 'model'):
                _model = self._llm_provider.model or ""
            _sys = getattr(context, "system_prompt", "")
            _usr = getattr(context, "user_prompt", "")
            _tools = getattr(context, "tools", [])
            ctx_meta = build_context_meta(
                mode=type_id,
                model=_model,
                system_prompt=_sys,
                user_prompt=_usr,
                tools_count=len(_tools) if _tools else 0,
            )

            # 4. Route to executor
            if executor_type == "streaming":
                result = self._execute_streaming(
                    entity, context,
                    on_token=on_token,
                    on_progress=on_progress,
                    on_feed_update=on_feed_update,
                    interrupt_fn=interrupt_fn,
                    heartbeat_fn=heartbeat_fn,
                    **kwargs,
                )
            elif executor_type == "agent":
                result = self._execute_agent(
                    type_id, entity, context,
                    on_step=on_step,
                    on_tool_call=on_tool_call,
                    on_tool_result=on_tool_result,
                    on_content=on_content,
                    interrupt_fn=interrupt_fn,
                    heartbeat_fn=heartbeat_fn,
                    plan=plan,
                    allowed_tools=allowed_tools,
                    **kwargs,
                )
            else:
                # Default: no LLM execution, just mark done
                result = ExecutionResult(ok=True)

            # 5. Transition: executing → done/failed
            result.elapsed = time.monotonic() - start_time
            # Inject centralized context_meta into result
            result.context_meta = ctx_meta
            if result.ok:
                try:
                    self._lifecycle.complete(type_id, entity_id)
                except Exception:
                    pass  # Already transitioned or concurrent
                # 6. Post-execution enrichment (non-blocking)
                self._post_execute_enrich(type_id, entity_id)
            elif not result.cancelled:
                try:
                    self._lifecycle.fail(
                        type_id, entity_id,
                        error=result.error or "Execution failed",
                    )
                except Exception:
                    pass

            return result

        except Exception as e:
            elapsed = time.monotonic() - start_time
            try:
                self._lifecycle.fail(
                    type_id, entity_id, error=str(e),
                )
            except Exception:
                pass
            return ExecutionResult(
                ok=False,
                error=str(e),
                elapsed=elapsed,
            )

    # ════════════════════════════════════════════
    #  Context building
    # ════════════════════════════════════════════

    def _build_context(self, type_id: str, entity: dict, env,
                       *, plan: str = "", extra_context: str = "",
                       **kwargs):
        """Build execution context using registered builder.

        Falls back to a minimal context if no builder is registered.
        """
        td = self._registry.get(type_id)
        builder_name = td.lifecycle.context_builder if td else ""

        builder = self._context_builders.get(builder_name)
        if builder is None and builder_name:
            builder = self._context_builders.get(type_id)
        if builder is None:
            builder = self._default_context_builder

        if builder is not None:
            try:
                ctx = builder(entity, env, plan=plan,
                              extra_context=extra_context, **kwargs)
                # Enrich context with parent chain (if entity has parent)
                ctx = self._enrich_with_parent_chain(entity, ctx)
                return ctx
            except TypeError:
                # Builder doesn't accept all kwargs — try minimal
                try:
                    ctx = builder(entity, env)
                    ctx = self._enrich_with_parent_chain(entity, ctx)
                    return ctx
                except Exception:
                    pass

        # Minimal fallback context
        fallback = _MinimalContext(
            system_prompt=entity.get("description", ""),
            user_prompt=entity.get("title", ""),
        )
        return self._enrich_with_parent_chain(entity, fallback)

    # ════════════════════════════════════════════
    #  Streaming execution
    # ════════════════════════════════════════════

    def _execute_streaming(self, entity, context, *,
                           on_token=None, on_progress=None,
                           on_feed_update=None, interrupt_fn=None,
                           heartbeat_fn=None, **kwargs) -> ExecutionResult:
        """Execute via StreamingExecutor."""
        if self._streaming_executor is None:
            return ExecutionResult(
                ok=False,
                error="StreamingExecutor not wired",
            )

        se = self._streaming_executor

        # StreamingExecutor needs an iterable of chunks + chunk_parser
        # We need to create the LLM streaming call here
        if self._llm_provider is None:
            return ExecutionResult(
                ok=False,
                error="LLM provider not wired for streaming execution",
            )

        try:
            # Import chunk parser
            try:
                from streaming_executor import parse_generate_chunk
            except ImportError:
                parse_generate_chunk = None

            # Create streaming LLM call
            system_prompt = getattr(context, "system_prompt", "")
            user_prompt = getattr(context, "user_prompt", "")

            response_iter = self._llm_provider.generate(
                user_prompt,
                system=system_prompt,
                stream=True,
                options=kwargs.get("options"),
            )

            # Execute through StreamingExecutor
            se_result = se.execute(
                response_iter,
                chunk_parser=parse_generate_chunk,
                on_token=on_token,
                on_progress=on_progress,
                on_feed_update=on_feed_update,
                interrupt_fn=interrupt_fn,
                heartbeat_fn=heartbeat_fn,
                heartbeat_interval=kwargs.get("heartbeat_interval", 50),
                wall_timeout=kwargs.get("wall_timeout", 0),
                detect_degradation=kwargs.get("detect_degradation", True),
            )

            return ExecutionResult(
                ok=se_result.ok,
                response=se_result.response,
                display_response=se_result.display_response,
                error=se_result.error,
                cancelled=se_result.cancelled,
                token_count=se_result.token_count,
                elapsed=se_result.elapsed,
                data=se_result.data,
            )

        except Exception as e:
            return ExecutionResult(ok=False, error=str(e))

    # ════════════════════════════════════════════
    #  Agent execution
    # ════════════════════════════════════════════

    def _execute_agent(self, type_id, entity, context, *,
                       on_step=None, on_tool_call=None,
                       on_tool_result=None, on_content=None,
                       interrupt_fn=None, heartbeat_fn=None,
                       plan=None, allowed_tools=None,
                       **kwargs) -> ExecutionResult:
        """Execute via AgentExecutor."""
        if self._agent_executor is None:
            return ExecutionResult(
                ok=False,
                error="AgentExecutor not wired",
            )

        ae = self._agent_executor
        system_prompt = getattr(context, "system_prompt", "")
        user_prompt = getattr(context, "user_prompt", "")
        tools = getattr(context, "tools", [])

        # ── Tool recommendations via RAG ──
        _tool_hint = ""
        try:
            ts = getattr(self._tools_manager, 'tool_selector', None)
            if ts and user_prompt:
                _tool_hint = ts.recommend(user_prompt[:500], top_k=8)
        except Exception:
            pass

        _user_content = user_prompt
        if _tool_hint:
            _user_content += f"\n\n{_tool_hint}"

        # Build messages
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": _user_content},
        ]
        if plan:
            messages.append(
                {"role": "assistant", "content": f"План:\n{plan}"}
            )

        explicit_max_steps = kwargs.get("max_steps")
        queue_cfg = self._registry.get_queue(type_id)
        queue_max_steps = getattr(queue_cfg, "max_agent_steps", 0)
        max_steps_override = explicit_max_steps if isinstance(explicit_max_steps, int) and explicit_max_steps > 0 else queue_max_steps

        try:
            ae_result = ae.execute(
                messages=messages,
                tools=tools,
                max_steps=max_steps_override,
                interrupt_fn=interrupt_fn,
                heartbeat_fn=heartbeat_fn,
                on_step=on_step,
                on_tool_call=on_tool_call,
                on_tool_result=on_tool_result,
                on_content=on_content,
                allowed_tools=allowed_tools,
            )

            return ExecutionResult(
                ok=ae_result.ok,
                response=ae_result.response,
                error=ae_result.error,
                cancelled=ae_result.cancelled,
                steps=ae_result.steps,
                tools_used=ae_result.tools_used,
                data=ae_result.data,
            )

        except Exception as e:
            return ExecutionResult(ok=False, error=str(e))

    # ════════════════════════════════════════════
    #  Helpers
    # ════════════════════════════════════════════

    def _enrich_with_parent_chain(self, entity: dict, ctx):
        """Append parent chain context to user_prompt if entity has parent.

        Uses parent_chain.build_chain_context() to render the
        ancestor tree as LLM-readable text, then appends it to the
        context's user_prompt.

        Non-destructive: returns ctx unchanged if no parent or module unavailable.
        """
        if _build_chain_context is None:
            return ctx

        # parent_id is a column on the entry (internal FK), not a `data` field:
        # entity_store.add_entry() pops it from kwargs before assembling `data`
        # (entity_store.py:608). The `data` lookup stays as a fallback for
        # entries built with an explicit data={...}. Column first.
        parent_id = (
            entity.get("parent_id")
            or (entity.get("data") or {}).get("parent_id")
        )
        if not parent_id:
            return ctx

        try:
            chain_text = _build_chain_context(self._em, entity["id"], max_chars=2000)
            if chain_text and hasattr(ctx, "user_prompt"):
                ctx.user_prompt = (
                    ctx.user_prompt + "\n\n" + chain_text
                    if ctx.user_prompt else chain_text
                )
        except Exception as e:
            # Non-critical: enrichment must not break execution. But
            # best-effort without a trace is the same silence one floor down.
            log.warn(
                "entity_executor",
                f"parent chain enrichment failed for #{entity.get('id')}: {e}",
            )
        return ctx

    def _post_execute_enrich(self, type_id: str, entity_id: int) -> None:
        """Auto-enrich completed entity with summary/tags (non-blocking).

        Uses the Enricher (if wired) to generate a compact summary
        and keyword tags via LLM, stored in the entity's data dict.
        Failures are silently ignored — enrichment is best-effort.
        """
        if self._enricher is None:
            return
        try:
            self._enricher.enrich_entry(type_id, entity_id)
        except Exception:
            pass  # Non-critical — enrichment is best-effort

    def _get_entity(self, type_id: str, entity_id: int) -> Optional[dict]:
        """Fetch entity by type and ID."""
        result = self._em.get_entry(type_id, entity_id)
        if result and result.get("success"):
            return result.get("entry")
        return None

    @property
    def streaming_executor(self):
        """Access to the wired StreamingExecutor."""
        return self._streaming_executor

    @property
    def agent_executor(self):
        """Access to the wired AgentExecutor."""
        return self._agent_executor

    @property
    def lifecycle(self):
        """Access to the wired EntityLifecycle."""
        return self._lifecycle

    def __repr__(self) -> str:
        builders = list(self._context_builders.keys())
        return (
            f"EntityExecutor("
            f"streaming={'✓' if self._streaming_executor else '✗'}, "
            f"agent={'✓' if self._agent_executor else '✗'}, "
            f"builders={builders})"
        )


# ═══════════════════════════════════════════════════════════════════════
#  Minimal fallback context
# ═══════════════════════════════════════════════════════════════════════

class _MinimalContext:
    """Minimal context when no builder is registered."""

    __slots__ = ("system_prompt", "user_prompt", "tools", "tags")

    def __init__(self, system_prompt: str = "", user_prompt: str = "",
                 tools: list = None, tags: list = None):
        self.system_prompt = system_prompt
        self.user_prompt = user_prompt
        self.tools = tools or []
        self.tags = tags or []
