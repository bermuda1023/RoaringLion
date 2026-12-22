"""Tests for the merged Exposure Eclipse (Peril Vista) catalog, map data, cat-model link, and deterministic engines."""

from __future__ import annotations

import resource
import sys

from fastapi.testclient import TestClient

from app.main import app


def _rss_mb() -> float:
    # Linux ru_maxrss is in kilobytes
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return raw / (1024 * 1024)
    return raw / 1024.0


def test_all_48_seeded_programmes_have_exposures_and_dossier_link():
    client = TestClient(app)

    r_contracts = client.get("/api/contracts")
    assert r_contracts.status_code == 200
    contracts = r_contracts.json()
    assert len(contracts) >= 48

    # /api/exposure/clients omits the status query, and that means active deals
    # only. Expired, declined, and NTU stay on /api/contracts and off this list.
    from app.exposure.status_scope import resolve_exposure_statuses

    active, scope = resolve_exposure_statuses(None)
    assert scope == "active"
    active_contracts = [c for c in contracts if c["status"] in active]
    assert active_contracts
    assert len(active_contracts) < len(contracts)

    r_clients = client.get("/api/exposure/clients")
    assert r_clients.status_code == 200
    ee_clients = r_clients.json()
    assert len(ee_clients) == len(active_contracts)

    from app.exposure.stored_exposure import is_seeded_demo_programme

    by_prog = {c["programmeId"]: c for c in ee_clients}
    for c in contracts:
        pid = c["programmeId"]
        if c["status"] not in active:
            assert pid not in by_prog, f"Inactive programme {pid} is on the active exposure list"
            continue
        assert pid in by_prog, f"Missing Exposure Eclipse record for {pid}"
        rec = by_prog[pid]
        assert rec["cedentName"] == c["cedentName"]
        if is_seeded_demo_programme(pid):
            assert rec["totalTivM"] > 0
            assert rec["locationCount"] > 0
            assert rec["locationCountProvided"] is True
            assert rec["demoData"] is True
            assert rec["exposureEclipseProgrammeId"]

    # The legacy bridge lists every contract. It does not apply the active-deal screen.
    r_legacy = client.get("/api/integrations/exposure-eclipse/programmes")
    assert r_legacy.status_code == 200
    assert len(r_legacy.json()) == len(contracts)

    # Dossier for a synthetic book programme has full embedded exposureLink + geographies
    r_dos = client.get("/api/contracts/prog-syn-001/dossier")
    assert r_dos.status_code == 200
    dos = r_dos.json()
    assert dos["exposureLink"] is not None
    assert dos["exposureLink"]["totalTivM"] > 0
    assert len(dos["exposureLink"]["geographies"]) > 0


def test_max_across_perils_no_double_counting():
    client = TestClient(app)
    # prog-syn-015 covers both US-CA-WF and US-CA-EQ, which overlap on Los Angeles County (US-CA-06037)
    r = client.get("/api/exposure/programmes/prog-syn-015")
    assert r.status_code == 200
    detail = r.json()
    sum_rp = sum(detail["granularTivM"].values())
    assert detail["totalTivM"] < sum_rp, "Overlapping perils in same county must use max-across-perils, not sum"


