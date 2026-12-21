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
        signedLine=0.0,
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
    assert "RARC not available" in memo.executive_summary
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
