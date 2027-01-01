"""Thread-safe bounded LRU cache for Deal Analytics with exact Experience Mix re-projection.

Designed for 500+ programme books and many concurrent users:
- Stores only the compact JSON-shaped ``DealAnalyticsResponse`` (~30-60 KB per entry),
  never 100k-trial NumPy arrays. Bounded to ``MAX_ENTRIES = 64`` (~3-4 MB total RAM).
- Keyed by the structural content hash of the subject contract, the entire book (including
  other deals' Experience Mix fits), all referenced YELT content hashes, and the firm's
  primary rollup vendor — deliberately excluding the *subject* deal's own Experience Mix fits.
- When a user edits Experience Mix weights on the subject deal, no EP curve, VaR, TVaR,
  or retro recovery changes. The cache re-projects only the ADJUSTED view's scalar profit
  metrics (``expected_loss``, ``expected_rip``, ``expected_profit``, ``accretive``, and
  ``portfolio_roc``) in ~2-5 ms instead of re-evaluating 500 programmes or calling Modal.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.engine.deal_analytics import (
    _accretive,
    _status,
    build_portfolio_roc,
)
from app.engine.experience_blend import (
    _experience_delta,
    active_experience_mix,
    economics_expected_rip,
    serialize_all_experience_fits,
)
from app.engine.pricing_link import (
    _layer_limit_1x,
    _layer_share_and_premium,
    _node_brokerage_pct,
    book_participation,
    is_hedge_direction,
    node_rip_cap_terms,
)
from app.models.deal_analytics import DealAnalyticsResponse, EpPack, HorizonMarginal, MarginalCase
from app.models.domain import ProgrammeDeal
from app.models.enums import ViewOfRisk
from app.services.cat_model_connections import get_primary_rollup_vendor

MAX_ENTRIES = 64
_EXPERIENCE_MIX_NOTE = (
    "Expected profit on the adjusted view uses a saved experience mix where that layer and peril's "
    "weights total 100%. The loss curve and tails stay on the adjusted model. Rate change stays on the model."
)

_LOCK = threading.Lock()
_CACHE: OrderedDict[str, _CachedAnalyticsEntry] = OrderedDict()


@dataclass(frozen=True)
class _LayerBaseline:
    node_id: str
    model_el_1x: float
    raw_rip_1x: float
    max_rip_1x: float | None
    rip_rate_per_loss: float
    prem_1x: float
    line_share: float
    line_premium: float
    brokerage_pct: float
    in_programme_rollup: bool


@dataclass(frozen=True)
class _CachedAnalyticsEntry:
    response: DealAnalyticsResponse
    subject_fits_json: str
    subject_is_hedge: bool
    active_vendor: str | None
    layer_baselines: tuple[_LayerBaseline, ...]
    can_reproject: bool


def clear_deal_analytics_cache() -> None:
    """Clear all cached Deal Analytics responses (intended for tests or admin resets)."""
    with _LOCK:
        _CACHE.clear()


def _effective_analytics_cache_max() -> int:
    from app.services.runtime_profile import get_runtime_profile

    prof = get_runtime_profile()
    if prof.profile == "starter_cloud" and "KRAKEN_DEAL_ANALYTICS_CACHE_MAX" not in os.environ:
        return MAX_ENTRIES
    return max(1, prof.deal_analytics_cache_max)


def deal_analytics_cache_stats() -> dict[str, int]:
    with _LOCK:
        return {"entries": len(_CACHE), "maxEntries": _effective_analytics_cache_max()}


def _programme_sig(p: ProgrammeDeal) -> dict[str, Any]:
    return {
        "id": p.programme_id,
        "v": getattr(p, "version", 0),
        "h": getattr(p, "content_hash", ""),
        "st": _status(p),
        "dir": str(getattr(p.direction, "value", p.direction) or ""),
        "hg": bool(getattr(p, "is_hedge", False)),
        "ir": bool(getattr(p, "is_inwards_retro", False)),
        "sl": float(p.signed_line or 0.0),
        "wl": float(p.written_line or 0.0),
        "esl": p.estimated_signed_line,
        "csl": p.contract_signed_line,
        "cwl": p.contract_written_line,
        "lim": float(getattr(p, "limit", 0.0) or 0.0),
        "prem": float(getattr(p, "deposit_premium", 0.0) or 0.0),
        "brok": float(getattr(p, "brokerage_pct", 0.0) or 0.0),
        "ccy": str(getattr(p, "currency", "USD") or "USD"),
        "rol": float(getattr(p, "rol", 0.0) or 0.0),
        "col": float(getattr(p, "collateral_required", 0.0) or 0.0),
        "sid": p.sim_set_id,
        "av": str(getattr(p, "active_model_view", "") or ""),
        "re": getattr(p, "retro_eligible", None),
        "gh": getattr(p.graph, "content_hash", ""),
        "uh": getattr(p.uplift_set, "content_hash", ""),
        "uv": getattr(p.uplift_set, "version", 0),
        "mv": [
            (str(getattr(m, "vendor", "")), str(getattr(m, "native_sim_set_id", "")), str(getattr(m, "book_sim_set_id", "")))
            for m in (getattr(p, "model_views", None) or [])
        ],
    }


def _yelt_hash(tbl: Any) -> str:
    if tbl is None:
        return ""
    return str(getattr(tbl, "content_hash", "") or getattr(tbl, "sim_set_id", "") or "")


def _plan_hashes(deals: list[ProgrammeDeal]) -> list[list[str]]:
    from app.services.portfolio_snapshot import referenced_plan_ids

    plan_ids = sorted(referenced_plan_ids(deals))
    if not plan_ids:
        return []
    from app.services.business_planning import BusinessPlanStore

    store = BusinessPlanStore()
    plans = [(plan_id, store.get_plan(plan_id)) for plan_id in plan_ids]
    return [[plan_id, plan.content_hash if plan else "missing"] for plan_id, plan in plans]


def _structural_key(
    *,
    subject: ProgrammeDeal,
    book: list[ProgrammeDeal],
    yelt: Any,
    industry_yelt: Any,
    yelt_by_sim_id: dict[str, Any] | None,
    book_yelt_by_sim_id: dict[str, Any] | None,
    other_fits: dict[str, list[dict[str, Any]]],
    primary_vendor: str,
) -> str:
    from app.services.region_taxonomy import region_taxonomy_signature

    payload = {
        "subject": _programme_sig(subject),
        "book": [_programme_sig(p) for p in sorted(book, key=lambda item: item.programme_id)],
        "otherFits": {k: other_fits[k] for k in sorted(other_fits.keys())},
        "yelt": _yelt_hash(yelt),
        "indYelt": _yelt_hash(industry_yelt),
        # Only the subject is priced on its own table. The book is priced on `bookYeltMap`.
        "yeltMap": [
            [k, _yelt_hash(v)]
            for k, v in sorted((yelt_by_sim_id or {}).items())
            if book_yelt_by_sim_id is None or k == (subject.sim_set_id or "").strip()
        ],
        "bookYeltMap": [[k, _yelt_hash(v)] for k, v in sorted((book_yelt_by_sim_id or {}).items())],
        "primaryVendor": primary_vendor,
        # A hedge can be written on a saved plan. Editing the plan changes no deal of the book.
        "plans": _plan_hashes([subject, *book]),
        "regionTaxonomy": region_taxonomy_signature(),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _extract_layer_baselines(
    *,
    subject: ProgrammeDeal,
    response: DealAnalyticsResponse,
    subject_fits: list[Any],
    active_vendor: str | None,
) -> tuple[tuple[_LayerBaseline, ...], bool]:
    """Recover exact raw model EL & RIP baselines per layer on ADJUSTED view."""
    adj = response.views.get(ViewOfRisk.ADJUSTED.value)
    if adj is None:
        return (), False

    subject_hedge = is_hedge_direction(subject.direction)
    node_by_id = {n.node_id: n for n in subject.graph.nodes}
    rollup_layer_ids = {row.layer_id for row in adj.current.layers}
    # If any rollup layer belongs to a linked foreign contract (not in subject.graph.nodes),
    # skip fast re-projection so linked-contract mixes always run the full path.
    if any(lid not in node_by_id for lid in rollup_layer_ids):
        return (), False

    baselines: list[_LayerBaseline] = []
    for n_ep in adj.nodes:
        if n_ep.kind != "LAYER":
            continue
        node = node_by_id.get(n_ep.node_id)
        if node is None:
            return (), False
        placed, _ = _layer_share_and_premium(node, programme=subject)
        line_share, prem_100, line_prem, _, _ = book_participation(node, subject)
        brok_pct = _node_brokerage_pct(
            node,
            is_hedge=subject_hedge,
            default_brokerage=float(getattr(subject, "brokerage_pct", 0.0) or 0.0),
        )
        if placed <= 1e-8:
            baselines.append(
                _LayerBaseline(
                    node_id=n_ep.node_id,
                    model_el_1x=0.0,
                    raw_rip_1x=0.0,
                    max_rip_1x=None,
                    rip_rate_per_loss=0.0,
                    prem_1x=0.0,
                    line_share=line_share,
                    line_premium=0.0,
                    brokerage_pct=brok_pct,
                    in_programme_rollup=n_ep.node_id in rollup_layer_ids,
                )
            )
            continue

        cached_delta = _experience_delta(
            subject.programme_id,
            n_ep.node_id,
            1.0,
            fits=subject_fits,
            active_vendor=active_vendor,
        )
        cached_el = float(n_ep.full.expected_loss)
        if cached_delta is not None and cached_delta < -1e-9 and cached_el <= 1e-6:
            # Cannot invert a zero-clamped mix loss reliably — fall back to full compute.
            return (), False
        model_el_1x = max(0.0, cached_el - float(cached_delta or 0.0))

        max_rip, rip_rate = node_rip_cap_terms(
            node,
            float(_layer_limit_1x(node, subject.limit)),
            float(prem_100),
        )
        cached_rip = float(n_ep.full.expected_rip)
        # Forward `economics_expected_rip` scales multiplicatively: eff_rip = raw_rip * (blended_el / model_el)
        # (and falls back to additive `rip_rate * (blended_el - model_el)` only when raw_rip == 0).
        # Invert multiplicatively for both OCC_XL and CASCADING_TOWER; fall back to full compute if
        # clamped at max_rip, near-zero EL, or potentially from the raw_rip == 0 additive branch (C-06).
        if cached_delta is not None and abs(cached_delta) > 1e-9:
            if max_rip is not None and cached_rip >= max_rip - 1e-4:
                return (), False
            if cached_rip > 1e-12:
                if cached_el <= 1e-6 or model_el_1x <= 1e-6:
                    return (), False
                if rip_rate > 1e-12 and cached_delta > 1e-9 and abs(cached_rip - rip_rate * float(cached_delta)) <= 1e-4:
                    return (), False
                raw_rip_1x = max(0.0, cached_rip * (model_el_1x / cached_el))
            else:
                raw_rip_1x = 0.0
        else:
            raw_rip_1x = cached_rip

        baselines.append(
            _LayerBaseline(
                node_id=n_ep.node_id,
                model_el_1x=model_el_1x,
                raw_rip_1x=raw_rip_1x,
                max_rip_1x=max_rip,
                rip_rate_per_loss=float(rip_rate or 0.0),
                prem_1x=prem_100,
                line_share=line_share,
                line_premium=line_prem,
                brokerage_pct=brok_pct,
                in_programme_rollup=n_ep.node_id in rollup_layer_ids,
            )
        )
    # Invariant check: reconstructed rollup totals must match the cached programme totals
    # before enabling fast scalar re-projection (guarantees zero drift on exotic structures).
    check_full = sum(float(n.full.expected_loss) for n in adj.nodes if n.node_id in rollup_layer_ids)
    check_line = sum(float(n.line.expected_loss) for n in adj.nodes if n.node_id in rollup_layer_ids)
    if (
        abs(check_full - float(adj.programme_full.expected_loss)) > 0.01
        or abs(check_line - float(adj.programme_line.expected_loss)) > 0.01
    ):
        return (), False
    return tuple(baselines), True


def _reproject_marginal_case(
    case: MarginalCase,
    *,
    delta_book_el: float,
    delta_book_rip: float,
    delta_profit: float,
) -> None:
    wb: EpPack = case.with_book
    wb.expected_loss = round(float(wb.expected_loss) + delta_book_el, 4)
    wb.expected_rip = round(float(wb.expected_rip) + delta_book_rip, 4)
    wb.expected_profit = round(float(wb.expected_profit) + delta_profit, 4)

    case.with_profit = round(float(case.with_profit) + delta_profit, 4)
    case.delta_profit = round(float(case.with_profit) - float(case.without_profit), 4)
    case.return_improves = case.delta_profit > 0

    old_roc = case.portfolio_roc
    case.portfolio_roc = build_portfolio_roc(
        case.without_book,
        case.with_book,
        without_collateral=old_roc.without_collateral,
        with_collateral=old_roc.with_collateral,
    )


def _reproject_horizon(
    horizon: HorizonMarginal,
    *,
    subject_is_hedge: bool,
    layer_profits: dict[str, tuple[float, float]],
    prog_profit_full: float,
    prog_profit_line: float,
    delta_el_full: float,
    delta_el_line: float,
    delta_rip_full: float,
    delta_rip_line: float,
    delta_profit_full: float,
    delta_profit_line: float,
) -> None:
    has_covers = bool(horizon.covers)
    horizon.accretive_full = _accretive(prog_profit_full, horizon.outwards_cost_full, has_covers=has_covers)
    horizon.accretive_line = _accretive(prog_profit_line, horizon.outwards_cost_line, has_covers=has_covers)
    for row in horizon.layers:
        if row.layer_id in layer_profits:
            pf, pl = layer_profits[row.layer_id]
            row.profit_full = round(pf, 4)
            row.profit_line = round(pl, 4)
            row.accretive_full = _accretive(pf, row.retro_cost_full, has_covers=has_covers)
            row.accretive_line = _accretive(pl, row.retro_cost_line, has_covers=has_covers)

    sign = -1.0 if subject_is_hedge else 1.0
    _reproject_marginal_case(
        horizon.gross_full,
        delta_book_el=sign * delta_el_full,
        delta_book_rip=sign * delta_rip_full,
        delta_profit=delta_profit_full,
    )
    _reproject_marginal_case(
        horizon.gross_line,
        delta_book_el=sign * delta_el_line,
        delta_book_rip=sign * delta_rip_line,
        delta_profit=delta_profit_line,
    )
    _reproject_marginal_case(
        horizon.net_full,
        delta_book_el=sign * delta_el_full,
        delta_book_rip=sign * delta_rip_full,
        delta_profit=delta_profit_full,
    )
    _reproject_marginal_case(
        horizon.net_line,
        delta_book_el=sign * delta_el_line,
        delta_book_rip=sign * delta_rip_line,
        delta_profit=delta_profit_line,
    )


def _reproject_response(
    entry: _CachedAnalyticsEntry,
    *,
    subject_id: str,
    new_subject_fits: list[Any],
) -> DealAnalyticsResponse:
    out = entry.response.model_copy(deep=True)
    adj = out.views.get(ViewOfRisk.ADJUSTED.value)
    if adj is None:
        return out

    base_by_node = {b.node_id: b for b in entry.layer_baselines}
    layer_profits: dict[str, tuple[float, float]] = {}

    old_prog_el_full = float(adj.programme_full.expected_loss)
    old_prog_el_line = float(adj.programme_line.expected_loss)
    old_prog_rip_full = float(adj.programme_full.expected_rip)
    old_prog_rip_line = float(adj.programme_line.expected_rip)
    old_prog_profit_full = float(adj.programme_full.expected_profit)
    old_prog_profit_line = float(adj.programme_line.expected_profit)

    new_prog_el_full = 0.0
    new_prog_el_line = 0.0
    new_prog_rip_full = 0.0
    new_prog_rip_line = 0.0
    new_prog_prem_full = 0.0
    new_prog_prem_line = 0.0
    new_prog_brok_full = 0.0
    new_prog_brok_line = 0.0

    for n_ep in adj.nodes:
        b = base_by_node.get(n_ep.node_id)
        if b is None:
            continue
        delta_1x = _experience_delta(
            subject_id,
            b.node_id,
            1.0,
            fits=new_subject_fits,
            active_vendor=entry.active_vendor,
        )
        new_el_1x = max(0.0, b.model_el_1x + float(delta_1x or 0.0)) if delta_1x is not None else b.model_el_1x
        new_rip_1x = economics_expected_rip(
            b.raw_rip_1x,
            b.model_el_1x,
            new_el_1x,
            max_rip=b.max_rip_1x,
            rip_rate_per_loss=b.rip_rate_per_loss,
            view=ViewOfRisk.ADJUSTED.value,
            is_hedge=entry.subject_is_hedge,
        )
        new_el_line = new_el_1x * b.line_share
        new_rip_line = new_rip_1x * b.line_share
        if entry.subject_is_hedge:
            pf = new_el_1x - b.prem_1x - new_rip_1x
            pl = new_el_line - b.line_premium - new_rip_line
            brok_1x = 0.0
            brok_line = 0.0
        else:
            brok_1x = b.prem_1x * b.brokerage_pct
            brok_line = b.line_premium * b.brokerage_pct
            pf = b.prem_1x - brok_1x + new_rip_1x - new_el_1x
            pl = b.line_premium - brok_line + new_rip_line - new_el_line

        n_ep.full.expected_loss = round(new_el_1x, 4)
        n_ep.full.expected_rip = round(new_rip_1x, 4)
        n_ep.full.expected_profit = round(pf, 4)
        n_ep.line.expected_loss = round(new_el_line, 4)
        n_ep.line.expected_rip = round(new_rip_line, 4)
        n_ep.line.expected_profit = round(pl, 4)

        if b.in_programme_rollup:
            layer_profits[b.node_id] = (pf, pl)
            new_prog_el_full += new_el_1x
            new_prog_el_line += new_el_line
            new_prog_rip_full += new_rip_1x
            new_prog_rip_line += new_rip_line
            new_prog_prem_full += b.prem_1x
            new_prog_prem_line += b.line_premium
            new_prog_brok_full += brok_1x
            new_prog_brok_line += brok_line

    if entry.subject_is_hedge:
        new_prog_profit_full = new_prog_el_full - new_prog_prem_full - new_prog_rip_full
        new_prog_profit_line = new_prog_el_line - new_prog_prem_line - new_prog_rip_line
    else:
        new_prog_profit_full = new_prog_prem_full - new_prog_brok_full + new_prog_rip_full - new_prog_el_full
        new_prog_profit_line = new_prog_prem_line - new_prog_brok_line + new_prog_rip_line - new_prog_el_line

    adj.programme_full.expected_loss = round(new_prog_el_full, 4)
    adj.programme_full.expected_rip = round(new_prog_rip_full, 4)
    adj.programme_full.expected_profit = round(new_prog_profit_full, 4)
    adj.programme_line.expected_loss = round(new_prog_el_line, 4)
    adj.programme_line.expected_rip = round(new_prog_rip_line, 4)
    adj.programme_line.expected_profit = round(new_prog_profit_line, 4)

    delta_el_full = new_prog_el_full - old_prog_el_full
    delta_el_line = new_prog_el_line - old_prog_el_line
    delta_rip_full = new_prog_rip_full - old_prog_rip_full
    delta_rip_line = new_prog_rip_line - old_prog_rip_line
    delta_profit_full = new_prog_profit_full - old_prog_profit_full
    delta_profit_line = new_prog_profit_line - old_prog_profit_line

    for horizon in (adj.current, adj.planned):
        _reproject_horizon(
            horizon,
            subject_is_hedge=entry.subject_is_hedge,
            layer_profits=layer_profits,
            prog_profit_full=new_prog_profit_full,
            prog_profit_line=new_prog_profit_line,
            delta_el_full=delta_el_full,
            delta_el_line=delta_el_line,
            delta_rip_full=delta_rip_full,
            delta_rip_line=delta_rip_line,
            delta_profit_full=delta_profit_full,
            delta_profit_line=delta_profit_line,
        )

    has_active_mix = active_experience_mix(
        subject_id,
        fits=new_subject_fits,
        active_vendor=entry.active_vendor,
    )
    if has_active_mix and _EXPERIENCE_MIX_NOTE not in out.limitations:
        out.limitations.append(_EXPERIENCE_MIX_NOTE)
    elif not has_active_mix and _EXPERIENCE_MIX_NOTE in out.limitations:
        out.limitations = [m for m in out.limitations if m != _EXPERIENCE_MIX_NOTE]
    return out


def get_or_compute_deal_analytics(
    *,
    subject: ProgrammeDeal,
    book: list[ProgrammeDeal],
    yelt: Any,
    industry_yelt: Any,
    yelt_by_sim_id: dict[str, Any] | None,
    book_yelt_by_sim_id: dict[str, Any] | None,
    compute_fn: Callable[[], DealAnalyticsResponse],
) -> DealAnalyticsResponse:
    """Return cached/re-projected Deal Analytics or compute and store in bounded LRU cache."""
    from app.engine.experience_blend import deserialize_experience_fits

    all_fits_raw = serialize_all_experience_fits()
    subj_fits_raw = all_fits_raw.get(subject.programme_id, [])
    other_fits_raw = {k: v for k, v in all_fits_raw.items() if k != subject.programme_id}
    subj_fits_json = json.dumps(subj_fits_raw, sort_keys=True, separators=(",", ":"), default=str)
    primary_vendor = get_primary_rollup_vendor()
    active_vendor = (
        subject.active_model_view.value
        if hasattr(subject.active_model_view, "value")
        else (str(subject.active_model_view) if subject.active_model_view else None)
    )
    key = _structural_key(
        subject=subject,
        book=book,
        yelt=yelt,
        industry_yelt=industry_yelt,
        yelt_by_sim_id=yelt_by_sim_id,
        book_yelt_by_sim_id=book_yelt_by_sim_id,
        other_fits=other_fits_raw,
        primary_vendor=primary_vendor,
    )

    with _LOCK:
        entry = _CACHE.get(key)
        if entry is not None:
            _CACHE.move_to_end(key)

    if entry is not None:
        if entry.subject_fits_json == subj_fits_json:
            return entry.response.model_copy(deep=True)
        if entry.can_reproject:
            parsed_map = deserialize_experience_fits({subject.programme_id: subj_fits_raw})
            new_fits = parsed_map.get(subject.programme_id, [])
            return _reproject_response(entry, subject_id=subject.programme_id, new_subject_fits=new_fits)

    result = compute_fn()
    parsed_map = deserialize_experience_fits({subject.programme_id: subj_fits_raw})
    subj_fits = parsed_map.get(subject.programme_id, [])
    baselines, can_reproject = _extract_layer_baselines(
        subject=subject,
        response=result,
        subject_fits=subj_fits,
        active_vendor=active_vendor,
    )
    new_entry = _CachedAnalyticsEntry(
        response=result.model_copy(deep=True),
        subject_fits_json=subj_fits_json,
        subject_is_hedge=is_hedge_direction(subject.direction),
        active_vendor=active_vendor,
        layer_baselines=baselines,
        can_reproject=can_reproject,
    )
    with _LOCK:
        _CACHE[key] = new_entry
        _CACHE.move_to_end(key)
        cap = _effective_analytics_cache_max()
        while len(_CACHE) > cap:
            _CACHE.popitem(last=False)
    return result
