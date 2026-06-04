"""UGVL area linker — связывает завершённую activity с life_area.

Pure-функции, observe-only. Не импортирует actuator-ы и не пишет в storage —
только возвращает решение, которое вызывающий код может сохранить как
`area_history` запись.

Правила выбора зоны (по убыванию приоритета):

1. Явный hint в payload (например, `area_id` уже выставлен) — wins.
2. Совпадение хотя бы одного `member` зоны с `participants` активности.
3. Совпадение `keyword` зоны с `topics` или `surfaces` активности.
4. Никаких догадок при нулевых уликах — вернуть `None`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True, slots=True)
class AreaSpec:
    """Описание зоны для линкера."""
    area_id: str
    members: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LinkDecision:
    """Решение линкера."""
    area_id: str | None
    reason: str  # "hint" | "member_match" | "keyword_match" | "no_match"
    matched_terms: tuple[str, ...] = ()


def _normalize(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(v.strip().lower() for v in values if isinstance(v, str) and v.strip())


def link_activity_to_area(
    *,
    activity: dict[str, Any],
    areas: Iterable[AreaSpec],
    hint_area_id: str | None = None,
) -> LinkDecision:
    """Подобрать area_id по правилам.

    activity: dict с полями kind/participants/topics/surfaces (как у ActivitySnapshot).
    areas: известные зоны (например, slice work/family/infra).
    hint_area_id: явная подсказка (если уже проставлена).
    """
    areas_list = list(areas)
    known_ids = {a.area_id for a in areas_list}

    if hint_area_id and hint_area_id in known_ids:
        return LinkDecision(area_id=hint_area_id, reason="hint")

    participants = _normalize(activity.get("participants") or ())
    topics = _normalize(activity.get("topics") or ())
    surfaces = _normalize(activity.get("surfaces") or ())
    haystack_text = topics + surfaces

    # Member match — приоритетнее keyword.
    for area in areas_list:
        members = _normalize(area.members)
        hits = tuple(p for p in participants if p in members)
        if hits:
            return LinkDecision(area_id=area.area_id, reason="member_match", matched_terms=hits)

    # Keyword match по topics/surfaces.
    for area in areas_list:
        keywords = _normalize(area.keywords)
        if not keywords:
            continue
        hits = tuple(k for k in keywords if any(k in h for h in haystack_text))
        if hits:
            return LinkDecision(area_id=area.area_id, reason="keyword_match", matched_terms=hits)

    return LinkDecision(area_id=None, reason="no_match")


__all__ = [
    "AreaSpec",
    "LinkDecision",
    "link_activity_to_area",
]
