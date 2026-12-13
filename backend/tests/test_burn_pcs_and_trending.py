"""Tests for PCS event catalog & matching, burn-cost year range, override-loss precedence,
and yearly exposure trending factor extraction + burn calculation."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.engine.burn_cost import (
    YearlyExposureFactorInput,
    compute_yearly_exposure_multipliers,
)
from app.main import app
from app.services.pcs_catalog import (
    MAX_AI_PROMPT_CHARS,
    MAX_AI_ROWS_PER_REQUEST,
    MAX_PCS_MATCH_ROWS,
    PcsEventRecord,
    PcsMatchInputRow,
    load_pcs_catalog,
    load_pcs_catalog_from_file,
    match_pcs_event_deterministic,
    match_pcs_events,
    register_pcs_catalog_loader,
    reset_pcs_ai_rate_limit,
)

client = TestClient(app)


def _prefer_env_openai(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    """Leave Auto-detect with one environment key and no saved SQLite key."""
    for name in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "ROARING_LION_GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
        "ROARING_LION_ANTHROPIC_API_KEY",
        "ROARING_LION_OPENAI_API_KEY",
        "ROARING_LION_AI_PROVIDER",
        "ROARING_LION_AI_MODEL",
        "ROARING_LION_AI_BASE_URL",
        "XAI_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", key)
    from app.services.llm_router import AiSettingsUpdateRequest, save_ai_settings

    save_ai_settings(AiSettingsUpdateRequest(provider="AUTO", model="", api_key="", base_url=""))


def _make_xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


# ── 1. PCS Catalog & Drop-in Loader (JSON / CSV / Custom Hook) ──


def test_pcs_catalog_seeded_and_dropin_json_csv_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    seeded = load_pcs_catalog()
    assert len(seeded) >= 35
    serials = {e.pcs_serial for e in seeded}
    assert "PCS 2258" in serials  # Hurricane Ian
    assert "PCS 1744" in serials  # Hurricane Irma
    assert "PCS 2451" in serials  # Hurricane Milton

    # Drop-in JSON catalog
    json_file = tmp_path / "custom_pcs.json"
    json_file.write_text(
        json.dumps(
            {
                "events": [
                    {
                        "pcsSerial": "PCS 9991",
                        "eventName": "Hurricane CustomTest",
                        "startDate": "2023-09-15",
                        "year": 2023,
                        "peril": "Hurricane / Tropical Storm",
                        "states": ["FL", "GA"],
                        "industryLossM": 8200.0,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded_json = load_pcs_catalog_from_file(json_file)
    assert len(loaded_json) == 1
    assert loaded_json[0].pcs_serial == "PCS 9991"
    assert loaded_json[0].industry_loss_m == 8200.0

    # Drop-in CSV catalog via env var
    csv_file = tmp_path / "custom_pcs.csv"
    csv_file.write_text(
        "pcs_serial,event_name,start_date,year,peril,states,industry_loss_m\n"
        "PCS 9992,Midwest Super Hail,2024-05-12,2024,Severe Convective Storm,TX;OK,4100\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ROARING_LION_PCS_CATALOG_PATH", str(csv_file))
    env_loaded = load_pcs_catalog()
    assert len(env_loaded) == 1
    assert env_loaded[0].pcs_serial == "PCS 9992"
    assert env_loaded[0].states == ["TX", "OK"]

    # Custom DB loader hook
    try:
        register_pcs_catalog_loader(
            lambda: [
                PcsEventRecord(
                    pcs_serial="PCS 8888",
                    event_name="DB Seeded Storm",
                    start_date="2025-08-01",
                    year=2025,
                    peril="Hurricane / Tropical Storm",
                    states=["LA"],
                    industry_loss_m=5000.0,
                )
            ]
        )
        db_loaded = load_pcs_catalog()
        assert len(db_loaded) == 1
        assert db_loaded[0].pcs_serial == "PCS 8888"
    finally:
        register_pcs_catalog_loader(None)


def test_pcs_deterministic_matching_and_endpoints():
    # Exact storm + date + state match
    m_ian = match_pcs_event_deterministic(
        PcsMatchInputRow(
            occurrence_date="2022-09-28",
            year=2022,
            description="Hurricane Ian - SW Florida",
            peril_cause="Windstorm",
            region_peril_key="US-FL-WS",
        )
    )
    assert m_ian is not None
    assert m_ian.pcs_serial == "PCS 2258"
    assert m_ian.event_name == "Hurricane Ian"
    assert m_ian.confidence >= 0.85
    assert m_ian.match_method == "DETERMINISTIC"
    assert m_ian.industry_loss_m == 54500.0
    assert m_ian.rationale

    # Exact PCS serial mentioned in description
    m_serial = match_pcs_event_deterministic(
        PcsMatchInputRow(
            year=2021,
            description="Loss advice under PCS 2117 freeze",
            peril_cause="Winter Storm",
        )
    )
    assert m_serial is not None
    assert m_serial.pcs_serial == "PCS 2117"
    assert m_serial.confidence >= 0.95

    # Unrelated attritional fire loss in a year with no matching event should not force a false match
    m_none = match_pcs_event_deterministic(
        PcsMatchInputRow(
            occurrence_date="2015-03-04",
            year=2015,
            description="Single Warehouse Pipe Burst",
            peril_cause="Water Damage",
        )
    )
    assert m_none is None

    # API endpoints: GET /api/pcs/events and POST /api/pcs/match
    r_list = client.get("/api/pcs/events", params={"year": 2024})
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["catalogSize"] >= 35
    assert any(ev["pcsSerial"] == "PCS 2451" for ev in body["events"])

    r_match = client.post(
        "/api/pcs/match",
        json={
            "useAi": False,
            "rows": [
                {
                    "occurrenceDate": "2024-10-10",
                    "year": 2024,
                    "description": "Hurricane Milton Tampa Bay",
                    "perilCause": "Windstorm",
                    "regionPerilKey": "US-FL-WS",
                },
                {
                    "occurrenceDate": "2017-08-26",
                    "year": 2017,
                    "description": "Harvey Houston Flood & Wind",
                    "perilCause": "Hurricane",
                    "regionPerilKey": "US-TX-WS",
                },
            ],
        },
    )
    assert r_match.status_code == 200
    m_body = r_match.json()
    assert m_body["provider"] == "DETERMINISTIC"
    assert m_body["matches"][0]["pcsSerial"] == "PCS 2451"
    assert m_body["matches"][1]["pcsSerial"] == "PCS 1742"


def test_pcs_ai_matching_when_key_configured_and_fallback_on_error(monkeypatch: pytest.MonkeyPatch):
    reset_pcs_ai_rate_limit()
    _prefer_env_openai(monkeypatch, "test-key-123")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "matches": [
                                {
                                    "index": 0,
                                    "pcsSerial": "PCS 2258",
                                    "confidence": 0.97,
                                    "rationale": "AI matched SW Florida Sept 2022 hurricane to Hurricane Ian",
                                }
                            ]
                        }
                    )
                }
            }
        ]
    }
    rows = [
        PcsMatchInputRow(
            occurrence_date="2022-09-29",
            year=2022,
            description="SW FL Cat 4 Landfall",
            peril_cause="Windstorm",
        )
    ]

    with patch("app.services.llm_router.httpx.post", return_value=mock_resp):
        res = match_pcs_events(rows, use_ai=True)
    assert res.provider == "OPENAI"
    assert res.matches[0] is not None
    assert res.matches[0].pcs_serial == "PCS 2258"
    assert res.matches[0].match_method == "AI"
    assert res.matches[0].confidence == pytest.approx(0.97)

    # On API error, falls back cleanly to deterministic matcher
    with patch("app.services.llm_router.httpx.post", side_effect=RuntimeError("timeout")):
        res_fb = match_pcs_events(
            [
                PcsMatchInputRow(
                    occurrence_date="2022-09-28",
                    year=2022,
                    description="Hurricane Ian FL",
                    peril_cause="Windstorm",
                )
            ],
            use_ai=True,
        )
    assert res_fb.provider == "DETERMINISTIC"
    assert res_fb.matches[0] is not None
    assert res_fb.matches[0].pcs_serial == "PCS 2258"
    assert res_fb.matches[0].match_method == "DETERMINISTIC"


def test_pcs_match_request_bounds_and_ai_payload_capping(monkeypatch: pytest.MonkeyPatch):
    reset_pcs_ai_rate_limit()
    _prefer_env_openai(monkeypatch, "test-key-bounds")

    # 1. Oversized rows list (> MAX_PCS_MATCH_ROWS) rejected with 422
    too_many_rows = [{"year": 2022, "description": f"Loss {i}"} for i in range(MAX_PCS_MATCH_ROWS + 1)]
    r_rows = client.post("/api/pcs/match", json={"rows": too_many_rows, "useAi": True})
    assert r_rows.status_code == 422

    # 2. Oversized free-text fields rejected with 422
    r_desc = client.post(
        "/api/pcs/match",
        json={"rows": [{"year": 2022, "description": "x" * 251}], "useAi": True},
    )
    assert r_desc.status_code == 422
    r_peril = client.post(
        "/api/pcs/match",
        json={"rows": [{"year": 2022, "description": "Storm", "perilCause": "w" * 121}], "useAi": True},
    )
    assert r_peril.status_code == 422
    r_state = client.post(
        "/api/pcs/match",
        json={"rows": [{"year": 2022, "description": "Storm", "state": "S" * 65}], "useAi": True},
    )
    assert r_state.status_code == 422

    # 3. High-confidence deterministic rows skip the LLM; ambiguous rows are capped at MAX_AI_ROWS_PER_REQUEST & MAX_AI_PROMPT_CHARS
    captured_prompts: list[str] = []

    def _fake_post(url: str, *, headers: dict, json: dict, timeout: float):  # noqa: A002
        captured_prompts.append(json["messages"][1]["content"])
        m = MagicMock()
        m.status_code = 200
        m.raise_for_status.return_value = None
        m.json.return_value = {"choices": [{"message": {"content": '{"matches": []}'}}]}
        return m

    mixed_rows = [
        # High-confidence deterministic match -> must NOT be sent to LLM
        {
            "occurrenceDate": "2022-09-28",
            "year": 2022,
            "description": "Hurricane Ian - SW Florida",
            "perilCause": "Windstorm",
            "regionPerilKey": "US-FL-WS",
        },
        # 80 ambiguous rows with long descriptions (240 chars each) -> capped at <= MAX_AI_ROWS_PER_REQUEST and <= MAX_AI_PROMPT_CHARS
        *[
            {
                "year": 2022,
                "description": f"Ambiguous storm loss #{i} " + ("detail " * 30),
                "perilCause": "Windstorm",
            }
            for i in range(80)
        ],
    ]

    with patch("app.services.llm_router.httpx.post", side_effect=_fake_post):
        r_ok = client.post("/api/pcs/match", json={"rows": mixed_rows, "useAi": True})
    assert r_ok.status_code == 200
    assert len(captured_prompts) == 1
    sent = json.loads(captured_prompts[0])
    assert len(captured_prompts[0]) <= MAX_AI_PROMPT_CHARS
    assert len(sent["losses"]) <= MAX_AI_ROWS_PER_REQUEST
    # Index 0 (high-confidence Hurricane Ian) must NOT be in the LLM payload
    assert all(item["index"] != 0 for item in sent["losses"])
    # Descriptions forwarded to LLM are truncated to <= 160 chars
    assert all(len(item["description"]) <= 160 for item in sent["losses"])
    # High-confidence row 0 still returned its deterministic match
    assert r_ok.json()["matches"][0]["pcsSerial"] == "PCS 2258"
    assert r_ok.json()["matches"][0]["matchMethod"] == "DETERMINISTIC"

    # 4. In-memory rate limit falls back gracefully to deterministic matching when exhausted
    monkeypatch.setattr("app.services.pcs_catalog.AI_RATE_LIMIT_MAX_CALLS", 1)
    reset_pcs_ai_rate_limit()
    ambiguous_single = [{"year": 2022, "description": "Unlabelled Gulf Storm", "perilCause": "Windstorm"}]
    with patch("app.services.llm_router.httpx.post", side_effect=_fake_post) as mock_post:
        r1 = client.post("/api/pcs/match", json={"rows": ambiguous_single, "useAi": True})
        r2 = client.post("/api/pcs/match", json={"rows": ambiguous_single, "useAi": True})
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert mock_post.call_count == 1
    assert r2.json()["provider"] == "DETERMINISTIC"
    reset_pcs_ai_rate_limit()


# ── 2. Adjustable Burn-Cost Year Range & 3. Override-Loss Precedence ──


def test_burn_cost_year_range_and_override_loss_precedence():
    history = [
        {
            "year": 2017,
            "eventName": "Hurricane Irma",
            "occurrenceDatetime": "2017-09-10T12:00:00Z",
            "regionPerilKey": "US-FL-WS",
            "groundUpLoss": 120.0,
        },
        {
            "year": 2022,
            "eventName": "Hurricane Ian",
            "occurrenceDatetime": "2022-09-28T12:00:00Z",
            "regionPerilKey": "US-FL-WS",
            "groundUpLoss": 140.0,
        },
    ]

    # Exact 6-year window (2017-2022)
    r_narrow = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2017,
            "endYear": 2022,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": history,
        },
    )
    assert r_narrow.status_code == 200
    narrow = r_narrow.json()
    assert narrow["numYears"] == 6
    assert narrow["averageAnnualBurnM"] > 0

    # Wider 10-year window (2015-2024) dilutes annual average by 6/10
    r_wide = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2015,
            "endYear": 2024,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": history,
        },
    )
    assert r_wide.status_code == 200
    wide = r_wide.json()
    assert wide["numYears"] == 10
    assert wide["averageAnnualBurnM"] == pytest.approx(narrow["averageAnnualBurnM"] * 0.6, rel=1e-3)

    # Override-loss precedence: override 2022 Ian from 140M -> 0M, and 2017 Irma from 120M -> 0M => zero burn
    history_zero_override = [
        {**history[0], "overrideLoss": 0.0},
        {**history[1], "overrideLoss": 0.0},
    ]
    r_zero = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2017,
            "endYear": 2022,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": history_zero_override,
        },
    )
    assert r_zero.status_code == 200
    zero_body = r_zero.json()
    assert zero_body["averageAnnualBurnM"] == 0.0
    yr_2022 = next(r for r in zero_body["yearlyRows"] if r["year"] == 2022)
    assert yr_2022["rawGroundUp"] == 0.0

    # Override-loss precedence: override 2022 Ian from 140M -> 200M increases raw & trended GU
    history_higher_override = [
        history[0],
        {**history[1], "overrideLoss": 200.0},
    ]
    r_hi = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2017,
            "endYear": 2022,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": history_higher_override,
        },
    )
    assert r_hi.status_code == 200
    hi_body = r_hi.json()
    yr_2022_hi = next(r for r in hi_body["yearlyRows"] if r["year"] == 2022)
    assert yr_2022_hi["rawGroundUp"] == pytest.approx(200.0)
    assert hi_body["averageAnnualBurnM"] >= narrow["averageAnnualBurnM"]


# ── 4. Yearly Exposure Trending Factors Extraction + Burn Calculation ──


def test_exposure_history_extraction_excel_vertical_and_transposed_plus_pcs_mapping():
    # Vertical sheet + claims sheet (bare dollars vs $M/$B scaling preserved!)
    xlsx_bytes = _make_xlsx(
        {
            "Loss Run": [
                ["Date of Loss", "Event Name", "Peril", "Incurred ($M)"],
                ["2022-09-28", "Hurricane Ian FL", "Windstorm", 85.0],
                ["2017-09-10", "Hurricane Irma FL", "Windstorm", 60.0],
            ],
            "Exposure History": [
                ["Calendar Year", "Policy Count", "Gross Written Premium ($M)", "TIV ($B)"],
                [2017, 30000, 75.0, 12.0],
                [2022, 45000, 120.0, 18.0],
                [2024, 60000, 150.0, 24.0],
            ],
        }
    )

    r = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "submission_with_exposure.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"programme_id": "prog-farmers-us-27"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["errors"] == []
    # Claims should NOT include exposure table rows
    assert len(body["claims"]) == 2
    # Extracted claims should arrive pre-mapped with PCS matches
    ian_claim = next(c for c in body["claims"] if "Ian" in c["description"])
    assert ian_claim["pcsMatch"] is not None
    assert ian_claim["pcsMatch"]["pcsSerial"] == "PCS 2258"

    # Exposure history extracted accurately ($B -> $M = *1000, Policy Count kept raw)
    exp = body["exposureHistory"]
    assert len(exp) == 3
    by_yr = {row["year"]: row for row in exp}
    assert by_yr[2017]["policyCount"] == pytest.approx(30000.0)
    assert by_yr[2017]["premiumM"] == pytest.approx(75.0)
    assert by_yr[2017]["tivM"] == pytest.approx(12000.0)
    assert by_yr[2024]["tivM"] == pytest.approx(24000.0)

    # Transposed exposure table (years across columns) with raw dollar premium
    transposed_xlsx = _make_xlsx(
        {
            "Trending": [
                ["Metric", 2021, 2022, 2023],
                ["Policies in Force", 20000, 25000, 30000],
                ["Written Premium ($)", 50_000_000, 62_500_000, 75_000_000],
                ["TIV ($M)", 10000, 12500, 15000],
            ]
        }
    )
    r_tr = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "transposed_exposure.xlsx",
                transposed_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r_tr.status_code == 200, r_tr.text
    tr_exp = {row["year"]: row for row in r_tr.json()["exposureHistory"]}
    assert set(tr_exp.keys()) == {2021, 2022, 2023}
    assert tr_exp[2021]["policyCount"] == pytest.approx(20000.0)
    assert tr_exp[2021]["premiumM"] == pytest.approx(50.0)  # bare dollars -> $50M
    assert tr_exp[2023]["tivM"] == pytest.approx(15000.0)


def test_yearly_exposure_multipliers_and_burn_cost_application():
    factors = [
        YearlyExposureFactorInput(year=2020, policy_count=20000, premium_m=50.0, tiv_m=10000.0, custom_factor=1.8),
        YearlyExposureFactorInput(year=2022, policy_count=30000, premium_m=80.0, tiv_m=15000.0, custom_factor=1.2),
        YearlyExposureFactorInput(year=2024, policy_count=40000, premium_m=100.0, tiv_m=20000.0, custom_factor=1.0),
    ]

    tiv_m = compute_yearly_exposure_multipliers(factors, "TIV", reference_year=2024)
    assert tiv_m[2020] == pytest.approx(2.0)
    assert tiv_m[2022] == pytest.approx(20000.0 / 15000.0, rel=1e-4)
    assert tiv_m[2024] == pytest.approx(1.0)

    prem_m = compute_yearly_exposure_multipliers(factors, "PREMIUM", reference_year=2024)
    assert prem_m[2020] == pytest.approx(2.0)
    assert prem_m[2022] == pytest.approx(1.25)

    pol_m = compute_yearly_exposure_multipliers(factors, "POLICY_COUNT", reference_year=2024)
    assert pol_m[2020] == pytest.approx(2.0)

    custom_m = compute_yearly_exposure_multipliers(factors, "CUSTOM")
    assert custom_m[2020] == pytest.approx(1.8)
    assert custom_m[2022] == pytest.approx(1.2)

    # Apply TIV exposure trending inside /api/burn-cost/evaluate with 0% severity trend
    r_bc = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2020,
            "endYear": 2024,
            "annualSeverityTrend": 0.0,
            "exposureTrendBasis": "TIV",
            "trendReferenceYear": 2024,
            "yearlyExposureFactors": [f.model_dump(by_alias=True) for f in factors],
            "customOwnHistory": [
                {
                    "year": 2020,
                    "eventName": "Hurricane Sally",
                    "occurrenceDatetime": "2020-09-16T12:00:00Z",
                    "regionPerilKey": "US-FL-WS",
                    "groundUpLoss": 60.0,
                }
            ],
        },
    )
    assert r_bc.status_code == 200, r_bc.text
    bc = r_bc.json()
    yr_2020 = next(r for r in bc["yearlyRows"] if r["year"] == 2020)
    assert yr_2020["exposureFactor"] == pytest.approx(2.0)
    assert yr_2020["rawGroundUp"] == pytest.approx(60.0)
    assert yr_2020["trendedGroundUp"] == pytest.approx(120.0)


# ── Bugbot Regression Tests (1-5 Backend) ──


def test_bugbot_oversized_excel_claim_fields_do_not_crash_pcs_enrichment():
    long_desc = "Hurricane Ian - SW Florida coastal surge & wind damage " + ("narrative detail " * 25)
    long_peril = "Hurricane / Tropical Storm / Coastal Windstorm " + ("extra peril notes " * 10)
    assert len(long_desc) > 250
    assert len(long_peril) > 120

    xlsx_bytes = _make_xlsx(
        {
            "Loss Run": [
                ["Date of Loss", "Description", "Cause of Loss", "Incurred ($M)"],
                ["2022-09-28", long_desc, long_peril, 85.0],
            ]
        }
    )
    r = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "long_fields.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"programme_id": "prog-farmers-us-27"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["errors"] == []
    assert len(body["claims"]) == 1
    assert body["claims"][0]["pcsMatch"] is not None
    assert body["claims"][0]["pcsMatch"]["pcsSerial"] == "PCS 2258"


def test_bugbot_claims_table_with_tiv_not_misread_as_yearly_exposure():
    xlsx_bytes = _make_xlsx(
        {
            "Claims": [
                ["Year", "Claim No", "Event Name", "Incurred ($M)", "TIV ($M)", "Premium ($M)"],
                [2022, "CLM-1", "Hurricane Ian", 85.0, 250.0, 1.2],
                [2024, "CLM-2", "Hurricane Milton", 64.0, 190.0, 0.9],
            ]
        }
    )
    r = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "claims_with_tiv.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["claims"]) == 2
    assert body["exposureHistory"] == []


def test_bugbot_narrative_claim_line_with_tiv_preserved_while_exposure_summary_skipped():
    txt = (
        "2022: Policies 45,200, Written Premium $112.5M, TIV $18.4B\n"
        "2022-09-28 Hurricane Ian FL (TIV $18.4B) Incurred Loss $85.5M\n"
    ).encode("utf-8")
    r = client.post(
        "/api/intake/claims/extract",
        files={"file": ("memo.txt", txt, "text/plain")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["claims"]) == 1
    assert body["claims"][0]["amountM"] == pytest.approx(85.5)
    assert "Ian" in body["claims"][0]["description"]
    assert len(body["exposureHistory"]) == 1
    assert body["exposureHistory"][0]["year"] == 2022
    assert body["exposureHistory"][0]["tivM"] == pytest.approx(18400.0)


def test_bugbot_excel_date_and_iso_year_cells_parsed_in_exposure_table():
    from datetime import date, datetime

    xlsx_bytes = _make_xlsx(
        {
            "Exposure": [
                ["Year", "Policy Count", "Premium ($M)", "TIV ($M)"],
                [datetime(2021, 1, 1, 0, 0), 22000, 60.0, 11000.0],
                [date(2022, 6, 1), 26000, 72.0, 13500.0],
                ["2023-01-01", 31000, 85.0, 16000.0],
            ]
        }
    )
    r = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "date_years.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r.status_code == 200, r.text
    years = [row["year"] for row in r.json()["exposureHistory"]]
    assert years == [2021, 2022, 2023]


def test_bugbot_zero_custom_factor_does_not_reject_burn_request():
    r_bc = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2020,
            "endYear": 2022,
            "annualSeverityTrend": 0.0,
            "exposureTrendBasis": "TIV",
            "trendReferenceYear": 2022,
            "yearlyExposureFactors": [
                {"year": 2020, "tivM": 10000.0, "customFactor": 0},
                {"year": 2022, "tivM": 20000.0, "customFactor": 0},
            ],
            "customOwnHistory": [
                {
                    "year": 2020,
                    "eventName": "Hurricane Sally",
                    "occurrenceDatetime": "2020-09-16T12:00:00Z",
                    "regionPerilKey": "US-FL-WS",
                    "groundUpLoss": 50.0,
                }
            ],
        },
    )
    assert r_bc.status_code == 200, r_bc.text
    yr_2020 = next(r for r in r_bc.json()["yearlyRows"] if r["year"] == 2020)
    assert yr_2020["exposureFactor"] == pytest.approx(2.0)


def test_bugbot_cat_tiv_and_premium_paid_lines_not_parsed_as_claims():
    txt = (
        "2023 CAT TIV $5B, Premium paid $40M\n"
        "2024 Windstorm TIV $6.2B, Written Premium $48M\n"
    ).encode("utf-8")
    r = client.post(
        "/api/intake/claims/extract",
        files={"file": ("exposure_summary.txt", txt, "text/plain")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["claims"] == []
    assert len(body["exposureHistory"]) == 2
    by_yr = {row["year"]: row for row in body["exposureHistory"]}
    assert by_yr[2023]["tivM"] == pytest.approx(5000.0)
    assert by_yr[2024]["tivM"] == pytest.approx(6200.0)


def test_bugbot_exposure_table_with_generic_state_notes_name_id_columns_preserved():
    xlsx_bytes = _make_xlsx(
        {
            "Yearly Exposure": [
                ["ID", "Year", "State", "Name", "TIV ($M)", "Premium ($M)", "Notes"],
                [1, 2021, "FL", "Homeowners", 10000, 55.0, "Baseline"],
                [2, 2022, "FL", "Homeowners", 12500, 68.5, "Rate increase"],
                [3, 2023, "FL", "Homeowners", 15000, 82.0, "Current"],
            ]
        }
    )
    r = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "exposure_with_notes.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["claims"] == []
    assert [row["year"] for row in body["exposureHistory"]] == [2021, 2022, 2023]
    by_yr = {row["year"]: row for row in body["exposureHistory"]}
    assert by_yr[2022]["tivM"] == pytest.approx(12500.0)
    assert by_yr[2022]["premiumM"] == pytest.approx(68.5)


def test_bugbot_exposure_table_with_peril_column_preserved():
    xlsx_bytes = _make_xlsx(
        {
            "Peril Exposure": [
                ["Year", "Peril", "TIV ($M)", "Premium ($M)"],
                [2022, "Windstorm", 14000, 72.0],
                [2023, "Windstorm", 16500, 86.0],
                [2024, "Windstorm", 19000, 98.0],
            ]
        }
    )
    r = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "peril_exposure.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["claims"] == []
    assert [row["year"] for row in body["exposureHistory"]] == [2022, 2023, 2024]
    assert body["exposureHistory"][0]["tivM"] == pytest.approx(14000.0)


def test_exposure_ai_extraction_rate_limit_and_snippet_cap(monkeypatch: pytest.MonkeyPatch):
    from app.services.intake_parsers import (
        EXPOSURE_AI_MAX_SNIPPET_CHARS,
        _extract_exposure_with_ai,
        reset_exposure_ai_rate_limit,
    )

    _prefer_env_openai(monkeypatch, "test-exp-key")
    monkeypatch.setattr("app.services.intake_parsers.EXPOSURE_AI_RATE_LIMIT_MAX_CALLS", 1)
    reset_exposure_ai_rate_limit()

    captured: list[tuple[str, float]] = []

    def _fake_post(url: str, *, headers: dict, json: dict, timeout: float):  # noqa: A002
        captured.append((json["messages"][1]["content"], timeout))
        m = MagicMock()
        m.status_code = 200
        m.raise_for_status.return_value = None
        m.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '{"exposureHistory": [{"year": 2023, "tivM": 15000.0, "premiumM": 80.0}]}'
                    }
                }
            ]
        }
        return m

    huge_text = "Portfolio TIV exposure summary: " + ("x" * 20_000)
    with patch("app.services.llm_router.httpx.post", side_effect=_fake_post) as mock_post:
        first = _extract_exposure_with_ai(huge_text, filename="memo.txt")
        second = _extract_exposure_with_ai(huge_text, filename="memo.txt")

    assert mock_post.call_count == 1
    sent = json.loads(captured[0][0])
    assert len(sent["text"]) <= EXPOSURE_AI_MAX_SNIPPET_CHARS
    sent_timeout = captured[0][1]
    assert isinstance(sent_timeout, httpx.Timeout)
    assert sent_timeout.read is None
    assert sent_timeout.connect == 30.0
    assert sent_timeout.write == 60.0
    assert len(first) == 1
    assert first[0].year == 2023
    assert second == []
    reset_exposure_ai_rate_limit()


def test_exposure_ai_parses_grok_wrapped_json_and_falls_back(monkeypatch: pytest.MonkeyPatch):
    from app.services.intake_parsers import _extract_exposure_with_ai, reset_exposure_ai_rate_limit

    _prefer_env_openai(monkeypatch, "test-grok-key")
    reset_exposure_ai_rate_limit()
    monkeypatch.setattr("app.services.intake_parsers.EXPOSURE_AI_RATE_LIMIT_MAX_CALLS", 8)
    answers = [
        (
            {
                "answer": 'Note {see appendix}.\n{"exposureHistory": [{"year": 2021, "premiumM": "4.5"}]}',
            },
            "GROK",
            "grok-4",
        ),
        ({"exposure_history": [{"year": 2019, "tiv_m": 12}]}, "GROK", "grok-4"),
        ({"answer": "I could not find a yearly table."}, "GROK", "grok-4"),
        (None, "GROK", "grok-4"),
    ]

    def _fake(**_kwargs):
        return answers.pop(0)

    monkeypatch.setattr("app.services.llm_router.complete_json_agnostic", _fake)
    text = "Historical TIV and premium exposure."
    wrapped = _extract_exposure_with_ai(text, filename="wrapped.txt")
    snake = _extract_exposure_with_ai(text, filename="snake.txt")
    prose = _extract_exposure_with_ai(text, filename="prose.txt")
    empty = _extract_exposure_with_ai(text, filename="empty.txt")

    def _boom(**_kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr("app.services.llm_router.complete_json_agnostic", _boom)
    failed = _extract_exposure_with_ai(text, filename="failed.txt")

    assert len(wrapped) == 1
    assert wrapped[0].year == 2021
    assert wrapped[0].premium_m == pytest.approx(4.5)
    assert len(snake) == 1
    assert snake[0].year == 2019
    assert snake[0].tiv_m == pytest.approx(12.0)
    assert prose == []
    assert empty == []
    assert failed == []
    reset_exposure_ai_rate_limit()


def test_claims_and_exposure_ai_parses_grok_and_keeps_unlimited_read(monkeypatch: pytest.MonkeyPatch):
    from app.services.intake_parsers import _extract_claims_and_exposure_with_ai

    _prefer_env_openai(monkeypatch, "test-claims-key")
    seen: dict[str, object] = {}

    def _fake(**kwargs):
        seen.update(kwargs)
        return (
            {
                "answer": 'Note {see appendix}.\n{"claims": [{"year": 2024, "eventName": "Hurricane Helene", "amountM": "40.0"}], "exposure_history": [{"year": 2023, "tiv_m": "12", "premiumM": 4.5}]}',
            },
            "GROK",
            "grok-4",
        )

    monkeypatch.setattr("app.services.llm_router.complete_json_agnostic", _fake)
    claims, exposures, error = _extract_claims_and_exposure_with_ai(
        "Please read the loss exhibit and the TIV table.",
        filename="Company Update.pdf",
    )
    assert error == ""
    assert seen.get("read_timeout_s") in (None, 0)
    assert len(claims) == 1
    assert claims[0].description == "Hurricane Helene"
    assert claims[0].amount_m == pytest.approx(40.0)
    assert len(exposures) == 1
    assert exposures[0].year == 2023
    assert exposures[0].tiv_m == pytest.approx(12.0)
    assert exposures[0].premium_m == pytest.approx(4.5)



