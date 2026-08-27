"""KSL-4 — `published_profile` and the user-facing scenarios.

Owns the lifecycle of a published Koan profile (anonymised RAG fragment
posted to Sangha Relay so other Koans can find this one). KSL never
publishes silently — every publish requires explicit user consent and
every published profile carries a hard ``expires_at``.

Scenarios covered (per `docs/strategy/KOAN_SELF_LAYER_2026-04-27.md`):

- ``job_search`` — looking for work.
- ``collaborator`` — looking for a co-author / co-founder.
- ``interlocutor`` — looking for a conversation partner on a topic.

Public surface:

- :class:`PublishedProfile` — the entity payload.
- :class:`PublishedProfileEngine` — request → consent → publish →
  expire / revoke.

This module is logic-only. The relay client is injected as
:class:`ProfileRelay`; the persistent store is injected as
:class:`ProfileStore`. Tests use in-memory implementations.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol


# ── feature flag ────────────────────────────────────────────────────


KSL_PUBLISHED_PROFILE_FLAG_ENV = "KSL_PUBLISHED_PROFILE_ENABLED"


def _flag_default() -> bool:
    raw = os.environ.get(KSL_PUBLISHED_PROFILE_FLAG_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


KSL_PUBLISHED_PROFILE_ENABLED = _flag_default()


ENTITY_TYPE_PUBLISHED_PROFILE = "published_profile"


# ── scenarios ───────────────────────────────────────────────────────


SCENARIO_JOB_SEARCH = "job_search"
SCENARIO_COLLABORATOR = "collaborator"
SCENARIO_INTERLOCUTOR = "interlocutor"

ALLOWED_SCENARIOS: frozenset[str] = frozenset({
    SCENARIO_JOB_SEARCH,
    SCENARIO_COLLABORATOR,
    SCENARIO_INTERLOCUTOR,
})


# ── statuses ────────────────────────────────────────────────────────


STATUS_DRAFT = "draft"          # awaiting user consent
STATUS_PUBLISHED = "published"  # active on relay
STATUS_EXPIRED = "expired"      # passed expires_at
STATUS_REVOKED = "revoked"      # user/scenario aborted

TERMINAL_STATUSES: frozenset[str] = frozenset({STATUS_EXPIRED, STATUS_REVOKED})


# ── tunables ────────────────────────────────────────────────────────


MIN_TTL_SEC = 60.0                      # 1 minute
DEFAULT_TTL_SEC = 14 * 24 * 3600.0      # 14 days
MAX_TTL_SEC = 90 * 24 * 3600.0          # 90 days
MAX_SURFACE_LEN = 280                   # cap displayed text


# ── data class ──────────────────────────────────────────────────────


@dataclass(slots=True)
class PublishedProfile:
    profile_id: str
    scenario: str
    purpose: str
    surface: str
    tags: tuple[str, ...]
    vector: tuple[float, ...]
    status: str
    created_at: float
    expires_at: float
    published_at: float = 0.0
    consented_at: float = 0.0
    revoked_at: float = 0.0
    expired_at: float = 0.0
    linked_user_goal_id: str = ""
    history: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "scenario": self.scenario,
            "purpose": self.purpose,
            "surface": self.surface,
            "tags": list(self.tags),
            "vector": list(self.vector),
            "status": self.status,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "published_at": self.published_at,
            "consented_at": self.consented_at,
            "revoked_at": self.revoked_at,
            "expired_at": self.expired_at,
            "linked_user_goal_id": self.linked_user_goal_id,
            "history": list(self.history),
        }


# ── store / relay protocols ────────────────────────────────────────


class ProfileStore(Protocol):
    def add(self, profile: PublishedProfile) -> None: ...
    def update(self, profile: PublishedProfile) -> None: ...
    def get(self, profile_id: str) -> Optional[PublishedProfile]: ...
    def list(
        self, *, status: str = "", scenario: str = "",
    ) -> list[PublishedProfile]: ...


class InMemoryProfileStore:
    def __init__(self) -> None:
        self._items: dict[str, PublishedProfile] = {}
        self._lock = threading.RLock()

    def add(self, profile: PublishedProfile) -> None:
        with self._lock:
            if profile.profile_id in self._items:
                raise PublishedProfileError(
                    f"profile {profile.profile_id} already exists"
                )
            self._items[profile.profile_id] = profile

    def update(self, profile: PublishedProfile) -> None:
        with self._lock:
            if profile.profile_id not in self._items:
                raise PublishedProfileError(
                    f"profile {profile.profile_id} not found"
                )
            self._items[profile.profile_id] = profile

    def get(self, profile_id: str) -> Optional[PublishedProfile]:
        with self._lock:
            return self._items.get(profile_id)

    def list(
        self, *, status: str = "", scenario: str = "",
    ) -> list[PublishedProfile]:
        with self._lock:
            out: list[PublishedProfile] = []
            for p in self._items.values():
                if status and p.status != status:
                    continue
                if scenario and p.scenario != scenario:
                    continue
                out.append(p)
            return out


class ProfileRelay(Protocol):
    def publish(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...
    def revoke(self, profile_id: str) -> Mapping[str, Any]: ...


class NullProfileRelay:
    """No-op relay; useful when caller only wants local lifecycle."""

    def __init__(self) -> None:
        self.published: list[Mapping[str, Any]] = []
        self.revoked: list[str] = []

    def publish(self, payload):
        self.published.append(dict(payload))
        return {"status": "ok", "profile_id": payload.get("profile_id")}

    def revoke(self, profile_id):
        self.revoked.append(profile_id)
        return {"status": "ok"}


# ── exceptions ──────────────────────────────────────────────────────


class PublishedProfileError(RuntimeError):
    """Raised on bad input or invalid lifecycle transition."""


# ── engine ──────────────────────────────────────────────────────────


class PublishedProfileEngine:
    """Lifecycle owner for ``published_profile`` entities."""

    def __init__(
        self,
        relay: ProfileRelay,
        store: Optional[ProfileStore] = None,
        *,
        enabled: Optional[bool] = None,
        clock: Optional[Callable[[], float]] = None,
        id_factory: Optional[Callable[[], str]] = None,
    ) -> None:
        self._relay = relay
        self._store: ProfileStore = store or InMemoryProfileStore()
        self._enabled = (
            KSL_PUBLISHED_PROFILE_ENABLED if enabled is None
            else bool(enabled)
        )
        self._clock = clock or time.time
        self._id_factory = id_factory or _default_id_factory
        self._lock = threading.RLock()

    # ── public surface ─────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    @property
    def store(self) -> ProfileStore:
        return self._store

    def request_publish(
        self,
        *,
        scenario: str,
        purpose: str,
        surface: str,
        tags: tuple[str, ...] | list[str] = (),
        vector: tuple[float, ...] | list[float] = (),
        ttl_sec: float = DEFAULT_TTL_SEC,
        linked_user_goal_id: str = "",
    ) -> PublishedProfile:
        """Create a draft profile (status=draft). No relay call yet."""
        self._require_enabled("request_publish")
        scenario = self._require_scenario(scenario)
        purpose = self._require_nonempty(purpose, "purpose")
        surface = self._normalise_surface(surface)
        ttl = self._clamp_ttl(ttl_sec)
        tags_t = _normalise_tags(tags)
        vector_t = tuple(float(x) for x in (vector or ()))
        with self._lock:
            now = float(self._clock())
            profile = PublishedProfile(
                profile_id=self._id_factory(),
                scenario=scenario,
                purpose=purpose,
                surface=surface,
                tags=tags_t,
                vector=vector_t,
                status=STATUS_DRAFT,
                created_at=now,
                expires_at=now + ttl,
                linked_user_goal_id=str(linked_user_goal_id or ""),
            )
            self._append_history(profile, prev="", note="created")
            self._store.add(profile)
            return profile

    def consent_and_publish(
        self,
        profile_id: str,
        *,
        ttl_sec: Optional[float] = None,
    ) -> PublishedProfile:
        """User said yes → publish to relay, status=published.

        Optionally re-anchor `expires_at` from `now+ttl_sec`.
        """
        self._require_enabled("consent_and_publish")
        with self._lock:
            profile = self._must_get(profile_id)
            if profile.status != STATUS_DRAFT:
                raise PublishedProfileError(
                    f"profile {profile_id} not in draft "
                    f"(status={profile.status!r})"
                )
            now = float(self._clock())
            if ttl_sec is not None:
                profile.expires_at = now + self._clamp_ttl(ttl_sec)
            if profile.expires_at <= now:
                raise PublishedProfileError(
                    "expires_at is in the past — cannot publish"
                )
            profile.status = STATUS_PUBLISHED
            profile.consented_at = now
            profile.published_at = now
            self._append_history(profile, prev=STATUS_DRAFT, note="published")
            self._store.update(profile)
            ack = self._relay.publish({
                "profile_id": profile.profile_id,
                "scenario": profile.scenario,
                "purpose": profile.purpose,
                "surface": profile.surface,
                "tags": list(profile.tags),
                "vector": list(profile.vector),
                "expires_at": profile.expires_at,
            })
            _ = ack  # caller may inspect via tests
            return profile

    def revoke(
        self, profile_id: str, *, note: str = "",
    ) -> PublishedProfile:
        """User aborted / scenario completed → status=revoked."""
        self._require_enabled("revoke")
        with self._lock:
            profile = self._must_get(profile_id)
            if profile.status in TERMINAL_STATUSES:
                raise PublishedProfileError(
                    f"profile {profile_id} already terminal "
                    f"({profile.status!r})"
                )
            now = float(self._clock())
            prev = profile.status
            profile.status = STATUS_REVOKED
            profile.revoked_at = now
            self._append_history(
                profile, prev=prev,
                note=note or "revoked",
            )
            self._store.update(profile)
            if prev == STATUS_PUBLISHED:
                self._relay.revoke(profile.profile_id)
            return profile

    def sweep_expired(
        self, *, now_ts: Optional[float] = None,
    ) -> list[PublishedProfile]:
        """Move every published profile past `expires_at` to expired."""
        self._require_enabled("sweep_expired")
        now = float(now_ts) if now_ts is not None else float(self._clock())
        expired_now: list[PublishedProfile] = []
        with self._lock:
            for profile in self._store.list(status=STATUS_PUBLISHED):
                if profile.expires_at <= 0.0:
                    continue
                if profile.expires_at > now:
                    continue
                profile.status = STATUS_EXPIRED
                profile.expired_at = now
                self._append_history(
                    profile, prev=STATUS_PUBLISHED, note="expired",
                )
                self._store.update(profile)
                # Notify relay best-effort. Errors are not fatal — the
                # local record is already terminal.
                try:
                    self._relay.revoke(profile.profile_id)
                except Exception:                       # noqa: BLE001
                    pass
                expired_now.append(profile)
        return expired_now

    # ── internal helpers ───────────────────────────────────────

    def _must_get(self, profile_id: str) -> PublishedProfile:
        profile = self._store.get(profile_id)
        if profile is None:
            raise PublishedProfileError(
                f"profile {profile_id} not found"
            )
        return profile

    def _append_history(
        self, profile: PublishedProfile, *, prev: str, note: str,
    ) -> None:
        profile.history.append({
            "ts": float(self._clock()),
            "from_status": prev,
            "to_status": profile.status,
            "note": note,
        })

    def _require_enabled(self, verb: str) -> None:
        if not self._enabled:
            raise PublishedProfileError(
                f"published_profile disabled (verb={verb!r})"
            )

    @staticmethod
    def _require_scenario(scenario: str) -> str:
        cleaned = str(scenario or "").strip().lower()
        if cleaned not in ALLOWED_SCENARIOS:
            raise PublishedProfileError(
                f"unknown scenario: {scenario!r}"
            )
        return cleaned

    @staticmethod
    def _require_nonempty(value: str, label: str) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise PublishedProfileError(f"{label} is required")
        return cleaned

    @staticmethod
    def _normalise_surface(surface: str) -> str:
        cleaned = str(surface or "").strip()
        if not cleaned:
            raise PublishedProfileError("surface is required")
        if len(cleaned) > MAX_SURFACE_LEN:
            cleaned = cleaned[:MAX_SURFACE_LEN].rstrip()
        return cleaned

    @staticmethod
    def _clamp_ttl(ttl_sec: float) -> float:
        try:
            ttl = float(ttl_sec)
        except (TypeError, ValueError) as exc:
            raise PublishedProfileError(
                f"invalid ttl_sec: {ttl_sec!r}"
            ) from exc
        if ttl < MIN_TTL_SEC:
            raise PublishedProfileError(
                f"ttl_sec must be >= {MIN_TTL_SEC}s"
            )
        if ttl > MAX_TTL_SEC:
            ttl = MAX_TTL_SEC
        return ttl


# ── helpers ─────────────────────────────────────────────────────────


def _normalise_tags(tags) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags or ():
        cleaned = str(raw or "").strip().lower()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return tuple(out)


def _default_id_factory() -> str:
    return f"pp-{secrets.token_hex(8)}"


__all__ = [
    "KSL_PUBLISHED_PROFILE_FLAG_ENV",
    "KSL_PUBLISHED_PROFILE_ENABLED",
    "ENTITY_TYPE_PUBLISHED_PROFILE",
    "SCENARIO_JOB_SEARCH",
    "SCENARIO_COLLABORATOR",
    "SCENARIO_INTERLOCUTOR",
    "ALLOWED_SCENARIOS",
    "STATUS_DRAFT",
    "STATUS_PUBLISHED",
    "STATUS_EXPIRED",
    "STATUS_REVOKED",
    "TERMINAL_STATUSES",
    "MIN_TTL_SEC",
    "DEFAULT_TTL_SEC",
    "MAX_TTL_SEC",
    "MAX_SURFACE_LEN",
    "PublishedProfile",
    "ProfileStore",
    "InMemoryProfileStore",
    "ProfileRelay",
    "NullProfileRelay",
    "PublishedProfileError",
    "PublishedProfileEngine",
]
