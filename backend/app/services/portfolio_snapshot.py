"""Point-in-time UNL portfolio snapshot builder for normal retro hedges (PORTFOLIO_ROLLUP source nodes).

Computes the event-level UNL indemnity loss stream of our own assumed book as of a given
point-in-time date (`asOfDate`), on the shared event catalogue so all downstream filters
(peril, region, event order, date window) and financial terms work identically to cedent deals.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from app.engine.pricing_link import (
    LAYER_NODE_TYPES,
    ROLLUP_TERM_TYPES,
    _layer_share_and_premium,
    book_participation,
    graph_uses_explicit_pricing_links,
)
from app.engine.sim_generator import REGION_PERILS, YeltTable, rp_keys_for
from app.engine.snapshot_table import (
    PortfolioSnapshot,
    RowUnion,
    build_master_peak_event_lookup,
    pair_cross_vendor_peak_events,
    same_rows,
)
from app.models.enums import (
    ContractDirection,
    InstrumentType,
    NodeType,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
    is_hedge_direction,
)
from app.services.layer_bind import layer_counts_in_bound_totals
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.loss_files import files_from_keys
from app.services.our_share import contract_signed_line, layer_our_amount, programme_our_amount


def is_ilw_programme(structure: StructureType | str, instrument: InstrumentType | str) -> bool:
    s = structure.value if isinstance(structure, StructureType) else str(structure)
    i = instrument.value if isinstance(instrument, InstrumentType) else str(instrument)
    return s == StructureType.ILW.value or i == InstrumentType.INDUSTRY_INDEX.value


def is_unl_retro_hedge(
    direction: ContractDirection | str,
    structure: StructureType | str,
    instrument: InstrumentType | str,
) -> bool:
    return is_hedge_direction(direction) and not is_ilw_programme(structure, instrument)


def _in_force_on(inception: str | None, expiry: str | None, as_of_date: str) -> bool:
    if inception and as_of_date < inception:
        return False
    if expiry and as_of_date > expiry:
        return False
    return True


# A full event vector is large. A request that prices several hedges keeps only a few
# distinct scopes; older vectors are dropped so the API stays inside its memory cap.
SNAPSHOT_CACHE_LIMIT = 4

SCOPE_PARAM_KEYS = (
    "bookSource",
    "plannedPortfolioId",
    "includeProgrammeIds",
    "excludeProgrammeIds",
    "includeLayerIds",
    "excludeLayerIds",
)

_IN_FORCE_DATED = {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS, ProgrammeStatus.EXPIRED}
_IN_FORCE_OPEN = {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS}


def _id_tuple(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    seen: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in seen:
            seen.append(text)
    return tuple(sorted(seen))


def layer_scope_key(programme_id: str, node_id: str) -> str:
    return f"{programme_id}|{node_id}"


def deal_kind(structure: Any, instrument: Any, is_inwards_retro: bool) -> str:
    """UNL, INWARDS_RETRO, or ILW. Hedges are not a kind here; they are left out of the candidate set."""
    if is_ilw_programme(structure, instrument):
        return "ILW"
    if is_inwards_retro:
        return "INWARDS_RETRO"
    return "UNL"


def default_retro_eligible(deal: Any) -> bool:
    """Standard inwards UNL is eligible. Inwards retro, ILW, and outwards hedges are not."""
    if is_hedge_direction(getattr(deal, "direction", None)):
        return False
    kind = deal_kind(
        getattr(deal, "structure", ""),
        getattr(deal, "instrument", ""),
        bool(getattr(deal, "is_inwards_retro", False)),
    )
    return kind == "UNL"


def resolved_retro_eligible(deal: Any) -> bool:
    """Stored override when one is set, otherwise the classification default.

    Outwards hedges never enter an inwards rollup, whatever is stored on the row.
    """
    if is_hedge_direction(getattr(deal, "direction", None)):
        return False
    raw = getattr(deal, "retro_eligible", None)
    if raw is None:
        return default_retro_eligible(deal)
    return bool(raw)


def default_included(deal: Any) -> bool:
    """Whether a programme is in UNL retro scope before a hedge's own include or exclude lists."""
    return resolved_retro_eligible(deal)


@dataclass(frozen=True)
class PortfolioScope:
    """Saved exceptions to the live default, plus which book the hedge covers.

    Programme and layer ids are explicit opt-ins and opt-outs. Deals bound later follow the
    default rule unless their id is already in one of these lists.
    """

    as_of_date: str | None = None
    book_source: str = "CURRENT"
    planned_portfolio_id: str | None = None
    include_programme_ids: tuple[str, ...] = ()
    exclude_programme_ids: tuple[str, ...] = ()
    include_layer_ids: tuple[str, ...] = ()
    exclude_layer_ids: tuple[str, ...] = ()
    exclude_programme_id: str | None = None

    def cache_token(self) -> str:
        return canonical_hash({
            "as_of_date": self.as_of_date or "",
            "book_source": self.book_source,
            "planned_portfolio_id": self.planned_portfolio_id or "",
            "include_programme_ids": list(self.include_programme_ids),
            "exclude_programme_ids": list(self.exclude_programme_ids),
            "include_layer_ids": list(self.include_layer_ids),
            "exclude_layer_ids": list(self.exclude_layer_ids),
            "exclude_programme_id": self.exclude_programme_id or "",
        })

    def manifest_key(self) -> str:
        if self.book_source == "PLANNED":
            base = f"plan:{self.planned_portfolio_id or 'missing'}"
        else:
            base = self.as_of_date or "current"
        return f"{base}:{self.cache_token()[:12]}"


PortfolioUnlResolver = Callable[[PortfolioScope, ViewOfRisk], tuple[np.ndarray, str]]


