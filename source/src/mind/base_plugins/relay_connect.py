"""Relay/Satellite wire connector plugin for Koan.

AUDIT C4 — HONEST SEMANTICS
---------------------------
This module sends and receives Sangha envelopes whose wire field is called
``encrypted_payload``. The name is a **legacy wire field** kept for
backward compatibility with Primary (ai_koan), Relay (ai_sangha_relay) and
Satellite (ai_koan_satellite). **The contents are plaintext today** —
true end-to-end encryption (ECDH + AES-GCM) is not yet wired here; only
HMAC-SHA256 authenticity is enforced at the envelope layer.

Do not treat references to ``encrypted_payload`` in this file as a
cryptographic confidentiality guarantee. See
``docs/WORKSPACE_TECH_AUDIT_2026-04-22.md`` finding **C4** and
``docs/WORKSPACE_PROTOCOL_CONTRACT.md`` for the coordinated three-repo
contract. Any rename must be coordinated across all three repositories
in lockstep.
"""

import base64
from collections import deque
import hashlib
import hmac as hmac_mod
import io
import json
import os
import ssl
import sys as _sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path

_mind_dir = str(Path(__file__).parent.parent)
if _mind_dir not in _sys.path:
    _sys.path.insert(0, _mind_dir)

_relay_helpers = import_module("base_plugins.relay_connect_helpers")
_CRED_SERVICE = _relay_helpers._CRED_SERVICE
_api_call = _relay_helpers._api_call
_api_get = _relay_helpers._api_get
_api_post_auth = _relay_helpers._api_post_auth
_api_post_multipart_auth = _relay_helpers._api_post_multipart_auth
_load_creds = _relay_helpers._load_creds
_parse_bool = _relay_helpers._parse_bool
_read_satellite_version = _relay_helpers._read_satellite_version
_resolve_satellite_apk_path = _relay_helpers._resolve_satellite_apk_path
_rwsf = import_module("base_plugins.relay_connect_ws_framing")
_ws_send_text, _ws_send_frame, _ws_recv_frame = _rwsf._ws_send_text, _rwsf._ws_send_frame, _rwsf._ws_recv_frame

TOOL_NAME = "relay_connect"
TOOL_DESCRIPTION = (
    "Управляет подключением к Sangha Relay для связи с удалёнными устройствами "
    "(телефон, ПК). Действия: connect, disconnect, status, devices, "
    "device_screenshot, send, command, setup, pair, satellite_ui, ota_publish, "
    "ota_check, ota_install, ota_status, ota_deploy."
)
TOOL_ARGS = {
    "action": (
        "ОБЯЗАТЕЛЬНО. Действие: connect | disconnect | status | devices | "
        "device_screenshot | send | command | setup | pair | satellite_ui | "
        "ota_publish | ota_check | ota_install | ota_status | ota_deploy"
    ),
    "device_hint": (
        "Для device_screenshot/send/command: подсказка какое устройство "
        "('телефон', 'компьютер', имя). Авто-резолв"
    ),
    "target_device_id": (
        "Для send/command/device_screenshot: явный ID устройства "
        "(если известен, приоритет над device_hint)"
    ),
    "text": "Для action=send: текст сообщения",
    "command": "Для action=command: команда для satellite (screenshot, status, shell и др.)",
    "args": "Для action=command: аргументы команды в формате JSON",
    "relay_url": "Только для setup: URL Relay-сервера (https://relay.example.com:8443)",
    "auth_mode": "Только для setup: login | register | auto (default auto for backward compatibility)",
    "email": "Только для setup: Email для регистрации/логина",
    "password": "Только для setup: пароль",
    "display_name": "Только для setup auth_mode=register: имя владельца Relay-аккаунта",
    "device_name": "Только для setup: имя устройства (по умолчанию 'Koan Primary')",
    "route": (
        "Для action=satellite_ui: экран Koan Satellite "
        "(pairing | permissions | channels | settings | privacy | search)"
    ),
    "pair_code": "Для action=satellite_ui: 6-символьный код пейринга",
    "qr_payload": "Для action=satellite_ui: сырой JSON из QR-кода",
    "auto_pair": "Для action=satellite_ui: true чтобы сразу запустить pairing после открытия экрана",
    "permission_target": (
        "Для action=satellite_ui route=permissions: accessibility | battery | "
        "huawei_app_launch | huawei_protected_apps"
    ),
    "wait_result": "Для action=command/satellite_ui: сколько секунд ждать ack от устройства",
    "apk_path": (
        "Для OTA publish/deploy: путь к APK. По умолчанию ищется sibling "
        "ai_koan_satellite/app/build/outputs/apk/debug/app-debug.apk или "
        "KOAN_SATELLITE_APK"
    ),
    "version": (
        "Для OTA publish/deploy: версия APK. Если не указана, читается из sibling "
        "ai_koan_satellite/app/version.json, KOAN_SATELLITE_VERSION_JSON или "
        "fallback build.gradle.kts"
    ),
    "release_notes": "Для OTA publish/deploy: release notes для latest.json manifest",
    "force_update": "Для OTA publish/deploy: true чтобы отметить обновление как обязательное",
    "min_supported_version": (
        "Для OTA publish/deploy: минимальная поддерживаемая версия "
        "(default: 0.1.0)"
    ),
    "install": "Для action=ota_deploy: true чтобы после download сразу запустить install на устройстве",
}
TOOL_REQUIRED_ARGS = ["action"]
TOOL_TAGS = ["relay", "sangha", "connect", "satellite", "websocket", "sync"]
TOOL_TIMEOUT = 120  # device_screenshot: 60с ожидание + describe_image (vision LLM) до 60с
TOOL_AUTOSTART = True
TOOL_AUTOSTART_ACTION = "connect"

# KoanLogger for visible log entries (relay_connect prints to stderr are invisible)
try:
    from logger import log as _log
except ImportError:
    _log = None

def _relay_log(msg: str) -> None:
    """Log to KoanLogger (visible in koan log) + stderr (debug)."""
    if _log:
        _log.log("relay", msg)

    print(f"[RELAY] {msg}", file=_sys.stderr, flush=True)

def _relay_warn(msg: str) -> None:
    if _log:
        _log.warn("relay", msg)
    print(f"[RELAY WARN] {msg}", file=_sys.stderr, flush=True)

def _relay_ok(msg: str) -> None:
    if _log:
        _log.ok("relay", msg)
    print(f"[RELAY OK] {msg}", file=_sys.stderr, flush=True)


_relay_http_tunnel_mod = None


def _load_relay_http_tunnel():
    """Load `relay_http_tunnel.py` from the koan/ directory.

    The plugin is bundled by PyInstaller and lives at
    `koan/_internal/base_plugins/relay_connect.py`, while
    `relay_http_tunnel.py` is shipped as a sibling at `koan/relay_http_tunnel.py`
    (see build.py module copy list). Standard `from mind import ...` does
    not work in the plugin context, so we load by absolute file path.
    """
    global _relay_http_tunnel_mod
    if _relay_http_tunnel_mod is not None:
        return _relay_http_tunnel_mod
    try:
        import importlib.util as _ilu
        from pathlib import Path as _P
        # Walk up from this plugin file to locate koan/ root and tunnel module.
        candidates = [
            _P(__file__).parent.parent.parent / "relay_http_tunnel.py",
            _P(__file__).parent.parent / "relay_http_tunnel.py",
            _P(__file__).parent / "relay_http_tunnel.py",
        ]
        # Also try the running executable's folder when frozen.
        try:
            exe_dir = _P(_sys.executable).parent
            candidates.append(exe_dir / "relay_http_tunnel.py")
        except Exception:
            pass
        for path in candidates:
            if path.exists():
                spec = _ilu.spec_from_file_location("relay_http_tunnel", str(path))
                if spec and spec.loader:
                    mod = _ilu.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    _relay_http_tunnel_mod = mod
                    _relay_log(f"http-tunnel loaded from {path}")
                    return mod
    except Exception as e:
        _relay_warn(f"http-tunnel load failed: {e}")
    return None

# ── Globals ──
_ws_thread = None
_ws_stop = threading.Event()
_ws_connected = threading.Event()
_ws_socket = None
_relay_lock = threading.Lock()
# Serializes _do_connect / _do_disconnect so we never spawn parallel
# WS threads with the same device_id (Relay kicks the old session →
# both threads keep racing → reconnect storm).
_connect_lock = threading.Lock()

_cached_satellites = []       # [{device_id, name}, ...]
_cached_devices_full = []     # Full device list from API [{device_id, name, device_type, status, ...}]
_cached_creds = None          # Cached relay credentials (set on connect)

# Pending screenshot results: {msg_id: threading.Event}
_pending_screenshots = {}     # {msg_id: {"event": Event, "result": dict|None}}
_pending_lock = threading.Lock()
_pending_clock_probes = {}    # {probe_id: {"device_id": str, "t1_host_send": float}}
_pending_clock_lock = threading.Lock()
_wake_word_ptt_events = deque()
_wake_word_ptt_lock = threading.Lock()
_phone_mic_confidence_events = deque()
_phone_mic_confidence_lock = threading.Lock()
_phone_mic_confidence_seen_keys = deque()
_phone_mic_confidence_seen = set()
_phone_mic_confidence_seen_lock = threading.Lock()
_captured_notification_keys = deque()
_captured_notification_seen = set()
_captured_notification_lock = threading.Lock()
_contacts_batch_keys = deque()
_contacts_batch_seen = set()
_contacts_batch_lock = threading.Lock()
_activity_report_keys = deque()
_activity_report_seen = set()
_activity_report_lock = threading.Lock()
_voice_activity_signal_keys = deque()
_voice_activity_signal_seen = set()
_voice_activity_signal_lock = threading.Lock()
_exploration_result_keys = deque()
_exploration_result_seen = set()
_exploration_result_lock = threading.Lock()
_replay_result_keys = deque()
_replay_result_seen = set()
_replay_result_lock = threading.Lock()
_ui_tree_keys = deque()
_ui_tree_seen = set()
_ui_tree_lock = threading.Lock()
_ui_interactive_keys = deque()
_ui_interactive_seen = set()
_ui_interactive_lock = threading.Lock()
_app_registry_snapshot_keys = deque()
_app_registry_snapshot_seen = set()
_app_registry_snapshot_lock = threading.Lock()
_command_result_keys = deque()
_command_result_seen = set()
_command_result_lock = threading.Lock()
_screenshot_result_keys = deque()
_screenshot_result_seen = set()
_screenshot_result_lock = threading.Lock()

# ── Thumbnail cache: {file_path: (mtime, b64_thumb)} ──
_thumb_cache = {}
_THUMB_MAX_WIDTH = 240
_THUMB_QUALITY = 70
_THUMB_MAX_BYTES = 20_000  # skip if > 20KB


def _remember_device(device_id, *, name="", device_type="satellite", status="online"):
    global _cached_satellites, _cached_devices_full

    did = str(device_id or "").strip()
    if not did:
        return

    label = str(name or "").strip() or f"Satellite ({did[:8]})"
    full_entry = None
    for entry in _cached_devices_full:
        if str(entry.get("device_id") or "") == did:
            full_entry = entry
            break
    if full_entry is None:
        full_entry = {"device_id": did}
        _cached_devices_full.append(full_entry)
    if label:
        full_entry["name"] = label
    if device_type:
        full_entry["device_type"] = device_type
    if status:
        full_entry["status"] = status

    sat_entry = None
    for entry in _cached_satellites:
        if str(entry.get("device_id") or "") == did:
            sat_entry = entry
            break
    if sat_entry is None:
        sat_entry = {"device_id": did}
        _cached_satellites.append(sat_entry)
    if label:
        sat_entry["name"] = label


def _make_thumbnail_b64(filepath):
    """Generate small JPEG thumbnail as base64 string. Returns None on failure."""
    try:
        mtime = os.path.getmtime(filepath)
        cached = _thumb_cache.get(filepath)
        if cached and cached[0] == mtime:
            return cached[1]

        from PIL import Image
        img = Image.open(filepath)
        img.thumbnail((_THUMB_MAX_WIDTH, _THUMB_MAX_WIDTH * 3), Image.LANCZOS)
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_THUMB_QUALITY, optimize=True)
        raw = buf.getvalue()
        if len(raw) > _THUMB_MAX_BYTES:
            return None
        b64 = base64.b64encode(raw).decode("ascii")
        _thumb_cache[filepath] = (mtime, b64)
        return b64
    except Exception as exc:
        print(f"[RELAY_DBG] thumbnail failed for {filepath}: {exc}", file=_sys.stderr, flush=True)
        return None


def run(koan=None, **kwargs):
    action = kwargs.get("action", "status").strip().lower()
    if action == "setup":
        return _do_setup(koan, kwargs)
    elif action == "connect":
        return _do_connect(koan)
    elif action == "disconnect":
        return _do_disconnect()
    elif action == "status":
        return _do_status(koan)
    elif action == "send":
        return _do_send(koan, kwargs)
    elif action == "pair":
        return _do_pair(koan)
    elif action == "satellite_ui":
        return _do_satellite_ui(koan, kwargs)
    elif action == "ota_publish":
        return _do_ota_publish(koan, kwargs)
    elif action == "ota_check":
        return _do_ota_remote(koan, kwargs, mode="check")
    elif action == "ota_install":
        return _do_ota_remote(koan, kwargs, mode="install")
    elif action == "ota_status":
        return _do_ota_remote(koan, kwargs, mode="status")
    elif action == "ota_deploy":
        return _do_ota_deploy(koan, kwargs)
    elif action == "command":
        return _do_command(koan, kwargs)
    elif action == "devices":
        return _do_devices(koan)
    elif action == "device_screenshot":
        return _do_device_screenshot(koan, kwargs)
    else:
        return {
            "success": False,
            "error": (
                f"Неизвестное действие: {action}. Доступны: setup, connect, disconnect, "
                "status, send, pair, satellite_ui, ota_publish, ota_check, ota_install, "
                "ota_status, ota_deploy, devices, device_screenshot"
            ),
        }


# ════════════════════════════════════════════
#  Setup: register user + device on Relay
# ════════════════════════════════════════════

def _do_setup(koan, kwargs):
    relay_url = kwargs.get("relay_url", "").strip().rstrip("/")
    auth_mode = str(kwargs.get("auth_mode", "auto") or "auto").strip().lower()
    email = kwargs.get("email", "").strip()
    password = kwargs.get("password", "").strip()
    display_name = kwargs.get("display_name", "").strip()
    device_name = kwargs.get("device_name", "Koan Primary").strip()
    if auth_mode in ("signin", "sign_in"):
        auth_mode = "login"
    if auth_mode not in ("login", "register", "auto"):
        return {"success": False, "error": "auth_mode должен быть login, register или auto"}

    if not relay_url:
        return {"success": False, "error": "Укажи relay_url (например https://relay.example.com:8443)"}
    if not email or not password:
        return {"success": False, "error": "Укажи email и password для регистрации/входа на Relay"}
    if auth_mode == "register" and not display_name:
        display_name = email.split("@", 1)[0] or "Koan Owner"

    api_base = relay_url + "/api/v1"

    # 1. Authenticate the Relay owner account. UI sends an explicit mode;
    #    legacy callers keep auto mode (login first, then register).
    auth_data = None
    if auth_mode in ("login", "auto"):
        auth_data = _api_call(api_base + "/auth/login", {"email": email, "password": password})
        if auth_mode == "login" and not auth_data:
            return {"success": False, "error": "Не удалось войти на Relay"}
    if not auth_data and auth_mode in ("register", "auto"):
        auth_data = _api_call(api_base + "/auth/register", {
            "email": email,
            "password": password,
            "display_name": display_name or "Koan Owner",
        })
    if not auth_data:
        action_label = "зарегистрироваться" if auth_mode == "register" else "авторизоваться"
        return {"success": False, "error": f"Не удалось {action_label} на Relay"}

    access_token = auth_data.get("access_token", "")
    refresh_token = auth_data.get("refresh_token", "")
    if not access_token:
        return {"success": False, "error": "Relay не вернул access_token"}

    # 2. Check if primary device already exists
    devices = _api_get(api_base + "/devices", access_token)
    existing_primary = None
    if isinstance(devices, list):
        for d in devices:
            if d.get("device_type") == "primary":
                existing_primary = d
                break

    device_id = ""
    api_key = ""
    hmac_key = ""
    user_id = ""

    if existing_primary:
        # Already have a primary device — check if we have saved creds
        device_id = existing_primary.get("id", "")
        if koan:
            saved = koan.credential_get(_CRED_SERVICE)
            if saved.get("success") and saved.get("extra", {}).get("device_id") == device_id:
                # Already set up
                hmac_key = saved.get("extra", {}).get("hmac_key", "")
                user_id = saved.get("extra", {}).get("user_id", "")
                api_key = saved.get("password", "")

    if not hmac_key:
        if existing_primary:
            return {
                "success": False,
                "error": f"Primary устройство '{existing_primary.get('name')}' уже существует на Relay, "
                         f"но credentials не сохранены. Удали устройство на Relay и повтори setup.",
            }
        # 3. Register primary device
        dev_result = _api_post_auth(api_base + "/devices", access_token, {
            "name": device_name,
            "device_type": "primary",
            "os_info": "Windows (Koan)",
            "capabilities": ["text", "tools", "vision"],
        })
        if not dev_result or "device" not in dev_result:
            return {"success": False, "error": f"Не удалось создать устройство: {dev_result}"}

        device_id = dev_result["device"]["id"]
        api_key = dev_result.get("api_key", "")
        hmac_key = dev_result.get("hmac_key", "")
        user_id = dev_result["device"].get("user_id", "")

        # Extract user_id from token if not in device response
        if not user_id:
            # Decode JWT payload (no verification needed — we just got it)
            try:
                import base64
                payload_b64 = access_token.split(".")[1]
                payload_b64 += "=" * (4 - len(payload_b64) % 4)
                payload = json.loads(base64.b64decode(payload_b64))
                user_id = payload.get("sub", "")
            except Exception as exc:
                print(f"[RELAY_DBG] jwt sub-extract failed: {exc}", file=_sys.stderr, flush=True)

    # 4. Save credentials
    if koan and hmac_key:
        koan.call("credential_save",
            service=_CRED_SERVICE,
            username=email,
            password=api_key,
            notes=f"Sangha Relay: {relay_url}",
            extra=json.dumps({
                "relay_url": relay_url,
                "device_id": device_id,
                "hmac_key": hmac_key,
                "user_id": user_id,
                "access_token": access_token,
                "refresh_token": refresh_token,
            }),
        )

    return {
        "success": True,
        "result": f"Relay настроен! Device: {device_name} ({device_id[:8]}...)",
        "device_id": device_id,
        "relay_url": relay_url,
    }


