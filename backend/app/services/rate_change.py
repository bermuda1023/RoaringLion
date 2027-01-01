"""Display-only year-over-year rate change from stored layer terms and modelled EL.

Nothing here writes premium, brokerage, RARC, or loss. Expected loss is read from the
evaluation the dossier already produces. A layer with no modelled loss is left out of
every method that needs EL; a loss is never filled in.
"""

from __future__ import annotations

import math
from typing import Iterable

from pydantic import Field

from app.models.common import CamelModel
from app.models.domain import NodeViewMetrics
from app.models.phase1 import ContractFull, ContractLayer
from app.services.layer_bind import layer_counts_in_bound_totals
from app.services.our_share import contract_signed_line, contract_written_line

_VIEWS = ("UNADJUSTED", "ADJUSTED")
_EL_EPS = 1e-9
_MONEY_EPS = 1e-9
_ATTACH_EPS = 0.05


class RateChangeLayer(CamelModel):
    layer_id: str
    label: str
    limit_m: float | None = None
    attachment_m: float | None = None
    premium_m: float | None = None
    rol_pct: float | None = None
    el_m: float | None = None
    el_pct: float | None = None
    el_basis: str | None = None
    exposure_basis: str = ""


class CurvePointOut(CamelModel):
    el_pct: float
    rol_pct: float


class MethodLayerRow(CamelModel):
    layer_id: str
    label: str
    el_pct: float | None = None
    rol_pct: float | None = None
    premium_m: float | None = None
    attachment_m: float | None = None
    matched_label: str | None = None
    matched_el_pct: float | None = None
    el_gap_pts: float | None = None
    theoretical_rol_pct: float | None = None
    theoretical_premium_m: float | None = None
    rate_change_pct: float | None = None
    in_headline: bool = False
    note: str | None = None


class RateMethodOut(CamelModel):
    method_id: str
    label: str
    primary: bool = False
    uses_expected_loss: bool
    independent_of_uplift: bool
    programme_rate_change_pct: float | None = None
    this_year_premium_m: float | None = None
    theoretical_premium_m: float | None = None
    premium_gap_m: float | None = None
    note: str
    layers: list[MethodLayerRow] = Field(default_factory=list)


class RateChangeViewOut(CamelModel):
    view: str
    prior_layers: list[RateChangeLayer]
    current_layers: list[RateChangeLayer]
    prior_curve: list[CurvePointOut]
    power_curve: list[CurvePointOut] = Field(default_factory=list)
    curve_note: str
    methods: list[RateMethodOut]
    headline_pct: float | None = None
    headline_unavailable: str | None = None


class ProgrammeRateChange(CamelModel):
    prior_programme_id: str
    prior_programme_name: str | None = None
    prior_treaty_year: int | None = None
    currency: str = "USD"
    unavailable_reason: str | None = None
    basis: str = "power-curve"
    headline_label: str = "Power curve (log EL% vs log ROL%)"
    custom_note: str | None = None
    entered_name: str | None = None
    name_unverified: bool = True
    stored_rarc_pct: float | None = None
    rarc_note: str | None = None
    model_vendor_basis: str = "PRIMARY"
    resolved_model_vendor: str | None = None
    views: dict[str, RateChangeViewOut] = Field(default_factory=dict)


RATE_CHANGE_BASES = ("power-curve", "matched-el", "same-attachment", "custom")