def scope_from_params(
    params: dict[str, Any] | None,
    *,
    as_of_fallback: str | None = None,
    exclude_programme_id: str | None = None,
) -> PortfolioScope:
    """Read a PORTFOLIO_ROLLUP node. Missing override fields mean the live defaults."""
    raw = params or {}
    book = str(raw.get("bookSource") or "CURRENT").strip().upper()
    if book not in ("CURRENT", "PLANNED"):
        book = "CURRENT"
    plan_id = str(raw.get("plannedPortfolioId") or "").strip() or None
    if book != "PLANNED":
        plan_id = None
    as_of = str(raw.get("asOfDate") or as_of_fallback or "").strip() or None
    excluded = str(exclude_programme_id or "").strip() or None
    return PortfolioScope(
        as_of_date=as_of,
        book_source=book,
        planned_portfolio_id=plan_id,
        include_programme_ids=_id_tuple(raw.get("includeProgrammeIds")),
        exclude_programme_ids=_id_tuple(raw.get("excludeProgrammeIds")),
        include_layer_ids=_id_tuple(raw.get("includeLayerIds")),
        exclude_layer_ids=_id_tuple(raw.get("excludeLayerIds")),
        exclude_programme_id=excluded,
    )


def preserve_scope_params(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """Keep target-book and override fields when a source node is rebuilt."""
    merged = dict(new)
    previous = old or {}
    for key in SCOPE_PARAM_KEYS:
        if key in previous:
            merged[key] = previous[key]
    return merged


def _covers_as_of(deal: Any, clean_date: str) -> bool:
    if clean_date:
        if deal.status not in _IN_FORCE_DATED:
            return False
        if deal.status == ProgrammeStatus.EXPIRED and not (
            getattr(deal, "inception_date", None) or getattr(deal, "expiry_date", None)
        ):
            return False
        return _in_force_on(getattr(deal, "inception_date", None), getattr(deal, "expiry_date", None), clean_date)
    return deal.status in _IN_FORCE_OPEN


def select_snapshot_candidates(
    all_contracts: list[Any],
    *,
    as_of_date: str | None = None,
    exclude_programme_id: str | None = None,
) -> list[Any]:
    """Assumed programmes in force, including inwards retro and inwards ILW.

    Outwards hedges (`EXTERNAL_RETRO`, `INTERNAL_CEDED`) and `exclude_programme_id` stay out.
    """
    clean_date = (as_of_date or "").strip()
    return [
        c
        for c in all_contracts
        if c.programme_id != exclude_programme_id
        and not is_hedge_direction(c.direction)
        and _covers_as_of(c, clean_date)
    ]


def select_unl_snapshot_contracts(
    all_contracts: list[Any],
    *,
    as_of_date: str | None = None,
    exclude_programme_id: str | None = None,
) -> list[Any]:
    """Default-on assumed UNL programmes in force as of `as_of_date`.

    - Excludes hedges (no circular self-hedging).
    - Excludes programmes that are not retro-eligible (inwards retro, ILW, or an explicit
      `retro_eligible` false). Those stay off unless a PORTFOLIO_ROLLUP node opts them in.
    - When `as_of_date` is provided (ISO YYYY-MM-DD), selects programmes whose inception/expiry
      window covers that date (BOUND, BOUND_FOR_OPS, and historical EXPIRED deals in force then).
    - If `as_of_date` is omitted/empty, returns currently BOUND assumed UNL programmes.
    """
    return [
        c
        for c in select_snapshot_candidates(
            all_contracts,
            as_of_date=as_of_date,
            exclude_programme_id=exclude_programme_id,
        )
        if default_included(c)
    ]


def _layer_nodes(deal: Any) -> list[Any]:
    status = getattr(deal, "status", "")
    return [
        n
        for n in deal.graph.nodes
        if n.node_type in LAYER_NODE_TYPES and layer_counts_in_bound_totals(status, n.params or {})
    ]


def programme_in_rollup_scope(deal: Any, scope: PortfolioScope) -> bool:
    """True when at least one of this programme's layers would enter the hedge snapshot.

    Programme and layer include lists win over `retro_eligible`. Exclude lists win over the default.
    """
    if is_hedge_direction(getattr(deal, "direction", None)):
        return False
    if getattr(deal, "programme_id", None) == scope.exclude_programme_id:
        return False
    default_on = default_included(deal)
    nodes = _layer_nodes(deal)
    programme_id = deal.programme_id
    if not nodes:
        if programme_id in scope.include_programme_ids:
            return True
        if programme_id in scope.exclude_programme_ids:
            return False
        return default_on
    return any(
        layer_is_included(programme_id, node.node_id, scope, default_on=default_on)
        for node in nodes
    )


def scope_excluding_programme(scope: PortfolioScope, programme_id: str) -> PortfolioScope:
    """Copy of `scope` that drops one programme, including any layer-level opt-in for it."""
    prefix = f"{programme_id}|"
    excluded = tuple(sorted(set(scope.exclude_programme_ids) | {programme_id}))
    return PortfolioScope(
        as_of_date=scope.as_of_date,
        book_source=scope.book_source,
        planned_portfolio_id=scope.planned_portfolio_id,
        include_programme_ids=tuple(pid for pid in scope.include_programme_ids if pid != programme_id),
        exclude_programme_ids=excluded,
        include_layer_ids=tuple(key for key in scope.include_layer_ids if not str(key).startswith(prefix)),
        exclude_layer_ids=scope.exclude_layer_ids,
        exclude_programme_id=scope.exclude_programme_id,
    )


def programme_scope_contributions(
    deal: Any,
    scope: PortfolioScope,
    yelt: YeltTable,
    views: list[ViewOfRisk],
    industry_yelt: YeltTable | None = None,
) -> dict[str, np.ndarray]:
    """Event losses this programme would add to one hedge snapshot, for each requested view.

    One DAG pass covers every view. The caller adds the vector to a snapshot that has this
    programme removed, so a bound deal is not counted twice.
    """
    zeros = {view.value: np.zeros_like(yelt.losses, dtype=np.float64) for view in views}
    if not programme_in_rollup_scope(deal, scope):
        return zeros
    included = apply_scope([deal], scope)
    if not included:
        return zeros
    prog = included[0]
    from app.engine.slice_runner import evaluate_programme_dag

    use_industry = industry_yelt if is_ilw_programme(prog.structure, prog.instrument) else None
    _, vecs = evaluate_programme_dag(
        prog,
        yelt,
        LineageRegistry(persist=False),
        views=list(views),
        industry_yelt=use_industry,
        compute_metrics=False,
        need_events=True,
    )
    catalog = {prog.programme_id: prog}
    out: dict[str, np.ndarray] = {}
    # A hedge snapshot is in the reporting currency. A deal in another currency is converted
    # into it, never left out. An unknown currency raises, it does not return zeros.
    to_snapshot = _snapshot_rate(prog)
    try:
        for view in views:
            ev_map = vecs["events"][view.value]
            contrib = _rolled_up_programme_events(prog, ev_map, catalog)
            if contrib is not None and abs(to_snapshot - 1.0) > 1e-15:
                contrib = contrib * to_snapshot
            out[view.value] = contrib if contrib is not None else zeros[view.value]
            ev_map.clear()
    finally:
        del vecs
    return out


def _snapshot_rate(prog: Any) -> float:
    """Multiplier that turns a programme's results into the snapshot (reporting) currency."""
    from app.services.currency import REPORTING_CURRENCY, CurrencyError, fx_rate, programme_currency

    src = programme_currency(prog, REPORTING_CURRENCY)
    try:
        return fx_rate(src, REPORTING_CURRENCY)
    except ValueError as exc:
        raise CurrencyError(
            f"Programme {prog.programme_id} is in {src}, which cannot be converted to the "
            f"reporting currency {REPORTING_CURRENCY} for the portfolio snapshot: {exc}"
        ) from exc


def layer_is_included(programme_id: str, node_id: str, scope: PortfolioScope, *, default_on: bool) -> bool:
    key = layer_scope_key(programme_id, node_id)
    if key in scope.include_layer_ids:
        return True
    if key in scope.exclude_layer_ids:
        return False
    if programme_id in scope.include_programme_ids:
        return True
    if programme_id in scope.exclude_programme_ids:
        return False
    return default_on


def _restrict_layers(deal: Any, included_ids: set[str]) -> Any | None:
    nodes = _layer_nodes(deal)
    if not nodes:
        return deal
    present = {n.node_id for n in nodes}
    if not included_ids.intersection(present):
        return None
    if present <= included_ids:
        return deal
    projected = deal.model_copy(deep=True)
    drop = {n.node_id for n in _layer_nodes(projected) if n.node_id not in included_ids}
    drop_px = {
        n.node_id
        for n in projected.graph.nodes
        if n.node_type == NodeType.PRICING_OUTPUT
        and str(n.params.get("layerNodeId") or n.params.get("layerId") or "") in drop
    }
    remove_ids = drop | drop_px
    projected.graph.nodes = [n for n in projected.graph.nodes if n.node_id not in remove_ids]
    projected.graph.edges = [
        e for e in projected.graph.edges if e.source not in remove_ids and e.target not in remove_ids
    ]
    return projected


def apply_scope(deals: list[Any], scope: PortfolioScope) -> list[Any]:
    """Copy of each included programme with excluded layers removed. Order is programme id."""
    included_programmes: list[Any] = []
    for deal in deals:
        if is_hedge_direction(getattr(deal, "direction", None)):
            continue
        if deal.programme_id == scope.exclude_programme_id:
            continue
        default_on = default_included(deal)
        nodes = _layer_nodes(deal)
        if not nodes:
            if deal.programme_id in scope.include_programme_ids:
                programme_on = True
            elif deal.programme_id in scope.exclude_programme_ids:
                programme_on = False
            else:
                programme_on = default_on
            if programme_on:
                included_programmes.append(deal)
            continue
        included_ids = {
            n.node_id
            for n in nodes
            if layer_is_included(deal.programme_id, n.node_id, scope, default_on=default_on)
        }
        restricted = _restrict_layers(deal, included_ids)
        if restricted is not None:
            included_programmes.append(restricted)
    included_programmes.sort(key=lambda d: d.programme_id)
    return included_programmes


def _opt_num(value: Any) -> float | None:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _layer_terms(node: Any) -> tuple[float | None, float | None, float | None]:
    """Return limit, attachment-or-trigger, and 100% deposit premium from a layer node."""
    params = node.params or {}
    if node.node_type == NodeType.OCC_XL:
        return _opt_num(params.get("occLimit")), _opt_num(params.get("occAttachment")), _opt_num(params.get("depositPremium"))
    if node.node_type == NodeType.AGG_XL:
        return _opt_num(params.get("aggLimit")), _opt_num(params.get("aggAttachment")), _opt_num(params.get("depositPremium"))
    if node.node_type == NodeType.ILW_OPTION:
        return _opt_num(params.get("limit")), _opt_num(params.get("trigger")), _opt_num(params.get("depositPremium"))
    if node.node_type in (NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE):
        return _opt_num(params.get("aggCap")), None, _opt_num(params.get("depositPremium"))
    return _opt_num(params.get("occLimit") or params.get("limit")), _opt_num(params.get("occAttachment")), _opt_num(params.get("depositPremium"))


def layer_snapshot_row(deal: Any, node: Any) -> dict[str, Any]:
    _, attachment, _ = _layer_terms(node)
    params = node.params or {}
    share = _opt_num(params.get("placedShare"))
    if share is None:
        share = contract_signed_line(deal)
    node_type = node.node_type.value if isinstance(node.node_type, NodeType) else str(node.node_type)
    trigger = _opt_num(params.get("trigger")) if node_type == NodeType.ILW_OPTION.value else None
    ours = layer_our_amount(deal, node)
    return {
        "nodeId": node.node_id,
        "layerCode": str(params.get("layerCode") or ""),
        "label": str(params.get("labelName") or node.label or ""),
        "nodeType": node_type,
        "limit": ours.limit_100,
        "attachment": attachment,
        "trigger": trigger,
        "signedLine": share,
        "premium": ours.premium_100,
        "ourLimit": ours.our_limit,
        "ourPremium": ours.our_premium,
        "ourShare": ours.share,
        "shareBasis": ours.basis,
        "shareBasisLabel": ours.basis_label,
        "regionPerils": list(getattr(deal, "region_perils", []) or []),
    }


def programme_snapshot_row(deal: Any, *, contract: Any | None = None) -> dict[str, Any]:
    kind = deal_kind(
        getattr(deal, "structure", ""),
        getattr(deal, "instrument", ""),
        bool(getattr(deal, "is_inwards_retro", False)),
    )
    structure = getattr(deal, "structure", "")
    instrument = getattr(deal, "instrument", "")
    status = getattr(deal, "status", "")
    unique = ""
    secondary = None
    if contract is not None:
        profile = getattr(contract, "profile", None)
        unique = str(getattr(profile, "unique_code", "") or "")
        secondary = getattr(contract, "secondary_underwriter", None)
    if not unique:
        unique = str(getattr(deal, "programme_id", "") or "")
    layers = [layer_snapshot_row(deal, node) for node in _layer_nodes(deal)]
    ours = programme_our_amount(deal)
    return {
        "programmeId": deal.programme_id,
        "uniqueCode": unique,
        "cedentName": getattr(deal, "cedent_name", "") or "",
        "programmeName": getattr(deal, "programme_name", "") or "",
        "treatyYear": getattr(deal, "treaty_year", None),
        "office": getattr(deal, "office", "") or "",
        "underwriter": getattr(deal, "underwriter", "") or "",
        "secondaryUnderwriter": secondary,
        "regionPerils": list(getattr(deal, "region_perils", []) or []),
        "instrument": instrument.value if isinstance(instrument, InstrumentType) else str(instrument),
        "structure": structure.value if isinstance(structure, StructureType) else str(structure),
        "isInwardsRetro": bool(getattr(deal, "is_inwards_retro", False)) and not is_hedge_direction(getattr(deal, "direction", None)),
        "dealKind": kind,
        "status": status.value if isinstance(status, ProgrammeStatus) else str(status),
        "inceptionDate": getattr(deal, "inception_date", None),
        "expiryDate": getattr(deal, "expiry_date", None),
        "limit": float(getattr(deal, "limit", 0.0) or 0.0),
        "signedLine": float(getattr(deal, "signed_line", 0.0) or 0.0),
        "ourLimit": ours.our_limit,
        "ourPremium": ours.our_premium,
        "ourShare": ours.share,
        "shareBasis": ours.basis,
        "shareBasisLabel": ours.basis_label,
        "defaultIncluded": default_included(deal),
        "layers": layers,
    }


def load_planned_candidates(
    plan_id: str,
    all_contracts: list[Any],
    base_sim_id: str,
    ind_sim_id: str,
) -> tuple[list[Any], str, str | None]:
    """Projected book for a saved plan, without NON_RENEWED deals or outwards hedges.

    Returns (deals, status, plan_name). status is `ok` or `missing`. A missing plan yields no rows.
    """
    from app.services.business_planning import BusinessPlanStore, build_business_plan_portfolios

    plan = BusinessPlanStore().get_plan(plan_id)
    if plan is None:
        return [], "missing", None
    _snapshot, proforma, _rows, _counts, _lookup = build_business_plan_portfolios(
        plan.spec,
        all_contracts,
        base_sim_id=base_sim_id,
        ind_sim_id=ind_sim_id,
    )
    visible = [d for d in proforma if not is_hedge_direction(d.direction)]
    return visible, "ok", plan.name


def candidates_for_scope(
    all_contracts: list[Any],
    scope: PortfolioScope,
    *,
    base_sim_id: str,
    ind_sim_id: str,
) -> tuple[list[Any], str, str | None]:
    """Candidate programmes before override filters. Second value is plan status."""
    if scope.book_source == "PLANNED":
        if not scope.planned_portfolio_id:
            return [], "missing", None
        planned, status, name = load_planned_candidates(
            scope.planned_portfolio_id,
            all_contracts,
            base_sim_id,
            ind_sim_id,
        )
        if status != "ok":
            return [], "missing", None
        planned = [d for d in planned if d.programme_id != scope.exclude_programme_id]
        return planned, "ok", name
    from app.services.contracts import contract_to_programme_deal

    raw = select_snapshot_candidates(
        all_contracts,
        as_of_date=scope.as_of_date,
        exclude_programme_id=scope.exclude_programme_id,
    )
    deals = []
    for item in raw:
        if item.__class__.__name__ == "ProgrammeDeal":
            deals.append(item)
        else:
            deals.append(contract_to_programme_deal(item))
    return deals, "current", None


def included_deals_for_scope(
    all_contracts: list[Any],
    scope: PortfolioScope,
    *,
    base_sim_id: str,
    ind_sim_id: str,
) -> tuple[list[Any], str, str | None]:
    candidates, status, name = candidates_for_scope(
        all_contracts,
        scope,
        base_sim_id=base_sim_id,
        ind_sim_id=ind_sim_id,
    )
    if status == "missing":
        return [], status, name
    return apply_scope(candidates, scope), status, name


class SnapshotCache:
    """Small LRU of snapshot vectors. Each entry is one event-length array."""

    def __init__(self, max_entries: int = SNAPSHOT_CACHE_LIMIT) -> None:
        self.max_entries = max(1, max_entries)
        self._data: OrderedDict[str, tuple[np.ndarray, str]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._data)

    def get(self, key: str) -> tuple[np.ndarray, str] | None:
        if key not in self._data:
            return None
        self._data.move_to_end(key)
        return self._data[key]

    def put(self, key: str, value: tuple[np.ndarray, str]) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)


