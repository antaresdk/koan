# Плагин web_search

Поиск в интернете через DuckDuckGo. Возвращает результаты поиска без необходимости API-ключей.

## Аргументы

- `query` (строка, обязательный) — поисковый запрос
- `max_results` (число, по умолчанию 8, макс. 20) — количество результатов
- `region` (строка, по умолчанию `ru-ru`) — регион поиска. Примеры: `us-en`, `wt-wt` (все)

## Примеры

### Простой поиск

```json
{"tool": "plugin:web_search", "args": {"query": "Python asyncio tutorial"}}
```

### Поиск с регионом

```json
{"tool": "plugin:web_search", "args": {"query": "best LLM models 2026", "region": "us-en", "max_results": "5"}}
```

## Возвращает

- `success` (bool) — успешность
- `query` (строка) — поисковый запрос
- `count` (число) — количество найденных результатов
- `method` (строка) — использованный метод (`ddgs` или `lite-html`)
- `results` — массив объектов:
  - `title` — заголовок
  - `url` — ссылка
  - `snippet` — описание/сниппет

## Типичный сценарий: поиск + чтение

1. `plugin:web_search(query="...")` — найти релевантные ссылки
2. `plugin:web_fetch(url="...")` — прочитать нужную страницу

## Зависимости

- `ddgs` (основной метод — DuckDuckGo Search API, обходит капчу)
- `requests` + `beautifulsoup4` (запасной метод — HTML Lite парсинг)
