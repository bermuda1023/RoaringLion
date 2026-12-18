"""Obs−GFS, Obs−ECMWF, and ECMWF−GFS wind-field alignment."""

from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient

from app.exposure.wind_diff import choose_ec_gfs_step, ecmwf_minus_gfs, obs_minus_model, sample_model_wind
from app.exposure.wind_field_map import WindGridCell, _choose_idw_step
from app.exposure.wind_forecast import ModelWindFrame, ModelWindGrid, WindCoord, choose_model_step
from app.main import app


LIVE_BBOX = (-98.0, 18.0, -72.0, 36.0)


def _obs_cell(lat: float, lon: float, wind_kt: float) -> WindGridCell:
    return WindGridCell(
        lat=lat,
        lon=lon,
        wind_kt=wind_kt,
        wind_dir_deg=90.0,
        sources=2,
        confidence=0.8,
        nearest_obs_km=20.0,
        dist_score=1.0,
        count_score=1.0,
        agreement_score=1.0,
        contributor_spread_kt=1.0,
    )


def _model_grid(
    model: str,
    west: float,
    south: float,
    east: float,
    north: float,
    step: float,
    wind_at,
) -> ModelWindGrid:
    cells: list[WindCoord] = []
    speeds: list[float | None] = []
    lat = south
    while lat <= north + 1e-9:
        lon = west
        while lon <= east + 1e-9:
            cells.append(WindCoord(lat=round(lat, 3), lon=round(lon, 3)))
            speeds.append(float(wind_at(lat, lon)))
            lon += step
        lat += step
    return ModelWindGrid(
        model=model,
        step_deg=step,
        cells=cells,
        frames=[
            ModelWindFrame(
                hour=0,
                valid_time_utc="2026-12-18T16:00:00Z",
                wind_kt=speeds,
                wind_dir_deg=[90.0] * len(speeds),
            )
        ],
    )


def _obs_lattice(west: float, south: float, east: float, north: float, step: float, wind_kt: float) -> list[WindGridCell]:
    cells: list[WindGridCell] = []
    lat = south
    while lat <= north + 1e-9:
        lon = west
        while lon <= east + 1e-9:
            cells.append(_obs_cell(round(lat, 3), round(lon, 3), wind_kt))
            lon += step
        lat += step
    return cells


def test_live_bbox_obs_and_model_steps_do_not_share_a_lattice():
    west, south, east, north = LIVE_BBOX
    obs_step = _choose_idw_step(west, south, east, north)
    model_step = choose_model_step(west, south, east, north)
    assert obs_step == 0.5
    assert model_step == 1.75

    obs = _obs_lattice(west, south, east, north, obs_step, 20.0)
    model = _model_grid("gfs", west, south, east, north, model_step, lambda _la, _lo: 12.0)
    legacy = 0
    model_keys = {f"{round(c.lat * 4)},{round(c.lon * 4)}" for c in model.cells}
    for cell in obs:
        if f"{round(cell.lat * 4)},{round(cell.lon * 4)}" in model_keys:
            legacy += 1
    assert legacy < len(obs) / 10
    diffs = obs_minus_model(obs, model)
    assert len(diffs) == len(obs)
    assert all(abs(c.wind_kt - 8.0) < 1e-6 for c in diffs)


def test_obs_minus_ecmwf_covers_observation_cells_between_model_nodes():
    obs = [
        _obs_cell(25.0, -90.0, 22.0),
        _obs_cell(25.5, -89.5, 18.0),
        _obs_cell(26.0, -89.0, 16.0),
    ]
    ecmwf = _model_grid("ecmwf", -91.0, 24.0, -87.5, 27.5, 1.75, lambda _la, _lo: 10.0)
    diffs = obs_minus_model(obs, ecmwf)
    assert len(diffs) == 3
    assert diffs[0].wind_kt == 12.0
    assert diffs[1].model_kt == 10.0
    assert diffs[1].obs_kt == 18.0


def test_ecmwf_minus_gfs_is_full_domain_and_signed():
    gfs = _model_grid("gfs", -90.0, 24.0, -86.5, 27.5, 1.75, lambda _la, _lo: 14.0)
    ecmwf = _model_grid("ecmwf", -90.0, 24.0, -86.5, 27.5, 1.75, lambda la, _lo: 20.0 if la >= 25.75 else 11.0)
    diffs = ecmwf_minus_gfs(ecmwf, gfs, west=-90.0, south=24.0, east=-86.5, north=27.5)
    assert len(diffs) > len(ecmwf.cells)
    by_key = {(c.lat, c.lon): c.wind_kt for c in diffs}
    # Interior points sit inside a complete bilinear stencil. The east/north
    # rim can fall back to IDW when the coarse model lattice is incomplete.
    assert by_key[(24.0, -88.25)] == -3.0
    assert by_key[(26.0, -88.25)] == 6.0
    steps = sorted({round(diffs[i + 1].lon - diffs[i].lon, 3) for i in range(len(diffs) - 1) if diffs[i].lat == diffs[i + 1].lat})
    assert steps == [0.25]