def serialize_planned_books(plan_ids: set[str], *, base_sim_id: str) -> dict[str, list[dict[str, Any]]]:
    """JSON programmes for each saved plan a remote worker must be able to price. Missing plans are omitted."""
    from app.services.contracts import DEFAULT_INDUSTRY_SIM_SET_ID, ContractStore

    if not plan_ids:
        return {}
    contracts = ContractStore().list_contracts()
    books: dict[str, list[dict[str, Any]]] = {}
    for plan_id in sorted(plan_ids):
        deals, status, _name = load_planned_candidates(plan_id, contracts, base_sim_id, DEFAULT_INDUSTRY_SIM_SET_ID)
        if status != "ok":
            continue
        books[plan_id] = [deal.model_dump(mode="json") for deal in deals]
    return books


def referenced_plan_ids(deals: list[Any] | None) -> set[str]:
    found: set[str] = set()
    for deal in deals or []:
        graph = getattr(deal, "graph", None)
        nodes = getattr(graph, "nodes", None) or []
        for node in nodes:
            node_type = getattr(node, "node_type", None)
            type_value = node_type.value if isinstance(node_type, NodeType) else str(node_type or "")
            if type_value != NodeType.PORTFOLIO_ROLLUP.value:
                continue
            params = getattr(node, "params", None) or {}
            if str(params.get("bookSource") or "").strip().upper() != "PLANNED":
                continue
            plan_id = str(params.get("plannedPortfolioId") or "").strip()
            if plan_id:
                found.add(plan_id)
    return found


