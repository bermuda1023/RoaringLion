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

from app.engine.pricing_link import deployed_capital_m
from app.engine.sim_generator import YeltTable
from app.models.enums import is_hedge_direction

# Quoted covers sit on a $5m grid. The limit is not a variable inside the linear programme:
# each width is priced on its own expected recovery, so its loss on line, and the rate read
# off the curve, are its own. $5m steps keep that menu finite. The widest cover stays $50m.
RETRO_QUOTE_STEP_M = 5.0
# A Modal worker that omits this revision is an older image. It still quotes the raw
# 1-in-5 and 1-in-10 losses, and it drops the tower and the bought-cover minimum.
RETRO_ENGINE_REV = 1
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


def _event_subject(
    annual: np.ndarray,
    trial_ids: np.ndarray,
    event_losses: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Split each year's subject across catalogue events, once, in proportion to event size."""
    if event_losses.size == 0 or trial_ids.size == 0:
        return None
    trials = trial_ids.astype(np.int64) - 1
    weights = np.maximum(event_losses.astype(np.float64, copy=False), 0.0)
    trial_total = np.bincount(trials, weights=weights, minlength=int(annual.shape[0]))
    denom = trial_total[trials]
    share = np.divide(weights, denom, out=np.zeros(weights.shape, dtype=np.float64), where=denom > 1e-12)
    return trials, share * annual[trials]


def occurrence_basis_recovery(
    annual_recovery: np.ndarray,
    subject: np.ndarray,
    trial_ids: np.ndarray,
    event_losses: np.ndarray,
    attachment: float,
    limit: float,
    structure: str,
) -> np.ndarray:
    """Recovery that offsets the largest event in the year, not the year's total.

    An occurrence cover pays one limit on that event. An aggregate cover's annual
    recovery is shared with the event in proportion to its size, so several events
    in one year do not credit the whole-year recovery against one of them.
    """
    annual_recovery = np.asarray(annual_recovery, dtype=np.float64)
    subject_f = np.asarray(subject, dtype=np.float64)
    n = int(subject_f.shape[0])
    split = _event_subject(subject_f, trial_ids, event_losses)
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
) -> np.ndarray:
    """Occurrence XL on a year whose events share the annual subject in proportion to event size.

    Each event pays at most one occurrence limit. The year pays at most
    (1 + reinstatements) limits. Omitted reinstatements means one, so two limits.
    """
    count = DEFAULT_CAT_XL_REINSTATEMENTS if reinstatements is None else max(0.0, float(reinstatements))
    split = _event_subject(annual, trial_ids, event_losses)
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


