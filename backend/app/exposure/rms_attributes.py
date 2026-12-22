"""RMS and AIR location attributes, read at ingest and stored as county slices.

Field names are the RiskLink location columns and the AIR CEDE names cedents
actually send. A code that is not in the published list stays unknown. A blank
field is not provided. Nothing here invents a mix for a programme.
"""

from __future__ import annotations

from typing import Any

# RiskLink loc table, and the AIR CEDE / SOV names that carry the same facts.
YEAR_ALIASES = ("YEARBUILT", "YearBuilt", "YEAR_BUILT", "year_built", "yearBuilt")
STORIES_ALIASES = ("NUMSTORIES", "NumberOfStories", "NUM_STORIES", "numstories", "stories")
CONSTR_SCHEME_ALIASES = ("CONSTRSCHEME", "ConstructionScheme", "CONSTR_SCHEME")
CONSTR_CODE_ALIASES = ("CONSTRCODE", "ConstructionCode", "AIRConstructionCode", "CONSTR_CODE")
CONSTR_TEXT_ALIASES = ("CONSTRUCTION", "Construction", "BLDGCLASS", "CONSTRUCTIONTYPE")
OCC_SCHEME_ALIASES = ("OCCSCHEME", "OccupancyScheme", "OCC_SCHEME")
OCC_CODE_ALIASES = ("OCCTYPE", "OccupancyCode", "AIROccupancyCode", "OCC_CODE", "OCCUPANCYCODE")
OCC_TEXT_ALIASES = ("OCCUPANCY", "Occupancy", "OCCUPANCYTYPE")
COAST_ALIASES = ("DISTCOAST", "DistanceToCoast", "DIST_COAST", "distanceToCoast")

# RMS construction scheme "RMS": the six classes in the RiskLink construction list.
_RMS_CONSTRUCTION = {
    "1": "Wood",
    "2": "Masonry",
    "3": "Reinforced Concrete",
    "4": "Steel",
    "5": "Light Metal",
    "6": "Mobile Home",
}

# ISO fire construction, scheme ISO or FIRE.
_ISO_CONSTRUCTION = {
    "1": "Frame",
    "2": "Joisted Masonry",
    "3": "Non-Combustible",
    "4": "Masonry Non-Combustible",
    "5": "Modified Fire Resistive",
    "6": "Fire Resistive",
}

# ATC construction classes 1–10 as published for the ATC scheme.
_ATC_CONSTRUCTION = {
    "1": "Wood Frame",
    "2": "Light Metal",
    "3": "Unreinforced Masonry",
    "4": "URM with Frame",
    "5": "Reinforced Concrete Shear Wall",
    "6": "Reinforced Concrete Moment Frame",
    "7": "Steel Frame",
    "8": "Steel Frame with URM Infill",
    "9": "Tilt-up",
    "10": "Manufactured Home",
}

# RMS occupancy scheme "ATC" / "RMS": the four classes that list uses.
# Finer ATC occupancy numbers are not in that short list, so they stay unknown.
_RMS_OCCUPANCY = {
    "1": "Residential",
    "2": "Commercial",
    "3": "Industrial",
    "4": "Automobile",
}

_CONSTRUCTION_TABLES = {
    "RMS": _RMS_CONSTRUCTION,
    "ATC": _ATC_CONSTRUCTION,
    "ISO": _ISO_CONSTRUCTION,
    "FIRE": _ISO_CONSTRUCTION,
}

_COAST_BANDS = (
    (0.0, "a=> At the Coast"),
    (0.5, "b=> 0 - 0.5 Miles from Coast"),
    (1.0, "c=> 0.5 - 1 Miles from Coast"),
    (2.0, "d=> 1.0 - 2 Miles from Coast"),
    (5.0, "e=> 2.0 - 5 Miles from Coast"),
    (10.0, "f=> 5.0 - 10 Miles from Coast"),
)