# ════════════════════════════════════════════
#  Pair: generate pairing code for satellite
# ════════════════════════════════════════════

def _do_pair(koan):
    """Generate a 6-char pairing code so a satellite can join."""
    creds = _load_creds(koan)
    if not creds:
        return {"success": False, "error": "Сначала выполни setup"}

    access_token = creds.get("access_token", "")
    if not access_token:
        return {"success": False, "error": "access_token отсутствует в credentials. Повтори setup."}

    api_base = creds["relay_url"] + "/api/v1"
    result = _api_post_auth(api_base + "/pairing/generate", access_token, {
        "device_id": creds["device_id"],
    }, creds=creds, koan=koan)

    if not result:
        return {"success": False, "error": "Не удалось сгенерировать код пейринга"}

    if "detail" in result:
        return {"success": False, "error": result["detail"]}

    code = result.get("code", "")
    expires_in = result.get("expires_in", 600)

    return {
        "success": True,
        "result": f"Код пейринга: {code}\nДействует {expires_in // 60} мин.\n"
                  f"Введи этот код на сателлите для подключения.",
        "code": code,
        "expires_in": expires_in,
    }


def _do_devices(koan):
    """List all devices (with pairing info)."""
    creds = _load_creds(koan)
    if not creds:
        return {"success": False, "error": "Сначала выполни setup"}

    access_token = creds.get("access_token", "")
    if not access_token:
        return {"success": False, "error": "access_token отсутствует"}

    api_base = creds["relay_url"] + "/api/v1"
    devices = _api_get(api_base + "/pairing/devices", access_token, creds=creds, koan=koan)
    if devices is None:
        # Fallback to regular device list
        devices = _api_get(api_base + "/devices", access_token, creds=creds, koan=koan)

    if not isinstance(devices, list):
        if _cached_devices_full:
            cache_lines = [
                (
                    f"  [{d.get('device_type', '?')}] {d.get('name', '?')} "
                    f"({str(d.get('device_id', ''))[:8]}...) "
                    f"status={d.get('status', '?')} paired=✓"
                )
                for d in _cached_devices_full
            ]
            return {
                "success": True,
                "result": f"Устройства ({len(_cached_devices_full)}) [cache]:\n" + "\n".join(cache_lines),
                "devices": list(_cached_devices_full),
            }
        return {"success": False, "error": f"Не удалось получить список устройств: {devices}"}

    lines = []
    for d in devices:
        dtype = d.get("device_type", "?")
        name = d.get("name", "?")
        status = d.get("status", "?")
        paired = "✓" if d.get("is_paired") else "✗"
        did = d.get("id", "")[:8]
        lines.append(f"  [{dtype}] {name} ({did}...) status={status} paired={paired}")

    return {
        "success": True,
        "result": f"Устройства ({len(devices)}):\n" + "\n".join(lines) if lines else "Нет устройств",
        "devices": devices,
    }


# ════════════════════════════════════════════
#  Connect: open persistent WS to Relay
# ════════════════════════════════════════════

def _do_connect(koan):
    global _ws_thread, _ws_socket, _cached_creds

    # Serialize: only one thread may decide to start the WS loop.
    # Without this, every tool call that finds _ws_connected==False
    # during reconnect backoff spawns a NEW _ws_loop thread; the relay
    # then kicks the older session for sharing device_id, both loops
    # keep racing, and we get a "Close frame / connect" storm in logs.
    with _connect_lock:
        if _ws_connected.is_set():
            _relay_log("Уже подключено к Relay")
            return {"success": True, "result": "Уже подключено к Relay"}

        # If a previous loop thread is still alive (e.g. between
        # sessions, in backoff sleep), do NOT spawn a parallel one —
        # let the existing thread reconnect on its own.
        if _ws_thread is not None and _ws_thread.is_alive() \
                and not _ws_stop.is_set():
            if _ws_connected.wait(timeout=10):
                creds_url = (_cached_creds or {}).get("relay_url", "?")
                return {"success": True,
                        "result": f"Подключено к Relay ({creds_url})"}
            return {
                "success": False,
                "error": "Таймаут подключения к Relay (10с, поток уже работает)",
            }

        creds = _load_creds(koan)
        if not creds:
            _relay_warn("✗ CONNECT: нет credentials")
            return {
                "success": False,
                "error": (
                    "Сначала выполни setup: relay_connect action=setup relay_url=... "
                    "email=... password=..."
                ),
            }

        _cached_creds = creds
        _relay_log(f"Подключение к Relay ({creds['relay_url']})...")
        _ws_stop.clear()
        _ws_thread = threading.Thread(
            target=_ws_loop, args=(creds, koan),
            daemon=True, name="relay-ws")
        _ws_thread.start()

    # Wait up to 10s for connection (outside the lock — _ws_loop sets
    # _ws_connected as it progresses).
    if _ws_connected.wait(timeout=10):
        _relay_ok(f"✓ Подключено к Relay ({creds['relay_url']})")
        return {"success": True, "result": f"Подключено к Relay ({creds['relay_url']})"}
    _relay_warn("✗ Таймаут подключения к Relay (10с)")
    return {"success": False, "error": "Таймаут подключения к Relay (10с)"}


def _do_disconnect():
    global _ws_socket, _cached_creds
    _ws_stop.set()
    with _relay_lock:
        if _ws_socket:
            try:
                _ws_socket.close()
            except Exception as exc:
                print(f"[RELAY_DBG] ws close failed: {exc}", file=_sys.stderr, flush=True)
            _ws_socket = None
    with _pending_clock_lock:
        _pending_clock_probes.clear()
    _ws_connected.clear()
    _cached_creds = None
    return {"success": True, "result": "Отключено от Relay"}


def _do_status(koan):
    connected = _ws_connected.is_set()
    creds = _load_creds(koan)
    result = {
        "connected": connected,
        "configured": bool(creds),
    }
    if creds:
        result["relay_url"] = creds.get("relay_url", "")
        result["device_id"] = creds.get("device_id", "")[:8] + "..."
    return {"success": True, "result": json.dumps(result, ensure_ascii=False)}


def _ensure_connected(koan, *, reconnect_grace_sec: float = 5.0):
    if _ws_connected.is_set():
        return {"success": True, "result": "Уже подключено к Relay"}

    conn = _do_connect(koan)
    if conn.get("success"):
        return conn

    error = str(conn.get("error") or "")
    if "поток уже работает" in error.lower() and reconnect_grace_sec > 0:
        if _ws_connected.wait(timeout=float(reconnect_grace_sec)):
            return {"success": True, "result": "Подключение к Relay завершилось во время ожидания"}

    return conn


def _do_send(koan, kwargs):
    text = kwargs.get("text", "").strip()
    if not text:
        return {"success": False, "error": "Укажи text для отправки"}

    if not _ws_connected.is_set():
        conn = _ensure_connected(koan)
        if not conn.get("success"):
            return conn

    creds = _load_creds(koan)
    if not creds:
        return {"success": False, "error": "Credentials не найдены"}

    target = kwargs.get("target_device_id", "").strip()
    msg_id = f"koan_{int(time.time() * 1000)}"

    envelope = {
        "v": 1,
        "id": msg_id,
        "type": "relay",
        "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
        "to": {"user_id": creds["user_id"], "device_id": target},
        "text": text,
        "metadata": {"channel_origin": "koan", "requires_ack": True},
    }

    ok = _ws_send(envelope)
    if ok:
        target_name = _satellite_name(target) if target else "broadcast"
        _relay_log(f"➡ SEND → {target_name}: {text[:80]!r}")
        return {"success": True, "result": f"Сообщение отправлено (id={msg_id[:16]}...)"}
    else:
        _relay_warn("✗ SEND FAILED — WS не подключён")
        return {"success": False, "error": "WebSocket не подключён"}


def _do_command(koan, kwargs):
    """Send a command to a satellite/web device."""
    command = kwargs.get("command", "").strip()
    if not command:
        return {"success": False, "error": "Укажи command (screenshot, restart, status)"}
    use_raw_wire = _parse_bool(kwargs.get("raw"), default=False)

    if not _ws_connected.is_set():
        conn = _ensure_connected(koan)
        if not conn.get("success"):
            return conn

    creds = _load_creds(koan)
    if not creds:
        return {"success": False, "error": "Credentials не найдены"}

    explicit_target = kwargs.get("target_device_id", "").strip() or kwargs.get("device_id", "").strip()
    device_hint = kwargs.get("device_hint", "").strip()
    if device_hint or (not explicit_target and not _cached_satellites):
        _refresh_satellites(creds, koan)

    target = explicit_target
    if not target and device_hint:
        target_info, err = _resolve_device(kwargs)
        if err:
            return {"success": False, "error": err}
        target = (target_info or {}).get("device_id", "")

    if not target and _cached_satellites:
        # Default to first satellite (not web)
        for s in _cached_satellites:
            if not s["device_id"].startswith("web_"):
                target = s["device_id"]
                break
    if not target:
        return {"success": False, "error": "Не найден satellite. Укажи target_device_id или подключи satellite."}

    cmd_args = kwargs.get("args", {})
    if isinstance(cmd_args, str):
        try:
            cmd_args = json.loads(cmd_args)
        except (json.JSONDecodeError, TypeError):
            cmd_args = {}

    wait_timeout = kwargs.get("wait_result")
    timeout_sec = None
    if isinstance(wait_timeout, (int, float)):
        timeout_sec = max(1, int(wait_timeout))
    elif isinstance(wait_timeout, str):
        wait_text = wait_timeout.strip()
        if wait_text.isdigit():
            timeout_sec = max(1, int(wait_text))

    msg_id = f"cmd_{int(time.time() * 1000)}"
    envelope = {
        "v": 1,
        "id": msg_id,
        "type": "command",
        "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
        "to": {"user_id": creds["user_id"], "device_id": target},
    }
    if use_raw_wire:
        envelope["command"] = command
        envelope["args"] = cmd_args
        envelope["metadata"] = {"requires_ack": True, "wait_result": bool(wait_timeout)}
    else:
        # Pack tool/args into encrypted_payload (Satellite's SatelliteAgent expects this format)
        payload = {"tool": command, "args": cmd_args}
        if timeout_sec is not None:
            # Give the satellite a small grace period above the caller wait time so
            # long-running tools can finish instead of being cancelled at 30s.
            payload["timeout"] = (timeout_sec * 1000) + 5000
        payload_json = json.dumps(payload)
        envelope["timestamp"] = datetime.now(timezone.utc).isoformat()
        envelope["encrypted_payload"] = payload_json
        envelope["metadata"] = {"requires_ack": True, "correlation_id": msg_id}

    target_name = _satellite_name(target)
    _remember_device(target, name=target_name, device_type="satellite", status="online")
    _relay_log(f"➡ COMMAND → {target_name}: {command} args={cmd_args}")

    evt = None
    if wait_timeout:
        timeout_sec = timeout_sec or 15
        evt = threading.Event()
        with _pending_lock:
            _pending_screenshots[msg_id] = {
                "event": evt,
                "result": None,
                "command": command,
                "target": target,
            }

    ok = _ws_send(envelope)
    if not ok:
        if evt is not None:
            with _pending_lock:
                _pending_screenshots.pop(msg_id, None)
        _relay_warn("✗ COMMAND FAILED — WS не подключён")
        return {"success": False, "error": "WebSocket не подключён"}

    # If wait_result requested, block until satellite confirms execution
    if wait_timeout:
        got = evt.wait(timeout=timeout_sec)
        with _pending_lock:
            pending = _pending_screenshots.pop(msg_id, {})
        result_data = pending.get("result")
        if not got or not result_data:
            return {
                "success": True,
                "result": (
                    f"Команда '{command}' отправлена → {target_name} "
                    f"(ack не получен за {timeout_sec}с)"
                ),
                "ack": False,
            }
        return {
            "success": result_data.get("success", True),
            "result": f"Команда '{command}' выполнена → {target_name}",
            "ack": True,
            "data": result_data,
        }

    return {"success": True, "result": f"Команда '{command}' отправлена → {target_name} (id={msg_id})"}


def _do_satellite_ui(koan, kwargs):
    """Open Koan Satellite UI flows remotely via the Satellite app tool."""
    route = (kwargs.get("route") or "").strip().lower()
    pair_code = (kwargs.get("pair_code") or "").strip().upper()
    relay_api = (kwargs.get("relay_api") or "").strip()
    qr_payload = kwargs.get("qr_payload") or ""
    permission_target = (kwargs.get("permission_target") or "").strip().lower()

    if not route:
        if permission_target:
            route = "permissions"
        elif pair_code or qr_payload:
            route = "pairing"

    if not route:
        return {"success": False, "error": "Укажи route для satellite_ui (например pairing или permissions)"}

    if route == "permissions" and not permission_target:
        return {"success": False, "error": "Для route=permissions укажи permission_target"}

    auto_pair = _parse_bool(kwargs.get("auto_pair"), default=bool(pair_code or qr_payload))
    app_args = {"action": "open_self", "route": route}
    if pair_code:
        app_args["pair_code"] = pair_code
    if relay_api:
        app_args["relay_api"] = relay_api
    if qr_payload:
        app_args["qr_payload"] = qr_payload
    if permission_target:
        app_args["permission_target"] = permission_target
    if auto_pair:
        app_args["auto_pair"] = True

    cmd_kwargs = dict(kwargs)
    cmd_kwargs["command"] = "app"
    cmd_kwargs["args"] = app_args
    cmd_kwargs.setdefault("wait_result", 10)

    result = _do_command(koan, cmd_kwargs)
    if result.get("success"):
        target_desc = kwargs.get("target_device_id") or kwargs.get("device_hint") or "satellite"
        result["result"] = f"Открыт flow '{route}' на {target_desc}"
    return result


def _do_ota_publish(koan, kwargs):
    """Publish a built Satellite APK to Relay OTA manifest/storage."""
    creds = _load_creds(koan)
    if not creds:
        return {"success": False, "error": "Сначала выполни setup для Relay credentials"}

    access_token = creds.get("access_token", "")
    if not access_token:
        return {"success": False, "error": "access_token отсутствует в Relay credentials"}

    apk_path, apk_err = _resolve_satellite_apk_path(kwargs.get("apk_path"))
    if apk_err:
        return {"success": False, "error": apk_err}

    version = (kwargs.get("version") or _read_satellite_version() or "").strip()
    if not version:
        return {"success": False, "error": "Не удалось определить версию Satellite APK. Укажи version явно."}

    release_notes = str(kwargs.get("release_notes") or "").strip()
    force_update = _parse_bool(kwargs.get("force_update"), default=False)
    min_supported_version = str(kwargs.get("min_supported_version") or "0.1.0").strip() or "0.1.0"

    api_base = creds["relay_url"] + "/api/v1"
    result = _api_post_multipart_auth(
        api_base + "/satellite/update/publish",
        access_token,
        fields={
            "version": version,
            "release_notes": release_notes,
            "force_update": "true" if force_update else "false",
            "min_supported_version": min_supported_version,
        },
        file_field="apk",
        file_path=apk_path,
        upload_filename=f"koan-satellite-{version}.apk",
        mime_type="application/vnd.android.package-archive",
        creds=creds,
        koan=koan,
    )

    if not result:
        return {"success": False, "error": "Пустой ответ от Relay OTA publish endpoint"}
    if result.get("detail"):
        return {"success": False, "error": str(result.get("detail"))}
    if not result.get("success"):
        return {"success": False, "error": f"OTA publish failed: {result}"}

    return {
        "success": True,
        "result": f"OTA APK опубликован: {result.get('version', version)}",
        "version": result.get("version", version),
        "filename": result.get("filename", ""),
        "sha256": result.get("sha256", ""),
        "file_size": result.get("file_size", 0),
        "apk_path": apk_path,
    }


def _do_ota_remote(koan, kwargs, mode="status"):
    """Run Satellite's built-in OTA tool remotely via Relay."""
    cmd_kwargs = dict(kwargs)
    cmd_kwargs["command"] = "update"
    cmd_kwargs["args"] = {"action": mode}
    # OTA must bootstrap old satellites that still reply only on the flat raw path.
    cmd_kwargs["raw"] = True
    default_wait = 180 if mode == "check" else 30 if mode == "install" else 15
    cmd_kwargs.setdefault("wait_result", default_wait)
    result = _do_command(koan, cmd_kwargs)
    if result.get("success"):
        target_desc = kwargs.get("target_device_id") or kwargs.get("device_hint") or "satellite"
        result["result"] = f"OTA {mode} отправлен → {target_desc}"
    return result


def _do_ota_deploy(koan, kwargs):
    """Publish OTA APK, then ask the satellite to check/download it, optionally install."""
    publish_result = _do_ota_publish(koan, kwargs)
    if not publish_result.get("success"):
        return publish_result

    check_result = _do_ota_remote(koan, kwargs, mode="check")
    if not check_result.get("success"):
        return {
            "success": False,
            "error": check_result.get("error", "OTA check failed"),
            "published": publish_result,
        }

    if not _parse_bool(kwargs.get("install"), default=False):
        return {
            "success": True,
            "result": f"OTA опубликован и check/download отправлен: {publish_result.get('version', '')}",
            "published": publish_result,
            "check": check_result,
        }

    install_result = _do_ota_remote(koan, kwargs, mode="install")
    if not install_result.get("success"):
        return {
            "success": False,
            "error": install_result.get("error", "OTA install failed"),
            "published": publish_result,
            "check": check_result,
            "install": install_result,
        }

    return {
        "success": True,
        "result": f"OTA опубликован и install запущен: {publish_result.get('version', '')}",
        "published": publish_result,
        "check": check_result,
        "install": install_result,
    }


