"""
audit.py — режим аудита: проверка сущностей, плагинов, скиллов + Tool Gap Detector.
"""

import re
import time

from logger import log, _safe_print
from ..constants import MODE_AUDIT, CHAIN_BALANCER
from action_context import build_audit_context
from action_executor import execute_action


class AuditMixin:
    """Mixin: режим аудита системы."""

    # ── Tool Gap Detector параметры ──
    _GAP_MIN_FAILED: int = 3        # Минимум проваленных задач для запуска
    _GAP_RUN_INTERVAL: int = 3600   # Не чаще раза в час (секунды)
    _gap_last_run: float = 0.0      # Timestamp последнего запуска

    def _run_tool_gap_detector(self, deleted_details: list):
        """Анализирует провалы задач через LLM и предлагает создать недостающий плагин.

        Запускается не чаще раза в час и только при наличии ≥3 провалов.
        Если LLM обнаруживает отсутствующий инструмент — создаёт задачу на plugin_new.
        """
        if not self._task_stack or not self._ollama_url:
            return

        now = time.time()
        if now - self._gap_last_run < self._GAP_RUN_INTERVAL:
            return  # Слишком рано

        failed_tasks = self._task_stack.list_tasks(status="failed")
        # Игнорируем системные провалы: задачи от monitor (изучение устройств,
        # проверка ресурсов и т.п.) падают по системным причинам — lockscreen,
        # отсутствие PIN, недоступная сеть. Это НЕ «отсутствующий плагин»,
        # а блокировка снаружи.
        SYSTEM_SOURCES = {"monitor", "resource_recheck", "self_review"}
        failed_tasks = [t for t in failed_tasks
                        if t.get("source") not in SYSTEM_SOURCES]
        if len(failed_tasks) < self._GAP_MIN_FAILED:
            return  # Недостаточно провалов

        _safe_print(f"  \033[95m🔎 Tool Gap Detector: анализ {len(failed_tasks)} провалов...\033[0m")

        # Собираем последние провалы с ошибками
        recent = failed_tasks[-15:]
        lines = []
        for t in recent:
            title = t.get("title", "?")[:80]
            error = t.get("result", t.get("error", "нет информации"))[:200]
            lines.append(f"- [{t.get('id', '?')}] {title}\n  Ошибка: {error}")
        failed_summary = "\n".join(lines)

        # Список уже существующих плагинов
        existing_plugins = []
        if self._tools_manager and hasattr(self._tools_manager, "plugin_loader"):
            try:
                existing_plugins = list(self._tools_manager.plugin_loader.plugins.keys())
            except Exception:
                pass
        existing_str = ", ".join(existing_plugins) if existing_plugins else "нет плагинов"

        ctx = build_audit_context(self, failed_summary=failed_summary,
                                  existing_plugins=existing_str)
        self._set_llm_context(ctx.system_prompt, ctx.user_prompt)

        if self._interrupted():
            return

        exec_result = execute_action(
            "audit_gap", env=self, context=ctx, max_retries=0,
            log_prefix="audit")

        if exec_result.cancelled or not exec_result.response:
            return

        self._gap_last_run = now  # Обновляем время запуска

        # ── Результат валидации Tool Gap Detector ──
        if exec_result.ok and exec_result.data:
            if not exec_result.data.get("found"):
                _safe_print("  \033[92m✓ Tool Gap: явных пробелов не обнаружено\033[0m")
                return
            tool_name = exec_result.data["tool_name"]
            description = exec_result.data["description"]
            reason = exec_result.data.get("reason", "")
        else:
            # Fallback: manual parsing
            log.action("audit", f"Tool gap: validation failed: {(exec_result.error or '')[:80]}")
            found = "no"
            tool_name = ""
            description = ""
            reason = ""

            for line in exec_result.response.splitlines():
                line = line.strip()
                ll = line.lower()
                if ll.startswith("gap found:") or ll.startswith("найден гэп:"):
                    found = line.split(":", 1)[-1].strip().lower()
                elif ll.startswith("tool:") or ll.startswith("инструмент:"):
                    tool_name = line.split(":", 1)[-1].strip()
                elif ll.startswith("description:") or ll.startswith("описание:"):
                    description = line.split(":", 1)[-1].strip()
                elif ll.startswith("purpose:") or ll.startswith("зачем:"):
                    reason = line.split(":", 1)[-1].strip()

            if ("yes" not in found and "да" not in found) or not tool_name:
                _safe_print("  \033[92m✓ Tool Gap: no explicit gaps found\033[0m")
                return

            # Санитизация имени плагина
            tool_name = re.sub(r"[^a-z0-9_]", "_", tool_name.lower()).strip("_")
            if not tool_name:
                return

        # Проверить дубликат плагина
        if tool_name in existing_plugins:
            _safe_print(f"  \033[93m⚠ Tool Gap: предложен '{tool_name}', но он уже существует\033[0m")
            return

        _safe_print(f"  \033[93m🔧 Tool Gap обнаружен: '{tool_name}' — {description}\033[0m")

        # Лимит на pending задачи (анти-мета-цикл)
        _MAX_PENDING_AUTO_TASKS = 5
        if self._task_stack:
            _pending = self._task_stack.list_tasks(status="pending")
            _auto_pending = [t for t in _pending if t.get("source") in ("tool_gap_detector", "reflection", "audit")]
            if len(_auto_pending) >= _MAX_PENDING_AUTO_TASKS:
                _safe_print(f"  \033[93m⚠ Tool Gap: пропуск — уже {len(_auto_pending)} auto-задач в очереди\033[0m")
                return

        # Создать задачу на разработку плагина
        task_title = f"Создать плагин {tool_name}: {description[:60]}"
        if self._is_duplicate_task(task_title):
            _safe_print("  \033[90m  (задача уже существует)\033[0m")
            return

        task_desc = (
            f"Tool Gap Detector обнаружил отсутствующую возможность.\n\n"
            f"**Плагин**: `{tool_name}`\n"
            f"**Описание**: {description}\n"
            f"**Зачем нужен**: {reason}\n\n"
            f"Провалы, которые это решит:\n{failed_summary[:800]}\n\n"
            f"Задача:\n"
            f"1. Создать плагин `{tool_name}.py` в _plugins/ через инструмент plugin_new\n"
            f"2. Реализовать основную функциональность\n"
            f"3. Написать .md инструкцию\n"
            f"4. Протестировать на одной из упомянутых провальных задач"
        )
        if self._task_stack:
            task = self._task_stack.add(
                title=task_title,
                description=task_desc,
                source="tool_gap_detector",
                priority="normal",
            )
            if task:
                _safe_print(f"  \033[92m  ✓ Задача создана: #{task.get('id', '?')} — {task_title[:60]}\033[0m")
                log.ok("audit", f"Tool gap задача: {task_title}")
                deleted_details.append(f"🔧 Создан плагин-запрос: «{tool_name}» — {description[:60]}")

    def _do_audit(self):
        """Аудит (LLM): Tool Gap Detector.

        Механическая часть (чистка сущностей/плагинов/скиллов) вынесена в
        ``_audit_mechanical_scan`` и запускается независимо из
        ``MechanicalScheduler`` — см. engine._register_mechanical_jobs().
        Здесь остаётся только LLM-анализ провалов задач и авто-создание
        задачи на недостающий плагин.
        """
        if self._interrupted():
            return

        self._active = True
        self._current_mode = MODE_AUDIT

        try:
            # ── Tool Gap Detector — единственный LLM-этап аудита ──
            deleted_details: list = []
            self._run_tool_gap_detector(deleted_details)

            if deleted_details:
                summary = "🔍 Аудит (LLM): " + "; ".join(deleted_details)[:200]
                self._push_activity("audit_done", summary)
                log.ok("reflections", summary)
                self._push_feed(
                    "audit_done",
                    "🔍 Аудит: Tool Gap",
                    "\n".join(deleted_details),
                    {"status": "gap_found", "details": deleted_details},
                    source="audit_engine",
                    chain=CHAIN_BALANCER,
                )
            self._stats["audit_runs"] += 1

        except Exception as e:
            log.warn("reflections", f"Ошибка аудита (LLM): {e}")
        finally:
            self._active = False
            self._current_mode = None

    # ───────────────────────────────────────────────────────────
    #  _audit_mechanical_scan — механическая чистка без LLM.
    #  Вызывается из MechanicalScheduler по расписанию.
    # ───────────────────────────────────────────────────────────
    def _audit_mechanical_scan(self):
        """Чистка сущностей / карантин плагинов / аудит скиллов. Без LLM.

        Тихий запуск: feed пишется только при фактических изменениях.
        Сравни с `_do_audit` (LLM Tool Gap Detector) — гибрид разрезан
        на mechanical (здесь) и cognitive (там).
        """
        if self._interrupted():
            return

        try:
            total_deleted_types = 0
            total_deleted_plugins = 0
            deleted_details: list = []
            entity_result: dict = {}

            # ── 1. Аудит динамических типов сущностей ──
            if self._entity_manager:
                entity_result = self._entity_manager.audit(dry_run=False)
                deleted_types = entity_result.get("deleted", [])
                garbage = entity_result.get("garbage", [])
                orphan_files = entity_result.get("orphan_files", [])

                if garbage:
                    for g in garbage:
                        deleted_details.append(f"📦 Тип «{g['type']}»: {g['reason']}")
                    total_deleted_types = len(deleted_types)

                if orphan_files:
                    for of in orphan_files:
                        deleted_details.append(f"📁 Сиротский файл: {of}")

                if deleted_types and self._tools_manager:
                    for tid in deleted_types:
                        try:
                            self._tools_manager._unregister_entity_tools_for(tid)
                        except Exception as e:
                            log.warn("audit", f"Ошибка разрегистрации {tid}: {e}")

            # ── 2. Аудит плагинов ──
            if self._tools_manager and hasattr(self._tools_manager, 'plugin_loader'):
                pl = self._tools_manager.plugin_loader
                plugin_result = pl.audit()
                stubs = plugin_result.get("stubs", [])
                broken = plugin_result.get("broken", [])

                if stubs or broken:
                    quarantine_dir = pl.plugins_dir / "_quarantine"
                    loaded_names = set(pl._plugins.keys()) if hasattr(pl, '_plugins') else set()

                    for entry in broken + stubs:
                        pname = entry["name"]
                        pfile = pl.plugins_dir / entry["file"]
                        reason = entry["reason"]
                        layer = entry.get("layer", "extension")

                        if layer == "base":
                            continue

                        plugin_lines = entry.get("lines", 0)
                        if plugin_lines > 50:
                            log.warn("audit", f"Пропущен плагин {pname} ({plugin_lines} строк): {reason}")
                            continue

                        if pname not in loaded_names:
                            deleted_details.append(f"ℹ️ Плагин «{pname}»: {reason} (никогда не загружался)")
                            continue

                        quarantine_dir.mkdir(exist_ok=True)
                        try:
                            if pfile.exists():
                                dest = quarantine_dir / entry["file"]
                                pfile.replace(dest)
                                md_file = pl.plugins_dir / f"{pname}.md"
                                if md_file.exists():
                                    md_file.replace(quarantine_dir / f"{pname}.md")
                                log.ok("audit", f"Карантин плагин: {pname} ({reason})")
                                deleted_details.append(f"📦 Плагин «{pname}»: карантин — {reason}")
                                total_deleted_plugins += 1
                        except OSError as e:
                            log.warn("audit", f"Не удалось переместить {pname} в карантин: {e}")

                    if total_deleted_plugins > 0:
                        import json as _json
                        meta_path = quarantine_dir / "_meta.json"
                        try:
                            meta = _json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
                        except Exception:
                            meta = {}
                        for entry in broken + stubs:
                            pname = entry["name"]
                            if (quarantine_dir / entry["file"]).exists():
                                meta[pname] = {
                                    "reason": entry["reason"],
                                    "quarantined_at": time.strftime("%Y-%m-%d %H:%M"),
                                    "lines": entry.get("lines", 0),
                                    "type": "stub" if entry in stubs else "broken",
                                }
                        try:
                            meta_path.write_text(_json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception as e:
                            log.warn("audit", f"Ошибка записи _meta.json: {e}")

                        try:
                            self._tools_manager.reload_plugins()
                        except Exception as e:
                            log.warn("audit", f"Ошибка перезагрузки плагинов: {e}")

                # ── 2b. Авто-задачи на документирование (без LLM — просто создать задачу) ──
                undocumented = plugin_result.get("undocumented", [])
                if undocumented and self._task_stack:
                    _pending = self._task_stack.list_tasks(status="pending")
                    _auto_sources = ("tool_gap_detector", "reflection", "audit")
                    _auto_pending = [t for t in _pending if t.get("source") in _auto_sources]
                    if len(_auto_pending) < 5:
                        for pname in undocumented:
                            task_title = f"Написать .md документацию для плагина {pname}"
                            if self._is_duplicate_task(task_title):
                                continue
                            py_path = pl.plugins_dir / f"{pname}.py"
                            code_snippet = ""
                            try:
                                code_snippet = py_path.read_text(encoding="utf-8")[:2000]
                            except Exception:
                                pass
                            task_desc = (
                                f"Плагин '{pname}' работает, но не имеет .md файла-инструкции.\n"
                                f"Нужно:\n"
                                f"1. Прочитать код плагина через plugin_source(name=\"{pname}\")\n"
                                f"2. Создать .md с разделами: Описание, Аргументы, Примеры, Возвращает\n"
                                f"3. Записать через plugin_edit или write_file в _plugins/{pname}.md\n\n"
                                f"Код плагина (начало):\n```python\n{code_snippet[:1000]}\n```"
                            )
                            task = self._task_stack.add(
                                title=task_title,
                                description=task_desc,
                                source="audit",
                                priority="low",
                                context_ref=f"plugin#{pname}",
                            )
                            if task:
                                deleted_details.append(f"📝 Задача: документировать «{pname}»")
                                break  # По одной документации за проход

            # ── 3. Аудит скиллов ──
            total_deleted_skills = 0
            sm = getattr(self, '_skill_manager', None)
            if sm:
                try:
                    skills_result = sm.audit_skills()
                    skills_deleted = skills_result.get("deleted", [])
                    if skills_deleted:
                        total_deleted_skills = len(skills_deleted)
                        for sd in skills_deleted:
                            deleted_details.append(f"🧠 Скилл «{sd['title']}»: {sd['reason']}")
                except Exception as e:
                    log.warn("audit", f"Ошибка аудита скиллов: {e}")

            # ── Итог (feed только если что-то изменилось) ──
            if total_deleted_types or total_deleted_plugins or total_deleted_skills or deleted_details:
                summary = (f"Аудит (mech): -{total_deleted_types} типов, "
                           f"📦{total_deleted_plugins} плагинов, "
                           f"-{total_deleted_skills} скиллов")
                body = "\n".join(deleted_details) if deleted_details else "Нет деталей"
                self._push_feed(
                    "audit_done",
                    f"🔍 {summary}",
                    body,
                    {
                        "deleted_types": total_deleted_types,
                        "quarantined_plugins": total_deleted_plugins,
                        "deleted_skills": total_deleted_skills,
                        "deleted_details": deleted_details,
                        "status": "cleaned",
                        "kind": "mechanical",
                    },
                    source="audit_engine",
                    chain=CHAIN_BALANCER,
                )
                log.ok("reflections", summary)

            self._stats["audit_runs"] += 1
            self._stats["audit_entities_deleted"] += total_deleted_types
            self._stats["audit_plugins_flagged"] += total_deleted_plugins

        except Exception as e:
            log.warn("reflections", f"Ошибка механического аудита: {e}")
