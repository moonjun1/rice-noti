"""
Noon + polling scheduler.

Provides two independent scheduling components:

NoonScheduler
    Fires a callback once per day at a configurable hour (default 12:00 KST).
    Uses timezone-aware time comparison so the correct local time is honoured
    regardless of the host system's timezone setting.
    Runs the callback in a daemon background thread.

PollingScheduler
    Calls a callback every N minutes in the foreground (blocking) or as a
    background daemon thread.  Used by the polling loop in main.py.

Both schedulers accept plain callables (sync functions).  Async coroutines
are run via a fresh event loop created in the background thread.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from datetime import datetime
from typing import Callable, Optional

import pytz

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal helper: run a callable (sync or async) safely
# ---------------------------------------------------------------------------


def _invoke(callback: Callable) -> None:
    """Invoke *callback*, handling both sync and async callables."""
    try:
        result = callback()
        if inspect.iscoroutine(result):
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(result)
            finally:
                loop.close()
                asyncio.set_event_loop(None)
    except Exception as exc:
        logger.error("Scheduler callback raised an exception: %s", exc, exc_info=True)


# ---------------------------------------------------------------------------
# NoonScheduler
# ---------------------------------------------------------------------------


class NoonScheduler:
    """
    Fires *callback* once per calendar day at *hour*:00 in *timezone*.

    Internally polls the target timezone's current time every second from a
    daemon thread, so it is reliable even when the host system timezone differs
    from *timezone*.

    Usage::

        def my_task():
            ...

        sched = NoonScheduler(callback=my_task, hour=12, timezone="Asia/Seoul")
        sched.start()   # non-blocking
        ...
        sched.stop()    # graceful shutdown
    """

    def __init__(
        self,
        callback: Callable,
        hour: int = 12,
        minute: int = 20,
        timezone: str = "Asia/Seoul",
    ) -> None:
        if not 0 <= hour <= 23:
            raise ValueError(f"hour must be between 0 and 23, got {hour}")
        if not 0 <= minute <= 59:
            raise ValueError(f"minute must be between 0 and 59, got {minute}")
        self._callback = callback
        self._hour = hour
        self._minute = minute
        self._tz = pytz.timezone(timezone)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_fired_date: str = ""

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start the scheduler in a daemon thread (non-blocking)."""
        if self._thread and self._thread.is_alive():
            logger.warning("NoonScheduler is already running — ignoring start().")
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="noon-scheduler",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "NoonScheduler started — will fire daily at %02d:%02d %s",
            self._hour,
            self._minute,
            self._tz.zone,
        )

    def stop(self) -> None:
        """Signal the scheduler thread to stop and wait up to 5 seconds."""
        logger.info("Stopping NoonScheduler...")
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        logger.info("NoonScheduler stopped.")

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def next_run_str(self) -> str:
        """Human-readable string describing the next scheduled fire time."""
        now = datetime.now(self._tz)
        target = now.replace(hour=self._hour, minute=self._minute, second=0, microsecond=0)
        if now >= target:
            # Already past today's slot — next run is tomorrow
            from datetime import timedelta
            target += timedelta(days=1)
        return target.strftime("%Y-%m-%d %H:%M %Z")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        logger.debug("NoonScheduler thread started (TZ=%s)", self._tz.zone)
        while not self._stop_event.is_set():
            self._check_and_fire()
            time.sleep(1)
        logger.debug("NoonScheduler thread exiting")

    def _check_and_fire(self) -> None:
        """Fire the callback if the current time matches the target hour:minute."""
        now = datetime.now(self._tz)
        if now.hour == self._hour and now.minute == self._minute:
            date_str = now.strftime("%Y-%m-%d")
            if self._last_fired_date != date_str:
                self._last_fired_date = date_str
                logger.info(
                    "NoonScheduler firing at %s",
                    now.strftime("%Y-%m-%d %H:%M:%S %Z"),
                )
                _invoke(self._callback)


# ---------------------------------------------------------------------------
# PollingScheduler
# ---------------------------------------------------------------------------


class PollingScheduler:
    """
    Calls *callback* every *interval_minutes* minutes in a daemon thread.

    Usage::

        def check():
            ...

        sched = PollingScheduler(callback=check, interval_minutes=15)
        sched.start()   # non-blocking
        ...
        sched.stop()
    """

    def __init__(self, callback: Callable, interval_minutes: int = 15) -> None:
        if interval_minutes < 1:
            raise ValueError(f"interval_minutes must be >= 1, got {interval_minutes}")
        self._callback = callback
        self._interval = interval_minutes * 60
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            logger.warning("PollingScheduler is already running — ignoring start().")
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="polling-scheduler",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "PollingScheduler started — interval: %d minutes",
            self._interval // 60,
        )

    def stop(self) -> None:
        logger.info("Stopping PollingScheduler...")
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=self._interval + 5)
        logger.info("PollingScheduler stopped.")

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        logger.debug("PollingScheduler thread started")
        # Fire immediately on first start, then wait for the interval
        _invoke(self._callback)
        while not self._stop_event.wait(timeout=self._interval):
            _invoke(self._callback)
        logger.debug("PollingScheduler thread exiting")
