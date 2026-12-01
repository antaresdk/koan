"""
Koan Vector Store — Векторная память для семантического поиска (RAG).

Использует embedding-модели через:
  1. Ollama /api/embed (nomic-embed-text, mxbai-embed-large, и т.д.)
  2. OpenAI-compat /v1/embeddings (если облачный провайдер)

Индекс: SQLite (koan.db) — общая БД с EntityManager.
  - Фаза 2: embeddings как BLOB в vector_meta, numpy для cosine similarity
  - Фаза 3: sqlite-vec для in-database KNN (если доступен)

Автоиндексация: хуки в EntityManager (on_add → index, on_delete → remove).
Инструмент `memory_recall` — семантический поиск по всей памяти.
Плагины индексируются отдельно через `index_plugins()` (type_id="plugins").
"""

from __future__ import annotations

import threading
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional

from logger import log
from rank_fusion import rrf
from core_store_owner import (CoreStoreUnavailable, _assert_admission_owned,
                              _acquire_auxiliary_directory, _assert_auxiliary_owned)


# ═══════════════════════════════════════════
#  Конфигурация
# ═══════════════════════════════════════════

# Ollama embedding model (по умолчанию, можно переопределить при wire())
DEFAULT_EMBED_MODEL = "nomic-embed-text"

# Размерность по умолчанию (nomic-embed-text = 768)
DEFAULT_EMBED_DIM = 768

# Максимальная длина текста для эмбеддинга (символов)
# nomic-embed-text context = 2048 BERT tokens.
# Русский текст токенизируется плотнее: ~1.5-2 токена/символ → 2000 симв ≈ ~1300 токенов (с запасом)
MAX_TEXT_LENGTH = 2000

# Максимальный размер batch для Ollama (per request).
# nomic-embed-text context=2048 tokens — суммарная длина batch.
# Батч из нескольких длинных текстов легко превышает лимит.
# Для Ollama безопаснее 1 текст per request.
OLLAMA_EMBED_BATCH_SIZE = 1

# Типы сущностей, которые индексируются автоматически
INDEXABLE_ENTITY_TYPES = {
    "reflections", "knowledge_base", "failure_lessons", "skills",
    "reviews", "service_config", "user_requests",
    "tasks", "journal", "memory", "digest",
}

# Максимум результатов по умолчанию
DEFAULT_TOP_K = 5

# Минимальный порог cosine similarity
DEFAULT_MIN_SCORE = 0.25

# Максимальный batch для embedding
MAX_BATCH_SIZE = 32

# Таймаут embedding-запроса (секунды)
# 15с — достаточно для загрузки модели в VRAM при первом вызове
EMBED_TIMEOUT = 15

# Backoff: пауза после N последовательных ошибок embedding (секунды)
EMBED_BACKOFF_COOLDOWN = 300  # Не пытаться embedding N секунд после серии ошибок
EMBED_BACKOFF_THRESHOLD = 3   # После скольких ошибок подряд включать backoff


# ═══════════════════════════════════════════
#  Topic Vocabulary — словарь тем для семантических тегов
# ═══════════════════════════════════════════

TOPIC_VOCABULARY = [
    # === Разработка ===
    "оптимизация кода", "рефакторинг", "отладка и ошибки",
    "архитектура системы", "API и интеграция", "тестирование",
    "деплой и сборка", "базы данных и SQL", "сетевые запросы",
    "парсинг и обработка текста", "асинхронность и потоки",
    "файловая система", "логирование",
    # === AI / LLM ===
    "промпты и инструкции", "модели и провайдеры", "RAG и эмбеддинги",
    "tool calling", "агентский цикл", "контекст и память",
    "токены и стоимость", "vision и изображения", "стриминг ответов",
    # === Koan-специфика ===
    "плагины", "сущности и хранение", "GUI и фронтенд",
    "фоновые рефлексии", "задачи и планирование", "ревью и аудит",
    "навыки и обучение", "дайджест и ресурсы",
    "безопасность и учётные данные", "балансировщик и очереди",
    "менеджеры сущностей", "SSE и события", "лента событий",
    # === Контент ===
    "документация", "пользовательский запрос", "исследование и поиск",
    "анализ и метрики", "конфигурация", "веб-браузинг",
    "email и уведомления", "проекты",
    # === Качество ===
    "производительность", "стабильность и ошибки",
    "UX и удобство", "совместимость", "миграция данных",
]


# ═══════════════════════════════════════════
#  Embedding Provider
# ═══════════════════════════════════════════