# ════════════════════════════════════════════
#  Device Screenshot: send + wait + vision
# ════════════════════════════════════════════

def _resolve_device(kwargs):
    """Resolve target device from hint or explicit ID.

    Returns (device_dict, error_msg).
    Uses device_hint (телефон/компьютер/имя) or target_device_id.
    """
    def _device_label(d):
        name = d.get("name", "?")
        did = d.get("device_id", "")
        dtype = d.get("device_type", "?")
        return f"{name} [{dtype}] ({did[:8]}...)"

    def _is_computer_like(d):
        dtype = (d.get("device_type") or "").lower()
        name = (d.get("name") or "").lower()
        if dtype == "primary":
            return True
        return any(token in name for token in (
            "win-", "desktop", "laptop", "notebook", "pc", "workstation",
        ))

    def _is_phone_like(d):
        dtype = (d.get("device_type") or "").lower()
        name = (d.get("name") or "").lower()
        if dtype == "primary":
            return False
        if _is_computer_like(d):
            return False
        return any(token in name for token in (
            "huawei", "samsung", "xiaomi", "oneplus", "google", "pixel",
            "oppo", "vivo", "realme", "honor", "mao-", "lx9n", "android",
        )) or dtype == "satellite"

    target = kwargs.get("target_device_id", "").strip() or kwargs.get("device_id", "").strip()
    hint = kwargs.get("device_hint", "").strip().lower()

    if target:
        for d in _cached_devices_full:
            if d.get("device_id") == target:
                return d, None
        return {
            "device_id": target,
            "name": _satellite_name(target),
            "device_type": "",
            "status": "unknown",
        }, None

    if not _cached_devices_full:
        return None, "Нет данных об устройствах. Сначала devices."

    # Filter online relay devices except web shadow clients
    online = [d for d in _cached_devices_full
              if d.get("status") == "online" and d.get("device_type") != "web"]

    if not online:
        return None, "Нет online устройств."

    if not hint:
        if len(online) == 1:
            return online[0], None
        # Multiple — list them
        lines = [f"  {i+1}. {_device_label(d)}" for i, d in enumerate(online)]
        return (
            None,
            "Несколько устройств online, укажи device_hint или target_device_id:\n"
            + "\n".join(lines),
        )

    # Match by hint
    phone_keywords = ("телефон", "phone", "смартфон", "android", "huawei", "samsung", "xiaomi", "iphone", "мобил")
    pc_keywords = (
        "компьютер",
        "computer",
        "pc",
        "пк",
        "ноутбук",
        "laptop",
        "win",
        "desktop",
        "primary",
        "праймари",
        "комп",
    )

    candidates = []

    if any(k in hint for k in phone_keywords):
        candidates = [d for d in online if _is_phone_like(d)]

    elif any(k in hint for k in pc_keywords):
        candidates = [d for d in online if _is_computer_like(d)]

    else:
        candidates = [
            d for d in online
            if hint in d.get("name", "").lower() or hint in d.get("device_id", "").lower()
        ]

    if len(candidates) == 1:
        return candidates[0], None

    if len(candidates) > 1:
        lines = [f"  {i+1}. {_device_label(d)}" for i, d in enumerate(candidates)]
        return None, f"Несколько устройств подходят под '{hint}':\n" + "\n".join(lines)

    # When a specific category was requested (phone/pc) but no online
    # candidates found — check for offline matches instead of falling back
    # to an unrelated device.
    if not candidates and hint:
        all_devices = _cached_devices_full
        is_category_hint = (
            any(k in hint for k in phone_keywords)
            or any(k in hint for k in pc_keywords)
        )
        if is_category_hint:
            if any(k in hint for k in phone_keywords):
                offline_matches = [d for d in all_devices if _is_phone_like(d)]
            else:
                offline_matches = [d for d in all_devices if _is_computer_like(d)]
            if offline_matches:
                lines = [f"  {_device_label(d)} — {d.get('status', 'offline')}"
                         for d in offline_matches]
                return None, (
                    f"Устройства, подходящие под '{hint}', сейчас offline:\n"
                    + "\n".join(lines)
                    + "\nПопробуй позже или включи устройство."
                )

    # Fallback: first online (only if no specific category was requested)
    is_category_hint = (
        any(k in hint for k in phone_keywords)
        or any(k in hint for k in pc_keywords)
    )
    if not is_category_hint and len(online) == 1:
        return online[0], None

    if not online:
        return None, "Нет online устройств."

    lines = [f"  {i+1}. {_device_label(d)}" for i, d in enumerate(online)]
    return None, f"Не удалось определить устройство по подсказке '{hint}':\n" + "\n".join(lines)


def _do_device_screenshot(koan, kwargs):
    """Take screenshot from remote device, wait for result, run vision recognition."""
    if not _ws_connected.is_set():
        conn = _ensure_connected(koan)
        if not conn.get("success"):
            return conn

    creds = _load_creds(koan)
    if not creds:
        return {"success": False, "error": "Credentials не найдены"}

    # Refresh devices for fresh status
    _refresh_satellites(creds, koan)

    target_info, err = _resolve_device(kwargs)
    if err:
        return {"success": False, "error": err}

    target = target_info.get("device_id", "")
    target_name = target_info.get("name", "?")
    target_type = target_info.get("device_type", "")

    # Local primary is also a computer target: execute local screenshot and keep
    # the same response contract as device_screenshot.
    if target and (target == creds.get("device_id") or target_type == "primary"):
        if not koan:
            return {"success": False, "error": "Koan context required for local primary screenshot"}
        local_result = koan.call("look", target="desktop", mode="read")
        if not isinstance(local_result, dict):
            return {
                "success": False,
                "error": f"Неожиданный результат look: {type(local_result).__name__}",
            }
        result = dict(local_result)
        result["device"] = target_name
        result["device_id"] = target
        result.setdefault("_response_hint", (
            f"Скриншот с {target_name}. Перескажи описание своими словами. "
            "НЕ показывай путь и технические поля."
        ))
        return result

    # Always send "screenshot" — each satellite (PC or phone) takes its own screen
    msg_id = f"cmd_{int(time.time() * 1000)}"

    # Register pending screenshot
    evt = threading.Event()
    with _pending_lock:
        _pending_screenshots[msg_id] = {"event": evt, "result": None, "target": target}

    envelope = {
        "v": 1,
        "id": msg_id,
        "type": "command",
        "command": "screenshot",
        "args": {},
        "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
        "to": {"user_id": creds["user_id"], "device_id": target},
        "metadata": {"requires_ack": True, "wait_result": True},
    }

    ok = _ws_send(envelope)
    if not ok:
        with _pending_lock:
            _pending_screenshots.pop(msg_id, None)
        return {"success": False, "error": "WebSocket не подключён"}

    # Wait for result (max 60s — first call needs MediaProjection consent + capture)
    got = evt.wait(timeout=60)
    with _pending_lock:
        pending = _pending_screenshots.pop(msg_id, {})
    result_data = pending.get("result")

    if not got or not result_data:
        return {"success": False, "error": f"Таймаут ожидания скриншота от {target_name} (60с)"}

    if not result_data.get("success"):
        return {"success": False, "error": f"Ошибка скриншота от {target_name}: {result_data.get('error', '?')}"}

    screenshot_path = result_data.get("screenshot_path", "")
    description = ""
    skip_vision = kwargs.get("skip_vision", False)

    # Run vision recognition if available (skip_vision=True skips this for callers that do their own vision)
    if screenshot_path and koan and not skip_vision:
        try:
            desc_result = koan.call("look", target="file", mode="read",
                                     path=screenshot_path)
            if isinstance(desc_result, dict):
                description = desc_result.get("description", "")
            elif isinstance(desc_result, str):
                description = desc_result
        except Exception as exc:
            print(f"[RELAY_DBG] vision describe failed: {exc}", file=_sys.stderr, flush=True)

    # Push screenshot feed entry with clickable chip and vision text
    if screenshot_path and koan:
        feed_data = {"screenshots": [screenshot_path]}
        thumb_b64 = _make_thumbnail_b64(screenshot_path)
        if thumb_b64:
            feed_data["thumbnails"] = [{"data": thumb_b64, "description": description or "screenshot"}]
        feed_contexts = [{
            "type": "screenshot",
            "ref": screenshot_path,
            "title": description or f"Скриншот с {target_name}",
        }]
        koan.call("feed_push",
            title=f"📸 Скриншот от {target_name}",
            body=description or f"Скриншот с {target_name}",
            source="relay",
            event_type="screenshot",
            data=feed_data,
            contexts=feed_contexts,
        )

    return {
        "success": True,
        "device": target_name,
        "device_id": target,
        "screenshot_path": screenshot_path,
        "description": description or "Vision-модель недоступна",
        "_response_hint": (
            f"Скриншот с {target_name}. Перескажи описание своими словами. "
            "НЕ показывай путь и технические поля."
        ),
    }


# ════════════════════════════════════════════
#  WebSocket loop (pure-socket, no dependencies)
# ════════════════════════════════════════════

def _ws_loop(creds, koan):
    """Persistent WS connection loop with reconnect."""
    global _ws_socket
    # Start backoff at 5s (was 2s) so an early Close frame from Relay
    # does not immediately re-arm the same handshake. The relay closes
    # the previous session whenever a new one with the same device_id
    # connects; reconnecting too fast just makes us our own DoS source.
    reconnect_delay = 5
    healthy_session_reset_sec = 60.0

    while not _ws_stop.is_set():
        session_started_at = time.monotonic()
        try:
            _ws_run_once(creds, koan)
        except Exception:
            session_elapsed_sec = max(0.0, time.monotonic() - session_started_at)
            if session_elapsed_sec >= healthy_session_reset_sec:
                reconnect_delay = 5
            _ws_connected.clear()
            if not _ws_stop.is_set():
                time.sleep(min(reconnect_delay, 60))
                reconnect_delay = min(reconnect_delay * 2, 60)
        else:
            session_elapsed_sec = max(0.0, time.monotonic() - session_started_at)
            if session_elapsed_sec >= healthy_session_reset_sec:
                reconnect_delay = 5
            if not _ws_stop.is_set():
                time.sleep(min(reconnect_delay, 60))
                reconnect_delay = min(reconnect_delay * 2, 60)
            else:
                reconnect_delay = 5


def _ws_run_once(creds, koan):
    """Single WS session."""
    global _ws_socket
    import socket

    relay_url = creds["relay_url"]
    device_id = creds["device_id"]
    user_id = creds["user_id"]
    hmac_key = creds["hmac_key"]

    # Build WS auth values
    timestamp = str(int(time.time()))
    message = f"{device_id}:{user_id}:{timestamp}"
    signature = hmac_mod.new(hmac_key.encode(), message.encode(), hashlib.sha256).hexdigest()

    # Parse relay URL
    is_https = relay_url.startswith("https://")
    host_port = relay_url.split("://", 1)[1]
    if ":" in host_port:
        host, port = host_port.rsplit(":", 1)
        port = int(port)
    else:
        host = host_port
        port = 443 if is_https else 80

    ws_path = (
        f"/ws?device_id={device_id}&user_id={user_id}"
        f"&timestamp={timestamp}&signature={signature}"
    )

    raw_sock = None
    sock = None
    try:
        # TCP + TLS
        raw_sock = socket.create_connection((host, port), timeout=15)
        if is_https:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE  # Self-signed cert
            sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            sock = raw_sock

        # WebSocket handshake
        # Note: HMAC auth params are sent in BOTH headers (x-sangha-*) and
        # query string. Server reads from headers (see relay's
        # `src/ws/_auth_helpers.py`). Query string is kept for backwards
        # compatibility / observability in nginx access logs.
        import base64
        ws_key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            f"GET {ws_path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"x-sangha-device-id: {device_id}\r\n"
            f"x-sangha-user-id: {user_id}\r\n"
            f"x-sangha-timestamp: {timestamp}\r\n"
            f"x-sangha-signature: {signature}\r\n"
            f"\r\n"
        )
        sock.sendall(handshake.encode())

        # Read handshake response
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("WS handshake failed: no response")
            resp += chunk

        status_line = resp.split(b"\r\n")[0].decode()
        if "101" not in status_line:
            raise ConnectionError(f"WS handshake failed: {status_line}")

        with _relay_lock:
            _ws_socket = sock
        _ws_connected.set()

        _relay_ok(f"✓ WebSocket подключён к {relay_url}")

        # Refresh satellite device list so broadcast_channel_message knows recipients
        _refresh_satellites(creds, koan)

        # Register ChannelProjection hook so feed events reach connected Satellites
        _register_channel_projection_hook(koan)

        # Register PresenceBus hook so live states reach connected Satellites
        _register_presence_hook(koan)

        # Message loop
        sock.settimeout(45)  # Heartbeat is every 30s, so 45s timeout
        import sys as _sys
        _last_satellite_refresh = time.time()
        _relay_log("Message loop started — ожидание сообщений")
        while not _ws_stop.is_set():
            try:
                # Periodic satellite list refresh (every 120s)
                now = time.time()
                if now - _last_satellite_refresh > 120:
                    _last_satellite_refresh = now
                    try:
                        _refresh_satellites(creds, koan)
                    except Exception as _re:
                        print(f"[RELAY_WS] Periodic satellite refresh failed: {_re}", file=_sys.stderr, flush=True)
                frame = _ws_recv_frame(sock)
                if frame is None:
                    _relay_warn("Frame is None — соединение закрыто сервером")
                    break  # Connection closed
                opcode, payload = frame
                if opcode == 0x1:  # Text
                    text = payload.decode("utf-8")
                    print(f"[RELAY_WS] TEXT frame len={len(text)} preview={text[:120]}", file=_sys.stderr, flush=True)
                    _handle_relay_message(text, creds, koan, sock)
                elif opcode == 0x8:  # Close
                    _relay_warn("Close frame от сервера")
                    break
                elif opcode == 0x9:  # Ping
                    _ws_send_frame(sock, 0xA, payload)  # Pong
            except socket.timeout:
                # Send client ping
                _ws_send_frame(sock, 0x9, b"keepalive")
                # Also check satellite refresh on timeout (every 120s)
                now = time.time()
                if now - _last_satellite_refresh > 120:
                    _last_satellite_refresh = now
                    try:
                        _refresh_satellites(creds, koan)
                    except Exception:
                        pass
            except Exception as _exc:
                _relay_warn(f"WS exception: {_exc}")
                break
        _relay_warn("Message loop ended — соединение закрыто")
    finally:
        with _pending_clock_lock:
            _pending_clock_probes.clear()
        _ws_connected.clear()
        with _relay_lock:
            if _ws_socket is sock:
                _ws_socket = None
        try:
            if sock is not None:
                sock.close()
            elif raw_sock is not None:
                raw_sock.close()
        except Exception as exc:
            print(f"[RELAY_DBG] sock close after loop failed: {exc}", file=_sys.stderr, flush=True)


# ════════════════════════════════════════════
#  Feed Sync: broadcast new feed entries to satellites
# ════════════════════════════════════════════

def _refresh_satellites(creds, koan=None):
    """Refresh cached satellite device list from Relay API."""
    global _cached_satellites, _cached_devices_full
    access_token = creds.get("access_token", "")
    if not access_token:
        return
    api_base = creds["relay_url"] + "/api/v1"
    devices = _api_get(api_base + "/pairing/devices", access_token, creds=creds, koan=koan)
    if not isinstance(devices, list):
        devices = _api_get(api_base + "/devices", access_token, creds=creds, koan=koan) or []
    _cached_satellites = [
        {"device_id": d.get("device_id") or d.get("id"), "name": d.get("name", "")}
        for d in devices
        if d.get("device_type") == "satellite" and (d.get("device_id") or d.get("id"))
    ]
    # Full device list for device_screenshot resolution (incl. status and type)
    _cached_devices_full = [
        {
            "device_id": d.get("device_id") or d.get("id"),
            "name": d.get("name", ""),
            "device_type": d.get("device_type", ""),
            "status": d.get("status", "offline"),
        }
        for d in devices
        if d.get("device_id") or d.get("id")
    ]
    # Log device availability
    if _cached_devices_full:
        lines = []
        for d in _cached_devices_full:
            status_icon = "🟢" if d["status"] == "online" else "🔴"
            lines.append(
                f"  {status_icon} {d['name']} ({d['device_type']}) "
                f"[{d['device_id'][:12]}] status={d['status']}"
            )
        _relay_log(f"Устройства ({len(_cached_devices_full)}):\n" + "\n".join(lines))
        sat_count = len(_cached_satellites)
        sat_names = ", ".join(s["name"] or s["device_id"][:8] for s in _cached_satellites)
        _relay_log(f"Satellites для broadcast: {sat_count} [{sat_names}]")
    else:
        _relay_warn("Устройств не найдено (список пуст)")
    _probe_satellite_clocks(creds)
    # Web virtual device receives feed_sync via relay web_handler (not direct broadcast)
    # Adding it here caused message floods that crashed WS connections

    # Sync satellite_device entities: create Koan entity for each paired satellite
    # that isn't yet recorded locally (Relay doesn't notify Primary on pairing)
    if koan:
        try:
            existing_result = koan.call("satellite_device_list")
            if isinstance(existing_result, dict):
                existing_items = existing_result.get("items", [])
            else:
                existing_items = []
            known_relay_ids = set()
            for item in existing_items:
                item_data = item.get("data") or {}
                if isinstance(item_data, str):
                    try:
                        import json as _json2
                        item_data = _json2.loads(item_data)
                    except Exception:
                        item_data = {}
                rid = item_data.get("relay_device_id", "")
                if rid:
                    known_relay_ids.add(rid)
            for d in devices:
                if d.get("device_type") != "satellite":
                    continue
                if not d.get("is_paired"):
                    continue
                relay_device_id = d.get("device_id") or d.get("id", "")
                if not relay_device_id or relay_device_id in known_relay_ids:
                    continue
                dname = d.get("name") or f"Satellite-{relay_device_id[:8]}"
                koan.call(
                    "satellite_device_add",
                    title=dname,
                    description=f"Satellite device paired via Relay. Relay ID: {relay_device_id}",
                    data={
                        "device_name": dname,
                        "device_type": "satellite",
                        "relay_device_id": relay_device_id,
                        "os_info": d.get("os_info", ""),
                        "capabilities": d.get("capabilities", []),
                        "status": d.get("status", "offline"),
                        "last_sync": "",
                    },
                )
                _relay_log(f"✓ satellite_device entity создана: {dname} ({relay_device_id[:12]})")
        except Exception as _sync_err:
            _relay_warn(f"satellite_device sync failed: {_sync_err}")


