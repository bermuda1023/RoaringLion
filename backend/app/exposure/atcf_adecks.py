"""ATCF a-deck spaghetti parser (GFS, ECMWF, GEFS, ECMWF-ENS, HWRF/HAFS, AI models).

Ported from ExposureEclipse (`backend/app/services/atcf_adecks.py`).
"""

from __future__ import annotations

import gzip
import io
import re
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from app.exposure.ttl_cache import TtlCache, read_bounded

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
ADECK_URL_TEMPLATE = "https://ftp.nhc.noaa.gov/atcf/aid_public/a{basin}{cy:02d}{year}.dat.gz"
FETCH_TIMEOUT_S = 20
MAX_CYCLE_LAG_HOURS = 24
MAX_ADECK_DOWNLOAD_BYTES = 8 * 1024 * 1024
MAX_ADECK_CACHE_BYTES = 4 * 1024 * 1024
# Safety ceiling against gzip bombs only; lines are streamed O(1) in RAM so
# legitimate 40+ MB chronological a-decks are scanned all the way to the newest
# cycles at the end of the file without holding the decompressed text in RAM.
MAX_ADECK_DECOMPRESSED_BYTES = 256 * 1024 * 1024
# Store compressed .dat.gz payloads (up to 4 entries x 4 MB = <=16 MB) instead
# of decompressed ASCII (which can exceed 40 MB per major hurricane).
_ADECK_CACHE: TtlCache[tuple[str, int, int], bytes] = TtlCache(ttl_s=300, maxsize=4)

MODEL_FAMILY: dict[str, str] = {
    "OFCL": "official", "OFCI": "official", "CARQ": "analysis",
    "AVNO": "gfs_det", "AVNI": "gfs_det", "GFSO": "gfs_det", "GFSI": "gfs_det",
    "ECMF": "ecmwf_det", "ECMI": "ecmwf_det", "EMXI": "ecmwf_det", "EMX": "ecmwf_det",
    "EMX2": "ecmwf_det", "ECM2": "ecmwf_det",
    "CMC": "cmc", "CMCI": "cmc", "CMC2": "cmc", "CEMN": "cmc", "CEMI": "cmc", "CEM2": "cmc",
    "UKM": "ukmet", "UKMI": "ukmet", "UKMO": "ukmet", "EGRR": "ukmet",
    "NVGM": "navgem", "NVGI": "navgem", "NVG2": "navgem", "NGX": "navgem", "NGXI": "navgem", "NGX2": "navgem",
    "HWRF": "regional", "HWFI": "regional", "HWF2": "regional",
    "HMON": "regional", "HMNI": "regional",
    "COTC": "regional", "CTCI": "regional", "CTCX": "regional",
    "HAFS": "regional", "HAFA": "regional", "HAFB": "regional",
    "HFSA": "regional", "HFSB": "regional", "HFAI": "regional", "HFBI": "regional",
    **{f"AP{i:02d}": "gefs_ens" for i in range(1, 31)},
    "AC00": "gefs_ens",
    "AEMN": "gefs_mean", "AEMI": "gefs_mean",
    **{f"EE{i:02d}": "ecmwf_ens" for i in range(1, 51)},
    "EEMN": "ecmwf_mean", "EEMI": "ecmwf_mean",
    "GRAP": "ai", "GRAI": "ai", "GDMI": "ai", "GDMN": "ai", "GDM1": "ai",
    "GENC": "ai", "AIFS": "ai", "AIFN": "ai", "AIFC": "ai",
    "FNV3": "ai", "FCN3": "ai", "FCTN": "ai", "PANG": "ai",
    "TVCN": "consensus", "TVCE": "consensus", "TVCX": "consensus",
    "TCON": "consensus", "TCOA": "consensus", "HCCA": "consensus",
    "GUNA": "consensus", "GUNS": "consensus", "IVCN": "consensus", "IVRI": "consensus",
    "CLIP": "baseline", "CLIP5": "baseline", "SHIP": "baseline", "SHF5": "baseline",
    "TABD": "baseline", "TABM": "baseline", "TABS": "baseline", "XTRP": "baseline",
}

