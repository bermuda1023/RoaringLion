"""Filter exposure by attributes that were actually stored.

A deal with no values for a filtered attribute is left out. The caller reports
how many deals and how much insured value that removes. Matching value is the
sum of the county slices that carry the selected labels. It is never a formula
share of the whole deal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

def _occupancy_token(label: str) -> str:
    """AUTO and Automobile are the same occupancy."""
    token = label.strip().upper()
    if token in {"AUTO", "AUTOMOBILE"}:
        return "AUTOMOBILE"
    return token


DIMENSIONS = (
    ("occupancy", "occupancy"),
    ("construction", "construction"),
    ("year_built", "yearBuilt"),
    ("stories", "stories"),
    ("coastal", "coastalBand"),
)


@dataclass
class AttributeFilters:
    occupancies: set[str] | None = None
    constructions: set[str] | None = None
    year_built: set[str] | None = None
    stories: set[str] | None = None
    coastal_bands: set[str] | None = None

    def active(self) -> list[tuple[str, str, set[str]]]:
        selected = {
            "occupancy": {_occupancy_token(x) for x in self.occupancies} if self.occupancies else None,
            "construction": {x.lower() for x in self.constructions} if self.constructions else None,
            "year_built": {x.lower() for x in self.year_built} if self.year_built else None,
            "stories": {x.lower() for x in self.stories} if self.stories else None,
            "coastal": {x.lower() for x in self.coastal_bands} if self.coastal_bands else None,
        }
        out: list[tuple[str, str, set[str]]] = []
        for key, field_name in DIMENSIONS:
            chosen = selected[key]
            if chosen:
                out.append((key, field_name, chosen))
        return out

    @property
    def enabled(self) -> bool:
        return bool(self.active())


@dataclass
class ProgrammeAttributeResult:
    excluded: bool = False
    missing_dimensions: list[str] = field(default_factory=list)
    full_tiv_m: float = 0.0
    mixes: dict[str, dict[str, float]] = field(default_factory=dict)
    provided_tiv_m: dict[str, float] = field(default_factory=dict)


def _slices(geo: Any) -> list[dict[str, Any]]:
    raw = getattr(geo, "attribute_slices", None) or []
    return [row for row in raw if isinstance(row, dict)]


def _matches(row: dict[str, Any], active: list[tuple[str, str, set[str]]]) -> bool:
    for _key, field_name, chosen in active:
        label = row.get(field_name)
        if not label:
            return False
        token = _occupancy_token(str(label)) if field_name == "occupancy" else str(label).lower()
        if token not in chosen:
            return False
    return True


def programme_attribute_result(geos: list[Any], filters: AttributeFilters, *, full_tiv_m: float) -> ProgrammeAttributeResult:
    """Decide whether a deal stays in a filtered result, and collect its mixes."""
    active = filters.active()
    all_slices: list[dict[str, Any]] = []
    for geo in geos:
        all_slices.extend(_slices(geo))
    missing: list[str] = []
    for key, field_name, _chosen in active:
        if not any(row.get(field_name) for row in all_slices):
            missing.append(key)
    if missing:
        return ProgrammeAttributeResult(excluded=True, missing_dimensions=missing, full_tiv_m=full_tiv_m)

    mixes: dict[str, dict[str, float]] = {field_name: {} for _key, field_name in DIMENSIONS}
    provided = {field_name: 0.0 for _key, field_name in DIMENSIONS}
    seen_geo: set[int] = set()
    for geo in geos:
        gid = id(geo)
        if gid in seen_geo:
            continue
        seen_geo.add(gid)
        for row in _slices(geo):
            tiv = float(row.get("tivM") or 0.0)
            if active and not _matches(row, active):
                continue
            for _key, field_name in DIMENSIONS:
                label = row.get(field_name)
                if not label:
                    continue
                mixes[field_name][str(label)] = mixes[field_name].get(str(label), 0.0) + tiv
                provided[field_name] += tiv
    return ProgrammeAttributeResult(
        excluded=False,
        full_tiv_m=full_tiv_m,
        mixes=mixes,
        provided_tiv_m=provided,
    )


def matched_tiv_m(geo: Any, filters: AttributeFilters) -> float:
    """Insured value on this county that matches the filter. Unfiltered returns the county value."""
    if not filters.enabled:
        return float(getattr(geo, "tiv_m", 0.0) or 0.0)
    total = 0.0
    active = filters.active()
    for row in _slices(geo):
        if _matches(row, active):
            total += float(row.get("tivM") or 0.0)
    return total


def matched_location_count(geo: Any, filters: AttributeFilters) -> int | None:
    if not getattr(geo, "location_count_provided", True):
        return None
    if not filters.enabled:
        return int(getattr(geo, "location_count", 0) or 0)
    total = 0
    active = filters.active()
    for row in _slices(geo):
        if _matches(row, active):
            total += int(row.get("locationCount") or 0)
    return total
