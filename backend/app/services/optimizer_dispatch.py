"""Thin dispatch layer for running optimizer / frontier workloads locally or on Modal.

Design invariants:
- No top-level `modal` import: local runs must work even when `modal` is not installed.
- Modal is selected strictly when both `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` are
  present and non-empty in the environment; otherwise execution stays 100% in-process.
- Never log, return, or serialize token values.
- Calls the exact existing engine entrypoints (`solve_portfolio_optimization`,
  `compute_efficient_frontier`, `explore_efficient_frontier`) without altering any
  pricing, simulation, or optimization math.
"""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future
import io
import logging
import os
from pathlib import Path
import re
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Literal

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.engine.optimizer import (
    FrontierExplorerResponse,
    FrontierPoint,
    OptimizerRequest,
    OptimizerResponse,
    compute_efficient_frontier,
    explore_efficient_frontier,
    guard_returned_optimizer_result,
    solve_portfolio_optimization,
)
from app.engine.retro_market import RETRO_ENGINE_REV
from app.engine.sim_generator import YeltTable, generate_synthetic_sim_set
from app.models.domain import ProgrammeDeal
from app.models.enums import NodeType, ViewOfRisk
from app.services.http_worker import WorkerPayloadError
from app.services.lineage import LineageRegistry
from app.engine.experience_blend import (
    bind_experience_fits,
    deserialize_experience_fits,
    reset_experience_fits,
    serialize_all_experience_fits,
)
from app.services.loss_files import bind_sim_loss_files, load_sim_loss_files, reset_sim_loss_files
from app.services.portfolio_snapshot import (
    PortfolioUnlResolver,
    make_snapshot_resolver,
    referenced_plan_ids,
    serialize_planned_books,
)
from app.services.sim_sets import build_aligned_industry_catalog

MODAL_TOKEN_ID_ENV = "MODAL_TOKEN_ID"
MODAL_TOKEN_SECRET_ENV = "MODAL_TOKEN_SECRET"
MODAL_APP_NAME_ENV = "MODAL_APP_NAME"
MODAL_ENVIRONMENT_ENV = "MODAL_ENVIRONMENT"

DEFAULT_MODAL_APP_NAME = "roaring-lion-optimizer"
MODAL_FUNCTION_NAME = "run_optimizer_job"
# A worker that omits this, or sends an older number, predates objective-matched frontier axes,
# SPD Kelley-cut Sharpe QP, exact 1/k RU tail weights, corridor-preserving drop-down,
# event-level OEP netting, tied-quantile Euler Co-TVaR, collateral-credit parity,
# and stochastic RIP in the Sharpe covariance. Rev 5 keeps a Pricing Output link
# inside the requested book, so a bound UNL snapshot no longer picks up an expired
# prior-year layer. Rev 6 counts only Bound layers on a Bound deal. Rev 7 reads
# gross collateral yield and the management fee from fund settings. Both are 0%
# until saved, so fund return and planning profit no longer add a built-in 3%.
# Rev 8 is the shared figure revision: tail counts round half away from zero,
# a retro recovery can leave a signed net, a missing reinstatement count or
# cession is an error, a missing share is not replaced with 100%, and a layer
# with no loss file has an unknown expected loss. The bound-layer deal total
# from rev 6 stays in this revision. Rev 9 prices an open deal at its signed
# line first, then the estimated one, then the written one. Rev 10 counts a layer
# at 0% in the deal's average line.
SOLVER_ENGINE_REV = 10
# After a stale worker is seen, skip it for this long so the next run does not pay for
# the old solve and then the real one. A later deploy is tried again after that.
_RETRO_WORKER_STALE_FOR_S = 600.0
_retro_worker_stale_until = 0.0
_INFLIGHT_MODAL_LOCK = threading.Lock()
_INFLIGHT_MODAL_JOBS: dict[str, Future[dict[str, Any]]] = {}
_log = logging.getLogger(__name__)

# Capacity /api/health reports for the optimizer. These match the machines the
# job actually runs on. They are not a live probe and this module never imports
# or calls Modal (modal_app imports the SDK and must stay off the request path).
# Modal worker: modal_app.CPU_CORES (8 physical) and MEMORY_MIB (16384 = 16 GB),
# used only when both token env vars are set. Otherwise the API host is 1 CPU
# and 2 GB.
MODAL_WORKER_CPU_CORES = 8
MODAL_WORKER_MEMORY_GB = 16
API_HOST_CPU_CORES = 1
API_HOST_MEMORY_GB = 2

OptimizerOperation = Literal["solve", "frontier", "explore"]

