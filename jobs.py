"""Фоновий збір даних у процесі сервера: ручний запуск з адмінки і щоденний розклад."""

from __future__ import annotations

import logging
import os
import threading
from collections import deque
from datetime import datetime, time as dtime, timedelta
from typing import Any

import storage
from config import KYIV, load_settings, now_kyiv

log = logging.getLogger(__name__)


class _ThreadLogHandler(logging.Handler):
    """Збирає записи логу лише з потоку збору (для показу в адмінці)."""

    def __init__(self, sink: deque[str], thread_id: int) -> None:
        super().__init__(logging.INFO)
        self.sink = sink
        self.thread_id = thread_id
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread == self.thread_id:
            self.sink.append(self.format(record))


class CollectionRunner:
    """Запускає pipeline.collect_all в окремому потоці; одночасно лише один збір."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.log_lines: deque[str] = deque(maxlen=400)
        self.state: dict[str, Any] = {
            "running": False, "reason": None, "sources": None,
            "started_at": None, "finished_at": None, "failed": None,
        }

    @property
    def running(self) -> bool:
        """Чи триває збір зараз."""
        return bool(self._thread and self._thread.is_alive())

    def start(self, sources: list[str] | None = None, reason: str = "вручну") -> bool:
        """Запускає збір; False, якщо збір уже триває."""
        with self._lock:
            if self.running:
                return False
            self.log_lines.clear()
            self.state.update(
                running=True, reason=reason, sources=sources,
                started_at=now_kyiv().isoformat(timespec="seconds"), finished_at=None, failed=None,
            )
            self._thread = threading.Thread(target=self._run, args=(sources,), name="collector", daemon=True)
            self._thread.start()
            return True

    def _run(self, sources: list[str] | None) -> None:
        import pipeline  # локальний імпорт, щоб сервер стартував навіть без pytrends

        handler = _ThreadLogHandler(self.log_lines, threading.get_ident())
        root = logging.getLogger()
        root.addHandler(handler)
        failed = True
        try:
            _, failed = pipeline.collect_all(load_settings(), sources)
        except Exception:  # noqa: BLE001
            log.exception("Збір упав")
        finally:
            root.removeHandler(handler)
            self.state.update(running=False, failed=failed, finished_at=now_kyiv().isoformat(timespec="seconds"))

    def snapshot(self) -> dict[str, Any]:
        """Стан для адмінки."""
        return {**self.state, "running": self.running, "log": list(self.log_lines)}


def parse_schedule(value: str) -> dtime:
    """'07:15' -> time(7, 15)."""
    hours, minutes = value.strip().split(":")
    return dtime(int(hours), int(minutes))


class DailyScheduler(threading.Thread):
    """Щодня запускає збір у заданий час за Києвом; після сну Mac наздоганяє пропущене."""

    def __init__(self, runner: CollectionRunner, at: dtime) -> None:
        super().__init__(name="scheduler", daemon=True)
        self.runner = runner
        self.at = at
        self._stop = threading.Event()
        self.next_run: datetime | None = None

    def _next_after(self, moment: datetime) -> datetime:
        candidate = moment.replace(hour=self.at.hour, minute=self.at.minute, second=0, microsecond=0)
        return candidate if candidate > moment else candidate + timedelta(days=1)

    def _missed_today(self) -> bool:
        """Сьогодні після часу розкладу ще не було спроби збору Trends."""
        now = now_kyiv()
        if now.time() < self.at:
            return False
        checked = (storage.load_status().get("trends") or {}).get("checked_at")
        if not checked:
            return True
        return datetime.fromisoformat(checked).astimezone(KYIV).date() < now.date()

    def run(self) -> None:
        if self._stop.wait(60) is False and self._missed_today():
            log.info("Розклад: сьогоднішній збір пропущено, запускаю зараз")
            self.runner.start(reason="розклад (надолуження)")
        self.next_run = self._next_after(now_kyiv())
        log.info("Розклад: наступний збір %s", self.next_run.strftime("%d.%m %H:%M"))
        while not self._stop.wait(60):
            if now_kyiv() >= self.next_run:
                if not self.runner.start(reason="розклад"):
                    log.info("Розклад: збір уже триває, пропускаю")
                self.next_run = self._next_after(now_kyiv())

    def stop(self) -> None:
        """Зупиняє планувальник."""
        self._stop.set()


runner = CollectionRunner()
scheduler: DailyScheduler | None = None


def start_scheduler() -> DailyScheduler | None:
    """Стартує планувальник, якщо SCHEDULE_ENABLED не вимкнено."""
    global scheduler
    if os.getenv("SCHEDULE_ENABLED", "1").strip().lower() in ("0", "false", "no"):
        log.info("Розклад вимкнено (SCHEDULE_ENABLED=0)")
        return None
    if scheduler is None:
        scheduler = DailyScheduler(runner, parse_schedule(os.getenv("SCHEDULE_TIME", "07:15")))
        scheduler.start()
    return scheduler
