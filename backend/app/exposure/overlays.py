"""Lightweight Exposure Eclipse overlays & industry book for RoaringLion.

Designed to stay well within Render's 2 GB RAM host and 1400 MB process cap:
- Industry exposure CSV (86 KB, 1,276 US counties) is lazy-loaded once.
- Hazard grids (tornado / hail, ~650 KB each) are read on demand and not pinned
  permanently in RAM.
- Historical hurricane tracks + analytical wind-field swaths are pure compact
  structures (~15 KB).
- Live wildfire (NIFC/WFIGS) and live flood (NWS alerts) proxy real public
  feeds with short TTL caches (max 4 entries, 6s timeout) and deterministic
  fallback footprints if offline or empty.
"""

from __future__ import annotations

import csv
import json
import math
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import httpx

DATA_DIR = Path(__file__).resolve().parent / "data"

# ── US state centroids for county fallback lat/lon when rendering industry layer ──
STATE_CENTROIDS: dict[str, tuple[float, float]] = {
    "AL": (32.8, -86.8), "AK": (64.2, -152.5), "AZ": (34.3, -111.7), "AR": (34.9, -92.4),
    "CA": (37.2, -119.5), "CO": (39.0, -105.5), "CT": (41.6, -72.7), "DE": (39.0, -75.5),
    "DC": (38.9, -77.0), "FL": (28.1, -81.6), "GA": (32.6, -83.4), "HI": (20.8, -156.3),
    "ID": (44.4, -114.6), "IL": (40.0, -89.2), "IN": (39.9, -86.3), "IA": (42.0, -93.5),
    "KS": (38.5, -98.4), "KY": (37.5, -85.3), "LA": (31.0, -92.0), "ME": (45.3, -69.2),
    "MD": (39.0, -76.8), "MA": (42.3, -71.8), "MI": (44.3, -85.4), "MN": (46.3, -94.3),
    "MS": (32.7, -89.7), "MO": (38.4, -92.5), "MT": (46.9, -109.6), "NE": (41.5, -99.8),
    "NV": (39.3, -116.6), "NH": (43.7, -71.6), "NJ": (40.1, -74.7), "NM": (34.4, -106.1),
    "NY": (42.9, -75.5), "NC": (35.5, -79.4), "ND": (47.4, -100.5), "OH": (40.4, -82.8),
    "OK": (35.6, -97.5), "OR": (43.9, -120.6), "PA": (40.9, -77.8), "RI": (41.7, -71.5),
    "SC": (33.9, -80.9), "SD": (44.4, -100.2), "TN": (35.8, -86.3), "TX": (31.5, -99.3),
    "UT": (39.3, -111.7), "VT": (44.1, -72.7), "VA": (37.5, -78.8), "WA": (47.4, -120.5),
    "WV": (38.6, -80.6), "WI": (44.6, -89.7), "WY": (43.0, -107.5), "PR": (18.2, -66.5),
}


# ─────────────────────────── Industry Exposure Book ───────────────────────────


@dataclass(frozen=True, slots=True)
class IndustryCountyRow:
    geography_id: str
    state: str
    county: str
    residential_m: float
    commercial_m: float
    auto_m: float
    bundled_m: float


@lru_cache(maxsize=1)
def _load_industry_rows() -> tuple[IndustryCountyRow, ...]:
    path = DATA_DIR / "industry_exposure_counties.csv"
    if not path.exists():
        return ()
    rows: list[IndustryCountyRow] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            gid = (row.get("geographyId") or "").strip()
            if not gid:
                continue
            res_m = round(float(row["residentialTiv"]) / 1_000_000.0, 2)
            com_m = round(float(row["commercialTiv"]) / 1_000_000.0, 2)
            auto_m = round(float(row.get("autoTiv") or 0.0) / 1_000_000.0, 2)
            bundled_m = round(res_m + com_m + auto_m, 2)
            rows.append(
                IndustryCountyRow(
                    geography_id=gid,
                    state=(row.get("state") or "").strip(),
                    county=(row.get("county") or "").strip(),
                    residential_m=res_m,
                    commercial_m=com_m,
                    auto_m=auto_m,
                    bundled_m=bundled_m,
                )
            )
    return tuple(rows)


@lru_cache(maxsize=1)
def _industry_by_geo() -> dict[str, IndustryCountyRow]:
    return {r.geography_id: r for r in _load_industry_rows()}


@lru_cache(maxsize=1)
def industry_rows_by_state() -> dict[str, tuple[IndustryCountyRow, ...]]:
    by_state: dict[str, list[IndustryCountyRow]] = {}
    for r in _load_industry_rows():
        if r.bundled_m > 0:
            by_state.setdefault(r.state, []).append(r)
    return {st: tuple(rows) for st, rows in by_state.items()}


