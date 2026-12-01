"""
self_review.py — режим визуального самотестирования GUI и терминала.

Цикл:
  1. Скриншот GUI (localhost:3000) через web_browser плагин
  2. Скриншот терминала (десктоп) через mss/PIL
  3. Анализ через vision-capable LLM (облачная модель)
  4. Поиск best practices в интернете при обнаружении проблем
  5. Создание задач на исправление
  6. Сохранение результата в entity + feed
"""

import base64
import time
from pathlib import Path
from typing import Optional

from logger import log, _safe_print
from ..constants import MODE_SELF_REVIEW, CHAIN_BALANCER


# ── Entity type для хранения результатов self-review ──

SELF_REVIEW_ENTITY_TYPE = "self_reviews"

SELF_REVIEW_ENTITY_SCHEMA = {
    "review_type":  {"type": "string",  "required": True,
                     "description": "Тип ревью: gui, terminal, full"},
    "screenshot":   {"type": "string",  "required": False,
                     "description": "Путь к скриншоту"},
    "issues":       {"type": "string",  "required": True,
                     "description": "Найденные проблемы (текст)"},
    "suggestions":  {"type": "string",  "required": False,
                     "description": "Рекомендации по best practices"},
    "tasks_created": {"type": "string", "required": False,
                     "description": "ID созданных задач"},
    "severity":     {"type": "string",  "required": False,
                     "description": "Общая серьёзность: critical/major/minor/ok"},
}

# ── Промпты ──

_VISION_SYSTEM = (
    "You are a UX/UI and software quality expert. "
    "You are analyzing a screenshot of the Koan AI system interface. "
    "Koan is an autonomous AI consciousness with a GUI on port 3000 (SSE streaming, event feed, "
    "tasks, reflections, settings)."
)

_GUI_ANALYSIS_PROMPT = """\
Carefully examine this screenshot of the AI Koan GUI interface.

Analyze by criteria:
1. **Visual bugs**: element overlaps, clipped text, broken layout, \
empty areas, non-functional elements
2. **UX problems**: unintuitive navigation, missing feedback, \
unreadable text, poor contrast
3. **Functional issues**: data errors, empty lists where they shouldn't be, \
incorrect statuses
4. **Design**: adherence to modern UI patterns, style consistency, \
information architecture

For each found issue specify:
- ISSUE: description
- SEVERITY: critical/major/minor
- WHERE: location on screen or element
- HOW TO FIX: specific suggestion

If everything looks good — write: NO ISSUES FOUND and explain why the GUI is good.

At the end give overall rating: RATING: critical/major/minor/ok
"""

_TERMINAL_ANALYSIS_PROMPT = """\
This is a screenshot of the Koan AI system terminal/console.

Analyze:
1. **Errors**: traceback, exceptions, warning, error messages
2. **Performance issues**: timeouts, slow operations
3. **Leaks**: repeating patterns, loops, log spam
4. **Unusual behavior**: unexpected values, zero counters

For each issue:
- ISSUE: description
- SEVERITY: critical/major/minor
- CAUSE: probable cause
- SOLUTION: how to fix

If everything is clean: NO ISSUES FOUND

RATING: critical/major/minor/ok
"""


