"""Phase 4 — predictors (rule-based + LLM wrapper + ensemble).

Все predictor-ы — pure-функции (или объекты, инжектящие LLM-клиент).
Никакого actuator-а: predictor только возвращает кандидатов,
запись/исполнение — задача вышестоящего слоя.

Контракт:
- Вход: `PredictionContext` (текущая activity, текущая area, recent_episodes,
  recent_reflections, pending_tasks).
- Выход: `tuple[Candidate, ...]` — нуль или больше кандидатов.

Rule-based predictor (минимальный, по правилу из roadmap 4.6):
"при возобновлении coding_session в проекте X — подтянуть последние
reflections и pending tasks по area=work, project=X".
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence


# ── контекст ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PredictionContext:
    """Контекст для predictor-а — то, что он видит «сейчас»."""
    now_ts: float
    activity_kind: str = ""
    activity_id: str = ""
    activity_surfaces: tuple[str, ...] = ()
    activity_topics: tuple[str, ...] = ()
    activity_participants: tuple[str, ...] = ()
    area_id: str = ""
    area_health: str = ""                                  # green|yellow|red
    recent_reflections: tuple[str, ...] = ()                # ids
    pending_tasks: tuple[str, ...] = ()                     # ids
    recent_episodes: tuple[str, ...] = ()                   # ids
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Candidate:
    """Один кандидат предсказания."""
    predicted_action: str
    confidence: float
    time_window_sec: int                                    # 30 | 300 | 3600 | 86400
    source: str                                             # "rule" | "llm" | "ensemble"
    rule_name: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    area_id: str = ""
    activity_id: str = ""


# ── rule-based ───────────────────────────────────────────────────────


CODING_RESUME_CONFIDENCE = 0.7
CODING_RESUME_WINDOW_SEC = 300


def coding_resume_predictor(ctx: PredictionContext) -> tuple[Candidate, ...]:
    """Правило: возобновление coding_session → подтянуть reflections+tasks по area.

    Срабатывает только когда:
    - activity_kind == "coding_session";
    - есть привязанная area_id;
    - есть хоть одна pending task ИЛИ хоть одна recent reflection.
    """
    if ctx.activity_kind != "coding_session":
        return ()
    if not ctx.area_id:
        return ()
    if not ctx.pending_tasks and not ctx.recent_reflections:
        return ()

    evidence: dict[str, Any] = {
        "trigger": "coding_session_resume",
        "area_id": ctx.area_id,
        "pending_task_count": len(ctx.pending_tasks),
        "recent_reflection_count": len(ctx.recent_reflections),
    }
    if ctx.activity_surfaces:
        evidence["surfaces"] = list(ctx.activity_surfaces)

    return (
        Candidate(
            predicted_action="surface_context_for_coding_resume",
            confidence=CODING_RESUME_CONFIDENCE,
            time_window_sec=CODING_RESUME_WINDOW_SEC,
            source="rule",
            rule_name="coding_resume",
            evidence=evidence,
            area_id=ctx.area_id,
            activity_id=ctx.activity_id,
        ),
    )


# ── Phase 7: reading_followup ───────────────────────────────────────


READING_FOLLOWUP_CONFIDENCE = 0.55
READING_FOLLOWUP_WINDOW_SEC = 3600


def reading_followup_predictor(ctx: PredictionContext) -> tuple[Candidate, ...]:
    """Правило: активная reading_session → подложить связанные knowledge_base.

    Срабатывает только когда:
    - activity_kind == "reading";
    - есть привязанная area_id;
    - есть хоть одна тема (topic) либо surface (для матчинга knowledge_base).
    """
    if ctx.activity_kind != "reading":
        return ()
    if not ctx.area_id:
        return ()
    if not ctx.activity_topics and not ctx.activity_surfaces:
        return ()

    evidence: dict[str, Any] = {
        "trigger": "reading_session_active",
        "area_id": ctx.area_id,
        "topic_count": len(ctx.activity_topics),
        "surface_count": len(ctx.activity_surfaces),
    }
    if ctx.activity_topics:
        evidence["topics"] = list(ctx.activity_topics)

    return (
        Candidate(
            predicted_action="surface_related_knowledge_for_reading",
            confidence=READING_FOLLOWUP_CONFIDENCE,
            time_window_sec=READING_FOLLOWUP_WINDOW_SEC,
            source="rule",
            rule_name="reading_followup",
            evidence=evidence,
            area_id=ctx.area_id,
            activity_id=ctx.activity_id,
        ),
    )


# Список зарегистрированных rule-predictor функций (Phase 7: добавлен reading_followup).
RULE_PREDICTORS: tuple[Callable[[PredictionContext], tuple[Candidate, ...]], ...] = (
    coding_resume_predictor,
    reading_followup_predictor,
)


def run_rule_predictors(
    ctx: PredictionContext,
    *,
    predictors: Sequence[Callable[[PredictionContext], tuple[Candidate, ...]]] | None = None,
) -> tuple[Candidate, ...]:
    """Выполнить все правила, собрать кандидатов в одну плоскую кортеж."""
    used = predictors if predictors is not None else RULE_PREDICTORS
    out: list[Candidate] = []
    for predictor in used:
        try:
            out.extend(predictor(ctx))
        except Exception:
            # Predictor не должен ломать пайплайн — игнорируем.
            continue
    return tuple(out)


# ── LLM wrapper ──────────────────────────────────────────────────────


# Тип LLM-клиента: callable(prompt) -> list[dict] кандидатов.
# Каждый dict ожидаемо содержит predicted_action / confidence / time_window_sec / evidence.
LLMClient = Callable[[str], Iterable[dict[str, Any]]]


LLM_DEFAULT_WINDOW_SEC = 300
LLM_MAX_CANDIDATES = 3
LLM_MIN_CONFIDENCE = 0.1


def build_llm_prompt(ctx: PredictionContext) -> str:
    """Собрать компактный prompt для LLM-predictor-а."""
    parts = [
        "Ты — предиктор контекста Koan. Дай 1-3 кандидата предсказания.",
        f"now_ts={ctx.now_ts}",
        f"activity_kind={ctx.activity_kind!r} area_id={ctx.area_id!r} health={ctx.area_health!r}",
        f"surfaces={list(ctx.activity_surfaces)}",
        f"topics={list(ctx.activity_topics)}",
        f"participants={list(ctx.activity_participants)}",
        f"pending_tasks={len(ctx.pending_tasks)}",
        f"recent_reflections={len(ctx.recent_reflections)}",
        "Формат ответа: JSON list of {predicted_action, confidence, time_window_sec, evidence}.",
    ]
    return "\n".join(parts)


def llm_predictor(
    ctx: PredictionContext,
    *,
    client: LLMClient,
    max_candidates: int = LLM_MAX_CANDIDATES,
    min_confidence: float = LLM_MIN_CONFIDENCE,
) -> tuple[Candidate, ...]:
    """Запросить у LLM кандидатов; нормализовать в Candidate."""
    if client is None:
        return ()
    prompt = build_llm_prompt(ctx)
    try:
        raw = list(client(prompt))
    except Exception:
        return ()

    out: list[Candidate] = []
    for item in raw:
        if len(out) >= max_candidates:
            break
        if not isinstance(item, dict):
            continue
        action = str(item.get("predicted_action") or "").strip()
        if not action:
            continue
        try:
            conf = float(item.get("confidence") or 0.0)
        except (TypeError, ValueError):
            continue
        if conf < min_confidence:
            continue
        try:
            window = int(item.get("time_window_sec") or LLM_DEFAULT_WINDOW_SEC)
        except (TypeError, ValueError):
            window = LLM_DEFAULT_WINDOW_SEC
        evidence = item.get("evidence") if isinstance(item.get("evidence"), dict) else {}
        out.append(
            Candidate(
                predicted_action=action,
                confidence=max(0.0, min(1.0, conf)),
                time_window_sec=window,
                source="llm",
                rule_name="",
                evidence=dict(evidence),
                area_id=ctx.area_id,
                activity_id=ctx.activity_id,
            )
        )
    return tuple(out)


# ── ensemble ────────────────────────────────────────────────────────


def ensemble(
    rule_candidates: Sequence[Candidate],
    llm_candidates: Sequence[Candidate],
) -> tuple[Candidate, ...]:
    """Слить rule + llm. Rule выигрывает при пересечении по predicted_action.

    Правила:
    - Если rule-кандидат и llm-кандидат имеют одинаковый predicted_action,
      llm-кандидат отбрасывается (rule wins, 4.8).
    - Иначе все остаются.
    - Дубликаты внутри одного источника отсекаются по predicted_action.
    """
    seen_actions: set[str] = set()
    out: list[Candidate] = []

    for cand in rule_candidates:
        if cand.predicted_action in seen_actions:
            continue
        seen_actions.add(cand.predicted_action)
        out.append(cand)

    for cand in llm_candidates:
        if cand.predicted_action in seen_actions:
            continue
        seen_actions.add(cand.predicted_action)
        out.append(cand)

    return tuple(out)


def predict(
    ctx: PredictionContext,
    *,
    llm_client: LLMClient | None = None,
) -> tuple[Candidate, ...]:
    """Главная точка входа: правила + (опционально) LLM → ensemble."""
    rule_cands = run_rule_predictors(ctx)
    llm_cands: tuple[Candidate, ...] = ()
    if llm_client is not None:
        llm_cands = llm_predictor(ctx, client=llm_client)
    return ensemble(rule_cands, llm_cands)


def candidate_to_record_kwargs(
    cand: Candidate,
    *,
    prediction_id: str,
    ts: float | None = None,
) -> dict[str, Any]:
    """Построить kwargs для PredictionRecord из кандидата."""
    return {
        "prediction_id": prediction_id,
        "ts": float(ts if ts is not None else time.time()),
        "predicted_action": cand.predicted_action,
        "confidence": cand.confidence,
        "time_window_sec": cand.time_window_sec,
        "area_id": cand.area_id,
        "activity_id": cand.activity_id,
        "evidence": dict(cand.evidence) | {"source": cand.source, "rule_name": cand.rule_name},
    }


__all__ = [
    "PredictionContext",
    "Candidate",
    "CODING_RESUME_CONFIDENCE",
    "CODING_RESUME_WINDOW_SEC",
    "coding_resume_predictor",
    "READING_FOLLOWUP_CONFIDENCE",
    "READING_FOLLOWUP_WINDOW_SEC",
    "reading_followup_predictor",
    "RULE_PREDICTORS",
    "run_rule_predictors",
    "LLMClient",
    "build_llm_prompt",
    "llm_predictor",
    "ensemble",
    "predict",
    "candidate_to_record_kwargs",
]