def test_cat_model_run_links_exposures_without_binding_deal():
    client = TestClient(app)
    # Create a brand new QUOTED deal
    r_create = client.post(
        "/api/contracts",
        json={
            "cedentName": "Harborview Test Mutual",
            "programmeName": "Florida Wind Cat XL 2027",
            "treatyYear": 2027,
            "renewalPeriod": "JU27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Guy Carpenter",
            "status": "QUOTED",
            "limit": 30.0,
            "attachment": 45.0,
            "depositPremium": 6.0,
            "rol": 0.20,
            "writtenLine": 0.15,
            "signedLine": 0.12,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert r_create.status_code == 200
    prog = r_create.json()
    pid = prog["programmeId"]
    assert prog["status"] == "QUOTED"

    # Run Cat Model API (RMS) for this deal
    r_run = client.post(
        "/api/model-runs",
        json={
            "vendor": "RMS",
            "programmeId": pid,
            "edmDatabaseName": "Re_BDA_27_HARBORVIEW_RMS_EDM_01",
            "modelVersion": "v24",
            "numTrials": 2000,
        },
    )
    assert r_run.status_code == 200
    job = r_run.json()
    assert job["status"] == "completed"
    assert job["exposureEclipseProgrammeId"] == f"ee-{pid}"
    # Naming an EDM does not invent TIV. Locations stay empty until a database is stored.
    assert job["linkedTotalTivM"] == 0

    r_exp = client.get(f"/api/exposure/programmes/{pid}")
    assert r_exp.status_code == 200
    exp = r_exp.json()
    assert exp["totalTivM"] == 0
    assert exp["locationCount"] == 0
    assert exp["geographies"] == []
    assert exp["linkedViaCatModelJob"] == job["jobId"]

    r_after = client.get(f"/api/contracts/{pid}/dossier")
    assert r_after.status_code == 200
    after_contract = r_after.json()["contract"]
    assert after_contract["status"] == "QUOTED"
    # Regression (#4): linking exposures via cat-model run must NOT bump version or rewrite contentHash
    assert after_contract["version"] == prog["version"]
    assert after_contract["contentHash"] == prog["contentHash"]

    # Clean up test-created contract & sim-set so shared-DB tests like test_phase0_golden stay isolated
    from app.db.database import get_session
    from app.db.models import ContractRecord, SimSetRecord
    from app.main import CAT_ORCH

    with get_session() as db:
        db.query(ContractRecord).filter(ContractRecord.programme_id == pid).delete()
        if job.get("simSetId"):
            db.query(SimSetRecord).filter(SimSetRecord.sim_set_id == job["simSetId"]).delete()
        db.commit()
    CAT_ORCH.linked_edms.pop(pid, None)


def test_push_exposure_through_layers_across_structures_and_modes():
    client = TestClient(app)

    # Damage curves endpoint
    r_curves = client.get("/api/exposure/damage-curves")
    assert r_curves.status_code == 200
    curves = r_curves.json()
    assert curves["defaultId"] == "calibrated-20261020"
    assert len(curves["curveSets"]) >= 2

    # 1. PRESET mode on Farmers (OCC_XL + AGG_XL), with retired curve fallback check
    r_farmers = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-farmers-us-27",
            "mode": "PRESET",
            "presetId": "preset-ian-2022",
            "curveSetId": "rms",  # retired -> falls back to calibrated-20261020 with a note
            "view": "ADJUSTED",
        },
    )
    assert r_farmers.status_code == 200
    res_f = r_farmers.json()
    assert res_f["curveSetId"] == "calibrated-20261020"
    assert any("retired" in n.lower() for n in res_f["notes"])
    assert res_f["groundUpLossM"] > 0
    assert len(res_f["scenarios"]) == 1
    assert len(res_f["scenarios"][0]["layers"]) == 2
    assert len(res_f["payoutSweep"]) == 11
    assert res_f["deterministicTrace"] is not None
    assert res_f["deterministicTrace"]["manifest"]["manifestId"]

    # 2. WIND_CURVE mode on Bayshore (3-layer OCC_XL tower)
    r_bay = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-syn-001",
            "mode": "WIND_CURVE",
            "windMph": 145.0,
            "exposedFraction": 0.50,
        },
    )
    assert r_bay.status_code == 200
    assert len(r_bay.json()["scenarios"][0]["layers"]) == 3

    # 3. DAMAGE_RATIO mode on Magnolia (CASCADING_TOWER) and Coral Reef (QUOTA_SHARE) and ILW
    for pid in ("prog-syn-003", "prog-syn-004", "prog-ilw-fl-wind-27"):
        r_p = client.post(
            "/api/exposure/push-through-layers",
            json={
                "programmeId": pid,
                "mode": "DAMAGE_RATIO",
                "damageRatio": 0.08,
                "exposedFraction": 0.60,
            },
        )
        assert r_p.status_code == 200, f"Failed for {pid}: {r_p.text}"
        body = r_p.json()
        assert body["groundUpLossM"] > 0
        assert len(body["scenarios"][0]["layers"]) >= 1

    # 4. Direct Exposure Eclipse /api/calc/layers endpoint
    r_calc = client.post(
        "/api/calc/layers",
        json={
            "layers": [
                {"name": "1st XL", "deductible": 40.0, "limit": 25.0, "share": 0.2},
                {"name": "2nd XL", "deductible": 65.0, "limit": 40.0, "share": 0.1},
            ],
            "scenarios": [{"grossLoss": 80.0, "label": "Test Storm"}],
            "sweepTiv": 1000.0,
        },
    )
    assert r_calc.status_code == 200
    sc0 = r_calc.json()["scenarios"][0]
    assert sc0["layers"][0]["lossToLayer"] == 25.0
    assert sc0["layers"][0]["cededLoss"] == 5.0
    assert sc0["layers"][0]["exhausted"] is True
    assert sc0["layers"][1]["lossToLayer"] == 15.0
    assert sc0["layers"][1]["cededLoss"] == 1.5
    assert sc0["totalCeded"] == 6.5
    assert sc0["cedentNetLoss"] == 73.5
    # 1 explicit + 11 sweep points
    assert len(r_calc.json()["scenarios"]) == 12


