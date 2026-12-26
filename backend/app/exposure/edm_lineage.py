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
    contract: Any = None,
) -> list[tuple[str, str, str]]:
    """(cedent/client key, parquet path, currency) for stored location snapshots.

    When `contract` has explicitly ticked `LOSS_SOURCE` runs, strictly restricts snapshots
    to the ticked `(edmName, portfolioId, peril)` exposure databases (respecting the global
    `defaultExposureSource` preference when both AIR CEDE and RMS EDM cover the same peril).
    """
    spec: dict[str, Any] | None = None
    if contract is not None:
        spec = active_exposure_spec_for_contract(contract)
        if spec["hasExplicitSelection"] and not spec["activeExposureDbs"]:
            return []

    wanted_ports: set[str] | None = None
    if peril and not (spec and spec["hasExplicitSelection"]):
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
        if spec and spec["hasExplicitSelection"]:
            active_dbs = spec["activeExposureDbs"]
            default_vendor = str(spec.get("defaultVendor") or "RMS").upper()
            norm_peril = lambda p: "CS" if p == "SCS" else ("WF" if p == "FR" else p)
            req_p_filter = norm_peril(peril.strip().upper()) if (peril and peril.strip()) else ""

            matched_snaps: list[tuple[str, set[str], ExposureSnapshotRecord]] = []
            for r in rows:
                if not r.parquet_path:
                    continue
                edm = str(r.edm_name or "").strip()
                port = str(r.portfolio_id or "").strip()
                pname = str(r.portname or "").strip()
                matched_vendor: str | None = None
                matched_perils: set[str] = set()
                for db_item in active_dbs:
                    if str(db_item.get("edmName") or "").strip() != edm:
                        continue
                    req_port = str(db_item.get("portfolioId") or "").strip()
                    if req_port and req_port != edm and req_port.lower() != "all portfolios":
                        if port and port != req_port and pname != req_port:
                            continue
                    req_perils = {
                        norm_peril(str(p).strip().upper())
                        for p in (db_item.get("perils") or [])
                        if str(p).strip() and str(p).strip().upper() != "ALL"
                    }
                    if req_p_filter and req_perils and req_p_filter not in req_perils:
                        continue
                    matched_vendor = str(
                        db_item.get("vendor") or ("AIR" if db_item.get("sourceType") == "air_cede" else "RMS")
                    ).upper()
                    matched_perils = req_perils or {"ALL"}
                    break
                if matched_vendor is not None:
                    matched_snaps.append((matched_vendor, matched_perils, r))

            vendors_by_peril: dict[str, set[str]] = {}
            for v, pset, _ in matched_snaps:
                for p_key in pset:
                    vendors_by_peril.setdefault(p_key, set()).add(v)
            all_vendors = {v for v, _, _ in matched_snaps}
            out_explicit: list[tuple[str, str, str]] = []
            for v, pset, r in matched_snaps:
                if v != default_vendor and default_vendor in all_vendors:
                    covered_by_default = all(
                        (default_vendor in vendors_by_peril.get(p_key, set()))
                        or (default_vendor in vendors_by_peril.get("ALL", set()))
                        for p_key in pset
                    )
                    if covered_by_default:
                        continue
                out_explicit.append((r.client_key, r.parquet_path, r.currency or "USD"))
            return out_explicit

        out = []
        for r in rows:
            if not r.parquet_path:
                continue
            if wanted_ports is not None and r.portfolio_id not in wanted_ports and r.portname not in wanted_ports:
                continue
            out.append((r.client_key, r.parquet_path, r.currency or "USD"))
        return out


