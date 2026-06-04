"""YAML-recipe schema for Generic Web Adapter (M4.1).

A *recipe* describes how to interact with a web service that has no public API
using a sequence of browser automation steps.  Each recipe covers three flows:

    auth      — log in / establish a session
    fetch     — retrieve new events / items
    execute   — perform actions (post, send, mark-read, etc.)
    members   — retrieve users / participants for a channel

Step types
----------
    goto          : navigate to a URL
    fill          : fill an input with a value (supports {{placeholder}})
    click         : click a DOM element
    wait_for      : wait until a selector appears in the DOM
    extract_all   : collect a list of items matching a selector
    extract_text  : read text / attribute from a single element
    auth_check    : assert current URL matches a pattern (fail if not)
    screenshot    : capture a screenshot (debugging / vision LLM)
    eval          : evaluate arbitrary JavaScript, store result in context

Usage
-----
    from channels.generic_web.schema import load_recipe, validate_recipe

    recipe = load_recipe("recipes/my_site.yaml")
    # or
    ok, errors = validate_recipe(raw_dict)
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Tuple

# ─── Step types ───────────────────────────────────────────────────────────────

VALID_STEP_TYPES = frozenset(
    {
        "goto",
        "fill",
        "click",
        "wait_for",
        "extract_all",
        "extract_text",
        "auth_check",
        "screenshot",
        "eval",
    }
)

# Which fields are **required** per step type (beyond "type" itself)
_REQUIRED_STEP_FIELDS: Dict[str, List[str]] = {
    "goto":         ["url"],
    "fill":         ["selector", "value"],
    "click":        ["selector"],
    "wait_for":     ["selector"],
    "extract_all":  ["selector"],
    "extract_text": ["selector"],
    "auth_check":   ["url_pattern"],
    "screenshot":   [],
    "eval":         ["script"],
}


@dataclass
class RecipeStep:
    """Single automation step inside a recipe flow.

    Attributes
    ----------
    type          : step type (see VALID_STEP_TYPES)
    selector      : CSS selector for fill / click / wait_for / extract_*
    url           : target URL for goto
    value         : value to fill; supports ``{{placeholder}}`` templates
    url_pattern   : regex pattern for auth_check
    attr          : attribute to extract ("text" → innerText, "href" → href…)
    timeout_ms    : max wait time in ms (wait_for / extract steps)
    max_items     : cap on number of items returned by extract_all
    script        : JavaScript expression to evaluate (eval step)
    output_key    : key under which the step result is stored in flow context
    items         : sub-field spec for extract_all — ``{key: {selector, attr}}``
    """

    type: str
    selector: str = ""
    url: str = ""
    value: str = ""
    url_pattern: str = ""
    attr: str = "text"
    timeout_ms: int = 5000
    max_items: int = 50
    script: str = ""
    output_key: str = ""
    items: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v or k == "type"}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RecipeStep":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class Recipe:
    """A complete automation recipe for one web channel.

    Attributes
    ----------
    id             : unique machine-readable identifier (e.g. "habr_feed")
    title          : human-readable name (e.g. "Habr — News Feed")
    channel_type   : logical type shown to Koan (e.g. "habr", "vk", "rss_web")
    base_url       : root URL of the service
    auth_flow      : steps to authenticate; may be empty if no login needed
    fetch_flow     : steps to retrieve new items (required)
    execute_flow   : steps to perform outgoing actions (optional)
    list_channels_flow : steps to enumerate sub-channels (optional)
    members_flow : steps to enumerate users / participants (optional)
    version        : recipe schema version (currently "1")
    description    : free-form description / notes
    icon           : emoji or short icon string shown in UI
    """

    id: str
    title: str
    channel_type: str
    base_url: str
    auth_flow: List[RecipeStep] = field(default_factory=list)
    fetch_flow: List[RecipeStep] = field(default_factory=list)
    execute_flow: List[RecipeStep] = field(default_factory=list)
    list_channels_flow: List[RecipeStep] = field(default_factory=list)
    members_flow: List[RecipeStep] = field(default_factory=list)
    version: str = "1"
    description: str = ""
    icon: str = "🌐"

    # ── serialisation ──────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        def _steps(lst: List[RecipeStep]) -> List[Dict[str, Any]]:
            return [s.to_dict() for s in lst]

        return {
            "id":                  self.id,
            "title":               self.title,
            "channel_type":        self.channel_type,
            "base_url":            self.base_url,
            "version":             self.version,
            "description":         self.description,
            "icon":                self.icon,
            "auth_flow":           _steps(self.auth_flow),
            "fetch_flow":          _steps(self.fetch_flow),
            "execute_flow":        _steps(self.execute_flow),
            "list_channels_flow":  _steps(self.list_channels_flow),
            "members_flow":        _steps(self.members_flow),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Recipe":
        def _steps(raw: Any) -> List[RecipeStep]:
            if not isinstance(raw, list):
                return []
            return [RecipeStep.from_dict(s) for s in raw if isinstance(s, dict)]

        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            channel_type=str(data.get("channel_type", "")),
            base_url=str(data.get("base_url", "")),
            auth_flow=_steps(data.get("auth_flow", [])),
            fetch_flow=_steps(data.get("fetch_flow", [])),
            execute_flow=_steps(data.get("execute_flow", [])),
            list_channels_flow=_steps(data.get("list_channels_flow", [])),
            members_flow=_steps(data.get("members_flow", [])),
            version=str(data.get("version", "1")),
            description=str(data.get("description", "")),
            icon=str(data.get("icon", "🌐")),
        )


# ─── Validation ───────────────────────────────────────────────────────────────

def validate_recipe(data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Validate raw recipe dict.

    Returns
    -------
    (True, [])          — valid
    (False, [errors…])  — invalid, with human-readable error list
    """
    errors: List[str] = []

    if not isinstance(data, dict):
        return False, ["Recipe must be a mapping (dict)"]

    # ── top-level required fields ──────────────────────────────────────────
    for req in ("id", "title", "channel_type", "base_url", "fetch_flow"):
        if not data.get(req):
            errors.append(f"Missing required field: {req!r}")

    # ── id format ─────────────────────────────────────────────────────────
    recipe_id = str(data.get("id") or "")
    if recipe_id and not re.match(r"^[a-z][a-z0-9_\-]*$", recipe_id):
        errors.append(
            f"id {recipe_id!r} must be lowercase alphanumeric + underscore/dash, "
            "starting with a letter"
        )

    # ── step flows ────────────────────────────────────────────────────────
    flow_keys = ("auth_flow", "fetch_flow", "execute_flow", "list_channels_flow", "members_flow")
    for flow_key in flow_keys:
        raw_steps = data.get(flow_key)
        if raw_steps is None:
            continue  # optional flows may be absent
        if not isinstance(raw_steps, list):
            errors.append(f"{flow_key}: must be a list of step dicts")
            continue
        for i, step in enumerate(raw_steps):
            step_errors = _validate_step(step, f"{flow_key}[{i}]")
            errors.extend(step_errors)

    ok = len(errors) == 0
    return ok, errors


