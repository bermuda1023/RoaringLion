"""Regression tests for the 6 actuarial / math audit fixes.

1. Per-event aggregation: multi-row events sharing (trial_id, event_id) aggregate
   before occurrence limits, attachments, franchises, event caps, loss-size filters,
   event-order filters, cascading towers, ILW options, and OEP.
2. RMS ELT secondary uncertainty: TotalSD = StdDevI + StdDevC (linear sum, not RSS)
   in both the Rust Rayon kernel and the Python fallback.
3. Book view mapping: multi-region events sharing (trial_id, event_id) stay in the
   same book year across map_cross_vendor_to_master, and non-100k tables are never
   forced into 100% comonotonicity when target=None, same_vendor=True, or across
   different hemispheres.
4. Reshaper & calibrator RP-key resolution: honour yelt.region_peril_keys (not
   hardcoded house RP_TO_ID) and preserve region_peril_keys / peril_vendor_map.
5. Currency conversion: automatic FX conversion when programme.currency != yelt.currency
   (recorded on lineage manifest) plus explicit FX_CONVERSION DAG node (without
   double conversion), while mixed-currency portfolio rollups still reject with 422.
6. Brokerage & profit unity: prog-farmers-us-27 expected profit agrees across Studio
   Pricing Output, Dossier, Deal Analytics, Portfolio Rollup, Optimizer, and Excel
   tear-sheet (deducting 10% contract brokerage everywhere).
"""

from __future__ import annotations

import io

import numpy as np
import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.engine import elt_simulator
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_programme_dag
from app.engine.trial_map import map_cross_vendor_to_master, map_to_book_view
from app.engine.yelt_reshaper import (
    OepTargetPoint,
    YeltReshapeRequest,
    calibrate_uplift_curve,
    reshape_yelt_curve,
)
from app.main import app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.models.phase1 import EltRowInput
from app.services.lineage import LineageRegistry

client = TestClient(app)


def _spearman(x: np.ndarray, y: np.ndarray) -> float:
    rx = np.argsort(np.argsort(x, kind="stable"), kind="stable").astype(np.float64)
    ry = np.argsort(np.argsort(y, kind="stable"), kind="stable").astype(np.float64)
    rx -= rx.mean()
    ry -= ry.mean()
    denom = float(np.sqrt(np.sum(rx * rx) * np.sum(ry * ry)))
    return float(np.sum(rx * ry) / denom) if denom > 0 else 0.0


def _make_deal(
    *,
    programme_id: str,
    nodes: list[GraphNodeSpec],
    edges: list[GraphEdgeSpec],
    currency: str = "USD",
    brokerage_pct: float = 0.0,
    sim_set_id: str = "sim-audit",
) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=programme_id,
        cedent_name="Audit Mutual",
        programme_name=programme_id,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.BOUND,
        sim_set_id=sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u-empty", name="Empty", rules=[]),
        graph=GraphSpec(graph_id=f"g-{programme_id}", name=programme_id, nodes=nodes, edges=edges),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=10.0,
        limit=100.0,
        rol=0.10,
        brokerage_pct=brokerage_pct,
        collateral_required=0.0,
        currency=currency,
        region_perils=["US-FL-WS", "US-SE-WS"],
        perils=[],
    )


# ─────────────────────────────────────────────────────────────────────────────
# Fix 1 — Per-event aggregation across multi-region rows
# ─────────────────────────────────────────────────────────────────────────────


