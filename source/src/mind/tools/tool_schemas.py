"""
Koan Tool Schemas — JSON Schema для всех встроенных инструментов.

Используется для:
1. Ollama native function calling (/api/chat с tools[])
2. Автогенерации текстовых описаний
3. Валидации параметров

Формат совместим с Ollama API:
  {"type": "function", "function": {"name": ..., "description": ..., "parameters": {...}}}

Категории инструментов (зарегистрированы по секциям ниже):
  Файловые операции · Код и анализ · Терминал · Стек задач
  Навигация/просмотр · Управление категориями · Универсальные сущности
  Внешние менеджеры · Семантическая память (RAG) · Vision · Обучение на ошибках
  Самоанализ и саморазвитие · Плагины · Рефлексии

Публичный экспорт: BUILTIN_TOOL_SCHEMAS (=TOOL_SCHEMAS), get_all_schemas(),
  get_ollama_tools(), get_description(), get_all_descriptions()
"""

from typing import Callable, Dict, List, Optional


# ════════════════════════════════════════════════════
#  Хелперы для компактного определения схем
# ════════════════════════════════════════════════════

def _p(type_: str, desc: str, required: bool = False, **kwargs) -> dict:
    """Параметр схемы."""
    d = {"type": type_, "description": desc, "_required": required}
    d.update(kwargs)
    return d


def _schema(name: str, desc: str, params: Optional[Dict[str, dict]] = None) -> dict:
    """Построить Ollama tool schema из компактного определения."""
    properties = {}
    required = []
    if params:
        for pname, pdef in params.items():
            prop = {"type": pdef["type"], "description": pdef["description"]}
            # Поддерживаемые расширения
            if "enum" in pdef:
                prop["enum"] = pdef["enum"]
            if "items" in pdef:
                prop["items"] = pdef["items"]
            if "default" in pdef:
                prop["default"] = pdef["default"]
            properties[pname] = prop
            if pdef.get("_required"):
                required.append(pname)
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": properties,
            }
        }
    }
    if required:
        schema["function"]["parameters"]["required"] = required  # type: ignore[index]
    return schema


# ════════════════════════════════════════════════════
#  Определения схем всех встроенных инструментов
# ════════════════════════════════════════════════════

TOOL_SCHEMAS: Dict[str, dict] = {}


def _register(name: str, desc: str, params: Optional[Dict[str, dict]] = None):
    """Зарегистрировать схему инструмента."""
    TOOL_SCHEMAS[name] = _schema(name, desc, params)


# ── Файловые операции ──────────────────────────────

_register("read_file", "Прочитать содержимое файла. Возвращает текст с номерами строк.", {
    "path":       _p("string",  "Путь к файлу", required=True),
    "start_line": _p("integer", "Начальная строка (нумерация с 1)"),
    "end_line":   _p("integer", "Конечная строка"),
})

_register("write_file", "Создать НОВЫЙ файл. Ошибка если файл уже существует! Для перезаписи: delete → write_file.", {
    "path":    _p("string", "Путь к новому файлу", required=True),
    "content": _p("array",  "Список строк файла", required=True, items={"type": "string"}),
})

_register("append_file", "Дописать текст в конец существующего файла.", {
    "path":    _p("string", "Путь к файлу", required=True),
    "content": _p("string", "Текст для добавления (строка или список строк)", required=True),
})

_register(
    "replace_in_file",
    (
        "Заменить ПЕРВОЕ вхождение текста в файле. Сначала read_file "
        "чтобы увидеть точное содержимое!"
    ),
    {
    "path": _p("string", "Путь к файлу", required=True),
    "old":  _p("string", "Точный текст для замены (копируй из read_file!)", required=True),
    "new":  _p("string", "Новый текст", required=True),
    },
)

_register("multi_replace_in_file", "Пакетная замена нескольких фрагментов в файле за один вызов.", {
    "path":         _p("string", "Путь к файлу", required=True),
    "replacements": _p("array",  "Список замен [{old, new}, ...]", required=True,
                        items={"type": "object", "properties": {
                            "old": {"type": "string"}, "new": {"type": "string"}
                        }}),
})

_register("insert_at_line", "Вставить текст ПЕРЕД указанной строкой файла.", {
    "path":    _p("string",  "Путь к файлу", required=True),
    "line":    _p("integer", "Номер строки (вставка перед ней)", required=True),
    "content": _p("string",  "Текст для вставки (строка или список строк)", required=True),
})

_register("list_dir", "Список файлов и папок в каталоге.", {
    "path":      _p("string",  "Путь к каталогу (по умолчанию текущий)"),
    "recursive": _p("boolean", "Рекурсивный обход поддиректорий"),
})

_register("tree", "Дерево файлов и папок (визуальное представление).", {
    "path":      _p("string",  "Путь к каталогу"),
    "max_depth": _p("integer", "Максимальная глубина вложенности"),
})

_register("delete", "Удалить файл или папку (рекурсивно).", {
    "path": _p("string", "Путь к файлу или папке", required=True),
})

_register("mkdir", "Создать папку (включая промежуточные).", {
    "path": _p("string", "Путь к папке", required=True),
})

_register("move", "Переместить/переименовать файл или папку.", {
    "src": _p("string", "Исходный путь", required=True),
    "dst": _p("string", "Целевой путь", required=True),
})

_register("copy", "Скопировать файл или папку.", {
    "src": _p("string", "Исходный путь", required=True),
    "dst": _p("string", "Целевой путь", required=True),
})

_register("find", "Найти файлы по шаблону имени (glob).", {
    "pattern": _p("string", "Шаблон поиска (например *.py, test_*)", required=True),
    "path":    _p("string", "Каталог для поиска"),
})

_register("file_info", "Информация о файле: размер, даты, тип.", {
    "path": _p("string", "Путь к файлу", required=True),
})


# ── Код и анализ ───────────────────────────────────

_register("run_command", "Выполнить системную команду.", {
    "command": _p("string",  "Команда для выполнения", required=True),
    "timeout": _p("integer", "Таймаут в секундах"),
})

_register("run_python", "Выполнить Python-код напрямую.", {
    "code":    _p("string",  "Python-код для выполнения", required=True),
    "timeout": _p("integer", "Таймаут в секундах"),
})

_register("run_script", "Запустить скрипт из файла.", {
    "path":    _p("string",  "Путь к скрипту", required=True),
    "args":    _p("string",  "Аргументы командной строки"),
    "timeout": _p("integer", "Таймаут в секундах"),
})

_register("grep", "Поиск текста по содержимому файлов.", {
    "pattern":      _p("string", "Строка или регулярное выражение для поиска", required=True),
    "path":         _p("string", "Каталог для поиска"),
    "file_pattern": _p("string", "Маска файлов (например *.py, *.js)"),
})

_register("count_lines", "Подсчёт строк кода в файлах.", {
    "path":       _p("string", "Каталог для подсчёта"),
    "extensions": _p("array",  "Расширения файлов", items={"type": "string"}),
})

_register("extract_functions", "Извлечь список функций и классов из файла.", {
    "path": _p("string", "Путь к файлу с кодом", required=True),
})

_register("diff", "Сравнить два файла (unified diff).", {
    "file_a": _p("string", "Первый файл", required=True),
    "file_b": _p("string", "Второй файл", required=True),
})


# ── Терминал ───────────────────────────────────────

_register("shell", "Выполнить shell-команду (PowerShell/bash).", {
    "command": _p("string",  "Команда", required=True),
    "timeout": _p("integer", "Таймаут в секундах"),
})

_register("pip_install", "Установить Python-пакеты через pip.", {
    "packages": _p("array", "Список пакетов для установки", required=True,
                    items={"type": "string"}),
})

_register("system_info", "Информация о системе: ОС, CPU, RAM, диски, Python.")

_register("which", "Найти исполняемый файл программы в PATH.", {
    "program": _p("string", "Имя программы", required=True),
})


# ── Стек задач ─────────────────────────────────────

_register("task_add", "Добавить новую задачу в стек.", {
    "title":       _p("string", "Краткое название задачи", required=True),
    "description": _p("string", "Подробное описание"),
    "source":      _p("string", "Источник задачи"),
    "priority":    _p("string", "Приоритет", enum=["high", "normal", "low"]),
})

