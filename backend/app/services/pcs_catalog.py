"""PCS Catastrophe Event Catalog, drop-in loader (JSON/CSV/DB hook), and AI + deterministic matcher.

Designed to stay lightweight on 2 GB RAM containers (1400 MB process cap):
- Seeded with major historical US PCS catastrophe events (1992-2025).
- Supports drop-in external dataset loading via `ROARING_LION_PCS_CATALOG_PATH` (JSON or CSV)
  or programmatic registration via `register_pcs_catalog_loader(fn)` for DB-backed datasets.
- Uses AI matching (OpenAI / Anthropic via `httpx`, zero extra SDK deps) when an API key
  is configured, with a strong deterministic fallback (date window + storm/event name fuzzy
  match + peril + state/region) so it works reliably out of the box without API keys.
"""

from __future__ import annotations

import csv
import difflib
import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from pydantic import Field

from app.models.common import CamelModel

logger = logging.getLogger(__name__)

# Strict request & LLM payload bounds for POST /api/pcs/match
MAX_PCS_MATCH_ROWS = 250
MAX_AI_ROWS_PER_REQUEST = 50
MAX_AI_PROMPT_CHARS = 12_000
AI_HIGH_CONFIDENCE_THRESHOLD = 0.85
AI_RATE_LIMIT_MAX_CALLS = int(os.getenv("ROARING_LION_PCS_AI_RATE_LIMIT", "10"))
AI_RATE_LIMIT_WINDOW_SEC = float(os.getenv("ROARING_LION_PCS_AI_RATE_WINDOW_SEC", "60"))

_ai_rate_lock = threading.Lock()
_ai_call_timestamps: deque[float] = deque()


def reset_pcs_ai_rate_limit() -> None:
    """Clear the in-memory PCS AI rate-limit window (intended for tests)."""
    with _ai_rate_lock:
        _ai_call_timestamps.clear()


def _consume_ai_rate_limit_slot(
    *,
    max_calls: int | None = None,
    window_sec: float | None = None,
) -> bool:
    """Return True and record a slot if an AI call is permitted within the sliding window."""
    limit = AI_RATE_LIMIT_MAX_CALLS if max_calls is None else max_calls
    window = AI_RATE_LIMIT_WINDOW_SEC if window_sec is None else window_sec
    if limit <= 0:
        return False
    now = time.monotonic()
    cutoff = now - max(0.0, window)
    with _ai_rate_lock:
        while _ai_call_timestamps and _ai_call_timestamps[0] <= cutoff:
            _ai_call_timestamps.popleft()
        if len(_ai_call_timestamps) >= limit:
            return False
        _ai_call_timestamps.append(now)
        return True


class PcsEventRecord(CamelModel):
    pcs_serial: str
    event_name: str
    start_date: str
    end_date: str | None = None
    year: int = Field(ge=1900, le=2100)
    peril: str
    states: list[str] = Field(default_factory=list)
    region_peril_key: str | None = None
    industry_loss_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    aliases: list[str] = Field(default_factory=list)


class PcsEventMatch(CamelModel):
    pcs_serial: str
    event_name: str
    event_date: str
    year: int = Field(ge=1900, le=2100)
    peril: str
    states: list[str] = Field(default_factory=list)
    region_peril_key: str | None = None
    industry_loss_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    match_method: Literal["AI", "DETERMINISTIC", "MANUAL"] = "DETERMINISTIC"
    rationale: str = ""
    confirmed: bool = False


class PcsMatchInputRow(CamelModel):
    row_id: str | None = Field(default=None, max_length=64)
    occurrence_date: str | None = Field(default=None, max_length=32)
    year: int | None = Field(default=None, ge=1900, le=2100)
    description: str = Field(default="", max_length=250)
    peril_cause: str | None = Field(default=None, max_length=120)
    region_peril_key: str | None = Field(default=None, max_length=64)
    state: str | None = Field(default=None, max_length=64)
    amount_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)


class PcsMatchRequest(CamelModel):
    rows: list[PcsMatchInputRow] = Field(default_factory=list, max_length=MAX_PCS_MATCH_ROWS)
    use_ai: bool = True


class PcsMatchResponse(CamelModel):
    matches: list[PcsEventMatch | None] = Field(default_factory=list)
    provider: Literal["OPENAI", "ANTHROPIC", "DETERMINISTIC"] = "DETERMINISTIC"
    catalog_size: int = 0


