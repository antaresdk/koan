"""
Background budget — the background stops calling a model once the last hour has spent its budget.

Owner's word 2026-10-31: two limiters. A model through Ollama is free and is not limited unless the
person sets a limit for it; a paid model is limited to 200 000 tokens an hour by default, and that
limit can be switched off (0). The chat with the person is never limited: it does not pass through
here, and neither does a task the person set or a mode they asked for.

Tokens are token_tracker's of the last hour (est_input + est_output, the number the GUI shows),
counted apart for free and paid calls by each call's provider. A pause starts when a class goes over
its limit and ends once the hour has spent less than half of it, so the feed gets one line for the
pause and one for the end of it, not one a minute.

Pure decisions: the engine reads the tracker and the config, asks here, and writes the feed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

if __package__ == 'mind.autonomy':
    from ..token_tracker import call_time
else:
    from token_tracker import call_time

FREE = "free"
PAID = "paid"
CLASSES = (PAID, FREE)

CONFIG_KEYS = {
    PAID: "background_paid_tokens_per_hour",
    FREE: "background_free_tokens_per_hour",
}
DEFAULT_LIMITS = {PAID: 200_000, FREE: 0}   # 0: no limit

RESUME_SHARE = 0.5      # the pause ends below this share of the limit
WINDOW = timedelta(hours=1)

CLASS_LABELS = {
    PAID: "платных моделей",
    FREE: "бесплатных моделей (Ollama)",
}


def limits(config: Optional[Mapping[str, Any]]) -> Dict[str, int]:
    """The hourly limit of each class from the config; the default when unset, 0 when switched off."""
    config = config or {}
    result = {}
    for cls in CLASSES:
        raw = config.get(CONFIG_KEYS[cls], DEFAULT_LIMITS[cls])
        if raw is None or raw is False:
            result[cls] = 0
            continue
        try:
            result[cls] = max(0, int(raw))
        except (TypeError, ValueError):
            result[cls] = DEFAULT_LIMITS[cls]
    return result


def provider_class(provider: str) -> str:
    """Local transports are free; unknown providers remain paid."""
    return FREE if str(provider or "").strip().lower() in ("ollama", "local_vision_api") else PAID


def profile_class(profile: Mapping[str, Any]) -> str:
    """The class of a model profile, read the way create_provider reads it."""
    provider = str(profile.get("provider") or "").strip().lower()
    if not provider:
        cloud = profile.get("api_key") or profile.get("cloud_name") or profile.get("cloud_base_url")
        provider = "openai_compat" if cloud else "ollama"
    if provider == "pool" or str(profile.get("model") or "").startswith("pool:"):
        return PAID
    if provider == "openai_compat":
        from graph_model_policy import _profile_kind
        if _profile_kind(profile) == "local_vision_api":
            return FREE
    return provider_class(provider)


def model_class(profile_key: str, profiles: Mapping[str, Any], pools: Mapping[str, Any],
                fallback: str) -> str:
    """The class of what a mode resolves to: a profile, a pool or the default model.

    A pool is free only when every model in it is. A key with no profile is the default model,
    whose class the caller gives as fallback.
    """
    key = str(profile_key or "")
    if key.startswith("pool:"):
        models = (pools.get(key[5:]) or {}).get("models") or []
        if not models:
            return fallback
        free = all(model_class(m, profiles, {}, fallback) == FREE for m in models)
        return FREE if free else PAID
    profile = profiles.get(key)
    if isinstance(profile, Mapping):
        return profile_class(profile)
    return fallback


def hourly_tokens(calls: Iterable[Mapping[str, Any]], now: datetime) -> Dict[str, int]:
    """Tokens of the last hour by class, from token_tracker call records.

    A record's time is read by token_tracker.call_time: UTC, or this machine's local time for the
    old records without a zone. now is aware, or naive local.
    """
    since = now.astimezone(timezone.utc) - WINDOW
    used = {cls: 0 for cls in CLASSES}
    for call in calls:
        moment = call_time(call.get("ts"))
        if moment is None or moment < since:
            continue
        tokens = int(call.get("est_input") or 0) + int(call.get("est_output") or 0)
        used[provider_class(call.get("provider", ""))] += tokens
    return used


@dataclass(frozen=True)
class Change:
    """A pause starting or ending, for the feed."""
    cls: str
    paused: bool
    used: int
    limit: int

    @property
    def resume_below(self) -> int:
        return int(self.limit * RESUME_SHARE)

    def feed(self) -> Dict[str, Any]:
        """type, title, body and data of the feed entry."""
        label = CLASS_LABELS[self.cls]
        data = {
            "class": self.cls,
            "state": "paused" if self.paused else "resumed",
            "tokens_hour": self.used,
            "limit": self.limit,
            "resume_below": self.resume_below,
        }
        if self.paused:
            title = f"⏸ Фон на паузе: бюджет {label} за час исчерпан"
            body = (f"За последний час потрачено {_num(self.used)} токенов при лимите "
                    f"{_num(self.limit)}. Фон не обращается к моделям этого класса, пока за час "
                    f"не наберётся меньше {_num(self.resume_below)}. "
                    f"Чат и задачи, поставленные человеком, работают.")
        elif self.limit:
            title = f"▶ Фон снова работает: бюджет {label} освободился"
            body = f"За последний час потрачено {_num(self.used)} токенов при лимите {_num(self.limit)}."
        else:
            title = f"▶ Фон снова работает: лимит {label} снят"
            body = f"За последний час потрачено {_num(self.used)} токенов."
        return {"type": "background_budget", "title": title, "body": body, "data": data}


class BackgroundBudget:
    """Which classes are paused now, with the hysteresis that keeps the feed quiet."""

    def __init__(self) -> None:
        self.paused: Dict[str, bool] = {cls: False for cls in CLASSES}
        self.used: Dict[str, int] = {cls: 0 for cls in CLASSES}

    def update(self, used: Mapping[str, int], limit: Mapping[str, int]) -> List[Change]:
        """Take this hour's tokens and the limits; return the pauses that started or ended."""
        changes = []
        for cls in CLASSES:
            spent = int(used.get(cls, 0) or 0)
            cap = int(limit.get(cls, 0) or 0)
            self.used[cls] = spent
            if not self.paused[cls]:
                if cap and spent > cap:
                    self.paused[cls] = True
                    changes.append(Change(cls, True, spent, cap))
            elif not cap or spent < cap * RESUME_SHARE:
                self.paused[cls] = False
                changes.append(Change(cls, False, spent, cap))
        return changes

    def blocks(self, cls: str) -> bool:
        return bool(self.paused.get(cls))


def _num(value: int) -> str:
    return f"{int(value):,}".replace(",", " ")


__all__ = [
    "FREE", "PAID", "CLASSES", "CONFIG_KEYS", "DEFAULT_LIMITS", "RESUME_SHARE",
    "limits", "provider_class", "profile_class", "model_class",
    "hourly_tokens", "Change", "BackgroundBudget",
]