_register("task_list", "Компактный список задач (только заголовки).", {
    "status": _p("string", "Фильтр по статусу", enum=["pending", "done", "failed", "reviewing"]),
})

_register("task_detail", "Полная информация о задаче по ID.", {
    "id": _p("string", "ID задачи", required=True),
})

_register("tasks_get", "Получить сырую entity-запись задачи по ID.", {
    "id": _p("string", "ID записи задач", required=True),
})

_register("task_done", "Отметить задачу как выполненную.", {
    "id":     _p("string", "ID задачи", required=True),
    "result": _p("string", "Описание результата"),
})

_register("task_fail", "Отметить задачу как проваленную.", {
    "id":    _p("string", "ID задачи", required=True),
    "error": _p("string", "Описание ошибки"),
})


# ── Навигация / просмотр ──────────────────────────

_register("tool_categories", "Список всех категорий инструментов.")

_register("tools_in_category", "Подробное описание инструментов в указанной категории.", {
    "category": _p("string", "ID категории", required=True),
})

_register("entity_list", "Список сущностей по типу (memories, tasks, contexts и т.д.).", {
    "type": _p("string", "Тип сущности", required=True),
})

_register("entity_detail", "Полная информация о сущности по типу и ID.", {
    "type": _p("string", "Тип сущности", required=True),
    "id":   _p("string", "ID сущности", required=True),
})


# ── Управление категориями ─────────────────────────

_register("category_add", "Создать или обновить категорию инструментов.", {
    "id":          _p("string", "Уникальный ID категории", required=True),
    "title":       _p("string", "Название категории", required=True),
    "description": _p("string", "Описание категории"),
    "icon":        _p("string", "Иконка (emoji)"),
    "tools":       _p("array",  "Список имён инструментов в категории", items={"type": "string"}),
})

_register("category_remove", "Удалить пользовательскую категорию.", {
    "id": _p("string", "ID категории для удаления", required=True),
})


# ── Универсальные сущности ─────────────────────────

_register("entity_type_list", "Список ВСЕХ типов сущностей (встроенных + динамических).")

_register(
    "entity_type_create",
    (
        "Создать новый тип сущности. Автогенерирует 5 инструментов: "
        "{type}_add/list/get/search/delete."
    ),
    {
    "type":        _p("string", "Уникальный ID типа (snake_case)", required=True),
    "title":       _p("string", "Название типа", required=True),
    "description": _p("string", "Описание"),
    "icon":        _p("string", "Иконка (emoji)"),
    "schema":      _p("object", "JSON-схема полей сущности"),
    },
)

_register("entity_type_update", "Обновить тип сущности и перегенерировать инструменты.", {
    "type":        _p("string", "ID типа для обновления", required=True),
    "title":       _p("string", "Новое название"),
    "description": _p("string", "Новое описание"),
    "icon":        _p("string", "Новая иконка"),
    "schema":      _p("object", "Новая JSON-схема полей"),
})

_register("entity_type_remove", "Удалить динамический тип сущности. Тип с записями удаляется только вместе с данными и только с drop_entries=true.", {
    "type": _p("string", "ID типа для удаления", required=True),
    "drop_entries": _p("boolean", "true — удалить тип вместе со всеми его записями (необратимо)"),
})

_register("entity_add", "Добавить запись в сущность любого типа.", {
    "type":        _p("string", "Тип сущности", required=True),
    "title":       _p("string", "Заголовок записи"),
    "description": _p("string", "Описание"),
    "data":        _p("object", "Произвольные данные записи"),
})

_register("entity_update", "Обновить существующую запись сущности.", {
    "type":        _p("string", "Тип сущности", required=True),
    "id":          _p("string", "ID записи", required=True),
    "title":       _p("string", "Новый заголовок"),
    "description": _p("string", "Новое описание"),
    "data":        _p("object", "Новые данные"),
})

_register("entity_remove", "Удалить запись из сущности.", {
    "type": _p("string", "Тип сущности", required=True),
    "id":   _p("string", "ID записи", required=True),
})


# ── Теги и поиск по теме ──────────────────────────

_register("topic_search", "Единый кросс-типовой поиск: сущности, плагины, лента — всё по теме. FTS5 + теги + текст.", {
    "query": _p("string", "Тема / ключевые слова для поиска", required=True),
    "types": _p("string", "Фильтр по типам сущностей (через запятую, например 'knowledge_base,skills')"),
    "sources": _p("string", "Источники поиска через запятую: entities,plugins,feed (по умолчанию все)"),
    "limit": _p("integer", "Макс. результатов (по умолчанию 30)"),
})

_register("tag_add", "Добавить теги к записи сущности.", {
    "type":  _p("string", "Тип сущности", required=True),
    "id":    _p("integer", "ID записи", required=True),
    "tags":  _p("array", "Список тегов для добавления", required=True, items={"type": "string"}),
})

_register("tag_remove", "Удалить теги с записи сущности.", {
    "type":  _p("string", "Тип сущности", required=True),
    "id":    _p("integer", "ID записи", required=True),
    "tags":  _p("array", "Список тегов для удаления (пусто = удалить все)", items={"type": "string"}),
})

_register("tag_list", "Список тегов: все теги (с кол-вом записей) или теги конкретной записи.", {
    "type":  _p("string", "Тип сущности (для фильтрации)"),
    "id":    _p("integer", "ID записи (если нужны теги конкретной записи)"),
})


# ── Внешние менеджеры сущностей ────────────────────

_register("manager_list", "Список внешних менеджеров сущностей: .py файлы с хуками и кастомными инструментами.")

_register(
    "manager_create",
    (
        "Создать внешний менеджер сущностей. Генерирует .py файл с шаблоном: "
        "хуки (on_add/on_update/on_delete) + кастомные инструменты."
    ),
    {
    "type":        _p("string", "ID типа сущности (snake_case)", required=True),
    "title":       _p("string", "Название типа", required=True),
    "description": _p("string", "Описание"),
    "icon":        _p("string", "Иконка (emoji)"),
    "schema":      _p("object", "JSON-схема полей сущности"),
    },
)

_register("manager_remove", "Удалить внешний менеджер. Тип сущности и данные сохраняются.", {
    "type": _p("string", "ID типа менеджера для удаления", required=True),
})

_register("manager_source", "Исходный код файла менеджера с номерами строк.", {
    "type": _p("string", "ID типа менеджера", required=True),
})

_register("manager_reload", "Перезагрузить все внешние менеджеры (hot reload после редактирования файлов).")

_register("manager_reset", "Сбросить extension-менеджер к base-версии. Удаляет расширение, восстанавливает оригинал.", {
    "type_id": _p("string", "ID типа менеджера для сброса к base-версии", required=True),
})

_register(
    "manager_layers",
    (
        "Показать слои (base/extension) всех менеджеров. Для каждого: текущий "
        "слой, наличие base и extension версий."
    ),
)


# ── Семантическая память (RAG) ─────────────────────

_register(
    "memory_recall",
    (
        "Семантический поиск по памяти: рефлексии, знания, уроки, скиллы. "
        "Находит релевантные воспоминания по смыслу запроса."
    ),
    {
    "query":       _p("string",  "Текстовый запрос для семантического поиска", required=True),
    "top_k":       _p("integer", "Максимум результатов (по умолчанию 5)"),
    "min_score":   _p("number",  "Минимальный порог сходства 0–1 (по умолчанию 0.25)"),
    "type_filter": _p("string",  "Фильтр по типу сущности (reflections, knowledge_base, и т.д.)"),
    "mode":        _p(
        "string",
        (
            "Режим поиска: hybrid (семантика+текст, по умолчанию), vector "
            "(только семантика), text (только FTS5)"
        ),
    ),
    },
)

_register("memory_reindex", "Полная переиндексация всех сущностей для семантического поиска (RAG).")

_register("memory_stats", "Статистика семантической памяти: количество документов, типы, модель эмбеддингов.")

_register(
    "memory_autoindex",
    (
        "Включить/выключить автоиндексацию RAG при создании сущностей. "
        "Выключить перед массовым импортом, потом memory_reindex."
    ),
    {
    "enabled": _p("boolean", "true — включить авто-индексацию, false — выключить", required=True),
    },
)