def county_industry_tiv_m(geography_id: str) -> float | None:
    """Return bundled US industry TIV ($M) for a county geographyId, or None if absent."""
    if not geography_id:
        return None
    by_geo = _industry_by_geo()
    hit = by_geo.get(geography_id)
    if hit is not None:
        return hit.bundled_m
    tail = geography_id.split("-")[-1]
    if len(tail) == 5 and tail.isdigit():
        for gid, row in by_geo.items():
            if gid.endswith("-" + tail):
                return row.bundled_m
    return None


def build_industry_exposure_payload(
    segment: Literal["BUNDLED", "RESIDENTIAL", "COMMERCIAL", "AUTO"] = "BUNDLED",
) -> dict[str, Any]:
    """Return Exposure Eclipse Industry client payload (1,276 US counties)."""
    seg = segment.upper()
    rows = _load_industry_rows()
    summary_path = DATA_DIR / "industry_exposure_summary.json"
    meta: dict[str, Any] = {}
    if summary_path.exists():
        meta = json.loads(summary_path.read_text(encoding="utf-8"))

    def _val(r: IndustryCountyRow) -> float:
        if seg == "RESIDENTIAL":
            return r.residential_m
        if seg == "COMMERCIAL":
            return r.commercial_m
        if seg == "AUTO":
            return r.auto_m
        return r.bundled_m

    total_m = round(sum(_val(r) for r in rows), 2)
    features = []
    for r in rows:
        tiv = _val(r)
        lat, lon = STATE_CENTROIDS.get(r.state, (38.0, -96.0))
        features.append(
            {
                "geographyId": r.geography_id,
                "name": f"{r.county}, {r.state}",
                "country": "US",
                "region": f"US-{r.state}",
                "lat": lat,
                "lon": lon,
                "tivM": tiv,
                "shareOfPortfolioPct": round((tiv / total_m) * 100.0, 4) if total_m > 0 else 0.0,
                "locationCount": 0,
                "perils": ["WS"],
                "residentialM": r.residential_m,
                "commercialM": r.commercial_m,
                "autoM": r.auto_m,
            }
        )
    features.sort(key=lambda x: -x["tivM"])

    return {
        "datasetId": meta.get("datasetId", "ds-industry-ws"),
        "cedentId": "ced-industry",
        "cedentName": "Industry (US Windstorm)",
        "currency": "USD",
        "source": meta.get("source", "USWS_TIV_ByLOB_ByState_ByCounty"),
        "segment": seg,
        "countyCount": len(rows),
        "totalTivM": total_m,
        "segmentTotalsM": {
            "BUNDLED": round(sum(r.bundled_m for r in rows), 2),
            "RESIDENTIAL": round(sum(r.residential_m for r in rows), 2),
            "COMMERCIAL": round(sum(r.commercial_m for r in rows), 2),
            "AUTO": round(sum(r.auto_m for r in rows), 2),
        },
        "note": meta.get(
            "note",
            "US windstorm industry TIV by county (Residential, Commercial, Auto). Kept strictly separate from client/portfolio TIV rollups.",
        ),
        "mapFeatures": features,
    }


# ─────────────────────────── Hazard Risk Grids ───────────────────────────


HAZARD_LEGENDS: dict[str, dict[str, Any]] = {
    "tornado": {
        "title": "Annual Tornado Risk (SPC/NOAA)",
        "unit": "events / 100 yrs",
        "source": "NOAA Storm Prediction Center (SPC) Historical Climatology",
        "sourceUrl": "https://www.spc.noaa.gov/wcm/",
        "palette": ["#fef3c7", "#fdba74", "#f97316", "#dc2626", "#7f1d1d"],
        "note": "Smoothed 0.4° CONUS tornado touchdown climatology grid.",
    },
    "hail": {
        "title": "Severe Hail Risk (SPC/NOAA ≥ 1 in)",
        "unit": "hail days / yr",
        "source": "NOAA Storm Prediction Center (SPC) Severe Hail Climatology",
        "sourceUrl": "https://www.spc.noaa.gov/wcm/",
        "palette": ["#e0e7ff", "#a5b4fc", "#6366f1", "#4338ca", "#312e81"],
        "note": "Smoothed 0.4° CONUS severe hail climatology grid.",
    },
    "wildfire": {
        "title": "Wildfire Burn Density (WFIGS 2016–2026)",
        "unit": "thousand-acre KDE / cell",
        "source": "NIFC WFIGS Interagency Perimeters 2016–2026, acres-weighted KDE",
        "sourceUrl": "https://data-nifc.opendata.arcgis.com/",
        "palette": ["#f8fafc", "#fef3c7", "#fdba74", "#fb923c", "#dc2626", "#7c2d12", "#1c0a05"],
        "note": "Real WFIGS fire perimeters Gaussian-smoothed burn-density climatology grid.",
    },
}


