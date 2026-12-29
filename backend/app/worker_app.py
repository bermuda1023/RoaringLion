"""Dedicated stateless Kraken Compute Worker service for AWS, Azure, GCP, and Multi-Node On-Prem.

Launch with the exact same container image as the API:
    uvicorn app.worker_app:worker_app --host 0.0.0.0 --port 8001

Security invariants:
- Never exposes customer database credentials (operates strictly on self-contained job envelopes).
- Requires constant-time HMAC-SHA256 verification (``X-Kraken-Signature``) whenever
  ``KRAKEN_WORKER_SECRET`` is set (mandatory in production templates).
- Zero Python ``pickle`` deserialization: strictly JSON + base64 byte-buffer envelopes.
"""

from __future__ import annotations

import asyncio
import os

from fastapi import FastAPI, HTTPException, Request, Response

from app.engine.retro_market import RETRO_ENGINE_REV
from app.services.calc_dispatch import execute_calc_payload
from app.services.http_worker import (
    WORKER_SECRET_ENV,
    pack_wire_body,
    unpack_wire_body,
    verify_hmac_signature,
)
from app.services.optimizer_dispatch import SOLVER_ENGINE_REV, execute_optimizer_payload
from app.services.runtime_profile import detect_host_cpu_cores, detect_host_memory_gb

worker_app = FastAPI(
    title="Kraken Internal Compute Worker",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


async def _read_verified_payload(request: Request) -> dict:
    raw_body = await request.body()
    secret = (os.environ.get(WORKER_SECRET_ENV) or "").strip()
    require_secret = (os.environ.get("KRAKEN_REQUIRE_WORKER_SECRET") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if require_secret and not secret:
        raise HTTPException(status_code=503, detail="Worker shared secret is required but not configured.")
    if secret:
        sig = request.headers.get("x-kraken-signature")
        if not verify_hmac_signature(secret, raw_body, sig):
            raise HTTPException(status_code=401, detail="Invalid or missing X-Kraken-Signature.")
    try:
        return unpack_wire_body(raw_body, content_encoding=request.headers.get("content-encoding"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Malformed worker payload: {type(exc).__name__}") from exc


def _gzip_response(envelope: dict) -> Response:
    packed = pack_wire_body(envelope)
    return Response(
        content=packed,
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )


@worker_app.get("/internal/v1/health")
def worker_health() -> dict:
    return {
        "status": "ok",
        "role": "kraken-compute-worker",
        "engine": "roaring_lion_engine (rust-rayon)",
        "cpuCores": detect_host_cpu_cores(),
        "memoryGb": detect_host_memory_gb(),
        "solverEngineRev": SOLVER_ENGINE_REV,
        "retroEngineRev": RETRO_ENGINE_REV,
        "hmacAuthEnabled": bool((os.environ.get(WORKER_SECRET_ENV) or "").strip()),
    }


@worker_app.post("/internal/v1/optimizer")
async def run_optimizer(request: Request) -> Response:
    payload = await _read_verified_payload(request)
    packed = await asyncio.to_thread(lambda: pack_wire_body(execute_optimizer_payload(payload)))
    return Response(
        content=packed,
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )


@worker_app.post("/internal/v1/calc")
async def run_calc(request: Request) -> Response:
    payload = await _read_verified_payload(request)
    packed = await asyncio.to_thread(lambda: pack_wire_body(execute_calc_payload(payload)))
    return Response(
        content=packed,
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )
