"""Regression: Portfolio Returns → Current vs. Planned (Live Drift).

The variance route used to call evaluate_business_plan(contract_store=..., industry_yelt=...),
which no longer accepts those keywords and 500'd in production.
"""

from __future__ import annotations

import inspect

from fastapi.testclient import TestClient

from app.main import app
from app.services import business_planning as bp

client = TestClient(app)

_EVALUATE_KWARGS = {
    "all_contracts",
    "yelt",
    "ind_yelt",
    "lineage",
    "base_sim_id",
    "ind_sim_id",
    "portfolio_unl_resolver",
    "unl_snapshot_loader",
}


def test_live_drift_variance_invokes_evaluate_business_plan_with_current_signature(monkeypatch):
    seen: list[dict] = []
    real = bp.evaluate_business_plan

    def spy(spec, **kwargs):
        seen.append(kwargs)
        inspect.signature(real).bind(spec, **kwargs)
        return real(spec, **kwargs)

    monkeypatch.setattr(bp, "evaluate_business_plan", spy)

    live = client.get("/api/contracts")
    assert live.status_code == 200, live.text
    target = next(
        c
        for c in live.json()
        if c.get("programmeId")
        and not c.get("isHedge")
        and c.get("status") == "BOUND"
        and (c.get("inceptionDate") or "") <= "2027-01-15" <= (c.get("expiryDate") or "")
    )
    target_pid = target["programmeId"]

    created = client.post(
        "/api/business-plans",
        json={
            "name": "Live Drift Regression Plan",
            "description": "Pins a hypothetical and a non-renewal for the variance route",
            "spec": {
                "snapshotDate": "2027-01-15",
                "targetDate": "2028-01-15",
                "view": "ADJUSTED",
                "baselineCapitalM": 450.0,
                "targetCapitalM": 450.0,
                "includeHedges": True,
                "includePipeline": False,
                "applyRulesToCarryover": False,
                "cohortRules": [],
                "dealOverrides": [{"programmeId": target_pid, "nonRenew": True}],
                "hypotheticalDeals": [
                    {
                        "dealId": "plan-deal-live-drift",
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
            },
        },
    )
    assert created.status_code == 200, created.text
    plan_id = created.json()["planId"]

    try:
        response = client.get(
            "/api/business-plans-variance",
            params={"planId": plan_id, "totalCapital": 450, "view": "ADJUSTED"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["planId"] == plan_id
        assert body["planName"] == "Live Drift Regression Plan"
        assert body["targetDate"] == "2028-01-15"
        for pack_key in ("currentBound", "boundPlusPipeline", "plannedTarget"):
            pack = body[pack_key]
            assert pack["dealCount"] >= 0
            assert "grossPremiumM" in pack
            assert "tvar250M" in pack
        assert [pt["returnPeriod"] for pt in body["epCurve"]] == [10, 25, 50, 100, 250, 500]
        assert isinstance(body["gwpAchievedPct"], (int, float))

        hypothetical = next(row for row in body["dealRows"] if row["programmeId"] == "plan-deal-live-drift")
        assert hypothetical["driftTag"] == "HYPOTHETICAL_TARGET"
        assert hypothetical["plannedDisposition"] == "NEW_DEAL"
        # 40 limit * 22% ROL * 15% signed line
        assert abs(hypothetical["plannedOurGwpM"] - 1.32) < 1e-6

        dropped = next(row for row in body["dealRows"] if row["programmeId"] == target_pid)
        assert dropped["plannedDisposition"] == "NON_RENEWED"
        assert dropped["plannedOurGwpM"] == 0.0
        assert isinstance(dropped["layers"], list)
        assert dropped["isHedge"] is False

        steps = {step["stepId"]: step for step in body["bridge"]["steps"]}
        assert list(steps) == [
            "PIPELINE_ASSUMED",
            "PIPELINE_HEDGES",
            "BOUND_DRIFT",
            "PIPELINE_GAP",
            "UNWRITTEN_PLAN",
        ]
        for metric in ("grossPremiumM", "expectedLossM", "expectedProfitM", "aep100M", "tvar250M"):
            to_pipe = body["boundPlusPipeline"][metric] - body["currentBound"][metric]
            got_pipe = steps["PIPELINE_ASSUMED"][metric] + steps["PIPELINE_HEDGES"][metric]
            assert abs(got_pipe - to_pipe) < 0.02, metric
            to_plan = body["plannedTarget"][metric] - body["boundPlusPipeline"][metric]
            got_plan = (
                steps["BOUND_DRIFT"][metric]
                + steps["PIPELINE_GAP"][metric]
                + steps["UNWRITTEN_PLAN"][metric]
            )
            assert abs(got_plan - to_plan) < 0.02, metric
        assert "outwards" in body["bridge"]["explanation"].lower()
        hedge = next(row for row in body["dealRows"] if row["programmeId"] == "prog-syn-038")
        assert hedge["isHedge"] is True
        assert hedge["driftTag"] == "PIPELINE_PENDING"
        assert hedge["layers"]
        layer = hedge["layers"][0]
        assert layer["ourLimitM"] >= 0
        assert layer["ourPremiumM"] <= 0
        assert body["boundPlusPipeline"]["hedgeCount"] > body["currentBound"]["hedgeCount"]
        # Pipeline outwards hedges are what pull expected loss and the tail down versus bound.
        assert steps["PIPELINE_HEDGES"]["expectedLossM"] < 0
        assert steps["PIPELINE_HEDGES"]["aep100M"] < 0 or steps["PIPELINE_HEDGES"]["tvar250M"] < 0

        assert len(seen) == 1
        kwargs = seen[0]
        assert "contract_store" not in kwargs
        assert "industry_yelt" not in kwargs
        assert set(kwargs) <= _EVALUATE_KWARGS
        assert isinstance(kwargs["all_contracts"], list)
        assert len(kwargs["all_contracts"]) > 0
        assert kwargs["yelt"] is not None
        assert kwargs["ind_yelt"] is not None
        assert kwargs["base_sim_id"]
        assert kwargs["ind_sim_id"]
        assert kwargs["lineage"] is not None
        assert callable(kwargs["portfolio_unl_resolver"])
        assert callable(kwargs["unl_snapshot_loader"])
    finally:
        client.delete(f"/api/business-plans/{plan_id}")
