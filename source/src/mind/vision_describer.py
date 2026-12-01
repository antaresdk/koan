"""
VisionDescriber — универсальная система описания изображений через vision LLM.

Любой скриншот или картинка в системе Koan должна обрабатываться
распознаванием до деталей. Это единый сервис для всех компонентов:
  - resource_connector: скриншоты при проверке сайтов
  - self_review: скриншоты GUI и терминала
  - digest: скриншоты из ресурсов
  - agent: скриншоты при выполнении задач
  - chat: изображения от пользователя

Использование:
    vd = VisionDescriber(get_vision_provider=lambda: (provider, model, compat))
    desc = vd.describe(image_path="data/_digest/shot.png")
    contexts = vd.describe_screenshots(screenshots)
"""

import base64 as _b64
import io as _io
import re as _re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional, Callable, List, Dict, Tuple
from uuid import uuid4

from logger import log
from mind.autonomy.background_budget import FREE, limits
from mind.block_refs import digest


class VisionMode(str, Enum):
    """Режимы распознавания изображений через vision LLM.

    Разные режимы дают разный trade-off между скоростью и детализацией:
      BRIEF     — 1-2 фразы, ~2-3с
      STANDARD  — общее описание, ~3-5с (default)
      DETAILED  — весь видимый текст + структура, ~8-15с
      LOCATE    — только bbox/координаты объектов, ~5-10с
      FULL      — описание + координаты + детали, ~15-30с
    """
    BRIEF = "brief"
    STANDARD = "standard"
    DETAILED = "detailed"
    LOCATE = "locate"
    FULL = "full"

# ── Максимальный размер изображения для vision LLM ──
# Уменьшение разрешения кратно сокращает prompt tokens:
#   1920×1080 → 2063 tok, prompt eval ~6.4s
#    960×540  →  533 tok, prompt eval ~0.5s  (12x быстрее)
#    480×270  →  143 tok, prompt eval ~0.09s (70x быстрее)
# 1024 — хороший баланс качества и скорости
MAX_IMAGE_DIMENSION = 1024

_UNSET = object()


# ── Промпты по режимам ──
# Координаты просим в формате [x1,y1,x2,y2] в пикселях ОРИГИНАЛА изображения
# (важно: не нормализованные, не после downscale). В downscale_b64 передаём
# оригинальные размеры, но модели говорим что картинка 1024px —
# поэтому возвращаем нормализованные к max_dim и пересчитываем обратно.

_BBOX_HINT = (
    "Координаты ВСЕГДА в формате [x1,y1,x2,y2] в пикселях "
    "(левый-верхний и правый-нижний угол bbox). "
    "Система координат: (0,0) — левый верх изображения."
)

