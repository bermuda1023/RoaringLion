"""NWS active weather alerts filtered to hurricane/flood/severe events.

Ported from ExposureEclipse (`backend/app/services/weather_alerts.py`).
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass

from app.exposure.ttl_cache import read_bounded

NWS_USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"
FETCH_TIMEOUT_S = 15
MAX_ALERTS_BYTES = 4 * 1024 * 1024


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
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
            data = json.loads(read_bounded(r, MAX_ALERTS_BYTES).decode("utf-8"))
    except Exception as exc:
        raise AlertFeedUnavailable(str(exc)) from exc

    out: list[WeatherAlert] = []
    for f in data.get("features", []) or []:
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
                geometry=geom,
            )
        )
    out.sort(key=lambda a: -SEVERITY_RANK.get(a.severity, 0))
    return out


__all__ = [
    "AlertFeedUnavailable",
    "RELEVANT_EVENTS",
    "SEVERITY_RANK",
    "WeatherAlert",
    "fetch_active_alerts",
]
