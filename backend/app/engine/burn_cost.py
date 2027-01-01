"""Phase 2b: Hours-Clause Grouping, Historical As-If (1990-2025) & Burning Cost Engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal, Sequence

from pydantic import Field, model_validator

from app.engine.pricing_link import LAYER_NODE_TYPES, pricing_wired_layer_ids
from app.engine.slice_runner import AsIfDeal, evaluate_deterministic_run, programme_own_rp_keys, region_peril_reaches_layer
from app.services.loss_files import load_sim_loss_files
from app.engine.sim_generator import RP_TO_ID
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep, DeterministicLossRow, DeterministicRunRequest, ProgrammeDeal, RunManifest
from app.models.enums import LossSourceType, NodeType, ViewOfRisk
from app.services.lineage import LineageRegistry, canonical_hash


def _pcs_token(row: DeterministicLossRow) -> str:
    return (row.source_ref or "").strip().upper()


def _peril_token(region_peril_key: str) -> str:
    text = (region_peril_key or "").strip().upper()
    if "-" not in text:
        return text
    return text.rsplit("-", 1)[-1]


def _same_hours_occurrence(prev: DeterministicLossRow, row: DeterministicLossRow) -> bool:
    """One catastrophe for the hours clause, including a storm that crosses states.

    A PCS id present on both rows groups only that catastrophe, across states.
    Differing PCS ids stay separate. A PCS id on only one row does not group them.
    With no PCS id, the same peril groups across states.
    """
    pcs_prev = _pcs_token(prev)
    pcs_row = _pcs_token(row)
    if pcs_prev and pcs_row:
        return pcs_prev == pcs_row
    if pcs_prev or pcs_row:
        return False
    peril_prev = _peril_token(prev.region_peril_key)
    peril_row = _peril_token(row.region_peril_key)
    return bool(peril_prev) and peril_prev == peril_row


def _amount_in(row: DeterministicLossRow, currency: str) -> float:
    """A loss row's amount in another row's currency, at the plan rate. Money is never added one-for-one."""
    from app.services.currency import fx_rate, normalise_currency

    if normalise_currency(row.currency) == normalise_currency(currency):
        return row.ground_up_loss
    return row.ground_up_loss * fx_rate(row.currency, currency)


def _to_programme_currency(currency: str | None, programme: ProgrammeDeal) -> float:
    """Plan rate from a history row's currency into the programme's. Blank is the programme's own."""
    from app.services.currency import CURRENCY_NOT_STATED, CurrencyError, fx_rate, normalise_currency

    src = normalise_currency(currency)
    if src in ("", CURRENCY_NOT_STATED, normalise_currency(programme.currency)):
        return 1.0
    try:
        return fx_rate(src, programme.currency)
    except ValueError as exc:
        raise CurrencyError(f"Programme '{programme.programme_name}' ({programme.programme_id}): {exc}") from exc