def _broadcast_to_satellites(msg, creds):
    """Send a message to all cached satellite devices."""
    for sat in _cached_satellites:
        envelope = dict(msg)
        envelope["from"] = {"user_id": creds["user_id"], "device_id": creds["device_id"]}
        envelope["to"] = {"user_id": creds["user_id"], "device_id": sat["device_id"]}
        _ws_send(envelope)


def _send_status_to(target_device_id, creds):
    """Send current Koan status to a specific device."""
    try:
        req = urllib.request.Request("http://127.0.0.1:3000/api/status")
        with urllib.request.urlopen(req, timeout=5) as resp:
            status_data = json.loads(resp.read())
        _ws_send({
            "v": 1,
            "id": f"status_{int(time.time())}",
            "type": "status_sync",
            "status": status_data,
            "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
            "to": {"user_id": creds["user_id"], "device_id": target_device_id},
            "metadata": {"requires_ack": False},
        })
    except Exception as exc:
        print(f"[RELAY_DBG] status push to {target_device_id[:8]} failed: {exc}", file=_sys.stderr, flush=True)


def _broadcast_status(creds):
    """Broadcast Koan status to all connected devices."""
    try:
        req = urllib.request.Request("http://127.0.0.1:3000/api/status")
        with urllib.request.urlopen(req, timeout=5) as resp:
            status_data = json.loads(resp.read())
        msg = {
            "v": 1,
            "id": f"status_{int(time.time())}",
            "type": "status_sync",
            "status": status_data,
            "metadata": {"requires_ack": False},
        }
        _broadcast_to_satellites(msg, creds)
    except Exception as exc:
        print(f"[RELAY_DBG] status broadcast failed: {exc}", file=_sys.stderr, flush=True)


def _parse_sync_limit(msg, default=50, maximum=100):
    payload = msg.get("payload") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            payload = {}
    try:
        limit = int(payload.get("limit", default)) if isinstance(payload, dict) else default
    except Exception:
        limit = default
    return max(1, min(limit, maximum))


def _tools_from_koan(koan):
    return getattr(koan, "_tools_manager", None) or getattr(koan, "tools_manager", None)


def _feed_entries_for_sync(koan, limit):
    tools = _tools_from_koan(koan)
    feed = getattr(tools, "feed", None) if tools is not None else None
    if feed is not None and callable(getattr(feed, "get_last", None)):
        return feed.get_last(limit)
    if koan is not None and callable(getattr(koan, "call", None)):
        result = koan.call("feed_read", limit=limit, hide_noise=False)
        if isinstance(result, dict):
            return result.get("entries", []) or []
    return []