_register(
    "session_search",
    (
        "Поиск по прошлым диалогам (conversations). Находит сообщения из "
        "предыдущих сессий по ключевым словам."
    ),
    {
    "query": _p("string", "Текст для поиска в прошлых разговорах", required=True),
    "limit": _p("integer", "Максимум результатов (по умолчанию 5)"),
    },
)

_register("semantic_tag_search",
    "Поиск объектов по семантической теме. Находит все сущности, чей RAG-вектор "
    "семантически близок к указанной теме из Topic Vocabulary. Результаты группируются "
    "по типам (рефлексии, знания, скиллы, уроки). Используй когда нужно найти ВСЁ "
    "связанное с определённой темой (например, 'оптимизация кода' найдёт рефлексии, "
    "знания и скиллы об оптимизации).", {
    "tag":         _p(
        "string",
        "Семантический тег / тема для поиска (из Topic Vocabulary или свободный текст)",
        required=True,
    ),
    "top_k":       _p("integer", "Максимум результатов на тип (по умолчанию 5)"),
    "min_score":   _p("number",  "Минимальный порог сходства 0–1 (по умолчанию 0.3)"),
    "type_filter": _p("string",  "Фильтр по типу сущности (reflections, knowledge_base, и т.д.)"),
})


# ── Vision / Изображения ──────────────────────

_register("look",
    "ЕДИНЫЙ инструмент для всех визуальных задач: скриншот + распознавание. "
    "Параметр target — ЧТО смотреть: "
    "'desktop' (локальный экран), 'device' (телефон/ПК через relay), "
    "'browser' (активная страница Playwright), 'gui_self' (GUI Коана), "
    "'file' (готовая картинка). "
    "Параметр mode — ЗАЧЕМ: "
    "'compare' (изменилось ли — два снимка подряд), "
    "'glance' (быстро понять что на экране), "
    "'read' (подробный разбор — DEFAULT для пользовательских запросов), "
    "'locate' (координаты интерактивных элементов), "
    "'save' (просто сохранить без LLM). "
    "Примеры: look(target='device', mode='read') — 'посмотри на телефон'. "
    "look(target='desktop', mode='compare') — 'изменилось ли на экране'. "
    "look(target='browser', mode='locate') — найти куда кликать. "
    "look(target='file', mode='read', path='...') — описать готовый файл. "
    "Без target — авто-выбор: если есть online-устройство → device, иначе desktop.", {
    "target":           _p("string",  "desktop | device | browser | gui_self | file"),
    "mode":             _p("string",  "compare | glance | read | locate | save (default: read)"),
    "question":         _p("string",  "Конкретный вопрос/цель (напр. 'найди кнопку Отправить')"),
    "device_hint":      _p("string",  "Для target=device: 'телефон', 'компьютер' или имя"),
    "target_device_id": _p("string",  "Для target=device: явный device_id"),
    "path":             _p("string",  "Для target=file: путь к картинке"),
    "path_before":      _p("string",  "Для mode=compare: путь к 'до' (иначе берём из кэша)"),
    "bbox":             _p("array",   "Для target=desktop: [x,y,w,h] регион экрана"),
    "monitor":          _p("integer", "Для target=desktop: номер монитора (default 1)"),
    "full_page":        _p("boolean", "Для target=browser: полная страница со скроллом"),
    "label":            _p("string",  "Метка в имени файла (для удобства поиска)"),
})

# The Body: what body_request offers is found in the desktop programs (body_bridge), so its schema is
# built when the tools are given out; this one stands only where the bridge cannot be read.
_register("body_request",
    "Тело Koan: глаза, граф экранов, слой поверх экрана, руки и моторная память на компьютере человека. "
    "Список операций даёт body_request(tool='space', op='describe', reason='что умеет Тело').", {
    "tool":   _p("string", "инструмент Тела", required=True),
    "op":     _p("string", "операция инструмента", required=True),
    "args":   _p("object", "аргументы операции"),
    "reason": _p("string", "зачем это нужно, одной строкой", required=True),
})

_register("body_wait",
    "Тело Koan: дождаться конца запроса, на который body_request ответил status running "
    "(рамка на слое, исполнение рук, сборка профиля). Приходит событие finished со status, applied, "
    "data, error, либо timed_out: true. Один вызов ждёт не дольше 60 с.", {
    "request_id": _p("string", "номер из ответа running; пусто — конец любого запроса"),
    "timeout_ms": _p("integer", "сколько ждать, до 60000 (по умолчанию 30000)"),
})

_register("site_inspect", "Осмотреть сайт глазами: открыть, прочитать текст, прокрутить ВСЮ страницу, "
          "описать каждый экран через vision AI. Возвращает текст + vision-описание каждого экрана. "
          "Используй когда пользователь просит ПОСМОТРЕТЬ/ИЗУЧИТЬ сайт (\"посмотри\", \"что там?\", \"изучи\").", {
    "url":          _p("string",  "URL сайта для осмотра", required=True),
    "max_screens":  _p("integer", "Максимум экранов при прокрутке (по умолчанию 15)"),
})

# ── Обучение на ошибках ──────────────────────

_register(
    "error_stats",
    (
        "Статистика ошибок tool calling: паттерны, частые ошибки, процент "
        "исправленных. Полезно для аудита и самоанализа."
    ),
)


# ── Самоанализ и саморазвитие ──────────────────────

_register("self_test", "Полная диагностика всех подсистем: Ollama, файлы, shell, хранилища, плагины, диск.")

_register("self_reflect", "Рефлексия: анализ логов, ошибок и паттернов работы за сессию.")

_register("self_assess", "Комплексная оценка ситуации: health_score 0-100, рекомендации.")

_register("self_decide", "Приоритетный список действий: что делать дальше.")

_register("self_goal_add", "Создать цель самоулучшения.", {
    "title":       _p("string", "Название цели", required=True),
    "description": _p("string", "Подробное описание"),
    "priority":    _p("string", "Приоритет", enum=["high", "normal", "low"]),
    "category":    _p("string", "Категория цели"),
})

_register("self_goal_list", "Список целей самоулучшения.", {
    "status": _p("string", "Фильтр по статусу", enum=["active", "done", "cancelled"]),
})

_register("self_goal_done", "Отметить цель как выполненную.", {
    "id":     _p("string", "ID цели", required=True),
    "result": _p("string", "Описание результата"),
})

_register("self_insight_add", "Записать инсайт, урок или наблюдение.", {
    "text":       _p("string", "Текст инсайта", required=True),
    "category":   _p("string", "Категория"),
    "importance": _p("string", "Важность", enum=["low", "normal", "high", "critical"]),
})

_register("self_insight_list", "Список инсайтов и уроков.", {
    "category": _p("string", "Фильтр по категории"),
    "last_n":   _p("integer", "Количество последних записей"),
})

_register("self_journal", "Журнал событий интроспекции.", {
    "last_n":   _p("integer", "Количество последних записей"),
    "category": _p("string",  "Фильтр по категории"),
})


# ── Размышления ────────────────────────────────────

_register("reflection_list", "Список размышлений с фильтрацией.", {
    "category": _p("string",  "Фильтр по категории"),
    "quality":  _p("string",  "Фильтр по качеству", enum=["insight", "observation", "noise"]),
    "last_n":   _p("integer", "Количество последних (по умолчанию 20)"),
})

_register("reflection_get", "Получить размышление по ID.", {
    "id": _p("integer", "ID размышления (целое число)", required=True),
})

_register("reflections_get", "Получить сырую entity-запись размышления по ID.", {
    "id": _p("integer", "ID размышления (целое число)", required=True),
})

_register("reviews_get", "Получить сырую entity-запись ревью по ID.", {
    "id": _p("integer", "ID ревью", required=True),
})

_register("reflection_edit", "Редактировать существующее размышление.", {
    "id":          _p("integer", "ID размышления", required=True),
    "title":       _p("string",  "Новый заголовок"),
    "description": _p("string",  "Новое описание"),
    "category":    _p("string",  "Новая категория"),
    "quality":     _p("string",  "Новое качество", enum=["insight", "observation", "noise"]),
})

_register("reflection_delete", "Удалить размышление.", {
    "id": _p("integer", "ID размышления", required=True),
})

_register("reflection_search", "Поиск по тексту размышлений.", {
    "query": _p("string", "Поисковый запрос", required=True),
})

_register("reflection_stats", "Статистика размышлений по категориям и качеству.")

