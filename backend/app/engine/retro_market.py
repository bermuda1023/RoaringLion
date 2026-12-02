"""Price a small menu of retro covers from a rate-on-line vs loss-on-line market curve.

Aggregate XL applies the attachment and limit to the portfolio's annual loss.
Catastrophe XL (occurrence) splits that annual loss across catalogue events in
proportion to event size, applies the layer to each event, and sums the year.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from app.engine.pricing_link import deployed_capital_m
from app.engine.sim_generator import YeltTable
from app.models.enums import is_hedge_direction

RETRO_LIMITS_M = (10.0, 25.0, 50.0)
RETRO_ATTACH_RETURN_PERIODS = (5.0, 10.0)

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


def occurrence_recovery(
    annual: np.ndarray,
    trial_ids: np.ndarray,
    event_losses: np.ndarray,
    attachment: float,
    limit: float,
) -> np.ndarray:
    """Occurrence XL on a year whose events share the annual subject in proportion to event size."""
    split = _event_subject(annual, trial_ids, event_losses)
    if split is None:
        return aggregate_recovery(annual, attachment, limit)
    trials, event_subject = split
    recovery = np.clip(event_subject - float(attachment), 0.0, float(limit))
    return np.bincount(trials, weights=recovery, minlength=int(annual.shape[0])).astype(np.float64)


def _curve_points(req: Any) -> dict[str, list[tuple[float, float]]]:
    curves = {k: list(v) for k, v in DEFAULT_CURVES.items()}
    for curve in getattr(req, "retro_market_curves", []) or []:
        structure = str(getattr(curve, "structure", "") or "")
        pts = [(float(p.lol_pct), float(p.rol_pct)) for p in getattr(curve, "points", []) or []]
        if structure in curves and pts:
            curves[structure] = pts
    return curves


def _attachments(subject: np.ndarray) -> list[float]:
    found: list[float] = []
    for rp in RETRO_ATTACH_RETURN_PERIODS:
        att = max(0.5, loss_at_return_period(subject, rp))
        if not found or att > found[-1] + 1.0:
            found.append(att)
    return found or [1.0]


def _within_rol(req: Any, rol_pct: float) -> bool:
    lo = getattr(req, "min_retro_rol_pct", None)
    hi = getattr(req, "max_retro_rol_pct", None)
    if lo is not None and rol_pct < float(lo) - 1e-6:
        return False
    if hi is not None and rol_pct > float(hi) + 1e-6:
        return False
    return True


def subject_annual(items: list[dict[str, Any]], mat: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Gross annual loss of the assumed book. Retro covers are not part of the subject."""
    acc = np.zeros(mat.shape[1], dtype=np.float64)
    for i, it in enumerate(items):
        if it.get("retro_market") or is_hedge_direction(it.get("direction")):
            continue
        acc += float(weights[i]) * np.asarray(mat[i], dtype=np.float64)
    return acc


