"""Tests for HTML Deal Tear-Sheet Model YoY EP section and formula-driven Excel (.xlsx) Tear-Sheet export."""

from __future__ import annotations

import io

import openpyxl
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create_deal(name: str, year: int, limit: float = 50.0, attachment: float = 60.0) -> dict:
    res = client.post(
        "/api/contracts",
        json={
            "cedentName": "Excel Tearsheet Mutual",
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


def test_html_and_formula_driven_excel_tearsheet_include_high_to_low_yoy_ep():
    prior = _create_deal("Excel Tower 2026", 2026, limit=45.0, attachment=55.0)
    current = _create_deal("Excel Tower 2027", 2027, limit=50.0, attachment=60.0)
    prior_id = prior["programmeId"]
    cur_id = current["programmeId"]

    try:
        link_res = client.post(
            f"/api/contracts/{cur_id}/link-prior",
            json={"priorContractId": prior_id, "expectedVersion": current.get("version", 1)},
        )
        assert link_res.status_code == 200, link_res.text

        # 1. HTML Tear-Sheet includes Model Comparison YoY EP (high-to-low) + Excel download link
        html_res = client.get(f"/api/exports/programme-tearsheet/{cur_id}")
        assert html_res.status_code == 200, html_res.text
        html_body = html_res.text
        assert "Model Comparison" in html_body
        assert f"/api/exports/programme-tearsheet/{cur_id}/excel" in html_body
        yoy_html = html_body[html_body.index("Model Comparison") :]
        assert yoy_html.index(">10,000 yr<") < yoy_html.index(">5 yr<")

        # 2. Excel Tear-Sheet returns valid .xlsx workbook with live formulas across all tabs
        xls_res = client.get(f"/api/exports/programme-tearsheet/{cur_id}/excel")
        assert xls_res.status_code == 200, xls_res.text
        assert "spreadsheetml.sheet" in xls_res.headers.get("content-type", "")
        assert ".xlsx" in xls_res.headers.get("content-disposition", "")

        wb = openpyxl.load_workbook(io.BytesIO(xls_res.content), data_only=False)
        assert wb.sheetnames == [
            "Executive Summary",
            "Layer Structure",
            "Experience Mix",
            "Marginal & RoC",
            "Model EP YoY (Unadj)",
            "Model EP YoY (Adj)",
        ]

        # Collect formulas per tab to guarantee transparency across the workbook
        def _formulas_in(sheet_name: str) -> list[str]:
            ws = wb[sheet_name]
            out: list[str] = []
            for row in ws.iter_rows(values_only=True):
                for v in row:
                    if isinstance(v, str) and v.startswith("="):
                        out.append(v)
            return out

        exec_formulas = _formulas_in("Executive Summary")
        layer_formulas = _formulas_in("Layer Structure")
        marg_formulas = _formulas_in("Marginal & RoC")
        yoy_u_formulas = _formulas_in("Model EP YoY (Unadj)")
        yoy_a_formulas = _formulas_in("Model EP YoY (Adj)")

        assert any("'Layer Structure'!" in f or "'Marginal & RoC'!" in f for f in exec_formulas)
        assert any("SUM(" in f for f in layer_formulas)
        assert any("IF(" in f for f in layer_formulas)
        assert any("*10000" in f for f in marg_formulas)  # Δ RoC bps formula
        assert any("1/A" in f for f in yoy_u_formulas)  # Exceedance probability = 1 / RP
        assert len(yoy_u_formulas) >= 20
        assert len(yoy_a_formulas) >= 20

        # Verify Model EP YoY (Unadj) All-Perils table orders return periods High -> Low (10000 before 5)
        ws_u = wb["Model EP YoY (Unadj)"]
        col_a = [ws_u.cell(row=r, column=1).value for r in range(1, 30)]
        rp_nums: list[float] = []
        started = False
        for v in col_a:
            if isinstance(v, (int, float)) and v >= 5:
                started = True
                rp_nums.append(float(v))
            elif started:
                break
        assert rp_nums[0] == 10000.0
        assert rp_nums[-1] == 5.0
        assert rp_nums == sorted(rp_nums, reverse=True)

        # Verify Deployed Collateral appears at most once in Marginal & RoC (never repeated per RP)
        ws_m = wb["Marginal & RoC"]
        coll_cells = [
            v
            for row in ws_m.iter_rows(values_only=True)
            for v in row
            if v == "Deployed Collateral"
        ]
        assert len(coll_cells) <= 1

        # Verify Layer Structure includes Status & In Rollup columns, and Executive Summary omits programme-level Written/Signed Line
        ws_l = wb["Layer Structure"]
        layer_hdr_vals = [v for row in ws_l.iter_rows(max_row=10, values_only=True) for v in row if isinstance(v, str)]
        assert "Status" in layer_hdr_vals
        assert "In Rollup" in layer_hdr_vals

        ws_e = wb["Executive Summary"]
        exec_labels = [v for row in ws_e.iter_rows(max_row=20, values_only=True) for v in row if isinstance(v, str)]
        assert "Written Line" not in exec_labels
        assert "Signed Line" not in exec_labels
    finally:
        client.delete(f"/api/contracts/{cur_id}", params={"purgeCompletely": True, "forceBound": True})
        client.delete(f"/api/contracts/{prior_id}", params={"purgeCompletely": True, "forceBound": True})


def test_quoted_estimated_line_deal_analytics_and_excel_rp_override_no_double_count():
    from app.db.database import get_session
    from app.db.models import LayerPerilElFitRecord
    from app.services.deal_analytics_cache import clear_deal_analytics_cache

    clear_deal_analytics_cache()
    res = client.post(
        "/api/contracts",
        json={
            "cedentName": "Quoted Est Line Mutual",
            "programmeName": "Quoted Est Line Wind XL",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "UW",
            "broker": "Broker A",
            "status": "QUOTED",
            "structure": "OCC_XL",
            "limit": 40.0,
            "attachment": 60.0,
            "depositPremium": 8.0,
            "signedLine": None,
            "estimatedSignedLine": 0.1,
            "writtenLine": 0.1,
            "simSetId": "sim-synth-cat-v1-100k",
            "perils": ["WS"],
            "regionPerils": ["US-FL-WS"],
        },
    )
    assert res.status_code == 200, res.text
    deal = res.json()
    pid = deal["programmeId"]
    layer_id = next(
        n["nodeId"] for n in deal["graph"]["nodes"] if n["nodeType"] in {"OCC_XL", "AGG_XL", "QUOTA_SHARE"}
    )

    try:
        # 1. Quoted deal with signedLine=0.0 and estimatedSignedLine=0.1 must NOT zero out on any surface
        #    (DAG evaluate, Deal Analytics, Optimizer layers, Portfolio Slice Rollup, and Excel Tear-Sheet).
        da0 = client.get(f"/api/programmes/{pid}/deal-analytics").json()
        base_full_el = float(da0["views"]["ADJUSTED"]["programmeFull"]["expectedLoss"])
        base_line_el = float(da0["views"]["ADJUSTED"]["programmeLine"]["expectedLoss"])
        assert base_full_el > 0.01
        assert abs(base_line_el - base_full_el * 0.1) < 1e-3

        dag0 = client.post(f"/api/programmes/{pid}/evaluate").json()
        px_node = next(n for n in dag0["views"]["ADJUSTED"] if n["nodeId"].startswith("px-"))
        assert abs(float(px_node["pricing"]["signedLine"]) - 0.1) < 1e-6
        assert abs(float(px_node["pricing"]["expectedLoss"]) - base_line_el) < 1e-3

        slice0 = client.post(
            "/api/portfolio/rollup/slice",
            json={"portfolioName": "Quoted Est Line Slice", "programmeIds": [pid], "view": "ADJUSTED", "totalCapital": 100.0},
        )
        assert slice0.status_code == 200, slice0.text
        slice0_body = slice0.json()
        assert abs(float(slice0_body["grossPremium"]) - 0.8) < 1e-4
        assert abs(float(slice0_body["expectedLoss"]) - base_line_el) < 1e-3
        assert len(slice0_body["layerAllocations"]) == 1
        assert abs(float(slice0_body["layerAllocations"][0]["signedLine"]) - 0.1) < 1e-6
        assert abs(float(slice0_body["layerAllocations"][0]["limit"]) - 4.0) < 1e-4

        opt_rows = [
            r
            for r in client.get("/api/optimizer/layers", params={"includedStatuses": ["QUOTED", "BOUND"]}).json()
            if r.get("programmeId") == pid
        ]
        assert len(opt_rows) == 1
        assert abs(float(opt_rows[0]["currentShare"]) - 0.1) < 1e-6
        assert abs(float(opt_rows[0]["el1xM"]) * 0.1 - base_line_el) < 1e-3

        # 2. Save parent WS (100% Adjusted), child US-FL-WS (100% Burn = FL base + 2.0),
        #    plus an incomplete leftover parent EQ row (50% weight -> Active? = "NO")
        el_rows = client.get(f"/api/programmes/{pid}/layer-peril-el").json()
        lrow = next(r for r in el_rows if r["layerId"] == layer_id)
        ws_adj = float(lrow.get("byPeril", {}).get("WS", base_full_el))
        fl_adj = float(lrow.get("byRegionPeril", {}).get("US-FL-WS", ws_adj))

        put_res = client.put(
            f"/api/programmes/{pid}/peril-el-fits",
            json={
                "fits": [
                    {
                        "layerId": layer_id,
                        "peril": "WS",
                        "unadjustedEl100M": ws_adj,
                        "catModelEl100M": ws_adj,
                        "unadjustedWeight": 0.0,
                        "catModelWeight": 1.0,
                        "histBurnWeight": 0.0,
                        "paretoWeight": 0.0,
                    },
                    {
                        "layerId": layer_id,
                        "peril": "US-FL-WS",
                        "unadjustedEl100M": fl_adj,
                        "catModelEl100M": fl_adj,
                        "histBurnEl100M": round(fl_adj + 2.0, 4),
                        "unadjustedWeight": 0.0,
                        "catModelWeight": 0.0,
                        "histBurnWeight": 1.0,
                        "paretoWeight": 0.0,
                    },
                    {
                        "layerId": layer_id,
                        "peril": "EQ",
                        "unadjustedEl100M": 0.5,
                        "catModelEl100M": 0.5,
                        "unadjustedWeight": 0.0,
                        "catModelWeight": 0.5,
                        "histBurnWeight": 0.0,
                        "paretoWeight": 0.0,
                    },
                ]
            },
        )
        assert put_res.status_code == 200, put_res.text

        da1 = client.get(f"/api/programmes/{pid}/deal-analytics").json()
        shifted_full_el = float(da1["views"]["ADJUSTED"]["programmeFull"]["expectedLoss"])
        shifted_line_el = float(da1["views"]["ADJUSTED"]["programmeLine"]["expectedLoss"])
        assert abs(shifted_full_el - (base_full_el + 2.0)) < 0.05
        assert abs(shifted_line_el - (base_line_el + 0.2)) < 0.01

        slice1 = client.post(
            "/api/portfolio/rollup/slice",
            json={"portfolioName": "Quoted Est Line Shifted Slice", "programmeIds": [pid], "view": "ADJUSTED", "totalCapital": 100.0},
        ).json()
        assert abs(float(slice1["expectedLoss"]) - shifted_line_el) < 1e-3

        # 3. Excel Experience Mix tab must mark parent WS with RP OVERRIDE, mark incomplete EQ with NO,
        #    and total Base, Blended, and Delta strictly with SUMIF(..., "YES", ...) so neither WS nor incomplete EQ is summed.
        xls_res = client.get(f"/api/exports/programme-tearsheet/{pid}/excel")
        assert xls_res.status_code == 200, xls_res.text
        wb = openpyxl.load_workbook(io.BytesIO(xls_res.content), data_only=False)
        ws_mix = wb["Experience Mix"]
        mix_formulas = [
            v
            for row in ws_mix.iter_rows(values_only=True)
            for v in row
            if isinstance(v, str) and v.startswith("=")
        ]
        assert any('"RP OVERRIDE"' in f for f in mix_formulas)
        sumif_formulas = [f for f in mix_formulas if "SUMIF(" in f]
        assert len(sumif_formulas) == 3
        assert all('"YES"' in f for f in sumif_formulas)
        assert not any('"<>RP OVERRIDE"' in f for f in sumif_formulas)
    finally:
        clear_deal_analytics_cache()
        with get_session() as db:
            db.query(LayerPerilElFitRecord).filter(LayerPerilElFitRecord.programme_id == pid).delete()
            db.commit()
        client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
