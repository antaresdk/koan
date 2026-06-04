"""Browser automation via Playwright/Chromium.

Supports page interaction, screenshots, feed extraction, cookie reuse,
saved login procedures, and auto-login with human handoff.
"""

import concurrent.futures
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

# Submodules (package-plugin structure)
from .cookies import (
    _get_chrome_encryption_key as _get_chrome_encryption_key,
    _decrypt_cookie_value as _decrypt_cookie_value,
    _read_browser_cookies,
)
from .text_utils import _clean_text as _clean_text, _extract_page_text, _get_domain
from .signals import (
    _CAPTCHA_SIGNALS as _CAPTCHA_SIGNALS,
    _2FA_SIGNALS as _2FA_SIGNALS,
    _VERIFICATION_SIGNALS as _VERIFICATION_SIGNALS,
    _detect_login_obstacle_in_pw,
)
from .vision_login import _find_vision_config, _vision_login_loop

TOOL_NAME = "web_browser"
TOOL_DESCRIPTION = (
    "Playwright/Chromium browser automation for opening pages, reading text, clicking, "
    "typing, screenshots, evaluation, feed extraction, cookie import, saved login steps, "
    "and auto-login. Prefer resource_fetch for personal resources that need managed auth."
)
TOOL_ARGS = {
    "action": "Action name.",
    "url": "Target URL.",
    "selector": "CSS selector.",
    "x": "X coordinate for click_xy.",
    "y": "Y coordinate for click_xy.",
    "text": "Text to type or key to press.",
    "path": "Screenshot output path.",
    "script": "JavaScript for evaluate.",
    "timeout": "Timeout in seconds.",
    "full_page": "Capture full page screenshot.",
    "direction": "Navigation direction.",
    "max_length": "Maximum text length for read.",
    "wait_for": "Open wait condition.",
    "headless": "Run browser headless.",
    "service": "Credential store service key.",
    "verify_text": "Expected text after login.",
    "browser": "Browser source for cookie import.",
    "max_screens": "Maximum scan screenshots.",
}
TOOL_REQUIRED_ARGS = ["action"]
TOOL_TAGS = [
    "browser",
    "web",
    "click",
    "screenshot",
    "automation",
    "playwright",
    "page",
]

# Browser state survives between plugin calls inside one Koan process.
# Playwright sync API must stay on one dedicated thread.
# The browser is closed via action=close or on process shutdown.

_lock = threading.Lock()
_browser = None       # Playwright Browser instance
_context = None       # BrowserContext with persisted cookies/storage state
_page = None          # Current page/tab
_playwright = None    # Playwright instance
_storage_dir = None   # Shared directory for cookie/storage state
_executor = None      # Single-thread executor dedicated to Playwright

# Action log for recording login procedures.
# save_login persists it into CredentialStore.extra.
# auto_login later replays the recorded steps.
_action_log: list[dict[str, Any]] = []


def _require_context():
    if _context is None:
        raise RuntimeError("Browser context is not initialized")
    return _context


def _require_page():
    if _page is None:
        raise RuntimeError("Browser page is not initialized")
    return _page


def _get_executor():
    """Return the dedicated Playwright executor."""
    global _executor
    if _executor is None:
        _executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="playwright",
        )
    return _executor


def _run_in_pw_thread(fn, *args, **kwargs):
    """Run a callable on the dedicated Playwright thread."""
    executor = _get_executor()
    future = executor.submit(fn, *args, **kwargs)
    return future.result(timeout=120)  # Max 2 minutes per browser operation.


def _get_storage_dir(koan=None) -> Path:
    """Return the shared browser state directory."""
    global _storage_dir
    if _storage_dir:
        return _storage_dir

    import shutil as _shutil

    if getattr(sys, 'frozen', False):
        # Frozen exe: build/mind/koan/koan.exe -> build/
        candidate = Path(sys.executable).parent.parent.parent / "data" / "_browser"
    else:
        # Dev mode: resolve from the repo root.
        candidate = Path(__file__).resolve().parents[4] / "build" / "data" / "_browser"

    candidate.mkdir(parents=True, exist_ok=True)

    # Migrate state.json from old locations if needed.
    new_state = candidate / "state.json"
    if not new_state.exists():
        old_candidates = [
            Path(__file__).parent.parent / "_browser" / "state.json",
        ]
        if getattr(sys, 'frozen', False):
            # Extension plugins may still hold the freshest cookies.
            old_candidates.append(
                Path(sys.executable).parent.parent.parent / "projects" / "_browser" / "state.json"
            )
        # Reuse the newest available state file.
        best = max(
            (p for p in old_candidates if p.exists()),
            key=lambda p: p.stat().st_mtime,
            default=None
        )
        if best:
            try:
                _shutil.copy2(str(best), str(new_state))
            except Exception:
                pass

    _storage_dir = candidate
    return _storage_dir


def _setup_playwright_env():
    """Populate Playwright env vars before launch."""
    if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
        # Default installation path: %LOCALAPPDATA%/ms-playwright
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            pw_path = os.path.join(local, "ms-playwright")
            if os.path.isdir(pw_path):
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = pw_path


def _ensure_browser(headless: bool = True, koan=None):
    """Start the browser if needed.

    Call this only from the dedicated Playwright thread.
    """
    global _playwright, _browser, _context, _page

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError(
            "Playwright is not installed. Install it with:\n"
            "  pip install playwright\n"
            "  playwright install chromium"
        )

    _setup_playwright_env()

    storage = _get_storage_dir(koan)
    state_file = storage / "state.json"

    if not _playwright:
        _playwright = sync_playwright().start()

    if not _browser or not _browser.is_connected():
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--disable-gpu",
        ]
        if not headless:
            # Keep visible windows off-screen in quiet mode.
            launch_args += [
                "--window-position=-32000,-32000",
                "--window-size=1280,800",
            ]
        _browser = _playwright.chromium.launch(
            headless=headless,
            args=launch_args,
        )
        # Browser was just (re)launched — context/page must be re-created.
        _context = None
        _page = None

    # Persistent context with saved cookies and storage state.
    # Reuse existing context/page if they are alive — otherwise every
    # action would create a fresh page and lose the current navigation
    # (the page would silently reset to about:blank between calls).
    need_new_context = _context is None
    if not need_new_context:
        try:
            # Probe context: accessing .pages on a closed context raises.
            _ = _context.pages
        except Exception:
            need_new_context = True

    if need_new_context:
        ctx_params: dict[str, Any] = {
            "viewport": {"width": 1280, "height": 720},
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "locale": "ru-RU",
            "timezone_id": "Europe/Moscow",
            "ignore_https_errors": True,
        }

        # Load persisted cookies/localStorage when available.
        if state_file.exists():
            try:
                ctx_params["storage_state"] = str(state_file)
            except Exception:
                pass

        _context = _browser.new_context(**ctx_params)
        _context.set_default_timeout(30_000)
        _page = _context.new_page()
        return

    # Context is alive — make sure we have a usable page.
    if _page is None or _page.is_closed():
        _page = _context.new_page()


def _save_state():
    """Persist cookies and storage state."""
    global _context
    if _context:
        try:
            storage = _get_storage_dir()
            state_file = storage / "state.json"
            _context.storage_state(path=str(state_file))
        except Exception:
            pass


def _close_browser():
    """Close the browser and persist its state."""
    global _playwright, _browser, _context, _page
    try:
        _save_state()
    except Exception:
        pass
    try:
        if _page and not _page.is_closed():
            _page.close()
    except Exception:
        pass
    try:
        if _context:
            _context.close()
    except Exception:
        pass
    try:
        if _browser:
            _browser.close()
    except Exception:
        pass
    try:
        if _playwright:
            _playwright.stop()
    except Exception:
        pass
    _page = _context = _browser = _playwright = None


# ----- Action handlers -----
def _action_open(page, url: str, timeout: int, wait_for: str = "load") -> dict:
    """Open a URL."""
    if not url:
        return {"success": False, "error": "URL is required"}
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    # If the page is already on this URL, return a hint instead of reloading.
    current = page.url.rstrip("/")
    target = url.rstrip("/")
    if current == target:
        return {
            "success": True,
            "url": page.url,
            "title": page.title(),
            "status": "already_open",
            "hint": (
                "Page is already open. Do not call open again. "
                "Use: action=read (read page text), "
                "action=type (enter text into a field; requires selector and text), "
                "action=click (click an element; requires selector)."
            ),
        }

    valid_waits = {"load", "domcontentloaded", "networkidle", "commit"}
    wf = wait_for if wait_for in valid_waits else "load"

    timed_out = False
    try:
        page.goto(url, timeout=timeout * 1000, wait_until=wf)
    except Exception as goto_err:
        err_str = str(goto_err)
        # page.goto may time out even when the DOM is already available.
        # Example: VK antibot pages such as "Checking that you are not a robot".
        # If the URL changed and the page has content, treat it as partial success.
        if "Timeout" in err_str or "timeout" in err_str:
            try:
                current_url = page.url
                body_len = page.evaluate(
                    "() => (document.body && document.body.innerText || '').length")
                if current_url and current_url != "about:blank" and body_len > 10:
                    timed_out = True
                else:
                    raise goto_err
            except Exception:
                if not timed_out:
                    raise
        else:
            raise

    _save_state()

    # Record the action in the session log.
    _action_log.append({"action": "open", "url": url})

    result = {
        "success": True,
        "url": page.url,
        "title": page.title(),
        "status": "opened",
    }
    if timed_out:
        result["warning"] = (
            f"Page did not finish loading within {timeout}s "
            f"(wait_for={wf}), but the DOM is available. "
            f"This may be an antibot challenge or a slow page load.")
        result["status"] = "partial_load"
    return result


def _action_read(page, selector: str, max_length: int) -> dict:
    """Read page text plus lightweight navigation metadata."""
    text = _extract_page_text(page, selector, max_length)
    result = {
        "success": True,
        "url": page.url,
        "title": page.title(),
        "text": text,
        "length": len(text),
        "truncated": len(text) >= max_length,
    }
    # Attach lightweight page structure for navigation hints.
    try:
        links = _get_clickable_elements(page, limit=20)
        inputs = _get_input_elements(page, limit=10)
        if links:
            result["links_and_buttons"] = links
        if inputs:
            result["input_fields"] = inputs
    except Exception:
        pass
    return result


def _action_click(page, selector: str, timeout: int) -> dict:
    """Click an element and fall back to clickable alternatives."""
    if not selector:
        return {"success": False, "error": "selector is required"}

    # Keep Playwright timeout short so fallback happens quickly.
    pw_timeout = min(timeout, 15) * 1000

    try:
        page.click(selector, timeout=pw_timeout)
        page.wait_for_load_state("domcontentloaded", timeout=15_000)
        _save_state()

        # Record the action for login procedure capture.
        _action_log.append({"action": "click", "selector": selector})

        return {
            "success": True,
            "url": page.url,
            "title": page.title(),
            "clicked": selector,
        }
    except Exception as e:
        # Fallback: hidden elements may still be clickable via JS.
        try:
            el = page.query_selector(selector)
            if el:
                el.evaluate("el => el.click()")
                page.wait_for_timeout(500)  # Give animations a moment.
                _save_state()

                # Record the action for login procedure capture.
                _action_log.append({"action": "click", "selector": selector})

                return {
                    "success": True,
                    "url": page.url,
                    "title": page.title(),
                    "clicked": selector,
                    "method": "js_click (element was hidden)",
                }
        except Exception:
            pass

        # Return clickable alternatives so the caller can retry.
        clickable = _get_clickable_elements(page)
        return {
            "success": False,
            "error": f"Failed to click '{selector}': {type(e).__name__}: {str(e)[:200]}",
            "url": page.url,
            "hint": (
                "Selector was not found on the page. "
                "Use one of the discovered elements below."
            ),
            "clickable_elements": clickable,
        }


