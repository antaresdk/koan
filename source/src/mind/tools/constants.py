"""
Koan Tools — константы.

Встроенные категории инструментов (дефолт, не удаляются).
"""

# Autonomy phase 2: канонический набор kind-ов, которые принимает live
# SignalWindow, подключённый к ToolsManager. Перечислены ВСЕ источники, которые
# сейчас умеют писать в общий поток: activity_monitor, runtime-наблюдения,
# browser-зонд, host-perception модули (file_watch, inbox, calendar, wake_word,
# edge_audio, edge_camera, screen_video) и hardware_health.
LIVE_SIGNAL_KINDS: frozenset = frozenset({
    "key_event",
    "mouse_event",
    "system_event",
    "runtime_action",
    "runtime_observation",
    "url_event",
    "dom_event",
    "external_signal",
    "hardware_health_event",
    "attention_required",
})

# Dynamic entity types that have *dedicated* (non-CRUD) tools and queues.
# Auto-generated CRUD tools (e.g. tasks_add/tasks_get/tasks_list) MUST NOT
# be exposed for these — they would shadow the real specialized tools and,
# because they are skipped during registration, calling them only creates
# spam "Реализовать инструмент: tasks_get" subtasks.
SPECIALIZED_ENTITY_TYPES: frozenset = frozenset({
    "tasks", "reviews", "plugins", "projects",
    "context_queue", "research_queue",
})

