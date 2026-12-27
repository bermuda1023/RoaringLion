"""Persistent SQLAlchemy ORM tables for CMS Contracts, SimSets, and Breadcrumb Lineage."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ContractRecord(Base):
    __tablename__ = "contracts"
    __table_args__ = (
        Index("uq_contracts_programme_id_lower", text("lower(programme_id)"), unique=True),
    )

    programme_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    unique_code_key: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    chain_id: Mapped[str] = mapped_column(String(80), index=True, default="")
    prior_contract_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    cedent_name: Mapped[str] = mapped_column(String(160), index=True)
    programme_name: Mapped[str] = mapped_column(String(200))
    treaty_year: Mapped[int] = mapped_column(Integer, index=True)
    renewal_period: Mapped[str] = mapped_column(String(20), index=True)
    office: Mapped[str] = mapped_column(String(20), index=True)
    underwriter: Mapped[str] = mapped_column(String(100), index=True)
    secondary_underwriter: Mapped[str | None] = mapped_column(String(100), nullable=True)
    broker: Mapped[str] = mapped_column(String(120), index=True)
    fronting_carrier: Mapped[str | None] = mapped_column(String(120), nullable=True)
    collateral_cell: Mapped[str | None] = mapped_column(String(120), nullable=True)

    status: Mapped[str] = mapped_column(String(30), index=True)
    direction: Mapped[str] = mapped_column(String(30), index=True, default="ASSUMED")
    # Long assumed retro. Outwards hedges stay on direction and are not this flag.
    is_inwards_retro: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    # Set only by the startup seeder. An upload clears it. Never inferred from the cedent name.
    seeded_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    # Null follows the default: standard inwards UNL is in in-place UNL retro; inwards retro and ILWs are not.
    retro_eligible: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    structure: Mapped[str] = mapped_column(String(30), default="OCC_XL")
    instrument: Mapped[str] = mapped_column(String(30), default="UNL")
    placement: Mapped[str] = mapped_column(String(30), default="OPEN_MARKET")

    inception_date: Mapped[str | None] = mapped_column(String(30), nullable=True)
    expiry_date: Mapped[str | None] = mapped_column(String(30), nullable=True)
    hours_clause: Mapped[int] = mapped_column(Integer, default=72)

    written_line: Mapped[float] = mapped_column(Float, default=1.0)
    signed_line: Mapped[float] = mapped_column(Float, default=1.0)
    estimated_signed_line: Mapped[float | None] = mapped_column(Float, nullable=True)
    limit: Mapped[float] = mapped_column(Float, default=0.0)
    attachment: Mapped[float] = mapped_column(Float, default=0.0)
    deposit_premium: Mapped[float] = mapped_column(Float, default=0.0)
    rol: Mapped[float] = mapped_column(Float, default=0.0)
    brokerage_pct: Mapped[float] = mapped_column(Float, default=0.10)
    fronting_fee_pct: Mapped[float] = mapped_column(Float, default=0.02)
    collateral_required: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")

    sim_set_id: Mapped[str] = mapped_column(String(80), index=True)
    model_views_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    active_model_view: Mapped[str | None] = mapped_column(String(8), nullable=True)
    portfolio_snapshot_date: Mapped[str | None] = mapped_column(String(30), nullable=True)
    exposure_eclipse_programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    watched_folder: Mapped[str | None] = mapped_column(String(260), nullable=True)

    region_perils_json: Mapped[str] = mapped_column(Text, default="[]")
    perils_json: Mapped[str] = mapped_column(Text, default="[]")
    custom_tags_json: Mapped[str] = mapped_column(Text, default="[]")
    uplift_set_json: Mapped[str] = mapped_column(Text, default="{}")
    graph_json: Mapped[str] = mapped_column(Text, default="{}")
    ilw_spec_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    profile_json: Mapped[str] = mapped_column(Text, default="{}")

    version: Mapped[int] = mapped_column(Integer, default=1)
    content_hash: Mapped[str] = mapped_column(String(32), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class IssuedProgrammeIdRecord(Base):
    """Append-only registry of issued programme IDs and unique codes.

    Rows are never deleted when a programme is retired or deleted so an
    identifier can never be re-issued across pricing, layers, claims,
    dossiers, portfolio rollups, or intake.
    """

    __tablename__ = "issued_programme_ids"

    id_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    id_kind: Mapped[str] = mapped_column(String(30), index=True)  # PROGRAMME_ID | UNIQUE_CODE
    identifier: Mapped[str] = mapped_column(String(100), index=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SimSetRecord(Base):
    __tablename__ = "sim_sets"

    sim_set_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    source_format: Mapped[str] = mapped_column(String(20), default="YELT")
    event_catalog_id: Mapped[str] = mapped_column(String(80), index=True)
    num_trials: Mapped[int] = mapped_column(Integer)
    total_events: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    region_perils_json: Mapped[str] = mapped_column(Text, default="[]")
    loss_files_json: Mapped[str] = mapped_column(Text, default="[]")
    parquet_path: Mapped[str] = mapped_column(String(400))
    content_hash: Mapped[str] = mapped_column(String(32))
    is_industry_catalog: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), index=True)
    # Ordered region-peril keys that parquet rp_id values index. Empty means house REGION_PERILS.
    rp_keys_json: Mapped[str] = mapped_column(Text, default="[]")
    # 100k book view used for portfolio UNL. Empty or equal to sim_set_id when native is already 100k.
    book_sim_set_id: Mapped[str] = mapped_column(String(80), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class EventRateTableRecord(Base):
    __tablename__ = "event_rate_tables"

    catalog_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    vendor: Mapped[str | None] = mapped_column(String(40), nullable=True)
    parquet_path: Mapped[str] = mapped_column(String(400))
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class LineageManifestRecord(Base):
    __tablename__ = "lineage_manifests"
    __table_args__ = (
        Index("ix_lineage_manifests_created_at", "created_at"),
        Index("ix_lineage_manifests_category_created", "category", "created_at"),
        Index("ix_lineage_manifests_programme_created", "programme_id", "created_at"),
        Index("ix_lineage_manifests_layer_id", "layer_id"),
        Index("ix_lineage_manifests_actor_name", "actor_name"),
        Index("ix_lineage_manifests_actor_address", "actor_address"),
        Index("ix_lineage_manifests_run_output", "run_type", "output_hash"),
    )

    manifest_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    run_type: Mapped[str] = mapped_column(String(50), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    actor: Mapped[str] = mapped_column(String(80), default="underwriter")
    engine_version: Mapped[str] = mapped_column(String(40), default="0.1.0-rust")
    input_hashes_json: Mapped[str] = mapped_column(Text, default="{}")
    parameters_json: Mapped[str] = mapped_column(Text, default="{}")
    output_hash: Mapped[str] = mapped_column(String(32))
    breadcrumb_json: Mapped[str] = mapped_column(Text, default="[]")
    # Null on a row written before audit groups existed. Read-time classification uses run_type.
    category: Mapped[str | None] = mapped_column(String(20), nullable=True)
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    layer_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    layers_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # Null on a row written before addresses were stored, and on routine runs.
    actor_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    system_job: Mapped[str | None] = mapped_column(String(80), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class LineageLinkRecord(Base):
    __tablename__ = "lineage_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[str] = mapped_column(String(80), index=True)
    target_id: Mapped[str] = mapped_column(String(80), index=True)
    link_type: Mapped[str] = mapped_column(String(40), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ClaimRecord(Base):
    __tablename__ = "claims"

    claim_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    claim_no: Mapped[str] = mapped_column(String(80), index=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    event_name: Mapped[str] = mapped_column(String(160))
    occurrence_datetime: Mapped[str] = mapped_column(String(40))
    region_peril_key: Mapped[str] = mapped_column(String(40))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    source_document: Mapped[str] = mapped_column(String(260), default="")
    source_page: Mapped[str] = mapped_column(String(80), default="")
    source_snippet: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ClaimVersionRecord(Base):
    __tablename__ = "claim_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_id: Mapped[str] = mapped_column(String(80), index=True)
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30))  # ESTIMATE, CASE_RESERVE, PAID, FINAL
    ground_up_loss: Mapped[float] = mapped_column(Float)
    note: Mapped[str] = mapped_column(Text, default="")
    advised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ContractNoteRecord(Base):
    __tablename__ = "contract_notes"

    note_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    cedent_name: Mapped[str] = mapped_column(String(160), index=True)
    author: Mapped[str] = mapped_column(String(100), default="Lead Underwriter")
    category: Mapped[str] = mapped_column(String(30), default="UNDERWRITING")
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class PortfolioBranchRecord(Base):
    __tablename__ = "portfolio_branches"

    branch_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    parent_portfolio_id: Mapped[str] = mapped_column(String(80), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    overrides_json: Mapped[str] = mapped_column(Text, default="{}")
    content_hash: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class BusinessPlanRecord(Base):
    """Saved forward-looking pro-forma Business Plan (snapshot + renewal roll-forward + market/deal/layer overrides).

    Never mutates live CMS contracts. Evaluated through the Rust kernel and selectable in Compare & Optimizer.
    """

    __tablename__ = "business_plans"

    plan_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(180))
    description: Mapped[str] = mapped_column(Text, default="")
    snapshot_date: Mapped[str] = mapped_column(String(30), index=True)
    target_date: Mapped[str] = mapped_column(String(30), index=True)
    view: Mapped[str] = mapped_column(String(20), default="ADJUSTED")
    baseline_capital_m: Mapped[float] = mapped_column(Float, default=450.0)
    target_capital_m: Mapped[float] = mapped_column(Float, default=450.0)
    spec_json: Mapped[str] = mapped_column(Text, default="{}")
    content_hash: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class FundAssumptionChangeRecord(Base):
    """One saved change to the fund yield and fee assumptions.

    A typed name is optional and unverified. The address is the caller's IP, when the
    server could read one. Older rows have neither an address nor a job name.
    """

    __tablename__ = "fund_assumption_changes"

    change_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    entered_name: Mapped[str] = mapped_column(String(120))
    actor_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    collateral_yield_pct: Mapped[float] = mapped_column(Float, default=0.0)
    management_fee_pct: Mapped[float] = mapped_column(Float, default=0.0)
    performance_fee_pct: Mapped[float] = mapped_column(Float, default=0.0)
    performance_hurdle_pct: Mapped[float] = mapped_column(Float, default=0.0)
    # Null on a change that saved yield and fees only. Technical rates were not part of that save.
    target_return_on_capital: Mapped[float | None] = mapped_column(Float, nullable=True)
    brokerage_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    fronting_and_tax_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    operating_expense_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    margin_pct: Mapped[float | None] = mapped_column(Float, nullable=True)


class OptimizerSavedRunRecord(Base):
    """One solved frontier point kept for later comparison.

    This is not a contract, not a bind, and not a change to a signed line.
    """

    __tablename__ = "optimizer_saved_runs"

    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    objective: Mapped[str] = mapped_column(String(40), index=True)
    horizon: Mapped[str] = mapped_column(String(32), default="")
    client_request_id: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")


class OptimizerPortfolioResultRecord(Base):
    """The portfolio the optimizer Portfolio tab shows for one solved frontier.

    This is a copy of the winning point already computed. It is not a contract,
    not a bind, and not a second copy of the location table.
    """

    __tablename__ = "optimizer_portfolio_results"

    result_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    objective: Mapped[str] = mapped_column(String(40), index=True)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    point_index: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(40), default="")
    expected_profit_m: Mapped[float] = mapped_column(Float, default=0.0)
    tvar_250_m: Mapped[float] = mapped_column(Float, default=0.0)
    mean_roc_pct: Mapped[float] = mapped_column(Float, default=0.0)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")


class BookRetroCurveRecord(Base):
    """Rate-on-line vs loss-on-line chart for one book. Not a contract and not a bind."""

    __tablename__ = "book_retro_curves"

    book_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    curves_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ScenarioRecord(Base):
    __tablename__ = "scenarios"

    scenario_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(180))
    provenance_tag: Mapped[str] = mapped_column(String(40), index=True)  # INVENTED, PERTURBED, REVERSE_STRESS
    source_event_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    losses_json: Mapped[str] = mapped_column(Text, default="[]")
    content_hash: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class SubmissionDraftRecord(Base):
    __tablename__ = "submission_drafts"

    draft_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    door: Mapped[str] = mapped_column(String(20), index=True)  # DROP_IN | EMAIL | FOLDER
    status: Mapped[str] = mapped_column(String(30), index=True, default="PENDING_REVIEW")  # PENDING_REVIEW | CONFIRMED | DISCARDED
    target_programme_id: Mapped[str | None] = mapped_column(String(80), index=True, nullable=True)
    confirmed_programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    source_filename: Mapped[str] = mapped_column(String(260))
    source_file_type: Mapped[str] = mapped_column(String(20))  # YELT | ELT | PDF | EXCEL | TEXT
    source_ref: Mapped[str] = mapped_column(String(300), default="")
    source_hash: Mapped[str] = mapped_column(String(64), default="")
    group_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    group_label: Mapped[str] = mapped_column(String(300), default="")
    match_status: Mapped[str] = mapped_column(String(20), default="")
    match_candidates_json: Mapped[str] = mapped_column(Text, default="[]")
    # Left out of underwriting-note context. Existing databases gain the column on startup.
    ignored_for_notes: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    # Lazy programme file-bucket organization: SUBMISSION | LEGAL_CONTRACT | CORRESPONDENCE | PRICING
    folder_bucket: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    # For LEGAL_CONTRACT files: DRAFT | FOT | FINAL
    contract_stage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # How contract_stage was determined: AI | HEURISTIC | MANUAL
    contract_stage_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Relative path inside programme_files/ (e.g. "2027/Farmers Group - US Wind/Legal Contract/FOT/file.pdf")
    stored_rel_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    sim_set_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    overall_confidence: Mapped[float] = mapped_column(Float, default=0.5)
    extracted_json: Mapped[str] = mapped_column(Text, default="{}")
    graph_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IndustryPcsEventRecord(Base):
    """Industry PCS catalogue. Ships empty; a later download of about two decades of PCS events loads here."""

    __tablename__ = "industry_pcs_events"
    __table_args__ = (Index("ix_industry_pcs_year_name", "year", "name_key"),)

    pcs_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    event_name: Mapped[str] = mapped_column(String(180))
    name_key: Mapped[str] = mapped_column(String(180))
    year: Mapped[int] = mapped_column(Integer)
    region: Mapped[str | None] = mapped_column(String(40), nullable=True)
    peril: Mapped[str | None] = mapped_column(String(8), nullable=True)
    industry_loss_m: Mapped[float | None] = mapped_column(Float, nullable=True)


class AsIfBurnEventRecord(Base):
    """One manually entered as-if burn event for a programme. Prior-year matching reads this table."""

    __tablename__ = "as_if_burn_events"
    __table_args__ = (Index("ix_as_if_burn_programme", "programme_id", "sort_order"),)

    event_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    year: Mapped[int] = mapped_column(Integer)
    event_name: Mapped[str] = mapped_column(String(180))
    occurrence_datetime: Mapped[str] = mapped_column(String(40))
    pcs_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pcs_status: Mapped[str] = mapped_column(String(16))
    region: Mapped[str] = mapped_column(String(40))
    peril: Mapped[str] = mapped_column(String(8))
    region_peril_key: Mapped[str] = mapped_column(String(48))
    industry_loss_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw_ground_up: Mapped[float] = mapped_column(Float)
    ldf: Mapped[float] = mapped_column(Float, default=1.0)


class YearlyExposureFactorRecord(Base):
    """One calendar year of policy count, premium, and TIV for a programme.

    Created by ``Base.metadata.create_all`` on startup, so an existing SQLite file
    gains the table the next time the platform starts. Rows are never invented.
    """

    __tablename__ = "yearly_exposure_factors"
    __table_args__ = (Index("uq_exposure_programme_year", "programme_id", "year", unique=True),)

    factor_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    year: Mapped[int] = mapped_column(Integer)
    policy_count: Mapped[float | None] = mapped_column(Float, nullable=True)
    premium_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    tiv_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    custom_factor: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    source_filename: Mapped[str] = mapped_column(String(300), default="")
    source_document: Mapped[str] = mapped_column(String(260), default="")
    source_page: Mapped[str] = mapped_column(String(80), default="")
    source_snippet: Mapped[str] = mapped_column(Text, default="")


class ExposureTrendSettingRecord(Base):
    """Trend basis and target year for one programme's exposure table."""

    __tablename__ = "exposure_trend_settings"

    programme_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    basis: Mapped[str] = mapped_column(String(20), default="NONE")
    reference_year: Mapped[int | None] = mapped_column(Integer, nullable=True)


