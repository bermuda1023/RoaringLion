"""Cloud-agnostic authenticated HTTP compute worker transport (AWS / Azure / GCP / On-Prem).

Replaces Modal in corporate environments where data must stay inside the customer's private
VPC or on-premise network:
- Uses strict JSON + base64 byte-buffer envelopes (zero Python ``pickle`` RCE surface).
- Compresses wire payloads with gzip and enforces streaming decompression size caps to defeat
  gzip decompression bombs.
- Authenticates requests with timestamped + nonce-bound HMAC-SHA256 (``X-Kraken-Timestamp`` +
  ``X-Kraken-Nonce`` + ``X-Kraken-Signature``) over ``"{ts}.{nonce}." + raw_body``, paired with
  a bounded TTL nonce cache on the worker to defeat both cross-window and intra-window replays.
- Never logs or echoes ``KRAKEN_WORKER_SECRET``.
"""

from __future__ import annotations

import base64
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextvars import ContextVar, Token
import gzip
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any

import httpx

WORKER_URL_ENV = "KRAKEN_WORKER_URL"
WORKER_SECRET_ENV = "KRAKEN_WORKER_SECRET"
WORKER_PAGE_CALC_ENV = "KRAKEN_WORKER_PAGE_CALC"
WORKER_CPU_CORES_ENV = "KRAKEN_WORKER_CPU_CORES"
WORKER_MEMORY_GB_ENV = "KRAKEN_WORKER_MEMORY_GB"
WORKER_TIMEOUT_ENV = "KRAKEN_WORKER_TIMEOUT_S"
WORKER_MAX_SKEW_ENV = "KRAKEN_WORKER_MAX_SKEW_S"
WORKER_MAX_BODY_MB_ENV = "KRAKEN_WORKER_MAX_BODY_MB"
WORKER_MAX_DECOMPRESSED_MB_ENV = "KRAKEN_WORKER_MAX_DECOMPRESSED_MB"
WORKER_SHARED_STORAGE_ENV = "KRAKEN_WORKER_USE_SHARED_STORAGE"
WORKER_SHARED_DATA_DIR_ENV = "KRAKEN_SHARED_DATA_DIR"

DEFAULT_WORKER_CPU_CORES = 16
DEFAULT_WORKER_MEMORY_GB = 64
DEFAULT_WORKER_TIMEOUT_S = 300.0
DEFAULT_WORKER_MAX_SKEW_S = 300
DEFAULT_MAX_BODY_MB = 256
DEFAULT_MAX_DECOMPRESSED_MB = 512

_B64_TAG = "__kraken_b64_bytes__"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

# Optional in-process transport hook for deterministic unit/integration testing via ASGI TestClient
_CUSTOM_TRANSPORT_DISPATCHER: Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]] | None = None
_ACTIVE_DISPATCH_ENV: ContextVar[Mapping[str, str] | None] = ContextVar("kraken_active_dispatch_env", default=None)


def bind_dispatch_env(env: Mapping[str, str] | None) -> Token:
    return _ACTIVE_DISPATCH_ENV.set(env)


def reset_dispatch_env(token: Token) -> None:
    _ACTIVE_DISPATCH_ENV.reset(token)


def _resolve_env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    if env is not None:
        return env
    bound = _ACTIVE_DISPATCH_ENV.get()
    return bound if bound is not None else os.environ


class PayloadTooLargeError(ValueError):
    """Raised when a compressed or decompressed worker envelope exceeds configured safety caps."""


class WorkerPayloadError(ValueError):
    """The worker could not read the job it was sent. A server fault, not something a user can fix."""


def _user_error_classes() -> dict[str, type[ValueError]]:
    """The only errors that cross the wire, by the fixed name each one has there.

    They are the errors the API turns into HTTP 422. The name is looked up here; nothing the
    other side sends is imported or unpickled.
    """
    from app.engine.ilw import UnknownRegionPerilError
    from app.services.currency import CurrencyError
    from app.services.layer_terms import MissingLayerTerm
    from app.services.loss_files import RegionFilterError

    return {
        "RegionFilterError": RegionFilterError,
        "CurrencyError": CurrencyError,
        "UnknownRegionPerilError": UnknownRegionPerilError,
        "MissingLayerTerm": MissingLayerTerm,
        "ValueError": ValueError,
    }


def pack_user_error(exc: ValueError) -> bytes | None:
    """The body of a worker's HTTP 422, or None when `exc` is not one of the listed classes.

    A subclass that is not listed (a broken file, a job that does not validate) is a fault of
    the server and stays a 500.
    """
    kind = next((name for name, cls in _user_error_classes().items() if type(exc) is cls), None)
    return None if kind is None else pack_wire_body({"user_error": {"kind": kind, "message": str(exc)}})