_register("reflection_status", "Текущий статус системы размышлений (вкл/выкл, количество).")

_register("reflection_toggle", "Включить или выключить систему размышлений.", {
    "enabled": _p("boolean", "True — включить, False — выключить", required=True),
})

_register(
    "digest_run",
    (
        "Собрать данные из ВСЕХ источников: почта, соцсети (через браузер с "
        "cookies), задачи, размышления, ресурсы пользователя, ревью. "
        "ОБЯЗАТЕЛЬНО вызывай этот инструмент при запросе дайджеста — он "
        "проверяет веб-ресурсы. Возвращает сырые данные, ты составляешь "
        "сводку. Занимает 1-3 минуты."
    ),
)


# ── ОС: Процессы ──────────────────────────────────

_register("process_list", "Список запущенных процессов (топ-50). Включает заголовок окна если есть.", {
    "name":    _p("string", "Фильтр по имени процесса"),
    "sort_by": _p("string", "Сортировка", enum=["memory", "cpu", "name"]),
    "window":  _p("string", "Фильтр по заголовку окна (подстрока)"),
})

_register("process_detail", "Детальная информация о процессе: память, CPU, путь, потоки.", {
    "pid": _p("integer", "PID процесса", required=True),
})

_register("process_kill", "Убить процесс. Осторожно!", {
    "pid":  _p("integer", "PID процесса"),
    "name": _p("string",  "Имя процесса"),
})

_register("process_start", "Запустить приложение.", {
    "command":    _p("string",  "Команда для запуска", required=True),
    "background": _p("boolean", "Фоновый запуск (по умолчанию true)"),
})


# ── ОС: Сервисы ───────────────────────────────────

_register("service_list", "Список сервисов операционной системы.", {
    "status": _p("string", "Фильтр по статусу", enum=["running", "stopped", "all"]),
})

_register("service_control", "Управление сервисом ОС.", {
    "name":   _p("string", "Имя сервиса", required=True),
    "action": _p("string", "Действие", enum=["status", "start", "stop", "restart"]),
})


# ── ОС: Сеть ──────────────────────────────────────

_register("net_ports", "Список сетевых портов и соединений.", {
    "port":  _p("integer", "Фильтр по порту"),
    "state": _p("string",  "Фильтр по состоянию", enum=["listening", "established", "all"]),
})

_register("net_ping", "Ping хоста для проверки доступности.", {
    "host":  _p("string",  "Хост или IP-адрес", required=True),
    "count": _p("integer", "Количество пингов (по умолчанию 4)"),
})

_register("net_dns", "DNS-разрешение hostname в IP-адреса.", {
    "hostname": _p("string", "Доменное имя", required=True),
})

_register("net_http", "HTTP-запрос для проверки доступности URL.", {
    "url":     _p("string",  "URL для запроса", required=True),
    "method":  _p("string",  "HTTP-метод", enum=["GET", "POST", "HEAD", "PUT", "DELETE"]),
    "timeout": _p("integer", "Таймаут в секундах (по умолчанию 10)"),
})


# ── ОС: Окна ──────────────────────────────────────

_register("window_list", "Список видимых окон (PID, процесс, заголовок). Windows only.")

_register("window_focus", "Переключиться на окно приложения. Windows only.", {
    "pid":   _p("integer", "PID процесса окна"),
    "title": _p("string",  "Подстрока заголовка окна"),
})

_register("window_close", "Закрыть окно приложения (graceful). Windows only.", {
    "pid": _p("integer", "PID процесса", required=True),
})


# ── ОС: Пакеты ────────────────────────────────────

_register("package_list", "Список установленных пакетов.", {
    "manager": _p("string", "Менеджер пакетов", enum=["winget", "choco", "pip", "npm"]),
})

_register("package_install", "Установить пакет через менеджер пакетов.", {
    "name":    _p("string", "Имя пакета", required=True),
    "manager": _p("string", "Менеджер пакетов", enum=["winget", "choco"]),
})


# ── ОС: Окружение ─────────────────────────────────

_register("env_get", "Получить переменные окружения.", {
    "name": _p("string", "Имя переменной (без — важные переменные)"),
})

_register("env_set", "Установить переменную окружения.", {
    "name":    _p("string",  "Имя переменной", required=True),
    "value":   _p("string",  "Значение", required=True),
    "persist": _p("boolean", "Сохранить постоянно (не только для текущей сессии)"),
})

_register("sys_resources", "Текущая загрузка ресурсов: CPU%, RAM, диски, GPU (VRAM, температура).")

_register("scheduled_tasks", "Запланированные задачи ОС (Task Scheduler / cron).", {
    "name": _p("string", "Фильтр по имени задачи"),
})


# ── Браузер пользователя ───────────────────────────

_register("open_in_browser", "Открыть URL в РЕАЛЬНОМ десктопном браузере пользователя (Chrome, Edge, Firefox и т.д.). "
          "Используй когда пользователь просит ПОКАЗАТЬ ему сайт (\"открой\", \"покажи\", \"зайди на\"). "
          "НЕ для чтения контента программно — для этого web_browser или web_fetch.", {
    "url": _p("string", "URL для открытия (https:// добавляется автоматически)", required=True),
})


# ── Буфер обмена и мост ───────────────────────────

_register("clipboard_read", "Прочитать текст из буфера обмена.")

_register("clipboard_write", "Записать текст в буфер обмена.", {
    "text": _p("string", "Текст для записи", required=True),
})

_register("bridge_write", "Записать данные в мост Koan↔VSCode.", {
    "channel": _p("string", "Имя канала (response, code, plan, analysis)", required=True),
    "content": _p("string", "Содержимое", required=True),
    "format":  _p("string", "Формат данных", enum=["text", "json", "markdown", "code"]),
})

_register("bridge_read", "Прочитать данные из канала моста.", {
    "channel": _p("string", "Имя канала", required=True),
})

_register("bridge_list", "Список активных каналов моста.")

_register("bridge_clipboard", "Скопировать содержимое канала моста в буфер обмена.", {
    "channel": _p("string", "Имя канала (по умолчанию response)"),
})


# ── Среда пользователя ─────────────────────────────

_register(
    "active_window_get",
    (
        "Получить текущее активное (фокусное) окно: заголовок, процесс, PID, "
        "путь, потребление памяти."
    ),
)

_register(
    "installed_programs",
    (
        "Полный список установленных программ из реестра Windows (имя, версия, "
        "издатель, дата установки, размер)."
    ),
    {
    "filter": _p("string", "Фильтр по имени программы (substring, регистр не важен)"),
    },
)

_register("network_devices", "Сканировать локальную сеть: ARP-таблица устройств, сетевые адаптеры, IP-адреса, Wi-Fi.")

_register(
    "user_environment",
    (
        "Полный снимок среды пользователя: ПК, ОС, CPU, RAM, мониторы, "
        "активные приложения, удалённые подключения "
        "(RDP/TeamViewer/AnyDesk/и т.д.), USB-устройства, Bluetooth."
    ),
)


# ── Мониторинг активности ──────────────────────────

_register("activity_summary", "Сводка активности: последние действия, статистика.", {
    "last_n": _p("integer", "Количество последних записей"),
})

_register("activity_status", "Текущий статус мониторинга активности.")

_register("activity_toggle", "Включить или выключить мониторинг активности.", {
    "enabled": _p("boolean", "True — включить, False — выключить", required=True),
})


# ── Расписание (schedule) ──────────────────────────

_register(
    "schedule_create",
    (
        "Создать запланированное периодическое действие. Действие будет "
        "выполняться автоматически по расписанию."
    ),
    {
    "name":        _p("string", "Уникальное имя действия (snake_case)", required=True),
    "interval":    _p("string", "Интервал: '5m', '1h', '30m', '2h', '1d'. НЕ cron-формат!", required=True),
    "action":      _p("string", "Текст задачи, которую нужно выполнить (что именно сделать)", required=True),
    "action_type": _p("string", "Тип действия", enum=["task", "tool"]),
    },
)

_register("schedule_list", "Список всех запланированных действий с интервалами и статусами.")

_register("schedule_toggle", "Включить или выключить запланированное действие.", {
    "id": _p("string", "ID действия из schedule_list", required=True),
})

