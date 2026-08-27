"""PRED-1 — learnable predictor (lazy frequency model).

Pure-functional, observe-only. Replaces the brittle rule-based contract
when enough history is available, while still falling back gracefully to
zero candidates when the model is cold.

Approach (deliberately *not* gradient boosting — keeps the dependency
surface zero):

* ``LearnableModel`` keeps Laplace-smoothed counts of how often each
  ``(feature_signature → predicted_action)`` pair was *useful* vs. observed.
* Training is lazy — caller streams ``TrainingExample`` records from history
  (one per past prediction with its observed verdict) and the model updates
  in O(1) per record.
* Prediction yields up to ``top_k`` actions per context, each with confidence
  ``= max_a useful_count / total_count`` after Laplace smoothing.
* Both training and prediction are deterministic and serialisable
  (``to_dict`` / ``from_dict``) so callers can persist the model in an entity.

Feature extraction is intentionally coarse so the model generalises from
sparse history:

    activity_kind | area_id | top_surface_token | top_topic_token

Empty-string slots are kept so that backoff happens automatically through
the smoothing prior.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from prediction.predictors import Candidate, PredictionContext


# ─── Defaults ────────────────────────────────────────────────────────────

DEFAULT_LAPLACE_ALPHA = 1.0
DEFAULT_MIN_CONFIDENCE = 0.25
DEFAULT_TOP_K = 2
DEFAULT_WINDOW_SEC = 300

VERDICT_USEFUL = "useful"
VERDICT_USEFUL_LATER = "useful_later"
POSITIVE_VERDICTS: frozenset[str] = frozenset({VERDICT_USEFUL, VERDICT_USEFUL_LATER})


# ─── Data ────────────────────────────────────────────────────────────────

@dataclass(frozen=True, slots=True)
class TrainingExample:
    """One historical (context, predicted_action, verdict) triple."""
    activity_kind: str
    area_id: str
    surfaces: tuple[str, ...]
    topics: tuple[str, ...]
    predicted_action: str
    verdict: str
    time_window_sec: int = DEFAULT_WINDOW_SEC


# ─── Helpers ─────────────────────────────────────────────────────────────

def _norm(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().lower()


def _top_token(values: Sequence[str] | tuple[str, ...]) -> str:
    """Pick a stable representative token from a list — alphabetical first."""
    cleaned = sorted({_norm(v) for v in (values or ()) if _norm(v)})
    return cleaned[0] if cleaned else ""


def _signature(activity_kind: str, area_id: str,
               surfaces: Sequence[str], topics: Sequence[str]) -> tuple[str, str, str, str]:
    return (
        _norm(activity_kind),
        _norm(area_id),
        _top_token(surfaces),
        _top_token(topics),
    )


# ─── Model ───────────────────────────────────────────────────────────────

class LearnableModel:
    """Lazy-trained frequency model for ``predicted_action`` given a context.

    Internal state:
        ``_counts[signature][action] = (useful, total)``
        ``_actions[action] = (useful, total)`` — global fallback prior.

    The model is mutable (training happens online) but never mutates inputs.
    """

    def __init__(self, *, alpha: float = DEFAULT_LAPLACE_ALPHA) -> None:
        self._alpha = float(alpha)
        self._counts: dict[tuple, dict[str, list[int]]] = {}
        self._actions: dict[str, list[int]] = {}
        self._sample_count = 0

    # ── observability ────────────────────────────────────────────────
    @property
    def sample_count(self) -> int:
        return self._sample_count

    @property
    def alpha(self) -> float:
        return self._alpha

    def signatures(self) -> tuple[tuple, ...]:
        return tuple(self._counts.keys())

    # ── training ─────────────────────────────────────────────────────
    def update(self, example: TrainingExample) -> None:
        action = _norm(example.predicted_action)
        if not action:
            return
        verdict = _norm(example.verdict)
        useful = 1 if verdict in POSITIVE_VERDICTS else 0
        sig = _signature(example.activity_kind, example.area_id,
                         example.surfaces, example.topics)
        per_sig = self._counts.setdefault(sig, {})
        bucket = per_sig.setdefault(action, [0, 0])
        bucket[0] += useful
        bucket[1] += 1
        global_bucket = self._actions.setdefault(action, [0, 0])
        global_bucket[0] += useful
        global_bucket[1] += 1
        self._sample_count += 1

    def fit(self, examples: Iterable[TrainingExample]) -> "LearnableModel":
        for ex in examples or ():
            if isinstance(ex, TrainingExample):
                self.update(ex)
        return self

    # ── prediction ───────────────────────────────────────────────────
    def predict(
        self,
        ctx: PredictionContext,
        *,
        top_k: int = DEFAULT_TOP_K,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        time_window_sec: int = DEFAULT_WINDOW_SEC,
    ) -> tuple[Candidate, ...]:
        sig = _signature(ctx.activity_kind, ctx.area_id,
                         ctx.activity_surfaces, ctx.activity_topics)
        per_sig = self._counts.get(sig) or {}
        scored: list[tuple[float, str, dict[str, Any]]] = []
        for action, (useful, total) in per_sig.items():
            conf = self._smoothed(useful, total)
            if conf < min_confidence:
                continue
            scored.append((conf, action, {
                "signature": list(sig),
                "useful": useful,
                "total": total,
                "source_scope": "signature",
            }))

        # Backoff: if the signature has no qualifying actions, fall back to
        # the global action prior so cold contexts can still produce a hint.
        if not scored:
            for action, (useful, total) in self._actions.items():
                conf = self._smoothed(useful, total)
                if conf < min_confidence:
                    continue
                scored.append((conf * 0.85, action, {
                    "signature": list(sig),
                    "useful": useful,
                    "total": total,
                    "source_scope": "global",
                }))

        scored.sort(key=lambda x: (-x[0], x[1]))
        out: list[Candidate] = []
        for conf, action, evidence in scored[: max(0, int(top_k))]:
            out.append(Candidate(
                predicted_action=action,
                confidence=round(min(1.0, conf), 4),
                time_window_sec=time_window_sec,
                source="learnable",
                rule_name="learnable_v1",
                evidence=evidence,
                area_id=ctx.area_id,
                activity_id=ctx.activity_id,
            ))
        return tuple(out)

    # ── helpers ──────────────────────────────────────────────────────
    def _smoothed(self, useful: int, total: int) -> float:
        return (useful + self._alpha) / (total + 2.0 * self._alpha)

    # ── serialisation ────────────────────────────────────────────────
    def to_dict(self) -> dict[str, Any]:
        return {
            "alpha": self._alpha,
            "sample_count": self._sample_count,
            "counts": {
                "|".join(sig): {a: list(c) for a, c in actions.items()}
                for sig, actions in self._counts.items()
            },
            "actions": {a: list(c) for a, c in self._actions.items()},
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LearnableModel":
        model = cls(alpha=float(payload.get("alpha") or DEFAULT_LAPLACE_ALPHA))
        for key, actions in (payload.get("counts") or {}).items():
            sig = tuple(key.split("|"))
            if len(sig) != 4:
                continue
            model._counts[sig] = {
                str(a): [int(c[0]), int(c[1])]
                for a, c in (actions or {}).items()
                if isinstance(c, (list, tuple)) and len(c) == 2
            }
        for action, c in (payload.get("actions") or {}).items():
            if isinstance(c, (list, tuple)) and len(c) == 2:
                model._actions[str(action)] = [int(c[0]), int(c[1])]
        model._sample_count = int(payload.get("sample_count") or 0)
        return model


# ─── Public predictor function ───────────────────────────────────────────

def learnable_predictor(
    ctx: PredictionContext,
    *,
    model: LearnableModel | None,
    top_k: int = DEFAULT_TOP_K,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    time_window_sec: int = DEFAULT_WINDOW_SEC,
) -> tuple[Candidate, ...]:
    """Wrap :meth:`LearnableModel.predict` so it slots into ``RULE_PREDICTORS``-shaped APIs."""
    if model is None or model.sample_count == 0:
        return ()
    return model.predict(
        ctx,
        top_k=top_k,
        min_confidence=min_confidence,
        time_window_sec=time_window_sec,
    )


__all__ = [
    "DEFAULT_LAPLACE_ALPHA",
    "DEFAULT_MIN_CONFIDENCE",
    "DEFAULT_TOP_K",
    "DEFAULT_WINDOW_SEC",
    "POSITIVE_VERDICTS",
    "TrainingExample",
    "LearnableModel",
    "learnable_predictor",
]
