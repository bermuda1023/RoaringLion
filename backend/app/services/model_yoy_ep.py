"""Year-over-Year raw model EP curve comparison (Total, By Peril, By Region-Peril).

Evaluates any node in a programme's DAG (defaulting to the primary LOSS_SOURCE) across
each active vendor model on the current deal and its linked prior-year deal, using the
Rust PyO3 `portfolio_ep_splits` kernel to compute exact OEP/AEP VaR & TVaR at arbitrary
user-editable return periods.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Literal

import numpy as np
from pydantic import Field

from app.engine.experience_blend import cascading_tower_events_100
from app.engine.occurrence_groups import occurrence_totals
from app.engine.sim_generator import YeltTable, blank_yelt, rp_keys_for
from app.engine.snapshot_table import event_table
from app.engine.slice_runner import _PERIL_LABELS, _priced_placed_share, _rounded_ep_points
from app.models.common import CamelModel
from app.models.domain import GraphNodeSpec, GraphSpec, PortfolioEpPoint, ProgrammeDeal
from app.models.enums import NodeType, ViewOfRisk
from app.services.calc_dispatch import dispatch_programme_dag
from app.services.contracts import contract_to_programme_deal
from app.services.lineage import LineageRegistry
from app.services.node_outputs import resolve_pricing_links
from app.services.vendor_yelts import collect_ticked_runs, normalize_peril_code

DEFAULT_MODEL_YOY_RETURN_PERIODS: list[float] = [
    5.0,
    10.0,
    25.0,
    50.0,
    100.0,
    200.0,
    250.0,
    500.0,
    1000.0,
    10000.0,
]

_LAYER_TYPES = {
    NodeType.OCC_XL,
    NodeType.AGG_XL,
    NodeType.QUOTA_SHARE,
    NodeType.AGG_QUOTA_SHARE,
    NodeType.SURPLUS_SHARE,
    NodeType.ILW_OPTION,
    NodeType.CASCADING_TOWER,
}
_SOURCE_TYPES = {NodeType.LOSS_SOURCE, NodeType.INDUSTRY_INDEX_SOURCE, NodeType.PORTFOLIO_ROLLUP}
_FILTER_TYPES = {
    NodeType.REGION_PERIL_FILTER,
    NodeType.DATE_WINDOW_FILTER,
    NodeType.LOSS_SIZE_FILTER,
    NodeType.EVENT_ORDER_FILTER,
    NodeType.COMBINATION,
    NodeType.UPLIFT,
    NodeType.FX_CONVERSION,
}
_SKIP_TYPES = {NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT}


class ModelYoyEpRequest(CamelModel):
    node_id: str | None = None
    prior_node_id: str | None = None
    view: Literal["UNADJUSTED", "ADJUSTED"] = "UNADJUSTED"
    return_periods: list[float] = Field(default_factory=lambda: list(DEFAULT_MODEL_YOY_RETURN_PERIODS))
    draft_graph: dict[str, Any] | None = None


class ModelYoyNodeOption(CamelModel):
    node_id: str
    label: str
    node_type: str
    kind: Literal["SOURCE", "FILTER", "LAYER", "OTHER"]


class ModelYoyEpSlice(CamelModel):
    key: str
    label: str
    aal: float = 0.0
    sd: float = 0.0
    max_occ: float = 0.0
    max_year: float = 0.0
    ep_points: list[PortfolioEpPoint] = Field(default_factory=list)


class ModelYoyVendorYearCurves(CamelModel):
    vendor: str
    sim_set_id: str = ""
    num_trials: int = 0
    node_id: str
    node_label: str
    total: ModelYoyEpSlice
    by_peril: list[ModelYoyEpSlice] = Field(default_factory=list)
    by_region_peril: list[ModelYoyEpSlice] = Field(default_factory=list)


class ModelYoyVendorComparison(CamelModel):
    vendor: str
    current: ModelYoyVendorYearCurves | None = None
    prior: ModelYoyVendorYearCurves | None = None


class ModelYoyEpResponse(CamelModel):
    programme_id: str
    programme_name: str
    treaty_year: int
    currency: str = "USD"
    prior_programme_id: str | None = None
    prior_programme_name: str | None = None
    prior_treaty_year: int | None = None
    view: Literal["UNADJUSTED", "ADJUSTED"] = "UNADJUSTED"
    return_periods: list[float] = Field(default_factory=list)
    selected_node_id: str | None = None
    selected_node_label: str | None = None
    selected_node_type: str | None = None
    matched_prior_node_id: str | None = None
    matched_prior_node_label: str | None = None
    nodes: list[ModelYoyNodeOption] = Field(default_factory=list)
    prior_nodes: list[ModelYoyNodeOption] = Field(default_factory=list)
    vendors: list[ModelYoyVendorComparison] = Field(default_factory=list)
    all_perils: list[str] = Field(default_factory=list)
    all_region_perils: list[str] = Field(default_factory=list)
    peril_labels: dict[str, str] = Field(default_factory=dict)


def normalize_return_periods(raw: list[float] | None) -> list[float]:
    """Sanitize, deduplicate, and sort user-supplied return periods (strictly > 1.0)."""
    seen: set[float] = set()
    cleaned: list[float] = []
    for val in raw or []:
        try:
            f = float(val)
        except (TypeError, ValueError):
            continue
        if not np.isfinite(f) or f <= 1.0 or f > 1_000_000.0:
            continue
        rounded = round(f, 4)
        if rounded not in seen:
            seen.add(rounded)
            cleaned.append(rounded)
    if not cleaned:
        return list(DEFAULT_MODEL_YOY_RETURN_PERIODS)
    cleaned.sort()
    return cleaned


def _node_kind(nt: NodeType) -> Literal["SOURCE", "FILTER", "LAYER", "OTHER"]:
    if nt in _SOURCE_TYPES:
        return "SOURCE"
    if nt in _FILTER_TYPES:
        return "FILTER"
    if nt in _LAYER_TYPES:
        return "LAYER"
    return "OTHER"


def _evaluable_nodes(graph: GraphSpec) -> list[ModelYoyNodeOption]:
    rank = {"SOURCE": 0, "FILTER": 1, "LAYER": 2, "OTHER": 3}
    items: list[tuple[int, int, ModelYoyNodeOption]] = []
    for idx, n in enumerate(graph.nodes):
        if n.node_type in _SKIP_TYPES:
            continue
        kind = _node_kind(n.node_type)
        items.append(
            (
                rank[kind],
                idx,
                ModelYoyNodeOption(
                    node_id=n.node_id,
                    label=n.label or n.node_id,
                    node_type=n.node_type.value,
                    kind=kind,
                ),
            )
        )
    items.sort(key=lambda t: (t[0], t[1]))
    return [opt for _, _, opt in items]


def _pick_current_node(
    options: list[ModelYoyNodeOption],
    requested_node_id: str | None,
) -> ModelYoyNodeOption | None:
    if not options:
        return None
    if requested_node_id:
        for opt in options:
            if opt.node_id == requested_node_id:
                return opt
    for opt in options:
        if opt.node_type == NodeType.LOSS_SOURCE.value:
            return opt
    return options[0]


def _match_prior_node(
    cur_node: ModelYoyNodeOption | None,
    cur_options: list[ModelYoyNodeOption],
    prior_options: list[ModelYoyNodeOption],
    requested_prior_node_id: str | None,
) -> ModelYoyNodeOption | None:
    if not prior_options:
        return None
    if requested_prior_node_id:
        for opt in prior_options:
            if opt.node_id == requested_prior_node_id:
                return opt
    if cur_node is None:
        return None
    # 1. Exact node_id + node_type match
    for opt in prior_options:
        if opt.node_id == cur_node.node_id and opt.node_type == cur_node.node_type:
            return opt
    # 2. LOSS_SOURCE matches LOSS_SOURCE cleanly (by label first, else first LOSS_SOURCE)
    if cur_node.node_type == NodeType.LOSS_SOURCE.value:
        prior_sources = [o for o in prior_options if o.node_type == NodeType.LOSS_SOURCE.value]
        if prior_sources:
            cur_lbl = cur_node.label.strip().lower()
            for o in prior_sources:
                if o.label.strip().lower() == cur_lbl:
                    return o
            return prior_sources[0]
    # 3. Same label (case-insensitive) + same kind
    cur_lbl = cur_node.label.strip().lower()
    for opt in prior_options:
        if opt.kind == cur_node.kind and opt.label.strip().lower() == cur_lbl:
            return opt
    # 4. Exact node_id regardless of type (e.g. L1 converted from OCC_XL to AGG_XL)
    for opt in prior_options:
        if opt.node_id == cur_node.node_id:
            return opt
    # 5. Same kind + ordinal position (e.g. 1st layer -> 1st layer)
    same_kind_cur = [o for o in cur_options if o.kind == cur_node.kind]
    same_kind_prior = [o for o in prior_options if o.kind == cur_node.kind]
    try:
        pos = next(i for i, o in enumerate(same_kind_cur) if o.node_id == cur_node.node_id)
        if 0 <= pos < len(same_kind_prior):
            return same_kind_prior[pos]
    except StopIteration:
        pass
    return None


def _active_vendors_for_contract(c: Any) -> list[str]:
    """Return ordered active vendor codes for a contract without leaking unticked models."""
    sel = collect_ticked_runs(c)
    if sel.has_explicit:
        return [] if sel.is_empty else list(sel.ordered_vendors)
    out: list[str] = []
    raw_av = getattr(c, "active_model_view", None)
    av = (raw_av.value if hasattr(raw_av, "value") else str(raw_av or "")).strip().upper()
    if av:
        out.append(av)
    for mv in list(getattr(c, "model_views", None) or []):
        raw_v = getattr(mv, "vendor", None)
        v = (raw_v.value if hasattr(raw_v, "value") else str(raw_v or "")).strip().upper()
        sid = str(getattr(mv, "native_sim_set_id", "") or getattr(mv, "sim_set_id", "") or "").strip()
        if v and sid and v not in out:
            out.append(v)
    if not out:
        out.append("RMS")
    return out


def _normalize_rp_keys(keys: list[str]) -> list[str]:
    """Normalize trailing peril codes (`SCS` -> `CS`, `FR` -> `WF`) so cross-vendor perils align 1:1."""
    out: list[str] = []
    for raw in keys:
        s = str(raw or "").strip().upper()
        if not s:
            out.append("")
            continue
        if "-" in s:
            prefix, tail = s.rsplit("-", 1)
            norm_tail = normalize_peril_code(tail) or tail
            out.append(f"{prefix}-{norm_tail}")
        else:
            out.append(normalize_peril_code(s) or s)
    return out


def _empty_ep_slice(key: str, label: str, return_periods: list[float]) -> ModelYoyEpSlice:
    return ModelYoyEpSlice(
        key=key,
        label=label,
        aal=0.0,
        sd=0.0,
        max_occ=0.0,
        max_year=0.0,
        ep_points=[
            PortfolioEpPoint(
                return_period=float(rp),
                probability=round(1.0 / float(rp), 6),
                oep=0.0,
                oep_tvar=0.0,
                aep=0.0,
                aep_tvar=0.0,
            )
            for rp in return_periods
        ],
    )


def _largest_occurrence_total(
    row_losses: np.ndarray,
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    day_of_year: np.ndarray,
) -> float:
    """Largest single-occurrence loss in the table, rounded for display.

    Rows that share (trial, event id, day) are one occurrence and are added up first.
    """
    if len(row_losses) == 0:
        return 0.0
    _trials, totals = occurrence_totals(row_losses, trial_ids, event_ids, day_of_year)
    return round(float(np.max(totals)), 4) if totals.size else 0.0


def _eval_node_ep_splits(
    *,
    contract: Any,
    vendor: str,
    target_node: ModelYoyNodeOption,
    view: ViewOfRisk,
    return_periods: list[float],
    sim_store: Any,
    contract_store: Any,
    base_sim_id: str,
    ind_sim_id: str,
    portfolio_unl_resolver: Any,
    unl_snapshot_loader: Callable | None,
) -> ModelYoyVendorYearCurves:
    import roaring_lion_engine as rle

    prog: ProgrammeDeal = contract_to_programme_deal(
        contract,
        requested_vendor=vendor,
        sim_store=sim_store,
    )
    base_trials = int(sim_store.get_yelt(base_sim_id).num_trials)
    sim_id = (prog.sim_set_id or "").strip()
    if sim_id:
        yelt: YeltTable = sim_store.programme_yelt(sim_id, num_trials=base_trials)
    else:
        yelt = blank_yelt(num_trials=base_trials)

    graph_nodes_by_id: dict[str, GraphNodeSpec] = {n.node_id: n for n in prog.graph.nodes}
    gnode = graph_nodes_by_id.get(target_node.node_id)
    if gnode is None or len(yelt.losses) == 0:
        return ModelYoyVendorYearCurves(
            vendor=vendor,
            sim_set_id=sim_id,
            num_trials=int(yelt.num_trials),
            node_id=target_node.node_id,
            node_label=target_node.label,
            total=_empty_ep_slice("TOTAL", "All Perils", return_periods),
        )

    needed_ids = [target_node.node_id]
    if gnode.node_type == NodeType.CASCADING_TOWER:
        for e in prog.graph.edges:
            if e.target == gnode.node_id and e.source not in needed_ids:
                needed_ids.append(e.source)

    links = resolve_pricing_links(prog.graph, contract, contract_store.get_contract)
    _, vectors = dispatch_programme_dag(
        prog,
        yelt,
        LineageRegistry(persist=False),
        views=[view],
        industry_yelt=sim_store.get_yelt(ind_sim_id),
        pricing_links=links,
        portfolio_unl_resolver=portfolio_unl_resolver,
        compute_metrics=False,
        need_events=True,
        unl_snapshot_loader=unl_snapshot_loader,
        unl_yelt=sim_store.get_yelt(base_sim_id),
        exclude_programme_id=contract.programme_id,
        return_vectors=True,
        event_node_ids=needed_ids,
    )
    ev_view = (vectors or {}).get("events", {}).get(view.value, {})
    yelt = event_table(ev_view, yelt)
    raw_ev = ev_view.get(target_node.node_id)
    if raw_ev is None or len(raw_ev) != len(yelt.losses):
        return ModelYoyVendorYearCurves(
            vendor=vendor,
            sim_set_id=sim_id,
            num_trials=int(yelt.num_trials),
            node_id=target_node.node_id,
            node_label=target_node.label,
            total=_empty_ep_slice("TOTAL", "All Perils", return_periods),
        )

    # Normalize layer nodes to 100% raw modeling basis so YoY stays strictly like-for-like
    # even when our signed/written share changed between treaty years.
    ev_100 = np.asarray(raw_ev, dtype=np.float64)
    if gnode.node_type == NodeType.CASCADING_TOWER:
        casc_100 = cascading_tower_events_100(gnode, prog, yelt, ev_view)
        if casc_100 is not None and len(casc_100) == len(yelt.losses):
            ev_100 = np.asarray(casc_100, dtype=np.float64)
        else:
            share = float(_priced_placed_share(gnode, programme=prog))
            if share > 1e-8 and abs(share - 1.0) > 1e-9:
                ev_100 = ev_100 / share
    elif gnode.node_type in _LAYER_TYPES:
        share = float(_priced_placed_share(gnode, programme=prog))
        if share > 1e-8 and abs(share - 1.0) > 1e-9:
            ev_100 = ev_100 / share

    from app.services.region_taxonomy import remap_keys_for_ep_splits

    ev_contig = np.ascontiguousarray(ev_100, dtype=np.float64)
    trials_contig = np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32)
    eids_contig = np.ascontiguousarray(yelt.event_ids, dtype=np.uint64)
    # Occurrence key is (trial, event id, day).
    days_contig = np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16)
    rps_contig = np.ascontiguousarray(yelt.rp_ids, dtype=np.int32)
    norm_keys = _normalize_rp_keys(rp_keys_for(yelt))
    mapped_keys, region_names, rp_lut, _extra_labels = remap_keys_for_ep_splits(norm_keys)
    if rp_lut is not None and len(rps_contig) > 0:
        safe_idx = np.clip(rps_contig, 0, max(len(rp_lut) - 1, 0))
        eff_rps = np.ascontiguousarray(
            np.where((rps_contig >= 0) & (rps_contig < len(rp_lut)), rp_lut[safe_idx], rps_contig),
            dtype=np.int32,
        )
    else:
        eff_rps = rps_contig
    num_trials = max(1, int(yelt.num_trials))

    if region_names is not None:
        raw = json.loads(
            rle.portfolio_ep_splits(
                ev_contig,
                trials_contig,
                eids_contig,
                eff_rps,
                num_trials,
                return_periods,
                mapped_keys,
                region_names,
                days_contig,
            )
        )
    else:
        raw = json.loads(
            rle.portfolio_ep_splits(
                ev_contig,
                trials_contig,
                eids_contig,
                eff_rps,
                num_trials,
                return_periods,
                mapped_keys,
                None,
                days_contig,
            )
        )

    total_aal = round(float(np.sum(ev_contig)) / float(num_trials), 4)
    # Compute total SD & max_year from annual sums per trial for completeness
    annual = np.zeros(num_trials, dtype=np.float64)
    valid_t = (trials_contig >= 1) & (trials_contig <= num_trials)
    if bool(np.any(valid_t)):
        np.add.at(annual, trials_contig[valid_t] - 1, ev_contig[valid_t])
    total_sd = round(float(np.std(annual)), 4) if num_trials > 0 else 0.0
    total_max_year = round(float(np.max(annual)), 4) if num_trials > 0 else 0.0
    # Largest occurrence, not largest row: one event split over several region rows counts once.
    total_max_occ = _largest_occurrence_total(ev_contig, yelt.trial_ids, yelt.event_ids, yelt.day_of_year)

    total_slice = ModelYoyEpSlice(
        key="TOTAL",
        label="All Perils",
        aal=total_aal,
        sd=total_sd,
        max_occ=total_max_occ,
        max_year=total_max_year,
        ep_points=_rounded_ep_points(raw.get("curve") or []),
    )

    def _to_slices(rows: list[dict[str, Any]], *, is_peril: bool) -> list[ModelYoyEpSlice]:
        out_slices: list[ModelYoyEpSlice] = []
        for row in rows:
            k = str(row["key"]).strip().upper()
            if not k:
                continue
            lbl = _PERIL_LABELS.get(k, k) if is_peril else k
            out_slices.append(
                ModelYoyEpSlice(
                    key=k,
                    label=lbl,
                    aal=round(float(row["aal"]), 4),
                    sd=round(float(row["sd"]), 4),
                    max_occ=round(float(row["max_occ"]), 4),
                    max_year=round(float(row["max_year"]), 4),
                    ep_points=_rounded_ep_points(row.get("ep_points") or []),
                )
            )
        out_slices.sort(key=lambda s: (-abs(s.aal), s.key))
        return out_slices

    return ModelYoyVendorYearCurves(
        vendor=vendor,
        sim_set_id=sim_id,
        num_trials=num_trials,
        node_id=target_node.node_id,
        node_label=target_node.label,
        total=total_slice,
        by_peril=_to_slices(raw.get("by_peril") or [], is_peril=True),
        by_region_peril=_to_slices(raw.get("by_region_peril") or [], is_peril=False),
    )


def build_model_yoy_ep(
    *,
    contract: Any,
    prior_contract: Any | None,
    req: ModelYoyEpRequest,
    sim_store: Any,
    contract_store: Any,
    base_sim_id: str,
    ind_sim_id: str,
    make_unl_resolver: Callable[[str], Any],
    unl_snapshot_loader: Callable | None,
) -> ModelYoyEpResponse:
    """Build aligned Year-over-Year raw model EP tables across all active vendors."""
    if isinstance(req.draft_graph, dict):
        contract = contract.model_copy(update={"graph": GraphSpec.model_validate(req.draft_graph)})

    clean_rps = normalize_return_periods(req.return_periods)
    view_enum = ViewOfRisk(req.view)

    cur_options = _evaluable_nodes(contract.graph)
    prior_options = _evaluable_nodes(prior_contract.graph) if prior_contract is not None else []
    cur_node = _pick_current_node(cur_options, req.node_id)
    prior_node = _match_prior_node(cur_node, cur_options, prior_options, req.prior_node_id)

    cur_vendors = _active_vendors_for_contract(contract)
    prior_vendors = _active_vendors_for_contract(prior_contract) if prior_contract is not None else []
    ordered_union: list[str] = []
    for v in [*cur_vendors, *prior_vendors]:
        if v not in ordered_union:
            ordered_union.append(v)

    cur_vendor_set = set(cur_vendors)
    prior_vendor_set = set(prior_vendors)

    vendor_comparisons: list[ModelYoyVendorComparison] = []
    peril_rank: dict[str, float] = {}
    rp_rank: dict[str, float] = {}

    for vendor in ordered_union:
        cur_curves: ModelYoyVendorYearCurves | None = None
        prior_curves: ModelYoyVendorYearCurves | None = None
        if cur_node is not None and vendor in cur_vendor_set:
            cur_curves = _eval_node_ep_splits(
                contract=contract,
                vendor=vendor,
                target_node=cur_node,
                view=view_enum,
                return_periods=clean_rps,
                sim_store=sim_store,
                contract_store=contract_store,
                base_sim_id=base_sim_id,
                ind_sim_id=ind_sim_id,
                portfolio_unl_resolver=make_unl_resolver(contract.programme_id),
                unl_snapshot_loader=unl_snapshot_loader,
            )
            for s in cur_curves.by_peril:
                peril_rank[s.key] = max(peril_rank.get(s.key, 0.0), abs(s.aal))
            for s in cur_curves.by_region_peril:
                rp_rank[s.key] = max(rp_rank.get(s.key, 0.0), abs(s.aal))
        if prior_contract is not None and prior_node is not None and vendor in prior_vendor_set:
            prior_curves = _eval_node_ep_splits(
                contract=prior_contract,
                vendor=vendor,
                target_node=prior_node,
                view=view_enum,
                return_periods=clean_rps,
                sim_store=sim_store,
                contract_store=contract_store,
                base_sim_id=base_sim_id,
                ind_sim_id=ind_sim_id,
                portfolio_unl_resolver=make_unl_resolver(prior_contract.programme_id),
                unl_snapshot_loader=unl_snapshot_loader,
            )
            for s in prior_curves.by_peril:
                peril_rank[s.key] = max(peril_rank.get(s.key, 0.0), abs(s.aal))
            for s in prior_curves.by_region_peril:
                rp_rank[s.key] = max(rp_rank.get(s.key, 0.0), abs(s.aal))
        vendor_comparisons.append(
            ModelYoyVendorComparison(vendor=vendor, current=cur_curves, prior=prior_curves)
        )

    all_perils = sorted(peril_rank.keys(), key=lambda k: (-peril_rank[k], k))
    all_region_perils = sorted(rp_rank.keys(), key=lambda k: (-rp_rank[k], k))
    peril_labels = {k: _PERIL_LABELS.get(k, k) for k in all_perils}

    node_currency = (
        "USD"
        if (cur_node is not None and cur_node.node_type == NodeType.INDUSTRY_INDEX_SOURCE.value)
        else (contract.currency or "USD")
    )
    return ModelYoyEpResponse(
        programme_id=contract.programme_id,
        programme_name=contract.programme_name,
        treaty_year=int(contract.treaty_year),
        currency=node_currency,
        prior_programme_id=prior_contract.programme_id if prior_contract is not None else None,
        prior_programme_name=prior_contract.programme_name if prior_contract is not None else None,
        prior_treaty_year=int(prior_contract.treaty_year) if prior_contract is not None else None,
        view=req.view,
        return_periods=clean_rps,
        selected_node_id=cur_node.node_id if cur_node is not None else None,
        selected_node_label=cur_node.label if cur_node is not None else None,
        selected_node_type=cur_node.node_type if cur_node is not None else None,
        matched_prior_node_id=prior_node.node_id if prior_node is not None else None,
        matched_prior_node_label=prior_node.label if prior_node is not None else None,
        nodes=cur_options,
        prior_nodes=prior_options,
        vendors=vendor_comparisons,
        all_perils=all_perils,
        all_region_perils=all_region_perils,
        peril_labels=peril_labels,
    )
