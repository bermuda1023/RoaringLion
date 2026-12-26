"""Tests for Year-over-Year raw model EP comparison endpoint (/api/programmes/{id}/model-yoy-ep)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.services.model_yoy_ep import DEFAULT_MODEL_YOY_RETURN_PERIODS

client = TestClient(app)


def _create_deal(name: str, year: int, limit: float = 50.0, attachment: float = 60.0) -> dict:
    res = client.post(
        "/api/contracts",
        json={
            "cedentName": "YoY EP Test Mutual",
            "programmeName": name,
            "treatyYear": year,
            "renewalPeriod": f"J{str(year)[-2:]}",
            "office": "BDA",
            "underwriter": "UW",
            "broker": "Broker A",
            "status": "QUOTED",
            "structure": "OCC_XL",
            "limit": limit,
            "attachment": attachment,
            "depositPremium": 12.0,
            "signedLine": 0.5,
            "writtenLine": 0.5,
            "simSetId": "sim-synth-cat-v1-100k",
            "perils": ["WS", "EQ"],
            "regionPerils": ["US-FL-WS", "US-CA-EQ"],
        },
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_model_yoy_ep_defaults_custom_rps_node_switch_and_prior_year_alignment():
    prior = _create_deal("YoY EP Tower 2026", 2026, limit=45.0, attachment=55.0)
    current = _create_deal("YoY EP Tower 2027", 2027, limit=50.0, attachment=60.0)
    prior_id = prior["programmeId"]
    cur_id = current["programmeId"]

    try:
        # 1. Without a prior link, returns current-year only with default Loss Source, Unadjusted, default RPs
        res_no_prior = client.post(f"/api/programmes/{cur_id}/model-yoy-ep", json={})
        assert res_no_prior.status_code == 200, res_no_prior.text
        body = res_no_prior.json()
        assert body["priorProgrammeId"] is None
        assert body["view"] == "UNADJUSTED"
        assert body["selectedNodeType"] == "LOSS_SOURCE"
        assert body["returnPeriods"] == DEFAULT_MODEL_YOY_RETURN_PERIODS
        assert len(body["vendors"]) >= 1
        v0 = body["vendors"][0]
        assert v0["current"] is not None
        assert v0["prior"] is None
        assert len(v0["current"]["total"]["epPoints"]) == len(DEFAULT_MODEL_YOY_RETURN_PERIODS)
        assert v0["current"]["total"]["aal"] > 0
        assert len(body["allPerils"]) >= 1
        assert len(body["allRegionPerils"]) >= 1

        # 2. Link prior year and request custom return periods + Adjusted view
        link_res = client.post(
            f"/api/contracts/{cur_id}/link-prior",
            json={"priorContractId": prior_id, "expectedVersion": current.get("version", 1)},
        )
        assert link_res.status_code == 200, link_res.text

        custom_rps = [15.0, 75.0, 250.0, 5000.0]
        res_yoy = client.post(
            f"/api/programmes/{cur_id}/model-yoy-ep",
            json={"view": "ADJUSTED", "returnPeriods": custom_rps},
        )
        assert res_yoy.status_code == 200, res_yoy.text
        yoy = res_yoy.json()
        assert yoy["priorProgrammeId"] == prior_id
        assert yoy["priorTreatyYear"] == 2026
        assert yoy["view"] == "ADJUSTED"
        assert yoy["returnPeriods"] == custom_rps
        assert yoy["matchedPriorNodeId"] is not None
        yv0 = yoy["vendors"][0]
        assert yv0["current"] is not None
        assert yv0["prior"] is not None
        assert [p["returnPeriod"] for p in yv0["current"]["total"]["epPoints"]] == custom_rps
        assert [p["returnPeriod"] for p in yv0["prior"]["total"]["epPoints"]] == custom_rps
        # VaR <= TVaR at every return period
        for pt in yv0["current"]["total"]["epPoints"]:
            assert pt["oepTvar"] >= pt["oep"] - 1e-4
            assert pt["aepTvar"] >= pt["aep"] - 1e-4

        # 3. Switch node dropdown to a LAYER node
        layer_opt = next(n for n in yoy["nodes"] if n["kind"] == "LAYER")
        res_layer = client.post(
            f"/api/programmes/{cur_id}/model-yoy-ep",
            json={"nodeId": layer_opt["nodeId"], "view": "UNADJUSTED", "returnPeriods": [10.0, 100.0, 250.0]},
        )
        assert res_layer.status_code == 200, res_layer.text
        l_body = res_layer.json()
        assert l_body["selectedNodeId"] == layer_opt["nodeId"]
        assert l_body["matchedPriorNodeId"] is not None
        # Layer AAL (100% basis) cannot exceed raw Loss Source AAL
        assert l_body["vendors"][0]["current"]["total"]["aal"] <= v0["current"]["total"]["aal"] + 1e-3
    finally:
        client.delete(f"/api/contracts/{cur_id}", params={"purgeCompletely": True, "forceBound": True})
        client.delete(f"/api/contracts/{prior_id}", params={"purgeCompletely": True, "forceBound": True})
