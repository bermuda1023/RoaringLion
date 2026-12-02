"""Tests for Exposure Eclipse weather port routes, outer wind capping,
provider-down clean degradation, and James's constrained-shape TIV rule."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.exposure.atcf_adecks import ModelFix, ModelTrack
from app.exposure.ensemble_envelope import build_envelope
from app.exposure.ensemble_risk import ATLANTIC_COASTAL_STATES, compute_ensemble_risk
from app.exposure.hurdat2 import TrackPoint
from app.exposure.hurricane_impact import compute_storm_impact
from app.exposure.jma_typhoon import parse_storm
from app.exposure.wind_field_map import WindObs, advect_recon_obs, interpolate_obs
from app.exposure.wind_forecast import deep_layer_shear
from app.main import app


def test_wildfire_climatology_burn_density_grid():
    client = TestClient(app)
    for path in ("/api/hazards/wildfire", "/api/exposure/overlays/hazards/wildfire"):
        r = client.get(path)
        assert r.status_code == 200
        body = r.json()
        assert body["hazard"] == "wildfire"
        assert len(body["grid"]) > 500
        assert body["legend"]["title"]
        assert body["legend"]["rawMax"] > 0


def test_deep_layer_shear_math():
    # 200 hPa westerly 40 kt, 850 hPa easterly 10 kt -> 50 kt shear from west (270 deg)
    mag, deg = deep_layer_shear(10.0, 90.0, 40.0, 270.0)
    assert abs(mag - 50.0) < 0.2
    assert deg is not None and abs(deg - 270.0) < 1.0


def test_outer_parametric_wind_cap_caps_outer_field_only():
    # Synthetic Cat 4 track crossing South Florida
    track = [
        TrackPoint("2024-09-28T12:00:00Z", "", "HU", 25.5, -80.2, 130, 940, r64_quads=(60, 60, 60, 60)),
        TrackPoint("2024-09-28T18:00:00Z", "L", "HU", 26.2, -80.4, 125, 945, r64_quads=(60, 60, 60, 60)),
    ]
    uncapped = compute_storm_impact(track, storm_id="SYN-CAP-TEST")
    # Cap outer winds strictly to 40 kt
    capped = compute_storm_impact(track, storm_id="SYN-CAP-TEST", model_wind=lambda _lat, _lon: 40.0)
    assert len(uncapped.counties) > 0
    # Outer counties must have lower or equal max wind when NWP cap is active
    uncapped_by_id = {c.geoid: c.max_wind_kt for c in uncapped.counties}
    capped_by_id = {c.geoid: c.max_wind_kt for c in capped.counties}
    lowered = [
        gid for gid, w in uncapped_by_id.items()
        if capped_by_id.get(gid, 0) < w
    ]
    assert len(lowered) > 0, "NWP outer_wind_cap must cap outer parametric winds"


def test_sfmr_recon_advection_feeds_idw_grid():
    now = datetime(2024, 10, 9, 18, 0, tzinfo=timezone.utc)
    centers = [
        ("2024-10-09T15:00:00Z", 25.0, -84.0),
        ("2024-10-09T18:00:00Z", 26.0, -83.0),
    ]
    # Recon SFMR fix taken 1 hour earlier inside core -> should advect with storm center
    samples = [
        (25.7, -83.3, 115.0, 45.0, "2024-10-09T17:00:00Z", "AF304"),
    ]
    advected = advect_recon_obs(samples, centers, now)
    assert len(advected) == 1
    assert advected[0].source == "recon"
    assert advected[0].lat > 25.9
    assert advected[0].lon > -83.1

    # Blend recon + buoy into IDW grid
    buoy = WindObs(lat=25.5, lon=-82.5, wind_kt=40.0, wind_dir_deg=90.0, source="buoy", station_id="42003", observed_at="2024-10-09T17:50:00Z")
    cells = interpolate_obs(-84.0, 25.0, -82.0, 27.0, [buoy, *advected], step=0.5)
    assert len(cells) > 0
    assert max(c.wind_kt for c in cells) > 70.0


def test_atcf_ensemble_envelope_and_strike_probability():
    # 6 synthetic GEFS members passing near Miami-Dade (25.76, -80.19)
    tracks: list[ModelTrack] = []
    for i in range(6):
        offset = (i - 2.5) * 0.15
        tracks.append(
            ModelTrack(
                tech_id=f"AP{i + 1:02d}",
                label=f"GEFS member {i + 1:02d}",
                family="gefs_ens",
                init_cycle="2024-10-08T12Z",
                fixes=[
                    ModelFix(0, 22.0, -83.0, 80, 975),
                    ModelFix(24, 24.5 + offset, -81.2, 105, 955),
                    ModelFix(48, 26.2 + offset, -79.8, 115, 948),
                    ModelFix(72, 28.5 + offset, -78.5, 95, 962),
                ],
            )
        )
    env = build_envelope(tracks)
    assert env is not None
    assert env.members_used == 6
    assert len(env.ring) >= 4

    risk = compute_ensemble_risk(tracks, threshold_nm=60.0, coastal_states=ATLANTIC_COASTAL_STATES)
    assert risk.ensemble_total == 6
    assert len(risk.strike_by_county) > 0
    assert any(c.state_usps == "FL" and c.strike_probability > 0.5 for c in risk.strike_by_county)
    assert len(risk.intensity_by_lead) >= 3


def test_jma_typhoon_parser_builds_storm():
    forecast = [
        {"part": "title", "typhoonNumber": "2410", "name": {"en": "SHANSHAN", "jp": "サンサン"}},
        {
            "advancedHours": 0,
            "center": [31.5, 130.2],
            "track": {"typhoon": [[28.0, 131.0], [30.0, 130.5]]},
            "galeWarningArea": {"center": [31.5, 130.2], "radius": 300000},
        },
        {
            "advancedHours": 24,
            "center": [33.5, 132.0],
            "probabilityCircle": {"radius": 150000, "tangent": [[[31.5, 130.2], [33.5, 132.0]]]},
        },
    ]
    spec = [
        {"part": "title", "typhoonNumber": "2410", "name": {"en": "SHANSHAN", "jp": "サンサン"}},
        {
            "advancedHours": 0,
            "category": {"en": "TY", "jp": "台風"},
            "pressure": 935,
            "maximumWind": {"sustained": {"m/s": 50, "kt": 95}, "gust": {"m/s": 70, "kt": 135}},
        },
    ]
    storm = parse_storm("TC2410", forecast, spec)
    assert storm is not None
    assert storm.summary.name == "SHANSHAN"
    assert storm.summary.intensity_kt == 95
    assert len(storm.circles) >= 2
    assert len(storm.forecast) == 2


def test_live_routes_degrade_cleanly_when_providers_down():
    client = TestClient(app)

    with patch("app.exposure.wind_forecast._fetch_bulk_chunk", return_value=()):
        r_wm = client.get("/api/live/wind-model-grid", params={"bbox": "-84,24,-79,28", "model": "gfs"})
        assert r_wm.status_code == 200
        assert r_wm.json()["cells"] == []

        r_sh = client.get("/api/live/wind-shear-grid", params={"bbox": "-84,24,-79,28", "model": "ecmwf"})
        assert r_sh.status_code == 200
        assert r_sh.json()["cells"] == []

    with patch("app.exposure.wind_forecast._fetch_open_meteo_hourly", return_value=None):
        r_pf = client.get("/api/live/wind-forecast", params={"lat": 25.8, "lon": -80.2})
        assert r_pf.status_code == 200
        assert r_pf.json()["forecasts"] == []

    with patch("app.exposure.wind_forecast._fetch_open_meteo_daily", return_value=None):
        r_df = client.get("/api/live/daily-forecast", params={"lat": 25.8, "lon": -80.2})
        assert r_df.status_code == 200
        assert r_df.json()["models"] == []

    with patch("app.exposure.nhc_gtwo._download_kml", return_value=None):
        r_gtwo = client.get("/api/live/gtwo", params={"basin": "atl"})
        assert r_gtwo.status_code == 200
        assert r_gtwo.json()["areas"] == []

    with patch("app.exposure.sea_surface_temp._mur_csv", return_value=None):
        r_sst = client.get("/api/live/sst", params={"bbox": "-85,23,-78,28"})
        assert r_sst.status_code == 200
        assert r_sst.json()["source"] == "unavailable"
        assert r_sst.json()["points"] == []

    with patch("app.exposure.atcf_adecks._download_adeck", return_value=None):
        r_mod = client.get("/api/live/storms/AL142024/models")
        assert r_mod.status_code == 200
        assert r_mod.json()["tracks"] == []
        r_er = client.get("/api/live/storms/AL142024/ensemble-risk")
        assert r_er.status_code == 200
        assert r_er.json()["strikeByCounty"] == []

    with patch("app.exposure.jma_typhoon._get_json", return_value=None):
        r_jma = client.get("/api/live/jma-typhoons", params={"refresh": "true"})
        assert r_jma.status_code == 200
        assert r_jma.json()["typhoons"] == []


def test_nwm_inundation_enforces_bbox_limit_and_degrades_cleanly():
    client = TestClient(app)
    # Oversized CONUS bbox (> 25 sq deg) must be rejected with 422
    r_big = client.get("/api/live/flood/inundation", params={"bbox": "-125,24,-66,50"})
    assert r_big.status_code == 422

    # Small bbox degrades cleanly when upstream unreachable
    with patch("urllib.request.urlopen", side_effect=OSError("offline")):
        r_ok = client.get("/api/live/flood/inundation", params={"bbox": "-95.8,29.3,-94.8,30.1"})
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["available"] is False
        assert body["inundation"]["features"] == []


def test_constrained_shape_tiv_rule_enforced():
    """Verify James's standing data rule:
    - Pull location rows ONLY inside a small predefined shape (<= 25 sq deg)
    - Query only intersecting counties (never full book scan)
    - Exclude ILW industry TIV from client TIV
    - Reject oversized/CONUS-wide shapes with HTTP 422.
    """
    client = TestClient(app)

    # 1. Small predefined polygon over South Florida (~1.5 sq deg)
    small_fl_poly = {
        "type": "Polygon",
        "coordinates": [[
            [-80.8, 25.3],
            [-79.9, 25.3],
            [-79.9, 26.5],
            [-80.8, 26.5],
            [-80.8, 25.3],
        ]],
    }
    for endpoint in ("/api/exposure/shape-tiv", "/api/live/watches-warnings/exposure"):
        r = client.post(endpoint, json={"items": [{"label": "Hurricane Warning — SE FL", "geometry": small_fl_poly}]})
        assert r.status_code == 200
        body = r.json()
        assert body["shapeAreaDeg2"] < 2.0
        # Only a handful of intersecting FL counties queried (not all ~3,000 US counties)
        assert 1 <= body["countiesQueried"] < 30
        assert body["totalTivM"] >= 0.0
        # Ensure no ILW / Industry cedent leaked into client TIV
        for row in body["byClient"]:
            assert "industry" not in row["client"].lower()

    # 2. Oversized CONUS-wide polygon (> 25 sq deg) MUST be rejected with 422
    huge_conus_poly = {
        "type": "Polygon",
        "coordinates": [[
            [-120.0, 25.0],
            [-70.0, 25.0],
            [-70.0, 48.0],
            [-120.0, 48.0],
            [-120.0, 25.0],
        ]],
    }
    r_huge = client.post("/api/exposure/shape-tiv", json={"geometries": [huge_conus_poly]})
    assert r_huge.status_code == 422
    assert "limit" in r_huge.json()["detail"].lower()


def test_ibtracs_track_fields_present_beside_hurdat2():
    client = TestClient(app)
    r = client.get("/api/exposure/overlays/hurricanes", params={"search": "IAN", "yearMin": 2020, "yearMax": 2024})
    assert r.status_code == 200
    storms = r.json()["storms"]
    assert len(storms) >= 1
    ian = next(s for s in storms if s["stormId"] == "AL092022")
    # Curated IBTrACS RMW attaches cleanly alongside HURDAT2 track points
    assert any(pt.get("rmaxNm") is not None for pt in ian["track"])
