"""Scoped Pareto calibration: structure keys, layer expected loss, and provenance."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.sim_generator import RP_TO_ID, YeltTable
from app.engine.slice_runner import apply_deal_view
from app.engine.uplift_frequency import frequency_keep_mask
from app.engine.yelt_reshaper import (
    LayerElTarget,
    OepTargetPoint,
    _occurrence_layer_el,
    calibrate_uplift_curve,
    resolve_calibration_keys,
    uplift_rules_for_calibration,
)
from app.main import app
from app.models.domain import CurvePoint, GraphEdgeSpec, GraphNodeSpec, GraphSpec, UpliftRule, UpliftSet
from app.models.enums import NodeType, ViewOfRisk

client = TestClient(app)


def _yelt(num_trials: int, rows: list[tuple[int, int, str, float]]) -> YeltTable:
    trial_ids = np.array([row[0] for row in rows], dtype=np.uint32)
    event_ids = np.array([row[1] for row in rows], dtype=np.uint64)
    rp_ids = np.array([RP_TO_ID[row[2]] for row in rows], dtype=np.int32)
    losses = np.array([row[3] for row in rows], dtype=np.float64)
    order = np.lexsort((event_ids, trial_ids))
    day = np.ones(len(rows), dtype=np.uint16)
    return YeltTable(
        sim_set_id="sim-cal",
        name="Calibration",
        event_catalog_id="TEST_CAT",
        num_trials=num_trials,
        currency="USD",
        trial_ids=np.ascontiguousarray(trial_ids[order], dtype=np.uint32),
        event_ids=np.ascontiguousarray(event_ids[order], dtype=np.uint64),
        day_of_year=np.ascontiguousarray(day[order], dtype=np.uint16),
        rp_ids=np.ascontiguousarray(rp_ids[order], dtype=np.int32),
        losses=np.ascontiguousarray(losses[order], dtype=np.float64),
        content_hash="cal",
    )


def _filtered_graph(keys: list[str] | None) -> GraphSpec:
    params: dict = {"regionPerils": keys} if keys is not None else {}
    return GraphSpec(
        graph_id="g",
        name="g",
        nodes=[
            GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="source", params={}),
            GraphNodeSpec(node_id="flt", node_type=NodeType.REGION_PERIL_FILTER, label="filter", params=params),
            GraphNodeSpec(
                node_id="lyr",
                node_type=NodeType.OCC_XL,
                label="layer",
                params={"occAttachment": 35, "occLimit": 20, "reinstatements": 1},
            ),
        ],
        edges=[
            GraphEdgeSpec(edge_id="e1", source="src", target="flt"),
            GraphEdgeSpec(edge_id="e2", source="flt", target="lyr"),
        ],
    )


def test_structure_filter_keeps_in_scope_keys_and_leaves_the_rest():
    source = {"US-TX-WS", "US-SE-WS", "US-FL-WS", "US-TX-EQ"}
    graph = _filtered_graph(["US-TX-WS", "US-SE-WS"])
    assert resolve_calibration_keys(graph, "WS", None, source) == ["US-SE-WS", "US-TX-WS"]
    assert resolve_calibration_keys(graph, "WS", ["US-TX-WS"], source) == ["US-TX-WS"]
    # No explicit filter: the peril's keys on the loss source, including Florida.
    assert resolve_calibration_keys(_filtered_graph(None), "WS", None, source) == [
        "US-FL-WS",
        "US-SE-WS",
        "US-TX-WS",
    ]
    assert resolve_calibration_keys(graph, "WS", [], source) == []


def test_oep_calibration_uses_only_the_scoped_keys():
    rows = [(i, 1000 + i, "US-TX-WS", 100.0) for i in range(1, 101)]
    rows += [(i, 2000 + i, "US-FL-WS", 400.0) for i in range(101, 201)]
    fit = calibrate_uplift_curve(
        _yelt(200, rows),
        "WS",
        [OepTargetPoint(return_period=2, target_loss=200)],
        100,
        region_peril_keys=["US-TX-WS"],
    )
    assert fit.matched_region_perils == ["US-TX-WS"]
    assert fit.calibration_mode == "OEP"
    assert fit.frequency_factor is None
    assert fit.curve_points
    assert fit.curve_points[0].loss_threshold == pytest.approx(100)
    assert fit.curve_points[0].factor == pytest.approx(2)


def test_layer_el_calibration_matches_the_layer_and_can_scale_frequency():
    rows = [(i, 5000 + i, "US-TX-WS", 80.0) for i in range(1, 1001)]
    yelt = _yelt(1000, rows)
    severity = calibrate_uplift_curve(
        yelt,
        "WS",
        [],
        100,
        region_peril_keys=["US-TX-WS"],
        calibration_mode="LAYER_EL",
        layers=[LayerElTarget(attachment=40, limit=20, reinstatements=None, target_el=10)],
        annual_frequency_lambda=0.4,
        threshold_m=30,
    )
    assert severity.calibration_mode == "LAYER_EL"
    assert severity.frequency_factor is None
    assert severity.curve_points
    scaled = yelt.losses * np.interp(
        yelt.losses,
        [point.loss_threshold for point in severity.curve_points],
        [point.factor for point in severity.curve_points],
    )
    el = _occurrence_layer_el(scaled, yelt.trial_ids, 1000, 40, 20, None)
    assert el == pytest.approx(10, rel=0.12)

    thinned = calibrate_uplift_curve(
        yelt,
        "WS",
        [],
        100,
        region_peril_keys=["US-TX-WS"],
        calibration_mode="LAYER_EL",
        layers=[LayerElTarget(attachment=10, limit=20, reinstatements=None, target_el=5)],
        annual_frequency_lambda=0.25,
        threshold_m=50,
    )
    assert thinned.frequency_factor == pytest.approx(0.25)
    kept = frequency_keep_mask(yelt.event_ids, thinned.frequency_factor or 1)
    proposed = yelt.losses * np.interp(
        yelt.losses,
        [point.loss_threshold for point in thinned.curve_points],
        [point.factor for point in thinned.curve_points],
    )
    proposed = proposed.copy()
    proposed[~kept] = 0.0
    thin_el = _occurrence_layer_el(proposed, yelt.trial_ids, 1000, 10, 20, None)
    assert thin_el == pytest.approx(5, rel=0.15)


def test_frequency_thin_keeps_other_region_perils():
    rows = [(i, 8000 + i, "US-TX-WS" if i <= 400 else "US-FL-WS", 10.0) for i in range(1, 801)]
    yelt = _yelt(800, rows)
    rules = UpliftSet(
        uplift_set_id="u",
        name="u",
        rules=[
            UpliftRule(
                region_peril_key="US-TX-WS",
                flat_severity_factor=1.0,
                calibration_source="PARETO",
                calibration_mode="LAYER_EL",
                frequency_factor=0.5,
            )
        ],
    )
    adjusted = apply_deal_view(yelt, rules, ViewOfRisk.ADJUSTED)
    tx = yelt.rp_ids == RP_TO_ID["US-TX-WS"]
    fl = yelt.rp_ids == RP_TO_ID["US-FL-WS"]
    assert np.all(adjusted[fl] == 10)
    assert np.any(adjusted[tx] == 0)
    assert np.any(adjusted[tx] == 10)
    share = float(np.count_nonzero(adjusted[tx])) / float(np.count_nonzero(tx))
    assert 0.35 < share < 0.65
    # The same event id is kept or dropped no matter where the row sits.
    mask = frequency_keep_mask(yelt.event_ids, 0.5)
    assert np.array_equal(adjusted[tx] == 0, ~mask[tx])


def test_pareto_rules_replace_only_the_calibrated_keys():
    existing = [
        UpliftRule(region_peril_key="US-FL-WS", flat_severity_factor=1.2, note="Florida manual"),
        UpliftRule(region_peril_key="US-TX-WS", flat_severity_factor=1.07, note="Texas coastal"),
    ]
    written = uplift_rules_for_calibration(
        existing,
        ["US-SE-WS", "US-TX-WS"],
        [CurvePoint(loss_threshold=35, factor=1.2)],
        reset=False,
        calibration_source="PARETO",
        calibration_mode="LAYER_EL",
        frequency_factor=0.42,
    )
    by_key = {rule.region_peril_key: rule for rule in written}
    assert set(by_key) == {"US-FL-WS", "US-SE-WS", "US-TX-WS"}
    assert by_key["US-FL-WS"].flat_severity_factor == pytest.approx(1.2)
    assert by_key["US-FL-WS"].calibration_source is None
    assert by_key["US-FL-WS"].note == "Florida manual"
    texas = by_key["US-TX-WS"]
    assert texas.calibration_source == "PARETO"
    assert texas.calibration_mode == "LAYER_EL"
    assert texas.frequency_factor == pytest.approx(0.42)
    assert texas.curve_points[0].factor == pytest.approx(1.2)
    assert texas.growth_factor == pytest.approx(1)

    echoed = UpliftRule.model_validate(
        {
            "regionPerilKey": "US-TX-WS",
            "flatSeverityFactor": 1,
            "curvePoints": [{"lossThreshold": 35, "factor": 1.2}],
            "additiveLoad": 0,
            "calibrationSource": "PARETO",
            "calibrationMode": "LAYER_EL",
            "frequencyFactor": 0.42,
        }
    )
    assert echoed.calibration_source == "PARETO"
    assert echoed.calibration_mode == "LAYER_EL"
    assert echoed.frequency_factor == pytest.approx(0.42)


def test_gulfstar_preview_stays_inside_the_structure_filter():
    res = client.post(
        "/api/programmes/prog-syn-002/calibrate-uplift",
        json={
            "programmeId": "prog-syn-002",
            "peril": "WS",
            "targetRpCurve": [{"returnPeriod": 10, "targetLoss": 80}],
            "blendWeightPct": 100,
            "applyToUpliftSet": False,
            "calibrationMode": "OEP",
            "calibrationSource": "PARETO",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["matchedRegionPerils"] == ["US-SE-WS", "US-TX-WS"]
    assert "US-FL-WS" not in body["matchedRegionPerils"]
    assert body["calibrationMode"] == "OEP"