class BurnYearWindowRecord(Base):
    """The burn Start Year and End Year a user saved for one programme.

    Created by ``Base.metadata.create_all`` on startup. A missing row means the
    programme has not saved a window yet, so the client keeps the default
    (earliest event year through the current calendar year).
    """

    __tablename__ = "burn_year_windows"

    programme_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    start_year: Mapped[int] = mapped_column(Integer)
    end_year: Mapped[int] = mapped_column(Integer)
    annual_severity_trend: Mapped[float | None] = mapped_column(Float, nullable=True)
    credibility_weight_burn: Mapped[float | None] = mapped_column(Float, nullable=True)


class WatchedIngestionRecord(Base):
    __tablename__ = "watched_ingestions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    door: Mapped[str] = mapped_column(String(20), index=True)  # FOLDER | EMAIL
    programme_id: Mapped[str | None] = mapped_column(String(80), index=True, nullable=True)
    external_key: Mapped[str] = mapped_column(String(400), unique=True, index=True)
    draft_id: Mapped[str] = mapped_column(String(80), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class DeskPreferenceRecord(Base):
    """Server-persisted desk & workbench preferences (replaces browser localStorage/sessionStorage)."""

    __tablename__ = "desk_preferences"

    pref_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class CatModelRunRecord(Base):
    """Persisted Cat Model API job history and programme-to-EDM links."""

    __tablename__ = "cat_model_runs"

    job_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    vendor: Mapped[str] = mapped_column(String(30), index=True)
    model_version: Mapped[str] = mapped_column(String(40), default="v23")
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    edm_database_name: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(30), default="completed")
    mode: Mapped[str] = mapped_column(String(20), default="mock")
    sim_set_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    manifest_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    exposure_eclipse_programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    linked_total_tiv_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)


