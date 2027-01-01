"""Phase 1 domain models: CMS contracts, Parquet SimSet/ELT ingestion, ILW pricer, sliced rollup, staleness."""

from __future__ import annotations

from datetime import date, datetime
import re
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_iso_date_str(v: str | None, field_name: str) -> str | None:
    if v is None:
        return None
    s = v.strip()
    if not s:
        return None
    if not _ISO_DATE_RE.match(s):
        raise ValueError(f"{field_name} must be an ISO YYYY-MM-DD date")
    try:
        date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"{field_name} is not a valid calendar date: {s}") from exc
    return s

from .common import CamelModel
from .domain import MAX_BROKERAGE_PCT, GraphSpec, ModelView, RunManifest, SimSetSummary, UpliftSet
from .enums import (
    ContractDirection,
    IlwTriggerType,
    InstrumentType,
    PerilCode,
    PlacementType,
    ProgrammeStatus,
    ModelVendor,
    SimSetFormat,
    StructureType,
    ViewOfRisk,
)


class IlwSpec(CamelModel):
    industry_sim_set_id: str = "ind-synth-cat-v1-100k"
    region_perils: list[str]
    trigger_type: IlwTriggerType = IlwTriggerType.BINARY
    trigger_bn: float
    exhaustion_bn: float | None = None
    limit_m: float
    rol: float
    direction: ContractDirection = ContractDirection.CEDED if hasattr(ContractDirection, "CEDED") else ContractDirection.EXTERNAL_RETRO


class ProgrammeProfile(CamelModel):
    """Institutional underwriting programme metadata (unique code, counterparty, team, RARC, coverage, files)."""

    model_config = ConfigDict(allow_inf_nan=False)

    # Identification & classification
    unique_code: str = ""
    program_code: str = ""
    legal_entity: str = "RoaringLion Re Transformer"
    trading_unit: str = "N.A. Property"
    planning_class: str = "Property CAT"
    new_or_renewal: str = "RENEWAL"  # NEW | RENEWAL
    workflow_stage: str = ""  # SUBMISSION_IN | EXPOSURE_QC | MODELING_SENT | MODELING_BACK | BURN_PARETO_READY | PRICING_COMPLETE | NOTES_DONE | WAITING_FOR_FOT | FOT_RECEIVED | READY_TO_BIND | BOUND_BOOKED
    is_multi_year: bool = False
    written_date: str | None = None
    external_file_path: str | None = None

    # Counterparty, broker & credit
    cedent_group: str = ""
    cedent_country: str = "USA"
    cedent_credit_rating: str = "AM Best A-"
    broker_group: str = ""
    placing_broker: str | None = None
    closing_broker: str | None = None
    broker_contact: str | None = None
    mga_code: str | None = None

    # Underwriting & analytics team
    underwriter_assistant: str | None = None
    pricing_analyst: str | None = None
    claim_handler: str | None = None

    # Line & coverage mechanics
    offered_line: float | None = None
    estimated_signed_pct: float = 1.0
    limit_basis: str = "UNL"  # UNL | INDUSTRY_INDEX | PARAMETRIC
    claim_trigger: str = "LOSSES_OCCURRING"  # LOSSES_OCCURRING | RISK_ATTACHING
    loss_event_type: str = "1ST_LOSS"  # 1ST_LOSS | 2ND_LOSS | AGGREGATE
    reinstatement_basis: str = "PRO_RATA_AMOUNT"  # PRO_RATA_AMOUNT | PRO_RATA_TIME | FREE
    inuring_note: str | None = None

    # RARC (Risk-Adjusted Rate Change) & Prior UY comparison
    economic_inflation_pct: float = 3.0
    social_inflation_pct: float = 0.0
    gearing_effect_pct: float = 0.0
    rarc_exposure_pct: float = 0.0
    rarc_layer_pct: float = 0.0
    rarc_price_pct: float = 0.0
    rarc_total_pct: float = 0.0
    # The deal's rate-change headline. Power curve unless this deal chooses another basis.
    # A renewal starts on the power curve again. Stored RARC above is a separate figure.
    rate_change_basis: str = "power-curve"
    rate_change_custom_pct: float | None = None
    rate_change_note: str = ""
    rate_change_entered_name: str = ""
    # Model basis for YoY Rate Change / Technical LoL ('PRIMARY' = firm primary rollup model, or 'RMS' / 'AIR').
    rate_change_model_vendor: str = "PRIMARY"
    prior_year_limit_m: float | None = None
    prior_year_premium_m: float | None = None
    prior_year_rol_pct: float | None = None
    prior_year_signed_line: float | None = None
    # The contract lines as typed, kept apart from the limit-weighted averages a layer save writes
    # to the contract's written and signed line. Set by the server; a profile edit cannot change them.
    contract_written_line: float | None = None
    contract_signed_line: float | None = None
    # Explicit flag distinguishing an unsigned/TBD open deal (`False`) from an explicit 0% signed line (`True`).
    contract_signed_line_set: bool | None = None


