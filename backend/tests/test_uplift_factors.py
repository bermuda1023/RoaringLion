"""House uplift is recorded as growth, ITV, and LE, and only for pairs on the loss source."""

from __future__ import annotations

import numpy as np
import pytest
import roaring_lion_engine as rle
from fastapi.testclient import TestClient

from app.engine.sim_generator import RP_TO_ID
from app.engine.slice_runner import _allowed_rp_keys_for_filter, _serialize_uplift_rules
from app.main import app
from app.models.domain import UpliftRule, UpliftSet

client = TestClient(app)


def test_legacy_factor_is_kept_as_the_growth_column():
    rule = UpliftRule.model_validate(
        {
            "regionPerilKey": "US-FL-WS",
            "flatSeverityFactor": 1.10,
            "curvePoints": [{"lossThreshold": 20, "factor": 1.18}],
            "additiveLoad": 0,
        }
    )
    assert rule.region == "US-FL"
    assert rule.peril == "WS"
    assert rule.growth_factor == 1.10
    assert rule.itv_load == 1.0
    assert rule.le_load == 1.0
    assert rule.flat_severity_factor == 1.10
    assert rule.curve_points[0].loss_threshold == 20
    assert rule.curve_points[0].factor == 1.18


def test_three_factors_multiply_into_the_applied_uplift():
    rule = UpliftRule(region="JP-TY", peril="WS", growth_factor=1.05, itv_load=1.10, le_load=1.02)
    assert rule.region_peril_key == "JP-TY-WS"
    assert rule.flat_severity_factor == pytest.approx(1.05 * 1.10 * 1.02)

    base = _serialize_uplift_rules(UpliftSet(uplift_set_id="u", name="u", rules=[rule]))
    higher = UpliftRule(region="JP-TY", peril="WS", growth_factor=1.05, itv_load=1.10, le_load=1.20)
    bumped = _serialize_uplift_rules(UpliftSet(uplift_set_id="u", name="u", rules=[higher]))
    losses = np.array([100.0, 40.0], dtype=np.float64)
    rp_ids = np.array([RP_TO_ID["JP-TY-WS"], RP_TO_ID["US-FL-WS"]], dtype=np.int32)

    applied = rle.apply_uplifts_yelt(losses, rp_ids, base)
    assert applied[0] == pytest.approx(100.0 * 1.05 * 1.10 * 1.02)
    assert applied[1] == pytest.approx(40.0)

    changed = rle.apply_uplifts_yelt(losses, rp_ids, bumped)
    assert changed[0] == pytest.approx(100.0 * 1.05 * 1.10 * 1.20)
    assert changed[0] != pytest.approx(applied[0])


def test_filter_keeps_only_pairs_the_loss_source_lists():
    japan = {"JP-TY-WS", "JP-KANTO-EQ"}
    assert _allowed_rp_keys_for_filter({"perils": ["EQ"]}, japan) == {"JP-KANTO-EQ"}
    assert _allowed_rp_keys_for_filter({"zones": ["JP-TY"], "perils": ["EQ"]}, japan) == set()
    assert _allowed_rp_keys_for_filter({"regionPerils": ["US-FL-WS"]}, japan) == set()
    assert _allowed_rp_keys_for_filter({"regionPerils": ["JP-KANTO-EQ"]}, japan) == {"JP-KANTO-EQ"}
    assert _allowed_rp_keys_for_filter({}, japan) is None


def _japan_programme() -> dict:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Uplift Check Mutual",
            "programmeName": "Japan Wind and Quake",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 40.0,
            "attachment": 60.0,
            "depositPremium": 8.0,
            "writtenLine": 1.0,
            "signedLine": 1.0,
            "brokeragePct": 0.1,
            "regionPerils": ["JP-TY-WS", "JP-KANTO-EQ"],
            "perils": ["WS", "EQ"],
        },
    )
    assert created.status_code == 200, created.text
    deal = created.json()
    graph = deal["graph"]
    source = next(node for node in graph["nodes"] if node["nodeType"] == "LOSS_SOURCE")
    filt = next(node for node in graph["nodes"] if node["nodeType"] == "REGION_PERIL_FILTER")
    source["params"] = {
        "simSetId": deal["simSetId"],
        "lossFiles": [
            {
                "fileId": "jp-ws",
                "simSetId": deal["simSetId"],
                "name": "Japan typhoon",
                "region": "JP-TY",
                "peril": "WS",
                "regionPeril": "JP-TY-WS",
                "vendor": "RMS",
            },
            {
                "fileId": "jp-eq",
                "simSetId": deal["simSetId"],
                "name": "Japan quake",
                "region": "JP-KANTO",
                "peril": "EQ",
                "regionPeril": "JP-KANTO-EQ",
                "vendor": "RMS",
            },
        ],
    }
    filt["params"] = {"regionPerils": ["JP-TY-WS", "JP-KANTO-EQ"]}
    saved = client.put(f"/api/programmes/{deal['programmeId']}/graph", json=graph)
    assert saved.status_code == 200, saved.text
    return saved.json()


