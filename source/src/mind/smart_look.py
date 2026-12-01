"""
SmartLook — единый фасад для всех визуальных задач агента.

Один инструмент `look` с семантическими режимами вместо 7+ разрозненных
(screen_look / device_screenshot / describe_image / screenshot / …).

Режимы (mode) — ЗАЧЕМ смотрим:
  COMPARE — изменилось ли (multi-image, ~480px)
  GLANCE  — быстро понять что на экране (~480px, BRIEF prompt)
  READ    — разобраться подробно (~1024px, STANDARD prompt)
  LOCATE  — координаты элементов (native, LOCATE prompt)
  SAVE    — сохранить отдельный PNG для каждого вызова без LLM

Цели (target) — ЧТО смотрим:
  DESKTOP  — локальный ПК (mss / PIL.ImageGrab)
  DEVICE   — удалённое устройство через relay
  BROWSER  — активная Playwright-страница
  GUI_SELF — Коановский GUI (http://localhost:3000)
  FILE     — готовый файл на диске

API:
    sl = SmartLook(data_root=..., vision_describer=vd, tools_manager=tm)
    r = sl.look(target="device", mode="read")
    r.description  # текстовое описание
    r.path         # сохранённый файл
    r.changed      # bool (для COMPARE)
    r.bboxes       # list (для LOCATE)
"""

from __future__ import annotations

import base64 as _b64
import io as _io
import time as _time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from threading import Lock
from typing import Optional, List, Dict, Tuple, Any
from uuid import uuid4

from mind.block_refs import sha256_bytes
from mind.storage import atomic_write
from vision_describer import VisionMode, _VisionSource

try:
    from logger import log
except Exception:  # pragma: no cover — fallback for standalone tests
    class _L:
        def log(self, *a, **k): pass
        def warn(self, *a, **k): pass
        def ok(self, *a, **k): pass
        def err(self, *a, **k): pass
    log = _L()


# ── Enums ─────────────────────────────────────

class LookTarget(str, Enum):
    DESKTOP = "desktop"
    DEVICE = "device"
    BROWSER = "browser"
    GUI_SELF = "gui_self"
    FILE = "file"


class LookMode(str, Enum):
    COMPARE = "compare"
    GLANCE = "glance"
    READ = "read"
    LOCATE = "locate"
    SAVE = "save"


# ── Параметры режимов ─────────────────────────

# Параметры режимов подобраны по бенчмарку qwen2.5vl:7b
# (бенчмарк qwen2.5vl:7b, 2026-04):
#   - LOCATE: 1024 вместо native даёт 4.5× ускорение (2.6s vs 11.7s) без потери точности
#     (bbox клампится к orig_size на выходе — см. _vision_locate в vision_click.py).
#   - GLANCE: 1024 быстрее 480 на describe (17s vs 20s) и точнее — 480 слишком мелко.
#   - READ: q=70 идентичен q=85 по скорости/качеству, на 30% меньше трафика.
#   - COMPARE: 480 оставлен — 2 картинки, размер важнее детализации.
_MODE_PARAMS: Dict[LookMode, Dict[str, Any]] = {
    LookMode.COMPARE: {"max_dim": 480,  "ext": "jpg", "jpeg_q": 60},
    LookMode.GLANCE:  {"max_dim": 1024, "ext": "jpg", "jpeg_q": 70},
    LookMode.READ:    {"max_dim": 1024, "ext": "jpg", "jpeg_q": 70},
    LookMode.LOCATE:  {"max_dim": 1024, "ext": "jpg", "jpeg_q": 70},
    LookMode.SAVE:    {"max_dim": 0,    "ext": "png", "jpeg_q": 0},
}


# ── Result ────────────────────────────────────

@dataclass
class LookResult:
    success: bool = True
    path: str = ""
    description: str = ""
    changed: Optional[bool] = None
    bboxes: List[Tuple[int, int, int, int]] = field(default_factory=list)
    width: int = 0
    height: int = 0
    orig_width: int = 0
    orig_height: int = 0
    target: str = ""
    mode: str = ""
    error: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "success": self.success,
            "path": self.path,
            "description": self.description,
            "width": self.width,
            "height": self.height,
            "orig_width": self.orig_width,
            "orig_height": self.orig_height,
            "target": self.target,
            "mode": self.mode,
        }
        if self.changed is not None:
            d["changed"] = self.changed
        if self.bboxes:
            d["bboxes"] = [list(b) for b in self.bboxes]
        if self.error:
            d["error"] = self.error
        if self.extra:
            d.update(self.extra)
        return d


