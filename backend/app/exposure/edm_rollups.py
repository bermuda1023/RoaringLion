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


def programme_rollup_currencies(programme_id: str) -> set[str]:
    rows = list_rollups(programme_id=programme_id, grain="county")
    return {(r.get("currency") or "USD") for r in rows if float(r.get("tivM") or 0.0) > 0}


def geography_rows_for_programme(programme_id: str) -> list[ExposureGeoRow]:
    """County rows for the Exposure & Map page, one row per county per peril.

    Portfolios in the same county are summed. Perils stay separate so the view
    can still take max-across-perils at geography grain.
    """
    from app.exposure.overlays import county_industry_tiv_m

    rows = list_rollups(programme_id=programme_id, grain="county")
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
