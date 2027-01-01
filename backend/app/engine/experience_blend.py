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

from contextvars import ContextVar, Token
from typing import Any, Sequence

import numpy as np
from sqlalchemy.exc import SQLAlchemyError

from app.engine.sim_generator import REGION_PERILS

WEIGHT_EPS = 0.005

_bound_experience_fits: ContextVar[dict[str, list[Any]] | None] = ContextVar(
    "bound_experience_fits",
    default=None,
)


def bind_experience_fits(fits_by_prog: dict[str, list[Any]]) -> Token:
    """Use serialized experience-mix fits inside a stateless worker (e.g. Modal)."""
    return _bound_experience_fits.set(fits_by_prog)


def reset_experience_fits(token: Token) -> None:
    _bound_experience_fits.reset(token)


def serialize_all_experience_fits() -> dict[str, list[dict[str, Any]]]:
    """Snapshot all saved layer-peril fits on the API for dispatch to stateless workers."""
    try:
        from app.db.database import get_session
        from app.db.models import LayerPerilElFitRecord
        from app.engine.pareto_burn import LayerPerilElFitItem, _parse_extra_models_envelope

        out: dict[str, list[dict[str, Any]]] = {}
        with get_session() as session:
            rows = session.query(LayerPerilElFitRecord).all()
            for r in rows:
                pv, rb, extras = _parse_extra_models_envelope(getattr(r, "extra_models_json", None))
                item = LayerPerilElFitItem(
                    layer_id=r.layer_id,
                    peril=r.peril,
                    unadjusted_el_100_m=r.unadjusted_el_100_m,
                    cat_model_el_100_m=r.cat_model_el_100_m,
                    hist_burn_el_100_m=r.hist_burn_el_100_m,
                    pareto_el_100_m=r.pareto_el_100_m,
                    pareto_model=r.pareto_model,
                    unadjusted_weight=float(r.unadjusted_weight or 0.0),
                    cat_model_weight=float(r.cat_model_weight),
                    hist_burn_weight=float(r.hist_burn_weight),
                    pareto_weight=float(r.pareto_weight),
                    primary_vendor=pv,
                    rollup_baseline_el_100_m=rb,
                    extra_models=extras,
                )
                out.setdefault(r.programme_id, []).append(item.model_dump(mode="json"))
        return out
    except Exception:
        return {}


def deserialize_experience_fits(raw: Any) -> dict[str, list[Any]]:
    if not isinstance(raw, dict):
        return {}
    from app.engine.pareto_burn import LayerPerilElFitItem

    out: dict[str, list[Any]] = {}
    for pid, items in raw.items():
        if not isinstance(items, list):
            continue
        parsed: list[Any] = []
        for item in items:
            try:
                parsed.append(LayerPerilElFitItem.model_validate(item))
            except Exception:
                continue
        if parsed:
            out[str(pid)] = parsed
    return out


def weights_ready(unadjusted: float, adjusted: float, burn: float, pareto: float) -> bool:
    return abs((float(unadjusted) + float(adjusted) + float(burn) + float(pareto)) - 1.0) <= WEIGHT_EPS


def _moves_off_adjusted(unadjusted: float, burn: float, pareto: float) -> bool:
    return float(unadjusted) > WEIGHT_EPS or float(burn) > WEIGHT_EPS or float(pareto) > WEIGHT_EPS


def _norm_vendor(raw: Any) -> str | None:
    if raw is None:
        return None
    s = (raw.value if hasattr(raw, "value") else str(raw)).strip().upper()
    return s or None


def _norm_peril_code(code: str) -> str:
    p = str(code or "").strip().upper()
    if p == "SCS":
        return "CS"
    if p == "FR":
        return "WF"
    return p


