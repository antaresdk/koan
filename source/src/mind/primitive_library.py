"""primitive_library.py — RG-5: control primitives и recipes для устройств.

Слой L5 (Control). Действия выделены из плагинов в `control_primitives`,
привязаны к surface/device и переиспользуются recipes-композициями.

Ключевые сущности:
  - `control_primitives` — единичные действия (tap_xy, swipe, relay_unlock, ...).
  - `recipes` — последовательность primitive-вызовов с аргументами.

Идемпотентность:
  - Primitive дедуплицируется по `signature = f"{kind}:{belongs}[:{discriminator}]"`.
  - Recipe — по `recipe_id = signature`, обычно `f"recipe:{name}"`.

Executor:
  - `recipe_executor.py` исполняет recipe через resolver(executor_ref) → callable.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


_PRIMITIVE_ENTITY_TYPE = "control_primitives"
_RECIPE_ENTITY_TYPE = "recipes"


# Известные primitive_kind (используется для валидации).
PRIMITIVE_KIND_TAP_XY = "tap_xy"
PRIMITIVE_KIND_SWIPE = "swipe"
PRIMITIVE_KIND_DOM_CLICK = "dom_click"
PRIMITIVE_KIND_DOM_FILL = "dom_fill"
PRIMITIVE_KIND_HOTKEY = "hotkey"
PRIMITIVE_KIND_SHELL_CMD = "shell_cmd"
PRIMITIVE_KIND_RELAY_UNLOCK = "relay_unlock"
PRIMITIVE_KIND_WAKE_SCREEN = "wake_screen"
PRIMITIVE_KIND_OPEN_APP = "open_app"
PRIMITIVE_KIND_ADB_SHELL = "adb_shell"

_KNOWN_PRIMITIVE_KINDS = frozenset({
    PRIMITIVE_KIND_TAP_XY, PRIMITIVE_KIND_SWIPE,
    PRIMITIVE_KIND_DOM_CLICK, PRIMITIVE_KIND_DOM_FILL,
    PRIMITIVE_KIND_HOTKEY, PRIMITIVE_KIND_SHELL_CMD,
    PRIMITIVE_KIND_RELAY_UNLOCK, PRIMITIVE_KIND_WAKE_SCREEN,
    PRIMITIVE_KIND_OPEN_APP, PRIMITIVE_KIND_ADB_SHELL,
})


# ── helpers ──────────────────────────────────────────────────────────────────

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


def _find_by_signature(em: Any, type_id: str, signature: str) -> Optional[Dict[str, Any]]:
    if not signature:
        return None
    for item in _safe_list(em, type_id):
        data = item.get("data") or {}
        if isinstance(data, dict) and str(data.get("signature") or "") == signature:
            return item
    return None


def make_primitive_id(primitive_kind: str,
                      belongs_to: str,
                      discriminator: str = "") -> str:
    """Стабильный signature для primitive."""
    base = f"{primitive_kind}:{belongs_to}"
    disc = (discriminator or "").strip().lower()
    if disc:
        return f"{base}:{disc}"
    return base


def make_recipe_id(name: str) -> str:
    """Стабильный recipe_id вида 'recipe:{slug}'."""
    slug = (name or "").strip().lower().replace(" ", "_")
    if slug.startswith("recipe:"):
        return slug
    return f"recipe:{slug}"


# ── public API: primitives ──────────────────────────────────────────────────

def ensure_primitive(em: Any,
                     *,
                     primitive_kind: str,
                     belongs_to_node_id: str,
                     belongs_to_surface_id: str = "",
                     discriminator: str = "",
                     label: str = "",
                     args_schema: Optional[Dict[str, Any]] = None,
                     executor_ref: Optional[Dict[str, Any]] = None,
                     summary: str = "") -> Optional[str]:
    """Идемпотентно регистрирует control_primitive.

    Returns primitive signature (id) или None.
    """
    if not _entity_type_available(em, _PRIMITIVE_ENTITY_TYPE):
        return None
    if not primitive_kind or not belongs_to_node_id:
        return None
    # Допустимые primitive_kind не ограничиваем strict, но предупреждаем
    # через summary для unknown.
    belongs = belongs_to_surface_id or belongs_to_node_id
    sig = make_primitive_id(primitive_kind, belongs, discriminator)
    now = datetime.now(timezone.utc).isoformat()

    title = label or sig
    description = summary or f"{primitive_kind} on {belongs}"

    payload: Dict[str, Any] = {
        "signature": sig,
        "primitive_id": sig,
        "primitive_kind": primitive_kind,
        "primitive_action": primitive_kind,  # legacy mirror
        "belongs_to_node_id": belongs_to_node_id,
        "belongs_to_surface_id": belongs_to_surface_id,
        "args_schema": dict(args_schema or {}),
        "executor_ref": dict(executor_ref or {}),
        "status": "active",
        "summary": description,
        "last_seen": now,
        "source_mode": "primitive_library",
    }

    existing = _find_by_signature(em, _PRIMITIVE_ENTITY_TYPE, sig)
    if existing is not None and hasattr(em, "update_entry"):
        merged = dict(existing.get("data") or {})
        merged.update(payload)
        merged.setdefault("first_seen", existing.get("data", {}).get("first_seen") or now)
        try:
            em.update_entry(_PRIMITIVE_ENTITY_TYPE,
                            existing.get("id") or existing.get("entry_id"),
                            title=title, description=description, data=merged)
        except Exception:
            pass
        return sig

    payload["first_seen"] = now
    if not hasattr(em, "add_entry"):
        return None
    try:
        em.add_entry(_PRIMITIVE_ENTITY_TYPE, title=title,
                     description=description, data=payload)
    except Exception:
        return None
    return sig


# ── public API: recipes ─────────────────────────────────────────────────────

def ensure_recipe(em: Any,
                  *,
                  name: str,
                  recipe_kind: str = "composed",
                  belongs_to_node_id: str = "",
                  from_surface_id: str = "",
                  to_surface_id: str = "",
                  steps: Optional[List[Dict[str, Any]]] = None,
                  summary: str = "") -> Optional[str]:
    """Идемпотентно регистрирует recipe.

    `steps` — list of dicts: `{"primitive_id": ..., "args": {...},
    "on_failure": "abort|skip", "optional": bool}`.
    Returns recipe_id или None.
    """
    if not _entity_type_available(em, _RECIPE_ENTITY_TYPE):
        return None
    if not name:
        return None
    rid = make_recipe_id(name)
    now = datetime.now(timezone.utc).isoformat()
    norm_steps = [dict(s) for s in (steps or []) if isinstance(s, dict)]

    title = name
    description = summary or f"Recipe {name} ({len(norm_steps)} steps)"

    payload: Dict[str, Any] = {
        "signature": rid,
        "recipe_id": rid,
        "recipe_kind": recipe_kind,
        "belongs_to_node_id": belongs_to_node_id,
        "from_surface_id": from_surface_id,
        "to_surface_id": to_surface_id,
        "steps": norm_steps,
        "step_count": len(norm_steps),
        "status": "active",
        "summary": description,
        "last_seen": now,
        "source_mode": "primitive_library",
    }

    existing = _find_by_signature(em, _RECIPE_ENTITY_TYPE, rid)
    if existing is not None and hasattr(em, "update_entry"):
        merged = dict(existing.get("data") or {})
        # Preserve counters.
        merged.update(payload)
        merged["attempts"] = int(existing.get("data", {}).get("attempts", 0) or 0)
        merged["successes"] = int(existing.get("data", {}).get("successes", 0) or 0)
        merged.setdefault("first_seen", existing.get("data", {}).get("first_seen") or now)
        try:
            em.update_entry(_RECIPE_ENTITY_TYPE,
                            existing.get("id") or existing.get("entry_id"),
                            title=title, description=description, data=merged)
        except Exception:
            pass
        return rid

    payload["first_seen"] = now
    payload["attempts"] = 0
    payload["successes"] = 0
    if not hasattr(em, "add_entry"):
        return None
    try:
        em.add_entry(_RECIPE_ENTITY_TYPE, title=title,
                     description=description, data=payload)
    except Exception:
        return None
    return rid


def get_recipe(em: Any, recipe_id: str) -> Optional[Dict[str, Any]]:
    """Возвращает полный entry recipe или None."""
    return _find_by_signature(em, _RECIPE_ENTITY_TYPE, recipe_id)


def get_primitive(em: Any, primitive_id: str) -> Optional[Dict[str, Any]]:
    """Возвращает полный entry primitive или None."""
    return _find_by_signature(em, _PRIMITIVE_ENTITY_TYPE, primitive_id)


def bump_recipe_stats(em: Any, recipe_id: str, *, success: bool) -> None:
    """Инкрементирует attempts (+ successes если success=True)."""
    existing = _find_by_signature(em, _RECIPE_ENTITY_TYPE, recipe_id)
    if existing is None or not hasattr(em, "update_entry"):
        return
    data = dict(existing.get("data") or {})
    data["attempts"] = int(data.get("attempts", 0) or 0) + 1
    if success:
        data["successes"] = int(data.get("successes", 0) or 0) + 1
    data["last_seen"] = datetime.now(timezone.utc).isoformat()
    try:
        em.update_entry(_RECIPE_ENTITY_TYPE,
                        existing.get("id") or existing.get("entry_id"),
                        data=data)
    except Exception:
        pass


def list_known_recipes_for_surface(em: Any,
                                   surface_id: str,
                                   *,
                                   match: str = "from",
                                   require_success: bool = True,
                                   limit: int = 10
                                   ) -> List[Dict[str, Any]]:
    """RG-12: known successful recipes that touch ``surface_id``.

    Args:
      em: EntityManager (may be None — empty list returned).
      surface_id: surface id to match.
      match: "from" → filter by ``from_surface_id`` (i.e. recipes that
             begin at the stuck surface); "to" → filter by ``to_surface_id``
             (i.e. recipes that lead into the surface); "any" → either.
      require_success: keep only entries with ``successes >= 1``.
      limit: cap on returned entries.

    Returns: list of recipe ``data`` dicts sorted by success rate desc,
    then by ``successes`` desc, then ``last_seen`` desc.
    Empty list if recipes type is unavailable.
    """
    if not surface_id:
        return []
    if not _entity_type_available(em, _RECIPE_ENTITY_TYPE):
        return []
    if match not in ("from", "to", "any"):
        match = "from"
    rows = _safe_list(em, _RECIPE_ENTITY_TYPE)
    out: List[Dict[str, Any]] = []
    for row in rows:
        data = row.get("data") or {}
        if not isinstance(data, dict):
            continue
        from_id = str(data.get("from_surface_id") or "")
        to_id = str(data.get("to_surface_id") or "")
        if match == "from" and from_id != surface_id:
            continue
        if match == "to" and to_id != surface_id:
            continue
        if match == "any" and surface_id not in (from_id, to_id):
            continue
        attempts = int(data.get("attempts", 0) or 0)
        successes = int(data.get("successes", 0) or 0)
        if require_success and successes < 1:
            continue
        rate = (successes / attempts) if attempts > 0 else 0.0
        out.append({
            "recipe_id": data.get("recipe_id") or data.get("signature") or "",
            "recipe_kind": data.get("recipe_kind") or "",
            "from_surface_id": from_id,
            "to_surface_id": to_id,
            "steps": list(data.get("steps") or []),
            "attempts": attempts,
            "successes": successes,
            "success_rate": rate,
            "last_seen": data.get("last_seen") or "",
            "summary": data.get("summary") or "",
        })
    out.sort(key=lambda r: (r["success_rate"], r["successes"], r["last_seen"]),
             reverse=True)
    return out[: max(1, int(limit))]


__all__ = [
    "PRIMITIVE_KIND_TAP_XY", "PRIMITIVE_KIND_SWIPE", "PRIMITIVE_KIND_DOM_CLICK",
    "PRIMITIVE_KIND_DOM_FILL", "PRIMITIVE_KIND_HOTKEY", "PRIMITIVE_KIND_SHELL_CMD",
    "PRIMITIVE_KIND_RELAY_UNLOCK", "PRIMITIVE_KIND_WAKE_SCREEN",
    "PRIMITIVE_KIND_OPEN_APP", "PRIMITIVE_KIND_ADB_SHELL",
    "make_primitive_id", "make_recipe_id",
    "ensure_primitive", "ensure_recipe",
    "get_recipe", "get_primitive", "bump_recipe_stats",
    "list_known_recipes_for_surface",
    "find_nodes_with_capability",
]


# ── RG-13: capability lookup ────────────────────────────────────────────────

_CAPABILITY_NODE_TYPES = ("device_nodes", "resource_nodes")


def find_nodes_with_capability(em: Any,
                               capability: str,
                               *,
                               type_id: Optional[str] = None,
                               limit: int = 10
                               ) -> List[Dict[str, Any]]:
    """RG-13: nodes that advertise ``capability``.

    Args:
      em: EntityManager (None → empty list).
      capability: capability name to match (case-insensitive).
      type_id: restrict to one node entity type ("device_nodes" or
               "resource_nodes"). If None, both are searched.
      limit: cap on returned entries.

    Returns: list of normalized node dicts with at least
      ``id``, ``node_type``, ``label``, ``capabilities``, ``last_seen``.
    Sorted by ``last_seen`` desc (string sort — ISO timestamps).
    Empty list if neither type is available.
    """
    if em is None or not capability:
        return []
    cap = str(capability).strip().lower()
    if not cap:
        return []
    targets = (type_id,) if type_id else _CAPABILITY_NODE_TYPES
    out: List[Dict[str, Any]] = []
    for node_type in targets:
        if not _entity_type_available(em, node_type):
            continue
        for row in _safe_list(em, node_type):
            data = row.get("data") or {}
            if not isinstance(data, dict):
                continue
            caps = data.get("capabilities") or []
            if isinstance(caps, str):
                caps_norm = [caps.lower()]
            elif isinstance(caps, (list, tuple, set)):
                caps_norm = [str(c).lower() for c in caps]
            else:
                caps_norm = []
            if cap not in caps_norm:
                continue
            out.append({
                "id": row.get("id") or row.get("entry_id") or "",
                "node_type": node_type,
                "label": row.get("title") or data.get("label") or "",
                "capabilities": list(caps_norm),
                "last_seen": data.get("last_seen") or "",
                "data": dict(data),
            })
    out.sort(key=lambda r: r["last_seen"], reverse=True)
    return out[: max(1, int(limit))]
