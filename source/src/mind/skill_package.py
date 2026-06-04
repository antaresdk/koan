"""
Skill Package — Этап J: Skill Publishing infrastructure.

Packages Koan's learned skills as distributable, Git-backed packages.
A SkillPackage bundles a skill's manifest, execution sequence,
parameters, and dependencies into a portable format.

Architecture:
    SkillPackage = manifest + sequence + params + deps + README
    SkillPublisher: skill entity → build_package() → git push
    SkillInstaller: git clone → validate → register → install

Usage:
    from skill_package import SkillPackage, SkillPublisher

    publisher = SkillPublisher(entity_manager, skills_dir)
    if publisher.should_publish(skill_entry):
        pkg = publisher.build_package(skill_entry)
        pkg.save(path)
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence


# ════════════════════════════════════════════
#  SkillPackage
# ════════════════════════════════════════════

@dataclass(slots=True)
class SkillPackage:
    """A portable skill distribution package.

    Contains everything needed to install and execute a skill
    on another Koan instance.

    Attributes:
        name:           Skill name (snake_case, unique).
        version:        Semantic version (e.g. "1.0.0").
        title:          Human-readable title.
        description:    Brief description of what the skill does.
        author:         Author identifier (Koan instance ID or name).
        created_at:     Timestamp of package creation.
        tags:           Semantic tags for discovery.
        sequence:       Ordered list of execution steps.
        params:         Parameter definitions {name: {type, default, description}}.
        dependencies:   Required tools, plugins, entity types.
        min_success_rate: Minimum success rate for publishing (0.0-1.0).
        min_uses:       Minimum number of uses before publishing.
        uses:           Number of times skill has been used.
        success_rate:   Current success rate (0.0-1.0).
        source_skill_id: ID of the source skill entity.
        metadata:       Additional metadata.
    """
    name: str = ""
    version: str = "1.0.0"
    title: str = ""
    description: str = ""
    author: str = ""
    created_at: str = ""
    tags: list[str] = field(default_factory=list)

    # Execution
    sequence: list[dict] = field(default_factory=list)
    params: dict[str, dict] = field(default_factory=dict)

    # Dependencies
    dependencies: dict[str, list[str]] = field(default_factory=dict)
    # e.g. {"tools": ["read_file", "grep"], "plugins": ["web_search"],
    #        "entity_types": ["knowledge_base"]}

    # Publishing criteria
    min_success_rate: float = 0.7
    min_uses: int = 5
    uses: int = 0
    success_rate: float = 0.0
    source_skill_id: int = 0

    metadata: dict = field(default_factory=dict)

    # ── Serialization ──

    def to_manifest(self) -> dict:
        """Export as a manifest dict (for skill.json)."""
        return {
            "name": self.name,
            "version": self.version,
            "title": self.title,
            "description": self.description,
            "author": self.author,
            "created_at": self.created_at,
            "tags": self.tags,
            "params": self.params,
            "dependencies": self.dependencies,
            "min_success_rate": self.min_success_rate,
            "min_uses": self.min_uses,
            "uses": self.uses,
            "success_rate": self.success_rate,
            "source_skill_id": self.source_skill_id,
            "metadata": self.metadata,
        }

    def to_json(self) -> str:
        """Serialize the full package to JSON."""
        data = self.to_manifest()
        data["sequence"] = self.sequence
        return json.dumps(data, ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "SkillPackage":
        """Deserialize from JSON string."""
        data = json.loads(text)
        return cls(
            name=data.get("name", ""),
            version=data.get("version", "1.0.0"),
            title=data.get("title", ""),
            description=data.get("description", ""),
            author=data.get("author", ""),
            created_at=data.get("created_at", ""),
            tags=data.get("tags", []),
            sequence=data.get("sequence", []),
            params=data.get("params", {}),
            dependencies=data.get("dependencies", {}),
            min_success_rate=data.get("min_success_rate", 0.7),
            min_uses=data.get("min_uses", 5),
            uses=data.get("uses", 0),
            success_rate=data.get("success_rate", 0.0),
            source_skill_id=data.get("source_skill_id", 0),
            metadata=data.get("metadata", {}),
        )

    @classmethod
    def from_manifest(cls, manifest: dict) -> "SkillPackage":
        """Create from a manifest dict (no sequence)."""
        return cls.from_json(json.dumps(manifest))

    # ── Validation ──

    def validate(self) -> list[str]:
        """Validate the package. Returns list of error strings."""
        errors: list[str] = []

        if not self.name:
            errors.append("name is required")
        elif not self.name.replace("_", "").isalnum():
            errors.append("name must be alphanumeric with underscores")

        if not self.title:
            errors.append("title is required")

        if not self.version:
            errors.append("version is required")
        else:
            parts = self.version.split(".")
            if len(parts) != 3 or not all(p.isdigit() for p in parts):
                errors.append("version must be semantic (X.Y.Z)")

        if not self.sequence:
            errors.append("sequence must have at least one step")

        return errors

    def is_valid(self) -> bool:
        """Check if the package is valid."""
        return len(self.validate()) == 0

    # ── README generation ──

    def generate_readme(self) -> str:
        """Generate a README.md for the skill package."""
        lines = [
            f"# {self.title or self.name}",
            "",
            self.description or "No description provided.",
            "",
        ]

        if self.tags:
            lines.append(f"**Tags:** {', '.join(self.tags)}")
            lines.append("")

        if self.params:
            lines.append("## Parameters")
            lines.append("")
            for name, info in self.params.items():
                ptype = info.get("type", "string")
                default = info.get("default", "")
                desc = info.get("description", "")
                lines.append(f"- **{name}** ({ptype}): {desc}")
                if default:
                    lines.append(f"  Default: `{default}`")
            lines.append("")

        if self.dependencies:
            lines.append("## Dependencies")
            lines.append("")
            for dep_type, dep_list in self.dependencies.items():
                lines.append(f"- **{dep_type}:** {', '.join(dep_list)}")
            lines.append("")

        if self.sequence:
            lines.append(f"## Steps ({len(self.sequence)} total)")
            lines.append("")
            for i, step in enumerate(self.sequence, 1):
                action = step.get("action", step.get("tool", "unknown"))
                desc = step.get("description", "")
                lines.append(f"{i}. `{action}` — {desc}" if desc else f"{i}. `{action}`")
            lines.append("")

        lines.append("---")
        lines.append(f"*Version {self.version} | Author: {self.author or 'unknown'}*")

        return "\n".join(lines)

    # ── File operations ──

    def save(self, directory: str | Path) -> Path:
        """Save the package to a directory.

        Creates:
            {directory}/skill.json — manifest + sequence
            {directory}/README.md  — generated documentation

        Returns:
            Path to the directory.
        """
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)

        (path / "skill.json").write_text(self.to_json(), encoding="utf-8")
        (path / "README.md").write_text(self.generate_readme(), encoding="utf-8")

        return path

    @classmethod
    def load(cls, directory: str | Path) -> "SkillPackage":
        """Load a package from a directory."""
        path = Path(directory)
        skill_file = path / "skill.json"
        if not skill_file.exists():
            raise FileNotFoundError(f"skill.json not found in {path}")
        return cls.from_json(skill_file.read_text(encoding="utf-8"))


# ════════════════════════════════════════════
#  Compatibility checker
# ════════════════════════════════════════════

def check_compatibility(
    package: SkillPackage,
    available_tools: Sequence[str] = (),
    available_plugins: Sequence[str] = (),
    available_types: Sequence[str] = (),
) -> dict[str, Any]:
    """Check if a skill package is compatible with the current environment.

    Args:
        package:            The skill package to check.
        available_tools:    Currently available tool names.
        available_plugins:  Currently available plugin names.
        available_types:    Currently available entity type IDs.

    Returns:
        Dict with:
            compatible: bool
            missing_tools: list[str]
            missing_plugins: list[str]
            missing_types: list[str]
    """
    deps = package.dependencies

    missing_tools = [
        t for t in deps.get("tools", [])
        if t not in available_tools
    ]
    missing_plugins = [
        p for p in deps.get("plugins", [])
        if p not in available_plugins
    ]
    missing_types = [
        t for t in deps.get("entity_types", [])
        if t not in available_types
    ]

    return {
        "compatible": not (missing_tools or missing_plugins or missing_types),
        "missing_tools": missing_tools,
        "missing_plugins": missing_plugins,
        "missing_types": missing_types,
    }


# ════════════════════════════════════════════
#  SkillPublisher
# ════════════════════════════════════════════

# Default thresholds for auto-publishing
DEFAULT_MIN_SUCCESS_RATE = 0.7
DEFAULT_MIN_USES = 5


def _normalize_name(title: str) -> str:
    """Convert a skill title to a valid package name."""
    import re
    name = title.lower().strip()
    name = re.sub(r'[^a-z0-9_\s]', '', name)
    name = re.sub(r'\s+', '_', name)
    name = name.strip('_')
    return name or "unnamed_skill"


class SkillPublisher:
    """Builds publishable SkillPackage from skill entities.

    Evaluates whether a skill meets publishing criteria
    (success rate, usage count) and builds a portable package.

    Args:
        entity_manager:  EntityManager for reading skill data.
        author:          Author identifier for published packages.
    """

    __slots__ = ("_em", "_author")

    def __init__(self, entity_manager, *, author: str = "koan"):
        self._em = entity_manager
        self._author = author

    def should_publish(
        self,
        skill: dict,
        *,
        min_success_rate: float = DEFAULT_MIN_SUCCESS_RATE,
        min_uses: int = DEFAULT_MIN_USES,
    ) -> bool:
        """Check if a skill entity meets publishing criteria.

        Args:
            skill:              Skill entry dict from EntityManager.
            min_success_rate:   Minimum success rate (0.0-1.0).
            min_uses:           Minimum number of uses.

        Returns:
            True if the skill should be published.
        """
        data = skill.get("data", {}) or {}

        uses = data.get("uses", data.get("use_count", 0))
        if not isinstance(uses, (int, float)) or uses < min_uses:
            return False

        success_rate = data.get("success_rate", 0.0)
        if not isinstance(success_rate, (int, float)) or success_rate < min_success_rate:
            return False

        # Must have a sequence
        sequence = data.get("sequence", data.get("steps", []))
        if not sequence:
            return False

        return True

    def build_package(self, skill: dict) -> SkillPackage:
        """Build a SkillPackage from a skill entity.

        Extracts all relevant data from the skill entry
        and assembles a complete, portable package.

        Args:
            skill: Skill entry dict from EntityManager.

        Returns:
            A populated SkillPackage ready for save/publish.
        """
        data = skill.get("data", {}) or {}
        title = skill.get("title", "")

        # Extract sequence
        sequence = data.get("sequence", data.get("steps", []))
        if isinstance(sequence, str):
            # Try to parse JSON string
            try:
                sequence = json.loads(sequence)
            except (json.JSONDecodeError, TypeError):
                sequence = [{"action": "execute", "description": sequence}]

        # Extract parameters
        params = data.get("params", data.get("parameters", {}))

        # Extract dependencies
        deps: dict[str, list[str]] = {}
        tools = data.get("tools_used", data.get("tools", []))
        if isinstance(tools, str):
            tools = [t.strip() for t in tools.split(",") if t.strip()]
        if tools:
            deps["tools"] = tools

        plugins = data.get("plugins_used", data.get("plugins", []))
        if isinstance(plugins, str):
            plugins = [p.strip() for p in plugins.split(",") if p.strip()]
        if plugins:
            deps["plugins"] = plugins

        entity_types = data.get("entity_types", [])
        if entity_types:
            deps["entity_types"] = entity_types

        # Extract tags
        tags = data.get("tags", data.get("_tags", []))
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]

        return SkillPackage(
            name=_normalize_name(title),
            version="1.0.0",
            title=title,
            description=skill.get("description", ""),
            author=self._author,
            created_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            tags=tags,
            sequence=sequence if isinstance(sequence, list) else [],
            params=params if isinstance(params, dict) else {},
            dependencies=deps,
            uses=data.get("uses", data.get("use_count", 0)),
            success_rate=data.get("success_rate", 0.0),
            source_skill_id=skill.get("id", 0),
        )

    def find_publishable(
        self,
        *,
        limit: int = 10,
        min_success_rate: float = DEFAULT_MIN_SUCCESS_RATE,
        min_uses: int = DEFAULT_MIN_USES,
    ) -> list[dict]:
        """Find skill entities ready for publishing.

        Returns:
            List of skill entry dicts meeting publishing criteria.
        """
        result = self._em.list_entries("skills", limit=100, fields=["*"])
        if not result or not result.get("success"):
            return []

        publishable = []
        for item in result.get("items", []):
            if self.should_publish(
                item,
                min_success_rate=min_success_rate,
                min_uses=min_uses,
            ):
                publishable.append(item)
                if len(publishable) >= limit:
                    break

        return publishable
