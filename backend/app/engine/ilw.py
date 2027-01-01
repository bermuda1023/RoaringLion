"""Instant ILW Pricing & Portfolio Hedge-Effectiveness Engine over Background Industry YELTs."""

from __future__ import annotations

import json
import time

import numpy as np
import roaring_lion_engine as rle

from app.engine.occurrences import occurrence_index
from app.engine.sim_generator import YeltTable, rp_keys_for
from app.models.domain import BreadcrumbStep
from app.models.enums import ContractDirection, IlwTriggerType
from app.models.phase1 import IlwPriceRequest, IlwPriceResponse
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.region_taxonomy import RegionDefinition, build_area_lookup, load_region_taxonomy


class UnknownRegionPerilError(ValueError):
    """The request names a region-peril the industry table does not have."""


_US_ALL = "US-ALL-"
_US_NAMES = frozenset({"US", "USA", "U.S.", "U.S.A.", "U S", "U S A", "UNITED STATES", "UNITED STATES OF AMERICA"})
# The states, and the two short region names the house list uses (SE, MW; NE is also Nebraska).
_US_AREAS = frozenset(
    "AL AK AZ AR CA CO CT DC DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI MN MO MS MT NC ND NE NH NJ NM NV NY "
    "OH OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY SE MW".split()
)
# Codes of other countries (ISO 3166), plus EU and UK as loss files write them. Left out, so that
# they are asked about: US islands with a code of their own (PR, VI, GU, AS, MP, UM), and NA and GL,
# which loss files use for North America and for the whole world.
_OTHER_COUNTRIES = frozenset(
    "AD AE AF AG AI AL AM AO AQ AR AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ "
    "CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET EU FI FJ FK "
    "FM FO FR GA GB GD GE GF GG GH GI GM GN GP GQ GR GS GT GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS "
    "IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML "
    "MM MN MO MQ MR MS MT MU MV MW MX MY MZ NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PS "
    "PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ "
    "TK TL TM TN TO TR TT TV TW TZ UA UG UK UY UZ VA VC VE VG VN VU WF WS YE YT ZA ZM ZW".split()
)


def _area_in_us(area: str) -> bool | None:
    """Whether an area code is in the US, read from the code alone. None when the code cannot say.

    `US-TX` is in the US. With a hyphen the first part is the country, so `CA-BC` is Canada, and
    `TX-NORTH` is Texas because no country is called TX. A bare state code is the state, except
    when it is also a country code (`LA` is Louisiana and Laos): then the code alone cannot say.
    """
    head, _, rest = area.partition("-")
    if head in ("US", "USA"):
        return True
    if head in _OTHER_COUNTRIES:
        return None if head in _US_AREAS and not rest else False
    return True if head in _US_AREAS else None


def _region_in_us(region: RegionDefinition) -> bool | None:
    """Whether a region of the region map is in the US. None when the map does not settle it.

    The stated country decides. A member area that names another country in its own code
    contradicts it. The country is typed by hand: text that is no country code settles nothing.
    With no country stated, every member area has to agree.
    """
    areas = [str(a).strip().upper() for a in region.areas if str(a).strip()]
    country = region.country.strip().upper().replace("-", " ")
    if country:
        stated = True if country in _US_NAMES else False if len(country) <= 3 else None
        found = ({stated} | {_area_in_us(a) for a in areas if "-" in a}) - {None}
    else:
        found = {_area_in_us(a) for a in areas}
    return found.pop() if len(found) == 1 else None