def apply_rate_change_basis(
    view: RateChangeViewOut,
    basis: str,
    *,
    custom_pct: float | None = None,
) -> tuple[RateChangeViewOut, float | None, str, str | None]:
    """Mark the chosen method. Never substitute another method when it cannot be calculated."""
    chosen_id = basis if basis in RATE_CHANGE_BASES else "power-curve"
    methods = [
        method.model_copy(update={"primary": chosen_id != "custom" and method.method_id == chosen_id})
        for method in view.methods
    ]
    chosen = next((method for method in methods if method.method_id == chosen_id), None)
    if chosen_id == "custom":
        label = "Manual rate change"
        if custom_pct is None:
            headline = None
            unavailable = "A custom rate change needs a number. No calculated method was substituted."
        else:
            headline = round(float(custom_pct), 4)
            unavailable = None
    elif chosen is None or chosen.programme_rate_change_pct is None:
        label = chosen.label if chosen is not None else "Power curve (log EL% vs log ROL%)"
        headline = None
        unavailable = f"{label} cannot be calculated. No other method was substituted."
    else:
        label = chosen.label
        headline = chosen.programme_rate_change_pct
        unavailable = None
    marked = view.model_copy(
        update={"methods": methods, "headline_pct": headline, "headline_unavailable": unavailable}
    )
    return marked, headline, label, unavailable