def _validate_step(step: Any, path: str) -> List[str]:
    """Return error strings for a single step dict."""
    errs: List[str] = []
    if not isinstance(step, dict):
        return [f"{path}: step must be a dict, got {type(step).__name__}"]

    step_type = step.get("type")
    if not step_type:
        errs.append(f"{path}: missing 'type'")
        return errs

    if step_type not in VALID_STEP_TYPES:
        errs.append(
            f"{path}: unknown step type {step_type!r}. "
            f"Valid types: {', '.join(sorted(VALID_STEP_TYPES))}"
        )
        return errs

    for req_field in _REQUIRED_STEP_FIELDS.get(step_type, []):
        if not step.get(req_field):
            errs.append(f"{path} (type={step_type!r}): missing required field {req_field!r}")

    # timeout_ms must be positive int
    if "timeout_ms" in step:
        t = step["timeout_ms"]
        if not isinstance(t, int) or t <= 0:
            errs.append(f"{path}: timeout_ms must be a positive integer, got {t!r}")

    # max_items must be positive int
    if "max_items" in step:
        m = step["max_items"]
        if not isinstance(m, int) or m <= 0:
            errs.append(f"{path}: max_items must be a positive integer, got {m!r}")

    return errs


# ─── Loader ───────────────────────────────────────────────────────────────────

def load_recipe(path: str) -> Recipe:
    """Load and validate a recipe from a YAML file.

    Raises
    ------
    FileNotFoundError   — file does not exist
    ValueError          — YAML parse error or validation failure
    ImportError         — PyYAML not installed (pip install pyyaml)
    """
    fpath = Path(path)
    if not fpath.exists():
        raise FileNotFoundError(f"Recipe file not found: {path}")

    import yaml  # type: ignore

    with fpath.open("r", encoding="utf-8") as fh:
        try:
            data = yaml.safe_load(fh)
        except yaml.YAMLError as exc:
            raise ValueError(f"YAML parse error in {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"Recipe {path} must be a YAML mapping, got {type(data).__name__}")

    ok, errors = validate_recipe(data)
    if not ok:
        raise ValueError(f"Recipe {path} validation failed:\n" + "\n".join(f"  • {e}" for e in errors))

    return Recipe.from_dict(data)


def load_recipe_dict(data: Dict[str, Any]) -> Recipe:
    """Validate and construct a Recipe from an already-parsed dict.

    Raises ``ValueError`` if validation fails.
    """
    ok, errors = validate_recipe(data)
    if not ok:
        raise ValueError("Recipe validation failed:\n" + "\n".join(f"  • {e}" for e in errors))
    return Recipe.from_dict(data)


# ─── Bundled recipes ──────────────────────────────────────────────────────────

def bundled_recipes_dir() -> Path:
    """Directory containing YAML recipes shipped inside the ``mind/`` package."""
    return Path(__file__).resolve().parent / "recipes"


def list_bundled_recipes() -> List[Path]:
    """Return absolute paths of all ``*.yaml`` / ``*.yml`` files bundled with Koan.

    Non-recursive: only the top-level ``recipes/`` directory is scanned.
    """
    base = bundled_recipes_dir()
    if not base.exists() or not base.is_dir():
        return []
    paths: List[Path] = []
    for p in sorted(base.iterdir()):
        if p.is_file() and p.suffix.lower() in (".yaml", ".yml"):
            paths.append(p.resolve())
    return paths


def load_bundled_recipes() -> Dict[str, Recipe]:
    """Load and validate every bundled recipe.

    Returns
    -------
    dict[recipe_id → Recipe]  — successfully loaded recipes only;
    silently skips files that fail to import YAML or fail validation.
    """
    result: Dict[str, Recipe] = {}
    for path in list_bundled_recipes():
        try:
            recipe = load_recipe(str(path))
        except (FileNotFoundError, ValueError, ImportError):
            continue
        if recipe.id:
            result[recipe.id] = recipe
    return result
