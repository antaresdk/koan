"""Phase 8 — onboarding, privacy & telemetry для доверенных тестеров.

Слой строго **observe + decide**: ни один из методов не делает actuator-вызовов
(никаких click, кейпрессов, network отправок). Реальная отправка телеметрии
делегируется вызывающему коду — здесь только агрегаторы и санитайзеры.

Что есть:
- `TRUSTED_TESTER_BUNDLE_FLAGS` — целевой профиль feature-флагов.
  Все three_layers контуры по умолчанию OFF (roadmap §8.1).
- `apply_bundle(flags, profile)` — записать в FeatureFlags только те ключи,
  которых ещё нет (не перетирает осознанные изменения пользователя).
- `OnboardingPlan` / `build_onboarding_plan()` — список шагов для пользователя.
- `create_areas_from_plan()` / `create_default_area_policies()` — материализация
  через EntityManager (если передали).
- `PrivacySummary` / `summarize_user_profile()` — «покажи, что ты обо мне знаешь».
- `forget_area_plan()` — список сущностей, которые удалятся при forget.
- `execute_forget_area()` — фактический forget через EntityManager (только
  не audit_protected типы).
- `TelemetrySnapshot` / `build_telemetry_snapshot()` — агрегированная метрика
  без контента (hit_rate, fp_rate, n_areas, активные слои).
- `is_telemetry_allowed(flags)` — opt-in gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from feature_flags import (
    AUL_ENABLED,
    CC_RUNTIME_ENABLED,
    KSL_PEER_ENABLED,
    KSL_SELF_EVALUATOR_ENABLED,
    PREDICTION_ENABLED,
    TELEMETRY_OPT_IN,
    UGVL_ENABLED,
)


# ── bundle profile ─────────────────────────────────────────────────


# Roadmap §8.1: для тестеров feature flags по умолчанию выключены для всех
# слоёв выше autonomy. Включает их пользователь явно через onboarding.
TRUSTED_TESTER_BUNDLE_FLAGS: dict[str, bool] = {
    CC_RUNTIME_ENABLED: False,
    AUL_ENABLED: False,
    UGVL_ENABLED: False,
    PREDICTION_ENABLED: False,
    KSL_SELF_EVALUATOR_ENABLED: False,
    KSL_PEER_ENABLED: False,
    TELEMETRY_OPT_IN: False,
}


def apply_bundle(
    flags_obj: Any,
    profile: Mapping[str, bool] | None = None,
    *,
    overwrite: bool = False,
) -> dict[str, bool]:
    """Записать профиль в FeatureFlags-like объект.

    `flags_obj` должен иметь методы `get(key, default)` и `set(key, value)`.
    Возвращает dict {flag: applied_value} только тех ключей, которые мы
    действительно записали.
    Если `overwrite=False` и ключ уже выставлен — оставляем как есть.
    """
    profile = dict(profile if profile is not None else TRUSTED_TESTER_BUNDLE_FLAGS)
    applied: dict[str, bool] = {}
    sentinel = object()
    for key, target in profile.items():
        current = flags_obj.get(key, sentinel)
        if current is sentinel or overwrite:
            flags_obj.set(key, bool(target))
            applied[key] = bool(target)
    return applied


# ── onboarding ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class OnboardingStep:
    """Один шаг визарда онбординга."""
    key: str
    title: str
    description: str
    required: bool = True
    suggested_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OnboardingPlan:
    """Полный список шагов: какие зоны создать, что выбрать."""
    steps: tuple[OnboardingStep, ...]


def build_onboarding_plan() -> OnboardingPlan:
    """Roadmap §8.2 — minimal интерактив для тестера."""
    steps = (
        OnboardingStep(
            key="create_areas",
            title="Создайте свои зоны жизни",
            description=(
                "Назовите 2-5 зон, которые важны для вас (например: работа, "
                "семья, обучение). Koan будет привязывать активности к ним."
            ),
            suggested_values=("work", "family", "learning", "health", "personal"),
        ),
        OnboardingStep(
            key="pick_activities",
            title="Выберите активности для отслеживания",
            description="Какие виды деятельности вы хотите наблюдать.",
            suggested_values=("coding_session", "meeting", "call", "reading"),
        ),
        OnboardingStep(
            key="pick_editor",
            title="Какой редактор вы используете",
            description="Для filesystem-aware route нужно знать ваш редактор.",
            suggested_values=("vscode", "intellij", "neovim", "sublime"),
        ),
        OnboardingStep(
            key="pick_browser",
            title="Какой браузер вы используете",
            description="Для browser_dom route нужно подключиться к существующей сессии.",
            suggested_values=("chrome", "edge", "firefox", "brave"),
        ),
        OnboardingStep(
            key="set_initiative_policy",
            title="Разрешать ли инициативу Koan",
            description=(
                "По умолчанию: on_request — Koan молчит, пока вы не спросите. "
                "Можете включить allowed для конкретных зон."
            ),
            required=False,
            suggested_values=("allowed", "on_request", "off"),
        ),
        OnboardingStep(
            key="opt_in_telemetry",
            title="Анонимная телеметрия (опционально)",
            description=(
                "Только агрегированные числа: hit_rate, fp_rate. "
                "Никогда контент сообщений или экрана."
            ),
            required=False,
            suggested_values=("yes", "no"),
        ),
    )
    return OnboardingPlan(steps=steps)


def create_areas_from_plan(
    em: Any,
    area_titles: Iterable[str],
) -> list[str]:
    """Создать `life_area` сущности по списку названий.

    Возвращает список созданных entry_id. Делегирует EntityManager.add_entry.
    Дубликаты по title пропускаются (case-insensitive).
    """
    titles = [t.strip() for t in area_titles if isinstance(t, str) and t.strip()]
    if not titles:
        return []
    existing_titles: set[str] = set()
    try:
        for item in em.list_entries("life_area", fields=["*"]).get("items", []):
            t = str(item.get("title") or "").strip().lower()
            if t:
                existing_titles.add(t)
    except Exception:
        pass

    created: list[str] = []
    for title in titles:
        if title.lower() in existing_titles:
            continue
        try:
            entry_id = em.add_entry(
                "life_area",
                title=title,
                description=f"Зона создана через onboarding ({title}).",
                data={"members": [], "keywords": []},
            )
            if entry_id:
                created.append(str(entry_id))
                existing_titles.add(title.lower())
        except Exception:
            continue
    return created


def create_default_area_policies(
    em: Any,
    area_ids: Iterable[str],
    *,
    initiative: str = "on_request",
) -> list[str]:
    """По умолчанию для каждой зоны создаём area_policy=on_request."""
    created: list[str] = []
    for aid in area_ids:
        if not aid:
            continue
        try:
            entry_id = em.add_entry(
                "area_policy",
                title=f"Policy for {aid}",
                description="Default initiative policy (on_request).",
                data={"area_id": aid, "initiative": initiative, "sensitive": False, "notes": "auto"},
            )
            if entry_id:
                created.append(str(entry_id))
        except Exception:
            continue
    return created


# ── privacy: «покажи, что ты обо мне знаешь» ──────────────────────


@dataclass(frozen=True, slots=True)
class PrivacySummary:
    """Снимок того, что Koan знает о пользователе. Только счётчики."""
    n_areas: int
    n_activities: int
    n_predictions: int
    n_reflections: int
    n_episodes: int
    by_type: dict[str, int] = field(default_factory=dict)


# Типы, по которым строится профиль (только observe-half, не плагины и не код).
PRIVACY_PROFILE_TYPES: tuple[str, ...] = (
    "life_area",
    "activity",
    "prediction",
    "prediction_feedback",
    "reflections",
    "episode",
    "episode_summary",
    "dialog_shadow",
    "knowledge_base",
)


def summarize_user_profile(em: Any) -> PrivacySummary:
    """Собрать счётчики по PRIVACY_PROFILE_TYPES."""
    by_type: dict[str, int] = {}
    for type_id in PRIVACY_PROFILE_TYPES:
        try:
            res = em.list_entries(type_id)
            count = len(res.get("items", []))
        except Exception:
            count = 0
        by_type[type_id] = count
    return PrivacySummary(
        n_areas=by_type.get("life_area", 0),
        n_activities=by_type.get("activity", 0),
        n_predictions=by_type.get("prediction", 0),
        n_reflections=by_type.get("reflections", 0),
        n_episodes=by_type.get("episode", 0),
        by_type=by_type,
    )


# ── privacy: forget зону ──────────────────────────────────────────


# Типы, которые удаляются при forget зоны (только данные пользователя).
FORGET_AREA_TYPES: tuple[str, ...] = (
    "activity",
    "area_health_log",
    "area_history",
    "commitment",
    "prediction",
    "prediction_feedback",
    "proactive_surface_event",
)

# audit_protected — НЕ удаляем (политики, калибровки трогать нельзя).
FORGET_AREA_PROTECTED_TYPES: tuple[str, ...] = (
    "area_policy",
    "area_calibration",
)


@dataclass(frozen=True, slots=True)
class ForgetAreaPlan:
    """План: что именно будет удалено при forget."""
    area_id: str
    by_type: dict[str, list[str]] = field(default_factory=dict)
    protected: dict[str, list[str]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(len(v) for v in self.by_type.values())


_FORGET_PAGE = 1000


def _all_items(em: Any, type_id: str) -> list[dict[str, Any]]:
    """Все записи типа, постранично.

    ``list_entries`` без ``limit`` при числе записей больше 5000 молча отдаёт
    5000 новейших — «забыть зону» не видела бы старые записи зоны.
    Тип, которого нет (``success: False``), — пусто; ошибка чтения — наверх.
    """
    items: list[dict[str, Any]] = []
    offset = 0
    while True:
        try:
            res = em.list_entries(type_id, fields=["*"], limit=_FORGET_PAGE, offset=offset)
        except TypeError:
            res = em.list_entries(type_id, fields=["*"])
            return [i for i in (res or {}).get("items", []) if isinstance(i, dict)]
        if not isinstance(res, dict) or res.get("success") is False:
            return items
        page = [i for i in res.get("items", []) if isinstance(i, dict)]
        items.extend(page)
        if len(page) < _FORGET_PAGE:
            return items
        offset += _FORGET_PAGE


def _entries_for_area(em: Any, type_id: str, area_id: str) -> list[str]:
    out: list[str] = []
    for item in _all_items(em, type_id):
        data = item.get("data") or {}
        if data.get("area_id") == area_id:
            out.append(str(item.get("entry_id") or item.get("id") or ""))
    return [x for x in out if x]


class ForgetAreaError(RuntimeError):
    """«Забыть зону» выполнилась не целиком: часть записей осталась.

    ``deleted`` — что удалено по типам, ``failed`` — ``(type_id, entry_id,
    причина)`` для каждой неудалённой записи. Обещание человеку «забудь» не
    выполнено, и вызывающий обязан это показать, а не отчитаться успехом.
    """

    def __init__(self, area_id: str, deleted: dict[str, int],
                 failed: list[tuple[str, str, str]]) -> None:
        self.area_id = area_id
        self.deleted = dict(deleted)
        self.failed = list(failed)
        super().__init__(
            f"forget area '{area_id}': {len(failed)} entries not deleted "
            f"(first: {failed[0][0]} #{failed[0][1]} — {failed[0][2]})"
        )


def forget_area_plan(em: Any, area_id: str) -> ForgetAreaPlan:
    """Какие entries будут удалены при forget — для preview."""
    by_type: dict[str, list[str]] = {}
    protected: dict[str, list[str]] = {}
    for type_id in FORGET_AREA_TYPES:
        ids = _entries_for_area(em, type_id, area_id)
        if ids:
            by_type[type_id] = ids
    for type_id in FORGET_AREA_PROTECTED_TYPES:
        ids = _entries_for_area(em, type_id, area_id)
        if ids:
            protected[type_id] = ids
    return ForgetAreaPlan(area_id=area_id, by_type=by_type, protected=protected)


def execute_forget_area(em: Any, area_id: str) -> dict[str, int]:
    """Удалить все NOT-protected записи зоны. Возвращает счётчики удалений.

    Удаление — ``EntityManager.remove_entry`` (до T-2600 здесь звался
    несуществующий ``delete_entry`` под ``except Exception: continue``, и
    «забыть зону» не удаляла ничего и молчала). ``remove_entry`` на отказ
    возвращает ``{"success": False}``, а не бросает — поэтому проверяется
    ответ, а не только отсутствие исключения. Не удалилась хоть одна запись —
    ``ForgetAreaError`` после попытки удалить все остальные.
    """
    plan = forget_area_plan(em, area_id)
    deleted: dict[str, int] = {}
    failed: list[tuple[str, str, str]] = []
    for type_id, ids in plan.by_type.items():
        n = 0
        for entry_id in ids:
            try:
                result = em.remove_entry(type_id, int(entry_id) if str(entry_id).isdigit() else entry_id)
            except Exception as exc:
                failed.append((type_id, str(entry_id), f"{type(exc).__name__}: {exc}"))
                continue
            ok = bool(result.get("success")) if isinstance(result, dict) else bool(result)
            if ok:
                n += 1
            else:
                reason = result.get("error") if isinstance(result, dict) else "refused"
                failed.append((type_id, str(entry_id), str(reason or "refused")))
        if n:
            deleted[type_id] = n
    if failed:
        raise ForgetAreaError(area_id, deleted, failed)
    return deleted


# ── telemetry (opt-in only) ───────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TelemetrySnapshot:
    """Анонимная агрегированная сводка. Никогда не содержит контент."""
    prediction_hit_rate: float
    false_proactive_rate: float
    n_areas: int
    n_predictions_window: int
    layers_enabled: tuple[str, ...]
    period_sec: int


def is_telemetry_allowed(flags_obj: Any) -> bool:
    """Phase 8.4: телеметрия идёт только при явном opt-in."""
    if flags_obj is None:
        return False
    try:
        return bool(flags_obj.get(TELEMETRY_OPT_IN, False))
    except Exception:
        return False


def _enabled_layers(flags_obj: Any) -> tuple[str, ...]:
    if flags_obj is None:
        return ()
    layers = (
        ("computer_control", CC_RUNTIME_ENABLED),
        ("activity", AUL_ENABLED),
        ("goals", UGVL_ENABLED),
        ("prediction", PREDICTION_ENABLED),
    )
    return tuple(name for name, key in layers if flags_obj.get(key, False))


def build_telemetry_snapshot(
    *,
    flags_obj: Any,
    audit_window: Any,
    n_areas: int = 0,
    period_sec: int = 7 * 24 * 3600,
) -> TelemetrySnapshot | None:
    """Собрать снимок. Возвращает None, если opt-in не включён.

    `audit_window` — `prediction.calibration.AuditWindow` (или совместимый объект
    с `hit_rate`, `false_proactive`, `total`). Только числа, никаких ids/контента.
    """
    if not is_telemetry_allowed(flags_obj):
        return None

    hit_rate = float(getattr(audit_window, "hit_rate", 0.0))
    fp = int(getattr(audit_window, "false_proactive", 0))
    total = int(getattr(audit_window, "total", 0))
    fp_rate = (fp / total) if total else 0.0

    return TelemetrySnapshot(
        prediction_hit_rate=hit_rate,
        false_proactive_rate=fp_rate,
        n_areas=int(n_areas),
        n_predictions_window=total,
        layers_enabled=_enabled_layers(flags_obj),
        period_sec=int(period_sec),
    )


__all__ = [
    "TRUSTED_TESTER_BUNDLE_FLAGS",
    "apply_bundle",
    "OnboardingStep",
    "OnboardingPlan",
    "build_onboarding_plan",
    "create_areas_from_plan",
    "create_default_area_policies",
    "PrivacySummary",
    "PRIVACY_PROFILE_TYPES",
    "summarize_user_profile",
    "FORGET_AREA_TYPES",
    "FORGET_AREA_PROTECTED_TYPES",
    "ForgetAreaPlan",
    "ForgetAreaError",
    "forget_area_plan",
    "execute_forget_area",
    "TelemetrySnapshot",
    "is_telemetry_allowed",
    "build_telemetry_snapshot",
]