def test_fix1_per_event_aggregation_across_multi_region_rows():
    # Single hurricane (trial=1, event_id=777) split across two regions: 60 + 60 = 120.
    # Through 50 xs 100 OccXL -> must pay 20 (10 + 10 across the two rows), NOT 0.
    yelt = YeltTable(
        sim_set_id="sim-multi-row",
        name="Multi-Region Event",
        event_catalog_id="AUDIT_CAT",
        num_trials=4,
        currency="USD",
        trial_ids=np.array([1, 1, 2], dtype=np.uint32),
        event_ids=np.array([777, 777, 888], dtype=np.uint64),
        day_of_year=np.array([220, 220, 250], dtype=np.uint16),
        rp_ids=np.array([0, 1, 0], dtype=np.int32),
        losses=np.array([60.0, 60.0, 80.0], dtype=np.float64),
        content_hash="multi-row-hash",
        region_peril_keys=["US-FL-WS", "US-SE-WS"],
    )

    nodes = [
        GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={}),
        GraphNodeSpec(
            node_id="occ",
            node_type=NodeType.OCC_XL,
            label="50 xs 100",
            params={"occLimit": 50.0, "occAttachment": 100.0, "reinstatements": 1, "placedShare": 1.0, "depositPremium": 5.0},
        ),
        GraphNodeSpec(
            node_id="qs",
            node_type=NodeType.QUOTA_SHARE,
            label="50% QS cap 40",
            params={"cessionShare": 0.5, "eventCap": 40.0, "placedShare": 1.0, "depositPremium": 5.0},
        ),
        GraphNodeSpec(
            node_id="lsf",
            node_type=NodeType.LOSS_SIZE_FILTER,
            label="Min 100",
            params={"minLoss": 100.0},
        ),
        GraphNodeSpec(
            node_id="eof",
            node_type=NodeType.EVENT_ORDER_FILTER,
            label="2nd Event",
            params={"minOrder": 2, "minLossThreshold": 0.0},
        ),
        GraphNodeSpec(
            node_id="cas",
            node_type=NodeType.CASCADING_TOWER,
            label="Tower",
            params={
                "layers": [
                    {"occLimit": 50.0, "occAttachment": 100.0, "reinstatements": 1, "placedShare": 1.0, "depositPremium": 5.0},
                ]
            },
        ),
    ]
    edges = [
        GraphEdgeSpec(edge_id="e1", source="src", target="occ"),
        GraphEdgeSpec(edge_id="e2", source="src", target="qs"),
        GraphEdgeSpec(edge_id="e3", source="src", target="lsf"),
        GraphEdgeSpec(edge_id="e4", source="src", target="eof"),
        GraphEdgeSpec(edge_id="e5", source="src", target="cas"),
    ]
    deal = _make_deal(programme_id="P-FIX1", nodes=nodes, edges=edges, sim_set_id=yelt.sim_set_id)

    for compute_metrics in (False, True):
        resp, vecs = evaluate_programme_dag(
            deal,
            yelt,
            LineageRegistry(persist=False),
            views=[ViewOfRisk.UNADJUSTED],
            compute_metrics=compute_metrics,
            need_events=True,
            need_occurrence=True,
        )
        ann = vecs["annual"]["UNADJUSTED"]
        ev = vecs["events"]["UNADJUSTED"]
        occ_max = vecs["occurrence"]["UNADJUSTED"]

        # OccXL 50 xs 100: event 777 = 120 -> cedes 20 (10 + 10); event 888 = 80 -> 0
        assert float(ann["occ"][0]) == pytest.approx(20.0)
        assert float(ann["occ"][1]) == pytest.approx(0.0)
        assert np.allclose(ev["occ"], np.array([10.0, 10.0, 0.0]))
        assert float(occ_max["occ"][0]) == pytest.approx(20.0)

        # QuotaShare 50% with eventCap=40: event 777 = 120 -> min(60, 40) = 40 (NOT 30+30=60!)
        assert float(ann["qs"][0]) == pytest.approx(40.0)
        assert float(ann["qs"][1]) == pytest.approx(40.0)  # event 888 = 80 -> min(40, 40) = 40
        assert np.allclose(ev["qs"], np.array([20.0, 20.0, 40.0]))

        # LossSizeFilter minLoss=100: event 777 total=120 passes (both rows kept); event 888=80 dropped
        assert float(ann["lsf"][0]) == pytest.approx(120.0)
        assert float(ann["lsf"][1]) == pytest.approx(0.0)
        assert np.allclose(ev["lsf"], np.array([60.0, 60.0, 0.0]))

        # EventOrderFilter 2nd event: trial 1 has only ONE distinct event (777), NOT two!
        assert float(ann["eof"][0]) == pytest.approx(0.0)
        assert float(ann["eof"][1]) == pytest.approx(0.0)

        # CascadingTower 50 xs 100: also pays 20 on event 777
        assert float(ann["cas"][0]) == pytest.approx(20.0)
        assert float(ann["cas"][1]) == pytest.approx(0.0)

        # Source OEP in trial 1 must reflect combined event 120 (not 60)
        assert float(occ_max["src"][0]) == pytest.approx(120.0)
        if compute_metrics:
            occ_metric = next(m for m in resp.views["UNADJUSTED"] if m.node_id == "occ")
            assert occ_metric.el == pytest.approx(5.0)  # 20 / 4 trials


