"""Phase 2b: Hours-Clause Grouping, Historical As-If (1990-2025) & Burning Cost Engine."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal, Sequence

from pydantic import Field, model_validator

from app.engine.slice_runner import evaluate_deterministic_run, region_peril_reaches_layer
from app.services.loss_files import load_sim_loss_files
from app.engine.sim_generator import RP_TO_ID
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep, DeterministicLossRow, DeterministicRunRequest, ProgrammeDeal, RunManifest
from app.models.enums import LossSourceType, ViewOfRisk
from app.services.lineage import LineageRegistry, canonical_hash

# Benchmark Historical Catastrophe Event Catalog (1990-2025, representative cedent ground-up losses in $M)
HISTORICAL_BENCHMARK_EVENTS: list[dict[str, Any]] = [
    {"year": 1992, "eventId": "HIST-1992-ANDREW", "eventName": "Hurricane Andrew (1992)", "date": "1992-08-24T12:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 148.0, "category": "US_HURRICANE"},
    {"year": 1994, "eventId": "HIST-1994-NORTHRIDGE", "eventName": "Northridge Earthquake (1994)", "date": "1994-01-17T12:00:00Z", "regionPerilKey": "US-CA-EQ", "groundUpLoss": 112.0, "category": "INTERNATIONAL_OTHER"},
    {"year": 1995, "eventId": "HIST-1995-KOBE", "eventName": "Kobe Earthquake (1995)", "date": "1995-01-17T06:00:00Z", "regionPerilKey": "JP-KANTO-EQ", "groundUpLoss": 96.0, "category": "INTERNATIONAL_OTHER"},
    {"year": 1999, "eventId": "HIST-1999-LOTHAR", "eventName": "Windstorm Lothar (1999)", "date": "1999-12-26T09:00:00Z", "regionPerilKey": "EU-DE-WS", "groundUpLoss": 68.0, "category": "INTERNATIONAL_OTHER"},
    {"year": 2004, "eventId": "HIST-2004-CHARLEY", "eventName": "Hurricane Charley (2004)", "date": "2004-08-13T18:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 92.0, "category": "US_HURRICANE"},
    {"year": 2004, "eventId": "HIST-2004-FRANCES", "eventName": "Hurricane Frances (2004)", "date": "2004-09-05T06:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 64.0, "category": "US_HURRICANE"},
    {"year": 2005, "eventId": "HIST-2005-KATRINA", "eventName": "Hurricane Katrina (2005)", "date": "2005-08-29T12:00:00Z", "regionPerilKey": "US-SE-WS", "groundUpLoss": 175.0, "category": "US_HURRICANE"},
    {"year": 2005, "eventId": "HIST-2005-WILMA", "eventName": "Hurricane Wilma (2005)", "date": "2005-10-24T12:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 110.0, "category": "US_HURRICANE"},
    {"year": 2007, "eventId": "HIST-2007-KYRILL", "eventName": "Windstorm Kyrill (2007)", "date": "2007-01-18T18:00:00Z", "regionPerilKey": "EU-DE-WS", "groundUpLoss": 74.0, "category": "INTERNATIONAL_OTHER"},
    {"year": 2008, "eventId": "HIST-2008-IKE", "eventName": "Hurricane Ike (2008)", "date": "2008-09-13T08:00:00Z", "regionPerilKey": "US-TX-WS", "groundUpLoss": 122.0, "category": "US_HURRICANE"},
    {"year": 2011, "eventId": "HIST-2011-TOHOKU", "eventName": "Tohoku Earthquake (2011)", "date": "2011-03-11T06:00:00Z", "regionPerilKey": "JP-KANTO-EQ", "groundUpLoss": 135.0, "category": "INTERNATIONAL_OTHER"},
    {"year": 2012, "eventId": "HIST-2012-SANDY", "eventName": "Superstorm Sandy (2012)", "date": "2012-10-29T22:00:00Z", "regionPerilKey": "US-SE-WS", "groundUpLoss": 88.0, "category": "US_HURRICANE"},
    {"year": 2017, "eventId": "HIST-2017-HARVEY", "eventName": "Hurricane Harvey (2017)", "date": "2017-08-26T04:00:00Z", "regionPerilKey": "US-TX-WS", "groundUpLoss": 118.0, "category": "US_HURRICANE"},
    {"year": 2017, "eventId": "HIST-2017-IRMA", "eventName": "Hurricane Irma (2017)", "date": "2017-09-10T14:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 132.0, "category": "US_HURRICANE"},
    {"year": 2018, "eventId": "HIST-2018-MICHAEL", "eventName": "Hurricane Michael (2018)", "date": "2018-10-10T18:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 86.0, "category": "US_HURRICANE"},
    {"year": 2021, "eventId": "HIST-2021-IDA", "eventName": "Hurricane Ida (2021)", "date": "2021-08-29T17:00:00Z", "regionPerilKey": "US-SE-WS", "groundUpLoss": 124.0, "category": "US_HURRICANE"},
    {"year": 2022, "eventId": "HIST-2022-IAN", "eventName": "Hurricane Ian (2022)", "date": "2022-09-28T19:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 156.0, "category": "US_HURRICANE"},
    {"year": 2024, "eventId": "HIST-2024-HELENE", "eventName": "Hurricane Helene (2024)", "date": "2024-09-27T03:00:00Z", "regionPerilKey": "US-SE-WS", "groundUpLoss": 94.0, "category": "US_HURRICANE"},
    {"year": 2024, "eventId": "HIST-2024-MILTON", "eventName": "Hurricane Milton (2024)", "date": "2024-10-10T01:00:00Z", "regionPerilKey": "US-FL-WS", "groundUpLoss": 128.0, "category": "US_HURRICANE"},
]


def group_by_hours_clause(losses: list[DeterministicLossRow], hours_clause: int) -> list[DeterministicLossRow]:
    """Group chronologically close losses of the same region_peril_key within `hours_clause` into single occurrences."""
    if hours_clause <= 0 or len(losses) <= 1:
        return sorted(losses, key=lambda r: r.occurrence_datetime)

    ordered = sorted(losses, key=lambda r: r.occurrence_datetime)
    grouped: list[DeterministicLossRow] = []
    window = timedelta(hours=hours_clause)

    def _parse(dt_str: str) -> datetime:
        return datetime.fromisoformat(dt_str.replace("Z", "+00:00"))

    for row in ordered:
        dt = _parse(row.occurrence_datetime)
        merged = False
        for idx in range(len(grouped) - 1, -1, -1):
            prev = grouped[idx]
            if prev.region_peril_key == row.region_peril_key and (dt - _parse(prev.occurrence_datetime)) <= window:
                grouped[idx] = prev.model_copy(
                    update={
                        "event_name": f"{prev.event_name} + {row.event_name}",
                        "ground_up_loss": round(prev.ground_up_loss + row.ground_up_loss, 4),
                    }
                )
                merged = True
                break
        if not merged:
            grouped.append(row)
    return grouped


class HistoricalLossInput(CamelModel):
    year: int = Field(ge=1900, le=2100)
    event_name: str
    occurrence_datetime: str
    region_peril_key: str
    ground_up_loss: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    override_loss: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    ldf: float = Field(default=1.0, ge=0, le=10, allow_inf_nan=False)  # Loss development factor (IBNR/development)


PcsStatus = Literal["KNOWN", "ESTIMATED", "UNMAPPED"]


class AsIfBurnEventInput(CamelModel):
    """One manually entered as-if event. PCS id and industry loss may be omitted."""

    year: int = Field(ge=1900, le=2100)
    event_name: str = Field(min_length=1, max_length=180)
    region: str = Field(min_length=1, max_length=40)
    peril: str = Field(min_length=1, max_length=8)
    ground_up_loss: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    pcs_id: str | None = Field(default=None, max_length=40)
    industry_loss_m: float | None = Field(default=None, ge=0, le=10_000_000, allow_inf_nan=False)
    occurrence_datetime: str | None = Field(default=None, max_length=40)
    ldf: float = Field(default=1.0, ge=0, le=10, allow_inf_nan=False)


class AsIfBurnEventsResponse(CamelModel):
    programme_id: str
    events: list[StoredAsIfEvent] = Field(default_factory=list)


class StoredAsIfEvent(CamelModel):
    """Resolved as-if event stored on a programme and replayed on the next burn."""

    year: int
    event_name: str
    occurrence_datetime: str
    region: str
    peril: str
    region_peril_key: str
    ground_up_loss: float
    ldf: float = 1.0
    pcs_id: str | None = None
    pcs_status: PcsStatus = "UNMAPPED"
    industry_loss_m: float | None = None


class YearlyExposureFactorInput(CamelModel):
    year: int = Field(ge=1900, le=2100)
    policy_count: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    premium_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tiv_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    custom_factor: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


ExposureTrendBasis = Literal["NONE", "TIV", "PREMIUM", "POLICY_COUNT", "COMBINED", "CUSTOM"]


class BurnCostRequest(CamelModel):
    programme_id: str
    start_year: int = Field(default=1990, ge=1900, le=2100)
    end_year: int = Field(default=2025, ge=1900, le=2100)
    annual_severity_trend: float = Field(default=0.035, ge=-0.5, le=1, allow_inf_nan=False)
    exposure_growth_factor: float = Field(default=1.0, gt=0, le=100, allow_inf_nan=False)
    on_level_factor: float = Field(default=1.0, gt=0, le=100, allow_inf_nan=False)
    hours_clause: int = Field(default=72, ge=0, le=8760)
    credibility_weight_burn: float = Field(default=0.30, ge=0, le=1, allow_inf_nan=False)  # Weight on burn vs modelled EL
    modelled_el: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    custom_own_history: list[HistoricalLossInput] | None = None
    events: list[AsIfBurnEventInput] | None = Field(default=None, max_length=500)
    yearly_exposure_factors: list[YearlyExposureFactorInput] | None = None
    exposure_trend_basis: ExposureTrendBasis = "NONE"
    trend_reference_year: int | None = Field(default=None, ge=1900, le=2100)

    @model_validator(mode="after")
    def _check_years(self):
        if self.end_year < self.start_year:
            raise ValueError("endYear must be >= startYear")
        return self


class YearlyBurnRow(CamelModel):
    year: int
    events_count: int
    raw_ground_up: float
    trended_ground_up: float
    ceded_loss: float
    rip_due: float
    burning_cost_rate_pct: float
    exposure_factor: float = 1.0


class BurnEventRow(CamelModel):
    year: int
    event_name: str
    pcs_id: str | None = None
    pcs_status: PcsStatus = "UNMAPPED"
    region: str
    peril: str
    region_peril_key: str
    industry_loss_m: float | None = None
    exposure_factor: float = 1.0
    raw_ground_up: float
    trended_ground_up: float
    prior_year_raw_ground_up: float | None = None
    structure_included: bool = True
    ceded_loss: float = 0.0


def canonical_region_peril(region: str, peril: str) -> str:
    """Compose a structuring-filter region-peril key. Unknown pairs are rejected."""
    key = f"{region.strip().upper()}-{peril.strip().upper()}"
    if key not in RP_TO_ID:
        raise ValueError(
            f"Unknown region/peril '{key}'. Use a region and peril the structuring filter already offers."
        )
    return key


def _split_region_peril(key: str) -> tuple[str, str]:
    text = (key or "").strip()
    if "-" not in text:
        return text, ""
    region, peril = text.rsplit("-", 1)
    return region, peril


def _default_occurrence(year: int, index: int) -> str:
    """Space default dates by 10 days so distinct events stay outside a 72-hour clause."""
    base = datetime(year, 1, 15) + timedelta(days=index * 10)
    return base.strftime("%Y-%m-%dT12:00:00Z")


def resolve_pcs_fields(
    typed_pcs_id: str | None,
    event_name: str,
    year: int,
    *,
    catalogue_empty: bool,
) -> tuple[str | None, PcsStatus]:
    """A typed PCS id is known. An omitted id is estimated only from one catalogue hit.

    An empty catalogue, or no single deterministic name-and-year hit, stays unmapped.
    This never invents a PCS id.
    """
    typed = (typed_pcs_id or "").strip()
    if typed:
        if len(typed) > 40:
            raise ValueError("PCS id must be 40 characters or fewer")
        return typed, "KNOWN"
    if catalogue_empty:
        return None, "UNMAPPED"
    from app.services.industry_pcs import match_industry_pcs

    hit = match_industry_pcs(event_name, year)
    if hit is None or not hit.pcs_id.strip():
        return None, "UNMAPPED"
    return hit.pcs_id, "ESTIMATED"


def resolve_as_if_events(events: list[AsIfBurnEventInput]) -> list[StoredAsIfEvent]:
    """Validate region/peril codes and resolve PCS ids before the burn runs."""
    from app.services.industry_pcs import industry_pcs_count

    catalogue_empty = industry_pcs_count() == 0
    resolved: list[StoredAsIfEvent] = []
    for index, ev in enumerate(events):
        key = canonical_region_peril(ev.region, ev.peril)
        region, peril = _split_region_peril(key)
        pcs_id, pcs_status = resolve_pcs_fields(
            ev.pcs_id,
            ev.event_name,
            ev.year,
            catalogue_empty=catalogue_empty,
        )
        when = (ev.occurrence_datetime or "").strip() or _default_occurrence(ev.year, index)
        resolved.append(
            StoredAsIfEvent(
                year=ev.year,
                event_name=ev.event_name.strip(),
                occurrence_datetime=when,
                region=region,
                peril=peril,
                region_peril_key=key,
                ground_up_loss=ev.ground_up_loss,
                ldf=ev.ldf,
                pcs_id=pcs_id,
                pcs_status=pcs_status,
                industry_loss_m=ev.industry_loss_m,
            )
        )
    return resolved


def align_prior_year_raw(
    current: Sequence[dict[str, Any]],
    prior: Sequence[StoredAsIfEvent],
) -> list[float | None]:
    """Match last year's event to this year's.

    When both sides have a PCS id, match on that id only. Otherwise match on
    normalized event name and event year. Each prior event is used at most once.
    An ambiguous match stays blank rather than guessing.
    """
    from app.services.industry_pcs import normalize_event_name, normalize_pcs_id

    used: set[int] = set()
    aligned: list[float | None] = [None] * len(current)

    def _pcs(raw: str | None) -> str:
        return normalize_pcs_id(raw)

    def _name(raw: str) -> str:
        return normalize_event_name(raw)

    for index, ev in enumerate(current):
        current_pcs = _pcs(ev.get("pcsId"))
        if not current_pcs:
            continue
        hits = [j for j, prev in enumerate(prior) if j not in used and _pcs(prev.pcs_id) == current_pcs]
        if len(hits) != 1:
            continue
        aligned[index] = prior[hits[0]].ground_up_loss
        used.add(hits[0])

    for index, ev in enumerate(current):
        if aligned[index] is not None:
            continue
        current_pcs = _pcs(ev.get("pcsId"))
        name = _name(str(ev.get("eventName") or ""))
        if not name:
            continue
        hits: list[int] = []
        for j, prev in enumerate(prior):
            if j in used or prev.year != ev.get("year") or _name(prev.event_name) != name:
                continue
            prior_pcs = _pcs(prev.pcs_id)
            if current_pcs and prior_pcs:
                continue
            hits.append(j)
        if len(hits) != 1:
            continue
        aligned[index] = prior[hits[0]].ground_up_loss
        used.add(hits[0])
    return aligned


def compute_yearly_exposure_multipliers(
    factors: list[YearlyExposureFactorInput] | None,
    basis: ExposureTrendBasis,
    reference_year: int | None = None,
) -> dict[int, float]:
    """Compute per-year exposure/on-level multipliers relative to the target/reference year."""
    if not factors or basis == "NONE":
        return {}

    by_year: dict[int, YearlyExposureFactorInput] = {f.year: f for f in factors}
    sorted_years = sorted(by_year.keys())

    if basis == "CUSTOM":
        return {
            yr: round(by_year[yr].custom_factor, 6)
            for yr in sorted_years
            if by_year[yr].custom_factor is not None and by_year[yr].custom_factor > 0
        }

    def _metric_val(row: YearlyExposureFactorInput, metric: str) -> float | None:
        v = getattr(row, metric, None)
        return float(v) if (v is not None and v > 0) else None

    def _ref_for_metric(metric: str) -> float | None:
        if reference_year is not None and reference_year in by_year:
            rv = _metric_val(by_year[reference_year], metric)
            if rv is not None:
                return rv
        for yr in reversed(sorted_years):
            rv = _metric_val(by_year[yr], metric)
            if rv is not None:
                return rv
        return None

    metric_map = {
        "TIV": "tiv_m",
        "PREMIUM": "premium_m",
        "POLICY_COUNT": "policy_count",
    }

    if basis in metric_map:
        attr = metric_map[basis]
        ref_v = _ref_for_metric(attr)
        if ref_v is None:
            return {}
        out: dict[int, float] = {}
        for yr in sorted_years:
            v = _metric_val(by_year[yr], attr)
            if v is not None:
                out[yr] = round(ref_v / v, 6)
        return out

    # COMBINED: custom_factor if provided for the year, else geometric mean of available metric ratios
    refs = {m: _ref_for_metric(m) for m in ("tiv_m", "premium_m", "policy_count")}
    out = {}
    for yr in sorted_years:
        row = by_year[yr]
        if row.custom_factor is not None and row.custom_factor > 0:
            out[yr] = round(row.custom_factor, 6)
            continue
        ratios: list[float] = []
        for m, ref_v in refs.items():
            if ref_v is None:
                continue
            v = _metric_val(row, m)
            if v is not None:
                ratios.append(ref_v / v)
        if ratios:
            prod = 1.0
            for r in ratios:
                prod *= r
            out[yr] = round(prod ** (1.0 / len(ratios)), 6)
    return out


class BurnCostResponse(CamelModel):
    programme_id: str
    programme_name: str
    currency: str
    start_year: int
    end_year: int
    num_years: int
    average_annual_burn_m: float
    ex_largest_burn_m: float
    burning_cost_rate_pct: float
    modelled_el_m: float | None = None
    credibility_blended_el_m: float | None = None
    recommended_technical_rol_pct: float | None = None
    yearly_rows: list[YearlyBurnRow]
    event_rows: list[BurnEventRow] = Field(default_factory=list)
    has_prior_year_burn: bool = False
    manifest: RunManifest


def _annotate_identity(
    event: dict[str, Any],
    *,
    typed_pcs_id: str | None,
    industry_loss_m: float | None,
    catalogue_empty: bool,
) -> dict[str, Any]:
    region, peril = _split_region_peril(str(event.get("regionPerilKey") or ""))
    pcs_id, pcs_status = resolve_pcs_fields(
        typed_pcs_id,
        str(event.get("eventName") or ""),
        int(event["year"]),
        catalogue_empty=catalogue_empty,
    )
    event["region"] = region
    event["peril"] = peril
    event["pcsId"] = pcs_id
    event["pcsStatus"] = pcs_status
    event["industryLossM"] = industry_loss_m
    return event


def evaluate_burning_cost(
    req: BurnCostRequest,
    programme: ProgrammeDeal,
    lineage: LineageRegistry,
    modelled_el_override: float | None = None,
    *,
    resolved_events: list[StoredAsIfEvent] | None = None,
    prior_events: list[StoredAsIfEvent] | None = None,
) -> BurnCostResponse:
    """Run historical events (or programme's own history) year-by-year through current terms with trend/on-level/LDF.

    ``events`` on the request, or ``resolved_events``, replace the benchmark catalogue
    for this run. Pricing formulas are unchanged: the same trend multiplier and the
    same deterministic layer pass produce ceded loss. A region/peril filter includes
    or excludes each event by the structuring-filter key.
    """
    target_year = programme.treaty_year
    exposure_multipliers = compute_yearly_exposure_multipliers(
        req.yearly_exposure_factors,
        req.exposure_trend_basis,
        reference_year=req.trend_reference_year,
    )
    from app.services.industry_pcs import industry_pcs_count

    catalogue_empty = industry_pcs_count() == 0
    manual = resolved_events if resolved_events is not None else (
        resolve_as_if_events(req.events) if req.events is not None else None
    )
    if manual is not None:
        source_events = [
            {
                "year": h.year,
                "eventId": f"ASIF-{i}",
                "eventName": h.event_name,
                "date": h.occurrence_datetime,
                "regionPerilKey": h.region_peril_key,
                "region": h.region,
                "peril": h.peril,
                "groundUpLoss": h.ground_up_loss,
                "ldf": h.ldf,
                "pcsId": h.pcs_id,
                "pcsStatus": h.pcs_status,
                "industryLossM": h.industry_loss_m,
            }
            for i, h in enumerate(manual)
        ]
    elif req.custom_own_history is not None:
        source_events = []
        for i, h in enumerate(req.custom_own_history):
            row = {
                "year": h.year,
                "eventId": f"OWN-{h.year}-{i}",
                "eventName": h.event_name,
                "date": h.occurrence_datetime,
                "regionPerilKey": h.region_peril_key,
                "groundUpLoss": h.override_loss if h.override_loss is not None else h.ground_up_loss,
                "ldf": h.ldf,
            }
            source_events.append(
                _annotate_identity(row, typed_pcs_id=None, industry_loss_m=None, catalogue_empty=catalogue_empty)
            )
    else:
        source_events = []
        for ev in HISTORICAL_BENCHMARK_EVENTS:
            if req.start_year <= ev["year"] <= req.end_year:
                row = {**ev, "ldf": 1.0}
                source_events.append(
                    _annotate_identity(row, typed_pcs_id=None, industry_loss_m=None, catalogue_empty=catalogue_empty)
                )

    has_prior = bool(prior_events)
    if has_prior and prior_events is not None:
        # Match only events inside the burn window. A row outside the window is
        # not shown and must not consume the one prior event a visible row needs.
        in_window = [ev for ev in source_events if req.start_year <= ev["year"] <= req.end_year]
        for ev, prior_raw in zip(in_window, align_prior_year_raw(in_window, prior_events), strict=True):
            ev["priorRaw"] = prior_raw

    by_year: dict[int, list[dict[str, Any]]] = {y: [] for y in range(req.start_year, req.end_year + 1)}
    for ev in source_events:
        if req.start_year <= ev["year"] <= req.end_year:
            by_year[ev["year"]].append(ev)

    yearly_rows: list[YearlyBurnRow] = []
    event_rows: list[BurnEventRow] = []
    ceded_list: list[float] = []
    sim_files = load_sim_loss_files()

    for yr in range(req.start_year, req.end_year + 1):
        evs = by_year[yr]
        exp_mult = exposure_multipliers.get(yr, 1.0)
        if not evs:
            yearly_rows.append(
                YearlyBurnRow(
                    year=yr,
                    events_count=0,
                    raw_ground_up=0.0,
                    trended_ground_up=0.0,
                    ceded_loss=0.0,
                    rip_due=0.0,
                    burning_cost_rate_pct=0.0,
                    exposure_factor=round(exp_mult, 4),
                )
            )
            ceded_list.append(0.0)
            continue

        trend_mult = (
            ((1.0 + req.annual_severity_trend) ** max(0, target_year - yr))
            * exp_mult
            * req.exposure_growth_factor
            * req.on_level_factor
        )
        raw_gu = sum(e["groundUpLoss"] for e in evs)
        det_rows = [
            DeterministicLossRow(
                loss_id=e["eventId"],
                event_name=e["eventName"],
                occurrence_datetime=e["date"],
                region_peril_key=e["regionPerilKey"],
                ground_up_loss=round(e["groundUpLoss"] * trend_mult * e["ldf"], 4),
                currency=programme.currency,
                source_type=LossSourceType.HISTORICAL_EVENT,
            )
            for e in evs
        ]
        grouped = group_by_hours_clause(det_rows, req.hours_clause)
        res = evaluate_deterministic_run(
            DeterministicRunRequest(
                programme_id=programme.programme_id,
                view=ViewOfRisk.UNADJUSTED,
                hours_clause=req.hours_clause,
                losses=grouped,
            ),
            programme,
            LineageRegistry(persist=False),
            sim_files,
        )
        trended_gu = sum(r.ground_up_loss for r in grouped)
        ceded_by_id: dict[str, float] = {}
        for layer in res.layer_statements:
            for step in layer.steps:
                ceded_by_id[step.loss_id] = ceded_by_id.get(step.loss_id, 0.0) + step.ceded_loss
        for e in evs:
            trended_one = round(e["groundUpLoss"] * trend_mult * e["ldf"], 4)
            event_rows.append(
                BurnEventRow(
                    year=yr,
                    event_name=e["eventName"],
                    pcs_id=e.get("pcsId"),
                    pcs_status=e.get("pcsStatus") or "UNMAPPED",
                    region=e.get("region") or "",
                    peril=e.get("peril") or "",
                    region_peril_key=e["regionPerilKey"],
                    industry_loss_m=e.get("industryLossM"),
                    exposure_factor=round(exp_mult, 4),
                    raw_ground_up=round(e["groundUpLoss"], 4),
                    trended_ground_up=trended_one,
                    prior_year_raw_ground_up=e.get("priorRaw") if has_prior else None,
                    structure_included=region_peril_reaches_layer(programme, e["regionPerilKey"], sim_files),
                    ceded_loss=round(ceded_by_id.get(e["eventId"], 0.0), 4),
                )
            )
        # evaluate_deterministic_run outputs ceded losses on our placed/signed share; match limit basis
        eff_share = float(programme.signed_line) if (programme.signed_line and programme.signed_line > 1e-6) else 1.0
        eff_limit_m = programme.limit * eff_share
        bc_rate = (res.total_ceded / eff_limit_m) * 100.0 if eff_limit_m > 0 else 0.0
        yearly_rows.append(
            YearlyBurnRow(
                year=yr,
                events_count=len(grouped),
                raw_ground_up=round(raw_gu, 4),
                trended_ground_up=round(trended_gu, 4),
                ceded_loss=round(res.total_ceded, 4),
                rip_due=round(res.total_rip_due, 4),
                burning_cost_rate_pct=round(bc_rate, 3),
                exposure_factor=round(exp_mult, 4),
            )
        )
        ceded_list.append(res.total_ceded)

    num_years = max(1, len(yearly_rows))
    avg_burn = sum(ceded_list) / num_years
    ex_largest = (sum(ceded_list) - max(ceded_list)) / max(1, num_years - 1) if num_years > 1 else avg_burn
    eff_share_all = float(programme.signed_line) if (programme.signed_line and programme.signed_line > 1e-6) else 1.0
    eff_limit_all = programme.limit * eff_share_all
    bc_rate_avg = (avg_burn / eff_limit_all) * 100.0 if eff_limit_all > 0 else 0.0

    mod_el = req.modelled_el if req.modelled_el is not None else modelled_el_override
    blended = None
    rec_rol = None
    if mod_el is not None:
        w = max(0.0, min(1.0, req.credibility_weight_burn))
        blended = w * avg_burn + (1.0 - w) * mod_el
        # Indicative technical ROL = blended EL * 1.45 risk/expense load / signed limit
        rec_rol = ((blended * 1.45) / eff_limit_all) * 100.0 if eff_limit_all > 0 else None

    manifest = lineage.record_manifest(
        run_type="BURN_COST",
        input_hashes={"graph": programme.graph.content_hash, "params": canonical_hash(req.model_dump())},
        parameters=req.model_dump(),
        output_payload={"average_annual_burn_m": round(avg_burn, 4), "burning_cost_rate_pct": round(bc_rate_avg, 3)},
        breadcrumb=[
            BreadcrumbStep(entity_type="PROGRAMME", entity_id=programme.programme_id, label=f"{programme.cedent_name} — {programme.programme_name}"),
            BreadcrumbStep(entity_type="DAG_GRAPH", entity_id=programme.graph.graph_id, label=programme.graph.name, version=f"v{programme.graph.version}", content_hash=programme.graph.content_hash),
        ],
    )

    return BurnCostResponse(
        programme_id=programme.programme_id,
        programme_name=programme.programme_name,
        currency=programme.currency,
        start_year=req.start_year,
        end_year=req.end_year,
        num_years=num_years,
        average_annual_burn_m=round(avg_burn, 4),
        ex_largest_burn_m=round(ex_largest, 4),
        burning_cost_rate_pct=round(bc_rate_avg, 3),
        modelled_el_m=round(mod_el, 4) if mod_el is not None else None,
        credibility_blended_el_m=round(blended, 4) if blended is not None else None,
        recommended_technical_rol_pct=round(rec_rol, 3) if rec_rol is not None else None,
        yearly_rows=yearly_rows,
        event_rows=event_rows,
        has_prior_year_burn=has_prior,
        manifest=manifest,
    )
