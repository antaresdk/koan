"""model_gate.py — общий шлюз на разделяемый ресурс (LLM-модель).

Логика:
- Если две задачи приходят с одним и тем же `key` (= имя физической
  LLM-модели после резолва контура) — они выполняются по очереди
  через `BoundedSemaphore(capacity)` для этого ключа.
- Если ключи разные — задачи параллельны (каждая модель — свой gate).
- Пустой/None ключ — gate не применяется (ничего не блокирует).

Пример:

    gate = ModelGate(default_capacity=1)

    # Эти две сериализуются — разделяют один gate:
    with gate.guard("gpt-4o"):
        run_task_a()
    with gate.guard("gpt-4o"):
        run_task_b()

    # Эти параллельны (разные ключи):
    with gate.guard("ollama:gemma3"):
        ...

    # Без сериализации:
    with gate.guard(None):
        ...

Capacity per-key:

    gate = ModelGate(default_capacity=1, capacity_overrides={"pool:fast": 4})
    # ключ "pool:fast" пропускает до 4 параллельных, остальные — по 1.

Дизайн-заметки:
- `BoundedSemaphore` чтобы release без acquire падал с ValueError
  (помогает ловить ошибки в worker'ах).
- Lock на словаре семафоров — only когда создаём новый ключ; acquire
  идёт уже без него (блокировка только в семафоре).
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Dict, Iterator, Mapping, Optional


class ModelGate:
    """Координатор разделяемых LLM-моделей."""

    def __init__(
        self,
        *,
        default_capacity: int = 1,
        capacity_overrides: Optional[Mapping[str, int]] = None,
    ) -> None:
        if default_capacity < 1:
            raise ValueError(
                f"default_capacity must be >=1, got {default_capacity}",
            )
        self._default_capacity = default_capacity
        self._overrides: Dict[str, int] = dict(capacity_overrides or {})
        for k, v in self._overrides.items():
            if v < 1:
                raise ValueError(
                    f"capacity for {k!r} must be >=1, got {v}",
                )
        self._sems: Dict[str, threading.BoundedSemaphore] = {}
        self._lock = threading.Lock()

    # ── public API ────────────────────────────────────────────────

    def capacity(self, key: str) -> int:
        """Сколько одновременных задач разрешено для данного ключа."""
        return self._overrides.get(key, self._default_capacity)

    def acquire(self, key: Optional[str], *, timeout: Optional[float] = None) -> bool:
        """Захватить слот по ключу. Пустой/None ключ — no-op (True).

        Returns:
            True — слот захвачен; False — таймаут.
        """
        if not key:
            return True
        sem = self._get_or_create(key)
        if timeout is None:
            sem.acquire()
            return True
        return sem.acquire(timeout=timeout)

    def release(self, key: Optional[str]) -> None:
        """Освободить слот. Пустой/None ключ — no-op."""
        if not key:
            return
        with self._lock:
            sem = self._sems.get(key)
        if sem is not None:
            sem.release()

    @contextmanager
    def guard(self, key: Optional[str]) -> Iterator[None]:
        """Контекст-менеджер — захват/освобождение слота.

        Корректно работает с None/'' (просто проходит насквозь).
        """
        acquired = self.acquire(key)
        try:
            yield
        finally:
            if acquired and key:
                self.release(key)

    # ── observability ─────────────────────────────────────────────

    def known_keys(self) -> tuple[str, ...]:
        """Ключи, для которых уже создан семафор (для метрик/тестов)."""
        with self._lock:
            return tuple(self._sems.keys())

    # ── internals ─────────────────────────────────────────────────

    def _get_or_create(self, key: str) -> threading.BoundedSemaphore:
        with self._lock:
            sem = self._sems.get(key)
            if sem is None:
                sem = threading.BoundedSemaphore(self.capacity(key))
                self._sems[key] = sem
            return sem


# ── helpers ───────────────────────────────────────────────────────


def derive_lock_key(model: str) -> str:
    """Вывести lock-ключ из имени модели.

    Сейчас: имя модели в lower-case, без пробелов. Пустая строка → "".
    Это означает: одинаковая модель в двух контурах → один ключ →
    автоматическая сериализация.

    В будущем сюда можно вкрутить группировку по провайдеру (например,
    `ollama:*` группировать в один gate, чтобы вся локальная GPU
    разделялась) — это будет точечный апгрейд без изменения вызовов.
    """
    if not model:
        return ""
    return model.strip().lower()
