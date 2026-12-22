"""Ingest an ert_fast Location Parquet and persist county/state net TIV rollups.

The uploaded table is scanned in batches. Location rows are rewritten into
per-client / EDM / portfolio Parquet partitions. The Exposure & Map page reads
the persisted rollups, never the location table.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from app.db.database import get_session
from app.db.models import (
    ExposureDatabaseRecord,
    ExposureGeoRollupRecord,
    ExposureSnapshotRecord,
)
from app.exposure.edm_adapter import adapter_for

# One writer at a time for a programme's location rows. The background demo
# seed and a user upload both take this lock around the database write, so an
# upload cannot land between the seed's check and its insert.
EXPOSURE_WRITE_LOCK = threading.RLock()
from app.exposure.edm_geo import county_centroid, geography_id_for, normalize_geoid
from app.exposure.edm_schema import (
    ALLOWED_SOURCE_TYPES,
    COUNTY_ALIASES,
    COUNTYCODE_ALIASES,
    ERT_PERILS,
    LAT_ALIASES,
    LOCATION_ID_ALIASES,
    LON_ALIASES,
    PORTID_ALIASES,
    PORTNAME_ALIASES,
    PORTNUM_ALIASES,
    SCAN_BATCH_SIZE,
    SOURCE_ERT_FAST,
    STATE_ALIASES,
    STATECODE_ALIASES,
    dollars_to_millions,
    first_present,
    gross_tiv_column,
    net_tiv_column,
)
from app.exposure.edm_store import (
    PartitionWriter,
    file_sha256,
    manifest_path_for,
    parquet_path_for,
    parquet_schema_names,
    write_manifest,
)
from app.models.domain import BreadcrumbStep
from app.services.lineage import LineageRegistry, canonical_hash


def _alias(names: list[str], aliases: tuple[str, ...]) -> str | None:
    lower = {n.lower(): n for n in names}
    for alias in aliases:
        if alias in names:
            return alias
        hit = lower.get(alias.lower())
        if hit:
            return hit
    return None


STORED_LOCATION_COLUMNS = [
    "LOCID",
    "LATITUDE",
    "LONGITUDE",
    "STATE",
    "STATECODE",
    "COUNTY",
    "COUNTYCODE",
    "GEOID",
    "PORTID",
    "PORTNUM",
    "PORTNAME",
] + [net_tiv_column(p) for p in ERT_PERILS] + [gross_tiv_column(p) for p in ERT_PERILS]


class IngestError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _resolve_columns(names: list[str]) -> dict[str, str | None]:
    return {
        "locid": first_present(names, LOCATION_ID_ALIASES),
        "lat": first_present(names, LAT_ALIASES),
        "lon": first_present(names, LON_ALIASES),
        "state": first_present(names, STATE_ALIASES),
        "statecode": first_present(names, STATECODE_ALIASES),
        "county": first_present(names, COUNTY_ALIASES),
        "countycode": first_present(names, COUNTYCODE_ALIASES),
        "portid": first_present(names, PORTID_ALIASES),
        "portnum": first_present(names, PORTNUM_ALIASES),
        "portname": first_present(names, PORTNAME_ALIASES),
    }


def _peril_source_columns(names: list[str]) -> dict[str, tuple[str | None, str | None]]:
    available = set(names)
    lower = {n.lower(): n for n in names}
    out: dict[str, tuple[str | None, str | None]] = {}
    for prefix in ERT_PERILS:
        net = net_tiv_column(prefix)
        gross = gross_tiv_column(prefix)
        net_hit = net if net in available else lower.get(net.lower())
        gross_hit = gross if gross in available else lower.get(gross.lower())
        out[prefix] = (net_hit, gross_hit)
    return out


def _location_schema() -> pa.Schema:
    fields = [
        pa.field("LOCID", pa.string()),
        pa.field("LATITUDE", pa.float64()),
        pa.field("LONGITUDE", pa.float64()),
        pa.field("STATE", pa.string()),
        pa.field("STATECODE", pa.string()),
        pa.field("COUNTY", pa.string()),
        pa.field("COUNTYCODE", pa.string()),
        pa.field("GEOID", pa.string()),
        pa.field("PORTID", pa.string()),
        pa.field("PORTNUM", pa.string()),
        pa.field("PORTNAME", pa.string()),
    ]
    for prefix in ERT_PERILS:
        fields.append(pa.field(net_tiv_column(prefix), pa.float64()))
        fields.append(pa.field(gross_tiv_column(prefix), pa.float64()))
    return pa.schema(fields)


def _portfolio_key(portnum: str, portid: str, portname: str, fallback: str) -> str:
    """Prefer PORTNUM so recipe portfolioNums match the ingested snapshot key."""
    return portnum or portid or portname or fallback or ""


def demo_edm_name(programme_id: str) -> str:
    """Database name of the one-time demo location file for a programme."""
    return f"DEMO_{(programme_id or '').strip()}"


def _delete_demo_rows(db, programme_id: str) -> None:
    """Drop the seeded location file inside the caller's session. Does not commit."""
    pid = (programme_id or "").strip()
    if not pid:
        return
    edm = demo_edm_name(pid)
    snaps = (
        db.query(ExposureSnapshotRecord)
        .filter(
            ExposureSnapshotRecord.programme_id == pid,
            ExposureSnapshotRecord.edm_name == edm,
        )
        .all()
    )
    for snap in snaps:
        db.query(ExposureGeoRollupRecord).filter(
            ExposureGeoRollupRecord.snapshot_id == snap.snapshot_id
        ).delete()
        db.delete(snap)
    catalog = db.get(ExposureDatabaseRecord, edm)
    if catalog is not None:
        db.delete(catalog)