def _dict_value(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _entry_time_iso(entry):
    ts = entry.get("ts")
    if isinstance(ts, (int, float)) and ts > 0:
        try:
            return datetime.fromtimestamp(ts, timezone.utc).isoformat()
        except Exception:
            pass
    entry_time = entry.get("created_at") or entry.get("time") or entry.get("updated_at")
    return entry_time or datetime.now(timezone.utc).isoformat()


def _history_entry_payload(entry, koan):
    tools = _tools_from_koan(koan)
    cp = getattr(tools, "channel_projection", None) if tools is not None else None
    event_type = str(entry.get("type") or entry.get("event_type") or "system_event")
    title = str(entry.get("title") or "")
    body = str(entry.get("body") or entry.get("summary_medium") or entry.get("summary") or "")
    data = _dict_value(entry.get("data"))
    source = str(entry.get("source") or "feed")

    kind = None
    content = body or title
    resolver = getattr(cp, "_resolve_kind_and_content", None)
    if callable(resolver):
        try:
            kind, resolved_content = resolver(event_type, title, body, data)
            if resolved_content:
                content = resolved_content
        except Exception:
            kind = None

    role = "assistant"
    if event_type == "user_message":
        role = "user"
        kind = "chat"
        content = title or body
    elif event_type == "koan_response":
        kind = "chat"
        content = body or title
    elif kind is None:
        kind = "system_event"
        content = body or title

    entry_id = entry.get("id") or int(time.time() * 1000)
    metadata = {
        "kind": kind,
        "feed_event": event_type,
        "source": source,
        "title": title,
        "body": body,
        "summary_short": entry.get("summary_short") or data.get("summary_short") or "",
        "summary_medium": entry.get("summary_medium") or data.get("summary_medium") or "",
        "feed_data": data,
        "chain": entry.get("chain"),
        "contexts": entry.get("contexts") or [],
        "history": True,
    }
    for key in ("screenshots", "entry_id", "type_id", "status", "tags"):
        if key in data:
            metadata[key] = data[key]
        elif key in entry:
            metadata[key] = entry[key]
    return {
        "channel_id": "koan:self",
        "id": f"feed_{entry_id}",
        "role": role,
        "content": content,
        "created_at": _entry_time_iso(entry),
        "metadata": metadata,
    }, kind, content


def _handle_sync_request(msg, creds, koan):
    sender_device = (msg.get("from") or {}).get("device_id", "")
    if not sender_device:
        return
    limit = _parse_sync_limit(msg)
    entries = _feed_entries_for_sync(koan, limit)
    sent = 0
    for entry in entries:
        try:
            payload, kind, content = _history_entry_payload(entry, koan)
            outer_meta = {
                "requires_ack": False,
                "channel_id": payload["channel_id"],
                "kind": kind,
                "history": True,
            }
            _ws_send({
                "v": 1,
                "id": f"hist_{payload['id']}_{int(time.time() * 1000)}",
                "type": "channel.message",
                "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
                "to": {"user_id": creds["user_id"], "device_id": sender_device},
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "encrypted_payload": json.dumps(payload, ensure_ascii=False),
                "metadata": outer_meta,
            })
            sent += 1
        except Exception as exc:
            _relay_warn(f"history sync entry failed: {exc}")
    _relay_log(f"SYNC history -> {sender_device} sent={sent}/{len(entries)}")


# ════════════════════════════════════════════
# Legacy feed_sync transport REMOVED (Stage 5b, MIGRATION_PLAN_D_CHAT_UNIFIED).
# Initial sync now answers sync_request with ordinary channel.message envelopes,
# so Relay Web renders history through the same path as live events.
# ════════════════════════════════════════════


def _handle_relay_message(raw, creds, koan, sock):
    """Process incoming message from Relay."""
    import sys as _sys
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError:
        print(f"[RELAY_MSG] JSON decode error: {raw[:200]}", file=_sys.stderr, flush=True)
        return

    msg_type = msg.get("type", "")

    if msg_type == "sync_request":
        _handle_sync_request(msg, creds, koan)
        return

    # Debug: log all non-trivial messages
    if msg_type not in ("ping", "pong", "ack"):
        sender_id = msg.get('from', {}).get('device_id', '?')
        sender_name = _satellite_name(sender_id) if sender_id != '?' else '?'
        if sender_id != '?':
            _remember_device(sender_id, name=sender_name)
        _relay_log(
            f"⬅ RECV type={msg_type} from={sender_name} [{sender_id[:12]}]"
        )

    if msg_type == "ping":
        # Server ping — respond with pong
        pong = json.dumps({"type": "pong", "id": msg.get("id", "")})
        _ws_send_text(sock, pong)
        return

    if msg_type == "status":
        return  # Device status update, ignore for now

    if msg_type == "ack":
        return  # Delivery acknowledgment, ignore for now

    # Channel list request from satellite → respond with koan:self channel metadata
    if msg_type == "channel_list_request":
        sender = msg.get("from", {}).get("device_id", "")
        _relay_log(f"⬅ channel_list_request от {_satellite_name(sender)}")
        _respond_channel_list(sender, creds, koan)
        return

    # Command response from satellite (e.g. screenshot result)
    if msg_type in ("command_response", "command_result"):
        sender = msg.get("from", {}).get("device_id", "")
        sender_name = _satellite_name(sender)
        payload_result = {}
        if msg.get("encrypted_payload"):
            try:
                parsed_payload = json.loads(msg.get("encrypted_payload") or "")
                if isinstance(parsed_payload, dict):
                    payload_result = parsed_payload
            except Exception:
                payload_result = {}

        data = msg.get("data", {})
        if (not isinstance(data, dict) or not data) and isinstance(payload_result.get("data"), dict):
            data = payload_result.get("data") or {}

        result = msg.get("result")
        if result is None:
            result = payload_result.get("data", data)

        error = msg.get("error", "") or payload_result.get("error", "")
        success = msg.get("success")
        if success is None:
            success = payload_result.get("success", True)

        payload_meta = payload_result.get("metadata") if isinstance(payload_result.get("metadata"), dict) else {}

        reply_to = (
            msg.get("command_id")
            or payload_result.get("command_id")
            or msg.get("metadata", {}).get("in_reply_to", "")
            or payload_meta.get("in_reply_to", "")
            or msg.get("metadata", {}).get("correlation_id", "")
            or payload_meta.get("correlation_id", "")
        )

        pending_command = ""
        if reply_to:
            with _pending_lock:
                pending = _pending_screenshots.get(reply_to)
                if pending:
                    pending_command = pending.get("command", "")

        if not pending_command:
            with _pending_lock:
                fallback_matches = [
                    (pending_id, pending)
                    for pending_id, pending in _pending_screenshots.items()
                    if str(pending.get("target") or "").strip() == sender
                ]
            if len(fallback_matches) == 1:
                reply_to, pending = fallback_matches[0]
                pending_command = pending.get("command", "")
            elif len(fallback_matches) > 1:
                unique_commands = {
                    str(pending.get("command") or "").strip()
                    for _, pending in fallback_matches
                    if str(pending.get("command") or "").strip()
                }
                if len(unique_commands) == 1:
                    reply_to, pending = fallback_matches[0]
                    pending_command = pending.get("command", "")

        command = msg.get("command") or payload_result.get("command") or pending_command or "unknown"
        dedup_key = _command_result_dedup_key(sender, msg, command=command, reply_to=reply_to)
        if not _remember_command_result_key(dedup_key):
            print(
                f"[RELAY_COMMAND_RESULT] result from {sender[:12] if sender else '?'} deduped",
                file=_sys.stderr, flush=True,
            )
            return
        _relay_log(f"⬅ COMMAND RESPONSE от {sender_name}: {command} {'✅' if success else '❌'}")

        if reply_to and reply_to in _pending_screenshots:
            screenshot_path = ""
            if success and isinstance(data, dict) and data.get("image_base64"):
                import base64
                ts = int(time.time())
                raw = base64.b64decode(data["image_base64"])
                ext = ".jpg" if raw[:2] == b'\xff\xd8' else ".png"
                filename = f"satellite_{sender[:8]}_{ts}{ext}"
                data_root = koan.call("get_data_root") if koan and hasattr(koan, "call") else "data"
                if isinstance(data_root, dict):
                    data_root = data_root.get("result", "data")
                screenshots_dir = os.path.join(str(data_root), "_screenshots")
                os.makedirs(screenshots_dir, exist_ok=True)
                screenshot_path = os.path.join(screenshots_dir, filename)
                with open(screenshot_path, "wb") as f:
                    f.write(raw)
            with _pending_lock:
                pending = _pending_screenshots.get(reply_to)
                if pending:
                    pending["result"] = {
                        "success": success,
                        "command": command,
                        "data": data,
                        "result": result,
                        "screenshot_path": screenshot_path,
                        "error": error,
                        "sender": sender_name,
                    }
                    pending["event"].set()
            return  # Don't push to feed — caller will handle it

        command_event = _command_result_to_cross_device_event(
            msg,
            command=command,
            success=bool(success),
            error=error,
            result=result,
            data=data,
        )
        if command_event is not None:
            _ingest_relay_cross_device_event(command_event, sender, koan)

        # Skip screenshot commands — _do_device_screenshot handles feed entry
        if command == "screenshot":
            return

        # Save screenshot if present (don't dump base64 into feed body!)
        screenshot_path = ""
        feed_data = {}
        if success and isinstance(result, dict) and result.get("image_base64"):
            try:
                ts = int(time.time())
                raw_bytes = base64.b64decode(result["image_base64"])
                ext = ".jpg" if raw_bytes[:2] == b'\xff\xd8' else ".png"
                filename = f"satellite_{sender[:8]}_{ts}{ext}"
                data_root = koan.call("get_data_root") if koan and hasattr(koan, "call") else "data"
                if isinstance(data_root, dict):
                    data_root = data_root.get("result", "data")
                screenshots_dir = os.path.join(str(data_root), "_screenshots")
                os.makedirs(screenshots_dir, exist_ok=True)
                screenshot_path = os.path.join(screenshots_dir, filename)
                with open(screenshot_path, "wb") as f:
                    f.write(raw_bytes)
                feed_data["screenshots"] = [screenshot_path]
            except Exception:
                pass

        # Build clean body (no base64)
        if error:
            body = error
        elif isinstance(result, str):
            body = result
        elif isinstance(result, dict):
            clean = {k: v for k, v in result.items() if k != "image_base64"}
            body = json.dumps(clean, ensure_ascii=False) if clean else ""
        else:
            body = str(result)

        if koan:
            push_kwargs = {
                "title": f"📋 {sender_name}: {command} ({'✅' if success else '❌'})",
                "body": body,
                "source": "relay",
                "event_type": "command_result",
            }
            if feed_data:
                push_kwargs["data"] = feed_data
            koan.call("feed_push", **push_kwargs)
        return

    if msg_type == "screenshot_result":
        sender = msg.get("from", {}).get("device_id", "")
        sender_name = _satellite_name(sender)
        data = msg.get("data", {})

        screenshot_dedup_key = _screenshot_result_dedup_key(sender, msg)
        if not _remember_screenshot_result_key(screenshot_dedup_key):
            print(
                f"[RELAY_SCREENSHOT_RESULT] result from {sender[:12] if sender else '?'} deduped",
                file=_sys.stderr, flush=True,
            )
            return

        screenshot_event = _screenshot_result_to_cross_device_event(msg)
        if screenshot_event is not None:
            _ingest_relay_cross_device_event(screenshot_event, sender, koan)

        # Check if this is a pending device_screenshot request
        reply_to = msg.get("command_id") or msg.get("metadata", {}).get("in_reply_to", "")
        if reply_to and reply_to in _pending_screenshots:
            screenshot_path = ""
            if koan and data.get("image_base64"):
                import base64
                ts = int(time.time())
                raw = base64.b64decode(data["image_base64"])
                ext = ".jpg" if raw[:2] == b'\xff\xd8' else ".png"
                filename = f"satellite_{sender[:8]}_{ts}{ext}"
                data_root = koan.call("get_data_root") if hasattr(koan, "call") else "data"
                if isinstance(data_root, dict):
                    data_root = data_root.get("result", "data")
                screenshots_dir = os.path.join(str(data_root), "_screenshots")
                os.makedirs(screenshots_dir, exist_ok=True)
                screenshot_path = os.path.join(screenshots_dir, filename)
                with open(screenshot_path, "wb") as f:
                    f.write(raw)
            with _pending_lock:
                pending = _pending_screenshots.get(reply_to)
                if pending:
                    pending["result"] = {
                        "success": True,
                        "screenshot_path": screenshot_path,
                        "sender": sender_name,
                    }
                    pending["event"].set()
            return  # Don't push to feed — caller will handle it

        if koan and data.get("image_base64"):
            # Save screenshot to data/_screenshots/
            import base64
            ts = int(time.time())
            raw = base64.b64decode(data["image_base64"])
            ext = ".jpg" if raw[:2] == b'\xff\xd8' else ".png"
            filename = f"satellite_{sender[:8]}_{ts}{ext}"
            data_root = koan.call("get_data_root") if hasattr(koan, "call") else "data"
            if isinstance(data_root, dict):
                data_root = data_root.get("result", "data")
            screenshots_dir = os.path.join(str(data_root), "_screenshots")
            os.makedirs(screenshots_dir, exist_ok=True)
            filepath = os.path.join(screenshots_dir, filename)
            with open(filepath, "wb") as f:
                f.write(raw)

            # Run vision recognition
            description = ""
            try:
                desc_result = koan.call("look", target="file", mode="read", path=filepath)
                if isinstance(desc_result, dict):
                    description = desc_result.get("description", "")
                elif isinstance(desc_result, str):
                    description = desc_result
            except Exception:
                pass

            feed_data = {"screenshots": [filepath]}
            # Thumbnail for cross-device rendering
            thumb_b64 = _make_thumbnail_b64(filepath)
            if thumb_b64:
                feed_data["thumbnails"] = [{"data": thumb_b64, "description": description or "screenshot"}]

            koan.call("feed_push",
                title=f"📸 Скриншот от {sender_name}",
                body=description or f"Скриншот с {sender_name}",
                source="relay",
                event_type="screenshot",
                data=feed_data,
                contexts=[{
                    "type": "screenshot",
                    "ref": filepath,
                    "title": description or f"Скриншот с {sender_name}",
                }],
            )
        return

    # Chat message from satellite → route through Koan agent (envelope format for streaming)
    if msg_type == "chat":
        text = msg.get("text", "").strip()
        sender = msg.get("from", {}).get("device_id", "")
        sender_name = _satellite_name(sender)
        _relay_log(f"⬅ CHAT от {sender_name}: {text[:100]!r}")
        if text and koan:
            threading.Thread(
                target=_process_satellite_chat_envelope,
                args=(text, sender, creds),
                daemon=True,
                name="relay-chat",
            ).start()
        return

    # Unified channel message from satellite (S2.2 envelope)
    if msg_type == "channel.message":
        text = msg.get("text", "").strip()
        sender = msg.get("from", {}).get("device_id", "")
        sender_name = _satellite_name(sender)
        channel_id = (msg.get("metadata") or {}).get("channel_id", "")
        _relay_log(f"⬅ CHANNEL.MESSAGE от {sender_name} ch={channel_id or 'direct'}: {text[:100]!r}")
        if text and koan:
            threading.Thread(
                target=_process_satellite_chat_envelope,
                args=(text, sender, creds),
                daemon=True,
                name="relay-chat-ch",
            ).start()
        return

    # Control signal from satellite → interrupt / regenerate / edit_last
    if msg_type == "channel.control":
        threading.Thread(
            target=_handle_channel_control,
            args=(msg,),
            daemon=True,
            name="relay-ctrl",
        ).start()
        return

    # HTTP-tunnel from Satellite WebView (unified UI). The Satellite proxies
    # /api/* fetches and SSE streams of the canonical desktop UI through the
    # relay; we replay them against local 127.0.0.1:3000 and ship results
    # back. See ai_koan/source/src/mind/relay_http_tunnel.py.
    if msg_type in ("http_request", "sse_subscribe", "sse_close"):
        relay_http_tunnel = _load_relay_http_tunnel()
        if relay_http_tunnel is None:
            _relay_warn(f"http-tunnel unavailable, dropping {msg_type}")
            return

        def _send(target_device, payload, msg_id):
            _ws_send({
                "v": 1,
                "id": msg_id or f"tun_{int(time.time() * 1000)}",
                "type": "http_response" if msg_type == "http_request" else "sse_event",
                "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
                "to": {"user_id": creds["user_id"], "device_id": target_device},
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "encrypted_payload": json.dumps(payload, ensure_ascii=False),
                "metadata": {"requires_ack": False},
            })

        if msg_type == "http_request":
            relay_http_tunnel.handle_http_request(msg, _send)
        elif msg_type == "sse_subscribe":
            # SSE close envelopes are special — use a dedicated sender that
            # always emits sse_close, never sse_event.
            def _sse_send(target_device, payload, msg_id):
                env_type = "sse_close" if str(msg_id or "").startswith("sseclose_") else "sse_event"
                _ws_send({
                    "v": 1,
                    "id": msg_id or f"sse_{int(time.time() * 1000)}",
                    "type": env_type,
                    "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
                    "to": {"user_id": creds["user_id"], "device_id": target_device},
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "encrypted_payload": json.dumps(payload, ensure_ascii=False),
                    "metadata": {"requires_ack": False},
                })
            relay_http_tunnel.handle_sse_subscribe(msg, _sse_send)
        else:  # sse_close
            relay_http_tunnel.handle_sse_close(msg, _send)
        return

    if msg_type in ("relay", "channel_msg"):
        # Check if this is a chat from Satellite in Envelope format
        encrypted = msg.get("encrypted_payload", "")
        text_field = msg.get("text", "").strip()
        sender = msg.get("from", {}).get("device_id", "") if msg.get("from") else ""
        sender_name = _satellite_name(sender) if sender else "?"

        _relay_log(
            f"⬅ ENVELOPE type={msg_type} от {sender_name} "
            f"encrypted_len={len(encrypted) if encrypted else 0} text={text_field[:80]!r}"
        )

        # Try to extract chat from encrypted_payload
        if encrypted and sender:
            try:
                payload = json.loads(encrypted) if isinstance(encrypted, str) else encrypted
                action = payload.get("action", "") or payload.get("type", "")
                kind = payload.get("kind", "")
                payload_text = payload.get("text", "").strip()
                _relay_log(f"  payload: action={action} kind={kind} text={payload_text[:80]!r}")

                if action in ("command_result", "command_response"):
                    embedded_msg = dict(msg)
                    embedded_msg["type"] = action
                    _handle_relay_message(
                        json.dumps(embedded_msg, ensure_ascii=False),
                        creds,
                        koan,
                        sock,
                    )
                    return

                if kind == "clock_sample":
                    _handle_clock_sample(payload, sender, koan)
                    return

                if kind == "audio_chunk":
                    # Hot path — high frequency, do not log payload body.
                    _handle_audio_chunk(payload, sender, koan)
                    return

                if kind == "wake_word_ptt":
                    _enqueue_wake_word_ptt_event(payload, sender, koan)
                    return

                if kind == "phone_mic_confidence_signal":
                    dedup_key = _phone_mic_confidence_dedup_key(sender, payload)
                    if not _remember_phone_mic_confidence_key(dedup_key):
                        print(
                            f"[RELAY_PHONE_MIC] sample from {sender[:12] if sender else '?'} deduped",
                            file=_sys.stderr, flush=True,
                        )
                        return
                    _enqueue_phone_mic_confidence_event(payload, sender, koan)
                    _ingest_relay_cross_device_event(
                        _phone_mic_confidence_to_cross_device_event(payload),
                        sender,
                        koan,
                    )
                    return

                if kind == "voice_activity_signal":
                    dedup_key = _voice_activity_signal_dedup_key(sender, payload)
                    if not _remember_voice_activity_signal_key(dedup_key):
                        print(
                            f"[RELAY_VOICE_ACTIVITY] sample from {sender[:12] if sender else '?'} deduped",
                            file=_sys.stderr, flush=True,
                        )
                        return
                    _ingest_relay_cross_device_event(
                        _voice_activity_signal_to_cross_device_event(payload),
                        sender,
                        koan,
                    )
                    return

                if kind == "exploration_result":
                    dedup_key = _exploration_result_dedup_key(sender, payload)
                    if not _remember_exploration_result_key(dedup_key):
                        print(
                            f"[RELAY_EXPLORATION] result from {sender[:12] if sender else '?'} deduped",
                            file=_sys.stderr, flush=True,
                        )
                        return
                    _ingest_relay_cross_device_event(
                        _exploration_result_to_cross_device_event(payload),
                        sender,
                        koan,
                    )
                    return

                if kind == "replay_result":
                    dedup_key = _replay_result_dedup_key(sender, payload)
                    if not _remember_replay_result_key(dedup_key):
                        print(
                            f"[RELAY_REPLAY] result from {sender[:12] if sender else '?'} deduped",
                            file=_sys.stderr, flush=True,
                        )
                        return
                    _ingest_relay_cross_device_event(
                        _replay_result_to_cross_device_event(payload),
                        sender,
                        koan,
                    )
                    return

                if kind == "ui_tree":
                    dedup_key = _ui_tree_dedup_key(sender, payload)
                    if not _remember_ui_tree_key(dedup_key):
                        print(
                            f"[RELAY_UI_TREE] result from {sender[:12] if sender else '?'} deduped",
                            file=_sys.stderr, flush=True,
                        )
                        return
                    _ingest_relay_cross_device_event(
                        _ui_tree_to_cross_device_event(payload),
                        sender,
                        koan,
                    )
                    return

                if kind == "ui_interactive":
                    dedup_key = _ui_interactive_dedup_key(sender, payload)
                    if not _remember_ui_interactive_key(dedup_key):
                        print(
                            f"[RELAY_UI_INTERACTIVE] result from {sender[:12] if sender else '?'} deduped",
                            file=_sys.stderr, flush=True,
                        )
                        return
                    _ingest_relay_cross_device_event(
                        _ui_interactive_to_cross_device_event(payload),
                        sender,
                        koan,
                    )
                    return

                if kind == "captured_notifications_batch":
                    threading.Thread(
                        target=_process_captured_notifications_batch,
                        args=(payload, sender, koan),
                        daemon=True, name="relay-notifications",
                    ).start()
                    return

                if kind == "contacts_batch":
                    _process_contacts_batch(payload, sender, koan)
                    return

                if action == "activity_report":
                    _process_activity_report(payload, sender, koan)
                    return

                # M5.3: recorded_actions_batch from Satellite InteractionRecorder
                if kind == "recorded_actions_batch":
                    threading.Thread(
                        target=_process_recorded_actions_batch,
                        args=(payload, sender, koan),
                        daemon=True, name="relay-rec-actions",
                    ).start()
                    return

                if kind == "app_registry_snapshot" and koan:
                    threading.Thread(
                        target=_ingest_app_registry_snapshot,
                        args=(payload, sender, sender_name, koan),
                        daemon=True, name="relay-app-registry",
                    ).start()
                    return

                # RG-7: event-driven graph updates from satellite
                if kind in ("screen_changed", "unlock_succeeded",
                            "app_launched", "device_state_changed",
                            "power_button", "auth_attempt",
                            "keyguard_state_changed") and koan:
                    from base_plugins.relay_connect_rg7 import dispatch_graph_event
                    threading.Thread(
                        target=dispatch_graph_event,
                        args=(kind, payload, sender, sender_name, koan),
                        kwargs={"log_warn": _relay_warn},
                        daemon=True, name="relay-rg7-event",
                    ).start()
                    return

                if action == "chat" and payload_text and koan:
                    _relay_log(f"  → маршрутизация чата от {sender_name} в agent")
                    threading.Thread(
                        target=_process_satellite_chat_envelope,
                        args=(payload_text, sender, creds),
                        daemon=True, name="relay-chat-env",
                    ).start()
                    return
            except (json.JSONDecodeError, TypeError) as e:
                _relay_warn(f"  envelope parse error: {e}")

        # Flat text in relay envelope — treat as chat if it looks like user text
        if text_field and sender and koan and not encrypted:
            _relay_log(f"  → flat text chat от {sender_name} в agent")
            threading.Thread(
                target=_process_satellite_chat,
                args=(text_field, sender, creds),
                daemon=True,
                name="relay-chat-flat",
            ).start()
            return

        # Generic relay/channel message → push to feed
        body = text_field or encrypted
        origin = msg.get("metadata", {}).get("channel_origin", "")
        if not sender and msg.get("from"):
            sender = msg["from"].get("device_id", "")[:8]

        if body and koan:
            label = "Relay"
            if origin:
                label = f"Relay/{origin}"
            if sender:
                label = f"{label} от {_satellite_name(sender)}"
            koan.call("feed_push",
                title=label,
                body=body if isinstance(body, str) else str(body),
                source="relay",
                event_type="channel_message",
            )


def _satellite_name(device_id):
    """Get device name by device_id from cache."""
    if device_id and device_id.startswith("web_"):
        return "Web"
    for s in _cached_satellites:
        if s["device_id"] == device_id:
            return s.get("name") or f"Satellite ({device_id[:8]})"
    return f"Satellite ({device_id[:8]})"


def _find_device_knowledge_entry(koan, device_id):
    """Find existing device_knowledge entry by relay device ID."""
    if not koan or not device_id:
        return None
    try:
        result = koan.entity_list(type="device_knowledge", fields=["*"], limit=50)
    except Exception:
        return None
    for item in result.get("items", []):
        data = item.get("data") or {}
        if data.get("device_id") == device_id:
            return item
    return None


def _ingest_app_registry_snapshot(payload, sender, sender_name, koan):
    """Persist an Android installed-app snapshot into device_knowledge."""
    if not koan:
        return

    dedup_key = _app_registry_snapshot_dedup_key(sender, payload)
    if not _remember_app_registry_snapshot_key(dedup_key):
        print(
            f"[RELAY_APP_REGISTRY] snapshot from {sender[:12] if sender else '?'} deduped",
            file=_sys.stderr, flush=True,
        )
        return

    apps = payload.get("apps")
    if not isinstance(apps, list):
        apps = []

    top_apps = []
    for app in apps[:12]:
        if not isinstance(app, dict):
            continue
        label = (app.get("label") or app.get("package") or "").strip()
        if label:
            top_apps.append(label)

    try:
        existing = _find_device_knowledge_entry(koan, sender)
        entry_data = dict((existing or {}).get("data") or {})
        entry_data.update({
            "device_id": sender,
            "device_name": sender_name,
            "device_hint": sender_name,
            "app_registry": {
                "version": payload.get("version", 1),
                "captured_at_ms": payload.get("captured_at_ms", 0),
                "count": payload.get("count", len(apps)),
                "hash": payload.get("hash", ""),
                "apps": apps,
                "top_apps": top_apps,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            "installed_apps": apps,
            "installed_apps_count": payload.get("count", len(apps)),
        })

        if existing:
            entry_id = existing.get("id") or existing.get("entry_id")
            koan.entity_update(type="device_knowledge", id=entry_id, data=entry_data)
        else:
            koan.entity_add(
                type="device_knowledge",
                title=sender_name,
                description=f"Карта устройства: {sender_name}",
                data=entry_data,
            )

        preview = ", ".join(top_apps[:6])
        body = f"Приложений: {payload.get('count', len(apps))}"
        if preview:
            body += f"\nПримеры: {preview}"
        koan.call(
            "feed_push",
            title=f"📱 {sender_name}: каталог приложений обновлён",
            body=body,
            source="relay",
            event_type="device_knowledge_updated",
        )

        _ingest_relay_cross_device_event(
            _app_registry_snapshot_to_cross_device_event(
                payload,
                sender_name=sender_name,
                top_apps=top_apps,
            ),
            sender,
            koan,
        )

        # RG-2: parallel write to Resource Graph (Identity + Topology layers).
        # Не заменяет device_knowledge — материализует те же приложения как
        # nodes/edges в графе для query_resource_topology.
        _rg2_register_app_registry_snapshot(koan, sender, sender_name, apps)
    except Exception as exc:
        _relay_warn(f"app_registry_snapshot ingest failed: {exc}")


def _rg2_register_app_registry_snapshot(koan, sender, sender_name, apps):
    """RG-2: создать device-ноду + application-ноды + edges hosts/installed_on.

    Идемпотент: повторные snapshots просто обновляют last_seen на edges,
    не создавая дубликатов.
    """
    em = getattr(koan, "_entity_manager", None)
    if em is None:
        return
    try:
        from resource_identity import ensure_device_node, ensure_application_node
        from resource_topology_writer import (
            link, EDGE_KIND_HOSTS, EDGE_KIND_INSTALLED_ON,
        )
    except ImportError:
        return  # Граф недоступен — продолжаем без него.
    try:
        device_node_id = ensure_device_node(
            em,
            device_id=sender or "",
            device_hint=sender_name or "",
            device_name=sender_name or "",
        )
        if not device_node_id:
            return
        evidence = {
            "source_event": "app_registry_snapshot",
            "device_id": sender or "",
            "ingested_at": datetime.now(timezone.utc).isoformat(),
        }
        for app in apps:
            if not isinstance(app, dict):
                continue
            package = (app.get("package") or "").strip()
            if not package:
                continue
            label = (app.get("label") or package).strip()
            app_node_id = ensure_application_node(
                em,
                package_or_exe=package,
                device_node_id=device_node_id,
                label=label,
            )
            if not app_node_id:
                continue
            link(em, source_id=device_node_id, target_id=app_node_id,
                 edge_kind=EDGE_KIND_HOSTS, evidence=evidence)
            link(em, source_id=app_node_id, target_id=device_node_id,
                 edge_kind=EDGE_KIND_INSTALLED_ON, evidence=evidence)
    except Exception as exc:
        _relay_warn(f"RG-2 app_registry_snapshot graph write failed: {exc}")


def _get_signal_window_from_koan(koan):
    tools = (
        getattr(koan, "_tools_manager", None)
        or getattr(koan, "tools_manager", None)
        or getattr(koan, "_tm", None)
    )
    if tools is None:
        return None
    return getattr(tools, "signal_window", None)


def _get_or_create_relay_cross_device_fusion(koan):
    if koan is None:
        return None
    signal_window = _get_signal_window_from_koan(koan)
    if signal_window is None:
        return None

    fusion = getattr(koan, "_relay_cross_device_fusion", None)
    cached_signal_window = getattr(koan, "_relay_cross_device_fusion_signal_window", None)
    if fusion is not None and cached_signal_window is signal_window:
        return fusion

    from autonomy.cross_device_fusion import CrossDeviceFusion

    host_device_id = ((_cached_creds or {}).get("device_id") or "host").strip() or "host"
    fusion = CrossDeviceFusion(signal_window=signal_window, host_device_id=host_device_id)
    setattr(koan, "_relay_cross_device_fusion", fusion)
    setattr(koan, "_relay_cross_device_fusion_signal_window", signal_window)
    return fusion


def _send_clock_probe(target_device_id, creds):
    if not target_device_id or not creds:
        return False

    probe_id = f"clk_{int(time.time() * 1000)}"
    t1_host_send = time.time()
    ok = _ws_send({
        "v": 1,
        "id": probe_id,
        "type": "relay",
        "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
        "to": {"user_id": creds["user_id"], "device_id": target_device_id},
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "encrypted_payload": json.dumps({
            "kind": "clock_probe",
            "version": 1,
            "probe_id": probe_id,
            "t1_host_send": t1_host_send,
        }, ensure_ascii=False),
        "metadata": {"requires_ack": False},
    })
    if ok:
        with _pending_clock_lock:
            stale_probe_ids = [
                existing_probe_id
                for existing_probe_id, pending in _pending_clock_probes.items()
                if pending.get("device_id") == target_device_id
            ]
            for existing_probe_id in stale_probe_ids:
                _pending_clock_probes.pop(existing_probe_id, None)
            _pending_clock_probes[probe_id] = {
                "device_id": target_device_id,
                "t1_host_send": t1_host_send,
            }
    return ok


def _probe_satellite_clocks(creds):
    if not _ws_connected.is_set():
        return
    seen = set()
    for device in _cached_devices_full:
        device_id = str(device.get("device_id") or "")
        if not device_id or device_id in seen:
            continue
        if device_id.startswith("web_"):
            continue
        if str(device.get("device_type") or "") != "satellite":
            continue
        if str(device.get("status") or "") != "online":
            continue
        seen.add(device_id)
        _send_clock_probe(device_id, creds)


def _handle_clock_sample(payload, sender_device, koan):
    if koan is None or not sender_device:
        return

    probe_id = str(payload.get("probe_id") or "")
    if not probe_id:
        return

    t1_host_send = payload.get("t1_host_send")
    with _pending_clock_lock:
        pending = _pending_clock_probes.pop(probe_id, None)
    if pending is not None and pending.get("device_id") == sender_device:
        t1_host_send = pending.get("t1_host_send", t1_host_send)

    try:
        t1_host_send = float(t1_host_send)
        t2_remote_recv = float(payload.get("t2_remote_recv"))
        t3_remote_send = float(payload.get("t3_remote_send"))
    except (TypeError, ValueError):
        return

    fusion = _get_or_create_relay_cross_device_fusion(koan)
    if fusion is None:
        return

    offset = fusion.record_clock_sample(
        sender_device,
        t1_host_send=t1_host_send,
        t2_remote_recv=t2_remote_recv,
        t3_remote_send=t3_remote_send,
        t4_host_recv=time.time(),
    )
    _relay_log(f"⏱ CLOCK sample от {_satellite_name(sender_device)}: offset={offset:.3f}s")


def _handle_audio_chunk(payload, sender_device, koan):
    """Route a meeting audio chunk into the active MeetingTranscriptionPipeline.

    Envelope payload shape (from satellite ContinuousAudioCaptureService):
        {
            "kind": "audio_chunk",
            "meeting_id": "meet_...",
            "seq": 42,
            "sample_rate": 16000,
            "pcm_b64": "<base64 16-bit PCM mono>",
            "ts": "2026-04-27T12:00:00Z"
        }
    """
    meeting_id = str(payload.get("meeting_id") or "").strip()
    if not meeting_id:
        return
    pcm_b64 = payload.get("pcm_b64") or payload.get("data") or ""
    if not pcm_b64:
        return
    try:
        import base64
        pcm = base64.b64decode(pcm_b64, validate=False)
    except Exception:
        return
    try:
        seq = int(payload.get("seq") or -1)
    except (TypeError, ValueError):
        seq = -1
    ts = str(payload.get("ts") or "")

    try:
        # Local import keeps relay_connect importable even without audio pkg
        # (e.g. during partial loading or tests).
        from audio.meeting_pipeline import get_registry  # type: ignore
    except Exception:
        try:
            from mind.audio.meeting_pipeline import get_registry  # type: ignore
        except Exception:
            return

    data_root = "data"
    if koan is not None and hasattr(koan, "data_root"):
        try:
            dr = getattr(koan, "data_root", None)
            if isinstance(dr, str) and dr:
                data_root = dr
        except Exception:
            pass

    reg = get_registry(data_root)
    # Auto-register pipeline if a chunk arrives before meeting_recorder.start
    # has registered locally (e.g. crash recovery / out-of-band testing).
    if reg.get(meeting_id) is None:
        try:
            sr = int(payload.get("sample_rate") or 16000)
        except (TypeError, ValueError):
            sr = 16000
        reg.start(meeting_id, sender_device or "", sample_rate=sr)
    reg.feed_chunk(meeting_id, pcm, seq=seq, ts=ts)


def _correct_relay_ts_with_recorded_offset(raw_ts, sender_device, koan):
    ts_value = _coerce_remote_action_ts_sec(raw_ts)
    if ts_value is None:
        return None
    if not sender_device or koan is None:
        return ts_value

    fusion = _get_or_create_relay_cross_device_fusion(koan)
    if fusion is None:
        return ts_value

    try:
        offset = float(fusion.get_offset_sec(str(sender_device)))
    except Exception:
        return ts_value
    return ts_value - offset


def _enqueue_wake_word_ptt_event(payload, sender_device, koan=None):
    if not sender_device:
        return
    event_name = str(payload.get("event") or payload.get("action") or "pressed").strip().lower()
    if event_name not in {"pressed", "press", "start", "ptt_pressed"}:
        return
    ts_value = _correct_relay_ts_with_recorded_offset(payload.get("ts"), sender_device, koan)
    if ts_value is None:
        ts_value = time.time()
    event = {
        "ts": ts_value,
        "device_id": str(sender_device),
        "channel_id": str(payload.get("channel_id") or ""),
        "origin": "relay_wake_word_ptt",
    }
    with _wake_word_ptt_lock:
        _wake_word_ptt_events.append(event)
        while len(_wake_word_ptt_events) > 256:
            _wake_word_ptt_events.popleft()


def has_pending_relay_wake_word_ptt_event():
    with _wake_word_ptt_lock:
        return bool(_wake_word_ptt_events)


def pop_relay_wake_word_ptt_event():
    with _wake_word_ptt_lock:
        if not _wake_word_ptt_events:
            return None
        return dict(_wake_word_ptt_events.popleft())


def _enqueue_phone_mic_confidence_event(payload, sender_device, koan=None):
    if not sender_device or not isinstance(payload, dict):
        return
    raw_confidence = payload.get("confidence")
    try:
        confidence = float(raw_confidence)
    except (TypeError, ValueError):
        return
    if confidence <= 0.0:
        return
    ts_value = _correct_relay_ts_with_recorded_offset(payload.get("ts"), sender_device, koan)
    if ts_value is None:
        ts_value = time.time()
    event = {
        "ts": ts_value,
        "device_id": str(sender_device),
        "channel_id": str(payload.get("channel_id") or ""),
        "confidence": confidence,
        "raw_amplitude": payload.get("raw_amplitude"),
        "origin": "relay_phone_mic_confidence",
    }
    # Burst-level metadata (phase 13): expose VAD / voiced / speech ratios
    # and burst identifiers to wake-router fallback consumers so they can
    # reason about why a sample crossed the gate, not only its confidence.
    for float_field in (
        "rms_amplitude",
        "vad_score",
        "voiced_frame_ratio",
        "speech_frame_ratio",
        "active_sample_ratio",
        "active_frame_ratio",
        "fill_ratio",
    ):
        value = payload.get(float_field)
        if isinstance(value, (int, float)):
            event[float_field] = value
    for int_field in ("burst_id", "frame_count"):
        value = payload.get(int_field)
        if isinstance(value, (int, float)):
            event[int_field] = int(value)
    with _phone_mic_confidence_lock:
        _phone_mic_confidence_events.append(event)
        while len(_phone_mic_confidence_events) > 256:
            _phone_mic_confidence_events.popleft()


def has_pending_relay_phone_mic_confidence_event():
    with _phone_mic_confidence_lock:
        return bool(_phone_mic_confidence_events)


def pop_relay_phone_mic_confidence_event():
    with _phone_mic_confidence_lock:
        if not _phone_mic_confidence_events:
            return None
        return dict(_phone_mic_confidence_events.popleft())


def _phone_mic_confidence_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    ts_value = _coerce_remote_action_ts_sec(payload.get("ts"))
    channel_id = str(payload.get("channel_id") or "").strip()
    raw_confidence = payload.get("confidence")
    try:
        confidence = float(raw_confidence)
    except (TypeError, ValueError):
        return None
    raw_amplitude = payload.get("raw_amplitude")
    if isinstance(raw_amplitude, (int, float)):
        raw_amplitude_value = float(raw_amplitude)
    else:
        raw_amplitude_value = None

    if ts_value is not None:
        return (str(sender_device), ts_value, channel_id, confidence, raw_amplitude_value)

    return (str(sender_device), channel_id, confidence, raw_amplitude_value)


def _remember_phone_mic_confidence_key(key):
    if key is None:
        return True
    with _phone_mic_confidence_seen_lock:
        if key in _phone_mic_confidence_seen:
            return False
        _phone_mic_confidence_seen.add(key)
        _phone_mic_confidence_seen_keys.append(key)
        while len(_phone_mic_confidence_seen_keys) > 1024:
            expired = _phone_mic_confidence_seen_keys.popleft()
            _phone_mic_confidence_seen.discard(expired)
    return True


def _captured_notification_dedup_key(sender_device, raw_row):
    if not sender_device or not isinstance(raw_row, dict):
        return None
    local_id = raw_row.get("local_id")
    if local_id is not None:
        return (str(sender_device), str(local_id))
    ts_value = _coerce_remote_action_ts_sec(raw_row.get("ts"))
    if ts_value is None:
        return None
    return (
        str(sender_device),
        ts_value,
        str(raw_row.get("app_package") or ""),
        str(raw_row.get("title") or ""),
        str(raw_row.get("text") or ""),
    )


def _remember_captured_notification_key(key):
    if key is None:
        return True
    with _captured_notification_lock:
        if key in _captured_notification_seen:
            return False
        _captured_notification_seen.add(key)
        _captured_notification_keys.append(key)
        while len(_captured_notification_keys) > 4096:
            expired = _captured_notification_keys.popleft()
            _captured_notification_seen.discard(expired)
    return True


def _contacts_batch_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    batch_hash = str(payload.get("batch_hash") or "").strip()
    if batch_hash:
        return (str(sender_device), batch_hash)
    count = payload.get("count")
    contacts = payload.get("contacts")
    contacts_count = len(contacts) if isinstance(contacts, list) else count
    return (str(sender_device), int(contacts_count or 0), int(payload.get("version") or 0))


def _remember_contacts_batch_key(key):
    if key is None:
        return True
    with _contacts_batch_lock:
        if key in _contacts_batch_seen:
            return False
        _contacts_batch_seen.add(key)
        _contacts_batch_keys.append(key)
        while len(_contacts_batch_keys) > 1024:
            expired = _contacts_batch_keys.popleft()
            _contacts_batch_seen.discard(expired)
    return True


def _activity_report_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    timestamp = str(payload.get("timestamp") or "").strip()
    if timestamp:
        return (str(sender_device), timestamp)
    uptime = payload.get("uptime_seconds")
    network = payload.get("network")
    network_type = network.get("type") if isinstance(network, dict) else ""
    return (str(sender_device), int(uptime or 0), str(network_type or ""))


def _remember_activity_report_key(key):
    if key is None:
        return True
    with _activity_report_lock:
        if key in _activity_report_seen:
            return False
        _activity_report_seen.add(key)
        _activity_report_keys.append(key)
        while len(_activity_report_keys) > 1024:
            expired = _activity_report_keys.popleft()
            _activity_report_seen.discard(expired)
    return True


def _voice_activity_signal_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    state = str(payload.get("state") or "").strip()
    channel_id = str(payload.get("channel_id") or "").strip()
    ts_value = _coerce_remote_action_ts_sec(payload.get("ts"))
    if ts_value is not None:
        return (str(sender_device), ts_value, state, channel_id)
    return (str(sender_device), state, channel_id)


def _remember_voice_activity_signal_key(key):
    if key is None:
        return True
    with _voice_activity_signal_lock:
        if key in _voice_activity_signal_seen:
            return False
        _voice_activity_signal_seen.add(key)
        _voice_activity_signal_keys.append(key)
        while len(_voice_activity_signal_keys) > 1024:
            expired = _voice_activity_signal_keys.popleft()
            _voice_activity_signal_seen.discard(expired)
    return True


def _exploration_result_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    detailed_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
    package = str(detailed_payload.get("package") or payload.get("package") or "").strip()
    finished_at_ms = detailed_payload.get("finished_at_ms")
    started_at_ms = detailed_payload.get("started_at_ms")
    if finished_at_ms is not None or started_at_ms is not None:
        return (
            str(sender_device),
            int(finished_at_ms or 0),
            int(started_at_ms or 0),
            package,
            int(detailed_payload.get("screen_count") or payload.get("screen_count") or 0),
            str(detailed_payload.get("terminated") or payload.get("terminated") or "").strip(),
        )

    screens = detailed_payload.get("screens") if isinstance(detailed_payload.get("screens"), list) else []
    screen_ids = []
    for item in screens:
        if not isinstance(item, dict):
            continue
        screen_id = str(item.get("screen_id") or "").strip()
        if not screen_id:
            continue
        screen_ids.append(screen_id)
        if len(screen_ids) >= 5:
            break
    return (
        str(sender_device),
        package,
        int(detailed_payload.get("screen_count") or payload.get("screen_count") or len(screens) or 0),
        str(detailed_payload.get("terminated") or payload.get("terminated") or "").strip(),
        tuple(screen_ids),
    )


def _remember_exploration_result_key(key):
    if key is None:
        return True
    with _exploration_result_lock:
        if key in _exploration_result_seen:
            return False
        _exploration_result_seen.add(key)
        _exploration_result_keys.append(key)
        while len(_exploration_result_keys) > 1024:
            expired = _exploration_result_keys.popleft()
            _exploration_result_seen.discard(expired)
    return True


def _replay_result_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    abort_reason = str(payload.get("abort_reason") or "").strip()
    aborted_at = payload.get("aborted_at")
    if aborted_at is not None or abort_reason:
        return (
            str(sender_device),
            int(payload.get("steps_total") or 0),
            int(payload.get("steps_executed") or 0),
            int(aborted_at or 0),
            abort_reason,
        )

    raw_results = payload.get("results") if isinstance(payload.get("results"), list) else []
    compact_results = []
    for item in raw_results[:5]:
        if not isinstance(item, dict):
            continue
        compact_results.append(
            (
                int(item.get("index") or 0),
                str(item.get("action") or "").strip(),
                bool(item.get("ok")),
                str(item.get("note") or "").strip(),
            )
        )
    return (
        str(sender_device),
        int(payload.get("steps_total") or len(raw_results) or 0),
        int(payload.get("steps_executed") or 0),
        tuple(compact_results),
    )


def _remember_replay_result_key(key):
    if key is None:
        return True
    with _replay_result_lock:
        if key in _replay_result_seen:
            return False
        _replay_result_seen.add(key)
        _replay_result_keys.append(key)
        while len(_replay_result_keys) > 1024:
            expired = _replay_result_keys.popleft()
            _replay_result_seen.discard(expired)
    return True


def _ui_tree_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    tree_text = str(payload.get("tree") or "")
    return (
        str(sender_device),
        str(payload.get("package") or "").strip(),
        int(payload.get("node_count") or 0),
        bool(payload.get("truncated")),
        hashlib.sha256(tree_text.encode("utf-8", errors="ignore")).hexdigest()[:16],
    )


def _remember_ui_tree_key(key):
    if key is None:
        return True
    with _ui_tree_lock:
        if key in _ui_tree_seen:
            return False
        _ui_tree_seen.add(key)
        _ui_tree_keys.append(key)
        while len(_ui_tree_keys) > 1024:
            expired = _ui_tree_keys.popleft()
            _ui_tree_seen.discard(expired)
    return True


def _ui_interactive_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    raw_elements = payload.get("elements") if isinstance(payload.get("elements"), list) else []
    compact_elements = []
    for item in raw_elements[:8]:
        if not isinstance(item, dict):
            continue
        compact_elements.append(
            (
                str(item.get("text") or "").strip(),
                str(item.get("resource_id") or "").strip(),
                str(item.get("content_description") or "").strip(),
            )
        )
    return (
        str(sender_device),
        str(payload.get("package") or "").strip(),
        int(payload.get("count") or len(raw_elements) or 0),
        tuple(compact_elements),
    )


def _remember_ui_interactive_key(key):
    if key is None:
        return True
    with _ui_interactive_lock:
        if key in _ui_interactive_seen:
            return False
        _ui_interactive_seen.add(key)
        _ui_interactive_keys.append(key)
        while len(_ui_interactive_keys) > 1024:
            expired = _ui_interactive_keys.popleft()
            _ui_interactive_seen.discard(expired)
    return True


def _app_registry_snapshot_dedup_key(sender_device, payload):
    if not sender_device or not isinstance(payload, dict):
        return None
    snapshot_hash = str(payload.get("hash") or "").strip()
    if snapshot_hash:
        return (str(sender_device), snapshot_hash)
    return (
        str(sender_device),
        int(payload.get("captured_at_ms") or 0),
        int(payload.get("count") or 0),
    )


def _remember_app_registry_snapshot_key(key):
    if key is None:
        return True
    with _app_registry_snapshot_lock:
        if key in _app_registry_snapshot_seen:
            return False
        _app_registry_snapshot_seen.add(key)
        _app_registry_snapshot_keys.append(key)
        while len(_app_registry_snapshot_keys) > 1024:
            expired = _app_registry_snapshot_keys.popleft()
            _app_registry_snapshot_seen.discard(expired)
    return True


def _command_result_dedup_key(sender_device, msg, *, command, reply_to):
    if not sender_device or not isinstance(msg, dict):
        return None

    message_id = str(msg.get("id") or "").strip()
    if message_id:
        return (str(sender_device), message_id)

    command_id = str(reply_to or msg.get("command_id") or "").strip()
    command_name = str(command or msg.get("command") or "").strip()
    success = msg.get("success")
    if command_id or command_name:
        return (str(sender_device), command_id, command_name, success)

    error_text = str(msg.get("error") or "").strip()
    return (str(sender_device), command_name, success, error_text)


def _remember_command_result_key(key):
    if key is None:
        return True
    with _command_result_lock:
        if key in _command_result_seen:
            return False
        _command_result_seen.add(key)
        _command_result_keys.append(key)
        while len(_command_result_keys) > 1024:
            expired = _command_result_keys.popleft()
            _command_result_seen.discard(expired)
    return True


def _screenshot_result_dedup_key(sender_device, msg):
    if not sender_device or not isinstance(msg, dict):
        return None

    message_id = str(msg.get("id") or "").strip()
    if message_id:
        return (str(sender_device), message_id)

    reply_to = str(
        msg.get("command_id")
        or msg.get("metadata", {}).get("in_reply_to", "")
        or msg.get("metadata", {}).get("correlation_id", "")
        or ""
    ).strip()
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
    width = int(data.get("width") or 0)
    height = int(data.get("height") or 0)
    image = str(data.get("image_base64") or "")
    image_fingerprint = (len(image), image[:32]) if image else (0, "")
    if reply_to or width or height or image_fingerprint[0]:
        return (str(sender_device), reply_to, width, height, image_fingerprint)
    return None


def _remember_screenshot_result_key(key):
    if key is None:
        return True
    with _screenshot_result_lock:
        if key in _screenshot_result_seen:
            return False
        _screenshot_result_seen.add(key)
        _screenshot_result_keys.append(key)
        while len(_screenshot_result_keys) > 1024:
            expired = _screenshot_result_keys.popleft()
            _screenshot_result_seen.discard(expired)
    return True


def _coerce_remote_action_ts_sec(raw_ts, *, iso_ts: str = ""):
    if isinstance(raw_ts, (int, float)):
        value = float(raw_ts)
        if value > 10_000_000_000:
            value /= 1000.0
        return value
    if isinstance(raw_ts, str):
        text = raw_ts.strip()
        if text:
            if text.isdigit():
                value = float(text)
                if value > 10_000_000_000:
                    value /= 1000.0
                return value
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
            except Exception:
                pass
    if iso_ts:
        try:
            return datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp()
        except Exception:
            return None
    return None


def _recorded_action_to_cross_device_event(action, raw_row):
    if action is None or not action.is_valid():
        return None

    ts_local = _coerce_remote_action_ts_sec(
        raw_row.get("ts") if isinstance(raw_row, dict) else None,
        iso_ts=action.timestamp,
    )
    if ts_local is None:
        return None

    text_value = action.value or action.element_text or ""
    payload = {
        "event_type": "recorded_action",
        "modality": "relay",
        "source": "satellite_accessibility",
        "action_type": action.action_type,
        "app_package": action.app_package,
        "activity_name": action.activity_name,
        "element_type": action.element_type,
        "element_resource_id": action.element_resource_id,
        "sequence_index": action.sequence_index,
        "has_text": bool(text_value),
    }
    if text_value:
        payload["text_length"] = len(text_value)

    provenance = {
        "relay_kind": "recorded_actions_batch",
    }
    if isinstance(raw_row, dict):
        local_id = raw_row.get("local_id")
        if local_id is not None:
            provenance["local_id"] = local_id
        app_label = raw_row.get("app_label")
        if app_label:
            provenance["app_label"] = str(app_label)

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": payload,
        "provenance": provenance,
    }


def _captured_notification_to_cross_device_event(raw_row):
    if not isinstance(raw_row, dict):
        return None

    ts_local = _coerce_remote_action_ts_sec(raw_row.get("ts"))
    if ts_local is None:
        return None

    title = str(raw_row.get("title") or "")
    text = str(raw_row.get("text") or "")

    payload = {
        "event_type": "captured_notification",
        "modality": "relay",
        "source": "satellite_notifications",
        "app_package": str(raw_row.get("app_package") or ""),
        "app_label": str(raw_row.get("app_label") or ""),
        "category": str(raw_row.get("category") or ""),
        "has_title": bool(title),
        "has_text": bool(text),
    }
    if title:
        payload["title_length"] = len(title)
    if text:
        payload["text_length"] = len(text)

    provenance = {
        "relay_kind": "captured_notifications_batch",
    }
    local_id = raw_row.get("local_id")
    if local_id is not None:
        provenance["local_id"] = local_id

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": payload,
        "provenance": provenance,
    }


