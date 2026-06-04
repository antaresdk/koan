"""
Koan Mind Build Script

Собирает сознание в standalone .exe, не требующий Python.
"""

import subprocess
import sys
import shutil
import importlib.util
import hashlib
import os
from pathlib import Path

# Fix: CP1251 terminal can't print emoji/unicode — replace instead of crash
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(errors="replace")


def _sync_extension_requirements(source_root: Path, build_root: Path):
    """Copy the shared extension requirements manifest into build/projects/."""
    plugin_requirements_src = source_root / "src" / "projects" / "requirements.txt"
    if not plugin_requirements_src.exists():
        return None

    plugin_requirements_dst = build_root / "projects" / "requirements.txt"
    plugin_requirements_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(plugin_requirements_src), str(plugin_requirements_dst))
    return plugin_requirements_dst


def _import_diagnostics_bundle(source_mind: Path):
    source_text = str(source_mind)
    if source_text not in sys.path:
        sys.path.insert(0, source_text)
    import diagnostics_bundle

    return diagnostics_bundle


def _run_diagnostics_bundle_gate(source_mind: Path, data_dir: Path, repo_root: Path) -> dict:
    diagnostics_bundle = _import_diagnostics_bundle(source_mind)
    bundle = diagnostics_bundle.build_diagnostics_bundle(data_dir, repo_root=repo_root)
    scan = diagnostics_bundle.assert_diagnostics_bundle_clean(bundle["path"])
    return {**bundle, "pii_scan": scan}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _add_data_arg(src: Path | str, dst: str) -> str:
    """Return a PyInstaller --add-data value for the current platform."""
    return f"{src}{os.pathsep}{dst}"


def _sync_prompt_sections(source_root: Path, build_root: Path) -> list[Path]:
    """Sync bundled prompt markdown sections into the existing build tree."""
    prompts_src = source_root / "src" / "mind" / "prompts"
    if not prompts_src.exists():
        return []

    koan_root = build_root / "mind" / "koan"
    candidate_targets = []
    legacy_prompts = koan_root / "prompts"
    bundled_prompts = koan_root / "_internal" / "prompts"
    if legacy_prompts.exists():
        candidate_targets.append(legacy_prompts)
    if bundled_prompts.exists() or not candidate_targets:
        candidate_targets.append(bundled_prompts)

    source_sections = sorted(prompts_src.glob("*.md"))
    source_names = {path.name for path in source_sections}
    synced: list[Path] = []
    for target_dir in candidate_targets:
        target_dir.mkdir(parents=True, exist_ok=True)
        for stale in target_dir.glob("*.md"):
            if stale.name not in source_names:
                stale.unlink()
        for src_file in source_sections:
            dst_file = target_dir / src_file.name
            shutil.copy2(str(src_file), str(dst_file))
            synced.append(dst_file)
    return synced


