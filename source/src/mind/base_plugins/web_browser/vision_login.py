"""web_browser.vision_login - vision-guided login helpers.

Separated from the package root so web_browser/__init__.py can stay focused on
browser lifecycle, action dispatch, and high-level login routing.
"""

from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path


_VISION_LOGIN_SYSTEM = """\
You are a web login automation assistant. You see a screenshot of a web page \
and a list of interactive elements on it.
Your goal: log into the website using the provided credentials.

RULES:
- If you see a QR code screen with a button like "Log in by phone number" / \
"Войти по номеру телефона" — click that button first.
- If there's a phone/email/login input field — use type_username to fill it.
- If there's a password field — use type_password to fill it.
- After filling fields, click the submit/login/next/continue button.
- If you see CAPTCHA, "не робот", verification code, or 2FA prompt — \
use wait_human (the human user will solve it).
- If the page asks for device/app confirmation ("подтвердите вход", \
"confirm in app", QR code, camera scan, push notification, VK ID, \
"получить код", "другим способом") — use wait_human.
- If the page looks like a logged-in state (inbox, feed, profile, dashboard, \
messages) — use done.
- Sometimes elements take a moment to appear — use wait if the page seems \
to be loading or if you just clicked something.
- Only perform ONE action per response.
- Always look at BOTH the screenshot AND the elements list.

Respond with EXACTLY ONE JSON object (no markdown fences, no extra text):
{"action":"click","idx":N,"reason":"..."}
{"action":"type_username","idx":N,"reason":"..."}
{"action":"type_password","idx":N,"reason":"..."}
{"action":"press_enter","reason":"..."}
{"action":"wait","seconds":3,"reason":"..."}
{"action":"wait_human","reason":"captcha or verification needed"}
{"action":"done","reason":"login successful"}
{"action":"fail","reason":"cannot proceed because..."}
"""


def _find_vision_config(storage_dir: Path | str | None = None) -> dict | None:
    """Найти конфигурацию vision-модели из ollama_config.json.

    Возвращает {model, base_url, api_key, cloud_name} или None.
    """
    config_paths = []
    # Frozen mode: exe = build/mind/koan/koan.exe -> build/data/_config/
    if getattr(sys, 'frozen', False):
        exe_dir = Path(sys.executable).parent
        config_paths.append(
            exe_dir.parent.parent / "data" / "_config" / "ollama_config.json")
    # Dev mode
    config_paths.append(
        Path(__file__).resolve().parents[3] / "data" / "_config" / "ollama_config.json")
    config_paths.append(
        Path(__file__).resolve().parents[4] / "build" / "data" / "_config" / "ollama_config.json")
    # From storage dir
    if storage_dir:
        storage_path = Path(storage_dir)
        config_paths.append(
            storage_path.parent.parent / "data" / "_config" / "ollama_config.json")

    config_data = None
    for path in config_paths:
        try:
            if path.exists():
                config_data = json.loads(path.read_text(encoding='utf-8'))
                break
        except Exception:
            continue

    if not config_data:
        return None

    profiles = config_data.get("model_profiles", {})
    vision_keywords = (
        "gpt-4o", "gpt-4-turbo", "gpt-4.1", "claude-3", "claude-4",
        "gemini", "qwen-vl", "llava", "pixtral", "internvl",
        "mimo-v2-omni", "minicpm-v", "molmo", "moondream",
    )

    for key, profile in profiles.items():
        compat = profile.get("compat", {})
        model = profile.get("model", "").lower()
        if compat.get("supports_vision") or any(vk in model for vk in vision_keywords):
            base_url = (
                profile.get("cloud_base_url", "")
                or {"openrouter": "https://openrouter.ai/api",
                    "openai": "https://api.openai.com"}.get(
                        profile.get("cloud_name", ""), "")
            )
            api_key = profile.get("api_key", "")
            if base_url and api_key:
                return {
                    "model": profile.get("model", key),
                    "base_url": base_url.rstrip("/"),
                    "api_key": api_key,
                    "cloud_name": profile.get("cloud_name", ""),
                }
    return None


