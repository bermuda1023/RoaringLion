"""Unified Exposure Eclipse client & geography catalog.

The startup demo book keeps deterministic geography profiles for its own programme
ids. Any other programme returns an empty profile unless an exposure database was
actually stored for it. County rows are never invented for that programme, and the
full location table is never loaded.

Honors Exposure Eclipse's core rules:
- ``MAX_ACROSS_PERILS_AT_VIEW_GRAIN``: when a client carries multiple perils in the
  same geography, Total TIV takes the max across perils at the geography grain rather
  than double-counting.
- Explicit ISO 4217 currency on every monetary figure (units: $M to align with
  RoaringLion, with full-dollar equivalents exposed where helpful).
- Stable mapping keys: ``programme_id``, normalized ``cedent_name``, and canonical
  ``exposure_eclipse_programme_id`` (``ee-<programme_id>``).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from pydantic import Field

from app.models.common import CamelModel
from app.models.enums import is_outwards_hedge
from app.models.phase1 import ContractFull


@dataclass(frozen=True)
class GeoAnchor:
    geography_id: str
    name: str
    country: str
    region: str
    lat: float
    lon: float
    weight: float
    coastal_band: str


# Realistic geography anchors per RoaringLion region-peril key
REGION_PERIL_GEOS: dict[str, tuple[GeoAnchor, ...]] = {
    "US-FL-WS": (
        GeoAnchor("US-FL-12086", "Miami-Dade, FL", "US", "US-FL", 25.76, -80.19, 0.34, "a=> At the Coast"),
        GeoAnchor("US-FL-12011", "Broward, FL", "US", "US-FL", 26.15, -80.25, 0.22, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("US-FL-12099", "Palm Beach, FL", "US", "US-FL", 26.65, -80.12, 0.16, "c=> 0.5 - 1 Miles from Coast"),
        GeoAnchor("US-FL-12057", "Hillsborough, FL", "US", "US-FL", 27.95, -82.46, 0.15, "d=> 1.0 - 2 Miles from Coast"),
        GeoAnchor("US-FL-12095", "Orange, FL", "US", "US-FL", 28.54, -81.38, 0.13, "g=> +10 Miles from Coast"),
    ),
    "US-TX-WS": (
        GeoAnchor("US-TX-48201", "Harris, TX", "US", "US-TX", 29.76, -95.37, 0.44, "e=> 2.0 - 5 Miles from Coast"),
        GeoAnchor("US-TX-48167", "Galveston, TX", "US", "US-TX", 29.30, -94.80, 0.20, "a=> At the Coast"),
        GeoAnchor("US-LA-22071", "Orleans, LA", "US", "US-LA", 29.95, -90.07, 0.20, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("US-TX-48355", "Nueces, TX", "US", "US-TX", 27.80, -97.40, 0.16, "c=> 0.5 - 1 Miles from Coast"),
    ),
    "US-SE-WS": (
        GeoAnchor("US-NC-37119", "Mecklenburg, NC", "US", "US-NC", 35.23, -80.84, 0.28, "g=> +10 Miles from Coast"),
        GeoAnchor("US-SC-45019", "Charleston, SC", "US", "US-SC", 32.78, -79.93, 0.27, "a=> At the Coast"),
        GeoAnchor("US-GA-13051", "Chatham, GA", "US", "US-GA", 32.08, -81.09, 0.23, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("US-AL-01097", "Mobile, AL", "US", "US-AL", 30.69, -88.04, 0.22, "c=> 0.5 - 1 Miles from Coast"),
    ),
    "US-NE-WS": (
        GeoAnchor("US-NY-36061", "New York, NY", "US", "US-NY", 40.71, -74.01, 0.36, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("US-MA-25025", "Suffolk, MA", "US", "US-MA", 42.36, -71.06, 0.24, "a=> At the Coast"),
        GeoAnchor("US-NJ-34025", "Monmouth, NJ", "US", "US-NJ", 40.29, -74.12, 0.22, "c=> 0.5 - 1 Miles from Coast"),
        GeoAnchor("US-CT-09001", "Fairfield, CT", "US", "US-CT", 41.23, -73.37, 0.18, "d=> 1.0 - 2 Miles from Coast"),
    ),
    "US-CA-EQ": (
        GeoAnchor("US-CA-06037", "Los Angeles, CA", "US", "US-CA", 34.05, -118.24, 0.42, "e=> 2.0 - 5 Miles from Coast"),
        GeoAnchor("US-CA-06075", "San Francisco, CA", "US", "US-CA", 37.77, -122.42, 0.26, "a=> At the Coast"),
        GeoAnchor("US-CA-06059", "Orange, CA", "US", "US-CA", 33.72, -117.83, 0.18, "d=> 1.0 - 2 Miles from Coast"),
        GeoAnchor("US-CA-06073", "San Diego, CA", "US", "US-CA", 32.72, -117.16, 0.14, "c=> 0.5 - 1 Miles from Coast"),
    ),
    "US-PNW-EQ": (
        GeoAnchor("US-WA-53033", "King, WA", "US", "US-WA", 47.61, -122.33, 0.48, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("US-OR-41051", "Multnomah, OR", "US", "US-OR", 45.52, -122.68, 0.30, "g=> +10 Miles from Coast"),
        GeoAnchor("US-WA-53053", "Pierce, WA", "US", "US-WA", 47.25, -122.44, 0.22, "c=> 0.5 - 1 Miles from Coast"),
    ),
    "US-MW-CS": (
        GeoAnchor("US-TX-48113", "Dallas, TX", "US", "US-TX", 32.78, -96.80, 0.28, "g=> +10 Miles from Coast"),
        GeoAnchor("US-OK-40109", "Oklahoma, OK", "US", "US-OK", 35.47, -97.52, 0.22, "g=> +10 Miles from Coast"),
        GeoAnchor("US-CO-08031", "Denver, CO", "US", "US-CO", 39.74, -104.99, 0.20, "g=> +10 Miles from Coast"),
        GeoAnchor("US-MO-29189", "St. Louis, MO", "US", "US-MO", 38.63, -90.20, 0.16, "g=> +10 Miles from Coast"),
        GeoAnchor("US-IL-17031", "Cook, IL", "US", "US-IL", 41.88, -87.63, 0.14, "g=> +10 Miles from Coast"),
    ),
    "US-CA-WF": (
        GeoAnchor("US-CA-06037", "Los Angeles, CA", "US", "US-CA", 34.05, -118.24, 0.32, "e=> 2.0 - 5 Miles from Coast"),
        GeoAnchor("US-CA-06097", "Sonoma, CA", "US", "US-CA", 38.51, -122.92, 0.26, "f=> 5.0 - 10 Miles from Coast"),
        GeoAnchor("US-CA-06007", "Butte, CA", "US", "US-CA", 39.67, -121.60, 0.22, "g=> +10 Miles from Coast"),
        GeoAnchor("US-CA-06065", "Riverside, CA", "US", "US-CA", 33.74, -115.99, 0.20, "g=> +10 Miles from Coast"),
    ),
    "EU-DE-WS": (
        GeoAnchor("EU-DE-HH", "Hamburg / North DE", "DE", "EU-DE", 53.55, 9.99, 0.34, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("EU-DE-NW", "North Rhine-Westphalia", "DE", "EU-DE", 51.43, 7.66, 0.28, "g=> +10 Miles from Coast"),
        GeoAnchor("EU-NL-NH", "North Holland, NL", "NL", "EU-NL", 52.37, 4.90, 0.20, "a=> At the Coast"),
        GeoAnchor("EU-UK-LN", "Greater London, UK", "GB", "EU-GB", 51.51, -0.13, 0.18, "f=> 5.0 - 10 Miles from Coast"),
    ),
    "JP-TY-WS": (
        GeoAnchor("JP-13", "Tokyo / Kanto", "JP", "JP-KANTO", 35.68, 139.69, 0.38, "a=> At the Coast"),
        GeoAnchor("JP-27", "Osaka / Kansai", "JP", "JP-KANSAI", 34.69, 135.50, 0.34, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("JP-40", "Fukuoka / Kyushu", "JP", "JP-KYUSHU", 33.59, 130.40, 0.28, "a=> At the Coast"),
    ),
    "JP-KANTO-EQ": (
        GeoAnchor("JP-13", "Tokyo / Kanto", "JP", "JP-KANTO", 35.68, 139.69, 0.52, "a=> At the Coast"),
        GeoAnchor("JP-14", "Kanagawa / Yokohama", "JP", "JP-KANTO", 35.44, 139.64, 0.28, "a=> At the Coast"),
        GeoAnchor("JP-23", "Aichi / Tokai", "JP", "JP-TOKAI", 35.18, 136.91, 0.20, "c=> 0.5 - 1 Miles from Coast"),
    ),
    "AU-QLD-WS": (
        GeoAnchor("AU-QLD-BNE", "Brisbane / SE QLD", "AU", "AU-QLD", -27.47, 153.03, 0.44, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("AU-QLD-CNS", "Cairns / Far North QLD", "AU", "AU-QLD", -16.92, 145.77, 0.30, "a=> At the Coast"),
        GeoAnchor("AU-QLD-TSV", "Townsville, QLD", "AU", "AU-QLD", -19.26, 146.82, 0.26, "a=> At the Coast"),
    ),
    "US-NE-WT": (
        GeoAnchor("US-NY-36061", "New York Metro, NY", "US", "US-NY", 40.71, -74.01, 0.34, "b=> 0 - 0.5 Miles from Coast"),
        GeoAnchor("US-MA-25025", "Boston / Suffolk, MA", "US", "US-MA", 42.36, -71.06, 0.28, "a=> At the Coast"),
        GeoAnchor("US-PA-42101", "Philadelphia, PA", "US", "US-PA", 39.95, -75.17, 0.22, "f=> 5.0 - 10 Miles from Coast"),
        GeoAnchor("US-CT-09003", "Hartford, CT", "US", "US-CT", 41.76, -72.67, 0.16, "g=> +10 Miles from Coast"),
    ),
}


class ExposureGeoRow(CamelModel):
    geography_id: str
    name: str
    country: str
    region: str
    lat: float
    lon: float
    region_peril: str
    peril: str
    tiv_m: float
    building_m: float
    contents_m: float
    bi_m: float
    location_count: int
    location_count_provided: bool = True
    coastal_band: str
    industry_tiv_m: float | None = None
    client_market_share_pct: float | None = None
    prior_tiv_m: float | None = None
    yoy_delta_tiv_m: float | None = None
    yoy_pct: float | None = None
    prior_location_count: int | None = None
    attribute_slices: list[dict[str, Any]] = Field(default_factory=list, exclude=True)


class ExposureClientSummary(CamelModel):
    programme_id: str
    exposure_eclipse_programme_id: str
    cedent_id: str
    cedent_name: str
    chain_id: str
    programme_name: str
    treaty_year: int
    office: str
    status: str
    direction: str
    structure: str
    currency: str
    server_name: str
    edm_database_name: str
    ert_status: str
    exposure_data_cutoff_date: str
    total_tiv_m: float
    prior_tiv_m: float | None = None
    yoy_tiv_delta_m: float | None = None
    yoy_tiv_change_pct: float | None = None
    prior_programme_id: str | None = None
    prior_programme_name: str | None = None
    prior_treaty_year: int | None = None
    prior_unique_code: str | None = None
    prior_edm_database_name: str | None = None
    location_count: int
    location_count_provided: bool = True
    demo_data: bool = False
    attribute_coverage: dict[str, float] = {}
    limit_m: float
    attachment_m: float
    signed_line: float
    region_perils: list[str]
    perils: list[str]
    granular_tiv_m: dict[str, float]
    segment_tiv_m: dict[str, float]
    linked_edm_database_name: str | None = None
    linked_via_cat_model_job: str | None = None
    source_file_name: str = ""


class ExposureClientDetail(ExposureClientSummary):
    geographies: list[ExposureGeoRow]
    yoy_geographies: list[ExposureGeoRow] = Field(default_factory=list)
    construction_mix: dict[str, float]
    year_built_mix: dict[str, float] = {}
    stories_mix: dict[str, float] = {}
    distance_to_coast_mix: dict[str, float]
    layers: list[dict[str, Any]]


class ScenarioPreset(CamelModel):
    preset_id: str
    name: str
    category: str
    peril: str
    region_perils: list[str]
    wind_mph: float | None = None
    default_damage_ratio: float
    exposed_fraction: float
    event_date: str
    description: str


SCENARIO_PRESETS: tuple[ScenarioPreset, ...] = (
    ScenarioPreset(
        preset_id="preset-ian-2022",
        name="Hurricane Ian (Cat 4 FL Landfall)",
        category="Cat 4 Hurricane",
        peril="WS",
        region_perils=["US-FL-WS"],
        wind_mph=150.0,
        default_damage_ratio=0.042,
        exposed_fraction=0.45,
        event_date="2027-09-28T19:05:00Z",
        description="PCS-calibrated Cat 4 Southwest FL wind footprint (130 kt / 150 mph marine peak).",
    ),
    ScenarioPreset(
        preset_id="preset-michael-2018",
        name="Hurricane Michael (Cat 5 FL Panhandle)",
        category="Cat 5 Hurricane",
        peril="WS",
        region_perils=["US-FL-WS", "US-SE-WS"],
        wind_mph=161.0,
        default_damage_ratio=0.055,
        exposed_fraction=0.30,
        event_date="2027-10-10T17:30:00Z",
        description="Compact Cat 5 Mexico Beach wind-dominant footprint (140 kt / 161 mph).",
    ),
    ScenarioPreset(
        preset_id="preset-milton-2024",
        name="Hurricane Milton (Cat 3 FL West Coast)",
        category="Cat 3 Hurricane",
        peril="WS",
        region_perils=["US-FL-WS"],
        wind_mph=115.0,
        default_damage_ratio=0.024,
        exposed_fraction=0.40,
        event_date="2027-10-10T00:30:00Z",
        description="Cat 3 Siesta Key landfall across Tampa Bay / Central FL corridor (100 kt / 115 mph).",
    ),
    ScenarioPreset(
        preset_id="preset-laura-2020",
        name="Hurricane Laura (Cat 4 TX/LA Gulf)",
        category="Cat 4 Hurricane",
        peril="WS",
        region_perils=["US-TX-WS"],
        wind_mph=150.0,
        default_damage_ratio=0.036,
        exposed_fraction=0.38,
        event_date="2027-08-27T06:00:00Z",
        description="Cat 4 Gulf Coast wind footprint across Upper Texas / Southwest Louisiana.",
    ),
    ScenarioPreset(
        preset_id="preset-ne-cat3",
        name="US Northeast Major Hurricane (Cat 3)",
        category="Cat 3 Hurricane",
        peril="WS",
        region_perils=["US-NE-WS", "US-SE-WS"],
        wind_mph=120.0,
        default_damage_ratio=0.022,
        exposed_fraction=0.35,
        event_date="2027-09-18T14:00:00Z",
        description="Long Island / New England coastal windstorm scenario.",
    ),
    ScenarioPreset(
        preset_id="preset-ca-eq-m72",
        name="California Hayward/SoCal M7.2 Earthquake",
        category="M7.2 Earthquake",
        peril="EQ",
        region_perils=["US-CA-EQ"],
        wind_mph=None,
        default_damage_ratio=0.035,
        exposed_fraction=0.42,
        event_date="2027-04-18T05:12:00Z",
        description="Deterministic California metro shake + fire-following scenario.",
    ),
    ScenarioPreset(
        preset_id="preset-pnw-eq",
        name="Cascadia Subduction M8.8 Earthquake",
        category="M8.8 Earthquake",
        peril="EQ",
        region_perils=["US-PNW-EQ"],
        wind_mph=None,
        default_damage_ratio=0.040,
        exposed_fraction=0.50,
        event_date="2027-06-15T11:30:00Z",
        description="Pacific Northwest subduction zone scenario across King & Multnomah counties.",
    ),
    ScenarioPreset(
        preset_id="preset-mw-scs",
        name="Midwest Derecho & Hail Supercell Outbreak",
        category="Severe Convective Storm",
        peril="CS",
        region_perils=["US-MW-CS"],
        wind_mph=95.0,
        default_damage_ratio=0.018,
        exposed_fraction=0.55,
        event_date="2027-05-22T20:00:00Z",
        description="Multi-state hail & straight-line wind outbreak across Dallas, Oklahoma, and Denver.",
    ),
    ScenarioPreset(
        preset_id="preset-ca-wf",
        name="California WUI Wind-Driven Wildfire",
        category="Wildfire",
        peril="WF",
        region_perils=["US-CA-WF"],
        wind_mph=None,
        default_damage_ratio=0.045,
        exposed_fraction=0.28,
        event_date="2027-10-25T16:00:00Z",
        description="Santa Ana / Diablo wind-driven WUI conflagration across Southern & Northern CA.",
    ),
    ScenarioPreset(
        preset_id="preset-eu-kyrill",
        name="European Windstorm Kyrill-Class",
        category="Extratropical Cyclone",
        peril="WS",
        region_perils=["EU-DE-WS"],
        wind_mph=105.0,
        default_damage_ratio=0.015,
        exposed_fraction=0.60,
        event_date="2027-01-18T18:00:00Z",
        description="Pan-European winter windstorm sweeping UK, Benelux, and Northern Germany.",
    ),
    ScenarioPreset(
        preset_id="preset-jp-jebi",
        name="Japan Typhoon Jebi-Class (Kansai/Kanto)",
        category="Cat 4 Typhoon",
        peril="WS",
        region_perils=["JP-TY-WS"],
        wind_mph=135.0,
        default_damage_ratio=0.028,
        exposed_fraction=0.45,
        event_date="2027-09-04T05:00:00Z",
        description="Landfalling western Pacific typhoon tracking through Osaka Bay and Kanto.",
    ),
    ScenarioPreset(
        preset_id="preset-jp-kanto-eq",
        name="Greater Tokyo / Kanto M7.3 Earthquake",
        category="M7.3 Earthquake",
        peril="EQ",
        region_perils=["JP-KANTO-EQ"],
        wind_mph=None,
        default_damage_ratio=0.032,
        exposed_fraction=0.48,
        event_date="2027-09-01T02:58:00Z",
        description="Tokyo Bay / Kanagawa metropolitan earthquake scenario.",
    ),
    ScenarioPreset(
        preset_id="preset-au-debbie",
        name="Queensland Cyclone Debbie-Class (Cat 4)",
        category="Cat 4 Cyclone",
        peril="WS",
        region_perils=["AU-QLD-WS"],
        wind_mph=130.0,
        default_damage_ratio=0.026,
        exposed_fraction=0.42,
        event_date="2027-03-28T04:00:00Z",
        description="Severe tropical cyclone impacting Queensland coast from Cairns to Brisbane.",
    ),
    ScenarioPreset(
        preset_id="preset-us-ne-winterstorm",
        name="Northeast Nor'easter & Deep Freeze",
        category="Winterstorm",
        peril="WT",
        region_perils=["US-NE-WT"],
        wind_mph=75.0,
        default_damage_ratio=0.024,
        exposed_fraction=0.48,
        event_date="2027-02-14T06:00:00Z",
        description="Multi-state Northeast blizzard, snow-load, and pipe-freeze catastrophe event.",
    ),
)


def _stable_slug(text: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text).strip("-")
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned or "client"


def _deterministic_unit(seed: str) -> float:
    """Deterministic float in [0.0, 1.0) from a stable string key."""
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") / 0x100000000


def canonical_ee_programme_id(programme_id: str) -> str:
    return f"ee-{programme_id}"


def _server_for_office(office: str) -> str:
    o = (office or "BDA").upper()
    if o == "LON":
        return "LONDON-SQL01"
    if o == "ZRH":
        return "ZURICH-SQL01"
    if o == "NYC":
        return "USA-SQL02"
    return "BERMUDA-SQL01"


def _effective_region_perils(contract: ContractFull) -> list[str]:
    rps = [rp for rp in (contract.region_perils or []) if rp and rp != "ALL"]
    if rps:
        return rps
    # Whole-account retro or multi-peril programme with empty filter spans core regions
    perils = {p.value for p in (contract.perils or [])}
    out: list[str] = []
    if not perils or "WS" in perils:
        out.extend(["US-FL-WS", "US-TX-WS", "US-SE-WS", "EU-DE-WS", "JP-TY-WS"])
    if not perils or "EQ" in perils:
        out.extend(["US-CA-EQ", "JP-KANTO-EQ"])
    if "CS" in perils:
        out.append("US-MW-CS")
    if "WF" in perils:
        out.append("US-CA-WF")
    if "WT" in perils:
        out.append("US-NE-WT")
    return out or ["US-FL-WS"]


def _base_tiv_m_for_contract(contract: ContractFull) -> float:
    """Deterministic total client TIV ($M) scaled realistically to layer exhaustion.

    Industry-index trigger values live in industry_index_tiv_m_for_ilw. Client TIV
    stays on the treaty exhaustion (limit plus attachment) so the map, the hurricane
    impact, and the portfolio stress test describe the same book.
    """
    exhaustion = max(float(contract.limit or 0.0) + float(contract.attachment or 0.0), 50.0)
    # Typical cat treaty covers ~0.5% to ~3.5% of insured TIV at exhaustion
    u = _deterministic_unit(f"tiv:{contract.cedent_name}:{contract.programme_id}")
    multiplier = 42.0 + u * 36.0
    if contract.treaty_year <= 2026:
        multiplier *= 0.91
    return round(exhaustion * multiplier, 2)


@dataclass(frozen=True)
class AnchorStateTiv:
    """State TIV from anchor weights only. No county or location rows."""

    states: dict[str, float]
    missing: tuple[tuple[str, float], ...]
    allocated_total: float
    unallocated: float
    complete: bool


def anchor_state_tiv(contract: ContractFull) -> AnchorStateTiv:
    """Aggregate client TIV to state from region-peril anchors.

    Uses the same programme total and anchor jitter as the exposure profile, and
    stops at the anchor. Unknown region-perils are left unallocated. They are not
    replaced with a Florida anchor. An anchor that appears under more than one
    peril keeps the max TIV, then anchors sum to a state.
    """
    region_perils = _effective_region_perils(contract)
    base_tiv_m = _base_tiv_m_for_contract(contract)
    weights = [0.55 + _deterministic_unit(f"rp:{contract.programme_id}:{rp}") for rp in region_perils]
    weight_sum = sum(weights) or 1.0
    best_by_geo: dict[str, tuple[str, float]] = {}
    missing: list[tuple[str, float]] = []
    unallocated = 0.0
    for region_peril, weight in zip(region_perils, weights):
        share = round(base_tiv_m * (weight / weight_sum), 2)
        anchors = REGION_PERIL_GEOS.get(region_peril)
        if not anchors:
            missing.append((region_peril, share))
            unallocated = round(unallocated + share, 2)
            continue
        for anchor in anchors:
            jitter = 0.88 + 0.24 * _deterministic_unit(
                f"geo:{contract.programme_id}:{region_peril}:{anchor.geography_id}"
            )
            tiv_m = round(share * anchor.weight * jitter, 2)
            state = anchor.region[3:5] if anchor.region.startswith("US-") else anchor.region
            previous = best_by_geo.get(anchor.geography_id)
            if previous is None or tiv_m > previous[1]:
                best_by_geo[anchor.geography_id] = (state, tiv_m)
    states: dict[str, float] = {}
    for state, tiv_m in best_by_geo.values():
        states[state] = round(states.get(state, 0.0) + tiv_m, 2)
    allocated = round(sum(states.values()), 2)
    return AnchorStateTiv(
        states=states,
        missing=tuple(missing),
        allocated_total=allocated,
        unallocated=unallocated,
        complete=not missing,
    )


def industry_index_tiv_m_for_ilw(contract: ContractFull) -> float:
    """Regional industry insured TIV ($M) for INDUSTRY_INDEX / ILW trigger evaluation.

    Kept separate from client TIV so ILW index contracts never inflate book-wide
    client TIV or map concentrations, while still evaluating ILW triggers ($Bn)
    against realistic regional industry insured values ($1.2T-$2.2T).
    """
    u = _deterministic_unit(f"ind-tiv:{contract.programme_id}")
    trigger_bn = max(float(contract.attachment or 40.0), 20.0)
    return round(trigger_bn * (32_000.0 + u * 18_000.0), 2)


def _segment_weights_for_contract(contract: ContractFull) -> dict[str, float]:
    name_l = f"{contract.cedent_name} {contract.programme_name} {contract.profile.planning_class}".lower()
    if "commercial" in name_l or "specialty" in name_l:
        return {"RESIDENTIAL": 0.15, "COMMERCIAL": 0.65, "INDUSTRIAL": 0.15, "AUTO": 0.05}
    if "homeowners" in name_l or "residential" in name_l or "mutual" in name_l or "farm" in name_l:
        return {"RESIDENTIAL": 0.68, "COMMERCIAL": 0.22, "INDUSTRIAL": 0.05, "AUTO": 0.05}
    return {"RESIDENTIAL": 0.48, "COMMERCIAL": 0.36, "INDUSTRIAL": 0.11, "AUTO": 0.05}


def _construction_weights_for_contract(contract: ContractFull) -> dict[str, float]:
    name_l = f"{contract.cedent_name} {contract.programme_name} {contract.profile.planning_class}".lower()
    if "commercial" in name_l or "specialty" in name_l or "industrial" in name_l:
        return {"Wood": 0.14, "Masonry": 0.28, "Reinforced Concrete": 0.34, "Steel": 0.24}
    if "homeowners" in name_l or "residential" in name_l or "mutual" in name_l:
        return {"Wood": 0.56, "Masonry": 0.28, "Reinforced Concrete": 0.11, "Steel": 0.05}
    return {"Wood": 0.42, "Masonry": 0.29, "Reinforced Concrete": 0.17, "Steel": 0.12}


def _year_built_weights_for_contract(contract: ContractFull) -> dict[str, float]:
    u = _deterministic_unit(f"yb:{contract.programme_id}")
    w_pre = round(0.14 + u * 0.12, 4)
    w_70 = round(0.24 + (1.0 - u) * 0.08, 4)
    w_95 = round(0.32, 4)
    w_10 = round(max(0.05, 1.0 - w_pre - w_70 - w_95), 4)
    return {
        "Pre-1970": w_pre,
        "1970–1994": w_70,
        "1995–2009": w_95,
        "2010+": w_10,
    }


def _stories_weights_for_contract(contract: ContractFull) -> dict[str, float]:
    name_l = f"{contract.cedent_name} {contract.programme_name}".lower()
    if "commercial" in name_l or "specialty" in name_l:
        return {"1–3 Stories": 0.34, "4–7 Stories": 0.38, "8+ Stories": 0.28}
    if "homeowners" in name_l or "residential" in name_l or "mutual" in name_l:
        return {"1–3 Stories": 0.84, "4–7 Stories": 0.12, "8+ Stories": 0.04}
    return {"1–3 Stories": 0.64, "4–7 Stories": 0.24, "8+ Stories": 0.12}


def _weighted_tiv_mix(total_tiv_m: float, weights: dict[str, float]) -> dict[str, float]:
    """Spread programme TIV by the same normalized weights the portfolio pivot uses."""
    w_sum = sum(weights.values()) or 1.0
    return {k: round(total_tiv_m * (v / w_sum), 2) for k, v in weights.items()}


# Book region chips group several states. A location file stores the state, so a
# US-SE filter has to match a North Carolina county. Same groups as the Exposure page.
_REGION_GROUP_STATES: dict[str, tuple[str, ...]] = {
    "US-FL": ("FL", "PR"),
    "US-TX": ("TX", "LA"),
    "US-SE": ("GA", "SC", "NC", "AL", "MS", "VA"),
    "US-NE": ("MD", "DE", "NJ", "NY", "CT", "RI", "MA", "NH", "ME", "PA"),
}


def _expanded_region_set(region_set: set[str]) -> set[str]:
    expanded = {r.upper() for r in region_set}
    for code in list(expanded):
        for state in _REGION_GROUP_STATES.get(code, ()):
            expanded.add(f"US-{state}")
    return expanded


def region_peril_covers(geo_region_peril: str, active_rps: list[str] | set[str]) -> bool:
    """True when a stored state row belongs to a stated region-peril, including a group such as US-SE-WS."""
    geo = (geo_region_peril or "").upper()
    if not geo or "-" not in geo:
        return False
    geo_region, geo_peril = geo.rsplit("-", 1)
    for raw in active_rps:
        rp = (raw or "").upper()
        if not rp:
            continue
        if geo == rp:
            return True
        if "-" not in rp:
            continue
        region, peril = rp.rsplit("-", 1)
        if peril != geo_peril:
            continue
        if geo_region == region:
            return True
        states = _REGION_GROUP_STATES.get(region, ())
        if geo_region in {f"US-{state}" for state in states}:
            return True
    return False


def geo_matches_region_set(g: ExposureGeoRow, region_set: set[str] | None) -> bool:
    if not region_set:
        return True
    expanded = _expanded_region_set(region_set)
    g_reg = g.region.upper()
    g_rp_reg = g.region_peril.rsplit("-", 1)[0].upper() if "-" in g.region_peril else g_reg
    g_ctry = g.country.upper()
    return any(
        g_reg == r
        or g_reg.startswith(r + "-")
        or g_rp_reg == r
        or g_rp_reg.startswith(r + "-")
        or g_ctry == r
        for r in expanded
    )


def _attribute_scale_factor(
    contract: ContractFull,
    *,
    occupancies: set[str] | None = None,
    constructions: set[str] | None = None,
    year_built: set[str] | None = None,
    stories: set[str] | None = None,
) -> float:
    """Fraction of a contract's TIV matching the active Exposure Eclipse property attribute filters."""
    factor = 1.0
    if occupancies:
        sw = _segment_weights_for_contract(contract)
        factor *= sum(v for k, v in sw.items() if k.upper() in occupancies)
    if constructions:
        cw = _construction_weights_for_contract(contract)
        c_low = {x.lower() for x in constructions}
        factor *= sum(v for k, v in cw.items() if k.lower() in c_low)
    if year_built:
        yw = _year_built_weights_for_contract(contract)
        y_low = {x.lower() for x in year_built}
        factor *= sum(v for k, v in yw.items() if k.lower() in y_low)
    if stories:
        stw = _stories_weights_for_contract(contract)
        s_low = {x.lower() for x in stories}
        factor *= sum(v for k, v in stw.items() if k.lower() in s_low)
    return max(0.0, min(1.0, factor))


