"""
SmartLook — единый фасад для всех визуальных задач агента.

Один инструмент `look` с семантическими режимами вместо 7+ разрозненных
(screen_look / device_screenshot / describe_image / screenshot / …).

Режимы (mode) — ЗАЧЕМ смотрим:
  COMPARE — изменилось ли (multi-image, ~480px)
  GLANCE  — быстро понять что на экране (~480px, BRIEF prompt)
  READ    — разобраться подробно (~1024px, STANDARD prompt)
  LOCATE  — координаты элементов (native, LOCATE prompt)
  SAVE    — просто сохранить файл без LLM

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
from typing import Optional, List, Dict, Tuple, Any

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
        from PIL import Image
    except Exception:
        # Нет PIL — сохраняем как есть
        return raw_png, 0, 0, 0, 0

    try:
        img = Image.open(_io.BytesIO(raw_png))
    except Exception:
        return raw_png, 0, 0, 0, 0

    orig_w, orig_h = img.size
    params = _MODE_PARAMS[mode]
    max_dim = params["max_dim"]

    if max_dim and (orig_w > max_dim or orig_h > max_dim):
        ratio = min(max_dim / orig_w, max_dim / orig_h)
        new_w, new_h = int(orig_w * ratio), int(orig_h * ratio)
        img = img.resize((new_w, new_h), Image.LANCZOS)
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

class SmartLook:
    """Единый сервис просмотра: capture + vision в одной точке."""

    # Сколько файлов держать в subdir перед удалением
    RETENTION = 200

    def __init__(self, *, data_root: str, vision_describer=None, tools_manager=None):
        self.data_root = Path(data_root)
        self.vd = vision_describer
        self.tm = tools_manager  # нужен для вызовов plugin:relay_connect, plugin:web_browser
        # Кэш последних снимков по (target, device_hint) — для implicit compare
        self._last_snapshot: Dict[str, str] = {}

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

        # Для COMPARE нужна "before" картинка
        if m == LookMode.COMPARE:
            key = self._cache_key(t, device_hint, target_device_id)
            before_path = path_before or self._last_snapshot.get(key)

        # Делаем capture
        try:
            raw_png = self._capture(
                target=t, path=path, bbox=bbox, monitor=monitor,
                device_hint=device_hint, target_device_id=target_device_id,
                full_page=full_page,
            )
        except Exception as e:
            return LookResult(
                success=False, target=t.value, mode=m.value,
                error=f"Capture failed: {e}",
            )

        if not raw_png:
            return LookResult(
                success=False, target=t.value, mode=m.value,
                error="Пустой результат захвата",
            )

        # Ресайз + encode под режим
        data, w, h, orig_w, orig_h = _resize_and_encode(raw_png, m)

        # Сохраняем файл
        saved_path = self._save(data, target=t, mode=m, subdir=subdir, label=label)

        result = LookResult(
            success=True,
            path=saved_path,
            width=w, height=h,
            orig_width=orig_w, orig_height=orig_h,
            target=t.value, mode=m.value,
        )

        # Для COMPARE запоминаем текущий снимок для следующего вызова
        if m == LookMode.COMPARE:
            key = self._cache_key(t, device_hint, target_device_id)
            self._last_snapshot[key] = saved_path

        # Для SAVE — на этом всё, без LLM
        if m == LookMode.SAVE:
            return result

        # LLM-анализ
        try:
            self._analyze(result, data=data, mode=m, question=question,
                          before_path=before_path if m == LookMode.COMPARE else None)  # type: ignore[arg-type]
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

    def _cache_key(self, t: LookTarget, device_hint: str, target_device_id: str) -> str:
        return f"{t.value}:{target_device_id or device_hint or ''}"

    # ─── Capture: ЧТО снимаем ─────────────────

    def _capture(self, *, target: LookTarget, path: str = None,
                 bbox: List[int] = None, monitor: int = 1,
                 device_hint: str = None, target_device_id: str = None,
                 full_page: bool = False) -> bytes:
        """Вернуть PNG-байты захваченного изображения."""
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
                        target_device_id: str = None) -> bytes:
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
        return Path(shot_path).read_bytes()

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
        """Сохранить байты в data/<subdir>/look_<target>_<mode>_<ts>.<ext>."""
        d = self.data_root / subdir
        d.mkdir(parents=True, exist_ok=True)
        ts = _time.strftime("%Y%m%d_%H%M%S")
        ext = _MODE_PARAMS[mode]["ext"]
        safe_label = ("_" + label) if label else ""
        fn = f"look_{target.value}_{mode.value}{safe_label}_{ts}.{ext}"
        p = d / fn
        try:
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

    def _analyze(self, result: LookResult, *, data: bytes, mode: LookMode,
                 question: str = None, before_path: str = None) -> None:
        """Заполнить result.description / result.changed / result.bboxes."""
        if self.vd is None:
            result.extra["vision_error"] = "VisionDescriber не подключён"
            return

        b64 = _b64.b64encode(data).decode()

        if mode == LookMode.COMPARE:
            self._analyze_compare(result, b64_after=b64, before_path=before_path,
                                  question=question)
            return

        # Single-image режимы
        vision_mode = self._map_vision_mode(mode)
        meta = self.vd.describe(
            image_base64=b64,
            mode=vision_mode,
            return_meta=True,
            user_prompt=question,
        )
        if isinstance(meta, dict):
            result.description = meta.get("text", "") or ""
            if mode == LookMode.LOCATE:
                bboxes = meta.get("bboxes") or []
                # VisionDescriber масштабирует bbox к размеру переданной картинки.
                # Если smart_look сам сделал downscale (max_dim < orig), bbox
                # приходят в координатах downscaled, а не native — поднимаем их
                # обратно в native-пространство устройства/экрана.
                if (result.orig_width and result.width
                        and result.width != result.orig_width):
                    sx = result.orig_width / result.width
                    sy = result.orig_height / result.height if result.height else sx
                    bboxes = [
                        (int(x1 * sx), int(y1 * sy),
                         int(x2 * sx), int(y2 * sy))
                        for (x1, y1, x2, y2) in bboxes
                    ]
                result.bboxes = bboxes
        else:
            result.description = str(meta or "")

    def _analyze_compare(self, result: LookResult, *, b64_after: str,
                         before_path: str = None, question: str = None) -> None:
        """Multi-image сравнение. Возвращает changed + summary."""
        if not before_path or not Path(before_path).exists():
            # Первый вызов — нечего сравнивать, делаем glance
            result.changed = None
            result.extra["compare_note"] = "Нет предыдущего снимка — первый вызов"
            # Всё равно даём краткое описание
            from vision_describer import VisionMode
            meta = self.vd.describe(
                image_base64=b64_after,
                mode=VisionMode.BRIEF,
                return_meta=True,
                user_prompt=question,
            )
            if isinstance(meta, dict):
                result.description = meta.get("text", "")
            return

        try:
            b64_before = _b64.b64encode(Path(before_path).read_bytes()).decode()
        except Exception as e:
            result.extra["compare_error"] = f"Не удалось прочитать before: {e}"
            result.changed = None
            return

        prompt = question or (
            "Сравни два изображения. Первое — ДО, второе — ПОСЛЕ. "
            "Ответь в формате:\n"
            "CHANGED: yes | no\n"
            "SUMMARY: <одно предложение что изменилось, или 'без изменений'>"
        )
        system = (
            "Ты — система визуального сравнения. Сравнивай два изображения "
            "и отвечай строго в заданном формате. Будь лаконичен."
        )

        text = ""
        try:
            text = self.vd.describe_many(
                images_b64=[b64_before, b64_after],
                prompt=prompt,
                system=system,
            )
        except AttributeError:
            # describe_many ещё не добавлен — fallback на прямой вызов провайдера
            text = self._compare_via_provider(b64_before, b64_after, prompt, system)
        except Exception as e:
            log.warn("smart_look", f"compare failed: {e} — fallback на две brief")
            text = self._compare_fallback(b64_before, b64_after)

        if not text:
            result.changed = None
            result.description = ""
            return

        # Парсим CHANGED: yes/no
        changed = None
        summary = text
        for line in text.splitlines():
            s = line.strip().lower()
            if s.startswith("changed:"):
                val = s.split(":", 1)[1].strip()
                changed = val.startswith(("y", "д", "1", "true"))
            elif s.startswith("summary:"):
                summary = line.split(":", 1)[1].strip()
        # Если в ответе нет CHANGED — эвристика по ключевым словам
        if changed is None:
            t = text.lower()
            no_change_markers = ("без изменений", "no change", "identical",
                                 "идентичны", "то же самое")
            changed = not any(m in t for m in no_change_markers)

        result.changed = changed
        result.description = summary

    def _compare_via_provider(self, b64a: str, b64b: str, prompt: str,
                              system: str) -> str:
        """Прямой вызов provider.generate_sync(images=[a,b]) — fallback
        если у VisionDescriber нет describe_many()."""
        if self.vd is None or not getattr(self.vd, "_get_vision_provider", None):
            return ""
        info = self.vd._get_vision_provider()
        if not info:
            return ""
        provider, _model, _compat = info
        try:
            res = provider.generate_sync(prompt=prompt, system=system,
                                         images=[b64a, b64b])
            return (res.get("response", "") if isinstance(res, dict) else str(res)).strip()
        except Exception as e:
            log.warn("smart_look", f"provider multi-image failed: {e}")
            return ""

    def _compare_fallback(self, b64a: str, b64b: str) -> str:
        """Последняя линия обороны: две последовательные BRIEF + эвристика."""
        from vision_describer import VisionMode
        try:
            da = self.vd.describe(image_base64=b64a, mode=VisionMode.BRIEF) or ""
            db = self.vd.describe(image_base64=b64b, mode=VisionMode.BRIEF) or ""
        except Exception:
            return ""
        if not da or not db:
            return ""
        changed = "yes" if da.strip().lower() != db.strip().lower() else "no"
        return f"CHANGED: {changed}\nSUMMARY: ДО: {da[:150]} | ПОСЛЕ: {db[:150]}"

    def _map_vision_mode(self, mode: LookMode):
        """LookMode → VisionMode."""
        from vision_describer import VisionMode
        return {
            LookMode.GLANCE: VisionMode.BRIEF,
            LookMode.READ:   VisionMode.STANDARD,
            LookMode.LOCATE: VisionMode.LOCATE,
        }.get(mode, VisionMode.STANDARD)