# ── Helpers ───────────────────────────────────

def _resize_and_encode(raw_png: bytes, mode: LookMode) -> Tuple[bytes, int, int, int, int]:
    """Возвращает (bytes_for_save, width, height, orig_w, orig_h)."""
    try:
        from mind.recorder.frames import derived_frame
        from PIL import Image
    except Exception:
        # Нет PIL — сохраняем как есть
        return raw_png, 0, 0, 0, 0

    try:
        descriptor = derived_frame(raw_png)
        img = descriptor.view()
    except Exception:
        return raw_png, 0, 0, 0, 0

    orig_w, orig_h = img.size
    params = _MODE_PARAMS[mode]
    max_dim = params["max_dim"]

    if max_dim and (orig_w > max_dim or orig_h > max_dim):
        ratio = min(max_dim / orig_w, max_dim / orig_h)
        new_w, new_h = int(orig_w * ratio), int(orig_h * ratio)
        img = descriptor.view(spec={"size": (new_w, new_h), "resample": Image.LANCZOS})
    else:
        new_w, new_h = orig_w, orig_h

    buf = _io.BytesIO()
    if params["ext"] == "jpg":
        if img.mode == "RGBA":
            img = img.convert("RGB")
        img.save(buf, format="JPEG", quality=params["jpeg_q"])
    else:
        img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), new_w, new_h, orig_w, orig_h


# ── SmartLook ─────────────────────────────────

@dataclass(frozen=True)
class _Snapshot:
    path: str
    scope: tuple
    pin: str

    def read(self):
        source = _VisionSource.from_path(self.path, scope=self.scope)
        if sha256_bytes(source.data) != self.pin:
            raise ValueError("source_changed")
        return source