def test_portfolio_exposure_view_and_render_memory_budget():
    client = TestClient(app)

    r_port = client.get("/api/exposure/portfolio", params={"statuses": "BOUND"})
    assert r_port.status_code == 200
    port = r_port.json()
    assert port["programmeCount"] >= 20
    assert port["totalTivM"] > 0
    assert len(port["mapFeatures"]) > 5
    assert sum(f["shareOfPortfolioPct"] for f in port["mapFeatures"]) <= 100.5

    # Peril filter narrows portfolio cleanly
    r_eq = client.get("/api/exposure/portfolio", params={"statuses": "BOUND", "peril": "EQ"})
    assert r_eq.status_code == 200
    assert r_eq.json()["totalTivM"] < port["totalTivM"]

    # Check Render RSS budget (2 GB RAM host, peak < 1400 MB)
    peak_rss_mb = _rss_mb()
    assert peak_rss_mb < 1400.0, f"Peak RSS {peak_rss_mb:.1f} MB exceeded 1400 MB Render budget"


def test_regression_preset_explicit_45_percent_and_coast_mix_and_25_scenarios():
    client = TestClient(app)

    # High #1: PRESET mode must honor an explicit exposedFraction=0.45 even when preset default is 0.30 (Michael)
    r_default = client.post(
        "/api/exposure/push-through-layers",
        json={"programmeId": "prog-farmers-us-27", "mode": "PRESET", "presetId": "preset-michael-2018"},
    )
    assert r_default.status_code == 200
    assert abs(r_default.json()["exposedFraction"] - 0.30) < 1e-6

    r_explicit = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-farmers-us-27",
            "mode": "PRESET",
            "presetId": "preset-michael-2018",
            "exposedFraction": 0.45,
        },
    )
    assert r_explicit.status_code == 200
    assert abs(r_explicit.json()["exposedFraction"] - 0.45) < 1e-6
    assert r_explicit.json()["exposedTivM"] > r_default.json()["exposedTivM"]
    assert r_explicit.json()["groundUpLossM"] > r_default.json()["groundUpLossM"]

    # Low #6: 25 scenarios without occurrenceDatetime must produce valid calendar dates (no Sept 31-35)
    from datetime import datetime

    r_25 = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-farmers-us-27",
            "mode": "DIRECT_LOSS",
            "includeSweep": False,
            "scenarios": [{"label": f"Event {i}", "grossLossM": 50.0} for i in range(1, 26)],
        },
    )
    assert r_25.status_code == 200
    steps = r_25.json()["deterministicTrace"]["layerStatements"][0]["steps"]
    assert len(steps) == 25
    for st in steps:
        parsed = datetime.fromisoformat(st["occurrenceDatetime"].replace("Z", "+00:00"))
        assert parsed.year == 2027

    # A demo programme keeps its county TIV. Coastal bands come from DISTCOAST on the file.
    r_multi = client.get("/api/exposure/programmes/prog-syn-015")
    assert r_multi.status_code == 200
    detail = r_multi.json()
    assert detail["totalTivM"] > 0
    assert detail["demoData"] is True
    assert detail["distanceToCoastMix"]
    assert sum(detail["distanceToCoastMix"].values()) < detail["totalTivM"]
    assert all("Miles from Coast" in band or band.startswith("a=>") for band in detail["distanceToCoastMix"])


