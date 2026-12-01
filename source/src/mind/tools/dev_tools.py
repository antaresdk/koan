"""
DevToolsMixin — Git, test, build, project, memory/RAG, vision, error tools.

Extracted from tools/__init__.py to reduce file size.
Mixed into ToolsManager via MRO.
"""

import json
from pathlib import Path


class DevToolsMixin:
    """Development, memory, vision, and project tools."""

    # ─── Git (расширенные) ───

    def _git_diff(self, **kwargs):
        """Git diff: изменения в рабочей директории или между коммитами."""
        import subprocess
        path = kwargs.get("path", self.workspace)
        cmd = ["git", "diff"]
        staged = kwargs.get("staged", False)
        if isinstance(staged, str):
            staged = staged.lower() in ("true", "1", "yes")
        if staged:
            cmd.append("--cached")
        ref = kwargs.get("ref", "")
        if ref:
            cmd.append(ref)
        cmd.append("--stat")  # summary first
        file_filter = kwargs.get("file", "")
        if file_filter:
            cmd.extend(["--", file_filter])
        try:
            # Stat summary
            stat_result = subprocess.run(cmd, cwd=path, capture_output=True,
                                         text=True, encoding="utf-8", errors="replace", timeout=30)
            # Full diff (limited)
            full_cmd = [c for c in cmd if c != "--stat"]
            full_result = subprocess.run(full_cmd, cwd=path, capture_output=True,
                                          text=True, encoding="utf-8", errors="replace", timeout=30)
            diff_text = full_result.stdout
            if len(diff_text) > 32000:
                diff_text = diff_text[:32000] + f"\n... [обрезано, всего {len(full_result.stdout)} символов]"
            return {
                "success": True,
                "stat": stat_result.stdout.strip(),
                "diff": diff_text.strip(),
                "files_changed": stat_result.stdout.count(" | "),
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _git_log(self, **kwargs):
        """Git log: история коммитов с фильтрацией."""
        import subprocess
        path = kwargs.get("path", self.workspace)
        count = min(int(kwargs.get("count", 20)), 100)
        oneline = kwargs.get("oneline", True)
        if isinstance(oneline, str):
            oneline = oneline.lower() not in ("false", "0", "no")

        cmd = ["git", "log", f"-{count}"]
        if oneline:
            cmd.append("--format=%h %ai %an | %s")
        else:
            cmd.append("--format=%H%n%ai%n%an <%ae>%n%s%n%b%n---")
        author = kwargs.get("author", "")
        if author:
            cmd.append(f"--author={author}")
        since = kwargs.get("since", "")
        if since:
            cmd.append(f"--since={since}")
        file_filter = kwargs.get("file", "")
        if file_filter:
            cmd.extend(["--", file_filter])
        try:
            result = subprocess.run(cmd, cwd=path, capture_output=True,
                                     text=True, encoding="utf-8", errors="replace", timeout=30)
            if result.returncode != 0:
                return {"success": False, "error": result.stderr.strip()}
            lines = [line for line in result.stdout.strip().split("\n") if line.strip()]
            return {
                "success": True,
                "commits": lines if oneline else result.stdout.strip(),
                "count": len(lines) if oneline else count,
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _git_branch(self, **kwargs):
        """Управление git-ветками: list/create/switch/delete."""
        import subprocess
        path = kwargs.get("path", self.workspace)
        action = kwargs.get("action", "list")
        name = kwargs.get("name", "")

        try:
            if action == "list":
                result = subprocess.run(["git", "branch", "-a", "--format=%(refname:short) %(HEAD)"],
                                         cwd=path, capture_output=True, text=True,
                                         encoding="utf-8", errors="replace", timeout=15)
                branches = []
                for line in result.stdout.strip().split("\n"):
                    if line.strip():
                        parts = line.strip().split(" ")
                        branch = parts[0]
                        is_current = len(parts) > 1 and parts[1] == "*"
                        branches.append({"name": branch, "current": is_current})
                return {"success": True, "branches": branches}

            if not name:
                return {"success": False, "error": f"Укажите name для action={action}"}

            if action == "create":
                result = subprocess.run(["git", "checkout", "-b", name],
                                         cwd=path, capture_output=True, text=True,
                                         encoding="utf-8", errors="replace", timeout=15)
            elif action == "switch":
                result = subprocess.run(["git", "checkout", name],
                                         cwd=path, capture_output=True, text=True,
                                         encoding="utf-8", errors="replace", timeout=15)
            elif action == "delete":
                result = subprocess.run(["git", "branch", "-d", name],
                                         cwd=path, capture_output=True, text=True,
                                         encoding="utf-8", errors="replace", timeout=15)
            else:
                _msg = f"Неизвестное action: {action}. Допустимо: list, create, switch, delete"
                return {"success": False, "error": _msg}

            if result.returncode != 0:
                return {"success": False, "error": result.stderr.strip()}
            return {"success": True, "result": result.stdout.strip()}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ─── Тестирование ───

    def _test_run(self, **kwargs):
        """Запустить pytest и вернуть структурированный результат."""
        import subprocess
        import re

        path = kwargs.get("path", "")
        if not path:
            path = str(Path(self.workspace) / "source" / "tests")
        pattern = kwargs.get("pattern", "")
        verbose = kwargs.get("verbose", False)
        if isinstance(verbose, str):
            verbose = verbose.lower() in ("true", "1", "yes")
        failfast = kwargs.get("failfast", False)
        if isinstance(failfast, str):
            failfast = failfast.lower() in ("true", "1", "yes")

        # Find python executable
        venv_python = str(Path(self.workspace) / ".venv" / "Scripts" / "python.exe")
        if not Path(venv_python).exists():
            venv_python = str(Path(self.workspace) / ".venv" / "bin" / "python")
        if not Path(venv_python).exists():
            venv_python = "python"

        cmd = [venv_python, "-m", "pytest", path, "--tb=short", "-q"]
        if verbose:
            cmd.append("-v")
        if failfast:
            cmd.append("-x")
        if pattern:
            cmd.extend(["-k", pattern])

        # Run with JSON report if available, fallback to parsing output
        try:
            result = subprocess.run(
                cmd, cwd=self.workspace,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
            )
            output = result.stdout + result.stderr
            # Parse pytest summary line: "N passed, M failed, K error in Xs"
            summary_match = re.search(
                r'=+\s*(.*?)\s*=+\s*$', output, re.MULTILINE
            )
            summary_line = summary_match.group(1) if summary_match else ""

            passed = 0
            failed = 0
            errors = 0
            skipped = 0
            duration = ""
            m = re.search(r'(\d+) passed', summary_line)
            if m:
                passed = int(m.group(1))
            m = re.search(r'(\d+) failed', summary_line)
            if m:
                failed = int(m.group(1))
            m = re.search(r'(\d+) error', summary_line)
            if m:
                errors = int(m.group(1))
            m = re.search(r'(\d+) skipped', summary_line)
            if m:
                skipped = int(m.group(1))
            m = re.search(r'in ([\d.]+[smh])', summary_line)
            if m:
                duration = m.group(1)

            # Extract FAILED test names
            failed_tests = re.findall(r'FAILED\s+(.+?)(?:\s+-|$)', output, re.MULTILINE)

            return {
                "success": True,
                "exit_code": result.returncode,
                "all_passed": result.returncode == 0,
                "passed": passed,
                "failed": failed,
                "errors": errors,
                "skipped": skipped,
                "duration": duration,
                "summary": summary_line,
                "failed_tests": failed_tests[:20],
                "output": output[-8000:] if len(output) > 8000 else output,
            }
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Тесты превысили таймаут 300с"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ─── Сборка ───

    def _build(self, **kwargs):
        """Полный цикл сборки: stop → build.py → start."""
        import subprocess

        start_after = kwargs.get("start", True)
        if isinstance(start_after, str):
            start_after = start_after.lower() not in ("false", "0", "no")

        build_script = str(Path(self.workspace) / "source" / "build.py")
        venv_python = str(Path(self.workspace) / ".venv" / "Scripts" / "python.exe")
        if not Path(venv_python).exists():
            venv_python = str(Path(self.workspace) / ".venv" / "bin" / "python")
        if not Path(venv_python).exists():
            venv_python = "python"

        steps = []

        # Step 1: Stop koan.exe
        try:
            subprocess.run(
                ["taskkill", "/IM", "koan.exe", "/F"],
                capture_output=True, timeout=10,
            )
            steps.append("✅ koan.exe остановлен")
        except Exception:
            steps.append("ℹ️ koan.exe не запущен")

        # Step 2: Build
        try:
            result = subprocess.run(
                [venv_python, build_script],
                cwd=self.workspace,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
            )
            if result.returncode != 0:
                return {
                    "success": False,
                    "steps": steps + [f"❌ Сборка провалена: {result.stderr[-2000:]}"],
                    "exit_code": result.returncode,
                }
            steps.append("✅ Сборка завершена")
        except subprocess.TimeoutExpired:
            return {"success": False, "steps": steps + ["❌ Сборка: таймаут 300с"]}
        except Exception as e:
            return {"success": False, "steps": steps + [f"❌ Сборка: {e}"]}

        # Step 3: Start koan.exe
        if start_after:
            exe_path = str(Path(self.workspace) / "build" / "mind" / "koan" / "koan.exe")
            build_dir = str(Path(self.workspace) / "build")
            if Path(exe_path).exists():
                try:
                    subprocess.Popen(
                        [exe_path, "gui", "--no-browser"],
                        cwd=build_dir,
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP") else 0,
                    )
                    steps.append("✅ koan.exe запущен")
                except Exception as e:
                    steps.append(f"⚠️ Не удалось запустить: {e}")
            else:
                steps.append(f"⚠️ {exe_path} не найден")

        return {"success": True, "steps": steps}

    # ─── Управление проектами ───

    def _project_list(self, **kwargs):
        """Список всех проектов: исходники + билды; базовые проекты — с исходником и сборкой."""
        base = self._base_projects()
        base_names = {pr["name"] for pr in base}
        projects = []
        # Source projects
        src_dir = Path(self.projects_dir)
        if src_dir.exists():
            for p in sorted(src_dir.iterdir()):
                if p.is_dir() and not p.name.startswith("_"):
                    files = list(p.rglob("*"))
                    projects.append({
                        "name": p.name,
                        "location": "source",
                        "path": str(p),
                        "files_count": len([f for f in files if f.is_file()]),
                        "has_readme": (p / "README.md").exists(),
                    })
        # Built projects
        build_dir = Path(self.build_dir)
        if build_dir.exists():
            for p in sorted(build_dir.iterdir()):
                if p.is_dir() and not p.name.startswith("_"):
                    # Check if also in source
                    already_listed = any(pr["name"] == p.name for pr in projects)
                    if already_listed:
                        # Update existing
                        for pr in projects:
                            if pr["name"] == p.name:
                                pr["has_build"] = True
                                pr["build_path"] = str(p)
                    else:
                        projects.append({
                            "name": p.name,
                            "location": "build_only",
                            "path": str(p),
                            "files_count": len(list(p.rglob("*"))),
                            "has_readme": (p / "README.md").exists(),
                        })
        projects = [pr for pr in projects if pr["name"] not in base_names] + base
        return {"success": True, "projects": projects, "count": len(projects)}

    def _base_projects(self):
        """Базовые проекты Koan — глаза, тело, граф ресурсов (ARCH-3437 С14, Р6).

        Базовый проект — папка инструментов с манифестом `project.json`. У собранного Koan
        исходник — рабочая копия в `build/projects/<проект>`, сборка — `build/instruments/<проект>`;
        из исходников Koan исходник — `koan/instruments/<проект>`, сборка — та же папка сборки
        рабочей папки, если она есть.
        """
        import instruments_path
        import project_manifest

        tools = instruments_path.instruments_dir()
        frozen = instruments_path.build_root() is not None
        builds = tools if frozen else Path(self.workspace) / "build" / "instruments"
        found = []
        for name, manifest in project_manifest.base_projects(tools)[0]:
            source = Path(self.projects_dir) / name if frozen else tools / name
            build = builds / name
            files = [f for f in source.rglob("*") if f.is_file()] if source.is_dir() else []
            found.append({
                "name": name,
                "location": "base",
                "base": True,
                "version": manifest["version"],
                "build_kind": manifest["build"]["kind"],
                "path": str(source) if source.is_dir() else None,
                "has_source": source.is_dir(),
                "files_count": len(files),
                "has_readme": (source / "README.md").exists(),
                "has_build": build.is_dir(),
                "build_path": str(build) if build.is_dir() else None,
            })
        return found

    def _project_build(self, **kwargs):
        """Пересобрать базовый проект из рабочей копии и поставить сборку на место активной (С16)."""
        import project_rebuild
        name = kwargs.get("name", "")
        if not name:
            return {"success": False, "error": "Укажите name"}
        answer = project_rebuild.build(name)
        return dict(answer, success=answer["ok"])

    def _project_reset(self, **kwargs):
        """«Сбросить к базе»: базовая копия проекта встаёт на место активной сборки (С16)."""
        import project_rebuild
        name = kwargs.get("name", "")
        if not name:
            return {"success": False, "error": "Укажите name"}
        answer = project_rebuild.reset(name)
        return dict(answer, success=answer["ok"])

    def _project_info(self, **kwargs):
        """Информация о проекте: файлы, размер, README."""
        name = kwargs.get("name", "")
        if not name:
            return {"success": False, "error": "Укажите name"}

        # Check source first, then build
        src_path = Path(self.projects_dir) / name
        build_path = Path(self.build_dir) / name

        project_path = src_path if src_path.exists() else build_path
        if not project_path.exists():
            return {"success": False, "error": f"Проект '{name}' не найден"}

        files = []
        total_size = 0
        for f in sorted(project_path.rglob("*")):
            if f.is_file():
                sz = f.stat().st_size
                total_size += sz
                files.append({"path": str(f.relative_to(project_path)), "size": sz})

        result = {
            "success": True,
            "name": name,
            "path": str(project_path),
            "files": files[:100],
            "total_files": len(files),
            "total_size": total_size,
            "has_source": src_path.exists(),
            "has_build": build_path.exists(),
        }

        # Read README
        readme = project_path / "README.md"
        if readme.exists():
            try:
                result["readme"] = readme.read_text(encoding="utf-8")[:5000]
            except Exception:
                pass

        return result

    # ─── Семантическая память (RAG) ───

    def _memory_recall(self, **kwargs):
        """Семантический поиск по памяти. Параметры: query (обязательный), top_k, min_score, type_filter, mode."""
        vs = self.vector_store
        if vs is None or not vs.ready:
            return {"success": False, "error": "VectorStore не инициализирован (нет numpy или embedding модели)"}
        query = kwargs.get("query", "")
        if not query:
            return {"success": False, "error": "Укажите query — текстовый запрос"}
        top_k = int(kwargs.get("top_k", 5))
        min_score = float(kwargs.get("min_score", 0.25))
        type_filter = kwargs.get("type_filter", "")
        mode = kwargs.get("mode", "")
        return vs.recall(query, top_k=top_k, min_score=min_score, type_filter=type_filter, mode=mode)

    def _memory_autoindex(self, **kwargs):
        """Включить/выключить авто-индексацию RAG. Параметры: enabled (обязательный)."""
        vs = self.vector_store
        if vs is None:
            return {"success": False, "error": "VectorStore не инициализирован"}
        enabled = kwargs.get("enabled")
        if enabled is None:
            return {"success": False, "error": "Укажите enabled (true/false)"}
        if isinstance(enabled, str):
            enabled = enabled.lower() in ("true", "1", "yes")
        vs.set_autoindex(bool(enabled))
        return {"success": True, "autoindex": vs._autoindex}

    def _memory_reindex(self, **kwargs):
        """Полная переиндексация всех сущностей для RAG. Параметры: нет."""
        vs = self.vector_store
        if vs is None or not vs.ready:
            return {"success": False, "error": "VectorStore не инициализирован"}
        return vs.reindex_all()

    def _memory_stats(self, **kwargs):
        """Статистика семантической памяти. Параметры: нет."""
        vs = self.vector_store
        if vs is None:
            return {"success": False, "error": "VectorStore не инициализирован", "ready": False}
        return vs.get_stats()

    def _semantic_tag_search(self, **kwargs):
        """Поиск объектов по семантической теме. Параметры: tag (обязательный), top_k, min_score, type_filter."""
        vs = self.vector_store
        if vs is None or not vs.ready:
            return {"success": False, "error": "VectorStore не инициализирован"}
        tag = kwargs.get("tag", "")
        if not tag:
            return {"success": False, "error": "Укажите tag — тема для поиска"}
        top_k = int(kwargs.get("top_k", 5))
        min_score = float(kwargs.get("min_score", 0.3))
        type_filter = kwargs.get("type_filter", "")
        return vs.search_by_semantic_tag(
            tag, top_k=top_k, min_score=min_score, type_filter=type_filter
        )

    def _session_search(self, **kwargs):
        """Поиск по прошлым диалогам (conversations). Параметры: query (обязательный), limit."""
        query = kwargs.get("query", "").strip().lower()
        if not query:
            return {"success": False, "error": "Укажите query — текст для поиска"}
        limit = int(kwargs.get("limit", 5))
        conv_dir = Path(self.data_root) / "_conversations"
        if not conv_dir.exists():
            return {"success": True, "results": [], "total": 0}

        results = []
        query_words = query.split()

        for fp in sorted(conv_dir.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True):
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                messages = data.get("messages", [])
                title = data.get("title", "")
                conv_id = data.get("id", fp.stem)
                date = data.get("date", "")

                for msg in messages:
                    content = msg.get("content", "")
                    if not content:
                        continue
                    content_lower = content.lower()
                    if all(w in content_lower for w in query_words):
                        # Извлекаем snippet вокруг первого совпадения
                        idx = content_lower.find(query_words[0])
                        start = max(0, idx - 60)
                        snippet = content[start:start + 200]
                        results.append({
                            "conversation_id": conv_id,
                            "title": title,
                            "date": date,
                            "role": msg.get("role", ""),
                            "snippet": snippet.strip(),
                        })
                        break  # одно совпадение на диалог
            except Exception:
                continue
            if len(results) >= limit:
                break

        return {"success": True, "results": results, "total": len(results)}

    # ─── Vision / Изображения ───
    # Старые инструменты (screenshot / describe_image / screen_look / device_screenshot)
    # удалены — используй единый `look` (см. _tool_look).

    def _tool_look(self, **kwargs):
        """Единый фасад SmartLook для всех визуальных задач агента."""
        sl = getattr(self, '_smart_look', None)
        if sl is None:
            return {
                "success": False,
                "error": "SmartLook не подключён — пересоберите koan.exe "
                         "(wire(smart_look=...) должен быть вызван)",
            }
        try:
            result = sl.look(**kwargs)
        except Exception as e:
            return {"success": False, "error": f"SmartLook error: {e}"}
        d = result.to_dict()
        # Hint для модели — пересказывай описание своими словами
        if d.get("success") and d.get("description"):
            d.setdefault(
                "_response_hint",
                "Перескажи описание своими словами. "
                "НЕ показывай путь, размеры и технические поля."
            )
        return d

    def _body_request(self, tool="", op="", args=None, reason="", *, _body_scope=None,
                      _continuation_client=None, **extra):
        """Тело: команды программ рабочего стола, найденные по их BODY, в конверте docs/projects/body.md.

        Слово человека для операций world — текст хода, который он написал: его ставит ядро, а не модель.
        """
        from body_bridge import request
        if _continuation_client is not None:
            from body_continuation_host import _Client
            if type(_continuation_client) is not _Client:
                raise ValueError('body-bound-client')
            _continuation_client._projection()
            return request(tool, op, args, reason, extra=extra, client=_continuation_client)
        return request(tool, op, args, reason, extra=extra,
                       heard=lambda: getattr(self, "_task_context", "") or "",
                       client=(_continuation_client if _continuation_client is not None else
                               _body_scope.client() if _body_scope is not None else
                               (getattr(self, "_body_owned_client", None) or
                                getattr(getattr(self, "_body_namespace_owner", None), "client", None))))

    def _body_wait(self, request_id="", timeout_ms=30000, *, _body_scope=None, **_):
        """Тело: конец запроса, на который body_request ответил running."""
        from body_bridge import wait
        return wait(request_id, timeout_ms, client=(_body_scope.client() if _body_scope is not None
                                                  else (getattr(self, "_body_owned_client", None) or
                                getattr(getattr(self, "_body_namespace_owner", None), "client", None))))

    def _site_inspect(self, **kwargs):
        """Осмотреть сайт: открыть, прочитать текст, прокрутить целиком, описать каждый экран через vision.

        Возвращает текст + vision-описание каждого экрана страницы.
        """
        url = kwargs.get("url", "").strip()
        if not url:
            return {"success": False, "error": "Нужен аргумент url"}

        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        max_screens = 15
        try:
            max_screens = int(kwargs.get("max_screens", 15))
        except (ValueError, TypeError):
            pass

        results = {"success": True, "url": url, "text": "", "vision": [], "screenshots": []}

        # 1. Открыть страницу
        open_r = self.call("plugin:web_browser", action="open", url=url, wait_for="networkidle", timeout=30)
        if not open_r.get("success"):
            return {"success": False, "error": f"Не удалось открыть: {open_r.get('error', '?')}",
                    "url": url}
        results["title"] = open_r.get("title", "")

        # 2. Прочитать текст
        read_r = self.call("plugin:web_browser", action="read", max_length=30000)
        if read_r.get("success"):
            results["text"] = read_r.get("text", "")[:30000]
            results["text_length"] = len(results["text"])

        # 3. Скроллинг + скриншоты каждого экрана
        scan_r = self.call("plugin:web_browser", action="scan", max_screens=max_screens)
        if not scan_r.get("success"):
            # Даже без скриншотов — вернуть текст
            results["scan_error"] = scan_r.get("error", "?")
            return results

        results["page_height"] = scan_r.get("page_height", 0)
        results["total_screens"] = scan_r.get("total_screens", 0)
        screenshots = scan_r.get("screenshots", [])
        results["screenshots"] = [s["path"] for s in screenshots]

        # 4. Vision-анализ каждого скриншота
        vd = getattr(self, '_vision_describer', None)
        compat = getattr(self, 'model_compat', None) or {}
        provider = getattr(self, 'llm_provider', None)
        has_vision = (provider and compat.get("supports_vision")) or vd

        if has_vision and screenshots:
            import base64 as _b64
            for shot in screenshots:
                try:
                    raw = Path(shot["path"]).read_bytes()
                    b64 = _b64.b64encode(raw).decode()

                    desc = ""
                    screen_label = f"экран {shot['screen']}/{len(screenshots)}"

                    # Сначала пробуем текущую модель с vision
                    if provider and compat.get("supports_vision"):
                        try:
                            r = provider.generate_sync(
                                prompt=f"Подробно опиши что видно на этом скриншоте веб-страницы ({screen_label}). "
                                       f"URL: {url}. Опиши ключевые элементы, тексты, изображения.",
                                images=[b64],
                            )
                            desc = r.get("response", "") if isinstance(r, dict) else str(r)
                        except Exception:
                            pass

                    # Fallback: VisionDescriber
                    if not desc and vd:
                        desc = vd.describe(image_base64=b64)

                    results["vision"].append({
                        "screen": shot["screen"],
                        "scroll_y": shot.get("scroll_y", 0),
                        "description": desc.strip() if desc else "(vision недоступен)",
                    })
                except Exception as e:
                    results["vision"].append({
                        "screen": shot["screen"],
                        "description": f"(ошибка: {e})",
                    })

        return results

    # ─── Обучение на ошибках ───

    def _error_stats(self, **kwargs):
        """Статистика ошибок tool calling: паттерны, частые ошибки, решения."""
        el = self.error_learner
        if el is None:
            return {"success": False, "error": "ErrorLearner не инициализирован"}
        return el.get_error_stats()