def _finite(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _pct(value: float | None) -> float | None:
    number = _finite(value)
    return None if number is None else round(number, 4)


def _money(value: float | None) -> float | None:
    number = _finite(value)
    return None if number is None else round(number, 6)


def _change_pct(actual: float, theoretical: float) -> float | None:
    if theoretical <= _MONEY_EPS:
        return None
    return (actual / theoretical - 1.0) * 100.0


def _layers_in_the_deal(deal: ContractFull, layers: list[ContractLayer]) -> list[ContractLayer]:
    """Use the layers that count in the deal total.

    On a bound deal that is the bound layers. A quoted layer left on the graph
    does not move the headline. An expired prior year keeps its layers.
    """
    return [
        layer
        for layer in layers
        if layer_counts_in_bound_totals(deal.status, {"status": layer.status})
    ]


def _basis(layer: RateChangeLayer) -> str:
    return layer.exposure_basis or ""


def _same_basis(layer: RateChangeLayer, prior: list[RateChangeLayer]) -> list[RateChangeLayer]:
    kind = _basis(layer)
    return [item for item in prior if _basis(item) == kind]


_BASIS_NAMES = {
    "OCC_XL": "occurrence",
    "AGG_XL": "aggregate",
    "CASCADING_TOWER": "occurrence tower",
    "QUOTA_SHARE": "quota share",
    "AGG_QUOTA_SHARE": "aggregate quota share",
    "SURPLUS_SHARE": "surplus",
    "ILW_OPTION": "industry index",
}


def _basis_name(kind: str) -> str:
    if not kind:
        return "this kind"
    return _BASIS_NAMES.get(kind, kind.replace("_", " ").lower())


def layer_rate_points(layers: Iterable[ContractLayer], nodes: Iterable[NodeViewMetrics]) -> list[RateChangeLayer]:
    """Commercial terms from the contract layer. EL only when this view already has it."""
    node_list = list(nodes)
    by_id = {node.node_id: node for node in node_list}
    points: list[RateChangeLayer] = []
    for layer in layers:
        limit = _finite(layer.limit)
        premium = _finite(layer.deposit_premium)
        rol = _finite(layer.rol)
        if rol is None and limit is not None and limit > _MONEY_EPS and premium is not None:
            rol = premium / limit
        el_m, basis = _layer_el_100(layer, node_list, by_id)
        el_pct = None
        if el_m is not None and limit is not None and limit > _MONEY_EPS:
            el_pct = el_m / limit * 100.0
        points.append(
            RateChangeLayer(
                layer_id=layer.node_id,
                label=layer.label or layer.name or layer.node_id,
                limit_m=_money(limit),
                attachment_m=_money(_finite(layer.attachment)),
                premium_m=_money(premium),
                rol_pct=_pct(None if rol is None else rol * 100.0),
                el_m=_money(el_m),
                el_pct=_pct(el_pct),
                el_basis=basis,
                exposure_basis=str(layer.node_type or ""),
            )
        )
    return points


def _pricing_for_layer(layer: ContractLayer, nodes: list[NodeViewMetrics]):
    if layer.linked_pricing_node_id:
        for node in nodes:
            if node.node_id == layer.linked_pricing_node_id and node.pricing is not None:
                return node.pricing
    for node in nodes:
        pricing = node.pricing
        if pricing is None:
            continue
        linked = pricing.layer_node_id or pricing.layer_id
        if linked == layer.node_id:
            return pricing
    return None


def _layer_el_100(
    layer: ContractLayer,
    nodes: list[NodeViewMetrics],
    by_id: dict[str, NodeViewMetrics],
) -> tuple[float | None, str | None]:
    pricing = _pricing_for_layer(layer, nodes)
    if pricing is not None and pricing.loss_on_line is not None:
        priced_limit = _finite(pricing.limit)
        if priced_limit is None or priced_limit <= _MONEY_EPS:
            priced_limit = _finite(layer.limit)
        if priced_limit is not None and priced_limit > _MONEY_EPS:
            return float(pricing.loss_on_line) * priced_limit, "PRICING_OUTPUT"
    share = _finite(layer.signed_line if layer.our_share is None else layer.our_share) or 0.0
    node = by_id.get(layer.node_id)
    if node is not None and share > _EL_EPS:
        el = _finite(node.el)
        if el is not None:
            return el / share, "LAYER"
    return None, None


def compare_rate_change(current: list[RateChangeLayer], prior: list[RateChangeLayer], *, view: str) -> RateChangeViewOut:
    current_kinds = {_basis(layer) for layer in current}
    if len(current_kinds) == 1:
        chart_prior = _same_basis(current[0], prior) if current else prior
    else:
        chart_prior = prior
    knots = _curve_knots(chart_prior)
    curve_note = _curve_note(chart_prior, knots)
    if current and any(_basis(layer) != _basis(current[0]) for layer in prior):
        curve_note = (
            curve_note
            + " Prior layers of a different kind are not on this curve. Occurrence is not compared with aggregate, proportional, or industry-index layers."
        )
    prior_curve = _draw_curve(knots, [layer.el_pct for layer in current])
    power = _fit_power(knots)
    power_line = _draw_power(power, knots, current) if power is not None else []
    methods = [
        _curve_method(current, prior),
        _power_method(current, prior),
        _matched_el_method(current, prior),
        _same_attachment_method(current, prior),
    ]
    view_out = RateChangeViewOut(
        view=view,
        prior_layers=prior,
        current_layers=current,
        prior_curve=[CurvePointOut(el_pct=_pct(el) or 0.0, rol_pct=_pct(rol) or 0.0) for el, rol in prior_curve],
        power_curve=[CurvePointOut(el_pct=_pct(el) or 0.0, rol_pct=_pct(rol) or 0.0) for el, rol in power_line],
        curve_note=curve_note,
        methods=methods,
    )
    marked, _headline, _label, _unavailable = apply_rate_change_basis(view_out, "power-curve")
    return marked


def build_programme_rate_change(
    current: ContractFull,
    prior: ContractFull | None,
    current_layers: list[ContractLayer],
    prior_layers: list[ContractLayer],
    current_views: dict[str, list[NodeViewMetrics]],
    prior_views: dict[str, list[NodeViewMetrics]] | None,
    *,
    resolved_model_vendor: str | None = None,
) -> ProgrammeRateChange | None:
    if not current.prior_contract_id:
        return None
    if prior is None or prior_views is None:
        return ProgrammeRateChange(
            prior_programme_id=current.prior_contract_id,
            currency=current.currency,
            unavailable_reason="The linked prior-year programme could not be read.",
        )
    if current.currency and prior.currency and current.currency != prior.currency:
        return ProgrammeRateChange(
            prior_programme_id=prior.programme_id,
            prior_programme_name=prior.programme_name,
            prior_treaty_year=prior.treaty_year,
            currency=current.currency,
            unavailable_reason=(
                f"Cannot compare {current.currency} with {prior.currency} without a conversion."
            ),
        )
    current_layers = _layers_in_the_deal(current, current_layers)
    prior_layers = _layers_in_the_deal(prior, prior_layers)
    profile = current.profile
    basis = (getattr(profile, "rate_change_basis", None) or "power-curve").strip() or "power-curve"
    if basis not in RATE_CHANGE_BASES:
        basis = "power-curve"
    custom_pct = getattr(profile, "rate_change_custom_pct", None)
    note = (getattr(profile, "rate_change_note", "") or "").strip()
    entered = (getattr(profile, "rate_change_entered_name", "") or "").strip()
    views: dict[str, RateChangeViewOut] = {}
    headline_label = "Power curve (log EL% vs log ROL%)"
    for view in _VIEWS:
        compared = compare_rate_change(
            layer_rate_points(current_layers, current_views.get(view, [])),
            layer_rate_points(prior_layers, prior_views.get(view, [])),
            view=view,
        )
        marked, _headline, label, _unavailable = apply_rate_change_basis(
            compared, basis, custom_pct=custom_pct
        )
        views[view] = marked
        if view == "ADJUSTED":
            headline_label = label
    from app.services.contracts import displayed_programme_rarc

    stored_rarc = displayed_programme_rarc(
        current.graph,
        deal_status=current.status,
        written_line=contract_written_line(current),
        signed_line=contract_signed_line(current),
        programme_id=current.programme_id,
    )
    adjusted = views.get("ADJUSTED")
    rarc_note = None
    if stored_rarc is not None and adjusted is not None and adjusted.headline_pct is not None:
        if abs(float(stored_rarc) - float(adjusted.headline_pct)) > 0.05:
            rarc_note = (
                f"Stored RARC is {float(stored_rarc):.2f}%. "
                f"The {headline_label} headline is {float(adjusted.headline_pct):.2f}%. "
                "They are different figures, and the stored RARC was left unchanged."
            )
    elif stored_rarc is not None and adjusted is not None and adjusted.headline_unavailable:
        rarc_note = (
            f"Stored RARC is {float(stored_rarc):.2f}%. "
            f"{adjusted.headline_unavailable} "
            "The stored RARC was left unchanged."
        )
    elif stored_rarc is None and adjusted is not None and adjusted.headline_unavailable:
        rarc_note = f"Stored RARC is not entered. {adjusted.headline_unavailable}"
    elif stored_rarc is None and adjusted is not None and adjusted.headline_pct is not None:
        rarc_note = (
            f"Stored RARC is not entered. "
            f"The {headline_label} headline is {float(adjusted.headline_pct):.2f}%."
        )
    raw_mv_basis = str(getattr(profile, "rate_change_model_vendor", None) or "PRIMARY").strip().upper()
    mv_basis = raw_mv_basis if raw_mv_basis in ("PRIMARY", "RMS", "AIR") else "PRIMARY"
    return ProgrammeRateChange(
        prior_programme_id=prior.programme_id,
        prior_programme_name=prior.programme_name,
        prior_treaty_year=prior.treaty_year,
        currency=current.currency or prior.currency,
        basis=basis,
        headline_label=headline_label,
        custom_note=note or None,
        entered_name=entered or None,
        stored_rarc_pct=None if stored_rarc is None else float(stored_rarc),
        rarc_note=rarc_note,
        model_vendor_basis=mv_basis,
        resolved_model_vendor=(resolved_model_vendor or "").strip().upper() or None,
        views=views,
    )


def _curve_knots(layers: list[RateChangeLayer]) -> list[tuple[float, float]]:
    buckets: dict[float, list[tuple[float, float]]] = {}
    for layer in layers:
        if layer.el_pct is None or layer.rol_pct is None or layer.limit_m is None or layer.limit_m <= _MONEY_EPS:
            continue
        buckets.setdefault(round(layer.el_pct, 6), []).append((layer.rol_pct, layer.premium_m or 0.0))
    knots: list[tuple[float, float]] = []
    for el_pct, rows in sorted(buckets.items()):
        weight = sum(max(premium, 0.0) for _, premium in rows)
        if weight > _MONEY_EPS:
            rol = sum(rol * max(premium, 0.0) for rol, premium in rows) / weight
        else:
            rol = sum(rol for rol, _ in rows) / len(rows)
        knots.append((el_pct, rol))
    return knots


def _curve_note(prior: list[RateChangeLayer], knots: list[tuple[float, float]]) -> str:
    priced = [layer for layer in prior if layer.el_pct is not None and layer.rol_pct is not None]
    missing = [layer for layer in prior if layer.el_m is None]
    if not knots:
        if not prior:
            return "Last year has no layers, so there is no programme curve."
        return "Last year has no layer with both a modelled expected loss and a limit, so there is no programme curve."
    parts = [
        "EL% and ROL% are each divided by that layer's limit, so layers of different size sit on one curve.",
    ]
    if len(knots) == 1:
        parts.append("Last year has one EL point, so the curve holds that layer's ROL flat.")
    else:
        parts.append("The curve joins last year's layers. Between them the ROL is read in a straight line. Past either end the ROL stays at the end point and that layer is left out of the programme rate.")
    if len(priced) > len(knots):
        parts.append("Layers that share an EL% are one point, at their premium-weighted ROL.")
    if missing:
        parts.append(f"{len(missing)} prior layer{'s' if len(missing) != 1 else ''} ha{'ve' if len(missing) != 1 else 's'} no modelled expected loss and {'are' if len(missing) != 1 else 'is'} not on the curve.")
    return " ".join(parts)


def _draw_curve(knots: list[tuple[float, float]], current_els: list[float | None]) -> list[tuple[float, float]]:
    if not knots:
        return []
    if len(knots) == 1:
        els = [knots[0][0]] + [el for el in current_els if el is not None]
        lo, hi = min(els), max(els)
        if hi - lo < 1e-6:
            pad = max(1.0, abs(lo) * 0.05)
            lo, hi = lo - pad, hi + pad
        return [(lo, knots[0][1]), (hi, knots[0][1])]
    return list(knots)


def _interpolate(knots: list[tuple[float, float]], el_pct: float) -> tuple[float, str]:
    if len(knots) == 1:
        return knots[0][1], "flat-point"
    if el_pct < knots[0][0] - 1e-6:
        return knots[0][1], "below"
    if el_pct > knots[-1][0] + 1e-6:
        return knots[-1][1], "above"
    for (x0, y0), (x1, y1) in zip(knots, knots[1:]):
        if x0 - 1e-9 <= el_pct <= x1 + 1e-9:
            span = x1 - x0
            if span <= 1e-9:
                return y1, "inside"
            return y0 + (el_pct - x0) / span * (y1 - y0), "inside"
    return knots[-1][1], "above"


def _fit_power(knots: list[tuple[float, float]]) -> tuple[float, float] | None:
    usable = [(el, rol) for el, rol in knots if el > _EL_EPS and rol > _EL_EPS]
    if len(usable) < 2:
        return None
    xs = [math.log(el) for el, _ in usable]
    ys = [math.log(rol) for _, rol in usable]
    n = float(len(xs))
    x_mean = sum(xs) / n
    y_mean = sum(ys) / n
    var_x = sum((x - x_mean) ** 2 for x in xs)
    if var_x <= 1e-18:
        return None
    cov = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys))
    slope = cov / var_x
    intercept = y_mean - slope * x_mean
    return intercept, slope