# ── Seeded Major Historical US PCS Catastrophe Events (1992-2025) ──
# Representative PCS serial codes and industry insured loss benchmarks ($M, nominal).
_SEEDED_PCS_EVENTS: list[dict[str, Any]] = [
    {"pcsSerial": "PCS 9244", "eventName": "Hurricane Andrew", "startDate": "1992-08-24", "endDate": "1992-08-26", "year": 1992, "peril": "Hurricane / Tropical Storm", "states": ["FL", "LA"], "regionPerilKey": "US-FL-WS", "industryLossM": 15500.0, "aliases": ["Andrew"]},
    {"pcsSerial": "PCS 9404", "eventName": "Northridge Earthquake", "startDate": "1994-01-17", "endDate": "1994-01-17", "year": 1994, "peril": "Earthquake", "states": ["CA"], "regionPerilKey": "US-CA-EQ", "industryLossM": 15300.0, "aliases": ["Northridge"]},
    {"pcsSerial": "PCS 9553", "eventName": "Hurricane Opal", "startDate": "1995-10-04", "endDate": "1995-10-05", "year": 1995, "peril": "Hurricane / Tropical Storm", "states": ["FL", "AL", "GA"], "regionPerilKey": "US-FL-WS", "industryLossM": 2100.0, "aliases": ["Opal"]},
    {"pcsSerial": "PCS 9636", "eventName": "Hurricane Fran", "startDate": "1996-09-05", "endDate": "1996-09-07", "year": 1996, "peril": "Hurricane / Tropical Storm", "states": ["NC", "VA", "SC"], "regionPerilKey": "US-SE-WS", "industryLossM": 1600.0, "aliases": ["Fran"]},
    {"pcsSerial": "PCS 9828", "eventName": "Hurricane Georges", "startDate": "1998-09-21", "endDate": "1998-09-29", "year": 1998, "peril": "Hurricane / Tropical Storm", "states": ["FL", "MS", "AL", "PR"], "regionPerilKey": "US-FL-WS", "industryLossM": 2955.0, "aliases": ["Georges"]},
    {"pcsSerial": "PCS 9933", "eventName": "Hurricane Floyd", "startDate": "1999-09-14", "endDate": "1999-09-17", "year": 1999, "peril": "Hurricane / Tropical Storm", "states": ["NC", "SC", "VA", "NJ", "NY"], "regionPerilKey": "US-SE-WS", "industryLossM": 1960.0, "aliases": ["Floyd"]},
    {"pcsSerial": "PCS 0121", "eventName": "Tropical Storm Allison", "startDate": "2001-06-05", "endDate": "2001-06-17", "year": 2001, "peril": "Flood", "states": ["TX", "LA"], "regionPerilKey": "US-TX-WS", "industryLossM": 3500.0, "aliases": ["Allison", "Houston Flood"]},
    {"pcsSerial": "PCS 0327", "eventName": "Hurricane Isabel", "startDate": "2003-09-18", "endDate": "2003-09-20", "year": 2003, "peril": "Hurricane / Tropical Storm", "states": ["NC", "VA", "MD"], "regionPerilKey": "US-SE-WS", "industryLossM": 1685.0, "aliases": ["Isabel"]},
    {"pcsSerial": "PCS 0421", "eventName": "Hurricane Charley", "startDate": "2004-08-13", "endDate": "2004-08-14", "year": 2004, "peril": "Hurricane / Tropical Storm", "states": ["FL", "SC", "NC"], "regionPerilKey": "US-FL-WS", "industryLossM": 7475.0, "aliases": ["Charley"]},
    {"pcsSerial": "PCS 0423", "eventName": "Hurricane Frances", "startDate": "2004-09-04", "endDate": "2004-09-07", "year": 2004, "peril": "Hurricane / Tropical Storm", "states": ["FL", "GA"], "regionPerilKey": "US-FL-WS", "industryLossM": 4595.0, "aliases": ["Frances"]},
    {"pcsSerial": "PCS 0424", "eventName": "Hurricane Ivan", "startDate": "2004-09-15", "endDate": "2004-09-18", "year": 2004, "peril": "Hurricane / Tropical Storm", "states": ["AL", "FL", "MS", "LA"], "regionPerilKey": "US-SE-WS", "industryLossM": 7110.0, "aliases": ["Ivan"]},
    {"pcsSerial": "PCS 0425", "eventName": "Hurricane Jeanne", "startDate": "2004-09-25", "endDate": "2004-09-27", "year": 2004, "peril": "Hurricane / Tropical Storm", "states": ["FL"], "regionPerilKey": "US-FL-WS", "industryLossM": 3655.0, "aliases": ["Jeanne"]},
    {"pcsSerial": "PCS 0535", "eventName": "Hurricane Katrina", "startDate": "2005-08-25", "endDate": "2005-08-30", "year": 2005, "peril": "Hurricane / Tropical Storm", "states": ["LA", "MS", "AL", "FL"], "regionPerilKey": "US-SE-WS", "industryLossM": 41100.0, "aliases": ["Katrina"]},
    {"pcsSerial": "PCS 0538", "eventName": "Hurricane Rita", "startDate": "2005-09-23", "endDate": "2005-09-26", "year": 2005, "peril": "Hurricane / Tropical Storm", "states": ["TX", "LA"], "regionPerilKey": "US-TX-WS", "industryLossM": 5627.0, "aliases": ["Rita"]},
    {"pcsSerial": "PCS 0541", "eventName": "Hurricane Wilma", "startDate": "2005-10-24", "endDate": "2005-10-25", "year": 2005, "peril": "Hurricane / Tropical Storm", "states": ["FL"], "regionPerilKey": "US-FL-WS", "industryLossM": 10300.0, "aliases": ["Wilma"]},
    {"pcsSerial": "PCS 0834", "eventName": "Hurricane Gustav", "startDate": "2008-09-01", "endDate": "2008-09-03", "year": 2008, "peril": "Hurricane / Tropical Storm", "states": ["LA", "MS"], "regionPerilKey": "US-SE-WS", "industryLossM": 2100.0, "aliases": ["Gustav"]},
    {"pcsSerial": "PCS 0836", "eventName": "Hurricane Ike", "startDate": "2008-09-12", "endDate": "2008-09-15", "year": 2008, "peril": "Hurricane / Tropical Storm", "states": ["TX", "LA", "OH", "IN"], "regionPerilKey": "US-TX-WS", "industryLossM": 12500.0, "aliases": ["Ike"]},
    {"pcsSerial": "PCS 1142", "eventName": "Tuscaloosa-Birmingham Tornado Outbreak", "startDate": "2011-04-25", "endDate": "2011-04-28", "year": 2011, "peril": "Severe Convective Storm", "states": ["AL", "MS", "TN", "GA"], "regionPerilKey": "US-MW-CS", "industryLossM": 7300.0, "aliases": ["Super Outbreak", "Tuscaloosa", "April 2011 Tornado"]},
    {"pcsSerial": "PCS 1146", "eventName": "Joplin Tornado & Midwest Hail", "startDate": "2011-05-21", "endDate": "2011-05-26", "year": 2011, "peril": "Severe Convective Storm", "states": ["MO", "KS", "OK", "MN"], "regionPerilKey": "US-MW-CS", "industryLossM": 6900.0, "aliases": ["Joplin"]},
    {"pcsSerial": "PCS 1157", "eventName": "Hurricane Irene", "startDate": "2011-08-26", "endDate": "2011-08-29", "year": 2011, "peril": "Hurricane / Tropical Storm", "states": ["NC", "VA", "NJ", "NY", "VT"], "regionPerilKey": "US-NE-WS", "industryLossM": 4300.0, "aliases": ["Irene"]},
    {"pcsSerial": "PCS 1290", "eventName": "Superstorm Sandy", "startDate": "2012-10-28", "endDate": "2012-10-31", "year": 2012, "peril": "Hurricane / Tropical Storm", "states": ["NJ", "NY", "CT", "PA", "MA"], "regionPerilKey": "US-NE-WS", "industryLossM": 18750.0, "aliases": ["Hurricane Sandy", "Sandy"]},
    {"pcsSerial": "PCS 1324", "eventName": "Moore Oklahoma Tornadoes", "startDate": "2013-05-18", "endDate": "2013-05-21", "year": 2013, "peril": "Severe Convective Storm", "states": ["OK", "KS", "TX"], "regionPerilKey": "US-MW-CS", "industryLossM": 2100.0, "aliases": ["Moore Tornado", "Moore"]},
    {"pcsSerial": "PCS 1656", "eventName": "Hurricane Matthew", "startDate": "2016-10-06", "endDate": "2016-10-09", "year": 2016, "peril": "Hurricane / Tropical Storm", "states": ["FL", "GA", "SC", "NC"], "regionPerilKey": "US-SE-WS", "industryLossM": 2675.0, "aliases": ["Matthew"]},
    {"pcsSerial": "PCS 1742", "eventName": "Hurricane Harvey", "startDate": "2017-08-25", "endDate": "2017-08-31", "year": 2017, "peril": "Hurricane / Tropical Storm", "states": ["TX", "LA"], "regionPerilKey": "US-TX-WS", "industryLossM": 15900.0, "aliases": ["Harvey"]},
    {"pcsSerial": "PCS 1744", "eventName": "Hurricane Irma", "startDate": "2017-09-09", "endDate": "2017-09-12", "year": 2017, "peril": "Hurricane / Tropical Storm", "states": ["FL", "GA", "SC"], "regionPerilKey": "US-FL-WS", "industryLossM": 18100.0, "aliases": ["Irma"]},
    {"pcsSerial": "PCS 1746", "eventName": "Hurricane Maria", "startDate": "2017-09-19", "endDate": "2017-09-21", "year": 2017, "peril": "Hurricane / Tropical Storm", "states": ["PR", "VI"], "regionPerilKey": "US-SE-WS", "industryLossM": 21500.0, "aliases": ["Maria"]},
    {"pcsSerial": "PCS 1751", "eventName": "Northern California Wildfires (Tubbs / Atlas)", "startDate": "2017-10-08", "endDate": "2017-10-20", "year": 2017, "peril": "Wildfire", "states": ["CA"], "regionPerilKey": "US-CA-WF", "industryLossM": 10000.0, "aliases": ["Tubbs", "Tubbs Fire", "Atlas Fire", "Napa Wildfire"]},
    {"pcsSerial": "PCS 1759", "eventName": "Southern California Wildfires (Thomas)", "startDate": "2017-12-04", "endDate": "2017-12-18", "year": 2017, "peril": "Wildfire", "states": ["CA"], "regionPerilKey": "US-CA-WF", "industryLossM": 2500.0, "aliases": ["Thomas Fire", "Thomas"]},
    {"pcsSerial": "PCS 1844", "eventName": "Hurricane Florence", "startDate": "2018-09-13", "endDate": "2018-09-17", "year": 2018, "peril": "Hurricane / Tropical Storm", "states": ["NC", "SC", "VA"], "regionPerilKey": "US-SE-WS", "industryLossM": 4600.0, "aliases": ["Florence"]},
    {"pcsSerial": "PCS 1848", "eventName": "Hurricane Michael", "startDate": "2018-10-10", "endDate": "2018-10-12", "year": 2018, "peril": "Hurricane / Tropical Storm", "states": ["FL", "GA", "AL"], "regionPerilKey": "US-FL-WS", "industryLossM": 10700.0, "aliases": ["Michael"]},
    {"pcsSerial": "PCS 1852", "eventName": "Camp & Woolsey Wildfires", "startDate": "2018-11-08", "endDate": "2018-11-22", "year": 2018, "peril": "Wildfire", "states": ["CA"], "regionPerilKey": "US-CA-WF", "industryLossM": 16500.0, "aliases": ["Camp Fire", "Woolsey Fire", "Paradise Fire"]},
    {"pcsSerial": "PCS 2046", "eventName": "Midwest Derecho", "startDate": "2020-08-10", "endDate": "2020-08-11", "year": 2020, "peril": "Severe Convective Storm", "states": ["IA", "IL", "IN", "NE"], "regionPerilKey": "US-MW-CS", "industryLossM": 7500.0, "aliases": ["Iowa Derecho", "Derecho"]},
    {"pcsSerial": "PCS 2049", "eventName": "Hurricane Laura", "startDate": "2020-08-26", "endDate": "2020-08-28", "year": 2020, "peril": "Hurricane / Tropical Storm", "states": ["LA", "TX", "AR"], "regionPerilKey": "US-SE-WS", "industryLossM": 10000.0, "aliases": ["Laura"]},
    {"pcsSerial": "PCS 2054", "eventName": "Hurricane Sally", "startDate": "2020-09-15", "endDate": "2020-09-17", "year": 2020, "peril": "Hurricane / Tropical Storm", "states": ["AL", "FL"], "regionPerilKey": "US-FL-WS", "industryLossM": 3500.0, "aliases": ["Sally"]},
    {"pcsSerial": "PCS 2061", "eventName": "Hurricane Delta", "startDate": "2020-10-09", "endDate": "2020-10-10", "year": 2020, "peril": "Hurricane / Tropical Storm", "states": ["LA", "TX"], "regionPerilKey": "US-SE-WS", "industryLossM": 2900.0, "aliases": ["Delta"]},
    {"pcsSerial": "PCS 2065", "eventName": "Hurricane Zeta", "startDate": "2020-10-28", "endDate": "2020-10-29", "year": 2020, "peril": "Hurricane / Tropical Storm", "states": ["LA", "MS", "AL", "GA"], "regionPerilKey": "US-SE-WS", "industryLossM": 3200.0, "aliases": ["Zeta"]},
    {"pcsSerial": "PCS 2117", "eventName": "Winter Storm Uri (Texas Freeze)", "startDate": "2021-02-13", "endDate": "2021-02-19", "year": 2021, "peril": "Winter Storm", "states": ["TX", "OK", "LA", "OR"], "regionPerilKey": "US-TX-WS", "industryLossM": 15000.0, "aliases": ["Uri", "Texas Freeze", "Texas Winter Storm"]},
    {"pcsSerial": "PCS 2154", "eventName": "Hurricane Ida", "startDate": "2021-08-29", "endDate": "2021-09-02", "year": 2021, "peril": "Hurricane / Tropical Storm", "states": ["LA", "MS", "NJ", "NY", "PA"], "regionPerilKey": "US-SE-WS", "industryLossM": 36000.0, "aliases": ["Ida"]},
    {"pcsSerial": "PCS 2170", "eventName": "Quad-State Tornado Outbreak", "startDate": "2021-12-10", "endDate": "2021-12-11", "year": 2021, "peril": "Severe Convective Storm", "states": ["KY", "IL", "MO", "TN", "AR"], "regionPerilKey": "US-MW-CS", "industryLossM": 4000.0, "aliases": ["Mayfield Tornado", "Quad State Tornado"]},
    {"pcsSerial": "PCS 2173", "eventName": "Marshall Wildfire", "startDate": "2021-12-30", "endDate": "2021-12-31", "year": 2021, "peril": "Wildfire", "states": ["CO"], "regionPerilKey": "US-CA-WF", "industryLossM": 2000.0, "aliases": ["Marshall Fire", "Boulder Wildfire"]},
    {"pcsSerial": "PCS 2258", "eventName": "Hurricane Ian", "startDate": "2022-09-28", "endDate": "2022-09-30", "year": 2022, "peril": "Hurricane / Tropical Storm", "states": ["FL", "SC", "NC"], "regionPerilKey": "US-FL-WS", "industryLossM": 54500.0, "aliases": ["Ian"]},
    {"pcsSerial": "PCS 2266", "eventName": "Hurricane Nicole", "startDate": "2022-11-10", "endDate": "2022-11-11", "year": 2022, "peril": "Hurricane / Tropical Storm", "states": ["FL"], "regionPerilKey": "US-FL-WS", "industryLossM": 1200.0, "aliases": ["Nicole"]},
    {"pcsSerial": "PCS 2274", "eventName": "Winter Storm Elliott", "startDate": "2022-12-21", "endDate": "2022-12-26", "year": 2022, "peril": "Winter Storm", "states": ["NY", "OH", "MI", "GA", "TN", "TX"], "regionPerilKey": "US-NE-WS", "industryLossM": 5800.0, "aliases": ["Elliott", "Christmas Freeze"]},
    {"pcsSerial": "PCS 2351", "eventName": "Maui Lahaina Wildfire", "startDate": "2023-08-08", "endDate": "2023-08-11", "year": 2023, "peril": "Wildfire", "states": ["HI"], "regionPerilKey": "US-CA-WF", "industryLossM": 3800.0, "aliases": ["Maui", "Lahaina", "Hawaii Wildfire"]},
    {"pcsSerial": "PCS 2356", "eventName": "Hurricane Idalia", "startDate": "2023-08-30", "endDate": "2023-08-31", "year": 2023, "peril": "Hurricane / Tropical Storm", "states": ["FL", "GA", "SC"], "regionPerilKey": "US-FL-WS", "industryLossM": 3100.0, "aliases": ["Idalia"]},
    {"pcsSerial": "PCS 2436", "eventName": "Hurricane Beryl", "startDate": "2024-07-08", "endDate": "2024-07-09", "year": 2024, "peril": "Hurricane / Tropical Storm", "states": ["TX", "LA"], "regionPerilKey": "US-TX-WS", "industryLossM": 4600.0, "aliases": ["Beryl"]},
    {"pcsSerial": "PCS 2448", "eventName": "Hurricane Helene", "startDate": "2024-09-26", "endDate": "2024-09-28", "year": 2024, "peril": "Hurricane / Tropical Storm", "states": ["FL", "GA", "NC", "SC", "TN"], "regionPerilKey": "US-SE-WS", "industryLossM": 14500.0, "aliases": ["Helene"]},
    {"pcsSerial": "PCS 2451", "eventName": "Hurricane Milton", "startDate": "2024-10-09", "endDate": "2024-10-10", "year": 2024, "peril": "Hurricane / Tropical Storm", "states": ["FL"], "regionPerilKey": "US-FL-WS", "industryLossM": 26000.0, "aliases": ["Milton"]},
    {"pcsSerial": "PCS 2502", "eventName": "Southern California Wildfires (Palisades / Eaton)", "startDate": "2025-01-07", "endDate": "2025-01-20", "year": 2025, "peril": "Wildfire", "states": ["CA"], "regionPerilKey": "US-CA-WF", "industryLossM": 38000.0, "aliases": ["Palisades", "Eaton", "LA Wildfires", "Los Angeles Wildfire"]},
]

