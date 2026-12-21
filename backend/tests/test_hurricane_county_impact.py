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
    # ALL is active deals only. This count is those active programmes that have
    # geography inside the storm after hedges are dropped. The seeded book
    # matches 34. It is not every contract, and it is not the old all-status floor.
    assert book["programmeCount"] == 34
    hedge_ids = {
        c["programmeId"]
        for c in client.get("/api/contracts").json()
        if c.get("isHedge") or c.get("direction") in {"EXTERNAL_RETRO", "INTERNAL_CEDED"}
    }
    book_prog_ids = {
        p["programmeId"]
        for county in book["counties"]
        for p in county.get("byProgramme", [])
    }
    assert hedge_ids.isdisjoint(book_prog_ids)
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


def test_map_drilldown_hurricane_impact_and_stress_reconcile_exactly():
    """Map county TIV, geography drilldown, hurricane impact, and portfolio stress share one county source of truth."""
    client = TestClient(app)

    # 1. Deal View (prog-farmers-us-26 + Hurricane Andrew AL041992)
    deal = client.get("/api/exposure/programmes/prog-farmers-us-26").json()
    deal_geos = {g["geographyId"]: g for g in deal["geographies"]}
    imp_deal = client.post(
        "/api/exposure/hurricanes/impact",
        json={"stormId": "AL041992", "scope": "deal", "programmeId": "prog-farmers-us-26"},
    ).json()
    imp_deal_counties = {c["geographyId"]: c for c in imp_deal["counties"]}
    for gid in ("US-FL-12086", "US-FL-12087"):
        assert gid in deal_geos and gid in imp_deal_counties
        assert abs(deal_geos[gid]["tivM"] - imp_deal_counties[gid]["tivM"]) < 0.02
        by_prog = imp_deal_counties[gid]["byProgramme"]
        assert len(by_prog) == imp_deal_counties[gid]["programmeCount"] == 1
        assert abs(sum(p["tivM"] for p in by_prog) - imp_deal_counties[gid]["tivM"]) < 0.02

    # 2. Hurricane impact's own county arithmetic, independent of the map's ALL book.
    imp_port = client.post(
        "/api/exposure/hurricanes/impact",
        json={"stormId": "AL041992", "scope": "portfolio", "statuses": ["ALL"]},
    ).json()
    imp_port_md = next(c for c in imp_port["counties"] if c["geographyId"] == "US-FL-12086")
    assert len(imp_port_md["byProgramme"]) == imp_port_md["programmeCount"]
    assert abs(sum(p["tivM"] for p in imp_port_md["byProgramme"]) - imp_port_md["tivM"]) < 0.2
    assert abs(sum(p["lossMeanM"] for p in imp_port_md["byProgramme"]) - imp_port_md["lossMeanM"]) < 0.05
    assert abs(sum(p["pcsLossM"] for p in imp_port_md["byProgramme"]) - imp_port_md["pcsLossM"]) < 0.05

    # 3. Portfolio View with property attribute + region filters
    flt_qs = {"statuses": "BOUND", "occupancies": "RESIDENTIAL", "constructions": "Wood", "regions": "US-FL"}
    f_port = client.get("/api/exposure/portfolio", params=flt_qs).json()
    f_port_md = next(f for f in f_port["mapFeatures"] if f["geographyId"] == "US-FL-12086")
    f_geo_md = client.get("/api/exposure/portfolio/geography/US-FL-12086", params=flt_qs).json()
    f_imp = client.post(
        "/api/exposure/hurricanes/impact",
        json={
            "stormId": "AL041992",
            "scope": "portfolio",
            "statuses": ["BOUND"],
            "occupancies": ["RESIDENTIAL"],
            "constructions": ["Wood"],
            "regions": ["US-FL"],
        },
    ).json()
    f_imp_md = next(c for c in f_imp["counties"] if c["geographyId"] == "US-FL-12086")
    assert abs(f_port["totalTivM"] - f_imp["summary"]["scopeTivM"]) < 0.05
    assert abs(f_port_md["tivM"] - f_geo_md["totalTivM"]) < 0.02
    assert abs(f_port_md["tivM"] - f_imp_md["tivM"]) < 0.02

    # 4. Region-group filter (US-SE) matches its constituent states (NC/SC/GA/AL)
    se_port = client.get("/api/exposure/portfolio", params={"statuses": "ALL", "regions": "US-SE"}).json()
    assert se_port["totalTivM"] > 0 and len(se_port["mapFeatures"]) > 50


