"""Hurricane impact payload for one deal or the sliced book (Exposure Eclipse HurricaneImpactPanel parity)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.exposure.catalog import (
    _attribute_scale_factor,
    build_client_exposure_detail,
    geo_matches_region_set,
)
from app.exposure.damage_curves import resolve_curve_set
from app.exposure.hurdat2 import KT_TO_MPH, TrackPoint, fetch_hurdat2_catalog
from app.exposure.hurricane_impact import (
    DEFAULT_SSHWS_ASSUMPTIONS,
    CountyTiv,
    StormImpact,
    cached_storm_impact,
    client_county_tiv,
    county_impact_wire,
    normalize_assumptions,
    price_county,
)
from app.exposure.portfolio_stress import CustomStormInput, PortfolioStressTestRequest, _filter_contracts
from app.models.common import CamelModel
from app.models.enums import is_outwards_hedge
from app.models.phase1 import ContractFull

TIV_BASIS_NOTE = (
    "County TIV matches the Exposure Map and Geography Drilldown directly (each state's "
    "windstorm TIV is distributed across its counties by US windstorm industry TIV share)."
)


class HurricaneImpactRequest(CamelModel):
    storm_id: str | None = None
    custom_storm: CustomStormInput | None = None
    scope: Literal["deal", "portfolio"] = "deal"
    programme_id: str | None = None
    statuses: list[str] | None = None
    perils: list[str] | None = None
    regions: list[str] | None = None
    offices: list[str] | None = None
    cedents: list[str] | None = None
    search: str | None = None
    occupancies: list[str] | None = None
    constructions: list[str] | None = None
    year_built: list[str] | None = None
    stories: list[str] | None = None
    coastal_bands: list[str] | None = None
    damage_model: Literal["custom", "pcs"] = "custom"
    by_category: dict[str, dict[str, float]] | None = None
    county_exposed_fraction: dict[str, float] = Field(default_factory=dict)
    curve_set_id: str | None = None
    use_nwp_cap: bool = False


def resolve_storm_track(
    storm_id: str | None,
    custom_storm: CustomStormInput | None,
) -> tuple[str, str, int, tuple[TrackPoint, ...], float | None, bool]:
    """(storm_id, name, year, track, rmax_override_nm, synthetic)."""
    if custom_storm and custom_storm.track:
        track = tuple(
            TrackPoint(
                datetime_utc=p.datetime or "",
                record_id="L" if p.record_id == "L" or getattr(p, "is_landfall", False) else p.record_id,
                status=p.status or ("HU" if p.wind_kt >= 64 else "TS"),
                lat=p.lat,
                lon=p.lon,
                wind_kt=p.wind_kt,
                pressure_mb=p.pressure_mb,
            )
            for p in custom_storm.track
        )
        return custom_storm.storm_id, custom_storm.name, custom_storm.year, track, custom_storm.rmax_nm, True
    catalog, _, _ = fetch_hurdat2_catalog()
    sid = (storm_id or "AL092022").upper()
    storm = next((s for s in catalog if s.storm_id.upper() == sid), None)
    if storm is None:
        raise KeyError(f"Unknown HURDAT2 storm '{storm_id}'")
    return storm.storm_id, storm.name, storm.year, storm.track, None, False


def segment_weights(segment_tiv_m: dict[str, float]) -> dict[str, float]:
    total = sum(segment_tiv_m.values()) or 1.0
    return {k: v / total for k, v in segment_tiv_m.items() if v > 0}


def build_hurricane_impact(
    req: HurricaneImpactRequest,
    contracts: list[ContractFull],
    *,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    sid, name, year, track, rmax_override, synthetic = resolve_storm_track(req.storm_id, req.custom_storm)
    model_wind = None
    if req.use_nwp_cap:
        from app.exposure.wind_forecast import outer_wind_cap

        pts = [(p.lat, p.lon) for p in track if p.wind_kt >= 34]
        model_wind = outer_wind_cap(pts)
    impact: StormImpact = cached_storm_impact(
        sid, track, rmax_override_nm=rmax_override, model_wind=model_wind,
    )
    curve, notes = resolve_curve_set(req.curve_set_id)
    assumptions = normalize_assumptions(req.by_category)
    linked = linked_edm_by_prog or {}
    by_id = {c.programme_id: c for c in contracts}

    if req.scope == "deal":
        c = by_id.get(req.programme_id or "")
        if c is None:
            raise KeyError("Programme not found")
        scoped = [c]
    else:
        scoped = _filter_contracts(
            contracts,
            PortfolioStressTestRequest(
                statuses=req.statuses, perils=req.perils, regions=req.regions,
                offices=req.offices, cedents=req.cedents, search=req.search,
            ),
        )

    # county -> list[(programme, CountyTiv, segment weights)]
    contributions: dict[str, list[tuple[ContractFull, Any, dict[str, float]]]] = {}
    scope_tiv_m = 0.0
    matched_programmes = 0
    attribute_excluded_programmes = 0
    attribute_excluded_tiv_m = 0.0
    occupancy_provided = False
    currency_source = scoped
    if req.scope == "portfolio":
        currency_source = [c for c in scoped if not is_outwards_hedge(c)]
    currency = currency_source[0].currency if currency_source else "USD"

    peril_set = {p.strip().upper() for p in req.perils if p.strip()} if (req.scope == "portfolio" and req.perils) else None
    region_set = {r.strip().upper() for r in req.regions if r.strip()} if (req.scope == "portfolio" and req.regions) else None
    occ_set = {x.strip().upper() for x in req.occupancies if x.strip()} if (req.scope == "portfolio" and req.occupancies) else None
    const_set = {x.strip() for x in req.constructions if x.strip()} if (req.scope == "portfolio" and req.constructions) else None
    yb_set = {x.strip() for x in req.year_built if x.strip()} if (req.scope == "portfolio" and req.year_built) else None
    st_set = {x.strip() for x in req.stories if x.strip()} if (req.scope == "portfolio" and req.stories) else None
    coast_set = {x.strip().lower() for x in req.coastal_bands if x.strip()} if (req.scope == "portfolio" and req.coastal_bands) else None

    for c in scoped:
        if req.scope == "portfolio" and is_outwards_hedge(c):
            continue
        prior = by_id.get(c.prior_contract_id) if c.prior_contract_id else None
        edm_ov, job_id = linked.get(c.programme_id, (None, None))
        detail = build_client_exposure_detail(c, prior_contract=prior, linked_edm_override=edm_ov, linked_job_id=job_id)

        if req.scope == "portfolio":
            from app.exposure.attribute_filter import AttributeFilters, matched_tiv_m, programme_attribute_result

            attr_filters = AttributeFilters(
                occupancies=occ_set,
                constructions=const_set,
                year_built=yb_set,
                stories=st_set,
                coastal_bands=coast_set,
            )
            filtered_geos = [
                g
                for g in detail.geographies
                if (not peril_set or g.peril in peril_set)
                and geo_matches_region_set(g, region_set)
            ]
            if not filtered_geos:
                continue
            if attr_filters.enabled:
                max_rows: dict[str, Any] = {}
                for g in filtered_geos:
                    prev = max_rows.get(g.geography_id)
                    if prev is None or g.tiv_m > prev.tiv_m:
                        max_rows[g.geography_id] = g
                facts = programme_attribute_result(
                    list(max_rows.values()),
                    attr_filters,
                    full_tiv_m=sum(g.tiv_m for g in max_rows.values()),
                )
                if facts.excluded:
                    attribute_excluded_programmes += 1
                    attribute_excluded_tiv_m += facts.full_tiv_m
                    continue
                kept = []
                for g in filtered_geos:
                    matched = matched_tiv_m(g, attr_filters)
                    if matched <= 0:
                        continue
                    kept.append(g.model_copy(update={"tiv_m": matched}))
                filtered_geos = kept
                if not filtered_geos:
                    attribute_excluded_programmes += 1
                    attribute_excluded_tiv_m += facts.full_tiv_m
                    continue
            attr_scale = 1.0
            if detail.segment_tiv_m:
                occupancy_provided = True
            max_by_gid: dict[str, float] = {}
            for g in filtered_geos:
                if g.tiv_m > max_by_gid.get(g.geography_id, 0.0):
                    max_by_gid[g.geography_id] = g.tiv_m
            scope_tiv_m += sum(max_by_gid.values()) * attr_scale
            matched_programmes += 1

            raw_seg = (
                {k: v for k, v in detail.segment_tiv_m.items() if k.upper() in occ_set}
                if occ_set
                else detail.segment_tiv_m
            )
            seg_w = segment_weights(raw_seg)
            for gid, ct in client_county_tiv(filtered_geos, raw_seg).items():
                scaled_ct = (
                    CountyTiv(
                        round(ct.tiv_m * attr_scale, 4),
                        round(ct.residential_m * attr_scale, 4),
                        round(ct.commercial_m * attr_scale, 4),
                        round(ct.auto_m * attr_scale, 4),
                    )
                    if attr_scale < 1.0
                    else ct
                )
                if scaled_ct.tiv_m > 0:
                    contributions.setdefault(gid, []).append((c, scaled_ct, seg_w))
        else:
            scope_tiv_m += detail.total_tiv_m
            matched_programmes += 1
            if detail.segment_tiv_m:
                occupancy_provided = True
            seg_w = segment_weights(detail.segment_tiv_m)
            for gid, ct in client_county_tiv(detail.geographies, detail.segment_tiv_m).items():
                contributions.setdefault(gid, []).append((c, ct, seg_w))

    counties_out: list[dict[str, Any]] = []
    by_state: dict[str, dict[str, Any]] = {}
    tot = {"tiv": 0.0, "res": 0.0, "com": 0.0, "auto": 0.0, "mean": 0.0, "low": 0.0, "high": 0.0, "pcs": 0.0, "custom": 0.0}
    with_tiv = 0
    for ci in impact.counties:
        contribs = contributions.get(ci.geography_id, [])
        exp = req.county_exposed_fraction.get(ci.geoid, 1.0)
        tiv = res = com = auto = 0.0
        mean = low = high = pcs_mean = custom_mean = 0.0
        prog_rows: list[dict[str, Any]] = []
        for c, ct, seg_w in contribs:
            m, lo, hi = price_county(ct.tiv_m, ci, model=req.damage_model, assumptions=assumptions, curve=curve, segment_weights=seg_w, exposed_fraction=exp)
            pm, _, _ = price_county(ct.tiv_m, ci, model="pcs", assumptions=assumptions, curve=curve, segment_weights=seg_w, exposed_fraction=exp)
            cm, _, _ = price_county(ct.tiv_m, ci, model="custom", assumptions=assumptions, curve=curve, segment_weights=seg_w, exposed_fraction=exp)
            tiv += ct.tiv_m
            res += ct.residential_m
            com += ct.commercial_m
            auto += ct.auto_m
            mean += m
            low += lo
            high += hi
            pcs_mean += pm
            custom_mean += cm
            prog_rows.append({"programmeId": c.programme_id, "cedentName": c.cedent_name, "programmeName": c.programme_name, "tivM": round(ct.tiv_m, 2), "lossMeanM": round(m, 3), "pcsLossM": round(pm, 3)})
        has_tiv = tiv > 0
        with_tiv += 1 if has_tiv else 0
        prog_rows.sort(key=lambda r: -r["tivM"])
        counties_out.append({
            **county_impact_wire(ci),
            "hasTiv": has_tiv,
            "tivM": round(tiv, 2),
            "residentialTivM": round(res, 2),
            "commercialTivM": round(com, 2),
            "autoTivM": round(auto, 2),
            "segmentWeights": {k: round(v, 4) for k, v in (contribs[0][2] if len(contribs) == 1 else _blend_weights(contribs)).items()},
            "exposedFraction": exp,
            "lossMeanM": round(mean, 3),
            "lossLowM": round(low, 3),
            "lossHighM": round(high, 3),
            "pcsLossM": round(pcs_mean, 3),
            "customLossM": round(custom_mean, 3),
            "programmeCount": len(contribs),
            "byProgramme": prog_rows,
        })
        for k, v in (("tiv", tiv), ("res", res), ("com", com), ("auto", auto), ("mean", mean), ("low", low), ("high", high), ("pcs", pcs_mean), ("custom", custom_mean)):
            tot[k] += v
        st = by_state.setdefault(ci.state, {"state": ci.state, "counties": 0, "tivM": 0.0, "lossMeanM": 0.0, "peakWindKt": 0})
        st["counties"] += 1
        st["tivM"] += tiv
        st["lossMeanM"] += mean
        st["peakWindKt"] = max(st["peakWindKt"], ci.max_wind_kt)

    if not occupancy_provided:
        notes.append("Occupancy was not provided. The PCS figure is not an occupancy-adjusted loss.")
    peak_kt = max((c.max_wind_kt for c in impact.counties), default=0)
    panel_band = (curve.fit or {}).get("panelBand") or {}
    return {
        "stormId": sid,
        "stormName": name,
        "year": year,
        "synthetic": synthetic,
        "scope": req.scope,
        "programmeId": req.programme_id if req.scope == "deal" else None,
        "programmeCount": matched_programmes,
        "currency": currency,
        "damageModel": req.damage_model,
        "assumptions": {str(k): v for k, v in assumptions.items()},
        "defaultAssumptions": {str(k): v for k, v in DEFAULT_SSHWS_ASSUMPTIONS.items()},
        "curveSetId": curve.id,
        "panelBand": {"lowFactor": panel_band.get("lowFactor"), "highFactor": panel_band.get("highFactor")},
        "reconRmaxShare": impact.recon_rmax_share,
        "footprint": impact.footprint,
        "geojson": impact.geojson,
        "summary": {
            "countiesImpacted": len(impact.counties),
            "countiesWithTiv": with_tiv,
            "peakWindKt": peak_kt,
            "peakWindMph": round(peak_kt * KT_TO_MPH, 1),
            "scopeTivM": round(scope_tiv_m, 2),
            "tivInFieldM": round(tot["tiv"], 2),
            "exposedFraction": round(tot["tiv"] / scope_tiv_m, 6) if scope_tiv_m > 0 else 0.0,
            "residentialTivM": round(tot["res"], 2),
            "commercialTivM": round(tot["com"], 2),
            "autoTivM": round(tot["auto"], 2),
            "lossMeanM": round(tot["mean"], 3),
            "lossLowM": round(tot["low"], 3),
            "lossHighM": round(tot["high"], 3),
            "pcsLossM": round(tot["pcs"], 3),
            "customLossM": round(tot["custom"], 3),
            "occupancyProvided": occupancy_provided,
            "attributeExclusion": {
                "excludedProgrammeCount": attribute_excluded_programmes,
                "excludedTivM": round(attribute_excluded_tiv_m, 2),
            },
        },
        "counties": counties_out,
        "byState": sorted(
            ({**v, "tivM": round(v["tivM"], 2), "lossMeanM": round(v["lossMeanM"], 3)} for v in by_state.values()),
            key=lambda r: -r["lossMeanM"],
        ),
        "tivBasis": TIV_BASIS_NOTE,
        "notes": notes + impact.notes,
    }


def _blend_weights(contribs: list[tuple[Any, Any, dict[str, float]]]) -> dict[str, float]:
    total = sum(ct.tiv_m for _, ct, _ in contribs) or 1.0
    out: dict[str, float] = {}
    for _, ct, w in contribs:
        for k, v in w.items():
            out[k] = out.get(k, 0.0) + v * ct.tiv_m / total
    return out
