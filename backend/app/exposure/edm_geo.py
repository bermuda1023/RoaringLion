"""Normalize RMS state/county codes onto platform geography ids."""

from __future__ import annotations

from functools import lru_cache

from app.exposure.hurricane_impact import county_geo

USPS_TO_NAME = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "PR": "Puerto Rico",
}
NAME_TO_USPS = {name.upper(): usps for usps, name in USPS_TO_NAME.items()}


@lru_cache(maxsize=1)
def _state_fips_to_usps() -> dict[str, str]:
    out: dict[str, str] = {}
    for geoid, meta in county_geo().items():
        if len(geoid) >= 2:
            out[geoid[:2]] = meta.state_usps
    return out


@lru_cache(maxsize=1)
def _usps_to_state_fips() -> dict[str, str]:
    return {usps: fips for fips, usps in _state_fips_to_usps().items()}


def normalize_usps(state: str | None, statecode: str | None) -> str:
    for raw in (statecode, state):
        token = str(raw or "").strip().upper()
        if not token:
            continue
        if token in USPS_TO_NAME:
            return token
        if token.isdigit():
            fips = token.zfill(2)
            hit = _state_fips_to_usps().get(fips)
            if hit:
                return hit
        named = NAME_TO_USPS.get(token)
        if named:
            return named
    return ""


def normalize_geoid(
    *,
    state: str | None,
    statecode: str | None,
    county: str | None,
    countycode: str | None,
) -> tuple[str, str, str]:
    """Return (geoid, usps, county_name). Empty geoid when the county cannot be resolved."""
    usps = normalize_usps(state, statecode)
    county_name = str(county or "").strip()
    code = str(countycode or "").strip()
    if code.endswith(".0"):
        code = code[:-2]
    digits = "".join(ch for ch in code if ch.isdigit())
    geo = county_geo()
    if len(digits) >= 5:
        geoid = digits[-5:]
        meta = geo.get(geoid)
        if meta:
            return geoid, meta.state_usps, county_name or meta.name
        if usps:
            return geoid, usps, county_name
    if usps and digits:
        fips = _usps_to_state_fips().get(usps, "")
        if fips:
            geoid = fips + digits.zfill(3)[-3:]
            meta = geo.get(geoid)
            if meta:
                return geoid, usps, county_name or meta.name
            return geoid, usps, county_name
    if usps and county_name:
        needle = county_name.lower().replace(" county", "").replace(" parish", "").strip()
        for geoid, meta in geo.items():
            if meta.state_usps != usps:
                continue
            label = meta.name.lower().replace(" county", "").replace(" parish", "").strip()
            if label == needle:
                return geoid, usps, meta.name
    return "", usps, county_name


def geography_id_for(usps: str, geoid: str) -> str:
    if usps and geoid:
        return f"US-{usps}-{geoid}"
    if usps:
        return f"US-{usps}"
    return geoid


def county_centroid(geoid: str) -> tuple[float, float]:
    meta = county_geo().get(geoid)
    if meta is None:
        return 0.0, 0.0
    return float(meta.lat), float(meta.lon)
