"""Saved optimizer runs are a snapshot. They do not reprice or change the book.

The HTTP checks mount only these four routes. Importing the full app pulls in the
pricing engine, which this test does not need and does not call.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.db.database import get_session, init_engine
from app.db.models import ContractRecord
from app.services.optimizer_runs import SaveOptimizerRunRequest, register_saved_run_routes

init_engine()


@pytest.fixture(autouse=True, scope="module")
def _drop_planted_contract_after_module():
    """The planted row is only a book-mutation sentinel. Leave it out of the shared test database."""
    yield
    with get_session() as db:
        row = db.get(ContractRecord, "prog-keep-signed")
        if row is not None:
            db.delete(row)
            db.commit()


_api = FastAPI()
register_saved_run_routes(_api)
client = TestClient(_api)


def _layer(key: str, delta: float, name: str) -> dict:
    return {
        "layerKey": key,
        "programmeId": key,
        "layerId": "L1",
        "cedentName": name,
        "programmeName": "Cat XL",
        "layerName": "1st",
        "direction": "ASSUMED",
        "status": "QUOTED",
        "currentShare": 0.4,
        "optimalShare": round(min(1.0, max(0.0, 0.4 + delta)), 4),
        "deltaShare": delta,
    }


def _metrics(**overrides) -> dict:
    base = {
        "expectedProfitM": 10.0,
        "meanRocPct": 8.0,
        "returnOnCollateralPct": 14.0,
        "returnToStdDev": 1.5,
        "stdDevM": 2.0,
        "tvar100M": 60.0,
        "tvar250M": 90.0,
        "returnToTvar100": 0.16,
        "returnToTvar250": 0.11,
        "returnToTvar500": 0.09,
        "returnToTvar1000": 0.07,
        "tvar50M": 40.0,
        "tvar500M": 110.0,
        "tvar1000M": 130.0,
        "var100M": 50.0,
        "var250M": 70.0,
        "deployedCollateralM": 100.0,
        "fundCapitalM": 450.0,
        "capitalUtilizationPct": 22.0,
        "capitalHeadroomM": 350.0,
        "grossPremiumM": 20.0,
        "netPremiumM": 18.0,
        "expectedLossM": 8.0,
        "elCapitalRatio": 0.05,
        "riskRewardRatio": 0.11,
        "retroPremiumM": 0.0,
        "retroExpectedRecoveryM": 0.0,
    }
    base.update(overrides)
    return base


def _body(**overrides) -> dict:
    body = {
        "label": "",
        "objective": "MAX_RETURN_ON_TVAR_100",
        "horizon": "FORWARD_PLANNING",
        "view": "ADJUSTED",
        "fundCapitalM": 450.0,
        "minLineShare": 0.0,
        "lockInForceHedges": True,
        "retro": {
            "enabled": False,
            "includeAggXl": True,
            "includeCatXl": True,
            "costOfCapitalPct": 10,
            "minPremiumM": None,
            "maxPremiumM": None,
            "minLayers": None,
            "maxLayers": None,
            "stackLayers": False,
            "minLineShare": 0,
            "minRolPct": None,
            "maxRolPct": None,
        },
        "constraints": [
            {"kind": "TVAR", "label": "1-in-100 TVaR · all perils", "detail": "≤ $95.0m"},
            {"kind": "CEDENT_CAP", "label": "Single cedent", "detail": "≤ $85.0m"},
        ],
        "selectedPointIndex": 3,
        "selectedPointStatus": "Optimal",
        "selectedTargetTvar250M": 115.0,
        "metrics": _metrics(),
        "layers": [_layer("fl", 0.1, "Florida Wind"), _layer("gulf", -0.08, "Gulf Coast")],
    }
    body.update(overrides)
    return body


def _plant_contract() -> None:
    with get_session() as db:
        if db.get(ContractRecord, "prog-keep-signed") is not None:
            return
        db.add(
            ContractRecord(
                programme_id="prog-keep-signed",
                cedent_name="Keep Cedent",
                programme_name="Keep Programme",
                treaty_year=2026,
                renewal_period="J26",
                office="BDA",
                underwriter="Lead",
                broker="Broker",
                status="BOUND",
                direction="ASSUMED",
                signed_line=0.37,
                limit=25.0,
                sim_set_id="sim-keep",
            )
        )
        db.commit()


def _book() -> tuple:
    with get_session() as db:
        rows = db.query(ContractRecord).all()
        return tuple(
            sorted((row.programme_id, row.status, row.signed_line, row.direction, row.limit) for row in rows)
        )


def test_saving_a_run_keeps_the_point_and_leaves_the_book_alone():
    _plant_contract()
    before = _book()
    assert ("prog-keep-signed", "BOUND", 0.37, "ASSUMED", 25.0) in before

    saved = client.post("/api/optimizer/runs", json=_body(label="December tail"))
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload["label"] == "December tail"
    assert payload["runId"].startswith("opt-")
    assert payload["objective"] == "MAX_RETURN_ON_TVAR_100"
    assert payload["horizon"] == "FORWARD_PLANNING"
    assert payload["lockInForceHedges"] is True
    assert payload["retro"]["enabled"] is False
    assert payload["includedStatuses"] is None
    assert payload["layerBounds"] == []
    assert payload["retro"]["catXlReinstatements"] == 1.0
    assert payload["retro"]["catXlReinstatementPct"] == 100.0
    assert payload["constraints"][0]["label"].startswith("1-in-100")
    assert payload["selectedPointIndex"] == 3
    assert payload["metrics"]["returnToStdDev"] == 1.5
    assert payload["metrics"]["expectedProfitM"] == 10.0
    assert payload["metrics"]["stdDevM"] == 2.0
    # 10 / 2 would be a recomputed Sharpe. The stored figure is the one that was sent.
    assert payload["metrics"]["returnToStdDev"] != payload["metrics"]["expectedProfitM"] / payload["metrics"]["stdDevM"]
    assert payload["layers"][0]["deltaShare"] == 0.1
    assert _book() == before

    listed = client.get("/api/optimizer/runs")
    assert listed.status_code == 200
    assert any(row["runId"] == payload["runId"] for row in listed.json())

    one = client.get(f"/api/optimizer/runs/{payload['runId']}")
    assert one.status_code == 200
    assert one.json()["metrics"]["tvar100M"] == 60.0
    assert one.json()["metrics"]["tvar250M"] == 90.0
    assert one.json()["metrics"]["meanRocPct"] == 8.0
    assert one.json()["metrics"]["returnOnCollateralPct"] == 14.0


def test_a_snapshot_keeps_statuses_bounds_and_cat_xl_terms():
    retro = _body()["retro"]
    retro["enabled"] = True
    retro["catXlReinstatements"] = 2
    retro["catXlReinstatementPct"] = 110
    saved = client.post(
        "/api/optimizer/runs",
        json=_body(
            label="Sized book",
            includedStatuses=["BOUND", "QUOTED"],
            layerBounds=[{"layerKey": "fl", "minShare": 0.2, "maxShare": 0.5, "locked": False, "excluded": False}],
            retro=retro,
        ),
    )
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload["includedStatuses"] == ["BOUND", "QUOTED"]
    assert payload["layerBounds"] == [
        {"layerKey": "fl", "minShare": 0.2, "maxShare": 0.5, "locked": False, "excluded": False}
    ]
    assert payload["retro"]["catXlReinstatements"] == 2
    assert payload["retro"]["catXlReinstatementPct"] == 110


def test_a_retried_save_returns_the_run_already_stored():
    key = "retry-save-001"
    first = client.post("/api/optimizer/runs", json=_body(label="Once", clientRequestId=key))
    second = client.post(
        "/api/optimizer/runs",
        json=_body(label="Once again", clientRequestId=key, objective="MAX_EXPECTED_PROFIT"),
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert second.json()["runId"] == first.json()["runId"]
    assert second.json()["label"] == "Once"
    assert second.json()["objective"] == first.json()["objective"]
    stored = [row for row in client.get("/api/optimizer/runs").json() if row.get("clientRequestId") == key]
    assert len(stored) == 1


def test_a_blank_name_is_filled_and_a_second_save_is_a_separate_run():
    first = client.post("/api/optimizer/runs", json=_body(objective="MAX_EXPECTED_PROFIT", label=""))
    second = client.post("/api/optimizer/runs", json=_body(objective="MAX_EXPECTED_PROFIT", label=""))
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["runId"] != second.json()["runId"]
    assert "Expected return" in first.json()["label"]
    assert "point 4" in first.json()["label"]


def test_removing_a_saved_run_does_not_change_the_book():
    _plant_contract()
    before = _book()
    saved = client.post("/api/optimizer/runs", json=_body(label="Temporary")).json()
    removed = client.delete(f"/api/optimizer/runs/{saved['runId']}")
    assert removed.status_code == 200
    assert removed.json()["runId"] == saved["runId"]
    assert client.get(f"/api/optimizer/runs/{saved['runId']}").status_code == 404
    assert _book() == before


def test_a_sharpe_objective_is_stored_as_the_objective_that_was_solved():
    saved = client.post("/api/optimizer/runs", json=_body(objective="MAX_RETURN_ON_STD_DEV", label=""))
    assert saved.status_code == 200, saved.text
    assert saved.json()["objective"] == "MAX_RETURN_ON_STD_DEV"
    assert saved.json()["label"].startswith("Sharpe")


def test_a_run_without_layers_or_an_unknown_objective_is_rejected():
    empty = client.post("/api/optimizer/runs", json=_body(layers=[]))
    assert empty.status_code == 422
    unknown = client.post("/api/optimizer/runs", json=_body(objective="MAX_SHARPE"))
    assert unknown.status_code == 422
    missing = client.get("/api/optimizer/runs/opt-does-not-exist")
    assert missing.status_code == 404
    try:
        SaveOptimizerRunRequest.model_validate(_body(layers=[_layer("fl", 0.1, "A"), _layer("fl", 0.2, "A")]))
    except ValidationError:
        pass
    else:
        raise AssertionError("a layer key cannot be stored twice")
