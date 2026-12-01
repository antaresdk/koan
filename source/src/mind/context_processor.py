"""
Koan Context Processor — обработка контекстных объектов.

Управляет жизненным циклом контекстов:
- Очередь обработки — элементы Stack("context_process") в CognitiveBalancer
- Данные контекстов — ContextStore (_contexts/contexts.json)
- LLM-суммаризация большого текста → компактное описание для сознания
- Детектор типа контента (текст, код, изображение)
- Интеграция с балансировщиком: метод process_next() вызывается из MODE_CONTEXT_PROCESS

Два типа контекста у каждой сущности:
- parent_ref: ссылка "type#id" на родителя (кто породил эту сущность)
- content_context: {ref, summary, status} — содержимое + LLM-обработка

Правило: **необработанные контексты не используются сознанием**.
Только context_status == "processed" доступны для промптов.

Архитектура:
  ContextStore      — хранилище контекстов (JSON)
  BaseProcessor     — базовый класс процессора контента
  TextProcessor     — обработчик текста (суммаризация через LLM)
  CodeProcessor     — обработчик кода
  ImageProcessor    — обработчик изображений (stub → vision в будущем)
  ContextProcessor  — facade: wire(), очередь, process_next(), статистика
"""

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable

from logger import log
from model_compat import extract_generate_parts


# ─── Типы контента ───
CONTENT_TEXT = "text"
CONTENT_IMAGE = "image"
CONTENT_CODE = "code"
CONTENT_MIXED = "mixed"

# ─── Статусы контекста ───
CTX_UNPROCESSED = "unprocessed"
CTX_PROCESSING = "processing"
CTX_PROCESSED = "processed"
CTX_FAILED = "failed"

# ─── Пороги ───
SUMMARY_MAX_LEN = 500       # Макс символов для summary
RAW_INLINE_THRESHOLD = 300  # Тексты короче этого не суммаризируются LLM
MAX_QUEUE_SIZE = 200         # Макс элементов в очереди необработанных
LLM_SUMMARY_TIMEOUT = 60    # Таймаут LLM-суммаризации (сек)


# ═══════════════════════════════════════════
#  Процессоры контента
# ═══════════════════════════════════════════

class BaseProcessor:
    """Базовый процессор контекста."""

    content_type: str = "unknown"

    def process(self, raw_data: Dict) -> str:
        """Преобразовать сырые данные в текст для LLM."""
        raise NotImplementedError

    def summarize(self, raw_data: Dict, max_len: int = 200) -> str:
        """Краткое описание для UI."""
        text = self.process(raw_data)
        return text[:max_len] + "..." if len(text) > max_len else text

    def needs_llm(self, raw_data: Dict) -> bool:
        """Нужна ли LLM-суммаризация (длинный текст, сложный контент)."""
        text = self.process(raw_data)
        return len(text) > RAW_INLINE_THRESHOLD


class TextProcessor(BaseProcessor):
    """Обработчик текстового контента (сообщения, размышления, задачи)."""

    content_type = CONTENT_TEXT

    def process(self, raw_data: Dict) -> str:
        """Извлечь текст из контекста."""
        parts = []

        title = raw_data.get("title", "")
        if title:
            parts.append(f"## {title}")

        body = raw_data.get("body", "")
        if body:
            parts.append(body)

        data = raw_data.get("data", {})
        if data:
            meta = []
            for key in ("category", "quality", "status", "priority", "source"):
                if key in data and data[key]:
                    meta.append(f"{key}: {data[key]}")
            if meta:
                parts.append("Meta: " + ", ".join(meta))

            if data.get("proposed_task"):
                parts.append(f"Proposed task: {data['proposed_task']}")

        return "\n\n".join(parts) if parts else "(empty context)"


class CodeProcessor(BaseProcessor):
    """Обработчик кода (файлы, сниппеты)."""

    content_type = CONTENT_CODE

    def process(self, raw_data: Dict) -> str:
        body = raw_data.get("body", "")
        title = raw_data.get("title", "")
        lang = raw_data.get("data", {}).get("language", "")
        if body:
            return f"File: {title}\n```{lang}\n{body}\n```"
        return f"Code: {title}" if title else "(empty code)"