class ExposureSyncEventRecord(Base):
    """Persisted Exposure Eclipse bound-deal synchronization log."""

    __tablename__ = "exposure_sync_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    exposure_eclipse_programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(30))
    signed_line: Mapped[float] = mapped_column(Float, default=0.0)
    limit_m: Mapped[float] = mapped_column(Float, default=0.0)
    rol: Mapped[float] = mapped_column(Float, default=0.0)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    mode: Mapped[str] = mapped_column(String(30), default="embedded")


class FundInvestorRecord(Base):
    """Persisted Fund Operations investor series & NAV."""

    __tablename__ = "fund_investors"

    series_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    investor_name: Mapped[str] = mapped_column(String(180))
    share_class: Mapped[str] = mapped_column(String(40))
    amf_pct: Mapped[float] = mapped_column(Float, default=0.015)
    perf_fee_pct: Mapped[float] = mapped_column(Float, default=0.15)
    nav_m: Mapped[float] = mapped_column(Float, default=0.0)
    trapped_side_pocket_m: Mapped[float] = mapped_column(Float, default=0.0)
    dealing_date: Mapped[str] = mapped_column(String(30), default="2027-01-01")


class FundEventReserveRecord(Base):
    """Persisted Fund Operations event reserves & trapped collateral."""

    __tablename__ = "fund_event_reserves"

    reserve_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    event_name: Mapped[str] = mapped_column(String(180))
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    case_reserve_m: Mapped[float] = mapped_column(Float, default=0.0)
    ibnr_m: Mapped[float] = mapped_column(Float, default=0.0)
    total_reserve_m: Mapped[float] = mapped_column(Float, default=0.0)
    trapped_collateral_m: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class FundCashEntryRecord(Base):
    """Persisted Fund Operations cash sub-ledger entries."""

    __tablename__ = "fund_cash_entries"

    entry_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    entry_type: Mapped[str] = mapped_column(String(40), index=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    counterparty: Mapped[str] = mapped_column(String(160))
    amount_m: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    due_date: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(30), default="SCHEDULED")


