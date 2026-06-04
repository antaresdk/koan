"""web_browser.cookies — Chrome/Edge cookie decryption.

Pure functions, no dependencies on web_browser globals.
"""

import base64
import json
import os
import shutil
import sqlite3
import sys
import tempfile


def _get_chrome_encryption_key(browser_name="chrome"):
    """Получить AES-ключ шифрования cookies из Chrome/Edge Local State.

    Chrome v80+ шифрует cookies с помощью AES-256-GCM. Ключ хранится
    в файле Local State, зашифрованный через Windows DPAPI.
    """
    if sys.platform != "win32":
        return None

    paths = {
        "chrome": os.path.join(
            os.environ.get("LOCALAPPDATA", ""),
            "Google", "Chrome", "User Data", "Local State",
        ),
        "edge": os.path.join(
            os.environ.get("LOCALAPPDATA", ""),
            "Microsoft", "Edge", "User Data", "Local State",
        ),
    }
    local_state_path = paths.get(browser_name)
    if not local_state_path or not os.path.exists(local_state_path):
        return None

    try:
        with open(local_state_path, "r", encoding="utf-8") as f:
            local_state = json.load(f)

        encrypted_key = base64.b64decode(
            local_state["os_crypt"]["encrypted_key"]
        )
        # Убрать префикс "DPAPI" (5 байт)
        encrypted_key = encrypted_key[5:]

        # Расшифровать через Windows DPAPI
        import ctypes
        import ctypes.wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", ctypes.wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        blob_in = DATA_BLOB(
            len(encrypted_key),
            ctypes.create_string_buffer(encrypted_key, len(encrypted_key)),
        )
        blob_out = DATA_BLOB()

        if ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0,
            ctypes.byref(blob_out),
        ):
            key = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
            return key
        return None
    except Exception:
        return None


def _decrypt_cookie_value(encrypted_value, key):
    """Расшифровать значение cookie из Chrome/Edge.

    Chrome v80+ использует AES-256-GCM с префиксом v10/v11.
    Более старые версии — прямой DPAPI.
    """
    if not encrypted_value:
        return ""

    # AES-256-GCM (Chrome v80+): префикс v10 или v11
    if encrypted_value[:3] in (b"v10", b"v11"):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            nonce = encrypted_value[3:3 + 12]
            ciphertext_with_tag = encrypted_value[3 + 12:]
            aes = AESGCM(key)
            decrypted = aes.decrypt(nonce, ciphertext_with_tag, None)
            return decrypted.decode("utf-8", errors="replace")
        except Exception:
            return ""

    # Прямой DPAPI (старые версии Chrome)
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes

            class DATA_BLOB(ctypes.Structure):
                _fields_ = [
                    ("cbData", ctypes.wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char)),
                ]

            blob_in = DATA_BLOB(
                len(encrypted_value),
                ctypes.create_string_buffer(encrypted_value, len(encrypted_value)),
            )
            blob_out = DATA_BLOB()

            if ctypes.windll.crypt32.CryptUnprotectData(
                ctypes.byref(blob_in), None, None, None, None, 0,
                ctypes.byref(blob_out),
            ):
                result = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                ctypes.windll.kernel32.LocalFree(blob_out.pbData)
                return result.decode("utf-8", errors="replace")
        except Exception:
            pass

    return ""


def _read_browser_cookies(domain, browser_name="chrome"):
    """Прочитать и расшифровать cookies из Chrome/Edge для указанного домена.

    Копирует БД cookies во временный файл (оригинал заблокирован браузером),
    расшифровывает значения через AES-256-GCM, возвращает список cookies
    в формате Playwright.
    """
    if sys.platform != "win32":
        return {"success": False, "error": "Импорт cookies поддерживается только на Windows"}

    profile_dirs = {
        "chrome": os.path.join(
            os.environ.get("LOCALAPPDATA", ""),
            "Google", "Chrome", "User Data", "Default",
        ),
        "edge": os.path.join(
            os.environ.get("LOCALAPPDATA", ""),
            "Microsoft", "Edge", "User Data", "Default",
        ),
    }
    profile_dir = profile_dirs.get(browser_name)
    if not profile_dir:
        return {"success": False, "error": f"Неизвестный браузер: {browser_name}. Используй: chrome, edge"}

    # Путь к БД cookies (Chrome v96+ → Network/Cookies, старые → Cookies)
    cookie_db = os.path.join(profile_dir, "Network", "Cookies")
    if not os.path.exists(cookie_db):
        cookie_db = os.path.join(profile_dir, "Cookies")
    if not os.path.exists(cookie_db):
        return {"success": False, "error": f"Файл cookies не найден для {browser_name}"}

    key = _get_chrome_encryption_key(browser_name)
    if not key:
        return {"success": False, "error": f"Не удалось получить ключ шифрования {browser_name}"}

    tmp_path = None
    try:
        # Копируем БД во временный файл (Chrome держит блокировку на оригинале)
        fd, tmp_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        shutil.copy2(cookie_db, tmp_path)

        conn = sqlite3.connect(tmp_path)
        cursor = conn.cursor()

        clean_domain = domain.lstrip(".")
        cursor.execute(
            "SELECT host_key, name, value, encrypted_value, path, "
            "is_httponly, is_secure, samesite, expires_utc "
            "FROM cookies WHERE host_key LIKE ? OR host_key LIKE ?",
            (f"%{clean_domain}", f"%.{clean_domain}"),
        )

        cookies = []
        samesite_map = {-1: "None", 0: "None", 1: "Lax", 2: "Strict"}

        for row in cursor.fetchall():
            (host_key, name, value, encrypted_value, path,
             is_httponly, is_secure, samesite, expires_utc) = row

            cookie_value = value
            if not cookie_value and encrypted_value:
                cookie_value = _decrypt_cookie_value(encrypted_value, key)
            if not cookie_value:
                continue

            # Chrome timestamp → Unix epoch
            # Chrome: микросекунды с 1601-01-01
            expires = -1
            if expires_utc and expires_utc > 0:
                expires = (expires_utc / 1_000_000) - 11_644_473_600

            cookies.append({
                "name": name,
                "value": cookie_value,
                "domain": host_key,
                "path": path or "/",
                "httpOnly": bool(is_httponly),
                "secure": bool(is_secure),
                "sameSite": samesite_map.get(samesite, "Lax"),
                "expires": expires if expires > 0 else -1,
            })

        conn.close()
        return {"success": True, "cookies": cookies, "count": len(cookies), "browser": browser_name}

    except Exception as e:
        return {"success": False, "error": f"Ошибка чтения cookies: {type(e).__name__}: {str(e)[:300]}"}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
