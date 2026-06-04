"""Phase 11 — Learning layer.

In-memory store, который накапливает:
  - surface signatures — нормализованные подписи поверхностей;
  - route stats — success/failure counts по (signature, capability, route_name);
  - known blockers — кэш blocker → счётчик встречаемости + последний recovery action;
  - latency profiles — running average latency на (signature, route_name).

Pure data-layer: модуль ничего не исполняет. Подаётся в RouteSelector/
RoutePolicy как ranking hint поверх priority. Контракт observe-only.

Anti-foot-gun:
  - НЕ хранит сырые координаты (x,y), bbox, скриншоты — только signatures.
  - sign_surface() детерминирована: одинаковый SurfaceState → одна signature.
  - persist_route_outcome() отказывается принимать payload, в котором есть
    raw coordinate keys ("x","y","bbox","pixel_*","screenshot*").

Phase 13 потом возьмёт LearningStore и навесит сериализацию на disk.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from . import SurfaceState
from .routes import StructuredRoute

FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "x", "y", "bbox", "pixel_x", "pixel_y", "pixel_bbox",
    "screenshot", "screenshot_path", "screen_image", "raw_image",
    "click_x", "click_y", "abs_x", "abs_y",
})


@dataclass(frozen=True, slots=True)
class SurfaceSignature:
    """Каноничная подпись SurfaceState — детерминирована и кратка."""
    signature_id: str
    kind: str
    title_token: str
    extra_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RouteOutcome:
    success: int = 0
    failure: int = 0
    last_reason: str = ""
    latency_count: int = 0
    latency_total_ms: float = 0.0

    @property
    def attempts(self) -> int:
        return self.success + self.failure

    @property
    def success_rate(self) -> float:
        n = self.attempts
        return (self.success / n) if n else 0.0

    @property
    def avg_latency_ms(self) -> float:
        return (self.latency_total_ms / self.latency_count) if self.latency_count else 0.0


@dataclass(frozen=True, slots=True)
class BlockerMemory:
    blocker_id: str
    count: int = 0
    last_recovery_action: str = ""


@dataclass(frozen=True, slots=True)
class RouteRanking:
    route_name: str
    base_score: float
    success_rate: float
    avg_latency_ms: float
    attempts: int
    final_score: float


def _normalize_title(title: str) -> str:
    if not title:
        return ""
    head = title.strip().lower().split()
    return "_".join(head[:3])[:48]


def sign_surface(surface: SurfaceState) -> SurfaceSignature:
    """Детерминированная подпись поверхности.

    Берёт kind + первые 3 слова title + отсортированные ключи extra. НЕ берёт
    fingerprint (он чувствителен к контенту), НЕ берёт surface_id (он часто
    содержит сессионные данные).
    """
    kind = surface.kind or ""
    title_token = _normalize_title(surface.title or "")
    extra = surface.extra or {}
    extra_keys = tuple(sorted(k for k in extra.keys() if isinstance(k, str)))
    raw = f"{kind}|{title_token}|{','.join(extra_keys)}"
    sig_id = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return SurfaceSignature(
        signature_id=sig_id,
        kind=kind,
        title_token=title_token,
        extra_keys=extra_keys,
    )


def _check_no_raw_coordinates(payload: dict[str, Any]) -> Optional[str]:
    """Вернуть имя нарушающего ключа или None."""
    for key in payload:
        if not isinstance(key, str):
            continue
        lk = key.lower()
        if lk in FORBIDDEN_KEYS:
            return key
        for forbidden in FORBIDDEN_KEYS:
            if lk.startswith(forbidden):
                return key
    return None


@dataclass(slots=True)
class LearningStore:
    """In-memory learning state. Слот-датакласс, mutable."""
    _outcomes: dict[tuple[str, str, str], RouteOutcome] = field(default_factory=dict)
    _blockers: dict[str, BlockerMemory] = field(default_factory=dict)
    _signatures: dict[str, SurfaceSignature] = field(default_factory=dict)

    def remember_signature(self, signature: SurfaceSignature) -> None:
        self._signatures[signature.signature_id] = signature

    def get_signature(self, signature_id: str) -> Optional[SurfaceSignature]:
        return self._signatures.get(signature_id)

    def known_signatures(self) -> tuple[SurfaceSignature, ...]:
        return tuple(self._signatures.values())

    def persist_route_outcome(
        self,
        signature: SurfaceSignature,
        capability: str,
        route_name: str,
        success: bool,
        reason: str = "",
        latency_ms: Optional[float] = None,
        evidence: Optional[dict[str, Any]] = None,
    ) -> RouteOutcome:
        """Записать исход применения route."""
        if evidence:
            bad = _check_no_raw_coordinates(evidence)
            if bad is not None:
                raise ValueError(
                    f"learning layer refuses raw coordinate key {bad!r} in evidence"
                )
        self.remember_signature(signature)
        key = (signature.signature_id, capability, route_name)
        prev = self._outcomes.get(key, RouteOutcome())
        new_success = prev.success + (1 if success else 0)
        new_failure = prev.failure + (0 if success else 1)
        new_latency_count = prev.latency_count
        new_latency_total = prev.latency_total_ms
        if latency_ms is not None and latency_ms >= 0:
            new_latency_count += 1
            new_latency_total += float(latency_ms)
        outcome = RouteOutcome(
            success=new_success,
            failure=new_failure,
            last_reason=reason or prev.last_reason,
            latency_count=new_latency_count,
            latency_total_ms=new_latency_total,
        )
        self._outcomes[key] = outcome
        return outcome

    def get_route_outcome(
        self,
        signature: SurfaceSignature,
        capability: str,
        route_name: str,
    ) -> RouteOutcome:
        return self._outcomes.get(
            (signature.signature_id, capability, route_name),
            RouteOutcome(),
        )

    def remember_blocker(
        self,
        blocker_id: str,
        recovery_action: str = "",
    ) -> BlockerMemory:
        if not blocker_id:
            raise ValueError("blocker_id must be non-empty")
        prev = self._blockers.get(blocker_id, BlockerMemory(blocker_id=blocker_id))
        memory = BlockerMemory(
            blocker_id=blocker_id,
            count=prev.count + 1,
            last_recovery_action=recovery_action or prev.last_recovery_action,
        )
        self._blockers[blocker_id] = memory
        return memory

    def get_blocker(self, blocker_id: str) -> Optional[BlockerMemory]:
        return self._blockers.get(blocker_id)

    def known_blockers(self) -> tuple[BlockerMemory, ...]:
        return tuple(sorted(self._blockers.values(), key=lambda b: -b.count))

    def latency_profile(
        self,
        signature: SurfaceSignature,
        route_name: str,
        capability: str = "",
    ) -> float:
        """Avg latency_ms; 0.0 если нет данных. Если capability="" — усреднение по всем."""
        if capability:
            return self.get_route_outcome(signature, capability, route_name).avg_latency_ms
        total = 0.0
        count = 0
        for (sig_id, _cap, name), oc in self._outcomes.items():
            if sig_id == signature.signature_id and name == route_name and oc.latency_count:
                total += oc.latency_total_ms
                count += oc.latency_count
        return (total / count) if count else 0.0


def rank_routes_with_learning(
    routes: Iterable[StructuredRoute],
    signature: SurfaceSignature,
    capability: str,
    store: LearningStore,
    *,
    base_priority_weight: float = 1.0,
    success_rate_weight: float = 100.0,
    latency_penalty_weight: float = 0.05,
    min_attempts_for_trust: int = 1,
) -> tuple[RouteRanking, ...]:
    """Re-rank routes по learning-signal.

    Меньше final_score → лучше (как priority). Формула:
      final = (priority * w_priority)
            - (success_rate * w_success_rate, если attempts >= min_attempts_for_trust)
            + (avg_latency_ms * w_latency_penalty)

    Возвращает rankings отсортированные по final_score asc; route_name unique.
    """
    items: list[RouteRanking] = []
    for route in routes:
        outcome = store.get_route_outcome(signature, capability, route.name)
        sr = outcome.success_rate if outcome.attempts >= min_attempts_for_trust else 0.0
        latency = outcome.avg_latency_ms
        base = float(route.priority) * base_priority_weight
        final = base - (sr * success_rate_weight) + (latency * latency_penalty_weight)
        items.append(RouteRanking(
            route_name=route.name,
            base_score=base,
            success_rate=outcome.success_rate,
            avg_latency_ms=latency,
            attempts=outcome.attempts,
            final_score=final,
        ))
    items.sort(key=lambda r: r.final_score)
    return tuple(items)


def signature_to_record(signature: SurfaceSignature) -> dict[str, Any]:
    return {
        "signature_id": signature.signature_id,
        "kind": signature.kind,
        "title_token": signature.title_token,
        "extra_keys": list(signature.extra_keys),
    }


def outcome_to_record(outcome: RouteOutcome) -> dict[str, Any]:
    return {
        "success": outcome.success,
        "failure": outcome.failure,
        "attempts": outcome.attempts,
        "success_rate": round(outcome.success_rate, 4),
        "avg_latency_ms": round(outcome.avg_latency_ms, 4),
        "last_reason": outcome.last_reason,
    }


def blocker_summary(store: LearningStore, top: int = 5) -> list[dict[str, Any]]:
    return [
        {
            "blocker_id": b.blocker_id,
            "count": b.count,
            "last_recovery_action": b.last_recovery_action,
        }
        for b in store.known_blockers()[:max(0, top)]
    ]


__all__ = [
    "FORBIDDEN_KEYS",
    "SurfaceSignature",
    "RouteOutcome",
    "BlockerMemory",
    "RouteRanking",
    "LearningStore",
    "sign_surface",
    "rank_routes_with_learning",
    "signature_to_record",
    "outcome_to_record",
    "blocker_summary",
]
