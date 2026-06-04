"""
housekeep.py — режим наведения порядка: дедупликация задач через LLM.
"""

import re
import requests

from logger import log, _safe_print
from streaming_executor import StreamingExecutor, response_to_chunks, create_compat_chunk_parser
from ..constants import MODE_HOUSEKEEP, CHAIN_BALANCER
from ..parsing import strip_think_tags
from .base import HOUSEKEEP_PROMPT_TEMPLATE
from .resource_learn import cleanup_expired_resource_recheck_tasks


_RG7_VERIFY_STAT_KEYS = (
    "planned",
    "executed",
    "verified",
    "drift",
    "failed",
    "skipped",
    "unsupported",
)


def build_rg7_verify_housekeep_summary(stats: dict) -> dict:
    """Собирает кумулятивную RG-7 verify-сводку из runtime stats.

    Возвращает пустой dict, если ни одного verify-прохода ещё не было
    (т.е. resource_learn никогда не запускал verify-batch). Иначе —
    словарь с runs + per-outcome counters.
    """
    if not isinstance(stats, dict):
        return {}
    runs = int(stats.get("rg7_verify_runs", 0) or 0)
    if runs <= 0:
        return {}
    summary: dict = {"runs": runs}
    for key in _RG7_VERIFY_STAT_KEYS:
        summary[key] = int(stats.get(f"rg7_verify_{key}", 0) or 0)
    return summary