def _raise_user_error(body: dict[str, Any]) -> None:
    """Raise the error a worker reported, in its own class. Does nothing for any other body."""
    raw = body.get("user_error")
    if not isinstance(raw, dict) or not isinstance(raw.get("message"), str):
        return
    cls = _user_error_classes().get(str(raw.get("kind")))
    if cls is not None:
        raise cls(raw["message"])


class NonceReplayGuard:
    """Thread-safe bounded TTL cache rejecting replayed request nonces inside the skew window."""

    def __init__(self, max_entries: int = 50_000) -> None:
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._max_entries = max(100, int(max_entries))

    def check_and_record(self, nonce: str, *, ttl_s: float, now_epoch: float | None = None) -> bool:
        """Return True on first unseen nonce and record it; return False if replayed."""
        key = nonce.strip()
        if not key:
            return False
        now_val = time.time() if now_epoch is None else float(now_epoch)
        expiry = now_val + max(1.0, float(ttl_s))
        with self._lock:
            # Evict expired entries from the oldest end first
            while self._seen:
                oldest_k, oldest_exp = next(iter(self._seen.items()))
                if oldest_exp <= now_val:
                    self._seen.pop(oldest_k, None)
                else:
                    break
            existing_exp = self._seen.get(key)
            if existing_exp is not None and existing_exp > now_val:
                return False
            self._seen[key] = expiry
            self._seen.move_to_end(key)
            while len(self._seen) > self._max_entries:
                self._seen.popitem(last=False)
            return True

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


def is_valid_nonce(raw: str | None) -> bool:
    if not raw:
        return False
    text = raw.strip()
    if not (16 <= len(text) <= 128):
        return False
    return all(ch.isalnum() or ch in "-_" for ch in text)


def resolve_worker_secret(env: Mapping[str, str] | None = None) -> str:
    """Return configured shared worker HMAC secret, rejecting `.env.example` `CHANGE_ME*` placeholders."""
    source = _resolve_env(env)
    raw = (source.get(WORKER_SECRET_ENV) or "").strip()
    if not raw or raw.upper().startswith("CHANGE_ME"):
        return ""
    return raw