def _action_click_xy(page, x: int, y: int) -> dict[str, Any]:
    """Click page coordinates via CDP.

    Uses page.mouse.click(), which goes through Chrome DevTools Protocol.
    It does not move the physical OS cursor, so it is safe for background work.
    """
    try:
        page.mouse.click(x, y)
        page.wait_for_load_state("domcontentloaded", timeout=15_000)
        _save_state()

        # Record the action in the session log.
        _action_log.append({"action": "click_xy", "x": x, "y": y})

        result: dict[str, Any] = {
            "success": True,
            "url": page.url,
            "title": page.title(),
            "clicked_at": {"x": x, "y": y},
        }
        return result
    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to click at ({x}, {y}): "
                     f"{type(e).__name__}: {str(e)[:200]}",
            "url": page.url,
        }


def _get_clickable_elements(page, limit: int = 30) -> list:
    """Collect clickable elements to help the caller retry."""
    try:
        elements = page.evaluate("""() => {
            const items = [];
            // Links
            document.querySelectorAll('a[href]').forEach(a => {
                const text = (a.textContent || '').trim().substring(0, 60);
                const href = a.getAttribute('href') || '';
                if (text || href) {
                    items.push({type: 'link', text, href, selector: _buildSelector(a)});
                }
            });
            // Buttons
            document.querySelectorAll('button, input[type="submit"], input[type="button"]').forEach(btn => {
                const text = (btn.textContent || btn.value || '').trim().substring(0, 60);
                items.push({type: 'button', text, selector: _buildSelector(btn)});
            });
            // Interactive div/span handlers common in SPA UIs.
            document.querySelectorAll('[onclick], [role="button"], [tabindex="0"]').forEach(el => {
                const text = (el.textContent || '').trim().substring(0, 60);
                if (text) {
                    items.push({type: 'interactive', text, selector: _buildSelector(el)});
                }
            });

            function _isVis(el) {
                if (!el) return false;
                const s = getComputedStyle(el);
                if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return false;
                if (el.offsetWidth === 0 && el.offsetHeight === 0) return false;
                let p = el.parentElement;
                for (let i = 0; i < 5 && p; i++) {
                    const ps = getComputedStyle(p);
                    if (ps.display === 'none' || ps.visibility === 'hidden') return false;
                    p = p.parentElement;
                }
                return true;
            }
            function _buildSelector(el) {
                if (el.id) return '#' + el.id;
                if (el.getAttribute('data-testid')) return `[data-testid="${el.getAttribute('data-testid')}"]`;
                if (el.getAttribute('name')) return `${el.tagName.toLowerCase()}[name="${el.getAttribute('name')}"]`;
                const cls = Array.from(el.classList).filter(c => !c.match(/^(js-|_)/)).slice(0, 2).join('.');
                if (cls) return `${el.tagName.toLowerCase()}.${cls}`;
                const text = (el.textContent || '').trim().substring(0, 30);
                if (text && el.tagName === 'A') return `a:has-text("${text}")`;
                if (text && el.tagName === 'BUTTON') return `button:has-text("${text}")`;
                return el.tagName.toLowerCase();
            }
            // Add visible property to all items
            items.forEach(it => {
                const el = document.querySelector(it.selector);
                it.visible = el ? _isVis(el) : false;
            });
            return items;
        }""")
        # De-duplicate and apply the output limit.
        seen = set()
        result = []
        for el in (elements or []):
            key = el.get("selector", "") + el.get("text", "")
            if key not in seen:
                seen.add(key)
                result.append(el)
            if len(result) >= limit:
                break
        return result
    except Exception:
        return []


def _get_input_elements(page, limit: int = 20) -> list:
    """Collect page input fields for fallback hints, including visibility."""
    try:
        return page.evaluate("""() => {
            const items = [];
            function isVisible(el) {
                if (!el) return false;
                const style = getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
                if (el.offsetWidth === 0 && el.offsetHeight === 0) return false;
                // Check parents up to 5 levels
                let parent = el.parentElement;
                for (let i = 0; i < 5 && parent; i++) {
                    const ps = getComputedStyle(parent);
                    if (ps.display === 'none' || ps.visibility === 'hidden') return false;
                    parent = parent.parentElement;
                }
                return true;
            }
            document.querySelectorAll('input, textarea, select, [contenteditable="true"]').forEach(el => {
                const name = el.getAttribute('name') || '';
                const id = el.id || '';
                const type = el.getAttribute('type') || el.tagName.toLowerCase();
                if (type === 'hidden') return;  // skip hidden inputs
                const placeholder = el.getAttribute('placeholder') || '';
                const label_el = el.id ? document.querySelector(`label[for="${el.id}"]`) : null;
                const label = label_el ? label_el.textContent.trim().substring(0, 40) : '';
                let selector = '';
                if (id) selector = '#' + id;
                else if (name) selector = `${el.tagName.toLowerCase()}[name="${name}"]`;
                else if (placeholder) selector = `${el.tagName.toLowerCase()}[placeholder="${placeholder}"]`;
                else {
                    selector = el.tagName.toLowerCase() + (
                        type !== el.tagName.toLowerCase() ? `[type="${type}"]` : ''
                    );
                }
                items.push({type, name, placeholder, label, selector, visible: isVisible(el)});
            });
            return items.slice(0, """ + str(limit) + """);
        }""")
    except Exception:
        return []


def _action_type(page, selector: str, text: str, timeout: int) -> dict:
    """Type text into an element and expose fallback hints on failure."""
    if not selector:
        return {"success": False, "error": "selector is required"}
    if not text:
        return {"success": False, "error": "text is required"}

    pw_timeout = min(timeout, 15) * 1000

    try:
        page.fill(selector, text, timeout=pw_timeout)
        _save_state()

        # Keep raw text in the action log; save_login will normalize it.
        _action_log.append({"action": "type", "selector": selector, "text": text})

        return {
            "success": True,
            "typed": text[:100],
            "selector": selector,
        }
    except Exception as e:
        inputs = _get_input_elements(page)
        visible_inputs = [i for i in inputs if i.get("visible")]
        hidden_inputs = [i for i in inputs if not i.get("visible")]
        if not visible_inputs and hidden_inputs:
            hint = (
                f"All {len(hidden_inputs)} input fields are hidden "
                "(likely inside a modal or collapsed form). Click the visible sign-in/login "
                "button first so the form appears, then retry type."
            )
        elif visible_inputs:
            hint = (
                "Selector was not found. Use one of the "
                f"{len(visible_inputs)} visible input fields below."
            )
        else:
            hint = "No input fields were found on the page."
        result = {
            "success": False,
            "error": f"Failed to type into '{selector}': {type(e).__name__}: {str(e)[:200]}",
            "url": page.url,
            "hint": hint,
        }
        if visible_inputs:
            result["input_elements"] = visible_inputs
        elif hidden_inputs:
            result["hidden_input_elements"] = hidden_inputs[:5]
            # Also return clickable elements so the caller can open the form.
            clickable = _get_clickable_elements(page, limit=15)
            if clickable:
                result["clickable_elements"] = clickable
        return result


def _action_press(page, key: str, selector: str = None, timeout: int = 30) -> dict:
    """Press a key, optionally focusing a selector first."""
    if not key:
        return {
            "success": False,
            "error": (
                "Key is required in text. "
                "Examples: Enter, Tab, Escape, ArrowDown"
            ),
        }

    try:
        if selector:
            # Prefer focus over click to avoid actionability checks.
            try:
                page.locator(selector).focus(timeout=min(timeout, 10) * 1000)
                page.wait_for_timeout(100)
            except Exception:
                # Fallback: JS focus.
                el = page.query_selector(selector)
                if el:
                    el.evaluate("el => el.focus()")
                    page.wait_for_timeout(100)

        page.keyboard.press(key)
        page.wait_for_timeout(1000)

        # Record the action for login procedure capture.
        _action_log.append({"action": "press", "key": key, "selector": selector or ""})

        return {
            "success": True,
            "key": key,
            "selector": selector or "(active element)",
            "url": page.url,
            "title": page.title(),
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to press '{key}': {type(e).__name__}: {str(e)[:200]}",
            "url": page.url,
        }


def _action_screenshot(page, path: str, full_page: bool, koan=None) -> dict:
    """Capture a screenshot."""
    storage = _get_storage_dir(koan)
    if not path:
        ts = time.strftime("%Y%m%d_%H%M%S")
        path = str(storage / f"screenshot_{ts}.png")

    # Create the output directory if it does not exist.
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    page.screenshot(path=path, full_page=full_page)

    file_size = os.path.getsize(path)
    return {
        "success": True,
        "path": path,
        "size_kb": round(file_size / 1024, 1),
        "full_page": full_page,
        "url": page.url,
    }


def _action_evaluate(page, script: str) -> dict:
    """Run JavaScript on the current page."""
    if not script:
        return {"success": False, "error": "script is required"}

    result = page.evaluate(script)

    # Serialize the result for transport.
    try:
        result_str = json.dumps(result, ensure_ascii=False, default=str)
    except Exception:
        result_str = str(result)

    if len(result_str) > 10000:
        result_str = result_str[:10000] + "..."

    return {
        "success": True,
        "result": result_str,
        "url": page.url,
    }


# Visual feed extractor based on layout patterns, not fixed selectors.
# It tries to recover author, subject, preview, time, unread state,
# and basic navigation hints from repeated blocks.