def _blank(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return text == "" or text.lower() in {"nan", "none", "null"}


def _code(value: Any) -> str:
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    return text


def year_built_label(value: Any) -> str | None:
    """Band a real year. Blank is not provided. A year outside 1800–2100 stays unknown."""
    if _blank(value):
        return None
    try:
        year = int(float(value))
    except (TypeError, ValueError):
        return f"Unknown ({value})"
    if year < 1800 or year > 2100:
        return f"Unknown ({year})"
    if year < 1970:
        return "Pre-1970"
    if year < 1995:
        return "1970–1994"
    if year < 2010:
        return "1995–2009"
    return "2010+"


def stories_label(value: Any) -> str | None:
    if _blank(value):
        return None
    try:
        stories = float(value)
    except (TypeError, ValueError):
        return f"Unknown ({value})"
    if stories <= 0 or stories > 200:
        return f"Unknown ({value})"
    if stories <= 3:
        return "1–3 Stories"
    if stories <= 7:
        return "4–7 Stories"
    return "8+ Stories"


def construction_label(scheme: Any, code: Any, text: Any) -> str | None:
    if not _blank(text):
        return str(text).strip()
    if _blank(code):
        return None
    scheme_key = "" if _blank(scheme) else str(scheme).strip().upper()
    code_key = _code(code)
    table = _CONSTRUCTION_TABLES.get(scheme_key)
    if table and code_key in table:
        return table[code_key]
    shown = f"{scheme_key} {code_key}".strip()
    return f"Unknown ({shown})"


def occupancy_label(scheme: Any, code: Any, text: Any) -> str | None:
    if not _blank(text):
        return str(text).strip()
    if _blank(code):
        return None
    scheme_key = "" if _blank(scheme) else str(scheme).strip().upper()
    code_key = _code(code)
    if scheme_key in {"RMS", "ATC"} and code_key in _RMS_OCCUPANCY:
        return _RMS_OCCUPANCY[code_key]
    shown = f"{scheme_key} {code_key}".strip()
    return f"Unknown ({shown})"


def coastal_band_from_miles(value: Any) -> str | None:
    """RMS DISTCOAST and AIR DistanceToCoast, in miles. Blank is not provided."""
    if _blank(value):
        return None
    text = str(value).strip()
    if text.startswith("a=>") or text.startswith("b=>") or "Miles from Coast" in text or text.startswith("g=>"):
        return text
    try:
        miles = float(text)
    except (TypeError, ValueError):
        return f"Unknown ({text})"
    if miles < 0 or miles >= 999:
        return f"Unknown ({text})"
    for limit, label in _COAST_BANDS:
        if miles <= limit or (limit == 0.0 and miles <= 0.0):
            if limit == 0.0:
                if miles <= 0.0:
                    return label
                continue
            return label
    return "g=> +10 Miles from Coast"


def classify_attribute_row(
    *,
    year: Any = None,
    stories: Any = None,
    constr_scheme: Any = None,
    constr_code: Any = None,
    constr_text: Any = None,
    occ_scheme: Any = None,
    occ_code: Any = None,
    occ_text: Any = None,
    dist_coast: Any = None,
) -> dict[str, str | None]:
    return {
        "yearBuilt": year_built_label(year),
        "construction": construction_label(constr_scheme, constr_code, constr_text),
        "occupancy": occupancy_label(occ_scheme, occ_code, occ_text),
        "stories": stories_label(stories),
        "coastalBand": coastal_band_from_miles(dist_coast),
    }


def slice_key(labels: dict[str, str | None]) -> tuple[str | None, str | None, str | None, str | None, str | None]:
    return (
        labels.get("yearBuilt"),
        labels.get("construction"),
        labels.get("occupancy"),
        labels.get("stories"),
        labels.get("coastalBand"),
    )


def slices_to_wire(acc: dict[tuple, list[float]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for (year, const, occ, stories, coast), (tiv, locs) in acc.items():
        if tiv <= 0 and locs <= 0:
            continue
        rows.append(
            {
                "yearBuilt": year,
                "construction": const,
                "occupancy": occ,
                "stories": stories,
                "coastalBand": coast,
                "tivM": round(float(tiv), 6),
                "locationCount": int(locs),
            }
        )
    rows.sort(key=lambda r: -float(r["tivM"]))
    return rows
