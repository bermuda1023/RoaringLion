"""NOAA HURDAT2 historical hurricane catalog & parametric Holland/Willoughby wind-field generator.

Ported from ExposureEclipse (`backend/app/services/hurdat2.py` + `county_wind.py`)
and optimized for RoaringLion's 2 GB RAM Render host (1400 MB process cap):
- Live-fetches NOAA HURDAT2 Atlantic best-track text file (`year >= 1950`) on demand
  with compact `slots=True` dataclasses (~3 MB RAM), plus a graceful offline fallback
  to curated major US landfalling hurricanes when NOAA is unreachable.
- Implements Willoughby (2006) parametric Rmax + Holland (1980) / quadrant-pinned
  asymmetric radial wind profile with forward-motion translation boost.
- Generates full-track multi-band GeoJSON wind swaths (34 kt TS, 50 kt Storm,
  64 kt Cat 1+, 96 kt Major Cat 3+, 113 kt Cat 4+) for any HURDAT2 storm or custom
  user-defined synthetic hurricane track.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.exposure.state_geo import (
    coastline_crossings,
    crossing_is_confirmed,
    jurisdiction_for_landfall_record,
    nearest_state,
    state_containing,
    states_entered_by_track,
    territory_sample_points,
)

HURDAT2_URLS: tuple[str, ...] = (
    "https://www.nhc.noaa.gov/data/hurdat/hurdat2-1851-2025-02272026.txt",
    "https://www.nhc.noaa.gov/data/hurdat/hurdat2-1851-2024-040425.txt",
)
FETCH_TIMEOUT_S = 8.0
MIN_YEAR = 1950
CACHE_TTL_S = 6 * 3600.0
NM_PER_DEG_LAT = 60.0
KT_TO_MPH = 1.15078


@dataclass(slots=True, frozen=True)
class TrackPoint:
    datetime_utc: str
    record_id: str          # "" / "L" (landfall) / "P" / etc.
    status: str             # TD, TS, HU, EX, SD, SS, LO
    lat: float
    lon: float
    wind_kt: int
    pressure_mb: int | None = None
    # Quadrant radii in nautical miles (NE, SE, SW, NW) when available from HURDAT2 (2004+) / IBTrACS
    r34_quads: tuple[int, int, int, int] | None = None
    r50_quads: tuple[int, int, int, int] | None = None
    r64_quads: tuple[int, int, int, int] | None = None
    rmax_nm: float | None = None


@dataclass(slots=True, frozen=True)
class UsLandfall:
    """One US landfall. Category is the wind at that landfall."""

    state: str
    wind_kt: int
    category: int


@dataclass(slots=True, frozen=True)
class HurdatStorm:
    storm_id: str
    name: str
    year: int
    track: tuple[TrackPoint, ...]
    landfall_category: int
    landfall_state: str | None
    peak_wind_kt: int
    landfall_status: str = "none"  # landfall | none | unknown
    landfalls: tuple[UsLandfall, ...] = ()


STATE_TO_REGION_PERILS: dict[str, list[str]] = {
    "FL": ["US-FL-WS"],
    "TX": ["US-TX-WS"],
    "LA": ["US-TX-WS"],
    "GA": ["US-SE-WS"],
    "SC": ["US-SE-WS"],
    "NC": ["US-SE-WS"],
    "AL": ["US-SE-WS"],
    "MS": ["US-SE-WS"],
    "VA": ["US-SE-WS", "US-NE-WS"],
    "MD": ["US-NE-WS"],
    "DE": ["US-NE-WS"],
    "NJ": ["US-NE-WS"],
    "NY": ["US-NE-WS"],
    "CT": ["US-NE-WS"],
    "RI": ["US-NE-WS"],
    "MA": ["US-NE-WS"],
    "NH": ["US-NE-WS"],
    "ME": ["US-NE-WS"],
    "PR": ["US-FL-WS"],
    "VI": ["US-FL-WS"],
}

STATE_PRESET_ID: dict[str, str] = {
    "FL": "preset-ian-2022",
    "TX": "preset-laura-2020",
    "LA": "preset-laura-2020",
    "NC": "preset-ne-cat3",
    "SC": "preset-ne-cat3",
    "GA": "preset-michael-2018",
    "AL": "preset-michael-2018",
    "MS": "preset-laura-2020",
    "NJ": "preset-ne-cat3",
    "NY": "preset-ne-cat3",
    "MA": "preset-ne-cat3",
    "PR": "preset-ian-2022",
    "VI": "preset-ian-2022",
}


def preset_id_for_landfall(state: str | None) -> str:
    """Preset for a confirmed US landfall state. Empty when there is no US landfall."""
    if not state:
        return ""
    return STATE_PRESET_ID.get(state, "")


def category_for_wind(wind_kt: int) -> int:
    """Saffir-Simpson scale: -1=TD, 0=TS, 1..5=Cat 1..5."""
    if wind_kt >= 137:
        return 5
    if wind_kt >= 113:
        return 4
    if wind_kt >= 96:
        return 3
    if wind_kt >= 83:
        return 2
    if wind_kt >= 64:
        return 1
    if wind_kt >= 34:
        return 0
    return -1


def state_for_point(lat: float, lon: float) -> str | None:
    """US state or territory whose polygon contains the point. Offshore points return None."""
    return state_containing(lat, lon)


def region_perils_for_states(states: list[str] | set[str]) -> list[str]:
    rps: list[str] = []
    for st in states:
        for rp in STATE_TO_REGION_PERILS.get(st.upper(), []):
            if rp not in rps:
                rps.append(rp)
    return rps


def _parse_lat(s: str) -> float:
    s = s.strip()
    if s.endswith("N"):
        return float(s[:-1])
    if s.endswith("S"):
        return -float(s[:-1])
    return float(s)


def _parse_lon(s: str) -> float:
    s = s.strip()
    if s.endswith("W"):
        return -float(s[:-1])
    if s.endswith("E"):
        return float(s[:-1])
    return float(s)


def _parse_int(s: str) -> int | None:
    s = s.strip()
    if not s or s in {"-99", "-999"}:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _parse_quad(row: list[str], start: int) -> tuple[int, int, int, int] | None:
    if len(row) < start + 4:
        return None
    vals = [_parse_int(row[start + k]) for k in range(4)]
    if any(v is None or v < 0 for v in vals):
        return None
    q = (int(vals[0] or 0), int(vals[1] or 0), int(vals[2] or 0), int(vals[3] or 0))
    return q if max(q) > 0 else None


def _l_marking_incomplete(year: int) -> bool:
    """HURDAT2 L flags are incomplete for 1971-1990, and PR/VI can lack L in other years."""
    return 1971 <= year <= 1990


_TROPICAL_STATUS = frozenset({"TD", "TS", "HU", "SD", "SS"})


def _tropical_at(track: list[TrackPoint], lat: float, lon: float) -> bool:
    """True when the nearest best-track fix is still a tropical or subtropical cyclone."""
    if not track:
        return False
    nearest = min(track, key=lambda pt: (pt.lat - lat) ** 2 + (pt.lon - lon) ** 2)
    return nearest.status in _TROPICAL_STATUS


# HURDAT2 omitted a US landfall that the NHC tropical cyclone report records,
# or a later NHC reanalysis withdrew an operational landfall. Geometry alone
# cannot settle these. Wind is the best-track intensity at the reported landfall.
_NOAA_LANDFALL: dict[str, tuple[str, int]] = {
    # AL151995 TCR: part of the eye passed over St. Croix. Best track 16 Sep 00Z, 90 kt.
    "AL151995": ("VI", 90),
}
_NOAA_NO_US_LANDFALL: frozenset[str] = frozenset({
    "AL142020",  # Marco TCR: dissipated south of Louisiana; no landfall
    "AL141999",  # Jose TCR: landfall Tortola, British Virgin Islands
    "AL032014",  # Bertha TCR: passed south of Puerto Rico; landfall Middle Caicos
})


def _collapse_landfalls(events: list[tuple[int, str]]) -> list[UsLandfall]:
    """Keep each landfall. Merge only a repeat of the same state and category."""
    out: list[UsLandfall] = []
    for wind, state in events:
        category = category_for_wind(wind)
        if out and out[-1].state == state and out[-1].category == category:
            if wind > out[-1].wind_kt:
                out[-1] = UsLandfall(state=state, wind_kt=wind, category=category)
            continue
        out.append(UsLandfall(state=state, wind_kt=wind, category=category))
    return out


def headline_landfall(landfalls: list[UsLandfall] | tuple[UsLandfall, ...]) -> UsLandfall | None:
    """Strongest landfall. An equal wind prefers the continental state, then the earlier one."""
    if not landfalls:
        return None
    return max(
        enumerate(landfalls),
        key=lambda item: (item[1].wind_kt, item[1].state not in {"PR", "VI"}, -item[0]),
    )[1]


def landfall_phrase(
    landfalls: list[UsLandfall] | tuple[UsLandfall, ...],
    *,
    status: str,
) -> str:
    """Headline landfall, plus every other US landfall when there is more than one."""
    if status == "unknown":
        return "landfall unknown"
    head = headline_landfall(landfalls) if status == "landfall" else None
    if head is None:
        return "no US landfall"
    text = f"Cat {head.category} {head.state}"
    others = [lf for lf in landfalls if lf is not head]
    if not others:
        return text
    extra = ", ".join(f"Cat {lf.category} {lf.state}" for lf in others)
    return f"{text} · also {extra}"


def stress_event_title(storm: HurdatStorm) -> str:
    """Portfolio-stress name. A peak category is never written as a landfall category."""
    if storm.landfall_status == "unknown":
        detail = "landfall unknown"
    elif storm.landfall_status == "landfall" and len(storm.landfalls) > 1:
        detail = landfall_phrase(storm.landfalls, status="landfall")
    elif storm.landfall_status == "landfall":
        detail = f"Cat {max(0, storm.landfall_category)}"
    else:
        detail = f"Peak Cat {max(0, category_for_wind(storm.peak_wind_kt))}, no US landfall"
    return f"Hurricane {storm.name} ({storm.year}) · {detail}"


def _landfall_summary(
    track: list[TrackPoint],
    year: int | None = None,
    storm_id: str | None = None,
) -> tuple[list[UsLandfall], str]:
    """Return every US landfall and a status of landfall, none, or unknown.

    Category uses the wind at that landfall, not the storm's peak elsewhere.
    A crossing from one state into the next is not a second landfall.
    """
    if not track:
        return [], "none"
    year = year if year is not None else int(track[0].datetime_utc[:4])
    events: list[tuple[int, str]] = []
    has_l = False
    for pt in track:
        if "L" not in pt.record_id:
            continue
        has_l = True
        # Keep extratropical L records. Sandy 2012 made landfall in New Jersey
        # after becoming post-tropical, and HURDAT2 still marks that crossing L.
        st = jurisdiction_for_landfall_record(pt.lat, pt.lon)
        if st:
            events.append((pt.wind_kt, st))

    # Prefer a US L record when the file has one. Use coastline crossing only
    # when this storm has no L record, or the year is in the 1971-1990 gap.
    use_crossing = (not has_l) or _l_marking_incomplete(year)
    uncertain = False
    l_states = {st for _wind, st in events}

    def _take_crossings(territories_only: bool, *, prefer_inside_wind: bool) -> None:
        nonlocal uncertain
        # A glance at the first state on a coast, too shallow to confirm, is
        # still the same landfall when the next state has the centre in it.
        # Chris 1982 clips Texas by under a mile and then crosses Louisiana.
        pending_coast = False
        for st, wind, lat, lon, inland_nm, from_water in coastline_crossings(
            track, territories_only=territories_only
        ):
            if st in l_states:
                continue
            if not _tropical_at(track, lat, lon):
                continue
            confirmed = crossing_is_confirmed(st, inland_nm, track)
            use_wind = wind
            if prefer_inside_wind:
                inside_winds = [
                    pt.wind_kt for pt in track if state_containing(pt.lat, pt.lon) == st
                ]
                use_wind = max(inside_winds) if inside_winds else wind
            if from_water:
                pending_coast = not confirmed
                if confirmed:
                    events.append((use_wind, st))
                else:
                    uncertain = True
                continue
            if confirmed and pending_coast:
                events.append((use_wind, st))
                pending_coast = False
            elif not confirmed:
                uncertain = True

    if use_crossing:
        _take_crossings(False, prefer_inside_wind=False)
        if not coastline_crossings(track, territories_only=False) and not has_l:
            close = any(nearest_state(pt.lat, pt.lon, max_nm=3.0) for pt in track)
            if close:
                uncertain = True
    elif has_l:
        # Continental L marks are complete after 1990, but PR/VI landfalls can
        # still be omitted. Do not let an interpolated crossing outrank an L wind.
        _take_crossings(True, prefer_inside_wind=True)
        # A best-track fix close to PR/VI, with no fix inside and no L record,
        # is not enough to call a landfall (Marilyn 1995).
        if not events and any(
            (near := nearest_state(pt.lat, pt.lon, max_nm=8.0)) and near[0] in {"PR", "VI"}
            for pt in track
        ):
            uncertain = True

    landfalls = _collapse_landfalls(events)
    if landfalls:
        return landfalls, "landfall"
    if storm_id and storm_id in _NOAA_LANDFALL:
        state, wind = _NOAA_LANDFALL[storm_id]
        return [UsLandfall(state=state, wind_kt=wind, category=category_for_wind(wind))], "landfall"
    if storm_id and storm_id in _NOAA_NO_US_LANDFALL:
        return [], "none"
    if uncertain:
        return [], "unknown"
    return [], "none"


def _summary_fields(
    track: list[TrackPoint],
    year: int | None,
    storm_id: str | None,
) -> tuple[int, str | None, str, tuple[UsLandfall, ...]]:
    landfalls, status = _landfall_summary(track, year, storm_id)
    head = headline_landfall(landfalls) if status == "landfall" else None
    if head is None:
        return -2, None, status, ()
    return head.category, head.state, status, tuple(landfalls)


def affected_states_for_track(
    track: list[TrackPoint] | tuple[TrackPoint, ...],
    *,
    landfall_state: str | None = None,
    landfall_states: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """US states/territories the storm affected.

    A jurisdiction is affected when the centre entered it, when the track
    wind field reached tropical-storm force (>= 34 kt) at a county sample or a
    PR/VI sample point, or when the storm made landfall there. Offshore
    passage inside a bounding box is not enough.
    """
    from app.exposure.hurricane_impact import county_geo

    states: set[str] = set(states_entered_by_track(track))
    if landfall_state:
        states.add(landfall_state)
    for st in landfall_states or ():
        if st:
            states.add(st)

    pts = list(track)
    if not pts:
        return sorted(states)
    lats = [p.lat for p in pts]
    lons = [p.lon for p in pts]
    pad = 4.0
    south, north = min(lats) - pad, max(lats) + pad
    west, east = min(lons) - pad, max(lons) + pad
    threshold_mph = 34.0 * KT_TO_MPH

    samples_by_state: dict[str, list[tuple[float, float]]] = {}
    for meta in county_geo().values():
        if not (south <= meta.lat <= north and west <= meta.lon <= east):
            continue
        samples_by_state.setdefault(meta.state_usps, []).append((meta.lat, meta.lon))
    for usps, pts_t in territory_sample_points().items():
        for lat, lon in pts_t:
            if south <= lat <= north and west <= lon <= east:
                samples_by_state.setdefault(usps, []).append((lat, lon))

    for usps, samples in samples_by_state.items():
        if usps in states:
            continue
        for lat, lon in samples:
            if max_wind_mph_at_point(lat, lon, pts) >= threshold_mph:
                states.add(usps)
                break
    return sorted(states)


def parse_hurdat2(raw: str, *, min_year: int = MIN_YEAR) -> list[HurdatStorm]:
    """Parse NOAA HURDAT2 Atlantic best-track text into compact HurdatStorm records."""
    storms: list[HurdatStorm] = []
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    i = 0
    while i < len(lines):
        header = [s.strip() for s in lines[i].split(",")]
        if len(header) < 3 or not header[0].startswith("AL"):
            i += 1
            continue
        storm_id = header[0]
        name = header[1] if header[1] else "UNNAMED"
        try:
            n_rec = int(header[2])
            year = int(storm_id[4:8])
        except ValueError:
            i += 1
            continue

        if year < min_year:
            i += 1 + n_rec
            continue

        track: list[TrackPoint] = []
        for j in range(n_rec):
            row_idx = i + 1 + j
            if row_idx >= len(lines):
                break
            row = [s.strip() for s in lines[row_idx].split(",")]
            if len(row) < 8:
                continue
            try:
                dt, hhmm = row[0], row[1]
                datetime_utc = f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}T{hhmm[:2]}:{hhmm[2:]}:00Z"
                wind = _parse_int(row[6]) or 0
                pres = _parse_int(row[7])
                track.append(
                    TrackPoint(
                        datetime_utc=datetime_utc,
                        record_id=row[2],
                        status=row[3],
                        lat=_parse_lat(row[4]),
                        lon=_parse_lon(row[5]),
                        wind_kt=wind,
                        pressure_mb=pres,
                        r34_quads=_parse_quad(row, 8),
                        r50_quads=_parse_quad(row, 12),
                        r64_quads=_parse_quad(row, 16),
                    )
                )
            except (ValueError, IndexError):
                continue

        if track:
            lf_cat, lf_state, lf_status, lf_all = _summary_fields(track, year, storm_id)
            peak = max(p.wind_kt for p in track)
            storms.append(
                HurdatStorm(
                    storm_id=storm_id,
                    name=name,
                    year=year,
                    track=tuple(track),
                    landfall_category=lf_cat,
                    landfall_state=lf_state,
                    peak_wind_kt=peak,
                    landfall_status=lf_status,
                    landfalls=lf_all,
                )
            )
        i += 1 + n_rec

    # Sort newest first
    storms.sort(key=lambda s: (s.year, s.storm_id), reverse=True)
    return storms


# ─────────────────────────── Curated Fallback Catalog ───────────────────────────

_FALLBACK_RAW: tuple[dict[str, Any], ...] = (
    {
        "stormId": "AL142024", "name": "MILTON", "year": 2024, "landfallState": "FL", "landfallCategory": 3, "peakWindKt": 155,
        "track": [
            ("2024-10-06T18:00:00Z", "", "TS", 22.1, -95.2, 55, 992),
            ("2024-10-07T06:00:00Z", "", "HU", 21.9, -92.8, 85, 975),
            ("2024-10-07T18:00:00Z", "", "HU", 21.7, -90.2, 155, 897),
            ("2024-10-08T06:00:00Z", "", "HU", 22.4, -88.0, 145, 914),
            ("2024-10-08T18:00:00Z", "", "HU", 24.1, -85.8, 140, 905),
            ("2024-10-09T12:00:00Z", "", "HU", 26.0, -83.8, 125, 931),
            ("2024-10-10T00:30:00Z", "L", "HU", 27.28, -82.55, 105, 954),
            ("2024-10-10T06:00:00Z", "", "HU", 28.1, -81.1, 75, 972),
            ("2024-10-10T12:00:00Z", "", "HU", 28.8, -79.4, 65, 980),
        ],
    },
    {
        "stormId": "AL092024", "name": "HELENE", "year": 2024, "landfallState": "FL", "landfallCategory": 4, "peakWindKt": 120,
        "track": [
            ("2024-09-24T18:00:00Z", "", "TS", 19.5, -85.0, 45, 996),
            ("2024-09-25T12:00:00Z", "", "HU", 21.8, -86.2, 70, 979),
            ("2024-09-26T06:00:00Z", "", "HU", 24.6, -85.9, 95, 958),
            ("2024-09-26T18:00:00Z", "", "HU", 27.4, -84.9, 115, 945),
            ("2024-09-27T03:10:00Z", "L", "HU", 30.1, -83.6, 120, 938),
            ("2024-09-27T09:00:00Z", "", "HU", 32.4, -82.8, 65, 965),
            ("2024-09-27T15:00:00Z", "", "TS", 35.2, -82.4, 40, 982),
        ],
    },
    {
        "stormId": "AL022024", "name": "BERYL", "year": 2024, "landfallState": "TX", "landfallCategory": 1, "peakWindKt": 145,
        "track": [
            ("2024-07-05T11:00:00Z", "", "HU", 20.6, -87.4, 95, 975),
            ("2024-07-06T12:00:00Z", "", "TS", 22.3, -91.5, 55, 993),
            ("2024-07-07T12:00:00Z", "", "TS", 25.1, -95.2, 60, 990),
            ("2024-07-08T00:00:00Z", "", "HU", 27.6, -96.2, 70, 982),
            ("2024-07-08T09:00:00Z", "L", "HU", 28.9, -95.9, 70, 979),
            ("2024-07-08T18:00:00Z", "", "TS", 30.4, -95.3, 55, 988),
            ("2024-07-09T00:00:00Z", "", "TS", 32.5, -94.5, 35, 996),
        ],
    },
    {
        "stormId": "AL092022", "name": "IAN", "year": 2022, "landfallState": "FL", "landfallCategory": 4, "peakWindKt": 140,
        "track": [
            ("2022-09-26T12:00:00Z", "", "HU", 19.2, -82.5, 65, 983),
            ("2022-09-27T08:30:00Z", "", "HU", 22.3, -83.8, 110, 952),
            ("2022-09-27T18:00:00Z", "", "HU", 24.6, -83.0, 105, 950),
            ("2022-09-28T12:00:00Z", "", "HU", 26.1, -82.5, 135, 937),
            ("2022-09-28T19:05:00Z", "L", "HU", 26.67, -82.22, 130, 940),
            ("2022-09-29T00:00:00Z", "", "HU", 27.4, -81.4, 95, 962),
            ("2022-09-29T12:00:00Z", "", "HU", 28.5, -80.4, 65, 982),
            ("2022-09-30T12:00:00Z", "", "HU", 31.5, -79.4, 75, 977),
            ("2022-09-30T18:05:00Z", "L", "HU", 33.3, -79.2, 75, 977),
        ],
    },
    {
        "stormId": "AL092021", "name": "IDA", "year": 2021, "landfallState": "LA", "landfallCategory": 4, "peakWindKt": 130,
        "track": [
            ("2021-08-27T18:00:00Z", "", "HU", 21.5, -83.0, 70, 985),
            ("2021-08-28T12:00:00Z", "", "HU", 24.5, -86.0, 85, 976),
            ("2021-08-29T06:00:00Z", "", "HU", 27.2, -88.7, 115, 949),
            ("2021-08-29T16:55:00Z", "L", "HU", 29.1, -90.2, 130, 929),
            ("2021-08-30T00:00:00Z", "", "HU", 30.2, -90.8, 95, 958),
            ("2021-08-30T12:00:00Z", "", "TS", 32.1, -90.5, 45, 990),
        ],
    },
    {
        "stormId": "AL132020", "name": "LAURA", "year": 2020, "landfallState": "LA", "landfallCategory": 4, "peakWindKt": 130,
        "track": [
            ("2020-08-25T12:00:00Z", "", "HU", 23.2, -85.0, 65, 990),
            ("2020-08-26T06:00:00Z", "", "HU", 25.2, -89.2, 85, 975),
            ("2020-08-26T18:00:00Z", "", "HU", 27.3, -92.5, 115, 952),
            ("2020-08-27T06:00:00Z", "L", "HU", 29.78, -93.33, 130, 938),
            ("2020-08-27T12:00:00Z", "", "HU", 31.4, -93.4, 85, 964),
            ("2020-08-27T18:00:00Z", "", "TS", 33.5, -93.2, 45, 988),
        ],
    },
    {
        "stormId": "AL142018", "name": "MICHAEL", "year": 2018, "landfallState": "FL", "landfallCategory": 5, "peakWindKt": 140,
        "track": [
            ("2018-10-08T18:00:00Z", "", "HU", 21.8, -85.1, 65, 978),
            ("2018-10-09T12:00:00Z", "", "HU", 24.5, -86.1, 90, 965),
            ("2018-10-10T06:00:00Z", "", "HU", 27.3, -86.5, 115, 943),
            ("2018-10-10T17:30:00Z", "L", "HU", 29.95, -85.42, 140, 919),
            ("2018-10-11T00:00:00Z", "", "HU", 31.6, -84.3, 85, 955),
            ("2018-10-11T12:00:00Z", "", "TS", 34.0, -81.8, 50, 985),
        ],
    },
    {
        "stormId": "AL062018", "name": "FLORENCE", "year": 2018, "landfallState": "NC", "landfallCategory": 1, "peakWindKt": 130,
        "track": [
            ("2018-09-12T12:00:00Z", "", "HU", 29.0, -68.0, 120, 946),
            ("2018-09-13T06:00:00Z", "", "HU", 31.8, -73.0, 105, 956),
            ("2018-09-13T18:00:00Z", "", "HU", 33.5, -76.5, 90, 955),
            ("2018-09-14T11:15:00Z", "L", "HU", 34.2, -77.8, 80, 958),
            ("2018-09-15T00:00:00Z", "", "TS", 34.0, -79.2, 55, 979),
            ("2018-09-15T18:00:00Z", "", "TS", 34.5, -80.8, 35, 995),
        ],
    },
    {
        "stormId": "AL112017", "name": "IRMA", "year": 2017, "landfallState": "FL", "landfallCategory": 4, "peakWindKt": 155,
        "track": [
            ("2017-09-09T00:00:00Z", "", "HU", 21.5, -75.0, 135, 924),
            ("2017-09-09T18:00:00Z", "", "HU", 22.7, -79.5, 110, 938),
            ("2017-09-10T13:00:00Z", "L", "HU", 24.7, -81.5, 115, 931),
            ("2017-09-10T19:30:00Z", "L", "HU", 25.9, -81.7, 100, 936),
            ("2017-09-11T06:00:00Z", "", "HU", 27.9, -81.8, 75, 958),
            ("2017-09-11T18:00:00Z", "", "TS", 30.5, -82.8, 50, 975),
        ],
    },
    {
        "stormId": "AL092017", "name": "HARVEY", "year": 2017, "landfallState": "TX", "landfallCategory": 4, "peakWindKt": 115,
        "track": [
            ("2017-08-24T12:00:00Z", "", "HU", 23.5, -93.0, 65, 982),
            ("2017-08-25T06:00:00Z", "", "HU", 25.6, -95.1, 90, 966),
            ("2017-08-26T03:00:00Z", "L", "HU", 27.8, -96.9, 115, 937),
            ("2017-08-26T12:00:00Z", "", "HU", 28.5, -97.3, 85, 960),
            ("2017-08-27T12:00:00Z", "", "TS", 29.2, -96.2, 50, 991),
            ("2017-08-28T12:00:00Z", "", "TS", 29.7, -94.8, 45, 995),
        ],
    },
    {
        "stormId": "AL182012", "name": "SANDY", "year": 2012, "landfallState": "NJ", "landfallCategory": 1, "peakWindKt": 100,
        "track": [
            ("2012-10-27T12:00:00Z", "", "HU", 27.5, -76.9, 65, 960),
            ("2012-10-28T12:00:00Z", "", "HU", 31.5, -75.6, 65, 951),
            ("2012-10-29T06:00:00Z", "", "HU", 35.5, -71.5, 75, 946),
            ("2012-10-29T18:00:00Z", "", "HU", 38.4, -73.0, 80, 940),
            ("2012-10-29T23:30:00Z", "L", "EX", 39.4, -74.5, 70, 945),
            ("2012-10-30T12:00:00Z", "", "EX", 40.5, -77.0, 45, 969),
        ],
    },
    {
        "stormId": "AL092008", "name": "IKE", "year": 2008, "landfallState": "TX", "landfallCategory": 2, "peakWindKt": 125,
        "track": [
            ("2008-09-11T12:00:00Z", "", "HU", 24.5, -87.0, 85, 944),
            ("2008-09-12T12:00:00Z", "", "HU", 26.5, -90.8, 90, 954),
            ("2008-09-13T00:00:00Z", "", "HU", 28.3, -94.0, 95, 952),
            ("2008-09-13T07:00:00Z", "L", "HU", 29.3, -94.8, 95, 950),
            ("2008-09-13T18:00:00Z", "", "HU", 31.2, -95.2, 65, 968),
            ("2008-09-14T06:00:00Z", "", "TS", 34.0, -94.0, 45, 982),
        ],
    },
    {
        "stormId": "AL122005", "name": "KATRINA", "year": 2005, "landfallState": "LA", "landfallCategory": 3, "peakWindKt": 150,
        "track": [
            ("2005-08-25T22:30:00Z", "L", "HU", 25.9, -80.1, 70, 984),
            ("2005-08-27T00:00:00Z", "", "HU", 24.6, -84.2, 95, 965),
            ("2005-08-28T18:00:00Z", "", "HU", 26.3, -88.6, 150, 902),
            ("2005-08-29T11:10:00Z", "L", "HU", 29.3, -89.6, 110, 920),
            ("2005-08-29T14:45:00Z", "L", "HU", 30.2, -89.6, 105, 928),
            ("2005-08-30T00:00:00Z", "", "TS", 32.6, -89.1, 55, 960),
        ],
    },
    {
        "stormId": "AL041992", "name": "ANDREW", "year": 1992, "landfallState": "FL", "landfallCategory": 5, "peakWindKt": 150,
        "track": [
            ("1992-08-23T18:00:00Z", "", "HU", 25.4, -76.5, 135, 922),
            ("1992-08-24T06:00:00Z", "", "HU", 25.5, -79.2, 145, 922),
            ("1992-08-24T09:05:00Z", "L", "HU", 25.5, -80.3, 145, 922),
            ("1992-08-24T18:00:00Z", "", "HU", 26.2, -83.5, 115, 950),
            ("1992-08-25T18:00:00Z", "", "HU", 28.5, -89.2, 125, 937),
            ("1992-08-26T08:30:00Z", "L", "HU", 29.6, -91.5, 105, 956),
        ],
    },
)


def _fallback_storms() -> list[HurdatStorm]:
    out: list[HurdatStorm] = []
    for raw in _FALLBACK_RAW:
        pts = tuple(
            TrackPoint(
                datetime_utc=pt[0],
                record_id=pt[1],
                status=pt[2],
                lat=pt[3],
                lon=pt[4],
                wind_kt=pt[5],
                pressure_mb=pt[6],
            )
            for pt in raw["track"]
        )
        lf_cat, lf_state, lf_status, lf_all = _summary_fields(list(pts), int(raw["year"]), str(raw["stormId"]))
        out.append(
            HurdatStorm(
                storm_id=raw["stormId"],
                name=raw["name"],
                year=raw["year"],
                track=pts,
                landfall_category=lf_cat,
                landfall_state=lf_state,
                peak_wind_kt=raw["peakWindKt"],
                landfall_status=lf_status,
                landfalls=lf_all,
            )
        )
    return out


# Process-level TTL cache (max 1 catalog entry) to stay well within the 2 GB RAM / 1400 MB process cap
_CATALOG_CACHE: dict[str, Any] = {"ts": 0.0, "storms": None, "live": False, "source": ""}


def fetch_hurdat2_catalog(*, force_refresh: bool = False) -> tuple[list[HurdatStorm], bool, str]:
    """Fetch and parse NOAA HURDAT2 Atlantic catalog with graceful offline fallback."""
    now = time.monotonic()
    if (
        not force_refresh
        and _CATALOG_CACHE["storms"] is not None
        and (now - float(_CATALOG_CACHE["ts"])) < CACHE_TTL_S
    ):
        return _CATALOG_CACHE["storms"], bool(_CATALOG_CACHE["live"]), str(_CATALOG_CACHE["source"])

    for url in HURDAT2_URLS:
        try:
            with httpx.Client(timeout=FETCH_TIMEOUT_S, follow_redirects=True) as client:
                resp = client.get(url, headers={"User-Agent": "RoaringLion-ExposureEclipse/1.0"})
                if resp.status_code == 200 and len(resp.text) > 50_000:
                    storms = parse_hurdat2(resp.text, min_year=MIN_YEAR)
                    if storms:
                        src = f"NOAA HURDAT2 ({len(storms)} storms, 1950-2025)"
                        _CATALOG_CACHE.update({"ts": now, "storms": storms, "live": True, "source": src})
                        return storms, True, src
        except Exception:
            continue

    storms = _fallback_storms()
    src = "NOAA HURDAT2 Curated Fallback (14 Major US Landfalls)"
    _CATALOG_CACHE.update({"ts": now, "storms": storms, "live": False, "source": src})
    return storms, False, src


# ─────────────────────────── Parametric Holland / Willoughby Wind Field ───────────────────────────


def willoughby_rmax_nm(vmax_kt: float, lat: float) -> float:
    """Willoughby & Rahn (2004/2006) parametric radius of maximum winds (nautical miles)."""
    vmax_ms = max(float(vmax_kt), 34.0) * 0.514444
    rmax_km = 46.4 * math.exp(-0.0155 * vmax_ms + 0.0169 * abs(lat))
    rmax_nm = rmax_km / 1.852
    return round(max(8.0, min(65.0, rmax_nm)), 1)


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compass bearing (0=N, 90=E, 180=S, 270=W) from point 1 to point 2."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _distance_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Fast equirectangular distance in nautical miles (accurate within ~0.5% at storm scales)."""
    dlat = (lat2 - lat1) * NM_PER_DEG_LAT
    dlon = (lon2 - lon1) * NM_PER_DEG_LAT * max(math.cos(math.radians(0.5 * (lat1 + lat2))), 0.15)
    return math.hypot(dlat, dlon)


