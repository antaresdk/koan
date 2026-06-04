"""Phase 1.3 + Phase 6 — verifier.

Phase 1 давал только дешёвые проверки по файлу. Phase 6 расширяет слой до
трёх уровней:

- cheap verify: hash/window/DOM delta;
- semantic verify: ожидаемый текст/URL действительно появился;
- effect verify: side effect дошёл до диска или видимой поверхности.

Модуль остаётся pure/read-only: он ничего не исполняет, только оценивает
результат уже выполненного шага.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable

from . import ActionSpec, SurfaceState, VerificationResult

VisualCompareFn = Callable[[SurfaceState, SurfaceState], float]

EDITOR_SURFACE_KINDS: frozenset[str] = frozenset({"editor", "file"})
BROWSER_SURFACE_KIND = "browser"


def _merge_evidence(*chunks: dict[str, object]) -> dict[str, object]:
    merged: dict[str, object] = {}
    for chunk in chunks:
        merged.update(chunk)
    return merged


def _surface_text(surface: SurfaceState | None) -> str:
    if surface is None:
        return ""
    extra = surface.extra or {}
    parts: list[str] = []
    if surface.title:
        parts.append(surface.title)
    page_text = extra.get("page_text")
    if isinstance(page_text, str) and page_text:
        parts.append(page_text)
    selection_state = extra.get("selection_state")
    if isinstance(selection_state, dict):
        selection_text = selection_state.get("text")
        if isinstance(selection_text, str) and selection_text:
            parts.append(selection_text)
    return "\n".join(parts)


def _surface_url(surface: SurfaceState | None) -> str:
    if surface is None:
        return ""
    extra = surface.extra or {}
    url = extra.get("url")
    return url if isinstance(url, str) else ""


def _title_matches(surface_after: SurfaceState | None, expected_title: str) -> bool:
    if not expected_title or surface_after is None or not surface_after.title:
        return True
    return expected_title.lower() in surface_after.title.lower()


def hash_file(path: str | Path) -> str:
    """SHA-256 содержимого файла. Пустая строка если файл не существует."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return ""
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_file_hash_changed(path: str | Path, hash_before: str) -> VerificationResult:
    """Успех, если хэш файла изменился относительно `hash_before`."""
    hash_after = hash_file(path)
    changed = bool(hash_after) and hash_after != hash_before
    return VerificationResult(
        success=changed,
        reason="file_hash_changed" if changed else "file_hash_unchanged",
        evidence={"path": str(path), "hash_before": hash_before, "hash_after": hash_after},
    )


