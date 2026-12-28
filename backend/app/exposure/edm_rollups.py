"""Read persisted county/state rollups. Never opens the location Parquet."""

from __future__ import annotations

import json
from typing import Any

from app.exposure.rms_attributes import slices_to_wire

from app.db.database import get_session
from app.db.models import ExposureGeoRollupRecord, ExposureSnapshotRecord
from app.exposure.catalog import ExposureGeoRow
def list_rollups(
    *,
    programme_id: str | None = None,
    edm_name: str | None = None,
    grain: str = "county",
    peril: str | None = None,
) -> list[dict[str, Any]]:
    grain_n = (grain or "county").strip().lower()
    if grain_n not in {"county", "state"}:
        grain_n = "county"
    requested = (peril or "").strip().upper()
    match_perils: set[str] | None = None
    if requested:
        match_perils = {requested}
        # RMS ert_fast stores wildfire/fire TIV on FR. WF queries may read those rows
        # without rewriting the stored peril code.
        if requested == "WF":
            match_perils.add("FR")
        elif requested == "FR":
            match_perils.add("WF")
    with get_session() as db:
        q = db.query(ExposureGeoRollupRecord).filter(ExposureGeoRollupRecord.grain == grain_n)
        if programme_id:
            q = q.filter(ExposureGeoRollupRecord.programme_id == programme_id)
        if edm_name:
            q = q.filter(ExposureGeoRollupRecord.edm_name == edm_name)
        if match_perils:
            q = q.filter(ExposureGeoRollupRecord.peril.in_(sorted(match_perils)))
        rows = q.all()
        return [
            {
                "programmeId": r.programme_id,
                "edmName": r.edm_name,
                "portfolioId": r.portfolio_id,
                "peril": r.peril,
                "grain": r.grain,
                "geographyId": r.geography_id,
                "geoid": r.geoid,
                "name": r.name,
                "state": r.state,
                "tivM": r.tiv_m,
                "locationCount": r.location_count,
                "lat": r.lat,
                "lon": r.lon,
                "currency": r.currency or "USD",
                "attributeSlicesJson": r.attribute_slices_json or "[]",
            }
            for r in rows
        ]


def programme_has_location_snapshot(programme_id: str) -> bool:
    with get_session() as db:
        return (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == programme_id)
            .first()
            is not None
        )


