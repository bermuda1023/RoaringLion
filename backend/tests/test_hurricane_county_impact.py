"""County-level hurricane wind-field impact and loss (ExposureEclipse county_wind / hurricane_impact parity)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.exposure.hurdat2 import TrackPoint
from app.exposure.hurricane_impact import (
    DEFAULT_SSHWS_ASSUMPTIONS,
    CountyImpact,
    bands_from_winds,
    compute_storm_impact,
    county_geo,
    experienced_wind_kt,
    price_county,
)
from app.exposure.damage_curves import default_curve_set
from app.main import app

IAN_TRACK = (
    TrackPoint("2022-09-28T06:00:00Z", "", "HU", 25.6, -82.6, 135, 937, r64_quads=(40, 35, 25, 30)),
    TrackPoint("2022-09-28T12:00:00Z", "", "HU", 26.1, -82.5, 135, 937, r64_quads=(40, 35, 25, 30)),
    TrackPoint("2022-09-28T19:05:00Z", "L", "HU", 26.7, -82.2, 130, 940, r64_quads=(40, 35, 25, 30)),
    TrackPoint("2022-09-29T00:00:00Z", "", "HU", 27.4, -81.4, 95, 962, r64_quads=(30, 25, 20, 20)),
    TrackPoint("2022-09-29T12:00:00Z", "", "HU", 28.5, -80.4, 65, 982, r64_quads=(20, 15, 0, 0)),
)


def test_wind_profile_and_band_split_match_exposure_eclipse():
    # Inside Rmax the point felt Vmax; outside it decays to 64 kt at R64 and is clear beyond
    assert experienced_wind_kt(10.0, 130, 15.0, 40.0) == 130
    assert 64 <= experienced_wind_kt(39.0, 130, 15.0, 40.0) <= 66
    assert experienced_wind_kt(25.0, 130, 15.0, 40.0) > experienced_wind_kt(35.0, 130, 15.0, 40.0)

    bands = bands_from_winds([0, 0, 50, 70, 120])
    assert abs(sum(b["areaFraction"] for b in bands) - 1.0) < 1e-6
    assert {b["category"] for b in bands} == {-1, 0, 1, 4}


def test_ian_impact_splits_counties_by_wind_band_and_prices_each_slice():
    assert len(county_geo()) > 3000
    impact = compute_storm_impact(IAN_TRACK)
    names = {(c.name, c.state) for c in impact.counties}
    assert ("Lee", "FL") in names and ("Charlotte", "FL") in names
    assert all(c.state in {"FL"} for c in impact.counties)
    for c in impact.counties:
        assert abs(sum(b["areaFraction"] for b in c.wind_bands) - 1.0) < 1e-3
    assert impact.recon_rmax_share == 1.0
    layers = {f["properties"]["layer"] for f in impact.geojson["features"]}
    assert {"r64", "rmax", "track", "fix"} <= layers

    # A county mostly outside the eyewall is not stamped with the storm's peak ratio
    partial = CountyImpact(
        geoid="00000", geography_id="US-FL-00000", name="X", state="FL", lat=0, lon=0,
        max_wind_kt=130, max_category=4, closest_distance_nm=0, rmax_at_closest_nm=15, rmax_source="willoughby",
        wind_bands=[{"category": -1, "areaFraction": 0.8, "maxWindKt": 0}, {"category": 4, "areaFraction": 0.2, "maxWindKt": 130}],
        speed_bins=[{"mphLo": 141, "mphHi": 150, "category": 4, "areaFraction": 0.2, "maxWindKt": 130}],
    )
    curve = default_curve_set()
    mean, low, high = price_county(1000.0, partial, model="custom", assumptions=DEFAULT_SSHWS_ASSUMPTIONS, curve=curve, segment_weights={"RESIDENTIAL": 1.0})
    assert abs(mean - 1000.0 * 0.2 * 0.142) < 1e-6
    assert low < mean < high
    pcs_mean, pcs_low, pcs_high = price_county(1000.0, partial, model="pcs", assumptions=DEFAULT_SSHWS_ASSUMPTIONS, curve=curve, segment_weights={"RESIDENTIAL": 1.0})
    assert 0 < pcs_mean < 200.0 and pcs_low < pcs_mean < pcs_high
    half, _, _ = price_county(1000.0, partial, model="custom", assumptions=DEFAULT_SSHWS_ASSUMPTIONS, curve=curve, segment_weights={"RESIDENTIAL": 1.0}, exposed_fraction=0.5)
    assert abs(half - mean / 2) < 1e-9


def test_hurricane_impact_endpoint_for_deal_and_book_with_zero_overlap():
    client = TestClient(app)

    r_fl = client.post("/api/exposure/hurricanes/impact", json={"stormId": "AL092022", "scope": "deal", "programmeId": "prog-syn-001"})
    assert r_fl.status_code == 200
    fl = r_fl.json()
    s = fl["summary"]
    assert s["countiesImpacted"] > 5
    assert 0 < s["tivInFieldM"] < s["scopeTivM"]
    assert s["customLossM"] > 0 and s["pcsLossM"] > 0
    top = fl["counties"][0]
    assert top["state"] == "FL" and top["windBands"] and top["speedBins"]
    assert abs(sum(c["tivM"] for c in fl["counties"]) - s["tivInFieldM"]) < 0.5

    r_ca = client.post("/api/exposure/hurricanes/impact", json={"stormId": "AL092022", "scope": "deal", "programmeId": "prog-pacific-eq-27"})
    assert r_ca.status_code == 200
    assert r_ca.json()["summary"]["tivInFieldM"] == 0.0
    assert r_ca.json()["summary"]["customLossM"] == 0.0

    r_book = client.post("/api/exposure/hurricanes/impact", json={"stormId": "AL092022", "scope": "portfolio", "statuses": ["ALL"]})
    assert r_book.status_code == 200
    book = r_book.json()
    assert book["programmeCount"] >= 48
    assert book["summary"]["tivInFieldM"] > s["tivInFieldM"]
    assert any(c["programmeCount"] > 1 and c["byProgramme"] for c in book["counties"])

    assert client.post("/api/exposure/hurricanes/impact", json={"stormId": "AL092022", "scope": "deal"}).status_code == 422
    assert client.post("/api/exposure/hurricanes/impact", json={"stormId": "NOPE", "scope": "deal", "programmeId": "prog-syn-001"}).status_code == 404


def test_book_stress_test_ranks_real_counties_from_the_wind_field():
    client = TestClient(app)
    custom = client.post("/api/exposure/portfolio/stress-test", json={"statuses": ["ALL"], "eventKind": "HURRICANE", "stormId": "AL092022"}).json()
    pcs = client.post(
        "/api/exposure/portfolio/stress-test",
        json={"statuses": ["ALL"], "eventKind": "HURRICANE", "stormId": "AL092022", "damageModel": "pcs"},
    ).json()
    top_counties = [c["name"] for c in custom["byCounty"][:5]]
    assert any(n.startswith("Lee, FL") or n.startswith("Charlotte, FL") for n in top_counties)
    assert custom["summary"]["totalGroundUpLossM"] > 0
    assert pcs["summary"]["totalGroundUpLossM"] > 0
    assert pcs["summary"]["totalGroundUpLossM"] != custom["summary"]["totalGroundUpLossM"]


def test_portfolio_geography_detail_and_attribute_filters():
    client = TestClient(app)

    full = client.get("/api/exposure/portfolio", params={"statuses": "ALL"}).json()
    filtered = client.get(
        "/api/exposure/portfolio",
        params={"statuses": "ALL", "occupancies": "RESIDENTIAL", "constructions": "Wood", "yearBuilt": "Pre-1970"},
    ).json()
    assert 0 < filtered["totalTivM"] < full["totalTivM"]
    assert "byOccupancyM" in full and "byConstructionM" in full and "byYearBuiltM" in full and "byStoriesM" in full

    # State-level click (US-FL) returns every programme with Florida exposure
    fl = client.get("/api/exposure/portfolio/geography/US-FL", params={"statuses": "ALL"}).json()
    assert fl["level"] == "state"
    assert fl["programmeCount"] >= 3
    assert fl["totalTivM"] > 0
    assert abs(sum(p["shareOfAreaPct"] for p in fl["programmes"]) - 100.0) < 0.5
    assert fl["byConstructionM"] and fl["byYearBuiltM"] and fl["byStoriesM"]

    # County-level click (Miami-Dade US-FL-12086) returns every programme in Miami-Dade
    dade = client.get("/api/exposure/portfolio/geography/US-FL-12086", params={"statuses": "ALL"}).json()
    assert dade["level"] == "county"
    assert dade["programmeCount"] >= 3
    assert 0 < dade["totalTivM"] < fl["totalTivM"]


def _assert_mix_matches(deal_mix: dict, book_mix: dict) -> None:
    assert deal_mix and set(deal_mix) == set(book_mix)
    for key, value in deal_mix.items():
        assert abs(value - book_mix[key]) < 0.02


def test_deal_attribute_mixes_match_portfolio_for_the_same_programme():
    """Deal construction/age/stories mixes use the same weights as the portfolio pivot."""
    client = TestClient(app)

    commercial = client.get("/api/exposure/programmes/prog-syn-010")
    assert commercial.status_code == 200
    deal = commercial.json()
    book = client.get("/api/exposure/portfolio", params={"statuses": "ALL", "search": "prog-syn-010"}).json()
    assert book["programmeCount"] == 1
    tiv = deal["totalTivM"]
    assert tiv > 0
    # Commercial programmes are not the flat 42/29/17/12 split.
    assert deal["constructionMix"]["Wood"] == round(tiv * 0.14, 2)
    assert deal["constructionMix"]["Reinforced Concrete"] == round(tiv * 0.34, 2)
    assert deal["constructionMix"]["Steel"] == round(tiv * 0.24, 2)
    assert deal["constructionMix"]["Wood"] != round(tiv * 0.42, 2)
    _assert_mix_matches(deal["constructionMix"], book["byConstructionM"])
    _assert_mix_matches(deal["yearBuiltMix"], book["byYearBuiltM"])
    _assert_mix_matches(deal["storiesMix"], book["byStoriesM"])
    assert deal["storiesMix"]["8+ Stories"] == round(tiv * 0.28, 2)

    homeowners = client.get("/api/exposure/programmes/prog-syn-004").json()
    ho_book = client.get("/api/exposure/portfolio", params={"statuses": "ALL", "search": "prog-syn-004"}).json()
    assert ho_book["programmeCount"] == 1
    ho_tiv = homeowners["totalTivM"]
    assert homeowners["constructionMix"]["Wood"] == round(ho_tiv * 0.56, 2)
    _assert_mix_matches(homeowners["constructionMix"], ho_book["byConstructionM"])
    _assert_mix_matches(homeowners["yearBuiltMix"], ho_book["byYearBuiltM"])
    _assert_mix_matches(homeowners["storiesMix"], ho_book["byStoriesM"])