def _draw_power(
    power: tuple[float, float],
    knots: list[tuple[float, float]],
    current: list[RateChangeLayer],
) -> list[tuple[float, float]]:
    els = [el for el, rol in knots if el > _EL_EPS and rol > _EL_EPS]
    els.extend(layer.el_pct for layer in current if layer.el_pct is not None and layer.el_pct > _EL_EPS)
    if len(els) < 1:
        return []
    lo, hi = min(els), max(els)
    if hi <= lo:
        hi = lo * 1.25 if lo > 0 else lo + 1.0
    steps = 16
    intercept, slope = power
    line: list[tuple[float, float]] = []
    for step in range(steps + 1):
        el = lo + (hi - lo) * step / steps
        if el <= _EL_EPS:
            continue
        line.append((el, math.exp(intercept + slope * math.log(el))))
    return line


def _row(
    layer: RateChangeLayer,
    *,
    theoretical_rol: float | None,
    matched_label: str | None = None,
    matched_el: float | None = None,
    el_gap: float | None = None,
    in_headline: bool,
    note: str | None,
) -> MethodLayerRow:
    premium = layer.premium_m
    limit = layer.limit_m
    theoretical_premium = None
    rate = None
    if theoretical_rol is not None and limit is not None and limit > _MONEY_EPS:
        theoretical_premium = limit * theoretical_rol / 100.0
    if premium is not None and theoretical_premium is not None:
        rate = _change_pct(premium, theoretical_premium)
        if rate is None and in_headline:
            in_headline = False
            note = note or "Last year's rate on line is zero here, so the rate change is undefined."
    elif in_headline:
        in_headline = False
    return MethodLayerRow(
        layer_id=layer.layer_id,
        label=layer.label,
        el_pct=layer.el_pct,
        rol_pct=layer.rol_pct,
        premium_m=premium,
        attachment_m=layer.attachment_m,
        matched_label=matched_label,
        matched_el_pct=_pct(matched_el),
        el_gap_pts=_pct(el_gap),
        theoretical_rol_pct=_pct(theoretical_rol),
        theoretical_premium_m=_money(theoretical_premium),
        rate_change_pct=_pct(rate),
        in_headline=in_headline,
        note=note,
    )