class ImageProcessor(BaseProcessor):
    """Обработчик изображений через vision-модель LLM."""

    content_type = CONTENT_IMAGE

    def process(self, raw_data: Dict) -> str:
        """Описать изображение: vision LLM если доступен, иначе текстовый fallback."""
        title = raw_data.get("title", "")
        alt = raw_data.get("data", {}).get("alt", "")
        path = raw_data.get("data", {}).get("path", "")
        desc = alt or title or path or "image"
        return f"[Image: {desc}]"

    def process_with_vision(self, raw_data: Dict, llm_provider, model_compat: Dict) -> str:
        """Описать изображение через vision LLM (вызывается из ContextProcessor)."""
        import base64
        path = raw_data.get("data", {}).get("path", "")
        b64 = raw_data.get("data", {}).get("base64", "")

        if not b64 and path:
            try:
                from pathlib import Path as _P
                b64 = base64.b64encode(_P(path).read_bytes()).decode()
            except Exception:
                return self.process(raw_data)

        if not b64:
            return self.process(raw_data)

        if not model_compat.get("supports_vision"):
            return self.process(raw_data)

        try:
            result = llm_provider.generate_sync(
                prompt="Describe this image briefly (2-3 sentences).",
                images=[b64],
            )
            text = result.get("response", "") if isinstance(result, dict) else str(result)
            if text.strip():
                return f"[Image: {text.strip()}]"
        except Exception:
            pass

        return self.process(raw_data)

    def needs_llm(self, raw_data: Dict) -> bool:
        """Изображения всегда нуждаются в LLM (vision) описании."""
        return True


# ─── Реестр процессоров ───

_PROCESSORS: Dict[str, BaseProcessor] = {
    CONTENT_TEXT: TextProcessor(),
    CONTENT_CODE: CodeProcessor(),
    CONTENT_IMAGE: ImageProcessor(),
    CONTENT_MIXED: TextProcessor(),
}


def get_processor(content_type: str) -> BaseProcessor:
    """Получить процессор по типу контента."""
    return _PROCESSORS.get(content_type, _PROCESSORS[CONTENT_TEXT])


