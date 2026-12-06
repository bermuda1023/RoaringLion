"""Deal analytics and the optimizer OEP/AEP reading.

Both sit on the year-event trials the Rust kernel already produces. Layer terms,
occurrence (largest event) and aggregate (full-year sum) tails run in that kernel.
Nothing here loads a location table, and nothing here changes the solver's loss
matrix or its objective. The solver's tail is the annual aggregate (AEP).

The Render API is the 2 GB host, so this walks one programme at a time and keeps
only the aggregate event streams. The Modal worker is 16 GB and is where the
optimizer runs. These views do not add a second loss model on either host.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from app.engine.pricing_link import LAYER_NODE_TYPES, extract_rollup_layers
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import (
    _compute_portfolio_ep_splits,
    evaluate_programme_dag,
)
from app.models.deal_analytics import (
    DealAnalyticsResponse,
    EpPack,
    HorizonMarginal,
    LayerDragRow,
    MarginalCase,
    NodeEp,
    TailBasisView,
    ViewAnalytics,
)
from app.models.domain import EpDeltaPoint, PortfolioEpPoint, ProgrammeDeal
from app.models.enums import NodeType, ViewOfRisk, is_hedge_direction
from app.services.lineage import LineageRegistry
from app.services.portfolio_snapshot import is_ilw_programme

SOLVER_BASIS = "AEP"
SOLVER_BASIS_NOTE = (
    "The solver optimizes the aggregate (AEP) tail: the full-year total of each trial. "
    "Occurrence (OEP) is the largest event in each year on the same shares. "
    "Selecting OEP reads that tail; it does not change the objective or re-solve."
)

_BOUND = {"BOUND", "BOUND_FOR_OPS"}
_DEAD = {"DECLINED", "NTU", "EXPIRED"}
_SOURCE = {NodeType.LOSS_SOURCE, NodeType.INDUSTRY_INDEX_SOURCE, NodeType.PORTFOLIO_ROLLUP}
_FILTER = {
    NodeType.REGION_PERIL_FILTER,
    NodeType.DATE_WINDOW_FILTER,
    NodeType.LOSS_SIZE_FILTER,
    NodeType.EVENT_ORDER_FILTER,
}
_VIEWS = (ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED)


def _status(prog: ProgrammeDeal) -> str:
    status = prog.status
    return status.value if hasattr(status, "value") else str(status)


def participation_basis(status: str, estimated_signed_line: float | None) -> tuple[str, str]:
    """Which line the deal contributes on.

    Bound positions use the signed line. A written deal that is not yet signed
    uses the estimated signed line when one is stored, otherwise the written line.
    """
    if status in _BOUND:
        return "SIGNED", "Signed line"
    if estimated_signed_line is not None:
        return "ESTIMATED_SIGNED", "Estimated signed line"
    return "WRITTEN", "Written line"


def _placed_share(node, fallback: float) -> float:
    if node.node_type == NodeType.CASCADING_TOWER:
        subs = node.params.get("layers") or []
        if subs:
            raw = subs[0].get("placedShare")
            if raw not in (None, ""):
                return float(raw)
        return fallback
    raw = node.params.get("placedShare")
    if raw in (None, ""):
        return fallback
    return float(raw)


def _written_share(node, fallback: float) -> float:
    raw = node.params.get("writtenLine")
    if raw in (None, ""):
        return fallback
    return float(raw)


def _premium_1x(node) -> float:
    if node.node_type == NodeType.CASCADING_TOWER:
        return sum(float(sub.get("depositPremium") or 0.0) for sub in (node.params.get("layers") or []))
    return float(node.params.get("depositPremium") or 0.0)


def _layer_line_share(node, prog: ProgrammeDeal) -> float:
    basis, _ = participation_basis(_status(prog), prog.estimated_signed_line)
    if basis == "SIGNED":
        return _placed_share(node, prog.signed_line)
    if basis == "ESTIMATED_SIGNED":
        return float(prog.estimated_signed_line or 0.0)
    return _written_share(node, prog.written_line)


def _programme_line_share(prog: ProgrammeDeal) -> float:
    basis, _ = participation_basis(_status(prog), prog.estimated_signed_line)
    if basis == "SIGNED":
        return float(prog.signed_line)
    if basis == "ESTIMATED_SIGNED":
        return float(prog.estimated_signed_line or 0.0)
    return float(prog.written_line)


def _set_placed(node, share: float) -> None:
    node.params = {**node.params, "placedShare": share}
    if node.node_type == NodeType.CASCADING_TOWER:
        node.params["layers"] = [
            {**sub, "placedShare": share} for sub in (node.params.get("layers") or [])
        ]


def _retarget(prog: ProgrammeDeal, share_of) -> ProgrammeDeal:
    clone = prog.model_copy(deep=True)
    for node in clone.graph.nodes:
        if node.node_type in LAYER_NODE_TYPES:
            _set_placed(node, float(share_of(node)))
    return clone


def _kind(node_type: NodeType) -> str | None:
    if node_type in _SOURCE:
        return "SOURCE"
    if node_type in _FILTER:
        return "FILTER"
    if node_type in LAYER_NODE_TYPES:
        return "LAYER"
    return None


@dataclass
class _Bucket:
    events: np.ndarray
    assumed_premium: float = 0.0
    assumed_el: float = 0.0
    assumed_rip: float = 0.0
    hedge_premium: float = 0.0
    hedge_recovery: float = 0.0
    hedge_rip: float = 0.0
    covers: list[tuple[set[str], float, bool]] = field(default_factory=list)

    def profit(self) -> float:
        assumed = self.assumed_premium + self.assumed_rip - self.assumed_el
        hedge = self.hedge_recovery - self.hedge_premium - self.hedge_rip
        return assumed + hedge


def _empty_bucket(n_events: int) -> _Bucket:
    return _Bucket(events=np.zeros(n_events, dtype=np.float64))


def _accumulate_entry(bucket: _Bucket, entry, ev_map: dict[str, np.ndarray]) -> None:
    ev_nid = getattr(entry, "event_node_id", None)
    if ev_nid and ev_nid in ev_map:
        mult = (-1.0 if entry.is_hedge else 1.0) * float(getattr(entry, "event_scale", 1.0))
        ev = ev_map[ev_nid]
        if len(ev) == len(bucket.events) and abs(mult) > 1e-12:
            if abs(mult - 1.0) < 1e-12:
                np.add(bucket.events, ev, out=bucket.events)
            elif abs(mult + 1.0) < 1e-12:
                np.subtract(bucket.events, ev, out=bucket.events)
            else:
                np.add(bucket.events, ev * mult, out=bucket.events)
    if entry.is_hedge:
        bucket.hedge_premium += float(entry.premium)
        bucket.hedge_recovery += float(np.mean(entry.loss_vec)) if len(entry.loss_vec) else 0.0
        bucket.hedge_rip += float(entry.expected_rip)
    else:
        bucket.assumed_premium += float(entry.premium)
        bucket.assumed_el += float(np.mean(entry.loss_vec)) if len(entry.loss_vec) else 0.0
        bucket.assumed_rip += float(entry.expected_rip)


def _pack_from_events(
    events: np.ndarray,
    yelt: YeltTable,
    *,
    premium: float,
    rip: float,
    el: float,
    is_hedge: bool,
) -> EpPack:
    curve, by_region, by_peril, by_rp = _compute_portfolio_ep_splits(events, yelt)
    if is_hedge:
        profit = el - premium - rip
    else:
        profit = premium + rip - el
    return EpPack(
        ep_curve=curve,
        ep_by_region=by_region,
        ep_by_peril=by_peril,
        ep_by_region_peril=by_rp,
        expected_loss=round(el, 4),
        premium=round(premium, 4),
        expected_rip=round(rip, 4),
        expected_profit=round(profit, 4),
    )


def _pack_from_bucket(bucket: _Bucket, yelt: YeltTable) -> EpPack:
    curve, by_region, by_peril, by_rp = _compute_portfolio_ep_splits(bucket.events, yelt)
    return EpPack(
        ep_curve=curve,
        ep_by_region=by_region,
        ep_by_peril=by_peril,
        ep_by_region_peril=by_rp,
        expected_loss=round(bucket.assumed_el - bucket.hedge_recovery, 4),
        premium=round(bucket.assumed_premium - bucket.hedge_premium, 4),
        expected_rip=round(bucket.assumed_rip - bucket.hedge_rip, 4),
        expected_profit=round(bucket.profit(), 4),
    )


def _point_at(points: list[PortfolioEpPoint], rp: float) -> PortfolioEpPoint | None:
    for pt in points:
        if abs(pt.return_period - rp) < 1e-6:
            return pt
    return None


def _deltas(with_pts: list[PortfolioEpPoint], without_pts: list[PortfolioEpPoint]) -> list[EpDeltaPoint]:
    without = {pt.return_period: pt for pt in without_pts}
    rows: list[EpDeltaPoint] = []
    for a in with_pts:
        b = without.get(a.return_period)
        if b is None:
            continue
        rows.append(
            EpDeltaPoint(
                return_period=a.return_period,
                probability=a.probability,
                oep_a=a.oep,
                oep_b=b.oep,
                delta_oep=round(a.oep - b.oep, 4),
                oep_tvar_a=a.oep_tvar,
                oep_tvar_b=b.oep_tvar,
                delta_oep_tvar=round(a.oep_tvar - b.oep_tvar, 4),
                aep_a=a.aep,
                aep_b=b.aep,
                delta_aep=round(a.aep - b.aep, 4),
                aep_tvar_a=a.aep_tvar,
                aep_tvar_b=b.aep_tvar,
                delta_aep_tvar=round(a.aep_tvar - b.aep_tvar, 4),
            )
        )
    return rows


def _aep_tvar_250(pack: EpPack) -> float:
    pt = _point_at(pack.ep_curve, 250.0)
    return float(pt.aep_tvar) if pt else 0.0


def _combine(left: _Bucket, right: _Bucket) -> _Bucket:
    events = np.add(left.events, right.events)
    return _Bucket(
        events=events,
        assumed_premium=left.assumed_premium + right.assumed_premium,
        assumed_el=left.assumed_el + right.assumed_el,
        assumed_rip=left.assumed_rip + right.assumed_rip,
        hedge_premium=left.hedge_premium + right.hedge_premium,
        hedge_recovery=left.hedge_recovery + right.hedge_recovery,
        hedge_rip=left.hedge_rip + right.hedge_rip,
        covers=[*left.covers, *right.covers],
    )


def _retro_pool(covers: list[tuple[set[str], float, bool]], subject_perils: set[str]) -> float:
    total = 0.0
    for perils, premium, portfolio_wide in covers:
        if portfolio_wide or (perils & subject_perils):
            total += premium
    return total


def _marginal(
    book: _Bucket,
    deal: _Bucket,
    yelt: YeltTable,
    *,
    deal_profit: float,
    extra_retro: float,
    retro_share: float,
) -> MarginalCase:
    combined = _combine(book, deal)
    with_pack = _pack_from_bucket(combined, yelt)
    without_pack = _pack_from_bucket(book, yelt)
    delta = with_pack.expected_profit - without_pack.expected_profit
    del combined
    return MarginalCase(
        without_profit=without_pack.expected_profit,
        with_profit=with_pack.expected_profit,
        delta_profit=round(delta, 4),
        return_improves=delta > 1e-6,
        hedge_premium=round(book.hedge_premium + deal.hedge_premium, 4),
        gross_premium_with=round(book.assumed_premium + deal.assumed_premium, 4),
        net_premium_with=round(
            book.assumed_premium + deal.assumed_premium - book.hedge_premium - deal.hedge_premium,
            4,
        ),
        extra_retro_premium=round(extra_retro, 4),
        extra_retro_is_drag=extra_retro > deal_profit + 1e-6,
        in_force_retro_share=round(retro_share, 4),
        in_force_retro_exceeds_profit=retro_share > deal_profit + 1e-6,
        ep_deltas=_deltas(with_pack.ep_curve, without_pack.ep_curve),
        with_book=with_pack,
        without_book=without_pack,
    )


def _eval_both(prog, yelt, industry_yelt, resolver, *, need_events: bool):
    return evaluate_programme_dag(
        prog,
        yelt,
        LineageRegistry(persist=False),
        views=list(_VIEWS),
        industry_yelt=industry_yelt,
        portfolio_unl_resolver=resolver,
        compute_metrics=False,
        need_events=need_events,
        need_rollup_events=not need_events,
    )


def _layer_nodes(prog: ProgrammeDeal):
    return [n for n in prog.graph.nodes if n.node_type in LAYER_NODE_TYPES]


def build_deal_analytics(
    *,
    subject: ProgrammeDeal,
    book: list[ProgrammeDeal],
    yelt: YeltTable,
    industry_yelt: YeltTable | None,
    all_programmes: dict[str, ProgrammeDeal],
    portfolio_unl_resolver: Callable | None,
) -> DealAnalyticsResponse:
    """Programme EP, with/without portfolio impact, and retro drag. One pass over the book."""
    n_events = len(yelt.losses)
    basis, basis_label = participation_basis(_status(subject), subject.estimated_signed_line)
    limitations = [
        "Curves are read from the existing year-event trials. The location table is not loaded.",
        SOLVER_BASIS_NOTE,
        "In-force retro deposit premium does not reprice when an assumed deal is inserted. "
        "Extra retro premium is that change in hedge premium. "
        "The in-force share is this deal's 1-in-250 aggregate tail as a fraction of the book, "
        "times retro premium already bought on the same perils. It is not a new cover.",
    ]
    subject_hedge = is_hedge_direction(subject.direction)
    subject_perils = set(subject.region_perils)

    # --- subject, both views, one evaluation ---
    _, subject_vecs = _eval_both(
        subject, yelt, industry_yelt, portfolio_unl_resolver, need_events=True
    )
    nodes_by_view: dict[str, list[NodeEp]] = {v.value: [] for v in _VIEWS}
    programme_full: dict[str, EpPack] = {}
    programme_line: dict[str, EpPack] = {}
    deal_full: dict[str, _Bucket] = {}
    deal_line: dict[str, _Bucket] = {}
    layer_profit: dict[str, dict[str, tuple[str, float, float]]] = {v.value: {} for v in _VIEWS}

    for view in _VIEWS:
        key = view.value
        ev_map = subject_vecs["events"][key]
        rip_map = subject_vecs["rip"][key]
        full_events = np.zeros(n_events, dtype=np.float64)
        line_events = np.zeros(n_events, dtype=np.float64)
        prem_full = prem_line = rip_full = rip_line = el_full = el_line = 0.0
        sign = -1.0 if subject_hedge else 1.0

        for node in subject.graph.nodes:
            kind = _kind(node.node_type)
            if kind is None or node.node_id not in ev_map:
                continue
            ev = ev_map[node.node_id]
            if len(ev) != n_events:
                continue
            if kind == "LAYER":
                placed = _placed_share(node, subject.signed_line)
                line_share = _layer_line_share(node, subject)
                if placed > 1e-8:
                    scale_full = 1.0 / placed
                else:
                    scale_full = 0.0
                    limitations.append(
                        f"{node.label} is placed at 0%, so its 100% loss cannot be scaled up from the saved stream."
                    )
                ev_full = ev * scale_full if scale_full != 1.0 else ev
                ev_line = ev_full * line_share
                rip_vec = rip_map.get(node.node_id)
                rip_at_placed = float(np.mean(rip_vec)) if rip_vec is not None and len(rip_vec) else 0.0
                rip_1x = rip_at_placed * scale_full
                el_1x = float(np.sum(ev_full)) / yelt.num_trials
                prem_1x = _premium_1x(node)
                p_full = (el_1x - prem_1x - rip_1x) if subject_hedge else (prem_1x + rip_1x - el_1x)
                p_line = p_full * line_share
                el_at_line = el_1x * line_share
                layer_profit[key][node.node_id] = (node.label, p_full, p_line)
                if sign < 0:
                    np.subtract(full_events, ev_full, out=full_events)
                    np.subtract(line_events, ev_line, out=line_events)
                else:
                    np.add(full_events, ev_full, out=full_events)
                    np.add(line_events, ev_line, out=line_events)
                prem_full += prem_1x
                prem_line += prem_1x * line_share
                rip_full += rip_1x
                rip_line += rip_1x * line_share
                el_full += el_1x
                el_line += el_at_line
                node_note = "This layer at 100% of its limit, and at the line held on the deal."
                node_full = _pack_from_events(
                    ev_full * sign, yelt, premium=prem_1x, rip=rip_1x, el=el_1x, is_hedge=subject_hedge
                )
                node_line = _pack_from_events(
                    ev_line * sign,
                    yelt,
                    premium=prem_1x * line_share,
                    rip=rip_1x * line_share,
                    el=el_at_line,
                    is_hedge=subject_hedge,
                )
                del ev_full, ev_line
            else:
                line_share = _programme_line_share(subject)
                ev_line = ev * line_share
                el_stream = float(np.sum(ev)) / yelt.num_trials
                node_note = (
                    "Rolled-up stream out of this source."
                    if kind == "SOURCE"
                    else "What comes out of this filter. The line multiplies that stream by the deal line."
                )
                node_full = _pack_from_events(ev, yelt, premium=0.0, rip=0.0, el=el_stream, is_hedge=False)
                node_line = _pack_from_events(
                    ev_line, yelt, premium=0.0, rip=0.0, el=el_stream * line_share, is_hedge=False
                )
                del ev_line
            nodes_by_view[key].append(
                NodeEp(
                    node_id=node.node_id,
                    node_label=node.label,
                    node_type=node.node_type.value,
                    kind=kind,
                    note=node_note,
                    full=node_full,
                    line=node_line,
                )
            )

        programme_full[key] = _pack_from_events(
            full_events, yelt, premium=prem_full, rip=rip_full, el=el_full, is_hedge=subject_hedge
        )
        programme_line[key] = _pack_from_events(
            line_events, yelt, premium=prem_line, rip=rip_line, el=el_line, is_hedge=subject_hedge
        )
        full_bucket = _empty_bucket(n_events)
        line_bucket = _empty_bucket(n_events)
        full_bucket.events = full_events
        line_bucket.events = line_events
        if subject_hedge:
            full_bucket.hedge_premium = prem_full
            full_bucket.hedge_recovery = el_full
            full_bucket.hedge_rip = rip_full
            line_bucket.hedge_premium = prem_line
            line_bucket.hedge_recovery = el_line
            line_bucket.hedge_rip = rip_line
        else:
            full_bucket.assumed_premium = prem_full
            full_bucket.assumed_el = el_full
            full_bucket.assumed_rip = rip_full
            line_bucket.assumed_premium = prem_line
            line_bucket.assumed_el = el_line
            line_bucket.assumed_rip = rip_line
        deal_full[key] = full_bucket
        deal_line[key] = line_bucket

    del subject_vecs

    # --- rest of the book, one evaluation per programme, both views ---
    books: dict[str, dict[str, _Bucket]] = {
        key: {
            "current_gross": _empty_bucket(n_events),
            "current_hedge": _empty_bucket(n_events),
            "planned_gross": _empty_bucket(n_events),
            "planned_hedge": _empty_bucket(n_events),
        }
        for key in (v.value for v in _VIEWS)
    }

    for prog in book:
        if prog.programme_id == subject.programme_id:
            continue
        status = _status(prog)
        if status in _DEAD:
            continue
        hedge = is_hedge_direction(prog.direction)
        bound = status in _BOUND
        if not bound:
            prog = _retarget(prog, lambda node, p=prog: _layer_line_share(node, p))
        _, vecs = _eval_both(prog, yelt, industry_yelt, portfolio_unl_resolver, need_events=False)
        portfolio_wide = hedge and not is_ilw_programme(prog.structure, prog.instrument)
        perils = set(prog.region_perils)
        for view in _VIEWS:
            key = view.value
            ann = vecs["annual"][key]
            rip = vecs["rip"][key]
            ev_map = vecs["events"][key]
            entries = extract_rollup_layers(
                [prog],
                {prog.programme_id: ann},
                {prog.programme_id: rip},
                all_programmes=all_programmes,
                include_1x=False,
                include_rip_vecs=False,
                consume_maps=True,
            )
            slot = ("current_hedge" if bound else "planned_hedge") if hedge else (
                "current_gross" if bound else "planned_gross"
            )
            bucket = books[key][slot]
            before_premium = bucket.hedge_premium
            for entry in entries:
                # The subject is added once, at 100% or at its line. A pricing
                # link on another graph must not also roll that same layer in.
                if entry.programme_id == subject.programme_id:
                    continue
                _accumulate_entry(bucket, entry, ev_map)
            if hedge:
                added = bucket.hedge_premium - before_premium
                if abs(added) > 1e-9:
                    bucket.covers.append((perils, added, portfolio_wide))
            ev_map.clear()
            del entries
        del vecs

    views_out: dict[str, ViewAnalytics] = {}
    for view in _VIEWS:
        key = view.value
        slots = books[key]
        current_gross = slots["current_gross"]
        current_net = _combine(current_gross, slots["current_hedge"])
        planned_gross = _combine(current_gross, slots["planned_gross"])
        planned_net = _combine(planned_gross, _combine(slots["current_hedge"], slots["planned_hedge"]))
        pool_current = _retro_pool(slots["current_hedge"].covers, subject_perils)
        pool_planned = _retro_pool(
            [*slots["current_hedge"].covers, *slots["planned_hedge"].covers],
            subject_perils,
        )

        def _with_retro(case: MarginalCase, alloc: float, profit: float, extra: float) -> MarginalCase:
            return case.model_copy(
                update={
                    "extra_retro_premium": round(extra, 4),
                    "extra_retro_is_drag": extra > profit + 1e-6,
                    "in_force_retro_share": round(alloc, 4),
                    "in_force_retro_exceeds_profit": alloc > profit + 1e-6,
                }
            )

        def _alloc(case: MarginalCase, prog_pack: EpPack, pool: float) -> float:
            book_tvar = _aep_tvar_250(case.with_book)
            prog_tvar = _aep_tvar_250(prog_pack)
            if book_tvar <= 1e-9:
                return 0.0
            return min(1.0, prog_tvar / book_tvar) * pool

        def _horizon(gross: _Bucket, net: _Bucket, pool: float) -> HorizonMarginal:
            full = deal_full[key]
            line = deal_line[key]
            prog_full = programme_full[key]
            prog_line = programme_line[key]
            extra_full = full.hedge_premium
            extra_line = line.hedge_premium
            gross_full = _marginal(gross, full, yelt, deal_profit=prog_full.expected_profit, extra_retro=0.0, retro_share=0.0)
            gross_line = _marginal(gross, line, yelt, deal_profit=prog_line.expected_profit, extra_retro=0.0, retro_share=0.0)
            alloc_full = _alloc(gross_full, prog_full, pool)
            alloc_line = _alloc(gross_line, prog_line, pool)
            node_by_id = {n.node_id: n for n in nodes_by_view[key] if n.kind == "LAYER"}
            weight_rows: list[tuple[str, str, float, float, float, float]] = []
            sum_full = 0.0
            sum_line = 0.0
            for layer_id, (label, p_full, p_line) in layer_profit[key].items():
                node = node_by_id.get(layer_id)
                tv_full = _aep_tvar_250(node.full) if node else 0.0
                tv_line = _aep_tvar_250(node.line) if node else 0.0
                weight_rows.append((layer_id, label, p_full, p_line, tv_full, tv_line))
                sum_full += tv_full
                sum_line += tv_line
            rows: list[LayerDragRow] = []
            n_layers = max(len(weight_rows), 1)
            for layer_id, label, p_full, p_line, tv_full, tv_line in weight_rows:
                w_full = (tv_full / sum_full) if sum_full > 1e-12 else 1.0 / n_layers
                w_line = (tv_line / sum_line) if sum_line > 1e-12 else 1.0 / n_layers
                retro_full = w_full * alloc_full
                retro_line = w_line * alloc_line
                rows.append(
                    LayerDragRow(
                        layer_id=layer_id,
                        layer_name=label,
                        profit_full=round(p_full, 4),
                        profit_line=round(p_line, 4),
                        in_force_retro_full=round(retro_full, 4),
                        in_force_retro_line=round(retro_line, 4),
                        retro_exceeds_profit_full=retro_full > p_full + 1e-6,
                        retro_exceeds_profit_line=retro_line > p_line + 1e-6,
                    )
                )
            return HorizonMarginal(
                retro_pool=round(pool, 4),
                layers=rows,
                gross_full=_with_retro(gross_full, alloc_full, prog_full.expected_profit, extra_full),
                gross_line=_with_retro(gross_line, alloc_line, prog_line.expected_profit, extra_line),
                net_full=_with_retro(
                    _marginal(net, full, yelt, deal_profit=prog_full.expected_profit, extra_retro=0.0, retro_share=0.0),
                    alloc_full,
                    prog_full.expected_profit,
                    extra_full,
                ),
                net_line=_with_retro(
                    _marginal(net, line, yelt, deal_profit=prog_line.expected_profit, extra_retro=0.0, retro_share=0.0),
                    alloc_line,
                    prog_line.expected_profit,
                    extra_line,
                ),
            )

        views_out[key] = ViewAnalytics(
            programme_full=programme_full[key],
            programme_line=programme_line[key],
            nodes=nodes_by_view[key],
            current=_horizon(current_gross, current_net, pool_current),
            planned=_horizon(planned_gross, planned_net, pool_planned),
        )
        del current_net, planned_gross, planned_net

    for slots in books.values():
        for bucket in slots.values():
            del bucket.events
    for bucket in (*deal_full.values(), *deal_line.values()):
        del bucket.events

    # The horizon builder above recomputes book EP more than once. That is the
    # same exceedance routine, on aggregates already in memory, not a new model.
    return DealAnalyticsResponse(
        programme_id=subject.programme_id,
        currency=subject.currency or yelt.currency,
        status=_status(subject),
        written_line=float(subject.written_line),
        signed_line=float(subject.signed_line),
        estimated_signed_line=subject.estimated_signed_line,
        line_basis=basis,
        line_basis_label=basis_label,
        solver_basis=SOLVER_BASIS,
        solver_note=SOLVER_BASIS_NOTE,
        limitations=list(dict.fromkeys(limitations)),
        views=views_out,
    )


def tail_basis_view(
    *,
    programmes: dict[str, ProgrammeDeal],
    yelt: YeltTable,
    industry_yelt: YeltTable | None,
    portfolio_unl_resolver: Callable | None,
    shares: dict[tuple[str, str], float],
    include_in_force_hedges: bool,
    view: ViewOfRisk,
) -> TailBasisView:
    """EP curve of one solved share vector. The solver's matrix is not rebuilt."""
    clones = {pid: prog.model_copy(deep=True) for pid, prog in programmes.items()}
    touched: set[str] = set()
    for (pid, lid), share in shares.items():
        prog = clones.get(pid)
        if prog is None:
            continue
        touched.add(pid)
        for node in prog.graph.nodes:
            if node.node_id == lid and node.node_type in LAYER_NODE_TYPES:
                _set_placed(node, share)
    if include_in_force_hedges:
        for prog in clones.values():
            if is_hedge_direction(prog.direction) and _status(prog) in _BOUND:
                touched.add(prog.programme_id)
    # Also evaluate a programme whose pricing output feeds a touched layer.
    for prog in clones.values():
        for node in prog.graph.nodes:
            if node.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(node.params.get("contractId") or "").strip()
            if cid in touched:
                touched.add(prog.programme_id)

    bucket = _empty_bucket(len(yelt.losses))
    for pid in touched:
        prog = clones[pid]
        _, vecs = evaluate_programme_dag(
            prog,
            yelt,
            LineageRegistry(persist=False),
            views=[view],
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            compute_metrics=False,
            need_events=False,
            need_rollup_events=True,
        )
        key = view.value
        entries = extract_rollup_layers(
            [prog],
            {pid: vecs["annual"][key]},
            {pid: vecs["rip"][key]},
            all_programmes=clones,
            include_1x=False,
            include_rip_vecs=False,
            consume_maps=True,
        )
        ev_map = vecs["events"][key]
        for entry in entries:
            _accumulate_entry(bucket, entry, ev_map)
        ev_map.clear()
        del vecs, entries

    pack = _pack_from_bucket(bucket, yelt)
    del bucket.events
    return TailBasisView(
        solver_basis=SOLVER_BASIS,
        note=SOLVER_BASIS_NOTE,
        currency=yelt.currency,
        ep_curve=pack.ep_curve,
        expected_profit=pack.expected_profit,
        expected_loss=pack.expected_loss,
        premium=pack.premium,
    )
