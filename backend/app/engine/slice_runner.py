"""Phase 0 + Phase 2 Engine — wraps the compiled Rust kernel (`roaring_lion_engine`).

Implements:
- Per-deal Uplifts (UNADJUSTED vs ADJUSTED)
- Full DAG evaluation across both views with content-addressed node caching:
  LOSS_SOURCE, INDUSTRY_INDEX_SOURCE, REGION_PERIL_FILTER, DATE_WINDOW_FILTER,
  LOSS_SIZE_FILTER, EVENT_ORDER_FILTER, COMBINATION (+/- weighted), UPLIFT,
  OCC_XL, AGG_XL, QUOTA_SHARE, AGG_QUOTA_SHARE, SURPLUS_SHARE, ILW_OPTION,
  CASCADING_TOWER, PRICING_OUTPUT, YELT_OUTPUT, EP_OUTPUT.
- Portfolio Rollup + ROC/IRR CDF + Risk Appetite Guidelines + Euler Co-TVaR allocation
- Deterministic loss runner calling the exact same Rust financial-terms code
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import numpy as np
import roaring_lion_engine as rle

from app.engine.experience_blend import region_peril_contributions
from app.engine.occurrences import occurrence_index, uplift_occurrence_rows
from app.engine.pricing_link import (
    LAYER_NODE_TYPES,
    PricingLink,
    compute_pricing_economics,
    deployed_capital_m,
    extract_rollup_layers,
    link_catalog_for_programmes,
    graph_uses_explicit_pricing_links,
    link_loss_rate,
)
from app.engine.sim_generator import REGION_PERILS, RP_TO_ID, YeltTable, rp_keys_for
from app.engine.snapshot_table import align_snapshot_inputs, event_table, with_event_table
from app.services.loss_files import RegionFilterError, filter_pair_universes, is_all_code
from app.models.domain import (
    BreadcrumbStep,
    CdfPoint,
    DagEvalResponse,
    DeterministicLayerStatement,
    DeterministicRunRequest,
    DeterministicRunResponse,
    DeterministicStepResult,
    EpDeltaPoint,
    EpPoint,
    EpSplitDeltaRow,
    GraphSpec,
    GuidelineCheck,
    HedgeAccretionSummary,
    LayerAllocationRow,
    LayerStateSnapshot,
    NodeViewMetrics,
    RegionPerilContribution,
    PortfolioCompareResponse,
    PortfolioDeltaSummary,
    PortfolioEpPoint,
    PortfolioEpSlice,
    PortfolioHedgeComparisonResponse,
    PortfolioRollupResponse,
    ProfitBuildUp,
    ProfitBuildUpLine,
    ProgrammeDeal,
    UpliftSet,
)
from app.models.enums import NodeType, ViewOfRisk, is_hedge_direction
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.portfolio_snapshot import (
    PortfolioScope,
    PortfolioUnlResolver,
    apply_scope,
    compute_unl_portfolio_events,
    is_ilw_programme,
    scope_from_params,
    select_snapshot_candidates,
)
from app.services.sim_sets import _trim_memory

DEFAULT_RETURN_PERIODS = [10.0, 20.0, 50.0, 100.0, 200.0, 250.0, 500.0, 1000.0]
PORTFOLIO_EP_RETURN_PERIODS = [10.0, 25.0, 50.0, 100.0, 200.0, 250.0, 500.0, 1000.0]

_REGION_LABELS: dict[str, str] = {
    "US": "US · United States",
    "JP": "JP · Japan",
    "EU": "EU · Europe",
    "AU": "AU · Australia",
}

_PERIL_LABELS: dict[str, str] = {
    "WS": "WS · Windstorm",
    "EQ": "EQ · Earthquake",
    "CS": "CS · Convective Storm",
    "WF": "WF · Wildfire",
    "WT": "WT · Winterstorm",
    "FL": "FL · Flood",
    "FR": "FR · Fire",
    "TR": "TR · Terrorism",
}

# Content-addressed LRU cache for DAG intermediate node outputs:
# key -> (ev_out, ann, mx, rip, ep_dict)
_NODE_CACHE: OrderedDict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]] = OrderedDict()
_NODE_CACHE_LOCK = threading.Lock()
_MAX_CACHE_ENTRIES = 16


def clear_dag_cache() -> None:
    with _NODE_CACHE_LOCK:
        _NODE_CACHE.clear()


def _cache_get(key: str):
    with _NODE_CACHE_LOCK:
        if key in _NODE_CACHE:
            _NODE_CACHE.move_to_end(key)
            return _NODE_CACHE[key]
        return None


def _cache_put(key: str, val) -> None:
    with _NODE_CACHE_LOCK:
        _NODE_CACHE[key] = val
        _NODE_CACHE.move_to_end(key)
        while len(_NODE_CACHE) > _MAX_CACHE_ENTRIES:
            _NODE_CACHE.popitem(last=False)


def _rules_for_vendor(rules: list[Any], model_vendor: str | None) -> list[Any]:
    """Select uplift rules for a given model vendor (vendor-specific overrides shared)."""
    v = (model_vendor or "").strip().upper() or None
    if not rules:
        return []
    shared: list[Any] = []
    vendor_specific: list[Any] = []
    vendor_keys: set[str] = set()
    for r in rules:
        rv = (getattr(r, "model_vendor", None) or "").strip().upper() or None
        if rv is None:
            shared.append(r)
        elif v is not None and rv == v:
            vendor_specific.append(r)
            vendor_keys.add(r.region_peril_key)
    if not vendor_specific:
        return shared
    return [r for r in shared if r.region_peril_key not in vendor_keys] + vendor_specific


def _serialize_uplift_rules(
    uplift_set: UpliftSet,
    rp_to_id: dict[str, int] | None = None,
    *,
    model_vendor: str | None = None,
) -> str:
    lookup = rp_to_id if rp_to_id is not None else RP_TO_ID
    effective_rules = _rules_for_vendor(uplift_set.rules, model_vendor)
    payload = []
    for r in effective_rules:
        rp_id = -1 if r.region_peril_key == "ALL" else lookup.get(r.region_peril_key, -999)
        payload.append({
            "region_peril_id": rp_id,
            "flat_severity_factor": r.flat_severity_factor,
            "curve_points": [
                {"loss_threshold": cp.loss_threshold, "factor": cp.factor}
                for cp in sorted(r.curve_points, key=lambda c: c.loss_threshold)
            ],
            "additive_load": r.additive_load,
            "min_loss": r.min_loss,
            "max_loss": r.max_loss,
            "frequency_factor": getattr(r, "frequency_factor", None),
        })
    return json.dumps(payload)


def apply_deal_view(
    yelt: YeltTable,
    uplift_set: UpliftSet,
    view: ViewOfRisk,
    *,
    model_vendor: str | None = None,
    fx_rate: float = 1.0,
) -> np.ndarray:
    # Uplift thresholds, curves, additive loads, min and max are amounts in the loss
    # table's currency. So the uplift runs on the table as stored, and the result is
    # converted afterwards. Converting first would test yen losses against dollar thresholds.
    if abs(float(fx_rate) - 1.0) > 1e-12:
        in_table_ccy = apply_deal_view(yelt, uplift_set, view, model_vendor=model_vendor)
        return np.ascontiguousarray(in_table_ccy, dtype=np.float64) * float(fx_rate)
    src_losses = yelt.losses
    if view == ViewOfRisk.UNADJUSTED or not uplift_set.rules:
        return src_losses
    from app.engine.uplift_frequency import thin_losses_for_rules

    use_fused = hasattr(rle, "apply_uplifts_and_thin_yelt")
    pvm = getattr(yelt, "peril_vendor_map", None)
    if isinstance(pvm, dict) and len(set(pvm.values())) > 1 and len(src_losses) > 0:
        # Bridged composite YELT: apply each peril's own source vendor uplift rules (e.g. AIR uplifts on bridged AIR CS, RMS uplifts on RMS WS).
        keys = rp_keys_for(yelt)
        key_index = {k: i for i, k in enumerate(keys)}
        out = np.array(src_losses, dtype=np.float64, copy=True)
        losses_c = np.ascontiguousarray(src_losses, dtype=np.float64)
        events_c = np.ascontiguousarray(yelt.event_ids, dtype=np.uint64)
        rps_c = np.ascontiguousarray(yelt.rp_ids, dtype=np.int32)
        # Size-based rules (curve, additive load, min/max) read the occurrence total, so the
        # kernel gets the full occurrence key (trial, event id, day).
        trials_c = np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32)
        days_c = np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16)

        def _norm_p_code(raw_k: str) -> str:
            pc = raw_k.rsplit("-", 1)[-1].upper() if "-" in raw_k else raw_k.upper()
            if pc == "SCS":
                return "CS"
            if pc == "FR":
                return "WF"
            return pc

        for src_vendor in sorted(set(pvm.values())):
            v_rules = _rules_for_vendor(uplift_set.rules, src_vendor)
            if not v_rules:
                continue
            allowed_rp_ids = [
                idx
                for idx, k in enumerate(keys)
                if pvm.get(_norm_p_code(k)) == src_vendor
            ]
            if not allowed_rp_ids:
                continue
            rules_json = _serialize_uplift_rules(uplift_set, key_index, model_vendor=src_vendor)
            if use_fused:
                v_thinned = rle.apply_uplifts_and_thin_yelt(
                    losses_c, events_c, rps_c, rules_json, trials_c, days_c, int(yelt.num_trials)
                )
            else:
                v_adj = rle.apply_uplifts_yelt(losses_c, rps_c, rules_json)
                v_thinned = thin_losses_for_rules(
                    v_adj, events_c, rps_c, v_rules, rp_keys=keys, trial_ids=trials_c
                )
            mask = np.isin(rps_c, allowed_rp_ids)
            out[mask] = v_thinned[mask]
        return out

    effective_rules = _rules_for_vendor(uplift_set.rules, model_vendor)
    if not effective_rules:
        return src_losses
    y_keys = rp_keys_for(yelt)
    rules_json = _serialize_uplift_rules(
        uplift_set,
        {k: i for i, k in enumerate(y_keys)},
        model_vendor=model_vendor,
    )
    losses_c = np.ascontiguousarray(src_losses, dtype=np.float64)
    rps_c = np.ascontiguousarray(yelt.rp_ids, dtype=np.int32)
    if use_fused:
        events_c = np.ascontiguousarray(yelt.event_ids, dtype=np.uint64)
        # Size-based rules (curve, additive load, min/max) read the occurrence total, so the
        # kernel gets the full occurrence key (trial, event id, day).
        return rle.apply_uplifts_and_thin_yelt(
            losses_c,
            events_c,
            rps_c,
            rules_json,
            np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32),
            np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16),
            int(yelt.num_trials),
        )
    adjusted = rle.apply_uplifts_yelt(losses_c, rps_c, rules_json)
    return thin_losses_for_rules(
        adjusted, yelt.event_ids, rps_c, effective_rules, rp_keys=y_keys, trial_ids=yelt.trial_ids
    )


# ---------------------------------------------------------------------------
# Currency conversion inside one programme's DAG.
#
# The rules, in plain words:
# - A LOSS_SOURCE is converted from the loss table's currency to the programme's
#   currency at the plan rate, after the uplift. That is the automatic conversion.
# - An FX_CONVERSION node replaces the automatic rate for the stream it sits on, and
#   only for that stream. Other sources in the same graph still convert automatically.
# - An INDUSTRY_INDEX_SOURCE is never converted. The trigger is tested in the index's
#   own currency. Only the payout and the limit are in contract currency.
# - A PORTFOLIO_ROLLUP stream arrives in the reporting currency and is converted to
#   the programme's currency.
# - A loss table that does not state its currency is read as the programme's
#   currency. It is not converted, and the manifest carries a warning.
# - Every conversion that was really done is written on the manifest with its rate.
# ---------------------------------------------------------------------------

from app.services.currency import CURRENCY_NOT_STATED, CurrencyError  # noqa: E402

# Nodes that pass amounts on without looking at their size.
_FX_PASS_THROUGH_TYPES = frozenset({
    NodeType.REGION_PERIL_FILTER,
    NodeType.DATE_WINDOW_FILTER,
    NodeType.COMBINATION,
})
_FX_OUTPUT_TYPES = frozenset({NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT})


@dataclass(slots=True)
class AsIfList:
    """What the one-trial table of an as-if (deterministic) run carries besides its losses.

    The table's losses are final: converted to programme currency and with the house view
    applied. Its `day_of_year` is the time order of the list (the rank of the calendar date),
    so a list over several years is worked through in real time.
    """

    calendar_days: np.ndarray  # real calendar day (1-365) of each row, read by date windows
    index_losses: np.ndarray  # the losses in loss-table currency: they stand in for an industry index
    deal_keys: Callable[[], set[str]]  # region-peril keys of the deal's own loss table


def _as_if(yelt: Any) -> AsIfList | None:
    """The as-if record of a deterministic run's table, or None for a real loss table."""
    return getattr(yelt, "as_if", None)


def _table_currency(yelt: Any) -> str:
    """Currency label of a loss table. Blank counts as not stated."""
    return str(getattr(yelt, "currency", None) or "").strip().upper() or CURRENCY_NOT_STATED


def _table_currency_stated(yelt: Any) -> bool:
    return _table_currency(yelt) != CURRENCY_NOT_STATED


def _deal_currency(programme: Any, yelt: Any) -> str:
    """Currency the programme is priced in. A blank programme currency falls back to the table."""
    deal_ccy = str(getattr(programme, "currency", None) or "").strip().upper()
    if deal_ccy:
        return deal_ccy
    return _table_currency(yelt) if _table_currency_stated(yelt) else "USD"


def _resolve_fx_node_rate(node: Any, yelt_currency: str | None, programme_currency: str | None) -> float:
    """The rate an explicit `FX_CONVERSION` node asks for: its typed rate, or the plan-table rate."""
    params = getattr(node, "params", None) or {}
    for key in ("fxRate", "rate"):
        raw = params.get(key)
        if not _is_blank_param(raw):
            val = float(raw)
            if not np.isfinite(val) or val <= 0.0:
                raise ValueError(f"Node {node.node_id} FX rate must be positive")
            return val
    from app.services.currency import fx_rate_between

    from_ccy = str(params.get("fromCurrency") or yelt_currency or "USD").strip().upper()
    to_ccy = str(params.get("toCurrency") or programme_currency or "USD").strip().upper()
    if from_ccy == CURRENCY_NOT_STATED:
        raise CurrencyError(
            f"FX node {node.node_id} cannot look up a rate: the loss table does not state its currency. "
            "Set the node's from-currency or its rate, or state the currency on the loss file."
        )
    profile_id = str(params.get("fxProfile") or params.get("profileId") or "FX-2027-PLAN").strip() or "FX-2027-PLAN"
    return fx_rate_between(from_ccy, to_ccy, profile_id=profile_id)


def _fx_explicit_only(graph: Any) -> bool:
    """True when every LOSS_SOURCE feeds FX_CONVERSION nodes and nothing else.

    A source may reach its FX node through region filters, date filters and
    combinations, which do not look at amounts. In that case the sources are left
    in table currency and the FX nodes do the whole conversion.
    """
    types = {n.node_id: n.node_type for n in graph.nodes}
    if NodeType.FX_CONVERSION not in types.values():
        return False
    consumers: dict[str, list[str]] = {}
    for edge in graph.edges:
        consumers.setdefault(edge.source, []).append(edge.target)
    memo: dict[str, bool] = {}

    def covered(nid: str) -> bool:
        if nid in memo:
            return memo[nid]
        memo[nid] = False  # a cycle is never covered
        outs = consumers.get(nid, [])
        ok = bool(outs) and all(
            types.get(t) == NodeType.FX_CONVERSION
            or (types.get(t) in _FX_PASS_THROUGH_TYPES and covered(t))
            for t in outs
        )
        memo[nid] = ok
        return ok

    sources = [nid for nid, t in types.items() if t == NodeType.LOSS_SOURCE]
    return bool(sources) and all(covered(nid) for nid in sources)


def _programme_fx_rate(programme: ProgrammeDeal, yelt: YeltTable) -> tuple[float, str | None]:
    """Return `(fx_rate, fx_tag)` for the automatic conversion of this programme's loss sources.

    The rate turns loss-table currency into programme currency at the plan rate table.
    It is 1.0 with no tag when:
    - the two currencies are the same,
    - the table does not state its currency (it is read as the programme's currency),
    - every loss source feeds only FX_CONVERSION nodes, which then do the conversion.
    One FX node on one branch does not switch this off for the other branches.
    """
    if not _table_currency_stated(yelt):
        return 1.0, None
    src_ccy = _table_currency(yelt)
    deal_ccy = _deal_currency(programme, yelt)
    if src_ccy == deal_ccy:
        return 1.0, None
    if _fx_explicit_only(programme.graph):
        return 1.0, None
    from app.services.currency import fx_rate_between

    try:
        rate = fx_rate_between(src_ccy, deal_ccy)
    except ValueError as exc:
        # Name the programme, so a book-level run says which deal has the bad currency.
        raise CurrencyError(
            f"Programme {programme.programme_id} is in {deal_ccy} and its loss table is in {src_ccy}: {exc}"
        ) from exc
    return rate, f"{src_ccy}->{deal_ccy}@{rate:.6f}"


def _snapshot_fx_rate(programme: Any) -> float:
    """Rate that turns a hedge snapshot stream (reporting currency) into programme currency."""
    from app.services.currency import REPORTING_CURRENCY, fx_rate

    deal_ccy = str(getattr(programme, "currency", None) or "").strip().upper() or REPORTING_CURRENCY
    return fx_rate(REPORTING_CURRENCY, deal_ccy)


def _check_fx_node_currencies(
    params: dict[str, Any], name: str, stream_ccy: str | None, deal_ccy: str | None, *, typed: bool
) -> None:
    """Refuse an FX node whose currencies disagree with the run it sits in.

    Terms, totals and labels are in the programme's currency, so a node that converts to
    another one would apply limits to the wrong money. A node that names another
    from-currency than the stream's would look up the wrong rate; a typed rate needs no lookup.
    """
    to_ccy = str(params.get("toCurrency") or "").strip().upper()
    if to_ccy and deal_ccy and to_ccy != deal_ccy:
        raise CurrencyError(
            f"FX node '{name}' converts to {to_ccy}, but the programme is in {deal_ccy}. "
            f"Set its to-currency to {deal_ccy} or leave it blank."
        )
    from_ccy = str(params.get("fromCurrency") or "").strip().upper()
    stated = stream_ccy and stream_ccy != CURRENCY_NOT_STATED
    if from_ccy and stated and from_ccy != stream_ccy and not typed:
        raise CurrencyError(
            f"FX node '{name}' converts from {from_ccy}, but the losses it is fed are in {stream_ccy}. "
            f"Set its from-currency to {stream_ccy} or leave it blank."
        )