def _as_deals(items: list[Any]) -> list[Any]:
    from app.services.contracts import contract_to_programme_deal

    out = []
    for item in items:
        if item.__class__.__name__ == "ProgrammeDeal":
            out.append(item)
        else:
            out.append(contract_to_programme_deal(item))
    return out


def make_snapshot_resolver(
    *,
    load_current: Callable[[], list[Any]],
    load_yelt: Callable[[], YeltTable],
    load_industry_yelt: Callable[[], YeltTable | None] | None = None,
    plan_loader: Callable[[str], tuple[list[Any], str]] | None = None,
    extra_deals: Callable[[], list[Any]] | None = None,
    load_yelt_by_sim_id: Callable[[list[Any]], dict[str, YeltTable]] | None = None,
    max_entries: int = SNAPSHOT_CACHE_LIMIT,
) -> PortfolioUnlResolver:
    """Resolve a scope to an event vector. The cache key is the whole scope, not the date alone."""
    cache = SnapshotCache(max_entries)
    plan_cache: dict[str, tuple[list[Any], str]] = {}

    def _plans(plan_id: str) -> tuple[list[Any], str]:
        if plan_id not in plan_cache:
            if plan_loader is None:
                plan_cache[plan_id] = ([], "missing")
            else:
                plan_cache[plan_id] = plan_loader(plan_id)
        return plan_cache[plan_id]

    def _resolve(scope: PortfolioScope, view: ViewOfRisk) -> tuple[np.ndarray, str]:
        key = f"{scope.cache_token()}:{view.value}"
        hit = cache.get(key)
        if hit is not None:
            return hit
        yelt = load_yelt()
        if scope.book_source == "PLANNED":
            plan_id = scope.planned_portfolio_id or ""
            planned, status = _plans(plan_id) if plan_id else ([], "missing")
            if status != "ok":
                result = PortfolioSnapshot(
                    np.zeros_like(yelt.losses, dtype=np.float64),
                    canonical_hash({"missingPlan": plan_id, "view": view.value, "scope": scope.cache_token()}),
                    yelt,
                )
                cache.put(key, result)
                return result
            candidates = [d for d in planned if d.programme_id != scope.exclude_programme_id]
        else:
            candidates = _as_deals(
                select_snapshot_candidates(
                    load_current(),
                    as_of_date=scope.as_of_date,
                    exclude_programme_id=scope.exclude_programme_id,
                )
            )
        included = apply_scope(candidates, scope)
        if not included:
            result = PortfolioSnapshot(
                np.zeros_like(yelt.losses, dtype=np.float64),
                canonical_hash({"empty": True, "view": view.value, "scope": scope.cache_token()}),
                yelt,
            )
            cache.put(key, result)
            return result
        industry = None
        if load_industry_yelt is not None and any(is_ilw_programme(d.structure, d.instrument) for d in included):
            industry = load_industry_yelt()
        catalog = {d.programme_id: d for d in candidates}
        catalog.update({d.programme_id: d for d in included})
        if extra_deals is not None:
            for extra in extra_deals():
                catalog.setdefault(extra.programme_id, extra)
        yelt_by_sim_id = dict(load_yelt_by_sim_id(included)) if load_yelt_by_sim_id is not None else None
        result = compute_unl_portfolio_events(
            included,
            yelt,
            view,
            all_deals=catalog,
            as_of_date=scope.as_of_date,
            industry_yelt=industry,
            scope_token=scope.cache_token(),
            yelt_by_sim_id=yelt_by_sim_id,
            release_tables=True,
        )
        cache.put(key, result)
        return result

    _resolve.cache = cache  # type: ignore[attr-defined]
    # A remote worker needs the same programme tables to rebuild the snapshot.
    _resolve.load_yelt_by_sim_id = load_yelt_by_sim_id  # type: ignore[attr-defined]
    return _resolve


