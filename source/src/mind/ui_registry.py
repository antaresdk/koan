"""Central UI registry for server-driven Koan clients.

This module defines a single manifest used by thin UI renderers.
"""

from __future__ import annotations

import os
from copy import deepcopy
from datetime import datetime, timezone


_UI_MANIFEST_TEMPLATE = {
    "schema": "koan.ui.manifest.v1",
    "version": "2026.04.21",
    "app": "koan",
    "profile": "desktop",
    "language": "ru",
    "tabs": [
        {
            "id": "inbox",
            "title": "Входящие",
            "title_i18n": {"en": "Inbox", "ru": "Входящие"},
            "pane_id": "tabInbox",
            "icon": "inbox",
            "button_id": "tabBtnInbox",
            "default": True,
            "group": "communication",
            "load_action": "inboxMgr.load",
        },
        {
            "id": "channels",
            "title": "Каналы",
            "title_i18n": {"en": "Channels", "ru": "Каналы"},
            "pane_id": "tabChannels",
            "icon": "channels",
            "button_id": "tabBtnChannels",
            "group": "communication",
            "load_action": "channelsMgr.load",
        },
        {
            "id": "userrequests",
            "title": "Запросы Koan",
            "title_i18n": {"en": "User Requests", "ru": "Запросы Koan"},
            "pane_id": "tabUserRequests",
            "icon": "userrequests",
            "button_id": "tabBtnUserReq",
            "group": "communication",
            "load_action": "userReqMgr.load",
        },
        {
            "id": "persons",
            "title": "Люди",
            "title_i18n": {"en": "Persons", "ru": "Люди"},
            "pane_id": "tabPersons",
            "icon": "persons",
            "button_id": "tabBtnPersons",
            "group": "communication",
            "load_action": "personMgr.load",
        },
        {
            "id": "satellites",
            "title": "Устройства",
            "title_i18n": {"en": "Devices", "ru": "Устройства"},
            "pane_id": "tabSatellites",
            "icon": "satellites",
            "button_id": "tabBtnSatellites",
            "group": "communication",
            "load_action": "satMgr.load",
        },
        {
            "id": "settings",
            "title": "Настройки",
            "title_i18n": {"en": "Settings", "ru": "Настройки"},
            "pane_id": "tabSettings",
            "icon": "settings",
            "group": "communication",
            "load_action": "settingsMgr.load",
        },
        {
            "id": "info",
            "title": "Активность",
            "title_i18n": {"en": "Stats", "ru": "Активность"},
            "pane_id": "tabInfo",
            "icon": "info",
            "group": "communication",
            "load_action": ["updateActivity", "updateActiveStacks"],
        },
        {
            "id": "stacks",
            "title": "Стеки и автономия",
            "title_i18n": {"en": "Stacks", "ru": "Стеки и автономия"},
            "pane_id": "tabStacks",
            "icon": "stacks",
            "group": "system",
            "developer_only": True,
            "load_action": "stackMgr.load",
        },
        {
            "id": "entities",
            "title": "Сущности",
            "title_i18n": {"en": "Entities", "ru": "Сущности"},
            "pane_id": "tabEntities",
            "icon": "entities",
            "group": "system",
            "developer_only": True,
            "load_action": "entityMgr.loadTypes",
        },
        {
            "id": "resourcegraph",
            "title": "Граф ресурсов",
            "title_i18n": {"en": "Resource graph", "ru": "Граф ресурсов"},
            "pane_id": "tabResourceGraph",
            "icon": "entities",
            "button_id": "tabBtnResourceGraph",
            "group": "system",
            "developer_only": True,
            "load_action": "resourceGraphMgr.load",
        },
        {
            "id": "identitygraph",
            "title": "Граф идентичностей",
            "title_i18n": {"en": "Identity graph", "ru": "Граф идентичностей"},
            "pane_id": "tabIdentityGraph",
            "icon": "persons",
            "button_id": "tabBtnIdentityGraph",
            "group": "system",
            "developer_only": True,
            "load_action": "identityGraphMgr.load",
        },
        {
            "id": "connections",
            "title": "Соединения",
            "title_i18n": {"en": "Connections", "ru": "Соединения"},
            "pane_id": "tabConnections",
            "icon": "connections",
            "button_id": "tabBtnConnections",
            "group": "system",
            "developer_only": True,
            "load_action": "connectionMgr.load",
        },
        {
            "id": "modules",
            "title": "Модули",
            "title_i18n": {"en": "Modules", "ru": "Модули"},
            "pane_id": "tabModules",
            "icon": "modules",
            "group": "system",
            "developer_only": True,
            "load_action": ["loadToolCategories", "loadProjects"],
        },
        {
            "id": "insights",
            "title": "Инсайты",
            "title_i18n": {"en": "Insights", "ru": "Инсайты"},
            "pane_id": "tabInsights",
            "icon": "insights",
            "button_id": "tabBtnInsights",
            "group": "system",
            "developer_only": True,
            "load_action": "insightMgr.load",
        },
        {
            "id": "kernel",
            "title": "Ядро",
            "title_i18n": {"en": "Kernel", "ru": "Ядро"},
            "pane_id": "tabKernel",
            "icon": "kernel",
            "button_id": "tabBtnKernel",
            "load_action": "kernelMgr.load",
            "route": "/debug/kernel",
            "group": "system",
            "developer_only": True,
            "visible": False,
        },
    ],
    "panes": {
        "tabStacks": {
            "kind": "manager",
            "manager": "stackMgr",
            "toolbar": {
                "title": "Стеки",
                "controls_target_id": "tabStacksControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "stackMgr.load",
                    },
                    {
                        "type": "button",
                        "title": "Настроить веса",
                        "icon": "sliders",
                        "class": "btn icon-btn",
                        "action": "stackMgr.showWeights",
                    },
                ],
            },
        },
        "tabUserRequests": {
            "kind": "manager",
            "manager": "userReqMgr",
            "toolbar": {
                "title": "Запросы к пользователю",
                "controls_target_id": "tabUserRequestsControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "userReqMgr.load",
                    }
                ],
            },
        },
        "tabInbox": {
            "kind": "manager",
            "manager": "inboxMgr",
            "toolbar": {
                "title": "Входящие",
                "title_i18n": {"en": "Inbox", "ru": "Входящие"},
                "controls_target_id": "tabInboxControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "inboxMgr.load",
                    }
                ],
            },
        },
        "tabKernel": {
            "kind": "manager",
            "manager": "kernelMgr",
            "toolbar": {
                "title": "Kernel capabilities",
                "controls_target_id": "tabKernelControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить approvals",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "kernelMgr.loadApprovals",
                    }
                ],
            },
        },
        "tabEntities": {
            "kind": "manager",
            "manager": "entityMgr",
            "header_toolbar": {
                "controls_target_id": "tabEntityHeaderControls",
                "controls": [
                    {
                        "type": "dynamic_select",
                        "id": "entityTypeSelect",
                        "placeholder": "— Тип сущности —",
                        "on_change_action": "entityMgr.selectType",
                    },
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "entityMgr.loadTypes",
                    },
                ],
            },
            "toolbar": {
                "controls_target_id": "tabEntitiesControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Создать",
                        "icon": "plus",
                        "class": "btn primary icon-btn",
                        "action": "entityMgr.showCreate",
                    },
                    {
                        "type": "input",
                        "id": "entitySearchInput",
                        "input_type": "text",
                        "placeholder": "Поиск...",
                        "class": "entity-search",
                        "on_input_action": "entityMgr.onSearchInput",
                    },
                    {
                        "type": "sort_group",
                        "class": "entity-sort-group",
                        "button_class": "entity-sort-btn",
                        "action": "entityMgr.setSort",
                        "buttons": [
                            {
                                "field": "id",
                                "title": "По ID",
                                "label": "#",
                                "active": True,
                                "order": "desc",
                            },
                            {
                                "field": "title",
                                "title": "По названию",
                                "label": "Az",
                            },
                            {
                                "field": "created_at",
                                "title": "По дате",
                                "label": "📅",
                            },
                            {
                                "field": "data.category",
                                "title": "По категории",
                                "label": "◉",
                            },
                        ],
                    },
                ],
            },
        },
        "tabPersons": {
            "kind": "manager",
            "manager": "personMgr",
            "toolbar": {
                "title": "Люди",
                "title_i18n": {"en": "Persons", "ru": "Люди"},
                "controls_target_id": "tabPersonsControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "personMgr.load",
                    }
                ],
            },
        },
        "tabInsights": {
            "kind": "manager",
            "manager": "insightMgr",
            "toolbar": {
                "title": "Инсайты и уроки",
                "controls_target_id": "tabInsightsControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "insightMgr.load",
                    },
                ],
            },
        },
        "tabModules": {
            "kind": "composite",
            "sections": [
                {"id": "tools", "target_id": "tabModulesSectionTools", "visible": True},
                {"id": "projects", "target_id": "tabModulesSectionProjects", "visible": True},
            ],
            "section_titles": {
                "tabModulesTitleTools": "Инструменты",
                "tabModulesTitleProjects": "Проекты",
            },
        },
        "tabSettings": {
            "kind": "manager",
            "manager": "settingsMgr",
            "toolbar": {
                "title": "Модели и провайдеры",
                "controls_target_id": "tabSettingsControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "settingsMgr.load",
                    }
                ],
            },
        },
        "tabChannels": {
            "kind": "manager",
            "manager": "channelsMgr",
            "toolbar": {
                "title": "Каналы",
                "controls_target_id": "tabChannelsControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Добавить канал",
                        "title_i18n": {"en": "Add channel", "ru": "Добавить канал"},
                        "icon": "plus",
                        "class": "btn icon-btn",
                        "action": "channelsMgr.openAddChannelWizard",
                    },
                    {
                        "type": "button",
                        "title": "Обновить",
                        "title_i18n": {"en": "Refresh", "ru": "Обновить"},
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "channelsMgr.load",
                    }
                ],
            },
            "filter": {
                "target_id": "channelCategoryFilter",
                "default": "",
                "on_change_action": "channelsMgr.load",
                "options": [
                    {"value": "", "label": "все"},
                    {"value": "koan", "label": "🧠 Коан"},
                    {"value": "people", "label": "👥 Люди"},
                    {"value": "resources", "label": "📰 Ресурсы"},
                    {"value": "services", "label": "🔧 Сервисы"},
                    {"value": "koans", "label": "🤝 Коаны"},
                ],
            },
        },
        "tabConnections": {
            "kind": "manager",
            "manager": "connectionMgr",
            "toolbar": {
                "title": "Соединения",
                "title_i18n": {"en": "Connections", "ru": "Соединения"},
                "controls_target_id": "tabConnectionsControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Refresh",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "connectionMgr.load",
                    }
                ],
            },
        },
        "tabResourceGraph": {
            "kind": "manager",
            "manager": "resourceGraphMgr",
            "toolbar": {
                "title": "Граф ресурсов",
                "title_i18n": {"en": "Resource graph", "ru": "Граф ресурсов"},
                "controls_target_id": "tabResourceGraphControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Refresh",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "resourceGraphMgr.load",
                    }
                ],
            },
            "workbench_copy": {
                "search": {"title_i18n": {"en": "Search graph", "ru": "Поиск в графе"}},
                "filters": {"title_i18n": {"en": "Filters", "ru": "Фильтры"}},
                "fit": {"title_i18n": {"en": "Fit", "ru": "Вписать"}},
                "reset": {"title_i18n": {"en": "Reset", "ru": "Сброс"}},
                "refresh": {"title_i18n": {"en": "Refresh", "ru": "Обновить"}},
                "expand": {"title_i18n": {"en": "Expand node", "ru": "Развернуть узел"}},
                "close": {"title_i18n": {"en": "Close", "ru": "Закрыть"}},
                "tech": {"title_i18n": {"en": "Technical details", "ru": "Технические детали"}},
                "no_shots": {"title_i18n": {"en": "No screenshots", "ru": "Нет скриншотов"}},
                "no_transitions": {"title_i18n": {"en": "No transitions", "ru": "Нет переходов"}},
                "stale": {"title_i18n": {"en": "Data may be stale — refresh", "ru": "Данные устарели — обновите"}},
                "empty_graph": {"title_i18n": {"en": "No graph data", "ru": "Нет данных графа"}},
                "devices": {"title_i18n": {"en": "Devices", "ru": "Устройства"}},
                "apps": {"title_i18n": {"en": "Apps", "ru": "Приложения"}},
                "surfaces": {"title_i18n": {"en": "Surfaces", "ru": "Поверхности"}},
                "transitions": {"title_i18n": {"en": "Transitions", "ru": "Переходы"}},
                "screenshots": {"title_i18n": {"en": "Screenshots", "ru": "Скриншоты"}},
            },
        },
        "tabIdentityGraph": {
            "kind": "manager",
            "manager": "identityGraphMgr",
            "toolbar": {
                "title": "Граф идентичностей",
                "title_i18n": {"en": "Identity graph", "ru": "Граф идентичностей"},
                "controls_target_id": "tabIdentityGraphControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Refresh",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "identityGraphMgr.load",
                    }
                ],
            },
        },
        "tabSatellites": {
            "kind": "manager",
            "manager": "satMgr",
            "toolbar": {
                "title": "Устройства",
                "controls_target_id": "tabSatellitesControls",
                "controls": [
                    {
                        "type": "button",
                        "title": "Обновить",
                        "icon": "refresh",
                        "class": "btn icon-btn",
                        "action": "satMgr.load",
                    },
                    {
                        "type": "button",
                        "title": "Подключить устройство",
                        "icon": "plus",
                        "class": "btn icon-btn",
                        "action": "satMgr.showPairModal",
                    },
                ],
            },
        },
        "tabInfo": {
            "kind": "stats",
            "sections": [
                {"id": "activity", "target_id": "tabInfoSectionActivity", "visible": True},
                {"id": "active_stacks", "target_id": "tabInfoSectionActiveStacks", "visible": True},
                {"id": "status", "target_id": "tabInfoSectionStatus", "visible": True},
                {"id": "tokens", "target_id": "tabInfoSectionTokens", "visible": True},
                {"id": "reflections", "target_id": "tabInfoSectionReflections", "visible": True},
                {"id": "tasks", "target_id": "tabInfoSectionTasks", "visible": True},
            ],
            "section_titles": {
                "tabInfoTitleActiveStacks": "Активные стеки",
                "tabInfoTitleStatus": "Статус",
                "tabInfoTitleTokens": "Токены",
                "tabInfoTitleReflections": "Размышления",
                "tabInfoTitleTasks": "Задачи",
            },
        },
    },
    "developer_tools": {
        "flag": "show_developer_tools",
        "enabled": False,
        "settings_label": "Расширенный режим (вкладки для разработчика)",
        "settings_label_i18n": {
            "en": "Show developer tools",
            "ru": "Расширенный режим (вкладки для разработчика)",
        },
        "settings_hint_i18n": {
            "en": "Shows Stacks, Entities, Resource graph, Modules, Connections, and Kernel tabs.",
            "ru": "Показывает вкладки: Стеки, Сущности, Граф ресурсов, Модули, Соединения и Ядро.",
        },
        "routes": [
            {
                "path": "/debug/kernel",
                "tab_id": "kernel",
                "pane_id": "tabKernel",
            }
        ],
    },
    "chrome": {
        "mobile_menu_button": {
            "target_id": "mobileMenuBtn",
            "class": "mobile-menu-btn",
            "title": "Открыть меню",
            "icon": "menu",
            "expanded_title": "Скрыть меню",
            "collapsed_title": "Открыть меню",
            "expanded_icon": "close",
            "collapsed_icon": "menu",
            "action": "toggleMobileSidebar",
        },
        "sidebar_toggle": {
            "target_id": "sidebarToggle",
            "class": "sidebar-toggle",
            "title": "Показать или скрыть боковую панель",
            "icon": "chevron_left",
            "expanded_icon": "chevron_left",
            "collapsed_icon": "chevron_right",
            "action": "toggleSidebar",
        },
        "sidebar_overlay": {
            "target_id": "sidebarOverlay",
            "class": "sidebar-overlay",
            "expanded_class": "sidebar-overlay visible",
            "collapsed_class": "sidebar-overlay",
            "action": "toggleMobileSidebar",
        },
        "status_indicator": {
            "target_id": "headerStatusHost",
            "id": "statusDot",
            "class": "status-indicator",
            "title": "Сознание активно",
            "label_id": "statusLabel",
            "label_class": "status-label",
            "label": "online",
            "dot_class": "status-dot-inner",
        },
        "toasts": {
            "target_id": "toasts",
            "default_level": "info",
            "close_icon": "✕",
            "timeout_ms": 6000,
            "icons": {
                "info": "ℹ️",
                "success": "✅",
                "warning": "⚠️",
                "error": "❌",
            },
        },
        "dialogs": {
            "confirm_title": "Подтвердите действие",
            "notice_title": "Сообщение",
            "confirm_label": "Продолжить",
            "cancel_label": "Отмена",
            "close_label": "Закрыть",
        },
        "scroll_to_bottom": {
            "controls_target_id": "chatOverlayControls",
            "controls": [
                {
                    "type": "button",
                    "id": "scrollToBottom",
                    "label": "Автоскролл",
                    "icon": "scroll_down",
                    "class": "scroll-to-bottom",
                    "action": "scrollToBottomClick",
                }
            ],
        },
        "feed_selection": {
            "label_target_id": "feedSelectionLabel",
            "label": "Выбрано:",
            "controls_target_id": "feedSelectionControls",
            "controls": [
                {
                    "type": "button",
                    "label": "✕ Сбросить",
                    "class": "btn",
                    "action": "clearFeedSelection",
                }
            ],
        },
        "composer": {
            "controls_target_id": "chatInputControls",
            "controls": [
                {
                    "type": "button",
                    "label": "Вставить",
                    "class": "paste-ctx-btn",
                    "title": "Вставить контекст из буфера обмена",
                    "action": "pasteFromClipboard",
                }
            ],
            "paste_popover": {
                "hint_target_id": "pastePopoverHint",
                "hint": "Вставьте текст или изображение (Ctrl+V)",
                "input_target_id": "pasteArea",
                "input_placeholder": "Ctrl+V здесь...",
                "empty_warning": "Вставьте текст через Ctrl+V",
                "cancel_button": {
                    "target_id": "pastePopoverCancelBtn",
                    "class": "paste-popover-btn",
                    "label": "Отмена",
                    "action": "closePastePopover",
                },
                "confirm_button": {
                    "target_id": "pastePopoverConfirmBtn",
                    "class": "paste-confirm",
                    "label": "Добавить контекст",
                    "action": "confirmPasteContext",
                },
            },
            "context_attachments": {
                "remove_title": "Убрать",
                "remove_icon": "✕",
                "image_icon": "🖼",
                "image_label": "Изображение",
                "image_content": "[Изображение]",
                "feed_icon": "💬",
                "feed_label": "Контекст",
                "text_icon": "📋",
                "text_label": "Текст",
                "selected_feed_count_suffix": "объект(ов)",
            },
            "input_target_id": "input",
            "input_placeholder": "Напишите сообщение...",
            "input_placeholder_i18n": {"en": "Write a message...", "ru": "Напишите сообщение..."},
            "send_button": {
                "target_id": "sendBtn",
                "class": "send-btn",
                "icon": "send",
                "title": "Отправить сообщение",
                "action": "send",
            },
            "send_button_processing_label": "⏹",
            "send_button_processing_title": "Остановить генерацию",
            "hint_target_id": "inputHint",
            "hint": "Enter — отправить · Shift+Enter — перенос",
        },
    },
    "components": [
        {
            "slot": "main_chat",
            "type": "chat_stream",
            "endpoint": "/api/chat",
            "events": "/api/events",
        },
        {
            "slot": "feed_panel",
            "type": "feed_stream",
            "endpoint": "/api/feed",
        },
        {
            "slot": "feed_enums",
            "type": "enum_catalog",
            "types": {
                "default": {"icon": "📌", "label": "Событие"},
                "user_message": {"icon": "👤", "label": "Вы"},
                "koan_response": {"icon": "🧠", "label": "Koan"},
                "reflection": {"icon": "💭", "label": "Размышление"},
                "reflection_live": {"icon": "💭", "label": "Размышляет..."},
                "task_started": {"icon": "📋", "label": "Задача"},
                "task_done": {"icon": "✅", "label": "Выполнено"},
                "task_failed": {"icon": "❌", "label": "Ошибка"},
                "task_aborted": {"icon": "🚫", "label": "Прервана"},
                "task_reviewing": {"icon": "🔍", "label": "На ревью"},
                "task_paused": {"icon": "⏸️", "label": "Ожидание"},
                "task_created": {"icon": "📋", "label": "Новая задача"},
                "plan_review": {"icon": "📋", "label": "Ревью плана"},
                "task_discovery_done": {"icon": "🔭", "label": "Разведка"},
                "plan_generated": {"icon": "🗺️", "label": "План"},
                "skill_learned": {"icon": "🧠", "label": "Новый скилл"},
                "review_created": {"icon": "🔍", "label": "Ревью"},
                "review_done": {"icon": "🔍", "label": "Ревью"},
                "review_live": {"icon": "🔍", "label": "Ревью..."},
                "user_request": {"icon": "❓", "label": "Вопрос"},
                "system": {"icon": "⚙️", "label": "Система"},
                "housekeep": {"icon": "🧹", "label": "Уборка"},
                "housekeep_live": {"icon": "🧹", "label": "Уборка..."},
                "audit_done": {"icon": "🔍", "label": "Аудит"},
                "audit_live": {"icon": "🔍", "label": "Аудит..."},
                "rebalance_live": {"icon": "⚖️", "label": "Ребаланс..."},
                "rebalance_done": {"icon": "⚖️", "label": "Ребаланс"},
                "context_process_live": {"icon": "📝", "label": "Контексты..."},
                "context_process_done": {"icon": "📝", "label": "Контексты"},
                "insight_saved": {"icon": "💡", "label": "Инсайт"},
                "user_task_created": {"icon": "📋", "label": "Задача (user)"},
                "user_answer": {"icon": "💬", "label": "Ответ"},
                "task_deleted": {"icon": "🗑️", "label": "Удалено"},
                "reflection_approved": {"icon": "✅", "label": "Одобрено"},
                "reflection_rejected": {"icon": "❌", "label": "Отклонено"},
                "learn_start": {"icon": "📚", "label": "Обучение..."},
                "learn_done": {"icon": "📚", "label": "Обучение"},
                "learn_live": {"icon": "📚", "label": "Обучение..."},
                "learn_fail": {"icon": "📚", "label": "Ошибка обучения"},
                "digest_live": {"icon": "📋", "label": "Дайджест..."},
                "digest_done": {"icon": "📋", "label": "Дайджест"},
                "research_started": {"icon": "🧭", "label": "Исследование..."},
                "strategy_started": {"icon": "🧠", "label": "Стратегия..."},
                "resource_check": {"icon": "🌐", "label": "Проверка"},
                "resource_connect": {"icon": "🔓", "label": "Подключение"},
                "resource_login_step": {"icon": "🤖", "label": "Вход"},
                "resource_login_failed": {"icon": "❌", "label": "Ошибка входа"},
                "resource_login_notify": {"icon": "🔔", "label": "Уведомление"},
                "self_review_live": {"icon": "🔎", "label": "Самообзор..."},
                "self_review_done": {"icon": "🔎", "label": "Самообзор"},
                "strategy_live": {"icon": "🎯", "label": "Стратегия..."},
                "monitor_live": {"icon": "📡", "label": "Мониторинг..."},
                "command_result": {"icon": "📋", "label": "Результат"},
                "channel_message": {"icon": "💬", "label": "Сообщение"},
                "screenshot": {"icon": "📸", "label": "Скриншот"},
            },
            "sources": {
                "mcp": {"label": "🔌 MCP"},
                "api": {"label": "⚡ API"},
                "mobile": {"label": "📱 Mobile"},
                "telegram": {"label": "✈️ Telegram"},
                "webhook": {"label": "🔗 Webhook"},
            },
            "contexts": {
                "feed": {"icon": "↩"},
                "task": {"icon": "📋"},
                "reflection": {"icon": "💭"},
                "review": {"icon": "🔍"},
                "resource": {"icon": "🌐"},
                "file": {"icon": "📄"},
                "url": {"icon": "🔗"},
                "skill": {"icon": "🧠"},
                "text": {"icon": "📝"},
                "image": {"icon": "🖼️"},
                "entity": {"icon": "📦"},
                "screenshot": {"icon": "📸"},
                "request": {"icon": "❓"},
            },
        },
        {
            "slot": "ask_user_ui",
            "type": "inline_prompt",
            "question_prefix": "❓",
            "input_placeholder": "Введите ответ...",
            "submit_label": "➤",
            "answered_prefix": "✓",
            "empty_response": "(пусто)",
        },
        {
            "slot": "entity_ui_enums",
            "type": "enum_catalog",
            "statuses": {
                "pending": {"icon": "⏳", "label": "Ожидают", "code_label": "pending", "order": 1},
                "in_progress": {"icon": "🔄", "label": "В работе", "code_label": "in_progress", "order": 0},
                "paused": {"icon": "⏸", "label": "Пауза", "code_label": "paused", "order": 2},
                "reviewing": {"icon": "🔍", "label": "На ревью", "code_label": "reviewing", "order": 3},
                "done": {"icon": "✅", "label": "Готовы", "code_label": "done", "order": 4},
                "failed": {"icon": "❌", "label": "Ошибка", "code_label": "failed", "order": 5},
                "creating": {"icon": "🔨", "label": "creating", "code_label": "creating", "order": 6},
                "orphan": {"icon": "👻", "label": "orphan", "code_label": "orphan", "order": 7},
            },
            "priorities": {
                "high": {"select_label": "🔴 high", "badge_label": "🔴 высокий", "code_label": "high", "order": 0},
                "normal": {"select_label": "normal", "badge_label": "", "code_label": "normal", "order": 1},
                "low": {"select_label": "🔵 low", "badge_label": "🔵 низкий", "code_label": "low", "order": 2},
            },
            "balance_levels": {
                "light": {"label": "норма"},
                "medium": {"label": "средне"},
                "heavy": {"label": "много"},
                "overload": {"label": "перегрузка"},
            },
            "stack_item_filter_statuses": ["pending", "in_progress", "done", "failed", "paused"],
            "stack_item_edit_statuses": ["pending", "in_progress", "paused", "done", "failed"],
            "task_filter_statuses": ["pending", "in_progress", "done", "failed"],
            "task_edit_statuses": ["pending", "done", "failed"],
            "pair_states": {
                "paired": {"label": "paired", "badge_class": "done"},
                "unpaired": {"label": "unpaired", "badge_class": "pending"},
            },
            "project_statuses": {
                "done": {"icon": "✅", "label": "done"},
                "failed": {"icon": "❌", "label": "failed"},
                "creating": {"icon": "🔨", "label": "creating"},
                "orphan": {"icon": "👻", "label": "orphan"},
            },
            "action_labels": {
                "edit_title": "Редактировать",
                "delete_title": "Удалить",
                "confirm_delete_title": "Нажмите ещё раз",
                "confirm_delete_detail_title": "Нажмите ещё раз для удаления",
                "clear_done": "Clear",
            },
            "action_icons": {
                "edit": "✏",
                "delete": "✕",
            },
            "messages": {
                "no_items": "Нет элементов",
                "no_tasks": "Нет задач",
                "no_completed": "Нет завершённых",
                "no_completed_tasks": "Нет завершённых задач",
                "no_projects": "Нет проектов",
            },
        },
        {
            "slot": "background_activity_ui",
            "type": "activity_shell",
            "badge_label": "Работа",
            "default_mode_icon": "🔧",
            "tool_icon": "🔧",
            "tool_running_icon": "⟳",
            "tool_success_icon": "✓",
            "tool_error_icon": "✗",
            "action_arrow_icon": "▸",
            "step_prefix": "🔄 ШАГ",
            "idle_label": "Ожидание",
            "success_icon": "✅",
            "success_fallback": "Завершено",
            "error_icon": "❌",
            "error_fallback": "Ошибка",
            "event_defaults": {
                "reflection_start": "Размышление...",
                "task_start": "Фоновая задача",
                "task_paused": "Ожидание ответа пользователя",
                "task_discovery": "Разведка",
                "task_discovery_icon": "🔍",
                "housekeep_start": "Наведение порядка",
                "context_process_start": "Обработка контекстов",
                "research_start": "Исследование ресурсов",
                "strategy_start": "Пересборка стратегии",
                "rebalance_start": "Ребаланс очередей",
                "learn_start": "📚 Обучение...",
                "digest_start": "📋 Дайджест...",
            },
        },
        {
            "slot": "user_request_ui",
            "type": "request_panel",
            "tab_badge_icon": "❓",
            "source_types": {
                "review": {"icon": "🔍", "label": "Ревью"},
                "reflection": {"icon": "💭", "label": "Размышление"},
                "person_conflict": {"icon": "⚖️", "label": "Конфликт person"},
                "task": {"icon": "📋", "label": "Задача"},
                "default": {"icon": "📋", "label": "Задача"},
            },
            "meta": {
                "created_icon": "📅",
            },
            "statuses": {
                "pending": {"badge_class": "pending", "card_class": "ureq-pending", "label": "ожидает"},
                "answered": {"badge_class": "answered", "card_class": "ureq-answered", "label": "отвечен"},
            },
            "labels": {
                "question_from_koan": "❓ Вопрос от Koan:",
                "context": "📋 Контекст:",
                "response": "✅ Ваш ответ:",
                "response_input": "✏️ Ваш ответ:",
                "candidates": "👥 Кандидаты:",
                "conflicting_identifiers": "🪪 Конфликтующие identifiers:",
                "conflicting_episodes": "🎞 Episodes:",
            },
            "actions": {
                "skip": "⏭ Пропустить",
                "send": "📨 Отправить",
            },
            "decision_labels": {
                "same": "Это один человек",
                "different": "Это разные",
                "unknown": "Пометь как неизвестно",
            },
            "messages": {
                "empty_state": "Нет запросов к пользователю",
                "input_placeholder": "Напишите ответ для Koan...",
                "empty_response_warning": "Введите ответ",
                "answer_sent": "Ответ отправлен",
                "answer_sent_resumed": "Ответ отправлен, задача возобновлена",
                "error_fallback": "Ошибка",
                "skip_response_value": "[пропущено пользователем]",
                "no_conflicting_identifiers": "Нет identifiers",
                "no_conflicting_episodes": "Нет episode refs",
                "no_conflict_candidate": "Нет person refs",
            },
        },
        {
            "slot": "info_stats_ui",
            "type": "stats_panel",
            "status_items": [
                {"label": "Модель", "value_id": "statModel"},
                {"label": "Сервер", "value_id": "statServer", "value_class": "ok"},
                {"label": "Инструменты", "value_id": "statTools"},
                {"label": "Категории", "value_id": "statCats"},
                {"label": "Плагины", "value_id": "statPlugins"},
                {"label": "Размышления", "value_id": "statReflect"},
            ],
            "token_items": [
                {"label": "Вызовов LLM", "value_id": "tokCalls"},
                {"label": "Токены (оценка)", "value_id": "tokEst"},
                {"label": "Токены (провайдер)", "value_id": "tokRep"},
                {"label": "Стоимость $", "value_id": "tokCost"},
                {"label": "За час", "value_id": "tokHour"},
            ],
            "placeholder": "—",
        },
        {
            "slot": "feed_display_ui",
            "type": "feed_display",
            "details": {
                "open_title": "Открыть подробности",
                "open_label": "Подробнее →",
            },
            "rag_badges": {
                "indexed": {"label": "🧠 RAG ✓", "title": "Проиндексировано в RAG"},
                "skipped": {"label": "🧠 —", "title": "Не индексируется"},
            },
            "collapse": {
                "expand_label": "Показать полностью",
                "collapse_label": "Свернуть",
                "line_count_suffix": "строк",
                "fields_label": "Данные",
                "fields_suffix": "полей",
            },
            "step_cards": {
                "vision_prefix": "Шаг",
                "vision_label": "👁 Vision LLM",
                "agent_response_label": "ответ агента",
                "tool_icon": "🔧",
                "text_icon": "💬",
                "vision_wait_icon": "⏳",
                "vision_success_icon": "✅",
                "tool_running_icon": "⟳",
                "tool_success_icon": "✓",
                "tool_error_icon": "✗",
                "action_arrow_icon": "▸",
            },
            "origin_refs": {
                "default": {"icon": "📎"},
                "reflection": {"icon": "💭", "label_prefix": "Размышление #"},
                "task": {"icon": "📋", "label_prefix": "Задача #"},
                "review": {"icon": "🔍", "label_prefix": "Ревью #"},
                "request": {"icon": "❓", "label_prefix": "Запрос #"},
                "balancer": {"icon": "⚖", "label": "Балансировщик"},
                "user": {"icon": "👤", "label": "Пользователь"},
            },
            "llm_context": {
                "length_units": {"short": " сим.", "compact": "к сим."},
                "seconds_suffix": "с",
                "tokens_suffix": " tok",
                "rag_chunks_suffix": " фрагм.",
                "icons": {
                    "answer": "📝",
                    "steps": "🔧",
                    "model": "🤖",
                    "duration": "⏱",
                    "mode": "🎯",
                    "system": "⚙️",
                    "tools": "🔨",
                    "resources": "📁",
                    "rag": "🧠",
                    "context": "📊",
                    "examples": "📚",
                    "total": "📦",
                    "ctx_window": "🪟",
                    "budget": "💰",
                    "prompt": "💬",
                    "system_chars": "⚙️",
                    "tokens": "🔢",
                },
                "labels": {
                    "answer": "ответ",
                    "steps": "шагов",
                    "model": "модель",
                    "duration": "время",
                    "mode": "режим",
                    "system": "system",
                    "tools": "tools",
                    "resources": "ресурсы",
                    "rag": "RAG",
                    "context": "контекст",
                    "examples": "примеры",
                    "total": "всего",
                    "ctx_window": "ctx",
                    "budget": "бюджет",
                    "prompt": "промпт",
                    "system_chars": "системный",
                    "tokens": "токенов",
                },
                "full_prompt_header": "⚙️ Полный контекст LLM",
                "expand_hint": "▼ промпт",
            },
            "topic_search": {
                "loading_prefix": "🔍 Поиск:",
                "error_prefix": "Ошибка:",
                "network_error": "Ошибка сети",
                "close_label": "✕ Закрыть",
                "clear_label": "✕ Сбросить",
                "result_forms": ["", "а", "ов"],
                "sections": {
                    "feed": "📰 Лента",
                    "entities_prefix": "📦",
                    "plugins": "🔌 Плагины",
                },
                "icons": {
                    "entity": "📄",
                    "plugin": "🔌",
                },
                "empty_state": "Ничего не найдено",
                "filter_label": "🏷 Поиск:",
            },
            "context_panel": {
                "screenshot_load_error": "Не удалось загрузить",
                "domain_label": "Домен:",
                "type_label": "Тип:",
                "close_icon": "✕",
                "open_screenshot_title": "Открыть скриншот",
            },
            "markdown": {
                "copy_label": "copy",
                "copied_label": "✓",
            },
            "composer": {
                "stop_generation_title": "Остановить генерацию",
            },
            "streaming": {
                "processing_label": "обрабатывает…",
                "stopped_markdown": "⏹ *Остановлено*",
                "error_prefix": "⚠ Ошибка:",
            },
        },
        {
            "slot": "settings_ui",
            "type": "settings_panel",
            "loading": {
                "panel": "Загрузка...",
            },
            "errors": {
                "load": "Ошибка загрузки настроек",
                "generic": "Ошибка",
                "generic_prefix": "Ошибка: {message}",
                "switch_model": "Ошибка переключения",
                "connect_cloud": "Не удалось подключиться",
                "fetch_models": "Не удалось получить модели",
                "reindex_prefix": "Ошибка переиндексации: {message}",
            },
            "common": {
                "cancel": "Отмена",
                "refresh_title": "Обновить",
                "add_model_title": "Добавить модель",
                "delete_title": "Удалить",
                "edit_pool_title": "Редактировать пул",
                "delete_pool_title": "Удалить пул",
                "remove_title": "Убрать",
                "check": "Проверить",
                "check_loading": "Проверка...",
                "add_selected": "Добавить выбранные",
                "update_list": "Обновить список",
                "update_list_loading": "Обновление...",
                "load_all": "Загрузить все",
                "load_all_loading": "...",
                "save": "Сохранить",
                "create": "Создать",
                "search_placeholder": "Поиск модели...",
                "select_all_visible": "✓ Все",
                "clear_all_visible": "✕",
                "select_all_title": "Выбрать все видимые",
                "clear_all_title": "Снять все",
                "no_results": "Ничего не найдено",
                "all_models_added": "Все модели уже добавлены",
                "empty_queue": "Очередь пуста",
                "empty_pool_selection": "Выберите минимум 2 модели из списка",
                "free_badge": "FREE",
                "new_badge": "NEW",
                "default_label": "дефолт",
                "default_model_label": "default",
                "seconds_short": "s",
                "control_icons": {
                    "section_expand": "▾",
                },
                "button_icons": {
                    "refresh": "refresh",
                    "add_model": "plus",
                },
                "action_icons": {
                    "edit": "✎",
                    "delete": "✕",
                },
            },
            "sections": {
                "providers": "Провайдеры",
                "advanced_bundle": "Расширенные настройки",
                "main_model": "🤖 Основная модель (по умолчанию)",
                "main_model_hint": "Модель по умолчанию для режимов без индивидуальной настройки."
                " Чат и каждый фоновый режим можно настроить отдельно ниже.",
                "groups": "🧩 Группы действий",
                "groups_hint": "Групповая модель применяется ко всем режимам группы, у которых нет"
                " индивидуальной настройки."
                " Пустое значение — использовать глобальный дефолт.",
                "group_consciousness": "🧠 Сознание (чат)",
                "group_subconscious": "🌙 Подсознание (фоновые режимы)",
                "mode_models": "Модели по режимам",
                "mode_lock": "Заблокировать (авто-изменения запрещены)",
                "developer_tools": "Расширенный режим (вкладки для разработчика)",
                "pools": "🔄 Пулы моделей",
                "pools_hint": "Пул — группа моделей, используемых по кругу (round-robin)."
                " Если одна модель тормозит, следующее действие использует другую.",
                "copilot": "🤖 Copilot Routing",
                "copilot_hint": "Включённые режимы ставятся в очередь для Copilot (VS Code MCP)"
                " вместо выполнения собственной LLM."
                "<br>Copilot забирает задания через <code>koan_copilot_queue</code>.",
                "vector": "🧠 Vector Store (Embedding)",
                "vector_hint": "Embedding используется для семантического поиска (RAG)."
                " Работает независимо от основного LLM-провайдера.",
                "vector_install_hint": "Для установки модели: <code>ollama pull nomic-embed-text</code>",
                "vector_disabled_hint": "Семантический поиск отключён. Текстовый поиск (FTS5) продолжает работать.",
            },
            "providers": {
                "local_name": "Ollama (локальный)",
                "unavailable": "недоступен",
                "not_connected": "не подключён",
                "connect_button": "Подключить",
                "connect_openrouter": "☁ Подключить OpenRouter",
                "cloud_quick_hint": "Облачные модели (OpenRouter и др.) добавляются через API-ключ; после сохранения появятся в списке выше.",
                "models_count": "{count} моделей",
                "add_provider_button": "+ Добавить провайдер",
                "modal_title": "Добавить провайдер",
                "provider_label": "Провайдер",
                "api_key_label": "API Key",
                "api_key_placeholder": "sk-...",
                "key_hint": "Ключ будет сохранён в профиле модели",
                "available_models_label": "Доступные модели",
                "add_cloud_model_title": "Добавить модель — {cloud}",
                "select_one_warning": "Выберите хотя бы одну модель",
                "icon_map": {
                    "ollama": "🟢",
                    "cloud": "☁",
                },
            },
            "models": {
                "default_option": "{model} (по умолч.)",
                "copilot_option": "🤖 Copilot (VS Code)",
                "pool_option": "🔄 Пул: {name} ({count} мод.)",
                "local_option": "🟢 {name} {size}",
                "local_embed_option": "{name} ({size}, локальная)",
                "embed_nomic": "nomic-embed-text (137M, рекомендуется)",
                "embed_mxbai": "mxbai-embed-large (334M)",
                "embed_minilm": "all-minilm (23M, быстрая)",
                "embed_snowflake": "snowflake-arctic-embed (335M)",
                "embed_bge": "bge-m3 (567M, multilingual)",
            },
            "inheritance": {
                "group_names": {
                    "consciousness": "сознания",
                    "subconscious": "подсознания",
                },
                "from_group_title": "Наследуется от группы {group}: {model}",
                "from_group_chip": "← {group}",
                "from_default_title": "Глобальный дефолт: {model}",
                "from_default_chip": "← дефолт",
            },
            "pools": {
                "card_icon": "🔄",
                "meta": "{count} мод. · {timeout}s · idx {index}",
                "assigned_prefix": "→",
                "checking": "Проверяю модели в пулах...",
                "replaced": "Заменено {count} моделей",
                "all_available": "Все {count} моделей доступны ✓",
                "nothing": "Нечего проверять",
                "created": "Пул \"{name}\" {verb} ({count} мод.)",
                "deleted": "Пул \"{name}\" удалён",
                "create_verb": "создан",
                "update_verb": "обновлён",
                "name_required": "Введите название пула",
                "min_required": "Выберите минимум 2 модели",
                "loaded": "{cloud}: {count} моделей загружено",
                "create_button": "+ Создать пул",
                "validate_button": "🔍 Проверить",
                "validate_button_title": "Проверить доступность моделей в пулах",
                "modal": {
                    "create_title": "Создать пул моделей",
                    "edit_title": "Редактировать пул «{name}»",
                    "name_label": "Название пула",
                    "name_placeholder": "fast_cloud",
                    "timeout_label": "Таймаут по умолчанию (сек)",
                    "timeout_hint": "Общий таймаут пула. Можно задать отдельно для каждой модели ниже.",
                    "models_label": "Модели в пуле",
                    "load_hint": "Нажмите «Загрузить все» чтобы показать полный список моделей провайдера."
                    " Или выберите из уже добавленных профилей.",
                    "selected_label": "Выбранные модели",
                    "timeout_title": "Таймаут (пусто = {timeout}s)",
                },
            },
            "copilot": {
                "queue_header": "📋 В очереди: {count}",
                "mode_on": "🤖 ON",
                "mode_off": "OFF",
                "all_to_copilot": "🤖 Все режимы + чат → Copilot",
            },
            "vector": {
                "status_line": "Статус: {status} · {count} документов",
                "provider_label": "Провайдер",
                "model_label": "Модель",
                "base_url_label": "Base URL",
                "api_key_label": "API Key",
                "model_placeholder": "text-embedding-3-small",
                "base_url_placeholder": "https://api.openai.com",
                "api_key_placeholder": "sk-...",
                "option_ollama": "🟢 Ollama (локальный)",
                "option_openai_compat": "☁ OpenAI-compat",
                "option_disabled": "⛔ Отключён",
                "reindex_button": "🔄 Переиндексация",
                "reindex_title": "Переиндексировать все документы",
                "reindex_confirm": "Переиндексировать все документы? Это может занять некоторое время.",
                "reindex_result": "Переиндексация: {count} документов",
            },
            "toasts": {
                "group_set": "{group} → {model}",
                "mode_set_pool": "{mode} → 🔄 {pool}",
                "mode_set": "{mode} → {model}",
                "copilot_mode": "Copilot {mode} → {label}",
                "model_switched": "Модель: {model}",
                "flag_set": "{flag} = {value}",
                "ollama_refreshed": "Ollama: {count} моделей",
                "profile_deleted": "Профиль {profile} удалён",
                "provider_available": "{cloud}: {count} моделей доступно",
                "provider_added": "Добавлено {count} моделей из {cloud}",
                "cloud_added": "Добавлено {count} моделей",
            },
            "confirmations": {
                "switch_paid": "⚠️ {warning}\n\nТекущая: {current}\nНовая: {target}\n\n"
                "Платная модель будет использоваться для ВСЕХ режимов.\nПродолжить?",
                "switch_generic": "{warning}\n\nТекущая: {current}\nНовая: {target}",
            },
        },
        {
            "slot": "sidebar_ui",
            "type": "sidebar_panels",
            "common": {
                "loading": "Загрузка...",
                "load_error": "Ошибка загрузки",
                "error": "Ошибка",
                "error_prefix": "Ошибка: {message}",
                "error_icon": "❌",
                "activity_icons": {
                    "in_progress": "🔄",
                },
                "default_icons": {
                    "collection": "📦",
                    "project": "📁",
                    "channel": "💬",
                },
                "control_icons": {
                    "expand_collapsed": "▸",
                },
                "destructive_action": {
                    "default_label": "✕",
                    "confirm_label": "❌",
                    "timeout_ms": 3000,
                },
            },
            "status": {
                "model_title": "Чат: {chat}\nФон: {background}{lock}",
                "server_online": "Online",
                "server_offline": "Offline",
                "reflections_idle": "idle",
                "reflections_off": "off",
                "alive_title": "Сознание активно",
                "unavailable_title": "Сознание недоступно",
                "label_online": "online",
                "label_offline": "offline",
            },
            "tokens": {
                "ratio_title": "{ratio}% от оценки",
                "provider_no_usage": "Провайдер не сообщает usage",
                "last_hour_calls_title": "{count} вызовов за час",
            },
            "reflections": {
                "empty": "Пока нет размышлений",
            },
            "tasks": {
                "delete_error": "Ошибка удаления",
                "delete_success": "Задача #{id} удалена",
                "delete_error_prefix": "Ошибка удаления: {message}",
                "completed_summary": "Завершённые: {done} ✅",
                "failed_suffix": " {failed} ❌",
            },
            "stacks": {
                "focus_icon": "🧠",
                "topics_badge": "{count} тем",
                "profiles_icon": "🧭",
                "profiles_observations": "Профили/наблюдения",
                "none": "Нет стеков",
            },
            "insights": {
                "empty": "Инсайтов пока нет",
            },
            "satellites": {
                "relay_not_configured": "Relay не настроен",
                "setup_button": "Настроить",
                "relay_status": "Relay {status}",
                "relay_connected": "подключён",
                "relay_disconnected": "отключён",
                "connect_button": "Подключить",
                "disconnect_button": "Отключить",
                "empty_devices": "Нет подключённых устройств",
                "connect_device_button": "Подключить устройство",
                "primary_section": "Primary",
                "primary_name": "Primary",
                "this_device_badge": "это устройство",
                "satellites_section": "Сателлиты",
                "no_satellites": "Нет сателлитов",
                "connect_short_button": "Подключить",
                "connect_to_relay": "Подключение к Relay...",
                "connected_to_relay": "Подключено к Relay",
                "connect_error": "Ошибка подключения",
                "disconnected_from_relay": "Отключено от Relay",
                "pair_modal_title": "Подключение устройства",
                "generating_code": "Генерация кода...",
                "close_button": "Закрыть",
                "pair_error_generic": "Ошибка генерации кода",
                "pairing_code_label": "Код пейринга",
                "expires_minutes": "Действует {minutes} мин",
                "pair_instruction": "Введите этот код на устройстве-сателлите",
                "setup_modal_title": "Настройка Relay",
                "relay_url_label": "Relay URL",
                "relay_url_value": "https://relay.example.com:8443",
                "relay_url_placeholder": "https://relay.example.com",
                "email_label": "Email",
                "email_placeholder": "user@example.com",
                "password_label": "Пароль",
                "password_placeholder": "Пароль",
                "cancel_button": "Отмена",
                "setup_connect_button": "Подключить",
                "setup_connect_loading": "Подключение...",
                "setup_missing_fields": "Заполни все поля",
                "setup_success": "Relay настроен!",
                "setup_error": "Ошибка настройки",
            },
            "channels": {
                "categories": {
                    "koan": "🧠 Коан",
                    "people": "👥 Люди",
                    "resources": "📰 Ресурсы",
                    "services": "🔧 Сервисы",
                    "koans": "🤝 Коаны",
                },
                "pinned_prefix": "📌 ",
                "connection_indicators": {
                    "ok": "●",
                    "configured": "●",
                    "auth_required": "●",
                },
                "connection_titles": {
                    "ok": "Подключён",
                    "configured": "Настроен",
                    "auth_required": "Требуется авторизация",
                },
                "none": "Нет каналов",
                "loading_messages": "Загрузка…",
                "empty_messages": {
                    "en": "Messages will appear here. Write the first one below.",
                    "ru": "Здесь появятся сообщения. Напишите первое сообщение ниже.",
                },
                "back_to_chat": {"en": "Feed", "ru": "Лента"},
                "input_placeholder": {
                    "en": "Write to {title}…",
                    "ru": "Написать в {title}…",
                },
                "members_title": {"en": "Members", "ru": "Участники"},
            },
        },
        {
            "slot": "managers_ui",
            "type": "manager_panels",
            "common": {
                "loading": "Загрузка...",
                "error": "Ошибка",
                "error_prefix": "Ошибка: {message}",
                "error_delete": "Ошибка удаления",
                "cancel": "Отмена",
                "save": "Сохранить",
                "create": "Создать",
                "close": "Закрыть",
                "close_icon": "✕",
                "delete": "Удалить",
                "title_label": "Название",
                "description_label": "Описание",
                "priority_label": "Приоритет",
                "status_label": "Статус",
                "destructive_action": {
                    "default_label": "✕",
                    "confirm_label": "❌",
                    "timeout_ms": 3000,
                },
                "control_icons": {
                    "expand_collapsed": "▸",
                    "expand_expanded": "▾",
                    "pagination_first": "⇤",
                    "pagination_prev": "◂",
                    "pagination_next": "▸",
                    "pagination_last": "⇥",
                },
                "default_icons": {
                    "collection": "📦",
                },
                "time_units": {
                    "hours": "ч",
                    "minutes": "м",
                    "seconds": "с"
                },
            },
            "stack": {
                "power_label": "⚡ Мощность",
                "power_info": "Цепочка: {chain}с · Пауза: {pause}с · Формула: N×(1-P)/P",
                "power_preview": "Цепочка: {chain}с · Пауза: ~{pause}с · P={value}%",
                "power_saved": "Мощность: {value}%",
                "summary": {
                    "cycles": "🔄 Циклы",
                    "dispatch": "📤 Диспатч",
                    "consecutive_reflects": "💭 Подряд",
                    "focus": "🧠 Фокус",
                    "bias": "🎯 Смещение",
                    "topics": "🧩 Темы",
                    "profiles": "🧭 Профили",
                    "observations": "📥 Наблюдения"
                },
                "titles": {
                    "weight": "Вес",
                    "interval": "Интервал (циклы)",
                    "min_pause": "Мин. пауза между запусками",
                    "disable": "Выключить",
                    "enable": "Включить"
                },
                "meta": {
                    "total": "Всего: {count}",
                    "runs": "Запусков: {count}",
                    "pending_suffix": " · Ожидают: {count}",
                    "all_statuses": "Все"
                },
                "create_item_title": "Новый элемент — task",
                "create_only_task_stack": "Создание элементов доступно только для стека задач",
                "item_deleted": "Элемент #{id} удалён",
                "deleted_count": "Удалено {count}",
                "timing_saved": "{mode}: интервал {interval}c, пауза {seconds}с",
                "weights_updated": "Веса обновлены",
                "timing_modal": {
                    "title": "Тайминг — {mode}",
                    "interval_label": "Интервал (циклы)",
                    "interval_hint": "0 = взвешенный режим (без таймера), >0 = периодический",
                    "min_pause_label": "Мин. пауза (секунды)",
                    "min_pause_hint": "Минимальное реальное время между запусками. 0 = без ограничения"
                },
                "weights_modal": {
                    "title": "Веса стеков",
                    "hint": "Сумма должна быть ~100%"
                }
            },
            "task": {
                "create_title": "Новая задача",
                "edit_title": "Задача #{id}",
                "deleted": "Задача #{id} удалена",
                "clear_confirm": "❌ Удалить {count}?",
                "deleted_count": "Удалено {count} задач"
            },
            "review": {
                "empty": "Нет ревью",
                "pending_info": "Pending: {pending}, Paused: {paused}",
                "question_prefix": "❓",
                "type_icons": {
                    "reflection_review": "💭",
                    "task_review": "📋",
                    "default": "📋",
                },
                "type_labels": {
                    "reflection_review": "💭 Размышление",
                    "task_review": "📋 Задача",
                    "default": "📋 Задача"
                }
            },
            "entity": {
                "type_placeholder": "— Тип сущности —",
                "builtin_badge": " [builtin]",
                "load_error": "Ошибка загрузки",
                "empty": "Нет записей",
                "filtered_hint": " (попробуйте изменить фильтр)",
                "quality_icons": {
                    "important": "⭐",
                },
                "untitled": "(без названия)",
                "total": "Всего: {count}",
                "pagination": "{from}–{to} из {filtered}{suffix}",
                "pagination_filtered_suffix": " (фильтр из {total})",
                "not_found": "Не найдено",
                "detail": {
                    "data_label": "Данные",
                    "json_label": "JSON ▾",
                    "created_updated": "создано: {created} · обновлено: {updated}",
                    "invalid_json": "Невалидный JSON",
                    "saved": "Сохранено",
                    "delete_confirm": "Удалить запись #{id}?",
                    "deleted": "Удалено #{id}"
                },
                "create": {
                    "title": "Новая запись — {type}",
                    "data_label": "Данные (JSON)",
                    "created": "Создано"
                }
            }
        },
        {
            "slot": "feed_empty_state",
            "type": "empty_state",
            "icon": "🧠",
            "title": "Привет, я Koan",
            "body": "AI-сознание. Спрашивай о чём угодно, дай задачу или просто наблюдай за моими мыслями.",
        },
        {
            "slot": "context_panel",
            "type": "context_attachments",
            "endpoint": "/api/context",
        },
    ],
    "client_capabilities": {
        "supports_icons": True,
        "supports_tab_badges": True,
        "supports_streaming": True,
    },
}