def _contacts_batch_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    batch_hash = str(payload.get("batch_hash") or "").strip()
    contacts = payload.get("contacts")
    if isinstance(contacts, list):
        count_value = len(contacts)
    else:
        try:
            count_value = int(payload.get("count") or 0)
        except Exception:
            count_value = 0

    ts_local = time.time()

    event_payload = {
        "event_type": "contacts_batch",
        "modality": "relay",
        "source": "satellite_contacts",
        "contacts_count": count_value,
    }
    if batch_hash:
        event_payload["batch_hash"] = batch_hash

    provenance = {
        "relay_kind": "contacts_batch",
        "version": int(payload.get("version") or 0),
    }
    if batch_hash:
        provenance["batch_hash"] = batch_hash

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": event_payload,
        "provenance": provenance,
    }


def _activity_report_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    ts_local = _coerce_remote_action_ts_sec(payload.get("timestamp"), iso_ts=str(payload.get("timestamp") or ""))
    if ts_local is None:
        ts_local = time.time()

    battery = payload.get("battery") if isinstance(payload.get("battery"), dict) else {}
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    network = payload.get("network") if isinstance(payload.get("network"), dict) else {}
    top_apps = usage.get("top_apps") if isinstance(usage.get("top_apps"), list) else []

    event_payload = {
        "event_type": "activity_report",
        "modality": "relay",
        "source": "satellite_activity_monitor",
        "battery_percent": battery.get("percent"),
        "charging": bool(battery.get("charging")) if "charging" in battery else False,
        "network_type": str(network.get("type") or ""),
        "network_connected": bool(network.get("connected")) if "connected" in network else False,
        "uptime_seconds": payload.get("uptime_seconds"),
        "usage_top_apps_count": len(top_apps),
    }
    if usage.get("interval_minutes") is not None:
        event_payload["usage_interval_minutes"] = usage.get("interval_minutes")
    if usage.get("error"):
        event_payload["usage_error"] = str(usage.get("error"))

    provenance = {
        "relay_kind": "activity_report",
    }
    timestamp = payload.get("timestamp")
    if timestamp:
        provenance["timestamp"] = str(timestamp)

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": event_payload,
        "provenance": provenance,
    }