def test_uplift_and_filter_reject_pairs_the_loss_source_does_not_have():
    deal = _japan_programme()
    pid = deal["programmeId"]

    missing = client.put(
        f"/api/programmes/{pid}/uplifts",
        json=[{"regionPerilKey": "US-FL-WS", "flatSeverityFactor": 1.1, "curvePoints": [], "additiveLoad": 0}],
    )
    assert missing.status_code == 422
    assert "US-FL-WS" in missing.json()["detail"]
    assert "JP-TY-WS" in missing.json()["detail"]

    graph = deal["graph"]
    filt = next(node for node in graph["nodes"] if node["nodeType"] == "REGION_PERIL_FILTER")
    filt["params"] = {"zones": ["JP-TY"], "perils": ["EQ"], "regionPerils": []}
    crossed = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert crossed.status_code == 422
    assert "JP-TY-EQ" in crossed.json()["detail"]

    filt["params"] = {"regionPerils": ["US-CA-EQ"]}
    absent = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert absent.status_code == 422
    assert "US-CA-EQ" in absent.json()["detail"]


def test_three_factor_columns_save_separately_and_set_the_applied_factor():
    deal = _japan_programme()
    pid = deal["programmeId"]
    saved = client.put(
        f"/api/programmes/{pid}/uplifts",
        json=[
            {
                "region": "JP-TY",
                "peril": "WS",
                "growthFactor": 1.04,
                "itvLoad": 1.10,
                "leLoad": 1.05,
                "curvePoints": [],
                "additiveLoad": 0,
            },
            {
                "region": "JP-KANTO",
                "peril": "EQ",
                "growthFactor": 0.40,
                "itvLoad": 1.0,
                "leLoad": 1.0,
                "curvePoints": [],
                "additiveLoad": 0,
                "note": "Quota share was not in the cat model",
            },
        ],
    )
    assert saved.status_code == 200, saved.text
    by_key = {rule["regionPerilKey"]: rule for rule in saved.json()["upliftSet"]["rules"]}
    wind = by_key["JP-TY-WS"]
    assert wind["region"] == "JP-TY"
    assert wind["peril"] == "WS"
    assert wind["growthFactor"] == pytest.approx(1.04)
    assert wind["itvLoad"] == pytest.approx(1.10)
    assert wind["leLoad"] == pytest.approx(1.05)
    assert wind["flatSeverityFactor"] == pytest.approx(1.04 * 1.10 * 1.05)
    quake = by_key["JP-KANTO-EQ"]
    assert quake["growthFactor"] == pytest.approx(0.40)
    assert quake["itvLoad"] == pytest.approx(1.0)
    assert quake["leLoad"] == pytest.approx(1.0)
    assert quake["flatSeverityFactor"] == pytest.approx(0.40)

    edited = client.put(
        f"/api/programmes/{pid}/uplifts",
        json=[
            {
                "region": "JP-TY",
                "peril": "WS",
                "growthFactor": 1.04,
                "itvLoad": 1.10,
                "leLoad": 1.20,
                "curvePoints": [],
                "additiveLoad": 0,
            }
        ],
    )
    assert edited.status_code == 200, edited.text
    wind = next(rule for rule in edited.json()["upliftSet"]["rules"] if rule["regionPerilKey"] == "JP-TY-WS")
    assert wind["leLoad"] == pytest.approx(1.20)
    assert wind["growthFactor"] == pytest.approx(1.04)
    assert wind["itvLoad"] == pytest.approx(1.10)
    assert wind["flatSeverityFactor"] == pytest.approx(1.04 * 1.10 * 1.20)