def _walk_fx_streams(
    graph: Any,
    *,
    base_rate: float = 1.0,
    snapshot_rate: float = 1.0,
    table_ccy: str | None = None,
    snapshot_ccy: str | None = None,
    deal_ccy: str | None = None,
    resolve_rates: bool = True,
) -> dict[str, dict[str, Any]]:
    """Follow each stream through the graph and work out what every FX node must do.

    Each stream remembers the rate already applied to it. An FX node replaces that
    rate with its own, so its multiplier is `node rate / rate already applied`.
    Raises `ValueError` for an FX node that would convert twice or convert too late:
    two FX nodes on one path, an FX node after a term, an FX node on the industry index.
    """
    nodes = {n.node_id: n for n in graph.nodes}
    incoming: dict[str, list[str]] = {nid: [] for nid in nodes}
    outgoing: dict[str, list[str]] = {nid: [] for nid in nodes}
    for edge in graph.edges:
        if edge.source in nodes and edge.target in nodes:
            incoming[edge.target].append(edge.source)
            outgoing[edge.source].append(edge.target)
    in_degree = {nid: len(srcs) for nid, srcs in incoming.items()}
    queue = [nid for nid, deg in in_degree.items() if deg == 0]
    topo: list[str] = []
    while queue:
        cur = queue.pop(0)
        topo.append(cur)
        for nxt in outgoing[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    def name(nid: str) -> str:
        return str(getattr(nodes[nid], "label", "") or nid)

    # nid -> stream state. `applied` is the rate already applied (None = mixed).
    # `fx` names the FX node already on the path. `term` names the first term passed.
    state: dict[str, dict[str, Any]] = {}
    plans: dict[str, dict[str, Any]] = {}
    empty = {"applied": 1.0, "fx": "", "term": "", "kinds": frozenset()}
    for nid in topo:
        node = nodes[nid]
        t = node.node_type
        if t == NodeType.LOSS_SOURCE:
            state[nid] = {"applied": float(base_rate), "fx": "", "term": "", "kinds": frozenset({"LOSS"})}
            continue
        if t == NodeType.INDUSTRY_INDEX_SOURCE:
            state[nid] = {"applied": 1.0, "fx": "", "term": "", "kinds": frozenset({"INDEX"})}
            continue
        if t == NodeType.PORTFOLIO_ROLLUP:
            state[nid] = {"applied": float(snapshot_rate), "fx": "", "term": "", "kinds": frozenset({"SNAPSHOT"})}
            continue
        ins = [state[src] for src in incoming[nid] if state[src]["kinds"]]
        if not ins:
            # Nothing real flows in. The node is inert, whatever its type.
            state[nid] = dict(empty)
            if t == NodeType.FX_CONVERSION:
                plans[nid] = {"wired": False, "multiplier": 1.0}
            continue
        kinds = frozenset().union(*(s["kinds"] for s in ins))
        applied_values = {s["applied"] for s in ins}
        applied = next(iter(applied_values)) if len(applied_values) == 1 else None
        prior_fx = next((s["fx"] for s in ins if s["fx"]), "")
        prior_term = next((s["term"] for s in ins if s["term"]), "")
        if t == NodeType.FX_CONVERSION:
            if "INDEX" in kinds:
                raise CurrencyError(
                    f"FX node '{name(nid)}' sits on an industry index. The index trigger is tested in the "
                    "index's own currency, so the index is never converted. Remove the FX node."
                )
            if prior_fx:
                raise CurrencyError(
                    f"Two FX nodes on one path ('{prior_fx}' then '{name(nid)}'). A stream is converted once. "
                    "Remove one of them."
                )
            if prior_term:
                raise CurrencyError(
                    f"FX node '{name(nid)}' sits after '{prior_term}'. Put the FX node between the loss source "
                    "and the first term, so the terms are applied to amounts in programme currency."
                )
            if applied is None:
                raise CurrencyError(
                    f"FX node '{name(nid)}' is fed by streams that were converted at different rates. "
                    "Give each stream its own FX node."
                )
            if {"LOSS", "SNAPSHOT"} <= kinds and table_ccy != snapshot_ccy:
                # The rate already applied is 1 for both here, so it does not show the difference.
                raise CurrencyError(
                    f"FX node '{name(nid)}' is fed by streams in different currencies: our book is in "
                    f"{snapshot_ccy} and the loss table "
                    f"{'does not state its currency' if table_ccy == CURRENCY_NOT_STATED else f'is in {table_ccy}'}. "
                    "Give each stream its own FX node."
                )
            plan: dict[str, Any] = {"wired": True, "multiplier": 1.0}
            node_rate = 1.0
            if resolve_rates:
                params = getattr(node, "params", None) or {}
                default_from = snapshot_ccy if kinds == frozenset({"SNAPSHOT"}) else table_ccy
                typed = any(not _is_blank_param(params.get(key)) for key in ("fxRate", "rate"))
                _check_fx_node_currencies(params, name(nid), default_from, deal_ccy, typed=typed)
                node_rate = _resolve_fx_node_rate(node, default_from, deal_ccy)
                if abs(applied - 1.0) <= 1e-15:
                    multiplier = node_rate
                elif abs(node_rate - applied) <= 1e-12 * abs(applied):
                    multiplier = 1.0
                else:
                    multiplier = node_rate / applied
                plan.update({
                    "multiplier": float(multiplier),
                    "rate": float(node_rate),
                    "typed_rate": typed,
                    "from_ccy": str(params.get("fromCurrency") or default_from or "").strip().upper(),
                    "to_ccy": str(params.get("toCurrency") or deal_ccy or "").strip().upper(),
                    "profile": str(params.get("fxProfile") or params.get("profileId") or "FX-2027-PLAN").strip()
                    or "FX-2027-PLAN",
                    "label": name(nid),
                })
            plans[nid] = plan
            state[nid] = {"applied": float(node_rate), "fx": name(nid), "term": "", "kinds": kinds}
        elif t in _FX_PASS_THROUGH_TYPES or t in _FX_OUTPUT_TYPES:
            state[nid] = {"applied": applied, "fx": prior_fx, "term": prior_term, "kinds": kinds}
        else:
            # A term, a size test or a loaded uplift. Its output is in programme currency for good.
            state[nid] = {"applied": applied, "fx": prior_fx, "term": prior_term or name(nid), "kinds": frozenset({"TERM"})}
    return plans


def _check_fx_node_placement(graph: Any) -> None:
    """Refuse a graph whose FX nodes would convert twice or too late. Needs no currencies."""
    if any(n.node_type == NodeType.FX_CONVERSION for n in graph.nodes):
        _walk_fx_streams(graph, resolve_rates=False)


def _fx_node_plans(programme: ProgrammeDeal, yelt: YeltTable) -> dict[str, dict[str, Any]]:
    """What each FX_CONVERSION node in this programme does. Empty when the graph has none."""
    if not any(n.node_type == NodeType.FX_CONVERSION for n in programme.graph.nodes):
        return {}
    if _as_if(yelt) is not None:
        # An as-if list is already in programme currency. Converting it again would be wrong.
        return {}
    from app.services.currency import REPORTING_CURRENCY

    base_rate, _ = _programme_fx_rate(programme, yelt)
    has_snapshot = any(n.node_type == NodeType.PORTFOLIO_ROLLUP for n in programme.graph.nodes)
    try:
        return _walk_fx_streams(
            programme.graph,
            base_rate=base_rate,
            snapshot_rate=_snapshot_fx_rate(programme) if has_snapshot else 1.0,
            table_ccy=_table_currency(yelt),
            snapshot_ccy=REPORTING_CURRENCY,
            deal_ccy=_deal_currency(programme, yelt),
        )
    except ValueError as exc:
        # Name the programme, so a book-level run says which deal holds the bad FX node.
        raise CurrencyError(f"{_deal_name(programme)}: {exc}") from exc


def fx_node_faults(programme: Any, yelt: Any) -> list[str]:
    """What the run would say of this programme's FX nodes, without running it. Empty when they are fine.

    Reads the programme's id, name, currency and graph, and the table's currency, nothing else.
    """
    try:
        _fx_node_plans(programme, yelt)
    except ValueError as exc:
        return [str(exc)]
    return []


def _deal_name(programme: Any) -> str:
    """How an error message names a deal: its name and its id."""
    pid = getattr(programme, "programme_id", "")
    return f"Programme '{getattr(programme, 'programme_name', '') or pid}' ({pid})"


def _fx_node_multiplier(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    node: Any,
    plans: dict[str, dict[str, Any]] | None = None,
) -> float:
    """Number an FX_CONVERSION node multiplies its input by.

    It is the node's own rate when the input is still in table currency. When the
    input was already converted automatically, the node replaces that rate, so the
    stream is never converted twice. `plans` is `_fx_node_plans(programme, yelt)`: work it
    out once per graph and pass it in, because it walks the whole graph.
    """
    plan = (plans if plans is not None else _fx_node_plans(programme, yelt)).get(node.node_id)
    return float(plan["multiplier"]) if plan else 1.0


def _unconverted_deal_view(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    view: ViewOfRisk,
    eval_vendor: str | None,
    base_losses: np.ndarray,
) -> np.ndarray:
    """Programme losses after the uplift and before any conversion.

    Used when the programme's own table stands in for a missing industry index:
    an index is never converted to programme currency.
    """
    if _as_if(yelt) is not None:
        return _as_if(yelt).index_losses
    rate, _ = _programme_fx_rate(programme, yelt)
    if abs(rate - 1.0) <= 1e-12:
        return base_losses
    return apply_deal_view(yelt, programme.uplift_set, view, model_vendor=eval_vendor)


# The manifest keys `_fx_manifest_entries` can write.
_FX_MANIFEST_KEYS = ("fx_", "loss_table_currency", "industry_index_currency", "portfolio_snapshot_currency", "portfolio_snapshot_fx")


def _fx_manifest_entries(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    *,
    industry_yelt: YeltTable | None = None,
    used_industry: bool = False,
    used_snapshot: bool = False,
) -> tuple[dict[str, str], list[BreadcrumbStep], list[str]]:
    """What the manifest must say about currency for one programme run.

    Returns `(input_hashes, breadcrumb steps, warnings)`. It lists only conversions
    that were really done, each with its rate and the rate table it came from.
    """
    from app.services.currency import FX_PLAN_PROFILE_ID, REPORTING_CURRENCY, fx_tag

    hashes: dict[str, str] = {}
    steps: list[BreadcrumbStep] = []
    warnings: list[str] = []
    deal_ccy = _deal_currency(programme, yelt)
    has_loss_source = any(n.node_type == NodeType.LOSS_SOURCE for n in programme.graph.nodes)

    if has_loss_source and not _table_currency_stated(yelt):
        message = (
            f"The loss table '{yelt.name}' does not state its currency. It was read as {deal_ccy}, "
            "the programme's currency, and was not converted. State the currency on the loss file "
            "if it is different."
        )
        hashes["loss_table_currency"] = f"ASSUMED {deal_ccy} (not stated on the file; not converted)"
        steps.append(BreadcrumbStep(entity_type="FX_WARNING", entity_id="loss-table-currency-assumed", label=message))
        warnings.append(message)

    _rate, auto_tag = _programme_fx_rate(programme, yelt)
    if auto_tag and has_loss_source:
        steps.append(
            BreadcrumbStep(
                entity_type="FX_CONVERSION",
                entity_id=auto_tag,
                label=f"FX Conversion ({auto_tag}, {FX_PLAN_PROFILE_ID})",
            )
        )
        hashes["fx_conversion"] = auto_tag
        hashes["fx_profile"] = FX_PLAN_PROFILE_ID

    for nid, plan in _fx_node_plans(programme, yelt).items():
        if not plan.get("wired"):
            continue
        node_tag = fx_tag(plan["from_ccy"] or "?", plan["to_ccy"] or "?", plan["rate"])
        source = "rate typed on the node" if plan["typed_rate"] else plan["profile"]
        hashes[f"fx_node:{nid}"] = f"{node_tag} ({source})"
        if not plan["typed_rate"]:
            hashes["fx_profile"] = plan["profile"]
        steps.append(
            BreadcrumbStep(
                entity_type="FX_CONVERSION",
                entity_id=f"{nid}:{node_tag}",
                label=f"FX node {plan['label']} ({node_tag}, {source})",
            )
        )

    if used_industry and industry_yelt is not None:
        ind_ccy = _table_currency(industry_yelt)
        shown = ind_ccy if ind_ccy != CURRENCY_NOT_STATED else "not stated"
        hashes["industry_index_currency"] = (
            f"{shown} (not converted: the trigger is tested in the index's own currency)"
        )

    if used_snapshot:
        snap_rate = _snapshot_fx_rate(programme)
        hashes["portfolio_snapshot_currency"] = REPORTING_CURRENCY
        if abs(snap_rate - 1.0) > 1e-12:
            snap_tag = fx_tag(REPORTING_CURRENCY, deal_ccy, snap_rate)
            hashes["portfolio_snapshot_fx"] = snap_tag
            hashes["fx_profile"] = FX_PLAN_PROFILE_ID
            steps.append(
                BreadcrumbStep(
                    entity_type="FX_CONVERSION",
                    entity_id=f"snapshot:{snap_tag}",
                    label=f"Portfolio snapshot FX Conversion ({snap_tag}, {FX_PLAN_PROFILE_ID})",
                )
            )
    return hashes, steps, warnings


def _find_trial_event_groups(
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    day_of_year: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Return `(order, starts, grp_idx)` when rows have to be grouped into occurrences, else `None`.

    An occurrence is the rows sharing `(trial_id, event_id, day_of_year)`. The groups come in
    trial order, then day, then first row. The grouping is worked out once per table (see
    `app.engine.occurrences`) and reused, so no call sorts the table again.
    """
    n = int(trial_ids.size)
    if n <= 1 or event_ids.size != n:
        return None
    return occurrence_index(trial_ids, event_ids, day_of_year).sorted_groups()


def _max_occ_by_trial(
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    losses: np.ndarray,
    num_trials: int,
    day_of_year: np.ndarray | None = None,
) -> np.ndarray:
    """Largest occurrence loss in each trial; rows sharing `(trial_id, event_id, day_of_year)` are summed first."""
    mx = np.zeros(num_trials, dtype=np.float64)
    if losses.size == 0 or num_trials <= 0:
        return mx
    if event_ids.size != trial_ids.size:
        np.maximum.at(mx, trial_ids.astype(np.int64) - 1, losses)
        return mx
    return occurrence_index(trial_ids, event_ids, day_of_year).max_by_trial(losses, num_trials)


def _ep_stats_from_vector(vec: np.ndarray, return_periods: list[float] | None = None) -> dict[str, Any]:
    rps = return_periods if return_periods is not None else DEFAULT_RETURN_PERIODS
    return json.loads(rle.ep_stats(np.ascontiguousarray(vec, dtype=np.float64), rps))


def _check_finite_numbers(value: Any, path: str) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        try:
            finite = bool(np.isfinite(float(value)))
        except OverflowError:  # a whole number too long for a float
            finite = False
        if not finite:
            raise ValueError(f"{path} must be a finite number")
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_finite_numbers(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _check_finite_numbers(v, f"{path}[{i}]")


def _is_blank_param(raw: Any) -> bool:
    return raw is None or (isinstance(raw, str) and raw.strip() == "")


def _opt_float(raw: Any, default: float = 0.0) -> float:
    if _is_blank_param(raw):
        return default
    return float(raw)


def _opt_nullable_float(node: Any, key: str) -> float | None:
    raw = node.params.get(key)
    if _is_blank_param(raw):
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Node {node.node_id} param '{key}' must be numeric")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Node {node.node_id} param '{key}' must be numeric") from exc
    if not np.isfinite(val):
        raise ValueError(f"Node {node.node_id} param '{key}' must be finite")
    return val


def _num(node: Any, key: str, default: float | None = None) -> float:
    raw = node.params.get(key, default)
    if _is_blank_param(raw):
        if default is not None:
            return float(default)
        raise ValueError(f"Node {node.node_id} ({node.node_type.value}) requires numeric param '{key}'")
    if isinstance(raw, bool):
        raise ValueError(f"Node {node.node_id} param '{key}' must be numeric")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Node {node.node_id} param '{key}' must be numeric") from exc
    if not np.isfinite(val):
        raise ValueError(f"Node {node.node_id} param '{key}' must be finite")
    return val


def _allowed_rp_keys_for_filter(
    params: dict[str, Any],
    universe: set[str] | None = None,
) -> set[str] | None:
    """Resolve allowed region-peril keys from zones, perils, and/or explicit regionPerils.

    Returns None when unfiltered (pass all). ``universe`` is the region-peril
    pairs on the upstream loss source. When it is set, a zone or peril can only
    keep pairs that source actually has.
    """
    explicit = [k for k in (params.get("regionPerils") or []) if k]
    zones = [z for z in (params.get("zones") or []) if z]
    perils = [p for p in (params.get("perils") or []) if p]

    # matchNone is an explicit empty selection. Blank params still pass every pair.
    if params.get("matchNone") is True and not explicit and not zones and not perils:
        return set()

    all_pairs = any(is_all_code(k) for k in explicit)
    if all_pairs and not zones and not perils:
        return None
    if not explicit and not zones and not perils:
        return None

    all_keys = list(universe) if universe is not None else list(RP_TO_ID.keys())
    matched: set[str] = set()

    if explicit and not all_pairs:
        # An explicit pair keeps the source keys it names. Case and outer spaces are
        # ignored, and the keys returned are spelled the way the source spells them.
        matched.update(_explicit_filter_keys(explicit, all_keys))

    if zones or perils:
        zp_set = set(all_keys)
        if zones and not any(is_all_code(z) for z in zones):
            from app.services.region_taxonomy import expand_zone_filters_split

            full_z, bare_area_z = expand_zone_filters_split(zones)
            zp_set = {
                k for k in zp_set
                if k.rsplit("-", 1)[0] in full_z
                or k.rsplit("-", 1)[0].upper() in full_z
                or k.rsplit("-", 1)[0].upper() in bare_area_z
                or k.split("-")[0] in full_z
                or k.split("-")[0].upper() in full_z
            }
        if perils and not any(is_all_code(p) for p in perils):
            p_set = {str(p).strip().upper() for p in perils}
            zp_set = {k for k in zp_set if k.rsplit("-", 1)[-1].strip().upper() in p_set}
        matched.update(zp_set)

    return matched


def _explicit_filter_keys(explicit: list[Any], source_keys: list[str]) -> set[str]:
    """Source keys that the explicit ``regionPerils`` of a filter name.

    A name keeps the source key with the same spelling, ignoring case. When the firm
    region map is on, a firm-region pair (GULF-WS) also keeps every source key the map
    places in that region (US-TX-WS, US-AL-WS, US-MS-WS), the same way a zone pick does.
    A name that matches nothing adds nothing here; the caller decides if that is an error.
    """
    by_upper: dict[str, list[str]] = {}
    for key in source_keys:
        by_upper.setdefault(str(key).strip().upper(), []).append(key)
    wanted = {str(k).strip().upper() for k in explicit if str(k).strip()}
    kept: set[str] = set()
    for name in wanted:
        kept.update(by_upper.get(name, ()))

    from app.services.region_taxonomy import build_area_lookup, load_region_taxonomy, resolve_region_peril

    tax = load_region_taxonomy()
    if tax.active and source_keys:
        lookup = build_area_lookup(tax.regions)
        for key in source_keys:
            resolved = resolve_region_peril(str(key), tax.regions, lookup=lookup)
            if resolved.matched_rule and str(resolved.mapped_region_peril or "").strip().upper() in wanted:
                kept.add(key)
    return kept


def _filter_allowed_rp_ids(
    node: Any,
    universe: set[str] | None,
    table_keys: list[str],
    n_rows: int,
    as_if: "AsIfList | None" = None,
) -> list[int] | None:
    """Row ids (positions in the table's own key list) a region-peril filter keeps.

    None means the filter passes every row. Keys are matched ignoring case. A filter
    that names a zone, peril or pair and keeps none of the table's keys stops the run
    with a clear message: it would otherwise price to zero without saying why. Three
    cases still return an empty list: ``matchNone`` (an explicit empty selection), a
    loss source that lists no loss files at all (nothing has been uploaded), and a
    loss table with no rows (there is nothing to price).

    On an as-if list (`as_if` set) the list is short by nature, so a filter on a region the
    list does not touch keeps nothing and the layer pays zero. Only a filter that names
    nothing the deal's own loss table or the active region map knows is an error there.
    """
    if as_if is not None:
        allowed = _allowed_rp_keys_for_filter(node.params, set(universe or ()) | set(table_keys))
        if allowed is None:
            return None
        keep = {str(key).strip().upper() for key in allowed}
        _check_as_if_filter(node, as_if.deal_keys())
        return [idx for idx, key in enumerate(table_keys) if str(key).strip().upper() in keep]
    # With no upstream loss source the table's own keys stand in for the source list.
    pairs = universe if universe is not None else set(table_keys)
    allowed = _allowed_rp_keys_for_filter(node.params, pairs)
    if allowed is None:
        return None
    ids_by_upper: dict[str, list[int]] = {}
    for idx, key in enumerate(table_keys):
        ids_by_upper.setdefault(str(key).strip().upper(), []).append(idx)
    ids = sorted({idx for key in allowed for idx in ids_by_upper.get(str(key).strip().upper(), ())})
    if ids or not universe or n_rows <= 0:
        return ids
    named = _filter_names(node)
    if not named:
        return ids
    raise _filter_error(node, named, table_keys)


def _filter_names(node: Any) -> list[str]:
    """Every region-peril, zone and peril code a filter names, leaving out ALL."""
    return [
        str(v).strip()
        for field in ("regionPerils", "zones", "perils")
        for v in (node.params.get(field) or [])
        if v and str(v).strip() and not is_all_code(v)
    ]


def _filter_error(node: Any, named: list[str], table_keys: Iterable[str]) -> RegionFilterError:
    label = str(getattr(node, "label", "") or getattr(node, "node_id", "") or "filter")
    return RegionFilterError(
        f"Zone/peril filter '{label}' matches nothing on the loss table: {', '.join(named[:8])}. "
        f"The table has: {', '.join(sorted(str(k) for k in table_keys)[:12])}. "
        "Pick a region and peril the loss table holds."
    )


def _check_as_if_filter(node: Any, deal_keys: set[str]) -> None:
    """Raise when a filter names nothing that the deal's loss table or the region map knows.

    A deal with no loss table at all has nothing to check against, so its filter is taken as typed.
    """
    named = _filter_names(node)
    if not named or not deal_keys:
        return
    on_deal = _allowed_rp_keys_for_filter(node.params, set(deal_keys))
    if on_deal is None or on_deal:
        return
    from app.services.region_taxonomy import build_area_lookup, load_region_taxonomy, resolve_region_peril

    tax = load_region_taxonomy()
    if tax.active:
        lookup = build_area_lookup(tax.regions)
        pairs = [str(k) for k in (node.params.get("regionPerils") or []) if k and not is_all_code(k)]
        zones = [str(z) for z in (node.params.get("zones") or []) if z and not is_all_code(z)]
        if any(resolve_region_peril(k, tax.regions, lookup=lookup).matched_rule for k in pairs):
            return
        countries = {str(r.country or "").strip().upper() for r in tax.regions}
        if any(z.strip().upper() in lookup[0] or z.strip().upper() in countries for z in zones):
            return
    raise _filter_error(node, named, deal_keys)


def _layers_behind(graph: Any, node_id: str) -> list[str]:
    """Labels of the first layers each path from this node reaches."""
    nodes = {n.node_id: n for n in graph.nodes}
    outgoing: dict[str, list[str]] = {}
    for edge in graph.edges:
        outgoing.setdefault(edge.source, []).append(edge.target)
    found: list[str] = []
    seen = {node_id}
    stack = list(reversed(outgoing.get(node_id, [])))
    while stack:
        nid = stack.pop()
        if nid in seen or nid not in nodes:
            continue
        seen.add(nid)
        node = nodes[nid]
        if node.node_type in LAYER_NODE_TYPES:
            found.append(str(node.label or nid))
            continue
        stack.extend(reversed(outgoing.get(nid, [])))
    return found


def _filter_faults(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    filter_universe: dict[str, set[str] | None] | None = None,
) -> list[str]:
    """Every filter of one programme that keeps nothing, each with the deal and the layers it feeds."""
    universes = (
        filter_universe
        if filter_universe is not None
        else filter_pair_universes(programme.graph, programme.sim_set_id, None)
    )
    faults: list[str] = []
    for node in programme.graph.nodes:
        if node.node_type != NodeType.REGION_PERIL_FILTER:
            continue
        try:
            _filter_allowed_rp_ids(
                node, universes.get(node.node_id), rp_keys_for(yelt), len(yelt.losses), _as_if(yelt)
            )
        except RegionFilterError as exc:
            layers = _layers_behind(programme.graph, node.node_id)
            where = f", layer {', '.join(repr(name) for name in layers)}" if layers else ""
            faults.append(f"{_deal_name(programme)}{where}: {exc}")
    return faults


def filters_keeping_nothing(
    graph: Any, sim_set_id: str | None, sim_files: dict[str, list[dict[str, Any]]] | None
) -> list[str]:
    """What the run would say of each filter that keeps no key of this loss table, without running it."""
    universes = filter_pair_universes(graph, sim_set_id, sim_files)
    faults: list[str] = []
    for node in graph.nodes:
        pairs = universes.get(node.node_id)
        if node.node_type != NodeType.REGION_PERIL_FILTER or not pairs:
            continue
        try:
            _filter_allowed_rp_ids(node, pairs, sorted(pairs), 1)
        except RegionFilterError as exc:
            faults.append(str(exc))
    return faults


def _filter_ids_or_every_fault(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    node: Any,
    filter_universe: dict[str, set[str] | None],
    table_keys: list[str],
) -> list[int] | None:
    """`_filter_allowed_rp_ids`, and when it fails, one error that lists every bad filter of the deal."""
    try:
        return _filter_allowed_rp_ids(
            node, filter_universe.get(node.node_id), table_keys, len(yelt.losses), _as_if(yelt)
        )
    except RegionFilterError as exc:
        raise RegionFilterError(" ".join(_filter_faults(programme, yelt, filter_universe)) or str(exc)) from exc


def book_filter_error(
    deals: Iterable[tuple[ProgrammeDeal, YeltTable]], exc: RegionFilterError | CurrencyError
) -> RegionFilterError | CurrencyError:
    """One error that names every deal and layer of a book-level run with a fault the user must fix.

    The faults are a filter that keeps nothing and an FX node that cannot convert. The error is
    of the same kind as `exc`. Called only after `exc` stopped the run, so a healthy book pays
    nothing for it.
    """
    seen: set[str] = set()
    faults: list[str] = []
    for programme, yelt in deals:
        if programme.programme_id in seen:
            continue
        seen.add(programme.programme_id)
        faults.extend(_filter_faults(programme, yelt))
        faults.extend(fx_node_faults(programme, yelt))
    first = str(exc)
    if not any(fault in first or first in fault for fault in faults):
        faults.insert(0, first)
    return type(exc)(" ".join(faults))


def region_peril_reaches_layer(
    programme: ProgrammeDeal,
    region_peril_key: str,
    sim_files: dict[str, list[dict[str, Any]]] | None = None,
) -> bool:
    """True when at least one occurrence or aggregate layer still sees this region-peril.

    Matches ``evaluate_deterministic_run``: the loss's own key counts as one the filter can
    keep, also when the loss table has no row for it. A direct ``REGION_PERIL_FILTER`` parent
    zeros a loss whose key is outside that filter. A layer with no such filter
    keeps the loss. The event reaches the structure when any layer keeps it.
    """
    nodes_by_id = {n.node_id: n for n in programme.graph.nodes}
    incoming: dict[str, list[str]] = {n.node_id: [] for n in programme.graph.nodes}
    for edge in programme.graph.edges:
        if edge.target in incoming:
            incoming[edge.target].append(edge.source)
    filter_universes = filter_pair_universes(programme.graph, programme.sim_set_id, sim_files)

    saw_layer = False
    for node in programme.graph.nodes:
        if node.node_type not in (NodeType.OCC_XL, NodeType.AGG_XL):
            continue
        saw_layer = True
        blocked = False
        for src_id in incoming.get(node.node_id, []):
            src = nodes_by_id.get(src_id)
            if src is None or src.node_type != NodeType.REGION_PERIL_FILTER:
                continue
            allowed = _allowed_rp_keys_for_filter(
                src.params, set(filter_universes.get(src.node_id) or ()) | {str(region_peril_key)}
            )
            if allowed is not None and str(region_peril_key).strip().upper() not in {
                str(k).strip().upper() for k in allowed
            }:
                blocked = True
                break
        if not blocked:
            return True
    return not saw_layer


def _priced_placed_share(node: Any, params: dict | None = None, programme: Any = None) -> float:
    """Share the kernel prices.

    The one share rule (`our_share.layer_share`), the same line every page shows. `params` is
    one tranche of a tower. Nothing is replaced with 100%. When no share is stored anywhere,
    pricing stops.
    """
    if programme is not None:
        from app.services.our_share import layer_share, tranche_node

        share, _basis, _label = layer_share(programme, node if params is None else tranche_node(node, params))
        if share is not None:
            return float(share)
    from app.services.layer_terms import placed_share_or_error, priced_placed_share

    if params is not None:
        return placed_share_or_error(params, where=str(getattr(node, "label", "") or "layer"))
    return priced_placed_share(node)


def _applied_shares(node: Any, programme: Any) -> list[float] | None:
    """Every share the kernel puts on this layer: part of the node cache key.

    The share can come from the contract (signed, estimated or written line, status), so the
    node's own params do not say what its losses were priced at. A tower has one per tranche."""
    if node.node_type not in LAYER_NODE_TYPES:
        return None
    if node.node_type == NodeType.CASCADING_TOWER:
        return [_priced_placed_share(node, params=l, programme=programme) for l in node.params.get("layers") or []]
    return [_priced_placed_share(node, programme=programme)]


def _priced_reinstatements(node: Any, params: dict | None = None) -> float | None:
    from app.services.layer_terms import reinstatements_or_error

    source = params if params is not None else (node.params or {})
    return reinstatements_or_error(source, where=str(getattr(node, "label", "") or "layer"))


def _priced_cession(node: Any) -> float:
    from app.services.layer_terms import cession_or_error

    return cession_or_error(node.params or {}, where=str(getattr(node, "label", "") or "layer"))


def _validate_node_params(node: Any) -> None:
    _check_finite_numbers(node.params, f"Node {node.node_id} params")
    t = node.node_type
    placed_keys = ("placedShare",)
    if t == NodeType.OCC_XL:
        if _num(node, "occLimit") <= 0:
            raise ValueError(f"Node {node.node_id} occLimit must be > 0")
        if _num(node, "occAttachment") < 0:
            raise ValueError(f"Node {node.node_id} occAttachment must be >= 0")
        if _num(node, "occFranchise", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} occFranchise must be >= 0")
        if _num(node, "depositPremium", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} depositPremium must be >= 0")
        rip = _num(node, "ripRate", 0.0)
        if not 0.0 <= rip <= 5.0:
            raise ValueError(f"Node {node.node_id} ripRate must be between 0 and 5")
        reinst = _opt_nullable_float(node, "reinstatements")
        if reinst is not None and reinst < 0:
            raise ValueError(f"Node {node.node_id} reinstatements must be >= 0")
    elif t == NodeType.AGG_XL:
        if _num(node, "aggLimit") <= 0:
            raise ValueError(f"Node {node.node_id} aggLimit must be > 0")
        if _num(node, "aggAttachment") < 0:
            raise ValueError(f"Node {node.node_id} aggAttachment must be >= 0")
        if _num(node, "perEventFranchise", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} perEventFranchise must be >= 0")
        if _num(node, "depositPremium", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} depositPremium must be >= 0")
        cap = _opt_nullable_float(node, "perEventCap")
        if cap is not None and cap <= 0:
            raise ValueError(f"Node {node.node_id} perEventCap must be > 0")
    elif t in (NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE):
        cession = _num(node, "cessionShare", 0.25)
        if not 0.0 <= cession <= 1.0:
            raise ValueError(f"Node {node.node_id} cessionShare must be between 0 and 1")
        if _num(node, "depositPremium", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} depositPremium must be >= 0")
        for key in ("eventCap", "aggCap"):
            v = _opt_nullable_float(node, key)
            if v is not None and v <= 0:
                raise ValueError(f"Node {node.node_id} {key} must be > 0")
    elif t == NodeType.SURPLUS_SHARE:
        if _num(node, "retentionLine", 25.0) <= 0:
            raise ValueError(f"Node {node.node_id} retentionLine must be > 0")
        lines = _num(node, "numLines", 4.0)
        if not 0.0 < lines <= 100.0:
            raise ValueError(f"Node {node.node_id} numLines must be between 0 and 100")
        if _num(node, "depositPremium", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} depositPremium must be >= 0")
    elif t == NodeType.ILW_OPTION:
        trig = _num(node, "trigger", 40.0)
        if trig < 0:
            raise ValueError(f"Node {node.node_id} trigger must be >= 0")
        if _num(node, "limit", 25.0) <= 0:
            raise ValueError(f"Node {node.node_id} limit must be > 0")
        if _num(node, "depositPremium", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} depositPremium must be >= 0")
        exh = _opt_nullable_float(node, "exhaustion")
        if exh is not None and exh < trig:
            raise ValueError(f"Node {node.node_id} exhaustion must be >= trigger")
    elif t == NodeType.CASCADING_TOWER:
        layers = node.params.get("layers") or []
        if not layers:
            raise ValueError(f"Node {node.node_id} cascading tower needs at least one layer")
        for i, layer in enumerate(layers):
            if _opt_float(layer.get("occLimit"), 0.0) <= 0:
                raise ValueError(f"Node {node.node_id} layer {i} occLimit must be > 0")
            if _opt_float(layer.get("occAttachment"), 0.0) < 0:
                raise ValueError(f"Node {node.node_id} layer {i} occAttachment must be >= 0")
            if _opt_float(layer.get("depositPremium"), 0.0) < 0:
                raise ValueError(f"Node {node.node_id} layer {i} depositPremium must be >= 0")
            for skey in ("placedShare", "writtenLine", "estimatedSignedLine", "authorizedLine"):
                if skey in layer and not _is_blank_param(layer.get(skey)):
                    sval = float(layer[skey])
                    if not np.isfinite(sval) or not 0.0 <= sval <= 1.0:
                        raise ValueError(f"Node {node.node_id} layer {i} {skey} must be between 0 and 1")
    elif t == NodeType.EVENT_ORDER_FILTER:
        min_order = _num(node, "minOrder", 2.0)
        if min_order < 1:
            raise ValueError(f"Node {node.node_id} minOrder must be >= 1")
        max_order = _opt_nullable_float(node, "maxOrder")
        if max_order is not None and max_order < min_order:
            raise ValueError(f"Node {node.node_id} maxOrder must be >= minOrder")
        if _num(node, "minLossThreshold", 0.0) < 0:
            raise ValueError(f"Node {node.node_id} minLossThreshold must be >= 0")
    elif t == NodeType.DATE_WINDOW_FILTER:
        for key in ("startDay", "endDay"):
            v = _num(node, key, 1.0 if key == "startDay" else 365.0)
            if not 1 <= v <= 365:
                raise ValueError(f"Node {node.node_id} {key} must be between 1 and 365")
    elif t == NodeType.LOSS_SIZE_FILTER:
        min_l = _num(node, "minLoss", 0.0)
        if min_l < 0:
            raise ValueError(f"Node {node.node_id} minLoss must be >= 0")
        max_l = _opt_nullable_float(node, "maxLoss")
        if max_l is not None and max_l < min_l:
            raise ValueError(f"Node {node.node_id} maxLoss must be >= minLoss")
    elif t == NodeType.REGION_PERIL_FILTER:
        for key in node.params.get("regionPerils", []) or []:
            if not is_all_code(key) and key not in RP_TO_ID:
                from app.services.loss_catalogue import require_known_region_peril
                try:
                    require_known_region_peril(key, row_label=f"Node {node.node_id}")
                except ValueError as exc:
                    raise ValueError(f"Node {node.node_id} references unknown region-peril '{key}'") from exc
        valid_zones = {k.rsplit("-", 1)[0] for k in RP_TO_ID} | {k.split("-")[0] for k in RP_TO_ID}
        valid_zones |= {"US-HI"}
        for z in node.params.get("zones", []) or []:
            if z != "ALL" and z not in valid_zones and not str(z).replace("-", "").isalnum():
                raise ValueError(f"Node {node.node_id} references unknown zone '{z}'")
        valid_perils = {k.rsplit("-", 1)[-1] for k in RP_TO_ID}
        for p in node.params.get("perils", []) or []:
            if p != "ALL" and p not in valid_perils and not str(p).isalnum():
                raise ValueError(f"Node {node.node_id} references unknown peril '{p}'")
    elif t == NodeType.UPLIFT:
        if _num(node, "factor", 1.0) < 0:
            raise ValueError(f"Node {node.node_id} uplift factor must be >= 0")
    elif t == NodeType.FX_CONVERSION:
        for key in ("fxRate", "rate"):
            if key in node.params and not _is_blank_param(node.params.get(key)):
                if _num(node, key, 1.0) <= 0:
                    raise ValueError(f"Node {node.node_id} FX rate must be > 0")
    for key in ("placedShare", "writtenLine", "estimatedSignedLine", "authorizedLine"):
        if key in node.params and not _is_blank_param(node.params.get(key)):
            share = _num(node, key)
            if not 0.0 <= share <= 1.0:
                raise ValueError(f"Node {node.node_id} {key} must be between 0 and 1")


def validate_dag_acyclic(graph: GraphSpec) -> list[str]:
    """Validate DAG structure, term parameters, acyclicity; return topological order."""
    node_ids = [n.node_id for n in graph.nodes]
    if len(node_ids) != len(set(node_ids)):
        raise ValueError("Graph contains duplicate node ids")
    edge_ids = [e.edge_id for e in graph.edges]
    if len(edge_ids) != len(set(edge_ids)):
        raise ValueError("Graph contains duplicate edge ids")
    for node in graph.nodes:
        _validate_node_params(node)
    nodes_by_id = {n.node_id: n for n in graph.nodes}
    in_degree: dict[str, int] = {n.node_id: 0 for n in graph.nodes}
    outgoing: dict[str, list[str]] = {n.node_id: [] for n in graph.nodes}

    for edge in graph.edges:
        if edge.source not in nodes_by_id or edge.target not in nodes_by_id:
            raise ValueError(f"Edge {edge.edge_id} references unknown node")
        outgoing[edge.source].append(edge.target)
        in_degree[edge.target] += 1

    queue = [nid for nid, deg in in_degree.items() if deg == 0]
    topo: list[str] = []
    while queue:
        cur = queue.pop(0)
        topo.append(cur)
        for nxt in outgoing[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    if len(topo) != len(nodes_by_id):
        raise ValueError("Graph contains a cycle")
    _check_fx_node_placement(graph)
    return topo


def _resolve_eval_vendor(programme: ProgrammeDeal, yelt: YeltTable) -> str:
    eval_vendor = (programme.active_model_view or "").strip().upper() or None
    if eval_vendor:
        return eval_vendor
    hint = f"{yelt.sim_set_id} {yelt.name}".upper()
    if "AIR" in hint or "TOUCHSTONE" in hint or "CEDE" in hint:
        return "AIR"
    if "KCC" in hint:
        return "KCC"
    return "RMS"


def _in_date_window(node: Any, days: np.ndarray) -> np.ndarray:
    """Rows whose calendar day lies in the node's window. A window can run over the year end."""
    start_day = int(_opt_float(node.params.get("startDay"), 1.0))
    end_day = int(_opt_float(node.params.get("endDay"), 365.0))
    if start_day <= end_day:
        return (days >= start_day) & (days <= end_day)
    return (days >= start_day) | (days <= end_day)


def _compile_rust_dag_plan(
    *,
    programme: ProgrammeDeal,
    yelt: YeltTable,
    view: ViewOfRisk,
    topo: list[str],
    nodes_by_id: dict[str, Any],
    incoming: dict[str, list[Any]],
    filter_universe: dict[str, set[str]],
    base_losses: np.ndarray,
    eval_vendor: str,
    industry_yelt: YeltTable | None,
    resolved_snapshots: dict[str, tuple[np.ndarray, str]],
    keep_ann_ids: set[str],
    keep_rip_ids: set[str],
    keep_ev_ids: set[str],
    keep_mx_ids: set[str],
) -> tuple[str, list[np.ndarray], bool] | None:
    """Compile a validated programme DAG into a single-call Rust `DagPlan` JSON + external streams.

    Returns `None` if an external stream length differs from `len(base_losses)` so the caller
    can fall back safely to the Python path and preserve exact catalog-alignment error messages.
    """
    import re as _re

    idx_by_id = {nid: idx for idx, nid in enumerate(topo)}
    yelt_rp_keys = rp_keys_for(yelt)
    key_index = {k: i for i, k in enumerate(yelt_rp_keys)}
    group_map = getattr(yelt, "group_losses", None)
    n_rows = int(len(base_losses))
    external_streams: list[np.ndarray] = []
    plan_nodes: list[dict[str, Any]] = []
    used_industry = False
    fx_plans = _fx_node_plans(programme, yelt)

    def _push_ext(arr: np.ndarray) -> int:
        external_streams.append(np.ascontiguousarray(arr, dtype=np.float64))
        return len(external_streams) - 1

    for nid in topo:
        node = nodes_by_id[nid]
        edges_json = [
            {
                "source": idx_by_id[e.source],
                "sign": float(e.sign),
                "weight": float(e.weight),
            }
            for e in incoming[nid]
        ]
        nt = node.node_type
        op: dict[str, Any]

        if nt == NodeType.LOSS_SOURCE:
            raw_sel = node.params.get("selectedJobIds")
            if isinstance(raw_sel, list):
                if len(raw_sel) == 0:
                    op = {"kind": "LossSource", "zero": True}
                elif str(yelt.sim_set_id or "").startswith("sim-vmerge-"):
                    if isinstance(group_map, dict) and any(k.startswith("__node__") for k in group_map):
                        node_arr = group_map.get(f"__node__{node.node_id}")
                        if node_arr is None or len(node_arr) != n_rows:
                            op = {"kind": "LossSource", "zero": True}
                        else:
                            denom_raw = np.where(yelt.losses > 1e-12, yelt.losses, 1.0)
                            ratio = np.where(
                                yelt.losses > 1e-12, np.clip(node_arr / denom_raw, 0.0, 1.0), 0.0
                            )
                            op = {"kind": "LossSource", "external_idx": _push_ext(base_losses * ratio)}
                    else:
                        op = {"kind": "LossSource"}
                else:
                    explicit_files = node.params.get("lossFiles")
                    raw_perils = node.params.get("selectedPerils")
                    allowed_ids: list[int] | None = None
                    if isinstance(explicit_files, list) and len(explicit_files) > 0:
                        allowed_rps = {
                            str(f.get("regionPeril") or f"{f.get('region')}-{f.get('peril')}").strip().upper()
                            for f in explicit_files
                            if isinstance(f, dict)
                            and (f.get("regionPeril") or (f.get("region") and f.get("peril")))
                        }
                        if allowed_rps:
                            allowed_ids = [
                                idx for idx, key in enumerate(yelt_rp_keys) if key.upper() in allowed_rps
                            ]
                    if allowed_ids is None and isinstance(raw_perils, list) and len(raw_perils) > 0:
                        allowed_p = {
                            ("CS" if p == "SCS" else ("WF" if p == "FR" else p))
                            for p in (str(x).strip().upper() for x in raw_perils)
                            if p and p != "ALL"
                        }
                        if allowed_p:
                            allowed_ids = [
                                idx
                                for idx, key in enumerate(yelt_rp_keys)
                                if (
                                    "CS"
                                    if key.rsplit("-", 1)[-1].upper() == "SCS"
                                    else ("WF" if key.rsplit("-", 1)[-1].upper() == "FR" else key.rsplit("-", 1)[-1].upper())
                                )
                                in allowed_p
                            ]
                    op = (
                        {"kind": "LossSource", "allowed_rp_ids": allowed_ids}
                        if allowed_ids is not None
                        else {"kind": "LossSource"}
                    )
            else:
                op = {"kind": "LossSource"}
        elif nt == NodeType.INDUSTRY_INDEX_SOURCE:
            if industry_yelt is None:
                # No index table: the programme's own losses stand in, and an index is never converted.
                idx_raw = _unconverted_deal_view(programme, yelt, view, eval_vendor, base_losses)
                op = (
                    {"kind": "LossSource"}
                    if idx_raw is base_losses
                    else {"kind": "ExternalStream", "external_idx": _push_ext(idx_raw)}
                )
            elif (
                len(industry_yelt.losses) != len(yelt.losses)
                or not np.array_equal(industry_yelt.trial_ids, yelt.trial_ids)
            ):
                raise ValueError(
                    "Industry index catalogue does not line up with the programme loss table "
                    f"({len(industry_yelt.losses):,} rows vs {len(yelt.losses):,}). "
                    "The programme losses are not used as the index, and the index is not used as the programme."
                )
            else:
                used_industry = True
                # The index stays in its own currency. The trigger is tested there.
                ind_ev = apply_deal_view(
                    industry_yelt,
                    programme.uplift_set,
                    view,
                    model_vendor=eval_vendor,
                )
                op = {"kind": "ExternalStream", "external_idx": _push_ext(ind_ev)}
        elif nt == NodeType.PORTFOLIO_ROLLUP:
            scope = scope_from_params(
                node.params,
                as_of_fallback=programme.portfolio_snapshot_date,
                exclude_programme_id=programme.programme_id,
            )
            snap_key = scope.cache_token()
            if snap_key in resolved_snapshots:
                snap_ev = resolved_snapshots[snap_key][0]
                if len(snap_ev) != n_rows:
                    return None
                # The snapshot is in the reporting currency. Convert it to this programme's currency.
                snap_rate = _snapshot_fx_rate(programme)
                if abs(snap_rate - 1.0) > 1e-12:
                    snap_ev = np.asarray(snap_ev, dtype=np.float64) * snap_rate
                op = {"kind": "ExternalStream", "external_idx": _push_ext(snap_ev)}
            else:
                return None
        elif nt == NodeType.REGION_PERIL_FILTER:
            if len(yelt.rp_ids) != n_rows:
                return None
            ext_idx: int | None = None
            raw_cgroups = node.params.get("customGroupings")
            user_group_keys = (
                [k for k in group_map if not k.startswith("__node__")]
                if isinstance(group_map, dict)
                else []
            )
            if isinstance(raw_cgroups, list) and len(raw_cgroups) > 0 and user_group_keys:
                wanted_g = {
                    part.strip().upper()
                    for g in raw_cgroups
                    for part in _re.split(r"[,;|]", str(g))
                    if part.strip()
                }
                if wanted_g:
                    sub_raw = np.zeros(n_rows, dtype=np.float64)
                    for g_key in user_group_keys:
                        g_arr = group_map[g_key]
                        if g_key.upper() in wanted_g and len(g_arr) == n_rows:
                            sub_raw += g_arr
                    denom_raw = np.where(yelt.losses > 1e-12, yelt.losses, 1.0)
                    ratio = np.where(
                        yelt.losses > 1e-12, np.clip(sub_raw / denom_raw, 0.0, 1.0), 0.0
                    )
                    ext_idx = _push_ext(ratio)
            allowed_ids = _filter_ids_or_every_fault(programme, yelt, node, filter_universe, yelt_rp_keys)
            op = {
                "kind": "RegionPerilFilter",
                "allowed_rp_ids": allowed_ids,
                "external_idx": ext_idx,
            }
        elif nt == NodeType.DATE_WINDOW_FILTER:
            if len(yelt.day_of_year) != n_rows:
                return None
            if _as_if(yelt) is not None:
                # The kernel's day is the time order of the list here, so the window is tested
                # on the real calendar day and handed over as a 0/1 share of each row.
                in_window = _in_date_window(node, _as_if(yelt).calendar_days)
                op = {
                    "kind": "RegionPerilFilter",
                    "allowed_rp_ids": None,
                    "external_idx": _push_ext(in_window.astype(np.float64)),
                }
            else:
                op = {
                    "kind": "DateWindowFilter",
                    "start_day": max(0, min(65535, int(_opt_float(node.params.get("startDay"), 1.0)))),
                    "end_day": max(0, min(65535, int(_opt_float(node.params.get("endDay"), 365.0)))),
                }
        elif nt == NodeType.LOSS_SIZE_FILTER:
            op = {
                "kind": "LossSizeFilter",
                "min_loss": _opt_float(node.params.get("minLoss"), 0.0),
                "max_loss": _opt_nullable_float(node, "maxLoss"),
            }
        elif nt == NodeType.EVENT_ORDER_FILTER:
            max_ord = _opt_nullable_float(node, "maxOrder")
            op = {
                "kind": "EventOrderFilter",
                "params": {
                    "min_order": max(0, int(_opt_float(node.params.get("minOrder"), 2.0))),
                    "max_order": int(max_ord) if max_ord is not None else None,
                    "min_loss_threshold": _opt_float(node.params.get("minLossThreshold"), 0.0),
                },
            }
        elif nt == NodeType.UPLIFT:
            op = {
                "kind": "Uplift",
                "factor": _opt_float(node.params.get("factor"), 1.0),
                "additive_load": _opt_float(node.params.get("additiveLoad"), 0.0),
            }
        elif nt == NodeType.FX_CONVERSION:
            op = {
                "kind": "FxConversion",
                "rate": _fx_node_multiplier(programme, yelt, node, fx_plans),
            }
        elif nt == NodeType.OCC_XL:
            op = {
                "kind": "OccXl",
                "params": {
                    "occ_limit": float(node.params["occLimit"]),
                    "occ_attachment": float(node.params["occAttachment"]),
                    "occ_franchise": _opt_float(node.params.get("occFranchise"), 0.0),
                    "reinstatements": _priced_reinstatements(node),
                    "rip_rate": _opt_float(node.params.get("ripRate"), 0.0),
                    "deposit_premium": _opt_float(node.params.get("depositPremium"), 0.0),
                    "placed_share": _priced_placed_share(node, programme=programme),
                },
            }
        elif nt == NodeType.AGG_XL:
            op = {
                "kind": "AggXl",
                "params": {
                    "agg_limit": float(node.params["aggLimit"]),
                    "agg_attachment": float(node.params["aggAttachment"]),
                    "per_event_franchise": _opt_float(node.params.get("perEventFranchise"), 0.0),
                    "per_event_cap": _opt_nullable_float(node, "perEventCap"),
                    "placed_share": _priced_placed_share(node, programme=programme),
                },
            }
        elif nt in (NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE):
            op = {
                "kind": "QuotaShare",
                "params": {
                    "cession_share": _priced_cession(node),
                    "event_cap": _opt_nullable_float(node, "eventCap"),
                    "agg_cap": _opt_nullable_float(node, "aggCap"),
                    "placed_share": _priced_placed_share(node, programme=programme),
                },
            }
        elif nt == NodeType.SURPLUS_SHARE:
            op = {
                "kind": "SurplusShare",
                "params": {
                    "retention_line": _opt_float(node.params.get("retentionLine"), 25.0),
                    "num_lines": _opt_float(node.params.get("numLines"), 4.0),
                    "placed_share": _priced_placed_share(node, programme=programme),
                    "subject_sum_insured": _surplus_sum_insured(node.params),
                },
            }
        elif nt == NodeType.ILW_OPTION:
            trig = _opt_float(node.params.get("trigger"), 40.0)
            lim = _opt_float(node.params.get("limit"), 25.0)
            placed = _priced_placed_share(node, programme=programme)
            raw_exh = _opt_nullable_float(node, "exhaustion")
            exh = raw_exh if (raw_exh is not None and raw_exh > trig) else trig
            trig_type = str(node.params.get("triggerType") or "BINARY").upper()
            op = {
                "kind": "IlwOption",
                "trigger": trig,
                "exhaustion": exh,
                "cap": lim * placed,
                "trigger_type": trig_type,
            }
        elif nt == NodeType.CASCADING_TOWER:
            raw_layers = node.params.get("layers", [])
            op = {
                "kind": "CascadingTower",
                "layers": [
                    {
                        "occ_limit": float(l["occLimit"]),
                        "occ_attachment": float(l["occAttachment"]),
                        "occ_franchise": _opt_float(l.get("occFranchise"), 0.0),
                        "reinstatements": _priced_reinstatements(node, l),
                        "rip_rate": _opt_float(l.get("ripRate"), 0.0),
                        "deposit_premium": _opt_float(l.get("depositPremium"), 0.0),
                        "placed_share": _priced_placed_share(node, params=l, programme=programme),
                    }
                    for l in raw_layers
                ],
            }
        else:
            op = {
                "kind": "PassThrough",
                "is_combination": nt == NodeType.COMBINATION,
                "empty_is_zero": nt in (NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT),
            }

        plan_nodes.append(
            {
                "node_id": nid,
                "edges": edges_json,
                "op": op,
                "keep_ann": nid in keep_ann_ids,
                "keep_rip": nid in keep_rip_ids,
                "keep_ev": nid in keep_ev_ids,
                "keep_mx": nid in keep_mx_ids,
            }
        )

    return json.dumps({"nodes": plan_nodes}), external_streams, used_industry


def evaluate_programmes_batch_rust(
    jobs: list[tuple[ProgrammeDeal, YeltTable, ViewOfRisk, YeltTable | None]],
    *,
    need_events: bool = False,
    need_rollup_events: bool = False,
    need_occurrence: bool = False,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    fault_scope: Iterable[tuple[ProgrammeDeal, YeltTable]] | None = None,
) -> Iterator[
    tuple[
        int,
        dict[str, np.ndarray],
        dict[str, np.ndarray],
        dict[str, np.ndarray],
        dict[str, np.ndarray],
    ]
]:
    """Stream DAG evaluations of a book (see `_evaluate_programmes_batch`).

    When one deal's region filter keeps nothing, or its FX node cannot convert, the error names every deal and layer at fault
    in the whole book, not only the first. `fault_scope` widens that list to deals the caller
    prices outside this batch.
    """
    try:
        yield from _evaluate_programmes_batch(
            jobs,
            need_events=need_events,
            need_rollup_events=need_rollup_events,
            need_occurrence=need_occurrence,
            portfolio_unl_resolver=portfolio_unl_resolver,
        )
    except (RegionFilterError, CurrencyError) as exc:
        # A caller may let go of a job once it is priced (None). A priced deal has no fault to name.
        scope = fault_scope if fault_scope is not None else ((job[0], job[1]) for job in jobs if job is not None)
        raise book_filter_error(scope, exc) from exc


def _evaluate_programmes_batch(
    jobs: list[tuple[ProgrammeDeal, YeltTable, ViewOfRisk, YeltTable | None]],
    *,
    need_events: bool = False,
    need_rollup_events: bool = False,
    need_occurrence: bool = False,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
) -> Iterator[
    tuple[
        int,
        dict[str, np.ndarray],
        dict[str, np.ndarray],
        dict[str, np.ndarray],
        dict[str, np.ndarray],
    ]
]:
    """Stream DAG evaluations across memory-bounded Rayon batches (`eval_dags_batch_rust`).

    Every non-`PORTFOLIO_ROLLUP` deal compiles once and runs in parallel across all physical CPU
    cores inside Rust (with L1-cache filter/uplift fusion and dead-output elision). Deals that
    contain `PORTFOLIO_ROLLUP` nodes or non-aligned external streams fall back transparently to
    `evaluate_programme_dag`. Yields `(job_idx, annual_map, rip_map, event_map, occ_map)` in
    strict `0..len(jobs)-1` order so callers can stream results with bounded peak RAM.
    """
    if not jobs:
        return

    from app.services.runtime_profile import get_runtime_profile

    rt_prof = get_runtime_profile()
    batch_size = 4 if rt_prof.profile == "starter_cloud" else min(max(rt_prof.cpu_cores, 8), 24)
    use_rust_batch = len(jobs) >= 2 and hasattr(rle, "eval_dags_batch_rust")
    internal_lineage = LineageRegistry(persist=False)

    if not use_rust_batch:
        for idx, (prog, prog_yelt, view, ind_yelt) in enumerate(jobs):
            _, vecs = evaluate_programme_dag(
                prog,
                prog_yelt,
                internal_lineage,
                views=[view],
                industry_yelt=ind_yelt,
                portfolio_unl_resolver=portfolio_unl_resolver,
                compute_metrics=False,
                need_events=need_events,
                need_rollup_events=need_rollup_events,
                need_occurrence=need_occurrence,
            )
            vk = view.value
            yield (
                idx,
                vecs["annual"][vk],
                vecs["rip"][vk],
                vecs["events"][vk],
                vecs.get("occurrence", {}).get(vk, {}) if need_occurrence else {},
            )
        return

    for b_start in range(0, len(jobs), batch_size):
        chunk = jobs[b_start : b_start + batch_size]
        batch_items: list[tuple[Any, ...]] = []
        batch_local_indices: list[int] = []
        fallback_local_indices: set[int] = set()

        for ci, (prog, prog_yelt, view, ind_yelt) in enumerate(chunk):
            if any(n.node_type == NodeType.PORTFOLIO_ROLLUP for n in prog.graph.nodes):
                fallback_local_indices.add(ci)
                continue
            topo = validate_dag_acyclic(prog.graph)
            nodes_by_id = {n.node_id: n for n in prog.graph.nodes}
            incoming_edges: dict[str, list[Any]] = {n.node_id: [] for n in prog.graph.nodes}
            for edge in prog.graph.edges:
                incoming_edges[edge.target].append(edge)

            if need_events:
                keep_ann_ids = set(topo)
                keep_rip_ids = set(topo)
                keep_ev_ids = set(topo)
                keep_mx_ids = set(topo) if need_occurrence else set()
            else:
                keep_out_ids = {
                    n.node_id
                    for n in prog.graph.nodes
                    if n.node_type in LAYER_NODE_TYPES
                    or n.node_type in (NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT)
                }
                keep_ann_ids = keep_out_ids
                keep_rip_ids = keep_out_ids
                if need_rollup_events:
                    if graph_uses_explicit_pricing_links(prog.graph):
                        keep_ev_ids = {
                            n.node_id
                            for n in prog.graph.nodes
                            if n.node_type == NodeType.PRICING_OUTPUT
                            and str(n.params.get("contractId") or "").strip()
                        }
                    else:
                        keep_ev_ids = {
                            n.node_id for n in prog.graph.nodes if n.node_type in LAYER_NODE_TYPES
                        }
                else:
                    keep_ev_ids = set()
                keep_mx_ids = keep_out_ids if need_occurrence else set()

            eval_vendor = _resolve_eval_vendor(prog, prog_yelt)
            fx_rate, _ = _programme_fx_rate(prog, prog_yelt)
            base_losses = apply_deal_view(
                prog_yelt, prog.uplift_set, view, model_vendor=eval_vendor, fx_rate=fx_rate
            )
            f_univ = filter_pair_universes(prog.graph, prog.sim_set_id, None)
            compiled = _compile_rust_dag_plan(
                programme=prog,
                yelt=prog_yelt,
                view=view,
                topo=topo,
                nodes_by_id=nodes_by_id,
                incoming=incoming_edges,
                filter_universe=f_univ,
                base_losses=base_losses,
                eval_vendor=eval_vendor,
                industry_yelt=ind_yelt,
                resolved_snapshots={},
                keep_ann_ids=keep_ann_ids,
                keep_rip_ids=keep_rip_ids,
                keep_ev_ids=keep_ev_ids,
                keep_mx_ids=keep_mx_ids,
            )
            if compiled is None:
                fallback_local_indices.add(ci)
                continue
            plan_json, ext_streams, _used_ind = compiled
            batch_items.append(
                (
                    plan_json,
                    np.ascontiguousarray(prog_yelt.trial_ids, dtype=np.uint32),
                    np.ascontiguousarray(prog_yelt.event_ids, dtype=np.uint64),
                    np.ascontiguousarray(prog_yelt.day_of_year, dtype=np.uint16),
                    np.ascontiguousarray(prog_yelt.rp_ids, dtype=np.int32),
                    np.ascontiguousarray(base_losses, dtype=np.float64),
                    int(prog_yelt.num_trials),
                    ext_streams,
                )
            )
            batch_local_indices.append(ci)

        batch_outputs: dict[
            int,
            tuple[
                dict[str, np.ndarray],
                dict[str, np.ndarray],
                dict[str, np.ndarray],
                dict[str, np.ndarray],
            ],
        ] = {}
        if batch_items:
            rust_outs = rle.eval_dags_batch_rust(batch_items)
            for ci, (ann_pairs, rip_pairs, ev_pairs, mx_pairs) in zip(batch_local_indices, rust_outs):
                batch_outputs[ci] = (
                    {k: v for k, v in ann_pairs},
                    {k: v for k, v in rip_pairs},
                    {k: v for k, v in ev_pairs},
                    {k: v for k, v in mx_pairs} if need_occurrence else {},
                )
        batch_items.clear()

        for ci, (prog, prog_yelt, view, ind_yelt) in enumerate(chunk):
            job_idx = b_start + ci
            if ci in batch_outputs:
                ann_m, rip_m, ev_m, occ_m = batch_outputs.pop(ci)
                yield (job_idx, ann_m, rip_m, ev_m, occ_m)
            else:
                _, vecs = evaluate_programme_dag(
                    prog,
                    prog_yelt,
                    internal_lineage,
                    views=[view],
                    industry_yelt=ind_yelt,
                    portfolio_unl_resolver=portfolio_unl_resolver,
                    compute_metrics=False,
                    need_events=need_events,
                    need_rollup_events=need_rollup_events,
                    need_occurrence=need_occurrence,
                )
                vk = view.value
                yield (
                    job_idx,
                    vecs["annual"][vk],
                    vecs["rip"][vk],
                    vecs["events"][vk],
                    vecs.get("occurrence", {}).get(vk, {}) if need_occurrence else {},
                )


def evaluate_programme_dag(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    lineage: LineageRegistry,
    views: list[ViewOfRisk] | None = None,
    industry_yelt: YeltTable | None = None,
    pricing_links: dict[str, PricingLink] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    *,
    compute_metrics: bool = True,
    need_events: bool = True,
    need_rollup_events: bool = False,
    need_occurrence: bool = False,
    sim_files: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[DagEvalResponse, dict[str, dict[str, np.ndarray]]]:
    """Evaluate a programme's DAG on UNADJUSTED and ADJUSTED views via Rust with content-addressed node caching."""
    t0 = time.perf_counter()
    target_views = views or [ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED]
    nodes_by_id = {n.node_id: n for n in programme.graph.nodes}
    incoming: dict[str, list] = {n.node_id: [] for n in programme.graph.nodes}
    out_counts: dict[str, int] = {n.node_id: 0 for n in programme.graph.nodes}
    for edge in programme.graph.edges:
        incoming[edge.target].append(edge)
        out_counts[edge.source] += 1

    keep_event_ids: set[str] = set()
    if need_rollup_events and not need_events:
        if graph_uses_explicit_pricing_links(programme.graph):
            keep_event_ids = {
                n.node_id
                for n in programme.graph.nodes
                if n.node_type == NodeType.PRICING_OUTPUT and str(n.params.get("contractId") or "").strip()
            }
        else:
            keep_event_ids = {n.node_id for n in programme.graph.nodes if n.node_type in LAYER_NODE_TYPES}

    topo = validate_dag_acyclic(programme.graph)
    snapshot_rows: YeltTable | None = None
    if portfolio_unl_resolver is not None and any(
        n.node_type == NodeType.PORTFOLIO_ROLLUP for n in programme.graph.nodes
    ):
        # A programme fed by the book snapshot is priced on the snapshot's rows, which can
        # differ from its own loss table. The caller finds those rows with `event_table`.
        aligned_yelt, industry_yelt, portfolio_unl_resolver = align_snapshot_inputs(
            programme, yelt, target_views, industry_yelt, portfolio_unl_resolver
        )
        if aligned_yelt is not yelt:
            yelt = snapshot_rows = aligned_yelt
    filter_universe = filter_pair_universes(programme.graph, programme.sim_set_id, sim_files)
    _PASS_THROUGH_TYPES = (
        NodeType.COMBINATION,
        NodeType.PRICING_OUTPUT,
        NodeType.YELT_OUTPUT,
        NodeType.EP_OUTPUT,
    )
    _ZERO_TRIALS = np.zeros(yelt.num_trials, dtype=np.float64)

    views_output: dict[str, list[NodeViewMetrics]] = {}
    annual_vectors: dict[str, dict[str, np.ndarray]] = {}
    rip_vectors: dict[str, dict[str, np.ndarray]] = {}
    event_vectors: dict[str, dict[str, np.ndarray]] = {}
    occurrence_vectors: dict[str, dict[str, np.ndarray]] = {}
    cache_hits = 0
    cache_misses = 0
    used_industry_yelt = False
    used_snapshots: dict[str, str] = {}

    fx_rate, fx_tag = _programme_fx_rate(programme, yelt)

    for view in target_views:
        view_key = view.value
        eval_vendor = _resolve_eval_vendor(programme, yelt)
        base_losses = apply_deal_view(
            yelt, programme.uplift_set, view, model_vendor=eval_vendor, fx_rate=fx_rate
        )

        # Fast path: execute the entire DAG in one GIL-released Rust call when Studio metrics/caching aren't needed.
        if not compute_metrics and hasattr(rle, "eval_dag_rust"):
            resolved_snapshots_fast: dict[str, tuple[np.ndarray, str]] = {}
            for nid in topo:
                node = nodes_by_id[nid]
                if node.node_type == NodeType.PORTFOLIO_ROLLUP and portfolio_unl_resolver is not None:
                    scope = scope_from_params(
                        node.params,
                        as_of_fallback=programme.portfolio_snapshot_date,
                        exclude_programme_id=programme.programme_id,
                    )
                    sk = scope.cache_token()
                    if sk not in resolved_snapshots_fast:
                        resolved_snapshots_fast[sk] = portfolio_unl_resolver(scope, view)
                    used_snapshots[scope.manifest_key()] = resolved_snapshots_fast[sk][1]

            if need_events:
                keep_ann_ids = set(topo)
                keep_rip_ids = set(topo)
                keep_ev_ids = set(topo)
                keep_mx_ids = set(topo) if need_occurrence else set()
            else:
                keep_output_ids = {
                    n.node_id
                    for n in programme.graph.nodes
                    if n.node_type in LAYER_NODE_TYPES
                    or n.node_type in (NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT)
                }
                keep_ann_ids = keep_output_ids
                keep_rip_ids = keep_output_ids
                keep_ev_ids = set(keep_event_ids)
                keep_mx_ids = keep_output_ids if need_occurrence else set()

            compiled = _compile_rust_dag_plan(
                programme=programme,
                yelt=yelt,
                view=view,
                topo=topo,
                nodes_by_id=nodes_by_id,
                incoming=incoming,
                filter_universe=filter_universe,
                base_losses=base_losses,
                eval_vendor=eval_vendor,
                industry_yelt=industry_yelt,
                resolved_snapshots=resolved_snapshots_fast,
                keep_ann_ids=keep_ann_ids,
                keep_rip_ids=keep_rip_ids,
                keep_ev_ids=keep_ev_ids,
                keep_mx_ids=keep_mx_ids,
            )
            if compiled is not None:
                plan_json, ext_streams, used_ind_here = compiled
                if used_ind_here:
                    used_industry_yelt = True
                ann_pairs, rip_pairs, ev_pairs, mx_pairs = rle.eval_dag_rust(
                    plan_json,
                    np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32),
                    np.ascontiguousarray(yelt.event_ids, dtype=np.uint64),
                    np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16),
                    np.ascontiguousarray(yelt.rp_ids, dtype=np.int32),
                    np.ascontiguousarray(base_losses, dtype=np.float64),
                    int(yelt.num_trials),
                    ext_streams if ext_streams else None,
                    True,
                )
                views_output[view_key] = []
                annual_vectors[view_key] = {k: v for k, v in ann_pairs}
                rip_vectors[view_key] = {k: v for k, v in rip_pairs}
                event_vectors[view_key] = {k: v for k, v in ev_pairs}
                if need_occurrence:
                    occurrence_vectors[view_key] = {k: v for k, v in mx_pairs}
                cache_misses += len(topo)
                continue

        from app.services.region_taxonomy import region_taxonomy_signature

        pvm_sig = sorted((getattr(yelt, "peril_vendor_map", None) or {}).items())
        view_source_hash = canonical_hash({
            "sim_set": yelt.content_hash,
            "view": view_key,
            "vendor": eval_vendor,
            "fx": fx_tag or "",
            "yelt_ccy": (getattr(yelt, "currency", None) or "USD").upper(),
            "ccy": (programme.currency or "USD").upper(),
            "pvm": pvm_sig,
            "uplift": programme.uplift_set.content_hash if view == ViewOfRisk.ADJUSTED else "UNADJ",
            "tax": region_taxonomy_signature(),
        })

        node_event_streams: dict[str, np.ndarray] = {}
        node_ann: dict[str, np.ndarray] = {}
        node_mx: dict[str, np.ndarray] = {}
        node_ep: dict[str, dict[str, Any]] = {}
        node_rip: dict[str, np.ndarray] = {}
        node_hashes: dict[str, str] = {}
        node_metrics: list[NodeViewMetrics] = []
        fx_plans = _fx_node_plans(programme, yelt)
        resolved_snapshots: dict[str, tuple[np.ndarray, str]] = {}
        remaining_uses = dict(out_counts)
        ev_ids_u64 = np.ascontiguousarray(yelt.event_ids, dtype=np.uint64)
        day_u16 = np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16)

        def _ann_and_mx(ev: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
            if not compute_metrics:
                if not need_events:
                    # Nobody reads these nodes' totals on this path. A pass-through output
                    # that needs the sum computes it itself.
                    return _ZERO_TRIALS, _ZERO_TRIALS
                # Source, filter and uplift nodes return their real annual totals, the same as
                # the Rust DAG path. The largest event is filled in below when it is asked for.
                ann_v = np.bincount(yelt.trial_ids - 1, weights=ev, minlength=yelt.num_trials)
                return ann_v, _ZERO_TRIALS
            ann_v = np.bincount(yelt.trial_ids - 1, weights=ev, minlength=yelt.num_trials)
            mx_v = _max_occ_by_trial(yelt.trial_ids, ev_ids_u64, ev, yelt.num_trials, yelt.day_of_year)
            return ann_v, mx_v

        for nid in topo:
            node = nodes_by_id[nid]
            in_edges = incoming[nid]
            upstream_sig = [
                (node_hashes[e.source], e.sign, e.weight)
                for e in sorted(in_edges, key=lambda x: (x.source, x.edge_id))
            ]
            snap_hash = ""
            if node.node_type == NodeType.INDUSTRY_INDEX_SOURCE and industry_yelt is not None:
                used_industry_yelt = True
            if node.node_type == NodeType.PORTFOLIO_ROLLUP and portfolio_unl_resolver is not None:
                scope = scope_from_params(
                    node.params,
                    as_of_fallback=programme.portfolio_snapshot_date,
                    exclude_programme_id=programme.programme_id,
                )
                snap_cache_key = scope.cache_token()
                if snap_cache_key not in resolved_snapshots:
                    resolved_snapshots[snap_cache_key] = portfolio_unl_resolver(scope, view)
                snap_hash = resolved_snapshots[snap_cache_key][1]
                used_snapshots[scope.manifest_key()] = snap_hash
            fx_node_rate = (
                _fx_node_multiplier(programme, yelt, node, fx_plans)
                if node.node_type == NodeType.FX_CONVERSION
                else None
            )
            node_key = canonical_hash({
                "src": view_source_hash if not in_edges else "",
                "ind": industry_yelt.content_hash if (industry_yelt and node.node_type == NodeType.INDUSTRY_INDEX_SOURCE) else "",
                "ind_ccy": (getattr(industry_yelt, "currency", None) or "USD").upper() if (industry_yelt and node.node_type == NodeType.INDUSTRY_INDEX_SOURCE) else "",
                "fx_rate": fx_node_rate,
                "snap": snap_hash,
                "snap_fx": _snapshot_fx_rate(programme) if snap_hash else None,
                "upstream": upstream_sig,
                "type": node.node_type.value,
                "params": node.params,
                "shares": _applied_shares(node, programme),
                # Source pairs a filter picks from. They can come from the saved loss-file list.
                "pairs": sorted(filter_universe.get(nid) or ()) if node.node_type == NodeType.REGION_PERIL_FILTER else None,
                "tax": region_taxonomy_signature() if node.node_type == NodeType.REGION_PERIL_FILTER else "",
            })
            node_hashes[nid] = node_key

            single_linear = (
                len(in_edges) == 1
                and in_edges[0].sign == 1
                and abs(in_edges[0].weight - 1.0) < 1e-12
            )

            cached = _cache_get(node_key)
            if cached is not None:
                ev_out, ann, mx, rip, ep = cached
                cache_hits += 1
            elif single_linear and node.node_type in _PASS_THROUGH_TYPES:
                # Zero-copy pass-through for 1:1 linear output/combination edges
                src_id = in_edges[0].source
                ev_out = node_event_streams[src_id]
                ann = node_ann[src_id]
                if not compute_metrics and ann is _ZERO_TRIALS:
                    ann = np.bincount(yelt.trial_ids - 1, weights=ev_out, minlength=yelt.num_trials)
                mx = node_mx.get(src_id, _ZERO_TRIALS)
                rip = node_rip.get(src_id, _ZERO_TRIALS)
                ep = node_ep.get(src_id) if compute_metrics else None
                if compute_metrics:
                    if ep is None:
                        ep = _ep_stats_from_vector(ann)
                    _cache_put(node_key, (ev_out, ann, mx, rip, ep))
                cache_misses += 1
            else:
                cache_misses += 1
                if single_linear:
                    combined = node_event_streams[in_edges[0].source]
                elif in_edges:
                    combined = np.zeros_like(base_losses)
                    for e in in_edges:
                        combined += (e.sign * e.weight) * node_event_streams[e.source]
                    # Do not clamp per-row before occurrence summation so subtractive COMBINATION
                    # inputs net across rows of the same occurrence identically whether weight=1.0
                    # or weight!=1.0 (`H-06.2`, matching `engine/src/dag.rs`).
                else:
                    # An output with nothing feeding it is empty. A loss source still reads the
                    # programme loss table in its own branch below.
                    if node.node_type in (NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT):
                        combined = np.zeros_like(base_losses)
                    else:
                        combined = base_losses

                rip = _ZERO_TRIALS

                if node.node_type == NodeType.LOSS_SOURCE:
                    raw_sel = node.params.get("selectedJobIds")
                    if isinstance(raw_sel, list):
                        if len(raw_sel) == 0:
                            ev_out = np.zeros_like(base_losses)
                        elif str(yelt.sim_set_id or "").startswith("sim-vmerge-"):
                            # Vendor-resolved YELT is already masked strictly to this vendor's ticked perils.
                            # On multi-LOSS_SOURCE graphs, isolate strictly to this node's own ticked runs.
                            group_map = getattr(yelt, "group_losses", None)
                            if isinstance(group_map, dict) and any(k.startswith("__node__") for k in group_map):
                                node_arr = group_map.get(f"__node__{node.node_id}")
                                if node_arr is None or len(node_arr) != len(base_losses):
                                    ev_out = np.zeros_like(base_losses)
                                else:
                                    denom_raw = np.where(yelt.losses > 1e-12, yelt.losses, 1.0)
                                    ratio = np.where(
                                        yelt.losses > 1e-12, np.clip(node_arr / denom_raw, 0.0, 1.0), 0.0
                                    )
                                    ev_out = base_losses * ratio
                            else:
                                ev_out = base_losses
                        else:
                            explicit_files = node.params.get("lossFiles")
                            raw_perils = node.params.get("selectedPerils")
                            yelt_rp_keys = rp_keys_for(yelt)
                            mask = None
                            if isinstance(explicit_files, list) and len(explicit_files) > 0:
                                allowed_rps = {
                                    str(f.get("regionPeril") or f"{f.get('region')}-{f.get('peril')}").strip().upper()
                                    for f in explicit_files
                                    if isinstance(f, dict)
                                    and (f.get("regionPeril") or (f.get("region") and f.get("peril")))
                                }
                                if allowed_rps:
                                    allowed_ids = [
                                        idx for idx, key in enumerate(yelt_rp_keys)
                                        if key.upper() in allowed_rps
                                    ]
                                    mask = np.isin(yelt.rp_ids, allowed_ids)
                            if mask is None and isinstance(raw_perils, list) and len(raw_perils) > 0:
                                norm_p = lambda p: "CS" if p == "SCS" else ("WF" if p == "FR" else p)
                                allowed_p = {
                                    norm_p(str(p).strip().upper())
                                    for p in raw_perils
                                    if str(p).strip() and str(p).strip().upper() != "ALL"
                                }
                                if allowed_p:
                                    allowed_ids = [
                                        idx for idx, key in enumerate(yelt_rp_keys)
                                        if norm_p(key.rsplit("-", 1)[-1].upper()) in allowed_p
                                    ]
                                    mask = np.isin(yelt.rp_ids, allowed_ids)
                            ev_out = np.where(mask, base_losses, 0.0) if mask is not None else base_losses
                    else:
                        ev_out = base_losses
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.INDUSTRY_INDEX_SOURCE:
                    if industry_yelt is None:
                        # No index table: the programme's own losses stand in, and an index is never converted.
                        ev_out = _unconverted_deal_view(programme, yelt, view, eval_vendor, base_losses)
                    elif (
                        len(industry_yelt.losses) != len(yelt.losses)
                        or not np.array_equal(industry_yelt.trial_ids, yelt.trial_ids)
                    ):
                        raise ValueError(
                            "Industry index catalogue does not line up with the programme loss table "
                            f"({len(industry_yelt.losses):,} rows vs {len(yelt.losses):,}). "
                            "The programme losses are not used as the index, and the index is not used as the programme."
                        )
                    else:
                        # The index stays in its own currency. The trigger is tested there.
                        ev_out = apply_deal_view(
                            industry_yelt,
                            programme.uplift_set,
                            view,
                            model_vendor=eval_vendor,
                        )
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.PORTFOLIO_ROLLUP:
                    if portfolio_unl_resolver is not None:
                        scope = scope_from_params(
                            node.params,
                            as_of_fallback=programme.portfolio_snapshot_date,
                            exclude_programme_id=programme.programme_id,
                        )
                        ev_out = resolved_snapshots[scope.cache_token()][0]
                        # The snapshot is in the reporting currency. Convert it to this programme's currency.
                        snap_rate = _snapshot_fx_rate(programme)
                        if abs(snap_rate - 1.0) > 1e-12:
                            ev_out = np.asarray(ev_out, dtype=np.float64) * snap_rate
                    else:
                        ev_out = combined
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.REGION_PERIL_FILTER:
                    _require_catalog_alignment(combined, yelt.rp_ids, "region")
                    subj_stream = combined
                    raw_cgroups = node.params.get("customGroupings")
                    group_map = getattr(yelt, "group_losses", None)
                    user_group_keys = (
                        [k for k in group_map if not k.startswith("__node__")]
                        if isinstance(group_map, dict)
                        else []
                    )
                    if isinstance(raw_cgroups, list) and len(raw_cgroups) > 0 and user_group_keys:
                        import re as _re

                        wanted_g = {
                            part.strip().upper()
                            for g in raw_cgroups
                            for part in _re.split(r"[,;|]", str(g))
                            if part.strip()
                        }
                        if wanted_g:
                            sub_raw = np.zeros(len(yelt.losses), dtype=np.float64)
                            for g_key in user_group_keys:
                                g_arr = group_map[g_key]
                                if g_key.upper() in wanted_g and len(g_arr) == len(sub_raw):
                                    sub_raw += g_arr
                            denom_raw = np.where(yelt.losses > 1e-12, yelt.losses, 1.0)
                            ratio = np.where(yelt.losses > 1e-12, np.clip(sub_raw / denom_raw, 0.0, 1.0), 0.0)
                            subj_stream = combined * ratio
                    allowed_ids = _filter_ids_or_every_fault(
                        programme, yelt, node, filter_universe, rp_keys_for(yelt)
                    )
                    if allowed_ids is None:
                        ev_out = subj_stream
                    else:
                        mask = np.isin(yelt.rp_ids, allowed_ids)
                        ev_out = np.where(mask, subj_stream, 0.0)
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.DATE_WINDOW_FILTER:
                    _require_catalog_alignment(combined, yelt.day_of_year, "date")
                    days_src = _as_if(yelt).calendar_days if _as_if(yelt) is not None else yelt.day_of_year
                    grouped = _find_trial_event_groups(yelt.trial_ids, ev_ids_u64, yelt.day_of_year) if _as_if(yelt) is None else None
                    if grouped is not None:
                        te_ord, starts, grp_idx = grouped
                        occ_min_days = np.minimum.reduceat(days_src[te_ord], starts)
                        row_days = np.empty(len(days_src), dtype=days_src.dtype)
                        row_days[te_ord] = occ_min_days[grp_idx]
                        mask = _in_date_window(node, row_days)
                    else:
                        mask = _in_date_window(node, days_src)
                    ev_out = np.where(mask, combined, 0.0)
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.LOSS_SIZE_FILTER:
                    min_l = _opt_float(node.params.get("minLoss"), 0.0)
                    max_l = _opt_nullable_float(node, "maxLoss")
                    grouped = _find_trial_event_groups(yelt.trial_ids, ev_ids_u64, yelt.day_of_year)
                    if grouped is not None:
                        te_ord, starts, grp_idx = grouped
                        ev_sums = np.add.reduceat(combined[te_ord], starts)
                        row_totals = np.empty(len(combined), dtype=np.float64)
                        row_totals[te_ord] = ev_sums[grp_idx]
                        mask = row_totals >= min_l
                        if max_l is not None:
                            mask &= row_totals <= max_l
                    else:
                        mask = combined >= min_l
                        if max_l is not None:
                            mask &= combined <= max_l
                    ev_out = np.where(mask, combined, 0.0)
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.EVENT_ORDER_FILTER:
                    max_ord = _opt_nullable_float(node, "maxOrder")
                    eo_json = json.dumps({
                        "min_order": int(_opt_float(node.params.get("minOrder"), 2.0)),
                        "max_order": int(max_ord) if max_ord is not None else None,
                        "min_loss_threshold": _opt_float(node.params.get("minLossThreshold"), 0.0),
                    })
                    ev_out = rle.eval_event_order_filter_yelt(
                        yelt.trial_ids,
                        np.ascontiguousarray(combined, dtype=np.float64),
                        yelt.num_trials,
                        eo_json,
                        ev_ids_u64,
                        day_u16,
                    )
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.UPLIFT:
                    factor = _opt_float(node.params.get("factor"), 1.0)
                    add_load = _opt_float(node.params.get("additiveLoad"), 0.0)
                    # The additive load is added once per occurrence and shared across its rows.
                    ev_out = uplift_occurrence_rows(
                        occurrence_index(yelt.trial_ids, ev_ids_u64, yelt.day_of_year),
                        combined,
                        factor,
                        add_load,
                    )
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.FX_CONVERSION:
                    ev_out = combined * float(fx_node_rate)
                    ann, mx = _ann_and_mx(ev_out)
                elif node.node_type == NodeType.OCC_XL:
                    p_json = json.dumps({
                        "occ_limit": float(node.params["occLimit"]),
                        "occ_attachment": float(node.params["occAttachment"]),
                        "occ_franchise": _opt_float(node.params.get("occFranchise"), 0.0),
                        "reinstatements": _priced_reinstatements(node),
                        "rip_rate": _opt_float(node.params.get("ripRate"), 0.0),
                        "deposit_premium": _opt_float(node.params.get("depositPremium"), 0.0),
                        "placed_share": _priced_placed_share(node, programme=programme),
                    })
                    ev_out, ann, mx, rip = rle.eval_occ_xl_yelt(
                        yelt.trial_ids,
                        np.ascontiguousarray(combined, dtype=np.float64),
                        yelt.num_trials,
                        p_json,
                        ev_ids_u64,
                        day_u16,
                    )
                elif node.node_type == NodeType.AGG_XL:
                    p_json = json.dumps({
                        "agg_limit": float(node.params["aggLimit"]),
                        "agg_attachment": float(node.params["aggAttachment"]),
                        "per_event_franchise": _opt_float(node.params.get("perEventFranchise"), 0.0),
                        "per_event_cap": _opt_nullable_float(node, "perEventCap"),
                        "placed_share": _priced_placed_share(node, programme=programme),
                    })
                    ev_out, ann, mx = rle.eval_agg_xl_yelt(
                        yelt.trial_ids,
                        np.ascontiguousarray(combined, dtype=np.float64),
                        yelt.num_trials,
                        p_json,
                        ev_ids_u64,
                        day_u16,
                    )
                elif node.node_type in (NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE):
                    p_json = json.dumps({
                        "cession_share": _priced_cession(node),
                        "event_cap": _opt_nullable_float(node, "eventCap"),
                        "agg_cap": _opt_nullable_float(node, "aggCap"),
                        "placed_share": _priced_placed_share(node, programme=programme),
                    })
                    ev_out, ann, mx = rle.eval_quota_share_yelt(
                        yelt.trial_ids,
                        np.ascontiguousarray(combined, dtype=np.float64),
                        yelt.num_trials,
                        p_json,
                        ev_ids_u64,
                        day_u16,
                    )
                elif node.node_type == NodeType.SURPLUS_SHARE:
                    p_json = json.dumps({
                        "retention_line": _opt_float(node.params.get("retentionLine"), 25.0),
                        "num_lines": _opt_float(node.params.get("numLines"), 4.0),
                        "placed_share": _priced_placed_share(node, programme=programme),
                        "subject_sum_insured": _surplus_sum_insured(node.params),
                    })
                    ev_out, ann, mx = rle.eval_surplus_share_yelt(
                        yelt.trial_ids,
                        np.ascontiguousarray(combined, dtype=np.float64),
                        yelt.num_trials,
                        p_json,
                        ev_ids_u64,
                        day_u16,
                    )
                elif node.node_type == NodeType.ILW_OPTION:
                    trig = _opt_float(node.params.get("trigger"), 40.0)
                    lim = _opt_float(node.params.get("limit"), 25.0)
                    placed = _priced_placed_share(node, programme=programme)
                    raw_exh = _opt_nullable_float(node, "exhaustion")
                    exh = raw_exh if (raw_exh is not None and raw_exh > trig) else trig
                    trig_type = str(node.params.get("triggerType") or "BINARY").upper()
                    cap = lim * placed
                    trial_idx = yelt.trial_ids - 1
                    grouped_ilw = (
                        _find_trial_event_groups(yelt.trial_ids, ev_ids_u64, yelt.day_of_year)
                        if trig_type != "AGGREGATE"
                        else None
                    )
                    if grouped_ilw is not None:
                        g_ord, g_starts, g_idx = grouped_ilw
                        c_trials = yelt.trial_ids[g_ord][g_starts]
                        c_days = np.minimum.reduceat(yelt.day_of_year[g_ord], g_starts)
                        c_losses = np.add.reduceat(combined[g_ord], g_starts)
                        c_pos = np.maximum(combined[g_ord], 0.0)
                        c_pos_sums = np.add.reduceat(c_pos, g_starts)
                        c_counts = np.diff(np.append(g_starts, len(combined))).astype(np.float64)
                        c_tidx = c_trials - 1
                        if trig_type == "PRO_RATA" and exh > trig:
                            # The groups are already in occurrence order (day, then first row), so
                            # ties on the day are broken by that order, not by the event id.
                            c_pay, ann, mx = _pro_rata_occurrence_payments(
                                c_losses, c_trials, c_days, None, trig, exh, cap, yelt.num_trials
                            )
                        elif trig_type == "SECOND_EVENT":
                            exceed = c_losses >= trig
                            counts = np.bincount(c_tidx, weights=exceed.astype(np.float64), minlength=yelt.num_trials)
                            hit_trial = counts >= 2.0
                            ann = np.where(hit_trial, cap, 0.0)
                            c_pay = np.where(
                                exceed & hit_trial[c_tidx],
                                cap / np.maximum(counts[c_tidx], 1.0),
                                0.0,
                            )
                            if compute_metrics:
                                mx = np.zeros(yelt.num_trials, dtype=np.float64)
                                np.maximum.at(mx, c_tidx, c_pay)
                            else:
                                mx = _ZERO_TRIALS
                        else:
                            c_pay = np.zeros_like(c_losses)
                            hit_pos = np.flatnonzero(c_losses >= trig)
                            if len(hit_pos):
                                # The groups are in occurrence order (trial, day, then first row), the
                                # same order the Rust kernel uses, so the first hit of a trial is
                                # its first triggering occurrence.
                                _, first_idx = np.unique(c_tidx[hit_pos], return_index=True)
                                c_pay[hit_pos[first_idx]] = cap
                            mx = np.zeros(yelt.num_trials, dtype=np.float64)
                            np.maximum.at(mx, c_tidx, c_pay)
                            ann = mx.copy()
                        row_pay_ord = np.where(
                            c_pos_sums[g_idx] > 1e-12,
                            c_pay[g_idx] * (c_pos / np.maximum(c_pos_sums[g_idx], 1e-12)),
                            c_pay[g_idx] / np.maximum(c_counts[g_idx], 1.0),
                        )
                        ev_out = np.empty_like(combined)
                        ev_out[g_ord] = row_pay_ord
                    elif trig_type == "PRO_RATA" and exh > trig:
                        ev_out, ann, mx = _pro_rata_occurrence_payments(
                            combined,
                            yelt.trial_ids,
                            yelt.day_of_year,
                            yelt.event_ids,
                            trig,
                            exh,
                            cap,
                            yelt.num_trials,
                        )
                    elif trig_type == "AGGREGATE":
                        ann_ind = np.bincount(trial_idx, weights=combined, minlength=yelt.num_trials)
                        if exh > trig:
                            ann = np.clip((ann_ind - trig) / (exh - trig), 0.0, 1.0) * cap
                        else:
                            ann = np.where(ann_ind >= trig, cap, 0.0)
                        # Distribute aggregate ILW payout pro-rata over positive subject rows only
                        # (falling back to even split if none positive) so max_occ <= cap (`H-06.1`).
                        pos_comb = np.maximum(combined, 0.0)
                        pos_sum = np.bincount(trial_idx, weights=pos_comb, minlength=yelt.num_trials)
                        row_cnt = np.bincount(trial_idx, minlength=yelt.num_trials).astype(np.float64)
                        p_denom = pos_sum[trial_idx]
                        ev_out = np.where(
                            p_denom > 1e-12,
                            ann[trial_idx] * (pos_comb / np.maximum(p_denom, 1e-12)),
                            ann[trial_idx] / np.maximum(row_cnt[trial_idx], 1.0),
                        )
                        if compute_metrics:
                            mx = _max_occ_by_trial(
                                yelt.trial_ids, ev_ids_u64, ev_out, yelt.num_trials, yelt.day_of_year
                            )
                        else:
                            mx = _ZERO_TRIALS
                    elif trig_type == "SECOND_EVENT":
                        exceed = combined >= trig
                        counts = np.bincount(trial_idx, weights=exceed.astype(np.float64), minlength=yelt.num_trials)
                        hit_trial = counts >= 2.0
                        ann = np.where(hit_trial, cap, 0.0)
                        ev_out = np.where(
                            exceed & hit_trial[trial_idx],
                            cap / np.maximum(counts[trial_idx], 1.0),
                            0.0,
                        )
                        if compute_metrics:
                            mx = np.zeros(yelt.num_trials, dtype=np.float64)
                            np.maximum.at(mx, trial_idx, ev_out)
                        else:
                            mx = _ZERO_TRIALS
                    else:
                        ev_out = np.zeros_like(combined)
                        hit_pos = np.flatnonzero(combined >= trig)
                        if len(hit_pos):
                            _, first_idx = np.unique(trial_idx[hit_pos], return_index=True)
                            ev_out[hit_pos[first_idx]] = cap
                        mx = np.zeros(yelt.num_trials, dtype=np.float64)
                        np.maximum.at(mx, trial_idx, ev_out)
                        ann = mx.copy()
                elif node.node_type == NodeType.CASCADING_TOWER:
                    raw_layers = node.params.get("layers", [])
                    layers_json = json.dumps([
                        {
                            "occ_limit": float(l["occLimit"]),
                            "occ_attachment": float(l["occAttachment"]),
                            "occ_franchise": _opt_float(l.get("occFranchise"), 0.0),
                            "reinstatements": _priced_reinstatements(node, l),
                            "rip_rate": _opt_float(l.get("ripRate"), 0.0),
                            "deposit_premium": _opt_float(l.get("depositPremium"), 0.0),
                            "placed_share": _priced_placed_share(node, params=l, programme=programme),
                        }
                        for l in raw_layers
                    ])
                    ev_out, ann, mx, rip = rle.eval_cascading_yelt(
                        yelt.trial_ids,
                        np.ascontiguousarray(combined, dtype=np.float64),
                        yelt.num_trials,
                        layers_json,
                        ev_ids_u64,
                        day_u16,
                    )
                else:
                    # Multi-input or weighted COMBINATION / PRICING_OUTPUT / YELT_OUTPUT / EP_OUTPUT
                    ev_out = combined
                    ann = np.bincount(yelt.trial_ids - 1, weights=ev_out, minlength=yelt.num_trials)
                    if compute_metrics:
                        mx = _max_occ_by_trial(
                            yelt.trial_ids, ev_ids_u64, ev_out, yelt.num_trials, yelt.day_of_year
                        )
                    else:
                        mx = _ZERO_TRIALS
                    rip_acc = np.zeros(yelt.num_trials, dtype=np.float64)
                    for e in in_edges:
                        if e.source in node_rip:
                            rip_acc += (e.sign * e.weight) * node_rip[e.source]
                    rip = rip_acc

                if compute_metrics:
                    ep = _ep_stats_from_vector(ann)
                    _cache_put(node_key, (ev_out, ann, mx, rip, ep))
                else:
                    ep = None

            if need_events or remaining_uses[nid] > 0 or (need_rollup_events and nid in keep_event_ids):
                node_event_streams[nid] = ev_out
            node_ann[nid] = ann
            node_rip[nid] = rip
            # OEP is the largest event in the trial, from the same event stream as the annual sum.
            # Only computed when a constraint asks for it, so the default solve keeps one matrix.
            if need_occurrence and mx is _ZERO_TRIALS:
                if ev_out is not None and len(ev_out) == len(yelt.trial_ids):
                    mx = _max_occ_by_trial(
                        yelt.trial_ids,
                        ev_ids_u64,
                        np.asarray(ev_out, dtype=np.float64),
                        yelt.num_trials,
                        yelt.day_of_year,
                    )
                else:
                    mx = np.zeros(yelt.num_trials, dtype=np.float64)
            if compute_metrics or need_occurrence:
                node_mx[nid] = mx
                if compute_metrics and ep is not None:
                    node_ep[nid] = ep

            # Free upstream event streams once their last consumer has evaluated (when caller doesn't need events)
            if not need_events:
                for e in in_edges:
                    remaining_uses[e.source] -= 1
                    if remaining_uses[e.source] <= 0 and not (need_rollup_events and e.source in keep_event_ids):
                        node_event_streams.pop(e.source, None)

            if compute_metrics and ep is not None:
                max_occ_val = float(np.max(mx)) if len(mx) else 0.0
                exp_rip = float(np.mean(rip))
                placed_share = (
                    _priced_placed_share(node, programme=programme)
                    if node.node_type in LAYER_NODE_TYPES
                    else _opt_float(node.params.get("placedShare"), 1.0)
                )
                if node.node_type == NodeType.CASCADING_TOWER and (node.params.get("layers") or []):
                    sub_layers = [l for l in (node.params.get("layers") or []) if isinstance(l, dict)]
                    prem = sum(
                        _opt_float(l.get("depositPremium"), 0.0)
                        * _priced_placed_share(node, params=l, programme=programme)
                        for l in sub_layers
                    )
                    lim = sum(
                        _opt_float(l.get("occLimit"), 0.0)
                        * _priced_placed_share(node, params=l, programme=programme)
                        for l in sub_layers
                    )
                else:
                    prem = _opt_float(node.params.get("depositPremium"), 0.0) * placed_share
                    raw_lim = next(
                        (node.params.get(k) for k in ("occLimit", "aggLimit", "limit") if not _is_blank_param(node.params.get(k))),
                        0.0,
                    )
                    lim = _opt_float(raw_lim, 0.0) * placed_share
                rol = (prem / lim) if lim > 0 and prem > 0 else None
                # Loss ratio needs this node's own premium. Pass-through outputs inherit RIP
                # from upstream terms; dividing EL by that RIP alone invents a ratio.
                elr = (ep["el"] / (prem + exp_rip)) if prem > 0 else None
                pricing = None
                link = (pricing_links or {}).get(nid) if node.node_type == NodeType.PRICING_OUTPUT else None
                if link is not None:
                    tvar_250 = next((pt["tvar"] for pt in ep["ep_points"] if abs(pt["return_period"] - 250.0) < 1e-6), 0.0)
                    pricing = compute_pricing_economics(
                        link,
                        in_edges,
                        nodes_by_id,
                        ann,
                        rip,
                        tvar_250,
                        view=view.value,
                        modelling_programme_id=programme.programme_id,
                        programme=programme,
                    )
                    rol = pricing.rol
                    elr = pricing.loss_ratio

                contributions: list[RegionPerilContribution] = []
                if node.node_type in LAYER_NODE_TYPES and ev_out is not None:
                    contributions = [
                        RegionPerilContribution(region_peril=key, el=el, share=share)
                        for key, el, share in region_peril_contributions(
                            ev_out, yelt.rp_ids, yelt.num_trials, rp_keys=rp_keys_for(yelt)
                        )
                    ]

                node_metrics.append(
                    NodeViewMetrics(
                        node_id=nid,
                        node_label=node.label,
                        node_type=node.node_type,
                        view=view,
                        currency=programme.currency,
                        el=round(ep["el"], 4),
                        sd=round(ep["sd"], 4),
                        max_occ=round(max_occ_val, 4),
                        max_year=round(ep["max_val"], 4),
                        expected_rip=round(exp_rip, 4),
                        rol=round(rol, 4) if rol is not None else None,
                        elr=round(elr, 4) if elr is not None else None,
                        ep_points=[EpPoint(**pt) for pt in ep["ep_points"]],
                        pricing=pricing,
                        contributions=contributions,
                    )
                )

        views_output[view_key] = node_metrics
        event_vectors[view_key] = node_event_streams
        if not compute_metrics and not need_events:
            keep_ids = {
                n.node_id
                for n in programme.graph.nodes
                if n.node_type in LAYER_NODE_TYPES
                or n.node_type in (NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT)
            }
            node_ann = {k: v for k, v in node_ann.items() if k in keep_ids}
            node_rip = {k: v for k, v in node_rip.items() if k in keep_ids}
            if need_occurrence:
                node_mx = {k: v for k, v in node_mx.items() if k in keep_ids}
        annual_vectors[view_key] = node_ann
        rip_vectors[view_key] = node_rip
        if need_occurrence:
            occurrence_vectors[view_key] = node_mx

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    breadcrumb = [
        BreadcrumbStep(entity_type="SIM_SET", entity_id=yelt.sim_set_id, label=yelt.name, content_hash=yelt.content_hash),
    ]
    input_hashes: dict[str, str] = {
        "sim_set": yelt.content_hash,
        "uplift_set": programme.uplift_set.content_hash,
        "graph": programme.graph.content_hash,
    }
    # Currency: write down every conversion that was really done, with its rate and rate table.
    fx_hashes, fx_steps, fx_warnings = _fx_manifest_entries(
        programme,
        yelt,
        industry_yelt=industry_yelt,
        used_industry=used_industry_yelt,
        used_snapshot=bool(used_snapshots),
    )
    breadcrumb.extend(fx_steps)
    input_hashes.update(fx_hashes)
    for nid, link in (pricing_links or {}).items():
        link_rate = link_loss_rate(link, programme)
        if link_rate != 1.0:
            from app.services.currency import FX_PLAN_PROFILE_ID, fx_tag as conversion_tag

            input_hashes[f"fx_link:{nid}"] = conversion_tag(programme.currency, link.currency, link_rate)
            input_hashes["fx_profile"] = FX_PLAN_PROFILE_ID
    if used_industry_yelt and industry_yelt is not None:
        breadcrumb.append(
            BreadcrumbStep(
                entity_type="INDUSTRY_SIM_SET",
                entity_id=industry_yelt.sim_set_id,
                label=industry_yelt.name,
                content_hash=industry_yelt.content_hash,
            )
        )
        input_hashes["industry_sim_set"] = industry_yelt.content_hash
    for snap_date, snap_hash in sorted(used_snapshots.items()):
        breadcrumb.append(
            BreadcrumbStep(
                entity_type="PORTFOLIO_SNAPSHOT",
                entity_id=f"unl-snapshot-{snap_date}",
                label=f"UNL Portfolio Snapshot ({snap_date})",
                content_hash=snap_hash,
            )
        )
        input_hashes[f"portfolio_snapshot:{snap_date}"] = snap_hash
    breadcrumb.extend([
        BreadcrumbStep(
            entity_type="UPLIFT_SET",
            entity_id=programme.uplift_set.uplift_set_id,
            label=programme.uplift_set.name,
            version=f"v{programme.uplift_set.version}",
            content_hash=programme.uplift_set.content_hash,
        ),
        BreadcrumbStep(
            entity_type="PROGRAMME",
            entity_id=programme.programme_id,
            label=f"{programme.cedent_name} — {programme.programme_name}",
        ),
        BreadcrumbStep(
            entity_type="DAG_GRAPH",
            entity_id=programme.graph.graph_id,
            label=programme.graph.name,
            version=f"v{programme.graph.version}",
            content_hash=programme.graph.content_hash,
        ),
    ])
    from app.services.fund_assumptions import technical_pricing_context

    # Record the central technical rates on every priced evaluation. A later
    # change marks this manifest out of date. A read failure is an error.
    technical_record = technical_pricing_context().record()
    manifest = lineage.record_manifest(
        run_type="DAG_EVAL",
        input_hashes=input_hashes,
        parameters={
            "programme_id": programme.programme_id,
            "views": [v.value for v in target_views],
            "technicalAssumptions": technical_record,
        },
        output_payload={k: [m.model_dump(by_alias=True) for m in v] for k, v in views_output.items()},
        breadcrumb=breadcrumb,
    )

    resp = DagEvalResponse(
        programme_id=programme.programme_id,
        graph_id=programme.graph.graph_id,
        graph_version=programme.graph.version,
        currency=programme.currency,
        compute_ms=compute_ms,
        cache_hits=cache_hits,
        cache_misses=cache_misses,
        views=views_output,
        manifest=manifest,
        warnings=fx_warnings,
    )
    if snapshot_rows is not None:
        event_vectors = {k: with_event_table(v, snapshot_rows) for k, v in event_vectors.items()}
    out: dict[str, Any] = {"annual": annual_vectors, "rip": rip_vectors, "events": event_vectors}
    if need_occurrence:
        out["occurrence"] = occurrence_vectors
    return resp, out


def _rounded_ep_points(rows: list[dict[str, Any]]) -> list[PortfolioEpPoint]:
    return [
        PortfolioEpPoint(
            return_period=float(p["return_period"]),
            probability=round(float(p["probability"]), 6),
            oep=round(float(p["oep"]), 4),
            oep_tvar=round(float(p["oep_tvar"]), 4),
            aep=round(float(p["aep"]), 4),
            aep_tvar=round(float(p["aep_tvar"]), 4),
        )
        for p in rows
    ]


def _resolve_prog_yelt(
    prog: ProgrammeDeal,
    default_yelt: YeltTable,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    industry_yelt: YeltTable | None = None,
) -> YeltTable:
    """Use this programme's own loss file. A blank id does not inherit the house catalogue.

    An industry-index id uses the industry catalogue, which is a reference file.
    Any other id that was not loaded stays empty.

    A loaded custom table is used at its own trial count. Standalone pricing
    keeps a short native YELT. Portfolio callers pass the 100k book view in
    yelt_by_sim_id so UNL sees a table on the book clock.
    """
    from app.engine.sim_generator import blank_yelt

    sid = (prog.sim_set_id or "").strip()
    if yelt_by_sim_id:
        # Per-programme view override (`prog:<programme_id>`) prevents cross-deal loss
        # contamination when multiple deals share a base sim_set_id (`C-01`).
        by_prog = yelt_by_sim_id.get(f"prog:{prog.programme_id}")
        if by_prog is not None:
            return by_prog
    if not sid:
        return blank_yelt(num_trials=default_yelt.num_trials)
    if yelt_by_sim_id:
        custom = yelt_by_sim_id.get(sid)
        if custom is not None:
            return custom
    if industry_yelt is not None and sid == industry_yelt.sim_set_id:
        return industry_yelt
    if sid == default_yelt.sim_set_id:
        return default_yelt
    return blank_yelt(num_trials=default_yelt.num_trials, sim_set_id=sid)


# Loss, trial id, event id, region-peril id, and day of year. Same-event rows net before
# occurrence is taken. The day is the fifth column; a chunk without it still works, and the
# whole call then groups on (trial, event id) only.
EventChunk = tuple[np.ndarray, ...]


def _chunk_day(chunk: EventChunk) -> np.ndarray | None:
    """Day-of-year column of an event chunk, or None when the chunk carries no day."""
    return chunk[4] if len(chunk) > 4 else None


def _compute_portfolio_ep_splits(
    port_events: np.ndarray,
    yelt: YeltTable,
    extra_event_chunks: list[EventChunk] | None = None,
    rp_keys: list[str] | None = None,
) -> tuple[list[PortfolioEpPoint], list[PortfolioEpSlice], list[PortfolioEpSlice], list[PortfolioEpSlice]]:
    """OEP, AEP, and the region and peril splits, computed in the Rust kernel.

    Rows that share a trial and an event are summed first, so a retro hedge on that
    event reduces the occurrence. Occurrence is then the largest net event in the trial.
    Aggregate is the full-year sum. The same `compute_ep_stats` routine supplies VaR and TVaR.
    """
    if extra_event_chunks:
        from app.engine.snapshot_table import build_master_peak_event_lookup, pair_cross_vendor_peak_events

        master_peaks: dict[tuple[int, int], tuple[int, int]] | None = None
        if any(len(c) > 5 and bool(c[5]) for c in extra_event_chunks) and len(port_events) > 0 and np.any(port_events):
            master_peaks = build_master_peak_event_lookup(
                yelt.trial_ids, yelt.event_ids, yelt.day_of_year, yelt.rp_ids, port_events
            )
        ev_parts = [np.ascontiguousarray(port_events, dtype=np.float64)]
        tr_parts = [np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32)]
        eid_parts = [np.ascontiguousarray(yelt.event_ids, dtype=np.uint64)]
        rp_parts = [np.ascontiguousarray(yelt.rp_ids, dtype=np.int32)]
        # Occurrence key is (trial, event id). Days are carried along for ordering/display.
        day_parts: list[np.ndarray] | None = [np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16)]
        for chunk in extra_event_chunks:
            ev_c, tr_c, eid_c, rp_c = chunk[0], chunk[1], chunk[2], chunk[3]
            if len(ev_c):
                day_c = _chunk_day(chunk)
                is_xvend = len(chunk) > 5 and bool(chunk[5])
                if is_xvend and master_peaks:
                    d_arr = (
                        np.ascontiguousarray(day_c, dtype=np.uint16)
                        if day_c is not None
                        else np.ones(len(ev_c), dtype=np.uint16)
                    )
                    eid_c, d_paired = pair_cross_vendor_peak_events(
                        np.ascontiguousarray(tr_c, dtype=np.uint32),
                        np.ascontiguousarray(eid_c, dtype=np.uint64),
                        d_arr,
                        np.ascontiguousarray(rp_c, dtype=np.int32),
                        np.ascontiguousarray(ev_c, dtype=np.float64),
                        master_peaks,
                    )
                    if day_c is not None:
                        day_c = d_paired
                ev_parts.append(np.ascontiguousarray(ev_c, dtype=np.float64))
                tr_parts.append(np.ascontiguousarray(tr_c, dtype=np.uint32))
                eid_parts.append(np.ascontiguousarray(eid_c, dtype=np.uint64))
                rp_parts.append(np.ascontiguousarray(rp_c, dtype=np.int32))
                if day_c is None:
                    day_parts = None
                elif day_parts is not None:
                    day_parts.append(np.ascontiguousarray(day_c, dtype=np.uint16))
        all_events = np.ascontiguousarray(np.concatenate(ev_parts), dtype=np.float64)
        all_trials = np.ascontiguousarray(np.concatenate(tr_parts), dtype=np.uint32)
        all_event_ids = np.ascontiguousarray(np.concatenate(eid_parts), dtype=np.uint64)
        all_rps = np.ascontiguousarray(np.concatenate(rp_parts), dtype=np.int32)
        all_days = (
            np.ascontiguousarray(np.concatenate(day_parts), dtype=np.uint16) if day_parts is not None else None
        )
    else:
        all_events = np.ascontiguousarray(port_events, dtype=np.float64)
        all_trials = np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32)
        all_event_ids = np.ascontiguousarray(yelt.event_ids, dtype=np.uint64)
        all_rps = np.ascontiguousarray(yelt.rp_ids, dtype=np.int32)
        all_days = np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16)
    if all_days is not None and len(all_days) != len(all_trials):
        all_days = None

    from app.services.region_taxonomy import remap_keys_for_ep_splits

    raw_keys = list(rp_keys) if rp_keys is not None else rp_keys_for(yelt)
    mapped_keys, region_names, rp_lut, extra_region_labels = remap_keys_for_ep_splits(raw_keys)
    if rp_lut is not None and len(all_rps) > 0:
        safe_idx = np.clip(all_rps, 0, max(len(rp_lut) - 1, 0))
        eff_rps = np.ascontiguousarray(
            np.where((all_rps >= 0) & (all_rps < len(rp_lut)), rp_lut[safe_idx], all_rps),
            dtype=np.int32,
        )
    else:
        eff_rps = all_rps

    if region_names is not None:
        raw = json.loads(
            rle.portfolio_ep_splits(
                all_events,
                all_trials,
                all_event_ids,
                eff_rps,
                int(yelt.num_trials),
                PORTFOLIO_EP_RETURN_PERIODS,
                mapped_keys,
                region_names,
                all_days,
            )
        )
    else:
        raw = json.loads(
            rle.portfolio_ep_splits(
                all_events,
                all_trials,
                all_event_ids,
                eff_rps,
                int(yelt.num_trials),
                PORTFOLIO_EP_RETURN_PERIODS,
                mapped_keys,
                None,
                all_days,
            )
        )

    def _slices(rows: list[dict[str, Any]]) -> list[PortfolioEpSlice]:
        out: list[PortfolioEpSlice] = []
        for row in rows:
            key = str(row["key"])
            dimension = str(row["dimension"])
            if dimension == "REGION":
                label = extra_region_labels.get(key) or _REGION_LABELS.get(key, key)
            elif dimension == "PERIL":
                label = _PERIL_LABELS.get(key, key)
            else:
                label = key
            out.append(
                PortfolioEpSlice(
                    key=key,
                    label=label,
                    dimension=dimension,
                    aal=round(float(row["aal"]), 4),
                    sd=round(float(row["sd"]), 4),
                    max_occ=round(float(row["max_occ"]), 4),
                    max_year=round(float(row["max_year"]), 4),
                    ep_points=_rounded_ep_points(row["ep_points"]),
                )
            )

        def _sort_key(s: PortfolioEpSlice) -> tuple[float, float, str]:
            tvar250 = next((pt.aep_tvar for pt in s.ep_points if abs(pt.return_period - 250.0) < 1e-6), 0.0)
            return (-abs(tvar250), -abs(s.aal), s.key)

        out.sort(key=_sort_key)
        return out

    return (
        _rounded_ep_points(raw["curve"]),
        _slices(raw["by_region"]),
        _slices(raw["by_peril"]),
        _slices(raw["by_region_peril"]),
    )