def _candidate_item(
    *,
    structure: str,
    attachment: float,
    limit: float,
    rol_pct: float,
    recovery: np.ndarray,
) -> dict[str, Any]:
    el = float(np.mean(recovery))
    premium = float(limit) * float(rol_pct) / 100.0
    profit = el - premium
    capital = deployed_capital_m(0.0, premium, is_hedge=True)
    att_label = f"{attachment:.1f}"
    kind = "Cat XL" if structure == "OCCURRENCE" else "Agg XL"
    label = f"Retro {kind} {limit:.0f} xs {att_label}"
    key = f"retro-mkt-{structure.lower()}-{limit:.0f}-xs-{att_label}"
    return {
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
    wanted = {(s, round(a, 4), round(lim, 4)) for s, a, lim in only} if only is not None else None
    items: list[dict[str, Any]] = []
    if only is not None:
        menu = only
    else:
        structures: list[str] = []
        if getattr(req, "include_retro_agg_xl", True):
            structures.append("AGGREGATE")
        if getattr(req, "include_retro_cat_xl", True):
            structures.append("OCCURRENCE")
        menu = [
            (structure, attachment, float(limit))
            for structure in structures
            for attachment in _attachments(subject)
            for limit in RETRO_LIMITS_M
        ]
    split = _event_subject(subject, yelt.trial_ids, yelt.losses) if any(s == "OCCURRENCE" for s, _, _ in menu) else None
    for structure, attachment, limit in menu:
        if wanted is not None and (structure, round(attachment, 4), round(limit, 4)) not in wanted:
            continue
        if structure == "OCCURRENCE" and split is not None:
            trials, event_subject = split
            recovery = np.bincount(
                trials,
                weights=np.clip(event_subject - attachment, 0.0, limit),
                minlength=n,
            ).astype(np.float64)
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
) -> dict[str, Any]:
    """Score hedge ideas against a fixed UNL snapshot. The assumed book does not move.

    A cover is worth trying when the market premium is at or below its expected recovery.
    A cover is a tail hedge when it costs more than it recovers on average, but removes
    more 1-in-250 loss than that premium. Anything else is left off the list.
    """
    trials = trial_ids.astype(np.int64) - 1
    event_loss = np.maximum(np.asarray(events, dtype=np.float64), 0.0)
    annual = np.bincount(trials, weights=event_loss, minlength=int(num_trials)).astype(np.float64)
    subject_tv = _tvar(annual, 250.0)
    curves = _curve_points(req)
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
                    recovery = np.bincount(
                        trials,
                        weights=np.clip(event_loss - attachment, 0.0, float(limit)),
                        minlength=int(num_trials),
                    ).astype(np.float64)
                else:
                    recovery = aggregate_recovery(annual, attachment, float(limit))
                el = float(np.mean(recovery))
                lol_pct = (el / float(limit)) * 100.0 if limit > 1e-9 else 0.0
                rol_pct = interpolate_rol_pct(curves.get(structure) or DEFAULT_CURVES["AGGREGATE"], lol_pct)
                if not _within_rol(req, rol_pct):
                    continue
                premium = float(limit) * rol_pct / 100.0
                lo = getattr(req, "min_retro_premium_m", None)
                hi = getattr(req, "max_retro_premium_m", None)
                if lo is not None and premium < float(lo) - 1e-6:
                    continue
                if hi is not None and premium > float(hi) + 1e-6:
                    continue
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
                    }
                )
    ideas.sort(key=lambda idea: (idea["verdict"] != "WORTH_TRYING", -idea["expected_profit_m"], -idea["tvar250_relief_m"]))
    cap = getattr(req, "max_retro_layers", None)
    if cap is not None:
        ideas = ideas[: max(0, int(cap))]
    elif len(ideas) > 6:
        ideas = ideas[:6]
    return {
        "subject_expected_loss_m": round(float(np.mean(annual)), 4),
        "subject_tvar250_m": round(subject_tv, 4),
        "considered": considered,
        "ideas": ideas,
    }


def build_market_retro_items(subject: np.ndarray, yelt: YeltTable, req: Any) -> list[dict[str, Any]]:
    """Up to 12 covers: two structures, two attachments, three limits, priced off the curves."""
    if subject.size == 0 or float(np.max(subject)) <= 1e-6:
        return []
    return [it for it in _priced_candidates(subject, yelt, req) if not it.get("blocked")]


def reprice_market_retro(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    req: Any,
    yelt: YeltTable,
) -> bool:
    """Reprice existing market covers on a new subject. Returns True when a cover was updated."""
    idxs = [i for i, it in enumerate(items) if it.get("retro_market")]
    if not idxs:
        return False
    subject = subject_annual(items, mat, weights)
    only = [
        (
            str(items[i].get("retro_structure") or "AGGREGATE"),
            float(items[i].get("attachment_m") or 0.0),
            float(items[i].get("cover_limit_m") or items[i].get("limit_1x") or 0.0),
        )
        for i in idxs
    ]
    priced = _priced_candidates(subject, yelt, req, only=only)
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
            continue
        premium = float(nxt["prem_1x"])
        if abs(premium - float(it.get("prem_1x") or 0.0)) > max(0.05, 0.02 * premium):
            changed = True
        it["retro_blocked"] = False
        it["prem_1x"] = premium
        it["el_1x"] = float(nxt["el_1x"])
        it["profit_1x"] = float(nxt["profit_1x"])
        it["rol_pct"] = float(nxt["rol_pct"])
        it["capital_1x"] = float(nxt["capital_1x"])
        it["net_income_1x"] = float(nxt["net_income_1x"])
        it["standalone_roc_pct"] = float(nxt["standalone_roc_pct"])
        mat[i] = -np.asarray(nxt["recovery"], dtype=np.float32)
    return changed
