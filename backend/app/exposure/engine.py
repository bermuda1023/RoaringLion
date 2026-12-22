"""Unified deterministic Exposure -> Loss -> Layer Structure engine.

Combines:
1. Exposure Eclipse's PCS-calibrated damage curves (``damage_curves.py``) and
   lognormal uncertainty bands (``lognormal_band``),
2. Exposure Eclipse's XOL layer calculator (``layer_calc.py`` — single scenarios
   plus full damage-ratio payout curve sweep), and
3. RoaringLion's Rust deterministic recovery & erosion engine
   (``evaluate_deterministic_run`` — reinstatements, RIP due, aggregate deductible
   erosion, UNADJUSTED vs ADJUSTED house uplift, and Lineage RunManifest).

Read-only with respect to CMS: never binds or mutates live contracts.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import Field

from app.engine.slice_runner import evaluate_deterministic_run
from app.exposure.catalog import SCENARIO_PRESETS, build_client_exposure_detail, industry_index_tiv_m_for_ilw
from app.exposure.damage_curves import lognormal_band, resolve_curve_set
from app.exposure.layer_calc import (
    DEFAULT_SWEEP_DAMAGE_RATIOS,
    LayerOutcome,
    ScenarioResult,
    evaluate_layer_filter_routing,
    layers_from_contract,
    normalize_event_region_perils,
    run_scenario,
    run_sweep,
)
from app.models.common import CamelModel
from app.models.domain import DeterministicLossRow, DeterministicRunRequest, DeterministicRunResponse
from app.models.enums import LossSourceType, ViewOfRisk
from app.models.phase1 import ContractFull
from app.services.contracts import contract_to_programme_deal
from app.services.lineage import LineageRegistry


class ExposureScenarioInput(CamelModel):
    label: str | None = None
    region_peril_key: str | None = None
    gross_loss_m: float | None = Field(default=None, ge=0, le=1_000_000)
    damage_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    wind_mph: float | None = Field(default=None, ge=0.0, le=250.0)
    exposed_fraction: float | None = Field(default=None, ge=0.0, le=1.0)
    occurrence_datetime: str | None = None


class PushExposureRequest(CamelModel):
    programme_id: str
    mode: Literal["PRESET", "WIND_CURVE", "DAMAGE_RATIO", "DIRECT_LOSS"] = "PRESET"
    preset_id: str | None = None
    event_name: str | None = None
    event_peril: str | None = None
    event_regions: list[str] | None = None
    event_region_perils: list[str] | None = None
    wind_mph: float | None = Field(default=None, ge=0.0, le=250.0)
    damage_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    gross_loss_m: float | None = Field(default=None, ge=0.0, le=1_000_000.0)
    exposed_fraction: float | None = Field(default=None, ge=0.0, le=1.0)
    region_perils: list[str] | None = None
    curve_set_id: str | None = None
    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    hours_clause: int = Field(default=72, ge=0, le=8760)
    include_sweep: bool = True
    run_roaring_lion_trace: bool = True
    scenarios: list[ExposureScenarioInput] = Field(default_factory=list, max_length=25)


class LayerOutcomeWire(CamelModel):
    layer_id: str | None = None
    layer_code: str | None = None
    layer_type: str
    name: str | None = None
    deductible_m: float
    limit_m: float
    share: float
    loss_to_layer_m: float
    ceded_loss_m: float
    exhausted: bool
    filtered_out: bool = False
    filter_reason: str | None = None
    upstream_filters: list[str] = Field(default_factory=list)


class ScenarioResultWire(CamelModel):
    label: str | None = None
    tiv_m: float | None = None
    damage_ratio: float | None = None
    ground_up_loss_m: float
    layers: list[LayerOutcomeWire]
    total_ceded_m: float
    cedent_net_loss_m: float


class PushExposureResponse(CamelModel):
    programme_id: str
    cedent_name: str
    programme_name: str
    exposure_eclipse_programme_id: str
    currency: str
    mode: str
    curve_set_id: str
    curve_set_label: str
    region_perils_evaluated: list[str]
    event_peril: str | None = None
    event_regions: list[str] = Field(default_factory=list)
    event_region_perils: list[str] = Field(default_factory=list)
    filtered_out_layer_count: int = 0
    total_tiv_m: float
    exposed_tiv_m: float
    exposed_fraction: float
    effective_damage_ratio: float
    ground_up_loss_m: float
    loss_band_m: dict[str, float]
    tiv_by_segment_m: dict[str, float]
    tiv_by_region_peril_m: dict[str, float]
    scenarios: list[ScenarioResultWire]
    payout_sweep: list[ScenarioResultWire]
    deterministic_trace: DeterministicRunResponse | None = None
    notes: list[str] = Field(default_factory=list)


def _to_wire_outcome(o: LayerOutcome) -> LayerOutcomeWire:
    return LayerOutcomeWire(
        layer_id=o.layer_id,
        layer_code=o.layer_code,
        layer_type=o.layer_type,
        name=o.name,
        deductible_m=o.deductible,
        limit_m=o.limit,
        share=o.share,
        loss_to_layer_m=o.loss_to_layer,
        ceded_loss_m=o.ceded_loss,
        exhausted=o.exhausted,
        filtered_out=o.filtered_out,
        filter_reason=o.filter_reason,
        upstream_filters=list(o.upstream_filters),
    )


def _to_wire_scenario(s: ScenarioResult) -> ScenarioResultWire:
    return ScenarioResultWire(
        label=s.label,
        tiv_m=s.tiv,
        damage_ratio=s.damage_ratio,
        ground_up_loss_m=s.ground_up_loss,
        layers=[_to_wire_outcome(l) for l in s.layers],
        total_ceded_m=s.total_ceded,
        cedent_net_loss_m=s.cedent_net_loss,
    )


def _select_default_preset(region_perils: list[str]):
    rp_set = set(region_perils)
    for preset in SCENARIO_PRESETS:
        if rp_set.intersection(preset.region_perils):
            return preset
    return SCENARIO_PRESETS[0]


def _tiv_by_stated_region(detail, active_rps: list[str]) -> dict[str, float]:
    """Insured value under each stated region-peril, with group codes covering their states."""
    from app.exposure.catalog import region_peril_covers

    out: dict[str, float] = {}
    for rp in active_rps:
        best: dict[str, float] = {}
        for g in detail.geographies:
            if region_peril_covers(g.region_peril, [rp]) and g.tiv_m > best.get(g.geography_id, 0.0):
                best[g.geography_id] = g.tiv_m
        if best:
            out[rp] = round(sum(best.values()), 2)
    return out


def push_exposure_through_layers(
    req: PushExposureRequest,
    contract: ContractFull,
    lineage: LineageRegistry,
    *,
    prior_contract: ContractFull | None = None,
    linked_edm_override: str | None = None,
    linked_job_id: str | None = None,
) -> PushExposureResponse:
    """Run Exposure Eclipse exposure/loss math and push through the client's RoaringLion layers."""
    detail = build_client_exposure_detail(
        contract,
        prior_contract=prior_contract,
        linked_edm_override=linked_edm_override,
        linked_job_id=linked_job_id,
    )
    curve, notes = resolve_curve_set(req.curve_set_id)
    layer_terms = layers_from_contract(contract)

    # Keep a stated group code such as US-SE-WS. Uploaded rows use the state,
    # US-NC-WS, and dropping the group would either miss those rows or, when
    # nothing matches, fall through to the whole deal.
    requested = [rp for rp in (req.region_perils or []) if rp]
    active_rps = requested or list(detail.region_perils)
    if not active_rps:
        active_rps = list(detail.granular_tiv_m.keys())

    # Compute max-across-perils TIV for the evaluated region-perils.
    # For pure ILW contracts, evaluate against regional industry insured TIV so damage
    # ratios produce industry-index losses on the $Bn trigger scale. For mixed stacks
    # (both UNL XOL layers and ILW layers), keep scoped_tiv_m on client TIV and pass
    # industry_tiv separately so ordinary OCC_XL/AGG_XL layers never see industry-scale loss.
    has_ilw_layer = any(l.is_ilw for l in layer_terms)
    is_pure_ilw = (
        (bool(layer_terms) and all(l.is_ilw for l in layer_terms))
        or (not layer_terms and (contract.structure.value == "ILW" or contract.instrument.value == "INDUSTRY_INDEX"))
    )
    industry_tiv_m: float | None = None
    if is_pure_ilw:
        scoped_tiv_m = industry_index_tiv_m_for_ilw(contract)
        notes.append(
            f"ILW index trigger evaluated against regional industry insured TIV (${scoped_tiv_m / 1000:,.0f}B)."
        )
    else:
        from app.exposure.catalog import region_peril_covers

        max_by_geo: dict[str, float] = {}
        for g in detail.geographies:
            if region_peril_covers(g.region_peril, active_rps):
                if g.tiv_m > max_by_geo.get(g.geography_id, 0.0):
                    max_by_geo[g.geography_id] = g.tiv_m
        # A failed match is zero. It is never the whole deal.
        scoped_tiv_m = round(sum(max_by_geo.values()), 2) if max_by_geo else 0.0
        if has_ilw_layer:
            industry_tiv_m = industry_index_tiv_m_for_ilw(contract)
            notes.append(
                f"Mixed stack: UNL layers evaluated on client TIV (${scoped_tiv_m:,.0f}M); "
                f"ILW layers evaluated on regional industry TIV (${industry_tiv_m / 1000:,.0f}B)."
            )

    seg_total = sum(detail.segment_tiv_m.values()) or 1.0
    scoped_segment_tiv = {
        seg: round(scoped_tiv_m * (val / seg_total), 2)
        for seg, val in detail.segment_tiv_m.items()
    }

    preset = None
    if req.preset_id:
        preset = next((p for p in SCENARIO_PRESETS if p.preset_id == req.preset_id), None)
        if preset is None:
            raise KeyError(f"Unknown scenario preset '{req.preset_id}'")
    elif req.mode == "PRESET":
        preset = _select_default_preset(active_rps)

    if req.exposed_fraction is not None:
        exposed_fraction = req.exposed_fraction
    elif preset is not None and req.mode == "PRESET":
        exposed_fraction = preset.exposed_fraction
    else:
        exposed_fraction = 0.45
    exposed_tiv_m = round(scoped_tiv_m * exposed_fraction, 4)

    def _compute_wind_loss_m(wind_mph: float, frac: float) -> tuple[float, float]:
        tiv_exp = scoped_tiv_m * frac
        if tiv_exp <= 0:
            return 0.0, 0.0
        if scoped_segment_tiv:
            loss_m = sum(
                (seg_tiv * frac) * curve.dr(seg, wind_mph)
                for seg, seg_tiv in scoped_segment_tiv.items()
            )
        else:
            ratio = (
                req.damage_ratio
                if req.damage_ratio is not None
                else (preset.default_damage_ratio if preset is not None else 0.04)
            )
            loss_m = tiv_exp * ratio
            if "Occupancy was not provided" not in " ".join(notes):
                notes.append(
                    "Occupancy was not provided. Ground-up loss uses the event damage ratio, not an occupancy curve."
                )
        dr = loss_m / tiv_exp if tiv_exp > 0 else 0.0
        return round(loss_m, 4), round(dr, 6)

    # Resolve explicit event loss-type tags (peril + region(s)) and evaluate Structuring Studio filter nodes
    ev_peril, ev_regions, ev_rps = normalize_event_region_perils(
        event_peril=req.event_peril,
        event_regions=req.event_regions,
        event_region_perils=req.event_region_perils,
    )
    if not ev_rps and preset is not None and req.mode == "PRESET":
        ev_peril, ev_regions, ev_rps = normalize_event_region_perils(
            event_peril=preset.peril,
            event_region_perils=list(preset.region_perils),
        )

    filter_routing = evaluate_layer_filter_routing(
        contract,
        event_peril=ev_peril,
        event_regions=ev_regions,
        event_region_perils=ev_rps,
    )
    filtered_out_count = sum(1 for l in layer_terms if (r := filter_routing.get(l.layer_id or "")) is not None and not r.passed)
    if filtered_out_count > 0:
        tag_label = ", ".join(ev_rps) if ev_rps else " / ".join(filter(None, [ev_peril, ", ".join(ev_regions)]))
        notes.append(
            f"Structuring Studio filter nodes excluded {filtered_out_count} of {len(layer_terms)} layer(s) for event tag '{tag_label}'."
        )

    # Determine primary scenario(s)
    scenario_results: list[ScenarioResult] = []
    det_rows: list[DeterministicLossRow] = []
    primary_rp = active_rps[0]
    if ev_rps:
        overlap_ev = [rp for rp in ev_rps if rp in active_rps]
        primary_rp = overlap_ev[0] if overlap_ev else ev_rps[0]
    elif preset is not None:
        overlap = [rp for rp in preset.region_perils if rp in active_rps]
        if overlap:
            primary_rp = overlap[0]

    if req.scenarios:
        for idx, sc in enumerate(req.scenarios, start=1):
            sc_frac = sc.exposed_fraction if sc.exposed_fraction is not None else exposed_fraction
            sc_tiv = round(scoped_tiv_m * sc_frac, 4)
            if sc.gross_loss_m is not None:
                gu = sc.gross_loss_m
                dr = (gu / sc_tiv) if sc_tiv > 0 else 0.0
            elif sc.wind_mph is not None:
                gu, dr = _compute_wind_loss_m(sc.wind_mph, sc_frac)
            elif sc.damage_ratio is not None:
                dr = sc.damage_ratio
                gu = round(sc_tiv * dr, 4)
            else:
                dr = 0.05
                gu = round(sc_tiv * dr, 4)
            lbl = sc.label or f"Scenario {idx}"
            ind_gu = round(industry_tiv_m * sc_frac * dr, 4) if industry_tiv_m is not None else None
            sc_routing = (
                evaluate_layer_filter_routing(contract, event_region_perils=[sc.region_peril_key])
                if sc.region_peril_key
                else filter_routing
            )
            scenario_results.append(
                run_scenario(
                    layer_terms,
                    gross_loss=gu,
                    tiv=sc_tiv,
                    damage_ratio=dr,
                    label=lbl,
                    industry_gross_loss=ind_gu,
                    filter_routing=sc_routing,
                )
            )
            default_dt = (
                datetime(contract.treaty_year, 9, 1, 12, 0, tzinfo=timezone.utc) + timedelta(days=idx)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            det_rows.append(
                DeterministicLossRow(
                    loss_id=f"EE-{idx}",
                    event_name=lbl,
                    occurrence_datetime=sc.occurrence_datetime or default_dt,
                    region_peril_key=sc.region_peril_key or primary_rp,
                    ground_up_loss=gu,
                    currency=contract.currency,
                    source_type=LossSourceType.MANUAL,
                    source_ref=f"exposure-eclipse:{detail.exposure_eclipse_programme_id}",
                )
            )
    else:
        if req.mode == "DIRECT_LOSS" and req.gross_loss_m is not None:
            gu = round(req.gross_loss_m, 4)
            dr = round(gu / exposed_tiv_m, 6) if exposed_tiv_m > 0 else 0.0
            lbl = req.event_name or f"Direct Loss ({contract.currency} {gu:g}M)"
            ev_dt = f"{contract.treaty_year}-09-15T12:00:00Z"
        elif req.mode == "DAMAGE_RATIO":
            dr = req.damage_ratio if req.damage_ratio is not None else 0.05
            gu = round(exposed_tiv_m * dr, 4)
            lbl = req.event_name or f"{dr * 100:.2f}% Damage Ratio on Exposed TIV"
            ev_dt = f"{contract.treaty_year}-09-15T12:00:00Z"
        elif req.mode == "WIND_CURVE":
            wind = req.wind_mph if req.wind_mph is not None else 130.0
            gu, dr = _compute_wind_loss_m(wind, exposed_fraction)
            lbl = req.event_name or f"Wind Footprint {wind:g} mph ({curve.id})"
            ev_dt = f"{contract.treaty_year}-09-15T12:00:00Z"
        else:
            # PRESET mode
            assert preset is not None
            if preset.wind_mph is not None:
                gu, dr = _compute_wind_loss_m(preset.wind_mph, exposed_fraction)
                notes.append(
                    f"Used Exposure Eclipse curve '{curve.id}' at {preset.wind_mph:g} mph marine peak ({preset.name})."
                )
            else:
                dr = preset.default_damage_ratio
                gu = round(exposed_tiv_m * dr, 4)
                notes.append(
                    f"Applied {preset.name} deterministic damage ratio ({dr * 100:.2f}%) to exposed TIV."
                )
            lbl = req.event_name or preset.name
            ev_dt = preset.event_date

        ind_gu = round(industry_tiv_m * exposed_fraction * dr, 4) if industry_tiv_m is not None else None
        scenario_results.append(
            run_scenario(
                layer_terms,
                gross_loss=gu,
                tiv=exposed_tiv_m,
                damage_ratio=dr,
                label=lbl,
                industry_gross_loss=ind_gu,
                filter_routing=filter_routing,
            )
        )
        det_rows.append(
            DeterministicLossRow(
                loss_id="EE-1",
                event_name=lbl,
                occurrence_datetime=ev_dt,
                region_peril_key=primary_rp,
                ground_up_loss=gu,
                currency=contract.currency,
                source_type=LossSourceType.MANUAL,
                source_ref=f"exposure-eclipse:{detail.exposure_eclipse_programme_id}",
            )
        )

    primary_gu = scenario_results[0].ground_up_loss if scenario_results else 0.0
    primary_dr = scenario_results[0].damage_ratio or 0.0 if scenario_results else 0.0
    band = lognormal_band(primary_gu, curve.sigma_log_event)

    sweep_results = (
        run_sweep(
            layer_terms,
            exposed_tiv_m,
            DEFAULT_SWEEP_DAMAGE_RATIOS,
            industry_tiv=(industry_tiv_m * exposed_fraction) if industry_tiv_m is not None else None,
            filter_routing=filter_routing,
        )
        if req.include_sweep and layer_terms
        else []
    )

    det_trace: DeterministicRunResponse | None = None
    if req.run_roaring_lion_trace and det_rows:
        deal = contract_to_programme_deal(contract)
        det_trace = evaluate_deterministic_run(
            DeterministicRunRequest(
                programme_id=contract.programme_id,
                view=req.view,
                hours_clause=req.hours_clause,
                losses=det_rows,
            ),
            deal,
            lineage,
        )

    return PushExposureResponse(
        programme_id=contract.programme_id,
        cedent_name=contract.cedent_name,
        programme_name=contract.programme_name,
        exposure_eclipse_programme_id=detail.exposure_eclipse_programme_id,
        currency=contract.currency,
        mode=req.mode,
        curve_set_id=curve.id,
        curve_set_label=curve.label,
        region_perils_evaluated=active_rps,
        event_peril=ev_peril,
        event_regions=ev_regions,
        event_region_perils=ev_rps,
        filtered_out_layer_count=filtered_out_count,
        total_tiv_m=detail.total_tiv_m,
        exposed_tiv_m=exposed_tiv_m,
        exposed_fraction=exposed_fraction,
        effective_damage_ratio=primary_dr,
        ground_up_loss_m=primary_gu,
        loss_band_m=band,
        tiv_by_segment_m=scoped_segment_tiv,
        tiv_by_region_peril_m=_tiv_by_stated_region(detail, active_rps),
        scenarios=[_to_wire_scenario(s) for s in scenario_results],
        payout_sweep=[_to_wire_scenario(s) for s in sweep_results],
        deterministic_trace=det_trace,
        notes=notes,
    )