_BUILTIN_BASE_SIM_ID = "sim-synth-cat-v1-100k"
_BUILTIN_IND_SIM_ID = "ind-synth-cat-v1-100k"
_SAFE_SIM_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_REMOTE_YELT_CACHE_LOCK = threading.Lock()
_REMOTE_YELT_CACHE: OrderedDict[tuple[str, int, str], YeltTable] = OrderedDict()


def _remote_cache_get(key: tuple[str, int, str]) -> YeltTable | None:
    with _REMOTE_YELT_CACHE_LOCK:
        hit = _REMOTE_YELT_CACHE.get(key)
        if hit is not None:
            _REMOTE_YELT_CACHE.move_to_end(key)
        return hit


def _remote_cache_put(key: tuple[str, int, str], table: YeltTable) -> None:
    from app.services.runtime_profile import get_runtime_profile

    cap = max(8, int(get_runtime_profile().yelt_cache_max))
    with _REMOTE_YELT_CACHE_LOCK:
        if key in _REMOTE_YELT_CACHE:
            _REMOTE_YELT_CACHE.move_to_end(key)
        _REMOTE_YELT_CACHE[key] = table
        while len(_REMOTE_YELT_CACHE) > cap:
            _REMOTE_YELT_CACHE.popitem(last=False)


def is_modal_configured(env: Mapping[str, str] | None = None) -> bool:
    """Return True only when both Modal API token env vars are non-empty."""
    source = os.environ if env is None else env
    token_id = (source.get(MODAL_TOKEN_ID_ENV) or "").strip()
    token_secret = (source.get(MODAL_TOKEN_SECRET_ENV) or "").strip()
    return bool(token_id and token_secret)


def optimizer_compute_status(env: Mapping[str, str] | None = None) -> dict[str, int]:
    """CPU cores and memory (GB) connected for optimizer runs.

    Priority:
    1. Dedicated HTTP compute worker (`KRAKEN_WORKER_URL`) for AWS/Azure/GCP/On-Prem clusters.
    2. Modal's 8-core / 16 GB worker when both Modal token env vars are non-empty.
    3. Detected/configured host CPU & RAM when `KRAKEN_DEPLOYMENT_PROFILE` is `onprem` or `enterprise_cloud`.
    4. Default starter API host (1 CPU, 2 GB).
    Never imports or calls Modal, and never returns token or secret values.
    """
    from app.services.http_worker import http_worker_compute_capacity, is_http_worker_configured
    from app.services.runtime_profile import get_runtime_profile

    if is_http_worker_configured(env):
        return http_worker_compute_capacity(env)
    if is_modal_configured(env):
        return {"cpuCores": MODAL_WORKER_CPU_CORES, "memoryGb": MODAL_WORKER_MEMORY_GB}
    prof = get_runtime_profile(env)
    if prof.profile in ("onprem", "enterprise_cloud"):
        return {"cpuCores": prof.cpu_cores, "memoryGb": prof.memory_gb}
    return {"cpuCores": API_HOST_CPU_CORES, "memoryGb": API_HOST_MEMORY_GB}


def modal_target_config(env: Mapping[str, str] | None = None) -> tuple[str, str | None]:
    """Return `(app_name, environment_name)` for Modal Function lookup."""
    source = os.environ if env is None else env
    app_name = (source.get(MODAL_APP_NAME_ENV) or "").strip() or DEFAULT_MODAL_APP_NAME
    environment_name = (source.get(MODAL_ENVIRONMENT_ENV) or "").strip() or None
    return app_name, environment_name