def verify_file_contains(path: str | Path, needle: str) -> VerificationResult:
    """Успех, если файл содержит подстроку `needle`."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return VerificationResult(
            success=False,
            reason="file_missing",
            evidence={"path": str(path)},
        )
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return VerificationResult(
            success=False,
            reason=f"read_error:{type(exc).__name__}",
            evidence={"path": str(path)},
        )
    found = needle in text
    return VerificationResult(
        success=found,
        reason="needle_found" if found else "needle_missing",
        evidence={"path": str(path), "needle_len": len(needle)},
    )


def verify_browser_dom_delta(
    surface_before: SurfaceState | None,
    surface_after: SurfaceState | None,
    *,
    expected_url: str = "",
    expected_text: str = "",
) -> VerificationResult:
    """Проверить browser-step по DOM/window delta и семантическим ожиданиям."""
    evidence = {
        "verifier": "browser_dom",
        "kind_before": surface_before.kind if surface_before else "",
        "kind_after": surface_after.kind if surface_after else "",
        "fingerprint_before": surface_before.fingerprint if surface_before else "",
        "fingerprint_after": surface_after.fingerprint if surface_after else "",
        "url_before": _surface_url(surface_before),
        "url_after": _surface_url(surface_after),
        "title_before": surface_before.title if surface_before else "",
        "title_after": surface_after.title if surface_after else "",
    }
    if surface_after is None:
        return VerificationResult(
            success=False,
            reason="surface_after_missing",
            evidence=evidence,
        )

    if surface_before is None:
        fingerprint_changed = bool(surface_after.fingerprint)
        url_changed = bool(evidence["url_after"])
        title_changed = bool(surface_after.title)
    else:
        fingerprint_changed = bool(
            surface_before.fingerprint
            and surface_after.fingerprint
            and surface_before.fingerprint != surface_after.fingerprint
        )
        url_changed = bool(
            (evidence["url_before"] or evidence["url_after"])
            and evidence["url_before"] != evidence["url_after"]
        )
        title_changed = bool(
            (surface_before.title or surface_after.title)
            and surface_before.title != surface_after.title
        )

    structured_available = bool(fingerprint_changed or url_changed or title_changed)
    evidence = _merge_evidence(
        evidence,
        {
            "fingerprint_changed": fingerprint_changed,
            "url_changed": url_changed,
            "title_changed": title_changed,
            "structured_available": structured_available,
        },
    )
    if not structured_available:
        return VerificationResult(
            success=False,
            reason="browser_dom_no_structured_evidence",
            surface_after=surface_after,
            evidence=evidence,
        )

    expected_url_match = True
    if expected_url:
        expected_url_match = evidence["url_after"] == expected_url
        evidence["expected_url"] = expected_url
        evidence["expected_url_match"] = expected_url_match

    expected_text_present = True
    if expected_text:
        expected_text_present = expected_text in _surface_text(surface_after)
        evidence["expected_text"] = expected_text
        evidence["expected_text_present"] = expected_text_present

    success = expected_url_match and expected_text_present
    return VerificationResult(
        success=success,
        reason="browser_dom_delta_verified" if success else "browser_semantic_mismatch",
        surface_after=surface_after,
        evidence=evidence,
    )


def verify_editor_file_diff(
    path: str | Path | None,
    hash_before: str,
    *,
    expected_text: str = "",
    surface_after: SurfaceState | None = None,
    expected_title: str = "",
) -> VerificationResult:
    """Проверить editor-step по diff на диске и semantic/UI evidence."""
    path_str = str(path) if path is not None else ""
    evidence = {
        "verifier": "editor_file_diff",
        "path": path_str,
        "hash_before": hash_before,
    }
    if not path_str or not hash_before:
        return VerificationResult(
            success=False,
            reason="editor_file_no_structured_evidence",
            surface_after=surface_after,
            evidence=evidence,
        )

    hash_result = verify_file_hash_changed(path_str, hash_before)
    evidence = _merge_evidence(evidence, hash_result.evidence)
    if not hash_result.success:
        return VerificationResult(
            success=False,
            reason="editor_file_unchanged",
            surface_after=surface_after,
            evidence=evidence,
        )

    if expected_text:
        contains_result = verify_file_contains(path_str, expected_text)
        evidence["expected_text"] = expected_text
        evidence["expected_text_present"] = contains_result.success
        if not contains_result.success:
            return VerificationResult(
                success=False,
                reason="editor_semantic_mismatch",
                surface_after=surface_after,
                evidence=evidence,
            )

    if surface_after is not None:
        expected_title_value = expected_title or Path(path_str).name
        evidence = _merge_evidence(
            evidence,
            {
                "surface_kind": surface_after.kind,
                "surface_title": surface_after.title,
                "expected_title": expected_title_value,
                "title_match": _title_matches(surface_after, expected_title_value),
            },
        )
        if surface_after.kind and surface_after.kind not in EDITOR_SURFACE_KINDS:
            return VerificationResult(
                success=False,
                reason="editor_surface_mismatch",
                surface_after=surface_after,
                evidence=evidence,
            )
        if not evidence["title_match"]:
            return VerificationResult(
                success=False,
                reason="editor_surface_mismatch",
                surface_after=surface_after,
                evidence=evidence,
            )

    return VerificationResult(
        success=True,
        reason="editor_file_diff_verified",
        surface_after=surface_after,
        evidence=evidence,
    )


def verify_visual_compare(
    surface_before: SurfaceState | None,
    surface_after: SurfaceState | None,
    *,
    visual_compare_fn: VisualCompareFn | None = None,
    min_change_score: float = 0.05,
) -> VerificationResult:
    """Fallback verify по visual delta.

    `visual_compare_fn` возвращает change-score: чем больше, тем сильнее
    изменилось изображение/поверхность.
    """
    evidence = {
        "verifier": "visual_compare",
        "fingerprint_before": surface_before.fingerprint if surface_before else "",
        "fingerprint_after": surface_after.fingerprint if surface_after else "",
        "min_change_score": min_change_score,
    }
    if surface_after is None:
        return VerificationResult(
            success=False,
            reason="surface_after_missing",
            evidence=evidence,
        )

    if (
        surface_before is not None
        and surface_before.fingerprint
        and surface_after.fingerprint
        and surface_before.fingerprint != surface_after.fingerprint
    ):
        return VerificationResult(
            success=True,
            reason="visual_fingerprint_delta",
            surface_after=surface_after,
            evidence=_merge_evidence(evidence, {"change_score": 1.0}),
        )

    if visual_compare_fn is None:
        return VerificationResult(
            success=False,
            reason="visual_compare_unavailable",
            surface_after=surface_after,
            evidence=evidence,
        )

    try:
        change_score = float(visual_compare_fn(surface_before or SurfaceState(), surface_after))
    except Exception as exc:
        return VerificationResult(
            success=False,
            reason=f"visual_compare_error:{type(exc).__name__}",
            surface_after=surface_after,
            evidence=_merge_evidence(evidence, {"error": str(exc)}),
        )

    changed = change_score >= min_change_score
    return VerificationResult(
        success=changed,
        reason="visual_compare_changed" if changed else "visual_compare_unchanged",
        surface_after=surface_after,
        evidence=_merge_evidence(evidence, {"change_score": change_score}),
    )


def verify_step(
    action: ActionSpec,
    surface_before: SurfaceState | None,
    surface_after: SurfaceState | None,
    *,
    path: str | Path | None = None,
    hash_before: str = "",
    expected_text: str = "",
    expected_url: str = "",
    visual_compare_fn: VisualCompareFn | None = None,
    min_change_score: float = 0.05,
) -> VerificationResult:
    """Унифицированная verifier policy для одного шага.

    Порядок:
    1. editor/file structured verify;
    2. browser DOM/window structured verify;
    3. visual compare fallback, только если structured evidence отсутствует.
    """
    target = action.target or {}
    payload = action.payload or {}
    path_value = path or target.get("file_path") or target.get("path")
    expected_text_value = expected_text or payload.get("expected_text") or payload.get("new_text") or ""
    expected_url_value = expected_url or target.get("url") or payload.get("url") or ""

    before_kind = surface_before.kind if surface_before else ""
    after_kind = surface_after.kind if surface_after else ""
    looks_like_editor = bool(
        path_value
        or action.capability in {"edit", "save"}
        or before_kind in EDITOR_SURFACE_KINDS
        or after_kind in EDITOR_SURFACE_KINDS
    )
    looks_like_browser = bool(
        target.get("kind") == BROWSER_SURFACE_KIND
        or before_kind == BROWSER_SURFACE_KIND
        or after_kind == BROWSER_SURFACE_KIND
        or expected_url_value
        or _surface_url(surface_before)
        or _surface_url(surface_after)
    )

    if looks_like_editor:
        editor_result = verify_editor_file_diff(
            path_value,
            hash_before,
            expected_text=expected_text_value,
            surface_after=surface_after,
        )
        if editor_result.reason != "editor_file_no_structured_evidence":
            return editor_result
        visual_result = verify_visual_compare(
            surface_before,
            surface_after,
            visual_compare_fn=visual_compare_fn,
            min_change_score=min_change_score,
        )
        return VerificationResult(
            success=visual_result.success,
            reason=visual_result.reason,
            surface_after=visual_result.surface_after,
            evidence=_merge_evidence(visual_result.evidence, {"fallback_from": "editor_file_diff"}),
        )

    if looks_like_browser:
        browser_result = verify_browser_dom_delta(
            surface_before,
            surface_after,
            expected_url=expected_url_value,
            expected_text=expected_text_value,
        )
        if browser_result.reason != "browser_dom_no_structured_evidence":
            return browser_result
        visual_result = verify_visual_compare(
            surface_before,
            surface_after,
            visual_compare_fn=visual_compare_fn,
            min_change_score=min_change_score,
        )
        return VerificationResult(
            success=visual_result.success,
            reason=visual_result.reason,
            surface_after=visual_result.surface_after,
            evidence=_merge_evidence(visual_result.evidence, {"fallback_from": "browser_dom"}),
        )

    return verify_visual_compare(
        surface_before,
        surface_after,
        visual_compare_fn=visual_compare_fn,
        min_change_score=min_change_score,
    )


__all__ = [
    "VisualCompareFn",
    "hash_file",
    "verify_file_hash_changed",
    "verify_file_contains",
    "verify_browser_dom_delta",
    "verify_editor_file_diff",
    "verify_visual_compare",
    "verify_step",
]