def _method(
    method_id: str,
    label: str,
    *,
    primary: bool,
    uses_expected_loss: bool,
    independent_of_uplift: bool,
    note: str,
    layers: list[MethodLayerRow],
) -> RateMethodOut:
    used = [row for row in layers if row.in_headline and row.premium_m is not None and row.theoretical_premium_m is not None]
    actual = sum(row.premium_m or 0.0 for row in used)
    theoretical = sum(row.theoretical_premium_m or 0.0 for row in used)
    rate = _change_pct(actual, theoretical) if used else None
    return RateMethodOut(
        method_id=method_id,
        label=label,
        primary=primary,
        uses_expected_loss=uses_expected_loss,
        independent_of_uplift=independent_of_uplift,
        programme_rate_change_pct=_pct(rate),
        this_year_premium_m=_money(actual) if used else None,
        theoretical_premium_m=_money(theoretical) if used else None,
        premium_gap_m=_money(actual - theoretical) if used else None,
        note=note,
        layers=layers,
    )


def _skip_without_el(layer: RateChangeLayer) -> MethodLayerRow | None:
    if layer.el_m is None or layer.el_pct is None:
        return _row(layer, theoretical_rol=None, in_headline=False, note="No modelled expected loss on this layer.")
    if layer.limit_m is None or layer.limit_m <= _MONEY_EPS or layer.rol_pct is None or layer.premium_m is None:
        return _row(layer, theoretical_rol=None, in_headline=False, note="This layer has no limit and premium to price.")
    return None


