"""ert_fast Location table contract and peril aliases.

Column names follow ``ert_fast`` ``output.py`` (``<OUTPUTTBL>_Location``).
A later RMS API snapshot writes the same columns plus the same manifest, so
ingest does not care whether rows came from SQL Server or the API.
"""

from __future__ import annotations

from typing import Any

# Hazard prefixes written by ert_fast 5d.
ERT_PERILS: tuple[str, ...] = ("EQ", "WS", "CS", "FL", "FR", "TR")

# Platform peril codes that share an ert_fast column prefix.
PLATFORM_TO_ERT: dict[str, str] = {
    "EQ": "EQ",
    "WS": "WS",
    "HU": "WS",
    "CS": "CS",
    "SCS": "CS",
    "FL": "FL",
    "FR": "FR",
    "WF": "FR",
    "TR": "TR",
}

ERT_TO_PLATFORM: dict[str, str] = {
    "EQ": "EQ",
    "WS": "WS",
    "CS": "CS",
    "FL": "FL",
    "FR": "FR",
    "TR": "TR",
}

LOCATION_ID_ALIASES = ("LOCID", "locid", "location_id", "locationId")
LAT_ALIASES = ("LATITUDE", "latitude", "lat")
LON_ALIASES = ("LONGITUDE", "longitude", "lon", "lng")
STATE_ALIASES = ("STATE", "state")
STATECODE_ALIASES = ("STATECODE", "statecode", "state_code", "STATEFIPS")
COUNTY_ALIASES = ("COUNTY", "county")
COUNTYCODE_ALIASES = ("COUNTYCODE", "countycode", "county_code", "COUNTYFIPS", "GEOID", "geoid")
PORTID_ALIASES = ("PORTID", "PORTINFOID", "portid", "portfolio_id", "portfolioId")
PORTNUM_ALIASES = ("PORTNUM", "portnum", "portfolio_num", "portfolioNum")
PORTNAME_ALIASES = ("PORTNAME", "portname", "portfolio_name", "portfolioName")

SOURCE_ERT_FAST = "ert_fast_parquet"
SOURCE_RMS_API = "rms_api"
SOURCE_AIR_CEDE = "air_cede"
ALLOWED_SOURCE_TYPES = frozenset({SOURCE_ERT_FAST, SOURCE_RMS_API, SOURCE_AIR_CEDE})

# Full-dollar RMS amounts. Platform TIV is $M.
DOLLARS_PER_MILLION = 1_000_000.0

SCAN_BATCH_SIZE = 4096
PARQUET_MEMORY_NOTE = "Location Parquet is scanned in bounded batches; the full table is never loaded."


def canonical_peril(code: str | None) -> str:
    """Map a platform or ert peril onto the ert_fast column prefix."""
    raw = (code or "").strip().upper()
    if not raw:
        return ""
    return PLATFORM_TO_ERT.get(raw, raw)


def platform_peril(code: str) -> str:
    """Keep CONTRACTS peril codes distinct. FR and WF are not rewritten."""
    raw = (code or "").strip().upper()
    return raw


def expand_peril_filter(perils: set[str] | None) -> set[str] | None:
    """WF map filters also match stored FR fire TIV, without rewriting either code."""
    if not perils:
        return perils
    out = {p.strip().upper() for p in perils if p and str(p).strip()}
    if "WF" in out:
        out.add("FR")
    if "FR" in out:
        out.add("WF")
    return out


def net_tiv_column(peril_prefix: str) -> str:
    return f"{peril_prefix}_EXPLIM_NET"


def gross_tiv_column(peril_prefix: str) -> str:
    return f"{peril_prefix}_TOTAL_TIV"


def first_present(names: set[str] | list[str], aliases: tuple[str, ...]) -> str | None:
    available = set(names)
    for alias in aliases:
        if alias in available:
            return alias
    lower = {n.lower(): n for n in available}
    for alias in aliases:
        hit = lower.get(alias.lower())
        if hit:
            return hit
    return None


def dollars_to_millions(value: Any) -> float:
    try:
        amount = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return amount / DOLLARS_PER_MILLION
