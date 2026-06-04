# Плагин web_browser

Полноценный веб-браузер через Playwright (headless Chromium). Позволяет открывать страницы, читать текст, кликать, вводить текст, делать скриншоты, выполнять JavaScript и управлять cookies. Браузер сохраняет состояние (cookies, localStorage) между вызовами.

⚠️ **НЕ используй web_browser для личных ресурсов пользователя** (почта, соцсети, мессенджеры и любые сайты где нужно логиниться в аккаунт пользователя). Для них используй `resource_fetch` — он автоматически управляет авторизацией через vision AI, сохраняет cookies между сессиями. web_browser — для общего веб-сёрфинга и сайтов без авторизации.

## Действия (action)

| Действие | Описание | Обязательные аргументы |
|----------|----------|----------------------|
| `open` | Открыть URL в браузере | `url` |
| `read` | Прочитать текст страницы | — (опционально `selector`) |
| `click` | Кликнуть элемент | `selector` |
| `type` | Ввести текст в поле | `selector`, `text` |
| `press` | Нажать клавишу | `text` (имя клавиши) |
| `screenshot` | Сделать скриншот | — (опционально `path`) |
| `scan` | Прокрутить страницу и снять скриншот каждого экрана | — (опц. `max_screens`) |
| `evaluate` | Выполнить JavaScript | `script` |
| `extract_feed` | Универсальный экстрактор контента | — |
| `wait` | Ждать появления элемента | `selector` |
| `cookies` | Получить cookies страницы | — |
| `navigate` | Навигация: back/forward/reload | `direction` |
| `import_cookies` | Импорт cookies из Chrome/Edge | `url` или `service` |
| `save_login` | Сохранить процедуру входа | — (опц. `service`, `verify_text`) |
| `auto_login` | Автоматический вход | `url` |
| `close` | Закрыть браузер | — |

## Параметры

- `action` (строка, обязательный) — действие (см. таблицу выше)
- `url` (строка) — URL страницы (https:// добавляется автоматически)
- `selector` (строка) — CSS-селектор элемента (#id, .class, tag, [attr])
- `text` (строка) — текст для ввода (action=type) или клавиша (action=press)
- `path` (строка) — путь для скриншота (по умолчанию auto)
- `script` (строка) — JavaScript код (action=evaluate)
- `direction` (строка) — back/forward/reload (action=navigate)
- `timeout` (число) — таймаут в секундах (по умолчанию 30)
- `max_length` (число) — максимум символов при чтении (по умолчанию 10000)
- `full_page` (true/false) — скриншот всей страницы (по умолчанию false)
- `wait_for` (строка) — ожидание при open: load/domcontentloaded/networkidle
- `headless` (true/false) — режим без окна (по умолчанию true)
- `service` (строка) — имя сервиса в credential store (save_login)
- `verify_text` (строка) — текст подтверждения входа (save_login)
- `browser` (строка) — браузер для импорта cookies: chrome/edge (import_cookies, по умолчанию chrome)

## Примеры

### Открыть страницу и прочитать текст
```json
{"tool": "plugin:web_browser", "args": {"action": "open", "url": "https://habr.com/ru/articles/123456"}}
```
```json
{"tool": "plugin:web_browser", "args": {"action": "read"}}
```

### Прочитать конкретный блок
```json
{"tool": "plugin:web_browser", "args": {"action": "read", "selector": "article.post-body"}}
```

### Заполнить форму поиска
```json
{"tool": "plugin:web_browser", "args": {"action": "open", "url": "https://google.com"}}
```
```json
{"tool": "plugin:web_browser", "args": {"action": "type", "selector": "textarea[name=q]", "text": "Playwright Python"}}
```
```json
{"tool": "plugin:web_browser", "args": {"action": "click", "selector": "input[type=submit]"}}
```

### Скриншот страницы
```json
{"tool": "plugin:web_browser", "args": {"action": "screenshot", "full_page": "true"}}
```

### Выполнить JavaScript
```json
{"tool": "plugin:web_browser", "args": {"action": "evaluate", "script": "document.querySelectorAll('a').length"}}
```

### Логин на сайте (credentials через Koan bridge)
Koan может использовать `credential_get` для получения паролей, затем вводить их через `type`:
```json
{"tool": "plugin:web_browser", "args": {"action": "open", "url": "https://site.com/login"}}
```
```json
{"tool": "plugin:web_browser", "args": {"action": "type", "selector": "#username", "text": "myuser"}}
```
```json
{"tool": "plugin:web_browser", "args": {"action": "type", "selector": "#password", "text": "mypassword"}}
```
```json
{"tool": "plugin:web_browser", "args": {"action": "click", "selector": "button[type=submit]"}}
```

### Закрыть браузер
```json
{"tool": "plugin:web_browser", "args": {"action": "close"}}
```

## Поведение

- **Персистентность**: Cookies и localStorage сохраняются в `_browser/state.json` между вызовами
- **Один браузер**: Все вызовы используют одну вкладку. При ошибке браузер автоматически пересоздаётся
- **Thread-safe**: Все операции под блокировкой (`threading.Lock`)
- **Умное чтение**: При `read` без `selector` ищет: article → main → [role=main] → #content → body
- **Anti-detection**: User-Agent и настройки имитируют реальный браузер

## Зависимости

```bash
pip install playwright
playwright install chromium
```

## Хранение данных

- `_browser/state.json` — cookies и localStorage
- `_browser/screenshot_*.png` — скриншоты (при action=screenshot без path)

## Управление сессиями

### Импорт cookies из Chrome/Edge (самый быстрый способ)

Если пользователь уже залогинен в Chrome/Edge — импортируй его cookies:

```json
{"tool": "plugin:web_browser", "args": {"action": "import_cookies", "url": "https://mail.ru", "browser": "chrome"}}
```

После импорта cookies можно сразу читать авторизованный контент:

```json
{"tool": "plugin:web_browser", "args": {"action": "extract_feed"}}
```

### Автоматический вход (если cookies истекли)

```json
{"tool": "plugin:web_browser", "args": {"action": "auto_login", "url": "https://mail.ru"}}
```

При обнаружении captcha/2FA вернётся `needs_human: true` с подробными инструкциями.

### Сохранение процедуры входа (после ручного логина)

```json
{"tool": "plugin:web_browser", "args": {"action": "save_login", "verify_text": "Входящие"}}
```

### Рекомендуемый порядок действий для авторизованного контента

1. **import_cookies** — попробовать использовать cookies из Chrome
2. **extract_feed** / **read** — прочитать контент
3. Если auth_state = "login_page" → **auto_login** (воспроизведёт сохранённую процедуру)
4. Если captcha/2FA → переключить headless=false, показать скриншот пользователю
5. После успешного входа → **save_login** (обновить процедуру)

### Captcha и 2FA

auto_login автоматически определяет captcha и 2FA по визуальным признакам.
При обнаружении возвращает:
- `needs_human: true`
- `obstacle: "captcha"` или `"2fa"`
- `hint` с пошаговой инструкцией

Алгоритм обработки:
1. Перезапустить в видимом режиме: `headless=false`
2. Сделать скриншот: `action=screenshot`
3. Показать пользователю, попросить решить
4. Ввести ответ: `action=type` + `action=press text=Enter`
5. Проверить вход: `action=read`