class MarketMarkRecord(Base):
    """Persisted secondary market marks for ILW & Cat Bond instruments."""

    __tablename__ = "market_marks"

    instrument_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(180))
    instrument_type: Mapped[str] = mapped_column(String(30), index=True)
    region_peril: Mapped[str] = mapped_column(String(40))
    indicative_spread_pct: Mapped[float] = mapped_column(Float, default=0.0)
    mark_price: Mapped[float] = mapped_column(Float, default=100.0)
    as_of_date: Mapped[str] = mapped_column(String(30))


class UwMemoRecord(Base):
    """Persisted structured AI + Underwriter memo per programme."""

    __tablename__ = "uw_memos"

    programme_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    sections_json: Mapped[str] = mapped_column(Text, default="{}")
    provider: Mapped[str] = mapped_column(String(40), default="MANUAL")
    sources_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_by: Mapped[str] = mapped_column(String(120), default="Underwriter")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    # Last AI text per topic, plus which topics a person saved by hand.
    note_meta_json: Mapped[str] = mapped_column(Text, default="{}")


class LayerElBlendRecord(Base):
    """Optional per-layer Expected Loss blending weights across Cat Model, Historical Burn, and Fitted Pareto/GPD.

    Defaults to 100% Cat Model (cat_model_weight=1.0, hist_burn_weight=0.0, pareto_weight=0.0).
    """

    __tablename__ = "layer_el_blends"

    id: Mapped[str] = mapped_column(String(180), primary_key=True)  # "{programme_id}::{layer_id}"
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    layer_id: Mapped[str] = mapped_column(String(100), index=True)
    cat_model_weight: Mapped[float] = mapped_column(Float, default=1.0)
    hist_burn_weight: Mapped[float] = mapped_column(Float, default=0.0)
    pareto_weight: Mapped[float] = mapped_column(Float, default=0.0)
    hist_burn_el_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    pareto_el_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    pareto_model: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class LayerPerilElFitRecord(Base):
    """Per-layer, per-peril expected losses and the four experience-mix weights.

    Weights are stored as entered. They are not scaled to 100%.
    """

    __tablename__ = "layer_peril_el_fits"

    id: Mapped[str] = mapped_column(String(220), primary_key=True)  # "{programme_id}::{layer_id}::{peril}"
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    layer_id: Mapped[str] = mapped_column(String(100), index=True)
    peril: Mapped[str] = mapped_column(String(24), index=True)
    unadjusted_el_100_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    cat_model_el_100_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    hist_burn_el_100_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    pareto_el_100_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    pareto_model: Mapped[str | None] = mapped_column(String(40), nullable=True)
    unadjusted_weight: Mapped[float] = mapped_column(Float, default=0.0)
    cat_model_weight: Mapped[float] = mapped_column(Float, default=1.0)
    hist_burn_weight: Mapped[float] = mapped_column(Float, default=0.0)
    pareto_weight: Mapped[float] = mapped_column(Float, default=0.0)
    extra_models_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ExposureDatabaseRecord(Base):
    """Client Exposure Database catalog entry (Moody's RMS EDM or Verisk AIR CEDE / Seed File).

    Stores the internal Portfolios defined within the EDM/CEDE (Portfolio 1, 2, 3, ...) so
    peril-specific cat model runs can target exact portfolio combinations and feed peril-accurate
    exposures to the Exposure Map and repeatably rerun on vendor model updates.
    """

    __tablename__ = "exposure_databases"

    db_name: Mapped[str] = mapped_column(String(160), primary_key=True)
    vendor_format: Mapped[str] = mapped_column(String(32), default="RMS_EDM")  # RMS_EDM | AIR_CEDE
    cedent_name: Mapped[str] = mapped_column(String(200), default="")
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    valuation_date: Mapped[str] = mapped_column(String(32), default="2027-01-01")
    currency: Mapped[str] = mapped_column(String(12), default="USD")
    portfolios_json: Mapped[str] = mapped_column(Text, default="[]")
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ExposureSnapshotRecord(Base):
    """One ingested location snapshot for a client / EDM / portfolio.

    Location rows live in the Parquet file named here. The API process never
    loads that file in full. County and state rollups are stored separately.
    """

    __tablename__ = "exposure_snapshots"
    __table_args__ = (
        Index(
            "uq_exposure_snapshot_prog_client_edm_port",
            "programme_id",
            "client_key",
            "edm_name",
            "portfolio_id",
            unique=True,
        ),
    )

    snapshot_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    client_key: Mapped[str] = mapped_column(String(200), default="", index=True)
    edm_name: Mapped[str] = mapped_column(String(160), index=True)
    portfolio_id: Mapped[str] = mapped_column(String(80), default="")
    portname: Mapped[str] = mapped_column(String(200), default="")
    source_type: Mapped[str] = mapped_column(String(40), default="ert_fast_parquet")
    parquet_path: Mapped[str] = mapped_column(String(500), default="")
    manifest_json: Mapped[str] = mapped_column(Text, default="{}")
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    location_count: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(12), default="USD")
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ExposureGeoRollupRecord(Base):
    """County or state net TIV for one snapshot and peril. Map reads these rows only."""

    __tablename__ = "exposure_geo_rollups"
    __table_args__ = (
        Index("ix_exposure_geo_rollups_prog", "programme_id", "peril", "grain"),
    )

    rollup_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(80), index=True)
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    edm_name: Mapped[str] = mapped_column(String(160), index=True)
    portfolio_id: Mapped[str] = mapped_column(String(80), default="")
    peril: Mapped[str] = mapped_column(String(8), index=True)
    grain: Mapped[str] = mapped_column(String(12), default="county")  # county | state
    geography_id: Mapped[str] = mapped_column(String(40), default="")
    geoid: Mapped[str] = mapped_column(String(16), default="")
    name: Mapped[str] = mapped_column(String(160), default="")
    state: Mapped[str] = mapped_column(String(8), default="")
    tiv_m: Mapped[float] = mapped_column(Float, default=0.0)
    location_count: Mapped[int] = mapped_column(Integer, default=0)
    lat: Mapped[float] = mapped_column(Float, default=0.0)
    lon: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(12), default="USD")
    # County attribute slices aggregated at ingest. The location table is not read for these.
    attribute_slices_json: Mapped[str] = mapped_column(Text, default="[]")


