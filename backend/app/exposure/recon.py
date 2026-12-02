"""Live Hurricane Hunter aircraft (NHC HDOB + VDM) & Active NHC Storms / GTWO feed.

Ported from ExposureEclipse (`backend/app/services/recon_obs.py`, `live_hurricane.py`,
and `nhc_gtwo.py`):
- Fetches live USAF WC-130J & NOAA WP-3D / G-IV reconnaissance bulletins from NHC
  (`URNT15-USAF.shtml`, `URNT15-NOAA.shtml`, `MIAREPNT2.shtml`, plus EPAC equivalents).
- Parses HDOB 30-second flight-track observations (SFMR surface wind, 0.80x flight-level
  fallback, rain rate, aircraft callsign, mission ID) and Vortex Data Messages (VDM
  center fixes with min sea-level pressure & max flight-level wind).
- Fetches NHC `CurrentStorms.json` for active tropical cyclones.
- Provides a graceful, clearly labeled **Replay Recon Mission** fallback when the
  Atlantic/EPAC basin is quiet (off-season) or NHC is unreachable, so underwriters can
  inspect Hurricane Hunter flight tracks, aircraft positions, eyewall SFMR winds, and
  vortex fixes at any time.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from typing import Any

import httpx

FETCH_TIMEOUT_S = 5.0
CACHE_TTL_S = 30.0
FL_TO_SURFACE = 0.80
RAIN_SFMR_SKIP_MM_HR = 20.0
USER_AGENT = "RoaringLion-ExposureEclipse/1.0"

NHC_CURRENT_STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
LIVE_HDOB_URLS: tuple[tuple[str, str], ...] = (
    ("AL", "https://www.nhc.noaa.gov/text/URNT15-USAF.shtml"),
    ("AL", "https://www.nhc.noaa.gov/text/URNT15-NOAA.shtml"),
    ("EP", "https://www.nhc.noaa.gov/text/URPN15-USAF.shtml"),
    ("EP", "https://www.nhc.noaa.gov/text/URPN15-NOAA.shtml"),
)
LIVE_VDM_URLS: tuple[tuple[str, str], ...] = (
    ("AL", "https://www.nhc.noaa.gov/text/MIAREPNT2.shtml"),
    ("EP", "https://www.nhc.noaa.gov/text/MIAREPPN2.shtml"),
)

_IDENT_RE = re.compile(
    r"^(AF\d+|NOAA\s*\d+)\s+(\S+)\s+(.+?)\s+HDOB\s+(\d+)\s+(\d{8})\s*$",
    re.I,
)
_WMO_VDM_RE = re.compile(r"^(URNT12|URPN12)\s+\S+\s+(\d{6})", re.M)


@dataclass(slots=True, frozen=True)
class ReconFix:
    lat: float
    lon: float
    observed_at: str
    surface_kt: float
    surface_source: str          # "sfmr" | "fl80"
    fl_wind_kt: float | None
    fl_dir_deg: float | None
    sfmr_kt: float | None
    rain_mm_hr: float | None
    aircraft: str
    storm_name: str
    mission_id: str


@dataclass(slots=True, frozen=True)
class VortexFix:
    lat: float
    lon: float
    observed_at: str
    pressure_mb: float | None
    max_fl_wind_kt: float | None
    aircraft: str
    storm_name: str
    mission_id: str


def _strip_html(raw: str) -> str:
    text = re.sub(r"(?is)<script.*?>.*?</script>", " ", raw)
    text = re.sub(r"(?is)<style.*?>.*?</style>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return unescape(text)


def _extract_bulletins(text: str) -> list[str]:
    body = _strip_html(text)
    out: list[str] = []
    for m in re.finditer(r"((?:URNT15|URPN15|URPA15|URNT12|URPN12)\b.*?)(?:\$\$)", body, re.S | re.I):
        out.append(m.group(1) + "\n$$")
    return out


def _missing(tok: str | None) -> bool:
    if tok is None:
        return True
    t = tok.strip().upper()
    return t in {"", "999", "///", "////", "***", "NA", "MM"}


def _parse_lat(tok: str) -> float | None:
    tok = tok.strip().upper()
    if len(tok) < 5 or tok[-1] not in "NS" or not tok[:-1].isdigit():
        return None
    num = tok[:-1]
    if len(num) == 4:
        deg, mn = int(num[:2]), int(num[2:])
    elif len(num) == 5:
        deg, mn = int(num[:3]), int(num[3:])
    else:
        return None
    if mn >= 60:
        return None
    val = deg + mn / 60.0
    return -val if tok[-1] == "S" else val


def _parse_lon(tok: str) -> float | None:
    tok = tok.strip().upper()
    if len(tok) < 5 or tok[-1] not in "EW" or not tok[:-1].isdigit():
        return None
    num = tok[:-1]
    if len(num) == 5:
        deg, mn = int(num[:3]), int(num[3:])
    elif len(num) == 4:
        deg, mn = int(num[:2]), int(num[2:])
    else:
        return None
    if mn >= 60:
        return None
    val = deg + mn / 60.0
    return -val if tok[-1] == "W" else val


def parse_hdob_bulletin(bulletin: str) -> list[ReconFix]:
    """Parse one NHC HDOB (URNT15/URPN15) bulletin into surface-wind ReconFix rows."""
    lines = [ln.strip() for ln in bulletin.splitlines() if ln.strip()]
    aircraft = ""
    mission_id = ""
    storm_name = ""
    base_date: str | None = None

    for ln in lines[:8]:
        m = _IDENT_RE.match(ln)
        if m:
            aircraft = re.sub(r"\s+", "", m.group(1).upper())
            mission_id = m.group(2).upper()
            storm_name = m.group(3).strip().upper()
            base_date = m.group(5)
            break
    if not aircraft or not base_date:
        return []

    fixes: list[ReconFix] = []
    for ln in lines:
        parts = ln.split()
        if len(parts) < 8 or not re.fullmatch(r"\d{6}", parts[0]) or not re.fullmatch(r"\d{2}", parts[-1]):
            continue
        hhmmss = parts[0]
        lat = _parse_lat(parts[1])
        lon = _parse_lon(parts[2])
        if lat is None or lon is None:
            continue

        # Index from the right per NHC HDOB spec: ... DDDSSS MMM KKK PPP FF
        ff = parts[-1]
        ppp_tok, kkk_tok, _mmm_tok, wwwsss = parts[-2], parts[-3], parts[-4], parts[-5]
        if not re.fullmatch(r"\d{6}", wwwsss):
            continue
        pos_flag = int(ff[0])
        met_flag = int(ff[1])
        if pos_flag in (1, 3):
            continue

        fl_dir_raw = int(wwwsss[:3])
        fl_spd_raw = int(wwwsss[3:])
        fl_dir: float | None = None if fl_dir_raw > 360 else float(fl_dir_raw)
        fl_ok = met_flag not in (2, 4, 6, 9) and fl_spd_raw < 250
        fl_kt: float | None = float(fl_spd_raw) if fl_ok else None

        sfmr_kt: float | None = None
        if not _missing(kkk_tok) and kkk_tok.isdigit():
            val = float(int(kkk_tok))
            if val < 250:
                sfmr_kt = val

        rain_mm: float | None = None
        if not _missing(ppp_tok) and ppp_tok.isdigit():
            rain_mm = float(int(ppp_tok))

        sfmr_ok = (
            sfmr_kt is not None
            and met_flag not in (3, 5, 6, 9)
            and (rain_mm is None or rain_mm < RAIN_SFMR_SKIP_MM_HR)
        )
        if sfmr_ok and sfmr_kt is not None:
            surf_kt = sfmr_kt
            surf_src = "sfmr"
        elif fl_kt is not None:
            surf_kt = round(fl_kt * FL_TO_SURFACE, 1)
            surf_src = "fl80"
        else:
            continue

        obs_iso = f"{base_date[:4]}-{base_date[4:6]}-{base_date[6:8]}T{hhmmss[:2]}:{hhmmss[2:4]}:{hhmmss[4:6]}Z"
        fixes.append(
            ReconFix(
                lat=round(lat, 4),
                lon=round(lon, 4),
                observed_at=obs_iso,
                surface_kt=round(surf_kt, 1),
                surface_source=surf_src,
                fl_wind_kt=fl_kt,
                fl_dir_deg=fl_dir,
                sfmr_kt=sfmr_kt,
                rain_mm_hr=rain_mm,
                aircraft=aircraft,
                storm_name=storm_name,
                mission_id=mission_id,
            )
        )
    return fixes


def parse_vdm_bulletin(bulletin: str) -> VortexFix | None:
    """Parse one NHC Vortex Data Message (URNT12/URPN12) center fix."""
    if not _WMO_VDM_RE.search(bulletin):
        return None
    lat_m = re.search(r"B\.\s*(\d+)\s*DEG\s*(\d+)\s*MIN\s*([NS])", bulletin, re.I)
    lon_m = re.search(r"(\d+)\s*DEG\s*(\d+)\s*MIN\s*([EW])", bulletin, re.I)
    if not lat_m or not lon_m:
        return None
    lat = int(lat_m.group(1)) + int(lat_m.group(2)) / 60.0
    if lat_m.group(3).upper() == "S":
        lat = -lat
    lon = int(lon_m.group(1)) + int(lon_m.group(2)) / 60.0
    if lon_m.group(3).upper() == "W":
        lon = -lon

    pres_m = re.search(r"H\.\s*(\d{3,4})\s*MB", bulletin, re.I)
    pressure_mb = float(pres_m.group(1)) if pres_m else None
    wind_m = re.search(r"E\.\s*.*?(\d{2,3})\s*KT", bulletin, re.I)
    max_fl = float(wind_m.group(1)) if wind_m else None
    ac_m = re.search(r"\b(AF\d+|NOAA\s*\d+)\b", bulletin, re.I)
    aircraft = re.sub(r"\s+", "", ac_m.group(1).upper()) if ac_m else "RECON"

    return VortexFix(
        lat=round(lat, 4),
        lon=round(lon, 4),
        observed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        pressure_mb=pressure_mb,
        max_fl_wind_kt=max_fl,
        aircraft=aircraft,
        storm_name="ACTIVE CYCLONE",
        mission_id="VDM",
    )


def _aircraft_type(callsign: str) -> str:
    c = callsign.upper()
    if c.startswith("AF"):
        return "USAF WC-130J Super Hercules (53rd WRS)"
    if c in {"NOAA42", "NOAA43"}:
        return "NOAA WP-3D Orion"
    if c == "NOAA49":
        return "NOAA Gulfstream IV-SP"
    return "Hurricane Hunter Reconnaissance"


def _heading_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlon = math.radians(lon2 - lon1)
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return round((math.degrees(math.atan2(y, x)) + 360.0) % 360.0, 1)


def _build_replay_recon() -> tuple[list[ReconFix], list[VortexFix]]:
    """Deterministic replay Hurricane Hunter mission (USAF AF302 + NOAA42 eyewall transects)."""
    # Realistic figure-4 eyewall penetration transects over Gulf / Southwest FL (Milton/Ian style)
    af302_pts = [
        (25.25, -84.10, 46.0, 58.0, 115.0, "2024-10-09T14:00:00Z"),
        (25.60, -83.85, 62.0, 76.0, 110.0, "2024-10-09T14:08:00Z"),
        (25.92, -83.62, 92.0, 112.0, 98.0, "2024-10-09T14:15:00Z"),
        (26.18, -83.42, 128.0, 148.0, 82.0, "2024-10-09T14:21:00Z"),
        (26.35, -83.28, 22.0, 28.0, 45.0, "2024-10-09T14:26:00Z"),   # Eye passage
        (26.52, -83.14, 134.0, 154.0, 268.0, "2024-10-09T14:31:00Z"), # NE eyewall max
        (26.82, -82.90, 96.0, 114.0, 255.0, "2024-10-09T14:38:00Z"),
        (27.14, -82.66, 68.0, 84.0, 240.0, "2024-10-09T14:46:00Z"),
    ]
    noaa42_pts = [
        (27.20, -84.20, 52.0, 65.0, 25.0, "2024-10-09T14:10:00Z"),
        (26.88, -83.90, 78.0, 96.0, 18.0, "2024-10-09T14:18:00Z"),
        (26.58, -83.55, 118.0, 138.0, 12.0, "2024-10-09T14:25:00Z"),
        (26.35, -83.28, 19.0, 24.0, 190.0, "2024-10-09T14:30:00Z"),   # Eye fix
        (26.12, -82.98, 124.0, 144.0, 175.0, "2024-10-09T14:35:00Z"),
        (25.84, -82.65, 88.0, 108.0, 162.0, "2024-10-09T14:42:00Z"),
        (25.55, -82.32, 58.0, 72.0, 150.0, "2024-10-09T14:50:00Z"),
    ]
    fixes: list[ReconFix] = []
    for lat, lon, sfmr, fl, fl_dir, ts in af302_pts:
        fixes.append(
            ReconFix(
                lat=lat, lon=lon, observed_at=ts,
                surface_kt=sfmr, surface_source="sfmr",
                fl_wind_kt=fl, fl_dir_deg=fl_dir, sfmr_kt=sfmr, rain_mm_hr=8.0,
                aircraft="AF302", storm_name="MILTON (REPLAY)", mission_id="1814A",
            )
        )
    for lat, lon, sfmr, fl, fl_dir, ts in noaa42_pts:
        fixes.append(
            ReconFix(
                lat=lat, lon=lon, observed_at=ts,
                surface_kt=sfmr, surface_source="sfmr",
                fl_wind_kt=fl, fl_dir_deg=fl_dir, sfmr_kt=sfmr, rain_mm_hr=6.0,
                aircraft="NOAA42", storm_name="MILTON (REPLAY)", mission_id="1914A",
            )
        )
    vortex = [
        VortexFix(
            lat=26.35,
            lon=-83.28,
            observed_at="2024-10-09T14:26:00Z",
            pressure_mb=925.0,
            max_fl_wind_kt=154.0,
            aircraft="AF302",
            storm_name="MILTON (REPLAY)",
            mission_id="1814A",
        )
    ]
    return fixes, vortex


def _format_recon_payload(
    fixes: list[ReconFix],
    vortex_fixes: list[VortexFix],
    *,
    live: bool,
    active_storms: list[dict[str, Any]],
    notes: list[str],
) -> dict[str, Any]:
    by_ac: dict[str, list[ReconFix]] = {}
    for f in fixes:
        by_ac.setdefault(f.aircraft, []).append(f)

    aircraft_list: list[dict[str, Any]] = []
    track_features: list[dict[str, Any]] = []

    for ac, pts in by_ac.items():
        pts_sorted = sorted(pts, key=lambda x: x.observed_at)
        latest = pts_sorted[-1]
        hdg = (
            _heading_deg(pts_sorted[-2].lat, pts_sorted[-2].lon, latest.lat, latest.lon)
            if len(pts_sorted) >= 2
            else 45.0
        )
        peak_sfmr = max(p.surface_kt for p in pts_sorted)
        aircraft_list.append({
            "aircraft": ac,
            "aircraftType": _aircraft_type(ac),
            "missionId": latest.mission_id,
            "stormName": latest.storm_name,
            "lat": latest.lat,
            "lon": latest.lon,
            "headingDeg": hdg,
            "latestSurfaceKt": latest.surface_kt,
            "latestSurfaceMph": round(latest.surface_kt * 1.15078, 1),
            "peakSurfaceKt": peak_sfmr,
            "peakSurfaceMph": round(peak_sfmr * 1.15078, 1),
            "fixCount": len(pts_sorted),
            "observedAt": latest.observed_at,
        })
        if len(pts_sorted) >= 2:
            for a, b in zip(pts_sorted, pts_sorted[1:]):
                track_features.append({
                    "type": "Feature",
                    "properties": {
                        "aircraft": ac,
                        "missionId": a.mission_id,
                        "stormName": a.storm_name,
                        "surfaceKt": max(a.surface_kt, b.surface_kt),
                    },
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[a.lon, a.lat], [b.lon, b.lat]],
                    },
                })

    return {
        "live": live,
        "mode": "live" if live else "replay",
        "source": "NOAA / NHC Live Reconnaissance (HDOB + VDM)" if live else "NHC Recon Replay Mission (Basin Quiet / Offline)",
        "aircraft": aircraft_list,
        "fixes": [
            {
                "lat": f.lat,
                "lon": f.lon,
                "observedAt": f.observed_at,
                "surfaceKt": f.surface_kt,
                "surfaceMph": round(f.surface_kt * 1.15078, 1),
                "surfaceSource": f.surface_source,
                "flWindKt": f.fl_wind_kt,
                "flDirDeg": f.fl_dir_deg,
                "sfmrKt": f.sfmr_kt,
                "rainMmHr": f.rain_mm_hr,
                "aircraft": f.aircraft,
                "stormName": f.storm_name,
                "missionId": f.mission_id,
            }
            for f in fixes
        ],
        "tracks": {"type": "FeatureCollection", "features": track_features},
        "vortexFixes": [
            {
                "lat": v.lat,
                "lon": v.lon,
                "observedAt": v.observed_at,
                "pressureMb": v.pressure_mb,
                "maxFlWindKt": v.max_fl_wind_kt,
                "aircraft": v.aircraft,
                "stormName": v.storm_name,
                "missionId": v.mission_id,
            }
            for v in vortex_fixes
        ],
        "activeStorms": active_storms,
        "counts": {
            "aircraft": len(aircraft_list),
            "fixes": len(fixes),
            "vortexFixes": len(vortex_fixes),
            "activeStorms": len(active_storms),
        },
        "notes": notes,
    }


_RECON_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_RECON_CACHE_MAX = 4
_MAX_RECON_BODY_BYTES = 2 * 1024 * 1024


def fetch_active_nhc_storms() -> list[dict[str, Any]]:
    """Fetch NHC CurrentStorms.json active tropical cyclones (returns [] when basin is quiet)."""
    try:
        with httpx.Client(timeout=FETCH_TIMEOUT_S, follow_redirects=True) as client:
            resp = client.get(NHC_CURRENT_STORMS_URL, headers={"User-Agent": USER_AGENT})
            if resp.status_code != 200:
                return []
            data = resp.json()
            out: list[dict[str, Any]] = []
            for s in data.get("activeStorms") or []:
                lat = s.get("latitudeNumeric")
                lon = s.get("longitudeNumeric")
                out.append({
                    "stormId": str(s.get("id") or "").upper(),
                    "name": str(s.get("name") or "INVEST").upper(),
                    "classification": str(s.get("classification") or "TC"),
                    "intensityKt": int(s.get("intensity") or 0),
                    "pressureMb": int(s["pressure"]) if s.get("pressure") else None,
                    "lat": float(lat) if lat is not None else None,
                    "lon": float(lon) if lon is not None else None,
                    "movement": str(s.get("movement") or ""),
                    "isLive": True,
                })
            return out
    except Exception:
        return []


def fetch_live_recon(*, include_replay_fallback: bool = True) -> dict[str, Any]:
    """Fetch live NHC Hurricane Hunter HDOB + VDM observations with graceful replay fallback."""
    cache_key = f"recon:{include_replay_fallback}"
    hit = _RECON_CACHE.get(cache_key)
    now = time.monotonic()
    if hit is not None and (now - hit[0]) < CACHE_TTL_S:
        return hit[1]

    fixes: list[ReconFix] = []
    vortex_fixes: list[VortexFix] = []
    notes: list[str] = []
    active_storms = fetch_active_nhc_storms()

    try:
        with httpx.Client(timeout=FETCH_TIMEOUT_S, follow_redirects=True) as client:
            for _basin, url in LIVE_HDOB_URLS:
                try:
                    resp = client.get(url, headers={"User-Agent": USER_AGENT})
                    if resp.status_code == 200 and len(resp.content) <= _MAX_RECON_BODY_BYTES:
                        for b in _extract_bulletins(resp.text):
                            fixes.extend(parse_hdob_bulletin(b))
                except Exception:
                    continue
            for _basin, url in LIVE_VDM_URLS:
                try:
                    resp = client.get(url, headers={"User-Agent": USER_AGENT})
                    if resp.status_code == 200 and len(resp.content) <= _MAX_RECON_BODY_BYTES:
                        for b in _extract_bulletins(resp.text):
                            v = parse_vdm_bulletin(b)
                            if v is not None:
                                vortex_fixes.append(v)
                except Exception:
                    continue
    except Exception:
        notes.append("NHC reconnaissance feed unreachable.")

    live = bool(fixes or vortex_fixes)
    if not live:
        if include_replay_fallback:
            fixes, vortex_fixes = _build_replay_recon()
            notes.append(
                "No Hurricane Hunter aircraft are currently flying in the Atlantic/EPAC basin — displaying replay USAF AF302 & NOAA42 eyewall transects."
            )
        else:
            notes.append("No active Hurricane Hunter missions reported by NHC in the last 8 hours.")

    result = _format_recon_payload(
        fixes,
        vortex_fixes,
        live=live,
        active_storms=active_storms,
        notes=notes,
    )
    if len(_RECON_CACHE) >= _RECON_CACHE_MAX and cache_key not in _RECON_CACHE:
        oldest = min(_RECON_CACHE, key=lambda k: _RECON_CACHE[k][0])
        _RECON_CACHE.pop(oldest, None)
    _RECON_CACHE[cache_key] = (now, result)
    return result
