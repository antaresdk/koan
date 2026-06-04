"""
recipe_builder.py — M4.4: Generic Web recipe construction from live pages.

This module provides the pure-logic pieces used by the ``recipe_builder``
background mode (:mod:`reflections.modes.recipe_builder`) to turn a live web
page into a validated YAML recipe suitable for the Generic Web Adapter.

All functions here are deterministic and side-effect-free except
:func:`save_recipe_to_extensions`, which writes one YAML file to disk.

Pipeline
--------
1. **fetch_html** — (not in this module; done via the ``web_browser`` plugin).
2. :func:`find_candidate_containers` — DOM heuristics identify CSS selectors
   for repeating "feed item" containers (article/li/div siblings).
3. :func:`extract_field_candidates` — for a given container, derive selectors
   for ``title``, ``url``, ``preview``, ``author``, ``published_at``.
4. :func:`build_recipe_draft` — assemble a schema-valid recipe dict with
   ``goto → wait_for → extract_all`` fetch_flow.
5. :func:`render_recipe_yaml` — dump to YAML text.
6. :func:`save_recipe_to_extensions` — write to the extension recipes dir.

All output is validated via
:func:`channels.generic_web.schema.validate_recipe` before saving.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from channels.generic_web.schema import validate_recipe

__all__ = [
    "ContainerCandidate",
    "FieldCandidates",
    "find_candidate_containers",
    "extract_field_candidates",
    "build_recipe_draft",
    "render_recipe_yaml",
    "save_recipe_to_extensions",
    "infer_recipe_id",
    "infer_channel_type",
]


# ─── Data classes ─────────────────────────────────────────────────────────────

@dataclass(frozen=True, slots=True)
class ContainerCandidate:
    """A candidate repeating container in the page DOM."""
    selector: str            # e.g. "article.tm-articles-list__item"
    tag: str                 # html tag name (article, li, div, …)
    count: int               # number of sibling matches
    score: float             # heuristic score (higher = better)
    sample_text_len: int = 0


@dataclass(frozen=True, slots=True)
class FieldCandidates:
    """Discovered selectors for a single feed-item container."""
    title: Optional[str] = None
    url: Optional[str] = None
    preview: Optional[str] = None
    author: Optional[str] = None
    published_at: Optional[str] = None

    def to_items_block(self) -> Dict[str, Dict[str, str]]:
        """Render as the ``items`` mapping accepted by extract_all steps."""
        out: Dict[str, Dict[str, str]] = {}
        if self.title:
            out["title"] = {"selector": self.title, "attr": "text"}
        if self.url:
            out["url"] = {"selector": self.url, "attr": "href"}
        if self.preview:
            out["preview"] = {"selector": self.preview, "attr": "text"}
        if self.author:
            out["author"] = {"selector": self.author, "attr": "text"}
        if self.published_at:
            out["published_at"] = {"selector": self.published_at, "attr": "datetime"}
        return out


# ─── DOM heuristics ───────────────────────────────────────────────────────────

# tags that typically contain list-like repeating content
_CANDIDATE_TAGS = ("article", "li", "div", "section", "tr")

# tags that are almost never feed containers (avoid false positives)
_FORBIDDEN_TAGS = {"script", "style", "meta", "link", "head", "nav",
                   "footer", "header", "form", "option"}

# min siblings to consider a group a "feed"
_MIN_SIBLINGS = 3
# max items kept from page-wide search
_MAX_CONTAINERS = 5


def _safe_class_tuple(el: Any) -> Tuple[str, ...]:
    """Return the element's class list as a sorted tuple (stable hash)."""
    classes = el.get("class") or []
    if isinstance(classes, str):  # some bs4 variants return str
        classes = classes.split()
    # Skip utility classes that are too generic
    return tuple(sorted(c for c in classes if c and not c.startswith("is-")))


