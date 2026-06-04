"""Phase 10 — Generic editor primitives.

Backend-agnostic слой для редактирования текста в произвольном editor surface
(VS Code, vim, текстовое поле в браузере, поле ввода satellite-приложения).

Модуль НЕ актуатор: он строит и проверяет план редактирования. Реальные
write-операции делегируются:
  - filesystem-route → существующим primitives.save_document/...;
  - editor-UI route → структурным backends (DOM/accessibility) через runtime.

Все функции pure/деterminированные. Внешнее состояние подаётся через DI
callables (focus owner probe, document text reader).

Контракт observe-only сохранён: модуль не зовёт actuator-функции, не
открывает браузер, не порождает дочерних процессов.

Phase 10 расширяет Phase 1.5 primitives (focus_editor_surface, save_document,
verify_document_changed) каретной/селекшен моделью:

  - CaretPosition / TextSelection / FocusOwnerResult — frozen slots.
  - move_caret_to_anchor(text, anchor) — найти offset.
  - select_current_block(text, offset, kind) — line/paragraph/code_block.
  - replace_selection_with_text(text, selection, new_text).
  - insert_text_at_caret(text, offset, new_text).
  - detect_focus_owner(expected, actual_fn) — проверить, что фокус у нужного
    surface, ДО любой write-операции.
  - plan_generic_edit(...) — оркестратор: anchor → select → replace → save +
    verify. Если фокус не совпал — отказывается планировать (no-op).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Optional

from . import SurfaceState, VerificationResult
from .primitives import (
    find_text_anchor,
    open_file_by_name,
    save_document,
    verify_document_changed,
)
from .verifier import hash_file

BLOCK_LINE = "line"
BLOCK_PARAGRAPH = "paragraph"
BLOCK_CODE_BLOCK = "code_block"
BLOCK_KINDS: frozenset[str] = frozenset({BLOCK_LINE, BLOCK_PARAGRAPH, BLOCK_CODE_BLOCK})

FOCUS_OK = "focus_owner_match"
FOCUS_MISMATCH = "focus_owner_mismatch"
FOCUS_UNKNOWN = "focus_owner_unknown"


@dataclass(frozen=True, slots=True)
class CaretPosition:
    offset: int
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class TextSelection:
    start: int
    end: int
    kind: str = ""

    @property
    def length(self) -> int:
        return max(0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class FocusOwnerResult:
    matches: bool
    reason: str
    expected_surface_id: str = ""
    actual_surface_id: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EditPlan:
    can_apply: bool
    reason: str
    selection: Optional[TextSelection] = None
    new_content: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)


def _line_column(text: str, offset: int) -> tuple[int, int]:
    if offset <= 0:
        return 0, 0
    head = text[:offset]
    line = head.count("\n")
    last_nl = head.rfind("\n")
    column = offset - (last_nl + 1) if last_nl >= 0 else offset
    return line, column


def move_caret_to_anchor(text: str, anchor: str) -> Optional[CaretPosition]:
    """Найти offset первого вхождения `anchor` и вернуть CaretPosition.

    Возвращает None если anchor пустой или не найден.
    """
    if not anchor:
        return None
    idx = find_text_anchor(text, anchor)
    if idx < 0:
        return None
    line, column = _line_column(text, idx)
    return CaretPosition(offset=idx, line=line, column=column)


def select_current_block(
    text: str,
    caret_offset: int,
    kind: str = BLOCK_LINE,
) -> Optional[TextSelection]:
    """Вернуть TextSelection блока, в котором стоит каретка.

    kind:
      - "line"      — текущая строка (без trailing \\n);
      - "paragraph" — последовательность непустых строк;
      - "code_block" — между ближайшими ```-маркерами или fenced ``` блоком.
    """
    if kind not in BLOCK_KINDS:
        return None
    if caret_offset < 0 or caret_offset > len(text):
        return None

    if kind == BLOCK_LINE:
        start = text.rfind("\n", 0, caret_offset) + 1
        end_nl = text.find("\n", caret_offset)
        end = end_nl if end_nl >= 0 else len(text)
        return TextSelection(start=start, end=end, kind=kind)

    if kind == BLOCK_PARAGRAPH:
        # Параграф — последовательность непустых строк, разделённых пустой строкой.
        # Идём назад, пока не наткнёмся на двойной перевод строки.
        start = caret_offset
        while start > 0:
            prev_nl = text.rfind("\n", 0, start - 1)
            if prev_nl < 0:
                start = 0
                break
            line_start = text.rfind("\n", 0, prev_nl) + 1
            if not text[line_start:prev_nl].strip():
                start = prev_nl + 1
                break
            start = line_start
        # Обрежем leading пустую строку
        while start < len(text) and text[start] == "\n":
            start += 1
        end = caret_offset
        while end < len(text):
            next_nl = text.find("\n", end)
            if next_nl < 0:
                end = len(text)
                break
            line_end_after = text.find("\n", next_nl + 1)
            line_end_after = line_end_after if line_end_after >= 0 else len(text)
            if not text[next_nl + 1:line_end_after].strip():
                end = next_nl
                break
            end = next_nl + 1
        if end > len(text):
            end = len(text)
        if start > end:
            start = end
        return TextSelection(start=start, end=end, kind=kind)

    # code_block — fenced ```...```
    fence = "```"
    head = text[:caret_offset]
    fence_open = head.rfind(fence)
    if fence_open < 0:
        return None
    # начало контента — следующая строка после открывающей fence
    line_break = text.find("\n", fence_open)
    if line_break < 0:
        return None
    content_start = line_break + 1
    fence_close = text.find(fence, content_start)
    if fence_close < 0:
        return None
    # обрежем trailing \n
    content_end = fence_close
    if content_end > 0 and text[content_end - 1] == "\n":
        content_end -= 1
    if content_start > content_end:
        content_start = content_end
    if not (content_start <= caret_offset <= fence_close):
        return None
    return TextSelection(start=content_start, end=content_end, kind=kind)


def replace_selection_with_text(
    text: str,
    selection: TextSelection,
    new_text: str,
) -> str:
    """Заменить участок [selection.start:selection.end] на new_text."""
    if selection.start < 0 or selection.end > len(text) or selection.start > selection.end:
        return text
    return text[:selection.start] + new_text + text[selection.end:]


def insert_text_at_caret(text: str, caret_offset: int, new_text: str) -> str:
    """Вставить new_text в позицию caret_offset."""
    if caret_offset < 0 or caret_offset > len(text):
        return text
    return text[:caret_offset] + new_text + text[caret_offset:]


def detect_focus_owner(
    expected: SurfaceState,
    actual_focus_fn: Optional[Callable[[], Optional[SurfaceState]]] = None,
) -> FocusOwnerResult:
    """Сопоставить ожидаемый surface с фактическим focus owner.

    actual_focus_fn — DI-проба, возвращает текущий SurfaceState focus owner,
    либо None если probe недоступен. Если probe бросает — трактуется как
    UNKNOWN (не падаем).

    Без probe возвращает FOCUS_UNKNOWN — это ВАЖНО: filesystem-backend не
    имеет понятия фокуса, и orchestrator должен явно решить, безопасно ли
    продолжать (для чистого filesystem-edit — да).
    """
    expected_id = expected.surface_id if expected else ""
    if actual_focus_fn is None:
        return FocusOwnerResult(
            matches=False,
            reason=FOCUS_UNKNOWN,
            expected_surface_id=expected_id,
            actual_surface_id="",
            evidence={"probe": "unavailable"},
        )
    try:
        actual = actual_focus_fn()
    except Exception as exc:  # noqa: BLE001 — probe failure → UNKNOWN
        return FocusOwnerResult(
            matches=False,
            reason=FOCUS_UNKNOWN,
            expected_surface_id=expected_id,
            actual_surface_id="",
            evidence={"probe_error": type(exc).__name__},
        )
    actual_id = actual.surface_id if actual else ""
    if not actual_id:
        return FocusOwnerResult(
            matches=False,
            reason=FOCUS_MISMATCH,
            expected_surface_id=expected_id,
            actual_surface_id="",
            evidence={"reason": "no_focus_owner"},
        )
    if actual_id == expected_id:
        return FocusOwnerResult(
            matches=True,
            reason=FOCUS_OK,
            expected_surface_id=expected_id,
            actual_surface_id=actual_id,
        )
    return FocusOwnerResult(
        matches=False,
        reason=FOCUS_MISMATCH,
        expected_surface_id=expected_id,
        actual_surface_id=actual_id,
        evidence={"expected": expected_id, "actual": actual_id},
    )


def plan_generic_edit(
    text: str,
    anchor: str,
    new_text: str,
    block_kind: str = BLOCK_LINE,
    expected_focus: Optional[SurfaceState] = None,
    actual_focus_fn: Optional[Callable[[], Optional[SurfaceState]]] = None,
    require_focus_match: bool = False,
) -> EditPlan:
    """Построить план generic-edit без выполнения write-операций.

    Алгоритм:
      1. Проверить focus owner (если require_focus_match=True).
      2. Найти anchor → caret.
      3. Выделить блок вокруг каретки.
      4. Сформировать new_content через replace_selection_with_text.

    Возвращает EditPlan(can_apply=True, ...) если все шаги ок.
    """
    # 1. Focus owner gate.
    if require_focus_match:
        if expected_focus is None:
            return EditPlan(can_apply=False, reason="no_expected_focus")
        focus = detect_focus_owner(expected_focus, actual_focus_fn)
        if not focus.matches:
            return EditPlan(
                can_apply=False,
                reason=focus.reason,
                evidence={
                    "expected_surface_id": focus.expected_surface_id,
                    "actual_surface_id": focus.actual_surface_id,
                    **focus.evidence,
                },
            )

    # 2. Anchor.
    caret = move_caret_to_anchor(text, anchor)
    if caret is None:
        return EditPlan(can_apply=False, reason="anchor_not_found")

    # 3. Block.
    selection = select_current_block(text, caret.offset, kind=block_kind)
    if selection is None:
        return EditPlan(can_apply=False, reason="block_not_found")

    # 4. Build new content.
    new_content = replace_selection_with_text(text, selection, new_text)
    if new_content == text:
        return EditPlan(
            can_apply=False,
            reason="no_change",
            selection=selection,
            new_content=new_content,
        )

    return EditPlan(
        can_apply=True,
        reason="ok",
        selection=selection,
        new_content=new_content,
        evidence={
            "anchor_offset": caret.offset,
            "block_kind": block_kind,
            "selection_length": selection.length,
        },
    )


def apply_generic_edit_to_file(
    file_path: str | Path,
    anchor: str,
    new_text: str,
    block_kind: str = BLOCK_LINE,
    expected_focus: Optional[SurfaceState] = None,
    actual_focus_fn: Optional[Callable[[], Optional[SurfaceState]]] = None,
    require_focus_match: bool = False,
) -> tuple[EditPlan, Optional[VerificationResult]]:
    """Полный цикл: read → plan → save → verify (filesystem backend).

    Возвращает (plan, verification). verification=None если plan.can_apply=False.
    """
    p = Path(file_path)
    try:
        text = open_file_by_name(p)
    except FileNotFoundError:
        return EditPlan(can_apply=False, reason="file_not_found"), None

    hash_before = hash_file(p)
    plan = plan_generic_edit(
        text=text,
        anchor=anchor,
        new_text=new_text,
        block_kind=block_kind,
        expected_focus=expected_focus,
        actual_focus_fn=actual_focus_fn,
        require_focus_match=require_focus_match,
    )
    if not plan.can_apply:
        return plan, None

    save_document(p, plan.new_content)
    verification = verify_document_changed(p, hash_before)
    plan = replace(
        plan,
        evidence={**plan.evidence, "hash_before": hash_before, "verified": verification.success},
    )
    return plan, verification


def edit_plan_to_record(plan: EditPlan) -> dict[str, Any]:
    """Сериализуемое представление EditPlan для журналов/телеметрии."""
    selection = plan.selection
    return {
        "can_apply": plan.can_apply,
        "reason": plan.reason,
        "selection": (
            None
            if selection is None
            else {"start": selection.start, "end": selection.end, "kind": selection.kind}
        ),
        "new_content_length": len(plan.new_content),
        "evidence": dict(plan.evidence),
    }


__all__ = [
    "BLOCK_LINE",
    "BLOCK_PARAGRAPH",
    "BLOCK_CODE_BLOCK",
    "BLOCK_KINDS",
    "FOCUS_OK",
    "FOCUS_MISMATCH",
    "FOCUS_UNKNOWN",
    "CaretPosition",
    "TextSelection",
    "FocusOwnerResult",
    "EditPlan",
    "move_caret_to_anchor",
    "select_current_block",
    "replace_selection_with_text",
    "insert_text_at_caret",
    "detect_focus_owner",
    "plan_generic_edit",
    "apply_generic_edit_to_file",
    "edit_plan_to_record",
]
