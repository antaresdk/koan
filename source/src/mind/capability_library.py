"""capability_library.py — RG-6: registration helper для resource_capabilities.

Тонкий wrapper для идемпотентной регистрации capability с RG-6 полями
(`goal_aliases`, `target_node_filter`, `start_surface_kinds`, `recipe_refs`,
`composed_of`).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


_CAP_ENTITY_TYPE = "resource_capabilities"


def make_capability_id(name: str) -> str:
    """Стабильный capability_id вида 'capability:{slug}'."""
    slug = (name or "").strip().lower().replace(" ", "_")
    if slug.startswith("capability:"):
        return slug
    return f"capability:{slug}"


def _entity_type_available(em: Any, type_id: str) -> bool:
    if em is None:
        return False
    if hasattr(em, "has_type"):
        try:
            return bool(em.has_type(type_id))
        except Exception:
            return False
    return True


def _safe_list(em: Any, type_id: str) -> List[Dict[str, Any]]:
    if em is None or not hasattr(em, "list_entries"):
        return []
    try:
        result = em.list_entries(type_id, fields=["*"])
    except TypeError:
        try:
            result = em.list_entries(type_id)
        except Exception:
            return []
    except Exception:
        return []
    if not isinstance(result, dict):
        return []
    return [i for i in result.get("items") or [] if isinstance(i, dict)]


def _find_by_signature(em: Any, signature: str) -> Optional[Dict[str, Any]]:
    if not signature:
        return None
    for item in _safe_list(em, _CAP_ENTITY_TYPE):
        data = item.get("data") or {}
        if isinstance(data, dict):
            sig = str(data.get("signature") or data.get("capability_id") or "")
            if sig == signature:
                return item
    return None


def ensure_capability(em: Any,
                      *,
                      name: str,
                      goal_aliases: Optional[List[str]] = None,
                      target_node_filter: Optional[Dict[str, Any]] = None,
                      start_surface_kinds: Optional[List[str]] = None,
                      recipe_refs: Optional[List[str]] = None,
                      composed_of: Optional[List[str]] = None,
                      summary: str = "") -> Optional[str]:
    """Идемпотентно регистрирует capability. Returns capability_id."""
    if not _entity_type_available(em, _CAP_ENTITY_TYPE):
        return None
    if not name:
        return None
    cid = make_capability_id(name)
    now = datetime.now(timezone.utc).isoformat()
    aliases = [str(a).strip() for a in (goal_aliases or []) if str(a).strip()]
    title = name
    description = summary or f"Capability {name}"

    payload: Dict[str, Any] = {
        "signature": cid,
        "capability_id": cid,
        "goal_aliases": aliases,
        "target_node_filter": dict(target_node_filter or {}),
        "start_surface_kinds": list(start_surface_kinds or []),
        "recipe_refs": list(recipe_refs or []),
        "composed_of": list(composed_of or []),
        "status": "active",
        "summary": description,
        "last_seen": now,
        "source_mode": "capability_library",
    }

    existing = _find_by_signature(em, cid)
    if existing is not None and hasattr(em, "update_entry"):
        merged = dict(existing.get("data") or {})
        # Не перетирать non-empty поля пустыми (re-ensure без аргументов
        # не должен затирать капabilitу).
        for key, new_val in payload.items():
            if isinstance(new_val, (list, dict, str)) and not new_val:
                merged.setdefault(key, new_val)
                continue
            merged[key] = new_val
        merged.setdefault("first_seen", existing.get("data", {}).get("first_seen") or now)
        try:
            em.update_entry(_CAP_ENTITY_TYPE,
                            existing.get("id") or existing.get("entry_id"),
                            title=title, description=description, data=merged)
        except Exception:
            pass
        return cid

    payload["first_seen"] = now
    if not hasattr(em, "add_entry"):
        return None
    try:
        em.add_entry(_CAP_ENTITY_TYPE, title=title,
                     description=description, data=payload)
    except Exception:
        return None
    return cid


def get_capability(em: Any, capability_id: str) -> Optional[Dict[str, Any]]:
    return _find_by_signature(em, capability_id)


def list_capabilities(em: Any) -> List[Dict[str, Any]]:
    """Все активные capabilities."""
    return [
        item for item in _safe_list(em, _CAP_ENTITY_TYPE)
        if (item.get("data") or {}).get("status", "active") == "active"
    ]


__all__ = [
    "make_capability_id", "ensure_capability",
    "get_capability", "list_capabilities",
]