def _portfolio_profit_build_up(
    *,
    capital: float,
    net_premium: float,
    brokerage: float,
    expected_rip: float,
    expected_loss: float,
    expected_profit: float,
    collateral_yield_pct: float,
    management_fee_pct: float,
    performance_fee_pct: float,
    performance_hurdle_pct: float,
) -> ProfitBuildUp:
    lines: list[ProfitBuildUpLine] = []

    def add(key: str, label: str, amount: float, rate: float | None = None) -> None:
        if abs(amount) < 1e-9:
            return
        lines.append(
            ProfitBuildUpLine(
                key=key,
                label=label,
                amount_m=round(amount, 4),
                rate_pct=None if rate is None else round(rate * 100.0, 4),
                capital_m=None if rate is None else round(capital, 4),
            )
        )

    add("netPremium", "Net premium", net_premium)
    add("brokerage", "Brokerage", -brokerage)
    add("rip", "Reinstatement premium", expected_rip)
    add(
        "collateralYield",
        f"Gross collateral yield on ${capital:.4g}m capital",
        capital * float(collateral_yield_pct),
        collateral_yield_pct,
    )
    add(
        "managementFee",
        f"Management fee on ${capital:.4g}m capital",
        -capital * float(management_fee_pct),
        management_fee_pct,
    )
    add("expectedLoss", "Expected loss", -expected_loss)
    note = None
    if abs(float(performance_fee_pct)) >= 1e-12:
        note = (
            f"Performance fee {float(performance_fee_pct) * 100:.2f}% above a "
            f"{float(performance_hurdle_pct) * 100:.2f}% hurdle is deducted from retro profit "
            "after fees and retro cost. It is not part of this planning profit."
        )
    return ProfitBuildUp(
        label="Planning and portfolio profit",
        capital_m=round(capital, 4),
        expected_profit_m=round(expected_profit, 4),
        lines=lines,
        note=note,
    )


