"""Phase 1.2 + 1.6 + 1.7 — оркестратор шага и recovery.

ControlRuntime.step(action) выполняет цикл:
    1) observe  — снимок surface (через primitives.focus_editor_surface)
    2) act      — выбрать backend (route_selector) и исполнить
    3) verify   — verifier
    4) recover  — refocus + retry до max_retries; иначе escalate
    5) telemetry — записать runtime_action и runtime_observation в signal_window

Сложная policy — позже. В Phase 1: 1 retry, всё иначе → escalation marker.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Callable, Optional

from . import ActionSpec, ControlSession, SurfaceState, VerificationResult
from .primitives import edit_file_by_anchor, focus_editor_surface
from .recovery import ATTENTION_REASONS
from .route_selector import select_route

# Phase 8 — telemetry kind для случая, когда нужен пользователь.
ATTENTION_REQUIRED_KIND = "attention_required"

# Сигнатура писателя сигналов (совместима с signal_window.write).
SignalWriter = Callable[..., Any]

# Сигнатура backend-handler: ActionSpec -> (SurfaceState_after, VerificationResult).
BackendHandler = Callable[[ActionSpec], tuple[SurfaceState, VerificationResult]]


def _filesystem_handler(action: ActionSpec) -> tuple[SurfaceState, VerificationResult]:
    """Phase 1: единственный реально подключённый backend."""
    return edit_file_by_anchor(action)


def _stub_handler(route_name: str) -> BackendHandler:
    def _stub(action: ActionSpec) -> tuple[SurfaceState, VerificationResult]:
        return SurfaceState(), VerificationResult(
            success=False,
            reason=f"route_not_connected:{route_name}",
        )
    return _stub


_DEFAULT_BACKENDS: dict[str, BackendHandler] = {
    "filesystem": _filesystem_handler,
    "browser_dom": _stub_handler("browser_dom"),
    "pointer_vision": _stub_handler("pointer_vision"),
}


class ControlRuntime:
    """Оркестратор observe→act→verify→recover.

    Параметры:
        signal_writer  — опц. callable(kind=, ts=, source_device_id=, payload=)
                         для телеметрии. None → телеметрия отключена.
        backends       — переопределение backend-handler'ов (для тестов).
        max_retries    — кол-во повторов при failed verification (default: 1).
        device_id      — source_device_id для signal_window.
    """

    def __init__(
        self,
        *,
        signal_writer: Optional[SignalWriter] = None,
        backends: Optional[dict[str, BackendHandler]] = None,
        max_retries: int = 1,
        device_id: str = "self",
        attention_classifier: Optional[Callable[[str], bool]] = None,
        allowed_capabilities: Optional[frozenset[str]] = None,
        on_attention_required: Optional[Callable[..., None]] = None,
    ):
        self._writer = signal_writer
        self._backends = dict(_DEFAULT_BACKENDS)
        if backends:
            self._backends.update(backends)
        self._max_retries = max(0, int(max_retries))
        self._device_id = device_id
        self._attention_classifier = attention_classifier or _default_attention_classifier
        # CC-B: capability whitelist. None → no restriction (backward
        # compat для 12 фазовых тестов и stub-handlers). frozenset →
        # action.capability вне whitelist немедленно фейлится с
        # ``capability_not_allowed:X``, handler не вызывается.
        self._allowed_capabilities: Optional[frozenset[str]] = (
            frozenset(allowed_capabilities) if allowed_capabilities is not None else None
        )
        # CC-D: callback для attention-эскалаций (feed-event
        # ``cc_attention``). Вызывается из _maybe_emit_attention
        # ДОПОЛНИТЕЛЬНО к телеметрии. None → фиду ничего
        # не пушим. Подпись:
        #   on_attention_required(*, capability, route, reason,
        #                          cause_signal_id, session_id, target,
        #                          evidence)
        self._on_attention_required = on_attention_required
        # CC-E: circuit breaker per capability. После
        # ``circuit_breaker_threshold`` эскалаций за
        # ``circuit_breaker_window_sec`` capability отключается
        # на ``circuit_breaker_cooldown_sec``. Step возвращает
        # ``circuit_open:<capability>`` БЕЗ вызова handler. Bridge
        # (CC-C) trapит этот reason и уходит на прямую дорогу.
        self._circuit_breaker_threshold = 3
        self._circuit_breaker_window_sec = 5 * 60
        self._circuit_breaker_cooldown_sec = 30 * 60
        # capability → list[float] (timestamps эскалаций в окне).
        self._escalations: dict[str, list[float]] = {}
        # capability → float (until_ts).
        self._disabled_until: dict[str, float] = {}
        # CC-F: лёгкие счётчики для readiness-агрегата. Считаются
        # только реальные обращения к backend-handler — circuit_open
        # и capability_denied не учитываются (они отражают защитный
        # шорт-цикл, а не операционное здоровье runtime).
        self._total_steps = 0
        self._success_steps = 0
        self._total_escalations = 0

    # ── public ────────────────────────────────────────────────────────────
    def step(
        self,
        action: ActionSpec,
        *,
        route_hint: str | None = None,
        session: ControlSession | None = None,
    ) -> VerificationResult:
        # CC-B: capability whitelist short-circuit. Срабатывает ДО
        # route_selector/handler — даже route не выбираем, чтобы
        # запрещённая capability никогда не доходила до backend.
        if (
            self._allowed_capabilities is not None
            and action.capability not in self._allowed_capabilities
        ):
            sess = session or self._new_session(backend="capability_denied")
            denied_signal_id = f"cc_act_{uuid.uuid4().hex[:12]}"
            self._emit("runtime_action", {
                "signal_id": denied_signal_id,
                "session_id": sess.session_id,
                "capability": action.capability,
                "route": "capability_denied",
                "target": dict(action.target),
            })
            result = VerificationResult(
                success=False,
                reason=f"capability_not_allowed:{action.capability}",
            )
            self._emit_observation(sess, action, "capability_denied", result,
                                   attempt=0, cause_signal_id=denied_signal_id)
            self._emit(ATTENTION_REQUIRED_KIND, {
                "session_id": sess.session_id,
                "capability": action.capability,
                "route": "capability_denied",
                "reason": result.reason,
                "cause_signal_id": denied_signal_id,
                "evidence": {},
            })
            return result

        # CC-E: circuit breaker short-circuit. Если capability в
        # cooldown — немедленно возвращаем ``circuit_open:<cap>``,
        # handler не вызывается. Bridge (CC-C) ловит этот reason и
        # уходит на прямую дорогу.
        now_ts = time.time()
        until = self._disabled_until.get(action.capability, 0.0)
        if until > now_ts:
            sess = session or self._new_session(backend="circuit_open")
            open_signal_id = f"cc_act_{uuid.uuid4().hex[:12]}"
            self._emit("runtime_action", {
                "signal_id": open_signal_id,
                "session_id": sess.session_id,
                "capability": action.capability,
                "route": "circuit_open",
                "target": dict(action.target),
            })
            result = VerificationResult(
                success=False,
                reason=f"circuit_open:{action.capability}",
                evidence={"cooldown_until": until},
            )
            self._emit_observation(sess, action, "circuit_open", result,
                                   attempt=0, cause_signal_id=open_signal_id)
            return result

        route = select_route(action, hint=route_hint)
        sess = session or self._new_session(backend=route)

        # Phase 8: каждый step имеет stable signal_id, чтобы observation/escalation/
        # attention_required могли указать на cause через cause_signal_id —
        # episode_compressor читает именно это поле.
        action_signal_id = f"cc_act_{uuid.uuid4().hex[:12]}"

        self._emit("runtime_action", {
            "signal_id": action_signal_id,
            "session_id": sess.session_id,
            "capability": action.capability,
            "route": route,
            "target": dict(action.target),
        })

        handler = self._backends.get(route)
        if handler is None:
            result = VerificationResult(
                success=False,
                reason=f"no_backend:{route}",
            )
            self._emit_observation(sess, action, route, result, attempt=0,
                                   cause_signal_id=action_signal_id)
            self._maybe_emit_attention(sess, action, route, result, action_signal_id)
            return result

        last: VerificationResult | None = None
        # CC-F: реальный handler-step учитывается один раз (даже если
        # внутри было несколько попыток recovery).
        self._total_steps += 1
        for attempt in range(self._max_retries + 1):
            try:
                _, result = handler(action)
            except Exception as exc:  # backend сломался — recover, не падать
                result = VerificationResult(
                    success=False,
                    reason=f"backend_error:{type(exc).__name__}",
                    evidence={"error": str(exc)},
                )

            self._emit_observation(sess, action, route, result, attempt=attempt,
                                   cause_signal_id=action_signal_id)
            last = result
            if result.success:
                self._success_steps += 1
                return result

            # recover: refocus (через focus_editor_surface) перед retry.
            if attempt < self._max_retries:
                focus_editor_surface(action.target or {})

        # Эскалация — не выполнять автоматически, пометить.
        self._emit("runtime_escalation", {
            "session_id": sess.session_id,
            "capability": action.capability,
            "route": route,
            "last_reason": last.reason if last else "unknown",
            "cause_signal_id": action_signal_id,
        })
        self._maybe_emit_attention(sess, action, route, last, action_signal_id)
        return last or VerificationResult(success=False, reason="exhausted")

    # ── helpers ───────────────────────────────────────────────────────────
    def _new_session(self, *, backend: str) -> ControlSession:
        return ControlSession(
            session_id=f"cc_{uuid.uuid4().hex[:12]}",
            started_ts=time.time(),
            backend=backend,
        )

    def _emit_observation(
        self,
        session: ControlSession,
        action: ActionSpec,
        route: str,
        result: VerificationResult,
        *,
        attempt: int,
        cause_signal_id: str = "",
    ) -> None:
        self._emit("runtime_observation", {
            "session_id": session.session_id,
            "capability": action.capability,
            "route": route,
            "attempt": attempt,
            "success": result.success,
            "reason": result.reason,
            "cause_signal_id": cause_signal_id,
        })

    def _maybe_emit_attention(
        self,
        session: ControlSession,
        action: ActionSpec,
        route: str,
        result: VerificationResult | None,
        cause_signal_id: str,
    ) -> None:
        """Phase 8: если последняя ошибка требует пользователя — поднять
        ``attention_required``. Цикл runtime сам не выполняет user-flow,
        episode_compressor / autonomy подберёт это событие."""
        if result is None or result.success:
            return
        reason = (result.reason or "").strip()
        if not self._attention_classifier(reason):
            return
        self._emit(ATTENTION_REQUIRED_KIND, {
            "session_id": session.session_id,
            "capability": action.capability,
            "route": route,
            "reason": reason,
            "cause_signal_id": cause_signal_id,
            "evidence": dict(result.evidence or {}),
        })
        # CC-E: учёт эскалации в окне circuit-breaker.
        self._record_escalation(action.capability)
        # CC-F: суммарный счётчик эскалаций для readiness-агрегата.
        self._total_escalations += 1
        # CC-D: дополнительный callback для feed-event в сознательном
        # контуре — отдельно от телеметрии, чтобы feed_manager
        # мог показать пользователю что Koan застрял. Ошибки
        # в callback не должны валить runtime.
        if self._on_attention_required is not None:
            try:
                self._on_attention_required(
                    capability=action.capability,
                    route=route,
                    reason=reason,
                    cause_signal_id=cause_signal_id,
                    session_id=session.session_id,
                    target=dict(action.target),
                    evidence=dict(result.evidence or {}),
                )
            except Exception:
                pass

    def _record_escalation(self, capability: str) -> None:
        """CC-E: учесть эскалацию и при необходимости открыть circuit.

        Если за окно ``_circuit_breaker_window_sec`` накопилось
        ``_circuit_breaker_threshold`` эскалаций — capability отключается
        на ``_circuit_breaker_cooldown_sec``. Эмиттится телеметрия
        ``circuit_breaker_open`` (для readiness/feed адаптеров).
        """
        now = time.time()
        bucket = self._escalations.setdefault(capability, [])
        bucket.append(now)
        # Drop старше окна.
        cutoff = now - self._circuit_breaker_window_sec
        bucket[:] = [t for t in bucket if t >= cutoff]
        if len(bucket) >= self._circuit_breaker_threshold:
            until = now + self._circuit_breaker_cooldown_sec
            self._disabled_until[capability] = until
            self._escalations[capability] = []
            self._emit("circuit_breaker_open", {
                "capability": capability,
                "cooldown_until": until,
                "cooldown_sec": self._circuit_breaker_cooldown_sec,
                "window_sec": self._circuit_breaker_window_sec,
                "threshold": self._circuit_breaker_threshold,
            })

    def get_stats(self, *, now: Optional[float] = None) -> dict[str, Any]:
        """CC-F: снимок операционных метрик для readiness-агрегата.

        Returns:
            dict с ключами:
              - ``total_steps``       — handler-step'ов выполнено
              - ``success_steps``     — из них успешных
              - ``success_rate``      — success/total; 1.0 если total==0
              - ``total_escalations`` — всего attention-эскалаций
              - ``circuits_open``     — capability-ей в активном cooldown
              - ``open_capabilities`` — tuple названий выше
              - ``threshold``         — circuit_breaker_threshold
              - ``window_sec``        — circuit_breaker_window_sec
              - ``cooldown_sec``      — circuit_breaker_cooldown_sec
        """
        now_ts = time.time() if now is None else float(now)
        open_caps = tuple(
            c for c, until in self._disabled_until.items() if until > now_ts
        )
        if self._total_steps > 0:
            rate = float(self._success_steps) / float(self._total_steps)
        else:
            rate = 1.0
        return {
            "total_steps": int(self._total_steps),
            "success_steps": int(self._success_steps),
            "success_rate": rate,
            "total_escalations": int(self._total_escalations),
            "circuits_open": len(open_caps),
            "open_capabilities": open_caps,
            "threshold": int(self._circuit_breaker_threshold),
            "window_sec": int(self._circuit_breaker_window_sec),
            "cooldown_sec": int(self._circuit_breaker_cooldown_sec),
        }

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        if self._writer is None:
            return
        try:
            self._writer(
                kind=kind,
                ts=time.time(),
                source_device_id=self._device_id,
                payload=payload,
            )
        except Exception:
            # Телеметрия не должна валить runtime.
            pass


def _default_attention_classifier(reason: str) -> bool:
    """Phase 8: reason считаем требующим пользователя, если он точно совпадает
    с одним из ``ATTENTION_REASONS`` или начинается с ``<bag_item>:``."""
    if not reason:
        return False
    if reason in ATTENTION_REASONS:
        return True
    head = reason.split(":", 1)[0]
    return head in ATTENTION_REASONS


__all__ = [
    "ControlRuntime",
    "BackendHandler",
    "SignalWriter",
    "ATTENTION_REQUIRED_KIND",
]
