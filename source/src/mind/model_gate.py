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

С корнем данных каждый слот также захватывает блокировку ОС. Её разделяют
контуры и процесс постоянной сборки графа. ОС снимает блокировку при закрытии
дескриптора, в том числе при завершении процесса.
"""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import threading
import time
from contextlib import contextmanager
from typing import BinaryIO, Dict, Iterator, Mapping, Optional


class ModelGate:
    """Координатор разделяемых LLM-моделей."""

    def __init__(
        self,
        *,
        default_capacity: int = 1,
        capacity_overrides: Optional[Mapping[str, int]] = None,
        lock_root: Optional[os.PathLike | str] = None,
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
        self._lock_root = Path(lock_root).resolve() / '_activity' / 'model-gate' if lock_root else None
        self._handles: Dict[str, list[BinaryIO]] = {}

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
        deadline = None if timeout is None else time.monotonic() + timeout
        if not sem.acquire(timeout=timeout):
            return False
        if self._lock_root is None:
            return True
        try:
            handle = self._acquire_file(key, deadline)
        except BaseException:
            sem.release()
            raise
        if handle is None:
            sem.release()
            return False
        with self._lock:
            self._handles.setdefault(key, []).append(handle)
        return True

    def release(self, key: Optional[str]) -> None:
        """Освободить слот. Пустой/None ключ — no-op."""
        if not key:
            return
        with self._lock:
            sem = self._sems.get(key)
            handles = self._handles.get(key)
            handle = handles.pop() if handles else None
        if sem is not None:
            if self._lock_root is not None and handle is None:
                raise ValueError("No acquired model slot")
            try:
                if handle is not None:
                    handle.close()
            finally:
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

    @contextmanager
    def try_guard(self, key: Optional[str]) -> Iterator[bool]:
        """Try one acquisition without waiting for an occupied model."""
        acquired = self.acquire(key, timeout=0)
        try:
            yield acquired
        finally:
            if acquired:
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

    def _acquire_file(self, key: str, deadline: Optional[float]) -> Optional[BinaryIO]:
        folder = self._lock_root
        assert folder is not None
        folder.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(key.encode("utf-8")).hexdigest()
        while True:
            for number in range(self.capacity(key)):
                handle = _try_lock(folder / f"{name}.{number}.lock")
                if handle is not None:
                    return handle
            # File slots can be released by another process. Block only
            # callers which requested a wait; graph work uses try_guard.
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return None
            time.sleep(.05 if remaining is None else min(.05, remaining))


def _try_lock(path: Path) -> Optional[BinaryIO]:
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException as error:
        handle.close()
        if isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EAGAIN):
            return None
        raise
    return handle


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
