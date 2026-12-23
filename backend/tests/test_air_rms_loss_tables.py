"""Phase 1–2: RMS/AIR ingest, units, Hawaii WS, shared 100k occurrences, Beta SU."""

from __future__ import annotations

import io

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from app.engine.elt_simulator import simulate_elt_to_yelt
from app.main import app
from app.models.phase1 import EltRowInput
from app.services.intake_parsers import parse_submission_bytes
from app.services.loss_catalogue import convert_to_stored

client = TestClient(app)

RMS_SCREENSHOT = (
    "EventID,Loss,Standard Deviation Independent,Standard Deviation Correlated,Exposure\n"
    "73752499,2937505.363,120000.0,80000.0,5000000.0\n"
    "73752500,1500000.0,90000.0,40000.0,4000000.0\n"
)

RATE_TABLE = (
    "EventID,Rate,Day\n"
    "73752499,0.012,250\n"
    "73752500,0.008,180\n"
)


def test_usd_k_converts_to_millions_and_does_not_rescale_from_size():
    assert convert_to_stored(2500.0, "USD_K", industry=False) == 2.5
    assert convert_to_stored(2_500_000.0, "USD", industry=False) == 2.5
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_k,num_trials\n"
        "1,1001,240,US-FL-WS,2500,2\n"
        "2,1002,250,US-FL-WS,2500,2\n"
    )
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("thousands.csv", csv_body.encode("utf-8"), "text/csv")},
        data={
            "name": "USD_K catalogue",
            "event_catalog_id": "SYNTH_CAT_V1",
            "num_trials": "2",
            "currency": "USD",
            "trial_col": "trial_id",
            "event_col": "event_id",
            "loss_col": "loss_k",
            "day_col": "day_of_year",
            "region_peril_col": "region_peril_key",
            "loss_unit": "USD_K",
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["expectedAnnualLoss"] == 2.5


def test_rms_screenshot_without_rate_or_table_is_rejected_not_claims():
    parsed_error = None
    try:
        parse_submission_bytes(RMS_SCREENSHOT.encode("utf-8"), filename="rms_elt.csv")
    except ValueError as exc:
        parsed_error = str(exc)
    # Detection succeeds as ELT; ingest rejects missing Rate.
    assert parsed_error is None
    before = {row["simSetId"] for row in client.get("/api/sim-sets").json()}
    res = client.post(
        "/api/intake/drop-in",
        data={"loss_unit": "USD", "region": "US-HI", "peril": "WS", "vendor": "RMS"},
        files={"file": ("rms_elt.csv", RMS_SCREENSHOT.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 422, res.text
    detail = res.json()["detail"].lower()
    assert "rate" in detail
    assert "claims" not in detail
    after = {row["simSetId"] for row in client.get("/api/sim-sets").json()}
    assert after == before


def test_rms_screenshot_csv_pairs_with_event_rate_table_and_hawaii():
    rates = client.post(
        "/api/sim-sets/event-rates",
        data={"event_catalog_id": "RMS_HI_WS_V1", "vendor": "RMS"},
        files={"file": ("rms_rates.csv", RATE_TABLE.encode("utf-8"), "text/csv")},
    )
    assert rates.status_code == 200, rates.text
    res = client.post(
        "/api/sim-sets/ingest/file",
        data={
            "name": "RMS Hawaii ELT",
            "event_catalog_id": "RMS_HI_WS_V1",
            "loss_unit": "USD",
            "region": "US-HI",
            "peril": "WS",
            "vendor": "RMS",
        },
        files={"file": ("rms_elt.csv", RMS_SCREENSHOT.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["numTrials"] == 100_000
    assert "US-HI-WS" in body["regionPerils"]
    # Dollars converted to $M: (0.012*2.937505363 + 0.008*1.5) ≈ 0.04725
    assert body["expectedAnnualLoss"] > 0
    assert body["expectedAnnualLoss"] < 1.0


def test_hawaii_ws_yelt_is_accepted():
    csv_body = (
        "Year,EventID,Day,region_peril_key,Loss,num_trials\n"
        "1,11,240,US-HI-WS,4.0,2\n"
        "2,12,250,US-HI-WS,6.0,2\n"
    )
    res = client.post(
        "/api/sim-sets/ingest/file",
        data={
            "name": "Hawaii YELT",
            "event_catalog_id": "RMS_HI_WS_V1",
            "num_trials": "2",
            "loss_unit": "USD_M",
            "vendor": "RMS",
        },
        files={"file": ("hawaii.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200, res.text
    assert "US-HI-WS" in res.json()["regionPerils"]


def test_air_ylt_csv_is_ingested():
    csv_body = (
        "Year,EventID,Day,Loss,num_trials\n"
        "1,501,210,8.0,3\n"
        "3,502,190,12.0,3\n"
    )
    res = client.post(
        "/api/sim-sets/ingest/file",
        data={
            "name": "AIR YLT",
            "event_catalog_id": "AIR_US_WS_V1",
            "num_trials": "3",
            "loss_unit": "USD_M",
            "region": "US-FL",
            "peril": "WS",
            "vendor": "AIR",
        },
        files={"file": ("air_ylt.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["numTrials"] == 3
    assert body["totalEvents"] == 2
    assert body["expectedAnnualLoss"] == round(20.0 / 3.0, 4)


def test_air_ylt_parquet_is_ingested():
    tbl = pa.table({
        "Year": pa.array([1, 2], type=pa.int32()),
        "EventID": pa.array([701, 702], type=pa.int64()),
        "Day": pa.array([100, 200], type=pa.int16()),
        "Loss": pa.array([5.0, 7.0], type=pa.float64()),
        "num_trials": pa.array([2, 2], type=pa.int32()),
        "region_peril_key": pa.array(["US-CA-EQ", "US-CA-EQ"]),
    })
    buf = io.BytesIO()
    pq.write_table(tbl, buf)
    res = client.post(
        "/api/sim-sets/ingest/file",
        data={
            "name": "AIR YLT parquet",
            "event_catalog_id": "AIR_CA_EQ_V1",
            "num_trials": "2",
            "loss_unit": "USD_M",
            "vendor": "AIR",
        },
        files={"file": ("air_ylt.parquet", buf.getvalue(), "application/octet-stream")},
    )
    assert res.status_code == 200, res.text
    assert res.json()["totalEvents"] == 2


def test_beta_su_is_deterministic_when_both_sds_are_zero_and_capped_at_exposure():
    rows = [
        EltRowInput(
            event_id=1,
            annual_rate=0.5,
            mean_loss=10.0,
            sd_indep=0.0,
            sd_corr=0.0,
            max_loss=8.0,
            region_peril_key="US-HI-WS",
            day_of_year=200,
        )
    ]
    table, theoretical = simulate_elt_to_yelt(
        sim_set_id="sim-beta-zero",
        name="Beta zero",
        event_catalog_id="BETA_ZERO_CAT",
        rows=rows,
        num_trials=400,
        seed=7,
        deal_seed=11,
    )
    assert theoretical == 0.5 * 10.0
    assert len(table.losses) > 0
    assert np.allclose(table.losses, 8.0)
    assert set(table.day_of_year.tolist()) == {200}
    assert table.region_peril_keys == ["US-HI-WS"]


def test_shared_occurrences_across_deals_on_the_same_catalogue():
    rows_a = [
        EltRowInput(event_id=42, annual_rate=0.2, mean_loss=10.0, sd_indep=2.0, sd_corr=3.0, max_loss=40.0, region_peril_key="US-FL-WS", day_of_year=240)
    ]
    rows_b = [
        EltRowInput(event_id=42, annual_rate=0.2, mean_loss=25.0, sd_indep=4.0, sd_corr=3.0, max_loss=80.0, region_peril_key="US-FL-WS", day_of_year=240)
    ]
    a, _ = simulate_elt_to_yelt(
        sim_set_id="deal-a",
        name="Deal A",
        event_catalog_id="SHARED_OCC_CAT",
        rows=rows_a,
        num_trials=500,
        seed=99,
        deal_seed=1,
    )
    b, _ = simulate_elt_to_yelt(
        sim_set_id="deal-b",
        name="Deal B",
        event_catalog_id="SHARED_OCC_CAT",
        rows=rows_b,
        num_trials=500,
        seed=99,
        deal_seed=2,
    )
    assert len(a.trial_ids) == len(b.trial_ids)
    assert np.array_equal(a.trial_ids, b.trial_ids)
    assert np.array_equal(a.event_ids, b.event_ids)
    assert np.array_equal(a.day_of_year, b.day_of_year)
    # Per-deal StdDevI means the losses themselves are not copies.
    assert not np.allclose(a.losses, b.losses)


def test_vendor_elt_without_day_is_rejected():
    rows = [
        EltRowInput(event_id=9, annual_rate=0.1, mean_loss=5.0, region_peril_key="US-HI-WS", day_of_year=0)
    ]
    try:
        simulate_elt_to_yelt(
            sim_set_id="no-day",
            name="No day",
            event_catalog_id="NO_DAY_CAT",
            rows=rows,
            num_trials=20,
            seed=1,
        )
        raise AssertionError("missing vendor day should be rejected")
    except ValueError as exc:
        assert "240" in str(exc)
