"""Experience mix for expected profit.

Four weights per layer and peril: unadjusted cat model, adjusted cat model,
historical burn, and fitted Pareto. They are stored as entered. A row is used
for premium minus expected loss only when the four weights sum to 1. Anything
else leaves that peril on the adjusted cat model.

Rate change keeps the modelled loss on line. Portfolio tails, the optimizer,
and the loss curve stay on the adjusted year-event trials. This module only
replaces the mean used for expected profit.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np
from sqlalchemy.exc import SQLAlchemyError

from app.engine.sim_generator import REGION_PERILS

WEIGHT_EPS = 0.005


def weights_ready(unadjusted: float, adjusted: float, burn: float, pareto: float) -> bool:
    return abs((float(unadjusted) + float(adjusted) + float(burn) + float(pareto)) - 1.0) <= WEIGHT_EPS


def _moves_off_adjusted(unadjusted: float, burn: float, pareto: float) -> bool:
    return float(unadjusted) > WEIGHT_EPS or float(burn) > WEIGHT_EPS or float(pareto) > WEIGHT_EPS


def peril_el_from_events(
    events: Any,
    rp_ids: Any,
    num_trials: int,
    share: float,
) -> tuple[float, dict[str, float]]:
    """100% expected loss by peril code from one layer's year-event stream."""
    by_peril: dict[str, float] = {}
    if events is None:
        return 0.0, by_peril
    ev_arr = np.asarray(events, dtype=np.float64)
    ids = np.asarray(rp_ids)
    if ev_arr.shape[0] != ids.shape[0]:
        return 0.0, by_peril
    nz = np.flatnonzero(ev_arr > 1e-12)
    if nz.size == 0:
        return 0.0, by_peril
    denom = float(max(1, num_trials)) * (share if share > 1e-6 else 1.0)
    for rp_idx in np.unique(ids[nz]):
        if 0 <= int(rp_idx) < len(REGION_PERILS):
            peril_code = REGION_PERILS[int(rp_idx)].rsplit("-", 1)[-1].upper()
        else:
            peril_code = "OTHER"
        mask = ids[nz] == rp_idx
        el_100 = float(np.sum(ev_arr[nz[mask]])) / denom
        by_peril[peril_code] = round(by_peril.get(peril_code, 0.0) + el_100, 4)
    return round(sum(by_peril.values()), 4), by_peril


def _load_fits(programme_id: str) -> list[Any]:
    from app.engine.pareto_burn import load_layer_peril_fits

    return load_layer_peril_fits(programme_id)


def economics_expected_loss(
    programme_id: str | None,
    layer_id: str | None,
    model_el: float,
    share: float,
    fits: Sequence[Any] | None = None,
) -> float:
    """Model EL at `share`, plus the experience mix where a peril's weights total 100%.

    `model_el` is already at `share` of the 100% layer. Stored peril ELs are at 100%.
    A 100% adjusted weight does not replace the live model number.
    """
    if not programme_id or not layer_id or share <= 1e-12:
        return model_el
    rows = fits
    if rows is None:
        try:
            rows = _load_fits(programme_id)
        except SQLAlchemyError:
            return model_el
    delta = 0.0
    used = False
    for fit in rows:
        if getattr(fit, "layer_id", None) != layer_id:
            continue
        unadj_w = float(getattr(fit, "unadjusted_weight", 0.0) or 0.0)
        adj_w = float(getattr(fit, "cat_model_weight", 0.0) or 0.0)
        burn_w = float(getattr(fit, "hist_burn_weight", 0.0) or 0.0)
        pareto_w = float(getattr(fit, "pareto_weight", 0.0) or 0.0)
        if not weights_ready(unadj_w, adj_w, burn_w, pareto_w):
            continue
        if not _moves_off_adjusted(unadj_w, burn_w, pareto_w):
            continue
        adjusted = float(getattr(fit, "cat_model_el_100_m", 0.0) or 0.0)
        blended = (
            unadj_w * float(getattr(fit, "unadjusted_el_100_m", 0.0) or 0.0)
            + adj_w * adjusted
            + burn_w * float(getattr(fit, "hist_burn_el_100_m", 0.0) or 0.0)
            + pareto_w * float(getattr(fit, "pareto_el_100_m", 0.0) or 0.0)
        )
        delta += (blended - adjusted) * share
        used = True
    if not used:
        return model_el
    return max(0.0, model_el + delta)


def view_economics_el(
    view: str,
    programme_id: str,
    layer_id: str,
    model_el: float,
    share: float = 1.0,
    fits: Sequence[Any] | None = None,
) -> float:
    """Adjusted-view profit uses the mix. The unadjusted view stays on its own model mean."""
    if view != "ADJUSTED":
        return model_el
    return economics_expected_loss(programme_id, layer_id, model_el, share, fits=fits)


def active_experience_mix(programme_id: str | None, fits: Sequence[Any] | None = None) -> bool:
    rows = fits
    if rows is None:
        if not programme_id:
            return False
        try:
            rows = _load_fits(programme_id)
        except SQLAlchemyError:
            return False
    for fit in rows:
        unadj_w = float(getattr(fit, "unadjusted_weight", 0.0) or 0.0)
        adj_w = float(getattr(fit, "cat_model_weight", 0.0) or 0.0)
        burn_w = float(getattr(fit, "hist_burn_weight", 0.0) or 0.0)
        pareto_w = float(getattr(fit, "pareto_weight", 0.0) or 0.0)
        if weights_ready(unadj_w, adj_w, burn_w, pareto_w) and _moves_off_adjusted(unadj_w, burn_w, pareto_w):
            return True
    return False