class ContractNoteCreate(CamelModel):
    author: str = "Lead Underwriter"
    category: str = "UNDERWRITING"  # UNDERWRITING | PRICING | BROKER | CLAIMS | MODELING
    body: str


class ContractNoteOut(CamelModel):
    note_id: str
    programme_id: str
    cedent_name: str
    author: str
    category: str
    body: str
    created_at: datetime


class LinkPriorRequest(CamelModel):
    prior_contract_id: str | None = None
    expected_version: int | None = None


class RenewProgrammeRequest(CamelModel):
    treaty_year: int | None = None
    renewal_period: str | None = None
    inception_date: str | None = None
    expiry_date: str | None = None
    limit: float | None = None
    attachment: float | None = None
    rol: float | None = None
    signed_line: float | None = Field(default=None, ge=0, le=1)
    rarc_total_pct: float | None = None

    @field_validator("inception_date")
    @classmethod
    def _v_inception(cls, v: str | None) -> str | None:
        return _validate_iso_date_str(v, "inceptionDate")

    @field_validator("expiry_date")
    @classmethod
    def _v_expiry(cls, v: str | None) -> str | None:
        return _validate_iso_date_str(v, "expiryDate")

    @model_validator(mode="after")
    def _v_date_order(self) -> RenewProgrammeRequest:
        if self.inception_date and self.expiry_date and self.expiry_date < self.inception_date:
            raise ValueError("expiryDate must be on or after inceptionDate")
        return self


class ContractLayer(CamelModel):
    node_id: str
    layer_id: str = ""
    programme_id: str = ""
    layer_code: str = ""
    label: str
    node_type: str
    limit: float | None = None
    attachment: float | None = None
    deposit_premium: float = 0.0
    rol: float | None = None
    reinstatements: float | None = None
    rip_rate: float | None = None
    written_line: float
    estimated_signed_line: float | None = None
    signed_line: float | None = None
    our_limit: float | None = None
    our_premium: float = 0.0
    # The line every figure of this row is at: signed, else estimated, else written.
    our_share: float | None = None
    brokerage_pct: float = 0.10
    our_net_premium: float = 0.0
    rarc_pct: float | None = None
    expected_loss: float | None = None
    expected_rip: float | None = None
    expected_profit: float | None = None
    loss_ratio: float | None = None
    technical_price: float | None = None
    rate_adequacy_pct: float | None = None
    technical_assumptions: dict[str, Any] | None = None
    technical_components: dict[str, float] | None = None
    technical_assumptions_unset: bool = False
    technical_price_note: str | None = None
    margin_pct: float | None = None
    editable: list[str] = []
    name: str = ""
    terms: str | None = None
    auto_label: bool = True
    has_linked_pricing_output: bool = False
    linked_pricing_node_id: str | None = None
    linked_pricing_label: str | None = None
    linked_feeder_node_id: str | None = None
    linked_feeder_label: str | None = None
    status: str = ""
    bind_block_reason: str | None = None
    no_loss_data: bool = False


class ContractLayerUpdate(CamelModel):
    model_config = ConfigDict(allow_inf_nan=False)

    node_id: str
    layer_code: str | None = None
    label: str | None = None
    status: ProgrammeStatus | None = None
    limit: float | None = None
    attachment: float | None = None
    deposit_premium: float | None = None
    reinstatements: float | None = None
    rip_rate: float | None = None
    rol: float | None = None
    written_line: float | None = Field(default=None, ge=0, le=1)
    estimated_signed_line: float | None = Field(default=None, ge=0, le=1)
    signed_line: float | None = Field(default=None, ge=0, le=1)
    brokerage_pct: float | None = None
    rarc_pct: float | None = None


