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

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import roaring_lion_engine as rle

from app.engine.experience_blend import (
    active_experience_mix,
    economics_expected_rip,
    economics_from_candidates,
    rollup_mix_keys,
    view_economics_el,
)
from app.engine.pricing_link import (
    LAYER_NODE_TYPES,
    _layer_limit_1x,
    _layer_share_and_premium,
    _node_brokerage_pct,
    book_participation,
    deployed_capital_m,
    extract_rollup_layers,
    graph_uses_explicit_pricing_links,
    link_catalog_for_programmes,
    node_rip_cap_terms,
)
from app.engine.sim_generator import YeltTable, rp_keys_for
from app.engine.snapshot_table import add_to_snapshot, event_table
from app.engine.slice_runner import (
    _compute_portfolio_ep_splits,
    _fx_manifest_entries,
    _resolve_prog_yelt,
    book_filter_error,
    evaluate_programme_dag,
    evaluate_programmes_batch_rust,
)
from app.models.deal_analytics import (
    DealAnalyticsResponse,
    EpPack,
    HorizonMarginal,
    LayerDragRow,
    MarginalCase,
    NodeEp,
    PortfolioRoc,
    RetroCoverRow,
    RocReading,
    RocSeries,
    TailBasisView,
    ViewAnalytics,
)
from app.models.domain import EpDeltaPoint, PortfolioEpPoint, ProgrammeDeal
from app.models.enums import NodeType, ViewOfRisk, is_hedge_direction
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.currency import CurrencyError
from app.services.loss_files import RegionFilterError
from app.services.our_share import layer_share, programme_our_amount, state_layer_line
from app.services.portfolio_snapshot import (
    is_ilw_programme,
    is_unl_retro_hedge,
    programme_in_rollup_scope,
    programme_scope_contributions,
    resolved_retro_eligible,
    scope_excluding_programme,
    scope_from_params,
)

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

    Kept for callers that only have a status and an estimate. Nothing in this module
    prices from it: the line of a real deal comes from `our_share.layer_share`, which
    also knows a signed line typed on a quote.
    """
    if status in _BOUND:
        return "SIGNED", "Signed line"
    if estimated_signed_line is not None:
        return "ESTIMATED_SIGNED", "Estimated signed line"
    return "WRITTEN", "Written line"


def _layer_line_share(node, prog: ProgrammeDeal) -> float:
    """Our line on a layer: the one share rule every other screen uses."""
    return float(book_participation(node, prog)[0])


def _programme_line_share(prog: ProgrammeDeal) -> float:
    share, _basis, _label = layer_share(prog, None)
    return float(share or 0.0)


def _retarget(prog: ProgrammeDeal, share_of, *, include_towers: bool = False) -> ProgrammeDeal:
    clone = prog.model_copy(deep=True)
    for node in clone.graph.nodes:
        if node.node_type in LAYER_NODE_TYPES:
            if node.node_type == NodeType.CASCADING_TOWER and not include_towers:
                continue  # the kernel gives each tranche its own line
            state_layer_line(node, float(share_of(node)))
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
    assumed_brokerage: float = 0.0
    assumed_el: float = 0.0
    assumed_rip: float = 0.0
    hedge_premium: float = 0.0
    hedge_recovery: float = 0.0
    hedge_rip: float = 0.0
    covers: list[tuple[set[str], float, bool]] = field(default_factory=list)
    extra_chunks: list[tuple[np.ndarray, ...]] = field(default_factory=list)
    deployed_collateral: float = 0.0
    collateral_tracked: bool = False

    def profit(self) -> float:
        assumed = self.assumed_premium - self.assumed_brokerage + self.assumed_rip - self.assumed_el
        hedge = self.hedge_recovery - self.hedge_premium - self.hedge_rip
        return assumed + hedge


def _empty_bucket(n_events: int) -> _Bucket:
    return _Bucket(events=np.zeros(n_events, dtype=np.float64))


# One shared key list for each book key list: the book's keys first, then every key a
# deal's own loss table (or a retro programme's region list) adds, in the order first
# seen. An id from this list names the same region-peril in every bucket, event chunk
# and retro cover, so a deal priced on a state-level table keeps its own keys next to a
# house-keyed book. The list only grows, so an id never changes its meaning.
_UNION_LOCK = threading.Lock()
_UNION_SPACES: dict[tuple[str, ...], tuple[list[str], dict[str, int]]] = {}


def _union_space(base_yelt: YeltTable | None) -> tuple[list[str], dict[str, int]]:
    base = rp_keys_for(base_yelt)
    sig = tuple(base)
    with _UNION_LOCK:
        space = _UNION_SPACES.get(sig)
        if space is None:
            index: dict[str, int] = {}
            for idx, key in enumerate(base):
                index.setdefault(str(key).strip().upper(), idx)
            space = (list(base), index)
            _UNION_SPACES[sig] = space
    return space


def _union_ids(base_yelt: YeltTable | None, names: list[str]) -> np.ndarray:
    """Id of each name in the shared key list. A name not seen before gets a new id."""
    keys, index = _union_space(base_yelt)
    out = np.empty(len(names), dtype=np.int32)
    with _UNION_LOCK:
        for pos, name in enumerate(names):
            norm = str(name).strip().upper()
            idx = index.get(norm)
            if idx is None:
                idx = len(keys)
                keys.append(str(name).strip())
                index[norm] = idx
            out[pos] = idx
    return out


def _union_keys(base_yelt: YeltTable | None) -> list[str] | None:
    """The shared key list, or None when no deal has added a key to the book's own list."""
    keys, _ = _union_space(base_yelt)
    with _UNION_LOCK:
        if len(keys) == len(rp_keys_for(base_yelt)):
            return None
        return list(keys)


def _rows_in_union(prog_yelt: YeltTable, base_yelt: YeltTable | None, rows: np.ndarray) -> np.ndarray:
    """Region-peril id of the chosen rows of a deal's own table, in the shared key list."""
    raw = prog_yelt.rp_ids[rows]
    prog_keys = rp_keys_for(prog_yelt)
    if prog_keys == rp_keys_for(base_yelt):
        return raw
    lut = _union_ids(base_yelt, prog_keys)
    safe = np.clip(raw, 0, max(len(lut) - 1, 0))
    return np.where((raw >= 0) & (raw < len(lut)), lut[safe], -1).astype(np.int32)


def _accumulate_entry(
    bucket: _Bucket,
    entry,
    ev_map: dict[str, np.ndarray],
    prog_yelt: YeltTable | None = None,
    base_yelt: YeltTable | None = None,
    *,
    view: str = ViewOfRisk.UNADJUSTED.value,
    active_vendor: Any = None,
) -> None:
    ev_nid = getattr(entry, "event_node_id", None)
    if ev_nid and ev_nid in ev_map:
        mult = (-1.0 if entry.is_hedge else 1.0) * float(getattr(entry, "event_scale", 1.0))
        ev = ev_map[ev_nid]
        if abs(mult) > 1e-12:
            same_stream = (prog_yelt is None or base_yelt is None or prog_yelt is base_yelt) and len(ev) == len(bucket.events)
            if same_stream:
                if abs(mult - 1.0) < 1e-12:
                    np.add(bucket.events, ev, out=bucket.events)
                elif abs(mult + 1.0) < 1e-12:
                    np.subtract(bucket.events, ev, out=bucket.events)
                else:
                    np.add(bucket.events, ev * mult, out=bucket.events)
            elif prog_yelt is not None and len(ev) == len(prog_yelt.trial_ids):
                nz = np.flatnonzero(np.abs(ev) > 1e-12)
                if nz.size > 0:
                    # A key the book does not have keeps its own id in the shared key
                    # list. It is not dropped and not filed under a book key.
                    if base_yelt is not None:
                        chunk_rps = _rows_in_union(prog_yelt, base_yelt, nz)
                    else:
                        chunk_rps = prog_yelt.rp_ids[nz]
                    bucket.extra_chunks.append(
                        (
                            np.ascontiguousarray(ev[nz] * mult, dtype=np.float64),
                            prog_yelt.trial_ids[nz],
                            prog_yelt.event_ids[nz],
                            chunk_rps,
                            prog_yelt.day_of_year[nz],
                        )
                    )
    model_el = float(np.mean(entry.loss_vec)) if len(entry.loss_vec) else 0.0
    raw_rip = float(entry.expected_rip)
    eff_el = model_el
    eff_rip = raw_rip
    if view == ViewOfRisk.ADJUSTED.value and not entry.is_hedge and float(entry.signed_line or 0.0) > 1e-12:
        # Apply saved Experience Mixes on book deals too so Deal Analytics agrees with Rollup & Optimizer (H-11.1).
        eff_el = economics_from_candidates(
            rollup_mix_keys(entry, getattr(entry, "source_programme_id", None) or entry.programme_id),
            model_el,
            float(entry.signed_line),
            active_vendor=active_vendor,
            rates={entry.programme_id: float(getattr(entry, "owner_mix_rate", 1.0) or 1.0)},
        )
        max_rip_1x = getattr(entry, "max_rip_1x", None)
        max_rip_line = None if max_rip_1x is None else float(max_rip_1x) * float(entry.signed_line)
        eff_rip = economics_expected_rip(
            raw_rip,
            model_el,
            eff_el,
            max_rip=max_rip_line,
            rip_rate_per_loss=float(getattr(entry, "rip_rate_per_loss", 0.0) or 0.0),
            view=view,
            is_hedge=False,
        )
    if entry.is_hedge:
        bucket.hedge_premium += float(entry.premium)
        bucket.hedge_recovery += eff_el
        bucket.hedge_rip += eff_rip
    else:
        prem = float(entry.premium)
        brok_pct = float(getattr(entry, "brokerage_pct", 0.0) or 0.0)
        bucket.assumed_premium += prem
        bucket.assumed_brokerage += prem * brok_pct
        bucket.assumed_el += eff_el
        bucket.assumed_rip += eff_rip
    _track_entry_collateral(bucket, entry)


def _track_entry_collateral(bucket: _Bucket, entry) -> None:
    """Deployed collateral already defined for a rollup layer. A missing limit stays unknown."""
    limit = float(getattr(entry, "limit", 0.0) or 0.0)
    premium = float(getattr(entry, "premium", 0.0) or 0.0)
    if bool(getattr(entry, "is_hedge", False)):
        if premium > 1e-12:
            bucket.deployed_collateral += deployed_capital_m(limit, premium, is_hedge=True)
            bucket.collateral_tracked = True
        return
    if limit > 1e-9:
        bucket.deployed_collateral += deployed_capital_m(limit, premium, is_hedge=False)
        bucket.collateral_tracked = True