MODEL_LABEL: dict[str, str] = {
    "OFCL": "NHC Official", "OFCI": "NHC Official (interp)", "CARQ": "Analysis (CARQ)",
    "AVNO": "GFS", "GFSO": "GFS", "AVNI": "GFS (interp)", "GFSI": "GFS (interp)",
    "ECMF": "ECMWF-HRES", "ECMI": "ECMWF-HRES (interp)", "EMX": "ECMWF-HRES", "EMXI": "ECMWF",
    "CMC": "CMC (Canadian)", "CMCI": "CMC (interp)",
    "UKM": "UKMO", "UKMO": "UKMO", "UKMI": "UKMO (interp)",
    "NVGM": "NAVGEM", "NVGI": "NAVGEM (interp)",
    "HWRF": "HWRF", "HWFI": "HWRF (interp)", "HMON": "HMON", "HMNI": "HMON (interp)",
    "COTC": "COAMPS-TC", "HAFS": "HAFS-A", "HAFA": "HAFS-A", "HAFB": "HAFS-B",
    "HFSA": "HAFS-A", "HFAI": "HAFS-A (interp)", "HFSB": "HAFS-B", "HFBI": "HAFS-B (interp)",
    "AC00": "GEFS control", "AEMN": "GEFS mean", "AEMI": "GEFS mean (interp)",
    "EEMN": "ECMWF-ENS mean",
    "GRAP": "GraphCast (Google)", "GRAI": "GraphCast (interp)",
    "GDMI": "GraphCast (Google)", "GDMN": "GraphCast (Google)",
    "GENC": "GenCast (Google)", "AIFS": "AIFS (ECMWF)",
    "FNV3": "FourCastNet v3 (NVIDIA)", "PANG": "Pangu-Weather (Huawei)",
    "TVCN": "Track consensus (TVCN)", "TCON": "Track consensus (TCON)",
    "HCCA": "HFIP corrected consensus", "IVCN": "Intensity consensus (IVCN)",
    "CLIP": "CLIPER (baseline)", "SHIP": "SHIPS (baseline)", "XTRP": "Extrapolation",
    **{f"AP{i:02d}": f"GEFS member {i:02d}" for i in range(1, 31)},
    **{f"EE{i:02d}": f"ECMWF-ENS member {i:02d}" for i in range(1, 51)},
}

FAMILY_ORDER: tuple[str, ...] = (
    "official", "consensus", "ai", "gfs_det", "gefs_mean", "gefs_ens",
    "ecmwf_det", "ecmwf_mean", "ecmwf_ens", "regional", "cmc", "ukmet",
    "navgem", "baseline", "analysis", "other",
)

ENSEMBLE_FAMILIES: frozenset[str] = frozenset({"gefs_ens", "ecmwf_ens", "ai"})


@dataclass(slots=True, frozen=True)
class ModelFix:
    hours_out: int
    lat: float
    lon: float
    wind_kt: int
    pressure_mb: int | None


@dataclass(slots=True, frozen=True)
class OfficialFix:
    hours_out: int
    lat: float
    lon: float
    wind_kt: int
    pressure_mb: int | None
    ty: str
    rmw_nm: float | None
    r34_quads: tuple[int, int, int, int] | None
    r50_quads: tuple[int, int, int, int] | None
    r64_quads: tuple[int, int, int, int] | None
    init_cycle: str


@dataclass(slots=True)
class ModelTrack:
    tech_id: str
    label: str
    family: str
    init_cycle: str
    fixes: list[ModelFix] = field(default_factory=list)


def _download_adeck(basin: str, cy: int, year: int, *, refresh: bool = False) -> bytes | None:
    key = (basin.lower(), cy, year)
    if not refresh:
        hit = _ADECK_CACHE.get(key)
        if hit is not None:
            return hit
    url = ADECK_URL_TEMPLATE.format(basin=basin.lower(), cy=cy, year=year)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
            payload = read_bounded(resp, MAX_ADECK_DOWNLOAD_BYTES)
    except Exception:
        return None
    if payload and len(payload) <= MAX_ADECK_CACHE_BYTES:
        _ADECK_CACHE.set(key, payload)
    return payload or None


def _iter_raw_lines(payload: bytes) -> Iterable[str]:
    """Stream ASCII lines from gzipped or plain ATCF payload without full-file expansion."""
    if payload[:2] == b"\x1f\x8b":
        total = 0
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as gz:
                for raw_line in gz:
                    total += len(raw_line)
                    if total > MAX_ADECK_DECOMPRESSED_BYTES:
                        break
                    yield raw_line.decode("ascii", errors="replace").strip()
            return
        except OSError:
            pass
    for raw_line in io.BytesIO(payload[:MAX_ADECK_DECOMPRESSED_BYTES]):
        yield raw_line.decode("ascii", errors="replace").strip()


def _parse_lat(raw: str) -> float | None:
    raw = raw.strip()
    if len(raw) < 2:
        return None
    hemi = raw[-1].upper()
    try:
        val = int(raw[:-1]) / 10.0
    except ValueError:
        return None
    return -val if hemi == "S" else val


def _parse_lon(raw: str) -> float | None:
    raw = raw.strip()
    if len(raw) < 2:
        return None
    hemi = raw[-1].upper()
    try:
        val = int(raw[:-1]) / 10.0
    except ValueError:
        return None
    return -val if hemi == "W" else val