_FALLBACK_COASTAL_BANDS: tuple[str, ...] = (
    "a=> At the Coast",
    "b=> 0 - 0.5 Miles from Coast",
    "c=> 0.5 - 1 Miles from Coast",
    "d=> 1.0 - 2 Miles from Coast",
    "e=> 2.0 - 5 Miles from Coast",
    "f=> 5.0 - 10 Miles from Coast",
    "g=> +10 Miles from Coast",
)


def _uploaded_file_name(programme_id: str) -> str:
    """The name of the file the user uploaded. A generated demo file has none."""
    from app.exposure.edm_ingest import source_filename_for_programme

    return source_filename_for_programme(programme_id)


def _coastal_band_for_county(geoid: str, anchor_bands: dict[str, str]) -> str:
    hit = anchor_bands.get(geoid)
    if hit is not None:
        return hit
    idx = sum(ord(ch) for ch in geoid) % len(_FALLBACK_COASTAL_BANDS)
    return _FALLBACK_COASTAL_BANDS[idx]


def _empty_or_uploaded_exposure_detail(
    contract: ContractFull,
    *,
    prior_contract: ContractFull | None = None,
    linked_job_id: str | None = None,
) -> ExposureClientDetail:
    """Honest exposure profile: uploaded database totals, or nothing.

    County geographies come from persisted ert_fast rollups when a location
    snapshot was ingested. They are never synthesized from region-peril anchors
    or from another programme's book. Location rows are not loaded here.
    """
    from app.exposure.edm_lineage import active_exposure_spec_for_contract
    from app.exposure.layer_calc import layers_from_contract
    from app.exposure.stored_exposure import real_exposure_for_programme

    uploaded = real_exposure_for_programme(contract.programme_id)
    exp_spec = active_exposure_spec_for_contract(contract)
    geo_rows: list[ExposureGeoRow] = []
    granular_tiv_m: dict[str, float] = {}
    if uploaded is None and not exp_spec["activeExposureDbs"]:
        db_name, total_tiv_m, location_count, currency, ert = "", 0.0, 0, contract.currency or "USD", "NO_EXPOSURE"
    else:
        if uploaded is not None:
            db_name, total_tiv_m, location_count, currency = uploaded
        else:
            db_name, total_tiv_m, location_count, currency = "", 0.0, 0, contract.currency or "USD"
        ert = "UPLOADED"
        if exp_spec["hasExplicitSelection"]:
            active_dbs = exp_spec["activeExposureDbs"]
            default_vendor = str(exp_spec.get("defaultVendor") or "RMS").upper()
            if not active_dbs:
                db_name = ""
                total_tiv_m = 0.0
                location_count = 0
                ert = "NO_EXPOSURE"
            else:
                # Prefer the global default vendor when multiple vendors are ticked
                preferred = [
                    d for d in active_dbs if str(d.get("vendor") or "").upper() == default_vendor
                ] or active_dbs
                unique_names: list[str] = []
                for d in preferred:
                    nm = str(d.get("edmName") or "").strip()
                    if nm and nm not in unique_names:
                        unique_names.append(nm)
                if unique_names:
                    db_name = ", ".join(unique_names)
                first_run_id = next((d.get("lossRunId") for d in preferred if d.get("lossRunId")), None)
                if first_run_id:
                    linked_job_id = str(first_run_id)
        else:
            disp_dbs = exp_spec.get("displayedExposureDbs") or []
            disp_names: list[str] = []
            for d in disp_dbs:
                nm = str(d.get("edmName") or "").strip()
                if nm and nm not in disp_names:
                    disp_names.append(nm)
            if disp_names:
                db_name = ", ".join(disp_names)
        from app.exposure.edm_rollups import geography_rows_for_programme, programme_rollup_currencies

        geo_rows = geography_rows_for_programme(contract.programme_id, contract=contract)
        rollup_currencies = programme_rollup_currencies(contract.programme_id, contract=contract)
        if currency == "MIXED" or len(rollup_currencies) > 1:
            # CONTRACTS: never add monetary fields across currencies without FX.
            total_tiv_m = 0.0
            currency = "MIXED"
            geo_rows = []
            granular_tiv_m = {}
            location_count = 0
        elif geo_rows:
            max_by_geo: dict[str, float] = {}
            for row in geo_rows:
                granular_tiv_m[row.region_peril] = round(
                    granular_tiv_m.get(row.region_peril, 0.0) + row.tiv_m, 4
                )
                prev = max_by_geo.get(row.geography_id, 0.0)
                if row.tiv_m > prev:
                    max_by_geo[row.geography_id] = row.tiv_m
            rolled = round(sum(max_by_geo.values()), 2)
            if rolled > 0:
                total_tiv_m = rolled
            location_count = int(
                sum(
                    max(
                        (g.location_count for g in geo_rows if g.geography_id == gid),
                        default=0,
                    )
                    for gid in max_by_geo
                )
            )
        elif exp_spec["hasExplicitSelection"]:
            # Ticked database has no ingested location rollups — do not fall back to DEMO_* totals
            total_tiv_m = 0.0
            location_count = 0
    prior_tiv_m: float | None = None
    yoy_tiv_delta_m: float | None = None
    yoy_pct: float | None = None
    prior_programme_id: str | None = (contract.prior_contract_id or "").strip() or None
    prior_programme_name: str | None = None
    prior_treaty_year: int | None = None
    prior_unique_code: str | None = None
    prior_edm_database_name: str | None = None
    yoy_geo_rows: list[ExposureGeoRow] = []
    if prior_contract is not None:
        prior_programme_id = prior_contract.programme_id
        prior_programme_name = prior_contract.programme_name
        prior_treaty_year = prior_contract.treaty_year
        prior_unique_code = (
            ((prior_contract.profile.unique_code if prior_contract.profile else "") or "").strip()
            or None
        )
        prior_detail = build_client_exposure_detail(prior_contract)
        prior_edm_database_name = (prior_detail.edm_database_name or "").strip() or None
        prior_tiv_m = prior_detail.total_tiv_m
        has_current_exposure = ert != "NO_EXPOSURE" or total_tiv_m > 0 or bool(geo_rows)
        if prior_tiv_m > 0:
            if has_current_exposure:
                yoy_tiv_delta_m = round(total_tiv_m - prior_tiv_m, 4)
                yoy_pct = round(((total_tiv_m - prior_tiv_m) / prior_tiv_m) * 100.0, 2)
        else:
            prior_tiv_m = None
        if has_current_exposure and (prior_detail.geographies or (prior_detail.total_tiv_m > 0 and geo_rows)):
            cur_perils = {cg.peril for cg in geo_rows if cg.peril}
            prior_perils = {pg.peril for pg in prior_detail.geographies if pg.peril}
            has_peril_overlap = bool(cur_perils & prior_perils)
            prior_by_key: dict[tuple[str, str], ExposureGeoRow] = {
                (pg.geography_id, pg.peril): pg for pg in prior_detail.geographies
            }
            prior_max_by_gid: dict[str, ExposureGeoRow] = {}
            for pg in prior_detail.geographies:
                prev_pg = prior_max_by_gid.get(pg.geography_id)
                if prev_pg is None or pg.tiv_m > prev_pg.tiv_m:
                    prior_max_by_gid[pg.geography_id] = pg
            cur_keys: set[tuple[str, str]] = set()
            cur_gids: set[str] = set()
            for cur in geo_rows:
                k = (cur.geography_id, cur.peril)
                cur_keys.add(k)
                cur_gids.add(cur.geography_id)
                pri = prior_by_key.get(k) if has_peril_overlap else prior_max_by_gid.get(cur.geography_id)
                p_tiv = float(pri.tiv_m) if pri is not None else 0.0
                p_locs = int(pri.location_count) if pri is not None else 0
                d_tiv = round(float(cur.tiv_m) - p_tiv, 4)
                g_pct = (
                    round(((float(cur.tiv_m) - p_tiv) / p_tiv) * 100.0, 2)
                    if p_tiv > 1e-9
                    else (100.0 if float(cur.tiv_m) > 1e-9 else 0.0)
                )
                cur.prior_tiv_m = round(p_tiv, 4)
                cur.yoy_delta_tiv_m = d_tiv
                cur.yoy_pct = g_pct
                cur.prior_location_count = p_locs
                yoy_geo_rows.append(cur)
            if has_peril_overlap:
                dropped_candidates = [
                    pri
                    for k, pri in prior_by_key.items()
                    if k not in cur_keys and (not cur_perils or pri.peril in cur_perils)
                ]
            else:
                dropped_candidates = [
                    pri for gid, pri in prior_max_by_gid.items() if gid not in cur_gids
                ]
            fallback_peril = next(iter(sorted(cur_perils)), None)
            for pri in dropped_candidates:
                p_tiv = round(float(pri.tiv_m), 4)
                if p_tiv <= 0:
                    continue
                eff_peril = pri.peril if has_peril_overlap or not fallback_peril else fallback_peril
                eff_rp = f"{pri.region}-{eff_peril}" if pri.region else eff_peril
                yoy_geo_rows.append(
                    ExposureGeoRow.model_construct(
                        geography_id=pri.geography_id,
                        name=pri.name,
                        country=pri.country,
                        region=pri.region,
                        lat=pri.lat,
                        lon=pri.lon,
                        region_peril=eff_rp,
                        peril=eff_peril,
                        tiv_m=0.0,
                        building_m=0.0,
                        contents_m=0.0,
                        bi_m=0.0,
                        location_count=0,
                        location_count_provided=pri.location_count_provided,
                        coastal_band=pri.coastal_band,
                        industry_tiv_m=pri.industry_tiv_m,
                        client_market_share_pct=0.0 if pri.industry_tiv_m else None,
                        prior_tiv_m=p_tiv,
                        yoy_delta_tiv_m=round(-p_tiv, 4),
                        yoy_pct=-100.0,
                        prior_location_count=int(pri.location_count),
                    )
                )
    from app.exposure.attribute_filter import AttributeFilters, programme_attribute_result

    max_uploaded: dict[str, ExposureGeoRow] = {}
    for row in geo_rows:
        prev = max_uploaded.get(row.geography_id)
        if prev is None or row.tiv_m > prev.tiv_m:
            max_uploaded[row.geography_id] = row
    uploaded_facts = programme_attribute_result(
        list(max_uploaded.values()),
        AttributeFilters(),
        full_tiv_m=total_tiv_m,
    )
    from app.exposure.stored_exposure import is_seeded_demo_programme

    layer_terms = layers_from_contract(contract)
    layers_wire = [
        {
            "layerId": layer.layer_id,
            "layerCode": layer.layer_code,
            "layerType": layer.layer_type,
            "name": layer.name,
            "attachmentM": layer.deductible,
            "limitM": layer.limit,
            "signedLine": layer.share,
            "cessionShare": layer.cession_share,
            "isIlw": layer.is_ilw,
        }
        for layer in layer_terms
    ]
    stated_regions = [rp for rp in (contract.region_perils or []) if rp and rp != "ALL"]
    return ExposureClientDetail(
        programme_id=contract.programme_id,
        exposure_eclipse_programme_id=contract.exposure_eclipse_programme_id or "",
        cedent_id="",
        cedent_name=contract.cedent_name,
        chain_id=contract.chain_id or "",
        programme_name=contract.programme_name,
        treaty_year=contract.treaty_year,
        office=contract.office,
        status=contract.status.value,
        direction=contract.direction.value,
        structure=contract.structure.value,
        currency=currency or contract.currency or "USD",
        server_name="",
        edm_database_name=db_name,
        source_file_name=_uploaded_file_name(contract.programme_id),
        ert_status=ert,
        exposure_data_cutoff_date="",
        total_tiv_m=total_tiv_m,
        prior_tiv_m=prior_tiv_m,
        yoy_tiv_delta_m=yoy_tiv_delta_m,
        yoy_tiv_change_pct=yoy_pct,
        prior_programme_id=prior_programme_id,
        prior_programme_name=prior_programme_name,
        prior_treaty_year=prior_treaty_year,
        prior_unique_code=prior_unique_code,
        prior_edm_database_name=prior_edm_database_name,
        location_count=location_count,
        location_count_provided=location_count > 0,
        demo_data=is_seeded_demo_programme(contract.programme_id),
        attribute_coverage=uploaded_facts.provided_tiv_m,
        limit_m=round(float(contract.limit or 0.0), 4),
        attachment_m=round(float(contract.attachment or 0.0), 4),
        signed_line=round(float(contract.signed_line or 0.0), 6),
        region_perils=stated_regions,
        perils=[p.value for p in contract.perils],
        granular_tiv_m=granular_tiv_m,
        segment_tiv_m=uploaded_facts.mixes.get("occupancy", {}),
        linked_edm_database_name=db_name or None,
        linked_via_cat_model_job=linked_job_id,
        geographies=geo_rows,
        yoy_geographies=yoy_geo_rows,
        construction_mix=uploaded_facts.mixes.get("construction", {}),
        year_built_mix=uploaded_facts.mixes.get("yearBuilt", {}),
        stories_mix=uploaded_facts.mixes.get("stories", {}),
        distance_to_coast_mix=uploaded_facts.mixes.get("coastalBand", {}),
        layers=layers_wire,
    )


