"""
Entity Registry — Phase B: Composed EntityTypeDef definitions.

Declarative registry of ALL known entity types with their composed configs.
Each EntityTypeDef captures identity, lifecycle, feed, queue, and audit settings.

Module is standalone — describes what types SHOULD look like,
without replacing runtime EntityManager logic.

Usage:
    from entity_registry import build_default_registry, EntityTypeDef
    reg = build_default_registry()
    td = reg.get("reflections")
    if td and td.lifecycle.enabled:
        ...
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# Max entries per type for title index inclusion in prompt.
# Types with more entries show only count (too expensive for prompt).
INDEX_MAX_ENTRIES = 50


# ════════════════════════════════════════════
#  Composed Config Pieces
# ════════════════════════════════════════════

@dataclass(frozen=True, slots=True)
class LifecycleConfig:
    """Entity lifecycle state machine configuration.

    When enabled, entries start with initial_status and transition
    via LIFECYCLE_TRANSITIONS (created→executing→done/failed/cancelled).

    Attributes:
        enabled:            Whether lifecycle state machine is active
        initial_status:     Status for new entries (default "done" = instant)
        stuck_timeout:      Seconds before an executing entry is considered stuck.
                            0 = no stuck recovery for this type.
        heartbeat_interval: Seconds between heartbeat updates for in-progress
                            entries. Executors should call heartbeat() this often.
                            0 = no heartbeat.
        executor:           Executor type for this entity:
                            "streaming" — StreamingExecutor (single LLM call, token-by-token)
                            "agent"     — AgentExecutor (multi-step ReAct with tools)
                            "default"   — no LLM execution (passive entity)
                            ""          — same as "default"
        context_builder:    Name of the context builder function for this type.
                            Registered in EntityExecutor via register_context_builder().
                            Empty string = use default context builder.
        has_lifecycle:      Convenience flag: True when lifecycle is genuinely active
                            (enabled=True AND initial_status != "done").
                            Read-only derived field, set via __post_init__.
    """
    enabled: bool = False
    initial_status: str = "done"
    stuck_timeout: int = 0
    heartbeat_interval: int = 0
    executor: str = ""
    context_builder: str = ""
    has_lifecycle: bool = False
    # When True, stuck/startup recovery requeues the entry back to the
    # pending state (executing → cancelled → created) instead of marking
    # it as failed. Capped by ``recovery_max_retries``: once exceeded,
    # the entry is marked failed normally to prevent infinite loops on
    # genuinely broken items. Used for review-like queues where the work
    # itself is durable (e.g. `reviews`) so an interrupted run can be
    # retried automatically after a Koan restart.
    recovery_requeue: bool = False
    recovery_max_retries: int = 3

    def __post_init__(self):
        # Derive has_lifecycle from enabled + initial_status
        derived = self.enabled and self.initial_status != "done"
        object.__setattr__(self, "has_lifecycle", derived)


@dataclass(frozen=True, slots=True)
class FeedConfig:
    """How this entity type appears in the activity feed.

    Attributes:
        enabled:        Whether this type emits feed events
        event_types:    All possible event type names for this type
        on_transition:  Lifecycle transition → feed event mapping
                        Each tuple: (from_status, to_status, event_type)
        on_add_event:   Feed event type when a new entry is added ("" = none)
        on_delete_event: Feed event type when an entry is deleted ("" = none)
    """
    enabled: bool = False
    event_types: tuple[str, ...] = ()
    on_transition: tuple[tuple[str, str, str], ...] = ()
    on_add_event: str = ""
    on_delete_event: str = ""


@dataclass(frozen=True, slots=True)
class QueueConfig:
    """Stack/queue integration for priority scheduling.

    mode corresponds to Stack mode names (task, review, context_process, research).
    max_completed controls auto-pruning of done/failed items.
    max_concurrent controls how many items can be in 'executing' status
    simultaneously (0 = unlimited).
    max_agent_steps overrides AgentExecutor step budget for this queue type
    when its lifecycle executor is "agent" (0 = use executor default).
    """
    enabled: bool = False
    mode: str = ""
    max_completed: int = 100
    max_concurrent: int = 1
    max_agent_steps: int = 0


@dataclass(frozen=True, slots=True)
class DescriptorConfig:
    """Template config for building KoanDescriptor from entity data.

    Controls how entities of this type are indexed and presented
    in progressive disclosure (4 levels: tags → short → full → content).

    Attributes:
        tags:            Base tags always associated with this type
        auto_tags:       Auto-extract keywords from title/description
        tag_sources:     Data fields for additional tags (e.g., "data.topic")
        short_template:  Level 1 template (≤50 tokens scan summary)
        full_template:   Level 2 template (≤500 tokens detail)
        content_fields:  Fields for Level 3 lazy-loaded content
    """
    tags: tuple[str, ...] = ()
    auto_tags: bool = True
    tag_sources: tuple[str, ...] = ()
    short_template: str = "{title}"
    full_template: str = "{title}\n{description}"
    content_fields: tuple[str, ...] = ()


# ════════════════════════════════════════════
#  EntityTypeDef
# ════════════════════════════════════════════

@dataclass(frozen=True, slots=True)
class EntityTypeDef:
    """Composed entity type definition.

    Immutable description of an entity type's identity, classification,
    and behavioral configs. Safe to share across threads.

    Attributes:
        type_id:        Unique snake_case identifier
        title:          Human-readable title
        icon:           Emoji icon
        description:    Brief description for LLM context
        builtin:        True = managed by specialized module, no auto-tools
        owner_module:   Module that creates/manages this type
        contour:        Architectural hook: "conscious"|"subconscious"|""
        lifecycle:      Status state machine config
        feed:           Activity feed integration
        queue:          Stack/queue scheduling integration
        descriptor:     Progressive disclosure template config
        audit_protected: Exempt from auto-cleanup by audit mode
        has_seed_data:  Type is seeded with default entries on first run
        index_in_prompt: Include entry title index in LLM system prompt
        schema:         Template fields {name: description} for tool generation
    """
    type_id: str
    title: str
    icon: str = ""
    description: str = ""

    # Classification
    builtin: bool = False
    owner_module: str = ""
    contour: str = ""

    # Composed configs
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)
    feed: FeedConfig = field(default_factory=FeedConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    descriptor: DescriptorConfig = field(default_factory=DescriptorConfig)

    # Behaviors
    audit_protected: bool = False
    has_seed_data: bool = False
    index_in_prompt: bool = False

    # Schema template (field_name → description)
    schema: dict[str, str] = field(default_factory=dict)


# ════════════════════════════════════════════
#  Registry
# ════════════════════════════════════════════

class EntityRegistry:
    """Registry of known entity type definitions.

    Thread-safe after initialization (read-only usage pattern).
    Call build_default_registry() for a pre-populated instance.
    """
    __slots__ = ("_types",)

    def __init__(self):
        self._types: dict[str, EntityTypeDef] = {}

    # ── Mutation ──

    def register(self, typedef: EntityTypeDef) -> None:
        """Register or overwrite a type definition."""
        self._types[typedef.type_id] = typedef

    # ── Lookup ──

    def get(self, type_id: str) -> Optional[EntityTypeDef]:
        """Get type definition by ID. Returns None if unknown."""
        return self._types.get(type_id)

    def __contains__(self, type_id: str) -> bool:
        return type_id in self._types

    def __len__(self) -> int:
        return len(self._types)

    def __iter__(self):
        return iter(self._types.values())

    # ── Queries ──

    def all_types(self) -> list[EntityTypeDef]:
        """All registered type definitions."""
        return list(self._types.values())

    def builtin_types(self) -> list[EntityTypeDef]:
        """Types managed by specialized modules (no auto-tools)."""
        return [t for t in self._types.values() if t.builtin]

    def dynamic_types(self) -> list[EntityTypeDef]:
        """Types with auto-generated CRUD tools."""
        return [t for t in self._types.values() if not t.builtin]

    def by_contour(self, contour: str) -> list[EntityTypeDef]:
        """Types belonging to a specific contour."""
        return [t for t in self._types.values() if t.contour == contour]

    def with_lifecycle(self) -> list[EntityTypeDef]:
        """Types that use the lifecycle state machine."""
        return [t for t in self._types.values() if t.lifecycle.enabled]

    def with_feed(self) -> list[EntityTypeDef]:
        """Types that emit events to the activity feed."""
        return [t for t in self._types.values() if t.feed.enabled]

    def with_queue(self) -> list[EntityTypeDef]:
        """Types integrated with the Stack/queue scheduler."""
        return [t for t in self._types.values() if t.queue.enabled]

    def audit_protected_types(self) -> list[EntityTypeDef]:
        """Types exempt from auto-cleanup."""
        return [t for t in self._types.values() if t.audit_protected]

    def seeded_types(self) -> list[EntityTypeDef]:
        """Types that have default seed data."""
        return [t for t in self._types.values() if t.has_seed_data]

    def with_index_in_prompt(self) -> list[EntityTypeDef]:
        """Types whose entry titles should be included in LLM prompt."""
        return [t for t in self._types.values() if t.index_in_prompt]

    # ── Config access helpers ──

    def get_lifecycle(self, type_id: str) -> LifecycleConfig:
        """Get lifecycle config. Returns disabled config if type unknown."""
        td = self._types.get(type_id)
        return td.lifecycle if td else LifecycleConfig()

    def get_feed(self, type_id: str) -> FeedConfig:
        """Get feed config. Returns disabled config if type unknown."""
        td = self._types.get(type_id)
        return td.feed if td else FeedConfig()

    def get_queue(self, type_id: str) -> QueueConfig:
        """Get queue config. Returns disabled config if type unknown."""
        td = self._types.get(type_id)
        return td.queue if td else QueueConfig()

    def get_descriptor(self, type_id: str) -> DescriptorConfig:
        """Get descriptor config. Returns default config if type unknown."""
        td = self._types.get(type_id)
        return td.descriptor if td else DescriptorConfig()


# ════════════════════════════════════════════
#  Known Type Definitions
# ════════════════════════════════════════════

_KNOWN_TYPES: tuple[EntityTypeDef, ...] = (
    # ─── Builtin (6) ─── managed by specialized modules, no auto-tools ───

    EntityTypeDef(
        type_id="memory", title="Memory", icon="💾",
        description="File memory for complex multi-step tasks.",
        builtin=True, owner_module="memory",
        descriptor=DescriptorConfig(
            tags=("memory", "file", "storage"),
            short_template="💾 {title}",
            full_template="💾 {title}\n{description}",
            content_fields=("description",),
        ),
    ),
    EntityTypeDef(
        type_id="context", title="Contexts", icon="🎯",
        description="Consciousness focus on a project/area.",
        builtin=True, owner_module="context",
        descriptor=DescriptorConfig(
            tags=("context", "focus", "project"),
            auto_tags=True,
            tag_sources=("data.project",),
            short_template="🎯 {title}",
            full_template="🎯 {title}\n{description}",
            content_fields=("description", "data"),
        ),
    ),
    EntityTypeDef(
        type_id="tasks", title="Tasks", icon="📋",
        description="Task stack with priorities.",
        builtin=True, owner_module="reflections/balancer",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=3600, heartbeat_interval=30,
                                  executor="agent", context_builder="task",
                                  recovery_requeue=True,
                                  recovery_max_retries=3),
        queue=QueueConfig(enabled=True, mode="task", max_agent_steps=30),
        feed=FeedConfig(enabled=True, event_types=(
            "task_started", "task_done", "task_failed",
            "task_aborted", "task_reviewing", "task_paused",
            "task_created", "task_deleted",
        ), on_transition=(
            ("created", "executing", "task_started"),
            ("executing", "done", "task_done"),
            ("executing", "failed", "task_failed"),
            ("executing", "cancelled", "task_aborted"),
        ), on_add_event="task_created", on_delete_event="task_deleted"),
        descriptor=DescriptorConfig(
            tags=("task", "stack", "priority"),
            auto_tags=True,
            short_template="📋 {title} [{data.priority}]",
            full_template="📋 {title}\nPriority: {data.priority}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "priority": "Task priority (low/normal/high)",
            "source": "Task source module or queue origin",
            "task_kind": "Task subtype, e.g. resource_recheck",
            "target": "Optional target metadata {type, id, label, ...} for resource rechecks",
            "trigger": "Why the task was created {kind, evidence[]}",
            "cascade_plan": "Planned cheap/expensive recheck steps with estimated_cost per step",
            "cascade_used": "Executed cascade steps with results (filled during execution)",
            "llm_calls": "LLM or vision calls used by the task executor",
            "estimated_cost": "Initial estimated task cost {tokens, gpu_ms, network_calls, wallclock_ms}",
            "actual_cost": "Execution cost with actual and estimated_* counters",
            "result": "Task outcome such as expired/blocking_surface/session_still_valid",
            "repair_scheduled": "Whether a follow-up repair was scheduled",
            "ttl_days": "Cleanup TTL for historical task retention",
        },
    ),
    EntityTypeDef(
        type_id="journal", title="Journal", icon="📓",
        description="Introspection journal: events, reflections, insights.",
        builtin=True, owner_module="introspection",
        descriptor=DescriptorConfig(
            tags=("journal", "introspection", "event"),
            auto_tags=True,
            short_template="📓 {title}",
            full_template="📓 {title}\n{description}",
            content_fields=("description",),
        ),
    ),
    EntityTypeDef(
        type_id="logs", title="Logs", icon="📜",
        description="Consciousness operation log files.",
        builtin=True, owner_module="logger",
        descriptor=DescriptorConfig(
            tags=("log", "debug", "error"),
            short_template="📜 {title}",
            full_template="📜 {title}\n{description}",
            content_fields=("description",),
        ),
    ),
    EntityTypeDef(
        type_id="config", title="Configuration", icon="⚙️",
        description="User settings.",
        builtin=True, owner_module="config",
        descriptor=DescriptorConfig(
            tags=("configuration", "config", "settings", "parameters"),
            short_template="⚙️ {title}",
            full_template="⚙️ {title}\n{description}",
            content_fields=("description", "data"),
        ),
    ),

    # ─── Dynamic: Core ─── auto-tools generated ───

    EntityTypeDef(
        type_id="reflections", title="Reflections", icon="💭",
        description="Reflection entries: thoughts, insights, decisions.",
        owner_module="reflections/engine",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=1800, heartbeat_interval=30,
                                  executor="streaming", context_builder="reflect",
                                  recovery_requeue=True,
                                  recovery_max_retries=3),
        feed=FeedConfig(enabled=True, event_types=("reflection", "reflection_live"),
            on_transition=(
                ("created", "executing", "reflection_live"),
                ("executing", "done", "reflection"),
            )),
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("reflection", "thoughts", "insight"),
            tag_sources=("data.category", "data.topic"),
            short_template="{title} [{data.category}]",
            full_template="{title}\nCategory: {data.category}\nTopic: {data.topic}\n{description}",
            content_fields=("description",),
        ),
        schema={
            "category": "Category of reflection",
            "topic": "Topic",
            "quality": "Quality rating",
            "review_status": "Review status",
        },
    ),
    EntityTypeDef(
        type_id="knowledge_base", title="Knowledge Base", icon="📦",
        description="Researched topics and facts.",
        owner_module="reflections/modes/learn",
        index_in_prompt=True,
        feed=FeedConfig(enabled=True, event_types=("learn_done", "learn_live"),
            on_transition=(
                ("executing", "done", "learn_done"),
            )),
        descriptor=DescriptorConfig(
            tags=("knowledge", "fact", "research"),
            tag_sources=("data.topic", "data.category", "data.source_url"),
            short_template="{title} — {data.source_url}",
            full_template="{title}\n{data.summary}\nSource: {data.source_url}\nCategory: {data.category}",
            content_fields=("data.summary", "data.content"),
        ),
        schema={
            "topic": "Topic", "source_url": "Source URL",
            "summary": "Summary", "category": "Category",
            "quality": "Quality rating",
        },
    ),
    EntityTypeDef(
        type_id="skills", title="Skills", icon="🧠",
        description="Acquired skills and solution patterns.",
        owner_module="skill_manager",
        index_in_prompt=True,
        feed=FeedConfig(enabled=True, event_types=("skill_learned",),
            on_add_event="skill_learned"),
        has_seed_data=True,
        descriptor=DescriptorConfig(
            tags=("skill", "pattern", "ability"),
            tag_sources=("data.skill_type", "data.trigger_keywords"),
            short_template="{title} ({data.skill_type})",
            full_template=(
                "{title}\nType: {data.skill_type}\nTriggers: {data.trigger_keywords}\n"
                "Tools: {data.tools_required}"
            ),
        ),
        schema={
            "skill_type": "Type of skill",
            "trigger_keywords": "Keywords that trigger this skill",
            "tools_required": "Required tools",
        },
    ),
    EntityTypeDef(
        type_id="failure_lessons", title="Failure Lessons", icon="❌",
        description="Lessons from tool calling errors.",
        owner_module="error_learner",
        index_in_prompt=True,
        descriptor=DescriptorConfig(
            tags=("error", "lesson", "failure"),
            tag_sources=("data.tool",),
            short_template="❌ {title} ({data.tool})",
            full_template="❌ {title}\nTool: {data.tool}\nError: {data.error}\nResolution: {data.resolution}",
            content_fields=("data.error", "data.resolution"),
        ),
        schema={
            "tool": "Tool name", "error": "Error text",
            "resolution": "How it was resolved",
        },
    ),
    EntityTypeDef(
        type_id="user_requests", title="User Requests", icon="❓",
        description="Questions requiring user response.",
        owner_module="reflections/engine",
        feed=FeedConfig(enabled=True, event_types=("user_request", "user_answer"),
            on_add_event="user_request"),
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("request", "question", "user"),
            short_template="❓ {title} ({data.status})",
            full_template="❓ {title}\nStatus: {data.status}\nQuestion: {data.question}",
            content_fields=("data.question", "data.response"),
        ),
        schema={
            "question": "Question text",
            "status": "pending/answered",
            "response": "User's response",
        },
    ),

    # ─── Dynamic: Resources ───

    EntityTypeDef(
        type_id="resources", title="Resources", icon="🔗",
        description="Connected services, accounts and content sources.",
        owner_module="reflections/engine",
        index_in_prompt=True,
        has_seed_data=True,
        descriptor=DescriptorConfig(
            tags=("resource", "service", "account"),
            tag_sources=("data.domain", "data.service_type"),
            short_template="🔗 {title} ({data.service_type})",
            full_template=(
                "🔗 {title}\nDomain: {data.domain}\nType: {data.service_type}\n"
                "URL: {data.url}\nInbox: {data.inbox_url}"
            ),
        ),
        schema={
            "domain": "Domain", "service_type": "Service type",
            "url": "URL", "inbox_url": "Inbox/feed URL", "enabled": "Is enabled",
        },
    ),
    EntityTypeDef(
        type_id="repositories", title="Repositories", icon="📦",
        description="Tracked Git repositories.",
        owner_module="reflections/engine",
        index_in_prompt=True,
        has_seed_data=True,
        descriptor=DescriptorConfig(
            tags=("repository", "git", "repo", "code"),
            tag_sources=("data.platform", "data.repo_name"),
            short_template="📦 {data.owner}/{data.repo_name} ({data.platform})",
            full_template="📦 {title}\n{data.platform}: {data.owner}/{data.repo_name}\nURL: {data.url}",
        ),
        schema={
            "platform": "Platform", "owner": "Owner",
            "repo_name": "Repository name", "url": "URL",
        },
    ),

    # ─── Dynamic: Digest ───

    EntityTypeDef(
        type_id="digest", title="Digests", icon="📋",
        description="Collected digests from sources: email, social media, tasks, reflections.",
        owner_module="reflections/modes/digest",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=600, heartbeat_interval=30,
                                  executor="streaming", context_builder="digest",
                                  recovery_requeue=True,
                                  recovery_max_retries=3),
        feed=FeedConfig(enabled=True, event_types=("digest_done", "digest_live"),
            on_transition=(
                ("created", "executing", "digest_live"),
                ("executing", "done", "digest_done"),
            )),
        descriptor=DescriptorConfig(
            tags=("digest", "summary", "news", "overview"),
            tag_sources=("data.period",),
            short_template="📋 {title} ({data.period})",
            full_template="📋 {title}\nPeriod: {data.period}\n{data.summary}",
            content_fields=("description", "data.summary"),
        ),
        schema={
            "period": "Time period", "summary": "Summary",
            "screenshots": "Screenshots list",
        },
    ),
    EntityTypeDef(
        type_id="self_reviews", title="Visual Self-Review", icon="🔍",
        description="Automatic GUI reviews via screenshots.",
        owner_module="reflections/modes/self_review",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=300, heartbeat_interval=15,
                                  executor="streaming", context_builder="self_review",
                                  recovery_requeue=True,
                                  recovery_max_retries=2),
        feed=FeedConfig(enabled=True, event_types=("review_created", "review_done"),
            on_add_event="review_created",
            on_transition=(
                ("created", "executing", "review_created"),
                ("executing", "done", "review_done"),
            )),
        descriptor=DescriptorConfig(
            tags=("review", "gui", "self-review", "screenshot"),
            short_template="🔍 {title} [{data.review_type}]",
            full_template="🔍 {title}\nType: {data.review_type}\nIssues: {data.issues}",
            content_fields=("description", "data.suggestions"),
        ),
        schema={
            "review_type": "Review type",
            "issues": "Found issues", "suggestions": "Suggestions",
        },
    ),

    # ─── Dynamic: Resource Intelligence ───

    EntityTypeDef(
        type_id="resource_profiles", title="Resource Profiles", icon="🧭",
        description="Sub-resource profiles and API access.",
        owner_module="reflections/modes/learn",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("profile", "resource", "api"),
            tag_sources=("data.domain",),
            short_template="🧭 {title} ({data.domain})",
            full_template="🧭 {title}\nDomain: {data.domain}\nStatus: {data.status}\nResource: {data.resource_ref}",
        ),
        schema={
            "resource_ref": "Resource reference",
            "domain": "Domain", "status": "Status",
        },
    ),
    EntityTypeDef(
        type_id="resource_observations", title="Resource Observations", icon="📥",
        description="Observations and events from resources.",
        owner_module="reflections/modes/learn",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("observation", "resource", "event"),
            tag_sources=("data.observation_type", "data.resource_ref"),
            short_template="📥 {title} [{data.observation_type}]",
            full_template="📥 {title}\nType: {data.observation_type}\nResource: {data.resource_ref}\n{data.summary}",
            content_fields=("data.summary",),
        ),
        schema={
            "resource_ref": "Resource reference",
            "observation_type": "Type", "summary": "Summary",
        },
    ),
    EntityTypeDef(
        type_id="observations", title="Observations", icon="👁",
        description="Runtime observations from recovery and execution loops.",
        owner_module="resource_recovery",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("observation", "runtime", "recovery"),
            tag_sources=(
                "data.verdict", "data.step_type", "data.capability_id",
            ),
            short_template="👁 {title} [{data.verdict}]",
                full_template=(
                    "👁 {title}\nVerdict: {data.verdict}\n"
                    "Capability: {data.capability_id}\nStep: {data.step_type}"
                ),
            content_fields=("description",),
        ),
        schema={
            "resource_id": "Resource id",
            "access_point_id": "Access point",
            "capability_id": "Capability",
            "recipe_id": "Recipe",
            "step_id": "Step",
            "step_type": "Step type",
            "verdict": "Verdict",
            "recovery_outcome": "Recovery outcome",
        },
    ),
    EntityTypeDef(
        type_id="study_runs", title="Study Runs", icon="🧪",
        description="Structured outputs of runtime and study passes.",
        owner_module="reflections/modes/learn",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("study", "run", "analysis"),
            tag_sources=("data.study_type", "data.mode"),
            short_template="🧪 {title} [{data.study_type}]",
            full_template=(
                "🧪 {title}\nType: {data.study_type}\nMode: {data.mode}\n"
                "Status: {data.status}\n{data.summary}"
            ),
            content_fields=("data.summary",),
        ),
        schema={
            "study_type": "Study type",
            "mode": "Producer mode",
            "status": "Status",
            "summary": "Summary",
        },
    ),
    EntityTypeDef(
        type_id="control_primitives", title="Control Primitives", icon="🕹",
        description="Learned reusable recovery and control actions.",
        owner_module="reflections/modes/resource_learn",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("control", "primitive", "recovery"),
            tag_sources=("data.primitive_action", "data.blocker_kind", "data.step_type", "data.primitive_kind"),
            short_template="🕹 {title} [{data.status}]",
            full_template=(
                "🕹 {title}\nAction: {data.primitive_action}\n"
                "Blocker: {data.blocker_kind}\nStep: {data.step_type}\n{data.summary}"
            ),
            content_fields=("data.summary",),
        ),
        schema={
            "primitive_action": "Primitive action (legacy)",
            "blocker_kind": "Blocker kind (legacy)",
            "step_type": "Step type (legacy)",
            "status": "Status",
            "summary": "Summary",
            # RG-5 fields:
            "primitive_id": "Stable primitive id (signature) — RG-5",
            "primitive_kind": (
                "Primitive kind: tap_xy | swipe | dom_click | dom_fill | hotkey | "
                "shell_cmd | relay_unlock | wake_screen | open_app | adb_shell | ... — RG-5"
            ),
            "belongs_to_node_id": "FK → resource_nodes (device/application/website) — RG-5",
            "belongs_to_surface_id": "Optional FK → surfaces (если primitive surface-specific) — RG-5",
            "args_schema": "JSON Schema-like dict {arg_name: {type, required, description}} — RG-5",
            "executor_ref": "Executor reference {plugin: 'satellite_explore', action: 'tap_xy'} — RG-5",
            "signature": "Dedup signature: f'{kind}:{belongs}[:{disc}]' — RG-5",
            # RG-7 lifecycle:
            "last_verified_at": "ISO timestamp of last successful verification — RG-7",
            "lifecycle_state": "Lifecycle state: fresh|stale|suspect|broken|inactive|tombstoned|purged — RG-7",
            "pinned": "If true, GC never demotes/removes this entry — RG-7",
        },
    ),
    EntityTypeDef(
        type_id="recipes", title="Recipes", icon="📜",
        description="Composed sequences of control primitives for typical paths — RG-5.",
        owner_module="primitive_library",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("control", "recipe", "composition"),
            tag_sources=("data.recipe_kind", "data.status"),
            short_template="📜 {title} [{data.status}]",
            full_template=(
                "📜 {title}\nKind: {data.recipe_kind}\n"
                "Steps: {data.step_count}\n{data.summary}"
            ),
            content_fields=("data.summary",),
        ),
        schema={
            "recipe_id": "Stable recipe id (signature)",
            "recipe_kind": (
                "Recipe kind: unlock | open_app | navigate | system_action | composed"
            ),
            "belongs_to_node_id": "FK → resource_nodes (typically device or application)",
            "from_surface_id": "Optional starting surface",
            "to_surface_id": "Optional destination surface",
            "steps": (
                "List of step dicts: "
                "[{primitive_id, args, on_failure, optional}] — executed sequentially"
            ),
            "step_count": "Cached len(steps) for templates",
            "status": "Status: active | broken | deprecated",
            "summary": "Human-readable summary",
            "first_seen": "ISO timestamp", "last_seen": "ISO timestamp",
            "attempts": "Counter — execution attempts",
            "successes": "Counter — successful executions",
            # RG-7 lifecycle:
            "last_verified_at": "ISO timestamp of last successful verification — RG-7",
            "lifecycle_state": "Lifecycle state: fresh|stale|suspect|broken|inactive|tombstoned|purged — RG-7",
            "pinned": "If true, GC never demotes/removes this entry — RG-7",
        },
    ),
    EntityTypeDef(
        type_id="resource_capabilities", title="Resource Capabilities", icon="🧩",
        description="Learned capability profiles derived from runtime observations.",
        owner_module="reflections/modes/resource_learn",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("resource", "capability", "runtime"),
            tag_sources=("data.capability_id", "data.status"),
            short_template="🧩 {title} [{data.status}]",
            full_template="🧩 {title}\nCapability: {data.capability_id}\nStatus: {data.status}\n{data.summary}",
            content_fields=("data.summary",),
        ),
        schema={
            "capability_id": "Capability id (signature)",
            "status": "Status",
            "summary": "Summary",
            "effect_failure_rate": "Effect failure rate",
            "controlled_fail_rate": "Controlled fail rate",
            # RG-6 fields:
            "goal_aliases": "List of NL phrases for intent matching — RG-6",
            "target_node_filter": (
                "JSON filter dict {node_kind, normalized_key, parent_node_id, ...} "
                "for selecting target nodes — RG-6"
            ),
            "start_surface_kinds": (
                "List of surface_kind values where this capability can be initiated — RG-6"
            ),
            "recipe_refs": "List of recipe_id this capability composes — RG-6",
            "composed_of": "List of capability_id (sub-capabilities) — RG-6",
            "signature": "Dedup signature == capability_id — RG-6",
        },
    ),
    EntityTypeDef(
        type_id="resource_nodes", title="Resource Nodes", icon="🕸",
        description="Graph-ready resource node candidates derived from runtime observations.",
        owner_module="reflections/modes/resource_learn",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("resource", "node", "runtime"),
            tag_sources=("data.resource_id", "data.status"),
            short_template="🕸 {title} [{data.status}]",
            full_template="🕸 {title}\nResource: {data.resource_id}\nStatus: {data.status}\n{data.summary}",
            content_fields=("data.summary",),
        ),
        schema={
            "node_id": "Node id",
            "node_kind": "Node kind: device|application|account|service|website|workspace|surface",
            "resource_id": "Resource id",
            "target_ref": "Target ref",
            "target_id": "Target id",
            "status": "Status",
            "summary": "Summary",
            "success_rate": "Success rate",
            "effect_failure_rate": "Effect failure rate",
            "normalized_key": "Stable identity key (canonical form, e.g. lowercased URL or device serial) — RG-1",
            "parent_node_id": "Optional parent node id (e.g. application → device) — RG-1",
            "device_ref": "Optional device reference (host/owner device for this node) — RG-1",
            # RG-7 lifecycle:
            "last_verified_at": "ISO timestamp of last successful verification — RG-7",
            "lifecycle_state": "Lifecycle state: fresh|stale|suspect|broken|inactive|tombstoned|purged — RG-7",
            "pinned": "If true, GC never demotes/removes this entry — RG-7",
        },
    ),
    EntityTypeDef(
        type_id="resource_edges", title="Resource Edges", icon="🪢",
        description="Graph-ready resource edge candidates derived from runtime observations.",
        owner_module="reflections/modes/resource_learn",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("resource", "edge", "runtime"),
            tag_sources=("data.edge_kind", "data.status"),
            short_template="🪢 {title} [{data.status}]",
            full_template="🪢 {title}\nEdge: {data.edge_kind}\nTarget: {data.target_ref}\n{data.summary}",
            content_fields=("data.summary",),
        ),
        schema={
            "source_node_id": "Source node id",
            "target_node_id": "Target node id",
            "edge_kind": (
                "Edge kind: hosts | client_of | signed_in_on | uses_account | "
                "same_logical_resource_as | installed_on | resource_to_surface | "
                "depends_on | blocks_input_to | composed_of | preferred_client_for"
            ),
            "target_ref": "Target ref",
            "status": "Status",
            "summary": "Summary",
            "evidence": "Optional evidence record (source_event, payload digest, ts) — RG-2",
            # RG-7 lifecycle:
            "last_verified_at": "ISO timestamp of last successful verification — RG-7",
            "lifecycle_state": "Lifecycle state: fresh|stale|suspect|broken|inactive|tombstoned|purged — RG-7",
            "pinned": "If true, GC never demotes/removes this entry — RG-7",
        },
    ),
    EntityTypeDef(
        type_id="surfaces", title="Surfaces", icon="🪟",
        description="Concrete UI surfaces (lock, launcher, app screens, web pages) with multichannel fingerprint — RG-4.",
        owner_module="surface_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("resource", "surface", "runtime"),
            tag_sources=("data.surface_kind", "data.status"),
            short_template="🪟 {title} [{data.surface_kind}]",
            full_template=(
                "🪟 {title}\nKind: {data.surface_kind}\n"
                "Belongs to: {data.belongs_to_node_id}\n{data.summary}"
            ),
            content_fields=("data.summary",),
        ),
        schema={
            "surface_id": "Stable surface id (e.g. 'device:huawei:lock')",
            "surface_kind": (
                "Surface kind: lock | launcher | app_main | app_inner | "
                "system_overlay | dialog | web_page"
            ),
            "belongs_to_node_id": "FK → resource_nodes (device/application/website node)",
            "fingerprint": (
                "Multichannel fingerprint dict: "
                "{version, channels: {package, activity, title_pattern, "
                "text_tokens, anchors, ui_tree_hash, visual_embedding_ref, "
                "action_inventory}} — RG-4"
            ),
            "blocks_input_to": (
                "List of node_ids whose input is blocked by this surface; "
                "['*'] means blocks the entire device (lockscreen) — RG-4"
            ),
            "action_inventory": "List of action primitives applicable on this surface — RG-4",
            "status": "Status: active | stale | drift_suspect",
            "summary": "Human-readable summary",
            "first_seen": "ISO timestamp of first observation",
            "last_seen": "ISO timestamp of last observation",
            "surface_confidence": "Rolling visual confidence in [0,1] for this surface fingerprint",
            "reference_screenshots": "FIFO list of up to 5 screenshot paths used as visual references",
            "match_count": "Count of confirming visual matches",
            "mismatch_count": "Count of visual mismatches / drift observations",
            "consecutive_confirmations": "Current streak of confirming observations",
            "consecutive_misses": "Current streak of drift observations",
            "last_visual_verdict": "Latest verification verdict: unknown | confirmed | drift",
            "dynamic_regions": "Optional list of screen regions ignored as highly dynamic",
            "ignore_regions": "Optional list of regions excluded from matching",
            # RG-7 lifecycle:
            "last_verified_at": "ISO timestamp of last successful verification — RG-7",
            "lifecycle_state": "Lifecycle state: fresh|stale|suspect|broken|inactive|tombstoned|purged — RG-7",
            "pinned": "If true, GC never demotes/removes this entry — RG-7",
        },
    ),
    EntityTypeDef(
        type_id="surface_transitions", title="Surface Transitions", icon="↪",
        description="Observed transitions between surfaces (action_primitive_ref → from→to) — RG-4.",
        owner_module="surface_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("resource", "surface", "transition", "runtime"),
            tag_sources=("data.action_primitive_ref",),
            short_template="↪ {data.from_surface_id} → {data.to_surface_id}",
            full_template=(
                "↪ {data.from_surface_id} → {data.to_surface_id}\n"
                "Action: {data.action_primitive_ref}\n{data.summary}"
            ),
            content_fields=("data.summary",),
        ),
        schema={
            "from_surface_id": "Source surface id",
            "to_surface_id": "Destination surface id",
            "action_primitive_ref": "Optional control_primitive id that caused the transition",
            "outcome": "Transition outcome: positive | negative | neutral | unknown",
            "evidence": "Optional evidence record (source_event, ts) — RG-4",
            "attempts": "Counter — number of times this transition was observed",
            "first_seen": "ISO timestamp of first observation",
            "last_seen": "ISO timestamp of last observation",
            "summary": "Human-readable summary",
            # RG-7 lifecycle:
            "last_verified_at": "ISO timestamp of last successful verification — RG-7",
            "lifecycle_state": "Lifecycle state: fresh|stale|suspect|broken|inactive|tombstoned|purged — RG-7",
            "pinned": "If true, GC never demotes/removes this entry — RG-7",
        },
    ),
    EntityTypeDef(
        type_id="memory_tombstones", title="Memory Tombstones", icon="🪦",
        description="Soft-deleted graph entries awaiting purge after grace period — RG-7.",
        owner_module="lifecycle_manager",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "tombstone", "gc"),
            tag_sources=("data.entity_type", "data.reason"),
            short_template="🪦 {data.entity_type}:{data.entry_ref}",
            full_template=(
                "🪦 Tombstoned {data.entity_type}\n"
                "Ref: {data.entry_ref}\nReason: {data.reason}\n"
                "Tombstoned at: {data.tombstoned_at}"
            ),
            content_fields=("data.reason",),
        ),
        schema={
            "entity_type": "Source entity type (e.g. surfaces, resource_nodes)",
            "entry_ref": "Stable identity (signature/node_id/surface_id)",
            "reason": "Why tombstoned: stale_too_long | broken_unrecoverable | manual",
            "tombstoned_at": "ISO timestamp of tombstone creation",
            "purge_after": "ISO timestamp after which entry is eligible for purge",
            "snapshot": "Optional snapshot dict of last data before tombstone",
        },
    ),
    EntityTypeDef(
        type_id="research_topics", title="Research Topics", icon="🧩",
        description="Planned topics for research.",
        owner_module="reflections/modes/learn",
        index_in_prompt=True,
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("research", "topic"),
            tag_sources=("data.area",),
            short_template="🧩 {title} ({data.priority})",
            full_template="🧩 {title}\nArea: {data.area}\nPriority: {data.priority}\nReason: {data.reason}",
            content_fields=("data.reason",),
        ),
        schema={
            "area": "Research area", "priority": "Priority",
            "reason": "Reason for research",
        },
    ),
    EntityTypeDef(
        type_id="behavior_strategies", title="Behavior Strategies", icon="🧠",
        description="Strategic behavior decisions.",
        owner_module="reflections/modes/learn",
        index_in_prompt=True,
        feed=FeedConfig(enabled=True, event_types=("rebalance_done",),
            on_transition=(
                ("executing", "done", "rebalance_done"),
            )),
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("strategy", "behavior"),
            tag_sources=("data.focus_mode",),
            short_template="🧠 {title} ({data.status})",
            full_template="🧠 {title}\nStatus: {data.status}\nFocus: {data.focus_mode}\n{data.rationale}",
            content_fields=("data.rationale",),
        ),
        schema={
            "status": "active/history",
            "focus_mode": "Focus mode", "rationale": "Rationale",
        },
    ),

    # ─── Dynamic: User ───

    EntityTypeDef(
        type_id="reviews", title="Reviews", icon="🔍",
        description="Reviews of reflections and tasks with verdicts.",
        owner_module="reflections/modes/review",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=3600, heartbeat_interval=30,
                                  executor="agent", context_builder="review",
                                  recovery_requeue=True,
                                  recovery_max_retries=3),
        queue=QueueConfig(enabled=True, mode="review", max_completed=100, max_agent_steps=3),
        feed=FeedConfig(enabled=True, event_types=(
            "review_created", "review_start", "review_done",
        ), on_transition=(
            ("created", "executing", "review_start"),
            ("executing", "done", "review_done"),
        ), on_add_event="review_created"),
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("review", "assessment"),
            tag_sources=("data.review_type", "data.target_type"),
            short_template="{title} [{data.review_type}]",
            full_template=(
                "{title}\nType: {data.review_type}\n"
                "Target: {data.target_type}#{data.target_id}\nVerdict: {data.verdict}"
            ),
            content_fields=("description", "data.verdict"),
        ),
        schema={
            "review_type": "Type of review (reflection_review, task_review)",
            "target_id": "ID of reviewed entity",
            "target_type": "Type of reviewed entity (reflection, task)",
            "verdict": "Review verdict text",
            "action_taken": "Action taken (approved, rejected, auto_rejected, task_created)",
            "spawned_task_id": "ID of spawned follow-up task",
            "quality": "Quality rating of reviewed item",
        },
    ),

    EntityTypeDef(
        type_id="user_profile", title="User Profile", icon="👤",
        description="User profile and preferences.",
        owner_module="resource_connector",
        index_in_prompt=True,
        has_seed_data=True,
        descriptor=DescriptorConfig(
            tags=("user", "profile"),
            short_template="👤 {title}",
            full_template="👤 {title}\nCountry: {data.country}\nLocale: {data.locale}\nTimezone: {data.timezone}",
        ),
        schema={
            "country": "Country", "locale": "Locale",
            "timezone": "Timezone",
        },
    ),
    EntityTypeDef(
        type_id="login_sequences", title="Login Sequence Cache", icon="🔐",
        description="Authorization step cache for resources.",
        owner_module="resource_connector",
        descriptor=DescriptorConfig(
            tags=("login", "auth"),
            tag_sources=("data.domain",),
            short_template="🔐 {title} ({data.domain})",
        ),
        schema={"domain": "Domain"},
    ),

    # ── Chat as Entity (Phase C2) ──

    EntityTypeDef(
        type_id="user_message", title="User Messages", icon="💬",
        description="User messages in chat sessions.",
        owner_module="chat_store",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=False, initial_status="done"),
        feed=FeedConfig(
            enabled=True,
            event_types=("user_message",),
            on_add_event="user_message",
        ),
        descriptor=DescriptorConfig(
            tags=("chat", "message", "user"),
            auto_tags=True,
            tag_sources=("data.channel",),
            short_template="{title}",
            full_template="{title}\nChannel: {data.channel}\nSession: {data.session_id}",
            content_fields=("description",),
        ),
        schema={
            "channel": "Source channel (gui, telegram, email, ...)",
            "channel_message_id": "Channel-native message ID",
            "session_id": "Session identifier (sess_YYYY_MM_DD_NNN)",
            "keywords": "Auto-extracted keywords",
            "context_refs": "Referenced entity IDs",
            "relay_route": "Sangha relay route",
        },
    ),
    EntityTypeDef(
        type_id="koan_response", title="Koan Responses", icon="🤖",
        description="Koan responses to user messages.",
        owner_module="chat_store",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=False, initial_status="done"),
        feed=FeedConfig(
            enabled=True,
            event_types=("koan_response", "koan_response_start", "koan_response_done"),
            on_transition=(
                ("created", "executing", "koan_response_start"),
                ("executing", "done", "koan_response_done"),
                ("executing", "failed", "koan_response"),
            ),
        ),
        descriptor=DescriptorConfig(
            tags=("response", "koan", "chat"),
            auto_tags=True,
            tag_sources=("data.channel", "data.tools_used"),
            short_template="{title}",
            full_template="{title}\nSession: {data.session_id}\nSteps: {data.steps}\nTools: {data.tools_used}",
            content_fields=("description", "data.context_summary"),
        ),
        schema={
            "channel": "Target channel (gui, telegram, email, ...)",
            "session_id": "Session identifier",
            "used_entities": "Entity IDs referenced during response",
            "steps": "Number of agent steps taken",
            "tools_used": "Comma-separated list of tools used",
            "context_summary": "Summary of context used",
            "relay_route": "Sangha relay route",
        },
    ),

    # ─── M1: Messenger Channels ───

    EntityTypeDef(
        type_id="channel", title="Каналы", icon="💬",
        description="Messenger-каналы: Koan, люди, ресурсы, сервисы, другие Koan.",
        owner_module="channels.store",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=False, initial_status="done"),
        feed=FeedConfig(
            enabled=True,
            event_types=("channel_registered", "channel_updated"),
            on_add_event="channel_registered",
        ),
        descriptor=DescriptorConfig(
            tags=("channel", "messenger"),
            auto_tags=True,
            tag_sources=("data.category", "data.adapter"),
            short_template="{title} [{data.category}]",
            full_template="{title}\nKey: {data.channel_key}\nCategory: {data.category}\nAdapter: {data.adapter}",
            content_fields=("description",),
        ),
        schema={
            "channel_key": "Stable identifier (e.g. koan:self, email:inbox, matrix:!room:server)",
            "category": "One of: koan, people, resources, services, koans",
            "adapter": "Adapter name providing runtime I/O",
            "icon": "Display icon (emoji or URL)",
            "pinned": "Whether the channel is pinned at the top",
            "sort_weight": "Manual sort priority (higher first)",
            "unread": "Cached unread message counter",
            "last_message_id": "Entity ID of the last message",
            "last_message_at": "Timestamp of the last message",
            "last_message_preview": "Short preview of the last message",
            "subchannel_count": "Cached number of nested subchannels",
            "subchannels_synced_at": "Timestamp of the last subchannel sync",
            "metadata": "Adapter-specific extra data",
        },
    ),
    EntityTypeDef(
        type_id="subchannel", title="Подканалы", icon="🪄",
        description="Вложенные каналы внутри root-channel: папки, группы, каналы, DM.",
        owner_module="channels.store",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=False, initial_status="done"),
        feed=FeedConfig(
            enabled=True,
            event_types=("subchannel_registered", "subchannel_updated"),
            on_add_event="subchannel_registered",
        ),
        descriptor=DescriptorConfig(
            tags=("subchannel", "messenger"),
            auto_tags=True,
            tag_sources=("data.kind", "data.adapter", "data.parent_channel_key"),
            short_template="{title} [{data.kind}]",
            full_template=(
                "{title}\nKey: {data.channel_key}\nParent: {data.parent_channel_key}\n"
                "Adapter: {data.adapter}"
            ),
            content_fields=("description",),
        ),
        schema={
            "channel_key": "Stable identifier of the nested channel",
            "parent_channel_id": "Parent channel entity ID",
            "parent_channel_key": "Parent root channel key",
            "category": "Inherited root category",
            "adapter": "Adapter name providing runtime I/O",
            "icon": "Display icon (emoji or URL)",
            "kind": "folder | group | channel | dm | bot | label",
            "is_admin": "Whether the user has admin rights in this subchannel",
            "is_readonly": "Whether outgoing actions are disabled here",
            "pinned": "Whether the subchannel is pinned under its root channel",
            "sort_weight": "Manual sort priority (higher first)",
            "unread": "Cached unread message counter",
            "last_message_id": "Entity ID of the last message",
            "last_message_at": "Timestamp of the last message",
            "last_message_preview": "Short preview of the last message",
            "capabilities": "Resolved capability map for this subchannel",
            "metadata": "Adapter-specific extra data",
        },
    ),
    EntityTypeDef(
        type_id="channel_message", title="Сообщения каналов", icon="✉️",
        description="Сообщения внутри messenger-каналов.",
        owner_module="channels.store",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=False, initial_status="done"),
        feed=FeedConfig(
            enabled=True,
            event_types=("channel_message_new",),
            on_add_event="channel_message_new",
        ),
        descriptor=DescriptorConfig(
            tags=("channel", "message"),
            auto_tags=True,
            tag_sources=("data.channel_key", "data.direction"),
            short_template="{title}",
            full_template="{title}\nChannel: {data.channel_key}\nDirection: {data.direction}\nSender: {data.sender}",
            content_fields=("description",),
        ),
        schema={
            "channel_key": "Parent channel identifier",
            "channel_id": "Parent channel entity ID",
            "direction": "in | out | sys",
            "sender": "Sender identifier (user/handle/email)",
            "external_id": "Channel-native message ID (for dedup)",
            "received_at": "Unix timestamp of receipt",
            "attachments": "List of {name, type, url, size} dicts",
            "reply_to": "external_id of the message being replied to",
            "read": "Whether the message was marked as read",
            "metadata": "Channel-specific extra data",
        },
    ),
    EntityTypeDef(
        type_id="subchannel_watch", title="Правила отслеживания подканалов", icon="👁️",
        description="Фильтры по участникам и ключевым словам для входящих событий в подканалах.",
        owner_module="reflections.modes.channel_sync",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=False, initial_status="done"),
        feed=FeedConfig(
            enabled=True,
            event_types=("subchannel_watch_added", "subchannel_watch_updated"),
            on_add_event="subchannel_watch_added",
        ),
        descriptor=DescriptorConfig(
            tags=("watch", "channel", "filter"),
            auto_tags=True,
            tag_sources=("data.channel_key", "data.user_pattern", "data.keyword_pattern"),
            short_template="{title} [{data.channel_key}]",
            full_template=(
                "{title}\nChannel: {data.channel_key}\nUser: {data.user_pattern}\n"
                "Keyword: {data.keyword_pattern}"
            ),
            content_fields=("description",),
        ),
        schema={
            "channel_key": "Subchannel key to monitor",
            "user_pattern": "Case-insensitive sender/user substring to match",
            "keyword_pattern": "Case-insensitive keyword substring to match in text/subject/body",
            "match_fields": "Optional list of event fields to search for keyword_pattern",
            "enabled": "Whether the watch rule is active",
            "hits_count": "How many times the rule matched",
            "last_hit_at": "Unix timestamp of the latest match",
            "last_hit_preview": "Short preview of the latest matched event",
            "notify_level": "info | important | critical",
            "metadata": "Adapter-specific extra data",
        },
    ),

    # ─── Sangha: Inter-agent Communication (Phase L) ───

    EntityTypeDef(
        type_id="relay_connection", title="Relay Connections", icon="🔗",
        description="Active connections with other Koan instances via relay.",
        owner_module="koan_crypto",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=600),
        feed=FeedConfig(enabled=True, event_types=(
            "relay_connected", "relay_disconnected",
        ), on_transition=(
            ("created", "executing", "relay_connected"),
            ("executing", "done", "relay_disconnected"),
        )),
        descriptor=DescriptorConfig(
            tags=("relay", "connection", "sangha", "p2p"),
            tag_sources=("data.relay_url",),
            short_template="🔗 {title} [{data.status}]",
            full_template=(
                "🔗 {title}\nRelay: {data.relay_url}\n"
                "Remote: {data.remote_instance_id}\nStatus: {data.status}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "remote_instance_id": "Remote Koan instance ID",
            "remote_pubkey": "Remote public key hex",
            "relay_url": "Relay server URL",
            "status": "connected / disconnected / error",
            "last_ping": "Last ping timestamp",
            "latency_ms": "Connection latency in ms",
        },
    ),
    EntityTypeDef(
        type_id="external_profile", title="External Agent Profiles", icon="🪪",
        description="Profiles and public keys of external Koan agents.",
        owner_module="koan_crypto",
        contour="subconscious",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("profile", "agent", "external", "sangha", "trust"),
            tag_sources=("data.display_name", "data.trust_level"),
            short_template="🪪 {data.display_name} [trust:{data.trust_level}]",
            full_template=(
                "🪪 {title}\nName: {data.display_name}\nTrust: {data.trust_level}\n"
                "Capabilities: {data.capabilities}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "remote_instance_id": "Remote Koan instance ID",
            "public_key": "Remote public key hex",
            "display_name": "Human-readable name",
            "capabilities": "Advertised capabilities list",
            "trust_level": "none / low / medium / high",
            "first_seen": "First contact timestamp",
            "last_seen": "Last contact timestamp",
        },
    ),
    EntityTypeDef(
        type_id="inter_agent_message", title="Inter-Agent Messages", icon="📨",
        description="Messages between Koan instances.",
        owner_module="koan_crypto",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=300,
                                  recovery_requeue=True,
                                  recovery_max_retries=2),
        feed=FeedConfig(enabled=True, event_types=(
            "agent_msg_received", "agent_msg_sent",
        ), on_add_event="agent_msg_received"),
        descriptor=DescriptorConfig(
            tags=("inter-agent", "message", "sangha"),
            short_template="{title} [{data.message_type}]",
            full_template="{title}\nType: {data.message_type}\nFrom: {data.sender_id}\nTo: {data.recipient_id}",
            content_fields=("description",),
        ),
        schema={
            "sender_id": "Sender instance ID",
            "recipient_id": "Recipient instance ID",
            "message_type": "Protocol message type",
            "direction": "inbound / outbound",
            "signature": "Message signature hex",
            "envelope_json": "Full protocol envelope JSON",
        },
    ),
    EntityTypeDef(
        type_id="negotiation", title="Negotiations", icon="🤝",
        description="Negotiation sessions between agents (handshake, skill exchange).",
        owner_module="koan_crypto",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=600),
        descriptor=DescriptorConfig(
            tags=("negotiation", "handshake", "sangha"),
            tag_sources=("data.negotiation_type",),
            short_template="🤝 {title} [{data.negotiation_type}]",
            full_template=(
                "🤝 {title}\nType: {data.negotiation_type}\n"
                "Remote: {data.remote_instance_id}\nState: {data.state}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "negotiation_type": "handshake / skill_exchange / sync",
            "remote_instance_id": "Remote Koan instance ID",
            "state": "initiated / in_progress / accepted / rejected / expired",
            "rounds": "Number of negotiation rounds",
            "outcome": "Final outcome description",
        },
    ),

    # ─── Robotics (Phase M) ───

    EntityTypeDef(
        type_id="robot_device", title="Robot Devices", icon="🤖",
        description="Connected robotic devices and IoT devices.",
        owner_module="intent_interpreter",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=120),
        feed=FeedConfig(enabled=True, event_types=(
            "device_connected", "device_disconnected",
        ), on_add_event="device_connected"),
        descriptor=DescriptorConfig(
            tags=("robot", "device", "iot"),
            tag_sources=("data.device_type", "data.protocol"),
            short_template="🤖 {title} [{data.device_type}] {data.status}",
            full_template=(
                "🤖 {title}\nType: {data.device_type}\nProtocol: {data.protocol}\n"
                "Address: {data.address}\nStatus: {data.status}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "device_type": "Device type (arm, rover, drone, sensor, ...)",
            "protocol": "Communication protocol (serial, mqtt, http, grpc)",
            "address": "Device address / endpoint",
            "capabilities": "List of device capabilities",
            "status": "online / offline / error",
            "firmware_version": "Firmware version string",
        },
    ),
    EntityTypeDef(
        type_id="robot_command", title="Robot Commands", icon="🎮",
        description="Commands sent to devices.",
        owner_module="intent_interpreter",
        contour="conscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=60, heartbeat_interval=5,
                                  executor="agent", context_builder="robot_command",
                                  recovery_requeue=True,
                                  recovery_max_retries=2),
        feed=FeedConfig(enabled=True, event_types=(
            "command_sent", "command_done", "command_failed",
        ), on_transition=(
            ("created", "executing", "command_sent"),
            ("executing", "done", "command_done"),
            ("executing", "failed", "command_failed"),
        )),
        descriptor=DescriptorConfig(
            tags=("command", "robot", "device"),
            tag_sources=("data.command_type",),
            short_template="🎮 {title} [{data.command_type}]",
            full_template=(
                "🎮 {title}\nТип: {data.command_type}\nDevice: {data.device_id}\n"
                "Duration: {data.duration_ms}ms"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "device_id": "Target device entity ID",
            "command_type": "move / rotate / sense / custom",
            "parameters": "Command parameters JSON",
            "result": "Command execution result",
            "duration_ms": "Execution duration in ms",
        },
    ),
    EntityTypeDef(
        type_id="robot_network", title="Robot Networks", icon="🌐",
        description="Device networks and groups.",
        owner_module="intent_interpreter",
        descriptor=DescriptorConfig(
            tags=("network", "robot", "topology"),
            tag_sources=("data.topology",),
            short_template="🌐 {title} [{data.topology}]",
            full_template="🌐 {title}\nTopology: {data.topology}\nDevices: {data.device_ids}",
            content_fields=("description", "data"),
        ),
        schema={
            "network_name": "Network identifier",
            "device_ids": "List of device entity IDs",
            "topology": "star / mesh / chain",
            "coordinator_id": "Coordinator device ID",
        },
    ),

    # ─── Satellite (Phase N) ───

    EntityTypeDef(
        type_id="satellite_device", title="Satellite Devices", icon="📱",
        description="Paired devices (phones, tablets, Raspberry Pi).",
        owner_module="satellite_pairing",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created"),
        feed=FeedConfig(enabled=True, event_types=(
            "satellite_paired", "satellite_unpaired",
        ), on_add_event="satellite_paired"),
        descriptor=DescriptorConfig(
            tags=("satellite", "device", "pairing"),
            tag_sources=("data.device_type", "data.device_name"),
            short_template="📱 {data.device_name} [{data.device_type}] {data.status}",
            full_template=(
                "📱 {title}\nDevice: {data.device_name}\nType: {data.device_type}\n"
                "OS: {data.os_info}\nStatus: {data.status}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "device_name": "Device name",
            "device_type": "phone / tablet / pi / desktop / other",
            "pairing_code": "Pairing code (hashed)",
            "os_info": "Device OS info",
            "capabilities": "Device capabilities (camera, mic, gps, ...)",
            "last_sync": "Last sync timestamp",
            "status": "paired / syncing / offline",
        },
    ),
    EntityTypeDef(
        type_id="satellite_sync", title="Satellite Syncs", icon="🔄",
        description="Data sync records with satellite devices.",
        owner_module="satellite_pairing",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=300,
                                  recovery_requeue=True,
                                  recovery_max_retries=2),
        descriptor=DescriptorConfig(
            tags=("sync", "satellite", "data"),
            tag_sources=("data.sync_type", "data.direction"),
            short_template="🔄 {title} [{data.sync_type}] {data.direction}",
            full_template=(
                "🔄 {title}\nType: {data.sync_type}\nDirection: {data.direction}\n"
                "Synced: {data.items_synced}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "device_id": "Satellite device entity ID",
            "sync_type": "full / incremental / selective",
            "direction": "push / pull / bidirectional",
            "entity_types": "Synced entity type IDs",
            "items_synced": "Number of items synced",
            "duration_ms": "Sync duration in ms",
            "errors": "Sync errors if any",
        },
    ),
    EntityTypeDef(
        type_id="satellite_task", title="Satellite Tasks", icon="📋",
        description="Tasks delegated to/from satellite devices.",
        owner_module="satellite_pairing",
        contour="subconscious",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=600, heartbeat_interval=30,
                                  executor="agent", context_builder="task",
                                  recovery_requeue=True,
                                  recovery_max_retries=3),
        queue=QueueConfig(enabled=True, mode="task", max_concurrent=3, max_agent_steps=30),
        feed=FeedConfig(enabled=True, event_types=(
            "satellite_task_created", "satellite_task_done",
        ), on_transition=(
            ("created", "executing", "satellite_task_created"),
            ("executing", "done", "satellite_task_done"),
        )),
        descriptor=DescriptorConfig(
            tags=("task", "satellite", "delegation"),
            tag_sources=("data.task_type", "data.direction"),
            short_template="📋 {title} [{data.task_type}] {data.direction}",
            full_template="📋 {title}\nType: {data.task_type}\nDirection: {data.direction}\nDevice: {data.device_id}",
            content_fields=("description", "data"),
        ),
        schema={
            "device_id": "Source/target satellite device ID",
            "direction": "to_satellite / from_satellite",
            "task_type": "capture / upload / process / notify",
            "payload": "Task payload JSON",
            "result": "Task result JSON",
        },
    ),
    EntityTypeDef(
        type_id="device_knowledge", title="Device Knowledge", icon="🗺️",
        description="Accumulated knowledge about devices: screen maps, app locations, navigation paths, properties.",
        owner_module="base_plugins/satellite_explore",
        contour="conscious",
        index_in_prompt=True,
        feed=FeedConfig(enabled=True, event_types=(
            "device_explored", "device_knowledge_updated",
        ), on_add_event="device_explored"),
        descriptor=DescriptorConfig(
            tags=("device", "knowledge", "satellite", "phone", "map"),
            tag_sources=("data.device_name", "data.device_hint", "data.exploration_status"),
            short_template="🗺️ {data.device_name} [{data.exploration_status}] — {data.total_screens} screens",
            full_template=(
                "🗺️ {title}\nDevice: {data.device_name}\nScreens: {data.total_screens}\n"
                "Status: {data.exploration_status}\nResolution: {data.resolution}\n"
                "OS: {data.os_info}\nLast explored: {data.last_explored}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "device_hint": "Device hint used for matching (телефон, планшет, etc.)",
            "device_name": "Full device name (e.g. Huawei MAO-LX9N)",
            "device_id": "Relay device ID",
            "total_screens": "Number of home screens discovered",
            "resolution": "Screen resolution (e.g. 1080x2388)",
            "os_info": "OS and version info",
            "pin": "Device unlock PIN",
            "exploration_status": "never / partial / complete",
            "last_explored": "ISO timestamp of last full exploration",
        },
    ),

    # ─── Stage E: Entity Unification ───

    EntityTypeDef(
        type_id="plugins", title="Plugins", icon="🔌",
        description="Loaded plugins with metadata, layer info, and call stats.",
        builtin=True, owner_module="tools/plugin_loader",
        feed=FeedConfig(enabled=True, event_types=(
            "plugin_loaded", "plugin_created", "plugin_edited", "plugin_removed",
        ), on_add_event="plugin_loaded"),
        descriptor=DescriptorConfig(
            tags=("plugin", "tool", "extension"),
            tag_sources=("data.layer", "data.tags"),
            short_template="🔌 {title} [{data.layer}]",
            full_template="🔌 {title}\nLayer: {data.layer}\n{description}\nCalls: {data.call_count}",
            content_fields=("description", "data"),
        ),
        schema={
            "layer": "Plugin layer: base / extension",
            "filename": "Source file name",
            "path": "Full path to plugin file",
            "args": "Plugin arguments specification (JSON)",
            "tags": "Plugin search tags",
            "call_count": "Total number of calls",
            "last_called": "Timestamp of last call",
            "has_instruction": "Whether .md instruction file exists",
            "has_base": "Whether base layer version exists",
        },
    ),
    EntityTypeDef(
        type_id="projects", title="Projects", icon="📁",
        description="Managed projects with status tracking and file counts.",
        builtin=True, owner_module="project_registry",
        feed=FeedConfig(enabled=True, event_types=(
            "project_created", "project_done", "project_failed",
        ), on_add_event="project_created"),
        descriptor=DescriptorConfig(
            tags=("project", "workspace", "code"),
            tag_sources=("data.status",),
            short_template="📁 {title} [{data.status}]",
            full_template="📁 {title}\nStatus: {data.status}\nTask: {description}\nFiles: {data.file_count}",
            content_fields=("description", "data"),
        ),
        schema={
            "status": "Project status: creating / done / failed / orphan",
            "task": "Original task description",
            "path": "Project directory path",
            "file_count": "Number of files in project",
            "subtasks_total": "Total subtasks",
            "subtasks_done": "Completed subtasks",
        },
    ),
    EntityTypeDef(
        type_id="context_queue", title="Context Processing Queue", icon="🔄",
        description="Queue of context entries awaiting background processing.",
        owner_module="context_processor",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=600, heartbeat_interval=30,
                                  executor="streaming", context_builder="context_process",
                                  recovery_requeue=True,
                                  recovery_max_retries=3),
        queue=QueueConfig(enabled=True, mode="context_process", max_concurrent=1),
        descriptor=DescriptorConfig(
            tags=("context", "queue", "processing"),
            short_template="🔄 {title}",
            full_template="🔄 {title}\n{description}",
        ),
        schema={
            "source": "Origin of context entry",
            "content_type": "Type of content (text, code, url, ...)",
            "ctx_store_id": "ID in context store",
            "context_ref": "Reference to parent context",
            "priority": "Priority: high / normal / low",
        },
    ),
    EntityTypeDef(
        type_id="research_queue", title="Research Queue", icon="🧭",
        description="Queue of research tasks for resource investigation.",
        owner_module="reflections/modes/research",
        lifecycle=LifecycleConfig(enabled=True, initial_status="created",
                                  stuck_timeout=1800, heartbeat_interval=30,
                                  executor="agent", context_builder="research",
                                  recovery_requeue=True,
                                  recovery_max_retries=2),
        queue=QueueConfig(enabled=True, mode="research", max_concurrent=1),
        descriptor=DescriptorConfig(
            tags=("research", "queue", "investigation"),
            short_template="🧭 {title}",
            full_template="🧭 {title}\n{description}",
        ),
        schema={
            "source": "Origin of research item",
            "resource_ref": "Reference to resource entity",
            "context_ref": "Reference to context",
            "priority": "Priority: high / normal / low",
        },
    ),

    # ─── M5.2: Device Explorer ───

    EntityTypeDef(
        type_id="screen_node", title="Screen Nodes", icon="📱",
        description="Identified screen/view states observed on satellite devices.",
        builtin=True, owner_module="device_explorer",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("screen", "device", "satellite", "navigation"),
            tag_sources=("data.app_package", "data.app_label", "data.device_id"),
            short_template="📱 {title} (visits: {data.visit_count})",
            full_template=(
                "📱 {title}\nApp: {data.app_label} ({data.app_package})\n"
                "Activity: {data.activity_name}\nVisits: {data.visit_count}\n"
                "First seen: {data.first_seen}\nLast seen: {data.last_seen}"
            ),
            content_fields=("description", "data.notes"),
        ),
        schema={
            "screen_hash":   "Perceptual hash identifying this screen layout",
            "app_package":   "Android package name",
            "activity_name": "Android Activity class name",
            "app_label":     "Human-readable app name",
            "visit_count":   "Number of times visited",
            "first_seen":    "ISO-8601 first observation timestamp",
            "last_seen":     "ISO-8601 most recent timestamp",
            "device_id":     "Satellite device ID",
            "tags":          "Semantic tags",
            "notes":         "LLM analysis notes",
        },
    ),
    EntityTypeDef(
        type_id="ui_element", title="UI Elements", icon="🔲",
        description="UI elements (widgets) observed on device screens.",
        builtin=True, owner_module="device_explorer",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("ui", "element", "widget", "device"),
            tag_sources=("data.element_type", "data.app_package"),
            short_template="🔲 {title} (taps: {data.tap_count})",
            full_template=(
                "🔲 {title}\nType: {data.element_type}\nResource: {data.resource_id}\n"
                "Bounds: {data.bounds}\nTaps: {data.tap_count}"
            ),
            content_fields=("description",),
        ),
        schema={
            "screen_hash":   "Hash of parent ScreenNode",
            "app_package":   "Android package name",
            "element_type":  "Widget category (button, text_view, etc.)",
            "resource_id":   "Android resource ID",
            "content_desc":  "Accessibility description",
            "text":          "Visible text label",
            "bounds":        "Bounding box [x1,y1][x2,y2]",
            "tap_count":     "Number of tap interactions",
            "clickable":     "Is the element clickable",
            "device_id":     "Satellite device ID",
        },
    ),
    EntityTypeDef(
        type_id="recorded_action", title="Recorded Actions", icon="⬛",
        description="Raw user interactions captured by the Koan Satellite accessibility service.",
        owner_module="device_explorer",
        feed=FeedConfig(enabled=True, event_types=("action_recorded",),
            on_add_event="action_recorded"),
        descriptor=DescriptorConfig(
            tags=("action", "interaction", "satellite", "device"),
            tag_sources=("data.action_type", "data.app_package", "data.device_id"),
            short_template="⬛ {title}",
            full_template=(
                "⬛ {title}\nType: {data.action_type}\nApp: {data.app_package}\n"
                "Element: {data.element_text}\nTimestamp: {data.timestamp}"
            ),
            content_fields=("description",),
        ),
        schema={
            "action_type":         "Interaction type: tap/swipe/type/etc.",
            "app_package":         "Android package name",
            "activity_name":       "Android Activity class name",
            "screen_hash":         "Screen state hash at time of action",
            "element_type":        "Widget type of target element",
            "element_text":        "Visible text of target element",
            "element_resource_id": "Android resource ID of target",
            "bounds":              "Target element bounds",
            "value":               "Typed text value (blank when sanitized into identifier_sighting metadata)",
            "entered_values_meta": "Redacted classifier metadata for typed values; no raw text is stored here",
            "swipe_direction":     "Swipe direction (up/down/left/right)",
            "session_id":          "Session group ID",
            "sequence_index":      "Index within the session",
            "device_id":           "Satellite device ID",
            "timestamp":           "ISO-8601 action timestamp",
            "outcome":             "Action outcome: positive | negative | neutral | unknown",
            "outcome_reason":      "Why the outcome was assigned",
            "pre_surface_id":      "Surface before the action",
            "post_surface_id":     "Surface inferred after the action",
        },
    ),
    EntityTypeDef(
        type_id="identifier_sighting", title="Identifier Sightings", icon="🪪",
        description="Anonymous redacted identifier sightings emitted by graph ingestion for person resolution.",
        owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("identity", "sighting", "graph"),
            tag_sources=("data.identifier_type", "data.role_hint"),
            short_template="🪪 {title} [{data.identifier_type}]",
            full_template=(
                "🪪 {title}\nType: {data.identifier_type}\nRole: {data.role_hint}\n"
                "Surface: {data.surface_id}\nConfidence: {data.confidence}"
            ),
            content_fields=("description",),
        ),
        schema={
            "identifier_type": "Identifier family: phone | email | handle | card_tail | amount | url | custom",
            "value_redacted": "Human-safe redacted identifier representation",
            "value_hmac": "Stable HMAC-SHA256 hex digest for matching",
            "role_hint": "Optional semantic hint such as recipient or sender",
            "evidence_refs": "Supporting event or observation refs",
            "surface_id": "Surface where the identifier was seen",
            "recorded_action_id": "Originating recorded_action entry id",
            "ts": "Unix timestamp of the sighting",
            "confidence": "Classifier confidence in [0..1]",
            "person_id": "Filled later by person_resolver when matched",
            "pii_ref": "Opaque ref into data/_pii for the raw value",
        },
    ),
    EntityTypeDef(
        type_id="person_profile", title="Person Profiles", icon="👤",
        description="Canonical UGVL person records resolved from identifier and participant evidence.",
        owner_module="ugvl/person_resolver",
        feed=FeedConfig(
            enabled=True,
            event_types=("person_promoted", "person_conflict", "person_archived"),
            on_transition=(
                ("candidate", "confirmed", "person_promoted"),
                ("candidate", "archived", "person_archived"),
                ("confirmed", "conflict", "person_conflict"),
            ),
        ),
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("person", "identity", "ugvl"),
            tag_sources=("data.status", "data.primary_area"),
            short_template="👤 {title} [{data.status}]",
            full_template=(
                "👤 {title}\nStatus: {data.status}\nIdentity confidence: {data.identity_confidence}\n"
                "Importance: {data.importance_score}"
            ),
            content_fields=("description", "data.summary_medium"),
        ),
        schema={
            "status": "candidate | confirmed | conflict | archived | merged",
            "subject_kind": "person | organization | place | group | bot | unknown (default person)",
            "identity_confidence": "Aggregated resolver confidence in [0..1]",
            "importance_score": "Decay-aware importance score in [0..1]",
            "importance_base": "Undecayed importance accumulation before exp decay",
            "importance_last_calc_ts": "Unix timestamp of the last importance recalculation",
            "family_scores": "Per-evidence-family confidence contributions",
            "primary_area": "Optional dominant life area",
            "summary_short": "Short person summary for retrieval",
            "summary_medium": "Medium summary for retrieval",
            "summary_generated_ts": "Unix timestamp of the last person summary refresh",
            "conversation_blacklisted": "If true, person tools/UI must suppress conversation details and supporting facts",
            "merged_into": "When status=merged, points to the canonical survivor person_id",
            "split_from": "When created by split, points to the original conflicting person_id",
            "state_history": "Lifecycle transitions with reasons and evidence refs",
            "voice_fingerprint": "Optional averaged voice fingerprint used for historical speaker backfill",
        },
    ),
    EntityTypeDef(
        type_id="person_policy", title="Person Policies", icon="🛡",
        description="Per-person communication policy for preferred channels, allowed side-effects, and last successful route.",
        owner_module="ugvl/person_policy",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("person", "policy", "ugvl"),
            tag_sources=("data.person_id", "data.status"),
            short_template="🛡 person#{data.person_id}: {data.status}",
            full_template=(
                "🛡 {title}\nPerson: {data.person_id}\nStatus: {data.status}\n"
                "Allowed side-effects: {data.allowed_side_effects}"
            ),
            content_fields=("description",),
        ),
        schema={
            "person_id": "FK -> person_profile",
            "status": "active | disabled | draft",
            "preferred_channels": "Ordered safe channel refs for this person; no raw phone/email/handle values",
            "allowed_side_effects": "Capability policy map or list; send_message defaults to approval_required unless explicitly blocked",
            "last_successful_route": "Most recent safe route summary for a successful side-effect",
            "notes": "Operator-readable rationale; must not contain raw PII",
        },
    ),
    EntityTypeDef(
        type_id="person_identifier", title="Person Identifiers", icon="🔑",
        description="Resolved identifier rows attached to a canonical person profile.",
        owner_module="ugvl/person_resolver",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("person", "identifier", "ugvl"),
            tag_sources=("data.identifier_type",),
            short_template="🔑 {title} [{data.identifier_type}]",
            full_template=(
                "🔑 {title}\nType: {data.identifier_type}\nConfidence: {data.confidence}\n"
                "Person: {data.person_id}"
            ),
            content_fields=("description",),
        ),
        schema={
            "person_id": "FK -> person_profile",
            "identifier_type": "Identifier family",
            "value_redacted": "Redacted identifier shown to operators",
            "value_hmac": "Stable HMAC-SHA256 hex digest",
            "confidence": "Confidence contributed by this identifier",
            "source_refs": "Supporting sighting ids",
        },
    ),
    EntityTypeDef(
        type_id="person_episode_link", title="Person Episode Links", icon="🧵",
        description="Thin links between a person and an episode with role and relevance metadata.",
        owner_module="ugvl/person_resolver",
        descriptor=DescriptorConfig(
            tags=("person", "episode", "link"),
            tag_sources=("data.role_in_episode",),
            short_template="🧵 {data.person_id} -> {data.episode_id}",
            full_template=(
                "🧵 {title}\nPerson: {data.person_id}\nEpisode: {data.episode_id}\n"
                "Role: {data.role_in_episode}\nRelevance: {data.relevance_score}"
            ),
            content_fields=("description",),
        ),
        schema={
            "person_id": "FK -> person_profile",
            "episode_id": "FK -> episode",
            "role_in_episode": "participant | recipient | sender | mentioned | observer",
            "relevance_score": "Relative importance of the person in this episode",
            "source_refs": "Supporting participant_observation or identifier_sighting ids",
        },
    ),
    EntityTypeDef(
        type_id="person_link", title="Person Links", icon="🔗",
        description="Optional thin links from person profiles to life areas, resources, and custom references.",
        owner_module="ugvl/person_resolver",
        descriptor=DescriptorConfig(
            tags=("person", "link", "ugvl"),
            tag_sources=("data.link_kind",),
            short_template="🔗 {data.person_id} -> {data.target_ref}",
            full_template=(
                "🔗 {title}\nPerson: {data.person_id}\nKind: {data.link_kind}\n"
                "Target: {data.target_ref}"
            ),
            content_fields=("description",),
        ),
        schema={
            "person_id": "FK -> person_profile",
            "link_kind": "life_area | resource | bank_flow_template | custom",
            "target_ref": "Target entity ref or custom reference",
            "confidence": "Confidence score in [0..1]",
            "reason": "Why the link exists",
        },
    ),
    EntityTypeDef(
        type_id="recipe_request", title="Recipe Requests", icon="🧪",
        description="User-submitted requests to auto-generate a Generic Web recipe for a given service URL.",
        owner_module="reflections/recipe_builder",
        feed=FeedConfig(
            enabled=True,
            event_types=("recipe_request_new", "recipe_request_done",
                         "recipe_request_failed"),
            on_add_event="recipe_request_new",
        ),
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("recipe", "builder", "channel", "web"),
            tag_sources=("data.status", "data.channel_type"),
            short_template="🧪 {title} ({data.status})",
            full_template="🧪 {title}\nStatus: {data.status}\nURL: {data.url}\nRecipe ID: {data.recipe_id}",
            content_fields=("description",),
        ),
        schema={
            "url":          "Page URL to build a recipe for (required)",
            "title_hint":   "Optional human-friendly title suggested by the user",
            "icon":         "Optional emoji icon for the resulting recipe",
            "status":       "pending / building / done / failed",
            "recipe_id":    "Generated recipe id (filled on success)",
            "recipe_path":  "Filesystem path to the saved YAML (on success)",
            "channel_type": "Derived channel_type of the resulting recipe",
            "error":        "Error message if status=failed",
        },
    ),

    # ─── Autonomy Phase 1 ───

    EntityTypeDef(
        type_id="inventory_item", title="Inventory Items", icon="🗂",
        description="Bootstrap and observed resources in the user's orbit.",
        owner_module="reflections/modes/inventory_bootstrap",
        index_in_prompt=True,
        descriptor=DescriptorConfig(
            tags=("inventory", "resource", "surface"),
            tag_sources=("data.kind", "data.surface_label", "data.discovered_via"),
            short_template="🗂 {title} [{data.kind}]",
            full_template=(
                "🗂 {title}\nKind: {data.kind}\nSurface: {data.surface_label}\n"
                "Discovered via: {data.discovered_via}\nSeen: {data.seen_count}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "kind": "Inventory category: app/device/project/resource/domain/folder/account",
            "surface_label": "Resource Graph or UI surface label if known",
            "linked_resource_id": "Optional linked resource_nodes entry id",
            "linked_capability_ids": "Capability ids associated with this inventory item",
            "discovered_via": "bootstrap_scan / episode / user_request / curiosity_probe",
            "first_seen_ts": "ISO-8601 timestamp of first discovery",
            "last_seen_ts": "ISO-8601 timestamp of most recent observation",
            "seen_count": "How many episodes referenced this item",
            "user_relevance_hint": "Initial relevance estimate in [0..1]",
            "gateway": "Whether this item is a gateway into other resources",
        },
    ),
    EntityTypeDef(
        type_id="episode", title="Episodes", icon="🎞",
        description="Compressed semantic episodes derived from the short-lived signal window.",
        owner_module="reflections/modes/episode_compressor",
        descriptor=DescriptorConfig(
            tags=("episode", "session", "behavior"),
            tag_sources=("data.kind", "data.device_id", "data.resource_id", "data.surface_label"),
            short_template="🎞 {title} [{data.kind}]",
            full_template=(
                "🎞 {title}\nKind: {data.kind}\nDevice: {data.device_id}\n"
                "Surface: {data.surface_label}\nDuration: {data.duration_ms} ms"
            ),
            content_fields=("description", "data.summary"),
        ),
        schema={
            "ts_start": "ISO-8601 episode start timestamp",
            "ts_end": "ISO-8601 episode end timestamp",
            "duration_ms": "Episode duration in milliseconds",
            "kind": "Episode enum: context_changed/resource_became_active/etc.",
            "device_id": "Primary device where the episode happened",
            "device_ids": "All devices participating in the episode",
            "cross_device": "True when the episode spans multiple devices",
            "inventory_item_ids": "Inventory items involved in the episode",
            "resource_id": "Linked resource id when applicable",
            "capability_id": "Linked capability id when applicable",
            "surface_label": "Surface label at the moment of the episode",
            "summary": "Short episode summary",
            "signals": "Compact signal counters and aggregates",
            "cause_signal_id": "SignalWindow event id chosen as the cause",
            "effect_lag_ms": "Delay between cause and visible effect",
            "linked_observations": "Optional references to runtime observations",
            "parent_episode_id": "Optional parent episode id",
        },
    ),
    EntityTypeDef(
        type_id="world_fact", title="World Facts", icon="🌍",
        description="Derived facts about the user, devices, and resources with decay metadata.",
        owner_module="reflections/modes/consolidate_facts",
        index_in_prompt=True,
        descriptor=DescriptorConfig(
            tags=("world", "fact", "model"),
            tag_sources=("data.subject", "data.predicate", "data.status"),
            short_template="🌍 {title} ({data.predicate})",
            full_template=(
                "🌍 {title}\nSubject: {data.subject}\nPredicate: {data.predicate}\n"
                "Confidence: {data.confidence}\nStatus: {data.status}"
            ),
            content_fields=("description", "data.value"),
        ),
        schema={
            "subject": "Fact subject: user/device/topic/resource/inventory ref",
            "predicate": "Assertion type such as works_during or prefers_tool",
            "value": "Serializable fact payload",
            "confidence": "Confidence score in [0..1]",
            "support_episode_ids": "Episode ids supporting this fact",
            "last_used_ts": "Last time the agent used this fact in a response",
            "use_count": "How many times the fact was reused",
            "ttl_days": "How long the fact stays fresh before revalidation",
            "decay_rate": "Daily confidence decay when not reconfirmed",
            "status": "active / superseded / archived",
            "supersedes": "Older fact ids superseded by this one",
            "contradicted_by": "Newer fact ids that contradict this one",
            "contradiction_count": "How many contradiction events were observed",
            "needs_revalidation": "Whether curiosity should actively re-check this fact",
        },
    ),
    EntityTypeDef(
        type_id="curiosity_candidate", title="Curiosity Candidates", icon="🧭",
        description="Frontier queue entries describing what autonomy should learn next.",
        owner_module="reflections/modes/gap_detector",
        descriptor=DescriptorConfig(
            tags=("curiosity", "frontier", "gap"),
            tag_sources=("data.gap_kind", "data.subject", "data.last_outcome"),
            short_template="🧭 {title} [{data.gap_kind}]",
            full_template=(
                "🧭 {title}\nGap: {data.gap_kind}\nSubject: {data.subject}\n"
                "Score: {data.score}\nOutcome: {data.last_outcome}"
            ),
            content_fields=("description", "data"),
        ),
        schema={
            "subject": "Resource, topic, surface, or inventory item to explore",
            "gap_kind": "unknown_surface / stale_confidence / repeated_blocker / etc.",
            "importance": "Importance score before cost normalization",
            "expected_info_gain": "Expected information gain from probing this subject",
            "cost_estimate": "Estimated probe cost {wallclock_ms, vision_tokens, network_calls, risk_level}",
            "score": "Final priority score used by curiosity selection",
            "cooldown_until_ts": "Do not retry before this timestamp",
            "attempts": "How many probe attempts were made",
            "last_outcome": "info_gained / no_change / blocked / failed",
            "created_via": "What detector or rule created this candidate",
        },
    ),
    EntityTypeDef(
        type_id="meeting", title="Meetings", icon="🎙",
        description="Recorded meetings/conversations with audio capture, transcript and per-speaker segments.",
        owner_module="audio/meeting_pipeline",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("meeting", "audio", "transcript"),
            tag_sources=("data.status", "data.device_id"),
            short_template="🎙 {title} [{data.status}]",
            full_template=(
                "🎙 {title}\nStatus: {data.status}\nDevice: {data.device_id}\n"
                "Started: {data.started_at}\nStopped: {data.stopped_at}\n"
                "Participants: {data.participants}\n{data.summary}"
            ),
            content_fields=("data.transcript", "data.summary"),
        ),
        schema={
            "meeting_id": "Stable id of the meeting (used for chunk routing)",
            "device_id": "Source satellite device id",
            "status": "recording / finalizing / done / failed",
            "started_at": "ISO timestamp when capture started",
            "stopped_at": "ISO timestamp when capture stopped",
            "sample_rate": "PCM sample rate (Hz)",
            "audio_files": "List of WAV files persisted for this meeting",
            "participants": "Resolved speaker names (name list)",
            "transcript": "Time-ordered transcript segments [{speaker, text, t0, t1}]",
            "summary": "Short LLM summary of the meeting",
        },
    ),
    EntityTypeDef(
        type_id="voiceprints", title="Voiceprints", icon="🗣",
        description="Persistent per-speaker voice embeddings used across meetings for diarization.",
        owner_module="audio/meeting_pipeline",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("voice", "speaker", "embedding"),
            tag_sources=("data.name",),
            short_template="🗣 {title}",
            full_template="🗣 {title}\nName: {data.name}\nMeetings: {data.meeting_count}",
        ),
        schema={
            "name": "Resolved human-readable speaker name",
            "embedding": "Reference voice embedding (list of floats)",
            "meeting_count": "How many meetings this voice was heard in",
            "first_seen": "When this voice was first observed",
            "last_seen": "Last meeting this voice appeared in",
        },
    ),

    # ─── Three Layers / KSL service half (Phase 0) ───
    # См. docs/strategy/KOAN_SELF_LAYER_2026-04-27.md и
    # GLOBAL_ROADMAP_THREE_LAYERS_2026-04-27.md, Phase 0.6.
    EntityTypeDef(
        type_id="self_goal", title="Self Goals", icon="🎯",
        description="Собственные цели Koan: serve_user_goal, self_health, self_knowledge, peer_interaction.",
        owner_module="koan_self",
        index_in_prompt=True,
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("self", "goal", "ksl"),
            tag_sources=("data.kind", "data.status", "data.health"),
            short_template="🎯 {title} [{data.kind}/{data.status}]",
            full_template=(
                "🎯 {title}\nKind: {data.kind}\nStatus: {data.status}\n"
                "Priority: {data.priority}\nHealth: {data.health}\n{data.notes}"
            ),
            content_fields=("data.notes",),
        ),
        schema={
            "kind": "Goal kind: serve_user_goal | self_health | self_knowledge | peer_interaction",
            "status": "active | paused | done | dropped",
            "priority": "0..1, derived from linked user goal + system weight",
            "health": "green | yellow | red (for self_health goals)",
            "linked_user_goal_id": "User goal id this self-goal serves",
            "notes": "Free-form rationale and trace",
        },
    ),

    # ─── Three Layers / AUL (Phase 2) ───
    # См. docs/strategy/USER_ACTIVITY_UNDERSTANDING_2026-04-26.md и
    # GLOBAL_ROADMAP_THREE_LAYERS_2026-04-27.md, Phase 2.1.
    EntityTypeDef(
        type_id="activity", title="Activities", icon="🎬",
        description="Текущие и прошлые активности пользователя (coding_session/meeting/idle).",
        owner_module="activity",
        descriptor=DescriptorConfig(
            tags=("activity", "aul"),
            tag_sources=("data.kind", "data.confidence_band"),
            short_template="🎬 {data.kind} [{data.status}]",
            full_template=(
                "🎬 {title}\nKind: {data.kind}\nStatus: {data.status}\n"
                "Confidence: {data.confidence}\nParticipants: {data.participants}\n"
                "Topics: {data.topics}"
            ),
        ),
        schema={
            "kind": "Activity kind from SLICE_ACTIVITY_KINDS",
            "status": "active | closed",
            "confidence": "0.0..1.0 — classifier confidence",
            "kind_confidence": "0.0..1.0 — current per-kind confidence before 2.2 distribution migration",
            "kind_distribution": "Normalized kind->score map for anonymous-first AUL classification",
            "kind_history": "Revision history when lock-in drifts to another kind",
            "lifecycle_tier": "hypotheses | consolidated",
            "started_ts": "Unix ts of activity start",
            "ended_ts": "Unix ts of activity end (if closed)",
            "ttl_until": "Unix ts when a hypotheses-tier activity expires; empty for consolidated",
            "user_record_ref": "Optional user_record ref that promotes the activity",
            "episode_ref": "Optional episode ref that promotes the activity",
            "participants": "List of participant ids/names",
            "topics": "Top-K topic terms",
            "surfaces": "Active surfaces during activity",
        },
    ),
    EntityTypeDef(
        type_id="dialog_shadow", title="Dialog Shadows", icon="🗨",
        description="Технические записи диалогов/потоков речи без user_record (privacy-aware).",
        owner_module="activity",
        descriptor=DescriptorConfig(
            tags=("aul", "shadow"),
            tag_sources=("data.activity_id",),
            short_template="🗨 shadow#{data.activity_id}",
            full_template="🗨 {title}\nActivity: {data.activity_id}\nWindows: {data.window_count}",
        ),
        schema={
            "activity_id": "Linked activity id",
            "window_count": "Number of voice/text windows captured",
            "redacted": "True if blacklisted source was suppressed",
        },
    ),
    EntityTypeDef(
        type_id="participant_observation", title="Participant Observations", icon="👤",
        description="Anonymous per-activity participants keyed by local speaker ids.",
        owner_module="activity",
        descriptor=DescriptorConfig(
            tags=("aul", "participant"),
            tag_sources=("data.speaker_id", "data.displayed_name"),
            short_template="👤 {data.speaker_id}",
            full_template=(
                "👤 {title}\nSpeaker: {data.speaker_id}\n"
                "Person: {data.person_id}\nDisplay: {data.displayed_name}"
            ),
        ),
        schema={
            "activity_id": "Linked activity id",
            "speaker_id": "Local per-activity speaker id (S1, S2, ...)",
            "person_id": "Resolved person id or null until PersonAttribution arrives",
            "displayed_name": "Optional displayed name captured as evidence only",
            "last_seen_ts": "Unix ts of last observation",
            "voice_fingerprint": "Optional speaker fingerprint for later person backfill",
        },
    ),
    EntityTypeDef(
        type_id="topic_observation", title="Topic Observations", icon="🏷",
        description="Top-K темы по окнам активности (из транскрипта/окна).",
        owner_module="activity",
        descriptor=DescriptorConfig(
            tags=("aul", "topic"),
            tag_sources=("data.term",),
            short_template="🏷 {data.term}",
            full_template="🏷 {title}\nTerm: {data.term}\nWeight: {data.weight}",
        ),
        schema={
            "term": "Topic term/keyword",
            "weight": "Aggregated weight across windows",
            "activity_id": "Source activity id",
        },
    ),
    EntityTypeDef(
        type_id="activity_policy", title="Activity Policies", icon="🛡",
        description="Privacy/silence политики для активностей и приложений.",
        owner_module="activity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("aul", "policy"),
            tag_sources=("data.scope",),
            short_template="🛡 {data.scope}: {data.policy}",
            full_template="🛡 {title}\nScope: {data.scope}\nPolicy: {data.policy}\n{data.notes}",
        ),
        schema={
            "scope": "app:<package> | activity_kind:<kind> | global",
            "policy": "silence | shadow_only | normal",
            "notes": "Why and when set",
        },
    ),
    # ─────────────────────────────────────────────────────────────
    # UGVL — User Goals & Values Layer (Phase 3, observe-only)
    # ─────────────────────────────────────────────────────────────
    EntityTypeDef(
        type_id="life_area", title="Life Areas", icon="🗺",
        description="Зоны жизни пользователя (work/family/infra и др.) — карта для UGVL.",
        owner_module="goals",
        descriptor=DescriptorConfig(
            tags=("ugvl", "area"),
            tag_sources=("data.area_id",),
            short_template="🗺 {data.area_id}",
            full_template=(
                "🗺 {title}\nID: {data.area_id}\n{description}\n"
                "Members: {data.members}\nCadence: {data.cadence_hint}"
            ),
        ),
        schema={
            "area_id": "Stable slug identifier",
            "members": "List of person names linked to this area",
            "cadence_hint": "Expected touch cadence (e.g. daily, weekly)",
            "keywords": "Keywords for activity matching",
            "initiative": "allowed | on_request | off (default on_request)",
        },
    ),
    EntityTypeDef(
        type_id="life_goal", title="Life Goals", icon="🎯",
        description="Цели пользователя в зонах. Observe-only, не инициирует.",
        owner_module="goals",
        descriptor=DescriptorConfig(
            tags=("ugvl", "goal"),
            tag_sources=("data.area_id", "data.status"),
            short_template="🎯 {title} ({data.status})",
            full_template="🎯 {title}\nArea: {data.area_id}\nStatus: {data.status}\n{description}",
        ),
        schema={
            "area_id": "Linked life_area id",
            "status": "active | paused | done | dropped",
            "deadline_ts": "Optional UNIX timestamp",
            "evidence": "List of supporting entries",
        },
    ),
    EntityTypeDef(
        type_id="maintenance_method", title="Maintenance Methods", icon="🛠",
        description="Способы поддержания зоны (рутины, ритуалы, правила).",
        owner_module="goals",
        descriptor=DescriptorConfig(
            tags=("ugvl", "maintenance"),
            tag_sources=("data.area_id",),
            short_template="🛠 {title}",
            full_template="🛠 {title}\nArea: {data.area_id}\nCadence: {data.cadence}\n{description}",
        ),
        schema={
            "area_id": "Linked life_area id",
            "cadence": "daily | weekly | monthly | adhoc",
            "evidence": "Activity ids that count as touch",
        },
    ),
    EntityTypeDef(
        type_id="area_health_log", title="Area Health Logs", icon="📈",
        description="Снимки здоровья зоны (risk_level + причины).",
        owner_module="goals",
        descriptor=DescriptorConfig(
            tags=("ugvl", "health"),
            tag_sources=("data.area_id", "data.risk_level"),
            short_template="📈 {data.area_id}: {data.risk_level}",
            full_template=(
                "📈 {title}\nArea: {data.area_id}\nRisk: {data.risk_level}\n"
                "Cadence ok: {data.cadence_satisfied}\n"
                "Debts: {data.pending_debts}\n{description}"
            ),
        ),
        schema={
            "area_id": "Linked life_area id",
            "risk_level": "green | yellow | red",
            "last_meaningful_touch_at": "UNIX ts of last meaningful activity",
            "cadence_satisfied": "Bool — cadence met",
            "pending_debts": "Count of unresolved commitments+tasks",
        },
    ),
    EntityTypeDef(
        type_id="area_history", title="Area History", icon="📜",
        description="Слепки area↔activity для трассировки.",
        owner_module="goals",
        descriptor=DescriptorConfig(
            tags=("ugvl", "history"),
            tag_sources=("data.area_id",),
            short_template="📜 {data.area_id} ← {data.activity_kind}",
            full_template=(
                "📜 {title}\nArea: {data.area_id}\n"
                "Activity: {data.activity_id} ({data.activity_kind})\n"
                "Linked at: {data.linked_at}"
            ),
        ),
        schema={
            "area_id": "Linked life_area id",
            "activity_id": "Source activity entity id",
            "activity_kind": "Activity kind snapshot",
            "linked_at": "UNIX ts when link was created",
            "reason": "Why linked (rule name)",
        },
    ),
    EntityTypeDef(
        type_id="commitment", title="Commitments", icon="🤝",
        description="Обязательства пользователя в зонах (фиксируется явно).",
        owner_module="goals",
        descriptor=DescriptorConfig(
            tags=("ugvl", "commitment"),
            tag_sources=("data.area_id", "data.status"),
            short_template="🤝 {title} ({data.status})",
            full_template="🤝 {title}\nArea: {data.area_id}\nStatus: {data.status}\nDue: {data.due_ts}\n{description}",
        ),
        schema={
            "area_id": "Linked life_area id",
            "status": "open | resolved | dropped",
            "due_ts": "Optional UNIX timestamp",
            "owner": "Person responsible",
        },
    ),
    EntityTypeDef(
        type_id="area_policy", title="Area Policies", icon="🛡",
        description="Per-area policy: initiative, privacy, glubina вмешательства.",
        owner_module="goals",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("ugvl", "policy"),
            tag_sources=("data.area_id",),
            short_template="🛡 {data.area_id}: {data.initiative}",
            full_template="🛡 {title}\nArea: {data.area_id}\nInitiative: {data.initiative}\nNotes: {data.notes}",
        ),
        schema={
            "area_id": "Linked life_area id",
            "initiative": "allowed | on_request | off",
            "sensitive": "Bool — extra restrictions",
            "notes": "Why and when set",
        },
    ),
    # ─────────────────────────────────────────────────────────────
    # Prediction Layer (Phase 4, silent mode — observe-only)
    # ─────────────────────────────────────────────────────────────
    EntityTypeDef(
        type_id="prediction", title="Predictions", icon="🔮",
        description="Предсказания Koan для проверки гипотезы (silent mode).",
        owner_module="prediction",
        descriptor=DescriptorConfig(
            tags=("prediction", "silent"),
            tag_sources=("data.predicted_action", "data.area_id"),
            short_template="🔮 {data.predicted_action} (conf={data.confidence})",
            full_template=(
                "🔮 {title}\nAction: {data.predicted_action}\n"
                "Confidence: {data.confidence}\nWindow: {data.time_window_sec}s\n"
                "Area: {data.area_id} | Activity: {data.activity_id}\n"
                "Source: {data.source}\nMatched: {data.matched}"
            ),
        ),
        schema={
            "predicted_action": "Formal action descriptor",
            "confidence": "0.0..1.0",
            "time_window_sec": "30 | 300 | 3600 | 86400",
            "area_id": "Linked life_area id (optional)",
            "activity_id": "Linked activity id (optional)",
            "evidence": "Dict with rule_name/features/etc",
            "source": "rule | llm | ensemble",
            "matched": "Bool — outcome (filled by matcher)",
        },
    ),
    # ─────────────────────────────────────────────────────────────
    # Phase 5 — trust & feedback calibration
    # ─────────────────────────────────────────────────────────────
    EntityTypeDef(
        type_id="prediction_feedback", title="Prediction Feedback", icon="👍",
        description="Реакция пользователя на конкретное предсказание.",
        owner_module="prediction",
        descriptor=DescriptorConfig(
            tags=("prediction", "feedback"),
            tag_sources=("data.verdict", "data.area_id"),
            short_template="👍 {data.verdict} ({data.prediction_id})",
            full_template=(
                "👍 {title}\nPrediction: {data.prediction_id}\nVerdict: {data.verdict}\n"
                "Area: {data.area_id}\nDelay: {data.delay_sec}s\nNote: {data.note}"
            ),
        ),
        schema={
            "prediction_id": "Linked prediction id",
            "verdict": "useful | useless | wrong_time | useful_later",
            "delay_sec": "If useful_later — preferred delay in seconds",
            "area_id": "For per-area calibration",
            "note": "Optional user note",
        },
    ),
    EntityTypeDef(
        type_id="rule_calibration", title="Rule Calibrations", icon="⚖",
        description="Калибровка confidence для конкретного rule_name (агрегат).",
        owner_module="prediction",
        descriptor=DescriptorConfig(
            tags=("prediction", "calibration"),
            tag_sources=("data.rule_name",),
            short_template="⚖ {data.rule_name}: ×{data.confidence_multiplier}",
            full_template=(
                "⚖ {title}\nRule: {data.rule_name}\n"
                "Multiplier: {data.confidence_multiplier}\nSamples: {data.samples}\n"
                "Useful: {data.useful} | Useless: {data.useless} | Wrong-time: {data.wrong_time}"
            ),
        ),
        schema={
            "rule_name": "Predictor rule name (or '' for LLM)",
            "confidence_multiplier": "0.0..1.0 — ×base_confidence",
            "samples": "Total feedback samples",
            "useful": "Count of useful verdicts",
            "useless": "Count of useless verdicts",
            "wrong_time": "Count of wrong_time verdicts",
        },
    ),
    EntityTypeDef(
        type_id="area_calibration", title="Area Calibrations", icon="🗺",
        description="Per-area калибровка: разрешена ли инициатива.",
        owner_module="prediction",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("prediction", "area_calibration"),
            tag_sources=("data.area_id",),
            short_template="🗺 {data.area_id}: surface={data.surface_allowed}",
            full_template=(
                "🗺 {title}\nArea: {data.area_id}\n"
                "Surface allowed: {data.surface_allowed}\n"
                "Useful: {data.useful} | Useless: {data.useless} | Wrong-time: {data.wrong_time}\n"
                "Reason: {data.reason}"
            ),
        ),
        schema={
            "area_id": "Linked life_area id",
            "surface_allowed": "Bool — surfacing predictions allowed in this area",
            "useful": "Count of useful verdicts",
            "useless": "Count of useless verdicts",
            "wrong_time": "Count of wrong_time verdicts",
            "reason": "Why surface was disabled (auto-derived)",
        },
    ),
    # ─────────────────────────────────────────────────────────────
    # MVP-7 — Self health & prediction gate verdict (bootstrap types)
    # ─────────────────────────────────────────────────────────────
    EntityTypeDef(
        type_id="self_health_signal", title="Self Health Signals", icon="🩻",
        description=(
            "Снимки самочувствия Koan от self_evaluator (Phase 2). "
            "level=green/yellow/red, score, причины. Источник для self_health_alert."
        ),
        owner_module="koan_self",
        descriptor=DescriptorConfig(
            tags=("ksl", "self_health"),
            tag_sources=("data.level",),
            short_template="🩻 {data.level} ({data.score})",
            full_template=(
                "🩻 {title}\nLevel: {data.level}\nScore: {data.score}\n"
                "Reasons: {data.reasons}\nTs: {data.ts}"
            ),
        ),
        schema={
            "level": "green | yellow | red",
            "score": "0.0..1.0 — self_evaluator score",
            "reasons": "List of reason strings (low readiness, drift, etc.)",
            "ts": "ISO timestamp",
        },
    ),
    EntityTypeDef(
        type_id="prediction_gate_verdict", title="Prediction Gate Verdicts", icon="🚦",
        description=(
            "Ежедневный вердикт gate-механизма: разрешать ли actuated initiative. "
            "Считается из агрегата prediction.hit / fp_rate за окно."
        ),
        owner_module="prediction",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("prediction", "gate"),
            tag_sources=("data.verdict",),
            short_template="🚦 {data.verdict} (hit={data.hit_rate})",
            full_template=(
                "🚦 {title}\nVerdict: {data.verdict}\n"
                "Hit rate: {data.hit_rate}\nFP rate: {data.fp_rate}\n"
                "Samples: {data.samples}\nWindow: {data.window_days}d\n"
                "Reason: {data.reason}"
            ),
        ),
        schema={
            "verdict": "allow | block | insufficient_data",
            "hit_rate": "0.0..1.0 — share of matched predictions",
            "fp_rate": "0.0..1.0 — false positive rate",
            "samples": "Total predictions evaluated",
            "window_days": "Aggregation window in days",
            "reason": "Human-readable reason",
            "ts": "ISO timestamp of evaluation",
        },
    ),
    # ─────────────────────────────────────────────────────────────
    # Phase 6 — лёгкая инициатива (proactive context surfacing)
    # ─────────────────────────────────────────────────────────────
    EntityTypeDef(
        type_id="proactive_surface_event", title="Proactive Surfaces", icon="💡",
        description="Лог surface-событий: что Koan подложил, какой результат.",
        owner_module="prediction",
        descriptor=DescriptorConfig(
            tags=("prediction", "initiative"),
            tag_sources=("data.area_id", "data.outcome"),
            short_template="💡 {data.area_id}: {data.outcome}",
            full_template=(
                "💡 {title}\nPrediction: {data.prediction_id}\n"
                "Area: {data.area_id} | Activity: {data.activity_id}\n"
                "Calibrated confidence: {data.calibrated_confidence}\n"
                "Outcome: {data.outcome}\nReason: {data.reason}"
            ),
        ),
        schema={
            "prediction_id": "Linked prediction id",
            "area_id": "Linked life_area id",
            "activity_id": "Linked activity id",
            "calibrated_confidence": "Confidence after calibration",
            "outcome": "surfaced | suppressed",
            "reason": "Why suppressed/surfaced (gate reason)",
            "payload": "Optional dict with surfaced context (ids only, no content)",
        },
    ),
    # ─────────────────────────────────────────────────────────────
    # Unified LLM Action Pipeline — каноническая сущность для всех
    # видимых LLM-действий (см. docs/architecture/unified_llm_action_pipeline.md)
    # ─────────────────────────────────────────────────────────────
    EntityTypeDef(
        type_id="llm_actions", title="LLM Actions", icon="🧠",
        description=(
            "Каноническая запись на каждое видимое LLM-действие. "
            "Все режимы (task, review, reflect, learn, audit, housekeep, digest, "
            "self_review, monitor, research, strategy, ...) проходят через эту "
            "сущность. Записи фида формируются ТОЛЬКО проекцией из llm_actions."
        ),
        owner_module="action_runner",
        contour="",
        lifecycle=LifecycleConfig(
            enabled=True,
            initial_status="created",
            stuck_timeout=1800,
            heartbeat_interval=30,
            executor="",  # запускается через ActionRunner, не через EntityExecutor
            context_builder="",
        ),
        feed=FeedConfig(
            enabled=True,
            event_types=(
                "llm_action_live",
                "llm_action_done",
                "llm_action_failed",
                "llm_action_cancelled",
            ),
            on_transition=(
                ("created", "executing", "llm_action_live"),
                ("executing", "done", "llm_action_done"),
                ("executing", "failed", "llm_action_failed"),
                ("executing", "cancelled", "llm_action_cancelled"),
            ),
        ),
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("llm_action", "action"),
            tag_sources=("data.mode", "data.kind", "data.source"),
            short_template="🧠 {title} [{data.mode}]",
            full_template=(
                "🧠 {title}\nMode: {data.mode}\nKind: {data.kind}\n"
                "Status: {data.status}\nGoal: {data.goal}"
            ),
            content_fields=("data.body_final", "data.body_live"),
        ),
        schema={
            "action_id": "Stable id (uuid hex prefix)",
            "mode": (
                "Mode that produced the action: chat | task | review | reflect | learn | "
                "audit | housekeep | digest | self_review | rebalance | strategy | "
                "research | context_process | knowledge_process | resource_learn | "
                "channel_sync | monitor | …"
            ),
            "kind": "text | vision",
            "source": "Origin: gui | background | satellite | scheduler | queue | …",
            "status": "created | executing | done | failed | cancelled (mirrors lifecycle)",
            "parent_action_id": "Parent llm_actions.action_id (for chain)",
            "parent_chain": "Parent chain dict for projection",
            "goal": "Human-readable goal",
            "body_live": "Streaming/in-progress body",
            "body_final": "Final body shown after done",
            "prompt_context": (
                "Prompt context dict: {system_prompt, user_prompt, full_prompt, "
                "tools_schema, extra_context}"
            ),
            "model": "LLM model used",
            "tool_calls": "List of tool calls (name, args, result snippet)",
            "screenshots": "List of screenshot paths",
            "contexts": "List of feed context dicts (recognized screenshots etc.)",
            "result": "Structured result data",
            "error": "Error message if failed",
            "started_at": "ISO timestamp when execution started",
            "completed_at": "ISO timestamp when execution ended",
        },
    ),

    # ─── Graph identity nodes (Section 2 wiring) ───
    # Bootstrap entity-store types matching graph_identity.GRAPH_NODE_KINDS so
    # graph nodes can be persisted with FTS5/RAG indexation. Builtin (no
    # auto-tools), audit-protected (graph identity is durable), no lifecycle
    # state machine (graph nodes are facts, not workflows). All seven kinds
    # share the same `signature` schema field — the canonical identity hash
    # produced by `GraphIdentityRegistry.intern(...)`.

    EntityTypeDef(
        type_id="graph_workspace", title="Graph: Workspaces", icon="🗂",
        description="Workspace graph nodes (root project directories).",
        builtin=True, owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "workspace"),
            short_template="🗂 {title}",
            full_template="🗂 {title}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "signature": "Canonical graph identity hash",
            "kind": "Always 'workspace'",
            "root": "Workspace root path",
        },
    ),
    EntityTypeDef(
        type_id="graph_repository", title="Graph: Repositories", icon="📦",
        description="Repository graph nodes (git/source repositories).",
        builtin=True, owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "repository", "git"),
            short_template="📦 {title}",
            full_template="📦 {title}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "signature": "Canonical graph identity hash",
            "kind": "Always 'repository'",
            "remote": "Remote URL or local origin",
            "root": "Repository root path",
        },
    ),
    EntityTypeDef(
        type_id="graph_file", title="Graph: Files", icon="📄",
        description="File graph nodes (workspace-relative file targets).",
        builtin=True, owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "file"),
            short_template="📄 {title}",
            full_template="📄 {title}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "signature": "Canonical graph identity hash",
            "kind": "Always 'file'",
            "workspace": "Owning workspace signature",
            "path": "Workspace-relative file path",
        },
    ),
    EntityTypeDef(
        type_id="graph_process", title="Graph: Processes", icon="⚙",
        description="Process graph nodes (long-lived OS processes).",
        builtin=True, owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "process"),
            short_template="⚙ {title}",
            full_template="⚙ {title}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "signature": "Canonical graph identity hash",
            "kind": "Always 'process'",
            "process_key": "Stable process identifier",
        },
    ),
    EntityTypeDef(
        type_id="graph_terminal_session", title="Graph: Terminal Sessions",
        icon="🖥",
        description="Terminal session graph nodes (persistent shell sessions).",
        builtin=True, owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "terminal", "session"),
            short_template="🖥 {title}",
            full_template="🖥 {title}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "signature": "Canonical graph identity hash",
            "kind": "Always 'terminal_session'",
            "session_id": "Stable terminal session identifier",
        },
    ),
    EntityTypeDef(
        type_id="graph_channel_thread", title="Graph: Channel Threads",
        icon="💬",
        description="Channel thread graph nodes (chat/email/messenger threads).",
        builtin=True, owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "channel", "thread"),
            short_template="💬 {title}",
            full_template="💬 {title}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "signature": "Canonical graph identity hash",
            "kind": "Always 'channel_thread'",
            "channel_key": "Channel identifier (e.g. 'telegram:bot42')",
            "thread_ref": "Thread reference within the channel",
        },
    ),
    EntityTypeDef(
        type_id="graph_koan_operation", title="Graph: Koan Operations",
        icon="🔧",
        description="Koan operation graph nodes (single gateway-routed calls).",
        builtin=True, owner_module="graph_identity",
        audit_protected=True,
        descriptor=DescriptorConfig(
            tags=("graph", "operation", "koan"),
            short_template="🔧 {title}",
            full_template="🔧 {title}\n{description}",
            content_fields=("description", "data"),
        ),
        schema={
            "signature": "Canonical graph identity hash",
            "kind": "Always 'koan_operation'",
            "operation_id": "Stable operation identifier from GraphIngress",
        },
    ),
)


def build_default_registry() -> EntityRegistry:
    """Create a registry pre-populated with all known types."""
    reg = EntityRegistry()
    for td in _KNOWN_TYPES:
        reg.register(td)
    return reg