def non_overlapping_cliques(items: list[dict[str, Any]], retro_idxs: list[int]) -> list[list[int]]:
    """Maximal cliques of same-structure retro covers whose [attachment, exhaust) intervals overlap.

    Adding `sum_{i in clique} w_i <= 1.0` keeps the HiGHS solve linear while preventing
    overlapping covers from double-counting recovery on the same loss band.
    """
    by_struct: dict[str, list[tuple[int, float, float]]] = {}
    for idx in retro_idxs:
        it = items[idx]
        s = str(it.get("retro_structure") or it.get("layer_structure") or "AGGREGATE")
        att = float(it.get("attachment_m") or it.get("attachment_1x_m") or 0.0)
        lim = float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0)
        if lim > 1e-9:
            by_struct.setdefault(s, []).append((idx, att, att + lim))

    cliques: list[set[int]] = []
    for entries in by_struct.values():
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
        "limit_1x": float(limit),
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
) -> list[dict[str, Any]]:
    """Price covers from one event split. `only` restricts the menu to existing (structure, attachment, limit) rows."""
    if subject.size == 0:
        return []
    curves = _curve_points(req)
    n = int(subject.shape[0])
    reinstatements, rip_rate = cat_xl_terms(req)
    wanted = {(s, round(a, 4), round(lim, 4)) for s, a, lim in only} if only is not None else None
    items: list[dict[str, Any]] = []
    if only is not None:
        menu = only
        split = _event_subject(subject, yelt.trial_ids, yelt.losses) if any(s == "OCCURRENCE" for s, _, _ in menu) else None
    else:
        structures: list[str] = []
        if getattr(req, "include_retro_agg_xl", True):
            structures.append("AGGREGATE")
        if getattr(req, "include_retro_cat_xl", True):
            structures.append("OCCURRENCE")
        split = _event_subject(subject, yelt.trial_ids, yelt.losses) if "OCCURRENCE" in structures else None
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
    for structure, attachment, limit in menu:
        if wanted is not None and (structure, round(attachment, 4), round(limit, 4)) not in wanted:
            continue
        if structure == "OCCURRENCE" and split is not None:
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
) -> dict[str, Any]:
    """Score single-cover hedge ideas against a fixed UNL snapshot, net of in-force hedges.

    A cover is worth trying when the market premium is at or below its expected recovery.
    A cover is a tail hedge when it costs more than it recovers on average, but removes
    more 1-in-250 loss than that premium. Anything else is left off the list. Each idea is
    scored on its own; the ideas overlap and are not meant to be bought together.
    """
    trials = trial_ids.astype(np.int64) - 1
    _gross, annual, event_loss = net_of_in_force(events, trial_ids, int(num_trials), in_force_recovery)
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
) -> dict[str, Any]:
    """One retro purchase to consider, built a layer at a time on the book net of in-force hedges.

    Each step adds the cover, line size and attachment with the largest value of
    `cost of capital x 1-in-250 relief - net cost` (net cost is premium less expected recovery), and
    stops once no cover frees capital for less than it costs to hold.
    Covers of one structure never overlap, so they stack into a tower; a cover can attach where the
    previous one exhausts. Cat XL covers inure to the benefit of Agg XL covers, which are priced on the
    annual loss left after the Cat XL recoveries.
    """
    trials = trial_ids.astype(np.int64) - 1
    n = int(num_trials)
    gross, net, ev_net = net_of_in_force(events, trial_ids, n, in_force_recovery)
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


def build_market_retro_items(subject: np.ndarray, yelt: YeltTable, req: Any) -> list[dict[str, Any]]:
    """Market covers priced off the curves.

    The ordinary menu is two structures, the $5m-grid attachments near 1-in-5 and 1-in-10, and
    every limit from $5m to $50m in steps of $5m. Each width is priced from its own expected
    recovery. With retro_stack_layers, each of those limits also contributes the attachment where
    it would exhaust, so a second layer can sit on top of a first.
    """
    if subject.size == 0 or float(np.max(subject)) <= 1e-6:
        return []
    return [it for it in _priced_candidates(subject, yelt, req) if not it.get("blocked")]


def reprice_market_retro(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    req: Any,
    yelt: YeltTable,
    occ_mat: np.ndarray | None = None,
) -> bool:
    """Reprice existing market covers on a new subject (with Cat XL inuring to Agg XL).

    Returns True when any cover's premium, expected recovery, or blocked state changed materially.
    """
    idxs = [i for i, it in enumerate(items) if it.get("retro_market")]
    if not idxs:
        return False
    subject = subject_annual(items, mat, weights)
    agg_subject = subject
    occ_idxs = [i for i in idxs if str(items[i].get("retro_structure") or "AGGREGATE") == "OCCURRENCE"]
    agg_idxs = [i for i in idxs if str(items[i].get("retro_structure") or "AGGREGATE") != "OCCURRENCE"]

    priced: list[dict[str, Any]] = []
    cat_rec = np.zeros(subject.shape[0], dtype=np.float64)
    if occ_idxs:
        occ_only = [
            (
                "OCCURRENCE",
                float(items[i].get("attachment_m") or 0.0),
                float(items[i].get("cover_limit_m") or items[i].get("limit_1x") or 0.0),
            )
            for i in occ_idxs
        ]
        occ_priced = _priced_candidates(subject, yelt, req, only=occ_only)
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
        priced.extend(_priced_candidates(agg_subject, yelt, req, only=agg_only))

    by_key = {
        (
            str(it.get("retro_structure") or it.get("structure")),
            round(float(it.get("attachment_m") or it.get("attachment") or 0.0), 4),
            round(float(it.get("cover_limit_m") or it.get("limit") or 0.0), 4),
        ): it
        for it in priced
    }
    changed = False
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
                yelt.losses,
                float(it.get("attachment_m") or 0.0),
                float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0),
                structure,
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
        split = _event_subject(current, yelt.trial_ids, yelt.losses)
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