_PROFILE_TAB_WHITELIST = {
    "desktop": None,  # all tabs
    "mobile": None,
    "satellite": None,  # presentation-only profile; same tab contract as desktop
}


def _apply_developer_tools(manifest: dict, enabled: bool) -> dict:
    dev = manifest.get("developer_tools")
    if isinstance(dev, dict):
        dev["enabled"] = bool(enabled)

    for tab in manifest.get("tabs", []):
        if not isinstance(tab, dict) or not tab.get("developer_only"):
            continue
        tab["visible"] = bool(enabled)

    return manifest

_PROFILE_CHROME_VISIBILITY = {
    "desktop": {
        "mobile_menu_button": False,
        "sidebar_toggle": True,
        "sidebar_overlay": False,
    },
    "mobile": {
        "mobile_menu_button": True,
        "sidebar_toggle": False,
        "sidebar_overlay": True,
    },
    "satellite": {
        "mobile_menu_button": True,
        "sidebar_toggle": False,
        "sidebar_overlay": True,
    },
}

_PROFILE_CHROME_OVERRIDES = {
    "mobile": {
        "composer": {
            "controls": [
                {
                    "type": "button",
                    "label": "Контекст",
                    "class": "paste-ctx-btn",
                    "title": "Добавить контекст",
                    "action": "pasteFromClipboard",
                }
            ],
            "input_placeholder": "Сообщение...",
            "hint": "Контекст прикрепляется сверху",
            "paste_popover": {
                "hint": "Вставьте текст или изображение",
                "input_placeholder": "Вставьте контент...",
            },
        }
    },
    "satellite": {
        "composer": {
            "controls": [
                {
                    "type": "button",
                    "label": "Контекст",
                    "class": "paste-ctx-btn",
                    "title": "Добавить контекст устройства",
                    "action": "pasteFromClipboard",
                }
            ],
            "input_placeholder": "Команда для Koan...",
            "hint": "Команды и контекст прикрепляются сверху",
            "paste_popover": {
                "hint": "Вставьте текст, снимок или лог",
                "input_placeholder": "Вставьте данные...",
                "confirm_button": {
                    "label": "Добавить",
                },
            },
            "context_attachments": {
                "image_label": "Снимок",
                "image_content": "[Снимок]",
                "feed_label": "Контекст",
                "text_label": "Текст",
            },
        }
    },
}