def build_client_exposure_detail(
    contract: ContractFull,
    *,
    prior_contract: ContractFull | None = None,
    linked_edm_override: str | None = None,
    linked_job_id: str | None = None,
) -> ExposureClientDetail:
    """Exposure profile for one programme.

    County rows, attributes, and location counts come from an ingested location
    file. A programme with no file is empty. Demo and real deals use this same
    path. The demo label is the stored flag, not a guess from the name.
    """
    return _empty_or_uploaded_exposure_detail(
        contract,
        prior_contract=prior_contract,
        linked_job_id=linked_job_id,
    )


def seed_county_targets(contract: ContractFull) -> list[ExposureGeoRow]:
    """County insured values written once into the demo location file.

    The dollars are the book the map already showed, including the anchor
    spread across counties. Nothing in the request path calls this, and it
    does not invent year, construction, occupancy, or storeys.
    """
    from app.exposure.hurricane_impact import county_geo
    from app.exposure.overlays import STATE_CENTROIDS, county_industry_tiv_m, industry_rows_by_state

    rps = _effective_region_perils(contract)
    base_tiv_m = _base_tiv_m_for_contract(contract)

    # Split TIV across region-perils deterministically
    rp_raw_weights = [
        0.55 + _deterministic_unit(f"rp:{contract.programme_id}:{rp}") for rp in rps
    ]
    w_sum = sum(rp_raw_weights) or 1.0
    granular_tiv_m: dict[str, float] = {}
    geo_rows: list[ExposureGeoRow] = []

    # Track MAX_ACROSS_PERILS_AT_VIEW_GRAIN per geography_id so Total TIV and coast mix never double-count
    max_row_by_geo: dict[str, ExposureGeoRow] = {}
    ind_by_state: dict[str, tuple[Any, ...]] | None = None
    c_geo: dict[str, Any] | None = None

    for rp, rw in zip(rps, rp_raw_weights):
        rp_tiv = round(base_tiv_m * (rw / w_sum), 2)
        granular_tiv_m[rp] = rp_tiv
        peril = rp.split("-")[-1] if "-" in rp else "WS"
        anchors = REGION_PERIL_GEOS.get(rp) or REGION_PERIL_GEOS["US-FL-WS"]

        if rp.startswith("US-") and peril == "WS":
            # Compute deterministic state-level WS totals from anchors, then distribute across
            # all counties in each state by US windstorm industry TIV share so Map, Geo Drilldown,
            # Hurricane Impact, and Portfolio Stress share one single county-level source of truth.
            if ind_by_state is None:
                ind_by_state = industry_rows_by_state()
                c_geo = county_geo()
            anchor_bands = {a.geography_id: a.coastal_band for a in anchors}
            state_tiv_map: dict[str, float] = {}
            state_anchors: dict[str, list[tuple[GeoAnchor, float]]] = {}
            for anchor in anchors:
                jitter = 0.88 + 0.24 * _deterministic_unit(f"geo:{contract.programme_id}:{rp}:{anchor.geography_id}")
                tiv_a = round(rp_tiv * anchor.weight * jitter, 2)
                st = anchor.region[3:5] if anchor.region.startswith("US-") else anchor.region
                state_tiv_map[st] = state_tiv_map.get(st, 0.0) + tiv_a
                state_anchors.setdefault(st, []).append((anchor, tiv_a))

            for st, st_tiv in state_tiv_map.items():
                ind_rows = ind_by_state.get(st)
                if ind_rows:
                    ind_total = sum(r.bundled_m for r in ind_rows)
                    fallback_lat, fallback_lon = STATE_CENTROIDS.get(st, (38.0, -96.0))
                    for r in ind_rows:
                        tiv_g = round(st_tiv * (r.bundled_m / ind_total), 4)
                        if tiv_g <= 0:
                            continue
                        geoid = r.geography_id.split("-")[-1]
                        meta = c_geo.get(geoid) if c_geo else None
                        lat = meta.lat if meta is not None else fallback_lat
                        lon = meta.lon if meta is not None else fallback_lon
                        locs = max(1, int(round((tiv_g * 1_000_000) / 360_000)))
                        mkt_share = round((tiv_g / r.bundled_m) * 100.0, 4) if r.bundled_m > 0 else None
                        row = ExposureGeoRow.model_construct(
                            geography_id=r.geography_id,
                            name=f"{r.county}, {r.state}",
                            country="US",
                            region=f"US-{r.state}",
                            lat=lat,
                            lon=lon,
                            region_peril=rp,
                            peril=peril,
                            tiv_m=tiv_g,
                            building_m=round(tiv_g * 0.60, 4),
                            contents_m=round(tiv_g * 0.30, 4),
                            bi_m=round(tiv_g * 0.10, 4),
                            location_count=locs,
                            coastal_band=_coastal_band_for_county(r.geography_id, anchor_bands),
                            industry_tiv_m=r.bundled_m,
                            client_market_share_pct=mkt_share,
                        )
                        geo_rows.append(row)
                        prev_row = max_row_by_geo.get(r.geography_id)
                        if prev_row is None or tiv_g > prev_row.tiv_m:
                            max_row_by_geo[r.geography_id] = row
                else:
                    for anchor, tiv_g in state_anchors.get(st, []):
                        locs = max(1, int(round((tiv_g * 1_000_000) / 360_000))) if tiv_g > 0 else 0
                        ind_tiv = county_industry_tiv_m(anchor.geography_id)
                        mkt_share = round((tiv_g / ind_tiv) * 100.0, 4) if (ind_tiv and ind_tiv > 0) else None
                        row = ExposureGeoRow.model_construct(
                            geography_id=anchor.geography_id,
                            name=anchor.name,
                            country=anchor.country,
                            region=anchor.region,
                            lat=anchor.lat,
                            lon=anchor.lon,
                            region_peril=rp,
                            peril=peril,
                            tiv_m=tiv_g,
                            building_m=round(tiv_g * 0.60, 2),
                            contents_m=round(tiv_g * 0.30, 2),
                            bi_m=round(tiv_g * 0.10, 2),
                            location_count=locs,
                            coastal_band=anchor.coastal_band,
                            industry_tiv_m=ind_tiv,
                            client_market_share_pct=mkt_share,
                        )
                        geo_rows.append(row)
                        prev_row = max_row_by_geo.get(anchor.geography_id)
                        if prev_row is None or tiv_g > prev_row.tiv_m:
                            max_row_by_geo[anchor.geography_id] = row
            continue

        for anchor in anchors:
            jitter = 0.88 + 0.24 * _deterministic_unit(f"geo:{contract.programme_id}:{rp}:{anchor.geography_id}")
            tiv_g = round(rp_tiv * anchor.weight * jitter, 2)
            locs = max(25, int((tiv_g * 1_000_000) / 360_000))
            ind_tiv = county_industry_tiv_m(anchor.geography_id)
            mkt_share = round((tiv_g / ind_tiv) * 100.0, 4) if (ind_tiv and ind_tiv > 0) else None
            row = ExposureGeoRow.model_construct(
                geography_id=anchor.geography_id,
                name=anchor.name,
                country=anchor.country,
                region=anchor.region,
                lat=anchor.lat,
                lon=anchor.lon,
                region_peril=rp,
                peril=peril,
                tiv_m=tiv_g,
                building_m=round(tiv_g * 0.60, 2),
                contents_m=round(tiv_g * 0.30, 2),
                bi_m=round(tiv_g * 0.10, 2),
                location_count=locs,
                coastal_band=anchor.coastal_band,
                industry_tiv_m=ind_tiv,
                client_market_share_pct=mkt_share,
            )
            geo_rows.append(row)
            prev_row = max_row_by_geo.get(anchor.geography_id)
            if prev_row is None or tiv_g > prev_row.tiv_m:
                max_row_by_geo[anchor.geography_id] = row

    # Reconcile granular_tiv_m to exact sum of geo rows per region-peril
    for rp in rps:
        granular_tiv_m[rp] = round(sum(r.tiv_m for r in geo_rows if r.region_peril == rp), 2)

    return geo_rows


