"""Monitoring handlers mixin — UI manifest, status, diagnostics, vector/RAG."""

import os
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from ui_bundle import build_ui_bundle_manifest
from ui_language import resolve_ui_language
from ui_registry import get_ui_manifest, validate_ui_client
from ugvl.person_metrics import person_metrics_snapshot


def _is_graph_capture(path, server_root):
    """Keep raw and processed Eyes captures off the generic image route."""
    parts = tuple(part.casefold() for part in path.parts)
    for index in range(len(parts)):
        if parts[index:index + 3] == ('instruments', 'eyes', 'captures') or \
                parts[index:index + 4] == ('instruments', 'eyes', 'processed', 'captures'):
            return True
    if not isinstance(server_root, (str, Path)):
        return False
    eyes = Path(server_root) / 'instruments' / 'eyes'
    return any(path.is_relative_to(directory.resolve()) for directory in
               (eyes / 'captures', eyes / 'processed' / 'captures'))


class MonitoringHandlersMixin:
    """Handlers for UI manifest, status/debug, files/screenshots, and vector/RAG."""

    def _show_developer_tools_enabled(self) -> bool:
        try:
            reflections = getattr(getattr(self.mind, "tools", None), "reflections", None)
            balancer = getattr(reflections, "_balancer", None)
            return bool(getattr(balancer, "show_developer_tools", False))
        except Exception:
            return False

    def _h_ui_bundle_manifest(self):
        """GET /api/ui/bundle/manifest — hashed GUI asset list for Satellite R7 cache."""
        try:
            self._json(build_ui_bundle_manifest())
        except Exception as e:
            self._json({"error": str(e)}, status=500)

    def _h_ui_manifest(self):
        """GET /api/ui/manifest — server-driven UI schema for thin clients."""
        try:
            qs = parse_qs(urlparse(self.path).query)
            profile = (qs.get("profile", [None]) or [None])[0]
            self._json(get_ui_manifest(
                profile,
                show_developer_tools=self._show_developer_tools_enabled(),
                config=self.mind.config,
            ))
        except Exception as e:
            self._json({"error": str(e)}, status=500)

    def _h_ui_validate(self):
        """POST /api/ui/validate — check client capabilities against manifest."""
        try:
            body = self._body()
            capabilities = body.get("capabilities", {}) if isinstance(body, dict) else {}
            client = body.get("client", "unknown") if isinstance(body, dict) else "unknown"
            profile = body.get("profile") if isinstance(body, dict) else None
            validation = validate_ui_client(
                capabilities,
                profile=profile,
                manifest=get_ui_manifest(
                    profile,
                    show_developer_tools=self._show_developer_tools_enabled(),
                    config=self.mind.config,
                ),
            )
            validation["client"] = client
            if profile:
                validation["profile"] = profile
            self._json(validation)
        except Exception as e:
            self._json({"error": str(e)}, status=500)

    def _credentials_key_status(self) -> dict:
        """
        Состояние ключа хранилища паролей для сайдбара (T-1404, решение Q-033б).

        Отдаётся в КАЖДОМ ответе /api/status — бейдж деградации в GUI постоянный,
        а не однократная строка в логе. Если хранилище недоступно как объект,
        честно говорим `backend: unknown` вместо тишины.
        """
        store = getattr(self.mind, "credential_store", None)
        if store is None:
            store = getattr(getattr(self.mind, "tools", None), "credential_store", None)
        getter = getattr(store, "key_backend_status", None)
        if not callable(getter):
            return {"backend": "unknown", "degraded": False, "badge": None}
        try:
            status = getter()
        except Exception as exc:
            return {
                "backend": "unknown",
                "degraded": False,
                "badge": None,
                "error": str(exc),
            }
        return status if isinstance(status, dict) else {
            "backend": "unknown", "degraded": False, "badge": None,
        }

    def _h_status(self):
        alive = self.mind.is_alive()
        r = self.mind.tools.reflections
        rm = self.mind.tools.review_manager
        rm_status = rm.get_status() if rm else {}
        mm = r.mode_models
        mm_values = set(mm.values())
        if mm_values and len(mm_values) == 1:
            work_model = next(iter(mm_values))
        elif mm_values:
            work_model = f"{len(mm_values)} моделей"
        else:
            work_model = ""

        self._json({
            "alive": alive,
            "model": self.mind.model,
            "work_model": work_model,
            "mode_models": mm,
            "mode_models_locked": r._balancer.mode_models_locked,
            "model_pools": r.model_pools,
            "auto_rebalance": r._balancer.auto_rebalance,
            "agent_style": r._balancer.agent_style,
            "provider": self.mind.llm_provider.provider_type,
            "provider_info": self.mind.llm_provider.describe(),
            "base_url": self.mind.base_url,
            "active_profile": self.mind.config.get("active_profile"),
            "model_compat": getattr(self.mind, "model_compat", {}),
            "reflections_active": r._running,
            "reflections_mode": r._current_mode,
            "reflections_busy": r._active,
            "user_hold": False,
            "tools_count": len(self.mind.tools._registry),
            "categories_count": len(self.mind.tools._categories),
            "plugins_count": len(self.mind.tools.plugin_loader.names),
            "reviews": rm_status,
            "response_language": self.mind.config.get("response_language", "Russian"),
            "ui_language": resolve_ui_language(self.mind.config),
            "credentials_key": self._credentials_key_status(),
        })

    def _h_runtime_health(self):
        """Process/runtime supervisor snapshot (main-thread health monitor)."""
        try:
            from runtime_health import get_process_stats
        except Exception as exc:
            self._json({"error": str(exc)}, 500)
            return
        monitor = getattr(self.server, "runtime_health_monitor", None)
        report = monitor.last_report if monitor is not None else {}
        executor = getattr(self.server, "executor", None)
        refl = getattr(self.mind.tools, "reflections", None)
        self._json({
            "stats": get_process_stats(),
            "monitor": report,
            "threads": {
                "reflections_alive": bool(
                    refl and getattr(refl, "_thread", None)
                    and refl._thread.is_alive()
                ),
                "watchdog_alive": bool(
                    refl and getattr(refl, "_watchdog_thread", None)
                    and refl._watchdog_thread.is_alive()
                ),
                "executor_alive": bool(executor and executor.is_running),
            },
            "http_thread_spawn_errors": int(
                getattr(self.server, "thread_spawn_errors", 0) or 0,
            ),
        })

    def _h_last_prompt(self):
        """Return the last full LLM prompt for both agents (debug endpoint)."""
        data_root = self.mind.tools.data_root
        result = {}
        for agent, fname in [("gui", "last_prompt_gui.txt"),
                             ("background", "last_prompt_bg.txt")]:
            fpath = os.path.join(data_root, "_logs", fname)
            try:
                if os.path.exists(fpath):
                    with open(fpath, "r", encoding="utf-8") as f:
                        text = f.read()
                    result[agent] = {
                        "length": len(text),
                        "prompt": text,
                    }
            except Exception as e:
                result[agent] = {"error": str(e)}
        self._json(result)

    def _h_idle(self):
        """No-op: scheduling managed by PriorityQueue. Kept for backward compat."""
        self._json({"ok": True, "resumed": False})

    def _h_reflections(self):
        try:
            result = self.mind.tools.call("reflection_list", last_n=10)
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_insights(self):
        try:
            qs = parse_qs(urlparse(self.path).query)
            last_n = int(qs.get("limit", ["50"])[0])
            category = qs.get("category", [None])[0]
            result = self.mind.tools.introspection.list_insights(
                category=category, last_n=last_n)
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_tool_guard(self):
        """Статус ToolGuard: отключённые инструменты, circuit breaker, таймауты."""
        try:
            self._json(self.mind.tools.tool_guard_status())
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_token_stats(self):
        """GET /api/token_stats — статистика токенов: оценка, провайдер, расхождения, стоимость."""
        try:
            from token_tracker import token_tracker
            qs = parse_qs(urlparse(self.path).query)
            mode = qs.get("mode", ["summary"])[0]
            if mode == "full":
                self._json(token_tracker.get_stats())
            elif mode == "discrepancies":
                self._json(token_tracker.get_discrepancies())
            else:
                self._json(token_tracker.get_summary())
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_model_stats(self):
        """GET /api/model_stats — статистика по моделям из фида.

        Агрегирует feed-записи с data.llm_model: считает количество
        действий, типы событий, последнее использование для каждой модели.
        Объединяет с token_tracker для полной картины.
        """
        try:
            from token_tracker import token_tracker
            model_data = {}

            # ── 1. Из фида: кто что делал ──
            if self.mind.tools.feed:
                feed = self.mind.tools.feed
                entries = getattr(feed, '_entries', [])
                for entry in entries:
                    data = entry.get("data", {})
                    llm_model = data.get("llm_model")
                    if not llm_model:
                        continue
                    if llm_model not in model_data:
                        model_data[llm_model] = {
                            "actions": 0,
                            "by_type": {},
                            "last_used": None,
                            "first_used": None,
                        }
                    md = model_data[llm_model]
                    md["actions"] += 1
                    event_type = entry.get("type", "unknown")
                    md["by_type"][event_type] = md["by_type"].get(event_type, 0) + 1
                    ts = entry.get("ts")
                    if ts:
                        if md["last_used"] is None or ts > md["last_used"]:
                            md["last_used"] = ts
                        if md["first_used"] is None or ts < md["first_used"]:
                            md["first_used"] = ts

            # ── 2. Из token_tracker: токены и стоимость ──
            try:
                stats = token_tracker.get_stats()
                by_model = stats.get("by_model", {})
                for model_name, tk in by_model.items():
                    if model_name not in model_data:
                        model_data[model_name] = {
                            "actions": 0,
                            "by_type": {},
                            "last_used": None,
                            "first_used": None,
                        }
                    model_data[model_name]["tokens"] = {
                        "input": tk.get("est_input", 0),
                        "output": tk.get("est_output", 0),
                        "calls": tk.get("calls", 0),
                        "cost_est": tk.get("cost_est", 0.0),
                    }
            except Exception:
                pass

            self._json({
                "models": model_data,
                "total_models": len(model_data),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_lifecycle_stats(self):
        """GET /api/lifecycle_stats — lifecycle watchdog summary."""
        try:
            tools = getattr(self.mind, "tools", None)
            lifecycle_manager = getattr(tools, "lifecycle_manager", None)
            if lifecycle_manager is None:
                self._json({"error": "lifecycle manager not available"}, 503)
                return
            self._json(lifecycle_manager.stats())
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_person_metrics(self):
        """GET /api/metrics/person — UGVL.Person precision/latency/retrieval metrics."""
        try:
            tools = getattr(self.mind, "tools", None)
            entity_manager = getattr(tools, "entity_manager", None) or getattr(self.mind, "entity_manager", None)
            self._json(person_metrics_snapshot(entity_manager))
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_queue_status(self):
        """GET /api/queue — статус приоритетной очереди и executor."""
        try:
            executor = getattr(self.server, 'executor', None)
            if executor:
                self._json(executor.status())
            else:
                self._json({"error": "executor not available"}, 503)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_readiness_current(self):
        """GET /api/readiness/current — последний readiness_report.

        TC-8: GUI-карточка `Готовность Коана`. Возвращает последнюю
        запись entity-типа ``readiness_report`` (если есть) + текущий
        режим engine'а.
        """
        try:
            mind = self.mind
            em = getattr(mind, "entity_manager", None)
            current_mode = ""
            try:
                refs = getattr(mind.tools, "reflections", None)
                if refs is not None:
                    current_mode = getattr(refs, "_readiness_last_mode", "") or ""
            except Exception:
                pass

            payload = {
                "available": False,
                "current_mode": current_mode,
                "report": None,
            }
            if em is None or not em.has_type("readiness_report"):
                self._json(payload)
                return

            try:
                listing = em.list_entries(
                    "readiness_report", fields=["*"], limit=1, sort="-created_at",
                )
            except TypeError:
                # Older signatures may not support sort/limit; fall back.
                listing = em.list_entries("readiness_report", fields=["*"])

            items = listing.get("items", []) if isinstance(listing, dict) else []
            if items:
                # Если sort не поддержан — берём максимум по created_at вручную.
                latest = max(
                    items,
                    key=lambda it: it.get("created_at") or it.get("ts") or 0,
                )
                payload["available"] = True
                payload["report"] = {
                    "id": latest.get("id"),
                    "title": latest.get("title", ""),
                    "data": latest.get("data") or {},
                    "created_at": latest.get("created_at"),
                }
            self._json(payload)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_gui_screenshot(self):
        """GET /api/gui/screenshot — скриншот GUI через Playwright.

        Возвращает JSON с image_base64 (PNG) или ошибку.
        Используется MCP-клиентами (Copilot) для визуального анализа GUI.
        """
        try:
            refl = getattr(self.server, 'reflections', None)
            if refl and hasattr(refl, '_get_gui_screenshot_b64'):
                result = refl._get_gui_screenshot_b64()
                self._json(result)
            else:
                # Fallback: десктоп-скриншот через mss
                try:
                    import mss
                    from PIL import Image
                    import io
                    import base64 as b64mod
                    with mss.mss() as sct:
                        monitors = sct.monitors
                        monitor = monitors[1] if len(monitors) > 1 else monitors[0]
                        shot = sct.grab(monitor)
                        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                        buf = io.BytesIO()
                        img.save(buf, format="PNG", optimize=True)
                        b64 = b64mod.b64encode(buf.getvalue()).decode()
                        self._json({
                            "success": True,
                            "image_base64": b64,
                            "width": shot.width,
                            "height": shot.height,
                            "format": "png",
                            "source": "desktop",
                        })
                except Exception as e2:
                    self._json({"success": False,
                                "error": f"Скриншот недоступен: {e2}"}, 500)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_data_file(self):
        """GET /api/data/file?path=relative_path — отдать файл из data/ директории.

        Используется GUI для отображения скриншотов (self_review, digest).
        Разрешены только .png, .jpg, .jpeg, .webp файлы из data/.
        """
        try:
            from urllib.parse import parse_qs, unquote
            qs = parse_qs(urlparse(self.path).query)
            rel = unquote(qs.get("path", [""])[0]).replace("\\", "/").lstrip("/")
            # Some screenshot paths are stored with 'data/' prefix (relative to CWD,
            # not to data_root). Strip it since we already join with data_root below.
            if rel.startswith("data/"):
                rel = rel[len("data/"):]

            # Безопасность: только изображения, без path traversal
            allowed_exts = {".png", ".jpg", ".jpeg", ".webp"}
            ext = Path(rel).suffix.lower()
            if ext not in allowed_exts:
                self.send_error(403)
                return

            # Базовый каталог — data/ рядом с koan.exe
            data_root = None
            try:
                data_root = self.mind.tools.data_root
            except Exception:
                pass
            if not data_root:
                data_root = getattr(self.server, 'data_root', None)
            if not data_root:
                mind = getattr(self.server, 'mind', None)
                data_root = getattr(mind, '_data_dir', None) if mind else None
            if not data_root:
                data_root = "data"

            # Try absolute path first (screenshots often store full paths)
            abs_candidate = Path(rel) if Path(rel).is_absolute() else None
            if abs_candidate and abs_candidate.exists() and abs_candidate.is_file() \
                    and abs_candidate.suffix.lower() in allowed_exts:
                # Security: only serve images from known safe directories
                _resolved = abs_candidate.resolve()
                _safe_dirs = {"_screenshots", "_digest", "_self_review"}
                _allowed = any(d in _resolved.parts for d in _safe_dirs)
                if not _allowed:
                    # Also allow if inside data_root
                    try:
                        _resolved.relative_to(Path(data_root).resolve())
                        _allowed = True
                    except ValueError:
                        pass
                if _allowed:
                    full_path = abs_candidate
                else:
                    self.send_error(403)
                    return
            else:
                full_path = Path(data_root) / rel
                # Защита от path traversal: проверяем что итоговый путь внутри data_root
                try:
                    full_path.resolve().relative_to(Path(data_root).resolve())
                except ValueError:
                    self.send_error(403)
                    return

                if not full_path.exists() or not full_path.is_file():
                    self.send_error(404)
                    return

            resolved = full_path.resolve()
            server_root = getattr(getattr(self, 'server', None), 'resource_graph_root', None)
            if _is_graph_capture(full_path, server_root) or _is_graph_capture(resolved, server_root):
                self.send_error(403)
                return

            ctype_map = {
                ".png": "image/png", ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg", ".webp": "image/webp"
            }
            ctype = ctype_map.get(ext, "image/png")
            data = resolved.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_vector_stats(self):
        """GET /api/vector_stats — статистика VectorStore (RAG)."""
        try:
            vs = getattr(self.mind.tools, 'vector_store', None)
            if vs is None:
                self._json({"ready": False, "error": "VectorStore не инициализирован"})
            else:
                self._json(vs.get_stats())
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_vector_recall(self):
        """GET /api/vector_recall?q=...&top_k=5&min_score=0.25&type= — семантический поиск."""
        try:
            vs = getattr(self.mind.tools, 'vector_store', None)
            if vs is None or not vs.ready:
                self._json({"success": False, "error": "VectorStore не инициализирован"})
                return
            qs = parse_qs(urlparse(self.path).query)
            query = qs.get("q", [""])[0]
            top_k = int(qs.get("top_k", ["5"])[0])
            min_score = float(qs.get("min_score", ["0.25"])[0])
            type_filter = qs.get("type", [""])[0]
            if not query:
                self._json({"success": False, "error": "Параметр q обязателен"})
                return
            result = vs.recall(query, top_k=top_k, min_score=min_score, type_filter=type_filter)
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_vector_reindex(self):
        """POST /api/vector_reindex — полная переиндексация VectorStore."""
        try:
            vs = getattr(self.mind.tools, 'vector_store', None)
            if vs is None or not vs.ready:
                self._json({"success": False, "error": "VectorStore не инициализирован"})
                return
            result = vs.reindex_all()
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_rag_status(self):
        """GET /api/rag/status — полный статус RAG: VectorStore + Topic Vocabulary + теги."""
        try:
            vs = getattr(self.mind.tools, 'vector_store', None)
            if vs is None:
                self._json({"ready": False, "error": "VectorStore не инициализирован"})
                return
            stats = vs.get_stats() if vs.ready else {"ready": False}
            topic_ready = getattr(vs, 'topic_vocabulary_ready', False)
            # Topic list
            from vector_store import TOPIC_VOCABULARY
            result = {
                "ready": vs.ready,
                "topic_vocabulary_ready": topic_ready,
                "topic_count": len(TOPIC_VOCABULARY),
                "topics": list(TOPIC_VOCABULARY) if topic_ready else [],
                "stats": stats,
            }
            # Sample semantic tags for last indexed entity
            if topic_ready and vs.ready:
                try:
                    qs = parse_qs(urlparse(self.path).query)
                    sample_text = qs.get("q", [""])[0]
                    if sample_text:
                        result["sample_tags"] = vs.get_semantic_tags_for_text(
                            sample_text, top_k=5, min_score=0.25)
                except Exception:
                    pass
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)
