"""TC-7 — readiness probe.

Сборка ``ReadinessSnapshot`` из живых компонентов Коана: tools,
plugins, resources, knowledge/memory entities, channels, peers,
satellites. Все зависимости опциональны и инжектируются caller'ом
(engine/consciousness) — модуль остаётся pure-logic-style и
тестируемым в изоляции.

Контракт:
    build_readiness_snapshot(
        *,
        tools_manager=None,
        plugin_loader=None,
        resource_connector=None,
        vector_store=None,
        entity_manager=None,
        channel_adapter=None,
        peer_store=None,
        satellite_pairing=None,
        knowledge_type="knowledge_base",
        memory_type="memory",
        extra=None,
    ) -> ReadinessSnapshot

Каждое подсчётное обращение защищено try/except — если зависимость
сломана/отсутствует/не реализует ожидаемый метод, она вносит 0
без обрушения всего snapshot. Это нужно потому, что probe вызывается
в фоне регулярно: один битый компонент не должен ломать readiness loop.

Поиск метрик (best-effort, в порядке приоритета):

* tools_manager:
    * ``list_tools()`` → len; элементы с ``broken``/``failed``/
      ``quarantined`` → tools_failing.
    * fallback ``count()``, ``available_tools()``.
* plugin_loader:
    * ``get_loaded_plugins()`` / ``loaded_plugins()`` / ``list()`` → len.
    * ``failed_plugins()`` / ``get_failed()`` → plugins_failed.
* resource_connector:
    * ``list_resources()`` → resources_known.
    * ``get_resources_status()`` → счёт CONNECTED.
* vector_store:
    * ``count()`` → knowledge_entries (если отдельного entity нет).
* entity_manager:
    * ``count(type_id)`` для knowledge_type / memory_type.
    * fallback ``list_entries(type_id, fields=["id"])`` → len(items).
* channel_adapter:
    * ``status()`` → ``operational``/``connected`` count.
* peer_store: ``list_handshakes()`` / ``list()`` → peers_known.
* satellite_pairing: ``list_paired()`` / ``list()`` → satellites_paired.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from koan_self.infrastructure_readiness import ReadinessSnapshot


# ── helpers ────────────────────────────────────────────────────────


def _safe_call(obj: Any, *names: str) -> Any:
    """Try methods in order; return first non-None / first sucessful.

    Возвращает None если ничего не получилось — caller должен решить
    что делать с результатом (обычно: считать как 0).
    """
    if obj is None:
        return None
    for name in names:
        method = getattr(obj, name, None)
        if method is None:
            continue
        try:
            if callable(method):
                return method()
            return method
        except Exception:
            continue
    return None


def _safe_call_arg(obj: Any, name: str, *args: Any) -> Any:
    """Call obj.name(*args) safely. None on failure."""
    if obj is None:
        return None
    method = getattr(obj, name, None)
    if not callable(method):
        return None
    try:
        return method(*args)
    except Exception:
        return None


def _len_or_zero(value: Any) -> int:
    """len() с защитой от не-сайзеров. None / ошибка → 0."""
    if value is None:
        return 0
    if isinstance(value, int):
        return max(0, value)
    try:
        return len(value)
    except Exception:
        return 0


def _count_failing_tools(tools_iterable: Any) -> int:
    """Считает инструменты с признаком failure/broken/quarantined."""
    if not tools_iterable:
        return 0
    failing = 0
    try:
        for t in tools_iterable:
            if isinstance(t, Mapping):
                if (t.get("broken") or t.get("failed")
                        or t.get("quarantined")):
                    failing += 1
                elif str(t.get("status", "")).lower() in (
                        "broken", "failed", "quarantined", "error"):
                    failing += 1
            else:
                # Иначе считаем здоровым (нет признака failure).
                continue
    except Exception:
        return 0
    return failing


def _count_connected_resources(status_map: Any) -> int:
    """Считает ресурсы со статусом CONNECTED."""
    if not status_map:
        return 0
    connected = 0
    try:
        if isinstance(status_map, Mapping):
            iterable: Iterable[Any] = status_map.values()
        else:
            iterable = status_map
        for entry in iterable:
            if isinstance(entry, Mapping):
                status = str(entry.get("status", "")).upper()
            else:
                status = str(getattr(entry, "status", "")).upper()
            if status == "CONNECTED":
                connected += 1
    except Exception:
        return 0
    return connected


def _count_operational_channels(status: Any) -> int:
    """Считает операционные каналы из ``channel_adapter.status()``."""
    if not status:
        return 0
    operational = 0
    try:
        if isinstance(status, Mapping):
            iterable: Iterable[Any] = status.values()
        else:
            iterable = status
        for entry in iterable:
            if isinstance(entry, Mapping):
                if (entry.get("operational")
                        or entry.get("connected")
                        or entry.get("ready")
                        or str(entry.get("status", "")).lower()
                        in ("operational", "connected", "ready", "active")):
                    operational += 1
            elif bool(entry):
                operational += 1
    except Exception:
        return 0
    return operational


def _entity_count(
    entity_manager: Any, type_id: str,
) -> int:
    """Counts entries via count() or list_entries() fallback."""
    if not entity_manager or not type_id:
        return 0
    n = _safe_call_arg(entity_manager, "count", type_id)
    if isinstance(n, int) and n >= 0:
        return n
    listed = _safe_call_arg(
        entity_manager, "list_entries", type_id,
    )
    if isinstance(listed, Mapping):
        items = listed.get("items") or listed.get("entries") or []
        return _len_or_zero(items)
    return _len_or_zero(listed)


# ── public API ─────────────────────────────────────────────────────


def build_readiness_snapshot(
    *,
    tools_manager: Any = None,
    plugin_loader: Any = None,
    resource_connector: Any = None,
    vector_store: Any = None,
    entity_manager: Any = None,
    channel_adapter: Any = None,
    peer_store: Any = None,
    satellite_pairing: Any = None,
    control_runtime: Any = None,
    knowledge_type: str = "knowledge_base",
    memory_type: str = "memory",
    extra: Optional[Mapping[str, float]] = None,
) -> ReadinessSnapshot:
    """Собирает живой ``ReadinessSnapshot``. Безопасна к битым зависимостям.

    Args:
        tools_manager: ToolsManager-like; ``list_tools()`` или
            ``count()``.
        plugin_loader: ``get_loaded_plugins()`` /
            ``failed_plugins()``.
        resource_connector: ``list_resources()`` /
            ``get_resources_status()``.
        vector_store: ``count()`` — fallback для knowledge.
        entity_manager: ``count(type)`` / ``list_entries(type)`` для
            knowledge_type, memory_type.
        channel_adapter: ``status()`` → mapping/list.
        peer_store: ``list_handshakes()`` / ``list()``.
        satellite_pairing: ``list_paired()`` / ``list()``.
        knowledge_type: имя entity-типа для knowledge counts (default
            ``"knowledge_base"``).
        memory_type: имя entity-типа для memory counts (default
            ``"memory"``).
        extra: дополнительные именованные метрики (passthrough).

    Returns:
        Frozen ``ReadinessSnapshot``. Все поля — int>=0; ``extra`` —
        Mapping[str, float] (может быть пустой).
    """
    # Tools
    tools_list = _safe_call(
        tools_manager, "list_tools", "available_tools", "list",
    )
    tools_count_direct = _safe_call(tools_manager, "count")
    if isinstance(tools_count_direct, int) and tools_count_direct >= 0:
        tools_available = tools_count_direct
    else:
        tools_available = _len_or_zero(tools_list)
    tools_failing = _count_failing_tools(tools_list)

    # Plugins
    plugins_list = _safe_call(
        plugin_loader, "get_loaded_plugins", "loaded_plugins", "list",
    )
    plugins_loaded = _len_or_zero(plugins_list)
    plugins_failed_list = _safe_call(
        plugin_loader, "failed_plugins", "get_failed", "list_failed",
    )
    plugins_failed = _len_or_zero(plugins_failed_list)

    # Resources
    resources_list = _safe_call(resource_connector, "list_resources")
    resources_known = _len_or_zero(resources_list)
    resources_status = _safe_call(
        resource_connector, "get_resources_status",
    )
    resources_connected = _count_connected_resources(resources_status)

    # Knowledge — entity-типа сначала, vector_store — fallback
    knowledge_entries = _entity_count(entity_manager, knowledge_type)
    if knowledge_entries == 0:
        vec_count = _safe_call(vector_store, "count", "size")
        if isinstance(vec_count, int) and vec_count >= 0:
            knowledge_entries = vec_count

    # Memory
    memory_entries = _entity_count(entity_manager, memory_type)

    # Channels
    channels_status = _safe_call(channel_adapter, "status")
    channels_operational = _count_operational_channels(channels_status)

    # Peers
    peers_list = _safe_call(
        peer_store, "list_handshakes", "list", "all",
    )
    peers_known = _len_or_zero(peers_list)

    # Satellites — pairing module legacy + entity-of-truth fallback.
    # Реально подключённые устройства живут в entity 'satellite_device'
    # (создаются при handshake). satellite_pairing-модуль может быть
    # пустым/устаревшим — поэтому сначала спрашиваем entity_manager,
    # и только если он не дал ответа — fall back на pairing-модуль.
    satellites_paired = 0
    if entity_manager is not None:
        satellites_paired = _entity_count(entity_manager, "satellite_device")
    if satellites_paired == 0:
        sat_list = _safe_call(
            satellite_pairing, "list_paired", "list", "all",
        )
        satellites_paired = _len_or_zero(sat_list)

    # CC-F: ControlRuntime stats. Опциональный вызов ``get_stats()``.
    # Когда control_runtime is None (kill-switch) — флаг enabled
    # остаётся False и компонент не входит в readiness-расчёт.
    cc_enabled = False
    cc_total = 0
    cc_rate = 1.0
    cc_open = 0
    cc_escal = 0
    if control_runtime is not None:
        cc_enabled = True
        try:
            stats = control_runtime.get_stats()
            if isinstance(stats, Mapping):
                cc_total = int(stats.get("total_steps", 0) or 0)
                rate = stats.get("success_rate", 1.0)
                try:
                    cc_rate = float(rate)
                except (TypeError, ValueError):
                    cc_rate = 1.0
                cc_open = int(stats.get("circuits_open", 0) or 0)
                cc_escal = int(stats.get("total_escalations", 0) or 0)
        except Exception:
            # Рунтайм жив, но get_stats сломался — считаем нейтральным.
            cc_enabled = True

    # Extra passthrough
    extra_map: dict[str, float] = {}
    if extra:
        try:
            for k, v in extra.items():
                try:
                    extra_map[str(k)] = float(v)
                except (TypeError, ValueError):
                    continue
        except Exception:
            pass

    return ReadinessSnapshot(
        tools_available=tools_available,
        tools_failing=tools_failing,
        plugins_loaded=plugins_loaded,
        plugins_failed=plugins_failed,
        resources_connected=resources_connected,
        resources_known=resources_known,
        knowledge_entries=knowledge_entries,
        memory_entries=memory_entries,
        channels_operational=channels_operational,
        peers_known=peers_known,
        satellites_paired=satellites_paired,
        cc_runtime_enabled=cc_enabled,
        cc_runtime_total_steps=cc_total,
        cc_runtime_success_rate=cc_rate,
        cc_runtime_circuits_open=cc_open,
        cc_runtime_total_escalations=cc_escal,
        extra=extra_map,
    )


__all__ = ["build_readiness_snapshot"]