def peril_el_from_events(
    events: Any,
    rp_ids: Any,
    num_trials: int,
    share: float,
    rp_keys: Sequence[str] | None = None,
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
    keys = rp_keys if rp_keys is not None else REGION_PERILS
    denom = float(max(1, num_trials)) * (share if share > 1e-6 else 1.0)
    raw_by_peril: dict[str, float] = {}
    for rp_idx in np.unique(ids[nz]):
        idx_int = int(rp_idx)
        if 0 <= idx_int < len(keys):
            raw_k = str(keys[idx_int])
            peril_code = _norm_peril_code(raw_k.rsplit("-", 1)[-1] if "-" in raw_k else raw_k)
        else:
            peril_code = "OTHER"
        mask = ids[nz] == rp_idx
        el_100 = float(np.sum(ev_arr[nz[mask]])) / denom
        raw_by_peril[peril_code] = raw_by_peril.get(peril_code, 0.0) + el_100
    by_peril = {k: round(v, 4) for k, v in raw_by_peril.items()}
    return round(sum(raw_by_peril.values()), 4), by_peril


def region_peril_el_from_events(
    events: Any,
    rp_ids: Any,
    num_trials: int,
    share: float,
    rp_keys: Sequence[str] | None = None,
) -> dict[str, float]:
    """100% expected loss by full region-peril key (e.g. `US-FL-WS`) from one layer's event stream."""
    if events is None:
        return {}
    ev_arr = np.asarray(events, dtype=np.float64)
    ids = np.asarray(rp_ids)
    if ev_arr.shape[0] != ids.shape[0]:
        return {}
    nz = np.flatnonzero(ev_arr > 1e-12)
    if nz.size == 0:
        return {}
    keys = rp_keys if rp_keys is not None else REGION_PERILS
    denom = float(max(1, num_trials)) * (share if share > 1e-6 else 1.0)
    raw_by_rp: dict[str, float] = {}
    for rp_idx in np.unique(ids[nz]):
        idx_int = int(rp_idx)
        if 0 <= idx_int < len(keys):
            raw_k = str(keys[idx_int]).strip().upper()
            if not raw_k:
                continue
        else:
            continue
        mask = ids[nz] == rp_idx
        el_100 = float(np.sum(ev_arr[nz[mask]])) / denom
        raw_by_rp[raw_k] = raw_by_rp.get(raw_k, 0.0) + el_100
    return {k: round(v, 4) for k, v in raw_by_rp.items() if v > 1e-9}


def region_peril_contributions(
    events: Any,
    rp_ids: Any,
    num_trials: int,
    rp_keys: Sequence[str] | None = None,
) -> list[tuple[str, float, float]]:
    """Expected loss and share of that loss by region-peril key.

    EL is the mean of the node's own year-event stream (sum of events / trial
    count), the same scale as the layer EL. Unknown region-peril ids are left
    out. A single contributor is still returned; the UI hides the expander.
    """
    if events is None or rp_ids is None:
        return []
    ev_arr = np.asarray(events, dtype=np.float64)
    ids = np.asarray(rp_ids)
    if ev_arr.ndim != 1 or ids.ndim != 1 or ev_arr.shape[0] != ids.shape[0] or ev_arr.shape[0] == 0:
        return []
    nz = np.flatnonzero(ev_arr > 1e-12)
    if nz.size == 0:
        return []
    keys = rp_keys if rp_keys is not None else REGION_PERILS
    n_keys = len(keys)
    if n_keys == 0:
        return []
    used = np.asarray(ids[nz], dtype=np.int32)
    weights = ev_arr[nz]
    valid = (used >= 0) & (used < n_keys)
    if not bool(np.any(valid)):
        return []
    totals = np.bincount(used[valid], weights=weights[valid], minlength=n_keys)
    denom = float(max(1, num_trials))
    parts: list[tuple[str, float]] = []
    for idx, total in enumerate(totals):
        el = round(float(total) / denom, 4)
        if el > 0:
            parts.append((str(keys[idx]), el))
    parts.sort(key=lambda item: (-item[1], item[0]))
    total_el = sum(el for _, el in parts)
    if total_el <= 1e-12:
        return []
    return [(key, el, round(el / total_el, 4)) for key, el in parts]


def _load_fits(programme_id: str) -> list[Any]:
    bound = _bound_experience_fits.get()
    if bound is not None:
        return list(bound.get(programme_id) or [])
    from app.engine.pareto_burn import load_layer_peril_fits

    return load_layer_peril_fits(programme_id)


def _row_delta(fit: Any, share: float, active_vendor: str | None = None) -> float | None:
    """Change versus the active model's adjusted cat EL, or None when this peril stays on the model."""
    unadj_w = float(getattr(fit, "unadjusted_weight", 0.0) or 0.0)
    adj_w = float(getattr(fit, "cat_model_weight", 0.0) or 0.0)
    burn_w = float(getattr(fit, "hist_burn_weight", 0.0) or 0.0)
    pareto_w = float(getattr(fit, "pareto_weight", 0.0) or 0.0)
    prim_v = _norm_vendor(getattr(fit, "primary_vendor", None))
    act_v = _norm_vendor(active_vendor)
    extras = list(getattr(fit, "extra_models", None) or [])
    extra_pieces: list[tuple[float, Any]] = []
    extra_w_sum = 0.0
    extra_by_vendor: dict[str, Any] = {}
    for em in extras:
        ev = _norm_vendor(getattr(em, "vendor", None))
        if prim_v and ev == prim_v:
            continue
        if ev:
            extra_by_vendor[ev] = em
        eu = float(getattr(em, "unadjusted_weight", 0.0) or 0.0)
        ea = float(getattr(em, "cat_model_weight", 0.0) or 0.0)
        extra_w_sum += eu + ea
        extra_pieces.append((eu, getattr(em, "unadjusted_el_100_m", None)))
        extra_pieces.append((ea, getattr(em, "cat_model_el_100_m", None)))

    total_w = unadj_w + adj_w + burn_w + pareto_w + extra_w_sum
    if abs(total_w - 1.0) > WEIGHT_EPS:
        return None
    vendor_switched = bool(act_v and prim_v and act_v != prim_v and act_v in extra_by_vendor and adj_w > WEIGHT_EPS)
    if not (_moves_off_adjusted(unadj_w, burn_w, pareto_w) or extra_w_sum > WEIGHT_EPS or vendor_switched):
        return None
    pieces: list[tuple[float, Any]] = [
        (unadj_w, getattr(fit, "unadjusted_el_100_m", None)),
        (adj_w, getattr(fit, "cat_model_el_100_m", None)),
        (burn_w, getattr(fit, "hist_burn_el_100_m", None)),
        (pareto_w, getattr(fit, "pareto_el_100_m", None)),
        *extra_pieces,
    ]
    # A missing source is not a zero loss. The active vendor's adjusted snapshot is the baseline for the delta.
    if any(weight > WEIGHT_EPS and value is None for weight, value in pieces):
        return None
    prim_adj_raw = getattr(fit, "cat_model_el_100_m", None)
    rollup_base_raw = getattr(fit, "rollup_baseline_el_100_m", None)
    baseline_raw = prim_adj_raw
    if act_v and prim_v and act_v != prim_v:
        matched_em = extra_by_vendor.get(act_v)
        if matched_em is not None and getattr(matched_em, "cat_model_el_100_m", None) is not None:
            baseline_raw = getattr(matched_em, "cat_model_el_100_m", None)
        elif rollup_base_raw is not None:
            baseline_raw = rollup_base_raw
        else:
            baseline_raw = prim_adj_raw
    elif rollup_base_raw is not None:
        # Use exact composite rollup peril attribution (`sum_p rollup_baseline_p == composite_model_el`)
        # so non-linear multi-peril / bridged layers (e.g. AGG_XL) have zero residual drift.
        baseline_raw = rollup_base_raw
    # When the primary rollup vendor did not model this peril at all (baseline_raw is None),
    # the composite rollup YELT bridged this peril from the first secondary vendor that modelled it.
    if baseline_raw is None and extra_by_vendor:
        for em in extra_by_vendor.values():
            em_adj = getattr(em, "cat_model_el_100_m", None)
            if em_adj is not None:
                baseline_raw = em_adj
                break
    if baseline_raw is None:
        return None
    adjusted = float(baseline_raw)
    blended = sum(weight * float(value or 0.0) for weight, value in pieces)
    return (blended - adjusted) * share


def _experience_delta(
    programme_id: str | None,
    layer_id: str | None,
    share: float,
    fits: Sequence[Any] | None = None,
    active_vendor: str | None = None,
) -> float | None:
    if not programme_id or not layer_id or share <= 1e-12:
        return None
    rows = fits
    if rows is None:
        try:
            rows = _load_fits(programme_id)
        except SQLAlchemyError:
            return None
    layer_rows = [fit for fit in rows if getattr(fit, "layer_id", None) == layer_id]
    if not layer_rows:
        return None
    # When any ready Region-Peril fit (e.g. `US-FL-WS`) exists for a parent peril (`WS`),
    # use the Region-Peril fits exclusively for that parent peril so it is never double-counted.
    rp_covered_perils: set[str] = set()
    for fit in layer_rows:
        p_raw = str(getattr(fit, "peril", "") or "").strip().upper()
        if "-" not in p_raw:
            continue
        unadj_w = float(getattr(fit, "unadjusted_weight", 0.0) or 0.0)
        adj_w = float(getattr(fit, "cat_model_weight", 0.0) or 0.0)
        burn_w = float(getattr(fit, "hist_burn_weight", 0.0) or 0.0)
        pareto_w = float(getattr(fit, "pareto_weight", 0.0) or 0.0)
        prim_v = _norm_vendor(getattr(fit, "primary_vendor", None))
        extra_w = sum(
            float(getattr(em, "unadjusted_weight", 0.0) or 0.0)
            + float(getattr(em, "cat_model_weight", 0.0) or 0.0)
            for em in (getattr(fit, "extra_models", None) or [])
            if not (prim_v and _norm_vendor(getattr(em, "vendor", None)) == prim_v)
        )
        if abs((unadj_w + adj_w + burn_w + pareto_w + extra_w) - 1.0) <= WEIGHT_EPS:
            rp_covered_perils.add(_norm_peril_code(p_raw.rsplit("-", 1)[-1]))

    delta = 0.0
    used = False
    for fit in layer_rows:
        p_raw = str(getattr(fit, "peril", "") or "").strip().upper()
        if "-" not in p_raw and _norm_peril_code(p_raw) in rp_covered_perils:
            continue
        piece = _row_delta(fit, share, active_vendor=active_vendor)
        if piece is None:
            continue
        delta += piece
        used = True
    if not used:
        return None
    return delta


def economics_expected_loss(
    programme_id: str | None,
    layer_id: str | None,
    model_el: float,
    share: float,
    fits: Sequence[Any] | None = None,
    active_vendor: str | None = None,
) -> float:
    """Model EL at `share`, plus the experience mix where a peril's weights total 100%.

    `model_el` is already at `share` of the 100% layer. Stored peril ELs are at 100%.
    A 100% adjusted weight does not replace the live model number.
    """
    delta = _experience_delta(programme_id, layer_id, share, fits, active_vendor=active_vendor)
    if delta is None:
        return model_el
    return max(0.0, model_el + delta)


def rollup_mix_keys(entry: Any, subject_programme_id: str) -> list[tuple[str, str]]:
    """Where a rollup entry should look for a saved mix.

    The modelling graph is first. The entry's own programme and layer are second.
    A subject layer whose id happens to match a linked layer is not a candidate.
    """
    keys: list[tuple[str, str]] = []
    source_id = str(getattr(entry, "source_programme_id", "") or "")
    feeder_id = getattr(entry, "feeder_node_id", None)
    if source_id and feeder_id:
        keys.append((source_id, str(feeder_id)))
    owner = str(getattr(entry, "programme_id", "") or subject_programme_id)
    layer_id = str(getattr(entry, "layer_id", "") or "")
    if owner and layer_id:
        keys.append((owner, layer_id))
    return keys


def economics_from_candidates(
    candidates: Sequence[tuple[str, str]],
    model_el: float,
    share: float,
    fits_by_programme: dict[str, Sequence[Any]] | None = None,
    active_vendor: str | None = None,
    rates: dict[str, float] | None = None,
) -> float:
    """Use the first programme and layer whose saved mix applies.

    A mix is saved in the currency of the programme it is saved under. `rates` gives the
    rate from that programme's currency to the currency of `model_el` (1.0 when left out).

    Structuring saves the mix on the graph being edited. A pricing link can point at
    another contract's layer id, so both keys are tried. A mix that happens to equal
    the model still wins over a later key.
    """
    seen: set[tuple[str, str]] = set()
    for programme_id, layer_id in candidates:
        key = (programme_id, layer_id)
        if not programme_id or not layer_id or key in seen:
            continue
        seen.add(key)
        fits = None if fits_by_programme is None else fits_by_programme.get(programme_id)
        delta = _experience_delta(programme_id, layer_id, share, fits, active_vendor=active_vendor)
        if delta is not None:
            return max(0.0, model_el + delta * (rates or {}).get(programme_id, 1.0))
    return model_el


def view_economics_el(
    view: str,
    programme_id: str,
    layer_id: str,
    model_el: float,
    share: float = 1.0,
    fits: Sequence[Any] | None = None,
    active_vendor: str | None = None,
) -> float:
    """Adjusted-view profit uses the mix. The unadjusted view stays on its own model mean."""
    if view != "ADJUSTED":
        return model_el
    return economics_expected_loss(
        programme_id,
        layer_id,
        model_el,
        share,
        fits=fits,
        active_vendor=active_vendor,
    )


def economics_expected_rip(
    model_rip: float,
    model_el: float,
    blended_el: float,
    *,
    max_rip: float | None = None,
    rip_rate_per_loss: float = 0.0,
    view: str = "ADJUSTED",
    is_hedge: bool = False,
) -> float:
    """Scale Expected RIP consistently with Adjusted View Experience Mix EL, capped at contractual max RIP.

    Unadjusted View (and hedges or unchanged EL) keeps the primary model's simulated RIP unchanged.
    """
    if is_hedge or view != "ADJUSTED" or abs(float(blended_el) - float(model_el)) <= 1e-9:
        return float(model_rip)
    if max_rip is not None and float(max_rip) <= 1e-12 and float(model_rip) <= 1e-12:
        return 0.0
    if float(model_el) > 1e-9 and float(model_rip) > 1e-12:
        scaled = float(model_rip) * (max(0.0, float(blended_el)) / float(model_el))
    elif float(rip_rate_per_loss) > 1e-12:
        scaled = max(0.0, float(blended_el)) * float(rip_rate_per_loss)
    else:
        return float(model_rip)
    if max_rip is not None:
        scaled = min(float(max_rip), scaled)
    return max(0.0, scaled)


def load_fit_map(programme_ids: Any) -> dict[str, list[Any]]:
    """Load persisted peril fits once. A missing database leaves the model EL unchanged."""
    out: dict[str, list[Any]] = {}
    for programme_id in programme_ids:
        pid = str(programme_id or "").strip()
        if not pid or pid in out:
            continue
        try:
            rows = _load_fits(pid)
        except SQLAlchemyError:
            rows = []
        except Exception:
            rows = []
        out[pid] = list(rows or [])
    return out


def active_experience_mix(
    programme_id: str | None,
    fits: Sequence[Any] | None = None,
    active_vendor: str | None = None,
) -> bool:
    rows = fits
    if rows is None:
        if not programme_id:
            return False
        try:
            rows = _load_fits(programme_id)
        except SQLAlchemyError:
            return False
    for fit in rows:
        if _row_delta(fit, 1.0, active_vendor=active_vendor) is not None:
            return True
    return False


def _nodes_fed_by_portfolio_rollup(graph: Any) -> set[str]:
    from app.models.enums import NodeType

    nodes = {n.node_id: n for n in (getattr(graph, "nodes", None) or [])}
    children: dict[str, list[str]] = {}
    for e in getattr(graph, "edges", None) or []:
        children.setdefault(e.source, []).append(e.target)
    visited: set[str] = set()
    stack = [nid for nid, n in nodes.items() if n.node_type == NodeType.PORTFOLIO_ROLLUP]
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        stack.extend(children.get(cur, []))
    return visited


def cascading_tower_events_100(node: Any, prog: Any, yelt: Any, ev_view: dict[str, Any]) -> Any | None:
    """Re-evaluate a `CASCADING_TOWER` with `placed_share = 1.0` on every tranche when tranche shares differ,
    so 100%-basis peril EL attribution is never distorted by dividing all tranches by `layers[0].placedShare`.
    """
    from app.models.enums import NodeType

    if getattr(node, "node_type", None) != NodeType.CASCADING_TOWER:
        return None
    raw_layers = list((getattr(node, "params", None) or {}).get("layers") or [])
    if len(raw_layers) <= 1:
        return None
    from app.engine.slice_runner import _opt_float, _priced_placed_share, _priced_reinstatements

    shares = [_priced_placed_share(node, params=l, programme=prog) for l in raw_layers if isinstance(l, dict)]
    if not shares or (max(shares) - min(shares) <= 1e-6):
        return None
    in_edges = [e for e in prog.graph.edges if e.target == node.node_id]
    if not in_edges:
        return None
    combined = np.zeros(len(yelt.losses), dtype=np.float64)
    for e in in_edges:
        src_ev = ev_view.get(e.source)
        if src_ev is not None and len(src_ev) == len(combined):
            combined += (float(e.sign) * float(e.weight)) * np.asarray(src_ev, dtype=np.float64)
    combined = np.maximum(combined, 0.0)
    import json as _json
    import roaring_lion_engine as rle

    layers_json = _json.dumps([
        {
            "occ_limit": float(l["occLimit"]),
            "occ_attachment": float(l["occAttachment"]),
            "occ_franchise": _opt_float(l.get("occFranchise"), 0.0),
            "reinstatements": _priced_reinstatements(node, l),
            "rip_rate": _opt_float(l.get("ripRate"), 0.0),
            "deposit_premium": _opt_float(l.get("depositPremium"), 0.0),
            "placed_share": 1.0,
        }
        for l in raw_layers
        if isinstance(l, dict)
    ])
    ev_100, _, _, _ = rle.eval_cascading_yelt(
        yelt.trial_ids,
        np.ascontiguousarray(combined, dtype=np.float64),
        yelt.num_trials,
        layers_json,
        np.ascontiguousarray(yelt.event_ids, dtype=np.uint64),
        np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16),
    )
    return ev_100