def _build_selector(tag: str, classes: Tuple[str, ...]) -> str:
    """Compose a CSS selector string from tag + sorted classes."""
    if not classes:
        return tag
    return tag + "".join(f".{c}" for c in classes)


def find_candidate_containers(
    html: str, *, max_candidates: int = _MAX_CONTAINERS
) -> List[ContainerCandidate]:
    """Return up to ``max_candidates`` repeating-container candidates.

    Uses BeautifulSoup to walk the DOM, group elements by ``(parent, tag,
    class_set)`` and keep groups with ``count ≥ 3``. Each group is scored
    heuristically; the highest-scoring groups are returned first.

    Returns an empty list when BeautifulSoup is unavailable or the page has
    no obvious repeating structure.
    """
    try:
        from bs4 import BeautifulSoup  # type: ignore[import]
    except ImportError:
        return []

    if not html or not isinstance(html, str):
        return []

    soup = BeautifulSoup(html, "html.parser")

    # group key → list[element]
    groups: Dict[Tuple[int, str, Tuple[str, ...]], List[Any]] = {}
    for tag_name in _CANDIDATE_TAGS:
        for el in soup.find_all(tag_name):
            parent = el.parent
            if parent is None or parent.name in _FORBIDDEN_TAGS:
                continue
            key = (id(parent), tag_name, _safe_class_tuple(el))
            groups.setdefault(key, []).append(el)

    candidates: List[ContainerCandidate] = []
    for (_, tag, classes), elements in groups.items():
        if len(elements) < _MIN_SIBLINGS:
            continue

        selector = _build_selector(tag, classes)
        # Only accept globally unique selectors (avoid over-broad "div" matches)
        global_matches = soup.select(selector) if classes else elements
        count = len(elements)

        # Heuristic score:
        #   + count (more siblings = more likely a feed)
        #   + has any <a> inside  (+2)
        #   + has class list      (+1 per non-empty class)
        #   - tag="div" penalty   (-1) unless classed
        sample = elements[0]
        anchors = sample.find_all("a")
        text_len = len((sample.get_text() or "").strip())

        score = float(count)
        if anchors:
            score += 2.0
        score += len(classes) * 1.0
        if tag == "div" and not classes:
            score -= 2.0
        if text_len < 20:
            score -= 1.0

        # If a classed selector matches many MORE elements globally than in
        # this group, prefer the narrower global match (likely consistent).
        if classes and len(global_matches) >= count:
            count = len(global_matches)

        candidates.append(ContainerCandidate(
            selector=selector,
            tag=tag,
            count=count,
            score=score,
            sample_text_len=text_len,
        ))

    candidates.sort(key=lambda c: c.score, reverse=True)
    # Deduplicate identical selectors (same key at different parents)
    seen: set[str] = set()
    unique: List[ContainerCandidate] = []
    for c in candidates:
        if c.selector in seen:
            continue
        seen.add(c.selector)
        unique.append(c)
        if len(unique) >= max_candidates:
            break
    return unique


# ── Field selectors for a single container ──────────────────────────────────

_TITLE_TAGS = ("h1", "h2", "h3", "h4")
_AUTHOR_KEYWORDS = ("author", "user", "username", "byline", "writer", "creator")
_PREVIEW_KEYWORDS = ("preview", "summary", "excerpt", "body", "description",
                     "snippet", "teaser")


def _first_selector(el: Any) -> str:
    """Render a minimal CSS selector for a BeautifulSoup element."""
    tag = el.name
    classes = _safe_class_tuple(el)
    return _build_selector(tag, classes) if classes else tag


def _has_keyword(el: Any, keywords: Tuple[str, ...]) -> bool:
    """True if any class/id/data-* attr contains any keyword (case-insensitive)."""
    hay: List[str] = []
    classes = el.get("class") or []
    if isinstance(classes, str):
        classes = classes.split()
    hay.extend(str(c).lower() for c in classes)
    if el.get("id"):
        hay.append(str(el["id"]).lower())
    for k, v in el.attrs.items():
        if k.startswith("data-") and isinstance(v, str):
            hay.append(v.lower())
    text = " ".join(hay)
    return any(kw in text for kw in keywords)