BUILTIN_CATEGORIES = {
    "files": {
        "icon": "📁",
        "title": "Файловые операции",
        "description": "Чтение, создание, редактирование, удаление файлов и папок",
        "tools": [
            "read_file", "write_file", "append_file", "replace_in_file",
            "multi_replace_in_file", "insert_at_line", "list_dir", "tree",
            "delete", "mkdir", "move", "copy", "find", "file_info"
        ],
        "builtin": True
    },
    "code": {
        "icon": "💻",
        "title": "Код и анализ",
        "description": "Запуск кода, скриптов, поиск в файлах, анализ",
        "tools": [
            "run_command", "run_python", "run_script", "grep",
            "count_lines", "extract_functions", "diff"
        ],
        "builtin": True
    },
    "terminal": {
        "icon": "🖥",
        "title": "Терминал и система",
        "description": "Shell-команды, установка пакетов, системная информация",
        "tools": ["shell", "pip_install", "system_info", "which"],
        "builtin": True
    },
    "tasks": {
        "icon": "📋",
        "title": "Управление задачами",
        "description": "Стек задач: добавление, просмотр, завершение",
        "tools": ["task_add", "task_list", "task_detail", "task_done", "task_fail"],
        "builtin": True
    },
    "self": {
        "icon": "🪞",
        "title": "Самоанализ и саморазвитие",
        "description": "Диагностика, рефлексия, оценка ситуации, цели, журнал, принятие решений",
        "tools": [
            "self_test", "self_reflect", "self_assess", "self_decide",
            "self_goal_add", "self_goal_list", "self_goal_done",
            "self_insight_add", "self_insight_list", "self_journal",
            "error_stats",
        ],
        "builtin": True
    },
    "entities": {
        "icon": "🗃",
        "title": "Управление сущностями",
        "description": "Создание новых типов данных со схоанй и автогенерацией"
        " инструментов, CRUD записей, навигация, внешние менеджеры",
        "tools": [
            "entity_type_list", "entity_type_create", "entity_type_update", "entity_type_remove",
            "entity_add", "entity_update", "entity_remove",
            "entity_list", "entity_detail",
            "manager_list", "manager_create", "manager_remove", "manager_source", "manager_reload",
            "manager_reset", "manager_layers"
        ],
        "builtin": True
    },
    "people": {
        "icon": "👤",
        "title": "Люди / UGVL",
        "description": "Поиск person_profile, person-centric context, episodes и explainability по людям",
        "tools": [
            "person_search", "person_get", "person_context_for",
            "person_episodes", "person_explain",
        ],
        "builtin": True
    },
    "navigation": {
        "icon": "🧭",
        "title": "Навигация по инструментам",
        "description": "Каталог категорий и инструментов, управление пользовательскими категориями",
        "tools": [
            "tool_categories", "tools_in_category",
            "category_add", "category_remove"
        ],
        "builtin": True
    },
    "reflections": {
        "icon": "💭",
        "title": "Размышления",
        "description": "Фоновые идеи и наблюдения Koan."
        " Просмотр, поиск, редактирование, удаление, статистика, дайджест",
        "tools": [
            "reflection_list", "reflection_get", "reflection_edit",
            "reflection_delete", "reflection_search", "reflection_stats",
            "reflection_status", "reflection_toggle",
            "digest_run"
        ],
        "builtin": True
    },
    "skills": {
        "icon": "🧠",
        "title": "Скиллы (паттерны задач)",
        "description": "Динамические паттерны выполнения задач. Koan учится новым скиллам из успешного опыта",
        "tools": ["skill_list", "skill_get", "skill_stats"],
        "builtin": True
    },
    "gui": {
        "icon": "🌐",
        "title": "GUI-интерфейс",
        "description": "Уведомления и подсказки для веб-интерфейса",
        "tools": ["gui_toast", "gui_suggest"],
        "builtin": True
    },
    "os_processes": {
        "icon": "⚙",
        "title": "Процессы и приложения",
        "description": "Список процессов, детали, убить, запустить приложение",
        "tools": ["process_list", "process_detail", "process_kill", "process_start"],
        "builtin": True
    },
    "os_services": {
        "icon": "🔧",
        "title": "Сервисы ОС",
        "description": "Список сервисов, статус, старт/стоп/рестарт",
        "tools": ["service_list", "service_control"],
        "builtin": True
    },
    "os_network": {
        "icon": "🌍",
        "title": "Сеть",
        "description": "Порты, соединения, ping, DNS, HTTP-запросы",
        "tools": ["net_ports", "net_ping", "net_dns", "net_http"],
        "builtin": True
    },
    "os_windows": {
        "icon": "🪟",
        "title": "Управление окнами",
        "description": "Список окон, фокус, закрытие (Windows)",
        "tools": ["window_list", "window_focus", "window_close"],
        "builtin": True
    },
    "os_packages": {
        "icon": "📦",
        "title": "Менеджер пакетов",
        "description": "Установленные пакеты: winget, choco, pip, npm",
        "tools": ["package_list", "package_install"],
        "builtin": True
    },
    "os_env": {
        "icon": "🔑",
        "title": "Окружение и система",
        "description": "Переменные окружения, ресурсы CPU/RAM/GPU, планировщик",
        "tools": ["env_get", "env_set", "sys_resources", "scheduled_tasks"],
        "builtin": True
    },
    "clipboard_bridge": {
        "icon": "📋",
        "title": "Буфер обмена и мост",
        "description": "Чтение/запись буфера обмена, файловый мост для обмена данными с VS Code",
        "tools": [
            "clipboard_read", "clipboard_write",
            "bridge_write", "bridge_read", "bridge_list", "bridge_clipboard"],
        "builtin": True
    },
    "activity": {
        "icon": "👁",
        "title": "Мониторинг активности",
        "description": "Отслеживание действий пользователя: клавиатура, мышь, активные окна. Сводка и управление",
        "tools": ["activity_summary", "activity_status", "activity_toggle"],
        "builtin": True
    },
    "plugin_mgmt": {
        "icon": "🧩",
        "title": "Управление плагинами",
        "description": "Создание, удаление, просмотр и построчное редактирование Python-плагинов",
        "tools": ["plugin_create", "plugin_remove", "plugin_source", "plugin_new", "plugin_edit",
                  "plugin_reset", "plugin_layers",
                  "plugin_quarantine_list", "plugin_quarantine_restore"],
        "builtin": True
    },
    "credentials": {
        "icon": "🔐",
        "title": "Credential Store",
        "description": "Зашифрованное хранилище паролей, токенов, API-ключей. Безопасное сохранение и получение",
        "tools": [
            "add_email_channel",
            "credential_save", "credential_get", "credential_list",
            "credential_list_by_service", "credential_delete", "credential_update"],
        "builtin": True
    },
    "scheduler": {
        "icon": "⏰",
        "title": "Планировщик действий",
        "description": "Cron-подобные запланированные действия: создание, управление, автовыполнение по расписанию",
        "tools": ["schedule_create", "schedule_list", "schedule_toggle", "schedule_delete"],
        "builtin": True
    },
    "tool_guard": {
        "icon": "🛡",
        "title": "ToolGuard (защита)",
        "description": "Circuit breaker: статус отключённых инструментов,"
        " таймауты, сброс. Защита от зависших и крашающихся инструментов",
        "tools": ["tool_guard_status", "tool_guard_reset"],
        "builtin": True
    },
    "user_environment": {
        "icon": "🏠",
        "title": "Среда пользователя",
        "description": "Устройства, установленные программы, сетевые устройства,"
        " удалённые подключения, активное окно. Полная картина среды",
        "tools": ["active_window_get", "installed_programs", "network_devices", "user_environment"],
        "builtin": True
    },
    "vision": {
        "icon": "👁‍🗨",
        "title": "Vision / Изображения",
        "description": "ЕДИНЫЙ инструмент look с режимами (compare/glance/read/locate/save)"
        " для всех визуальных задач: скриншот ПК / телефона / браузера + распознавание.",
        "tools": ["look"],
        "builtin": True
    },    "feed": {
        "icon": "📰",
        "title": "Лента событий",
        "description": "Чтение, поиск и добавление записей в ленту активности Koan",
        "tools": ["feed_read", "feed_search", "feed_push"],
        "builtin": True
    },
    "koan_meta": {
        "icon": "🤖",
        "title": "Статус Koan",
        "description": "Мета-информация: текущая модель, токены, баланс режимов, здоровье",
        "tools": ["koan_status", "token_stats", "balance_info"],
        "builtin": True
    },
    "git": {
        "icon": "🔀",
        "title": "Git (встроенные)",
        "description": "Diff, log, ветки — расширенная работа с git без плагинов",
        "tools": ["git_diff", "git_log", "git_branch"],
        "builtin": True
    },
    "testing": {
        "icon": "🧪",
        "title": "Тестирование",
        "description": "Запуск pytest со структурированным JSON-результатом",
        "tools": ["test_run"],
        "builtin": True
    },
    "build": {
        "icon": "🏗",
        "title": "Сборка",
        "description": "Полный цикл сборки koan.exe: остановка → build.py → запуск",
        "tools": ["build"],
        "builtin": True
    },
    "projects": {
        "icon": "📂",
        "title": "Управление проектами",
        "description": "Список проектов, информация о проекте, README",
        "tools": ["project_list", "project_info"],
        "builtin": True
    },
    "world_model": {
        "icon": "🌍",
        "title": "Модель мира (autonomy)",
        "description": (
            "Высокоуровневое чтение модели мира: world_facts, episodes, "
            "inventory + reuse-сигнал и предложение curiosity-кандидатов"
        ),
        "tools": [
            "world_context_for", "world_facts_about", "episodes_for_subject",
            "inventory_lookup", "signal_window_recent",
            "world_fact_record_use", "curiosity_propose",
        ],
        "builtin": True
    },}