def _mix_shares(mix: dict[str, float]) -> dict[str, float]:
    total = sum(mix.values())
    assert total > 0
    return {k: v / total for k, v in mix.items()}


def test_programme_geography_detail_recomputes_all_five_mixes_and_reconciles():
    """Clicking different states or counties in Deal View recomputes all 5 mixes for that geography."""
    client = TestClient(app)

    deal = client.get("/api/exposure/programmes/prog-farmers-us-27").json()
    fl = client.get("/api/exposure/programmes/prog-farmers-us-27/geography/US-FL").json()
    tx = client.get("/api/exposure/programmes/prog-farmers-us-27/geography/US-TX").json()
    dade = client.get("/api/exposure/programmes/prog-farmers-us-27/geography/US-FL-12086").json()
    orange = client.get("/api/exposure/programmes/prog-farmers-us-27/geography/US-FL-12095").json()

    # 1. State and county totals reconcile strictly to the clicked geography (never the whole deal restated)
    assert fl["level"] == "state"
    assert tx["level"] == "state"
    assert dade["level"] == "county"
    assert orange["level"] == "county"
    assert 0 < dade["totalTivM"] < fl["totalTivM"] < deal["totalTivM"]
    assert 0 < orange["totalTivM"] < fl["totalTivM"] < deal["totalTivM"]
    assert 0 < tx["totalTivM"] < deal["totalTivM"]

    # 2. All 5 mixes (construction, distance to coast, property age, occupancy, stories) are present and reconcile
    mix_keys = ("byConstructionM", "byCoastalBandM", "byYearBuiltM", "byOccupancyM", "byStoriesM")
    for geo in (fl, tx, dade, orange):
        for mk in mix_keys:
            assert geo[mk], f"Missing {mk} for {geo['geographyId']}"
            assert abs(sum(geo[mk].values()) - geo["totalTivM"]) < 0.15, (
                f"{mk} sum {sum(geo[mk].values())} != totalTivM {geo['totalTivM']} for {geo['geographyId']}"
            )

    # 3. Different states and different counties return different mixes (both dollars AND percentage shares)
    assert fl["byConstructionM"] != tx["byConstructionM"]
    assert fl["byCoastalBandM"] != tx["byCoastalBandM"]
    assert fl["byYearBuiltM"] != tx["byYearBuiltM"]
    assert fl["byOccupancyM"] != tx["byOccupancyM"]
    assert fl["byStoriesM"] != tx["byStoriesM"]

    for mk in ("byConstructionM", "byYearBuiltM", "byOccupancyM", "byStoriesM"):
        fl_sh = _mix_shares(fl[mk])
        tx_sh = _mix_shares(tx[mk])
        assert any(abs(fl_sh[k] - tx_sh.get(k, 0.0)) > 0.005 for k in fl_sh), (
            f"{mk} shares must differ between US-FL and US-TX"
        )
        dade_sh = _mix_shares(dade[mk])
        orange_sh = _mix_shares(orange[mk])
        assert any(abs(dade_sh[k] - orange_sh.get(k, 0.0)) > 0.005 for k in dade_sh), (
            f"{mk} shares must differ between Miami-Dade and Orange County"
        )

    # Miami-Dade is at the coast while Orange County is +10 miles inland
    assert set(dade["byCoastalBandM"].keys()) == {"a=> At the Coast"}
    assert set(orange["byCoastalBandM"].keys()) == {"g=> +10 Miles from Coast"}

    # 4. Property attribute & peril filters narrow the clicked geography detail consistently
    fl_wood = client.get(
        "/api/exposure/programmes/prog-farmers-us-27/geography/US-FL",
        params={"constructions": "Wood", "occupancies": "RESIDENTIAL"},
    ).json()
    assert 0 < fl_wood["totalTivM"] < fl["totalTivM"]
    assert set(fl_wood["byConstructionM"].keys()) == {"Wood"}
    assert set(fl_wood["byOccupancyM"].keys()) == {"RESIDENTIAL"}
    assert abs(fl_wood["byConstructionM"]["Wood"] - fl_wood["totalTivM"]) < 0.05


