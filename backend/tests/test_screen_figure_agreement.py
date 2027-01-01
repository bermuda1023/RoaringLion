"""Same deal, every screen: report each disagreement in the shared figures.

This file does not change product behaviour. It creates a quoted occurrence,
a surplus, a quota share, a hedge, and a deal with no loss file, then reads
layers, dossier, burn, renewal chain, snapshot, optimizer, exposure, and the
bound rollup. A disagreement is a pair of screens whose figures differ by more
than 0.0001, or a screen that shows expected loss as zero when the deal has no
loss file.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.phase1 import ContractFull
from app.services.contracts import contract_to_programme_deal
from app.services.our_share import programme_our_amount

client = TestClient(app)
_EPS = 1e-4


@pytest.fixture(autouse=True)
def _remove_programmes_created_here():
    before = {row["programmeId"] for row in client.get("/api/contracts").json()}
    yield
    for row in client.get("/api/contracts").json():
        if row["programmeId"] not in before:
            client.delete(
                f"/api/contracts/{row['programmeId']}",
                params={"purgeCompletely": True, "forceBound": True},
            )


def _create(name: str, **extra) -> dict:
    body = {
        "cedentName": f"{name} Re",
        "programmeName": f"{name} deal",
        "treatyYear": 2027,
        "renewalPeriod": "J27",
        "office": "BDA",
        "underwriter": "Lead Underwriter",
        "broker": "Broker A",
        "status": "QUOTED",
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "limit": 40.0,
        "attachment": 60.0,
        "depositPremium": 8.0,
        "writtenLine": 1.0,
        "signedLine": 1.0,
        "brokeragePct": 0.1,
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
        "simSetId": "sim-synth-cat-v1-100k",
        **extra,
    }
    res = client.post("/api/contracts", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _bind(pid: str) -> None:
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert layers, "a deal needs a layer before it can be bound"
    for row in layers:
        moved = client.put(
            f"/api/contracts/{pid}/layers",
            json={"layers": [{"nodeId": row["nodeId"], "status": "FIRM_ORDER"}]},
        )
        assert moved.status_code == 200, moved.text
    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [row["nodeId"] for row in layers], "actorName": "Desk"},
    )
    assert bound.status_code == 200, bound.text


def _graph(pid: str) -> dict:
    rows = client.get("/api/contracts").json()
    deal = next(row for row in rows if row["programmeId"] == pid)
    return deal["graph"]


def _put_graph(pid: str, graph: dict) -> None:
    res = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert res.status_code == 200, res.text


def _rewrite_layer(pid: str, node_type: str, params: dict) -> None:
    graph = _graph(pid)
    for node in graph["nodes"]:
        if node["nodeType"] in {"OCC_XL", "AGG_XL", "QUOTA_SHARE", "AGG_QUOTA_SHARE", "SURPLUS_SHARE"}:
            node["nodeType"] = node_type
            kept = {
                key: node["params"][key]
                for key in ("placedShare", "writtenLine", "depositPremium", "brokeragePct", "layerCode", "labelName")
                if key in node.get("params", {})
            }
            node["params"] = {**kept, **params}
    _put_graph(pid, graph)


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _close(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(a - b) <= _EPS


def _sum_layers(layers: list[dict], key: str) -> float | None:
    values = [_num(row.get(key)) for row in layers]
    present = [v for v in values if v is not None]
    if not present:
        return None
    return round(sum(present), 6)


def _screen_figures(pid: str, *, bound: bool, no_loss: bool) -> dict[str, dict[str, float | None]]:
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    dossier_ours = programme_our_amount(
        contract_to_programme_deal(ContractFull.model_validate(dossier["contract"]))
    )
    chain = client.get(f"/api/contracts/{pid}/chain").json()
    burn = client.post("/api/burn-cost/evaluate", json={"programmeId": pid})
    snap = client.get("/api/portfolio/snapshot-info").json()
    exposure = client.get(f"/api/exposure/programmes/{pid}").json()
    optimizer = client.get(
        "/api/optimizer/layers",
        params={"includedStatuses": ["QUOTED", "BOUND", "AUTHORIZED", "SUBMISSION"]},
    )
    figures: dict[str, dict[str, float | None]] = {
        "layers": {
            "ourLimit": _sum_layers(layers, "ourLimit"),
            "ourPremiumGross": _sum_layers(layers, "ourPremium"),
            "ourPremiumNet": _sum_layers(layers, "ourNetPremium"),
            "modelledEl": _sum_layers(layers, "expectedLoss"),
            "brokerage": _num(layers[0].get("brokeragePct")) if layers else None,
        },
        "dossier": {
            "ourLimit": _num(dossier_ours.our_limit),
            "ourPremiumGross": _num(dossier_ours.our_premium),
            "modelledEl": _num((dossier.get("pricingLink") or {}).get("programmeExpectedLoss")),
        },
        "chain": {
            "ourLimit": _num(chain[0].get("ourLimit")) if chain else None,
            "ourPremiumGross": _num(chain[0].get("ourPremium")) if chain else None,
        },
        "burn": {
            "modelledEl": _num(burn.json().get("modelledElM")) if burn.status_code == 200 else None,
        },
        "snapshot": {},
        "exposure": {},
        "optimizer": {},
        "rollup": {},
    }
    snap_row = next((row for row in snap.get("programmes") or [] if row.get("programmeId") == pid), None)
    if snap_row:
        figures["snapshot"] = {
            "ourLimit": _num(snap_row.get("ourLimit")),
            "ourPremiumGross": _num(snap_row.get("ourPremium")),
        }
    exp_layers = exposure.get("layers") or []
    exp_limits = []
    for row in exp_layers:
        limit = _num(row.get("limitM"))
        share = _num(row.get("signedLine"))
        if limit is not None and share is not None:
            exp_limits.append(limit * share)
    figures["exposure"] = {
        "ourLimit": round(sum(exp_limits), 6) if exp_limits else None,
    }
    if optimizer.status_code == 200:
        opt_rows = [row for row in optimizer.json() if row.get("programmeId") == pid]
        if opt_rows:
            def _weighted(key: str) -> float | None:
                total = 0.0
                for row in opt_rows:
                    value = row.get(key)
                    share = row.get("currentShare")
                    if value is None or share is None:
                        return None
                    total += float(value) * float(share)
                return round(total, 6)

            figures["optimizer"] = {
                "ourLimit": _weighted("limit1xM"),
                "ourPremiumGross": _weighted("premium1xM"),
                "modelledEl": _weighted("el1xM"),
                "deployedCapital": _weighted("capital1xM"),
            }
    if bound:
        rollup = client.get("/api/portfolio/rollup", params={"view": "ADJUSTED", "totalCapital": 160})
        assert rollup.status_code == 200, rollup.text
        rows = [row for row in rollup.json().get("layerAllocations") or [] if row.get("programmeId") == pid]
        figures["rollup"] = {
            "ourLimit": _sum_layers(rows, "limit"),
            "ourPremiumGross": _sum_layers(rows, "premium"),
            "modelledEl": _sum_layers(rows, "el"),
        }
    figures["_meta"] = {"noLoss": no_loss, "layerCount": len(layers)}  # type: ignore[assignment]
    return figures


def _disagreements(label: str, figures: dict[str, dict]) -> list[str]:
    found: list[str] = []
    keys = ("ourLimit", "ourPremiumGross", "ourPremiumNet", "modelledEl", "brokerage", "deployedCapital")
    screens = [name for name in figures if not name.startswith("_")]
    for key in keys:
        present = [(name, figures[name].get(key)) for name in screens if key in figures[name]]
        for i, (left_name, left) in enumerate(present):
            for right_name, right in present[i + 1 :]:
                if not _close(_num(left), _num(right)):
                    found.append(f"{label} {key}: {left_name}={left} vs {right_name}={right}")
    if figures.get("_meta", {}).get("noLoss"):
        for name in screens:
            if "modelledEl" not in figures[name]:
                continue
            el = figures[name].get("modelledEl")
            if el is None or abs(float(el)) <= _EPS:
                shown = "blank" if el is None else "0"
                if shown == "0":
                    found.append(f"{label} modelledEl: {name} shows 0 for a deal with no loss file")
    return found


def test_screens_agree_on_quoted_surplus_quota_hedge_and_no_loss_deals():
    quoted = _create(
        "QuotedOcc",
        signedLine=None,
        estimatedSignedLine=0.1,
        writtenLine=0.1,
    )
    surplus = _create("Surplus", signedLine=0.25, limit=100.0, depositPremium=3.0)
    _rewrite_layer(
        surplus["programmeId"],
        "SURPLUS_SHARE",
        {"retentionLine": 25.0, "numLines": 4.0, "depositPremium": 3.0, "placedShare": 0.25},
    )
    quota = _create("Quota", structure="QUOTA_SHARE", signedLine=0.5, limit=50.0, depositPremium=4.0)
    _rewrite_layer(
        quota["programmeId"],
        "AGG_QUOTA_SHARE",
        {"cessionShare": 0.4, "eventCap": 20.0, "aggCap": 50.0, "depositPremium": 4.0, "placedShare": 0.5},
    )
    hedge = _create(
        "Hedge",
        direction="EXTERNAL_RETRO",
        signedLine=1.0,
        limit=25.0,
        depositPremium=5.0,
        brokeragePct=0.0,
    )
    bare = _create("NoLoss", simSetId="", signedLine=0.4, limit=20.0, depositPremium=2.0)

    deals = [
        ("quoted", quoted, False, False),
        ("surplus", surplus, False, False),
        ("quota", quota, False, False),
        ("hedge", hedge, False, False),
        ("noloss", bare, False, True),
    ]
    # Bound copies so the rollup screen can be compared on the same structures.
    bound_occ = _create("BoundOcc", signedLine=0.5)
    _bind(bound_occ["programmeId"])
    bound_bare = _create("BoundNoLoss", simSetId="", signedLine=0.4, limit=20.0, depositPremium=2.0)
    _bind(bound_bare["programmeId"])
    deals.append(("bound-occ", bound_occ, True, False))
    deals.append(("bound-noloss", bound_bare, True, True))

    report: list[str] = []
    for label, deal, bound, no_loss in deals:
        figures = _screen_figures(deal["programmeId"], bound=bound, no_loss=no_loss)
        report.extend(_disagreements(label, figures))

    if report:
        pytest.fail("Screen disagreements:\n" + "\n".join(report))


def test_missing_loss_file_and_missing_prior_year_are_not_zero():
    """A new deal with no loss file and no prior year must not report either as zero.

    A loss file that prices to zero stays zero. An entered 0% rate change stays 0%.
    """
    from app.services.uw_memo import _deterministic_synthesis

    bare = _create("HeaderGap", simSetId="", signedLine=0.5, limit=20.0, depositPremium=4.0)
    pid = bare["programmeId"]
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    link = dossier["pricingLink"]
    assert link["programmeExpectedLoss"] is None
    assert link["programmeLossRatio"] is None
    assert link["noLossData"] is True
    assert link["lossDataIncomplete"] is False
    assert dossier["displayedRarcPct"] is None
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert layers
    assert all(row["expectedLoss"] is None for row in layers)
    assert all(row["noLossData"] is True for row in layers)
    chain = client.get(f"/api/contracts/{pid}/chain").json()
    assert chain[0]["rarcTotalPct"] is None
    sheet = client.get(f"/api/exports/programme-tearsheet/{pid}")
    assert sheet.status_code == 200, sheet.text
    assert "unknown" in sheet.text
    assert "not a modelled zero" in sheet.text
    analytics = client.get(f"/api/programmes/{pid}/deal-analytics")
    assert analytics.status_code == 200, analytics.text
    assert analytics.json()["noLossData"] is True
    memo = _deterministic_synthesis(
        {
            "cedentName": "Harbour Mutual",
            "programmeName": "Atlantic Tower",
            "underwritingYear": 2027,
            "status": "BOUND",
            "limitM": 20,
            "depositPremiumM": 4,
            "rolPct": 20,
            "rarcPct": None,
            "noLossData": True,
            "writtenLinePct": 50,
            "signedLinePct": 50,
            "layers": [{"expectedLoss": None, "noLossData": True, "ourPremium": 2, "limit": 20, "attachment": 20}],
        }
    )
    assert "Rate change not available" in memo.executive_summary
    assert "RARC not available" not in memo.executive_summary
    assert "+0.0% RARC" not in memo.executive_summary
    assert "unknown" in memo.executive_summary
    assert "$0.00M" not in memo.executive_summary

    priced = _create("HeaderPriced", signedLine=0.5, limit=20.0, depositPremium=4.0)
    priced_link = client.get(f"/api/contracts/{priced['programmeId']}/dossier").json()["pricingLink"]
    assert priced_link["noLossData"] is False
    assert priced_link["programmeExpectedLoss"] is not None
    assert client.get(f"/api/programmes/{priced['programmeId']}/deal-analytics").json()["noLossData"] is False

    flat = _create("HeaderFlat", simSetId="", signedLine=0.5, limit=20.0, depositPremium=4.0)
    fid = flat["programmeId"]
    flat_layers = client.get(f"/api/contracts/{fid}/layers").json()
    saved = client.put(
        f"/api/contracts/{fid}/layers",
        json={"layers": [{"nodeId": row["nodeId"], "rarcPct": 0} for row in flat_layers]},
    )
    assert saved.status_code == 200, saved.text
    flat_dossier = client.get(f"/api/contracts/{fid}/dossier").json()
    assert flat_dossier["displayedRarcPct"] == 0
    assert flat_dossier["pricingLink"]["programmeExpectedLoss"] is None
    assert flat_dossier["pricingLink"]["noLossData"] is True
    assert client.get(f"/api/contracts/{fid}/chain").json()[0]["rarcTotalPct"] == 0


def test_rate_change_headline_is_the_power_curve_and_stored_rarc_stays_separate():
    """Every screen that states the deal rate change uses the headline.

    The default headline is the power curve, labelled with that method. A saved
    choice replaces it and is still labelled. Stored RARC is a different figure.
    Mixing an occurrence layer with an aggregate layer is not a power curve:
    the fit that produced about -20% on 35 xs 95 is not the headline.
    Planning's forward market change is not this figure.
    """
    from pathlib import Path

    from app.services.rate_change import (
        RateChangeLayer,
        apply_rate_change_basis,
        compare_rate_change,
    )
    from app.services.uw_memo import _deterministic_synthesis

    planning = Path(__file__).resolve().parents[2].joinpath("frontend/src/pages/BusinessPlanning.tsx").read_text()
    assert "This is not the rate-change headline on a deal." in planning
    assert "Forward market Δ (%)" in planning

    current = RateChangeLayer(
        layer_id="occ-35-95",
        label="35 xs 95 occurrence",
        limit_m=35.0,
        attachment_m=95.0,
        premium_m=7.8,
        rol_pct=22.2857,
        el_m=2.261315,
        el_pct=6.4609,
        el_basis="PRICING_OUTPUT",
        exposure_basis="OCC_XL",
    )
    prior = [
        RateChangeLayer(
            layer_id="occ-50-80",
            label="50 xs 80 occurrence",
            limit_m=50.0,
            attachment_m=80.0,
            premium_m=13.5,
            rol_pct=27.0,
            el_m=1.8346,
            el_pct=3.6692,
            exposure_basis="OCC_XL",
        ),
        RateChangeLayer(
            layer_id="agg-35-95",
            label="35 xs 95 aggregate",
            limit_m=35.0,
            attachment_m=95.0,
            premium_m=8.75,
            rol_pct=25.0,
            el_m=0.32389,
            el_pct=0.9254,
            exposure_basis="AGG_XL",
        ),
    ]
    pooled = compare_rate_change(
        [current.model_copy(update={"exposure_basis": ""})],
        [layer.model_copy(update={"exposure_basis": ""}) for layer in prior],
        view="ADJUSTED",
    )
    pooled_rate = next(m for m in pooled.methods if m.method_id == "power-curve").programme_rate_change_pct
    assert pooled_rate is not None and abs(pooled_rate - (-20.03)) < 0.15
    split = compare_rate_change([current], prior, view="ADJUSTED")
    _marked, headline, label, unavailable = apply_rate_change_basis(split, "power-curve")
    assert headline is None
    assert "Power curve" in label
    assert unavailable is not None and "cannot be calculated" in unavailable
    matched = next(m for m in split.methods if m.method_id == "matched-el")
    assert matched.programme_rate_change_pct is not None
    assert abs(matched.programme_rate_change_pct - (-17.4603)) < 0.02
    matched_row = matched.layers[0]
    assert matched_row.matched_label is not None and "50 xs 80" in matched_row.matched_label
    assert matched_row.rate_change_pct is not None
    assert abs(matched_row.rate_change_pct - (-17.4603)) < 0.02
    assert "No other method was substituted." in unavailable
    custom, custom_pct, custom_label, custom_unavailable = apply_rate_change_basis(split, "custom", custom_pct=6.1)
    assert custom_pct == 6.1
    assert custom_label == "Manual rate change"
    assert custom_unavailable is None
    assert custom.headline_pct == 6.1
    assert next(m for m in custom.methods if m.method_id == "power-curve").programme_rate_change_pct is None

    dossier = client.get("/api/contracts/prog-syn-001/dossier").json()
    change = dossier["rateChange"]
    assert change["basis"] == "power-curve"
    assert "Power curve" in change["headlineLabel"]
    adjusted = change["views"]["ADJUSTED"]
    power = next(m for m in adjusted["methods"] if m["methodId"] == "power-curve")
    assert adjusted["headlinePct"] == power["programmeRateChangePct"]
    assert adjusted["headlinePct"] is not None
    assert change["storedRarcPct"] is not None
    assert adjusted["headlineUnavailable"] is None
    sheet = client.get("/api/exports/programme-tearsheet/prog-syn-001")
    assert sheet.status_code == 200, sheet.text
    assert f"Power curve (log EL% vs log ROL%) {adjusted['headlinePct']:+.2f}%." in sheet.text
    assert f"Stored RARC {change['storedRarcPct']:+.2f}%." in sheet.text
    bare = client.get("/api/exports/programme-tearsheet/{pid}".format(pid=_create("NoPriorSheet", simSetId="")["programmeId"]))
    assert "Rate change not available. No prior year." in bare.text
    assert "0.00%" not in bare.text.split("Rate change:")[1].split("</p>")[0]
    memo = _deterministic_synthesis(
        {
            "cedentName": "Bayshore",
            "programmeName": "Cat XL",
            "underwritingYear": 2027,
            "status": "BOUND",
            "limitM": 115,
            "depositPremiumM": 22,
            "rolPct": 17,
            "headlinePct": adjusted["headlinePct"],
            "headlineLabel": change["headlineLabel"],
            "headlineUnavailable": None,
            "storedRarcPct": change["storedRarcPct"],
            "layers": [],
            "prior": {"underwritingYear": 2026, "programmeName": "Prior", "limitM": 100, "depositPremiumM": 20},
        }
    )
    assert f"{adjusted['headlinePct']:+.1f}% {change['headlineLabel']}" in memo.executive_summary
    assert f"Stored RARC {change['storedRarcPct']:+.1f}%" in memo.exposure_tiv_movement
    blocked = _deterministic_synthesis(
        {
            "cedentName": "Farmers",
            "programmeName": "US Wind",
            "underwritingYear": 2027,
            "headlineUnavailable": unavailable,
            "headlineLabel": label,
            "storedRarcPct": 4.5,
            "layers": [],
            "prior": {"underwritingYear": 2026, "programmeName": "Prior", "limitM": 85, "depositPremiumM": 22},
        }
    )
    assert "cannot be calculated" in blocked.executive_summary
    assert "Stored RARC +4.5%" in blocked.executive_summary
    assert "-20" not in blocked.executive_summary


def test_stored_rarc_follows_the_layers_in_the_deal_total():
    """A typed rate on a layer that is not in the deal total is not the stored figure.

    On a Bound deal only Bound layers count, the same rule as limit and premium.
    The typed rate stays on the leftover layer. An open deal counts that layer.
    """
    deal = _create("LeftoverRarc", limit=35.0, attachment=95.0, depositPremium=7.8, signedLine=0.5)
    pid = deal["programmeId"]
    _bind(pid)
    before = client.get(f"/api/contracts/{pid}/layers").json()
    assert before
    assert all(row["rarcPct"] is None for row in before)
    graph = _graph(pid)
    graph["nodes"].append(
        {
            "nodeId": "lyr-leftover-50-80",
            "nodeType": "OCC_XL",
            "label": "50 xs 80",
            "params": {
                "layerCode": "L2",
                "occLimit": 50.0,
                "occAttachment": 80.0,
                "depositPremium": 13.5,
                "placedShare": 1.0,
                "reinstatements": 1,
                "rarcPct": 4.5,
                "status": "QUOTED",
            },
        }
    )
    _put_graph(pid, graph)
    saved = next(node for node in _graph(pid)["nodes"] if node["nodeId"] == "lyr-leftover-50-80")
    assert saved["params"]["rarcPct"] == 4.5
    assert saved["params"]["status"] == "QUOTED"
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    assert dossier["displayedRarcPct"] is None
    assert client.get(f"/api/contracts/{pid}/chain").json()[0]["rarcTotalPct"] is None
    sheet = client.get(f"/api/exports/programme-tearsheet/{pid}")
    assert "Stored RARC +4.50%" not in sheet.text
    opened = client.put(f"/api/contracts/{pid}", json={"status": "QUOTED"})
    assert opened.status_code == 200, opened.text
    assert opened.json()["graph"]["nodes"]
    still = next(node for node in opened.json()["graph"]["nodes"] if node["nodeId"] == "lyr-leftover-50-80")
    assert still["params"]["rarcPct"] == 4.5
    assert client.get(f"/api/contracts/{pid}/dossier").json()["displayedRarcPct"] == 4.5