def test_regression_ilw_attaches_on_industry_index_units():
    client = TestClient(app)

    # Medium #5: prog-ilw-fl-wind-27 ($40B binary trigger, $25M limit) must attach under a Cat 4/5 FL hurricane
    r_ilw = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-ilw-fl-wind-27",
            "mode": "PRESET",
            "presetId": "preset-ian-2022",
            "exposedFraction": 0.45,
        },
    )
    assert r_ilw.status_code == 200
    body = r_ilw.json()
    # Occupancy on the demo file drives the wind curve. The loss is still the
    # industry index, so it is on the billions scale. A supplied loss above the
    # trigger still exhausts, and one below it still pays nothing.
    assert not any("Occupancy was not provided" in n for n in body["notes"])
    assert body["groundUpLossM"] > 1_000.0
    lyr = body["scenarios"][0]["layers"][0]
    if body["groundUpLossM"] >= 40_000.0:
        assert lyr["cededLossM"] == 25.0
    else:
        assert lyr["cededLossM"] == 0.0
    r_above = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-ilw-fl-wind-27",
            "mode": "DIRECT_LOSS",
            "grossLossM": 50_000.0,
            "includeSweep": False,
        },
    )
    assert r_above.status_code == 200
    above = r_above.json()["scenarios"][0]["layers"][0]
    assert above["lossToLayerM"] == 25.0
    assert above["cededLossM"] == 25.0
    assert above["exhausted"] is True

    # Below-trigger loss ($20B = 20,000M) does not attach
    r_below = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-ilw-fl-wind-27",
            "mode": "DIRECT_LOSS",
            "grossLossM": 20_000.0,
            "includeSweep": False,
        },
    )
    assert r_below.status_code == 200
    assert r_below.json()["scenarios"][0]["layers"][0]["cededLossM"] == 0.0

    # Regression: ILW client/portfolio TIV must stay on client scale (never $1T+ industry book distortion)
    r_ilw_detail = client.get("/api/exposure/programmes/prog-ilw-fl-wind-27")
    assert r_ilw_detail.status_code == 200
    assert r_ilw_detail.json()["totalTivM"] < 50_000.0
    r_port = client.get("/api/exposure/portfolio", params={"statuses": "BOUND"})
    assert r_port.status_code == 200
    assert r_ilw_detail.json()["totalTivM"] < r_port.json()["totalTivM"] * 0.25

    # Regression: mixed stack (OCC_XL + ILW_OPTION) must evaluate XL on client TIV and ILW on industry TIV
    from app.exposure.engine import PushExposureRequest, push_exposure_through_layers
    from app.main import CONTRACT_STORE, LINEAGE
    from app.models.domain import GraphEdgeSpec, GraphNodeSpec
    from app.models.enums import NodeType

    farmers = CONTRACT_STORE.get_contract("prog-farmers-us-27")
    assert farmers is not None
    mixed = farmers.model_copy(deep=True)
    # Give the OCC_XL layer a high attachment ($500M) so client loss (~$100-350M) won't exhaust it,
    # whereas an industry-scale loss ($50B+) would trivially exhaust it if cross-contaminated.
    for n in mixed.graph.nodes:
        if n.node_type == NodeType.OCC_XL:
            n.params = {**n.params, "occAttachment": 500.0, "occLimit": 100.0}
    mixed.graph.nodes.append(
        GraphNodeSpec(
            node_id="lyr-ilw-mixed",
            node_type=NodeType.ILW_OPTION,
            label="FL $40B Binary ILW",
            params={"layerCode": "L3", "limit": 25.0, "trigger": 40.0, "triggerType": "BINARY", "placedShare": 1.0},
            position={"x": 600, "y": 400},
        )
    )
    # A programme that already has Pricing Outputs only prices layers wired to one.
    mixed.graph.nodes.append(
        GraphNodeSpec(
            node_id="px-ilw-mixed",
            node_type=NodeType.PRICING_OUTPUT,
            label="ILW price",
            params={"contractId": mixed.programme_id, "layerNodeId": "lyr-ilw-mixed"},
            position={"x": 760, "y": 400},
        )
    )
    mixed.graph.edges.append(
        GraphEdgeSpec(edge_id="e-ilw-mixed", source="lyr-ilw-mixed", target="px-ilw-mixed")
    )
    mixed_res = push_exposure_through_layers(
        PushExposureRequest(
            programme_id=mixed.programme_id,
            mode="DAMAGE_RATIO",
            damage_ratio=0.05,
            exposed_fraction=0.50,
            include_sweep=False,
            run_roaring_lion_trace=False,
        ),
        mixed,
        LINEAGE,
    )
    layers_by_type = {l.layer_type: l for l in mixed_res.scenarios[0].layers}
    assert mixed_res.ground_up_loss_m < 10_000.0  # client-scale ground-up loss, not $50B+ industry loss
    assert layers_by_type["OCC_XL"].exhausted is False
    assert layers_by_type["ILW_OPTION"].ceded_loss_m == 25.0
    assert layers_by_type["ILW_OPTION"].exhausted is True

    # Regression: pure ILW draft whose graph has NO ILW_OPTION node must still use industry-index TIV & ILW trigger units
    ilw_contract = CONTRACT_STORE.get_contract("prog-ilw-fl-wind-27")
    assert ilw_contract is not None
    ilw_draft = ilw_contract.model_copy(deep=True)
    ilw_draft.graph.nodes = [n for n in ilw_draft.graph.nodes if n.node_type != NodeType.ILW_OPTION]
    draft_res = push_exposure_through_layers(
        PushExposureRequest(
            programme_id=ilw_draft.programme_id,
            mode="PRESET",
            preset_id="preset-ian-2022",
            exposed_fraction=0.45,
            include_sweep=False,
            run_roaring_lion_trace=False,
        ),
        ilw_draft,
        LINEAGE,
    )
    assert not any("Occupancy was not provided" in n for n in draft_res.notes)
    assert draft_res.ground_up_loss_m > 1_000.0
    assert draft_res.scenarios[0].layers[0].layer_type == "ILW_OPTION"
    if draft_res.ground_up_loss_m >= 40_000.0:
        assert draft_res.scenarios[0].layers[0].ceded_loss_m == 25.0
    else:
        assert draft_res.scenarios[0].layers[0].ceded_loss_m == 0.0

    draft_below = push_exposure_through_layers(
        PushExposureRequest(
            programme_id=ilw_draft.programme_id,
            mode="DIRECT_LOSS",
            gross_loss_m=20_000.0,
            include_sweep=False,
            run_roaring_lion_trace=False,
        ),
        ilw_draft,
        LINEAGE,
    )
    assert draft_below.scenarios[0].layers[0].ceded_loss_m == 0.0