def extract_field_candidates(container_html: str) -> FieldCandidates:
    """Inspect one feed-item container and extract likely field selectors.

    The input is the raw HTML of ONE example container, not the full page.
    Returns :class:`FieldCandidates` with selectors that work inside the
    container scope (so they may repeat per-item in an ``items:`` block).
    """
    try:
        from bs4 import BeautifulSoup  # type: ignore[import]
    except ImportError:
        return FieldCandidates()

    if not container_html:
        return FieldCandidates()

    soup = BeautifulSoup(container_html, "html.parser")

    # ── title: first <h1>..<h4> or longest <a> ──
    title_sel: Optional[str] = None
    for ttag in _TITLE_TAGS:
        th = soup.find(ttag)
        if th:
            # Prefer inner <a> if it exists and carries a useful href
            a = th.find("a", href=True)
            title_sel = f"{_first_selector(th)} a" if a else _first_selector(th)
            break

    # ── url: title's anchor or the longest text anchor in container ──
    url_sel: Optional[str] = None
    anchors = [a for a in soup.find_all("a", href=True) if (a.get_text() or "").strip()]
    if anchors:
        anchors.sort(key=lambda a: len((a.get_text() or "").strip()), reverse=True)
        url_sel = _first_selector(anchors[0])
    if title_sel and not url_sel:
        url_sel = title_sel

    # ── author ──
    author_sel: Optional[str] = None
    for el in soup.find_all(True):
        if el.name in _FORBIDDEN_TAGS:
            continue
        if _has_keyword(el, _AUTHOR_KEYWORDS):
            author_sel = _first_selector(el)
            break

    # ── preview / summary ──
    preview_sel: Optional[str] = None
    for el in soup.find_all(True):
        if el.name in _FORBIDDEN_TAGS:
            continue
        if _has_keyword(el, _PREVIEW_KEYWORDS):
            preview_sel = _first_selector(el)
            break
    if preview_sel is None:
        # Fallback: first <p> with meaningful text
        for p in soup.find_all("p"):
            if len((p.get_text() or "").strip()) >= 40:
                preview_sel = _first_selector(p)
                break

    # ── published_at: first <time datetime="..."> ──
    published_sel: Optional[str] = None
    t = soup.find("time")
    if t and t.get("datetime"):
        published_sel = "time"

    return FieldCandidates(
        title=title_sel,
        url=url_sel,
        preview=preview_sel,
        author=author_sel,
        published_at=published_sel,
    )


# ─── Identifiers & recipe dict ────────────────────────────────────────────────

_ID_SANITIZE_RE = re.compile(r"[^a-z0-9_\-]+")


def infer_recipe_id(title: str, url: str) -> str:
    """Generate a lowercase id that passes ``validate_recipe``.

    Uses title when it starts with a letter; otherwise falls back to the
    hostname. Always returns something matching
    ``^[a-z][a-z0-9_\\-]*$``.
    """
    base = (title or "").strip().lower()
    base = _ID_SANITIZE_RE.sub("_", base).strip("_-")
    if not base or not base[0].isalpha():
        host = urlparse(url).netloc.lower()
        host = host.split(":")[0]
        if host.startswith("www."):
            host = host[4:]
        base = _ID_SANITIZE_RE.sub("_", host).strip("_-") or "recipe"
    if not base[0].isalpha():
        base = "r_" + base
    return base[:64]


def infer_channel_type(title: str, url: str) -> str:
    """Derive a stable ``channel_type`` from hostname.

    Examples
    --------
    >>> infer_channel_type("Habr", "https://habr.com/ru/feed")
    'habr_com'
    >>> infer_channel_type("", "https://news.ycombinator.com")
    'news_ycombinator_com'
    """
    host = urlparse(url).netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return "generic_web"
    slug = _ID_SANITIZE_RE.sub("_", host).strip("_-")
    return slug or "generic_web"