def load_hazard_grid(hazard: Literal["tornado", "hail", "wildfire"]) -> dict[str, Any]:
    """Read hazard grid JSON on demand (no permanent memory pin)."""
    filename = {
        "tornado": "hazard_tornado_grid.json",
        "hail": "hazard_hail_grid.json",
        "wildfire": "hazard_wildfire_grid.json",
    }[hazard]
    path = DATA_DIR / filename
    if not path.exists():
        return {"hazard": hazard, "stepDeg": 0.4, "grid": [], "legend": HAZARD_LEGENDS[hazard]}

    raw_data = json.loads(path.read_text(encoding="utf-8"))
    cells = raw_data.get("cells") or []
    step_deg = float(raw_data.get("stepDeg", 0.2))

    # Downsample fine grids to keep payload crisp and browser WebGL fast.
    sampled: list[dict[str, float]] = []
    if hazard == "wildfire":
        stride = 2 if len(cells) > 6000 else 1
        for c in cells[::stride]:
            val = float(c["raw"])
            if val <= 0:
                continue
            sampled.append({"lat": float(c["lat"]), "lon": float(c["lon"]), "raw": val})
        out_step = round(step_deg * (1.5 if stride > 1 else 1.0), 3)
    else:
        for c in cells:
            lat = float(c["lat"])
            lon = float(c["lon"])
            val = float(c["raw"])
            if val <= 0:
                continue
            if abs((round(lat * 10) % 4)) <= 1 and abs((round(lon * 10) % 4)) <= 1:
                sampled.append({"lat": lat, "lon": lon, "raw": val})
        out_step = max(step_deg * 2.0, 0.4)

    if not sampled and cells:
        sampled = [
            {"lat": float(c["lat"]), "lon": float(c["lon"]), "raw": float(c["raw"])}
            for c in cells[::4]
            if float(c["raw"]) > 0
        ]

    vals = [c["raw"] for c in sampled]
    raw_min = min(vals) if vals else 0.0
    raw_max = max(vals) if vals else 1.0
    span = max(raw_max - raw_min, 1e-6)

    grid = [
        {
            "lat": c["lat"],
            "lon": c["lon"],
            "raw": round(c["raw"], 3),
            "normalised": round((c["raw"] - raw_min) / span, 4),
        }
        for c in sampled
    ]
    stops = (
        [0, 3, 15, 50, 120, 280, 500]
        if hazard == "wildfire"
        else [round(raw_min + span * f, 2) for f in (0.0, 0.25, 0.5, 0.75, 1.0)]
    )
    legend = {**HAZARD_LEGENDS[hazard], "rawMin": round(raw_min, 2), "rawMax": round(raw_max, 2), "stops": stops}
    return {
        "hazard": hazard,
        "stepDeg": out_step,
        "grid": grid,
        "legend": legend,
    }


# ─────────────────────────── Hurricane Tracks & Wind Fields ───────────────────────────


def _cat_for_kt(wind_kt: int) -> int:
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


