"""Phase 1.5 — generic editing primitives (filesystem backend).

Минимальный набор для редактирования файлов через computer_control:
    focus_editor_surface  — no-op в filesystem-режиме (любой файл «в фокусе»);
    open_file_by_name     — найти/прочитать файл;
    find_text_anchor      — позиция подстроки в тексте;
    replace_selection     — заменить участок (anchor → new_text);
    save_document         — записать содержимое файла;
    verify_document_changed — обёртка над verifier.verify_file_hash_changed.

Все функции — pure I/O без зависимости от UI. Это намеренно: filesystem-route —
самый дешёвый и проверяемый. Editor-specific path (VS Code) реализуется
через тот же primitive, потому что VS Code пишет на disk сразу при сохранении.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import ActionSpec, SurfaceState, VerificationResult
from .verifier import hash_file, verify_file_hash_changed


def focus_editor_surface(target: dict[str, Any]) -> SurfaceState:
    """Phase 1: filesystem-route не требует фокуса. Возвращает снимок surface."""
    file_path = str(target.get("file_path", ""))
    p = Path(file_path) if file_path else None
    return SurfaceState(
        surface_id=str(p) if p else "",
        kind="file",
        title=p.name if p else "",
        fingerprint=hash_file(p) if p else "",
    )


def open_file_by_name(file_path: str | Path) -> str:
    """Прочитать содержимое файла. Бросает FileNotFoundError если нет."""
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    return p.read_text(encoding="utf-8")


def find_text_anchor(text: str, anchor: str) -> int:
    """Вернуть индекс первого вхождения `anchor` в `text` или -1."""
    if not anchor:
        return -1
    return text.find(anchor)


def replace_selection(text: str, anchor: str, new_text: str) -> tuple[str, bool]:
    """Заменить первое вхождение `anchor` на `new_text`.

    Возвращает (изменённый_текст, was_replaced).
    """
    idx = find_text_anchor(text, anchor)
    if idx < 0:
        return text, False
    return text[:idx] + new_text + text[idx + len(anchor):], True


def save_document(file_path: str | Path, content: str) -> None:
    """Атомарно записать содержимое в файл (через временный)."""
    p = Path(file_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(p)


def verify_document_changed(file_path: str | Path, hash_before: str) -> VerificationResult:
    return verify_file_hash_changed(file_path, hash_before)


def edit_file_by_anchor(action: ActionSpec) -> tuple[SurfaceState, VerificationResult]:
    """Полный цикл filesystem-edit одной операцией.

    action.target: {"file_path": "..."}
    action.payload: {"anchor": "...", "new_text": "..."}
    """
    target = action.target or {}
    payload = action.payload or {}
    file_path = str(target.get("file_path", ""))
    anchor = str(payload.get("anchor", ""))
    new_text = str(payload.get("new_text", ""))

    if not file_path:
        return SurfaceState(), VerificationResult(success=False, reason="missing_file_path")

    surface_before = focus_editor_surface(target)
    hash_before = surface_before.fingerprint

    try:
        text = open_file_by_name(file_path)
    except FileNotFoundError:
        return surface_before, VerificationResult(success=False, reason="file_not_found")

    new_content, replaced = replace_selection(text, anchor, new_text)
    if not replaced:
        return surface_before, VerificationResult(success=False, reason="anchor_not_found")

    save_document(file_path, new_content)
    return surface_before, verify_document_changed(file_path, hash_before)


__all__ = [
    "focus_editor_surface",
    "open_file_by_name",
    "find_text_anchor",
    "replace_selection",
    "save_document",
    "verify_document_changed",
    "edit_file_by_anchor",
]
