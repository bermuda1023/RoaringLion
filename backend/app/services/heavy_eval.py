"""Concurrency gate for heavy year-event evaluations across Cloud and On-Premise profiles.

On ``starter_cloud`` (default 2 GB API host), runs one heavy evaluation at a time and trims
freed pages afterwards. On ``onprem`` and ``enterprise_cloud``, scales concurrently via a
bounded semaphore sized to available host RAM and skips per-request ``malloc_trim`` churn.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import TypeVar

from app.services.runtime_profile import get_runtime_profile
from app.services.sim_sets import _trim_memory

_LOCK = threading.Lock()
_SEMAPHORE_GUARD = threading.Lock()
_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {}


def _gate_for(concurrency: int) -> threading.Lock | threading.BoundedSemaphore:
    if concurrency <= 1:
        return _LOCK
    with _SEMAPHORE_GUARD:
        sem = _SEMAPHORES.get(concurrency)
        if sem is None:
            sem = threading.BoundedSemaphore(concurrency)
            _SEMAPHORES[concurrency] = sem
        return sem


@contextmanager
def heavy_eval() -> Iterator[None]:
    """Acquire a heavy-simulation slot according to active runtime profile."""
    prof = get_runtime_profile()
    gate = _gate_for(prof.heavy_concurrency)
    gate.acquire()
    try:
        yield
    finally:
        try:
            if prof.trim_memory_after_eval:
                _trim_memory()
        finally:
            gate.release()


_F = TypeVar("_F", bound=Callable)


def single_flight(fn: _F) -> _F:
    """Serialize a sync route with the other heavy evaluations."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        with heavy_eval():
            return fn(*args, **kwargs)

    return wrapper  # type: ignore[return-value]