def is_http_worker_configured(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    url = (source.get(WORKER_URL_ENV) or "").strip()
    return bool(url)


def page_calc_uses_http_worker(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    if not is_http_worker_configured(source):
        return False
    flag = (source.get(WORKER_PAGE_CALC_ENV) or "").strip().lower()
    return flag in _TRUTHY


def worker_uses_shared_storage(env: Mapping[str, str] | None = None) -> bool:
    """True when API and HTTP compute workers share a read-only Parquet mount (EFS / Azure Files / Filestore / NFS).

    Strictly gated on HTTP worker configuration so Modal jobs always receive inline Parquet bytes.
    """
    source = _resolve_env(env)
    if not is_http_worker_configured(source):
        return False
    flag = (source.get(WORKER_SHARED_STORAGE_ENV) or "").strip().lower()
    return flag in _TRUTHY


def worker_shared_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the shared data root directory used by API and worker replicas."""
    source = _resolve_env(env)
    explicit = (source.get(WORKER_SHARED_DATA_DIR_ENV) or "").strip()
    if explicit:
        return Path(explicit)
    data_env = (source.get("ROARING_LION_DATA_DIR") or "").strip()
    if data_env:
        return Path(data_env)
    from app.db.database import get_data_dir

    return get_data_dir()


def http_worker_compute_capacity(env: Mapping[str, str] | None = None) -> dict[str, int]:
    source = os.environ if env is None else env
    try:
        cores = max(1, int((source.get(WORKER_CPU_CORES_ENV) or "").strip() or DEFAULT_WORKER_CPU_CORES))
    except ValueError:
        cores = DEFAULT_WORKER_CPU_CORES
    try:
        mem = max(1, int((source.get(WORKER_MEMORY_GB_ENV) or "").strip() or DEFAULT_WORKER_MEMORY_GB))
    except ValueError:
        mem = DEFAULT_WORKER_MEMORY_GB
    return {"cpuCores": cores, "memoryGb": mem}


def _max_bytes_from_mb_env(env_name: str, default_mb: int, env: Mapping[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    raw = (source.get(env_name) or "").strip()
    try:
        mb = max(1, int(raw)) if raw else default_mb
    except ValueError:
        mb = default_mb
    return mb * 1024 * 1024


def max_compressed_wire_bytes(env: Mapping[str, str] | None = None) -> int:
    return _max_bytes_from_mb_env(WORKER_MAX_BODY_MB_ENV, DEFAULT_MAX_BODY_MB, env)


def max_decompressed_wire_bytes(env: Mapping[str, str] | None = None) -> int:
    return _max_bytes_from_mb_env(WORKER_MAX_DECOMPRESSED_MB_ENV, DEFAULT_MAX_DECOMPRESSED_MB, env)


def max_worker_clock_skew_s(env: Mapping[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    raw = (source.get(WORKER_MAX_SKEW_ENV) or "").strip()
    try:
        return max(5, int(raw)) if raw else DEFAULT_WORKER_MAX_SKEW_S
    except ValueError:
        return DEFAULT_WORKER_MAX_SKEW_S


def encode_wire_value(value: Any) -> Any:
    """Convert nested dicts/lists containing raw bytes (Parquet/NPZ) into strict JSON-safe structures."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {_B64_TAG: base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        return {str(k): encode_wire_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode_wire_value(item) for item in value]
    return value


def decode_wire_value(value: Any) -> Any:
    """Restore raw bytes buffers from JSON-safe structures."""
    if isinstance(value, dict):
        if len(value) == 1 and _B64_TAG in value and isinstance(value[_B64_TAG], str):
            return base64.b64decode(value[_B64_TAG].encode("ascii"))
        return {k: decode_wire_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode_wire_value(item) for item in value]
    return value


def compute_hmac_signature(
    secret: str,
    body: bytes,
    *,
    timestamp: str | int | None = None,
    nonce: str | None = None,
) -> str:
    if timestamp is not None and nonce is not None:
        prefix = f"{str(timestamp).strip()}.{nonce.strip()}.".encode("ascii")
        mac_input = prefix + body
    elif timestamp is not None:
        mac_input = f"{str(timestamp).strip()}.".encode("ascii") + body
    else:
        mac_input = body
    digest = hmac.new(secret.encode("utf-8"), mac_input, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_hmac_signature(
    secret: str,
    body: bytes,
    header_sig: str | None,
    *,
    timestamp: str | None = None,
    nonce: str | None = None,
    max_skew_s: int | None = None,
    now_epoch: float | None = None,
) -> bool:
    """Verify constant-time HMAC-SHA256 signature bound to an anti-replay Unix timestamp and nonce."""
    if not header_sig:
        return False
    if timestamp is not None:
        ts_str = timestamp.strip()
        try:
            ts_int = int(ts_str)
        except ValueError:
            return False
        now_val = time.time() if now_epoch is None else float(now_epoch)
        skew = max_worker_clock_skew_s() if max_skew_s is None else int(max_skew_s)
        if abs(now_val - ts_int) > skew:
            return False
        if nonce is not None and not is_valid_nonce(nonce):
            return False
        expected = compute_hmac_signature(secret, body, timestamp=ts_str, nonce=nonce)
    else:
        expected = compute_hmac_signature(secret, body)
    return hmac.compare_digest(expected, header_sig.strip())


def pack_wire_body(payload: dict[str, Any]) -> bytes:
    safe_obj = encode_wire_value(payload)
    raw_json = json.dumps(safe_obj, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw_json, compresslevel=3)


def _bounded_gunzip(raw_body: bytes, max_decompressed_bytes: int) -> bytes:
    """Stream-decompress gzip up to `max_decompressed_bytes` to defeat decompression bombs."""
    chunks: list[bytes] = []
    total = 0
    with gzip.GzipFile(fileobj=io.BytesIO(raw_body), mode="rb") as gz:
        while True:
            remaining = max_decompressed_bytes - total
            piece = gz.read(min(65536, remaining + 1))
            if not piece:
                break
            total += len(piece)
            if total > max_decompressed_bytes:
                raise PayloadTooLargeError(
                    f"Decompressed worker payload exceeded safety cap ({max_decompressed_bytes} bytes)."
                )
            chunks.append(piece)
    return b"".join(chunks)


def unpack_wire_body(
    raw_body: bytes,
    *,
    content_encoding: str | None = None,
    max_compressed_bytes: int | None = None,
    max_decompressed_bytes: int | None = None,
) -> dict[str, Any]:
    # Decompress strictly on RFC 1952 gzip magic bytes (`0x1f 0x8b`): `httpx` auto-decompresses
    # `resp.content` while leaving `Content-Encoding: gzip` in response headers, whereas raw ASGI
    # `request.body()` delivers compressed bytes starting with `0x1f 0x8b`.
    _ = content_encoding
    comp_cap = max_compressed_wire_bytes() if max_compressed_bytes is None else int(max_compressed_bytes)
    decomp_cap = max_decompressed_wire_bytes() if max_decompressed_bytes is None else int(max_decompressed_bytes)
    if len(raw_body) > comp_cap:
        raise PayloadTooLargeError(f"Compressed worker payload exceeded safety cap ({comp_cap} bytes).")
    if raw_body[:2] == b"\x1f\x8b":
        data = _bounded_gunzip(raw_body, decomp_cap)
    else:
        if len(raw_body) > decomp_cap:
            raise PayloadTooLargeError(f"Worker payload exceeded safety cap ({decomp_cap} bytes).")
        data = raw_body
    parsed = json.loads(data.decode("utf-8"))
    restored = decode_wire_value(parsed)
    if not isinstance(restored, dict):
        raise ValueError("Worker wire payload must decode to a JSON object")
    return restored


def invoke_http_worker(
    endpoint_path: str,
    payload: dict[str, Any],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Send a compressed, timestamped & nonce-signed HMAC compute job to ``kraken-worker``."""
    source = _resolve_env(env)
    base_url = (source.get(WORKER_URL_ENV) or "").strip().rstrip("/")
    if not base_url:
        raise RuntimeError("KRAKEN_WORKER_URL is not configured")
    secret = resolve_worker_secret(source)
    try:
        timeout_s = float((source.get(WORKER_TIMEOUT_ENV) or "").strip() or DEFAULT_WORKER_TIMEOUT_S)
    except ValueError:
        timeout_s = DEFAULT_WORKER_TIMEOUT_S

    clean_ep = "/" + endpoint_path.lstrip("/")
    wire_bytes = pack_wire_body(payload)
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
        "Accept-Encoding": "gzip",
    }
    nonce = ""
    if secret:
        ts = str(int(time.time()))
        nonce = secrets.token_hex(16)
        headers["X-Kraken-Timestamp"] = ts
        headers["X-Kraken-Nonce"] = nonce
        headers["X-Kraken-Signature"] = compute_hmac_signature(
            secret, wire_bytes, timestamp=ts, nonce=nonce
        )
        headers["X-Kraken-Path-Signature"] = compute_hmac_signature(
            secret, clean_ep.encode("utf-8") + b"\n" + wire_bytes, timestamp=ts, nonce=nonce
        )

    url = f"{base_url}{clean_ep}"
    comp_cap = max_compressed_wire_bytes(source)
    decomp_cap = max_decompressed_wire_bytes(source)
    if _CUSTOM_TRANSPORT_DISPATCHER is not None:
        status_code, resp_bytes = _CUSTOM_TRANSPORT_DISPATCHER(url, wire_bytes, headers, timeout_s)
        resp_encoding = "gzip" if resp_bytes[:2] == b"\x1f\x8b" else ""
    else:
        with httpx.Client(timeout=timeout_s) as client:
            with client.stream("POST", url, content=wire_bytes, headers=headers) as resp:
                status_code = resp.status_code
                resp_encoding = resp.headers.get("content-encoding", "")
                resp_sig = resp.headers.get("x-kraken-response-signature")
                resp_ts = resp.headers.get("x-kraken-response-timestamp")
                # Note: `resp.iter_raw()` reads compressed wire bytes before httpx auto-gunzip
                raw_chunks: list[bytes] = []
                seen = 0
                for piece in resp.iter_raw():
                    seen += len(piece)
                    if seen > comp_cap:
                        raise PayloadTooLargeError(
                            f"Compressed worker response exceeded safety cap ({comp_cap} bytes)."
                        )
                    raw_chunks.append(piece)
                resp_bytes = b"".join(raw_chunks)
                if (status_code < 400 or status_code == 422) and secret:
                    if not resp_sig or not resp_ts or not verify_hmac_signature(
                        secret,
                        resp_bytes,
                        resp_sig,
                        timestamp=resp_ts,
                        nonce=nonce,
                    ):
                        raise RuntimeError("Kraken compute worker response failed HMAC authenticity check.")

    if status_code == 422:
        try:
            body = unpack_wire_body(resp_bytes, max_compressed_bytes=comp_cap, max_decompressed_bytes=decomp_cap)
        except ValueError:
            body = {}
        _raise_user_error(body)
    if status_code >= 400:
        raise RuntimeError(f"Kraken compute worker returned HTTP {status_code}")

    return unpack_wire_body(
        resp_bytes,
        content_encoding=resp_encoding,
        max_compressed_bytes=comp_cap,
        max_decompressed_bytes=decomp_cap,
    )