def select_in_force_hedges(all_contracts: list[Any], *, as_of_date: str | None = None) -> list[Any]:
    """Hedges already bought (UNL retro and ILW), in force on `as_of_date` or currently bound when blank."""
    clean_date = (as_of_date or "").strip()
    hedges = [c for c in all_contracts if is_hedge_direction(c.direction)]
    if clean_date:
        active = {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS, ProgrammeStatus.EXPIRED}
        return [
            c
            for c in hedges
            if c.status in active
            and (
                c.status != ProgrammeStatus.EXPIRED
                or bool(getattr(c, "inception_date", None) or getattr(c, "expiry_date", None))
            )
            and _in_force_on(getattr(c, "inception_date", None), getattr(c, "expiry_date", None), clean_date)
        ]
    return [c for c in hedges if c.status in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS)]


def snapshot_loss_files(
    contracts: list[Any],
    *,
    as_of_date: str | None = None,
    fallback_sim_set_id: str = "sim-synth-cat-v1-100k",
) -> list[dict[str, Any]]:
    """Build loss file metadata covering every region-peril present in our UNL portfolio snapshot."""
    rps: list[str] = []
    for c in contracts:
        for rp in getattr(c, "region_perils", []) or []:
            if rp and rp not in rps:
                rps.append(rp)
    if not rps:
        if (as_of_date or "").strip():
            return []
        rps = list(REGION_PERILS)
    label = f"UNL Portfolio Snapshot ({as_of_date})" if as_of_date else "UNL Portfolio Snapshot"
    sim_id = f"unl-snapshot-{as_of_date}" if as_of_date else fallback_sim_set_id
    return files_from_keys(rps, sim_set_id=sim_id, name=label, vendor="UNL Portfolio")


