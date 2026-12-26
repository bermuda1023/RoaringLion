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
        assert html_body.index("10,000 yr") < html_body.index("5 yr")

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

        # Verify Model EP YoY (Unadj) orders return periods High -> Low (10000 before 5)
        ws_u = wb["Model EP YoY (Unadj)"]
        col_a = [ws_u.cell(row=r, column=1).value for r in range(1, 30)]
        rp_nums = [v for v in col_a if isinstance(v, (int, float)) and v >= 5]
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
