"""One heavy year-event evaluation at a time on the 2 GB API host.

Sync routes run together on the thread pool. Deal analytics, the programme DAG,
layer-peril expected loss, and Pareto calibration each hold large NumPy copies.
This lock keeps those walks from stacking, and returns freed pages afterwards.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import TypeVar

from app.services.sim_sets import _trim_memory

_LOCK = threading.Lock()


@contextmanager
def heavy_eval() -> Iterator[None]:
    """Run one heavy simulation. Overlapping callers wait, then memory is trimmed."""
    _LOCK.acquire()
    try:
        yield
    finally:
        try:
            _trim_memory()
        finally:
            _LOCK.release()


_F = TypeVar("_F", bound=Callable)


def single_flight(fn: _F) -> _F:
    """Serialize a sync route with the other heavy evaluations."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        with heavy_eval():
            return fn(*args, **kwargs)

    return wrapper  # type: ignore[return-value]