class ContractLayerSpec(CamelModel):
    """A new excess-of-loss or ILW layer on a programme (amounts in $M at 100%, ILW trigger in $B, lines as 0..1)."""

    layer_code: str | None = None
    name: str | None = None
    layer_type: Literal["OCC_XL", "AGG_XL", "ILW_OPTION"] = "OCC_XL"
    limit: float = Field(gt=0, allow_inf_nan=False)
    attachment: float = Field(ge=0, allow_inf_nan=False)
    deposit_premium: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    rol: float | None = Field(default=None, ge=0, le=5, description="Rate on line; sets the premium when given")
    reinstatements: float | None = Field(default=1.0, ge=0)
    rip_rate: float = Field(default=1.0, ge=0, le=5)
    per_event_cap: float | None = Field(default=None, gt=0)
    trigger_type: IlwTriggerType | None = None
    exhaustion: float | None = Field(default=None, gt=0)
    written_line: float | None = Field(default=None, ge=0, le=1)
    estimated_signed_line: float | None = Field(default=None, ge=0, le=1)
    signed_line: float | None = Field(default=None, ge=0, le=1)
    brokerage_pct: float | None = Field(default=None, ge=0, le=MAX_BROKERAGE_PCT, allow_inf_nan=False)
    rarc_pct: float | None = Field(default=None, ge=-100.0, le=500.0, allow_inf_nan=False)


class ContractLayersUpdateRequest(CamelModel):
    layers: list[ContractLayerUpdate]
    expected_version: int | None = None


class BindLayersRequest(CamelModel):
    """Choose which layers to bind.

    When the caller is signed in (SSO or API key) the signed-in identity is recorded and
    ``actor_name`` is ignored. With no sign-in (developer mode) the name is stored as
    entered and unverified.
    """

    layer_ids: list[str] = []
    actor_name: str = ""
    expected_version: int | None = None


class BindLayerPreview(CamelModel):
    node_id: str
    layer_code: str = ""
    label: str = ""
    status: str
    can_bind: bool
    reason: str | None = None
    pricing_node_id: str | None = None
    no_loss_data: bool = False
    no_loss_data_warning: str | None = None


class RenewalChainRow(CamelModel):
    programme_id: str
    unique_code: str
    programme_name: str
    treaty_year: int
    renewal_period: str
    inception_date: str | None = None
    expiry_date: str | None = None
    status: str
    prior_contract_id: str | None = None
    limit: float
    attachment: float
    deposit_premium: float
    rol_pct: float
    signed_line: float
    rarc_total_pct: float | None = None
    yoy_limit_delta_m: float | None = None
    yoy_rol_delta_pts: float | None = None
    yoy_premium_delta_m: float | None = None
    our_limit: float | None = None
    our_premium: float | None = None
    share_basis: str | None = None
    yoy_our_limit_delta_m: float | None = None
    yoy_our_premium_delta_m: float | None = None
    is_current: bool = False


class RelatedProgramme(CamelModel):
    """A programme on the open deal's renewal chain. Not the whole book."""

    programme_id: str
    cedent_name: str
    programme_name: str
    treaty_year: int
    renewal_period: str
    inception_date: str | None = None
    expiry_date: str | None = None
    status: str
    direction: str = "ASSUMED"
    is_hedge: bool = False
    structure: str = "OCC_XL"


class PricingBinding(CamelModel):
    contract_id: str
    layer_id: str = ""
    layer_node_id: str
    programme_id: str


