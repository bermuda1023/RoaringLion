"""Ensemble-derived county strike probability & intensity spread.

Ported from ExposureEclipse (`backend/app/services/ensemble_risk.py`).
Uses RoaringLion's compact `county_geo()` centroids (already loaded lazily
from `county_geo.json.gz`).
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from app.exposure.atcf_adecks import ENSEMBLE_FAMILIES, ModelTrack
from app.exposure.hurricane_impact import CountyMeta, county_geo

DEFAULT_STRIKE_THRESHOLD_NM = 60.0
INTENSITY_LEAD_BUCKETS: tuple[int, ...] = (0, 12, 24, 36, 48, 72, 96, 120)

ATLANTIC_COASTAL_STATES: frozenset[str] = frozenset({
    "FL", "GA", "SC", "NC", "VA", "MD", "DE", "NJ", "NY", "CT",
    "RI", "MA", "NH", "ME", "AL", "MS", "LA", "TX", "PR", "VI",
})


@dataclass(slots=True, frozen=True)
class CountyStrikeProb:
    geoid: str
    geography_id: str
    name: str
    state_usps: str
    centroid_lat: float
    centroid_lon: float
    strike_probability: float
    member_count: int
    ensemble_total: int
    max_intensity_kt: int


@dataclass(slots=True, frozen=True)
class IntensityStat:
    hours_out: int
    member_count: int
    min_kt: int
    mean_kt: float
    max_kt: int
    std_kt: float


@dataclass(slots=True)
class EnsembleRisk:
    init_cycle: str | None
    ensemble_total: int
    threshold_nm: float
    strike_by_county: list[CountyStrikeProb] = field(default_factory=list)
    intensity_by_lead: list[IntensityStat] = field(default_factory=list)


_EARTH_KM = 6371.0


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_KM * math.asin(math.sqrt(min(1.0, a)))


def _point_to_segment_km(
    plat: float, plon: float,
    alat: float, alon: float,
    blat: float, blon: float,
) -> float:
    seg_km = _haversine_km(alat, alon, blat, blon)
    if seg_km < 1e-3:
        return _haversine_km(plat, plon, alat, alon)
    cos_lat = max(math.cos(math.radians(alat)), 0.05)
    bx = (blon - alon) * cos_lat * 111.0
    by = (blat - alat) * 111.0
    px = (plon - alon) * cos_lat * 111.0
    py = (plat - alat) * 111.0
    seg2 = bx * bx + by * by
    if seg2 < 1e-3:
        return _haversine_km(plat, plon, alat, alon)
    t = max(0.0, min(1.0, (px * bx + py * by) / seg2))
    cx = t * bx
    cy = t * by
    return math.sqrt((px - cx) ** 2 + (py - cy) ** 2)


def _passes_within(
    track: ModelTrack, county: CountyMeta, threshold_km: float,
) -> tuple[bool, int]:
    if len(track.fixes) < 2:
        return False, 0
    peak = 0
    hit = False
    for i in range(len(track.fixes) - 1):
        a = track.fixes[i]
        b = track.fixes[i + 1]
        # Analysis-only segments (both ends at or before hour 0) are not a
        # forecast. Every later segment counts, including a landfall inside
        # the first day.
        if a.hours_out <= 0 and b.hours_out <= 0:
            continue
        d_km = _point_to_segment_km(county.lat, county.lon, a.lat, a.lon, b.lat, b.lon)
        if d_km <= threshold_km:
            hit = True
            peak = max(peak, a.wind_kt, b.wind_kt)
    return hit, peak


def compute_ensemble_risk(
    tracks: list[ModelTrack],
    *,
    threshold_nm: float = DEFAULT_STRIKE_THRESHOLD_NM,
    include_families: frozenset[str] | None = None,
    coastal_states: frozenset[str] | None = None,
) -> EnsembleRisk:
    families = include_families or ENSEMBLE_FAMILIES
    members = [t for t in tracks if t.family in families]
    threshold_km = threshold_nm * 1.852

    if not members:
        return EnsembleRisk(init_cycle=None, ensemble_total=0, threshold_nm=threshold_nm)

    init_cycle = Counter(m.init_cycle for m in members).most_common(1)[0][0]
    counties = county_geo()

    strikes: list[CountyStrikeProb] = []
    for geoid, county in counties.items():
        if coastal_states is not None and county.state_usps not in coastal_states:
            continue
        hits = 0
        peak_of_hits = 0
        for m in members:
            passed, peak = _passes_within(m, county, threshold_km)
            if passed:
                hits += 1
                peak_of_hits = max(peak_of_hits, peak)
        if hits == 0:
            continue
        strikes.append(
            CountyStrikeProb(
                geoid=geoid,
                geography_id=county.geography_id,
                name=county.name,
                state_usps=county.state_usps,
                centroid_lat=county.lat,
                centroid_lon=county.lon,
                strike_probability=round(hits / len(members), 3),
                member_count=hits,
                ensemble_total=len(members),
                max_intensity_kt=peak_of_hits,
            )
        )
    strikes.sort(key=lambda s: -s.strike_probability)

    by_lead: dict[int, list[int]] = defaultdict(list)
    for m in members:
        for fix in m.fixes:
            if fix.wind_kt > 0 and fix.hours_out in INTENSITY_LEAD_BUCKETS:
                by_lead[fix.hours_out].append(fix.wind_kt)

    intensity: list[IntensityStat] = []
    for h in INTENSITY_LEAD_BUCKETS:
        vals = by_lead.get(h, [])
        if len(vals) < 3:
            continue
        mean = sum(vals) / len(vals)
        variance = sum((v - mean) ** 2 for v in vals) / len(vals)
        intensity.append(
            IntensityStat(
                hours_out=h,
                member_count=len(vals),
                min_kt=min(vals),
                mean_kt=round(mean, 1),
                max_kt=max(vals),
                std_kt=round(math.sqrt(variance), 1),
            )
        )

    return EnsembleRisk(
        init_cycle=init_cycle,
        ensemble_total=len(members),
        threshold_nm=threshold_nm,
        strike_by_county=strikes,
        intensity_by_lead=intensity,
    )


__all__ = [
    "ATLANTIC_COASTAL_STATES",
    "CountyStrikeProb",
    "DEFAULT_STRIKE_THRESHOLD_NM",
    "EnsembleRisk",
    "IntensityStat",
    "compute_ensemble_risk",
]