def test_portfolio_geography_detail_differs_across_geographies_and_includes_all_five_mixes():
    """Portfolio geography detail returns distinct mixes across states/counties and keeps industry TIV separate."""
    client = TestClient(app)

    fl = client.get("/api/exposure/portfolio/geography/US-FL", params={"statuses": "ALL"}).json()
    ca = client.get("/api/exposure/portfolio/geography/US-CA", params={"statuses": "ALL"}).json()
    dade = client.get("/api/exposure/portfolio/geography/US-FL-12086", params={"statuses": "ALL"}).json()
    orange = client.get("/api/exposure/portfolio/geography/US-FL-12095", params={"statuses": "ALL"}).json()

    mix_keys = ("byConstructionM", "byCoastalBandM", "byYearBuiltM", "byOccupancyM", "byStoriesM")
    for geo in (fl, ca, dade, orange):
        assert geo["totalTivM"] > 0
        for mk in mix_keys:
            assert geo[mk], f"Missing {mk} for {geo['geographyId']}"
            assert abs(sum(geo[mk].values()) - geo["totalTivM"]) < 0.25

    # Two states with different underlying books must return different percentage mixes
    for mk in ("byConstructionM", "byYearBuiltM", "byOccupancyM", "byStoriesM"):
        fl_sh = _mix_shares(fl[mk])
        ca_sh = _mix_shares(ca[mk])
        assert any(abs(fl_sh[k] - ca_sh.get(k, 0.0)) > 0.01 for k in fl_sh), (
            f"{mk} shares must differ between US-FL and US-CA"
        )

    # County totals stay strictly below state totals and reflect their own coastal band
    assert 0 < dade["totalTivM"] < fl["totalTivM"]
    assert 0 < orange["totalTivM"] < fl["totalTivM"]
    assert set(dade["byCoastalBandM"].keys()) == {"a=> At the Coast"}
    assert set(orange["byCoastalBandM"].keys()) == {"g=> +10 Miles from Coast"}

    # Industry TIV is reported separately and never contaminates portfolio client TIV
    assert fl["industryTivM"] is not None and fl["industryTivM"] > fl["totalTivM"]
    assert dade["industryTivM"] is not None and dade["industryTivM"] < fl["industryTivM"]


_RETIRED = {"EXPIRED", "DECLINED", "NTU"}
_MIAMI_SHAPE = {
    "type": "Polygon",
    "coordinates": [[
        [-80.8, 25.4],
        [-80.2, 25.4],
        [-80.2, 25.9],
        [-80.8, 25.9],
        [-80.8, 25.4],
    ]],
}