_FEED_EXTRACTOR_JS = r"""() => {
    // Phase 1: detect the page type and main content area.

    const url = location.href.toLowerCase();
    const title = document.title;

    // Page type hints guide heuristics, not hard-coded routing.
    let pageHint = 'unknown';
    if (url.includes('mail') || url.includes('inbox') || url.includes('почт'))
        pageHint = 'email';
    else if (url.includes('vk.com') || url.includes('feed'))
        pageHint = 'social_feed';
    else if (url.includes('t.me') || url.includes('telegram') || url.includes('max.ru') || url.includes('messenger'))
        pageHint = 'messenger';
    else if (url.includes('notification') || url.includes('уведомлен'))
        pageHint = 'notifications';

    // Phase 2: find repeated list-like blocks.

    function getVisualSignature(el) {
        // Visual signature: tag, stable classes, and child tag layout.
        const tag = el.tagName;
        // Drop volatile ids and numeric suffixes from class names.
        const cls = Array.from(el.classList)
            .map(c => c.replace(/[0-9a-f]{6,}/gi, '*').replace(/\d+/g, '*'))
            .sort().join(' ');
        // Child tags help recognize repeated card layouts.
        const childTags = Array.from(el.children).map(c => c.tagName).join(',');
        return `${tag}|${cls}|${childTags}`;
    }

    function isVisible(el) {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        if (r.width < 10 || r.height < 10) return false;
        const s = getComputedStyle(el);
        return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
    }

    function findRepeatingGroups() {
        // Look for parents whose visible children share a signature.
        const candidates = [];

        // Consider parents with at least three visible children.
        const allEls = document.querySelectorAll('*');
        for (const parent of allEls) {
            const visChildren = Array.from(parent.children).filter(isVisible);
            if (visChildren.length < 3) continue;

            // Group children by visual signature.
            const sigMap = {};
            for (const ch of visChildren) {
                const sig = getVisualSignature(ch);
                if (!sigMap[sig]) sigMap[sig] = [];
                sigMap[sig].push(ch);
            }

            // Keep the largest repeated child group.
            let bestGroup = [];
            for (const g of Object.values(sigMap)) {
                if (g.length > bestGroup.length) bestGroup = g;
            }

            if (bestGroup.length >= 3) {
                // Score quality by size, consistency, and occupied area.
                const heights = bestGroup.map(el => el.getBoundingClientRect().height);
                const avgH = heights.reduce((a,b) => a+b, 0) / heights.length;
                const heightVariance = heights.reduce((a,h) => a + Math.abs(h - avgH), 0) / heights.length;
                const consistency = avgH > 0 ? 1 - (heightVariance / avgH) : 0;

                // Total area covered by the group.
                const totalArea = bestGroup.reduce((a, el) => {
                    const r = el.getBoundingClientRect();
                    return a + r.width * r.height;
                }, 0);

                candidates.push({
                    parent,
                    items: bestGroup,
                    count: bestGroup.length,
                    consistency,
                    totalArea,
                    avgHeight: avgH,
                    score: bestGroup.length * consistency * Math.log(totalArea + 1),
                });
            }
        }

        // Sort by score and keep the strongest groups.
        candidates.sort((a, b) => b.score - a.score);

        // Drop groups nested inside an already selected parent.
        const result = [];
        for (const c of candidates) {
            const dominated = result.some(r =>
                r.parent.contains(c.parent) && r.parent !== c.parent
            );
            if (!dominated) result.push(c);
            if (result.length >= 3) break;
        }
        return result;
    }

    // Phase 3: extract structure from each repeated item.

    function extractItemFields(el) {
        // Infer author, subject, preview, time, unread state, and link.
        // Author: bold or first short text.
        // Subject: next prominent text, often a link.
        // Preview: remaining smaller text.
        // Time: short text that looks like a date or clock.
        // Unread: bold markers, badges, or unread classes.

        const fields = { author: '', subject: '', preview: '', time: '', unread: false, link: '' };

        // Collect text nodes together with their visual metadata.
        const textNodes = [];

        function walkText(node, depth) {
            if (depth > 15) return;
            if (node.nodeType === 3) { // text node
                const text = node.textContent.trim();
                if (text.length > 0 && text.length < 500) {
                    const parent = node.parentElement;
                    if (!parent || !isVisible(parent)) return;
                    const style = getComputedStyle(parent);
                    textNodes.push({
                        text,
                        el: parent,
                        fontSize: parseFloat(style.fontSize) || 14,
                        fontWeight: parseInt(style.fontWeight) || 400,
                        color: style.color,
                        opacity: parseFloat(style.opacity) || 1,
                        isLink: parent.closest('a') !== null,
                        href: parent.closest('a')?.href || '',
                        tag: parent.tagName,
                        depth,
                    });
                }
            }
            for (const ch of (node.childNodes || [])) walkText(ch, depth + 1);
        }
        walkText(el, 0);

        if (textNodes.length === 0) return null;

        // General date and time patterns.
        const timeRe = new RegExp(
            [
                String.raw`^(`,
                String.raw`\d{1,2}:\d{2}|`,
                String.raw`\d{1,2}[\/.]\d{1,2}([\/.]\d{2,4})?|`,
                String.raw`\d{1,2}\s+\S+\.?\s*\d{0,4}|`,
                String.raw`today|yesterday|tomorrow|`,
                String.raw`\u0441\u0435\u0433\u043e\u0434\u043d\u044f|`,
                String.raw`\u0432\u0447\u0435\u0440\u0430|`,
                String.raw`\d+\s*(`,
                String.raw`min|sec|hr|day|`,
                String.raw`\u043c\u0438\u043d|`,
                String.raw`\u0441\u0435\u043a|`,
                String.raw`\u0447\u0430\u0441`,
                String.raw`))$`,
            ].join(''),
            'i'
        );

        // Time labels are usually short and sit to the side or below.
        for (const tn of textNodes) {
            if (tn.text.length <= 30 && timeRe.test(tn.text.trim())) {
                fields.time = tn.text.trim();
                tn._used = true;
                break;
            }
        }

        // Infer unread state from visual cues.
        // 1. Bold text (font-weight >= 600).
        const boldNodes = textNodes.filter(t => t.fontWeight >= 600 && !t._used);
        // 2. Dot or badge near the item.
        const hasDot = el.querySelector('[class*="unread"], [class*="new"], [class*="badge"], [class*="dot"]') !== null;
        // 3. The container itself has an unread/new class.
        const elClasses = el.className.toLowerCase();
        const hasUnreadClass = /unread|new-msg|is-new|не\s*прочит/.test(elClasses);
        fields.unread = boldNodes.length >= 2 || hasDot || hasUnreadClass;

        // Sort remaining text nodes by visual prominence.
        const unused = textNodes.filter(t => !t._used);
        unused.sort((a, b) => {
            // Priority: weight, then font size, then shallower depth.
            const wA = a.fontWeight * 0.01 + a.fontSize;
            const wB = b.fontWeight * 0.01 + b.fontSize;
            if (Math.abs(wA - wB) > 2) return wB - wA;
            return a.depth - b.depth;
        });

        // Highest-priority short text is usually the author/sender.
        for (let i = 0; i < unused.length; i++) {
            const t = unused[i];
            if (t.text.length <= 60 && t.fontWeight >= 500) {
                fields.author = t.text;
                unused.splice(i, 1);
                break;
            }
        }
        // Fallback: use the first short text as author.
        if (!fields.author && unused.length > 0) {
            for (let i = 0; i < unused.length; i++) {
                if (unused[i].text.length <= 60) {
                    fields.author = unused[i].text;
                    unused.splice(i, 1);
                    break;
                }
            }
        }

        // Next prominent text is usually the subject/title.
        for (let i = 0; i < unused.length; i++) {
            const t = unused[i];
            if (t.text.length >= 3 && t.text.length <= 200) {
                fields.subject = t.text;
                if (t.href) fields.link = t.href;
                unused.splice(i, 1);
                break;
            }
        }

        // Combine the rest into preview text.
        const previewParts = unused.filter(t => t.text.length >= 3).map(t => t.text);
        if (previewParts.length > 0) {
            fields.preview = previewParts.join(' ').substring(0, 200);
        }

        // Reuse the item's link or the first nested link.
        if (!fields.link) {
            const a = el.querySelector('a[href]');
            if (a) fields.link = a.href;
        }

        // Require at least author or subject.
        if (!fields.author && !fields.subject) return null;

        return fields;
    }

    // Phase 4: collect sidebar or navigation entries.

    function extractNavigation() {
        const nav = [];
        // Look for sidebar, nav, and menu-like containers.
        const navContainers = document.querySelectorAll(
            'nav, aside, [role="navigation"], [class*="sidebar"], [class*="nav"], [class*="folder"], [class*="menu"]'
        );

        for (const container of navContainers) {
            if (!isVisible(container)) continue;
            const r = container.getBoundingClientRect();
            // Navigation is usually narrow and tall.
            if (r.width > 450 || r.height < 100) continue;

            const links = container.querySelectorAll('a, [role="treeitem"], [role="listitem"], [role="tab"]');
            for (const link of links) {
                if (!isVisible(link)) continue;
                const text = (link.textContent || '').trim().replace(/\s+/g, ' ');
                if (!text || text.length > 60 || text.length < 2) continue;

                // Badge or unread counter next to the item.
                let count = '';
                const badge = link.querySelector('[class*="badge"], [class*="count"], [class*="unread"]');
                if (badge) count = badge.textContent.trim();
                // Or a counter in parentheses.
                const m = text.match(/\((\d+)\)/);
                if (m) count = m[1];

                const href = link.href || link.closest('a')?.href || '';
                nav.push({
                    text: text.replace(/\(\d+\)/, '').trim(),
                    count,
                    href,
                    active: link.matches(
                        '[class*="active"], [class*="selected"], [aria-selected="true"]'
                    ),
                });
            }
            if (nav.length >= 20) break;
        }
        // Deduplicate by visible label.
        const seen = new Set();
        return nav.filter(n => {
            const key = n.text;
            if (seen.has(key)) return false;
            seen.add(key);
            return true;
        }).slice(0, 15);
    }

    // Phase 5: detect login or authenticated state.

    function detectAuthState() {
        const text = document.body?.innerText?.toLowerCase() || '';
        const html = document.body?.innerHTML?.toLowerCase() || '';
        // Exclude search/message inputs in messenger-like SPAs.
        const loginFormEl = document.querySelector(
            'input[type="password"]:not([style*="display:none"]):not([class*="search"]):not([class*="message"]), ' +
            'input[name="login"]:not([class*="search"]), ' +
            'input[name="email"]:not([class*="search"]), ' +
            'input[autocomplete="username"]:not([class*="search"]), ' +
            'input[autocomplete="current-password"]'
        );
        // Only count a form if it is actually visible.
        const hasLoginForm = loginFormEl && loginFormEl.offsetParent !== null;
        const loginWords = ['войти', 'войдите', 'sign in', 'log in', 'авторизац', 'вход в',
            'не робот', 'captcha', 'recaptcha', 'qr-код', 'qr код', 'подтвердите',
            'сканируйте', 'отсканируйте', 'scan the', 'scan qr', 'по qr',
            'войти другим способом', 'другой способ входа', 'use another method'];
        const authWords = [
            'выход', 'logout', 'sign out', 'настройки', 'settings',
            'написать', 'compose', 'inbox', 'входящие', 'моя страница',
            // Messenger / SPA indicators
            'чаты', 'сообщения', 'контакты', 'диалоги',
            'messages', 'contacts', 'chats', 'dialogs',
            'отправить', 'send message', 'new chat',
            'онлайн', 'online', 'был в сети', 'last seen',
            'профиль', 'profile', 'dashboard', 'дашборд',
            'лента', 'feed', 'timeline', 'уведомления', 'notifications',
        ];

        const hasLoginText = loginWords.some(w => text.includes(w));
        const hasAuthText = authWords.some(w => text.includes(w));
        const authInUrl = /auth|login|signin|signup/i.test(url);

        // QR login detection through canvas, img, or qr-like classes.
        const qrEl = document.querySelector(
            '[class*="qr" i], [id*="qr" i], [data-testid*="qr" i], ' +
            'canvas[width], img[src*="qr" i], img[alt*="qr" i]'
        );
        // A large canvas often means a QR login page.
        const bigCanvas = document.querySelector('canvas');
        const hasQrElement = !!(qrEl || (bigCanvas && bigCanvas.width >= 100 && bigCanvas.height >= 100));
        // HTML classes may reveal QR login even when text is hidden.
        const hasQrInHtml = /class="[^"]*qr[^"]*"|id="[^"]*qr[^"]*"|data-qr/i.test(html);
        const hasQrSignal = hasQrElement || hasQrInHtml;

        // Password fields are the strongest login signal.
        if (hasLoginForm) return 'login_page';
        // QR on a short page is usually a QR login screen.
        if (hasQrSignal && text.length < 2000) return 'login_page';
        // QR plus login text is still a login page.
        if (hasQrSignal && hasLoginText) return 'login_page';
        // Login words without auth indicators.
        if (hasLoginText && !hasAuthText) return 'login_page';
        // Short mixed pages are often login or captcha screens.
        if (hasLoginText && hasAuthText && text.length < 500) return 'login_page';
        if (authInUrl && !hasAuthText) return 'login_page';
        // Short auth-like URLs are likely redirect/login pages.
        if (authInUrl && hasQrSignal) return 'login_page';
        if (hasAuthText) return 'authenticated';
        return 'unknown';
    }

    // Phase 6: collect page-wide counters and summary details.

    function getPageInfo() {
        const counters = {};
        // Look for unread counters in the title and on the page.
        const titleMatch = document.title.match(/\((\d+)\)/);
        if (titleMatch) counters.title_count = parseInt(titleMatch[1]);

        // Global badges and counters.
        document.querySelectorAll('[class*="badge"], [class*="counter"], [class*="count"]').forEach(el => {
            if (!isVisible(el)) return;
            const num = parseInt(el.textContent.trim());
            if (num > 0 && num < 100000) {
                const parent = el.closest('a, button, [role="tab"]');
                const label = parent ? (parent.textContent || '').trim().substring(0, 30) : 'unknown';
                counters[label] = num;
            }
        });

        return {
            title: document.title,
            url: location.href,
            counters,
        };
    }

    // Run extraction.

    const authState = detectAuthState();
    if (authState === 'login_page') {
        return {
            success: true,
            auth_state: 'login_page',
            page_hint: pageHint,
            page_info: getPageInfo(),
            items: [],
            navigation: [],
            message: 'Страница входа — сессия не активна',
        };
    }

    const groups = findRepeatingGroups();
    const items = [];

    if (groups.length > 0) {
        const mainGroup = groups[0];
        // Извлекаем до 20 элементов из лучшей группы
        for (const el of mainGroup.items.slice(0, 20)) {
            const fields = extractItemFields(el);
            if (fields) items.push(fields);
        }
    }

    return {
        success: true,
        auth_state: authState,
        page_hint: pageHint,
        page_info: getPageInfo(),
        items_count: items.length,
        items: items,
        navigation: extractNavigation(),
        groups_found: groups.length,
        best_group_size: groups.length > 0 ? groups[0].count : 0,
    };
}"""