class SelfReviewMixin:
    """Mixin: режим визуального самотестирования."""

    # Минимальный интервал между self_review (секунды)
    _self_review_interval: int = 7200  # 2 часа
    _self_review_last_run: float = 0.0

    def _ensure_self_review_type(self):
        """Создать entity type для self-review если не существует."""
        em = self._entity_manager
        if not em:
            return
        try:
            types = em.list_types()
            if SELF_REVIEW_ENTITY_TYPE not in [t.get("type_id") for t in types]:
                em.create_type(
                    SELF_REVIEW_ENTITY_TYPE,
                    "Визуальный self-review",
                    schema=SELF_REVIEW_ENTITY_SCHEMA,
                )
        except Exception as e:
            log.warn("self_review", f"Не удалось создать тип {SELF_REVIEW_ENTITY_TYPE}: {e}")

    def _do_self_review(self):
        """Главный метод: визуальный self-review GUI и терминала."""
        if self._interrupted():
            return

        self._active = True
        self._current_mode = MODE_SELF_REVIEW
        self._stats["self_review_cycles"] = self._stats.get("self_review_cycles", 0) + 1

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print("  \033[35m👁 Self-Review: визуальный анализ GUI и терминала\033[0m")
        log.action("reflections", "Self-Review", "Начало визуального self-review")

        self._ensure_self_review_type()

        feed_entry = self._push_feed(
            "self_review_started",
            "👁 Визуальный self-review",
            "Анализ GUI и терминала",
            {"phase": "starting"},
            source="self_review_engine",
            chain=CHAIN_BALANCER,
        )
        feed_eid = feed_entry["id"] if feed_entry else None

        # ── Проверяем доступность vision ──
        vision_provider = self._get_vision_provider()
        if not vision_provider:
            msg = "Нет vision-capable модели для self-review (нужна облачная: gpt-4o, claude-3/4, gemini)"
            _safe_print(f"  \033[91m⚠ {msg}\033[0m")
            log.warn("self_review", msg)
            if feed_eid:
                self._update_feed(feed_eid, body=f"⚠ {msg}", data={"status": "skipped"})
            return

        all_issues = []
        screenshots = []

        # Set LLM context for feed (vision prompts)
        self._set_llm_context(_VISION_SYSTEM, _GUI_ANALYSIS_PROMPT, kind="vision")

        # ── Фаза 1: Скриншот GUI ──
        if not self._interrupted():
            gui_result = self._self_review_capture_gui()
            if gui_result:
                screenshots.append(gui_result)
                _safe_print(f"  \033[90m   📸 GUI скриншот: {gui_result['path']}\033[0m")
                if feed_eid:
                    self._update_feed(feed_eid,
                        body="📸 GUI скриншот сделан. Анализирую...",
                        data={"phase": "gui_captured"})

                if not self._interrupted():
                    gui_analysis = self._self_review_analyze(
                        gui_result["path"], gui_result.get("base64"),
                        _GUI_ANALYSIS_PROMPT, vision_provider,
                    )
                    if gui_analysis:
                        all_issues.append(("gui", gui_analysis))
                        _gui_sev = gui_analysis.get('severity', '?')
                        _gui_issues_n = gui_analysis.get('issues_count', 0)
                        _safe_print(f"  \033[90m   🔍 GUI анализ: {_gui_sev}\033[0m")
                        # Сохраняем описание в скриншоте для контекста
                        gui_result["description"] = self._self_review_describe(
                            gui_result)
                        if feed_eid:
                            self._update_feed(feed_eid,
                                body=f"📸 GUI: {_gui_sev} ({_gui_issues_n} проблем). Делаю скриншот терминала...",
                                data={"phase": "gui_analyzed", "gui_severity": _gui_sev})

        # ── Фаза 2: Скриншот терминала (десктоп) ──
        if not self._interrupted():
            term_result = self._self_review_capture_terminal()
            if term_result:
                screenshots.append(term_result)
                _safe_print(f"  \033[90m   📸 Terminal скриншот: {term_result['path']}\033[0m")
                if feed_eid:
                    self._update_feed(feed_eid,
                        body="📸 Terminal скриншот сделан. Анализирую...",
                        data={"phase": "terminal_captured"})

                if not self._interrupted():
                    term_analysis = self._self_review_analyze(
                        term_result["path"], term_result.get("base64"),
                        _TERMINAL_ANALYSIS_PROMPT, vision_provider,
                    )
                    if term_analysis:
                        all_issues.append(("terminal", term_analysis))
                        _term_sev = term_analysis.get('severity', '?')
                        _term_issues_n = term_analysis.get('issues_count', 0)
                        _safe_print(f"  \033[90m   🔍 Terminal анализ: {_term_sev}\033[0m")
                        # Сохраняем описание в скриншоте для контекста
                        term_result["description"] = self._self_review_describe(
                            term_result)
                        if feed_eid:
                            _gui_sev = (
                                all_issues[0][1].get('severity', '?')
                                if all_issues and all_issues[0][0] == 'gui'
                                else 'n/a'
                            )
                            self._update_feed(feed_eid,
                                body=(
                                    f"📸 GUI: {_gui_sev}\n"
                                    f"📸 Terminal: {_term_sev} ({_term_issues_n} проблем)"
                                ),
                                data={"phase": "terminal_analyzed", "terminal_severity": _term_sev})

        if self._interrupted():
            return

        # ── Фаза 3: Поиск best practices если есть проблемы ──
        has_real_issues = any(
            a.get("severity") in ("critical", "major") for _, a in all_issues
        )

        research_notes = ""
        if has_real_issues and not self._interrupted():
            research_notes = self._self_review_research(all_issues)
            if research_notes and feed_eid:
                self._update_feed(feed_eid,
                    body=(
                        f"🔍 Найдены проблемы. Ищу best practices...\n\n"
                        f"**Найденные рекомендации:**\n{research_notes[:500]}"
                    ),
                    data={"phase": "researched"})

        # ── Фаза 4: Создание задач ──
        created_tasks = []
        if has_real_issues and not self._interrupted():
            created_tasks = self._self_review_create_tasks(all_issues, research_notes)

        # ── Фаза 5: Сохранение результата ──
        self._self_review_save(
            all_issues, screenshots, research_notes,
            created_tasks, feed_eid,
        )

        self._self_review_last_run = time.time()

        severity = "ok"
        for _, a in all_issues:
            s = a.get("severity", "ok")
            if s == "critical":
                severity = "critical"
                break
            elif s == "major" and severity != "critical":
                severity = "major"
            elif s == "minor" and severity not in ("critical", "major"):
                severity = "minor"

        emoji = {"critical": "🔴", "major": "🟡", "minor": "🔵", "ok": "🟢"}.get(severity, "⚪")
        _safe_print(f"  \033[35m{emoji} Self-Review завершён: {severity}\033[0m")
        log.action("reflections", "Self-Review",
                   f"Завершён: {severity}, issues={len(all_issues)}, "
                   f"tasks={len(created_tasks)}")

    # ════════════════════════════════════════════
    #  Capture — скриншоты
    # ════════════════════════════════════════════

    def _self_review_capture_gui(self) -> Optional[dict]:
        """Сделать скриншот GUI через web_browser (Playwright).

        Открывает http://localhost:3000 и делает full-page screenshot.
        Возвращает dict с path и base64, или None.
        """
        tm = self._tools_manager
        if not tm:
            return None

        # Ищем web_browser плагин
        browser_tool = None
        for name in ("plugin:web_browser", "web_browser"):
            if name in tm._registry:
                browser_tool = name
                break

        if not browser_tool:
            _safe_print("  \033[90m   (self_review: нет web_browser плагина)\033[0m")
            return None

        try:
            # Открываем GUI
            tm.call(browser_tool, action="open",
                    url="http://localhost:3000",
                    headless="true", wait=3000)

            if self._interrupted():
                return None

            # Ждём загрузку
            import time as _time
            _time.sleep(2)

            # Делаем скриншот
            result = tm.call(browser_tool, action="screenshot",
                             full_page="true")

            if not result.get("success"):
                _safe_print(f"  \033[91m   ⚠ GUI screenshot failed: "
                            f"{result.get('error', '?')}\033[0m")
                return None

            path = result.get("path", "")
            if not path or not Path(path).exists():
                return None

            # Читаем файл в base64
            b64 = base64.b64encode(Path(path).read_bytes()).decode()

            return {"path": path, "base64": b64, "type": "gui"}

        except Exception as e:
            log.warn("self_review", f"GUI capture error: {e}")
            _safe_print(f"  \033[91m   ⚠ GUI capture: {e}\033[0m")
            return None

    def _self_review_capture_terminal(self) -> Optional[dict]:
        """Сделать скриншот десктопа (терминал видно).

        Использует mss/PIL для захвата экрана.
        Возвращает dict с path и base64, или None.
        """
        try:
            import mss
            from PIL import Image
            import io

            with mss.mss() as sct:
                monitors = sct.monitors
                # Берём основной монитор (индекс 1)
                monitor = monitors[1] if len(monitors) > 1 else monitors[0]
                shot = sct.grab(monitor)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

                # Сохраняем в файл
                data_dir = getattr(self, '_data_dir', None)
                if data_dir:
                    save_dir = Path(data_dir) / "_self_review"
                else:
                    save_dir = Path("data") / "_self_review"
                save_dir.mkdir(parents=True, exist_ok=True)

                ts = time.strftime("%Y%m%d_%H%M%S")
                path = str(save_dir / f"terminal_{ts}.png")
                img.save(path, format="PNG", optimize=True)

                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                b64 = base64.b64encode(buf.getvalue()).decode()

                return {"path": path, "base64": b64, "type": "terminal"}

        except ImportError:
            pass

        try:
            from PIL import ImageGrab
            import io

            img = ImageGrab.grab()
            data_dir = getattr(self, '_data_dir', None)
            if data_dir:
                save_dir = Path(data_dir) / "_self_review"
            else:
                save_dir = Path("data") / "_self_review"
            save_dir.mkdir(parents=True, exist_ok=True)

            ts = time.strftime("%Y%m%d_%H%M%S")
            path = str(save_dir / f"terminal_{ts}.png")
            img.save(path, format="PNG", optimize=True)

            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode()

            return {"path": path, "base64": b64, "type": "terminal"}

        except Exception as e:
            log.warn("self_review", f"Terminal capture error: {e}")
            return None

    # ════════════════════════════════════════════
    #  Vision Description — универсальное описание скриншотов
    # ════════════════════════════════════════════

    def _self_review_describe(self, shot: dict) -> str:
        """Описать скриншот через универсальный VisionDescriber.

        Возвращает текстовое описание видимого контента.
        Если VisionDescriber недоступен — возвращает тип скриншота.
        """
        vd = getattr(self, '_vision_describer', None)
        if vd:
            desc = vd.describe(
                image_path=shot.get("path"),
                image_base64=shot.get("base64"),
            )
            if desc:
                return desc
        return shot.get("type", "скриншот")

    # ════════════════════════════════════════════
    #  Vision Analysis
    # ════════════════════════════════════════════

    def _get_vision_provider(self):
        """Получить vision-capable провайдер.

        Приоритет:
        1. mode_models["self_review"] — явно указанная модель для self_review
        2. mode_models["vision_llm"] — общая vision-модель (профиль или Ollama)
           Если vision_llm задан, но не может использоваться — НЕ ищем дальше
           (чтобы не тратить деньги на облачный fallback неявно)
        3. Текущий (дефолтный) провайдер — если его модель поддерживает
           vision, используем её и не ищем другие локальные модели
        4. Локальные Ollama-модели с vision (авто-детекция через /api/show)
        5. Поиск среди cloud профилей с supports_vision (только если нет vision_llm)

        Возвращает (provider, model_name, compat) или None.
        """
        from model_compat import infer_model_compat, check_ollama_vision

        # 1. Проверяем mode_models конфиг: self_review
        mode_models = getattr(self, '_balancer', None)
        mode_models = getattr(mode_models, 'mode_models', None) or {}
        sr_profile = mode_models.get("self_review")
        if sr_profile:
            result = self._get_or_create_provider(sr_profile)
            if result:
                prov, model_name, compat = result[:3]
                if compat.get("supports_vision"):
                    return (prov, model_name, compat)
                # self_review модель без vision — не блокируем,
                # продолжаем поиск vision-модели дальше

        # 2. Проверяем mode_models["vision_llm"]
        vision_profile = mode_models.get("vision_llm")
        if vision_profile:
            # 2a. Как профиль из model_profiles
            result = self._get_or_create_provider(vision_profile)
            if result:
                prov, model_name, compat = result[:3]
                if compat.get("supports_vision"):
                    return (prov, model_name, compat)
                log.warn("self_review",
                    f"vision_llm профиль '{vision_profile}' не поддерживает "
                    f"vision (supports_vision=false) — vision отключён")
                return None

            # 2b. Как Ollama-модель (если нет в профилях) — реальная проверка
            host = self._base_config.get("host", "localhost")
            port = self._base_config.get("port", 11434)
            if check_ollama_vision(vision_profile, host, port):
                compat = infer_model_compat(vision_profile, None,
                                            ollama_host=host,
                                            ollama_port=port)
                # Создаём ОТДЕЛЬНЫЙ Ollama-провайдер для vision-модели.
                # Нельзя использовать self._llm_provider — он может быть
                # OpenRouter/cloud, а модель локальная (Ollama).
                from llm_provider import create_provider
                vision_prov = create_provider({
                    "provider": "ollama",
                    "model": vision_profile,
                    "host": host,
                    "port": port,
                    "keepalive": self._base_config.get("keepalive", "24h"),
                })
                log.ok("self_review",
                    f"Vision LLM: создан Ollama-провайдер для "
                    f"'{vision_profile}' (host={host}:{port})")
                return (vision_prov, vision_profile, compat)

            log.warn("self_review",
                f"vision_llm '{vision_profile}' не найден в профилях "
                f"и не поддерживает vision — vision отключён")
            return None  # Явно задан но не работает → не ищем дальше

        # 3. Дефолтный провайдер: если выставленная в настройках модель
        # сама поддерживает vision (например qwen3.5:9b) — берём её,
        # не подменяя другой локальной vision-моделью.
        default_compat = (
            getattr(self, '_ollama_compat', None)
            or getattr(self, '_model_compat', None)
            or {}
        )
        default_provider = self._llm_provider
        if default_provider and default_compat.get("supports_vision"):
            model = (
                getattr(self, '_ollama_model', "")
                or default_compat.get("model_id", "unknown")
            )
            log.ok("self_review",
                f"Vision LLM: используется дефолтная модель '{model}'")
            return (default_provider, model, default_compat)

        # 4. Авто-детекция: ищем локальную Ollama-модель с vision
        # Проверяем Ollama независимо от текущего провайдера —
        # даже если основной провайдер cloud, Ollama может работать локально.
        host = self._base_config.get("host", "localhost")
        port = self._base_config.get("port", 11434)
        try:
            from model_compat import list_ollama_vision_models
            vision_models = list_ollama_vision_models(host, port)
            if vision_models:
                chosen = vision_models[0]
                compat = infer_model_compat(chosen, None,
                                            ollama_host=host,
                                            ollama_port=port)
                from llm_provider import create_provider
                vision_prov = create_provider({
                    "provider": "ollama",
                    "model": chosen,
                    "host": host,
                    "port": port,
                    "keepalive": self._base_config.get("keepalive", "24h"),
                })
                log.ok("self_review",
                    f"Авто-обнаружена локальная vision-модель: {chosen}")
                return (vision_prov, chosen, compat)
        except Exception:
            pass

        # 5. Ищем среди cloud профилей модель с supports_vision
        profiles = self._base_config.get("model_profiles", {})
        for key, profile in profiles.items():
            prof_compat = profile.get("compat", {})
            if prof_compat.get("supports_vision"):
                result = self._get_or_create_provider(key)
                if result:
                    return result[:3]

        return None

    def _self_review_analyze(self, img_path: str, img_b64: Optional[str],
                              prompt: str, vision_info) -> Optional[dict]:
        """Отправить скриншот в vision LLM и получить анализ.

        Args:
            img_path: путь к файлу скриншота
            img_b64: base64-строка (без prefix)
            prompt: промпт для анализа
            vision_info: tuple (provider, model_name, compat)

        Returns:
            dict с полями: text, severity, issues_count или None
        """
        provider, model_name, compat = vision_info

        if not img_b64:
            try:
                img_b64 = base64.b64encode(Path(img_path).read_bytes()).decode()
            except Exception as e:
                log.warn("self_review", f"Не удалось прочитать скриншот: {e}")
                return None

        try:
            result = provider.generate_sync(
                prompt=prompt,
                system=_VISION_SYSTEM,
                images=[img_b64],
            )
            text = result.get("response", "") if isinstance(result, dict) else str(result)

            if not text.strip():
                return None

            # Парсим severity из текста
            severity = "ok"
            text_lower = text.lower()
            if "оценка:" in text_lower:
                after = text_lower.split("оценка:")[-1].strip()[:20]
                for s in ("critical", "major", "minor", "ok"):
                    if s in after:
                        severity = s
                        break

            # Считаем проблемы
            issues_count = text_lower.count("проблема:")

            return {
                "text": text.strip(),
                "severity": severity,
                "issues_count": issues_count,
                "model": model_name,
            }

        except Exception as e:
            log.warn("self_review", f"Vision analysis error: {e}")
            return None

    # ════════════════════════════════════════════
    #  Research — поиск best practices
    # ════════════════════════════════════════════

    def _self_review_research(self, all_issues: list) -> str:
        """Поискать best practices по найденным проблемам.

        Использует web_search + web_fetch для получения рекомендаций.
        """
        tm = self._tools_manager
        if not tm:
            return ""

        search_tool = None
        for name in ("plugin:web_search", "web_search"):
            if name in tm._registry:
                search_tool = name
                break
        if not search_tool:
            return ""

        # Собираем ключевые проблемы для поиска
        issues_text = []
        for review_type, analysis in all_issues:
            if analysis.get("severity") in ("critical", "major"):
                # Берём первые 200 символов каждой проблемы
                text = analysis.get("text", "")[:500]
                issues_text.append(f"[{review_type}] {text}")

        if not issues_text:
            return ""

        # Формируем поисковый запрос
        query = "UI/UX best practices web application dashboard: " + \
                "; ".join(issues_text)[:200]

        try:
            result = tm.call(search_tool, query=query, count=3)
            if not result.get("success"):
                return ""

            results = result.get("results", [])
            notes = []
            for r in results[:3]:
                title = r.get("title", "")
                snippet = r.get("body", r.get("snippet", ""))[:200]
                url = r.get("href", r.get("url", ""))
                notes.append(f"- {title}: {snippet} ({url})")

            return "\n".join(notes) if notes else ""

        except Exception as e:
            log.warn("self_review", f"Research error: {e}")
            return ""

    # ════════════════════════════════════════════
    #  Task creation
    # ════════════════════════════════════════════

    def _self_review_create_tasks(self, all_issues: list,
                                   research_notes: str) -> list:
        """Создать задачи на исправление найденных проблем."""
        ts = self._task_stack
        if not ts:
            return []

        created = []

        for review_type, analysis in all_issues:
            severity = analysis.get("severity", "ok")
            if severity not in ("critical", "major"):
                continue

            text = analysis.get("text", "")

            # Формируем задачу
            priority = "high" if severity == "critical" else "normal"
            title = f"🔧 Self-Review ({review_type}): исправить {severity} проблемы"

            description = (
                f"Визуальный self-review обнаружил проблемы ({severity}) "
                f"в {review_type}.\n\n"
                f"АНАЛИЗ:\n{text[:1000]}\n"
            )
            if research_notes:
                description += f"\nBEST PRACTICES:\n{research_notes[:500]}\n"

            description += (
                "\nДЕЙСТВИЯ:\n"
                "1. Изучи скриншот и проблемы выше\n"
                "2. Найди соответствующие файлы (gui/*.html, gui/js/, gui/css/)\n"
                "3. Внеси исправления\n"
                "4. Проверь результат (self_review запустится автоматически)\n"
            )

            try:
                task = ts.add(title, description=description, priority=priority,
                              source="self_review")
                if task:
                    created.append(task.get("id", "?"))
                    _safe_print(f"  \033[90m   📋 Задача создана: #{task.get('id')} "
                                f"({severity})\033[0m")
            except Exception as e:
                log.warn("self_review", f"Ошибка создания задачи: {e}")

        return created

    # ════════════════════════════════════════════
    #  Save results
    # ════════════════════════════════════════════

    def _self_review_save(self, all_issues: list, screenshots: list,
                           research_notes: str, created_tasks: list,
                           feed_eid: Optional[int]):
        """Сохранить результаты self-review в entity и ленту."""
        em = self._entity_manager

        # Общая серьёзность
        severity = "ok"
        for _, a in all_issues:
            s = a.get("severity", "ok")
            if s == "critical":
                severity = "critical"
            elif s == "major" and severity != "critical":
                severity = "major"
            elif s == "minor" and severity not in ("critical", "major"):
                severity = "minor"

        # Собираем текст всех проблем
        issues_text = ""
        for review_type, analysis in all_issues:
            issues_text += f"\n\n=== {review_type.upper()} ({analysis.get('severity', '?')}) ===\n"
            issues_text += analysis.get("text", "")

        # Собираем пути скриншотов как список
        screenshot_paths_list = [s["path"] for s in screenshots if s.get("path")]
        screenshot_paths_str = ", ".join(screenshot_paths_list)

        # Краткий текст для context_text чипа
        ctx_summary_parts = []
        for review_type, analysis in all_issues:
            s_label = analysis.get("severity", "ok")
            ctx_summary_parts.append(f"{review_type}: {s_label}")
        ctx_summary = " | ".join(ctx_summary_parts) if ctx_summary_parts else "ok"

        # Сохраняем в entity
        if em:
            try:
                em.add_entry(
                    SELF_REVIEW_ENTITY_TYPE,
                    f"Self-Review {time.strftime('%Y-%m-%d %H:%M')}",
                    description=f"Визуальный self-review: {severity}",
                    data={
                        "review_type": "full",
                        "screenshot": screenshot_paths_str,
                        "screenshots": screenshot_paths_list,
                        "issues": issues_text.strip(),
                        "suggestions": research_notes,
                        "tasks_created": ", ".join(str(t) for t in created_tasks),
                        "severity": severity,
                    },
                )
            except Exception as e:
                log.warn("self_review", f"Ошибка сохранения entity: {e}")

        # Обновляем ленту
        emoji = {"critical": "🔴", "major": "🟡", "minor": "🔵", "ok": "🟢"}.get(severity, "⚪")
        body_text = f"{emoji} Результат: {severity}"
        if created_tasks:
            body_text += f"\n📋 Задачи: {', '.join(f'#{t}' for t in created_tasks)}"
        if issues_text.strip():
            body_text += f"\n\n{issues_text[:500]}"

        if feed_eid:
            # Собираем контексты скриншотов с описаниями
            shot_contexts = []
            for s in screenshots:
                desc = s.get("description", "") or s.get("type", "скриншот")
                shot_contexts.append({
                    "type": "screenshot",
                    "ref": s.get("path", ""),
                    "title": desc,
                })
            self._update_feed(feed_eid,
                              title=f"👁 Self-Review: {severity}",
                              body=body_text,
                              data={"severity": severity,
                                    "tasks": created_tasks,
                                    "status": "done",
                                    "screenshots": screenshot_paths_list,
                                    "context_text": ctx_summary},
                              contexts=shot_contexts)

    # ════════════════════════════════════════════
    #  Public API: получить последний скриншот GUI
    # ════════════════════════════════════════════

    def _get_gui_screenshot_b64(self) -> Optional[dict]:
        """Сделать скриншот GUI и вернуть base64. Для MCP/API."""
        result = self._self_review_capture_gui()
        if result:
            return {
                "success": True,
                "image_base64": result["base64"],
                "path": result["path"],
                "format": "png",
            }
        return {"success": False, "error": "Не удалось сделать скриншот GUI"}
