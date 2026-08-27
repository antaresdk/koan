"""
recipe_builder.py — M4.4: build Generic Web recipes from live URLs.

Reads pending ``recipe_request`` entries, fetches the target page via the
``web_browser`` plugin, runs DOM heuristics to identify feed containers and
per-item fields, assembles a schema-valid recipe and writes it to the
extension recipes directory (``build/projects/_plugins/recipes/``).

State machine of a single ``recipe_request`` entry::

    pending  ──► building  ──► done     (recipe_path + recipe_id set)
                  │
                  └──► failed           (data.error set, feed event)

The mode is dispatched by the mode registry via
``RecipeBuilderMixin._do_recipe_builder`` (programmatic executor) and is
triggered when ``recipe_request`` contains pending entries.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from logger import log
from recipe_builder import (
    build_recipe_draft,
    extract_field_candidates,
    find_candidate_containers,
    infer_channel_type,
    infer_recipe_id,
    save_recipe_to_extensions,
)

from ..constants import CHAIN_BALANCER


# ── Settings ──────────────────────────────────────────────────────────────

MAX_REQUESTS_PER_CYCLE = 3        # batch cap per mode invocation
FETCH_TIMEOUT_SEC = 45            # browser open timeout
MAX_HTML_BYTES = 2_000_000        # 2 MiB safety cap on DOM snapshot
# Tier 2 #13: stuck recovery. If a request stays in status=building longer than
# this, we mark it failed so the engine doesn't leave it dangling forever
# (e.g. when the LLM/browser hung mid-fetch). 5 minutes is well above the
# 45-second FETCH_TIMEOUT_SEC + DOM heuristics + recipe save round-trip.
STUCK_BUILDING_TIMEOUT_SEC = 300


def _pending_recipe_requests_count(em) -> int:
    """Count ``recipe_request`` entries in status=pending.

    Returns 0 if EntityManager or type is unavailable (keeps engine loops
    resilient during startup/migrations).
    """
    if em is None or not em.has_type("recipe_request"):
        return 0
    try:
        result = em.list_entries("recipe_request", fields=["*"], limit=200)
    except Exception:
        return 0
    count = 0
    for item in result.get("items", []):
        status = (item.get("data") or {}).get("status") or "pending"
        if status == "pending":
            count += 1
    return count


class RecipeBuilderMixin:
    """Mixin: auto-build Generic Web recipes from user-submitted URLs (M4.4)."""

    # Public helper exported for engine.py `pending_fn` wiring.
    def _pending_recipe_requests_count(self) -> int:
        return _pending_recipe_requests_count(getattr(self, "_entity_manager", None))

    def _do_recipe_builder(self) -> None:
        """Process up to ``MAX_REQUESTS_PER_CYCLE`` pending recipe requests."""
        em = getattr(self, "_entity_manager", None)
        if em is None:
            log.warn("recipe_builder", "EntityManager недоступен")
            return
        if not em.has_type("recipe_request"):
            return

        try:
            listing = em.list_entries("recipe_request",
                                      fields=["*"], limit=200)
        except Exception as exc:
            log.warn("recipe_builder",
                     f"Ошибка чтения recipe_request: {exc}")
            return

        pending: List[Dict[str, Any]] = [
            it for it in listing.get("items", [])
            if ((it.get("data") or {}).get("status") or "pending") == "pending"
        ]

        # Tier 2 #13: rescue stuck `building` entries so they don't block forever.
        self._recipe_recover_stuck(listing.get("items", []))

        if not pending:
            return

        log.action("recipe_builder",
                   f"🧪 Обработка {min(len(pending), MAX_REQUESTS_PER_CYCLE)} "
                   f"заявок на рецепты (всего ожидает: {len(pending)})")

        for item in pending[:MAX_REQUESTS_PER_CYCLE]:
            if self._interrupted():
                break
            self._process_recipe_request(item)

    # ── Single-request processing ──────────────────────────────────────

    def _process_recipe_request(self, item: Dict[str, Any]) -> None:
        entry_id = item.get("id")
        data = dict(item.get("data") or {})
        url = (data.get("url") or "").strip()
        title_hint = (data.get("title_hint") or item.get("title") or "").strip()
        icon = (data.get("icon") or "🌐").strip() or "🌐"

        if not url:
            self._recipe_mark_failed(entry_id, data, "Отсутствует URL")
            return

        # Mark as building ─ short status update so the feed/UI reflects progress
        self._recipe_update_status(
            entry_id, data,  # type: ignore[arg-type]
            status="building",
            building_started_at=datetime.now().isoformat(timespec="seconds"),
        )

        # ── 1. Fetch HTML via web_browser plugin ──
        html = self._fetch_html_via_browser(url)
        if not html:
            self._recipe_mark_failed(entry_id, data,
                                     "Не удалось получить HTML страницы")
            return

        if len(html) > MAX_HTML_BYTES:
            html = html[:MAX_HTML_BYTES]

        # ── 2. DOM heuristics ──
        candidates = find_candidate_containers(html)
        if not candidates:
            self._recipe_mark_failed(
                entry_id, data,
                "Не найдено повторяющихся контейнеров на странице")
            return
        container = candidates[0]

        # Isolate a single container's HTML for field extraction
        sample_html = self._first_container_html(html, container.selector) or ""
        fields = extract_field_candidates(sample_html)

        # ── 3. Build draft recipe ──
        try:
            recipe = build_recipe_draft(
                url=url,
                title=title_hint or infer_channel_type(title_hint, url).replace("_", " ").title(),
                container=container,
                fields=fields,
                icon=icon,
                recipe_id=data.get("recipe_id") or infer_recipe_id(title_hint, url),
                channel_type=data.get("channel_type") or infer_channel_type(title_hint, url),
            )
        except ValueError as exc:
            self._recipe_mark_failed(entry_id, data, str(exc))
            return

        # ── 4. Save to extensions dir ──
        ext_dir = self._resolve_recipes_dir()
        try:
            path = save_recipe_to_extensions(recipe, ext_dir, overwrite=True)
        except Exception as exc:
            self._recipe_mark_failed(entry_id, data,
                                     f"Не удалось сохранить рецепт: {exc}")
            return

        # ── 5. Mark done + feed event ──
        self._recipe_update_status(
            entry_id, data,  # type: ignore[arg-type]
            status="done",
            recipe_id=recipe["id"],
            recipe_path=str(path),
            channel_type=recipe["channel_type"],
        )
        self._push_recipe_feed_event(
            event_type="recipe_request_done",
            body=(f"Создан рецепт `{recipe['id']}` "
                  f"({len(candidates)} кандидат(ов) контейнера)"),
            data={
                "recipe_id":    recipe["id"],
                "recipe_path":  str(path),
                "channel_type": recipe["channel_type"],
                "url":          url,
                "container":    container.selector,
            },
        )
        log.action("recipe_builder",
                   f"✅ Рецепт {recipe['id']} сохранён: {path}")

    # ── Browser fetch helpers ─────────────────────────────────────────

    def _fetch_html_via_browser(self, url: str) -> Optional[str]:
        """Open ``url`` in Playwright and return the full document HTML."""
        tm = getattr(self, "_tools_manager", None)
        if tm is None:
            log.warn("recipe_builder", "tools_manager недоступен")
            return None

        try:
            opened = tm.call("web_browser", action="open", url=url,
                             timeout=FETCH_TIMEOUT_SEC, headless=True)
        except Exception as exc:
            log.warn("recipe_builder", f"open {url} failed: {exc}")
            return None

        if not (opened and opened.get("success")):
            return None

        # Try extracting the live DOM (post-hydration)
        try:
            result = tm.call(
                "web_browser",
                action="evaluate",
                script="document.documentElement.outerHTML",
            )
        except Exception as exc:
            log.warn("recipe_builder", f"evaluate failed: {exc}")
            return None

        if not result or not result.get("success"):
            return None

        html = result.get("result") or result.get("value") or ""
        if isinstance(html, (bytes, bytearray)):
            try:
                html = html.decode("utf-8", errors="replace")
            except Exception:
                html = ""
        return html if isinstance(html, str) else None

    @staticmethod
    def _first_container_html(html: str, selector: str) -> Optional[str]:
        """Return outerHTML of the FIRST element matching ``selector``."""
        if not html or not selector:
            return None
        try:
            from bs4 import BeautifulSoup  # type: ignore[import]
        except ImportError:
            return None
        try:
            soup = BeautifulSoup(html, "html.parser")
            el = soup.select_one(selector)
        except Exception:
            return None
        return str(el) if el is not None else None

    # ── Persistence helpers ────────────────────────────────────────────

    def _resolve_recipes_dir(self) -> Path:
        """Return the directory where extension recipes are written.

        Preference order:
            1. ``self._data_root / "_plugins" / "recipes"`` (if data_root set)
            2. ``./build/projects/_plugins/recipes`` (developer layout)
            3. ``./recipes`` (last-resort local fallback)
        """
        data_root = getattr(self, "_data_root", None) or \
                    getattr(getattr(self, "_tools_manager", None), "workspace", None)
        if data_root:
            base = Path(data_root) / "_plugins" / "recipes"
            return base

        # Developer layout fallback
        dev = Path("build/projects/_plugins/recipes")
        if dev.parent.exists():
            return dev

        return Path("recipes")

    def _recipe_recover_stuck(self, items: List[Dict[str, Any]]) -> None:
        """Tier 2 #13: mark `status=building` items older than the timeout as failed.

        Looks at ``data.building_started_at`` (ISO string written when we flip
        a request to ``building``). If the timestamp is missing or unparseable,
        we use ``data.updated_at`` as a fallback. Anything older than
        ``STUCK_BUILDING_TIMEOUT_SEC`` is marked failed so the engine can
        re-process or surface the problem.
        """
        now = datetime.now()
        for it in items:
            data = it.get("data") or {}
            if (data.get("status") or "pending") != "building":
                continue
            ts_raw = data.get("building_started_at") or data.get("updated_at")
            if not ts_raw:
                continue
            try:
                ts = datetime.fromisoformat(str(ts_raw))
            except (TypeError, ValueError):
                continue
            if (now - ts).total_seconds() < STUCK_BUILDING_TIMEOUT_SEC:
                continue
            entry_id = it.get("id")
            log.warn(
                "recipe_builder",
                f"⏱ stuck request {entry_id} (building since {ts_raw}) → failed",
            )
            self._recipe_mark_failed(
                entry_id, dict(data),
                f"timeout: stuck in 'building' > {STUCK_BUILDING_TIMEOUT_SEC}s",
            )

    def _recipe_update_status(self, entry_id: int, data: Dict[str, Any],
                              **updates: Any) -> None:
        """Merge ``updates`` into ``data`` and persist via EntityManager."""
        em = self._entity_manager
        merged = dict(data)
        merged.update(updates)
        merged["updated_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            em.update_entry("recipe_request", entry_id, data=merged)
        except Exception as exc:
            log.warn("recipe_builder",
                     f"update_entry({entry_id}) failed: {exc}")

    def _recipe_mark_failed(self, entry_id: Optional[int],
                            data: Dict[str, Any], error: str) -> None:
        """Mark a request as failed and push a feed event."""
        log.warn("recipe_builder", f"✗ request {entry_id} failed: {error}")
        if entry_id is not None:
            self._recipe_update_status(entry_id, data,
                                       status="failed", error=error)
        self._push_recipe_feed_event(
            event_type="recipe_request_failed",
            body=f"Ошибка построения рецепта: {error}",
            data={"url": data.get("url", ""), "error": error},
        )

    def _push_recipe_feed_event(self, *, event_type: str, body: str,
                                data: Dict[str, Any]) -> None:
        fm = getattr(self, "_feed_manager", None)
        if fm is None:
            return
        try:
            fm.add_entry(
                source="recipe_builder",
                event_type=event_type,
                body=body,
                chain=CHAIN_BALANCER,
                data=data,
            )
        except Exception as exc:
            log.warn("recipe_builder", f"feed.add_entry failed: {exc}")