def discard_demo_exposure(programme_id: str) -> None:
    """Remove the seeded location file for one programme. A user upload calls this."""
    pid = (programme_id or "").strip()
    if not pid:
        return
    with get_session() as db:
        _delete_demo_rows(db, pid)
        db.commit()


def programme_has_non_demo_snapshot(programme_id: str) -> bool:
    """True when a stored location file for this programme is not the demo file."""
    pid = (programme_id or "").strip()
    if not pid:
        return False
    expected = demo_edm_name(pid)
    with get_session() as db:
        row = (
            db.query(ExposureSnapshotRecord.snapshot_id)
            .filter(
                ExposureSnapshotRecord.programme_id == pid,
                ExposureSnapshotRecord.edm_name != expected,
            )
            .first()
        )
    return row is not None


def source_filename_for_programme(programme_id: str) -> str:
    """Newest uploaded file name stored on a snapshot. Blank when none was recorded."""
    pid = (programme_id or "").strip()
    if not pid:
        return ""
    with get_session() as db:
        rows = (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == pid)
            .all()
        )
        best = ""
        best_at = None
        for snap in rows:
            try:
                manifest = json.loads(snap.manifest_json or "{}")
            except json.JSONDecodeError:
                continue
            name = str(manifest.get("source_filename") or "").strip()
            if not name:
                continue
            stamp = snap.ingested_at
            if best_at is None or (stamp is not None and stamp >= best_at):
                best = Path(name).name
                best_at = stamp
        return best


