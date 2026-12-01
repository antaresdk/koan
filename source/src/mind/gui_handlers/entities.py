"""Entity CRUD handlers mixin — entity types, routing, builtin bridges."""

from datetime import datetime, timezone
import json
from pathlib import Path

from task_visibility import normalize_task_for_visibility
from tools import person_read_model
from world_fact_policy import apply_identity_world_fact_migration, preview_identity_world_fact_migration


def _person_last_contact_map(em) -> dict[str, str]:
    if em is None or not hasattr(em, "list_entries"):
        return {}
    episodes = {}
    for item in (em.list_entries("episode", fields=["*"]) or {}).get("items", []):
        if not isinstance(item, dict):
            continue
        data = dict(item.get("data") or {})
        episodes[str(item.get("id") or "")] = str(data.get("ts_end") or "")
    last_contact = {}
    for item in (em.list_entries("person_episode_link", fields=["*"]) or {}).get("items", []):
        if not isinstance(item, dict):
            continue
        data = dict(item.get("data") or {})
        person_id = str(data.get("person_id") or "").strip()
        episode_id = str(data.get("episode_id") or "").strip()
        ts_end = episodes.get(episode_id, "")
        if person_id and ts_end and ts_end > str(last_contact.get(person_id) or ""):
            last_contact[person_id] = ts_end
    return last_contact


