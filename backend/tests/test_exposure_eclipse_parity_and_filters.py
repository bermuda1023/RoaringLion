"""Tests for Exposure Eclipse feature parity (HURDAT2, Holland/Willoughby wind field, Hurricane Hunter recon)
and Structuring Studio filter-node-aware deterministic event push.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.exposure.engine import PushExposureRequest, push_exposure_through_layers
from app.exposure.hurdat2 import (
    TrackPoint,
    generate_parametric_wind_field,
    holland_wind_kt,
    max_wind_mph_at_point,
    parse_hurdat2,
)
from app.exposure.recon import fetch_live_recon, parse_hdob_bulletin, parse_vdm_bulletin
from app.main import app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, UpliftSet
from app.models.enums import NodeType, PerilCode, ProgrammeStatus
from app.models.phase1 import ContractFull
from app.services.lineage import LineageRegistry


SAMPLE_HURDAT2 = """AL092022,                IAN,      4,
20220928, 1200,  , HU, 26.1N,  82.5W, 135,  937,  170,  150,  120,  140,   90,   80,   60,   70,   45,   40,   30,   35,   15
20220928, 1905, L, HU, 26.7N,  82.2W, 130,  940,  160,  140,  110,  130,   85,   75,   55,   65,   40,   35,   25,   30,   15
20220929, 0000,  , HU, 27.4N,  81.4W,  95,  962,  140,  120,   90,  110,   70,   60,   45,   50,   30,   25,   20,   20,   20
20220929, 1200,  , HU, 28.5N,  80.4W,  65,  982,  120,  100,   70,   90,   50,   40,   30,   35,   20,   15,    0,    0,   25
"""

SAMPLE_HDOB = """URNT15 KNHC 091430
AF302 1814A MILTON HDOB 12 20241009
142100 2611N 08325W 6982 02850 9320 +145 +120 082148 152 128 008 00
142600 2621N 08317W 6990 02810 9250 +185 +140 045028 030 022 002 00
143100 2631N 08308W 6980 02840 9310 +150 +130 268154 160 134 025 00
$$
"""

SAMPLE_VDM = """URNT12 KNHC 091426
VORTEX DATA MESSAGE AL142024
A. 09/14:26:00Z
B. 26 DEG 21 MIN N 083 DEG 17 MIN W
E. MAX FL WIND 154 KT NE QUAD 14:31:00Z
H. 925 MB
REMARKS: AF302 MISSION 1814A
$$
"""


def test_hurdat2_parser_and_parametric_wind_field():
    storms = parse_hurdat2(SAMPLE_HURDAT2)
    assert len(storms) == 1
    ian = storms[0]
    assert ian.storm_id == "AL092022"
    assert ian.name == "IAN"
    assert ian.year == 2022
    assert ian.landfall_state == "FL"
    assert ian.landfall_category == 4
    assert ian.peak_wind_kt == 135
    assert ian.track[1].record_id == "L"
    assert ian.track[1].r64_quads == (40, 35, 25, 30)

    # Eyewall wind > outer skirt wind > far-field (0 kt)
    w_core = holland_wind_kt(15.0, 130.0, 18.0, holland_b=1.4)
    w_mid = holland_wind_kt(60.0, 130.0, 18.0, holland_b=1.4)
    w_far = holland_wind_kt(300.0, 130.0, 18.0, holland_b=1.4)
    assert w_core > w_mid > w_far == 0.0

    # Point wind evaluation: Fort Myers (near landfall) vs Los Angeles (zero)
    ft_myers_mph = max_wind_mph_at_point(26.64, -81.87, ian.track)
    la_mph = max_wind_mph_at_point(34.05, -118.24, ian.track)
    assert ft_myers_mph > 100.0
    assert la_mph == 0.0

    # Synthetic parametric wind field generator
    gen = generate_parametric_wind_field(
        name="MIAMI CAT 4",
        landfall_lat=25.76,
        landfall_lon=-80.19,
        heading_deg=305.0,
        forward_speed_kt=12.0,
        peak_wind_kt=130,
        rmax_nm=20.0,
        holland_b=1.4,
    )
    assert gen["synthetic"] is True
    assert gen["landfallState"] == "FL"
    assert gen["landfallCategory"] == 4
    assert "US-FL-WS" in gen["regionPerils"]
    assert len(gen["track"]) == 8
    bands = {f["properties"]["bandKt"] for f in gen["windSwaths"]["features"]}
    assert {34, 50, 64, 96, 113}.issubset(bands)


def test_recon_hdob_and_vdm_parsers():
    fixes = parse_hdob_bulletin(SAMPLE_HDOB)
    assert len(fixes) == 3
    # Fix 1: low rain (8 mm/hr) -> uses SFMR (128 kt)
    assert fixes[0].aircraft == "AF302"
    assert fixes[0].surface_source == "sfmr"
    assert fixes[0].surface_kt == 128.0
    # Fix 3: heavy rain (25 mm/hr >= 20 mm/hr) -> falls back to 0.80 * FL (154 * 0.8 = 123.2 kt)
    assert fixes[2].surface_source == "fl80"
    assert fixes[2].surface_kt == 123.2

    vdm = parse_vdm_bulletin(SAMPLE_VDM)
    assert vdm is not None
    assert vdm.aircraft == "AF302"
    assert vdm.pressure_mb == 925.0
    assert vdm.max_fl_wind_kt == 154.0
    assert abs(vdm.lat - 26.35) < 0.02
    assert abs(vdm.lon - (-83.2833)) < 0.02


def test_hurdat2_wind_field_and_recon_api_endpoints():
    client = TestClient(app)

    r_hurr = client.get("/api/exposure/overlays/hurricanes", params={"minCategory": 3, "landfallStates": "FL", "limit": 10})
    assert r_hurr.status_code == 200
    hurr = r_hurr.json()
    assert hurr["count"] >= 1
    assert all(any(lf["state"] == "FL" for lf in s["landfalls"]) for s in hurr["storms"])

    r_gen = client.post(
        "/api/exposure/overlays/wind-field/generate",
        json={
            "name": "TAMPA CAT 3",
            "landfallLat": 27.77,
            "landfallLon": -82.64,
            "headingDeg": 40.0,
            "peakWindKt": 110,
            "rmaxNm": 22.0,
            "hollandB": 1.35,
        },
    )
    assert r_gen.status_code == 200
    gen = r_gen.json()
    assert gen["name"] == "TAMPA CAT 3"
    assert gen["landfallState"] == "FL"
    assert len(gen["windSwaths"]["features"]) > 0

    r_recon = client.get("/api/exposure/overlays/recon")
    assert r_recon.status_code == 200
    recon = r_recon.json()
    assert recon["mode"] in {"live", "replay"}
    assert recon["counts"]["aircraft"] >= 1
    assert recon["counts"]["fixes"] >= 1


def _build_multi_filter_contract() -> ContractFull:
    """Programme with 3 parallel filter-gated branches: FL Wind, CA EQ, and All Windstorm."""
    nodes = [
        GraphNodeSpec(node_id="src-1", node_type=NodeType.LOSS_SOURCE, label="Loss Source", params={"simSetId": "sim-1"}),
        GraphNodeSpec(
            node_id="flt-fl-ws",
            node_type=NodeType.REGION_PERIL_FILTER,
            label="Filter: Florida Wind",
            params={"regionPerils": ["US-FL-WS"]},
        ),
        GraphNodeSpec(
            node_id="flt-ca-eq",
            node_type=NodeType.REGION_PERIL_FILTER,
            label="Filter: California EQ",
            params={"regionPerils": ["US-CA-EQ"]},
        ),
        GraphNodeSpec(
            node_id="flt-all-ws",
            node_type=NodeType.REGION_PERIL_FILTER,
            label="Filter: All Hurricanes",
            params={"perils": ["WS"]},
        ),
        GraphNodeSpec(
            node_id="lyr-fl",
            node_type=NodeType.OCC_XL,
            label="FL Hurricane XL",
            params={"layerCode": "L1", "occLimit": 50.0, "occAttachment": 60.0, "placedShare": 1.0, "status": "BOUND"},
        ),
        GraphNodeSpec(
            node_id="lyr-ca",
            node_type=NodeType.OCC_XL,
            label="CA Earthquake XL",
            params={"layerCode": "L2", "occLimit": 50.0, "occAttachment": 60.0, "placedShare": 1.0, "status": "BOUND"},
        ),
        GraphNodeSpec(
            node_id="lyr-all-ws",
            node_type=NodeType.OCC_XL,
            label="All-Wind Excess XL",
            params={"layerCode": "L3", "occLimit": 40.0, "occAttachment": 100.0, "placedShare": 0.5, "status": "BOUND"},
        ),
    ]
    edges = [
        GraphEdgeSpec(edge_id="e1", source="src-1", target="flt-fl-ws"),
        GraphEdgeSpec(edge_id="e2", source="src-1", target="flt-ca-eq"),
        GraphEdgeSpec(edge_id="e3", source="src-1", target="flt-all-ws"),
        GraphEdgeSpec(edge_id="e4", source="flt-fl-ws", target="lyr-fl"),
        GraphEdgeSpec(edge_id="e5", source="flt-ca-eq", target="lyr-ca"),
        GraphEdgeSpec(edge_id="e6", source="flt-all-ws", target="lyr-all-ws"),
    ]
    return ContractFull(
        programme_id="prog-filter-test",
        cedent_name="Multi-Peril Test Mutual",
        programme_name="FL Wind + CA EQ Tower",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="Lead",
        broker="Broker A",
        status=ProgrammeStatus.BOUND,
        currency="USD",
        sim_set_id="sim-1",
        uplift_set=UpliftSet(uplift_set_id="u1", name="None", rules=[], content_hash="h1"),
        graph=GraphSpec(graph_id="g1", name="Multi-Filter Graph", nodes=nodes, edges=edges, content_hash="gh1"),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=10.0,
        limit=140.0,
        attachment=60.0,
        rol=0.1,
        collateral_required=50.0,
        region_perils=["US-FL-WS", "US-CA-EQ"],
        perils=[PerilCode.WS, PerilCode.EQ],
    )


def test_deterministic_push_respects_structuring_studio_filter_nodes():
    contract = _build_multi_filter_contract()
    lineage = LineageRegistry()

    # 1. Push a Florida Hurricane ($150M direct loss)
    res_fl = push_exposure_through_layers(
        PushExposureRequest(
            programme_id=contract.programme_id,
            mode="DIRECT_LOSS",
            gross_loss_m=150.0,
            event_name="Hurricane Ian (FL)",
            event_peril="US_HURRICANE",
            event_regions=["US-FL"],
            include_sweep=False,
            run_roaring_lion_trace=False,
        ),
        contract,
        lineage,
    )
    assert res_fl.event_peril == "WS"
    assert res_fl.event_regions == ["US-FL"]
    assert res_fl.filtered_out_layer_count == 1
    by_id = {l.layer_id: l for l in res_fl.scenarios[0].layers}

    assert by_id["lyr-fl"].filtered_out is False
    assert by_id["lyr-fl"].ceded_loss_m == 50.0

    assert by_id["lyr-all-ws"].filtered_out is False
    assert by_id["lyr-all-ws"].ceded_loss_m == 20.0  # min(150-100, 40) * 0.5

    assert by_id["lyr-ca"].filtered_out is True
    assert by_id["lyr-ca"].loss_to_layer_m == 0.0
    assert by_id["lyr-ca"].ceded_loss_m == 0.0
    assert by_id["lyr-ca"].filter_reason is not None
    assert "California EQ" in by_id["lyr-ca"].filter_reason

    # 2. Push a California Earthquake ($150M direct loss)
    res_ca = push_exposure_through_layers(
        PushExposureRequest(
            programme_id=contract.programme_id,
            mode="DIRECT_LOSS",
            gross_loss_m=150.0,
            event_name="SoCal M7.2 EQ",
            event_peril="EQ",
            event_regions=["US-CA"],
            include_sweep=False,
            run_roaring_lion_trace=False,
        ),
        contract,
        lineage,
    )
    assert res_ca.filtered_out_layer_count == 2
    by_id_ca = {l.layer_id: l for l in res_ca.scenarios[0].layers}

    assert by_id_ca["lyr-ca"].filtered_out is False
    assert by_id_ca["lyr-ca"].ceded_loss_m == 50.0
    assert by_id_ca["lyr-fl"].filtered_out is True
    assert by_id_ca["lyr-fl"].ceded_loss_m == 0.0
    assert by_id_ca["lyr-all-ws"].filtered_out is True
    assert by_id_ca["lyr-all-ws"].ceded_loss_m == 0.0


def test_seeded_farmers_programme_filters_out_non_matching_ca_eq_event():
    client = TestClient(app)
    r = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-farmers-us-27",
            "mode": "DIRECT_LOSS",
            "grossLossM": 160.0,
            "eventName": "California M7.2 EQ",
            "eventPeril": "EQ",
            "eventRegions": ["US-CA"],
            "includeSweep": False,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["filteredOutLayerCount"] == 2
    assert body["scenarios"][0]["totalCededM"] == 0.0
    assert all(l["filteredOut"] is True and l["cededLossM"] == 0.0 for l in body["scenarios"][0]["layers"])
    # Rust deterministic trace also receives 0 ceded loss because flt-us-wind blocks US-CA-EQ
    assert body["deterministicTrace"]["totalCeded"] == 0.0


def test_portfolio_stress_test_and_backtest_slice_and_dice():
    client = TestClient(app)

    # 1. Historical HURDAT2 backtest (Hurricane Ian 2022) across full book
    r = client.post(
        "/api/exposure/portfolio/stress-test",
        json={
            "statuses": ["ALL"],
            "eventKind": "HURRICANE",
            "stormId": "AL092022",
        },
    )
    assert r.status_code == 200
    body = r.json()
    summary = body["summary"]
    assert summary["programmesEvaluated"] >= 39
    assert all(p["status"] not in {"EXPIRED", "DECLINED", "NTU"} for p in body["programmes"])
    expired = client.post(
        "/api/exposure/portfolio/stress-test",
        json={"statuses": ["EXPIRED"], "eventKind": "HURRICANE", "stormId": "AL092022"},
    )
    assert expired.status_code == 200
    assert expired.json()["summary"]["programmesEvaluated"] >= 1
    assert all(p["status"] == "EXPIRED" for p in expired.json()["programmes"])
    assert summary["totalGroundUpLossM"] > 0
    assert summary["programmesNoOverlap"] > 0
    assert summary["netBookLossM"] == round(max(0.0, summary["grossCededLossM"] - summary["retroRecoveryM"]), 2)
    assert len(body["byCounty"]) > 0
    assert len(body["byState"]) > 0
    assert any(st["state"] == "FL" for st in body["byState"])
    assert len(body["byOffice"]) >= 1
    assert len(body["byCedent"]) >= 1
    assert len(body["byStatus"]) >= 1
    assert len(body["byStructure"]) >= 1

    # Strict zero-overlap invariant: every NO_OVERLAP programme has $0 exposed TIV and $0 loss
    for p in body["programmes"]:
        if p["impactStatus"] == "NO_OVERLAP":
            assert p["exposedTivM"] == 0.0
            assert p["groundUpLossM"] == 0.0
            assert p["cededLossM"] == 0.0

    # 2. Custom synthetic hurricane wind field stress test across BOUND book
    gen = generate_parametric_wind_field(
        name="MIAMI CAT 5",
        landfall_lat=25.76,
        landfall_lon=-80.19,
        heading_deg=305.0,
        peak_wind_kt=150,
        rmax_nm=22.0,
        holland_b=1.4,
    )
    r_syn = client.post(
        "/api/exposure/portfolio/stress-test",
        json={
            "statuses": ["BOUND"],
            "eventKind": "HURRICANE",
            "customStorm": gen,
        },
    )
    assert r_syn.status_code == 200
    syn_body = r_syn.json()
    assert syn_body["summary"]["totalGroundUpLossM"] > 0
    assert syn_body["summary"]["grossCededLossM"] > 0
    assert syn_body["byCounty"][0]["state"] == "FL"