def _pack_from_events(
    events: np.ndarray,
    yelt: YeltTable,
    *,
    premium: float,
    rip: float,
    el: float,
    is_hedge: bool,
    brokerage: float = 0.0,
) -> EpPack:
    curve, by_region, by_peril, by_rp = _compute_portfolio_ep_splits(events, yelt)
    if is_hedge:
        profit = el - premium - rip
    else:
        profit = premium - brokerage + rip - el
    return EpPack(
        ep_curve=curve,
        ep_by_region=by_region,
        ep_by_peril=by_peril,
        ep_by_region_peril=by_rp,
        expected_loss=round(el, 4),
        premium=round(premium, 4),
        brokerage=0.0 if is_hedge else round(brokerage, 4),
        expected_rip=round(rip, 4),
        expected_profit=round(profit, 4),
    )


def _pack_from_bucket(bucket: _Bucket, yelt: YeltTable) -> EpPack:
    curve, by_region, by_peril, by_rp = _compute_portfolio_ep_splits(
        bucket.events,
        yelt,
        extra_event_chunks=bucket.extra_chunks or None,
        # Chunk ids can point past the book's own keys, at keys a deal's table added.
        rp_keys=_union_keys(yelt) if bucket.extra_chunks else None,
    )
    return EpPack(
        ep_curve=curve,
        ep_by_region=by_region,
        ep_by_peril=by_peril,
        ep_by_region_peril=by_rp,
        expected_loss=round(bucket.assumed_el - bucket.hedge_recovery, 4),
        premium=round(bucket.assumed_premium - bucket.hedge_premium, 4),
        brokerage=round(bucket.assumed_brokerage, 4),
        expected_rip=round(bucket.assumed_rip - bucket.hedge_rip, 4),
        expected_profit=round(bucket.profit(), 4),
    )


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


def _combine(left: _Bucket, right: _Bucket) -> _Bucket:
    events = np.add(left.events, right.events)
    return _Bucket(
        events=events,
        assumed_premium=left.assumed_premium + right.assumed_premium,
        assumed_brokerage=left.assumed_brokerage + right.assumed_brokerage,
        assumed_el=left.assumed_el + right.assumed_el,
        assumed_rip=left.assumed_rip + right.assumed_rip,
        hedge_premium=left.hedge_premium + right.hedge_premium,
        hedge_recovery=left.hedge_recovery + right.hedge_recovery,
        hedge_rip=left.hedge_rip + right.hedge_rip,
        covers=[*left.covers, *right.covers],
        extra_chunks=[*left.extra_chunks, *right.extra_chunks],
        deployed_collateral=left.deployed_collateral + right.deployed_collateral,
        collateral_tracked=left.collateral_tracked or right.collateral_tracked,
    )


_ROC_EPS = 1e-6


def roc_reading(
    return_period: float,
    without_capital: float | None,
    with_capital: float | None,
    without_profit: float,
    with_profit: float,
) -> RocReading:
    """RoC in percent, and the change in that percent as basis points.

    Marginal RoC is undefined when capital does not increase. A negative change
    is a diversifying or hedging deal, not a negative return to display.
    """
    if without_capital is None or with_capital is None:
        delta_capital = None
    else:
        delta_capital = round(with_capital - without_capital, 4)
    without_roc = _roc_pct(without_profit, without_capital)
    with_roc = _roc_pct(with_profit, with_capital)
    if without_roc is None or with_roc is None:
        delta_bps = None
    else:
        delta_bps = round((with_roc - without_roc) * 100.0, 2)
    reducing = delta_capital is not None and delta_capital < -_ROC_EPS
    if delta_capital is None or delta_capital <= _ROC_EPS:
        marginal = None
    else:
        marginal = round((with_profit - without_profit) / delta_capital * 100.0, 4)
    return RocReading(
        return_period=return_period,
        without_capital=None if without_capital is None else round(without_capital, 4),
        with_capital=None if with_capital is None else round(with_capital, 4),
        delta_capital=delta_capital,
        without_roc_pct=without_roc,
        with_roc_pct=with_roc,
        delta_bps=delta_bps,
        marginal_roc_pct=marginal,
        capital_reducing=reducing,
    )


def _roc_pct(profit: float, capital: float | None) -> float | None:
    if capital is None or capital <= _ROC_EPS:
        return None
    return round((profit / capital) * 100.0, 4)


def _tail_capital(point, tail: str, basis: str, profit: float) -> float:
    if tail == "OEP":
        var, tvar = point.oep, point.oep_tvar
    else:
        var, tvar = point.aep, point.aep_tvar
    if basis == "VAR":
        return float(var)
    if basis == "ECONOMIC":
        return float(tvar) - profit
    return float(tvar)


def _matched_curve(with_pack: EpPack, without_pack: EpPack):
    without = {pt.return_period: pt for pt in without_pack.ep_curve}
    rows = []
    for point in with_pack.ep_curve:
        other = without.get(point.return_period)
        if other is None:
            continue
        rows.append((point, other))
    return rows


def _bucket_active(bucket: _Bucket) -> bool:
    return (
        abs(bucket.assumed_premium)
        + abs(bucket.assumed_el)
        + abs(bucket.assumed_rip)
        + abs(bucket.hedge_premium)
        + abs(bucket.hedge_recovery)
        + abs(bucket.hedge_rip)
    ) > 1e-9


def _side_collateral(bucket: _Bucket) -> float | None:
    if _bucket_active(bucket) and not bucket.collateral_tracked:
        return None
    if not bucket.collateral_tracked:
        return 0.0
    return round(bucket.deployed_collateral, 4)


def _pair_collateral(book: _Bucket, deal: _Bucket) -> tuple[float | None, float | None]:
    without = _side_collateral(book)
    if _bucket_active(deal) and not deal.collateral_tracked:
        return without, None
    if without is None:
        return None, None
    extra = deal.deployed_collateral if deal.collateral_tracked else 0.0
    return without, round(without + extra, 4)


def build_portfolio_roc(
    without_pack: EpPack,
    with_pack: EpPack,
    *,
    without_collateral: float | None,
    with_collateral: float | None,
) -> PortfolioRoc:
    """Profit over VaR, TVaR, economic capital, and real deployed collateral."""
    without_profit = float(without_pack.expected_profit)
    with_profit = float(with_pack.expected_profit)
    matched = _matched_curve(with_pack, without_pack)
    series: list[RocSeries] = []
    for tail in ("AEP", "OEP"):
        for basis in ("TVAR", "VAR", "ECONOMIC"):
            series.append(
                RocSeries(
                    basis=basis,
                    tail=tail,
                    points=[
                        roc_reading(
                            with_pt.return_period,
                            _tail_capital(without_pt, tail, basis, without_profit),
                            _tail_capital(with_pt, tail, basis, with_profit),
                            without_profit,
                            with_profit,
                        )
                        for with_pt, without_pt in matched
                    ],
                )
            )
    available = (
        without_collateral is not None
        and with_collateral is not None
        and (without_collateral > 1e-6 or with_collateral > 1e-6)
    )
    if available:
        series.append(
            RocSeries(
                basis="COLLATERAL",
                tail="BOOK",
                points=[
                    roc_reading(
                        with_pt.return_period,
                        without_collateral,
                        with_collateral,
                        without_profit,
                        with_profit,
                    )
                    for with_pt, _without_pt in matched
                ],
            )
        )
    return PortfolioRoc(
        without_expected_profit=without_profit,
        with_expected_profit=with_profit,
        delta_expected_profit=round(with_profit - without_profit, 4),
        without_collateral=without_collateral,
        with_collateral=with_collateral,
        collateral_available=available,
        series=series,
    )


def _negate_bucket(bucket: _Bucket) -> _Bucket:
    return _Bucket(
        events=np.negative(bucket.events),
        assumed_premium=-bucket.assumed_premium,
        assumed_brokerage=-bucket.assumed_brokerage,
        assumed_el=-bucket.assumed_el,
        assumed_rip=-bucket.assumed_rip,
        hedge_premium=-bucket.hedge_premium,
        hedge_recovery=-bucket.hedge_recovery,
        hedge_rip=-bucket.hedge_rip,
        extra_chunks=[(np.negative(chunk[0]), *chunk[1:]) for chunk in bucket.extra_chunks],
        deployed_collateral=0.0,
        collateral_tracked=False,
    )


def _recovery_delta(new: _Bucket, old: _Bucket) -> _Bucket:
    """Extra in-place retro recovery and reinstatement premium. Deposit premium does not change."""
    delta = _combine(new, _negate_bucket(old))
    delta.assumed_premium = 0.0
    delta.assumed_brokerage = 0.0
    delta.assumed_el = 0.0
    delta.assumed_rip = 0.0
    delta.hedge_premium = 0.0
    delta.deployed_collateral = 0.0
    delta.collateral_tracked = False
    return delta


def _merge_buckets(parts: list[_Bucket]) -> _Bucket | None:
    if not parts:
        return None
    acc = parts[0]
    for extra in parts[1:]:
        acc = _combine(acc, extra)
    return acc


def _marginal(book: _Bucket, deal: _Bucket, yelt: YeltTable, uplift: _Bucket | None = None) -> MarginalCase:
    combined = _combine(book, deal)
    if uplift is not None:
        combined = _combine(combined, uplift)
    with_pack = _pack_from_bucket(combined, yelt)
    without_pack = _pack_from_bucket(book, yelt)
    delta = with_pack.expected_profit - without_pack.expected_profit
    without_collateral, with_collateral = _pair_collateral(book, deal)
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
        ep_deltas=_deltas(with_pack.ep_curve, without_pack.ep_curve),
        with_book=with_pack,
        without_book=without_pack,
        portfolio_roc=build_portfolio_roc(
            without_pack,
            with_pack,
            without_collateral=without_collateral,
            with_collateral=with_collateral,
        ),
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



def _direction_value(prog: ProgrammeDeal) -> str:
    direction = prog.direction
    return direction.value if hasattr(direction, "value") else str(direction)


def _num(raw, default: float = 0.0) -> float:
    if raw in (None, ""):
        return default
    return float(raw)


def _num_or_none(raw) -> float | None:
    if raw in (None, ""):
        return None
    return float(raw)