def test_map_hurricane_and_stress_share_one_all_book_tiv():
    """All, and a request that sends no status, are the active book on every exposure screen.

    The status chips still count expired, declined, and NTU deals so those statuses can be
    selected. The TIV-by-status histogram is the book on the map.
    """
    client = TestClient(app)
    port = client.get("/api/exposure/portfolio", params={"statuses": "ALL"}).json()
    plain = client.get("/api/exposure/portfolio").json()
    assert plain["statusScope"] == port["statusScope"] == "active"
    assert plain["totalTivM"] == port["totalTivM"]
    assert plain["programmeCount"] == port["programmeCount"]
    assert plain["byStatusM"] == port["byStatusM"]
    assert abs(sum(port["byStatusM"].values()) - port["totalTivM"]) < 0.05
    assert not _RETIRED.intersection(port["byStatusM"])
    assert _RETIRED <= set(port["statusCounts"])
    assert all(c["status"] not in _RETIRED for c in port["clients"])
    assert abs(sum(f["tivM"] for f in port["mapFeatures"]) - port["totalTivM"]) < 0.05

    impact = client.post(
        "/api/exposure/hurricanes/impact",
        json={"stormId": "AL041992", "scope": "portfolio", "statuses": ["ALL"]},
    ).json()
    impact_plain = client.post(
        "/api/exposure/hurricanes/impact",
        json={"stormId": "AL041992", "scope": "portfolio"},
    ).json()
    stress = client.post(
        "/api/exposure/portfolio/stress-test",
        json={"statuses": ["ALL"], "eventKind": "HURRICANE", "stormId": "AL041992"},
    ).json()
    stress_plain = client.post(
        "/api/exposure/portfolio/stress-test",
        json={"eventKind": "HURRICANE", "stormId": "AL041992"},
    ).json()
    assert abs(port["totalTivM"] - impact["summary"]["scopeTivM"]) < 0.05
    assert abs(port["totalTivM"] - impact_plain["summary"]["scopeTivM"]) < 0.05
    assert abs(port["totalTivM"] - stress["summary"]["totalBookTivM"]) < 0.05
    assert abs(port["totalTivM"] - stress_plain["summary"]["totalBookTivM"]) < 0.05
    active_ids = {c["programmeId"] for c in port["clients"]}
    impact_ids = {p["programmeId"] for county in impact["counties"] for p in county["byProgramme"]}
    assert impact_ids <= active_ids
    assumed = {p["programmeId"] for p in stress["programmes"] if p["direction"] == "ASSUMED"}
    assert assumed == active_ids
    assert all(p["status"] not in _RETIRED for p in stress["programmes"])
    assert any(p["direction"] == "EXTERNAL_RETRO" for p in stress["programmes"])

    miami = next(f for f in port["mapFeatures"] if f["geographyId"] == "US-FL-12086")
    drill = client.get("/api/exposure/portfolio/geography/US-FL-12086", params={"statuses": "ALL"}).json()
    drill_plain = client.get("/api/exposure/portfolio/geography/US-FL-12086").json()
    impact_miami = next(c for c in impact["counties"] if c["geographyId"] == "US-FL-12086")
    stress_miami = next(c for c in stress["byCounty"] if c["geographyId"] == "US-FL-12086")
    assert abs(miami["tivM"] - drill["totalTivM"]) < 0.02
    assert abs(drill["totalTivM"] - drill_plain["totalTivM"]) < 0.02
    assert abs(miami["tivM"] - impact_miami["tivM"]) < 0.02
    assert abs(miami["tivM"] - stress_miami["exposedTivM"]) < 0.02
    # All is the active book on every screen. Miami-Dade has six of those deals.
    assert (
        miami["programmeCount"]
        == drill["programmeCount"]
        == impact_miami["programmeCount"]
        == stress_miami["programmeCount"]
        == 6
    )
    assert len(impact_miami["byProgramme"]) == impact_miami["programmeCount"]
    assert not active_ids.isdisjoint(p["programmeId"] for p in impact_miami["byProgramme"])

    retired = client.get("/api/exposure/portfolio", params={"statuses": "EXPIRED,DECLINED,NTU"}).json()
    assert retired["totalTivM"] > 0
    assert all(c["status"] in _RETIRED for c in retired["clients"])
    expired_impact = client.post(
        "/api/exposure/hurricanes/impact",
        json={"stormId": "AL041992", "scope": "portfolio", "statuses": ["EXPIRED"]},
    ).json()
    expired_miami = next(c for c in expired_impact["counties"] if c["geographyId"] == "US-FL-12086")
    assert any(p["programmeId"] == "prog-farmers-us-26" for p in expired_miami["byProgramme"])
    assert all(p["programmeId"] not in active_ids for p in expired_miami["byProgramme"])

    shape_body = {"geometry": _MIAMI_SHAPE}
    drawn = client.post("/api/exposure/drawn-shape-tiv", json={**shape_body, "statuses": ["ALL"]}).json()
    drawn_plain = client.post("/api/exposure/drawn-shape-tiv", json=shape_body).json()
    drawn_expired = client.post(
        "/api/exposure/drawn-shape-tiv", json={**shape_body, "statuses": ["EXPIRED"]}
    ).json()
    assert drawn["totalTivM"] == drawn_plain["totalTivM"]
    assert "prog-farmers-us-26" not in {p["programmeId"] for p in drawn["byProgramme"]}
    assert "prog-farmers-us-26" in {p["programmeId"] for p in drawn_expired["byProgramme"]}

    wf = {"centerLat": 34.05, "centerLon": -118.25, "radiusMiles": 250}
    wildfire = client.post("/api/exposure/wildfire/radius-clause", json={**wf, "statuses": ["ALL"]}).json()
    wildfire_plain = client.post("/api/exposure/wildfire/radius-clause", json=wf).json()
    wildfire_expired = client.post(
        "/api/exposure/wildfire/radius-clause", json={**wf, "statuses": ["EXPIRED"]}
    ).json()
    assert wildfire["summary"]["totalCircleTivM"] == wildfire_plain["summary"]["totalCircleTivM"]
    assert wildfire["summary"]["totalCircleTivM"] > 0
    circle_ids = {p["programmeId"] for p in wildfire["byProgramme"]}
    assert circle_ids <= active_ids
    assert not circle_ids.intersection(p["programmeId"] for p in wildfire_expired["byProgramme"])