def encode_yelt(
    yelt: YeltTable,
    *,
    is_industry: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Serialize a YeltTable for cross-process transport.

    1. Built-in synthetic catalogues are sent as a compact reference verified by `content_hash`.
    2. When `KRAKEN_WORKER_USE_SHARED_STORAGE=1` (shared read-only EFS / Azure Files / Filestore / NFS
       mount between API and HTTP compute workers), persisted Parquet tables are sent as a ~300-byte
       content-hashed path reference instead of shipping hundreds of MB over HTTP.
    3. All other / transient YELTs fall back seamlessly to zstd-compressed inline Parquet bytes.
    """
    if not is_industry and yelt.sim_set_id == _BUILTIN_BASE_SIM_ID:
        return {
            "kind": "builtin_synthetic",
            "is_industry": False,
            "sim_set_id": yelt.sim_set_id,
            "num_trials": int(yelt.num_trials),
            "content_hash": yelt.content_hash,
        }
    if is_industry and yelt.sim_set_id == _BUILTIN_IND_SIM_ID:
        return {
            "kind": "builtin_synthetic",
            "is_industry": True,
            "sim_set_id": yelt.sim_set_id,
            "num_trials": int(yelt.num_trials),
            "content_hash": yelt.content_hash,
        }

    from app.services.http_worker import worker_shared_data_dir, worker_uses_shared_storage

    if (
        worker_uses_shared_storage(env)
        and _SAFE_SIM_ID_RE.match(str(yelt.sim_set_id or ""))
        and bool((yelt.content_hash or "").strip())
        and not getattr(yelt, "group_losses", None)
    ):
        shared_root = worker_shared_data_dir(env).resolve()
        rel_path = f"sim_sets/{yelt.sim_set_id}.parquet"
        candidate = (shared_root / rel_path).resolve()
        if candidate.is_relative_to(shared_root) and candidate.is_file():
            hash_verified = False
            try:
                from app.db.database import get_session
                from app.db.models import SimSetRecord

                with get_session() as db:
                    rec = db.get(SimSetRecord, yelt.sim_set_id)
                    rec_hash = (rec.content_hash or "").strip() if rec is not None else ""
                    yelt_hash = (yelt.content_hash or "").strip()
                    if (
                        rec is not None
                        and bool(rec_hash)
                        and (rec_hash == yelt_hash or rec_hash == yelt_hash[: len(rec_hash)])
                        and Path(rec.parquet_path).resolve() == candidate
                    ):
                        hash_verified = True
            except Exception:
                hash_verified = False
            if hash_verified:
                return {
                    "kind": "shared_parquet",
                    "sim_set_id": yelt.sim_set_id,
                    "parquet_rel_path": rel_path,
                    "name": yelt.name,
                    "event_catalog_id": yelt.event_catalog_id,
                    "num_trials": int(yelt.num_trials),
                    "currency": yelt.currency,
                    "content_hash": yelt.content_hash,
                    "region_peril_keys": getattr(yelt, "region_peril_keys", None),
                    "peril_vendor_map": getattr(yelt, "peril_vendor_map", None),
                }

    cols: dict[str, Any] = {
        "trial_id": pa.array(yelt.trial_ids, type=pa.uint32()),
        "event_id": pa.array(yelt.event_ids, type=pa.uint64()),
        "day_of_year": pa.array(yelt.day_of_year, type=pa.uint16()),
        "rp_id": pa.array(yelt.rp_ids, type=pa.int32()),
        "loss_amount": pa.array(yelt.losses, type=pa.float64()),
    }
    group_map = getattr(yelt, "group_losses", None)
    if isinstance(group_map, dict) and group_map:
        for g_name, g_arr in group_map.items():
            if len(g_arr) == len(yelt.losses):
                cols[f"grp::{g_name}"] = pa.array(g_arr, type=pa.float64())
    buf = io.BytesIO()
    pa_table = pa.table(cols)
    pq.write_table(pa_table, buf, compression="zstd")
    return {
        "kind": "parquet",
        "sim_set_id": yelt.sim_set_id,
        "name": yelt.name,
        "event_catalog_id": yelt.event_catalog_id,
        "num_trials": int(yelt.num_trials),
        "currency": yelt.currency,
        "content_hash": yelt.content_hash,
        "region_peril_keys": getattr(yelt, "region_peril_keys", None),
        "peril_vendor_map": getattr(yelt, "peril_vendor_map", None),
        "parquet_bytes": buf.getvalue(),
    }


def decode_yelt(spec: dict[str, Any], *, env: Mapping[str, str] | None = None) -> YeltTable:
    """Reconstruct a YeltTable inside the worker process."""
    kind = spec["kind"]
    if kind == "builtin_synthetic":
        sim_set_id = str(spec["sim_set_id"])
        num_trials = int(spec["num_trials"])
        content_hash = str(spec["content_hash"])
        is_industry = bool(spec.get("is_industry", False))
        cache_key = (sim_set_id, num_trials, content_hash)
        cached = _remote_cache_get(cache_key)
        if cached is not None:
            return cached

        base_key = (_BUILTIN_BASE_SIM_ID, num_trials, content_hash)
        if not is_industry:
            table = generate_synthetic_sim_set(num_trials=num_trials)
            if table.content_hash != content_hash:
                raise WorkerPayloadError(
                    f"Built-in synthetic YELT hash mismatch for {sim_set_id}: "
                    f"expected {content_hash}, got {table.content_hash}"
                )
            _remote_cache_put(base_key, table)
            return table

        with _REMOTE_YELT_CACHE_LOCK:
            base_table = next(
                (
                    v
                    for key_t, v in _REMOTE_YELT_CACHE.items()
                    if len(key_t) >= 2 and key_t[0] == _BUILTIN_BASE_SIM_ID and key_t[1] == num_trials
                ),
                None,
            )
        if base_table is None:
            base_table = generate_synthetic_sim_set(num_trials=num_trials)
            _remote_cache_put((_BUILTIN_BASE_SIM_ID, num_trials, base_table.content_hash), base_table)
        ind_table = build_aligned_industry_catalog(base_table)
        if ind_table.content_hash != content_hash:
            raise WorkerPayloadError(
                f"Built-in industry YELT hash mismatch for {sim_set_id}: "
                f"expected {content_hash}, got {ind_table.content_hash}"
            )
        _remote_cache_put(cache_key, ind_table)
        return ind_table

    if kind == "shared_parquet":
        from app.services.http_worker import worker_shared_data_dir

        sim_set_id = str(spec.get("sim_set_id") or "").strip()
        if not sim_set_id or not _SAFE_SIM_ID_RE.match(sim_set_id):
            raise WorkerPayloadError(f"Invalid shared Parquet sim_set_id: '{sim_set_id}'.")
        raw_rel = str(spec.get("parquet_rel_path") or "").strip()
        rel_p = Path(raw_rel)
        if (
            not raw_rel
            or rel_p.is_absolute()
            or ".." in rel_p.parts
            or len(rel_p.parts) != 2
            or rel_p.parts[0] != "sim_sets"
            or rel_p.name != f"{sim_set_id}.parquet"
        ):
            raise WorkerPayloadError(f"Invalid shared Parquet reference path: '{raw_rel}'.")
        shared_root = worker_shared_data_dir(env).resolve()
        raw_dir = shared_root / "sim_sets"
        raw_target = shared_root / rel_p
        if raw_dir.is_symlink() or raw_target.is_symlink():
            raise WorkerPayloadError(f"Symlink shared Parquet reference is not permitted: '{raw_rel}'.")
        target = raw_target.resolve()
        if not target.is_relative_to(shared_root) or not target.is_file():
            raise WorkerPayloadError(
                f"Shared Parquet file '{raw_rel}' is missing or outside worker shared storage root."
            )

        st = target.stat()
        num_trials = int(spec["num_trials"])
        content_hash = str(spec["content_hash"])
        rp_keys_raw = spec.get("region_peril_keys")
        rp_keys = [str(k) for k in rp_keys_raw] if isinstance(rp_keys_raw, list) and rp_keys_raw else None
        pvm_raw = spec.get("peril_vendor_map")
        pvm = (
            {str(k).upper(): str(v).upper() for k, v in pvm_raw.items() if k and v}
            if isinstance(pvm_raw, dict) and pvm_raw
            else None
        )
        pvm_sig = tuple(sorted(pvm.items())) if pvm else ()
        cache_key = (
            sim_set_id,
            num_trials,
            content_hash,
            int(st.st_mtime_ns),
            int(st.st_size),
            tuple(rp_keys or ()),
            pvm_sig,
        )
        cached = _remote_cache_get(cache_key)
        if cached is not None:
            return cached

        pa_table = pq.read_table(target)
        decoded_groups: dict[str, np.ndarray] = {}
        for col_name in pa_table.schema.names:
            if col_name.startswith("grp::"):
                g_key = col_name[5:]
                if g_key:
                    decoded_groups[g_key] = np.ascontiguousarray(pa_table[col_name].to_numpy(), dtype=np.float64)
            elif col_name.startswith("grp__"):
                g_key = col_name[5:]
                if g_key:
                    decoded_groups[g_key] = np.ascontiguousarray(pa_table[col_name].to_numpy(), dtype=np.float64)
        loaded_tbl = YeltTable(
            sim_set_id=sim_set_id,
            name=str(spec["name"]),
            event_catalog_id=str(spec["event_catalog_id"]),
            num_trials=num_trials,
            currency=str(spec["currency"]),
            trial_ids=np.ascontiguousarray(pa_table["trial_id"].to_numpy(), dtype=np.uint32),
            event_ids=np.ascontiguousarray(pa_table["event_id"].to_numpy(), dtype=np.uint64),
            day_of_year=np.ascontiguousarray(pa_table["day_of_year"].to_numpy(), dtype=np.uint16),
            rp_ids=np.ascontiguousarray(pa_table["rp_id"].to_numpy(), dtype=np.int32),
            losses=np.ascontiguousarray(pa_table["loss_amount"].to_numpy(), dtype=np.float64),
            content_hash=content_hash,
            region_peril_keys=rp_keys,
            group_losses=decoded_groups or None,
            peril_vendor_map=pvm,
        )
        _remote_cache_put(cache_key, loaded_tbl)
        return loaded_tbl

    if kind == "parquet":
        pa_table = pq.read_table(io.BytesIO(spec["parquet_bytes"]))
        decoded_groups: dict[str, np.ndarray] = {}
        for col_name in pa_table.schema.names:
            if col_name.startswith("grp::"):
                g_key = col_name[5:]
                if g_key:
                    decoded_groups[g_key] = np.ascontiguousarray(pa_table[col_name].to_numpy(), dtype=np.float64)
        rp_keys_raw = spec.get("region_peril_keys")
        rp_keys = [str(k) for k in rp_keys_raw] if isinstance(rp_keys_raw, list) and rp_keys_raw else None
        pvm_raw = spec.get("peril_vendor_map")
        pvm = (
            {str(k).upper(): str(v).upper() for k, v in pvm_raw.items() if k and v}
            if isinstance(pvm_raw, dict) and pvm_raw
            else None
        )
        return YeltTable(
            sim_set_id=str(spec["sim_set_id"]),
            name=str(spec["name"]),
            event_catalog_id=str(spec["event_catalog_id"]),
            num_trials=int(spec["num_trials"]),
            currency=str(spec["currency"]),
            trial_ids=np.ascontiguousarray(pa_table["trial_id"].to_numpy(), dtype=np.uint32),
            event_ids=np.ascontiguousarray(pa_table["event_id"].to_numpy(), dtype=np.uint64),
            day_of_year=np.ascontiguousarray(pa_table["day_of_year"].to_numpy(), dtype=np.uint16),
            rp_ids=np.ascontiguousarray(pa_table["rp_id"].to_numpy(), dtype=np.int32),
            losses=np.ascontiguousarray(pa_table["loss_amount"].to_numpy(), dtype=np.float64),
            content_hash=str(spec["content_hash"]),
            region_peril_keys=rp_keys,
            group_losses=decoded_groups or None,
            peril_vendor_map=pvm,
        )

    raise WorkerPayloadError(f"Unsupported YELT payload kind: {kind!r}")


def _needs_unl_snapshot(programmes: list[ProgrammeDeal]) -> bool:
    return any(
        n.node_type == NodeType.PORTFOLIO_ROLLUP
        for p in programmes
        for n in p.graph.nodes
    )


def build_optimizer_payload(
    *,
    operation: OptimizerOperation,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    num_points: int | None = None,
    unl_snapshot_deals: list[ProgrammeDeal] | None = None,
    unl_linked_deals: dict[str, ProgrammeDeal] | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Serialize all inputs needed to execute an optimizer job remotely on an HTTP worker or Modal."""
    from app.services.region_taxonomy import load_region_taxonomy

    payload: dict[str, Any] = {
        "operation": operation,
        "req": req.model_dump(mode="json"),
        "programmes": [p.model_dump(mode="json") for p in programmes],
        "all_programmes": (
            {k: v.model_dump(mode="json") for k, v in all_programmes.items()}
            if all_programmes is not None
            else None
        ),
        "yelt": encode_yelt(yelt, is_industry=False, env=env),
        "ind_yelt": encode_yelt(ind_yelt, is_industry=True, env=env),
        "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False, env=env) for k, v in (yelt_by_sim_id or {}).items()},
        "num_points": num_points,
        "sim_loss_files": load_sim_loss_files(),
        "experience_fits": serialize_all_experience_fits(),
        "region_taxonomy": load_region_taxonomy().model_dump(mode="json"),
    }
    if unl_snapshot_deals is not None:
        payload["unl_snapshot_deals"] = [p.model_dump(mode="json") for p in unl_snapshot_deals]
        payload["unl_linked_deals"] = {
            k: v.model_dump(mode="json") for k, v in (unl_linked_deals or {}).items()
        }
    plan_ids = referenced_plan_ids(programmes)
    if all_programmes:
        plan_ids |= referenced_plan_ids(list(all_programmes.values()))
    if plan_ids:
        payload["planned_books"] = serialize_planned_books(plan_ids, base_sim_id=yelt.sim_set_id)
    return payload


def _make_remote_unl_resolver(
    unl_snapshot_deals: list[ProgrammeDeal],
    unl_linked_deals: dict[str, ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable | None,
    planned_books: dict[str, list[dict[str, Any]]] | None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> PortfolioUnlResolver:
    books = planned_books or {}

    def _plan_loader(plan_id: str):
        blob = books.get(plan_id)
        if not blob:
            return [], "missing"
        return [ProgrammeDeal.model_validate(item) for item in blob], "ok"

    return make_snapshot_resolver(
        load_current=lambda: unl_snapshot_deals,
        load_yelt=lambda: yelt,
        load_industry_yelt=lambda: ind_yelt,
        plan_loader=_plan_loader,
        extra_deals=lambda: list(unl_linked_deals.values()),
        load_yelt_by_sim_id=(lambda _deals: dict(yelt_by_sim_id)) if yelt_by_sim_id else None,
    )


def execute_optimizer_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Execute a serialized optimizer payload using the existing engine.

    Runs inside the HTTP compute worker or Modal CPU container (and can be called directly in unit tests).
    """
    from app.services.region_taxonomy import bind_region_taxonomy, reset_region_taxonomy_binding

    catalog = payload.get("sim_loss_files")
    token = bind_sim_loss_files(catalog) if isinstance(catalog, dict) else None
    raw_fits = payload.get("experience_fits")
    fit_token = bind_experience_fits(deserialize_experience_fits(raw_fits)) if isinstance(raw_fits, dict) else None
    raw_tax = payload.get("region_taxonomy")
    tax_token = bind_region_taxonomy(raw_tax) if isinstance(raw_tax, dict) else None
    try:
        return _execute_optimizer_payload_inner(payload)
    finally:
        if tax_token is not None:
            reset_region_taxonomy_binding(tax_token)
        if fit_token is not None:
            reset_experience_fits(fit_token)
        if token is not None:
            reset_sim_loss_files(token)


def _execute_optimizer_payload_inner(payload: dict[str, Any]) -> dict[str, Any]:
    operation: OptimizerOperation = payload["operation"]
    req = OptimizerRequest.model_validate(payload["req"])
    programmes = [ProgrammeDeal.model_validate(p) for p in payload["programmes"]]
    raw_all = payload.get("all_programmes")
    all_programmes = (
        {k: ProgrammeDeal.model_validate(v) for k, v in raw_all.items()}
        if raw_all is not None
        else None
    )
    yelt = decode_yelt(payload["yelt"])
    ind_yelt = decode_yelt(payload["ind_yelt"])
    raw_yelts = payload.get("yelt_by_sim_id") or {}
    yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_yelts.items()} if raw_yelts else None

    resolver = None
    if payload.get("unl_snapshot_deals") is not None:
        unl_deals = [ProgrammeDeal.model_validate(p) for p in payload["unl_snapshot_deals"]]
        unl_linked = {
            k: ProgrammeDeal.model_validate(v)
            for k, v in (payload.get("unl_linked_deals") or {}).items()
        }
        resolver = _make_remote_unl_resolver(
            unl_deals,
            unl_linked,
            yelt,
            ind_yelt,
            payload.get("planned_books"),
            yelt_by_sim_id,
        )

    lineage = LineageRegistry(persist=False)
    num_points = payload.get("num_points")

    if operation == "solve":
        res = solve_portfolio_optimization(
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            portfolio_unl_resolver=resolver,
            yelt_by_sim_id=yelt_by_sim_id,
        )
        return _result_envelope(operation, res.model_dump(mode="json"))

    if operation == "frontier":
        kwargs: dict[str, Any] = {}
        if num_points is not None:
            kwargs["num_points"] = int(num_points)
        pts = compute_efficient_frontier(
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            portfolio_unl_resolver=resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            **kwargs,
        )
        return _result_envelope(operation, [pt.model_dump(mode="json") for pt in pts])

    if operation == "explore":
        kwargs = {}
        if num_points is not None:
            kwargs["num_points"] = int(num_points)
        res = explore_efficient_frontier(
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            portfolio_unl_resolver=resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            **kwargs,
        )
        return _result_envelope(operation, res.model_dump(mode="json"))

    raise WorkerPayloadError(f"Unknown optimizer operation: {operation!r}")


def _result_envelope(operation: OptimizerOperation, result: Any) -> dict[str, Any]:
    """Stamp the solver revision on every solve, frontier, and explore result."""
    return {"operation": operation, "result": result, "solver_engine_rev": SOLVER_ENGINE_REV}


def solver_worker_is_current(envelope: Mapping[str, Any] | Any) -> bool:
    """True only when this process and the worker agree on the hard-constraint revision."""
    if not isinstance(envelope, Mapping):
        return False
    return envelope.get("solver_engine_rev") == SOLVER_ENGINE_REV


def deserialize_optimizer_result(operation: OptimizerOperation, envelope: dict[str, Any]) -> Any:
    """Rehydrate the Pydantic response model returned by `execute_optimizer_payload`."""
    raw = envelope["result"]
    if operation == "solve":
        return OptimizerResponse.model_validate(raw)
    if operation == "frontier":
        return [FrontierPoint.model_validate(pt) for pt in raw]
    if operation == "explore":
        return FrontierExplorerResponse.model_validate(raw)
    raise ValueError(f"Unknown optimizer operation: {operation!r}")


def _invoke_modal_function(
    payload: dict[str, Any],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Lazily import `modal` and invoke the deployed CPU function via `Function.from_name`."""
    import modal  # noqa: PLC0415 — lazy import so local runs never depend on modal

    app_name, environment_name = modal_target_config(env)
    lookup_kwargs: dict[str, Any] = {}
    if environment_name is not None:
        lookup_kwargs["environment_name"] = environment_name
    fn = modal.Function.from_name(app_name, MODAL_FUNCTION_NAME, **lookup_kwargs)
    return fn.remote(payload)


def _modal_inflight_key(payload: dict[str, Any], *, env: Mapping[str, str] | None = None) -> str:
    """Content-addressed fingerprint for coalescing concurrent identical Modal calls."""
    from app.services.lineage import canonical_hash

    app_name, env_name = modal_target_config(env)
    prog_vers = [
        (
            p.get("programmeId") or p.get("programme_id"),
            p.get("version"),
            p.get("updatedAt") or p.get("updated_at"),
        )
        for p in (payload.get("programmes") or [])
        if isinstance(p, Mapping)
    ]
    return canonical_hash(
        {
            "app": app_name,
            "env": env_name,
            "op": payload.get("operation"),
            "pts": payload.get("num_points"),
            "req": payload.get("req"),
            "yelt": (payload.get("yelt") or {}).get("content_hash"),
            "ind_yelt": (payload.get("ind_yelt") or {}).get("content_hash"),
            "extra_yelts": sorted(
                (str(k), (v or {}).get("content_hash"))
                for k, v in (payload.get("yelt_by_sim_id") or {}).items()
                if isinstance(v, Mapping)
            ),
            "fits": payload.get("experience_fits"),
            "progs": prog_vers,
            "plans": sorted((payload.get("planned_books") or {}).keys()),
            "region_tax": payload.get("region_taxonomy"),
        }
    )


def _invoke_modal_singleflight(
    payload: dict[str, Any],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Coalesce concurrent identical Modal calls so gateway/browser retries join the active job."""
    key = _modal_inflight_key(payload, env=env)
    leader = False
    with _INFLIGHT_MODAL_LOCK:
        fut = _INFLIGHT_MODAL_JOBS.get(key)
        if fut is None:
            fut = Future()
            _INFLIGHT_MODAL_JOBS[key] = fut
            leader = True
    if not leader:
        _log.info("Joining in-flight Modal optimizer job (%s, key=%s)", payload.get("operation"), key[:12])
        return fut.result()
    try:
        envelope = _invoke_modal_function(payload, env=env)
    except BaseException as exc:
        with _INFLIGHT_MODAL_LOCK:
            _INFLIGHT_MODAL_JOBS.pop(key, None)
        fut.set_exception(exc)
        raise
    else:
        with _INFLIGHT_MODAL_LOCK:
            _INFLIGHT_MODAL_JOBS.pop(key, None)
        fut.set_result(envelope)
        return envelope


def explore_retro_worker_is_current(result: Any) -> bool:
    """True when every retro package on the frontier was built by the current engine.

    An older Modal image omits ``retro_engine_rev``. Validating that package fills
    ``tower`` with false and the bought-cover minimum with zero, which is how a run
    that asked for a tower and a 100% line comes back as overlapping partial lines
    at the raw 1-in-5 and 1-in-10 attachments.
    """
    frontier = getattr(result, "frontier", None) or []
    stacks = [pt.retro_stack for pt in frontier if getattr(pt, "retro_stack", None) is not None]
    if not stacks:
        return True
    return all(getattr(stack, "retro_engine_rev", None) == RETRO_ENGINE_REV for stack in stacks)


def _mark_retro_worker_stale() -> None:
    global _retro_worker_stale_until
    _retro_worker_stale_until = time.monotonic() + _RETRO_WORKER_STALE_FOR_S


def _retro_worker_known_stale() -> bool:
    return time.monotonic() < _retro_worker_stale_until


def _worker_rejected_empty_tail_cap(exc: BaseException) -> bool:
    """An older worker still requires a number, so an empty tail row sent as null is rejected.

    Either field alone is enough. A book with one cap set and the other empty must still
    be solved here, with the empty row left uncapped. That image must not fill in 110 or 135.
    """
    text = str(exc)
    if "None" not in text:
        return False
    return "max_tvar_100_m" in text or "max_tvar_250_m" in text


def _run_optimizer_locally(
    *,
    operation: OptimizerOperation,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None,
    portfolio_unl_resolver: PortfolioUnlResolver | None,
    num_points: int | None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> Any:
    kwargs: dict[str, Any] = {}
    if num_points is not None:
        kwargs["num_points"] = num_points
    if operation == "solve":
        return solve_portfolio_optimization(
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            portfolio_unl_resolver=portfolio_unl_resolver,
            yelt_by_sim_id=yelt_by_sim_id,
        )
    if operation == "frontier":
        return compute_efficient_frontier(
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            portfolio_unl_resolver=portfolio_unl_resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            **kwargs,
        )
    if operation == "explore":
        return explore_efficient_frontier(
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            portfolio_unl_resolver=portfolio_unl_resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            **kwargs,
        )
    raise ValueError(f"Unknown optimizer operation: {operation!r}")


def dispatch_optimizer_run(
    *,
    operation: OptimizerOperation,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    unl_snapshot_loader: Callable[[], tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal]]] | None = None,
    num_points: int | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
) -> Any:
    """Run an optimizer/frontier job on Modal when configured, otherwise locally in-process.

    A worker that omits ``solver_engine_rev`` predates hard portfolio constraints. Its
    result is discarded and the job is solved again in this process, for solve, frontier,
    and explore alike. A joint retro explore whose packages omit the retro revision is
    treated the same way.
    """
    local_kwargs = dict(
        operation=operation,
        req=req,
        programmes=programmes,
        yelt=yelt,
        ind_yelt=ind_yelt,
        lineage=lineage,
        all_programmes=all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
        num_points=num_points,
        yelt_by_sim_id=yelt_by_sim_id,
    )

    def _return_local() -> Any:
        return guard_returned_optimizer_result(
            operation,
            _run_optimizer_locally(**local_kwargs),
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            all_programmes=all_programmes,
            portfolio_unl_resolver=portfolio_unl_resolver,
        )

    from app.services.http_worker import invoke_http_worker, is_http_worker_configured

    use_http_worker = is_http_worker_configured(env)
    retro_explore = operation == "explore" and bool(req.suggest_retro_from_market)
    if not use_http_worker and (not is_modal_configured(env) or _retro_worker_known_stale()):
        if is_modal_configured(env):
            _log.warning(
                "Optimizer is running locally because the Modal worker predates hard portfolio constraints"
            )
        return _return_local()

    unl_deals = None
    unl_linked = None
    if unl_snapshot_loader is not None and _needs_unl_snapshot(programmes):
        unl_deals, unl_linked = unl_snapshot_loader()

    payload = build_optimizer_payload(
        operation=operation,
        req=req,
        programmes=programmes,
        yelt=yelt,
        ind_yelt=ind_yelt,
        all_programmes=all_programmes,
        num_points=num_points,
        unl_snapshot_deals=unl_deals,
        unl_linked_deals=unl_linked,
        yelt_by_sim_id=yelt_by_sim_id,
        env=env,
    )
    if use_http_worker:
        envelope = invoke_http_worker("/internal/v1/optimizer", payload, env=env)
    else:
        try:
            envelope = _invoke_modal_singleflight(payload, env=env)
        except Exception as exc:
            if not _worker_rejected_empty_tail_cap(exc):
                raise
            _mark_retro_worker_stale()
            _log.warning(
                "Modal optimizer worker rejected an empty tail cap. "
                "Re-solving locally so an omitted 1-in-100 or 1-in-250 row stays uncapped."
            )
            return _return_local()
    if not solver_worker_is_current(envelope):
        _mark_retro_worker_stale()
        _log.warning(
            "Modal optimizer worker omitted solver engine rev %s. "
            "Re-solving locally so a set portfolio row stays a hard cap.",
            SOLVER_ENGINE_REV,
        )
        return _return_local()
    result = deserialize_optimizer_result(operation, envelope)
    if retro_explore and not explore_retro_worker_is_current(result):
        _mark_retro_worker_stale()
        _log.warning(
            "Modal optimizer worker omitted retro engine rev %s. "
            "Re-solving the joint retro frontier locally so the tower and the bought-cover minimum apply.",
            RETRO_ENGINE_REV,
        )
        return _return_local()
    manifest = getattr(result, "manifest", None)
    if manifest is not None:
        lineage.save_manifest(manifest)
    return guard_returned_optimizer_result(
        operation,
        result,
        req=req,
        programmes=programmes,
        yelt=yelt,
        ind_yelt=ind_yelt,
        all_programmes=all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
    )