class EntityHandlersMixin:
    """Handlers for /api/entities/* — CRUD + builtin type bridges."""

    def _h_persons(self, qs: dict):
        em = getattr(self.mind.tools, "entity_manager", None)
        if em is None or not hasattr(em, "has_type") or not em.has_type("person_profile"):
            return self._json({"error": "Type 'person_profile' not found"}, 404)
        query = (qs.get("q", [""])[0] or "").strip().lower()
        area = (qs.get("area", [""])[0] or "").strip().lower()
        importance_min = qs.get("importance_min", [""])[0]
        last_contact_days = qs.get("last_contact_days", [""])[0]
        try:
            importance_min_value = float(importance_min) if importance_min else None
        except (TypeError, ValueError):
            importance_min_value = None
        try:
            last_contact_days_value = int(last_contact_days) if last_contact_days else None
        except (TypeError, ValueError):
            last_contact_days_value = None

        profiles = (em.list_entries("person_profile", fields=["*"]) or {}).get("items", [])
        last_contact_map = _person_last_contact_map(em)
        now = datetime.now(timezone.utc)
        people = []
        areas = set()
        for entry in profiles:
            if not isinstance(entry, dict):
                continue
            data = dict(entry.get("data") or {})
            if str(data.get("status") or "").strip().lower() != "confirmed":
                continue
            person_id = str(entry.get("id") or "")
            display_name = (
                str(data.get("display_name") or "").strip()
                or str(entry.get("title") or "").strip()
                or f"person#{person_id}"
            )
            summary_short = str(data.get("summary_short") or "").strip()
            summary_medium = str(data.get("summary_medium") or "").strip()
            primary_area = str(data.get("primary_area") or "").strip()
            importance_score = float(data.get("importance_score") or 0.0)
            last_contact = str(last_contact_map.get(person_id) or "")
            if area and primary_area.lower() != area:
                continue
            if importance_min_value is not None and importance_score < importance_min_value:
                continue
            if last_contact_days_value is not None:
                if not last_contact:
                    continue
                try:
                    ts = datetime.fromisoformat(last_contact.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if (now - ts).days > last_contact_days_value:
                    continue
            haystack = " ".join([display_name, summary_short, summary_medium, primary_area]).lower()
            if query and query not in haystack:
                continue
            if primary_area:
                areas.add(primary_area)
            people.append({
                "id": int(person_id),
                "display_name": display_name,
                "summary_short": summary_short,
                "summary_medium": summary_medium,
                "primary_area": primary_area,
                "importance_score": importance_score,
                "identity_confidence": float(data.get("identity_confidence") or 0.0),
                "last_contact": last_contact,
                "status": str(data.get("status") or ""),
            })
        people.sort(key=lambda item: (float(item.get("importance_score") or 0.0), item.get("last_contact") or "", item.get("display_name") or ""), reverse=True)
        self._json({"persons": people, "areas": sorted(areas)})

    def _h_person_detail(self, path: str):
        parts = path.replace("/api/person/", "").strip("/").split("/")
        if len(parts) != 1 or not parts[0]:
            return self.send_error(404)
        try:
            person_id = int(parts[0])
        except (TypeError, ValueError):
            return self._json({"error": f"Invalid person id '{parts[0]}'"}, 400)
        em = getattr(self.mind.tools, "entity_manager", None)
        if em is None or not hasattr(em, "has_type") or not em.has_type("person_profile"):
            return self._json({"error": "Type 'person_profile' not found"}, 404)
        person = person_read_model.person_get(person_id, get_entry=em.get_entry, list_entries=em.list_entries)
        explain = person_read_model.person_explain(person_id, get_entry=em.get_entry, list_entries=em.list_entries)
        episodes = person_read_model.person_episodes(person_id, get_entry=em.get_entry, list_entries=em.list_entries, limit=20)
        if person is None or explain is None:
            return self._json({"error": f"Person #{person_id} not found"}, 404)
        profile = dict(person.get("profile") or {})
        blacklisted = bool(profile.get("conversation_blacklisted"))
        self._json({
            "person_id": str(person_id),
            "profile": profile,
            "summary_medium": str(profile.get("summary_medium") or ""),
            "identifiers": person.get("identifiers") or [],
            "episode_count": int(person.get("episode_count") or 0),
            "episodes": episodes,
            "explain": explain,
            "state_history": list(profile.get("state_history") or []),
            "actions": [
                {"id": "forget", "label": "Forget", "locked": False},
                {
                    "id": "unblacklist_conversations" if blacklisted else "blacklist_conversations",
                    "label": "Allow Conversations" if blacklisted else "Don't Write Conversations",
                    "locked": False,
                },
                {"id": "confirm", "label": "Confirm", "locked": True},
                {"id": "split", "label": "Split", "locked": True},
                {"id": "merge", "label": "Merge", "locked": True},
                {"id": "archive", "label": "Archive", "locked": True},
            ],
        })

    def _h_person_forget_preview(self, path: str):
        parts = path.replace("/api/person/", "").strip("/").split("/")
        if len(parts) != 2 or parts[1] != "forget_preview":
            return self.send_error(404)
        resolver = getattr(self.mind, "person_resolver", None)
        if resolver is None or not hasattr(resolver, "preview_forget_person"):
            return self._json({"error": "Person resolver unavailable"}, 503)
        try:
            result = resolver.preview_forget_person(parts[0])
        except Exception as exc:
            return self._json({"error": str(exc)}, 500)
        self._json(result, 200 if result.get("success") else 404)

    def _h_person_action(self, path: str):
        parts = path.replace("/api/person/", "").strip("/").split("/")
        if len(parts) != 2 or parts[1] != "action":
            return self.send_error(404)
        resolver = getattr(self.mind, "person_resolver", None)
        if resolver is None:
            return self._json({"error": "Person resolver unavailable"}, 503)
        body = self._body()
        action = str(body.get("action") or "").strip()
        if not action:
            return self._json({"error": "No person action"}, 400)
        try:
            if action == "forget":
                result = resolver.forget(parts[0])
            elif action == "blacklist_conversations":
                result = resolver.set_person_conversation_blacklist(parts[0], enabled=True)
            elif action == "unblacklist_conversations":
                result = resolver.set_person_conversation_blacklist(parts[0], enabled=False)
            else:
                return self._json({"error": f"Unsupported person action '{action}'"}, 400)
        except Exception as exc:
            return self._json({"error": str(exc)}, 500)
        self._json(result, 200 if result.get("success") else 400)

    def _h_person_state_history(self, path: str):
        """GET /api/person/<id>/state_history — status transitions for person_profile."""
        parts = path.replace("/api/person/", "").strip("/").split("/")
        if len(parts) != 2 or parts[1] != "state_history":
            return self.send_error(404)
        try:
            person_id = int(parts[0])
        except (TypeError, ValueError):
            return self._json({"error": f"Invalid person id '{parts[0]}'"}, 400)
        em = getattr(self.mind.tools, "entity_manager", None)
        if em is None or not hasattr(em, "has_type") or not em.has_type("person_profile"):
            return self._json({"error": "Type 'person_profile' not found"}, 404)
        try:
            result = em.get_entry("person_profile", person_id)
        except Exception as exc:
            return self._json({"error": str(exc)}, 500)
        entry = None
        if isinstance(result, dict) and result.get("entry"):
            entry = result.get("entry")
        elif isinstance(result, dict) and result.get("success") and "entry" in result:
            entry = result["entry"]
        elif isinstance(result, dict):
            entry = result
        if not isinstance(entry, dict):
            return self._json({"error": f"Person #{person_id} not found"}, 404)
        data = dict(entry.get("data") or {})
        state_history = data.get("state_history") if isinstance(data.get("state_history"), list) else []
        self._json({"person_id": str(person_id), "state_history": state_history})

    def _h_world_fact_identity_migration_preview(self):
        em = getattr(self.mind.tools, "entity_manager", None)
        if em is None:
            return self._json({"error": "Entity manager unavailable"}, 503)
        result = preview_identity_world_fact_migration(em)
        self._json(result, 200 if result.get("success") else 400)

    def _h_world_fact_identity_migration_action(self):
        em = getattr(self.mind.tools, "entity_manager", None)
        if em is None:
            return self._json({"error": "Entity manager unavailable"}, 503)
        body = self._body()
        action = str(body.get("action") or "").strip().lower()
        if action != "apply":
            return self._json({"error": f"Unsupported world_fact migration action '{action}'"}, 400)
        result = apply_identity_world_fact_migration(em)
        self._json(result, 200 if result.get("success") else 400)

    def _h_entity_types(self):
        """Список всех типов сущностей."""
        try:
            em = self.mind.tools.entity_manager
            types_list = em.list_types()
            # Дополняем ВСЕ типы реальными счётчиками
            for t in types_list:
                tid = t["type"]
                try:
                    if tid == "tasks":
                        t["entries_count"] = len(self.mind.tools.task_stack.list_tasks())
                    elif tid == "reviews":
                        rm = self.mind.tools.review_manager
                        r = rm.list_all_reviews(last_n=9999)
                        t["entries_count"] = r.get("count", 0)
                    elif tid == "memory":
                        prov = self.mind.tools._entity_providers.get("memories")
                        if prov:
                            t["entries_count"] = len(prov.list_memories())
                    elif tid == "context":
                        prov = self.mind.tools._entity_providers.get("contexts")
                        if prov:
                            t["entries_count"] = len(prov.list_contexts())
                    elif tid == "journal":
                        j = self.mind.tools.introspection.get_journal(last_n=1)
                        t["entries_count"] = j.get("total", 0)
                    elif tid == "logs":
                        from logger import log
                        log_dir = getattr(log, '_log_dir', None)
                        if log_dir:
                            t["entries_count"] = len(list(Path(str(log_dir)).glob("koan_*.log")))
                    elif tid == "config":
                        cfg_dir = self.mind.tools._config_dir
                        if cfg_dir and cfg_dir.exists():
                            t["entries_count"] = len(list(cfg_dir.glob("*.json")))
                except Exception:
                    pass
            # Добавляем insights как виртуальный тип
            try:
                ins = self.mind.tools.introspection.list_insights(last_n=9999)
                types_list.append({
                    "type": "insights",
                    "icon": "💡",
                    "title": "Инсайты",
                    "description": "Уроки, наблюдения и выводы из размышлений и ревью.",
                    "builtin": True,
                    "entries_count": ins.get("count", 0),
                })
            except Exception:
                pass
            self._json({"types": types_list})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_get(self, path: str, qs: dict):
        """GET /api/entities/<type> — список записей, /api/entities/<type>/<id> — одна запись."""
        parts = path.replace("/api/entities/", "").strip("/").split("/")
        if not parts or not parts[0] or parts[0] == "types":
            return self.send_error(404)
        type_id = parts[0]
        em = self.mind.tools.entity_manager

        # ── Виртуальные / builtin типы с собственными провайдерами ──
        _builtin_routes = {
            "insights": self._route_entity_insights,
            "memory": self._route_entity_memory,
            "context": self._route_entity_context,
            "journal": self._route_entity_journal,
            "logs": self._route_entity_logs,
            "config": self._route_entity_config,
            "tasks": self._route_entity_tasks,
            "reviews": self._route_entity_reviews,
        }
        if type_id in _builtin_routes:
            return _builtin_routes[type_id](parts, qs)

        if not em.has_type(type_id):
            return self._json({"error": f"Type '{type_id}' not found"}, 404)

        try:
            if len(parts) >= 2:
                # GET /api/entities/<type>/<id>
                result = em.get_entry(type_id, int(parts[1]))
                if isinstance(result, dict) and result.get("success") and "entry" in result:
                    self._json({"entry": result["entry"]})
                elif isinstance(result, dict) and result.get("entry"):
                    self._json({"entry": result["entry"]})
                elif result:
                    self._json({"entry": result})
                else:
                    self._json({"error": f"Entry #{parts[1]} not found"}, 404)
            else:
                # GET /api/entities/<type>?q=search&limit=N&offset=N
                # &sort=field&order=asc|desc&filter_field=X&filter_value=Y&fields=*
                query = qs.get("q", [""])[0]
                limit = int(qs.get("limit", ["0"])[0] or 0)
                offset = int(qs.get("offset", ["0"])[0] or 0)
                sort_by = qs.get("sort", [""])[0]
                sort_order = qs.get("order", ["desc"])[0]
                filter_field = qs.get("filter_field", [""])[0]
                filter_value = qs.get("filter_value", [""])[0]
                fields_raw = qs.get("fields", [""])[0]
                fields = fields_raw.split(",") if fields_raw else None

                if query:
                    result = em.search_entries(type_id, query,
                                               limit=limit, offset=offset,
                                               sort_by=sort_by, sort_order=sort_order)
                    entries = result.get("results", []) if isinstance(result, dict) else result
                else:
                    result = em.list_entries(type_id,
                                             limit=limit, offset=offset,
                                             sort_by=sort_by, sort_order=sort_order,
                                             filter_field=filter_field, filter_value=filter_value,
                                             fields=fields)
                    entries = result.get("items", []) if isinstance(result, dict) else result

                resp = {"type": type_id, "entries": entries}
                # Include pagination metadata
                if isinstance(result, dict):
                    for k in ("total", "filtered", "offset", "limit", "count"):
                        if k in result:
                            resp[k] = result[k]
                self._json(resp)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_tasks(self, parts, qs):
        """Мост: builtin tasks → task_stack."""
        ts = self.mind.tools.task_stack
        try:
            if len(parts) >= 2:
                # GET /api/entities/tasks/<id>
                task_id = int(parts[1])
                tasks = [normalize_task_for_visibility(item) for item in ts.list_tasks()]
                task = next((t for t in tasks if t.get("id") == task_id), None)
                if task:
                    self._json({"entry": {
                        "id": task["id"],
                        "title": task.get("compact_title") or task.get("title", ""),
                        "description": task.get("description", ""),
                        "data": {k: v for k, v in task.items() if k not in ("id", "title", "description")},
                        "created_at": task.get("created_at", ""),
                        "updated_at": task.get("started_at", task.get("created_at", "")),
                    }})
                else:
                    self._json({"error": f"Task #{task_id} not found"}, 404)
            else:
                # GET /api/entities/tasks
                tasks = [normalize_task_for_visibility(item) for item in ts.list_tasks()]
                query = qs.get("q", [""])[0].lower()
                if query:
                    tasks = [t for t in tasks if query in (t.get("title", "") + " " + t.get("description", "")).lower()]
                entries = [{"id": t["id"], "title": t.get("compact_title") or t.get("title", "")} for t in tasks]
                self._json({"type": "tasks", "entries": entries})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_insights(self, parts, qs):
        """Мост: insights → introspection (виртуальный тип сущности)."""
        try:
            result = self.mind.tools.introspection.list_insights(last_n=9999)
            all_insights = result.get("insights", [])
            if len(parts) >= 2:
                # GET /api/entities/insights/<index>
                idx = int(parts[1])
                if 0 <= idx < len(all_insights):
                    ins = all_insights[idx]
                    self._json({"entry": {
                        "id": idx,
                        "title": ins.get("text", "")[:80],
                        "description": ins.get("text", ""),
                        "data": ins.get("extra", {}),
                        "created_at": ins.get("time", ""),
                    }})
                else:
                    self._json({"error": f"Insight #{idx} not found"}, 404)
            else:
                # GET /api/entities/insights?q=search
                query = qs.get("q", [""])[0].lower()
                if query:
                    all_insights = [i for i in all_insights if query in i.get("text", "").lower()]
                entries = [{"id": idx, "title": i.get("text", "")[:80],
                            "data": i.get("extra", {})}
                           for idx, i in enumerate(all_insights)]
                self._json({"type": "insights", "entries": entries})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_reviews(self, parts, qs):
        """Мост: reviews → review_manager (rich data)."""
        rm = self.mind.tools.review_manager
        try:
            if len(parts) >= 2:
                # GET /api/entities/reviews/<id>
                review = rm.get_review(int(parts[1]))
                if review:
                    self._json({"entry": review})
                else:
                    self._json({"error": f"Review #{parts[1]} not found"}, 404)
            else:
                # GET /api/entities/reviews
                result = rm.list_all_reviews(last_n=200)
                items = result.get("items", [])
                query = qs.get("q", [""])[0].lower()
                if query:
                    items = [
                        i for i in items if query in (
                            i.get("title", "") + " " + i.get("description", "")
                            + " " + i.get("verdict", "")
                        ).lower()]
                entries = []
                for i in items:
                    entries.append({
                        "id": i["id"],
                        "title": i.get("title", ""),
                        "description": i.get("description", ""),
                        "review_type": i.get("review_type", ""),
                        "status": i.get("status", ""),
                        "result": i.get("result", ""),
                        "verdict": i.get("verdict", ""),
                        "action_taken": i.get("action_taken", ""),
                        "spawned_task_id": i.get("spawned_task_id", ""),
                        "created": i.get("created", ""),
                    })
                self._json({"type": "reviews", "entries": entries})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_memory(self, parts, qs):
        """Мост: builtin memory → Memory provider."""
        try:
            prov = self.mind.tools._entity_providers.get("memories")
            if not prov:
                return self._json({"type": "memory", "entries": []})
            memories = prov.list_memories()
            if len(parts) >= 2:
                mid = parts[1]
                mem = prov.load(mid)
                if isinstance(mem, dict) and "error" not in mem:
                    self._json({"entry": {
                        "id": mem.get("id", mid), "title": mem.get("task", mid),
                        "description": f"Статус: {mem.get('status', '?')}, Прогресс: {mem.get('progress', {})}",
                        "data": {k: v for k, v in mem.items() if k not in ("id", "task")},
                        "created_at": mem.get("created", ""),
                    }})
                else:
                    self._json({"error": f"Memory '{mid}' not found"}, 404)
            else:
                query = qs.get("q", [""])[0].lower()
                if query:
                    memories = [m for m in memories if query in (m.get("task", "") + " " + m.get("id", "")).lower()]
                entries = [{"id": m.get("id", "?"), "title": m.get("task", "?"),
                            "description": f"{m.get('status', '?')} | {m.get('progress', '?')}"} for m in memories]
                self._json({"type": "memory", "entries": entries})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_context(self, parts, qs):
        """Мост: builtin context → ContextStore (обработанные контексты)."""
        try:
            ctx_store = getattr(self.server, 'context_store', None)
            if not ctx_store:
                return self._json({"type": "context", "entries": []})

            if len(parts) >= 2:
                ctx = ctx_store.get(int(parts[1]))
                if ctx:
                    summary = ctx.get("summary") or ctx.get("processed_text", "")
                    self._json({"entry": {
                        "id": ctx["id"],
                        "title": f"Контекст #{ctx['id']}: {ctx.get('source_type', '')}#{ctx.get('source_id', '')}",
                        "description": summary[:500],
                        "data": {k: v for k, v in ctx.items() if k not in ("raw",)},
                        "created_at": ctx.get("created_at", ""),
                    }})
                else:
                    self._json({"error": f"Context #{parts[1]} not found"}, 404)
            else:
                query = qs.get("q", [""])[0].lower()
                all_ctx = ctx_store.list_contexts(limit=200)
                if query:
                    all_ctx = [c for c in all_ctx if query in (
                        c.get("summary", "") + str(c.get("source_id", ""))
                    ).lower()]
                entries = [{
                    "id": c.get("id", 0),
                    "title": f"Контекст #{c['id']}: {c.get('source_type', '')}#{c.get('source_id', '')}",
                    "description": (c.get("summary") or "")[:200],
                    "data": {"context_status": c.get("context_status"),
                             "content_type": c.get("content_type"),
                             "source_type": c.get("source_type"),
                             "source_id": c.get("source_id")},
                    "created_at": c.get("created_at", ""),
                } for c in all_ctx]
                self._json({"type": "context", "entries": entries})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_journal(self, parts, qs):
        """Мост: builtin journal → introspection journal."""
        try:
            intro = self.mind.tools.introspection
            if len(parts) >= 2:
                # Получаем запись по индексу (от конца)
                idx = int(parts[1])
                j = intro.get_journal(last_n=9999)
                all_entries = j.get("entries", [])
                if 0 <= idx < len(all_entries):
                    e = all_entries[idx]
                    self._json({"entry": {
                        "id": idx, "title": f"[{e.get('category', '')}] {e.get('text', '')[:80]}",
                        "description": e.get("text", ""),
                        "data": e.get("extra", {}),
                        "created_at": e.get("time", ""),
                    }})
                else:
                    self._json({"error": f"Journal entry #{idx} not found"}, 404)
            else:
                j = intro.get_journal(last_n=200)
                entries_raw = j.get("entries", [])
                query = qs.get("q", [""])[0].lower()
                if query:
                    entries_raw = [
                        e for e in entries_raw if query in (
                            e.get("text", "") + " " + e.get("category", "")
                        ).lower()]
                entries = [{"id": idx, "title": f"[{e.get('category', '')}] {e.get('text', '')[:80]}",
                            "description": e.get("time", "")} for idx, e in enumerate(entries_raw)]
                self._json({"type": "journal", "entries": entries, "total": j.get("total", 0)})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_logs(self, parts, qs):
        """Мост: builtin logs → лог-файлы."""
        try:
            from logger import log
            log_dir = getattr(log, '_log_dir', None)
            if not log_dir:
                return self._json({"type": "logs", "entries": []})
            log_dir = Path(str(log_dir))
            log_files = sorted(log_dir.glob("koan_*.log"), key=lambda f: f.stat().st_mtime, reverse=True)
            if len(parts) >= 2:
                idx = int(parts[1])
                if 0 <= idx < len(log_files):
                    lf = log_files[idx]
                    text = lf.read_text(encoding="utf-8", errors="replace")[-10000:]  # последние 10K символов
                    self._json({"entry": {
                        "id": idx, "title": lf.name,
                        "description": text,
                        "data": {"size": lf.stat().st_size, "modified": lf.stat().st_mtime},
                        "created_at": lf.name.replace("koan_", "").replace(".log", ""),
                    }})
                else:
                    self._json({"error": f"Log #{idx} not found"}, 404)
            else:
                entries = [{"id": idx, "title": lf.name,
                            "description": f"{lf.stat().st_size // 1024} KB"} for idx, lf in enumerate(log_files)]
                self._json({"type": "logs", "entries": entries})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_config(self, parts, qs):
        """Мост: builtin config → файлы конфигурации."""
        try:
            cfg_dir = self.mind.tools._config_dir
            if not cfg_dir or not cfg_dir.exists():
                return self._json({"type": "config", "entries": []})
            cfg_files = sorted(cfg_dir.glob("*.json"))
            if len(parts) >= 2:
                idx = int(parts[1])
                if 0 <= idx < len(cfg_files):
                    cf = cfg_files[idx]
                    try:
                        data = json.loads(cf.read_text(encoding="utf-8"))
                    except Exception:
                        data = {}
                    self._json({"entry": {
                        "id": idx, "title": cf.stem,
                        "description": json.dumps(data, ensure_ascii=False, indent=2)[:5000],
                        "data": data,
                        "created_at": "",
                    }})
                else:
                    self._json({"error": f"Config #{idx} not found"}, 404)
            else:
                entries = [{"id": idx, "title": cf.stem,
                            "description": f"{cf.stat().st_size} байт"} for idx, cf in enumerate(cfg_files)]
                self._json({"type": "config", "entries": entries})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_tasks_post(self, action: str):
        """Мост: POST builtin tasks → task_stack (create/update/delete)."""
        ts = self.mind.tools.task_stack
        body = self._body()
        try:
            if action == "create":
                title = body.get("title", "").strip()
                if not title:
                    return self._json({"error": "No title"}, 400)
                desc = body.get("description", "")
                priority = body.get("priority", "normal")
                data = body.get("data", {})
                if data.get("priority"):
                    priority = data["priority"]
                result = ts.add(title=title, description=desc, priority=priority)
                self._json({"ok": True, "entry": result})
            elif action == "update":
                entry_id = body.get("id")
                if not entry_id:
                    return self._json({"error": "No entry id"}, 400)
                kwargs = {}
                if "title" in body:
                    kwargs["title"] = body["title"]
                if "description" in body:
                    kwargs["description"] = body["description"]
                if "data" in body and isinstance(body["data"], dict):
                    if "priority" in body["data"]:
                        kwargs["priority"] = body["data"]["priority"]
                    if "status" in body["data"]:
                        kwargs["status"] = body["data"]["status"]
                result = ts.update(int(entry_id), **kwargs)
                self._json({"ok": True, "entry": result})
            elif action == "delete":
                entry_id = body.get("id")
                if not entry_id:
                    return self._json({"error": "No entry id"}, 400)
                ok = ts.remove(int(entry_id))
                self._json({"ok": ok})
            else:
                self.send_error(404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _route_entity_post(self, path: str):
        """POST /api/entities/<type>/create|update|delete."""
        parts = path.replace("/api/entities/", "").strip("/").split("/")
        if len(parts) < 2:
            return self.send_error(404)
        type_id, action = parts[0], parts[1]
        em = self.mind.tools.entity_manager
        if not em.has_type(type_id):
            return self._json({"error": f"Type '{type_id}' not found"}, 404)

        # ── Builtin: tasks → делегируем в task_stack ──
        if type_id == "tasks":
            return self._route_entity_tasks_post(action)

        body = self._body()
        try:
            if action == "create":
                title = body.get("title", "").strip()
                desc = body.get("description", "")
                data = body.get("data", {})
                result = em.add_entry(type_id, title, desc, **data)
                self._json({"ok": True, "entry": result})
            elif action == "update":
                entry_id = body.get("id")
                if not entry_id:
                    return self._json({"error": "No entry id"}, 400)
                updates = {}
                if "title" in body:
                    updates["title"] = body["title"]
                if "description" in body:
                    updates["description"] = body["description"]
                if "data" in body:
                    updates["data"] = body["data"]
                result = em.update_entry(type_id, int(entry_id), **updates)
                self._json({"ok": True, "entry": result})
            elif action == "delete":
                entry_id = body.get("id")
                if not entry_id:
                    return self._json({"error": "No entry id"}, 400)
                # Кнопка «Удалить» в окне — слово человека: запись с файлами уходит вместе с ними
                # (ARCH-3437 С11, «Q-170 в»).
                result = em.remove_entry(type_id, int(entry_id), confirmed_by_human=True)
                ok = bool(isinstance(result, dict) and result.get("success"))
                self._json({**(result if isinstance(result, dict) else {}), "ok": ok}, 200 if ok else 409)
            elif action == "keep":
                entry_id = body.get("id")
                if not entry_id:
                    return self._json({"error": "No entry id"}, 400)
                result = em.keep_entry(type_id, int(entry_id))
                ok = bool(result.get("success"))
                self._json({**result, "ok": ok}, 200 if ok else 409)
            else:
                self.send_error(404)
        except Exception as e:
            self._json({"error": str(e)}, 500)