def group_by_hours_clause(losses: list[DeterministicLossRow], hours_clause: int) -> list[DeterministicLossRow]:
    """Group chronologically close losses of one catastrophe within `hours_clause`."""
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
            if _same_hours_occurrence(prev, row) and (dt - _parse(prev.occurrence_datetime)) <= window:
                grouped[idx] = prev.model_copy(
                    update={
                        "event_name": f"{prev.event_name} + {row.event_name}",
                        "ground_up_loss": round(prev.ground_up_loss + _amount_in(row, prev.currency), 4),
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
    source_ref: str | None = Field(default=None, max_length=120)
    # Currency of the amounts on this row. Blank means the programme's currency.
    currency: str | None = Field(default=None, max_length=8)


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
    end_year: int = Field(default_factory=lambda: date.today().year, ge=1900, le=2100)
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
    source_ref: str | None = None


def canonical_region_peril(region: str, peril: str, known_keys: set[str] | None = None) -> str:
    """Compose a structuring-filter region-peril key. Unknown pairs are rejected.

    `known_keys` are the keys of the programme's own loss table (a state-level upload, say).
    A key is accepted when it is a house key or one of those.
    """
    key = f"{region.strip().upper()}-{peril.strip().upper()}"
    if key in RP_TO_ID:
        return key
    # Match the programme's own keys without regard to case, and return the table's spelling
    # so the key lines up with the loss table and its filters.
    own = {str(k).strip().upper(): str(k).strip() for k in (known_keys or ())}
    if key in own:
        return own[key]
    raise ValueError(
        f"Unknown region/peril '{key}'. Use a region and peril the structuring filter already offers."
    )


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


def resolve_as_if_events(
    events: list[AsIfBurnEventInput],
    programme: ProgrammeDeal | None = None,
) -> list[StoredAsIfEvent]:
    """Validate region/peril codes and resolve PCS ids before the burn runs.

    With `programme`, the keys of that programme's own loss table are accepted on top of the
    house list. They are only looked up when an event uses a key the house list does not have.
    """
    from app.services.industry_pcs import industry_pcs_count

    catalogue_empty = industry_pcs_count() == 0
    resolved: list[StoredAsIfEvent] = []
    own_keys: set[str] | None = None
    for index, ev in enumerate(events):
        if (
            programme is not None
            and own_keys is None
            and f"{ev.region.strip().upper()}-{ev.peril.strip().upper()}" not in RP_TO_ID
        ):
            own_keys = programme_own_rp_keys(programme)
        key = canonical_region_peril(ev.region, ev.peril, own_keys)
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
    no_loss_data: bool = False
    credibility_blended_el_m: float | None = None
    recommended_technical_rol_pct: float | None = None
    recommended_technical_premium_m: float | None = None
    recommended_technical_components: dict[str, float] | None = None
    recommended_technical_assumptions: dict[str, Any] | None = None
    recommended_technical_assumptions_unset: bool = False
    recommended_technical_note: str | None = None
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


def _blank_param(raw: Any) -> bool:
    return raw is None or (isinstance(raw, str) and not raw.strip())


def _kernel_placed_share(raw: Any, *, where: str = "layer") -> float:
    """Share the deterministic kernel applies. A blank share is an error, not 100%."""
    from app.services.layer_terms import placed_share_or_error

    return placed_share_or_error({"placedShare": raw}, where=where)


def _node_limit_100(node: Any) -> float:
    params = node.params or {}
    if node.node_type == NodeType.CASCADING_TOWER:
        total = 0.0
        for sub in params.get("layers") or []:
            if isinstance(sub, dict) and not _blank_param(sub.get("occLimit")):
                total += float(sub["occLimit"])
        return total
    if node.node_type == NodeType.SURPLUS_SHARE:
        lines = 0.0 if _blank_param(params.get("numLines")) else float(params.get("numLines") or 0.0)
        retention = 0.0 if _blank_param(params.get("retentionLine")) else float(params.get("retentionLine") or 0.0)
        return max(0.0, lines * retention)
    for key in ("occLimit", "aggLimit", "limit", "aggCap", "eventCap"):
        if not _blank_param(params.get(key)):
            return float(params[key])
    return 0.0


def _placed_limit_m(programme: ProgrammeDeal, wired: set[str] | None) -> float:
    """Limit on the same placed share the deterministic run cedes.

    A stored placed share, including 1.0, is the cession the rate uses. A blank share is
    an error. A fractional placed share uses that fraction of the 100% limit. Hypotheticals
    store ``ProgrammeDeal.limit`` on the 100% treaty, the same as a real deal.
    """
    chosen = [
        node
        for node in programme.graph.nodes
        if node.node_type in LAYER_NODE_TYPES and (wired is None or node.node_id in wired)
    ]
    if not chosen:
        signed = float(programme.signed_line or 0.0)
        share = signed if signed > 1e-6 else 1.0
        return float(programme.limit or 0.0) * share
    total = 0.0
    for node in chosen:
        params = node.params or {}
        if node.node_type == NodeType.CASCADING_TOWER:
            for sub in params.get("layers") or []:
                if not isinstance(sub, dict):
                    continue
                limit = 0.0 if _blank_param(sub.get("occLimit")) else float(sub.get("occLimit") or 0.0)
                raw_share = sub.get("placedShare") if "placedShare" in sub else None
                total += limit * _kernel_placed_share(raw_share)
            continue
        total += _node_limit_100(node) * _kernel_placed_share(params.get("placedShare"))
    return total


def _priced_statements(programme: ProgrammeDeal, statements: list[Any]) -> list[Any]:
    """Keep layer statements that a Pricing Output on this programme actually prices."""
    wired = pricing_wired_layer_ids(programme.graph, programme.programme_id)
    if wired is None:
        return list(statements)
    return [stmt for stmt in statements if stmt.layer_id in wired]


@dataclass(frozen=True)
class TechnicalLayerBasis:
    """One layer's technical-price basis. The blended expected loss replaces its modelled loss."""

    limit_m: float
    brokerage_pct: float | None
    allocated_capital_m: float = 0.0
    expected_rip_m: float = 0.0
    expected_rip_ratio: float | None = None
    modelled_el_m: float = 0.0


@dataclass(frozen=True)
class RecommendedTechnicalPrice:
    rol_pct: float
    premium_m: float
    components: dict[str, float]
    assumptions: dict[str, Any] | None
    unset: bool
    note: str | None


def technical_basis_from_layers(layers: Sequence[Any], *, hedge: bool) -> list[TechnicalLayerBasis]:
    """Share, limit, and brokerage already used by each layer's technical price.

    A hedge pays no brokerage, matching the technical price. A priced layer uses the
    brokerage that price recorded. Capital and the reinstatement ratio come from that
    same price, so swapping in the blended expected loss is the only change.
    """
    basis: list[TechnicalLayerBasis] = []
    for layer in layers:
        our_limit = getattr(layer, "our_limit", None)
        if our_limit is None or float(our_limit) <= 0:
            continue
        comps = getattr(layer, "technical_components", None)
        comps = comps if isinstance(comps, dict) else {}
        assumptions = getattr(layer, "technical_assumptions", None)
        assumptions = assumptions if isinstance(assumptions, dict) else {}
        if hedge:
            brokerage: float | None = 0.0
        elif assumptions.get("brokeragePct") is not None:
            brokerage = float(assumptions["brokeragePct"])
        else:
            stored = getattr(layer, "brokerage_pct", None)
            brokerage = None if stored is None else float(stored)
        premium = getattr(layer, "technical_price", None)
        less = comps.get("lessExpectedRip")
        if premium is not None and float(premium) > 1e-9 and less is not None:
            ratio: float | None = max(0.0, -float(less) / float(premium))
        else:
            quoted = float(getattr(layer, "our_premium", 0.0) or 0.0)
            rip = float(getattr(layer, "expected_rip", 0.0) or 0.0)
            ratio = (rip / quoted) if quoted > 1e-9 else 0.0
        expected = getattr(layer, "expected_loss", None)
        capital = comps.get("allocatedCapital")
        basis.append(
            TechnicalLayerBasis(
                limit_m=float(our_limit),
                brokerage_pct=brokerage,
                allocated_capital_m=max(0.0, float(capital or 0.0)),
                expected_rip_m=max(0.0, float(getattr(layer, "expected_rip", 0.0) or 0.0)),
                expected_rip_ratio=ratio,
                modelled_el_m=0.0 if expected is None else max(0.0, float(expected)),
            )
        )
    return basis


def recommended_technical_from_blended(
    blended_el_m: float,
    layers: Sequence[TechnicalLayerBasis],
) -> RecommendedTechnicalPrice | None:
    """Price the blended expected loss with the technical-price function.

    Each layer keeps its limit, capital, reinstatement ratio, and brokerage. The blended
    loss is split in proportion to modelled expected loss, or by limit when that total
    is zero. No usable limit leaves the rate unknown rather than zero.
    """
    usable = [layer for layer in layers if layer.limit_m > 1e-12]
    if not usable or blended_el_m != blended_el_m:
        return None
    from app.services.fund_assumptions import price_for_deal

    modelled = sum(max(0.0, layer.modelled_el_m) for layer in usable)
    total_limit = sum(layer.limit_m for layer in usable)
    priced = []
    for layer in usable:
        if modelled > 1e-12:
            share = max(0.0, layer.modelled_el_m) / modelled
        else:
            share = layer.limit_m / total_limit
        priced.append(
            price_for_deal(
                expected_loss_m=max(0.0, blended_el_m) * share,
                allocated_capital_m=max(0.0, layer.allocated_capital_m),
                limit_m=layer.limit_m,
                expected_rip_m=max(0.0, layer.expected_rip_m),
                expected_rip_ratio=layer.expected_rip_ratio,
                quoted_rol_pct=None,
                deal_brokerage=layer.brokerage_pct,
            )
        )
    total_prem = sum(item.technical_premium_m for item in priced)
    keys = ("expectedLoss", "allocatedCapital", "capitalCharge", "lessExpectedRip", "expensesAndMargin")
    components = {
        key: round(sum(float(item.components_m.get(key, 0.0)) for item in priced), 4) for key in keys
    }
    assumptions = None
    first = priced[0].technical_assumptions
    if first is not None:
        assumptions = first.model_dump(by_alias=True)
        brokerages = {
            round(float(item.technical_assumptions.brokerage_pct), 8)
            for item in priced
            if item.technical_assumptions is not None
        }
        if len(brokerages) > 1:
            if total_prem > 1e-12:
                weighted = sum(
                    float(item.technical_assumptions.brokerage_pct) * item.technical_premium_m
                    for item in priced
                    if item.technical_assumptions is not None
                ) / total_prem
            else:
                weighted = sum(
                    float(item.technical_assumptions.brokerage_pct) * layer.limit_m
                    for item, layer in zip(priced, usable, strict=True)
                    if item.technical_assumptions is not None
                ) / total_limit
            assumptions["brokeragePct"] = round(weighted, 6)
            assumptions["brokerageSource"] = "deal"
    unset = any(bool(item.assumptions_unset) for item in priced)
    note = next((item.note for item in priced if item.note), None) if unset else None
    return RecommendedTechnicalPrice(
        rol_pct=(total_prem / total_limit) * 100.0 if total_limit > 0 else 0.0,
        premium_m=total_prem,
        components=components,
        assumptions=assumptions,
        unset=unset,
        note=note,
    )


def evaluate_burning_cost(
    req: BurnCostRequest,
    programme: ProgrammeDeal,
    lineage: LineageRegistry,
    modelled_el_override: float | None = None,
    *,
    resolved_events: list[StoredAsIfEvent] | None = None,
    prior_events: list[StoredAsIfEvent] | None = None,
    technical_layers: Sequence[TechnicalLayerBasis] | None = None,
) -> BurnCostResponse:
    """Run this programme's own events year-by-year through current terms with trend/on-level/LDF.

    Events come from ``events`` / ``resolved_events`` or from ``custom_own_history``.
    When both are omitted, the burn is empty. Pricing formulas are unchanged: the same
    trend multiplier and the same deterministic layer pass produce ceded loss. A
    region/peril filter includes or excludes each event by the structuring-filter key.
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
        resolve_as_if_events(req.events, programme) if req.events is not None else None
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
                "groundUpLoss": (h.override_loss if h.override_loss is not None else h.ground_up_loss)
                * _to_programme_currency(h.currency, programme),
                "ldf": h.ldf,
                "sourceRef": h.source_ref,
            }
            source_events.append(
                _annotate_identity(row, typed_pcs_id=None, industry_loss_m=None, catalogue_empty=catalogue_empty)
            )
    else:
        source_events = []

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

    deal_info = AsIfDeal(programme, sim_files)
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
            deal_info=deal_info,
        )
        trended_gu = sum(r.ground_up_loss for r in grouped)
        priced = _priced_statements(programme, res.layer_statements)
        ceded_by_id: dict[str, float] = {}
        year_ceded = 0.0
        year_rip = 0.0
        for layer in priced:
            year_ceded += layer.total_ceded_loss
            year_rip += layer.total_rip_due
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
                    source_ref=e.get("sourceRef") or None,
                )
            )
        # Ceded is on each priced layer's placedShare. A share of 1.0 is the 100% limit.
        eff_limit_m = _placed_limit_m(programme, pricing_wired_layer_ids(programme.graph, programme.programme_id))
        bc_rate = (year_ceded / eff_limit_m) * 100.0 if eff_limit_m > 0 else 0.0
        yearly_rows.append(
            YearlyBurnRow(
                year=yr,
                events_count=len(grouped),
                raw_ground_up=round(raw_gu, 4),
                trended_ground_up=round(trended_gu, 4),
                ceded_loss=round(year_ceded, 4),
                rip_due=round(year_rip, 4),
                burning_cost_rate_pct=round(bc_rate, 3),
                exposure_factor=round(exp_mult, 4),
            )
        )
        ceded_list.append(year_ceded)

    num_years = max(1, len(yearly_rows))
    avg_burn = sum(ceded_list) / num_years
    ex_largest = (sum(ceded_list) - max(ceded_list)) / max(1, num_years - 1) if num_years > 1 else avg_burn
    eff_limit_all = _placed_limit_m(programme, pricing_wired_layer_ids(programme.graph, programme.programme_id))
    bc_rate_avg = (avg_burn / eff_limit_all) * 100.0 if eff_limit_all > 0 else 0.0

    mod_el = req.modelled_el if req.modelled_el is not None else modelled_el_override
    blended = None
    recommended = None
    if mod_el is not None:
        w = max(0.0, min(1.0, req.credibility_weight_burn))
        blended = w * avg_burn + (1.0 - w) * mod_el
        # Same function as the technical price. The blended expected loss is the only substituted input.
        if technical_layers:
            recommended = recommended_technical_from_blended(blended, technical_layers)

    output_payload: dict[str, Any] = {
        "average_annual_burn_m": round(avg_burn, 4),
        "burning_cost_rate_pct": round(bc_rate_avg, 3),
    }
    if recommended is not None and recommended.assumptions is not None:
        output_payload["recommendedTechnicalAssumptions"] = recommended.assumptions
    manifest = lineage.record_manifest(
        run_type="BURN_COST",
        input_hashes={"graph": programme.graph.content_hash, "params": canonical_hash(req.model_dump())},
        parameters=req.model_dump(),
        output_payload=output_payload,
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
        recommended_technical_rol_pct=round(recommended.rol_pct, 3) if recommended is not None else None,
        recommended_technical_premium_m=round(recommended.premium_m, 4) if recommended is not None else None,
        recommended_technical_components=recommended.components if recommended is not None else None,
        recommended_technical_assumptions=recommended.assumptions if recommended is not None else None,
        recommended_technical_assumptions_unset=bool(recommended.unset) if recommended is not None else False,
        recommended_technical_note=recommended.note if recommended is not None else None,
        yearly_rows=yearly_rows,
        event_rows=event_rows,
        has_prior_year_burn=has_prior,
        manifest=manifest,
    )
