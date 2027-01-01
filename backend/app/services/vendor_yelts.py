"""Canonical per-vendor and composite YELT resolution for multi-run LOSS_SOURCE graphs.

Guarantees mathematical parity across Structuring Studio, Experience Mix, Deal Analytics,
Deal Tear-Sheet, Portfolio Rollup, and Optimizer (both local and Modal):

1. Each ticked CatModelRunRecord is masked strictly to its own `perils_json` before use,
   so multi-peril raw simulation sets never leak unselected perils.
2. Multiple ticked runs for the SAME vendor (e.g. Personal Lines + Commercial Lines, or
   separate Hurricane + SCS runs) are merged additively at `(trial_id, day_of_year, event_id, rp_id)`
   before entering the DAG so non-linear `OCC_XL` / `AGG_XL` attachments erode against
   combined occurrence loss, while preserving optional `group_losses` for `REGION_PERIL_FILTER`
   `customGroupings`.
3. When multiple vendors are ticked on a deal (e.g. both `RMS` and `AIR`), the firm-wide
   `Primary Portfolio Rollup Model` (`get_primary_rollup_vendor()`) selects the primary
   rollup & unadjusted-view vendor. Any disjoint perils modeled *only* by a secondary
   ticked vendor (e.g. `AIR` for `WS` + `RMS` for `EQ`) are merged without double-counting
   overlapping perils.
4. Explicit `(vendor, sim_set_id)` overrides passed to `/evaluate` and `/layer-peril-el`
   are honored instead of being overwritten by the primary `LOSS_SOURCE.params["simSetId"]`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from sqlalchemy.exc import SQLAlchemyError

from app.db.database import get_session
from app.db.models import CatModelRunRecord, LineageManifestRecord, SimSetRecord
from app.engine.sim_generator import REGION_PERILS, YeltTable, rp_keys_for
from app.engine.trial_map import BOOK_CLOCK_CATALOG_ID
from app.models.enums import ModelVendor, SimSetFormat
from app.services.cat_model_connections import get_primary_rollup_vendor
from app.services.lineage import canonical_hash
from app.services.model_views import vendor_from_sim

VMERGE_PREFIX = "sim-vmerge-"


def is_vendor_merge_sim_set_id(sim_set_id: str | None) -> bool:
    return str(sim_set_id or "").startswith(VMERGE_PREFIX)


def normalize_peril_code(raw: str | None) -> str:
    p = str(raw or "").strip().upper()
    if not p or p == "ALL":
        return ""
    if "-" in p:
        p = p.rsplit("-", 1)[-1].strip().upper()
    if p == "SCS":
        return "CS"
    if p == "FR":
        return "WF"
    return p


def peril_of_rp_key(rp_key: str) -> str:
    return normalize_peril_code(rp_key.rsplit("-", 1)[-1] if "-" in rp_key else rp_key)


def _parse_groupings(raw: str | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,;|]", str(raw)):
        clean = part.strip()
        if clean and clean.upper() not in seen:
            seen.add(clean.upper())
            out.append(clean.upper())
    return out


@dataclass(slots=True)
class TickedRunSpec:
    run_key: str
    vendor: str
    sim_set_id: str
    perils: set[str] | None = None  # None => all perils in this YELT
    groupings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ExplicitVendorSelection:
    has_explicit: bool
    is_empty: bool
    runs_by_vendor: dict[str, list[TickedRunSpec]]
    ordered_vendors: list[str]


def has_explicit_loss_source(graph: Any) -> bool:
    """True when at least one LOSS_SOURCE node carries an explicit `selectedJobIds` list."""
    nodes = list(getattr(graph, "nodes", None) or [])
    for n in nodes:
        ntype = str(getattr(getattr(n, "node_type", ""), "value", getattr(n, "node_type", ""))).upper()
        if ntype != "LOSS_SOURCE":
            continue
        params = getattr(n, "params", None) or {}
        if isinstance(params.get("selectedJobIds"), list):
            return True
    return False


def collect_ticked_runs(c: Any) -> ExplicitVendorSelection:
    """Resolve all completed ticked model runs on `c.graph` grouped by vendor."""
    graph = getattr(c, "graph", None)
    nodes = list(getattr(graph, "nodes", None) or [])
    loss_nodes = [
        n
        for n in nodes
        if str(getattr(getattr(n, "node_type", ""), "value", getattr(n, "node_type", ""))).upper() == "LOSS_SOURCE"
    ]

    explicit = False
    selected_ids: list[str] = []
    seen_ids: set[str] = set()
    grouping_by_run: dict[str, list[str]] = {}
    nodes_by_tid: dict[str, list[str]] = {}
    fallback_node_params: list[dict[str, Any]] = []
    multi_source = len(loss_nodes) > 1

    for ln in loss_nodes:
        ln_id = str(getattr(ln, "node_id", "") or "").strip()
        params = getattr(ln, "params", None) or {}
        raw_g = params.get("groupingByRun")
        if isinstance(raw_g, dict):
            for k, v in raw_g.items():
                if k and isinstance(v, str) and v.strip():
                    slot = grouping_by_run.setdefault(str(k), [])
                    for pg in _parse_groupings(v):
                        if pg not in slot:
                            slot.append(pg)
        raw_sel = params.get("selectedJobIds")
        if isinstance(raw_sel, list):
            explicit = True
            for raw_id in raw_sel:
                tid = str(raw_id or "").strip()
                if not tid:
                    continue
                if ln_id:
                    nslot = nodes_by_tid.setdefault(tid, [])
                    if ln_id not in nslot:
                        nslot.append(ln_id)
                if tid not in seen_ids:
                    seen_ids.add(tid)
                    selected_ids.append(tid)
            fallback_node_params.append(params)

    if not explicit:
        return ExplicitVendorSelection(
            has_explicit=False,
            is_empty=False,
            runs_by_vendor={},
            ordered_vendors=[],
        )

    if not selected_ids:
        return ExplicitVendorSelection(
            has_explicit=True,
            is_empty=True,
            runs_by_vendor={},
            ordered_vendors=[],
        )

    programme_id = str(getattr(c, "programme_id", "") or "")
    model_views = list(getattr(c, "model_views", None) or [])

    job_by_key: dict[str, CatModelRunRecord] = {}
    manifest_params_by_id: dict[str, dict[str, Any]] = {}
    sim_rec_by_id: dict[str, SimSetRecord] = {}
    try:
        with get_session() as db:
            q = db.query(CatModelRunRecord)
            if programme_id:
                prog_jobs = (
                    q.filter(CatModelRunRecord.programme_id == programme_id)
                    .order_by(CatModelRunRecord.created_at.desc())
                    .all()
                )
            else:
                prog_jobs = []
            for j in prog_jobs:
                job_by_key[j.job_id] = j
                if j.sim_set_id and j.sim_set_id not in job_by_key:
                    job_by_key[j.sim_set_id] = j
            missing_jobs = [tid for tid in selected_ids if tid not in job_by_key]
            if missing_jobs:
                extra_jobs = (
                    db.query(CatModelRunRecord)
                    .filter(
                        (CatModelRunRecord.job_id.in_(missing_jobs))
                        | (CatModelRunRecord.sim_set_id.in_(missing_jobs))
                    )
                    .order_by(CatModelRunRecord.created_at.desc())
                    .all()
                )
                for j in extra_jobs:
                    job_by_key.setdefault(j.job_id, j)
                    if j.sim_set_id:
                        job_by_key.setdefault(j.sim_set_id, j)

            manifest_ids = {
                str(j.manifest_id).strip()
                for j in job_by_key.values()
                if getattr(j, "manifest_id", None)
            }
            if manifest_ids:
                for mrec in (
                    db.query(LineageManifestRecord)
                    .filter(LineageManifestRecord.manifest_id.in_(list(manifest_ids)))
                    .all()
                ):
                    try:
                        parsed_m = json.loads(mrec.parameters_json or "{}")
                        if isinstance(parsed_m, dict):
                            manifest_params_by_id[mrec.manifest_id] = parsed_m
                    except Exception:
                        pass

            candidate_sim_ids: set[str] = set()
            for tid in selected_ids:
                candidate_sim_ids.add(tid)
                if tid.startswith("sim-"):
                    candidate_sim_ids.add(tid[4:])
                if tid.startswith("mv-"):
                    parts = tid.split("-", 2)
                    if len(parts) == 3 and parts[2]:
                        candidate_sim_ids.add(parts[2])
            if candidate_sim_ids:
                for srec in db.query(SimSetRecord).filter(SimSetRecord.sim_set_id.in_(list(candidate_sim_ids))).all():
                    sim_rec_by_id[srec.sim_set_id] = srec
            db.expunge_all()
    except SQLAlchemyError:
        pass

    runs_by_vendor: dict[str, list[TickedRunSpec]] = {}
    ticked_vendor_order: list[str] = []

    def _add_spec(spec: TickedRunSpec) -> None:
        if not spec.sim_set_id or not spec.vendor:
            return
        if spec.vendor not in runs_by_vendor:
            runs_by_vendor[spec.vendor] = []
            ticked_vendor_order.append(spec.vendor)
        # Deduplicate only identical run_key entries (two separate ticked runs sum additively per A2)
        for existing in runs_by_vendor[spec.vendor]:
            if existing.run_key == spec.run_key:
                return
        runs_by_vendor[spec.vendor].append(spec)

    def _groups_for(tid: str, extra_key: str | None = None) -> list[str]:
        merged_g: list[str] = list(grouping_by_run.get(tid) or [])
        if extra_key:
            for eg in grouping_by_run.get(extra_key) or []:
                if eg not in merged_g:
                    merged_g.append(eg)
        if multi_source:
            for nid in nodes_by_tid.get(tid) or []:
                ntag = f"__node__{nid}"
                if ntag not in merged_g:
                    merged_g.append(ntag)
        return merged_g

    for tid in selected_ids:
        groups = _groups_for(tid)
        j = job_by_key.get(tid)
        if j is not None:
            if str(j.status or "").lower() != "completed" or not (j.sim_set_id or "").strip():
                continue
            v = str(j.vendor or "RMS").strip().upper() or "RMS"
            m_params = manifest_params_by_id.get(str(getattr(j, "manifest_id", "") or ""), {})
            raw_p = m_params.get("perils") if isinstance(m_params.get("perils"), list) else None
            if raw_p is None and hasattr(j, "perils_json"):
                try:
                    raw_p = json.loads(getattr(j, "perils_json") or "[]")
                except Exception:
                    raw_p = []
            norm_p = {normalize_peril_code(p) for p in (raw_p or []) if normalize_peril_code(p)}
            _add_spec(
                TickedRunSpec(
                    run_key=tid,
                    vendor=v,
                    sim_set_id=str(j.sim_set_id).strip(),
                    perils=norm_p or None,
                    groupings=_groups_for(tid, j.job_id),
                )
            )
            continue

        if tid.startswith("mv-"):
            parts = tid.split("-", 2)
            mv_vendor = parts[1].strip().upper() if len(parts) >= 2 else "RMS"
            mv_sid = parts[2].strip() if len(parts) == 3 else ""
            matched_mv = next(
                (
                    mv
                    for mv in model_views
                    if (mv.native_sim_set_id == mv_sid or mv.book_sim_set_id == mv_sid)
                ),
                None,
            )
            if matched_mv is not None:
                v_val = matched_mv.vendor.value if hasattr(matched_mv.vendor, "value") else str(matched_mv.vendor)
                sid_val = (matched_mv.native_sim_set_id or matched_mv.book_sim_set_id or mv_sid).strip()
                rp_p = {peril_of_rp_key(rp) for rp in (matched_mv.region_perils or []) if peril_of_rp_key(rp)}
                _add_spec(
                    TickedRunSpec(
                        run_key=tid,
                        vendor=v_val.upper() or mv_vendor,
                        sim_set_id=sid_val,
                        perils=rp_p or None,
                        groupings=groups,
                    )
                )
                continue
            if mv_sid:
                _add_spec(TickedRunSpec(run_key=tid, vendor=mv_vendor, sim_set_id=mv_sid, perils=None, groupings=groups))
                continue

        srec = sim_rec_by_id.get(tid) or (sim_rec_by_id.get(tid[4:]) if tid.startswith("sim-") else None)
        if srec is not None:
            inferred = vendor_from_sim(srec)
            v = inferred.value if inferred is not None else (_fallback_vendor(c) or "RMS")
            _add_spec(
                TickedRunSpec(
                    run_key=tid,
                    vendor=v,
                    sim_set_id=srec.sim_set_id,
                    perils=None,
                    groupings=groups,
                )
            )
            continue

        # Direct in-memory / test fallback when `tid` is a simSetId not stored in CatModelRunRecord.
        # Never let a deleted or unknown job/run id fall through as an unmasked sim_set_id.
        if tid.startswith("job-") or tid.startswith("run-"):
            continue
        cand_sid = tid[4:] if (tid.startswith("sim-sim-")) else tid
        node_v = ""
        node_perils: set[str] = set()
        for p in fallback_node_params:
            if str(p.get("simSetId") or "").strip() in (tid, cand_sid) or len(selected_ids) == 1:
                if not node_v and p.get("vendor"):
                    node_v = str(p.get("vendor")).strip().upper()
                raw_sp = p.get("selectedPerils")
                if isinstance(raw_sp, list):
                    node_perils |= {normalize_peril_code(x) for x in raw_sp if normalize_peril_code(x)}
                if not cand_sid and p.get("simSetId"):
                    cand_sid = str(p.get("simSetId")).strip()
        _add_spec(
            TickedRunSpec(
                run_key=tid,
                vendor=node_v or _fallback_vendor(c) or "RMS",
                sim_set_id=cand_sid,
                perils=node_perils or None,
                groupings=groups,
            )
        )

    if not ticked_vendor_order:
        return ExplicitVendorSelection(
            has_explicit=True,
            is_empty=True,
            runs_by_vendor={},
            ordered_vendors=[],
        )

    primary_pref = get_primary_rollup_vendor()
    ordered_vendors: list[str] = []
    if primary_pref in runs_by_vendor:
        ordered_vendors.append(primary_pref)
    for v in ticked_vendor_order:
        if v not in ordered_vendors:
            ordered_vendors.append(v)

    return ExplicitVendorSelection(
        has_explicit=True,
        is_empty=False,
        runs_by_vendor=runs_by_vendor,
        ordered_vendors=ordered_vendors,
    )


def _fallback_vendor(c: Any) -> str | None:
    raw = getattr(c, "active_model_view", None)
    if raw is None:
        return None
    val = raw.value if hasattr(raw, "value") else str(raw)
    clean = val.strip().upper()
    return clean or None


_FALLBACK_SIM_STORE: Any = None


def _default_sim_store():
    import sys

    global _FALLBACK_SIM_STORE
    main_mod = sys.modules.get("app.main")
    if main_mod is not None and getattr(main_mod, "SIM_STORE", None) is not None:
        return main_mod.SIM_STORE
    if _FALLBACK_SIM_STORE is None:
        from app.services.sim_sets import SimSetStore

        _FALLBACK_SIM_STORE = SimSetStore()
    return _FALLBACK_SIM_STORE


def _table_needs_peril_mask(table: YeltTable, allowed_perils: set[str] | None) -> bool:
    if not allowed_perils or len(table.rp_ids) == 0:
        return False
    keys = rp_keys_for(table)
    allowed_ids = [idx for idx, key in enumerate(keys) if peril_of_rp_key(key) in allowed_perils]
    if not allowed_ids:
        return True
    return not bool(np.all(np.isin(table.rp_ids, allowed_ids)))


def ensure_merged_yelt_id(
    sim_store: Any,
    label_vendor: str,
    runs: list[TickedRunSpec],
    *,
    align_cross_vendor_to_book: bool = False,
    peril_vendor_map: dict[str, str] | None = None,
) -> str:
    """Build or retrieve a peril-masked, additively merged YeltTable for `runs`.

    With `align_cross_vendor_to_book` every part is first put on the book years, all in one
    call so that they sit on one set of year maps. The merged trials are then book years, and
    the table is marked so that it is not mapped a second time.
    """
    wanted = [r for r in runs if (r.sim_set_id or "").strip()]
    loaded: list[tuple[TickedRunSpec, YeltTable]] = []
    for r in wanted:
        try:
            loaded.append((r, sim_store.get_yelt((r.sim_set_id or "").strip())))
        except KeyError:
            continue

    if not loaded:
        return (runs[0].sim_set_id or "").strip() if runs else ""

    has_groupings = any(bool(r.groupings) or bool(getattr(tbl, "group_losses", None)) for r, tbl in loaded)
    has_pvm = bool(peril_vendor_map and len(set(peril_vendor_map.values())) > 1)

    # Fast path: single run, no groupings, no multi-vendor peril map, and all event rows already match `r.perils`
    if len(loaded) == 1 and not has_groupings and not has_pvm:
        only_run, only_tbl = loaded[0]
        if not _table_needs_peril_mask(only_tbl, only_run.perils):
            return only_tbl.sim_set_id

    # Runs of different trial counts (e.g. 10k + 50k or 10k + 100k) also go onto the 100k book clock,
    # so raw 1..10k trials are never concatenated with 1..50k trials and divided by 50k.
    on_book_clock = align_cross_vendor_to_book or len({int(tbl.num_trials) for _, tbl in loaded}) > 1
    if on_book_clock:
        views = sim_store.get_book_yelts([(r.sim_set_id or "").strip() for r, _ in loaded])
        loaded = [(r, views.get((r.sim_set_id or "").strip(), tbl)) for r, tbl in loaded]
    target_trials = max(int(tbl.num_trials) for _, tbl in loaded)

    sig_payload = {
        "op": "vendor_merge_v2",
        "vendor": label_vendor.upper(),
        "trials": target_trials,
        "book_clock": on_book_clock,
        "pvm": sorted((peril_vendor_map or {}).items()) if has_pvm else [],
        "parts": [
            {
                "sid": tbl.sim_set_id,
                "hash": tbl.content_hash,
                "perils": sorted(r.perils) if r.perils else ["ALL"],
                "groups": sorted(r.groupings),
            }
            for r, tbl in loaded
        ],
    }
    sig = canonical_hash(sig_payload)[:12]
    # The id names the stored file, so a free-text vendor label is cut down to a plain token.
    # Built-in vendors (air, rms, kcc) are unchanged. The signature keeps ids apart.
    vendor_token = re.sub(r"[^a-z0-9_-]+", "-", label_vendor.lower()).strip("-")[:24] or "vendor"
    derived_id = f"{VMERGE_PREFIX}{vendor_token}-{sig}"

    cached = getattr(sim_store, "_cache", {}).get(derived_id)
    if (
        cached is not None
        and (not has_groupings or getattr(cached, "group_losses", None) is not None)
        and (not has_pvm or getattr(cached, "peril_vendor_map", None) is not None)
    ):
        sim_store.remember_yelt(cached)
        return derived_id

    try:
        existing_tbl = sim_store.get_yelt(derived_id)
        if (
            existing_tbl is not None
            and (not has_groupings or getattr(existing_tbl, "group_losses", None) is not None)
            and (not has_pvm or getattr(existing_tbl, "peril_vendor_map", None) is not None)
        ):
            return derived_id
    except KeyError:
        pass

    all_standard_keys = all(getattr(tbl, "region_peril_keys", None) is None for _, tbl in loaded)
    if all_standard_keys:
        unified_keys: list[str] | None = None
        key_list = list(REGION_PERILS)
    else:
        key_list = list(REGION_PERILS)
        seen_k = set(key_list)
        for _, tbl in loaded:
            for k in rp_keys_for(tbl):
                if k not in seen_k:
                    seen_k.add(k)
                    key_list.append(k)
        unified_keys = key_list
    key_to_idx = {k: i for i, k in enumerate(key_list)}

    t_parts: list[np.ndarray] = []
    d_parts: list[np.ndarray] = []
    e_parts: list[np.ndarray] = []
    r_parts: list[np.ndarray] = []
    l_parts: list[np.ndarray] = []
    made_from: list[str] = []
    part_groups: list[tuple[int, list[str], dict[str, np.ndarray] | None]] = []

    for r, tbl in loaded:
        tbl_keys = rp_keys_for(tbl)
        if getattr(tbl, "region_peril_keys", None) is None and unified_keys is None:
            mapped_rp = np.asarray(tbl.rp_ids, dtype=np.int32)
        else:
            remap = np.array([key_to_idx[k] for k in tbl_keys], dtype=np.int32)
            raw_rp = np.asarray(tbl.rp_ids, dtype=np.int32)
            valid_rp = (raw_rp >= 0) & (raw_rp < len(remap))
            mapped_rp = np.where(valid_rp, remap[np.clip(raw_rp, 0, max(0, len(remap) - 1))], -1)

        if r.perils:
            allowed_ids = [idx for idx, k in enumerate(key_list) if peril_of_rp_key(k) in r.perils]
            if not allowed_ids:
                continue
            mask = np.isin(mapped_rp, allowed_ids)
        else:
            mask = mapped_rp >= 0

        idx_nz = np.flatnonzero(mask)
        if idx_nz.size == 0:
            continue

        made_from.append(tbl.sim_set_id)
        t_parts.append(np.asarray(tbl.trial_ids[idx_nz], dtype=np.uint32))
        d_parts.append(np.asarray(tbl.day_of_year[idx_nz], dtype=np.uint16))
        e_parts.append(np.asarray(tbl.event_ids[idx_nz], dtype=np.uint64))
        r_parts.append(np.asarray(mapped_rp[idx_nz], dtype=np.int32))
        l_parts.append(np.asarray(tbl.losses[idx_nz], dtype=np.float64))
        inherited_gl: dict[str, np.ndarray] | None = None
        src_gl = getattr(tbl, "group_losses", None)
        if isinstance(src_gl, dict) and src_gl:
            inherited_gl = {
                str(gk): np.asarray(gv[idx_nz], dtype=np.float64)
                for gk, gv in src_gl.items()
                if len(gv) == len(tbl.losses)
            }
        part_groups.append((int(idx_nz.size), list(r.groupings), inherited_gl))

    # One currency for the merged table. Parts in different stated currencies are refused,
    # because their losses would be added one-for-one. If any part does not state its
    # currency, the merged table does not either, so it is never converted on a guess.
    from app.services.currency import CURRENCY_NOT_STATED, is_stated_currency, normalise_currency

    stated_ccys = sorted({normalise_currency(t.currency) for _r, t in loaded if is_stated_currency(t.currency)})
    if len(stated_ccys) > 1:
        raise ValueError(
            "The selected runs are in different currencies (" + ", ".join(stated_ccys) + "). "
            "Losses in different currencies cannot be added. Select runs in one currency."
        )
    all_stated = all(is_stated_currency(t.currency) for _r, t in loaded)
    currency = stated_ccys[0] if (stated_ccys and all_stated) else CURRENCY_NOT_STATED
    # Parts of one catalogue keep its id. The id is a label only: whether the merged table shares
    # a year map with other deals is decided by the occurrences it shares with them.
    part_catalogues = {str(tbl.event_catalog_id or "").strip() for _r, tbl in loaded}
    if on_book_clock:
        cat_id = BOOK_CLOCK_CATALOG_ID
    elif len(part_catalogues) == 1 and "" not in part_catalogues:
        cat_id = next(iter(part_catalogues))
    else:
        cat_id = f"{label_vendor.upper()}_COMPOSITE"
    name = f"{label_vendor.upper()} Selected Runs ({len(loaded)})"

    if not l_parts:
        merged = YeltTable(
            sim_set_id=derived_id,
            name=name,
            event_catalog_id=cat_id,
            num_trials=max(1, target_trials),
            currency=currency,
            trial_ids=np.zeros(0, dtype=np.uint32),
            event_ids=np.zeros(0, dtype=np.uint64),
            day_of_year=np.zeros(0, dtype=np.uint16),
            rp_ids=np.zeros(0, dtype=np.int32),
            losses=np.zeros(0, dtype=np.float64),
            content_hash=sig,
            region_peril_keys=unified_keys,
            group_losses={} if has_groupings else None,
            peril_vendor_map=dict(peril_vendor_map) if has_pvm and peril_vendor_map else None,
        )
    else:
        t_all = np.ascontiguousarray(np.concatenate(t_parts), dtype=np.uint32)
        d_all = np.ascontiguousarray(np.concatenate(d_parts), dtype=np.uint16)
        e_all = np.ascontiguousarray(np.concatenate(e_parts), dtype=np.uint64)
        r_all = np.ascontiguousarray(np.concatenate(r_parts), dtype=np.int32)
        l_all = np.ascontiguousarray(np.concatenate(l_parts), dtype=np.float64)

        try:
            import roaring_lion_engine as rle
        except Exception:
            rle = None

        group_losses_map: dict[str, np.ndarray] | None = None
        if not has_groupings and rle is not None and hasattr(rle, "aggregate_yelt_rows_parallel"):
            m_tr, m_ev, m_dy, m_rp, m_ls = rle.aggregate_yelt_rows_parallel(
                t_all, e_all, d_all, r_all, l_all, None
            )
            merged_trials = np.ascontiguousarray(m_tr, dtype=np.uint32)
            merged_events = np.ascontiguousarray(m_ev, dtype=np.uint64)
            merged_days = np.ascontiguousarray(m_dy, dtype=np.uint16)
            merged_rps = np.ascontiguousarray(m_rp, dtype=np.int32)
            merged_losses = np.ascontiguousarray(m_ls, dtype=np.float64)
        else:
            order = np.lexsort((r_all, e_all, d_all, t_all))
            t_s = t_all[order]
            d_s = d_all[order]
            e_s = e_all[order]
            r_s = r_all[order]
            l_s = l_all[order]

            if len(l_s) <= 1:
                starts = np.array([0], dtype=np.int64) if len(l_s) == 1 else np.zeros(0, dtype=np.int64)
            else:
                same = (
                    (t_s[1:] == t_s[:-1])
                    & (d_s[1:] == d_s[:-1])
                    & (e_s[1:] == e_s[:-1])
                    & (r_s[1:] == r_s[:-1])
                )
                starts = np.concatenate((np.array([0], dtype=np.int64), np.flatnonzero(~same) + 1))

            merged_trials = np.ascontiguousarray(t_s[starts], dtype=np.uint32)
            merged_events = np.ascontiguousarray(e_s[starts], dtype=np.uint64)
            merged_days = np.ascontiguousarray(d_s[starts], dtype=np.uint16)
            merged_rps = np.ascontiguousarray(r_s[starts], dtype=np.int32)
            merged_losses = np.add.reduceat(l_s, starts) if len(starts) > 0 else np.zeros(0, dtype=np.float64)
            if has_groupings and len(starts) > 0:
                all_group_names = sorted(
                    {g for _, gs, _ in part_groups for g in gs}
                    | {g for _, _, ig in part_groups if ig for g in ig.keys()}
                )
                group_losses_map = {}
                total_raw = len(l_all)
                for g_name in all_group_names:
                    g_raw = np.zeros(total_raw, dtype=np.float64)
                    cursor = 0
                    for count, gs, ig in part_groups:
                        if ig and g_name in ig:
                            g_raw[cursor : cursor + count] = ig[g_name]
                        elif g_name in gs:
                            g_raw[cursor : cursor + count] = l_all[cursor : cursor + count]
                        cursor += count
                    g_sorted = g_raw[order]
                    group_losses_map[g_name] = np.ascontiguousarray(np.add.reduceat(g_sorted, starts), dtype=np.float64)

        merged = YeltTable(
            sim_set_id=derived_id,
            name=name,
            event_catalog_id=cat_id,
            num_trials=max(1, target_trials),
            currency=currency,
            trial_ids=merged_trials,
            event_ids=merged_events,
            day_of_year=merged_days,
            rp_ids=merged_rps,
            losses=np.ascontiguousarray(merged_losses, dtype=np.float64),
            content_hash=sig,
            region_peril_keys=unified_keys,
            group_losses=group_losses_map,
            peril_vendor_map=dict(peril_vendor_map) if has_pvm and peril_vendor_map else None,
        )

    try:
        v_tag = label_vendor.upper() if label_vendor.upper() in {ModelVendor.RMS.value, ModelVendor.AIR.value} else None
        with get_session() as db:
            sim_store._persist(
                db,
                merged,
                SimSetFormat.DERIVED,
                is_industry=False,
                vendor=v_tag,
                made_from=[] if on_book_clock else made_from,
            )
            db.commit()
    except Exception:
        pass
    sim_store.remember_yelt(merged)
    if on_book_clock and hasattr(sim_store, "remember_book_parts"):
        sim_store.remember_book_parts(
            derived_id,
            {
                "label": label_vendor,
                "peril_vendor_map": dict(peril_vendor_map or {}),
                "parts": [
                    {
                        "sid": (r.sim_set_id or "").strip(),
                        "view_hash": (tbl.content_hash or "")[:32],
                        "vendor": r.vendor,
                        "perils": sorted(r.perils) if r.perils else None,
                        "groupings": list(r.groupings),
                    }
                    for r, tbl in loaded
                ],
            },
        )
    return derived_id


def rebuild_book_composite(sim_store: Any, recipe: dict[str, Any]) -> str:
    """Merge the parts of a book-year table again, from the book views they have now.

    Needed when a part's catalogue got a new year map after the table was merged.
    """
    runs = [
        TickedRunSpec(
            run_key=f"part-{i}",
            vendor=str(part.get("vendor") or ""),
            sim_set_id=str(part.get("sid") or ""),
            perils=set(part["perils"]) if part.get("perils") else None,
            groupings=list(part.get("groupings") or []),
        )
        for i, part in enumerate(recipe.get("parts") or [])
    ]
    return ensure_merged_yelt_id(
        sim_store,
        str(recipe.get("label") or ""),
        runs,
        align_cross_vendor_to_book=True,
        peril_vendor_map=dict(recipe.get("peril_vendor_map") or {}) or None,
    )


def _present_perils_in_table(table: YeltTable) -> set[str]:
    if len(table.rp_ids) == 0:
        return set()
    keys = rp_keys_for(table)
    out: set[str] = set()
    for rp_idx in np.unique(table.rp_ids):
        if 0 <= int(rp_idx) < len(keys):
            p = peril_of_rp_key(keys[int(rp_idx)])
            if p:
                out.add(p)
    return out


def _model_view_sim_for_vendor(c: Any, vendor: str) -> str:
    target = vendor.strip().upper()
    for mv in list(getattr(c, "model_views", None) or []):
        raw_v = getattr(mv, "vendor", None)
        mv_v = (raw_v.value if hasattr(raw_v, "value") else str(raw_v or "")).strip().upper()
        if mv_v != target:
            continue
        for attr in ("native_sim_set_id", "sim_set_id", "book_sim_set_id"):
            sid = str(getattr(mv, attr, "") or "").strip()
            if sid:
                return sid
    return ""


def contract_has_vendor(c: Any, vendor: str) -> bool:
    """True if `c` has an explicit ticked run or legacy `model_views` / `active_model_view` entry for `vendor`."""
    target = (vendor or "").strip().upper()
    if not target:
        return False
    sel = collect_ticked_runs(c)
    if sel.has_explicit:
        return target in sel.runs_by_vendor
    if _model_view_sim_for_vendor(c, target):
        return True
    fb = _fallback_vendor(c)
    if fb:
        return fb == target
    sid = str(getattr(c, "sim_set_id", "") or "").upper()
    if "AIR" in sid or "CEDE" in sid or "TOUCHSTONE" in sid:
        return target == "AIR"
    if sid:
        return target == "RMS"
    return False


def resolve_contract_model_selection(
    c: Any,
    *,
    sim_store: Any = None,
    requested_vendor: str | None = None,
    requested_sim_set_id: str | None = None,
    strict_vendor: bool = False,
) -> tuple[str, str | None]:
    """Return `(effective_sim_set_id, active_vendor)` for `c`.

    - When `requested_vendor` or `requested_sim_set_id` is passed (e.g. Structuring Studio
      evaluating a specific vendor column in Review Statistics or `/layer-peril-el`),
      evaluates that vendor's peril-masked & additively merged ticked runs instead of
      clobbering it with `LOSS_SOURCE.params["simSetId"]`.
    - When `strict_vendor=True` and `requested_vendor` is not present on `c`, returns `("", None)`
      rather than silently substituting another vendor's YELT.
    - When neither is passed (`DealAnalytics`, `PortfolioRollup`, `Optimizer`, `Tear-Sheet`),
      uses the firm-wide `Primary Portfolio Rollup Model` (`get_primary_rollup_vendor()`)
      if ticked on this deal (else the deal's ticked vendor), plus any disjoint perils
      modeled exclusively by another ticked vendor.
    """
    store = sim_store if sim_store is not None else _default_sim_store()
    req_v = (requested_vendor or "").strip().upper() or None
    req_sid = (requested_sim_set_id or "").strip() or None
    sel = collect_ticked_runs(c)

    if not sel.has_explicit:
        if req_sid:
            return (req_sid, req_v or _fallback_vendor(c))
        if req_v:
            mv_sid = _model_view_sim_for_vendor(c, req_v)
            if mv_sid:
                return (mv_sid, req_v)
            if strict_vendor and not contract_has_vendor(c, req_v):
                return ("", None)
            # Do not mislabel the primary vendor's sim_set_id as `req_v` when no `req_v` view exists.
            return (str(getattr(c, "sim_set_id", "") or ""), _fallback_vendor(c))
        return (str(getattr(c, "sim_set_id", "") or ""), _fallback_vendor(c))

    if sel.is_empty or not sel.ordered_vendors:
        return ("", None if strict_vendor else req_v)

    # Explicit vendor / simSetId evaluation (e.g. Structuring Studio secondary vendor column)
    if req_v or req_sid:
        if req_v and req_v in sel.runs_by_vendor:
            vendor_runs = sel.runs_by_vendor[req_v]
            raw_vendor_sids = {r.sim_set_id for r in vendor_runs}
            if req_sid and req_sid not in raw_vendor_sids and not is_vendor_merge_sim_set_id(req_sid):
                return (req_sid, req_v)
            return (ensure_merged_yelt_id(store, req_v, vendor_runs), req_v)
        if req_sid:
            # Match req_sid to a ticked vendor if possible
            for v, v_runs in sel.runs_by_vendor.items():
                if any(r.sim_set_id == req_sid for r in v_runs):
                    return (ensure_merged_yelt_id(store, v, v_runs), req_v or v)
            return (req_sid, req_v or _fallback_vendor(c))
        # req_v requested, not in runs_by_vendor: check legacy model_views before falling back to primary_v
        if req_v:
            mv_sid = _model_view_sim_for_vendor(c, req_v)
            if mv_sid:
                return (mv_sid, req_v)
            if strict_vendor:
                return ("", None)
        primary_v = sel.ordered_vendors[0]
        return (ensure_merged_yelt_id(store, primary_v, sel.runs_by_vendor[primary_v]), primary_v)

    # Default deal / portfolio rollup resolution
    primary_v = sel.ordered_vendors[0]
    primary_runs = sel.runs_by_vendor[primary_v]
    primary_sid = ensure_merged_yelt_id(store, primary_v, primary_runs)

    if len(sel.ordered_vendors) == 1:
        return (primary_sid, primary_v)

    # Check if any secondary vendor covers disjoint perils completely absent from primary_v
    primary_tbl: YeltTable | None = None
    try:
        primary_tbl = store.get_yelt(primary_sid)
        covered_perils = _present_perils_in_table(primary_tbl)
    except KeyError:
        covered_perils = set()

    disjoint_specs: list[TickedRunSpec] = []
    p_vendor_map: dict[str, str] = {p: primary_v for p in covered_perils}
    for sec_v in sel.ordered_vendors[1:]:
        sec_runs = sel.runs_by_vendor[sec_v]
        sec_sid = ensure_merged_yelt_id(store, sec_v, sec_runs)
        try:
            sec_tbl = store.get_yelt(sec_sid)
            sec_perils = _present_perils_in_table(sec_tbl)
        except KeyError:
            continue
        missing_perils = sec_perils - covered_perils
        if missing_perils:
            disjoint_specs.append(
                TickedRunSpec(
                    run_key=f"disjoint-{sec_v}",
                    vendor=primary_v,
                    sim_set_id=sec_sid,
                    perils=missing_perils,
                )
            )
            for mp in missing_perils:
                p_vendor_map[mp] = sec_v
            covered_perils |= missing_perils

    if not disjoint_specs:
        return (primary_sid, primary_v)

    # Two vendors' years have nothing in common, also when both tables have 10k trials, so both
    # parts are put on the 100k book years first (`align_cross_vendor_to_book` below).
    master_label = primary_v
    try:
        from app.services.master_catalog import get_master_catalog_settings

        mc_v = get_master_catalog_settings().master_catalog_vendor
        master_label = (mc_v.value if hasattr(mc_v, "value") else str(mc_v or primary_v)).strip().upper() or primary_v
    except Exception:
        master_label = primary_v

    composite_runs = [
        TickedRunSpec(run_key=f"primary-{primary_v}", vendor=master_label, sim_set_id=primary_sid, perils=None),
        *disjoint_specs,
    ]
    composite_sid = ensure_merged_yelt_id(
        store,
        master_label,
        composite_runs,
        align_cross_vendor_to_book=True,
        peril_vendor_map=p_vendor_map,
    )
    return (composite_sid, primary_v)
