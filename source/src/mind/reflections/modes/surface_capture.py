"""Гейт локальности модели, которой уходит кадр (§I-D1).

Тихая съёмка в старый граф (`surface_quiet_capture`, W1.2) и очередь описаний
`surface_vision_queue` (W1.3) сняты вместе со старым графом (Q-109 (б), ГР-13):
экраны теперь пишет запись глаз. Режим очереди ушёл с ней; осталась проверка
провайдера — снятое не отдаётся облачным моделям.
"""
from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlparse


_LOCAL_HOSTNAMES = frozenset({"localhost", "ip6-localhost", "ip6-loopback"})
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal")


def vision_provider_is_local(provider: Any) -> bool:
    """True, если vision-провайдер живёт на этой машине или в этой сети.

    Условие §I-D1: снятое не отдаётся облачным моделям. Облачного выдаёт
    непустой `cloud_name` либо публичный адрес. Адрес прочитать не удалось —
    считаем чужим: кадр дороже одного пропущенного описания.
    """
    if provider is None:
        return False
    if str(getattr(provider, "cloud_name", "") or "").strip():
        return False
    raw = str(getattr(provider, "base_url", "") or "").strip()
    if not raw:
        return False
    if "://" not in raw:
        raw = f"http://{raw}"
    try:
        host = str(urlparse(raw).hostname or "").strip().lower()
    except Exception:
        return False
    if not host:
        return False
    if host in _LOCAL_HOSTNAMES or host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(addr.is_loopback or addr.is_private or addr.is_link_local)


__all__ = [
    "vision_provider_is_local",
]