def evaluate_portfolio_rollup(
    *,
    portfolio_id: str,
    portfolio_name: str,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    view: ViewOfRisk,
    total_capital: float,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    industry_yelt: YeltTable | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    include_hedges: bool = True,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    collateral_yield_pct: float = 0.0,
    management_fee_pct: float = 0.0,
    performance_fee_pct: float = 0.0,
    performance_hurdle_pct: float = 0.0,
    target_currency: str | None = None,
) -> PortfolioRollupResponse:
    """Roll up bound programmes/layers into a fund portfolio with ROC/IRR CDF and Euler Co-TVaR.

    `total_capital` is in the reporting currency; the response states it in the book currency.
    `target_currency` fixes the book currency, for a caller that compares several books.

    Long (assumed) layers contribute positive loss, premium, RIP, and collateral.
    Hedge (ceded/retro) layers contribute negative loss (recoveries), negative premium (cost),
    negative RIP, and negative Euler Co-TVaR (tail capital relief).
    """
    from app.services.calc_cache import cached_result, content_hash_of, deal_stamp, remember_result, result_key, revision

    built_revision = revision()
    cache_key = result_key(
        "portfolio_rollup",
        {
            "portfolio_id": portfolio_id,
            "view": view.value,
            "total_capital": total_capital,
            "target_currency": target_currency or "",
            "include_hedges": include_hedges,
            "programmes": deal_stamp(programmes),
            "book": deal_stamp((all_programmes or {}).values()),
            "yelt": content_hash_of(yelt),
            "industry": content_hash_of(industry_yelt),
            "extra_yelts": sorted((sid, content_hash_of(table)) for sid, table in (yelt_by_sim_id or {}).items()),
            "rates": [collateral_yield_pct, management_fee_pct, performance_fee_pct, performance_hurdle_pct],
            "persist": bool(getattr(lineage, "persist", True)),
        },
    )
    cached = cached_result(cache_key)
    if cached is not None:
        return cached
    t0 = time.perf_counter()
    active_progs = [p for p in programmes if include_hedges or not is_hedge_direction(p.direction)]
    # Book totals are stated in one currency. A book in one currency stays in it. A mixed book
    # is converted, programme by programme, to the reporting currency at the plan rate. A
    # currency the rate table does not hold raises CurrencyError: nothing is added one-for-one.
    from app.services.currency import (
        REPORTING_CURRENCY,
        book_currency,
        book_fx_manifest_entries,
        book_fx_rates,
        capital_in_currency,
        convert_rollup_entries,
        shown_currency,
    )

    portfolio_currency = target_currency or book_currency(
        (p.currency for p in active_progs), fallback=shown_currency(yelt.currency)
    )
    book_fx_rates(active_progs, portfolio_currency)  # fail early, naming the programme
    ccy_by_pid: dict[str, str] = {pid: p.currency for pid, p in (all_programmes or {}).items()}
    ccy_by_pid.update({p.programme_id: p.currency for p in active_progs})
    # (programme id, layer id) -> rate applied, for layers that were converted.
    fx_converted: dict[tuple[str, str], float] = {}
    long_progs = [p for p in active_progs if not is_hedge_direction(p.direction)]
    hedge_progs = [p for p in active_progs if is_hedge_direction(p.direction)]
    link_catalog = link_catalog_for_programmes(active_progs, all_programmes)

    layer_rows_meta: list[dict[str, Any]] = []
    layer_ann_list: list[np.ndarray] = []
    layer_rip_list: list[np.ndarray] = []
    breadcrumbs: list[BreadcrumbStep] = [
        BreadcrumbStep(entity_type="SIM_SET", entity_id=yelt.sim_set_id, label=yelt.name, content_hash=yelt.content_hash)
    ]
    input_hashes: dict[str, str] = {"sim_set": yelt.content_hash}
    if industry_yelt is not None and any(is_ilw_programme(p.structure, p.instrument) for p in active_progs):
        breadcrumbs.append(
            BreadcrumbStep(
                entity_type="INDUSTRY_SIM_SET",
                entity_id=industry_yelt.sim_set_id,
                label=industry_yelt.name,
                content_hash=industry_yelt.content_hash,
            )
        )
        input_hashes["industry_sim_set"] = industry_yelt.content_hash

    ann_by_prog: dict[str, dict[str, np.ndarray]] = {}
    rip_by_prog: dict[str, dict[str, np.ndarray]] = {}
    ev_by_prog: dict[str, dict[str, np.ndarray]] = {}
    internal_lineage = LineageRegistry(persist=False)

    # Identify cross-linked programmes so self-linked programmes can be streamed one-by-one without
    # retaining every programme's full annual+RIP dicts simultaneously in RAM.
    cross_ids: set[str] = set()
    for p in active_progs:
        for n in p.graph.nodes:
            if n.node_type == NodeType.PRICING_OUTPUT:
                cid = str(n.params.get("contractId") or "").strip()
                if cid and cid != p.programme_id:
                    cross_ids.add(p.programme_id)
                    cross_ids.add(cid)

    streamed_entries: list[Any] = []
    deferred_progs: list[ProgrammeDeal] = []
    port_rip = np.zeros(yelt.num_trials, dtype=np.float64)
    port_events = np.zeros(len(yelt.losses), dtype=np.float64)
    extra_event_chunks: list[EventChunk] = []
    unified_rp_keys = list(rp_keys_for(yelt))
    unified_rp_index = {key: idx for idx, key in enumerate(unified_rp_keys)}
    prog_yelt_map: dict[str, YeltTable] = {}
    _empty_f64 = np.empty(0, dtype=np.float64)

    def _accumulate_entry_event(
        entry: Any,
        ev_map: dict[str, np.ndarray],
        prog_yelt: YeltTable = yelt,
    ) -> None:
        ev_nid = getattr(entry, "event_node_id", None)
        if not ev_nid or ev_nid not in ev_map:
            return
        ev = ev_map[ev_nid]
        mult = (-1.0 if entry.is_hedge else 1.0) * float(getattr(entry, "event_scale", 1.0))
        if abs(mult) <= 1e-12:
            return
        if prog_yelt is yelt and len(ev) == len(port_events):
            if abs(mult - 1.0) < 1e-12:
                np.add(port_events, ev, out=port_events)
            elif abs(mult + 1.0) < 1e-12:
                np.subtract(port_events, ev, out=port_events)
            else:
                np.add(port_events, ev * mult, out=port_events)
        elif len(ev) == len(prog_yelt.trial_ids):
            nz = np.flatnonzero(np.abs(ev) > 1e-12)
            if nz.size > 0:
                prog_keys = rp_keys_for(prog_yelt)
                if prog_keys != unified_rp_keys[: len(prog_keys)]:
                    lut = np.empty(len(prog_keys), dtype=np.int32)
                    for idx_k, key in enumerate(prog_keys):
                        mapped = unified_rp_index.get(key)
                        if mapped is None:
                            mapped = len(unified_rp_keys)
                            unified_rp_keys.append(key)
                            unified_rp_index[key] = mapped
                        lut[idx_k] = mapped
                    raw_rps = prog_yelt.rp_ids[nz]
                    mapped_rps = np.where((raw_rps >= 0) & (raw_rps < len(lut)), lut[np.clip(raw_rps, 0, max(len(lut) - 1, 0))], raw_rps).astype(np.int32)
                else:
                    mapped_rps = prog_yelt.rp_ids[nz]
                extra_event_chunks.append(
                    (
                        np.ascontiguousarray(ev[nz] * mult, dtype=np.float64),
                        prog_yelt.trial_ids[nz],
                        prog_yelt.event_ids[nz],
                        mapped_rps,
                        prog_yelt.day_of_year[nz],
                        bool(getattr(prog_yelt, "cross_vendor_mapped", False)),
                    )
                )

    def _collect_prog(
        prog: ProgrammeDeal,
        ann_map: dict[str, np.ndarray],
        rip_map: dict[str, np.ndarray],
        ev_map: dict[str, np.ndarray],
        prog_yelt: YeltTable = yelt,
    ) -> None:
        prog_yelt_map[prog.programme_id] = prog_yelt
        if prog.programme_id in cross_ids:
            deferred_progs.append(prog)
            ann_by_prog[prog.programme_id] = ann_map
            rip_by_prog[prog.programme_id] = rip_map
            ev_by_prog[prog.programme_id] = ev_map
        else:
            local = extract_rollup_layers(
                [prog],
                {prog.programme_id: ann_map},
                {prog.programme_id: rip_map},
                all_programmes=link_catalog,
                include_1x=False,
                consume_maps=True,
                kernel_maps=True,
            )
            fx_converted.update(convert_rollup_entries(local, ccy_by_pid, portfolio_currency))
            for e in local:
                if len(e.rip_vec):
                    if e.is_hedge:
                        np.subtract(port_rip, e.rip_vec, out=port_rip)
                    else:
                        np.add(port_rip, e.rip_vec, out=port_rip)
                    e.rip_vec = _empty_f64
                _accumulate_entry_event(e, ev_map, prog_yelt)
            ev_map.clear()
            streamed_entries.extend(local)

    # Evaluate long programmes first so any UNL retro hedge can snapshot our own UNL book.
    # Batch deals through Rayon (`evaluate_programmes_batch_rust`) so 500-deal portfolio rollups
    # saturate all CPU cores inside Rust while streaming chunks immediately to bound peak RAM.
    long_jobs = [
        (prog, _resolve_prog_yelt(prog, yelt, yelt_by_sim_id, industry_yelt), view, industry_yelt)
        for prog in long_progs
    ]
    # Read only when a region filter fails, to name every deal at fault.
    book_tables = (
        (prog, _resolve_prog_yelt(prog, yelt, yelt_by_sim_id, industry_yelt)) for prog in [*long_progs, *hedge_progs]
    )
    warnings: list[str] = []
    # Programmes that name a loss table nobody could load. They run on an empty table.
    missing_tables = {
        p.programme_id
        for p in active_progs
        if (p.sim_set_id or "").strip()
        and f"prog:{p.programme_id}" not in (yelt_by_sim_id or {})
        and (p.sim_set_id or "").strip() not in (yelt_by_sim_id or {})
        and _resolve_prog_yelt(p, yelt, yelt_by_sim_id, industry_yelt).content_hash == "blank-yelt"
    }
    # Hedges priced on the book snapshot. Their loss is known whatever their own table is.
    on_snapshot: set[str] = set()

    def _record_programme_fx(
        prog: ProgrammeDeal, hashes: dict[str, str], steps: list[BreadcrumbStep], notes: list[str]
    ) -> None:
        """Every conversion and every guess about currency made for one programme, by name."""
        if prog.programme_id in missing_tables:
            notes = [
                f"its loss table '{prog.sim_set_id}' could not be loaded, so its expected loss is not known "
                "and no loss is in the totals."
            ]
            hashes, steps = {}, []
        for fx_key, fx_value in hashes.items():
            input_hashes[f"{prog.programme_id}:{fx_key}"] = fx_value
        breadcrumbs.extend(steps)
        for note in notes:
            line = f"{prog.programme_name or prog.programme_id}: {note}"
            if line not in warnings:
                warnings.append(line)

    for job_idx, ann_m, rip_m, ev_m, _occ_m in evaluate_programmes_batch_rust(
        long_jobs,
        need_events=False,
        need_rollup_events=True,
        fault_scope=book_tables,
    ):
        prog, prog_yelt, _v, _ind = long_jobs[job_idx]
        _collect_prog(prog, ann_m, rip_m, ev_m, prog_yelt)
        breadcrumbs.append(
            BreadcrumbStep(
                entity_type="PROGRAMME",
                entity_id=prog.programme_id,
                label=f"{prog.cedent_name} — {prog.programme_name}",
                version=f"v{prog.graph.version}",
                content_hash=prog.graph.content_hash,
            )
        )
        input_hashes[prog.programme_id] = prog.graph.content_hash
        _record_programme_fx(
            prog,
            *_fx_manifest_entries(
                prog,
                prog_yelt,
                industry_yelt=industry_yelt,
                used_industry=any(n.node_type == NodeType.INDUSTRY_INDEX_SOURCE for n in prog.graph.nodes),
            ),
        )

    fallback_unl_cache: dict[str, tuple[np.ndarray, str]] = {}

    def _effective_unl_resolver(scope: PortfolioScope, v: ViewOfRisk) -> tuple[np.ndarray, str]:
        if portfolio_unl_resolver is not None:
            return portfolio_unl_resolver(scope, v)
        key = f"{scope.cache_token()}:{v.value}"
        if key not in fallback_unl_cache:
            pool = list((all_programmes or {}).values()) or list(long_progs)
            if scope.book_source != "PLANNED":
                pool = select_snapshot_candidates(
                    pool,
                    as_of_date=scope.as_of_date,
                    exclude_programme_id=scope.exclude_programme_id,
                )
            included = apply_scope(pool, scope)
            industry = industry_yelt if any(is_ilw_programme(d.structure, d.instrument) for d in included) else None
            if len(fallback_unl_cache) >= 4:
                fallback_unl_cache.pop(next(iter(fallback_unl_cache)))
            fallback_unl_cache[key] = compute_unl_portfolio_events(
                included,
                yelt,
                v,
                all_deals=all_programmes,
                as_of_date=scope.as_of_date,
                industry_yelt=industry,
                scope_token=scope.cache_token(),
                yelt_by_sim_id=yelt_by_sim_id,
            )
        return fallback_unl_cache[key]

    for prog in hedge_progs:
        prog_yelt = _resolve_prog_yelt(prog, yelt, yelt_by_sim_id, industry_yelt)
        try:
            dag_resp, vecs = evaluate_programme_dag(
                prog,
                prog_yelt,
                internal_lineage,
                views=[view],
                industry_yelt=industry_yelt,
                portfolio_unl_resolver=_effective_unl_resolver,
                compute_metrics=False,
                need_events=False,
                need_rollup_events=True,
            )
        except (RegionFilterError, CurrencyError) as exc:
            raise book_filter_error(book_tables, exc) from exc
        hedge_events = vecs["events"][view.value]
        if event_table(hedge_events, prog_yelt) is not prog_yelt:
            on_snapshot.add(prog.programme_id)
            missing_tables.discard(prog.programme_id)
        _collect_prog(
            prog,
            vecs["annual"][view.value],
            vecs["rip"][view.value],
            hedge_events,
            event_table(hedge_events, prog_yelt),
        )
        del vecs
        for k, h in dag_resp.manifest.input_hashes.items():
            if k.startswith("portfolio_snapshot:"):
                input_hashes[k] = h
        breadcrumbs.append(
            BreadcrumbStep(
                entity_type="PROGRAMME",
                entity_id=prog.programme_id,
                label=f"{prog.cedent_name} — {prog.programme_name} (Hedge)",
                version=f"v{prog.graph.version}",
                content_hash=prog.graph.content_hash,
            )
        )
        input_hashes[prog.programme_id] = prog.graph.content_hash
        _record_programme_fx(
            prog,
            {
                k: h
                for k, h in dag_resp.manifest.input_hashes.items()
                if k.startswith(_FX_MANIFEST_KEYS)
            },
            [s for s in dag_resp.manifest.breadcrumb if s.entity_type in ("FX_CONVERSION", "FX_WARNING")],
            dag_resp.warnings,
        )

    entries = streamed_entries
    fallback_unl_cache.clear()
    if deferred_progs:
        deferred_entries = extract_rollup_layers(
            deferred_progs,
            ann_by_prog,
            rip_by_prog,
            all_programmes=link_catalog,
            include_1x=False,
            consume_maps=True,
            kernel_maps=True,
        )
        fx_converted.update(convert_rollup_entries(deferred_entries, ccy_by_pid, portfolio_currency))
        for e in deferred_entries:
            src_pid = getattr(e, "source_programme_id", "") or e.programme_id
            if src_pid in ev_by_prog:
                _accumulate_entry_event(e, ev_by_prog[src_pid], prog_yelt_map.get(src_pid, yelt))
        entries.extend(deferred_entries)
    ann_by_prog.clear()
    rip_by_prog.clear()
    ev_by_prog.clear()

    blank_pool = list((all_programmes or {}).values()) or list(programmes)
    blank_loss = {
        p.programme_id
        for p in blank_pool
        if not str(getattr(p, "sim_set_id", "") or "").strip()
    } | missing_tables
    blank_loss -= on_snapshot
    for entry in entries:
        if entry is None:
            continue
        source = getattr(entry, "source_programme_id", "") or entry.programme_id
        entry.no_loss_data = entry.programme_id in blank_loss or source in blank_loss

    m_layers = len(entries)
    layer_matrix = np.empty((m_layers, yelt.num_trials), dtype=np.float64)
    expected_hedge_recovery = 0.0
    fits_by_programme = None
    if view == ViewOfRisk.ADJUSTED and entries:
        from app.engine.experience_blend import load_fit_map

        fits_by_programme = load_fit_map(
            [e.programme_id for e in entries] + [getattr(e, "source_programme_id", "") for e in entries]
        )

    prog_vendor_by_id: dict[str, str | None] = {}
    prog_name_by_id: dict[str, str] = {}
    for p in blank_pool:
        prog_vendor_by_id[p.programme_id] = getattr(p, "active_model_view", None)
        prog_name_by_id[p.programme_id] = getattr(p, "programme_name", "") or ""
    for p in programmes:
        prog_vendor_by_id[p.programme_id] = getattr(p, "active_model_view", None)
        prog_name_by_id[p.programme_id] = getattr(p, "programme_name", "") or ""

    for idx in range(m_layers):
        entry = entries[idx]
        entries[idx] = None  # type: ignore[call-overload]
        sign = -1.0 if entry.is_hedge else 1.0
        if entry.is_hedge:
            np.negative(entry.loss_vec, out=layer_matrix[idx])
            if len(entry.rip_vec):
                port_rip -= entry.rip_vec
            expected_hedge_recovery += float(np.mean(entry.loss_vec))
        else:
            layer_matrix[idx] = entry.loss_vec
            if len(entry.rip_vec):
                port_rip += entry.rip_vec
        ep_l = _ep_stats_from_vector(entry.loss_vec)
        sa_tvar_by_rp = {int(round(p["return_period"])): float(p["tvar"]) for p in ep_l["ep_points"]}
        sa_tvar_250_pos = sa_tvar_by_rp.get(250, 0.0)
        model_el = float(ep_l["el"])
        blend_delta = 0.0
        rip_blend_delta = 0.0
        eff_exp_rip = float(entry.expected_rip)
        if not entry.is_hedge and fits_by_programme and entry.signed_line > 1e-12:
            from app.engine.experience_blend import economics_expected_rip, economics_from_candidates, rollup_mix_keys

            share = float(entry.signed_line)
            entry_vendor = (
                prog_vendor_by_id.get(getattr(entry, "source_programme_id", "") or "")
                or prog_vendor_by_id.get(entry.programme_id)
            )
            # The saved experience mix is an amount in the programme's own currency. Blend
            # there, then restate in book currency. The rate is 1.0 for an unconverted layer.
            entry_fx = fx_converted.get((entry.programme_id, entry.layer_id), 1.0)
            blended = economics_from_candidates(
                rollup_mix_keys(entry, entry.programme_id),
                model_el / entry_fx,
                share,
                fits_by_programme,
                active_vendor=entry_vendor,
                rates={entry.programme_id: entry.owner_mix_rate},
            ) * entry_fx
            blend_delta = float(blended) - model_el
            max_rip_1x = getattr(entry, "max_rip_1x", None)
            max_rip_line = None if max_rip_1x is None else float(max_rip_1x) * share
            eff_exp_rip = economics_expected_rip(
                float(entry.expected_rip),
                model_el,
                float(blended),
                max_rip=max_rip_line,
                rip_rate_per_loss=float(getattr(entry, "rip_rate_per_loss", 0.0) or 0.0),
                view=view.value,
                is_hedge=False,
            )
            rip_blend_delta = eff_exp_rip - float(entry.expected_rip)
        brokerage_cash = 0.0 if entry.is_hedge else float(entry.premium) * float(entry.brokerage_pct)
        layer_rows_meta.append({
            "programme_id": entry.programme_id,
            "programme_name": prog_name_by_id.get(entry.programme_id, ""),
            "layer_id": entry.layer_id,
            "layer_name": entry.layer_name,
            "cedent_name": entry.cedent_name,
            "direction": entry.direction,
            "is_hedge": entry.is_hedge,
            "limit": entry.limit,
            "premium": entry.premium,
            "signed_premium": sign * entry.premium,
            "signed_line": entry.signed_line,
            "raw_el": model_el,
            "no_loss_data": bool(getattr(entry, "no_loss_data", False)),
            "blend_delta": blend_delta,
            "rip_blend_delta": rip_blend_delta,
            "brokerage_cash": brokerage_cash,
            "sa_tvar_250_pos": sa_tvar_250_pos,
            "sa_tvar_by_rp": sa_tvar_by_rp,
            "signed_exp_rip": sign * eff_exp_rip,
        })
        del entry
    entries.clear()

    port_loss = layer_matrix.sum(axis=0)
    gross_premium = sum(r["premium"] for r in layer_rows_meta if not r["is_hedge"])
    hedge_premium = sum(r["premium"] for r in layer_rows_meta if r["is_hedge"])
    net_premium = gross_premium - hedge_premium
    deployed_collateral = sum(
        deployed_capital_m(r["limit"], r["premium"], is_hedge=r["is_hedge"]) for r in layer_rows_meta
    )
    # Fund capital is typed in the reporting currency. Measure it in the book's currency.
    stated_capital = total_capital
    total_capital = capital_in_currency(stated_capital, portfolio_currency)
    capital_utilization_pct = (deployed_collateral / total_capital) * 100.0 if total_capital > 0 else 0.0
    capital_headroom_m = total_capital - deployed_collateral
    capital_exceeded = deployed_collateral > total_capital + 1e-6
    hedge_count = sum(1 for r in layer_rows_meta if r["is_hedge"])

    gross_yield_on_capital = total_capital * float(collateral_yield_pct)
    management_fee_on_capital = total_capital * float(management_fee_pct)
    net_yield_on_capital = gross_yield_on_capital - management_fee_on_capital
    brokerage_cash = sum(float(r["brokerage_cash"]) for r in layer_rows_meta)
    blend_extra_loss = sum(float(r["blend_delta"]) for r in layer_rows_meta)
    rip_blend_extra = sum(float(r.get("rip_blend_delta", 0.0)) for r in layer_rows_meta)
    trial_profit = (
        net_premium - brokerage_cash + port_rip + rip_blend_extra + net_yield_on_capital - port_loss - blend_extra_loss
    )
    trial_roc_pct = (trial_profit / total_capital) * 100.0

    multi_cotvar = rle.euler_cotvar_multi(
        np.ascontiguousarray(layer_matrix, dtype=np.float64), DEFAULT_RETURN_PERIODS
    )
    cotvar_results_by_rp = {
        int(round(rp)): res for rp, res in zip(DEFAULT_RETURN_PERIODS, multi_cotvar)
    }
    port_var_250, port_tvar_250, co_tvars = cotvar_results_by_rp[250]
    del layer_matrix
    ep_curve, ep_by_region, ep_by_peril, ep_by_region_peril = _compute_portfolio_ep_splits(
        port_events,
        yelt,
        extra_event_chunks=extra_event_chunks or None,
        rp_keys=unified_rp_keys,
    )
    port_events = None
    extra_event_chunks.clear()
    _trim_memory()
    cotvar_sum_diff = abs(float(np.sum(co_tvars)) - float(port_tvar_250))

    from app.models.domain import LayerCotvarPoint

    def _cotvar_metrics(
        co_val: float, sa_pos: float, exp_profit_val: float, hedge: bool
    ) -> tuple[float, float, float | None, str | None]:
        sa_signed = -sa_pos if hedge else sa_pos
        if hedge:
            div_c = (1.0 - abs(co_val) / sa_pos) * 100.0 if sa_pos > 0 else 0.0
            mr = (exp_profit_val / co_val) * 100.0 if co_val < -1e-9 else 0.0
        else:
            div_c = (1.0 - co_val / sa_pos) * 100.0 if sa_pos > 0 else 0.0
            mr = (exp_profit_val / co_val) * 100.0 if co_val > 0 else 0.0
        if abs(mr) >= 100_000:
            return sa_signed, div_c, None, "n/m"
        return sa_signed, div_c, round(mr, 2), None

    alloc_rows: list[LayerAllocationRow] = []
    for idx, meta in enumerate(layer_rows_meta):
        is_hedge = meta["is_hedge"]
        sa_tvar_250_pos = meta["sa_tvar_250_pos"]
        co_tvar = float(co_tvars[idx])
        el_signed = (-meta["raw_el"] if is_hedge else meta["raw_el"]) + float(meta["blend_delta"])
        exp_rip_l = meta["signed_exp_rip"]
        exp_profit_l = meta["signed_premium"] + exp_rip_l - el_signed - float(meta["brokerage_cash"])
        sa_tvar_signed, div_credit, shown_roc, roc_note = _cotvar_metrics(
            co_tvar, sa_tvar_250_pos, exp_profit_l, is_hedge
        )
        rp_map: dict[str, LayerCotvarPoint] = {}
        sa_by_rp = meta.get("sa_tvar_by_rp") or {}
        for rp_int, (_, _, rp_co_vec) in cotvar_results_by_rp.items():
            rp_co = float(rp_co_vec[idx])
            rp_sa_pos = float(sa_by_rp.get(rp_int, sa_tvar_250_pos))
            rp_sa_signed, rp_div, rp_mroc, rp_note = _cotvar_metrics(
                rp_co, rp_sa_pos, exp_profit_l, is_hedge
            )
            rp_map[str(rp_int)] = LayerCotvarPoint(
                standalone_tvar=round(rp_sa_signed, 4),
                euler_cotvar=round(rp_co, 4),
                diversification_credit_pct=round(rp_div, 2),
                marginal_roc_pct=rp_mroc,
                marginal_roc_note=rp_note,
            )
        unknown_loss = bool(meta.get("no_loss_data"))
        alloc_rows.append(
            LayerAllocationRow(
                programme_id=meta["programme_id"],
                programme_name=meta.get("programme_name", ""),
                layer_id=meta["layer_id"],
                layer_name=meta["layer_name"],
                cedent_name=meta["cedent_name"],
                direction=meta["direction"],
                is_hedge=is_hedge,
                limit=round(meta["limit"], 4),
                premium=round(meta["signed_premium"], 4),
                signed_line=round(meta["signed_line"], 4),
                el=None if unknown_loss else round(el_signed, 4),
                no_loss_data=unknown_loss,
                expected_rip=round(exp_rip_l, 4),
                brokerage=round(float(meta["brokerage_cash"]), 4),
                expected_profit=round(exp_profit_l, 4),
                standalone_tvar_250=round(sa_tvar_signed, 4),
                euler_cotvar_250=round(co_tvar, 4),
                diversification_credit_pct=round(div_credit, 2),
                marginal_roc_pct=shown_roc,
                marginal_roc_note=roc_note,
                cotvar_by_rp=rp_map,
            )
        )

    sorted_roc_desc = np.sort(trial_roc_pct)[::-1]
    n = len(sorted_roc_desc)
    sample_probs = list(np.linspace(0.0, 0.90, 46)) + list(np.linspace(0.91, 0.99, 17)) + [0.992, 0.994, 0.996, 0.998, 0.999, 0.9995, 1.0]
    cdf_curve = []
    for p in sample_probs:
        idx_p = min(n - 1, max(0, int(round(p * (n - 1)))))
        cdf_curve.append(CdfPoint(cumulative_prob=round(p * 100.0, 2), roc_pct=round(float(sorted_roc_desc[idx_p]), 2)))

    def pct_val(p: float) -> float:
        idx_p = min(n - 1, max(0, int(round(p * (n - 1)))))
        return round(float(sorted_roc_desc[idx_p]), 2)

    quantiles = {
        "mean": round(float(np.mean(trial_roc_pct)), 2),
        "max": round(float(sorted_roc_desc[0]), 2),
        "noEvents": round(((net_premium - brokerage_cash + net_yield_on_capital) / total_capital) * 100.0, 2),
        "25.0th": pct_val(0.25),
        "50.0th": pct_val(0.50),
        "75.0th": pct_val(0.75),
        "90.0th": pct_val(0.90),
        "95.0th": pct_val(0.95),
        "98.0th": pct_val(0.98),
        "99.0th": pct_val(0.99),
        "99.6th": pct_val(0.996),
    }

    guidelines = [
        GuidelineCheck(percentile=95.0, label="95.0th% (1-in-20)", threshold_roc_pct=-15.0, actual_roc_pct=quantiles["95.0th"], passed=quantiles["95.0th"] >= -15.0),
        GuidelineCheck(percentile=98.0, label="98.0th% (1-in-50)", threshold_roc_pct=-30.0, actual_roc_pct=quantiles["98.0th"], passed=quantiles["98.0th"] >= -30.0),
        GuidelineCheck(percentile=99.0, label="99.0th% (1-in-100)", threshold_roc_pct=-45.0, actual_roc_pct=quantiles["99.0th"], passed=quantiles["99.0th"] >= -45.0),
        GuidelineCheck(percentile=99.6, label="99.6th% (1-in-250)", threshold_roc_pct=-65.0, actual_roc_pct=quantiles["99.6th"], passed=quantiles["99.6th"] >= -65.0),
    ]

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    exp_loss = float(np.mean(port_loss)) + blend_extra_loss
    exp_rip = float(np.mean(port_rip)) + rip_blend_extra
    exp_profit = float(np.mean(trial_profit))
    break_even_prob = float(np.mean(trial_profit >= 0.0)) * 100.0
    rotvar = (exp_profit / float(port_tvar_250)) * 100.0 if float(port_tvar_250) > 1e-9 else 0.0

    if fx_converted:
        # Programmes were converted: write the book currency, the rate table and each rate used.
        fx_entries = book_fx_manifest_entries(active_progs, portfolio_currency)
        input_hashes.update(fx_entries)
        for fx_key, fx_value in sorted(fx_entries.items()):
            if fx_key.startswith("fx_conversion:"):
                breadcrumbs.append(
                    BreadcrumbStep(
                        entity_type="FX_CONVERSION",
                        entity_id=fx_value,
                        label=f"FX Conversion to book currency ({fx_value}, {fx_entries['fx_profile']})",
                    )
                )
    manifest = lineage.record_manifest(
        run_type="PORTFOLIO_ROLLUP",
        input_hashes=input_hashes,
        parameters={
            "portfolio_id": portfolio_id,
            "view": view.value,
            "total_capital": stated_capital,
            "total_capital_currency": REPORTING_CURRENCY,
            "include_hedges": include_hedges,
        },
        output_payload={
            "quantiles": quantiles,
            "portfolio_tvar_250": round(float(port_tvar_250), 4),
            "include_hedges": include_hedges,
        },
        breadcrumb=breadcrumbs,
    )

    response = PortfolioRollupResponse(
        portfolio_id=portfolio_id,
        portfolio_name=portfolio_name,
        view=view,
        currency=portfolio_currency,
        num_trials=yelt.num_trials,
        compute_ms=compute_ms,
        include_hedges=include_hedges,
        deployed_capital_basis="Hedges included" if include_hedges else "Long only",
        loss_data_incomplete=any(row.no_loss_data for row in alloc_rows),
        hedge_count=hedge_count,
        total_capital=round(total_capital, 4),
        deployed_collateral=round(deployed_collateral, 4),
        capital_utilization_pct=round(capital_utilization_pct, 2),
        capital_headroom_m=round(capital_headroom_m, 4),
        capital_exceeded=capital_exceeded,
        gross_premium=round(gross_premium, 4),
        hedge_premium=round(hedge_premium, 4),
        net_premium=round(net_premium, 4),
        expected_rip=round(exp_rip, 4),
        expected_loss=round(exp_loss, 4),
        expected_hedge_recovery=round(expected_hedge_recovery, 4),
        expected_profit=round(exp_profit, 4),
        brokerage=round(brokerage_cash, 4),
        profit_build_up=_portfolio_profit_build_up(
            capital=total_capital,
            net_premium=net_premium,
            brokerage=brokerage_cash,
            expected_rip=exp_rip,
            expected_loss=exp_loss,
            expected_profit=exp_profit,
            collateral_yield_pct=collateral_yield_pct,
            management_fee_pct=management_fee_pct,
            performance_fee_pct=performance_fee_pct,
            performance_hurdle_pct=performance_hurdle_pct,
        ),
        mean_roc_pct=quantiles["mean"],
        no_event_roc_pct=quantiles["noEvents"],
        break_even_prob_pct=round(break_even_prob, 2),
        return_on_tvar_pct=round(rotvar, 2),
        portfolio_var_250=round(float(port_var_250), 4),
        portfolio_tvar_250=round(float(port_tvar_250), 4),
        cotvar_sum_check_diff=cotvar_sum_diff,
        cdf_curve=cdf_curve,
        quantiles=quantiles,
        guidelines=guidelines,
        ep_curve=ep_curve,
        ep_by_region=ep_by_region,
        ep_by_peril=ep_by_peril,
        ep_by_region_peril=ep_by_region_peril,
        layer_allocations=alloc_rows,
        manifest=manifest,
        warnings=warnings,
    )
    remember_result(cache_key, response, built_revision=built_revision)
    return response


