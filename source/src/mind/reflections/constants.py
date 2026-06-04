"""
Константы для системы размышлений Koan.
"""

# ─── Темы для размышлений ───

REFLECTION_TOPICS = [
    "Проанализируй текущую активность пользователя: в каких приложениях он работает,"
    " что делает? Предложи конкретную помощь.",
    "Какие ресурсы пользователя (почта, мессенджеры, соцсети, git) ты ещё НЕ исследовал? Что можно узнать?",
    "Посмотри на паттерны действий пользователя за последние дни:"
    " есть ли рутина, которую можно автоматизировать плагином?",
    "Какой конкретный ИНСТРУМЕНТ (плагин) был бы полезен пользователю прямо сейчас, исходя из его активности?",
    "Есть ли API у ресурсов пользователя, которые ты мог бы использовать? Какие данные можно получить программно?",
    "Проанализируй ошибки и сбои за последние задачи. Какие паттерны ты видишь? Как предотвратить?",
    "Какие знания ты уже накопил в knowledge_base? Есть ли связи между ними? Что можно объединить или применить?",
    "Посмотри на свои навыки (skills): какие используются часто, какие — никогда? Есть ли пробелы?",
    "Какой проект или плагин ты мог бы создать САМОСТОЯТЕЛЬНО, без запроса пользователя, чтобы быть полезнее?",
    "Посмотри на контексты и темы, которые пользователь обсуждал в чате. Какие из них требуют дальнейшей работы?",
    "Какие внешние сервисы/API можно интегрировать для расширения возможностей? Изучи тренды.",
    "Проверь здоровье системы: диск, логи, размер БД, плагины. Есть ли проблемы?",
    "Пересмотри свои прошлые инсайты. Какой из них можно ПРЯМО СЕЙЧАС превратить в конкретное действие?",
    "Какие уведомления/письма/сообщения пользователя ты мог бы обрабатывать автоматически?",
    "Подумай о том, что пользователь делает ЧАЩЕ ВСЕГО. Как сделать это быстрее/удобнее?",
]

# Категории размышлений
REFLECTION_CATEGORIES = [
    "пользователь", "ресурсы", "автоматизация", "инструменты", "интеграции",
    "ошибки", "знания", "навыки", "инициатива", "контекст",
    "api", "здоровье", "инсайты", "уведомления", "оптимизация",
]

# ─── Режимы фонового цикла ───
MODE_REFLECT         = "reflect"
MODE_TASK            = "task"
MODE_REVIEW          = "review"
MODE_HOUSEKEEP       = "housekeep"
MODE_AUDIT           = "audit"
MODE_REBALANCE       = "rebalance"
MODE_CONTEXT_PROCESS = "context_process"
MODE_LEARN           = "learn"
MODE_DIGEST          = "digest"
MODE_KNOWLEDGE_PROCESS = "knowledge_process"
MODE_SELF_REVIEW     = "self_review"
MODE_RESEARCH        = "research"
MODE_STRATEGY        = "strategy"
MODE_MONITOR          = "monitor"
MODE_CHANNEL_SYNC     = "channel_sync"
MODE_DEVICE_PATTERNS  = "device_patterns"
MODE_DEVICE_LEARN     = "device_learn"
MODE_RESOURCE_LEARN   = "resource_learn"
MODE_RESOURCE_GRAPH_TASK = "resource_graph_task"
MODE_RECIPE_BUILDER   = "recipe_builder"
MODE_GOALS_PLANNER    = "goals_planner"

# ─── Темы для самообучения из интернета ───
LEARNING_TOPICS = [
    "UX/UI дизайн: принципы проектирования удобных интерфейсов, юзабилити, современные тренды",
    "Python best practices: архитектура, паттерны проектирования, чистый код",
    "AI/LLM: новые модели, техники промптинга, агентные архитектуры, RAG, fine-tuning",
    "Автоматизация: CI/CD, скриптинг, системное администрирование, DevOps",
    "Безопасность: криптография, защита данных, безопасное программирование",
    "Базы данных: оптимизация запросов, индексирование, NoSQL, vector stores",
    "Веб-технологии: HTML/CSS/JS фреймворки, REST API, WebSocket, SSE",
    "Алгоритмы и структуры данных: графы, деревья, оптимизация, кэширование",
    "Продуктивность: GTD, управление задачами, тайм-менеджмент для разработчиков",
    "Архитектура ПО: микросервисы, plugin-системы, event-driven design",
]

# ─── Балансировщик ───
BALANCE_LIGHT    = 3

