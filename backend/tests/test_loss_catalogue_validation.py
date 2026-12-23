"""Loss-catalogue ingest must refuse files that would give a wrong AAL, EP, or ILW."""

from __future__ import annotations

import io

import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _sim_ids() -> set[str]:
    return {row["simSetId"] for row in client.get("/api/sim-sets").json()}


def _yelt_form(**overrides: str) -> dict[str, str]:
    data = {
        "name": "Catalogue check",
        "event_catalog_id": "SYNTH_CAT_V1",
        "currency": "USD",
        "trial_col": "trial_id",
        "event_col": "event_id",
        "loss_col": "loss_amount",
        "day_col": "day_of_year",
        "region_peril_col": "region_peril_key",
    }
    data.update(overrides)
    return data


def test_dense_ten_trial_csv_is_not_floored_to_100():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_m\n"
        + "".join(f"{i},{1000 + i},240,US-FL-WS,10.0\n" for i in range(1, 11))
    )
    before = _sim_ids()
    res = client.post(
        "/api/intake/drop-in",
        files={"file": ("ten_trials.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200, res.text
    draft = res.json()
    sim = next(s for s in client.get("/api/sim-sets").json() if s["simSetId"] == draft["simSetId"])
    assert sim["numTrials"] == 10
    assert sim["expectedAnnualLoss"] == 10.0
    assert draft["simSetId"] not in before
    client.post(f"/api/intake/drafts/{draft['draftId']}/discard")


def test_sparse_yelt_with_declared_trials_loads_and_treats_missing_years_as_zero():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_m,num_trials\n"
        "1,1001,240,US-FL-WS,10.0,10\n"
        "2,1002,250,US-FL-WS,20.0,10\n"
        "5,1003,260,US-TX-WS,30.0,10\n"
    )
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("sparse.csv", csv_body.encode("utf-8"), "text/csv")},
        data=_yelt_form(loss_col="loss_m", num_trials="10", loss_unit="USD_M"),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["numTrials"] == 10
    assert body["totalEvents"] == 3
    assert body["expectedAnnualLoss"] == 6.0


def test_sparse_yelt_without_declared_trials_is_rejected():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_m\n"
        "1,1001,240,US-FL-WS,10.0\n"
        "2,1002,250,US-FL-WS,20.0\n"
        "5,1003,260,US-TX-WS,30.0\n"
    )
    before = _sim_ids()
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("sparse_undeclared.csv", csv_body.encode("utf-8"), "text/csv")},
        data=_yelt_form(loss_col="loss_m", loss_unit="USD_M"),
    )
    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert "trial count" in detail.lower() or "num_trials" in detail
    assert "no loss" in detail.lower() or "missing" in detail.lower()
    assert _sim_ids() == before


def test_truncated_csv_last_row_is_rejected_and_stores_nothing():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_m\n"
        "1,1001,240,US-FL-WS,10.0\n"
        "2,1002,250,US-FL-WS,"
    )
    before = _sim_ids()
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("cut.csv", csv_body.encode("utf-8"), "text/csv")},
        data=_yelt_form(loss_col="loss_m", num_trials="2", loss_unit="USD_M"),
    )
    assert res.status_code == 422, res.text
    detail = res.json()["detail"].lower()
    assert "truncat" in detail or "cut off" in detail or "field" in detail
    assert _sim_ids() == before


def test_unknown_elt_region_peril_is_rejected():
    before = _sim_ids()
    res = client.post(
        "/api/sim-sets/ingest/elt",
        json={
            "name": "Unknown peril ELT",
            "numTrials": 20,
            "lossUnit": "USD_M",
            "rows": [{"eventId": 1, "annualRate": 0.1, "meanLoss": 10.0, "regionPerilKey": "???"}],
        },
    )
    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert "???" in detail
    assert "unusable" in detail.lower() or "region-peril" in detail.lower()
    assert _sim_ids() == before


def test_undeclared_units_are_rejected():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_amount\n"
        "1,1001,240,US-FL-WS,10.0\n"
        "2,1002,250,US-FL-WS,20.0\n"
    )
    before = _sim_ids()
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("no_unit.csv", csv_body.encode("utf-8"), "text/csv")},
        data=_yelt_form(num_trials="2"),
    )
    assert res.status_code == 422, res.text
    assert "unit" in res.json()["detail"].lower()
    assert _sim_ids() == before