_register("schedule_delete", "Удалить запланированное действие.", {
    "id": _p("string", "ID действия из schedule_list", required=True),
})


# ── GUI ────────────────────────────────────────────

_register("gui_toast", "Показать уведомление в GUI.", {
    "message": _p("string", "Текст уведомления", required=True),
    "type":    _p("string", "Тип уведомления", enum=["info", "success", "warning", "error"]),
})

_register("gui_suggest", "Предложить действие пользователю через GUI.", {
    "text":   _p("string", "Текст предложения", required=True),
    "action": _p("string", "Действие при принятии"),
})


# ── Управление плагинами ──────────────────────────

_register("plugin_list", "Список всех загруженных плагинов: имя, описание, слой (base/extension).")

_register("plugin_create", "Создать плагин целиком (код за один вызов).", {
    "name":        _p("string", "Имя плагина (snake_case)", required=True),
    "description": _p("string", "Описание плагина", required=True),
    "args":        _p("object", "Словарь аргументов {имя: описание}", required=True),
    "code":        _p("string", "Полный Python-код функции run(**kwargs)", required=True),
    "access":      _p("object", "Допуск к сущностям {\"read\": [типы], \"write\": [типы]}; "
                                "вне списка мост отказывает, ключей и личных данных людей созданному плагину нет"),
})

_register("plugin_remove", "Удалить плагин: .py и .md файлы, выгрузить из памяти.", {
    "name": _p("string", "Имя плагина", required=True),
})

_register("plugin_quarantine_list", "Показать плагины в карантине (зона ожидания для недоделанных/сломанных плагинов).")

_register("plugin_quarantine_restore", "Восстановить плагин из карантина обратно в активные.", {
    "name": _p("string", "Имя плагина", required=True),
})

_register("plugin_source", "Просмотреть исходный код плагина с номерами строк.", {
    "name": _p("string", "Имя плагина", required=True),
})

_register("plugin_new", "Создать ШАБЛОН плагина (пустой run). Далее plugin_edit для написания кода.", {
    "name":        _p("string", "Имя плагина (snake_case)", required=True),
    "description": _p("string", "Описание плагина", required=True),
    "args":        _p("object", "Словарь аргументов {имя: описание}", required=True),
})

_register("plugin_edit", "Построчный редактор кода плагина. Автопроверка синтаксиса.", {
    "name":     _p("string",  "Имя плагина", required=True),
    "action":   _p("string",  "Действие", required=True, enum=["insert", "replace", "delete"]),
    "line":     _p("integer", "Номер строки", required=True),
    "end_line": _p("integer", "Конечная строка (для replace/delete)"),
    "content":  _p("string",  "Код для вставки/замены"),
})

_register("plugin_reset", "Сбросить extension-плагин к base-версии. Удаляет расширение, восстанавливает оригинал.", {
    "name": _p("string", "Имя плагина для сброса к base-версии", required=True),
})

_register(
    "plugin_validate",
    (
        "Проверить плагин без перезагрузки: синтаксис, дескрипторы, "
        "безопасность, сигнатура run()."
    ),
    {
    "name": _p("string", "Имя плагина для проверки", required=True),
    },
)

_register(
    "plugin_layers",
    (
        "Показать слои (base/extension) всех плагинов. Для каждого: текущий "
        "слой, наличие base и extension версий."
    ),
)

_register("channel_adapter_create",
          "Создать плагин-адаптер канала из спецификации. "
          "Генерирует CHANNEL_ADAPTER со всеми константами (CHANNEL_KEY/TYPE/TITLE/"
          "CATEGORY/ICON), классом адаптера, create_channel_adapter factory и "
          "stubs для fetch_events/execute. Применяется по запросам 'подключи мне X'.", {
    "name":             _p("string", "snake_case, начинается с 'channel_adapter_'", required=True),
    "channel_key":      _p("string", "'<type>:<variant>' — lowercase + подчёркивания + двоеточие", required=True),
    "channel_title":    _p("string", "Читаемое имя, напр. 'Mastodon (main)'", required=True),
    "channel_type":     _p("string", "Короткий тип, snake_case, напр. 'mastodon'", required=True),
    "channel_category": _p("string", "Категория: messaging/feeds/email/social/resources", required=True),
    "channel_icon":     _p("string", "Эмодзи", required=True),
    "description":      _p("string", "TOOL_DESCRIPTION плагина", required=True),
    "can_fetch":        _p("boolean", "Умеет читать события (default True)"),
    "can_send":         _p("boolean", "Умеет отправлять (default False)"),
    "needs_auth":       _p("boolean", "Нужна авторизация (default False)"),
    "tool_args":        _p("object",  "Аргументы run() одноразового вызова {имя: описание}"),
    "tags":             _p("array",   "Доп. теги, items=string", items={"type": "string"}),
    "fetch_body":       _p("string",  "Тело fetch_events(): собрать events / next_cursor"),
    "send_body":        _p("string",  "Тело execute('send'): выставить _send_result"),
    "instructions":     _p("string",  "TOOL_INSTRUCTIONS (короткая инструкция для модели)"),
    "instruction_md":   _p("string",  "Содержимое файла {name}.md (расширенная инструкция)"),
})


# ── Clarification (переспрашивание пользователя) ─────

_register("ask_user", "Задать вопрос пользователю и ДОЖДАТЬСЯ ответа. "
          "Используй при неоднозначности (несколько ящиков, нет данных) "
          "или для подтверждения деструктивных действий. "
          "НЕ используй если ответ очевиден из контекста.", {
    "question": _p("string", "Вопрос пользователю (конкретный, с контекстом)", required=True),
    "options":  _p("array",  "Варианты ответа (кнопки). Если есть — пользователь выбирает из них"),
    "default":  _p("string", "Ответ по умолчанию если пользователь не ответит"),
})


# ── Credential Store (зашифрованное хранилище) ─────

_register("credential_save", "Сохранить credential (логин/пароль/токен) для сервиса. Шифруется AES.", {
    "service":  _p(
        "string",
        (
            "Домен сервиса. Для email: ОБЯЗАТЕЛЬНО использовать домен из адреса "
            "(user@mail.ru → service='mail.ru', user@gmail.com → "
            "service='gmail.com'). Для сайтов: домен (например 'habr.com'). "
            "НЕ использовать общие имена вроде 'gmail', 'почта'."
        ),
        required=True,
    ),
    "username": _p("string", "Логин / имя пользователя / email"),
    "password": _p("string", "Пароль / токен / API-ключ"),
    "extra":    _p(
        "object",
        "Доп. данные (dict): login_procedure, verify_text, domain и т.д. "
        "Шаги login_procedure значений не хранят: text у шага type снимается, "
        "нераспознанное поле получает field='unknown'.",
    ),
})

_register(
    "credential_get",
    (
        "Получить credential по имени сервиса. Возвращает логин, notes, "
        "has_password и credential_ref. Значение (пароль) не возвращается "
        "никогда — модель получает только ссылку credential_ref, значение "
        "показывается владельцу отдельным путём мимо модели."
    ),
    {
        "service": _p("string", "Имя сервиса / домен", required=True),
    },
)

_register(
    "credential_list",
    "Список сохранённых сервисов пользователя (без паролей, только имена и "
    "метаданные): каждая запись несёт has_password и credential_ref.",
)

_register(
    "credential_list_by_service",
    (
        "Получить ВСЕ credentials для домена/сервиса (поиск по префиксу). "
        "Если на mail.ru 3 ящика — вернёт все 3. Значений не возвращает: "
        "каждая запись несёт has_password и credential_ref вместо пароля."
    ),
    {
        "domain": _p(
            "string",
            "Домен сервиса (например 'mail.ru'). Найдёт: mail.ru, mail.ru/<login>, mail.ru:<label>",
            required=True,
        ),
    },
)

_register("credential_delete", "Удалить credential сервиса.", {
    "service": _p("string", "Имя сервиса для удаления", required=True),
})

_register("credential_update", "Обновить credential: пароль, логин или extra.", {
    "service":  _p("string", "Имя сервиса", required=True),
    "password": _p("string", "Новый пароль"),
    "username": _p("string", "Новый логин"),
    "extra":    _p("object", "Обновить доп. данные (шаги login_procedure — без значений, как в credential_save)"),
})


# ── Resource Connector (проверка и подключение к ресурсам) ─────

