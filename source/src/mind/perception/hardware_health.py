"""Hardware health probe (autonomy phase 11).

Turns modality "enabled" config into a measurement-driven state machine.
Each probe call accepts a ``Sample`` describing the current physical reading
of a modality (microphone RMS, camera frame variance, or an explicit
``unavailable`` flag) and updates the modality's tracked ``hardware_state``.

State transitions emit a ``hardware_health_event`` to ``domain_services``.
Persistent ``enabled_but_silent`` for ``silent_alert_after_sec`` (default 60 s)
raises an ``attention_required`` feed entry once. After ``hw_muted_after_sec``
(default 24 h) of continuous silence a ``world_fact`` is added with
predicate ``{modality}_likely_hw_muted``.

The module is pure DI: no I/O, no actual capture. Probe sources (mic / camera
backends) live elsewhere; this module only consumes their measurements.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal, Optional

# ── States ───────────────────────────────────────────────────────────────

ModalityState = Literal[
    "enabled_and_healthy",
    "enabled_but_silent",
    "enabled_but_unavailable",
    "disabled",
]

STATE_HEALTHY: ModalityState = "enabled_and_healthy"
STATE_SILENT: ModalityState = "enabled_but_silent"
STATE_UNAVAILABLE: ModalityState = "enabled_but_unavailable"
STATE_DISABLED: ModalityState = "disabled"


# ── Defaults ─────────────────────────────────────────────────────────────

# Microphone RMS in dBFS below which the floor is considered silent.
DEFAULT_MIC_SILENT_FLOOR_DB = -55.0
# Spectral entropy below which signal is considered "no spectral content".
DEFAULT_MIC_ENTROPY_FLOOR = 0.05
# Camera per-pixel variance below which a frame is considered uniform/black.
DEFAULT_CAMERA_VARIANCE_FLOOR = 4.0

# How long to stay silent before raising the user-facing alert.
SILENT_ALERT_AFTER_SEC = 60.0
# How long to stay silent before raising a long-term world_fact.
HW_MUTED_AFTER_SEC = 24 * 3600.0


# ── Sample + result ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Sample:
    """One probe measurement.

    For ``microphone``: set ``rms_db`` and ``spectral_entropy``.
    For ``camera``: set ``variance`` (mean per-channel variance) and optional
    ``mean_intensity``.
    Set ``unavailable=True`` if the device handle could not be opened or the
    backend reported a permission denied / busy error.
    """

    modality: str
    ts: float
    rms_db: Optional[float] = None
    spectral_entropy: Optional[float] = None
    variance: Optional[float] = None
    mean_intensity: Optional[float] = None
    unavailable: bool = False
    error: Optional[str] = None


@dataclass
class ModalityHealth:
    state: ModalityState = STATE_HEALTHY
    last_state_change_ts: float = 0.0
    silent_since_ts: Optional[float] = None
    alerted_silent: bool = False
    raised_world_fact: bool = False


@dataclass(frozen=True)
class ProbeResult:
    modality: str
    state: ModalityState
    state_changed: bool
    emitted_signal_id: Optional[str]
    alerted: bool  # attention_required pushed this call
    raised_world_fact: bool  # world_fact persisted this call


# ── Classifier ───────────────────────────────────────────────────────────


def _classify(
    sample: Sample,
    *,
    mic_floor_db: float,
    mic_entropy_floor: float,
    camera_variance_floor: float,
) -> ModalityState:
    if sample.unavailable:
        return STATE_UNAVAILABLE

    if sample.modality == "microphone":
        rms = sample.rms_db
        ent = sample.spectral_entropy
        if rms is None and ent is None:
            return STATE_HEALTHY
        rms_silent = rms is not None and rms <= mic_floor_db
        ent_silent = ent is not None and ent <= mic_entropy_floor
        # Both indicators agree → silent. If only one is provided it is enough.
        if (rms is None or rms_silent) and (ent is None or ent_silent) and (
            rms_silent or ent_silent
        ):
            return STATE_SILENT
        return STATE_HEALTHY

    if sample.modality == "camera":
        var = sample.variance
        if var is None:
            return STATE_HEALTHY
        if var <= camera_variance_floor:
            return STATE_SILENT
        return STATE_HEALTHY

    # Unknown modality → trust caller, treat any sample as healthy.
    return STATE_HEALTHY


# ── Probe orchestrator ───────────────────────────────────────────────────


class HardwareHealthProbe:
    """Tracks ``hardware_state`` for a set of modalities.

    Side effects on transitions (all optional via DI):

    * ``domain_services.apply_sensor_state(SensorState(...))`` on every state change;
    * ``push_feed_fn(...)`` once per silent episode after
      ``silent_alert_after_sec``;
    * ``add_entry("world_fact", …)`` once per silent episode after
      ``hw_muted_after_sec``.
    """

    def __init__(
        self,
        *,
        domain_services,
        modalities: Optional[list[str]] = None,
        push_feed_fn: Optional[Callable[..., object]] = None,
        add_entry: Optional[Callable[..., dict]] = None,
        source_device_id: str = "host",
        mic_silent_floor_db: float = DEFAULT_MIC_SILENT_FLOOR_DB,
        mic_entropy_floor: float = DEFAULT_MIC_ENTROPY_FLOOR,
        camera_variance_floor: float = DEFAULT_CAMERA_VARIANCE_FLOOR,
        silent_alert_after_sec: float = SILENT_ALERT_AFTER_SEC,
        hw_muted_after_sec: float = HW_MUTED_AFTER_SEC,
    ) -> None:
        self._services = domain_services
        self._push_feed_fn = push_feed_fn
        self._add_entry = add_entry
        self._source_device_id = source_device_id
        self._mic_floor_db = mic_silent_floor_db
        self._mic_entropy_floor = mic_entropy_floor
        self._cam_var_floor = camera_variance_floor
        self._silent_alert_after = silent_alert_after_sec
        self._hw_muted_after = hw_muted_after_sec
        self._states: dict[str, ModalityHealth] = {
            m: ModalityHealth() for m in (modalities or [])
        }

    # ── public API ──

    def state_of(self, modality: str) -> ModalityState:
        return self._states.get(modality, ModalityHealth()).state

    def probe(self, sample: Sample) -> ProbeResult:
        modality = sample.modality
        cur = self._states.get(modality)
        if cur is None:
            cur = ModalityHealth()
            self._states[modality] = cur

        new_state = _classify(
            sample,
            mic_floor_db=self._mic_floor_db,
            mic_entropy_floor=self._mic_entropy_floor,
            camera_variance_floor=self._cam_var_floor,
        )

        state_changed = new_state != cur.state
        emitted_id: Optional[str] = None
        alerted = False
        raised_fact = False

        prev_state = cur.state

        if state_changed:
            cur.state = new_state
            cur.last_state_change_ts = sample.ts
            if new_state == STATE_SILENT:
                cur.silent_since_ts = sample.ts
                cur.alerted_silent = False
                cur.raised_world_fact = False
            else:
                # Recovery (or transition to unavailable) clears silent tracking.
                cur.silent_since_ts = None
                cur.alerted_silent = False
                cur.raised_world_fact = False

            emitted_id = self._emit_health_event(
                modality=modality,
                ts=sample.ts,
                from_state=prev_state,
                to_state=new_state,
                error=sample.error,
            )

        # While we remain silent, check duration thresholds for alert / fact.
        if cur.state == STATE_SILENT and cur.silent_since_ts is not None:
            silent_for = sample.ts - cur.silent_since_ts
            if (
                not cur.alerted_silent
                and silent_for >= self._silent_alert_after
                and self._push_feed_fn is not None
            ):
                self._push_attention_required(modality=modality, ts=sample.ts)
                cur.alerted_silent = True
                alerted = True
            if (
                not cur.raised_world_fact
                and silent_for >= self._hw_muted_after
                and self._add_entry is not None
            ):
                self._raise_world_fact(modality=modality, ts=sample.ts)
                cur.raised_world_fact = True
                raised_fact = True

        return ProbeResult(
            modality=modality,
            state=cur.state,
            state_changed=state_changed,
            emitted_signal_id=emitted_id,
            alerted=alerted,
            raised_world_fact=raised_fact,
        )

    def mark_disabled(self, modality: str, *, ts: float) -> Optional[str]:
        """Caller-driven transition: modality config flipped off."""
        cur = self._states.get(modality)
        if cur is None:
            cur = ModalityHealth()
            self._states[modality] = cur
        if cur.state == STATE_DISABLED:
            return None
        prev = cur.state
        cur.state = STATE_DISABLED
        cur.last_state_change_ts = ts
        cur.silent_since_ts = None
        cur.alerted_silent = False
        cur.raised_world_fact = False
        return self._emit_health_event(
            modality=modality, ts=ts, from_state=prev, to_state=STATE_DISABLED,
        )

    # ── internals ──

    def _emit_health_event(
        self,
        *,
        modality: str,
        ts: float,
        from_state: ModalityState,
        to_state: ModalityState,
        error: Optional[str] = None,
    ) -> Optional[str]:
        if self._services is None:
            raise RuntimeError("sensor state delivery unavailable")
        from domain_services import DeliveryMeta, SensorState
        state = {STATE_HEALTHY: "healthy", STATE_SILENT: "degraded",
            STATE_UNAVAILABLE: "unavailable", STATE_DISABLED: "unknown"}[to_state]
        message_id = f"health:{self._source_device_id}:{modality}:{ts}"
        ack = self._services.apply_sensor_state(SensorState(
            DeliveryMeta(message_id, self._source_device_id, ts, ts),
            modality, state, "capture_error" if error else state, ts + 60))
        if ack.status not in {"accepted", "duplicate"}:
            raise RuntimeError(f"sensor state {ack.status}")
        return message_id

    def _push_attention_required(self, *, modality: str, ts: float) -> None:
        if self._push_feed_fn is None:
            return
        try:
            self._push_feed_fn(
                kind="attention_required",
                title=f"Похоже, {modality} отключён физически",
                body=(
                    f"Я не получаю сигнал от {modality} последние "
                    f"{int(self._silent_alert_after)} с. "
                    "Проверь физическую кнопку mute / privacy shutter / "
                    "OS-разрешение."
                ),
                source="hardware_health_probe",
                data={"modality": modality, "ts": ts},
            )
        except Exception:
            return

    def _raise_world_fact(self, *, modality: str, ts: float) -> None:
        if self._add_entry is None:
            return
        try:
            self._add_entry(
                "world_fact",
                title=f"{modality}_likely_hw_muted",
                description=(
                    f"Источник {modality} молчит непрерывно более 24 ч "
                    "при включённом конфиге. Вероятна физическая блокировка."
                ),
                data={
                    "predicate": f"{modality}_likely_hw_muted",
                    "subject": modality,
                    "confidence": 0.8,
                    "source": "hardware_health_probe",
                    "ts": ts,
                },
            )
        except Exception:
            return


__all__ = [
    "HardwareHealthProbe",
    "ModalityHealth",
    "ProbeResult",
    "Sample",
    "STATE_DISABLED",
    "STATE_HEALTHY",
    "STATE_SILENT",
    "STATE_UNAVAILABLE",
    "DEFAULT_MIC_SILENT_FLOOR_DB",
    "DEFAULT_MIC_ENTROPY_FLOOR",
    "DEFAULT_CAMERA_VARIANCE_FLOOR",
    "SILENT_ALERT_AFTER_SEC",
    "HW_MUTED_AFTER_SEC",
]