# ─────────────────────────────────────────────────────────────────────────────
# Fix 2 — RMS ELT linear-sum TotalSD = StdDevI + StdDevC
# ─────────────────────────────────────────────────────────────────────────────


def test_fix2_rms_elt_linear_sum_stddev_rust_and_python_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(elt_simulator, "get_data_dir", lambda: tmp_path)
    # Single deterministic-rate event: mean=50, sd_indep=6, sd_corr=6, max_loss=500.
    # RMS linear sum: TotalSD = 6 + 6 = 12.0 (RSS would wrongly be sqrt(72) ~= 8.485).
    row = EltRowInput(
        event_id=9001,
        annual_rate=1.0,
        mean_loss=50.0,
        sd_indep=6.0,
        sd_corr=6.0,
        max_loss=500.0,
        region_peril_key="US-FL-WS",
        day_of_year=240,
    )

    rust_yelt, _ = elt_simulator.simulate_elt_to_yelt(
        sim_set_id="sim-elt-rust",
        name="ELT Rust SD",
        event_catalog_id="AUDIT_ELT_SD_RUST",
        rows=[row],
        num_trials=25_000,
        seed=123,
    )
    rust_mean = float(np.mean(rust_yelt.losses))
    rust_sd = float(np.std(rust_yelt.losses))
    assert abs(rust_mean - 50.0) < 0.5, f"Expected mean ~50, got {rust_mean}"
    assert 11.2 <= rust_sd <= 12.8, f"Expected RMS linear-sum SD ~12.0 (not RSS 8.485), got {rust_sd}"

    monkeypatch.setattr(elt_simulator, "rle", None)
    py_yelt, _ = elt_simulator.simulate_elt_to_yelt(
        sim_set_id="sim-elt-py",
        name="ELT Py SD",
        event_catalog_id="AUDIT_ELT_SD_PY",
        rows=[row],
        num_trials=25_000,
        seed=123,
    )
    py_mean = float(np.mean(py_yelt.losses))
    py_sd = float(np.std(py_yelt.losses))
    assert abs(py_mean - 50.0) < 0.5, f"Expected fallback mean ~50, got {py_mean}"
    assert 11.2 <= py_sd <= 12.8, f"Expected fallback RMS linear-sum SD ~12.0 (not RSS 8.485), got {py_sd}"


# ─────────────────────────────────────────────────────────────────────────────
# Fix 3 — Book view preserves multi-region events & avoids spurious correlation
# ─────────────────────────────────────────────────────────────────────────────