def detect_content_type(feed_entry: Dict) -> str:
    """Определить тип контента по записи фида."""
    etype = feed_entry.get("type", "")
    data = feed_entry.get("data", {})

    if data.get("content_type"):
        return data["content_type"]

    if data.get("path", "").lower().endswith(
            (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")):
        return CONTENT_IMAGE
    if etype == "image":
        return CONTENT_IMAGE

    body = feed_entry.get("body", "")
    if "```" in body or etype in ("code_snippet",):
        return CONTENT_CODE

    return CONTENT_TEXT


# ═══════════════════════════════════════════
#  ContextStore — хранение контекстов
# ═══════════════════════════════════════════

class ContextStore:
    """Хранилище контекстных объектов.

    Каждый контекст:
    - id:              уникальный ID
    - source_type:     тип источника (feed_entry, reflection, task, review)
    - source_id:       ID источника
    - parent_ref:      ссылка на родителя "type#id" (кто породил)
    - content_type:    text | image | code | mixed
    - raw:             копия данных источника
    - processed_text:  текст для LLM (от синхронного процессора)
    - summary:         LLM-суммаризация (для коротких промптов)
    - context_status:  unprocessed | processing | processed | failed
    - created_at:      timestamp
    - processed_at:    timestamp обработки
    """

    MAX_CONTEXTS = 5000

    def __init__(self, data_root: str):
        self._dir = Path(data_root) / "_contexts"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._file = self._dir / "contexts.json"
        self._lock = threading.Lock()
        self._contexts: List[Dict] = self._load()
        self._next_id = max((c.get("id", 0) for c in self._contexts), default=0) + 1

    def _load(self) -> List[Dict]:
        if self._file.exists():
            try:
                data = json.loads(self._file.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
            except Exception as e:
                log.warn("ctx_store", f"Error loading contexts: {e}")
        return []

    def _save(self, *, checked: bool = False):
        if len(self._contexts) > self.MAX_CONTEXTS:
            self._contexts = self._contexts[-self.MAX_CONTEXTS:]
        try:
            # Replace only after the complete file is flushed. A failed write
            # leaves the previous durable context store intact.
            with tempfile.TemporaryDirectory(dir=self._dir) as staging:
                pending = Path(staging) / "contexts.json"
                pending.write_text(json.dumps(self._contexts, ensure_ascii=False), encoding="utf-8")
                with pending.open("r+b") as handle:
                    os.fsync(handle.fileno())
                os.replace(pending, self._file)
        except Exception as e:
            log.warn("ctx_store", f"Error saving contexts: {e}")
            if checked:
                raise

    def create(self, source_type: str, source_id: Any,
               parent_ref: str = "", content_type: str = CONTENT_TEXT,
               raw: Dict = None, processed_text: str = "", *,
               durable: bool = False, idempotent: bool = False) -> Dict:
        """Создать контекст.

        Args:
            source_type:    Тип источника (feed_entry, reflection, task, review)
            source_id:      ID источника
            parent_ref:     Ссылка на родителя "type#id"
            content_type:   Тип контента (text, code, image, mixed)
            raw:            Сырые данные источника
            processed_text: Базовый текст (от синхронного процессора)

        Returns:
            Контекст с context_status="unprocessed" (если нужна LLM)
            или "processed" (если текст короткий).
        """
        processor = get_processor(content_type)
        if not processed_text and raw:
            processed_text = processor.process(raw)

        needs_llm = processor.needs_llm(raw or {}) if raw else len(processed_text) > RAW_INLINE_THRESHOLD

        ctx = {
            "id": self._next_id,
            "source_type": source_type,
            "source_id": source_id,
            "parent_ref": parent_ref,
            "content_type": content_type,
            "raw": raw or {},
            "processed_text": processed_text[:8000],
            "summary": processed_text[:SUMMARY_MAX_LEN] if not needs_llm else "",
            "context_status": CTX_UNPROCESSED if needs_llm else CTX_PROCESSED,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "processed_at": "" if needs_llm else datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        with self._lock:
            if idempotent:
                existing = next((c for c in self._contexts
                    if c.get("source_type") == source_type and c.get("source_id") == source_id), None)
                if existing is not None:
                    return existing
            prior_contexts = list(self._contexts)
            prior_next_id = self._next_id
            ctx["id"] = self._next_id
            self._next_id += 1
            self._contexts.append(ctx)
            try:
                self._save(checked=durable)
            except Exception:
                self._contexts = prior_contexts
                self._next_id = prior_next_id
                raise

        status_label = "→ LLM queue" if needs_llm else "✓ ready"
        log.ok("ctx_store",
            f"Context #{ctx['id']} ({source_type}#{source_id}) [{content_type}] {status_label}")
        return ctx

    def create_from_feed(self, feed_entry: Dict, parent_ref: str = "") -> Dict:
        """Создать контекст из записи фида."""
        content_type = detect_content_type(feed_entry)
        return self.create(
            source_type="feed_entry",
            source_id=feed_entry.get("id"),
            parent_ref=parent_ref,
            content_type=content_type,
            raw={
                "title": feed_entry.get("title", ""),
                "body": feed_entry.get("body", "")[:5000],
                "type": feed_entry.get("type", ""),
                "data": feed_entry.get("data", {}),
                "time": feed_entry.get("time", ""),
            },
        )

    def get(self, ctx_id: int) -> Optional[Dict]:
        """Получить контекст по ID."""
        with self._lock:
            for c in self._contexts:
                if c["id"] == ctx_id:
                    return c
        return None

    def get_many(self, ids: List[int]) -> List[Dict]:
        """Получить несколько контекстов по ID."""
        id_set = set(ids)
        with self._lock:
            return [c for c in self._contexts if c["id"] in id_set]

    def get_unprocessed(self, limit: int = 1) -> List[Dict]:
        """Получить контексты, ожидающие LLM-обработки."""
        with self._lock:
            result = []
            for c in self._contexts:
                if c.get("context_status") == CTX_UNPROCESSED:
                    result.append(c)
                    if len(result) >= limit:
                        break
            return result

    def unprocessed_count(self) -> int:
        """Количество необработанных контекстов."""
        with self._lock:
            return sum(1 for c in self._contexts
                       if c.get("context_status") == CTX_UNPROCESSED)

    def mark_processing(self, ctx_id: int) -> bool:
        """Отметить контекст как 'в обработке'."""
        with self._lock:
            for c in self._contexts:
                if c["id"] == ctx_id:
                    c["context_status"] = CTX_PROCESSING
                    self._save()
                    return True
        return False

    def mark_processed(self, ctx_id: int, summary: str) -> bool:
        """Отметить контекст как обработанный + записать LLM-суммаризацию."""
        with self._lock:
            for c in self._contexts:
                if c["id"] == ctx_id:
                    c["context_status"] = CTX_PROCESSED
                    c["summary"] = summary[:SUMMARY_MAX_LEN]
                    c["processed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    self._save()
                    return True
        return False

    def mark_failed(self, ctx_id: int, error: str = "") -> bool:
        """Отметить контекст как проваленный."""
        with self._lock:
            for c in self._contexts:
                if c["id"] == ctx_id:
                    c["context_status"] = CTX_FAILED
                    c["error"] = error[:200]
                    self._save()
                    return True
        return False

    def reset_stale_processing(self, max_age_sec: int = 300):
        """Сбросить зависшие processing → unprocessed (при рестарте)."""
        reset = 0
        with self._lock:
            for c in self._contexts:
                if c.get("context_status") == CTX_PROCESSING:
                    c["context_status"] = CTX_UNPROCESSED
                    reset += 1
            if reset:
                self._save()
        if reset:
            log.action("ctx_store",
                f"Reset {reset} stale contexts → unprocessed")

    def build_prompt_block(self, context_ids: List[int],
                           include_unprocessed: bool = False) -> str:
        """Построить блок контекста для промпта LLM.

        Args:
            context_ids: ID контекстов.
            include_unprocessed: Если True — включить контексты,
                которые ещё не прошли LLM-суммаризацию, используя
                processed_text (сырой текст) как fallback.
                Полезно для чата: пользователь прикрепил контекст и
                сразу отправил сообщение, ждать суммаризации нельзя.
        """
        contexts = self.get_many(context_ids)
        if not contexts:
            return ""

        parts = []
        for ctx in contexts:
            status = ctx.get("context_status")
            # Обработанные — берём summary
            if status == CTX_PROCESSED:
                text = ctx.get("summary") or ctx.get("processed_text", "")
            elif include_unprocessed and status in (CTX_UNPROCESSED, CTX_PROCESSING):
                # Ещё не суммаризирован — используем processed_text (сырой)
                text = ctx.get("processed_text", "")
            else:
                continue

            if not text:
                continue
            src_label = f"[{ctx.get('source_type', 'src')}#{ctx.get('source_id', '?')}]"
            parts.append(f"--- Context {src_label} ---\n{text}")

        if not parts:
            return ""
        return "CONTEXTS:\n" + "\n\n".join(parts) + "\n--- end of contexts ---"

    def list_contexts(self, limit: int = 50, status: str = None) -> List[Dict]:
        """Список последних контекстов (без raw для экономии)."""
        with self._lock:
            items = self._contexts
            if status:
                items = [c for c in items if c.get("context_status") == status]
            items = items[-limit:]
        return [{
            "id": c["id"],
            "source_type": c.get("source_type"),
            "source_id": c.get("source_id"),
            "parent_ref": c.get("parent_ref", ""),
            "content_type": c.get("content_type"),
            "context_status": c.get("context_status"),
            "created_at": c.get("created_at"),
            "processed_at": c.get("processed_at", ""),
            "summary": (c.get("summary") or c.get("processed_text", ""))[:200],
        } for c in items]

    def count(self) -> int:
        return len(self._contexts)

    def stats(self) -> Dict[str, int]:
        """Статистика по статусам."""
        counts = {CTX_UNPROCESSED: 0, CTX_PROCESSING: 0,
                  CTX_PROCESSED: 0, CTX_FAILED: 0}
        with self._lock:
            for c in self._contexts:
                s = c.get("context_status", CTX_PROCESSED)
                counts[s] = counts.get(s, 0) + 1
        counts["total"] = len(self._contexts)
        return counts


# ═══════════════════════════════════════════
#  ContextProcessor — Facade для интеграции
# ═══════════════════════════════════════════

class ContextProcessor:
    """Обработчик контекстов — facade для балансировщика.

    Очередь обработки — элементы Stack("context_process") в CognitiveBalancer.
    Данные контекстов — ContextStore (_contexts/contexts.json).
    process_next() берёт элемент из стека → вызывает LLM → записывает summary.

    Вызывается из _do_context_process() в ModesMixin (через балансировщик).
    """

    SUMMARY_SYSTEM_PROMPT = (
        "You are a summarization module of Koan AI consciousness. "
        "Your task: compress text into a compact description, preserving key facts, "
        "names, numbers, and actions. The result must be understandable by another LLM without the original.\n"
        "Reply ONLY with the summary, no explanations. Max 3-4 sentences."
    )

    def __init__(self, data_root: str):
        self.store = ContextStore(data_root)
        self._ctx_stack = None          # Stack("context_process") из CognitiveBalancer
        self._ollama_url: Optional[str] = None
        self._ollama_model: Optional[str] = None
        self._ollama_options: Dict = {}
        self._interrupt_fn: Optional[Callable] = None
        self.store.reset_stale_processing()

        # Статистика
        self._stats = {
            "processed": 0,
            "failed": 0,
            "skipped_short": 0,
        }

        log.ok("ctx_proc",
            f"ContextProcessor created (total: {self.store.count()}, "
            f"queued: {self.store.unprocessed_count()})")

    def wire(self, *, ollama_url: str, model: str, options: Dict,
             interrupt_fn: Callable = None, ctx_stack=None, llm_provider=None):
        """Подключить зависимости.

        Args:
            ollama_url:    Базовый URL Ollama
            model:         Имя модели
            options:       Параметры генерации
            interrupt_fn:  Функция проверки прерывания
            ctx_stack:     Stack("context_process") из CognitiveBalancer
            llm_provider:  LLMProvider для генерации
        """
        self._ollama_url = ollama_url
        self._ollama_model = model
        self._ollama_options = options
        self._interrupt_fn = interrupt_fn
        self._llm_provider = llm_provider
        self._ctx_stack = ctx_stack
        # Синхронизация: перенос unprocessed контекстов из ContextStore в стек
        if self._ctx_stack is not None:
            self._sync_from_store()
        log.ok("ctx_proc", "ContextProcessor wired to Ollama + Stack(context_process)")

    def _interrupted(self) -> bool:
        """Проверить прерывание (делегирует KoanReflections)."""
        if self._interrupt_fn:
            return self._interrupt_fn()
        return False

    # ─── Публичное API ───

    def enqueue(self, source_type: str, source_id: Any,
                parent_ref: str = "", content_type: str = CONTENT_TEXT,
                raw: Dict = None, processed_text: str = "", *,
                durable: bool = False, idempotent: bool = False) -> Dict:
        """Создать контекст и поставить в очередь обработки.

        Данные сохраняются в ContextStore.
        Если нужна LLM-обработка — элемент добавляется в Stack("context_process").

        Returns:
            Созданный контекст (context_status = unprocessed | processed).
        """
        ctx = self.store.create(
            source_type=source_type,
            source_id=source_id,
            parent_ref=parent_ref,
            content_type=content_type,
            raw=raw,
            processed_text=processed_text,
            durable=durable,
            idempotent=idempotent,
        )
        # Если нужна LLM — добавляем в стек очереди
        if ctx.get("context_status") == CTX_UNPROCESSED and self._ctx_stack is not None:
            self._add_to_stack(ctx)
        return ctx

    def enqueue_from_feed(self, feed_entry: Dict, parent_ref: str = "") -> Dict:
        """Создать контекст из записи фида и поставить в очередь."""
        ctx = self.store.create_from_feed(feed_entry, parent_ref=parent_ref)
        if ctx.get("context_status") == CTX_UNPROCESSED and self._ctx_stack is not None:
            self._add_to_stack(ctx)
        return ctx

    def pending_count(self) -> int:
        """Количество контекстов, ожидающих обработки."""
        if self._ctx_stack is not None:
            return self._ctx_stack.pending_count()
        return self.store.unprocessed_count()

    def process_next(self) -> Optional[Dict]:
        """Обработать один контекст из очереди.

        1. Берёт элемент из Stack("context_process") (pop → in_progress)
        2. Находит контекст в ContextStore по ctx_store_id
        3. Короткий текст — processed без LLM
        4. Длинный — LLM-суммаризация
        5. Записывает summary + complete в Stack + mark_processed в Store

        Returns:
            Обработанный контекст или None (если очередь пуста).
        """
        # Берём элемент из стека (или fallback из store)
        stack_item = None
        ctx_id = None
        if self._ctx_stack is not None:
            stack_item = self._ctx_stack.pop()
            if stack_item is None:
                return None
            ctx_id = stack_item.get("ctx_store_id")
        else:
            # Fallback: напрямую из ContextStore
            batch = self.store.get_unprocessed(limit=1)
            if not batch:
                return None
            ctx_id = batch[0]["id"]

        ctx = self.store.get(ctx_id) if ctx_id else None
        if ctx is None:
            # Контекст удалён из store — отмечаем в стеке как failed
            if stack_item and self._ctx_stack:
                self._ctx_stack.fail(stack_item["id"], "ctx_store_missing")
            return None

        self.store.mark_processing(ctx_id)
        processed_text = ctx.get("processed_text", "")
        content_type = ctx.get("content_type", CONTENT_TEXT)

        # Короткие тексты: не нужен LLM
        if len(processed_text) <= RAW_INLINE_THRESHOLD and content_type != CONTENT_IMAGE:
            summary = processed_text[:SUMMARY_MAX_LEN]
            self.store.mark_processed(ctx_id, summary)
            if stack_item and self._ctx_stack:
                self._ctx_stack.complete(stack_item["id"], result="short")
            self._stats["skipped_short"] += 1
            log.ok("ctx_proc",
                f"Context #{ctx_id}: short → processed without LLM")
            return self.store.get(ctx_id)

        # Ollama не подключена — fallback обрезка
        if not self._ollama_url or not self._ollama_model:
            summary = processed_text[:SUMMARY_MAX_LEN]
            self.store.mark_processed(ctx_id, summary)
            if stack_item and self._ctx_stack:
                self._ctx_stack.complete(stack_item["id"], result="fallback")
            self._stats["skipped_short"] += 1
            log.warn("ctx_proc",
                f"Context #{ctx_id}: Ollama not connected, fallback truncation")
            return self.store.get(ctx_id)

        if self._interrupted():
            self._reset_to_unprocessed(ctx_id)
            if stack_item and self._ctx_stack:
                # Возвращаем в очередь стека: in_progress → pending
                self._ctx_stack.resume(stack_item["id"])
            return None

        # LLM-суммаризация
        summary = self._summarize_via_llm(processed_text, content_type)
        if summary is None:
            self.store.mark_failed(ctx_id, "llm_error")
            if stack_item and self._ctx_stack:
                self._ctx_stack.fail(stack_item["id"], "llm_error")
            self._stats["failed"] += 1
            log.warn("ctx_proc", f"Context #{ctx_id}: LLM error → failed")
            return None

        self.store.mark_processed(ctx_id, summary)
        if stack_item and self._ctx_stack:
            self._ctx_stack.complete(stack_item["id"], result=summary[:100])
        self._stats["processed"] += 1
        log.ok("ctx_proc",
            f"Context #{ctx_id}: ✅ LLM summary ({len(summary)} chars)")
        return self.store.get(ctx_id)

    def process_batch(self, max_items: int = 5) -> int:
        """Обработать пакет контекстов (для _do_context_process).

        Returns:
            Количество обработанных контекстов.
        """
        processed = 0
        for _ in range(max_items):
            if self._interrupted():
                break
            result = self.process_next()
            if result is None:
                break
            processed += 1
        return processed

    def process_immediately(self, ctx_ids: list) -> int:
        """Обработать конкретные контексты НЕМЕДЛЕННО (без проверки interrupt).

        Для чат-режима: пользователь прикрепил контексты к сообщению,
        они должны быть обработаны ДО запуска агентского цикла.
        Не проверяет _interrupted() — чат имеет приоритет.

        Args:
            ctx_ids: список ID контекстов для обработки.

        Returns:
            Количество обработанных контекстов.
        """
        processed = 0
        for ctx_id in ctx_ids:
            ctx = self.store.get(ctx_id)
            if ctx is None:
                continue
            if ctx.get("context_status") == CTX_PROCESSED:
                processed += 1
                continue

            self.store.mark_processing(ctx_id)
            processed_text = ctx.get("processed_text", "")
            content_type = ctx.get("content_type", CONTENT_TEXT)

            # Короткие тексты: не нужен LLM
            if len(processed_text) <= RAW_INLINE_THRESHOLD and content_type != CONTENT_IMAGE:
                summary = processed_text[:SUMMARY_MAX_LEN]
                self.store.mark_processed(ctx_id, summary)
                self._stats["skipped_short"] += 1
                processed += 1
                continue

            # Ollama не подключена — fallback
            if not self._ollama_url or not self._ollama_model:
                summary = processed_text[:SUMMARY_MAX_LEN]
                self.store.mark_processed(ctx_id, summary)
                self._stats["skipped_short"] += 1
                processed += 1
                continue

            # LLM-суммаризация
            summary = self._summarize_via_llm(processed_text, content_type)
            if summary:
                self.store.mark_processed(ctx_id, summary)
                # Удаляем из стека очереди, если там есть
                if self._ctx_stack is not None:
                    for item in self._ctx_stack.list_items(status="pending"):
                        if item.get("ctx_store_id") == ctx_id:
                            self._ctx_stack.complete(item["id"], result="immediate")
                            break
                self._stats["processed"] += 1
                processed += 1
                log.ok("ctx_proc", f"Context #{ctx_id}: ✅ immediate processing ({len(summary)} chars)")
            else:
                # LLM failed — оставляем processed_text как summary fallback
                self.store.mark_processed(ctx_id, processed_text[:SUMMARY_MAX_LEN])
                self._stats["failed"] += 1
                processed += 1
                log.warn("ctx_proc", f"Context #{ctx_id}: LLM error, fallback")

        return processed

    # ─── Stack-интеграция ───

    def _add_to_stack(self, ctx: Dict):
        """Добавить контекст в Stack("context_process")."""
        src = f"{ctx.get('source_type', 'src')}#{ctx.get('source_id', '?')}"
        self._ctx_stack.add(
            title=f"Context #{ctx['id']}: {src}",
            description=(ctx.get("processed_text") or "")[:200],
            source="ctx_processor",
            context_ref=ctx.get("parent_ref", ""),
            ctx_store_id=ctx["id"],
            content_type=ctx.get("content_type", CONTENT_TEXT),
        )

    def _sync_from_store(self):
        """Синхронизация: перенос unprocessed контекстов из ContextStore в стек.

        Вызывается при wire() — однократно.
        Обеспечивает миграцию старых контекстов (up to 50) в стек.
        """
        if self._ctx_stack is None:
            return
        unprocessed = self.store.get_unprocessed(limit=50)
        if not unprocessed:
            return
        # ID контекстов, уже в стеке
        existing = set()
        for item in self._ctx_stack.list_items(status="pending"):
            cid = item.get("ctx_store_id")
            if cid is not None:
                existing.add(cid)
        added = 0
        for ctx in unprocessed:
            if ctx["id"] not in existing:
                self._add_to_stack(ctx)
                added += 1
        if added:
            log.ok("ctx_proc", f"Sync: {added} contexts → Stack(context_process)")

    def _reset_to_unprocessed(self, ctx_id: int):
        """Вернуть контекст в очередь."""
        with self.store._lock:
            for c in self.store._contexts:
                if c["id"] == ctx_id:
                    c["context_status"] = CTX_UNPROCESSED
                    break
            self.store._save()

    def _summarize_via_llm(self, text: str, content_type: str) -> Optional[str]:
        """Суммаризировать текст через Ollama.

        Returns:
            Краткое описание или None при ошибке.
        """
        import requests

        if content_type == CONTENT_IMAGE:
            prompt = (
                f"Describe this image briefly (2-3 sentences):\n{text}"
            )
        elif content_type == CONTENT_CODE:
            prompt = (
                f"Summarize this code — what it does, key functions:\n"
                f"{text[:4000]}"
            )
        else:
            prompt = (
                f"Summarize this text, preserve key facts and actions:\n"
                f"{text[:4000]}"
            )

        try:
            llm_options = {
                **self._ollama_options,
                "temperature": 0.1,
                "num_ctx": 4096,
            }
            provider = getattr(self, '_llm_provider', None)
            if provider:
                data = provider.generate_sync(prompt, system=self.SUMMARY_SYSTEM_PROMPT, options=llm_options)
            else:
                payload = {
                    "model": self._ollama_model,
                    "prompt": prompt,
                    "system": self.SUMMARY_SYSTEM_PROMPT,
                    "stream": False,
                    "options": llm_options,
                }
                resp = requests.post(
                    f"{self._ollama_url}/api/generate",
                    json=payload,
                    timeout=(10, LLM_SUMMARY_TIMEOUT),
                )
                resp.raise_for_status()
                data = resp.json()
            _, _, _, result = extract_generate_parts(data, {})
            result = (result or "").strip()
            if result:
                return result[:SUMMARY_MAX_LEN]
            return None
        except requests.exceptions.ConnectionError:
            log.warn("ctx_proc", "Ollama unavailable (summarization)")
            return None
        except requests.exceptions.Timeout:
            log.warn("ctx_proc", "LLM summarization timeout")
            return None
        except Exception as e:
            log.warn("ctx_proc", f"Summarization error: {e}")
            return None

    # ─── Статус и контекстные запросы ───

    def get_status(self) -> Dict[str, Any]:
        """Статус процессора контекстов."""
        store_stats = self.store.stats()
        return {
            "total": store_stats.get("total", 0),
            "unprocessed": store_stats.get(CTX_UNPROCESSED, 0),
            "processing": store_stats.get(CTX_PROCESSING, 0),
            "processed": store_stats.get(CTX_PROCESSED, 0),
            "failed": store_stats.get(CTX_FAILED, 0),
            "ollama_connected": bool(self._ollama_url),
            "session_stats": dict(self._stats),
        }

    def get_context_for_entity(self, context_ref: str) -> Optional[Dict]:
        """Получить обработанный контекст по ссылке parent_ref.

        Ищет последний processed контекст с данным parent_ref.
        Возвращает None для необработанных (не готовых для сознания).

        Args:
            context_ref: ссылка "type#id" (например "reflection#12")

        Returns:
            Контекст dict или None.
        """
        with self.store._lock:
            for c in reversed(self.store._contexts):
                if c.get("parent_ref") == context_ref:
                    if c.get("context_status") == CTX_PROCESSED:
                        return c
        return None

    def is_context_ready(self, context_ref: str) -> bool:
        """Проверить, обработан ли контекст для сущности.

        Returns:
            True если контекст обработан (processed) или контекста нет.
            False если контекст в очереди (unprocessed/processing).
        """
        with self.store._lock:
            for c in reversed(self.store._contexts):
                if c.get("parent_ref") == context_ref:
                    if c.get("context_status") in (CTX_UNPROCESSED, CTX_PROCESSING):
                        return False
                    return True
        return True  # Нет контекста = готов (нечего обрабатывать)
