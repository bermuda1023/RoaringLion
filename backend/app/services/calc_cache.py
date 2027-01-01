"""Small in-memory cache for portfolio calculations.

A result is reused only when the inputs, fund settings, and engine revision match.
A saved change bumps the book revision, so the next view calculates again.
The cache holds a few responses and drops the oldest. It does not keep trial vectors.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Any, TypeVar

from app.models.domain import RunManifest

T = TypeVar("T")

ENGINE_REVISION = str(RunManifest.model_fields["engine_version"].default or "0.1.0-rust")
_MAX_ENTRIES = 4

_reason: ContextVar[str | None] = ContextVar("calc_reason", default=None)
_suppress: ContextVar[bool] = ContextVar("suppress_routine_records", default=False)
_no_reuse: ContextVar[bool] = ContextVar("no_result_reuse", default=False)
_lock = Lock()
_items: OrderedDict[str, Any] = OrderedDict()
_inflight: dict[str, Lock] = {}
_revision = 0


def current_reason() -> str | None:
    return _reason.get()


def routine_records_suppressed() -> bool:
    return _suppress.get()


@contextmanager
def calculation(reason: str):
    """Name what started a calculation. The audit row stores this text."""
    token = _reason.set(reason)
    try:
        yield
    finally:
        _reason.reset(token)


@contextmanager
def suppress_routine_records():
    """Skip routine rows for steps inside a calculation the page already records."""
    token = _suppress.set(True)
    try:
        yield
    finally:
        _suppress.reset(token)


@contextmanager
def no_result_reuse():
    """Calculate from the inputs at hand: no stored result is read and none is stored."""
    token = _no_reuse.set(True)
    try:
        yield
    finally:
        _no_reuse.reset(token)


def revision() -> int:
    with _lock:
        return _revision


def mark_results_stale() -> None:
    """A save marks cached figures out of date. It does not calculate."""
    global _revision
    with _lock:
        _revision += 1
        _items.clear()


def clear_result_cache() -> None:
    global _revision
    with _lock:
        _items.clear()
        _inflight.clear()
        _revision = 0


def deal_stamp(deals: Any) -> list[list[str]]:
    """Fingerprint the inputs a portfolio calculation reads from each deal."""
    rows: list[list[str]] = []
    for deal in deals or []:
        graph = getattr(deal, "graph", None)
        uplift = getattr(deal, "uplift_set", None)
        rows.append([
            str(getattr(deal, "programme_id", "") or ""),
            str(getattr(deal, "content_hash", "") or ""),
            str(getattr(deal, "version", "") or ""),
            str(getattr(deal, "status", "") or ""),
            str(getattr(deal, "sim_set_id", "") or ""),
            str(getattr(deal, "active_model_view", "") or ""),
            str(getattr(graph, "content_hash", "") or ""),
            str(getattr(uplift, "content_hash", "") or ""),
            str(getattr(deal, "signed_line", "") or ""),
            str(getattr(deal, "written_line", "") or ""),
            str(getattr(deal, "contract_signed_line", None)),
            str(getattr(deal, "contract_written_line", None)),
            str(getattr(deal, "estimated_signed_line", "") if getattr(deal, "estimated_signed_line", None) is not None else ""),
            str(getattr(deal, "direction", "") or ""),
            str(getattr(deal, "is_hedge", "")),
            str(getattr(deal, "retro_eligible", "")),
            str(getattr(deal, "limit", "") or ""),
            str(getattr(deal, "deposit_premium", "") or ""),
            str(getattr(deal, "brokerage_pct", 0.0) or 0.0),
            str(getattr(deal, "currency", "USD") or "USD"),
            "|".join(
                f"{getattr(m, 'vendor', '')}:{getattr(m, 'native_sim_set_id', '')}:{getattr(m, 'book_sim_set_id', '')}"
                for m in (getattr(deal, "model_views", None) or [])
            ),
        ])
    rows.sort()
    return rows


def yelt_stamp(tables: Any) -> list[list[str]]:
    return sorted(
        [str(sim_id), content_hash_of(table)]
        for sim_id, table in (tables or {}).items()
    )


def content_hash_of(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "content_hash", "") or "")


def result_key(kind: str, parts: dict[str, Any]) -> str:
    from app.services.lineage import canonical_hash

    # Callers pass their own "book" stamp. The revision must stay in the key,
    # otherwise a save that clears the cache can be followed by the old result.
    return canonical_hash({
        **parts,
        "kind": kind,
        "engine": ENGINE_REVISION,
        "revision": revision(),
    })


def cached_result(key: str) -> Any | None:
    if _no_reuse.get():
        return None
    with _lock:
        hit = _items.get(key)
        if hit is not None:
            _items.move_to_end(key)
        return hit


def remember_result(key: str, value: Any, *, built_revision: int | None = None) -> None:
    if _no_reuse.get():
        return
    with _lock:
        if built_revision is not None and built_revision != _revision:
            return
        _items[key] = value
        _items.move_to_end(key)
        while len(_items) > _MAX_ENTRIES:
            _items.popitem(last=False)


def serve_cached(key: str, compute: Callable[[], T]) -> T:
    """Return the stored result, or calculate once and store it."""
    with _lock:
        hit = _items.get(key)
        if hit is not None:
            _items.move_to_end(key)
            return hit
        gate = _inflight.get(key)
        leader = gate is None
        if leader:
            gate = Lock()
            _inflight[key] = gate
        built_revision = _revision
    assert gate is not None
    if not leader:
        with gate:
            with _lock:
                hit = _items.get(key)
                if hit is not None:
                    _items.move_to_end(key)
                    return hit
        return compute()
    with gate:
        try:
            value = compute()
        except Exception:
            raise
        else:
            with _lock:
                # A save during the calculation must not put the old result back.
                if built_revision == _revision:
                    _items[key] = value
                    _items.move_to_end(key)
                    while len(_items) > _MAX_ENTRIES:
                        _items.popitem(last=False)
            return value
        finally:
            with _lock:
                _inflight.pop(key, None)