def ingest_ert_fast_parquet(
    source_path: Path,
    *,
    edm_name: str,
    programme_id: str | None = None,
    cedent_name: str = "",
    client_key: str | None = None,
    currency: str = "USD",
    valuation_date: str = "",
    source_type: str = SOURCE_ERT_FAST,
    portfolio_id: str | None = None,
    portname: str | None = None,
    keep_demo: bool = False,
    source_filename: str = "",
) -> dict[str, Any]:
    """Normalize, partition, roll up, and catalog one Location Parquet."""
    edm = (edm_name or "").strip()
    if not edm:
        raise IngestError("edm_name is required.")
    kind = (source_type or SOURCE_ERT_FAST).strip() or SOURCE_ERT_FAST
    if kind not in ALLOWED_SOURCE_TYPES:
        raise IngestError(f"Unsupported source_type '{kind}'.")
    if not source_path.exists():
        raise IngestError(f"Location Parquet not found: {source_path}")

    names = parquet_schema_names(source_path)
    cols = _resolve_columns(names)
    if not cols["lat"] or not cols["lon"]:
        raise IngestError("Location Parquet must include LATITUDE and LONGITUDE.")
    if not cols["locid"]:
        raise IngestError("Location Parquet must include LOCID.")
    from app.exposure.rms_attributes import (
        COAST_ALIASES,
        CONSTR_CODE_ALIASES,
        CONSTR_SCHEME_ALIASES,
        CONSTR_TEXT_ALIASES,
        OCC_CODE_ALIASES,
        OCC_SCHEME_ALIASES,
        OCC_TEXT_ALIASES,
        STORIES_ALIASES,
        YEAR_ALIASES,
        classify_attribute_row,
        slice_key,
        slices_to_wire,
    )

    peril_cols = _peril_source_columns(names)
    # Cyber has no ert_fast column. Keep CY_EXPLIM_NET when a file actually has it
    # so those county dollars are not dropped on the floor.
    for prefix in ("CY",):
        net_name = f"{prefix}_EXPLIM_NET"
        gross_name = f"{prefix}_TOTAL_TIV"
        lower = {n.lower(): n for n in names}
        net_hit = net_name if net_name in names else lower.get(net_name.lower())
        gross_hit = gross_name if gross_name in names else lower.get(gross_name.lower())
        if net_hit or gross_hit:
            peril_cols[prefix] = (net_hit, gross_hit)
    geoid_col = _alias(names, ("GEOID", "GeoId", "geographyId"))
    attr_cols = {
        "year": _alias(names, YEAR_ALIASES),
        "stories": _alias(names, STORIES_ALIASES),
        "constr_scheme": _alias(names, CONSTR_SCHEME_ALIASES),
        "constr_code": _alias(names, CONSTR_CODE_ALIASES),
        "constr_text": _alias(names, CONSTR_TEXT_ALIASES),
        "occ_scheme": _alias(names, OCC_SCHEME_ALIASES),
        "occ_code": _alias(names, OCC_CODE_ALIASES),
        "occ_text": _alias(names, OCC_TEXT_ALIASES),
        "dist_coast": _alias(names, COAST_ALIASES),
    }
    if not any(net or gross for net, gross in peril_cols.values()):
        raise IngestError(
            "Location Parquet must include ert_fast peril TIV columns "
            "(for example WS_EXPLIM_NET or WS_TOTAL_TIV)."
        )

    client = (client_key or cedent_name or programme_id or "client").strip()
    schema = _location_schema()
    writers: dict[str, PartitionWriter] = {}
    port_names: dict[str, str] = {}
    # peril -> portfolio -> county key -> [tiv_m, loc_count, name, usps, lat, lon]
    county_acc: dict[str, dict[str, dict[str, list[Any]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(lambda: [0.0, 0, "", "", 0.0, 0.0]))
    )
    state_acc: dict[str, dict[str, dict[str, list[Any]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
    )
    port_counts: dict[str, int] = defaultdict(int)
    port_geocoded: dict[str, int] = defaultdict(int)
    port_nums: dict[str, int] = {}
    port_tiv_max: dict[str, float] = defaultdict(float)
    peril_port_tiv: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    # portfolio -> peril -> geoid -> slice key -> [tiv_m, location_count]
    slice_acc: dict[str, dict[str, dict[str, dict[tuple, list[float]]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(dict))
    )

    needed = [c for c in cols.values() if c]
    needed.extend(c for c in attr_cols.values() if c)
    for net, gross in peril_cols.values():
        if net:
            needed.append(net)
        if gross:
            needed.append(gross)
    needed = list(dict.fromkeys(needed))
    if geoid_col and geoid_col not in needed:
        needed.append(geoid_col)

    pf = pq.ParquetFile(source_path)
    for batch in pf.iter_batches(batch_size=SCAN_BATCH_SIZE, columns=needed):
        n = batch.num_rows
        locids = batch.column(cols["locid"]).to_pylist()
        lats = batch.column(cols["lat"]).to_pylist()
        lons = batch.column(cols["lon"]).to_pylist()
        states = batch.column(cols["state"]).to_pylist() if cols["state"] else [""] * n
        statecodes = batch.column(cols["statecode"]).to_pylist() if cols["statecode"] else [""] * n
        counties = batch.column(cols["county"]).to_pylist() if cols["county"] else [""] * n
        countycodes = batch.column(cols["countycode"]).to_pylist() if cols["countycode"] else [""] * n
        portids = batch.column(cols["portid"]).to_pylist() if cols["portid"] else [""] * n
        portnums = batch.column(cols["portnum"]).to_pylist() if cols["portnum"] else [""] * n
        portnames = batch.column(cols["portname"]).to_pylist() if cols["portname"] else [""] * n
        geoids = batch.column(geoid_col).to_pylist() if geoid_col else [""] * n
        peril_values: dict[str, list[float]] = {}
        for prefix, (net_col, gross_col) in peril_cols.items():
            chosen = net_col or gross_col
            raw = batch.column(chosen).to_pylist() if chosen else [0.0] * n
            peril_values[prefix] = [dollars_to_millions(v) for v in raw]
            if net_col and gross_col and net_col != gross_col:
                # Keep gross dollars on the stored table for later adapters.
                pass
        gross_values: dict[str, list[float]] = {}
        for prefix, (_net_col, gross_col) in peril_cols.items():
            raw = batch.column(gross_col).to_pylist() if gross_col else [0.0] * n
            gross_values[prefix] = [dollars_to_millions(v) for v in raw]
        attr_values = {
            key: (batch.column(col).to_pylist() if col else [None] * n)
            for key, col in attr_cols.items()
        }

        buckets: dict[str, dict[str, list[Any]]] = {}
        for i in range(n):
            pnum_raw = _as_str(portnums[i])
            if pnum_raw.endswith(".0"):
                pnum_raw = pnum_raw[:-2]
            pid = _portfolio_key(pnum_raw, _as_str(portids[i]), _as_str(portnames[i]), portfolio_id or "")
            if not pid:
                raise IngestError("Each location row needs PORTNUM, PORTID, or PORTNAME.")
            pname = _as_str(portnames[i]) or (portname or "") or pid
            if pnum_raw.isdigit():
                port_nums[pid] = int(pnum_raw)
            elif pid.isdigit():
                port_nums[pid] = int(pid)
            port_names[pid] = pname
            geoid, usps, county_name = normalize_geoid(
                state=_as_str(states[i]),
                statecode=_as_str(statecodes[i]),
                county=_as_str(counties[i]),
                countycode=_as_str(countycodes[i]),
            )
            supplied_geoid = _as_str(geoids[i])
            if not geoid and supplied_geoid:
                geoid = supplied_geoid
                usps = ""
            slot = buckets.setdefault(pid, {name: [] for name in STORED_LOCATION_COLUMNS})
            slot["LOCID"].append(_as_str(locids[i]))
            slot["LATITUDE"].append(float(lats[i] or 0.0))
            slot["LONGITUDE"].append(float(lons[i] or 0.0))
            slot["STATE"].append(_as_str(states[i]))
            slot["STATECODE"].append(_as_str(statecodes[i]) or usps)
            slot["COUNTY"].append(county_name or _as_str(counties[i]))
            slot["COUNTYCODE"].append(_as_str(countycodes[i]))
            slot["GEOID"].append(geoid)
            slot["PORTID"].append(_as_str(portids[i]) or pid)
            slot["PORTNUM"].append(pnum_raw or pid)
            slot["PORTNAME"].append(pname)
            lat_v = float(lats[i] or 0.0)
            lon_v = float(lons[i] or 0.0)
            if lat_v != 0.0 or lon_v != 0.0:
                port_geocoded[pid] += 1
            loc_max = 0.0
            for prefix in peril_values:
                net_m = float(peril_values[prefix][i])
                if prefix in ERT_PERILS:
                    # Partitioned files store platform $M so shape scans do not reconvert.
                    slot[net_tiv_column(prefix)].append(net_m)
                    slot[gross_tiv_column(prefix)].append(float(gross_values.get(prefix, [0.0] * n)[i]))
                if net_m > loc_max:
                    loc_max = net_m
                if net_m:
                    peril_port_tiv[pid][prefix] += net_m
                    if geoid:
                        cell = county_acc[pid][prefix][geoid]
                        cell[0] += net_m
                        cell[1] += 1
                        cell[2] = county_name or cell[2]
                        cell[3] = usps or cell[3]
                        if not cell[4] and not cell[5]:
                            cell[4] = lat_v
                            cell[5] = lon_v
                    if usps:
                        st = state_acc[pid][prefix][usps]
                        st[0] += net_m
                        st[1] += 1
            labels = classify_attribute_row(
                year=attr_values["year"][i],
                stories=attr_values["stories"][i],
                constr_scheme=attr_values["constr_scheme"][i],
                constr_code=attr_values["constr_code"][i],
                constr_text=attr_values["constr_text"][i],
                occ_scheme=attr_values["occ_scheme"][i],
                occ_code=attr_values["occ_code"][i],
                occ_text=attr_values["occ_text"][i],
                dist_coast=attr_values["dist_coast"][i],
            )
            key = slice_key(labels)
            if geoid and any(labels.values()):
                for prefix in peril_values:
                    net_m = float(peril_values[prefix][i])
                    if not net_m:
                        continue
                    bucket = slice_acc[pid][prefix][geoid]
                    cell = bucket.get(key)
                    if cell is None:
                        bucket[key] = [net_m, 1.0]
                    else:
                        cell[0] += net_m
                        cell[1] += 1.0
            port_counts[pid] += 1
            if loc_max > port_tiv_max[pid]:
                # Track max-across-perils at location grain, then sum below.
                pass
            port_tiv_max[pid] += loc_max

        for pid, data in buckets.items():
            writer = writers.get(pid)
            if writer is None:
                dest = parquet_path_for(client, edm, pid, programme_id)
                if dest.exists():
                    dest.unlink()
                writer = PartitionWriter(dest, schema)
                writers[pid] = writer
            table = pa.Table.from_pydict(data, schema=schema)
            writer.write_table(table)

    if not writers:
        raise IngestError("Location Parquet contained no rows.")

    ingested_at = _utcnow()
    source_hash = file_sha256(source_path)
    snapshots: list[dict[str, Any]] = []
    portfolios_wire: list[dict[str, Any]] = []

    with EXPOSURE_WRITE_LOCK, get_session() as db:
        if programme_id and keep_demo and programme_has_non_demo_snapshot(programme_id):
            raise IngestError("A location upload is already stored for this programme.")
        if programme_id and not keep_demo:
            # Same transaction as the new rows. A failed write rolls this back,
            # so the demo file is still there.
            _delete_demo_rows(db, programme_id)
            db.flush()
        for pid, writer in writers.items():
            writer.close()
            dest = writer.path
            pname = port_names.get(pid, pid)
            snap_id = f"snap-{uuid.uuid4().hex[:12]}"
            existing = (
                db.query(ExposureSnapshotRecord)
                .filter(
                    ExposureSnapshotRecord.client_key == client,
                    ExposureSnapshotRecord.edm_name == edm,
                    ExposureSnapshotRecord.portfolio_id == pid,
                    ExposureSnapshotRecord.programme_id == programme_id,
                )
                .one_or_none()
            )
            if existing is not None:
                db.query(ExposureGeoRollupRecord).filter(
                    ExposureGeoRollupRecord.snapshot_id == existing.snapshot_id
                ).delete()
                db.delete(existing)
                db.flush()

            perils_present = sorted(
                prefix
                for prefix, tiv in peril_port_tiv[pid].items()
                if tiv > 0
            )
            manifest = {
                "edm_name": edm,
                "portfolio_id": pid,
                "portname": pname,
                "programme_id": programme_id,
                "client_key": client,
                "peril": perils_present,
                "source_type": kind,
                "ingested_at": ingested_at.isoformat(),
                "content_hash": source_hash,
                "location_count": port_counts[pid],
                "currency": currency or "USD",
                "valuation_date": valuation_date,
                "parquet_path": str(dest),
                "source_filename": (source_filename or "").strip(),
            }
            write_manifest(manifest_path_for(client, edm, pid, programme_id), manifest)
            rec = ExposureSnapshotRecord(
                snapshot_id=snap_id,
                programme_id=programme_id,
                client_key=client,
                edm_name=edm,
                portfolio_id=pid,
                portname=pname,
                source_type=kind,
                parquet_path=str(dest),
                manifest_json=json.dumps(manifest),
                content_hash=source_hash,
                location_count=port_counts[pid],
                currency=currency or "USD",
                ingested_at=ingested_at,
            )
            db.add(rec)

            county_max: dict[str, dict[str, Any]] = {}
            for prefix, counties in county_acc[pid].items():
                plat = prefix
                for geoid, (tiv_m, loc_n, cname, usps, row_lat, row_lon) in counties.items():
                    lat, lon = county_centroid(geoid) if usps else (0.0, 0.0)
                    if lat == 0.0 and lon == 0.0:
                        lat, lon = float(row_lat or 0.0), float(row_lon or 0.0)
                    gid = geography_id_for(usps, geoid) if usps else geoid
                    db.add(
                        ExposureGeoRollupRecord(
                            rollup_id=f"{snap_id}:county:{plat}:{geoid}",
                            snapshot_id=snap_id,
                            programme_id=programme_id,
                            edm_name=edm,
                            portfolio_id=pid,
                            peril=plat,
                            grain="county",
                            geography_id=gid,
                            geoid=geoid,
                            name=f"{cname}, {usps}" if cname and usps else (cname or geoid),
                            state=usps,
                            tiv_m=round(float(tiv_m), 6),
                            location_count=int(loc_n),
                            lat=lat,
                            lon=lon,
                            currency=currency or "USD",
                            attribute_slices_json=json.dumps(
                                slices_to_wire(slice_acc[pid][prefix].get(geoid, {}))
                            ),
                        )
                    )
                    prev = county_max.get(geoid)
                    if prev is None or float(tiv_m) > float(prev["tivM"]):
                        county_max[geoid] = {
                            "county": cname or geoid,
                            "state": usps,
                            "geoid": geoid,
                            "geographyId": gid,
                            "tivM": round(float(tiv_m), 6),
                            "locationCount": int(loc_n),
                        }
            county_rows_for_port = list(county_max.values())
            for prefix, states in state_acc[pid].items():
                plat = prefix
                for usps, (tiv_m, loc_n) in states.items():
                    db.add(
                        ExposureGeoRollupRecord(
                            rollup_id=f"{snap_id}:state:{plat}:{usps}",
                            snapshot_id=snap_id,
                            programme_id=programme_id,
                            edm_name=edm,
                            portfolio_id=pid,
                            peril=plat,
                            grain="state",
                            geography_id=f"US-{usps}",
                            geoid=usps,
                            name=usps,
                            state=usps,
                            tiv_m=round(float(tiv_m), 6),
                            location_count=int(loc_n),
                            lat=0.0,
                            lon=0.0,
                            currency=currency or "USD",
                        )
                    )

            port_num = port_nums.get(pid)
            geo_pct = (
                round(100.0 * port_geocoded[pid] / port_counts[pid], 2) if port_counts[pid] else 0.0
            )
            portfolios_wire.append(
                {
                    "portfolio_num": port_num if port_num and port_num >= 1 else 1,
                    "portfolio_code": pid,
                    "name": pname,
                    "tiv_m": round(float(port_tiv_max[pid]), 4),
                    "location_count": int(port_counts[pid]),
                    "geocoding_pct": geo_pct,
                    "supported_perils": perils_present,
                    "counties": county_rows_for_port,
                    "peril_tiv_m": {
                        prefix: round(float(tiv), 4)
                        for prefix, tiv in peril_port_tiv[pid].items()
                    },
                }
            )
            snapshots.append(
                {
                    "snapshotId": snap_id,
                    "edmName": edm,
                    "portfolioId": pid,
                    "portname": pname,
                    "programmeId": programme_id,
                    "clientKey": client,
                    "peril": perils_present,
                    "sourceType": kind,
                    "ingestedAt": ingested_at.isoformat(),
                    "contentHash": source_hash,
                    "locationCount": port_counts[pid],
                    "currency": currency or "USD",
                    "valuationDate": valuation_date,
                }
            )

        catalog_name = edm
        catalog = db.get(ExposureDatabaseRecord, edm)
        if catalog is not None and programme_id and catalog.programme_id and catalog.programme_id != programme_id:
            catalog_name = f"{programme_id}::{edm}"
            catalog = db.get(ExposureDatabaseRecord, catalog_name)
        if catalog is None:
            catalog = ExposureDatabaseRecord(db_name=catalog_name)
            db.add(catalog)
        catalog.vendor_format = "RMS_EDM"
        catalog.cedent_name = cedent_name or catalog.cedent_name
        catalog.programme_id = programme_id or catalog.programme_id
        catalog.valuation_date = valuation_date
        catalog.currency = currency or catalog.currency or "USD"
        catalog.portfolios_json = json.dumps(portfolios_wire)
        catalog.content_hash = canonical_hash({"edm": edm, "hash": source_hash, "ports": portfolios_wire})
        catalog.updated_at = ingested_at
        db.commit()

    if programme_id and not keep_demo:
        from app.exposure.stored_exposure import clear_seeded_demo

        clear_seeded_demo(programme_id)

    payload = {
        "edmName": edm,
        "programmeId": programme_id,
        "sourceType": kind,
        "contentHash": source_hash,
        "currency": currency or "USD",
        "ingestedAt": ingested_at.isoformat(),
        "snapshots": snapshots,
        "portfolios": [
            {
                "portfolioNum": p["portfolio_num"],
                "portfolioCode": p["portfolio_code"],
                "name": p["name"],
                "tivM": p["tiv_m"],
                "locationCount": p["location_count"],
                "geocodingPct": p["geocoding_pct"],
                "supportedPerils": p["supported_perils"],
                "currency": currency or "USD",
            }
            for p in portfolios_wire
        ],
        "locationCount": sum(port_counts.values()),
    }
    recorded = LineageRegistry(persist=True).record_manifest(
        run_type="EDM_LOCATION_INGEST",
        input_hashes={"parquet": source_hash},
        parameters={"edmName": edm, "programmeId": programme_id, "sourceType": kind, "currency": currency or "USD"},
        output_payload=payload,
        programme_id=programme_id,
        summary="Demo location file seeded" if keep_demo else "Exposure locations uploaded",
        breadcrumb=[
            BreadcrumbStep(entity_type="edm", entity_id=edm, label="EDM", content_hash=source_hash),
            *[
                BreadcrumbStep(
                    entity_type="portfolio",
                    entity_id=f"{edm}:{snap['portfolioId']}",
                    label="Portfolio",
                    content_hash=source_hash,
                )
                for snap in snapshots
            ],
        ],
    )
    payload["manifestId"] = recorded.manifest_id
    payload["breadcrumb"] = [step.model_dump(by_alias=True) for step in recorded.breadcrumb]
    return payload


def ingest_from_adapter(
    *,
    source_type: str,
    source_path: Path | None,
    dest_dir: Path,
    **kwargs: Any,
) -> dict[str, Any]:
    adapter = adapter_for(source_type, source_path)
    dest = dest_dir / "incoming.parquet"
    parquet = adapter.materialize_parquet(dest)
    return ingest_ert_fast_parquet(parquet, source_type=adapter.source_type, **kwargs)