class ContractCreate(CamelModel):
    # NaN and numbers too large for a float are refused in every field, not only the ones with a range.
    model_config = ConfigDict(allow_inf_nan=False)

    programme_id: str | None = None
    chain_id: str = ""
    prior_contract_id: str | None = None
    cedent_name: str
    programme_name: str
    treaty_year: int = 2027
    renewal_period: str = "J27"
    office: str = "BDA"
    underwriter: str = "Lead Underwriter"
    secondary_underwriter: str | None = None
    broker: str = "Direct"
    fronting_carrier: str | None = None
    collateral_cell: str | None = None
    status: ProgrammeStatus = ProgrammeStatus.QUOTED
    direction: ContractDirection = ContractDirection.ASSUMED
    is_hedge: bool | None = None
    is_inwards_retro: bool = False
    # Null stores no override: standard inwards UNL is eligible, inwards retro and ILWs are not.
    retro_eligible: bool | None = None
    structure: StructureType = StructureType.OCC_XL
    instrument: InstrumentType = InstrumentType.UNL
    placement: PlacementType = PlacementType.OPEN_MARKET
    inception_date: str | None = "2027-01-01"
    expiry_date: str | None = "2027-12-31"
    portfolio_snapshot_date: str | None = None
    hours_clause: int = 72
    written_line: float = Field(default=1.0, ge=0, le=1)
    # Rule 1 (`C-05`): None = not signed yet (TBD, falls back to estimated -> written on open deals);
    # explicit 0.0 = 0% signed. Bound deals default to 1.0 when omitted.
    signed_line: float | None = Field(default=None, ge=0, le=1)
    estimated_signed_line: float | None = Field(default=None, ge=0, le=1)
    limit: float = 25.0
    attachment: float = 50.0
    deposit_premium: float = 4.0
    rol: float = 0.16
    # The contract rate: what the user typed for the deal. A layer with no rate of its own uses it.
    # When it is not sent and layers carry rates, it is worked out once from those layers.
    brokerage_pct: float = Field(default=0.10, ge=0, le=MAX_BROKERAGE_PCT, allow_inf_nan=False)
    # The same rate under its explicit name. It wins when both are sent.
    contract_brokerage_pct: float | None = Field(default=None, ge=0, le=MAX_BROKERAGE_PCT, allow_inf_nan=False)
    fronting_fee_pct: float = 0.02
    collateral_required: float = 25.0
    currency: str = "USD"
    sim_set_id: str = ""
    exposure_eclipse_programme_id: str | None = None
    watched_folder: str | None = None
    region_perils: list[str] = ["US-FL-WS"]
    perils: list[PerilCode] = [PerilCode.WS]
    custom_tags: list[str] = []
    uplift_set: UpliftSet | None = None
    graph: GraphSpec | None = None
    ilw_spec: dict[str, Any] | None = None
    profile: ProgrammeProfile | None = None
    layers: list[ContractLayerSpec] = []

    @field_validator("inception_date")
    @classmethod
    def _v_inception(cls, v: str | None) -> str | None:
        return _validate_iso_date_str(v, "inceptionDate")

    @field_validator("expiry_date")
    @classmethod
    def _v_expiry(cls, v: str | None) -> str | None:
        return _validate_iso_date_str(v, "expiryDate")

    @field_validator("currency")
    @classmethod
    def _v_currency(cls, v: str) -> str:
        # A blank or unknown currency is refused when the contract is saved, with a clear
        # message. Otherwise it fails later, in the middle of a calculation or an export.
        from app.services.currency import require_known_currency

        return require_known_currency(v, what="currency")

    @model_validator(mode="after")
    def _v_date_order(self) -> ContractCreate:
        if self.inception_date and self.expiry_date and self.expiry_date < self.inception_date:
            raise ValueError("expiryDate must be on or after inceptionDate")
        return self


class ContractUpdate(CamelModel):
    model_config = ConfigDict(allow_inf_nan=False)

    programme_id: str | None = None
    status: ProgrammeStatus | None = None
    direction: ContractDirection | None = None
    is_hedge: bool | None = None
    is_inwards_retro: bool | None = None
    retro_eligible: bool | None = None
    structure: StructureType | None = None
    instrument: InstrumentType | None = None
    inception_date: str | None = None
    expiry_date: str | None = None
    portfolio_snapshot_date: str | None = None
    sim_set_id: str | None = None
    model_views: list[ModelView] | None = None
    active_model_view: ModelVendor | None = None
    written_line: float | None = Field(default=None, ge=0, le=1)
    signed_line: float | None = Field(default=None, ge=0, le=1)
    estimated_signed_line: float | None = Field(default=None, ge=0, le=1)
    # The line typed for the contract: what a layer with no line of its own uses, and what the
    # layers that still hold it follow. `written_line`
    # and `signed_line` show the average over the layers, so a value sent there is taken, left
    # alone or refused by the same rule as `brokerage_pct`.
    contract_written_line: float | None = Field(default=None, ge=0, le=1)
    contract_signed_line: float | None = Field(default=None, ge=0, le=1)
    deposit_premium: float | None = None
    limit: float | None = None
    attachment: float | None = None
    rol: float | None = None
    # `contract_brokerage_pct` sets the contract rate (the fallback for layers with no rate of
    # their own) and wins when both are sent. `brokerage_pct` is the blended figure on read. On
    # update it is taken as the typed rate only when it cannot be confused with that blend, and
    # is refused otherwise (see `_rate_from_legacy_field` in services/contracts.py).
    brokerage_pct: float | None = Field(default=None, ge=0, le=MAX_BROKERAGE_PCT, allow_inf_nan=False)
    contract_brokerage_pct: float | None = Field(default=None, ge=0, le=MAX_BROKERAGE_PCT, allow_inf_nan=False)
    fronting_fee_pct: float | None = None
    collateral_required: float | None = None
    underwriter: str | None = None
    broker: str | None = None
    renewal_period: str | None = None
    custom_tags: list[str] | None = None
    exposure_eclipse_programme_id: str | None = None
    watched_folder: str | None = None
    prior_contract_id: str | None = None
    chain_id: str | None = None
    workflow_stage: str | None = None
    profile: ProgrammeProfile | None = None
    # The currency cannot be changed on a saved deal. Sending the deal's own currency is fine.
    currency: str | None = None
    expected_version: int | None = None
    # Name typed for the audit event. It is not a field on the deal.
    audit_name: str | None = None

    @field_validator("inception_date")
    @classmethod
    def _v_inception(cls, v: str | None) -> str | None:
        return _validate_iso_date_str(v, "inceptionDate")

    @field_validator("expiry_date")
    @classmethod
    def _v_expiry(cls, v: str | None) -> str | None:
        return _validate_iso_date_str(v, "expiryDate")

    @model_validator(mode="after")
    def _v_date_order(self) -> ContractUpdate:
        if self.inception_date and self.expiry_date and self.expiry_date < self.inception_date:
            raise ValueError("expiryDate must be on or after inceptionDate")
        return self