def test_fix3_book_view_preserves_multi_region_events_and_no_spurious_correlation():
    rng = np.random.default_rng(77)
    n_short = 1000
    n_book = 4000

    # 3a. Multi-region event: every trial t has event_id = 50000 + t hitting BOTH US-FL-WS and US-SE-WS.
    fl_losses = rng.lognormal(mean=2.0, sigma=0.7, size=n_short)
    se_losses = rng.lognormal(mean=1.8, sigma=0.7, size=n_short)
    trials = np.repeat(np.arange(1, n_short + 1, dtype=np.uint32), 2)
    eids = np.repeat(np.arange(50_001, 50_001 + n_short, dtype=np.uint64), 2)
    days = np.full(2 * n_short, 235, dtype=np.uint16)
    rps = np.tile(np.array([0, 1], dtype=np.int32), n_short)
    losses = np.empty(2 * n_short, dtype=np.float64)
    losses[0::2] = fl_losses
    losses[1::2] = se_losses
    multi_native = YeltTable(
        sim_set_id="sim-multi-reg",
        name="Multi-Region Native",
        event_catalog_id="AIR_SHORT",
        num_trials=n_short,
        currency="USD",
        trial_ids=trials,
        event_ids=eids,
        day_of_year=days,
        rp_ids=rps,
        losses=losses,
        content_hash="multi-reg",
        region_peril_keys=["US-FL-WS", "US-SE-WS"],
    )

    # Master has independent US-FL-WS and US-SE-WS series over 4000 trials.
    m_fl = rng.lognormal(mean=2.0, sigma=0.7, size=n_book)
    m_se = rng.lognormal(mean=1.5, sigma=0.7, size=n_book)
    m_trials = np.repeat(np.arange(1, n_book + 1, dtype=np.uint32), 2)
    m_eids = np.arange(1, 2 * n_book + 1, dtype=np.uint64)
    m_days = np.full(2 * n_book, 230, dtype=np.uint16)
    m_rps = np.tile(np.array([0, 1], dtype=np.int32), n_book)
    m_losses = np.empty(2 * n_book, dtype=np.float64)
    m_losses[0::2] = m_fl
    m_losses[1::2] = m_se
    master = YeltTable(
        sim_set_id="sim-master",
        name="Master",
        event_catalog_id="RMS_MASTER",
        num_trials=n_book,
        currency="USD",
        trial_ids=m_trials,
        event_ids=m_eids,
        day_of_year=m_days,
        rp_ids=m_rps,
        losses=m_losses,
        content_hash="master",
        region_peril_keys=["US-FL-WS", "US-SE-WS"],
    )

    mapped = map_cross_vendor_to_master(
        multi_native,
        master,
        book_trials=n_book,
        sim_set_id="sim-multi-reg-b",
        default_overlap_rho=0.70,
        same_vendor=False,
    )
    # Every mapped book trial must contain BOTH rp_id=0 and rp_id=1 for the exact same event_id!
    # Check by verifying per-book-year counts: each year has exactly 2 rows with identical event_id.
    assert len(mapped.losses) == 2 * n_book
    by_trial: dict[int, list[tuple[int, int]]] = {}
    for t_id, e_id, rp_id in zip(mapped.trial_ids.tolist(), mapped.event_ids.tolist(), mapped.rp_ids.tolist()):
        by_trial.setdefault(t_id, []).append((e_id, rp_id))
    assert len(by_trial) == n_book
    for t_id, pairs in by_trial.items():
        assert len(pairs) == 2, f"Trial {t_id} split multi-region event into {len(pairs)} rows"
        assert pairs[0][0] == pairs[1][0], f"Trial {t_id} mismatched event_ids {pairs}"
        assert {pairs[0][1], pairs[1][1]} == {0, 1}

    # 3b. map_to_book_view(..., target=None) must NOT force unrelated deals to move together
    def _short_single(sid: str, seed: int) -> YeltTable:
        r = np.random.default_rng(seed)
        return YeltTable(
            sim_set_id=sid,
            name=sid,
            event_catalog_id=f"CAT_{sid}",
            num_trials=n_short,
            currency="USD",
            trial_ids=np.arange(1, n_short + 1, dtype=np.uint32),
            event_ids=np.arange(1, n_short + 1, dtype=np.uint64),
            day_of_year=np.full(n_short, 200, dtype=np.uint16),
            rp_ids=np.zeros(n_short, dtype=np.int32),
            losses=r.lognormal(mean=1.5, sigma=0.8, size=n_short),
            content_hash=sid,
            region_peril_keys=["US-FL-WS"],
        )

    deal_a = map_to_book_view(_short_single("deal-a", 11), target=None, book_trials=n_book)
    deal_b = map_to_book_view(_short_single("deal-b", 22), target=None, book_trials=n_book)
    ann_a = np.bincount(deal_a.trial_ids.astype(np.int64) - 1, weights=deal_a.losses, minlength=n_book)
    ann_b = np.bincount(deal_b.trial_ids.astype(np.int64) - 1, weights=deal_b.losses, minlength=n_book)
    assert abs(_spearman(ann_a, ann_b)) < 0.08

    # 3c. Cross-hemisphere short tables (AU-QLD-WS vs US-FL-WS master) must stay independent,
    #     and same_vendor=True on short tables must NOT force rho=1.0 comonotonicity!
    au_short = YeltTable(
        sim_set_id="au-ws-short",
        name="AU WS",
        event_catalog_id="RMS_AU",
        num_trials=n_short,
        currency="USD",
        trial_ids=np.arange(1, n_short + 1, dtype=np.uint32),
        event_ids=np.arange(1, n_short + 1, dtype=np.uint64),
        day_of_year=np.full(n_short, 30, dtype=np.uint16),
        rp_ids=np.zeros(n_short, dtype=np.int32),
        losses=rng.lognormal(mean=1.4, sigma=0.8, size=n_short),
        content_hash="au-short",
        region_peril_keys=["AU-QLD-WS"],
    )
    au_mapped = map_cross_vendor_to_master(
        au_short,
        master,
        book_trials=n_book,
        sim_set_id="au-ws-b",
        default_overlap_rho=0.70,
        same_vendor=True,
    )
    au_ann = np.bincount(au_mapped.trial_ids.astype(np.int64) - 1, weights=au_mapped.losses, minlength=n_book)
    assert abs(_spearman(au_ann, m_fl)) < 0.08, "Cross-hemisphere AU-QLD-WS must not correlate with US-FL-WS"

    fl_short = _short_single("fl-short-rms", 33)
    fl_mapped = map_cross_vendor_to_master(
        fl_short,
        master,
        book_trials=n_book,
        sim_set_id="fl-short-rms-b",
        default_overlap_rho=0.70,
        same_vendor=True,
    )
    fl_ann = np.bincount(fl_mapped.trial_ids.astype(np.int64) - 1, weights=fl_mapped.losses, minlength=n_book)
    corr_fl = _spearman(fl_ann, m_fl)
    assert 0.58 <= corr_fl <= 0.80, f"Same-vendor short table should track overlap rho (~0.70), not 1.0; got {corr_fl}"