def _analytics_link_programmes(subject: ProgrammeDeal, programmes: list[ProgrammeDeal]) -> list[ProgrammeDeal]:
    """Keep the subject and every deal that is not declined, NTU or expired.

    A bound or planned subject must not pick up an expired prior-year layer through
    a Pricing Output link. An expired subject still prices its own layers.
    """
    kept: list[ProgrammeDeal] = []
    seen: set[str] = set()
    for prog in programmes:
        if prog.programme_id in seen:
            continue
        if prog.programme_id != subject.programme_id and _status(prog) in _DEAD:
            continue
        kept.append(prog)
        seen.add(prog.programme_id)
    if subject.programme_id not in seen:
        kept.append(subject)
    return kept


def _pricing_claims(programmes: list[ProgrammeDeal]) -> dict[tuple[str, str], str]:
    """Map (target programme, layer) to the programme whose pricing output owns it."""
    catalog = {prog.programme_id: prog for prog in programmes}
    claims: dict[tuple[str, str], str] = {}
    for prog in programmes:
        if not graph_uses_explicit_pricing_links(prog.graph):
            continue
        for node in prog.graph.nodes:
            if node.node_type != NodeType.PRICING_OUTPUT:
                continue
            target = catalog.get(str(node.params.get("contractId") or "").strip())
            if target is None:
                continue
            layers = [n for n in target.graph.nodes if n.node_type in LAYER_NODE_TYPES]
            if not layers:
                continue
            wanted = str(node.params.get("layerNodeId") or node.params.get("layerId") or "").strip()
            layer = next((n for n in layers if n.node_id == wanted), layers[0])
            claims.setdefault((target.programme_id, layer.node_id), prog.programme_id)
    return claims


def _owned_entries(entries, prog: ProgrammeDeal, claims: dict[tuple[str, str], str], *, exclude_source: str | None):
    """Keep the one rollup copy that belongs to this programme.

    A layer priced from another programme is counted on that source programme,
    under the source programme's status and direction. The subject's own rollup
    is carried by the deal, so the book walk leaves it out.
    """
    kept = []
    for entry in entries:
        owner = claims.get((entry.programme_id, entry.layer_id))
        source = owner if owner is not None else prog.programme_id
        if source != prog.programme_id:
            continue
        if exclude_source is not None and source == exclude_source:
            continue
        if owner is not None:
            entry.is_hedge = is_hedge_direction(prog.direction)
            entry.direction = _direction_value(prog)
            entry.status = _status(prog)
        kept.append(entry)
    return kept


def _rollup_for(
    prog,
    ann,
    rip,
    all_programmes,
    claims,
    *,
    exclude_source: str | None,
    book_fx: tuple[str, dict[str, str]] | None = None,
):
    """Rollup layers of one programme.

    `book_fx` is `(currency to state them in, programme id -> programme currency)`. With it,
    layers of a programme in another currency are converted at the plan rate before use.
    """
    catalog = link_catalog_for_programmes(
        _analytics_link_programmes(prog, list((all_programmes or {}).values()) or [prog]),
        all_programmes,
    )
    entries = extract_rollup_layers(
        [prog],
        {prog.programme_id: ann},
        {prog.programme_id: rip},
        all_programmes=catalog,
        include_1x=True,
        include_placed=True,
        include_rip_vecs=False,
        consume_maps=True,
        kernel_maps=True,
    )
    if book_fx is not None:
        from app.services.currency import convert_rollup_entries

        convert_rollup_entries(entries, book_fx[1], book_fx[0])
    return _owned_entries(entries, prog, claims, exclude_source=exclude_source)


def _full_events(entry, ev_map: dict[str, np.ndarray], n_events: int) -> np.ndarray | None:
    """100% event stream. None when the placed share cannot be scaled up."""
    node_id = getattr(entry, "event_node_id", None)
    if not node_id or node_id not in ev_map:
        return None
    raw = ev_map[node_id]
    if len(raw) != n_events:
        return None
    scale_1x = getattr(entry, "event_scale_1x", None)
    if scale_1x is not None:
        s1x = float(scale_1x)
        if s1x <= 1e-12:
            return None
        return raw if abs(s1x - 1.0) < 1e-12 else raw * s1x
    share = float(entry.signed_line)
    scale = float(getattr(entry, "event_scale", 1.0))
    if share <= 1e-8 or abs(scale) <= 1e-12:
        return None
    placed = raw if abs(scale - 1.0) < 1e-12 else raw * scale
    if abs(share - 1.0) < 1e-12:
        return placed
    return placed / share


@dataclass
class _LayerStream:
    layer_id: str
    layer_name: str
    full: np.ndarray
    line: np.ndarray
    profit_full: float
    profit_line: float
    # The same losses on the deal's book-view table, when that is not its own table.
    book_full: np.ndarray | None = None
    book_line: np.ndarray | None = None


def _book_chunk(events: np.ndarray, table: YeltTable, yelt: YeltTable) -> list[tuple[np.ndarray, ...]]:
    """Nonzero event losses of another table as one chunk beside the book's own rows."""
    rows = np.flatnonzero(np.abs(events) > 1e-12)
    if rows.size == 0:
        return []
    return [
        (
            np.ascontiguousarray(events[rows], dtype=np.float64),
            table.trial_ids[rows],
            table.event_ids[rows],
            _rows_in_union(table, yelt, rows),
            table.day_of_year[rows],
        )
    ]


@dataclass
class _RetroCover:
    layer_id: str
    layer_name: str
    programme_id: str
    programme_name: str
    kind: str
    params_json: str
    region_ids: np.ndarray | None
    cost_per_el: float | None
    # Region names the programme covers. When set, the ids are looked up again each
    # time the cover is priced, so a key that a later deal's table adds is still found.
    region_names: tuple[str, ...] | None = None
    resolved: tuple[int, np.ndarray] | None = None


def _region_names(prog: ProgrammeDeal) -> tuple[str, ...] | None:
    """Region-perils the programme names. None when it names none, or names ALL."""
    names = tuple(str(key).strip() for key in prog.region_perils if str(key).strip())
    if not names or any(name.upper() == "ALL" for name in names):
        return None
    return names


def _ids_for_region_names(names: tuple[str, ...], yelt: YeltTable | None) -> np.ndarray:
    """Ids, in the shared key list, of the named region-perils.

    A name gets an id even when no table has it yet, so the answer is never "no filter".
    With the firm region map on, a firm-region pair (GULF-WS) also takes every key the
    map places in that region (US-TX-WS, US-AL-WS, US-MS-WS).
    """
    ids = set(_union_ids(yelt, list(names)).tolist())
    from app.services.region_taxonomy import build_area_lookup, load_region_taxonomy, resolve_region_peril

    tax = load_region_taxonomy()
    if tax.active:
        wanted = {name.upper() for name in names}
        keys, _ = _union_space(yelt)
        with _UNION_LOCK:
            snapshot = list(keys)
        lookup = build_area_lookup(tax.regions)
        for idx, key in enumerate(snapshot):
            resolved = resolve_region_peril(key, tax.regions, lookup=lookup)
            if resolved.matched_rule and str(resolved.mapped_region_peril or "").strip().upper() in wanted:
                ids.add(idx)
    return np.asarray(sorted(ids), dtype=np.int32)


def _region_ids(prog: ProgrammeDeal, yelt: YeltTable | None = None) -> np.ndarray | None:
    """Ids, in the shared key list, of the region-perils this programme covers.

    None means the programme names no region (or names ALL), so it covers everything.
    A named region the book does not have still gets an id: rows of a deal's own table
    with that key match it, and when no row has it the cover sees nothing. It never
    falls back to covering everything.
    """
    names = _region_names(prog)
    if names is None:
        return None
    return _ids_for_region_names(names, yelt)


def _cover_region_ids(cover: _RetroCover, yelt: YeltTable) -> np.ndarray | None:
    """Region ids of a retro cover, against the shared key list as it stands now."""
    if cover.region_names is None:
        return cover.region_ids
    keys, _ = _union_space(yelt)
    n_keys = len(keys)
    if cover.resolved is None or cover.resolved[0] != n_keys:
        ids = _ids_for_region_names(cover.region_names, yelt)
        cover.resolved = (len(keys), ids)
    return cover.resolved[1]


def _cover_params(node, placed: float, fx: float = 1.0) -> tuple[str, str] | None:
    """Terms of a retro layer. `fx` restates its money terms in the currency of the loss it is applied to."""

    def _amount(raw) -> float:
        return _num(raw) * fx

    def _amount_or_none(raw) -> float | None:
        value = _num_or_none(raw)
        return None if value is None else value * fx

    if node.node_type == NodeType.OCC_XL:
        payload = {
            "occ_limit": _amount(node.params.get("occLimit")),
            "occ_attachment": _amount(node.params.get("occAttachment")),
            "occ_franchise": _amount(node.params.get("occFranchise")),
            "reinstatements": _num_or_none(node.params.get("reinstatements")),
            "rip_rate": _num(node.params.get("ripRate")),
            "deposit_premium": _amount(node.params.get("depositPremium")),
            "placed_share": placed,
        }
        return "OCC", json.dumps(payload)
    if node.node_type == NodeType.AGG_XL:
        payload = {
            "agg_limit": _amount(node.params.get("aggLimit")),
            "agg_attachment": _amount(node.params.get("aggAttachment")),
            "per_event_franchise": _amount(node.params.get("perEventFranchise")),
            "per_event_cap": _amount_or_none(node.params.get("perEventCap")),
            "placed_share": placed,
        }
        return "AGG", json.dumps(payload)
    return None


def _find_layer_node(prog: ProgrammeDeal, catalog: dict[str, ProgrammeDeal], entry):
    for node in prog.graph.nodes:
        if node.node_id == entry.layer_id and node.node_type in LAYER_NODE_TYPES:
            return node
    target = catalog.get(entry.programme_id)
    if target is None:
        return None
    for node in target.graph.nodes:
        if node.node_id == entry.layer_id and node.node_type in LAYER_NODE_TYPES:
            return node
    return None


def _retro_cover(
    entry,
    prog: ProgrammeDeal,
    catalog: dict[str, ProgrammeDeal],
    yelt: YeltTable | None = None,
    fx: float = 1.0,
) -> _RetroCover | None:
    node = _find_layer_node(prog, catalog, entry)
    if node is None:
        return None
    built = _cover_params(node, float(entry.signed_line), fx)
    if built is None:
        return None
    kind, params_json = built
    el = float(np.mean(entry.loss_vec)) if len(entry.loss_vec) else 0.0
    premium = abs(float(entry.premium))
    rate = (premium / el) if el > 1e-9 and premium > 1e-9 else None
    # The layers page is the contract that holds this node. A pricing-output link
    # prices that node from the programme being walked, which is a different contract.
    if any(candidate is node for candidate in prog.graph.nodes):
        owner = prog
    else:
        owner = catalog.get(entry.programme_id) or prog
    return _RetroCover(
        layer_id=str(entry.layer_id),
        layer_name=str(entry.layer_name),
        programme_id=owner.programme_id,
        programme_name=owner.programme_name,
        kind=kind,
        params_json=params_json,
        region_ids=_region_ids(prog, yelt),
        cost_per_el=rate,
        region_names=_region_names(prog),
    )


