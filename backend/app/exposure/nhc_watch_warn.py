"""NHC tropical-cyclone watches / warnings split and colour classification.

Ported from ExposureEclipse (`backend/app/services/nhc_watch_warn.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.exposure.weather_alerts import WeatherAlert

NHC_WW_EVENTS: frozenset[str] = frozenset(
    {
        "Hurricane Warning",
        "Hurricane Watch",
        "Tropical Storm Warning",
        "Tropical Storm Watch",
        "Storm Surge Warning",
        "Storm Surge Watch",
        "Extreme Wind Warning",
        "Tropical Cyclone Statement",
    }
)

NHC_WW_COLORS: dict[str, str] = {
    "Hurricane Warning": "#ec4899",
    "Hurricane Watch": "#dc2626",
    "Tropical Storm Warning": "#2563eb",
    "Tropical Storm Watch": "#06b6d4",
    "Storm Surge Warning": "#7c3aed",
    "Storm Surge Watch": "#c084fc",
    "Extreme Wind Warning": "#7f1d1d",
    "Tropical Cyclone Statement": "#94a3b8",
}

NHC_WW_FAMILY: dict[str, str] = {
    "Hurricane Warning": "hurricane",
    "Hurricane Watch": "hurricane",
    "Tropical Storm Warning": "tropical_storm",
    "Tropical Storm Watch": "tropical_storm",
    "Storm Surge Warning": "storm_surge",
    "Storm Surge Watch": "storm_surge",
    "Extreme Wind Warning": "extreme_wind",
    "Tropical Cyclone Statement": "statement",
}

NHC_WW_RANK: dict[str, int] = {
    "Extreme Wind Warning": 6,
    "Hurricane Warning": 5,
    "Storm Surge Warning": 4,
    "Hurricane Watch": 3,
    "Tropical Storm Warning": 2,
    "Storm Surge Watch": 2,
    "Tropical Storm Watch": 1,
    "Tropical Cyclone Statement": 0,
}


@dataclass(slots=True, frozen=True)
class NHCWatchWarn:
    alert_id: str
    event: str
    family: str
    color: str
    rank: int
    headline: str
    severity: str
    urgency: str
    certainty: str
    sent_at: str
    expires_at: str
    areas_affected: str
    geometry: dict | None


def split_watches_warnings(
    alerts: list[WeatherAlert],
) -> tuple[list[NHCWatchWarn], list[WeatherAlert]]:
    ww: list[NHCWatchWarn] = []
    residual: list[WeatherAlert] = []
    for a in alerts:
        if a.event not in NHC_WW_EVENTS:
            residual.append(a)
            continue
        ww.append(
            NHCWatchWarn(
                alert_id=a.alert_id,
                event=a.event,
                family=NHC_WW_FAMILY.get(a.event, "other"),
                color=NHC_WW_COLORS.get(a.event, "#94a3b8"),
                rank=NHC_WW_RANK.get(a.event, 0),
                headline=a.headline,
                severity=a.severity,
                urgency=a.urgency,
                certainty=a.certainty,
                sent_at=a.sent_at,
                expires_at=a.expires_at,
                areas_affected=a.areas_affected,
                geometry=a.geometry,
            )
        )
    ww.sort(key=lambda w: (-w.rank, w.event))
    return ww, residual


__all__ = [
    "NHCWatchWarn",
    "NHC_WW_COLORS",
    "NHC_WW_EVENTS",
    "NHC_WW_FAMILY",
    "NHC_WW_RANK",
    "split_watches_warnings",
]
