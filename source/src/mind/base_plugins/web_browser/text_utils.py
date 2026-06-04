"""web_browser.text_utils — text extraction and URL helpers.

Pure functions, no dependencies on web_browser globals.
"""

import re


def _clean_text(html_text: str) -> str:
    """Очистить текст от лишних пробелов и переводов строк."""
    text = re.sub(r'\s+', ' ', html_text or "")
    text = re.sub(r'\n\s*\n+', '\n\n', text)
    return text.strip()


def _extract_page_text(page, selector: str = None, max_length: int = 10000) -> str:
    """Извлечь текст со страницы (или из конкретного элемента).

    Для SPA-приложений (mail.ru, vk.com и т.п.) Playwright inner_text()
    может возвращать пустоту — используем JS-fallback через evaluate.
    """
    try:
        if selector:
            el = page.query_selector(selector)
            if not el:
                return f"[Элемент '{selector}' не найден]"
            raw = el.inner_text()
        else:
            raw = ""
            # Приоритет: article > main > [role=main] > body
            for sel in ["article", "main", "[role=main]", "#content", ".content"]:
                el = page.query_selector(sel)
                if el:
                    raw = el.inner_text()
                    break

            # Основной fallback: body.inner_text
            if not raw or len(raw.strip()) < 30:
                try:
                    raw = page.inner_text("body")
                except Exception:
                    pass

            # JS-fallback для SPA: document.body.innerText (работает надёжнее)
            if not raw or len(raw.strip()) < 30:
                try:
                    raw = page.evaluate("document.body.innerText || ''")
                except Exception:
                    pass

            if not raw:
                raw = "[Страница не содержит текста]"
    except Exception as e:
        return f"[Ошибка чтения: {e}]"

    text = _clean_text(raw)
    if len(text) > max_length:
        text = text[:max_length].rstrip() + "…"
    return text


def _get_domain(url: str) -> str:
    """Извлечь домен из URL для использования как service name."""
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url if "://" in url else "https://" + url)
        return parsed.netloc.lower().replace("www.", "")
    except Exception:
        return url.lower().strip("/").split("/")[0]