DESCRIBE_PROMPTS: dict[VisionMode, str] = {
    VisionMode.BRIEF: (
        "Ты — система визуального распознавания. Опиши изображение ОДНИМ-ДВУМЯ "
        "короткими предложениями на русском. Что за экран/окно/сайт, основная "
        "суть. Без перечисления деталей."
    ),
    VisionMode.STANDARD: """\
Ты — система визуального распознавания. Опиши ПОДРОБНО что видно на изображении.

ПРАВИЛА:
- Опиши ВСЕ видимые элементы: тексты, кнопки, заголовки, названия, имена
- Если это интерфейс — расположение элементов, какие разделы, меню, панели видны
- Если это чат/мессенджер — перечисли видимые чаты, имена собеседников, \
последние сообщения, количество непрочитанных
- Если это почта — количество писем, отправители, темы, непрочитанные
- Если это сайт — заголовок, навигация, основной контент, боковые панели
- Если это терминал/код — команды, вывод, ошибки, имена файлов
- Если это форма входа — какие поля видны, кнопки, логотип сервиса
- НЕ пиши абстрактно ("виден интерфейс", "рабочее пространство")
- Пиши КОНКРЕТНО что видно: названия, тексты, числа, имена
- Ответ — 2-5 предложений на русском языке, максимально информативных""",
    VisionMode.DETAILED: """\
Ты — система визуального распознавания. Извлеки из изображения МАКСИМУМ информации.

ВЫДАЙ СТРУКТУРИРОВАННО:
1. ТИП экрана/окна/страницы (одной строкой)
2. ЗАГОЛОВОК / TITLE (если есть)
3. ВИДИМЫЙ ТЕКСТ — ВСЁ что можно прочесть, дословно. Включая:
   - Содержимое чатов/сообщений/писем построчно
   - Код, команды, логи — как есть с переносами
   - Пункты меню, табы, ссылки
   - Уведомления, счётчики непрочитанного
4. ИНТЕРАКТИВНЫЕ ЭЛЕМЕНТЫ — список кнопок/полей/чекбоксов с их надписями
5. СОСТОЯНИЕ — что выделено, что активно, ошибки, прогресс-бары
6. ЗАМЕЧАНИЯ — необычное, overlay, модалки, попапы

Пиши на русском. Текст в изображении переводить НЕ нужно — давай как есть.""",
    VisionMode.LOCATE: f"""\
Ты — система визуальной локализации объектов. Найди на изображении интерактивные \
элементы и укажи их КООРДИНАТЫ.

ВЕРНИ СПИСОК в формате JSON (только JSON, без пояснений):
[
  {{"label": "краткое описание элемента", "type": "button|input|checkbox|link|icon|text|image",\
 "bbox": [x1,y1,x2,y2], "text": "видимая надпись"}},
  ...
]

{_BBOX_HINT}

ВКЛЮЧАЙ: кнопки, поля ввода, ссылки, чекбоксы, иконки, табы, основные текстовые блоки.
НЕ ВКЛЮЧАЙ: декоративные элементы, фоны.
Если объектов много — выбирай 5-15 самых важных.""",
    VisionMode.FULL: f"""\
Ты — система визуального распознавания. Верни ПОЛНЫЙ анализ изображения в JSON.

ФОРМАТ (только JSON, без пояснений):
{{
  "summary": "1-2 предложения — общее описание",
  "type": "тип экрана (chat|mail|browser|terminal|form|other)",
  "title": "заголовок окна/страницы если есть",
  "text": "весь видимый текст дословно",
  "state": "что активно, выделено, ошибки, прогресс",
  "objects": [
    {{"label": "...", "type": "button|input|checkbox|link|icon|text|image",
      "bbox": [x1,y1,x2,y2], "text": "надпись"}}
  ]
}}

{_BBOX_HINT}
В objects — 5-15 самых важных интерактивных элементов.""",
}

# Legacy: использовался как DESCRIBE_SYSTEM до введения VisionMode
DESCRIBE_SYSTEM = DESCRIBE_PROMPTS[VisionMode.STANDARD]


# ── Парсер bbox из ответов vision LLM ──

_BBOX_JSON_RE = _re.compile(
    r'"bbox"\s*:\s*\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]'
)
_BBOX_PLAIN_RE = _re.compile(
    r'\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]'
)


def parse_bboxes(text: str,
                 *,
                 source_w: int = MAX_IMAGE_DIMENSION,
                 source_h: int = MAX_IMAGE_DIMENSION,
                 target_w: Optional[int] = None,
                 target_h: Optional[int] = None) -> List[Tuple[int, int, int, int]]:
    """Извлечь список bbox [(x1,y1,x2,y2), ...] из ответа vision LLM.

    Парсит:
      - JSON поля "bbox": [x1,y1,x2,y2]
      - Одиночные строки [x1,y1,x2,y2] (как fallback)

    Если заданы target_w/h, координаты пересчитываются из пространства
    source (то, что видела модель после downscale) в target (оригинал).
    """
    boxes: List[Tuple[int, int, int, int]] = []
    seen = set()
    for m in _BBOX_JSON_RE.finditer(text):
        b = tuple(int(v) for v in m.groups())
        if b not in seen:
            seen.add(b)
            boxes.append(b)  # type: ignore[arg-type]
    if not boxes:
        for m in _BBOX_PLAIN_RE.finditer(text):
            b = tuple(int(v) for v in m.groups())
            if b not in seen:
                seen.add(b)
                boxes.append(b)  # type: ignore[arg-type]
    if target_w and target_h and source_w and source_h and boxes:
        sx = target_w / source_w
        sy = target_h / source_h
        boxes = [(int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy))
                 for (x1, y1, x2, y2) in boxes]
    return boxes