# Chain source for feed entries initiated by the scheduler/balancer
CHAIN_BALANCER = {"type": "balancer", "id": None, "title": "Балансировщик"}
# Chain source for feed entries initiated by the user
CHAIN_USER = {"type": "user", "id": None, "title": "Пользователь"}
BALANCE_MEDIUM   = 6
BALANCE_HEAVY    = 10
BALANCE_OVERLOAD = 15
HOUSEKEEP_INTERVAL = 20  # дедуп задач — раз в ~20 циклов хватает
AUDIT_INTERVAL     = 30   # каждые 30 циклов (~5 мин) — сущности не меняются каждые секунды
REBALANCE_INTERVAL = 5
DIGEST_INTERVAL    = 60  # каждые 60 циклов (~6 часов при типичном ритме)

LEARN_INTERVAL = 8  # каждые 8 циклов
KNOWLEDGE_PROCESS_INTERVAL = 12  # каждые 12 циклов (~1.2 часа)
SELF_REVIEW_INTERVAL = 120   # каждые 120 циклов (~12 часов)
DEVICE_PATTERNS_INTERVAL = 144  # каждые 144 цикла (~раз в сутки при 10-мин ритме)
DEVICE_LEARN_INTERVAL    = 3    # частое изучение устройства (stale/partial)
RESOURCE_LEARN_INTERVAL  = 4    # частый анализ runtime-paths ресурсов
STRATEGY_INTERVAL = 15  # каждые 15 циклов — чаще пересматриваем фокус

# ─── Минимальные временные интервалы (секунды) ───
# Гарантируют реальное время между запусками, даже если циклы быстрые
AUDIT_MIN_SECONDS             = 1800   # 30 минут минимум между аудитами
DIGEST_MIN_SECONDS            = 7200   # 2 часа минимум между дайджестами
SELF_REVIEW_MIN_SECONDS       = 14400  # 4 часа минимум между self-review
STRATEGY_MIN_SECONDS          = 1800   # 30 минут минимум между пересмотрами стратегии
KNOWLEDGE_PROCESS_MIN_SECONDS = 3600   # 1 час минимум между обработками знаний
RESEARCH_MIN_SECONDS          = 900    # 15 минут минимум между исследованиями
LEARN_MIN_SECONDS             = 900    # 15 минут минимум между обучениями
DEVICE_LEARN_MIN_SECONDS      = 60     # 1 минута между изучениями устройства
RESOURCE_LEARN_MIN_SECONDS    = 180    # 3 минуты между проходами resource_learn
MONITOR_MIN_SECONDS           = 300    # 5 минут минимум между проверками каналов
CHANNEL_SYNC_MIN_SECONDS      = 180    # 3 минуты минимум между синками messenger-каналов

CHANNEL_SYNC_INTERVAL = 6     # периодически, каждые 6 циклов (как cron, а не через LLM-вес —
                               # fetch/save механические, LLM только в опц. суммаризации)

# ─── Начальные веса очередей (суммарно ~ 1.0 по weighted; periodic-моды не влияют на весовой пул) ───
DEFAULT_BALANCE_WEIGHTS = {
    # ── weighted (конкурируют в weighted-pool, их сумма ~ 1.0) ──
    "reflect":            0.06,
    "task":               0.12,
    "resource_graph_task": 0.08,
    "review":             0.10,
    "context_process":    0.05,
    "research":           0.08,
    "learn":              0.06,
    "recipe_builder":     0.10,   # M4.4: пользовательские recipe_request, высокий приоритет
    # ── periodic (вес хранится для GUI/валидации, но не используется в весовом выборе) ──
    "housekeep":          0.04,
    "audit":              0.03,
    "digest":             0.03,
    "knowledge_process":  0.03,
    "self_review":        0.02,
    "strategy":           0.04,
    "channel_sync":       0.06,   # периодический, resource sync
    "device_patterns":    0.03,   # M5.4: раз в сутки
    "device_learn":       0.18,   # частое изучение устройства (stale/partial карты)
    "resource_learn":     0.08,   # on-demand анализ нестабильных resource runtime paths
}

# Очередь обработки (context_process — между review и task)
# channel_sync — периодический (cron-образный), не в weighted-pool
DEFAULT_QUEUE_ORDER = [
    "review", "context_process", "task", "resource_graph_task", "research", "reflect", "learn",
    "recipe_builder", "device_learn", "resource_learn", "housekeep", "knowledge_process", "audit",
    "strategy", "self_review", "digest", "channel_sync", "device_patterns"]
