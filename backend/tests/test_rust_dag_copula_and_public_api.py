"""Verification suite for:
1. Rust whole-DAG executor (`eval_dag_rust`) + Rayon multi-deal batch rollup (`eval_dags_batch_rust`)
   + fused uplift/thinning (`apply_uplifts_and_thin_yelt`) parity against Python reference paths.
2. Rust copula rank-bridge (`iman_conover_sources_rust`, `emit_mapped_years_rust`,
   `map_cross_vendor_perils_rust`) and reshaper kernels (`sort_yelt_parallel_rust`, `oep_aep_and_rps_rust`).
3. Scoped machine-to-machine Service API Keys (`KRAKEN_AUTH_MODE=api_key` & hybrid `trusted_proxy`),
   headless `/api/v1/*` stateless & portfolio routes, and OpenAPI 3.1 schema enrichment.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import roaring_lion_engine as rle
from fastapi.testclient import TestClient

from app.engine.sim_generator import RP_TO_ID, YeltTable
from app.engine.slice_runner import (
    apply_deal_view,
    evaluate_portfolio_rollup,
    evaluate_programme_dag,
)
from app.engine.trial_map import annual_losses, map_cross_vendor_to_master, map_to_book_view
from app.engine.uplift_frequency import thin_losses_for_rules
from app.engine.yelt_reshaper import OepTargetPoint, YeltReshapeRequest, reshape_yelt_curve
from app.main import CONTRACT_STORE, app
from app.models.domain import (
    CurvePoint,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftRule,
    UpliftSet,
)
from app.models.enums import ContractDirection, NodeType, ProgrammeStatus, ViewOfRisk
from app.services.api_keys import API_KEYS_FILE_ENV, API_KEYS_JSON_ENV
from app.services.lineage import LineageRegistry
from app.services.secret_redaction import scrub_text

client = TestClient(app)


def _sample_yelt(num_trials: int = 200, seed: int = 77) -> YeltTable:
    rng = np.random.default_rng(seed)
    n_rows = num_trials * 2
    t = rng.integers(1, num_trials + 1, size=n_rows, dtype=np.uint32)
    e = rng.integers(1000, 999999, size=n_rows, dtype=np.uint64)
    d = rng.integers(1, 366, size=n_rows, dtype=np.uint16)
    r = rng.choice([int(RP_TO_ID["US-FL-WS"]), int(RP_TO_ID["US-CA-EQ"])], size=n_rows).astype(np.int32)
    l = rng.lognormal(mean=3.2, sigma=0.75, size=n_rows).astype(np.float64)
    order = np.lexsort((e, d, t))
    t_s = np.ascontiguousarray(t[order], dtype=np.uint32)
    e_s = np.ascontiguousarray(e[order], dtype=np.uint64)
    d_s = np.ascontiguousarray(d[order], dtype=np.uint16)
    r_s = np.ascontiguousarray(r[order], dtype=np.int32)
    l_s = np.ascontiguousarray(l[order], dtype=np.float64)
    return YeltTable(
        sim_set_id="sim-rust-dag-test",
        name="Rust DAG Test YELT",
        event_catalog_id="TEST_CAT",
        num_trials=num_trials,
        currency="USD",
        trial_ids=t_s,
        event_ids=e_s,
        day_of_year=d_s,
        rp_ids=r_s,
        losses=l_s,
        content_hash="rust-dag-test-hash",
        group_losses={
            "PERSONAL": np.ascontiguousarray(l_s * 0.6, dtype=np.float64),
            "COMMERCIAL": np.ascontiguousarray(l_s * 0.4, dtype=np.float64),
        },
    )


def _complex_deal(programme_id: str, sim_set_id: str, *, ilw_trigger_type: str = "PRO_RATA") -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=programme_id,
        cedent_name="Rust Parity Cedent",
        programme_name=f"Complex Tower {programme_id}",
        treaty_year=2027,
        renewal_period="1/1",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        currency="USD",
        written_line=0.5,
        signed_line=0.5,
        deposit_premium=12.0,
        limit=50.0,
        rol=0.24,
        collateral_required=25.0,
        sim_set_id=sim_set_id,
        region_perils=["US-FL-WS", "US-CA-EQ"],
        perils=[],
        uplift_set=UpliftSet(
            uplift_set_id=f"up-{programme_id}",
            name="Test Uplift",
            rules=[
                UpliftRule(
                    region_peril_key="US-FL-WS",
                    flat_severity_factor=1.12,
                    curve_points=[
                        CurvePoint(loss_threshold=10.0, factor=1.0),
                        CurvePoint(loss_threshold=80.0, factor=1.2),
                    ],
                    additive_load=0.5,
                    calibration_source="PARETO",
                    frequency_factor=0.85,
                )
            ],
        ),
        graph=GraphSpec(
            graph_id=f"g-{programme_id}",
            name=f"Graph {programme_id}",
            nodes=[
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={}),
                GraphNodeSpec(
                    node_id="flt-rp",
                    node_type=NodeType.REGION_PERIL_FILTER,
                    label="FL Wind Personal",
                    params={"regionPerils": ["US-FL-WS"], "customGroupings": ["PERSONAL"]},
                ),
                GraphNodeSpec(
                    node_id="flt-date",
                    node_type=NodeType.DATE_WINDOW_FILTER,
                    label="Season Window",
                    params={"startDay": 150, "endDay": 330},
                ),
                GraphNodeSpec(
                    node_id="flt-size",
                    node_type=NodeType.LOSS_SIZE_FILTER,
                    label="Min Size",
                    params={"minLoss": 5.0, "maxLoss": 500.0},
                ),
                GraphNodeSpec(
                    node_id="up-node",
                    node_type=NodeType.UPLIFT,
                    label="Node Load",
                    params={"factor": 1.05, "additiveLoad": 0.25},
                ),
                GraphNodeSpec(
                    node_id="occ",
                    node_type=NodeType.OCC_XL,
                    label="Occ XL",
                    params={
                        "occLimit": 50.0,
                        "occAttachment": 25.0,
                        "occFranchise": 2.0,
                        "reinstatements": 1.0,
                        "ripRate": 1.0,
                        "depositPremium": 12.0,
                        "placedShare": 0.5,
                    },
                ),
                GraphNodeSpec(
                    node_id="agg",
                    node_type=NodeType.AGG_XL,
                    label="Agg XL",
                    params={
                        "aggLimit": 30.0,
                        "aggAttachment": 40.0,
                        "perEventFranchise": 5.0,
                        "perEventCap": 40.0,
                        "depositPremium": 6.0,
                        "placedShare": 0.5,
                    },
                ),
                GraphNodeSpec(
                    node_id="qs",
                    node_type=NodeType.QUOTA_SHARE,
                    label="QS",
                    params={
                        "cessionShare": 0.2,
                        "eventCap": 25.0,
                        "aggCap": 45.0,
                        "depositPremium": 4.0,
                        "placedShare": 0.5,
                    },
                ),
                GraphNodeSpec(
                    node_id="surplus",
                    node_type=NodeType.SURPLUS_SHARE,
                    label="Surplus",
                    params={
                        "retentionLine": 15.0,
                        "numLines": 3.0,
                        "subjectSumInsured": 60.0,
                        "depositPremium": 3.0,
                        "placedShare": 0.5,
                    },
                ),
                GraphNodeSpec(
                    node_id="ilw",
                    node_type=NodeType.ILW_OPTION,
                    label="ILW",
                    params={
                        "trigger": 30.0,
                        "exhaustion": 70.0,
                        "limit": 20.0,
                        "triggerType": ilw_trigger_type,
                        "depositPremium": 3.0,
                        "placedShare": 0.5,
                    },
                ),
                GraphNodeSpec(
                    node_id="combo",
                    node_type=NodeType.COMBINATION,
                    label="Combo",
                    params={},
                ),
                GraphNodeSpec(
                    node_id="out-p",
                    node_type=NodeType.PRICING_OUTPUT,
                    label="Pricing Output",
                    params={"contractId": ""},
                ),
            ],
            edges=[
                GraphEdgeSpec(edge_id="e1", source="src", target="flt-rp"),
                GraphEdgeSpec(edge_id="e2", source="flt-rp", target="flt-date"),
                GraphEdgeSpec(edge_id="e3", source="flt-date", target="flt-size"),
                GraphEdgeSpec(edge_id="e4", source="flt-size", target="up-node"),
                GraphEdgeSpec(edge_id="e5", source="up-node", target="occ"),
                GraphEdgeSpec(edge_id="e6", source="up-node", target="agg"),
                GraphEdgeSpec(edge_id="e7", source="src", target="qs"),
                GraphEdgeSpec(edge_id="e8", source="src", target="surplus"),
                GraphEdgeSpec(edge_id="e9", source="up-node", target="ilw"),
                GraphEdgeSpec(edge_id="e10", source="occ", target="combo", sign=1, weight=1.0),
                GraphEdgeSpec(edge_id="e11", source="agg", target="combo", sign=1, weight=0.5),
                GraphEdgeSpec(edge_id="e12", source="combo", target="out-p"),
            ],
        ),
    )


def test_fused_rust_uplift_and_thin_matches_two_step_python():
    yelt = _sample_yelt(num_trials=150)
    up = UpliftSet(
        uplift_set_id="up-fused",
        name="Fused Test",
        rules=[
            UpliftRule(
                region_peril_key="US-FL-WS",
                flat_severity_factor=1.18,
                curve_points=[CurvePoint(loss_threshold=20.0, factor=1.0), CurvePoint(loss_threshold=100.0, factor=1.35)],
                additive_load=1.25,
                calibration_source="PARETO",
                frequency_factor=0.65,
            )
        ],
    )
    fused = apply_deal_view(yelt, up, ViewOfRisk.ADJUSTED)
    rules_json = json.dumps(
        [
            {
                "region_peril_id": int(RP_TO_ID["US-FL-WS"]),
                "flat_severity_factor": 1.18,
                "curve_points": [
                    {"loss_threshold": 20.0, "factor": 1.0},
                    {"loss_threshold": 100.0, "factor": 1.35},
                ],
                "additive_load": 1.25,
                "min_loss": None,
                "max_loss": None,
            }
        ]
    )
    adj_only = rle.apply_uplifts_yelt(yelt.losses, yelt.rp_ids, rules_json)
    expected = thin_losses_for_rules(adj_only, yelt.event_ids, yelt.rp_ids, up.rules)
    assert not np.allclose(fused, adj_only), "Expected frequency thinning to drop events"
    np.testing.assert_allclose(fused, expected, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("ilw_mode", ["BINARY", "PRO_RATA", "AGGREGATE", "SECOND_EVENT"])
def test_rust_whole_dag_matches_python_dag_bit_for_bit(ilw_mode: str):
    yelt = _sample_yelt(num_trials=200)
    deal = _complex_deal(f"p-dag-{ilw_mode}", yelt.sim_set_id, ilw_trigger_type=ilw_mode)
    lin = LineageRegistry(persist=False)

    # Reference path: compute_metrics=True uses Python orchestration + _NODE_CACHE
    _, ref_vecs = evaluate_programme_dag(
        deal,
        yelt,
        lin,
        views=[ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED],
        compute_metrics=True,
        need_events=True,
        need_occurrence=True,
    )
    # Rust whole-DAG path: compute_metrics=False runs entire DAG in one GIL-released Rust call
    _, rust_vecs = evaluate_programme_dag(
        deal,
        yelt,
        lin,
        views=[ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED],
        compute_metrics=False,
        need_events=True,
        need_occurrence=True,
    )

    for view_key in ("UNADJUSTED", "ADJUSTED"):
        for nid in ("occ", "agg", "qs", "surplus", "ilw", "combo", "out-p"):
            np.testing.assert_allclose(
                rust_vecs["annual"][view_key][nid],
                ref_vecs["annual"][view_key][nid],
                rtol=1e-11,
                atol=1e-11,
            )
            np.testing.assert_allclose(
                rust_vecs["rip"][view_key][nid],
                ref_vecs["rip"][view_key][nid],
                rtol=1e-11,
                atol=1e-11,
            )
            np.testing.assert_allclose(
                rust_vecs["events"][view_key][nid],
                ref_vecs["events"][view_key][nid],
                rtol=1e-11,
                atol=1e-11,
            )
            np.testing.assert_allclose(
                rust_vecs["occurrence"][view_key][nid],
                ref_vecs["occurrence"][view_key][nid],
                rtol=1e-11,
                atol=1e-11,
            )


def test_rust_batch_portfolio_rollup_matches_serial_rollup(monkeypatch: pytest.MonkeyPatch):
    yelt = _sample_yelt(num_trials=200, seed=99)
    deals = [
        _complex_deal("p-batch-1", yelt.sim_set_id, ilw_trigger_type="PRO_RATA"),
        _complex_deal("p-batch-2", yelt.sim_set_id, ilw_trigger_type="BINARY"),
        _complex_deal("p-batch-3", yelt.sim_set_id, ilw_trigger_type="AGGREGATE"),
    ]
    all_map = {d.programme_id: d for d in deals}

    # 1. Batched Rayon execution
    batched = evaluate_portfolio_rollup(
        portfolio_id="test-batched",
        portfolio_name="Batched",
        programmes=deals,
        yelt=yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=500.0,
        lineage=LineageRegistry(persist=False),
        all_programmes=all_map,
    )

    # 2. Force serial fallback to verify exact parity
    monkeypatch.delattr(rle, "eval_dags_batch_rust", raising=False)
    serial = evaluate_portfolio_rollup(
        portfolio_id="test-serial",
        portfolio_name="Serial",
        programmes=deals,
        yelt=yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=500.0,
        lineage=LineageRegistry(persist=False),
        all_programmes=all_map,
    )

    assert batched.expected_loss == pytest.approx(serial.expected_loss, abs=1e-6)
    assert batched.net_premium == pytest.approx(serial.net_premium, abs=1e-6)
    assert batched.portfolio_tvar_250 == pytest.approx(serial.portfolio_tvar_250, abs=1e-6)
    assert len(batched.layer_allocations) == len(serial.layer_allocations)
    for b_row, s_row in zip(batched.layer_allocations, serial.layer_allocations):
        assert b_row.el == pytest.approx(s_row.el, abs=1e-6)
        assert b_row.euler_cotvar_250 == pytest.approx(s_row.euler_cotvar_250, abs=1e-6)


def test_rust_copula_and_reshaper_kernels_preserve_multiset_and_ordering():
    yelt = _sample_yelt(num_trials=400, seed=11)
    master = _sample_yelt(num_trials=800, seed=22)

    # Divisor book map via Rust iman_conover_sources_rust + emit_mapped_years_rust
    book = map_to_book_view(yelt, master, book_trials=800, sim_set_id="sim-rust-b800", rho=1.0)
    assert book.num_trials == 800
    assert float(annual_losses(book).mean()) == pytest.approx(float(annual_losses(yelt).mean()), rel=1e-9)
    assert book.group_losses is not None
    np.testing.assert_allclose(
        book.group_losses["PERSONAL"] + book.group_losses["COMMERCIAL"],
        book.losses,
        rtol=1e-12,
    )

    # Cross-vendor per-peril parallel Rust mapping + parallel sort
    xv = map_cross_vendor_to_master(
        yelt,
        master,
        book_trials=800,
        sim_set_id="sim-rust-xv800",
        default_overlap_rho=0.70,
        same_vendor=False,
    )
    assert xv.num_trials == 800
    assert np.all(xv.trial_ids[:-1] <= xv.trial_ids[1:])
    assert float(xv.losses.sum()) == pytest.approx(float(yelt.losses.sum()) * 2.0, rel=1e-9)
    assert xv.group_losses is not None
    np.testing.assert_allclose(
        xv.group_losses["PERSONAL"] + xv.group_losses["COMMERCIAL"],
        xv.losses,
        rtol=1e-12,
    )

    # Curve reshaper via Rust oep_aep_and_rps_rust + sort_yelt_parallel_rust
    reshaped, resp = reshape_yelt_curve(
        yelt,
        YeltReshapeRequest(
            sim_set_id=yelt.sim_set_id,
            region_peril_key="US-FL-WS",
            severity_factor=1.25,
            frequency_factor=1.3,
            frequency_mode="NEGATIVE_BINOMIAL",
            clustering_dispersion=3.0,
            oep_targets=[OepTargetPoint(return_period=25, target_loss=120.0)],
            seed=2027,
        ),
    )
    assert resp.after_aal > resp.before_aal
    assert np.all(reshaped.trial_ids[:-1] <= reshaped.trial_ids[1:])
    assert len(resp.curve) == 8


def test_scoped_service_api_keys_and_v1_headless_api_and_openapi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    read_secret = "krk_read_test_token_0123456789abcdef"
    compute_secret = "krk_comp_test_token_0123456789abcdef"
    write_secret = "krk_wrte_test_token_0123456789abcdef"
    admin_secret = "krk_admn_test_token_0123456789abcdef"
    expired_secret = "krk_expd_test_token_0123456789abcdef"

    def _sha(s: str) -> str:
        return hashlib.sha256(s.encode("utf-8")).hexdigest()

    keys_file = tmp_path / "api_keys.json"
    keys_file.write_text(
        json.dumps(
            [
                {"id": "svc-reader", "name": "BI Reader", "keySha256": _sha(read_secret), "scopes": ["read"]},
                {
                    "id": "svc-quant",
                    "name": "Databricks Quant",
                    "keySha256": _sha(compute_secret),
                    "scopes": ["read", "compute"],
                },
                {
                    "id": "svc-writer",
                    "name": "Policy Sync",
                    "keySha256": _sha(write_secret),
                    "scopes": ["read", "write"],
                },
                {"id": "svc-admin", "name": "Ops Admin", "keySha256": _sha(admin_secret), "scopes": ["admin"]},
                {
                    "id": "svc-expired",
                    "name": "Old Key",
                    "keySha256": _sha(expired_secret),
                    "scopes": ["admin"],
                    "expiresAt": "2020-01-01T00:00:00Z",
                },
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("KRAKEN_AUTH_MODE", "api_key")
    monkeypatch.setenv(API_KEYS_FILE_ENV, str(keys_file))
    monkeypatch.delenv(API_KEYS_JSON_ENV, raising=False)

    # 1. Secret redaction masks krk_ tokens
    assert read_secret not in scrub_text(f"Presented key {read_secret} to endpoint")

    # 2. Health and deployment-status remain exempt and report api_key posture without leaking secrets
    st = client.get("/api/system/deployment-status")
    assert st.status_code == 200
    st_body = st.json()
    assert st_body["authMode"] == "api_key"
    assert st_body["authConfigured"] is True
    assert st_body["apiKeys"]["configured"] is True
    assert st_body["apiKeys"]["activeCount"] == 5
    assert st_body["headlessApiVersion"] == "v1"
    assert read_secret not in json.dumps(st_body)

    # 3. Missing, invalid, and expired keys are rejected with 401
    assert client.get("/api/v1/meta").status_code == 401
    assert client.get("/api/v1/meta", headers={"Authorization": "Bearer krk_wrong"}).status_code == 401
    assert client.get("/api/v1/meta", headers={"X-API-Key": expired_secret}).status_code == 401

    # 4. Read-only key accesses GET /api/v1/meta & /api/v1/contracts but is blocked from compute POST
    meta_r = client.get("/api/v1/meta", headers={"Authorization": f"Bearer {read_secret}"})
    assert meta_r.status_code == 200, meta_r.text
    meta = meta_r.json()
    assert meta["apiVersion"] == "v1"
    assert "eval_dag_rust" in meta["rustKernels"]
    assert "eval_dags_batch_rust" in meta["rustKernels"]
    assert "map_cross_vendor_perils_rust" in meta["rustKernels"]
    assert "apply_uplifts_and_thin_yelt" in meta["rustKernels"]

    stateless_dag_payload = {
        "simSetId": "sim-synth-cat-v1-100k",
        "views": ["UNADJUSTED"],
        "signedLine": 0.5,
        "writtenLine": 0.5,
        "depositPremium": 10.0,
        "limit": 50.0,
        "graph": {
            "graphId": "g-v1-stateless",
            "name": "Stateless Test Tower",
            "nodes": [
                {"nodeId": "src", "nodeType": "LOSS_SOURCE", "label": "Source", "params": {}},
                {
                    "nodeId": "occ",
                    "nodeType": "OCC_XL",
                    "label": "50m xs 50m",
                    "params": {
                        "occLimit": 50.0,
                        "occAttachment": 50.0,
                        "reinstatements": 1,
                        "ripRate": 1.0,
                        "depositPremium": 10.0,
                        "placedShare": 0.5,
                    },
                },
            ],
            "edges": [{"edgeId": "e1", "source": "src", "target": "occ", "sign": 1, "weight": 1.0}],
        },
    }

    # Read key blocked from compute POST (403)
    blocked_comp = client.post(
        "/api/v1/calculate/dag",
        json=stateless_dag_payload,
        headers={"Authorization": f"Bearer {read_secret}"},
    )
    assert blocked_comp.status_code == 403
    assert "compute" in blocked_comp.json()["detail"]

    # 5. Compute key runs stateless DAG & EP & Portfolio Rollup with zero DB writes, but cannot mutate CMS
    before_count = len(CONTRACT_STORE.list_contracts())
    dag_r = client.post(
        "/api/v1/calculate/dag",
        json=stateless_dag_payload,
        headers={"X-API-Key": compute_secret},
    )
    assert dag_r.status_code == 200, dag_r.text
    dag_body = dag_r.json()
    occ_node = next(n for n in dag_body["views"]["UNADJUSTED"] if n["nodeId"] == "occ")
    assert occ_node["el"] > 0.0
    assert len(CONTRACT_STORE.list_contracts()) == before_count

    # Stateless EP on raw trial losses
    ep_raw_r = client.post(
        "/api/v1/calculate/ep",
        json={"trialLosses": [0.0, 0.0, 10.0, 25.0, 100.0], "returnPeriods": [2, 5]},
        headers={"Authorization": f"Bearer {compute_secret}"},
    )
    assert ep_raw_r.status_code == 200, ep_raw_r.text
    assert ep_raw_r.json()["el"] == pytest.approx(27.0, abs=1e-4)

    # Stateless EP on stored simSetId with splits
    ep_sim_r = client.post(
        "/api/v1/calculate/ep",
        json={"simSetId": "sim-synth-cat-v1-100k", "returnPeriods": [10, 100, 250], "includeSplits": True},
        headers={"Authorization": f"Bearer {compute_secret}"},
    )
    assert ep_sim_r.status_code == 200, ep_sim_r.text
    ep_sim = ep_sim_r.json()
    assert ep_sim["el"] > 0.0
    assert len(ep_sim["oepAepCurve"]) == 3
    assert len(ep_sim["byPeril"]) >= 1

    # Versioned portfolio rollup
    roll_r = client.post(
        "/api/v1/portfolio/rollup",
        json={"portfolioId": "v1-smoke", "view": "UNADJUSTED", "totalCapital": 1000.0},
        headers={"Authorization": f"Bearer {compute_secret}"},
    )
    assert roll_r.status_code == 200, roll_r.text
    assert roll_r.json()["expectedLoss"] > 0.0

    # Compute key blocked from mutating CMS contracts (403 write) and settings (403 admin)
    blocked_write = client.post(
        "/api/contracts",
        json={"cedentName": "Blocked", "programmeName": "Blocked"},
        headers={"Authorization": f"Bearer {compute_secret}"},
    )
    assert blocked_write.status_code == 403
    assert "write" in blocked_write.json()["detail"]

    blocked_delete = client.delete(
        "/api/contracts/prog-farmers-us-27",
        headers={"Authorization": f"Bearer {compute_secret}"},
    )
    assert blocked_delete.status_code == 403
    assert "admin" in blocked_delete.json()["detail"]

    # Unknown v1 contract returns 404 (not 500)
    assert (
        client.get("/api/v1/contracts/does-not-exist", headers={"Authorization": f"Bearer {read_secret}"}).status_code
        == 404
    )

    # Write-scoped key cannot mutate admin-only master catalog or AI provider settings
    assert (
        client.put(
            "/api/cat-models/master-catalog",
            json={},
            headers={"Authorization": f"Bearer {write_secret}"},
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/ai/settings",
            json={},
            headers={"Authorization": f"Bearer {write_secret}"},
        ).status_code
        == 403
    )

    # 6. OpenAPI 3.1 schema includes security requirements, BearerAuth / ApiKeyHeader / SsoProxyUser, and tagged /api/v1/* paths
    oa_r = client.get("/openapi.json", headers={"Authorization": f"Bearer {read_secret}"})
    assert oa_r.status_code == 200
    schema = oa_r.json()
    schemes = schema["components"]["securitySchemes"]
    assert "BearerAuth" in schemes
    assert "ApiKeyHeader" in schemes
    assert "SsoProxyUser" in schemes
    assert any("BearerAuth" in s for s in schema.get("security", []))
    assert "/api/v1/meta" in schema["paths"]
    assert "/api/v1/calculate/dag" in schema["paths"]
    assert "/api/v1/calculate/ep" in schema["paths"]
    assert "/api/v1/portfolio/rollup" in schema["paths"]
    assert schema["paths"]["/api/v1/meta"]["get"]["tags"] == ["v1 · Headless Engine"]
    # Every /api/* operation receives a domain tag
    for path, item in schema["paths"].items():
        if not path.startswith("/api/"):
            continue
        for method_k, op in item.items():
            if method_k in {"get", "post", "put", "patch", "delete"}:
                assert op.get("tags"), f"Missing OpenAPI tag on {method_k.upper()} {path}"

    # 7. Hybrid mode: trusted_proxy still enforces proxy secret for non-key traffic, accepts Bearer API key,
    #    and does not lock out corporate SSO users whose proxy forwards an OIDC Bearer JWT.
    monkeypatch.setenv("KRAKEN_AUTH_MODE", "trusted_proxy")
    monkeypatch.setenv("KRAKEN_AUTH_PROXY_SECRET", "proxy-shared-secret-xyz")
    assert client.get("/api/v1/meta", headers={"X-Auth-Request-User": "spoofed@corp.com"}).status_code == 401
    assert (
        client.get("/api/v1/meta", headers={"Authorization": f"Bearer {read_secret}"}).status_code
        == 200
    )
    assert (
        client.get(
            "/api/v1/meta",
            headers={
                "Authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.oidc-user-jwt.sig",
                "X-Kraken-Proxy-Secret": "proxy-shared-secret-xyz",
                "X-Auth-Request-User": "jane.doe@corp.com",
            },
        ).status_code
        == 200
    )


def test_fused_rust_pipeline_and_batch_parity_across_analytics_optimizer_and_unl(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.engine.deal_analytics import build_deal_analytics
    from app.engine.optimizer import OptimizerRequest, solve_portfolio_optimization
    from app.services.portfolio_snapshot import compute_unl_portfolio_events

    yelt = _sample_yelt(num_trials=200, seed=123)
    deals = [
        _complex_deal("p-all-1", yelt.sim_set_id, ilw_trigger_type="PRO_RATA"),
        _complex_deal("p-all-2", yelt.sim_set_id, ilw_trigger_type="BINARY"),
        _complex_deal("p-all-3", yelt.sim_set_id, ilw_trigger_type="AGGREGATE"),
    ]
    # Add a single-consumer Filter -> Date -> Size -> Uplift -> CascadingTower deal to exercise
    # L1-cache pipeline fusion + dead-output elision end-to-end.
    casc_deal = ProgrammeDeal(
        programme_id="p-all-casc",
        cedent_name="Cascade Cedent",
        programme_name="Fused Cascade Tower",
        treaty_year=2027,
        renewal_period="1/1",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        currency="USD",
        written_line=0.5,
        signed_line=0.5,
        deposit_premium=15.0,
        limit=60.0,
        rol=0.25,
        collateral_required=30.0,
        sim_set_id=yelt.sim_set_id,
        region_perils=["US-FL-WS"],
        perils=[],
        uplift_set=UpliftSet(uplift_set_id="up-casc", name="None", rules=[]),
        graph=GraphSpec(
            graph_id="g-casc",
            name="Cascade Graph",
            nodes=[
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Src", params={}),
                GraphNodeSpec(
                    node_id="flt-rp",
                    node_type=NodeType.REGION_PERIL_FILTER,
                    label="FL Wind",
                    params={"regionPerils": ["US-FL-WS"]},
                ),
                GraphNodeSpec(
                    node_id="flt-dt",
                    node_type=NodeType.DATE_WINDOW_FILTER,
                    label="Season",
                    params={"startDay": 150, "endDay": 330},
                ),
                GraphNodeSpec(
                    node_id="up",
                    node_type=NodeType.UPLIFT,
                    label="Load",
                    params={"factor": 1.1, "additiveLoad": 0.5},
                ),
                GraphNodeSpec(
                    node_id="casc",
                    node_type=NodeType.CASCADING_TOWER,
                    label="Casc Tower",
                    params={
                        "layers": [
                            {
                                "occLimit": 30.0,
                                "occAttachment": 20.0,
                                "reinstatements": 1.0,
                                "ripRate": 1.0,
                                "depositPremium": 9.0,
                                "placedShare": 0.5,
                            },
                            {
                                "occLimit": 30.0,
                                "occAttachment": 50.0,
                                "reinstatements": 1.0,
                                "ripRate": 1.0,
                                "depositPremium": 6.0,
                                "placedShare": 0.5,
                            },
                        ]
                    },
                ),
            ],
            edges=[
                GraphEdgeSpec(edge_id="c1", source="src", target="flt-rp"),
                GraphEdgeSpec(edge_id="c2", source="flt-rp", target="flt-dt"),
                GraphEdgeSpec(edge_id="c3", source="flt-dt", target="up"),
                GraphEdgeSpec(edge_id="c4", source="up", target="casc"),
            ],
        ),
    )
    deals.append(casc_deal)
    all_map = {d.programme_id: d for d in deals}

    # 1. Verify fused CascadingTower dead-output elision matches compute_metrics=True reference
    _, ref_casc = evaluate_programme_dag(
        casc_deal,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.UNADJUSTED],
        compute_metrics=True,
        need_occurrence=True,
    )
    _, fast_casc = evaluate_programme_dag(
        casc_deal,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.UNADJUSTED],
        compute_metrics=False,
        need_events=False,
        need_rollup_events=False,
        need_occurrence=True,
    )
    np.testing.assert_allclose(
        fast_casc["annual"]["UNADJUSTED"]["casc"],
        ref_casc["annual"]["UNADJUSTED"]["casc"],
        rtol=1e-11,
        atol=1e-11,
    )
    np.testing.assert_allclose(
        fast_casc["rip"]["UNADJUSTED"]["casc"],
        ref_casc["rip"]["UNADJUSTED"]["casc"],
        rtol=1e-11,
        atol=1e-11,
    )
    np.testing.assert_allclose(
        fast_casc["occurrence"]["UNADJUSTED"]["casc"],
        ref_casc["occurrence"]["UNADJUSTED"]["casc"],
        rtol=1e-11,
        atol=1e-11,
    )

    # 2. Deal Analytics: Rayon batched vs serial fallback
    da_batched = build_deal_analytics(
        subject=deals[0],
        book=deals,
        yelt=yelt,
        industry_yelt=None,
        all_programmes=all_map,
        portfolio_unl_resolver=None,
    )

    # 3. Optimizer: Rayon batched + dead-output elision vs serial fallback
    opt_req = OptimizerRequest(
        mode="CURRENT",
        objective="MAX_EXPECTED_PROFIT",
        view=ViewOfRisk.ADJUSTED,
        total_capital=500.0,
        max_tvar_250_m=450.0,
        granularity="LAYER",
    )
    opt_batched = solve_portfolio_optimization(
        req=opt_req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=yelt,
        lineage=LineageRegistry(persist=False),
        all_programmes=all_map,
    )

    # 4. UNL Portfolio Events: Rayon batched vs serial fallback
    unl_batched, sig_batched = compute_unl_portfolio_events(
        deals, yelt, ViewOfRisk.ADJUSTED, all_deals=all_map
    )

    # Force serial fallback by hiding eval_dags_batch_rust
    monkeypatch.delattr(rle, "eval_dags_batch_rust", raising=False)

    da_serial = build_deal_analytics(
        subject=deals[0],
        book=deals,
        yelt=yelt,
        industry_yelt=None,
        all_programmes=all_map,
        portfolio_unl_resolver=None,
    )
    opt_serial = solve_portfolio_optimization(
        req=opt_req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=yelt,
        lineage=LineageRegistry(persist=False),
        all_programmes=all_map,
    )
    unl_serial, sig_serial = compute_unl_portfolio_events(
        deals, yelt, ViewOfRisk.ADJUSTED, all_deals=all_map
    )

    for vk in ("UNADJUSTED", "ADJUSTED"):
        assert da_batched.views[vk].current.gross_line.with_book.expected_loss == pytest.approx(
            da_serial.views[vk].current.gross_line.with_book.expected_loss, abs=1e-6
        )
        assert da_batched.views[vk].current.gross_line.delta_profit == pytest.approx(
            da_serial.views[vk].current.gross_line.delta_profit, abs=1e-6
        )

    assert opt_batched.after_expected_profit_m == pytest.approx(opt_serial.after_expected_profit_m, abs=1e-6)
    assert opt_batched.after_tvar_250_m == pytest.approx(opt_serial.after_tvar_250_m, abs=1e-6)
    assert opt_batched.before_expected_profit_m == pytest.approx(opt_serial.before_expected_profit_m, abs=1e-6)

    np.testing.assert_allclose(unl_batched, unl_serial, rtol=1e-11, atol=1e-11)
    assert sig_batched == sig_serial