def _action_extract_feed(page) -> dict:
    """Extract feed-like items from repeated visual blocks."""
    try:
        data = page.evaluate(_FEED_EXTRACTOR_JS)
        if not data:
            return {"success": False, "error": "JS-экстрактор вернул пустой результат"}

        return {
            "success": True,
            "url": page.url,
            "title": page.title(),
            **data,
        }
    except Exception as e:
        return {"success": False, "error": f"Ошибка extract_feed: {e}"}


def _action_scan(page, max_screens: int = 15, koan=None) -> dict:
    """Capture viewport-by-viewport screenshots plus page metrics."""
    storage = _get_storage_dir(koan)
    scan_dir = storage / "scan"
    scan_dir.mkdir(parents=True, exist_ok=True)

    ts = time.strftime("%Y%m%d_%H%M%S")
    screenshots = []

    try:
        # Получаем размеры страницы и viewport
        metrics = page.evaluate("""() => ({
            pageHeight: Math.max(
                document.body.scrollHeight,
                document.documentElement.scrollHeight
            ),
            viewportHeight: window.innerHeight,
            viewportWidth: window.innerWidth,
            scrollY: window.scrollY,
            title: document.title,
            url: location.href
        })""")

        page_height = metrics["pageHeight"]
        viewport_h = metrics["viewportHeight"]

        if viewport_h <= 0:
            viewport_h = 768

        # Сколько экранов нужно (с небольшим перекрытием 10%)
        step = int(viewport_h * 0.9)
        total_screens = max(1, (page_height + step - 1) // step)
        total_screens = min(total_screens, max_screens)

        # Скроллим вверх
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(300)

        for i in range(total_screens):
            scroll_y = i * step
            page.evaluate(f"window.scrollTo(0, {scroll_y})")
            page.wait_for_timeout(400)  # ждём рендеринг

            shot_path = str(scan_dir / f"scan_{ts}_{i + 1:02d}.png")
            page.screenshot(path=shot_path, full_page=False)
            screenshots.append({
                "path": shot_path,
                "screen": i + 1,
                "scroll_y": scroll_y,
                "size_kb": round(os.path.getsize(shot_path) / 1024, 1),
            })

            # Если уже докрутили до конца — остановиться
            actual_scroll = page.evaluate("window.scrollY")
            if actual_scroll + viewport_h >= page_height and i > 0:
                break

        # Скроллим обратно наверх
        page.evaluate("window.scrollTo(0, 0)")

        return {
            "success": True,
            "url": metrics["url"],
            "title": metrics["title"],
            "page_height": page_height,
            "viewport_height": viewport_h,
            "total_screens": len(screenshots),
            "screenshots": screenshots,
        }
    except Exception as e:
        return {"success": False, "error": f"Ошибка scan: {e}"}

def _action_wait(page, selector: str, timeout: int) -> dict:
    """Ждать появления элемента."""
    if not selector:
        return {"success": False, "error": "selector не указан"}

    pw_timeout = min(timeout, 30) * 1000
    start = time.time()
    try:
        page.wait_for_selector(selector, timeout=pw_timeout)
        elapsed = round(time.time() - start, 2)
        return {
            "success": True,
            "selector": selector,
            "waited_seconds": elapsed,
            "url": page.url,
        }
    except Exception as e:
        elapsed = round(time.time() - start, 2)
        return {
            "success": False,
            "error": f"Элемент '{selector}' не появился за {elapsed}с: {type(e).__name__}",
            "url": page.url,
        }


def _action_cookies(page) -> dict:
    """Получить cookies текущей страницы."""
    cookies = page.context.cookies()
    # Убрать лишнее, оставить только важное
    simplified = []
    for c in cookies[:50]:  # лимит 50 cookies
        simplified.append({
            "name": c.get("name", ""),
            "domain": c.get("domain", ""),
            "value": c.get("value", "")[:100],
            "httpOnly": c.get("httpOnly", False),
            "secure": c.get("secure", False),
        })

    return {
        "success": True,
        "cookies": simplified,
        "count": len(cookies),
        "url": page.url,
    }


def _get_browser_pid() -> int:
    """Получить PID процесса Chromium через CDP."""
    global _context, _page
    try:
        context = _require_context()
        page = _require_page()
        cdp = context.new_cdp_session(page)
        try:
            info = cdp.send("SystemInfo.getProcessInfo")
            for proc in info.get("processInfo", []):
                if proc.get("type") == "browser":
                    return proc.get("id", 0)
        except Exception:
            pass
        finally:
            try:
                cdp.detach()
            except Exception:
                pass
    except Exception:
        pass
    return 0


def _cdp_set_window_bounds(left: int, top: int,
                           width: int, height: int,
                           state: str = "normal") -> bool:
    """Переместить/изменить размер окна через CDP."""
    global _context, _page
    try:
        context = _require_context()
        page = _require_page()
        cdp = context.new_cdp_session(page)
        try:
            win = cdp.send("Browser.getWindowForTarget")
            window_id = win.get("windowId")
            if window_id:
                bounds = {"left": left, "top": top,
                          "width": width, "height": height,
                          "windowState": state}
                cdp.send("Browser.setWindowBounds",
                         {"windowId": window_id, "bounds": bounds})
                return True
        finally:
            try:
                cdp.detach()
            except Exception:
                pass
    except Exception:
        pass
    return False


def _win32_find_hwnd_by_pid(pid: int):
    """Найти HWND окна по PID процесса (Windows only)."""
    try:
        import ctypes
        import ctypes.wintypes
        user32 = ctypes.windll.user32

        EnumWindows = user32.EnumWindows
        WNDENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.wintypes.HWND,
            ctypes.wintypes.LPARAM)
        GetWindowThreadProcessId = user32.GetWindowThreadProcessId
        IsWindowVisible = user32.IsWindowVisible

        target_hwnd = None

        def enum_cb(hwnd, _):
            nonlocal target_hwnd
            proc_id = ctypes.wintypes.DWORD()
            GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            if proc_id.value == pid and IsWindowVisible(hwnd):
                target_hwnd = hwnd
                return False  # stop
            return True

        EnumWindows(WNDENUMPROC(enum_cb), 0)
        return target_hwnd
    except Exception:
        return None


def _win32_find_hwnd_by_title(page_title: str):
    """Найти HWND окна Chromium по заголовку (fallback, Windows)."""
    try:
        import ctypes
        import ctypes.wintypes
        user32 = ctypes.windll.user32

        EnumWindows = user32.EnumWindows
        WNDENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.wintypes.HWND,
            ctypes.wintypes.LPARAM)
        GetWindowTextW = user32.GetWindowTextW
        IsWindowVisible = user32.IsWindowVisible

        target_hwnd = None

        def enum_cb(hwnd, _):
            nonlocal target_hwnd
            if not IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(256)
            GetWindowTextW(hwnd, buf, 256)
            title = buf.value
            # Playwright's Chromium windows always contain " - Chromium"
            if title and "Chromium" in title:
                # Extra check: if we know the page title, verify it
                if page_title and page_title[:30] in title:
                    target_hwnd = hwnd
                    return False
                # Still a Chromium window — use if no better match
                if not target_hwnd:
                    target_hwnd = hwnd
            return True

        EnumWindows(WNDENUMPROC(enum_cb), 0)
        return target_hwnd
    except Exception:
        return None


