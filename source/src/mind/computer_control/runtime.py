"""Phase 1.2 + 1.6 + 1.7 — оркестратор шага и recovery.

ControlRuntime.step(action) выполняет цикл:
    1) observe  — снимок surface (через primitives.focus_editor_surface)
    2) act      — выбрать backend (route_selector) и исполнить
    3) verify   — verifier
    4) recover  — refocus + retry до max_retries; иначе escalate
    5) telemetry — записать runtime_action и runtime_observation в canonical episode database

Сложная policy — позже. В Phase 1: 1 retry, всё иначе → escalation marker.
"""
from __future__ import annotations

import time
import uuid
import threading
from typing import Any, Callable, Optional
from dataclasses import replace
from domain_services import ActionReceipt, DeliveryMeta, DeliveryAck

from . import ActionSpec, ControlSession, SurfaceState, VerificationResult
from .primitives import edit_file_by_anchor, focus_editor_surface
from .recovery import ATTENTION_REASONS
from .route_selector import select_route

# Phase 8 — telemetry kind для случая, когда нужен пользователь.
ATTENTION_REQUIRED_KIND = "attention_required"

# Сигнатура писателя квитанций (совместима с canonical episode database.write).
ReceiptCallback = Callable[[ActionReceipt], DeliveryAck]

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
        receipt_callback  — опц. callable(ActionReceipt) -> DeliveryAck
                         для телеметрии. None → телеметрия отключена.
        backends       — переопределение backend-handler'ов (для тестов).
        max_retries    — кол-во повторов при failed verification (default: 1).
        device_id      — device_id для canonical episode database.
    """

    def __init__(
        self,
        *,
        receipt_callback: Optional[ReceiptCallback] = None,
        backends: Optional[dict[str, BackendHandler]] = None,
        max_retries: int = 1,
        device_id: str = "self",
        attention_classifier: Optional[Callable[[str], bool]] = None,
        allowed_capabilities: Optional[frozenset[str]] = None,
        on_attention_required: Optional[Callable[..., None]] = None,
        body_authority=None,
        body_owner_check=None,
        body_cohort=None,
    ):
        self._receipt_callback = receipt_callback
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
        #                          cause_action_id, session_id, target,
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
        self._body_lock = threading.RLock()
        self._body_results = {}
        self._body_pending_receipts = {}
        self._body_inflight = set()
        # Trusted composition-root dependencies, never supplied by a tool call.
        self._body_authority = body_authority
        self._body_owner_check = body_owner_check
        self._body_cohort = body_cohort
        self._body_preparation = None

    def body_step(self, action, *, token, request_id, space_scope, script_version):
        """Body backend entry through the existing runtime, with fail-closed gates.

        This seam is not wired to model tools or native input by default. The
        authority and owner checker are fixed by the trusted composition root.
        """
        from .body_authorization import body_arguments, binding_digest
        binding = dict(request_id=request_id, tool='hands', op='run',
                       space_scope=space_scope, device_scope=self._device_id, route='pointer_vision',
                       args=body_arguments(action), script_version=script_version)
        digest = binding_digest(**binding)

        def owner_authorized():
            try:
                return self._body_owner_check is not None and self._body_owner_check(request_id,action) is True
            except Exception:
                return False

        def consume_authorized():
            # Receipt delivery can block or revoke the owner's authorization.
            return owner_authorized() and self._body_authority.consume(token, **binding)

        with self._body_lock:
            if not owner_authorized():
                return VerificationResult(False, 'owner_word_required', evidence={'applied':False})
            previous = self._body_results.get(request_id)
            if previous:
                return previous[1] if previous[0] == digest else VerificationResult(False,'idempotency_conflict',evidence={'applied':False})
            if self._body_authority is None or not self._body_authority.validate(token, **binding):
                return VerificationResult(False,'route_required',evidence={'applied':False})
            result = self._step_body(action, digest=digest, guard=consume_authorized,
                                     authorized=owner_authorized, request_id=request_id)
            if result.reason != 'action_receipt_unavailable':
                self._body_results[request_id] = (digest,result)
            return result

    def retry_body_receipts(self):
        """Retry delivery of the same terminal receipt; never repeat an action."""
        with self._body_lock:
            for action_id,(action,status) in list(self._body_pending_receipts.items()):
                ack = self._deliver_receipt(action,action_id,status)
                if ack.status in {'accepted','duplicate'}:
                    del self._body_pending_receipts[action_id]
            return len(self._body_pending_receipts)

    def _body_inspection_step(self, action, *, token, binding, registry):
        """Private fixed inspection variant; only the retained binding can enter."""
        from .body_inspection import (BodyInspectionCohort, InspectionBinding,
                                      InspectionRegistry, _InspectionPreparation)
        if (type(binding) is not InspectionBinding or type(registry) is not InspectionRegistry
                or type(self._body_cohort) is not BodyInspectionCohort
                or action is not binding.action):
            return VerificationResult(False, 'route_required', evidence={'applied': False})
        request_id = binding.request_id
        digest = binding.wire_ref

        def owner_authorized():
            try:
                return (registry.valid(binding) and action is binding.action
                        and self._body_owner_check is not None
                        and self._body_owner_check(request_id, action) is True)
            except Exception:
                return False

        def consume_authorized():
            return (owner_authorized() and self._body_authority is not None
                    and self._body_authority._consume_inspection(token, binding, registry))

        with self._body_lock:
            previous = self._body_results.get(request_id)
            if previous is not None:
                return previous[1] if previous[0] == digest else VerificationResult(
                    False, 'idempotency_conflict', evidence={'applied': False})
            if request_id in self._body_inflight:
                return VerificationResult(False, 'route_required', evidence={'applied': False})
            self._body_inflight.add(request_id)
        # Host/C1 validation may enter the original DB and callback gates.
        # Do it outside ControlRuntime's lock, after reserving the request.
        if (not owner_authorized() or self._body_authority is None
                or not self._body_authority._validate_inspection(token, binding, registry)):
            with self._body_lock:
                self._body_inflight.discard(request_id)
            return VerificationResult(False, 'route_required', evidence={'applied': False})
        preparation = _InspectionPreparation(action, binding, owner_authorized)
        self._body_preparation = preparation
        try:
            result = self._step_core(action, _body_guard=consume_authorized,
                                     _preparation=preparation)
        finally:
            self._body_preparation = None
            with self._body_lock:
                self._body_inflight.discard(request_id)
        if (result.success and result.evidence.get('receipt_status')
                not in {'accepted', 'duplicate'}):
            result = VerificationResult(False, 'action_receipt_unavailable', evidence={
                **result.evidence, 'applied': False})
        with self._body_lock:
            self._body_results[request_id] = (digest, result)
        return result

    def step(self, action: ActionSpec, *, route_hint=None, session=None, _body_guard=None) -> VerificationResult:
        """Execute one action and commit its final typed receipt."""
        return self._step_core(action, route_hint=route_hint, session=session,
                               _body_guard=_body_guard)

    def _step_body(self, action, *, digest, guard, authorized, request_id):
        # Only the validated Body entry creates this one-use runtime binding.
        context = (object(), action, digest, authorized, request_id)
        self._body_preparation = context
        try:
            return self._step_core(action, route_hint='pointer_vision',
                                   _body_guard=guard, _preparation=context)
        finally:
            self._body_preparation = None

    def _step_core(self, action, *, route_hint=None, session=None,
                   _body_guard=None, _preparation=None):
        action_id = f"cc_act_{uuid.uuid4().hex}"
        started_ack = self._deliver_receipt(action, action_id, "started")
        if _body_guard is not None:
            if started_ack.status not in {'accepted','duplicate'}:
                return VerificationResult(False,'action_receipt_unavailable',evidence={
                    'action_id':action_id,'receipt_status':started_ack.status,'applied':False})
            if not _body_guard():
                self._deliver_receipt(action,action_id,'blocked')
                return VerificationResult(False,'route_required',evidence={'action_id':action_id,'applied':False})
        if started_ack.reason == "pending_action_capacity":
            return VerificationResult(False, "action_receipt_capacity", evidence={
                "action_id": action_id, "receipt_status": started_ack.status,
                "receipt_retryable": True, "side_effect_blocked": True})
        try:
            result = self._execute_step(action, route_hint=route_hint, session=session, action_id=action_id,
                                        no_recovery=_body_guard is not None,
                                        _preparation=_preparation)
        except Exception:
            self._deliver_receipt(action, action_id, "failed")
            raise
        blocked = self._attention_classifier(result.reason) or result.reason.startswith(("capability_not_allowed:", "circuit_open:"))
        status = "succeeded" if result.success else "blocked" if blocked else "failed"
        ack = self._deliver_receipt(action, action_id, status)
        if _body_guard is not None and ack.status not in {'accepted','duplicate'}:
            self._body_pending_receipts[action_id] = (action,status)
        return replace(result, evidence={**result.evidence, "action_id": action_id,
            "receipt_status": ack.status, "receipt_retryable": ack.retryable})

    def _deliver_receipt(self, action, action_id, status):
        now = time.time()
        meta = DeliveryMeta(f"{action_id}:{status}", self._device_id, now, now)
        if self._receipt_callback is None:
            return DeliveryAck(meta.message_id, "unavailable", "receipt_callback_missing", True)
        try:
            ack = self._receipt_callback(ActionReceipt(meta, action_id, action.capability, status=status))
            if isinstance(ack, DeliveryAck) and ack.message_id == meta.message_id:
                return ack
        except Exception:
            pass
        return DeliveryAck(meta.message_id, "unavailable", "receipt_commit_failed", True)

    def _execute_step(
        self,
        action: ActionSpec,
        *,
        route_hint: str | None = None,
        session: ControlSession | None = None,
        action_id: str,
        no_recovery: bool = False,
        _preparation=None,
    ) -> VerificationResult:
        # CC-B: capability whitelist short-circuit. Срабатывает ДО
        # route_selector/handler — даже route не выбираем, чтобы
        # запрещённая capability никогда не доходила до backend.
        if (
            self._allowed_capabilities is not None
            and action.capability not in self._allowed_capabilities
        ):
            sess = session or self._new_session(backend="capability_denied")
            denied_signal_id = action_id
            result = VerificationResult(
                success=False,
                reason=f"capability_not_allowed:{action.capability}",
            )
            return result

        # CC-E: circuit breaker short-circuit. Если capability в
        # cooldown — немедленно возвращаем ``circuit_open:<cap>``,
        # handler не вызывается. Bridge (CC-C) ловит этот reason и
        # уходит на прямую дорогу.
        now_ts = time.time()
        until = self._disabled_until.get(action.capability, 0.0)
        if until > now_ts:
            sess = session or self._new_session(backend="circuit_open")
            open_signal_id = action_id
            result = VerificationResult(
                success=False,
                reason=f"circuit_open:{action.capability}",
                evidence={"cooldown_until": until},
            )
            return result

        from .body_inspection import _InspectionPreparation
        if type(_preparation) is _InspectionPreparation:
            if (_preparation is not self._body_preparation
                    or _preparation.action is not action
                    or action.capability != 'inspect_target_template'
                    or route_hint is not None):
                return VerificationResult(False, 'route_required', evidence={'applied': False})
            self._body_preparation = None
            return self._body_cohort.execute(_preparation.binding,
                                             authorized=_preparation.authorized)
        if action.capability == 'inspect_target_template':
            return VerificationResult(False, 'route_required', evidence={'applied': False})
        route = select_route(action, hint=route_hint)
        sess = session or self._new_session(backend=route)

        # Phase 8: каждый step имеет stable signal_id, чтобы observation/escalation/
        # attention_required могли указать на cause через cause_action_id —
        # episode_compressor читает именно это поле.
        action_signal_id = action_id


        if _preparation is not None:
            if (_preparation is not self._body_preparation
                    or _preparation[1] is not action or route != 'pointer_vision'):
                return VerificationResult(False, 'route_required', evidence={'applied': False})
            self._body_preparation = None  # consume before any allocation
            if self._body_cohort is None:
                return VerificationResult(False, 'attestation_unavailable', evidence={'applied': False})
            # A callback-shaped object is not a provisioned process owner. In
            # particular, prepare() returning success does not attest a sender.
            from .body_process import BodyProcessCohort
            from .body_production import BodyProductionCohort
            if type(self._body_cohort) is BodyProductionCohort:
                return self._body_cohort.execute(action, request_id=_preparation[4],
                                                authorized=_preparation[3])
            if type(self._body_cohort) is not BodyProcessCohort:
                return VerificationResult(False, 'attestation_unavailable', evidence={'applied': False})
            return self._body_cohort.prepare()

        handler = self._backends.get(route)
        if handler is None:
            result = VerificationResult(
                success=False,
                reason=f"no_backend:{route}",
            )
            self._maybe_emit_attention(sess, action, route, result, action_signal_id)
            return result

        last: VerificationResult | None = None
        # CC-F: реальный handler-step учитывается один раз (даже если
        # внутри было несколько попыток recovery).
        self._total_steps += 1
        retries = 0 if no_recovery else self._max_retries
        for attempt in range(retries + 1):
            try:
                _, result = handler(action)
            except Exception as exc:  # backend сломался — recover, не падать
                result = VerificationResult(
                    success=False,
                    reason=f"backend_error:{type(exc).__name__}",
                    evidence={"applied":None} if no_recovery else {"error": str(exc)},
                )

            last = result
            if result.success:
                self._success_steps += 1
                return result

            # recover: refocus (через focus_editor_surface) перед retry.
            if attempt < retries:
                focus_editor_surface(action.target or {})

        # Эскалация — не выполнять автоматически, пометить.
        self._maybe_emit_attention(sess, action, route, last, action_signal_id)
        return last or VerificationResult(success=False, reason="exhausted")

    # ── helpers ───────────────────────────────────────────────────────────
    def _new_session(self, *, backend: str) -> ControlSession:
        return ControlSession(
            session_id=f"cc_{uuid.uuid4().hex[:12]}",
            started_ts=time.time(),
            backend=backend,
        )


    def _maybe_emit_attention(
        self,
        session: ControlSession,
        action: ActionSpec,
        route: str,
        result: VerificationResult | None,
        cause_action_id: str,
    ) -> None:
        """Phase 8: если последняя ошибка требует пользователя — поднять
        ``attention_required``. Цикл runtime сам не выполняет user-flow,
        episode_compressor / autonomy подберёт это событие."""
        if result is None or result.success:
            return
        reason = (result.reason or "").strip()
        if not self._attention_classifier(reason):
            return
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
                    cause_action_id=cause_action_id,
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
    "ReceiptCallback",
    "ATTENTION_REQUIRED_KIND",
]
