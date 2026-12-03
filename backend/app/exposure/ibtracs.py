"""IBTrACS-quality track fields (RMW, R34/R50/R64) alongside HURDAT2.

Provides recon-measured radius of maximum winds (USA_RMW) and quadrant wind
radii (USA_R34/R50/R64) without pinning the full 70 MB IBTrACS CSV in RAM
(2 GB RAM Render host, 1400 MB process cap). Falls back cleanly to None when NCEI is unreachable
or when a storm/fix has no recorded RMW.
"""

from __future__ import annotations

import csv
import urllib.request
from dataclasses import dataclass

from app.exposure.ttl_cache import TtlCache, iter_bounded_lines

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
IBTRACS_LAST3YRS_URL = (
    "https://www.ncei.noaa.gov/data/"
    "international-best-track-archive-for-climate-stewardship-ibtracs/"
    "v04r01/access/csv/ibtracs.last3years.list.v04r01.csv"
)
FETCH_TIMEOUT_S = 15
MAX_IBTRACS_BYTES = 64 * 1024 * 1024

# Curated recon-measured RMW (nm) for major retired US landfalling hurricanes
# so historical replay/impact gets IBTrACS-quality RMW with zero memory overhead.
CURATED_RECON_RMW_NM: dict[str, dict[str, float]] = {
    "AL142024": {"202410071800": 9.0, "202410081800": 10.0, "202410100030": 15.0},   # Milton
    "AL092024": {"202409261800": 25.0, "202409270310": 28.0},                         # Helene
    "AL092022": {"202209281200": 18.0, "202209281905": 20.0},                         # Ian
    "AL092021": {"202108290600": 12.0, "202108291655": 15.0},                         # Ida
    "AL132020": {"202008261800": 15.0, "202008270600": 18.0},                         # Laura
    "AL142018": {"201810100600": 12.0, "201810101730": 13.0},                         # Michael
    "AL112017": {"201709101300": 16.0, "201709101930": 20.0},                         # Irma
    "AL092017": {"201708260300": 14.0},                                               # Harvey
    "AL122005": {"200508281800": 17.0, "200508291110": 25.0},                         # Katrina
    "AL041992": {"199208240905": 11.0},                                               # Andrew
}


@dataclass(slots=True, frozen=True)
class IbtracsFixFields:
    rmw_nm: float | None = None
    r34_quads: tuple[int, int, int, int] | None = None
    r50_quads: tuple[int, int, int, int] | None = None
    r64_quads: tuple[int, int, int, int] | None = None


# Compact cache: only recent-3-year NA storms (small, ~1 MB in RAM)
_RECENT_CACHE: TtlCache[str, dict[tuple[str, str], IbtracsFixFields]] = TtlCache(
    ttl_s=6 * 3600.0, maxsize=1,
)


def _normalize_dt(dt_raw: str) -> str | None:
    digits = "".join(ch for ch in (dt_raw or "") if ch.isdigit())
    if len(digits) >= 12:
        return digits[:12]
    if len(digits) == 10:
        return digits + "00"
    return None


def _parse_quads(row: list[str], idxs: list[int]) -> tuple[int, int, int, int] | None:
    vals: list[int] = []
    for ci in idxs:
        raw = row[ci].strip() if ci < len(row) else ""
        try:
            vals.append(max(0, int(round(float(raw)))) if raw else 0)
        except ValueError:
            vals.append(0)
    if len(vals) != 4 or not any(v > 0 for v in vals):
        return None
    return (vals[0], vals[1], vals[2], vals[3])


def _load_recent_index() -> dict[tuple[str, str], IbtracsFixFields]:
    hit = _RECENT_CACHE.get("recent")
    if hit is not None:
        return hit
    req = urllib.request.Request(IBTRACS_LAST3YRS_URL, headers={"User-Agent": USER_AGENT})
    idx: dict[tuple[str, str], IbtracsFixFields] = {}
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
            reader = csv.reader(iter_bounded_lines(resp, MAX_IBTRACS_BYTES))
            header = next(reader, None)
            if not header:
                return {}
            _units = next(reader, None)
            try:
                i_atcf = header.index("USA_ATCF_ID")
                i_time = header.index("ISO_TIME")
                i_rmw = header.index("USA_RMW")
                i_r64 = [header.index(f"USA_R64_{q}") for q in ("NE", "SE", "SW", "NW")]
                i_r50 = [header.index(f"USA_R50_{q}") for q in ("NE", "SE", "SW", "NW")]
                i_r34 = [header.index(f"USA_R34_{q}") for q in ("NE", "SE", "SW", "NW")]
            except ValueError:
                return {}

            max_col = max(i_atcf, i_time, i_rmw, *i_r64, *i_r50, *i_r34)
            for row in reader:
                if len(row) <= max_col:
                    continue
                atcf = row[i_atcf].strip().upper()
                if not atcf.startswith(("AL", "EP")):
                    continue
                dt_key = _normalize_dt(row[i_time])
                if not dt_key:
                    continue
                rmw_raw = row[i_rmw].strip()
                rmw: float | None = None
                if rmw_raw:
                    try:
                        v = float(rmw_raw)
                        if v > 0:
                            rmw = round(v, 1)
                    except ValueError:
                        pass
                r34 = _parse_quads(row, i_r34)
                r50 = _parse_quads(row, i_r50)
                r64 = _parse_quads(row, i_r64)
                if rmw is not None or r34 or r50 or r64:
                    idx[(atcf, dt_key)] = IbtracsFixFields(
                        rmw_nm=rmw, r34_quads=r34, r50_quads=r50, r64_quads=r64,
                    )
    except Exception:
        return {}
    if idx:
        _RECENT_CACHE.set("recent", idx)
    return idx


def lookup_ibtracs_fields(
    storm_id: str | None,
    datetime_utc: str | None,
    *,
    allow_network: bool = False,
) -> IbtracsFixFields | None:
    """Return IBTrACS-quality RMW / R34 / R50 / R64 for (storm_id, datetime_utc).

    Checks curated historical recon RMW first (zero network/RAM cost), then
    optionally checks the compact recent-3-year IBTrACS NA/EP index.
    """
    if not storm_id or not datetime_utc:
        return None
    sid = storm_id.upper()
    dt_key = _normalize_dt(datetime_utc)
    if not dt_key:
        return None
    curated = CURATED_RECON_RMW_NM.get(sid, {}).get(dt_key)
    if curated is not None:
        return IbtracsFixFields(rmw_nm=curated)
    if not allow_network:
        return None
    return _load_recent_index().get((sid, dt_key))


__all__ = [
    "CURATED_RECON_RMW_NM",
    "IbtracsFixFields",
    "lookup_ibtracs_fields",
]
