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
from enum import Enum
from pathlib import Path
from typing import Optional, Callable, List, Dict, Tuple

from logger import log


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
        from PIL import Image
        img = Image.open(_io.BytesIO(_b64.b64decode(b64)))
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
        from PIL import Image
        raw = _b64.b64decode(b64)
        img = Image.open(_io.BytesIO(raw))
        w, h = img.size
        if w <= max_dim and h <= max_dim:
            return b64  # уже маленькое
        # Пропорциональное уменьшение
        ratio = min(max_dim / w, max_dim / h)
        new_w, new_h = int(w * ratio), int(h * ratio)
        img = img.resize((new_w, new_h), Image.LANCZOS)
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


class VisionDescriber:
    """Универсальный сервис описания изображений через vision LLM.

    Принимает get_vision_provider callback, который возвращает
    (provider, model_name, compat) или None.
    """

    # Максимальная длина описания (символов)
    MAX_DESCRIPTION_LENGTH = 1500

    def __init__(self, get_vision_provider: Callable = None):
        """
        Args:
            get_vision_provider: fn() -> (provider, model, compat) | None
                Callback для получения vision-capable провайдера.
                Тот же паттерн что в self_review и resource_connector.
        """
        self._get_vision_provider = get_vision_provider

    def wire(self, *, get_vision_provider=_UNSET):
        """Refresh late-bound dependencies after the owning runtime is wired."""
        if get_vision_provider is not _UNSET:
            self._get_vision_provider = get_vision_provider
        return self

    def describe(self, *,
                 image_path: str = None,
                 image_base64: str = None,
                 mode: VisionMode = VisionMode.STANDARD,
                 return_meta: bool = False,
                 user_prompt: str = None,
                 max_dim: int = None):
        """Описать содержимое изображения через vision LLM.

        Args:
            image_path:    Путь к файлу изображения (PNG/JPG)
            image_base64:  Base64-строка изображения (без prefix)
            mode:          Режим распознавания (VisionMode)
            return_meta:   Если True — вернёт dict с text/bboxes/orig_size,
                           иначе — только строку описания (обратная совместимость).
            user_prompt:   Пользовательский промпт (заменяет авто-сгенерированный).

        Returns:
            str или dict. В dict ключи:
              "text": полный ответ модели
              "bboxes": [(x1,y1,x2,y2), ...] — пересчитаны в координаты оригинала
              "orig_size": (w, h) исходного изображения
              "mode": использованный режим
              "usage": reported provider usage if available
        """
        empty = {
            "text": "",
            "bboxes": [],
            "orig_size": (0, 0),
            "mode": mode.value,
            "usage": {},
        }
        if self._get_vision_provider is None:
            return empty if return_meta else ""

        # Получаем vision-capable провайдер
        try:
            vision_info = self._get_vision_provider()
        except Exception as e:
            log.warn("vision_describer", f"Ошибка получения vision provider: {e}")
            return empty if return_meta else ""

        if not vision_info:
            return empty if return_meta else ""

        provider, model_name, compat = vision_info

        # Получаем base64 из файла если нужно
        b64 = image_base64
        if not b64 and image_path:
            try:
                raw = Path(image_path).read_bytes()
                b64 = _b64.b64encode(raw).decode()
            except Exception as e:
                log.warn("vision_describer",
                         f"Не удалось прочитать {image_path}: {e}")
                return empty if return_meta else ""

        if not b64:
            return empty if return_meta else ""

        # Оригинальный размер (нужен для пересчёта bbox)
        orig_w, orig_h = _image_size(b64)

        # Уменьшаем изображение для ускорения prompt eval
        b64 = downscale_b64(b64, max_dim=max_dim or MAX_IMAGE_DIMENSION)
        scaled_w, scaled_h = _image_size(b64)

        system_prompt = DESCRIBE_PROMPTS.get(mode, DESCRIBE_PROMPTS[VisionMode.STANDARD])
        if user_prompt:
            _user_prompt = user_prompt
        elif mode in (VisionMode.LOCATE, VisionMode.FULL):
            _user_prompt = (
                f"Размер изображения: {scaled_w}×{scaled_h}. "
                "Верни JSON с координатами в пикселях."
            )
        elif mode == VisionMode.DETAILED:
            _user_prompt = "Извлеки всю видимую информацию по структуре выше."
        elif mode == VisionMode.BRIEF:
            _user_prompt = "Что на изображении? Кратко."
        else:
            _user_prompt = "Опиши подробно что видно на этом изображении."

        try:
            result = provider.generate_sync(
                prompt=_user_prompt,
                system=system_prompt,
                images=[b64],
            )
            text = (result.get("response", "")
                    if isinstance(result, dict) else str(result))
            text = text.strip()
        except Exception as e:
            log.warn("vision_describer",
                     f"Vision LLM error ({model_name}): {e}")
            return empty if return_meta else ""

        if not text:
            return empty if return_meta else ""

        bboxes: List[Tuple[int, int, int, int]] = []
        if mode in (VisionMode.LOCATE, VisionMode.FULL) and orig_w and orig_h:
            bboxes = parse_bboxes(
                text,
                source_w=scaled_w, source_h=scaled_h,
                target_w=orig_w, target_h=orig_h,
            )

        usage: Dict[str, int] = {}
        if isinstance(result, dict) and isinstance(result.get("usage"), dict):
            usage = dict(result.get("usage") or {})

        if return_meta:
            return {
                "text": text[:self.MAX_DESCRIPTION_LENGTH * 4],
                "bboxes": bboxes,
                "orig_size": (orig_w, orig_h),
                "mode": mode.value,
                "usage": usage,
            }
        return text[:self.MAX_DESCRIPTION_LENGTH]

    def describe_many(self, *,
                      images_b64: List[str],
                      prompt: str,
                      system: str = None,
                      max_dim: int = None) -> str:
        """Описать/сравнить несколько изображений одним вызовом.

        Используется для задач сравнения (SmartLook.compare) и вообще любых
        multi-image vision-запросов. Провайдеры (Ollama/OpenAI-compat) уже
        поддерживают ``images=[...]`` нативно — мы просто прокидываем список.

        Args:
            images_b64: Список base64-строк (без prefix).
            prompt:     Пользовательский промпт (что ответить модели).
            system:     Системный промпт (если нужен).
            max_dim:    Макс. размер каждого изображения (default
                        MAX_IMAGE_DIMENSION).

        Returns:
            Текстовый ответ модели (строка, пустая при ошибке).
        """
        if self._get_vision_provider is None or not images_b64:
            return ""
        try:
            vision_info = self._get_vision_provider()
        except Exception as e:
            log.warn("vision_describer", f"Ошибка получения vision provider: {e}")
            return ""
        if not vision_info:
            return ""
        provider, model_name, _compat = vision_info

        md = max_dim or MAX_IMAGE_DIMENSION
        scaled = [downscale_b64(b, max_dim=md) for b in images_b64 if b]
        if not scaled:
            return ""

        try:
            result = provider.generate_sync(
                prompt=prompt,
                system=system or "",
                images=scaled,
            )
            text = (result.get("response", "")
                    if isinstance(result, dict) else str(result))
            return text.strip()
        except Exception as e:
            log.warn("vision_describer",
                     f"Vision LLM error (describe_many, {model_name}): {e}")
            return ""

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
