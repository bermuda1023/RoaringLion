"""Tests for parallel zero-HashMap Rust EP splits, Rust YELT reconciliation/merge, and shared worker Parquet storage."""

from __future__ import annotations

import json
import numpy as np
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

import roaring_lion_engine as rle

from app.engine.elt_simulator import reconcile_area_yelt_to_portfolio_all
from app.engine.sim_generator import YeltTable
from app.main import LINEAGE, SIM_STORE, app
from app.services.http_worker import worker_shared_data_dir
from app.services.optimizer_dispatch import decode_yelt, encode_yelt
from app.services.rdm_connector import ingest_rdm_plt_table
from app.services.region_taxonomy import (
    RegionDefinition,
    RegionTaxonomyConfig,
    aggregate_yelt_by_taxonomy,
)
from app.services.vendor_yelts import TickedRunSpec, ensure_merged_yelt_id
from app.worker_app import worker_app

client = TestClient(app)


def test_parallel_zero_hashmap_portfolio_ep_splits_preserves_negative_hedges_and_multistate_merges():
    """Parallel trial-bucketed Rust portfolio_ep_splits matches exact netted OEP/AEP across negative hedges, rp=-1, and custom regions."""
    # 5 trials, multiple events, including:
    # - Trial 1, Event 10: TX=$6, LA=$4, negative hedge on rp=-1 (-$3) -> portfolio net = $7; Gulf net = $10; TX = $6; LA = $4
    # - Trial 2, Event 20: FL=$10, FL hedge=-$14 -> net = -$4 (negative first event preserved on OEP!)
    # - Trial 2, Event 21: FL=$2 -> second event on trial 2; FL OEP = max(-4, 2) = 2, AEP = -2
    # - Trial 3, Event 30: FL=-$5 (only event in trial 3 is negative -> OEP = -5, AEP = -5)
    # - Trial 4: zero-loss year -> OEP = 0, AEP = 0
    # - Trial 5, Event 50: CA=$20 -> OEP = 20, AEP = 20
    events = np.array([6.0, 4.0, -3.0, 10.0, -14.0, 2.0, -5.0, 20.0], dtype=np.float64)
    trials = np.array([1, 1, 1, 2, 2, 2, 3, 5], dtype=np.uint32)
    event_ids = np.array([10, 10, 10, 20, 20, 21, 30, 50], dtype=np.uint64)
    rps = np.array([0, 1, -1, 2, 2, 2, 2, 3], dtype=np.int32)
    keys = ["US-TX-WS", "US-LA-WS", "US-FL-WS", "US-CA-EQ"]
    region_overrides = ["US-GULF", "US-GULF", "US-FL", "US-CA"]

    raw = json.loads(
        rle.portfolio_ep_splits(
            events, trials, event_ids, rps, 5, [5.0, 2.5], keys, region_overrides
        )
    )

    # Portfolio trials: T1=7, T2=-2 (OEP=2), T3=-5 (OEP=-5), T4=0, T5=20 -> sum=20, AAL=4.0, max_occ=20
    pt5 = next(p for p in raw["curve"] if abs(p["return_period"] - 5.0) < 1e-6)
    assert pt5["oep"] == pytest.approx(20.0)
    assert pt5["aep"] == pytest.approx(20.0)

    gulf = next(s for s in raw["by_region"] if s["key"] == "US-GULF")
    assert gulf["max_occ"] == pytest.approx(10.0)  # TX + LA summed on Event 10 before max!
    assert gulf["aal"] == pytest.approx(2.0)

    fl = next(s for s in raw["by_region"] if s["key"] == "US-FL")
    # FL trial AEPs: [0, -2, -5, 0, 0] -> sum=-7 -> AAL=-1.4; max_occ = max(0, 2, -5, 0, 0) = 2.0
    assert fl["aal"] == pytest.approx(-1.4)
    assert fl["max_occ"] == pytest.approx(2.0)