def _curve_method(current: list[RateChangeLayer], prior: list[RateChangeLayer]) -> RateMethodOut:
    rows: list[MethodLayerRow] = []
    for layer in current:
        knots = _curve_knots(_same_basis(layer, prior))
        if not knots:
            rows.append(_row(layer, theoretical_rol=None, in_headline=False, note="Last year has no curve of this exposure basis to read."))
            continue
        skipped = _skip_without_el(layer)
        if skipped is not None:
            rows.append(skipped)
            continue
        theoretical, where = _interpolate(knots, layer.el_pct or 0.0)
        if where in ("below", "above"):
            rows.append(
                _row(
                    layer,
                    theoretical_rol=theoretical,
                    in_headline=False,
                    note="Outside last year's EL range. The curve is held flat past its ends, and this layer is left out of the programme rate.",
                )
            )
            continue
        flat = "Last year is a single EL point, so this uses that layer's ROL." if where == "flat-point" else None
        rows.append(_row(layer, theoretical_rol=theoretical, in_headline=True, note=flat))
    if not rows or all("no curve of this exposure basis" in (row.note or "") for row in rows):
        note = "Needs at least one prior layer of the same exposure basis with a modelled expected loss, a limit, and a rate on line."
    else:
        inside = sum(1 for row in rows if row.in_headline)
        priced = sum(1 for row in rows if row.el_pct is not None)
        note = (
            "Read this year's EL% on last year's EL%–ROL% curve of the same exposure basis. "
            "The premium on that curve is what last year would have charged for this year's loss. "
            "Rate change is this year's premium divided by that premium, minus one. "
            f"{inside} of {priced} layers with a modelled loss sit on the curve and form the programme rate."
        )
    return _method(
        "curve-interpolation",
        "Programme curve (EL% vs ROL%)",
        primary=False,
        uses_expected_loss=True,
        independent_of_uplift=False,
        note=note,
        layers=rows,
    )