def evaluate_portfolio_hedge_comparison(
    *,
    portfolio_id: str,
    portfolio_name: str,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    view: ViewOfRisk,
    total_capital: float,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    industry_yelt: YeltTable | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    collateral_yield_pct: float = 0.0,
    management_fee_pct: float = 0.0,
    performance_fee_pct: float = 0.0,
    performance_hurdle_pct: float = 0.0,
) -> PortfolioHedgeComparisonResponse:
    """Compare portfolio metrics with hedges (net) vs without hedges (long-only) and evaluate accretion."""
    from app.services.calc_cache import suppress_routine_records
    from app.services.currency import book_currency, money_prefix, shown_currency

    rate_kwargs = dict(
        collateral_yield_pct=collateral_yield_pct,
        management_fee_pct=management_fee_pct,
        performance_fee_pct=performance_fee_pct,
        performance_hurdle_pct=performance_hurdle_pct,
        # One currency for both sides. A dollar hedge on a sterling book makes the net book a
        # dollar book, and the gross book must then be in dollars too.
        target_currency=book_currency((p.currency for p in programmes), fallback=shown_currency(yelt.currency)),
    )
    with suppress_routine_records():
        without_hedges = evaluate_portfolio_rollup(
            portfolio_id=f"{portfolio_id}-gross",
            portfolio_name=f"{portfolio_name} (Without Hedges)",
            programmes=programmes,
            yelt=yelt,
            view=view,
            total_capital=total_capital,
            lineage=lineage,
            all_programmes=all_programmes,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            include_hedges=False,
            yelt_by_sim_id=yelt_by_sim_id,
            **rate_kwargs,
        )
        with_hedges = evaluate_portfolio_rollup(
            portfolio_id=portfolio_id,
            portfolio_name=portfolio_name,
            programmes=programmes,
            yelt=yelt,
            view=view,
            total_capital=total_capital,
            lineage=lineage,
            all_programmes=all_programmes,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            include_hedges=True,
            yelt_by_sim_id=yelt_by_sim_id,
            **rate_kwargs,
        )

    money = money_prefix(with_hedges.currency)
    has_hedges = with_hedges.hedge_count > 0
    net_hedge_cost = with_hedges.hedge_premium - with_hedges.expected_hedge_recovery
    delta_profit = with_hedges.expected_profit - without_hedges.expected_profit
    delta_mean_roc = with_hedges.mean_roc_pct - without_hedges.mean_roc_pct
    delta_no_event = with_hedges.no_event_roc_pct - without_hedges.no_event_roc_pct
    delta_be = with_hedges.break_even_prob_pct - without_hedges.break_even_prob_pct
    delta_var = with_hedges.portfolio_var_250 - without_hedges.portfolio_var_250
    delta_tvar = with_hedges.portfolio_tvar_250 - without_hedges.portfolio_tvar_250
    tvar_saved = without_hedges.portfolio_tvar_250 - with_hedges.portfolio_tvar_250
    gross_rotvar = without_hedges.return_on_tvar_pct
    net_rotvar = with_hedges.return_on_tvar_pct
    delta_rotvar = net_rotvar - gross_rotvar
    cost_per_tvar = (net_hedge_cost / tvar_saved) if tvar_saved > 1e-6 else None
    breaches_without = sum(1 for g in without_hedges.guidelines if not g.passed)
    breaches_with = sum(1 for g in with_hedges.guidelines if not g.passed)

    if not has_hedges:
        is_accretive = False
        verdict = "No Active Hedges"
        reason = "No bound hedge programmes in the portfolio yet. Bind an ILW or UNL retro hedge in Contracts to evaluate accretion."
    elif delta_rotvar > 0 or (breaches_with < breaches_without and tvar_saved > 0):
        is_accretive = True
        verdict = "Accretive"
        if delta_rotvar > 0:
            reason = (
                f"Hedges lift Return on 1-in-250 TVaR by {delta_rotvar:+.2f} pts "
                f"({gross_rotvar:.2f}% → {net_rotvar:.2f}%) and save {money}{tvar_saved:.2f}m of tail TVaR."
            )
        else:
            reason = (
                f"Hedges resolve {breaches_without - breaches_with} risk-appetite breach(es) "
                f"and save {money}{tvar_saved:.2f}m of 1-in-250 TVaR."
            )
    else:
        is_accretive = False
        verdict = "Dilutive"
        reason = (
            f"Hedges reduce Return on 1-in-250 TVaR by {delta_rotvar:.2f} pts "
            f"({gross_rotvar:.2f}% → {net_rotvar:.2f}%); net hedge cost exceeds tail capital relief hurdle."
        )

    accretion = HedgeAccretionSummary(
        has_hedges=has_hedges,
        hedge_layer_count=with_hedges.hedge_count,
        hedge_premium_m=round(with_hedges.hedge_premium, 4),
        expected_hedge_recovery_m=round(with_hedges.expected_hedge_recovery, 4),
        net_hedge_cost_m=round(net_hedge_cost, 4),
        delta_expected_profit_m=round(delta_profit, 4),
        delta_mean_roc_pct=round(delta_mean_roc, 2),
        delta_no_event_roc_pct=round(delta_no_event, 2),
        delta_break_even_prob_pct=round(delta_be, 2),
        delta_var_250_m=round(delta_var, 4),
        delta_tvar_250_m=round(delta_tvar, 4),
        tvar_250_reduction_m=round(tvar_saved, 4),
        gross_return_on_tvar_pct=round(gross_rotvar, 2),
        net_return_on_tvar_pct=round(net_rotvar, 2),
        delta_return_on_tvar_pct=round(delta_rotvar, 2),
        cost_per_dollar_tvar_saved=round(cost_per_tvar, 4) if cost_per_tvar is not None else None,
        guidelines_breached_without=breaches_without,
        guidelines_breached_with=breaches_with,
        is_accretive=is_accretive,
        accretion_verdict=verdict,
        accretion_reason=reason,
    )
    comparison_manifest = lineage.record_manifest(
        run_type="PORTFOLIO_HEDGE_COMPARISON",
        input_hashes={
            "with_hedges": with_hedges.manifest.output_hash,
            "without_hedges": without_hedges.manifest.output_hash,
        },
        parameters={"portfolio_id": portfolio_id, "view": view.value, "total_capital": total_capital},
        output_payload=accretion.model_dump(by_alias=True),
        breadcrumb=[
            BreadcrumbStep(
                entity_type="PORTFOLIO_ROLLUP",
                entity_id=without_hedges.manifest.manifest_id,
                label=f"Without Hedges ({without_hedges.view.value})",
                content_hash=without_hedges.manifest.output_hash,
            ),
            BreadcrumbStep(
                entity_type="PORTFOLIO_ROLLUP",
                entity_id=with_hedges.manifest.manifest_id,
                label=f"With Hedges ({with_hedges.view.value})",
                content_hash=with_hedges.manifest.output_hash,
            ),
        ],
    )
    return PortfolioHedgeComparisonResponse(
        with_hedges=with_hedges,
        without_hedges=without_hedges,
        accretion=accretion,
        manifest=comparison_manifest,
    )