# ─────────────────────────────────────────────────────────────────────────────
# Fix 4 — Reshaper & calibrator resolve against yelt.region_peril_keys
# ─────────────────────────────────────────────────────────────────────────────


def test_fix4_reshaper_and_calibrator_respect_uploaded_region_peril_keys():
    # Reversed ordering compared to house REGION_PERILS:
    # rp_id=0 is US-SE-WS, rp_id=1 is US-FL-WS!
    yelt = YeltTable(
        sim_set_id="sim-uploaded-rev",
        name="Uploaded Reversed RP Keys",
        event_catalog_id="UPLOAD_REV",
        num_trials=200,
        currency="USD",
        trial_ids=np.repeat(np.arange(1, 201, dtype=np.uint32), 2),
        event_ids=np.arange(1, 401, dtype=np.uint64),
        day_of_year=np.full(400, 220, dtype=np.uint16),
        rp_ids=np.tile(np.array([0, 1], dtype=np.int32), 200),
        losses=np.tile(np.array([10.0, 20.0], dtype=np.float64), 200),
        content_hash="rev-hash",
        region_peril_keys=["US-SE-WS", "US-FL-WS"],
        peril_vendor_map={"WS": "AIR"},
    )

    req = YeltReshapeRequest(
        sim_set_id=yelt.sim_set_id,
        region_peril_key="US-FL-WS",
        severity_factor=1.5,
        frequency_factor=1.0,
    )
    reshaped, _resp = reshape_yelt_curve(yelt, req)

    # rp_id=0 (US-SE-WS) MUST remain untouched at 10.0; rp_id=1 (US-FL-WS) MUST scale to 30.0!
    se_vals = reshaped.losses[reshaped.rp_ids == 0]
    fl_vals = reshaped.losses[reshaped.rp_ids == 1]
    assert np.allclose(se_vals, 10.0), "US-SE-WS rows were wrongly scaled instead of US-FL-WS!"
    assert np.allclose(fl_vals, 30.0), "US-FL-WS rows were not scaled by 1.5x!"
    assert reshaped.region_peril_keys == ["US-SE-WS", "US-FL-WS"]
    assert reshaped.peril_vendor_map == {"WS": "AIR"}

    # Calibrator must also resolve US-FL-WS against uploaded region_peril_keys
    fit = calibrate_uplift_curve(
        yelt,
        peril="WS",
        target_rp_curve=[OepTargetPoint(return_period=10.0, target_loss=30.0)],
        blend_weight_pct=100.0,
        region_peril_keys=["US-FL-WS"],
    )
    assert fit.matched_region_perils == ["US-FL-WS"]
    assert fit.proposed_adjusted_aal > fit.unadjusted_aal