class ExposureLineageRecord(Base):
    """Programme → EDM → Portfolio → Peril → Loss Run / YELT mapping.

    One portfolio may feed several perils (1-to-many). Distinct portfolios may
    each feed one peril YELT (1-to-1). The mapping is explicit; it is not inferred
    from a second recipe model.
    """

    __tablename__ = "exposure_lineage"
    __table_args__ = (
        Index("ix_exposure_lineage_programme", "programme_id", "edm_name", "peril"),
    )

    link_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    edm_name: Mapped[str] = mapped_column(String(160), index=True)
    portfolio_id: Mapped[str] = mapped_column(String(80), default="")
    portname: Mapped[str] = mapped_column(String(200), default="")
    peril: Mapped[str] = mapped_column(String(8), default="")
    yelt_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    loss_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_type: Mapped[str] = mapped_column(String(40), default="ert_fast_parquet")
    snapshot_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ProgrammeModelRecipeRecord(Base):
    """Repeatable Peril x Portfolio cat-modeling recipe & immutable bind-time snapshot per programme.

    Records which EDM/CEDE portfolios (e.g. [1,2,3] -> WS, [4] -> CS, or [1] -> ALL) and exact
    vendor model versions/settings were used, locking an immutable snapshot + breadcrumb hash on Bind.
    """

    __tablename__ = "programme_model_recipes"

    programme_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    recipe_version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="DRAFT")  # DRAFT | LOCKED_AT_BIND
    peril_runs_json: Mapped[str] = mapped_column(Text, default="[]")
    peril_exposure_tiv_json: Mapped[str] = mapped_column(Text, default="{}")
    composite_sim_set_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    manifest_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    bound_snapshot_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class AiNoteDraftRecord(Base):
    """Reviewable Ask Kraken note draft. The body can be edited while it is pending review."""

    __tablename__ = "ai_note_drafts"

    draft_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    prior_programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    section: Mapped[str] = mapped_column(String(40), index=True)
    category: Mapped[str] = mapped_column(String(30))
    scope: Mapped[str] = mapped_column(String(20), default="programme")
    status: Mapped[str] = mapped_column(String(30), index=True)
    body: Mapped[str] = mapped_column(Text, default="")
    sourced_fallback: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    question: Mapped[str] = mapped_column(Text, default="")
    instruction: Mapped[str] = mapped_column(Text, default="")
    headline: Mapped[str] = mapped_column(Text, default="")
    sources_json: Mapped[str] = mapped_column(Text, default="[]")
    comparison_json: Mapped[str] = mapped_column(Text, default="{}")
    provider: Mapped[str] = mapped_column(String(40), default="DATA_SYNTHESIS")
    model: Mapped[str] = mapped_column(String(80), default="")
    trigger: Mapped[str] = mapped_column(String(20))
    idempotency_key: Mapped[str] = mapped_column(String(220), unique=True)
    supersedes_draft_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    accepted_note_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class AiGenerationRecord(Base):
    """Background renewal generation. Not a reviewable draft."""

    __tablename__ = "ai_generations"

    generation_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    prior_programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    section: Mapped[str] = mapped_column(String(40))
    trigger: Mapped[str] = mapped_column(String(20), default="RENEWAL")
    state: Mapped[str] = mapped_column(String(20), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(220), unique=True)
    draft_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