def _rolled_up_programme_events(
    prog: Any,
    ev_map: dict[str, np.ndarray],
    all_deals: dict[str, Any],
) -> np.ndarray | None:
    """Aggregate a single assumed programme's event-level losses using the same selective-rollup rules as pricing_link."""
    total: np.ndarray | None = None
    nodes_by_id = {n.node_id: n for n in prog.graph.nodes}

    if graph_uses_explicit_pricing_links(prog.graph):
        claimed: set[tuple[str, str]] = set()
        for px in prog.graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            target_cid = str(px.params.get("contractId") or "").strip()
            if not target_cid:
                continue
            target_prog = all_deals.get(target_cid)
            if target_prog is None:
                continue
            target_layers = [n for n in target_prog.graph.nodes if n.node_type in LAYER_NODE_TYPES]
            if not target_layers:
                continue
            wanted_lid = str(px.params.get("layerNodeId") or "").strip()
            if not wanted_lid:
                continue
            target_layer = next((n for n in target_layers if n.node_id == wanted_lid), None)
            if target_layer is None:
                continue
            if not layer_counts_in_bound_totals(target_prog.status, target_layer.params or {}):
                continue
            key = (target_prog.programme_id, target_layer.node_id)
            if key in claimed:
                continue
            claimed.add(key)
            target_signed = book_participation(target_layer, target_prog)[0]
            in_edges = [e for e in prog.graph.edges if e.target == px.node_id and e.source in nodes_by_id]
            if not in_edges:
                continue
            raw_ev = ev_map[px.node_id]
            upstream_share = 1.0
            layer_inputs = [e for e in in_edges if nodes_by_id[e.source].node_type in LAYER_NODE_TYPES]
            if len(in_edges) == 1 and layer_inputs:
                e = layer_inputs[0]
                share, _ = _layer_share_and_premium(nodes_by_id[e.source], programme=prog)
                upstream_share = share * e.sign * e.weight
            scale = (target_signed / upstream_share) if upstream_share > 1e-12 else 0.0
            contrib = raw_ev * scale
            total = contrib.copy() if total is None else (total + contrib)
    else:
        for node in prog.graph.nodes:
            if node.node_type not in ROLLUP_TERM_TYPES:
                continue
            if not layer_counts_in_bound_totals(prog.status, node.params or {}):
                continue
            contrib = ev_map[node.node_id]
            total = contrib.copy() if total is None else (total + contrib)
    return total


def _row_key_hash(table: YeltTable, rp_ids: np.ndarray, rows: np.ndarray | slice) -> np.ndarray:
    """One 64-bit number per row from its trial, event, day and region. A match is always re-checked."""
    mixed = table.event_ids[rows].astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)
    mixed ^= mixed >> np.uint64(32)
    mixed += table.trial_ids[rows].astype(np.uint64)
    mixed *= np.uint64(0xBF58476D1CE4E5B9)
    mixed ^= mixed >> np.uint64(29)
    mixed += (table.day_of_year[rows].astype(np.uint64) << np.uint64(32)) | rp_ids.astype(np.uint32).astype(np.uint64)
    mixed *= np.uint64(0x94D049BB133111EB)
    return mixed ^ (mixed >> np.uint64(32))