def us_all_keys(keys: list[str], code: str) -> list[str]:
    """The keys of a table that `US-ALL-<peril>` stands for, spelled as the table spells them.

    It means every US state or region key of that peril, whether the region map lists it or not,
    written `US-TX-WS` or `TX-WS`. A key of that peril that may be in the US but cannot be placed
    is an error that names it. It is never left out without saying so.
    """
    wanted_peril = code.strip().upper()[len(_US_ALL):]
    areas: dict[str, str] = {}
    for key in keys:
        area, _, peril = str(key).strip().upper().rpartition("-")
        if area and peril == wanted_peril:
            areas[str(key)] = area
    taxonomy = load_region_taxonomy()
    exact, _labels = build_area_lookup(taxonomy.regions)
    regions = {r.region_code.strip().upper(): r for r in taxonomy.regions}
    placed: dict[str, bool | None] = {}
    for key, area in areas.items():
        region = regions.get(exact[area][0]) if area in exact else None
        in_us = True if area.split("-", 1)[0] in ("US", "USA") else _region_in_us(region) if region else None
        if in_us is None and not (region and region.country.strip()):
            in_us = _area_in_us(area)
        placed[key] = in_us
    # LA, AL, MS, CA ... are states and countries. When the table also has a bare code that can
    # only be a state (TX) and none that can only be a country (FR), its bare codes are states.
    bare = {_area_in_us(area) for area in areas.values() if len(area) == 2 and area != "US"}
    if True in bare and False not in bare:
        for key, area in areas.items():
            if placed[key] is None and area in _US_AREAS:
                placed[key] = True
    unclear = sorted(key for key, in_us in placed.items() if in_us is None)
    if unclear:
        raise UnknownRegionPerilError(
            f"{code.strip().upper()} cannot tell whether {', '.join(unclear[:8])} is in the US. "
            "Name the region-perils you want, or give the region's country in the region map."
        )
    found = [key for key, in_us in placed.items() if in_us]
    if not found:
        raise UnknownRegionPerilError(
            f"{code.strip().upper()} matches no key on this industry table. "
            f"The table has: {', '.join(sorted(str(k).strip().upper() for k in keys)[:12])}."
        )
    return found


