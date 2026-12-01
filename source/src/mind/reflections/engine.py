"""
Koan Reflections — Главный класс KoanReflections.

Наследует все миксины, содержит __init__, wire, lifecycle, _loop, _choose_mode,
CRUD-операции и методы статуса.  Является единственной точкой входа.
"""

import threading
import time
from typing import Optional, Dict, Any, Callable
from copy import deepcopy

from identity_bus import IdentityBus
from logger import log
from resource_connector import ResourceConnector
from vision_describer import VisionDescriber

from .constants import (
    MODE_REFLECT, MODE_TASK, MODE_REVIEW, MODE_HOUSEKEEP, MODE_AUDIT, MODE_REBALANCE,
    MODE_CONTEXT_PROCESS, MODE_LEARN, MODE_DIGEST, MODE_KNOWLEDGE_PROCESS,
    MODE_SELF_REVIEW, MODE_RESEARCH, MODE_STRATEGY,
    MODE_MONITOR,  # mechanical-only — keeps UI labels/dispatch working
    MODE_CHANNEL_SYNC, MODE_DEVICE_PATTERNS, MODE_DEVICE_LEARN,
    MODE_RECIPE_BUILDER,
    HOUSEKEEP_INTERVAL, AUDIT_INTERVAL, DIGEST_INTERVAL,
    AUDIT_MIN_SECONDS, RESEARCH_MIN_SECONDS, LEARN_MIN_SECONDS,
    KNOWLEDGE_PROCESS_INTERVAL, SELF_REVIEW_INTERVAL, STRATEGY_INTERVAL,
    DIGEST_MIN_SECONDS, SELF_REVIEW_MIN_SECONDS, STRATEGY_MIN_SECONDS,
    KNOWLEDGE_PROCESS_MIN_SECONDS, MONITOR_MIN_SECONDS, CHANNEL_SYNC_MIN_SECONDS,
    CHANNEL_SYNC_INTERVAL, DEVICE_PATTERNS_INTERVAL,
    DEVICE_LEARN_INTERVAL, DEVICE_LEARN_MIN_SECONDS,
)
from .balancer import CognitiveBalancer
from .modes import ModesMixin
from autonomy.perception_metrics_emitter import (
    HourlyEmitterState,
    PerceptionCounters,
    maybe_emit_attention_required,
    maybe_emit_metrics,
)
from autonomy import background_budget
from koan_self.readiness_probe import build_readiness_snapshot
from koan_self.readiness_runner import run_readiness_tick
from .agent import AgentMixin
from .ollama import OllamaMixin
from .mode_registry import MODE_REGISTRY
from .copilot_queue import CopilotQueueMixin
from .preflight import PreflightGuards
from .reflection_crud import ReflectionCRUDMixin
from .entity_setup import EntitySetupMixin
from ._engine_feed import FeedMixin
from ._engine_models import ModelsMixin