def refresh_saved_peril_el_snapshots(
    c: Any,
    sim_store: Any,
    *,
    base_sim_id: str = "sim-synth-cat-v1-100k",
    ind_sim_id: str = "ind-synth-cat-v1-100k",
    portfolio_unl_resolver: Any = None,
) -> None:
    """Keep persisted 100%-basis cat EL snapshots in `layer_peril_el_fits` synchronized on the server
    whenever a contract's graph or house uplifts are saved, across primary, secondary, and composite rollup views.
    """
    programme_id = str(getattr(c, "programme_id", "") or "").strip()
    if not programme_id:
        return
    try:
        from app.engine.pareto_burn import (
            ExtraModelBlendEntry,
            LayerPerilElFitItem,
            load_layer_peril_fits,
            save_layer_peril_fits,
        )

        existing = load_layer_peril_fits(programme_id)
        if not existing:
            return

        from app.engine.slice_runner import _priced_placed_share, evaluate_programme_dag
        from app.engine.snapshot_table import event_table
        from app.models.enums import ViewOfRisk
        from app.services.contracts import contract_to_programme_deal
        from app.services.lineage import LineageRegistry
        from app.services.vendor_yelts import collect_ticked_runs, peril_of_rp_key, rp_keys_for

        unl_fed_nodes = _nodes_fed_by_portfolio_rollup(getattr(c, "graph", None)) if portfolio_unl_resolver is None else set()

        sel = collect_ticked_runs(c)
        # Only evaluate vendors that actually have a real loss source on this contract so an unticked
        # vendor is never silently overwritten with the primary vendor's ELs.
        vendors_to_eval: list[str | None] = []
        if sel.has_explicit and not sel.is_empty and sel.ordered_vendors:
            vendors_to_eval = list(sel.ordered_vendors)
        else:
            av = _norm_vendor(getattr(c, "active_model_view", None))
            vendors_to_eval = [av]
            for mv in list(getattr(c, "model_views", None) or []):
                mv_v = _norm_vendor(getattr(mv, "vendor", None))
                mv_sid = str(getattr(mv, "native_sim_set_id", "") or getattr(mv, "sim_set_id", "") or "").strip()
                if mv_v and mv_sid and mv_v not in [v for v in vendors_to_eval if v]:
                    vendors_to_eval.append(mv_v)

        base_trials = 100_000
        try:
            base_trials = int(sim_store.get_yelt(base_sim_id).num_trials)
        except Exception:
            pass
        ind_yelt = None
        try:
            ind_yelt = sim_store.get_yelt(ind_sim_id)
        except Exception:
            pass

        def _eval_prog_peril_els(prog_obj: Any) -> tuple[set[str], dict[str, tuple[dict[str, float], dict[str, float]]]]:
            yelt = sim_store.programme_yelt(prog_obj.sim_set_id, num_trials=base_trials)
            y_rp_keys = rp_keys_for(yelt)
            modelled_set = set()
            for i in np.unique(np.asarray(yelt.rp_ids)):
                if 0 <= int(i) < len(y_rp_keys):
                    rk = str(y_rp_keys[int(i)]).strip().upper()
                    if rk:
                        modelled_set.add(rk)
                    pc = peril_of_rp_key(rk)
                    if pc:
                        modelled_set.add(pc)
            modelled_set.discard("")
            _, vecs = evaluate_programme_dag(
                prog_obj,
                yelt,
                LineageRegistry(persist=False),
                industry_yelt=ind_yelt,
                portfolio_unl_resolver=portfolio_unl_resolver,
                need_events=True,
                compute_metrics=False,
            )
            ev_adj = (vecs or {}).get("events", {}).get(ViewOfRisk.ADJUSTED.value, {})
            ev_unadj = (vecs or {}).get("events", {}).get(ViewOfRisk.UNADJUSTED.value, {})
            yelt = event_table(ev_adj, yelt)
            y_rp_keys = rp_keys_for(yelt)
            l_map: dict[str, tuple[dict[str, float], dict[str, float]]] = {}
            for node in prog_obj.graph.nodes:
                if node.node_id in unl_fed_nodes:
                    continue
                if node.node_id not in ev_adj and node.node_id not in ev_unadj:
                    continue
                adj_100_ev = cascading_tower_events_100(node, prog_obj, yelt, ev_adj)
                unadj_100_ev = cascading_tower_events_100(node, prog_obj, yelt, ev_unadj)
                if adj_100_ev is not None or unadj_100_ev is not None:
                    adj_ev_use = adj_100_ev if adj_100_ev is not None else ev_adj.get(node.node_id)
                    unadj_ev_use = unadj_100_ev if unadj_100_ev is not None else ev_unadj.get(node.node_id)
                    _, adj_by = peril_el_from_events(
                        adj_ev_use,
                        yelt.rp_ids,
                        yelt.num_trials,
                        1.0,
                        rp_keys=y_rp_keys,
                    )
                    _, unadj_by = peril_el_from_events(
                        unadj_ev_use,
                        yelt.rp_ids,
                        yelt.num_trials,
                        1.0,
                        rp_keys=y_rp_keys,
                    )
                    adj_by.update(region_peril_el_from_events(adj_ev_use, yelt.rp_ids, yelt.num_trials, 1.0, rp_keys=y_rp_keys))
                    unadj_by.update(region_peril_el_from_events(unadj_ev_use, yelt.rp_ids, yelt.num_trials, 1.0, rp_keys=y_rp_keys))
                else:
                    try:
                        eff_share = float(_priced_placed_share(node, programme=prog_obj))
                    except Exception:
                        eff_share = 1.0
                    if eff_share <= 1e-6:
                        eff_share = 1.0
                    _, adj_by = peril_el_from_events(
                        ev_adj.get(node.node_id), yelt.rp_ids, yelt.num_trials, eff_share, rp_keys=y_rp_keys
                    )
                    _, unadj_by = peril_el_from_events(
                        ev_unadj.get(node.node_id), yelt.rp_ids, yelt.num_trials, eff_share, rp_keys=y_rp_keys
                    )
                    adj_by.update(region_peril_el_from_events(ev_adj.get(node.node_id), yelt.rp_ids, yelt.num_trials, eff_share, rp_keys=y_rp_keys))
                    unadj_by.update(region_peril_el_from_events(ev_unadj.get(node.node_id), yelt.rp_ids, yelt.num_trials, eff_share, rp_keys=y_rp_keys))
                l_map[node.node_id] = (unadj_by, adj_by)
            return modelled_set, l_map

        # vendor_key -> (modelled_perils_set, {layer_id -> (unadj_by_peril, adj_by_peril)})
        peril_els_by_vendor: dict[str, tuple[set[str], dict[str, tuple[dict[str, float], dict[str, float]]]]] = {}
        sim_id_by_vendor: dict[str, str] = {}
        primary_key = (vendors_to_eval[0] or "PRIMARY").upper()

        for v in vendors_to_eval:
            v_key = (v or "PRIMARY").upper()
            if v_key in peril_els_by_vendor:
                continue
            prog = contract_to_programme_deal(
                c,
                requested_vendor=v,
                sim_store=sim_store,
            )
            if not (prog.sim_set_id or "").strip():
                continue
            sim_id_by_vendor[v_key] = prog.sim_set_id
            ms, lm = _eval_prog_peril_els(prog)
            if sel.has_explicit and v_key in sel.runs_by_vendor:
                for r_spec in sel.runs_by_vendor[v_key]:
                    if r_spec.perils:
                        ms |= {p for p in r_spec.perils if p}
            peril_els_by_vendor[v_key] = (ms, lm)

        # Evaluate composite rollup baseline (`requested_vendor=None`) for exact non-linear multi-peril / bridged delta parity
        comp_prog = contract_to_programme_deal(c, sim_store=sim_store)
        comp_modelled: set[str] = set()
        comp_layer_map: dict[str, tuple[dict[str, float], dict[str, float]]] = {}
        if (comp_prog.sim_set_id or "").strip():
            if primary_key in peril_els_by_vendor and sim_id_by_vendor.get(primary_key) == comp_prog.sim_set_id:
                comp_modelled, comp_layer_map = peril_els_by_vendor[primary_key]
            else:
                comp_modelled, comp_layer_map = _eval_prog_peril_els(comp_prog)

        updates: list[LayerPerilElFitItem] = []
        for f in existing:
            if f.layer_id in unl_fed_nodes:
                continue
            raw_p = str(f.peril or "").strip().upper()
            p_code = raw_p if "-" in raw_p else _norm_peril_code(raw_p)
            f_pv = (_norm_vendor(f.primary_vendor) or primary_key).upper()
            # Never substitute another vendor's ELs into `f_pv` when `f_pv` is unticked
            pv_entry = peril_els_by_vendor.get(f_pv)
            if pv_entry is None and set(peril_els_by_vendor) == {"PRIMARY"}:
                # The deal names no vendor: it has one loss source, and the screen calls it by a vendor name.
                pv_entry = peril_els_by_vendor["PRIMARY"]
            if pv_entry is not None:
                pv_modelled, pv_map = pv_entry
                if f.layer_id not in pv_map:
                    continue
                p_unadj_by, p_adj_by = pv_map.get(f.layer_id, ({}, {}))
                p_has_peril = p_code in pv_modelled
                new_p_unadj = float(p_unadj_by.get(p_code, 0.0)) if p_has_peril else None
                new_p_adj = float(p_adj_by.get(p_code, 0.0)) if p_has_peril else None
            else:
                new_p_unadj = f.unadjusted_el_100_m
                new_p_adj = f.cat_model_el_100_m

            comp_rb: float | None = f.rollup_baseline_el_100_m
            if f.layer_id in comp_layer_map:
                _, comp_adj_by = comp_layer_map[f.layer_id]
                comp_rb = float(comp_adj_by.get(p_code, 0.0)) if (p_code in comp_modelled or p_code in comp_adj_by) else None

            existing_extra_by_v = {em.vendor.strip().upper(): em for em in (f.extra_models or []) if em.vendor}
            next_extras: list[ExtraModelBlendEntry] = []
            all_extra_v = list(existing_extra_by_v.keys())
            for vk in peril_els_by_vendor:
                if vk not in (f_pv, "PRIMARY") and vk not in all_extra_v:
                    all_extra_v.append(vk)
            for v_key in all_extra_v:
                if v_key in (f_pv, "PRIMARY"):
                    continue
                if v_key in peril_els_by_vendor:
                    v_modelled, l_map = peril_els_by_vendor[v_key]
                    eu_by, ea_by = l_map.get(f.layer_id, ({}, {}))
                    v_has_peril = (f.layer_id in l_map) and (p_code in v_modelled)
                    next_extras.append(
                        ExtraModelBlendEntry(
                            vendor=v_key,
                            unadjusted_el_100_m=float(eu_by.get(p_code, 0.0)) if v_has_peril else None,
                            cat_model_el_100_m=float(ea_by.get(p_code, 0.0)) if v_has_peril else None,
                        )
                    )
                elif v_key in existing_extra_by_v:
                    prev_em = existing_extra_by_v[v_key]
                    next_extras.append(
                        ExtraModelBlendEntry(
                            vendor=v_key,
                            unadjusted_el_100_m=prev_em.unadjusted_el_100_m,
                            cat_model_el_100_m=prev_em.cat_model_el_100_m,
                        )
                    )
            updates.append(
                LayerPerilElFitItem(
                    layer_id=f.layer_id,
                    peril=p_code,
                    primary_vendor=None if f_pv == "PRIMARY" else f_pv,
                    unadjusted_el_100_m=new_p_unadj,
                    cat_model_el_100_m=new_p_adj,
                    rollup_baseline_el_100_m=comp_rb,
                    extra_models=next_extras,
                )
            )
        if updates:
            save_layer_peril_fits(programme_id, updates, losses_only=True, clear_unmodelled=True)
    except Exception:
        # Never block a graph or uplift save if optional fit refresh encounters an incomplete draft layer.
        pass