_register(
    "resource_status",
    (
        "Статус ЛИЧНЫХ ресурсов пользователя (почта, соцсети, мессенджеры). "
        "Показывает какие ресурсы зарегистрированы, есть ли credentials. Без "
        "подключения — быстрая проверка. Первый шаг перед resource_fetch."
    ),
)

_register(
    "resource_check",
    (
        "Проверить доступность личного ресурса пользователя (почта, соцсеть). "
        "Открывает headless-браузер, определяет нужна ли авторизация. "
        "Управляет cookies и сессиями автоматически."
    ),
    {
    "url":   _p("string", "URL для проверки (например 'https://mail.google.com/mail/u/0/#inbox')"),
    "resource_id": _p("integer", "ID ресурса из resources, если не хочешь передавать URL"),
    "domain": _p("string", "Домен/ключ ресурса (например 'gmail.com', 'telegram')"),
    "access_point_id": _p("string", "Явный access point ID, если нужно проверить конкретный путь доступа"),
    "label": _p("string", "Человеческое название ресурса (например 'Gmail')"),
    },
)

_register(
    "resource_connect",
    (
        "Авторизоваться в личном ресурсе пользователя (почта, соцсеть). "
        "Автоматически: auto_login → vision AI login. Сохраняет cookies для "
        "следующих вызовов. Используй после resource_check если статус auth_required."
    ),
    {
    "url":                _p("string", "URL ресурса"),
    "resource_id":        _p("integer", "ID ресурса из resources, если URL нужно выбрать автоматически"),
    "domain":             _p("string", "Домен/ключ ресурса (например 'gmail.com', 'telegram')"),
    "access_point_id":    _p("string", "Явный access point ID для конкретного пути авторизации"),
    "credential_service": _p("string", "Ключ в credential store (например 'gmail.com')"),
    "label":              _p("string", "Человеческое название ресурса"),
    },
)

_register(
    "resource_fetch",
    (
        "Извлечь контент из ЛИЧНОГО ресурса пользователя (почта, соцсети, "
        "мессенджеры). Полный цикл: проверка → авторизация через vision AI → "
        "чтение. ⚠️ ВСЕГДА используй вместо web_browser для ресурсов с "
        "логином/аккаунтом."
    ),
    {
    "url":                _p("string", "URL для чтения (inbox_url)"),
    "resource_id":        _p("integer", "ID ресурса из resources, если URL нужно выбрать автоматически"),
    "domain":             _p("string", "Домен/ключ ресурса (например 'gmail.com', 'telegram')"),
    "access_point_id":    _p("string", "Явный access point ID для чтения через конкретный путь доступа"),
    "credential_service": _p("string", "Ключ в credential store"),
    "label":              _p("string", "Человеческое название"),
    "requires_auth":      _p("boolean", "Требует ли авторизацию (default: true)"),
    },
)

_register(
    "refresh_session_state",
    (
        "Явно обновить session_state для access point или личного ресурса. "
        "Полезно перед выбором пути доступа, после ручного логина или когда "
        "нужно перепроверить актуальность сессии без полного fetch."
    ),
    {
    "url":                _p("string", "URL ресурса, если нужен явный target"),
    "resource_id":        _p("integer", "ID ресурса из resources"),
    "domain":             _p("string", "Домен/ключ ресурса (например 'gmail.com', 'telegram')"),
    "access_point_id":    _p("string", "Явный access point ID для refresh конкретного пути доступа"),
    "credential_service": _p("string", "Ключ credential store, если нужно переопределить ресурсный default"),
    "label":              _p("string", "Человеческое название ресурса"),
    "requires_auth":      _p("boolean", "Требует ли ресурс авторизацию"),
    "account_username":   _p("string", "Логин конкретной учётки, если нужен account-specific access point"),
    "account_label":      _p("string", "Отображаемое имя учётки"),
    },
)

_register(
    "capability_list",
    (
        "Показать orchestration capabilities, доступные для ресурса или access point. "
        "Используй перед recipe_list или surface_detect, когда нужно понять "
        "канонические действия orchestrator слоя."
    ),
    {
    "resource_id":     _p("integer", "ID ресурса из resources"),
    "domain":          _p("string", "Домен/ключ ресурса (например 'gmail.com', 'telegram')"),
    "access_point_id": _p(
        "string",
        "Явный access point ID, если capabilities нужно смотреть для конкретного пути доступа",
    ),
    },
)

_register(
    "intent_execute",
    (
        "Выполнить общий RG-6 intent через capability graph: natural-language query → "
        "capability match → access-point ranking → recipe selection → execution. "
        "Используй для host/device/app goals вроде 'open notepad', когда user говорит естественным языком, "
        "а не называет уже готовый resource capability id."
    ),
    {
    "query": _p(
        "string",
        "Natural-language intent или alias (например 'открой блокнот', 'open notepad')",
        required=True,
    ),
    "goal": _p("string", "Alias для query; можно передать вместо query"),
    "runtime_args": _p(
        "object",
        "Runtime overrides для recipe step args. Значения перекрывают recipe_step.args",
    ),
    "dry_run": _p(
        "boolean",
        "Не выполнять recipe, а вернуть выбранный capability/recipe/fallbacks",
    ),
    },
)

_register(
    "capability_execute",
    (
        "Выполнить orchestration capability для ресурса через выбранный access point "
        "и текущий runtime ResourceConnector. "
        "Для поддерживаемых goals делегирует в check/connect/fetch/refresh или запускает "
        "step executor для recipes вроде list_users/submit_form. "
        "Для неподдерживаемых action-only recipes честно вернёт unsupported_execution "
        "с recipe и preflight observation вместо ложного успеха."
    ),
    {
    "url":                _p("string", "URL ресурса, если нужен явный target"),
    "resource_id":        _p("integer", "ID ресурса из resources"),
    "domain":             _p(
        "string", "Домен/ключ ресурса (например 'telegram', 'admin.example.com')",
    ),
    "access_point_id":    _p("string", "Явный access point ID"),
    "capability_id":      _p(
        "string",
        "ID orchestration capability (например 'read_page', 'open_dashboard', 'refresh_session')",
    ),
    "goal":               _p(
        "string", "Альтернативное имя goal/alias, если capability_id заранее неизвестен",
    ),
    "credential_service": _p(
        "string", "Ключ credential store, если нужно переопределить resource default",
    ),
    "label":              _p("string", "Человеческое название ресурса"),
    "requires_auth":      _p("boolean", "Требует ли ресурс авторизацию"),
    "account_username":   _p(
        "string", "Логин конкретной учётки для account-specific access point",
    ),
    "account_label":      _p("string", "Отображаемое имя учётки"),
    "input_data":         _p(
        "object",
        "Данные для step executor: поля формы, _submit_selector, _submit_text и другие runtime hints",
    ),
    "dry_run":            _p(
        "boolean",
        "Не выполнять runtime call, а только вернуть выбранный capability/recipe/execution plan",
    ),
    },
)

_register(
    "recipe_list",
    (
        "Показать детерминированные orchestration recipes для ресурса, access point или capability. "
        "Используй чтобы увидеть какой runtime plan будет выбран orchestrator слоем."
    ),
    {
    "resource_id":     _p("integer", "ID ресурса из resources"),
    "domain":          _p("string", "Домен/ключ ресурса (например 'gmail.com', 'telegram')"),
    "access_point_id": _p("string", "Явный access point ID"),
        "capability_id":   _p(
            "string",
            "Фильтр по capability (probe_session, connect_session, fetch_content, "
            "refresh_session)",
        ),
    },
)

_register(
    "navigator_apply",
    (
        "Применить strict navigation decision для observation packet и сохранить learned transition/recipe draft. "
        "Используй после capability_execute, когда execution.navigation_required=true и нужен controlled LLM fallback."
    ),
    {
    "url":                _p("string", "URL ресурса, если нужен явный target"),
    "resource_id":        _p("integer", "ID ресурса из resources"),
    "domain":             _p("string", "Домен/ключ ресурса (например 'telegram', 'admin.example.com')"),
    "access_point_id":    _p("string", "Явный access point ID"),
    "capability_id":      _p("string", "ID orchestration capability"),
    "goal":               _p("string", "Альтернативное имя goal/alias"),
    "credential_service": _p("string", "Ключ credential store"),
    "label":              _p("string", "Человеческое название ресурса"),
    "requires_auth":      _p("boolean", "Требует ли ресурс авторизацию"),
    "account_username":   _p("string", "Логин конкретной учётки"),
    "account_label":      _p("string", "Отображаемое имя учётки"),
    "observation":        _p("object", "Observation packet из surface_detect / capability_execute fallback"),
    "decision":           _p("object", "Strict JSON decision: surface_label, confidence, next_action, reason"),
    },
)