def _call_vision_api(cfg: dict, system: str, prompt: str, img_b64: str) -> str:
    """Вызвать vision API напрямую через HTTP. Возвращает текст ответа."""
    import requests as _req

    url = f"{cfg['base_url']}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg['api_key']}",
    }
    if cfg.get("cloud_name") == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/koan-ai"
        headers["X-OpenRouter-Title"] = "Koan AI"

    # Detect actual image MIME from base64 header bytes
    mime = "image/png"
    try:
        header = base64.b64decode(img_b64[:32])[:4]
        if header[:3] == b'\xff\xd8\xff':
            mime = "image/jpeg"
        elif header[:4] in (b'RIFF', b'WEBP'):
            mime = "image/webp"
    except Exception:
        pass
    img_url = f"data:{mime};base64,{img_b64}"

    payload = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": img_url}},
            ]},
        ],
        "max_tokens": 1024,
        "temperature": 0.05,
    }

    resp = _req.post(url, json=payload, headers=headers, timeout=60)
    resp.raise_for_status()
    data = resp.json()

    choices = data.get("choices", [])
    if choices:
        return choices[0].get("message", {}).get("content", "") or ""
    return ""


def _get_interactive_elements(page) -> list:
    """Получить интерактивные элементы страницы и сохранить ссылки в window.__koan_els."""
    try:
        return page.evaluate("""() => {
            window.__koan_els = [];
            const results = [];

            // Inputs
            document.querySelectorAll('input, textarea, select').forEach(el => {
                if (el.type === 'hidden' || el.offsetParent === null) return;
                const r = el.getBoundingClientRect();
                if (r.width < 5 || r.height < 5) return;
                const idx = window.__koan_els.length;
                window.__koan_els.push(el);
                results.push({
                    idx, kind: 'input', inputType: el.type || 'text',
                    name: el.name || '', placeholder: el.placeholder || '',
                    autocomplete: el.autocomplete || '',
                    filled: !!el.value,
                });
            });

            // Buttons / links
            document.querySelectorAll(
                'button, a, [role="button"], input[type="submit"]'
            ).forEach(el => {
                if (el.offsetParent === null) return;
                const r = el.getBoundingClientRect();
                if (r.width < 5 || r.height < 5) return;
                const text = (el.innerText || el.value || '').trim();
                if (!text || text.length > 100) return;
                const idx = window.__koan_els.length;
                window.__koan_els.push(el);
                results.push({idx, kind: 'button', text: text.slice(0, 60)});
            });

            return results;
        }""")
    except Exception:
        return []


def _vision_click(page, idx: int) -> bool:
    """Кликнуть элемент по индексу из __koan_els."""
    try:
        return page.evaluate("""(i) => {
            if (!window.__koan_els || i >= window.__koan_els.length) return false;
            const el = window.__koan_els[i];
            el.scrollIntoView({block: 'center'});
            el.click();
            return true;
        }""", idx)
    except Exception:
        return False


def _vision_type(page, idx: int, text: str) -> bool:
    """Вписать текст в элемент по индексу через JS (без keyboard simulation)."""
    try:
        ok = page.evaluate("""([i, val]) => {
            if (!window.__koan_els || i >= window.__koan_els.length) return false;
            const el = window.__koan_els[i];
            el.scrollIntoView({block: 'center'});
            el.focus();

            const nativeSetter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value')?.set
                || Object.getOwnPropertyDescriptor(
                    window.HTMLTextAreaElement.prototype, 'value')?.set;
            if (nativeSetter) {
                nativeSetter.call(el, val);
            } else {
                el.value = val;
            }

            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        }""", [idx, text])
        return bool(ok)
    except Exception:
        return False