def _demo_seed_wire() -> dict[str, int | bool]:
    from app.exposure.demo_locations import demo_seed_status

    return demo_seed_status()


def build_portfolio_exposure_rollup(
    contracts: list[ContractFull],
    *,
    statuses: set[str] | None = None,
    peril: str | None = None,
    perils: set[str] | None = None,
    region_peril: str | None = None,
    regions: set[str] | None = None,
    office: str | None = None,
    offices: set[str] | None = None,
    cedents: set[str] | None = None,
    search: str | None = None,
    occupancies: set[str] | None = None,
    constructions: set[str] | None = None,
    year_built: set[str] | None = None,
    stories: set[str] | None = None,
    coastal_bands: set[str] | None = None,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Portfolio-wide exposure map & rollup across the RoaringLion book."""
    by_id = {c.programme_id: c for c in contracts}
    linked_map = linked_edm_by_prog or {}

    # Compute available facets across the full RoaringLion book so the slice-and-dice UI
    # always knows every status, peril, region, office, and cedent captured in CMS.
    status_counts: dict[str, int] = {}
    avail_perils: set[str] = set()
    avail_regions: set[str] = set()
    avail_offices: set[str] = set()
    avail_cedents: set[str] = set()
    for c in contracts:
        if is_outwards_hedge(c):
            continue
        st = c.status.value
        status_counts[st] = status_counts.get(st, 0) + 1
        for p in c.perils:
            avail_perils.add(p.value)
        for rp in _effective_region_perils(c):
            parts = rp.split("-")
            avail_regions.add(f"{parts[0]}-{parts[1]}" if len(parts) >= 2 else parts[0])
        if c.office:
            avail_offices.add(c.office.upper())
        if c.cedent_name:
            avail_cedents.add(c.cedent_name)

    from app.exposure.edm_schema import expand_peril_filter

    filtered: list[ContractFull] = []
    search_l = (search or "").strip().lower()
    peril_u = (peril or "").strip().upper()
    peril_set: set[str] | None = set(perils) if perils else None
    if peril_u and peril_u != "ALL":
        peril_set = (peril_set or set()) | {peril_u}
    rp_u = (region_peril or "").strip().upper()
    office_u = (office or "").strip().upper()
    office_set: set[str] | None = {o.upper() for o in offices} if offices else None
    if office_u and office_u != "ALL":
        office_set = (office_set or set()) | {office_u}
    region_set: set[str] | None = {r.upper() for r in regions} if regions else None
    cedent_set: set[str] | None = {c.strip().lower() for c in cedents if c.strip()} if cedents else None
    expanded_perils = expand_peril_filter(peril_set)

    for c in contracts:
        # Exclude outbound retro hedges from primary client TIV rollup, and exclude retired/dead contracts unless explicitly requested
        if is_outwards_hedge(c):
            continue
        if statuses:
            if c.status.value not in statuses:
                continue
        elif c.status.value in ("EXPIRED", "DECLINED", "NTU"):
            continue
        if office_set and c.office.upper() not in office_set:
            continue
        if cedent_set and c.cedent_name.lower() not in cedent_set:
            continue
        if search_l and search_l not in c.cedent_name.lower() and search_l not in c.programme_name.lower() and search_l not in c.programme_id.lower():
            continue
        c_perils = {p.value for p in c.perils}
        if expanded_perils and not c_perils.intersection(expanded_perils):
            continue
        c_rps = _effective_region_perils(c)
        if rp_u and rp_u != "ALL" and rp_u not in c_rps:
            continue
        if region_set:
            c_regs = {
                f"{rp.split('-')[0]}-{rp.split('-')[1]}" if len(rp.split("-")) >= 2 else rp
                for rp in c_rps
            }
            expanded_filter = _expanded_region_set(region_set)
            expanded_contract = _expanded_region_set(c_regs)
            if not expanded_contract.intersection(expanded_filter):
                continue
        filtered.append(c)

    clients: list[ExposureClientSummary] = []
    # Portfolio geography aggregation: per (programme, geography_id) take max across perils, then sum across programmes
    geo_accum: dict[str, dict[str, Any]] = {}
    rp_totals: dict[str, float] = {}
    peril_totals: dict[str, float] = {}
    segment_totals: dict[str, float] = {}
    construction_totals: dict[str, float] = {}
    year_built_totals: dict[str, float] = {}
    stories_totals: dict[str, float] = {}
    coastal_totals: dict[str, float] = {}
    status_totals: dict[str, float] = {}

    from app.exposure.attribute_filter import (
        AttributeFilters,
        matched_location_count,
        matched_tiv_m,
        programme_attribute_result,
    )

    attr_filters = AttributeFilters(
        occupancies=occupancies,
        constructions=constructions,
        year_built=year_built,
        stories=stories,
        coastal_bands=coastal_bands,
    )
    excluded_programme_count = 0
    excluded_tiv_m = 0.0
    demo_tiv_m = 0.0
    real_tiv_m = 0.0
    locations_provided = True
    available_segments: dict[str, float] = {}
    available_construction: dict[str, float] = {}
    available_year: dict[str, float] = {}
    available_stories: dict[str, float] = {}
    available_coast: dict[str, float] = {}

    for c in filtered:
        prior = by_id.get(c.prior_contract_id) if c.prior_contract_id else None
        edm_override, job_id = linked_map.get(c.programme_id, (None, None))
        detail = build_client_exposure_detail(
            c,
            prior_contract=prior,
            linked_edm_override=edm_override,
            linked_job_id=job_id,
        )
        # Per-programme max across perils at geography grain
        prog_geo_max: dict[str, ExposureGeoRow] = {}
        for g in detail.geographies:
            if expanded_perils and g.peril not in expanded_perils:
                continue
            if rp_u and rp_u != "ALL" and not region_peril_covers(g.region_peril, [rp_u]):
                continue
            if not geo_matches_region_set(g, region_set):
                continue
            row_tiv = matched_tiv_m(g, attr_filters)
            if not attr_filters.enabled:
                rp_totals[g.region_peril] = rp_totals.get(g.region_peril, 0.0) + g.tiv_m
                peril_totals[g.peril] = peril_totals.get(g.peril, 0.0) + g.tiv_m
            elif row_tiv > 0:
                rp_totals[g.region_peril] = rp_totals.get(g.region_peril, 0.0) + row_tiv
                peril_totals[g.peril] = peril_totals.get(g.peril, 0.0) + row_tiv
            prev = prog_geo_max.get(g.geography_id)
            if prev is None or g.tiv_m > prev.tiv_m:
                prog_geo_max[g.geography_id] = g

        # A deal with no stored location rows stays in the unfiltered book.
        # Its value is zero and its location count is not provided. Dropping it
        # made the programme count disagree with the status tally.
        full_tiv = sum(g.tiv_m for g in prog_geo_max.values())
        open_facts = programme_attribute_result(list(prog_geo_max.values()), AttributeFilters(), full_tiv_m=full_tiv)
        for key, bucket in (
            ("occupancy", available_segments),
            ("construction", available_construction),
            ("yearBuilt", available_year),
            ("stories", available_stories),
            ("coastalBand", available_coast),
        ):
            for label, tiv in open_facts.mixes.get(key, {}).items():
                bucket[label] = bucket.get(label, 0.0) + tiv
        facts = programme_attribute_result(list(prog_geo_max.values()), attr_filters, full_tiv_m=full_tiv)
        matched_total = sum(matched_tiv_m(g, attr_filters) for g in prog_geo_max.values())
        if facts.excluded or (attr_filters.enabled and matched_total <= 0):
            excluded_programme_count += 1
            excluded_tiv_m += full_tiv
            continue

        clients.append(ExposureClientSummary(**detail.model_dump(exclude={"geographies", "yoy_geographies", "construction_mix", "year_built_mix", "stories_mix", "distance_to_coast_mix", "layers", "attribute_slices"})))
        prog_scoped_tiv = sum(matched_tiv_m(g, attr_filters) for g in prog_geo_max.values())
        status_totals[c.status.value] = status_totals.get(c.status.value, 0.0) + prog_scoped_tiv
        if detail.demo_data:
            demo_tiv_m += prog_scoped_tiv
        else:
            real_tiv_m += prog_scoped_tiv
        if not detail.location_count_provided:
            locations_provided = False

        for gid, g in prog_geo_max.items():
            g_tiv = matched_tiv_m(g, attr_filters)
            if attr_filters.enabled and g_tiv <= 0:
                continue
            g_locs = matched_location_count(g, attr_filters)
            if g.coastal_band:
                coastal_totals[g.coastal_band] = coastal_totals.get(g.coastal_band, 0.0) + g_tiv
            slot = geo_accum.get(gid)
            if slot is None:
                slot = {
                    "geographyId": gid,
                    "name": g.name,
                    "country": g.country,
                    "region": g.region,
                    "lat": g.lat,
                    "lon": g.lon,
                    "tivM": 0.0,
                    "locationCount": 0,
                    "programmeCount": 0,
                    "perils": set(),
                    "cedents": set(),
                    "industryTivM": g.industry_tiv_m,
                }
                geo_accum[gid] = slot
            slot["tivM"] += g_tiv
            if g_locs is not None:
                slot["locationCount"] += g_locs
            slot["locationCountProvided"] = bool(slot.get("locationCountProvided", True) and g_locs is not None)
            slot["programmeCount"] += 1
            slot["perils"].add(g.peril)
            slot["cedents"].add(c.cedent_name)

        for key, bucket in (
            ("occupancy", segment_totals),
            ("construction", construction_totals),
            ("yearBuilt", year_built_totals),
            ("stories", stories_totals),
            ("coastalBand", coastal_totals),
        ):
            for label, tiv in facts.mixes.get(key, {}).items():
                bucket[label] = bucket.get(label, 0.0) + tiv

    total_tiv_m = round(sum(slot["tivM"] for slot in geo_accum.values()), 2)
    total_locations = sum(slot["locationCount"] for slot in geo_accum.values())

    map_features = []
    for slot in sorted(geo_accum.values(), key=lambda x: -x["tivM"]):
        slot_tiv = round(slot["tivM"], 2)
        share = round((slot["tivM"] / total_tiv_m) * 100.0, 2) if total_tiv_m > 0 else 0.0
        ind_tiv = slot.get("industryTivM")
        mkt_share = round((slot["tivM"] / ind_tiv) * 100.0, 4) if (ind_tiv and ind_tiv > 0) else None
        map_features.append(
            {
                "geographyId": slot["geographyId"],
                "name": slot["name"],
                "country": slot["country"],
                "region": slot["region"],
                "lat": slot["lat"],
                "lon": slot["lon"],
                "tivM": slot_tiv,
                "shareOfPortfolioPct": share,
                "locationCount": slot["locationCount"] if slot.get("locationCountProvided", True) else None,
                "locationCountProvided": bool(slot.get("locationCountProvided", True)),
                "programmeCount": slot["programmeCount"],
                "perils": sorted(slot["perils"]),
                "topCedents": sorted(slot["cedents"])[:5],
                "industryTivM": ind_tiv,
                "clientMarketSharePct": mkt_share,
            }
        )

    def _round_sorted(d: dict[str, float]) -> dict[str, float]:
        return {k: round(v, 2) for k, v in sorted(d.items(), key=lambda kv: -kv[1])}

    seed = _demo_seed_wire()
    if seed["running"]:
        # A partial book is not the book. The screen shows the loading line instead.
        map_features = []
        total_tiv_m = 0.0
        total_locations = 0
    return {
        "currency": "USD",
        "programmeCount": len(clients),
        "cedentCount": len({c.cedent_name for c in clients}),
        "totalTivM": total_tiv_m,
        "totalLocations": total_locations if locations_provided else None,
        "locationsProvided": locations_provided,
        "demoTivM": round(demo_tiv_m, 2),
        "realTivM": round(real_tiv_m, 2),
        "demoProgrammeCount": sum(1 for c in clients if c.demo_data),
        "demoSeed": _demo_seed_wire(),
        "attributeExclusion": {
            "excludedProgrammeCount": excluded_programme_count,
            "excludedTivM": round(excluded_tiv_m, 2),
        },
        "availableByOccupancyM": {k: round(v, 2) for k, v in sorted(available_segments.items())},
        "availableByConstructionM": {k: round(v, 2) for k, v in sorted(available_construction.items())},
        "availableByYearBuiltM": {k: round(v, 2) for k, v in sorted(available_year.items())},
        "availableByStoriesM": {k: round(v, 2) for k, v in sorted(available_stories.items())},
        "availableByCoastalBandM": {k: round(v, 2) for k, v in sorted(available_coast.items())},
        "byRegionPerilM": _round_sorted(rp_totals),
        "byPerilM": _round_sorted(peril_totals),
        "bySegmentM": {k: round(v, 2) for k, v in segment_totals.items()},
        "byOccupancyM": _round_sorted(segment_totals),
        "byConstructionM": _round_sorted(construction_totals),
        "byYearBuiltM": _round_sorted(year_built_totals),
        "byStoriesM": _round_sorted(stories_totals),
        "byCoastalBandM": _round_sorted(coastal_totals),
        "byStatusM": _round_sorted(status_totals),
        "availableStatuses": sorted(status_counts.keys()),
        "statusCounts": status_counts,
        "availablePerils": sorted(avail_perils),
        "availableRegions": sorted(avail_regions),
        "availableOffices": sorted(avail_offices),
        "availableCedents": sorted(avail_cedents),
        "mapFeatures": map_features,
        "clients": [c.model_dump(by_alias=True) for c in clients],
    }


def _match_geography_rows(
    geographies: list[ExposureGeoRow],
    gid_u: str,
    is_state_id: bool,
    *,
    peril_set: set[str] | None = None,
    region_set: set[str] | None = None,
    coast_set: set[str] | None = None,
) -> tuple[dict[str, ExposureGeoRow], set[str], str]:
    """Filter geographies for a clicked state/county/zone and deduplicate max-across-perils."""
    matched_by_geo: dict[str, ExposureGeoRow] = {}
    matched_perils: set[str] = set()
    area_name = gid_u
    for g in geographies:
        from app.exposure.edm_schema import expand_peril_filter

        if expand_peril_filter(peril_set) and g.peril not in expand_peril_filter(peril_set):
            continue
        if not geo_matches_region_set(g, region_set):
            continue
        if coast_set and g.coastal_band.lower() not in coast_set:
            continue
        g_id_u = g.geography_id.upper()
        g_reg_u = g.region.upper()
        hit = (
            g_id_u == gid_u
            or (is_state_id and (g_reg_u == gid_u or g_id_u.startswith(gid_u + "-")))
            or (not is_state_id and g_reg_u == gid_u)
        )
        if not hit:
            continue
        if not is_state_id:
            area_name = g.name
        matched_perils.add(g.peril)
        prev = matched_by_geo.get(g.geography_id)
        if prev is None or g.tiv_m > prev.tiv_m:
            matched_by_geo[g.geography_id] = g
    return matched_by_geo, matched_perils, area_name


_URBAN_COASTAL_COUNTIES: frozenset[str] = frozenset(
    {
        "US-FL-12086",  # Miami-Dade
        "US-FL-12011",  # Broward
        "US-NY-36061",  # New York / Manhattan
        "US-MA-25025",  # Suffolk / Boston
        "US-TX-48201",  # Harris / Houston
        "US-CA-06037",  # Los Angeles
        "US-CA-06075",  # San Francisco
        "US-WA-53033",  # King / Seattle
        "US-IL-17031",  # Cook / Chicago
        "US-SC-45019",  # Charleston
        "EU-UK-LN",
        "JP-13",
        "JP-27",
    }
)


def _geo_raw_attribute_multiplier(dim: str, geo: ExposureGeoRow, category: str) -> float:
    """Deterministic, geography-specific tilt reflecting county location characteristics."""
    gid = geo.geography_id.upper()
    band = (geo.coastal_band or "").lower()
    is_coastal = band.startswith("a=>") or band.startswith("b=>") or band.startswith("c=>")
    is_inland = band.startswith("f=>") or band.startswith("g=>")
    is_urban = gid in _URBAN_COASTAL_COUNTIES
    is_fl = geo.region.upper() == "US-FL"
    is_ne = geo.region.upper() in {"US-NY", "US-MA", "US-NJ", "US-CT"}

    tilt = 1.0
    if dim == "construction":
        if category == "Wood":
            if is_urban:
                tilt *= 0.68
            elif is_inland:
                tilt *= 1.24
            if is_coastal:
                tilt *= 0.85
        elif category == "Masonry":
            if is_fl or is_coastal:
                tilt *= 1.28
        elif category == "Reinforced Concrete":
            if is_urban:
                tilt *= 1.38
            if is_coastal:
                tilt *= 1.18
            elif is_inland:
                tilt *= 0.80
        elif category == "Steel":
            if is_urban:
                tilt *= 1.42
            elif is_inland:
                tilt *= 0.78
    elif dim == "occupancy":
        if category == "COMMERCIAL":
            if is_urban:
                tilt *= 1.35
            elif is_inland:
                tilt *= 0.85
        elif category == "RESIDENTIAL":
            if is_urban:
                tilt *= 0.80
            elif is_inland:
                tilt *= 1.16
        elif category == "INDUSTRIAL":
            if is_inland:
                tilt *= 1.15
    elif dim == "year_built":
        if category == "Pre-1970":
            if is_ne:
                tilt *= 1.45
            elif is_fl:
                tilt *= 0.72
        elif category in {"1995–2009", "2010+"}:
            if is_fl or is_coastal:
                tilt *= 1.22
            elif is_ne:
                tilt *= 0.78
    elif dim == "stories":
        if category == "8+ Stories":
            if is_urban:
                tilt *= 1.65
            elif is_inland:
                tilt *= 0.65
        elif category == "4–7 Stories":
            if is_urban or is_coastal:
                tilt *= 1.22
            elif is_inland:
                tilt *= 0.82
        elif category == "1–3 Stories":
            if is_urban:
                tilt *= 0.76
            elif is_inland:
                tilt *= 1.18

    # Deterministic per-county jitter (±18%) so sibling counties in the same state remain distinct
    jitter = 0.82 + 0.36 * _deterministic_unit(f"geo-attr:{dim}:{gid}:{category}")
    return max(0.05, tilt * jitter)


def _calibrated_geo_weights(
    max_row_by_geo: dict[str, ExposureGeoRow],
    base_weights: dict[str, float],
    dim: str,
) -> dict[str, dict[str, float]]:
    """Compute per-geography normalized weights calibrated via IPF so the TIV-weighted sum equals base_weights."""
    cats = list(base_weights.keys())
    if not max_row_by_geo or not cats:
        return {}
    w_sum = sum(base_weights.values()) or 1.0
    norm_base = {k: base_weights[k] / w_sum for k in cats}
    gids = list(max_row_by_geo.keys())
    if len(gids) == 1:
        return {gids[0]: dict(norm_base)}

    tivs = [max(0.0, float(max_row_by_geo[gid].tiv_m)) for gid in gids]
    total_tiv = sum(tivs)
    if total_tiv <= 0.0:
        return {gid: dict(norm_base) for gid in gids}

    target_cols = [total_tiv * norm_base[k] for k in cats]
    # Matrix M[i][j] = TIV in county i for category j
    mat: list[list[float]] = []
    for i, gid in enumerate(gids):
        geo = max_row_by_geo[gid]
        t_i = tivs[i]
        row = [
            t_i * norm_base[k] * _geo_raw_attribute_multiplier(dim, geo, k) if norm_base[k] > 0 else 0.0
            for k in cats
        ]
        mat.append(row)

    # Iterative Proportional Fitting (raking): preserves county-level tilts while reconciling exact totals
    n_rows = len(gids)
    n_cols = len(cats)
    for _ in range(8):
        # Row normalization -> each county sums to tivs[i]
        for i in range(n_rows):
            r_sum = sum(mat[i])
            if r_sum > 0.0:
                scale = tivs[i] / r_sum
                for j in range(n_cols):
                    mat[i][j] *= scale
        # Column normalization -> each category sums to total_tiv * norm_base[k]
        for j in range(n_cols):
            c_sum = sum(mat[i][j] for i in range(n_rows))
            if c_sum > 0.0:
                scale = target_cols[j] / c_sum
                for i in range(n_rows):
                    mat[i][j] *= scale

    # Final row normalization so every county's weights sum strictly to 1.0
    out: dict[str, dict[str, float]] = {}
    for i, gid in enumerate(gids):
        r_sum = sum(mat[i])
        if r_sum > 0.0:
            out[gid] = {cats[j]: mat[i][j] / r_sum for j in range(n_cols)}
        else:
            out[gid] = dict(norm_base)
    return out


def _max_rows_by_geo(geographies: list[ExposureGeoRow]) -> dict[str, ExposureGeoRow]:
    out: dict[str, ExposureGeoRow] = {}
    for g in geographies:
        prev = out.get(g.geography_id)
        if prev is None or g.tiv_m > prev.tiv_m:
            out[g.geography_id] = g
    return out


def _accumulate_geo_attribute_mixes(
    contract: ContractFull,
    all_max_by_geo: dict[str, ExposureGeoRow],
    matched_by_geo: dict[str, ExposureGeoRow],
    attr_scale: float,
    *,
    occ_set: set[str] | None,
    const_set: set[str] | None,
    yb_set: set[str] | None,
    st_set: set[str] | None,
    occ_totals: dict[str, float],
    const_totals: dict[str, float],
    yb_totals: dict[str, float],
    stories_totals: dict[str, float],
) -> None:
    """Roll up county-calibrated occupancy, construction, property age, and stories mixes over matched geographies."""
    if attr_scale <= 0.0 or not matched_by_geo:
        return

    occ_by_geo = _calibrated_geo_weights(all_max_by_geo, _segment_weights_for_contract(contract), "occupancy")
    const_by_geo = _calibrated_geo_weights(all_max_by_geo, _construction_weights_for_contract(contract), "construction")
    yb_by_geo = _calibrated_geo_weights(all_max_by_geo, _year_built_weights_for_contract(contract), "year_built")
    st_by_geo = _calibrated_geo_weights(all_max_by_geo, _stories_weights_for_contract(contract), "stories")

    for gid, g in matched_by_geo.items():
        g_tiv = g.tiv_m * attr_scale

        sw = occ_by_geo.get(gid) or _segment_weights_for_contract(contract)
        sw_s = sum(v for k, v in sw.items() if not occ_set or k.upper() in occ_set) or 1.0
        for k, v in sw.items():
            if not occ_set or k.upper() in occ_set:
                occ_totals[k] = occ_totals.get(k, 0.0) + g_tiv * (v / sw_s)

        cw = const_by_geo.get(gid) or _construction_weights_for_contract(contract)
        cw_s = sum(v for k, v in cw.items() if not const_set or k.lower() in const_set) or 1.0
        for k, v in cw.items():
            if not const_set or k.lower() in const_set:
                const_totals[k] = const_totals.get(k, 0.0) + g_tiv * (v / cw_s)

        yw = yb_by_geo.get(gid) or _year_built_weights_for_contract(contract)
        yw_s = sum(v for k, v in yw.items() if not yb_set or k.lower() in yb_set) or 1.0
        for k, v in yw.items():
            if not yb_set or k.lower() in yb_set:
                yb_totals[k] = yb_totals.get(k, 0.0) + g_tiv * (v / yw_s)

        stw = st_by_geo.get(gid) or _stories_weights_for_contract(contract)
        stw_s = sum(v for k, v in stw.items() if not st_set or k.lower() in st_set) or 1.0
        for k, v in stw.items():
            if not st_set or k.lower() in st_set:
                stories_totals[k] = stories_totals.get(k, 0.0) + g_tiv * (v / stw_s)


def _round_sorted_mix(d: dict[str, float]) -> dict[str, float]:
    return {k: round(v, 2) for k, v in sorted(d.items(), key=lambda kv: -kv[1])}


def build_programme_geography_detail(
    contract: ContractFull,
    geography_id: str,
    *,
    prior_contract: ContractFull | None = None,
    linked_edm_override: str | None = None,
    linked_job_id: str | None = None,
    perils: set[str] | None = None,
    regions: set[str] | None = None,
    occupancies: set[str] | None = None,
    constructions: set[str] | None = None,
    year_built: set[str] | None = None,
    stories: set[str] | None = None,
    coastal_bands: set[str] | None = None,
) -> dict[str, Any]:
    """Return geography-scoped TIV, locations, and all 5 attribute mixes for a single programme."""
    gid_u = geography_id.strip().upper()
    is_state_id = len(gid_u) == 5 and gid_u.startswith("US-") and gid_u[3:].isalpha()
    level = "state" if is_state_id else ("county" if gid_u.startswith("US-") and len(gid_u) > 5 else "zone")

    from app.exposure.attribute_filter import (
        AttributeFilters,
        matched_location_count,
        matched_tiv_m,
        programme_attribute_result,
    )

    attr_filters = AttributeFilters(
        occupancies=occupancies,
        constructions=constructions,
        year_built=year_built,
        stories=stories,
        coastal_bands=coastal_bands,
    )
    peril_set = {p.upper() for p in perils} if perils else None
    region_set = {r.upper() for r in regions} if regions else None

    detail = build_client_exposure_detail(
        contract,
        prior_contract=prior_contract,
        linked_edm_override=linked_edm_override,
        linked_job_id=linked_job_id,
    )

    scope_by_geo: dict[str, ExposureGeoRow] = {}
    for g in detail.geographies:
        from app.exposure.edm_schema import expand_peril_filter

        if expand_peril_filter(peril_set) and g.peril not in expand_peril_filter(peril_set):
            continue
        if not geo_matches_region_set(g, region_set):
            continue
        prev = scope_by_geo.get(g.geography_id)
        # Same peril row as the map: the largest full county value, then the filter.
        if prev is None or g.tiv_m > prev.tiv_m:
            scope_by_geo[g.geography_id] = g
    scope_facts = programme_attribute_result(list(scope_by_geo.values()), attr_filters, full_tiv_m=sum(g.tiv_m for g in scope_by_geo.values()))
    scope_tiv_raw = 0.0 if scope_facts.excluded else sum(matched_tiv_m(g, attr_filters) for g in scope_by_geo.values())

    matched_by_geo, matched_perils, area_name = _match_geography_rows(
        detail.geographies,
        gid_u,
        is_state_id,
        peril_set=peril_set,
        region_set=region_set,
        coast_set=None,
    )

    area_facts = programme_attribute_result(
        list(matched_by_geo.values()),
        attr_filters,
        full_tiv_m=sum(g.tiv_m for g in matched_by_geo.values()),
    )
    area_tiv_raw = 0.0 if area_facts.excluded else sum(matched_tiv_m(g, attr_filters) for g in matched_by_geo.values())
    loc_parts = [matched_location_count(g, attr_filters) for g in matched_by_geo.values()]
    locs_known = all(part is not None for part in loc_parts)
    area_locs = sum(part or 0 for part in loc_parts) if locs_known else None
    industry_vals = [g.industry_tiv_m for g in matched_by_geo.values() if g.industry_tiv_m is not None and not area_facts.excluded]
    occ_totals = {} if area_facts.excluded else dict(area_facts.mixes.get("occupancy", {}))
    const_totals = {} if area_facts.excluded else dict(area_facts.mixes.get("construction", {}))
    yb_totals = {} if area_facts.excluded else dict(area_facts.mixes.get("yearBuilt", {}))
    stories_totals = {} if area_facts.excluded else dict(area_facts.mixes.get("stories", {}))
    coastal_totals = {} if area_facts.excluded else dict(area_facts.mixes.get("coastalBand", {}))

    area_industry_tiv_m = round(sum(industry_vals), 2) if industry_vals else None
    client_mkt_share = (
        round((area_tiv_raw / area_industry_tiv_m) * 100.0, 4)
        if (area_industry_tiv_m and area_industry_tiv_m > 0)
        else None
    )

    return {
        "programmeId": contract.programme_id,
        "geographyId": gid_u,
        "name": area_name,
        "level": level,
        "currency": contract.currency,
        "totalTivM": round(area_tiv_raw, 2),
        "locationCount": area_locs,
        "locationCountProvided": locs_known and not area_facts.excluded,
        "demoData": detail.demo_data,
        "excluded": area_facts.excluded,
        "shareOfScopePct": round((area_tiv_raw / scope_tiv_raw) * 100.0, 2) if scope_tiv_raw > 0 else 0.0,
        "industryTivM": area_industry_tiv_m,
        "clientMarketSharePct": client_mkt_share,
        "perils": sorted(matched_perils),
        "byOccupancyM": _round_sorted_mix(occ_totals),
        "byConstructionM": _round_sorted_mix(const_totals),
        "byYearBuiltM": _round_sorted_mix(yb_totals),
        "byStoriesM": _round_sorted_mix(stories_totals),
        "byCoastalBandM": _round_sorted_mix(coastal_totals),
    }


def build_portfolio_geography_detail(
    contracts: list[ContractFull],
    geography_id: str,
    *,
    statuses: set[str] | None = None,
    perils: set[str] | None = None,
    regions: set[str] | None = None,
    offices: set[str] | None = None,
    cedents: set[str] | None = None,
    search: str | None = None,
    occupancies: set[str] | None = None,
    constructions: set[str] | None = None,
    year_built: set[str] | None = None,
    stories: set[str] | None = None,
    coastal_bands: set[str] | None = None,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Return every programme with exposure in a clicked state, county, or zone + attribute breakdowns."""
    gid_u = geography_id.strip().upper()
    is_state_id = len(gid_u) == 5 and gid_u.startswith("US-") and gid_u[3:].isalpha()
    level = "state" if is_state_id else ("county" if gid_u.startswith("US-") and len(gid_u) > 5 else "zone")

    rollup = build_portfolio_exposure_rollup(
        contracts,
        statuses=statuses,
        perils=perils,
        regions=regions,
        offices=offices,
        cedents=cedents,
        search=search,
        occupancies=occupancies,
        constructions=constructions,
        year_built=year_built,
        stories=stories,
        coastal_bands=coastal_bands,
        linked_edm_by_prog=linked_edm_by_prog,
    )
    book_total_tiv = float(rollup.get("totalTivM") or 0.0)

    by_id = {c.programme_id: c for c in contracts}
    linked_map = linked_edm_by_prog or {}
    occ_set = {x.upper() for x in occupancies} if occupancies else None
    const_set = {x.lower() for x in constructions} if constructions else None
    yb_set = {x.lower() for x in year_built} if year_built else None
    st_set = {x.lower() for x in stories} if stories else None
    coast_set = {x.lower() for x in coastal_bands} if coastal_bands else None
    peril_set = {p.upper() for p in perils} if perils else None
    region_set = {r.upper() for r in regions} if regions else None

    from app.exposure.attribute_filter import (
        AttributeFilters,
        matched_location_count,
        matched_tiv_m,
        programme_attribute_result,
    )

    attr_filters = AttributeFilters(
        occupancies=occupancies,
        constructions=constructions,
        year_built=year_built,
        stories=stories,
        coastal_bands=coastal_bands,
    )
    scoped_ids = {c["programmeId"] for c in rollup.get("clients", [])}
    area_name = gid_u
    total_area_tiv = 0.0
    total_area_locs = 0
    locations_known = True
    occ_totals: dict[str, float] = {}
    const_totals: dict[str, float] = {}
    yb_totals: dict[str, float] = {}
    stories_totals: dict[str, float] = {}
    coastal_totals: dict[str, float] = {}
    industry_tiv_by_geo: dict[str, float] = {}
    prog_rows: list[dict[str, Any]] = []

    for pid in scoped_ids:
        c = by_id.get(pid)
        if not c:
            continue
        prior = by_id.get(c.prior_contract_id) if c.prior_contract_id else None
        edm_ov, job_id = linked_map.get(c.programme_id, (None, None))
        detail = build_client_exposure_detail(c, prior_contract=prior, linked_edm_override=edm_ov, linked_job_id=job_id)

        matched_by_geo, matched_perils, matched_name = _match_geography_rows(
            detail.geographies,
            gid_u,
            is_state_id,
            peril_set=peril_set,
            region_set=region_set,
            coast_set=None,
        )
        if not matched_by_geo:
            continue
        facts = programme_attribute_result(
            list(matched_by_geo.values()),
            attr_filters,
            full_tiv_m=sum(g.tiv_m for g in matched_by_geo.values()),
        )
        if facts.excluded:
            continue
        if not is_state_id:
            area_name = matched_name

        p_tiv_raw = sum(matched_tiv_m(g, attr_filters) for g in matched_by_geo.values())
        if attr_filters.enabled and p_tiv_raw <= 0:
            continue
        p_tiv = round(p_tiv_raw, 2)
        loc_parts = [matched_location_count(g, attr_filters) for g in matched_by_geo.values()]
        if any(part is None for part in loc_parts):
            locations_known = False
            p_locs = None
        else:
            p_locs = sum(part or 0 for part in loc_parts)
            total_area_locs += p_locs or 0
        total_area_tiv += p_tiv_raw

        for g in matched_by_geo.values():
            if g.industry_tiv_m is not None and g.geography_id not in industry_tiv_by_geo:
                industry_tiv_by_geo[g.geography_id] = g.industry_tiv_m

        for label, tiv in facts.mixes.get("occupancy", {}).items():
            occ_totals[label] = occ_totals.get(label, 0.0) + tiv
        for label, tiv in facts.mixes.get("construction", {}).items():
            const_totals[label] = const_totals.get(label, 0.0) + tiv
        for label, tiv in facts.mixes.get("yearBuilt", {}).items():
            yb_totals[label] = yb_totals.get(label, 0.0) + tiv
        for label, tiv in facts.mixes.get("stories", {}).items():
            stories_totals[label] = stories_totals.get(label, 0.0) + tiv
        for label, tiv in facts.mixes.get("coastalBand", {}).items():
            coastal_totals[label] = coastal_totals.get(label, 0.0) + tiv

        prog_rows.append(
            {
                "programmeId": c.programme_id,
                "cedentName": c.cedent_name,
                "programmeName": c.programme_name,
                "treatyYear": c.treaty_year,
                "office": c.office,
                "status": c.status.value,
                "structure": c.structure.value,
                "currency": c.currency,
                "tivM": p_tiv,
                "_tivRaw": p_tiv_raw,
                "locationCount": p_locs,
                "demoData": detail.demo_data,
                "perils": sorted(matched_perils),
                "limitM": round(float(c.limit or 0.0), 2),
                "attachmentM": round(float(c.attachment or 0.0), 2),
                "signedLine": round(float(c.signed_line or 0.0), 4),
            }
        )

    total_area_tiv_rounded = round(total_area_tiv, 2)
    prog_rows.sort(key=lambda r: -r["_tivRaw"])
    for r in prog_rows:
        raw_v = r.pop("_tivRaw")
        r["shareOfAreaPct"] = round((raw_v / total_area_tiv) * 100.0, 2) if total_area_tiv > 0 else 0.0

    area_industry_tiv_m = round(sum(industry_tiv_by_geo.values()), 2) if industry_tiv_by_geo else None
    client_mkt_share = (
        round((total_area_tiv / area_industry_tiv_m) * 100.0, 4)
        if (area_industry_tiv_m and area_industry_tiv_m > 0)
        else None
    )

    return {
        "geographyId": gid_u,
        "name": area_name,
        "level": level,
        "currency": "USD",
        "totalTivM": total_area_tiv_rounded,
        "locationCount": total_area_locs if locations_known else None,
        "locationCountProvided": locations_known,
        "programmeCount": len(prog_rows),
        "shareOfBookPct": round((total_area_tiv / book_total_tiv) * 100.0, 2) if book_total_tiv > 0 else 0.0,
        "industryTivM": area_industry_tiv_m,
        "clientMarketSharePct": client_mkt_share,
        "programmes": prog_rows,
        "byOccupancyM": _round_sorted_mix(occ_totals),
        "byConstructionM": _round_sorted_mix(const_totals),
        "byYearBuiltM": _round_sorted_mix(yb_totals),
        "byStoriesM": _round_sorted_mix(stories_totals),
        "byCoastalBandM": _round_sorted_mix(coastal_totals),
    }
