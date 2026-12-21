"""Unit tests for custom drawn-shape deterministic stress and wildfire-only radius clause."""

from __future__ import annotations

import pytest

from app.exposure.wildfire_radius import (
    WildfireRadiusClauseRequest,
    evaluate_wildfire_radius_clause,
    extract_matched_wildfires,
    geodesic_circle_polygon,
    haversine_miles,
)
from app.exposure.portfolio_stress import (
    PortfolioStressTestRequest,
    compute_drawn_shape_tiv,
    run_portfolio_stress_test,
)
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, UpliftSet
from app.models.enums import ContractDirection, NodeType, PerilCode, ProgrammeStatus, StructureType
from app.models.phase1 import ContractFull


def _sample_contract(
    *,
    programme_id: str,
    cedent_name: str,
    perils: list[PerilCode],
    region_perils: list[str],
    limit: float = 25.0,
    attachment: float = 5.0,
) -> ContractFull:
    return ContractFull(
        programme_id=programme_id,
        cedent_name=cedent_name,
        programme_name=f"{cedent_name} Cat XL",
        treaty_year=2027,
        renewal_period="2027-01-01",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        structure=StructureType.OCC_XL,
        signed_line=0.5,
        written_line=0.5,
        limit=limit,
        attachment=attachment,
        deposit_premium=3.0,
        rol=0.12,
        sim_set_id="synth-cat-v1-100k",
        region_perils=region_perils,
        perils=perils,
        uplift_set=UpliftSet(uplift_set_id=f"upl-{programme_id}", name="Default"),
        graph=GraphSpec(
            graph_id=f"grp-{programme_id}",
            name="Simple XL",
            nodes=[
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="GU"),
                GraphNodeSpec(
                    node_id="l1",
                    node_type=NodeType.OCC_XL,
                    label="Layer 1",
                    params={
                        "occAttachment": attachment,
                        "occLimit": limit,
                        "placedShare": 0.5,
                    },
                ),
            ],
            edges=[GraphEdgeSpec(edge_id="e1", source="src", target="l1")],
        ),
    )


def test_haversine_and_geodesic_circle_radius_accuracy():
    # ~1 degree of latitude is ~69.055 statute miles
    dist = haversine_miles(34.0, -118.0, 35.0, -118.0)
    assert 68.5 <= dist <= 69.6

    circle = geodesic_circle_polygon(34.05, -118.25, 150.0, steps=72)
    assert circle["type"] == "Polygon"
    ring = circle["coordinates"][0]
    assert len(ring) == 73
    for lon, lat in ring:
        d = haversine_miles(34.05, -118.25, lat, lon)
        assert d == pytest.approx(150.0, abs=1.0)


def test_extract_matched_wildfires_respects_radius_miles():
    perimeters = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "Near Fire", "state": "CA", "acres": 12000},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [-118.6, 34.0], [-118.3, 34.0], [-118.3, 34.3], [-118.6, 34.3], [-118.6, 34.0]
                    ]],
                },
            },
            {
                "type": "Feature",
                "properties": {"name": "Far Fire", "state": "OR", "acres": 45000},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [-122.8, 44.0], [-122.4, 44.0], [-122.4, 44.3], [-122.8, 44.3], [-122.8, 44.0]
                    ]],
                },
            },
        ],
    }
    matched_150 = extract_matched_wildfires(34.05, -118.25, 150.0, perimeters=perimeters)
    assert [f["name"] for f in matched_150] == ["Near Fire"]

    matched_900 = extract_matched_wildfires(34.05, -118.25, 900.0, perimeters=perimeters)
    assert {f["name"] for f in matched_900} == {"Near Fire", "Far Fire"}


def test_wildfire_radius_clause_and_drawn_shape_stress():
    wf_deal = _sample_contract(
        programme_id="prog-wf-ca",
        cedent_name="Pacific Wildfire Mutual",
        perils=[PerilCode.WF],
        region_perils=["US-CA-WF"],
    )
    cs_deal = _sample_contract(
        programme_id="prog-cs-mw",
        cedent_name="Midwest Tornado Ins",
        perils=[PerilCode.CS],
        region_perils=["US-MW-CS"],
    )
    perimeters = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "SoCal Canyon Fire", "state": "CA", "acres": 25000},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [-119.5, 33.4], [-117.0, 33.4], [-117.0, 34.8], [-119.5, 34.8], [-119.5, 33.4]
                    ]],
                },
            }
        ],
    }

    rad_res = evaluate_wildfire_radius_clause(
        WildfireRadiusClauseRequest(
            center_lat=34.05,
            center_lon=-118.25,
            radius_miles=150.0,
            perimeters=perimeters,
        ),
        [wf_deal, cs_deal],
    )
    assert rad_res["summary"]["matchedFireCount"] == 1
    assert rad_res["radiusMiles"] == 150.0
    # Wildfire-only: Midwest Tornado Ins must not appear in WF radius results
    assert all(row["cedentName"] != "Midwest Tornado Ins" for row in rad_res["byClient"])

    # Drawn tornado shape over California/Midwest runs cleanly through stress engine
    shape = {
        "type": "Polygon",
        "coordinates": [[
            [-119.2, 33.5], [-117.2, 33.5], [-117.2, 34.7], [-119.2, 34.7], [-119.2, 33.5]
        ]],
    }
    # A programme with no stored exposure stays empty. The seeded California
    # wildfire deal is the one that actually has Los Angeles TIV inside this box.
    from app.main import CONTRACT_STORE

    seeded_wf = CONTRACT_STORE.get_contract("prog-syn-014")
    seeded_cs = CONTRACT_STORE.get_contract("prog-syn-011")
    assert seeded_wf is not None and seeded_cs is not None
    preview = compute_drawn_shape_tiv(geometry=shape, contracts=[seeded_wf, seeded_cs], peril="WF")
    assert preview["peril"] == "WF"
    assert preview["countiesTouched"] >= 1

    stress = run_portfolio_stress_test(
        PortfolioStressTestRequest(
            event_kind="SHAPE",
            event_name="Test Drawn Shape",
            shape_geometry=shape,
            shape_peril_tiv="WF",
            event_peril="WF",
            damage_ratio=0.35,
        ),
        [seeded_wf, seeded_cs],
    )
    assert stress["eventKind"] == "SHAPE"
    assert stress["eventPeril"] == "WF"
    assert stress["summary"]["programmesEvaluated"] >= 1
