"""
research.py — режим исследования ресурсов пользователя и их подресурсов.
"""

import json
import re
import time
from typing import Any, Dict, List, Optional

from logger import log
from ..constants import MODE_RESEARCH, CHAIN_BALANCER


RESOURCE_PROFILE_ENTITY_TYPE = "resource_profiles"
RESOURCE_PROFILE_SCHEMA = {
    "resource_ref":        {"type": "string", "required": True,  "description": "Ссылка на ресурс resources#id"},
    "domain":              {"type": "string", "required": True,  "description": "Домен ресурса"},
    "service_type":        {"type": "string", "required": False, "description": "Тип сервиса"},
    "subresource": {
        "type": "string",
        "required": False,
        "description": "Подресурс: группа, организация, канал, раздел",
    },
    "role":                {"type": "string", "required": False, "description": "Основная роль пользователя"},
    "roles":               {"type": "list",   "required": False, "description": "Набор ролей пользователя"},
    "access_level": {
        "type": "string",
        "required": False,
        "description": "Уровень доступа: owner/admin/member/observer/unknown",
    },
    "api_reference":       {"type": "string", "required": False, "description": "URL или описание найденного API/docs"},
    "api_notes": {
        "type": "string",
        "required": False,
        "description": "Что удалось понять о программном доступе",
    },
    "content_kinds":       {"type": "list",   "required": False, "description": "Типы контента/объектов в ресурсе"},
    "status": {
        "type": "string",
        "required": False,
        "description": "Статус знания: draft/observed/confirmed",
    },
    "last_seen_at": {
        "type": "string",
        "required": False,
        "description": "Когда ресурс или подресурс был замечен",
    },
    "last_opened_at": {
        "type": "string",
        "required": False,
        "description": "Когда ресурс был открыт пользователем",
    },
    "last_researched_at":  {"type": "string", "required": False, "description": "Последнее исследование"},
    "notes":               {"type": "string", "required": False, "description": "Сводка знаний и гипотез"},
}

RESOURCE_OBSERVATION_ENTITY_TYPE = "resource_observations"
RESOURCE_OBSERVATION_SCHEMA = {
    "resource_ref":        {"type": "string", "required": True,  "description": "Ссылка на ресурс resources#id"},
    "observation_type": {
        "type": "string",
        "required": True,
        "description": "Тип: incoming/opened/activity/api/content/role",
    },
    "source_kind": {
        "type": "string",
        "required": False,
        "description": "Источник: programmatic/activity/api/vision/manual",
    },
    "url":                 {"type": "string", "required": False, "description": "URL наблюдения"},
    "summary":             {"type": "string", "required": False, "description": "Краткая сводка"},
    "content_text":        {"type": "string", "required": False, "description": "Извлечённый контент или дайджест"},
    "why_relevant":        {"type": "string", "required": False, "description": "Почему это важно для пользователя"},
    "detected_role":       {"type": "string", "required": False, "description": "Роль, замеченная в наблюдении"},
    "status":              {"type": "string", "required": False, "description": "new/opened/changed/known"},
    "observed_at":         {"type": "string", "required": False, "description": "Когда сделано наблюдение"},
    "raw_json":            {"type": "string", "required": False, "description": "Сериализованные метаданные"},
}

RESEARCH_TOPIC_ENTITY_TYPE = "research_topics"
RESEARCH_TOPIC_SCHEMA = {
    "area": {
        "type": "string",
        "required": False,
        "description": "Область: resources/roles/apis/activity/content",
    },
    "priority":            {"type": "string", "required": False, "description": "Приоритет: high/normal/low"},
    "reason":              {"type": "string", "required": False, "description": "Почему тема появилась"},
    "resource_ref":        {"type": "string", "required": False, "description": "Связанный ресурс resources#id"},
    "reflection_prompt":   {"type": "string", "required": False, "description": "Промпт для размышлений по теме"},
    "category":            {"type": "string", "required": False, "description": "Категория для reflect"},
    "enabled":             {"type": "boolean", "required": False, "description": "Включена ли тема"},
    "last_used_at":        {"type": "string", "required": False, "description": "Когда тема использовалась"},
}


