"""County-level hurricane wind-field impact and loss, ported from ExposureEclipse.

Follows ``backend/app/services/county_wind.py`` + ``hurricane_impact.py`` in ExposureEclipse:

- Every hurricane-strength fix (status HU, >= 64 kt) inside the US bbox gets an eyewall
  radius (Willoughby 2006 Rmax, or a user override for custom storms) and a 64 kt radius
  per quadrant (HURDAT2 R64 NE/SE/SW/NW, else the 2.5 x Rmax fallback).
- The track is densified to ~12 nm steps and each step "paints" the peak sustained wind
  felt at equal-area sample points inside every county it can reach. Inside Rmax the
  point felt Vmax (eyewall passage); outside it decays on a power law pinned so
  V(R64) = 64 kt; outside the drawn 64 kt field the point is clear.
- Each county is split into area fractions by Saffir-Simpson band (and 10 mph Form V-1
  speed bins), so a corner clip is not stamped with the storm's peak intensity.
- Loss = sum over bands of county TIV x area fraction x that band's damage ratio, using
  either the underwriter's SSHWS mean/SD table (``custom``) or the PCS-calibrated curve
  priced on each county's 10 mph mix (``pcs``) with its empirical holdout range.

County geometry is baked offline by ``backend/scripts/build_county_geo.py``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from app.exposure.damage_curves import CurveSet
from app.exposure.hurdat2 import KT_TO_MPH, TrackPoint, category_for_wind

DATA_DIR = Path(__file__).resolve().parent / "data"
DAMAGING_WIND_MULTIPLIER = 2.5
MIN_FOOTPRINT_WIND_KT = 64
MIN_AFFECTED_FRACTION = 0.01
TS_KT = 34
US_BBOX_LAT = (16.5, 50.0)
US_BBOX_LON = (-125.5, -62.5)
NM_PER_DEG_LAT = 60.0

# Trained SSHWS defaults (ExposureEclipse damageAssumptions.ts DEFAULTS), percent of TIV.
DEFAULT_SSHWS_ASSUMPTIONS: dict[int, dict[str, float]] = {
    0: {"mean": 0.04, "sd": 0.06},
    1: {"mean": 1.4, "sd": 2.3},
    2: {"mean": 2.4, "sd": 1.7},
    3: {"mean": 4.3, "sd": 4.2},
    4: {"mean": 14.2, "sd": 7.5},
    5: {"mean": 27.3, "sd": 14.5},
}

DamageModel = Literal["custom", "pcs"]


# ─────────────────────────── county geometry ───────────────────────────


@dataclass(slots=True, frozen=True)
class CountyMeta:
    geoid: str
    geography_id: str
    name: str
    state_usps: str
    lat: float
    lon: float
    samples: tuple[tuple[float, float], ...]


@lru_cache(maxsize=1)
def county_geo() -> dict[str, CountyMeta]:
    path = DATA_DIR / "county_geo.json.gz"
    if not path.exists():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        raw = json.load(fh)
    out: dict[str, CountyMeta] = {}
    for geoid, usps, name, lat, lon, pts in raw.get("counties", []):
        out[geoid] = CountyMeta(
            geoid=geoid,
            geography_id=f"US-{usps}-{geoid}",
            name=name,
            state_usps=usps,
            lat=float(lat),
            lon=float(lon),
            samples=tuple((float(a), float(b)) for a, b in pts) or ((float(lat), float(lon)),),
        )
    return out


# ─────────────────────────── wind profile (county_wind.py) ───────────────────────────


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(min(1.0, a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def willoughby_rmax_nm(wind_kt: int, lat: float) -> float:
    if wind_kt <= 0:
        return 0.0
    rmax_km = 46.6 * math.exp(-0.0155 * wind_kt * 0.5144 + 0.0169 * abs(lat))
    return max(8.0, rmax_km / 1.852)


def r64_at_bearing(quads: tuple[float, float, float, float] | None, bearing: float, *, fallback_nm: float) -> float:
    """Interpolate R64 between quadrant centres (NE=45, SE=135, SW=225, NW=315)."""
    if quads is None:
        return fallback_nm
    shifted = (bearing - 45.0) % 360.0
    idx = int(shifted // 90.0) % 4
    frac = (shifted % 90.0) / 90.0
    return quads[idx] * (1 - frac) + quads[(idx + 1) % 4] * frac


def local_wind_kt(distance_nm: float, vmax_kt: int, rmax: float, r64_nm: float) -> int:
    if vmax_kt < TS_KT or rmax <= 0 or distance_nm < 0:
        return 0
    if distance_nm <= rmax:
        return int(round(vmax_kt * (distance_nm / rmax)))
    no_hurricane_quadrant = r64_nm <= rmax * 1.05
    if vmax_kt <= 64 or no_hurricane_quadrant:
        v = vmax_kt * (rmax / distance_nm) ** 0.5
        if vmax_kt > 64 and no_hurricane_quadrant:
            v = min(v, 63.0)
        return int(round(v)) if v >= TS_KT else 0
    exponent = max(0.2, min(math.log(vmax_kt / 64.0) / math.log(r64_nm / rmax), 2.5))
    v = vmax_kt * (rmax / distance_nm) ** exponent
    return int(round(v)) if v >= TS_KT else 0


def experienced_wind_kt(distance_nm: float, vmax_kt: int, rmax: float, r64_nm: float) -> int:
    """Peak wind a point feels as the fix passes: Vmax if the eyewall crossed it."""
    if vmax_kt < TS_KT or rmax <= 0 or distance_nm < 0:
        return 0
    if distance_nm <= rmax:
        return int(vmax_kt)
    return local_wind_kt(distance_nm, vmax_kt, rmax, r64_nm)


def skirt_wind_kt(vmax_kt: int, rmax: float, r64_nm: float) -> int:
    if vmax_kt < 64 or rmax <= 0:
        return max(0, int(vmax_kt))
    outer = r64_nm if r64_nm > rmax * 1.05 else rmax * 2.5
    mid = math.sqrt(rmax * max(outer, rmax * 1.1))
    return local_wind_kt(mid, vmax_kt, rmax, outer)


def mph_band(wind_kt: int) -> tuple[int, int]:
    mph = wind_kt * KT_TO_MPH
    if mph < 41:
        return (0, 40)
    lo = 41 + 10 * int((mph - 41) // 10)
    return (lo, lo + 9)


def bands_from_winds(winds: list[int]) -> list[dict[str, Any]]:
    if not winds:
        return []
    counts = {c: 0 for c in (-1, 0, 1, 2, 3, 4, 5)}
    peak = {c: 0 for c in counts}
    for w in winds:
        cat = category_for_wind(w) if w >= TS_KT else -1
        counts[cat] += 1
        if cat >= 0 and w > peak[cat]:
            peak[cat] = w
    n = len(winds)
    return [
        {"category": c, "areaFraction": round(counts[c] / n, 5), "maxWindKt": peak[c]}
        for c in (-1, 0, 1, 2, 3, 4, 5)
        if counts[c] > 0
    ]


def speed_bins_from_winds(winds: list[int]) -> list[dict[str, Any]]:
    grouped: dict[tuple[int, int, int], list[int]] = {}
    for w in winds:
        if w < TS_KT:
            continue
        lo, hi = mph_band(w)
        grouped.setdefault((lo, hi, category_for_wind(w)), []).append(w)
    n = len(winds) or 1
    return [
        {"mphLo": lo, "mphHi": hi, "category": cat, "areaFraction": round(len(s) / n, 5), "maxWindKt": max(s)}
        for (lo, hi, cat), s in sorted(grouped.items())
    ]


def severity(bands: list[dict[str, Any]]) -> float:
    weight = {-1: 0.0, 0: 1.0, 1: 4.0, 2: 10.0, 3: 25.0, 4: 50.0, 5: 80.0}
    return sum(b["areaFraction"] * weight.get(b["category"], 0.0) for b in bands)


# ─────────────────────────── footprint + painting (hurricane_impact.py) ───────────────────────────


@dataclass(slots=True)
class _Stamp:
    lat: float
    lon: float
    vmax_kt: int
    rmax: float
    rmax_source: str
    r64_nm: float
    r64_quads: tuple[float, float, float, float] | None


@dataclass(slots=True)
class _Paint:
    meta: CountyMeta
    winds: list[int]
    closest_nm: float = 1e9
    rmax_nm: float = 0.0
    rmax_source: str = ""


@dataclass(slots=True)
class CountyImpact:
    geoid: str
    geography_id: str
    name: str
    state: str
    lat: float
    lon: float
    max_wind_kt: int
    max_category: int
    closest_distance_nm: float
    rmax_at_closest_nm: float
    rmax_source: str
    wind_bands: list[dict[str, Any]]
    speed_bins: list[dict[str, Any]]


@dataclass(slots=True)
class StormImpact:
    counties: list[CountyImpact]
    footprint: list[dict[str, Any]]
    geojson: dict[str, Any]
    recon_rmax_share: float = 0.0
    notes: list[str] = field(default_factory=list)


def _offset(lat: float, lon: float, distance_nm: float, bearing: float) -> tuple[float, float]:
    br = math.radians(bearing)
    d_lat = distance_nm * math.cos(br) / NM_PER_DEG_LAT
    d_lon = distance_nm * math.sin(br) / (NM_PER_DEG_LAT * max(math.cos(math.radians(lat)), 0.01))
    return lat + d_lat, lon + d_lon


def _densify(stamps: list[_Stamp], step_nm: float = 12.0) -> list[_Stamp]:
    if len(stamps) < 2:
        return list(stamps)
    out = [stamps[0]]
    for a, b in zip(stamps, stamps[1:]):
        dist = haversine_nm(a.lat, a.lon, b.lat, b.lon)
        n = int(dist // step_nm)
        if dist > 300 or n < 2:
            out.append(b)
            continue
        for i in range(1, n):
            t = i / n
            if a.r64_quads is not None and b.r64_quads is not None:
                quads = tuple(a.r64_quads[k] * (1 - t) + b.r64_quads[k] * t for k in range(4))
            else:
                quads = a.r64_quads if t < 0.5 else b.r64_quads
            out.append(
                _Stamp(
                    lat=a.lat + (b.lat - a.lat) * t,
                    lon=a.lon + (b.lon - a.lon) * t,
                    vmax_kt=int(round(a.vmax_kt + (b.vmax_kt - a.vmax_kt) * t)),
                    rmax=a.rmax + (b.rmax - a.rmax) * t,
                    rmax_source=a.rmax_source if t < 0.5 else b.rmax_source,
                    r64_nm=a.r64_nm + (b.r64_nm - a.r64_nm) * t,
                    r64_quads=quads,  # type: ignore[arg-type]
                )
            )
        out.append(b)
    return out


def _paint(
    painted: dict[str, _Paint],
    counties: dict[str, CountyMeta],
    s: _Stamp,
    *,
    model_wind=None,
) -> None:
    r64_max = max(s.r64_nm, max(s.r64_quads) if s.r64_quads else 0.0)
    reach = min(180.0, r64_max + 70.0)
    if reach <= 0:
        return
    deg = reach / 50.0
    for meta in counties.values():
        if abs(meta.lat - s.lat) > deg or abs(meta.lon - s.lon) > deg:
            continue
        d_cent = haversine_nm(s.lat, s.lon, meta.lat, meta.lon)
        if d_cent > reach:
            continue
        acc = painted.get(meta.geoid)
        if acc is None:
            acc = _Paint(meta=meta, winds=[0] * len(meta.samples))
            painted[meta.geoid] = acc
        if d_cent < acc.closest_nm:
            acc.closest_nm = d_cent
            acc.rmax_nm = s.rmax
            acc.rmax_source = s.rmax_source
        for i, (lat, lon) in enumerate(meta.samples):
            d = haversine_nm(s.lat, s.lon, lat, lon)
            r64_here = r64_at_bearing(s.r64_quads, bearing_deg(s.lat, s.lon, lat, lon), fallback_nm=s.r64_nm)
            if r64_here <= 0 or d > r64_here + 0.5:
                continue
            w = experienced_wind_kt(d, s.vmax_kt, s.rmax, r64_here)
            # Outer NWP cap (Eclipse behavior): outside the hurricane core
            # (d > rmax and outside the inner 50% of R64, or when R64 is broad),
            # GFS/ECMWF can only cap the outer parametric field downward.
            if model_wind is not None and d > max(s.rmax, r64_here * 0.65):
                cap = model_wind(lat, lon)
                if cap is not None and cap < w:
                    w = int(round(cap))
            if w >= TS_KT and w > acc.winds[i]:
                acc.winds[i] = w


def _cone_feature(a: dict, b: dict, wa_l: float, wa_r: float, wb_l: float, wb_r: float, wind_kt: int, layer: str) -> dict:
    brg = bearing_deg(a["lat"], a["lon"], b["lat"], b["lon"])
    left, right = (brg - 90.0) % 360.0, (brg + 90.0) % 360.0
    la = _offset(a["lat"], a["lon"], max(wa_l, 0.1), left)
    ra = _offset(a["lat"], a["lon"], max(wa_r, 0.1), right)
    lb = _offset(b["lat"], b["lon"], max(wb_l, 0.1), left)
    rb = _offset(b["lat"], b["lon"], max(wb_r, 0.1), right)
    ring = [[round(p[1], 4), round(p[0], 4)] for p in (la, lb, rb, ra, la)]
    return {
        "type": "Feature",
        "properties": {"layer": layer, "windKt": wind_kt, "category": category_for_wind(wind_kt)},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


def _footprint_geojson(footprint: list[dict[str, Any]], track: list[TrackPoint]) -> dict[str, Any]:
    feats: list[dict[str, Any]] = []
    # Outer asymmetric R64 "eggs" around each fix
    for p in footprint:
        ring = []
        for i in range(37):
            brg = 10.0 * i
            r = max(r64_at_bearing(p["r64Quads"], brg, fallback_nm=p["r64Nm"]), 0.1)
            lat, lon = _offset(p["lat"], p["lon"], r, brg)
            ring.append([round(lon, 4), round(lat, 4)])
        skirt = skirt_wind_kt(p["windKt"], p["rmaxNm"], p["r64Nm"])
        feats.append({
            "type": "Feature",
            "properties": {"layer": "r64", "windKt": skirt, "category": category_for_wind(skirt)},
            "geometry": {"type": "Polygon", "coordinates": [ring]},
        })
    for a, b in zip(footprint, footprint[1:]):
        if haversine_nm(a["lat"], a["lon"], b["lat"], b["lon"]) > 300:
            continue
        brg = bearing_deg(a["lat"], a["lon"], b["lat"], b["lon"])
        left, right = (brg - 90.0) % 360.0, (brg + 90.0) % 360.0
        skirt = int(round((skirt_wind_kt(a["windKt"], a["rmaxNm"], a["r64Nm"]) + skirt_wind_kt(b["windKt"], b["rmaxNm"], b["r64Nm"])) / 2))
        feats.append(_cone_feature(
            a, b,
            r64_at_bearing(a["r64Quads"], left, fallback_nm=a["r64Nm"]),
            r64_at_bearing(a["r64Quads"], right, fallback_nm=a["r64Nm"]),
            r64_at_bearing(b["r64Quads"], left, fallback_nm=b["r64Nm"]),
            r64_at_bearing(b["r64Quads"], right, fallback_nm=b["r64Nm"]),
            skirt, "r64",
        ))
    for a, b in zip(footprint, footprint[1:]):
        if haversine_nm(a["lat"], a["lon"], b["lat"], b["lon"]) > 300:
            continue
        feats.append(_cone_feature(
            a, b, a["rmaxNm"], a["rmaxNm"], b["rmaxNm"], b["rmaxNm"],
            (a["windKt"] + b["windKt"]) // 2, "rmax",
        ))
    feats.append({
        "type": "Feature",
        "properties": {"layer": "track"},
        "geometry": {"type": "LineString", "coordinates": [[p.lon, p.lat] for p in track]},
    })
    for p in track:
        feats.append({
            "type": "Feature",
            "properties": {"layer": "fix", "windKt": p.wind_kt, "category": category_for_wind(p.wind_kt), "isLandfall": "L" in p.record_id},
            "geometry": {"type": "Point", "coordinates": [p.lon, p.lat]},
        })
    return {"type": "FeatureCollection", "features": feats}


def compute_storm_impact(
    track: list[TrackPoint] | tuple[TrackPoint, ...],
    *,
    storm_id: str | None = None,
    rmax_override_nm: float | None = None,
    multiplier: float = DAMAGING_WIND_MULTIPLIER,
    counties: dict[str, CountyMeta] | None = None,
    model_wind=None,
) -> StormImpact:
    """Walk the track and return counties in the wind field with per-band area fractions."""
    from app.exposure.ibtracs import lookup_ibtracs_fields

    geo = counties if counties is not None else county_geo()
    footprint: list[dict[str, Any]] = []
    stamps: list[_Stamp] = []
    recon_quads = 0
    for pt in track:
        if not (US_BBOX_LAT[0] <= pt.lat <= US_BBOX_LAT[1] and US_BBOX_LON[0] <= pt.lon <= US_BBOX_LON[1]):
            continue
        hurricane = pt.wind_kt >= MIN_FOOTPRINT_WIND_KT and pt.status in ("HU", "")
        # A tropical-storm fix is painted only when the catalog gives an r34 radius.
        # An unconfigured TS does not grow the hurricane footprint.
        r34 = pt.r34_quads
        configured_ts = (
            TS_KT <= pt.wind_kt < MIN_FOOTPRINT_WIND_KT
            and pt.status in ("TS", "HU", "")
            and r34 is not None
            and any(v > 0 for v in r34)
        )
        if not hurricane and not configured_ts:
            continue
        ib = lookup_ibtracs_fields(storm_id, pt.datetime_utc) if storm_id else None
        if rmax_override_nm:
            rmax, rmax_src = max(8.0, rmax_override_nm), "override"
        elif pt.rmax_nm and pt.rmax_nm > 0:
            rmax, rmax_src = max(8.0, float(pt.rmax_nm)), "ibtracs"
        elif ib and ib.rmw_nm and ib.rmw_nm > 0:
            rmax, rmax_src = max(8.0, float(ib.rmw_nm)), "ibtracs"
        else:
            rmax, rmax_src = willoughby_rmax_nm(pt.wind_kt, pt.lat), "willoughby"
        raw_r64 = pt.r64_quads or (ib.r64_quads if ib else None)
        quads: tuple[float, float, float, float] | None = None
        if configured_ts and not hurricane and r34 is not None:
            quads = tuple(float(v) for v in r34)  # type: ignore[assignment]
            nonzero = [v for v in quads if v > 0]
            r64 = sum(nonzero) / len(nonzero)
            r64_src = "r34"
            recon_quads += 1
        elif raw_r64 and any(v > 0 for v in raw_r64):
            quads = tuple(float(v) for v in raw_r64)  # type: ignore[assignment]
            nonzero = [v for v in quads if v > 0]
            r64 = sum(nonzero) / len(nonzero)
            r64_src = "hurdat2" if pt.r64_quads else "ibtracs"
            recon_quads += 1
        else:
            r64 = rmax * multiplier
            r64_src = "fallback"
        footprint.append({
            "lat": pt.lat, "lon": pt.lon, "windKt": pt.wind_kt, "rmaxNm": round(rmax, 1),
            "rmaxSource": rmax_src, "r64Nm": round(r64, 1), "r64Source": r64_src, "r64Quads": quads,
        })
        stamps.append(_Stamp(pt.lat, pt.lon, pt.wind_kt, rmax, rmax_src, r64, quads))

    painted: dict[str, _Paint] = {}
    for s in _densify(stamps):
        _paint(painted, geo, s, model_wind=model_wind)

    impacts: list[CountyImpact] = []
    for acc in painted.values():
        bands = bands_from_winds(acc.winds)
        peak = max(acc.winds) if acc.winds else 0
        affected = sum(b["areaFraction"] for b in bands if b["category"] >= 0)
        if peak < 64 and affected < MIN_AFFECTED_FRACTION:
            continue
        impacts.append(CountyImpact(
            geoid=acc.meta.geoid,
            geography_id=acc.meta.geography_id,
            name=acc.meta.name,
            state=acc.meta.state_usps,
            lat=acc.meta.lat,
            lon=acc.meta.lon,
            max_wind_kt=peak,
            max_category=category_for_wind(peak) if peak >= TS_KT else -1,
            closest_distance_nm=round(acc.closest_nm, 1) if acc.closest_nm < 1e8 else 0.0,
            rmax_at_closest_nm=round(acc.rmax_nm, 1),
            rmax_source=acc.rmax_source,
            wind_bands=bands,
            speed_bins=speed_bins_from_winds(acc.winds),
        ))
    impacts.sort(key=lambda i: (-severity(i.wind_bands), -i.max_wind_kt))
    notes: list[str] = []
    if not footprint:
        notes.append("No hurricane-strength (>= 64 kt) fixes inside the US bounding box, so no county sits in the wind field.")
    return StormImpact(
        counties=impacts,
        footprint=[{**f, "r64Quads": list(f["r64Quads"]) if f["r64Quads"] else None} for f in footprint],
        geojson=_footprint_geojson(footprint, list(track)),
        recon_rmax_share=round(recon_quads / len(footprint), 3) if footprint else 0.0,
        notes=notes,
    )


_IMPACT_CACHE: "OrderedDict[str, StormImpact]" = OrderedDict()
_IMPACT_CACHE_MAX = 8


def track_cache_key(storm_id: str, track: list[TrackPoint] | tuple[TrackPoint, ...], rmax_override_nm: float | None) -> str:
    h = hashlib.sha1()
    for p in track:
        h.update(f"{p.lat:.3f},{p.lon:.3f},{p.wind_kt},{p.status}|".encode())
    return f"{storm_id}:{rmax_override_nm or 0}:{h.hexdigest()[:16]}"


def cached_storm_impact(
    storm_id: str,
    track: list[TrackPoint] | tuple[TrackPoint, ...],
    *,
    rmax_override_nm: float | None = None,
    model_wind=None,
) -> StormImpact:
    if model_wind is not None:
        return compute_storm_impact(
            track,
            storm_id=storm_id,
            rmax_override_nm=rmax_override_nm,
            model_wind=model_wind,
        )
    key = track_cache_key(storm_id, track, rmax_override_nm)
    hit = _IMPACT_CACHE.get(key)
    if hit is not None:
        _IMPACT_CACHE.move_to_end(key)
        return hit
    res = compute_storm_impact(track, storm_id=storm_id, rmax_override_nm=rmax_override_nm)
    _IMPACT_CACHE[key] = res
    while len(_IMPACT_CACHE) > _IMPACT_CACHE_MAX:
        _IMPACT_CACHE.popitem(last=False)
    return res


# ─────────────────────────── loss pricing ───────────────────────────


def normalize_assumptions(by_category: dict[Any, dict[str, float]] | None) -> dict[int, dict[str, float]]:
    out = {k: dict(v) for k, v in DEFAULT_SSHWS_ASSUMPTIONS.items()}
    for k, v in (by_category or {}).items():
        try:
            cat = int(k)
        except (TypeError, ValueError):
            continue
        if cat in out and isinstance(v, dict):
            out[cat] = {"mean": float(v.get("mean", out[cat]["mean"])), "sd": float(v.get("sd", out[cat]["sd"]))}
    return out


def price_county(
    tiv_m: float,
    impact: CountyImpact,
    *,
    model: DamageModel,
    assumptions: dict[int, dict[str, float]],
    curve: CurveSet,
    segment_weights: dict[str, float],
    exposed_fraction: float = 1.0,
) -> tuple[float, float, float]:
    """(mean, low, high) ground-up loss in $M for one county's TIV split by wind band."""
    scale = max(0.0, min(1.0, exposed_fraction))
    base = tiv_m * scale
    if base <= 0:
        return 0.0, 0.0, 0.0
    if model == "pcs":
        mean = 0.0
        for b in impact.speed_bins:
            mid = b["mphLo"] + 4.5
            dr = sum(w * curve.dr(seg, mid) for seg, w in segment_weights.items())
            mean += base * b["areaFraction"] * dr
        band = (curve.fit or {}).get("panelBand") or {}
        lo_f = float(band.get("lowFactor", math.exp(-min(curve.sigma_log_event, 0.5))))
        hi_f = float(band.get("highFactor", math.exp(min(curve.sigma_log_event, 0.5))))
        return mean, mean * lo_f, min(base, mean * hi_f)
    mean = low = high = 0.0
    for b in impact.wind_bands:
        if b["category"] < 0:
            continue
        a = assumptions.get(b["category"], {"mean": 0.0, "sd": 0.0})
        dr = max(0.0, min(1.0, a["mean"] / 100.0))
        sd = max(0.0, a["sd"] / 100.0)
        slice_tiv = base * b["areaFraction"]
        mean += slice_tiv * dr
        low += slice_tiv * max(0.0, dr - sd)
        high += slice_tiv * min(1.0, dr + sd)
    return mean, low, high