class HousekeepMixin:
    """Mixin: режим дедупликации и очистки задач."""

    def _do_housekeep(self):
        """Наведение порядка: дедупликация и очистка задач через LLM."""
        if self._task_stack is None:
            return
        if self._interrupted():
            return

        # ── Autonomy substeps (feature-flagged, default off) ──
        try:
            from autonomy.background_step import run_autonomy_step
            run_autonomy_step(self)
        except Exception as exc:
            log.warn("reflections", f"autonomy step failed: {exc}")

        em = getattr(self, "_entity_manager", None)

        # ── Disk budget (И-1): TTL + FIFO caps on hot directories ──
        try:
            from pathlib import Path
            from autonomy.disk_budget import (
                cleanup_oldest_until_under,
                default_budgets,
                enforce_ttl,
                scan_disk_usage,
            )

            data_root = Path(getattr(self, "workspace", "") or ".")
            snapshot = scan_disk_usage(default_budgets(data_root))
            for usage in snapshot.usages:
                if usage.name == "perception_raw" and usage.path.exists():
                    enforce_ttl(usage.path)
                if usage.over_hard and usage.path.exists():
                    cleanup_oldest_until_under(usage.path, target_bytes=usage.soft_cap_bytes)
            if snapshot.emergency:
                self._push_activity(
                    "housekeep_progress",
                    f"disk_budget emergency: {', '.join(snapshot.emergency)}",
                    {"disk_budget": {"emergency": snapshot.emergency}},
                )
        except Exception as exc:
            log.warn("reflections", f"disk_budget step failed: {exc}")

        # ── UGVL: area_inference proposals (MVP-3, default ON) ──
        try:
            from goals.area_inference_step import run_area_inference_step

            run_index = int(self._stats.get("housekeep_runs", 0) or 0) + 1
            self._stats["housekeep_runs"] = run_index
            ai_summary = run_area_inference_step(
                em,
                getattr(self, "_task_stack", None),
                getattr(self, "_feature_flags", None),
                run_index=run_index,
            )
            if ai_summary.get("status") == "ran":
                self._stats["area_inference_runs"] = (
                    self._stats.get("area_inference_runs", 0) + 1
                )
                self._stats["area_inference_proposals"] = (
                    self._stats.get("area_inference_proposals", 0)
                    + int(ai_summary.get("proposals_pushed", 0) or 0)
                )
                if ai_summary.get("proposals_pushed"):
                    self._push_activity(
                        "housekeep_progress",
                        (
                            f"UGVL area_inference: proposed="
                            f"{ai_summary.get('proposed', 0)}, "
                            f"pushed={ai_summary.get('proposals_pushed', 0)}"
                        ),
                        {"area_inference": ai_summary},
                    )
        except Exception as exc:
            log.warn("reflections", f"area_inference step failed: {exc}")

        # ── MVP-6: predict + gate verdict (silent, default ON) ──
        try:
            from prediction.predict_step import (
                run_predict_step, run_gate_evaluation_step,
            )

            run_index = int(self._stats.get("housekeep_runs", 0) or 0)
            predict_summary = run_predict_step(
                em, getattr(self, "_feature_flags", None),
            )
            if predict_summary.get("status") == "ran":
                self._stats["predict_runs"] = (
                    self._stats.get("predict_runs", 0) + 1
                )
                self._stats["predict_predictions"] = (
                    self._stats.get("predict_predictions", 0)
                    + int(predict_summary.get("predicted", 0) or 0)
                )
                self._stats["predict_matched_hit"] = (
                    self._stats.get("predict_matched_hit", 0)
                    + int(predict_summary.get("matched_hit", 0) or 0)
                )
                self._stats["predict_matched_miss"] = (
                    self._stats.get("predict_matched_miss", 0)
                    + int(predict_summary.get("matched_miss", 0) or 0)
                )

            gate_summary = run_gate_evaluation_step(em, run_index=run_index)
            if gate_summary.get("status") == "ran":
                self._stats["gate_evaluations"] = (
                    self._stats.get("gate_evaluations", 0) + 1
                )
                self._stats["gate_last_verdict"] = gate_summary.get("verdict", "")
                self._push_activity(
                    "housekeep_progress",
                    (
                        f"Prediction gate: {gate_summary.get('verdict', '')} "
                        f"hit={gate_summary.get('hit_rate', 0):.2f} "
                        f"samples={gate_summary.get('samples', 0)}"
                    ),
                    {"prediction_gate": gate_summary},
                )
        except Exception as exc:
            log.warn("reflections", f"predict step failed: {exc}")
        try:
            cleanup = cleanup_expired_resource_recheck_tasks(em)
            deleted = int(cleanup.get("deleted", 0) or 0)
            preserved = int(cleanup.get("preserved", 0) or 0)
            if deleted or preserved:
                self._push_activity(
                    "housekeep_progress",
                    f"resource_recheck TTL cleanup: deleted={deleted}, preserved={preserved}",
                    {"resource_recheck_ttl_cleanup": cleanup},
                )
            if deleted:
                    self._stats["resource_recheck_tasks_deleted"] = (
                        self._stats.get("resource_recheck_tasks_deleted", 0) + deleted
                    )
        except Exception as e:
            log.warn("reflections", f"Ошибка cleanup resource_recheck TTL: {e}")

        # ── AUL: activity storage tiers lifecycle ──
        try:
            from activity.lifecycle import aul_lifecycle_tick

            aul_summary = aul_lifecycle_tick(em)
            if aul_summary:
                self._push_activity(
                    "housekeep_progress",
                    f"AUL lifecycle GC: {aul_summary}",
                    {"aul_gc": aul_summary},
                )
                self._stats["aul_gc_runs"] = (
                    self._stats.get("aul_gc_runs", 0) + 1
                )
        except Exception as exc:
            log.warn("reflections", f"AUL lifecycle GC failed: {exc}")

        # ── UGVL: person lifecycle tick ──
        try:
            from ugvl.person_lifecycle import person_lifecycle_tick

            person_summary = person_lifecycle_tick(em)
            if person_summary:
                self._push_activity(
                    "housekeep_progress",
                    f"Person lifecycle GC: {person_summary}",
                    {"person_gc": person_summary},
                )
                self._stats["person_gc_runs"] = (
                    self._stats.get("person_gc_runs", 0) + 1
                )
        except Exception as exc:
            log.warn("reflections", f"person_lifecycle_tick failed: {exc}")

        # ── RG-7: graph lifecycle GC ──
        try:
            from graph_lifecycle import sweep_inactive, sweep_tombstones
            from surface_lifecycle import surface_lifecycle_tick

            sweep_summary: dict = {}
            try:
                surface_tick_summary = surface_lifecycle_tick(em)
                if surface_tick_summary:
                    sweep_summary["surfaces_tick"] = surface_tick_summary
            except Exception as exc:
                log.warn("reflections", f"surface_lifecycle_tick failed: {exc}")
            graph_targets = (
                ("surfaces", "device_surface"),
                ("surface_transitions", "device_surface"),
                ("control_primitives", "control_primitive"),
                ("recipes", "recipe"),
                ("resource_nodes", "resource_node"),
                ("resource_edges", "resource_edge"),
            )
            for entity_type, profile_name in graph_targets:
                try:
                    promoted = sweep_inactive(em, entity_type,
                                              profile_name=profile_name)
                    if promoted:
                        sweep_summary[f"{entity_type}_tombstoned"] = promoted
                except Exception as exc:
                    log.warn("reflections",
                             f"sweep_inactive {entity_type} failed: {exc}")
            try:
                purged = sweep_tombstones(em)
                if purged:
                    sweep_summary["purged"] = purged
            except Exception as exc:
                log.warn("reflections", f"sweep_tombstones failed: {exc}")
            if sweep_summary:
                self._push_activity(
                    "housekeep_progress",
                    f"RG-7 lifecycle GC: {sweep_summary}",
                    {"rg7_gc": sweep_summary},
                )
                self._stats["rg7_gc_runs"] = (
                    self._stats.get("rg7_gc_runs", 0) + 1
                )
        except Exception as exc:
            log.warn("reflections", f"RG-7 lifecycle GC failed: {exc}")

        # ── RG-7: cumulative verify outcome reporting ──
        try:
            verify_summary = build_rg7_verify_housekeep_summary(self._stats)
            if verify_summary:
                self._push_activity(
                    "housekeep_progress",
                    (
                        f"RG-7 verify totals: runs={verify_summary['runs']}, "
                        f"verified={verify_summary['verified']}, "
                        f"drift={verify_summary['drift']}, "
                        f"failed={verify_summary['failed']}, "
                        f"skipped={verify_summary['skipped']}, "
                        f"unsupported={verify_summary['unsupported']}"
                    ),
                    {"rg7_verify": verify_summary},
                )
        except Exception as exc:
            log.warn("reflections", f"RG-7 verify summary failed: {exc}")

        # ── Mechanical: prune duplicate FAILED tasks by title ──
        # Если одна и та же задача провалилась многократно (например
        # monitor создавал «Изучить устройство X» при системной блокировке),
        # оставляем только 2 последних — иначе фид/audit засоряются.
        try:
            failed_all = self._task_stack.list_tasks(status="failed")
            from collections import defaultdict as _dd
            by_title = _dd(list)
            for t in failed_all:
                tt = (t.get("title") or "").strip().lower()
                if tt:
                    by_title[tt].append(t)
            failed_dup_ids = []
            for tt, items in by_title.items():
                if len(items) <= 2:
                    continue
                # Сортируем по completed_at (str ISO-like), оставляем 2 свежих
                items.sort(key=lambda x: x.get("completed_at") or "")
                for t in items[:-2]:
                    failed_dup_ids.append(t["id"])
            if failed_dup_ids:
                removed = self._task_stack.remove_multiple(failed_dup_ids)
                if removed:
                    self._stats["tasks_deduped"] = (
                        self._stats.get("tasks_deduped", 0) + removed)
                    log.ok("reflections",
                           f"Housekeep: pruned {removed} duplicate failed tasks")
                    self._push_activity(
                        "housekeep_progress",
                        f"Pruned {removed} duplicate failed tasks",
                        {"failed_pruned": removed})
        except Exception as exc:
            log.warn("reflections", f"failed-dup prune error: {exc}")

        pending = self._task_stack.list_tasks(status="pending")
        if len(pending) < 2:
            log.action("reflections", "Уборка: < 2 задач, пропускаем")
            return

        # ── Mechanical pre-filter: do candidate pairs even exist? ──
        # If no two pending tasks share >=3 meaningful tokens — skip the LLM.
        # Это предотвращает бесконечные галлюцинации модели об удалении
        # уникальных задач, когда дублей просто нет.
        try:
            from .base import DEDUP_STOP_WORDS
            tokens_by_id = {}
            for t in pending:
                title = (t.get("title") or "").lower()
                toks = {w for w in re.findall(r"[\wа-яё]{3,}", title)
                        if w not in DEDUP_STOP_WORDS}
                tokens_by_id[t["id"]] = toks
            ids = list(tokens_by_id.keys())
            has_candidate = False
            for i in range(len(ids)):
                ti = tokens_by_id[ids[i]]
                if not ti:
                    continue
                for j in range(i + 1, len(ids)):
                    if len(ti & tokens_by_id[ids[j]]) >= 3:
                        has_candidate = True
                        break
                if has_candidate:
                    break
            if not has_candidate:
                log.action("reflections",
                           "Housekeep: no overlapping titles, skipping LLM")
                self._push_activity("housekeep_done",
                                    "Все задачи уникальны (по токенам заголовков)")
                return
        except Exception as exc:
            log.warn("reflections", f"housekeep pre-filter failed: {exc}")

        self._active = True
        self._current_mode = MODE_HOUSEKEEP
        self._push_activity("housekeep_start",
                            f"Housekeeping: analyzing {len(pending)} tasks")

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print(f"  \033[95m🧹 Housekeeping ({len(pending)} tasks)\033[0m\n")
        log.action("reflections", f"Housekeeping: analyzing {len(pending)} tasks")

        tasks_text = ""
        for t in pending:
            title = t.get("title", "")
            tasks_text += f"  #{t['id']} [{t.get('priority','normal')}] {title}\n"

        feed_entry = self._push_feed(
            "housekeep_live",
            f"🧹 Housekeeping ({len(pending)} tasks)",
            f"Analyzing tasks:\n{tasks_text}",
            {"status": "generating", "task_count": len(pending)},
            source="reflection_engine",
            chain=CHAIN_BALANCER,
        )
        feed_eid = feed_entry["id"] if feed_entry else None

        prompt = HOUSEKEEP_PROMPT_TEMPLATE.format(tasks=tasks_text)
        system = "Task deduplication module. Answer briefly in the specified format."
        self._set_llm_context(system, prompt)

        provider = getattr(self, '_llm_provider', None)
        if not provider:
            log.warn("reflections", "LLM provider not connected (housekeep)")
            if feed_eid:
                self._update_feed(feed_eid, type="housekeep",
                    title="🧹 Housekeep: LLM not connected",
                    data={"status": "error", "error": "no_provider"})
            return
        try:
            hw_options = {**self._ollama_options, "temperature": 0.1, "num_ctx": 8192,
                          "max_tokens": 200, "num_predict": 200}
            resp = provider.generate(prompt, system=system, stream=True, options=hw_options)

            # ── Streaming через StreamingExecutor ──
            self._current_response = resp
            ee = getattr(self, '_entity_executor', None)
            se = ee.streaming_executor if ee and ee.streaming_executor else StreamingExecutor()
            chunk_parser = create_compat_chunk_parser(getattr(self, "_ollama_compat", {}))

            _safe_print("  \033[36m", end="")
            try:
                sr = se.execute(
                    response_to_chunks(resp),
                    chunk_parser=chunk_parser,
                    on_token=lambda t: _safe_print(t, end="", flush=True),
                    on_progress=lambda text, n: self._push_activity(
                        "housekeep_progress",
                        text.strip()[:200] or "Analyzing tasks...",
                        {"thinking": text.strip(), "tokens": n}),
                    on_feed_update=lambda text, n: (
                        self._update_feed(feed_eid,
                            body=f"Analyzing tasks:\n{tasks_text}\n---\n{text.strip()[:5000]}",
                            title=(
                                f"🧹 Housekeep: "
                                f"{(text.strip()[:80] + '...' if len(text.strip()) > 80 else text.strip()) or '...'}"
                            )
                        ) if feed_eid else None),
                    interrupt_fn=self._interrupted,
                    progress_interval=8,
                    feed_interval=3.0,
                )
            finally:
                self._current_response = None
                try:
                    resp.close()
                except Exception:
                    pass

            _safe_print("\033[0m")

            # Final progress push
            if sr.display_response.strip():
                self._push_activity("housekeep_progress",
                    sr.display_response.strip()[:200] or "Анализ задач...",
                    {"thinking": sr.display_response.strip(), "tokens": sr.token_count})

            full_response = sr.response
            if not full_response.strip() or sr.cancelled:
                if feed_eid:
                    status = "interrupted" if (sr.cancelled or self._interrupted()) else "empty"
                    self._update_feed(feed_eid,
                        type="housekeep",
                        title=f"🧹 Уборка: {'прервано' if sr.cancelled else 'пустой ответ'}",
                        data={"status": status, "task_count": len(pending)})
                _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
                self._active = False
                self._current_mode = None
                return

            # Token tracking
            try:
                from token_tracker import token_tracker
                token_tracker.record(
                    model=self._ollama_model,
                    provider=getattr(provider, 'provider_type', 'ollama'),
                    context='housekeep',
                    prompt_text=prompt,
                    completion_text=full_response,
                )
            except Exception:
                pass

            full_response = strip_think_tags(full_response)

            # Parse response: look for DELETE:/УДАЛИТЬ: line
            ids_to_remove = []
            for resp_line in full_response.split("\n"):
                ls = resp_line.strip().upper()
                if ls.startswith("DELETE:") or ls.startswith("REMOVE:") or ls.startswith("УДАЛИТЬ:"):
                    val = resp_line.strip().split(":", 1)[1].strip()
                    if val.lower() in ("нет", "нет.", "none", "no", "-", ""):
                        break
                    ids_to_remove = [int(x) for x in re.findall(r"#?(\d+)", val)]
                    break

            if ids_to_remove:
                pending_ids = {t["id"] for t in pending}
                safe_ids = [tid for tid in ids_to_remove if tid in pending_ids]

                if safe_ids:
                    removed = self._task_stack.remove_multiple(safe_ids)
                    self._stats["tasks_deduped"] += removed
                    result_text = f"Removed {removed} duplicates: {', '.join(f'#{x}' for x in safe_ids)}"
                    self._push_activity("housekeep_done", result_text)
                    _safe_print(
                        f"\n  \033[93m🧹 Removed {removed} duplicate(s): "
                        f"{', '.join(f'#{x}' for x in safe_ids)}\033[0m")
                    log.ok("reflections",
                        f"Housekeep: removed {removed} tasks: {safe_ids}")
                    if feed_eid:
                        self._update_feed(feed_eid,
                            type="housekeep",
                            title=f"🧹 {result_text}",
                            body=(
                                f"Анализ {len(pending)} задач:\n{tasks_text}\n---\nОтвет LLM:\n"
                                f"{full_response.strip()[:3000]}\n---\nРезультат: {result_text}"
                            ),
                            data={"status": "done", "removed": safe_ids,
                                  "removed_count": removed, "task_count": len(pending)})
                else:
                    _safe_print("\n  \033[92m✓ Все задачи уникальны\033[0m")
                    log.ok("reflections", "Уборка: дубликатов не найдено")
                    if feed_eid:
                        self._update_feed(feed_eid,
                            type="housekeep",
                            title="🧹 Все задачи уникальны",
                            body=(
                                f"Анализ {len(pending)} задач:\n{tasks_text}\n---\nОтвет LLM:\n"
                                f"{full_response.strip()[:3000]}\n---\nДубликатов не найдено."
                            ),
                            data={"status": "done", "removed": [], "removed_count": 0, "task_count": len(pending)})
                self._push_activity("housekeep_done", "Дубликатов не найдено")
                _safe_print("\n  \033[92m✓ Все задачи уникальны\033[0m")
                log.ok("reflections", "Уборка: дубликатов не найдено")
                if feed_eid:
                    self._update_feed(feed_eid,
                        type="housekeep",
                        title="🧹 Все задачи уникальны",
                        body=(
                            f"Анализ {len(pending)} задач:\n{tasks_text}\n---\nОтвет LLM:\n"
                            f"{full_response.strip()[:3000]}\n---\nДубликатов не найдено."
                        ),
                        data={"status": "done", "removed": [], "removed_count": 0, "task_count": len(pending)})

        except requests.exceptions.ConnectionError:
            log.warn("reflections", "Ollama недоступен (уборка)")
            if feed_eid:
                self._update_feed(feed_eid, type="housekeep",
                    title="🧹 Уборка: Ollama недоступен",
                    data={"status": "error", "error": "connection"})
        except requests.exceptions.Timeout:
            log.warn("reflections", "Таймаут уборки")
            if feed_eid:
                self._update_feed(feed_eid, type="housekeep",
                    title="🧹 Уборка: таймаут",
                    data={"status": "error", "error": "timeout"})
        except Exception as e:
            log.warn("reflections", f"Ошибка уборки: {e}")
            if feed_eid:
                self._update_feed(feed_eid, type="housekeep",
                    title="🧹 Уборка: ошибка",
                    data={"status": "error", "error": str(e)[:200]})
        finally:
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            self._active = False
            self._current_mode = None
            self._stats["housekeep_runs"] += 1
            # Валидация пулов моделей вынесена в MechanicalScheduler
            # (см. engine._register_mechanical_jobs()).