_register(
    "surface_detect",
    (
        "Сделать runtime probe и вернуть detected surface, observation packet и выбранный recipe. "
        "Это канонический observation-layer tool для resource orchestration."
    ),
    {
    "url":             _p("string", "URL ресурса, если нужен явный target"),
    "resource_id":     _p("integer", "ID ресурса из resources"),
    "domain":          _p("string", "Домен/ключ ресурса (например 'gmail.com', 'telegram')"),
    "access_point_id": _p("string", "Явный access point ID"),
    "label":           _p("string", "Человеческое название ресурса"),
    },
)


# ── User Profile (настройки пользователя) ──────────

_register("user_profile_set", "Установить настройки профиля пользователя (страна, код телефона, язык и т.д.). "
          "Используй чтобы сохранить предпочтения пользователя.", {
    "country":      _p("string", "Страна пользователя (например 'Россия', 'United States')"),
    "country_code": _p("string", "Код страны для телефона (например '+7', '+1')"),
    "locale":       _p("string", "Язык/локаль (например 'ru', 'en')"),
    "timezone":     _p("string", "Часовой пояс (например 'Europe/Moscow')"),
})


# ── Лента событий (Feed) ──────────────────────────

_register(
    "feed_read",
    (
        "Прочитать записи из ленты событий (activity feed). Показывает что "
        "происходило: рефлексии, задачи, ревью, дайджесты, чат-сообщения."
    ),
    {
    "limit":      _p("integer", "Количество записей (по умолчанию 20, макс 100)"),
    "before_id":  _p("integer", "Записи ДО этого ID (пагинация)"),
    "tags":       _p("array",   "Фильтр по тегам (AND-логика)", items={"type": "string"}),
    "hide_noise": _p("boolean", "Скрыть фоновый шум (rebalance, housekeep, прерванные)"),
    },
)

_register("feed_search", "Поиск по ленте событий: текст + теги.", {
    "query": _p("string", "Текстовый запрос (ищет в title + body)", required=True),
    "tags":  _p("array",  "Дополнительный фильтр по тегам (OR-логика)", items={"type": "string"}),
    "limit": _p("integer", "Макс. результатов (по умолчанию 20)"),
})

_register("feed_push", "Добавить запись в ленту событий.", {
    "event_type": _p("string", "Тип события (system, insight_saved, user_request и т.д.)", required=True),
    "title":      _p("string", "Заголовок записи", required=True),
    "body":       _p("string", "Тело записи"),
    "source":     _p("string", "Источник (по умолчанию 'agent')"),
})


# ── Мета-статус Koan ──────────────────────────────

_register(
    "koan_status",
    (
        "Полный статус Koan: текущая модель, режим рефлексий, баланс режимов, "
        "здоровье, токены, аптайм. Всё в одном месте."
    ),
)

_register("token_stats", "Статистика токенов LLM: по моделям, контекстам, стоимость. Краткая сводка использования.")

_register(
    "balance_info",
    (
        "Баланс фоновых режимов: веса, очереди, последний выбор. Для "
        "понимания как распределяется вычислительное время."
    ),
    {
    "verbose": _p("boolean", "Подробный вывод с полным состоянием каждого режима"),
    },
)


# ── Git (расширенные) ──────────────────────────────

_register("git_diff", "Показать git diff: изменения в рабочей директории или между коммитами.", {
    "path":   _p("string", "Путь к репозиторию (по умолчанию workspace)"),
    "staged": _p("boolean", "Показать только staged изменения (git diff --cached)"),
    "ref":    _p("string", "Сравнить с коммитом/веткой (например HEAD~3, main)"),
    "file":   _p("string", "Показать diff только для одного файла"),
})

_register("git_log", "История коммитов git с фильтрацией.", {
    "path":   _p("string", "Путь к репозиторию (по умолчанию workspace)"),
    "count":  _p("integer", "Количество коммитов (по умолчанию 20, макс 100)"),
    "author": _p("string", "Фильтр по автору"),
    "since":  _p("string", "Коммиты после даты (например '2 days ago', '2026-04-01')"),
    "file":   _p("string", "Только коммиты затрагивающие файл"),
    "oneline": _p("boolean", "Компактный формат: hash + message (по умолчанию true)"),
})

_register("git_branch", "Управление git-ветками: список, создание, переключение, удаление.", {
    "path":    _p("string", "Путь к репозиторию (по умолчанию workspace)"),
    "action":  _p("string", "Действие", enum=["list", "create", "switch", "delete"]),
    "name":    _p("string", "Имя ветки (для create/switch/delete)"),
})


# ── Тестирование ───────────────────────────────────

_register(
    "test_run",
    (
        "Запустить тесты (pytest) и получить структурированный результат: "
        "passed, failed, errors, время."
    ),
    {
    "path":    _p("string", "Путь к директории/файлу тестов (по умолчанию source/tests/)"),
    "pattern": _p("string", "Фильтр тестов (например '-k test_feed' или конкретный файл)"),
    "verbose": _p("boolean", "Подробный вывод (имена тестов)"),
    "failfast": _p("boolean", "Остановиться при первой ошибке (-x)"),
    },
)


# ── Сборка (Build) ─────────────────────────────────

_register(
    "build",
    (
        "Полный цикл сборки: остановить koan.exe → python build.py → "
        "запустить koan.exe. Один инструмент вместо трёх shell-команд."
    ),
    {
    "start": _p("boolean", "Запустить koan.exe после сборки (по умолчанию true)"),
    },
)


# ── Управление проектами ──────────────────────────

_register("project_list", "Список всех проектов в папке projects/ (исходники и билды).")

_register("project_info", "Информация о проекте: файлы, размер, README.", {
    "name": _p("string", "Имя проекта (папка в projects/)", required=True),
})

_register(
    "project_build",
    (
        "Пересобрать базовый проект собранного Koan (глаза, тело, граф ресурсов) из рабочей копии "
        "build/projects/<проект> и поставить сборку на место активной после проверки манифеста. "
        "Включённое тело на время замены закрывается и поднимается снова. Сборка, не прошедшая "
        "проверку, не ставится — работает прежняя."
    ),
    {
    "name": _p("string", "Имя базового проекта: eyes, body или resource-graph", required=True),
    },
)

_register(
    "project_reset",
    "Сбросить базовый проект собранного Koan к базовой сборке, которую положила сборка Koan.",
    {
    "name": _p("string", "Имя базового проекта: eyes, body или resource-graph", required=True),
    },
)


# ── Скиллы (паттерны задач) — схемы ───────────────

_register("skill_list", "Список скиллов / паттернов задач.", {
    "skill_type": _p("string", "Фильтр по типу скилла"),
})

_register("skill_get", "Получить скилл по ID.", {
    "id": _p("integer", "ID скилла", required=True),
})

_register("skill_stats", "Статистика скиллов: количество, использование, успешность.")


# ── ToolGuard — схемы ─────────────────────────────

_register(
    "tool_guard_status",
    (
        "Статус ToolGuard: отключённые инструменты, статистика ошибок, "
        "таймауты, топ по вызовам."
    ),
)

_register("tool_guard_reset", "Сбросить circuit breaker для инструмента или всех.", {
    "tool": _p("string", "Имя инструмента для сброса"),
    "all":  _p("boolean", "Сбросить все отключённые инструменты"),
})


# ── World model — autonomy высокоуровневый слой ───

_register(
    "world_context_for",
    (
        "Прочитать модель мира под запрос: возвращает компактную выжимку "
        "WORLD FACTS / RECENT EPISODES / INVENTORY + список world_fact_ids. "
        "Вызывай ПЕРЕД действиями вида 'запусти/открой/проверь X'. "
        "Возвращённые fact_ids передавай в metadata.used_world_fact_ids "
        "или вызови world_fact_record_use(fact_ids) для фиксации reuse-сигнала."
    ),
    {
        "query":         _p("string",  "Что ищем (тема, объект, действие)", required=True),
        "budget_tokens": _p("integer", "Бюджет токенов выжимки (default 2000)"),
    },
)