def _action_bring_to_front(page, no_focus: bool = False) -> dict:
    """Move the browser window on-screen and (optionally) raise it.

    When ``no_focus`` is True, the window is positioned and made visible
    without stealing keyboard focus from the current foreground app
    (no SetForegroundWindow, no page.bring_to_front, no window.focus).
    """
    global _browser, _context
    try:
        if not _browser or not _browser.is_connected():
            return {"success": False, "error": "Браузер не запущен"}

        if not _context or not _browser.contexts:
            if not no_focus:
                page.bring_to_front()
            return {"success": True, "method": "page_bring_to_front"}

        # 1. CDP: переместить окно на видимую позицию
        cdp_ok = _cdp_set_window_bounds(100, 100, 1280, 800)

        # Playwright: активировать вкладку (только если разрешено забирать фокус)
        if not no_focus:
            page.bring_to_front()

        # 2. Win32: поднять на передний план (SetForegroundWindow)
        try:
            import ctypes
            # Сначала ищем по PID (надёжно)
            pid = _get_browser_pid()
            target_hwnd = None
            if pid:
                target_hwnd = _win32_find_hwnd_by_pid(pid)

            # Fallback: по заголовку (только " - Chromium")
            if not target_hwnd:
                page_title = ""
                try:
                    page_title = page.title()
                except Exception:
                    pass
                target_hwnd = _win32_find_hwnd_by_title(page_title)

            if target_hwnd:
                user32 = ctypes.windll.user32
                SW_RESTORE = 9
                SW_SHOWNOACTIVATE = 4
                SWP_SHOWWINDOW = 0x0040
                SWP_NOACTIVATE = 0x0010
                SWP_NOZORDER = 0x0004
                if no_focus:
                    # Show without activating, do NOT pull to top of Z-order,
                    # do NOT call SetForegroundWindow.
                    user32.ShowWindow(target_hwnd, SW_SHOWNOACTIVATE)
                    if not cdp_ok:
                        user32.SetWindowPos(
                            target_hwnd, None,
                            100, 100, 1280, 800,
                            SWP_SHOWWINDOW | SWP_NOACTIVATE | SWP_NOZORDER)
                    return {"success": True,
                            "method": "cdp+win32_no_focus",
                            "hwnd": target_hwnd, "pid": pid,
                            "cdp_ok": cdp_ok}
                user32.ShowWindow(target_hwnd, SW_RESTORE)
                if not cdp_ok:
                    # CDP не сработал — двигаем через Win32
                    user32.SetWindowPos(
                        target_hwnd, None,
                        100, 100, 1280, 800,
                        SWP_SHOWWINDOW)
                user32.SetForegroundWindow(target_hwnd)
                return {"success": True, "method": "cdp+win32",
                        "hwnd": target_hwnd, "pid": pid,
                        "cdp_ok": cdp_ok}
        except Exception:
            pass  # Не Windows

        # 3. JS fallback (skip window.focus when no_focus)
        try:
            if no_focus:
                page.evaluate("""() => {
                    try { window.moveTo(100, 100); } catch(e) {}
                    try { window.resizeTo(1280, 800); } catch(e) {}
                }""")
            else:
                page.evaluate("""() => {
                    try { window.moveTo(100, 100); } catch(e) {}
                    try { window.resizeTo(1280, 800); } catch(e) {}
                    try { window.focus(); } catch(e) {}
                }""")
        except Exception:
            pass

        return {"success": True,
                "method": ("cdp_no_focus" if no_focus else "cdp")
                          if cdp_ok else "js_fallback",
                "cdp_ok": cdp_ok}

    except Exception as e:
        return {"success": False, "error": f"bring_to_front: {e}"}


def _action_hide_browser(page) -> dict:
    """Спрятать окно браузера обратно за пределы экрана.

    Вызывается после того, как пользователь выполнил действие
    (captcha, 2FA и т.д.) и окно больше не нужно видимым.
    """
    global _browser, _context
    try:
        if not _browser or not _browser.is_connected():
            return {"success": False, "error": "Браузер не запущен"}

        # 1. CDP: убрать за экран
        cdp_ok = _cdp_set_window_bounds(-32000, -32000, 1280, 800)

        # 2. Win32 fallback
        if not cdp_ok:
            try:
                import ctypes
                pid = _get_browser_pid()
                target_hwnd = None
                if pid:
                    target_hwnd = _win32_find_hwnd_by_pid(pid)
                if not target_hwnd:
                    page_title = ""
                    try:
                        page_title = page.title()
                    except Exception:
                        pass
                    target_hwnd = _win32_find_hwnd_by_title(page_title)

                if target_hwnd:
                    SWP_NOSIZE = 0x0001
                    SWP_NOZORDER = 0x0004
                    ctypes.windll.user32.SetWindowPos(
                        target_hwnd, None,
                        -32000, -32000, 0, 0,
                        SWP_NOSIZE | SWP_NOZORDER)
                    return {"success": True, "method": "win32_hide"}
            except Exception:
                pass

            # 3. JS fallback
            try:
                page.evaluate("""() => {
                    try { window.moveTo(-32000, -32000); } catch(e) {}
                }""")
            except Exception:
                pass

        return {"success": True,
                "method": "cdp" if cdp_ok else "js_fallback"}

    except Exception as e:
        return {"success": False, "error": f"hide_browser: {e}"}


def _action_navigate(page, direction: str, timeout: int) -> dict:
    """Навигация: back/forward/reload."""
    direction = (direction or "").lower()
    if direction == "back":
        page.go_back(timeout=timeout * 1000, wait_until="domcontentloaded")
    elif direction == "forward":
        page.go_forward(timeout=timeout * 1000, wait_until="domcontentloaded")
    elif direction == "reload":
        page.reload(timeout=timeout * 1000, wait_until="domcontentloaded")
    else:
        return {
            "success": False,
            "error": (
                f"Неизвестное направление: {direction}. "
                "Используй: back/forward/reload"
            ),
        }

    _save_state()
    return {
        "success": True,
        "direction": direction,
        "url": page.url,
        "title": page.title(),
    }


def _action_save_login(koan, service: str, verify_text: str) -> dict:
    """Save the recorded login procedure to the credential store."""
    global _action_log

    if koan is None:
        return {
            "success": False,
            "error": "KoanBridge недоступен — save_login требует koan",
        }

    if not _action_log:
        return {
            "success": False,
            "error": (
                "Нет записанных действий. "
                "Сначала выполни open/click/type "
                "для входа на сайт."
            ),
        }

    # Определяем домен из первого open
    domain = service
    if not domain:
        for step in _action_log:
            if step.get("action") == "open" and step.get("url"):
                domain = _get_domain(step["url"])
                break
    if not domain:
        return {"success": False, "error": "Не удалось определить домен. Укажи service."}

    # Получаем существующий credential (если есть)
    existing = koan.call("credential_get", service=domain)
    username = existing.get("username", "") if existing.get("success") else ""
    password = existing.get("password", "") if existing.get("success") else ""

    # Convert action_log into login_procedure entries.
    procedure = []
    detected_username = ""
    detected_password = ""

    for step in _action_log:
        entry = {"action": step["action"]}

        if step["action"] == "open":
            entry["url"] = step.get("url", "")
        elif step["action"] == "click":
            entry["selector"] = step.get("selector", "")
        elif step["action"] == "type":
            entry["selector"] = step.get("selector", "")
            text_val = step.get("text", "")
            # Определяем: это username или password?
            sel_lower = entry["selector"].lower()
            if any(k in sel_lower for k in ("login", "user", "email", "логин", "почта", "имя")):
                entry["field"] = "username"
                detected_username = text_val
            elif any(k in sel_lower for k in ("pass", "пароль", "secret")):
                entry["field"] = "password"
                detected_password = text_val
            else:
                # Fallback: first type step is usually login, second password.
                type_steps = [s for s in procedure if s.get("action") == "type"]
                if not type_steps:
                    entry["field"] = "username"
                    detected_username = text_val
                elif len(type_steps) == 1 and "field" not in entry:
                    entry["field"] = "password"
                    detected_password = text_val
                else:
                    entry["text"] = text_val  # оставляем как есть

        procedure.append(entry)

    # Сохраняем credential
    save_username = detected_username or username
    save_password = detected_password or password

    extra = {
        "login_procedure": procedure,
        "domain": domain,
        "verified": bool(verify_text),
        "verify_text": verify_text or "",
        "last_used": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "steps_count": len(procedure),
    }

    if existing.get("success"):
        # Обновляем существующий
        result = koan.call(
            "credential_update",
            service=domain,
            username=save_username,
            password=save_password,
            extra=extra,
        )
    else:
        # Создаём новый
        result = koan.call(
            "credential_save",
            service=domain,
            username=save_username,
            password=save_password,
            extra=extra,
        )

    if result.get("success"):
        # Очищаем лог после успешного сохранения
        saved_count = len(procedure)
        _action_log.clear()

        # Создаём скилл для этого ресурса (если новый)
        _ensure_login_skill(koan, domain, method="save_login", username=save_username)

        return {
            "success": True,
            "service": domain,
            "procedure_steps": saved_count,
            "username": save_username,
            "has_password": bool(save_password),
            "verified": bool(verify_text),
            "hint": (
                f"Процедура входа сохранена для '{domain}' "
                f"({saved_count} шагов). "
                f"В следующий раз используй action=auto_login, "
                f"url={domain} для автовхода."
            ),
        }

    return {
        "success": False,
        "error": f"Не удалось сохранить: {result.get('error', '?')}",
    }


# ──────────── Helpers: activity monitor pause ────────────

_activity_monitor_ref = None  # set by _resolve_activity_monitor


def _resolve_activity_monitor(koan=None):
    """Найти ActivityMonitor через KoanBridge или глобально."""
    global _activity_monitor_ref
    if _activity_monitor_ref is not None:
        return _activity_monitor_ref

    # Пытаемся через sys.modules найти activity_monitor.
    # ВАЖНО: snapshot через list(...) — sys.modules мутируется
    # фоновыми импортами в других тредах, иначе ловим
    # `RuntimeError: dictionary changed size during iteration`.
    modules_snapshot = list(sys.modules.items())
    for mod_name, mod in modules_snapshot:
        if hasattr(mod, 'ActivityMonitor'):
            # Ищем живой экземпляр в модулях consciousness / reflections
            for m2 in list(sys.modules.values()):
                am = getattr(m2, '_activity_monitor', None)
                if am and hasattr(am, 'pause_listeners'):
                    _activity_monitor_ref = am
                    return am
                # Часто activity_monitor прицеплен к Tools
                tools = getattr(m2, 'tools', None)
                if tools:
                    am = getattr(tools, 'activity_monitor', None)
                    if am and hasattr(am, 'pause_listeners'):
                        _activity_monitor_ref = am
                        return am
    _activity_monitor_ref = False  # не найден, не искать повторно
    return False


def _pause_activity_monitor():
    """Приостановить pynput listeners чтобы не глючила мышка."""
    am = _resolve_activity_monitor()
    if am and am is not False:
        try:
            am.pause_listeners()
        except Exception:
            pass


def _resume_activity_monitor():
    """Возобновить pynput listeners."""
    am = _resolve_activity_monitor()
    if am and am is not False:
        try:
            am.resume_listeners()
        except Exception:
            pass


# Smart login helpers.

# Heuristic fallback for CSS-selector-based form filling.

def _smart_login_in_pw_thread(url: str, username: str, password: str,
                               timeout: int) -> dict:
    """Автоматический вход: vision-агент → heuristic fallback.

    1. Открыть URL в видимом браузере
    2. Попробовать vision-login (AI смотрит скриншот и решает)
    3. Если vision недоступен/не сработал — CSS-селекторный heuristic
    """
    _ensure_browser(headless=False)
    _pause_activity_monitor()  # приостановить pynput — иначе глючит мышка

    steps_log = []

    try:
        return _smart_login_inner(
            url, username, password, timeout, steps_log)
    finally:
        _resume_activity_monitor()  # всегда восстановить pynput