def _quad_radius(quads: tuple[int, int, int, int] | None, bearing: float) -> float:
    if not quads:
        return 0.0
    # Quadrants: 0=NE (0-90), 1=SE (90-180), 2=SW (180-270), 3=NW (270-360)
    idx = int((bearing % 360.0) // 90.0) % 4
    return float(quads[idx])


def _holland_symmetric(distance_nm: float, vmax_kt: float, rmax_nm: float, holland_b: float) -> float:
    """Holland (1980). Peaks at Vmax when r = Rmax and is below Vmax on both sides."""
    if distance_nm <= 1e-9 or rmax_nm <= 0:
        return 0.0
    b = max(0.8, min(2.5, float(holland_b)))
    ratio = (rmax_nm / distance_nm) ** b
    return float(vmax_kt) * math.sqrt(max(0.0, ratio * math.exp(1.0 - ratio)))


def holland_wind_kt(
    distance_nm: float,
    vmax_kt: float,
    rmax_nm: float,
    *,
    holland_b: float = 1.35,
    bearing_deg: float = 0.0,
    heading_deg: float = 0.0,
    forward_speed_kt: float = 12.0,
    r64_quads: tuple[int, int, int, int] | None = None,
    r50_quads: tuple[int, int, int, int] | None = None,
    r34_quads: tuple[int, int, int, int] | None = None,
) -> float:
    """Parametric Holland (1980) wind (kt) with Earth-relative Vmax-anchored asymmetry.

    NOAA HURDAT2 ``vmax_kt`` is already Earth-relative (including right-front forward
    motion). Anchoring the translational term as ``0.5 * V_t * (cos(rel_angle) - 1)``
    peaks at ``Vmax`` in the right-front eyewall, drops to ``Vmax - V_t`` on the left-rear
    side, and decays continuously outside ``Rmax`` via Holland B or published quadrant radii.
    """
    if vmax_kt < 34.0 or distance_nm < 0 or rmax_nm <= 0:
        return 0.0

    rel_angle = math.radians(bearing_deg - (heading_deg + 90.0))
    asym_boost = 0.5 * max(0.0, min(forward_speed_kt, 30.0)) * (math.cos(rel_angle) - 1.0)
    v_rmax = float(vmax_kt) + asym_boost

    if distance_nm <= rmax_nm + 1e-9:
        return max(0.0, v_rmax)

    r64 = _quad_radius(r64_quads, bearing_deg)
    r50 = _quad_radius(r50_quads, bearing_deg)
    r34 = _quad_radius(r34_quads, bearing_deg)
    if max(r64, r50, r34) > 0:
        knots: list[tuple[float, float]] = [(rmax_nm, v_rmax)]
        if r64 > knots[-1][0] * 1.05 and vmax_kt >= 64:
            knots.append((r64, 64.0))
        if r50 > knots[-1][0] * 1.05 and vmax_kt > 50:
            knots.append((r50, min(50.0, float(vmax_kt))))
        if r34 > knots[-1][0] * 1.05 and vmax_kt >= 34:
            knots.append((r34, 34.0))
        if distance_nm > knots[-1][0] * 1.05:
            return 0.0
        for (r0, v0), (r1, v1) in zip(knots, knots[1:]):
            if distance_nm <= r1 * 1.05:
                t = math.log(max(distance_nm, r0) / r0) / max(math.log(r1 / r0), 1e-6)
                t = max(0.0, min(1.0, t))
                v = v0 + t * (v1 - v0)
                return v if v >= 34.0 else 0.0
        return 0.0

    v_sym = _holland_symmetric(distance_nm, vmax_kt, rmax_nm, holland_b)
    anchor = 0.0 if vmax_kt <= 0 else v_sym / float(vmax_kt)
    v = v_sym + asym_boost * anchor
    return v if v >= 34.0 else 0.0


def _radius_for_threshold_nm(
    threshold_kt: float,
    vmax_kt: float,
    rmax_nm: float,
    *,
    holland_b: float,
    bearing_deg: float,
    heading_deg: float,
    forward_speed_kt: float,
    r64_quads: tuple[int, int, int, int] | None = None,
    r50_quads: tuple[int, int, int, int] | None = None,
    r34_quads: tuple[int, int, int, int] | None = None,
) -> float:
    """Solve for the outer radius (nm) along a bearing where wind drops below threshold_kt."""
    if vmax_kt < threshold_kt:
        return 0.0
    # Fast binary search between rmax and 320 nm
    lo = rmax_nm
    hi = 320.0
    if holland_wind_kt(
        lo, vmax_kt, rmax_nm,
        holland_b=holland_b, bearing_deg=bearing_deg, heading_deg=heading_deg,
        forward_speed_kt=forward_speed_kt, r64_quads=r64_quads, r50_quads=r50_quads, r34_quads=r34_quads,
    ) < threshold_kt:
        return 0.0
    for _ in range(12):
        mid = 0.5 * (lo + hi)
        v = holland_wind_kt(
            mid, vmax_kt, rmax_nm,
            holland_b=holland_b, bearing_deg=bearing_deg, heading_deg=heading_deg,
            forward_speed_kt=forward_speed_kt, r64_quads=r64_quads, r50_quads=r50_quads, r34_quads=r34_quads,
        )
        if v >= threshold_kt:
            lo = mid
        else:
            hi = mid
    return lo


def _convex_hull(points: list[tuple[float, float]]) -> list[list[float]]:
    """Andrew's monotone chain convex hull returning a closed GeoJSON linear ring [[lon, lat], ...]."""
    pts = sorted(set((round(x, 4), round(y, 4)) for x, y in points))
    if len(pts) < 3:
        return [[p[0], p[1]] for p in pts]

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    ring = [[p[0], p[1]] for p in hull]
    if ring and ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def _asymmetric_fix_ring(
    lat: float,
    lon: float,
    threshold_kt: float,
    vmax_kt: float,
    rmax_nm: float,
    *,
    holland_b: float,
    heading_deg: float,
    forward_speed_kt: float,
    r64_quads: tuple[int, int, int, int] | None = None,
    r50_quads: tuple[int, int, int, int] | None = None,
    r34_quads: tuple[int, int, int, int] | None = None,
    steps: int = 20,
) -> list[tuple[float, float]]:
    cos_lat = max(math.cos(math.radians(lat)), 0.2)
    pts: list[tuple[float, float]] = []
    for k in range(steps):
        brg = (360.0 * k) / steps
        r_nm = _radius_for_threshold_nm(
            threshold_kt, vmax_kt, rmax_nm,
            holland_b=holland_b, bearing_deg=brg, heading_deg=heading_deg,
            forward_speed_kt=forward_speed_kt, r64_quads=r64_quads, r50_quads=r50_quads, r34_quads=r34_quads,
        )
        if r_nm <= 0:
            continue
        r_deg = r_nm / NM_PER_DEG_LAT
        rad = math.radians(brg)
        p_lat = lat + r_deg * math.cos(rad)
        p_lon = lon + (r_deg / cos_lat) * math.sin(rad)
        pts.append((p_lon, p_lat))
    return pts


SWATH_BANDS: tuple[tuple[int, str, str, float], ...] = (
    (34, "34 kt Tropical Storm", "#38bdf8", 0.16),
    (50, "50 kt Storm Force", "#f59e0b", 0.22),
    (64, "64 kt Cat 1+ Hurricane", "#f97316", 0.28),
    (96, "96 kt Major Hurricane (Cat 3+)", "#dc2626", 0.36),
    (113, "113 kt Extreme Wind (Cat 4+)", "#7f1d1d", 0.44),
)


def build_track_wind_swaths(
    storm_id: str,
    name: str,
    track: list[TrackPoint] | tuple[TrackPoint, ...],
    *,
    rmax_override_nm: float | None = None,
    holland_b: float = 1.35,
    forward_speed_kt: float = 12.0,
) -> dict[str, Any]:
    """Generate asymmetric full-track Holland/Willoughby wind swath polygons (GeoJSON FeatureCollection)."""
    # Focus on Western Atlantic / Gulf / US coastal basin fixes (lat >= 15, lon <= -55)
    basin_pts = [pt for pt in track if pt.lat >= 15.0 and pt.lon <= -55.0 and pt.wind_kt >= 34]
    if not basin_pts:
        basin_pts = [pt for pt in track if pt.wind_kt >= 34]
    if not basin_pts:
        return {"type": "FeatureCollection", "features": []}

    # Compute heading per fix
    headings: list[float] = []
    for idx, pt in enumerate(basin_pts):
        if idx + 1 < len(basin_pts):
            nxt = basin_pts[idx + 1]
            headings.append(_bearing_deg(pt.lat, pt.lon, nxt.lat, nxt.lon))
        elif idx > 0:
            prv = basin_pts[idx - 1]
            headings.append(_bearing_deg(prv.lat, prv.lon, pt.lat, pt.lon))
        else:
            headings.append(330.0)

    peak_kt = max(pt.wind_kt for pt in basin_pts)
    features: list[dict[str, Any]] = []

    for band_kt, label, color, opacity in SWATH_BANDS:
        if peak_kt < band_kt:
            continue
        # Group contiguous runs of fixes >= band_kt into clean swept corridor polygons
        runs: list[list[int]] = []
        cur_run: list[int] = []
        for idx, pt in enumerate(basin_pts):
            if pt.wind_kt >= band_kt:
                cur_run.append(idx)
            elif cur_run:
                runs.append(cur_run)
                cur_run = []
        if cur_run:
            runs.append(cur_run)

        for run in runs:
            # Build overlapping pairwise segment hulls so curved tracks follow the path tightly
            if len(run) == 1:
                idx = run[0]
                pt = basin_pts[idx]
                rmax = rmax_override_nm or willoughby_rmax_nm(pt.wind_kt, pt.lat)
                ring_pts = _asymmetric_fix_ring(
                    pt.lat, pt.lon, band_kt, pt.wind_kt, rmax,
                    holland_b=holland_b, heading_deg=headings[idx], forward_speed_kt=forward_speed_kt,
                    r64_quads=pt.r64_quads, r50_quads=pt.r50_quads, r34_quads=pt.r34_quads,
                )
                ring = _convex_hull(ring_pts)
                if len(ring) >= 4:
                    features.append({
                        "type": "Feature",
                        "properties": {
                            "stormId": storm_id,
                            "name": name,
                            "bandKt": band_kt,
                            "label": label,
                            "color": color,
                            "opacity": opacity,
                            "windMph": round(peak_kt * KT_TO_MPH, 1),
                        },
                        "geometry": {"type": "Polygon", "coordinates": [ring]},
                    })
            else:
                # Sweep pairwise consecutive fixes so curved tracks remain accurate
                for a_idx, b_idx in zip(run, run[1:]):
                    pt_a, pt_b = basin_pts[a_idx], basin_pts[b_idx]
                    rmax_a = rmax_override_nm or willoughby_rmax_nm(pt_a.wind_kt, pt_a.lat)
                    rmax_b = rmax_override_nm or willoughby_rmax_nm(pt_b.wind_kt, pt_b.lat)
                    pts_a = _asymmetric_fix_ring(
                        pt_a.lat, pt_a.lon, band_kt, pt_a.wind_kt, rmax_a,
                        holland_b=holland_b, heading_deg=headings[a_idx], forward_speed_kt=forward_speed_kt,
                        r64_quads=pt_a.r64_quads, r50_quads=pt_a.r50_quads, r34_quads=pt_a.r34_quads,
                        steps=14,
                    )
                    pts_b = _asymmetric_fix_ring(
                        pt_b.lat, pt_b.lon, band_kt, pt_b.wind_kt, rmax_b,
                        holland_b=holland_b, heading_deg=headings[b_idx], forward_speed_kt=forward_speed_kt,
                        r64_quads=pt_b.r64_quads, r50_quads=pt_b.r50_quads, r34_quads=pt_b.r34_quads,
                        steps=14,
                    )
                    ring = _convex_hull(pts_a + pts_b)
                    if len(ring) >= 4:
                        features.append({
                            "type": "Feature",
                            "properties": {
                                "stormId": storm_id,
                                "name": name,
                                "bandKt": band_kt,
                                "label": label,
                                "color": color,
                                "opacity": opacity,
                                "windMph": round(max(pt_a.wind_kt, pt_b.wind_kt) * KT_TO_MPH, 1),
                            },
                            "geometry": {"type": "Polygon", "coordinates": [ring]},
                        })

    return {"type": "FeatureCollection", "features": features}


def _segment_fraction(lat: float, lon: float, a: TrackPoint, b: TrackPoint) -> tuple[float, float, float, float]:
    """Project (lat, lon) onto segment a→b in equirectangular nm. Returns t, dist, lat, lon."""
    mid = 0.5 * (a.lat + b.lat)
    scale = NM_PER_DEG_LAT * max(math.cos(math.radians(mid)), 0.15)
    bx = (b.lon - a.lon) * scale
    by = (b.lat - a.lat) * NM_PER_DEG_LAT
    px = (lon - a.lon) * scale
    py = (lat - a.lat) * NM_PER_DEG_LAT
    denom = bx * bx + by * by
    t = 0.0 if denom < 1e-9 else max(0.0, min(1.0, (px * bx + py * by) / denom))
    cy = a.lat + t * (b.lat - a.lat)
    cx = a.lon + t * (b.lon - a.lon)
    return t, _distance_nm(cy, cx, lat, lon), cy, cx


def _lerp_quads(
    qa: tuple[int, int, int, int] | None,
    qb: tuple[int, int, int, int] | None,
    t: float,
) -> tuple[int, int, int, int] | None:
    if not qa and not qb:
        return None
    if not qa:
        return qb
    if not qb:
        return qa
    return tuple(int(round(qa[i] + t * (qb[i] - qa[i]))) for i in range(4))  # type: ignore[return-value]


def max_wind_mph_at_point(
    lat: float,
    lon: float,
    track: list[TrackPoint] | tuple[TrackPoint, ...],
    *,
    rmax_override_nm: float | None = None,
    holland_b: float = 1.35,
    forward_speed_kt: float = 12.0,
) -> float:
    """Peak sustained wind (mph) at (lat, lon), including the closest point on each track segment."""
    best_kt = 0.0

    def consider(
        pt_lat: float,
        pt_lon: float,
        wind_kt: float,
        heading: float,
        r64: tuple[int, int, int, int] | None,
        r50: tuple[int, int, int, int] | None,
        r34: tuple[int, int, int, int] | None,
    ) -> None:
        nonlocal best_kt
        if wind_kt < 34.0:
            return
        dist = _distance_nm(pt_lat, pt_lon, lat, lon)
        if dist > 320.0:
            return
        rmax = rmax_override_nm or willoughby_rmax_nm(wind_kt, pt_lat)
        brg = _bearing_deg(pt_lat, pt_lon, lat, lon)
        w = holland_wind_kt(
            dist, wind_kt, rmax,
            holland_b=holland_b, bearing_deg=brg, heading_deg=heading,
            forward_speed_kt=forward_speed_kt,
            r64_quads=r64, r50_quads=r50, r34_quads=r34,
        )
        if w > best_kt:
            best_kt = w

    n = len(track)
    for idx, pt in enumerate(track):
        if idx + 1 < n:
            hdg = _bearing_deg(pt.lat, pt.lon, track[idx + 1].lat, track[idx + 1].lon)
        elif idx > 0:
            hdg = _bearing_deg(track[idx - 1].lat, track[idx - 1].lon, pt.lat, pt.lon)
        else:
            hdg = 330.0
        consider(pt.lat, pt.lon, pt.wind_kt, hdg, pt.r64_quads, pt.r50_quads, pt.r34_quads)

    for idx in range(n - 1):
        a = track[idx]
        b = track[idx + 1]
        if a.wind_kt < 34 and b.wind_kt < 34:
            continue
        t, dist, cy, cx = _segment_fraction(lat, lon, a, b)
        if t <= 1e-6 or t >= 1.0 - 1e-6:
            continue
        wind = a.wind_kt + t * (b.wind_kt - a.wind_kt)
        if wind < 34.0 or dist > 320.0:
            continue
        heading = _bearing_deg(a.lat, a.lon, b.lat, b.lon)
        consider(
            cy,
            cx,
            wind,
            heading,
            _lerp_quads(a.r64_quads, b.r64_quads, t),
            _lerp_quads(a.r50_quads, b.r50_quads, t),
            _lerp_quads(a.r34_quads, b.r34_quads, t),
        )
    return round(best_kt * KT_TO_MPH, 1)


def generate_parametric_wind_field(
    *,
    storm_id: str | None = None,
    name: str | None = None,
    landfall_lat: float | None = None,
    landfall_lon: float | None = None,
    heading_deg: float = 330.0,
    forward_speed_kt: float = 12.0,
    peak_wind_kt: int = 130,
    central_pressure_mb: int | None = None,
    rmax_nm: float | None = None,
    holland_b: float = 1.35,
) -> dict[str, Any]:
    """Generate a parametric Holland/Willoughby hurricane track & wind field.

    If ``storm_id`` matches a HURDAT2 storm, uses that storm's real track (with optional
    intensity/Rmax/Holland-B overrides). Otherwise synthesizes a realistic 8-fix approach,
    landfall, and Kaplan-DeMaria inland-decay track around (landfall_lat, landfall_lon).
    """
    catalog, _, _ = fetch_hurdat2_catalog()
    base_storm = (
        next((s for s in catalog if s.storm_id.upper() == storm_id.upper()), None)
        if storm_id
        else None
    )

    if base_storm is not None:
        # Scale winds if user overrode peak_wind_kt
        scale = (peak_wind_kt / base_storm.peak_wind_kt) if (peak_wind_kt and base_storm.peak_wind_kt > 0) else 1.0
        track: list[TrackPoint] = [
            TrackPoint(
                datetime_utc=p.datetime_utc,
                record_id=p.record_id,
                status=p.status,
                lat=p.lat,
                lon=p.lon,
                wind_kt=max(20, min(185, int(round(p.wind_kt * scale)))),
                pressure_mb=p.pressure_mb,
                r34_quads=p.r34_quads if abs(scale - 1.0) < 0.05 else None,
                r50_quads=p.r50_quads if abs(scale - 1.0) < 0.05 else None,
                r64_quads=p.r64_quads if abs(scale - 1.0) < 0.05 else None,
            )
            for p in base_storm.track
        ]
        sid = base_storm.storm_id
        sname = name or base_storm.name
        year = base_storm.year
        lf_cat, lf_state, lf_status, lf_all = _summary_fields(track, year, sid)
        used_rmax = rmax_nm or willoughby_rmax_nm(max(p.wind_kt for p in track), track[len(track) // 2].lat)
    else:
        lat0 = landfall_lat if landfall_lat is not None else 25.76
        lon0 = landfall_lon if landfall_lon is not None else -80.19
        hdg_rad = math.radians(heading_deg)
        step_nm = max(35.0, forward_speed_kt * 6.0)  # 6-hour step
        cos_lat = max(math.cos(math.radians(lat0)), 0.25)
        dlat_step = (step_nm / NM_PER_DEG_LAT) * math.cos(hdg_rad)
        dlon_step = (step_nm / NM_PER_DEG_LAT / cos_lat) * math.sin(hdg_rad)

        # 4 pre-landfall fixes, landfall at t=0, 3 post-landfall Kaplan-DeMaria decay fixes
        offsets = (-4, -3, -2, -1, 0, 1, 2, 3)
        wind_factors = (0.76, 0.86, 0.94, 0.98, 1.00, 0.72, 0.50, 0.36)
        pres0 = central_pressure_mb or max(885, int(round(1012 - (peak_wind_kt * 0.72))))
        track = []
        for idx, (k, wf) in enumerate(zip(offsets, wind_factors)):
            w = max(25, int(round(peak_wind_kt * wf)))
            p_mb = min(1010, int(round(pres0 + (peak_wind_kt - w) * 0.65)))
            track.append(
                TrackPoint(
                    datetime_utc=f"2027-09-{15 + (idx // 4):02d}T{(idx % 4) * 6:02d}:00:00Z",
                    record_id="L" if k == 0 else "",
                    status="HU" if w >= 64 else "TS",
                    lat=round(lat0 + k * dlat_step, 3),
                    lon=round(lon0 + k * dlon_step, 3),
                    wind_kt=w,
                    pressure_mb=p_mb,
                )
            )
        sid = f"SYN-{int(abs(lat0 * 10))}{int(abs(lon0 * 10))}-{peak_wind_kt}"
        sname = (name or "SYNTHETIC STORM").strip().upper()
        year = 2027
        lf_cat, lf_state, lf_status, lf_all = _summary_fields(track, year, sid)
        used_rmax = rmax_nm or willoughby_rmax_nm(peak_wind_kt, lat0)

    swaths = build_track_wind_swaths(
        sid,
        sname,
        track,
        rmax_override_nm=rmax_nm,
        holland_b=holland_b,
        forward_speed_kt=forward_speed_kt,
    )
    affected_states = affected_states_for_track(
        track, landfall_state=lf_state, landfall_states=tuple(lf.state for lf in lf_all)
    )
    rps = region_perils_for_states(affected_states)
    actual_peak = max(p.wind_kt for p in track)

    return {
        "stormId": sid,
        "name": sname,
        "year": year,
        "synthetic": base_storm is None,
        "landfallState": lf_state or "",
        "landfallCategory": lf_cat if lf_status == "landfall" else -2,
        "landfallStatus": lf_status,
        "landfallLabel": landfall_phrase(lf_all, status=lf_status),
        "landfalls": [
            {"state": lf.state, "category": lf.category, "windKt": lf.wind_kt} for lf in lf_all
        ],
        "peakWindKt": actual_peak,
        "peakWindMph": round(actual_peak * KT_TO_MPH, 1),
        "rmaxNm": round(used_rmax, 1),
        "hollandB": round(holland_b, 2),
        "forwardSpeedKt": round(forward_speed_kt, 1),
        "headingDeg": round(heading_deg, 1),
        "affectedStates": affected_states,
        "regionPerils": rps,
        "presetId": preset_id_for_landfall(lf_state),
        "track": [
            {
                "lat": p.lat,
                "lon": p.lon,
                "windKt": p.wind_kt,
                "windMph": round(p.wind_kt * KT_TO_MPH, 1),
                "pressureMb": p.pressure_mb,
                "category": category_for_wind(p.wind_kt),
                "status": p.status,
                "datetime": p.datetime_utc,
                "isLandfall": "L" in p.record_id,
            }
            for p in track
        ],
        "windSwaths": swaths,
        "model": f"Holland (1980) / Willoughby (2006) · B={holland_b:.2f}, Rmax={used_rmax:.1f} nm",
    }