# ─────────────────────────────────────────────────────────────────────────────
# Fix 5 — Currency conversion (auto FX + explicit FX_CONVERSION node)
# ─────────────────────────────────────────────────────────────────────────────


def test_fix5_currency_conversion_auto_and_explicit_fx_node():
    # USD loss table: single event of $109M in trial 1 (of 4).
    # FX-2027-PLAN EUR->USD = 1.09, so USD->EUR = 1 / 1.09 -> $109M USD == 100.0M EUR.
    # EUR OccXL 50 xs 80 EUR must pay 20.0 EUR (NOT 29.0 EUR from relabelled USD!).
    usd_yelt = YeltTable(
        sim_set_id="sim-usd-fx",
        name="USD Loss Table",
        event_catalog_id="FX_CAT",
        num_trials=4,
        currency="USD",
        trial_ids=np.array([1], dtype=np.uint32),
        event_ids=np.array([101], dtype=np.uint64),
        day_of_year=np.array([220], dtype=np.uint16),
        rp_ids=np.array([0], dtype=np.int32),
        losses=np.array([109.0], dtype=np.float64),
        content_hash="fx-usd-hash",
        region_peril_keys=["US-FL-WS"],
    )

    auto_deal = _make_deal(
        programme_id="P-EUR-AUTO",
        currency="EUR",
        sim_set_id=usd_yelt.sim_set_id,
        nodes=[
            GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="USD Source", params={}),
            GraphNodeSpec(
                node_id="xl",
                node_type=NodeType.OCC_XL,
                label="50 xs 80 EUR",
                params={"occLimit": 50.0, "occAttachment": 80.0, "reinstatements": 1, "placedShare": 1.0, "depositPremium": 5.0},
            ),
        ],
        edges=[GraphEdgeSpec(edge_id="e1", source="src", target="xl")],
    )

    for compute_metrics in (False, True):
        resp, vecs = evaluate_programme_dag(
            auto_deal,
            usd_yelt,
            LineageRegistry(persist=False),
            views=[ViewOfRisk.UNADJUSTED],
            compute_metrics=compute_metrics,
        )
        assert float(vecs["annual"]["UNADJUSTED"]["xl"][0]) == pytest.approx(20.0, rel=1e-6)
        assert "fx_conversion" in resp.manifest.input_hashes
        assert any(step.entity_type == "FX_CONVERSION" for step in resp.manifest.breadcrumb)

    # Explicit FX_CONVERSION node with custom fxRate=0.5: 109 * 0.5 = 54.5; 50 xs 40 pays 14.5 (no double FX!)
    explicit_deal = _make_deal(
        programme_id="P-EUR-EXPLICIT",
        currency="EUR",
        sim_set_id=usd_yelt.sim_set_id,
        nodes=[
            GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="USD Source", params={}),
            GraphNodeSpec(
                node_id="fx",
                node_type=NodeType.FX_CONVERSION,
                label="Custom FX 0.5",
                params={"fxRate": 0.5},
            ),
            GraphNodeSpec(
                node_id="xl",
                node_type=NodeType.OCC_XL,
                label="50 xs 40 EUR",
                params={"occLimit": 50.0, "occAttachment": 40.0, "reinstatements": 1, "placedShare": 1.0, "depositPremium": 5.0},
            ),
        ],
        edges=[
            GraphEdgeSpec(edge_id="e1", source="src", target="fx"),
            GraphEdgeSpec(edge_id="e2", source="fx", target="xl"),
        ],
    )
    for compute_metrics in (False, True):
        _, vecs_exp = evaluate_programme_dag(
            explicit_deal,
            usd_yelt,
            LineageRegistry(persist=False),
            views=[ViewOfRisk.UNADJUSTED],
            compute_metrics=compute_metrics,
        )
        assert float(vecs_exp["annual"]["UNADJUSTED"]["xl"][0]) == pytest.approx(14.5, rel=1e-6)

    # Unknown currency pair must fail closed (never silently pass through 1.0)
    bad_deal = _make_deal(
        programme_id="P-ZZZ",
        currency="ZZZ",
        sim_set_id=usd_yelt.sim_set_id,
        nodes=[
            GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="USD Source", params={}),
        ],
        edges=[],
    )
    with pytest.raises(ValueError, match="missing from FX profile"):
        evaluate_programme_dag(bad_deal, usd_yelt, LineageRegistry(persist=False), views=[ViewOfRisk.UNADJUSTED])