def _ep_point_by_rp(points: list[PortfolioEpPoint], rp: float) -> PortfolioEpPoint | None:
    for pt in points:
        if abs(pt.return_period - rp) < 1e-6:
            return pt
    return None


def _build_split_deltas(
    slices_a: list[PortfolioEpSlice],
    slices_b: list[PortfolioEpSlice],
    dimension: str,
) -> list[EpSplitDeltaRow]:
    map_a = {s.key: s for s in slices_a}
    map_b = {s.key: s for s in slices_b}
    all_keys = sorted(
        set(map_a) | set(map_b),
        key=lambda k: (
            -max(
                abs((_ep_point_by_rp(map_a[k].ep_points, 250.0).aep_tvar if k in map_a and _ep_point_by_rp(map_a[k].ep_points, 250.0) else 0.0)),
                abs((_ep_point_by_rp(map_b[k].ep_points, 250.0).aep_tvar if k in map_b and _ep_point_by_rp(map_b[k].ep_points, 250.0) else 0.0)),
            ),
            k,
        ),
    )
    rows: list[EpSplitDeltaRow] = []
    for key in all_keys:
        sa = map_a.get(key)
        sb = map_b.get(key)
        label = (sa or sb).label if (sa or sb) else key
        aal_a = sa.aal if sa else 0.0
        aal_b = sb.aal if sb else 0.0
        pt100_a = _ep_point_by_rp(sa.ep_points, 100.0) if sa else None
        pt100_b = _ep_point_by_rp(sb.ep_points, 100.0) if sb else None
        pt250_a = _ep_point_by_rp(sa.ep_points, 250.0) if sa else None
        pt250_b = _ep_point_by_rp(sb.ep_points, 250.0) if sb else None

        oep100_a = pt100_a.oep if pt100_a else 0.0
        oep100_b = pt100_b.oep if pt100_b else 0.0
        oep250_a = pt250_a.oep if pt250_a else 0.0
        oep250_b = pt250_b.oep if pt250_b else 0.0
        aep100_a = pt100_a.aep if pt100_a else 0.0
        aep100_b = pt100_b.aep if pt100_b else 0.0
        aep250_a = pt250_a.aep if pt250_a else 0.0
        aep250_b = pt250_b.aep if pt250_b else 0.0
        tvar250_a = pt250_a.aep_tvar if pt250_a else 0.0
        tvar250_b = pt250_b.aep_tvar if pt250_b else 0.0

        rows.append(
            EpSplitDeltaRow(
                key=key,
                label=label,
                dimension=dimension,
                aal_a=round(aal_a, 4),
                aal_b=round(aal_b, 4),
                delta_aal=round(aal_a - aal_b, 4),
                oep_100_a=round(oep100_a, 4),
                oep_100_b=round(oep100_b, 4),
                delta_oep_100=round(oep100_a - oep100_b, 4),
                oep_250_a=round(oep250_a, 4),
                oep_250_b=round(oep250_b, 4),
                delta_oep_250=round(oep250_a - oep250_b, 4),
                aep_100_a=round(aep100_a, 4),
                aep_100_b=round(aep100_b, 4),
                delta_aep_100=round(aep100_a - aep100_b, 4),
                aep_250_a=round(aep250_a, 4),
                aep_250_b=round(aep250_b, 4),
                delta_aep_250=round(aep250_a - aep250_b, 4),
                tvar_250_a=round(tvar250_a, 4),
                tvar_250_b=round(tvar250_b, 4),
                delta_tvar_250=round(tvar250_a - tvar250_b, 4),
            )
        )
    return rows