def _parse_vision_response(text: str) -> dict | None:
    """Извлечь JSON-действие из ответа vision-модели."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r'^```\w*\n?', '', text)
        text = re.sub(r'\n?```$', '', text)
        text = text.strip()
    match = re.search(r'\{[^{}]*\}', text)
    if match:
        try:
            return json.loads(match.group())
        except Exception:
            pass
    try:
        return json.loads(text)
    except Exception:
        return None


def _vision_login_loop(page, username: str, password: str,
                       vision_cfg: dict, steps_log: list,
                       timeout: int, *,
                       get_storage_dir,
                       bring_to_front,
                       hide_browser,
                       wait_for_obstacle_cleared,
                       detect_login_obstacle) -> dict:
    """Цикл vision-логина: скриншот -> AI -> действие -> повтор."""
    import time as _t

    deadline = _t.monotonic() + timeout
    cred_info = f"Username/phone/email: {username}" if username else "(no username)"
    cred_info += "\nPassword: [AVAILABLE — use type_password to fill password field]" if password else ""

    max_steps = 15
    ss_path = Path(get_storage_dir()) / "vision_login_ss.jpg"

    for step_num in range(max_steps):
        if _t.monotonic() >= deadline:
            steps_log.append({"action": "timeout", "ok": False,
                             "error": f"vision login timeout ({timeout}s)"})
            break

        try:
            page.screenshot(path=str(ss_path), full_page=False,
                            type="jpeg", quality=65)
            img_b64 = base64.b64encode(ss_path.read_bytes()).decode()
        except Exception as e:
            steps_log.append({"action": "screenshot_error",
                             "error": str(e)[:150], "ok": False})
            break

        elements = _get_interactive_elements(page)
        el_lines = []
        for el in elements:
            if el['kind'] == 'input':
                desc = f"[{el['idx']}] INPUT type={el['inputType']}"
                if el.get('name'):
                    desc += f" name=\"{el['name']}\""
                if el.get('placeholder'):
                    desc += f" placeholder=\"{el['placeholder']}\""
                if el.get('autocomplete'):
                    desc += f" autocomplete=\"{el['autocomplete']}\""
                if el.get('filled'):
                    desc += " [has value]"
            else:
                desc = f"[{el['idx']}] BUTTON \"{el['text']}\""
            el_lines.append(desc)

        elements_text = "\n".join(el_lines) if el_lines else "(no interactive elements found)"
        prompt = (
            f"URL: {page.url}\n"
            f"Title: {page.title()}\n"
            f"Step: {step_num + 1}/{max_steps}\n\n"
            f"Credentials:\n{cred_info}\n\n"
            f"Interactive elements:\n{elements_text}\n\n"
            f"What should I do next to log in?"
        )

        try:
            response_text = _call_vision_api(
                vision_cfg, _VISION_LOGIN_SYSTEM, prompt, img_b64)
        except Exception as e:
            steps_log.append({"action": "vision_api_error",
                             "error": str(e)[:200], "ok": False})
            break

        action = _parse_vision_response(response_text)
        if not action:
            steps_log.append({"action": "parse_error",
                             "response": response_text[:200], "ok": False})
            continue

        act = action.get("action", "")
        reason = action.get("reason", "")
        idx = action.get("idx", -1)

        if act == "click":
            ok = _vision_click(page, idx)
            steps_log.append({"action": "click", "idx": idx,
                             "reason": reason, "ok": ok})
            page.wait_for_timeout(2000)

        elif act == "type_username":
            ok = _vision_type(page, idx, username)
            steps_log.append({"action": "type", "idx": idx, "field": "username",
                             "reason": reason, "ok": ok})
            page.wait_for_timeout(500)

        elif act == "type_password":
            ok = _vision_type(page, idx, password)
            steps_log.append({"action": "type", "idx": idx, "field": "password",
                             "reason": reason, "ok": ok})
            page.wait_for_timeout(500)

        elif act == "press_enter":
            try:
                page.keyboard.press("Enter")
                steps_log.append({"action": "press", "key": "Enter",
                                 "reason": reason, "ok": True})
            except Exception:
                steps_log.append({"action": "press", "key": "Enter",
                                 "reason": reason, "ok": False})
            page.wait_for_timeout(3000)

        elif act == "wait":
            secs = min(action.get("seconds", 3), 10)
            page.wait_for_timeout(secs * 1000)
            steps_log.append({"action": "wait", "seconds": secs,
                             "reason": reason, "ok": True})

        elif act == "wait_human":
            steps_log.append({"action": "wait_human",
                             "reason": reason, "ok": True})
            bring_to_front(page)
            remaining_wait = max(int(deadline - _t.monotonic()), 5)
            actual_wait = min(remaining_wait, 120)
            cleared = wait_for_obstacle_cleared(page,
                                                max_wait=actual_wait)
            hide_browser(page)
            if cleared:
                steps_log.append({"action": "obstacle_cleared", "ok": True})
            else:
                return {"logged_in": False,
                        "error": f"Таймаут ожидания captcha/2FA ({actual_wait}с)"}

        elif act == "done":
            steps_log.append({"action": "done", "reason": reason, "ok": True})
            return {"logged_in": True}

        elif act == "fail":
            steps_log.append({"action": "fail", "reason": reason, "ok": False})
            return {"logged_in": False, "error": reason}

        else:
            steps_log.append({"action": "unknown", "raw": act,
                             "response": response_text[:200], "ok": False})

    final = detect_login_obstacle(page)
    return {"logged_in": final.get("obstacle") is None}