def _build_house_event_index(house: YeltTable) -> tuple[np.ndarray, np.ndarray]:
    """Sorted (trial, event, day, region) row keys of the master and the row each belongs to."""
    keys = _row_key_hash(house, house.rp_ids, slice(None))
    order = np.argsort(keys, kind="stable")
    return keys[order], order


def _accumulate_unl_events(
    total: np.ndarray,
    house: YeltTable,
    contrib: np.ndarray,
    prog_yelt: YeltTable,
    house_index: tuple[np.ndarray, np.ndarray] | None = None,
    extra: tuple[RowUnion, list[np.ndarray]] | None = None,
    master_peaks: dict[tuple[int, int], tuple[int, int]] | None = None,
) -> None:
    """Add one programme's event losses onto the master's rows.

    A row goes onto the master row with the same trial, event, day and region. A row the
    master does not have is appended to `extra` as a row of its own, so two storms of one
    year stay two storms. For cross-vendor copula-mapped tables (`cross_vendor_mapped=True`),
    Option 3A (`C-07`) pairs each `(trial, rp)` peak event with the master's active peak
    event so per-occurrence UNL retro (`PORTFOLIO_ROLLUP -> OCC_XL`) aggregates across vendors.
    """
    arr = np.asarray(contrib, dtype=np.float64)
    if arr.ndim != 1 or arr.size == 0:
        return
    if prog_yelt.trial_ids.shape[0] != arr.shape[0]:
        raise ValueError(
            f"Event losses ({arr.shape[0]:,}) do not line up with loss table "
            f"'{prog_yelt.name or prog_yelt.sim_set_id}' ({prog_yelt.trial_ids.shape[0]:,} rows)."
        )
    if arr.shape == total.shape and same_rows(prog_yelt, house):
        total += arr
        return
    rows = np.flatnonzero(arr)
    if rows.size == 0:
        return
    if int(prog_yelt.num_trials) != int(house.num_trials):
        raise ValueError(
            f"Loss table '{prog_yelt.name or prog_yelt.sim_set_id}' has {int(prog_yelt.num_trials):,} years and "
            f"the book has {int(house.num_trials):,}. They cannot be added. Use the table's book view."
        )
    union = extra[0] if extra is not None else RowUnion(house)
    rp_ids = union.key_ids(prog_yelt, rows)
    ev_ids_rows = prog_yelt.event_ids[rows]
    orig_ev_ids = ev_ids_rows
    days_rows = prog_yelt.day_of_year[rows]
    trials_rows = prog_yelt.trial_ids[rows]
    if master_peaks and getattr(prog_yelt, "cross_vendor_mapped", False):
        ev_ids_rows, days_rows = pair_cross_vendor_peak_events(
            trials_rows,
            ev_ids_rows,
            days_rows,
            rp_ids,
            arr[rows],
            master_peaks,
        )
    matched = np.zeros(rows.size, dtype=bool)
    if total.size:
        sorted_keys, order = house_index if house_index is not None else _build_house_event_index(house)
        from types import SimpleNamespace

        prog_view = SimpleNamespace(trial_ids=trials_rows, event_ids=ev_ids_rows, day_of_year=days_rows)
        prog_keys = _row_key_hash(prog_view, rp_ids, slice(None))
        pos = np.minimum(np.searchsorted(sorted_keys, prog_keys, side="left"), total.size - 1)
        dest = order[pos]
        matched = (
            (sorted_keys[pos] == prog_keys)
            & (house.trial_ids[dest] == trials_rows)
            & (house.event_ids[dest] == ev_ids_rows)
            & (house.day_of_year[dest] == days_rows)
            & (house.rp_ids[dest] == rp_ids)
        )
        if np.any(matched):
            np.add.at(total, dest[matched], arr[rows[matched]])
    left_mask = ~matched
    if not np.any(left_mask):
        return
    left = rows[left_mask]
    if extra is not None:
        if ev_ids_rows is orig_ev_ids:
            union.add(prog_yelt, left)
        else:
            from dataclasses import replace as _dc_replace

            patched = _dc_replace(
                prog_yelt,
                trial_ids=trials_rows[left_mask],
                event_ids=ev_ids_rows[left_mask],
                day_of_year=days_rows[left_mask],
                rp_ids=rp_ids[left_mask],
                region_peril_keys=list(union.keys),
            )
            union.add(patched, slice(None))
        extra[1].append(arr[left])
        return
    first_row = np.full(int(house.num_trials) + 1, -1, dtype=np.int64)
    trials, first_idx = np.unique(house.trial_ids, return_index=True)
    first_row[trials] = first_idx
    dest_rows = first_row[prog_yelt.trial_ids[left]]
    placed = dest_rows >= 0
    np.add.at(total, dest_rows[placed], arr[left][placed])