def build_recipe_draft(
    *,
    url: str,
    title: str,
    container: ContainerCandidate,
    fields: FieldCandidates,
    description: str = "",
    icon: str = "🌐",
    channel_type: Optional[str] = None,
    recipe_id: Optional[str] = None,
    max_items: int = 30,
    wait_timeout_ms: int = 15000,
) -> Dict[str, Any]:
    """Assemble a schema-valid recipe dict.

    Parameters
    ----------
    url : str
        The page URL to open in ``fetch_flow[0]``. Also used to derive
        ``base_url`` (scheme+host).
    title : str
        Human-readable recipe title.
    container, fields : ContainerCandidate, FieldCandidates
        Output of :func:`find_candidate_containers` and
        :func:`extract_field_candidates`.
    description, icon : optional metadata.
    channel_type, recipe_id : overrides — auto-derived from ``url``/``title``
        if omitted.

    Raises
    ------
    ValueError
        If the resulting recipe fails :func:`validate_recipe`.
    """
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid url: {url!r}")
    base_url = f"{parsed.scheme}://{parsed.netloc}"

    rid = recipe_id or infer_recipe_id(title, url)
    ctype = channel_type or infer_channel_type(title, url)

    items_block = fields.to_items_block()
    if "title" not in items_block and "url" not in items_block:
        # No recognisable fields → at minimum require the anchor text
        items_block = {
            "title": {"selector": "a", "attr": "text"},
            "url": {"selector": "a", "attr": "href"},
        }

    recipe: Dict[str, Any] = {
        "id": rid,
        "title": title.strip() or rid,
        "channel_type": ctype,
        "base_url": base_url,
        "version": "1",
        "icon": icon,
        "description": (description or "").strip() or f"Auto-generated recipe for {base_url}",
        "auth_flow": [],
        "fetch_flow": [
            {"type": "goto", "url": url},
            {
                "type": "wait_for",
                "selector": container.selector,
                "timeout_ms": wait_timeout_ms,
            },
            {
                "type": "extract_all",
                "selector": container.selector,
                "max_items": int(max_items),
                "output_key": "items",
                "items": items_block,
            },
        ],
        "execute_flow": [],
        "list_channels_flow": [],
    }

    ok, errors = validate_recipe(recipe)
    if not ok:
        raise ValueError(
            "Generated recipe failed validation:\n  " + "\n  ".join(errors)
        )
    return recipe


# ─── YAML rendering & persistence ─────────────────────────────────────────────

def render_recipe_yaml(recipe: Dict[str, Any]) -> str:
    """Render a recipe dict as YAML text (key-order preserved, safe dump).

    Raises ``ImportError`` if PyYAML is not installed.
    """
    import yaml  # type: ignore[import]

    # Keep insertion order stable; use block style; no anchors.
    return yaml.safe_dump(
        recipe,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    )


def save_recipe_to_extensions(
    recipe: Dict[str, Any],
    extensions_dir: Path,
    *,
    overwrite: bool = False,
) -> Path:
    """Write ``{recipe_id}.yaml`` into the extension recipes directory.

    Ensures the directory exists. Fails with ``FileExistsError`` if the file
    already exists and ``overwrite=False``.
    """
    rid = str(recipe.get("id") or "").strip()
    if not rid:
        raise ValueError("recipe has no id")

    ext_dir = Path(extensions_dir)
    ext_dir.mkdir(parents=True, exist_ok=True)

    target = ext_dir / f"{rid}.yaml"
    if target.exists() and not overwrite:
        raise FileExistsError(f"Recipe already exists: {target}")

    text = render_recipe_yaml(recipe)
    target.write_text(text, encoding="utf-8")
    return target
