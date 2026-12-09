"""End-to-end backend tests for Business Planning:
- As-of snapshot & renewal roll-forward to target pro-forma date
- Bulk market/cohort rate, exposure, line-scale, and attachment rules
- Per-deal & per-layer structural overrides (re-priced via Rust kernel without mutating CMS)
- Hypothetical planned deals
- Saved plan persistence + integration with Portfolio Compare & HiGHS Optimizer
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_business_plan_snapshot_roll_forward_rules_layer_overrides_and_hypothetical_deals():
    # Baseline flat roll-forward from 2027-01-15 to 2028-01-15
    base_spec = {
        "snapshotDate": "2027-01-15",
        "targetDate": "2028-01-15",
        "view": "ADJUSTED",
        "baselineCapitalM": 450.0,
        "targetCapitalM": 450.0,
        "includeHedges": True,
        "includePipeline": False,
        "applyRulesToCarryover": False,
        "cohortRules": [],
        "dealOverrides": [],
        "hypotheticalDeals": [],
    }
    r0 = client.post("/api/business-plans/evaluate", json=base_spec)
    assert r0.status_code == 200, r0.text
    b0 = r0.json()
    assert b0["counts"]["snapshotDeals"] > 0
    assert b0["counts"]["renewedDeals"] == b0["counts"]["snapshotDeals"]
    assert b0["counts"]["proformaDeals"] == b0["counts"]["snapshotDeals"]

    # Flat 1y renewal with no rate/exposure/line changes matches baseline profit & EL
    assert abs(b0["comparison"]["delta"]["deltaNetPremiumM"]) < 1e-4
    assert abs(b0["comparison"]["delta"]["deltaExpectedLossM"]) < 1e-4

    first_deal = next(d for d in b0["deals"] if not d["isHedge"] and len(d["layers"]) > 0)
    target_pid = first_deal["programmeId"]
    first_layer = first_deal["layers"][0]

    # Apply +20% bulk assumed market rate hardening + +10% exposure growth,
    # override first layer attachment upward, and add a hypothetical new deal
    stressed_spec = {
        **base_spec,
        "cohortRules": [
            {
                "ruleId": "r-hard-mkt",
                "label": "Assumed +20% Rate / +10% TIV",
                "renewalPeriod": "ALL",
                "region": "ALL",
                "peril": "ALL",
                "direction": "ASSUMED",
                "rateChangePct": 20.0,
                "exposureGrowthPct": 10.0,
                "lineScaleFactor": 1.0,
                "attachmentShiftPct": 0.0,
            }
        ],
        "dealOverrides": [
            {
                "programmeId": target_pid,
                "nonRenew": False,
                "layerOverrides": [
                    {
                        "nodeId": first_layer["nodeId"],
                        "excluded": False,
                        "attachment": (first_layer["baselineAttachmentM"] or 50.0) + 40.0,
                        "limit": first_layer["baselineLimit1xM"],
                        "rolPct": 30.0,
                    }
                ],
            }
        ],
        "hypotheticalDeals": [
            {
                "dealId": "plan-deal-gulf-28",
                "cedentName": "Gulf Coast Mutual",
                "programmeName": "2028 FL Wind Cat XL",
                "direction": "ASSUMED",
                "structure": "OCC_XL",
                "renewalPeriod": "J28",
                "office": "BDA",
                "regionPerils": ["US-FL-WS"],
                "signedLine": 0.15,
                "layers": [
                    {
                        "layerCode": "L1",
                        "name": "1st Cat XL",
                        "layerType": "OCC_XL",
                        "attachment": 60.0,
                        "limit": 40.0,
                        "rolPct": 22.0,
                        "reinstatements": 1.0,
                    }
                ],
            }
        ],
    }
    r1 = client.post("/api/business-plans/evaluate", json=stressed_spec)
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["counts"]["hypotheticalDeals"] == 1
    assert b1["counts"]["proformaDeals"] == b0["counts"]["snapshotDeals"] + 1
    assert b1["comparison"]["delta"]["deltaNetPremiumM"] > 1.0
    # Exposure growth + hypothetical deal changes expected loss via the Rust kernel
    assert abs(b1["comparison"]["delta"]["deltaExpectedLossM"]) > 1e-4

    # Live CMS contract was never mutated
    live_contracts = client.get("/api/contracts").json()
    live_match = next(c for c in live_contracts if c["programmeId"] == target_pid)
    assert all(c["programmeId"] != "plan-deal-gulf-28" for c in live_contracts)
    assert abs(live_match["depositPremium"] - first_deal["baselineOurPremiumM"]) < 0.05


def test_saved_business_plan_crud_and_integration_with_compare_and_optimizer():
    payload = {
        "name": "2028 Hard Market Pro-Forma",
        "description": "1/1 renewal roll-forward with +15% US Wind rate and 1.1x line scaling",
        "spec": {
            "snapshotDate": "2027-01-15",
            "targetDate": "2028-01-15",
            "view": "ADJUSTED",
            "baselineCapitalM": 450.0,
            "targetCapitalM": 480.0,
            "includeHedges": True,
            "includePipeline": False,
            "applyRulesToCarryover": False,
            "cohortRules": [
                {
                    "ruleId": "r-wind",
                    "label": "Wind +15%",
                    "renewalPeriod": "ALL",
                    "region": "ALL",
                    "peril": "WS",
                    "direction": "ASSUMED",
                    "rateChangePct": 15.0,
                    "exposureGrowthPct": 3.0,
                    "lineScaleFactor": 1.1,
                    "attachmentShiftPct": 0.0,
                }
            ],
            "dealOverrides": [],
            "hypotheticalDeals": [
                {
                    "dealId": "plan-deal-atlantic-28",
                    "cedentName": "Atlantic Shield",
                    "programmeName": "2028 Peak Wind XL",
                    "direction": "ASSUMED",
                    "structure": "OCC_XL",
                    "renewalPeriod": "J28",
                    "office": "BDA",
                    "regionPerils": ["US-FL-WS"],
                    "signedLine": 0.20,
                    "layers": [
                        {
                            "layerCode": "L1",
                            "name": "1st XL",
                            "layerType": "OCC_XL",
                            "attachment": 75.0,
                            "limit": 30.0,
                            "rolPct": 20.0,
                            "reinstatements": 1.0,
                        }
                    ],
                }
            ],
        },
    }

    created = client.post("/api/business-plans", json=payload)
    assert created.status_code == 200, created.text
    plan = created.json()
    plan_id = plan["planId"]
    assert plan["name"] == "2028 Hard Market Pro-Forma"

    listed = client.get("/api/business-plans").json()
    assert any(p["planId"] == plan_id for p in listed)

    # Portfolio Compare options expose the saved Business Plan and preset
    opts = client.get("/api/portfolio/compare/options").json()
    assert any(bp["planId"] == plan_id for bp in opts.get("businessPlans", []))
    preset = next(pr for pr in opts["presets"] if pr["id"] == f"bplan-{plan_id}")

    cmp_resp = client.post(
        "/api/portfolio/compare",
        json={"portfolioA": preset["portfolioA"], "portfolioB": preset["portfolioB"]},
    )
    assert cmp_resp.status_code == 200, cmp_resp.text
    cmp_body = cmp_resp.json()
    assert cmp_body["programmeCountA"] == cmp_body["programmeCountB"] + 1
    assert cmp_body["delta"]["deltaNetPremiumM"] > 0

    # Optimizer candidates & frontier explorer accept businessPlanId and include the hypothetical deal
    cand_resp = client.get(f"/api/optimizer/candidates?view=ADJUSTED&mode=FORWARD_PLANNING&businessPlanId={plan_id}")
    assert cand_resp.status_code == 200, cand_resp.text
    cands = cand_resp.json()
    assert "plan-deal-atlantic-28" in cands["programmeIds"]

    explore_resp = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            "mode": "FORWARD_PLANNING",
            "businessPlanId": plan_id,
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "view": "ADJUSTED",
            "totalCapital": 480.0,
            "maxDeployedCollateral": 480.0,
        },
    )
    assert explore_resp.status_code == 200, explore_resp.text
    explored = explore_resp.json()
    assert len(explored["frontier"]) >= 1

    # Cleanup
    del_resp = client.delete(f"/api/business-plans/{plan_id}")
    assert del_resp.status_code == 200
    assert client.get(f"/api/business-plans/{plan_id}").status_code == 404
