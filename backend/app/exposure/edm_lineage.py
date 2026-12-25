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


def resolve_structuring_exposure_breadcrumbs(contract: Any) -> dict[str, Any]:
    """Trace every Structuring Studio `LOSS_SOURCE` node back to its exact exposure database & portfolio.

    When a deal uses loss run ABC for Hurricane (`WS`) and loss run XYZ for SCS (`CS`), this resolves
    each `LOSS_SOURCE.sim_set_id` via `exposure_lineage` and `cat_model_runs` so the Exposure & Map
    page reflects the exact `(edmName, portfolioId, peril)` backing the programme's expected loss.
    Results-only `.clf` runs (Touchstone Re) are explicitly flagged as `clf_results_only` rather than `$0`.
    """
    from app.db.models import CatModelRunRecord

    programme_id = str(getattr(contract, "programme_id", "") or "")
    structure = getattr(contract, "structure", None)
    nodes = list(getattr(structure, "nodes", None) or [])
    edges = list(getattr(structure, "edges", None) or [])

    # Build adjacency from node_id -> downstream nodes to infer perils from REGION_PERIL_FILTER nodes
    node_by_id = {str(getattr(n, "node_id", "")): n for n in nodes}
    children: dict[str, list[str]] = {}
    for e in edges:
        src = str(getattr(e, "source_node_id", "") or "")
        dst = str(getattr(e, "target_node_id", "") or "")
        if src and dst:
            children.setdefault(src, []).append(dst)

    def _downstream_perils(start_id: str) -> list[str]:
        found: set[str] = set()
        seen: set[str] = set()
        stack = [start_id]
        while stack:
            nid = stack.pop()
            if nid in seen:
                continue
            seen.add(nid)
            node = node_by_id.get(nid)
            if node is not None:
                ntype = str(getattr(getattr(node, "node_type", ""), "value", getattr(node, "node_type", ""))).upper()
                if ntype == "REGION_PERIL_FILTER":
                    for rp in (getattr(node, "region_perils", None) or []):
                        parts = str(rp).strip().upper().split("-")
                        if len(parts) >= 2:
                            found.add(platform_peril(parts[-1]))
                    for p in (getattr(node, "perils", None) or []):
                        found.add(platform_peril(str(p)))
            for ch in children.get(nid, []):
                if ch not in seen:
                    stack.append(ch)
        return sorted(p for p in found if p and p != "ALL")

    lineage_links = list_lineage_links(programme_id)
    if not lineage_links:
        lineage_links = _recipe_links(programme_id)

    links_by_yelt: dict[str, list[dict[str, Any]]] = {}
    for lk in lineage_links:
        yid = str(lk.get("yeltId") or "").strip()
        if yid:
            links_by_yelt.setdefault(yid, []).append(lk)

    with get_session() as db:
        cat_runs = (
            db.query(CatModelRunRecord)
            .filter(CatModelRunRecord.programme_id == programme_id)
            .order_by(CatModelRunRecord.created_at.desc())
            .all()
        )
        run_by_sim: dict[str, CatModelRunRecord] = {}
        for r in cat_runs:
            if r.sim_set_id and r.sim_set_id not in run_by_sim:
                run_by_sim[r.sim_set_id] = r

    sources: list[dict[str, Any]] = []
    active_dbs: dict[tuple[str, str, str], dict[str, Any]] = {}
    linked_count = 0
    clf_only_count = 0
    unlinked_count = 0

    for node in nodes:
        ntype = str(getattr(getattr(node, "node_type", ""), "value", getattr(node, "node_type", ""))).upper()
        if ntype != "LOSS_SOURCE":
            continue
        nid = str(getattr(node, "node_id", ""))
        nname = str(getattr(node, "name", "") or nid)
        sim_id = str(getattr(node, "sim_set_id", "") or "").strip()
        inferred_perils = _downstream_perils(nid)

        matched_links = links_by_yelt.get(sim_id, []) if sim_id else []
        matched_run = run_by_sim.get(sim_id) if sim_id else None

        if matched_links:
            linked_count += 1
            link_perils = sorted({str(lk.get("peril") or "").upper() for lk in matched_links if lk.get("peril")})
            first = matched_links[0]
            edm_name = str(first.get("edmName") or "")
            port_id = str(first.get("portfolioId") or "")
            src_type = str(first.get("sourceType") or SOURCE_ERT_FAST)
            sources.append(
                {
                    "nodeId": nid,
                    "nodeName": nname,
                    "simSetId": sim_id,
                    "perils": inferred_perils or link_perils,
                    "edmName": edm_name,
                    "portfolioId": port_id,
                    "sourceType": src_type,
                    "vendor": matched_run.vendor if matched_run else ("AIR" if src_type == "air_cede" else "RMS"),
                    "lossRunId": first.get("lossRunId") or (matched_run.job_id if matched_run else None),
                    "status": "linked",
                    "hasExposure": True,
                }
            )
            for lk in matched_links:
                k = (str(lk.get("edmName") or ""), str(lk.get("portfolioId") or ""), str(lk.get("sourceType") or src_type))
                slot = active_dbs.setdefault(
                    k,
                    {"edmName": k[0], "portfolioId": k[1], "sourceType": k[2], "perils": set()},
                )
                for p in (inferred_perils or [str(lk.get("peril") or "").upper()]):
                    if p:
                        slot["perils"].add(p)
        elif matched_run is not None:
            edm_low = (matched_run.edm_database_name or "").lower()
            is_clf = edm_low.endswith(".clf") or "clf" in edm_low
            if is_clf:
                clf_only_count += 1
            else:
                linked_count += 1
            src_type = "air_clf" if is_clf else ("air_cede" if matched_run.vendor.upper() == "AIR" else SOURCE_ERT_FAST)
            sources.append(
                {
                    "nodeId": nid,
                    "nodeName": nname,
                    "simSetId": sim_id,
                    "perils": inferred_perils,
                    "edmName": matched_run.edm_database_name,
                    "portfolioId": matched_run.edm_database_name,
                    "sourceType": src_type,
                    "vendor": matched_run.vendor,
                    "lossRunId": matched_run.job_id,
                    "status": "clf_results_only" if is_clf else "linked",
                    "hasExposure": not is_clf,
                }
            )
            if not is_clf and matched_run.edm_database_name:
                k = (matched_run.edm_database_name, matched_run.edm_database_name, src_type)
                slot = active_dbs.setdefault(
                    k,
                    {"edmName": k[0], "portfolioId": k[1], "sourceType": k[2], "perils": set()},
                )
                slot["perils"].update(inferred_perils)
        else:
            unlinked_count += 1
            sources.append(
                {
                    "nodeId": nid,
                    "nodeName": nname,
                    "simSetId": sim_id,
                    "perils": inferred_perils,
                    "edmName": None,
                    "portfolioId": None,
                    "sourceType": None,
                    "vendor": None,
                    "lossRunId": None,
                    "status": "unlinked",
                    "hasExposure": False,
                }
            )

    return {
        "programmeId": programme_id,
        "sources": sources,
        "linkedCount": linked_count,
        "clfOnlyCount": clf_only_count,
        "unlinkedCount": unlinked_count,
        "activeExposureDbs": [
            {
                "edmName": v["edmName"],
                "portfolioId": v["portfolioId"],
                "sourceType": v["sourceType"],
                "perils": sorted(v["perils"]),
            }
            for v in active_dbs.values()
        ],
    }
