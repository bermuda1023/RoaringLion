"""Tests for Exposure Eclipse weather port routes, outer wind capping,
provider-down clean degradation, and James's constrained-shape TIV rule."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.exposure.atcf_adecks import ModelFix, ModelTrack, OfficialFix
from app.exposure.ibtracs import lookup_ibtracs_fields
from app.exposure.nhc_gis import NHCForecastFix
from app.exposure.sea_surface_temp import clear_cache, latest_mur_time, sst_field
from app.exposure.wind_forecast import outer_cap_sample_points
from app.routes_live_weather import advect_live_recon, motion_centers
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


def test_strike_probability_counts_landfall_inside_24h():
    tracks = [
        ModelTrack(
            tech_id=f"AP{i + 1:02d}",
            label=f"GEFS member {i + 1:02d}",
            family="gefs_ens",
            init_cycle="2024-10-09T12Z",
            fixes=[
                ModelFix(0, 24.0, -81.6, 70, 990),
                ModelFix(12, 25.76, -80.19, 105, 960),
            ],
        )
        for i in range(4)
    ]
    risk = compute_ensemble_risk(tracks, threshold_nm=60.0, coastal_states=ATLANTIC_COASTAL_STATES)
    assert risk.ensemble_total == 4
    assert any(c.state_usps == "FL" and c.strike_probability > 0.5 for c in risk.strike_by_county)


def test_michael_curated_rmw_uses_2018_key():
    hit = lookup_ibtracs_fields("AL142018", "2018-10-10T06:00:00Z")
    assert hit is not None and hit.rmw_nm == 12.0
    assert lookup_ibtracs_fields("AL142018", "2020-10-10T06:00:00Z") is None


def test_live_sst_uses_latest_erddap_field():
    clear_cache()
    seen: dict[str, str] = {}

    def fake_csv(west, south, east, north, time_iso):
        seen["time"] = time_iso
        return (
            "time,latitude,longitude,sst\n"
            "UTC,degrees_north,degrees_east,degree_C\n"
            "2026-11-16T00:00:00Z,20.0,-60.0,28.4\n"
        )

    with (
        patch("app.exposure.sea_surface_temp.latest_mur_time", return_value="2026-11-16T00:00:00Z"),
        patch("app.exposure.sea_surface_temp._mur_csv", side_effect=fake_csv),
    ):
        pts, source = sst_field((-61.0, 19.0, -59.0, 21.0))
    assert source == "mur"
    assert seen["time"] == "2026-11-16T00:00:00Z"
    assert pts and pts[0].temp_c == 28.4

    with patch("app.exposure.sea_surface_temp.latest_mur_time", return_value=None):
        empty, down = sst_field((-61.0, 19.0, -59.0, 21.0))
    assert empty == []
    assert down == "unavailable"

    class _Body:
        def read(self):
            return b"time\nUTC\n2026-11-16T00:00:00Z\n"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    clear_cache()
    with patch("app.exposure.sea_surface_temp.urllib.request.urlopen", return_value=_Body()):
        assert latest_mur_time() == "2026-11-16T00:00:00Z"


def test_outer_cap_keeps_northern_end_of_a_long_track():
    track = [(10.0 + i * 0.5, -100.0 + i * 0.5) for i in range(81)]
    pts = outer_cap_sample_points(track)
    assert 1 <= len(pts) <= 80
    assert min(lat for lat, _lon in pts) < 14.0
    assert max(lat for lat, _lon in pts) > 46.0


def test_motion_centers_slide_sfmr_and_empty_history_drops_stale_fixes():
    official = [
        OfficialFix(0, 25.0, -84.0, 80, 980, "TS", None, None, None, None, "2024100915"),
        OfficialFix(3, 26.0, -83.0, 90, 970, "HU", None, None, None, None, "2024100915"),
    ]
    forecast = [
        NHCForecastFix(25.0, -84.0, 80, 0, ""),
        NHCForecastFix(27.0, -82.0, 100, 6, ""),
    ]
    centers = motion_centers(official, forecast)
    # A forecast with no advisory clock is not stamped onto the a-deck cycle.
    assert any(abs(lat - 26.0) < 0.05 for _iso, lat, _lon in centers)
    assert all(lat < 26.5 for _iso, lat, _lon in centers)
    now = datetime(2024, 10, 9, 18, 0, tzinfo=timezone.utc)
    samples = [(25.2, -83.8, 110.0, 40.0, "2024-10-09T15:30:00Z", "AF304")]
    assert advect_recon_obs(samples, [], now) == []
    moved = advect_recon_obs(samples, centers, now)
    assert len(moved) == 1
    assert moved[0].lat > 25.2
    assert moved[0].source == "recon"


def test_kmz_clock_anchors_forecast_not_a_newer_carq_cycle():
    # 3:00 PM EDT is 19:00 UTC. A CARQ cycle three hours later must not move the KMZ track.
    official = [
        OfficialFix(0, 25.4, -83.2, 95, 965, "HU", None, None, None, None, "2024100921"),
    ]
    forecast = [
        NHCForecastFix(25.0, -84.0, 80, 0, "3:00 PM EDT Wed Oct 09 2024"),
        NHCForecastFix(27.0, -82.0, 105, 6, "9:00 PM EDT Wed Oct 09 2024"),
    ]
    centers = {iso: (lat, lon) for iso, lat, lon in motion_centers(official, forecast)}
    assert centers["2024-10-09T19:00:00Z"] == (25.0, -84.0)
    assert centers["2024-10-10T01:00:00Z"] == (27.0, -82.0)
    assert "2024-10-10T03:00:00Z" not in centers
    assert centers["2024-10-09T21:00:00Z"] == (25.4, -83.2)

    # A-deck down: the local KMZ clock is still a center history, and later hours follow it.
    quiet = motion_centers([], [
        NHCForecastFix(25.0, -84.0, 80, 0, "8:00 PM EDT Tue Oct 08 2024"),
        NHCForecastFix(26.5, -82.5, 95, 12, ""),
    ])
    by_time = {iso: (lat, lon) for iso, lat, lon in quiet}
    assert by_time["2024-10-09T00:00:00Z"] == (25.0, -84.0)
    assert by_time["2024-10-09T12:00:00Z"] == (26.5, -82.5)
    assert motion_centers([], [NHCForecastFix(25.0, -84.0, 80, 0, "5 PM AST Thu Oct 10 2024")])[0][0] == "2024-10-10T21:00:00Z"


def test_wind_field_advects_each_flown_storm():
    recon = {
        "fixes": [
            {
                "lat": 25.2, "lon": -83.8, "surfaceKt": 110.0, "flDirDeg": 40.0,
                "observedAt": "2024-10-09T16:00:00Z", "aircraft": "AF304", "stormName": "MILTON",
            },
            {
                "lat": 31.4, "lon": -75.2, "surfaceKt": 90.0, "flDirDeg": 20.0,
                "observedAt": "2024-10-09T16:00:00Z", "aircraft": "NOAA42", "stormName": "HELENE",
            },
        ],
        "activeStorms": [
            {"stormId": "AL142024", "name": "MILTON", "lat": 25.0, "lon": -84.0},
            {"stormId": "AL092024", "name": "HELENE", "lat": 31.5, "lon": -75.0},
        ],
    }

    def fake_centers(storm_id: str):
        if storm_id == "AL142024":
            return [("2024-10-09T18:00:00Z", 25.5, -83.5)]
        if storm_id == "AL092024":
            return [("2024-10-09T18:00:00Z", 32.0, -74.5)]
        return []

    captured: list[tuple[str, list]] = []

    def fake_advect(samples, centers, now):
        captured.append((samples[0][5], list(centers)))
        return []

    with (
        patch("app.routes_live_weather.centers_for_storm", side_effect=fake_centers),
        patch("app.routes_live_weather.advect_recon_obs", side_effect=fake_advect),
    ):
        advect_live_recon(recon, datetime(2024, 10, 9, 18, tzinfo=timezone.utc))
    by_aircraft = {aircraft: centers for aircraft, centers in captured}
    assert by_aircraft["AF304"][0][2] == -83.5
    assert by_aircraft["NOAA42"][0][2] == -74.5


def test_live_routes_pass_forecast_and_official_centers_into_recon_advection():
    client = TestClient(app)
    official = [
        OfficialFix(0, 25.0, -84.0, 80, 980, "TS", None, None, None, None, "2024100915"),
        OfficialFix(12, 28.0, -81.0, 100, 960, "HU", None, None, None, None, "2024100915"),
    ]
    forecast = [
        NHCForecastFix(25.0, -84.0, 80, 0, ""),
        NHCForecastFix(29.0, -80.0, 110, 24, ""),
    ]
    recon = {
        "fixes": [{
            "lat": 25.2,
            "lon": -83.8,
            "surfaceKt": 100.0,
            "flDirDeg": 40.0,
            "observedAt": "2024-10-09T16:00:00Z",
            "aircraft": "AF304",
        }],
        "activeStorms": [{"stormId": "AL142024"}],
    }
    captured: list[list[tuple[str, float, float]]] = []

    def fake_advect(samples, centers, now):
        captured.append(list(centers))
        return []

    with (
        patch("app.routes_live_weather.fetch_live_recon", return_value=recon),
        patch("app.routes_live_weather.fetch_official_fixes", return_value=official),
        patch("app.routes_live_weather.fetch_forecast_track", return_value=forecast),
        patch("app.routes_live_weather.fetch_track_cone", return_value=[]),
        patch("app.routes_live_weather.fetch_wind_radii", return_value=[]),
        patch("app.routes_live_weather.fetch_peak_surge", return_value=[]),
        patch("app.routes_live_weather.fetch_active_nhc_storms", return_value=[{"stormId": "AL142024", "name": "MILTON", "lat": 25.0, "lon": -84.0, "intensityKt": 80, "classification": "HU", "isLive": True}]),
        patch("app.routes_live_weather.buoys_in_bbox", return_value=[]),
        patch("app.routes_live_weather.land_stations_in_bbox", return_value=[]),
        patch("app.routes_live_weather.sst_field", return_value=([], "unavailable")),
        patch("app.routes_live_weather._safe_alerts", return_value=([], None)),
        patch("app.routes_live_weather.wind_field_grid", return_value=([], 0.25, [])),
        patch("app.routes_live_weather.regrid_with_recon", return_value=None),
        patch("app.routes_live_weather.advect_recon_obs", side_effect=fake_advect),
    ):
        wind = client.get("/api/live/wind-field", params={"bbox": "-90,20,-70,35"})
        recon_r = client.get("/api/live/storms/AL142024/recon", params={"bbox": "-90,20,-70,35"})
        bundle = client.get("/api/live/storms/AL142024")
    assert wind.status_code == 200
    assert recon_r.status_code == 200
    assert bundle.status_code == 200
    assert len(captured) == 3
    for centers in captured:
        assert centers
        assert any(lat >= 28.0 for _iso, lat, _lon in centers)


def test_ibtracs_track_fields_present_beside_hurdat2():
    client = TestClient(app)
    r = client.get("/api/exposure/overlays/hurricanes", params={"search": "IAN", "yearMin": 2020, "yearMax": 2024})
    assert r.status_code == 200
    storms = r.json()["storms"]
    assert len(storms) >= 1
    ian = next(s for s in storms if s["stormId"] == "AL092022")
    # Curated IBTrACS RMW attaches cleanly alongside HURDAT2 track points
    assert any(pt.get("rmaxNm") is not None for pt in ian["track"])


def test_live_weather_memory_caps_and_streaming():
    import gzip
    import io
    import pytest
    from app.exposure.atcf_adecks import _ADECK_CACHE, fetch_model_tracks
    from app.exposure.marine_obs import _NWS_STATE_CACHE, _nws_stations_for_state
    from app.exposure.ttl_cache import PayloadTooLarge, iter_bounded_lines, read_bounded
    from app.exposure.wind_field_map import MAX_IDW_CELLS, _choose_idw_step

    # 1. Bounded readers reject oversized responses without buffering unbounded payloads
    with pytest.raises(PayloadTooLarge):
        read_bounded(io.BytesIO(b"x" * 1024), max_bytes=512)
    with pytest.raises(PayloadTooLarge):
        list(iter_bounded_lines(io.BytesIO(b"line\n" * 200), max_bytes=128))

    # 2. ATCF a-deck streams compressed gzip directly without caching giant decompressed blobs
    _ADECK_CACHE.clear()
    sample_lines = (
        "AL, 14, 2024100812, 03, AVNO, 000, 240N, 840W, 80, 975, HU\n"
        "AL, 14, 2024100812, 03, AVNO, 024, 265N, 825W, 100, 960, HU\n"
    ).encode("ascii")
    gz_payload = gzip.compress(sample_lines)
    with patch("app.exposure.atcf_adecks._download_adeck", return_value=gz_payload):
        tracks = fetch_model_tracks("AL142024")
    assert len(tracks) == 1
    assert tracks[0].tech_id == "AVNO"
    assert len(tracks[0].fixes) == 2

    # 3. IDW wind field coarsens step on wide bboxes so cell count stays bounded
    step = _choose_idw_step(-130.0, 10.0, -60.0, 55.0)
    nlat = int((55.0 - 10.0) / step) + 1
    nlon = int((-60.0 - (-130.0)) / step) + 1
    assert nlat * nlon <= MAX_IDW_CELLS

    # 4. NWS station cache strips bulky GeoJSON metadata to compact (coords, id, name)
    _NWS_STATE_CACHE.clear()
    fake_page = {
        "features": [
            {
                "id": "https://api.weather.gov/stations/KMIA",
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-80.29, 25.79]},
                "properties": {
                    "@id": "https://api.weather.gov/stations/KMIA",
                    "stationIdentifier": "KMIA",
                    "name": "Miami International Airport",
                    "forecast": "https://api.weather.gov/zones/forecast/FLZ173",
                    "county": "https://api.weather.gov/zones/county/FLC086",
                },
            }
        ]
    }
    with patch("app.exposure.marine_obs._nws_get", return_value=fake_page):
        stations = _nws_stations_for_state("FL")
    assert len(stations) == 1
    assert set(stations[0]["properties"].keys()) == {"stationIdentifier", "name"}
    assert "forecast" not in stations[0]["properties"]


def test_atcf_selects_newest_cycles_past_32mb_without_holding_full_decompressed_file():
    import gzip
    from app.exposure.atcf_adecks import (
        _ADECK_CACHE,
        fetch_model_tracks,
        fetch_official_fixes,
        list_available_cycles,
    )

    _ADECK_CACHE.clear()
    # Build a >34 MB decompressed chronological ATCF file where older cycles
    # occupy the first 34 MB and the newest cycle sits at the very end.
    old_line = b"AL, 14, 2024100100, 03, AVNO, 000, 180N, 750W, 45, 1002, TS, 34, NEQ, 0, 0, 0, 0\n"
    repeat_count = (34 * 1024 * 1024) // len(old_line) + 1
    tail = (
        b"AL, 14, 2024100912, 03, AVNO, 000, 245N, 835W, 120, 945, HU\n"
        b"AL, 14, 2024100912, 03, AVNO, 024, 270N, 820W, 130, 938, HU\n"
        b"AL, 14, 2024100912, 03, OFCL, 000, 245N, 835W, 125, 942, HU\n"
        b"AL, 14, 2024100912, 03, OFCL, 012, 260N, 827W, 130, 940, HU\n"
    )
    buf = gzip.compress(old_line * repeat_count + tail, compresslevel=1)
    assert len(buf) < 4 * 1024 * 1024

    with patch("app.exposure.atcf_adecks._download_adeck", return_value=buf):
        tracks = fetch_model_tracks("AL142024")
        official = fetch_official_fixes("AL142024")
        cycles = list_available_cycles("AL142024")

    by_tech = {t.tech_id: t for t in tracks}
    assert set(by_tech.keys()) == {"OFCL", "AVNO"}
    assert all(t.init_cycle == "2024-10-09T12Z" for t in tracks)
    assert [f.hours_out for f in by_tech["AVNO"].fixes] == [0, 24]
    assert len(official) == 2
    assert official[0].init_cycle == "2024100912"
    assert cycles[0] == "2024-10-09T12Z"


def test_nws_alerts_stream_and_slim_large_payload_above_4mb():
    import io
    import json
    from app.exposure import overlays
    from app.exposure.weather_alerts import MAX_RING_VERTICES, fetch_active_alerts

    # Construct a >5 MB GeoJSON feed with bulky irrelevant alerts up front and
    # Hurricane Warning + Flash Flood Warning with a 500-vertex ring at the end.
    bulky_prose = "X" * 16_000
    irrelevant_feat = json.dumps({
        "id": "irrelevant",
        "type": "Feature",
        "geometry": None,
        "properties": {
            "id": "irrelevant",
            "event": "Heat Advisory",
            "headline": "Heat Advisory",
            "severity": "Moderate",
            "description": bulky_prose,
        },
    })
    big_ring = [[-80.5 + (i % 50) * 0.01, 25.5 + (i // 50) * 0.01] for i in range(500)]
    big_ring.append(big_ring[0])
    hurricane_feat = json.dumps({
        "id": "hw-1",
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [big_ring]},
        "properties": {
            "id": "hw-1",
            "event": "Hurricane Warning",
            "headline": "Hurricane Warning for South Florida",
            "severity": "Extreme",
            "urgency": "Immediate",
            "certainty": "Observed",
            "areaDesc": "Miami-Dade",
            "description": bulky_prose,
        },
    })
    flood_feat = json.dumps({
        "id": "ff-1",
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [big_ring]},
        "properties": {
            "id": "ff-1",
            "event": "Flash Flood Warning",
            "headline": "Flash Flood Warning for Broward",
            "severity": "Severe",
            "areaDesc": "Broward",
            "description": bulky_prose,
        },
    })
    # 330 * ~16 KB > 5.2 MB raw GeoJSON
    raw_geojson = (
        '{"type":"FeatureCollection","features":['
        + ",".join([irrelevant_feat] * 330 + [hurricane_feat, flood_feat])
        + "]}"
    ).encode("utf-8")
    assert len(raw_geojson) > 5 * 1024 * 1024

    class _StreamResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with patch("app.exposure.weather_alerts.urllib.request.urlopen", return_value=_StreamResp(raw_geojson)):
        alerts = fetch_active_alerts()
    events = {a.event for a in alerts}
    assert "Hurricane Warning" in events
    assert "Flash Flood Warning" in events
    hw = next(a for a in alerts if a.event == "Hurricane Warning")
    assert hw.geometry is not None
    assert len(hw.geometry["coordinates"][0]) <= MAX_RING_VERTICES
    assert hw.geometry["coordinates"][0][0] == hw.geometry["coordinates"][0][-1]

    # Also verify overlays.fetch_live_flood streams >5 MB via httpx.Client.stream without blanking
    overlays._LIVE_CACHE.clear()

    class _FakeHttpxStream:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self, chunk_size=65_536):
            for i in range(0, len(raw_geojson), chunk_size):
                yield raw_geojson[i : i + chunk_size]

    with patch("httpx.Client.stream", return_value=_FakeHttpxStream()):
        flood = overlays.fetch_live_flood(min_severity="Minor")
    assert flood["live"] is True
    assert flood["counts"]["alerts"] == 1
    assert flood["alerts"]["features"][0]["properties"]["event"] == "Flash Flood Warning"
    assert len(flood["alerts"]["features"][0]["geometry"]["coordinates"][0]) <= MAX_RING_VERTICES


def test_firms_capped_result_is_cached_and_marked_partial():
    import io
    from app.exposure import live_wildfire

    live_wildfire._FIRMS_CACHE.clear()
    rows = ["latitude,longitude,bright_ti4,frp,confidence,satellite,acq_date,acq_time"]
    for i in range(12):
        rows.append(f"34.{i:02d},-118.{i:02d},330.0,25.5,nominal,N20,2026-12-02,1200")
    csv_bytes = ("\n".join(rows) + "\n").encode("utf-8")

    calls = 0

    def _fake_urlopen(*args, **kwargs):
        nonlocal calls
        calls += 1

        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _Resp(csv_bytes)

    with (
        patch.object(live_wildfire, "MAX_STORED_FIRES", 5),
        patch("app.exposure.live_wildfire.urllib.request.urlopen", side_effect=_fake_urlopen),
    ):
        fires_1, note_1 = live_wildfire.fetch_firms_active_fires(map_key="test-key", day_range=1)
        fires_2, note_2 = live_wildfire.fetch_firms_active_fires(map_key="test-key", day_range=1)

    assert len(fires_1) == 5
    assert note_1 is not None and "partial" in note_1.lower()
    assert calls == 1, "Capped FIRMS result must be cached instead of re-downloading on every request"
    assert len(fires_2) == 5
    assert note_2 == note_1