def _power_method(current: list[RateChangeLayer], prior: list[RateChangeLayer]) -> RateMethodOut:
    rows: list[MethodLayerRow] = []
    fitted = False
    for layer in current:
        knots = _curve_knots(_same_basis(layer, prior))
        power = _fit_power(knots)
        if power is None:
            kind = _basis_name(_basis(layer))
            rows.append(
                _row(
                    layer,
                    theoretical_rol=None,
                    in_headline=False,
                    note=(
                        f"Power curve cannot be calculated for this {kind} layer. "
                        "It needs two prior layers of the same kind with a positive EL% and a positive ROL%, at different EL%."
                    ),
                )
            )
            continue
        skipped = _skip_without_el(layer)
        if skipped is not None:
            rows.append(skipped)
            continue
        el_pct = layer.el_pct or 0.0
        if el_pct <= _EL_EPS:
            rows.append(_row(layer, theoretical_rol=None, in_headline=False, note="EL% is zero, so a log curve has nothing to read."))
            continue
        intercept, slope = power
        usable = [(el, rol) for el, rol in knots if el > _EL_EPS and rol > _EL_EPS]
        lo = min(el for el, _ in usable)
        hi = max(el for el, _ in usable)
        theoretical = math.exp(intercept + slope * math.log(el_pct))
        outside = el_pct < lo - 1e-6 or el_pct > hi + 1e-6
        rows.append(
            _row(
                layer,
                theoretical_rol=theoretical,
                in_headline=True,
                note="This EL% sits outside the prior layers the line was fitted to." if outside else None,
            )
        )
        fitted = True
    if not fitted:
        note = "Needs two prior layers of the same exposure basis with a positive EL% and a positive ROL%, at different EL%."
    else:
        note = (
            "A straight line fitted through last year's layers of the same exposure basis, in log EL% and log ROL%. "
            "Occurrence is not fitted with aggregate. This year's EL% is read on that line. "
            "The line is a fit, not the price last year charged between its layers."
        )
    return _method(
        "power-curve",
        "Power curve (log EL% vs log ROL%)",
        primary=True,
        uses_expected_loss=True,
        independent_of_uplift=False,
        note=note,
        layers=rows,
    )


def _closest_prior(layer: RateChangeLayer, prior: list[RateChangeLayer]) -> RateChangeLayer | None:
    candidates = [
        item
        for item in _same_basis(layer, prior)
        if item.el_pct is not None and item.rol_pct is not None and item.limit_m
    ]
    if not candidates or layer.el_pct is None:
        return None

    def sort_key(item: RateChangeLayer) -> tuple:
        el_gap = abs((item.el_pct or 0.0) - (layer.el_pct or 0.0))
        attach_gap = abs((item.attachment_m or 0.0) - (layer.attachment_m or 0.0))
        return (round(el_gap, 6), round(attach_gap, 6), -(item.premium_m or 0.0), item.layer_id)

    return min(candidates, key=sort_key)


