"""Experience Rating: Pareto / GPD / Lognormal Severity Fitting & Optional Per-Layer EL Blending.

Fits analytical severity distributions + Poisson frequency to trended historical claims and
evaluates exact expected layer losses through the programme's layer tower.
Blending into Loss Ratios is strictly optional per layer and defaults to 100% Cat Model.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from typing import Any, Literal

import numpy as np
from pydantic import Field

from app.db.database import get_session
from app.db.models import LayerElBlendRecord, LayerPerilElFitRecord
from app.models.common import CamelModel


CurveFamily = Literal["PARETO", "GPD", "LOGNORMAL"]


class ParetoLayerInput(CamelModel):
    layer_id: str
    layer_code: str = ""
    label: str = ""
    attachment: float = 0.0
    limit: float = 0.0
    deposit_premium: float = 0.0
    modeled_el: float | None = None
    hist_burn_el: float | None = None
    # None means no annual cap. 0 means the year stops at one limit.
    reinstatements: float | None = None


class ParetoFitRequest(CamelModel):
    programme_id: str
    trended_losses: list[float] = Field(default_factory=list)
    # Parallel to trended_losses. Used only to cap the empirical burn by year.
    loss_years: list[int] | None = None
    num_years: int = Field(default=15, ge=1, le=200)
    threshold_m: float | None = Field(default=None, ge=0.0)
    model_family: CurveFamily = "PARETO"
    tail_cap_m: float | None = Field(default=None, gt=0.0)
    layers: list[ParetoLayerInput] = Field(default_factory=list)


class ParetoRpPoint(CamelModel):
    return_period: int
    severity_m: float


class ParetoLayerResult(CamelModel):
    layer_id: str
    layer_code: str
    label: str
    attachment: float
    limit: float
    modeled_el_m: float | None = None
    hist_burn_el_m: float | None = None
    pareto_el_m: float
    pareto_lr_pct: float | None = None


class ParetoFitResponse(CamelModel):
    programme_id: str
    model_family: CurveFamily
    threshold_m: float
    n_exceedances: int
    num_years: int
    annual_frequency_lambda: float
    alpha: float | None = None
    xi: float | None = None
    sigma: float | None = None
    mu: float | None = None
    ks_stat: float
    return_period_curve: list[ParetoRpPoint] = Field(default_factory=list)
    layers: list[ParetoLayerResult] = Field(default_factory=list)
    note: str = ""


class LayerElBlendItem(CamelModel):
    layer_id: str
    cat_model_weight: float = Field(default=1.0, ge=0.0, le=1.0)
    hist_burn_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    pareto_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    hist_burn_el_m: float | None = None
    pareto_el_m: float | None = None
    pareto_model: str | None = None


class LayerElBlendSaveRequest(CamelModel):
    blends: list[LayerElBlendItem] = Field(default_factory=list)


class ExtraModelBlendEntry(CamelModel):
    """Weights and 100%-basis ELs for a secondary cat model view (e.g. AIR, RMS, KCC)."""

    vendor: str
    unadjusted_el_100_m: float | None = None
    cat_model_el_100_m: float | None = None
    unadjusted_weight: float = Field(default=0.0, ge=0.0, le=5.0)
    cat_model_weight: float = Field(default=0.0, ge=0.0, le=5.0)


class LayerPerilElFitItem(CamelModel):
    layer_id: str
    peril: str
    unadjusted_el_100_m: float | None = None
    cat_model_el_100_m: float | None = None
    hist_burn_el_100_m: float | None = None
    pareto_el_100_m: float | None = None
    pareto_model: str | None = None
    # Stored as entered. A total other than 1 is kept and is not used for expected profit.
    unadjusted_weight: float = Field(default=0.0, ge=0.0, le=5.0)
    cat_model_weight: float = Field(default=1.0, ge=0.0, le=5.0)
    hist_burn_weight: float = Field(default=0.0, ge=0.0, le=5.0)
    pareto_weight: float = Field(default=0.0, ge=0.0, le=5.0)
    primary_vendor: str | None = None
    rollup_baseline_el_100_m: float | None = None
    extra_models: list[ExtraModelBlendEntry] = Field(default_factory=list)


class LayerPerilElFitSaveRequest(CamelModel):
    fits: list[LayerPerilElFitItem] = Field(default_factory=list)
    # Updates stored losses on rows that already exist. Does not create rows or change weights.
    losses_only: bool = False


class LayerPerilCatElRow(CamelModel):
    layer_id: str
    total_cat_el_100_m: float
    by_peril: dict[str, float] = Field(default_factory=dict)
    unadjusted_total_100_m: float = 0.0
    unadjusted_by_peril: dict[str, float] = Field(default_factory=dict)
    modelled_perils: list[str] = Field(default_factory=list)
    by_region_peril: dict[str, float] = Field(default_factory=dict)
    unadjusted_by_region_peril: dict[str, float] = Field(default_factory=dict)
    modelled_region_perils: list[str] = Field(default_factory=list)


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _norm_pdf(z: float) -> float:
    return math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)


def _mills_ratio(a: float) -> float:
    """phi(a) / (1 - Phi(a)). Large a uses the mills asymptotic so the tail does not underflow."""
    if a > 8.0:
        return a
    tail = max(1e-15, 1.0 - _norm_cdf(a))
    return _norm_pdf(a) / tail


def _fit_truncated_lognormal(exceedances: list[float], threshold: float) -> tuple[float, float]:
    """Method of moments for a lognormal left-truncated at the POT threshold.

    The naive mean and sd of ln(exceedances) are the moments of the truncated sample, so they
    understate the parent sigma. Matching E[Y | Y > c] and Var(Y | Y > c) restores the parent.
    """
    logs = np.log(np.maximum(np.asarray(exceedances, dtype=np.float64), 1e-12))
    n = int(logs.size)
    sample_mean = float(np.mean(logs)) if n else 0.0
    sample_var = float(np.var(logs, ddof=1)) if n > 1 else 0.25
    mu = sample_mean
    sigma = max(0.05, math.sqrt(max(sample_var, 1e-8)))
    c = math.log(max(float(threshold), 1e-12))
    for _ in range(40):
        a = (c - mu) / sigma
        lam = _mills_ratio(a)
        denom = max(1e-6, 1.0 + a * lam - lam * lam)
        sigma_new = max(0.05, math.sqrt(max(sample_var, 1e-8) / denom))
        mu_new = sample_mean - sigma_new * lam
        mu = 0.5 * mu + 0.5 * mu_new
        sigma = 0.5 * sigma + 0.5 * sigma_new
    return mu, max(0.05, sigma)


def _capped_poisson_el(lam: float, severity: float, annual_cap: float | None) -> float:
    """E[min(N * severity, cap)] for N ~ Poisson(lam). No cap returns lam * severity."""
    if annual_cap is None or annual_cap <= 0.0 or lam <= 0.0 or severity <= 0.0:
        return lam * severity
    expect = 0.0
    prob = math.exp(-lam)
    max_k = int(lam + 12.0 * math.sqrt(max(lam, 1e-9)) + 20.0)
    for k in range(max_k + 1):
        expect += min(k * severity, annual_cap) * prob
        prob *= lam / (k + 1)
        if prob < 1e-12 and k > lam:
            break
    return expect


def _hist_layer_burn(
    losses: list[float],
    years: list[int] | None,
    attachment: float,
    limit: float,
    num_years: int,
    reinstatements: float | None,
) -> float:
    annual = None if reinstatements is None else limit * (1.0 + max(0.0, float(reinstatements)))
    use_years = years is not None and len(years) == len(losses)
    if not use_years:
        total = sum(min(max(float(x) - attachment, 0.0), limit) for x in losses if float(x) > 1e-9)
        return total / float(max(1, num_years))
    by_year: dict[int, float] = {}
    for year, raw in zip(years or [], losses):
        layer = min(max(float(raw) - attachment, 0.0), limit)
        if layer <= 0.0:
            continue
        by_year[int(year)] = by_year.get(int(year), 0.0) + layer
        if annual is not None:
            by_year[int(year)] = min(by_year[int(year)], annual)
    return sum(by_year.values()) / float(max(1, num_years))


def _integrate_survival(surv_fn: Any, a: float, b: float, steps: int = 256) -> float:
    if b <= a + 1e-12:
        return 0.0
    xs = np.linspace(a, b, steps + 1)
    ys = np.array([max(0.0, min(1.0, float(surv_fn(float(x))))) for x in xs], dtype=np.float64)
    # np.trapz was removed in NumPy 2.0 (renamed np.trapezoid); support both.
    trap = getattr(np, "trapezoid", None) or getattr(np, "trapz")
    return float(trap(ys, xs))


def fit_pareto_burn_model(req: ParetoFitRequest) -> ParetoFitResponse:
    pos = sorted(float(x) for x in req.trended_losses if float(x) > 1e-9)
    if not pos:
        return ParetoFitResponse(
            programme_id=req.programme_id,
            model_family=req.model_family,
            threshold_m=float(req.threshold_m or 0.0),
            n_exceedances=0,
            num_years=req.num_years,
            annual_frequency_lambda=0.0,
            ks_stat=0.0,
            layers=[
                ParetoLayerResult(
                    layer_id=l.layer_id,
                    layer_code=l.layer_code,
                    label=l.label,
                    attachment=l.attachment,
                    limit=l.limit,
                    modeled_el_m=l.modeled_el,
                    hist_burn_el_m=l.hist_burn_el,
                    pareto_el_m=0.0,
                    pareto_lr_pct=0.0 if l.deposit_premium > 1e-6 else None,
                )
                for l in req.layers
            ],
            note="No positive trended claim events available to fit a curve.",
        )

    u = float(req.threshold_m) if (req.threshold_m is not None and req.threshold_m > 0) else max(0.1, pos[0] * 0.95)
    exc = [x for x in pos if x >= u]
    if len(exc) < 2:
        u = max(0.1, pos[0] * 0.95)
        exc = list(pos)
    n = len(exc)
    lam = n / float(req.num_years)
    cap = float(req.tail_cap_m) if req.tail_cap_m is not None else None

    alpha: float | None = None
    xi: float | None = None
    sigma: float | None = None
    mu: float | None = None

    if req.model_family == "PARETO":
        log_sum = sum(math.log(max(x / u, 1.0 + 1e-9)) for x in exc)
        alpha = max(1.05, min(8.0, n / max(log_sum, 1e-6)))

        def surv(x: float) -> float:
            if x <= u:
                return 1.0
            return (u / x) ** alpha  # type: ignore[operator]

        def inv_surv(p: float) -> float:
            return u * (max(p, 1e-9) ** (-1.0 / alpha))  # type: ignore[operator]

    elif req.model_family == "GPD":
        # Probability-Weighted Moments (Hosking & Wallis) for Generalized Pareto above threshold u
        ys = np.array([x - u for x in exc], dtype=np.float64)
        mean_y = float(np.mean(ys))
        if n >= 3:
            ranks = np.arange(n, dtype=np.float64)
            # a1 = (1/n) sum (1 - p_j) y_(j), plotting position p_j = (j - 0.35)/n, j = 1..n ascending
            t1 = float(np.mean(ys * (1.0 - (ranks + 0.65) / float(n))))
            # Hosking & Wallis (1987): xi = 2 - a0 / (a0 - 2 a1)
            denom = max(mean_y - 2.0 * t1, 1e-6)
            xi_est = 2.0 - mean_y / denom
            xi = max(-0.25, min(0.75, xi_est))
            sigma = max(1e-4, mean_y * (1.0 - xi))
        else:
            xi = 0.25
            sigma = max(1e-4, mean_y * (1.0 - xi))

        def surv(x: float) -> float:
            if x <= u:
                return 1.0
            y = x - u
            if abs(xi) < 1e-6:  # type: ignore[arg-type]
                return math.exp(-y / sigma)  # type: ignore[operator]
            arg = 1.0 + (xi * y) / sigma  # type: ignore[operator]
            if arg <= 0.0:
                return 0.0
            return arg ** (-1.0 / xi)  # type: ignore[operator]

        def inv_surv(p: float) -> float:
            p_c = max(p, 1e-9)
            if abs(xi) < 1e-6:  # type: ignore[arg-type]
                return u - sigma * math.log(p_c)  # type: ignore[operator]
            return u + (sigma / xi) * (p_c ** (-xi) - 1.0)  # type: ignore[operator]

    else:  # LOGNORMAL
        mu, sigma = _fit_truncated_lognormal(exc, u)

        # Peaks-over-threshold: condition the lognormal on X >= u so S(u) = 1 and the
        # return-period curve is monotonic from the threshold upwards.
        s_u = max(1e-12, 1.0 - _norm_cdf((math.log(max(u, 1e-9)) - mu) / sigma))

        def surv(x: float) -> float:
            if x <= u:
                return 1.0
            return min(1.0, (1.0 - _norm_cdf((math.log(x) - mu) / sigma)) / s_u)  # type: ignore[operator]

        def inv_surv(p: float) -> float:
            # Bisection for quantile
            lo, hi = u, max(exc[-1] * 25.0, 1000.0)
            for _ in range(48):
                mid = 0.5 * (lo + hi)
                if surv(mid) > p:
                    lo = mid
                else:
                    hi = mid
            return 0.5 * (lo + hi)

    # Goodness-of-fit Kolmogorov-Smirnov statistic on exceedances
    ks_vals = []
    for idx, x in enumerate(exc):
        emp_cdf = (idx + 1) / float(n)
        emp_cdf_prev = idx / float(n)
        model_cdf = 1.0 - surv(x)
        ks_vals.append(max(abs(emp_cdf - model_cdf), abs(model_cdf - emp_cdf_prev)))
    ks_stat = round(max(ks_vals) if ks_vals else 0.0, 4)

    # Return-period ground-up severity curve: 1 - exp(-lam * S(x)) = 1/RP => S(x) = -ln(1 - 1/RP)/lam
    rp_curve: list[ParetoRpPoint] = []
    for rp in (2, 5, 10, 25, 50, 100, 250):
        target_s = -math.log(1.0 - 1.0 / float(rp)) / max(lam, 1e-9)
        if target_s >= 1.0:
            sev = u
        else:
            sev = inv_surv(target_s)
        if cap is not None:
            sev = min(sev, cap)
        rp_curve.append(ParetoRpPoint(return_period=rp, severity_m=round(sev, 3)))

    # Analytical expected layer loss through each layer in the tower
    layer_out: list[ParetoLayerResult] = []
    for l in req.layers:
        a = max(0.0, float(l.attachment))
        lim = max(0.0, float(l.limit))
        b = a + lim
        if cap is not None:
            b = min(b, cap)
        if b <= a + 1e-9:
            exp_sev = 0.0
        elif req.model_family == "PARETO" and alpha is not None:
            below_u = max(0.0, min(b, u) - a)
            hi_a = max(a, u)
            hi_b = max(b, u)
            if hi_b > hi_a + 1e-9:
                if abs(alpha - 1.0) > 1e-6:
                    above_u = (u ** alpha) / (alpha - 1.0) * (hi_a ** (1.0 - alpha) - hi_b ** (1.0 - alpha))
                else:
                    above_u = u * math.log(hi_b / hi_a)
            else:
                above_u = 0.0
            exp_sev = below_u + above_u
        else:
            exp_sev = _integrate_survival(surv, a, b)

        annual_cap = None if l.reinstatements is None else lim * (1.0 + max(0.0, float(l.reinstatements)))
        pareto_el = round(_capped_poisson_el(lam, exp_sev, annual_cap), 4)
        # Exact 100%-basis empirical Historical Burn EL from the same peril's trended losses.
        # Years, when supplied, apply the same annual reinstatement cap as the frontend.
        hist_burn_el = (
            l.hist_burn_el
            if l.hist_burn_el is not None
            else round(
                _hist_layer_burn(list(req.trended_losses), req.loss_years, a, lim, req.num_years, l.reinstatements),
                4,
            )
        )
        lr_pct = round((pareto_el / l.deposit_premium) * 100.0, 2) if l.deposit_premium > 1e-6 else None
        layer_out.append(
            ParetoLayerResult(
                layer_id=l.layer_id,
                layer_code=l.layer_code,
                label=l.label,
                attachment=round(a, 3),
                limit=round(lim, 3),
                modeled_el_m=l.modeled_el,
                hist_burn_el_m=hist_burn_el,
                pareto_el_m=pareto_el,
                pareto_lr_pct=lr_pct,
            )
        )

    return ParetoFitResponse(
        programme_id=req.programme_id,
        model_family=req.model_family,
        threshold_m=round(u, 3),
        n_exceedances=n,
        num_years=req.num_years,
        annual_frequency_lambda=round(lam, 4),
        alpha=round(alpha, 4) if alpha is not None else None,
        xi=round(xi, 4) if xi is not None else None,
        sigma=round(sigma, 4) if sigma is not None else None,
        mu=round(mu, 4) if mu is not None else None,
        ks_stat=ks_stat,
        return_period_curve=rp_curve,
        layers=layer_out,
        note="Analytical Pareto/GPD expected losses feed optional per-layer Loss Ratio blending; correlated portfolio EP/TVaR rollups remain on the 100k cat YELT.",
    )


def load_layer_el_blends(programme_id: str) -> list[LayerElBlendItem]:
    with get_session() as session:
        rows = (
            session.query(LayerElBlendRecord)
            .filter(LayerElBlendRecord.programme_id == programme_id)
            .all()
        )
        return [
            LayerElBlendItem(
                layer_id=r.layer_id,
                cat_model_weight=float(r.cat_model_weight),
                hist_burn_weight=float(r.hist_burn_weight),
                pareto_weight=float(r.pareto_weight),
                hist_burn_el_m=r.hist_burn_el_m,
                pareto_el_m=r.pareto_el_m,
                pareto_model=r.pareto_model,
            )
            for r in rows
        ]


def save_layer_el_blends(programme_id: str, blends: list[LayerElBlendItem]) -> list[LayerElBlendItem]:
    now = datetime.now(timezone.utc)
    with get_session() as session:
        for b in blends:
            total = float(b.cat_model_weight) + float(b.hist_burn_weight) + float(b.pareto_weight)
            if total > 1e-6:
                w_cat = float(b.cat_model_weight) / total
                w_hist = float(b.hist_burn_weight) / total
                w_par = float(b.pareto_weight) / total
            else:
                w_cat, w_hist, w_par = 1.0, 0.0, 0.0
            pk = f"{programme_id}::{b.layer_id}"
            row = session.get(LayerElBlendRecord, pk)
            if row is None:
                row = LayerElBlendRecord(id=pk, programme_id=programme_id, layer_id=b.layer_id)
                session.add(row)
            row.cat_model_weight = round(w_cat, 4)
            row.hist_burn_weight = round(w_hist, 4)
            row.pareto_weight = round(w_par, 4)
            row.hist_burn_el_m = b.hist_burn_el_m
            row.pareto_el_m = b.pareto_el_m
            row.pareto_model = b.pareto_model
            row.updated_at = now
        session.commit()
    return load_layer_el_blends(programme_id)


def _parse_extra_models_envelope(raw: str | None) -> tuple[str | None, float | None, list[ExtraModelBlendEntry]]:
    if not raw:
        return None, None, []
    try:
        parsed = json.loads(raw)
    except Exception:
        return None, None, []
    primary_vendor: str | None = None
    rollup_baseline: float | None = None
    if isinstance(parsed, dict):
        pv = str(parsed.get("primaryVendor") or "").strip().upper()
        primary_vendor = pv or None
        raw_rb = parsed.get("rollupBaselineEl100M")
        if raw_rb is not None:
            try:
                rollup_baseline = float(raw_rb)
            except (TypeError, ValueError):
                rollup_baseline = None
        items = parsed.get("extraModels")
    elif isinstance(parsed, list):
        items = parsed
    else:
        return None, None, []
    if not isinstance(items, list):
        return primary_vendor, rollup_baseline, []
    out: list[ExtraModelBlendEntry] = []
    for item in items:
        if isinstance(item, dict) and item.get("vendor"):
            try:
                out.append(ExtraModelBlendEntry.model_validate(item))
            except Exception:
                continue
    return primary_vendor, rollup_baseline, out


def _parse_extra_models_doc(raw: str | None) -> tuple[str | None, list[ExtraModelBlendEntry]]:
    pv, _, extras = _parse_extra_models_envelope(raw)
    return pv, extras


def _parse_extra_models(raw: str | None) -> list[ExtraModelBlendEntry]:
    return _parse_extra_models_envelope(raw)[2]


def _dump_extra_models_doc(
    primary_vendor: str | None,
    extras: list[dict[str, Any]],
    rollup_baseline_el_100_m: float | None = None,
) -> str:
    pv = (primary_vendor or "").strip().upper() or None
    if pv or rollup_baseline_el_100_m is not None:
        doc: dict[str, Any] = {"extraModels": extras}
        if pv:
            doc["primaryVendor"] = pv
        if rollup_baseline_el_100_m is not None:
            doc["rollupBaselineEl100M"] = round(float(rollup_baseline_el_100_m), 6)
        return json.dumps(doc)
    return json.dumps(extras)


def load_layer_peril_fits(programme_id: str) -> list[LayerPerilElFitItem]:
    with get_session() as session:
        rows = (
            session.query(LayerPerilElFitRecord)
            .filter(LayerPerilElFitRecord.programme_id == programme_id)
            .all()
        )
        out: list[LayerPerilElFitItem] = []
        for r in rows:
            pv, rb, extras = _parse_extra_models_envelope(getattr(r, "extra_models_json", None))
            out.append(
                LayerPerilElFitItem(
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
            )
        return out


def save_layer_peril_fits(
    programme_id: str,
    fits: list[LayerPerilElFitItem],
    *,
    losses_only: bool = False,
    clear_unmodelled: bool = False,
) -> list[LayerPerilElFitItem]:
    now = datetime.now(timezone.utc)
    with get_session() as session:
        # When saving full Experience Mix weights (losses_only=False), remove stale Region-Peril
        # override rows (e.g. `US-FL-WS`) for any layer in this save that are no longer present in
        # `fits`, so switching back from Region-Peril overrides to a parent peril (`WS`) actually
        # takes effect instead of being shadowed by leftover hyphenated rows.
        if not losses_only and fits:
            incoming_layers = {f.layer_id for f in fits}
            incoming_keys = {(f.layer_id, f.peril.strip().upper() or "ALL") for f in fits}
            existing_rows = (
                session.query(LayerPerilElFitRecord)
                .filter(LayerPerilElFitRecord.programme_id == programme_id)
                .all()
            )
            for ex in existing_rows:
                ex_peril = (ex.peril or "").strip().upper()
                if (
                    ex.layer_id in incoming_layers
                    and "-" in ex_peril
                    and (ex.layer_id, ex_peril) not in incoming_keys
                ):
                    session.delete(ex)
        for f in fits:
            peril_u = f.peril.strip().upper() or "ALL"
            pk = f"{programme_id}::{f.layer_id}::{peril_u}"
            row = session.get(LayerPerilElFitRecord, pk)
            if row is None:
                if losses_only:
                    continue
                row = LayerPerilElFitRecord(id=pk, programme_id=programme_id, layer_id=f.layer_id, peril=peril_u)
                session.add(row)
            if f.hist_burn_el_100_m is not None:
                row.hist_burn_el_100_m = f.hist_burn_el_100_m
            if f.pareto_el_100_m is not None:
                row.pareto_el_100_m = f.pareto_el_100_m
            if f.pareto_model is not None:
                row.pareto_model = f.pareto_model
            stored_pv, stored_rb, parsed_extras = _parse_extra_models_envelope(getattr(row, "extra_models_json", None))
            if losses_only:
                existing_extra = {em.vendor.strip().upper(): em for em in parsed_extras}
                incoming_pv = (f.primary_vendor or "").strip().upper() or None
                eff_rb = (
                    f.rollup_baseline_el_100_m
                    if (f.rollup_baseline_el_100_m is not None or clear_unmodelled)
                    else stored_rb
                )
                # Match vendor EL updates by vendor name even if primary rollup vendor flipped
                if stored_pv and incoming_pv and stored_pv != incoming_pv:
                    if incoming_pv in existing_extra:
                        target_em = existing_extra[incoming_pv]
                        if f.unadjusted_el_100_m is not None or clear_unmodelled:
                            target_em.unadjusted_el_100_m = f.unadjusted_el_100_m
                        if f.cat_model_el_100_m is not None or clear_unmodelled:
                            target_em.cat_model_el_100_m = f.cat_model_el_100_m
                    elif f.unadjusted_el_100_m is not None or f.cat_model_el_100_m is not None:
                        existing_extra[incoming_pv] = ExtraModelBlendEntry(
                            vendor=incoming_pv,
                            unadjusted_el_100_m=f.unadjusted_el_100_m,
                            cat_model_el_100_m=f.cat_model_el_100_m,
                            unadjusted_weight=0.0,
                            cat_model_weight=0.0,
                        )
                    for em in f.extra_models or []:
                        key = em.vendor.strip().upper()
                        if not key:
                            continue
                        if key == stored_pv:
                            if em.unadjusted_el_100_m is not None or clear_unmodelled:
                                row.unadjusted_el_100_m = em.unadjusted_el_100_m
                            if em.cat_model_el_100_m is not None or clear_unmodelled:
                                row.cat_model_el_100_m = em.cat_model_el_100_m
                        elif key in existing_extra:
                            prev = existing_extra[key]
                            if em.unadjusted_el_100_m is not None or clear_unmodelled:
                                prev.unadjusted_el_100_m = em.unadjusted_el_100_m
                            if em.cat_model_el_100_m is not None or clear_unmodelled:
                                prev.cat_model_el_100_m = em.cat_model_el_100_m
                        else:
                            existing_extra[key] = ExtraModelBlendEntry(
                                vendor=key,
                                unadjusted_el_100_m=em.unadjusted_el_100_m,
                                cat_model_el_100_m=em.cat_model_el_100_m,
                                unadjusted_weight=0.0,
                                cat_model_weight=0.0,
                            )
                else:
                    if f.unadjusted_el_100_m is not None or clear_unmodelled:
                        row.unadjusted_el_100_m = f.unadjusted_el_100_m
                    if f.cat_model_el_100_m is not None or clear_unmodelled:
                        row.cat_model_el_100_m = f.cat_model_el_100_m
                    eff_primary = stored_pv or incoming_pv
                    for em in f.extra_models or []:
                        key = em.vendor.strip().upper()
                        if not key or (eff_primary and key == eff_primary):
                            continue
                        prev = existing_extra.get(key)
                        if prev is not None:
                            if em.unadjusted_el_100_m is not None or clear_unmodelled:
                                prev.unadjusted_el_100_m = em.unadjusted_el_100_m
                            if em.cat_model_el_100_m is not None or clear_unmodelled:
                                prev.cat_model_el_100_m = em.cat_model_el_100_m
                        else:
                            existing_extra[key] = ExtraModelBlendEntry(
                                vendor=key,
                                unadjusted_el_100_m=em.unadjusted_el_100_m,
                                cat_model_el_100_m=em.cat_model_el_100_m,
                                unadjusted_weight=0.0,
                                cat_model_weight=0.0,
                            )
                eff_pv = stored_pv or incoming_pv
                if existing_extra or eff_pv or eff_rb is not None:
                    row.extra_models_json = _dump_extra_models_doc(
                        eff_pv,
                        [em.model_dump(by_alias=True) for em in existing_extra.values()],
                        rollup_baseline_el_100_m=eff_rb,
                    )
                row.updated_at = now
                continue
            if f.unadjusted_el_100_m is not None or clear_unmodelled:
                row.unadjusted_el_100_m = f.unadjusted_el_100_m
            if f.cat_model_el_100_m is not None or clear_unmodelled:
                row.cat_model_el_100_m = f.cat_model_el_100_m
            row.unadjusted_weight = round(min(5.0, max(0.0, float(f.unadjusted_weight))), 4)
            row.cat_model_weight = round(min(5.0, max(0.0, float(f.cat_model_weight))), 4)
            row.hist_burn_weight = round(min(5.0, max(0.0, float(f.hist_burn_weight))), 4)
            row.pareto_weight = round(min(5.0, max(0.0, float(f.pareto_weight))), 4)
            pv_clean = (f.primary_vendor or "").strip().upper() or None
            eff_full_rb = f.rollup_baseline_el_100_m if f.rollup_baseline_el_100_m is not None else stored_rb
            sanitized_extras = [
                {
                    "vendor": em.vendor.strip().upper(),
                    "unadjustedEl100M": em.unadjusted_el_100_m,
                    "catModelEl100M": em.cat_model_el_100_m,
                    "unadjustedWeight": round(min(5.0, max(0.0, float(em.unadjusted_weight))), 4),
                    "catModelWeight": round(min(5.0, max(0.0, float(em.cat_model_weight))), 4),
                }
                for em in (f.extra_models or [])
                if em.vendor and em.vendor.strip() and em.vendor.strip().upper() != (pv_clean or "")
            ]
            row.extra_models_json = _dump_extra_models_doc(
                pv_clean, sanitized_extras, rollup_baseline_el_100_m=eff_full_rb
            )
            row.updated_at = now
        session.commit()
    try:
        from app.services.calc_cache import mark_results_stale

        mark_results_stale()
    except Exception:
        pass
    return load_layer_peril_fits(programme_id)
