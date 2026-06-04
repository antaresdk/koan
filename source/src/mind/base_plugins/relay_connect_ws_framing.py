"""Low-level WebSocket framing helpers (RFC 6455) for relay_connect.

Pure framing primitives extracted from `relay_connect.py` to keep the plugin
root below its 2350-line ceiling. These functions take an explicit socket and
have no dependency on relay_connect module state, so they live in their own
bounded helper module.
"""

from __future__ import annotations

import os
import struct


def _ws_send_text(sock, text):
    _ws_send_frame(sock, 0x1, text.encode("utf-8"))


def _ws_send_frame(sock, opcode, payload):
    """Send a masked WebSocket frame (client MUST mask)."""
    mask_key = os.urandom(4)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

    frame = bytearray()
    frame.append(0x80 | opcode)  # FIN + opcode

    length = len(payload)
    if length < 126:
        frame.append(0x80 | length)  # MASK bit + length
    elif length < 65536:
        frame.append(0x80 | 126)
        frame.extend(struct.pack(">H", length))
    else:
        frame.append(0x80 | 127)
        frame.extend(struct.pack(">Q", length))

    frame.extend(mask_key)
    frame.extend(masked)
    sock.sendall(bytes(frame))


def _ws_recv_frame(sock):
    """Receive and decode a WebSocket frame. Returns (opcode, payload) or None."""

    def _recv_exact(n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    header = _recv_exact(2)
    if not header:
        return None

    opcode = header[0] & 0x0F
    masked = bool(header[1] & 0x80)
    length = header[1] & 0x7F

    if length == 126:
        ext = _recv_exact(2)
        if not ext:
            return None
        length = struct.unpack(">H", ext)[0]
    elif length == 127:
        ext = _recv_exact(8)
        if not ext:
            return None
        length = struct.unpack(">Q", ext)[0]

    if masked:
        mask_key = _recv_exact(4)
        if not mask_key:
            return None

    payload = _recv_exact(length)
    if payload is None:
        return None

    if masked:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

    return (opcode, payload)


__all__ = ["_ws_send_text", "_ws_send_frame", "_ws_recv_frame"]
