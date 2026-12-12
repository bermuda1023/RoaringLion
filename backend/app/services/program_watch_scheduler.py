"""One bounded programme-watch loop. Off unless deployment opts in.

Enabling an email or folder source does not start this loop and does not opt
into a recipe rerun. Shutdown sets the stop event and joins the current tick.
"""

from __future__ import annotations

import logging
import os
import threading

logger = logging.getLogger(__name__)

_TRUTHY = {"1", "true", "yes", "on"}
MIN_DEPLOYMENT_INTERVAL_SECONDS = 15.0
MAX_INTERVAL_SECONDS = 300.0
MIN_TEST_INTERVAL_SECONDS = 0.05


def env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in _TRUTHY


def deployment_opt_in() -> bool:
    """Process-level switch. Distinct from enabling a source."""
    return env_flag("ROARING_LION_PROGRAM_WATCH_SCHEDULER")


def synthetic_enabled() -> bool:
    """Fixture door. Tests set this. A deployment leaves it unset."""
    return env_flag("ROARING_LION_PROGRAM_WATCH_SYNTHETIC")


def deployment_interval_seconds() -> float:
    raw = os.getenv("ROARING_LION_PROGRAM_WATCH_INTERVAL_SECONDS", "60").strip()
    try:
        value = float(raw)
    except ValueError:
        value = 60.0
    return float(min(MAX_INTERVAL_SECONDS, max(MIN_DEPLOYMENT_INTERVAL_SECONDS, value)))


class ProgramWatchRunner:
    """Single thread. A tick already in progress is not started again."""

    def __init__(self, service: object) -> None:
        self._service = service
        self._stop = threading.Event()
        self._gate = threading.Lock()
        self._tick_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.interval_seconds = 0.0

    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self, *, interval_seconds: float | None = None) -> bool:
        """Start the loop. A second call while it is alive does nothing."""
        with self._gate:
            if self.running():
                return False
            if interval_seconds is None:
                self.interval_seconds = deployment_interval_seconds()
            else:
                self.interval_seconds = float(
                    min(MAX_INTERVAL_SECONDS, max(MIN_TEST_INTERVAL_SECONDS, interval_seconds))
                )
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="program-watch", daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> None:
        """Ask the loop to exit and wait for the current tick to finish."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        with self._gate:
            if self._thread is thread and not self.running():
                self._thread = None
                self.interval_seconds = 0.0

    def try_lock(self, timeout: float | None = None) -> bool:
        if timeout is None:
            return self._tick_lock.acquire(blocking=False)
        return self._tick_lock.acquire(timeout=timeout)

    def unlock(self) -> None:
        self._tick_lock.release()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.try_lock():
                try:
                    self._service._tick_once()
                except Exception:
                    logger.exception("Programme watch tick failed")
                finally:
                    self.unlock()
            if self._stop.wait(self.interval_seconds):
                return
