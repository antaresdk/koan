"""
digest.py — режим дайджеста: периодическая сводка активности из всех источников.

Включает проверку подключённых сайтов (почта, соцсети) через браузер,
Telegram, RSS, задачи, размышления и активность пользователя.

Проверка и подключение к ресурсам делегируются ResourceConnector —
стандартизированному модулю проверки/авторизации.
"""

from logger import log, _safe_print
from ..constants import MODE_DIGEST, CHAIN_BALANCER
from action_executor import execute_action
from action_context import ActionContext


def _extract_domain_from_data(rd: dict) -> str:
    """Extract domain from resource data dict.

    Tries multiple strategies:
    1. Explicit ``domain`` field
    2. ``credential_service`` field (often contains domain like "vk.com")
    3. Parse hostname from ``url`` field
    4. Check nested ``data`` dict for the same fields

    Returns domain string or "".
    """
    # 1. Explicit domain
    domain = rd.get("domain", "")
    if domain:
        return domain

    # 2. credential_service (e.g. "vk.com", "mail.ru")
    cs = rd.get("credential_service", "")
    if cs:
        return cs

    # 3. Extract from url
    url = rd.get("url", "")
    if url:
        try:
            from urllib.parse import urlparse
            host = urlparse(url).hostname or ""
            # strip ONE common prefix to get base domain
            for prefix in ("www.", "e.", "mail.", "web."):
                if host.startswith(prefix):
                    host = host[len(prefix):]
                    break
            return host
        except Exception:
            pass

    # 4. Nested data dict (some entries have {"data": {"url": ..., "credential_service": ...}})
    nested = rd.get("data", None)
    if isinstance(nested, dict):
        return _extract_domain_from_data(nested)

    return ""