class ResearchMixin:
    """Mixin: программные исследования ресурсов пользователя."""

    _ROLE_PATTERNS = [
        (r"\b(owner|founder|creator|владелец|создател[ья])\b", "owner"),
        (r"\b(admin|administrator|админ|администратор|moderator|модератор)\b", "admin"),
        (r"\b(editor|редактор|maintainer|manager|manager role|менеджер)\b", "editor"),
        (r"\b(member|участник|subscriber|подписчик|user)\b", "member"),
        (r"\b(viewer|reader|наблюдатель|guest|гость)\b", "observer"),
    ]

    _SUBRESOURCE_PATTERNS = [
        (
            r"(?:group|channel|chat|server|workspace|organization|org|repo|repository|project|team|community|space|"
            r"folder|board|канал|чат|группа|сообщество|проект|команда|организац[ияии]|репозиторий)"
            r"\s*[:#-]?\s*([A-Za-zА-Яа-я0-9_./ -]{2,80})"
        ),
        r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
    ]

    _CONTENT_KIND_PATTERNS = {
        "messages": r"\b(message|сообщени|chat|reply|thread)\b",
        "notifications": r"\b(notification|уведомлен|inbox)\b",
        "posts": r"\b(post|article|пост|стать[яи])\b",
        "issues": r"\b(issue|ticket|задач[аи])\b",
        "pull_requests": r"\b(pull request|merge request|pr\b|mr\b)\b",
        "repositories": r"\b(repo|repository|репозитор)\b",
        "groups": r"\b(group|channel|team|workspace|групп|канал|команд)\b",
    }

    def _ensure_research_entities(self):
        em = getattr(self, '_entity_manager', None)
        if not em:
            return
        specs = [
            (RESOURCE_PROFILE_ENTITY_TYPE, "Профили ресурсов", "🧭", RESOURCE_PROFILE_SCHEMA,
             "Память о ресурсах пользователя, ролях, подресурсах и API."),
            (RESOURCE_OBSERVATION_ENTITY_TYPE, "Наблюдения по ресурсам", "📥", RESOURCE_OBSERVATION_SCHEMA,
             "Что пришло, что было открыто, что изменилось и почему это важно."),
            (RESEARCH_TOPIC_ENTITY_TYPE, "Темы исследований", "🧩", RESEARCH_TOPIC_SCHEMA,
             "Динамические темы для исследований и размышлений вокруг пользователя."),
        ]
        tm = getattr(self, '_tools_manager', None)
        for type_id, title, icon, schema, desc in specs:
            try:
                if not em.has_type(type_id):
                    em.create_type(type_id=type_id, title=title, description=desc, icon=icon, schema=schema)
                    if tm and hasattr(tm, '_register_entity_tools_for'):
                        tm._register_entity_tools_for(type_id)
                else:
                    em.update_type(type_id, schema=schema)
            except Exception as e:
                log.warn("research", f"Не удалось создать/обновить {type_id}: {e}")

    def _do_research(self):
        if self._interrupted():
            return
        self._active = True
        self._current_mode = MODE_RESEARCH
        self._stats["research_cycles"] = self._stats.get("research_cycles", 0) + 1
        self._push_activity("research_start", "Исследование ресурсов пользователя")

        self._ensure_research_entities()
        stack = getattr(self, '_research_stack', None)
        if not stack:
            return

        item = stack.pop()
        if not item:
            return

        feed_entry = self._push_feed(
            "research_started",
            f"🧭 Исследование: {item.get('title', 'без названия')}",
            item.get("description", ""),
            {"status": "running", "research_id": item.get("id")},
            source="research_engine",
            context_ref=item.get("context_ref", ""),
            chain=CHAIN_BALANCER,
        )
        feed_eid = feed_entry["id"] if feed_entry else None

        try:
            resource = self._research_pick_resource(item)
            if not resource:
                stack.fail(item["id"], "Не найден ресурс для исследования")
                if feed_eid:
                    self._update_feed(feed_eid, body="⚠ Не найден ресурс для исследования", data={"status": "failed"})
                return

            programmatic = self._research_collect_programmatic(resource)
            activity = self._research_collect_activity(resource)
            api_notes = self._research_search_api(resource)
            inferred = self._research_infer_facts(resource, item, programmatic, activity, api_notes)

            summary = self._research_build_summary(resource, item, programmatic, activity, api_notes, inferred)
            self._research_upsert_profile(resource, item, summary, api_notes, activity, inferred)
            self._research_save_observation(resource, item, summary, programmatic, activity, api_notes, inferred)
            self._research_seed_topic(resource, item, summary)

            stack.complete(item["id"], summary)
            resource_label = resource.get("label", resource.get("domain", "ресурс"))
            self._push_activity("research_done", f"Исследование завершено: {resource_label}")
            if feed_eid:
                self._update_feed(feed_eid,
                    title=f"🧭 Исследование: {resource_label}",
                    body=summary,
                    data={"status": "done", "resource_ref": f"resources#{resource.get('id')}",
                          "role": inferred.get("primary_role", "unknown"),
                          "subresource": inferred.get("subresource", "")})
        except Exception as e:
            log.warn("research", f"Ошибка исследования: {e}")
            stack.fail(item["id"], str(e))
            self._push_activity("research_done", f"Исследование завершилось ошибкой: {e}")
            if feed_eid:
                self._update_feed(feed_eid, body=f"❌ {e}", data={"status": "failed"})
        finally:
            self._active = False
            self._current_mode = None

    def _research_normalize_text(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            parts = []
            for k in ("title", "text", "name", "label", "snippet", "body", "url"):
                if value.get(k):
                    parts.append(str(value.get(k)))
            return " | ".join(parts)
        if isinstance(value, list):
            return " | ".join(self._research_normalize_text(v) for v in value if v)
        return str(value)

    def _research_extract_roles(self, text: str) -> List[str]:
        found = []
        text_l = (text or "").lower()
        for pattern, role in self._ROLE_PATTERNS:
            if re.search(pattern, text_l, re.I):
                found.append(role)
        uniq = []
        for role in found:
            if role not in uniq:
                uniq.append(role)
        return uniq

    def _research_extract_subresource(self, text: str) -> str:
        if not text:
            return ""
        for pattern in self._SUBRESOURCE_PATTERNS:
            m = re.search(pattern, text, re.I)
            if m:
                candidate = (m.group(1) or "").strip(" :-–—[](){}\n\t")
                if 2 <= len(candidate) <= 80:
                    return candidate
        return ""

    def _research_extract_content_kinds(self, text: str) -> List[str]:
        text_l = (text or "").lower()
        kinds = []
        for name, pattern in self._CONTENT_KIND_PATTERNS.items():
            if re.search(pattern, text_l, re.I):
                kinds.append(name)
        return kinds

    def _research_infer_facts(self, resource: Dict[str, Any], item: Dict[str, Any],
                              programmatic: Dict[str, Any], activity: Dict[str, Any],
                              api_notes: Dict[str, Any]) -> Dict[str, Any]:
        texts = [
            self._research_normalize_text(item.get("title")),
            self._research_normalize_text(item.get("description")),
            self._research_normalize_text(programmatic.get("items", [])),
            self._research_normalize_text(programmatic.get("navigation", [])),
            self._research_normalize_text(programmatic.get("text", "")),
            self._research_normalize_text(programmatic.get("page_info", {})),
            self._research_normalize_text(activity.get("current_window", {})),
            self._research_normalize_text(activity.get("digest", "")),
            self._research_normalize_text(api_notes.get("hits", [])),
        ]
        blob = "\n".join(t for t in texts if t)
        roles = self._research_extract_roles(blob)
        primary_role = item.get("role_hint") or item.get("role") or (roles[0] if roles else "unknown")
        subresource = item.get("subresource") or self._research_extract_subresource(blob)
        known_kinds = item.get("content_kinds") or []
        content_kinds = list(dict.fromkeys(known_kinds + self._research_extract_content_kinds(blob)))
        lower_blob = blob.lower()
        has_api = bool((api_notes.get("hits") or [])) or any(
            k in lower_blob for k in ("api", "graphql", "rest", "developer", "webhook")
        )
        access_level = item.get("access_level") or primary_role
        confidence = "confirmed" if roles or subresource or has_api else "draft"
        return {
            "primary_role": primary_role,
            "roles": roles,
            "subresource": subresource,
            "content_kinds": content_kinds,
            "has_api": has_api,
            "access_level": access_level,
            "confidence": confidence,
        }

    def _research_pick_resource(self, item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        rc = getattr(self, '_resource_connector', None)
        resources = rc.list_resources(enabled_only=True) if rc else []
        resource_ref = item.get("resource_ref", "") or item.get("context_ref", "")
        if resource_ref.startswith("resources#"):
            try:
                target_id = int(resource_ref.split("#", 1)[1])
                for res in resources:
                    if int(res.get("id", 0)) == target_id:
                        return res
            except Exception:
                pass
        if not resources:
            return None
        ranked = sorted(resources, key=lambda r: (r.get("service_type") != "email", r.get("label", "")))
        return ranked[0]

    def _research_collect_programmatic(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        rc = getattr(self, '_resource_connector', None)
        if not rc:
            return {}
        try:
            result = rc.check_and_fetch(
                resource.get("url", ""),
                credential_service=resource.get("credential_service", "") or resource.get("domain", ""),
                requires_auth=bool(resource.get("requires_auth", True)),
                label=resource.get("label", resource.get("domain", "")),
                capture_screenshots=False,
            )
            content = result.content if getattr(result, 'content', None) else {}
            return {
                "status": getattr(result, 'status', None),
                "items": content.get("items", [])[:5] if isinstance(content, dict) else [],
                "navigation": content.get("navigation", [])[:5] if isinstance(content, dict) else [],
                "text": (content.get("text", "") if isinstance(content, dict) else "")[:1500],
                "page_info": content.get("page_info", {}) if isinstance(content, dict) else {},
            }
        except Exception as e:
            log.warn("research", f"programmatic fetch error: {e}")
            return {"error": str(e)}

    def _research_collect_activity(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        am = getattr(self, '_activity_monitor', None)
        if not am:
            return {}
        current = am.get_current_window()
        digest = am.get_digest(12)
        label = (resource.get("label") or "").lower()
        domain = (resource.get("domain") or "").lower()
        title = (current.get("title") or "").lower()
        proc = (current.get("process") or "").lower()
        is_open_now = bool(label and label in title) or bool(domain and (domain in title or domain in proc))
        return {
            "current_window": current,
            "digest": digest,
            "is_open_now": is_open_now,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _research_search_api(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        tm = getattr(self, '_tools_manager', None)
        if not tm:
            return {}
        search_tool = None
        for name in ("plugin:web_search", "web_search"):
            if name in getattr(tm, '_registry', {}):
                search_tool = name
                break
        if not search_tool:
            return {}
        query = (
            f"{resource.get('label') or resource.get('domain')} API developer docs "
            f"roles groups activity feed integration"
        )
        try:
            result = tm.call(search_tool, query=query, count=3)
            if not result.get("success"):
                return {}
            hits = []
            for row in result.get("results", [])[:3]:
                hits.append({
                    "title": row.get("title", ""),
                    "url": row.get("href", row.get("url", "")),
                    "snippet": row.get("body", row.get("snippet", ""))[:240],
                })
            return {"query": query, "hits": hits}
        except Exception as e:
            log.warn("research", f"api search error: {e}")
            return {"query": query, "error": str(e)}

    def _research_build_summary(self, resource: Dict[str, Any], item: Dict[str, Any],
                                programmatic: Dict[str, Any], activity: Dict[str, Any],
                                api_notes: Dict[str, Any], inferred: Dict[str, Any]) -> str:
        parts = [
            f"Ресурс: {resource.get('label', resource.get('domain', 'unknown'))}",
            f"Задача: {item.get('title', 'исследование')}",
        ]
        if inferred.get("primary_role") and inferred.get("primary_role") != "unknown":
            parts.append(f"Предполагаемая роль пользователя: {inferred.get('primary_role')}")
        if inferred.get("subresource"):
            parts.append(f"Обнаружен подресурс: {inferred.get('subresource')}")
        if inferred.get("content_kinds"):
            parts.append("Типы контента/объектов: " + ", ".join(inferred.get("content_kinds", [])[:5]))
        if activity.get("is_open_now"):
            parts.append("Пользователь сейчас находится в этом ресурсе или связанном окне.")
        current = activity.get("current_window", {})
        if current.get("title"):
            parts.append(f"Активное окно: {current.get('title')} [{current.get('process', '')}]")
        items = programmatic.get("items") or []
        if items:
            texts = []
            for row in items[:3]:
                if isinstance(row, dict):
                    title = row.get("title") or row.get("text") or row.get("name") or "элемент"
                    texts.append(str(title)[:120])
                else:
                    texts.append(str(row)[:120])
            parts.append("Что удалось получить программно: " + "; ".join(texts))
        elif programmatic.get("text"):
            parts.append("Программно прочитан текст: " + programmatic.get("text", "")[:300])
        elif programmatic.get("error"):
            parts.append("Программный доступ пока ограничен: " + programmatic.get("error", "")[:200])
        hits = api_notes.get("hits") or []
        if hits:
            api_text = "; ".join(f"{h.get('title', '')} ({h.get('url', '')})" for h in hits[:2])
            parts.append("Найдены точки входа для API/документации: " + api_text)
        elif api_notes.get("query"):
            parts.append("Поиск API выполнен: " + api_notes.get("query", ""))
        if inferred.get("has_api"):
            parts.append("Есть признаки, что ресурс можно изучать не только визуально, но и программно.")
        digest = activity.get("digest", "")
        if digest:
            parts.append("Контекст активности: " + digest[:300])
        return "\n".join(parts)

    def _research_upsert_profile(self, resource: Dict[str, Any], item: Dict[str, Any], summary: str,
                                 api_notes: Dict[str, Any], activity: Dict[str, Any],
                                 inferred: Dict[str, Any]):
        em = getattr(self, '_entity_manager', None)
        if not em:
            return
        resource_ref = f"resources#{resource.get('id')}"
        existing = None
        try:
            res = em.list_entries(RESOURCE_PROFILE_ENTITY_TYPE, limit=100, fields=["*"])
            for entry in res.get("items", []):
                data = entry.get("data", {}) or {}
                same_resource = data.get("resource_ref") == resource_ref
                same_subresource = data.get("subresource", "") == item.get("subresource", "")
                if same_resource and same_subresource:
                    existing = entry
                    break
        except Exception:
            pass

        role = inferred.get("primary_role") or item.get("role_hint") or item.get("role") or "unknown"
        hits = api_notes.get("hits") or []
        api_ref = hits[0].get("url", "") if hits else ""
        api_desc = "; ".join(h.get("title", "") for h in hits[:3])
        data = {
            "resource_ref": resource_ref,
            "domain": resource.get("domain", ""),
            "service_type": resource.get("service_type", "other"),
            "subresource": inferred.get("subresource", item.get("subresource", "")),
            "role": role,
            "roles": inferred.get("roles", [role] if role and role != "unknown" else []),
            "access_level": inferred.get("access_level", item.get("access_level", role)),
            "api_reference": api_ref,
            "api_notes": api_desc,
            "content_kinds": inferred.get("content_kinds", item.get("content_kinds", [])),
            "status": inferred.get("confidence", "observed"),
            "last_seen_at": activity.get("timestamp", ""),
            "last_opened_at": activity.get("timestamp", "") if activity.get("is_open_now") else "",
            "last_researched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "notes": summary[:1500],
        }
        try:
            if existing:
                em.update_entry(
                    RESOURCE_PROFILE_ENTITY_TYPE,
                    existing.get("id"),
                    title=existing.get("title"),
                    data=data,
                )
            else:
                suffix = f" / {item.get('subresource')}" if item.get("subresource") else ""
                em.add_entry(
                    RESOURCE_PROFILE_ENTITY_TYPE,
                    title=f"{resource.get('label', resource.get('domain', 'ресурс'))}{suffix}",
                    description=f"Профиль ресурса {resource.get('domain', '')}",
                    data=data,
                )
        except Exception as e:
            log.warn("research", f"Не удалось сохранить профиль ресурса: {e}")

    def _research_save_observation(self, resource: Dict[str, Any], item: Dict[str, Any], summary: str,
                                   programmatic: Dict[str, Any], activity: Dict[str, Any],
                                   api_notes: Dict[str, Any], inferred: Dict[str, Any]):
        em = getattr(self, '_entity_manager', None)
        if not em:
            return
        raw = {
            "programmatic": programmatic,
            "activity": activity,
            "api": api_notes,
        }
        try:
            em.add_entry(
                RESOURCE_OBSERVATION_ENTITY_TYPE,
                title=f"{resource.get('label', resource.get('domain', 'ресурс'))}: {item.get('title', 'наблюдение')}",
                description=summary[:500],
                data={
                    "resource_ref": f"resources#{resource.get('id')}",
                    "observation_type": item.get("research_kind", "research"),
                    "source_kind": "programmatic",
                    "url": resource.get("url", ""),
                    "summary": summary[:1000],
                    "content_text": (programmatic.get("text") or summary)[:2000],
                    "why_relevant": item.get("description", "")[:500],
                    "detected_role": inferred.get("primary_role", item.get("role_hint", "")),
                    "status": "opened" if activity.get("is_open_now") else "known",
                    "observed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "raw_json": json.dumps(raw, ensure_ascii=False)[:4000],
                },
            )
        except Exception as e:
            log.warn("research", f"Не удалось сохранить наблюдение: {e}")

    def _research_seed_topic(self, resource: Dict[str, Any], item: Dict[str, Any], summary: str):
        em = getattr(self, '_entity_manager', None)
        if not em:
            return
        prompt = (
            f"Подумай о ресурсе {resource.get('label', resource.get('domain', 'ресурс'))}: "
            f"какие роли пользователя, источники входящего контента и программные точки доступа ещё не изучены?"
        )
        try:
            existing = em.list_entries(RESEARCH_TOPIC_ENTITY_TYPE, limit=50, fields=["*"])
            for entry in existing.get("items", []):
                if entry.get("title", "") == resource.get("label", resource.get("domain", "")):
                    return
            em.add_entry(
                RESEARCH_TOPIC_ENTITY_TYPE,
                title=resource.get("label", resource.get("domain", "ресурс")),
                description=summary[:300],
                data={
                    "area": item.get("research_kind", "resources"),
                    "priority": item.get("priority", "normal"),
                    "reason": item.get("description", "")[:300],
                    "resource_ref": f"resources#{resource.get('id')}",
                    "reflection_prompt": prompt,
                    "category": "интеграции",
                    "enabled": True,
                },
            )
        except Exception as e:
            log.warn("research", f"Не удалось добавить тему исследования: {e}")