def _smart_login_inner(url, username, password, timeout, steps_log):
    """Внутренняя логика smart_login (обёрнута в try/finally для resume).

    ВАЖНО: все вложенные функции получают оставшееся время от deadline,
    чтобы PW-поток завершился примерно в timeout секунд и не блокировал
    очередь executor'а надолго.
    """
    import time as _t
    _deadline = _t.monotonic() + timeout

    # ── Открыть страницу ──
    try:
        _page.goto(url, timeout=min(timeout, 30) * 1000, wait_until="load")
        steps_log.append({"action": "open", "url": url, "ok": True})
    except Exception as e:
        return {"success": False, "error": f"Не удалось открыть {url}: {e}",
                "steps": steps_log}

    # Подождать SPA-рендеринг (Telegram Web, React-SPA и т.д.)
    # Используем networkidle + fallback на 5с
    try:
        _page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    _page.wait_for_timeout(2000)  # ещё 2с запас для JS-mount

    # ── 1. Vision-based login (AI анализирует скриншот) ──
    vision_cfg = _find_vision_config(storage_dir=_storage_dir)
    if vision_cfg:
        remaining = max(int(_deadline - _t.monotonic()), 10)
        try:
            vr = _vision_login_loop(
                _page, username, password, vision_cfg, steps_log, remaining,
                get_storage_dir=_get_storage_dir,
                bring_to_front=_action_bring_to_front,
                hide_browser=_action_hide_browser,
                wait_for_obstacle_cleared=_wait_for_obstacle_cleared,
                detect_login_obstacle=_detect_login_obstacle_in_pw,
            )
            if vr.get("logged_in"):
                _save_state()
                return {
                    "success": True, "logged_in": True,
                    "url": _page.url, "title": _page.title(),
                    "steps": steps_log, "needs_save": True,
                    "method": "vision",
                }
            # Vision не подтвердил вход — попробуем heuristic
            steps_log.append({"action": "vision_inconclusive",
                             "error": vr.get("error", "not logged in"),
                             "ok": False})
        except Exception as e:
            steps_log.append({"action": "vision_error",
                             "error": str(e)[:200], "ok": False})

    # ── 2. Heuristic fallback (CSS-селекторы) ──
    remaining = max(int(_deadline - _t.monotonic()), 10)
    return _heuristic_login_on_page(
        _page, url, username, password, steps_log, remaining)


def _heuristic_login_on_page(page, url: str, username: str, password: str,
                              steps_log: list, timeout: int) -> dict:
    """Heuristic-логин на уже открытой странице (CSS-селекторный подход)."""

    # Если нет полей ввода — ищем кнопку alt-логина
    _smart_click_alt_login(page, steps_log)

    # Найти и заполнить форму
    filled = _smart_fill_form(page, username, password, steps_log, timeout)

    if filled.get("submitted"):
        page.wait_for_timeout(3000)  # ждём навигацию / проверку

        # 2-step login: если ввели только логин → после submit может
        # появиться отдельная страница с паролем
        if filled.get("filled_user") and not filled.get("filled_pass"):
            fill2 = _smart_fill_form(
                page, "", password, steps_log, timeout)
            if fill2.get("submitted"):
                page.wait_for_timeout(3000)

    # Check for captcha, 2FA, or device verification.
    obstacle = _detect_login_obstacle_in_pw(page)
    obstacle_type = obstacle.get("obstacle")

    if obstacle_type in ("captcha", "2fa", "verification"):
        steps_log.append({"action": "wait_human", "obstacle": obstacle_type,
                         "detail": obstacle.get("details", ""), "ok": True})
        # Show browser window for user to solve captcha/2FA
        _action_bring_to_front(page)
        # Use the remaining timeout window, capped at 120 seconds.
        cleared = _wait_for_obstacle_cleared(page, max_wait=min(timeout, 120))
        # Hide browser back off-screen after user action
        _action_hide_browser(page)
        if cleared:
            steps_log.append({"action": "obstacle_cleared", "ok": True})
            page.wait_for_timeout(2000)

            obstacle2 = _detect_login_obstacle_in_pw(page)
            if obstacle2.get("obstacle") == "login_page":
                refilled = _smart_fill_form(
                    page, username, password, steps_log, timeout)
                if refilled.get("submitted"):
                    page.wait_for_timeout(3000)
        else:
            actual_wait = min(timeout, 120)
            steps_log.append({"action": "wait_human_timeout", "ok": False})
            return {
                "success": False,
                "error": f"Таймаут ожидания решения captcha/2FA ({actual_wait}с)",
                "steps": steps_log, "url": page.url,
            }

    _save_state()

    # Финальная проверка — мы залогинены?
    final_obstacle = _detect_login_obstacle_in_pw(page)
    logged_in = final_obstacle.get("obstacle") is None

    return {
        "success": True,
        "logged_in": logged_in,
        "url": page.url,
        "title": page.title(),
        "steps": steps_log,
        "needs_save": True,  # сигнал: нужно сохранить процедуру
    }


def _smart_click_alt_login(page, steps_log: list) -> bool:
    """Click an alternate login button when the real form is hidden."""
    # If a visible login field already exists, do nothing.
    quick_selectors = [
        'input[type="email"]:not([style*="display:none"])',
        'input[type="text"]:not([style*="display:none"]):not([name*="search" i])',
        'input[type="tel"]:not([style*="display:none"])',
        'input[type="password"]:not([style*="display:none"])',
        'input[name*="login" i]:not([type="hidden"])',
        'input[name*="phone" i]:not([type="hidden"])',
    ]
    for sel in quick_selectors:
        try:
            el = page.query_selector(sel)
            if el and el.is_visible():
                return False  # форма уже видна
        except Exception:
            continue

    # No visible form yet, so look for an alternate login switch.
    alt_login_texts = [
        "по номеру телефона", "by phone number", "log in by phone",
        "вход по номеру", "use phone", "phone number",
        "войти по паролю", "use password", "use email",
        "войти с паролем", "другой способ", "sign in with password",
        "log in by email", "email or phone", "sign in with email",
    ]

    try:
        clicked = page.evaluate("""(texts) => {
            const candidates = [
                ...document.querySelectorAll('button, a, [role="button"], span[onclick], div[onclick]')
            ];
            for (const el of candidates) {
                const t = (el.innerText || el.textContent || '').toLowerCase().trim();
                if (t.length > 80) continue;
                if (texts.some(w => t.includes(w)) && el.offsetParent !== null) {
                    el.click();
                    return t.slice(0, 60);
                }
            }
            return null;
        }""", alt_login_texts)
        if clicked:
            steps_log.append({"action": "click_alt_login", "text": clicked,
                             "ok": True})
            page.wait_for_timeout(2000)  # подождать появление формы
            return True
    except Exception as e:
        steps_log.append({"action": "click_alt_login", "ok": False,
                         "error": str(e)[:100]})

    return False


def _smart_fill_form(page, username: str, password: str,
                     steps_log: list, timeout: int) -> dict:
    """Найти поля логин/пароль на странице и заполнить.

    Поиск по приоритету:
    1. visible input[type=email/text] с name/autocomplete содержащим login/email/user
    2. visible input[type=password]
    3. submit-кнопка

    Returns: dict(filled_user=bool, filled_pass=bool, submitted=bool)
    """
    result = {"filled_user": False, "filled_pass": False, "submitted": False}
    pw_timeout = min(timeout, 10) * 1000

    # ── Ищем поле логина ──
    login_selectors = [
        'input[autocomplete="username"]:not([type="hidden"])',
        'input[autocomplete="email"]:not([type="hidden"])',
        'input[type="email"]:not([style*="display:none"])',
        'input[name*="login" i]:not([type="hidden"])',
        'input[name*="email" i]:not([type="hidden"])',
        'input[name*="user" i]:not([type="hidden"])',
        'input[name*="phone" i]:not([type="hidden"])',
        'input[type="text"]:not([style*="display:none"]):not([name*="search" i])',
        'input[type="tel"]:not([style*="display:none"])',
    ]

    login_field = None
    login_selector = ""
    for sel in login_selectors:
        try:
            el = page.query_selector(sel)
            if el and el.is_visible():
                login_field = el
                login_selector = sel
                break
        except Exception:
            continue

    if login_field and username:
        try:
            login_field.fill(username)
            result["filled_user"] = True
            steps_log.append({"action": "type", "selector": login_selector,
                            "field": "username", "ok": True})
        except Exception as e:
            steps_log.append({"action": "type", "selector": login_selector,
                            "field": "username", "ok": False,
                            "error": str(e)[:100]})

    # ── Ищем поле пароля ──
    password_selectors = [
        'input[type="password"]:not([style*="display:none"])',
        'input[autocomplete="current-password"]:not([type="hidden"])',
    ]

    pass_field = None
    pass_selector = ""
    for sel in password_selectors:
        try:
            el = page.query_selector(sel)
            if el and el.is_visible():
                pass_field = el
                pass_selector = sel
                break
        except Exception:
            continue

    if pass_field and password:
        try:
            pass_field.fill(password)
            result["filled_pass"] = True
            steps_log.append({"action": "type", "selector": pass_selector,
                            "field": "password", "ok": True})
        except Exception as e:
            steps_log.append({"action": "type", "selector": pass_selector,
                            "field": "password", "ok": False,
                            "error": str(e)[:100]})

    # ── Отправляем форму ──
    if result["filled_user"] or result["filled_pass"]:
        submitted = _smart_submit_form(page, steps_log, pw_timeout)
        result["submitted"] = submitted

    return result


def _smart_submit_form(page, steps_log: list, pw_timeout: int) -> bool:
    """Найти и нажать кнопку submit / войти / sign in."""
    # Сначала ищем кнопки с текстом входа
    submit_selectors = [
        'button[type="submit"]',
        'input[type="submit"]',
    ]

    # Кнопки с текстом
    button_texts = [
        "войти", "вход", "sign in", "log in", "login", "continue",
        "далее", "next", "submit", "продолжить", "enter",
    ]

    for sel in submit_selectors:
        try:
            el = page.query_selector(sel)
            if el and el.is_visible():
                el.click(timeout=pw_timeout)
                steps_log.append({"action": "click", "selector": sel, "ok": True})
                return True
        except Exception:
            continue

    # JS-поиск кнопок по тексту
    try:
        found = page.evaluate("""(texts) => {
            const buttons = [
                ...document.querySelectorAll(
                    'button, a[role="button"], [type="submit"], div[role="button"]'
                )
            ];
            for (const btn of buttons) {
                const t = (btn.innerText || btn.value || '').toLowerCase().trim();
                if (texts.some(w => t.includes(w)) && btn.offsetParent !== null) {
                    btn.click();
                    return btn.tagName + ':' + t.slice(0, 30);
                }
            }
            return null;
        }""", button_texts)
        if found:
            steps_log.append({"action": "click", "selector": f"button:{found}",
                            "ok": True})
            return True
    except Exception:
        pass

    # Fallback: нажать Enter на последнем поле
    try:
        page.keyboard.press("Enter")
        steps_log.append({"action": "press", "key": "Enter", "ok": True})
        return True
    except Exception:
        pass

    return False


def _wait_for_obstacle_cleared(page, max_wait: int = 120) -> bool:
    """Ждать пока пользователь решит captcha/2FA (поллинг).

    Проверяет каждые 3 сек: если obstacle исчез или URL сменился → cleared.
    Максимум max_wait секунд (default 120 = 2 мин).
    """
    start_url = page.url
    import time as _t
    deadline = _t.time() + max_wait

    while _t.time() < deadline:
        page.wait_for_timeout(3000)  # 3 сек между проверками

        try:
            # URL сменился → вероятно перешли дальше
            if page.url != start_url:
                return True

            obstacle = _detect_login_obstacle_in_pw(page)
            if obstacle.get("obstacle") not in ("captcha", "2fa", "verification"):
                return True
        except Exception:
            return True  # страница закрылась/сменилась

    return False