class DigestMixin:
    """Mixin: режим периодического дайджеста.

    Ресурсы (resources) — самостоятельная сущность, не принадлежащая дайджесту.
    Дайджест только читает resources и инициирует проверки.
    """

    def _digest_resolve_resource(self, resource_id: int) -> dict | None:
        """Получить данные ресурса по ID через ResourceConnector."""
        rc = getattr(self, '_resource_connector', None)
        if rc:
            return rc.resolve_resource(resource_id)
        return None

    def _digest_get_web_sources(self) -> list:
        """Получить список ресурсов для проверки в дайджесте.

        Читает resources напрямую (единый реестр ресурсов).
        Возвращает list[dict] с ключами:
          domain, inbox_url, label, requires_auth, credential_service, shared_auth_group
        """
        rc = getattr(self, '_resource_connector', None)
        if not rc:
            return []

        try:
            resources = rc.list_resources(enabled_only=True)
        except Exception as e:
            log.warn("digest", f"Ошибка чтения ресурсов: {e}")
            return []

        if not resources:
            return []

        sources = []
        for res in resources:
            inbox_url = res.get("inbox_url") or res.get("url", "")
            if not inbox_url:
                continue
            sources.append({
                "domain": res.get("domain", ""),
                "inbox_url": inbox_url,
                "label": res.get("label", res.get("domain", "")),
                "requires_auth": res.get("requires_auth", True),
                "credential_service": res.get("credential_service", res.get("domain", "")),
                "shared_auth_group": res.get("shared_auth_group", ""),
            })

        return sources

    def _digest_call_tool(self, tool_name: str, **kwargs) -> dict:
        """Безопасный вызов инструмента из дайджеста."""
        tm = getattr(self, '_tools_manager', None)
        if not tm:
            return {"success": False, "error": "tools_manager недоступен"}
        try:
            result = tm.call(tool_name, **kwargs)
            return result
        except Exception as e:
            log.warn("digest", f"Ошибка вызова {tool_name}: {e}")
            return {"success": False, "error": str(e)}

    def _digest_check_web_sources(self, digest_feed_eid: int = None) -> tuple[list, list]:
        """Проверить подключённые сайты через ResourceConnector.

        ResourceConnector выполняет ВСЮ работу самостоятельно:
        - Открытие в браузере → авторизация → скриншот → vision-распознавание
        - Возвращает ResourceCheckResult со скриншотами (в каждом есть description
          от vision LLM) и структурированным контентом (от extract_feed)

        Дайджест только форматирует готовые результаты.

        Returns:
            tuple: (lines, screenshots) — текстовые строки и список скриншотов.
        """
        lines = []
        screenshots = []

        rc = getattr(self, '_resource_connector', None)
        if not rc:
            log.warn("digest", "ResourceConnector недоступен")
            return lines, screenshots

        sources = self._digest_get_web_sources()
        if not sources:
            return lines, screenshots

        _safe_print(f"  \033[96m  🌐 Проверка {len(sources)} источников через ResourceConnector...\033[0m")

        # Set parent chain so resource_connector feed entries link back to this digest
        _digest_chain = (
            {"type": "feed", "id": digest_feed_eid, "title": "Дайджест"}
            if digest_feed_eid else CHAIN_BALANCER
        )
        rc.set_parent_chain(_digest_chain)

        # Делегируем ResourceConnector: check → connect → fetch → screenshot → vision
        results = rc.check_all_resources(
            sources,
            max_total_time=600,
            capture_screenshots=True,
            screenshot_dir="_digest")

        # Форматируем готовые результаты
        for result in results:
            label = result.label
            screenshots.extend(result.screenshots)

            if result.status.value == "no_credentials":
                continue

            if result.status.value == "error":
                if result.error == "interrupted":
                    lines.append("⏱ Проверка прервана")
                    break
                elif "лимит времени" in result.error:
                    lines.append(f"⏱ {result.error}")
                    break
                elif "login" in result.error.lower():
                    lines.append(f"🔒 {label}: {result.error}")
                else:
                    lines.append(f"⚠ {label}: {result.error}")
                _safe_print(f"  \033[91m    → {label}: {result.error[:60]}\033[0m")
                continue

            if result.status.value == "auth_required":
                lines.append(f"🔒 {label}: требуется авторизация")
                continue

            # ── Успешно: AVAILABLE или CONNECTED ──
            # Vision-описание (property ResourceCheckResult.vision_description)
            vision_text = result.vision_description

            # Структурированные данные из extract_feed
            feed_text = self._digest_format_extract_feed(result, label)

            if vision_text and feed_text:
                lines.append(f"📧 {label}:\n{vision_text}")
                if feed_text != vision_text:
                    lines.append(f"  📋 Структурированные данные:\n{feed_text}")
                _safe_print(f"  \033[92m    → {label}: ✓ (vision + extract_feed)\033[0m")
            elif vision_text:
                lines.append(f"📧 {label}:\n{vision_text}")
                _safe_print(f"  \033[92m    → {label}: ✓ (vision)\033[0m")
            elif feed_text:
                lines.append(feed_text)
                _safe_print(f"  \033[92m    → {label}: ✓ (extract_feed)\033[0m")
            else:
                lines.append(f"⚠ {label}: контент не распознан")
                _safe_print(f"  \033[93m    → {label}: пусто\033[0m")

        return lines, screenshots

    def _digest_format_extract_feed(self, result, label: str) -> str:
        """Форматировать структурированные данные из extract_feed.

        Используется как дополнение к vision-описанию, когда extract_feed
        вернул парсированные элементы (письма, посты и т.д.)

        Returns:
            Форматированная строка или пустая строка.
        """
        items = result.items
        content = result.content
        if not content:
            return ""

        navigation = content.get("navigation", [])
        page_info = content.get("page_info", {})

        # Навигация: разделы с непрочитанным
        nav_summary = ""
        if navigation:
            active_folders = []
            for nav in navigation:
                name = nav.get("text", "")
                count = nav.get("count", "")
                active = nav.get("active", False)
                if count and name:
                    active_folders.append(
                        f"{'→ ' if active else ''}{name} ({count})")
                elif active and name:
                    active_folders.append(f"→ {name}")
            if active_folders:
                nav_summary = "  Разделы: " + ", ".join(active_folders[:6])

        # Счётчик из заголовка
        title_count = page_info.get("counters", {}).get("title_count", 0)

        if items:
            unread_count = sum(1 for i in items if i.get("unread"))
            total_count = len(items)

            header = f"📧 {label}"
            if title_count:
                header += f" ({title_count} непрочит.)"
            elif unread_count:
                header += f" ({unread_count} непрочит. из {total_count})"
            else:
                header += f" ({total_count} элем.)"

            sorted_items = sorted(items, key=lambda i: (
                0 if i.get("unread") else 1,
            ))
            item_lines = []
            for item in sorted_items[:8]:
                mark = "●" if item.get("unread") else "○"
                author = item.get("author", "")[:30]
                subject = item.get("subject", "")[:50]
                time_str = item.get("time", "")
                preview = item.get("preview", "")[:40]

                parts = []
                if author:
                    parts.append(author)
                if subject:
                    parts.append(subject)
                elif preview:
                    parts.append(preview)
                if time_str:
                    parts.append(f"[{time_str}]")

                if parts:
                    item_lines.append(f"  {mark} {' — '.join(parts)}")

            result_text = header
            if item_lines:
                result_text += "\n" + "\n".join(item_lines)
            if nav_summary:
                result_text += "\n" + nav_summary
            return result_text

        elif navigation:
            result_text = f"📧 {label}: пусто или нет новых"
            if nav_summary:
                result_text += "\n" + nav_summary
            return result_text

        elif content.get("text"):
            text = content["text"]
            preview = text[:400].replace("\n", " ").strip()
            title = content.get("title", "")
            return f"📧 {label} ({title[:40]}): {preview}"

        return ""

    def _do_digest(self):
        """Собирает сводку из всех мониторов и сущностей за последний период.

        Периодический режим (DIGEST_INTERVAL циклов). Запрашивает данные
        из reflections, tasks, telegram_messages, knowledge_base, подключённых
        сайтов (почта, соцсети через браузер) и других сущностей,
        затем LLM генерирует структурированный дайджест.
        """
        if not self._ollama_url or not self._ollama_model:
            return
        if self._interrupted():
            return

        self._active = True
        self._current_mode = MODE_DIGEST

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print("  \033[96m📋 Дайджест: сбор данных...\033[0m\n")
        log.action("reflections", "Дайджест: старт")
        self._push_activity("digest_start", "📋 Сбор данных для дайджеста...")

        feed_entry = self._push_feed(
            "digest_live",
            "📋 Составляю дайджест...",
            "Сбор данных из всех источников",
            {"status": "processing"},
            source="digest_engine",
            chain=CHAIN_BALANCER,
        )
        feed_eid = feed_entry["id"] if feed_entry else None

        try:
            sections = []
            em = self._entity_manager

            # ── 1. Последние задачи (выполненные + провальные) ──
            if self._task_stack:
                done_tasks = self._task_stack.list_tasks(status="done")[-8:]
                failed_tasks = self._task_stack.list_tasks(status="failed")[-4:]
                pending_tasks = self._task_stack.list_tasks(status="pending")[:6]

                task_lines = []
                for t in done_tasks:
                    task_lines.append(f"✅ {t.get('title', '?')[:70]}")
                for t in failed_tasks:
                    task_lines.append(f"❌ {t.get('title', '?')[:70]}")
                for t in pending_tasks:
                    task_lines.append(f"⏳ {t.get('title', '?')[:70]}")
                if task_lines:
                    sections.append("**Задачи:**\n" + "\n".join(task_lines))

            # ── 2. Последние размышления ──
            if em:
                try:
                    refl = em.list_entries("reflections", limit=5,
                                           sort_by="created_at", sort_order="desc",
                                           fields=["*"])
                    refl_lines = []
                    for r in refl.get("items", []):
                        d = r.get("data", {})
                        thought = (d.get("thought") or d.get("title")
                                   or r.get("title", ""))[:120]
                        cat = d.get("category", r.get("category", ""))
                        if thought:
                            refl_lines.append(f"[{cat}] {thought}" if cat else thought)
                    if refl_lines:
                        sections.append("**Размышления:**\n" + "\n".join(refl_lines))
                except Exception:
                    pass

            # ── 3. Telegram сообщения (если есть entity type) ──
            if em:
                try:
                    tg_result = em.list_entries("telegram_messages", limit=10,
                                                sort_by="created_at", sort_order="desc",
                                                fields=["*"])
                    tg_entries = tg_result.get("items", [])
                    if tg_entries:
                        tg_lines = []
                        for e in tg_entries:
                            d = e.get("data", {})
                            sender = d.get("sender", "?")
                            text = d.get("text", "")[:100]
                            chat = d.get("chat", "")
                            tg_lines.append(f"[{chat}] {sender}: {text}")
                        sections.append("**Telegram:**\n" + "\n".join(tg_lines))
                except Exception:
                    pass

            # ── 4. Почта и соцсети (через браузер) ──
            web_lines = []
            web_screenshots = []
            if not self._interrupted():
                try:
                    _safe_print("  \033[96m  🌐 Проверка подключённых сайтов...\033[0m")
                    # Обновляем фид: начинаем проверку ресурсов
                    sources = self._digest_get_web_sources()
                    source_labels = [s.get("label", s.get("domain", "?")) for s in sources]
                    if feed_eid and sources:
                        self._update_feed(feed_eid,
                            body=(
                                f"🌐 Проверяю {len(sources)} источников:\n" +
                                "\n".join(f"• {lbl}" for lbl in source_labels)
                            ),
                            data={"status": "checking_resources",
                                  "sources": source_labels})
                    web_lines, web_screenshots = self._digest_check_web_sources(feed_eid)
                    if web_lines:
                        sections.append("**Почта и соцсети:**\n" + "\n".join(web_lines))
                    if web_screenshots:
                        _safe_print(f"  \033[90m  📸 Сделано {len(web_screenshots)} скриншотов\033[0m")
                    # Обновляем фид: результаты проверки ресурсов
                    if feed_eid and web_lines:
                        self._update_feed(feed_eid,
                            body=(
                                f"🌐 **Результаты проверки {len(sources)} источников:**\n" +
                                "\n".join(web_lines[:15]) +
                                "\n\n📊 Генерирую дайджест..."
                            ),
                            data={"status": "resources_checked",
                                  "web_results_count": len(web_lines)})
                except Exception as e:
                    log.warn("digest", f"Ошибка проверки веб-источников: {e}")

            # ── 5. Новые знания (knowledge_base) ──
            if em:
                try:
                    kb = em.list_entries("knowledge_base", limit=3,
                                         sort_by="created_at", sort_order="desc",
                                         fields=["*"])
                    kb_lines = []
                    for k in kb.get("items", []):
                        d = k.get("data", {})
                        title = (d.get("title") or d.get("name")
                                 or k.get("title", ""))[:80]
                        if title:
                            kb_lines.append(f"📚 {title}")
                    if kb_lines:
                        sections.append("**Новые знания:**\n" + "\n".join(kb_lines))
                except Exception:
                    pass

            # ── 6. Активность пользователя ──
            try:
                am = getattr(self, '_activity_monitor', None)
                if am and hasattr(am, 'get_activity_summary_text'):
                    activity_text = am.get_activity_summary_text()
                    if activity_text and len(activity_text) > 20:
                        sections.append(f"**Активность:**\n{activity_text[:400]}")
            except Exception:
                pass

            if not sections:
                _safe_print("  \033[90m  Нет данных для дайджеста\033[0m")
                if feed_eid:
                    self._update_feed(feed_eid,
                        type="digest_done",
                        title="📋 Дайджест: нет данных",
                        body="Источники пусты",
                        data={"status": "empty"})
                return

            if self._interrupted():
                return

            # ── 6. LLM генерирует сводку ──
            data_block = "\n\n".join(sections)
            from datetime import datetime as _dt
            period = _dt.now().strftime("%d.%m.%Y %H:%M")

            prompt = (
                f"Compose a brief structured digest for {period}.\n\n"
                f"DATA:\n{data_block}\n\n"
                f"Response format:\n"
                f"PERIOD: {period}\n"
                f"EMAIL AND SOCIAL MEDIA:"
                f" (brief summary — how many emails, who sent important ones,"
                f" key notifications, if any)\n"
                f"KEY EVENTS: (2-4 items, most important)\n"
                f"ACTIONS: (what needs attention or follow-up, if any)\n"
                f"MOOD: positive / neutral / tense\n"
                f"SUMMARY: (1-2 sentences of overall picture)\n"
            )
            system = (
                "You are Koan assistant. Create concise digests. "
                "Highlight the most important items. If there is email or social media data — "
                "briefly summarize: how many new emails, who sent important ones, "
                "key notifications."
            )

            _safe_print("  \033[96m📋 Generating digest...\033[0m")
            self._set_llm_context(system, prompt)
            ctx = ActionContext(
                system_prompt=system,
                user_prompt=prompt,
            )
            exec_result = execute_action(
                None, env=self, context=ctx,
                max_retries=0, log_prefix="digest")

            if exec_result.cancelled or not exec_result.response:
                return

            llm_result = exec_result.response

            # ── 7. Парсинг и сохранение ──
            key_events = []
            actions = []
            mood = "neutral"
            summary = ""

            for line in llm_result.splitlines():
                line = line.strip()
                ll = line.lower()
                if ll.startswith("ключевые события:") or ll.startswith("key events:"):
                    key_events.append(line.split(":", 1)[-1].strip())
                elif line.startswith("- ") and key_events and not actions:
                    key_events.append(line[2:])
                elif ll.startswith("действия:") or ll.startswith("actions:"):
                    actions.append(line.split(":", 1)[-1].strip())
                elif line.startswith("- ") and actions:
                    actions.append(line[2:])
                elif ll.startswith("настроение:") or ll.startswith("mood:"):
                    mood = line.split(":", 1)[-1].strip()
                elif ll.startswith("резюме:") or ll.startswith("summary:"):
                    summary = line.split(":", 1)[-1].strip()

            key_events = [e for e in key_events if e]
            actions = [a for a in actions if a]

            # Сохраняем в entity type 'digest'
            if em:
                try:
                    types = {t["type"] for t in em.list_types()}
                    if "digest" not in types:
                        em.create_type(
                            type_id="digest",
                            title="Digests",
                            description="Periodic Koan activity summaries",
                            icon="📋",
                            schema={
                                "period": "string",
                                "sources": "list",
                                "summary": "string",
                                "key_events": "list",
                                "action_items": "list",
                                "mood": "string",
                                "full_text": "string",
                                "screenshots": "list",
                            },
                        )
                    em.add_entry("digest",
                        title=f"Digest {period}",
                        description=summary or llm_result[:200],
                        data={
                            "period": period,
                            "sources": [s.split("**")[1] for s in sections
                                        if s.startswith("**") and ":**" in s],
                            "summary": summary or llm_result[:200],
                            "key_events": key_events,
                            "action_items": actions,
                            "mood": mood,
                            "full_text": llm_result[:2000],
                            "screenshots": [
                                {"path": s["path"],
                                 "label": s.get("label", ""),
                                 "description": s.get("description", "")}
                                for s in web_screenshots
                            ],
                        })
                except Exception as e:
                    log.warn("digest", f"Ошибка сохранения дайджеста: {e}")

            # ── 8. Формируем отображение для фида ──
            # Сначала сырые данные ресурсов (почта, соцсети), потом LLM-сводка
            display_parts = [f"📋 **Дайджест {period}**\n"]
            if web_lines:
                display_parts.append("**📧 Ресурсы:**\n" + "\n".join(web_lines))
            if web_screenshots:
                shot_labels = [s.get("label", "?") for s in web_screenshots]
                display_parts.append(
                    f"**📸 Скриншоты ({len(web_screenshots)}):** "
                    + ", ".join(shot_labels))
            display_parts.append(llm_result[:1500])
            display = "\n\n".join(display_parts)

            # Собираем названия проверенных источников
            source_names = [s.split("**")[1] for s in sections
                            if s.startswith("**") and ":**" in s]
            screenshot_paths = [s["path"] for s in web_screenshots]

            # Контексты скриншотов с описаниями от vision LLM
            shot_contexts = []
            for s in web_screenshots:
                desc = s.get("description", "") or s.get("label", "скриншот")
                shot_contexts.append({
                    "type": "screenshot",
                    "ref": s.get("path", ""),
                    "title": desc,
                })

            if feed_eid:
                self._update_feed(feed_eid,
                    type="digest_done",
                    title=f"📋 Дайджест {period}",
                    body=display,
                    data={"status": "done", "mood": mood,
                          "key_events": key_events[:3],
                          "period": period,
                          "sources": source_names,
                          "web_lines": web_lines[:20],
                          "screenshots": screenshot_paths},
                    contexts=shot_contexts if shot_contexts else None)

            _safe_print(f"  \033[92m✅ Дайджест составлен [{mood}]\033[0m")
            log.ok("reflections", f"Дайджест: {mood}, {len(key_events)} событий")
            self._push_activity("digest_done", f"Дайджест {period}")

        except Exception as e:
            log.warn("reflections", f"Ошибка дайджеста: {e}")
            if feed_eid:
                self._update_feed(feed_eid,
                    type="digest_done",
                    title="📋 Ошибка дайджеста",
                    body=str(e),
                    data={"status": "error"})
        finally:
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            self._active = False
            self._current_mode = None