@dataclass(slots=True, frozen=True)
class CountyTiv:
    tiv_m: float
    residential_m: float
    commercial_m: float
    auto_m: float


def client_county_tiv(geographies: list[Any], segment_tiv_m: dict[str, float]) -> dict[str, CountyTiv]:
    """Client windstorm TIV per US county ($M).

    Reads US windstorm county exposure directly from the programme's geographies
    (max across perils at county grain), keeping Hurricane Impact, Portfolio Stress,
    the Exposure Map, and Geography Drilldown on one single source of truth.
    """
    max_by_geo: dict[str, Any] = {}
    for g in geographies:
        if getattr(g, "peril", "") != "WS" or not str(g.region).startswith("US-"):
            continue
        prev = max_by_geo.get(g.geography_id)
        if prev is None or g.tiv_m > prev.tiv_m:
            max_by_geo[g.geography_id] = g
    if not max_by_geo:
        return {}

    def _seg(*keys: str) -> float:
        return sum(float(segment_tiv_m.get(key, 0.0) or 0.0) for key in keys)

    known_res = _seg("RESIDENTIAL", "Residential")
    known_auto = _seg("AUTO", "Automobile")
    known_com = _seg("COMMERCIAL", "Commercial")
    known = known_res + known_auto + known_com
    if known <= 0:
        # No occupancy was provided. Do not treat the county as commercial.
        res_w = auto_w = com_w = 0.0
    else:
        res_w = known_res / known
        auto_w = known_auto / known
        com_w = known_com / known

    out: dict[str, CountyTiv] = {}
    for gid, g in max_by_geo.items():
        t = float(g.tiv_m)
        if t <= 0:
            continue
        out[gid] = CountyTiv(round(t, 4), round(t * res_w, 4), round(t * com_w, 4), round(t * auto_w, 4))
    return out


def county_impact_wire(c: CountyImpact) -> dict[str, Any]:
    return {
        "geoid": c.geoid,
        "geographyId": c.geography_id,
        "name": c.name,
        "state": c.state,
        "lat": c.lat,
        "lon": c.lon,
        "maxWindKt": c.max_wind_kt,
        "maxWindMph": round(c.max_wind_kt * KT_TO_MPH, 1),
        "maxCategory": c.max_category,
        "closestDistanceNm": c.closest_distance_nm,
        "rmaxAtClosestNm": c.rmax_at_closest_nm,
        "rmaxSource": c.rmax_source,
        "windBands": c.wind_bands,
        "speedBins": c.speed_bins,
    }