class SmartLook:
    """Единый сервис просмотра: capture + vision в одной точке."""

    # Сколько файлов держать в subdir перед удалением
    RETENTION = 200

    def __init__(self, *, data_root: str, vision_describer=None, tools_manager=None):
        self.data_root = Path(data_root)
        self.vd = vision_describer
        self.tm = tools_manager  # нужен для вызовов plugin:relay_connect, plugin:web_browser
        self._last_snapshot: Dict[tuple, _Snapshot] = {}
        self._snapshot_lock = Lock()

    # ─── Публичное API ────────────────────────

    def look(self, *,
             target: str = None,
             mode: str = "read",
             question: str = None,
             device_hint: str = None,
             target_device_id: str = None,
             path: str = None,
             path_before: str = None,
             bbox: List[int] = None,
             monitor: int = 1,
             full_page: bool = False,
             subdir: str = "_screenshots",
             label: str = None,
             **_unused) -> LookResult:
        """Главная точка входа. Возвращает LookResult."""
        # Нормализация target/mode
        t = self._resolve_target(target)
        try:
            m = LookMode(mode) if isinstance(mode, str) else mode
        except ValueError:
            return LookResult(
                success=False, target=t.value, mode=str(mode),
                error=f"Неизвестный mode='{mode}'. Допустимо: "
                      f"{', '.join(x.value for x in LookMode)}",
            )

        # Делаем capture
        try:
            capture = self._capture(
                target=t, path=path, bbox=bbox, monitor=monitor,
                device_hint=device_hint, target_device_id=target_device_id,
                full_page=full_page,
            )
        except Exception as e:
            return LookResult(
                success=False, target=t.value, mode=m.value,
                error=f"Capture failed: {e}",
            )

        source = capture if isinstance(capture, _VisionSource) else None
        raw_png = source.data if source else capture
        scope = source.scope if source else self._capture_scope(t, path, bbox, monitor, full_page)
        if not raw_png:
            return LookResult(
                success=False, target=t.value, mode=m.value,
                error="Пустой результат захвата",
            )

        # Ресайз + encode под режим
        data, w, h, orig_w, orig_h = _resize_and_encode(raw_png, m)

        # Сохраняем файл
        saved_path = self._save(data, target=t, mode=m, subdir=subdir, label=label)
        save_failed = m == LookMode.SAVE and not saved_path

        result = LookResult(
            success=not save_failed,
            path=saved_path,
            width=w, height=h,
            orig_width=orig_w, orig_height=orig_h,
            target=t.value, mode=m.value,
            error="Не удалось сохранить снимок" if save_failed else "",
        )

        # Для SAVE — на этом всё, без LLM
        if m == LookMode.SAVE:
            return result

        try:
            previous = (self._remember_snapshot(scope, saved_path, data, path_before)
                        if m == LookMode.COMPARE else None)
            if source is None:
                source = (_VisionSource.from_path(path, scope=scope, data=raw_png)
                          if t == LookTarget.FILE else _VisionSource(raw_png, scope))
            self._analyze(result, source=source, mode=m, question=question,
                          before_path=path_before, previous=previous)
        except Exception as e:
            log.warn("smart_look", f"Vision analyze failed: {e}")
            result.extra["vision_error"] = str(e)

        return result

    def cleanup(self, subdir: str = "_screenshots") -> int:
        """Удалить старые файлы из subdir. Возвращает сколько удалено."""
        d = self.data_root / subdir
        if not d.exists():
            return 0
        files = sorted(d.glob("look_*.*"), key=lambda p: p.stat().st_mtime)
        excess = len(files) - self.RETENTION
        if excess <= 0:
            return 0
        removed = 0
        for f in files[:excess]:
            try:
                f.unlink()
                removed += 1
            except Exception:
                pass
        return removed

    # ─── Target resolution ────────────────────

    def _resolve_target(self, target: Optional[str]) -> LookTarget:
        if target:
            try:
                return LookTarget(target)
            except ValueError:
                pass
        # Auto-detect: device → browser → desktop
        if self.tm is not None:
            try:
                # Если relay подключён и есть online-устройства → device
                if self._has_online_device():
                    return LookTarget.DEVICE
            except Exception:
                pass
        return LookTarget.DESKTOP

    def _has_online_device(self) -> bool:
        if self.tm is None:
            return False
        try:
            res = self.tm.call("plugin:relay_connect", action="list_satellites")
            if isinstance(res, dict) and res.get("success"):
                sats = res.get("satellites") or []
                return any(s.get("online") for s in sats)
        except Exception:
            return False
        return False

    def _remember_snapshot(self, scope, saved_path, data, path_before):
        explicit = Path(path_before).absolute() if path_before else None
        with self._snapshot_lock:
            if explicit is None:
                previous = self._last_snapshot.get(scope)
            else:
                previous = next((item for item in self._last_snapshot.values()
                                 if Path(item.path).absolute() == explicit), None)
            if saved_path:
                self._last_snapshot.pop(scope, None)
                self._last_snapshot[scope] = _Snapshot(saved_path, scope, sha256_bytes(data))
                if len(self._last_snapshot) > self.RETENTION:
                    self._last_snapshot.pop(next(iter(self._last_snapshot)))
        return previous

    def _capture_scope(self, target, path, bbox, monitor, full_page):
        if target == LookTarget.FILE:
            return target.value, str(Path(path).absolute()) if path else None
        if target == LookTarget.DESKTOP:
            return target.value, monitor, tuple(bbox or ())
        if target == LookTarget.BROWSER:
            return target.value, full_page
        return (target.value,)

    # ─── Capture: ЧТО снимаем ─────────────────

    def _capture(self, *, target: LookTarget, path: str = None,
                 bbox: List[int] = None, monitor: int = 1,
                 device_hint: str = None, target_device_id: str = None,
                 full_page: bool = False) -> bytes | _VisionSource:
        """Вернуть кадр с происхождением, если его подтверждает захват."""
        if target == LookTarget.FILE:
            return self._capture_file(path)
        if target == LookTarget.DESKTOP:
            return self._capture_desktop(bbox=bbox, monitor=monitor)
        if target == LookTarget.DEVICE:
            return self._capture_device(device_hint=device_hint,
                                        target_device_id=target_device_id)
        if target == LookTarget.BROWSER:
            return self._capture_browser(full_page=full_page)
        if target == LookTarget.GUI_SELF:
            return self._capture_gui_self()
        raise ValueError(f"Unsupported target: {target}")

    def _capture_file(self, path: str) -> bytes:
        if not path:
            raise ValueError("target=file требует path")
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Файл не найден: {path}")
        return p.read_bytes()

    def _capture_desktop(self, *, bbox: List[int] = None, monitor: int = 1) -> bytes:
        """mss → PIL.ImageGrab fallback."""
        # mss
        try:
            import mss
            with mss.mss() as sct:
                if bbox and len(bbox) == 4:
                    x, y, w, h = bbox
                    region = {"left": x, "top": y, "width": w, "height": h}
                else:
                    monitors = sct.monitors
                    mi = monitor if 0 <= monitor < len(monitors) else 1
                    region = monitors[mi]
                shot = sct.grab(region)
                from PIL import Image
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                buf = _io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                return buf.getvalue()
        except Exception as e_mss:
            log.log("smart_look", f"mss failed ({e_mss}), trying ImageGrab")

        # PIL.ImageGrab fallback
        try:
            from PIL import ImageGrab
            if bbox and len(bbox) == 4:
                x, y, w, h = bbox
                img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
            else:
                img = ImageGrab.grab(all_screens=(monitor == 0))
            buf = _io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
        except Exception as e:
            raise RuntimeError(f"Desktop capture failed: {e}")

    def _capture_device(self, *, device_hint: str = None,
                        target_device_id: str = None) -> _VisionSource:
        """Запрос скриншота с удалённого устройства через relay_connect."""
        if self.tm is None:
            raise RuntimeError("ToolsManager не подключён — target=device недоступен")
        kwargs = {"skip_vision": True}
        if device_hint:
            kwargs["device_hint"] = device_hint
        if target_device_id:
            kwargs["target_device_id"] = target_device_id
        res = self.tm.call("plugin:relay_connect", action="device_screenshot", **kwargs)
        if not isinstance(res, dict) or not res.get("success"):
            err = (res or {}).get("error", "unknown") if isinstance(res, dict) else "bad result"
            raise RuntimeError(f"Device screenshot failed: {err}")
        shot_path = res.get("screenshot_path", "")
        if not shot_path:
            raise RuntimeError("relay вернул пустой screenshot_path")
        device_id = res.get("device_id")
        if not isinstance(device_id, str) or not device_id.strip():
            raise RuntimeError("relay вернул снимок без устройства")
        if target_device_id and device_id != target_device_id.strip():
            raise RuntimeError("relay вернул снимок другого устройства")
        return _VisionSource.from_path(shot_path, scope=(LookTarget.DEVICE.value, device_id))

    def _capture_browser(self, *, full_page: bool = False) -> bytes:
        """Скриншот активной Playwright-страницы через plugin:web_browser."""
        if self.tm is None:
            raise RuntimeError("ToolsManager не подключён — target=browser недоступен")
        res = self.tm.call("plugin:web_browser", action="screenshot",
                           full_page=bool(full_page))
        if not isinstance(res, dict) or not res.get("success"):
            err = (res or {}).get("error", "unknown") if isinstance(res, dict) else "bad result"
            raise RuntimeError(f"Browser screenshot failed: {err}")
        shot_path = res.get("path") or res.get("screenshot_path")
        if shot_path and Path(shot_path).exists():
            return Path(shot_path).read_bytes()
        b64 = res.get("image_base64") or res.get("base64")
        if b64:
            return _b64.b64decode(b64)
        raise RuntimeError("Browser screenshot: нет пути и нет base64")

    def _capture_gui_self(self) -> bytes:
        """Скрин Коановского GUI (http://localhost:3000) через headless Playwright."""
        # Используем тот же web_browser plugin, но открываем свой GUI в скрытом режиме.
        # Упрощённая реализация: если tools_manager умеет — делегируем,
        # иначе fallback на desktop (монитор где запущен GUI).
        if self.tm is None:
            return self._capture_desktop(monitor=1)
        try:
            # Открываем GUI в headless-сессии (если ещё нет — navigate)
            self.tm.call("plugin:web_browser", action="navigate",
                         url="http://localhost:3000", headless=True)
            return self._capture_browser(full_page=True)
        except Exception:
            # Fallback — локальный desktop
            return self._capture_desktop(monitor=1)

    # ─── Save ─────────────────────────────────

    def _save(self, data: bytes, *, target: LookTarget, mode: LookMode,
              subdir: str, label: str = None) -> str:
        """Сохранить файл в data/<subdir>; SAVE публикует готовый PNG по уникальному пути."""
        d = self.data_root / subdir
        d.mkdir(parents=True, exist_ok=True)
        ts = _time.strftime("%Y%m%d_%H%M%S")
        if mode in (LookMode.COMPARE, LookMode.SAVE):
            ts += "_" + uuid4().hex
        ext = _MODE_PARAMS[mode]["ext"]
        safe_label = ("_" + label) if label else ""
        fn = f"look_{target.value}_{mode.value}{safe_label}_{ts}.{ext}"
        p = d / fn
        try:
            if mode == LookMode.SAVE:
                atomic_write(d.resolve() / fn, data, roots=(d,))
            else:
                p.write_bytes(data)
        except Exception as e:
            log.warn("smart_look", f"Save failed: {e}")
            return ""
        # Ретеншн (ограничиваем только скриншоты look_*)
        try:
            files = sorted(d.glob("look_*.*"), key=lambda x: x.stat().st_mtime)
            excess = len(files) - self.RETENTION
            if excess > 0:
                for old in files[:excess]:
                    try:
                        old.unlink()
                    except Exception:
                        pass
        except Exception:
            pass
        return str(p)

    # ─── Analyze: LLM-часть ───────────────────

    def _analyze(self, result: LookResult, *, source: _VisionSource, mode: LookMode,
                 question: str = None, before_path: str = None,
                 previous: _Snapshot = None) -> None:
        """Заполнить описание и координаты в пространстве исходного кадра."""
        if self.vd is None:
            result.extra["vision_error"] = "VisionDescriber не подключён"
            return

        if mode == LookMode.COMPARE:
            self._analyze_compare(result, after=source, before_path=before_path,
                                  previous=previous, question=question)
            return

        meta = self.vd.describe(
            _source=source,
            mode=self._map_vision_mode(mode),
            return_meta=True,
            user_prompt=question,
            max_dim=_MODE_PARAMS[mode]["max_dim"],
        )
        if isinstance(meta, dict):
            result.description = meta.get("text", "") or ""
            if mode == LookMode.LOCATE:
                result.bboxes = meta.get("bboxes") or []
        else:
            result.description = str(meta or "")

    def _analyze_compare(self, result: LookResult, *, after: _VisionSource,
                         before_path: str = None, previous: _Snapshot = None,
                         question: str = None) -> None:
        """Передать два источника шлюзу в порядке before, after."""
        max_dim = _MODE_PARAMS[LookMode.COMPARE]["max_dim"]
        if not before_path and previous is None:
            result.extra["compare_note"] = "Нет предыдущего снимка — первый вызов"
            meta = self.vd.describe(
                _source=after,
                mode=VisionMode.BRIEF,
                return_meta=True,
                user_prompt=question,
                max_dim=max_dim,
            )
            if isinstance(meta, dict):
                result.description = meta.get("text", "")
            return

        # A saved snapshot retains its capture scope. An explicit local FILE
        # request admits its own files; other origins need a matching snapshot.
        if ((previous is not None and previous.scope != after.scope)
                or (previous is None and after.scope[0] != LookTarget.FILE.value)):
            result.extra["compare_error"] = "Недопустимый источник предыдущего снимка"
            return
        try:
            before = previous.read() if previous else _VisionSource.from_path(before_path)
        except (OSError, ValueError):
            result.extra["compare_error"] = "Недоступен предыдущий снимок"
            return

        value = self.vd._compare(before=before, after=after, question=question, max_dim=max_dim)
        if value:
            result.changed = value["changed"]
            result.description = value["summary"]

    def _map_vision_mode(self, mode: LookMode):
        """LookMode → VisionMode."""
        return {
            LookMode.GLANCE: VisionMode.BRIEF,
            LookMode.READ:   VisionMode.STANDARD,
            LookMode.LOCATE: VisionMode.LOCATE,
        }.get(mode, VisionMode.STANDARD)
