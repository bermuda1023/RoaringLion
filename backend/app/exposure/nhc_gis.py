"""NHC KMZ/KML product parsers (forecast track, prior advisories, cone, 34/50/64 kt radii, peak surge).

Ported from ExposureEclipse (`backend/app/services/nhc_gis.py`).
Stdlib-only (`zipfile` + `xml.etree.ElementTree`); degrades cleanly to empty
lists when NHC is unreachable or a product is absent.
"""

from __future__ import annotations

import io
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from app.exposure.ttl_cache import TtlCache, read_bounded

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
FETCH_TIMEOUT_S = 15
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
MAX_CACHE_ITEM_BYTES = 1 * 1024 * 1024
_DOWNLOAD_CACHE: TtlCache[str, bytes] = TtlCache(ttl_s=180, maxsize=12)

_HOURS_RE = re.compile(r"(\d+)\s*hr\s*Forecast", re.IGNORECASE)
_WIND_RE = re.compile(r"Maximum Wind:\s*(\d+)\s*knots?", re.IGNORECASE)
_VALID_RE = re.compile(r"Valid at:\s*([^<]+?)\s*(?:</td>|\|)", re.IGNORECASE)
_INITIAL_MARKER = "Advisory Information"


@dataclass(slots=True, frozen=True)
class NHCForecastFix:
    lat: float
    lon: float
    wind_kt: int
    hours_out: int
    valid_time: str


@dataclass(slots=True, frozen=True)
class NHCSurgePolygon:
    coords: list[tuple[float, float]]
    surge_range: str
    color: str


def _download(url: str, *, refresh: bool = False) -> bytes:
    if not refresh:
        hit = _DOWNLOAD_CACHE.get(url)
        if hit is not None:
            return hit
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
        payload = read_bounded(resp, MAX_DOWNLOAD_BYTES)
    if payload and len(payload) <= MAX_CACHE_ITEM_BYTES:
        _DOWNLOAD_CACHE.set(url, payload)
    return payload