def evaluate_portfolio_comparison(
    *,
    label_a: str,
    programmes_a: list[ProgrammeDeal],
    view_a: ViewOfRisk,
    total_capital_a: float,
    include_hedges_a: bool,
    label_b: str,
    programmes_b: list[ProgrammeDeal],
    view_b: ViewOfRisk,
    total_capital_b: float,
    include_hedges_b: bool,
    yelt: YeltTable,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    industry_yelt: YeltTable | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    collateral_yield_pct: float = 0.0,
    management_fee_pct: float = 0.0,
    performance_fee_pct: float = 0.0,
    performance_hurdle_pct: float = 0.0,
    target_currency: str | None = None,
) -> PortfolioCompareResponse:
    """Compare any two portfolio slices (e.g., YoY 2027 vs 2026, Plan vs Current, Net vs Gross) sequentially.

    `target_currency` states both sides in one currency, for a caller that knows both books.
    """
    from app.services.calc_cache import suppress_routine_records

    with suppress_routine_records():
        rollup_a = evaluate_portfolio_rollup(
            portfolio_id="compare-a",
            portfolio_name=label_a,
            programmes=programmes_a,
            yelt=yelt,
            view=view_a,
            total_capital=total_capital_a,
            lineage=lineage,
            all_programmes=all_programmes,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            include_hedges=include_hedges_a,
            yelt_by_sim_id=yelt_by_sim_id,
            target_currency=target_currency,
            collateral_yield_pct=collateral_yield_pct,
            management_fee_pct=management_fee_pct,
            performance_fee_pct=performance_fee_pct,
            performance_hurdle_pct=performance_hurdle_pct,
        )
        rollup_b = evaluate_portfolio_rollup(
            portfolio_id="compare-b",
            portfolio_name=label_b,
            programmes=programmes_b,
            yelt=yelt,
            view=view_b,
            total_capital=total_capital_b,
            lineage=lineage,
            all_programmes=all_programmes,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            include_hedges=include_hedges_b,
            yelt_by_sim_id=yelt_by_sim_id,
            target_currency=target_currency,
            collateral_yield_pct=collateral_yield_pct,
            management_fee_pct=management_fee_pct,
            performance_fee_pct=performance_fee_pct,
            performance_hurdle_pct=performance_hurdle_pct,
        )

    if rollup_a.currency != rollup_b.currency:
        raise ValueError(
            f"These two portfolios are in different currencies ({rollup_a.currency} and "
            f"{rollup_b.currency}), so they cannot be compared. Pick deals in one currency on both sides."
        )

    ep_deltas: list[EpDeltaPoint] = []
    for rp in PORTFOLIO_EP_RETURN_PERIODS:
        pa = _ep_point_by_rp(rollup_a.ep_curve, rp)
        pb = _ep_point_by_rp(rollup_b.ep_curve, rp)
        oep_a = pa.oep if pa else 0.0
        oep_b = pb.oep if pb else 0.0
        oep_tvar_a = pa.oep_tvar if pa else 0.0
        oep_tvar_b = pb.oep_tvar if pb else 0.0
        aep_a = pa.aep if pa else 0.0
        aep_b = pb.aep if pb else 0.0
        aep_tvar_a = pa.aep_tvar if pa else 0.0
        aep_tvar_b = pb.aep_tvar if pb else 0.0
        ep_deltas.append(
            EpDeltaPoint(
                return_period=rp,
                probability=round(1.0 / rp, 6),
                oep_a=round(oep_a, 4),
                oep_b=round(oep_b, 4),
                delta_oep=round(oep_a - oep_b, 4),
                oep_tvar_a=round(oep_tvar_a, 4),
                oep_tvar_b=round(oep_tvar_b, 4),
                delta_oep_tvar=round(oep_tvar_a - oep_tvar_b, 4),
                aep_a=round(aep_a, 4),
                aep_b=round(aep_b, 4),
                delta_aep=round(aep_a - aep_b, 4),
                aep_tvar_a=round(aep_tvar_a, 4),
                aep_tvar_b=round(aep_tvar_b, 4),
                delta_aep_tvar=round(aep_tvar_a - aep_tvar_b, 4),
            )
        )

    pt100_d = next((d for d in ep_deltas if abs(d.return_period - 100.0) < 1e-6), None)
    pt250_d = next((d for d in ep_deltas if abs(d.return_period - 250.0) < 1e-6), None)

    delta = PortfolioDeltaSummary(
        programme_count_a=len(programmes_a),
        programme_count_b=len(programmes_b),
        layer_count_a=len(rollup_a.layer_allocations),
        layer_count_b=len(rollup_b.layer_allocations),
        delta_net_premium_m=round(rollup_a.net_premium - rollup_b.net_premium, 4),
        delta_gross_premium_m=round(rollup_a.gross_premium - rollup_b.gross_premium, 4),
        delta_expected_loss_m=round(rollup_a.expected_loss - rollup_b.expected_loss, 4),
        delta_expected_profit_m=round(rollup_a.expected_profit - rollup_b.expected_profit, 4),
        delta_mean_roc_pct=round(rollup_a.mean_roc_pct - rollup_b.mean_roc_pct, 2),
        delta_no_event_roc_pct=round(rollup_a.no_event_roc_pct - rollup_b.no_event_roc_pct, 2),
        delta_break_even_prob_pct=round(rollup_a.break_even_prob_pct - rollup_b.break_even_prob_pct, 2),
        delta_return_on_tvar_pct=round(rollup_a.return_on_tvar_pct - rollup_b.return_on_tvar_pct, 2),
        delta_var_250_m=round(rollup_a.portfolio_var_250 - rollup_b.portfolio_var_250, 4),
        delta_tvar_250_m=round(rollup_a.portfolio_tvar_250 - rollup_b.portfolio_tvar_250, 4),
        delta_oep_100_m=pt100_d.delta_oep if pt100_d else 0.0,
        delta_oep_250_m=pt250_d.delta_oep if pt250_d else 0.0,
        delta_aep_100_m=pt100_d.delta_aep if pt100_d else 0.0,
        delta_aep_250_m=pt250_d.delta_aep if pt250_d else 0.0,
    )

    region_deltas = _build_split_deltas(rollup_a.ep_by_region, rollup_b.ep_by_region, "REGION")
    peril_deltas = _build_split_deltas(rollup_a.ep_by_peril, rollup_b.ep_by_peril, "PERIL")
    rp_deltas = _build_split_deltas(rollup_a.ep_by_region_peril, rollup_b.ep_by_region_peril, "REGION_PERIL")

    manifest = lineage.record_manifest(
        run_type="PORTFOLIO_COMPARE",
        input_hashes={
            "portfolio_a": rollup_a.manifest.output_hash,
            "portfolio_b": rollup_b.manifest.output_hash,
        },
        parameters={
            "label_a": label_a,
            "label_b": label_b,
            "view_a": view_a.value,
            "view_b": view_b.value,
            "total_capital_a": total_capital_a,
            "total_capital_b": total_capital_b,
            "include_hedges_a": include_hedges_a,
            "include_hedges_b": include_hedges_b,
            "currency": rollup_a.currency,
        },
        output_payload=delta.model_dump(by_alias=True),
        breadcrumb=[
            BreadcrumbStep(
                entity_type="PORTFOLIO_ROLLUP",
                entity_id=rollup_a.manifest.manifest_id,
                label=label_a,
                content_hash=rollup_a.manifest.output_hash,
            ),
            BreadcrumbStep(
                entity_type="PORTFOLIO_ROLLUP",
                entity_id=rollup_b.manifest.manifest_id,
                label=label_b,
                content_hash=rollup_b.manifest.output_hash,
            ),
        ],
    )

    return PortfolioCompareResponse(
        currency=rollup_a.currency,
        portfolio_a=rollup_a,
        portfolio_b=rollup_b,
        programme_count_a=len(programmes_a),
        programme_count_b=len(programmes_b),
        delta=delta,
        ep_deltas=ep_deltas,
        region_deltas=region_deltas,
        peril_deltas=peril_deltas,
        region_peril_deltas=rp_deltas,
        manifest=manifest,
    )


def _require_catalog_alignment(combined: np.ndarray, column: np.ndarray, kind: str) -> None:
    """Region and date filters read the catalogue columns, so the loss list must be the same length."""
    if len(combined) != len(column):
        raise ValueError(
            f"The {kind} filter cannot be applied because the loss list ({len(combined):,} rows) "
            f"does not line up with the catalogue ({len(column):,} rows)."
        )


def _unlimited_limit_snapshot() -> LayerStateSnapshot:
    """Match the occurrence trace: -1 means the annual limit does not run out."""
    return LayerStateSnapshot(
        remaining_agg_limit=-1.0,
        agg_deductible_eroded=0.0,
        reinstatements_used=0.0,
        reinstatements_remaining=None,
        exhausted=False,
    )


def _finite_limit_snapshot(
    remaining: float,
    *,
    exhausted: bool,
    reinstatements_used: float = 0.0,
    reinstatements_remaining: float | None = None,
) -> LayerStateSnapshot:
    return LayerStateSnapshot(
        remaining_agg_limit=max(remaining, 0.0),
        agg_deductible_eroded=0.0,
        reinstatements_used=reinstatements_used,
        reinstatements_remaining=reinstatements_remaining,
        exhausted=exhausted,
    )


def _quota_share_limit_states(node: Any, subject: np.ndarray) -> list[tuple[LayerStateSnapshot, LayerStateSnapshot]]:
    """Erode the 100% aggregate cap, the same unit the quota-share kernel uses."""
    cession = _priced_cession(node)
    event_cap = _opt_nullable_float(node, "eventCap")
    agg_cap = _opt_nullable_float(node, "aggCap")
    states: list[tuple[LayerStateSnapshot, LayerStateSnapshot]] = []
    used = 0.0
    for gross in subject:
        if agg_cap is None:
            states.append((_unlimited_limit_snapshot(), _unlimited_limit_snapshot()))
            continue
        before = max(agg_cap - used, 0.0)
        raw = 0.0
        if float(gross) > 0.0:
            raw = float(gross) * cession
            if event_cap is not None:
                raw = min(raw, max(event_cap, 0.0))
        used += min(max(raw, 0.0), before)
        after = max(agg_cap - used, 0.0)
        states.append((
            _finite_limit_snapshot(before, exhausted=before <= 1e-9),
            _finite_limit_snapshot(after, exhausted=after <= 1e-9),
        ))
    return states


def _surplus_sum_insured(params: dict[str, Any]) -> float:
    """Subject sum insured for proportional surplus. Zero means full treaty capacity."""
    explicit = _opt_float(params.get("subjectSumInsured"), 0.0)
    if explicit > 0.0:
        return explicit
    return max(_opt_float(params.get("insuredValue"), 0.0), 0.0)


def _erode_occurrence_limit(raw: np.ndarray, cap: float) -> np.ndarray:
    """Pay each event in order, up to whatever limit is still left."""
    raw = np.asarray(raw, dtype=np.float64)
    if raw.size == 0 or cap <= 0.0:
        return np.zeros(raw.shape, dtype=np.float64)
    capped = np.minimum(np.cumsum(np.maximum(raw, 0.0)), cap)
    prev = np.empty_like(capped)
    prev[0] = 0.0
    if capped.size > 1:
        prev[1:] = capped[:-1]
    return capped - prev