def _voice_activity_signal_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    state = str(payload.get("state") or "").strip()
    if not state:
        return None

    ts_local = _coerce_remote_action_ts_sec(payload.get("ts"))
    if ts_local is None:
        ts_local = time.time()

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": {
            "event_type": "voice_activity_signal",
            "modality": "microphone",
            "source": "satellite_voice_ptt",
            "state": state,
            "channel_id": str(payload.get("channel_id") or ""),
        },
        "provenance": {
            "relay_kind": "voice_activity_signal",
        },
    }


def _phone_mic_confidence_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    raw_confidence = payload.get("confidence")
    try:
        confidence = float(raw_confidence)
    except (TypeError, ValueError):
        return None
    if confidence <= 0.0:
        return None

    ts_local = _coerce_remote_action_ts_sec(payload.get("ts"))
    if ts_local is None:
        ts_local = time.time()

    event_payload = {
        "event_type": "phone_mic_confidence_signal",
        "modality": "microphone",
        "source": "satellite_phone_mic_confidence",
        "confidence": confidence,
        "channel_id": str(payload.get("channel_id") or ""),
    }
    raw_amplitude = payload.get("raw_amplitude")
    if isinstance(raw_amplitude, (int, float)):
        event_payload["raw_amplitude"] = raw_amplitude

    # Burst-level metadata (phase 13): forward VAD / voiced / speech ratios
    # and burst identifiers when the satellite emits them, so downstream
    # autonomy / wake routing can see why a sample crossed the gate.
    for float_field in (
        "rms_amplitude",
        "vad_score",
        "voiced_frame_ratio",
        "speech_frame_ratio",
        "active_sample_ratio",
        "active_frame_ratio",
        "fill_ratio",
    ):
        value = payload.get(float_field)
        if isinstance(value, (int, float)):
            event_payload[float_field] = value
    for int_field in ("burst_id", "frame_count"):
        value = payload.get(int_field)
        if isinstance(value, (int, float)):
            event_payload[int_field] = int(value)

    provenance = {
        "relay_kind": "phone_mic_confidence_signal",
    }
    burst_id = payload.get("burst_id")
    if isinstance(burst_id, (int, float)):
        provenance["burst_id"] = int(burst_id)

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": event_payload,
        "provenance": provenance,
    }


def _exploration_result_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    detailed_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload

    ts_local = _coerce_remote_action_ts_sec(detailed_payload.get("finished_at_ms"))
    if ts_local is None:
        ts_local = _coerce_remote_action_ts_sec(detailed_payload.get("started_at_ms"))
    if ts_local is None:
        ts_local = time.time()

    screens = detailed_payload.get("screens") if isinstance(detailed_payload.get("screens"), list) else []
    top_screen_ids = []
    for item in screens:
        if not isinstance(item, dict):
            continue
        screen_id = str(item.get("screen_id") or "").strip()
        if not screen_id or screen_id in top_screen_ids:
            continue
        top_screen_ids.append(screen_id)
        if len(top_screen_ids) >= 5:
            break

    event_payload = {
        "event_type": "exploration_result",
        "modality": "relay",
        "source": "satellite_ui_explorer",
        "package": str(detailed_payload.get("package") or payload.get("package") or ""),
        "screen_count": int(detailed_payload.get("screen_count") or payload.get("screen_count") or len(screens) or 0),
        "terminated": str(detailed_payload.get("terminated") or payload.get("terminated") or ""),
        "top_screen_ids": top_screen_ids,
    }

    provenance = {
        "relay_kind": "exploration_result",
        "version": int(detailed_payload.get("version") or payload.get("version") or 0),
    }

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": event_payload,
        "provenance": provenance,
    }


def _replay_result_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    ts_local = time.time()
    raw_results = payload.get("results") if isinstance(payload.get("results"), list) else []
    failed_steps = 0
    for item in raw_results:
        if isinstance(item, dict) and item.get("ok") is False:
            failed_steps += 1

    event_payload = {
        "event_type": "replay_result",
        "modality": "relay",
        "source": "satellite_action_replay",
        "steps_total": int(payload.get("steps_total") or len(raw_results) or 0),
        "steps_executed": int(payload.get("steps_executed") or 0),
        "failed_steps": failed_steps,
        "aborted": payload.get("aborted_at") is not None,
    }
    abort_reason = str(payload.get("abort_reason") or "").strip()
    if abort_reason:
        event_payload["abort_reason"] = abort_reason

    provenance = {
        "relay_kind": "replay_result",
    }
    aborted_at = payload.get("aborted_at")
    if aborted_at is not None:
        provenance["aborted_at"] = aborted_at

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": event_payload,
        "provenance": provenance,
    }


def _ui_tree_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    tree_text = str(payload.get("tree") or "")
    return {
        "kind": "external_signal",
        "ts_local": time.time(),
        "payload": {
            "event_type": "ui_tree",
            "modality": "relay",
            "source": "satellite_ui_inspector",
            "package": str(payload.get("package") or ""),
            "node_count": int(payload.get("node_count") or 0),
            "truncated": bool(payload.get("truncated")),
            "has_tree": bool(tree_text.strip()),
        },
        "provenance": {
            "relay_kind": "ui_tree",
        },
    }


def _ui_interactive_to_cross_device_event(payload):
    if not isinstance(payload, dict):
        return None

    raw_elements = payload.get("elements") if isinstance(payload.get("elements"), list) else []
    top_labels = []
    for item in raw_elements:
        if not isinstance(item, dict):
            continue
        label = str(item.get("text") or item.get("resource_id") or item.get("content_description") or "").strip()
        if not label or label in top_labels:
            continue
        top_labels.append(label)
        if len(top_labels) >= 5:
            break

    return {
        "kind": "external_signal",
        "ts_local": time.time(),
        "payload": {
            "event_type": "ui_interactive",
            "modality": "relay",
            "source": "satellite_ui_inspector",
            "package": str(payload.get("package") or ""),
            "elements_count": int(payload.get("count") or len(raw_elements) or 0),
            "top_labels": top_labels,
        },
        "provenance": {
            "relay_kind": "ui_interactive",
        },
    }


def _app_registry_snapshot_to_cross_device_event(payload, sender_name, top_apps):
    if not isinstance(payload, dict):
        return None

    ts_local = _coerce_remote_action_ts_sec(payload.get("captured_at_ms"))
    if ts_local is None:
        ts_local = time.time()

    apps_count = payload.get("count")
    try:
        apps_count = int(apps_count)
    except Exception:
        apps = payload.get("apps")
        apps_count = len(apps) if isinstance(apps, list) else 0

    event_payload = {
        "event_type": "app_registry_snapshot",
        "modality": "relay",
        "source": "satellite_app_registry",
        "device_name": str(sender_name or ""),
        "installed_apps_count": apps_count,
    }
    if top_apps:
        event_payload["top_apps"] = list(top_apps[:6])

    provenance = {
        "relay_kind": "app_registry_snapshot",
    }
    batch_hash = payload.get("hash")
    if batch_hash:
        provenance["hash"] = str(batch_hash)

    return {
        "kind": "external_signal",
        "ts_local": ts_local,
        "payload": event_payload,
        "provenance": provenance,
    }


def _command_result_to_cross_device_event(msg, command, success, error, result, data):
    if not isinstance(msg, dict):
        return None

    command_name = str(command or "").strip()
    if not command_name or command_name == "screenshot":
        return None

    summary = result if result is not None else data
    event_payload = {
        "event_type": "command_result",
        "modality": "relay",
        "source": "satellite_command_result",
        "command": command_name,
        "success": bool(success),
        "has_error": bool(str(error or "").strip()),
    }

    if isinstance(summary, dict):
        event_payload["result_type"] = "dict"
        result_keys = sorted(
            str(key)
            for key in summary.keys()
            if str(key) != "image_base64"
        )
        if result_keys:
            event_payload["result_keys"] = result_keys[:8]
        if "image_base64" in summary:
            event_payload["has_image"] = True
    elif isinstance(summary, list):
        event_payload["result_type"] = "list"
        event_payload["result_count"] = len(summary)
    elif isinstance(summary, str):
        event_payload["result_type"] = "str"
        if summary.strip():
            event_payload["result_length"] = len(summary)
    elif summary is not None:
        event_payload["result_type"] = type(summary).__name__

    provenance = {
        "relay_kind": str(msg.get("type") or "command_result"),
    }
    message_id = str(msg.get("id") or "").strip()
    if message_id:
        provenance["message_id"] = message_id
    command_id = str(
        msg.get("command_id")
        or msg.get("metadata", {}).get("in_reply_to", "")
        or msg.get("metadata", {}).get("correlation_id", "")
        or ""
    ).strip()
    if command_id:
        provenance["command_id"] = command_id

    return {
        "kind": "external_signal",
        "ts_local": time.time(),
        "payload": event_payload,
        "provenance": provenance,
    }


def _screenshot_result_to_cross_device_event(msg):
    if not isinstance(msg, dict):
        return None

    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}

    event_payload = {
        "event_type": "screenshot_captured",
        "modality": "vision",
        "source": "satellite_screenshot",
        "has_image": bool(data.get("image_base64")),
    }

    width = data.get("width")
    if isinstance(width, (int, float)) and int(width) > 0:
        event_payload["width"] = int(width)
    height = data.get("height")
    if isinstance(height, (int, float)) and int(height) > 0:
        event_payload["height"] = int(height)

    image = data.get("image_base64")
    if isinstance(image, str) and image:
        event_payload["image_size"] = len(image)

    provenance = {
        "relay_kind": "screenshot_result",
    }
    message_id = str(msg.get("id") or "").strip()
    if message_id:
        provenance["message_id"] = message_id
    command_id = str(
        msg.get("command_id")
        or msg.get("metadata", {}).get("in_reply_to", "")
        or msg.get("metadata", {}).get("correlation_id", "")
        or ""
    ).strip()
    if command_id:
        provenance["command_id"] = command_id

    return {
        "kind": "external_signal",
        "ts_local": time.time(),
        "payload": event_payload,
        "provenance": provenance,
    }


def _ingest_relay_cross_device_event(event_payload, sender_device, koan):
    if koan is None or not sender_device or event_payload is None:
        return None
    fusion = _get_or_create_relay_cross_device_fusion(koan)
    if fusion is None:
        return None
    try:
        return fusion.ingest_remote_events(sender_device, [event_payload])
    except Exception as exc:
        _relay_warn(f"relay cross-device event ingest failed: {exc}")
        return None


def _process_captured_notifications_batch(payload, sender_device, koan):
    notifications = payload.get("notifications")
    if not isinstance(notifications, list) or not sender_device or koan is None:
        return

    mirrored_events = []
    deduped = 0
    invalid = 0

    for raw_row in notifications:
        event = _captured_notification_to_cross_device_event(raw_row)
        if event is None:
            invalid += 1
            continue
        dedup_key = _captured_notification_dedup_key(sender_device, raw_row)
        if not _remember_captured_notification_key(dedup_key):
            deduped += 1
            continue
        mirrored_events.append(event)

    if mirrored_events:
        ingest = _ingest_relay_cross_device_event(
            mirrored_events[0],
            sender_device,
            None,
        )
        # _ingest_relay_cross_device_event ingests one event only; notification batches
        # use the shared fusion path directly to preserve ordering within the batch.
        if ingest is None:
            fusion = _get_or_create_relay_cross_device_fusion(koan)
            if fusion is not None:
                try:
                    ingest = fusion.ingest_remote_events(sender_device, mirrored_events)
                except Exception as exc:
                    _relay_warn(f"captured_notifications signal ingest failed: {exc}")
                    ingest = None
        if ingest is not None:
            print(
                f"[RELAY_NOTIF] signal_window mirror from {sender_device[:12] if sender_device else '?'}: "
                f"written={ingest.written} rejected={ingest.rejected}",
                file=_sys.stderr, flush=True,
            )

    print(
        f"[RELAY_NOTIF] batch from {sender_device[:12] if sender_device else '?'}: "
        f"count={len(notifications)} mirrored={len(mirrored_events)} deduped={deduped} invalid={invalid}",
        file=_sys.stderr, flush=True,
    )


def _process_contacts_batch(payload, sender_device, koan):
    if koan is None or not sender_device or not isinstance(payload, dict):
        return

    dedup_key = _contacts_batch_dedup_key(sender_device, payload)
    if not _remember_contacts_batch_key(dedup_key):
        print(
            f"[RELAY_CONTACTS] batch from {sender_device[:12] if sender_device else '?'} deduped",
            file=_sys.stderr, flush=True,
        )
        return

    event = _contacts_batch_to_cross_device_event(payload)
    if event is None:
        print(
            f"[RELAY_CONTACTS] invalid batch from {sender_device[:12] if sender_device else '?'}",
            file=_sys.stderr, flush=True,
        )
        return

    ingest = _ingest_relay_cross_device_event(event, sender_device, koan)
    if ingest is not None:
        print(
            f"[RELAY_CONTACTS] signal_window mirror from {sender_device[:12] if sender_device else '?'}: "
            f"written={ingest.written} rejected={ingest.rejected}",
            file=_sys.stderr, flush=True,
        )
    _ingest_contacts_identifiers(payload, sender_device, koan)


def _ingest_contacts_identifiers(payload, sender_device, koan):
    tools = (
        getattr(koan, "_tools_manager", None)
        or getattr(koan, "tools_manager", None)
        or getattr(koan, "tools", None)
    )
    entity_manager = getattr(koan, "_entity_manager", None) or getattr(tools, "entity_manager", None)
    pii_store = getattr(koan, "pii_store", None) or getattr(tools, "pii_store", None)
    device_key = str(getattr(koan, "device_hmac_key", "") or getattr(tools, "device_hmac_key", "") or "")
    try:
        from satellite_contacts_bridge import ingest_contacts_payload

        result = ingest_contacts_payload(
            payload,
            sender_device_id=str(sender_device or "satellite"),
            entity_manager=entity_manager,
            pii_store=pii_store,
            device_key=device_key,
            identity_bus=getattr(koan, "identity_bus", None) or getattr(tools, "identity_bus", None),
        )
    except Exception as exc:
        print(f"[RELAY_CONTACTS] identifier_sighting import failed: {exc}", file=_sys.stderr, flush=True)
        return
    print(
        f"[RELAY_CONTACTS] identifier_sightings preview={result.get('identifier_sightings_preview', 0)} "
        f"imported={result.get('imported_sightings', 0)} skipped={result.get('skipped_existing', 0)} "
        f"invalid={result.get('invalid', 0)}",
        file=_sys.stderr, flush=True,
    )