# ─────────────────────────────────────────────────────────────────────────────
# Fix 6 — Unified brokerage & profit across all screens on prog-farmers-us-27
# ─────────────────────────────────────────────────────────────────────────────


def test_fix6_farmers_profit_and_brokerage_agree_across_all_screens():
    from app.services.deal_analytics_cache import clear_deal_analytics_cache

    clear_deal_analytics_cache()
    pid = "prog-farmers-us-27"

    dossier = client.get(f"/api/contracts/{pid}/dossier")
    assert dossier.status_code == 200, dossier.text
    dossier_body = dossier.json()
    dossier_profit = float(dossier_body["pricingLink"]["programmeExpectedProfit"])

    da = client.get(f"/api/programmes/{pid}/deal-analytics")
    assert da.status_code == 200, da.text
    da_adj = da.json()["views"]["ADJUSTED"]
    da_line = da_adj["programmeLine"]
    da_profit = float(da_line["expectedProfit"])
    da_brok = float(da_line["brokerage"])
    da_prem = float(da_line["premium"])
    # Farmers has 10% contract brokerage across its layers (~$1.93m on $19.3m premium)
    assert da_brok == pytest.approx(da_prem * 0.10, abs=1e-3)
    assert da_brok > 1.0

    slice_res = client.post(
        "/api/portfolio/rollup/slice",
        json={"portfolioName": "Farmers Single Slice", "programmeIds": [pid], "view": "ADJUSTED", "totalCapital": 100.0},
    )
    assert slice_res.status_code == 200, slice_res.text
    slice_body = slice_res.json()
    slice_profit = float(slice_body["expectedProfit"])
    slice_brok = float(slice_body["brokerage"])

    opt_res = client.get("/api/optimizer/layers", params={"includedStatuses": ["BOUND"]})
    assert opt_res.status_code == 200, opt_res.text
    opt_rows = [r for r in opt_res.json() if r.get("programmeId") == pid]
    assert len(opt_rows) >= 1
    opt_profit = sum(float(r["expectedProfit1xM"]) * float(r["currentShare"]) for r in opt_rows)

    # All four screens must agree on expected profit (~15.6m, NOT 17.6m!)
    assert da_profit == pytest.approx(dossier_profit, abs=0.02)
    assert slice_profit == pytest.approx(dossier_profit, abs=0.02)
    assert opt_profit == pytest.approx(dossier_profit, abs=0.02)
    assert slice_brok == pytest.approx(da_brok, abs=0.01)

    # Excel tear-sheet must include Brok %, Our Brok, and Less: Brokerage live formulas
    xls_res = client.get(f"/api/exports/programme-tearsheet/{pid}/excel")
    assert xls_res.status_code == 200, xls_res.text
    wb = openpyxl.load_workbook(io.BytesIO(xls_res.content), data_only=False)
    ws_layers = wb["Layer Structure"]
    layer_headers = [v for row in ws_layers.iter_rows(max_row=8, values_only=True) for v in row if isinstance(v, str)]
    assert "Brok %" in layer_headers
    assert "Our Brok" in layer_headers
    layer_formulas = [
        v for row in ws_layers.iter_rows(values_only=True) for v in row if isinstance(v, str) and v.startswith("=")
    ]
    assert any("J6*K6" in f for f in layer_formulas)  # Our Brok = Our Prem * Brok %
    assert any("J6-L6+Q6-O6" in f for f in layer_formulas)  # Expected Profit deducts Our Brok (L)

    ws_exec = wb["Executive Summary"]
    exec_labels = [v for row in ws_exec.iter_rows(values_only=True) for v in row if isinstance(v, str)]
    assert "Less: Brokerage" in exec_labels
    exec_formulas = [
        v for row in ws_exec.iter_rows(values_only=True) for v in row if isinstance(v, str) and v.startswith("=")
    ]
    assert any("+" in f and "-" in f and f.startswith("=B") for f in exec_formulas)