def evaluate_ilw_trial_payouts(ind_yelt: YeltTable, req: IlwPriceRequest) -> tuple[np.ndarray, float, float]:
    """Compute annual ILW payout vector ($M) across all trials, plus attach & exhaust probabilities (%).

    `ind_yelt.losses` are in $B industry loss.
    """
    yelt_keys = rp_keys_for(ind_yelt)
    key_to_id = {str(k).strip().upper(): idx for idx, k in enumerate(yelt_keys)}
    allowed = set(req.region_perils)
    if not allowed or any(str(k).strip().upper() == "ALL" for k in allowed):
        mask = np.ones(len(ind_yelt.losses), dtype=bool)
    else:
        # US-ALL-WS means every US wind key this table has, and US-ALL-EQ every US earthquake key.
        # Any other code in the same selection stays.
        wanted = {str(k).strip().upper() for k in allowed if str(k).strip()}
        allowed_ids: set[int] = set()
        for code in sorted(k for k in wanted if k.startswith(_US_ALL)):
            wanted.discard(code)
            us_keys = set(us_all_keys(list(yelt_keys), code))
            allowed_ids.update(idx for idx, k in enumerate(yelt_keys) if str(k) in us_keys)
        # A firm-region pair (GULF-WS) also means every state key the active region map puts
        # in that region, the same as in a region-peril filter.
        from app.engine.slice_runner import _explicit_filter_keys

        mapped: set[str] = set()
        for code in sorted(wanted):
            found = {str(k).strip().upper() for k in _explicit_filter_keys([code], list(yelt_keys))}
            if found:
                mapped |= found
                wanted.discard(code)
        allowed_ids.update(key_to_id[k] for k in mapped)
        unknown = sorted(k for k in wanted if k not in key_to_id)
        if unknown:
            raise UnknownRegionPerilError(
                f"Unknown region-peril code(s): {', '.join(unknown[:8])}. "
                f"The table has: {', '.join(sorted(key_to_id)[:12])}."
            )
        allowed_ids.update(key_to_id[k] for k in wanted)
        mask = np.isin(ind_yelt.rp_ids, sorted(allowed_ids))

    ind_vals = np.where(mask, ind_yelt.losses, 0.0)
    n_trials = ind_yelt.num_trials
    trig = req.trigger_bn
    exh = req.exhaustion_bn if (req.exhaustion_bn is not None and req.exhaustion_bn > trig) else trig

    # Rows with the same trial, event and day are one occurrence. The trigger sees its total.
    # The same event on another day is another occurrence.
    occ = occurrence_index(ind_yelt.trial_ids, ind_yelt.event_ids, ind_yelt.day_of_year)
    occ_vals = occ.totals(ind_vals)

    if req.trigger_type == IlwTriggerType.BINARY:
        # Per-trial max industry event >= trigger => full limit payout
        max_ev = occ.max_by_trial(ind_vals, n_trials)
        hit = max_ev >= trig
        payout = np.where(hit, req.limit_m, 0.0)
        attach_prob = float(np.mean(hit)) * 100.0
        exhaust_prob = attach_prob
    elif req.trigger_type == IlwTriggerType.PRO_RATA:
        # Each triggering occurrence recovers on its own index total, until the limit is used
        # up. The year pays min(limit, sum of those recoveries), not the largest one.
        span = max(exh - trig, 1e-6)
        recovery = np.clip((occ_vals - trig) / span, 0.0, 1.0) * req.limit_m
        payout = np.minimum(np.bincount(occ.occ_trial, weights=recovery, minlength=n_trials), req.limit_m)
        attach_prob = float(np.mean(payout > 1e-12)) * 100.0
        exhaust_prob = float(np.mean(payout >= req.limit_m - 1e-9)) * 100.0
    elif req.trigger_type == IlwTriggerType.AGGREGATE:
        ann_ind = np.bincount(ind_yelt.trial_ids - 1, weights=ind_vals, minlength=n_trials)
        if exh > trig:
            frac = np.clip((ann_ind - trig) / (exh - trig), 0.0, 1.0)
            payout = frac * req.limit_m
            attach_prob = float(np.mean(ann_ind > trig)) * 100.0
            exhaust_prob = float(np.mean(ann_ind >= exh)) * 100.0
        else:
            hit = ann_ind >= trig
            payout = np.where(hit, req.limit_m, 0.0)
            attach_prob = float(np.mean(hit)) * 100.0
            exhaust_prob = attach_prob
    else:
        # SECOND_EVENT: triggers only if >= 2 occurrences in the same trial reach trigger_bn
        exceed_counts = np.bincount(
            occ.occ_trial,
            weights=(occ_vals >= trig).astype(np.float64),
            minlength=n_trials,
        )
        hit = exceed_counts >= 2.0
        payout = np.where(hit, req.limit_m, 0.0)
        attach_prob = float(np.mean(hit)) * 100.0
        exhaust_prob = attach_prob

    return payout, attach_prob, exhaust_prob