def test_rust_reconcile_area_to_all_and_aggregate_yelt_rows_parallel():
    """Rust kernels reconcile multi-area events to exact portfolio ALL and merge same-vendor & regional rows."""
    area_yelt = YeltTable(
        sim_set_id="sim-area-test",
        name="Area Test",
        event_catalog_id="CAT1",
        num_trials=10,
        currency="USD",
        trial_ids=np.array([1, 1, 2], dtype=np.uint32),
        event_ids=np.array([1001, 1001, 2002], dtype=np.uint64),
        day_of_year=np.array([200, 200, 150], dtype=np.uint16),
        rp_ids=np.array([0, 1, 2], dtype=np.int32),
        losses=np.array([6.0, 4.0, 5.0], dtype=np.float64),
        content_hash="area_h",
        region_peril_keys=["US-TX-WS", "US-LA-WS", "US-CA-EQ"],
    )
    all_yelt = YeltTable(
        sim_set_id="sim-all-test",
        name="All Test",
        event_catalog_id="CAT1",
        num_trials=10,
        currency="USD",
        trial_ids=np.array([1], dtype=np.uint32),
        event_ids=np.array([1001], dtype=np.uint64),
        day_of_year=np.array([200], dtype=np.uint16),
        rp_ids=np.array([0], dtype=np.int32),
        losses=np.array([15.0], dtype=np.float64),
        content_hash="all_h",
        region_peril_keys=["US-ALL-WS"],
    )

    reconciled = reconcile_area_yelt_to_portfolio_all(area_yelt, all_yelt)
    assert np.allclose(reconciled.losses, [9.0, 6.0, 5.0])

    tax = RegionTaxonomyConfig(
        active=True,
        regions=[
            RegionDefinition(region_code="US-GULF", label="US Gulf", country="US", areas=["US-TX", "US-LA"]),
            RegionDefinition(region_code="US-CA", label="California", country="US", areas=["US-CA"]),
        ],
    )
    agg = aggregate_yelt_by_taxonomy(reconciled, taxonomy=tax)
    assert agg.region_peril_keys == ["US-GULF-WS", "US-CA-EQ"]
    assert len(agg.losses) == 2
    assert agg.losses.tolist() == pytest.approx([15.0, 5.0])

    # Also exercise vendor_yelts additive merge via Rust aggregate_yelt_rows_parallel
    plt_a = pa.table({
        "trial_id": pa.array([1, 2], type=pa.uint32()),
        "event_id": pa.array([501, 502], type=pa.uint64()),
        "day_of_year": pa.array([210, 220], type=pa.uint16()),
        "loss": pa.array([3_000_000.0, 4_000_000.0], type=pa.float64()),
        "area_code": pa.array(["TX", "TX"]),
    })
    plt_b = pa.table({
        "trial_id": pa.array([1], type=pa.uint32()),
        "event_id": pa.array([501], type=pa.uint64()),
        "day_of_year": pa.array([210], type=pa.uint16()),
        "loss": pa.array([2_000_000.0], type=pa.float64()),
        "area_code": pa.array(["TX"]),
    })
    d_a = ingest_rdm_plt_table(
        sim_store=SIM_STORE, lineage=LINEAGE, plt_table=plt_a,
        name="Personal TX", event_catalog_id="CAT_V", peril="WS", num_trials=10, loss_unit="USD",
    )
    d_b = ingest_rdm_plt_table(
        sim_store=SIM_STORE, lineage=LINEAGE, plt_table=plt_b,
        name="Commercial TX", event_catalog_id="CAT_V", peril="WS", num_trials=10, loss_unit="USD",
    )
    merged_id = ensure_merged_yelt_id(
        SIM_STORE,
        "RMS",
        [
            TickedRunSpec(run_key="r1", vendor="RMS", sim_set_id=d_a.sim_set_id),
            TickedRunSpec(run_key="r2", vendor="RMS", sim_set_id=d_b.sim_set_id),
        ],
    )
    merged_tbl = SIM_STORE.get_yelt(merged_id)
    assert len(merged_tbl.losses) == 2
    assert merged_tbl.losses.tolist() == pytest.approx([5.0, 4.0])