def _subject_rows(
    events: np.ndarray,
    extra_chunks: list[tuple[np.ndarray, ...]] | None,
    yelt: YeltTable,
    region_ids: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]:
    """Losses, trial ids, event ids and days the retro layer sees, including non-aligned YELTs.

    The day column is None when a chunk carries no day; the layer then groups rows on
    (trial, event id) only.
    """
    losses: list[np.ndarray] = []
    trials: list[np.ndarray] = []
    ev_ids: list[np.ndarray] = []
    days: list[np.ndarray] | None = []
    if events is not None and len(events):
        chosen = np.asarray(events, dtype=np.float64)
        trial_ids = np.asarray(yelt.trial_ids[: len(chosen)], dtype=np.uint32)
        e_ids = np.asarray(yelt.event_ids[: len(chosen)], dtype=np.uint64)
        d_ids = np.asarray(yelt.day_of_year[: len(chosen)], dtype=np.uint16)
        if region_ids is not None and len(yelt.rp_ids) >= len(chosen):
            keep = np.isin(yelt.rp_ids[: len(chosen)], region_ids)
            chosen = chosen[keep]
            trial_ids = trial_ids[keep]
            e_ids = e_ids[keep]
            d_ids = d_ids[keep]
        if chosen.size:
            losses.append(np.ascontiguousarray(chosen, dtype=np.float64))
            trials.append(np.ascontiguousarray(trial_ids, dtype=np.uint32))
            ev_ids.append(np.ascontiguousarray(e_ids, dtype=np.uint64))
            days.append(np.ascontiguousarray(d_ids, dtype=np.uint16))
    for chunk in extra_chunks or []:
        values, trial_ids, chunk_event_ids, rp_ids = chunk[0], chunk[1], chunk[2], chunk[3]
        if values.size == 0:
            continue
        chunk_values = np.asarray(values, dtype=np.float64)
        chunk_trials = np.asarray(trial_ids, dtype=np.uint32)
        chunk_events = np.asarray(chunk_event_ids, dtype=np.uint64)
        chunk_days = np.asarray(chunk[4], dtype=np.uint16) if len(chunk) > 4 else None
        if region_ids is not None:
            keep = np.isin(rp_ids, region_ids)
            chunk_values = chunk_values[keep]
            chunk_trials = chunk_trials[keep]
            chunk_events = chunk_events[keep]
            if chunk_days is not None:
                chunk_days = chunk_days[keep]
        if chunk_values.size == 0:
            continue
        losses.append(np.ascontiguousarray(chunk_values, dtype=np.float64))
        trials.append(np.ascontiguousarray(chunk_trials, dtype=np.uint32))
        ev_ids.append(np.ascontiguousarray(chunk_events, dtype=np.uint64))
        if chunk_days is None:
            days = None
        elif days is not None:
            days.append(np.ascontiguousarray(chunk_days, dtype=np.uint16))
    if not losses:
        return (
            np.zeros(0, dtype=np.float64),
            np.zeros(0, dtype=np.uint32),
            np.zeros(0, dtype=np.uint64),
            np.zeros(0, dtype=np.uint16),
        )
    if len(losses) == 1:
        return losses[0], trials[0], ev_ids[0], (days[0] if days is not None else None)
    all_l = np.concatenate(losses)
    all_t = np.concatenate(trials)
    all_e = np.concatenate(ev_ids)
    all_d = np.concatenate(days) if days is not None else None
    # Rows are put in trial order only. Inside a trial the kernel finds the occurrences itself
    # and takes them in day order, so sorting on day and event id as well would only cost time.
    # The sort merges tables that are each in trial order already, so it stays cheap.
    order = np.argsort(all_t, kind="stable")
    return (
        np.ascontiguousarray(all_l[order], dtype=np.float64),
        np.ascontiguousarray(all_t[order], dtype=np.uint32),
        np.ascontiguousarray(all_e[order], dtype=np.uint64),
        np.ascontiguousarray(all_d[order], dtype=np.uint16) if all_d is not None else None,
    )


def _recovery_mean(
    events: np.ndarray,
    cover: _RetroCover,
    yelt: YeltTable,
    extra_chunks: list[tuple[np.ndarray, ...]] | None = None,
) -> float:
    subject, trial_ids, event_ids, days = _subject_rows(events, extra_chunks, yelt, _cover_region_ids(cover, yelt))
    subject = np.ascontiguousarray(subject, dtype=np.float64)
    trial_ids = np.ascontiguousarray(trial_ids, dtype=np.uint32)
    event_ids = np.ascontiguousarray(event_ids, dtype=np.uint64)
    n = int(yelt.num_trials)
    # Rows of one occurrence (trial, event id, day) are summed before the cover applies.
    if cover.kind == "AGG":
        _ev, ann, _mx = rle.eval_agg_xl_yelt(trial_ids, subject, n, cover.params_json, event_ids, days)
    else:
        _ev, ann, _mx, _rip = rle.eval_occ_xl_yelt(trial_ids, subject, n, cover.params_json, event_ids, days)
    return float(np.mean(ann)) if len(ann) else 0.0


def _added_el(
    base: np.ndarray,
    extra: np.ndarray,
    cover: _RetroCover,
    yelt: YeltTable,
    base_mean: float,
    base_chunks: list | None = None,
    extra_chunks: list | None = None,
) -> float:
    chunks = [*(base_chunks or []), *(extra_chunks or [])]
    if len(base) == len(extra):
        combined = np.add(base, extra)
        try:
            return _recovery_mean(combined, cover, yelt, chunks) - base_mean
        finally:
            del combined
    # A deal that did not line up with the book keeps its losses in extra_chunks.
    return _recovery_mean(base, cover, yelt, chunks) - base_mean


def _priced(added: list[float], covers: list[_RetroCover]) -> float | None:
    total = 0.0
    for delta, cover in zip(added, covers):
        if abs(delta) <= 1e-9:
            continue
        if cover.cost_per_el is None:
            return None
        total += delta * cover.cost_per_el
    return total


def _accretive(profit: float, cost: float | None, *, has_covers: bool) -> bool | None:
    if not has_covers or cost is None:
        return None
    return profit > cost + 1e-6


def _money(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value, 4)


def _zero_share_note(name: str) -> str:
    return (
        f"{name} is placed at 0%, so its loss and premium are left out of the 100% and line views."
    )


def _priced_elsewhere_note(subject: ProgrammeDeal, layer_id: str, host: ProgrammeDeal, *, shown: bool) -> str:
    """Says where a layer of this deal is priced when another programme's Pricing Output prices it."""
    node = next((n for n in subject.graph.nodes if n.node_id == layer_id), None)
    name = node.label if node is not None else layer_id
    where = f"{name} is also priced by a Pricing Output on {host.programme_name} ({host.programme_id})."
    if shown:
        return (
            f"{where} The figures here use this deal's own graph and loss table. The book rollup and the "
            "optimizer use the loss modelled on that programme, so they can differ."
        )
    return (
        f"{where} It is not priced on this deal's own graph, so its loss, premium and profit are not in this "
        "deal's figures here. The portfolio lines carry it on that programme, with and without this deal. "
        "Open that programme to see them."
    )


def _snapshot_subject(subject: ProgrammeDeal) -> ProgrammeDeal:
    """The share in-place retro would cover. Bound layers already carry the signed line."""
    if _status(subject) in _BOUND:
        return subject
    return _retarget(subject, lambda node, p=subject: _layer_line_share(node, p))


def _snapshot_share(subject: ProgrammeDeal) -> float:
    """Participation the in-place UNL recovery was priced at. 100% views scale that delta back up."""
    return _programme_line_share(subject)


def _scale_bucket(bucket: _Bucket, scale: float) -> _Bucket:
    return _Bucket(
        events=np.asarray(bucket.events, dtype=np.float64) * scale,
        assumed_premium=bucket.assumed_premium * scale,
        assumed_brokerage=bucket.assumed_brokerage * scale,
        assumed_el=bucket.assumed_el * scale,
        assumed_rip=bucket.assumed_rip * scale,
        hedge_premium=bucket.hedge_premium * scale,
        hedge_recovery=bucket.hedge_recovery * scale,
        hedge_rip=bucket.hedge_rip * scale,
        covers=list(bucket.covers),
        extra_chunks=[
            (np.asarray(chunk[0], dtype=np.float64) * scale, *chunk[1:])
            for chunk in bucket.extra_chunks
        ],
        deployed_collateral=bucket.deployed_collateral * scale,
        collateral_tracked=bucket.collateral_tracked,
    )


def _uplift_on_full_basis(uplift: _Bucket | None, subject: ProgrammeDeal) -> _Bucket | None:
    """In-place UNL delta is computed at the snapshot share. The 100% view uses the same share ratio."""
    if uplift is None:
        return None
    share = _snapshot_share(subject)
    if share <= 1e-8 or abs(share - 1.0) < 1e-8:
        return uplift
    return _scale_bucket(uplift, 1.0 / share)


def _rollup_scopes(prog: ProgrammeDeal):
    scopes = []
    for node in prog.graph.nodes:
        if node.node_type != NodeType.PORTFOLIO_ROLLUP:
            continue
        scopes.append(
            scope_from_params(
                node.params,
                as_of_fallback=prog.portfolio_snapshot_date,
                exclude_programme_id=prog.programme_id,
            )
        )
    return scopes


def _hedge_covers_subject(prog: ProgrammeDeal, subject: ProgrammeDeal) -> bool:
    if prog.programme_id == subject.programme_id:
        return False
    if not is_unl_retro_hedge(prog.direction, prog.structure, prog.instrument):
        return False
    return any(programme_in_rollup_scope(subject, scope) for scope in _rollup_scopes(prog))


def _vectors_move(parts: dict[str, np.ndarray]) -> bool:
    return any(bool(np.any(np.abs(values) > 1e-8)) for values in parts.values())


def _hedge_loss_moves(prog: ProgrammeDeal, subject: ProgrammeDeal, contributions) -> bool:
    for scope in _rollup_scopes(prog):
        if not programme_in_rollup_scope(subject, scope):
            continue
        if _vectors_move(contributions(scope)):
            return True
    return False