# Compact curated HURDAT2 tracks for major US landfalling hurricanes
HISTORICAL_HURRICANES: tuple[dict[str, Any], ...] = (
    {
        "stormId": "AL142024",
        "name": "MILTON",
        "year": 2024,
        "landfallState": "FL",
        "landfallCategory": 3,
        "peakWindKt": 155,
        "presetId": "preset-milton-2024",
        "regionPerils": ["US-FL-WS"],
        "track": [
            (22.1, -95.2, 55), (21.9, -92.8, 85), (21.7, -90.2, 155),
            (22.4, -88.0, 145), (24.1, -85.8, 140), (26.0, -83.8, 125),
            (27.28, -82.55, 105), (28.1, -81.1, 75), (28.8, -79.4, 65),
        ],
    },
    {
        "stormId": "AL092024",
        "name": "HELENE",
        "year": 2024,
        "landfallState": "FL",
        "landfallCategory": 4,
        "peakWindKt": 120,
        "presetId": "preset-michael-2018",
        "regionPerils": ["US-FL-WS", "US-SE-WS"],
        "track": [
            (19.5, -85.0, 45), (21.8, -86.2, 70), (24.6, -85.9, 95),
            (27.4, -84.9, 115), (30.1, -83.6, 120), (32.4, -82.8, 65),
            (35.2, -82.4, 40),
        ],
    },
    {
        "stormId": "AL022024",
        "name": "BERYL",
        "year": 2024,
        "landfallState": "TX",
        "landfallCategory": 1,
        "peakWindKt": 145,
        "presetId": "preset-laura-2020",
        "regionPerils": ["US-TX-WS"],
        "track": [
            (20.6, -87.4, 95), (22.3, -91.5, 55), (25.1, -95.2, 60),
            (27.6, -96.2, 70), (28.9, -95.9, 70), (30.4, -95.3, 55), (32.5, -94.5, 35),
        ],
    },
    {
        "stormId": "AL092022",
        "name": "IAN",
        "year": 2022,
        "landfallState": "FL",
        "landfallCategory": 4,
        "peakWindKt": 140,
        "presetId": "preset-ian-2022",
        "regionPerils": ["US-FL-WS", "US-SE-WS"],
        "track": [
            (19.2, -82.5, 65), (22.3, -83.8, 110), (24.6, -83.0, 105),
            (26.1, -82.5, 135), (26.67, -82.22, 130), (27.4, -81.4, 95),
            (28.5, -80.4, 65), (31.5, -79.4, 75), (33.3, -79.2, 75),
        ],
    },
    {
        "stormId": "AL092021",
        "name": "IDA",
        "year": 2021,
        "landfallState": "LA",
        "landfallCategory": 4,
        "peakWindKt": 130,
        "presetId": "preset-laura-2020",
        "regionPerils": ["US-TX-WS", "US-SE-WS"],
        "track": [
            (21.5, -83.0, 70), (24.5, -86.0, 85), (27.2, -88.7, 115),
            (29.1, -90.2, 130), (30.2, -90.8, 95), (32.1, -90.5, 45),
        ],
    },
    {
        "stormId": "AL132020",
        "name": "LAURA",
        "year": 2020,
        "landfallState": "LA",
        "landfallCategory": 4,
        "peakWindKt": 130,
        "presetId": "preset-laura-2020",
        "regionPerils": ["US-TX-WS"],
        "track": [
            (23.2, -85.0, 65), (25.2, -89.2, 85), (27.3, -92.5, 115),
            (29.78, -93.33, 130), (31.4, -93.4, 85), (33.5, -93.2, 45),
        ],
    },
    {
        "stormId": "AL142018",
        "name": "MICHAEL",
        "year": 2018,
        "landfallState": "FL",
        "landfallCategory": 5,
        "peakWindKt": 140,
        "presetId": "preset-michael-2018",
        "regionPerils": ["US-FL-WS", "US-SE-WS"],
        "track": [
            (21.8, -85.1, 65), (24.5, -86.1, 90), (27.3, -86.5, 115),
            (29.95, -85.42, 140), (31.6, -84.3, 85), (34.0, -81.8, 50),
        ],
    },
    {
        "stormId": "AL062018",
        "name": "FLORENCE",
        "year": 2018,
        "landfallState": "NC",
        "landfallCategory": 1,
        "peakWindKt": 130,
        "presetId": "preset-ne-cat3",
        "regionPerils": ["US-SE-WS"],
        "track": [
            (29.0, -68.0, 120), (31.8, -73.0, 105), (33.5, -76.5, 90),
            (34.2, -77.8, 80), (34.0, -79.2, 55), (34.5, -80.8, 35),
        ],
    },
    {
        "stormId": "AL112017",
        "name": "IRMA",
        "year": 2017,
        "landfallState": "FL",
        "landfallCategory": 4,
        "peakWindKt": 155,
        "presetId": "preset-ian-2022",
        "regionPerils": ["US-FL-WS", "US-SE-WS"],
        "track": [
            (21.5, -75.0, 135), (22.7, -79.5, 110), (24.7, -81.5, 115),
            (25.9, -81.7, 100), (27.9, -81.8, 75), (30.5, -82.8, 50),
        ],
    },
    {
        "stormId": "AL092017",
        "name": "HARVEY",
        "year": 2017,
        "landfallState": "TX",
        "landfallCategory": 4,
        "peakWindKt": 115,
        "presetId": "preset-laura-2020",
        "regionPerils": ["US-TX-WS"],
        "track": [
            (23.5, -93.0, 65), (25.6, -95.1, 90), (27.8, -96.9, 115),
            (28.5, -97.3, 85), (29.2, -96.2, 50), (29.7, -94.8, 45),
        ],
    },
    {
        "stormId": "AL182012",
        "name": "SANDY",
        "year": 2012,
        "landfallState": "NJ",
        "landfallCategory": 1,
        "peakWindKt": 100,
        "presetId": "preset-ne-cat3",
        "regionPerils": ["US-NE-WS"],
        "track": [
            (27.5, -76.9, 65), (31.5, -75.6, 65), (35.5, -71.5, 75),
            (38.4, -73.0, 80), (39.4, -74.5, 70), (40.5, -77.0, 45),
        ],
    },
    {
        "stormId": "AL092008",
        "name": "IKE",
        "year": 2008,
        "landfallState": "TX",
        "landfallCategory": 2,
        "peakWindKt": 125,
        "presetId": "preset-laura-2020",
        "regionPerils": ["US-TX-WS"],
        "track": [
            (24.5, -87.0, 85), (26.5, -90.8, 90), (28.3, -94.0, 95),
            (29.3, -94.8, 95), (31.2, -95.2, 65), (34.0, -94.0, 45),
        ],
    },
    {
        "stormId": "AL122005",
        "name": "KATRINA",
        "year": 2005,
        "landfallState": "LA",
        "landfallCategory": 3,
        "peakWindKt": 150,
        "presetId": "preset-laura-2020",
        "regionPerils": ["US-TX-WS", "US-FL-WS", "US-SE-WS"],
        "track": [
            (25.9, -80.1, 70), (24.6, -84.2, 95), (26.3, -88.6, 150),
            (29.3, -89.6, 110), (30.2, -89.6, 105), (32.6, -89.1, 55),
        ],
    },
    {
        "stormId": "AL041992",
        "name": "ANDREW",
        "year": 1992,
        "landfallState": "FL",
        "landfallCategory": 5,
        "peakWindKt": 150,
        "presetId": "preset-ian-2022",
        "regionPerils": ["US-FL-WS", "US-TX-WS"],
        "track": [
            (25.4, -76.5, 135), (25.5, -79.2, 145), (25.5, -80.3, 145),
            (26.2, -83.5, 115), (28.5, -89.2, 125), (29.6, -91.5, 105),
        ],
    },
)


