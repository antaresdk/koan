import gzip
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from http.cookiejar import Cookie, MozillaCookieJar
from pathlib import Path


TOOL_NAME = "web_fetch"
TOOL_DESCRIPTION = (
    "Скачивает содержимое веб-страницы по URL и возвращает чистый текст без "
    "HTML-тегов. Поддерживает cookies из браузера для доступа к авторизованным "
    "страницам."
)
TOOL_ARGS = {
    "url": "URL веб-страницы для скачивания",
    "max_length": "Максимальное количество символов в результате (по умолчанию 5000)",
    "use_cookies": (
        "Использовать cookies из web_browser для авторизованного доступа "
        "(true/false, по умолчанию false)"
    ),
}
TOOL_TAGS = ["fetch", "скачать", "web", "страница", "url", "text", "extract", "контент"]


_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Теги, содержимое которых пропускаем
_SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "nav", "footer", "header"}


def _load_browser_cookies(url):
    """Загрузить cookies из state.json (сохранённый Playwright BrowserContext).

    state.json создаётся плагином web_browser при каждом сохранении состояния.
    Формат: {"cookies": [{"name":..., "value":..., "domain":..., "path":...}, ...], ...}

    Возвращает urllib.request.HTTPCookieProcessor или None.
    """
    # Ищем state.json рядом: _plugins/../_browser/state.json
    state_paths = [
        Path(__file__).parent.parent / "_browser" / "state.json",
    ]
    # Также проверяем стандартный путь для build/projects/_browser/
    if hasattr(os, "environ"):
        for base in [Path.cwd(), Path(__file__).parent]:
            candidate = base / "projects" / "_browser" / "state.json"
            if candidate not in state_paths:
                state_paths.append(candidate)

    state_file = None
    for p in state_paths:
        if p.exists():
            state_file = p
            break

    if not state_file:
        return None

    try:
        with open(state_file, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        return None

    cookies_data = state.get("cookies", [])
    if not cookies_data:
        return None

    # Определяем домен из URL для фильтрации
    try:
        parsed = urllib.parse.urlparse(url)
        target_domain = parsed.hostname or ""
    except Exception:
        target_domain = ""

    jar = MozillaCookieJar()
    loaded = 0

    for c in cookies_data:
        c_domain = c.get("domain", "")
        # Фильтруем: только cookies для целевого домена
        if target_domain:
            clean_cd = c_domain.lstrip(".")
            if not (target_domain == clean_cd or target_domain.endswith("." + clean_cd)):
                continue

        try:
            cookie = Cookie(
                version=0,
                name=c.get("name", ""),
                value=c.get("value", ""),
                port=None,
                port_specified=False,
                domain=c_domain,
                domain_specified=bool(c_domain),
                domain_initial_dot=c_domain.startswith("."),
                path=c.get("path", "/"),
                path_specified=bool(c.get("path")),
                secure=c.get("secure", False),
                expires=int(c.get("expires", 0)) if c.get("expires", 0) > 0 else None,
                discard=c.get("expires", 0) <= 0,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": str(c.get("httpOnly", False))},
            )
            jar.set_cookie(cookie)
            loaded += 1
        except Exception:
            continue

    if loaded == 0:
        return None

    return urllib.request.HTTPCookieProcessor(jar)


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in _SKIP_TAGS:
            self._skip_depth += 1
        if tag.lower() in ("p", "br", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "td", "th"):
            self._parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)

    def handle_data(self, data):
        if self._skip_depth == 0:
            text = data.strip()
            if text:
                self._parts.append(text)

    def get_text(self):
        raw = " ".join(self._parts)
        raw = re.sub(r'\n\s*\n+', '\n\n', raw)
        raw = re.sub(r' +', ' ', raw)
        return raw.strip()


def _fetch_url(url, timeout=15, cookie_processor=None):
    """Скачать страницу, обработав gzip/кодировки.

    Если передан cookie_processor — использует cookies для авторизации.
    """
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "ru,en;q=0.9",
        },
    )

    if cookie_processor:
        opener = urllib.request.build_opener(cookie_processor)
        resp = opener.open(req, timeout=timeout)
    else:
        resp = urllib.request.urlopen(req, timeout=timeout)
    data = resp.read()

    # Декомпрессия gzip
    encoding = resp.headers.get("Content-Encoding", "")
    if encoding == "gzip" or (data[:2] == b'\x1f\x8b'):
        try:
            data = gzip.decompress(data)
        except Exception:
            try:
                buf = io.BytesIO(data)
                with gzip.GzipFile(fileobj=buf) as f:
                    data = f.read()
            except Exception:
                pass

    # Определение кодировки
    charset = None
    ct = resp.headers.get("Content-Type", "")
    m = re.search(r'charset=([^\s;]+)', ct, re.IGNORECASE)
    if m:
        charset = m.group(1).strip('"\'')

    for enc in [charset, "utf-8", "cp1251", "latin-1"]:
        if not enc:
            continue
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue

    return data.decode("utf-8", errors="replace")


def run(**kwargs) -> dict:
    try:
        url = kwargs.get("url", "").strip()
        max_length = int(kwargs.get("max_length", 5000))
        use_cookies = str(kwargs.get("use_cookies", "false")).lower() in ("true", "1", "yes")

        if not url:
            return {"success": False, "error": "URL не указан"}

        # Кодируем нелатинские символы (кириллица и др.) в URL
        try:
            parts = urllib.parse.urlsplit(url)
            # Кодируем path и query, сохраняя уже закодированные %XX
            encoded_path = urllib.parse.quote(parts.path, safe='/:@!$&\'()*+,;=-._~')
            encoded_query = urllib.parse.quote(parts.query, safe='/:@!$&\'()*+,;=-._~?=')
            url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, encoded_path, encoded_query, parts.fragment))
        except Exception:
            pass

        # Загрузка cookies из browser state если запрошено
        cookie_processor = None
        if use_cookies:
            cookie_processor = _load_browser_cookies(url)

        html = _fetch_url(url, cookie_processor=cookie_processor)

        parser = TextExtractor()
        try:
            parser.feed(html)
        except Exception:
            pass

        text = parser.get_text()

        if len(text) > max_length:
            text = text[:max_length].rstrip() + "..."

        result = {
            "success": True,
            "content": text,
            "url": url,
            "length": len(text),
        }
        if use_cookies:
            result["cookies_used"] = cookie_processor is not None

        return result
    except urllib.error.HTTPError as e:
        return {"success": False, "error": f"HTTP {e.code}: {e.reason}", "url": url}
    except urllib.error.URLError as e:
        return {"success": False, "error": f"URL error: {e.reason}", "url": url}
    except Exception as e:
        return {"success": False, "error": f"{type(e).__name__}: {str(e)[:300]}", "url": url}
