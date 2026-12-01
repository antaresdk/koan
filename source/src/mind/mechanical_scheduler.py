"""
mechanical_scheduler.py — MechanicalScheduler: встроенные периодические задачи.

Два «автоматических» планировщика в системе — оба не трогают LLM:

  1. ScheduledActionManager (scheduler.py)
     • Персистентные действия пользователя (actions.json)
     • action = tool-call JSON / описание
     • Редактируется через GUI, пережило рестарт
     • Примеры: Channel Sync, Device Patterns

  2. MechanicalScheduler (этот файл)
     • Встроенные Python-коллбэки (in-memory)
     • Регистрируются кодом на старте
     • Идеально для мониторинга, бэкапов, housekeeping на чистой логике
     • Не пишется на диск — перечитывается при запуске

Всё, что финализируется через LLM — живёт в CognitiveBalancer (reflections/balancer.py).

Usage:
    ms = MechanicalScheduler()
    ms.register("monitor_channels", interval=60.0,
                callback=self._do_monitor,
                condition=lambda: self._has_channels())
    ...
    # в engine loop:
    for job in ms.get_due_jobs():
        try:
            job.run()
        except Exception as e:
            log.warn("mech_sched", f"{job.name}: {e}")
"""

import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional


@dataclass
class MechanicalJob:
    """Одна механическая задача."""
    name: str
    interval: float                    # секунды между запусками
    callback: Callable[[], None]
    condition: Optional[Callable[[], bool]] = None   # гейт запуска
    enabled: bool = True
    last_run: float = 0.0              # monotonic() timestamp
    run_count: int = 0
    last_error: Optional[str] = None
    last_duration: float = 0.0
    description: str = ""

    def is_due(self, now: float) -> bool:
        if not self.enabled:
            return False
        if now - self.last_run < self.interval:
            return False
        if self.condition is not None:
            try:
                if not self.condition():
                    return False
            except Exception:
                return False
        return True

    def run(self):
        """Выполнить callback, обновить статистику."""
        started = time.monotonic()
        self.last_run = started
        self.run_count += 1
        try:
            self.callback()
            self.last_error = None
        except Exception as e:
            self.last_error = str(e)
            raise
        finally:
            self.last_duration = time.monotonic() - started


class MechanicalScheduler:
    """Реестр встроенных периодических задач."""

    def __init__(self):
        self._jobs: Dict[str, MechanicalJob] = {}

    def register(self,
                 name: str,
                 interval: float,
                 callback: Callable[[], None],
                 *,
                 condition: Optional[Callable[[], bool]] = None,
                 enabled: bool = True,
                 description: str = "",
                 initial_delay: float = 0.0) -> MechanicalJob:
        """Зарегистрировать/перезаписать задачу.

        Args:
            name: уникальное имя
            interval: секунды между запусками (>= 1.0)
            callback: функция без аргументов
            condition: опциональный предикат — запускать только если True
            enabled: активна ли при старте
            description: человекочитаемое описание
            initial_delay: отложить первый запуск на N секунд (default 0 — сразу due)
        """
        if interval < 1.0:
            raise ValueError("interval must be >= 1.0 seconds")
        now = time.monotonic()
        # last_run сдвигаем назад так, чтобы следующий due был через initial_delay
        last_run = now - interval + initial_delay
        job = MechanicalJob(
            name=name,
            interval=float(interval),
            callback=callback,
            condition=condition,
            enabled=enabled,
            last_run=last_run,
            description=description,
        )
        self._jobs[name] = job
        return job

    def unregister(self, name: str) -> bool:
        return self._jobs.pop(name, None) is not None

    def get(self, name: str) -> Optional[MechanicalJob]:
        return self._jobs.get(name)

    def set_enabled(self, name: str, enabled: bool) -> bool:
        job = self._jobs.get(name)
        if not job:
            return False
        job.enabled = bool(enabled)
        return True

    def list_jobs(self) -> List[MechanicalJob]:
        return list(self._jobs.values())

    def get_due_jobs(self) -> List[MechanicalJob]:
        """Вернуть задачи, у которых подошёл интервал и выполнено условие."""
        now = time.monotonic()
        return [j for j in self._jobs.values() if j.is_due(now)]

    def seconds_until_next_due(self, now: Optional[float] = None) -> Optional[float]:
        """Сколько секунд до ближайшей задачи по интервалу; None — задач нет.

        Условие (`condition`) здесь НЕ проверяется: оно может стоить дорого и иметь
        побочные действия, а вызывающему нужна не гарантия запуска, а срок, дольше
        которого спать нельзя. Задача с неверным условием просто разбудит цикл и не
        выполнится — это дешевле, чем проспать её на порядок (T-2562).
        """
        now = time.monotonic() if now is None else float(now)
        waits = [max(0.0, j.interval - (now - j.last_run))
                 for j in self._jobs.values() if j.enabled]
        return min(waits) if waits else None

    def tick(self, on_error: Optional[Callable[[MechanicalJob, Exception], None]] = None) -> int:
        """Выполнить все due-задачи. Возвращает количество запущенных."""
        ran = 0
        for job in self.get_due_jobs():
            try:
                job.run()
                ran += 1
            except Exception as e:
                if on_error is not None:
                    try:
                        on_error(job, e)
                    except Exception:
                        pass
        return ran

    def stats(self) -> Dict[str, dict]:
        """Снимок состояния всех задач — для GUI/диагностики."""
        now = time.monotonic()
        return {
            j.name: {
                "interval": j.interval,
                "enabled": j.enabled,
                "run_count": j.run_count,
                "last_error": j.last_error,
                "last_duration": j.last_duration,
                "seconds_until_due": max(0.0, j.interval - (now - j.last_run)),
                "description": j.description,
            }
            for j in self._jobs.values()
        }
