"""HTTP tunnel: Satellite WebView → Sangha Relay → Koan Primary `gui_server`.

The Satellite WebView wants to use the canonical desktop UI without changes.
That UI hits ``http://127.0.0.1:3000/api/*`` (and an SSE stream on
``/api/events``). The Satellite has no local Koan server, so the Android
host intercepts those requests and ships them through the existing Sangha
Relay WebSocket as ``http_request`` envelopes addressed to the user's Koan
Primary device. This module is the receiving side on Koan Primary: it
unpacks a request, replays it against the local ``gui_server``, and ships
back an ``http_response`` envelope. SSE subscriptions get their own
``sse_subscribe`` envelope and produce a stream of ``sse_event`` envelopes
followed by ``sse_close``.

The relay never sees plaintext bodies as anything special — payloads are
just JSON in the envelope. Routing is by ``to.device_id`` like any other
envelope. These types are explicitly listed in
``ai_sangha_relay/src/ws/persistent_queue.py`` ``EPHEMERAL_TYPES`` so they
are never queued; if the Satellite is offline its in-flight HTTP simply
times out and the WebView retries.

Public surface:

* :func:`handle_http_request` — synchronous handler for ``http_request``
  envelopes. Spawns a worker thread; safe to call from the WS loop.
* :func:`handle_sse_subscribe` — starts a streaming worker for an SSE
  subscription.
* :func:`handle_sse_close` — cancels an active SSE subscription.

All replies go through the ``send_envelope`` callback supplied by
``relay_connect.py`` (small wrapper around the WS socket).
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Optional

log = logging.getLogger("relay.http_tunnel")

# Local Koan gui_server. Hardcoded to localhost so we never accidentally
# tunnel arbitrary external hosts.
_LOCAL_BASE = "http://127.0.0.1:3000"

# Per-request cap. The Satellite WebView is expected to time out faster on
# its end; this is just a server-side safety net.
_REQUEST_TIMEOUT_S = 30.0
_SSE_IDLE_TIMEOUT_S = 90.0  # close stream if no events for this long

# Path prefixes we are willing to proxy. Anything else gets a 404 to avoid
# turning the relay into an open proxy.
_ALLOWED_PREFIXES = ("/api/", "/static/", "/gui/")

# Active SSE workers keyed by ``sub_id``. Each entry is a dict with the
# stop-event and the response object (so close can shut it down quickly).
_sse_lock = threading.Lock()
_sse_workers: Dict[str, dict] = {}


SendEnvelope = Callable[[str, dict, Optional[str]], None]
"""Callback signature: ``send(target_device_id, payload_dict, msg_id)``.