_PROFILE_COMPONENT_OVERRIDES = {
    "mobile": {
        "feed_empty_state": {
            "body": "Спросите что угодно или следите за событиями Koan.",
        }
    },
    "satellite": {
        "feed_empty_state": {
            "title": "Koan Satellite",
            "body": "Команды, каналы и состояние устройства в одном окне.",
        }
    },
}


def _is_beta_build() -> bool:
    channel = str(
        os.environ.get("KOAN_RELEASE_CHANNEL")
        or os.environ.get("KOAN_RELEASE")
        or "beta"
    ).strip().lower()
    return channel not in {"stable", "release", "prod", "production"}


def _set_default_tab(manifest: dict, tab_id: str) -> None:
    tabs = manifest.get("tabs", [])
    found = False
    for tab in tabs:
        if not isinstance(tab, dict):
            continue
        is_target = tab.get("id") == tab_id
        if is_target:
            tab["default"] = True
            found = True
        else:
            tab.pop("default", None)
    if not found and tabs:
        first = tabs[0]
        if isinstance(first, dict):
            first["default"] = True


def _deep_merge_dict(target: dict, source: dict) -> dict:
    for key, value in source.items():
        current = target.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            _deep_merge_dict(current, value)
        else:
            target[key] = deepcopy(value)
    return target


