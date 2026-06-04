"""Lazy host-perception runtime tick (autonomy phase 9/10/11/12/13 wiring).

Bridges existing perception processors (currently ``FileWatchProcessor``,
``InboxProcessor``, ``CalendarProcessor``, ``ScreenVideoProcessor``,
``MicProcessor``, ``CameraProcessor``, ``CrossDeviceFusion``, and
``WakeWordRouter``) into the live background loop. Каждый эмиттер уже
умеет писать в ``SignalWindow`` собственным kind-ом; здесь мы лишь
решаем — когда и с какими параметрами его дёргать на каждом
autonomy-тике.

Дизайн:
        * Идемпотентен: процессор кэшируется на ``engine`` после первого
            успешного построения и переиспользуется (нужно и для diff-логики,
            и для stateful processors вроде mic/camera).
        * Каждая модальность изолирована try/except — падение одного
            процессора не валит autonomy-тик.
        * No-op без ``ENABLE_SIGNAL_WINDOW`` (некуда писать) и без
            ``signal_window`` на engine (host без активити-монитора).
        * Статические источники читаются из config-файлов в ``<data_root>``
            (например, file_watch), а DI-callables для API-коннекторов /
            capture-сайклов передаются через engine-атрибуты (например,
            ``_perception_inbox_sources``, ``_perception_calendar_fetch_fn``,
            ``_perception_screen_video_screenshot_fn``,
            ``_perception_microphone_frame_fn``, ``_perception_camera_frame_fn``,
            ``_cross_device_fusion_events_fn``, ``_cross_device_fusion_clock_samples_fn``,
            ``_wake_word_pc_mic_event_fn``).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional


def _load_file_watch_config(data_root: Optional[str]) -> Optional[dict[str, Any]]:
    if not data_root:
        return None
    cfg_path = Path(data_root) / "_config" / "perception_file_watch.json"
    if not cfg_path.exists():
        return None
    try:
        with open(cfg_path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    paths = data.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return None
    return data


def _build_file_watch(signal_window, cfg: dict[str, Any]):
    from perception.file_watch import FileWatchProcessor

    return FileWatchProcessor(
        signal_window=signal_window,
        watched_paths=cfg.get("paths", []),
        allowed_extensions=cfg.get("extensions"),
        max_events_per_scan=int(cfg.get("max_events_per_scan", 200)),
        max_depth=int(cfg.get("max_depth", 6)),
        source_device_id=str(cfg.get("source_device_id", "host")),
    )


def _get_inbox_sources(engine) -> Optional[list[Any]]:
    raw = (
        getattr(engine, "_perception_inbox_sources", None)
        or getattr(engine, "perception_inbox_sources", None)
    )
    if raw is None:
        return None
    try:
        sources = list(raw)
    except TypeError:
        return None
    return sources or None


def _build_inbox(signal_window, engine, sources: list[Any]):
    from perception.inbox import InboxProcessor

    kwargs: dict[str, Any] = {}
    max_events = (
        getattr(engine, "_perception_inbox_max_events_per_scan", None)
        or getattr(engine, "perception_inbox_max_events_per_scan", None)
    )
    if max_events is not None:
        kwargs["max_events_per_scan"] = int(max_events)
    source_device_id = (
        getattr(engine, "_perception_inbox_source_device_id", None)
        or getattr(engine, "perception_inbox_source_device_id", None)
    )
    if source_device_id is not None:
        kwargs["source_device_id"] = str(source_device_id)

    return InboxProcessor(
        signal_window=signal_window,
        sources=sources,
        **kwargs,
    )


def _get_calendar_fetch_fn(engine):
    return (
        getattr(engine, "_perception_calendar_fetch_fn", None)
        or getattr(engine, "perception_calendar_fetch_fn", None)
    )


def _build_calendar(signal_window, engine, fetch_fn):
    from perception.calendar import CalendarProcessor

    kwargs: dict[str, Any] = {}
    imminent_window_sec = (
        getattr(engine, "_perception_calendar_imminent_window_sec", None)
        or getattr(engine, "perception_calendar_imminent_window_sec", None)
    )
    if imminent_window_sec is not None:
        kwargs["imminent_window_sec"] = float(imminent_window_sec)
    source_device_id = (
        getattr(engine, "_perception_calendar_source_device_id", None)
        or getattr(engine, "perception_calendar_source_device_id", None)
    )
    if source_device_id is not None:
        kwargs["source_device_id"] = str(source_device_id)

    return CalendarProcessor(
        signal_window=signal_window,
        fetch_fn=fetch_fn,
        **kwargs,
    )


def _get_screen_video_screenshot_fn(engine):
    return (
        getattr(engine, "_perception_screen_video_screenshot_fn", None)
        or getattr(engine, "perception_screen_video_screenshot_fn", None)
    )


def _build_screen_video(signal_window, engine, screenshot_fn):
    from perception.screen_video import ScreenVideoProcessor

    kwargs: dict[str, Any] = {}
    caption_fn = (
        getattr(engine, "_perception_screen_video_caption_fn", None)
        or getattr(engine, "perception_screen_video_caption_fn", None)
    )
    if caption_fn is not None:
        kwargs["caption_fn"] = caption_fn
    hamming_threshold = (
        getattr(engine, "_perception_screen_video_hamming_threshold", None)
        or getattr(engine, "perception_screen_video_hamming_threshold", None)
    )
    if hamming_threshold is not None:
        kwargs["hamming_threshold"] = int(hamming_threshold)
    min_interval_sec = (
        getattr(engine, "_perception_screen_video_min_interval_sec", None)
        or getattr(engine, "perception_screen_video_min_interval_sec", None)
    )
    if min_interval_sec is not None:
        kwargs["min_interval_sec"] = float(min_interval_sec)
    source_device_id = (
        getattr(engine, "_perception_screen_video_source_device_id", None)
        or getattr(engine, "perception_screen_video_source_device_id", None)
    )
    if source_device_id is not None:
        kwargs["source_device_id"] = str(source_device_id)

    return ScreenVideoProcessor(
        signal_window=signal_window,
        screenshot_fn=screenshot_fn,
        **kwargs,
    )


def _get_microphone_vad_fn(engine):
    return (
        getattr(engine, "_perception_microphone_vad_fn", None)
        or getattr(engine, "perception_microphone_vad_fn", None)
    )


def _get_microphone_frame_fn(engine):
    return (
        getattr(engine, "_perception_microphone_frame_fn", None)
        or getattr(engine, "perception_microphone_frame_fn", None)
    )


def _build_hardware_health_probe(signal_window):
    from perception.hardware_health import HardwareHealthProbe

    return HardwareHealthProbe(
        signal_window=signal_window,
        modalities=["microphone", "camera"],
    )


def _get_or_create_hardware_health_probe(engine, signal_window):
    probe = getattr(engine, "_perception_hardware_health_probe", None)
    if probe is not None:
        return probe

    flags = getattr(engine, "_feature_flags", None) or getattr(engine, "feature_flags", None)
    if flags is None:
        return None
    try:
        from feature_flags import ENABLE_HARDWARE_HEALTH_PROBE
    except Exception:
        return None
    if not flags.get(ENABLE_HARDWARE_HEALTH_PROBE, False):
        return None

    probe = _build_hardware_health_probe(signal_window)
    engine._perception_hardware_health_probe = probe  # type: ignore[attr-defined]
    return probe


def _build_microphone(signal_window, engine, vad_fn, health_probe):
    from perception.edge_audio import MicProcessor

    kwargs: dict[str, Any] = {}
    stt_fn = (
        getattr(engine, "_perception_microphone_stt_fn", None)
        or getattr(engine, "perception_microphone_stt_fn", None)
    )
    if stt_fn is not None:
        kwargs["stt_fn"] = stt_fn
    capture_open_fn = (
        getattr(engine, "_perception_microphone_capture_open_fn", None)
        or getattr(engine, "perception_microphone_capture_open_fn", None)
    )
    if capture_open_fn is not None:
        kwargs["capture_open_fn"] = capture_open_fn
    capture_close_fn = (
        getattr(engine, "_perception_microphone_capture_close_fn", None)
        or getattr(engine, "perception_microphone_capture_close_fn", None)
    )
    if capture_close_fn is not None:
        kwargs["capture_close_fn"] = capture_close_fn
    source_device_id = (
        getattr(engine, "_perception_microphone_source_device_id", None)
        or getattr(engine, "perception_microphone_source_device_id", None)
    )
    if source_device_id is not None:
        kwargs["source_device_id"] = str(source_device_id)
    min_voiced_frames = (
        getattr(engine, "_perception_microphone_min_voiced_frames", None)
        or getattr(engine, "perception_microphone_min_voiced_frames", None)
    )
    if min_voiced_frames is not None:
        kwargs["min_voiced_frames"] = int(min_voiced_frames)
    max_silence_frames = (
        getattr(engine, "_perception_microphone_max_silence_frames", None)
        or getattr(engine, "perception_microphone_max_silence_frames", None)
    )
    if max_silence_frames is not None:
        kwargs["max_silence_frames"] = int(max_silence_frames)
    if health_probe is not None:
        kwargs["health_probe"] = health_probe

    return MicProcessor(
        signal_window=signal_window,
        vad_fn=vad_fn,
        enabled=True,
        **kwargs,
    )


def _get_camera_motion_fn(engine):
    return (
        getattr(engine, "_perception_camera_motion_fn", None)
        or getattr(engine, "perception_camera_motion_fn", None)
    )


def _get_camera_frame_fn(engine):
    return (
        getattr(engine, "_perception_camera_frame_fn", None)
        or getattr(engine, "perception_camera_frame_fn", None)
    )


def _build_camera(signal_window, engine, motion_fn, health_probe):
    from perception.edge_camera import CameraProcessor

    kwargs: dict[str, Any] = {}
    person_detector_fn = (
        getattr(engine, "_perception_camera_person_detector_fn", None)
        or getattr(engine, "perception_camera_person_detector_fn", None)
    )
    if person_detector_fn is not None:
        kwargs["person_detector_fn"] = person_detector_fn
    caption_fn = (
        getattr(engine, "_perception_camera_caption_fn", None)
        or getattr(engine, "perception_camera_caption_fn", None)
    )
    if caption_fn is not None:
        kwargs["caption_fn"] = caption_fn
    capture_open_fn = (
        getattr(engine, "_perception_camera_capture_open_fn", None)
        or getattr(engine, "perception_camera_capture_open_fn", None)
    )
    if capture_open_fn is not None:
        kwargs["capture_open_fn"] = capture_open_fn
    capture_close_fn = (
        getattr(engine, "_perception_camera_capture_close_fn", None)
        or getattr(engine, "perception_camera_capture_close_fn", None)
    )
    if capture_close_fn is not None:
        kwargs["capture_close_fn"] = capture_close_fn
    source_device_id = (
        getattr(engine, "_perception_camera_source_device_id", None)
        or getattr(engine, "perception_camera_source_device_id", None)
    )
    if source_device_id is not None:
        kwargs["source_device_id"] = str(source_device_id)
    motion_threshold = (
        getattr(engine, "_perception_camera_motion_threshold", None)
        or getattr(engine, "perception_camera_motion_threshold", None)
    )
    if motion_threshold is not None:
        kwargs["motion_threshold"] = float(motion_threshold)
    min_interval_sec = (
        getattr(engine, "_perception_camera_min_interval_sec", None)
        or getattr(engine, "perception_camera_min_interval_sec", None)
    )
    if min_interval_sec is not None:
        kwargs["min_interval_sec"] = float(min_interval_sec)
    if health_probe is not None:
        kwargs["health_probe"] = health_probe

    return CameraProcessor(
        signal_window=signal_window,
        motion_fn=motion_fn,
        enabled=True,
        **kwargs,
    )


def _normalise_microphone_sample(raw_sample: Any, now_ts: float) -> Optional[dict[str, Any]]:
    if raw_sample is None:
        return None
    if isinstance(raw_sample, dict):
        frame = raw_sample.get("frame")
        if frame is None:
            return None
        out = dict(raw_sample)
        out.setdefault("ts", now_ts)
        return out
    return {"frame": raw_sample, "ts": now_ts}


def _normalise_camera_sample(raw_sample: Any, now_ts: float) -> Optional[dict[str, Any]]:
    if raw_sample is None:
        return None
    if isinstance(raw_sample, dict):
        frame = raw_sample.get("frame")
        if frame is None:
            return None
        out = dict(raw_sample)
        out.setdefault("ts", now_ts)
        return out
    return {"frame": raw_sample, "ts": now_ts}


def _get_cross_device_fusion_events_fn(engine):
    return (
        getattr(engine, "_cross_device_fusion_events_fn", None)
        or getattr(engine, "cross_device_fusion_events_fn", None)
    )


def _get_cross_device_fusion_clock_samples_fn(engine):
    return (
        getattr(engine, "_cross_device_fusion_clock_samples_fn", None)
        or getattr(engine, "cross_device_fusion_clock_samples_fn", None)
    )


def _build_cross_device_fusion(signal_window, engine):
    from autonomy.cross_device_fusion import CrossDeviceFusion

    host_device_id = (
        getattr(engine, "_cross_device_fusion_host_device_id", None)
        or getattr(engine, "cross_device_fusion_host_device_id", None)
        or "host"
    )
    return CrossDeviceFusion(
        signal_window=signal_window,
        host_device_id=str(host_device_id),
    )


def _normalise_cross_device_clock_samples(raw_batch: Any) -> list[dict[str, Any]]:
    if raw_batch is None:
        return []
    try:
        items = list(raw_batch)
    except TypeError:
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict) and item.get("device_id"):
            out.append(dict(item))
    return out


def _normalise_cross_device_event_batches(raw_batch: Any) -> list[dict[str, Any]]:
    if raw_batch is None:
        return []
    try:
        items = list(raw_batch)
    except TypeError:
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        device_id = item.get("device_id")
        events = item.get("events")
        if not device_id or events is None:
            continue
        try:
            normalised_events = list(events)
        except TypeError:
            continue
        out.append({"device_id": str(device_id), "events": normalised_events})
    return out


def _get_wake_word_pc_mic_event_fn(engine):
    return (
        getattr(engine, "_wake_word_pc_mic_event_fn", None)
        or getattr(engine, "wake_word_pc_mic_event_fn", None)
    )


def _get_wake_word_phone_mic_event_fn(engine):
    explicit = (
        getattr(engine, "_wake_word_phone_mic_event_fn", None)
        or getattr(engine, "wake_word_phone_mic_event_fn", None)
    )
    if explicit is not None:
        return explicit
    try:
        from base_plugins import relay_connect
    except Exception:
        return None
    if not relay_connect.has_pending_relay_phone_mic_confidence_event():
        return None
    return relay_connect.pop_relay_phone_mic_confidence_event


def _get_wake_word_ptt_event_fn(engine):
    explicit = (
        getattr(engine, "_wake_word_ptt_event_fn", None)
        or getattr(engine, "wake_word_ptt_event_fn", None)
    )
    if explicit is not None:
        return explicit
    try:
        from base_plugins import relay_connect
    except Exception:
        return None
    if not relay_connect.has_pending_relay_wake_word_ptt_event():
        return None
    return relay_connect.pop_relay_wake_word_ptt_event


def _build_wake_word_router(signal_window, engine, health_probe):
    from perception.wake_word import WakeWordRouter

    kwargs: dict[str, Any] = {}
    host_device_id = (
        getattr(engine, "_wake_word_host_device_id", None)
        or getattr(engine, "wake_word_host_device_id", None)
    )
    if host_device_id is not None:
        kwargs["host_device_id"] = str(host_device_id)
    min_confidence = (
        getattr(engine, "_wake_word_min_confidence", None)
        or getattr(engine, "wake_word_min_confidence", None)
    )
    if min_confidence is not None:
        kwargs["min_confidence"] = float(min_confidence)
    if health_probe is not None:
        kwargs["health_probe"] = health_probe

    return WakeWordRouter(signal_window=signal_window, **kwargs)


def _normalise_wake_word_pc_mic_event(raw_event: Any, now_ts: float) -> Optional[dict[str, Any]]:
    if raw_event is None:
        return None
    if isinstance(raw_event, dict):
        confidence = raw_event.get("confidence")
        if confidence is None:
            return None
        out = dict(raw_event)
        out.setdefault("ts", now_ts)
        return out
    try:
        return {"confidence": float(raw_event), "ts": now_ts}
    except Exception:
        return None


def _normalise_wake_word_phone_mic_event(raw_event: Any, now_ts: float) -> Optional[dict[str, Any]]:
    if not isinstance(raw_event, dict):
        return None
    confidence = raw_event.get("confidence")
    device_id = raw_event.get("device_id")
    if confidence is None or not device_id:
        return None
    out = dict(raw_event)
    out.setdefault("ts", now_ts)
    return out


def _normalise_wake_word_ptt_event(raw_event: Any, now_ts: float) -> Optional[dict[str, Any]]:
    if raw_event is None or raw_event is False:
        return None
    if isinstance(raw_event, dict):
        out = dict(raw_event)
        out.setdefault("ts", now_ts)
        return out
    if raw_event is True:
        return {"ts": now_ts}
    return None


def tick(engine, log) -> None:
    """Run a single perception polling pass for all enabled modalities.

    Safe to call from ``run_autonomy_step``. No-op when feature flags or
    required dependencies are not satisfied.
    """
    flags = getattr(engine, "_feature_flags", None) or getattr(engine, "feature_flags", None)
    if flags is None:
        return
    sw = getattr(engine, "signal_window", None) or getattr(engine, "_signal_window", None)
    if sw is None:
        return

    try:
        from feature_flags import (
            ENABLE_SIGNAL_WINDOW,
            ENABLE_PERCEPTION_FILE_WATCH,
            ENABLE_PERCEPTION_INBOX,
            ENABLE_PERCEPTION_CALENDAR,
            ENABLE_PERCEPTION_SCREEN_VIDEO,
            ENABLE_PERCEPTION_MICROPHONE,
            ENABLE_PERCEPTION_CAMERA,
            ENABLE_CROSS_DEVICE_FUSION,
            ENABLE_WAKE_WORD_ROUTER,
            PERCEPTION_GLOBAL_ENABLED,
        )
    except Exception:
        return

    # И-6 kill-switch: глобальный выключатель восприятия. Default True,
    # выставляется в False оператором чтобы мгновенно вырубить весь contour
    # без перезапуска (например при подозрении на runaway).
    if not flags.get(PERCEPTION_GLOBAL_ENABLED, True):
        return

    if not flags.get(ENABLE_SIGNAL_WINDOW, False):
        return

    # ── file_watch ──
    if flags.get(ENABLE_PERCEPTION_FILE_WATCH, False):
        try:
            proc = getattr(engine, "_perception_file_watch", None)
            if proc is None:
                data_root = (
                    getattr(engine, "_data_root", None)
                    or getattr(engine, "data_root", None)
                )
                cfg = _load_file_watch_config(data_root)
                if cfg is None:
                    log.warn(
                        "perception",
                        "file_watch: skipped (no _config/perception_file_watch.json)",
                    )
                else:
                    proc = _build_file_watch(sw, cfg)
                    engine._perception_file_watch = proc  # type: ignore[attr-defined]
            if proc is not None:
                result = proc.scan_once(now_ts=time.time())
                if result.is_baseline:
                    log.ok(
                        "perception",
                        f"file_watch: baseline ({result.files_seen} files)",
                    )
                elif (
                    result.added or result.modified or result.removed
                    or result.skipped_capped
                ):
                    log.ok(
                        "perception",
                        f"file_watch: +{result.added} ~{result.modified} "
                        f"-{result.removed} (capped={result.skipped_capped})",
                    )
        except Exception as exc:
            log.warn("perception", f"file_watch failed: {exc}")

    # ── inbox ──
    if flags.get(ENABLE_PERCEPTION_INBOX, False):
        try:
            proc = getattr(engine, "_perception_inbox", None)
            if proc is None:
                sources = _get_inbox_sources(engine)
                if sources is not None:
                    proc = _build_inbox(sw, engine, sources)
                    engine._perception_inbox = proc  # type: ignore[attr-defined]
            if proc is not None:
                result = proc.scan_once(now_ts=time.time())
                if result.is_baseline:
                    log.ok("perception", "inbox: baseline")
                elif result.new_messages or result.skipped_capped:
                    log.ok(
                        "perception",
                        f"inbox: new={result.new_messages} capped={result.skipped_capped}",
                    )
                if result.sources_failed:
                    log.warn(
                        "perception",
                        f"inbox: sources_failed={','.join(result.sources_failed)}",
                    )
        except Exception as exc:
            log.warn("perception", f"inbox failed: {exc}")

    # ── calendar ──
    if flags.get(ENABLE_PERCEPTION_CALENDAR, False):
        try:
            proc = getattr(engine, "_perception_calendar", None)
            if proc is None:
                fetch_fn = _get_calendar_fetch_fn(engine)
                if fetch_fn is not None:
                    proc = _build_calendar(sw, engine, fetch_fn)
                    engine._perception_calendar = proc  # type: ignore[attr-defined]
            if proc is not None:
                result = proc.scan_once(now_ts=time.time())
                if result.is_baseline:
                    log.ok("perception", "calendar: baseline")
                elif result.added or result.changed or result.imminent or result.started:
                    log.ok(
                        "perception",
                        "calendar: "
                        f"added={result.added} changed={result.changed} "
                        f"imminent={result.imminent} started={result.started}",
                    )
                if result.fetch_failed:
                    log.warn("perception", "calendar: fetch_failed")
        except Exception as exc:
            log.warn("perception", f"calendar failed: {exc}")

    # ── screen_video ──
    if flags.get(ENABLE_PERCEPTION_SCREEN_VIDEO, False):
        try:
            proc = getattr(engine, "_perception_screen_video", None)
            if proc is None:
                screenshot_fn = _get_screen_video_screenshot_fn(engine)
                if screenshot_fn is not None:
                    proc = _build_screen_video(sw, engine, screenshot_fn)
                    engine._perception_screen_video = proc  # type: ignore[attr-defined]
            if proc is not None:
                result = proc.scan_once(now_ts=time.time())
                if result.is_baseline:
                    log.ok("perception", "screen_video: baseline")
                elif result.scene_changed:
                    log.ok(
                        "perception",
                        "screen_video: "
                        f"scene_changed dist={result.hamming_distance}",
                    )
                elif result.skipped_reason in {
                    "screenshot_failed",
                    "empty_screenshot",
                    "signal_window_rejected",
                }:
                    log.warn(
                        "perception",
                        f"screen_video: skipped ({result.skipped_reason})",
                    )
        except Exception as exc:
            log.warn("perception", f"screen_video failed: {exc}")

    # ── microphone ──
    if flags.get(ENABLE_PERCEPTION_MICROPHONE, False):
        try:
            proc = getattr(engine, "_perception_microphone", None)
            frame_fn = _get_microphone_frame_fn(engine)
            if proc is None:
                vad_fn = _get_microphone_vad_fn(engine)
                if vad_fn is not None and frame_fn is not None:
                    health_probe = _get_or_create_hardware_health_probe(engine, sw)
                    proc = _build_microphone(sw, engine, vad_fn, health_probe)
                    engine._perception_microphone = proc  # type: ignore[attr-defined]
            if proc is not None:
                proc.start()
                if frame_fn is not None:
                    sample = _normalise_microphone_sample(frame_fn(), time.time())
                    if sample is not None:
                        result = proc.process_frame(
                            sample["frame"],
                            ts=float(sample.get("ts", time.time())),
                            rms_db=sample.get("rms_db"),
                            spectral_entropy=sample.get("spectral_entropy"),
                        )
                        if result.segment_started or result.segment_ended:
                            log.ok(
                                "perception",
                                "microphone: "
                                f"started={result.segment_started} ended={result.segment_ended}",
                            )
        except Exception as exc:
            log.warn("perception", f"microphone failed: {exc}")

    # ── camera ──
    if flags.get(ENABLE_PERCEPTION_CAMERA, False):
        try:
            proc = getattr(engine, "_perception_camera", None)
            frame_fn = _get_camera_frame_fn(engine)
            if proc is None:
                motion_fn = _get_camera_motion_fn(engine)
                if motion_fn is not None and frame_fn is not None:
                    health_probe = _get_or_create_hardware_health_probe(engine, sw)
                    proc = _build_camera(sw, engine, motion_fn, health_probe)
                    engine._perception_camera = proc  # type: ignore[attr-defined]
            if proc is not None:
                proc.start()
                if frame_fn is not None:
                    sample = _normalise_camera_sample(frame_fn(), time.time())
                    if sample is not None:
                        result = proc.process_frame(
                            sample["frame"],
                            ts=float(sample.get("ts", time.time())),
                            variance=sample.get("variance"),
                            mean_intensity=sample.get("mean_intensity"),
                        )
                        if result.motion_emitted or result.person_changed or result.caption_emitted:
                            log.ok(
                                "perception",
                                "camera: "
                                f"motion={result.motion_emitted} person={result.person_changed} caption={result.caption_emitted}",
                            )
        except Exception as exc:
            log.warn("perception", f"camera failed: {exc}")

    # ── cross_device fusion ──
    if flags.get(ENABLE_CROSS_DEVICE_FUSION, False):
        try:
            fusion = getattr(engine, "_cross_device_fusion", None)
            events_fn = _get_cross_device_fusion_events_fn(engine)
            clock_fn = _get_cross_device_fusion_clock_samples_fn(engine)
            if fusion is None and (events_fn is not None or clock_fn is not None):
                fusion = _build_cross_device_fusion(sw, engine)
                engine._cross_device_fusion = fusion  # type: ignore[attr-defined]
            if fusion is not None:
                if clock_fn is not None:
                    for sample in _normalise_cross_device_clock_samples(clock_fn()):
                        try:
                            fusion.record_clock_sample(
                                str(sample["device_id"]),
                                t1_host_send=float(sample["t1_host_send"]),
                                t2_remote_recv=float(sample["t2_remote_recv"]),
                                t3_remote_send=float(sample["t3_remote_send"]),
                                t4_host_recv=float(sample["t4_host_recv"]),
                            )
                        except Exception:
                            continue
                if events_fn is not None:
                    for batch in _normalise_cross_device_event_batches(events_fn()):
                        result = fusion.ingest_remote_events(batch["device_id"], batch["events"])
                        if result.written or result.rejected:
                            log.ok(
                                "perception",
                                f"cross_device: device={batch['device_id']} written={result.written} rejected={result.rejected}",
                            )
        except Exception as exc:
            log.warn("perception", f"cross_device failed: {exc}")

    # ── wake_word router ──
    if flags.get(ENABLE_WAKE_WORD_ROUTER, False):
        try:
            router = getattr(engine, "_wake_word_router", None)
            pc_fn = _get_wake_word_pc_mic_event_fn(engine)
            phone_fn = _get_wake_word_phone_mic_event_fn(engine)
            ptt_fn = _get_wake_word_ptt_event_fn(engine)
            if router is None and any(fn is not None for fn in (pc_fn, phone_fn, ptt_fn)):
                health_probe = _get_or_create_hardware_health_probe(engine, sw)
                router = _build_wake_word_router(sw, engine, health_probe)
                engine._wake_word_router = router  # type: ignore[attr-defined]
            if router is not None:
                now_ts = time.time()
                if pc_fn is not None:
                    event = _normalise_wake_word_pc_mic_event(pc_fn(), now_ts)
                    if event is not None:
                        result = router.on_pc_mic_wake(
                            ts=float(event.get("ts", now_ts)),
                            confidence=float(event["confidence"]),
                            sample=event.get("sample"),
                        )
                        if result.accepted:
                            log.ok("perception", f"wake_word: pc_mic ({result.reason})")
                if phone_fn is not None:
                    event = _normalise_wake_word_phone_mic_event(phone_fn(), now_ts)
                    if event is not None:
                        result = router.on_phone_mic_wake(
                            ts=float(event.get("ts", now_ts)),
                            confidence=float(event["confidence"]),
                            device_id=str(event["device_id"]),
                        )
                        if result.accepted:
                            log.ok("perception", f"wake_word: phone_mic ({result.reason})")
                if ptt_fn is not None:
                    event = _normalise_wake_word_ptt_event(ptt_fn(), now_ts)
                    if event is not None:
                        result = router.on_ptt_pressed(
                            ts=float(event.get("ts", now_ts)),
                            sample=event.get("sample"),
                            device_id=(
                                str(event["device_id"])
                                if event.get("device_id")
                                else None
                            ),
                        )
                        if result.accepted:
                            log.ok("perception", f"wake_word: ptt ({result.reason})")
        except Exception as exc:
            log.warn("perception", f"wake_word failed: {exc}")