The callback wraps ``payload_dict`` into an envelope of the requested
type and ships it over WS. ``msg_id`` may be ``None`` to auto-generate.
"""


def _is_allowed(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in _ALLOWED_PREFIXES)


def _build_url(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    return _LOCAL_BASE + path


def _send_response(
    send: SendEnvelope,
    target: str,
    request_id: str,
    status: int,
    headers: Dict[str, str],
    body: bytes,
    *,
    error: str = "",
) -> None:
    payload = {
        "request_id": request_id,
        "status": status,
        "headers": headers,
        "body_b64": base64.b64encode(body).decode("ascii") if body else "",
    }
    if error:
        payload["error"] = error
    send(target, payload, f"httpres_{request_id}")


def _do_request(
    method: str, url: str, headers: Dict[str, str], body: bytes
) -> tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body or None, method=method.upper())
    for name, value in headers.items():
        # Strip hop-by-hop and dangerous headers.
        lower = name.lower()
        if lower in ("host", "content-length", "connection", "accept-encoding"):
            continue
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT_S) as resp:
            data = resp.read()
            response_headers: Dict[str, str] = {}
            for k, v in resp.headers.items():
                lower = k.lower()
                if lower in ("transfer-encoding", "connection", "content-encoding"):
                    continue
                response_headers[k] = v
            return resp.status, response_headers, data
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        response_headers = dict(exc.headers.items()) if exc.headers else {}
        return exc.code, response_headers, body


def handle_http_request(msg: dict, send: SendEnvelope) -> None:
    """Process an inbound ``http_request`` envelope.

    Body shape (in ``encrypted_payload`` JSON or top-level ``payload``):

    .. code-block:: json

        {
          "request_id": "uuid",
          "method": "GET",
          "path": "/api/feed",
          "headers": {"Accept": "application/json"},
          "body_b64": ""
        }
    """
    sender = msg.get("from", {}).get("device_id", "")
    if not sender:
        log.warning("http_request without sender device_id")
        return
    payload = _extract_payload(msg)
    request_id = str(payload.get("request_id", "") or "")
    method = str(payload.get("method", "GET")).upper()
    path = str(payload.get("path", "") or "")
    raw_headers = payload.get("headers") or {}
    headers: Dict[str, str] = {}
    if isinstance(raw_headers, dict):
        for _k, _v in raw_headers.items():
            headers[str(_k)] = str(_v)
    # The relay envelope sender is the authoritative origin device for this
    # tunneled request. Inject X-Origin-Device so the local server (e.g.
    # /api/chat) knows the request came from this device — this is what lets
    # Koan understand "screenshot" asked from a phone should target that phone.
    headers["X-Origin-Device"] = sender
    _from = msg.get("from", {})
    if isinstance(_from, dict):
        _from_name = _from.get("device_name") or _from.get("name") or ""
        if _from_name:
            # HTTP headers must be latin-1 safe.
            headers["X-Origin-Device-Name"] = str(_from_name).encode(
                "ascii", errors="replace"
            ).decode("ascii")
    body_b64 = payload.get("body_b64") or ""
    body = base64.b64decode(body_b64) if body_b64 else b""

    if not request_id or not path:
        log.warning("http_request missing request_id or path: %r", payload)
        return

    if not _is_allowed(path):
        log.warning("http_request blocked path=%s from=%s", path, sender)
        _send_response(
            send, sender, request_id, 404, {"Content-Type": "text/plain"},
            b"path not allowed", error="path_not_allowed",
        )
        return

    def _worker() -> None:
        try:
            status, response_headers, response_body = _do_request(
                method, _build_url(path), headers, body
            )
            _send_response(
                send, sender, request_id, status, response_headers, response_body
            )
        except Exception as exc:
            log.exception("http_request failed path=%s: %s", path, exc)
            _send_response(
                send, sender, request_id, 502,
                {"Content-Type": "text/plain"},
                str(exc).encode("utf-8"),
                error=str(exc),
            )

    threading.Thread(
        target=_worker, daemon=True, name=f"http-tunnel-{request_id[:8]}"
    ).start()


def handle_sse_subscribe(msg: dict, send: SendEnvelope) -> None:
    """Open an SSE stream against ``gui_server`` and forward events.

    Payload:

    .. code-block:: json

        {
          "sub_id": "uuid",
          "path": "/api/events",
          "headers": {"Last-Event-ID": "..."}
        }
    """
    sender = msg.get("from", {}).get("device_id", "")
    if not sender:
        return
    payload = _extract_payload(msg)
    sub_id = str(payload.get("sub_id", "") or "")
    path = str(payload.get("path", "") or "")
    headers = payload.get("headers") or {}
    if not sub_id or not path or not _is_allowed(path):
        log.warning("sse_subscribe rejected: sub_id=%s path=%s", sub_id, path)
        send(sender, {"sub_id": sub_id, "reason": "rejected"}, f"sseclose_{sub_id}")
        return

    stop = threading.Event()

    def _worker() -> None:
        try:
            req = urllib.request.Request(_build_url(path))
            for name, value in (headers or {}).items():
                if name.lower() in ("host", "content-length", "connection"):
                    continue
                req.add_header(name, value)
            req.add_header("Accept", "text/event-stream")
            with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT_S) as resp:
                # Per-iteration timeout via socket.
                with _sse_lock:
                    _sse_workers[sub_id] = {"stop": stop, "resp": resp}
                last_event = time.time()
                buffer: list[str] = []
                for raw in resp:
                    if stop.is_set():
                        break
                    line = raw.decode("utf-8", errors="replace")
                    if line in ("\n", "\r\n"):
                        if buffer:
                            send(sender, {
                                "sub_id": sub_id,
                                "data": "".join(buffer),
                            }, None)
                            buffer = []
                            last_event = time.time()
                        continue
                    buffer.append(line)
                    if time.time() - last_event > _SSE_IDLE_TIMEOUT_S:
                        break
        except Exception as exc:
            log.warning("sse_subscribe %s ended: %s", sub_id, exc)
        finally:
            with _sse_lock:
                _sse_workers.pop(sub_id, None)
            send(sender, {"sub_id": sub_id, "reason": "closed"}, f"sseclose_{sub_id}")

    threading.Thread(
        target=_worker, daemon=True, name=f"sse-tunnel-{sub_id[:8]}"
    ).start()


def handle_sse_close(msg: dict, send: SendEnvelope) -> None:
    """Stop an SSE worker started by :func:`handle_sse_subscribe`."""
    payload = _extract_payload(msg)
    sub_id = str(payload.get("sub_id", "") or "")
    if not sub_id:
        return
    with _sse_lock:
        entry = _sse_workers.pop(sub_id, None)
    if entry is not None:
        entry["stop"].set()
        try:
            entry["resp"].close()
        except Exception:
            pass


def _extract_payload(msg: dict) -> dict:
    """Pull JSON payload out of an envelope.

    Accepts either a top-level dict (debug / unencrypted) or the canonical
    ``encrypted_payload`` JSON string.
    """
    if isinstance(msg.get("payload"), dict):
        return msg["payload"]
    raw = msg.get("encrypted_payload") or ""
    if not raw:
        return {}
    try:
        decoded = json.loads(raw)
        return decoded if isinstance(decoded, dict) else {}
    except Exception:
        return {}
