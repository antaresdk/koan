"""Host application discovery — generic.

Resolves an "open X" intent target into a launchable command on the local
host. Used by intent_execute as a fallback when the resource graph has no
matching capability for the requested app, allowing Koan to organically
discover the target, register it into the graph, and execute — instead
of falling back to brittle UI navigation loops.

Aliases (russian phrase → canonical app name) are NOT hand-coded — they
are derived at call time from existing `capabilities.goal_aliases` in the
resource graph. Each successful discovery extends the graph with new
aliases, so the dictionary self-grows from real usage.

Pure helpers; the `em`-aware overloads are read-only.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from typing import Any, Optional, Dict


# Strip common leading verbs (Russian + English) so the remainder is the
# bare target name we can hand to the OS resolver.
_VERB_RX = re.compile(
    r"^(?:открой|открыть|открывай|запусти|запустить|запускай|"
    r"включи|включить|включай|"
    r"open|launch|start|run)\s+"
    r"(?:приложение\s+|программу\s+|app\s+|application\s+)?",
    re.IGNORECASE,
)

# Trailing host hints that should be stripped before resolution.
_TAIL_RX = re.compile(
    r"\s+(?:на\s+(?:моём\s+|моем\s+)?(?:компьютере|компе|пк|хосте|host)|"
    r"on\s+(?:my\s+)?(?:host|computer|pc))\.?$",
    re.IGNORECASE,
)

_DEVICE_RX = re.compile(
    r"\b(?:телефон|телефоне|phone|device|устройств|satellite|сателлит|сателлите)\b",
    re.IGNORECASE,
)


def _strip_verbs_and_tail(query: str) -> Optional[str]:
    """Return the bare target after stripping the leading launch verb and
    any trailing host hint. Returns None if no leading verb matched.
    """
    if not query:
        return None
    q = query.strip().lower()
    stripped = _VERB_RX.sub("", q, count=1).strip()
    if stripped == q:
        return None
    stripped = _TAIL_RX.sub("", stripped).strip(" .!?,;:\"'`«»")
    return stripped or None


def graph_aliases(em: Any) -> Dict[str, str]:
    """Build {phrase → canonical_name} from `capabilities.goal_aliases`.

    Reads every active capability whose name starts with `open_` and maps
    each of its `goal_aliases` (lower-cased, verbs/tails stripped) to the
    canonical slug after `open_`. Empty dict on any error or when the
    capabilities entity type isn't available.
    """
    out: Dict[str, str] = {}
    if em is None:
        return out
    try:
        result = em.list_entries("resource_capabilities", fields=["*"])
    except Exception:
        return out
    for item in (result.get("items", []) or []):
        data = item.get("data") or {}
        cap_name = str(data.get("capability_id") or item.get("title") or "").strip().lower()
        # Strip "cap:" / numeric prefixes some capability_ids carry.
        if ":" in cap_name:
            cap_name = cap_name.rsplit(":", 1)[-1]
        if not cap_name.startswith("open_"):
            continue
        canonical = cap_name[len("open_"):].strip()
        if not canonical:
            continue
        for alias in (data.get("goal_aliases") or []):
            phrase = str(alias or "").strip().lower()
            if not phrase:
                continue
            target = _strip_verbs_and_tail(phrase) or phrase
            if target and target != canonical:
                out.setdefault(target, canonical)
    return out


def extract_app_name(query: str, em: Any = None) -> Optional[str]:
    """Extract the bare app name from an "open X" / "запусти X" query.

    If `em` is provided, dynamic aliases learned from `capabilities`
    are consulted to translate Russian phrases into the canonical app
    name. Otherwise the bare token is returned verbatim.
    """
    target = _strip_verbs_and_tail(query)
    if not target:
        return None
    if em is not None:
        aliases = graph_aliases(em)
        if target in aliases:
            return aliases[target]
    return re.sub(r"\s+", " ", target)


def _which_unix(name: str) -> Optional[str]:
    p = shutil.which(name)
    return p or None


def _which_windows(name: str) -> Optional[str]:
    """Use where.exe to resolve `name` against PATH (and PATHEXT)."""
    try:
        r = subprocess.run(
            ["where.exe", name],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return None
    if r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        path = line.strip()
        if path and os.path.isfile(path):
            return path
    return None


def _scan_start_menu(name: str) -> Optional[str]:
    """Scan common Windows Start Menu folders for a matching .lnk.

    Ranks candidates: exact stem > startswith > substring. Penalises
    obvious non-launchers ("uninstall", "reset", "settings",
    "readme", "help").
    """
    folders = [
        os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%AppData%\Microsoft\Windows\Start Menu\Programs"),
    ]
    needle = name.lower()
    bad_words = ("uninstall", "reset", "readme", "help", "settings", "options")
    candidates: list[tuple[int, str]] = []
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        try:
            for root, _, files in os.walk(folder):
                for fn in files:
                    if not fn.lower().endswith(".lnk"):
                        continue
                    stem = fn[:-4].lower()
                    if needle == stem:
                        rank = 0
                    elif stem.startswith(needle + " ") or stem.startswith(needle + "-"):
                        rank = 1
                    elif needle in stem.split():
                        rank = 2
                    elif needle in stem:
                        rank = 3
                    else:
                        continue
                    if any(b in stem for b in bad_words):
                        rank += 10
                    candidates.append((rank, os.path.join(root, fn)))
        except Exception:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda c: (c[0], len(c[1])))
    return candidates[0][1]


_DEVICE_RX = re.compile(
    r"\b(?:телефон|телефоне|phone|device|устройств|satellite|сателлит|сателлите)\b",
    re.IGNORECASE,
)


def discover_host_app(query: str, em: Any = None) -> Optional[Dict[str, str]]:
    """Resolve a launch-intent query to a launchable command on the host.

    Args:
        query: natural-language phrase like "открой влц на компьютере".
        em: optional EntityManager. When provided, dynamic aliases learned
            from `capabilities.goal_aliases` are used to translate the
            target into a canonical English app name. Without `em` only the
            bare token is tried.

    Returns:
        dict with keys {name, command, path, method} on success, where:
          - name: canonical app name (e.g. "notepad")
          - command: string to pass to process_start
          - path: absolute path used for verification
          - method: how it was found ("path" | "start_menu")
        None if the query isn't launch-shaped or no candidate was found.
    """
    if query and _DEVICE_RX.search(query):
        # Explicit device context — not a host launch.
        return None
    name = extract_app_name(query, em=em)
    if not name:
        return None

    # Tried in order: graph-translated name, raw target (if it differed).
    candidates = [name]
    raw = _strip_verbs_and_tail(query)
    if raw and raw != name:
        candidates.append(raw)

    if sys.platform == "win32":
        for cand in candidates:
            path = _which_windows(cand)
            if not path and not cand.lower().endswith(".exe"):
                path = _which_windows(cand + ".exe")
            if path:
                return {"name": cand, "command": cand,
                        "path": path, "method": "path"}
        for cand in candidates:
            lnk = _scan_start_menu(cand)
            if lnk:
                return {"name": cand, "command": lnk,
                        "path": lnk, "method": "start_menu"}
        return None

    path = _which_unix(name)
    if path:
        return {"name": name, "command": name,
                "path": path, "method": "path"}
    return None


# ─── Inventory scanners ────────────────────────────────────────────────
#
# These return iterables of plain dicts so callers (bootstrap routines)
# can register them as RG-6 entries. Pure read-only — they never write.

# Known points-of-interest. Each entry maps a process name (lowercased,
# without .exe) to display metadata. Used by `enumerate_running_pois`
# to filter the noisy full process list down to apps that are likely
# user-relevant: messengers, mail clients, browsers, editors.
#
# Aliases include both English and Russian phrasings so phrases like
# "открой телеграм" / "загляни в discord" route correctly.
KNOWN_POI_PROCESSES: dict[str, dict[str, Any]] = {
    "telegram":    {"label": "Telegram",   "kind": "messenger",
                    "aliases": ("телеграм", "telegram", "тг")},
    "discord":     {"label": "Discord",    "kind": "messenger",
                    "aliases": ("дискорд", "discord")},
    "slack":       {"label": "Slack",      "kind": "messenger",
                    "aliases": ("slack", "слак")},
    "whatsapp":    {"label": "WhatsApp",   "kind": "messenger",
                    "aliases": ("whatsapp", "ватсап", "вотсап")},
    "viber":       {"label": "Viber",      "kind": "messenger",
                    "aliases": ("viber", "вайбер")},
    "skype":       {"label": "Skype",      "kind": "messenger",
                    "aliases": ("skype", "скайп")},
    "outlook":     {"label": "Outlook",    "kind": "mail",
                    "aliases": ("outlook", "аутлук", "почта")},
    "thunderbird": {"label": "Thunderbird","kind": "mail",
                    "aliases": ("thunderbird",)},
    "chrome":      {"label": "Chrome",     "kind": "browser",
                    "aliases": ("chrome", "хром", "браузер")},
    "msedge":      {"label": "Edge",       "kind": "browser",
                    "aliases": ("edge", "эдж")},
    "firefox":     {"label": "Firefox",    "kind": "browser",
                    "aliases": ("firefox", "фаерфокс", "лиса")},
    "code":        {"label": "VS Code",    "kind": "editor",
                    "aliases": ("vscode", "vs code", "вскод", "код")},
    "spotify":     {"label": "Spotify",    "kind": "media",
                    "aliases": ("spotify", "спотифай")},
    "vlc":         {"label": "VLC",        "kind": "media",
                    "aliases": ("vlc", "влц")},
}


def enumerate_running_pois(process_list_fn: Any) -> list[Dict[str, Any]]:
    """Inspect currently running processes; return known POI matches.

    Args:
        process_list_fn: callable equivalent to ``OSToolsMixin.process_list``
            returning ``{"processes": [...]}``. Injected so callers can
            mock without touching the OS.

    Each match: {key, name, label, kind, aliases, window, path}.
    De-duplicated by `key` (process basename). Empty list on any error
    or when no known POI is currently running.
    """
    try:
        result = process_list_fn() or {}
    except Exception:
        return []
    procs = (result.get("processes") if isinstance(result, dict) else None) or []
    seen: set[str] = set()
    out: list[Dict[str, Any]] = []
    for p in procs:
        if not isinstance(p, dict):
            continue
        pname = str(p.get("name") or "").lower().strip()
        if not pname or pname in seen:
            continue
        meta = KNOWN_POI_PROCESSES.get(pname)
        if not meta:
            continue
        seen.add(pname)
        out.append({
            "key": pname,
            "name": pname,
            "label": meta["label"],
            "kind": meta["kind"],
            "aliases": tuple(meta.get("aliases") or ()),
            "window": str(p.get("window") or ""),
            "path": str(p.get("path") or ""),
        })
    return out


def _read_chromium_bookmarks(path: str) -> list[Dict[str, str]]:
    """Parse a Chromium-family Bookmarks JSON file into flat records."""
    import json
    try:
        with open(path, "r", encoding="utf-8") as fh:
            blob = json.load(fh)
    except Exception:
        return []

    records: list[Dict[str, str]] = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "url":
            url = str(node.get("url") or "").strip()
            title = str(node.get("name") or "").strip()
            if url.startswith(("http://", "https://")):
                records.append({"url": url, "title": title})
        for child in (node.get("children") or []):
            _walk(child)

    roots = (blob.get("roots") or {}) if isinstance(blob, dict) else {}
    for key in ("bookmark_bar", "other", "synced"):
        _walk(roots.get(key))
    return records


def enumerate_browser_bookmarks(limit: int = 100) -> list[Dict[str, str]]:
    """Read Chrome + Edge bookmarks. Returns list of {url, host, title}.

    Empty on non-Windows or when no profile is found. De-duplicated by
    host+path. Read-only — never touches the browser's profile state.
    """
    if sys.platform != "win32":
        return []

    candidates = [
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\User Data\Default\Bookmarks"),
        os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\User Data\Default\Bookmarks"),
        os.path.expandvars(r"%AppData%\Mozilla\Firefox\Profiles"),  # firefox uses sqlite, skipped here
    ]
    raw: list[Dict[str, str]] = []
    for path in candidates:
        if path.endswith("Bookmarks") and os.path.isfile(path):
            raw.extend(_read_chromium_bookmarks(path))

    seen: set[str] = set()
    out: list[Dict[str, str]] = []
    for rec in raw:
        url = rec.get("url", "")
        title = rec.get("title", "") or url
        try:
            from urllib.parse import urlparse
            parsed = urlparse(url)
            host = (parsed.netloc or "").lower()
            key = host + parsed.path
        except Exception:
            continue
        if not host or key in seen:
            continue
        seen.add(key)
        out.append({"url": url, "host": host, "title": title})
        if len(out) >= limit:
            break
    return out


__all__ = [
    "discover_host_app", "extract_app_name", "graph_aliases",
    "enumerate_running_pois", "enumerate_browser_bookmarks",
    "KNOWN_POI_PROCESSES",
]

