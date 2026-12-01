"""Deterministic PM5 diagnostics bundle builder."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


DIAGNOSTICS_BUNDLE_SCHEMA = "diagnostics_bundle.pm5.v1"
DEFAULT_BUNDLE_NAME = "diagnostics_bundle.zip"
FIXED_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
MAX_LOG_FILES = 10
MAX_LOG_BYTES = 256 * 1024
TEXT_SUFFIXES = frozenset({".json", ".jsonl", ".log", ".md", ".sha256", ".txt", ".csv", ".yaml", ".yml"})
PII_PATTERN = re.compile(r"(\+\d{7,}|@[A-Za-z0-9_]{4,}|[\w.-]+@[\w.-]+)")


@dataclass(frozen=True, slots=True)
class BundleEntry:
    archive_name: str
    payload: bytes


class DiagnosticsBundlePrivacyError(RuntimeError):
    """Raised when a diagnostics bundle contains post-redaction PII hits."""


def build_diagnostics_bundle(
    data_root: str | Path,
    *,
    output_path: str | Path | None = None,
    repo_root: str | Path | None = None,
) -> dict:
    """Build a deterministic, redacted diagnostics zip.

    The builder is intentionally whitelist-only: it never walks raw entity,
    PII, credential, vector, database, or token stores.
    """
    root = Path(data_root)
    destination = Path(output_path) if output_path not in (None, "") else root / "_release" / DEFAULT_BUNDLE_NAME
    entries = _collect_entries(root, repo_root=Path(repo_root) if repo_root not in (None, "") else None)
    manifest = _bundle_manifest(root, destination, entries)
    entries = [BundleEntry("manifest.json", _json_bytes(manifest)), *entries]
    entries = sorted(entries, key=lambda item: item.archive_name)

    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = destination.with_suffix(destination.suffix + ".tmp")
    try:
        with zipfile.ZipFile(temp_path, "w") as zf:
            for entry in entries:
                info = zipfile.ZipInfo(entry.archive_name, date_time=FIXED_ZIP_TIMESTAMP)
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = 0o644 << 16
                zf.writestr(info, entry.payload)
        temp_path.replace(destination)
    finally:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass

    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    return {
        "success": True,
        "schema": DIAGNOSTICS_BUNDLE_SCHEMA,
        "path": str(destination),
        "sha256": digest,
        "size_bytes": destination.stat().st_size,
        "entries": [entry.archive_name for entry in entries],
    }


def redact_diagnostics_text(value: str) -> str:
    text = str(value or "")
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", text)
    text = re.sub(r"@[A-Za-z0-9_]{4,}", "@[handle]", text)
    text = re.sub(r"\+?\d[\d\s().-]{7,}\d", "[phone]", text)
    text = re.sub(
        r'(?i)("(?:[\w-]*api[_-]?key|api[_-]?hash|password|passwd|secret|token|access[_-]?token|refresh[_-]?token|jwt|authorization)"\s*:\s*")[^"]*(")',
        r"\1<redacted>\2",
        text,
    )
    text = re.sub(
        r"(?i)\b([\w-]*api[_-]?key|api[_-]?hash|password|passwd|secret|token|access[_-]?token|refresh[_-]?token|jwt|authorization)\b\s*[:=]\s*[^\s,;\]}]+",
        lambda match: f"{match.group(1)}=<redacted>",
        text,
    )
    text = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1<redacted>", text)
    return text


def assert_no_pii_matches(payload: str | bytes) -> list[str]:
    text = payload.decode("utf-8", errors="ignore") if isinstance(payload, bytes) else str(payload or "")
    return sorted(set(match.group(0) for match in PII_PATTERN.finditer(text)))


def scan_diagnostics_bundle(bundle_path: str | Path) -> dict:
    path = Path(bundle_path)
    findings: list[dict] = []
    with zipfile.ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            info = archive.getinfo(name)
            if info.is_dir():
                continue
            matches = assert_no_pii_matches(archive.read(name))
            if matches:
                findings.append({"entry": name, "matches": matches[:10], "match_count": len(matches)})
    return {
        "success": not findings,
        "schema": "diagnostics_bundle.pii_scan.v1",
        "path": str(path),
        "pattern": PII_PATTERN.pattern,
        "findings": findings,
        "match_count": sum(int(item.get("match_count") or 0) for item in findings),
    }


def assert_diagnostics_bundle_clean(bundle_path: str | Path) -> dict:
    scan = scan_diagnostics_bundle(bundle_path)
    if scan["findings"]:
        preview = "; ".join(
            f"{item['entry']}: {', '.join(item['matches'][:3])}"
            for item in scan["findings"][:5]
        )
        raise DiagnosticsBundlePrivacyError(
            f"diagnostics bundle PII regex found {scan['match_count']} match(es): {preview}"
        )
    return scan


def _collect_entries(data_root: Path, *, repo_root: Path | None) -> list[BundleEntry]:
    entries: list[BundleEntry] = []
    entries.extend(_config_manifest_entries(data_root))
    entries.extend(_release_entries(data_root))
    entries.extend(_log_entries(data_root))
    reality_map = _find_reality_map(repo_root)
    if reality_map is not None:
        entries.append(_text_file_entry(reality_map, "reality-map/reality-map.md"))
    return entries


def _config_manifest_entries(data_root: Path) -> list[BundleEntry]:
    entries: list[BundleEntry] = []
    config_root = data_root / "_config"
    for relative in (
        Path("defaults/contour_policy.json"),
        Path("defaults/conscious_tools.json"),
        Path("defaults/subconscious_tools.json"),
        Path("feature_flags.json"),
        Path("onboarding.json"),
        Path("ollama_config.json"),
    ):
        path = config_root / relative
        if path.is_file():
            entries.append(_text_file_entry(path, f"manifests/config/{relative.as_posix()}"))
    registry = data_root / "_registry.json"
    if registry.is_file():
        entries.append(_text_file_entry(registry, "manifests/data_registry.json"))
    health = data_root / "_connection_health.json"
    if health.is_file():
        entries.append(_text_file_entry(health, "manifests/connection_health.json"))
    return entries


def _release_entries(data_root: Path) -> list[BundleEntry]:
    release_root = data_root / "_release"
    if not release_root.is_dir():
        return []
    entries: list[BundleEntry] = []
    for path in sorted((item for item in release_root.rglob("*") if item.is_file()), key=lambda item: item.relative_to(release_root).as_posix()):
        if path.name in {DEFAULT_BUNDLE_NAME, DEFAULT_BUNDLE_NAME + ".tmp"} or path.suffix.lower() == ".zip":
            continue
        relative = path.relative_to(release_root).as_posix()
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        entries.append(_text_file_entry(path, f"release/{relative}"))
    return entries


def _log_entries(data_root: Path) -> list[BundleEntry]:
    logs_root = data_root / "_logs"
    if not logs_root.is_dir():
        return []
    log_paths = sorted(path for path in logs_root.glob("*.log") if path.is_file())[-MAX_LOG_FILES:]
    entries = []
    for path in log_paths:
        entries.append(BundleEntry(f"logs/{path.name}", _redacted_tail_bytes(path, max_bytes=MAX_LOG_BYTES)))
    return entries


def _find_reality_map(repo_root: Path | None) -> Path | None:
    roots = []
    if repo_root is not None:
        roots.extend([repo_root, repo_root.parent])
    cwd = Path.cwd()
    roots.extend([cwd, cwd.parent])
    try:
        here = Path(__file__).resolve()
        roots.extend([here.parents[index] for index in range(min(5, len(here.parents)))])
    except Exception:
        pass
    seen: set[Path] = set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        # Канон уехал в зонтик (Q-005): reality-map ищется на уровень выше репозитория.
        # Старые пути оставлены, чтобы архив собирался и на прежних раскладках.
        for relative in (Path("../docs/reality-map.md"), Path("compass/reality-map.md"),
                         Path("atlas/01-system/reality-map.md")):
            candidate = root / relative
            if candidate.is_file():
                return candidate
    return None


def _text_file_entry(path: Path, archive_name: str) -> BundleEntry:
    return BundleEntry(archive_name, _redacted_text_bytes(path.read_text(encoding="utf-8", errors="replace")))


def _redacted_tail_bytes(path: Path, *, max_bytes: int) -> bytes:
    raw = path.read_bytes()
    prefix = b""
    if len(raw) > max_bytes:
        raw = raw[-max_bytes:]
        prefix = f"[truncated to last {max_bytes} bytes]\n".encode("utf-8")
    text = raw.decode("utf-8", errors="replace")
    return prefix + _redacted_text_bytes(text)


def _redacted_text_bytes(text: str) -> bytes:
    return (redact_diagnostics_text(text).replace("\r\n", "\n") + ("" if text.endswith("\n") else "\n")).encode("utf-8")


def _bundle_manifest(data_root: Path, destination: Path, entries: Iterable[BundleEntry]) -> dict:
    entry_names = sorted(entry.archive_name for entry in entries)
    return {
        "schema": DIAGNOSTICS_BUNDLE_SCHEMA,
        "deterministic": True,
        "zip_timestamp": "%04d-%02d-%02dT%02d:%02d:%02dZ" % FIXED_ZIP_TIMESTAMP,
        "bundle_name": destination.name,
        "data_root_name": data_root.name,
        "entry_count_without_manifest": len(entry_names),
        "entries_without_manifest": entry_names,
        "included": ["redacted log tails", "safe manifests", "reality-map", "data/_release text artifacts"],
        "excluded": ["data/_pii", "raw entity store", "koan.db", "credentials", "relay tokens", "vectors", "screenshots"],
    }


def _json_bytes(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


__all__ = [
    "DEFAULT_BUNDLE_NAME",
    "DIAGNOSTICS_BUNDLE_SCHEMA",
    "DiagnosticsBundlePrivacyError",
    "PII_PATTERN",
    "assert_diagnostics_bundle_clean",
    "assert_no_pii_matches",
    "build_diagnostics_bundle",
    "redact_diagnostics_text",
    "scan_diagnostics_bundle",
]