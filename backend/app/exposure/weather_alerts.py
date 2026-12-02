"""NWS active weather alerts filtered to hurricane/flood/severe events.

Ported from ExposureEclipse (`backend/app/services/weather_alerts.py`).
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Iterable, Iterator

NWS_USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"
FETCH_TIMEOUT_S = 15
# Streamed byte ceiling: stops reading further features cleanly (keeping alerts
# already parsed) rather than buffering the full body or blanking the layer.
MAX_ALERTS_STREAM_BYTES = 32 * 1024 * 1024
_MAX_SINGLE_FEATURE_BYTES = 1 * 1024 * 1024
MAX_KEPT_ALERTS = 200
MAX_RING_VERTICES = 200


class AlertFeedUnavailable(RuntimeError):
    """Raised when NWS active alerts cannot be reached or parsed."""


RELEVANT_EVENTS: frozenset[str] = frozenset(
    {
        "Hurricane Warning", "Hurricane Watch",
        "Tropical Storm Warning", "Tropical Storm Watch",
        "Storm Surge Warning", "Storm Surge Watch",
        "Tornado Warning", "Tornado Watch",
        "Flash Flood Warning", "Flash Flood Emergency", "Flood Warning", "Flood Watch",
        "Coastal Flood Warning", "Coastal Flood Watch", "Coastal Flood Advisory",
        "Extreme Wind Warning",
        "High Wind Warning", "High Wind Watch",
        "Special Marine Warning",
        "Tropical Cyclone Statement",
    }
)

SEVERITY_RANK = {"Extreme": 4, "Severe": 3, "Moderate": 2, "Minor": 1, "Unknown": 0}


@dataclass(slots=True, frozen=True)
class WeatherAlert:
    alert_id: str
    event: str
    headline: str
    severity: str
    urgency: str
    certainty: str
    sent_at: str
    expires_at: str
    areas_affected: str
    geometry: dict | None


def _bbox_intersects(
    geometry: dict | None,
    bbox: tuple[float, float, float, float] | None,
) -> bool:
    if bbox is None or geometry is None:
        return True
    west, south, east, north = bbox

    def _walk(coords) -> bool:
        if not coords:
            return False
        if isinstance(coords[0], (int, float)):
            lon, lat = coords[0], coords[1]
            return west <= lon <= east and south <= lat <= north
        return any(_walk(c) for c in coords)

    return _walk(geometry.get("coordinates"))


def _thin_ring(ring: list, max_vertices: int = MAX_RING_VERTICES) -> list:
    if len(ring) <= max_vertices or max_vertices < 4:
        return ring
    closed = len(ring) >= 2 and ring[0] == ring[-1]
    pts = ring[:-1] if closed else ring
    keep = max_vertices - (1 if closed else 0)
    if len(pts) <= keep:
        return ring
    step = (len(pts) - 1) / (keep - 1)
    thinned = [pts[round(i * step)] for i in range(keep)]
    if closed:
        thinned.append(thinned[0])
    return thinned


def slim_geometry(geometry: dict | None, max_vertices: int = MAX_RING_VERTICES) -> dict | None:
    """Reduce oversized polygon rings while preserving GeoJSON validity and closure."""
    if not isinstance(geometry, dict):
        return geometry
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if not coords:
        return geometry
    if gtype == "Polygon":
        return {
            "type": "Polygon",
            "coordinates": [_thin_ring(r, max_vertices) for r in coords if isinstance(r, list)],
        }
    if gtype == "MultiPolygon":
        return {
            "type": "MultiPolygon",
            "coordinates": [
                [_thin_ring(r, max_vertices) for r in poly if isinstance(r, list)]
                for poly in coords
                if isinstance(poly, list)
            ],
        }
    return geometry


def _iter_url_chunks(resp, chunk_bytes: int = 65_536) -> Iterator[bytes]:
    while True:
        try:
            chunk = resp.read(chunk_bytes)
        except TypeError:
            chunk = resp.read()
            if chunk:
                yield chunk.encode("utf-8", errors="replace") if isinstance(chunk, str) else chunk
            return
        if not chunk:
            return
        yield chunk.encode("utf-8", errors="replace") if isinstance(chunk, str) else chunk


def iter_geojson_features(
    chunks: Iterable[bytes],
    *,
    max_stream_bytes: int = MAX_ALERTS_STREAM_BYTES,
) -> Iterator[dict]:
    """Incrementally yield features from a GeoJSON FeatureCollection byte stream.

    Never buffers the entire HTTP body in RAM. If ``max_stream_bytes`` is
    reached mid-stream, yields all features decoded so far and stops cleanly.
    """
    decoder = json.JSONDecoder()
    buf = ""
    total_bytes = 0
    in_features = False
    chunk_iter = iter(chunks)

    def _refill() -> bool:
        nonlocal buf, total_bytes
        if total_bytes >= max_stream_bytes:
            return False
        try:
            raw = next(chunk_iter)
        except StopIteration:
            return False
        if not raw:
            return False
        remaining = max_stream_bytes - total_bytes
        if len(raw) > remaining:
            raw = raw[:remaining]
        total_bytes += len(raw)
        buf += raw.decode("utf-8", errors="replace")
        return True

    # Locate the opening '[' of the "features" array, discarding prefix bytes.
    while not in_features:
        marker = buf.find('"features"')
        if marker != -1:
            bracket = buf.find("[", marker + len('"features"'))
            if bracket != -1:
                buf = buf[bracket + 1 :]
                in_features = True
                break
        if len(buf) > 4096 and marker == -1:
            buf = buf[-256:]
        if not _refill():
            return

    idx = 0
    while True:
        # Advance past whitespace and commas
        while True:
            while idx < len(buf) and buf[idx] in " \t\r\n,":
                idx += 1
            if idx < len(buf):
                break
            buf = ""
            idx = 0
            if not _refill():
                return

        if buf[idx] == "]":
            return

        # Decode next feature object, refilling only as needed
        while True:
            try:
                obj, end = decoder.raw_decode(buf, idx)
                buf = buf[end:]
                idx = 0
                if isinstance(obj, dict):
                    yield obj
                break
            except json.JSONDecodeError:
                if idx > 0:
                    buf = buf[idx:]
                    idx = 0
                if len(buf) > _MAX_SINGLE_FEATURE_BYTES:
                    return
                if not _refill():
                    return


def fetch_active_alerts(
    *,
    bbox: tuple[float, float, float, float] | None = None,
    states: list[str] | None = None,
    event_filter: frozenset[str] | None = RELEVANT_EVENTS,
) -> list[WeatherAlert]:
    params: dict[str, str] = {"status": "actual"}
    if states:
        params["area"] = ",".join(s.upper() for s in states)
    url = NWS_ALERTS_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": NWS_USER_AGENT, "Accept": "application/geo+json"},
    )
    out: list[WeatherAlert] = []
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
            for f in iter_geojson_features(_iter_url_chunks(r)):
                p = f.get("properties") or {}
                event = p.get("event") or ""
                if event_filter is not None and event not in event_filter:
                    continue
                geom = f.get("geometry")
                if not _bbox_intersects(geom, bbox):
                    continue
                out.append(
                    WeatherAlert(
                        alert_id=p.get("id") or f.get("id") or "",
                        event=event,
                        headline=p.get("headline") or "",
                        severity=p.get("severity") or "Unknown",
                        urgency=p.get("urgency") or "Unknown",
                        certainty=p.get("certainty") or "Unknown",
                        sent_at=p.get("sent") or "",
                        expires_at=p.get("expires") or "",
                        areas_affected=p.get("areaDesc") or "",
                        geometry=slim_geometry(geom),
                    )
                )
                if len(out) >= MAX_KEPT_ALERTS:
                    break
    except Exception as exc:
        if not out:
            raise AlertFeedUnavailable(str(exc)) from exc
    out.sort(key=lambda a: -SEVERITY_RANK.get(a.severity, 0))
    return out


__all__ = [
    "AlertFeedUnavailable",
    "MAX_ALERTS_STREAM_BYTES",
    "RELEVANT_EVENTS",
    "SEVERITY_RANK",
    "WeatherAlert",
    "fetch_active_alerts",
    "iter_geojson_features",
    "slim_geometry",
]