_register(
    "world_facts_about",
    "Все world_facts про subject. Сортировка по confidence × use_count.",
    {
        "subject": _p("string",  "Subject факта (user, topic:movies, inventory_item:vscode)", required=True),
        "limit":   _p("integer", "Макс число фактов (default 12)"),
    },
)

_register(
    "episodes_for_subject",
    "Эпизоды, в которых упоминался subject. По умолчанию свежие первыми.",
    {
        "subject":     _p("string",  "Subject (текст для поиска по summary/title)", required=True),
        "limit":       _p("integer", "Макс число эпизодов (default 5)"),
        "recent_only": _p("boolean", "Только свежие, новые сначала (default true)"),
    },
)

_register(
    "inventory_lookup",
    "Поиск по inventory_item: приложения, устройства, ресурсы. Топ по seen_count.",
    {
        "query": _p("string",  "Что ищем (label, kind, dedup_key)", required=True),
        "limit": _p("integer", "Макс число элементов (default 8)"),
    },
)

_register(
    "world_fact_record_use",
    (
        "Зафиксировать reuse-сигнал для использованных world_facts. "
        "Защищает их от housekeep-decay."
    ),
    {
        "fact_ids": _p("array", "ID фактов, использованных в финальном ответе",
                       required=True, items={"type": "integer"}),
    },
)

_register(
    "curiosity_propose",
    (
        "Добавить кандидата в очередь любопытства. Используй когда видишь, "
        "что у Коана нет факта, который бы пригодился для решения."
    ),
    {
        "subject":  _p("string", "Subject пробела (user, topic:movies, ...)", required=True),
        "gap_kind": _p("string", "Тип пробела (missing_preference, unverified_inventory, ...)", required=True),
        "reason":   _p("string", "Почему этот gap важен"),
        "score":    _p("number", "Оценка важности 0..1 (default 0.5)"),
    },
)

_register(
    "person_search",
    "Поиск person_profile по dedicated FTS projection person_search: alias, redacted identifier, summary.",
    {
        "query": _p("string", "Строка поиска по display_name, alias или value_redacted", required=True),
        "limit": _p("integer", "Макс число результатов (default 8)"),
    },
)

_register(
    "person_get",
    "Карточка персоны по person_id: профиль, identifiers и число связанных episodes.",
    {
        "person_id": _p("string", "ID person_profile", required=True),
    },
)

_register(
    "person_context_for",
    "Компактный person_context_fragment.v1: relationship facts, recent safe context including Telegram evidence, open asks, and uncertainty. Suppresses message bodies/details for blacklisted persons. If query is ambiguous, creates user_requests disambiguation and returns person_disambiguation_required instead of choosing a candidate.",
    {
        "person": _p("string", "person_id или поисковый запрос", required=True),
        "budget_tokens": _p("integer", "Бюджет токенов выжимки (default 1500)"),
    },
)

_register(
    "person_episodes",
    "Топ эпизодов для персоны по relevance_score с ролью и summary/body episode.",
    {
        "person_id": _p("string", "ID person_profile", required=True),
        "since": _p("string", "Нижняя граница ts_end ISO-8601"),
        "limit": _p("integer", "Макс число эпизодов (default 20)"),
    },
)

_register(
    "person_explain",
    "Объяснить, на чём основаны identity_confidence и importance у персоны.",
    {
        "person_id": _p("string", "ID person_profile", required=True),
    },
)


# ── Каналы (Phase 6) ───────────────────────────────

_register(
    "add_email_channel",
    (
        "Safely connect a read-only email channel. Prefer secrets_ref="
        "'credential_ref:<account>' when the secret is already in the vault "
        "('credential:<account>' is accepted as a legacy alias). "
        "If a one-shot app_password is provided, the tool immediately stores "
        "it in CredentialStore and returns only sanitized status fields."
    ),
    {
        "account": _p("string", "Email account to connect, e.g. user@mail.ru", required=True),
        "secrets_ref": _p(
            "string",
            "Optional credential reference, e.g. credential_ref:user@mail.ru "
            "('credential:user@mail.ru' accepted as legacy).",
        ),
        "app_password": _p(
            "string",
            "Optional one-shot IMAP app password, and the LESS preferred of the two entries: "
            "by the time you put a value here it has already passed through your context. "
            "Prefer secrets_ref whenever the secret is already in the vault. Use "
            "app_password only for a value the user has just typed to you, once; do not "
            "echo it afterwards and do not pass it to any other tool.",
        ),
        "channel_key": _p("string", "Optional explicit channel key; default email:<account>"),
        "title": _p("string", "Display title; default Email"),
    },
)

_register(
    "channel_send",
    (
        "Отправить сообщение в канал (gui, telegram, max, ...). Telegram-путь "
        "идёт через GraphGateway → plugin:telegram_monitor; gui — через "
        "ChannelRegistry. Возвращает {success, channel, message_id}."
    ),
    {
        "channel":    _p("string", "Имя канала (gui, telegram, ...)", required=True),
        "text":       _p("string", "Текст сообщения", required=True),
        "channel_id": _p("string", "ID конкретного диалога (chat_id для telegram, user-id для gui)"),
        "reply_to":   _p("string", "ID исходного сообщения для reply"),
    },
)

_register(
    "channel_read",
    (
        "Прочитать последние входящие сообщения канала из общего "
        "ChannelHistoryBuffer. Возвращает {success, channel, count, messages}."
    ),
    {
        "channel":    _p("string", "Имя канала (gui, telegram, ...)", required=True),
        "channel_id": _p("string", "Фильтр по конкретному диалогу (пусто = все диалоги канала)"),
        "limit":      _p("integer", "Максимум сообщений (default 20, max 200)"),
    },
)


# BUILTIN_TOOL_SCHEMAS — удобный именованный экспорт (псевдоним TOOL_SCHEMAS)
BUILTIN_TOOL_SCHEMAS: Dict[str, dict] = TOOL_SCHEMAS


# ════════════════════════════════════════════════════
#  Публичные функции
# ════════════════════════════════════════════════════

def get_all_schemas() -> Dict[str, dict]:
    """Все схемы инструментов: {name: ollama_tool_schema}."""
    return TOOL_SCHEMAS


def _body_request_schema() -> dict:
    from body_bridge import schema
    return schema()


# Schemas built when the tools are given out, for tools whose operations are found at run time.
DYNAMIC_SCHEMAS: Dict[str, Callable[[], dict]] = {"body_request": _body_request_schema}


def _current(name: str) -> dict:
    provider = DYNAMIC_SCHEMAS.get(name)
    if provider is not None:
        try:
            return provider()
        except Exception:
            pass
    return TOOL_SCHEMAS[name]


def get_ollama_tools(tool_names: Optional[List[str]] = None) -> List[dict]:
    """Список схем в формате Ollama tools[] для /api/chat.

    Args:
        tool_names: фильтр по именам (None = все инструменты)

    Returns:
        Список dict'ов для параметра tools в Ollama /api/chat
    """
    if tool_names is None:
        return [_current(name) for name in TOOL_SCHEMAS]
    return [_current(name) for name in tool_names if name in TOOL_SCHEMAS]


def get_description(name: str) -> Optional[str]:
    """Текстовое описание инструмента из схемы (для обратной совместимости)."""
    schema = TOOL_SCHEMAS.get(name)
    if not schema:
        return None
    func = schema["function"]
    desc = func["description"]
    params = func.get("parameters", {}).get("properties", {})
    required = set(func.get("parameters", {}).get("required", []))
    if params:
        parts = []
        for pname, pdef in params.items():
            ptype = pdef.get("type", "")
            opt = "" if pname in required else "?"
            type_hint = f": {ptype}" if ptype and ptype != "string" else ""
            parts.append(f"{pname}{opt}{type_hint}")
        desc += f" ({', '.join(parts)})"
    return desc


def get_all_descriptions() -> Dict[str, str]:
    """Все текстовые описания инструментов из схем.

    Формат совместим с прежним _get_all_descriptions().
    """
    return {name: get_description(name) for name in TOOL_SCHEMAS}  # type: ignore[misc]
