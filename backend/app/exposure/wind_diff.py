"""Align observed IDW and NWP wind grids, then difference them.

The live map fetches Obs IDW on a finer lattice than GFS/ECMWF (Open-Meteo
location budget). Diff overlays sample the model field at every observed
cell instead of requiring identical grid nodes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.exposure.wind_field_map import WindGridCell
from app.exposure.wind_forecast import ModelWindGrid

DIFF_KINDS = ("obs-gfs", "obs-ecmwf", "ec-gfs")


@dataclass(slots=True, frozen=True)
class WindDiffCell:
    lat: float
    lon: float
    wind_kt: float
    wind_dir_deg: float | None
    sources: int = 0
    confidence: float | None = None
    nearest_obs_km: float | None = None
    dist_score: float | None = None
    count_score: float | None = None
    agreement_score: float | None = None
    contributor_spread_kt: float | None = None
    obs_kt: float | None = None
    model_kt: float | None = None
    gfs_kt: float | None = None
    ecmwf_kt: float | None = None


def _coord_key(lat: float, lon: float) -> tuple[float, float]:
    return (round(lat, 3), round(lon, 3))


def model_wind_lookup(grid: ModelWindGrid) -> dict[tuple[float, float], float]:
    """Hour-0 wind speeds keyed by rounded lat/lon. Missing samples stay absent."""
    if not grid.cells or not grid.frames:
        return {}
    speeds = grid.frames[0].wind_kt
    lookup: dict[tuple[float, float], float] = {}
    for i, cell in enumerate(grid.cells):
        if i >= len(speeds):
            break
        kt = speeds[i]
        if kt is None:
            continue
        lookup[_coord_key(cell.lat, cell.lon)] = float(kt)
    return lookup


def _grid_origin(lookup: dict[tuple[float, float], float]) -> tuple[float, float] | None:
    if not lookup:
        return None
    lats = [lat for lat, _lon in lookup]
    lons = [lon for _lat, lon in lookup]
    return min(lats), min(lons)


def sample_model_wind(
    grid: ModelWindGrid,
    lat: float,
    lon: float,
    lookup: dict[tuple[float, float], float] | None = None,
) -> float | None:
    """Bilinear sample of a model grid, with IDW fallback when a corner is missing."""
    table = lookup if lookup is not None else model_wind_lookup(grid)
    if not table:
        return None
    origin = _grid_origin(table)
    if origin is None:
        return None
    south, west = origin
    step = float(grid.step_deg) if grid.step_deg and grid.step_deg > 0 else 0.25
    # Stay inside the sampled domain, with a half-cell pad so edge cells still resolve.
    north = max(la for la, _lo in table)
    east = max(lo for _la, lo in table)
    # Model lattices often stop short of the bbox edge because the step does
    # not divide the span. Keep a one-cell pad so edge observation cells still
    # sample the nearest real model node.
    pad = step * 1.05
    if lat < south - pad or lat > north + pad or lon < west - pad or lon > east + pad:
        return None

    fy = (lat - south) / step
    fx = (lon - west) / step
    i0 = math.floor(fy)
    j0 = math.floor(fx)
    ty = fy - i0
    tx = fx - j0

    def _at(ii: int, jj: int) -> float | None:
        return table.get(_coord_key(south + ii * step, west + jj * step))

    v00 = _at(i0, j0)
    v10 = _at(i0 + 1, j0)
    v01 = _at(i0, j0 + 1)
    v11 = _at(i0 + 1, j0 + 1)
    corners = (v00, v10, v01, v11)
    if all(v is not None for v in corners):
        a = v00 * (1.0 - tx) + v01 * tx  # type: ignore[operator]
        b = v10 * (1.0 - tx) + v11 * tx  # type: ignore[operator]
        return round(a * (1.0 - ty) + b * ty, 2)

    # Hole in the lattice: inverse-distance among nearby real model nodes.
    radius = step * 1.6
    r2 = radius * radius
    wsum = 0.0
    vsum = 0.0
    nearest: tuple[float, float] | None = None
    for (mlat, mlon), kt in table.items():
        dlat = mlat - lat
        dlon = mlon - lon
        d2 = dlat * dlat + dlon * dlon
        if nearest is None or d2 < nearest[0]:
            nearest = (d2, kt)
        if d2 > r2:
            continue
        w = 1.0 / (d2 + 1e-6)
        wsum += w
        vsum += w * kt
    if wsum > 0:
        return round(vsum / wsum, 2)
    if nearest is not None and nearest[0] <= (step * 1.5) ** 2:
        return round(nearest[1], 2)
    return None


def obs_minus_model(
    obs_cells: list[WindGridCell],
    model: ModelWindGrid,
) -> list[WindDiffCell]:
    """Observed IDW minus the model, sampled at every observed cell."""
    lookup = model_wind_lookup(model)
    if not obs_cells or not lookup:
        return []
    out: list[WindDiffCell] = []
    for cell in obs_cells:
        model_kt = sample_model_wind(model, cell.lat, cell.lon, lookup)
        if model_kt is None:
            continue
        out.append(
            WindDiffCell(
                lat=cell.lat,
                lon=cell.lon,
                wind_kt=round(cell.wind_kt - model_kt, 1),
                wind_dir_deg=cell.wind_dir_deg,
                sources=cell.sources,
                confidence=cell.confidence,
                nearest_obs_km=cell.nearest_obs_km,
                dist_score=cell.dist_score,
                count_score=cell.count_score,
                agreement_score=cell.agreement_score,
                contributor_spread_kt=cell.contributor_spread_kt,
                obs_kt=cell.wind_kt,
                model_kt=round(model_kt, 1),
            )
        )
    return out


def ecmwf_minus_gfs(
    ecmwf: ModelWindGrid,
    gfs: ModelWindGrid,
) -> list[WindDiffCell]:
    """ECMWF minus GFS on the union of both model domains."""
    ecmwf_lookup = model_wind_lookup(ecmwf)
    gfs_lookup = model_wind_lookup(gfs)
    if not ecmwf_lookup or not gfs_lookup:
        return []

    points: dict[tuple[float, float], tuple[float, float]] = {}
    for cell in ecmwf.cells:
        points[_coord_key(cell.lat, cell.lon)] = (cell.lat, cell.lon)
    for cell in gfs.cells:
        points.setdefault(_coord_key(cell.lat, cell.lon), (cell.lat, cell.lon))

    out: list[WindDiffCell] = []
    for lat, lon in points.values():
        e_kt = sample_model_wind(ecmwf, lat, lon, ecmwf_lookup)
        g_kt = sample_model_wind(gfs, lat, lon, gfs_lookup)
        if e_kt is None or g_kt is None:
            continue
        out.append(
            WindDiffCell(
                lat=round(lat, 3),
                lon=round(lon, 3),
                wind_kt=round(e_kt - g_kt, 1),
                wind_dir_deg=None,
                ecmwf_kt=round(e_kt, 1),
                gfs_kt=round(g_kt, 1),
                model_kt=round(g_kt, 1),
            )
        )
    out.sort(key=lambda c: (c.lat, c.lon))
    return out


def diff_step_deg(kind: str, obs_step: float | None, model_step: float | None) -> float:
    if kind == "ec-gfs":
        return float(model_step or 0.25)
    return float(obs_step or 0.25)


__all__ = [
    "DIFF_KINDS",
    "WindDiffCell",
    "diff_step_deg",
    "ecmwf_minus_gfs",
    "model_wind_lookup",
    "obs_minus_model",
    "sample_model_wind",
]