def _pro_rata_occurrence_payments(
    subject: np.ndarray,
    trial_ids: np.ndarray,
    day_of_year: np.ndarray | None,
    event_ids: np.ndarray | None,
    trigger: float,
    exhaustion: float,
    cap: float,
    num_trials: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Occurrence pro-rata ILW, eroded in chronological order inside each trial.

    Annual recovery is `min(cap, sum of per-event recoveries)`. Each triggering
    event keeps the slice of limit that was still available when it happened.
    """
    subject = np.asarray(subject, dtype=np.float64)
    n = int(subject.shape[0])
    ev = np.zeros(n, dtype=np.float64)
    ann = np.zeros(num_trials, dtype=np.float64)
    mx = np.zeros(num_trials, dtype=np.float64)
    if n == 0 or cap <= 0.0 or exhaustion <= trigger:
        return ev, ann, mx
    raw = np.clip((subject - trigger) / (exhaustion - trigger), 0.0, 1.0) * cap
    trials = np.asarray(trial_ids)
    days = np.zeros(n, dtype=np.int64) if day_of_year is None else np.asarray(day_of_year, dtype=np.int64)
    eids = np.arange(n, dtype=np.int64) if event_ids is None else np.asarray(event_ids, dtype=np.int64)
    order = np.lexsort((np.arange(n, dtype=np.int64), eids, days, trials))
    raw_ord = raw[order]
    trial_ord = trials[order]
    change = np.empty(n, dtype=bool)
    change[0] = True
    if n > 1:
        change[1:] = trial_ord[1:] != trial_ord[:-1]
    cs = np.cumsum(raw_ord)
    prev = np.zeros(n, dtype=np.float64)
    if n > 1:
        prev[1:] = cs[:-1]
    seg = cs - np.maximum.accumulate(np.where(change, prev, 0.0))
    capped = np.minimum(seg, cap)
    prev_cap = np.zeros(n, dtype=np.float64)
    if n > 1:
        prev_cap[1:] = capped[:-1]
    prev_cap[change] = 0.0
    ev[order] = capped - prev_cap
    trial_idx = np.asarray(trials, dtype=np.int64) - 1
    valid = (trial_idx >= 0) & (trial_idx < num_trials)
    if np.any(valid):
        np.add.at(ann, trial_idx[valid], ev[valid])
        np.maximum.at(mx, trial_idx[valid], ev[valid])
    return ev, ann, mx


def _ilw_limit_usage(node: Any, subject: np.ndarray) -> np.ndarray:
    """100% of `limit` consumed per event. Recoveries in the statement are this times placed share."""
    trig = _opt_float(node.params.get("trigger"), 40.0)
    lim = max(_opt_float(node.params.get("limit"), 25.0), 0.0)
    raw_exh = _opt_nullable_float(node, "exhaustion")
    exh = raw_exh if (raw_exh is not None and raw_exh > trig) else trig
    trig_type = str(node.params.get("triggerType") or "BINARY").upper()
    used = np.zeros(len(subject), dtype=np.float64)
    if lim <= 0.0 or len(subject) == 0:
        return used
    if trig_type == "PRO_RATA" and exh > trig:
        raw = np.clip((subject - trig) / (exh - trig), 0.0, 1.0) * lim
        used = _erode_occurrence_limit(raw, lim)
    elif trig_type == "AGGREGATE":
        total = float(np.sum(subject))
        if total > 1e-12:
            if exh > trig:
                frac = float(np.clip((total - trig) / (exh - trig), 0.0, 1.0))
            else:
                frac = 1.0 if total >= trig else 0.0
            if frac > 0.0:
                used = frac * lim * (np.maximum(subject, 0.0) / total)
    elif trig_type == "SECOND_EVENT":
        exceed = subject >= trig
        count = int(np.count_nonzero(exceed))
        if count >= 2:
            used[exceed] = lim / count
    else:
        hit = np.flatnonzero(subject >= trig)
        if len(hit):
            used[int(hit[0])] = lim
    return used


def _ilw_limit_states(node: Any, subject: np.ndarray) -> list[tuple[LayerStateSnapshot, LayerStateSnapshot]]:
    cap = max(_opt_float(node.params.get("limit"), 25.0), 0.0)
    states: list[tuple[LayerStateSnapshot, LayerStateSnapshot]] = []
    consumed = 0.0
    for take in _ilw_limit_usage(node, subject):
        before = max(cap - consumed, 0.0)
        consumed += min(max(float(take), 0.0), before)
        after = max(cap - consumed, 0.0)
        states.append((
            _finite_limit_snapshot(before, exhausted=before <= 1e-9),
            _finite_limit_snapshot(after, exhausted=after <= 1e-9),
        ))
    return states


def _cascade_layer_terms(raw: dict[str, Any]) -> dict[str, float | None]:
    if "reinstatements" not in raw:
        reinst: float | None = 0.0
    elif _is_blank_param(raw.get("reinstatements")):
        reinst = None
    else:
        reinst = float(raw["reinstatements"])
    occ_limit = max(float(raw["occLimit"]), 0.0)
    annual = float("inf") if reinst is None else (1.0 + max(reinst, 0.0)) * occ_limit
    return {
        "occ_limit": occ_limit,
        "annual": annual,
        "reinst": reinst,
        "cum": 0.0,
    }


def _reinstatement_progress(cum: float, occ_limit: float, reinst: float | None) -> tuple[float, float | None]:
    if occ_limit <= 0.0:
        return 0.0, None if reinst is None else max(reinst, 0.0)
    if reinst is None:
        return max(cum, 0.0) / occ_limit, None
    reinstatable = max(reinst, 0.0) * occ_limit
    used = min(max(cum, 0.0), reinstatable) / occ_limit
    return used, max(reinst - used, 0.0)


def _tower_limit_snapshot(layers: list[dict[str, float | None]]) -> LayerStateSnapshot:
    if not layers:
        return _finite_limit_snapshot(0.0, exhausted=False)
    used_sum = 0.0
    left_sum = 0.0
    unlimited_reinst = False
    remaining_sum = 0.0
    all_finite_caps_spent = True
    unlimited_cap = False
    for layer in layers:
        annual = float(layer["annual"])
        cum = float(layer["cum"])
        used, left = _reinstatement_progress(cum, float(layer["occ_limit"]), layer["reinst"])
        used_sum += used
        if left is None:
            unlimited_reinst = True
        else:
            left_sum += left
        if np.isfinite(annual):
            rem = max(annual - cum, 0.0)
            remaining_sum += rem
            if rem > 1e-9:
                all_finite_caps_spent = False
        else:
            unlimited_cap = True
            all_finite_caps_spent = False
    if unlimited_cap:
        return LayerStateSnapshot(
            remaining_agg_limit=-1.0,
            agg_deductible_eroded=0.0,
            reinstatements_used=used_sum,
            reinstatements_remaining=None,
            exhausted=False,
        )
    return _finite_limit_snapshot(
        remaining_sum,
        exhausted=all_finite_caps_spent,
        reinstatements_used=used_sum,
        reinstatements_remaining=None if unlimited_reinst else left_sum,
    )


def _cascading_limit_states(node: Any, subject: np.ndarray) -> list[tuple[LayerStateSnapshot, LayerStateSnapshot]]:
    """Walk the tower the way the kernel does. Each layer keeps its attachment and franchise."""
    raw_layers = node.params.get("layers") or []
    layers = [_cascade_layer_terms(layer) for layer in raw_layers]
    annuals = [float(layer["annual"]) for layer in layers]
    occ_limits = [float(layer["occ_limit"]) for layer in layers]
    attachments = [max(_opt_float(layer.get("occAttachment"), 0.0), 0.0) for layer in raw_layers]
    franchises = [max(_opt_float(layer.get("occFranchise"), 0.0), 0.0) for layer in raw_layers]
    states: list[tuple[LayerStateSnapshot, LayerStateSnapshot]] = []
    for gross in subject:
        before = _tower_limit_snapshot(layers)
        loss = float(gross)
        eroded_below = 0.0
        cursor = 0.0
        for index, layer in enumerate(layers):
            annual = annuals[index]
            cum = float(layer["cum"])
            if np.isfinite(annual):
                rem_before = max(annual - cum, 0.0)
                eroded_here = max(annual - rem_before, 0.0)
            else:
                rem_before = float("inf")
                eroded_here = 0.0
            if index == 0:
                a_eff = attachments[index]
            else:
                a_eff = max(cursor, max(attachments[index] - eroded_below, 0.0))
            franchise_blocks = franchises[index] > 0.0 and loss < franchises[index]
            if not franchise_blocks:
                avail = min(max(occ_limits[index], 0.0), rem_before)
                in_layer = min(max(loss - a_eff, 0.0), avail) if avail > 1e-12 else 0.0
                if in_layer > 0.0:
                    layer["cum"] = cum + in_layer
                cursor = a_eff + in_layer
            eroded_below += eroded_here
        states.append((before, _tower_limit_snapshot(layers)))
    return states


def _burn_limit_states(node: Any, subject: np.ndarray) -> list[tuple[LayerStateSnapshot, LayerStateSnapshot]]:
    if node.node_type in (NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE):
        return _quota_share_limit_states(node, subject)
    if node.node_type == NodeType.SURPLUS_SHARE:
        return [(_unlimited_limit_snapshot(), _unlimited_limit_snapshot()) for _ in subject]
    if node.node_type == NodeType.ILW_OPTION:
        return _ilw_limit_states(node, subject)
    if node.node_type == NodeType.CASCADING_TOWER:
        return _cascading_limit_states(node, subject)
    return [(_unlimited_limit_snapshot(), _unlimited_limit_snapshot()) for _ in subject]


def _loss_day_of_year(occurrence_datetime: str) -> int:
    """Catalogue day 1–365. Leap day stays in February and does not move the rest of the year."""
    text = occurrence_datetime.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Loss datetime '{occurrence_datetime}' is not a date.") from exc
    yday = int(parsed.timetuple().tm_yday)
    leap = parsed.year % 4 == 0 and (parsed.year % 100 != 0 or parsed.year % 400 == 0)
    if leap and yday >= 60:
        yday -= 1
    return yday


def _loss_calendar_date(occurrence_datetime: str) -> str:
    """Calendar date of a loss, year included, as written on the row."""
    text = occurrence_datetime.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError as exc:
        raise ValueError(f"Loss datetime '{occurrence_datetime}' is not a date.") from exc


def _deterministic_occurrences(
    chronological: list[DeterministicLossRow],
) -> tuple[list[DeterministicLossRow], np.ndarray]:
    """Put the rows of each occurrence next to each other and number the occurrences.

    Rows are one occurrence when they carry the same event name on the same calendar date
    (one storm entered once per region). A row with a blank event name is matched on its
    loss id instead. Occurrences keep the time order of their first row.
    Returns the reordered rows and, for each of them, its occurrence number starting at 1.
    """
    first_seen: dict[tuple[str, str], int] = {}
    slot: list[int] = []
    for row in chronological:
        name = (row.event_name or "").strip().casefold()
        ident = f"name:{name}" if name else f"id:{row.loss_id}"
        key = (ident, _loss_calendar_date(row.occurrence_datetime))
        if key not in first_seen:
            first_seen[key] = len(first_seen)
        slot.append(first_seen[key])
    # Stable: rows of one occurrence keep their own time order.
    order = sorted(range(len(chronological)), key=lambda i: slot[i])
    rows = [chronological[i] for i in order]
    numbers = np.array([slot[i] + 1 for i in order], dtype=np.uint64)
    return rows, numbers


def programme_own_rp_keys(
    programme: ProgrammeDeal,
    sim_files: dict[str, list[dict[str, Any]]] | None = None,
) -> set[str]:
    """Region-peril keys of the programme's own loss tables (an uploaded state-level table, say).

    These are the keys each table stored for itself (what `rp_keys_for` returns for it) plus the
    region-peril pairs on its loss files. Nothing here depends on the house list.
    """
    from app.services.loss_files import choices_from_files, load_sim_loss_files, programme_source_pairs

    keys: set[str] = set()
    sim_ids = {str(programme.sim_set_id or "").strip()}
    for node in programme.graph.nodes:
        if node.node_type != NodeType.LOSS_SOURCE:
            continue
        sim_ids.add(str(node.params.get("simSetId") or "").strip())
        picked = node.params.get("selectedSimSetIds")
        if isinstance(picked, list):
            sim_ids.update(str(sid).strip() for sid in picked)
    sim_ids.discard("")
    try:
        catalog = sim_files if sim_files is not None else load_sim_loss_files()
        keys.update(programme_source_pairs(programme.graph, catalog, programme.sim_set_id))
        for sid in sim_ids:
            _, _, pairs = choices_from_files(list(catalog.get(sid) or []))
            keys.update(pairs)
    except Exception:  # noqa: BLE001 - no catalogue to read adds no keys; an unknown key is still refused
        pass
    try:
        from app.db.database import get_session
        from app.db.models import SimSetRecord

        with get_session() as db:
            for rec in db.query(SimSetRecord).filter(SimSetRecord.sim_set_id.in_(sorted(sim_ids))).all():
                stored = json.loads(getattr(rec, "rp_keys_json", None) or "[]")
                if isinstance(stored, list):
                    keys.update(str(k) for k in stored if str(k).strip())
    except Exception:  # noqa: BLE001 - a worker without the sim-set rows falls back to the loss-file pairs
        pass
    return keys


class AsIfDeal:
    """What an as-if run reads from the store about one programme, each thing at most once.

    Build one and pass it in when the same programme is run many times (reverse stress).
    """

    def __init__(self, programme: ProgrammeDeal, sim_files: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.programme = programme
        self._sim_files = sim_files

    @cached_property
    def sim_files(self) -> dict[str, list[dict[str, Any]]] | None:
        """Loss files by sim set. None when they cannot be read; the run then asks for them itself."""
        if self._sim_files is not None:
            return self._sim_files
        from app.services.loss_files import load_sim_loss_files

        try:
            return load_sim_loss_files()
        except Exception:  # noqa: BLE001 - no catalogue to read; the run reports what it needs
            return None

    @cached_property
    def own_keys(self) -> set[str]:
        return programme_own_rp_keys(self.programme, self.sim_files)

    @cached_property
    def table_currency(self) -> str:
        """Currency of the programme's loss table: its uplift thresholds are amounts in it.

        A table that does not state its currency is read as the programme's currency, the
        same as in the stochastic run.
        """
        deal_ccy = str(self.programme.currency or "").strip().upper() or "USD"
        sim_ids = [str(self.programme.sim_set_id or "").strip()]
        for node in self.programme.graph.nodes:
            if node.node_type == NodeType.LOSS_SOURCE:
                picked = node.params.get("selectedSimSetIds")
                sim_ids.extend(str(sid).strip() for sid in (picked if isinstance(picked, list) else []))
                sim_ids.append(str(node.params.get("simSetId") or "").strip())
        try:
            from app.db.database import get_session
            from app.db.models import SimSetRecord

            with get_session() as db:
                found = {
                    rec.sim_set_id: str(rec.currency or "").strip().upper()
                    for rec in db.query(SimSetRecord).filter(SimSetRecord.sim_set_id.in_([s for s in sim_ids if s])).all()
                }
        except Exception:  # noqa: BLE001 - a worker without the sim-set rows reads the table as the deal's currency
            found = {}
        ccy = next((found[sid] for sid in sim_ids if sid in found), "")
        return ccy if ccy and ccy != CURRENCY_NOT_STATED else deal_ccy


def _row_fx_rates(
    programme: ProgrammeDeal, rows: list[DeterministicLossRow], to_ccy: str, deal_ccy: str
) -> tuple[np.ndarray, dict[str, float]]:
    """Rate that turns each loss row into `to_ccy`, and the rates used by currency.

    A row states its own currency. A blank one (or XXX, "not stated") is read as the programme's.
    """
    from app.services.currency import fx_rate

    used: dict[str, float] = {}
    out = np.ones(len(rows), dtype=np.float64)
    for i, row in enumerate(rows):
        ccy = str(row.currency or "").strip().upper()
        if not ccy or ccy == CURRENCY_NOT_STATED:
            ccy = deal_ccy
        if ccy not in used:
            try:
                used[ccy] = 1.0 if ccy == to_ccy else fx_rate(ccy, to_ccy)
            except ValueError as exc:
                raise CurrencyError(
                    f"{_deal_name(programme)}: loss '{row.event_name or row.loss_id}' is in {ccy}, which cannot "
                    f"be converted to {to_ccy}: {exc}"
                ) from exc
        out[i] = used[ccy]
    return out, used


def _spread_occurrence_steps(
    occ_steps: list[dict[str, Any]],
    row_subject: np.ndarray,
    occ_subject: np.ndarray,
    row_occ: np.ndarray,
) -> list[dict[str, Any]]:
    """Turn one statement step per occurrence into one step per loss row.

    The layer's terms were applied to the occurrence total. Each row takes its share of the
    occurrence's loss to the layer, ceded loss and reinstatement premium, in proportion to the
    row's subject loss. Every row of an occurrence shows the layer state before and after
    that whole occurrence.
    """
    rows_in_occ = np.bincount(row_occ, minlength=len(occ_steps))
    out: list[dict[str, Any]] = []
    for i in range(len(row_subject)):
        g = int(row_occ[i])
        step = occ_steps[g]
        total = float(occ_subject[g])
        share = float(row_subject[i]) / total if total > 1e-12 else 1.0 / float(rows_in_occ[g])
        out.append({
            "subject_loss": float(row_subject[i]),
            "loss_to_layer": float(step["loss_to_layer"]) * share,
            "ceded_loss": float(step["ceded_loss"]) * share,
            "rip_due": float(step["rip_due"]) * share,
            "state_before": step["state_before"],
            "state_after": step["state_after"],
        })
    return out


def _is_multi_year_treaty(programme: ProgrammeDeal) -> bool:
    """True when the contract's inception-to-expiry span exceeds one treaty year (> 370 days)."""
    inc = getattr(programme, "inception_date", None)
    exp = getattr(programme, "expiry_date", None)
    if not inc or not exp:
        return False
    try:
        d_inc = datetime.fromisoformat(str(inc).strip()[:10]).date()
        d_exp = datetime.fromisoformat(str(exp).strip()[:10]).date()
        return (d_exp - d_inc).days > 370
    except ValueError:
        return False


def evaluate_deterministic_run(
    req: DeterministicRunRequest,
    programme: ProgrammeDeal,
    lineage: LineageRegistry,
    sim_files: dict[str, list[dict[str, Any]]] | None = None,
    *,
    deal_info: AsIfDeal | None = None,
    known_keys: set[str] | None = None,
) -> DeterministicRunResponse:
    """Push any ordered loss list chronologically through a programme's layer structure via Rust.

    Rows with the same event name on the same date are one occurrence: occurrence terms see
    their total, and the statement still shows one line per row.

    Treaty-year reset rule (`C-09` / Rule 4):
    - On a standard 1-year treaty (`expiry - inception <= 370 days`, or dates unset), each
      calendar year in a multi-year historical loss list runs as its own independent treaty
      year (trial) so annual `AGG_XL` attachments/caps, `OCC_XL` / `CASCADING_TOWER`
      reinstatements, `QUOTA_SHARE` `aggCap`, `ILW_OPTION` caps/2nd-event triggers, and
      `EVENT_ORDER_FILTER` reset cleanly each year.
    - On a genuinely multi-year treaty (`expiry - inception > 370 days`), all rows run in
      one multi-year trial (`num_trials = 1`) so terms span across the contract term.

    Money: each row states its own currency. Everything is converted to the programme's
    currency at the plan rate before it is added, and every amount that comes back is in it
    (`currency` on the response). In the adjusted view the uplift runs in the loss table's
    currency, as in the stochastic run. FX nodes do nothing here: there is nothing left to convert.

    `deal_info` saves the store look-ups when one programme is run many times. `known_keys`
    are region-peril keys accepted on top of the house list and the programme's own.
    """
    from app.services.layer_bind import layer_counts_in_bound_totals

    validate_dag_acyclic(programme.graph)
    deal = deal_info if deal_info is not None else AsIfDeal(programme, sim_files)
    chronological = sorted(
        req.losses, key=lambda r: (_loss_calendar_date(r.occurrence_datetime), r.occurrence_datetime)
    )
    ordered_losses, occ_numbers = _deterministic_occurrences(chronological)
    deal_ccy = str(programme.currency or "").strip().upper() or "USD"
    row_rates, rates_used = _row_fx_rates(programme, ordered_losses, deal_ccy, deal_ccy)
    raw_amounts = np.array([r.ground_up_loss for r in ordered_losses], dtype=np.float64) * row_rates
    # A key is known when it is a house key or a key of the programme's own loss table.
    # Case is ignored and the table's own spelling is used.
    row_keys = [str(r.region_peril_key or "").strip() for r in ordered_losses]
    spelling = {key.upper(): key for key in REGION_PERILS}
    has_filter = any(n.node_type == NodeType.REGION_PERIL_FILTER for n in programme.graph.nodes)
    if has_filter or any(key.upper() not in spelling for key in row_keys):
        # Every key a filter of this programme can name is on the one-trial table, also when the
        # list does not touch it: the layer then pays zero instead of stopping the run.
        for key in sorted(deal.own_keys | (known_keys or set())):
            spelling.setdefault(str(key).strip().upper(), str(key).strip())
    unknown_keys = sorted({key for key in row_keys if key.upper() not in spelling})
    if unknown_keys:
        raise ValueError(f"Unknown region-peril code(s): {', '.join(unknown_keys[:8])}.")
    table_keys = list(spelling.values())
    key_index = {key: idx for idx, key in enumerate(table_keys)}

    layer_statements: list[DeterministicLayerStatement] = []
    layers_in_total = 0
    total_ceded_all = 0.0
    total_rip_all = 0.0
    table_ccy = deal_ccy
    n = len(ordered_losses)
    # Determine which layers count in programme-level totals (`H-11.4`): exclude unbound layers
    # on bound deals and unlinked/inuring canvas layers when explicit pricing links are in use.
    has_explicit_links = graph_uses_explicit_pricing_links(programme.graph)
    priced_layer_ids: set[str] = set()
    if has_explicit_links:
        for px in programme.graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(px.params.get("contractId") or "").strip()
            lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            if lid and (not cid or cid == programme.programme_id):
                priced_layer_ids.add(lid)

    events: dict[str, np.ndarray] = {}
    rip_by_node: dict[str, np.ndarray] = {}
    if n:
        calendar_days = np.array([_loss_day_of_year(r.occurrence_datetime) for r in ordered_losses], dtype=np.uint16)
        dates = [_loss_calendar_date(r.occurrence_datetime) for r in ordered_losses]
        years = [int(d[:4]) for d in dates]
        unique_years = sorted(set(years))
        multi_year = _is_multi_year_treaty(programme)
        split_by_year = (not multi_year) and len(unique_years) > 1
        if split_by_year:
            yr_to_trial = {yr: idx + 1 for idx, yr in enumerate(unique_years)}
            row_trials = np.array([yr_to_trial[yr] for yr in years], dtype=np.uint32)
            num_det_trials = len(unique_years)
            mini_days = calendar_days.copy()
        else:
            rank = {date: i + 1 for i, date in enumerate(sorted(set(dates)))}
            row_trials = np.ones(n, dtype=np.uint32)
            num_det_trials = 1
            mini_days = np.array([rank[date] for date in dates], dtype=np.uint16)

        mini = YeltTable(
            sim_set_id=programme.sim_set_id,
            name="deterministic",
            event_catalog_id="deterministic",
            num_trials=num_det_trials,
            currency=deal_ccy,
            trial_ids=row_trials,
            # Rows of one occurrence share an event id, so the kernel adds them up before
            # an occurrence term attaches.
            event_ids=occ_numbers,
            day_of_year=calendar_days,
            rp_ids=np.array([key_index[spelling[key.upper()]] for key in row_keys], dtype=np.int32),
            losses=raw_amounts,
            content_hash="deterministic",
            region_peril_keys=table_keys,
        )
        raw_det_v = getattr(programme, "active_model_view", None)
        det_vendor = (raw_det_v.value if hasattr(raw_det_v, "value") else str(raw_det_v or "")).strip().upper() or None
        if not det_vendor:
            hint = str(getattr(programme, "sim_set_id", "") or "").upper()
            if "AIR" in hint or "TOUCHSTONE" in hint or "CEDE" in hint:
                det_vendor = "AIR"
            elif "KCC" in hint:
                det_vendor = "KCC"
            else:
                det_vendor = "RMS"
        root = raw_amounts
        index_losses = raw_amounts
        adjusted = req.view != ViewOfRisk.UNADJUSTED and bool(programme.uplift_set.rules)
        if adjusted or any(nd.node_type == NodeType.INDUSTRY_INDEX_SOURCE for nd in programme.graph.nodes):
            # Uplift thresholds and loads are amounts in the loss table's currency, and an index
            # trigger is tested there too. So: to table currency, uplift, then to programme currency.
            from app.services.currency import fx_rate

            table_ccy = deal.table_currency
            if table_ccy != deal_ccy:
                table_rates, _ = _row_fx_rates(programme, ordered_losses, table_ccy, deal_ccy)
                index_losses = np.array([r.ground_up_loss for r in ordered_losses], dtype=np.float64) * table_rates
            if adjusted:
                mini.losses = index_losses
                lifted = np.asarray(
                    apply_deal_view(mini, programme.uplift_set, req.view, model_vendor=det_vendor), dtype=np.float64
                )
                back = 1.0 if table_ccy == deal_ccy else fx_rate(table_ccy, deal_ccy)
                # A row the uplift left alone keeps its one direct conversion, free of rounding.
                root = np.where(lifted == index_losses, raw_amounts, lifted * back)
                index_losses = lifted
        mini.losses = root
        mini.day_of_year = mini_days
        mini.as_if = AsIfList(
            calendar_days=calendar_days, index_losses=index_losses, deal_keys=lambda: deal.own_keys
        )
        _, vecs = evaluate_programme_dag(
            programme,
            mini,
            lineage,
            # The house view is already in the losses, so the DAG must not apply it again.
            views=[ViewOfRisk.UNADJUSTED],
            compute_metrics=False,
            need_events=True,
            sim_files=deal.sim_files if has_filter else sim_files,
        )
        events = vecs["events"][ViewOfRisk.UNADJUSTED.value]
        rip_by_node = vecs["rip"][ViewOfRisk.UNADJUSTED.value]

        def subject_for(node_id: str) -> np.ndarray:
            incoming = [e for e in programme.graph.edges if e.target == node_id]
            if not incoming:
                return root
            acc = np.zeros(n, dtype=np.float64)
            for edge in incoming:
                parent = events.get(edge.source)
                if parent is None:
                    continue
                parent_arr = np.asarray(parent, dtype=np.float64)
                if len(parent_arr) != n:
                    raise ValueError("A layer's input does not line up with the loss list.")
                acc += float(edge.sign) * float(edge.weight) * parent_arr
            return np.maximum(acc, 0.0)

        # Occurrence number of each row, from 0, and the number of occurrences.
        row_occ = occ_numbers.astype(np.int64) - 1
        n_occ = int(row_occ.max()) + 1
        trial_groups: list[np.ndarray] = (
            [np.flatnonzero(row_trials == tid) for tid in range(1, num_det_trials + 1)]
            if split_by_year
            else [np.arange(n, dtype=np.int64)]
        )

        for node in programme.graph.nodes:
            if node.node_type not in LAYER_NODE_TYPES:
                continue
            subject = subject_for(node.node_id)
            raw_steps: list[dict[str, Any]] = [None] * n  # type: ignore[list-item]
            if node.node_type == NodeType.OCC_XL:
                p_json = json.dumps({
                    "occ_limit": float(node.params["occLimit"]),
                    "occ_attachment": float(node.params["occAttachment"]),
                    "occ_franchise": _opt_float(node.params.get("occFranchise"), 0.0),
                    "reinstatements": _priced_reinstatements(node),
                    "rip_rate": _opt_float(node.params.get("ripRate"), 0.0),
                    "deposit_premium": _opt_float(node.params.get("depositPremium"), 0.0),
                    "placed_share": _priced_placed_share(node, programme=programme),
                })
                for grp_rows in trial_groups:
                    if grp_rows.size == 0:
                        continue
                    sub_s = subject[grp_rows]
                    _, inv = np.unique(row_occ[grp_rows], return_inverse=True)
                    occ_sub = np.bincount(inv, weights=sub_s, minlength=int(inv.max()) + 1).astype(np.float64)
                    sub_steps = _spread_occurrence_steps(
                        json.loads(rle.trace_occ_xl(occ_sub.tolist(), p_json)), sub_s, occ_sub, inv
                    )
                    for pos_i, row_idx in enumerate(grp_rows.tolist()):
                        raw_steps[row_idx] = sub_steps[pos_i]
            elif node.node_type == NodeType.AGG_XL:
                p_json = json.dumps({
                    "agg_limit": float(node.params["aggLimit"]),
                    "agg_attachment": float(node.params["aggAttachment"]),
                    "per_event_franchise": _opt_float(node.params.get("perEventFranchise"), 0.0),
                    "per_event_cap": _opt_nullable_float(node, "perEventCap"),
                    "placed_share": _priced_placed_share(node, programme=programme),
                })
                for grp_rows in trial_groups:
                    if grp_rows.size == 0:
                        continue
                    sub_s = subject[grp_rows]
                    _, inv = np.unique(row_occ[grp_rows], return_inverse=True)
                    occ_sub = np.bincount(inv, weights=sub_s, minlength=int(inv.max()) + 1).astype(np.float64)
                    sub_steps = _spread_occurrence_steps(
                        json.loads(rle.trace_agg_xl(occ_sub.tolist(), p_json)), sub_s, occ_sub, inv
                    )
                    for pos_i, row_idx in enumerate(grp_rows.tolist()):
                        raw_steps[row_idx] = sub_steps[pos_i]
            else:
                ceded_vec = np.asarray(events.get(node.node_id, np.zeros(n)), dtype=np.float64)
                if len(ceded_vec) != n:
                    raise ValueError(f"Layer '{node.label}' does not line up with the loss list.")
                rip_vec = np.asarray(rip_by_node.get(node.node_id, np.zeros(num_det_trials)), dtype=np.float64)
                placed = _priced_placed_share(node, programme=programme)
                for tid_zero, grp_rows in enumerate(trial_groups):
                    if grp_rows.size == 0:
                        continue
                    sub_s = subject[grp_rows]
                    sub_ceded = ceded_vec[grp_rows]
                    rip_annual = float(rip_vec[tid_zero]) if tid_zero < len(rip_vec) else 0.0
                    ceded_weight = np.maximum(sub_ceded, 0.0)
                    weight_sum = float(ceded_weight.sum())
                    if weight_sum > 1e-12:
                        rip_each = rip_annual * ceded_weight / weight_sum
                    else:
                        rip_each = np.zeros(grp_rows.size, dtype=np.float64)
                        if grp_rows.size and rip_annual:
                            rip_each[-1] = rip_annual
                    _, inv = np.unique(row_occ[grp_rows], return_inverse=True)
                    occ_sub = np.bincount(inv, weights=sub_s, minlength=int(inv.max()) + 1).astype(np.float64)
                    limit_states = _burn_limit_states(node, occ_sub)
                    for pos_i, row_idx in enumerate(grp_rows.tolist()):
                        ceded = float(sub_ceded[pos_i])
                        pre_share = ceded / placed if abs(placed) > 1e-12 else 0.0
                        before_state, after_state = limit_states[int(inv[pos_i])]
                        raw_steps[row_idx] = {
                            "subject_loss": float(sub_s[pos_i]),
                            "loss_to_layer": pre_share,
                            "ceded_loss": ceded,
                            "rip_due": float(rip_each[pos_i]),
                            "state_before": before_state,
                            "state_after": after_state,
                        }

            steps_out: list[DeterministicStepResult] = []
            layer_ceded = 0.0
            layer_rip = 0.0
            for i, st in enumerate(raw_steps):
                row = ordered_losses[i]
                ground_up = float(raw_amounts[i])  # programme currency, like every other amount
                layer_ceded += st["ceded_loss"]
                layer_rip += st["rip_due"]
                before = st["state_before"]
                after = st["state_after"]
                steps_out.append(
                    DeterministicStepResult(
                        loss_id=row.loss_id,
                        event_name=row.event_name,
                        occurrence_datetime=row.occurrence_datetime,
                        region_peril_key=row.region_peril_key,
                        ground_up_loss=round(ground_up, 4),
                        subject_loss=round(st["subject_loss"], 4),
                        loss_to_layer=round(st["loss_to_layer"], 4),
                        ceded_loss=round(st["ceded_loss"], 4),
                        rip_due=round(st["rip_due"], 4),
                        net_retained=round(st["subject_loss"] - st["ceded_loss"], 4),
                        state_before=before if isinstance(before, LayerStateSnapshot) else LayerStateSnapshot(**before),
                        state_after=after if isinstance(after, LayerStateSnapshot) else LayerStateSnapshot(**after),
                    )
                )

            counts_in_total = layer_counts_in_bound_totals(programme.status, node.params or {}) and (
                not has_explicit_links or node.node_id in priced_layer_ids
            )
            if counts_in_total:
                layers_in_total += 1
                total_ceded_all += layer_ceded
                total_rip_all += layer_rip
            layer_statements.append(
                DeterministicLayerStatement(
                    layer_id=node.node_id,
                    layer_name=node.label,
                    layer_type=node.node_type,
                    total_subject_loss=round(float(subject.sum()), 4),
                    total_ceded_loss=round(layer_ceded, 4),
                    total_rip_due=round(layer_rip, 4),
                    steps=steps_out,
                )
            )

    total_gu = float(raw_amounts.sum())
    loss_list_hash = canonical_hash([r.model_dump() for r in chronological])
    breadcrumb = [
        BreadcrumbStep(entity_type="LOSS_LIST", entity_id=f"ll-{loss_list_hash[:8]}", label=f"Deterministic Loss List ({len(ordered_losses)} events)", content_hash=loss_list_hash),
        BreadcrumbStep(entity_type="PROGRAMME", entity_id=programme.programme_id, label=f"{programme.cedent_name} — {programme.programme_name}"),
        BreadcrumbStep(entity_type="DAG_GRAPH", entity_id=programme.graph.graph_id, label=programme.graph.name, version=f"v{programme.graph.version}", content_hash=programme.graph.content_hash),
    ]
    input_hashes = {"loss_list": loss_list_hash, "graph": programme.graph.content_hash, "uplift_set": programme.uplift_set.content_hash}
    # Every conversion that was really done, with its rate and rate table.
    from app.services.currency import FX_PLAN_PROFILE_ID, fx_tag

    conversions = {ccy: fx_tag(ccy, deal_ccy, rate) for ccy, rate in sorted(rates_used.items()) if ccy != deal_ccy}
    if conversions or table_ccy != deal_ccy:
        input_hashes["fx_profile"] = FX_PLAN_PROFILE_ID
    for ccy, tag in conversions.items():
        input_hashes[f"fx_conversion:{ccy}"] = tag
        breadcrumb.append(
            BreadcrumbStep(entity_type="FX_CONVERSION", entity_id=tag, label=f"Loss rows FX Conversion ({tag}, {FX_PLAN_PROFILE_ID})")
        )
    if table_ccy != deal_ccy:
        input_hashes["uplift_currency"] = f"{table_ccy} (the loss table's currency)"
    manifest = lineage.record_manifest(
        run_type="DETERMINISTIC_RUN",
        input_hashes=input_hashes,
        parameters={
            "programme_id": programme.programme_id,
            "view": req.view.value,
            "hours_clause": req.hours_clause,
            "currency": deal_ccy,
        },
        output_payload={"total_ceded": round(total_ceded_all, 4), "total_rip_due": round(total_rip_all, 4)},
        breadcrumb=breadcrumb,
    )

    return DeterministicRunResponse(
        programme_id=programme.programme_id,
        view=req.view,
        currency=programme.currency,
        hours_clause=req.hours_clause,
        total_ground_up=round(total_gu, 4),
        total_ceded=round(total_ceded_all, 4),
        total_rip_due=round(total_rip_all, 4),
        total_net_retained=round(total_gu - total_ceded_all, 4),
        layers_in_total=layers_in_total if n else None,
        layer_statements=layer_statements,
        manifest=manifest,
    )
