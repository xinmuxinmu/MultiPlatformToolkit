"""Amap daily runner, active only while the toolkit service is running."""
from __future__ import annotations

import logging
import threading

from . import core

_LOG = logging.getLogger(__name__)


class DailyScheduler:
    def __init__(self, service=None, interval=20):
        self.service = service if service is not None else core.SERVICE
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    def tick(self, current=None):
        return self.service.trigger_due(current)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                # Never log the original exception: transports may carry credentials.
                _LOG.warning("高德每日自动化检查失败，将在下一轮检查。")
            self._stop.wait(self.interval)

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="amap-schedule", daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=2)


SCHEDULER = DailyScheduler()
start_scheduler = SCHEDULER.start
stop_scheduler = SCHEDULER.stop
