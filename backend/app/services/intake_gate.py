"""One submission ingest at a time, off the API event loop.

The production API is a single uvicorn worker on one CPU. Parsing and provider
calls take this slot on a worker thread so health checks and other clients
stay schedulable. Note refresh keeps the slot after the upload response returns.
"""

from __future__ import annotations

import gc
import logging
import threading
import time
from collections.abc import Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Binary semaphore: a second release is a bug, not a silent extra permit.
ingest_lock = threading.BoundedSemaphore(1)
_note_threads: list[threading.Thread] = []
_note_threads_guard = threading.Lock()


def acquire_ingest_slot() -> None:
    ingest_lock.acquire()


def release_ingest_slot() -> None:
    ingest_lock.release()


def run_exclusive(fn: Callable[..., T], /, *args: object, **kwargs: object) -> T:
    """Run one heavy intake or upload job. Other jobs wait. The event loop does not."""
    with ingest_lock:
        return fn(*args, **kwargs)


def schedule_note_refresh(refresh: Callable[[], None]) -> None:
    """Caller holds the ingest slot. The thread releases it when refresh finishes.

    The upload response is sent without waiting for this thread.
    """

    def _run() -> None:
        try:
            refresh()
        except Exception:
            logger.exception("Background note refresh failed")
        finally:
            gc.collect()
            release_ingest_slot()

    thread = threading.Thread(target=_run, name="intake-note-refresh", daemon=True)
    with _note_threads_guard:
        _note_threads.append(thread)
    thread.start()


def wait_for_note_refresh(timeout: float = 30.0) -> None:
    """Join note-refresh threads started so far. Tests use this; the request path does not."""
    deadline = time.monotonic() + timeout
    while True:
        with _note_threads_guard:
            alive = [thread for thread in _note_threads if thread.is_alive()]
            _note_threads[:] = alive
        if not alive:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("background note refresh did not finish")
        alive[0].join(remaining)
