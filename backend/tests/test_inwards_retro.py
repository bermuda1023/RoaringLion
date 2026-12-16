"""Inwards retro is a stored programme flag, and the chart reads stored layer rates only."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create(**extra) -> dict:
    payload = {
        "cedentName": "Harbour Retro",
        "programmeName": extra.pop("programmeName", "Inwards Cat XL"),
        "status": "QUOTED",
        "direction": "ASSUMED",
        "limit": 25.0,
        "attachment": 50.0,
        "depositPremium": 5.0,
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
        "layers": [
            {"name": "1st Cat XL", "layerType": "OCC_XL", "limit": 25.0, "attachment": 50.0, "depositPremium": 5.0},
        ],
    }
    payload.update(extra)
    res = client.post("/api/contracts", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def _store_unadjusted(programme_id: str, layer_id: str, el_m: float, peril: str = "WS") -> None:
    saved = client.put(
        f"/api/programmes/{programme_id}/peril-el-fits",
        json={"fits": [{"layerId": layer_id, "peril": peril, "unadjustedEl100M": el_m}]},
    )
    assert saved.status_code == 200, saved.text


def _points() -> list[dict]:
    res = client.get("/api/books/fund-main-j27/inwards-retro-points")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["bookId"] == "fund-main-j27"
    assert isinstance(body["points"], list)
    return body["points"]


def _ids(points: list[dict]) -> set[str]:
    return {row["programmeId"] for row in points}


def test_inwards_retro_flag_persists_and_hedges_stay_outwards():
    created = _create(isInwardsRetro=True, programmeName="Persisted Retro")
    assert created["isInwardsRetro"] is True
    assert created["isHedge"] is False
    listed = next(row for row in client.get("/api/contracts").json() if row["programmeId"] == created["programmeId"])
    assert listed["isInwardsRetro"] is True

    cleared = client.put(f"/api/contracts/{created['programmeId']}", json={"isInwardsRetro": False})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["isInwardsRetro"] is False

    plain = _create(programmeName="Plain Reinsurance")
    assert plain["isInwardsRetro"] is False

    hedge = _create(
        programmeName="Outwards Hedge",
        direction="EXTERNAL_RETRO",
        isHedge=True,
        isInwardsRetro=True,
    )
    assert hedge["isHedge"] is True
    assert hedge["isInwardsRetro"] is False

    renewed = client.post(f"/api/contracts/{created['programmeId']}/renew", json={})
    # The renewal copies the stored flag. The cleared programme renews as reinsurance.
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["isInwardsRetro"] is False

    flagged = _create(isInwardsRetro=True, programmeName="Renew Me")
    copied = client.post(f"/api/contracts/{flagged['programmeId']}/renew", json={})
    assert copied.status_code == 200, copied.text
    assert copied.json()["isInwardsRetro"] is True
    assert copied.json()["direction"] == "ASSUMED"


def test_scatter_points_use_stored_metrics_and_do_not_invent_layers():
    quoted = _create(isInwardsRetro=True, status="QUOTED", programmeName="Quoted Retro")
    bound = _create(isInwardsRetro=True, status="BOUND", programmeName="Bound Retro")
    declined = _create(isInwardsRetro=True, status="DECLINED", programmeName="Declined Retro")
    draft = _create(isInwardsRetro=True, status="SUBMISSION", programmeName="Draft Retro")
    plain = _create(programmeName="Not Retro")
    ntu = _create(isInwardsRetro=True, status="NTU", programmeName="NTU Retro")
    unpriced = _create(isInwardsRetro=True, programmeName="No Model EL", depositPremium=5.0)
    zero_rate = _create(
        isInwardsRetro=True,
        programmeName="Zero Rate",
        depositPremium=0.0,
        layers=[{"name": "Free", "layerType": "OCC_XL", "limit": 25.0, "attachment": 10.0, "depositPremium": 0.0}],
    )

    def layer_id(programme_id: str) -> str:
        layers = client.get(f"/api/contracts/{programme_id}/layers").json()
        assert layers, programme_id
        return layers[0]["nodeId"]

    _store_unadjusted(quoted["programmeId"], layer_id(quoted["programmeId"]), 2.5)
    _store_unadjusted(bound["programmeId"], layer_id(bound["programmeId"]), 1.0, "WS")
    _store_unadjusted(bound["programmeId"], layer_id(bound["programmeId"]), 1.5, "EQ")
    _store_unadjusted(declined["programmeId"], layer_id(declined["programmeId"]), 5.0)
    _store_unadjusted(draft["programmeId"], layer_id(draft["programmeId"]), 3.0)
    _store_unadjusted(plain["programmeId"], layer_id(plain["programmeId"]), 4.0)
    _store_unadjusted(ntu["programmeId"], layer_id(ntu["programmeId"]), 4.0)
    _store_unadjusted(zero_rate["programmeId"], layer_id(zero_rate["programmeId"]), 2.0)

    points = _points()
    present = _ids(points)
    assert quoted["programmeId"] in present
    assert bound["programmeId"] in present
    assert declined["programmeId"] in present
    assert draft["programmeId"] in present
    assert plain["programmeId"] not in present
    assert ntu["programmeId"] not in present
    assert unpriced["programmeId"] not in present
    assert zero_rate["programmeId"] not in present

    quoted_row = next(row for row in points if row["programmeId"] == quoted["programmeId"])
    assert quoted_row["programmeName"] == "Quoted Retro"
    assert quoted_row["layerName"] == "1st Cat XL"
    assert quoted_row["status"] == "QUOTED"
    assert quoted_row["unadjustedLolPct"] == 10.0
    assert quoted_row["quotedRolPct"] == 20.0

    bound_row = next(row for row in points if row["programmeId"] == bound["programmeId"])
    assert bound_row["status"] == "BOUND"
    assert bound_row["unadjustedLolPct"] == 10.0
    assert bound_row["quotedRolPct"] == 20.0

    blank = client.get("/api/books/ /inwards-retro-points")
    assert blank.status_code == 404
