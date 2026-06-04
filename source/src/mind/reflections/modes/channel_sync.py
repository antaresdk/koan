"""
channel_sync.py — фоновый режим синхронизации messenger-каналов (M1.7).

Zapускает каждый зарегистрированный ``ChannelAdapter``:

  1. Берёт сохранённый cursor канала (``ChannelStore.get_cursor``).
  2. Вызывает ``adapter.fetch_events(cursor=..., limit=50)``.
  3. Сохраняет новые события как ``channel_message`` через
     ``ChannelStore.append_message()``.
  4. Обновляет cursor канала (``ChannelStore.set_cursor``).

Если в цикле пришло >0 входящих — формируется **LLM-саммари** всех
новых событий и постится одним системным сообщением (``direction="sys"``)
в канал ``koan:self`` (ленту Koan), чтобы пользователь получил короткий
обзор без открытия каждого канала.

Текущая архитектура: channel_sync зарегистрирован как periodic-режим
(как audit/digest, interval=6 + min_seconds=180) в StackManager.

.. TODO (M2+): Обсудить архитектуру запуска channel_sync.
   Основной fetch/save-цикл — чистая механика (не LLM). Варианты:
   A) Собственный asyncio-поллер вне reflections (ChannelSyncService), не мешающий циклу LLM.
      LLM-саммари тогда выносится в отдельнюю задачу (mode=reflect или channel_summarize).
   B) Оставить в reflections, но разделить на 2 фазы: fetch-фаза (без LLM) + summarize-фаза (с LLM).
   Выбор зависит от M3/M4: если каналов станет >10, periodic-подход станет узким.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List

from logger import log
from ..constants import CHAIN_BALANCER


# Лимиты на промпт/ответ LLM — чтобы саммари был компактным.
_MAX_EVENTS_PER_SUMMARY = 20
_MAX_EVENT_TEXT_CHARS = 400
_MAX_SUMMARY_CHARS = 800


def _event_text(ev: Dict[str, Any]) -> str:
    """Извлечь человеко-читаемый текст из события адаптера."""
    return (
        ev.get("body")
        or ev.get("text")
        or ev.get("subject")
        or ""
    )


def _event_sender(ev: Dict[str, Any]) -> str:
    return ev.get("from") or ev.get("sender") or ""


def _contains_ci(haystack: str, needle: str) -> bool:
    return bool(needle) and needle.lower() in haystack.lower()


class ChannelSyncMixin:
    """Mixin: опрос channel-адаптеров + LLM-саммари входящих.

    Ожидает от хост-класса: ``channel_registry``, ``channel_store``,
    стандартные atributes рефлекшн-движка (``_interrupted``,
    ``_activate_mode_provider``, ``_restore_default_provider``,
    ``_push_feed``, ``_call_ollama_interruptible``).
    """

    MODE = "channel_sync"

    # ────────────────────────────────────────
    #  Public handler (dispatched by ModeRegistry)
    # ────────────────────────────────────────

    def _do_channel_sync(self) -> None:
        if self._interrupted():
            return

        registry = getattr(self, "channel_registry", None)
        store = getattr(self, "channel_store", None)
        if registry is None or store is None or len(registry) == 0:
            return

        self._active = True
        self._current_mode = self.MODE

        # Активируем назначенную пользователем модель (может отличаться от дефолта).
        switched = self._activate_mode_provider(self.MODE)

        summary_pool: List[Dict[str, Any]] = []
        per_channel: Dict[str, int] = {}

        try:
            for key in registry.list():
                if self._interrupted():
                    break
                if key == "koan:self":
                    # koan:self — это наша лента, её мы не опрашиваем
                    # (внутренняя логика агента живёт отдельно).
                    continue

                adapter = registry.resolve(key)
                if adapter is None or not hasattr(adapter, "fetch_events"):
                    continue

                saved = self._sync_channel(adapter, key, store, summary_pool)
                if saved > 0:
                    per_channel[key] = saved

            total_new = sum(per_channel.values())

            if total_new > 0:
                # 1. Пушим фид-запись о синке.
                if hasattr(self, "_push_feed"):
                    self._push_feed(
                        "channel_sync_done",
                        f"📬 Синхронизация каналов: +{total_new}",
                        ", ".join(f"{k}: {n}" for k, n in per_channel.items()),
                        {"new_events": total_new, "channels": per_channel},
                        source="channel_sync",
                        chain=CHAIN_BALANCER,
                    )

                # 2. Делаем LLM-саммари и пишем в koan:self как sys-сообщение.
                if summary_pool and not self._interrupted():
                    self._post_summary(store, summary_pool, per_channel)
        finally:
            if switched:
                self._restore_default_provider()
            self._active = False

    # ────────────────────────────────────────
    #  Internals
    # ────────────────────────────────────────

    def _sync_channel(
        self,
        adapter: Any,
        channel_key: str,
        store: Any,
        summary_pool: List[Dict[str, Any]],
    ) -> int:
        """Опросить один адаптер, сохранить события. Вернуть кол-во новых."""
        try:
            cursor = store.get_cursor(channel_key)
            result = adapter.fetch_events(cursor=cursor, limit=50)
        except Exception as e:  # noqa: BLE001
            log.warn("channel_sync", f"{channel_key}: fetch_events failed: {e}")
            return 0

        events = list(getattr(result, "events", None) or [])
        if not events:
            return 0

        # Узнаём существующие подканалы (если есть) — для роутинга сообщений
        # из generic_web и других адаптеров с _recipe_key/sub_channel hint.
        sub_keys: set = set()
        try:
            for sub in (store.list_subchannels(parent_channel_key=channel_key) or []):
                sk = (sub.get("data") or {}).get("channel_key") or ""
                if sk:
                    sub_keys.add(sk)
        except Exception:
            pass

        def _route(ev: Dict[str, Any]) -> str:
            """Determine target channel_key for an event.

            generic_web events carry ``_recipe_key`` (e.g. "main_chat") that we
            map to ``{root}:{recipe_key}`` if such subchannel exists.
            """
            hint = (ev.get("sub_channel_key")
                    or ev.get("_recipe_key")
                    or ev.get("folder")
                    or "")
            if not hint:
                return channel_key
            candidate = f"{channel_key}:{hint}"
            if candidate in sub_keys:
                return candidate
            if hint in sub_keys:
                return hint
            return channel_key

        saved = 0
        watch_rules = self._load_watch_rules(channel_key)
        for ev in events:
            if self._interrupted():
                break
            text = _event_text(ev)
            sender = _event_sender(ev)
            external_id = str(ev.get("uid") or ev.get("id") or "")
            target_key = _route(ev)
            try:
                r = store.append_message(
                    channel_key=target_key,
                    text=text,
                    sender=sender,
                    direction="in",
                    external_id=external_id,
                    metadata={
                        "subject": ev.get("subject", ""),
                        "folder":  ev.get("folder", ""),
                        "raw":     ev,
                    },
                )
            except Exception as e:  # noqa: BLE001
                log.warn("channel_sync", f"{target_key}: append_message failed: {e}")
                continue

            if r.get("success") and not r.get("duplicate"):
                saved += 1
                if len(summary_pool) < _MAX_EVENTS_PER_SUMMARY:
                    summary_pool.append({
                        "channel":  target_key,
                        "sender":   sender,
                        "subject":  ev.get("subject", ""),
                        "text":     text[:_MAX_EVENT_TEXT_CHARS],
                    })
                if watch_rules:
                    self._apply_watch_rules(channel_key, ev, watch_rules, store)

        # Обновляем cursor канала (даже если saved==0, но next_cursor продвинулся).
        next_cursor = str(getattr(result, "next_cursor", "") or "")
        if next_cursor:
            try:
                store.set_cursor(channel_key, next_cursor)
            except Exception as e:  # noqa: BLE001
                log.warn("channel_sync", f"{channel_key}: set_cursor failed: {e}")

        return saved

    def _load_watch_rules(self, channel_key: str) -> List[Dict[str, Any]]:
        entity_manager = getattr(self, "entity_manager", None) or getattr(self, "entity_store", None)
        if entity_manager is None or not hasattr(entity_manager, "has_type"):
            return []
        try:
            if not entity_manager.has_type("subchannel_watch"):
                return []
            result = entity_manager.list_entries("subchannel_watch", fields=["*"])
        except Exception:
            return []

        rules: List[Dict[str, Any]] = []
        for item in result.get("items", []):
            data = dict(item.get("data") or {})
            if str(data.get("channel_key") or "").strip().lower() != channel_key.lower():
                continue
            if data.get("enabled", True) is False:
                continue
            rules.append(item)
        return rules

    def _watch_matches(self, ev: Dict[str, Any], rule: Dict[str, Any]) -> bool:
        data = dict(rule.get("data") or {})
        user_pattern = str(data.get("user_pattern") or "").strip()
        keyword_pattern = str(data.get("keyword_pattern") or "").strip()
        if not user_pattern and not keyword_pattern:
            return False

        sender = " ".join(
            str(ev.get(name) or "")
            for name in ("from", "sender", "author", "user", "username")
        ).strip()
        if user_pattern and not _contains_ci(sender, user_pattern):
            return False

        fields = data.get("match_fields") or ["body", "text", "subject", "title", "comment"]
        if isinstance(fields, str):
            fields = [part.strip() for part in fields.split(",") if part.strip()]
        searchable = []
        for field in fields:
            if field == "raw":
                searchable.append(str(ev))
            else:
                searchable.append(str(ev.get(field) or ""))
        text = "\n".join(searchable)
        if keyword_pattern and not _contains_ci(text, keyword_pattern):
            return False
        return True

    def _apply_watch_rules(
        self,
        channel_key: str,
        ev: Dict[str, Any],
        watch_rules: List[Dict[str, Any]],
        store: Any,
    ) -> None:
        entity_manager = getattr(self, "entity_manager", None) or getattr(self, "entity_store", None)
        if entity_manager is None:
            return

        sender = _event_sender(ev)
        preview = (_event_text(ev) or ev.get("subject") or "")[:160]
        for rule in watch_rules:
            if not self._watch_matches(ev, rule):
                continue

            data = dict(rule.get("data") or {})
            data["hits_count"] = int(data.get("hits_count", 0) or 0) + 1
            data["last_hit_at"] = int(time.time())
            data["last_hit_preview"] = preview
            try:
                entity_manager.update_entry("subchannel_watch", int(rule.get("id") or 0), data=data)
            except Exception as e:  # noqa: BLE001
                log.warn("channel_sync", f"watch update failed for {rule.get('id')}: {e}")

            title = str(rule.get("title") or "Watch hit")
            body = f"[{channel_key}] {sender or '?'}: {preview}"
            if hasattr(self, "_push_feed"):
                self._push_feed(
                    "channel_watch_hit",
                    f"👁 {title}",
                    body,
                    {
                        "channel_key": channel_key,
                        "rule_id": rule.get("id"),
                        "sender": sender,
                        "preview": preview,
                    },
                    source="channel_sync",
                    chain=CHAIN_BALANCER,
                )
            if store.get_channel("koan:self"):
                try:
                    store.append_message(
                        channel_key="koan:self",
                        text=f"👁 {title}\n\n{body}",
                        sender="koan",
                        direction="sys",
                        metadata={
                            "kind": "channel_watch_hit",
                            "channel_key": channel_key,
                            "rule_id": rule.get("id"),
                        },
                        mark_unread=False,
                    )
                except Exception as e:  # noqa: BLE001
                    log.warn("channel_sync", f"watch append failed: {e}")

    def _build_summary_prompt(
        self,
        events: List[Dict[str, Any]],
        per_channel: Dict[str, int],
    ) -> str:
        """Сформировать prompt для LLM-саммари входящих."""
        lines = ["Ниже список новых входящих сообщений по messenger-каналам."]
        lines.append(
            f"Каналов с новыми событиями: {len(per_channel)}, "
            f"всего событий: {sum(per_channel.values())}."
        )
        lines.append("")
        for ev in events:
            sender = (ev.get("sender") or "").strip() or "?"
            subject = (ev.get("subject") or "").strip()
            text = (ev.get("text") or "").strip().replace("\n", " ")
            head = f"[{ev['channel']}] {sender}"
            if subject:
                head += f" — {subject}"
            lines.append(f"{head}: {text[:200]}")
        lines.append("")
        lines.append(
            "Составь очень краткую сводку (2–5 строк) того, что важного "
            "пришло. Не перечисляй всё — выдели приоритетное. Пиши по-русски, "
            "без преамбул."
        )
        return "\n".join(lines)

    def _post_summary(
        self,
        store: Any,
        events: List[Dict[str, Any]],
        per_channel: Dict[str, int],
    ) -> None:
        """Запросить LLM саммари и записать его в koan:self как sys-сообщение."""
        if not hasattr(self, "_call_ollama_interruptible"):
            return

        # Убедимся, что канал koan:self существует (иначе append_message вернёт ошибку).
        if not store.get_channel("koan:self"):
            return

        prompt = self._build_summary_prompt(events, per_channel)
        system = (
            "Ты — Koan. Твоя роль сейчас: очень кратко резюмировать "
            "новые входящие из messenger-каналов (email/чаты/ресурсы)."
        )
        try:
            response = self._call_ollama_interruptible(prompt, system=system)
        except Exception as e:  # noqa: BLE001
            log.warn("channel_sync", f"summary LLM failed: {e}")
            return

        text = (response or "").strip()
        if not text:
            return
        text = text[:_MAX_SUMMARY_CHARS]

        header = (
            f"📬 {len(per_channel)} канал(ов), {sum(per_channel.values())} событий · "
            f"{time.strftime('%H:%M')}"
        )
        body = f"{header}\n\n{text}"

        try:
            store.append_message(
                channel_key="koan:self",
                text=body,
                sender="koan",
                direction="sys",
                metadata={
                    "kind": "channel_sync_summary",
                    "counts": per_channel,
                },
                mark_unread=False,
            )
        except Exception as e:  # noqa: BLE001
            log.warn("channel_sync", f"append summary failed: {e}")