def test_shared_readonly_parquet_worker_transport_security_and_caching(monkeypatch):
    """Shared Parquet mode sends compact path references, validates against traversal, and falls back safely."""
    plt_tbl = pa.table({
        "trial_id": pa.array([1, 2], type=pa.uint32()),
        "event_id": pa.array([9001, 9002], type=pa.uint64()),
        "day_of_year": pa.array([100, 200], type=pa.uint16()),
        "loss": pa.array([7_500_000.0, 2_500_000.0], type=pa.float64()),
        "area_code": pa.array(["FL", "TX"]),
    })
    detail = ingest_rdm_plt_table(
        sim_store=SIM_STORE,
        lineage=LINEAGE,
        plt_table=plt_tbl,
        name="Shared Storage Test PLT",
        event_catalog_id="CAT_SHARED",
        peril="WS",
        num_trials=10,
        loss_unit="USD",
    )
    yelt = SIM_STORE.get_yelt(detail.sim_set_id)

    shared_env = {
        "KRAKEN_WORKER_URL": "http://worker:8001",
        "KRAKEN_WORKER_USE_SHARED_STORAGE": "1",
        "KRAKEN_SHARED_DATA_DIR": str(worker_shared_data_dir()),
    }

    # 1. Persisted YELT with matching hash encodes as tiny `shared_parquet` reference (zero raw bytes)
    spec = encode_yelt(yelt, is_industry=False, env=shared_env)
    assert spec["kind"] == "shared_parquet"
    assert "parquet_bytes" not in spec
    assert spec["parquet_rel_path"] == f"sim_sets/{yelt.sim_set_id}.parquet"

    decoded = decode_yelt(spec, env=shared_env)
    assert np.array_equal(decoded.trial_ids, yelt.trial_ids)
    assert np.allclose(decoded.losses, yelt.losses)
    assert decoded.region_peril_keys == yelt.region_peril_keys

    # Second decode hits worker in-RAM LRU cache (returns exact cached object)
    decoded_cached = decode_yelt(spec, env=shared_env)
    assert decoded_cached is decoded

    # 2. Modified/unsaved in-memory YELT (hash mismatch) safely falls back to inline Parquet bytes
    mutated = YeltTable(
        sim_set_id=yelt.sim_set_id,
        name=yelt.name,
        event_catalog_id=yelt.event_catalog_id,
        num_trials=yelt.num_trials,
        currency=yelt.currency,
        trial_ids=yelt.trial_ids,
        event_ids=yelt.event_ids,
        day_of_year=yelt.day_of_year,
        rp_ids=yelt.rp_ids,
        losses=yelt.losses * 2.0,
        content_hash="mutated_unsaved_hash_00000000",
        region_peril_keys=yelt.region_peril_keys,
    )
    fallback_spec = encode_yelt(mutated, is_industry=False, env=shared_env)
    assert fallback_spec["kind"] == "parquet"
    assert isinstance(fallback_spec["parquet_bytes"], bytes)

    # 3. Modal-only env (no KRAKEN_WORKER_URL) NEVER emits shared_parquet
    modal_env = {
        "MODAL_TOKEN_ID": "ak-test",
        "MODAL_TOKEN_SECRET": "as-test",
        "KRAKEN_WORKER_USE_SHARED_STORAGE": "1",
    }
    assert encode_yelt(yelt, is_industry=False, env=modal_env)["kind"] == "parquet"

    # 4. Path-traversal attempts on worker decode are strictly rejected
    for evil_path in ("../roaring_lion.db", "../../etc/passwd.parquet", "/tmp/evil.parquet", "sim_sets/../evil.parquet"):
        with pytest.raises(ValueError):
            decode_yelt({**spec, "content_hash": f"evil-{evil_path}", "parquet_rel_path": evil_path}, env=shared_env)

    # 5. Worker health and API deployment-status both report shared storage status cleanly
    monkeypatch.setenv("KRAKEN_WORKER_URL", "http://worker:8001")
    monkeypatch.setenv("KRAKEN_WORKER_USE_SHARED_STORAGE", "1")
    worker_client = TestClient(worker_app)
    wh = worker_client.get("/internal/v1/health")
    assert wh.status_code == 200
    assert wh.json()["sharedStorageEnabled"] is True

    ds = client.get("/api/system/deployment-status")
    assert ds.status_code == 200
    assert ds.json()["workerSharedStorage"] is True
