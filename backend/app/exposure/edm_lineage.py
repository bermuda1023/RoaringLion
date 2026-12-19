"""Resolve Programme → EDM → Portfolio → Peril → Loss Run / YELT lineage."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from app.db.database import get_session
from app.db.models import ExposureLineageRecord, ExposureSnapshotRecord, ProgrammeModelRecipeRecord
from app.exposure.edm_schema import SOURCE_ERT_FAST, platform_peril


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _snapshot_hash(snapshot_id: str | None) -> str:
    if not snapshot_id:
        return ""
    with get_session() as db:
        snap = db.get(ExposureSnapshotRecord, snapshot_id)
        return (snap.content_hash if snap else "") or ""


def _link_to_dict(rec: ExposureLineageRecord) -> dict[str, Any]:
    return {
        "linkId": rec.link_id,
        "programmeId": rec.programme_id,
        "edmName": rec.edm_name,
        "portfolioId": rec.portfolio_id,
        "portname": rec.portname,
        "peril": rec.peril,
        "yeltId": rec.yelt_id,
        "lossRunId": rec.loss_run_id,
        "sourceType": rec.source_type,
        "snapshotId": rec.snapshot_id,
        "contentHash": _snapshot_hash(rec.snapshot_id),
        "ingestedAt": rec.ingested_at.isoformat() if rec.ingested_at else "",
    }


def save_lineage_links(
    programme_id: str,
    links: list[dict[str, Any]],
    *,
    replace: bool = True,
) -> list[dict[str, Any]]:
    pid = (programme_id or "").strip()
    if not pid:
        raise ValueError("programme_id is required.")
    now = _utcnow()
    with get_session() as db:
        if replace:
            db.query(ExposureLineageRecord).filter(ExposureLineageRecord.programme_id == pid).delete()
        stored: list[ExposureLineageRecord] = []
        for raw in links:
            peril = platform_peril(str(raw.get("peril") or raw.get("perilCode") or ""))
            edm = str(raw.get("edm_name") or raw.get("edmName") or "").strip()
            portfolio_id = str(raw.get("portfolio_id") or raw.get("portfolioId") or raw.get("portname") or "").strip()
            if not edm or not portfolio_id or not peril:
                raise ValueError("Each lineage link needs edmName, portfolioId, and peril.")
            snap = (
                db.query(ExposureSnapshotRecord)
                .filter(ExposureSnapshotRecord.programme_id == pid)
                .filter(ExposureSnapshotRecord.edm_name == edm)
                .filter(
                    (ExposureSnapshotRecord.portfolio_id == portfolio_id)
                    | (ExposureSnapshotRecord.portname == portfolio_id)
                )
                .first()
            )
            rec = ExposureLineageRecord(
                link_id=f"elin-{uuid.uuid4().hex[:12]}",
                programme_id=pid,
                edm_name=edm,
                portfolio_id=portfolio_id,
                portname=str(raw.get("portname") or raw.get("portName") or (snap.portname if snap else "")),
                peril=peril,
                yelt_id=(str(raw.get("yelt_id") or raw.get("yeltId") or "").strip() or None),
                loss_run_id=(str(raw.get("loss_run_id") or raw.get("lossRunId") or "").strip() or None),
                source_type=str(raw.get("source_type") or raw.get("sourceType") or (snap.source_type if snap else SOURCE_ERT_FAST)),
                snapshot_id=snap.snapshot_id if snap else None,
                ingested_at=snap.ingested_at if snap else now,
            )
            db.add(rec)
            stored.append(rec)
        db.commit()
        return [_link_to_dict(r) for r in stored]


def list_lineage_links(programme_id: str) -> list[dict[str, Any]]:
    with get_session() as db:
        rows = (
            db.query(ExposureLineageRecord)
            .filter(ExposureLineageRecord.programme_id == programme_id)
            .order_by(ExposureLineageRecord.peril.asc(), ExposureLineageRecord.portfolio_id.asc())
            .all()
        )
        return [_link_to_dict(r) for r in rows]


def _recipe_links(programme_id: str) -> list[dict[str, Any]]:
    """Fall back to peril_runs already stored on the programme recipe."""
    with get_session() as db:
        recipe = db.get(ProgrammeModelRecipeRecord, programme_id)
        if recipe is None:
            return []
        try:
            runs = json.loads(recipe.peril_runs_json or "[]")
        except json.JSONDecodeError:
            return []
    out: list[dict[str, Any]] = []
    if not isinstance(runs, list):
        return out
    for run in runs:
        if not isinstance(run, dict):
            continue
        edm = str(run.get("edm_database_name") or run.get("edmDatabaseName") or "").strip()
        ports = run.get("portfolio_nums") or run.get("portfolioNums") or []
        perils = run.get("perils") or []
        if not perils:
            continue
        yelt = run.get("output_sim_set_id") or run.get("outputSimSetId")
        if not edm or not isinstance(ports, list):
            continue
        for port in ports:
            for peril in perils:
                plat = platform_peril(str(peril))
                if plat == "ALL":
                    continue
                out.append(
                    {
                        "linkId": "",
                        "programmeId": programme_id,
                        "edmName": edm,
                        "portfolioId": str(port),
                        "portname": "",
                        "peril": plat,
                        "yeltId": yelt,
                        "lossRunId": None,
                        "sourceType": SOURCE_ERT_FAST,
                        "snapshotId": None,
                        "ingestedAt": "",
                    }
                )
    return out


def resolve_programme_lineage(programme_id: str) -> dict[str, Any]:
    """Return the breadcrumb tree and whether the mapping is 1-to-many or 1-to-1."""
    links = list_lineage_links(programme_id)
    source = "lineage_table"
    if not links:
        links = _recipe_links(programme_id)
        source = "recipe_peril_runs" if links else "none"

    portfolios: dict[str, dict[str, Any]] = {}
    peril_to_ports: dict[str, set[str]] = {}
    port_to_perils: dict[str, set[str]] = {}
    edm_names: set[str] = set()
    for link in links:
        edm_names.add(link["edmName"])
        port_key = f"{link['edmName']}::{link['portfolioId']}"
        slot = portfolios.setdefault(
            port_key,
            {
                "edmName": link["edmName"],
                "portfolioId": link["portfolioId"],
                "portname": link["portname"],
                "perils": [],
            },
        )
        peril_slot = {
            "peril": link["peril"],
            "yeltId": link["yeltId"],
            "lossRunId": link["lossRunId"],
            "sourceType": link["sourceType"],
            "snapshotId": link["snapshotId"],
            "ingestedAt": link["ingestedAt"],
        }
        if peril_slot not in slot["perils"]:
            slot["perils"].append(peril_slot)
        port_to_perils.setdefault(port_key, set()).add(link["peril"])
        peril_to_ports.setdefault(link["peril"], set()).add(port_key)

    mapping = "none"
    if links:
        one_to_many = any(len(perils) > 1 for perils in port_to_perils.values())
        one_to_one = all(len(perils) == 1 for perils in port_to_perils.values()) and all(
            len(ports) == 1 for ports in peril_to_ports.values()
        )
        if one_to_many and not one_to_one:
            mapping = "one_to_many"
        elif one_to_one:
            mapping = "one_to_one"
        else:
            mapping = "mixed"

    return {
        "programmeId": programme_id,
        "mapping": mapping,
        "source": source,
        "edmNames": sorted(edm_names),
        "links": links,
        "portfolios": list(portfolios.values()),
        "breadcrumb": [
            {"entityType": "programme", "entityId": programme_id, "label": "Programme", "contentHash": programme_id},
            *[
                {
                    "entityType": "edm",
                    "entityId": name,
                    "label": "EDM",
                    "contentHash": next((link.get("contentHash") or "" for link in links if link["edmName"] == name), ""),
                }
                for name in sorted(edm_names)
            ],
            *[
                {
                    "entityType": "portfolio",
                    "entityId": f"{link['edmName']}:{link['portfolioId']}",
                    "label": "Portfolio",
                    "contentHash": link.get("contentHash") or "",
                }
                for link in links
            ],
            *[
                {
                    "entityType": "peril",
                    "entityId": f"{link['edmName']}:{link['portfolioId']}:{link['peril']}",
                    "label": "Peril",
                    "contentHash": link.get("contentHash") or "",
                }
                for link in links
            ],
            *[
                {
                    "entityType": "yelt" if link.get("yeltId") else "loss_run",
                    "entityId": str(link.get("yeltId") or link.get("lossRunId") or ""),
                    "label": "Loss Run / YELT",
                    "contentHash": link.get("contentHash") or "",
                }
                for link in links
                if link.get("yeltId") or link.get("lossRunId")
            ],
        ],
    }


def snapshots_for_programme(programme_id: str) -> list[ExposureSnapshotRecord]:
    with get_session() as db:
        rows = (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == programme_id)
            .all()
        )
        db.expunge_all()
        return rows


def parquet_paths_for_programme(
    programme_id: str,
    *,
    peril: str | None = None,
) -> list[tuple[str, str, str]]:
    """(cedent/client key, parquet path, currency) for stored location snapshots.

    When lineage links exist for ``peril``, only those portfolios are returned.
    """
    wanted_ports: set[str] | None = None
    if peril:
        resolved = resolve_programme_lineage(programme_id)
        plat = peril.strip().upper()
        ports = {
            link["portfolioId"]
            for link in resolved["links"]
            if str(link.get("peril") or "").upper() == plat
            or (plat == "WF" and str(link.get("peril") or "").upper() == "FR")
            or (plat == "FR" and str(link.get("peril") or "").upper() == "WF")
        }
        if ports:
            wanted_ports = ports
    with get_session() as db:
        rows = (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == programme_id)
            .all()
        )
        out = []
        for r in rows:
            if not r.parquet_path:
                continue
            if wanted_ports is not None and r.portfolio_id not in wanted_ports and r.portname not in wanted_ports:
                continue
            out.append((r.client_key, r.parquet_path, r.currency or "USD"))
        return out
