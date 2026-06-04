"""
CopilotQueueMixin — Copilot queue management and task pipeline.

Extracted from reflections/engine.py to reduce file size.
Mixed into KoanReflections via MRO.
"""

import threading
from pathlib import Path

from logger import log
from .constants import MODE_REBALANCE


class CopilotQueueMixin:
    """Copilot queue: routing, enqueueing, completion, context gathering."""

    _SKIP_MODE_COOLDOWN_MODES = frozenset({
        "audit",
        "channel_sync",
        "device_patterns",
        "housekeep",
        "knowledge_process",
        "resource_learn",
        "strategy",
    })
    _SKIP_MODE_RESULT_MARKERS = (
        "нечего делать",
        "nothing to do",
        "очередь пуста",
        "queue is empty",
        "пропущено",
        '"status": "skipped"',
        '"status":"skipped"',
        '"status": "noop"',
        '"status":"noop"',
    )

    _COPILOT_SCHEMA_REPAIR_RETRIES = 2

    #  Copilot Queue — задания для Copilot (MCP)
    # ═══════════════════════════════════════════

    def _mirror_llm_action(self, *, mode: str, source: str, title: str,
                          body: str = "", goal: str = "",
                          status: str = "done", data: dict = None):
        """Зеркало завершённого/живого LLM-действия в entity llm_actions.

        Для трассировки событий, которые не идут через Action class
        (mode_completed/koan_response/digest_done/rebalance_done и др.).
        legacy_feed_managed=True → FeedProjection не дублирует карточку.

        Returns:
            ActionHandle или None.
        """
        try:
            tools = getattr(self, "_tools_manager", None) or getattr(self, "tools", None)
            runner = getattr(tools, "action_runner", None) if tools else None
            if runner is None:
                return None
            handle = runner.start(
                mode=mode, kind="text", source=source,
                goal=(goal or title or "")[:200],
                title=(title or "")[:120],
                model="Copilot (VS Code)",
            )
            try:
                runner._update_data(handle, {"legacy_feed_managed": True,
                                             **(data or {})})
            except Exception:
                pass
            if status == "done":
                handle.mark_executing()
                handle.complete(body_final=body or "")
            elif status == "executing":
                handle.mark_executing()
                if body:
                    handle.append_body(body)
            return handle
        except Exception:
            return None

    def is_copilot_routed(self, mode: str) -> bool:
        """Проверить, маршрутизируется ли режим через Copilot."""
        return self._balancer.copilot_modes.get(mode, False)

    @property
    def copilot_modes(self) -> dict:
        return self._balancer.copilot_modes

    def set_copilot_modes(self, mapping: dict):
        """Установить маршрутизацию режимов через Copilot."""
        valid_modes = {"reflect", "task", "review", "context_process",
                       "housekeep", "audit", "rebalance", "learn",
                       "research", "strategy", "monitor",
                       "digest", "knowledge_process", "self_review",
                       "chat",
                       # Periodic/system modes — также маршрутизируемы
                       "channel_sync", "device_patterns",
                       "device_learn", "resource_learn",
                       "resource_graph_task", "recipe_builder",
                       "goals_planner"}
        clean = {k: bool(v) for k, v in mapping.items() if k in valid_modes}
        # Убираем False-значения
        clean = {k: v for k, v in clean.items() if v}
        self._balancer.copilot_modes = clean
        self._balancer.save()
        log.action("reflections",
                   f"Copilot routing обновлён: {list(clean.keys()) or 'выключен'}")

    @property
    def copilot_auto_bridge(self) -> bool:
        return bool(getattr(self._balancer, "copilot_auto_bridge", False))

    def set_copilot_auto_bridge(self, enabled: bool, cooldown: int = None):
        """Включить/выключить авто-пинг Copilot Bridge при появлении задач.

        Когда True — после copilot_queue_add Koan сам шлёт сообщение
        в VS Code Copilot Chat: 'обработай очередь'.
        Cooldown ограничивает частоту пингов (default 120c).
        """
        self._balancer.copilot_auto_bridge = bool(enabled)
        if isinstance(cooldown, int) and cooldown > 0:
            self._balancer.copilot_auto_bridge_cooldown = max(30, min(3600, cooldown))
        self._balancer.save()
        log.action("reflections",
                   f"Copilot auto-bridge: {'ON' if enabled else 'OFF'} "
                   f"(cooldown={self._balancer.copilot_auto_bridge_cooldown}s)")

    def _copilot_bridge_ping(self, *, mode: str, title: str):
        """Разбудить Copilot через VS Code, чтобы он обработал очередь.

        Дебаунс: один пинг не чаще раза в cooldown секунд.
        Запускается в daemon-потоке (бридж блокирующий, ждёт ответа).
        """
        if not self.copilot_auto_bridge:
            return
        import time as _t
        now = _t.monotonic()
        last = getattr(self, "_copilot_bridge_last_ping", 0.0)
        cd = int(getattr(self._balancer, "copilot_auto_bridge_cooldown", 120))
        if now - last < cd:
            return
        # Не пинговать если бридж уже работает
        if getattr(self, "_copilot_bridge_in_flight", False):
            return
        tools = getattr(self, "_tools_manager", None) or getattr(self, "tools", None)
        if tools is None:
            return

        self._copilot_bridge_last_ping = now
        self._copilot_bridge_in_flight = True

        def _ping_worker():
            try:
                # Считаем сколько pending в очереди — для информативности
                with self._copilot_queue_lock:
                    pending = sum(
                        1 for it in self._copilot_queue
                        if it.get("status") == "pending"
                    )
                msg = (
                    f"В очереди {pending} заданий ({mode}: {title[:60]}). "
                    "Вызови koan_copilot_queue() и обработай по pipeline для "
                    "каждого режима. Закрывай через koan_copilot_complete(id, result)."
                )
                tools.call(
                    "plugin:copilot_bridge",
                    action="send",
                    message=msg,
                    timeout=600,
                    poll_interval=15,
                )
            except Exception as e:
                log.warn("reflections", f"copilot_bridge ping worker: {e}")
            finally:
                self._copilot_bridge_in_flight = False

        try:
            t = threading.Thread(
                target=_ping_worker, daemon=True,
                name="copilot-bridge-ping",
            )
            t.start()
            log.action("reflections", f"🪄 Copilot bridge ping → {mode}")
        except Exception as e:
            self._copilot_bridge_in_flight = False
            log.warn("reflections", f"copilot_bridge ping spawn: {e}")

    # ════════════════════════════════════════════════════════════════
    #  Empty-description guard
    # ════════════════════════════════════════════════════════════════
    def _generate_queue_description(self, *, mode: str, title: str,
                                    context: dict) -> str:
        """Synchronously generate a 1-2 sentence description for a queue item.

        Делегирует на общий хелпер `description_generator.generate_description`
        — тот же код используется в Stack.add() и других местах.
        Возвращает "" если LLM недоступен / пользовательский чат активен /
        поток прерван.
        """
        # Не дёргаем LLM если идёт пользовательский чат — занят GPU
        if getattr(self, "_chat_active", False):
            return ""
        # Не дёргаем LLM если поток прерван
        try:
            if self._interrupted():
                return ""
        except Exception:
            pass
        # Если сам режим маршрутизирован через Copilot, локальная background
        # LLM не должна "прорываться" только ради генерации description.
        try:
            if self.is_copilot_routed(mode):
                log.data(
                    "reflections",
                    "skip_local_description_llm",
                    f"Mode {mode} routed to Copilot — skip local description generation",
                )
                return ""
        except Exception:
            pass
        mode_llm = getattr(self, "call_mode_llm", None)
        if mode_llm is None:
            return ""
        try:
            from description_generator import generate_description
        except Exception as e:
            log.warn("reflections",
                     f"_generate_queue_description: import error: {e}")
            return ""
        try:
            return generate_description(
                mode=mode, title=title, context=context,
                llm_call=lambda prompt, system=None: mode_llm(mode, prompt, system=system),
                max_chars=300,
            )
        except Exception as e:
            log.warn("reflections",
                     f"_generate_queue_description: {e}")
            return ""

    def copilot_queue_add(self, mode: str, title: str, description: str = "",
                          context: dict = None):
        """Добавить задание в очередь для Copilot (с дедупликацией).

        Atomic: dedup check + max-per-mode cap + append in single lock.

        Empty-description guard: если description пуст и нет
        pre_collected_data в context — пытаемся синхронно сгенерировать
        описание через LLM. Если не удаётся (LLM недоступен/занят/idle
        активного чата) — возвращаем None, не помещая в очередь. Описание
        всегда должно быть осмысленным — пустые элементы не нужны нигде.
        """
        import uuid
        from datetime import datetime, timezone

        # ── Guard: пустое описание не должно попадать в очередь ─────────
        description = (description or "").strip()
        ctx = context or {}
        if ctx.get("item_id") and not ctx.get("entity_id"):
            ctx = dict(ctx)
            ctx["entity_id"] = ctx.get("item_id")
        # Признак того, что у элемента уже есть полезные данные
        has_pre_collected = bool(
            ctx.get("pre_collected_web_lines")
            or ctx.get("pre_collected_screenshots")
            or ctx.get("pre_collected_data")
        )
        if not description and not has_pre_collected:
            try:
                generated = self._generate_queue_description(
                    mode=mode, title=title, context=ctx,
                )
            except Exception as e:
                log.warn("reflections",
                         f"copilot_queue_add: description gen error: {e}")
                generated = None
            if generated:
                description = generated.strip()
                log.action("reflections",
                           f"📝 Auto-generated description for [{mode}] "
                           f"{title[:40]}: {description[:60]}")
            else:
                log.warn("reflections",
                         f"copilot_queue_add SKIP: empty description "
                         f"[{mode}] {title[:60]} — нечего исполнять")
                return None

        with self._copilot_queue_lock:
            # ── Dedup: не добавлять если уже есть pending с тем же mode+title ──
            for existing in self._copilot_queue:
                if (existing["status"] == "pending"
                        and existing["mode"] == mode
                        and existing["title"] == title):
                    log.data("reflections", "copilot_dedup",
                             f"[{mode}] {title[:50]}")
                    return existing  # уже в очереди

            # ── Cooldown после complete: не воссоздавать тот же пункт сразу ──
            # Default 600с (10 мин), для review/task — длиннее, чтобы Koan
            # не бомбил Copilot одной и той же задачей. Конфигурируется
            # через self._completion_cooldown_seconds.
            try:
                import time as _t
                recent = self._completion_cooldowns.get((mode, title))
                if recent:
                    elapsed = _t.time() - recent
                    overrides = getattr(self, "_completion_cooldown_overrides", {})
                    cd = overrides.get((mode, title),
                                       self._completion_cooldown_seconds)
                    if elapsed < cd:
                        # Rate-limit log: 1 message per (mode,title) per 60s
                        last_log = getattr(self, "_completion_cooldown_log", {})
                        now = _t.time()
                        log_key = (mode, title)
                        if now - last_log.get(log_key, 0) > 60:
                            log.data("reflections", "copilot_cooldown",
                                     f"[{mode}] {title[:50]} "
                                     f"({int(cd - elapsed)}s left)")
                            last_log[log_key] = now
                            self._completion_cooldown_log = last_log
                        return None
            except AttributeError:
                pass

            # ── Max queue size per mode ──
            max_per_mode = 10 if mode == "chat" else 3
            mode_pending = sum(1 for it in self._copilot_queue
                               if it["mode"] == mode
                               and it["status"] == "pending")
            if mode_pending >= max_per_mode:
                log.data("reflections", "copilot_full",
                         f"[{mode}]: {mode_pending} pending")
                return None

            item = {
                "id": str(uuid.uuid4())[:8],
                "mode": mode,
                "title": title,
                "description": description,
                "context": ctx,
                "status": "pending",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self._copilot_queue.append(item)

        # Outside lock: logging + feed + persistence
        log.action("reflections",
                   f"🔄 Background queue +1: [{mode}] {title[:60]}")
        self._copilot_queue_save()

        # Системное событие планировщика — не LLM-действие.
        # Идёт через единый toast-канал, а не как карточка фида.
        try:
            from notifier import notify_user
            notify_user(
                "info",
                f"🔄 В очередь: {mode}",
                title[:120],
            )
        except Exception:
            pass

        # ── Авто-пинг Copilot Bridge ─────────────────────────────
        # Если включён авто-бридж — будим Copilot, чтобы он сам
        # тянул очередь. Дебаунс по cooldown в _copilot_bridge_ping().
        try:
            self._copilot_bridge_ping(mode=mode, title=title)
        except Exception as e:
            log.warn("reflections", f"copilot_bridge_ping failed: {e}")
        return item

    def copilot_queue_list(self) -> list:
        """Получить список заданий для Copilot."""
        with self._copilot_queue_lock:
            return list(self._copilot_queue)

    @staticmethod
    def _coerce_queue_entity_id(raw) -> int | None:
        if raw is None or isinstance(raw, bool):
            return None
        if isinstance(raw, int):
            return raw
        try:
            text = str(raw).strip()
        except Exception:
            return None
        if not text:
            return None
        try:
            return int(text)
        except (TypeError, ValueError):
            return None

    def _copilot_queue_matches_id(self, item: dict, raw_id: str) -> bool:
        if str(item.get("id", "")) == str(raw_id):
            return True
        wanted = self._coerce_queue_entity_id(raw_id)
        if wanted is None:
            return False
        ctx = item.get("context", {})
        if not isinstance(ctx, dict):
            return False
        for candidate in (ctx.get("entity_id"), ctx.get("item_id")):
            if self._coerce_queue_entity_id(candidate) == wanted:
                return True
        return False

    def _should_set_skip_mode_cooldown(self, mode: str, result: str) -> bool:
        if mode not in self._SKIP_MODE_COOLDOWN_MODES:
            return False
        text = (result or "").strip().lower()
        if not text or text.startswith(("blocked:", "rejected:")):
            return False
        return any(marker in text for marker in self._SKIP_MODE_RESULT_MARKERS)

    def copilot_chat_register_waiter(self, item_id: str) -> threading.Event:
        """Register a waiter for copilot chat response.

        Returns threading.Event that will be set when copilot_queue_complete
        is called for this item_id. The GUI SSE handler blocks on this event
        to stream the response back to the user.
        """
        evt = threading.Event()
        self._copilot_chat_waiters[item_id] = evt
        return evt

    def copilot_chat_get_result(self, item_id: str) -> str:
        """Get and consume the result for a copilot chat waiter.

        Call after the Event is set. Cleans up waiter state.
        """
        result = self._copilot_chat_results.pop(item_id, "")
        self._copilot_chat_waiters.pop(item_id, None)
        return result

    _COPILOT_QUEUE_FILE = "_copilot_queue.json"

    def _copilot_queue_save(self):
        """Persist copilot queue to disk (survives restart)."""
        import json as _json
        try:
            path = Path(self.workspace) / self._COPILOT_QUEUE_FILE
            with self._copilot_queue_lock:
                data = list(self._copilot_queue)
            path.write_text(_json.dumps(data, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        except Exception as exc:
            log.error("reflections", f"copilot_queue_save error: {exc}")

    _COPILOT_QUEUE_TTL_HOURS = 12  # Auto-expire items older than this
    _COMPLETION_COOLDOWNS_FILE = "_copilot_cooldowns.json"

    def _completion_cooldowns_save(self):
        """Persist (mode,title) cooldown timestamps so they survive restart."""
        import json as _json
        try:
            path = Path(self.workspace) / self._COMPLETION_COOLDOWNS_FILE
            overrides = getattr(self, "_completion_cooldown_overrides", {})
            data = [{"mode": k[0], "title": k[1], "ts": v,
                     "cd": overrides.get(k)}
                    for k, v in self._completion_cooldowns.items()]
            path.write_text(_json.dumps(data, ensure_ascii=False),
                            encoding="utf-8")
        except Exception as exc:
            log.error("reflections", f"cooldowns_save error: {exc}")

    def _completion_cooldowns_load(self):
        """Load cooldown timestamps from disk; drop entries older than 2× cooldown."""
        import json as _json
        import time as _t
        try:
            path = Path(self.workspace) / self._COMPLETION_COOLDOWNS_FILE
            if not path.exists():
                return
            data = _json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return
            now = _t.time()
            cd_default = getattr(self, "_completion_cooldown_seconds", 600)
            widest = max(cd_default, 24 * 3600) * 2
            stale_before = now - widest
            restored = 0
            if not hasattr(self, "_completion_cooldown_overrides"):
                self._completion_cooldown_overrides = {}
            for it in data:
                if not isinstance(it, dict):
                    continue
                ts = float(it.get("ts", 0))
                # Use per-key cd if present to decide stale
                cd_key = it.get("cd")
                cd_eff = float(cd_key) if cd_key else cd_default
                if ts < (now - cd_eff * 2):
                    continue
                key = (it.get("mode", ""), it.get("title", ""))
                self._completion_cooldowns[key] = ts
                if cd_key:
                    self._completion_cooldown_overrides[key] = float(cd_key)
                restored += 1
            if restored:
                log.ok("reflections",
                       f"Cooldowns restored: {restored} entries")
        except Exception as exc:
            log.error("reflections", f"cooldowns_load error: {exc}")

    def _copilot_queue_load(self):
        """Load copilot queue from disk on startup."""
        import json as _json
        try:
            path = Path(self.workspace) / self._COPILOT_QUEUE_FILE
            if path.exists():
                data = _json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    from datetime import datetime, timezone
                    _now = datetime.now(timezone.utc)
                    # Restore pending + recover in_progress (crashed mid-processing)
                    # Also expire items older than TTL to prevent stale accumulation
                    restorable = []
                    recovered = 0
                    expired = 0
                    for it in data:
                        if not isinstance(it, dict):
                            continue
                        status = it.get("status", "")
                        if status not in ("pending", "in_progress"):
                            continue
                        # TTL check: expire items older than _COPILOT_QUEUE_TTL_HOURS
                        created = it.get("created_at", "")
                        if created:
                            try:
                                _ct = datetime.fromisoformat(created)
                                _age_h = (_now - _ct).total_seconds() / 3600
                                if _age_h > self._COPILOT_QUEUE_TTL_HOURS:
                                    expired += 1
                                    continue
                            except (ValueError, TypeError):
                                pass
                        if status == "in_progress":
                            it["status"] = "pending"
                            recovered += 1
                        restorable.append(it)
                    with self._copilot_queue_lock:
                        self._copilot_queue = restorable
                    if restorable or expired:
                        parts = [f"{len(restorable)} items"]
                        if recovered:
                            parts.append(f"{recovered} recovered from in_progress")
                        if expired:
                            parts.append(f"{expired} expired (>{self._COPILOT_QUEUE_TTL_HOURS}h)")
                        log.ok("reflections",
                               f"Copilot queue restored: {', '.join(parts)}")
        except Exception as exc:
            log.error("reflections", f"copilot_queue_load error: {exc}")

    @staticmethod
    def _parse_copilot_result_json(result):
        """Parse JSON or extract the first JSON object from text."""
        import json as _json
        import re

        if isinstance(result, (dict, list)):
            return result

        text = str(result or "").strip()
        if not text:
            return None

        try:
            return _json.loads(text)
        except (ValueError, TypeError):
            pass

        match = re.search(r'```json\s*({.*?})\s*```', text, re.DOTALL)
        if match:
            try:
                return _json.loads(match.group(1))
            except (ValueError, TypeError):
                pass

        for start in range(len(text)):
            if text[start] != '{':
                continue
            for end in range(len(text), start, -1):
                if text[end - 1] != '}':
                    continue
                try:
                    return _json.loads(text[start:end])
                except (ValueError, TypeError):
                    continue
        return None

    @staticmethod
    def _schema_field_optional(root_data, schema_value) -> bool:
        if not isinstance(schema_value, str):
            return False
        text = schema_value.lower()
        if "или пусто" in text or "or empty" in text:
            return True
        if "если approved" in text:
            verdict = ""
            if isinstance(root_data, dict):
                verdict = str(root_data.get("verdict", "")).strip().lower()
            return verdict != "approved"
        return False

    @staticmethod
    def _schema_enum_values(schema_value):
        import re

        if not isinstance(schema_value, str) or "|" not in schema_value:
            return None
        parts = [part.strip() for part in schema_value.split("|") if part.strip()]
        if len(parts) < 2:
            return None
        if not all(re.fullmatch(r"[\w-]+", part, re.UNICODE) for part in parts):
            return None
        return parts

    def _validate_against_schema(self, data, schema, *, path: str = "$",
                                 root_data=None) -> list[str]:
        """Validate data against a lightweight example-based output schema."""
        errors: list[str] = []
        root = data if root_data is None else root_data

        if isinstance(schema, dict):
            if not isinstance(data, dict):
                return [f"{path}: expected object"]
            for key, subschema in schema.items():
                next_path = f"{path}.{key}"
                if key not in data:
                    if self._schema_field_optional(root, subschema):
                        continue
                    errors.append(f"{next_path}: missing")
                    continue
                errors.extend(self._validate_against_schema(
                    data[key], subschema, path=next_path, root_data=root,
                ))
            return errors

        if isinstance(schema, list):
            if not isinstance(data, list):
                return [f"{path}: expected array"]
            if schema:
                item_schema = schema[0]
                for index, item in enumerate(data[:5]):
                    errors.extend(self._validate_against_schema(
                        item, item_schema,
                        path=f"{path}[{index}]",
                        root_data=root,
                    ))
            return errors

        if isinstance(schema, bool):
            if not isinstance(data, bool):
                return [f"{path}: expected boolean"]
            return errors

        if isinstance(schema, int) and not isinstance(schema, bool):
            if isinstance(data, bool) or not isinstance(data, int):
                return [f"{path}: expected integer"]
            return errors

        if isinstance(schema, float):
            if isinstance(data, bool) or not isinstance(data, (int, float)):
                return [f"{path}: expected number"]
            return errors

        if isinstance(schema, str):
            if not isinstance(data, str):
                return [f"{path}: expected string"]
            enum_values = self._schema_enum_values(schema)
            if enum_values and data not in enum_values:
                return [f"{path}: expected one of {', '.join(enum_values)}"]
            return errors

        return errors

    def _repair_copilot_result_to_schema(self, *, mode: str, result: str,
                                         schema, errors: list[str]) -> str | None:
        """Ask the configured mode LLM to repair malformed structured output."""
        system = (
            "You repair Koan background JSON results. "
            "Return ONLY valid JSON, without markdown fences or commentary."
        )
        try:
            import json as _json
            schema_text = _json.dumps(schema, ensure_ascii=False, indent=2)
        except Exception:
            schema_text = str(schema)

        error_lines = "\n".join(f"- {err}" for err in errors[:20])
        prompt = (
            "Исправь JSON-ответ под output_schema.\n"
            f"Режим: {mode or 'task'}\n\n"
            f"Output schema:\n{schema_text}\n\n"
            f"Ошибки валидации:\n{error_lines}\n\n"
            f"Исходный ответ:\n{result}\n\n"
            "Верни только исправленный JSON. Сохрани исходный смысл, "
            "исправь только структуру, типы и обязательные поля."
        )
        try:
            return self.call_mode_llm(mode or "task", prompt, system=system)
        except Exception as exc:
            log.warn("reflections",
                     f"copilot schema repair failed [{mode or 'task'}]: {exc}")
            return None

    def _normalize_copilot_result(self, item: dict, result: str) -> str:
        """Validate structured Copilot output and repair it when needed."""
        import json as _json

        ctx = item.get("context", {}) if isinstance(item, dict) else {}
        schema = ctx.get("output_schema") if isinstance(ctx, dict) else None
        if not schema or not result:
            return result

        parsed = self._parse_copilot_result_json(result)
        errors = (["$: invalid JSON"] if parsed is None
                  else self._validate_against_schema(parsed, schema))
        if not errors:
            return result

        mode = str(item.get("mode", "") or "")
        current_result = result
        for attempt in range(1, self._COPILOT_SCHEMA_REPAIR_RETRIES + 1):
            repaired = self._repair_copilot_result_to_schema(
                mode=mode,
                result=current_result,
                schema=schema,
                errors=errors,
            )
            if not repaired:
                break
            current_result = str(repaired)
            parsed = self._parse_copilot_result_json(current_result)
            errors = (["$: invalid JSON"] if parsed is None
                      else self._validate_against_schema(parsed, schema))
            if not errors:
                log.ok("reflections",
                       f"copilot schema repaired [{mode}] in {attempt} attempt(s)")
                return _json.dumps(parsed, ensure_ascii=False)

        log.warn("reflections",
                 f"copilot schema still invalid [{mode}]: {'; '.join(errors[:5])}")
        return result

    def copilot_queue_complete(self, item_id: str, result: str = "") -> dict:
        """Завершить задание из очереди Copilot.

        result может быть plain text или JSON с полями:
        - reflections: [{title, description, category, quality}]  (для reflect)
        - verdict: approved/rejected  (для review)
        - task_title, task_description  (для review→task)
        - implemented_files: [path, ...]  (для task)
        - tests_passed: bool  (для task)
        """
        # Pop item under lock (fast), do expensive work outside
        completed = None
        with self._copilot_queue_lock:
            for i, item in enumerate(self._copilot_queue):
                if self._copilot_queue_matches_id(item, item_id):
                    completed = self._copilot_queue.pop(i)
                    completed["status"] = "completed"
                    completed["result"] = result
                    break

        if completed is None:
            return {"ok": False, "error": f"Item {item_id} not found"}

        # Save immediately after pop — prevents data loss on crash
        # (post-processing below may create entities/reviews that would
        #  duplicate on restart if save happened later)
        self._copilot_queue_save()

        result = self._normalize_copilot_result(completed, result)
        completed["result"] = result

        # Mark cooldown for this (mode, title) so Koan does not
        # immediately re-enqueue the same item before user/Copilot
        # has a chance to act on the result. Cooldown trimmed to keep
        # the dict bounded (drop entries older than 2× cooldown).
        # Long-cooldown signals: result starts with "Blocked:" or
        # "Rejected:" → use 24h to suppress regenerated readiness/system
        # tasks that need user input.
        try:
            import time as _t
            cd_default = getattr(self, "_completion_cooldown_seconds", 600)
            cd_long = 24 * 3600  # 24h for blocked/rejected
            _r = (result or "").lstrip().lower()
            cd = cd_long if _r.startswith(("blocked:", "rejected:")) else cd_default
            now = _t.time()
            self._completion_cooldowns[(completed["mode"], completed["title"])] = now
            if self._should_set_skip_mode_cooldown(completed["mode"], result):
                self._skip_mode_cooldowns[completed["mode"]] = now
            # Per-key TTL: stash effective cd alongside ts when long
            if cd != cd_default:
                if not hasattr(self, "_completion_cooldown_overrides"):
                    self._completion_cooldown_overrides = {}
                self._completion_cooldown_overrides[
                    (completed["mode"], completed["title"])] = cd
            # GC: drop stale entries (use widest possible window)
            widest = max(cd_default, cd_long) * 2
            stale_before = now - widest
            for k in [k for k, v in self._completion_cooldowns.items()
                      if v < stale_before]:
                self._completion_cooldowns.pop(k, None)
                if hasattr(self, "_completion_cooldown_overrides"):
                    self._completion_cooldown_overrides.pop(k, None)
            self._completion_cooldowns_save()
        except Exception:
            pass

        # Everything below is outside the lock — no deadlock risk
        self._balancer.tick(completed["mode"])
        log.ok("reflections",
               f"✅ Background completed: [{completed['mode']}] "
               f"{completed['title'][:40]}")
        if self._feed:
            try:
                # Extract human-readable summary from JSON result
                _feed_body = completed["title"]
                _feed_data = {"mode": completed["mode"],
                              "queue_id": item_id}
                if result:
                    try:
                        import json as _jj
                        _rd = _jj.loads(result)
                        if isinstance(_rd, dict):
                            # Build rich body from structured result
                            _body_parts = []
                            _summary = (_rd.get("summary")
                                        or _rd.get("reason")
                                        or _rd.get("topic")
                                        or "")
                            if _summary:
                                _body_parts.append(_summary)
                            if _rd.get("verdict"):
                                _feed_data["verdict"] = _rd["verdict"]
                                _body_parts.append(f"**Вердикт:** {_rd['verdict']}")
                            if _rd.get("implemented_files"):
                                _feed_data["files"] = _rd["implemented_files"][:5]
                                _body_parts.append("**Файлы:** " + ", ".join(
                                    f"`{f}`" for f in _rd["implemented_files"][:5]))
                            if _rd.get("tests_passed") is not None:
                                _body_parts.append(
                                    "✅ Тесты пройдены" if _rd["tests_passed"]
                                    else "❌ Тесты не пройдены")
                            if _rd.get("reflections"):
                                _body_parts.append(f"**Рефлексий:** {len(_rd['reflections'])}")
                            if _rd.get("key_facts"):
                                _body_parts.append("**Факты:** " + "; ".join(
                                    _rd["key_facts"][:3]))
                            if _rd.get("period"):
                                _feed_data["period"] = _rd["period"]
                            if _rd.get("web_results"):
                                _body_parts.append("\n".join(
                                    str(r) for r in _rd["web_results"][:5]))
                            if _rd.get("action_items"):
                                _body_parts.append("**Действия:** " + "; ".join(
                                    str(a) for a in _rd["action_items"][:3]))
                            _feed_body = "\n".join(_body_parts) if _body_parts else completed["title"]
                        else:
                            # Non-dict JSON (e.g. array) — use title, not raw JSON
                            _feed_body = completed["title"]
                    except (ValueError, TypeError):
                        _feed_body = result[:300]
                _feed_data["context_length"] = len(completed.get("description", ""))
                _feed_data["result_length"] = len(result) if result else 0
                self._push_feed(
                    event_type="mode_completed",
                    title=f"✅ Завершено: {completed['mode']}",
                    body=_feed_body,
                    data=_feed_data,
                    source="background")
                self._mirror_llm_action(
                    mode=completed["mode"], source="background",
                    title=f"✅ Завершено: {completed['mode']}",
                    body=_feed_body, status="done",
                    data={"queue_item_id": completed.get("id", "")})
            except Exception:
                pass
        # ── Chat waiter: если GUI ждёт ответ — уведомляем через Event ──
        _chat_waiter_notified = False
        if completed["mode"] == "chat":
            waiter = self._copilot_chat_waiters.get(item_id)
            if waiter:
                self._copilot_chat_results[item_id] = result
                waiter.set()
                _chat_waiter_notified = True
                log.ok("reflections",
                       f"Chat waiter notified for {item_id}")

        # Post-completion: создание follow-up сущностей
        # Skip _copilot_post_chat if GUI waiter is handling the response
        if _chat_waiter_notified:
            # Waiter will push koan_response to feed itself
            pass
        else:
            self._copilot_post_complete(completed, result)
        return {"ok": True, "item": completed}

    def _copilot_post_complete(self, item: dict, result: str):
        """Пост-обработка завершённого Copilot задания.

        Парсит structured JSON из result и создаёт follow-up сущности
        для поддержания целостности пайплайна reflect→review→task.
        """
        mode = item.get("mode", "")

        # Парсим JSON из result (если есть)
        parsed = self._parse_copilot_result_json(result) or {}

        if not parsed:
            return  # Plain text result — нечего обрабатывать

        # Audit fix (2026-04-20): replaced if/elif chain with dispatch table.
        _POST_HANDLERS: dict = {
            "reflect":  lambda: self._copilot_post_reflect(parsed),
            "review":   lambda: self._copilot_post_review(parsed, item),
            "task":     lambda: self._copilot_post_task(parsed, item),
            "chat":     lambda: self._copilot_post_chat(parsed or result, item),
            "digest":   lambda: self._copilot_post_digest(parsed or result, item),
            "rebalance": lambda: self._copilot_post_rebalance(parsed or result, item),
        }
        handler = _POST_HANDLERS.get(mode)
        if handler is None:
            return
        try:
            handler()
        except Exception as exc:
            log.error("reflections",
                      f"Post-complete error [{mode}]: {exc}")

    def _copilot_post_chat(self, data, item: dict):
        """Обработка ответа Copilot на чат-сообщение.

        Пушит ответ в фид как koan_response + SSE feed_new для обновления GUI.
        """
        # Extract response text
        if isinstance(data, dict):
            response = (data.get("response", "")
                        or data.get("text", "")
                        or data.get("answer", "")
                        or data.get("summary", ""))
        else:
            response = str(data) if data else ""

        if not response or not response.strip():
            response = "⚠️ Нет ответа от LLM."

        if self._feed:
            _title = response.replace("\n", " ").strip()
            if len(_title) > 120:
                _title = _title[:120] + "…"
            self._push_feed(
                event_type="koan_response",
                title=_title,
                body=response,
                data={"source_client": "external_llm"},
                source="koan",
            )
            self._mirror_llm_action(
                mode="chat", source="koan", title=_title,
                body=response, status="done")
        log.ok("reflections", "Chat response pushed to feed")

    def _copilot_post_digest(self, data, item: dict):
        """Обработка дайджеста от Copilot — сохранение в entity + feed.

        Использует pre-collected данные из context, если они есть, но умеет
        сохранять digest и без локального pre-check.
        """
        from datetime import datetime as _dt
        period = _dt.now().strftime("%d.%m.%Y %H:%M")

        if isinstance(data, dict):
            summary = data.get("summary", "")
            key_events = data.get("key_events", [])
            action_items = data.get("action_items", [])
            mood = data.get("mood", "neutral")
            web_results = data.get("web_results", [])
            period = data.get("period", period)
        else:
            summary = str(data)[:500] if data else ""
            key_events = []
            action_items = []
            mood = "neutral"
            web_results = []

        # Extract pre-collected data from queue item context
        ctx = item.get("context", {})
        pre_web_lines = ctx.get("pre_collected_web_lines", [])
        pre_screenshots = ctx.get("pre_collected_screenshots", [])

        # Merge pre-collected web_lines into web_results if copilot didn't provide
        if pre_web_lines and not web_results:
            web_results = pre_web_lines

        screenshot_paths = [s.get("path", "") for s in pre_screenshots if s.get("path")]

        # Save to digest entity
        em = self._entity_manager
        if em:
            try:
                types = {t["type"] for t in em.list_types()}
                if "digest" not in types:
                    em.create_type(
                        type_id="digest",
                        title="Digests",
                        description="Periodic Koan activity summaries",
                        icon="📋",
                    )
                em.add_entry("digest",
                    title=f"Digest {period}",
                    description=summary[:200] or "Автоматический дайджест",
                    data={
                        "period": period,
                        "summary": summary,
                        "key_events": key_events,
                        "action_items": action_items,
                        "mood": mood,
                        "web_results": web_results,
                        "screenshots": pre_screenshots,
                        "source": "background",
                    })
                log.ok("reflections", f"Digest saved: {period}")
            except Exception as exc:
                log.warn("reflections", f"Digest save error: {exc}")

        # Push to feed
        if self._feed:
            display_parts = [f"📋 **Дайджест {period}**"]
            if web_results:
                display_parts.append("**📧 Ресурсы:**\n" +
                                     "\n".join(web_results[:15]))
            if key_events:
                display_parts.append("**Ключевые события:**\n" +
                                     "\n".join(f"• {e}" for e in key_events[:5]))
            if action_items:
                display_parts.append("**Действия:**\n" +
                                     "\n".join(f"• {a}" for a in action_items[:5]))
            if summary:
                display_parts.append(f"**Резюме:** {summary}")

            # Screenshot contexts for feed card
            shot_contexts = []
            for s in pre_screenshots:
                desc = s.get("description", "") or s.get("label", "скриншот")
                shot_contexts.append({
                    "type": "screenshot",
                    "ref": s.get("path", ""),
                    "title": desc,
                })

            self._push_feed(
                event_type="digest_done",
                title=f"📋 Дайджест {period}",
                body="\n\n".join(display_parts),
                data={"status": "done", "mood": mood,
                      "key_events": key_events[:3],
                      "period": period,
                      "web_lines": web_results[:20],
                      "screenshots": screenshot_paths,
                      "source": "background"},
                source="digest_engine",
                contexts=shot_contexts if shot_contexts else None,
            )
            self._mirror_llm_action(
                mode="digest", source="digest_engine",
                title=f"📋 Дайджест {period}",
                body="\n\n".join(display_parts), status="done",
                data={"period": period, "mood": mood})

    def _copilot_post_reflect(self, data: dict):
        """Сохранить рефлексии от Copilot и создать ревью."""
        reflections = data.get("reflections", [])
        if not reflections or not self._entity_manager:
            return

        for refl in reflections[:5]:  # max 5 за раз
            title = refl.get("title", "")
            if not title:
                continue
            desc = refl.get("description", "")
            cat = refl.get("category", "автоанализ")
            quality = refl.get("quality", "normal")
            proposed_task = refl.get("proposed_task", "")

            # Сохраняем как reflection entity
            entry = self._entity_manager.add_entry(
                "reflections", title, desc,
                data={
                    "category": cat,
                    "quality": quality,
                    "source": "background",
                    "review_status": "pending_review",
                    "proposed_task": proposed_task,
                })
            if not entry or not entry.get("success"):
                continue

            entry_id = entry.get("entry", {}).get("id")
            log.ok("reflections",
                   f"💭 Reflection saved: {title[:50]} (id={entry_id})")

            # Создаём ревью (если review не маршрутизирован в Copilot,
            # иначе оно вернётся обратно в очередь — это нормально)
            if self._review_manager and entry_id:
                try:
                    self._review_manager.create_review(
                        review_type="reflection_review",
                        target_id=entry_id,
                        target_type="reflection",
                        title=f"Ревью рефлексии: {title[:60]}",
                        description=desc,
                        extra_data={
                            "category": cat,
                            "quality": quality,
                            "proposed_task": proposed_task,
                        })
                except Exception:
                    pass

    # ═══════════════════════════════════════════
    #  Task complexity scoring
    # ═══════════════════════════════════════════

    # Keywords that indicate high-complexity tasks
    _COMPLEXITY_HIGH_KEYWORDS = [
        "multi-file", "multiple files", "refactor", "migration", "migrate",
        "redesign", "rewrite", "architecture", "cross-module", "cross-cutting",
        "external api", "api call", "api integration", "oauth", "authentication",
        "playwright", "browser automation", "websocket", "async",
        "database schema", "schema migration", "orm",
    ]
    _COMPLEXITY_MEDIUM_KEYWORDS = [
        "new method", "new function", "new class", "add module",
        "implement", "create plugin", "add feature", "extend",
        "test coverage", "error handling", "retry logic",
        "caching", "cache", "optimization", "performance",
    ]
    _COMPLEXITY_LOW_KEYWORDS = [
        "config", "configuration", "constant", "rename", "typo",
        "comment", "docstring", "log message", "label", "icon",
        "default value", "parameter", "flag", "toggle",
    ]

    def _score_task_complexity(self, title: str, description: str = "") -> str:
        """Score task complexity based on text analysis.

        Returns: 'high', 'medium', or 'low'.

        High = likely requires multi-file changes, external APIs, or heavy code gen.
        Medium = new functions/classes, moderate changes.
        Low = config tweaks, renames, simple additions.
        """
        text = f"{title} {description}".lower()

        high_hits = sum(1 for kw in self._COMPLEXITY_HIGH_KEYWORDS if kw in text)
        medium_hits = sum(1 for kw in self._COMPLEXITY_MEDIUM_KEYWORDS if kw in text)
        low_hits = sum(1 for kw in self._COMPLEXITY_LOW_KEYWORDS if kw in text)

        # Heuristic: long descriptions tend to be more complex
        desc_len = len(description)
        if desc_len > 500:
            high_hits += 1
        elif desc_len > 200:
            medium_hits += 1

        # Multiple file mentions (path-like patterns)
        import re
        file_mentions = len(re.findall(
            r'(?:source/|build/|mind/|api/|modes/|tools/|gui/)\S+\.py', text))
        if file_mentions >= 3:
            high_hits += 2
        elif file_mentions >= 2:
            high_hits += 1

        if high_hits >= 2:
            return "high"
        elif high_hits == 1 and medium_hits >= 1:
            return "high"
        elif medium_hits >= 2 or high_hits == 1:
            return "medium"
        elif low_hits >= 1:
            return "low"
        else:
            return "medium"  # Default for ambiguous tasks

    def _adjust_task_for_complexity(self, title: str, description: str,
                                    priority: str = "normal",
                                    source: str = "reflection") -> dict:
        """Score complexity and adjust priority / add metadata.

        If task mode is NOT copilot-routed and complexity is high,
        reduces priority to 'low' and sets auto_enqueue=True so
        the caller can route the task directly to the external LLM
        queue instead of the local task stack.

        Returns dict with: priority, complexity, copilot_recommended, auto_enqueue.
        """
        complexity = self._score_task_complexity(title, description)
        copilot_recommended = False
        auto_enqueue = False
        adjusted_priority = priority

        task_is_copilot = self.is_copilot_routed("task")

        if complexity == "high" and not task_is_copilot:
            # High complexity + local model = route to external LLM queue
            adjusted_priority = "low"
            copilot_recommended = True
            auto_enqueue = True
            log.data("reflections", "complexity",
                     f"HIGH complexity task → auto-enqueue to external queue: {title[:50]}")
        elif complexity == "high" and task_is_copilot:
            # High complexity + Copilot = keep or boost priority
            if priority == "low":
                adjusted_priority = "normal"

        return {
            "priority": adjusted_priority,
            "complexity": complexity,
            "copilot_recommended": copilot_recommended,
            "auto_enqueue": auto_enqueue,
        }

    def _auto_enqueue_task_to_copilot(self, title: str, description: str,
                                      priority: str = "normal",
                                      source: str = "reflection",
                                      context_ref: str = "",
                                      complexity: str = "high") -> bool:
        """Directly enqueue a high-complexity task to the external LLM queue.

        This bypasses the normal task stack and sends the task directly to
        copilot_queue_add with full context, so an external LLM can handle it.

        Returns True if enqueued successfully.
        """
        context = {
            "mode": "task",
            "item_title": title,
            "item_description": description,
            "priority": priority,
            "source": source,
            "context_ref": context_ref,
            "complexity": complexity,
            "auto_routed": True,
            "pipeline": "task→implement→test→deploy",
            "expected_output": "json",
            "output_schema": {
                "implemented_files": ["path/to/file.py"],
                "tests_passed": True,
                "built": True,
                "summary": "что было сделано",
            },
        }
        item = self.copilot_queue_add(
            mode="task",
            title=title,
            description=description,
            context=context,
        )
        if item:
            log.ok("reflections",
                   f"⚡ High-complexity task auto-enqueued: {title[:50]}")
            return True
        return False

    def _copilot_post_review(self, data: dict, item: dict):
        """Обработать результат ревью от Copilot."""
        verdict = data.get("verdict", "")
        if not verdict:
            return

        ctx = item.get("context", {})
        target_id = ctx.get("target_id", "")
        review_id = ctx.get("item_id", "")  # ID ревью в Stack
        review_type = ctx.get("review_type", "")
        reason = data.get("reason", "")

        # ── Завершить ревью в Stack (убрать из pending) ──
        if review_id and self._review_manager:
            try:
                rid = int(review_id) if isinstance(review_id, str) else review_id
                action = "task_created" if verdict == "approved" else "rejected"
                self._review_manager.complete_review(
                    rid, result=verdict, verdict=reason[:200],
                    action_taken=action)
                log.ok("reflections",
                       f"🤖 Copilot review #{rid}: {verdict}")
            except Exception as exc:
                log.error("reflections",
                          f"complete_review #{review_id} failed: {exc}")

        if verdict == "approved":
            # Создать задачу если есть proposed_task
            task_title = data.get("task_title", "")
            task_desc = data.get("task_description", "")
            if task_title and self._task_stack:
                try:
                    scoring = self._adjust_task_for_complexity(
                        task_title, task_desc,
                        priority="normal", source="review")
                    # Auto-enqueue high-complexity tasks directly
                    if scoring.get("auto_enqueue"):
                        self._auto_enqueue_task_to_copilot(
                            task_title, task_desc,
                            priority=scoring["priority"],
                            source="review",
                            complexity=scoring["complexity"])
                    else:
                        self._task_stack.add(
                            task_title, description=task_desc,
                            priority=scoring["priority"],
                            source="review",
                            complexity=scoring["complexity"],
                            copilot_recommended=scoring["copilot_recommended"])
                    log.ok("reflections",
                           f"Review → task ({scoring['complexity']}): "
                           f"{task_title[:50]}")
                except Exception:
                    pass

            # Обновить статус рефлексии (если это reflection_review)
            if review_type == "reflection_review" and target_id and self._entity_manager:
                try:
                    self._entity_manager.update_entry(
                        "reflections", int(target_id),
                        data={"review_status": "approved"})
                except Exception:
                    pass

        elif verdict == "rejected":
            if review_type == "reflection_review" and target_id and self._entity_manager:
                try:
                    self._entity_manager.update_entry(
                        "reflections", int(target_id),
                        data={"review_status": "rejected"})
                except Exception:
                    pass

    def _copilot_post_task(self, data: dict, item: dict):
        """Обработать результат выполнения задачи от Copilot."""
        ctx = item.get("context", {})
        task_id = ctx.get("item_id", "")

        implemented = data.get("implemented_files", [])
        tests_passed = data.get("tests_passed", False)
        built = data.get("built", False)
        summary = data.get("summary", "")

        if implemented and tests_passed:
            # Задача успешно реализована и протестирована
            if task_id and self._task_stack:
                try:
                    # Stack uses int ids
                    tid = int(task_id) if isinstance(task_id, str) else task_id
                    self._task_stack.complete(tid)
                    log.ok("reflections",
                           f"🤖 Copilot task done: {item.get('title', '')[:50]}"
                           f" (files: {len(implemented)}, built: {built})")
                except Exception:
                    pass
        elif summary and not implemented:
            # Задача-исследование без файловых изменений — считаем успехом
            if task_id and self._task_stack:
                try:
                    tid = int(task_id) if isinstance(task_id, str) else task_id
                    self._task_stack.complete(tid)
                    log.ok("reflections",
                           f"🤖 Copilot task done (research): {item.get('title', '')[:50]}")
                except Exception:
                    pass
        else:
            # Задача провалена — fail чтобы не зациклиться
            if task_id and self._task_stack:
                try:
                    tid = int(task_id) if isinstance(task_id, str) else task_id
                    reason = summary or data.get("error", "Copilot не смог выполнить задачу")
                    if not tests_passed and implemented:
                        reason = f"Тесты не прошли. Файлы: {', '.join(implemented[:3])}"
                    self._task_stack.fail(tid, f"Copilot: {reason[:200]}")
                    log.warn("reflections",
                             f"🤖 Copilot task failed: {item.get('title', '')[:50]}"
                             f" → {reason[:80]}")
                except Exception:
                    pass

    def _copilot_enqueue_mode(self, mode: str):
        """Создать задание для Copilot из текущего режима.

        Для queue-режимов (task, review) — peek следующий элемент и
        передать его полные данные. Для stateless-режимов (reflect,
        learn и др.) — собрать релевантный контекст из feed/reflections.
        """
        try:
            self.__copilot_enqueue_mode_inner(mode)
        except Exception as exc:
            log.error("reflections",
                      f"copilot_enqueue_mode error [{mode}]: {exc}")

    def __copilot_enqueue_mode_inner(self, mode: str):
        """Внутренняя реализация _copilot_enqueue_mode."""
        # ── Skip if copilot queue already has a pending item for this mode ──
        with self._copilot_queue_lock:
            _has_pending = any(
                it["status"] == "pending" and it["mode"] == mode
                for it in self._copilot_queue
            )
        if _has_pending:
            log.data("reflections", "copilot_skip",
                     f"[{mode}] уже есть pending в copilot queue")
            self._balancer.tick(mode)
            return

        try:
            import time as _t
            _now = _t.time()
            _skip_cd = getattr(self, "_skip_mode_cooldown_seconds", 6 * 3600)
            _last_skip = getattr(self, "_skip_mode_cooldowns", {}).get(mode)
            if (_last_skip
                    and mode in self._SKIP_MODE_COOLDOWN_MODES
                    and (_now - _last_skip) < _skip_cd):
                _remaining = int(max(0, _skip_cd - (_now - _last_skip)))
                log.data(
                    "reflections",
                    "copilot_skip",
                    f"[{mode}] skip cooldown active ({_remaining}s left)",
                )
                self._balancer.tick(mode)
                return
        except Exception:
            pass

        stack = self._balancer.get(mode)
        title = f"Background mode: {mode}"
        description = ""
        context = {"mode": mode}

        # Cooldown-blocked titles for this mode — peek/scan should skip them.
        # Honor per-key cooldown overrides (e.g. 24h for Blocked:/Rejected:),
        # otherwise a high-priority blocked title would always be peeked first
        # and then re-rejected by copilot_queue_add, starving other tasks.
        try:
            import time as _t
            _now = _t.time()
            _default_cd = getattr(self, "_completion_cooldown_seconds", 600)
            _overrides = getattr(self, "_completion_cooldown_overrides", {})
            _blocked_titles = set()
            for _k, _v in self._completion_cooldowns.items():
                if _k[0] != mode:
                    continue
                _eff_cd = _overrides.get(_k, _default_cd)
                if (_now - _v) < _eff_cd:
                    _blocked_titles.add(_k[1])
        except Exception:
            _blocked_titles = set()

        # ── Queue-based modes: task, review, context_process, research ──
        if stack and hasattr(stack, 'peek') and callable(getattr(stack, 'peek', None)):
            try:
                # Try peek with skip_titles first; fall back if signature
                # rejects keyword (older custom stacks).
                try:
                    item = stack.peek(skip_titles=_blocked_titles) if _blocked_titles \
                        else stack.peek()
                except TypeError:
                    item = stack.peek()
                if item:
                    title = item.get("title", title)
                    description = item.get("description", "")
                    # Передаём ключевые поля для Copilot
                    context["item_id"] = item.get("id")
                    context["item_title"] = item.get("title", "")
                    context["item_description"] = item.get("description", "")
                    context["priority"] = item.get("priority", "normal")
                    context["source"] = item.get("source", "")
                    context["context_ref"] = item.get("context_ref", "")
                    # Review-specific fields
                    if mode == "review":
                        context["review_type"] = item.get("review_type", "")
                        context["target_type"] = item.get("target_type", "")
                        context["target_id"] = item.get("target_id", "")
                        context["verdict"] = item.get("verdict", "")
                        context["proposed_task"] = item.get("proposed_task", "")
                        context["quality"] = item.get("quality", "")
                        context["category"] = item.get("category", "")
                    # Task-specific fields
                    elif mode == "task":
                        context["task_status"] = item.get("status", "")
            except Exception:
                pass

        # ── Task fallback: read from task stack JSON directly ──
        if mode == "task" and title.startswith("Background mode:"):
            try:
                import json as _json
                _tpath = Path(self.workspace) / "_tasks" / "stack.json"
                if _tpath.exists():
                    with open(_tpath, "r", encoding="utf-8") as _f:
                        _data = _json.load(_f)
                    _pending = [i for i in _data.get("tasks", [])
                                if i.get("status") == "pending"
                                and i.get("title", "") not in _blocked_titles]
                    if _pending:
                        _pending.sort(key=lambda i: (
                            {"high": 0, "normal": 1, "low": 2}.get(
                                i.get("priority", "normal"), 1), i.get("id", 0)))
                        item = _pending[0]
                        title = item.get("title", title)
                        description = item.get("description", "")
                        context["item_id"] = item.get("id")
                        context["item_title"] = item.get("title", "")
                        context["item_description"] = item.get("description", "")
                        context["priority"] = item.get("priority", "normal")
                        context["source"] = item.get("source", "")
                        context["context_ref"] = item.get("context_ref", "")
                        context["task_status"] = item.get("status", "")
                        context["pipeline"] = "task→implement→test→deploy"
                        context["expected_output"] = "json"
                        context["output_schema"] = {
                            "implemented_files": ["path/to/file.py"],
                            "tests_passed": True,
                            "built": True,
                            "summary": "что было сделано",
                        }
            except Exception:
                pass

        # ── Review fallback: peek from review JSON or review_manager ──
        if mode == "review" and title.startswith("Background mode:"):
            # stack.peek() не сработал (ModeState без peek) —
            # ищем pending review напрямую из JSON-файла или review_manager
            try:
                item = None
                # Способ 1: через review_manager.list_pending_reviews()
                rm = self._review_manager
                if rm and hasattr(rm, 'list_pending_reviews'):
                    result = rm.list_pending_reviews(last_n=1)
                    pending = result.get("items", [])
                    if pending:
                        item = pending[0]

                # Способ 2: прямое чтение JSON-файла
                if not item:
                    import json as _json
                    _rpath = Path(self.workspace) / "_reviews" / "queue.json"
                    if _rpath.exists():
                        with open(_rpath, "r", encoding="utf-8") as _f:
                            _data = _json.load(_f)
                        _pending = [i for i in _data.get("items", [])
                                    if i.get("status") == "pending"]
                        if _pending:
                            item = _pending[0]

                if item:
                    data = item.get("data", {})
                    title = item.get("title", title)
                    description = item.get("description", "")
                    context["item_id"] = item.get("id")
                    context["item_title"] = item.get("title", "")
                    context["item_description"] = item.get("description", "")
                    context["review_type"] = (data.get("review_type", "")
                                              or item.get("review_type", ""))
                    context["target_type"] = (data.get("target_type", "")
                                              or item.get("target_type", ""))
                    context["target_id"] = (data.get("target_id", "")
                                            or item.get("target_id", ""))
                    context["proposed_task"] = (data.get("proposed_task", "")
                                                or item.get("proposed_task", ""))
                    context["quality"] = (data.get("quality", "")
                                          or item.get("quality", ""))
                    context["context_ref"] = item.get("context_ref",
                                                      data.get("context_ref", ""))
                    # Pipeline hints for review
                    context["pipeline"] = "review→approve/reject→task→implement"
                    context["expected_output"] = "json"
                    context["output_schema"] = {
                        "verdict": "approved|rejected",
                        "reason": "почему",
                        "task_title": "если approved — название задачи",
                        "task_description": "если approved — описание задачи",
                    }
            except Exception:
                pass

        # ── Stateless modes: gather relevant context ──
        # Guard: only set fallback titles when peek() didn't already fill context.
        # Without this guard, the elif chain (connected to review fallback if)
        # would overwrite peek()-set context for review mode with skip=True.
        if title.startswith("Background mode:"):
            # Audit fix (2026-04-20): replaced if/elif chain with a declarative
            # registry.  Each entry is (title, description_fn_or_str, context_patch_fn).
            # description_fn_or_str: callable → called lazily; str → used as-is.
            # context_patch_fn: callable(context) → mutates context dict, or None.
            def _reflect_ctx(ctx):
                ctx["pipeline"] = "reflect→review→task→implement→test→deploy"
                ctx["expected_output"] = "json"
                ctx["output_schema"] = {
                    "reflections": [{
                        "title": "краткое название",
                        "description": "подробное описание",
                        "category": "код|архитектура|UX|производительность|безопасность",
                        "quality": "important|normal|minor",
                        "proposed_task": "что конкретно сделать (или пусто)"
                    }]
                }

            def _learn_ctx(ctx):
                ctx["expected_output"] = "json"
                ctx["output_schema"] = {
                    "topic": "что изучено",
                    "summary": "краткое резюме",
                    "key_facts": ["факт 1", "факт 2"],
                }

            def _review_ctx(ctx):
                ctx["skip"] = True

            def _digest_ctx(ctx):
                _, extra = self._copilot_gather_digest_data()
                ctx.update(extra)
                ctx["pipeline"] = "digest→summarize→save"
                ctx["expected_output"] = "json"
                ctx["output_schema"] = {
                    "period": "07.04.2026 12:00",
                    "web_results": ["📧 Gmail: 3 новых письма"],
                    "key_events": ["событие 1", "событие 2"],
                    "action_items": ["что нужно сделать"],
                    "mood": "positive|neutral|tense",
                    "summary": "1-2 предложения общей картины",
                }

            def _rebalance_ctx(ctx):
                ctx["pipeline"] = "analyze→decide→apply"
                ctx["expected_output"] = "json"
                ctx["output_schema"] = {
                    "weights": {"reflect": 0.30, "task": 0.25, "review": 0.20,
                                "context_process": 0.10, "housekeep": 0.05, "audit": 0.05},
                    "order": ["task", "review", "reflect", "context_process",
                              "housekeep", "audit"],
                    "reason": "конкретное обоснование изменений",
                }

            _PEEK_REGISTRY: dict = {
                "reflect":          ("Размышление о действиях пользователя",
                                     self._copilot_gather_reflect_context, _reflect_ctx),
                "learn":            ("Изучить что-то новое",
                                     self._copilot_gather_learn_context, _learn_ctx),
                "review":           ("Ревью (нет элементов в очереди)",
                                     "Очередь ревью пуста, пропустить.", _review_ctx),
                "digest":           None,   # handled separately below (needs tuple unpack)
                "self_review":      ("Самоанализ GUI",
                                     "Сделать скриншот GUI и проанализировать UX", None),
                "audit":            ("Аудит данных",
                                     "Проверить и очистить устаревшие данные", None),
                "housekeep":        ("Хаускипинг",
                                     "Техническое обслуживание: логи, кэш, индексы", None),
                "knowledge_process": ("Обработка знаний",
                                      "Структурировать и индексировать накопленные знания", None),
                "context_process":  ("Обработка контекста",
                                     "Обработать накопленный контекст пользователя", None),
                "research":         ("Исследование",
                                     "Провести исследование по текущим темам", None),
                "strategy":         ("Стратегическое планирование",
                                     "Пересмотреть приоритеты и стратегию развития", None),
                "rebalance":        ("Ребалансировка весов очередей",
                                     self._copilot_gather_rebalance_context, _rebalance_ctx),
                "monitor":          ("Мониторинг каналов",
                                     self._copilot_gather_monitor_context, None),
            }
            if mode == "digest":
                title = "Собрать дайджест"
                description, digest_extra = self._copilot_gather_digest_data()
                context.update(digest_extra)
                _digest_ctx(context)
            else:
                _entry = _PEEK_REGISTRY.get(mode)
                if _entry is not None:
                    _t, _d_src, _patch = _entry
                    title = _t
                    description = _d_src() if callable(_d_src) else _d_src
                    if _patch is not None:
                        _patch(context)

        # ── Thin queue: prompt and tool_schemas are NOT embedded ──
        # Consumers build their own context:
        #   - Copilot: uses MCP tools + copilot-instructions.md
        #   - Koan LLM: builds prompt dynamically in reflections/agent.py
        #   - External LLM: calls /api/copilot_context?mode=X&query=Y&budget=N

        self.copilot_queue_add(mode, title, description, context)
        # Tick балансировщик — режим «выполнен» (отправлен в Copilot)
        # Это позволяет engine не зацикливаться на одном режиме
        self._balancer.tick(mode)

        # Rebalance: mark_rebalance() сбрасывает счётчик dispatched_since.
        # Без этого _choose_mode() зацикливается на rebalance навечно,
        # т.к. dispatched_since >= REBALANCE_INTERVAL всегда true.
        if mode == MODE_REBALANCE:
            self._balancer.mark_rebalance()

    def _copilot_gather_reflect_context(self) -> str:
        """Собрать богатый контекст для reflect-задания Copilot.

        Повторяет логику локального LLM: тема из пула, все прошлые
        рефлексии по категориям, задачи, ресурсы, активность.
        """
        import random
        from .constants import REFLECTION_TOPICS, REFLECTION_CATEGORIES

        # ── 1. Выбор темы из пула (как _get_next_topic) ──
        topic_pool = list(REFLECTION_TOPICS)
        # Добавить динамические темы из research_topics
        try:
            if self._entity_manager and self._entity_manager.has_type("research_topics"):
                rt = self._entity_manager.list_entries(
                    "research_topics", limit=30, fields=["*"])
                for item in rt.get("items", []):
                    data = item.get("data", {}) or {}
                    if not data.get("enabled", True):
                        continue
                    t = data.get("reflection_prompt") or item.get("title", "")
                    if t and t.strip() not in topic_pool:
                        topic_pool.append(t.strip())
        except Exception:
            pass

        # Исключить недавно использованные темы
        recent_topics = set()
        try:
            if self._entity_manager:
                data = self._entity_manager._load_data("reflections")
                if data:
                    for entry in (data.get("entries", []) or [])[-len(topic_pool):]:
                        t = entry.get("data", {}).get("topic", "")
                        if t:
                            recent_topics.add(t)
        except Exception:
            pass
        available = [t for t in topic_pool if t not in recent_topics] or topic_pool
        topic = random.choice(available)

        lines = [
            f"Тема для размышления: {topic}\n",
            "Напиши ОДНУ конкретную рефлексию, привязанную к РЕАЛЬНОСТИ пользователя.",
            "ФОКУС: ресурсы пользователя, его активность, автоматизация рутины, создание инструментов.",
            "НЕ философствуй абстрактно. Каждая мысль должна вести к ДЕЙСТВИЮ.\n",
        ]

        # ── 2. Прошлые рефлексии по категориям (как _build_reflection_prompt) ──
        try:
            if self._entity_manager:
                data = self._entity_manager._load_data("reflections")
                if data:
                    entries = data.get("entries", []) or []
                    if entries:
                        by_cat = {}
                        for it in entries[-50:]:
                            cat = it.get("data", {}).get("category", "other")
                            title = it.get("title", "")[:80]
                            if title:
                                by_cat.setdefault(cat, []).append(title)
                        lines.append("ПРОШЛЫЕ РЕФЛЕКСИИ (НЕ ПОВТОРЯЙ):")
                        for cat, titles in by_cat.items():
                            lines.append(f"  [{cat}] ({len(titles)} шт.):")
                            for t in titles[-5:]:
                                lines.append(f"    - {t}")
                            if len(titles) > 5:
                                lines.append(f"    ... и ещё {len(titles) - 5}")
                        lines.append(f"Всего рефлексий: {len(entries)}. Найди НОВЫЙ ракурс!\n")
        except Exception:
            pass

        # ── 3. Задачи (pending, done, failed) ──
        try:
            if self._task_stack:
                pending = self._task_stack.list_tasks(status="pending")
                in_prog = self._task_stack.list_tasks(status="in_progress")
                done = self._task_stack.list_tasks(status="done")
                failed = self._task_stack.list_tasks(status="failed")
                active = pending + in_prog
                if active:
                    lines.append(f"АКТИВНЫЕ ЗАДАЧИ ({len(active)}):")
                    for t in active:
                        icon = '🔄' if t['status'] == 'in_progress' else '⏳'
                        lines.append(f"  {icon} #{t['id']} {t.get('title', '')[:80]}")
                    lines.append("🚫 НЕ создавай задачу, если похожая уже есть!")
                if done:
                    lines.append(f"\nВыполнено ({len(done)}):")
                    for t in done[-5:]:
                        lines.append(f"  ✅ #{t['id']} {t.get('title', '')[:60]}")
                if failed:
                    lines.append(f"\n❌ Провалено ({len(failed)}):")
                    for t in failed[-5:]:
                        lines.append(f"  ❌ #{t['id']} {t.get('title', '')[:60]}")
                        err = t.get('error', '')[:100]
                        if err:
                            lines.append(f"     Ошибка: {err}")
                    lines.append("🚫 НЕ создавай задачи на темы, которые уже провалились!")
                if not active and not done and not failed:
                    lines.append("📋 Стек задач пуст.")
        except Exception:
            pass

        # ── 4. Ресурсы пользователя ──
        try:
            rc = getattr(self, '_resource_connector', None)
            if rc:
                resources = rc.list_resources(enabled_only=True)
                if resources:
                    labels = [r.get('label', r.get('domain', '?')) for r in resources[:10]]
                    lines.append(f"\nРесурсы пользователя: {', '.join(labels)}")
        except Exception:
            pass

        # ── 5. Последние события ленты ──
        try:
            if self._feed:
                page = self._feed.get_page(limit=10)
                recent = page.get("items", [])
                if recent:
                    lines.append("\nПоследние события:")
                    for item in recent:
                        t = item.get("title", "")
                        tp = item.get("type", "")
                        if t:
                            lines.append(f"  [{tp}] {t}")
        except Exception:
            pass

        # ── 6. Активность пользователя ──
        try:
            am = getattr(self, '_activity_monitor', None)
            if am and am.is_running:
                digest = am.get_digest()
                if digest and "Нет данных" not in digest:
                    lines.append(f"\n📊 {digest}")
        except Exception:
            pass

        # ── 7. Плагины ──
        try:
            if self._tools_manager:
                pl = self._tools_manager.plugin_loader
                if pl and pl.names:
                    lines.append(f"\n🔌 Плагины: {', '.join(pl.names)}")
        except Exception:
            pass

        lines.append("\nФормат ответа (JSON):")
        lines.append('{ "reflections": [{ "title": "3-8 слов", "description": "2-5 предложений", '
                     '"category": "одно слово", "quality": "important|normal|minor", '
                     '"proposed_task": "конкретное действие с глаголом (или пусто)" }] }')
        lines.append(f"\nДопустимые категории: {', '.join(REFLECTION_CATEGORIES)}")
        lines.append("Рефлексия БЕЗ задачи = трата ресурсов. Придумай конкретное действие!")

        return "\n".join(lines)

    def _copilot_gather_rebalance_context(self) -> str:
        """Собрать полный контекст для LLM-ребалансировки."""
        bal = self._balancer
        lines = [
            "Ты — менеджер очередей Koan AI. Проанализируй текущее состояние "
            "и реши, нужно ли изменить веса режимов и порядок обработки.\n",
        ]

        # Текущие веса и порядок
        weights_str = ", ".join(f"{k}={v:.2f}" for k, v in bal.weights.items())
        order_str = ", ".join(bal.queue_order)
        lines.append(f"ТЕКУЩИЕ ВЕСА: {weights_str}")
        lines.append(f"ТЕКУЩИЙ ПОРЯДОК: {order_str}")
        if bal.reason:
            lines.append(f"Последняя причина: {bal.reason}")

        # Статистика задач
        ts = self._task_stack
        pending = ts.pending_count() if ts else 0
        in_prog = len(ts.list_tasks(status="in_progress")) if ts else 0
        done = len(ts.list_tasks(status="done")) if ts else 0
        failed = len(ts.list_tasks(status="failed")) if ts else 0
        reviews = self._review_manager.pending_count() if self._review_manager else 0
        contexts = self._context_processor.pending_count() if self._context_processor else 0
        reflections_total = self._stats.get("reflections_generated", 0)

        lines.append("\nСТАТИСТИКА:")
        lines.append(f"  Задачи: pending={pending}, in_progress={in_prog}, done={done}, failed={failed}")
        lines.append(f"  Ревью: pending={reviews}")
        lines.append(f"  Контексты в очереди: {contexts}")
        lines.append(f"  Рефлексий всего: {reflections_total}")
        lines.append(f"  Рефлексий подряд: {bal.consecutive_reflects}")
        lines.append(f"  Циклов: {bal.cycle_counter}, dispatched: {bal.dispatch_counter}")

        # Последние события ленты
        try:
            if self._feed:
                page = self._feed.get_page(limit=10)
                recent = page.get("items", [])
                if recent:
                    lines.append("\nПОСЛЕДНИЕ СОБЫТИЯ:")
                    for item in recent:
                        t = item.get("title", "")
                        tp = item.get("type", "")
                        if t:
                            lines.append(f"  [{tp}] {t}")
        except Exception:
            pass

        # Ожидающие задачи
        try:
            if ts:
                pending_tasks = ts.list_tasks(status="pending")
                if pending_tasks:
                    lines.append(f"\nОЖИДАЮЩИЕ ЗАДАЧИ ({len(pending_tasks)}):")
                    for t in pending_tasks[:10]:
                        lines.append(f"  - {t.get('title', '?')[:80]}")
        except Exception:
            pass

        lines.append("\nПРАВИЛА:")
        lines.append("- Много ревью → увеличь вес review, поставь первым")
        lines.append("- Много задач → увеличь task, уменьши reflect")
        lines.append("- Слишком много рефлексий подряд (>5) → уменьши reflect до 0.10-0.15")
        lines.append("- Мало задач/ревью → можно увеличить reflect")
        lines.append("- Много контекстов → увеличь context_process до 0.15-0.20")
        lines.append("- Сумма весов ДОЛЖНА = 1.00")
        lines.append("- housekeep и audit всегда 0.05")
        lines.append("- Обоснуй КОНКРЕТНО: что наблюдаешь → какой вывод → что меняешь")

        return "\n".join(lines)

    def _copilot_post_rebalance(self, data, item: dict):
        """Применить результат LLM-ребалансировки."""
        bal = self._balancer
        valid_modes = {"reflect", "task", "review", "context_process",
                       "housekeep", "audit"}

        new_weights = {}
        new_order = []
        reason = ""

        if isinstance(data, dict):
            raw_w = data.get("weights", {})
            if isinstance(raw_w, dict):
                for k, v in raw_w.items():
                    k = k.strip().lower()
                    if k in valid_modes:
                        try:
                            new_weights[k] = float(v)
                        except (ValueError, TypeError):
                            pass
            raw_o = data.get("order", [])
            if isinstance(raw_o, list):
                new_order = [m.strip().lower() for m in raw_o
                             if isinstance(m, str) and m.strip().lower() in valid_modes]
            reason = str(data.get("reason", ""))

        weights_changed = False
        order_changed = False

        if new_weights:
            old_w = dict(bal.weights)
            try:
                bal.set_weights(new_weights)
                weights_changed = old_w != bal.weights
            except ValueError as e:
                log.warn("reflections", f"Copilot rebalance weights error: {e}")

        if new_order:
            old_order = list(bal.queue_order)
            try:
                bal.set_order(new_order)
                order_changed = old_order != bal.queue_order
            except ValueError as e:
                log.warn("reflections", f"Copilot rebalance order error: {e}")

        if reason:
            bal.reason = reason

        if weights_changed or order_changed:
            bal.save()
            log.ok("reflections",
                   f"Copilot rebalance applied: "
                   f"weights={'changed' if weights_changed else 'same'}, "
                   f"order={'changed' if order_changed else 'same'}")

        # Feed entry
        if self._feed:
            w_str = ", ".join(f"{k}={v:.0%}" for k, v in bal.weights.items())
            body = f"Веса: {w_str}\nПорядок: {', '.join(bal.queue_order)}"
            if reason:
                body += f"\nПричина: {reason}"
            _rb_title = "⚖ Ребаланс: " + (
                "изменён" if weights_changed or order_changed else "ок")
            self._push_feed(
                "rebalance_done",
                _rb_title,
                body,
                {"status": "completed", "weights": bal.weights,
                 "queue_order": bal.queue_order,
                 "changed": weights_changed or order_changed},
                source="reflection_engine")
            self._mirror_llm_action(
                mode="rebalance", source="reflection_engine",
                title=_rb_title, body=body, status="done",
                data={"changed": weights_changed or order_changed})

        # Always mark rebalance done
        bal.mark_rebalance()

    def _copilot_gather_monitor_context(self) -> str:
        """Собрать контекст для monitor-задания Copilot."""
        lines = ["Проверить каналы взаимодействия пользователя.\n"]
        try:
            if self._entity_manager and self._entity_manager.has_type("channels"):
                result = self._entity_manager.list_entries(
                    "channels", limit=50, fields=["*"])
                items = result.get("items", [])
                active = [i for i in items
                          if i.get("data", {}).get("monitor_enabled", True)
                          and i.get("data", {}).get("status", "active") == "active"]
                if active:
                    lines.append(f"Активных каналов: {len(active)}")
                    for ch in active:
                        d = ch.get("data", {})
                        lines.append(
                            f"  - #{ch['id']} {d.get('channel_name', d.get('channel_type', '?'))} "
                            f"({d.get('resource_domain', '?')}) "
                            f"url={d.get('channel_url', '?')[:60]} "
                            f"notify={d.get('notify_level', 'digest')} "
                            f"interval={d.get('monitor_interval_min', 15)}мин "
                            f"last_check={d.get('last_check', 'never')}"
                        )
                else:
                    lines.append("Нет активных каналов для мониторинга.")
                    lines.append("Можно обнаружить каналы через ресурсы пользователя:")
                    # Добавить список ресурсов
                    try:
                        rc = getattr(self, '_resource_connector', None)
                        if rc:
                            resources = rc.list_resources(enabled_only=True)
                            for res in resources[:5]:
                                lines.append(f"  - {res.get('label', res.get('domain', '?'))}")
                    except Exception:
                        pass
            else:
                lines.append("Тип 'channels' ещё не создан.")
        except Exception as e:
            lines.append(f"Ошибка чтения каналов: {e}")
        return "\n".join(lines)

    def _copilot_gather_digest_data(self) -> tuple:
        """Собрать контекст для digest-задания Copilot.

        Важно: этот путь НЕ должен запускать локальный browser/login цикл.
        Если digest routed to Copilot, live inspection ресурсов делает уже
        сам Copilot во время обработки queue item.

        Returns:
            tuple: (description: str, extra_context: dict)
                description — текст с доступными источниками и локальным контекстом
                extra_context — dict с hints для Copilot
        """
        lines = ["Собрать дайджест. Ресурсы не были предварительно проверены локально.\n"]
        extra = {}

        # ── 1. Доступные web-источники (без локального browser/login цикла) ──
        web_lines = []
        web_sources = []
        try:
            if hasattr(self, '_digest_check_web_sources'):
                if hasattr(self, '_digest_get_web_sources'):
                    web_sources = self._digest_get_web_sources() or []
                if web_sources:
                    lines.append(f"**Доступные web-источники ({len(web_sources)}):**")
                    for src in web_sources[:10]:
                        label = src.get("label", src.get("domain", "?"))
                        domain = src.get("domain", "")
                        inbox_url = src.get("inbox_url", "")
                        auth = "auth" if src.get("requires_auth", True) else "public"
                        web_lines.append(
                            f"- {label} ({domain or '?'}, {auth}) url={inbox_url[:120]}"
                        )
                    lines.extend(web_lines)
                    lines.append(
                        "Ресурсы не проверялись локально до постановки в Copilot queue. "
                        "Если нужны живые данные, проверь нужные источники во время обработки задания."
                    )
                else:
                    lines.append("Web-источники не найдены.")
        except Exception as exc:
            log.warn("digest", f"Ошибка подготовки источников для copilot-digest: {exc}")
            lines.append(f"Ресурсы: ошибка подготовки ({exc})")

        # Store hints in extra context for Copilot-side collection.
        extra["pre_collected_web_lines"] = []
        extra["pre_collected_screenshots"] = []
        extra["web_sources"] = [
            {
                "domain": s.get("domain", ""),
                "inbox_url": s.get("inbox_url", ""),
                "label": s.get("label", s.get("domain", "")),
                "requires_auth": bool(s.get("requires_auth", True)),
                "credential_service": s.get("credential_service", ""),
                "shared_auth_group": s.get("shared_auth_group", ""),
            }
            for s in web_sources
        ]
        extra["resources_checked"] = False

        # ── 2. Последние задачи ──
        try:
            if self._task_stack:
                done = self._task_stack.list_tasks(status="done")[-5:]
                pending = self._task_stack.list_tasks(status="pending")[:3]
                if done or pending:
                    lines.append("\n**Задачи:**")
                    for t in done:
                        lines.append(f"  ✅ {t.get('title', '?')[:70]}")
                    for t in pending:
                        lines.append(f"  ⏳ {t.get('title', '?')[:70]}")
        except Exception:
            pass

        # ── 3. Последние рефлексии ──
        try:
            if self._entity_manager:
                result = self._entity_manager.list_entries(
                    "reflections", limit=3, sort_order="desc")
                items = result.get("items", [])
                if items:
                    lines.append("\n**Последние рефлексии:**")
                    for r in items:
                        lines.append(f"  - {r.get('title', '')}")
        except Exception:
            pass

        # ── 4. Активность пользователя ──
        try:
            am = getattr(self, '_activity_monitor', None)
            if am and hasattr(am, 'get_activity_summary_text'):
                activity_text = am.get_activity_summary_text()
                if activity_text and len(activity_text) > 20:
                    lines.append(f"\n**Активность:**\n{activity_text[:400]}")
        except Exception:
            pass

        # ── 5. Последний дайджест ──
        try:
            if self._entity_manager:
                result = self._entity_manager.list_entries(
                    "digest", limit=1, sort_order="desc", fields=["*"])
                items = result.get("items", [])
                if items:
                    d = items[0].get("data", {})
                    lines.append(f"\n**Последний дайджест:** {d.get('period', '?')}")
                    if d.get("summary"):
                        lines.append(f"  {d['summary'][:200]}")
        except Exception:
            pass

        lines.append("\n---\nНа основе собранных данных составь структурированный дайджест.")
        lines.append("Данные ресурсов уже проверены через браузер — НЕ нужно вызывать web_browser/web_fetch.")
        lines.append("Просто проанализируй и составь сводку в формате output_schema.")

        return "\n".join(lines), extra

    def _copilot_gather_learn_context(self) -> str:
        """Собрать контекст для learn-задания Copilot.

        Повторяет логику локального LLM: выбор темы из пула с ротацией,
        исключение недавно изученного, контекст активности пользователя.
        """
        import random
        from .constants import LEARNING_TOPICS

        # ── 1. Собрать пул тем ──
        topic_pool = list(LEARNING_TOPICS)
        # Динамические из research_topics
        try:
            if self._entity_manager and self._entity_manager.has_type("research_topics"):
                result = self._entity_manager.list_entries(
                    "research_topics", limit=30, fields=["*"])
                for item in result.get("items", []):
                    data = item.get("data", {}) or {}
                    if not data.get("enabled", True):
                        continue
                    t = item.get("title", "").strip()
                    if t and t not in topic_pool:
                        topic_pool.append(t)
        except Exception:
            pass

        # Контекстные темы из активности пользователя
        context_topics = []
        try:
            am = getattr(self, '_activity_monitor', None)
            if am:
                window = am.get_current_window()
                combined = f"{window.get('title', '')} {window.get('process', '')}".lower()
                context_map = {
                    "python": "Python: продвинутые паттерны, async, оптимизация",
                    ".py": "Python: метапрограммирование, типизация, performance",
                    "javascript": "JavaScript/TypeScript: современные API, Node.js",
                    ".ts": "TypeScript: продвинутые типы, utility types",
                    "docker": "Docker: оптимизация образов, Compose, networking",
                    "sql": "SQL: оконные функции, CTE, индексирование",
                    "sqlite": "SQLite: FTS5, WAL, embedded оптимизация",
                    "llm": "LLM: агентные архитектуры, tool calling, RAG",
                    "ollama": "Ollama: quantization, model serving, API",
                    "telegram": "Telegram Bot API: webhooks, mini apps",
                    "vscode": "VS Code extensions: API, webview, LSP",
                    "react": "React: server components, concurrent features",
                    "rust": "Rust: ownership, async, error handling",
                }
                for pattern, topic in context_map.items():
                    if pattern in combined:
                        context_topics.append(topic)
        except Exception:
            pass

        # ── 2. Исключить недавно изученное ──
        recently_learned = []
        try:
            if self._entity_manager:
                result = self._entity_manager.list_entries(
                    "knowledge_base", limit=20, sort_order="desc")
                items = result.get("items", [])
                for item in items:
                    t = item.get("title", "")
                    if t:
                        recently_learned.append(t)
        except Exception:
            pass
        recent_set = {t.lower() for t in recently_learned}

        # Фильтрация тем
        available = [t for t in topic_pool if t.lower() not in recent_set]
        if context_topics:
            ctx_available = [t for t in context_topics if t.lower() not in recent_set]
            if ctx_available:
                available = ctx_available + available  # контекстные в приоритете
        if not available:
            available = topic_pool

        topic = random.choice(available[:10])  # из топ-10 чтобы приоритетные чаще

        # ── 3. Формирование контекста ──
        lines = [
            f"Найти и изучить тему: {topic}\n",
            "Используй web_search для поиска актуальных статей/документации.",
            "Прочитай 1-3 статьи через web_fetch.",
            "Извлеки конкретные факты, API, примеры кода.\n",
        ]

        if recently_learned:
            lines.append("УЖЕ ИЗУЧЕНО (НЕ ПОВТОРЯЙ, ищи НОВОЕ):")
            for t in recently_learned[:10]:
                lines.append(f"  - {t}")

        lines.append(f"\nВсего тем в пуле: {len(topic_pool)}")
        lines.append(f"Доступно (не изучено): {len(available)}")

        if context_topics:
            lines.append(f"\n📊 Пользователь сейчас работает с: {', '.join(context_topics[:3])}")

        lines.append("\nФормат ответа (JSON):")
        lines.append('{ "topic": "что изучено", "summary": "краткое резюме", '
                     '"key_facts": ["конкретный факт 1", "факт 2", ...] }')
        lines.append("Каждый факт должен быть КОНКРЕТНЫМ: API endpoint, имя функции, паттерн с примером.")
        lines.append("Абстрактные факты типа 'X удобен для Y' — БЕСПОЛЕЗНЫ.")

        return "\n".join(lines)