def _process_activity_report(payload, sender_device, koan):
    if koan is None or not sender_device or not isinstance(payload, dict):
        return

    dedup_key = _activity_report_dedup_key(sender_device, payload)
    if not _remember_activity_report_key(dedup_key):
        print(
            f"[RELAY_ACTIVITY] report from {sender_device[:12] if sender_device else '?'} deduped",
            file=_sys.stderr, flush=True,
        )
        return

    event = _activity_report_to_cross_device_event(payload)
    if event is None:
        print(
            f"[RELAY_ACTIVITY] invalid report from {sender_device[:12] if sender_device else '?'}",
            file=_sys.stderr, flush=True,
        )
        return

    ingest = _ingest_relay_cross_device_event(event, sender_device, koan)
    if ingest is not None:
        print(
            f"[RELAY_ACTIVITY] signal_window mirror from {sender_device[:12] if sender_device else '?'}: "
            f"written={ingest.written} rejected={ingest.rejected}",
            file=_sys.stderr, flush=True,
        )


# ── M5.3: recorded_actions_batch ingestion ────────────────────────────
class _RelayFeedAdapter:
    """Tiny adapter so the importer can call ``.push(**kwargs)`` while the
    underlying sink is the bridge's ``feed_push`` tool."""
    def __init__(self, koan):
        self._koan = koan

    def push(self, **kwargs):
        try:
            return self._koan.call("feed_push", **kwargs)
        except Exception as exc:
            return {"success": False, "error": str(exc)}


def _process_recorded_actions_batch(payload, sender_device, koan):
    """Import a Satellite ``recorded_actions_batch`` payload into Koan.

    Called from the relay WS loop in its own thread. The payload has already
    been JSON-parsed and routed here based on ``payload["kind"]``.
    """
    import sys as _sys

    em = getattr(koan, "_entity_manager", None)
    if em is None:
        print("[RELAY_REC] entity_manager unavailable — dropping batch", file=_sys.stderr, flush=True)
        return

    try:
        from device_explorer.recorded_action_importer import import_batch
    except Exception as exc:  # pragma: no cover - import hygiene
        print(f"[RELAY_REC] importer unavailable: {exc}", file=_sys.stderr, flush=True)
        return

    feed = _RelayFeedAdapter(koan) if koan else None
    mirrored_events = []

    def _collect_signal_event(action, raw_row):
        event = _recorded_action_to_cross_device_event(action, raw_row)
        if event is not None:
            mirrored_events.append(event)

    try:
        stats = import_batch(
            payload,
            sender_device_id=sender_device or "",
            entity_manager=em,
            feed_manager=feed,
            on_imported=_collect_signal_event,
            pii_store=getattr(koan, "pii_store", None),
            device_key=str(getattr(koan, "device_hmac_key", "") or ""),
            identity_bus=getattr(koan, "identity_bus", None),
        )
    except Exception as exc:
        print(f"[RELAY_REC] import_batch crashed: {exc}", file=_sys.stderr, flush=True)
        # Surface failure to the user via feed so silent data-loss becomes
        # visible (M5 audit fix).
        if feed is not None:
            try:
                feed.push(
                    title="Импорт recorded_actions упал",
                    body=(
                        f"Satellite {sender_device[:12] if sender_device else '?'}: "
                        f"{type(exc).__name__}: {exc}"
                    ),
                    source="relay",
                    event_type="error",
                    kind="warning",
                )
            except Exception:
                pass
        return

    if mirrored_events:
        fusion = _get_or_create_relay_cross_device_fusion(koan)
        if fusion is not None:
            try:
                ingest = fusion.ingest_remote_events(sender_device or "", mirrored_events)
                print(
                    f"[RELAY_REC] signal_window mirror from {sender_device[:12] if sender_device else '?'}: "
                    f"written={ingest.written} rejected={ingest.rejected}",
                    file=_sys.stderr, flush=True,
                )
            except Exception as exc:
                _relay_warn(f"recorded_actions signal ingest failed: {exc}")

    print(
        f"[RELAY_REC] batch from {sender_device[:12] if sender_device else '?'}: "
        f"imported={stats.get('imported')} deduped={stats.get('deduped')} "
        f"invalid={stats.get('invalid')} failed={stats.get('failed')} "
        f"count={stats.get('count')}",
        file=_sys.stderr, flush=True,
    )


def _process_satellite_chat(text, sender_device, creds):
    """Route a satellite chat message through Koan's agent and send response back (legacy flat format)."""
    import sys as _sys
    try:
        sender_name = _satellite_name(sender_device)
        # Sanitize for HTTP header (latin-1 safe)
        safe_name = sender_name.encode("ascii", errors="replace").decode("ascii")
        print(f"[RELAY_CHAT_PROC] Processing chat from {sender_name}: {text[:80]!r}", file=_sys.stderr, flush=True)
        data = json.dumps({"message": text}).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:3000/api/chat",
            data=data,
            method="POST",
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Origin-Device", sender_device)
        req.add_header("X-Origin-Device-Name", safe_name)

        full_response = ""
        with urllib.request.urlopen(req, timeout=180) as resp:
            for line in resp:
                line = line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data: "):
                    continue
                try:
                    event_data = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                token = event_data.get("token", "")
                if token:
                    full_response += token
                if event_data.get("done"):
                    break

        if full_response:
            print(
                f"[RELAY_CHAT_PROC] Got response ({len(full_response)} chars), sending back",
                file=_sys.stderr,
                flush=True,
            )
            _ws_send({
                "v": 1,
                "id": f"chat_resp_{int(time.time() * 1000)}",
                "type": "chat_response",
                "text": full_response.strip(),
                "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
                "to": {"user_id": creds["user_id"], "device_id": sender_device},
                "metadata": {"in_reply_to": text[:100], "requires_ack": False},
            })
        else:
            print("[RELAY_CHAT_PROC] Empty response from /api/chat", file=_sys.stderr, flush=True)
    except Exception as e:
        print(f"[RELAY_CHAT_PROC] Error: {e}", file=_sys.stderr, flush=True)
        _ws_send({
            "v": 1,
            "id": f"chat_err_{int(time.time() * 1000)}",
            "type": "chat_response",
            "text": f"⚠️ Ошибка обработки: {e}",
            "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
            "to": {"user_id": creds["user_id"], "device_id": sender_device},
            "metadata": {"requires_ack": False},
        })


def _process_satellite_chat_envelope(text, sender_device, creds):
    """Route satellite chat through Koan agent, respond in Envelope format with streaming tokens.

    Streaming tokens are sent for UX (live typing indicator on satellite).
    The final response is NOT sent via envelope — it comes through channel.message
    as a canonical koan_text entry (same as GUI sees) via ChannelProjection.
    This ensures identical display on all clients.
    """
    import sys as _sys
    correlation_id = f"chat_{int(time.time() * 1000)}"
    try:
        sender_name = _satellite_name(sender_device)
        # Sanitize for HTTP header (latin-1 safe)
        safe_name = sender_name.encode("ascii", errors="replace").decode("ascii")
        _relay_log(f"⬅ CHAT PROCESSING от {sender_name}: {text[:100]!r}")
        data = json.dumps({"message": text}).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:3000/api/chat",
            data=data,
            method="POST",
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Origin-Device", sender_device)
        req.add_header("X-Origin-Device-Name", safe_name)

        token_count = 0
        full_response = []  # accumulate ALL tokens for done payload
        print("[RELAY_CHAT_PROC] Opening /api/chat (timeout=180s)...", file=_sys.stderr, flush=True)
        with urllib.request.urlopen(req, timeout=180) as resp:
            print("[RELAY_CHAT_PROC] Connection opened, reading SSE stream...", file=_sys.stderr, flush=True)
            for line in resp:
                line = line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data: "):
                    continue
                try:
                    event_data = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                token = event_data.get("token", "")
                if token:
                    # Skip rate-limit / pool rotation noise
                    if token.startswith("\n⚠️ Rate limit"):
                        continue
                    full_response.append(token)
                    token_count += 1
                    # Stream every token for live typing indicator
                    _send_envelope_payload(sender_device, creds, {
                        "action": "token",
                        "text": token,
                        "correlation_id": correlation_id,
                    }, msg_id=f"tok_{correlation_id}_{token_count}")
                if event_data.get("done"):
                    _relay_log(f"  SSE done, tokens={token_count}")
                    break

        # Send done signal WITH full response text so satellite has canonical content
        response_text = "".join(full_response)
        _relay_log(f"➡ RESPONSE → {sender_name}: {len(response_text)} chars, {token_count} tokens")
        _send_envelope_payload(sender_device, creds, {
            "action": "done",
            "text": response_text,
            "correlation_id": correlation_id,
        }, msg_id=f"done_{correlation_id}")

    except Exception as e:
        _relay_warn(f"✗ CHAT ERROR для {_satellite_name(sender_device)}: {e}")
        _send_envelope_payload(sender_device, creds, {
            "action": "error",
            "text": f"⚠️ Ошибка: {e}",
            "correlation_id": correlation_id,
        }, msg_id=f"err_{correlation_id}")


def _handle_channel_control(msg: dict) -> None:
    """Handle channel.control envelope sent from a Satellite.

    Decodes the encrypted_payload JSON and forwards the action to Koan's
    local /api/chat/control endpoint.
    """
    import sys as _sys
    encrypted = msg.get("encrypted_payload", "")
    text_field = msg.get("text", "")
    raw = encrypted or text_field
    try:
        payload = json.loads(raw) if isinstance(raw, str) and raw else {}
    except (json.JSONDecodeError, TypeError):
        payload = {}
    action = payload.get("action", "").strip()
    correlation_id = payload.get("correlation_id", "")
    new_text = payload.get("new_text", "")
    if not action:
        print("[RELAY_CTRL] channel.control missing action", file=_sys.stderr, flush=True)
        return
    print(f"[RELAY_CTRL] channel.control action={action!r} correlation_id={correlation_id!r}",
          file=_sys.stderr, flush=True)
    data = json.dumps({
        "action": action,
        "correlation_id": correlation_id,
        "new_text": new_text,
    }).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:3000/api/chat/control",
        data=data,
        method="POST",
    )
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        print("[RELAY_CTRL] /api/chat/control OK", file=_sys.stderr, flush=True)
    except Exception as e:
        print(f"[RELAY_CTRL] /api/chat/control error: {e}", file=_sys.stderr, flush=True)


def broadcast_presence_update(correlation_id: str, state: str,
                               detail: str = None) -> None:
    """Broadcast presence.update WS envelope to all connected non-web satellites.

    Called by PresenceBus._notify() when relay is wired via wire(relay_send=...).
    Satellite's MessageHandler routes 'presence.update' type to PresenceManager.
    """
    if not _ws_connected.is_set():
        return
    creds = _cached_creds
    if not creds:
        return
    payload_str = json.dumps({
        "correlation_id": correlation_id,
        "state": state,
        "detail": detail,
        "ts": time.time(),
    }, ensure_ascii=False)
    for sat in _cached_satellites:
        if sat["device_id"].startswith("web_"):
            continue
        envelope = {
            "v": 1,
            "id": f"pres_{int(time.time() * 1000)}",
            "type": "presence.update",
            "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
            "to": {"user_id": creds["user_id"], "device_id": sat["device_id"]},
            "encrypted_payload": payload_str,
            "metadata": {"requires_ack": False},
        }
        _ws_send(envelope)


def broadcast_channel_message(channel_key: str, msg_id: str, role: str,
                               content: str, created_at: str,
                               metadata: dict = None) -> None:
    """Broadcast a channel.message WS envelope to connected web and satellite clients.

    Called by ChannelProjection.on_feed_push() when USE_UNIFIED_CHANNEL is on.
    Satellite's MessageHandler routes 'channel.message' type to
    ChannelRepository.handleIncoming() -> handleChannelMessage(). Relay Web
    parses the same envelope into the unified stream.
    """
    if not _ws_connected.is_set():
        _relay_warn(f"✗ BROADCAST skip — WS не подключён (kind={metadata.get('kind') if metadata else '?'})")
        return
    creds = _cached_creds
    if not creds:
        _relay_warn("✗ BROADCAST skip — нет cached credentials (connect не был вызван?)")
        return
    payload_str = json.dumps({
        "channel_id": channel_key,
        "id": msg_id,
        "role": role,
        "content": content,
        "created_at": created_at,
        "metadata": metadata or {},
    }, ensure_ascii=False)
    # Expose `kind` and `channel_id` on the outer envelope so the Relay can
    # validate + meter (Stage 6 of MIGRATION_PLAN_D_CHAT_UNIFIED) without
    # decrypting the payload.
    outer_meta = {"requires_ack": False, "channel_id": channel_key}
    if metadata and metadata.get("kind"):
        outer_meta["kind"] = metadata["kind"]
    sent = 0
    kind_str = metadata.get('kind', '?') if metadata else '?'
    content_preview = content[:60].replace('\n', ' ') if content else ''
    targets = [
        {"device_id": f"web_{creds['user_id'][:8]}", "name": "Relay Web", "device_type": "web"},
        *(sat for sat in _cached_satellites if not sat["device_id"].startswith("web_")),
    ]
    if len(targets) == 1 and not _cached_satellites:
        _relay_log(f"BROADCAST: satellites absent, trying web stream only kind={kind_str}")
    for target in targets:
        device_id = target["device_id"]
        envelope = {
            "v": 1,
            "id": f"chmsg_{int(time.time() * 1000)}",
            "type": "channel.message",
            "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
            "to": {"user_id": creds["user_id"], "device_id": device_id},
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "encrypted_payload": payload_str,
            "metadata": dict(outer_meta),
        }
        _ws_send(envelope)
        target_name = target.get("name") or device_id[:8]
        _relay_log(f"➡ BROADCAST → {target_name} kind={kind_str} len={len(content)} [{content_preview}]")
        sent += 1
    if sent == 0:
        _relay_warn(f"✗ BROADCAST: 0 clients получили kind={kind_str}")
    else:
        _relay_ok(f"✓ BROADCAST отправлено {sent} client(s) kind={kind_str} len={len(content)}")


def _register_channel_projection_hook(koan) -> None:
    """Wire broadcast_channel_message into ChannelProjection when relay connects."""
    try:
        tools = getattr(koan, "_tools_manager", None) or getattr(koan, "tools_manager", None)
        if tools is None:
            _relay_warn("✗ ChannelProjection hook: koan._tools_manager is None (KoanBridge не имеет ссылки?)")
            return
        cp = getattr(tools, "channel_projection", None)
        if cp is not None and callable(getattr(cp, "set_relay_send", None)):
            cp.set_relay_send(broadcast_channel_message)
            _relay_ok("✓ ChannelProjection hook зарегистрирован — broadcast подключён")
        else:
            _relay_warn(f"✗ ChannelProjection hook: cp={cp}, tools type={type(tools).__name__}")
    except Exception as exc:
        _relay_warn(f"✗ ChannelProjection hook FAILED: {exc}")


def _respond_channel_list(sender_device, creds, koan):
    """Respond to a satellite's channel_list_request with available channels."""
    import sys as _sys
    try:
        channels_data = [
            {
                "id": "koan:self",
                "name": "Koan",
                "description": "Primary Koan channel",
                "kind": "chat",
            }
        ]
        # Add external channels if ChannelStore has them
        tools = getattr(koan, "tools", None) if koan else None
        cs = getattr(tools, "channel_store", None) if tools else None
        if cs and hasattr(cs, "list_channels"):
            try:
                result = cs.list_channels()
                items = result.get("items", []) if isinstance(result, dict) else []
                for ch in items:
                    ch_key = ch.get("data", {}).get("channel_key", "")
                    if ch_key and ch_key != "koan:self":
                        channels_data.append({
                            "id": ch_key,
                            "name": ch.get("title", ch_key),
                            "description": ch.get("description", ""),
                            "kind": ch.get("data", {}).get("kind", "chat"),
                        })
            except Exception:
                pass
        payload_str = json.dumps({"channels": channels_data}, ensure_ascii=False)
        envelope = {
            "v": 1,
            "id": f"chlist_{int(time.time() * 1000)}",
            "type": "channel.list",
            "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
            "to": {"user_id": creds["user_id"], "device_id": sender_device},
            "encrypted_payload": payload_str,
        }
        _ws_send(envelope)
        print(
            f"[RELAY_MSG] Sent channel.list ({len(channels_data)} channels) to {sender_device[:12]}",
            file=_sys.stderr,
            flush=True,
        )
    except Exception as e:
        print(f"[RELAY_MSG] channel_list_request error: {e}", file=_sys.stderr, flush=True)


def _register_presence_hook(koan) -> None:
    """Wire broadcast_presence_update into PresenceBus when relay connects."""
    try:
        from presence_bus import PresenceBus
        PresenceBus.instance().wire(relay_send=broadcast_presence_update)
    except Exception:
        pass


def _send_envelope_payload(target_device, creds, payload, msg_id=None):
    """Send a proper Envelope with encrypted_payload to a satellite device."""
    _ws_send({
        "v": 1,
        "id": msg_id or f"env_{int(time.time() * 1000)}",
        "type": "relay",
        "from": {"user_id": creds["user_id"], "device_id": creds["device_id"]},
        "to": {"user_id": creds["user_id"], "device_id": target_device},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "encrypted_payload": json.dumps(payload, ensure_ascii=False),
        "metadata": {"requires_ack": False},
    })


def _ws_send(envelope):
    """Send JSON envelope over WS."""
    with _relay_lock:
        if _ws_socket and _ws_connected.is_set():
            try:
                _ws_send_text(_ws_socket, json.dumps(envelope, ensure_ascii=False))
                return True
            except Exception:
                return False
    return False


