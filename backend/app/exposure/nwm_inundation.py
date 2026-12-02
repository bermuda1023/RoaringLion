"""NOAA National Water Model (NWM) modelled flood inundation extent.

Ported from ExposureEclipse (`backend/app/services/nwm_inundation.py`).
Requires a bounded bbox (<= 25 deg^2) so upstream MapServer does not
silently truncate. Degrades cleanly when unavailable.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
NWM_INUNDATION_URL = (
    "https://maps.water.noaa.gov/server/rest/services/nwm/"
    "ana_inundation_extent/MapServer/0/query"
)
NWM_ATTRIBUTION = "NOAA/NWS National Water Model — Analysis & Assimilation inundation extent (EXPERIMENTAL)"
NWM_ATTRIBUTION_URL = "https://water.noaa.gov/about/nwm"

FETCH_TIMEOUT_S = 12
CACHE_TTL_S = 600.0
_CACHE_MAX_ENTRIES = 4
ESRI_TRANSFER_LIMIT = 2000
MAX_INUNDATION_FEATURES = 500
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_BBOX_DEG2 = 25.0
DEFAULT_SIMPLIFY_DEG = 0.001

_CACHE: dict[tuple, tuple[float, tuple[list[dict], bool, str | None]]] = {}


class InundationUnavailable(RuntimeError):
    """Raised when NWM inundation MapServer is unreachable or returns an error."""


@dataclass(slots=True, frozen=True)
class InundationBundle:
    features: list[dict]
    truncated: bool
    reference_time: str | None
    notes: list[str]


def _cache_get(key: tuple) -> tuple[list[dict], bool, str | None] | None:
    hit = _CACHE.get(key)
    if hit is None:
        return None
    stamped, value = hit
    if time.monotonic() - stamped > CACHE_TTL_S:
        _CACHE.pop(key, None)
        return None
    return value


def _cache_put(key: tuple, value: tuple[list[dict], bool, str | None]) -> None:
    if len(_CACHE) >= _CACHE_MAX_ENTRIES:
        oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
        _CACHE.pop(oldest, None)
    _CACHE[key] = (time.monotonic(), value)


def bbox_area_deg2(bbox: tuple[float, float, float, float]) -> float:
    west, south, east, north = bbox
    return abs(east - west) * abs(north - south)


def _well_formed(coords, depth: int) -> bool:
    if not isinstance(coords, list) or not coords:
        return False
    if depth == 0:
        return (
            len(coords) >= 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in coords[:2])
        )
    return all(_well_formed(c, depth - 1) for c in coords)


def _clean(feature: dict) -> dict | None:
    geom = feature.get("geometry")
    if not isinstance(geom, dict) or geom.get("type") not in ("Polygon", "MultiPolygon"):
        return None
    if not _well_formed(geom.get("coordinates"), 2 if geom["type"] == "Polygon" else 3):
        return None
    props = feature.get("properties") or {}
    return {
        "type": "Feature",
        "geometry": geom,
        "properties": {
            "reachId": props.get("feature_id"),
            "streamflowCfs": props.get("streamflow_cfs"),
        },
    }


def fetch_inundation(
    *,
    bbox: tuple[float, float, float, float],
    simplify_deg: float = DEFAULT_SIMPLIFY_DEG,
) -> InundationBundle:
    area = bbox_area_deg2(bbox)
    if area > MAX_BBOX_DEG2:
        raise ValueError(
            f"bbox covers {area:,.1f} sq deg, limit {MAX_BBOX_DEG2:,.0f}; zoom in for NWM inundation."
        )

    key = (tuple(round(v, 4) for v in bbox), round(simplify_deg, 6))
    cached = _cache_get(key)
    if cached is None:
        params = {
            "where": "1=1",
            "outFields": "feature_id,streamflow_cfs,reference_time",
            "returnGeometry": "true",
            "geometry": ",".join(str(v) for v in bbox),
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "outSR": "4326",
            "f": "geojson",
        }
        if simplify_deg > 0:
            params["maxAllowableOffset"] = str(simplify_deg)
        req = urllib.request.Request(
            NWM_INUNDATION_URL + "?" + urllib.parse.urlencode(params),
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
                raw_body = r.read(MAX_RESPONSE_BYTES + 1)
            if len(raw_body) > MAX_RESPONSE_BYTES:
                raise InundationUnavailable(f"response exceeded {MAX_RESPONSE_BYTES:,} bytes")
            data = json.loads(raw_body.decode("utf-8"))
        except InundationUnavailable:
            raise
        except Exception as exc:
            raise InundationUnavailable(str(exc)) from exc
        if isinstance(data, dict) and "error" in data:
            raise InundationUnavailable(str(data.get("error")))

        raw = data.get("features") or []
        feats = [c for c in (_clean(f) for f in raw[:MAX_INUNDATION_FEATURES]) if c is not None]
        truncated = (
            bool(data.get("exceededTransferLimit"))
            or len(raw) >= ESRI_TRANSFER_LIMIT
            or len(raw) > MAX_INUNDATION_FEATURES
        )
        ref = next(
            (
                f.get("properties", {}).get("reference_time")
                for f in raw
                if (f.get("properties") or {}).get("reference_time")
            ),
            None,
        )
        cached = (feats, truncated, ref)
        _cache_put(key, cached)

    features, truncated, reference_time = cached
    notes = [
        "NOAA NWM inundation is EXPERIMENTAL, covers ~30% of US population, "
        "and models riverine flooding only (excludes coastal surge)."
    ]
    if truncated:
        notes.append(f"Extent truncated at {ESRI_TRANSFER_LIMIT:,} reaches; zoom in for full detail.")
    elif not features:
        notes.append("No modelled riverine inundation in this view.")

    return InundationBundle(
        features=features,
        truncated=truncated,
        reference_time=reference_time,
        notes=notes,
    )


def clear_cache() -> None:
    _CACHE.clear()


__all__ = [
    "DEFAULT_SIMPLIFY_DEG",
    "InundationBundle",
    "InundationUnavailable",
    "MAX_BBOX_DEG2",
    "NWM_ATTRIBUTION",
    "NWM_ATTRIBUTION_URL",
    "bbox_area_deg2",
    "clear_cache",
    "fetch_inundation",
]