def price_ilw_with_portfolio_hedge(
    *,
    req: IlwPriceRequest,
    ind_yelt: YeltTable,
    portfolio_gross_loss_by_trial: np.ndarray,
    lineage: LineageRegistry,
    portfolio_fx: dict[str, str] | None = None,
) -> IlwPriceResponse:
    """Price an ILW standalone AND quantify exact basis-risk & TVaR hedge impact against a portfolio."""
    t0 = time.perf_counter()
    if int(ind_yelt.num_trials) != len(portfolio_gross_loss_by_trial):
        raise ValueError(
            f"Industry table '{ind_yelt.name or ind_yelt.sim_set_id}' has {int(ind_yelt.num_trials):,} years and "
            f"the book has {len(portfolio_gross_loss_by_trial):,}. The hedge is compared with the book year by year, "
            "so use an industry table with the book's number of years."
        )
    payout, attach_prob, exhaust_prob = evaluate_ilw_trial_payouts(ind_yelt, req)

    el_m = float(np.mean(payout))
    sd_m = float(np.std(payout))
    prem_m = req.limit_m * req.rol
    elr_pct = (el_m / prem_m) * 100.0 if prem_m > 0 else 0.0

    # Portfolio hedge analytics (exact trial-by-trial correlation on shared event catalogue)
    gross_ep = json.loads(rle.ep_stats(np.ascontiguousarray(portfolio_gross_loss_by_trial, dtype=np.float64), [250.0]))
    gross_tvar_250 = float(gross_ep["ep_points"][0]["tvar"])

    if req.direction == ContractDirection.ASSUMED:
        net_vec = portfolio_gross_loss_by_trial + payout
    else:
        # CEDED / EXTERNAL_RETRO hedge reduces portfolio loss
        net_vec = np.maximum(portfolio_gross_loss_by_trial - payout, 0.0)

    net_ep = json.loads(rle.ep_stats(np.ascontiguousarray(net_vec, dtype=np.float64), [250.0]))
    net_tvar_250 = float(net_ep["ep_points"][0]["tvar"])
    tvar_reduction = gross_tvar_250 - net_tvar_250

    if np.std(portfolio_gross_loss_by_trial) > 1e-12 and sd_m > 1e-12:
        corr = float(np.corrcoef(portfolio_gross_loss_by_trial, payout)[0, 1])
    else:
        corr = 0.0

    # Hedge effectiveness: TVaR saved divided by theoretical max saving (ILW limit)
    hedge_eff = (tvar_reduction / req.limit_m) * 100.0 if req.limit_m > 0 else 0.0
    # Basis risk residual: expected shortfall where portfolio > 1-in-100 VaR yet ILW pays < limit
    p99 = float(np.quantile(portfolio_gross_loss_by_trial, 0.99))
    tail_mask = portfolio_gross_loss_by_trial >= p99
    basis_residual = float(np.mean(np.maximum(req.limit_m - payout[tail_mask], 0.0))) if np.any(tail_mask) else 0.0
    cost_per_tvar = (prem_m / tvar_reduction) if tvar_reduction > 1e-6 else None

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    req_hash = canonical_hash(req.model_dump())
    manifest = lineage.record_manifest(
        run_type="ILW_PRICE",
        # `portfolio_fx` says how the book was restated in the ILW's currency for the hedge figures.
        input_hashes={"industry_sim_set": ind_yelt.content_hash, "ilw_spec": req_hash, **(portfolio_fx or {})},
        parameters=req.model_dump(),
        output_payload={"el_m": round(el_m, 4), "tvar_250_reduction_m": round(tvar_reduction, 4)},
        breadcrumb=[
            BreadcrumbStep(
                entity_type="INDUSTRY_SIM_SET",
                entity_id=ind_yelt.sim_set_id,
                label=ind_yelt.name,
                content_hash=ind_yelt.content_hash,
            ),
            BreadcrumbStep(
                entity_type="ILW_STRUCTURE",
                entity_id=f"ilw-{req_hash[:8]}",
                label=req.name,
                content_hash=req_hash,
            ),
        ],
    )

    return IlwPriceResponse(
        name=req.name,
        industry_sim_set_id=ind_yelt.sim_set_id,
        event_catalog_id=ind_yelt.event_catalog_id,
        region_perils=req.region_perils,
        trigger_type=req.trigger_type,
        trigger_bn=req.trigger_bn,
        exhaustion_bn=req.exhaustion_bn,
        limit_m=round(req.limit_m, 4),
        premium_m=round(prem_m, 4),
        rol=round(req.rol, 4),
        direction=req.direction,
        currency=req.currency,
        compute_ms=compute_ms,
        attach_prob_pct=round(attach_prob, 3),
        exhaust_prob_pct=round(exhaust_prob, 3),
        expected_loss_m=round(el_m, 4),
        sd_m=round(sd_m, 4),
        elr_pct=round(elr_pct, 2),
        indemnity_index_correlation=round(corr, 4),
        gross_portfolio_tvar_250_m=round(gross_tvar_250, 4),
        net_portfolio_tvar_250_m=round(net_tvar_250, 4),
        tvar_250_reduction_m=round(tvar_reduction, 4),
        hedge_effectiveness_pct=round(hedge_eff, 2),
        basis_risk_residual_m=round(basis_residual, 4),
        cost_per_dollar_tvar_saved=round(cost_per_tvar, 4) if cost_per_tvar is not None else None,
        manifest=manifest,
    )