def _filter_rollup_rows_by_contract(rows: list[dict[str, Any]], contract: Any) -> list[dict[str, Any]]:
    if contract is None:
        return rows
    from app.exposure.edm_lineage import active_exposure_spec_for_contract

    spec = active_exposure_spec_for_contract(contract)
    if not spec["hasExplicitSelection"]:
        # Never sum multiple distinct exposure databases (e.g. DEMO_* + RMS EDM + AIR CEDE)
        # together when no explicit LOSS_SOURCE run is ticked yet; select the single preferred DB.
        distinct_edms = sorted({str(r.get("edmName") or "").strip() for r in rows if str(r.get("edmName") or "").strip()})
        if len(distinct_edms) <= 1:
            return rows
        default_vendor = str(spec.get("defaultVendor") or "RMS").upper()
        non_demo = [e for e in distinct_edms if not e.startswith("DEMO_")]
        candidates = non_demo or distinct_edms
        candidate_rows = [r for r in rows if str(r.get("edmName") or "").strip() in set(candidates)]
        candidate_ccys = {(r.get("currency") or "USD") for r in candidate_rows if float(r.get("tivM") or 0.0) > 0}
        if len(candidate_ccys) > 1:
            # Preserve mixed-currency conflict so callers refuse to sum across currencies without FX.
            return candidate_rows
        preferred = [
            e
            for e in candidates
            if ("AIR" if "cede" in e.lower() else "RMS") == default_vendor
        ]
        chosen_edm = preferred[0] if preferred else candidates[0]
        return [r for r in rows if str(r.get("edmName") or "").strip() == chosen_edm]
    active_dbs = spec["activeExposureDbs"]
    if not active_dbs:
        return []
    default_vendor = str(spec.get("defaultVendor") or "RMS").upper()
    norm_peril = lambda p: "CS" if p == "SCS" else ("WF" if p == "FR" else p)

    matched_rows: list[tuple[str, dict[str, Any]]] = []
    for r in rows:
        edm = str(r.get("edmName") or "").strip()
        port = str(r.get("portfolioId") or "").strip()
        r_peril = norm_peril(str(r.get("peril") or "WS").strip().upper())
        matched_vendor: str | None = None
        for db_item in active_dbs:
            if str(db_item.get("edmName") or "").strip() != edm:
                continue
            req_port = str(db_item.get("portfolioId") or "").strip()
            if req_port and port and req_port != edm and req_port.lower() != "all portfolios":
                if port != req_port:
                    continue
            req_perils = {
                norm_peril(str(p).strip().upper())
                for p in (db_item.get("perils") or [])
                if str(p).strip() and str(p).strip().upper() != "ALL"
            }
            if req_perils and r_peril not in req_perils:
                continue
            matched_vendor = str(
                db_item.get("vendor") or ("AIR" if db_item.get("sourceType") == "air_cede" else "RMS")
            ).upper()
            break
        if matched_vendor is not None:
            matched_rows.append((matched_vendor, r))

    vendors_by_peril: dict[str, set[str]] = {}
    for v, r in matched_rows:
        rp = norm_peril(str(r.get("peril") or "WS").strip().upper())
        vendors_by_peril.setdefault(rp, set()).add(v)
    return [
        r
        for v, r in matched_rows
        if len(vendors_by_peril.get(norm_peril(str(r.get("peril") or "WS").strip().upper()), set())) <= 1
        or v == default_vendor
        or default_vendor not in vendors_by_peril.get(norm_peril(str(r.get("peril") or "WS").strip().upper()), set())
    ]


def programme_rollup_currencies(programme_id: str, *, contract: Any = None) -> set[str]:
    rows = _filter_rollup_rows_by_contract(list_rollups(programme_id=programme_id, grain="county"), contract)
    return {(r.get("currency") or "USD") for r in rows if float(r.get("tivM") or 0.0) > 0}


def geography_rows_for_programme(programme_id: str, *, contract: Any = None) -> list[ExposureGeoRow]:
    """County rows for the Exposure & Map page, one row per county per peril.

    When `contract` has explicitly ticked `LOSS_SOURCE` runs, only the exposure database(s)
    and portfolio(s) backing those ticked runs are included — unticked runs never leak onto
    the Exposure Map. Portfolios in the same county are summed; perils stay separate.
    """
    from app.exposure.overlays import county_industry_tiv_m

    rows = _filter_rollup_rows_by_contract(list_rollups(programme_id=programme_id, grain="county"), contract)
    acc: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        tiv = float(r["tivM"] or 0.0)
        if tiv <= 0:
            continue
        peril = r["peril"] or "WS"
        gid = r["geographyId"] or ""
        key = (gid, peril)
        slot = acc.get(key)
        if slot is None:
            slot = {
                "geographyId": gid,
                "name": r["name"] or gid,
                "state": r["state"] or "",
                "lat": float(r["lat"] or 0.0),
                "lon": float(r["lon"] or 0.0),
                "peril": peril,
                "tivM": tiv,
                "locationCount": int(r["locationCount"] or 0),
                "slices": {},
            }
            acc[key] = slot
        else:
            slot["tivM"] += tiv
            slot["locationCount"] += int(r["locationCount"] or 0)
        try:
            parsed = json.loads(r.get("attributeSlicesJson") or "[]")
        except json.JSONDecodeError:
            parsed = []
        for piece in parsed if isinstance(parsed, list) else []:
            slice_key = (
                piece.get("yearBuilt"),
                piece.get("construction"),
                piece.get("occupancy"),
                piece.get("stories"),
                piece.get("coastalBand"),
            )
            cell = slot["slices"].get(slice_key)
            tiv_piece = float(piece.get("tivM") or 0.0)
            loc_piece = float(piece.get("locationCount") or 0.0)
            if cell is None:
                slot["slices"][slice_key] = [tiv_piece, loc_piece]
            else:
                cell[0] += tiv_piece
                cell[1] += loc_piece
    out: list[ExposureGeoRow] = []
    for slot in acc.values():
        state = slot["state"]
        peril = slot["peril"]
        gid = slot["geographyId"]
        if state:
            country = "US"
            region = f"US-{state}"
        elif "-" in gid:
            region = gid.rsplit("-", 1)[0]
            country = region.split("-")[0]
        else:
            region = gid or "US"
            country = ""
        out.append(
            ExposureGeoRow(
                geography_id=gid,
                name=slot["name"] or gid,
                country=country,
                region=region,
                lat=float(slot["lat"] or 0.0),
                lon=float(slot["lon"] or 0.0),
                region_peril=f"{region}-{peril}" if region else peril,
                peril=peril,
                tiv_m=round(float(slot["tivM"]), 4),
                building_m=0.0,
                contents_m=0.0,
                bi_m=0.0,
                location_count=int(slot["locationCount"] or 0),
                location_count_provided=True,
                coastal_band="",
                industry_tiv_m=county_industry_tiv_m(gid),
                attribute_slices=slices_to_wire(slot["slices"]),
            )
        )
    return out


