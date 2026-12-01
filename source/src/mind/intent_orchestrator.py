"""intent_orchestrator.py — RG-6: end-to-end intent execution.

Связывает intent_matcher → access_ranker → маршрут общего графа → recipe_executor
в единый pipeline. Тонкий слой поверх готовых модулей: НЕ дублирует их
логику, только склеивает.

Контракт:
  execute_intent(em, query, *, executor_resolver, ...) → IntentResult

Каждый этап может degrade gracefully:
  - match    → если нет кандидатов, fail("match")
  - rank     → если access_points пустые, fallback на capability.recipe_refs
               напрямую (zero-hop plan)
  - plan     → без пути рецепт идёт напрямую (capability.recipe_refs[0]);
               маршрут общего графа, если он есть, должен быть исполним
  - execute  → success/fail по RecipeRunReport

Все fallback'и пишутся в IntentResult.report["fallbacks"] для диагностики.

Путь (ГР-11, П7) ищется в общем графе ресурсов: `route_to` ведёт от экрана, который
последним назвал graph.where, к экрану нужного вида (`graph_route_to`). Рецепт
запускается, только если маршрут исполним или идти никуда не надо; где глаза ничего
не назвали, ничего не запускается (I-0425). Без общего графа пути нет: рецепт идёт
напрямую, как прежде при неизвестном месте; старый граф не читается (ГР-13).
Исполняет по-прежнему recipe_executor, каждый шаг проходит одобрение ControlRuntime
(K-0218).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from access_ranker import StatusProviderFn, rank_access_points
from capability_registry import CapabilityRegistry
from contracts.context_packet import TargetRef
from intent_interpreter import interpret_channel_send_intent
from intent_matcher import EncoderFn, match
from recipe_executor import ExecutorResolver, RecipeRunReport, execute_recipe


_CAP_ENTITY_TYPE = "resource_capabilities"
_AP_ENTITY_TYPE = "access_points"

# Маршрут к экрану одного из видов: ответ graph_read.route_to_kind или None без общего графа.
RouteToFn = Callable[[List[str]], Optional[Dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class IntentResult:
    success: bool
    failed_at: str = ""  # "" | "match" | "rank" | "plan" | "execute"
    capability_id: str = ""
    matched_alias: str = ""
    access_point_id: str = ""
    plan_steps: int = 0
    recipe_id: str = ""
    recipe_report: Optional[RecipeRunReport] = None
    reason: str = ""
    fallbacks: List[str] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MVPIntent:
    capability_id: str
    target: TargetRef
    intent_summary: str = ""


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


def _get_capability(em: Any, capability_id: str) -> Optional[Dict[str, Any]]:
    for item in _safe_list(em, _CAP_ENTITY_TYPE):
        data = item.get("data") or {}
        if isinstance(data, dict):
            cid = str(data.get("capability_id") or data.get("signature") or "")
            if cid == capability_id:
                return item
    return None


def _filter_access_points(em: Any,
                          target_node_filter: Mapping[str, Any]
                          ) -> List[Dict[str, Any]]:
    """Возвращает access_points, чьи целевые ноды удовлетворяют фильтру.

    Минимальная реализация: матч по полям access_point.data, либо если ap
    хранит target_node — по нему. Если фильтр пуст — возвращаем все.
    """
    aps = _safe_list(em, _AP_ENTITY_TYPE)
    if not target_node_filter:
        return aps
    out: List[Dict[str, Any]] = []
    for ap in aps:
        data = ap.get("data") or {}
        if not isinstance(data, dict):
            continue
        ok = True
        for key, expected in target_node_filter.items():
            actual = data.get(key)
            if isinstance(expected, str) and "*" in expected:
                # wildcard: prefix match до '*'
                prefix = expected.split("*", 1)[0]
                if not str(actual or "").startswith(prefix):
                    ok = False
                    break
            elif actual != expected:
                ok = False
                break
        if ok:
            out.append(ap)
    return out


def graph_route_to(root: Any) -> Optional[RouteToFn]:
    """П7: маршрут по общему графу корня koan от экрана, где глаза сейчас.

    Граф и ответ глаз читаются при вызове, не при сборке. Ответ старше порога или
    не узнанный экран — это незнание места: маршрут отказывает (I-0425).
    """
    if root is None:
        return None

    def route_to(kinds: List[str]) -> Optional[Dict[str, Any]]:
        import body_bridge
        try:
            reader = body_bridge.graph_reader(root, general_only=True)
        except Exception:
            return {"success": False, "reason": "graph_unreadable", "steps": [],
                    "executable": False, "via_launcher": False, "target": None}
        if reader is None:
            return None
        where = body_bridge.where_now(root) or {}
        known = where.get("outcome") == "known" and not where.get("stale")
        return reader.route_to_kind(where.get("node") if known else None, list(kinds))

    return route_to


def execute_intent(em: Any,
                   query: str,
                   *,
                   executor_resolver: ExecutorResolver,
                   encoder: Optional[EncoderFn] = None,
                   status_provider: Optional[StatusProviderFn] = None,
                   dry_run: bool = False,
                   runtime_args: Optional[Dict[str, Any]] = None,
                   route_to: Optional[RouteToFn] = None
                   ) -> IntentResult:
    """End-to-end intent execution через граф."""
    fallbacks: List[str] = []
    extra: Dict[str, Any] = {}

    # ── 1. Match ──
    candidates = match(em, query, top_n=3, encoder=encoder)
    if not candidates:
        return IntentResult(success=False, failed_at="match",
                            reason="no_capability_matched",
                            fallbacks=fallbacks, extra=extra)
    best = candidates[0]
    capability = _get_capability(em, best.capability_id)
    if capability is None:
        return IntentResult(success=False, failed_at="match",
                            capability_id=best.capability_id,
                            matched_alias=best.matched_alias,
                            reason="capability_entity_missing",
                            fallbacks=fallbacks, extra=extra)
    cap_data = capability.get("data") or {}
    extra["match_score"] = best.score
    extra["match_reason"] = best.reason

    # ── 2. Rank access_points ──
    target_filter = dict(cap_data.get("target_node_filter") or {})
    available_aps = _filter_access_points(em, target_filter)
    chosen_ap_id = ""
    if available_aps:
        ranked = rank_access_points(cap_data, available_aps,
                                    status_provider=status_provider)
        if ranked:
            chosen_ap_id = ranked[0].access_point_id
            extra["ranked_top_score"] = ranked[0].score
        else:
            fallbacks.append("rank_returned_empty")
    else:
        fallbacks.append("no_access_points_for_filter")

    # ── 3. Plan path (best-effort) ──
    recipe_ids = [str(r) for r in (cap_data.get("recipe_refs") or []) if r]
    chosen_recipe_id = ""
    start_surface_kinds = list(cap_data.get("start_surface_kinds") or [])
    route: Optional[Dict[str, Any]] = None
    if start_surface_kinds and route_to is not None:
        route = route_to(start_surface_kinds)

    if route is not None:
        # П7: путь из общего графа ресурсов; тексты экрана в него не попадают (I-0414).
        extra["graph_route"] = {
            "reason": route.get("reason"),
            "target": route.get("target"),
            "graph": route.get("graph"),
            "steps": len(route.get("steps") or []),
            "executable": bool(route.get("executable")),
            "via_launcher": bool(route.get("via_launcher")),
        }
        if not route.get("success"):
            fallbacks.append(f"plan_failed:{route.get('reason') or 'no_route'}")
    elif start_surface_kinds:
        fallbacks.append("no_general_graph")

    # ── 4. Pick recipe ──
    if not recipe_ids:
        return IntentResult(
            success=False, failed_at="plan",
            capability_id=best.capability_id,
            matched_alias=best.matched_alias,
            access_point_id=chosen_ap_id,
            reason="no_recipe_refs_on_capability",
            fallbacks=fallbacks, extra=extra,
        )
    chosen_recipe_id = recipe_ids[0]

    plan_steps = len(route.get("steps") or []) if route is not None and route.get("success") else 0
    if not plan_steps:
        fallbacks.append("used_direct_recipe")

    if route is not None and not (route.get("success") and (route.get("executable") or not plan_steps)):
        # Рецепт идёт, только если путь исполним по общему графу или идти некуда.
        reason = "graph_route_not_executable" if route.get("success") else str(route.get("reason") or "no_route")
        return IntentResult(False, failed_at="plan", capability_id=best.capability_id,
                            access_point_id=chosen_ap_id, recipe_id=chosen_recipe_id,
                            reason=reason, fallbacks=fallbacks, extra=extra)

    # ── 5. Execute ──
    if dry_run:
        return IntentResult(
            success=True, failed_at="",
            capability_id=best.capability_id,
            matched_alias=best.matched_alias,
            access_point_id=chosen_ap_id,
            plan_steps=plan_steps,
            recipe_id=chosen_recipe_id,
            reason="dry_run",
            fallbacks=fallbacks, extra=extra,
        )

    report = execute_recipe(
        em, chosen_recipe_id,
        executor_resolver=executor_resolver,
        runtime_args=runtime_args,
    )
    if report.success:
        return IntentResult(
            success=True, failed_at="",
            capability_id=best.capability_id,
            matched_alias=best.matched_alias,
            access_point_id=chosen_ap_id,
            plan_steps=plan_steps,
            recipe_id=chosen_recipe_id,
            recipe_report=report,
            reason="executed",
            fallbacks=fallbacks, extra=extra,
        )
    return IntentResult(
        success=False, failed_at="execute",
        capability_id=best.capability_id,
        matched_alias=best.matched_alias,
        access_point_id=chosen_ap_id,
        plan_steps=plan_steps,
        recipe_id=chosen_recipe_id,
        recipe_report=report,
        reason=report.reason or "recipe_failed",
        fallbacks=fallbacks, extra=extra,
    )


def resolve_mvp_intent(
    text: str,
    *,
    registry: CapabilityRegistry | None = None,
) -> MVPIntent:
    """Resolve a user text command to the MVP capability/target contract."""
    runtime_registry = registry or CapabilityRegistry()
    normalized = str(text or "").strip()
    lowered = normalized.lower()
    if _looks_like_add_email(normalized):
        runtime_registry.require_spec("add_email_channel")
        return MVPIntent(
            capability_id="add_email_channel",
            target=TargetRef("mailbox", _email_ref_from_text(normalized)),
            intent_summary=normalized,
        )
    if any(token in lowered for token in ("send", "отправ", "reply", "ответ", "draft", "ask", "напиш", "спрос")):
        runtime_registry.require_spec("send_message")
        send_intent = interpret_channel_send_intent(normalized)
        if send_intent is not None:
            return MVPIntent(
                capability_id="send_message",
                target=TargetRef("channel", send_intent.target_ref),
                intent_summary=send_intent.intent_summary(),
            )
        return MVPIntent(
            capability_id="send_message",
            target=TargetRef("channel", _channel_ref_from_text(normalized)),
            intent_summary=normalized,
        )
    if "channel" in lowered or "chat" in lowered or "канал" in lowered or "чат" in lowered:
        runtime_registry.require_spec("read_channel")
        return MVPIntent(
            capability_id="read_channel",
            target=TargetRef("channel", _channel_ref_from_text(normalized)),
            intent_summary=normalized,
        )
    if "email" in lowered or "mail" in lowered or "почт" in lowered:
        runtime_registry.require_spec("check_email")
        return MVPIntent(
            capability_id="check_email",
            target=TargetRef("mailbox", "primary"),
            intent_summary=normalized,
        )
    if any(token in lowered for token in ("где я", "что я делаю", "where am i", "what am i doing", "user location", "моё местоположение")):
        runtime_registry.require_spec("user_location")
        return MVPIntent(
            capability_id="user_location",
            target=TargetRef("device", "primary"),
            intent_summary=normalized,
        )
    runtime_registry.require_spec("person_status")
    return MVPIntent(
        capability_id="person_status",
        target=TargetRef("person", _person_ref_from_text(normalized)),
        intent_summary=normalized,
    )


def _person_ref_from_text(text: str) -> str:
    words = [part.strip(" ?!.,:;\"'") for part in str(text or "").split()]
    words = [word for word in words if word]
    if not words:
        return "unknown"
    return words[-1]


def _channel_ref_from_text(text: str) -> str:
    words = [part.strip(" ?!.,:;\"'") for part in str(text or "").split()]
    for word in reversed(words):
        if ":" in word:
            return word
        if word.startswith("@"):
            return f"telegram:{word}"
    return "telegram:primary"


_EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)


def _looks_like_add_email(text: str) -> bool:
    lowered = str(text or "").lower()
    has_email_word = any(token in lowered for token in ("email", "e-mail", "mail", "почт", "ящик"))
    has_add_word = any(token in lowered for token in ("add", "connect", "setup", "register", "добав", "подключ", "настрой", "зарегистр"))
    return has_email_word and has_add_word


def _email_ref_from_text(text: str) -> str:
    match = _EMAIL_RE.search(str(text or ""))
    return match.group(0).lower() if match else "primary"


__all__ = ["IntentResult", "MVPIntent", "execute_intent", "resolve_mvp_intent"]