class ContractFull(CamelModel):
    programme_id: str
    chain_id: str = ""
    prior_contract_id: str | None = None
    cedent_name: str
    programme_name: str
    treaty_year: int
    renewal_period: str
    office: str
    underwriter: str
    secondary_underwriter: str | None = None
    broker: str
    fronting_carrier: str | None = None
    collateral_cell: str | None = None
    status: ProgrammeStatus
    direction: ContractDirection = ContractDirection.ASSUMED
    is_hedge: bool = False
    is_inwards_retro: bool = False
    # Resolved eligibility. Null only on objects that have not been read from a stored programme.
    retro_eligible: bool | None = None
    structure: StructureType = StructureType.OCC_XL
    instrument: InstrumentType = InstrumentType.UNL
    placement: PlacementType = PlacementType.OPEN_MARKET
    inception_date: str | None = None
    expiry_date: str | None = None
    portfolio_snapshot_date: str | None = None
    hours_clause: int = 72
    written_line: float = 1.0
    signed_line: float = 1.0
    estimated_signed_line: float | None = Field(default=None, ge=0, le=1)
    limit: float = 0.0
    attachment: float = 0.0
    deposit_premium: float = 0.0
    rol: float = 0.0
    # Display only: premium-weighted rate over the layers that count in the deal total, worked
    # out when the contract is read. It is never stored and never used as a fallback.
    brokerage_pct: float = 0.10
    # The contract rate as typed. A layer with no rate of its own prices at this rate.
    # None only on objects built by hand without it; then `brokerage_pct` stands in.
    contract_brokerage_pct: float | None = None
    # The contract lines as typed. A layer with no line of its own uses these. `written_line` and
    # `signed_line` are the averages over the layers. None only on objects built by hand.
    contract_written_line: float | None = None
    contract_signed_line: float | None = None
    contract_signed_line_set: bool | None = None
    fronting_fee_pct: float = 0.02
    collateral_required: float = 0.0
    currency: str = "USD"
    sim_set_id: str
    model_views: list[ModelView] = []
    active_model_view: ModelVendor | None = None
    exposure_eclipse_programme_id: str | None = None
    watched_folder: str | None = None
    region_perils: list[str] = []
    perils: list[PerilCode] = []
    custom_tags: list[str] = []

    @field_validator("perils", mode="before")
    @classmethod
    def _normalize_legacy_perils(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        valid = {p.value for p in PerilCode}
        out: list[PerilCode] = []
        seen: set[str] = set()
        for item in value:
            code = item.value if isinstance(item, PerilCode) else str(item or "").strip().upper()
            if code == "CY":
                code = "WT"
            if code in valid and code not in seen:
                seen.add(code)
                out.append(PerilCode(code))
        return out
    uplift_set: UpliftSet
    graph: GraphSpec
    ilw_spec: dict[str, Any] | None = None
    profile: ProgrammeProfile = ProgrammeProfile()
    version: int = 1
    content_hash: str = ""
    updated_at: datetime | None = None


class EltRowInput(CamelModel):
    event_id: int
    annual_rate: float
    mean_loss: float
    sd_indep: float = 0.0
    sd_corr: float = 0.0
    max_loss: float | None = None
    region_peril_key: str = ""
    # A row sent without a day: the upload looks it up in the catalogue's event table, and
    # puts the row on day 240 with a warning when the table has none (`SimSetStore.ingest_elt`).
    day_of_year: int = 240


class EltIngestRequest(CamelModel):
    name: str
    event_catalog_id: str = "SYNTH_CAT_V1"
    num_trials: int = 50_000
    # Currency of the losses. Leave it out when unknown: the table is then recorded as
    # "currency not stated" and is never converted on that guess.
    currency: str | None = None
    seed: int = 42
    is_industry_catalog: bool = False
    # Set when this upload is one vendor file for a single region and peril.
    region: str | None = None
    peril: str | None = None
    vendor: str | None = None
    loss_unit: str | None = None
    rows: list[EltRowInput]


class LossFileRecord(CamelModel):
    """One uploaded ELT/YELT file, scoped to a region and a peril."""

    file_id: str
    sim_set_id: str
    name: str = ""
    region: str
    peril: str
    region_peril: str
    vendor: str | None = None


class SimSetDetail(SimSetSummary):
    source_format: SimSetFormat = SimSetFormat.YELT
    parquet_path: str = ""
    is_industry_catalog: bool = False
    expected_annual_loss: float | None = None
    loss_files: list[LossFileRecord] = []
    warnings: list[str] = []
    manifest: RunManifest | None = None


class IlwPriceRequest(CamelModel):
    name: str = "US FL Wind $50B Binary ILW"
    industry_sim_set_id: str = "ind-synth-cat-v1-100k"
    region_perils: list[str] = ["US-FL-WS"]
    trigger_type: IlwTriggerType = IlwTriggerType.BINARY
    trigger_bn: float = 50.0
    exhaustion_bn: float | None = None
    limit_m: float = 25.0
    rol: float = 0.22
    direction: ContractDirection = ContractDirection.EXTERNAL_RETRO
    currency: str = "USD"
    portfolio_view: ViewOfRisk = ViewOfRisk.ADJUSTED

    @field_validator("currency")
    @classmethod
    def _v_currency(cls, v: str) -> str:
        # The limit and premium are in this currency. An unknown code is refused at the door.
        from app.services.currency import require_known_currency

        return require_known_currency(v, what="currency")


class IlwPriceResponse(CamelModel):
    name: str
    industry_sim_set_id: str
    event_catalog_id: str
    region_perils: list[str]
    trigger_type: IlwTriggerType
    trigger_bn: float
    exhaustion_bn: float | None = None
    limit_m: float
    premium_m: float
    rol: float
    direction: ContractDirection
    currency: str
    compute_ms: float
    # Standalone metrics
    attach_prob_pct: float
    exhaust_prob_pct: float
    expected_loss_m: float
    sd_m: float
    elr_pct: float
    # Live portfolio hedge & basis-risk metrics
    indemnity_index_correlation: float
    gross_portfolio_tvar_250_m: float
    net_portfolio_tvar_250_m: float
    tvar_250_reduction_m: float
    hedge_effectiveness_pct: float
    basis_risk_residual_m: float
    cost_per_dollar_tvar_saved: float | None = None
    manifest: RunManifest


class SliceRollupRequest(CamelModel):
    portfolio_name: str = "Custom CMS Slice Rollup"
    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    total_capital: float = 160.0
    include_hedges: bool = True
    statuses: list[ProgrammeStatus] | None = None
    directions: list[ContractDirection] | None = None
    underwriters: list[str] | None = None
    offices: list[str] | None = None
    treaty_years: list[int] | None = None
    renewal_periods: list[str] | None = None
    inception_from: str | None = None
    inception_to: str | None = None
    region_perils: list[str] | None = None
    programme_ids: list[str] | None = None


class StaleManifestInfo(CamelModel):
    manifest_id: str
    run_type: str
    is_stale: bool
    stale_reasons: list[str] = []


class YeltFromNodeRequest(CamelModel):
    name: str | None = None
    view: ViewOfRisk | None = None