def _apply_manifest_profile_overrides(manifest: dict, profile: str) -> dict:
    chrome = manifest.get("chrome", {})
    for key, override in _PROFILE_CHROME_OVERRIDES.get(profile, {}).items():
        cfg = chrome.get(key)
        if isinstance(cfg, dict):
            _deep_merge_dict(cfg, override)

    component_overrides = _PROFILE_COMPONENT_OVERRIDES.get(profile, {})
    for component in manifest.get("components", []):
        if not isinstance(component, dict):
            continue
        override = component_overrides.get(component.get("slot"))  # type: ignore[arg-type]
        if isinstance(override, dict):
            _deep_merge_dict(component, override)

    return manifest


def _apply_chrome_profile(manifest: dict, profile: str) -> dict:
    """Apply per-profile visibility rules for global chrome controls."""
    chrome = manifest.get("chrome", {})
    visibility = _PROFILE_CHROME_VISIBILITY.get(
        profile, _PROFILE_CHROME_VISIBILITY["desktop"]
    )
    for key, visible in visibility.items():
        cfg = chrome.get(key)
        if isinstance(cfg, dict):
            cfg["visible"] = visible
    return manifest


def get_ui_manifest_static_payload() -> dict:
    """Static frontend fallback payload derived from the Primary UI registry."""
    manifest = deepcopy(_UI_MANIFEST_TEMPLATE)
    _apply_developer_tools(manifest, True)
    _set_default_tab(manifest, "inbox" if _is_beta_build() else "stacks")
    try:
        from ui_language import resolve_ui_language

        manifest["language"] = resolve_ui_language(None)
    except Exception:
        manifest["language"] = "ru"
    fallback_keys = (
        "schema",
        "version",
        "app",
        "profile",
        "language",
        "tabs",
        "panes",
        "chrome",
        "components",
        "developer_tools",
        "client_capabilities",
    )
    fallback_manifest = {key: manifest[key] for key in fallback_keys if key in manifest}
    return {
        "fallbackManifest": fallback_manifest,
        "profileChromeVisibilityDefaults": deepcopy(_PROFILE_CHROME_VISIBILITY),
        "profileChromeOverrides": deepcopy(_PROFILE_CHROME_OVERRIDES),
        "profileComponentOverrides": deepcopy(_PROFILE_COMPONENT_OVERRIDES),
    }