def _sync_bundled_base_plugins(source_root: Path, build_root: Path) -> list[Path]:
    """Mirror source base plugins into the frozen bundle tree."""
    plugins_src = source_root / "src" / "mind" / "base_plugins"
    if not plugins_src.exists():
        return []

    plugins_dst = build_root / "mind" / "koan" / "_internal" / "base_plugins"
    if plugins_dst.exists():
        shutil.rmtree(plugins_dst)
    shutil.copytree(
        str(plugins_src),
        str(plugins_dst),
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    return sorted(
        path
        for path in plugins_dst.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    )


def _sync_bundled_gui(source_root: Path, build_root: Path) -> list[Path]:
    """Mirror GUI web assets into the frozen bundle tree."""
    gui_src = source_root / "src" / "mind" / "gui"
    if not gui_src.exists():
        return []

    gui_dst = build_root / "mind" / "koan" / "gui"
    if gui_dst.exists():
        shutil.rmtree(gui_dst)
    shutil.copytree(
        str(gui_src),
        str(gui_dst),
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    return sorted(
        path
        for path in gui_dst.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    )


def _verify_resource_graph_gui_bundle(gui_root: Path) -> None:
    """Fail the build if Resource Graph workbench assets are missing or stale."""
    required_files = (
        "js/resource_graph_workbench.js",
        "vendor/cytoscape.min.js",
        "css/resource_graph.css",
    )
    missing = [rel for rel in required_files if not (gui_root / rel).is_file()]
    if missing:
        raise RuntimeError(
            "Resource Graph GUI bundle incomplete after sync: "
            + ", ".join(missing)
        )

    index = (gui_root / "index.html").read_text(encoding="utf-8")
    for needle in (
        "resourceGraphMain",
        "resourceGraphWorkbench",
        "resource_graph_workbench.js",
        "cytoscape.min.js",
        "resource_graph.css",
    ):
        if needle not in index:
            raise RuntimeError(f"index.html missing Resource Graph hook: {needle}")

    sidebar = (gui_root / "js" / "sidebar.js").read_text(encoding="utf-8")
    if "resourceGraphHealthList" in sidebar:
        raise RuntimeError(
            "sidebar.js still references legacy resourceGraphHealthList renderer"
        )
    if "resourceGraphWorkbench" not in sidebar:
        raise RuntimeError("sidebar.js must delegate to resourceGraphWorkbench")


def _sync_source_plugins(
    source_root: Path,
    build_root: Path,
    *,
    overwrite_existing: bool,
) -> tuple[list[Path], list[str]]:
    """Sync source-controlled extension plugins into build/projects/_plugins/."""
    src_plugins = source_root / "src" / "projects" / "_plugins"
    if not src_plugins.exists():
        return [], []

    dst_plugins = build_root / "projects" / "_plugins"
    dst_plugins.mkdir(parents=True, exist_ok=True)

    synced: list[Path] = []
    stale: list[str] = []
    for src_file in sorted(src_plugins.iterdir()):
        if src_file.name.startswith("_") or src_file.name == "__pycache__":
            continue
        if src_file.suffix not in (".py", ".md"):
            continue

        dst_file = dst_plugins / src_file.name
        if dst_file.exists() and not overwrite_existing:
            try:
                if _sha256(src_file) != _sha256(dst_file):
                    stale.append(src_file.name)
            except OSError:
                pass
            continue

        shutil.copy2(str(src_file), str(dst_file))
        synced.append(dst_file)

    return synced, stale


def _consume_path_option(args: list[str], option: str) -> Path | None:
    """Remove an optional path argument from args and return it."""
    prefix = f"{option}="
    for index, arg in enumerate(list(args)):
        if arg == option:
            if index + 1 >= len(args):
                raise ValueError(f"{option} requires a path")
            value = args[index + 1]
            del args[index:index + 2]
            return Path(value).expanduser().resolve()
        if arg.startswith(prefix):
            value = arg[len(prefix):]
            del args[index]
            return Path(value).expanduser().resolve()
    return None


def build(build_root: Path | None = None):
    source_root = Path(__file__).parent
    source_mind = source_root / "src" / "mind"
    build_root = build_root or source_root.parent / "build"
    build_mind = build_root / "mind"
    
    # Пути к данным, которые нужно включить в сборку
    data_dirs = [
        (str(source_mind / "ollama"), "ollama"),
        (str(source_mind / "prompts"), "prompts"),
        (str(source_mind / "base_plugins"), "base_plugins"),
        (str(source_mind / "base_managers"), "base_managers"),
    ]
    
    add_data = []
    for src, dst in data_dirs:
        add_data.extend(["--add-data", _add_data_arg(src, dst)])

    # RG-7: graph_policy.yaml лежит рядом с graph_policy.py — добавляем
    # как data-файл в корень bundled-tree.
    graph_policy_yaml = source_mind / "graph_policy.yaml"
    if graph_policy_yaml.exists():
        add_data.extend(["--add-data", _add_data_arg(graph_policy_yaml, ".")])
    
    # certifi CA bundle — PyInstaller не включает data-файлы автоматически
    collect_data = [
        "--collect-data", "certifi",
        # playwright driver (node.exe + package/) — ~100MB, needed for web_browser
        "--collect-data", "playwright",
        # matrix-nio — optional, for channel_adapter_matrix plugin
        "--collect-data", "nio",
    ]
    
    # Скрытые импорты
    hidden = [
        "--hidden-import", "tools",
        "--hidden-import", "tools.file_tools",
        "--hidden-import", "tools.code_tools",
        "--hidden-import", "tools.terminal_tools",
        "--hidden-import", "tools.os_tools",
        "--hidden-import", "tools.plugin_loader",
        "--hidden-import", "tools.tool_schemas",
        "--hidden-import", "tools.constants",
        "--hidden-import", "tools.plugin_tools",
        "--hidden-import", "tools.entity_tools",
        "--hidden-import", "tools.dispatcher",
        "--hidden-import", "tools.descriptions",
        "--hidden-import", "api",
        "--hidden-import", "api.consciousness",
        "--hidden-import", "api.ollama",
        "--hidden-import", "api.prompt",
        "--hidden-import", "memory",
        "--hidden-import", "planner",
        "--hidden-import", "context",
        "--hidden-import", "project_registry",
        "--hidden-import", "sqlite_store",
        "--hidden-import", "entity_store",
        "--hidden-import", "entity_manager_loader",
        "--hidden-import", "queue_adapter",
        "--hidden-import", "skill_manager",
        "--hidden-import", "introspection",
        "--hidden-import", "reflections",
        "--hidden-import", "reflections.engine",
        "--hidden-import", "reflections.balancer",
        "--hidden-import", "reflections.stack",
        "--hidden-import", "reflections.modes",
        "--hidden-import", "reflections.mode_registry",
        "--hidden-import", "reflections.agent",
        "--hidden-import", "reflections.ollama",
        "--hidden-import", "reflections.parsing",
        "--hidden-import", "reflections.constants",
        "--hidden-import", "activity_monitor",
        "--hidden-import", "logger",
        "--hidden-import", "gui_server",
        "--hidden-import", "koan_tray",
        "--hidden-import", "pystray",
        "--hidden-import", "PIL",
        "--hidden-import", "PIL.Image",
        "--hidden-import", "PIL.ImageDraw",
        "--hidden-import", "gui_app",
        "--hidden-import", "desktop_popup",
        "--hidden-import", "audio",
        "--hidden-import", "audio.meeting_pipeline",
        "--hidden-import", "audio.meeting_transcriber",
        "--hidden-import", "feed_manager",
        "--hidden-import", "context_processor",
        "--hidden-import", "vector_store",
        "--hidden-import", "error_learner",
        "--hidden-import", "html",
        "--hidden-import", "html.parser",
        # ddgs (DuckDuckGo Search) — used by web_search plugin at runtime
        "--hidden-import", "ddgs",
        "--hidden-import", "ddgs.ddgs",
        "--hidden-import", "ddgs.base",
        "--hidden-import", "ddgs.engines",
        "--hidden-import", "ddgs.engines.duckduckgo",
        "--hidden-import", "ddgs.engines.duckduckgo_images",
        "--hidden-import", "ddgs.engines.duckduckgo_news",
        "--hidden-import", "ddgs.engines.duckduckgo_videos",
        "--hidden-import", "ddgs.engines.bing",
        "--hidden-import", "ddgs.engines.bing_news",
        "--hidden-import", "ddgs.engines.brave",
        "--hidden-import", "ddgs.engines.google",
        "--hidden-import", "ddgs.engines.yahoo",
        "--hidden-import", "ddgs.engines.yahoo_news",
        "--hidden-import", "ddgs.engines.yandex",
        "--hidden-import", "ddgs.engines.mojeek",
        "--hidden-import", "ddgs.engines.wikipedia",
        "--hidden-import", "ddgs.engines.grokipedia",
        "--hidden-import", "ddgs.engines.annasarchive",
        "--hidden-import", "ddgs.http_client",
        "--hidden-import", "ddgs.exceptions",
        "--hidden-import", "ddgs.results",
        "--hidden-import", "ddgs.similarity",
        "--hidden-import", "ddgs.utils",
        "--hidden-import", "primp",
        # sqlite3 — used by plugins at runtime (latency_collector и др.)
        "--hidden-import", "sqlite3",
        # sqlite-vec — optional extension for in-database KNN search
        "--hidden-import", "sqlite_vec",
        # mss — screenshot library (vision tools п.2.4)
        "--hidden-import", "mss",
        "--hidden-import", "mss.tools",
        # playwright — web browser automation (bundled for self-contained exe)
        "--hidden-import", "playwright",
        "--hidden-import", "playwright.sync_api",
        "--hidden-import", "playwright.async_api",
        "--hidden-import", "playwright._impl",
        "--hidden-import", "playwright._impl._connection",
        "--hidden-import", "playwright._impl._driver",
        "--hidden-import", "playwright._impl._transport",
        "--hidden-import", "greenlet",
        # pywebview — native desktop window (app mode)
        "--hidden-import", "webview",
        "--hidden-import", "webview.platforms.qt",
        "--hidden-import", "webview.util",
        # ── Architecture modules (Stages A–N) ──
        "--hidden-import", "entity_registry",
        "--hidden-import", "entity_queue",
        "--hidden-import", "queue_adapter",
        "--hidden-import", "chat_store",
        "--hidden-import", "concurrency",
        "--hidden-import", "descriptor",
        "--hidden-import", "universal_index",
        "--hidden-import", "enricher",
        "--hidden-import", "parent_chain",
        "--hidden-import", "channel_adapter",
        "--hidden-import", "feed_projection",
        "--hidden-import", "lifecycle_manager",
        "--hidden-import", "streaming_executor",
        "--hidden-import", "skill_package",
        "--hidden-import", "koan_contour",
        "--hidden-import", "koan_crypto",
        "--hidden-import", "intent_interpreter",
        "--hidden-import", "satellite_pairing",
        "--hidden-import", "subconscious_person_attribution",
        "--hidden-import", "product_scenario_packets",
        "--hidden-import", "product_scenario_tools",
        "--hidden-import", "product_scenarios",
        "--hidden-import", "product_inbox_smoke",
        "--hidden-import", "inbox_projection",
        "--hidden-import", "beta_feedback",
        "--hidden-import", "connection_health",
        "--hidden-import", "email_connection_flow",
        "--hidden-import", "resource_graph_health",
        "--hidden-import", "satellite_contacts_bridge",
        "--hidden-import", "gui_handlers",
        "--hidden-import", "gui_handlers.beta_feedback",
        "--hidden-import", "gui_handlers.connections",
        "--hidden-import", "gui_handlers.inbox",
        "--hidden-import", "gui_handlers.onboarding",
        "--hidden-import", "gui_handlers.privacy",
        "--hidden-import", "gui_handlers.resource_graph",
        "--hidden-import", "onboarding",
        "--hidden-import", "onboarding.wizard",
        "--hidden-import", "diagnostics_bundle",
        "--hidden-import", "weak_llm_eval",
        # ── RG-7: device knowledge graph ──
        "--hidden-import", "resource_identity",
        "--hidden-import", "relay_event_adapter",
        "--hidden-import", "device_knowledge_projection",
        "--hidden-import", "graph_lifecycle",
        "--hidden-import", "verification_priority",
        "--hidden-import", "graph_verification_planner",
        "--hidden-import", "surface_identity",
        "--hidden-import", "graph_policy",
        "--hidden-import", "resource_topology_writer",
        "--hidden-import", "host_resource_emitter",
        "--hidden-import", "intent_orchestrator",
        "--hidden-import", "base_plugins.relay_connect_rg7",
    ]

    # Optional meeting transcription backend. Bundle only when available in the
    # current build environment so the base runtime stays lean.
    optional_hidden_modules = [
        "faster_whisper",
        "faster_whisper.audio",
        "faster_whisper.feature_extractor",
        "faster_whisper.tokenizer",
        "faster_whisper.transcribe",
        "ctranslate2",
        "av",
    ]
    for module_name in optional_hidden_modules:
        if importlib.util.find_spec(module_name) is not None:
            hidden.extend(["--hidden-import", module_name])
    
    # Пути поиска модулей
    paths = [
        "--paths", str(source_mind),
    ]
    
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onedir",
        "--name", "koan",
        "--distpath", str(build_mind),
        "--workpath", str(build_mind / "_work"),
        "--specpath", str(build_mind / "_work"),
        "--clean",
        "--noconfirm",
        *add_data,
        *collect_data,
        *hidden,
        *paths,
        str(source_mind / "cli.py"),
    ]
    
    print(f"[*] Сборка сознания в .exe...")
    print(f"    Исходник: {source_mind}")
    print(f"    Билд:     {build_mind}")
    print()
    
    result = subprocess.run(cmd, cwd=str(source_mind))
    
    if result.returncode == 0:
        # Копируем tools в сборку (на случай runtime-импорта)
        koan_dir = build_mind / "koan"
        tools_dst = koan_dir / "tools"
        tools_src = source_mind / "tools"
        if tools_src.exists():
            if tools_dst.exists():
                shutil.rmtree(tools_dst)
            shutil.copytree(str(tools_src), str(tools_dst))
        
        # Копируем api/ в сборку
        api_dst = koan_dir / "api"
        api_src = source_mind / "api"
        if api_src.exists():
            if api_dst.exists():
                shutil.rmtree(api_dst)
            shutil.copytree(str(api_src), str(api_dst))
        
        # Копируем reflections/ в сборку (пакет с engine, balancer, stack, modes)
        refl_dst = koan_dir / "reflections"
        refl_src = source_mind / "reflections"
        if refl_src.exists():
            if refl_dst.exists():
                shutil.rmtree(refl_dst)
            shutil.copytree(str(refl_src), str(refl_dst),
                           ignore=shutil.ignore_patterns('__pycache__'))

        # Копируем audio/ (meeting transcription pipeline)
        audio_dst = koan_dir / "audio"
        audio_src = source_mind / "audio"
        if audio_src.exists():
            if audio_dst.exists():
                shutil.rmtree(audio_dst)
            shutil.copytree(str(audio_src), str(audio_dst),
                           ignore=shutil.ignore_patterns('__pycache__'))
        
        # Плагины копируются в data/_plugins/ при создании data/ структуры (ниже)
        
        # Копируем planner, memory, context, logger + architecture modules
        for module in [
            "planner.py", "memory.py", "context.py", "project_registry.py",
            "entity_store.py", "introspection.py",
            "activity_monitor.py", "logger.py", "gui_server.py", "gui_app.py",
            "desktop_popup.py",
            "vector_store.py", "vision_describer.py",
            # Architecture modules (Stages A–N)
            "entity_registry.py", "entity_queue.py", "queue_adapter.py",
            "chat_store.py",
            "concurrency.py", "descriptor.py", "universal_index.py",
            "enricher.py", "parent_chain.py", "channel_adapter.py",
            "feed_projection.py", "lifecycle_manager.py", "streaming_executor.py",
            "skill_package.py", "koan_contour.py", "koan_crypto.py",
            "intent_interpreter.py", "satellite_pairing.py",
            "subconscious_person_attribution.py",
            "product_scenario_packets.py", "product_scenario_tools.py",
            "product_scenarios.py", "product_inbox_smoke.py",
            "inbox_projection.py",
            "beta_feedback.py", "connection_health.py", "email_connection_flow.py",
            "resource_graph_health.py", "satellite_contacts_bridge.py",
            "diagnostics_bundle.py",
            "weak_llm_eval.py",
            "relay_http_tunnel.py",
            # RG-7: device knowledge graph
            "resource_identity.py", "relay_event_adapter.py",
            "device_knowledge_projection.py", "graph_lifecycle.py",
            "verification_priority.py", "graph_verification_planner.py",
            "surface_identity.py", "graph_policy.py",
            "resource_topology_writer.py",
            "host_resource_emitter.py",
            "intent_orchestrator.py",
        ]:
            src = source_mind / module
            dst = koan_dir / module
            if src.exists():
                shutil.copy2(str(src), str(dst))

        # Копируем GUI handler mixins and onboarding package for modular imports.
        for package_name in ["gui_handlers", "onboarding"]:
            pkg_src = source_mind / package_name
            pkg_dst = koan_dir / package_name
            if pkg_src.exists():
                if pkg_dst.exists():
                    shutil.rmtree(pkg_dst)
                shutil.copytree(str(pkg_src), str(pkg_dst), ignore=shutil.ignore_patterns("__pycache__"))
        
        # Копируем gui/ (веб-интерфейс)
        synced_gui = _sync_bundled_gui(source_root, build_mind.parent)
        if synced_gui:
            _verify_resource_graph_gui_bundle(build_mind.parent / "mind" / "koan" / "gui")
            print(f"    🖥️ Скопирован GUI bundle ({len(synced_gui)} файлов)")
        
        # ── Синхронизация Primary feed UI в соседние проекты ──
        feed_shared = source_mind / "gui" / "feed_shared.js"
        if feed_shared.exists():
            repo_root = Path(__file__).parent.parent.parent
            sibling_targets = [
                repo_root / "ai_koan_satellite" / "app" / "src" / "main" / "assets",
                repo_root / "ai_sangha_relay" / "src" / "web",
            ]
            for target_dir in sibling_targets:
                if target_dir.exists():
                    shutil.copy2(str(feed_shared), str(target_dir / "feed_shared.js"))
                    print(f"    🔄 feed_shared.js → {target_dir.parent.parent.name}/")
            # Relay renders the shared stream with Primary's feed card code and CSS.
            # This keeps Relay visually aligned when the Primary feed UI changes.
            relay_web = repo_root / "ai_sangha_relay" / "src" / "web"
            if relay_web.exists():
                relay_feed_assets = [
                    (source_mind / "gui" / "js" / "ui_manifest_data.js", relay_web / "ui_manifest_data.js"),
                    (source_mind / "gui" / "js" / "feed_entry.js", relay_web / "primary_feed_entry.js"),
                    (source_mind / "gui" / "js" / "feed_detail.js", relay_web / "primary_feed_detail.js"),
                    (source_mind / "gui" / "css" / "chat.css", relay_web / "primary_feed.css"),
                ]
                for src, dst in relay_feed_assets:
                    if src.exists():
                        shutil.copy2(str(src), str(dst))
                print("    🔄 Primary feed renderer → ai_sangha_relay/")

            # Satellite packages app/web_ui/ as the Android WebView bundle. Keep the
            # feed renderer/CSS there byte-for-byte aligned with Primary as well.
            feed_widget = source_mind / "gui" / "feed_widget.html"
            satellite_web = repo_root / "ai_koan_satellite" / "app" / "web_ui"
            if satellite_web.exists():
                satellite_feed_assets = [
                    (feed_shared, satellite_web / "feed_shared.js"),
                    (source_mind / "gui" / "js" / "feed_entry.js", satellite_web / "js" / "feed_entry.js"),
                    (source_mind / "gui" / "js" / "feed_detail.js", satellite_web / "js" / "feed_detail.js"),
                    (source_mind / "gui" / "css" / "chat.css", satellite_web / "css" / "chat.css"),
                    (feed_widget, satellite_web / "feed_widget.html"),
                ]
                for src, dst in satellite_feed_assets:
                    if src.exists() and dst.parent.exists():
                        shutil.copy2(str(src), str(dst))
                print("    🔄 Primary feed renderer → ai_koan_satellite/web_ui/")

        # ── Phrase manifests (canonical, shared with satellites/relay) ──
        # init_phrase.json — «Коан, запиши разговор» (start meeting)
        # stop_phrase.json — «Коан, стоп»            (stop meeting)
        try:
            import sys as _sys
            _audio_pkg = source_mind / "audio"
            if str(_audio_pkg) not in _sys.path:
                _sys.path.insert(0, str(source_mind))
            from audio.stop_phrase import write_manifest as _write_stop_phrase_manifest  # type: ignore
            from audio.init_phrase import write_manifest as _write_init_phrase_manifest  # type: ignore
            _repo_root = Path(__file__).parent.parent.parent
            _phrase_specs = [
                ("stop_phrase.json", _write_stop_phrase_manifest),
                ("init_phrase.json", _write_init_phrase_manifest),
            ]
            _phrase_target_dirs = [
                _repo_root / "ai_koan_satellite" / "app" / "src" / "main" / "assets",
                _repo_root / "ai_sangha_relay" / "src" / "web",
            ]
            for _name, _writer in _phrase_specs:
                for _dir in _phrase_target_dirs:
                    if _dir.exists():
                        _writer(_dir / _name)
                        print(f"    🔄 {_name} → {_dir.parent.parent.name}/")
        except Exception as _e:
            print(f"    ⚠️  phrase manifest sync failed: {_e}")
        
        # ── Фикс: certifi CA bundle (--collect-data иногда не копирует) ──
        certifi_dst = koan_dir / "_internal" / "certifi" / "cacert.pem"
        if not certifi_dst.exists():
            try:
                import certifi
                certifi_src = Path(certifi.where())
                certifi_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(certifi_src), str(certifi_dst))
                print(f"    🔒 Скопирован cacert.pem ({certifi_dst.stat().st_size} байт)")
            except Exception as e:
                print(f"    ⚠️ Не удалось скопировать cacert.pem: {e}")
        
        # ── Фикс: base_plugins (--add-data иногда не копирует или оставляет stale bundle) ──
        synced_base_plugins = _sync_bundled_base_plugins(source_root, build_root)
        if synced_base_plugins:
            bp_dst = koan_dir / "_internal" / "base_plugins"
            py_count = sum(1 for path in synced_base_plugins if path.suffix == ".py")
            pkg_count = sum(
                1
                for d in bp_dst.iterdir()
                if d.is_dir() and (d / "__init__.py").exists()
            )
            print(f"    🔌 Скопированы base_plugins ({py_count} файлов, {pkg_count} пакетов)")
        
        # ── data/ — персистентное хранилище рядом с mind/ ──
        # build/data/ — НЕ внутри mind/, ребилд mind/ не затрагивает
        # При копировании build/ на другую машину всё идёт вместе
        build_root = build_mind.parent
        data_dir = build_root / "data"
        for subdir in ["_entities", "_memory", "_tasks", "_journal", "_context", "_config", "_logs", "_bridge", "_conversations", "_activity", "_vectors"]:
            (data_dir / subdir).mkdir(parents=True, exist_ok=True)
        
        # ── Миграция: build/mind/data/ → build/data/ (однократная) ──
        old_data = build_mind / "data"
        if old_data.exists() and old_data.is_dir():
            for item in old_data.iterdir():
                dst = data_dir / item.name
                if item.is_dir() and not dst.exists():
                    shutil.copytree(str(item), str(dst))
                    print(f"    📦 Migrated data: {item.name}/")
                elif item.is_dir() and dst.exists():
                    # Переносим файлы из старой папки в новую (не перезаписывая)
                    for f in item.iterdir():
                        df = dst / f.name
                        if not df.exists():
                            if f.is_file():
                                shutil.copy2(str(f), str(df))
                            elif f.is_dir():
                                shutil.copytree(str(f), str(df))
                elif item.is_file() and not dst.exists():
                    shutil.copy2(str(item), str(dst))
            shutil.rmtree(str(old_data))
            print(f"    ✅ Миграция build/mind/data/ → build/data/ завершена")
        
        # ── Плагины — в build/projects/_plugins/ рядом с mind/ ──
        plugins_dir = build_root / "projects" / "_plugins"
        plugins_dir.mkdir(parents=True, exist_ok=True)
        
        # Миграция плагинов из старого data/_plugins → projects/_plugins
        old_plugins = data_dir / "_plugins"
        if old_plugins.exists() and old_plugins.is_dir():
            for f in old_plugins.iterdir():
                df = plugins_dir / f.name
                if f.is_file() and not df.exists():
                    shutil.copy2(str(f), str(df))
                    print(f"    📦 Migrated plugin: {f.name}")
            shutil.rmtree(str(old_plugins))
        
        # Копируем stock-плагины из source/mind/plugins/ (стоковые, защищённые)
        # ПРИМЕЧАНИЕ: Base-плагины теперь вкомпилированы в exe (base_plugins/).
        # Этот блок оставлен для обратной совместимости со старой структурой source/mind/plugins/.
        stock_plugins = source_mind / "plugins"
        if stock_plugins.exists():
            for src_file in stock_plugins.iterdir():
                if src_file.name.startswith("_") or src_file.name == "__pycache__":
                    continue
                if src_file.suffix in (".py", ".md"):
                    dst_file = plugins_dir / src_file.name
                    if not dst_file.exists():
                        shutil.copy2(str(src_file), str(dst_file))
                        print(f"    📦 Stock plugin: {src_file.name}")
                    else:
                        if src_file.stat().st_mtime > dst_file.stat().st_mtime:
                            shutil.copy2(str(src_file), str(dst_file))
                            print(f"    🔄 Updated plugin: {src_file.name}")
        
        # ── EXTENSION плагины — НЕ перезаписываем ──
        # Base-плагины вкомпилированы в exe. Файлы в projects/_plugins/ — это extension-слой.
        # Если пользователь создал extension-версию плагина, она НЕ затрагивается при ребилде.
        # Миграция из source/src/projects/_plugins/ → build/projects/_plugins/
        # выполняется ТОЛЬКО для файлов, которых нет в extension dir (новые плагины).
        synced_src_plugins, stale_src_plugins = _sync_source_plugins(
            source_root,
            build_root,
            overwrite_existing=False,
        )
        for dst_file in synced_src_plugins:
            print(f"    📦 Migrated src plugin: {dst_file.name}")
        for plugin_name in stale_src_plugins:
            print(
                f"    ⚠️  Stale extension plugin: {plugin_name} "
                f"(source updated, extension copy untouched). "
                f"Run plugin_reset to revert to source version."
            )

        # ── Shared extension requirements: source/src/projects/ → build/projects/ ──
        plugin_requirements_dst = _sync_extension_requirements(source_root, build_root)
        if plugin_requirements_dst is not None:
            print("    📦 Synced plugin requirements: source/src/projects/requirements.txt → build/projects/")
        
        # ── Проекты (legacy UI excluded) — копируем из source ──
        src_projects_dir = Path(__file__).parent / "src" / "projects"
        dst_projects_dir = build_root / "projects"
        legacy_removed_projects = {"koan_gui"}
        for project_name in legacy_removed_projects:
            legacy_dst = dst_projects_dir / project_name
            if legacy_dst.exists():
                shutil.rmtree(str(legacy_dst), ignore_errors=True)
                print(f"    🧹 Removed legacy project UI: projects/{project_name}/")
        if src_projects_dir.exists():
            for project_dir in src_projects_dir.iterdir():
                # Пропускаем _plugins, _managers, __pycache__ и скрытые
                if project_dir.name.startswith("_") or project_dir.name.startswith(".") or project_dir.name == "__pycache__":
                    continue
                if project_dir.name in legacy_removed_projects:
                    continue
                if project_dir.is_dir():
                    dst_project = dst_projects_dir / project_dir.name
                    # Копируем/обновляем файлы проекта
                    dst_project.mkdir(parents=True, exist_ok=True)
                    for src_file in project_dir.rglob("*"):
                        if src_file.is_file() and "__pycache__" not in str(src_file):
                            rel = src_file.relative_to(project_dir)
                            dst_file = dst_project / rel
                            dst_file.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(str(src_file), str(dst_file))
                    print(f"    📂 Project synced: {project_dir.name}/ → projects/{project_dir.name}/")
        
        # ── Ярлыки для запуска без терминала ──
        shortcuts = {
            "Koan.vbs": (
                "' Koan AI — Desktop App\n"
                "Set WshShell = CreateObject(\"WScript.Shell\")\n"
                "WshShell.CurrentDirectory = CreateObject(\"Scripting.FileSystemObject\")"
                ".GetParentFolderName(WScript.ScriptFullName)\n"
                "WshShell.Run \"cmd /c start \"\"Koan\"\" /min koan\\koan.exe\", 0, False\n"
            ),
            "Koan Browser.vbs": (
                "' Koan AI \u2014 Browser GUI\n"
                "Set WshShell = CreateObject(\"WScript.Shell\")\n"
                "WshShell.CurrentDirectory = CreateObject(\"Scripting.FileSystemObject\")"
                ".GetParentFolderName(WScript.ScriptFullName)\n"
                "WshShell.Run \"cmd /c start \"\"Koan\"\" /min koan\\koan.exe gui\", 0, False\n"
            ),
            "Koan CLI.bat": (
                "@echo off\n"
                "title Koan AI\n"
                "cd /d \"%~dp0\"\n"
                "koan\\koan.exe\n"
                "pause\n"
            ),
        }
        for name, content in shortcuts.items():
            (build_mind / name).write_text(content, encoding="utf-8")

        try:
            diagnostics_result = _run_diagnostics_bundle_gate(source_mind, data_dir, source_root.parent)
            print(
                "    🔎 Diagnostics bundle PII scan: "
                f"0 hits, {len(diagnostics_result.get('entries', []))} entries"
            )
        except Exception as exc:
            print(f"    ✗ Diagnostics bundle PII redactor failed: {exc}")
            sys.exit(1)
        
        print()
        print(f"[✓] Сборка завершена!")
        print(f"    Запуск:   {koan_dir / 'koan.exe'}")
        print(f"    Данные:   {data_dir}")
        print(f"    Плагины:  {plugins_dir}")
        print(f"    Ярлыки:   Koan.vbs | Koan Browser.vbs | Koan CLI.bat")
        print(f"    Или:     {koan_dir / 'koan.exe'} status")
    else:
        print(f"[✗] Ошибка сборки (код {result.returncode})")
        sys.exit(1)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        build_root_override = _consume_path_option(args, "--build-root")
    except ValueError as exc:
        print(f"[✗] {exc}")
        return 2

    deploy_satellites = "--deploy-satellites" in args
    skip_build = "--no-build" in args
    plugins_only = "--plugins-only" in args
    prompts_only = "--prompts-only" in args

    source_root = Path(__file__).parent
    build_root = build_root_override or source_root.parent / "build"
    if build_root_override is not None:
        print(f"[i] External build root: {build_root}")

    if plugins_only or prompts_only:
        if prompts_only:
            synced_prompts = _sync_prompt_sections(source_root, build_root)
            print(f"[✓] Prompt sections synced: {len(synced_prompts)} file(s)")
        if plugins_only:
            synced_plugins, _ = _sync_source_plugins(
                source_root,
                build_root,
                overwrite_existing=True,
            )
            print(f"[✓] Source plugins synced: {len(synced_plugins)} file(s)")

        if skip_build:
            print("[i] --no-build: lightweight sync mode selected; full build already skipped")
        else:
            print("[i] Lightweight sync mode: full PyInstaller build skipped")
    elif not skip_build:
        build(build_root=build_root)
    else:
        print("[i] --no-build: пропуск сборки Koan Mind")

    if deploy_satellites:
        print()
        print("=" * 60)
        print("  Deploying satellites via auto_publish_satellite.ps1")
        print("=" * 60)
        repo_root = Path(__file__).parent.parent.parent
        script = repo_root / "ai_koan_satellite" / "scripts" / "auto_publish_satellite.ps1"
        if not script.exists():
            print(f"[✗] auto_publish_satellite.ps1 не найден: {script}")
            sys.exit(2)
        rc = subprocess.call([
            "powershell.exe", "-NoLogo", "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-File", str(script),
            "-ReleaseNotes", "build.py --deploy-satellites",
        ])
        if rc != 0:
            print(f"[✗] auto_publish_satellite.ps1 завершился с кодом {rc}")
            sys.exit(rc)
        print("[✓] Satellites обновлены")

    return 0


if __name__ == "__main__":
    sys.exit(main())
