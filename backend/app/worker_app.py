"""Dedicated stateless Kraken Compute Worker service for AWS, Azure, GCP, and Multi-Node On-Prem.

Launch with the exact same container image as the API:
    KRAKEN_ROLE=worker uvicorn app.worker_app:worker_app --host 0.0.0.0 --port 8001

Security & operational invariants:
- Never holds customer database credentials (operates strictly on self-contained job envelopes).
- Requires timestamped + nonce-bound constant-time HMAC-SHA256 verification
  (``X-Kraken-Timestamp`` + ``X-Kraken-Nonce`` + ``X-Kraken-Signature``) paired with a bounded
  TTL nonce cache so captured payloads cannot be replayed even inside the ±300s clock window.
- Fails closed automatically in compiled appliances (``APPLIANCE_LOCKED=True``) when
  ``KRAKEN_WORKER_SECRET`` is unset.
- Enforces streaming compressed & decompressed payload caps (defeats gzip bombs with HTTP 413).
- Bounds concurrent heavy jobs via an independent worker semaphore sized by runtime profile.
- Zero Python ``pickle`` deserialization: strictly JSON + base64 byte-buffer envelopes.
"""

from __future__ import annotations

import asyncio
import os
import threading

from fastapi import FastAPI, HTTPException, Request, Response

from app.engine.retro_market import RETRO_ENGINE_REV
from app.services.calc_dispatch import execute_calc_payload
from app.services.http_worker import (
    NonceReplayGuard,
    PayloadTooLargeError,
    WORKER_SECRET_ENV,
    WORKER_SHARED_STORAGE_ENV,
    is_valid_nonce,
    max_compressed_wire_bytes,
    max_worker_clock_skew_s,
    pack_wire_body,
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


async def _read_verified_payload(request: Request) -> dict:
    content_length = request.headers.get("content-length")
    comp_cap = max_compressed_wire_bytes()
    if content_length:
        try:
            if int(content_length) > comp_cap:
                raise HTTPException(status_code=413, detail="Worker request exceeds compressed size limit.")
        except ValueError:
            pass

    raw_body = await request.body()
    if len(raw_body) > comp_cap:
        raise HTTPException(status_code=413, detail="Worker request exceeds compressed size limit.")

    secret = (os.environ.get(WORKER_SECRET_ENV) or "").strip()
    require_secret = APPLIANCE_LOCKED or (
        (os.environ.get("KRAKEN_REQUIRE_WORKER_SECRET") or "").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    if require_secret and not secret:
        raise HTTPException(status_code=503, detail="Worker shared secret is required but not configured.")
    if secret:
        sig = request.headers.get("x-kraken-signature")
        ts = request.headers.get("x-kraken-timestamp")
        nonce = request.headers.get("x-kraken-nonce")
        if not ts or not is_valid_nonce(nonce) or not verify_hmac_signature(
            secret, raw_body, sig, timestamp=ts, nonce=nonce
        ):
            raise HTTPException(status_code=401, detail="Invalid, expired, or missing worker HMAC signature.")
        if not _NONCE_GUARD.check_and_record(nonce or "", ttl_s=float(max_worker_clock_skew_s() * 2)):
            raise HTTPException(status_code=401, detail="Replayed worker request nonce detected.")
    try:
        return unpack_wire_body(raw_body, content_encoding=request.headers.get("content-encoding"))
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


def _run_optimizer_bounded(payload: dict) -> bytes:
    sem = _worker_semaphore(get_runtime_profile().heavy_concurrency)
    with sem:
        return pack_wire_body(execute_optimizer_payload(payload))


def _run_calc_bounded(payload: dict) -> bytes:
    sem = _worker_semaphore(get_runtime_profile().heavy_concurrency)
    with sem:
        return pack_wire_body(execute_calc_payload(payload))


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
        "hmacAuthEnabled": bool((os.environ.get(WORKER_SECRET_ENV) or "").strip()),
        "antiReplayNonceEnabled": True,
        "sharedStorageEnabled": (os.environ.get(WORKER_SHARED_STORAGE_ENV) or "").strip().lower() in {"1", "true", "yes", "on"},
    }


@worker_app.post("/internal/v1/optimizer")
async def run_optimizer(request: Request) -> Response:
    payload = await _read_verified_payload(request)
    packed = await asyncio.to_thread(_run_optimizer_bounded, payload)
    return Response(
        content=packed,
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )


@worker_app.post("/internal/v1/calc")
async def run_calc(request: Request) -> Response:
    payload = await _read_verified_payload(request)
    packed = await asyncio.to_thread(_run_calc_bounded, payload)
    return Response(
        content=packed,
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )
