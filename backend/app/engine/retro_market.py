"""Price a small menu of retro covers from a rate-on-line vs loss-on-line market curve.

Aggregate XL applies the attachment and limit to the portfolio's annual loss.
Catastrophe XL (occurrence) splits that annual loss across catalogue events in
proportion to event size, applies the layer to each event, and sums the year.
A Cat XL year cannot recover more than (1 + reinstatements) occurrence limits.
Its premium is the original rate-on-line premium plus pro-rata reinstatement premium.
The default is one reinstatement at 100% of the original premium.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

try:
    import roaring_lion_engine as rle
except Exception:
    rle = None  # type: ignore[assignment]

from app.engine.ilw import IlwPriceRequest, evaluate_ilw_trial_payouts
from app.engine.occurrence_groups import occurrence_totals
from app.engine.occurrences import occurrence_index
from app.engine.pricing_link import deployed_capital_m
from app.engine.sim_generator import YeltTable, rp_keys_for
from app.models.enums import IlwTriggerType, is_hedge_direction

# Quoted covers sit on a $5m grid. The limit is not a variable inside the linear programme:
# each width is priced on its own expected recovery, so its loss on line, and the rate read
# off the curve, are its own. $5m steps keep that menu finite. The widest cover stays $50m.
RETRO_QUOTE_STEP_M = 5.0
# A Modal worker with an older revision predates contiguous non-overlapping tower stacking
# and tower-safe repricing. Rev 3 keeps each layer's attachment and drops it only by limit
# already eroded underneath. Rev 4 prices Cat XL on the active book's perils, releases
# quota-share collateral, and accepts proportional and ILW package layers. Rev 5
# prices the bound book without following a link into an expired prior-year layer.
# Rev 6 counts only Bound layers on a Bound deal, so a priced layer left unbound
# stays out of the retro book and the UNL snapshot. Rev 7 reads collateral yield,
# the management fee, the performance fee, and the hurdle from fund settings.
# Each is 0% until saved, so the retro waterfall no longer assumes 4.5%, 1.5%,
# 15%, or 8%. Rev 8 is the same shared figure revision as the solver: signed
# retro net, unknown expected loss when the loss file is missing, and no silent
# 100% share, unlimited reinstatement, or 25% cession. Rev 9 keeps the overlay
# ILW recovery on assumed layers, so a bound outwards hedge no longer shares it.
# Rev 10 returns the overlay recovery that no layer absorbs as its own line.
RETRO_ENGINE_REV = 10
RETRO_MIN_LIMIT_M = 5.0
RETRO_MAX_LIMIT_M = 50.0
RETRO_LIMITS_M = tuple(
    float(RETRO_MIN_LIMIT_M + i * RETRO_QUOTE_STEP_M)
    for i in range(int(round((RETRO_MAX_LIMIT_M - RETRO_MIN_LIMIT_M) / RETRO_QUOTE_STEP_M)) + 1)
)
RETRO_ATTACH_RETURN_PERIODS = (5.0, 10.0)
# One reinstatement pays the occurrence limit once more. The rate is a percent of the original premium.
DEFAULT_CAT_XL_REINSTATEMENTS = 1.0
DEFAULT_CAT_XL_REINSTATEMENT_PCT = 100.0

DEFAULT_CURVES: dict[str, list[tuple[float, float]]] = {
    "AGGREGATE": [(5.0, 6.0), (15.0, 14.0), (30.0, 28.0), (50.0, 45.0)],
    "OCCURRENCE": [(5.0, 10.0), (15.0, 22.0), (30.0, 40.0), (50.0, 65.0)],
}


def interpolate_rol_pct(points: list[tuple[float, float]], lol_pct: float) -> float:
    """Linear rate-on-line (percent) for a loss-on-line (percent). Endpoints are held flat."""
    pts = sorted(((float(x), float(y)) for x, y in points), key=lambda p: p[0])
    if not pts:
        return 0.0
    if lol_pct <= pts[0][0]:
        return pts[0][1]
    if lol_pct >= pts[-1][0]:
        return pts[-1][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= lol_pct <= x1:
            span = x1 - x0
            if span <= 1e-9:
                return y1
            return y0 + (lol_pct - x0) / span * (y1 - y0)
    return pts[-1][1]


def loss_at_return_period(annual: np.ndarray, return_period: float) -> float:
    """Annual loss exceeded in about 1-in-`return_period` years."""
    if annual.size == 0 or return_period <= 1.0:
        return 0.0
    return float(np.quantile(annual, 1.0 - 1.0 / float(return_period)))


def aggregate_recovery(annual: np.ndarray, attachment: float, limit: float) -> np.ndarray:
    return np.clip(annual - float(attachment), 0.0, float(limit))


def cat_xl_terms(req: Any) -> tuple[float, float]:
    """Reinstatement count and rate for market Cat XL.

    The rate is a fraction of the original premium (1.0 means 100%). Omitted values
    are one reinstatement at 100%. Aggregate XL does not use these terms.
    """
    count = getattr(req, "cat_xl_reinstatements", None)
    pct = getattr(req, "cat_xl_reinstatement_pct", None)
    reinstatements = DEFAULT_CAT_XL_REINSTATEMENTS if count is None else max(0.0, float(count))
    rate_pct = DEFAULT_CAT_XL_REINSTATEMENT_PCT if pct is None else max(0.0, float(pct))
    return reinstatements, rate_pct / 100.0


def annual_occurrence_cap(limit: float, reinstatements: float) -> float:
    """Most a Cat XL can pay in one year: the original limit, plus each reinstatement."""
    return (1.0 + max(0.0, float(reinstatements))) * float(limit)


def cap_occurrence_year(recovery: np.ndarray, limit: float, reinstatements: float) -> np.ndarray:
    return np.minimum(np.asarray(recovery, dtype=np.float64), annual_occurrence_cap(limit, reinstatements))


def expected_reinstatement_premium(
    annual_recovery: np.ndarray,
    limit: float,
    deposit: float,
    reinstatements: float,
    rate: float,
) -> float:
    """Expected pro-rata reinstatement premium on top of the original premium.

    Using the limit is what reinstates it. The premium is charged on limit used,
    up to `reinstatements` full limits, at `rate` times the original premium.
    The last limit is not reinstated, so it does not add further premium.
    """
    if limit <= 1e-12 or deposit == 0.0 or rate <= 0.0 or reinstatements <= 0.0:
        return 0.0
    reinstatable = max(0.0, float(reinstatements)) * float(limit)
    used = np.minimum(np.asarray(annual_recovery, dtype=np.float64), reinstatable)
    return float(np.mean(used) / float(limit) * float(rate) * float(deposit))


def occurrence_year_recovery(
    trials: np.ndarray,
    event_subject: np.ndarray,
    attachment: float,
    limit: float,
    n_years: int,
    reinstatements: float,
) -> np.ndarray:
    """Per-event occurrence recovery, summed by year and capped at (1 + reinstatements) limits."""
    per_event = np.clip(event_subject - float(attachment), 0.0, float(limit))
    annual = np.bincount(trials, weights=per_event, minlength=int(n_years)).astype(np.float64)
    return cap_occurrence_year(annual, limit, reinstatements)


def _occurrence_keys(yelt: Any) -> dict[str, np.ndarray | None]:
    """Event id and day columns of a loss table, as keyword arguments for `_event_subject`.

    A `YeltTable` always has both. A table-like object with no event ids (a hand-built one in
    a test) has one row per event already, so it is split per row.
    """
    return {
        "event_ids": getattr(yelt, "event_ids", None),
        "day_of_year": getattr(yelt, "day_of_year", None),
    }


def _event_subject(
    annual: np.ndarray,
    trial_ids: np.ndarray,
    event_losses: np.ndarray,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Split each year's subject across catalogue occurrences in proportion to occurrence size.

    Rows sharing `(trial_id, event_id, day_of_year)` are one occurrence. The grouping is
    worked out once per table and reused (`app.engine.occurrences`).
    """
    if event_losses.size == 0 or trial_ids.size == 0:
        return None
    trials = trial_ids.astype(np.int64) - 1
    weights = np.maximum(event_losses.astype(np.float64, copy=False), 0.0)
    if event_ids is not None and event_ids.size == trial_ids.size and trial_ids.size > 1:
        if day_of_year is not None and day_of_year.size != trial_ids.size:
            day_of_year = None
        index = occurrence_index(trial_ids, event_ids, day_of_year)
        if not index.is_plain:
            trials = index.occ_trial
            weights = index.totals(weights)
    trial_total = np.bincount(trials, weights=weights, minlength=int(annual.shape[0]))
    denom = trial_total[trials]
    share = np.divide(weights, denom, out=np.zeros(weights.shape, dtype=np.float64), where=denom > 1e-12)
    ev_subj = share * annual[trials]
    # Preserve own-table deal losses in trials where Master has $0 (`H-09.3`): without this,
    # denom == 0 drops that trial's positive annual loss to $0 in market Cat XL pricing.
    orphan = np.flatnonzero((annual > 1e-12) & (trial_total <= 1e-12))
    if orphan.size > 0:
        trials = np.concatenate([trials, orphan.astype(np.int64)])
        ev_subj = np.concatenate([ev_subj, annual[orphan].astype(np.float64)])
    return trials, ev_subj


def active_book_event_losses(yelt: YeltTable, items: list[dict[str, Any]] | None) -> np.ndarray:
    """Event weights of the perils the assumed book actually writes.

    Cat XL splits a year's subject in proportion to these weights. An event from a
    peril the book does not write does not take a share of that subject. When the
    book has no peril tags, or none of them appear in the catalogue, the full
    catalogue is kept so a cover is not priced against a zero event split.
    """
    losses = np.asarray(yelt.losses, dtype=np.float64)
    if not items:
        return losses
    keys: set[str] = set()
    for it in items:
        if it.get("retro_market") or is_hedge_direction(it.get("direction")):
            continue
        for key in it.get("region_perils") or []:
            text = str(key or "").strip()
            if text and text.upper() != "ALL":
                keys.add(text)
    if not keys:
        return losses
    key_to_id = {str(k).strip().upper(): idx for idx, k in enumerate(rp_keys_for(yelt))}
    ids = {key_to_id[key.upper()] for key in keys if key.upper() in key_to_id}
    if not ids:
        return losses
    rp_ids = np.asarray(yelt.rp_ids)
    if rp_ids.shape[0] != losses.shape[0]:
        return losses
    mask = np.isin(rp_ids, list(ids))
    if not bool(np.any(mask)):
        return losses
    filtered = np.where(mask, losses, 0.0)
    if float(np.sum(np.maximum(filtered, 0.0))) <= 1e-12:
        return losses
    return filtered


def occurrence_basis_recovery(
    annual_recovery: np.ndarray,
    subject: np.ndarray,
    trial_ids: np.ndarray,
    event_losses: np.ndarray,
    attachment: float,
    limit: float,
    structure: str,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> np.ndarray:
    """Recovery that offsets the largest event in the year, not the year's total.

    An occurrence cover pays one limit on that event. An aggregate cover's annual
    recovery is shared with the event in proportion to its size, so several events
    in one year do not credit the whole-year recovery against one of them.
    """
    annual_recovery = np.asarray(annual_recovery, dtype=np.float64)
    subject_f = np.asarray(subject, dtype=np.float64)
    n = int(subject_f.shape[0])
    split = _event_subject(subject_f, trial_ids, event_losses, event_ids=event_ids, day_of_year=day_of_year)
    if split is None or float(limit) <= 1e-12:
        return annual_recovery.copy()
    trials, event_subject = split
    if str(structure) == "OCCURRENCE":
        per_event = np.clip(event_subject - float(attachment), 0.0, float(limit))
        out = np.zeros(n, dtype=np.float64)
        if per_event.size:
            np.maximum.at(out, trials, per_event)
        return out
    largest = np.zeros(n, dtype=np.float64)
    if event_subject.size:
        np.maximum.at(largest, trials, event_subject)
    share = np.divide(largest, subject_f, out=np.zeros(n, dtype=np.float64), where=subject_f > 1e-12)
    return annual_recovery * share


def occurrence_recovery(
    annual: np.ndarray,
    trial_ids: np.ndarray,
    event_losses: np.ndarray,
    attachment: float,
    limit: float,
    reinstatements: float | None = None,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> np.ndarray:
    """Occurrence XL on a year whose events share the annual subject in proportion to event size.

    Each event pays at most one occurrence limit. The year pays at most
    (1 + reinstatements) limits. Omitted reinstatements means one, so two limits.
    """
    count = DEFAULT_CAT_XL_REINSTATEMENTS if reinstatements is None else max(0.0, float(reinstatements))
    split = _event_subject(annual, trial_ids, event_losses, event_ids=event_ids, day_of_year=day_of_year)
    if split is None:
        # One event for the year cannot use a reinstatement. The annual cap is at least one limit.
        return aggregate_recovery(annual, attachment, limit)
    trials, event_subject = split
    return occurrence_year_recovery(trials, event_subject, attachment, limit, int(annual.shape[0]), count)


def _curve_points(req: Any) -> dict[str, list[tuple[float, float]]]:
    curves = {k: list(v) for k, v in DEFAULT_CURVES.items()}
    for curve in getattr(req, "retro_market_curves", []) or []:
        structure = str(getattr(curve, "structure", "") or "")
        pts = [(float(p.lol_pct), float(p.rol_pct)) for p in getattr(curve, "points", []) or []]
        if structure in curves and pts:
            curves[structure] = pts
    return curves


def snap_quote_m(value: float) -> float:
    """Nearest multiple of $5m, and never below $5m.

    A tie, such as $7.5m, goes up. The linear programme never sees an attachment of $7.9m.
    """
    step = float(RETRO_QUOTE_STEP_M)
    units = math.floor((float(value) + step / 2.0) / step)
    return float(max(1, units) * step)


def _attachments(subject: np.ndarray) -> list[float]:
    found: list[float] = []
    for rp in RETRO_ATTACH_RETURN_PERIODS:
        att = snap_quote_m(max(0.5, loss_at_return_period(subject, rp)))
        if att not in found:
            found.append(att)
    found.sort()
    return found or [RETRO_QUOTE_STEP_M]


def stack_attachments(attachments: list[float]) -> list[float]:
    """Base attachments plus one step up, so a second layer can start where a first layer exhausts.

    Seeds are moved onto the $5m grid. For each seed, the exhaust of every menu limit is added.
    That exhaust is itself a multiple of $5m. Exhaust points are not stepped up again, so the
    menu stays one tower deep.
    """
    found = [snap_quote_m(a) for a in attachments]
    found = list(dict.fromkeys(found))
    seeds = list(found)
    for att in seeds:
        for lim in RETRO_LIMITS_M:
            nxt = snap_quote_m(float(att) + float(lim))
            if nxt not in found:
                found.append(nxt)
    found.sort()
    return found


def _within_rol(req: Any, rol_pct: float) -> bool:
    lo = getattr(req, "min_retro_rol_pct", None)
    hi = getattr(req, "max_retro_rol_pct", None)
    if lo is not None and rol_pct < float(lo) - 1e-6:
        return False
    if hi is not None and rol_pct > float(hi) + 1e-6:
        return False
    return True


def gross_assumed_annual(items: list[dict[str, Any]], mat: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Gross annual loss of the assumed book before any hedges or market retro."""
    acc = np.zeros(mat.shape[1], dtype=np.float64)
    for i, it in enumerate(items):
        if it.get("retro_market") or is_hedge_direction(it.get("direction")):
            continue
        acc += float(weights[i]) * np.asarray(mat[i], dtype=np.float64)
    return np.maximum(acc, 0.0)


def subject_annual(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    *,
    net_of_hedges: bool = True,
) -> np.ndarray:
    """Annual subject loss for market retro: assumed book net of active in-force hedges."""
    acc = np.zeros(mat.shape[1], dtype=np.float64)
    for i, it in enumerate(items):
        if it.get("retro_market"):
            continue
        if not net_of_hedges and is_hedge_direction(it.get("direction")):
            continue
        acc += float(weights[i]) * np.asarray(mat[i], dtype=np.float64)
    return np.maximum(acc, 0.0)


def _tower_group_key(item: dict[str, Any]) -> str | None:
    """Loss-band tower group for an excess-of-loss retro cover (None for ILW / Quota Share)."""
    if item.get("retro_ilw") or item.get("retro_quota_share"):
        return None
    structure = str(item.get("retro_structure") or item.get("layer_structure") or "AGGREGATE")
    peril_carve = item.get("retro_peril_carve")
    if peril_carve:
        return f"{structure}:peril:{peril_carve}"
    return structure


def non_overlapping_cliques(items: list[dict[str, Any]], retro_idxs: list[int]) -> list[list[int]]:
    """Maximal cliques of same-tower-group retro covers whose [attachment, exhaust) intervals overlap.

    Adding `sum_{i in clique} w_i <= 1.0` keeps the HiGHS solve linear while preventing
    overlapping covers from double-counting recovery on the same loss band.
    """
    by_group: dict[str, list[tuple[int, float, float]]] = {}
    for idx in retro_idxs:
        it = items[idx]
        group = _tower_group_key(it)
        if group is None:
            continue
        att = float(it.get("attachment_m") or it.get("attachment_1x_m") or 0.0)
        lim = float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0)
        if lim > 1e-9:
            by_group.setdefault(group, []).append((idx, att, att + lim))

    cliques: list[set[int]] = []
    for entries in by_group.values():
        if len(entries) < 2:
            continue
        edges = sorted({pt for _, a0, a1 in entries for pt in (a0, a1)})
        for e0, e1 in zip(edges, edges[1:]):
            if e1 - e0 <= 1e-6:
                continue
            mid = 0.5 * (e0 + e1)
            active = {idx for idx, a0, a1 in entries if a0 - 1e-6 <= mid <= a1 + 1e-6}
            if len(active) >= 2:
                cliques.append(active)

    # Deduplicate and keep only maximal cliques (subsets are implied by supersets).
    unique: list[set[int]] = []
    for c in cliques:
        if any(c <= existing for existing in unique):
            continue
        unique = [existing for existing in unique if not existing < c]
        unique.append(c)
    return [sorted(c) for c in unique]


def tower_contiguity_groups(
    items: list[dict[str, Any]], retro_idxs: list[int]
) -> dict[str, dict[float, tuple[list[int], list[int]]]]:
    """Per tower group, map each rounded attachment level to (starting_idxs, exhausting_idxs).

    Together with `non_overlapping_cliques`, enforcing:
        sum_{i in out(a)} y_i - sum_{j in in(a)} y_j <= s_a   (s_a >= 0)
        sum_{a} s_a <= 1
    is necessary and sufficient for the selected covers in each tower group to form either
    the empty set or a single contiguous, gap-free, overlap-free tower where every upper
    layer attaches exactly where the layer below it exhausts.
    """
    by_group: dict[str, list[tuple[int, float, float]]] = {}
    for idx in retro_idxs:
        it = items[idx]
        group = _tower_group_key(it)
        if group is None:
            continue
        att = float(it.get("attachment_m") or it.get("attachment_1x_m") or 0.0)
        lim = float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0)
        if lim > 1e-9:
            by_group.setdefault(group, []).append((idx, round(att, 2), round(att + lim, 2)))

    out: dict[str, dict[float, tuple[list[int], list[int]]]] = {}
    for group, entries in by_group.items():
        if len(entries) < 2:
            continue
        by_att: dict[float, tuple[list[int], list[int]]] = {}
        for idx, att_r, _exh_r in entries:
            by_att.setdefault(att_r, ([], []))[0].append(idx)
        for idx, _att_r, exh_r in entries:
            if exh_r in by_att:
                by_att[exh_r][1].append(idx)
        if len(by_att) >= 2:
            out[group] = by_att
    return out


def retro_tower_violations(items: list[dict[str, Any]], weights: np.ndarray) -> list[str]:
    """Return overlap or gap violations among bought excess-of-loss market retro layers."""
    by_group: dict[str, list[tuple[float, float]]] = {}
    for i, it in enumerate(items):
        if not it.get("retro_market") or it.get("retro_blocked"):
            continue
        if float(weights[i]) <= 1e-3:
            continue
        group = _tower_group_key(it)
        if group is None:
            continue
        att = float(it.get("attachment_m") or it.get("attachment_1x_m") or 0.0)
        lim = float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0)
        if lim > 1e-9:
            by_group.setdefault(group, []).append((att, att + lim))

    violations: list[str] = []
    for group, bands in by_group.items():
        bands.sort(key=lambda b: (b[0], b[1]))
        for (a0, e0), (a1, e1) in zip(bands, bands[1:]):
            if a1 < e0 - 1e-3:
                violations.append(f"overlap:{group}:{a0:.1f}-{e0:.1f}:{a1:.1f}-{e1:.1f}")
            elif a1 > e0 + 0.05:
                violations.append(f"gap:{group}:{e0:.1f}->{a1:.1f}")
    return violations


def _candidate_item(
    *,
    structure: str,
    attachment: float,
    limit: float,
    rol_pct: float,
    recovery: np.ndarray,
    premium: float | None = None,
    reinstatements: float | None = None,
    reinstatement_pct: float | None = None,
) -> dict[str, Any]:
    el = float(np.mean(recovery))
    deposit = float(limit) * float(rol_pct) / 100.0
    if premium is None:
        premium = deposit
    profit = el - premium
    # Deployed capital is the original deposit. Expected reinstatement premium is a cost, not collateral.
    capital = deployed_capital_m(0.0, deposit, is_hedge=True)
    att_label = f"{attachment:.1f}"
    kind = "Cat XL" if structure == "OCCURRENCE" else "Agg XL"
    label = f"Retro {kind} {limit:.0f} xs {att_label}"
    key = f"retro-mkt-{structure.lower()}-{limit:.0f}-xs-{att_label}"
    item = {
        "layer_key": key,
        "programme_id": key,
        "layer_id": key,
        "cedent_name": "Retro Market",
        "programme_name": label,
        "layer_name": label,
        "direction": "EXTERNAL_RETRO",
        "status": "PLANNED",
        "current_share": 0.0,
        # Hedge rows keep limit_1x at 0. The treaty width is cover_limit_m / contract_limit_1x,
        # the same split the ILW and quota-share candidates already use.
        "limit_1x": 0.0,
        "contract_limit_1x": float(limit),
        "prem_1x": premium,
        "net_income_1x": -premium,
        "capital_1x": capital,
        "el_1x": el,
        "profit_1x": profit,
        "rol_pct": float(rol_pct),
        "adequacy_multiple": None,
        "standalone_roc_pct": (profit / capital) * 100.0 if capital > 1e-9 else 0.0,
        "layer_structure": structure,
        "attachment_1x_m": float(attachment),
        "region_perils": [],
        "retro_market": True,
        "retro_structure": structure,
        "attachment_m": float(attachment),
        "cover_limit_m": float(limit),
        "retro_blocked": False,
        "recovery": recovery.astype(np.float32),
    }
    if reinstatements is not None:
        item["reinstatements"] = float(reinstatements)
        item["reinstatement_pct"] = float(0.0 if reinstatement_pct is None else reinstatement_pct)
    return item


def _priced_candidates(
    subject: np.ndarray,
    yelt: YeltTable,
    req: Any,
    *,
    only: list[tuple[str, float, float]] | None = None,
    event_losses: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    """Price covers from one event split. `only` restricts the menu to existing (structure, attachment, limit) rows."""
    if subject.size == 0:
        return []
    curves = _curve_points(req)
    n = int(subject.shape[0])
    reinstatements, rip_rate = cat_xl_terms(req)
    wanted = {(s, round(a, 4), round(lim, 4)) for s, a, lim in only} if only is not None else None
    weights = yelt.losses if event_losses is None else event_losses
    items: list[dict[str, Any]] = []
    if only is not None:
        menu = only
        split = (
            _event_subject(subject, yelt.trial_ids, weights, **_occurrence_keys(yelt))
            if any(s == "OCCURRENCE" for s, _, _ in menu)
            else None
        )
    else:
        structures: list[str] = []
        if getattr(req, "include_retro_agg_xl", True):
            structures.append("AGGREGATE")
        if getattr(req, "include_retro_cat_xl", True):
            structures.append("OCCURRENCE")
        split = (
            _event_subject(subject, yelt.trial_ids, weights, **_occurrence_keys(yelt))
            if "OCCURRENCE" in structures
            else None
        )
        occ_basis = subject
        if split is not None:
            trials_s, ev_s = split
            max_ev = np.zeros(n, dtype=np.float64)
            if ev_s.size:
                np.maximum.at(max_ev, trials_s, ev_s)
            if float(np.max(max_ev)) > 1e-6:
                occ_basis = max_ev
        menu = []
        stack = bool(getattr(req, "retro_stack_layers", False))
        for structure in structures:
            basis = occ_basis if structure == "OCCURRENCE" else subject
            attachments = _attachments(basis)
            if stack:
                attachments = stack_attachments(attachments)
            for attachment in attachments:
                att_r = round(float(attachment), 1)
                for limit in RETRO_LIMITS_M:
                    menu.append((structure, att_r, float(limit)))
    filtered_menu = [
        (structure, attachment, limit)
        for structure, attachment, limit in menu
        if wanted is None or (structure, round(attachment, 4), round(limit, 4)) in wanted
    ]

    # Parallel Rust Rayon batch evaluation for all Cat XL occurrence covers
    occ_recoveries: dict[tuple[float, float], np.ndarray] = {}
    if split is not None and rle is not None and hasattr(rle, "eval_retro_cat_xl_batch"):
        trials, event_subject = split
        occ_specs_keys: list[tuple[float, float]] = []
        occ_specs_args: list[tuple[float, float, float]] = []
        seen_occ: set[tuple[float, float]] = set()
        for structure, attachment, limit in filtered_menu:
            if structure == "OCCURRENCE":
                k = (round(float(attachment), 4), round(float(limit), 4))
                if k not in seen_occ:
                    seen_occ.add(k)
                    occ_specs_keys.append(k)
                    annual_cap = float(limit) * (1.0 + max(0.0, float(reinstatements)))
                    occ_specs_args.append((float(attachment), float(limit), annual_cap))
        if occ_specs_args:
            t_u32 = np.ascontiguousarray(trials + 1, dtype=np.uint32)
            ev_f64 = np.ascontiguousarray(event_subject, dtype=np.float64)
            # `split` already holds one row per occurrence (see `_event_subject`), so the
            # kernel is asked for per-row terms on purpose: no event ids, no day.
            batch_out = rle.eval_retro_cat_xl_batch(t_u32, ev_f64, n, occ_specs_args, None, None)
            for k, arr in zip(occ_specs_keys, batch_out):
                occ_recoveries[k] = np.asarray(arr, dtype=np.float64)

    for structure, attachment, limit in filtered_menu:
        if structure == "OCCURRENCE" and split is not None:
            k = (round(float(attachment), 4), round(float(limit), 4))
            if k in occ_recoveries:
                recovery = occ_recoveries[k]
            else:
                trials, event_subject = split
                recovery = occurrence_year_recovery(trials, event_subject, attachment, limit, n, reinstatements)
        elif structure == "OCCURRENCE":
            recovery = aggregate_recovery(subject, attachment, limit)
        else:
            recovery = aggregate_recovery(subject, attachment, limit)
        el = float(np.mean(recovery))
        lol_pct = (el / limit) * 100.0 if limit > 1e-9 else 0.0
        rol_pct = interpolate_rol_pct(curves.get(structure) or DEFAULT_CURVES["AGGREGATE"], lol_pct)
        if not _within_rol(req, rol_pct):
            items.append({"blocked": True, "structure": structure, "attachment": attachment, "limit": limit, "recovery": recovery})
            continue
        deposit = float(limit) * rol_pct / 100.0
        if structure == "OCCURRENCE":
            rip = expected_reinstatement_premium(recovery, float(limit), deposit, reinstatements, rip_rate)
            item = _candidate_item(
                structure=structure,
                attachment=attachment,
                limit=limit,
                rol_pct=rol_pct,
                recovery=recovery,
                premium=deposit + rip,
                reinstatements=reinstatements,
                reinstatement_pct=rip_rate * 100.0,
            )
        else:
            item = _candidate_item(
                structure=structure,
                attachment=attachment,
                limit=limit,
                rol_pct=rol_pct,
                recovery=recovery,
            )
        items.append(item)
    return items


def _tvar(annual: np.ndarray, return_period: float = 250.0) -> float:
    n = int(annual.shape[0])
    if n == 0:
        return 0.0
    k = max(1, int(round(n / float(return_period))))
    k = min(k, n)
    tail = np.partition(annual, n - k)[n - k :]
    return float(np.mean(tail))


def rank_unl_hedge_ideas(
    events: np.ndarray,
    trial_ids: np.ndarray,
    num_trials: int,
    req: Any,
    in_force_recovery: np.ndarray | None = None,
    *,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> dict[str, Any]:
    """Score single-cover hedge ideas against a fixed UNL snapshot, net of in-force hedges.

    A cover is worth trying when the market premium is at or below its expected recovery.
    A cover is a tail hedge when it costs more than it recovers on average, but removes
    more 1-in-250 loss than that premium. Anything else is left off the list. Each idea is
    scored on its own; the ideas overlap and are not meant to be bought together.

    `events` is one value per loss-table row. Pass `event_ids` and `day_of_year` for the same
    rows so that the rows of one occurrence (one storm in several regions) are added up before
    a Cat XL attaches. Without event ids every row is priced as its own occurrence.
    """
    # A Cat XL pays on the occurrence total, so collapse the rows of each occurrence first.
    occ_trial_ids, occ_events = occurrence_totals(events, trial_ids, event_ids, day_of_year)
    trials = occ_trial_ids.astype(np.int64) - 1
    _gross, annual, event_loss = net_of_in_force(occ_events, occ_trial_ids, int(num_trials), in_force_recovery)
    subject_tv = _tvar(annual, 250.0)
    curves = _curve_points(req)
    reinstatements, rip_rate = cat_xl_terms(req)
    structures: list[str] = []
    if getattr(req, "include_retro_agg_xl", True):
        structures.append("AGGREGATE")
    if getattr(req, "include_retro_cat_xl", True):
        structures.append("OCCURRENCE")
    ideas: list[dict[str, Any]] = []
    considered = 0
    for structure in structures:
        for attachment in _attachments(annual):
            for limit in RETRO_LIMITS_M:
                considered += 1
                if structure == "OCCURRENCE":
                    recovery = occurrence_year_recovery(
                        trials, event_loss, attachment, float(limit), int(num_trials), reinstatements
                    )
                else:
                    recovery = aggregate_recovery(annual, attachment, float(limit))
                el = float(np.mean(recovery))
                lol_pct = (el / float(limit)) * 100.0 if limit > 1e-9 else 0.0
                rol_pct = interpolate_rol_pct(curves.get(structure) or DEFAULT_CURVES["AGGREGATE"], lol_pct)
                if not _within_rol(req, rol_pct):
                    continue
                deposit = float(limit) * rol_pct / 100.0
                if structure == "OCCURRENCE":
                    premium = deposit + expected_reinstatement_premium(
                        recovery, float(limit), deposit, reinstatements, rip_rate
                    )
                else:
                    premium = deposit
                profit = el - premium
                relief = subject_tv - _tvar(annual - recovery, 250.0)
                if profit >= -1e-4:
                    verdict = "WORTH_TRYING"
                elif relief > premium + 1e-4:
                    verdict = "TAIL_HEDGE"
                else:
                    continue
                ideas.append(
                    {
                        "structure": structure,
                        "limit_m": float(limit),
                        "attachment_m": float(attachment),
                        "lol_pct": round(lol_pct, 2),
                        "rol_pct": round(rol_pct, 2),
                        "premium_m": round(premium, 4),
                        "expected_recovery_m": round(el, 4),
                        "expected_profit_m": round(profit, 4),
                        "tvar250_relief_m": round(relief, 4),
                        "verdict": verdict,
                        "reinstatements": reinstatements if structure == "OCCURRENCE" else None,
                        "reinstatement_pct": rip_rate * 100.0 if structure == "OCCURRENCE" else None,
                    }
                )
    ideas.sort(key=lambda idea: (idea["verdict"] != "WORTH_TRYING", -idea["expected_profit_m"], -idea["tvar250_relief_m"]))
    # Spend and layer-count limits belong to the package; ideas are shown one cover at a time.
    ideas = ideas[:MAX_IDEAS]
    return {
        "subject_expected_loss_m": round(float(np.mean(annual)), 4),
        "subject_tvar250_m": round(subject_tv, 4),
        "considered": considered,
        "ideas": ideas,
    }


PACKAGE_LINES = (0.25, 0.5, 1.0)
PACKAGE_ATTACH_RETURN_PERIODS = (5.0, 10.0, 25.0)
DEFAULT_PACKAGE_LAYERS = 3
DEFAULT_COST_OF_CAPITAL_PCT = 10.0
MAX_IDEAS = 6


def net_of_in_force(
    events: np.ndarray,
    trial_ids: np.ndarray,
    num_trials: int,
    in_force_recovery: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Gross annual, net annual and net event losses after the in-force hedges recover.

    In-force recoveries are annual, so each year's events are scaled by that year's net-to-gross ratio.
    """
    trials = trial_ids.astype(np.int64) - 1
    event_loss = np.maximum(np.asarray(events, dtype=np.float64), 0.0)
    gross = np.bincount(trials, weights=event_loss, minlength=int(num_trials)).astype(np.float64)
    if in_force_recovery is None or not np.any(in_force_recovery):
        return gross, gross, event_loss
    net = np.maximum(gross - np.asarray(in_force_recovery, dtype=np.float64), 0.0)
    ratio = np.divide(net, gross, out=np.zeros_like(gross), where=gross > 1e-12)
    return gross, net, event_loss * ratio[trials]


def risk_summary(annual: np.ndarray) -> dict[str, float]:
    return {
        "expected_loss_m": round(float(np.mean(annual)) if annual.size else 0.0, 4),
        "var100_m": round(loss_at_return_period(annual, 100.0), 4),
        "tvar250_m": round(_tvar(annual, 250.0), 4),
    }


def _package_attachments(values: np.ndarray) -> list[float]:
    found: list[float] = []
    for rp in PACKAGE_ATTACH_RETURN_PERIODS:
        att = snap_quote_m(max(0.5, loss_at_return_period(values, rp)))
        if att not in found:
            found.append(att)
    found.sort()
    return found or [RETRO_QUOTE_STEP_M]


def _overlaps(a0: float, a1: float, b0: float, b1: float) -> bool:
    return a0 < b1 - 1e-6 and b0 < a1 - 1e-6


def build_hedge_package(
    events: np.ndarray,
    trial_ids: np.ndarray,
    num_trials: int,
    req: Any,
    in_force_recovery: np.ndarray | None = None,
    *,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> dict[str, Any]:
    """One retro purchase to consider, built a layer at a time on the book net of in-force hedges.

    Each step adds the cover, line size and attachment with the largest value of
    `cost of capital x 1-in-250 relief - net cost` (net cost is premium less expected recovery), and
    stops once no cover frees capital for less than it costs to hold.
    Covers of one structure never overlap, so they stack into a tower; a cover can attach where the
    previous one exhausts. Cat XL covers inure to the benefit of Agg XL covers, which are priced on the
    annual loss left after the Cat XL recoveries.

    `events` is one value per loss-table row. Pass `event_ids` and `day_of_year` for the same
    rows so that the rows of one occurrence are added up before the largest event is taken
    and before a Cat XL attaches. Without event ids every row is its own occurrence.
    """
    n = int(num_trials)
    # Cat XL attachments and recoveries are set on occurrence totals, not on single rows.
    occ_trial_ids, occ_events = occurrence_totals(events, trial_ids, event_ids, day_of_year)
    trials = occ_trial_ids.astype(np.int64) - 1
    gross, net, ev_net = net_of_in_force(occ_events, occ_trial_ids, n, in_force_recovery)
    curves = _curve_points(req)
    reinstatements, rip_rate = cat_xl_terms(req)
    structures: list[str] = []
    if getattr(req, "include_retro_cat_xl", True):
        structures.append("OCCURRENCE")
    if getattr(req, "include_retro_agg_xl", True):
        structures.append("AGGREGATE")

    max_layers = getattr(req, "max_retro_layers", None)
    max_layers = DEFAULT_PACKAGE_LAYERS if max_layers is None else int(max_layers)
    min_layers = int(getattr(req, "min_retro_layers", None) or 0)
    max_spend = getattr(req, "max_retro_premium_m", None)
    min_spend = float(getattr(req, "min_retro_premium_m", None) or 0.0)
    coc = float(getattr(req, "retro_cost_of_capital_pct", DEFAULT_COST_OF_CAPITAL_PCT)) / 100.0

    max_event = np.zeros(n, dtype=np.float64)
    if ev_net.size:
        np.maximum.at(max_event, trials, ev_net)
    base_atts = {"OCCURRENCE": _package_attachments(max_event), "AGGREGATE": _package_attachments(net)}

    cat_cache: dict[tuple[float, float], np.ndarray] = {}

    def cat_recovery(att: float, lim: float) -> np.ndarray:
        key = (round(att, 4), round(lim, 4))
        if key not in cat_cache:
            cat_cache[key] = occurrence_year_recovery(trials, ev_net, att, lim, n, reinstatements)
        return cat_cache[key]

    def evaluate(layers: list[tuple[str, float, float, float]]) -> dict[str, Any] | None:
        cat_total = np.zeros(n, dtype=np.float64)
        priced: list[dict[str, Any]] = []
        for structure, att, lim, line in layers:
            if structure != "OCCURRENCE":
                continue
            rec = cat_recovery(att, lim)
            cat_total += line * rec
            priced.append({"structure": structure, "attachment": att, "limit": lim, "line": line, "rec": rec})
        agg_subject = np.maximum(net - cat_total, 0.0)
        agg_total = np.zeros(n, dtype=np.float64)
        for structure, att, lim, line in layers:
            if structure != "AGGREGATE":
                continue
            rec = aggregate_recovery(agg_subject, att, lim)
            agg_total += line * rec
            priced.append({"structure": structure, "attachment": att, "limit": lim, "line": line, "rec": rec})
        premium = 0.0
        for p in priced:
            el = float(np.mean(p["rec"]))
            lol = (el / p["limit"]) * 100.0 if p["limit"] > 1e-9 else 0.0
            rol = interpolate_rol_pct(curves.get(p["structure"]) or DEFAULT_CURVES["AGGREGATE"], lol)
            if not _within_rol(req, rol):
                return None
            deposit = p["limit"] * rol / 100.0
            if p["structure"] == "OCCURRENCE":
                rip = expected_reinstatement_premium(p["rec"], p["limit"], deposit, reinstatements, rip_rate)
            else:
                rip = 0.0
            p.update(el=el, lol=lol, rol=rol, premium=p["line"] * (deposit + rip))
            premium += p["premium"]
        if max_spend is not None and premium > float(max_spend) + 1e-6:
            return None
        recovery = cat_total + agg_total
        retained = net - recovery
        return {
            "priced": priced,
            "premium": premium,
            "recovery": recovery,
            "retained": retained,
            "cost": premium - float(np.mean(recovery)),
            "tvar": _tvar(retained, 250.0),
        }

    def menu(chosen: list[tuple[str, float, float, float]]) -> list[tuple[str, float, float, float]]:
        out: list[tuple[str, float, float, float]] = []
        for structure in structures:
            mine = [(a, a + lim) for s, a, lim, _ in chosen if s == structure]
            atts = set(base_atts[structure]) | {snap_quote_m(a1) for _, a1 in mine}
            for att in sorted(atts):
                for lim in RETRO_LIMITS_M:
                    if any(_overlaps(att, att + lim, a0, a1) for a0, a1 in mine):
                        continue
                    for line in PACKAGE_LINES:
                        out.append((structure, float(att), float(lim), float(line)))
        return out

    chosen: list[tuple[str, float, float, float]] = []
    steps: list[dict[str, float]] = []
    state = {"premium": 0.0, "recovery": np.zeros(n), "retained": net, "cost": 0.0, "tvar": _tvar(net, 250.0), "priced": []}
    considered: set[tuple[str, float, float, float]] = set()
    while len(chosen) < max_layers and structures:
        best: tuple[float, tuple[str, float, float, float], dict[str, Any]] | None = None
        for cand in menu(chosen):
            considered.add(cand)
            trial = evaluate(chosen + [cand])
            if trial is None:
                continue
            score = coc * (state["tvar"] - trial["tvar"]) - (trial["cost"] - state["cost"])
            if best is None or score > best[0] + 1e-9:
                best = (score, cand, trial)
        if best is None:
            break
        needs_more = len(chosen) < min_layers or state["premium"] < min_spend - 1e-6
        if best[0] <= 1e-4 and not needs_more:
            break
        steps.append({"tvar250_relief_m": state["tvar"] - best[2]["tvar"], "score": best[0]})
        chosen.append(best[1])
        state = best[2]

    stack_pos: dict[str, int] = {}
    layers_out: list[dict[str, Any]] = []
    order = sorted(range(len(chosen)), key=lambda i: (chosen[i][0] != "OCCURRENCE", chosen[i][1]))
    priced_by_key = {(p["structure"], p["attachment"], p["limit"]): p for p in state["priced"]}
    for i in order:
        structure, att, lim, line = chosen[i]
        p = priced_by_key[(structure, att, lim)]
        stack_pos[structure] = stack_pos.get(structure, 0) + 1
        rec = p["rec"]
        # A Cat XL limit applies per event, so it is exhausted only when one event uses all of it.
        exhausted = max_event >= att + lim - 1e-6 if structure == "OCCURRENCE" else rec >= lim - 1e-6
        layers_out.append(
            {
                "structure": structure,
                "stack_position": stack_pos[structure],
                "added_step": i + 1,
                "attachment_m": round(att, 4),
                "limit_m": round(lim, 4),
                "exhaust_m": round(att + lim, 4),
                "line_pct": round(line * 100.0, 2),
                "line_limit_m": round(line * lim, 4),
                "lol_pct": round(p["lol"], 2),
                "rol_pct": round(p["rol"], 2),
                "premium_m": round(p["premium"], 4),
                "expected_recovery_m": round(line * p["el"], 4),
                "net_cost_m": round(p["premium"] - line * p["el"], 4),
                "tvar250_relief_m": round(steps[i]["tvar250_relief_m"], 4),
                "attach_probability_pct": round(float(np.mean(rec > 1e-9)) * 100.0, 2),
                "exhaust_probability_pct": round(float(np.mean(exhausted)) * 100.0, 2),
                "reinstatements": reinstatements if structure == "OCCURRENCE" else None,
                "reinstatement_pct": rip_rate * 100.0 if structure == "OCCURRENCE" else None,
            }
        )

    current = risk_summary(net)
    after = risk_summary(state["retained"])
    notes: list[str] = []
    if not structures:
        notes.append("Neither Agg XL nor Cat XL is switched on.")
    elif not chosen:
        notes.append("Nothing on these curves frees 1-in-250 capital for less than the cost of holding it.")
    if chosen and min_spend > 0 and state["premium"] < min_spend - 1e-6:
        notes.append("The minimum spend could not be reached within the layer, ROL and spend limits.")
    if chosen and len(chosen) < min_layers:
        notes.append("The minimum layer count could not be reached within the ROL and spend limits.")
    if chosen and steps and any(s["score"] <= 1e-4 for s in steps):
        notes.append("Some layers were added only to meet the minimum spend or layer count; they cost more than the capital they free.")
    return {
        "layers": layers_out,
        "premium_m": round(state["premium"], 4),
        "expected_recovery_m": round(float(np.mean(state["recovery"])), 4),
        "net_cost_m": round(state["cost"], 4),
        "line_limit_m": round(sum(line * lim for _, _, lim, line in chosen), 4),
        "gross": risk_summary(gross),
        "current": current,
        "after": after,
        "tvar250_relief_m": round(current["tvar250_m"] - after["tvar250_m"], 4),
        "var100_relief_m": round(current["var100_m"] - after["var100_m"], 4),
        "considered": len(considered),
        "cost_of_capital_pct": round(coc * 100.0, 4),
        "notes": notes,
    }


def build_quota_share_retro_item(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    req: Any,
) -> dict[str, Any] | None:
    """Whole-account Quota Share / Sidecar cession co-optimized linearly with inwards lines.

    At 100% cession (bounded by `retro_qs_max_cession_pct / 100`), recovers 100% of assumed
    losses in exchange for ceding (1 - ceding_commission) of assumed gross premium.
    """
    max_cess = float(getattr(req, "retro_qs_max_cession_pct", 25.0) or 0.0) / 100.0
    if max_cess <= 1e-6:
        return None
    comm = float(getattr(req, "retro_qs_ceding_commission_pct", 25.0) or 0.0) / 100.0
    assumed_idxs = [i for i, it in enumerate(items) if not it.get("retro_market") and not is_hedge_direction(it.get("direction"))]
    if not assumed_idxs:
        return None

    subject = gross_assumed_annual(items, mat, weights)
    if subject.size == 0 or float(np.max(subject)) <= 1e-6:
        return None
    gross_prem = sum(float(weights[i]) * float(items[i].get("prem_1x") or 0.0) for i in assumed_idxs)
    gross_lim = sum(float(weights[i]) * float(items[i].get("limit_1x") or 0.0) for i in assumed_idxs)
    if gross_prem <= 1e-6:
        return None

    ceded_prem_1x = gross_prem * (1.0 - comm)
    el_1x = float(np.mean(subject))
    profit_1x = el_1x - ceded_prem_1x
    cap_1x = quota_share_capital_1x(ceded_prem_1x, _released_assumed_collateral(items, weights, assumed_idxs))
    rol_pct = (ceded_prem_1x / gross_lim * 100.0) if gross_lim > 1e-9 else 0.0
    sa_roc = (profit_1x / cap_1x * 100.0) if cap_1x > 1e-9 else 0.0

    return {
        "layer_key": "retro-mkt::QUOTA_SHARE::whole-account",
        "programme_id": "retro-mkt-qs",
        "layer_id": "qs-whole-account",
        "cedent_name": "Retro Sidecar / QS",
        "programme_name": f"Whole-Account Quota Share ({comm * 100:.0f}% comm)",
        "layer_name": f"Quota Share (up to {max_cess * 100:.0f}% · {comm * 100:.0f}% comm)",
        "direction": "EXTERNAL_RETRO",
        "status": "QUOTED",
        "current_share": 0.0,
        "limit_1x": 0.0,
        "contract_limit_1x": round(gross_lim, 4),
        "cover_limit_m": round(gross_lim, 4),
        "prem_1x": round(ceded_prem_1x, 6),
        "net_income_1x": round(-ceded_prem_1x, 6),
        "capital_1x": round(cap_1x, 6),
        "el_1x": round(el_1x, 6),
        "profit_1x": round(profit_1x, 6),
        "rol_pct": round(rol_pct, 4),
        "adequacy_multiple": None,
        "standalone_roc_pct": round(sa_roc, 4),
        "layer_structure": "PROPORTIONAL",
        "retro_structure": "PROPORTIONAL",
        "retro_market": True,
        "retro_quota_share": True,
        "retro_max_share": max_cess,
        "attachment_m": 0.0,
        "attachment_1x_m": 0.0,
        "region_perils": ["ALL"],
        "recovery": subject,
    }


_MULTI_PERIL_ILW_MENU: tuple[tuple[str, str, float, float, float], ...] = (
    ("US-FL-WS", "FL Wind $40B Binary ILW", 40.0, 25.0, 0.20),
    ("US-TX-WS", "TX/Gulf Wind $35B Binary ILW", 35.0, 25.0, 0.18),
    ("US-CA-EQ", "CA Quake $30B Binary ILW", 30.0, 25.0, 0.14),
    ("EU-DE-WS", "EU Wind $25B Binary ILW", 25.0, 20.0, 0.12),
    ("JP-KANTO-EQ", "Japan Quake $30B Binary ILW", 30.0, 20.0, 0.13),
)


def build_multi_peril_ilw_items(
    ind_yelt: YeltTable | None,
    *,
    currency: str = "USD",
) -> list[dict[str, Any]]:
    """Multi-peril industry-index ILW candidates (100% exact linear variables on the 100k YELT).

    Limits are FX-converted from USD into `currency` (`H-10.1`) while industry triggers stay in $B USD.
    """
    if ind_yelt is None or ind_yelt.num_trials == 0:
        return []
    from app.services.currency import fx_rate

    lim_fx = fx_rate("USD", (currency or "USD").strip().upper() or "USD")
    out: list[dict[str, Any]] = []
    for rp_key, label, trigger_bn, limit_usd, rol in _MULTI_PERIL_ILW_MENU:
        limit_m = round(float(limit_usd) * lim_fx, 4)
        ilw_req = IlwPriceRequest(
            name=label,
            industry_sim_set_id=ind_yelt.sim_set_id,
            region_perils=[rp_key],
            trigger_type=IlwTriggerType.BINARY,
            trigger_bn=trigger_bn,
            exhaustion_bn=None,
            limit_m=limit_m,
            rol=rol,
        )
        payout, _, _ = evaluate_ilw_trial_payouts(ind_yelt, ilw_req)
        el_1x = float(np.mean(payout))
        if el_1x <= 1e-6:
            continue
        prem_1x = limit_m * rol
        profit_1x = el_1x - prem_1x
        cap_1x = deployed_capital_m(limit_m, prem_1x, is_hedge=True)
        sa_roc = (profit_1x / cap_1x * 100.0) if cap_1x > 1e-9 else 0.0
        out.append(
            {
                "layer_key": f"retro-mkt::ILW::{rp_key}::{int(trigger_bn)}B",
                "programme_id": f"retro-mkt-ilw-{rp_key.lower()}",
                "layer_id": f"ilw-{rp_key.lower()}-{int(trigger_bn)}b",
                "cedent_name": "Industry Index ILW",
                "programme_name": label,
                "layer_name": f"{label} (${limit_m:.0f}M @ {rol * 100:.0f}% ROL)",
                "direction": "EXTERNAL_RETRO",
                "status": "QUOTED",
                "current_share": 0.0,
                "limit_1x": 0.0,
                "contract_limit_1x": limit_m,
                "cover_limit_m": limit_m,
                "prem_1x": round(prem_1x, 6),
                "net_income_1x": round(-prem_1x, 6),
                "capital_1x": round(cap_1x, 6),
                "el_1x": round(el_1x, 6),
                "profit_1x": round(profit_1x, 6),
                "rol_pct": round(rol * 100.0, 4),
                "adequacy_multiple": None,
                "standalone_roc_pct": round(sa_roc, 4),
                "layer_structure": "ILW",
                "retro_structure": "ILW",
                "retro_market": True,
                "retro_ilw": True,
                "attachment_m": trigger_bn,
                "attachment_1x_m": trigger_bn,
                "region_perils": [rp_key],
                "recovery": payout,
            }
        )
    return out


_PERIL_CARVE_BUCKETS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("US-WS", "US Wind UNL Retro", ("US-FL-WS", "US-TX-WS", "US-SE-WS", "US-NE-WS", "US-GC-WS", "US-WS")),
    ("US-EQ", "US Quake UNL Retro", ("US-CA-EQ", "US-PNW-EQ", "US-NM-EQ", "US-EQ")),
    ("EU-WS", "EU Wind UNL Retro", ("EU-DE-WS", "EU-UK-WS", "EU-FR-WS", "EU-WS")),
    ("JP-CAT", "Japan Cat UNL Retro", ("JP-KANTO-EQ", "JP-EQ", "JP-TY-WS", "JP-WS")),
)


def _layer_matches_peril_bucket(region_perils: list[str] | None, prefixes: tuple[str, ...]) -> bool:
    if not region_perils:
        return False
    for rp in region_perils:
        up = str(rp).upper()
        for pref in prefixes:
            if up == pref or up.startswith(pref):
                return True
    return False


def _peril_bucket_subject(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    prefixes: tuple[str, ...],
) -> np.ndarray:
    acc = np.zeros(mat.shape[1], dtype=np.float64)
    for i, it in enumerate(items):
        if it.get("retro_market") or is_hedge_direction(it.get("direction")):
            continue
        if _layer_matches_peril_bucket(it.get("region_perils"), prefixes):
            acc += float(weights[i]) * np.asarray(mat[i], dtype=np.float64)
    return np.maximum(acc, 0.0)


def build_peril_carved_unl_retro_items(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    yelt: YeltTable,
    req: Any,
    *,
    currency: str = "USD",
) -> list[dict[str, Any]]:
    """Build peril-carved UNL Cat XL / Agg XL retro candidates (e.g. US Wind-only, US Quake-only)."""
    if mat.size == 0:
        return []
    from app.services.currency import fx_rate

    lim_fx = fx_rate("USD", (currency or "USD").strip().upper() or "USD")
    step_ccy = RETRO_QUOTE_STEP_M * lim_fx
    curves = _curve_points(req)
    reinstatements, rip_rate = cat_xl_terms(req)
    out: list[dict[str, Any]] = []
    for bucket_key, bucket_label, prefixes in _PERIL_CARVE_BUCKETS:
        sub = _peril_bucket_subject(items, mat, weights, prefixes)
        if sub.size == 0:
            continue
        raw_att_10 = loss_at_return_period(sub, 10.0)
        att_10 = round(round(raw_att_10 / max(step_ccy, 1e-6)) * step_ccy, 4) if abs(lim_fx - 1.0) > 1e-9 else snap_quote_m(raw_att_10)
        if att_10 < step_ccy:
            continue
        for lim_usd in (10.0, 25.0, 50.0):
            lim = round(lim_usd * lim_fx, 4)
            rec = aggregate_recovery(sub, att_10, lim)
            el = float(np.mean(rec))
            if el <= 1e-6:
                continue
            lol_pct = (el / lim) * 100.0
            rol_pct = interpolate_rol_pct(curves.get("AGGREGATE") or DEFAULT_CURVES["AGGREGATE"], lol_pct)
            if not _within_rol(req, rol_pct):
                continue
            deposit = lim * rol_pct / 100.0
            profit = el - deposit
            cap = deployed_capital_m(0.0, deposit, is_hedge=True)
            label = f"{bucket_label} {lim:.0f} xs {att_10:.1f}"
            key = f"retro-mkt-carve-{bucket_key.lower()}-{lim:.0f}-xs-{att_10:.1f}"
            out.append(
                {
                    "layer_key": key,
                    "programme_id": key,
                    "layer_id": key,
                    "cedent_name": f"Retro Market ({bucket_key})",
                    "programme_name": label,
                    "layer_name": label,
                    "direction": "EXTERNAL_RETRO",
                    "status": "PLANNED",
                    "current_share": 0.0,
                    # Hedge solver limit is 0.0 so hedges do not add to assumed limit caps (`H-11.3`).
                    "limit_1x": 0.0,
                    "contract_limit_1x": float(lim),
                    "cover_limit_m": float(lim),
                    "prem_1x": deposit,
                    "net_income_1x": -deposit,
                    "capital_1x": cap,
                    "el_1x": el,
                    "profit_1x": profit,
                    "rol_pct": float(rol_pct),
                    "adequacy_multiple": None,
                    "standalone_roc_pct": (profit / cap) * 100.0 if cap > 1e-9 else 0.0,
                    "layer_structure": "AGGREGATE",
                    "retro_structure": "AGGREGATE",
                    "retro_market": True,
                    "retro_peril_carve": bucket_key,
                    "retro_peril_prefixes": list(prefixes),
                    "attachment_m": float(att_10),
                    "attachment_1x_m": float(att_10),
                    "region_perils": list(prefixes),
                    "retro_blocked": False,
                    "recovery": rec.astype(np.float32),
                }
            )
    return out


def _released_assumed_collateral(
    items: list[dict[str, Any]],
    weights: np.ndarray,
    assumed_idxs: list[int],
) -> float:
    """Collateral the assumed book posted on the subject a quota share would cede."""
    released = 0.0
    for i in assumed_idxs:
        it = items[i]
        if "capital_1x" in it:
            posted = float(it["capital_1x"])
        else:
            posted = deployed_capital_m(
                float(it.get("limit_1x") or 0.0),
                float(it.get("prem_1x") or 0.0),
                is_hedge=False,
            )
        released += float(weights[i]) * max(0.0, posted)
    return released


def quota_share_capital_1x(ceded_premium: float, released_collateral: float) -> float:
    """Premium posted for the cession, minus the trust collateral that cession releases.

    A full cession of the subject frees the collateral those assumed lines posted.
    The result is negative when the release exceeds the premium paid.
    """
    posted = deployed_capital_m(0.0, ceded_premium, is_hedge=True)
    return posted - max(0.0, float(released_collateral))


def build_market_retro_items(
    subject: np.ndarray,
    yelt: YeltTable,
    req: Any,
    *,
    items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Market covers priced off the curves.

    The ordinary menu is two structures, the $5m-grid attachments near 1-in-5 and 1-in-10, and
    every limit from $5m to $50m in steps of $5m. Each width is priced from its own expected
    recovery. With retro_stack_layers, each of those limits also contributes the attachment where
    it would exhaust, so a second layer can sit on top of a first.
    """
    if subject.size == 0 or float(np.max(subject)) <= 1e-6:
        return []
    event_losses = active_book_event_losses(yelt, items)
    return [it for it in _priced_candidates(subject, yelt, req, event_losses=event_losses) if not it.get("blocked")]


def reprice_market_retro(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    req: Any,
    yelt: YeltTable,
    occ_mat: np.ndarray | None = None,
    recenter_attachments: bool = False,
) -> bool:
    """Reprice existing market covers on a new subject (with Cat XL inuring to Agg XL).

    When `recenter_attachments=True`, shifts UNL attachment bands proportionally (snapped to
    the $5m grid) if the optimized book's 1-in-10 tail moved by more than 15%.
    Returns True when any cover's premium, expected recovery, or blocked state changed materially.
    """
    # ILW payouts depend solely on industry loss indices (fixed & exact), so they never need repricing.
    # Quota Share / Sidecar and Peril-Carved UNL retro are repriced on their respective subjects.
    qs_idxs = [i for i, it in enumerate(items) if it.get("retro_quota_share")]
    carve_idxs = [i for i, it in enumerate(items) if it.get("retro_peril_carve")]
    idxs = [
        i
        for i, it in enumerate(items)
        if it.get("retro_market")
        and not it.get("retro_ilw")
        and not it.get("retro_quota_share")
        and not it.get("retro_peril_carve")
    ]
    changed = False

    if carve_idxs:
        curves = _curve_points(req)
        by_bucket: dict[str, list[int]] = {}
        for ci in carve_idxs:
            by_bucket.setdefault(str(items[ci].get("retro_peril_carve")), []).append(ci)
        for b_key, c_list in by_bucket.items():
            prefixes = tuple(items[c_list[0]].get("retro_peril_prefixes") or (b_key,))
            sub = _peril_bucket_subject(items, mat, weights, prefixes)
            new_att = snap_quote_m(loss_at_return_period(sub, 10.0)) if sub.size else 0.0
            for ci in c_list:
                cit = items[ci]
                lim = float(cit.get("cover_limit_m") or cit.get("limit_1x") or 0.0)
                att = float(cit.get("attachment_m") or 0.0)
                if (
                    recenter_attachments
                    and not bool(getattr(req, "retro_stack_layers", False))
                    and new_att >= RETRO_QUOTE_STEP_M
                    and abs(new_att - att) > max(RETRO_QUOTE_STEP_M, 0.15 * max(att, 1.0))
                ):
                    att = new_att
                    cit["attachment_m"] = att
                    cit["attachment_1x_m"] = att
                    changed = True
                rec = aggregate_recovery(sub, att, lim) if sub.size and lim > 1e-9 else np.zeros(mat.shape[1], dtype=np.float64)
                el = float(np.mean(rec)) if rec.size else 0.0
                lol_pct = (el / lim) * 100.0 if lim > 1e-9 else 0.0
                rol_pct = interpolate_rol_pct(curves.get("AGGREGATE") or DEFAULT_CURVES["AGGREGATE"], lol_pct)
                blocked = (el <= 1e-6) or (not _within_rol(req, rol_pct))
                if blocked:
                    if not cit.get("retro_blocked"):
                        changed = True
                    cit["retro_blocked"] = True
                    cit["prem_1x"] = 0.0
                    cit["el_1x"] = 0.0
                    cit["profit_1x"] = 0.0
                    cit["capital_1x"] = 0.0
                    cit["net_income_1x"] = 0.0
                    mat[ci] = 0
                    if occ_mat is not None:
                        occ_mat[ci] = 0
                    continue
                deposit = lim * rol_pct / 100.0
                if abs(deposit - float(cit.get("prem_1x") or 0.0)) > max(0.05, 0.02 * deposit):
                    changed = True
                if abs(el - float(cit.get("el_1x") or 0.0)) > max(0.05, 0.02 * el):
                    changed = True
                cit["retro_blocked"] = False
                cit["prem_1x"] = deposit
                cit["el_1x"] = el
                cit["profit_1x"] = el - deposit
                cit["rol_pct"] = rol_pct
                cit["capital_1x"] = deployed_capital_m(0.0, deposit, is_hedge=True)
                cit["net_income_1x"] = -deposit
                mat[ci] = -rec.astype(np.float32)
                if occ_mat is not None:
                    occ_mat[ci] = mat[ci]

    if qs_idxs:
        comm = float(getattr(req, "retro_qs_ceding_commission_pct", 25.0) or 0.0) / 100.0
        assumed_idxs = [i for i, it in enumerate(items) if not it.get("retro_market") and not is_hedge_direction(it.get("direction"))]
        gross_sub = gross_assumed_annual(items, mat, weights)
        gross_prem = sum(float(weights[i]) * float(items[i].get("prem_1x") or 0.0) for i in assumed_idxs)
        gross_lim = sum(float(weights[i]) * float(items[i].get("limit_1x") or 0.0) for i in assumed_idxs)
        ceded_prem_1x = gross_prem * (1.0 - comm)
        el_1x = float(np.mean(gross_sub)) if gross_sub.size else 0.0
        profit_1x = el_1x - ceded_prem_1x
        cap_1x = quota_share_capital_1x(ceded_prem_1x, _released_assumed_collateral(items, weights, assumed_idxs))
        rol_pct = (ceded_prem_1x / gross_lim * 100.0) if gross_lim > 1e-9 else 0.0
        sa_roc = (profit_1x / cap_1x * 100.0) if cap_1x > 1e-9 else 0.0
        for qi in qs_idxs:
            qit = items[qi]
            if abs(ceded_prem_1x - float(qit.get("prem_1x") or 0.0)) > max(0.05, 0.02 * ceded_prem_1x):
                changed = True
            if abs(el_1x - float(qit.get("el_1x") or 0.0)) > max(0.05, 0.02 * el_1x):
                changed = True
            qit["retro_blocked"] = gross_prem <= 1e-6 or gross_sub.size == 0
            qit["contract_limit_1x"] = round(gross_lim, 4)
            qit["cover_limit_m"] = round(gross_lim, 4)
            qit["prem_1x"] = round(ceded_prem_1x, 6)
            qit["net_income_1x"] = round(-ceded_prem_1x, 6)
            qit["capital_1x"] = round(cap_1x, 6)
            qit["el_1x"] = round(el_1x, 6)
            qit["profit_1x"] = round(profit_1x, 6)
            qit["rol_pct"] = round(rol_pct, 4)
            qit["standalone_roc_pct"] = round(sa_roc, 4)
            mat[qi] = -gross_sub.astype(np.float32)
            if occ_mat is not None:
                occ_mat[qi] = mat[qi]

    if not idxs:
        return changed
    subject = subject_annual(items, mat, weights)
    # Never proportionally rescale attachments when tower stacking is active: scaling attachments
    # while holding cover limits fixed breaks exhaust-to-attachment contiguity and turns stacked
    # layers into overlapping bands.
    if recenter_attachments and subject.size > 0 and not bool(getattr(req, "retro_stack_layers", False)):
        new_ref = snap_quote_m(loss_at_return_period(subject, 10.0))
        if new_ref >= RETRO_QUOTE_STEP_M:
            for struct_name in ("OCCURRENCE", "AGGREGATE"):
                s_idxs = [
                    i
                    for i in idxs
                    if str(items[i].get("retro_structure") or "AGGREGATE") == struct_name
                ]
                if not s_idxs:
                    continue
                cur_atts = sorted({float(items[i].get("attachment_m") or 0.0) for i in s_idxs if float(items[i].get("attachment_m") or 0.0) > 0})
                if not cur_atts:
                    continue
                ref_old = cur_atts[len(cur_atts) // 2]
                if ref_old > 1e-6 and abs(new_ref - ref_old) / ref_old > 0.15:
                    scale = new_ref / ref_old
                    for i in s_idxs:
                        old_a = float(items[i].get("attachment_m") or 0.0)
                        shifted = snap_quote_m(max(RETRO_QUOTE_STEP_M, old_a * scale))
                        if abs(shifted - old_a) >= RETRO_QUOTE_STEP_M - 1e-6:
                            items[i]["attachment_m"] = shifted
                            items[i]["attachment_1x_m"] = shifted
                            lim_v = float(items[i].get("cover_limit_m") or items[i].get("limit_1x") or 0.0)
                            kind = "Cat XL" if struct_name == "OCCURRENCE" else "Agg XL"
                            lbl = f"Retro {kind} {lim_v:.0f} xs {shifted:.1f}"
                            items[i]["layer_name"] = lbl
                            items[i]["programme_name"] = lbl
                            changed = True
    agg_subject = subject
    occ_idxs = [i for i in idxs if str(items[i].get("retro_structure") or "AGGREGATE") == "OCCURRENCE"]
    agg_idxs = [i for i in idxs if str(items[i].get("retro_structure") or "AGGREGATE") != "OCCURRENCE"]

    priced: list[dict[str, Any]] = []
    cat_rec = np.zeros(subject.shape[0], dtype=np.float64)
    event_losses = active_book_event_losses(yelt, items)
    if occ_idxs:
        occ_only = [
            (
                "OCCURRENCE",
                float(items[i].get("attachment_m") or 0.0),
                float(items[i].get("cover_limit_m") or items[i].get("limit_1x") or 0.0),
            )
            for i in occ_idxs
        ]
        occ_priced = _priced_candidates(subject, yelt, req, only=occ_only, event_losses=event_losses)
        priced.extend(occ_priced)
        occ_by_key = {
            (
                "OCCURRENCE",
                round(float(it.get("attachment_m") or it.get("attachment") or 0.0), 4),
                round(float(it.get("cover_limit_m") or it.get("limit") or 0.0), 4),
            ): it
            for it in occ_priced
        }
        for i in occ_idxs:
            w = float(weights[i])
            if w <= 1e-6:
                continue
            key = (
                "OCCURRENCE",
                round(float(items[i].get("attachment_m") or 0.0), 4),
                round(float(items[i].get("cover_limit_m") or items[i].get("limit_1x") or 0.0), 4),
            )
            nxt = occ_by_key.get(key)
            if nxt is not None and not nxt.get("blocked"):
                cat_rec += w * np.asarray(nxt["recovery"], dtype=np.float64)

    if agg_idxs:
        agg_subject = np.maximum(subject - cat_rec, 0.0)
        agg_only = [
            (
                "AGGREGATE",
                float(items[i].get("attachment_m") or 0.0),
                float(items[i].get("cover_limit_m") or items[i].get("limit_1x") or 0.0),
            )
            for i in agg_idxs
        ]
        priced.extend(_priced_candidates(agg_subject, yelt, req, only=agg_only, event_losses=event_losses))

    by_key = {
        (
            str(it.get("retro_structure") or it.get("structure")),
            round(float(it.get("attachment_m") or it.get("attachment") or 0.0), 4),
            round(float(it.get("cover_limit_m") or it.get("limit") or 0.0), 4),
        ): it
        for it in priced
    }
    for i in idxs:
        it = items[i]
        key = (
            str(it.get("retro_structure") or "AGGREGATE"),
            round(float(it.get("attachment_m") or 0.0), 4),
            round(float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0), 4),
        )
        nxt = by_key.get(key)
        if nxt is None or nxt.get("blocked") or key[2] <= 0:
            if not it.get("retro_blocked"):
                changed = True
            it["retro_blocked"] = True
            it["prem_1x"] = 0.0
            it["el_1x"] = 0.0
            it["profit_1x"] = 0.0
            it["capital_1x"] = 0.0
            it["net_income_1x"] = 0.0
            mat[i] = 0
            if occ_mat is not None:
                previous_occ = np.asarray(occ_mat[i], dtype=np.float64)
                occ_mat[i] = 0
                if previous_occ.size and float(np.max(np.abs(previous_occ))) > 1e-3:
                    changed = True
            continue
        premium = float(nxt["prem_1x"])
        el = float(nxt["el_1x"])
        if abs(premium - float(it.get("prem_1x") or 0.0)) > max(0.05, 0.02 * premium):
            changed = True
        if abs(el - float(it.get("el_1x") or 0.0)) > max(0.05, 0.02 * el):
            changed = True
        it["retro_blocked"] = False
        it["prem_1x"] = premium
        it["el_1x"] = float(nxt["el_1x"])
        it["profit_1x"] = float(nxt["profit_1x"])
        it["rol_pct"] = float(nxt["rol_pct"])
        it["capital_1x"] = float(nxt["capital_1x"])
        it["net_income_1x"] = float(nxt["net_income_1x"])
        it["standalone_roc_pct"] = float(nxt["standalone_roc_pct"])
        if nxt.get("reinstatements") is not None:
            it["reinstatements"] = float(nxt["reinstatements"])
            it["reinstatement_pct"] = float(nxt.get("reinstatement_pct") or 0.0)
        recovery = np.asarray(nxt["recovery"], dtype=np.float64)
        mat[i] = -recovery.astype(np.float32)
        if occ_mat is not None:
            structure = str(it.get("retro_structure") or "AGGREGATE")
            basis = subject if structure == "OCCURRENCE" else agg_subject
            occ_row = -occurrence_basis_recovery(
                recovery,
                basis,
                yelt.trial_ids,
                event_losses,
                float(it.get("attachment_m") or 0.0),
                float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0),
                structure,
                event_ids=yelt.event_ids,
                day_of_year=yelt.day_of_year,
            ).astype(np.float32)
            previous_occ = np.asarray(occ_mat[i], dtype=np.float64)
            # A flat annual cap can hide a different largest event. That is still a new subject.
            if previous_occ.shape != occ_row.shape or float(np.max(np.abs(previous_occ - occ_row))) > 1e-3:
                changed = True
            occ_mat[i] = occ_row
    return changed


def summarize_point_retro_stack(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    yelt: YeltTable,
    req: Any,
) -> dict[str, Any]:
    """Build a RetroHedgePackage summary for the market retro layers selected on a frontier point."""
    n = int(mat.shape[1]) if mat.ndim == 2 else 0
    gross = gross_assumed_annual(items, mat, weights) if n else np.zeros(0, dtype=np.float64)
    current = subject_annual(items, mat, weights, net_of_hedges=True) if n else np.zeros(0, dtype=np.float64)

    retro_all = [i for i, it in enumerate(items) if it.get("retro_market")]
    bought_idxs = [i for i in retro_all if float(weights[i]) > 1e-3 and not items[i].get("retro_blocked")]

    # Sort Cat XL before Agg XL, then by attachment ascending.
    bought_idxs.sort(
        key=lambda i: (
            str(items[i].get("retro_structure") or "AGGREGATE") != "OCCURRENCE",
            float(items[i].get("attachment_m") or 0.0),
            float(items[i].get("cover_limit_m") or items[i].get("limit_1x") or 0.0),
        )
    )

    has_occ = any(str(items[i].get("retro_structure") or "AGGREGATE") == "OCCURRENCE" for i in bought_idxs)
    max_event = np.zeros(n, dtype=np.float64)
    if has_occ and n > 0:
        split = _event_subject(
            current,
            yelt.trial_ids,
            active_book_event_losses(yelt, items),
            **_occurrence_keys(yelt),
        )
        if split is not None:
            trials_s, ev_s = split
            if ev_s.size:
                np.maximum.at(max_event, trials_s, ev_s)
        else:
            max_event = current

    total_rec = np.zeros(n, dtype=np.float64)
    for i in bought_idxs:
        # mat[i] stores -recovery for hedge rows.
        total_rec += float(weights[i]) * np.maximum(-np.asarray(mat[i], dtype=np.float64), 0.0)
    after = np.maximum(current - total_rec, 0.0)

    cur_summary = risk_summary(current)
    after_summary = risk_summary(after)
    gross_summary = risk_summary(gross)

    stack_pos: dict[str, int] = {}
    layers_out: list[dict[str, Any]] = []
    running_retained = current.copy()
    running_tvar = _tvar(running_retained, 250.0)
    total_prem = 0.0
    total_el = 0.0
    total_line_limit = 0.0

    for step_idx, i in enumerate(bought_idxs, start=1):
        it = items[i]
        w = float(weights[i])
        structure = str(it.get("retro_structure") or "AGGREGATE")
        att = float(it.get("attachment_m") or it.get("attachment_1x_m") or 0.0)
        lim = float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0)
        rol = float(it.get("rol_pct") or 0.0)
        rec_1x = np.maximum(-np.asarray(mat[i], dtype=np.float64), 0.0)
        el_1x = float(it.get("el_1x") or (np.mean(rec_1x) if n else 0.0))
        lol = (el_1x / lim) * 100.0 if lim > 1e-9 else 0.0
        prem_w = w * float(it.get("prem_1x") or (lim * rol / 100.0))
        el_w = w * el_1x
        next_retained = np.maximum(running_retained - w * rec_1x, 0.0)
        next_tvar = _tvar(next_retained, 250.0)
        relief = running_tvar - next_tvar
        running_retained = next_retained
        running_tvar = next_tvar

        stack_pos[structure] = stack_pos.get(structure, 0) + 1
        # Cat XL exhaust is per event; Agg XL exhaust is annual.
        exhausted = max_event >= att + lim - 1e-6 if structure == "OCCURRENCE" else rec_1x >= lim - 1e-6
        layers_out.append(
            {
                "structure": structure,
                "stack_position": stack_pos[structure],
                "added_step": step_idx,
                "attachment_m": round(att, 4),
                "limit_m": round(lim, 4),
                "exhaust_m": round(att + lim, 4),
                "line_pct": round(w * 100.0, 2),
                "line_limit_m": round(w * lim, 4),
                "lol_pct": round(lol, 2),
                "rol_pct": round(rol, 2),
                "premium_m": round(prem_w, 4),
                "expected_recovery_m": round(el_w, 4),
                "net_cost_m": round(prem_w - el_w, 4),
                "tvar250_relief_m": round(relief, 4),
                "attach_probability_pct": round(float(np.mean(rec_1x > 1e-9)) * 100.0, 2) if n else 0.0,
                "exhaust_probability_pct": round(float(np.mean(exhausted)) * 100.0, 2) if n else 0.0,
                "reinstatements": None if it.get("reinstatements") is None else float(it["reinstatements"]),
                "reinstatement_pct": None if it.get("reinstatement_pct") is None else float(it["reinstatement_pct"]),
            }
        )
        total_prem += prem_w
        total_el += el_w
        total_line_limit += w * lim

    notes: list[str] = []
    agg_on = bool(getattr(req, "include_retro_agg_xl", True))
    cat_on = bool(getattr(req, "include_retro_cat_xl", True))
    if not agg_on and not cat_on:
        notes.append("Neither Agg XL nor Cat XL is switched on.")
    elif not layers_out:
        notes.append("No retro cover improved this frontier point within the configured curves and limits.")

    coc_pct = float(getattr(req, "retro_cost_of_capital_pct", DEFAULT_COST_OF_CAPITAL_PCT) or DEFAULT_COST_OF_CAPITAL_PCT)
    return {
        "layers": layers_out,
        "premium_m": round(total_prem, 4),
        "expected_recovery_m": round(total_el, 4),
        "net_cost_m": round(total_prem - total_el, 4),
        "line_limit_m": round(total_line_limit, 4),
        "gross": gross_summary,
        "current": cur_summary,
        "after": after_summary,
        "tvar250_relief_m": round(cur_summary["tvar250_m"] - after_summary["tvar250_m"], 4),
        "var100_relief_m": round(cur_summary["var100_m"] - after_summary["var100_m"], 4),
        "considered": len(retro_all),
        "cost_of_capital_pct": round(coc_pct, 4),
        "notes": notes,
        "tower": bool(getattr(req, "retro_stack_layers", False)),
        "min_bought_line_pct": round(float(getattr(req, "min_retro_line_share", 0.0) or 0.0) * 100.0, 2),
        "retro_engine_rev": RETRO_ENGINE_REV,
    }
