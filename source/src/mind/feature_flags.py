"""Feature flags — простые persistent boolean-переключатели.

Хранятся в ``data/_config/feature_flags.json``. Используется для постепенной
активации крупных миграций (этапы в docs/strategy/*.md), которые должны
быть обратимыми без rebuild.

Все флаги документируются как константы в этом модуле. По умолчанию — False,
т.е. legacy-поведение. Флаг переключается через API/CLI/GUI, а не в коде.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

# ── Известные флаги ────────────────────────────────────────────────
# Каждый флаг должен иметь константу с именем и описанием. Это даёт grep-ability
# и предотвращает typo в названиях при чтении из разных модулей.

# S8 / вариант D: постепенная миграция ChatRepository → ChannelRepository(koan:self).
# См. docs/strategy/MIGRATION_PLAN_D_CHAT_UNIFIED.md.
# На Koan core включает dual-write проекции feed-событий в канал koan:self
# (этап 2). На false — только legacy cached_feed / feed_sync.
USE_UNIFIED_CHANNEL = "use_unified_channel"


# Autonomy phase 1: включает короткоживущий буфер сырых сигналов
# (domain services) и подписку activity_monitor на него. По умолчанию off:
# до полной готовности компрессоров буфер просто наполняется впустую,
# поэтому держим его выключенным до фазы 2.


# Autonomy phase 5–8: включает фоновые автономные шаги модели мира внутри
# обычного `housekeep`-цикла:
#   - episode_compressor: сжимает domain services → episodes (раз в час)
#   - housekeep_world_facts: decay confidence + prune старых неиспользуемых
#   - gap_detector: сканирует факты, генерирует curiosity_candidates
#   - inventory_bootstrap: одноразово при первом запуске housekeep
# По умолчанию off — включается только когда оператор готов отдать Koan
# право автономно писать в world_fact / inventory_item / curiosity_candidate.
ENABLE_WORLD_AUTONOMY = "enable_world_autonomy"


# Autonomy phase 9: включает host-only perception processors (low-risk
# модальности — file_watch и пр.). Каждый процессор пишет события в
# domain services под своим kind. По умолчанию off: процессор сам по себе
ENABLE_PERCEPTION_FILE_WATCH = "enable_perception_file_watch"
ENABLE_PERCEPTION_SCREEN_VIDEO = "enable_perception_screen_video"
ENABLE_PERCEPTION_INBOX = "enable_perception_inbox"
ENABLE_PERCEPTION_CALENDAR = "enable_perception_calendar"

# Autonomy phase 10: camera + microphone edge processors (privacy-gated).
# Default off. Когда off — capture handle НЕ открывается (`is_enabled=False`
# гарантирует что caller не вызывает `capture_open_fn`). Все вычисления
# локальные (VAD/STT/motion/caption через DI-callables); никакого raw
# streaming никуда. Health probe (фаза 11) композируется поверх этих
# процессоров — каждый эмит подаёт Sample в HardwareHealthProbe.probe().
ENABLE_PERCEPTION_MICROPHONE = "enable_perception_microphone"
ENABLE_PERCEPTION_CAMERA = "enable_perception_camera"

# Autonomy phase 11: hardware_health_probe. Превращает модальности в
# измеряемое состояние (enabled_and_healthy / enabled_but_silent /
# enabled_but_unavailable / disabled), эмитит hardware_health_event в
# domain services и поднимает attention_required при подозрении на hw mute /
# privacy shutter. По умолчанию on — полезен даже без камеры/микрофона
# (мониторинг состояний других модальностей через тот же state-machine).
ENABLE_HARDWARE_HEALTH_PROBE = "enable_hardware_health_probe"

# Autonomy phase 12: cross-device fusion. Принимает уже-разобранные remote
# signal batches и NTP-style clock samples от Relay/Satellite слоя,
# выравнивает удалённые timestamp'ы и пишет их в общий host domain services.
# По умолчанию off — включать только когда оператор действительно хочет
# смешивать remote device activity с host timeline.
ENABLE_CROSS_DEVICE_FUSION = "enable_cross_device_fusion"

# Autonomy phase 13: wake-word композиция. Объединяет PC mic, phone mic
# (через Relay) и keyboard PTT в единый источник wake_event. Выбирает
# fallback-источник на основании hardware_health (фаза 11). По умолчанию
# off — opt-in только когда оператор явно разрешил голосовой trigger.
ENABLE_WAKE_WORD_ROUTER = "enable_wake_word_router"

# Meeting transcription (phone-driven). Управляет тем, разрешено ли
# спутнику стримить непрерывный PCM в Koan и формировать сущность
# `meeting`. По умолчанию off — поток аудио privacy-sensitive,
# включается явно пользователем (см. plugin meeting_recorder).
ENABLE_MEETING_TRANSCRIPTION = "enable_meeting_transcription"


# Operational hardening И-6: глобальный kill-switch для всей perception.
# Когда False — ``perception_runtime.tick`` no-op без trace-шума,
# вне зависимости от остальных ENABLE_PERCEPTION_* флагов. Используется
# чтобы мгновенно вырубить весь contour без перезапуска (например при
# подозрении на runaway). Default — True (perception работает по своим
# флагам). См. AUTONOMY_ROADMAP_2026-04-25.md И-6.
PERCEPTION_GLOBAL_ENABLED = "perception_global_enabled"


# ─── Three Layers над автономией ──────────────────────────────────
# См. docs/strategy/GLOBAL_ROADMAP_THREE_LAYERS_2026-04-27.md.
# Все флаги по умолчанию off — slой включается фазами.

# Phase 1: Computer Control Layer runtime — единый цикл
# observe→act→verify→recover поверх существующих actuator-ов.
CC_RUNTIME_ENABLED = "cc_runtime_enabled"

# Phase 2: Activity Understanding Layer — detector-ы активностей
# (coding_session | meeting | idle).
AUL_ENABLED = "aul_enabled"

# Phase 3: User Goals & Values Layer — observe-only зоны жизни.
UGVL_ENABLED = "ugvl_enabled"

# Phase 4: Prediction Layer — silent predictor-ы и метрика
# prediction_hit_rate. Включается отдельно от AUL/UGVL.
PREDICTION_ENABLED = "prediction_enabled"

# Phase 0+ (KSL service half всегда on): self_evaluator — автономная
# оценка собственного здоровья и предложения само-починок. По умолчанию
# OFF: включается только если у тестеров инфраструктура сыпется чаще
# раза в 2 дня.
KSL_SELF_EVALUATOR_ENABLED = "ksl_self_evaluator_enabled"

# Phase 9+: peer-протокол между разными Koan. До прохождения gate
# фазы 9 не включается (на 3-10 тестерах сеть пуста, cold-start trap).
KSL_PEER_ENABLED = "ksl_peer_enabled"

# Phase 8: opt-in анонимная агрегированная телеметрия (никогда не контент,
# только числа: hit_rate, fp_rate, n_areas). По умолчанию off.
TELEMETRY_OPT_IN = "telemetry_opt_in"


# ─── Resource Graph execution substrate ───────────────────────────
# См. docs/strategy/RESOURCE_GRAPH_EXECUTION_PLAN_2026-05-01.md.
# Эти флаги управляют rollout'ом execution-memory слоя и по умолчанию OFF,
# пока GraphIngress / GraphGateway не подключены к runtime полностью.
# Важно: это infra/runtime migration flags, а не semantic-layer switches.
GRAPH_INGRESS_ENABLED = "graph_ingress_enabled"
GRAPH_AUTOBUILD_ENABLED = "graph_autobuild_enabled"
GRAPH_GATEWAY_ENABLED = "graph_gateway_enabled"
ASYNC_PROJECTION_ENABLED = "async_projection_enabled"
GRAPH_INTERNAL_ONLY_ENFORCED = "graph_internal_only_enforced"



# ─── UI registry ──────────────────────────────────────────────────
# Метаданные для отображения автономных контуров в GUI-балансировщике.
# Каждая запись описывает категорию + человекочитаемое имя для одного
# из объявленных выше флагов. Используется обработчиком
# `/api/feature_flags`, чтобы экран «Автономия» в балансировщике мог
# показать пользователю, что именно сейчас уходит в обработку модели и
# какие контуры можно включить/выключить.
FLAG_REGISTRY: list[dict[str, str]] = [
    {
        "key": GRAPH_AUTOBUILD_ENABLED,
        "category": "resource_graph",
        "label": "Разбор записей Signal Timer",
        "description": "Автоматический разбор завершённых локальных записей и обновление кандидатов графа.",
        "default": "false",
    },
    {
        "key": ENABLE_WORLD_AUTONOMY,
        "category": "world_model",
        "label": "Автономная модель мира",
        "description": "Сжатие эпизодов, decay фактов, gap-detection, инвентарь (фазы 5-8).",
        "default": "true",
    },
    {
        "key": ENABLE_PERCEPTION_FILE_WATCH,
        "category": "perception",
        "label": "Наблюдение за файлами",
        "description": "Host-only file watcher (фаза 9).",
        "default": "true",
    },
    {
        "key": ENABLE_PERCEPTION_SCREEN_VIDEO,
        "category": "perception",
        "label": "Видеосигнал экрана",
        "description": "Screen video processor (фаза 9).",
        "default": "false",
    },
    {
        "key": ENABLE_PERCEPTION_INBOX,
        "category": "perception",
        "label": "Почтовый inbox",
        "description": "Inbox-perception (фаза 9).",
        "default": "false",
    },
    {
        "key": ENABLE_PERCEPTION_CALENDAR,
        "category": "perception",
        "label": "Календарь",
        "description": "Calendar-perception (фаза 9).",
        "default": "false",
    },
    {
        "key": ENABLE_PERCEPTION_MICROPHONE,
        "category": "perception",
        "label": "Микрофон (edge)",
        "description": "Privacy-gated mic processor с локальной VAD/STT (фаза 10).",
        "default": "false",
    },
    {
        "key": ENABLE_PERCEPTION_CAMERA,
        "category": "perception",
        "label": "Камера (edge)",
        "description": "Privacy-gated camera processor с локальным caption/motion (фаза 10).",
        "default": "false",
    },
    {
        "key": ENABLE_HARDWARE_HEALTH_PROBE,
        "category": "infra",
        "label": "Мониторинг здоровья модальностей",
        "description": "Hardware health probe — следит, не упало ли железо (фаза 11).",
        "default": "true",
    },
    {
        "key": ENABLE_CROSS_DEVICE_FUSION,
        "category": "infra",
        "label": "Слияние сигналов устройств",
        "description": "Cross-device fusion — мерджит remote сигналы со спутников (фаза 12).",
        "default": "true",
    },
    {
        "key": ENABLE_WAKE_WORD_ROUTER,
        "category": "infra",
        "label": "Wake-word роутер",
        "description": "Объединяет PC mic + phone mic + PTT в единый wake_event (фаза 13).",
        "default": "false",
    },
    {
        "key": ENABLE_MEETING_TRANSCRIPTION,
        "category": "perception",
        "label": "Запись разговоров",
        "description": "Стрим PCM со спутника в Koan, сущности meeting/voiceprints.",
        "default": "false",
    },
    {
        "key": PERCEPTION_GLOBAL_ENABLED,
        "category": "perception",
        "label": "Глобальный выключатель восприятия",
        "description": "Kill-switch И-6: при выключении perception_runtime.tick полностью no-op.",
        "default": "true",
    },
    {
        "key": CC_RUNTIME_ENABLED,
        "category": "three_layers",
        "label": "Computer Control runtime (kill-switch, dev-only)",
        "description": (
            "Единый observe→act→verify→recover поверх actuator-ов. "
            "Включён по умолчанию (полный переезд). Этот флаг — kill-switch "
            "для разработчика; в Settings UI не показывается."
        ),
        "default": "true",
    },
    {
        "key": AUL_ENABLED,
        "category": "three_layers",
        "label": "Понимание активности",
        "description": "Детекторы coding_session/meeting/idle, dual-storage shadow (Phase 2).",
        "default": "true",
    },
    {
        "key": UGVL_ENABLED,
        "category": "three_layers",
        "label": "Зоны жизни (observe-only)",
        "description": "Карта зон, health, link от активностей. Без инициативы (Phase 3).",
        "default": "true",
    },
    {
        "key": PREDICTION_ENABLED,
        "category": "three_layers",
        "label": "Слой предсказаний",
        "description": "Silent predictor-ы и метрика prediction_hit_rate (Phase 4).",
        "default": "true",
    },
    {
        "key": KSL_SELF_EVALUATOR_ENABLED,
        "category": "three_layers",
        "label": "Само-оценка Koan",
        "description": "Автономная оценка собственного здоровья и predпроект само-починок.",
        "default": "false",
    },
    {
        "key": KSL_PEER_ENABLED,
        "category": "three_layers",
        "label": "Связь Koan↔Koan",
        "description": "Peer-протокол между разными Koan. Включается после gate Phase 9.",
        "default": "false",
    },
    {
        "key": TELEMETRY_OPT_IN,
        "category": "three_layers",
        "label": "Анонимная телеметрия",
        "description": "Opt-in: только агрегированные числа (hit_rate, fp_rate). Никогда контент.",
        "default": "false",
    },
    {
        "key": GRAPH_INGRESS_ENABLED,
        "category": "resource_graph",
        "label": "GraphIngress",
        "description": "Обязательный ingress-layer для любого public tool call.",
        "default": "false",
    },
    {
        "key": GRAPH_GATEWAY_ENABLED,
        "category": "resource_graph",
        "label": "GraphGateway",
        "description": "World-facing synchronous gateway для channel/device/resource execution.",
        "default": "false",
    },
    {
        "key": ASYNC_PROJECTION_ENABLED,
        "category": "resource_graph",
        "label": "Async Projection",
        "description": "Async/bounded projection в feed, context, journal и tasks.",
        "default": "false",
    },
    {
        "key": GRAPH_INTERNAL_ONLY_ENFORCED,
        "category": "resource_graph",
        "label": "Internal-only enforcement",
        "description": "Запрет direct call raw executors вне graph gateway context.",
        "default": "false",
    },
]


class FeatureFlags:
    """Thread-safe persistent хранилище feature-флагов.

    Файл: ``<data_root>/_config/feature_flags.json``. Схема — плоский dict
    `{flag_name: bool}` + служебное поле `_meta` с таймстампами.
    """

    def __init__(self, data_root: str):
        self._path = Path(data_root) / "_config" / "feature_flags.json"
        self._lock = threading.RLock()
        self._cache: Dict[str, Any] | None = None

    # ── internal ──
    def _load(self) -> Dict[str, Any]:
        if self._cache is not None:
            return self._cache
        if not self._path.exists():
            self._cache = {}
            return self._cache
        try:
            with open(self._path, "r", encoding="utf-8-sig") as f:
                self._cache = json.load(f)
        except (json.JSONDecodeError, OSError):
            self._cache = {}
        return self._cache

    def _save(self, data: Dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        tmp.replace(self._path)
        self._cache = data

    # ── public API ──
    def get(self, name: str, default: bool = False) -> bool:
        """Получить значение флага.

        Порядок: 1) явное значение в файле; 2) :data:`DEFAULTS` (MVP-набор);
        3) переданный ``default`` (legacy, для флагов вне реестра).
        """
        with self._lock:
            data = self._load()
            if name == "enable_signal_window":
                return False  # Retired persisted key cannot activate runtime.
            if name in data:
                return bool(data[name])
            if name in DEFAULTS:
                return bool(DEFAULTS[name])
            return bool(default)

    def set(self, name: str, value: bool) -> None:
        """Установить значение флага и сохранить на диск."""
        if name == "enable_signal_window":
            raise ValueError("Retired feature flag: enable_signal_window")
        with self._lock:
            data = dict(self._load())
            data[name] = bool(value)
            meta = dict(data.get("_meta", {}))
            meta[name] = {
                "changed_at": datetime.now(timezone.utc).isoformat(),
                "value": bool(value),
            }
            data["_meta"] = meta
            self._save(data)

    def all(self) -> Dict[str, bool]:
        """Вернуть snapshot всех установленных флагов (без _meta)."""
        with self._lock:
            data = self._load()
            return {k: bool(v) for k, v in data.items() if not k.startswith("_") and k != "enable_signal_window"}

    def reload(self) -> None:
        """Сбросить in-memory кэш (перечитать с диска при следующем get)."""
        with self._lock:
            self._cache = None



# --- Built-in defaults (full MVP migration) ----------------------
# Koan ships with the multi-layer MVP turned ON by default. There is no
# opt-in: empty / missing flag store == MVP-active. To opt OUT a layer
# (privacy, debugging, regression bisect) the operator writes an explicit
# `false` into ``data/_config/feature_flags.json``.
#
# Privacy-sensitive (camera, microphone, screen video) and not-yet-wired
# (graph substrate, ksl_peer, ksl_self_evaluator) layers default OFF. They are
# enabled per-flag in their own activation steps, not via the global
# default. See docs/strategy/MVP_ACTIVATION_PLAN_2026-04-28.md.
DEFAULTS: Dict[str, bool] = {
    GRAPH_AUTOBUILD_ENABLED: False,
    # Active MVP layers (opt-out only)
    PERCEPTION_GLOBAL_ENABLED: True,
    ENABLE_WORLD_AUTONOMY: True,
    ENABLE_PERCEPTION_FILE_WATCH: True,
    ENABLE_HARDWARE_HEALTH_PROBE: True,
    AUL_ENABLED: True,
    UGVL_ENABLED: True,
    PREDICTION_ENABLED: True,
    # Live resource graph (slice D, 2026-05-01): merge satellite signals
    # into host domain services so the resource graph closes user→device
    # observation loop.
    ENABLE_CROSS_DEVICE_FUSION: True,
    # Heavy / privacy / not-yet-wired (opt-in only)
    ENABLE_PERCEPTION_SCREEN_VIDEO: False,
    ENABLE_PERCEPTION_CAMERA: False,
    ENABLE_PERCEPTION_MICROPHONE: False,
    GRAPH_INGRESS_ENABLED: False,
    GRAPH_GATEWAY_ENABLED: False,
    ASYNC_PROJECTION_ENABLED: False,
    GRAPH_INTERNAL_ONLY_ENFORCED: False,
    KSL_SELF_EVALUATOR_ENABLED: False,
    KSL_PEER_ENABLED: False,
    # CC runtime: full migration (CC-A, 2026-04-28). Default ON.
    # The flag remains in code as a developer kill-switch only — it is NOT
    # surfaced in the Settings UI. To opt out, write an explicit `false`
    # into ``data/_config/feature_flags.json``.
    # See docs/strategy/CC_RUNTIME_ACTIVATION_PLAN_2026-04-28.md.
    CC_RUNTIME_ENABLED: True,
}

# Legacy alias kept for tests and tooling that still reference the old
# "profile" name. Equivalent to :data:`DEFAULTS`.
MVP_PROFILE: Dict[str, bool] = DEFAULTS


def apply_mvp_profile(flags: "FeatureFlags") -> Dict[str, Dict[str, bool]]:
    """Reset every MVP-tracked flag to its built-in default.

    Used by the operator to undo manual opt-outs (`koan.exe reset-flags`)
    and by tests to verify the full migration. Idempotent. Returns a diff
    of flags whose effective value actually changed.
    """
    diff: Dict[str, Dict[str, bool]] = {}
    for key, target in DEFAULTS.items():
        current = flags.get(key, default=target)
        if current == target:
            continue
        flags.set(key, target)
        diff[key] = {"old": bool(current), "new": bool(target)}
    return diff
