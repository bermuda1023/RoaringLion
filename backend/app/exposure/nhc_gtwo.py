"""NHC Graphical Tropical Weather Outlook (GTWO) 7-day formation areas.

Ported from ExposureEclipse (`backend/app/services/nhc_gtwo.py`).
"""

from __future__ import annotations

import re
import urllib.request
from dataclasses import dataclass

from app.exposure.nhc_gis import _extract_coord_list, _iter_placemarks, _kml_from_kmz
from app.exposure.ttl_cache import TtlCache, read_bounded

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
FETCH_TIMEOUT_S = 15
MAX_GTWO_BYTES = 4 * 1024 * 1024
GTWO_URL = "https://www.nhc.noaa.gov/xgtwo/gtwo_{basin}.kmz"
GTWO_BASINS: tuple[str, ...] = ("atl", "pac", "cpac")

_KML_CACHE: TtlCache[str, bytes] = TtlCache(ttl_s=600, maxsize=4)

_STYLE_BUCKET: dict[str, tuple[str, int]] = {
    "0": ("none", 0), "1": ("low", 20), "2": ("medium", 50), "3": ("high", 80),
    "zero": ("none", 0), "zerox": ("none", 0),
    "lo": ("low", 20), "low": ("low", 20), "lowx": ("low", 20),
    "med": ("medium", 50), "medx": ("medium", 50),
    "hi": ("high", 80), "hig": ("high", 80), "higx": ("high", 80), "high": ("high", 80),
}
_PCT_RE = re.compile(r"(\d{1,3})\s*percent", re.IGNORECASE)


def _bucket_for_percent(pct: int) -> str:
    if pct == 0:
        return "none"
    if pct < 40:
        return "low"
    if pct < 60:
        return "medium"
    return "high"


def _classify(style_url: str, desc: str) -> tuple[int, str]:
    m = _PCT_RE.search(desc or "")
    if m:
        pct = min(100, max(0, int(m.group(1))))
        return pct, _bucket_for_percent(pct)
    key = (style_url or "").lstrip("#").strip().lower()
    if key in _STYLE_BUCKET:
        bucket, pct = _STYLE_BUCKET[key]
        return pct, bucket
    return 0, "none"


@dataclass(slots=True, frozen=True)
class GTWOArea:
    basin: str
    chance_pct: int
    chance_bucket: str
    label: str
    description: str
    ring: list[tuple[float, float]]
    marker: tuple[float, float] | None


@dataclass(slots=True, frozen=True)
class GTWOBundle:
    basin: str
    areas: list[GTWOArea]
    issued_note: str | None = None
    note: str | None = None


def _download_kml(url: str) -> bytes | None:
    hit = _KML_CACHE.get(url)
    if hit is not None:
        return hit
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
            payload = read_bounded(resp, MAX_GTWO_BYTES)
    except Exception:
        return None
    if url.lower().endswith(".kmz"):
        try:
            kml = _kml_from_kmz(payload)
        except Exception:
            return None
    else:
        kml = payload
    if kml:
        _KML_CACHE.set(url, kml)
    return kml


def _text(el) -> str:
    return (el.text or "").strip() if el is not None else ""


def _extract_issued_from_doc_name(kml_bytes: bytes) -> str | None:
    text = kml_bytes.decode("utf-8", errors="replace")[:2000]
    m = re.search(
        r"([A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4})",
        text,
    )
    return m.group(1) if m else None


def _parse_gtwo(payload: bytes, basin: str) -> tuple[list[GTWOArea], str | None]:
    issued = _extract_issued_from_doc_name(payload)
    polys: list[GTWOArea] = []
    points: list[tuple[str, tuple[float, float]]] = []

    for pm in _iter_placemarks(payload):
        polygon = pm.find("Polygon")
        point = pm.find("Point")
        style_url = _text(pm.find("styleUrl"))
        name = _text(pm.find("name"))
        desc = _text(pm.find("description"))

        if polygon is not None:
            ring_el = polygon.find(".//outerBoundaryIs/LinearRing/coordinates")
            if ring_el is None or not (ring_el.text or "").strip():
                continue
            coords = _extract_coord_list(ring_el.text or "")
            if len(coords) < 3:
                continue
            if coords[0] != coords[-1]:
                coords.append(coords[0])
            pct, bucket = _classify(style_url, desc)
            polys.append(
                GTWOArea(
                    basin=basin,
                    chance_pct=pct,
                    chance_bucket=bucket,
                    label=name or f"Area {len(polys) + 1}",
                    description=desc[:500],
                    ring=coords,
                    marker=None,
                )
            )
        elif point is not None:
            coords_el = point.find("coordinates")
            if coords_el is None or not (coords_el.text or "").strip():
                continue
            coords = _extract_coord_list(coords_el.text or "")
            if coords:
                points.append((style_url, coords[0]))

    paired: list[GTWOArea] = []
    for i, area in enumerate(polys):
        marker: tuple[float, float] | None = points[i][1] if i < len(points) else None
        paired.append(
            GTWOArea(
                basin=area.basin,
                chance_pct=area.chance_pct,
                chance_bucket=area.chance_bucket,
                label=area.label,
                description=area.description,
                ring=area.ring,
                marker=marker,
            )
        )
    return paired, issued


def fetch_gtwo(basin: str) -> GTWOBundle:
    basin_lc = basin.lower()
    if basin_lc not in GTWO_BASINS:
        return GTWOBundle(basin=basin_lc, areas=[], note=f"Unknown basin '{basin}'.")
    url = GTWO_URL.format(basin=basin_lc)
    payload = _download_kml(url)
    if payload is None:
        return GTWOBundle(
            basin=basin_lc,
            areas=[],
            note=f"NHC GTWO KMZ for basin '{basin_lc}' unreachable.",
        )
    try:
        areas, issued = _parse_gtwo(payload, basin_lc)
    except Exception:
        return GTWOBundle(basin=basin_lc, areas=[], note="GTWO KML could not be parsed.")
    note = None
    if not areas:
        note = f"NHC GTWO for basin '{basin_lc}' shows no active formation areas."
    return GTWOBundle(basin=basin_lc, areas=areas, issued_note=issued, note=note)


def clear_cache() -> None:
    _KML_CACHE.clear()


__all__ = [
    "GTWOArea",
    "GTWOBundle",
    "GTWO_BASINS",
    "clear_cache",
    "fetch_gtwo",
]