def resolve_structuring_exposure_breadcrumbs(contract: Any) -> dict[str, Any]:
    """Trace every ticked Structuring Studio `LOSS_SOURCE` run back to its exact exposure database & portfolio.

    Strictly follows ONLY the ticked runs on `LOSS_SOURCE` nodes (`params["selectedJobIds"]` / `params["simSetId"]`).
    Unticked runs never contribute exposures to Exposure & Map. Results-only `.clf` runs (Touchstone Re) are
    explicitly flagged as `clf_results_only` rather than `$0`.
    """
    from app.db.models import CatModelRunRecord, LineageManifestRecord

    programme_id = str(getattr(contract, "programme_id", "") or "")
    graph = getattr(contract, "graph", None) or getattr(contract, "structure", None)
    nodes = list(getattr(graph, "nodes", None) or [])
    edges = list(getattr(graph, "edges", None) or [])

    # Build adjacency from node_id -> downstream nodes to infer perils from REGION_PERIL_FILTER nodes
    node_by_id = {str(getattr(n, "node_id", "")): n for n in nodes}
    children: dict[str, list[str]] = {}
    for e in edges:
        src = str(getattr(e, "source", "") or getattr(e, "source_node_id", "") or "")
        dst = str(getattr(e, "target", "") or getattr(e, "target_node_id", "") or "")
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
                    params = getattr(node, "params", None) or {}
                    rps = params.get("regionPerils") or params.get("region_perils") or getattr(node, "region_perils", None) or []
                    for rp in rps:
                        parts = str(rp).strip().upper().split("-")
                        if len(parts) >= 2:
                            found.add(platform_peril(parts[-1]))
                    ps = params.get("perils") or getattr(node, "perils", None) or []
                    for p in ps:
                        found.add(platform_peril(str(p)))
            for ch in children.get(nid, []):
                if ch not in seen:
                    stack.append(ch)
        return sorted(p for p in found if p and p != "ALL")

    lineage_links = list_lineage_links(programme_id)
    if not lineage_links:
        lineage_links = _recipe_links(programme_id)

    links_by_yelt: dict[str, list[dict[str, Any]]] = {}
    links_by_run: dict[str, list[dict[str, Any]]] = {}
    for lk in lineage_links:
        yid = str(lk.get("yeltId") or "").strip()
        if yid:
            links_by_yelt.setdefault(yid, []).append(lk)
        rid = str(lk.get("lossRunId") or "").strip()
        if rid:
            links_by_run.setdefault(rid, []).append(lk)

    with get_session() as db:
        cat_runs = (
            db.query(CatModelRunRecord)
            .filter(CatModelRunRecord.programme_id == programme_id)
            .order_by(CatModelRunRecord.created_at.desc())
            .all()
        )
        run_by_sim: dict[str, CatModelRunRecord] = {}
        run_by_job: dict[str, CatModelRunRecord] = {}
        manifest_ids = [str(r.manifest_id).strip() for r in cat_runs if getattr(r, "manifest_id", None)]
        manifest_params_by_id: dict[str, dict[str, Any]] = {}
        if manifest_ids:
            for mrec in (
                db.query(LineageManifestRecord)
                .filter(LineageManifestRecord.manifest_id.in_(list(set(manifest_ids))))
                .all()
            ):
                try:
                    parsed = json.loads(mrec.parameters_json or "{}")
                    if isinstance(parsed, dict):
                        manifest_params_by_id[mrec.manifest_id] = parsed
                except Exception:
                    pass
        for r in cat_runs:
            if r.job_id:
                run_by_job[r.job_id] = r
            if r.sim_set_id and r.sim_set_id not in run_by_sim:
                run_by_sim[r.sim_set_id] = r
        snaps = (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == programme_id)
            .all()
        )
        snap_by_edm: dict[str, ExposureSnapshotRecord] = {}
        for s in snaps:
            if s.edm_name and s.edm_name not in snap_by_edm:
                snap_by_edm[s.edm_name] = s
        db.expunge_all()

    def _run_meta(run_rec: CatModelRunRecord | None) -> tuple[list[str], str]:
        if run_rec is None:
            return [], ""
        mp = manifest_params_by_id.get(str(getattr(run_rec, "manifest_id", "") or ""), {})
        raw_p = mp.get("perils") if isinstance(mp.get("perils"), list) else getattr(run_rec, "perils", None)
        perils_out = [str(p).strip().upper() for p in (raw_p or []) if str(p).strip()]
        port_out = str(mp.get("portfolio_id") or getattr(run_rec, "portfolio_id", None) or "").strip()
        return perils_out, port_out

    sources: list[dict[str, Any]] = []
    active_dbs: dict[tuple[str, str, str], dict[str, Any]] = {}
    linked_count = 0
    clf_only_count = 0
    unlinked_count = 0
    has_explicit_selection = False

    for node in nodes:
        ntype = str(getattr(getattr(node, "node_type", ""), "value", getattr(node, "node_type", ""))).upper()
        if ntype != "LOSS_SOURCE":
            continue
        nid = str(getattr(node, "node_id", ""))
        nname = str(getattr(node, "label", "") or getattr(node, "name", "") or nid)
        params = getattr(node, "params", None) or {}
        inferred_perils = _downstream_perils(nid)

        # Determine the exact ticked run keys/sim IDs on this LOSS_SOURCE node
        raw_sel = params.get("selectedJobIds")
        ticked_keys: list[str] = []
        if isinstance(raw_sel, list):
            has_explicit_selection = True
            ticked_keys = [str(k).strip() for k in raw_sel if str(k).strip()]
            if not ticked_keys:
                # Explicitly unticked everything on this LOSS_SOURCE node
                continue
        else:
            fallback_sim = str(params.get("simSetId") or getattr(contract, "sim_set_id", "") or "").strip()
            if fallback_sim:
                ticked_keys = [fallback_sim]

        raw_sids = params.get("selectedSimSetIds")
        sim_ids_list = [str(s).strip() for s in raw_sids if str(s).strip()] if isinstance(raw_sids, list) else []

        for idx, tkey in enumerate(ticked_keys):
            alt_keys = [tkey]
            if tkey.startswith("sim-"):
                alt_keys.append(tkey[4:])
            if tkey.startswith("mv-"):
                parts_mv = tkey.split("-", 2)
                if len(parts_mv) == 3 and parts_mv[2]:
                    alt_keys.append(parts_mv[2])
            if idx < len(sim_ids_list) and sim_ids_list[idx]:
                alt_keys.append(sim_ids_list[idx])

            matched_run = None
            for ak in alt_keys:
                matched_run = run_by_job.get(ak) or run_by_sim.get(ak)
                if matched_run is not None:
                    break

            sim_id = (matched_run.sim_set_id if matched_run else None) or (
                sim_ids_list[idx]
                if idx < len(sim_ids_list)
                else (str(params.get("simSetId") or "").strip() if len(ticked_keys) == 1 else tkey)
            )
            matched_links: list[dict[str, Any]] = []
            for ak in alt_keys:
                matched_links = links_by_run.get(ak) or links_by_yelt.get(ak) or []
                if matched_links:
                    break
            if not matched_links and sim_id:
                matched_links = links_by_yelt.get(sim_id, [])

            param_edm = str(params.get("edmDatabaseName") or "").strip()
            matched_snap = snap_by_edm.get(param_edm) if (param_edm and len(ticked_keys) == 1) else None

            if matched_links:
                linked_count += 1
                link_perils = sorted({str(lk.get("peril") or "").upper() for lk in matched_links if lk.get("peril")})
                first = matched_links[0]
                edm_name = str(first.get("edmName") or "")
                port_id = str(first.get("portfolioId") or "")
                src_type = str(first.get("sourceType") or SOURCE_ERT_FAST)
                sources.append(
                    {
                        "nodeId": f"{nid}:{tkey}",
                        "nodeName": nname,
                        "simSetId": sim_id or "",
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
                    v_str = matched_run.vendor if matched_run else ("AIR" if src_type == "air_cede" else "RMS")
                    k = (str(lk.get("edmName") or ""), str(lk.get("portfolioId") or ""), str(lk.get("sourceType") or src_type))
                    slot = active_dbs.setdefault(
                        k,
                        {
                            "edmName": k[0],
                            "portfolioId": k[1],
                            "sourceType": k[2],
                            "vendor": str(v_str or "RMS").upper(),
                            "lossRunId": first.get("lossRunId") or (matched_run.job_id if matched_run else None),
                            "perils": set(),
                        },
                    )
                    run_perils, _ = _run_meta(matched_run)
                    for p in (run_perils or inferred_perils or [str(lk.get("peril") or "").upper()]):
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
                run_perils, run_port = _run_meta(matched_run)
                port_val = str(
                    run_port
                    or params.get("portfolioId")
                    or matched_run.edm_database_name
                    or ""
                )
                eff_perils = run_perils or inferred_perils
                sources.append(
                    {
                        "nodeId": f"{nid}:{tkey}",
                        "nodeName": nname,
                        "simSetId": sim_id or "",
                        "perils": eff_perils,
                        "edmName": matched_run.edm_database_name,
                        "portfolioId": port_val,
                        "sourceType": src_type,
                        "vendor": matched_run.vendor,
                        "lossRunId": matched_run.job_id,
                        "status": "clf_results_only" if is_clf else "linked",
                        "hasExposure": not is_clf,
                    }
                )
                if not is_clf and matched_run.edm_database_name:
                    k = (matched_run.edm_database_name, port_val, src_type)
                    slot = active_dbs.setdefault(
                        k,
                        {
                            "edmName": k[0],
                            "portfolioId": k[1],
                            "sourceType": k[2],
                            "vendor": str(matched_run.vendor or "RMS").upper(),
                            "lossRunId": matched_run.job_id,
                            "perils": set(),
                        },
                    )
                    slot["perils"].update(eff_perils)
            elif matched_snap is not None:
                linked_count += 1
                src_type = str(matched_snap.source_type or SOURCE_ERT_FAST)
                v_str = str(params.get("vendor") or ("AIR" if src_type == "air_cede" else "RMS")).upper()
                port_val = str(params.get("portfolioId") or matched_snap.portfolio_id or matched_snap.edm_name or "")
                sel_perils = [
                    str(p).strip().upper()
                    for p in (params.get("selectedPerils") or [])
                    if str(p).strip() and str(p).strip().upper() != "ALL"
                ]
                eff_perils = sel_perils or inferred_perils
                sources.append(
                    {
                        "nodeId": f"{nid}:{tkey}",
                        "nodeName": nname,
                        "simSetId": sim_id or "",
                        "perils": eff_perils,
                        "edmName": matched_snap.edm_name,
                        "portfolioId": port_val,
                        "sourceType": src_type,
                        "vendor": v_str,
                        "lossRunId": str(params.get("lossRunId") or "") or None,
                        "status": "linked",
                        "hasExposure": True,
                    }
                )
                k = (matched_snap.edm_name, port_val, src_type)
                slot = active_dbs.setdefault(
                    k,
                    {
                        "edmName": k[0],
                        "portfolioId": k[1],
                        "sourceType": k[2],
                        "vendor": v_str,
                        "lossRunId": str(params.get("lossRunId") or "") or None,
                        "perils": set(),
                    },
                )
                slot["perils"].update(eff_perils)
            else:
                unlinked_count += 1
                sources.append(
                    {
                        "nodeId": f"{nid}:{tkey}",
                        "nodeName": nname,
                        "simSetId": sim_id or tkey,
                        "perils": inferred_perils,
                        "edmName": param_edm or None,
                        "portfolioId": str(params.get("portfolioId") or "") or None,
                        "sourceType": None,
                        "vendor": str(params.get("vendor") or "") or None,
                        "lossRunId": None,
                        "status": "unlinked",
                        "hasExposure": False,
                    }
                )

    active_list = [
        {
            "edmName": v["edmName"],
            "portfolioId": v["portfolioId"],
            "sourceType": v["sourceType"],
            "vendor": v.get("vendor") or ("AIR" if v["sourceType"] == "air_cede" else "RMS"),
            "lossRunId": v.get("lossRunId"),
            "perils": sorted(v["perils"]),
        }
        for v in active_dbs.values()
    ]
    displayed_list = list(active_list)
    if not has_explicit_selection and not displayed_list and snap_by_edm:
        from app.services.cat_model_connections import get_default_exposure_source

        default_vendor = str(get_default_exposure_source() or "RMS").upper()
        all_snaps = list(snap_by_edm.values())
        real_snaps = [s for s in all_snaps if not str(s.edm_name or "").startswith("DEMO_")]
        pool = real_snaps or all_snaps
        if len(pool) > 1:
            pref = [
                s
                for s in pool
                if ("AIR" if str(s.source_type or "") == "air_cede" else "RMS") == default_vendor
            ]
            if pref:
                pool = [pref[0]]
            else:
                pool = [pool[0]]
        displayed_list = [
            {
                "edmName": s.edm_name,
                "portfolioId": s.portfolio_id or s.portname or "",
                "sourceType": s.source_type or SOURCE_ERT_FAST,
                "vendor": "AIR" if str(s.source_type or "") == "air_cede" else "RMS",
                "lossRunId": None,
                "perils": [],
            }
            for s in pool
        ]

    return {
        "programmeId": programme_id,
        "hasExplicitSelection": has_explicit_selection,
        "sources": sources,
        "linkedCount": linked_count,
        "clfOnlyCount": clf_only_count,
        "unlinkedCount": unlinked_count,
        "activeExposureDbs": active_list,
        "displayedExposureDbs": displayed_list,
    }


def active_exposure_spec_for_contract(contract: Any) -> dict[str, Any]:
    """Full ticked exposure DB/portfolio/peril specification from Structuring Studio LOSS_SOURCE nodes."""
    from app.services.cat_model_connections import get_default_exposure_source
    from app.services.vendor_yelts import has_explicit_loss_source

    if contract is None or not has_explicit_loss_source(getattr(contract, "graph", None)):
        bc = resolve_structuring_exposure_breadcrumbs(contract) if contract is not None else {}
        return {
            "hasExplicitSelection": False,
            "activeExposureDbs": [],
            "displayedExposureDbs": list(bc.get("displayedExposureDbs") or []),
            "defaultVendor": get_default_exposure_source(),
        }
    bc = resolve_structuring_exposure_breadcrumbs(contract)
    return {
        "hasExplicitSelection": bool(bc.get("hasExplicitSelection")),
        "activeExposureDbs": list(bc.get("activeExposureDbs") or []),
        "displayedExposureDbs": list(bc.get("displayedExposureDbs") or []),
        "defaultVendor": get_default_exposure_source(),
    }


def active_exposure_filter_for_contract(contract: Any) -> tuple[bool, set[str], set[tuple[str, str]]]:
    """Return `(has_explicit_selection, allowed_edm_names, allowed_edm_portfolios)` from ticked LOSS_SOURCE runs."""
    from app.services.vendor_yelts import has_explicit_loss_source

    if contract is None or not has_explicit_loss_source(getattr(contract, "graph", None)):
        return False, set(), set()
    bc = resolve_structuring_exposure_breadcrumbs(contract)
    has_explicit = bool(bc.get("hasExplicitSelection"))
    allowed_edms: set[str] = set()
    allowed_pairs: set[tuple[str, str]] = set()
    for db_item in bc.get("activeExposureDbs") or []:
        edm = str(db_item.get("edmName") or "").strip()
        port = str(db_item.get("portfolioId") or "").strip()
        if edm:
            allowed_edms.add(edm)
            if port:
                allowed_pairs.add((edm, port))
    return has_explicit, allowed_edms, allowed_pairs