def _kml_from_kmz(payload: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        for name in z.namelist():
            if name.lower().endswith(".kml"):
                return z.read(name)
    raise ValueError("KMZ archive contains no .kml file")


def _fetch_kml(url: str, *, refresh: bool = False) -> bytes:
    payload = _download(url, refresh=refresh)
    if url.lower().endswith(".kmz"):
        return _kml_from_kmz(payload)
    return payload


def _iter_placemarks(kml_bytes: bytes):
    text = kml_bytes.decode("utf-8", errors="replace")
    text = re.sub(r"""\sxmlns(:\w+)?=['"][^'"]+['"]""", "", text)
    root = ET.fromstring(text)
    yield from root.iter("Placemark")


def _extract_coord_list(text: str) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for tok in text.replace("\n", " ").replace("\t", " ").split():
        parts = tok.split(",")
        if len(parts) < 2:
            continue
        try:
            lon = float(parts[0])
            lat = float(parts[1])
        except ValueError:
            continue
        out.append((lon, lat))
    return out


def _closed(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(coords) >= 3 and coords[0] != coords[-1]:
        coords = coords + [coords[0]]
    return coords


def fetch_forecast_track(kmz_url: str, *, refresh: bool = False) -> list[NHCForecastFix]:
    try:
        kml = _fetch_kml(kmz_url, refresh=refresh)
    except Exception:
        return []
    fixes: list[NHCForecastFix] = []
    for pm in _iter_placemarks(kml):
        point = pm.find("Point")
        if point is None:
            continue
        coords_el = point.find("coordinates")
        if coords_el is None or not (coords_el.text or "").strip():
            continue
        coords = _extract_coord_list(coords_el.text or "")
        if not coords:
            continue
        lon, lat = coords[0]

        desc_el = pm.find("description")
        desc = desc_el.text or "" if desc_el is not None else ""

        hours_out: int | None = None
        if _INITIAL_MARKER in desc:
            hours_out = 0
        else:
            m = _HOURS_RE.search(desc)
            if m:
                hours_out = int(m.group(1))
        if hours_out is None:
            continue

        wind_kt = 0
        wm = _WIND_RE.search(desc)
        if wm:
            wind_kt = int(wm.group(1))

        valid_time = ""
        vm = _VALID_RE.search(desc)
        if vm:
            valid_time = vm.group(1).strip()

        fixes.append(
            NHCForecastFix(
                lat=lat, lon=lon, wind_kt=wind_kt, hours_out=hours_out, valid_time=valid_time,
            )
        )
    fixes.sort(key=lambda f: f.hours_out)
    return fixes


def parse_wind_radii_kml(kml_bytes: bytes) -> list[tuple[int, list[tuple[float, float]]]]:
    out: list[tuple[int, list[tuple[float, float]]]] = []
    for pm in _iter_placemarks(kml_bytes):
        name_el = pm.find("name")
        name = (name_el.text or "").strip() if name_el is not None else ""
        if not name.isdigit():
            continue
        wind = int(name)
        if wind not in (34, 50, 64):
            continue
        polygon = pm.find("Polygon")
        if polygon is None:
            continue
        ring = polygon.find(".//outerBoundaryIs/LinearRing/coordinates")
        if ring is None or not (ring.text or "").strip():
            continue
        coords = _closed(_extract_coord_list(ring.text or ""))
        if len(coords) >= 4:
            out.append((wind, coords))
    out.sort(key=lambda item: item[0])
    return out


def fetch_wind_radii(
    kmz_url: str, *, refresh: bool = False,
) -> list[tuple[int, list[tuple[float, float]]]]:
    try:
        kml = _fetch_kml(kmz_url, refresh=refresh)
    except Exception:
        return []
    try:
        return parse_wind_radii_kml(kml)
    except Exception:
        return []


def fetch_track_cone(kmz_url: str, *, refresh: bool = False) -> list[tuple[float, float]]:
    try:
        kml = _fetch_kml(kmz_url, refresh=refresh)
    except Exception:
        return []
    for pm in _iter_placemarks(kml):
        polygon = pm.find("Polygon")
        if polygon is None:
            continue
        ring = polygon.find(".//outerBoundaryIs/LinearRing/coordinates")
        if ring is None or not (ring.text or "").strip():
            continue
        coords = _extract_coord_list(ring.text or "")
        if len(coords) >= 3:
            return _closed(coords)
    return []


def fetch_peak_surge(kml_url: str, *, refresh: bool = False) -> list[NHCSurgePolygon]:
    try:
        kml = _fetch_kml(kml_url, refresh=refresh)
    except Exception:
        return []
    polygons: list[NHCSurgePolygon] = []
    for pm in _iter_placemarks(kml):
        polygon = pm.find("Polygon")
        if polygon is None:
            continue
        ring = polygon.find(".//outerBoundaryIs/LinearRing/coordinates")
        if ring is None or not (ring.text or "").strip():
            continue
        coords = _extract_coord_list(ring.text or "")
        if len(coords) < 3:
            continue
        coords = _closed(coords)

        desc_el = pm.find("description")
        surge_range = ""
        color = "gray"
        if desc_el is not None and desc_el.text:
            try:
                data = json.loads(desc_el.text.strip())
                surge_range = str(data.get("peak_surge_range") or "")
                color = str(data.get("color") or "gray")
            except (ValueError, TypeError):
                pass
        if not surge_range:
            name_el = pm.find("name")
            if name_el is not None and name_el.text and "..." in name_el.text:
                surge_range = name_el.text.rsplit("...", 1)[-1].strip()

        polygons.append(
            NHCSurgePolygon(coords=coords, surge_range=surge_range, color=color)
        )
    return polygons


def _prior_advisory_labels(current_adv_num: str, n_prior: int) -> list[str]:
    m = re.match(r"^(\d+)([A-Za-z]?)$", current_adv_num.strip())
    if not m:
        return []
    num = int(m.group(1))
    has_a = bool(m.group(2))
    out: list[str] = []
    if has_a:
        out.append(f"{num:03d}")
    n = num - 1
    while len(out) < n_prior * 2 and n >= 1:
        out.append(f"{n:03d}A")
        out.append(f"{n:03d}")
        n -= 1
    return out


def fetch_prior_forecast_tracks(
    atcf_id: str,
    current_adv_num: str,
    *,
    n_prior: int = 4,
    timeout_s: float = 8.0,
) -> list[tuple[str, list[NHCForecastFix]]]:
    labels = _prior_advisory_labels(current_adv_num, n_prior)
    if not labels:
        return []
    base_url = f"https://www.nhc.noaa.gov/storm_graphics/api/{atcf_id.upper()}_"
    results: dict[str, list[NHCForecastFix]] = {}
    pool = ThreadPoolExecutor(max_workers=min(8, len(labels)))
    futures = {
        pool.submit(fetch_forecast_track, f"{base_url}{label}adv_TRACK.kmz"): label
        for label in labels
    }
    try:
        for fut in as_completed(futures, timeout=timeout_s):
            label = futures[fut]
            try:
                fixes = fut.result()
            except Exception:
                continue
            if fixes:
                results[label] = fixes
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return [(lbl, results[lbl]) for lbl in labels if lbl in results][:n_prior]


__all__ = [
    "NHCForecastFix",
    "NHCSurgePolygon",
    "fetch_forecast_track",
    "fetch_peak_surge",
    "fetch_prior_forecast_tracks",
    "fetch_track_cone",
    "fetch_wind_radii",
    "parse_wind_radii_kml",
]