def test_live_bbox_ec_gfs_matches_obs_idw_step():
    west, south, east, north = LIVE_BBOX
    assert choose_ec_gfs_step(west, south, east, north) == 0.5
    assert _choose_idw_step(west, south, east, north) == 0.5
    gfs = _model_grid("gfs", west, south, east, north, 1.75, lambda _la, _lo: 14.0)
    ecmwf = _model_grid("ecmwf", west, south, east, north, 1.75, lambda _la, _lo: 18.0)
    diffs = ecmwf_minus_gfs(ecmwf, gfs, west=west, south=south, east=east, north=north)
    assert len(gfs.cells) == 165
    assert len(diffs) == 37 * 53
    assert all(abs(c.wind_kt - 4.0) < 1e-6 for c in diffs)
    lons = sorted({c.lon for c in diffs if c.lat == 18.0})
    assert round(lons[1] - lons[0], 3) == 0.5


def test_diff_helpers_return_empty_when_a_source_is_missing():
    obs = [_obs_cell(25.0, -90.0, 18.0)]
    empty = ModelWindGrid(model="gfs", step_deg=1.75, cells=[], frames=[])
    gfs = _model_grid("gfs", -91.0, 24.0, -89.0, 26.0, 1.0, lambda _la, _lo: 12.0)
    assert obs_minus_model(obs, empty) == []
    assert obs_minus_model([], gfs) == []
    assert ecmwf_minus_gfs(empty, gfs) == []
    assert sample_model_wind(empty, 25.0, -90.0) is None


def test_wind_diff_grid_api_obs_gfs_obs_ecmwf_and_ec_gfs():
    client = TestClient(app)
    obs = _obs_lattice(-90.0, 24.0, -88.0, 26.0, 0.5, 21.0)
    gfs = _model_grid("gfs", -90.0, 24.0, -88.0, 26.0, 1.0, lambda _la, _lo: 15.0)
    ecmwf = _model_grid("ecmwf", -90.0, 24.0, -88.0, 26.0, 1.0, lambda _la, _lo: 18.0)

    def fake_model(west, south, east, north, model_wire, **_kwargs):
        return gfs if model_wire == "gfs" else ecmwf

    with (
        patch("app.routes_live_weather.fetch_live_recon", return_value={"fixes": [], "activeStorms": []}),
        patch("app.routes_live_weather.wind_field_grid", return_value=(obs, 0.5, [])),
        patch("app.routes_live_weather.fetch_model_wind_grid", side_effect=fake_model),
    ):
        gfs_diff = client.get("/api/live/wind-diff-grid", params={"bbox": "-90,24,-88,26", "kind": "obs-gfs"})
        ec_diff = client.get("/api/live/wind-diff-grid", params={"bbox": "-90,24,-88,26", "kind": "obs-ecmwf"})
        model_diff = client.get("/api/live/wind-diff-grid", params={"bbox": "-90,24,-88,26", "kind": "ec-gfs"})
        bad = client.get("/api/live/wind-diff-grid", params={"bbox": "-90,24,-88,26", "kind": "obs-nam"})

    assert gfs_diff.status_code == 200
    gfs_body = gfs_diff.json()
    assert gfs_body["kind"] == "obs-gfs"
    assert gfs_body["counts"]["cells"] == len(obs)
    assert all(abs(c["windKt"] - 6.0) < 1e-6 for c in gfs_body["cells"])

    assert ec_diff.status_code == 200
    ec_body = ec_diff.json()
    assert ec_body["kind"] == "obs-ecmwf"
    assert ec_body["counts"]["cells"] == len(obs)
    assert all(abs(c["windKt"] - 3.0) < 1e-6 for c in ec_body["cells"])

    assert model_diff.status_code == 200
    model_body = model_diff.json()
    assert model_body["kind"] == "ec-gfs"
    assert model_body["stepDeg"] == 0.25
    assert model_body["counts"]["cells"] > len(ecmwf.cells)
    assert all(abs(c["windKt"] - 3.0) < 1e-6 for c in model_body["cells"])

    assert bad.status_code == 422


def test_wind_diff_grid_stays_empty_when_providers_are_down():
    client = TestClient(app)
    empty_model = ModelWindGrid(model="gfs", step_deg=1.75, cells=[], frames=[])
    with (
        patch("app.routes_live_weather.fetch_live_recon", return_value={"fixes": [], "activeStorms": []}),
        patch("app.routes_live_weather.wind_field_grid", return_value=([], 0.5, [])),
        patch("app.routes_live_weather.fetch_model_wind_grid", return_value=empty_model),
    ):
        r = client.get("/api/live/wind-diff-grid", params={"bbox": "-98,18,-72,36", "kind": "obs-gfs"})
        r2 = client.get("/api/live/wind-diff-grid", params={"bbox": "-98,18,-72,36", "kind": "ec-gfs"})
    assert r.status_code == 200
    assert r.json()["cells"] == []
    assert r2.status_code == 200
    assert r2.json()["cells"] == []