def test_declared_dollars_are_converted_to_millions_and_never_silently_rescaled():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_amount\n"
        "1,1001,240,US-FL-WS,1500000\n"
        "2,1002,250,US-FL-WS,1500000\n"
    )
    dollars = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("dollars.csv", csv_body.encode("utf-8"), "text/csv")},
        data=_yelt_form(num_trials="2", loss_unit="USD"),
    )
    assert dollars.status_code == 200, dollars.text
    assert dollars.json()["expectedAnnualLoss"] == 1.5

    millions = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("looks_like_dollars.csv", csv_body.encode("utf-8"), "text/csv")},
        data=_yelt_form(num_trials="2", loss_unit="USD_M"),
    )
    assert millions.status_code == 200, millions.text
    body = millions.json()
    assert body["expectedAnnualLoss"] == 1_500_000.0
    assert body["warnings"]
    assert "not rescaled" in " ".join(body["warnings"]).lower()


def test_negative_loss_is_rejected():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_m\n"
        "1,1001,240,US-FL-WS,-5.0\n"
    )
    before = _sim_ids()
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("neg.csv", csv_body.encode("utf-8"), "text/csv")},
        data=_yelt_form(loss_col="loss_m", num_trials="1", loss_unit="USD_M"),
    )
    assert res.status_code == 422, res.text
    assert "negative" in res.json()["detail"].lower()
    assert _sim_ids() == before


def test_intake_sparse_yelt_loads_when_form_declares_trials_and_unit():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_amount\n"
        "1,1001,240,US-FL-WS,4.0\n"
        "3,1002,250,US-CA-EQ,6.0\n"
    )
    res = client.post(
        "/api/intake/drop-in",
        data={"num_trials": "5", "loss_unit": "USD_M"},
        files={"file": ("sparse_form.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200, res.text
    draft = res.json()
    sim = next(s for s in client.get("/api/sim-sets").json() if s["simSetId"] == draft["simSetId"])
    assert sim["numTrials"] == 5
    assert sim["expectedAnnualLoss"] == 2.0
    client.post(f"/api/intake/drafts/{draft['draftId']}/discard")


def test_intake_unknown_elt_is_rejected_without_storing_a_set():
    before = _sim_ids()
    elt = b"event_id,annual_rate,mean_loss_m,region_peril_key\n1,0.1,10.0,???\n"
    res = client.post("/api/intake/drop-in", files={"file": ("bad_elt.csv", elt, "text/csv")})
    assert res.status_code == 422, res.text
    assert "???" in res.json()["detail"]
    assert _sim_ids() == before


def test_elt_form_unit_must_agree_with_mean_loss_header():
    before = _sim_ids()
    elt = b"event_id,annual_rate,mean_loss_m,region_peril_key\n1,1.0,10.0,US-FL-WS\n"
    res = client.post(
        "/api/intake/drop-in",
        data={"loss_unit": "USD"},
        files={"file": ("disagree_elt.csv", elt, "text/csv")},
    )
    assert res.status_code == 422, res.text
    assert "disagree" in res.json()["detail"].lower()
    assert _sim_ids() == before


def test_elt_drop_in_yelt_trial_field_does_not_change_simulation_length():
    elt = b"event_id,annual_rate,mean_loss_m,region_peril_key\n1,0.2,10.0,US-FL-WS\n"
    res = client.post(
        "/api/intake/drop-in",
        data={"num_trials": "10", "loss_unit": "USD_M"},
        files={"file": ("elt_trials.csv", elt, "text/csv")},
    )
    assert res.status_code == 200, res.text
    draft = res.json()
    sim = next(s for s in client.get("/api/sim-sets").json() if s["simSetId"] == draft["simSetId"])
    assert sim["numTrials"] == 100_000
    client.post(f"/api/intake/drafts/{draft['draftId']}/discard")


def test_sparse_parquet_without_declared_trials_is_rejected():
    tbl = pa.table({
        "trial_id": pa.array([1, 4], type=pa.uint32()),
        "event_id": pa.array([101, 102], type=pa.uint64()),
        "day_of_year": pa.array([210, 240], type=pa.uint16()),
        "region_peril_key": pa.array(["US-FL-WS", "US-FL-WS"]),
        "loss_m": pa.array([10.0, 20.0], type=pa.float64()),
    })
    buf = io.BytesIO()
    pq.write_table(tbl, buf)
    before = _sim_ids()
    res = client.post(
        "/api/intake/drop-in",
        files={"file": ("sparse.parquet", buf.getvalue(), "application/octet-stream")},
    )
    assert res.status_code == 422, res.text
    assert "trial" in res.json()["detail"].lower()
    assert _sim_ids() == before