def compare_programme_exposure_sources(
    programme_id: str,
    *,
    peril: str | None = None,
    left_edm: str | None = None,
    right_edm: str | None = None,
) -> dict[str, Any]:
    """Compare two stored exposure databases (e.g. RMS EDM vs AIR CEDE) for the same programme.

    Aggregates county- and state-level Net Exposed Limit (`tiv_m`) per exposure database, computes
    total and percentage deltas, and returns the top divergent counties and states so underwriters
    can spot geocoding, financial-term, or portfolio-scope mismatches between RMS and AIR.
    """
    with get_session() as db:
        snaps = (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == programme_id)
            .all()
        )
        source_type_by_edm: dict[str, str] = {}
        ports_by_edm: dict[str, set[str]] = {}
        for s in snaps:
            if s.edm_name:
                source_type_by_edm.setdefault(s.edm_name, s.source_type or "ert_fast_parquet")
                ports_by_edm.setdefault(s.edm_name, set()).add(s.portfolio_id or s.portname or "")

    peril_filter = None if not peril or peril.strip().upper() == "ALL" else peril.strip().upper()
    county_rows = list_rollups(programme_id=programme_id, grain="county", peril=peril_filter)

    # Group per-EDM totals & county buckets (max across perils when peril=ALL, matching map convention)
    by_edm_county_peril: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for r in county_rows:
        edm = str(r.get("edmName") or "").strip()
        if not edm:
            continue
        gid = str(r.get("geographyId") or "")
        p = str(r.get("peril") or "WS").upper()
        slot = by_edm_county_peril.setdefault(edm, {}).setdefault(
            (gid, p),
            {
                "geographyId": gid,
                "name": r.get("name") or gid,
                "state": r.get("state") or "",
                "lat": float(r.get("lat") or 0.0),
                "lon": float(r.get("lon") or 0.0),
                "tivM": 0.0,
                "locationCount": 0,
                "perils": set(),
            },
        )
        slot["tivM"] += float(r.get("tivM") or 0.0)
        slot["locationCount"] += int(r.get("locationCount") or 0)
        slot["perils"].add(p)
        if not slot["lat"] and r.get("lat"):
            slot["lat"] = float(r.get("lat") or 0.0)
        if not slot["lon"] and r.get("lon"):
            slot["lon"] = float(r.get("lon") or 0.0)

    # Collapse (gid, peril) -> gid by taking max across perils when peril=ALL
    by_edm_county: dict[str, dict[str, dict[str, Any]]] = {}
    available_sources: list[dict[str, Any]] = []
    all_edms = sorted(set(by_edm_county_peril.keys()) | set(source_type_by_edm.keys()))
    for edm in all_edms:
        c_map: dict[str, dict[str, Any]] = {}
        for (gid, _p), val in by_edm_county_peril.get(edm, {}).items():
            prev = c_map.get(gid)
            if prev is None:
                c_map[gid] = {
                    **val,
                    "perils": set(val["perils"]),
                }
            else:
                merged_perils = set(prev["perils"]) | set(val["perils"])
                if val["tivM"] > prev["tivM"]:
                    c_map[gid] = {
                        **val,
                        "locationCount": max(int(prev["locationCount"]), int(val["locationCount"])),
                        "lat": float(val["lat"] or prev["lat"] or 0.0),
                        "lon": float(val["lon"] or prev["lon"] or 0.0),
                        "perils": merged_perils,
                    }
                else:
                    prev["locationCount"] = max(int(prev["locationCount"]), int(val["locationCount"]))
                    if not prev["lat"] and val["lat"]:
                        prev["lat"] = float(val["lat"])
                    if not prev["lon"] and val["lon"]:
                        prev["lon"] = float(val["lon"])
                    prev["perils"] = merged_perils
        by_edm_county[edm] = c_map
        tot_tiv = sum(v["tivM"] for v in c_map.values())
        tot_locs = sum(v["locationCount"] for v in c_map.values())
        available_sources.append(
            {
                "edmName": edm,
                "sourceType": source_type_by_edm.get(edm, "air_cede" if "cede" in edm.lower() else "ert_fast_parquet"),
                "portfolioIds": sorted(p for p in ports_by_edm.get(edm, set()) if p),
                "totalTivM": round(tot_tiv, 4),
                "locationCount": tot_locs,
            }
        )

    # Auto-pick an RMS EDM vs AIR CEDE pair if not explicitly specified
    resolved_left = (left_edm or "").strip() or None
    resolved_right = (right_edm or "").strip() or None
    if len(available_sources) >= 2:
        if not resolved_left or resolved_left not in by_edm_county:
            rms_cand = next((s["edmName"] for s in available_sources if s["sourceType"] != "air_cede"), None)
            resolved_left = rms_cand or available_sources[0]["edmName"]
        if not resolved_right or resolved_right not in by_edm_county or resolved_right == resolved_left:
            air_cand = next(
                (s["edmName"] for s in available_sources if s["sourceType"] == "air_cede" and s["edmName"] != resolved_left),
                None,
            )
            resolved_right = air_cand or next(
                (s["edmName"] for s in available_sources if s["edmName"] != resolved_left),
                None,
            )

    if not resolved_left or not resolved_right or resolved_left == resolved_right:
        return {
            "programmeId": programme_id,
            "peril": peril_filter or "ALL",
            "comparable": False,
            "availableSources": available_sources,
            "leftEdm": resolved_left,
            "rightEdm": resolved_right,
            "leftSourceType": source_type_by_edm.get(resolved_left or "", ""),
            "rightSourceType": source_type_by_edm.get(resolved_right or "", ""),
            "leftTotalTivM": round(sum(v["tivM"] for v in by_edm_county.get(resolved_left or "", {}).values()), 4),
            "rightTotalTivM": 0.0,
            "leftTotalLocations": sum(int(v["locationCount"]) for v in by_edm_county.get(resolved_left or "", {}).values()),
            "rightTotalLocations": 0,
            "deltaTivM": 0.0,
            "deltaPct": 0.0,
            "geographies": [],
            "topDivergentCounties": [],
            "byState": [],
        }

    left_map = by_edm_county.get(resolved_left, {})
    right_map = by_edm_county.get(resolved_right, {})
    all_gids = set(left_map.keys()) | set(right_map.keys())

    county_diffs: list[dict[str, Any]] = []
    state_acc: dict[str, list[float]] = {}
    for gid in all_gids:
        l_row = left_map.get(gid)
        r_row = right_map.get(gid)
        l_tiv = float(l_row["tivM"]) if l_row else 0.0
        r_tiv = float(r_row["tivM"]) if r_row else 0.0
        l_locs = int(l_row["locationCount"]) if l_row else 0
        r_locs = int(r_row["locationCount"]) if r_row else 0
        delta = r_tiv - l_tiv
        delta_pct = (delta / l_tiv * 100.0) if l_tiv > 1e-9 else (100.0 if r_tiv > 1e-9 else 0.0)
        raw_name = str((r_row or l_row or {}).get("name") or gid).strip()
        state = str((r_row or l_row or {}).get("state") or "").strip()
        if state and not raw_name.upper().endswith(f", {state.upper()}"):
            display_name = f"{raw_name}, {state}"
        else:
            display_name = raw_name
        lat = float((r_row or {}).get("lat") or (l_row or {}).get("lat") or 0.0)
        lon = float((r_row or {}).get("lon") or (l_row or {}).get("lon") or 0.0)
        if state:
            country = "US"
            region = f"US-{state}"
        elif "-" in gid:
            region = gid.rsplit("-", 1)[0]
            country = region.split("-")[0]
        else:
            region = gid or "US"
            country = ""
        perils = sorted(((l_row or {}).get("perils") or set()) | ((r_row or {}).get("perils") or set()))
        county_diffs.append(
            {
                "geographyId": gid,
                "name": display_name,
                "state": state,
                "country": country,
                "region": region,
                "lat": lat,
                "lon": lon,
                "perils": perils,
                "leftTivM": round(l_tiv, 4),
                "rightTivM": round(r_tiv, 4),
                "deltaTivM": round(delta, 4),
                "deltaPct": round(delta_pct, 2),
                "leftLocationCount": l_locs,
                "rightLocationCount": r_locs,
                "deltaLocationCount": r_locs - l_locs,
            }
        )
        if state:
            st = state_acc.setdefault(state, [0.0, 0.0])
            st[0] += l_tiv
            st[1] += r_tiv

    county_diffs.sort(key=lambda x: abs(x["deltaTivM"]), reverse=True)
    left_tot = sum(v["tivM"] for v in left_map.values())
    right_tot = sum(v["tivM"] for v in right_map.values())
    left_tot_locs = sum(int(v["locationCount"]) for v in left_map.values())
    right_tot_locs = sum(int(v["locationCount"]) for v in right_map.values())
    tot_delta = right_tot - left_tot
    tot_delta_pct = (tot_delta / left_tot * 100.0) if left_tot > 1e-9 else (100.0 if right_tot > 1e-9 else 0.0)

    by_state = [
        {
            "state": st,
            "leftTivM": round(vals[0], 4),
            "rightTivM": round(vals[1], 4),
            "deltaTivM": round(vals[1] - vals[0], 4),
            "deltaPct": round(((vals[1] - vals[0]) / vals[0] * 100.0) if vals[0] > 1e-9 else (100.0 if vals[1] > 1e-9 else 0.0), 2),
        }
        for st, vals in sorted(state_acc.items(), key=lambda kv: abs(kv[1][1] - kv[1][0]), reverse=True)
    ]

    return {
        "programmeId": programme_id,
        "peril": peril_filter or "ALL",
        "comparable": True,
        "availableSources": available_sources,
        "leftEdm": resolved_left,
        "rightEdm": resolved_right,
        "leftSourceType": source_type_by_edm.get(resolved_left, "ert_fast_parquet"),
        "rightSourceType": source_type_by_edm.get(resolved_right, "air_cede"),
        "leftTotalTivM": round(left_tot, 4),
        "rightTotalTivM": round(right_tot, 4),
        "leftTotalLocations": left_tot_locs,
        "rightTotalLocations": right_tot_locs,
        "deltaTivM": round(tot_delta, 4),
        "deltaPct": round(tot_delta_pct, 2),
        "geographies": county_diffs,
        "topDivergentCounties": county_diffs[:15],
        "byState": by_state[:20],
    }