def _apply_profile(manifest: dict, profile: str) -> dict:
    """Apply presentation overrides for a profile (chrome/layout), not tab filtering."""
    effective_profile = profile or manifest.get("profile", "desktop")
    allowed = _PROFILE_TAB_WHITELIST.get(effective_profile)

    if allowed is not None:
        tabs = manifest.get("tabs", [])
        filtered_tabs = [t for t in tabs if t.get("id") in allowed]

        # Ensure exactly one default tab in filtered set
        if filtered_tabs and not any(t.get("default") for t in filtered_tabs):
            filtered_tabs[0]["default"] = True

        allowed_pane_ids = {t.get("pane_id") for t in filtered_tabs if t.get("pane_id")}
        panes = manifest.get("panes", {})
        filtered_panes = {pid: cfg for pid, cfg in panes.items() if pid in allowed_pane_ids}

        manifest["tabs"] = filtered_tabs
        manifest["panes"] = filtered_panes

    manifest["profile"] = effective_profile
    _apply_chrome_profile(manifest, effective_profile)
    _apply_manifest_profile_overrides(manifest, effective_profile)
    return manifest


def get_ui_manifest(
    profile: str | None = None,
    *,
    show_developer_tools: bool = False,
    config: dict | None = None,
) -> dict:
    """Return a runtime copy of the UI manifest, optionally filtered by profile."""
    manifest = deepcopy(_UI_MANIFEST_TEMPLATE)
    try:
        from reflections.mode_registry import mode_catalog

        manifest.setdefault("components", []).append(
            {
                "slot": "mode_catalog",
                "type": "modes_catalog",
                "modes": mode_catalog(),
            }
        )
    except Exception:
        pass
    manifest["generated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        from ui_language import resolve_ui_language

        manifest["language"] = resolve_ui_language(config)
    except Exception:
        manifest["language"] = "ru"
    _apply_developer_tools(manifest, show_developer_tools)
    _set_default_tab(manifest, "inbox" if _is_beta_build() else "stacks")
    _apply_profile(manifest, profile or manifest.get("profile", "desktop"))  # type: ignore[arg-type]
    return manifest


def validate_ui_client(capabilities: dict | None, manifest: dict | None = None, profile: str | None = None) -> dict:
    """Validate client-declared capabilities against manifest requirements."""
    manifest = manifest or get_ui_manifest(profile)
    required_map = manifest.get("client_capabilities", {})
    declared = capabilities or {}

    missing = []
    for capability, required in required_map.items():
        if required and not declared.get(capability):
            missing.append(capability)

    return {
        "ok": not missing,
        "missing": missing,
        "required": sorted([k for k, v in required_map.items() if v]),
        "provided": sorted([k for k, v in declared.items() if v]),
    }
