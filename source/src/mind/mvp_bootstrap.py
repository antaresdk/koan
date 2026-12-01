"""MVP bootstrap shim — seed helpers plus MVPRuntime factory.

Идемпотентны: повторный вызов на непустом store ничего не делает.

Used by:
- ``reflections.engine.wire()`` через ``ensure_mvp_types()`` —
  гарантирует что entity-types ``self_health_signal`` и
  ``prediction_gate_verdict`` существуют в SQLite (через
  ``EntityManager._sync_registry_types`` они добавляются автоматически
  на старте, эта функция — defense-in-depth для тестов и старых баз).
- ``cli.py seed-mvp`` — ручной вызов ``bootstrap_minimal()`` после
  миграции старого инстанса.
"""
from __future__ import annotations

from typing import Any

from mvp_runtime import MVPRuntime

# Типы, которые должны существовать на момент старта MVP-стека.
# entity_registry._KNOWN_TYPES уже содержит их; этот список — explicit
# контракт MVP-7 для тестов и ручного seed.
MVP_REQUIRED_TYPES: tuple[str, ...] = (
    "self_health_signal",
    "prediction",
    "prediction_gate_verdict",
    "episode",
    "life_area",
)

DEFAULT_AREA_TITLE = "Default"
DEFAULT_AREA_DESCRIPTION = (
    "Авто-зона, созданная при первом старте MVP. "
    "Гипотеза: уточняется по мере накопления episodes."
)


def ensure_mvp_types(em: Any) -> dict[str, bool]:
    """Гарантировать наличие MVP entity-types в EntityManager.

    Возвращает dict {type_id: created} — True если тип был создан этим
    вызовом, False если уже существовал.

    EntityManager обычно сам синхронизирует _KNOWN_TYPES в SQLite через
    ``_sync_registry_types`` при старте. Эта функция — explicit guard:
    проверяет ``has_type`` и при отсутствии вызывает ``create_type``.
    """
    if em is None:
        return {}
    result: dict[str, bool] = {}
    for type_id in MVP_REQUIRED_TYPES:
        try:
            exists = bool(em.has_type(type_id))
        except Exception:
            exists = False
        if exists:
            result[type_id] = False
            continue
        # Тип отсутствует — создаём. Title/description/icon берём из
        # entity_registry если возможно, иначе фолбэк на type_id.
        title, description, icon, schema = _resolve_typedef(type_id)
        try:
            res = em.create_type(
                type_id,
                title=title,
                description=description,
                icon=icon,
                schema=schema,
            )
            result[type_id] = bool(res and res.get("success"))
        except Exception:
            result[type_id] = False
    return result


def bootstrap_minimal(em: Any) -> dict[str, Any]:
    """Seed одной hypothesis ``life_area`` если их пока нет.

    Идемпотентно: если ≥1 life_area entry уже существует — no-op.

    Returns:
        ``{"created_area_id": str | None, "areas_existing": int}``
    """
    if em is None:
        return {"created_area_id": None, "areas_existing": 0}
    ensure_mvp_types(em)
    try:
        items = em.list_entries("life_area", fields=["*"]).get("items", []) or []
    except Exception:
        items = []
    existing = len(items)
    if existing > 0:
        return {"created_area_id": None, "areas_existing": existing}
    try:
        result = em.add_entry(
            "life_area",
            title=DEFAULT_AREA_TITLE,
            description=DEFAULT_AREA_DESCRIPTION,
            data={
                "area_id": "default",
                "status": "hypothesis",
                "members": [],
                "keywords": [],
                "initiative": "on_request",
            },
        )
    except Exception:
        result = None
    entry_id = _extract_entry_id(result)
    return {"created_area_id": entry_id, "areas_existing": 0}


def build_runtime(**kwargs: Any) -> MVPRuntime:
    """Compatibility shim: the runtime lives in mvp_runtime.MVPRuntime.

    The runtime the core builds reads its own koan folder: user_location answers from graph.where.
    """
    if "koan_root" not in kwargs:
        from body_bridge import koan_root
        kwargs["koan_root"] = koan_root()
    return MVPRuntime(**kwargs)


def _extract_entry_id(result: Any) -> str | None:
    """em.add_entry can return either a raw id or a {success, entry: {id}} dict."""
    if not result:
        return None
    if isinstance(result, dict):
        entry = result.get("entry")
        if isinstance(entry, dict) and entry.get("id") is not None:
            return str(entry["id"])
        if result.get("id") is not None:
            return str(result["id"])
        return None
    return str(result)


def _resolve_typedef(type_id: str) -> tuple[str, str, str, dict | None]:
    """Достать title/description/icon/schema для type_id из реестра."""
    try:
        from entity_registry import build_default_registry
        reg = build_default_registry()
        td = reg.get(type_id)
        if td is not None:
            return (td.title, td.description, td.icon, dict(td.schema) if td.schema else None)
    except Exception:
        pass
    return (type_id, "", "📦", None)