# Pluggable DB / custom catalog loader hook
_CUSTOM_CATALOG_LOADER: Callable[[], list[PcsEventRecord]] | None = None
_CACHED_CATALOG: list[PcsEventRecord] | None = None
_CACHED_CATALOG_MTIME: float | None = None
_CACHED_CATALOG_PATH: str | None = None


def register_pcs_catalog_loader(loader: Callable[[], list[PcsEventRecord]] | None) -> None:
    """Register a custom (e.g. DB-backed) PCS catalog loader. Pass None to reset to default."""
    global _CUSTOM_CATALOG_LOADER, _CACHED_CATALOG
    _CUSTOM_CATALOG_LOADER = loader
    _CACHED_CATALOG = None


def _coerce_states(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(s).strip().upper() for s in raw if str(s).strip()]
    s = str(raw).strip()
    if not s:
        return []
    return [tok.strip().upper() for tok in re.split(r"[,;/|\s]+", s) if tok.strip()]


def _coerce_aliases(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(a).strip() for a in raw if str(a).strip()]
    s = str(raw).strip()
    if not s:
        return []
    return [tok.strip() for tok in re.split(r"[;|,]+", s) if tok.strip()]


def _coerce_loss_m(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        if v < 0:
            return None
        return round(v / 1_000_000.0, 3) if v >= 1_000_000 else round(v, 3)
    s = str(raw).strip().replace(",", "").replace("$", "")
    if not s:
        return None
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([bmk])?$", s, re.I)
    if not m:
        return None
    v = float(m.group(1))
    u = (m.group(2) or "").lower()
    if u == "b":
        return round(v * 1000.0, 3)
    if u == "k":
        return round(v / 1000.0, 3)
    if u == "m":
        return round(v, 3)
    return round(v / 1_000_000.0, 3) if v >= 1_000_000 else round(v, 3)


def _record_from_dict(d: dict[str, Any]) -> PcsEventRecord | None:
    norm = {re.sub(r"[^a-z0-9]+", "_", str(k).strip().lower()).strip("_"): v for k, v in d.items()}
    serial = str(
        norm.get("pcs_serial")
        or norm.get("pcs_code")
        or norm.get("pcsserial")
        or norm.get("pcscode")
        or norm.get("cat_number")
        or norm.get("serial")
        or ""
    ).strip()
    name = str(
        norm.get("event_name")
        or norm.get("eventname")
        or norm.get("name")
        or norm.get("description")
        or ""
    ).strip()
    start_date = str(
        norm.get("start_date")
        or norm.get("startdate")
        or norm.get("event_date")
        or norm.get("date")
        or ""
    ).strip()
    if not serial or not name:
        return None
    year_val = norm.get("year")
    year: int | None = None
    if year_val is not None and str(year_val).strip():
        try:
            year = int(float(str(year_val).strip()))
        except ValueError:
            year = None
    if year is None and start_date:
        ym = re.search(r"(19\d{2}|20\d{2})", start_date)
        if ym:
            year = int(ym.group(1))
    if year is None:
        return None
    if not start_date:
        start_date = f"{year}-01-01"
    end_date = str(norm.get("end_date") or norm.get("enddate") or "").strip() or None
    peril = str(norm.get("peril") or norm.get("cause") or "Catastrophe").strip()
    states = _coerce_states(norm.get("states") or norm.get("state"))
    rp = str(norm.get("region_peril_key") or norm.get("regionperilkey") or "").strip() or None
    ind_loss = _coerce_loss_m(
        norm.get("industry_loss_m")
        if norm.get("industry_loss_m") is not None
        else norm.get("industrylossm")
        if norm.get("industrylossm") is not None
        else norm.get("industry_loss")
    )
    aliases = _coerce_aliases(norm.get("aliases"))
    return PcsEventRecord(
        pcs_serial=serial,
        event_name=name,
        start_date=start_date,
        end_date=end_date,
        year=year,
        peril=peril,
        states=states,
        region_peril_key=rp,
        industry_loss_m=ind_loss,
        aliases=aliases,
    )


def load_pcs_catalog_from_file(path: str | Path) -> list[PcsEventRecord]:
    """Load PCS historical events from a drop-in JSON or CSV file."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"PCS catalog file not found: {p}")
    ext = p.suffix.lower()
    records: list[PcsEventRecord] = []
    if ext == ".json":
        payload = json.loads(p.read_text(encoding="utf-8"))
        items = payload.get("events", payload) if isinstance(payload, dict) else payload
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    rec = _record_from_dict(item)
                    if rec is not None:
                        records.append(rec)
    elif ext == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                rec = _record_from_dict(dict(row))
                if rec is not None:
                    records.append(rec)
    else:
        raise ValueError(f"Unsupported PCS catalog file format '{ext}' (expected .json or .csv).")
    return records


def load_pcs_catalog(source_path: str | Path | None = None) -> list[PcsEventRecord]:
    """Return the active PCS catastrophe event catalog.

    Resolution order:
    1. Explicit `source_path` argument (JSON or CSV)
    2. Registered custom loader (`register_pcs_catalog_loader`, e.g. DB hook)
    3. `ROARING_LION_PCS_CATALOG_PATH` environment variable (JSON or CSV)
    4. Built-in seeded major US PCS catastrophe catalog
    """
    global _CACHED_CATALOG, _CACHED_CATALOG_MTIME, _CACHED_CATALOG_PATH

    if source_path is not None:
        return load_pcs_catalog_from_file(source_path)

    if _CUSTOM_CATALOG_LOADER is not None:
        return _CUSTOM_CATALOG_LOADER()

    env_path = os.getenv("ROARING_LION_PCS_CATALOG_PATH", "").strip()
    if env_path:
        p = Path(env_path)
        if p.is_file():
            mtime = p.stat().st_mtime
            if _CACHED_CATALOG is not None and _CACHED_CATALOG_PATH == env_path and _CACHED_CATALOG_MTIME == mtime:
                return _CACHED_CATALOG
            loaded = load_pcs_catalog_from_file(p)
            if loaded:
                _CACHED_CATALOG = loaded
                _CACHED_CATALOG_PATH = env_path
                _CACHED_CATALOG_MTIME = mtime
                return _CACHED_CATALOG

    if _CACHED_CATALOG is None or _CACHED_CATALOG_PATH is not None:
        _CACHED_CATALOG = [PcsEventRecord(**ev) for ev in _SEEDED_PCS_EVENTS]
        _CACHED_CATALOG_PATH = None
        _CACHED_CATALOG_MTIME = None
    return _CACHED_CATALOG


def search_pcs_catalog(
    *,
    year: int | None = None,
    peril: str | None = None,
    q: str | None = None,
    catalog: list[PcsEventRecord] | None = None,
) -> list[PcsEventRecord]:
    """Filter PCS catalog events by year, peril substring, or free-text query."""
    events = catalog if catalog is not None else load_pcs_catalog()
    out: list[PcsEventRecord] = []
    q_low = (q or "").strip().lower()
    peril_low = (peril or "").strip().lower()
    for ev in events:
        if year is not None and ev.year != year:
            continue
        if peril_low and peril_low not in ev.peril.lower():
            continue
        if q_low:
            hay = " ".join([ev.pcs_serial, ev.event_name, ev.peril, " ".join(ev.states), " ".join(ev.aliases)]).lower()
            if q_low not in hay:
                continue
        out.append(ev)
    return sorted(out, key=lambda e: (e.year, e.start_date), reverse=True)


# ── Normalization Helpers for Deterministic Matching ──

_PERIL_CANON: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:hurricane|typhoon|cyclone|named\s+storm|tropical\s+storm|superstorm|windstorm|wind)\b", re.I), "HURRICANE"),
    (re.compile(r"\b(?:hail|tornado|convective|scs|thunderstorm|derecho|severe\s+storm)\b", re.I), "SCS"),
    (re.compile(r"\b(?:wildfire|bushfire|brush\s+fire|forest\s+fire|fire)\b", re.I), "WILDFIRE"),
    (re.compile(r"\b(?:earthquake|quake|seismic|tremor)\b", re.I), "EARTHQUAKE"),
    (re.compile(r"\b(?:winter\s+storm|freeze|ice\s+storm|blizzard|snow)\b", re.I), "WINTER_STORM"),
    (re.compile(r"\b(?:flood|flooding|storm\s+surge|inundation)\b", re.I), "FLOOD"),
]

_STATE_NAME_TO_CODE: dict[str, str] = {
    "florida": "FL", "keys": "FL", "naples": "FL", "tampa": "FL", "miami": "FL", "panhandle": "FL",
    "texas": "TX", "houston": "TX", "galveston": "TX", "dallas": "TX",
    "louisiana": "LA", "new orleans": "LA",
    "california": "CA", "napa": "CA", "paradise": "CA", "malibu": "CA", "palisades": "CA", "los angeles": "CA", "northridge": "CA",
    "north carolina": "NC", "south carolina": "SC", "georgia": "GA", "alabama": "AL", "mississippi": "MS",
    "new york": "NY", "new jersey": "NJ", "connecticut": "CT", "pennsylvania": "PA", "virginia": "VA",
    "oklahoma": "OK", "missouri": "MO", "kansas": "KS", "iowa": "IA", "illinois": "IL", "kentucky": "KY",
    "colorado": "CO", "hawaii": "HI", "maui": "HI", "lahaina": "HI", "puerto rico": "PR",
}

_RP_TO_STATES: dict[str, set[str]] = {
    "US-FL-WS": {"FL"},
    "US-FL-TRI-WS": {"FL"},
    "US-TX-WS": {"TX"},
    "US-SE-WS": {"LA", "MS", "AL", "GA", "SC", "NC", "FL"},
    "US-NE-WS": {"NY", "NJ", "CT", "PA", "MA", "VA", "MD", "VT"},
    "US-CA-EQ": {"CA"},
    "US-CA-WF": {"CA"},
    "US-MW-CS": {"MO", "KS", "OK", "IA", "IL", "IN", "KY", "TN", "MN", "AL", "NE"},
}

_STOP_NAME_TOKENS = {
    "hurricane", "tropical", "storm", "superstorm", "windstorm", "wind", "cat", "catastrophe",
    "event", "loss", "claim", "claims", "flood", "wildfire", "fire", "earthquake", "quake",
    "winter", "severe", "convective", "tornado", "hail", "outbreak", "freeze", "pcs",
    "north", "south", "east", "west", "sw", "nw", "se", "ne", "northern", "southern",
    "gulf", "coast", "bay", "keys", "florida", "texas", "california", "louisiana",
    "and", "the", "of", "in", "on", "for", "us", "usa", "midwest", "southeast", "northeast",
}


def _canon_peril(text: str) -> str | None:
    if not text:
        return None
    for pat, label in _PERIL_CANON:
        if pat.search(text):
            return label
    # Check region-peril suffix
    up = text.upper()
    if "-WS" in up:
        return "HURRICANE"
    if "-EQ" in up:
        return "EARTHQUAKE"
    if "-WF" in up:
        return "WILDFIRE"
    if "-CS" in up:
        return "SCS"
    if "-FL" in up and up.endswith("-FL"):
        return "FLOOD"
    return None


def _extract_states_from_text(text: str, region_peril_key: str | None = None, state: str | None = None) -> set[str]:
    found: set[str] = set()
    if state:
        s_up = state.strip().upper()
        if len(s_up) == 2:
            found.add(s_up)
        elif state.strip().lower() in _STATE_NAME_TO_CODE:
            found.add(_STATE_NAME_TO_CODE[state.strip().lower()])
    if region_peril_key and region_peril_key.upper() in _RP_TO_STATES:
        found.update(_RP_TO_STATES[region_peril_key.upper()])
    low = text.lower()
    for name, code in _STATE_NAME_TO_CODE.items():
        if re.search(rf"\b{re.escape(name)}\b", low):
            found.add(code)
    # Match explicit 2-letter US state codes (e.g. "(FL)", "TX", "SW FL")
    known_codes = set(_STATE_NAME_TO_CODE.values())
    for tok in re.findall(r"\b([A-Z]{2})\b", text):
        if tok in known_codes:
            found.add(tok)
    return found


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw:
        return None
    s = raw.strip()[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        try:
            return datetime.fromisoformat(raw.strip().replace("Z", "+00:00")).date()
        except ValueError:
            return None


def _distinctive_name_tokens(text: str) -> set[str]:
    toks = re.findall(r"[a-z]{3,}", text.lower())
    return {t for t in toks if t not in _STOP_NAME_TOKENS}


def _score_pcs_candidate(row: PcsMatchInputRow, ev: PcsEventRecord) -> tuple[float, list[str]]:
    """Score a candidate PCS event against a client loss row. Returns (score in [0, 1], rationale parts)."""
    reasons: list[str] = []
    score = 0.0

    # 1. Exact PCS serial in description
    desc_norm = (row.description or "").strip()
    serial_digits = re.sub(r"[^0-9]", "", ev.pcs_serial)
    if ev.pcs_serial.lower() in desc_norm.lower() or (
        serial_digits and re.search(rf"\bpcs[\s#-]*{re.escape(serial_digits)}\b", desc_norm, re.I)
    ):
        return 0.99, [f"Exact PCS serial {ev.pcs_serial} found in description"]

    # 2. Date / Year scoring (max 0.36)
    row_date = _parse_iso_date(row.occurrence_date)
    ev_start = _parse_iso_date(ev.start_date)
    ev_end = _parse_iso_date(ev.end_date) or ev_start
    row_year = row.year or (row_date.year if row_date else None)

    date_score = 0.0
    if row_date is not None and ev_start is not None and ev_end is not None:
        if ev_start <= row_date <= ev_end:
            delta_days = 0
        else:
            delta_days = min(abs((row_date - ev_start).days), abs((row_date - ev_end).days))
        # Distinguish placeholder Jan 1 dates from real occurrence dates
        is_placeholder_jan1 = row_date.month == 1 and row_date.day == 1 and row.year == row_date.year
        if is_placeholder_jan1 and row_date.year == ev.year:
            date_score = 0.22
            reasons.append(f"same year ({ev.year})")
        elif delta_days <= 3:
            date_score = 0.36
            reasons.append(f"date within {delta_days}d ({ev.start_date})")
        elif delta_days <= 14:
            date_score = 0.30
            reasons.append(f"date within {delta_days}d ({ev.start_date})")
        elif delta_days <= 45:
            date_score = 0.18
            reasons.append(f"date within {delta_days}d")
        elif row_date.year == ev.year:
            date_score = 0.10
            reasons.append(f"same year ({ev.year})")
        elif abs(row_date.year - ev.year) == 1 and delta_days <= 20:
            date_score = 0.16
            reasons.append(f"year-boundary date ({delta_days}d)")
        else:
            # Hard penalty for mismatched year when date is known
            date_score = -0.35
    elif row_year is not None:
        if row_year == ev.year:
            date_score = 0.24
            reasons.append(f"same year ({ev.year})")
        else:
            date_score = -0.35
    score += date_score

    # 3. Storm / Event name fuzzy match (max 0.44)
    row_tokens = _distinctive_name_tokens(desc_norm)
    ev_tokens = _distinctive_name_tokens(ev.event_name)
    alias_tokens: set[str] = set()
    for a in ev.aliases:
        alias_tokens.update(_distinctive_name_tokens(a))
    all_ev_tokens = ev_tokens | alias_tokens

    name_score = 0.0
    exact_alias_hit: str | None = None
    for alias in [ev.event_name, *ev.aliases]:
        a_clean = alias.strip().lower()
        if len(a_clean) >= 3 and re.search(rf"\b{re.escape(a_clean)}\b", desc_norm.lower()):
            exact_alias_hit = alias
            break

    if exact_alias_hit:
        name_score = 0.44
        reasons.append(f"name match '{exact_alias_hit}'")
    elif row_tokens and all_ev_tokens:
        overlap = row_tokens & all_ev_tokens
        if overlap:
            name_score = min(0.42, 0.34 + 0.08 * (len(overlap) / max(1, len(all_ev_tokens))))
            reasons.append(f"keyword match ({', '.join(sorted(overlap))})")
        else:
            # Fuzzy sequence similarity on distinctive tokens
            best_ratio = 0.0
            for rt in row_tokens:
                for et in all_ev_tokens:
                    r = difflib.SequenceMatcher(None, rt, et).ratio()
                    if r > best_ratio:
                        best_ratio = r
            if best_ratio >= 0.78:
                name_score = round(0.30 * best_ratio, 3)
                reasons.append(f"fuzzy name ({int(best_ratio * 100)}%)")
    score += name_score

    # 4. Peril alignment (max 0.14)
    row_peril = _canon_peril(f"{row.peril_cause or ''} {row.description or ''} {row.region_peril_key or ''}")
    ev_peril = _canon_peril(f"{ev.peril} {ev.region_peril_key or ''}")
    if row_peril and ev_peril:
        if row_peril == ev_peril:
            score += 0.14
            reasons.append(f"peril {ev.peril}")
        elif {row_peril, ev_peril} == {"HURRICANE", "FLOOD"}:
            score += 0.07
            reasons.append("related surge/flood peril")
        else:
            score -= 0.12

    # 5. State / Region alignment (max 0.12)
    row_states = _extract_states_from_text(
        f"{row.description or ''} {row.peril_cause or ''}",
        region_peril_key=row.region_peril_key,
        state=row.state,
    )
    ev_states = set(ev.states)
    if row_states and ev_states:
        overlap_st = row_states & ev_states
        if overlap_st:
            score += 0.12
            reasons.append(f"state {'/'.join(sorted(overlap_st))}")
        else:
            score -= 0.06
    elif row.region_peril_key and ev.region_peril_key and row.region_peril_key.upper() == ev.region_peril_key.upper():
        score += 0.10
        reasons.append(f"region {ev.region_peril_key}")

    clamped = max(0.0, min(0.98, round(score, 3)))
    return clamped, reasons


def match_pcs_event_deterministic(
    row: PcsMatchInputRow,
    catalog: list[PcsEventRecord] | None = None,
    *,
    min_confidence: float = 0.42,
) -> PcsEventMatch | None:
    """Deterministically map one client loss event to the closest PCS event."""
    events = catalog if catalog is not None else load_pcs_catalog()
    best_ev: PcsEventRecord | None = None
    best_score = 0.0
    best_reasons: list[str] = []

    for ev in events:
        sc, reasons = _score_pcs_candidate(row, ev)
        if sc > best_score:
            best_score = sc
            best_ev = ev
            best_reasons = reasons

    if best_ev is None or best_score < min_confidence:
        return None

    return PcsEventMatch(
        pcs_serial=best_ev.pcs_serial,
        event_name=best_ev.event_name,
        event_date=best_ev.start_date,
        year=best_ev.year,
        peril=best_ev.peril,
        states=list(best_ev.states),
        region_peril_key=best_ev.region_peril_key,
        industry_loss_m=best_ev.industry_loss_m,
        confidence=best_score,
        match_method="DETERMINISTIC",
        rationale="; ".join(best_reasons) if best_reasons else "Deterministic catalog match",
        confirmed=False,
    )


def _top_candidates_for_ai(
    rows: list[PcsMatchInputRow],
    catalog: list[PcsEventRecord],
    max_candidates: int = 24,
) -> list[PcsEventRecord]:
    """Select a bounded subset of candidate PCS events relevant to the batch years/scores."""
    years: set[int] = set()
    for r in rows:
        if r.year:
            years.update({r.year - 1, r.year, r.year + 1})
        elif r.occurrence_date:
            d = _parse_iso_date(r.occurrence_date)
            if d:
                years.update({d.year - 1, d.year, d.year + 1})
    filtered = [ev for ev in catalog if (not years or ev.year in years)]
    if len(filtered) <= max_candidates:
        return filtered
    # Rank by max deterministic score across rows
    scored = [
        (max((_score_pcs_candidate(r, ev)[0] for r in rows), default=0.0), ev)
        for ev in filtered
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [ev for _, ev in scored[:max_candidates]]


def _active_ai_provider() -> Literal["OPENAI", "ANTHROPIC", "DETERMINISTIC"]:
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "OPENAI"
    if os.getenv("ANTHROPIC_API_KEY", "").strip():
        return "ANTHROPIC"
    return "DETERMINISTIC"


def _call_ai_pcs_matcher(
    indexed_rows: list[tuple[int, PcsMatchInputRow]],
    candidates: list[PcsEventRecord],
    provider: Literal["OPENAI", "ANTHROPIC"],
) -> list[dict[str, Any]] | None:
    """Invoke configured LLM provider (OpenAI or Anthropic) on a bounded slice of ambiguous loss rows."""
    if not indexed_rows or not candidates:
        return None

    catalog_summary = [
        {
            "pcsSerial": ev.pcs_serial,
            "eventName": ev.event_name[:120],
            "startDate": ev.start_date[:20],
            "year": ev.year,
            "peril": ev.peril[:64],
            "states": ev.states[:8],
            "industryLossM": ev.industry_loss_m,
        }
        for ev in candidates
    ]

    # Enforce strict per-request row cap, per-field truncation, and total prompt char budget
    base_chars = len(json.dumps({"candidates": catalog_summary, "losses": []}))
    rows_payload: list[dict[str, Any]] = []
    running_chars = base_chars
    for orig_idx, r in indexed_rows[:MAX_AI_ROWS_PER_REQUEST]:
        entry = {
            "index": orig_idx,
            "occurrenceDate": (r.occurrence_date or "")[:20] or None,
            "year": r.year,
            "description": (r.description or "")[:160],
            "perilCause": (r.peril_cause or "")[:64] or None,
            "regionPerilKey": (r.region_peril_key or "")[:32] or None,
            "state": (r.state or "")[:32] or None,
            "amountM": r.amount_m,
        }
        entry_len = len(json.dumps(entry)) + 2
        if rows_payload and running_chars + entry_len > MAX_AI_PROMPT_CHARS:
            break
        rows_payload.append(entry)
        running_chars += entry_len

    if not rows_payload:
        return None

    system_prompt = (
        "You are a catastrophe reinsurance claims analyst mapping client loss rows to official PCS catastrophe events. "
        "ONLY select a pcsSerial from the provided candidate catalog, or null if no event clearly matches. "
        "Return strict JSON: {\"matches\": [{\"index\": 0, \"pcsSerial\": \"PCS 2258\" or null, \"confidence\": 0.0-1.0, \"rationale\": \"short explanation\"}]}"
    )
    user_prompt = json.dumps({"candidates": catalog_summary, "losses": rows_payload})

    try:
        if provider == "OPENAI":
            api_key = os.getenv("OPENAI_API_KEY", "").strip()
            model = os.getenv("ROARING_LION_AI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
            base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            resp = httpx.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": 0.0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=12.0,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            return parsed.get("matches") if isinstance(parsed, dict) else None

        if provider == "ANTHROPIC":
            api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
            model = os.getenv("ROARING_LION_ANTHROPIC_MODEL", "claude-3-5-haiku-latest").strip() or "claude-3-5-haiku-latest"
            resp = httpx.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": 1200,
                    "temperature": 0.0,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": user_prompt}],
                },
                timeout=12.0,
            )
            resp.raise_for_status()
            blocks = resp.json().get("content", [])
            text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
            m = re.search(r"\{[\s\S]*\}", text)
            if not m:
                return None
            parsed = json.loads(m.group(0))
            return parsed.get("matches") if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.warning("AI PCS matching failed (%s); falling back to deterministic matcher: %s", provider, exc)
        return None
    return None


def match_pcs_events(
    rows: list[PcsMatchInputRow],
    *,
    use_ai: bool = True,
    catalog: list[PcsEventRecord] | None = None,
) -> PcsMatchResponse:
    """Map a batch of client loss events to PCS catastrophe events (AI when configured + deterministic fallback).

    Deterministic matching always runs first; only ambiguous or unmatched rows (below
    `AI_HIGH_CONFIDENCE_THRESHOLD`, capped at `MAX_AI_ROWS_PER_REQUEST` and subject to the
    in-memory AI rate limit) are forwarded to the configured LLM provider.
    """
    events = catalog if catalog is not None else load_pcs_catalog()
    if not rows:
        return PcsMatchResponse(matches=[], provider="DETERMINISTIC", catalog_size=len(events))

    # Run deterministic matcher first for every row so high-confidence matches never incur LLM cost
    det_matches: list[PcsEventMatch | None] = [match_pcs_event_deterministic(row, events) for row in rows]
    ambiguous_indexed: list[tuple[int, PcsMatchInputRow]] = [
        (idx, row)
        for idx, row in enumerate(rows)
        if det_matches[idx] is None or det_matches[idx].confidence < AI_HIGH_CONFIDENCE_THRESHOLD  # type: ignore[union-attr]
    ]

    by_serial = {ev.pcs_serial.upper(): ev for ev in events}
    provider: Literal["OPENAI", "ANTHROPIC", "DETERMINISTIC"] = _active_ai_provider() if use_ai else "DETERMINISTIC"

    ai_by_idx: dict[int, PcsEventMatch | None] = {}
    used_provider: Literal["OPENAI", "ANTHROPIC", "DETERMINISTIC"] = "DETERMINISTIC"

    if provider in ("OPENAI", "ANTHROPIC") and ambiguous_indexed:
        bounded_ambiguous = ambiguous_indexed[:MAX_AI_ROWS_PER_REQUEST]
        ambiguous_idx_set = {idx for idx, _ in bounded_ambiguous}
        if not _consume_ai_rate_limit_slot():
            logger.warning("PCS AI matching rate limit reached; falling back to deterministic matcher.")
        else:
            candidates = _top_candidates_for_ai([r for _, r in bounded_ambiguous], events)
            ai_results = _call_ai_pcs_matcher(bounded_ambiguous, candidates, provider)
            if isinstance(ai_results, list):
                used_provider = provider
                for item in ai_results:
                    if not isinstance(item, dict):
                        continue
                    idx = item.get("index")
                    if not isinstance(idx, int) or idx not in ambiguous_idx_set:
                        continue
                    raw_serial = item.get("pcsSerial") or item.get("pcs_serial")
                    if not raw_serial:
                        ai_by_idx[idx] = None
                        continue
                    ev = by_serial.get(str(raw_serial).strip().upper())
                    if ev is None:
                        continue
                    try:
                        conf = max(0.0, min(1.0, float(item.get("confidence", 0.85))))
                    except (TypeError, ValueError):
                        conf = 0.85
                    rationale = str(item.get("rationale") or "AI-matched PCS event").strip()[:240]
                    ai_by_idx[idx] = PcsEventMatch(
                        pcs_serial=ev.pcs_serial,
                        event_name=ev.event_name,
                        event_date=ev.start_date,
                        year=ev.year,
                        peril=ev.peril,
                        states=list(ev.states),
                        region_peril_key=ev.region_peril_key,
                        industry_loss_m=ev.industry_loss_m,
                        confidence=round(conf, 3),
                        match_method="AI",
                        rationale=rationale,
                        confirmed=False,
                    )

    matches: list[PcsEventMatch | None] = [
        ai_by_idx[idx] if idx in ai_by_idx else det_matches[idx]
        for idx in range(len(rows))
    ]

    return PcsMatchResponse(
        matches=matches,
        provider=used_provider,
        catalog_size=len(events),
    )
