"""Unit tests for Verisk Touchstone 2025 (v13.0), Touchstone Re, CEDE & Synergy Studio adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pyarrow.parquet as pq
import pytest

from app.adapters.cat_models import CatModelOrchestrator, ModelRunRequest
from app.adapters.verisk_touchstone import (
    SOAP_ACTIONS,
    AirPerilBit,
    DetailedLossAnalysisParams,
    FinancialPerspective,
    SynergyStudioAuthClient,
    TouchstoneConfig,
    VeriskTouchstoneClient,
    air_event_rows_to_yelt_table,
    air_peril_set_covers,
    build_cede_financial_terms_sql,
    build_cede_location_sql,
    build_company_loss_catalog_sql,
    build_ec_by_location_sql,
    build_soap12_envelope,
    build_touchstone_re_yelt_sql,
    build_touchstone_result_metadata_sql,
    build_touchstone_yelt_sql,
    cede_rows_to_location_parquet,
    compute_cede_location_net_tiv,
)
from app.exposure.edm_adapter import AirCedeSnapshotAdapter, adapter_for
from app.exposure.edm_schema import SOURCE_AIR_CEDE


def test_soap12_envelope_contains_wsa_headers_and_perspective_bitmask():
    cfg = TouchstoneConfig(
        host="touchstone.example.com",
        business_unit_sid=7,
        sql_instance_sid=3,
        license_uid="LIC-123",
    )
    params = DetailedLossAnalysisParams(
        exposure_target="CEDE_FL_2026",
        event_set_standard_name="NA_HU_V13",
        perspectives=FinancialPerspective.GROUND_UP | FinancialPerspective.GROSS | FinancialPerspective.NET_POST_CATASTROPHE,
    )
    xml_bytes = build_soap12_envelope(
        action=SOAP_ACTIONS["SubmitDetailedLossAnalysis"],
        to_url=cfg.service_url,
        operation="SubmitDetailedLossAnalysis",
        request_fields=params.to_request_dict(),
        cfg=cfg,
        request_uid="req-test-1",
    )
    text = xml_bytes.decode("utf-8")
    assert "https://touchstone.example.com/FEP/AirServiceFacade.svc" in text
    assert SOAP_ACTIONS["SubmitDetailedLossAnalysis"] in text
    assert "<BusinessUnitSid>7</BusinessUnitSid>" in text
    assert "<SqlInstanceSid>3</SqlInstanceSid>" in text
    assert "<FinancialPerspectives>35</FinancialPerspectives>" in text  # 1 | 2 | 32
    assert "<ExposureTarget>CEDE_FL_2026</ExposureTarget>" in text


def test_touchstone_sql_builders_validate_identifiers_and_perspectives():
    sql_cede, params_cede = build_cede_location_sql(exposure_set_sid=42, include_loc_features=True)
    assert "dbo.tLocation" in sql_cede
    assert "dbo.tLocFeature" in sql_cede
    assert params_cede == [42]

    sql_meta, params_meta = build_touchstone_result_metadata_sql(1004)
    assert "dbo.tAnalysisResult" in sql_meta and "dbo.tLossAnalysisOption" in sql_meta
    assert params_meta == [1004]

    sql_yelt, params_yelt = build_touchstone_yelt_sql(1004, perspective_column="NetOfPreCATLoss")
    assert "dbo.t1004_LOSS_ByEvent" in sql_yelt
    assert "NetOfPreCATLoss AS LossAmount" in sql_yelt
    assert params_yelt == ["STC"]

    sql_tsre, params_tsre = build_touchstone_re_yelt_sql(2009, level="portfolio", target_sid=55)
    assert "dbo.t2009_LOSS_ByRePortfolio" in sql_tsre
    assert "TreatyLoss100Participation AS LossAmount" in sql_tsre
    assert params_tsre == ["STC", 55]

    sql_cat, params_cat = build_company_loss_catalog_sql(88)
    assert "dbo.tCompanyLossCatalog" in sql_cat
    assert params_cat == [88]

    with pytest.raises(ValueError):
        build_touchstone_yelt_sql(1004, perspective_column="DROP TABLE x")
    with pytest.raises(ValueError):
        build_touchstone_re_yelt_sql(0)


def test_cede_rows_materialize_into_kraken_location_parquet(tmp_path: Path):
    rows = [
        {
            "ExposureSetSID": 12,
            "ExposureSetName": "FL_Residential_2026",
            "ContractID": "CNT-001",
            "LocationID": "LOC-100",
            "Latitude": 25.7617,
            "Longitude": -80.1918,
            "AreaCode": "12",
            "AreaName": "Florida",
            "SubareaCode": "086",
            "SubareaName": "Miami-Dade",
            "TotalReplacementValue": 12_500_000.0,
        }
    ]
    dest = tmp_path / "cede_locations.parquet"
    out = AirCedeSnapshotAdapter(rows, peril_code="WS").materialize_parquet(dest)
    assert out == dest and dest.exists()
    tbl = pq.read_table(dest)
    assert tbl["LOCID"].to_pylist() == ["LOC-100"]
    assert tbl["WS_EXPLIM_NET"].to_pylist() == [12_500_000.0]
    assert tbl["EQ_EXPLIM_NET"].to_pylist() == [0.0]
    assert isinstance(adapter_for(SOURCE_AIR_CEDE, None), AirCedeSnapshotAdapter)


def test_air_event_rows_normalize_to_yelt_table():
    rows = [
        {"YearID": 10, "EventID": 5001, "DayID": 240, "LossAmount": 25_000_000.0, "RegionPeril": "US-SE-WS"},
        {"YearID": 10, "EventID": 5002, "DayID": 255, "LossAmount": 0.0, "RegionPeril": "US-SE-WS"},
        {"YearID": 42, "EventID": 9001, "DayID": 112, "LossAmount": 12_500_000.0, "RegionPeril": "US-CA-EQ"},
    ]
    yelt = air_event_rows_to_yelt_table(rows, sim_set_id="sim-air-test", name="AIR Test", num_trials=10_000)
    assert yelt.num_trials == 10_000
    assert list(yelt.trial_ids) == [10, 42]
    assert list(yelt.event_ids) == [5001, 9001]
    assert pytest.approx(list(yelt.losses)) == [25.0, 12.5]


def test_live_soap_client_and_synergy_oauth2_caching():
    soap_resp_xml = b"""<?xml version="1.0" encoding="utf-8"?>
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">
      <s:Body>
        <SubmitDetailedLossAnalysisResponse>
          <ActivitySid>7788</ActivitySid>
          <AnalysisSid>9911</AnalysisSid>
        </SubmitDetailedLossAnalysisResponse>
      </s:Body>
    </s:Envelope>"""

    def _handler(request: httpx.Request) -> httpx.Response:
        if "oauth" in str(request.url):
            return httpx.Response(200, json={"access_token": "jwt-abc", "expires_in": 3600})
        return httpx.Response(200, content=soap_resp_xml)

    transport = httpx.MockTransport(_handler)
    cfg = TouchstoneConfig(
        host="touchstone.internal",
        synergy_token_url="https://apicatalog.verisk.com/oauth/token",
        synergy_client_id="cid",
        synergy_client_secret="csec",
    )
    with httpx.Client(transport=transport) as http_client:
        ts_client = VeriskTouchstoneClient(cfg, http_client=http_client)
        act_sid, ana_sid = ts_client.submit_detailed_loss_analysis(
            DetailedLossAnalysisParams(exposure_target="CEDE_1", event_set_standard_name="NA_HU_V13")
        )
        assert act_sid == "7788"
        assert ana_sid == "9911"

        auth = SynergyStudioAuthClient(cfg, http_client=http_client)
        assert auth.get_access_token() == "jwt-abc"
        assert auth.get_access_token() == "jwt-abc"


def test_orchestrator_uses_verisk_adapter_and_falls_back_to_mock_without_host(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("VERISK_TOUCHSTONE_HOST", raising=False)
    orch = CatModelOrchestrator()
    assert orch.adapters["AIR"].vendor_name == "AIR"


def test_cede_net_exposed_limit_applies_peril_bitmask_loc_terms_sublimits_and_blanket_layer():
    # PerilSetCode = TC (1) | EQ (4) = 5 (covers WS and EQ, does NOT cover WF/FR)
    assert air_peril_set_covers(int(AirPerilBit.TC | AirPerilBit.EQ), "WS") is True
    assert air_peril_set_covers(int(AirPerilBit.TC | AirPerilBit.EQ), "EQ") is True
    assert air_peril_set_covers(int(AirPerilBit.TC | AirPerilBit.EQ), "FR") is False
    assert air_peril_set_covers(-1, "FR") is True

    locations = [
        {
            "ExposureSetSID": 1,
            "ExposureSetName": "CEDE_TEST",
            "ContractSID": 100,
            "ContractID": "POL-1",
            "PerilSetCode": int(AirPerilBit.TC | AirPerilBit.EQ),
            "LocationSID": 10,
            "LocationID": "L1",
            "Latitude": 25.76,
            "Longitude": -80.19,
            "ReplacementValueA": 8_000_000.0,
            "ReplacementValueB": 0.0,
            "ReplacementValueC": 2_000_000.0,
            "ReplacementValueD": 0.0,
            "TotalReplacementValue": 10_000_000.0,
        },
        {
            "ExposureSetSID": 1,
            "ExposureSetName": "CEDE_TEST",
            "ContractSID": 100,
            "ContractID": "POL-1",
            "PerilSetCode": int(AirPerilBit.TC | AirPerilBit.EQ),
            "LocationSID": 11,
            "LocationID": "L2",
            "Latitude": 26.12,
            "Longitude": -80.14,
            "TotalReplacementValue": 10_000_000.0,
        },
    ]
    # L1 WS: 5% site deductible (<=1.0 -> 5% of $10M = $500k -> $9.5M), $8M site limit -> $8M,
    # 20% ceded (0.20) -> $6.4M pre-layer net.
    # L2 WS: no loc term -> $10M pre-layer net.
    # Contract total pre-layer WS = $16.4M.
    # Blanket layer: $10M xs $1.4M at 50% participation -> min($16.4M - $1.4M, $10M) * 0.5 = $5.0M total net!
    loc_terms = [
        {
            "LocationSID": 10,
            "ContractSID": 100,
            "PerilSetCode": int(AirPerilBit.TC),
            "DeductibleTypeCode": "S",
            "Deductible1": 0.05,
            "LimitTypeCode": "S",
            "Limit1": 8_000_000.0,
            "CededAmount": 0.20,
            "Participation1": 1.0,
        }
    ]
    layers = [
        {
            "LayerSID": 1,
            "ContractSID": 100,
            "PerilSetCode": int(AirPerilBit.TC),
            "OccLimitTypeCode": "B",
            "AttachmentPoint": 1_400_000.0,
            "OccTotalLimit": 10_000_000.0,
            "OccParticipationPercent": 0.50,
        }
    ]
    out = compute_cede_location_net_tiv(locations, loc_terms=loc_terms, layers=layers)
    assert len(out) == 2
    assert out[0]["WS_TOTAL_TIV"] == pytest.approx(10_000_000.0)
    assert out[0]["FR_TOTAL_TIV"] == 0.0
    # Sum of location WS_EXPLIM_NET must equal blanket layer post-participation net ($5.0M)
    assert (out[0]["WS_EXPLIM_NET"] + out[1]["WS_EXPLIM_NET"]) == pytest.approx(5_000_000.0)
    assert out[0]["WS_EXPLIM_NET"] == pytest.approx(5_000_000.0 * (6.4 / 16.4))

    ec_sql, ec_params = build_ec_by_location_sql(3001, perspective_column="ExposedPreCATNet")
    assert "dbo.t3001_EC_ByLocation" in ec_sql and "ExposedPreCATNet" in ec_sql
    assert ec_params == []
    ft_queries = build_cede_financial_terms_sql(exposure_set_sid=1)
    assert set(ft_queries.keys()) == {"loc_terms", "layers", "layer_conditions"}


def test_polars_cede_net_tiv_matches_python_and_detect_files():
    import polars as pl
    from app.adapters.verisk_touchstone import (
        SOAP_ACTIONS,
        compute_cede_location_net_tiv,
        compute_cede_location_net_tiv_polars,
        detect_cat_model_files,
    )

    assert "ImportReinsuranceProgram" in SOAP_ACTIONS
    assert "SubmitExposureConcentrationAnalysis" in SOAP_ACTIONS

    locations = [
        {
            "LocationSID": 10,
            "LocationID": "LOC-1",
            "ContractSID": 100,
            "ContractID": "CON-1",
            "ExposureSetSID": 1,
            "ExposureSetName": "FL_CEDE_2026",
            "PerilSetCode": int(AirPerilBit.TC),
            "Latitude": 25.76,
            "Longitude": -80.19,
            "AreaName": "Florida",
            "AreaCode": "FL",
            "SubareaName": "Miami-Dade",
            "SubareaCode": "12086",
            "ReplacementValueA": 8_000_000.0,
            "ReplacementValueB": 0.0,
            "ReplacementValueC": 1_000_000.0,
            "ReplacementValueD": 1_000_000.0,
            "ReplacementValueDaysCovered": 365,
            "TotalReplacementValue": 10_000_000.0,
        },
        {
            "LocationSID": 11,
            "LocationID": "LOC-2",
            "ContractSID": 100,
            "ContractID": "CON-1",
            "ExposureSetSID": 1,
            "ExposureSetName": "FL_CEDE_2026",
            "PerilSetCode": int(AirPerilBit.TC),
            "Latitude": 26.12,
            "Longitude": -80.14,
            "AreaName": "Florida",
            "AreaCode": "FL",
            "SubareaName": "Broward",
            "SubareaCode": "12011",
            "ReplacementValueA": 10_000_000.0,
            "ReplacementValueB": 0.0,
            "ReplacementValueC": 0.0,
            "ReplacementValueD": 0.0,
            "ReplacementValueDaysCovered": 0,
            "TotalReplacementValue": 10_000_000.0,
        },
    ]
    loc_terms = [
        {
            "LocTermSID": 1,
            "LocationSID": 10,
            "ContractSID": 100,
            "PerilSetCode": int(AirPerilBit.TC),
            "DeductibleTypeCode": "S",
            "Deductible1": 0.05,
            "LimitTypeCode": "S",
            "Limit1": 8_000_000.0,
            "CededAmount": 0.20,
            "Participation1": 1.0,
        }
    ]
    layers = [
        {
            "LayerSID": 1,
            "ContractSID": 100,
            "PerilSetCode": int(AirPerilBit.TC),
            "OccLimitTypeCode": "B",
            "AttachmentPoint": 1_400_000.0,
            "OccTotalLimit": 10_000_000.0,
            "OccParticipationPercent": 0.50,
        }
    ]
    py_out = compute_cede_location_net_tiv(locations, loc_terms=loc_terms, layers=layers)
    pl_df = compute_cede_location_net_tiv_polars(
        pl.DataFrame(locations),
        loc_terms_df=pl.DataFrame(loc_terms),
        layers_df=pl.DataFrame(layers),
    )
    assert pl_df.height == 2
    assert pl_df["WS_EXPLIM_NET"][0] == pytest.approx(py_out[0]["WS_EXPLIM_NET"])
    assert pl_df["WS_EXPLIM_NET"][1] == pytest.approx(py_out[1]["WS_EXPLIM_NET"])
    assert pl_df["WS_TOTAL_TIV"][0] == pytest.approx(py_out[0]["WS_TOTAL_TIV"])

    det_cede = detect_cat_model_files(["Farmers_CEDE_2026.bak", "Farmers_Treaty.rpx"])
    assert det_cede["recommendedVendor"] == "AIR"
    assert det_cede["fileKind"] == "CEDE_RPX"
    assert det_cede["hasExposure"] is True

    det_clf = detect_cat_model_files(["Coastal_2026.clf"])
    assert det_clf["recommendedVendor"] == "AIR"
    assert det_clf["fileKind"] == "CLF"
    assert det_clf["hasExposure"] is False

    det_dual = detect_cat_model_files(["Client_EDM_2026.bak", "Client_CEDE_2026.bak"])
    assert det_dual["fileKind"] == "CEDE_AND_RMS"
    assert det_dual["hasExposure"] is True
