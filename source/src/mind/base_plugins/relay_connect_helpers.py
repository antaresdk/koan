"""relay_connect support helpers.

Keeps credential loading, satellite artifact discovery, and authenticated HTTP
helpers out of the relay_connect action/router root.
"""

import json
import os
import re
import ssl
import sys as _sys
import time
import urllib.error
import urllib.request
from pathlib import Path


_CRED_SERVICE = "sangha_relay"


def _load_creds(koan):
    """Load saved relay credentials."""
    if not koan:
        return None
    result = koan.credential_get(_CRED_SERVICE)
    if not result.get("success"):
        return None
    extra = result.get("extra", {})
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except Exception:
            return None
    required = ("relay_url", "device_id", "hmac_key", "user_id")
    if not all(extra.get(key) for key in required):
        return None
    return extra


def _parse_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y", "on", "да"):
        return True
    if text in ("0", "false", "no", "n", "off", "нет"):
        return False
    return default


def _satellite_repo_candidates():
    candidates = []
    env_root = (os.environ.get("KOAN_SATELLITE_ROOT") or "").strip()
    if env_root:
        candidates.append(Path(env_root))

    anchors = []
    try:
        anchors.append(Path(__file__).resolve())
    except Exception:
        pass
    try:
        anchors.append(Path(_sys.executable).resolve())
    except Exception:
        pass

    seen = set()
    ordered = []
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(candidate)
    for anchor in anchors:
        for parent in (anchor.parent, *anchor.parents):
            satellite_root = parent / "ai_koan_satellite"
            key = str(satellite_root)
            if key in seen:
                continue
            seen.add(key)
            ordered.append(satellite_root)
    return ordered


def _satellite_path_candidates(*parts):
    return [root.joinpath(*parts) for root in _satellite_repo_candidates()]


def _resolve_satellite_apk_path(explicit_path=None):
    candidates = []
    if explicit_path:
        candidates.append(str(explicit_path).strip())
    env_path = (os.environ.get("KOAN_SATELLITE_APK") or "").strip()
    if env_path:
        candidates.append(env_path)
    candidates.extend(
        str(path)
        for path in _satellite_path_candidates(
            "app", "build", "outputs", "apk", "debug", "app-debug.apk"
        )
    )

    seen = set()
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        if os.path.exists(path):
            return path, None
    return None, (
        "Не найден APK для OTA publish. Укажи apk_path, KOAN_SATELLITE_APK "
        "или собери ai_koan_satellite/app/build/outputs/apk/debug/app-debug.apk "
        "в соседнем workspace-репозитории."
    )


def _read_satellite_version():
    # Primary source: app/version.json (single source of truth, see
    # ai_koan_satellite/docs/SHARED_SHELL_TRANSITION_PLAN.md Phase 1).
    version_json_candidates = []
    env_version = (os.environ.get("KOAN_SATELLITE_VERSION_JSON") or "").strip()
    if env_version:
        version_json_candidates.append(env_version)
    version_json_candidates.extend(
        str(path) for path in _satellite_path_candidates("app", "version.json")
    )

    for path in version_json_candidates:
        try:
            if not path or not os.path.exists(path):
                continue
            data = json.loads(open(path, "r", encoding="utf-8").read())
            name = (data.get("versionName") or "").strip()
            if name:
                return name
        except Exception:
            continue

    # Fallback: legacy literal in build.gradle.kts (pre-Phase-1).
    candidates = []
    env_gradle = (os.environ.get("KOAN_SATELLITE_GRADLE") or "").strip()
    if env_gradle:
        candidates.append(env_gradle)
    candidates.extend(
        str(path) for path in _satellite_path_candidates("app", "build.gradle.kts")
    )

    for path in candidates:
        try:
            if not path or not os.path.exists(path):
                continue
            text = open(path, "r", encoding="utf-8").read()
            match = re.search(r'versionName\s*=\s*"([^"]+)"', text)
            if match:
                return match.group(1).strip()
        except Exception:
            continue
    return ""


def _api_call(url, body):
    """POST JSON, return parsed response or None."""
    try:
        data = json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return None
    except Exception:
        return None

# End of authenticated Relay helper module.




def _refresh_token(creds, koan):
    """Refresh access_token via Relay /auth/refresh. Updates creds in-place + saves to vault."""
    refresh_tok = creds.get("refresh_token", "")
    if not refresh_tok:
        return None
    api_base = creds["relay_url"] + "/api/v1"
    result = _api_call(api_base + "/auth/refresh", {"refresh_token": refresh_tok})
    if not result or not result.get("access_token"):
        return None
    creds["access_token"] = result["access_token"]
    creds["refresh_token"] = result.get("refresh_token", refresh_tok)
    if koan:
        koan.call(
            "credential_save",
            service=_CRED_SERVICE,
            username=koan.credential_get(_CRED_SERVICE).get("username", ""),
            password=koan.credential_get(_CRED_SERVICE).get("password", ""),
            notes=f"Sangha Relay: {creds['relay_url']}",
            extra=json.dumps(creds),
        )
    return creds["access_token"]


def _api_get(url, token, creds=None, koan=None):
    """GET with auth, return parsed response or None. Auto-refreshes token on 401."""
    try:
        req = urllib.request.Request(url)
        req.add_header("Authorization", f"Bearer {token}")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401 and creds and koan:
            new_token = _refresh_token(creds, koan)
            if new_token:
                return _api_get(url, new_token)
        return None
    except Exception:
        return None


def _api_post_auth(url, token, body, creds=None, koan=None):
    """POST JSON with Bearer auth, return parsed response or None. Auto-refreshes token on 401."""
    try:
        data = json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {token}")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401 and creds and koan:
            new_token = _refresh_token(creds, koan)
            if new_token:
                return _api_post_auth(url, new_token, body)
        try:
            return json.loads(e.read().decode())
        except Exception:
            return None
    except Exception:
        return None


def _api_post_multipart_auth(url, token, fields, file_field, file_path,
                             upload_filename=None, mime_type="application/octet-stream",
                             creds=None, koan=None):
    """POST multipart/form-data with Bearer auth. Auto-refresh token on 401."""
    boundary = f"----KoanRelay{int(time.time() * 1000)}"
    try:
        with open(file_path, "rb") as handle:
            file_bytes = handle.read()

        parts = []
        for key, value in (fields or {}).items():
            parts.append(f"--{boundary}\r\n".encode("utf-8"))
            parts.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
            parts.append(str(value).encode("utf-8"))
            parts.append(b"\r\n")

        filename = upload_filename or os.path.basename(file_path)
        parts.append(f"--{boundary}\r\n".encode("utf-8"))
        parts.append(
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode("utf-8")
        )
        parts.append(f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"))
        parts.append(file_bytes)
        parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)

        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        req.add_header("Authorization", f"Bearer {token}")

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, context=ctx, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401 and creds and koan:
            new_token = _refresh_token(creds, koan)
            if new_token:
                return _api_post_multipart_auth(
                    url,
                    new_token,
                    fields,
                    file_field,
                    file_path,
                    upload_filename=upload_filename,
                    mime_type=mime_type,
                )
        try:
            return json.loads(e.read().decode())
        except Exception:
            return None
    except Exception:
        return None
