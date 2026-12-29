"""Cloud-agnostic authenticated HTTP compute worker transport (AWS / Azure / GCP / On-Prem).

Replaces Modal in corporate environments where data must stay inside the customer's private
VPC or on-premise network:
- Uses strict JSON + base64 byte-buffer envelopes (zero Python ``pickle`` RCE surface).
- Compresses wire payloads with gzip and authenticates requests using HMAC-SHA256
  (``X-Kraken-Signature``) over the raw request body when ``KRAKEN_WORKER_SECRET`` is set.
- Never logs or echoes ``KRAKEN_WORKER_SECRET``.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
import gzip
import hashlib
import hmac
import json
import os
from typing import Any

import httpx

WORKER_URL_ENV = "KRAKEN_WORKER_URL"
WORKER_SECRET_ENV = "KRAKEN_WORKER_SECRET"
WORKER_PAGE_CALC_ENV = "KRAKEN_WORKER_PAGE_CALC"
WORKER_CPU_CORES_ENV = "KRAKEN_WORKER_CPU_CORES"
WORKER_MEMORY_GB_ENV = "KRAKEN_WORKER_MEMORY_GB"
WORKER_TIMEOUT_ENV = "KRAKEN_WORKER_TIMEOUT_S"

DEFAULT_WORKER_CPU_CORES = 16
DEFAULT_WORKER_MEMORY_GB = 64
DEFAULT_WORKER_TIMEOUT_S = 300.0

_B64_TAG = "__kraken_b64_bytes__"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

# Optional in-process transport hook for deterministic unit/integration testing via ASGI TestClient
_CUSTOM_TRANSPORT_DISPATCHER: Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]] | None = None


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


def compute_hmac_signature(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_hmac_signature(secret: str, body: bytes, header_sig: str | None) -> bool:
    if not header_sig:
        return False
    expected = compute_hmac_signature(secret, body)
    return hmac.compare_digest(expected, header_sig.strip())


def pack_wire_body(payload: dict[str, Any]) -> bytes:
    safe_obj = encode_wire_value(payload)
    raw_json = json.dumps(safe_obj, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw_json, compresslevel=3)


def unpack_wire_body(raw_body: bytes, *, content_encoding: str | None = None) -> dict[str, Any]:
    # Decompress strictly on RFC 1952 gzip magic bytes (`0x1f 0x8b`): `httpx` auto-decompresses
    # `resp.content` while leaving `Content-Encoding: gzip` in response headers, whereas raw ASGI
    # `request.body()` delivers compressed bytes starting with `0x1f 0x8b`.
    _ = content_encoding
    data = gzip.decompress(raw_body) if raw_body[:2] == b"\x1f\x8b" else raw_body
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
    """Send a compressed, HMAC-authenticated compute job to ``kraken-worker``."""
    source = os.environ if env is None else env
    base_url = (source.get(WORKER_URL_ENV) or "").strip().rstrip("/")
    if not base_url:
        raise RuntimeError("KRAKEN_WORKER_URL is not configured")
    secret = (source.get(WORKER_SECRET_ENV) or "").strip()
    try:
        timeout_s = float((source.get(WORKER_TIMEOUT_ENV) or "").strip() or DEFAULT_WORKER_TIMEOUT_S)
    except ValueError:
        timeout_s = DEFAULT_WORKER_TIMEOUT_S

    wire_bytes = pack_wire_body(payload)
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
        "Accept-Encoding": "gzip",
    }
    if secret:
        headers["X-Kraken-Signature"] = compute_hmac_signature(secret, wire_bytes)

    url = f"{base_url}/{endpoint_path.lstrip('/')}"
    if _CUSTOM_TRANSPORT_DISPATCHER is not None:
        status_code, resp_bytes = _CUSTOM_TRANSPORT_DISPATCHER(url, wire_bytes, headers, timeout_s)
        resp_encoding = "gzip" if resp_bytes[:2] == b"\x1f\x8b" else ""
    else:
        with httpx.Client(timeout=timeout_s) as client:
            resp = client.post(url, content=wire_bytes, headers=headers)
            status_code = resp.status_code
            resp_bytes = resp.content
            resp_encoding = resp.headers.get("content-encoding", "")

    if status_code >= 400:
        raise RuntimeError(f"Kraken compute worker returned HTTP {status_code}")

    return unpack_wire_body(resp_bytes, content_encoding=resp_encoding)
