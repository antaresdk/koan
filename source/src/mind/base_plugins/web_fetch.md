# Плагин web_fetch

Загружает веб-страницу и возвращает чистый текст. Умный парсинг: удаляет скрипты, стили, навигацию, извлекает основной контент. Поддерживает cookies из web_browser для авторизованного доступа. Опционально рендерит JS-страницы через headless-браузер.

## Аргументы

- `url` (строка, обязательный) — адрес страницы (https:// добавляется автоматически)
- `max_length` (число, по умолчанию 10000) — максимум символов в результате
- `render` (true/false, по умолчанию false) — рендерить JS через Playwright (для SPA/React)
- `selector` (строка, опционально) — CSS-селектор для извлечения конкретного блока (например `article`, `#content`, `.post-body`)
- `timeout` (число, по умолчанию 30) — таймаут в секундах
- `headers` (JSON-строка, опционально) — дополнительные HTTP-заголовки
- `use_cookies` (true/false, по умолчанию false) — использовать cookies из web_browser для авторизованного доступа

## Примеры

### Простой запрос

```json
{"tool": "plugin:web_fetch", "args": {"url": "https://example.com"}}
```

### С CSS-селектором (только статья)

```json
{"tool": "plugin:web_fetch", "args": {"url": "https://habr.com/ru/articles/123", "selector": "article"}}
```

### С JS-рендерингом (SPA)

```json
{"tool": "plugin:web_fetch", "args": {"url": "https://spa-app.com", "render": "true"}}
```

### С cookies (авторизованный доступ)

```json
{"tool": "plugin:web_fetch", "args": {"url": "https://mail.ru/api/messages", "use_cookies": "true"}}
```

Cookies загружаются из `_browser/state.json` — файл создаётся плагином web_browser.
Сначала нужно залогиниться через web_browser (import_cookies или auto_login).

## Возвращает

- `success` (bool) — успешность
- `url` (строка) — фактический URL (после редиректов)
- `result` (строка) — чистый текст без HTML
- `length` (число) — длина текста
- `truncated` (bool) — был ли текст обрезан
- `rendered` (bool) — использовался ли JS-рендеринг
- `cookies_used` (bool) — были ли применены cookies (при use_cookies=true)
- `warning` (строка, опционально) — предупреждение (напр. Playwright не установлен)

## Зависимости

- **Обязательно**: `requests`, `beautifulsoup4` (pip install beautifulsoup4)
- **Для render=true**: `playwright` (pip install playwright && playwright install chromium)

## Логика извлечения контента

1. Удаляет script, style, noscript, svg, iframe, hidden-элементы
2. Ищет основной контент: `<article>`, `<main>`, `[role=main]`, `#content`
3. Если найден — возвращает только его, иначе — весь текст страницы
4. CSS-селектор (`selector`) имеет приоритет над автоопределением
