"""
Koan Mind Build Script

Собирает сознание в standalone .exe, не требующий Python.
"""

import subprocess
import sys
import shutil
import importlib.util
import hashlib
import json
import os
from pathlib import Path

# Fix: CP1251 terminal can't print emoji/unicode — replace instead of crash
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(errors="replace")


def _sync_core_requirements(source_root: Path, build_root: Path) -> None:
    """Mirror the core runtime manifest into the standalone build."""
    shutil.copy2(source_root / "requirements.txt", build_root / "requirements.txt")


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


def _bundled_data_dirs(source_mind: Path) -> list[tuple[str, str]]:
    """Data folders PyInstaller puts inside the exe.

    Base plugins and base entity managers are not among them: the built Koan reads them from
    build/instruments and build/entities next to the exe (ARCH-3437 С2, T-3440).
    """
    return [
        (str(source_mind / "ollama"), "ollama"),
        (str(source_mind / "prompts"), "prompts"),
    ]


# Imported by name from build/instruments at run time, never from the exe (ARCH-3437 С2).
BUNDLE_EXCLUDED_PACKAGES = ("base_plugins",)
# Shared core packages of source/src the core and the tools (body, eyes) both import. The build
# lays them as files in build/source/src, as in the sources, and keeps them out of the exe, so the
# body's origin check finds them under the code root (ARCH-3437 С3, Q-163 а). Same list as
# instruments_path.SHARED_SOURCE_PACKAGES.
SHARED_SOURCE_PACKAGES = ("recording_format",)
# The core's sources, laid as files in build/source/src/mind: the body in the tray
# (`body_tray.py`), which the eyes button of koan.exe raises, runs them with the tools' Python
# (ARCH-3437 С6), and the capture worker of the eyes imports the `recorder` package from them
# (С4). They stay in the exe as well. Runtime folders at the top of mind are not code and stay
# out: logs, the core's own data, the monitors' state.
SHARED_SOURCE_MIND_RUNTIME = ("data", "logs", "_monitors")
SHARED_SOURCE_IGNORED = ("__pycache__", "*.pyc", ".pytest_cache")
# Core modules and packages the tools import in their own Python; the build checks they are laid.
SHARED_SOURCE_MIND_MODULES = ("recorder", "body_tray", "app_type_evidence")
# The Python the built Koan runs its .py tools with, recorded by the build beside koan.exe
# (ARCH-3437 С6, first stage of Q-156 а): the interpreter that ran the build, or KOAN_TOOLS_PYTHON.
TOOLS_PYTHON_FILE = "tools-python.json"
# Third-party imports of the tools' run-time code: the capture worker and the recorder, the tray
# body, the graph passes (PIL, numpy, av, psutil, pystray; cryptography for production admission,
# mss for the body's target observer, win32gui for desktop observation, yaml for situations).
TOOLS_PYTHON_PACKAGES = ("PIL", "numpy", "psutil", "av", "pystray", "cryptography", "mss", "win32gui", "yaml")
# The Python laid inside the build (ARCH-3437 С6, second stage of Q-156 а, owner's choice: a copy of
# the build machine's Python, no downloads): build/instruments/python, laid again by every build
# after the wipe of build/instruments. Its base install without what the tools do not run, and in
# its site-packages only the distributions the tools' code imports (`tools_python_probe.py`): the
# packages above, and what the walk over the laid code from the entries below reaches — the tray
# body imports the core's modules, and through the graph model the reflection engine (requests).
TOOLS_PYTHON_DIR = "python"
# Folders of the build the tools import their own code from, in the walk's order.
TOOLS_PYTHON_CODE_PATHS = ("source/src/mind", "source/src", "instruments/eyes", "instruments/resource-graph",
                           "instruments/body/core", "instruments/body/layer", "instruments/body/hands",
                           "instruments/body/learning", "instruments")
# What the built Koan runs in the tools' Python: the tray body, and the scripts of the tools
# (graph passes, the capture worker, the body's commands), tests aside.
TOOLS_PYTHON_ENTRY_FILES = ("source/src/mind/body_tray.py",)
TOOLS_PYTHON_ENTRY_FOLDERS = TOOLS_PYTHON_CODE_PATHS[2:8]
# Reached by the walk but not run in the tools' Python: the browser plugin's driver (117 MB) is
# imported only when the core's shutdown closes the browser, which koan.exe does itself; tests.
TOOLS_PYTHON_EXCLUDED = ("playwright", "pytest", "_pytest")
TOOLS_PYTHON_BASE_FILES = ("python.exe", "pythonw.exe", "python3*.dll", "vcruntime*.dll", "LICENSE.txt")
TOOLS_PYTHON_BASE_DIRS = ("DLLs", "Lib", "tcl")
# Top-level folders of the base Lib that stay out: other packages come from the probe's list, the
# rest are the test suite, the IDE and the bundled pip.
TOOLS_PYTHON_LIB_SKIPPED = ("site-packages", "test", "idlelib", "turtledemo", "ensurepip")
# Tool policies of koan/_config the built Koan reads from build/_config, laid again by every build
# (ARCH-3437 С4, Q-165 а): the names of recording_format.runtime_config.SPECS.
BUILD_TOOL_POLICIES = ("continuous-recording", "capture-policy", "game-patterns", "graph-lifetime",
                       "attention-budget",
                       "raw-retention", "events", "attention", "confidence", "body", "frame-views", "moment", "uia-mirror", "uia-subscriptions", "frame-uia-pair", "account-chat-overlap", "container-continuity", "similarity", "activity", "calibration", "memory", "eyes-accuracy")
