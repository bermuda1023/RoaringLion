"""Small process-local TTL cache for live weather feeds.

Ported from ExposureEclipse (`backend/app/services/ttl_cache.py`).
Callers must store only successful payloads so transient upstream outages
or 404s during genesis do not stick for the life of the process.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Generic, Iterator, TypeVar

K = TypeVar("K")
V = TypeVar("V")


class PayloadTooLarge(ValueError):
    """Raised when an upstream HTTP response exceeds its memory-budget byte cap."""


def read_bounded(resp, max_bytes: int) -> bytes:
    """Read at most ``max_bytes`` from a file-like HTTP response.

    Raises ``PayloadTooLarge`` if the stream yields more than ``max_bytes`` bytes.
    Falls back cleanly to ``resp.read()`` for minimal test doubles whose ``read``
    signature accepts no size argument, while still enforcing ``max_bytes``.
    """
    try:
        data = resp.read(max_bytes + 1)
    except TypeError:
        data = resp.read()
    if isinstance(data, str):
        data = data.encode("utf-8", errors="replace")
    if len(data) > max_bytes:
        raise PayloadTooLarge(f"response exceeded {max_bytes:,} byte cap")
    return data


def iter_bounded_lines(
    resp,
    max_bytes: int,
    *,
    encoding: str = "utf-8",
    errors: str = "replace",
    chunk_bytes: int = 65_536,
) -> Iterator[str]:
    """Stream text lines from an HTTP response without buffering the whole payload.

    Raises ``PayloadTooLarge`` if total bytes read exceed ``max_bytes``.
    """
    total = 0
    buf = b""
    while True:
        try:
            chunk = resp.read(chunk_bytes)
        except TypeError:
            chunk = resp.read()
            if isinstance(chunk, str):
                chunk = chunk.encode(encoding, errors=errors)
            total += len(chunk)
            if total > max_bytes:
                raise PayloadTooLarge(f"response exceeded {max_bytes:,} byte cap")
            for line in chunk.decode(encoding, errors=errors).splitlines():
                yield line
            return
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode(encoding, errors=errors)
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLarge(f"response exceeded {max_bytes:,} byte cap")
        buf += chunk
        lines = buf.split(b"\n")
        buf = lines.pop()
        for raw in lines:
            yield raw.rstrip(b"\r").decode(encoding, errors=errors)
    if buf:
        yield buf.rstrip(b"\r").decode(encoding, errors=errors)


class TtlCache(Generic[K, V]):
    def __init__(self, ttl_s: float, maxsize: int = 32) -> None:
        self.ttl_s = ttl_s
        self.maxsize = maxsize
        self._data: OrderedDict[K, tuple[float, V]] = OrderedDict()

    def get(self, key: K) -> V | None:
        item = self._data.get(key)
        if item is None:
            return None
        expires, value = item
        if time.monotonic() > expires:
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return value

    def set(self, key: K, value: V) -> None:
        now = time.monotonic()
        # Evict expired entries first so stale payloads do not linger in RAM.
        expired = [k for k, (exp, _v) in self._data.items() if now > exp]
        for k in expired:
            self._data.pop(k, None)
        self._data[key] = (now + self.ttl_s, value)
        self._data.move_to_end(key)
        while len(self._data) > self.maxsize:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()
