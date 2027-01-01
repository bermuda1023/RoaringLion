"""Dedicated stateless Kraken Compute Worker service for AWS, Azure, GCP, and Multi-Node On-Prem.

Launch with the exact same container image as the API:
    KRAKEN_ROLE=worker uvicorn app.worker_app:worker_app --host 0.0.0.0 --port 8001

Security & operational invariants:
- Never holds customer database credentials (operates strictly on self-contained job envelopes).
- Requires timestamped + nonce-bound constant-time HMAC-SHA256 verification
  (``X-Kraken-Timestamp`` + ``X-Kraken-Nonce`` + ``X-Kraken-Signature``) paired with a bounded
  TTL nonce cache so captured payloads cannot be replayed even inside the ±300s clock window.
- Fails closed (HTTP 503) when ``KRAKEN_WORKER_SECRET`` is unset. Only a source build with the
  developer flag ``KRAKEN_DEV_NO_AUTH=1`` runs unsigned jobs; a compiled appliance never does.
- Enforces streaming compressed & decompressed payload caps (defeats gzip bombs with HTTP 413).
- Bounds concurrent heavy jobs via an independent worker semaphore sized by runtime profile.
- Zero Python ``pickle`` deserialization: strictly JSON + base64 byte-buffer envelopes.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Request, Response

from app.engine.retro_market import RETRO_ENGINE_REV
from app.services.calc_dispatch import execute_calc_payload
from app.services.http_worker import (
    NonceReplayGuard,
    PayloadTooLargeError,
    WORKER_SHARED_STORAGE_ENV,
    compute_hmac_signature,
    is_valid_nonce,
    max_compressed_wire_bytes,
    max_worker_clock_skew_s,
    pack_user_error,
    pack_wire_body,
    resolve_worker_secret,
    unpack_wire_body,
    verify_hmac_signature,
)
from app.services.licensing import APPLIANCE_LOCKED
from app.services.optimizer_dispatch import SOLVER_ENGINE_REV, execute_optimizer_payload
from app.services.runtime_profile import detect_host_cpu_cores, detect_host_memory_gb, get_runtime_profile

worker_app = FastAPI(
    title="Kraken Internal Compute Worker",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

_NONCE_GUARD = NonceReplayGuard()


@worker_app.middleware("http")
async def worker_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def _env_flag(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _worker_secret_required() -> bool:
    """Unsigned jobs run only when a developer asked for no sign-in, and never on a locked appliance."""
    if APPLIANCE_LOCKED or _env_flag("KRAKEN_REQUIRE_WORKER_SECRET"):
        return True
    return not _env_flag("KRAKEN_DEV_NO_AUTH")


async def _read_verified_payload(request: Request) -> tuple[dict, str, str]:
    content_length = request.headers.get("content-length")
    comp_cap = max_compressed_wire_bytes()
    if content_length:
        try:
            if int(content_length) > comp_cap:
                raise HTTPException(status_code=413, detail="Worker request exceeds compressed size limit.")
        except ValueError:
            pass

    chunks: list[bytes] = []
    seen = 0
    async for chunk in request.stream():
        seen += len(chunk)
        if seen > comp_cap:
            raise HTTPException(status_code=413, detail="Worker request exceeds compressed size limit.")
        chunks.append(chunk)
    raw_body = b"".join(chunks)

    secret = resolve_worker_secret()
    if _worker_secret_required() and not secret:
        raise HTTPException(
            status_code=503,
            detail=(
                "Worker shared secret is required (non-placeholder KRAKEN_WORKER_SECRET) but not configured. "
                "For local development only, set KRAKEN_DEV_NO_AUTH=1."
            ),
        )
    nonce = (request.headers.get("x-kraken-nonce") or "").strip()
    if secret:
        sig = request.headers.get("x-kraken-signature")
        path_sig = request.headers.get("x-kraken-path-signature")
        ts = request.headers.get("x-kraken-timestamp")
        if not ts or not is_valid_nonce(nonce) or not verify_hmac_signature(
            secret, raw_body, sig, timestamp=ts, nonce=nonce
        ):
            raise HTTPException(status_code=401, detail="Invalid, expired, or missing worker HMAC signature.")
        if path_sig is not None:
            path_bound = request.url.path.encode("utf-8") + b"\n" + raw_body
            if not verify_hmac_signature(secret, path_bound, path_sig, timestamp=ts, nonce=nonce):
                raise HTTPException(status_code=401, detail="Worker HMAC signature does not match request path.")
        if not _NONCE_GUARD.check_and_record(nonce, ttl_s=float(max_worker_clock_skew_s() * 2)):
            raise HTTPException(status_code=401, detail="Replayed worker request nonce detected.")
    try:
        parsed = unpack_wire_body(raw_body, content_encoding=request.headers.get("content-encoding"))
        return parsed, secret, nonce
    except PayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Malformed worker payload: {type(exc).__name__}") from exc


_WORKER_SEM_GUARD = threading.Lock()
_WORKER_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {}


def _worker_semaphore(concurrency: int) -> threading.BoundedSemaphore:
    cap = max(1, int(concurrency))
    with _WORKER_SEM_GUARD:
        sem = _WORKER_SEMAPHORES.get(cap)
        if sem is None:
            sem = threading.BoundedSemaphore(cap)
            _WORKER_SEMAPHORES[cap] = sem
        return sem


def _run_bounded(execute: Callable[[dict], dict], payload: dict) -> tuple[int, bytes]:
    """Run one job. An error the user can fix comes back as (422, its kind and message)."""
    sem = _worker_semaphore(get_runtime_profile().heavy_concurrency)
    with sem:
        try:
            return 200, pack_wire_body(execute(payload))
        except ValueError as exc:
            packed = pack_user_error(exc)
            if packed is None:
                raise
            return 422, packed


def _run_optimizer_bounded(payload: dict) -> tuple[int, bytes]:
    return _run_bounded(execute_optimizer_payload, payload)


def _run_calc_bounded(payload: dict) -> tuple[int, bytes]:
    return _run_bounded(execute_calc_payload, payload)


@worker_app.get("/internal/v1/health")
def worker_health() -> dict:
    prof = get_runtime_profile()
    return {
        "status": "ok",
        "role": "kraken-compute-worker",
        "engine": "roaring_lion_engine (rust-rayon)",
        "cpuCores": detect_host_cpu_cores(),
        "memoryGb": detect_host_memory_gb(),
        "heavyConcurrency": prof.heavy_concurrency,
        "solverEngineRev": SOLVER_ENGINE_REV,
        "retroEngineRev": RETRO_ENGINE_REV,
        "hmacAuthEnabled": bool(resolve_worker_secret()),
        "hmacAuthRequired": _worker_secret_required(),
        "antiReplayNonceEnabled": True,
        "sharedStorageEnabled": (os.environ.get(WORKER_SHARED_STORAGE_ENV) or "").strip().lower() in {"1", "true", "yes", "on"},
    }


def _signed_worker_response(packed: bytes, *, secret: str, req_nonce: str, status_code: int = 200) -> Response:
    hdrs = {"Content-Encoding": "gzip"}
    if secret and req_nonce:
        resp_ts = str(int(time.time()))
        hdrs["X-Kraken-Response-Timestamp"] = resp_ts
        hdrs["X-Kraken-Response-Signature"] = compute_hmac_signature(
            secret, packed, timestamp=resp_ts, nonce=req_nonce
        )
    return Response(content=packed, status_code=status_code, media_type="application/json", headers=hdrs)


@worker_app.post("/internal/v1/optimizer")
async def run_optimizer(request: Request) -> Response:
    payload, secret, req_nonce = await _read_verified_payload(request)
    status_code, packed = await asyncio.to_thread(_run_optimizer_bounded, payload)
    return _signed_worker_response(packed, secret=secret, req_nonce=req_nonce, status_code=status_code)


@worker_app.post("/internal/v1/calc")
async def run_calc(request: Request) -> Response:
    payload, secret, req_nonce = await _read_verified_payload(request)
    status_code, packed = await asyncio.to_thread(_run_calc_bounded, payload)
    return _signed_worker_response(packed, secret=secret, req_nonce=req_nonce, status_code=status_code)