class EmbeddingProvider:
    """Получение эмбеддингов через Ollama или OpenAI-compat API."""

    def __init__(self):
        self._ollama_url: str = "http://127.0.0.1:11434"
        self._model: str = DEFAULT_EMBED_MODEL
        self._dim: int = DEFAULT_EMBED_DIM
        self._provider_type: str = "ollama"  # "ollama" | "openai_compat" | "disabled"
        self._api_key: str = ""
        self._api_url: str = ""
        self._dim_detected: bool = False
        self._lock = threading.Lock()
        # Backoff: трекинг ошибок для circuit breaker
        self._consecutive_failures: int = 0
        self._backoff_until: float = 0  # monotonic timestamp
        self._backoff_logged: bool = False  # логируем skip только 1 раз за период

    def configure(self, *,
                  ollama_url: str = "",
                  model: str = "",
                  embed_provider: str = "",
                  embed_base_url: str = "",
                  embed_api_key: str = "",
                  **_kwargs):
        """Настроить провайдер эмбеддингов.

        Embedding работает НЕЗАВИСИМО от основного LLM-провайдера.
        По умолчанию — Ollama (nomic-embed-text на localhost).
        Управляется через GUI: Настройки → Vector Store.

        Args:
            ollama_url: URL Ollama (http://127.0.0.1:11434) — всегда локальный
            model: Модель для эмбеддингов (nomic-embed-text)
            embed_provider: "ollama" (default) | "openai_compat" | "disabled"
            embed_base_url: Base URL для OpenAI-compat эмбеддингов
            embed_api_key: API key для OpenAI-compat эмбеддингов
        """
        if ollama_url:
            self._ollama_url = ollama_url.rstrip("/")
        if model:
            self._model = model

        # ── Определяем embed_provider ──
        # По умолчанию — "ollama" (независимо от основного LLM-провайдера)
        provider = (embed_provider or "ollama").lower().strip()

        if provider in ("disabled", "none", "off"):
            self._provider_type = "disabled"
            log.ok("vector", "Embedding отключён (настройки Vector Store)")
            return

        if provider == "openai_compat":
            self._provider_type = "openai_compat"
            if embed_base_url:
                self._api_url = embed_base_url.rstrip("/")
            if embed_api_key:
                self._api_key = embed_api_key
            log.ok("vector", f"Embed provider: openai_compat ({self._api_url})")
            return

        # Default: Ollama
        self._provider_type = "ollama"
        available = self._ensure_ollama_model()
        if available:
            log.ok("vector", f"Embed provider: ollama ({self._model})")
        else:
            log.warn("vector",
                f"Ollama embed model '{self._model}' недоступна — "
                f"embedding временно отключён. "
                f"Установите модель: ollama pull {self._model}")
            self._provider_type = "disabled"

    def _ensure_ollama_model(self) -> bool:
        """Проверить что embedding-модель загружена в Ollama, скачать если нет.

        Returns:
            True если embed-модель доступна (или загружена), False иначе.
        """
        import requests
        try:
            resp = requests.get(f"{self._ollama_url}/api/tags", timeout=5)
            if resp.status_code != 200:
                log.warn("vector", f"Ollama /api/tags недоступен (status={resp.status_code})")
                return False
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            # Проверяем точное совпадение или без тега :latest
            found = any(
                m == self._model or m == f"{self._model}:latest"
                or m.split(":")[0] == self._model
                for m in models
            )
            if found:
                log.ok("vector", f"Ollama embed model '{self._model}' доступна")
                return True
            # Модель не найдена — пробуем скачать
            log.action("vector", f"Скачиваем embed model '{self._model}' в Ollama...")
            pull_resp = requests.post(
                f"{self._ollama_url}/api/pull",
                json={"name": self._model, "stream": False},
                timeout=300,  # до 5 мин на скачивание
            )
            if pull_resp.status_code == 200:
                log.ok("vector", f"Embed model '{self._model}' загружена")
                return True
            else:
                log.warn("vector", f"Не удалось скачать '{self._model}': {pull_resp.status_code}")
                return False
        except requests.ConnectionError:
            log.warn("vector", f"Ollama недоступна ({self._ollama_url}) — embedding будет offline")
            return False
        except Exception as e:
            log.warn("vector", f"Ошибка проверки embed model: {e}")
            return False

    def embed(self, texts: List[str]) -> Optional[List[List[float]]]:
        """Получить эмбеддинги для списка текстов.

        Returns:
            Список векторов [text1_vec, text2_vec, ...] или None при ошибке.
        """
        if not texts:
            return []

        # Embedding отключён — FTS5 поиск продолжает работать
        if self._provider_type == "disabled":
            return None

        # Circuit breaker: пропускаем если в backoff после серии ошибок
        import time as _time
        if self._consecutive_failures >= EMBED_BACKOFF_THRESHOLD:
            if _time.monotonic() < self._backoff_until:
                if not self._backoff_logged:
                    log.log(
                        "vector",
                        f"Embedding в режиме backoff ({self._consecutive_failures} failures),"
                        " пропуск до восстановления",
                    )
                    self._backoff_logged = True
                return None  # Тихо пропускаем — Ollama/API недоступен
            # Cooldown прошёл — пробуем снова
            self._consecutive_failures = 0
            self._backoff_logged = False
            log.ok("vector", "Embedding backoff завершён, пробуем снова")

        # Обрезаем длинные тексты
        truncated = [t[:MAX_TEXT_LENGTH] if len(t) > MAX_TEXT_LENGTH else t for t in texts]

        try:
            if self._provider_type == "ollama":
                result = self._embed_ollama(truncated)
            else:
                result = self._embed_openai(truncated)

            # None = мягкая ошибка (пустой ответ, GPU занят) — учитываем в backoff
            if result is None:
                self._consecutive_failures += 1
                if self._consecutive_failures >= EMBED_BACKOFF_THRESHOLD:
                    self._backoff_until = _time.monotonic() + EMBED_BACKOFF_COOLDOWN
                    log.warn("vector",
                        f"Embedding backoff: {self._consecutive_failures} ошибок подряд, "
                        f"пауза {EMBED_BACKOFF_COOLDOWN}с")
                return None

            # Успех — сбрасываем счётчик ошибок
            self._consecutive_failures = 0
            return result
        except Exception as e:
            self._consecutive_failures += 1
            if self._consecutive_failures >= EMBED_BACKOFF_THRESHOLD:
                self._backoff_until = _time.monotonic() + EMBED_BACKOFF_COOLDOWN
                log.warn("vector",
                    f"Embedding backoff: {self._consecutive_failures} ошибок подряд, "
                    f"пауза {EMBED_BACKOFF_COOLDOWN}с")
            else:
                log.error("vector", f"Ошибка embedding ({self._provider_type}): {e}")
            return None

    def _embed_ollama(self, texts: List[str]) -> Optional[List[List[float]]]:
        """Embedding через Ollama /api/embed.

        Разбивает большие batch на чанки по OLLAMA_EMBED_BATCH_SIZE
        чтобы не превышать context length модели.
        """
        if len(texts) <= OLLAMA_EMBED_BATCH_SIZE:
            return self._embed_ollama_batch(texts)

        # Chunked embedding
        all_embeddings: List[List[float]] = []
        for i in range(0, len(texts), OLLAMA_EMBED_BATCH_SIZE):
            chunk = texts[i:i + OLLAMA_EMBED_BATCH_SIZE]
            result = self._embed_ollama_batch(chunk)
            if result is None:
                return None  # Ошибка — возвращаем None целиком
            all_embeddings.extend(result)
        return all_embeddings

    def _embed_ollama_batch(self, texts: List[str]) -> Optional[List[List[float]]]:
        """Один batch-запрос к Ollama /api/embed.

        При 400 "context length" — автоусечение текстов на 30% и retry (до 3 попыток).
        """
        import requests

        url = f"{self._ollama_url}/api/embed"
        current_texts = texts
        max_retries = 3

        for attempt in range(max_retries + 1):
            payload = {
                "model": self._model,
                "input": current_texts,
            }

            resp = requests.post(url, json=payload, timeout=EMBED_TIMEOUT)
            if resp.status_code == 400:
                err_body = (resp.content or b"")[:300].decode("utf-8", errors="replace")
                if "context length" in err_body and attempt < max_retries:
                    # Автоусечение: срезаем тексты на 30%
                    factor = 0.7 ** (attempt + 1)
                    current_texts = [t[:int(len(t) * factor)] for t in texts]
                    total_chars = sum(len(t) for t in current_texts)
                    log.warn("vector",
                        f"Ollama context overflow, усечение до {int(factor*100)}% "
                        f"({total_chars} chars), retry {attempt+1}/{max_retries}")
                    continue
                # Не-context ошибка или исчерпаны retry
                text_preview = "; ".join(t[:40] for t in current_texts[:3])
                log.error("vector",
                    f"Ollama embed {resp.status_code}: {err_body} "
                    f"(input: {len(current_texts)} texts, preview: {text_preview!r})")
                resp.raise_for_status()
            elif resp.status_code in (429, 503):
                # GPU занят / перегрузка — мягкая ошибка, учитывается в backoff
                err_body = (resp.content or b"")[:200].decode("utf-8", errors="replace")
                log.log("vector",
                    f"Ollama embed {resp.status_code}: {err_body} — GPU занят")
                return None  # circuit breaker в embed() обработает
            elif resp.status_code >= 400:
                err_body = (resp.content or b"")[:300].decode("utf-8", errors="replace")
                text_preview = "; ".join(t[:40] for t in current_texts[:3])
                log.error("vector",
                    f"Ollama embed {resp.status_code}: {err_body} "
                    f"(input: {len(current_texts)} texts, preview: {text_preview!r})")
                resp.raise_for_status()
            else:
                break  # Успешный ответ

        # Проверяем Content-Type: если HTML — Ollama недоступен или proxy
        ct = resp.headers.get("content-type", "")
        if "text/html" in ct or "text/plain" not in ct and "json" not in ct and len(resp.content or b"") > 10000:
            snippet = (resp.content or b"")[:120].decode("utf-8", errors="replace")
            log.warn("vector",
                f"Ollama вернул не-JSON ответ (Content-Type={ct!r}, "
                f"len={len(resp.content or b'')}): {snippet!r}")
            return None

        # Ollama может вернуть HTTP 200 с пустым телом при нехватке VRAM
        body = resp.content or b""
        if not body.strip():
            log.warn("vector",
                f"Ollama вернул пустой ответ (status={resp.status_code}, "
                f"len={len(body)}), вероятно GPU занят основной моделью")
            return None

        try:
            data = resp.json()
        except (ValueError, Exception):
            snippet = body[:120].decode("utf-8", errors="replace")
            log.warn("vector",
                f"Ollama: невалидный JSON (len={len(body)}): {snippet!r}")
            return None

        embeddings = data.get("embeddings")
        if not embeddings:
            log.warn("vector", f"Ollama вернул пустые embeddings: {data.keys()}")
            return None

        # Автодетекция размерности
        if embeddings and not self._dim_detected:
            self._dim = len(embeddings[0])
            self._dim_detected = True
            log.ok("vector", f"Размерность эмбеддинга: {self._dim}")

        return embeddings

    def _embed_openai(self, texts: List[str]) -> Optional[List[List[float]]]:
        """Embedding через OpenAI-compat /v1/embeddings."""
        import requests

        url = f"{self._api_url}/embeddings"
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        payload = {
            "model": self._model,
            "input": texts,
        }

        resp = requests.post(url, json=payload, headers=headers, timeout=EMBED_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()

        results = data.get("data", [])
        if not results:
            return None

        # Сортируем по index (OpenAI может вернуть в произвольном порядке)
        results.sort(key=lambda x: x.get("index", 0))
        embeddings = [r["embedding"] for r in results]

        # Автодетекция размерности
        if embeddings and not self._dim_detected:
            self._dim = len(embeddings[0])
            self._dim_detected = True
            log.ok("vector", f"Размерность эмбеддинга: {self._dim}")

        return embeddings

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def model(self) -> str:
        return self._model


# ═══════════════════════════════════════════
#  Vector Index — SQLite-backed
# ═══════════════════════════════════════════

class VectorIndex:
    """Индекс эмбеддингов, хранящийся в SQLite (KoanDatabase).

    Использует:
      - vector_meta таблицу в koan.db (BLOB embeddings)
      - sqlite-vec (vec0 virtual table) если доступен — для KNN
      - numpy fallback для cosine similarity

    Совместимость: API идентичен оригинальному VectorIndex.
    """

    def __init__(self, db, dim: int = DEFAULT_EMBED_DIM):
        """
        Args:
            db: KoanDatabase instance (shared with EntityManager)
            dim: Размерность эмбеддингов
        """
        self._db = db
        self._dim = dim
        self._lock = threading.Lock()

        # Сообщаем БД о размерности для sqlite-vec
        if dim > 0:
            self._db.vec_set_dim(dim)

        count = self._db.vec_count()
        if count > 0:
            log.ok("vector", f"Индекс загружен: {count} документов, dim={self._dim}")

    def add(self, type_id: str, entry_id: int, embedding: List[float],
            title: str = "", text_preview: str = ""):
        """Добавить или обновить документ в индексе."""
        if len(embedding) != self._dim:
            # Адаптируем размерность (первый вектор задаёт dim)
            if self._db.vec_count() == 0:
                self._dim = len(embedding)
                self._db.vec_set_dim(self._dim)
            else:
                log.warn("vector", f"Несовпадение dim: ожидаю {self._dim}, получил {len(embedding)}")
                return

        with self._lock:
            self._db.vec_add(type_id, entry_id, embedding, title, text_preview)

    def remove(self, type_id: str, entry_id: int):
        """Удалить документ из индекса."""
        with self._lock:
            self._db.vec_remove(type_id, entry_id)

    def search(self, query_embedding: List[float], top_k: int = DEFAULT_TOP_K,
               min_score: float = DEFAULT_MIN_SCORE,
               type_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Семантический поиск по индексу.

        Args:
            query_embedding: Вектор запроса
            top_k: Максимум результатов
            min_score: Минимальный порог cosine similarity
            type_filter: Фильтр по типу сущности (None = все)

        Returns:
            Список {type, entry_id, title, text_preview, score, indexed_at}
        """
        if len(query_embedding) != self._dim:
            log.warn("vector", f"Query dim {len(query_embedding)} != index dim {self._dim}")
            return []

        return self._db.vec_search(query_embedding, top_k, min_score, type_filter)

    def count(self) -> int:
        """Количество документов в индексе."""
        return self._db.vec_count()

    def stats(self) -> Dict[str, Any]:
        """Статистика индекса."""
        s = self._db.vec_stats()
        s["embedding_dim"] = self._dim
        return s

    def has_doc(self, type_id: str, entry_id: int) -> bool:
        """Есть ли документ в индексе."""
        return self._db.vec_has(type_id, entry_id)

    def get_embedding(self, type_id: str, entry_id: int) -> Optional[List[float]]:
        """Получить сохранённый embedding для документа."""
        return self._db.vec_get_embedding(type_id, entry_id)

    def clear(self):
        """Полная очистка индекса."""
        with self._lock:
            self._db.vec_clear()
        log.ok("vector", "Индекс очищен")

    def save(self):
        """Сохранить (NOP — SQLite автокоммит)."""
        pass


# ═══════════════════════════════════════════
#  VectorStore — Фасад
# ═══════════════════════════════════════════

class VectorStore:
    """Фасад для RAG-системы Koan.

    Объединяет EmbeddingProvider + VectorIndex (SQLite-backed).
    Подключается к EntityManager через хуки для автоиндексации.
    Предоставляет `recall()` — семантический поиск по всей памяти.
    """

    def __init__(self, store_dir: str):
        self._store_dir = Path(store_dir) / "_vectors"
        self._owner_binding = None

        self._embedder = EmbeddingProvider()
        self._index: Optional[VectorIndex] = None
        self._entity_manager = None
        self._lock = threading.Lock()
        self._ready = False
        self._embed_model: str = DEFAULT_EMBED_MODEL
        self._indexable_types: set = set(INDEXABLE_ENTITY_TYPES)

        # Topic Vocabulary: предвычисленные embeddings тем
        self._topic_embeddings: Dict[str, List[float]] = {}

        # Фоновая индексация
        self._bg_thread: Optional[threading.Thread] = None
        self._bg_stop = threading.Event()

        # Hybrid search config (RRF)
        self._hybrid_config: Dict[str, Any] = {
            "enabled": True,
            "vector_weight": 0.7,
            "text_weight": 0.3,
            "rrf_k": 60,
        }
        # RAG auto-indexing toggle
        self._autoindex: bool = True

    def wire(self, *,
             ollama_url: str = "",
             embed_model: str = "",
             embed_provider: str = "",
             embed_base_url: str = "",
             embed_api_key: str = "",
             entity_manager=None,
             hybrid_config: Optional[Dict[str, Any]] = None,
             rag_autoindex: Optional[bool] = None,
             **_kwargs):
        """Подключить VectorStore к подсистемам.

        Embedding работает НЕЗАВИСИМО от основного LLM-провайдера.
        По умолчанию — Ollama (nomic-embed-text на localhost).

        Args:
            ollama_url: URL Ollama для эмбеддингов (всегда localhost)
            embed_model: Модель для эмбеддингов (nomic-embed-text)
            embed_provider: "ollama" (default) | "openai_compat" | "disabled"
            embed_base_url: Base URL для OpenAI-compat эмбеддингов
            embed_api_key: API key для OpenAI-compat эмбеддингов
            entity_manager: EntityManager (для хуков автоиндексации)
            hybrid_config: Config для hybrid search (weights, rrf_k)
            rag_autoindex: True/False — авто-индексация при создании сущностей
        """
        self._embed_model = embed_model or DEFAULT_EMBED_MODEL

        # Hybrid search config
        if hybrid_config:
            self._hybrid_config.update(hybrid_config)
        # RAG autoindex
        if rag_autoindex is not None:
            self._autoindex = rag_autoindex

        # Authenticate the actual writer and auxiliary directory before model work.
        try:
            from sqlite_store import KoanDatabase
            from entity_store import EntityManager
            if entity_manager is not None:
                if not isinstance(entity_manager, EntityManager):
                    raise CoreStoreUnavailable()
                db = entity_manager.db
                if not isinstance(db, KoanDatabase):
                    raise CoreStoreUnavailable()
                _assert_admission_owned(getattr(db, "_owner_admission", None))
            else:
                db = KoanDatabase(str(self._store_dir / "koan.db"))
            self._owner_binding = _acquire_auxiliary_directory(
                db._owner_admission, str(self._store_dir))
            self._assert_owner_binding(recheck=True)
            self._store_dir = Path(self._owner_binding.directory)
        except CoreStoreUnavailable:
            raise
        except Exception as e:
            log.warn("vector", f"VectorStore init error: {e}")
            self._ready = False
            return

        self._assert_owner_binding(recheck=True)
        self._embedder.configure(
            ollama_url=ollama_url,
            model=self._embed_model,
            embed_provider=embed_provider,
            embed_base_url=embed_base_url,
            embed_api_key=embed_api_key,
        )
        self._assert_owner_binding()
        self._entity_manager = entity_manager

        try:
            self._assert_owner_binding(recheck=True)
            # Миграция из numpy файлов (один раз)
            db.migrate_from_json("", str(self._store_dir))

            self._index = VectorIndex(
                db=db,
                dim=self._embedder.dim,
            )
            self._ready = True
            log.ok("vector", f"VectorStore готов (model={self._embed_model}, "
                   f"docs={self._index.count()}) [SQLite]")
        except CoreStoreUnavailable:
            raise
        except Exception as e:
            log.warn("vector", f"VectorStore init error: {e}")
            self._ready = False

        # Регистрируем хуки в EntityManager
        if entity_manager and self._ready:
            self._assert_owner_binding()
            self._register_hooks(entity_manager)

        # Инициализируем Topic Vocabulary (embeddings тем) в фоне
        if self._ready:
            self._assert_owner_binding()
            t = threading.Thread(target=self._init_topic_vocabulary, daemon=True)
            t.start()

    def _assert_owner_binding(self, *, recheck=False):
        """Authenticate both retained records; release owner mutex before work."""
        if self._owner_binding is not None:
            _assert_auxiliary_owned(self._owner_binding, recheck=recheck)

    def _register_hooks(self, entity_manager):
        """Зарегистрировать хуки для автоиндексации сущностей."""
        self._assert_owner_binding()
        for type_id in entity_manager.get_dynamic_types():
            if type_id in self._indexable_types:
                self._register_type_hook(entity_manager, type_id)

    def _register_type_hook(self, entity_manager, type_id: str):
        """Зарегистрировать хуки для конкретного типа."""
        self._assert_owner_binding()
        existing_hooks = {}
        if entity_manager.has_hooks(type_id):
            # Сохраняем существующие хуки (внешние менеджеры)
            existing_hooks = entity_manager._hooks.get(type_id, {})

        # Оборачиваем хуки: вызываем оригинальный + наш
        original_on_add = existing_hooks.get("on_add")
        original_on_update = existing_hooks.get("on_update")
        original_on_delete = existing_hooks.get("on_delete")

        def on_add_wrapper(entry, **kwargs):
            # Вызываем оригинальный хук
            result = entry
            if original_on_add:
                try:
                    result = original_on_add(entry, **kwargs)
                    if result is None:
                        return None  # Менеджер отменил
                except CoreStoreUnavailable:
                    raise
                except Exception:
                    pass
            # Индексируем (в фоне, чтобы не блокировать CRUD)
            if self._autoindex:
                self._schedule_index(type_id, result or entry)
            return result or entry

        def on_update_wrapper(entry, **kwargs):
            result = entry
            if original_on_update:
                try:
                    result = original_on_update(entry, **kwargs)
                    if result is None:
                        return None
                except CoreStoreUnavailable:
                    raise
                except Exception:
                    pass
            # Переиндексируем
            if self._autoindex:
                self._schedule_index(type_id, result or entry)
            return result or entry

        def on_delete_wrapper(entry_id, type_id_arg, **kwargs):
            result = True
            if original_on_delete:
                try:
                    result = original_on_delete(entry_id, type_id_arg, **kwargs)
                    if result is False:
                        return False
                except CoreStoreUnavailable:
                    raise
                except Exception:
                    pass
            # Удаляем из индекса
            if self._index:
                eid = entry_id if isinstance(entry_id, int) else int(entry_id)
                self._index.remove(type_id, eid)
            return result

        entity_manager.register_hooks(type_id, {
            "on_add": on_add_wrapper,
            "on_update": on_update_wrapper,
            "on_delete": on_delete_wrapper,
        })

    def _schedule_index(self, type_id: str, entry: dict):
        """Запланировать индексацию записи (в фоне)."""
        if not self._ready or not self._index:
            return

        def _do_index():
            try:
                self._assert_owner_binding()
                self._index_entry(type_id, entry)
            except CoreStoreUnavailable:
                log.warn("vector", "core-store-unavailable")
                return
            except Exception as e:
                log.warn("vector", f"Ошибка индексации {type_id}#{entry.get('id')}: {e}")

        self._assert_owner_binding()
        t = threading.Thread(target=_do_index, daemon=True)
        t.start()

    def _entry_to_text(self, entry: dict) -> str:
        """Извлечь текст из записи для эмбеддинга."""
        parts = []

        title = entry.get("title", "")
        if title and isinstance(title, str):
            parts.append(title)

        desc = entry.get("description", "")
        if desc:
            parts.append(desc)

        data = entry.get("data", {})
        if isinstance(data, dict):
            # Извлекаем текстовые поля
            for key in ("title", "thought", "text", "content", "summary",
                        "category", "lesson", "source", "question", "answer",
                        "name", "description", "keywords", "triggers", "steps",
                        "error_pattern", "solution", "context"):
                val = data.get(key)
                if val and isinstance(val, str):
                    # Не дублировать top-level title
                    if key == "title" and val == title:
                        continue
                    parts.append(val)
                elif val and isinstance(val, list):
                    parts.append(" ".join(str(v) for v in val))

        text = " ".join(parts).strip()

        # Fallback: если ни одно известное поле не нашлось — берём все строковые значения из data
        if not text and isinstance(data, dict):
            fallback = []
            for v in data.values():
                if isinstance(v, str) and v.strip():
                    fallback.append(v.strip())
                elif isinstance(v, list):
                    fallback.append(" ".join(str(x) for x in v))
            text = " ".join(fallback).strip()

        return text if text else entry.get("title", "")

    def _index_entry(self, type_id: str, entry: dict):
        """Индексировать одну запись."""
        if not self._ready:
            return

        entry_id = entry.get("id")
        if entry_id is None:
            return

        text = self._entry_to_text(entry)
        if not text or len(text) < 10:
            return  # Слишком короткий текст — не индексируем

        self._assert_owner_binding()
        embeddings = self._embedder.embed([text])
        self._assert_owner_binding()
        if not embeddings or not embeddings[0]:
            return

        self._index.add(  # type: ignore[union-attr]
            type_id=type_id,
            entry_id=entry_id,
            embedding=embeddings[0],
            title=entry.get("title", "")[:200],
            text_preview=text[:300],
        )

    # ═══════════════════════════════════════════
    #  Публичное API
    # ═══════════════════════════════════════════

    def recall(self, query: str, *,
               top_k: int = DEFAULT_TOP_K,
               min_score: float = DEFAULT_MIN_SCORE,
               type_filter: str = "",
               mode: str = "") -> Dict[str, Any]:
        """Семантический/гибридный поиск по памяти Koan.

        Args:
            query: Текстовый запрос
            top_k: Максимум результатов
            min_score: Минимальный порог сходства (0–1)
            type_filter: Фильтр по типу сущности (пусто = все)
            mode: "hybrid" (vector+FTS5), "vector", "text".
                  Пусто = "hybrid" если enabled, иначе "vector".

        Returns:
            {success, results: [{type, entry_id, title, score, ...}], count, query, mode}
        """
        if not self._ready:
            return {
                "success": False,
                "error": "VectorStore не инициализирован (нужен embedding model)",
            }

        if not query or not query.strip():
            return {"success": False, "error": "Пустой запрос"}

        query = query.strip()

        # Определяем режим
        if not mode:
            mode = "hybrid" if self._hybrid_config.get("enabled", True) else "vector"

        # ── Text-only mode (FTS5) ──
        if mode == "text":
            return self._fts_only_search(query, top_k=top_k, type_filter=type_filter)

        # ── Получаем embedding запроса (нужен для vector и hybrid) ──
        self._assert_owner_binding()
        embeddings = self._embedder.embed([query])
        self._assert_owner_binding()
        if not embeddings or not embeddings[0]:
            # Embedding недоступен — fallback на FTS5
            if mode == "hybrid":
                log.log("vector", "Embedding недоступен, fallback на FTS5")
                return self._fts_only_search(query, top_k=top_k, type_filter=type_filter)
            return {"success": False, "error": "Не удалось получить embedding запроса"}

        query_embedding = embeddings[0]

        # ── Vector-only mode ──
        if mode == "vector":
            results = self._index.search(  # type: ignore[union-attr]
                query_embedding=query_embedding,
                top_k=top_k,
                min_score=min_score,
                type_filter=type_filter or None,
            )
            enriched = [self._enrich_search_result(r) for r in results]
            return {
                "success": True,
                "query": query,
                "results": enriched,
                "count": len(enriched),
                "total_indexed": self._index.count(),  # type: ignore[union-attr]
                "mode": "vector",
            }

        # ── Hybrid mode (default) ──
        hybrid_results = self._hybrid_search(
            query, query_embedding,
            top_k=top_k, min_score=min_score, type_filter=type_filter,
        )
        enriched = [self._enrich_search_result(r) for r in hybrid_results]
        return {
            "success": True,
            "query": query,
            "results": enriched,
            "count": len(enriched),
            "total_indexed": self._index.count(),  # type: ignore[union-attr]
            "mode": "hybrid",
        }

    def _hybrid_search(self, query: str, query_embedding: List[float], *,
                        top_k: int = 5, min_score: float = 0.25,
                        type_filter: str = "") -> List[Dict[str, Any]]:
        """Объединить vector + FTS5 результаты через Reciprocal Rank Fusion (RRF).

        RRF_score(doc) = Σ [ weight_i / (k + rank_i) ]

        Returns:
            [{type, entry_id, title, score, source, ...}]
        """
        vec_w = self._hybrid_config.get("vector_weight", 0.7)
        txt_w = self._hybrid_config.get("text_weight", 0.3)
        rrf_k = self._hybrid_config.get("rrf_k", 60)
        fetch_k = max(top_k * 3, 15)  # запрашиваем больше для слияния

        # 1. Vector search
        vec_results = self._index.search(  # type: ignore[union-attr]
            query_embedding=query_embedding,
            top_k=fetch_k,
            min_score=min_score,
            type_filter=type_filter or None,
        )

        # 2. FTS5 search
        fts_results = []
        if self._entity_manager and hasattr(self._entity_manager, 'db'):
            try:
                fts_results = self._entity_manager.db.fts_search_global_scored(
                    query, top_k=fetch_k, type_filter=type_filter,
                )
            except CoreStoreUnavailable:
                raise
            except Exception:
                pass

        # Если один канал пуст — возвращаем другой напрямую
        if not vec_results and not fts_results:
            return []
        if not fts_results:
            return vec_results[:top_k]
        if not vec_results:
            # Конвертируем FTS результаты в формат vector results
            return [{"type": r["type_id"], "entry_id": r["entry_id"],
                     "title": r["title"], "score": 0, "text_preview": "",
                     "source": "text"} for r in fts_results[:top_k]]

        # 3. Build doc index: key=(type, entry_id)
        not_found_rank = fetch_k + 1
        docs: Dict[tuple, Dict] = {}

        for rank_pos, r in enumerate(vec_results, 1):
            key = (r["type"], r["entry_id"])
            docs[key] = {
                "type": r["type"],
                "entry_id": r["entry_id"],
                "title": r["title"],
                "text_preview": r.get("text_preview", ""),
                "score": r.get("score", 0),
                "vec_rank": rank_pos,
                "fts_rank": not_found_rank,
                "source": "vector",
            }

        for rank_pos, r in enumerate(fts_results, 1):
            key = (r["type_id"], r["entry_id"])
            if key in docs:
                docs[key]["fts_rank"] = rank_pos
                docs[key]["source"] = "both"
            else:
                docs[key] = {
                    "type": r["type_id"],
                    "entry_id": r["entry_id"],
                    "title": r["title"],
                    "text_preview": "",
                    "score": 0,
                    "vec_rank": not_found_rank,
                    "fts_rank": rank_pos,
                    "source": "text",
                }

        # 4. Compute RRF score
        scores = rrf([
            (vec_w, {key: doc["vec_rank"] for key, doc in docs.items()}),
            (txt_w, {key: doc["fts_rank"] for key, doc in docs.items()}),
        ], k=rrf_k)
        for key, doc in docs.items():
            doc["rrf_score"] = scores[key]
            # Нормализуем score для отображения: rrf_score → 0..1 диапазон
            # Max possible = vec_w/(rrf_k+1) + txt_w/(rrf_k+1)
            max_rrf = (vec_w + txt_w) / (rrf_k + 1)
            doc["score"] = round(doc["rrf_score"] / max_rrf, 4) if max_rrf > 0 else 0

        # 5. Sort by RRF score DESC, take top_k
        ranked = sorted(docs.values(), key=lambda d: d["rrf_score"], reverse=True)
        return ranked[:top_k]

    def _fts_only_search(self, query: str, *,
                          top_k: int = 5,
                          type_filter: str = "") -> Dict[str, Any]:
        """Полнотекстовый поиск через FTS5 (без vector)."""
        if not self._entity_manager or not hasattr(self._entity_manager, 'db'):
            return {"success": False, "error": "EntityManager недоступен для FTS поиска"}

        try:
            fts_results = self._entity_manager.db.fts_search_global_scored(
                query, top_k=top_k, type_filter=type_filter,
            )
        except CoreStoreUnavailable:
            raise
        except Exception as e:
            return {"success": False, "error": f"FTS поиск ошибка: {e}"}

        enriched = []
        for r in fts_results:
            item = {"type": r["type_id"], "entry_id": r["entry_id"],
                    "title": r["title"], "score": 0, "source": "text"}
            enriched.append(self._enrich_search_result(item))
        return {
            "success": True,
            "query": query,
            "results": enriched,
            "count": len(enriched),
            "total_indexed": self._index.count() if self._index else 0,
            "mode": "text",
        }

    def set_autoindex(self, enabled: bool):
        """Включить/выключить автоиндексацию RAG при CRUD операциях."""
        self._autoindex = enabled
        state = "включена" if enabled else "выключена"
        log.ok("vector", f"RAG авто-индексация {state}")

    # ─── Индексация плагинов ───

    @staticmethod
    def _plugin_name_to_id(name: str) -> int:
        """Генерировать стабильный int ID из имени плагина (CRC32)."""
        return zlib.crc32(name.encode("utf-8")) & 0x7FFFFFFF

    @staticmethod
    def _plugin_to_text(plugin: Dict[str, Any], md_instruction: str = "") -> str:
        """Извлечь текст из метаданных плагина для эмбеддинга.

        Приоритет: .md инструкции (LLM prompt) > TOOL_DESCRIPTION > остальное.
        """
        parts = []

        name = plugin.get("name", "")
        if name:
            parts.append(f"plugin:{name}")

        # .md инструкции — основной контент для LLM (полные инструкции по использованию)
        if md_instruction:
            parts.append(md_instruction)

        desc = plugin.get("description", "")
        if desc:
            parts.append(desc)

        short = plugin.get("short", "")
        if short and short != desc:
            parts.append(short)

        # TOOL_INSTRUCTIONS (inline из .py) — дополнительные инструкции
        inline_instructions = plugin.get("instructions", "")
        if inline_instructions:
            parts.append(inline_instructions)

        tags = plugin.get("tags", [])
        if tags:
            parts.append(" ".join(str(t) for t in tags))

        args = plugin.get("args", {})
        if isinstance(args, dict) and args:
            args_text = ", ".join(f"{k}: {v}" for k, v in args.items())
            parts.append(f"args: {args_text}")

        return " ".join(parts).strip()

    def index_plugins(self, plugins: Dict[str, Dict[str, Any]],
                      instructions: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Индексировать плагины в RAG (type_id='plugins').

        Args:
            plugins: dict {name: {description, short, instructions, tags, args, ...}}
                     — формат PluginLoader._plugins
            instructions: dict {name: markdown_text} — .md инструкции (LLM prompt)
                          — формат PluginLoader._instructions

        Returns:
            {success, indexed, total}
        """
        if not self._ready or not self._index:
            return {"success": False, "error": "VectorStore не инициализирован"}

        if not plugins:
            return {"success": True, "indexed": 0, "total": 0}

        instructions = instructions or {}

        # Batch embedding
        batch_texts: List[str] = []
        batch_names: List[str] = []

        for name, info in plugins.items():
            md_text = instructions.get(name, "")
            text = self._plugin_to_text(info, md_instruction=md_text)
            if text and len(text) >= 10:
                batch_texts.append(text[:MAX_TEXT_LENGTH])
                batch_names.append(name)

        if not batch_texts:
            return {"success": True, "indexed": 0, "total": len(plugins)}

        # Embed batch
        self._assert_owner_binding()
        embeddings = self._embedder.embed(batch_texts)
        self._assert_owner_binding()
        if not embeddings:
            return {"success": False, "error": "Embedding failed", "total": len(plugins)}

        indexed = 0
        for i, emb in enumerate(embeddings):
            if emb and i < len(batch_names):
                name = batch_names[i]
                entry_id = self._plugin_name_to_id(name)
                self._index.add(
                    type_id="plugins",
                    entry_id=entry_id,
                    embedding=emb,
                    title=f"plugin:{name}",
                    text_preview=batch_texts[i][:300],
                )
                indexed += 1

        log.ok("vector", f"Плагины проиндексированы: {indexed}/{len(plugins)}")
        return {"success": True, "indexed": indexed, "total": len(plugins)}

    def reindex_all(self, progress_fn=None) -> Dict[str, Any]:
        """Полная переиндексация всех сущностей.

        Args:
            progress_fn: Callback(current, total) для прогресса

        Returns:
            {success, indexed, errors, types}
        """
        if not self._ready or not self._entity_manager:
            return {"success": False, "error": "VectorStore не инициализирован"}

        log.action("vector", "Полная переиндексация")

        # Очищаем индекс
        self._index.clear()

        indexed = 0
        errors = 0
        type_stats = {}
        total = 0

        # Считаем общее количество
        for type_id in self._entity_manager.get_dynamic_types():
            if type_id not in self._indexable_types:
                continue
            try:
                result = self._entity_manager.list_entries(type_id, fields=["*"])
                total += len(result.get("items", []))
            except CoreStoreUnavailable:
                raise
            except Exception:
                pass

        current = 0
        for type_id in self._entity_manager.get_dynamic_types():
            if type_id not in self._indexable_types:
                continue

            try:
                result = self._entity_manager.list_entries(type_id, fields=["*"])
                entries = result.get("items", [])
            except CoreStoreUnavailable:
                raise
            except Exception as e:
                log.warn("vector", f"Ошибка чтения {type_id}: {e}")
                errors += 1
                continue

            type_count = 0
            # Batch embedding
            batch_texts = []
            batch_entries = []

            for entry in entries:
                text = self._entry_to_text(entry)
                if text and len(text) >= 10:
                    batch_texts.append(text)
                    batch_entries.append(entry)

                # Обрабатываем batch
                if len(batch_texts) >= MAX_BATCH_SIZE:
                    n = self._index_batch(type_id, batch_texts, batch_entries)
                    type_count += n
                    indexed += n
                    batch_texts = []
                    batch_entries = []

                current += 1
                if progress_fn and current % 10 == 0:
                    progress_fn(current, total)

            # Финальный batch
            if batch_texts:
                n = self._index_batch(type_id, batch_texts, batch_entries)
                type_count += n
                indexed += n

            if type_count > 0:
                type_stats[type_id] = type_count

        log.ok("vector", f"Переиндексация завершена: {indexed} документов, {errors} ошибок")
        return {
            "success": True,
            "indexed": indexed,
            "errors": errors,
            "types": type_stats,
            "total": total,
        }

    def _index_batch(self, type_id: str, texts: List[str], entries: List[dict]) -> int:
        """Индексировать batch текстов."""
        if not texts:
            return 0

        self._assert_owner_binding()
        embeddings = self._embedder.embed(texts)
        self._assert_owner_binding()
        if not embeddings:
            return 0

        count = 0
        for i, emb in enumerate(embeddings):
            if emb and i < len(entries):
                entry = entries[i]
                self._index.add(  # type: ignore[union-attr]
                    type_id=type_id,
                    entry_id=entry["id"],
                    embedding=emb,
                    title=entry.get("title", "")[:200],
                    text_preview=texts[i][:300],
                )
                count += 1

        return count

    def add_indexable_type(self, type_id: str):
        """Добавить тип в список индексируемых."""
        self._indexable_types.add(type_id)
        # Регистрируем хук если EntityManager доступен
        if self._entity_manager and self._ready:
            self._register_type_hook(self._entity_manager, type_id)

    def get_stats(self) -> Dict[str, Any]:
        """Статистика VectorStore."""
        if not self._ready or not self._index:
            return {
                "ready": False,
                "error": "VectorStore не инициализирован",
            }

        stats = self._index.stats()
        stats["ready"] = True
        stats["embed_model"] = self._embed_model
        stats["provider_type"] = self._embedder._provider_type
        stats["indexable_types"] = sorted(self._indexable_types)
        stats["hybrid_search"] = self._hybrid_config
        stats["autoindex"] = self._autoindex
        return stats

    def flush(self):
        """Принудительное сохранение индекса (NOP для SQLite)."""
        pass

    @property
    def ready(self) -> bool:
        return self._ready

    def get_context_for_query(self, query: str, max_items: int = 3) -> str:
        """Получить релевантный контекст для инъекции в system prompt.

        Возвращает отформатированный текст для LLM.
        """
        if not self._ready:
            return ""

        result = self.recall(query, top_k=max_items, min_score=0.35)
        if not result.get("success") or not result.get("results"):
            return ""

        lines = ["== РЕЛЕВАНТНЫЕ ВОСПОМИНАНИЯ =="]
        for r in result["results"]:
            score_pct = int(r["score"] * 100)
            lines.append(f"[{r['type']}] {r['title']} (сходство: {score_pct}%)")
            if r.get("content"):
                lines.append(f"  {r['content'][:300]}")
            elif r.get("description"):
                lines.append(f"  {r['description'][:300]}")
            elif r.get("text_preview"):
                lines.append(f"  {r['text_preview'][:300]}")
            lines.append("")
        lines.append("== КОНЕЦ ВОСПОМИНАНИЙ ==")

        return "\n".join(lines)

    # ═══════════════════════════════════════════
    #  Topic Vocabulary — семантические теги
    # ═══════════════════════════════════════════

    def _init_topic_vocabulary(self):
        """Вычислить embeddings для всех тем из TOPIC_VOCABULARY.

        Вызывается один раз при wire() в фоновом потоке.
        Результат: self._topic_embeddings = {topic: [float...]}
        """
        if not self._ready or not TOPIC_VOCABULARY:
            return

        try:
            # Batch embed всех тем за один запрос
            self._assert_owner_binding()
            embeddings = self._embedder.embed(TOPIC_VOCABULARY)
            self._assert_owner_binding()
            if not embeddings:
                log.warn("vector", "Topic Vocabulary: не удалось получить embeddings")
                return

            count = 0
            for topic, emb in zip(TOPIC_VOCABULARY, embeddings):
                if emb:
                    self._topic_embeddings[topic] = emb
                    count += 1

            if count > 0:
                log.ok("vector", f"Topic Vocabulary: {count} тем проиндексировано")
            else:
                log.warn("vector", "Topic Vocabulary: 0 тем проиндексировано")
        except CoreStoreUnavailable:
            log.warn("vector", "core-store-unavailable")
            return
        except Exception as e:
            log.warn("vector", f"Topic Vocabulary init error: {e}")

    def get_semantic_tags(self, type_id: str, entry_id: int,
                          top_k: int = 4, min_score: float = 0.3) -> List[str]:
        """Получить семантические теги для сущности.

        Проецирует RAG-вектор сущности на словарь тем (Topic Vocabulary).
        Возвращает top_k ближайших тем с score >= min_score.

        Args:
            type_id: Тип сущности
            entry_id: ID записи
            top_k: Максимум тегов
            min_score: Минимальный порог cosine similarity

        Returns:
            Список строк-тем (человекочитаемые теги)
        """
        if not self._topic_embeddings or not self._index:
            return []

        # Получаем вектор сущности из индекса
        entry_embedding = self._index.get_embedding(type_id, entry_id)
        if not entry_embedding:
            return []

        # Cosine similarity с каждой темой
        scores = []
        for topic, topic_emb in self._topic_embeddings.items():
            score = self._cosine_similarity(entry_embedding, topic_emb)
            if score >= min_score:
                scores.append((topic, score))

        scores.sort(key=lambda x: x[1], reverse=True)
        return [topic for topic, _ in scores[:top_k]]

    def get_semantic_tags_for_text(self, text: str,
                                    top_k: int = 4,
                                    min_score: float = 0.3) -> List[str]:
        """Получить семантические теги для произвольного текста.

        Полезно когда сущность ещё не проиндексирована, но текст уже есть.
        """
        if not self._topic_embeddings or not self._ready:
            return []

        self._assert_owner_binding()
        embeddings = self._embedder.embed([text[:MAX_TEXT_LENGTH]])
        self._assert_owner_binding()
        if not embeddings or not embeddings[0]:
            return []

        scores = []
        for topic, topic_emb in self._topic_embeddings.items():
            score = self._cosine_similarity(embeddings[0], topic_emb)
            if score >= min_score:
                scores.append((topic, score))

        scores.sort(key=lambda x: x[1], reverse=True)
        return [topic for topic, _ in scores[:top_k]]

    def search_by_semantic_tag(self, tag: str, *,
                                top_k: int = 5,
                                min_score: float = 0.3,
                                type_filter: str = "") -> Dict[str, Any]:
        """Найти все сущности, семантически близкие к теме.

        Если tag есть в TOPIC_VOCABULARY — использует предвычисленный embedding.
        Если нет — вычисляет embedding на лету (свободный текст).

        Returns:
            {success, tag, results_by_type: {type: [items]}, total, available_tags}
        """
        if not self._ready:
            return {"success": False, "error": "VectorStore не инициализирован"}

        # 1. Получить embedding темы
        if tag in self._topic_embeddings:
            query_embedding = self._topic_embeddings[tag]
        else:
            # Свободный текст — embed на лету
            self._assert_owner_binding()
            embeddings = self._embedder.embed([tag.strip()[:MAX_TEXT_LENGTH]])
            self._assert_owner_binding()
            if not embeddings or not embeddings[0]:
                return {"success": False, "error": "Не удалось получить embedding для темы"}
            query_embedding = embeddings[0]

        # 2. Поиск (берём больше, потом группируем по типам)
        results = self._index.search(  # type: ignore[union-attr]
            query_embedding=query_embedding,
            top_k=top_k * 3,
            min_score=min_score,
            type_filter=type_filter or None,
        )

        # 3. Группировка по типам + обогащение из EntityManager
        grouped: Dict[str, list] = {}
        for r in results:
            t = r["type"]
            if t not in grouped:
                grouped[t] = []
            if len(grouped[t]) < top_k:
                item = self._enrich_search_result(r)
                grouped[t].append(item)

        return {
            "success": True,
            "tag": tag,
            "results_by_type": grouped,
            "total": sum(len(v) for v in grouped.values()),
            "available_tags": sorted(self._topic_embeddings.keys()),
        }

    def _enrich_search_result(self, r: Dict) -> Dict:
        """Обогатить результат поиска полными данными из EntityManager."""
        item = {
            "type": r["type"],
            "entry_id": r["entry_id"],
            "title": r["title"],
            "score": r["score"],
        }

        if self._entity_manager:
            try:
                full = self._entity_manager.get_entry(r["type"], r["entry_id"])
                if full.get("success") and "entry" in full:
                    entry_data = full["entry"]
                    item["title"] = entry_data.get("title", r["title"])
                    item["description"] = entry_data.get("description", "")[:500]
                    data = entry_data.get("data", {})
                    if isinstance(data, dict):
                        item["category"] = data.get("category", "")
                        for key in ("thought", "summary", "lesson", "text"):
                            if key in data and data[key]:
                                item["content"] = str(data[key])[:500]
                                break
            except CoreStoreUnavailable:
                raise
            except Exception:
                pass

        if "description" not in item and "content" not in item:
            item["text_preview"] = r.get("text_preview", "")

        return item

    @property
    def topic_vocabulary_ready(self) -> bool:
        """Готов ли Topic Vocabulary (embeddings вычислены)."""
        return len(self._topic_embeddings) > 0

    @staticmethod
    def _cosine_similarity(a: List[float], b: List[float]) -> float:
        """Cosine similarity между двумя векторами."""
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = sum(x * x for x in a) ** 0.5
        norm_b = sum(x * x for x in b) ** 0.5
        return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0