def build_deal_analytics(
    *,
    subject: ProgrammeDeal,
    book: list[ProgrammeDeal],
    yelt: YeltTable,
    industry_yelt: YeltTable | None,
    all_programmes: dict[str, ProgrammeDeal],
    portfolio_unl_resolver: Callable | None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    book_yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> DealAnalyticsResponse:
    """Programme EP, with/without portfolio impact, and the upcoming retro purchase.

    In-place UNL retro is priced on the book without this deal. When the deal is eligible for a
    hedge, With Deal net re-prices that hedge on the book plus the deal. An ineligible deal keeps
    the in-place recoveries and only adds its own loss.
    """
    # Everything here is stated in the deal's own currency. A book programme in another
    # currency is converted to it at the plan rate, never left out and never added as is.
    from app.services.currency import FX_PLAN_PROFILE_ID, CurrencyError, fx_rate, programme_currency, shown_currency

    subject_ccy = programme_currency(subject, shown_currency(yelt.currency))
    ccy_by_pid: dict[str, str] = {
        pid: programme_currency(p, subject_ccy) for pid, p in (all_programmes or {}).items()
    }
    ccy_by_pid.update({p.programme_id: programme_currency(p, subject_ccy) for p in book})
    ccy_by_pid[subject.programme_id] = subject_ccy
    book_fx = (subject_ccy, ccy_by_pid)

    def _to_subject_rate(prog: ProgrammeDeal) -> float:
        src = ccy_by_pid.get(prog.programme_id) or subject_ccy
        if src == subject_ccy:
            return 1.0
        try:
            return fx_rate(src, subject_ccy)
        except ValueError as exc:
            raise CurrencyError(
                f"Programme '{prog.programme_name}' ({prog.programme_id}) is in {src}, which cannot be "
                f"converted to {subject_ccy} for the portfolio lines: {exc}"
            ) from exc

    n_events = len(yelt.losses)
    subject_yelt = _resolve_prog_yelt(subject, yelt, yelt_by_sim_id, industry_yelt)
    n_subject_events = len(subject_yelt.losses)
    n_trials = int(subject_yelt.num_trials)
    book_map = book_yelt_by_sim_id if book_yelt_by_sim_id is not None else yelt_by_sim_id
    our_amount = programme_our_amount(subject)
    basis, basis_label = our_amount.basis, our_amount.basis_label
    limitations = [
        "Curves are read from the existing year-event trials. The location table is not loaded.",
        SOLVER_BASIS_NOTE,
        "Outwards retro cost is the expected recovery this deal adds on each open occurrence or aggregate "
        "retro layer, times that layer's premium per dollar of its own expected loss. "
        "A layer with no premium or no expected loss shows the added loss and a blank cost. "
        "No price is invented, and retro already in force is not allocated.",
    ]
    if active_experience_mix(subject.programme_id, active_vendor=subject.active_model_view):
        limitations.append(
            "Expected profit on the adjusted view uses a saved experience mix where that layer and peril's "
            "weights total 100%. The loss curve and tails stay on the adjusted model. Rate change stays on the model."
        )
    # A currency nobody stated is a guess the reader must see, as on the pricing page.
    limitations.extend(_fx_manifest_entries(subject, subject_yelt)[2])
    subject_hedge = is_hedge_direction(subject.direction)
    link_programmes = _analytics_link_programmes(subject, list(all_programmes.values()) or [subject, *book])
    claims = _pricing_claims(link_programmes)
    # A layer of this deal that another programme's Pricing Output prices is still this deal's
    # layer. It is priced here on the deal's own graph, as the dossier, the layer list and the
    # slice do, and it is left out of the book lines so it is not counted twice.
    priced_elsewhere = {
        layer_id: next(p for p in link_programmes if p.programme_id == owner)
        for (target, layer_id), owner in claims.items()
        if target == subject.programme_id and owner != subject.programme_id
    }
    # That holds only for a layer the deal's own graph really prices. When its Pricing Outputs
    # name other layers, the host programme keeps this one, so the book still carries it.
    own_links = _pricing_claims([subject]) if graph_uses_explicit_pricing_links(subject.graph) else None
    claims.update(
        {
            key: subject.programme_id
            for key in ((subject.programme_id, layer_id) for layer_id in priced_elsewhere)
            if own_links is None or key in own_links
        }
    )

    # The book lines use the deal's book view. It differs from the deal's own table when that
    # table has another number of years or another vendor's catalogue.
    subject_book_view = _resolve_prog_yelt(subject, yelt, book_map, industry_yelt)
    needs_book_view = n_trials != int(yelt.num_trials) or (
        subject_book_view is not subject_yelt
        and (subject.sim_set_id or "").strip() in (book_map or {})
        and subject_book_view.content_hash != subject_yelt.content_hash
    )
    port_tables: dict[str, YeltTable] = {}
    _, subject_vecs = _eval_both(
        subject, subject_yelt, industry_yelt, portfolio_unl_resolver, need_events=True
    )
    # A hedge on our own book is priced on the book snapshot's rows, not on its own table.
    own_yelt = subject_yelt
    subject_yelt = event_table(subject_vecs["events"][_VIEWS[0].value], own_yelt)
    if subject_yelt is not own_yelt:
        needs_book_view = False
    n_subject_events = len(subject_yelt.losses)
    n_trials = int(subject_yelt.num_trials)
    nodes_by_view: dict[str, list[NodeEp]] = {view.value: [] for view in _VIEWS}
    programme_full: dict[str, EpPack] = {}
    programme_line: dict[str, EpPack] = {}
    deal_full: dict[str, _Bucket] = {}
    deal_line: dict[str, _Bucket] = {}
    streams: dict[str, list[_LayerStream]] = {view.value: [] for view in _VIEWS}

    pvm = getattr(subject_yelt, "peril_vendor_map", None)
    if isinstance(pvm, dict) and len(set(pvm.values())) > 1:
        raw_av = getattr(subject, "active_model_view", None)
        prim_v = (raw_av.value if hasattr(raw_av, "value") else str(raw_av or "")).strip().upper()
        if not prim_v:
            try:
                from app.services.cat_model_connections import get_primary_rollup_vendor

                prim_v = get_primary_rollup_vendor()
            except Exception:
                prim_v = ""
        bridged = sorted((p, v) for p, v in pvm.items() if prim_v and str(v).upper() != prim_v)
        if bridged:
            summary_bits = ", ".join(f"{p} (from {v})" for p, v in bridged)
            limitations.append(
                f"Cross-vendor peril bridge: {summary_bits} mapped onto the {prim_v} 100k master clock via Iman-Conover copula because no {prim_v} run covered {'those perils' if len(bridged) > 1 else 'that peril'}."
            )

    # Check whether subject has any mixed-tranche CASCADING_TOWER on an open deal:
    # dividing placed loss by limit-weighted average share violates legal tranche limits (C-04).
    def _has_mixed_tower(prog: ProgrammeDeal) -> bool:
        from app.services.our_share import layer_share, signed_line_only, tranche_node

        for n in prog.graph.nodes:
            if n.node_type != NodeType.CASCADING_TOWER or signed_line_only(prog, n):
                continue
            subs = n.params.get("layers") or []
            tranches = [t for t in subs if isinstance(t, dict)] if isinstance(subs, list) else []
            if len(tranches) >= 2:
                shs = [float(layer_share(prog, tranche_node(n, t))[0] or 0.0) for t in tranches]
                if any(abs(s - shs[0]) > 1e-9 for s in shs):
                    return True
        return False

    full_subject_vecs = None
    if _has_mixed_tower(subject):
        subject_100 = _retarget(subject, lambda _n: 1.0, include_towers=True)
        _, full_subject_vecs = _eval_both(
            subject_100, own_yelt, industry_yelt, portfolio_unl_resolver, need_events=True
        )

    for view in _VIEWS:
        key = view.value
        ev_map = subject_vecs["events"][key]
        rip_map = subject_vecs["rip"][key]
        full_ev_map = full_subject_vecs["events"][key] if full_subject_vecs is not None else None
        full_rip_map = full_subject_vecs["rip"][key] if full_subject_vecs is not None else None
        for node in subject.graph.nodes:
            kind = _kind(node.node_type)
            if kind is None or node.node_id not in ev_map:
                continue
            ev = ev_map[node.node_id]
            if len(ev) != n_subject_events:
                continue
            if kind == "LAYER":
                placed, _ = _layer_share_and_premium(node, programme=subject)
                line_share, prem_100, prem_line_amount, _, _ = book_participation(node, subject)
                is_mixed_tower = (
                    full_ev_map is not None
                    and node.node_type == NodeType.CASCADING_TOWER
                    and node.node_id in full_ev_map
                    and len(full_ev_map[node.node_id]) == n_subject_events
                )
                if is_mixed_tower:
                    ev_full = full_ev_map[node.node_id]
                    ev_line = ev
                    prem_used = prem_100
                    f_rip_vec = (full_rip_map or {}).get(node.node_id)
                    rip_used = float(np.mean(f_rip_vec)) if f_rip_vec is not None and len(f_rip_vec) else 0.0
                    l_rip_vec = rip_map.get(node.node_id)
                    rip_line_used = float(np.mean(l_rip_vec)) if l_rip_vec is not None and len(l_rip_vec) else 0.0
                    el_model = float(np.sum(ev_full)) / n_trials
                    el_line_model = float(np.sum(ev_line)) / n_trials
                    el_1x = view_economics_el(
                        key, subject.programme_id, node.node_id, el_model, 1.0, active_vendor=subject.active_model_view
                    )
                    el_line = (
                        el_line_model * (el_1x / el_model)
                        if el_model > 1e-9
                        else el_line_model
                    )
                    max_rip_node, rip_per_loss_node = node_rip_cap_terms(
                        node, float(_layer_limit_1x(node, subject.limit)), float(prem_100)
                    )
                    rip_used = economics_expected_rip(
                        rip_used, el_model, el_1x, max_rip=max_rip_node, rip_rate_per_loss=rip_per_loss_node, view=key, is_hedge=subject_hedge
                    )
                    rip_line_used = economics_expected_rip(
                        rip_line_used, el_line_model, el_line,
                        max_rip=None if max_rip_node is None else max_rip_node * line_share,
                        rip_rate_per_loss=rip_per_loss_node, view=key, is_hedge=subject_hedge,
                    )
                else:
                    if placed > 1e-8:
                        scale_full = 1.0 / placed
                        prem_used = prem_100
                        rip_vec = rip_map.get(node.node_id)
                        rip_at_placed = float(np.mean(rip_vec)) if rip_vec is not None and len(rip_vec) else 0.0
                        rip_used = rip_at_placed * scale_full
                    else:
                        scale_full = 0.0
                        prem_used = 0.0
                        prem_line_amount = 0.0
                        rip_used = 0.0
                        limitations.append(_zero_share_note(node.label))
                    ev_full = ev if abs(scale_full - 1.0) < 1e-12 else ev * scale_full
                    ev_line = ev_full if abs(line_share - 1.0) < 1e-12 else ev_full * line_share
                    el_model = float(np.sum(ev_full)) / n_trials
                    el_1x = view_economics_el(
                        key,
                        subject.programme_id,
                        node.node_id,
                        el_model,
                        1.0,
                        active_vendor=subject.active_model_view,
                    )
                    if placed > 1e-8:
                        max_rip_node, rip_per_loss_node = node_rip_cap_terms(
                            node,
                            float(_layer_limit_1x(node, subject.limit)),
                            float(prem_100),
                        )
                        rip_used = economics_expected_rip(
                            rip_used,
                            el_model,
                            el_1x,
                            max_rip=max_rip_node,
                            rip_rate_per_loss=rip_per_loss_node,
                            view=key,
                            is_hedge=subject_hedge,
                        )
                    el_line = el_1x * line_share
                    rip_line_used = rip_used * line_share
                brok_pct = _node_brokerage_pct(
                    node,
                    is_hedge=subject_hedge,
                    default_brokerage=float(getattr(subject, "brokerage_pct", 0.0) or 0.0),
                )
                note = "This layer at 100% of its limit, and at the line held on the deal."
                node_full = _pack_from_events(
                    ev_full,
                    subject_yelt,
                    premium=prem_used,
                    rip=rip_used,
                    el=el_1x,
                    is_hedge=subject_hedge,
                    brokerage=prem_used * brok_pct,
                )
                node_line = _pack_from_events(
                    ev_line,
                    subject_yelt,
                    premium=prem_line_amount,
                    rip=rip_line_used,
                    el=el_line,
                    is_hedge=subject_hedge,
                    brokerage=prem_line_amount * brok_pct,
                )
                del ev_full, ev_line
            else:
                line_share = _programme_line_share(subject)
                ev_line = ev if abs(line_share - 1.0) < 1e-12 else ev * line_share
                el_stream = float(np.sum(ev)) / n_trials
                note = (
                    "Rolled-up stream out of this source."
                    if kind == "SOURCE"
                    else "What comes out of this filter. The line multiplies that stream by the deal line."
                )
                node_full = _pack_from_events(ev, subject_yelt, premium=0.0, rip=0.0, el=el_stream, is_hedge=False)
                node_line = _pack_from_events(
                    ev_line, subject_yelt, premium=0.0, rip=0.0, el=el_stream * line_share, is_hedge=False
                )
                del ev_line
            nodes_by_view[key].append(
                NodeEp(
                    node_id=node.node_id,
                    node_label=node.label,
                    node_type=node.node_type.value,
                    kind=kind,
                    note=note,
                    full=node_full,
                    line=node_line,
                )
            )

        curve_full = np.zeros(n_subject_events, dtype=np.float64)
        curve_line = np.zeros(n_subject_events, dtype=np.float64)
        prem_full = prem_line = brok_full = brok_line_tot = rip_full = rip_line = el_full = el_line = 0.0
        collateral_full = collateral_line = 0.0
        collateral_tracked = False
        entries = _rollup_for(
            subject,
            subject_vecs["annual"][key],
            subject_vecs["rip"][key],
            all_programmes,
            claims,
            exclude_source=None,
            book_fx=book_fx,
        )
        own_priced = {str(entry.layer_id) for entry in entries if entry.programme_id == subject.programme_id}
        limitations.extend(
            _priced_elsewhere_note(subject, layer_id, host, shown=layer_id in own_priced)
            for layer_id, host in priced_elsewhere.items()
        )
        for entry in entries:
            is_mixed_entry = (
                full_ev_map is not None
                and entry.event_node_id in full_ev_map
                and len(full_ev_map[entry.event_node_id]) == n_subject_events
                and any(
                    n.node_id == entry.layer_id and n.node_type == NodeType.CASCADING_TOWER
                    for n in subject.graph.nodes
                )
            )
            if is_mixed_entry:
                full_ev = full_ev_map[entry.event_node_id]
                line_ev = ev_map[entry.event_node_id]
                f_rip_v = (full_rip_map or {}).get(entry.event_node_id)
                raw_rip_1x = float(np.mean(f_rip_v)) if f_rip_v is not None and len(f_rip_v) else 0.0
                l_rip_v = rip_map.get(entry.event_node_id)
                raw_rip_line = float(np.mean(l_rip_v)) if l_rip_v is not None and len(l_rip_v) else 0.0
            else:
                full_ev = _full_events(entry, ev_map, n_subject_events)
                if full_ev is None:
                    limitations.append(_zero_share_note(str(entry.layer_name)))
                    continue
                line_share = float(entry.signed_line)
                line_ev = full_ev if abs(line_share - 1.0) < 1e-12 else full_ev * line_share
                raw_rip_1x = float(entry.expected_rip_1x)
                raw_rip_line = raw_rip_1x * line_share
            line_share = float(entry.signed_line)
            prem_1x = float(entry.prem_1x)
            layer_model = float(np.sum(full_ev)) / n_trials
            layer_model_line = float(np.sum(line_ev)) / n_trials
            layer_el = (
                economics_from_candidates(
                    rollup_mix_keys(entry, subject.programme_id),
                    layer_model,
                    1.0,
                    active_vendor=subject.active_model_view,
                    rates={entry.programme_id: entry.owner_mix_rate},
                )
                if key == ViewOfRisk.ADJUSTED.value
                else layer_model
            )
            rip_1x = economics_expected_rip(
                raw_rip_1x,
                layer_model,
                layer_el,
                max_rip=getattr(entry, "max_rip_1x", None),
                rip_rate_per_loss=float(getattr(entry, "rip_rate_per_loss", 0.0) or 0.0),
                view=key,
                is_hedge=subject_hedge,
            )
            if is_mixed_entry:
                layer_el_line = layer_model_line * (layer_el / layer_model) if layer_model > 1e-9 else layer_model_line
                rip_line_amt = economics_expected_rip(
                    raw_rip_line,
                    layer_model_line,
                    layer_el_line,
                    max_rip=(
                        None
                        if getattr(entry, "max_rip_1x", None) is None
                        else float(entry.max_rip_1x) * line_share
                    ),
                    rip_rate_per_loss=float(getattr(entry, "rip_rate_per_loss", 0.0) or 0.0),
                    view=key,
                    is_hedge=subject_hedge,
                )
            else:
                layer_el_line = layer_el * line_share
                rip_line_amt = rip_1x * line_share
            limit_1x = float(entry.limit_1x or 0.0)
            line_premium = float(entry.premium)
            line_limit = float(entry.limit or 0.0)
            if subject_hedge:
                brok_1x = 0.0
                brok_line = 0.0
                profit_full = layer_el - prem_1x - rip_1x
                profit_line = layer_el_line - line_premium - rip_line_amt
            else:
                entry_brok_pct = float(getattr(entry, "brokerage_pct", 0.0) or 0.0)
                brok_1x = prem_1x * entry_brok_pct
                brok_line = line_premium * entry_brok_pct
                profit_full = prem_1x - brok_1x + rip_1x - layer_el
                profit_line = line_premium - brok_line + rip_line_amt - layer_el_line
            np.add(curve_full, full_ev, out=curve_full)
            np.add(curve_line, line_ev, out=curve_line)
            prem_full += prem_1x
            prem_line += line_premium
            brok_full += brok_1x
            brok_line_tot += brok_line
            rip_full += rip_1x
            rip_line += rip_line_amt
            el_full += layer_el
            el_line += layer_el_line
            if subject_hedge:
                if prem_1x > 1e-12:
                    collateral_tracked = True
                    collateral_full += deployed_capital_m(limit_1x, prem_1x, is_hedge=True)
                    collateral_line += deployed_capital_m(line_limit, line_premium, is_hedge=True)
            elif limit_1x > 1e-9:
                collateral_tracked = True
                collateral_full += deployed_capital_m(limit_1x, prem_1x, is_hedge=False)
                collateral_line += deployed_capital_m(line_limit, line_premium, is_hedge=False)
            streams[key].append(
                _LayerStream(
                    layer_id=str(entry.layer_id),
                    layer_name=str(entry.layer_name),
                    full=full_ev,
                    line=line_ev,
                    profit_full=profit_full,
                    profit_line=profit_line,
                )
            )
        programme_full[key] = _pack_from_events(
            curve_full,
            subject_yelt,
            premium=prem_full,
            rip=rip_full,
            el=el_full,
            is_hedge=subject_hedge,
            brokerage=brok_full,
        )
        programme_line[key] = _pack_from_events(
            curve_line,
            subject_yelt,
            premium=prem_line,
            rip=rip_line,
            el=el_line,
            is_hedge=subject_hedge,
            brokerage=brok_line_tot,
        )
        full_bucket = _empty_bucket(n_events)
        line_bucket = _empty_bucket(n_events)
        signed_full = np.negative(curve_full) if subject_hedge else curve_full
        signed_line = np.negative(curve_line) if subject_hedge else curve_line
        port_yelt = subject_yelt
        port_full = signed_full
        port_line = signed_line
        if needs_book_view:
            port_yelt = subject_book_view
            _, port_vecs = _eval_both(
                subject, port_yelt, industry_yelt, portfolio_unl_resolver, need_events=True
            )
            port_yelt = event_table(port_vecs["events"][key], port_yelt)
            port_curve_full = np.zeros(len(port_yelt.losses), dtype=np.float64)
            port_curve_line = np.zeros(len(port_yelt.losses), dtype=np.float64)
            port_ev_map = port_vecs["events"][key]
            for entry in _rollup_for(
                subject,
                port_vecs["annual"][key],
                port_vecs["rip"][key],
                all_programmes,
                claims,
                exclude_source=None,
                book_fx=book_fx,
            ):
                full_ev = _full_events(entry, port_ev_map, len(port_yelt.losses))
                if full_ev is None:
                    continue
                line_share = float(entry.signed_line)
                line_ev = full_ev if abs(line_share - 1.0) < 1e-12 else full_ev * line_share
                port_curve_full += full_ev
                port_curve_line += line_ev
                for stream in streams[key]:
                    if stream.layer_id == str(entry.layer_id) and stream.book_full is None:
                        stream.book_full, stream.book_line = full_ev, line_ev
                        break
            port_full = np.negative(port_curve_full) if subject_hedge else port_curve_full
            port_line = np.negative(port_curve_line) if subject_hedge else port_curve_line
        port_tables[key] = port_yelt
        if port_yelt is yelt and len(port_full) == n_events:
            full_bucket.events = port_full
            line_bucket.events = port_line
        else:
            full_bucket.extra_chunks.extend(_book_chunk(port_full, port_yelt, yelt))
            line_bucket.extra_chunks.extend(_book_chunk(port_line, port_yelt, yelt))
        if subject_hedge:
            full_bucket.hedge_premium = prem_full
            full_bucket.hedge_recovery = el_full
            full_bucket.hedge_rip = rip_full
            line_bucket.hedge_premium = prem_line
            line_bucket.hedge_recovery = el_line
            line_bucket.hedge_rip = rip_line
        else:
            full_bucket.assumed_premium = prem_full
            full_bucket.assumed_brokerage = brok_full
            full_bucket.assumed_el = el_full
            full_bucket.assumed_rip = rip_full
            line_bucket.assumed_premium = prem_line
            line_bucket.assumed_brokerage = brok_line_tot
            line_bucket.assumed_el = el_line
            line_bucket.assumed_rip = rip_line
        full_bucket.deployed_collateral = collateral_full
        full_bucket.collateral_tracked = collateral_tracked
        line_bucket.deployed_collateral = collateral_line
        line_bucket.collateral_tracked = collateral_tracked
        deal_full[key] = full_bucket
        deal_line[key] = line_bucket
        ev_map.clear()

    del subject_vecs

    prepared_subject = _snapshot_subject(subject)
    prepared_subject_full = _retarget(subject, lambda _n: 1.0, include_towers=True)
    need_separate_full_reprice = abs(_snapshot_share(subject) - 1.0) > 1e-8
    eligible_ids: set[str] = set()
    if portfolio_unl_resolver is not None and not is_hedge_direction(subject.direction):
        for prog in book:
            if prog.programme_id == subject.programme_id:
                continue
            if _status(prog) in _DEAD:
                continue
            if _hedge_covers_subject(prog, prepared_subject):
                eligible_ids.add(prog.programme_id)
    book_resolver = portfolio_unl_resolver
    with_resolver = None
    with_resolver_full = None
    _contributions = None
    contrib_cache: dict[str, dict[str, np.ndarray]] = {}
    contrib_full_cache: dict[str, dict[str, np.ndarray]] = {}
    repriced_any = False
    if eligible_ids and portfolio_unl_resolver is not None:
        base_resolver = portfolio_unl_resolver
        # The deal joins the snapshot on its own book-view rows, like every other programme.
        subject_book_yelt = subject_book_view

        def _contributions(scope):
            token = scope.cache_token()
            cached = contrib_cache.get(token)
            if cached is None:
                cached = programme_scope_contributions(
                    prepared_subject,
                    scope,
                    subject_book_yelt,
                    list(_VIEWS),
                    industry_yelt,
                )
                contrib_cache[token] = cached
            return cached

        def _contributions_full(scope):
            token = scope.cache_token()
            cached = contrib_full_cache.get(token)
            if cached is None:
                cached = programme_scope_contributions(
                    prepared_subject_full,
                    scope,
                    subject_book_yelt,
                    list(_VIEWS),
                    industry_yelt,
                )
                contrib_full_cache[token] = cached
            return cached

        def _without_subject(scope, view):
            if programme_in_rollup_scope(prepared_subject, scope):
                scope = scope_excluding_programme(scope, prepared_subject.programme_id)
            return base_resolver(scope, view)

        def _with_subject(scope, view):
            if not programme_in_rollup_scope(prepared_subject, scope):
                return base_resolver(scope, view)
            stripped = scope_excluding_programme(scope, prepared_subject.programme_id)
            base = base_resolver(stripped, view)
            contrib = _contributions(scope).get(view.value)
            if contrib is None or not _vectors_move({view.value: contrib}):
                return base
            return add_to_snapshot(
                base,
                yelt,
                contrib,
                subject_book_yelt,
                canonical_hash({
                    "base": base[1],
                    "plus": prepared_subject.programme_id,
                    "view": view.value,
                }),
            )

        def _with_subject_full(scope, view):
            if not programme_in_rollup_scope(prepared_subject_full, scope):
                return base_resolver(scope, view)
            stripped = scope_excluding_programme(scope, prepared_subject_full.programme_id)
            base = base_resolver(stripped, view)
            contrib = _contributions_full(scope).get(view.value)
            if contrib is None or not _vectors_move({view.value: contrib}):
                return base
            return add_to_snapshot(
                base,
                yelt,
                contrib,
                subject_book_yelt,
                canonical_hash({
                    "base": base[1],
                    "plus_full": prepared_subject_full.programme_id,
                    "view": view.value,
                }),
            )

        book_resolver = _without_subject
        with_resolver = _with_subject
        with_resolver_full = _with_subject_full if need_separate_full_reprice else _with_subject

    books: dict[str, dict[str, _Bucket]] = {
        key: {
            "current_gross": _empty_bucket(n_events),
            "current_hedge": _empty_bucket(n_events),
            "planned_gross": _empty_bucket(n_events),
            "planned_hedge": _empty_bucket(n_events),
        }
        for key in (view.value for view in _VIEWS)
    }
    retro: dict[str, list[_RetroCover]] = {view.value: [] for view in _VIEWS}
    uplifts: dict[str, dict[str, list[_Bucket]]] = {
        "current": {view.value: [] for view in _VIEWS},
        "planned": {view.value: [] for view in _VIEWS},
    }
    uplifts_full: dict[str, dict[str, list[_Bucket]]] = {
        "current": {view.value: [] for view in _VIEWS},
        "planned": {view.value: [] for view in _VIEWS},
    }

    prepared_book: list[tuple[ProgrammeDeal, YeltTable, bool, bool, bool, bool]] = []
    for prog in book:
        if prog.programme_id == subject.programme_id:
            continue
        status = _status(prog)
        if status in _DEAD:
            continue
        prog_rate = _to_subject_rate(prog)
        if abs(prog_rate - 1.0) > 1e-15:
            limitations.append(
                f"{prog.programme_name} is in {ccy_by_pid[prog.programme_id]}. Its portfolio lines are converted to "
                f"{subject_ccy} at {prog_rate:.6f} ({FX_PLAN_PROFILE_ID})."
            )
        hedge = is_hedge_direction(prog.direction)
        bound = status in _BOUND
        if not bound:
            prog = _retarget(prog, lambda node, p=prog: _layer_line_share(node, p))
        prog_yelt = _resolve_prog_yelt(prog, yelt, book_map, industry_yelt)
        open_retro = (
            hedge
            and not bound
            and prog.programme_id != subject.programme_id
            and not is_ilw_programme(prog.structure, prog.instrument)
        )
        reprice = with_resolver is not None and prog.programme_id in eligible_ids
        prepared_book.append((prog, prog_yelt, bound, hedge, open_retro, reprice))

    # Batch both views (UNADJUSTED + ADJUSTED) across the book through Rayon-parallel fused Rust DAGs
    # while streaming per-deal accumulation immediately so peak RAM stays flat.
    book_batch_jobs: list[tuple[ProgrammeDeal, YeltTable, ViewOfRisk, YeltTable | None]] = [
        (prog, prog_yelt, view, industry_yelt)
        for prog, prog_yelt, _bound, _hedge, _open_retro, _reprice in prepared_book
        for view in _VIEWS
    ]
    n_views = len(_VIEWS)
    pending_sides: dict[int, dict[str, _Bucket]] = {}

    for job_idx, ann_m, rip_m, ev_m, _occ_m in evaluate_programmes_batch_rust(
        book_batch_jobs,
        need_events=False,
        need_rollup_events=True,
        portfolio_unl_resolver=book_resolver,
    ):
        p_idx = job_idx // n_views
        v_idx = job_idx % n_views
        view = _VIEWS[v_idx]
        key = view.value
        prog, prog_yelt, bound, hedge, open_retro, reprice = prepared_book[p_idx]

        sides = pending_sides.get(p_idx)
        if reprice and sides is None:
            sides = {v.value: _empty_bucket(n_events) for v in _VIEWS}
            pending_sides[p_idx] = sides

        entries = _rollup_for(
            prog,
            ann_m,
            rip_m,
            all_programmes,
            claims,
            exclude_source=subject.programme_id,
            book_fx=book_fx,
        )
        bucket = books[key][
            ("current_hedge" if bound else "planned_hedge")
            if hedge
            else ("current_gross" if bound else "planned_gross")
        ]
        for entry in entries:
            _accumulate_entry(
                bucket,
                entry,
                ev_m,
                event_table(ev_m, prog_yelt),
                yelt,
                view=key,
                active_vendor=prog.active_model_view,
            )
            if sides is not None:
                _accumulate_entry(
                    sides[key],
                    entry,
                    ev_m,
                    event_table(ev_m, prog_yelt),
                    yelt,
                    view=key,
                    active_vendor=prog.active_model_view,
                )
            if open_retro:
                cover = _retro_cover(entry, prog, all_programmes, yelt, fx=_to_subject_rate(prog))
                if cover is not None:
                    retro[key].append(cover)
        ev_m.clear()

        # After the final view for this deal finishes, handle any eligible UNL retro re-pricing.
        if v_idx == n_views - 1 and sides is not None:
            pending_sides.pop(p_idx, None)
            if _contributions is not None and _hedge_loss_moves(prog, prepared_subject, _contributions):
                _, vecs_with = _eval_both(prog, prog_yelt, industry_yelt, with_resolver, need_events=False)
                vecs_with_full = (
                    _eval_both(prog, prog_yelt, industry_yelt, with_resolver_full, need_events=False)[1]
                    if need_separate_full_reprice and with_resolver_full is not None
                    else vecs_with
                )
                slot = "current" if bound else "planned"
                for v_w in _VIEWS:
                    k_w = v_w.value
                    fresh = _empty_bucket(n_events)
                    entries_with = _rollup_for(
                        prog,
                        vecs_with["annual"][k_w],
                        vecs_with["rip"][k_w],
                        all_programmes,
                        claims,
                        exclude_source=subject.programme_id,
                        book_fx=book_fx,
                    )
                    ev_with = vecs_with["events"][k_w]
                    for entry in entries_with:
                        _accumulate_entry(fresh, entry, ev_with, event_table(ev_with, prog_yelt), yelt, view=k_w, active_vendor=prog.active_model_view)
                    ev_with.clear()
                    delta_line = _recovery_delta(fresh, sides[k_w])
                    uplifts[slot][k_w].append(delta_line)
                    fresh.extra_chunks.clear()
                    if vecs_with_full is vecs_with:
                        uplifts_full[slot][k_w].append(delta_line)
                    else:
                        fresh_full = _empty_bucket(n_events)
                        entries_with_full = _rollup_for(
                            prog,
                            vecs_with_full["annual"][k_w],
                            vecs_with_full["rip"][k_w],
                            all_programmes,
                            claims,
                            exclude_source=subject.programme_id,
                            book_fx=book_fx,
                        )
                        ev_with_full = vecs_with_full["events"][k_w]
                        for entry in entries_with_full:
                            _accumulate_entry(fresh_full, entry, ev_with_full, event_table(ev_with_full, prog_yelt), yelt, view=k_w, active_vendor=prog.active_model_view)
                        ev_with_full.clear()
                        uplifts_full[slot][k_w].append(_recovery_delta(fresh_full, sides[k_w]))
                        fresh_full.extra_chunks.clear()
                    sides[k_w].extra_chunks.clear()
                repriced_any = True
            else:
                for side in sides.values():
                    side.extra_chunks.clear()

    views_out: dict[str, ViewAnalytics] = {}
    for view in _VIEWS:
        key = view.value
        slots = books[key]
        current_gross = slots["current_gross"]
        current_net = _combine(current_gross, slots["current_hedge"])
        planned_gross = _combine(current_gross, slots["planned_gross"])
        planned_net = _combine(planned_gross, _combine(slots["current_hedge"], slots["planned_hedge"]))
        covers = retro[key]
        current_uplift = _merge_buckets(uplifts["current"][key])
        planned_uplift = _merge_buckets([*uplifts["current"][key], *uplifts["planned"][key]])
        current_uplift_full = _merge_buckets(uplifts_full["current"][key])
        planned_uplift_full = _merge_buckets([*uplifts_full["current"][key], *uplifts_full["planned"][key]])

        def _against(
            gross_book: _Bucket,
            net_book: _Bucket,
            net_uplift: _Bucket | None,
            net_uplift_full: _Bucket | None,
        ) -> HorizonMarginal:
            base_events = gross_book.events
            base_chunks = gross_book.extra_chunks
            means = [_recovery_mean(base_events, cover, yelt, base_chunks) for cover in covers]
            prog_full_added = [
                _added_el(base_events, deal_full[key].events, cover, yelt, mean, base_chunks, deal_full[key].extra_chunks)
                for cover, mean in zip(covers, means)
            ]
            prog_line_added = [
                _added_el(base_events, deal_line[key].events, cover, yelt, mean, base_chunks, deal_line[key].extra_chunks)
                for cover, mean in zip(covers, means)
            ]
            cost_full = _priced(prog_full_added, covers)
            cost_line = _priced(prog_line_added, covers)
            cover_rows: list[RetroCoverRow] = []
            for cover, added_full, added_line in zip(covers, prog_full_added, prog_line_added):
                rate = cover.cost_per_el
                cover_rows.append(
                    RetroCoverRow(
                        layer_id=cover.layer_id,
                        layer_name=cover.layer_name,
                        programme_id=cover.programme_id,
                        programme_name=cover.programme_name,
                        cost_per_el=round(rate, 6) if rate is not None else None,
                        added_el_full=round(added_full, 4),
                        added_el_line=round(added_line, 4),
                        cost_full=_money(None if rate is None else added_full * rate),
                        cost_line=_money(None if rate is None else added_line * rate),
                    )
                )
            layer_rows: list[LayerDragRow] = []

            def _layer_added(values: np.ndarray) -> list[float]:
                table = port_tables[key]
                if table is yelt:
                    return [
                        _added_el(base_events, values, cover, yelt, mean, base_chunks)
                        for cover, mean in zip(covers, means)
                    ]
                chunk = _book_chunk(values, table, yelt) if covers else []
                return [
                    _recovery_mean(base_events, cover, yelt, [*(base_chunks or []), *chunk]) - mean
                    for cover, mean in zip(covers, means)
                ]

            for stream in streams[key]:
                signed_full = stream.full if stream.book_full is None else stream.book_full
                signed_line = stream.line if stream.book_line is None else stream.book_line
                if subject_hedge:
                    signed_full, signed_line = np.negative(signed_full), np.negative(signed_line)
                layer_full = _layer_added(signed_full)
                layer_line = _layer_added(signed_line)
                layer_cost_full = _priced(layer_full, covers)
                layer_cost_line = _priced(layer_line, covers)
                layer_rows.append(
                    LayerDragRow(
                        layer_id=stream.layer_id,
                        layer_name=stream.layer_name,
                        profit_full=round(stream.profit_full, 4),
                        profit_line=round(stream.profit_line, 4),
                        added_el_full=round(sum(layer_full), 4),
                        added_el_line=round(sum(layer_line), 4),
                        retro_cost_full=_money(layer_cost_full),
                        retro_cost_line=_money(layer_cost_line),
                        accretive_full=_accretive(stream.profit_full, layer_cost_full, has_covers=bool(covers)),
                        accretive_line=_accretive(stream.profit_line, layer_cost_line, has_covers=bool(covers)),
                    )
                )
                del signed_full, signed_line
            return HorizonMarginal(
                outwards_cost_full=_money(cost_full),
                outwards_cost_line=_money(cost_line),
                added_el_full=round(sum(prog_full_added), 4),
                added_el_line=round(sum(prog_line_added), 4),
                accretive_full=_accretive(programme_full[key].expected_profit, cost_full, has_covers=bool(covers)),
                accretive_line=_accretive(programme_line[key].expected_profit, cost_line, has_covers=bool(covers)),
                covers=cover_rows,
                layers=layer_rows,
                gross_full=_marginal(gross_book, deal_full[key], yelt),
                gross_line=_marginal(gross_book, deal_line[key], yelt),
                net_full=_marginal(net_book, deal_full[key], yelt, net_uplift_full),
                net_line=_marginal(net_book, deal_line[key], yelt, net_uplift),
            )

        views_out[key] = ViewAnalytics(
            programme_full=programme_full[key],
            programme_line=programme_line[key],
            nodes=nodes_by_view[key],
            current=_against(current_gross, current_net, current_uplift, current_uplift_full),
            planned=_against(planned_gross, planned_net, planned_uplift, planned_uplift_full),
        )
        del current_net, planned_gross, planned_net, current_uplift, planned_uplift, current_uplift_full, planned_uplift_full

    if repriced_any:
        limitations.append(
            "With Deal net re-prices in-place UNL retro for hedges that include this programme, so the extra recovery is in the net return and tails."
        )
    for group in uplifts.values():
        for buckets in group.values():
            for uplift_bucket in buckets:
                del uplift_bucket.events
                uplift_bucket.extra_chunks.clear()
    contrib_cache.clear()
    for slots in books.values():
        for bucket in slots.values():
            del bucket.events
    for bucket in (*deal_full.values(), *deal_line.values()):
        del bucket.events
    for layer_streams in streams.values():
        for stream in layer_streams:
            del stream.full, stream.line, stream.book_full, stream.book_line

    return DealAnalyticsResponse(
        programme_id=subject.programme_id,
        currency=subject_ccy,
        status=_status(subject),
        written_line=float(subject.written_line),
        signed_line=float(subject.signed_line),
        estimated_signed_line=subject.estimated_signed_line,
        line_basis=basis,
        line_basis_label=basis_label,
        retro_eligible=resolved_retro_eligible(subject),
        retro_eligibility_applies=not is_hedge_direction(subject.direction),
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
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> TailBasisView:
    """EP curve of one solved share vector. The solver's matrix is not rebuilt."""
    clones = {pid: prog.model_copy(deep=True) for pid, prog in programmes.items()}
    claims = _pricing_claims(list(clones.values()))
    touched: set[str] = set()
    for (pid, lid), share in shares.items():
        prog = clones.get(pid)
        if prog is None:
            continue
        touched.add(pid)
        for node in prog.graph.nodes:
            if node.node_id == lid and node.node_type in LAYER_NODE_TYPES:
                state_layer_line(node, float(share))
    if include_in_force_hedges:
        for prog in clones.values():
            if is_hedge_direction(prog.direction) and _status(prog) in _BOUND:
                touched.add(prog.programme_id)
    for prog in clones.values():
        for node in prog.graph.nodes:
            if node.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(node.params.get("contractId") or "").strip()
            if cid in touched:
                touched.add(prog.programme_id)

    # The summed layers are stated in one currency: theirs when they share one, else the
    # reporting currency at the plan rate.
    from app.services.currency import book_currency, book_fx_rates, shown_currency

    touched_progs = [clones[pid] for pid in touched]
    basis_ccy = book_currency((p.currency for p in touched_progs), fallback=shown_currency(yelt.currency))
    book_fx_rates(touched_progs, basis_ccy)  # an unknown currency is refused by name
    basis_fx = (basis_ccy, {pid: p.currency for pid, p in clones.items()})

    bucket = _empty_bucket(len(yelt.losses))
    for pid in touched:
        prog = clones[pid]
        prog_yelt = _resolve_prog_yelt(prog, yelt, yelt_by_sim_id, industry_yelt)
        try:
            _, vecs = evaluate_programme_dag(
                prog,
                prog_yelt,
                LineageRegistry(persist=False),
                views=[view],
                industry_yelt=industry_yelt,
                portfolio_unl_resolver=portfolio_unl_resolver,
                compute_metrics=False,
                need_events=False,
                need_rollup_events=True,
            )
        except (RegionFilterError, CurrencyError) as exc:
            tables = ((p, _resolve_prog_yelt(p, yelt, yelt_by_sim_id, industry_yelt)) for p in touched_progs)
            raise book_filter_error(tables, exc) from exc
        key = view.value
        entries = _rollup_for(
            prog,
            vecs["annual"][key],
            vecs["rip"][key],
            clones,
            claims,
            exclude_source=None,
            book_fx=basis_fx,
        )
        ev_map = vecs["events"][key]
        for entry in entries:
            _accumulate_entry(bucket, entry, ev_map, event_table(ev_map, prog_yelt), yelt)
        ev_map.clear()
        del vecs, entries

    pack = _pack_from_bucket(bucket, yelt)
    del bucket.events
    return TailBasisView(
        solver_basis=SOLVER_BASIS,
        note=SOLVER_BASIS_NOTE,
        currency=basis_ccy,
        ep_curve=pack.ep_curve,
        expected_profit=pack.expected_profit,
        expected_loss=pack.expected_loss,
        premium=pack.premium,
    )