def _circle_ring(lat: float, lon: float, radius_deg: float, steps: int = 24) -> list[list[float]]:
    cos_lat = max(math.cos(math.radians(lat)), 0.2)
    ring: list[list[float]] = []
    for i in range(steps + 1):
        ang = (2.0 * math.pi * i) / steps
        ring.append([
            round(lon + (radius_deg / cos_lat) * math.cos(ang), 4),
            round(lat + radius_deg * math.sin(ang), 4),
        ])
    return ring


def _wind_swath_features(storm: dict[str, Any]) -> list[dict[str, Any]]:
    """Build 34kt (TS), 50kt (Storm), and 64kt (Hurricane) wind swath polygons around peak/landfall fixes."""
    track = storm["track"]
    # Pick the strongest fixes near landfall (lat >= 23, lon <= -70)
    us_fixes = [pt for pt in track if pt[0] >= 23.0 and pt[1] <= -70.0] or list(track)
    peak_fix = max(us_fixes, key=lambda pt: pt[2])
    lat, lon, wind_kt = peak_fix

    # Radii scaled by peak wind intensity (in degrees latitude ~ 69 mi / deg)
    r64 = max(0.35, min(1.05, (wind_kt - 50) / 110.0)) if wind_kt >= 64 else 0.0
    r50 = max(0.65, min(1.65, (wind_kt - 35) / 80.0)) if wind_kt >= 50 else 0.0
    r34 = max(1.15, min(2.55, wind_kt / 58.0))

    features: list[dict[str, Any]] = []
    for band_kt, label, radius, color, opacity in (
        (34, "34 kt Tropical Storm", r34, "#38bdf8", 0.16),
        (50, "50 kt Storm Force", r50, "#f59e0b", 0.24),
        (64, "64 kt Hurricane Force", r64, "#dc2626", 0.34),
    ):
        if radius <= 0:
            continue
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "stormId": storm["stormId"],
                    "name": storm["name"],
                    "bandKt": band_kt,
                    "label": label,
                    "color": color,
                    "opacity": opacity,
                    "windMph": round(wind_kt * 1.15078, 1),
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [_circle_ring(lat, lon, radius)],
                },
            }
        )
    return features