def bbox_center(box: Tuple[int, int, int, int]) -> Tuple[int, int]:
    """Центр bbox — удобно для click_xy."""
    x1, y1, x2, y2 = box
    return ((x1 + x2) // 2, (y1 + y2) // 2)


def _image_size(b64: str) -> Tuple[int, int]:
    """Вернуть (width, height) изображения из base64."""
    try:
        from mind.recorder.frames import derived_frame
        img = derived_frame(_b64.b64decode(b64))
        return img.size
    except Exception:
        return (0, 0)


def downscale_b64(b64: str, max_dim: int = MAX_IMAGE_DIMENSION) -> str:
    """Уменьшить base64-изображение если оно больше max_dim.

    Это КРИТИЧЕСКАЯ оптимизация:
    qwen3.5:9b тратит ~6.4s на prompt eval для 1920×1080 (2063 tokens),
    но всего ~0.5s для 960×540 (533 tokens). Качество описания при этом
    остаётся высоким — модель отлично читает текст с 1024px.

    Returns:
        base64-строка уменьшенного (или исходного) изображения.
    """
    try:
        from mind.recorder.frames import derived_frame
        from PIL import Image
        raw = _b64.b64decode(b64)
        descriptor = derived_frame(raw)
        img = descriptor.view()
        w, h = img.size
        if w <= max_dim and h <= max_dim:
            return b64  # уже маленькое
        # Пропорциональное уменьшение
        ratio = min(max_dim / w, max_dim / h)
        new_w, new_h = int(w * ratio), int(h * ratio)
        img = descriptor.view(spec={"size": (new_w, new_h), "resample": Image.LANCZOS})
        buf = _io.BytesIO()
        # JPEG значительно компактнее PNG — меньше tokens для vision LLM
        if img.mode == 'RGBA':
            img = img.convert('RGB')
        img.save(buf, format="JPEG", quality=85)
        result = _b64.b64encode(buf.getvalue()).decode()
        log.log("vision_describer",
                f"Downscaled {w}×{h} → {new_w}×{new_h} "
                f"({len(b64)//1024}KB → {len(result)//1024}KB)")
        return result
    except Exception as e:
        log.warn("vision_describer", f"Downscale failed: {e}")
        return b64  # возвращаем как есть


@dataclass(frozen=True)
class _VisionSource:
    data: bytes
    scope: tuple
    path: Optional[Path] = None
    resolved: Optional[Path] = None

    @classmethod
    def from_path(cls, path, *, scope=("file",), data=None):
        original = Path(path).absolute()
        resolved = original.resolve(strict=True)
        if not resolved.is_file():
            raise ValueError("invalid_image_path")
        return cls(resolved.read_bytes() if data is None else data, scope, original, resolved)

    def current(self):
        return self.path is None or (
            self.path.resolve(strict=True) == self.resolved
            and self.path.is_file()
            and self.path.read_bytes() == self.data
        )


class VisionDescriber:
    """Описание кадра через задачи шлюза с поздним выбором модели."""

    MAX_DESCRIPTION_LENGTH = 1500

    def __init__(self, get_vision_provider: Callable = None, *, get_settings=None, data_root=None):
        self._get_vision_provider = get_vision_provider
        self._get_settings = get_settings
        self._data_root = data_root

    def _background_limits(self):
        return limits(self._get_settings() if self._get_settings else None)

    def wire(self, *, get_vision_provider=_UNSET):
        """Refresh late-bound dependencies after the owning runtime is wired."""
        if get_vision_provider is not _UNSET:
            self._get_vision_provider = get_vision_provider
        return self

    def _selection(self):
        from mind.model_gateway import ModelSelection

        if self._get_vision_provider is None:
            return None
        info = self._get_vision_provider()
        if not info:
            return None
        provider, model, _compat = info
        if getattr(provider, "provider_type", None) != "ollama":
            return "local_only"
        return ModelSelection(
            provider,
            {"endpoint": provider.base_url, "model": provider.model,
             "keepalive": provider.keepalive},
            options=provider.options, kind="ollama", model_name=model,
            hourly_limit=self._background_limits()[FREE],
        )

    def _ask(self, task, sources, params, *, contour, purpose):
        try:
            from mind import model_gateway
        except ImportError:
            return None, {}
        images = tuple(model_gateway.ImageInput(source.data) for source in sources)

        def admit(requested):
            if requested != images:
                return "source_changed"
            try:
                if not all(source.current() for source in sources):
                    return "source_changed"
            except OSError:
                return "source_changed"
            return None

        context = model_gateway.GatewayContext(
            gateway=model_gateway.gateway_for(self._data_root), contour=contour, device="local",
            scope=digest([source.scope for source in sources]), purpose=purpose,
            resolve=self._selection, admit=admit, local_only=True,
            settings=lambda: {"vision_background_budget": self._background_limits()},
        )
        result = model_gateway.ask(task, {
            "item_id": uuid4().hex, "context": context, "images": images, "params": params,
        })
        if result["status"] == "accepted" and model_gateway.can_apply(result, context):
            return result["value"], result["usage"]
        return None, {}

    def describe(self, *,
                 image_path: str = None,
                 image_base64: str = None,
                 mode: VisionMode = VisionMode.STANDARD,
                 return_meta: bool = False,
                 user_prompt: str = None,
                 max_dim: int = None,
                 _source: _VisionSource = None):
        """Вернуть описание или метаданные с bbox в координатах исходного кадра."""
        mode = VisionMode(mode)
        empty = dict(text="", bboxes=[], orig_size=(0, 0), mode=mode.value, usage={})
        try:
            source = _source
            if source is None and image_base64:
                source = _VisionSource(_b64.b64decode(image_base64, validate=True), ("base64",))
            elif source is None and image_path:
                source = _VisionSource.from_path(image_path)
        except (OSError, ValueError, TypeError):
            source = None
        if source is None:
            return empty if return_meta else ""

        params = {"mode": mode.value}
        if user_prompt:
            params["question"] = user_prompt
        if max_dim:
            params["max_dim"] = max_dim
        value, usage = self._ask("vision.describe@1", (source,), params,
                                 contour="vision", purpose="description")
        if not value:
            return empty if return_meta else ""
        if not return_meta:
            return value["text"][:self.MAX_DESCRIPTION_LENGTH]

        counters = {key: usage.get(name) for key, name in (
            ("prompt_tokens", "reported_input"), ("completion_tokens", "reported_output"),
        ) if type(usage.get(name)) is int}
        if len(counters) == 2:
            counters["total_tokens"] = sum(counters.values())
        return dict(text=value["text"], bboxes=[tuple(box) for box in value["bboxes"]],
                    orig_size=tuple(value["orig_size"]), mode=value["mode"], usage=counters)

    def describe_many(self, *,
                      images_b64: List[str],
                      prompt: str,
                      system: str = None,
                      max_dim: int = None) -> str:
        """Описать упорядоченный пакет изображений одним запросом."""
        try:
            sources = tuple(_VisionSource(_b64.b64decode(b, validate=True), ("base64",))
                            for b in images_b64 or ())
        except (ValueError, TypeError):
            return ""
        if not sources:
            return ""
        question = f"{system}\n\n{prompt}" if system else prompt
        params = {"question": question}
        if max_dim:
            params["max_dim"] = max_dim
        value, _ = self._ask("vision.describe_many@1", sources, params,
                             contour="vision", purpose="description")
        return value["text"] if value else ""


    def _compare(self, *, before, after, question=None, max_dim=None):
        params = {}
        if question:
            params["question"] = question
        if max_dim:
            params["max_dim"] = max_dim
        value, _ = self._ask("look.compare@1", (before, after), params,
                             contour="look", purpose="compare")
        return value


    def describe_screenshots(self, screenshots: list) -> List[Dict]:
        """Описать список скриншотов и вернуть контексты.

        Принимает список скриншотов в любом формате:
          - dict: {"path": ..., "base64": ..., "label": ...}
          - str: путь к файлу

        Возвращает список контекстов для feed entry:
          [{"type": "screenshot", "ref": path, "title": description}, ...]
        """
        contexts = []
        for shot in screenshots:
            if isinstance(shot, dict):
                path = shot.get("path", "")
                b64 = shot.get("base64")
                label = shot.get("label", "")
            else:
                path = str(shot)
                b64 = None
                label = ""

            desc = self.describe(
                image_path=path,
                image_base64=b64,  # type: ignore[arg-type]
            )
            contexts.append({
                "type": "screenshot",
                "ref": path,
                "title": desc or label or "скриншот",
            })
        return contexts

    def describe_screenshot(self, shot: dict) -> dict:
        """Описать один скриншот и вернуть контекст.

        Args:
            shot: {"path": ..., "base64": ..., "label": ...}

        Returns:
            {"type": "screenshot", "ref": path, "title": description}
        """
        path = shot.get("path", "")
        b64 = shot.get("base64")
        label = shot.get("label", "")

        desc = self.describe(
            image_path=path,
            image_base64=b64,  # type: ignore[arg-type]
        )
        return {
            "type": "screenshot",
            "ref": path,
            "title": desc or label or "скриншот",
        }