def _convert_steps_to_procedure(steps: list) -> list:
    """Конвертировать steps_log из smart_login в формат login_procedure.

    smart_login записывает: {action, selector?, field?, key?, ok}
    login_procedure ожидает: {action, url?, selector?, field?, text?, key?}
    """
    procedure = []
    for step in steps:
        if not step.get("ok"):
            continue
        act = step.get("action", "")
        if act == "open":
            procedure.append({"action": "open", "url": step.get("url", "")})
        elif act == "type":
            entry = {"action": "type", "selector": step.get("selector", "")}
            if step.get("field"):
                entry["field"] = step["field"]
            procedure.append(entry)
        elif act == "click":
            procedure.append({"action": "click",
                            "selector": step.get("selector", "")})
        elif act == "press":
            procedure.append({"action": "press",
                            "key": step.get("key", "Enter")})
        elif act == "wait_human":
            procedure.append({"action": "sleep", "seconds": 5})
    return procedure


def _auto_login_in_pw_thread(domain: str, procedure: list, username: str,
                              password: str, headless: bool, timeout: int) -> dict:
    """Воспроизвести процедуру входа в PW-потоке."""
    _ensure_browser(headless=headless)
    _pause_activity_monitor()  # приостановить pynput
    page = _require_page()

    results = []
    try:
        for i, step in enumerate(procedure):
            act = step.get("action", "")
            try:
                if act == "open":
                    url = step.get("url", "")
                    page.goto(url, timeout=timeout * 1000, wait_until="load")
                    results.append({"step": i, "action": "open", "url": url, "ok": True})

                elif act == "click":
                    sel = step.get("selector", "")
                    pw_timeout = min(timeout, 15) * 1000
                    try:
                        page.click(sel, timeout=pw_timeout)
                    except Exception:
                        # JS-click fallback
                        el = page.query_selector(sel)
                        if el:
                            el.evaluate("el => el.click()")
                        else:
                            results.append({"step": i, "action": "click", "selector": sel,
                                           "ok": False, "error": "not found"})
                            continue
                    page.wait_for_timeout(500)
                    results.append({"step": i, "action": "click", "selector": sel, "ok": True})

                elif act == "type":
                    sel = step.get("selector", "")
                    field = step.get("field", "")
                    if field == "username":
                        text_val = username
                    elif field == "password":
                        text_val = password
                    else:
                        text_val = step.get("text", "")

                    pw_timeout = min(timeout, 15) * 1000
                    page.fill(sel, text_val, timeout=pw_timeout)
                    results.append({"step": i, "action": "type", "selector": sel,
                                   "field": field or "literal", "ok": True})

                elif act == "wait":
                    sel = step.get("selector", "")
                    page.wait_for_selector(sel, timeout=timeout * 1000)
                    results.append({"step": i, "action": "wait", "selector": sel, "ok": True})

                elif act == "press":
                    key = step.get("key", "Enter")
                    sel = step.get("selector", "")
                    if sel:
                        try:
                            page.click(sel, timeout=min(timeout, 10) * 1000)
                            page.wait_for_timeout(100)
                        except Exception:
                            pass
                    page.keyboard.press(key)
                    page.wait_for_timeout(500)
                    results.append({"step": i, "action": "press", "key": key, "ok": True})

                elif act == "sleep":
                    secs = step.get("seconds", 3)
                    page.wait_for_timeout(int(secs) * 1000)
                    results.append({"step": i, "action": "sleep", "seconds": secs, "ok": True})

            except Exception as e:
                results.append({"step": i, "action": act,
                               "ok": False, "error": f"{type(e).__name__}: {str(e)[:150]}"})

        _save_state()
    finally:
        _resume_activity_monitor()  # всегда восстановить pynput

    return {
        "success": True,
        "url": page.url,
        "title": page.title(),
        "steps": results,
        "total_steps": len(procedure),
        "ok_steps": sum(1 for r in results if r.get("ok")),
    }


def _action_auto_login(koan, url: str, headless: bool, timeout: int,
                       *, service: str = "") -> dict:
    """Автоматический вход используя сохранённую процедуру."""
    if koan is None:
        return {"success": False, "error": "KoanBridge недоступен — auto_login требует koan"}

    if not url:
        return {
            "success": False,
            "error": "URL не указан. Укажи url сайта для автовхода.",
        }

    domain = _get_domain(url)

    # Получаем credential: сначала по service (если передан), потом по домену
    cred = None
    for lookup in ([service, domain] if service else [domain]):
        if not lookup:
            continue
        cred = koan.call("credential_get", service=lookup)
        if cred.get("success"):
            break

    if not cred or not cred.get("success"):
        return {
            "success": False,
            "error": (
                f"Нет сохранённых данных для '{domain}'. "
                "Сначала войди вручную и вызови save_login."
            ),
        }

    extra = cred.get("extra", {})
    procedure = extra.get("login_procedure")

    username = cred.get("username", "")
    password = cred.get("password", "")
    lookup_service = service or domain

    if not procedure or not isinstance(procedure, list):
        # No stored procedure, fall back to smart form filling.
        if not username and not password:
            return {
                "success": False,
                "error": f"Для '{domain}' нет ни login_procedure, ни credentials.",
            }
        try:
            # smart_login: таймаут = переданный timeout + 30с запас (мин 60с)
            _future_timeout = max(timeout + 30, 60)
            executor = _get_executor()
            future = executor.submit(
                _smart_login_in_pw_thread,
                url, username, password, timeout,
            )
            result = future.result(timeout=_future_timeout)
        except concurrent.futures.TimeoutError:
            return {"success": False, "error": f"Таймаут smart_login ({_future_timeout}с)"}
        except Exception as e:
            return {"success": False,
                    "error": f"Ошибка smart_login: {type(e).__name__}: {str(e)[:300]}"}

        # Если smart_login прошёл и вход успешен — сохраняем процедуру
        if result.get("success") and result.get("logged_in"):
            try:
                sl_steps = result.get("steps", [])
                procedure_to_save = _convert_steps_to_procedure(sl_steps)
                if procedure_to_save:
                    save_extra = dict(extra)
                    save_extra["login_procedure"] = procedure_to_save
                    save_extra["domain"] = domain
                    save_extra["smart_login"] = True
                    save_extra["last_used"] = time.strftime(
                        "%Y-%m-%dT%H:%M:%S")
                    save_extra["steps_count"] = len(procedure_to_save)
                    koan.call("credential_update",
                              service=lookup_service,
                              extra=save_extra)
            except Exception:
                pass

        result["service"] = domain
        result["method"] = "smart_login"
        return result

    # Воспроизводим процедуру в PW-потоке
    try:
        result = _run_in_pw_thread(
            _auto_login_in_pw_thread,
            domain, procedure, username, password, headless, timeout,
        )
    except concurrent.futures.TimeoutError:
        return {"success": False, "error": "Таймаут auto_login (120с)"}
    except Exception as e:
        return {"success": False, "error": f"Ошибка auto_login: {type(e).__name__}: {str(e)[:300]}"}

    # ── Детекция captcha / 2FA после воспроизведения шагов ──
    if result.get("success"):
        try:
            obstacle = _run_in_pw_thread(
                lambda: _detect_login_obstacle_in_pw(_page)
            )
            obstacle_type = obstacle.get("obstacle")
            if obstacle_type in ("captcha", "2fa"):
                result["needs_human"] = True
                result["obstacle"] = obstacle_type
                result["obstacle_detail"] = obstacle.get("details", "")

                if obstacle_type == "captcha":
                    result["hint"] = (
                        "Обнаружена CAPTCHA! Действия:\n"
                        "1. Если браузер headless — перезапусти: "
                        "action=auto_login, url=" + url + ", "
                        "headless=false\n"
                        "2. Сделай скриншот: action=screenshot\n"
                        "3. Покажи пользователю и попроси решить captcha\n"
                        "4. После решения: action=read "
                        "для проверки входа"
                    )
                else:
                    result["hint"] = (
                        "Требуется код подтверждения (2FA)! Действия:\n"
                        "1. Если браузер headless — перезапусти: "
                        "action=auto_login, url=" + url + ", "
                        "headless=false\n"
                        "2. Сделай скриншот: action=screenshot\n"
                        "3. Покажи пользователю и попроси ввести код\n"
                        "4. Введи код: action=type, selector=<поле кода>, text=<код>\n"
                        "5. Нажми Enter: action=press, text=Enter\n"
                        "6. Проверь вход: action=read"
                    )
            elif obstacle_type == "login_page":
                result["needs_human"] = False
                result["login_failed"] = True
                result["hint"] = (
                    "Вход не удался — страница логина "
                    "всё ещё отображается. "
                    "Возможно изменилась структура страницы. "
                    "Войди вручную и вызови save_login "
                    "для обновления процедуры."
                )
        except Exception:
            pass

    # Обновляем last_used
    try:
        koan.call("credential_update", service=lookup_service,
                  extra={"last_used": time.strftime("%Y-%m-%dT%H:%M:%S")})
    except Exception:
        pass

    # Проверяем verify_text (если задан)
    verify = extra.get("verify_text", "")
    if verify and result.get("success") and not result.get("needs_human"):
        try:
            page_text = _run_in_pw_thread(lambda: _extract_page_text(_page, max_length=5000))
            if verify.lower() in page_text.lower():
                result["verified"] = True
                result["verify_text"] = verify
            else:
                result["verified"] = False
                result["verify_warning"] = (
                    f"Текст '{verify}' не найден на странице "
                    "— возможно вход не удался"
                )
        except Exception:
            pass

    # Create a reusable skill when login succeeds without blockers.
    if result.get("success") and not result.get("needs_human") and not result.get("login_failed"):
        _ensure_login_skill(koan, domain, method="auto_login", username=username)

    result["service"] = domain
    return result


def _action_close() -> dict:
    """Закрыть браузер."""
    # close тоже выполняем в PW-потоке (если был запущен)
    try:
        _run_in_pw_thread(_close_browser)
    except Exception:
        _close_browser()
    return {
        "success": True,
        "status": "closed",
    }


def _inject_cookies_in_pw_thread(cookies, url, headless, koan):
    """Инжектировать cookies в Playwright context (вызывается в PW-потоке).

    После инжекции cookies опционально навигирует на URL.
    """
    _ensure_browser(headless=headless, koan=koan)

    injected = 0
    errors = 0

    for cookie in cookies:
        try:
            pw_cookie = {
                "name": cookie["name"],
                "value": cookie["value"],
                "domain": cookie["domain"],
                "path": cookie.get("path", "/"),
                "httpOnly": cookie.get("httpOnly", False),
                "secure": cookie.get("secure", False),
                "sameSite": cookie.get("sameSite", "Lax"),
            }
            if cookie.get("expires", -1) > 0:
                pw_cookie["expires"] = cookie["expires"]

            _context.add_cookies([pw_cookie])
            injected += 1
        except Exception:
            errors += 1

    _save_state()

    result = {
        "success": True,
        "injected": injected,
        "errors": errors,
        "total": len(cookies),
    }

    # Навигация на URL после инжекции
    if url:
        target = url if url.startswith("http") else f"https://{url}"
        try:
            _page.goto(target, timeout=30_000, wait_until="load")
            result["url"] = _page.url
            result["title"] = _page.title()
        except Exception as e:
            result["navigate_error"] = str(e)[:200]

    return result