def _parse_int(raw: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_lines(payload: bytes) -> Iterable[dict]:
    for raw in _iter_raw_lines(payload):
        if not raw or raw.startswith("#"):
            continue
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) < 11:
            continue
        init_cycle = parts[2]
        if len(init_cycle) != 10 or not init_cycle.isdigit():
            continue
        tech = parts[4].strip().upper()
        if not tech or len(tech) > 5:
            continue
        tau = _parse_int(parts[5])
        lat = _parse_lat(parts[6])
        lon = _parse_lon(parts[7])
        if tau is None or lat is None or lon is None:
            continue
        wind = _parse_int(parts[8])
        pres = _parse_int(parts[9])
        ty = parts[10].strip().upper() if len(parts) > 10 else ""
        rad = _parse_int(parts[11]) if len(parts) > 11 else None
        quads: tuple[int, int, int, int] | None = None
        if rad in (34, 50, 64) and len(parts) > 16:
            quads = (
                max(0, _parse_int(parts[13]) or 0),
                max(0, _parse_int(parts[14]) or 0),
                max(0, _parse_int(parts[15]) or 0),
                max(0, _parse_int(parts[16]) or 0),
            )
        rmw = _parse_int(parts[19]) if len(parts) > 19 else None
        yield {
            "init": init_cycle,
            "tech": tech,
            "tau": tau,
            "lat": lat,
            "lon": lon,
            "wind_kt": wind or 0,
            "pressure_mb": pres,
            "ty": ty,
            "rad": rad,
            "quads": quads,
            "rmw_nm": rmw if rmw and rmw > 0 else None,
        }


def _split_atcf(atcf_id: str) -> tuple[str, int, int] | None:
    m = re.match(r"^([A-Z]{2})(\d{2})(\d{4})$", atcf_id.upper())
    if not m:
        return None
    return m.group(1), int(m.group(2)), int(m.group(3))


def _format_init_iso(yyyymmddhh: str) -> str:
    if len(yyyymmddhh) != 10:
        return yyyymmddhh
    return f"{yyyymmddhh[0:4]}-{yyyymmddhh[4:6]}-{yyyymmddhh[6:8]}T{yyyymmddhh[8:10]}Z"


def _parse_init(yyyymmddhh: str) -> datetime | None:
    try:
        return datetime.strptime(yyyymmddhh, "%Y%m%d%H")
    except ValueError:
        return None


def _select_rows(rows: list[dict], init_cycle: str | None) -> list[dict]:
    if init_cycle is not None:
        return [r for r in rows if r["init"] == init_cycle]
    newest_s = max(r["init"] for r in rows)
    newest = _parse_init(newest_s)
    if newest is None:
        return [r for r in rows if r["init"] == newest_s]
    best: dict[str, str] = {}
    for r in rows:
        dt = _parse_init(r["init"])
        if dt is None:
            continue
        if (newest - dt).total_seconds() > MAX_CYCLE_LAG_HOURS * 3600:
            continue
        prev = best.get(r["tech"])
        if prev is None or r["init"] > prev:
            best[r["tech"]] = r["init"]
    return [r for r in rows if best.get(r["tech"]) == r["init"]]


def _select_best_cycles(payload: bytes, init_cycle: str | None) -> tuple[str | None, dict[str, str]]:
    """Two-pass cycle discovery without materializing hundreds of thousands of row dicts."""
    if init_cycle is not None:
        return init_cycle, {}
    newest_s = ""
    tech_cycles: dict[str, set[str]] = defaultdict(set)
    for raw in _iter_raw_lines(payload):
        if not raw or raw.startswith("#"):
            continue
        parts = raw.split(",", 6)
        if len(parts) < 6:
            continue
        ic = parts[2].strip()
        if len(ic) != 10 or not ic.isdigit():
            continue
        tech = parts[4].strip().upper()
        if not tech or len(tech) > 5:
            continue
        if ic > newest_s:
            newest_s = ic
        tech_cycles[tech].add(ic)
    if not newest_s:
        return None, {}
    newest = _parse_init(newest_s)
    if newest is None:
        return newest_s, {}
    best: dict[str, str] = {}
    for tech, cycles in tech_cycles.items():
        for ic in sorted(cycles, reverse=True):
            dt = _parse_init(ic)
            if dt is not None and (newest - dt).total_seconds() <= MAX_CYCLE_LAG_HOURS * 3600:
                best[tech] = ic
                break
    return None, best