# Base plugins the core does not import by name but whose dependencies the exe must carry.
BASE_PLUGIN_BUNDLE_SEEDS = ("relay_connect_rg7",)


def _module_imports(path: Path, *, in_base_package: bool = False) -> tuple[set[str], set[str]]:
    """Top-level names a file imports, and the base_plugins modules it names, by AST.

    `in_base_package`: the file is a top-level module of base_plugins, so `from . import x`
    and `from .x import y` name base plugin modules.
    """
    import ast

    names: set[str] = set()
    base: set[str] = set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        return names, base

    def note(module: str) -> None:
        parts = module.split(".")
        if parts[0] == "base_plugins":
            if len(parts) > 1:
                base.add(parts[1])
        else:
            names.add(parts[0])

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                note(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if in_base_package and node.level == 1:
                    if node.module:
                        base.add(node.module.split(".")[0])
                    else:
                        base.update(alias.name for alias in node.names)
                continue
            if not node.module:
                continue
            if node.module == "base_plugins":
                base.update(alias.name for alias in node.names)
            else:
                note(node.module)
        elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "import_module"
              and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            note(node.args[0].value)
    return names, base


def _base_plugin_dependency_imports(source_root: Path) -> list[str]:
    """Hidden imports that keep the dependencies of base plugins the core uses inside the exe.

    Until ARCH-3437 С2 PyInstaller analysed the base plugins the core imports by name and bundled
    what they import. Now the `base_plugins` package is excluded from the exe, so their imports are
    found here by AST: the closure over base plugins from what the core imports, then every outside
    module that resolves in the build environment or is a module of the core.
    """
    mind = source_root / "src" / "mind"
    base = source_root.parent / "instruments" / "base_plugins"

    def files_of(module: str) -> list[Path]:
        if (base / f"{module}.py").is_file():
            return [base / f"{module}.py"]
        package = base / module
        if (package / "__init__.py").is_file():
            return sorted(p for p in package.rglob("*.py") if "__pycache__" not in p.parts)
        return []

    queue: set[str] = set(BASE_PLUGIN_BUNDLE_SEEDS)
    for path in mind.rglob("*.py"):
        if "__pycache__" not in path.parts:
            queue |= _module_imports(path)[1]
    seen: set[str] = set()
    outside: set[str] = set()
    while queue:
        module = queue.pop()
        if module in seen:
            continue
        seen.add(module)
        for path in files_of(module):
            names, more = _module_imports(path, in_base_package=path.parent == base)
            outside |= names
            queue |= more - seen

    def resolvable(name: str) -> bool:
        if (mind / f"{name}.py").is_file() or (mind / name / "__init__.py").is_file():
            return True
        try:
            return importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            return False

    return sorted(name for name in outside
                  if name != "__future__" and name not in BUNDLE_EXCLUDED_PACKAGES and resolvable(name))


# ARCH-3437 С3: the body namespace the core opens in its own process (body_namespace_runtime).
# Its code comes from build/instruments as source, so what it imports must be inside the exe.
BODY_NAMESPACE_FOLDERS = ("body/core", "body/layer", "eyes")
BODY_NAMESPACE_ENTRIES = ("__init__", "default_composition", "space", "consumer", "journal_reader",
                          "surface_store", "client", "contract")


def _body_namespace_dependency_imports(source_root: Path) -> list[str]:
    """Hidden imports for the body namespace: the closure over its three trusted folders.

    The closure starts at the modules `_body_package` loads and follows relative imports, sibling
    names and `import_module(".x")` through the folders. Every outside module it reaches that
    resolves in the build environment or is a core module is kept. A shared package
    (`SHARED_SOURCE_PACKAGES`, `recording_format`) is not: it lies as files in build/source/src
    (Q-163 а), but what its modules import is kept, since the core and the namespace load it in the
    process of Koan. Programs the eyes run in their own Python are not reached.
    """
    import ast

    instruments = source_root.parent / "instruments"
    folders = [instruments / folder for folder in BODY_NAMESPACE_FOLDERS]
    src = source_root / "src"
    mind = src / "mind"

    def leaf_file(leaf: str) -> Path | None:
        for folder in folders:
            if (folder / f"{leaf}.py").is_file():
                return folder / f"{leaf}.py"
            if (folder / leaf / "__init__.py").is_file():
                return folder / leaf / "__init__.py"
        return None

    queue = list(BODY_NAMESPACE_ENTRIES)
    seen: set[str] = set()
    outside: set[str] = set()
    while queue:
        leaf = queue.pop()
        if leaf in seen:
            continue
        seen.add(leaf)
        path = leaf_file(leaf)
        if path is None:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            named: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.level:
                if node.module:
                    queue.append(node.module.split(".")[0])
                else:
                    queue.extend(alias.name for alias in node.names)
                continue
            if isinstance(node, ast.ImportFrom) and node.module:
                named = [node.module]
            elif isinstance(node, ast.Import):
                named = [alias.name for alias in node.names]
            elif (isinstance(node, ast.Call)
                  and getattr(node.func, "attr", getattr(node.func, "id", "")) == "import_module"
                  and node.args and isinstance(node.args[0], ast.Constant)
                  and isinstance(node.args[0].value, str)):
                value = node.args[0].value
                if value.startswith("."):
                    queue.append(value.lstrip(".").split(".")[0])
                    continue
                named = [value]
            for module in named:
                top = module.split(".")[0]
                if leaf_file(top) is not None:  # a sibling named absolutely
                    queue.append(top)
                else:
                    outside.add(top)

    # The shared packages are files of the build, not of the exe; their own imports are not.
    for package in SHARED_SOURCE_PACKAGES:
        for path in sorted((src / package).rglob("*.py")):
            if "__pycache__" not in path.parts:
                outside |= _module_imports(path)[0]

    hidden: set[str] = set()
    for top in outside:
        if top == "__future__" or top in BUNDLE_EXCLUDED_PACKAGES or top in SHARED_SOURCE_PACKAGES:
            continue
        package = src / top
        if top != "mind" and (package / "__init__.py").is_file():
            hidden.add(top)
            hidden.update(f"{top}.{p.stem}" for p in package.glob("*.py") if p.stem != "__init__")
            continue
        if (mind / f"{top}.py").is_file() or (mind / top / "__init__.py").is_file():
            hidden.add(top)
            continue
        try:
            spec = importlib.util.find_spec(top)
        except (ImportError, ValueError):
            spec = None
        # A namespace package (no file) is a folder that happens to be on the path, such as
        # koan/scripts beside the working folder, not a module the namespace imports. A module
        # inside koan/instruments is tool code: the built Koan loads it from build/instruments.
        if spec is None or spec.origin in (None, "namespace"):
            continue
        try:
            Path(spec.origin).resolve().relative_to(instruments.resolve())
        except (ValueError, OSError):
            hidden.add(top)
    return sorted(hidden)


# ── ARCH-3437 С1, С13: tools of the build ────────────────────────────────────
# Each tool is its folder in koan/instruments, copied to build/instruments/<tool> as code only.
# `base_plugins` and `plugins` are the base plugin layer the built Koan loads (С2, Q-160 а). The
# base projects — eyes, body, resource-graph — are the folders with a manifest, `project.json`
# (С13, Р6): what goes in and what stays out is read from it, not from a list here.
BUILD_PLUGIN_TOOLS = ("base_plugins", "plugins")
# Folders that never reach the build from any tool, at any depth: other builds and their leftovers,
# session notes, caches. A project's own records and work folders are named by its manifest. The
# same set as project_manifest.SKIP_DIRS, by which the projects themselves are laid (С16).
BUILD_PROJECT_SKIP_DIRS = frozenset({"obj", "publish", "build", "bin", "_session", "__pycache__", ".pytest_cache"})
# The plugin layers have no manifest: the record and runtime folder names stay out of them too.
BUILD_TOOL_SKIP_DIRS = BUILD_PROJECT_SKIP_DIRS | {
    "captures", "processed", "artifacts", "continuous", "data", "Desktop", "apps", "rework"}
BUILD_TOOL_SKIP_FILES = ("*.pyc", "*.lock", "tmp*")
BUILD_INSTRUMENTS_REPORT = "BUILD_TOOLS.json"
# The base copy of each base project beside its active build (С15, Q-167 а): build/instruments/base/
# <project>. A build of the built Koan replaces the active one in place; a broken active build and
# "reset to base" bring this copy back. Same name as project_activation.BASE.
BUILD_PROJECT_BASE = "base"


def _project_manifest():
    """The core's manifest reader (`source/src/mind/project_manifest.py`), the one the built Koan uses."""
    module = sys.modules.get("koan_project_manifest")
    if module is None:
        path = Path(__file__).resolve().parent / "src" / "mind" / "project_manifest.py"
        spec = importlib.util.spec_from_file_location("koan_project_manifest", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


def _tool_ignore(tool_root: Path, kept: tuple[str, ...], skip_dirs=BUILD_TOOL_SKIP_DIRS):
    """copytree ignore for one tool: skip-listed folders and files, except the kept built output."""
    return _project_manifest().ignore(tool_root, kept, skip_dirs, BUILD_TOOL_SKIP_FILES)


def _sync_build_instruments(source_root: Path, build_root: Path) -> dict:
    """Wipe build/instruments and lay every tool from koan/instruments down again, code only.

    Tools the built Koan created there go with the wipe (ARCH-3437, property 4). The plugin layers
    are copied whole; each base project by its manifest (С13): its `exclude` stays out, its
    `build.output` is kept although `bin` is not, and its `check.files` must be there. The report
    names each tool's file count and size, each project's version and kind of build, the files a
    check did not find and the manifests that are broken.
    """
    tools_src = (source_root.parent / "instruments").resolve()
    tools_dst = (build_root / "instruments").resolve()
    if tools_dst == tools_src or tools_src in tools_dst.parents or tools_dst in tools_src.parents:
        raise ValueError(f"build/instruments must not be the project's tools: {tools_dst}")
    if tools_dst.exists():
        shutil.rmtree(tools_dst)
    tools_dst.mkdir(parents=True)
    report: dict = {"schema": "koan.build_tools.v1", "tools": {}, "projects": {}, "missing": [], "broken": []}

    def counted(tool: str) -> Path:
        dst = tools_dst / tool
        files = [path for path in dst.rglob("*") if path.is_file()]
        report["tools"][tool] = {"files": len(files), "bytes": sum(path.stat().st_size for path in files)}
        return dst

    for tool in BUILD_PLUGIN_TOOLS:
        if not (tools_src / tool).is_dir():
            report["missing"].append(tool + "/")
            continue
        shutil.copytree(str(tools_src / tool), str(tools_dst / tool), ignore=_tool_ignore(tools_src / tool, ()))
        counted(tool)
    manifests = _project_manifest()
    projects, broken = manifests.base_projects(tools_src)
    report["broken"] = [f"{name}: {reason}" for name, reason in broken]
    for name, manifest in projects:
        # The same laying the built Koan does when it rebuilds the project (С16).
        manifests.lay(tools_src / name, tools_dst / name, manifest)
        dst = counted(name)
        report["projects"][name] = {"version": manifest["version"], "build": manifest["build"]["kind"]}
        report["missing"] += [f"{name}/{item}" for item in manifests.missing_checks(dst, manifest)]
        # С15: the base copy, the same files as the active build the build has just laid.
        shutil.copytree(str(dst), str(tools_dst / BUILD_PROJECT_BASE / name))
    (tools_dst / BUILD_INSTRUMENTS_REPORT).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def _sync_build_project_sources(source_root: Path, build_root: Path) -> dict:
    """Lay each base project's source as a working copy in build/projects/<project> (ARCH-3437 С14, Р6).

    The built Koan changes and rebuilds its base projects from these copies (С16). A copy is the
    project's folder by its manifest, like its build in build/instruments, but without the built
    output: `exclude`, other builds and caches stay out. Every build lays the copies again, and
    edits made in them go, as build/instruments goes (property 4); the other projects in
    build/projects — the ones the built Koan made — are not touched. Returns each copy's file count.
    """
    tools_src = (source_root.parent / "instruments").resolve()
    dst_root = (build_root / "projects").resolve()
    if dst_root == tools_src or tools_src in dst_root.parents or dst_root in tools_src.parents:
        raise ValueError(f"build/projects must not be the project's tools: {dst_root}")
    report: dict = {}
    for name, manifest in _project_manifest().base_projects(tools_src)[0]:
        dst = dst_root / name
        if dst.exists():
            shutil.rmtree(dst)
        _project_manifest().lay(tools_src / name, dst, manifest, output=False)
        report[name] = sum(1 for path in dst.rglob("*") if path.is_file())
    return report


def _projects_shared_missing(build_root: Path) -> list[str]:
    """`<project>: <package>` for each shared package a laid project requires and build/source/src lacks.

    Read from the manifests laid in build/instruments, after build/source/src is laid (С13).
    """
    manifests = _project_manifest()
    projects, _ = manifests.base_projects(Path(build_root) / "instruments")
    shared = Path(build_root) / "source" / "src"
    return [f"{name}: {package}" for name, manifest in projects
            for package in manifests.missing_shared(shared, manifest)]


def _sync_build_shared_source(source_root: Path, build_root: Path) -> dict:
    """Wipe build/source and lay the shared core packages down again as files (Q-163 а).

    build/source/src/<package> mirrors koan/source/src/<package>: the built Koan puts
    build/source/src on its import path, and the body finds the packages under its code root
    (`build`) as it does under `koan` from the sources. Returns each package's file count.
    """
    src = (source_root / "src").resolve()
    dst_root = (build_root / "source").resolve()
    if dst_root == source_root.resolve() or source_root.resolve() in dst_root.parents:
        raise ValueError(f"build/source must not be the project's sources: {dst_root}")
    if dst_root.exists():
        shutil.rmtree(dst_root)
    report: dict = {}
    for package in SHARED_SOURCE_PACKAGES:
        if not (src / package / "__init__.py").is_file():
            continue
        dst = dst_root / "src" / package
        shutil.copytree(str(src / package), str(dst),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
        report[package] = sum(1 for path in dst.rglob("*") if path.is_file())
    mind = src / "mind"
    if mind.is_dir():
        target = dst_root / "src" / "mind"
        ignored = shutil.ignore_patterns(*SHARED_SOURCE_IGNORED)

        def ignore(folder, names):
            skipped = set(ignored(folder, names))
            if Path(folder).resolve() == mind.resolve():
                skipped |= set(SHARED_SOURCE_MIND_RUNTIME) & set(names)
            return skipped

        shutil.copytree(str(mind), str(target), ignore=ignore)
        report["mind"] = sum(1 for path in target.rglob("*") if path.is_file())
        for module in SHARED_SOURCE_MIND_MODULES:
            if (target / module / "__init__.py").is_file() or (target / f"{module}.py").is_file():
                report[f"mind/{module}"] = True
    return report


def _tools_python_candidate() -> str:
    """The interpreter to record: KOAN_TOOLS_PYTHON, else the one running the build (console, not pythonw)."""
    chosen = os.environ.get("KOAN_TOOLS_PYTHON") or sys.executable
    folder, name = os.path.split(chosen)
    return os.path.join(folder, "python.exe") if name.lower() == "pythonw.exe" else chosen


def _last_json_line(done) -> dict | None:
    try:
        answer = json.loads((done.stdout or "").strip().splitlines()[-1]) if done.returncode == 0 else None
    except (ValueError, IndexError):
        return None
    return answer if isinstance(answer, dict) else None


def _lay_tools_python(build_root: Path, python: str | None = None, *, run=subprocess.run) -> dict:
    """Lay the tools' Python into build/instruments/python: a copy of the build machine's Python.

    PYTHON (KOAN_TOOLS_PYTHON, else the build's own) is asked with `tools_python_probe.py` for its
    base install and the files of the distributions the tools import, walked over the code already
    laid in BUILD_ROOT; the base goes without the folders TOOLS_PYTHON_LIB_SKIPPED, the
    distributions go into Lib/site-packages, caches stay out. The folder is wiped first. Returns the
    laid python.exe, or None with the reason.
    """
    python = python or _tools_python_candidate()
    root = Path(build_root).resolve()
    target = root / "instruments" / TOOLS_PYTHON_DIR
    if target.exists():
        shutil.rmtree(target)
    probe = Path(__file__).resolve().parent / "tools_python_probe.py"
    plan = dict(paths=[str(root / path) for path in TOOLS_PYTHON_CODE_PATHS],
                entry_files=[str(root / path) for path in TOOLS_PYTHON_ENTRY_FILES],
                entry_folders=[str(root / path) for path in TOOLS_PYTHON_ENTRY_FOLDERS],
                seeds=list(TOOLS_PYTHON_PACKAGES), excluded=list(TOOLS_PYTHON_EXCLUDED))
    try:
        done = run([python, "-I", "-B", str(probe)], input=json.dumps(plan),
                   capture_output=True, text=True, timeout=300)
        answer = _last_json_line(done)
    except (OSError, subprocess.SubprocessError):
        answer = None
    if answer is None:
        return dict(python=None, reason="python_not_runnable")
    base = Path(answer.get("base") or "")
    if not (base / "python.exe").is_file() or not (base / "Lib" / "os.py").is_file():
        return dict(python=None, reason="base_install_not_found")
    target.mkdir(parents=True)
    for pattern in TOOLS_PYTHON_BASE_FILES:
        for path in base.glob(pattern):
            if path.is_file():
                shutil.copy2(str(path), str(target / path.name))
    caches = shutil.ignore_patterns("__pycache__", "*.pyc")
    lib = (base / "Lib").resolve()

    def ignore(folder, names):
        skipped = set(caches(folder, names))
        if Path(folder).resolve() == lib:
            skipped |= set(TOOLS_PYTHON_LIB_SKIPPED) & set(names)
        return skipped

    for folder in TOOLS_PYTHON_BASE_DIRS:
        if (base / folder).is_dir():
            shutil.copytree(str(base / folder), str(target / folder), ignore=ignore)
    site = target / "Lib" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    for source, inside in answer.get("files") or ():
        parts = Path(inside).parts
        if not parts or ".." in parts or Path(inside).is_absolute():
            continue
        destination = site.joinpath(*parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, str(destination))
    laid = [path for path in target.rglob("*") if path.is_file()]
    return dict(python=str(target / "python.exe"), version=answer.get("version"),
                imports=list(answer.get("imports") or []),
                distributions=list(answer.get("distributions") or []),
                missing=list(answer.get("missing") or []), unlisted=list(answer.get("unlisted") or []),
                files=len(laid), bytes=sum(path.stat().st_size for path in laid), reason=None)


def _record_tools_python(koan_dir: Path, python: str | None = None, *, run=subprocess.run) -> dict:
    """Write tools-python.json beside koan.exe: the Python the built Koan runs its .py tools with.

    The interpreter is asked, isolated from the user's site and PYTHONPATH, for its version and for
    the packages the tools import; a Python that does not run is not recorded and an old record is
    removed, so the built Koan refuses by name instead of starting a broken one. Missing packages
    are reported, the path is still recorded. A Python inside the build (the laid
    build/instruments/python, second stage) is recorded relative to the build's root, so the build
    keeps working when its folder moves; one outside it — by its full path.
    """
    python = python or _tools_python_candidate()
    record = Path(koan_dir) / TOOLS_PYTHON_FILE
    probe = ("import importlib.util, json, sys; print(json.dumps(dict(version=sys.version.split()[0], "
             f"missing=[m for m in {list(TOOLS_PYTHON_PACKAGES)!r} if importlib.util.find_spec(m) is None])))")
    try:
        # -B: asking the laid Python writes no bytecode beside its code in build/instruments/python.
        answer = _last_json_line(run([python, "-I", "-B", "-c", probe], capture_output=True, text=True, timeout=60))
    except (OSError, subprocess.SubprocessError):
        answer = None
    if answer is None or not Path(python).is_file():
        record.unlink(missing_ok=True)
        return dict(python=None, version=None, missing=[], reason="python_not_runnable")
    chosen = Path(python).resolve()
    build_root = Path(koan_dir).resolve().parents[1]
    try:
        shown = chosen.relative_to(build_root).as_posix()
    except ValueError:
        shown = str(chosen)
    value = dict(python=shown, version=answer.get("version"),
                 missing=list(answer.get("missing") or []))
    Path(koan_dir).mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dict(value, reason=None)


SOURCE_PROJECT_FILE = "source-project.json"


def _record_source_project(koan_dir: Path, project: Path) -> dict:
    """Write source-project.json beside koan.exe: the project this build was made from.

    The built Koan copies a created tool the human accepted into this project (ARCH-3437 С10,
    Q-169 б): plugins into <project>/instruments/plugins, entity managers into <project>/entities.
    """
    value = dict(schema="koan.source-project.v1", project=str(Path(project).resolve()))
    Path(koan_dir).mkdir(parents=True, exist_ok=True)
    (Path(koan_dir) / SOURCE_PROJECT_FILE).write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return value


def _sync_build_tool_config(source_root: Path, build_root: Path) -> dict:
    """Wipe build/_config and lay the tool policies of koan/_config down again (Q-165 а).

    The built Koan reads the policies of the eyes and the graph from build/_config, beside its
    tools; a hand edit there goes with the next build, an edit in koan/_config comes with it.
    Returns the policies laid and those missing in koan/_config.
    """
    config_src = (source_root.parent / "_config").resolve()
    config_dst = (build_root / "_config").resolve()
    if config_dst == config_src:
        raise ValueError(f"build/_config must not be the project's settings: {config_dst}")
    if config_dst.exists():
        shutil.rmtree(config_dst)
    config_dst.mkdir(parents=True)
    report: dict = {"laid": [], "missing": []}
    for name in BUILD_TOOL_POLICIES:
        policy = config_src / f"{name}.json"
        if policy.is_file():
            shutil.copy2(str(policy), str(config_dst / policy.name))
            report["laid"].append(name)
        else:
            report["missing"].append(name)
    return report


def _sync_build_plugins(source_root: Path, build_root: Path) -> dict:
    """Lay the base plugin layer down again in build/instruments, leaving the other tools alone.

    The light `--plugins-only` path: base_plugins/ and plugins/ are replaced from koan/instruments;
    eyes, body, resource-graph and what Koan created stay as they are.
    """
    tools_src = (source_root.parent / "instruments").resolve()
    tools_dst = (build_root / "instruments").resolve()
    if tools_dst == tools_src or tools_src in tools_dst.parents or tools_dst in tools_src.parents:
        raise ValueError(f"build/instruments must not be the project's tools: {tools_dst}")
    report: dict = {}
    for tool in BUILD_PLUGIN_TOOLS:
        src, dst = tools_src / tool, tools_dst / tool
        if dst.exists():
            shutil.rmtree(dst)
        if not src.is_dir():
            continue
        shutil.copytree(str(src), str(dst), ignore=_tool_ignore(src, ()))
        report[tool] = sum(1 for path in dst.rglob("*") if path.is_file())
    return report


BUILD_ENTITIES_SKIP = ("__pycache__", "*.pyc", ".pytest_cache")


def _sync_build_entities(source_root: Path, build_root: Path) -> dict:
    """Wipe build/entities and lay the base entity managers from koan/entities down again.

    Entity managers the built Koan created (build/entities/created) go with the wipe
    (ARCH-3437 С2, T-3440).
    """
    entities_src = (source_root.parent / "entities").resolve()
    entities_dst = (build_root / "entities").resolve()
    if (entities_dst == entities_src or entities_src in entities_dst.parents
            or entities_dst in entities_src.parents):
        raise ValueError(f"build/entities must not be the project's entities: {entities_dst}")
    if entities_dst.exists():
        shutil.rmtree(entities_dst)
    if entities_src.is_dir():
        shutil.copytree(str(entities_src), str(entities_dst),
                        ignore=shutil.ignore_patterns(*BUILD_ENTITIES_SKIP))
    else:
        entities_dst.mkdir(parents=True)
    files = [path for path in entities_dst.rglob("*") if path.is_file()]
    return {"files": len(files), "bytes": sum(path.stat().st_size for path in files)}


# What of build/data outlives a rebuild: settings and keys only (Q-154 а).
BUILD_DATA_KEPT = ("_config", "_credentials")


def _reset_build_data(build_root: Path) -> list[str]:
    """Empty build/data except the settings and the key store; return what was kept.

    Conversations, memory, entities and logs of the built Koan go (Q-154 а). A file that cannot
    be removed — a running koan.exe holds it — stops the build instead of leaving half of the data.
    """
    data_dir = build_root / "data"
    if not data_dir.is_dir():
        return []
    kept = []
    for entry in sorted(data_dir.iterdir()):
        if entry.name in BUILD_DATA_KEPT:
            kept.append(entry.name)
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    return kept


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


LEGACY_BUILD_DATA_DIAGNOSTIC = (
    "[!] Legacy build data detected. Normal build cannot migrate persistent data; "
    "use a separately qualified offline migration procedure."
)


def _check_persistent_data_boundary(build_root: Path) -> None:
    """Refuse implicit migration before build work or persistent data changes."""
    if os.path.lexists(str(build_root / "mind" / "data")):
        print(LEGACY_BUILD_DATA_DIAGNOSTIC)
        sys.exit(2)


def build(build_root: Path | None = None, *, sync_siblings: bool = True):
    source_root = Path(__file__).parent
    source_mind = source_root / "src" / "mind"
    build_root = build_root or source_root.parent / "build"
    _check_persistent_data_boundary(build_root)
    build_mind = build_root / "mind"
    
    # Пути к данным, которые нужно включить в сборку. Базовых плагинов и менеджеров
    # сущностей среди них нет: собранный Koan берёт их из build/instruments и
    # build/entities (ARCH-3437 С2, T-3440).
    data_dirs = _bundled_data_dirs(source_mind)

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
        "--hidden-import", "graph_lifecycle",
        "--hidden-import", "verification_priority",
        "--hidden-import", "surface_identity",
        "--hidden-import", "graph_policy",
        "--hidden-import", "resource_topology_writer",
        "--hidden-import", "host_resource_emitter",
        "--hidden-import", "intent_orchestrator",
    ]
    # Пакет base_plugins не входит в exe (ARCH-3437 С2): ядро импортирует его по имени
    # из build/instruments. Зависимости базовых плагинов, которые зовёт ядро, остаются в exe.
    for module_name in _base_plugin_dependency_imports(source_root):
        hidden.extend(["--hidden-import", module_name])
    # Namespace тела ядро грузит из build/instruments исходниками (ARCH-3437 С3): что он
    # импортирует внутри процесса Koan, должно быть в exe. Общие пакеты ядра (`recording_format`)
    # в exe не входят: сборка кладёт их файлами в build/source/src (Q-163 а).
    for module_name in _body_namespace_dependency_imports(source_root):
        hidden.extend(["--hidden-import", module_name])
    excludes = []
    for package_name in (*BUNDLE_EXCLUDED_PACKAGES, *SHARED_SOURCE_PACKAGES):
        excludes.extend(["--exclude-module", package_name])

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
        try:
            found = importlib.util.find_spec(module_name) is not None
        except ModuleNotFoundError:  # a dotted name whose package is not installed
            found = False
        if found:
            hidden.extend(["--hidden-import", module_name])
    
    # Пути поиска модулей
    paths = [
        "--paths", str(source_mind),
        "--paths", str(source_root.parent / "instruments"),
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
        *excludes,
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
            "desktop_popup.py", "single_instance.py",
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
            "graph_lifecycle.py",
            "verification_priority.py",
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
        if sync_siblings and feed_shared.exists():
            repo_root = Path(__file__).parent.parent.parent
            sibling_targets = [
                repo_root / "koan-satellite" / "app" / "src" / "main" / "assets",
                repo_root / "koan-relay" / "src" / "web",
            ]
            for target_dir in sibling_targets:
                if target_dir.exists():
                    shutil.copy2(str(feed_shared), str(target_dir / "feed_shared.js"))
                    print(f"    🔄 feed_shared.js → {target_dir.parent.parent.name}/")
            # Relay renders the shared stream with Primary's feed card code and CSS.
            # This keeps Relay visually aligned when the Primary feed UI changes.
            relay_web = repo_root / "koan-relay" / "src" / "web"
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
                print("    🔄 Primary feed renderer → koan-relay/")

            # Satellite packages app/web_ui/ as the Android WebView bundle. Keep the
            # feed renderer/CSS there byte-for-byte aligned with Primary as well.
            feed_widget = source_mind / "gui" / "feed_widget.html"
            satellite_web = repo_root / "koan-satellite" / "app" / "web_ui"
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
                print("    🔄 Primary feed renderer → koan-satellite/web_ui/")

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
            _phrase_target_dirs = [] if not sync_siblings else [
                _repo_root / "koan-satellite" / "app" / "src" / "main" / "assets",
                _repo_root / "koan-relay" / "src" / "web",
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
        
        # ── build/instruments — инструменты сборки, обнуляются каждый ребилд (ARCH-3437 С1) ──
        # Там же базовые плагины (base_plugins/, plugins/) и созданное Koan (created/), С2.
        tools_report = _sync_build_instruments(source_root, build_mind.parent)
        for tool, size in tools_report["tools"].items():
            project = tools_report["projects"].get(tool)
            label = f" (проект {project['version']}, {project['build']})" if project else ""
            print(f"    🧰 instruments/{tool}{label}: {size['files']} файлов, {size['bytes'] / 1048576:.1f} МБ")
        for missing in tools_report["missing"]:
            print(f"    ⚠️  Нет в инструментах сборки: {missing}")
        for broken in tools_report["broken"]:
            print(f"    ⚠️  Манифест проекта не по схеме, проект не собран: {broken}")
        # ── build/projects/<проект> — рабочие копии исходников базовых проектов (С14, Р6) ──
        for name, count in _sync_build_project_sources(source_root, build_mind.parent).items():
            print(f"    📝 projects/{name}: рабочая копия исходника, {count} файлов")
        # ── build/source/src — общие пакеты ядра файлами, не в exe (С3, Q-163 а) ──
        shared_report = _sync_build_shared_source(source_root, build_mind.parent)
        for package in SHARED_SOURCE_PACKAGES:
            if package in shared_report:
                print(f"    📦 source/src/{package}: {shared_report[package]} файлов")
            else:
                print(f"    ⚠️  Нет общего пакета ядра: source/src/{package}")
        if "mind" in shared_report:
            print(f"    📦 source/src/mind: {shared_report['mind']} файлов исходников ядра")
        for module in SHARED_SOURCE_MIND_MODULES:
            if f"mind/{module}" not in shared_report:
                print(f"    ⚠️  Нет модуля ядра для инструментов: source/src/mind/{module}")
        for missing in _projects_shared_missing(build_mind.parent):
            print(f"    ⚠️  Проекту нужен общий пакет ядра, его нет в сборке: {missing}")
        # ── Python инструментов — встроенный в build/instruments/python (С6, второй этап
        # Q-156 а: копия Python машины сборки) и записан рядом с koan.exe ──
        laid_python = _lay_tools_python(build_mind.parent)
        if laid_python["python"]:
            print(f"    🐍 instruments/{TOOLS_PYTHON_DIR}: Python {laid_python['version']}, "
                  f"{laid_python['files']} файлов, {laid_python['bytes'] / 1048576:.1f} МБ; "
                  f"пакеты: {', '.join(laid_python['distributions'])}")
            for name in laid_python["unlisted"]:
                print(f"    ⚠️  Пакет без списка файлов, во встроенный Python не положен: {name}")
        else:
            print(f"    ⚠️  Встроенный Python не положен: {laid_python['reason']}; "
                  "записывается Python машины сборки")
        python_report = _record_tools_python(koan_dir, laid_python["python"])
        if python_report["python"]:
            print(f"    🐍 Python инструментов: {python_report['python']} ({python_report['version']})")
        else:
            print(f"    ⚠️  Python инструментов не записан: {python_report['reason']}")
        for package in python_report["missing"]:
            print(f"    ⚠️  В Python инструментов нет пакета: {package}")
        # ── Проект, из которого собрана сборка: туда принимается переведённое (С10, Q-169 б) ──
        source_project = _record_source_project(koan_dir, source_root.parent)
        print(f"    📌 Проект сборки: {source_project['project']}")
        # ── build/_config — политики глаз и графа, заново каждой сборкой (С4, Q-165 а) ──
        config_report = _sync_build_tool_config(source_root, build_mind.parent)
        print(f"    ⚙️  _config: {len(config_report['laid'])} политик инструментов")
        for name in config_report["missing"]:
            print(f"    ⚠️  Нет политики инструментов: _config/{name}.json")

        # ── build/entities — базовые менеджеры сущностей, обнуляются каждый ребилд (С2) ──
        build_root = build_mind.parent
        entities_report = _sync_build_entities(source_root, build_root)
        print(f"    🧩 entities: {entities_report['files']} файлов, "
              f"{entities_report['bytes'] / 1048576:.1f} МБ")

        # ── data/ — данные собранного Koan рядом с mind/ ──
        # Ребилд переживают только настройки и ключи (Q-154 а): остальное обнуляется.
        data_dir = build_root / "data"
        kept_data = _reset_build_data(build_root)
        print(f"    🧹 data/ обнулена, оставлены: {', '.join(kept_data) or 'ничего'}")
        for subdir in ["_entities", "_memory", "_tasks", "_journal", "_context", "_config", "_logs", "_bridge", "_conversations", "_activity", "_vectors"]:
            (data_dir / subdir).mkdir(parents=True, exist_ok=True)

        # Прежний слой build/projects/_plugins собранный Koan больше не читает и сборка
        # в него не пишет (С2): созданные Koan плагины живут в build/instruments/created.
        plugins_dir = build_root / "instruments"

        # ── Core runtime and shared extension requirements ──
        _sync_core_requirements(source_root, build_root)
        print("    📦 Synced core requirements: source/requirements.txt → build/requirements.txt")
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
            synced_plugins = _sync_build_plugins(source_root, build_root)
            print(f"[✓] Base plugins synced into build/instruments: "
                  f"{', '.join(f'{tool} {count}' for tool, count in synced_plugins.items())} file(s)")

        if skip_build:
            print("[i] --no-build: lightweight sync mode selected; full build already skipped")
        else:
            print("[i] Lightweight sync mode: full PyInstaller build skipped")
    elif not skip_build:
        if "--no-sync-siblings" in args:
            build(build_root=build_root, sync_siblings=False)
        else:
            build(build_root=build_root)
    else:
        print("[i] --no-build: пропуск сборки Koan Mind")

    if deploy_satellites:
        print()
        print("=" * 60)
        print("  Deploying satellites via auto_publish_satellite.ps1")
        print("=" * 60)
        repo_root = Path(__file__).parent.parent.parent
        script = repo_root / "koan-satellite" / "scripts" / "auto_publish_satellite.ps1"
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