def test_embedded_exposure_eclipse_overlays_industry_and_portfolio_slice_and_dice():
    client = TestClient(app)

    # 1. Portfolio slice & dice across statuses, perils, regions, offices, and cedents
    r_all = client.get("/api/exposure/portfolio", params={"statuses": "ALL"})
    assert r_all.status_code == 200
    all_port = r_all.json()
    assert len(all_port["availableStatuses"]) >= 2
    assert len(all_port["availableRegions"]) >= 4
    assert len(all_port["availableOffices"]) >= 2
    assert len(all_port["availableCedents"]) >= 10
    assert all_port["statusScope"] == "active"
    assert all(c["status"] not in {"EXPIRED", "DECLINED", "NTU"} for c in all_port["clients"])
    active_count = sum(
        count for status, count in all_port["statusCounts"].items() if status not in {"EXPIRED", "DECLINED", "NTU"}
    )
    # statusCounts is every non-hedge deal. programmeCount is deals that still
    # have geography after that filter (catalog.build_portfolio_exposure_rollup).
    # A deal with no locations stays in the counts and off the map. The seeded
    # book has locations, so every seeded active non-hedge deal is on the map.
    from app.exposure.stored_exposure import is_seeded_demo_programme
    from app.models.enums import is_hedge_direction

    seeded_on_map = {c["programmeId"] for c in all_port["clients"] if is_seeded_demo_programme(c["programmeId"])}
    seeded_active = {
        c["programmeId"]
        for c in client.get("/api/contracts").json()
        if is_seeded_demo_programme(c["programmeId"])
        and c["status"] not in {"EXPIRED", "DECLINED", "NTU"}
        and not c.get("isHedge")
        and not is_hedge_direction(c.get("direction"))
    }
    assert seeded_on_map
    assert seeded_on_map == seeded_active
    assert all_port["programmeCount"] == len(all_port["clients"])
    assert all_port["programmeCount"] <= active_count

    r_sliced = client.get(
        "/api/exposure/portfolio",
        params={"statuses": "BOUND,QUOTED", "perils": "WS,EQ", "offices": "BDA"},
    )
    assert r_sliced.status_code == 200
    sliced = r_sliced.json()
    assert sliced["programmeCount"] > 0
    assert sliced["programmeCount"] <= all_port["programmeCount"]
    for c in sliced["clients"]:
        assert c["status"] in {"BOUND", "QUOTED"}
        assert c["office"] == "BDA"

    # 2. Industry exposure book (1,276 US counties, segment splits, never summed into portfolio TIV)
    r_ind_b = client.get("/api/exposure/industry", params={"segment": "BUNDLED"})
    r_ind_r = client.get("/api/exposure/industry", params={"segment": "RESIDENTIAL"})
    assert r_ind_b.status_code == 200
    assert r_ind_r.status_code == 200
    ind_b = r_ind_b.json()
    ind_r = r_ind_r.json()
    assert ind_b["countyCount"] == 1276
    assert ind_b["totalTivM"] > ind_r["totalTivM"] > 0
    assert all_port["totalTivM"] < ind_b["totalTivM"] * 0.1  # Industry book never contaminates client portfolio

    # 3. Hurricane tracks & wind-field swaths
    r_h = client.get("/api/exposure/overlays/hurricanes", params={"minCategory": 3})
    assert r_h.status_code == 200
    h = r_h.json()
    assert h["count"] >= 8
    assert all(s["landfallCategory"] >= 3 for s in h["storms"])
    assert len(h["storms"][0]["windSwaths"]["features"]) >= 2

    # 4. Hazard risk grids (tornado & hail)
    for hz in ("tornado", "hail"):
        r_hz = client.get(f"/api/exposure/overlays/hazards/{hz}")
        assert r_hz.status_code == 200
        body = r_hz.json()
        assert body["hazard"] == hz
        assert len(body["grid"]) > 100
        assert len(body["legend"]["palette"]) == 5


