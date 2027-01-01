"""Pydantic models for the unified Submission Intake Pipeline (Drop-in, Email, Folder doors)."""

from __future__ import annotations

import os
from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import Field

from .common import CamelModel
from .domain import GraphSpec, RunManifest
from .phase1 import ContractFull, LossFileRecord
from app.services.pcs_catalog import PcsEventMatch

_SCHEMA_MAX_ATTACHMENTS = int(os.getenv("ROARING_LION_INTAKE_MAX_ATTACHMENTS", "10"))


class IntakeDoor(str, Enum):
    DROP_IN = "DROP_IN"
    EMAIL = "EMAIL"
    FOLDER = "FOLDER"


class IntakeDraftStatus(str, Enum):
    PENDING_REVIEW = "PENDING_REVIEW"
    CONFIRMED = "CONFIRMED"
    DISCARDED = "DISCARDED"


class IntakeMatchStatus(str, Enum):
    EXPLICIT = "EXPLICIT"
    MATCHED = "MATCHED"
    AMBIGUOUS = "AMBIGUOUS"
    UNMATCHED = "UNMATCHED"


class IntakeFileKind(str, Enum):
    YELT = "YELT"
    ELT = "ELT"
    PDF = "PDF"
    EXCEL = "EXCEL"
    TEXT = "TEXT"
    IMAGE = "IMAGE"


class IntakeLayerDraft(CamelModel):
    layer_code: str = "L1"
    name: str = ""
    layer_type: Literal["OCC_XL", "AGG_XL", "ILW_OPTION"] = "OCC_XL"
    limit: float = Field(gt=0, allow_inf_nan=False)
    attachment: float = Field(ge=0, allow_inf_nan=False)
    deposit_premium: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    rol: float | None = Field(default=None, ge=0, le=5)
    written_line: float = Field(default=1.0, ge=0, le=1)
    # 0 = not signed yet: a file that states no line did not say "signed 100%".
    signed_line: float = Field(default=0.0, ge=0, le=1)
    estimated_signed_line: float | None = Field(default=None, ge=0, le=1)
    reinstatements: float = Field(default=1.0, ge=0)
    confidence: float = Field(default=0.7, ge=0, le=1)


class IntakeLossHistoryRow(CamelModel):
    year: int | None = None
    occurrence_date: str | None = None
    event_name: str
    ground_up_loss_m: float = Field(ge=0, allow_inf_nan=False)
    currency: str = "USD"
    region_peril_key: str | None = None
    note: str = ""


class YearlyExposureFactor(CamelModel):
    year: int = Field(ge=1900, le=2100)
    policy_count: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    premium_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tiv_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    custom_factor: float | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    currency: str = "USD"
    source_filename: str = ""
    source_document: str = ""
    source_page: str = ""
    source_snippet: str = ""
    confidence: float = Field(default=0.80, ge=0, le=1)


FileFolderBucket = Literal["SUBMISSION", "LEGAL_CONTRACT", "CORRESPONDENCE", "PRICING"]
ContractDocumentStage = Literal["DRAFT", "FOT", "FINAL"]
ContractStageSource = Literal["AI", "HEURISTIC", "MANUAL"]


class IntakeExtractedData(CamelModel):
    cedent_name: str = ""
    programme_name: str = ""
    broker: str = "Direct"
    inception_date: str | None = None
    expiry_date: str | None = None
    treaty_year: int = 2027
    renewal_period: str = "J27"
    currency: str = "USD"
    region_perils: list[str] = []
    perils: list[str] = []
    layers: list[IntakeLayerDraft] = []
    loss_history: list[IntakeLossHistoryRow] = []
    exposure_history: list[YearlyExposureFactor] = []
    field_confidence: dict[str, float] = {}
    warnings: list[str] = []
    raw_excerpt: str = ""
    # Field names the reviewer saved. A later read must not overwrite them.
    edited_fields: list[str] = []
    folder_bucket: FileFolderBucket | None = None
    contract_stage: ContractDocumentStage | None = None
    contract_stage_source: ContractStageSource | None = None
    stored_rel_path: str | None = None


class ProgrammeMatchCandidate(CamelModel):
    programme_id: str
    label: str
    score: float = 0.0
    reason: str = ""


class SubmissionDraftOut(CamelModel):
    draft_id: str
    door: IntakeDoor
    status: IntakeDraftStatus
    target_programme_id: str | None = None
    target_programme_label: str | None = None
    confirmed_programme_id: str | None = None
    source_filename: str
    source_file_type: IntakeFileKind
    source_ref: str = ""
    source_hash: str = ""
    sim_set_id: str | None = None
    sim_set_name: str | None = None
    loss_files: list[LossFileRecord] = []
    overall_confidence: float = Field(ge=0, le=1)
    extracted: IntakeExtractedData
    graph: GraphSpec
    created_at: datetime
    updated_at: datetime
    decided_at: datetime | None = None
    group_id: str | None = None
    group_label: str = ""
    group_size: int = 1
    match_status: IntakeMatchStatus | None = None
    match_candidates: list[ProgrammeMatchCandidate] = []
    reused_existing: bool = False
    ignored_for_notes: bool = False
    folder_bucket: FileFolderBucket | None = None
    contract_stage: ContractDocumentStage | None = None
    contract_stage_source: ContractStageSource | None = None
    stored_rel_path: str | None = None