def fetch_model_tracks(
    atcf_id: str,
    *,
    init_cycle: str | None = None,
    include_baselines: bool = False,
    include_analysis: bool = False,
    refresh: bool = False,
) -> list[ModelTrack]:
    parts = _split_atcf(atcf_id)
    if parts is None:
        return []
    basin, cy, year = parts
    payload = _download_adeck(basin, cy, year, refresh=refresh)
    if payload is None:
        return []

    exact_cycle, best_by_tech = _select_best_cycles(payload, init_cycle)
    if exact_cycle is None and not best_by_tech:
        return []

    seen: dict[tuple[str, int], ModelFix] = {}
    init_by_tech: dict[str, str] = {}
    for r in _parse_lines(payload):
        if exact_cycle is not None:
            if r["init"] != exact_cycle:
                continue
        elif best_by_tech.get(r["tech"]) != r["init"]:
            continue
        family = MODEL_FAMILY.get(r["tech"], "other")
        if family == "baseline" and not include_baselines:
            continue
        if family == "analysis" and not include_analysis:
            continue
        key = (r["tech"], r["tau"])
        if key in seen:
            continue
        seen[key] = ModelFix(
            hours_out=r["tau"],
            lat=r["lat"],
            lon=r["lon"],
            wind_kt=r["wind_kt"],
            pressure_mb=r["pressure_mb"],
        )
        prev = init_by_tech.get(r["tech"])
        if prev is None or r["init"] > prev:
            init_by_tech[r["tech"]] = r["init"]

    if not seen:
        return []

    by_tech: dict[str, list[ModelFix]] = defaultdict(list)
    for (tech, _tau), fix in seen.items():
        by_tech[tech].append(fix)

    tracks: list[ModelTrack] = []
    for tech, fixes in by_tech.items():
        family = MODEL_FAMILY.get(tech, "other")
        if len(fixes) < 2:
            continue
        fixes.sort(key=lambda f: f.hours_out)
        tracks.append(
            ModelTrack(
                tech_id=tech,
                label=MODEL_LABEL.get(tech, tech),
                family=family,
                init_cycle=_format_init_iso(init_by_tech.get(tech, "")),
                fixes=fixes,
            )
        )

    family_rank = {f: i for i, f in enumerate(FAMILY_ORDER)}
    tracks.sort(key=lambda t: (family_rank.get(t.family, 99), t.tech_id))
    return tracks


def list_available_cycles(
    atcf_id: str, *, limit: int = 8, refresh: bool = False,
) -> list[str]:
    parts = _split_atcf(atcf_id)
    if parts is None:
        return []
    basin, cy, year = parts
    payload = _download_adeck(basin, cy, year, refresh=refresh)
    if payload is None:
        return []
    cycles: set[str] = set()
    for raw in _iter_raw_lines(payload):
        if not raw or raw.startswith("#"):
            continue
        parts_row = raw.split(",", 4)
        if len(parts_row) < 4:
            continue
        ic = parts_row[2].strip()
        if len(ic) == 10 and ic.isdigit():
            cycles.add(ic)
    ordered = sorted(cycles, reverse=True)
    return [_format_init_iso(c) for c in ordered[:limit]]


_OFFICIAL_TECH_RANK = {"OFCL": 0, "OFCI": 1, "CARQ": 2}


def fetch_official_fixes(atcf_id: str, *, refresh: bool = False) -> list[OfficialFix]:
    parts = _split_atcf(atcf_id)
    if parts is None:
        return []
    basin, cy, year = parts
    payload = _download_adeck(basin, cy, year, refresh=refresh)
    if payload is None:
        return []
    latest = ""
    rows: list[dict] = []
    for r in _parse_lines(payload):
        if r["tech"] not in _OFFICIAL_TECH_RANK:
            continue
        ic = r["init"]
        if ic > latest:
            latest = ic
            rows = [r]
        elif ic == latest:
            rows.append(r)
    if not rows:
        return []
    by_tau: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_tau[r["tau"]].append(r)
    out: list[OfficialFix] = []
    for tau in sorted(by_tau):
        group = sorted(by_tau[tau], key=lambda r: _OFFICIAL_TECH_RANK.get(r["tech"], 9))
        pos = group[0]
        rmw = next((r["rmw_nm"] for r in group if r.get("rmw_nm")), None)
        bands: dict[int, tuple[int, int, int, int]] = {}
        for r in group:
            rad = r.get("rad")
            quads = r.get("quads")
            if rad in (34, 50, 64) and quads and any(q > 0 for q in quads):
                bands[rad] = quads
        out.append(
            OfficialFix(
                hours_out=tau,
                lat=pos["lat"],
                lon=pos["lon"],
                wind_kt=pos["wind_kt"],
                pressure_mb=pos["pressure_mb"],
                ty=pos.get("ty") or "",
                rmw_nm=float(rmw) if rmw else None,
                r34_quads=bands.get(34),
                r50_quads=bands.get(50),
                r64_quads=bands.get(64),
                init_cycle=latest,
            )
        )
    return out


__all__ = [
    "ENSEMBLE_FAMILIES",
    "FAMILY_ORDER",
    "MODEL_FAMILY",
    "MODEL_LABEL",
    "ModelFix",
    "ModelTrack",
    "OfficialFix",
    "fetch_model_tracks",
    "fetch_official_fixes",
    "list_available_cycles",
]