class KoanReflections(ModesMixin, AgentMixin, OllamaMixin,
                      CopilotQueueMixin, ReflectionCRUDMixin, EntitySetupMixin,
                      FeedMixin, ModelsMixin):
    """Фоновый автономный движок сознания Koan.

    Работает в отдельном потоке. При idle случайно выбирает:
    - Сгенерировать размышление через LLM (может породить задачу)
    - Выполнить задачу из стека (source='reflection')
    Мгновенно прерывается при вводе пользователя.
    """

    IDLE_DELAY = 2            # Секунд idle перед началом (минимум, чтобы не busy-loop)
    PAUSE_BETWEEN = 3         # Мин. пауза между активностями (сек, floor)
    MAX_PAUSE = 120           # Макс. пауза между активностями (сек, ceiling)
    IDLE_POWER = 0.1          # Мощность idle (0.01..1.0). Пауза = N*(1-P)/P где N — длительность цепочки
    STREAM_TIMEOUT = 180     # Таймаут генерации (сек)
    HOUSEKEEP_TIMEOUT = 300  # Таймаут уборки (сек) — аналитическая задача, дольше
    MAX_LLM_WALL_TIMEOUT = 600   # Wall-clock таймаут на ОДИН вызов LLM (сек, 10 мин — локальные модели медленные)
    TASK_WALL_TIMEOUT = 1200     # Wall-clock таймаут на ВСЮ задачу (сек, 20 мин)
    MAX_TASK_ITERATIONS = 20  # Макс шагов агента (один шаг = один инструмент)
    MAX_REFLECTION_TASKS = 3        # Макс задач от размышлений в стеке
    REFLECTION_TASKS_ADD_WHEN = 1   # Добавлять новую только если pending <= этого
    MAX_TOPIC_FAILURES = 3   # После N провалов на одну тему — блокировать тему
    STUCK_TASK_MAX_AGE = 1200  # 20 мин — задача in_progress дольше этого = зависла
    REVIEWING_ABSOLUTE_TIMEOUT = 3600  # 60 мин — задача в reviewing дольше этого = зависла (даже если ревью есть)
    WATCHDOG_CHECK_INTERVAL = 60   # Watchdog проверяет heartbeat каждые N секунд
    WATCHDOG_STALE_THRESHOLD = 900 # Если heartbeat старше N секунд — цикл завис (15 мин, локальные модели медленнее)

    ENTITY_TYPE_ID = "reflections"
    ENTITY_SCHEMA = {
        "category": {
            "type": "string",
            "required": False,
            "description": "Категория размышления",
        },
        "topic": {
            "type": "string",
            "required": False,
            "description": "Тема/направление",
        },
        "quality": {
            "type": "string",
            "required": False,
            "description": "Оценка: important / normal / minor",
        },
        "review_status": {
            "type": "string",
            "required": False,
            "description": (
                "Статус проверки: pending_review / approved / rejected / "
                "task_created"
            ),
        },
        "proposed_task": {
            "type": "string",
            "required": False,
            "description": "Предложенная задача (текст), ожидает проверки",
        },
        "spawned_task": {
            "type": "string",
            "required": False,
            "description": "ID задачи, порождённой после проверки",
        },
        "spawned_reflection": {
            "type": "string",
            "required": False,
            "description": (
                "ID продолжающего размышления, порождённого после проверки"
            ),
        },
        "context_ref": {
            "type": "string",
            "required": False,
            "description": (
                "Ссылка на контекст: type#id (например task#5, "
                "reflection#12)"
            ),
        },
    }

    # ── Ресурсы пользователя: аккаунты и сервисы ──
    RESOURCES_TYPE = "resources"
    RESOURCES_SCHEMA = {
        "domain": {
            "type": "string",
            "required": True,
            "description": "Основной домен (mail.ru, vk.com, habr.com)",
        },
        "service_type": {
            "type": "string",
            "required": True,
            "description": (
                "Тип: email, social, news, rss, messenger, code_hosting, "
                "other"
            ),
        },
        "label": {
            "type": "string",
            "required": True,
            "description": "Отображаемое название",
        },
        "url": {
            "type": "string",
            "required": True,
            "description": "Главный URL сервиса",
        },
        "inbox_url": {
            "type": "string",
            "required": False,
            "description": (
                "URL входящих/ленты для проверки (если пусто — используется "
                "url)"
            ),
        },
        "credential_service": {
            "type": "string",
            "required": False,
            "description": (
                "Ключ в credential store (если пусто — совпадает с domain)"
            ),
        },
        "requires_auth": {
            "type": "boolean",
            "required": False,
            "description": "Требует авторизацию (default: true)",
        },
        "shared_auth_group": {
            "type": "string",
            "required": False,
            "description": (
                "Группа общей авторизации (vk_id — mail.ru, vk.com, max.ru "
                "делят cookies VK ID)"
            ),
        },
        "app_label": {
            "type": "string",
            "required": False,
            "description": "Имя мобильного приложения для android_app/accessibility access points",
        },
        "app_package": {
            "type": "string",
            "required": False,
            "description": "Явный Android package name для детерминированного запуска приложения",
        },
        "app_packages": {
            "type": "array",
            "required": False,
            "description": "Допустимые Android package names для этого ресурса по приоритету",
        },
        "notes": {
            "type": "string",
            "required": False,
            "description": "Заметки (особенности входа, капча и т.д.)",
        },
        "enabled": {
            "type": "boolean",
            "required": False,
            "description": "Включён (default: true)",
        },
    }
    DEFAULT_RESOURCES = [
        # Почта
        {
            "domain": "gmail.com",
            "service_type": "email",
            "label": "Gmail",
            "url": "https://mail.google.com",
            "inbox_url": "https://mail.google.com/mail/u/0/#inbox",
            "credential_service": "gmail.com",
            "app_label": "Gmail",
            "app_package": "com.google.android.gm",
            "app_packages": ["com.google.android.gm"],
            "requires_auth": True,
        },
        {
            "domain": "yandex.ru",
            "service_type": "email",
            "label": "Яндекс.Почта",
            "url": "https://mail.yandex.ru",
            "inbox_url": "https://mail.yandex.ru/",
            "credential_service": "yandex.ru",
            "app_label": "Яндекс.Почта",
            "app_packages": ["ru.yandex.mail"],
            "requires_auth": True,
        },
        {
            "domain": "mail.ru",
            "service_type": "email",
            "label": "Mail.ru",
            "url": "https://e.mail.ru",
            "inbox_url": "https://e.mail.ru/inbox/",
            "credential_service": "mail.ru",
            "app_label": "Mail.ru",
            "app_packages": ["ru.mail.mailapp"],
            "requires_auth": True,
            "shared_auth_group": "vk_id",
            "notes": "Вход через VK ID. Первый раз headless=false для капчи.",
        },
        # Соцсети и мессенджеры
        {
            "domain": "vk.com",
            "service_type": "social",
            "label": "ВКонтакте",
            "url": "https://vk.com",
            "inbox_url": "https://vk.com/feed",
            "credential_service": "mail.ru",
            "app_label": "ВКонтакте",
            "app_package": "com.vkontakte.android",
            "app_packages": ["com.vkontakte.android"],
            "requires_auth": True,
            "shared_auth_group": "vk_id",
            "notes": "Общий вход с mail.ru через VK ID. Cookies от mail.ru работают.",
        },
        {
            "domain": "max.ru",
            "service_type": "messenger",
            "label": "MAX",
            "url": "https://web.max.ru",
            "inbox_url": "https://web.max.ru/",
            "credential_service": "mail.ru",
            "requires_auth": True,
            "shared_auth_group": "vk_id",
            "notes": "Мессенджер VK. Общий вход через VK ID.",
        },
        {
            "domain": "t.me",
            "service_type": "messenger",
            "label": "Telegram",
            "url": "https://web.telegram.org",
            "inbox_url": "https://web.telegram.org/a/",
            "credential_service": "telegram",
            "app_label": "Telegram",
            "app_package": "org.telegram.messenger",
            "app_packages": ["org.telegram.messenger"],
            "requires_auth": True,
            "notes": "Вход по QR-коду или номеру телефона. Первый раз headless=false.",
        },
        # Код
        {
            "domain": "github.com",
            "service_type": "code_hosting",
            "label": "GitHub",
            "url": "https://github.com",
            "credential_service": "github.com",
            "app_label": "GitHub",
            "app_package": "com.github.android",
            "app_packages": ["com.github.android"],
            "requires_auth": True,
        },
        # Новости (без авторизации)
        {
            "domain": "habr.com",
            "service_type": "news",
            "label": "Хабр",
            "url": "https://habr.com",
            "inbox_url": "https://habr.com/ru/feed/",
            "requires_auth": False,
        },
    ]

    ACCESS_POINTS_TYPE = "access_points"
    ACCESS_POINTS_SCHEMA = {
        "resource_id": {
            "type": "integer",
            "required": True,
            "description": "ID ресурса в resources (resources#id)",
        },
        "resource_label": {
            "type": "string",
            "required": False,
            "description": "Человекочитаемое имя ресурса",
        },
        "account_username": {
            "type": "string",
            "required": False,
            "description": "Логин/username конкретной учётки",
        },
        "account_label": {
            "type": "string",
            "required": False,
            "description": "Отображаемое имя учётки",
        },
        "device_id": {
            "type": "string",
            "required": True,
            "description": "ID устройства или execution target (pc_local, phone_huawei, ...)",
        },
        "transport": {
            "type": "string",
            "required": True,
            "description": "Путь доступа: api, web, desktop_app, android_app, bridge, vision_*",
        },
        "client": {
            "type": "string",
            "required": True,
            "description": "Конкретный исполнитель: rest, playwright, accessibility, ui_automation, ...",
        },
        "entry_url": {
            "type": "string",
            "required": False,
            "description": "Стартовый URL/entrypoint для этого access point",
        },
        "credential_service": {
            "type": "string",
            "required": False,
            "description": "Ключ credential store, связанный с access point",
        },
        "requires_auth": {
            "type": "boolean",
            "required": False,
            "description": "Нужна ли авторизация перед выполнением действий",
        },
        "shared_auth_group": {
            "type": "string",
            "required": False,
            "description": "Группа общей авторизации/SSO между access points",
        },
        "determinism_rank": {
            "type": "integer",
            "required": False,
            "description": "Приоритет структурированности: меньше = предпочтительнее",
        },
        "available": {
            "type": "boolean",
            "required": False,
            "description": "Доступен ли этот путь сейчас",
        },
        "enabled": {
            "type": "boolean",
            "required": False,
            "description": "Включён ли access point в policy engine",
        },
        "capability_tags": {
            "type": "list",
            "required": False,
            "description": "Подсказки какие capabilities покрывает access point",
        },
        "metadata": {
            "type": "object",
            "required": False,
            "description": "Дополнительные поля маршрутизации/наблюдения",
        },
    }

    SESSION_STATES_TYPE = "session_states"
    SESSION_STATES_SCHEMA = {
        "access_point_id": {
            "type": "string",
            "required": True,
            "description": "Ссылка на access point по стабильному ID",
        },
        "state": {
            "type": "string",
            "required": True,
            "description": "Нормализованное session state: logged_in, logged_out, needs_qr, no_credentials, ...",
        },
        "checked_at": {
            "type": "number",
            "required": False,
            "description": "Unix timestamp последней проверки session state",
        },
        "proof_url": {
            "type": "string",
            "required": False,
            "description": "URL/entrypoint, подтверждающий состояние",
        },
        "proof_title": {
            "type": "string",
            "required": False,
            "description": "Title/screen label, подтверждающий состояние",
        },
        "reason": {
            "type": "string",
            "required": False,
            "description": "Короткое объяснение как получен state",
        },
        "error": {
            "type": "string",
            "required": False,
            "description": "Последняя ошибка refresh/check/login",
        },
        "metadata": {
            "type": "object",
            "required": False,
            "description": "Дополнительные признаки surface/markers для session proof",
        },
    }

    SURFACES_TYPE = "resource_surfaces"
    SURFACES_SCHEMA = {
        "surface_id": {
            "type": "string",
            "required": True,
            "description": "Стабильный ID surface внутри resource orchestration слоя",
        },
        "resource_id": {
            "type": "integer",
            "required": False,
            "description": "ID ресурса, к которому относится surface",
        },
        "resource_label": {
            "type": "string",
            "required": False,
            "description": "Человекочитаемое имя ресурса",
        },
        "access_point_id": {
            "type": "string",
            "required": False,
            "description": "Access point, на котором surface наблюдался",
        },
        "capability_id": {
            "type": "string",
            "required": False,
            "description": "Capability, при которой surface был зафиксирован",
        },
        "kind": {
            "type": "string",
            "required": True,
            "description": "Класс surface: workspace, login_surface, modal, device_snapshot, ...",
        },
        "label": {
            "type": "string",
            "required": True,
            "description": "Короткая каноническая метка surface",
        },
        "confidence": {
            "type": "number",
            "required": False,
            "description": "Уверенность surface detector",
        },
        "session_hint": {
            "type": "string",
            "required": False,
            "description": "Подсказка о состоянии сессии, связанная с surface",
        },
        "page_hint": {
            "type": "string",
            "required": False,
            "description": "Низкоуровневая подсказка runtime (satellite_snapshot, ...)",
        },
        "url": {
            "type": "string",
            "required": False,
            "description": "URL/entrypoint, на котором был замечен surface",
        },
        "title": {
            "type": "string",
            "required": False,
            "description": "Title/screen label, подтверждающий UI state",
        },
        "markers": {
            "type": "list",
            "required": False,
            "description": "Компактный набор DOM/UI/Vision markers для surface",
        },
        "metadata": {
            "type": "object",
            "required": False,
            "description": "Дополнительные доказательства и числовые признаки surface",
        },
    }

    RECIPES_TYPE = "recipes"
    RECIPES_SCHEMA = {
        "recipe_id": {
            "type": "string",
            "required": True,
            "description": "Стабильный ID recipe",
        },
        "resource_id": {
            "type": "integer",
            "required": False,
            "description": "ID ресурса, к которому привязан recipe",
        },
        "capability_id": {
            "type": "string",
            "required": True,
            "description": "Capability, которую recipe выполняет",
        },
        "runtime_mode": {
            "type": "string",
            "required": True,
            "description": "Runtime operation: check, connect, fetch, refresh",
        },
        "action_type": {
            "type": "string",
            "required": False,
            "description": "Как recipe исполняется: runtime_delegate, browser_click, ...",
        },
        "transport": {
            "type": "string",
            "required": False,
            "description": "Транспорт access point, для которого recipe валиден",
        },
        "client": {
            "type": "string",
            "required": False,
            "description": "Клиент access point, для которого recipe валиден",
        },
        "start_surface": {
            "type": "string",
            "required": False,
            "description": "Ожидаемый стартовый surface",
        },
        "enabled": {
            "type": "boolean",
            "required": False,
            "description": "Включён ли recipe",
        },
        "steps": {
            "type": "list",
            "required": False,
            "description": "Последовательность детерминированных шагов",
        },
        "metadata": {
            "type": "object",
            "required": False,
            "description": "Дополнительная информация маршрутизации и происхождения recipe",
        },
    }

    SURFACE_TRANSITIONS_TYPE = "resource_navigation_transitions"
    SURFACE_TRANSITIONS_SCHEMA = {
        "transition_id": {
            "type": "string",
            "required": True,
            "description": "Стабильный ID перехода между surfaces",
        },
        "resource_id": {
            "type": "integer",
            "required": False,
            "description": "ID ресурса, к которому относится переход",
        },
        "resource_label": {
            "type": "string",
            "required": False,
            "description": "Человекочитаемое имя ресурса",
        },
        "access_point_id": {
            "type": "string",
            "required": False,
            "description": "Access point, на котором был замечен переход",
        },
        "capability_id": {
            "type": "string",
            "required": False,
            "description": "Capability, в рамках которой был предложен переход",
        },
        "recipe_id": {
            "type": "string",
            "required": False,
            "description": "Связанный recipe/draft recipe ID",
        },
        "from_surface": {
            "type": "string",
            "required": True,
            "description": "Исходный surface label",
        },
        "to_surface": {
            "type": "string",
            "required": True,
            "description": "Целевой surface label",
        },
        "action_type": {
            "type": "string",
            "required": True,
            "description": "Тип следующего действия (click/select/navigate/...)",
        },
        "action_target": {
            "type": "string",
            "required": False,
            "description": "Target/locator следующего действия",
        },
        "action_value": {
            "type": "string",
            "required": False,
            "description": "Value/input hint следующего действия",
        },
        "confidence": {
            "type": "number",
            "required": False,
            "description": "Уверенность LLM navigator в предложенном переходе",
        },
        "reason": {
            "type": "string",
            "required": False,
            "description": "Краткое объяснение предлагаемого перехода",
        },
        "observation_request": {
            "type": "string",
            "required": False,
            "description": "Исходный request из observation packet",
        },
        "enabled": {
            "type": "boolean",
            "required": False,
            "description": "Включён ли learned transition для дальнейшего использования",
        },
        "metadata": {
            "type": "object",
            "required": False,
            "description": "Дополнительные DOM/Vision/LLM признаки перехода",
        },
    }

    # ── Репозитории: отслеживаемые проекты (GitHub, GitLab, Bitbucket, ...) ──
    REPOSITORIES_TYPE = "repositories"
    REPOSITORIES_SCHEMA = {
        "platform": {
            "type": "string",
            "required": True,
            "description": (
                "Платформа: github, gitlab, bitbucket, codeberg, gitea, "
                "sourcehut, other"
            ),
        },
        "owner": {
            "type": "string",
            "required": True,
            "description": "Владелец/организация репозитория",
        },
        "repo_name": {
            "type": "string",
            "required": True,
            "description": "Название репозитория",
        },
        "full_name": {
            "type": "string",
            "required": True,
            "description": "Полное имя (owner/repo)",
        },
        "url": {
            "type": "string",
            "required": True,
            "description": "URL репозитория",
        },
        "role": {
            "type": "string",
            "required": True,
            "description": (
                "Роль: mine (мой), contributor (я участник), watching "
                "(наблюдаю), dependency (зависимость)"
            ),
        },
        "branch": {
            "type": "string",
            "required": False,
            "description": "Отслеживаемая ветка (default: main/master)",
        },
        "tags": {
            "type": "list",
            "required": False,
            "description": "Теги для группировки (ai, tools, python, ...)",
        },
        # Настройки отслеживания
        "notify_commits": {
            "type": "boolean",
            "required": False,
            "description": "Уведомлять о новых коммитах",
        },
        "notify_releases": {
            "type": "boolean",
            "required": False,
            "description": "Уведомлять о новых релизах",
        },
        "notify_issues": {
            "type": "boolean",
            "required": False,
            "description": "Уведомлять об issues",
        },
        "notify_stars": {
            "type": "boolean",
            "required": False,
            "description": "Уведомлять при изменении звёзд",
        },
        "check_interval": {
            "type": "number",
            "required": False,
            "description": "Интервал проверки в минутах (default: 60)",
        },
        # Состояние (обновляется автоматически)
        "last_check": {
            "type": "string",
            "required": False,
            "description": "Время последней проверки (ISO)",
        },
        "last_commit_sha": {
            "type": "string",
            "required": False,
            "description": "SHA последнего известного коммита",
        },
        "last_release_tag": {
            "type": "string",
            "required": False,
            "description": "Тег последнего релиза",
        },
        "enabled": {
            "type": "boolean",
            "required": False,
            "description": "Включён (default: true)",
        },
    }
    DEFAULT_REPOSITORIES = [
        # Мои
        {
            "platform": "github",
            "owner": "shakhor-shual",
            "repo_name": "ai_koan",
            "full_name": "shakhor-shual/ai_koan",
            "url": "https://github.com/shakhor-shual/ai_koan",
            "role": "mine",
            "notify_commits": True,
            "notify_releases": True,
            "notify_issues": True,
            "tags": ["ai", "koan", "python"],
        },
        # Зависимости / наблюдаемые (популярные AI/LLM проекты)
        {
            "platform": "github",
            "owner": "ollama",
            "repo_name": "ollama",
            "full_name": "ollama/ollama",
            "url": "https://github.com/ollama/ollama",
            "role": "dependency",
            "notify_releases": True,
            "tags": ["ai", "llm", "dependency"],
        },
        {
            "platform": "github",
            "owner": "open-webui",
            "repo_name": "open-webui",
            "full_name": "open-webui/open-webui",
            "url": "https://github.com/open-webui/open-webui",
            "role": "watching",
            "notify_releases": True,
            "tags": ["ai", "webui"],
        },
        {
            "platform": "github",
            "owner": "microsoft",
            "repo_name": "playwright-python",
            "full_name": "microsoft/playwright-python",
            "url": "https://github.com/microsoft/playwright-python",
            "role": "dependency",
            "notify_releases": True,
            "tags": ["browser", "testing", "dependency"],
        },
    ]

    # ── Каналы взаимодействия: конкретные места внутри ресурсов ──
    CHANNELS_TYPE = "channels"
    CHANNELS_SCHEMA = {
        "resource_id": {
            "type": "integer",
            "required": True,
            "description": "ID ресурса в resources (resources#id)",
        },
        "resource_domain": {
            "type": "string",
            "required": True,
            "description": "Домен ресурса (telegram, mail.ru, vk.com, ...)",
        },
        "channel_type": {
            "type": "string",
            "required": True,
            "description": (
                "Тип: inbox, group, chat, feed, repo_issues, forum, board"
            ),
        },
        "channel_url": {
            "type": "string",
            "required": True,
            "description": "URL для навигации к каналу",
        },
        "channel_name": {
            "type": "string",
            "required": False,
            "description": "Отображаемое название канала",
        },
        "topic": {
            "type": "string",
            "required": False,
            "description": "О чём канал / тема",
        },
        "members_count": {
            "type": "integer",
            "required": False,
            "description": "Количество участников (если применимо)",
        },
        "user_role": {
            "type": "string",
            "required": False,
            "description": "Роль пользователя: owner, admin, member, reader",
        },
        "monitor_enabled": {
            "type": "boolean",
            "required": False,
            "description": "Мониторить этот канал (default: true)",
        },
        "monitor_interval_min": {
            "type": "integer",
            "required": False,
            "description": "Интервал мониторинга в минутах (default: 15)",
        },
        "monitor_filter": {
            "type": "string",
            "required": False,
            "description": "Фильтр мониторинга (free-text для LLM)",
        },
        "notify_level": {
            "type": "string",
            "required": False,
            "description": (
                "Уровень уведомлений: realtime | digest | silent "
                "(default: digest)"
            ),
        },
        "last_check": {
            "type": "string",
            "required": False,
            "description": "Время последней проверки (ISO)",
        },
        "last_item_id": {
            "type": "string",
            "required": False,
            "description": (
                "ID/hash последнего известного элемента (для diff-tracking)"
            ),
        },
        "unread_count": {
            "type": "integer",
            "required": False,
            "description": "Количество непрочитанных элементов",
        },
        "status": {
            "type": "string",
            "required": False,
            "description": "Статус: active | paused | error (default: active)",
        },
        "discovered_by": {
            "type": "string",
            "required": False,
            "description": "Как обнаружен: auto | user",
        },
        "notes": {
            "type": "string",
            "required": False,
            "description": "Заметки и особенности канала",
        },
    }

    def __init__(self, workspace: str):
        self.workspace = workspace  # data_root — корень персистентных данных
        self._stop_event = threading.Event()      # Сигнал полной остановки
        self._interrupt_event = threading.Event()  # Сигнал прерывания текущей активности
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._active = False   # Сейчас идёт активность (размышление или задача)
        self._current_mode: Optional[str] = None
        self._current_response = None   # Текущий HTTP-ответ от Ollama (для принудительного обрыва)
        self._topic_index = 0
        self._enabled = True

        # Подключаются позже через wire()
        self._ollama_url: Optional[str] = None
        self._ollama_model: Optional[str] = None
        self._ollama_options: Dict = {}
        self._ollama_compat: Dict = {}
        self._entity_manager = None
        self._task_stack = None
        self._tools_manager = None
        self._review_manager = None
        self._skill_manager = None
        self._context_processor = None
        self._feed = None
        self._context_fn: Optional[Callable] = None
        self._activity_monitor = None
        self._scheduler = None
        # Живое окно сигналов — выставляется в wire() из tools_manager (T-2463)
        self.domain_services = None
        self._preflight = PreflightGuards(self)

        # Балансировщик — отдельная сущность с персистенцией
        self._balancer = CognitiveBalancer(workspace)

        # Механический планировщик — встроенные периодические задачи без LLM.
        # Регистрация задач — в wire() / плагинами / менеджерами. Здесь —
        # только инициализация пустого реестра.
        from mechanical_scheduler import MechanicalScheduler
        self._mechanical = MechanicalScheduler()

        # Мощность idle — загружаем из балансировщика (персистентно)
        self._idle_power = self._balancer.idle_power

        # Замер длительности последней цепочки (для динамической паузы)
        self._last_chain_duration = 0.0

        # ── Rate-limit adaptive backoff ──
        self._rate_limit_until = 0.0       # monotonic timestamp: не начинать mode до этого момента
        self._consecutive_errors = 0       # Счётчик подряд идущих ошибок (mode вернул None / exception)
        self._error_backoff = 0.0          # Дополнительная пауза при последовательных ошибках (сек)

        # ── Двухмодельная структура (per-mode LLM) ──
        # Кэш провайдеров: profile_key → (provider, model_name, compat_dict)
        self._provider_cache: Dict[str, tuple] = {}
        # Полный конфиг сознания (для создания провайдеров из model_profiles)
        self._base_config: Dict[str, Any] = {}
        # «Дефолтный» провайдер/модель (восстанавливается после mode)
        self._default_llm_provider = None
        self._default_ollama_model: Optional[str] = None
        self._default_ollama_options: Dict = {}
        self._default_ollama_compat: Dict = {}

        # Причина аборта текущей задачи (агент ставит)
        self._task_abort_reason = None

        # ── EntityExecutor: единая точка выполнения сущностей (wired later) ──
        self._entity_executor = None

        # ── Unified Queue: ссылка на приоритетную очередь (wired later) ──
        self._priority_queue = None

        # ── Copilot Queue: задания для Copilot (MCP) ──
        self._copilot_queue: list = []
        self._copilot_queue_lock = threading.Lock()

        # Cooldown after completion: (mode, title) → time.time()
        # Prevents Koan re-creating the same item right after Copilot
        # completes it. TTL bounded to keep memory tiny.
        self._completion_cooldowns: dict = {}
        self._completion_cooldown_seconds: int = 600  # 10 min
        self._skip_mode_cooldowns: dict = {}
        self._skip_mode_cooldown_seconds: int = 6 * 3600

        # ── Copilot Chat Waiters: блокирующее ожидание ответа для GUI ──
        self._copilot_chat_waiters: dict = {}   # item_id → threading.Event
        self._copilot_chat_results: dict = {}   # item_id → result string

        # ── ResourceConnector: стандартизированный коннектор к ресурсам (wired later) ──
        self._resource_connector: Optional[ResourceConnector] = None

        # ── Watchdog: детекция зависшего фонового цикла ──
        self._last_heartbeat: float = 0.0  # time.monotonic() обновляется каждый цикл
        self._watchdog_thread: Optional[threading.Thread] = None

        # ── Perception metrics emitter (Roadmap И-6, PR-C-wiring 2026-04-28) ──
        self._perception_emitter_state = HourlyEmitterState()
        self._perception_types_ensured: bool = False
        self._perception_last_attention_hour = None  # для дедупа attention_required по часам

        # ── Бюджет фона: пауза платных/бесплатных моделей сверх часового лимита ──
        self._background_budget = background_budget.BackgroundBudget()
        self._last_budget_hold_log: float = 0.0

        # ── Readiness loop (TC-7c, 2026-04-28) — periodic infrastructure_readiness tick ──
        self._readiness_types_ensured: bool = False
        self._readiness_last_tick: float = 0.0   # time.monotonic()
        self._readiness_last_mode: str = ""      # для гистерезиса
        self._readiness_interval_sec: float = 300.0  # 5 минут
        self._readiness_max_proposals: int = 3

        # ── Computer Control runtime (CC-A, 2026-04-28) — singleton ──
        # Создаётся в wire() когда CC_RUNTIME_ENABLED True (default).
        # При явном False в feature_flags — None (kill-switch для dev).
        self._control_runtime = None  # type: Optional[Any]
        self._body_cohort = None  # inert, terminal engine-owned generation
        self._body_cohort_retired = False

        # Статистика
        self._stats = {
            "reflections_generated": 0,
            "tasks_spawned": 0,
            "tasks_executed": 0,
            "tasks_completed": 0,
            "tasks_failed": 0,
            "plans_generated": 0,
            "housekeep_runs": 0,
            "tasks_deduped": 0,
            "audit_runs": 0,
            "audit_entities_deleted": 0,
            "audit_plugins_flagged": 0,
            "rebalance_runs": 0,
        }

        log.ok("reflections", "Движок размышлений создан")

    def wire(self, *, ollama_url: str, model: str, options: Dict,
             compat: Dict = None,
             entity_manager, task_stack=None, tools_manager=None,
             review_manager=None, skill_manager=None, context_processor=None,
             feed=None,
             context_fn: Optional[Callable] = None,
             activity_monitor=None,
             llm_provider=None,
             config: Dict = None,
             scheduler=None,
             priority_queue=None,
             prompt_builder=None,
             entity_executor=None,
             instruction_index=None,
             feature_flags=None):
        """Подключить зависимости (вызывается после создания всех компонентов).

        Args:
            ollama_url:        Базовый URL Ollama API (http://host:port)
            model:             Имя модели Ollama
            options:           Параметры генерации (num_ctx, temperature, ...)
            compat:            Профиль совместимости модели (thinking/tool-calls)
            entity_manager:    EntityManager для хранения сущностей
            task_stack:        Deprecated — задачи теперь в Stack('task')
            tools_manager:     ToolsManager для вызова инструментов (агент)
            review_manager:    ReviewManager для ревью задач и запросов
            skill_manager:     SkillManager для динамических паттернов задач
            context_processor: ContextProcessor для обработки контекстов
            feed:              FeedManager для единой ленты событий
            context_fn:        Функция получения текущего контекста (str)
            activity_monitor:  KoanActivityMonitor для отслеживания активности
            llm_provider:      LLMProvider для генерации (Ollama / cloud)
            config:            Полный конфиг сознания (для двухмодельной структуры)
            scheduler:         ScheduledActionManager для запланированных действий
            entity_executor:   EntityExecutor для централизованного выполнения сущностей
            instruction_index: InstructionIndex для RAG-driven отбора инструкций
        """
        self._ollama_url = ollama_url
        self._ollama_model = model
        self._ollama_options = options
        self._ollama_compat = compat or {}
        self._llm_provider = llm_provider
        self._prompt_builder = prompt_builder
        self._instruction_index = instruction_index
        self._feature_flags = feature_flags

        # Двухмодельная структура: запоминаем дефолтный провайдер
        self._default_llm_provider = llm_provider
        self._default_ollama_model = model
        self._default_ollama_options = deepcopy(options) if options else {}
        self._default_ollama_compat = compat or {}
        if config:
            self._base_config = config
        # Инвалидируем кэш провайдеров (при rewire конфиг мог измениться)
        self._provider_cache.clear()

        self._entity_manager = entity_manager
        self.identity_bus = IdentityBus.instance()
        try:
            from ugvl.person_resolver import PersonResolver, subscribe_identifier_sighting_attribution

            self._identifier_attribution_unsub = subscribe_identifier_sighting_attribution(
                self.identity_bus,
                self._entity_manager,
            )
            self.person_resolver = PersonResolver(
                entity_manager=self._entity_manager,
                identity_bus=self.identity_bus,
                pii_store_ro=False,
                device_key="",
            )
        except Exception as exc:
            self._identifier_attribution_unsub = None
            self.person_resolver = None
            log.warn("reflections", f"person_resolver init failed: {exc}")
        # Задачи теперь внутри Stack('task') в StackManager
        self._task_stack = self._balancer.get(MODE_TASK)
        self._all_task_stack = self._task_stack
        if not hasattr(self._task_stack, 'list_tasks'):
            log.warn("reflections",
                f"task_stack is {type(self._task_stack).__name__}, expected Stack")
        # Ревью — Stack('review') в StackManager
        self._review_stack = self._balancer.get(MODE_REVIEW)
        # Контексты — Stack('context_process') в StackManager
        self._ctx_stack = self._balancer.get(MODE_CONTEXT_PROCESS)
        # Исследования — Stack('research')
        self._research_stack = self._balancer.get(MODE_RESEARCH)
        self._tools_manager = tools_manager
        self._review_manager = review_manager
        self._skill_manager = skill_manager
        self._context_processor = context_processor
        self._feed = feed
        self._context_fn = context_fn
        self._activity_monitor = activity_monitor
        self._scheduler = scheduler

        self.domain_services = getattr(tools_manager, "domain_services", None)

        # ── Auto-create postmortem review when a task fails outside of
        # the normal review pipeline (ToolGuard breaker, dispatcher errors,
        # context_process failures, etc.). Single hook on the task stack
        # covers all stack.fail() / adapter.fail() call-sites.
        self._wire_task_fail_hook()

        # ── Fullscreen auto-pause: снижаем idle_power при fullscreen ──
        self._saved_idle_power_fs: Optional[float] = None  # Сохранённая мощность до fullscreen
        if activity_monitor and hasattr(activity_monitor, 'set_fullscreen_callback'):
            activity_monitor.set_fullscreen_callback(self._on_fullscreen_change)
        if priority_queue is not None:
            self._priority_queue = priority_queue
        if entity_executor is not None:
            self._entity_executor = entity_executor

        # VisionDescriber: универсальная система описания изображений
        self._vision_describer = VisionDescriber(
            get_vision_provider=self._resolve_vision_provider,
            get_settings=lambda: self._base_config,
            data_root=self.workspace,
        )

        # ResourceConnector: стандартизированный коннектор к ресурсам
        self._resource_connector = self._create_resource_connector()

        # Регистрируем стеки в балансировщике
        self._register_stacks()

        # ── Empty-description guard для всех стеков (task / review /
        # reflect / digest / ...). Хук используется внутри Stack.add()
        # когда вызывающий передал пустой description. Тот же helper
        # переиспользует CopilotQueue.
        self._wire_stack_description_generator()

        # Wire old ReviewManager (if passed and it supports wire)
        # On rewire, self._review_manager may already be ReviewQueue (no wire needed)
        if self._review_manager and hasattr(self._review_manager, 'wire'):
            self._review_manager.wire(
                entity_manager=self._entity_manager,
                task_stack=self._task_stack,
                review_stack=self._review_stack,
            )

        # ── Stage D/E: Inject SQLite-backed queues for tasks and reviews ──
        self._ensure_queue_types()
        self._inject_entity_queues()

        # ContextProcessor: привязываем стек очереди (Ollama уже wired в consciousness.py)
        if self._context_processor and self._ctx_stack:
            self._context_processor._ctx_stack = self._ctx_stack
            self._context_processor._sync_from_store()

        self._ensure_entity_type()
        self._ensure_resources()
        self._ensure_access_points()
        self._ensure_session_states()
        self._ensure_resource_surfaces()
        self._ensure_recipes()
        self._ensure_resource_navigation_transitions()
        self._ensure_repositories()
        self._ensure_channels()
        self._ensure_research_entities()
        self._ensure_strategy_entities()
        self._ensure_mvp_types()

        # ── CC-A: ControlRuntime singleton (default ON, kill-switch via flag) ──
        self._init_control_runtime()

        # Подключаем callback подсчёта неотревьюшенных размышлений
        self._balancer.unreviewed_fn = self._count_unreviewed_reflections

        log.ok("reflections",
            f"Подключён к Ollama + EntityManager + CognitiveBalancer"
            f"{' + ReviewQueue' if self._review_manager else ' (NO ReviewManager!)'}"
            f" + SkillManager + ContextProcessor + Feed + Tools")

    def _register_stacks(self):
        """Заполнить балансировщик стеками (вызывается из wire)."""
        b = self._balancer
        b.register(MODE_REFLECT, pending_fn=None)          # всегда доступен
        b.register(MODE_TASK)                              # → QueueAdapter (SQLite)
        b.register(MODE_REVIEW)                            # → ReviewQueue (SQLite)
        b.register(MODE_CONTEXT_PROCESS)                   # items в Stack (JSON)
        b.register(MODE_RESEARCH,
                   min_seconds=RESEARCH_MIN_SECONDS)  # items в Stack (JSON), ≥15мин
        b.register(MODE_HOUSEKEEP,
                   pending_fn=(
                       lambda: self._all_task_stack.pending_count()
                       if getattr(self, "_all_task_stack", None)
                       else (
                           self._task_stack.pending_count()
                           if self._task_stack
                           else 0
                       )
                   ),
                   interval=HOUSEKEEP_INTERVAL)
        b.register(MODE_AUDIT, pending_fn=None,
                   interval=AUDIT_INTERVAL,
                   min_seconds=AUDIT_MIN_SECONDS)  # periodic, ≥30мин между аудитами
        b.register(MODE_LEARN, pending_fn=None,
                   min_seconds=LEARN_MIN_SECONDS)  # weighted, ≥15мин между обучениями
        b.register(MODE_DIGEST, pending_fn=None,
                   interval=DIGEST_INTERVAL,
                   min_seconds=DIGEST_MIN_SECONDS)  # periodic, ≥2ч между дайджестами
        b.register(MODE_KNOWLEDGE_PROCESS, pending_fn=None,
                   interval=KNOWLEDGE_PROCESS_INTERVAL,
                   min_seconds=KNOWLEDGE_PROCESS_MIN_SECONDS)  # periodic, ≥1ч между обработками
        b.register(MODE_SELF_REVIEW, pending_fn=None,
                   interval=SELF_REVIEW_INTERVAL,
                   min_seconds=SELF_REVIEW_MIN_SECONDS)  # periodic, ≥4ч между self-review
        b.register(MODE_STRATEGY, pending_fn=None,
               interval=STRATEGY_INTERVAL,
               min_seconds=STRATEGY_MIN_SECONDS)  # periodic, ≥30мин между пересмотрами
        # MODE_MONITOR в балансировщике больше не зарегистрирован —
        # режим механический (без LLM), запускается в MechanicalScheduler —
        # см. wire() / _register_mechanical_jobs().
        b.register(MODE_CHANNEL_SYNC, pending_fn=None,
               interval=CHANNEL_SYNC_INTERVAL,
               min_seconds=CHANNEL_SYNC_MIN_SECONDS)  # periodic (cron), LLM только в опц. суммаризации
        b.register(MODE_DEVICE_PATTERNS, pending_fn=None,
               interval=DEVICE_PATTERNS_INTERVAL)  # periodic ~раз в сутки, M5.4
        if self._periodic_device_learn_enabled():
            b.register(MODE_DEVICE_LEARN, pending_fn=None,
                   interval=DEVICE_LEARN_INTERVAL,
                   min_seconds=DEVICE_LEARN_MIN_SECONDS)  # opt-in periodic fallback
        else:
            b.unregister(MODE_DEVICE_LEARN)
        b.register(MODE_RECIPE_BUILDER,
               pending_fn=self._pending_recipe_requests_count)  # triggered by user requests, M4.4

        # ── MechanicalScheduler: встроенные периодические задачи без LLM ──
        self._register_mechanical_jobs()

    def _wire_stack_description_generator(self):
        """Подключить общий description-генератор к stack/queue-backed классам.

        Хук вызывается из Stack.add()/QueueAdapter.add() когда вызывающий
        передал пустую строку. Использует тот же helper что и copilot_queue (LLM →
        очистка от reasoning/meta) → 1-2 фразы. Без вмешательства в
        существующих вызовов с непустыми description.
        """
        try:
            from description_generator import generate_description
            from .stack import Stack
            from queue_adapter import QueueAdapter
        except Exception as e:
            log.warn("reflections",
                     f"description_generator wire skipped: {e}")
            return

        engine = self

        def _hook(mode: str, title: str, ctx: dict) -> str:
            if getattr(engine, "_chat_active", False):
                return ""
            try:
                if engine._interrupted():
                    return ""
            except Exception:
                pass
            try:
                if engine.is_copilot_routed(mode):
                    log.data(
                        "reflections",
                        "skip_local_description_llm",
                        f"Mode {mode} routed to Copilot — skip stack description generation",
                    )
                    return ""
            except Exception:
                pass
            llm_call = getattr(engine, "call_mode_llm", None)
            if llm_call is None:
                return ""
            try:
                return generate_description(
                    mode=mode, title=title, context=ctx,
                    llm_call=lambda prompt, system=None: llm_call(mode, prompt, system=system),
                    max_chars=300,
                )
            except Exception as exc:
                log.warn("reflections",
                         f"description_generator hook: {exc}")
                return ""

        Stack.description_generator = _hook
        QueueAdapter.description_generator = _hook
        log.ok("reflections",
               "Stack/QueueAdapter.description_generator wired "
               "(empty descriptions can be auto-generated)")

    def _register_mechanical_jobs(self):
        """Регистрация встроенных механических задач.

        Сюда попадают режимы, которые НЕ финализируются через LLM и поэтому
        не должны занимать слот в CognitiveBalancer. Режимы здесь выполняются
        дёшево (только если due по интервалу) в начале каждого цикла _loop().
        """
        # Monitor каналов — чистая механика (читает channels, обновляет last_check).
        # Сам _do_monitor проверяет наличие entity-типа и элементов, так что
        # дополнительное condition не требуется.
        self._mechanical.register(
            MODE_MONITOR,
            interval=MONITOR_MIN_SECONDS,
            callback=self._do_monitor,
            description="Мониторинг каналов (без LLM)",
        )

        # Audit (механическая часть) — чистка мусорных типов сущностей,
        # карантин сломанных плагинов, чистка скиллов. Без LLM.
        # Tool Gap Detector остаётся в CognitiveBalancer (MODE_AUDIT).
        self._mechanical.register(
            "audit_mechanical",
            interval=15 * 60,  # 15 минут
            callback=self._audit_mechanical_scan,
            description="Аудит сущностей/плагинов/скиллов (без LLM)",
        )

        # Валидация моделей в пулах — HTTP-проверка доступности, без LLM.
        # Внутри метода есть throttle 6ч, так что interval=1ч безопасен.
        if hasattr(self, "validate_pool_models"):
            self._mechanical.register(
                "pool_validate",
                interval=60 * 60,  # 1 час (внутренний throttle 6ч)
                callback=self.validate_pool_models,
                description="Валидация моделей в пулах (без LLM)",
            )

    def _periodic_device_learn_enabled(self) -> bool:
        """Periodic device_learn is opt-in when graph policy is event-driven by default."""
        override = self._base_config.get("device_learn_periodic_enabled")
        if override is not None:
            return bool(override)
        try:
            from graph_policy import get_policy
            return not bool(get_policy().event_driven_default)
        except Exception:
            return True

    # == Entity setup/migrations: see entity_setup.py ==

    # ═══════════════════════════════════════════
    #  Perception metrics (Roadmap И-6) — wiring 2026-04-28
    # ═══════════════════════════════════════════

    def _ensure_perception_types(self) -> None:
        """Один раз создаём типы perception_metrics / attention_required если их нет."""
        if self._perception_types_ensured:
            return
        em = self._entity_manager
        if em is None:
            return
        try:
            if not em.has_type("perception_metrics"):
                em.create_type(
                    "perception_metrics",
                    title="Perception metrics",
                    description="Часовые срезы perception: токены, кадры, GPU, диск, throttled-модальности (И-6).",
                    icon="📊",
                    schema={
                        "tokens_used_hour": {"type": "int", "description": "Токены за час (last_hour_tokens)"},
                        "frames_processed_hour": {"type": "int"},
                        "gpu_seconds_hour": {"type": "float"},
                        "disk_used_mb": {"type": "int"},
                        "throttled_modalities": {"type": "list"},
                        "ts": {"type": "string", "description": "ISO час, к которому относится срез"},
                    },
                )
            if not em.has_type("attention_required"):
                em.create_type(
                    "attention_required",
                    title="Attention required",
                    description="События, требующие внимания: budget_overflow, satellite_down, и т.п. (И-6).",
                    icon="⚠️",
                    schema={
                        "reason": {"type": "string"},
                        "tokens_24h": {"type": "int"},
                        "daily_threshold": {"type": "int"},
                        "ts": {"type": "string"},
                    },
                )
            self._perception_types_ensured = True
        except Exception as e:
            log.warn("perception", f"ensure_types failed: {e}")

    def _emit_perception_metrics(self) -> None:
        """Идемпотентный hourly emit. Вызывается каждый цикл, эмиттер дедупит по часу."""
        em = self._entity_manager
        if em is None:
            return
        self._ensure_perception_types()
        if not self._perception_types_ensured:
            return

        # Берём токены за последний час из глобального трекера
        try:
            from token_tracker import token_tracker
            summary = token_tracker.get_summary() or {}
            tokens_last_hour = int(summary.get("last_hour_tokens", 0) or 0)
        except Exception:
            tokens_last_hour = 0

        counters = PerceptionCounters(
            tokens_used=tokens_last_hour,
            frames_processed=0,
            gpu_seconds=0.0,
            disk_used_mb=0,
            throttled_modalities=(),
        )

        from datetime import datetime as _dt
        now = _dt.now()

        try:
            payload = maybe_emit_metrics(self._perception_emitter_state, counters, now=now)
        except Exception as e:
            log.warn("perception", f"emit_metrics failed: {e}")
            payload = None

        if payload:
            title = f"perception {payload.get('ts','')[:13]}"
            try:
                em.add_entry("perception_metrics", title,
                             description=f"tokens={payload['tokens_used_hour']}",
                             data=payload)
            except Exception as e:
                log.warn("perception", f"add_entry perception_metrics failed: {e}")
            try:
                if self._feed:
                    self._feed.push("perception_metrics", title,
                                    f"tokens_used_hour={payload['tokens_used_hour']}",
                                    payload, source="autonomy")
            except Exception:
                pass

        # attention_required (budget_overflow watchdog)
        try:
            attn = maybe_emit_attention_required(self._perception_emitter_state, now=now)
        except Exception as e:
            log.warn("perception", f"emit_attention failed: {e}")
            attn = None
        if attn:
            current_hour = now.replace(minute=0, second=0, microsecond=0)
            if self._perception_last_attention_hour != current_hour:
                self._perception_last_attention_hour = current_hour
                title = f"attention {attn.get('reason','?')} {attn.get('ts','')[:16]}"
                try:
                    em.add_entry("attention_required", title,
                                 description=f"{attn.get('reason')} tokens_24h={attn.get('tokens_24h')}",
                                 data=attn)
                except Exception as e:
                    log.warn("perception", f"add_entry attention_required failed: {e}")
                try:
                    if self._feed:
                        self._feed.push("attention_required", title,
                                        f"reason={attn.get('reason')} tokens_24h={attn.get('tokens_24h')}",
                                        attn, source="autonomy")
                except Exception:
                    pass

    # ═══════════════════════════════════════════
    #  Readiness loop (TC-7c, 2026-04-28) — infrastructure_readiness tick
    # ═══════════════════════════════════════════

    def _ensure_readiness_type(self) -> None:
        """Один раз создаём тип readiness_report, если его ещё нет."""
        if self._readiness_types_ensured:
            return
        em = self._entity_manager
        if em is None:
            return
        try:
            if not em.has_type("readiness_report"):
                em.create_type(
                    "readiness_report",
                    title="Readiness report",
                    description=(
                        "Снимок инфраструктурной готовности Коана: "
                        "score, режим (bootstrap/developing/ready), "
                        "слабые компоненты, предложенные задачи."
                    ),
                    icon="🩺",
                    schema={
                        "score": {"type": "float"},
                        "mode": {"type": "string"},
                        "components": {"type": "list"},
                        "proposals": {"type": "list"},
                        "user_task_priority_multiplier": {"type": "float"},
                        "infra_task_priority_boost": {"type": "float"},
                        "ts": {"type": "string"},
                    },
                )
            self._readiness_types_ensured = True
        except Exception as e:
            log.warn("readiness", f"ensure_type failed: {e}")

    # ═══════════════════════════════════════════
    #  MVP-7 — bootstrap entity-types для активных слоёв
    # ═══════════════════════════════════════════

    def _ensure_mvp_types(self) -> None:
        """MVP-7: гарантировать наличие entity-types для backbone-слоёв.

        EntityManager._sync_registry_types обычно создаёт их сам на старте,
        но эта проверка — явный guard для миграции старых баз и для тестов.
        Идемпотентно: на готовом store — no-op.
        """
        em = self._entity_manager
        if em is None:
            return
        try:
            from mvp_bootstrap import ensure_mvp_types
            ensure_mvp_types(em)
        except Exception as e:
            log.warn("mvp", f"ensure_mvp_types failed: {e}")

    # ═══════════════════════════════════════════
    #  CC-A — Computer Control runtime singleton (2026-04-28)
    # ═══════════════════════════════════════════

    def _init_control_runtime(self) -> None:
        """Создать singleton ControlRuntime если флаг не выключен явно.

        Default ON (полный переезд). Флаг — kill-switch для разработчика;
        при явном False в feature_flags.json runtime не создаётся.

        Квитанции действий передаются предметному сервису ToolsManager.
        Идемпотентно: повторный вызов не пересоздаёт singleton.
        """
        if self._control_runtime is not None:
            return
        if getattr(self, "_body_cohort_retired", False):
            return
        try:
            from feature_flags import CC_RUNTIME_ENABLED
            ff = self._feature_flags
            if ff is not None and not ff.get(CC_RUNTIME_ENABLED, default=True):
                # Kill-switch активен.
                return
            from computer_control.runtime import ControlRuntime
            from computer_control.body_process import BodyProcessCohort
            if getattr(self, "_body_cohort", None) is None:
                self._body_cohort = BodyProcessCohort()
            # stop may have retired this engine while the inert owner was built.
            if getattr(self, "_body_cohort_retired", False):
                self._body_cohort.retire()
                return
            tm = self._tools_manager
            writer = getattr(tm, "_accept_action_receipt", None) if tm is not None else None
            # CC-B: default whitelist — только ``edit_file`` (anchor-based
            # правка существующих файлов). Расширяется по мере подключения
            # backend'ов и появления тестов на каждую capability.
            self._control_runtime = ControlRuntime(
                body_cohort=self._body_cohort,
                receipt_callback=writer,
                device_id="self",
                allowed_capabilities=frozenset({"edit_file"}),
                on_attention_required=self._cc_attention_to_feed,
            )
            log.ok("cc", "ControlRuntime singleton создан (CC-A, default ON)")
        except Exception as e:
            cohort = getattr(self, "_body_cohort", None)
            if cohort is not None:
                cohort.retire()
                self._body_cohort = None
                self._body_cohort_retired = True
            log.warn("cc", f"ControlRuntime init skipped: {e}")
            self._control_runtime = None

    def get_control_runtime(self):
        """Вернуть singleton ControlRuntime или None (kill-switch / init failed)."""
        return self._control_runtime

    def _cc_attention_to_feed(self, *, capability: str, route: str, reason: str,
                              cause_action_id: str, session_id: str,
                              target: dict, evidence: dict) -> None:
        """CC-D: ControlRuntime escalation → feed-event ``cc_attention``.

        В пользовательскую ленту — сюда идёт только то,
        что требует внимания пользователя в сознательном контуре.
        Title ≤ 15 слов. Контур ``conscious``.
        """
        if not self._feed:
            return
        # Короткий человекочитаемый title (≤15 слов).
        target_hint = target.get("file_path") or target.get("url") or ""
        if target_hint:
            title = f"CC: {capability} застрял на {target_hint}"
        else:
            title = f"CC: {capability} требует внимания ({reason})"
        # Урезаем до 15 слов жёстко.
        words = title.split()
        if len(words) > 15:
            title = " ".join(words[:15]) + "…"
        body = f"reason={reason}; route={route}; session={session_id}"
        try:
            self._feed.push(
                "cc_attention",
                title,
                body,
                {
                    "capability": capability,
                    "route": route,
                    "reason": reason,
                    "cause_action_id": cause_action_id,
                    "session_id": session_id,
                    "target": target,
                    "evidence": evidence,
                    "contour": "conscious",
                },
                source="cc_runtime",
            )
        except Exception as e:
            log.warn("cc", f"cc_attention feed push failed: {e}")

    # ═══════════════════════════════════════════
    #  MVP-2 — self_health_signal bridge (KSL-1)
    # ═══════════════════════════════════════════

    def _emit_self_health_signal(self, report) -> None:
        """Bridge readiness.report → ``self_health_signal`` entity.

        Opt-in под флагом ``KSL_SELF_EVALUATOR_ENABLED`` (off по умолчанию):
        автономная переоценка собственного здоровья включается оператором,
        иначе шум в feed.

        level из ``report.score``:
          - >= 0.7 → green
          - >= 0.3 → yellow
          - <  0.3 → red

        reasons собираются из слабых компонентов (sub_score < target).
        При level==red — push ``self_health_alert`` в feed
        с ``contour="subconscious"``.
        """
        flags = self._feature_flags
        if flags is None:
            return
        try:
            from feature_flags import KSL_SELF_EVALUATOR_ENABLED
            if not flags.get(KSL_SELF_EVALUATOR_ENABLED, False):
                return
        except Exception:
            return

        em = self._entity_manager
        if em is None or report is None:
            return

        score = float(getattr(report, "score", 0.0) or 0.0)
        if score >= 0.7:
            level = "green"
        elif score >= 0.3:
            level = "yellow"
        else:
            level = "red"

        reasons: list[str] = []
        try:
            for c in (getattr(report, "components", None) or ()):
                sub = float(getattr(c, "sub_score", 0.0) or 0.0)
                target = float(getattr(c, "target", 0.0) or 0.0)
                if target > 0 and sub < target:
                    name = getattr(c, "component", "?")
                    reasons.append(f"{name}: {sub:.2f}<{target:.2f}")
        except Exception:
            pass
        if not reasons and level != "green":
            reasons.append(f"low readiness score={score:.2f}")

        from datetime import datetime as _dt
        ts = _dt.now().strftime("%Y-%m-%d %H:%M:%S")
        title = f"self {level} {ts[:16]}"
        try:
            em.add_entry(
                "self_health_signal",
                title=title,
                description=f"level={level} score={score:.2f}",
                data={
                    "level": level,
                    "score": round(score, 4),
                    "reasons": reasons,
                    "ts": ts,
                },
            )
        except Exception as e:
            log.warn("self_health", f"add_entry failed: {e}")

        if level == "red":
            try:
                if self._feed is not None:
                    self._feed.push(
                        "self_health_alert",
                        f"self-health red ({score:.2f})",
                        f"reasons: {'; '.join(reasons[:3]) or 'low readiness'}",
                        {
                            "level": level,
                            "score": round(score, 4),
                            "reasons": reasons,
                        },
                        source="ksl",
                        contour="subconscious",
                    )
            except Exception:
                pass

    def _collect_existing_infra_titles(self) -> list:
        """Уже-существующие инфраструктурные задачи для dedup.

        Включает и pending, и недавно завершённые (done/failed) задачи —
        чтобы readiness-runner не плодил один и тот же
        infrastructure-proposal каждый тик.

        Cooldown для done/failed — 24 часа: если задача провалилась
        как pseudo-task ради метрики, повторно её предлагать раньше
        бессмысленно (метрика не изменится за минуты).
        """
        try:
            stack = (getattr(self, "_all_task_stack", None)
                     or getattr(self, "_task_stack", None))
            if stack is None:
                return []
            items = stack.list_items()  # все статусы
            out = []
            cooldown_secs = 24 * 3600
            now = time.time()
            for it in items:
                if not isinstance(it, dict):
                    continue
                if it.get("kind") != "infrastructure":
                    continue
                title = it.get("title") or ""
                if not title:
                    continue
                status = (it.get("status") or "").lower()
                if status == "pending":
                    out.append(title)
                    continue
                if status in ("done", "failed", "cancelled"):
                    completed_at = it.get("completed_at") or ""
                    if not completed_at:
                        # Без timestamp — считаем «свежим» консервативно.
                        out.append(title)
                        continue
                    try:
                        ts = time.mktime(
                            time.strptime(
                                completed_at, "%Y-%m-%d %H:%M:%S"
                            )
                        )
                    except Exception:
                        out.append(title)
                        continue
                    if (now - ts) < cooldown_secs:
                        out.append(title)
            return out
        except Exception:
            return []

    def _push_readiness_proposal(self, proposal, kwargs) -> None:
        """Push BootstrapProposal в основной task_stack с заданными kwargs."""
        stack = (getattr(self, "_all_task_stack", None)
                 or getattr(self, "_task_stack", None))
        if stack is None:
            raise RuntimeError("no task stack available")
        stack.add(**kwargs)

    def _persist_readiness_report(self, report) -> None:
        """Сохраняем ReadinessReport как entity readiness_report."""
        em = self._entity_manager
        if em is None:
            raise RuntimeError("no entity manager")
        from datetime import datetime as _dt
        ts = _dt.now().strftime("%Y-%m-%d %H:%M:%S")
        title = f"readiness {report.mode} {report.score:.2f} {ts[:16]}"
        components = [
            {
                "component": c.component,
                "sub_score": round(c.sub_score, 4),
                "weight": c.weight,
                "available": c.available,
                "target": c.target,
                "note": c.note,
            }
            for c in report.components
        ]
        proposals = [
            {
                "component": p.component,
                "title": p.title,
                "rationale": p.rationale,
                "priority": round(p.priority, 4),
            }
            for p in report.proposals
        ]
        data = {
            "score": round(report.score, 4),
            "mode": report.mode,
            "components": components,
            "proposals": proposals,
            "user_task_priority_multiplier":
                report.user_task_priority_multiplier,
            "infra_task_priority_boost":
                report.infra_task_priority_boost,
            "ts": ts,
        }
        em.add_entry(
            "readiness_report", title,
            description=f"score={report.score:.2f} mode={report.mode}",
            data=data,
        )

    def _emit_readiness_tick(self) -> None:
        """Periodic readiness tick: probe → runner → persist + push.

        Вызывается каждый цикл, но реальная работа выполняется не чаще
        чем раз в ``_readiness_interval_sec``.
        """
        em = self._entity_manager
        if em is None:
            return
        now = time.monotonic()
        if (self._readiness_last_tick > 0
                and now - self._readiness_last_tick
                < self._readiness_interval_sec):
            return
        self._readiness_last_tick = now

        self._ensure_readiness_type()
        if not self._readiness_types_ensured:
            return

        try:
            snapshot = build_readiness_snapshot(
                tools_manager=self._tools_manager,
                resource_connector=self._resource_connector,
                entity_manager=em,
                control_runtime=getattr(self, "_control_runtime", None),
            )
        except Exception as e:
            log.warn("readiness", f"build_snapshot failed: {e}")
            return

        try:
            existing = self._collect_existing_infra_titles()
            result = run_readiness_tick(
                snapshot,
                previous_mode=self._readiness_last_mode or None,
                existing_titles=existing,
                push_proposal=self._push_readiness_proposal,
                persist_report=self._persist_readiness_report,
                max_proposals=self._readiness_max_proposals,
            )
        except Exception as e:
            log.warn("readiness", f"run_tick failed: {e}")
            return

        previous_mode = self._readiness_last_mode
        self._readiness_last_mode = result.report.mode

        # MVP-2: bridge readiness report → self_health_signal entity (KSL-1).
        # Idempotent / opt-in (KSL_SELF_EVALUATOR_ENABLED).
        try:
            self._emit_self_health_signal(result.report)
        except Exception as e:
            log.warn("self_health", f"emit failed: {e}")

        # Распространяем report в очереди для приоритезации pop/peek (TC-7c2).
        try:
            for stack in (self._task_stack, self._all_task_stack):
                setter = getattr(stack, "set_readiness_report", None)
                if setter is not None:
                    setter(result.report)
        except Exception:
            pass

        if result.pushed:
            log.ok(
                "readiness",
                (f"mode={result.report.mode} "
                 f"score={result.report.score:.2f} "
                 f"+{len(result.pushed)} infra-задач"),
            )

        # TC-8: журнал переключений readiness-режима.
        # Эмитится только когда режим реально сменился (включая первый раз
        # после запуска, когда previous_mode пустой).
        new_mode = result.report.mode
        if previous_mode != new_mode:
            try:
                if self._feed is not None:
                    self._feed.push(
                        "readiness_mode_change",
                        f"режим: {previous_mode or '∅'} → {new_mode}",
                        f"score={result.report.score:.2f}",
                        {
                            "from_mode": previous_mode,
                            "to_mode": new_mode,
                            "score": round(result.report.score, 4),
                        },
                        source="autonomy",
                        contour="subconscious",
                    )
            except Exception:
                pass

        # Push в feed (best-effort) — видимость для пользователя
        try:
            if self._feed and result.persisted:
                self._feed.push(
                    "readiness_report",
                    f"readiness {result.report.mode}",
                    f"score={result.report.score:.2f} "
                    f"pushed={len(result.pushed)} "
                    f"skipped={len(result.skipped)}",
                    {
                        "mode": result.report.mode,
                        "score": round(result.report.score, 4),
                    },
                    source="autonomy",
                    contour="subconscious",
                )
        except Exception:
            pass

    # ═══════════════════════════════════════════
    #  Stage D/E: EntityQueue injection
    # ═══════════════════════════════════════════

    def _inject_entity_queues(self):
        """Replace JSON-backed Stacks with SQLite-backed QueueAdapters.

        Creates EntityQueue → QueueAdapter for tasks, ReviewQueue for reviews,
        and QueueAdapters for context_process and research.
        Migrates pending items from old JSON Stacks if needed (one-time).
        Injects via balancer.set_queue() which transfers scheduling metadata.
        """
        from queue_adapter import FilteredQueueAdapter, QueueAdapter, ReviewQueue
        from entity_queue import EntityQueue

        tm = self._tools_manager
        em = self._entity_manager
        if tm is None or em is None:
            log.warn("queue", "ToolsManager/EntityManager not available — skipping injection")
            return

        # Use EntityQueues from ToolsManager (created during __init__)
        task_eq = getattr(tm, 'entity_task_queue', None)
        review_eq = getattr(tm, 'entity_review_queue', None)

        # Validate: must be real EntityQueue instances (not mocks)
        if not isinstance(task_eq, EntityQueue):
            task_eq = None
        if not isinstance(review_eq, EntityQueue):
            review_eq = None

        if task_eq is None or review_eq is None:
            log.warn("queue", "EntityQueues not available — keeping JSON-backed Stacks")
            return

        # Migrate pending items from old JSON Stacks → SQLite (one-time)
        old_task_stack = self._balancer.get(MODE_TASK)
        old_review_stack = self._balancer.get(MODE_REVIEW)

        if hasattr(old_task_stack, '_items_file') and getattr(old_task_stack, 'has_items', False):
            self._migrate_stack_to_entity(old_task_stack, task_eq, "tasks")
        if hasattr(old_review_stack, '_items_file') and getattr(old_review_stack, 'has_items', False):
            self._migrate_stack_to_entity(old_review_stack, review_eq, "reviews")

        # Canonical all-task view for GUI CRUD and review resume.
        all_task_adapter = QueueAdapter(task_eq, mode=MODE_TASK)
        # Задачи перепроверки старого графа (source=resource_learn) снятый режим
        # больше не исполняет: они ждут в очереди своей очистки, а не агента.
        task_adapter = FilteredQueueAdapter(
            task_eq,
            mode=MODE_TASK,
            exclude_source="resource_learn",
        )

        # Create ReviewQueue (extends QueueAdapter with review-specific methods)
        review_queue = ReviewQueue(review_eq, em, task_queue=all_task_adapter)

        # Inject into balancer (replaces old Stacks, transfers scheduling metadata)
        self._balancer.set_queue(MODE_TASK, task_adapter)
        self._balancer.set_queue(MODE_REVIEW, review_queue)

        # Update internal references
        self._all_task_stack = all_task_adapter
        self._task_stack = task_adapter
        self._review_stack = review_queue
        self._review_manager = review_queue

        # ── Stage E: Context and Research queues ──
        self._inject_context_research_queues(em)

        # Recover stale executing items (from previous crash)
        all_eqs = [task_eq, review_eq]
        for attr in ('entity_ctx_queue', 'entity_research_queue'):
            eq = getattr(tm, attr, None)
            if isinstance(eq, EntityQueue):
                all_eqs.append(eq)
        for eq in all_eqs:
            try:
                recovered = eq.recover_stale()
                if recovered:
                    log.ok("queue", f"Recovered {recovered} stale items in {eq.type_id}")
            except Exception as e:
                log.warn("queue", f"recover_stale({eq.type_id}): {e}")

        log.ok("queue", "SQLite-backed queues injected for tasks, reviews, context, research")

    def _inject_context_research_queues(self, em):
        """Create and inject EntityQueues for context_process and research modes."""
        from queue_adapter import FilteredQueueAdapter, QueueAdapter
        from entity_queue import EntityQueue

        tm = self._tools_manager
        if tm is None:
            return

        # ── Context queue ──
        ctx_eq = getattr(tm, 'entity_ctx_queue', None)
        if ctx_eq is None:
            try:
                ctx_eq = EntityQueue(em, "context_queue", max_concurrent=1)
                tm.entity_ctx_queue = ctx_eq
            except Exception as e:
                log.warn("queue", f"Failed to create context EntityQueue: {e}")
                ctx_eq = None

        if ctx_eq is not None and isinstance(ctx_eq, EntityQueue):
            # Migrate old ctx Stack items
            old_ctx = self._balancer.get(MODE_CONTEXT_PROCESS)
            if hasattr(old_ctx, '_items_file') and getattr(old_ctx, 'has_items', False):
                self._migrate_stack_to_entity(old_ctx, ctx_eq, "context_queue")

            # Body attention has no admitted summary recipient; retain its rows
            # in the shared queue without dispatching them as summary contexts.
            ctx_adapter = FilteredQueueAdapter(
                ctx_eq, mode=MODE_CONTEXT_PROCESS, exclude_source="body_event",
            )
            self._balancer.set_queue(MODE_CONTEXT_PROCESS, ctx_adapter)
            self._ctx_stack = ctx_adapter
            log.ok("queue", "Context queue → SQLite EntityQueue")

        # ── Research queue ──
        research_eq = getattr(tm, 'entity_research_queue', None)
        if research_eq is None:
            try:
                research_eq = EntityQueue(em, "research_queue", max_concurrent=1)
                tm.entity_research_queue = research_eq
            except Exception as e:
                log.warn("queue", f"Failed to create research EntityQueue: {e}")
                research_eq = None

        if research_eq is not None and isinstance(research_eq, EntityQueue):
            # Migrate old research Stack items
            old_research = self._balancer.get(MODE_RESEARCH)
            if hasattr(old_research, '_items_file') and getattr(old_research, 'has_items', False):
                self._migrate_stack_to_entity(old_research, research_eq, "research_queue")

            research_adapter = QueueAdapter(research_eq, mode=MODE_RESEARCH)
            self._balancer.set_queue(MODE_RESEARCH, research_adapter)
            self._research_stack = research_adapter
            log.ok("queue", "Research queue → SQLite EntityQueue")

    def _migrate_stack_to_entity(self, old_stack, eq, label: str):
        """Migrate active items from JSON Stack to EntityQueue (one-time).

        Only runs if EntityQueue is empty AND old Stack has active items.
        After migration, renames old JSON file to .bak.
        """
        try:
            # Skip if EntityQueue already has items
            if eq.pending_count() > 0 or eq.active_count() > 0:
                return

            items = old_stack.list_items() if hasattr(old_stack, 'list_items') else []
            active_items = [
                i for i in items
                if i.get("status") in ("pending", "in_progress", "reviewing")
            ]
            if not active_items:
                return

            # Fields to skip (handled separately or auto-generated)
            skip_keys = {
                "id", "title", "description", "source", "priority",
                "status", "started_at", "completed_at", "result", "error",
                "created_at", "retry_count", "attached_context", "context_ref",
            }

            migrated = 0
            for item in active_items:
                extra = {}
                for k, v in item.items():
                    if k not in skip_keys and v is not None and v != "" and v != 0:
                        extra[k] = v

                entry = eq.add(
                    title=item.get("title", ""),
                    description=item.get("description", ""),
                    priority=item.get("priority", "normal"),
                    source=item.get("source", "agent"),
                    context_ref=item.get("context_ref", ""),
                    **extra,
                )
                if entry:
                    migrated += 1

            if migrated:
                # Rename old JSON to .bak
                items_file = getattr(old_stack, '_items_file', None)
                if items_file and items_file.exists():
                    bak_path = items_file.with_suffix('.json.bak')
                    try:
                        items_file.rename(bak_path)
                    except Exception as e:
                        log.warn("queue", f"Rename {items_file} → .bak failed: {e}")
                log.ok("queue", f"Migrated {migrated} {label} items: JSON → SQLite")

        except Exception as e:
            log.warn("queue", f"Migration {label}: {e}")

    def _validate_task_results(self):
        """Проверить все 'done' задачи на фейковые результаты.

        Если result содержит сырой tool-call (парсер не смог его выполнить),
        помечаем задачу как failed чтобы не засорять контекст.
        """
        if not self._task_stack:
            return
        if not hasattr(self._task_stack, 'list_tasks'):
            log.warn("reflections",
                f"_task_stack is {type(self._task_stack).__name__}, "
                f"expected Stack with list_tasks — skipping validation")
            return
        done_tasks = self._task_stack.list_tasks(status="done")
        fixed = 0
        for t in done_tasks:
            result = (t.get("result") or "").strip()
            if not result:
                continue
            # Детекция сырого tool-call в результате
            is_raw_tool = (
                result.startswith('```tool') or
                (result.startswith('{"tool"') and result.rstrip().endswith('}'))
            )
            if is_raw_tool:
                task_id = t["id"]
                self._task_stack.fail(
                    task_id,
                    "Фейковый результат: tool-call не был выполнен (баг парсера)"
                )
                log.warn("reflections",
                    f"Задача #{task_id} переведена done→failed: сырой tool-call в result")
                fixed += 1
        if fixed:
            log.ok("reflections", f"Валидация: исправлено {fixed} фейковых 'done' задач")

    # ═══════════════════════════════════════════
    #  Управление потоком
    # ═══════════════════════════════════════════

    def start(self):
        """Запустить фоновый поток."""
        if not self._enabled:
            return
        if self._running:
            return
        # Restore persisted copilot queue
        self._copilot_queue_load()
        self._completion_cooldowns_load()
        # Валидация задач перед запуском — ловим фейковые "done" с сырыми tool-call
        self._validate_task_results()
        self._stop_event.clear()
        self._interrupt_event.clear()
        self._running = True
        self._last_heartbeat = time.monotonic()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="koan-reflections")
        self._thread.start()
        # Запуск watchdog
        self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True, name="koan-watchdog")
        self._watchdog_thread.start()
        log.ok("reflections", "Фоновый поток запущен (watchdog активен)")

    def stop(self):
        """Полная остановка потока."""
        self._body_cohort_retired = True
        cohort = getattr(self, "_body_cohort", None)
        if cohort is not None:
            cohort.retire()
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        self._interrupt_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        self._thread = None
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            self._watchdog_thread.join(timeout=3)
        self._watchdog_thread = None
        log.ok("reflections", "Фоновый поток остановлен")

    def ensure_threads_alive(self) -> dict[str, Any]:
        """Restart reflection/watchdog threads if they died while ``_running``."""
        if not self._running or self._stop_event.is_set():
            return {"restarted": []}
        restarted: list[str] = []
        if self._thread is None or not self._thread.is_alive():
            log.warn("reflections", "Фоновый поток умер — перезапуск")
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="koan-reflections",
            )
            self._thread.start()
            restarted.append("reflections")
            self._last_heartbeat = time.monotonic()
        if self._watchdog_thread is None or not self._watchdog_thread.is_alive():
            log.warn("reflections", "Watchdog умер — перезапуск")
            self._watchdog_thread = threading.Thread(
                target=self._watchdog_loop, daemon=True, name="koan-watchdog",
            )
            self._watchdog_thread.start()
            restarted.append("watchdog")
        return {"restarted": restarted}

    def interrupt(self, correlation_id: str = ""):
        """Прервать текущую активность (пользователь ввёл команду).

        Всегда ставит флаг прерывания, даже если движок сейчас idle —
        это не даёт циклу запустить новую задачу, пока идёт запрос пользователя.

        Если активна работа с Ollama — дополнительно обрывает HTTP-соединение,
        чтобы GPU освободился для запроса пользователя.

        ``correlation_id`` идентифицирует конкретное поколение (для будущей
        многоканальной поддержки; сейчас логируется, но не фильтрует).
        """
        self._interrupt_event.set()
        if self._active:
            # Принудительно обрываем HTTP-соединение с Ollama,
            # чтобы GPU освободился для запроса пользователя
            resp = self._current_response
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
                self._current_response = None
            mode_name = {
                "reflect": "размышление",
                "task": "фоновая задача",
                "review": "ревью",
                "context_process": "обработка контекста",
                "research": "исследование",
                "strategy": "стратегия",
            }.get(self._current_mode or "", "активность")
            suffix = f" [{correlation_id}]" if correlation_id else ""
            log.action("reflections", f"{mode_name} прервано{suffix}")
        else:
            suffix = f" [{correlation_id}]" if correlation_id else ""
            log.action("reflections", f"прерывание (idle → hold){suffix}")

    def chat_hold(self):
        """No-op: scheduling managed by PriorityQueue preemption."""
        pass

    def resume(self):
        """No-op: scheduling managed by PriorityQueue preemption."""
        pass

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def current_mode(self) -> Optional[str]:
        return self._current_mode if self._active else None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool):
        self._enabled = value
        if not value:
            self.stop()

    @property
    def idle_power(self) -> float:
        """Текущая мощность idle (0.01..1.0)."""
        return self._idle_power

    def set_idle_power(self, power: float):
        """Установить мощность idle. P=1.0 макс скорость, P=0.1 = 10%.

        Формула простоя: N * (1-P) / P, где N — длительность цепочки.
        Пример: цепочка 30с, P=0.1 → пауза 270с (4.5 мин).
        """
        self._idle_power = max(0.01, min(1.0, float(power)))
        self._balancer.idle_power = self._idle_power
        self._balancer.save()
        log.ok("reflections", f"Мощность idle: {self._idle_power:.0%}")

    def _wire_task_fail_hook(self) -> None:
        """Subscribe to stack.fail() to create postmortem reviews.

        Many code paths bypass the normal review pipeline and just call
        `_task_stack.fail(task_id, error)` (tool dispatcher errors,
        ToolGuard breaker, context_processor failures, copilot timeouts).
        Without this hook those failures never reach review_engine and
        the user only sees the "failed" badge. The hook ensures every
        non-trivial failure becomes a `task_review` so the postmortem
        mechanism can decide whether to retry, drop, or escalate.
        """
        stacks = []
        for attr in ("_task_stack", "_all_task_stack"):
            s = getattr(self, attr, None)
            if s is not None and s not in stacks:
                stacks.append(s)
        for s in stacks:
            try:
                s.on_fail = self._on_task_failed
            except Exception:
                pass

    def _on_task_failed(self, item: Dict[str, Any], error: str) -> None:
        """Stack.fail() callback → create postmortem task_review.

        Dedupe rules (mirroring the existing logic in `_finalize_task`):
        - skip user-sourced tasks (the user sees errors directly)
        - skip if more than 3 task_reviews are already pending
        - skip if a review already exists for this task (anti-duplicate)
        - skip "Реализовать инструмент: …" auto-tasks (they spam the queue)
        """
        if not isinstance(item, dict):
            return
        task_id = item.get("id")
        if not task_id:
            return
        if not self._review_manager:
            return
        title = (item.get("title") or "").strip()
        if not title:
            return
        # Skip auto-spawned "missing tool" tasks — they're just noise.
        if title.startswith("Реализовать инструмент:"):
            return
        # Skip user tasks (user already sees the error).
        if (item.get("source") or "") == "user":
            return
        try:
            pending = self._review_manager.pending_count(
                review_type="task_review")
            if pending >= 3:
                return
        except Exception:
            pass
        # Anti-duplicate: don't create a second review for the same task.
        try:
            rs = getattr(self, "_review_stack", None)
            if rs is not None:
                existing = rs.list_items(status="pending") or []
                for r in existing:
                    if (r.get("review_type") == "task_review"
                            and int(r.get("target_id") or 0) == int(task_id)):
                        return
        except Exception:
            pass
        try:
            description = (item.get("description") or "").strip()
            self._review_manager.create_review(
                review_type="task_review",
                target_id=int(task_id),
                target_type="task",
                title=f"Postmortem #{task_id}: {title[:80]}",
                description=(
                    f"Задача провалилась вне обычного review-pipeline.\n\n"
                    f"Заголовок: {title}\n"
                    f"Описание: {description[:500]}\n\n"
                    f"Ошибка: {error[:500]}"
                ),
                extra_data={
                    "task_status": "failed",
                    "context_ref": f"task#{task_id}",
                    "postmortem": True,
                },
            )
            try:
                self._push_feed(
                    "review_created",
                    f"Postmortem #{task_id}: {title[:60]}",
                    f"Ошибка: {error[:300]}",
                    {"review_type": "task_review", "target_id": task_id,
                     "target_type": "task", "task_status": "failed",
                     "postmortem": True},
                    source="review_engine",
                )
            except Exception:
                pass
        except Exception as e:
            log.warn("reflections",
                     f"postmortem review creation failed: {e}")

    def _on_fullscreen_change(self, is_fullscreen: bool):
        """Callback от ActivityMonitor при смене fullscreen-состояния.

        При fullscreen (игра, видео) — снижаем idle_power до минимума.
        При выходе — восстанавливаем сохранённое значение.
        Не персистим изменение (не вызываем set_idle_power),
        чтобы не засорять _balance.json временными переключениями.

        **Что это гасит, а что гасить не вправе (T-2562).** Снижение мощности — про
        бюджет процессора ради игры, а не про приватность: полноэкранный гейт съёмки
        снят (§I-D1, Q-094/Q-095), и `surface_capture` полноэкранное окно не
        останавливает. Но мощность управляет паузой главного цикла (`MAX_PAUSE` 120 с),
        а механический тик — единственное, что двигает тихую съёмку с её интервалом
        15 или 60 с. Получалось, что снятый гейт возвращался через бюджет: съёмка в
        игре не останавливалась, а замедлялась вчетверо-шестеро.

        Решено разделить. Мощность по-прежнему гасит дорогое — цепочки с LLM, ради
        которых порог и вводился. Механические задачи она больше не тормозит:
        `_cap_pause_by_mechanical` обрезает паузу до ближайшей задачи по интервалу.
        Основание — числа замера 2026-09-24: захват в полноэкранной игре стоит 0,41%
        одного ядра и 1,95% кодировщика при загрузке видеокарты 82,3%. Такой ценой
        игре не мешают, а частотой съёмки в игре платить не за что.
        """
        if is_fullscreen:
            self._saved_idle_power_fs = self._idle_power
            self._idle_power = 0.01
            self._balancer.idle_power = 0.01
            # НЕ вызываем save() — временное изменение
            log.ok("reflections",
                   "🖥 Fullscreen ON → idle_power 0.01 (фон приостановлен)")
        else:
            restored = getattr(self, '_saved_idle_power_fs', None)
            if restored is not None and restored > 0.01:
                self._idle_power = restored
                self._balancer.idle_power = restored
                self._saved_idle_power_fs = None
                log.ok("reflections",
                       f"🖥 Fullscreen OFF → idle_power {restored:.0%} (восстановлено)")

    def _cap_pause_by_mechanical(self, pause: float) -> float:
        """Пауза цикла не длиннее срока ближайшей механической задачи (T-2562).

        Механические задачи (тихая съёмка, мониторинг каналов, аудит) несут свой
        интервал и LLM не трогают, но выполняются они только на обороте главного цикла.
        Значит их настоящий период — не заявленный интервал, а пауза цикла, если та
        длиннее. При полноэкранном окне мощность падает до 0.01, пауза упирается в
        `MAX_PAUSE` 120 с — и съёмка с интервалом 60 с шла раз в две минуты, а с
        интервалом 15 с (срочный сбор) — в восемь раз реже заявленного.

        Обрезка снимает это, ничего не ломая в бюджете: цикл просыпается, дёшево
        (проверка времени) прогоняет механику и — если дорогого делать нечего — снова
        засыпает. Цепочки с LLM по-прежнему разрежены мощностью: она решает, что
        делать на обороте, а здесь решается только, когда обороту быть.
        """
        scheduler = getattr(self, "_mechanical", None)
        if scheduler is None:
            return pause
        try:
            wait = scheduler.seconds_until_next_due()
        except Exception:
            return pause
        if wait is None:
            return pause
        return max(float(self.PAUSE_BETWEEN), min(float(pause), float(wait)))

    def _interrupted(self) -> bool:
        """Проверить, было ли прерывание."""
        return self._interrupt_event.is_set() or self._stop_event.is_set()

    def _run_mode_preflight(self, mode: str):
        preflight = getattr(self, "_preflight", None)
        if preflight is None:
            return None
        try:
            return preflight.check(mode)
        except Exception as exc:
            log.warn("reflections", f"preflight failed [{mode}]: {exc}")
            return None

    INTERRUPT_SAFETY_TIMEOUT = 120  # Макс время ожидания (сек)
    HEARTBEAT_INTERVAL = 5           # Логировать heartbeat каждые N циклов
    BUDGET_HOLD_WAIT = 15            # Пауза по бюджету: следующая проверка через N секунд
    BUDGET_HOLD_LOG_INTERVAL = 300   # Строка в журнал о паузе — не чаще раза в N секунд

    def _budget_holds(self, mode: str) -> bool:
        """Не пускать режим, если класс его модели (платная/Ollama) сверх часового лимита.

        Задачу или ревью, поставленные человеком, и режим, назначенный force_next_mode,
        бюджет не держит. Чат сюда не приходит вовсе. Пауза и её снятие — по записи в ленте.
        """
        self._update_background_budget()
        balancer = self._balancer
        if getattr(balancer, "_last_was_user_task", False) or getattr(balancer, "_last_was_forced", False):
            return False
        cls = self._mode_budget_class(mode)
        if not self._background_budget.blocks(cls):
            return False
        now = time.monotonic()
        if now - self._last_budget_hold_log > self.BUDGET_HOLD_LOG_INTERVAL:
            self._last_budget_hold_log = now
            log.data("reflections", "budget",
                     f"{mode}: пауза по бюджету ({cls}, "
                     f"{self._background_budget.used.get(cls, 0)} токенов за час)")
        return True

    def _update_background_budget(self) -> None:
        """Пересчитать токены часа по классам; начало и конец паузы — в ленту."""
        from datetime import datetime as _dt, timezone as _tz
        try:
            from token_tracker import token_tracker
            calls = token_tracker.get_calls()
        except Exception:
            calls = []
        used = background_budget.hourly_tokens(calls, _dt.now(_tz.utc))
        limits = background_budget.limits(self._base_config)
        for change in self._background_budget.update(used, limits):
            entry = change.feed()
            if change.paused:
                log.warn("reflections", entry["title"])
            else:
                log.ok("reflections", entry["title"])
            self._push_feed(entry["type"], entry["title"], entry["body"],
                            entry["data"], source="budget")

    def _mode_budget_class(self, mode: str) -> str:
        """Платная или бесплатная модель у режима: mode → group → дефолтная модель."""
        fallback = background_budget.provider_class(
            getattr(self._default_llm_provider, "provider_type", ""))
        default_model = self._default_ollama_model or ""
        profile_key = self._balancer.resolve_model(mode, global_default=default_model)
        return background_budget.model_class(
            profile_key,
            self._base_config.get("model_profiles", {}) or {},
            self._balancer.model_pools or {},
            fallback,
        )

    def _loop(self):
        """Фоновый цикл: ждём idle → выбираем режим → пушим в очередь."""
        while not self._stop_event.is_set():
            self._last_heartbeat = time.monotonic()  # Watchdog видит что цикл жив

            # Ждём IDLE_DELAY секунд
            if self._stop_event.wait(timeout=self.IDLE_DELAY):
                break

            # Если прервали (preemption) — ждём с таймаутом
            if self._interrupt_event.is_set():
                wait_start = time.monotonic()
                while self._interrupt_event.is_set() and not self._stop_event.is_set():
                    elapsed = time.monotonic() - wait_start
                    self._last_heartbeat = time.monotonic()
                    if elapsed > self.INTERRUPT_SAFETY_TIMEOUT:
                        log.warn("reflections",
                            f"Авто-resume: interrupt висел {elapsed:.0f}с")
                        self._interrupt_event.clear()
                        break
                    time.sleep(0.5)
                continue  # Перезапускаем idle-таймер

            self._balancer.cycle_counter += 1

            # ── Периодическое восстановление зависших задач ──
            if self._balancer.cycle_counter % 5 == 0:
                try:
                    _recovery_stack = getattr(self, '_all_task_stack', None) or self._task_stack
                    _previous_task_stack = self._task_stack
                    self._task_stack = _recovery_stack
                    try:
                        self._recover_stuck_tasks()
                    finally:
                        self._task_stack = _previous_task_stack
                except Exception:
                    pass

            # ── Проверка целостности модели (каждые 10 циклов) ──
            if self._balancer.cycle_counter % 10 == 0:
                try:
                    self._check_model_integrity()
                except Exception:
                    pass

            # Heartbeat — чтобы видеть что цикл жив
            if self._balancer.cycle_counter % self.HEARTBEAT_INTERVAL == 0:
                _heartbeat_stack = getattr(self, '_all_task_stack', None) or self._task_stack
                pending = _heartbeat_stack.pending_count() if _heartbeat_stack else 0
                log.action("reflections",
                    f"♻ цикл #{self._balancer.cycle_counter}, pending={pending}, "
                    f"reflects_подряд={self._balancer.consecutive_reflects}")

            # ── Планировщик: проверяем и запускаем действия по расписанию ──
            if self._scheduler and self._balancer.cycle_counter % 10 == 0:
                try:
                    due_actions = self._scheduler.get_due_actions()
                    for action in due_actions:
                        action_type = action.get("action_type", "task")
                        action_text = action.get("action", "")
                        action_name = action.get("name", "scheduled")
                        _target_task_stack = getattr(self, '_all_task_stack', None) or self._task_stack
                        if action_type == "task" and _target_task_stack and action_text:
                            _target_task_stack.add(action_text)
                            log.ok("scheduler", f"⏰ Запланированная задача: {action_name} → task_add")
                            if self._feed:
                                self._feed.push("scheduled_task", f"⏰ Запланировано: {action_name}",
                                    f"Действие по расписанию: {action_text[:200]}",
                                    {"action_name": action_name, "action_text": action_text[:300]},
                                    source="scheduler")
                        self._scheduler.mark_executed(action["id"])
                except Exception as e:
                    log.warn("scheduler", f"Ошибка планировщика: {e}")

            # ── Rate-limit backoff: ждём если API rate-limited ──
            _now_mono = time.monotonic()
            _rl_remaining = self._rate_limit_until - _now_mono
            if _rl_remaining > 0:
                log.data("reflections", "rate_limit",
                    f"Rate-limit backoff: ожидание {_rl_remaining:.0f}с")
                # Спим с проверкой interrupt каждую секунду
                _rl_end = self._rate_limit_until
                while time.monotonic() < _rl_end and not self._stop_event.is_set():
                    if self._interrupt_event.is_set():
                        break
                    self._last_heartbeat = time.monotonic()
                    time.sleep(1)
                if self._interrupt_event.is_set() or self._stop_event.is_set():
                    continue

            # ── Error backoff: доп. пауза при серии ошибок ──
            if self._error_backoff > 0:
                log.data("reflections", "error_backoff",
                    f"Error backoff: +{self._error_backoff:.0f}с (ошибок подряд: {self._consecutive_errors})")
                _eb_until = time.monotonic() + self._error_backoff
                while time.monotonic() < _eb_until and not self._stop_event.is_set():
                    if self._interrupt_event.is_set():
                        break
                    self._last_heartbeat = time.monotonic()
                    time.sleep(1)
                if self._interrupt_event.is_set() or self._stop_event.is_set():
                    continue

            # ── Mechanical scheduler: встроенные периодические задачи без LLM.
            # Дёшево (time-check), не блокирует выбор режима балансировщиком.
            try:
                self._mechanical.tick(
                    on_error=lambda job, exc: log.warn(
                        "mech_sched", f"{job.name}: {exc}"))
            except Exception as _e:
                log.warn("mech_sched", f"tick failed: {_e}")

            # ── Perception metrics emit (И-6 wiring) — идемпотентно по часу ──
            try:
                self._emit_perception_metrics()
            except Exception as _e:
                log.warn("perception", f"emit failed: {_e}")

            # ── Readiness tick (TC-7c) — раз в N минут собираем snapshot,
            #     персистим report и пушим infrastructure-задачи в стек ──
            try:
                self._emit_readiness_tick()
            except Exception as _e:
                log.warn("readiness", f"tick failed: {_e}")

            # ── Early gate: если executor уже что-то делает (или в очереди
            #    есть pending) — не запускаем _choose_mode и не спамим
            #    "Режим: ..." логи. Просто ждём и продолжаем цикл. Это
            #    устраняет частую регистрацию в фиде одного и того же
            #    режима (уборка/аудит), пока его задача ещё крутится.
            if self._priority_queue is not None:
                _running = self._priority_queue.get_running()
                if _running or self._priority_queue.pending_count() > 0:
                    _now_mono = time.monotonic()
                    if _now_mono - getattr(self, '_last_skip_push_log', 0) > 30:
                        log.data("reflections", "queue",
                                 f"executor busy "
                                 f"(running={_running.action_type if _running else None}, "
                                 f"pending={self._priority_queue.pending_count()}) "
                                 f"— skipping mode selection")
                        self._last_skip_push_log = _now_mono
                    self._last_heartbeat = time.monotonic()
                    time.sleep(2)
                    continue

            # Выбираем режим: размышление, задача или уборка
            try:
                mode = self._choose_mode()
            except Exception as exc:
                log.warn("reflections", f"choose_mode failed: {exc}")
                self._last_heartbeat = time.monotonic()
                time.sleep(2)
                continue

            preflight = self._run_mode_preflight(mode)
            if preflight and getattr(preflight, "action", "allow") != "allow":
                if getattr(preflight, "reason", ""):
                    log.data("reflections", "preflight",
                             f"[{mode}] {preflight.reason}")
                self._balancer.tick(mode)
                self._last_heartbeat = time.monotonic()
                time.sleep(2)
                continue

            # ── Copilot routing: если режим маршрутизирован через Copilot ──
            if self.is_copilot_routed(mode):
                self._copilot_enqueue_mode(mode)
                self._last_heartbeat = time.monotonic()
                time.sleep(2)  # Не спамим очередь
                continue

            # ── Бюджет фона: модель режима сверх часового лимита — ждём ──
            try:
                _held = self._budget_holds(mode)
            except Exception as exc:
                log.warn("reflections", f"budget check failed [{mode}]: {exc}")
                _held = False
            if _held:
                self._last_heartbeat = time.monotonic()
                if self._stop_event.wait(timeout=self.BUDGET_HOLD_WAIT):
                    break
                continue

            # ── Замеряем время выполнения цепочки ──
            chain_start = time.monotonic()

            # ══ Unified Queue: если есть очередь — отправляем туда ══
            if self._priority_queue is not None:
                from priority_queue import Priority

                # ── Rate-limit guard: не пушим если API rate-limited ──
                _rl_remaining = self._rate_limit_until - time.monotonic()
                if _rl_remaining > 0:
                    # Не блокируем executor бессмысленными запросами
                    self._last_heartbeat = time.monotonic()
                    time.sleep(min(2.0, _rl_remaining))
                    continue

                # Не пушим background, пока executor занят ЧЕМ-ЛИБО
                # (background или user-запросом) или в очереди что-то есть
                _running = self._priority_queue.get_running()
                if _running or self._priority_queue.pending_count() > 0:
                    _now_mono = time.monotonic()
                    if _now_mono - getattr(self, '_last_skip_push_log', 0) > 30:
                        log.data("reflections", "queue",
                                 f"skip push: executor busy "
                                 f"(running={_running.action_type if _running else None}, "
                                 f"pending={self._priority_queue.pending_count()})")
                        self._last_skip_push_log = _now_mono
                    self._last_heartbeat = time.monotonic()
                    time.sleep(2)
                    continue

                _mode_priority = {
                    MODE_TASK: Priority.USER_SCHEDULED,     # P3 — задачи пользователя
                    MODE_REVIEW: Priority.USER_SCHEDULED,   # P3 — ревью задач
                    MODE_REFLECT: Priority.BACKGROUND,      # P4
                    MODE_CONTEXT_PROCESS: Priority.BACKGROUND,
                    MODE_RESEARCH: Priority.BACKGROUND,
                    MODE_LEARN: Priority.BACKGROUND,
                    MODE_DIGEST: Priority.BACKGROUND,
                    MODE_CHANNEL_SYNC: Priority.BACKGROUND,
                    MODE_DEVICE_PATTERNS: Priority.MAINTENANCE,
                    MODE_DEVICE_LEARN: Priority.BACKGROUND,
                    MODE_RECIPE_BUILDER: Priority.USER_SCHEDULED,  # P3 — явная заявка пользователя
                    MODE_KNOWLEDGE_PROCESS: Priority.BACKGROUND,
                    MODE_SELF_REVIEW: Priority.BACKGROUND,
                    MODE_STRATEGY: Priority.MAINTENANCE,
                    MODE_HOUSEKEEP: Priority.MAINTENANCE,   # P5
                    MODE_AUDIT: Priority.MAINTENANCE,
                    MODE_REBALANCE: Priority.MAINTENANCE,
                }
                prio = _mode_priority.get(mode, Priority.BACKGROUND)
                self._priority_queue.push(
                    prio, mode,
                    payload={"mode": mode},
                    channel="background",
                )
                log.data("reflections", "queue",
                         f"pushed mode={mode} priority={prio.name}")
                # НЕ вызываем tick() здесь — executor вызовет его после
                # завершения mode в _execute_background()
                self._last_heartbeat = time.monotonic()
            else:
                # ── Legacy: выполняем напрямую (fallback без executor) ──
                # Двухмодельная структура: переключаем провайдер для mode
                switched = self._activate_mode_provider(mode)
                if not switched:
                    self._active_mode_model = self._default_ollama_model
                _mode_ok = False
                try:
                    # Stage F: unified dispatch via ModeRegistry
                    if not MODE_REGISTRY.dispatch(mode, self):
                        log.warn("reflections", f"Unknown mode: {mode}")
                    else:
                        _mode_ok = True
                except Exception as e:
                    log.warn("reflections", f"Ошибка в режиме {mode}: {e}")
                    # Проверяем: была ли ошибка rate-limit (уже установленный флаг)
                    if self._rate_limit_until > time.monotonic():
                        _mode_ok = False  # Уже обработано в ollama.py
                finally:
                    # Всегда восстанавливаем дефолтный провайдер
                    if switched:
                        self._restore_default_provider()

                # ── Adaptive error backoff ──
                if _mode_ok:
                    if self._consecutive_errors > 0:
                        log.ok("reflections",
                            f"✓ Режим {mode} успешен, сброс error backoff "
                            f"(было {self._consecutive_errors} ошибок подряд)")
                    self._consecutive_errors = 0
                    self._error_backoff = 0.0
                else:
                    self._consecutive_errors += 1
                    # Exponential backoff: 10, 20, 40, 60, 60... секунд
                    self._error_backoff = min(60.0, 10.0 * (2 ** min(self._consecutive_errors - 1, 3)))
                    if self._consecutive_errors % 5 == 0 or self._consecutive_errors == 1:
                        log.warn("reflections",
                            f"⚠ {self._consecutive_errors} ошибок подряд, "
                            f"error backoff: {self._error_backoff:.0f}с")

                # Балансировщик обновляет счётчики
                self._balancer.tick(mode)

            self._last_chain_duration = time.monotonic() - chain_start
            self._last_heartbeat = time.monotonic()  # Heartbeat после выполнения/push mode

            # Периодическое сохранение лога активности пользователя
            if self._activity_monitor and self._balancer.cycle_counter % 20 == 0:
                try:
                    self._activity_monitor.save_daily_log()
                except Exception:
                    pass

            # Если прервали — пропускаем паузу (работа не завершилась)
            if self._interrupted():
                continue

            # User-задачи: без паузы — сразу следующий цикл
            if getattr(self._balancer, '_last_was_user_task', False):
                log.action("reflections", "⚡ User-задача — пауза пропущена")
                continue

            # ── Динамическая пауза: N * (1-P) / P, но не более MAX_PAUSE ──
            P = max(0.01, min(1.0, self._idle_power))
            N = self._last_chain_duration
            if P >= 1.0:
                pause = self.PAUSE_BETWEEN  # Макс мощность — минимальная пауза
            else:
                pause = max(self.PAUSE_BETWEEN, N * (1.0 - P) / P)
            pause = min(pause, self.MAX_PAUSE)  # Жёсткий потолок
            pause = self._cap_pause_by_mechanical(pause)
            if pause > 1:
                log.action("reflections",
                    f"⏸ пауза {pause:.0f}с (цепочка={N:.0f}с, P={P:.0%})")
            if self._stop_event.wait(timeout=pause):
                break

    def _watchdog_loop(self):
        """Watchdog: отдельный поток, проверяет heartbeat основного цикла.

        Если heartbeat не обновлялся дольше WATCHDOG_STALE_THRESHOLD,
        значит основной поток завис (вероятно на LLM-запросе).
        Принудительно закрывает HTTP-соединение и ставит interrupt.
        """
        log.ok("reflections", f"Watchdog запущен (порог: {self.WATCHDOG_STALE_THRESHOLD}с)")
        while self._running and not self._stop_event.is_set():
            try:
                self._watchdog_tick()
            except Exception as exc:
                log.warn("reflections", f"Watchdog tick failed: {exc}")
            self._stop_event.wait(timeout=self.WATCHDOG_CHECK_INTERVAL)
        log.ok("reflections", "Watchdog остановлен")

    def _watchdog_tick(self):
        if not self._running or self._stop_event.is_set():
            return
        if self._last_heartbeat <= 0:
            return  # Ещё не стартовал

        stale = time.monotonic() - self._last_heartbeat
        if stale <= self.WATCHDOG_STALE_THRESHOLD:
            return

        # Если executor обрабатывает user-задачу — цикл ждёт, не завис
        _running = None
        if self._priority_queue:
            _running = self._priority_queue.get_running()
        if _running and _running.channel in ("user", "satellite"):
            return
        mode = self._current_mode or "unknown"
        log.warn("reflections",
            f"🐕 Watchdog: цикл завис! heartbeat {stale:.0f}с назад "
            f"(порог {self.WATCHDOG_STALE_THRESHOLD}с), режим={mode}")

        # Принудительно закрываем HTTP-соединение
        resp = self._current_response
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
            self._current_response = None
            log.warn("reflections", "🐕 Watchdog: HTTP-соединение закрыто принудительно")

        # Принудительно убиваем зависший subprocess (shell-команда)
        try:
            tm = getattr(self, '_tools_manager', None)
            if tm:
                tt = getattr(tm, 'terminal', None)
                if tt and hasattr(tt, 'kill_current_process'):
                    tt.kill_current_process()
                    log.warn("reflections", "🐕 Watchdog: subprocess убит принудительно")
        except Exception:
            pass

        # Ставим interrupt чтобы выйти из цикла
        self._interrupt_event.set()

        # Обновляем heartbeat чтобы не спамить
        self._last_heartbeat = time.monotonic()

        # Toast: системное уведомление о watchdog-срабатывании
        try:
            from notifier import notify_user
            notify_user(
                "warn",
                "🐕 Watchdog: фоновый цикл перезапущен",
                f"Режим: {mode}, время зависания: {stale:.0f}с. HTTP-соединение закрыто.",
            )
        except Exception:
            pass

        # Сброс active-флагов
        self._active = False
        self._current_mode = None

    def _choose_mode(self) -> str:
        """Делегирует выбор режима балансировщику."""
        return self._balancer.choose()

    # == Copilot queue: see copilot_queue.py ==