def _matched_el_method(current: list[RateChangeLayer], prior: list[RateChangeLayer]) -> RateMethodOut:
    rows: list[MethodLayerRow] = []
    usable_prior = any(item.el_pct is not None and item.rol_pct is not None for item in prior)
    for layer in current:
        skipped = _skip_without_el(layer)
        if skipped is not None:
            rows.append(skipped)
            continue
        if not usable_prior:
            rows.append(_row(layer, theoretical_rol=None, in_headline=False, note="Last year has no layer with a modelled EL%."))
            continue
        match = _closest_prior(layer, prior)
        if match is None or match.rol_pct is None:
            rows.append(_row(layer, theoretical_rol=None, in_headline=False, note="No prior layer to match."))
            continue
        gap = (layer.el_pct or 0.0) - (match.el_pct or 0.0)
        rows.append(
            _row(
                layer,
                theoretical_rol=match.rol_pct,
                matched_label=match.label,
                matched_el=match.el_pct,
                el_gap=gap,
                in_headline=True,
                note=None if abs(gap) <= 0.05 else f"Closest prior EL% is {abs(gap):.2f} pts away.",
            )
        )
    return _method(
        "matched-el",
        "ROL ratio at the nearest EL%",
        primary=False,
        uses_expected_loss=True,
        independent_of_uplift=False,
        note=(
            "Each layer this year is paired with last year's layer whose EL% is closest. "
            "Rate change is this year's ROL divided by that layer's ROL, minus one. The EL gap is shown with the pair."
        ),
        layers=rows,
    )


def _same_attachment(layer: RateChangeLayer, prior: list[RateChangeLayer]) -> RateChangeLayer | None:
    if layer.attachment_m is None:
        return None
    matches = [
        item
        for item in _same_basis(layer, prior)
        if item.attachment_m is not None
        and abs(item.attachment_m - layer.attachment_m) <= _ATTACH_EPS
        and item.rol_pct is not None
        and item.limit_m
    ]
    if not matches:
        return None

    def sort_key(item: RateChangeLayer) -> tuple:
        limit_gap = abs((item.limit_m or 0.0) - (layer.limit_m or 0.0))
        return (round(limit_gap, 6), item.layer_id)

    return min(matches, key=sort_key)


def _same_attachment_method(current: list[RateChangeLayer], prior: list[RateChangeLayer]) -> RateMethodOut:
    rows: list[MethodLayerRow] = []
    for layer in current:
        if layer.limit_m is None or layer.limit_m <= _MONEY_EPS or layer.rol_pct is None or layer.premium_m is None:
            rows.append(_row(layer, theoretical_rol=None, in_headline=False, note="This layer has no limit and premium to price."))
            continue
        if layer.attachment_m is None:
            rows.append(_row(layer, theoretical_rol=None, in_headline=False, note="This layer has no attachment."))
            continue
        match = _same_attachment(layer, prior)
        if match is None or match.rol_pct is None:
            rows.append(_row(layer, theoretical_rol=None, in_headline=False, note="No prior layer at this attachment."))
            continue
        limit_note = None
        if match.limit_m is not None and layer.limit_m is not None and abs(match.limit_m - layer.limit_m) > _ATTACH_EPS:
            limit_note = "Limits differ. The comparison is premium on line, applied to this year's limit."
        rows.append(
            _row(
                layer,
                theoretical_rol=match.rol_pct,
                matched_label=match.label,
                in_headline=True,
                note=limit_note,
            )
        )
    return _method(
        "same-attachment",
        "Premium on line at the same attachment",
        primary=False,
        uses_expected_loss=False,
        independent_of_uplift=True,
        note=(
            "Layers are paired only when the attachment and the exposure basis are the same. An occurrence layer is not paired with an aggregate layer. "
            "Rate change is this year's premium on line divided by last year's, minus one. "
            "Expected loss is not used, so the house uplift does not move this figure."
        ),
        layers=rows,
    )