def _ensure_login_skill(koan, domain, method, username=""):
    """Create a reusable skill entry for a resource login flow."""
    if koan is None:
        return

    try:
        # Check whether a login skill already exists for this domain.
        existing = koan.call("skill_list")
        if existing.get("success"):
            for skill in existing.get("skills", []):
                # Domain in keywords means the skill already exists.
                keywords = skill.get("keywords", [])
                if domain in keywords or domain.replace(".", "_") in keywords:
                    return

        # Build a short access plan based on the login method.
        if method == "import_cookies":
            plan = (
                f"1. plugin:web_browser action=import_cookies, url=https://{domain}\n"
                f"2. plugin:web_browser action=extract_feed (или action=read)\n"
                f"3. Если auth_state=login_page → action=auto_login, url={domain}\n"
                f"4. Если captcha/2FA → headless=false, screenshot, запрос к пользователю"
            )
        elif method == "save_login":
            plan = (
                f"1. plugin:web_browser action=auto_login, url=https://{domain}\n"
                f"2. Если captcha/2FA → headless=false, screenshot, запрос к пользователю\n"
                f"3. plugin:web_browser action=extract_feed (или action=read)\n"
                f"4. Если процедура не работает → войти вручную + save_login"
            )
        else:  # auto_login
            plan = (
                f"1. plugin:web_browser action=auto_login, url=https://{domain}\n"
                f"2. plugin:web_browser action=extract_feed (или action=read)\n"
                f"3. Если нужна повторная авторизация "
                f"→ action=import_cookies, url={domain}\n"
                f"4. Если captcha/2FA → headless=false, screenshot, запрос к пользователю"
            )

        user_info = f" (user: {username})" if username else ""
        skill_data = {
            "skill_type": "execute",
            "keywords": [domain, domain.split(".")[0], "вход", "логин", "login", "авторизация"],
            "trigger_hint": f"Доступ к {domain} и чтение контента с {domain}",
            "response_format": "",
            "plan_template": plan,
            "tools_hint": "plugin:web_browser (import_cookies / auto_login / extract_feed / read)",
            "uses": 0,
            "successes": 0,
            "failures": 0,
            "builtin": False,
        }

        koan.call(
            "skills_add",
            title=f"Вход на {domain}{user_info}",
            description=(
                f"Процедура доступа к авторизованному контенту на {domain}. "
                f"Метод: {method}. Credentials сохранены в credential store."
            ),
            data=skill_data,
        )
    except Exception:
        pass  # Не критично — скилл просто удобство


def _action_import_cookies(koan, domain, browser_name, url, headless, timeout):
    """Импортировать cookies из Chrome/Edge в Playwright для доступа к
    авторизованным страницам без повторного входа.

    Алгоритм:
    1. Читаем cookies из SQLite БД Chrome/Edge (зашифрованы AES-256-GCM + DPAPI)
    2. Расшифровываем каждое значение
    3. Инжектируем в Playwright BrowserContext
    4. Опционально навигируем на URL и проверяем auth_state
    """
    if not domain and not url:
        return {
            "success": False,
            "error": "Укажи url или service (домен) для импорта cookies. "
                     "Пример: action=import_cookies, url=mail.ru",
        }

    if not domain:
        domain = _get_domain(url)

    # 1. Читаем cookies из браузера
    read_result = _read_browser_cookies(domain, browser_name)
    if not read_result.get("success"):
        return read_result

    cookies = read_result.get("cookies", [])
    if not cookies:
        return {
            "success": False,
            "error": f"Cookies для '{domain}' не найдены в {browser_name}. "
                     f"Убедись что ты залогинен в {browser_name} на {domain}.",
            "browser": browser_name,
        }

    # 2. Инжектируем в Playwright
    target_url = url or f"https://{domain}"
    try:
        result = _run_in_pw_thread(
            _inject_cookies_in_pw_thread,
            cookies, target_url, headless, koan,
        )
    except concurrent.futures.TimeoutError:
        return {"success": False, "error": "Таймаут инжекции cookies (120с)"}
    except Exception as e:
        return {"success": False, "error": f"Ошибка инжекции: {type(e).__name__}: {str(e)[:300]}"}

    result["domain"] = domain
    result["browser"] = browser_name
    result["hint"] = (
        f"Импортировано {result.get('injected', 0)} cookies из {browser_name} для '{domain}'. "
        f"Теперь используй action=read или action=extract_feed для чтения контента. "
        f"Если сайт требует повторный вход — используй action=auto_login."
    )

    # Создаём скилл для этого ресурса (если новый)
    _ensure_login_skill(koan, domain, method="import_cookies")

    return result

# Playwright-thread dispatch.

def _dispatch_in_pw_thread(action, headless, koan, url, selector, text,
                            path, script, direction, wait_for, max_length,
                            full_page, timeout, click_x, click_y, max_screens,
                            no_focus=False):
    """Run one browser action inside the dedicated Playwright thread."""
    _ensure_browser(headless=headless, koan=koan)

    if action == "open":
        return _action_open(_page, url, timeout, wait_for)
    elif action == "read":
        return _action_read(_page, selector, max_length)
    elif action == "click":
        return _action_click(_page, selector, timeout)
    elif action == "click_xy":
        return _action_click_xy(_page, click_x, click_y)
    elif action == "type":
        return _action_type(_page, selector, text, timeout)
    elif action == "press":
        return _action_press(_page, text, selector, timeout)
    elif action == "screenshot":
        return _action_screenshot(_page, path, full_page, koan)
    elif action == "evaluate":
        return _action_evaluate(_page, script)
    elif action == "extract_feed":
        return _action_extract_feed(_page)
    elif action == "scan":
        return _action_scan(_page, max_screens, koan)
    elif action == "wait":
        return _action_wait(_page, selector, timeout)
    elif action == "cookies":
        return _action_cookies(_page)
    elif action == "navigate":
        return _action_navigate(_page, direction, timeout)
    elif action == "bring_to_front":
        return _action_bring_to_front(_page, no_focus=no_focus)
    elif action == "hide_browser":
        return _action_hide_browser(_page)
    else:
        return {
            "success": False,
            "error": (
                f"Неизвестное действие: {action}. "
                "Доступные: open, read, click, click_xy, type, screenshot, "
                "evaluate, extract_feed, wait, cookies, navigate, bring_to_front, "
                "save_login, auto_login, close"
            ),
        }


# Plugin entry point.

def run(**kwargs) -> dict:
    """Route one plugin action through the Playwright worker thread."""
    action = kwargs.get("action", "").lower().strip()
    koan = kwargs.get("koan")

    if not action:
        return {
            "success": False,
            "error": (
                "Не указан action. Доступные: open, read, click, click_xy, "
                "type, screenshot, evaluate, extract_feed, wait, cookies, navigate, "
                "import_cookies, save_login, auto_login, close"
            ),
        }

    # close не требует запущенного браузера
    if action == "close":
        _action_log.clear()
        return _action_close()

    # save_login работает с KoanBridge, не с Playwright напрямую
    if action == "save_login":
        service = kwargs.get("service", "").strip()
        verify_text = kwargs.get("verify_text", "").strip()
        return _action_save_login(koan, service, verify_text)

    # import_cookies: импорт cookies из Chrome/Edge
    if action == "import_cookies":
        url = kwargs.get("url", "").strip()
        service = kwargs.get("service", "").strip()
        browser_name = kwargs.get("browser", "chrome").lower().strip()
        headless = str(kwargs.get("headless", "true")).lower() in ("true", "1", "yes")
        try:
            timeout = int(kwargs.get("timeout", 30))
        except (ValueError, TypeError):
            timeout = 30
        return _action_import_cookies(koan, service or _get_domain(url) if url else service,
                                       browser_name, url, headless, timeout)

    # auto_login: загружает процедуру из credentials и воспроизводит
    if action == "auto_login":
        url = kwargs.get("url", "").strip()
        headless = str(kwargs.get("headless", "true")).lower() in ("true", "1", "yes")
        service = kwargs.get("service", "").strip()
        try:
            timeout = int(kwargs.get("timeout", 30))
        except (ValueError, TypeError):
            timeout = 30
        return _action_auto_login(koan, url, headless, timeout, service=service)

    # Параметры
    url = kwargs.get("url", "").strip()
    selector = kwargs.get("selector", "").strip()
    text = kwargs.get("text", "")
    path = kwargs.get("path", "").strip()
    script = kwargs.get("script", "")
    direction = kwargs.get("direction", "")
    wait_for = kwargs.get("wait_for", "load").strip()
    max_length = int(kwargs.get("max_length", 10000))
    full_page = str(kwargs.get("full_page", "false")).lower() in ("true", "1", "yes")
    headless = str(kwargs.get("headless", "true")).lower() in ("true", "1", "yes")

    # Координаты для click_xy
    try:
        click_x = int(kwargs.get("x", 0))
    except (ValueError, TypeError):
        click_x = 0
    try:
        click_y = int(kwargs.get("y", 0))
    except (ValueError, TypeError):
        click_y = 0

    try:
        timeout = int(kwargs.get("timeout", 30))
    except (ValueError, TypeError):
        timeout = 30

    try:
        max_screens = int(kwargs.get("max_screens", 15))
    except (ValueError, TypeError):
        max_screens = 15

    # bring_to_front: by default we now do NOT steal focus from the
    # foreground app (the user may be typing). Callers that really need
    # to raise the window above everything must pass no_focus="false".
    no_focus = str(kwargs.get("no_focus", "true")).lower() in ("true", "1", "yes")

    try:
        # Все Playwright-операции в выделенном потоке
        result = _run_in_pw_thread(
            _dispatch_in_pw_thread,
            action, headless, koan, url, selector, text,
            path, script, direction, wait_for, max_length,
            full_page, timeout, click_x, click_y, max_screens,
            no_focus,
        )

        # After open, expose any saved login flow without generating guard noise.
        if action == "open" and result.get("success") and koan:
            # RG-10: mirror navigation to surface_transitions in the graph.
            try:
                em = getattr(koan, "_entity_manager", None)
                if em is not None and url:
                    from .surface_graph import record_open_transition
                    record_open_transition(em, url=result.get("url") or url,
                                           trigger="open")
            except Exception:
                pass
            try:
                domain = _get_domain(url)
                # Use credential_list first to avoid false failure events.
                cred_list = koan.call("credential_list")
                cred = None
                if cred_list.get("success"):
                    for c in cred_list.get("credentials", []):
                        if c.get("service") == domain:
                            cred = c
                            break
                if cred:
                    extra = cred.get("extra", {})
                    if extra.get("login_procedure"):
                        result["saved_login"] = {
                            "service": domain,
                            "username": cred.get("username", ""),
                            "procedure_steps": len(extra["login_procedure"]),
                            "last_used": extra.get("last_used", ""),
                            "verified": extra.get("verified", False),
                        }
                        result["hint"] = (
                            f"Для '{domain}' есть сохранённая процедура входа "
                            f"({len(extra['login_procedure'])} шагов, user: {cred.get('username', '?')}). "
                            f"Используй action=auto_login, "
                            f"url={url} для автоматического входа."
                        )
            except Exception:
                pass

        return result
    except RuntimeError as e:
        # Playwright не установлен
        return {"success": False, "error": str(e)}
    except concurrent.futures.TimeoutError:
        return {"success": False, "error": "Таймаут операции браузера (120с)", "action": action}
    except Exception as e:
        err = f"{type(e).__name__}: {str(e)[:500]}"
        # On hard browser closure, try to reset state for the next call.
        if "Target page, context or browser has been closed" in str(e):
            try:
                _run_in_pw_thread(_close_browser)
            except Exception:
                pass
            err += " (браузер закрыт, откройте заново через action=open)"
        return {"success": False, "error": err, "action": action}
