import re
import urllib.parse


TOOL_NAME = "web_search"
TOOL_DESCRIPTION = (
    "Поиск в интернете через DuckDuckGo. Возвращает список результатов "
    "с заголовками, ссылками и описаниями. Не требует API-ключей."
)
TOOL_ARGS = {
    "query": "Поисковый запрос (обязательный)",
    "max_results": "Максимальное количество результатов (по умолчанию 8, макс. 20)",
    "region": "Регион поиска (по умолчанию 'ru-ru'). Примеры: 'us-en', 'wt-wt' (весь мир)",
}
TOOL_TAGS = ["search", "поиск", "duckduckgo", "web", "интернет", "найти", "google", "query"]


# ---------------------------------------------------------------------------
#  Метод 1 (основной): пакет duckduckgo-search  (pip install duckduckgo-search)
#  Использует внутренний API DDG, обходит капчу HTML-версии.
# ---------------------------------------------------------------------------

def _search_ddgs(query: str, max_results: int, region: str) -> list:
    """Поиск через пакет ddgs (DuckDuckGo Search)."""
    try:
        from ddgs import DDGS                     # новое имя пакета (v9+)
    except ImportError:
        from duckduckgo_search import DDGS        # старое имя (fallback)

    results_raw = DDGS().text(query, region=region, max_results=max_results)

    results = []
    for item in results_raw:
        title = (item.get("title") or "").strip()
        url = (item.get("href") or "").strip()
        snippet = (item.get("body") or "").strip()
        if title and url:
            results.append({"title": title, "url": url, "snippet": snippet})
    return results


# ---------------------------------------------------------------------------
#  Метод 2 (запасной): DuckDuckGo Lite HTML
#  lite.duckduckgo.com реже блокирует, чем html.duckduckgo.com
# ---------------------------------------------------------------------------

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _attr_as_str(value) -> str:
    """Normalize BeautifulSoup attribute values to plain strings."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(str(part) for part in value)
    return str(value)


def _search_ddg_lite(query: str, max_results: int, region: str) -> list:
    """Запасной метод: парсинг DuckDuckGo Lite HTML."""
    import requests

    url = "https://lite.duckduckgo.com/lite/"
    data = {"q": query, "kl": region}
    headers = {
        "User-Agent": _USER_AGENT,
        "Referer": "https://lite.duckduckgo.com/",
        "Content-Type": "application/x-www-form-urlencoded",
    }

    try:
        resp = requests.post(url, data=data, headers=headers, timeout=15)
    except requests.exceptions.SSLError:
        try:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        except Exception:
            pass
        resp = requests.post(url, data=data, headers=headers, timeout=15, verify=False)
    resp.raise_for_status()
    html = resp.text

    results = []

    # DuckDuckGo Lite использует таблицу:
    #   <a rel="nofollow" href="URL" class='result-link'>Title</a>
    #   <td class="result-snippet">Snippet</td>
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")

        # Lite версия: ссылки с class="result-link"
        for link_tag in soup.select("a.result-link"):
            href = _attr_as_str(link_tag.get("href"))
            title = link_tag.get_text(strip=True)

            # Извлекаем реальный URL из uddg-прокси
            if "uddg=" in href:
                m = re.search(r"uddg=([^&]+)", href)
                if m:
                    href = urllib.parse.unquote(m.group(1))

            if not title or not href or href.startswith("/"):
                continue

            # Сниппет: следующий <td class="result-snippet"> в том же ряду
            snippet = ""
            snippet_td = link_tag.find_parent("tr")
            if snippet_td:
                next_tr = snippet_td.find_next_sibling("tr")
                if next_tr:
                    snip_el = next_tr.select_one("td.result-snippet")
                    if snip_el:
                        snippet = snip_el.get_text(strip=True)

            results.append({"title": title, "url": href, "snippet": snippet})
            if len(results) >= max_results:
                break

        # Fallback: если result-link не сработал, попробуем result__a (html версия)
        if not results:
            for item in soup.select(".result"):
                link_tag = item.select_one("a.result__a")
                snippet_tag = item.select_one(".result__snippet")
                if not link_tag:
                    continue
                href = _attr_as_str(link_tag.get("href"))
                if "uddg=" in href:
                    m = re.search(r"uddg=([^&]+)", href)
                    if m:
                        href = urllib.parse.unquote(m.group(1))
                title = link_tag.get_text(strip=True)
                snippet = snippet_tag.get_text(strip=True) if snippet_tag else ""
                if title and href and not href.startswith("/"):
                    results.append({"title": title, "url": href, "snippet": snippet})
                    if len(results) >= max_results:
                        break

    except ImportError:
        # Без bs4 — regex
        pattern = r'class=["\']result-link["\'][^>]*href="([^"]+)"[^>]*>([^<]+)</a>'
        for match in re.finditer(pattern, html):
            href, title = match.group(1), match.group(2).strip()
            if "uddg=" in href:
                m = re.search(r"uddg=([^&]+)", href)
                if m:
                    href = urllib.parse.unquote(m.group(1))
            if title and href and not href.startswith("/"):
                results.append({"title": title, "url": href, "snippet": ""})
                if len(results) >= max_results:
                    break

    return results


# ---------------------------------------------------------------------------
#  run()  —  пробует DDGS, при ошибке — HTML Lite
# ---------------------------------------------------------------------------

def run(**kwargs) -> dict:
    try:
        query = kwargs.get("query", "").strip()
        max_results = min(int(kwargs.get("max_results", 8)), 20)
        region = kwargs.get("region", "ru-ru").strip()

        if not query:
            return {"success": False, "error": "Поисковый запрос (query) не указан"}

        results = []
        method = "ddgs"

        # 1) Основной метод: duckduckgo-search
        try:
            results = _search_ddgs(query, max_results, region)
        except ImportError:
            method = "lite-html"
            results = _search_ddg_lite(query, max_results, region)
        except Exception:
            # DDGS упал (rate-limit, сетевая ошибка) — пробуем HTML
            method = "lite-html"
            try:
                results = _search_ddg_lite(query, max_results, region)
            except Exception:
                pass  # оба метода не сработали

        if not results:
            return {
                "success": True,
                "query": query,
                "count": 0,
                "results": [],
                "note": "Результатов не найдено. Попробуй другой запрос или регион 'wt-wt'.",
            }

        return {
            "success": True,
            "query": query,
            "count": len(results),
            "results": results,
            "method": method,
        }

    except Exception as e:
        return {"success": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}
