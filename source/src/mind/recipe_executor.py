"""recipe_executor.py — RG-5: единый исполнитель recipes.

`execute_recipe(em, recipe_id, *, executor_resolver, runtime_args=None)` —
последовательно вызывает primitives через resolver, возвращает RecipeRunReport.

Resolver принимает `executor_ref` (dict из primitive payload) и возвращает
callable, которому передаются объединённые args (recipe_step.args + runtime_args).

Закрытые принципы:
  - Recipe не знает о satellite_explore/web_browser напрямую — только через resolver.
  - Если primitive не найден или resolver не смог вернуть callable — `step.status="missing"`,
    дальнейшее поведение зависит от `step.on_failure` (`abort` | `skip`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from primitive_library import bump_recipe_stats, get_primitive, get_recipe


# Тип resolver: (executor_ref, primitive_payload) → Callable[..., Any] | None
ExecutorResolver = Callable[[Dict[str, Any], Dict[str, Any]], Optional[Callable[..., Any]]]


@dataclass(frozen=True, slots=True)
class StepResult:
    step_index: int
    primitive_id: str
    status: str  # "ok" | "failed" | "skipped" | "missing"
    detail: str = ""
    output: Any = None


@dataclass(frozen=True, slots=True)
class RecipeRunReport:
    recipe_id: str
    success: bool
    steps: List[StepResult] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    reason: str = ""

    def successful_steps(self) -> int:
        return sum(1 for s in self.steps if s.status == "ok")


def execute_recipe(em: Any,
                   recipe_id: str,
                   *,
                   executor_resolver: ExecutorResolver,
                   runtime_args: Optional[Dict[str, Any]] = None,
                   record_stats: bool = True) -> RecipeRunReport:
    """Исполняет recipe пошагово."""
    started = datetime.now(timezone.utc).isoformat()
    runtime_args = dict(runtime_args or {})

    recipe = get_recipe(em, recipe_id)
    if recipe is None:
        return RecipeRunReport(
            recipe_id=recipe_id, success=False, steps=[],
            started_at=started,
            finished_at=datetime.now(timezone.utc).isoformat(),
            reason="recipe_not_found",
        )

    data = recipe.get("data") or {}
    steps_def = list(data.get("steps") or [])
    results: List[StepResult] = []
    overall_ok = True

    for idx, step in enumerate(steps_def):
        if not isinstance(step, dict):
            results.append(StepResult(
                step_index=idx, primitive_id="", status="failed",
                detail="step_not_dict",
            ))
            overall_ok = False
            break

        primitive_id = str(step.get("primitive_id") or "")
        on_failure = str(step.get("on_failure") or "abort").lower()
        optional = bool(step.get("optional") or False)
        step_args = dict(step.get("args") or {})

        primitive = get_primitive(em, primitive_id) if primitive_id else None
        if primitive is None:
            results.append(StepResult(
                step_index=idx, primitive_id=primitive_id, status="missing",
                detail="primitive_not_found",
            ))
            if optional or on_failure == "skip":
                continue
            overall_ok = False
            break

        prim_payload = primitive.get("data") or {}
        executor_ref = dict(prim_payload.get("executor_ref") or {})

        callable_fn: Optional[Callable[..., Any]]
        try:
            callable_fn = executor_resolver(executor_ref, prim_payload)
        except Exception as e:
            callable_fn = None
            resolve_err = str(e)
        else:
            resolve_err = ""

        if callable_fn is None:
            results.append(StepResult(
                step_index=idx, primitive_id=primitive_id, status="missing",
                detail=resolve_err or "resolver_returned_none",
            ))
            if optional or on_failure == "skip":
                continue
            overall_ok = False
            break

        # Merge args (runtime_args overrides step.args).
        merged_args = {**step_args, **runtime_args}
        try:
            output = callable_fn(**merged_args)
        except TypeError:
            # Fallback: positional dict.
            try:
                output = callable_fn(merged_args)
            except Exception as exc:
                results.append(StepResult(
                    step_index=idx, primitive_id=primitive_id, status="failed",
                    detail=f"call_error: {exc}",
                ))
                if optional or on_failure == "skip":
                    continue
                overall_ok = False
                break
        except Exception as exc:
            results.append(StepResult(
                step_index=idx, primitive_id=primitive_id, status="failed",
                detail=f"call_error: {exc}",
            ))
            if optional or on_failure == "skip":
                continue
            overall_ok = False
            break

        # Treat dict.success=False as failure.
        is_failed = isinstance(output, dict) and output.get("success") is False
        if is_failed:
            results.append(StepResult(
                step_index=idx, primitive_id=primitive_id, status="failed",
                detail=str(output.get("error") or "step_returned_failure"),
                output=output,
            ))
            if optional or on_failure == "skip":
                continue
            overall_ok = False
            break

        results.append(StepResult(
            step_index=idx, primitive_id=primitive_id, status="ok",
            output=output,
        ))

    finished = datetime.now(timezone.utc).isoformat()
    if record_stats:
        bump_recipe_stats(em, recipe_id, success=overall_ok)

    return RecipeRunReport(
        recipe_id=recipe_id, success=overall_ok, steps=results,
        started_at=started, finished_at=finished,
        reason="" if overall_ok else "step_failed_or_missing",
    )


__all__ = ["StepResult", "RecipeRunReport", "ExecutorResolver", "execute_recipe"]