def compute_unl_portfolio_events(
    deals: list[Any],
    yelt: YeltTable,
    view: ViewOfRisk,
    *,
    all_deals: dict[str, Any] | None = None,
    as_of_date: str | None = None,
    industry_yelt: YeltTable | None = None,
    scope_token: str = "",
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    release_tables: bool = False,
) -> tuple[np.ndarray, str]:
    """Sum event-level losses of the given programmes. Pass only the layers that stay in scope.

    Returns `(event losses, hash)` with a `table` attribute: the loss table the losses sit
    on. It is the master `yelt`, plus one row for every loss row of a programme on its own
    table that the master does not have (key: trial, event, day, region).

    The result is in the reporting currency. Each programme is priced in its own
    currency and then converted at the plan rate, so a book of several currencies is
    summed correctly. A PORTFOLIO_ROLLUP node converts the stream to its own
    programme's currency. A currency the rate table does not hold raises CurrencyError.

    With `release_tables` the `yelt_by_sim_id` dict is emptied, and each loss table is let go
    once its deal is in the snapshot. A book of many own-table deals then fits in memory.
    """
    from app.engine.slice_runner import _resolve_prog_yelt, evaluate_programmes_batch_rust
    from app.services.currency import FX_PLAN_PROFILE_ID, REPORTING_CURRENCY

    snapshot_rates = {d.programme_id: _snapshot_rate(d) for d in deals}

    total = np.zeros_like(yelt.losses, dtype=np.float64)
    house_index: tuple[np.ndarray, np.ndarray] | None = None
    union = RowUnion(yelt)
    extra_values: list[np.ndarray] = []
    sig_parts: list[dict[str, Any]] = []
    ordered_deals = sorted(deals, key=lambda p: p.programme_id)
    deals_by_id = dict(all_deals or {})
    deals_by_id.update({d.programme_id: d for d in deals})

    unl_jobs = [
        (
            prog,
            _resolve_prog_yelt(prog, yelt, yelt_by_sim_id, industry_yelt),
            view,
            industry_yelt if is_ilw_programme(prog.structure, prog.instrument) else None,
        )
        for prog in ordered_deals
    ]
    # Register every assumed deal's region-peril keys on the snapshot union even if its
    # contribution is zero in UNADJUSTED, so downstream custom-key retro filters never 422 (`H-09.2`).
    for _p, _py, _v, _ind in unl_jobs:
        if _py is not yelt:
            union.register_keys(_py)
    if release_tables and yelt_by_sim_id:
        yelt_by_sim_id.clear()
    deferred_cross_vendor: list[tuple[np.ndarray, YeltTable]] = []
    for job_idx, _ann_m, _rip_m, ev_map, _occ_m in evaluate_programmes_batch_rust(
        unl_jobs,
        need_events=False,
        need_rollup_events=True,
    ):
        prog, prog_yelt, _v, _ind = unl_jobs[job_idx]
        contrib = _rolled_up_programme_events(prog, ev_map, deals_by_id)
        prog_rate = snapshot_rates[prog.programme_id]
        if contrib is not None and abs(prog_rate - 1.0) > 1e-15:
            contrib = contrib * prog_rate
        if contrib is not None:
            if getattr(prog_yelt, "cross_vendor_mapped", False) and np.any(contrib):
                # Defer cross-vendor peak-event pairing until all master-table deals are accumulated
                # so Option 3A (`C-07`) is independent of programme_id ordering.
                deferred_cross_vendor.append((contrib, prog_yelt))
            else:
                if prog_yelt is not yelt and house_index is None and total.size > 0 and np.any(contrib):
                    house_index = _build_house_event_index(yelt)
                _accumulate_unl_events(
                    total, yelt, contrib, prog_yelt, house_index=house_index, extra=(union, extra_values)
                )
        ev_map.clear()
        layer_ids = [n.node_id for n in _layer_nodes(prog)]
        sig_parts.append({
            "id": prog.programme_id,
            "graph": prog.graph.content_hash,
            "layers": layer_ids,
            "uplift": prog.uplift_set.content_hash if view == ViewOfRisk.ADJUSTED else "UNADJ",
            "signed": prog.signed_line,
            "contractLines": [prog.contract_written_line, prog.contract_signed_line],
            # The rest of what the share and the house view are read from.
            "basis": [str(getattr(prog.status, "value", prog.status)), prog.estimated_signed_line, str(prog.active_model_view or "")],
            "index": _ind.content_hash if _ind is not None else "",
            "sim": prog_yelt.content_hash,
            **(
                {"fx": f"{prog.currency}->{REPORTING_CURRENCY}@{prog_rate:.9f}", "fx_profile": FX_PLAN_PROFILE_ID}
                if abs(prog_rate - 1.0) > 1e-15
                else {}
            ),
        })
        if release_tables and not getattr(prog_yelt, "cross_vendor_mapped", False):
            unl_jobs[job_idx] = None
            del prog_yelt

    if deferred_cross_vendor:
        if house_index is None and total.size > 0:
            house_index = _build_house_event_index(yelt)
        master_peaks = (
            build_master_peak_event_lookup(yelt.trial_ids, yelt.event_ids, yelt.day_of_year, yelt.rp_ids, total)
            if total.size > 0 and np.any(total)
            else {}
        )
        for contrib, prog_yelt in deferred_cross_vendor:
            _accumulate_unl_events(
                total,
                yelt,
                contrib,
                prog_yelt,
                house_index=house_index,
                extra=(union, extra_values),
                master_peaks=master_peaks,
            )
        deferred_cross_vendor.clear()
        if release_tables:
            unl_jobs.clear()

    snap_hash = canonical_hash({
        "as_of_date": as_of_date or "",
        "view": view.value,
        "sim_set": yelt.content_hash,
        "scope": scope_token,
        "deals": sig_parts,
    })
    if not extra_values:
        if list(union.keys) != list(rp_keys_for(yelt)):
            table = union.table(
                np.ascontiguousarray(yelt.losses, dtype=np.float64),
                canonical_hash({"snapshot_rows": snap_hash, "keys": union.keys}),
            )
            return PortfolioSnapshot(total, snap_hash, table)
        return PortfolioSnapshot(total, snap_hash, yelt)
    added = np.concatenate(extra_values)
    extra_values.clear()
    table = union.table(
        np.concatenate([yelt.losses, np.zeros(added.size)]),
        canonical_hash({"snapshot_rows": snap_hash}),
    )
    return PortfolioSnapshot(np.concatenate([total, added]), snap_hash, table)