class FileNotesIgnoreRequest(CamelModel):
    ignored: bool


class FileBucketUpdateRequest(CamelModel):
    folder_bucket: FileFolderBucket | None = None
    contract_stage: ContractDocumentStage | None = None


class SubmissionDraftUpdate(CamelModel):
    target_programme_id: str | None = None
    sim_set_id: str | None = None
    extracted: IntakeExtractedData | None = None
    graph: GraphSpec | None = None


class SubmissionConfirmRequest(CamelModel):
    mode: Literal["CREATE_NEW", "ATTACH_EXISTING"] | None = None
    target_programme_id: str | None = None
    extracted: IntakeExtractedData | None = None
    graph: GraphSpec | None = None
    reviewed_match: bool = False


class SubmissionConfirmResponse(CamelModel):
    draft: SubmissionDraftOut
    contract: ContractFull
    action: Literal["CREATED_DRAFT_PROGRAMME", "UPDATED_PROGRAMME"]
    manifest: RunManifest


class EmailAttachmentInput(CamelModel):
    filename: str = Field(max_length=260)
    content_base64: str
    content_type: str | None = Field(default=None, max_length=120)


class EmailMessageInput(CamelModel):
    message_id: str | None = Field(default=None, max_length=256)
    sender: str = Field(max_length=256)
    subject: str = Field(max_length=512)
    body_text: str = Field(default="", max_length=250_000)
    attachments: list[EmailAttachmentInput] = Field(default_factory=list, max_length=_SCHEMA_MAX_ATTACHMENTS)


class EmailDoorStatus(CamelModel):
    connected: bool
    inbox_address: str | None = None
    provider: str = "NONE"
    message: str


class EmailPollResult(CamelModel):
    connected: bool
    inbox_address: str | None = None
    processed_count: int = 0
    skipped_count: int = 0
    drafts: list[SubmissionDraftOut] = []


class WatchedProgrammeFolder(CamelModel):
    programme_id: str
    cedent_name: str
    programme_name: str
    watched_folder: str
    resolved_exists: bool
    pending_files: int = 0


class FolderDoorStatus(CamelModel):
    root_dir: str
    exists: bool
    watched_programmes: list[WatchedProgrammeFolder] = []


class FolderScanResult(CamelModel):
    root_dir: str
    scanned_programmes: int = 0
    picked_up_count: int = 0
    skipped_count: int = 0
    drafts: list[SubmissionDraftOut] = []


class ProgrammeWatchedFolderUpdate(CamelModel):
    watched_folder: str | None = None


class IntakeStatusResponse(CamelModel):
    email: EmailDoorStatus
    folder: FolderDoorStatus
    pending_count: int = 0
    # 0: the application does not reject a submission file for size.
    max_upload_mb: int = 0


class ExtractedClaimRow(CamelModel):
    occurrence_date: str | None = None
    year: int | None = None
    amount_m: float = Field(ge=0, allow_inf_nan=False)
    currency: str = "USD"
    peril_cause: str | None = None
    region_peril_key: str | None = None
    description: str
    claim_no: str | None = None
    status: str | None = None
    source_draft_id: str | None = None
    source_filename: str = ""
    source_document: str = ""
    source_page: str = ""
    source_snippet: str = ""
    confidence: float = Field(default=0.75, ge=0, le=1)
    pcs_match: PcsEventMatch | None = None


class DocumentClaimExtractStatus(CamelModel):
    draft_id: str | None = None
    filename: str
    file_type: str
    status: Literal["EXTRACTED", "NO_CLAIMS_FOUND", "FAILED", "IGNORED", "SCANNING"]
    claims_count: int = 0
    exposure_rows_count: int = 0
    error: str | None = None
    warnings: list[str] = []
    pages_read: int = 0
    vision_pages_read: int = 0
    page_count: int = 0
    read_summary: str = ""


class IntakeClaimsPullRequest(CamelModel):
    programme_id: str | None = None
    cedent_name: str | None = None
    draft_ids: list[str] | None = None


class IntakeClaimsPullResponse(CamelModel):
    programme_id: str | None = None
    cedent_name: str | None = None
    documents_scanned: int = 0
    claims: list[ExtractedClaimRow] = []
    exposure_history: list[YearlyExposureFactor] = []
    documents: list[DocumentClaimExtractStatus] = []
    errors: list[str] = []
    # IDLE: no scan has been started. RUNNING: the scan is off the request.
    # DONE: claims and exposure rows are ready, including an empty result.
    # FAILED: the scan itself stopped. A file that could not be read is DONE with that file marked failed.
    state: Literal["IDLE", "RUNNING", "DONE", "FAILED"] = "DONE"
    completed: int = 0
    total: int = 0
    progress: str = ""
    job_id: str = ""
    provider_error: str = ""