def list_hurricane_tracks(
    *,
    year_min: int = 1950,
    year_max: int = 2026,
    min_category: int = 1,
    landfall_only: bool = True,
    landfall_states: set[str] | None = None,
    search: str | None = None,
    limit: int = 60,
    include_swaths: bool = True,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Return NOAA HURDAT2 historical hurricane tracks + Holland/Willoughby wind swaths."""
    from app.exposure.hurdat2 import (
        KT_TO_MPH,
        affected_states_for_track,
        build_track_wind_swaths,
        category_for_wind,
        fetch_hurdat2_catalog,
        landfall_phrase,
        preset_id_for_landfall,
        region_perils_for_states,
    )

    catalog, is_live, source_label = fetch_hurdat2_catalog(force_refresh=force_refresh)
    search_u = (search or "").strip().upper()
    storms_out: list[dict[str, Any]] = []
    matched_total = 0

    for s in catalog:
        if s.year < year_min or s.year > year_max:
            continue
        peak_cat = category_for_wind(s.peak_wind_kt)
        effective_cat = s.landfall_category if s.landfall_category != -2 else peak_cat
        if landfall_only and s.landfall_category == -2:
            continue
        hit_states = {lf.state for lf in s.landfalls}
        if landfall_states and not hit_states.intersection(landfall_states):
            continue
        if effective_cat < min_category:
            continue
        if search_u and search_u not in s.name.upper() and search_u not in s.storm_id.upper():
            continue

        matched_total += 1
        if len(storms_out) >= max(1, min(limit, 500)):
            continue

        affected_states = affected_states_for_track(
            s.track,
            landfall_state=s.landfall_state,
            landfall_states=tuple(lf.state for lf in s.landfalls),
        )
        rps = region_perils_for_states(affected_states)

        from app.exposure.ibtracs import lookup_ibtracs_fields

        track_pts = []
        for pt in s.track:
            ib = lookup_ibtracs_fields(s.storm_id, pt.datetime_utc)
            rmw_val = pt.rmax_nm or (ib.rmw_nm if ib else None)
            r34 = pt.r34_quads or (ib.r34_quads if ib else None)
            r50 = pt.r50_quads or (ib.r50_quads if ib else None)
            r64 = pt.r64_quads or (ib.r64_quads if ib else None)
            row_pt: dict[str, Any] = {
                "lat": pt.lat,
                "lon": pt.lon,
                "windKt": pt.wind_kt,
                "windMph": round(pt.wind_kt * KT_TO_MPH, 1),
                "pressureMb": pt.pressure_mb,
                "category": category_for_wind(pt.wind_kt),
                "status": pt.status,
                "datetime": pt.datetime_utc,
                "isLandfall": "L" in pt.record_id,
            }
            if rmw_val is not None:
                row_pt["rmaxNm"] = rmw_val
            if r34 is not None:
                row_pt["r34Quads"] = list(r34)
            if r50 is not None:
                row_pt["r50Quads"] = list(r50)
            if r64 is not None:
                row_pt["r64Quads"] = list(r64)
            track_pts.append(row_pt)
        # Compute full parametric wind swaths for the first 20 returned storms (others load on-demand)
        swaths = (
            build_track_wind_swaths(s.storm_id, s.name, s.track)
            if (include_swaths and len(storms_out) < 20)
            else {"type": "FeatureCollection", "features": []}
        )
        storms_out.append(
            {
                "stormId": s.storm_id,
                "name": s.name,
                "year": s.year,
                "landfallState": s.landfall_state or "",
                "landfallCategory": s.landfall_category if s.landfall_status == "landfall" else -2,
                "landfallStatus": s.landfall_status,
                "landfallLabel": landfall_phrase(s.landfalls, status=s.landfall_status),
                "landfalls": [
                    {"state": lf.state, "category": lf.category, "windKt": lf.wind_kt}
                    for lf in s.landfalls
                ],
                "peakWindKt": s.peak_wind_kt,
                "peakWindMph": round(s.peak_wind_kt * KT_TO_MPH, 1),
                "presetId": preset_id_for_landfall(s.landfall_state),
                "regionPerils": rps,
                "affectedStates": affected_states,
                "track": track_pts,
                "windSwaths": swaths,
            }
        )

    return {
        "live": is_live,
        "count": len(storms_out),
        "matchedTotal": matched_total,
        "catalogTotal": len(catalog),
        "storms": storms_out,
        "source": source_label,
    }


# ─────────────────────────── Live Wildfire & Flood Overlays ───────────────────────────

_LIVE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_LIVE_TTL_S = 300.0
_LIVE_MAX_ENTRIES = 4
_LIVE_MAX_RESPONSE_BYTES = 4 * 1024 * 1024

WFIGS_URL = (
    "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
    "WFIGS_Interagency_Perimeters_Current/FeatureServer/0/query"
)
NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"

FALLBACK_WILDFIRE_PERIMETERS: dict[str, Any] = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {
                "name": "Palisades / SoCal WUI Scenario",
                "state": "CA",
                "acres": 23448,
                "percentContained": 45,
                "cause": "Scenario Footprint",
                "regionPeril": "US-CA-WF",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [_circle_ring(34.07, -118.54, 0.22, steps=16)],
            },
        },
        {
            "type": "Feature",
            "properties": {
                "name": "Sonoma / North Bay WUI Scenario",
                "state": "CA",
                "acres": 36810,
                "percentContained": 30,
                "cause": "Scenario Footprint",
                "regionPeril": "US-CA-WF",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [_circle_ring(38.52, -122.78, 0.26, steps=16)],
            },
        },
        {
            "type": "Feature",
            "properties": {
                "name": "Butte / Sierra Foothills Scenario",
                "state": "CA",
                "acres": 41200,
                "percentContained": 25,
                "cause": "Scenario Footprint",
                "regionPeril": "US-CA-WF",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [_circle_ring(39.72, -121.58, 0.28, steps=16)],
            },
        },
    ],
}

FALLBACK_FLOOD_ALERTS: dict[str, Any] = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {
                "event": "Coastal Flood Warning",
                "severity": "Severe",
                "areaDesc": "Miami-Dade & Broward Coastal Corridor, FL",
                "state": "FL",
                "headline": "Coastal Flood Warning — South Florida",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [_circle_ring(25.92, -80.22, 0.42, steps=16)],
            },
        },
        {
            "type": "Feature",
            "properties": {
                "event": "Flash Flood Warning",
                "severity": "Moderate",
                "areaDesc": "Harris & Galveston Counties, TX",
                "state": "TX",
                "headline": "Flash Flood Warning — Upper Texas Coast",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [_circle_ring(29.62, -95.20, 0.45, steps=16)],
            },
        },
    ],
}


def _cache_get(key: str) -> dict[str, Any] | None:
    hit = _LIVE_CACHE.get(key)
    if hit is None:
        return None
    ts, val = hit
    if time.monotonic() - ts > _LIVE_TTL_S:
        _LIVE_CACHE.pop(key, None)
        return None
    return val


def _cache_put(key: str, val: dict[str, Any]) -> None:
    if len(_LIVE_CACHE) >= _LIVE_MAX_ENTRIES:
        oldest = min(_LIVE_CACHE, key=lambda k: _LIVE_CACHE[k][0])
        _LIVE_CACHE.pop(oldest, None)
    _LIVE_CACHE[key] = (time.monotonic(), val)


def fetch_live_wildfire(
    *,
    include_heat: bool = True,
    day_range: int = 1,
    bbox: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """Fetch current NIFC/WFIGS wildfire perimeters + NASA FIRMS heat.

    Degrades cleanly to empty layers when upstream providers are unreachable
    (no invented perimeters or detections).
    """
    cache_key = f"wildfire:{include_heat}:{day_range}:{bbox}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    notes: list[str] = []
    features: list[dict[str, Any]] = []
    live = False
    try:
        params: dict[str, str] = {
            "where": "1=1",
            "outFields": "poly_IncidentName,poly_GISAcres,attr_PercentContained,attr_POOState,attr_FireCause",
            "returnGeometry": "true",
            "outSR": "4326",
            "f": "geojson",
            "resultRecordCount": "80",
            "orderByFields": "poly_GISAcres DESC",
        }
        if bbox is not None:
            w, s, e, n = bbox
            params["geometry"] = f"{w},{s},{e},{n}"
            params["geometryType"] = "esriGeometryEnvelope"
            params["inSR"] = "4326"
            params["spatialRel"] = "esriSpatialRelIntersects"
        with httpx.Client(timeout=5.0, follow_redirects=True) as client:
            resp = client.get(WFIGS_URL, params=params, headers={"User-Agent": "RoaringLion-ExposureEclipse/1.0"})
            if resp.status_code == 200 and len(resp.content) <= _LIVE_MAX_RESPONSE_BYTES:
                payload = resp.json()
                raw_feats = payload.get("features") or []
                for f in raw_feats[:80]:
                    geom = f.get("geometry")
                    props = f.get("properties") or {}
                    if not geom:
                        continue
                    state_raw = str(props.get("attr_POOState") or "").replace("US-", "").strip()
                    features.append(
                        {
                            "type": "Feature",
                            "properties": {
                                "name": props.get("poly_IncidentName") or "Active Incident",
                                "state": state_raw or "CA",
                                "acres": round(float(props.get("poly_GISAcres") or 0.0), 1),
                                "percentContained": props.get("attr_PercentContained"),
                                "cause": props.get("attr_FireCause") or "Active",
                            },
                            "geometry": geom,
                        }
                    )
                live = True
    except Exception:
        notes.append("Live NIFC/WFIGS perimeter feed unavailable.")

    active_fires_out: list[dict[str, Any]] = []
    heat_shape_features: list[dict[str, Any]] = []
    if include_heat:
        from app.exposure.live_wildfire import cluster_heat_shapes, fetch_firms_active_fires

        raw_fires, firms_note = fetch_firms_active_fires(bbox=bbox, day_range=day_range)
        if firms_note:
            notes.append(firms_note)
        shapes, kept = cluster_heat_shapes(raw_fires)
        active_fires_out = [
            {
                "lat": a.lat,
                "lon": a.lon,
                "brightnessK": a.brightness_k,
                "frpMw": a.frp_mw,
                "confidence": a.confidence,
                "satellite": a.satellite,
                "source": a.source,
                "acquiredAt": a.acquired_at,
            }
            for a in kept
        ]
        heat_shape_features = [
            {
                "type": "Feature",
                "properties": {
                    "detectionCount": sh.detection_count,
                    "maxFrpMw": sh.max_frp_mw,
                    "sumFrpMw": sh.sum_frp_mw,
                    "firstDetectedAt": sh.first_detected_at,
                    "lastDetectedAt": sh.last_detected_at,
                },
                "geometry": sh.geometry,
            }
            for sh in shapes
        ]

    by_state: dict[str, dict[str, Any]] = {}
    for f in features:
        st = str(f["properties"].get("state") or "CA")
        slot = by_state.setdefault(st, {"state": st, "fireCount": 0, "acres": 0.0})
        slot["fireCount"] += 1
        slot["acres"] = round(slot["acres"] + float(f["properties"].get("acres") or 0.0), 1)

    result = {
        "live": live,
        "source": "NIFC / WFIGS Interagency Perimeters + NASA FIRMS" if live else "NIFC / WFIGS unavailable",
        "perimeters": {"type": "FeatureCollection", "features": features},
        "activeFires": active_fires_out,
        "heatShapes": {"type": "FeatureCollection", "features": heat_shape_features},
        "affectedStates": sorted(by_state.values(), key=lambda x: -x["acres"]),
        "counts": {
            "perimeters": len(features),
            "activeFires": len(active_fires_out),
            "heatShapes": len(heat_shape_features),
        },
        "notes": notes,
    }
    if live or active_fires_out:
        _cache_put(cache_key, result)
    return result


FLOOD_EVENTS = frozenset({
    "Flood Warning", "Flood Watch", "Flood Advisory", "Flood Statement",
    "Flash Flood Warning", "Flash Flood Watch", "Coastal Flood Warning",
    "Coastal Flood Watch", "Coastal Flood Advisory",
})
SEVERITY_RANK = {"Unknown": 0, "Minor": 1, "Moderate": 2, "Severe": 3, "Extreme": 4}


def fetch_live_flood(
    min_severity: str = "Minor",
    *,
    bbox: tuple[float, float, float, float] | None = None,
    include_inundation: bool = False,
) -> dict[str, Any]:
    """Fetch active NWS polygon flood alerts + optional NOAA NWM inundation.

    Degrades cleanly to empty layers when upstream providers are unreachable.
    """
    min_rank = SEVERITY_RANK.get(min_severity, 1)
    cache_key = f"flood:{min_rank}:{bbox}:{include_inundation}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    notes: list[str] = []
    features: list[dict[str, Any]] = []
    live = False
    try:
        from app.exposure.weather_alerts import iter_geojson_features, slim_geometry

        with httpx.Client(timeout=5.0, follow_redirects=True) as client:
            with client.stream(
                "GET",
                NWS_ALERTS_URL,
                params={"status": "actual", "message_type": "alert"},
                headers={"User-Agent": "RoaringLion-ExposureEclipse/1.0", "Accept": "application/geo+json"},
            ) as resp:
                if resp.status_code == 200:
                    for f in iter_geojson_features(resp.iter_bytes(chunk_size=65_536)):
                        props = f.get("properties") or {}
                        ev = str(props.get("event") or "")
                        if ev not in FLOOD_EVENTS:
                            continue
                        sev = str(props.get("severity") or "Minor")
                        if SEVERITY_RANK.get(sev, 1) < min_rank:
                            continue
                        geom = f.get("geometry")
                        if not geom:
                            continue
                        features.append(
                            {
                                "type": "Feature",
                                "properties": {
                                    "event": ev,
                                    "severity": sev,
                                    "areaDesc": props.get("areaDesc") or "",
                                    "headline": props.get("headline") or ev,
                                },
                                "geometry": slim_geometry(geom),
                            }
                        )
                        if len(features) >= 120:
                            break
                    live = True
    except Exception:
        notes.append("Live NWS flood alert feed unavailable.")

    inundation_features: list[dict[str, Any]] = []
    inundation_meta: dict[str, Any] = {"available": False, "truncated": False, "referenceTime": None}
    if include_inundation and bbox is not None:
        from app.exposure.nwm_inundation import InundationUnavailable, fetch_inundation

        try:
            inund = fetch_inundation(bbox=bbox)
            inundation_features = inund.features
            inundation_meta = {
                "available": True,
                "truncated": inund.truncated,
                "referenceTime": inund.reference_time,
            }
            notes.extend(inund.notes)
        except (ValueError, InundationUnavailable) as exc:
            notes.append(f"NOAA NWM inundation unavailable: {exc}")

    result = {
        "live": live,
        "minSeverity": min_severity,
        "source": "NOAA / NWS Active Alerts" + (" + NWM Inundation" if inundation_meta["available"] else ""),
        "alerts": {"type": "FeatureCollection", "features": features},
        "inundation": {"type": "FeatureCollection", "features": inundation_features},
        "inundationMeta": inundation_meta,
        "counts": {"alerts": len(features), "inundation": len(inundation_features)},
        "notes": notes,
    }
    if live or inundation_meta["available"]:
        _cache_put(cache_key, result)
    return result
