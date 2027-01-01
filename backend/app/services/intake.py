"""Unified Submission Intake Service — three doors (Drop-in, Email, Folder), one draft pipeline.

Draft only: nothing enters CMS (`contracts`) until an explicit Confirm call.
Confirm creates a `SUBMISSION` draft programme (or attaches to an existing programme
without changing its status) and never binds a live book.
"""

from __future__ import annotations

import base64
import binascii
import email
import gc
import hashlib
import imaplib
import json
import logging
import os
import quopri
import re
import ssl
import stat
import threading
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import ValidationError
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from app.db.database import get_data_dir, get_session
from app.services.actor_identity import as_system
from app.db.models import ContractNoteRecord, SubmissionDraftRecord, WatchedIngestionRecord
from app.models.domain import BreadcrumbStep, GraphEdgeSpec, GraphNodeSpec, GraphSpec
from app.models.enums import NodeType, PerilCode, ProgrammeStatus
from app.models.intake import (
    DocumentClaimExtractStatus,
    EmailAttachmentInput,
    EmailDoorStatus,
    EmailMessageInput,
    EmailPollResult,
    ExtractedClaimRow,
    FolderDoorStatus,
    FolderScanResult,
    IntakeClaimsPullResponse,
    IntakeDoor,
    IntakeDraftStatus,
    IntakeExtractedData,
    IntakeFileKind,
    IntakeMatchStatus,
    ProgrammeMatchCandidate,
    IntakeLayerDraft,
    IntakeStatusResponse,
    SubmissionConfirmRequest,
    SubmissionConfirmResponse,
    SubmissionDraftOut,
    SubmissionDraftUpdate,
    WatchedProgrammeFolder,
    YearlyExposureFactor,
)
from app.models.phase1 import (
    ContractCreate,
    ContractFull,
    ContractLayerSpec,
    ContractUpdate,
    EltIngestRequest,
    LossFileRecord,
)
from app.services.contracts import ContractStore, ensure_layer_codes, relabel_graph, unsigned_beside_signed
from app.services.intake_parsers import (
    EXCEL_INTAKE_EXTS,
    IMAGE_INTAKE_EXTS,
    MAX_YELT_TRIALS,
    MIN_YELT_TRIALS,
    TEXT_INTAKE_EXTS,
    MAX_TEXT_CHARS,
    _merge_yearly_exposures,
    _pages_phrase,
    _reading_unusable,
    _text_is_thin,
    excerpt_needs_file_reread,
    excerpt_without_page_gaps,
    page_read_summary,
    stored_reading_misses_picture_losses,
    extract_claims_and_exposure_from_bytes,
    extract_claims_and_exposure_from_text,
    extraction_needs_reread,
    failed_picture_pages,
    image_text_from_bytes,
    page_gap_lines,
    parse_submission_bytes,
    pdf_text_from_bytes,
    pdf_text_layer_from_bytes,
    prefer_full_document_text,
    preserve_edited_fields,
    _line_is_portfolio_summary,
)
from app.services.currency import is_stated_currency, resolve_loss_file_currency, shown_currency
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.loss_catalogue import resolve_loss_unit
from app.services.our_share import signed_line_only
from app.services.pcs_catalog import PcsEventMatch, PcsMatchInputRow, match_pcs_events
from app.services.programme_files import (
    classify_contract_stage,
    move_programme_bucket_file,
    normalize_contract_stage,
    normalize_folder_bucket,
    write_programme_bucket_file,
)
from app.services.sim_sets import SimSetStore

SUPPORTED_INTAKE_EXTS = EXCEL_INTAKE_EXTS | IMAGE_INTAKE_EXTS | TEXT_INTAKE_EXTS | {".pdf", ".csv", ".parquet"}
_RAW_DOCUMENT_KINDS = {
    IntakeFileKind.PDF.value,
    IntakeFileKind.EXCEL.value,
    IntakeFileKind.TEXT.value,
    IntakeFileKind.IMAGE.value,
}
MAX_EMAIL_ATTACHMENTS = int(os.getenv("ROARING_LION_INTAKE_MAX_ATTACHMENTS", "10"))
_MATCH_SCORE_MIN = 3.0
_MATCH_GAP = 1.5
_NAME_STOP = {
    "the", "inc", "corp", "ltd", "llc", "insurance", "reinsurance",
    "cat", "xl", "draft", "submission", "pdf", "xlsx", "csv",
}

logger = logging.getLogger(__name__)


class DraftValidationError(ValueError):
    """Raised when a draft fails validation on confirm (maps to HTTP 422)."""


class PayloadTooLargeError(ValueError):
    """Raised when an intake payload exceeds bounded size or attachment-count limits (maps to HTTP 413)."""


# Above this declared RFC822 size, poll fetches parts instead of one full message.
# This is a download strategy. A part is still ingested, whatever its size.
_IMAP_FULL_MESSAGE_FETCH_BYTES = 25 * 1024 * 1024 + 256 * 1024


def _max_imap_message_bytes() -> int:
    """Declared RFC822 size above which poll uses BODYSTRUCTURE plus per-part fetch."""
    return _IMAP_FULL_MESSAGE_FETCH_BYTES


@dataclass
class _ImapBodyPart:
    section: str
    media_type: str
    encoding: str
    size_octets: int
    filename: str | None = None
    disposition: str = ""


def _tokenize_imap_sexp(text: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
        elif ch in "()":
            tokens.append(ch)
            i += 1
        elif ch == '"':
            i += 1
            buf: list[str] = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            i += 1  # skip closing quote
            tokens.append('"' + "".join(buf) + '"')
        else:
            start = i
            while i < n and text[i] not in ' \t\r\n()"':
                i += 1
            tokens.append(text[start:i])
    return tokens


def _parse_sexp_list(tokens: list[str], pos: int, depth: int = 0) -> tuple[list, int]:
    if depth > 32:
        raise ValueError("IMAP BODYSTRUCTURE nesting depth exceeded.")
    out: list = []
    assert tokens[pos] == "("
    pos += 1
    while pos < len(tokens) and tokens[pos] != ")":
        tok = tokens[pos]
        if tok == "(":
            sub, pos = _parse_sexp_list(tokens, pos, depth + 1)
            out.append(sub)
        elif tok.startswith('"') and tok.endswith('"'):
            out.append(tok[1:-1])
            pos += 1
        elif tok.upper() == "NIL":
            out.append(None)
            pos += 1
        else:
            out.append(tok)
            pos += 1
    return out, (pos + 1 if pos < len(tokens) else pos)


def _kv_param(params: object, key: str) -> str | None:
    if not isinstance(params, list):
        return None
    target = key.lower()
    for i in range(0, len(params) - 1, 2):
        k = params[i]
        v = params[i + 1]
        if isinstance(k, str) and k.lower() == target and isinstance(v, str):
            return v
    return None


def _collect_bodystructure_parts(node: list, prefix: str, out: list[_ImapBodyPart]) -> None:
    if not node:
        return
    # Multipart: starts with one or more nested subpart lists
    if isinstance(node[0], list):
        part_idx = 0
        for item in node:
            if isinstance(item, list):
                part_idx += 1
                sub_prefix = f"{prefix}.{part_idx}" if prefix else str(part_idx)
                _collect_bodystructure_parts(item, sub_prefix, out)
            else:
                break
        return
    # Leaf part: [type, subtype, params, id, desc, encoding, size, ...]
    if len(node) < 7 or not isinstance(node[0], str) or not isinstance(node[1], str):
        return
    media_type = f"{node[0].lower()}/{node[1].lower()}"
    section = prefix or "1"

    # RFC 3501 body-type-msg ("MESSAGE" "RFC822"): index 8 is the nested BODYSTRUCTURE of the forwarded email.
    if media_type == "message/rfc822" and len(node) >= 9 and isinstance(node[8], list):
        inner_body = node[8]
        if inner_body and isinstance(inner_body[0], list):
            # Inner body is multipart -> children are <section>.1, <section>.2, ...
            _collect_bodystructure_parts(inner_body, section, out)
        else:
            # Inner body is a single leaf -> RFC 3501 section is <section>.1
            _collect_bodystructure_parts(inner_body, f"{section}.1", out)
        return

    encoding = str(node[5] or "7bit").lower()
    try:
        size_octets = int(node[6]) if node[6] is not None else 0
    except (TypeError, ValueError):
        size_octets = 0
    filename = _kv_param(node[2], "name") or _kv_param(node[2], "filename")
    disposition = ""
    # Extension data: disposition is a 2-element list [disp_type, [params...]]
    for ext_item in node[7:]:
        if isinstance(ext_item, list) and ext_item and isinstance(ext_item[0], str):
            d_type = ext_item[0].lower()
            if d_type in ("attachment", "inline"):
                disposition = d_type
                if len(ext_item) > 1:
                    filename = _kv_param(ext_item[1], "filename") or _kv_param(ext_item[1], "name") or filename
                break
    out.append(
        _ImapBodyPart(
            section=section,
            media_type=media_type,
            encoding=encoding,
            size_octets=size_octets,
            filename=filename,
            disposition=disposition,
        )
    )


def _parse_imap_bodystructure(bs_data: object) -> list[_ImapBodyPart]:
    """Parse an IMAP FETCH BODYSTRUCTURE response into flat leaf parts with section numbers and octet sizes."""
    if not isinstance(bs_data, list):
        return []
    text_parts: list[str] = []
    for item in bs_data:
        raw = item[0] if isinstance(item, tuple) else item
        if isinstance(raw, (bytes, bytearray)):
            text_parts.append(raw.decode("utf-8", errors="replace"))
        elif isinstance(raw, str):
            text_parts.append(raw)
    joined = " ".join(text_parts)
    m = re.search(r"BODYSTRUCTURE\s*\(", joined, re.I)
    if not m:
        return []
    start = m.end() - 1
    tokens = _tokenize_imap_sexp(joined[start:])
    if not tokens or tokens[0] != "(":
        return []
    parsed, _ = _parse_sexp_list(tokens, 0)
    parts: list[_ImapBodyPart] = []
    _collect_bodystructure_parts(parsed, "", parts)
    return parts


def _decode_imap_part_bytes(raw_bytes: bytes, encoding: str) -> bytes:
    enc = encoding.lower()
    if enc == "base64":
        return base64.b64decode(raw_bytes)
    if enc == "quoted-printable":
        return quopri.decodestring(raw_bytes)
    return raw_bytes


_DETERMINISTIC_CONTENT_ERROR_NAMES = frozenset({
    "ArrowInvalid",
    "PdfReadError",
    "PdfStreamError",
    "InvalidFileException",
    "ComputeError",
    "NoDataError",
    "SchemaError",
})


def _is_deterministic_content_error(exc: Exception) -> bool:
    """True for corrupt/invalid message content that will fail identically on every retry."""
    if isinstance(exc, (ValueError, RecursionError, binascii.Error, UnicodeDecodeError, zipfile.BadZipFile)):
        return True
    return type(exc).__name__ in _DETERMINISTIC_CONTENT_ERROR_NAMES


def _safe_lstat_regular_in_root(path: Path, root: Path) -> os.stat_result | None:
    """Return lstat if `path` is a non-symlink regular file whose resolved path stays inside `root`."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError):
        return None
    return st


def _read_regular_file_nofollow(path: Path, root: Path, max_bytes: int | None) -> tuple[bytes, os.stat_result] | None:
    """Read a regular file inside `root` without following symlinks.

    `max_bytes` is an optional caller cap. Intake passes None so a submission file is not rejected for size.
    """
    st = _safe_lstat_regular_in_root(path, root)
    if st is None or (max_bytes is not None and st.st_size > max_bytes):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    fh = None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or (max_bytes is not None and fst.st_size > max_bytes):
            os.close(fd)
            return None
        fh = os.fdopen(fd, "rb", closefd=True)
    except Exception:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
        return None
    # `fh` is now the sole owner of `fd`; `with fh:` closes it exactly once (never double-closed).
    try:
        chunks: list[bytes] = []
        total = 0
        with fh:
            while True:
                chunk = fh.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    return None
                chunks.append(chunk)
        return b"".join(chunks), fst
    except Exception:
        return None
def _extract_fetch_payload(data: object) -> bytes | None:
    if not isinstance(data, list):
        return None
    for item in data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
            return bytes(item[1])
    return None


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _parse_rfc822_size(size_data: object) -> int | None:
    if not isinstance(size_data, list):
        return None
    for item in size_data:
        raw = item[0] if isinstance(item, tuple) else item
        text = raw.decode("ascii", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
        m = re.search(r"RFC822\.SIZE\s+(\d+)", text, re.I)
        if m:
            return int(m.group(1))
    return None


def _layer_spec_from_draft(
    lyr: IntakeLayerDraft,
    *,
    layer_code: str | None,
    fallback_name: str,
) -> ContractLayerSpec:
    """Build a ContractLayerSpec where confirmed deposit_premium wins over stale ROL."""
    if lyr.deposit_premium > 0:
        # Omit rol so _layer_node keeps deposit_premium exact and derives ROL = deposit_premium / limit.
        return ContractLayerSpec(
            layer_code=layer_code,
            name=lyr.name or fallback_name,
            layer_type=lyr.layer_type,
            limit=lyr.limit,
            attachment=lyr.attachment,
            deposit_premium=lyr.deposit_premium,
            rol=None,
            reinstatements=lyr.reinstatements,
            written_line=lyr.written_line,
            signed_line=lyr.signed_line,
            estimated_signed_line=lyr.estimated_signed_line,
        )
    return ContractLayerSpec(
        layer_code=layer_code,
        name=lyr.name or fallback_name,
        layer_type=lyr.layer_type,
        limit=lyr.limit,
        attachment=lyr.attachment,
        deposit_premium=0.0,
        rol=lyr.rol,
        reinstatements=lyr.reinstatements,
        written_line=lyr.written_line,
        signed_line=lyr.signed_line,
        estimated_signed_line=lyr.estimated_signed_line,
    )


def _ident_in_text(haystack: str, ident: str) -> bool:
    token = ident.strip().lower()
    if len(token) < 3:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", haystack) is not None


def _norm_cedent(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _name_tokens(value: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (value or "").lower()) if w not in _NAME_STOP}


def _explicit_target_conflicts(rec: SubmissionDraftRecord, explicit_programme_id: str | None) -> bool:
    """A named programme must not absorb a draft that is filed somewhere else."""
    if not explicit_programme_id:
        return False
    if rec.target_programme_id != explicit_programme_id:
        return True
    if rec.confirmed_programme_id and rec.confirmed_programme_id != explicit_programme_id:
        return True
    return False


@dataclass
class _ProgrammeMatch:
    status: str
    programme_id: str | None
    candidates: list[ProgrammeMatchCandidate]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def get_submissions_folder_root() -> Path:
    env_root = os.getenv("ROARING_LION_SUBMISSIONS_FOLDER_ROOT", "").strip()
    root = Path(env_root) if env_root else (get_data_dir() / "submissions_watch")
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def resolve_safe_watched_folder(raw_folder: str) -> tuple[str, Path]:
    """Validate and resolve a programme's watched folder inside the configured root."""
    cleaned = raw_folder.strip().replace("\\", "/").strip("/")
    if not cleaned:
        raise ValueError("Watched folder path cannot be empty.")
    if cleaned.startswith("/") or ".." in Path(cleaned).parts:
        raise ValueError("Watched folder must be a relative path inside the configured submissions root.")
    root = get_submissions_folder_root()
    resolved = (root / cleaned).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("Watched folder escapes the configured submissions root.") from exc
    return cleaned, resolved


def _valid_peril_codes(raw_perils: list[str], region_perils: list[str]) -> list[PerilCode]:
    valid = {p.value for p in PerilCode}
    out: list[PerilCode] = []
    for p in raw_perils:
        up = str(p).strip().upper()
        if up in valid and PerilCode(up) not in out:
            out.append(PerilCode(up))
    for rp in region_perils:
        if "-" in rp:
            up = rp.rsplit("-", 1)[-1].upper()
            if up in valid and PerilCode(up) not in out:
                out.append(PerilCode(up))
    return out or [PerilCode.WS]


def intake_files_dir() -> Path:
    """Directory of original submission bytes. Not the location table."""
    root = get_data_dir() / "intake_files"
    root.mkdir(parents=True, exist_ok=True)
    return root


def find_raw_submission_file(draft_id: str, filename: str) -> Path | None:
    """Stored attachment for one draft, or None when the bytes were not kept."""
    root = intake_files_dir()
    ext = Path(filename or "").suffix.lower()
    if ext and re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
        candidate = root / f"{draft_id}{ext}"
        if candidate.is_file():
            return candidate
    for candidate in root.glob(f"{draft_id}.*"):
        if candidate.is_file():
            return candidate
    return None


@dataclass
class _ScanDraft:
    """Plain copy of one submission row. The session is closed before it is read."""

    draft_id: str
    filename: str
    file_type: str
    source_hash: str
    ignored: bool
    extracted_json: str


class _ClaimsScanJob:
    """One programme scan. The HTTP handler returns its snapshot and does not wait."""

    def __init__(
        self,
        *,
        programme_id: str | None,
        cedent_name: str | None,
        total: int,
        job_id: str = "",
    ) -> None:
        self._lock = threading.Lock()
        self._state = "RUNNING"
        self._completed = 0
        self._total = max(0, total)
        self._job_id = job_id
        self._response = IntakeClaimsPullResponse(
            programme_id=programme_id,
            cedent_name=cedent_name or None,
            state="RUNNING",
            completed=0,
            total=self._total,
            job_id=job_id,
        )

    def is_running(self) -> bool:
        with self._lock:
            return self._state == "RUNNING"

    @property
    def total(self) -> int:
        with self._lock:
            return self._total

    def advance(self) -> None:
        with self._lock:
            if self._total:
                self._completed = min(self._total, self._completed + 1)
            self._response = self._response.model_copy(
                update={"completed": self._completed, "state": self._state, "total": self._total}
            )

    def set_progress(self, message: str) -> None:
        with self._lock:
            self._response = self._response.model_copy(
                update={
                    "progress": message,
                    "state": self._state,
                    "completed": self._completed,
                    "total": self._total,
                }
            )

    def set_documents(self, documents: list[DocumentClaimExtractStatus]) -> None:
        """Files in this scan, including ones still running and ones left out."""
        with self._lock:
            self._response = self._response.model_copy(
                update={
                    "documents": list(documents),
                    "documents_scanned": len(documents),
                    "state": self._state,
                    "completed": self._completed,
                    "total": self._total,
                }
            )

    def finish(self, response: IntakeClaimsPullResponse) -> None:
        with self._lock:
            self._state = "DONE"
            self._completed = self._total
            self._response = response.model_copy(
                update={
                    "state": "DONE",
                    "completed": self._total,
                    "total": self._total,
                    "job_id": self._job_id,
                    "progress": "",
                }
            )

    def fail(self, message: str) -> None:
        with self._lock:
            self._state = "FAILED"
            self._completed = self._total
            self._response = self._response.model_copy(
                update={
                    "state": "FAILED",
                    "completed": self._total,
                    "total": self._total,
                    "progress": "",
                    "provider_error": message,
                    "errors": [message],
                }
            )

    def snapshot(self) -> IntakeClaimsPullResponse:
        with self._lock:
            return self._response.model_copy(
                update={"state": self._state, "completed": self._completed, "total": self._total}
            )


_claims_jobs: dict[str, _ClaimsScanJob] = {}
_claims_jobs_guard = threading.Lock()


def reset_claims_scan_jobs() -> None:
    """Drop in-memory scan progress. Tests use this."""
    with _claims_jobs_guard:
        _claims_jobs.clear()


def _claims_scan_key(
    programme_id: str | None,
    cedent_name: str | None,
    draft_ids: list[str] | None = None,
) -> str:
    if programme_id:
        return f"programme:{programme_id}"
    cedent = (cedent_name or "").strip().lower()
    if cedent:
        return f"cedent:{cedent}"
    if draft_ids:
        return "drafts:" + ",".join(sorted(draft_ids))
    return "unscoped"


def _ignored_scan_doc(draft: _ScanDraft) -> DocumentClaimExtractStatus:
    return DocumentClaimExtractStatus(
        draft_id=draft.draft_id,
        filename=draft.filename,
        file_type=draft.file_type,
        status="IGNORED",
        claims_count=0,
        exposure_rows_count=0,
        warnings=["Ignored for notes and claims scanning; not scanned."],
    )


def _scanning_doc(draft: _ScanDraft) -> DocumentClaimExtractStatus:
    return DocumentClaimExtractStatus(
        draft_id=draft.draft_id,
        filename=draft.filename,
        file_type=draft.file_type,
        status="SCANNING",
        claims_count=0,
        exposure_rows_count=0,
    )


def _select_scan_drafts(
    drafts: list[_ScanDraft],
) -> tuple[list[_ScanDraft], list[DocumentClaimExtractStatus]]:
    """Keep the newest copy of each file. Ignored files and YELT/ELT sims are not parsed."""
    work: list[_ScanDraft] = []
    ignored_docs: list[DocumentClaimExtractStatus] = []
    seen_hash: set[str] = set()
    for draft in drafts:
        if draft.file_type in (IntakeFileKind.YELT.value, IntakeFileKind.ELT.value):
            continue
        digest = (draft.source_hash or "").strip()
        if digest:
            if digest in seen_hash:
                continue
            seen_hash.add(digest)
        if draft.ignored:
            ignored_docs.append(_ignored_scan_doc(draft))
            continue
        work.append(draft)
    return work, ignored_docs


def _claims_from_history(
    draft: _ScanDraft,
    extracted: IntakeExtractedData,
    currency: str,
) -> list[ExtractedClaimRow]:
    return [
        ExtractedClaimRow(
            occurrence_date=lh.occurrence_date,
            year=lh.year,
            amount_m=lh.ground_up_loss_m,
            currency=lh.currency or currency,
            peril_cause=lh.region_peril_key,
            region_peril_key=lh.region_peril_key,
            description=lh.event_name,
            source_draft_id=draft.draft_id,
            source_filename=draft.filename,
            confidence=0.80,
        )
        for lh in extracted.loss_history
        if lh.ground_up_loss_m > 0 and not _line_is_portfolio_summary(lh.event_name or "")
    ]


def _stamp_claims(draft: _ScanDraft, claims: list[ExtractedClaimRow]) -> list[ExtractedClaimRow]:
    return [
        row.model_copy(
            update={
                "source_draft_id": draft.draft_id,
                "source_filename": draft.filename,
                "source_document": row.source_document or draft.filename,
            }
        )
        for row in claims
    ]


def _scan_doc(
    draft: _ScanDraft,
    *,
    claims: list[ExtractedClaimRow],
    exposures: list[YearlyExposureFactor],
    warnings: list[str] | None = None,
    error: str | None = None,
    reading: str = "",
) -> DocumentClaimExtractStatus:
    if error:
        status = "FAILED"
    elif claims or exposures:
        status = "EXTRACTED"
    else:
        status = "NO_CLAIMS_FOUND"
    pages_read, vision_pages, page_count, summary = page_read_summary(reading)
    noted = list(warnings or [])
    if summary and summary not in noted:
        noted.append(summary)
    return DocumentClaimExtractStatus(
        draft_id=draft.draft_id,
        filename=draft.filename,
        file_type=draft.file_type,
        status=status,  # type: ignore[arg-type]
        claims_count=0 if error else len(claims),
        exposure_rows_count=0 if error else len(exposures),
        error=error,
        warnings=noted,
        pages_read=pages_read,
        vision_pages_read=vision_pages,
        page_count=page_count,
        read_summary=summary,
    )


_STORED_READING_CHARS = MAX_TEXT_CHARS


def _persist_stored_reading(
    draft_id: str,
    text: str,
    *,
    warnings: list[str] | None = None,
) -> None:
    """Save a fresh picture reading onto the draft. The session is closed before the next AI call."""
    body = (text or "").strip()[:_STORED_READING_CHARS]
    if not body or _reading_unusable(body):
        return
    with get_session() as db:
        rec = db.get(SubmissionDraftRecord, draft_id)
        if rec is None:
            return
        try:
            payload = json.loads(rec.extracted_json or "{}")
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload["raw_excerpt"] = body
        if warnings is not None:
            payload["warnings"] = list(warnings)
        rec.extracted_json = json.dumps(payload)
        db.commit()


def _merge_page_reread(kept: str, fresh: str) -> str:
    """Keep the reading that already worked and append only the retried pages."""
    parts = [excerpt_without_page_gaps(kept), excerpt_without_page_gaps(fresh), *page_gap_lines(fresh)]
    return "\n".join(part for part in parts if part).strip()


def _warnings_after_full_read(existing: list[str], fresh: str) -> list[str]:
    """A full read replaces every old unread-page note."""
    kept = [
        warning
        for warning in existing
        if not failed_picture_pages(warning) and not excerpt_needs_file_reread(warning)
    ]
    for line in page_gap_lines(fresh):
        if line not in kept:
            kept.append(line)
    return kept


def _warnings_after_page_reread(
    existing: list[str],
    retried: set[int],
    fresh: str,
) -> list[str]:
    """Drop gap notes for pages that were retried, then keep any that still failed.

    A retry that produced no reading leaves the old notes in place.
    """
    still_failed = set(failed_picture_pages(fresh))
    nothing_read = not excerpt_without_page_gaps(fresh)
    kept: list[str] = []
    for warning in existing:
        named = set(failed_picture_pages(warning))
        if named and named & retried and not (nothing_read and not still_failed):
            continue
        kept.append(warning)
    for line in page_gap_lines(fresh):
        if line not in kept:
            kept.append(line)
    return kept


def _read_pdf_text_layer(draft: _ScanDraft) -> tuple[str, str | None]:
    """Text already in the PDF. Does not decode pictures or call the model."""
    path = find_raw_submission_file(draft.draft_id, draft.filename)
    if path is None:
        return "", None
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return "", f"Could not read stored submission file '{draft.filename}': {exc}"
    try:
        return pdf_text_layer_from_bytes(raw), None
    except Exception as exc:
        return "", f"Could not parse PDF '{draft.filename}': {exc}"
    finally:
        del raw


def _read_picture_submission(
    draft: _ScanDraft,
    *,
    only_pages: set[int] | None = None,
) -> tuple[str, str | None]:
    """Vision-read one stored PDF or picture. The file bytes are released before return.

    ``only_pages`` reads just those PDF pages and returns their text even when some
    of them fail, so the caller can keep pages that were already read.
    """
    path = find_raw_submission_file(draft.draft_id, draft.filename)
    if path is None:
        return "", f"No raw document file found for '{draft.filename}'."
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return "", f"Could not read stored submission file '{draft.filename}': {exc}"
    try:
        ext = Path(draft.filename).suffix.lower()
        if ext == ".pdf":
            try:
                if only_pages is None:
                    text = pdf_text_from_bytes(raw)
                else:
                    text = pdf_text_from_bytes(raw, only_pages=only_pages)
            except Exception as exc:
                return "", f"Could not parse PDF '{draft.filename}': {exc}"
        elif only_pages is not None and 1 not in only_pages:
            return "", None
        else:
            text = image_text_from_bytes(raw)
    finally:
        del raw
    body = (text or "").strip()
    if only_pages is not None:
        return body, None
    if _reading_unusable(body):
        return "", body or f"Could not read '{draft.filename}'."
    return body, None


def _read_local_submission(
    draft: _ScanDraft,
    currency: str,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[ExtractedClaimRow], list[YearlyExposureFactor], str | None, list[str], bool]:
    """Parse a stored spreadsheet or text file, then ask the platform AI when a key is set."""
    path = find_raw_submission_file(draft.draft_id, draft.filename)
    if path is None:
        return [], [], None, [], False
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return [], [], f"Could not read stored submission file '{draft.filename}': {exc}", [], True
    try:
        claims, exposures, err, warnings = extract_claims_and_exposure_from_bytes(
            raw,
            filename=draft.filename,
            default_currency=currency,
            allow_ai=True,
            on_progress=on_progress,
        )
    finally:
        del raw
    return claims, exposures, err, warnings, True


def _extract_stored_draft(
    draft: _ScanDraft,
    *,
    default_currency: str,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[ExtractedClaimRow], list[YearlyExposureFactor], DocumentClaimExtractStatus, str]:
    """Claims and exposure from stored text, or a fresh picture reading when that text is missing.

    A PDF that was already transcribed is not sent through vision again. When only some
    pages failed, those pages are read and the pages that already succeeded stay.
    An image-only PDF with no usable reading is read one page at a time and saved.
    """
    filename = draft.filename

    def tell(message: str) -> None:
        if on_progress is not None:
            on_progress(message)

    try:
        payload = json.loads(draft.extracted_json or "{}")
        if not isinstance(payload, dict):
            payload = {}
        extracted = IntakeExtractedData(**payload)
    except Exception:
        logger.warning("Stored reading for draft %s could not be used", draft.draft_id)
        return (
            [],
            [],
            _scan_doc(draft, claims=[], exposures=[], error=f"Stored reading for '{filename}' could not be used."),
            "",
        )

    currency = extracted.currency or default_currency
    ext = Path(filename).suffix.lower()
    stored_text = "" if _reading_unusable(extracted.raw_excerpt or "") else (extracted.raw_excerpt or "").strip()
    history_claims = _claims_from_history(draft, extracted, currency)
    history_exp = list(extracted.exposure_history)
    claims: list[ExtractedClaimRow] = []
    exposures: list[YearlyExposureFactor] = []
    warnings: list[str] = []
    error: str | None = None
    found_file = False

    def _fill_gaps() -> None:
        nonlocal claims, exposures, error
        if not claims and history_claims:
            claims = history_claims
            error = None
        if not exposures and history_exp:
            exposures = list(history_exp)
            error = None

    picture = ext == ".pdf" or ext in IMAGE_INTAKE_EXTS
    if picture:
        raw_excerpt = (extracted.raw_excerpt or "").strip()
        text = stored_text
        file_text = ""
        warning_blob = "\n".join(extracted.warnings)
        # A finished transcription is reused. Open the stored PDF when the excerpt is
        # missing, names unread pages, the saved warnings do, or it is an old
        # 2,000 / 12,000 character cap. Empty warnings must not count as unread.
        excerpt_was_capped = len(raw_excerpt) in {2_000, 12_000}
        warnings_need_reread = bool(warning_blob.strip()) and excerpt_needs_file_reread(warning_blob)
        # Premium and policy counts in a text header are not a loss table. A picture
        # PDF that was saved from that text is read again, including later pages.
        # An unread-page note still uses the text-layer retry. Full vision is for a
        # premium-only excerpt that never opened the picture pages.
        misses_pictures = (
            ext == ".pdf"
            and stored_reading_misses_picture_losses(raw_excerpt)
            and not excerpt_needs_file_reread(raw_excerpt)
            and not warnings_need_reread
        )
        if ext == ".pdf" and not misses_pictures and (
            not stored_text
            or excerpt_needs_file_reread(raw_excerpt)
            or warnings_need_reread
            or excerpt_was_capped
        ):
            file_text, _file_err = _read_pdf_text_layer(draft)
            if file_text and not _text_is_thin(file_text):
                text = prefer_full_document_text(raw_excerpt, file_text)
        failed_pages = failed_picture_pages(raw_excerpt, *extracted.warnings)
        if misses_pictures:
            tell(f"Reading pictures in {filename}...")
            vision_text, vision_err = _read_picture_submission(draft)
            if vision_text:
                text = vision_text
                error = None
                _persist_stored_reading(
                    draft.draft_id,
                    text,
                    warnings=_warnings_after_full_read(list(extracted.warnings), text),
                )
            elif vision_err and not text:
                error = vision_err
            elif vision_err:
                warnings.append(vision_err)
                if vision_err not in text:
                    text = f"{text}\n{vision_err}".strip()
        elif failed_pages:
            tell(f"Reading pages {_pages_phrase(failed_pages)} of {filename}...")
            fresh, read_error = _read_picture_submission(draft, only_pages=set(failed_pages))
            kept = excerpt_without_page_gaps(text or raw_excerpt)
            if read_error and not kept:
                return [], [], _scan_doc(draft, claims=[], exposures=[], error=read_error), ""
            if read_error:
                text = kept
            else:
                text = _merge_page_reread(kept, fresh)
                if text and not _reading_unusable(text):
                    _persist_stored_reading(
                        draft.draft_id,
                        text,
                        warnings=_warnings_after_page_reread(
                            list(extracted.warnings),
                            set(failed_pages),
                            fresh,
                        ),
                    )
                text = text or kept
            if not text:
                message = read_error or f"Could not read '{filename}'."
                return [], [], _scan_doc(draft, claims=[], exposures=[], error=message, reading=text), ""
        elif text and not _text_is_thin(text) and not _reading_unusable(text):
            if text != stored_text:
                _persist_stored_reading(
                    draft.draft_id,
                    text,
                    warnings=_warnings_after_full_read(list(extracted.warnings), text),
                )
        else:
            tell(f"Reading {filename}...")
            text, error = _read_picture_submission(draft)
            if error:
                return [], [], _scan_doc(draft, claims=[], exposures=[], error=error), ""
            _persist_stored_reading(
                draft.draft_id,
                text,
                warnings=_warnings_after_full_read(list(extracted.warnings), text),
            )
        if error and not text:
            return [], [], _scan_doc(draft, claims=[], exposures=[], error=error), ""
        tell(f"Extracting claims & exposure from {filename}...")
        claims, exposures, error, parsed_warnings = extract_claims_and_exposure_from_text(
            text,
            filename=filename,
            default_currency=currency,
            allow_ai=True,
        )
        warnings.extend(parsed_warnings)
        if error and not history_claims and not history_exp:
            return [], [], _scan_doc(draft, claims=[], exposures=[], error=error, warnings=warnings, reading=text), ""
        if error is None:
            _fill_gaps()
        else:
            _fill_gaps()
            if not claims and not exposures:
                return [], [], _scan_doc(draft, claims=[], exposures=[], error=error, warnings=warnings, reading=text), ""
        stamped = _stamp_claims(draft, claims)
        merged = _merge_yearly_exposures(exposures)
        for row in merged:
            if not row.source_document:
                row.source_document = row.source_filename or filename
        return (
            stamped,
            merged,
            _scan_doc(
                draft,
                claims=stamped,
                exposures=merged,
                warnings=warnings,
                error=None if (stamped or merged) else error,
                reading=text,
            ),
            text,
        )

    tell(f"Reading {filename}...")
    file_claims, file_exp, file_err, file_warnings, found_file = _read_local_submission(
        draft,
        currency,
        on_progress=on_progress,
    )
    if file_err and not history_claims and not history_exp:
        return [], [], _scan_doc(draft, claims=[], exposures=[], error=file_err, warnings=file_warnings), ""
    if file_err is None and found_file:
        claims, exposures, warnings = file_claims, file_exp, list(file_warnings)
    _fill_gaps()
    if not claims and not exposures and not found_file:
        warnings = [f"No raw document file or extracted loss history found for '{filename}'."]
    stamped = _stamp_claims(draft, claims)
    merged = _merge_yearly_exposures(exposures)
    return (
        stamped,
        merged,
        _scan_doc(draft, claims=stamped, exposures=merged, warnings=warnings),
        stored_text,
    )


class SubmissionIntakeService:
    """Single intake pipeline backing Drop-in, Email, and Watched Folder doors."""

    def __init__(
        self,
        *,
        contract_store: ContractStore,
        sim_store: SimSetStore,
        lineage: LineageRegistry,
        base_sim_id: str,
        on_cms_mutated: Callable[[], None] | None = None,
    ) -> None:
        self.contract_store = contract_store
        self.sim_store = sim_store
        self.lineage = lineage
        self.base_sim_id = base_sim_id
        self.on_cms_mutated = on_cms_mutated

    # ─────────────────────────── Helpers ───────────────────────────

    def _sim_set_metadata(self, sim_set_id: str | None) -> tuple[str | None, list[LossFileRecord]]:
        """Look up sim-set metadata from SQLite without loading Parquet arrays into RAM."""
        if not sim_set_id:
            return None, []
        for s in self.sim_store.list_sim_sets():
            if s.sim_set_id == sim_set_id:
                return s.name, list(s.loss_files)
        return None, []

    def sketch_draft_graph(
        self,
        *,
        draft_id: str,
        extracted: IntakeExtractedData,
        sim_set_id: str,
        loss_files: list[LossFileRecord],
        target_programme_id: str | None = None,
    ) -> GraphSpec:
        """Sketch an editable structuring DAG: Loss Source -> Region/Peril Filter -> Layers -> Pricing Outputs + YELT."""
        prog_ref = target_programme_id or f"draft-{draft_id}"
        src_id = f"src-{draft_id}"
        flt_id = f"flt-{draft_id}"
        out_id = f"out-{draft_id}"

        loss_file_dicts = [lf.model_dump(by_alias=True) for lf in loss_files]
        available_rps = {lf.region_peril for lf in loss_files}
        filtered_rps = [rp for rp in extracted.region_perils if (not available_rps or rp in available_rps)]

        nodes: list[GraphNodeSpec] = [
            GraphNodeSpec(
                node_id=src_id,
                node_type=NodeType.LOSS_SOURCE,
                label=f"Loss Source ({sim_set_id})",
                params={"simSetId": sim_set_id, "lossFiles": loss_file_dicts, "labelName": "Loss Source"},
                position={"x": 40, "y": 100},
            ),
            GraphNodeSpec(
                node_id=flt_id,
                node_type=NodeType.REGION_PERIL_FILTER,
                label=f"Zone Peril ({', '.join(filtered_rps)})" if filtered_rps else "Zone Peril — All zones & perils",
                params={"regionPerils": filtered_rps, "labelName": "Zone Peril"},
                position={"x": 300, "y": 100},
            ),
        ]
        edges: list[GraphEdgeSpec] = [
            GraphEdgeSpec(edge_id=f"e1-{draft_id}", source=src_id, target=flt_id, sign=1, weight=1.0),
        ]

        # Only layers that were extracted or edited onto the draft. No placeholder layer.
        layers = list(extracted.layers)

        for i, lyr in enumerate(layers):
            lyr_id = f"lyr-{draft_id}-{i + 1}"
            px_id = f"px-{lyr_id}"
            y = 20 + i * 140
            rol_val = lyr.rol if lyr.rol is not None else (round(lyr.deposit_premium / lyr.limit, 4) if lyr.limit > 0 else 0.0)
            prem_val = lyr.deposit_premium if lyr.deposit_premium > 0 else round(lyr.limit * rol_val, 4)
            node_type = NodeType.AGG_XL if lyr.layer_type == "AGG_XL" else NodeType.OCC_XL
            label_name = lyr.name or f"Layer {i + 1}"

            nodes.append(
                GraphNodeSpec(
                    node_id=lyr_id,
                    node_type=node_type,
                    label=f"{lyr.layer_code} — {label_name}",
                    params={
                        "layerCode": lyr.layer_code or f"L{i + 1}",
                        "labelName": label_name,
                        "limit": lyr.limit,
                        "attachment": lyr.attachment,
                        "reinstatements": lyr.reinstatements,
                        "ripRate": 1.0,
                        "depositPremium": prem_val,
                        "rol": rol_val,
                        "writtenLine": lyr.written_line,
                        "signedLine": lyr.signed_line,
                        "brokeragePct": 0.10,
                    },
                    position={"x": 600, "y": y},
                )
            )
            nodes.append(
                GraphNodeSpec(
                    node_id=px_id,
                    node_type=NodeType.PRICING_OUTPUT,
                    label=f"Pricing — {label_name}",
                    params={
                        "contractId": prog_ref,
                        "layerNodeId": lyr_id,
                        "labelName": f"Pricing — {label_name}",
                    },
                    position={"x": 920, "y": y},
                )
            )
            edges.extend([
                GraphEdgeSpec(edge_id=f"e-in-{lyr_id}", source=flt_id, target=lyr_id, sign=1, weight=1.0),
                GraphEdgeSpec(edge_id=f"e-px-{lyr_id}", source=lyr_id, target=px_id, sign=1, weight=1.0),
                GraphEdgeSpec(edge_id=f"e-out-{lyr_id}", source=lyr_id, target=out_id, sign=1, weight=1.0),
            ])

        nodes.append(
            GraphNodeSpec(
                node_id=out_id,
                node_type=NodeType.YELT_OUTPUT,
                label="Programme YELT (Draft)",
                params={"view": "ADJUSTED"},
                position={"x": 1220, "y": 20 + max(0, len(layers) - 1) * 70},
            )
        )

        graph = GraphSpec(
            graph_id=f"grp-{draft_id}",
            name=f"{extracted.cedent_name or 'Draft'} — {extracted.programme_name or 'Submission'}",
            version=1,
            currency=extracted.currency or "USD",
            nodes=nodes,
            edges=edges,
            content_hash="",
        )
        ensure_layer_codes(graph, strict=False)
        relabel_graph(graph)
        graph.content_hash = canonical_hash({
            "nodes": [n.model_dump() for n in graph.nodes],
            "edges": [e.model_dump() for e in graph.edges],
        })
        return graph

    def decide_programme_match(self, *texts: str) -> _ProgrammeMatch:
        """Pick a programme only when one candidate is clear. Renewal years and close names stay for review."""
        haystack = " ".join(t for t in texts if t).lower()
        if not haystack.strip():
            return _ProgrammeMatch(IntakeMatchStatus.UNMATCHED.value, None, [])
        contracts = self.contract_store.list_contracts()

        def _candidate(contract: ContractFull, score: float, reason: str) -> ProgrammeMatchCandidate:
            return ProgrammeMatchCandidate(
                programme_id=contract.programme_id,
                label=f"{contract.cedent_name} — {contract.programme_name}",
                score=round(score, 4),
                reason=reason,
            )

        id_hits: list[tuple[ContractFull, str, float]] = []
        seen_ids: set[str] = set()
        for contract in contracts:
            reason: str | None = None
            score = 0.0
            if _ident_in_text(haystack, contract.programme_id):
                reason = "programme id"
                score = 10.0
            code = contract.profile.unique_code if contract.profile and contract.profile.unique_code else ""
            if code and _ident_in_text(haystack, code):
                if reason is None:
                    reason = "unique code"
                score = max(score, 9.0)
            if reason and contract.programme_id not in seen_ids:
                seen_ids.add(contract.programme_id)
                id_hits.append((contract, reason, score))

        if len(id_hits) == 1:
            contract, _reason, _score = id_hits[0]
            return _ProgrammeMatch(IntakeMatchStatus.MATCHED.value, contract.programme_id, [])
        if len(id_hits) > 1:
            ranked = sorted(id_hits, key=lambda item: -item[2])
            return _ProgrammeMatch(
                IntakeMatchStatus.AMBIGUOUS.value,
                None,
                [_candidate(contract, score, reason) for contract, reason, score in ranked[:5]],
            )

        hay_tokens = _name_tokens(haystack)
        scored: list[tuple[float, ContractFull, str]] = []
        for contract in contracts:
            ced_lower = contract.cedent_name.lower().strip()
            prog_lower = contract.programme_name.lower().strip()
            score = 0.0
            reasons: list[str] = []
            if ced_lower and len(ced_lower) >= 4 and ced_lower in haystack:
                score += 3.0
                reasons.append("cedent name")
            if prog_lower and len(prog_lower) >= 4 and prog_lower in haystack:
                score += 4.0
                reasons.append("programme name")
            ced_toks = _name_tokens(contract.cedent_name)
            prog_toks = _name_tokens(contract.programme_name)
            if ced_toks:
                score += 2.0 * (len(ced_toks & hay_tokens) / len(ced_toks))
            if prog_toks:
                score += 2.0 * (len(prog_toks & hay_tokens) / len(prog_toks))
            if score >= _MATCH_SCORE_MIN:
                scored.append((score, contract, " and ".join(reasons) if reasons else "name score"))

        if not scored:
            return _ProgrammeMatch(IntakeMatchStatus.UNMATCHED.value, None, [])
        scored.sort(key=lambda item: -item[0])
        best_score, best, _best_reason = scored[0]
        if len(scored) == 1:
            return _ProgrammeMatch(IntakeMatchStatus.MATCHED.value, best.programme_id, [])

        best_cedent = _norm_cedent(best.cedent_name)
        same_cedent = [item for item in scored if _norm_cedent(item[1].cedent_name) == best_cedent and best_cedent]
        second_score = scored[1][0]
        if len(same_cedent) >= 2 or (best_score - second_score) < _MATCH_GAP:
            return _ProgrammeMatch(
                IntakeMatchStatus.AMBIGUOUS.value,
                None,
                [_candidate(contract, score, reason) for score, contract, reason in scored[:5]],
            )
        return _ProgrammeMatch(IntakeMatchStatus.MATCHED.value, best.programme_id, [])

    def match_existing_programme(self, *texts: str) -> ContractFull | None:
        """Return a programme only for a unique match. Ambiguous and unmatched texts stay unassigned."""
        decision = self.decide_programme_match(*texts)
        if decision.status != IntakeMatchStatus.MATCHED.value or not decision.programme_id:
            return None
        return self.contract_store.get_contract(decision.programme_id)

    def _record_to_out(
        self,
        rec: SubmissionDraftRecord,
        *,
        contracts_by_id: dict[str, ContractFull] | None = None,
        sim_sets_by_id: dict[str, tuple[str, list[LossFileRecord]]] | None = None,
    ) -> SubmissionDraftOut:
        extracted = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
        graph = GraphSpec(**json.loads(rec.graph_json or "{}"))
        target_label = None
        if rec.target_programme_id:
            if contracts_by_id is not None:
                c = contracts_by_id.get(rec.target_programme_id)
            else:
                c = self.contract_store.get_contract(rec.target_programme_id)
            if c:
                target_label = f"{c.cedent_name} — {c.programme_name}"

        sim_name: str | None = None
        loss_files: list[LossFileRecord] = []
        if rec.sim_set_id:
            if sim_sets_by_id is not None and rec.sim_set_id in sim_sets_by_id:
                sim_name, loss_files = sim_sets_by_id[rec.sim_set_id]
            else:
                sim_name, loss_files = self._sim_set_metadata(rec.sim_set_id)

        raw_status = (rec.match_status or "").strip()
        match_status = IntakeMatchStatus(raw_status) if raw_status in IntakeMatchStatus._value2member_map_ else None
        candidates: list[ProgrammeMatchCandidate] = []
        try:
            raw_candidates = json.loads(rec.match_candidates_json or "[]")
        except json.JSONDecodeError:
            raw_candidates = []
        if isinstance(raw_candidates, list):
            for item in raw_candidates:
                if isinstance(item, dict):
                    try:
                        candidates.append(ProgrammeMatchCandidate.model_validate(item))
                    except ValidationError:
                        continue

        return SubmissionDraftOut(
            draft_id=rec.draft_id,
            door=IntakeDoor(rec.door),
            status=IntakeDraftStatus(rec.status),
            target_programme_id=rec.target_programme_id,
            target_programme_label=target_label,
            confirmed_programme_id=rec.confirmed_programme_id,
            source_filename=rec.source_filename,
            source_file_type=IntakeFileKind(rec.source_file_type),
            source_ref=rec.source_ref,
            source_hash=rec.source_hash,
            sim_set_id=rec.sim_set_id,
            sim_set_name=sim_name,
            loss_files=loss_files,
            overall_confidence=rec.overall_confidence,
            extracted=extracted,
            graph=graph,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
            decided_at=rec.decided_at,
            group_id=rec.group_id,
            group_label=rec.group_label or "",
            match_status=match_status,
            match_candidates=candidates,
            ignored_for_notes=bool(rec.ignored_for_notes),
            folder_bucket=extracted.folder_bucket,
            contract_stage=extracted.contract_stage,
            contract_stage_source=extracted.contract_stage_source,
            stored_rel_path=extracted.stored_rel_path,
        )

    # ─────────────────────────── Core Single Pipeline ───────────────────────────

    def _get_draft_by_dedup_key(self, external_key: str) -> SubmissionDraftOut | None:
        with get_session() as db:
            watch = (
                db.query(WatchedIngestionRecord)
                .filter(WatchedIngestionRecord.external_key == external_key)
                .first()
            )
            if not watch:
                return None
            rec = db.get(SubmissionDraftRecord, watch.draft_id)
            return self._record_to_out(rec) if rec else None

    def _email_group_id(self, message_id: str | None) -> str:
        if message_id:
            digest = hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:16]
            return f"grp-email-{digest}"
        return f"grp-email-{uuid.uuid4().hex[:16]}"

    def _apply_group_sizes(self, drafts: list[SubmissionDraftOut]) -> list[SubmissionDraftOut]:
        ids = {d.group_id for d in drafts if d.group_id}
        if not ids:
            return drafts
        with get_session() as db:
            rows = (
                db.query(SubmissionDraftRecord.group_id, func.count())
                .filter(SubmissionDraftRecord.group_id.in_(ids))
                .group_by(SubmissionDraftRecord.group_id)
                .all()
            )
        counts = {group_id: int(count) for group_id, count in rows}
        return [
            draft.model_copy(update={"group_size": counts.get(draft.group_id, 1) if draft.group_id else 1})
            for draft in drafts
        ]

    def _mark_reused(self, draft: SubmissionDraftOut) -> SubmissionDraftOut:
        return draft.model_copy(update={"reused_existing": True})

    def _attach_external_key(
        self,
        *,
        door: IntakeDoor,
        programme_id: str | None,
        external_key: str | None,
        draft_id: str,
    ) -> None:
        """Record a source key against an existing draft without changing that draft."""
        if not external_key:
            return
        with get_session() as db:
            try:
                db.add(
                    WatchedIngestionRecord(
                        door=door.value,
                        programme_id=programme_id,
                        external_key=external_key,
                        draft_id=draft_id,
                    )
                )
                db.commit()
            except IntegrityError:
                db.rollback()

    def _find_scoped_duplicate(
        self,
        *,
        source_hash: str,
        group_id: str | None,
        explicit_programme_id: str | None,
    ) -> SubmissionDraftOut | None:
        """Reuse identical bytes only inside this arrival group, and never across explicit targets."""
        if not source_hash or not group_id:
            return None
        with get_session() as db:
            recs = (
                db.query(SubmissionDraftRecord)
                .filter(
                    SubmissionDraftRecord.source_hash == source_hash,
                    SubmissionDraftRecord.group_id == group_id,
                    SubmissionDraftRecord.status != IntakeDraftStatus.DISCARDED.value,
                )
                .order_by(SubmissionDraftRecord.created_at.asc())
                .all()
            )
            for rec in recs:
                if _explicit_target_conflicts(rec, explicit_programme_id):
                    continue
                return self._record_to_out(rec)
        return None

    def _find_unreadable_pending(
        self,
        *,
        source_hash: str,
        door: IntakeDoor,
        target_programme_id: str | None,
        group_id: str | None,
    ) -> str | None:
        """Pending draft of these same bytes whose fields were never read.

        An email retry stays inside that email's group, so two messages with the
        same attachment keep two drafts. A drop-in has no group until the draft
        exists (`grp-drop-...`), and a second drop of the same unread file must
        finish that draft rather than open another one. A drop-in does not take
        over an email draft.
        """
        if not source_hash:
            return None
        with get_session() as db:
            rows = (
                db.query(SubmissionDraftRecord)
                .filter(
                    SubmissionDraftRecord.source_hash == source_hash,
                    SubmissionDraftRecord.door == door.value,
                    SubmissionDraftRecord.status == IntakeDraftStatus.PENDING_REVIEW.value,
                )
                .order_by(SubmissionDraftRecord.created_at.asc())
                .all()
            )
            for rec in rows:
                stored_group = rec.group_id or None
                if group_id is not None:
                    if stored_group != group_id:
                        continue
                elif stored_group and not stored_group.startswith("grp-drop-"):
                    continue
                if (rec.target_programme_id or None) != (target_programme_id or None):
                    continue
                try:
                    extracted = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
                except (json.JSONDecodeError, ValueError):
                    continue
                if extraction_needs_reread(extracted, rec.source_file_type):
                    return rec.draft_id
        return None

    def _reuse_or_reread(
        self,
        draft_id: str,
        *,
        raw_bytes: bytes,
        filename: str,
        hint_subject: str,
        refresh_notes: bool = True,
    ) -> SubmissionDraftOut:
        """Return the existing draft. Re-read it when its fields are still empty and unsaved."""
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if rec is None:
                raise KeyError(draft_id)
            status = rec.status
            file_type = rec.source_file_type
            target_id = rec.target_programme_id
            source_hash = rec.source_hash
            try:
                saved = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
            except (json.JSONDecodeError, ValueError):
                saved = IntakeExtractedData()
        if status != IntakeDraftStatus.PENDING_REVIEW.value or not extraction_needs_reread(saved, file_type):
            current = self.get_draft(draft_id)
            assert current is not None
            return self._mark_reused(current)

        parsed = parse_submission_bytes(raw_bytes, filename=filename or "submission", hint_subject=hint_subject)
        fresh = preserve_edited_fields(saved, parsed.extracted)
        if fresh.model_dump() == saved.model_dump():
            current = self.get_draft(draft_id)
            assert current is not None
            return self._mark_reused(current)

        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if rec is None or rec.status != IntakeDraftStatus.PENDING_REVIEW.value:
                current = self.get_draft(draft_id)
                assert current is not None
                return self._mark_reused(current)
            current_saved = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
            merged = preserve_edited_fields(current_saved, parsed.extracted)
            rec.extracted_json = merged.model_dump_json()
            rec.overall_confidence = parsed.overall_confidence
            sim_id = rec.sim_set_id or ""
            _, loss_files = self._sim_set_metadata(sim_id)
            graph = self.sketch_draft_graph(
                draft_id=rec.draft_id,
                extracted=merged,
                sim_set_id=sim_id,
                loss_files=loss_files,
                target_programme_id=rec.target_programme_id,
            )
            rec.graph_json = graph.model_dump_json()
            rec.updated_at = _utcnow()
            if "Re-read the stored file into this draft." not in merged.warnings:
                merged.warnings.append("Re-read the stored file into this draft.")
                rec.extracted_json = merged.model_dump_json()
            db.commit()
        if file_type in _RAW_DOCUMENT_KINDS:
            self._persist_raw_submission_file(draft_id, filename, raw_bytes)
        if refresh_notes:
            self._refresh_note_drafts(target_id, source_hash)
        updated = self.get_draft(draft_id)
        assert updated is not None
        return updated

    def ingest_file(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        door: IntakeDoor,
        source_ref: str = "",
        target_programme_id: str | None = None,
        hint_subject: str = "",
        attach_sim_set_id: str | None = None,
        dedup_key: str | None = None,
        group_id: str | None = None,
        group_label: str = "",
        match_status: str | None = None,
        match_candidates: list[ProgrammeMatchCandidate] | None = None,
        skip_auto_match: bool = False,
        explicit_programme_id: str | None = None,
        attach_to_programme: bool = False,
        refresh_notes: bool = True,
        gate_held: bool = False,
        num_trials: int | None = None,
        loss_unit: str | None = None,
        event_catalog_id: str | None = None,
        region: str | None = None,
        peril: str | None = None,
        vendor: str | None = None,
        event_rate_bytes: bytes | None = None,
        event_rate_filename: str | None = None,
        folder_bucket: str | None = None,
        contract_stage: str | None = None,
        loss_currency: str | None = None,
    ) -> SubmissionDraftOut:
        """Process one submission file through the unified pipeline and save a PENDING_REVIEW draft.

        `loss_currency` is the currency typed on the upload for a YELT or ELT. Left out, the
        currency is read from the file. When the file does not say either, the loss table is
        recorded as "currency not stated" and is never converted on a guess.

        One file is ingested at a time. ``gate_held`` means the caller already took that
        slot, which is how the drop-in route returns the draft and refreshes notes after.
        ``refresh_notes`` False skips that refresh so the caller can run it in the background.
        """
        from app.services.intake_gate import ingest_lock

        if gate_held:
            return self._ingest_file_holding_gate(
                raw_bytes=raw_bytes,
                filename=filename,
                door=door,
                source_ref=source_ref,
                target_programme_id=target_programme_id,
                hint_subject=hint_subject,
                attach_sim_set_id=attach_sim_set_id,
                dedup_key=dedup_key,
                group_id=group_id,
                group_label=group_label,
                match_status=match_status,
                match_candidates=match_candidates,
                skip_auto_match=skip_auto_match,
                explicit_programme_id=explicit_programme_id,
                attach_to_programme=attach_to_programme,
                refresh_notes=refresh_notes,
                num_trials=num_trials,
                loss_unit=loss_unit,
                event_catalog_id=event_catalog_id,
                region=region,
                peril=peril,
                vendor=vendor,
                event_rate_bytes=event_rate_bytes,
                event_rate_filename=event_rate_filename,
                folder_bucket=folder_bucket,
                contract_stage=contract_stage,
                loss_currency=loss_currency,
            )
        with ingest_lock:
            return self._ingest_file_holding_gate(
                raw_bytes=raw_bytes,
                filename=filename,
                door=door,
                source_ref=source_ref,
                target_programme_id=target_programme_id,
                hint_subject=hint_subject,
                attach_sim_set_id=attach_sim_set_id,
                dedup_key=dedup_key,
                group_id=group_id,
                group_label=group_label,
                match_status=match_status,
                match_candidates=match_candidates,
                skip_auto_match=skip_auto_match,
                explicit_programme_id=explicit_programme_id,
                attach_to_programme=attach_to_programme,
                refresh_notes=refresh_notes,
                num_trials=num_trials,
                loss_unit=loss_unit,
                event_catalog_id=event_catalog_id,
                region=region,
                peril=peril,
                vendor=vendor,
                event_rate_bytes=event_rate_bytes,
                event_rate_filename=event_rate_filename,
                folder_bucket=folder_bucket,
                contract_stage=contract_stage,
                loss_currency=loss_currency,
            )

    def _ingest_file_holding_gate(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        door: IntakeDoor,
        source_ref: str = "",
        target_programme_id: str | None = None,
        hint_subject: str = "",
        attach_sim_set_id: str | None = None,
        dedup_key: str | None = None,
        group_id: str | None = None,
        group_label: str = "",
        match_status: str | None = None,
        match_candidates: list[ProgrammeMatchCandidate] | None = None,
        skip_auto_match: bool = False,
        explicit_programme_id: str | None = None,
        attach_to_programme: bool = False,
        refresh_notes: bool = True,
        num_trials: int | None = None,
        loss_unit: str | None = None,
        event_catalog_id: str | None = None,
        region: str | None = None,
        peril: str | None = None,
        vendor: str | None = None,
        event_rate_bytes: bytes | None = None,
        event_rate_filename: str | None = None,
        folder_bucket: str | None = None,
        contract_stage: str | None = None,
        loss_currency: str | None = None,
    ) -> SubmissionDraftOut:
        """Ingest one file. Caller holds the one-at-a-time slot.

        When `dedup_key` is supplied, the dedup marker and draft are committed in the same
        database transaction; retrying the same key returns the existing draft without
        creating duplicates or changing its group or programme.

        Identical bytes are reused only when they belong to the same `group_id` and the
        explicit programme does not conflict. A different submission, client, or renewal
        year keeps its own draft.
        """
        if door == IntakeDoor.DROP_IN and explicit_programme_id is None:
            explicit_programme_id = target_programme_id

        attach_programme_id = explicit_programme_id if attach_to_programme else None
        if attach_programme_id and self.contract_store.get_contract(attach_programme_id) is None:
            raise KeyError(f"Programme not found: {attach_programme_id}")

        def _present(draft: SubmissionDraftOut) -> SubmissionDraftOut:
            if not attach_programme_id:
                return draft
            return self._mark_file_attached(draft.draft_id, attach_programme_id)

        source_hash = hashlib.sha256(raw_bytes).hexdigest()[:24]
        if dedup_key:
            existing = self._get_draft_by_dedup_key(dedup_key)
            if existing is not None:
                return _present(
                    self._reuse_or_reread(
                        existing.draft_id,
                        raw_bytes=raw_bytes,
                        filename=filename,
                        hint_subject=hint_subject,
                        refresh_notes=refresh_notes,
                    )
                )

        scoped = self._find_scoped_duplicate(
            source_hash=source_hash,
            group_id=group_id,
            explicit_programme_id=explicit_programme_id,
        )
        if scoped is not None:
            self._attach_external_key(
                door=door,
                programme_id=scoped.target_programme_id,
                external_key=dedup_key,
                draft_id=scoped.draft_id,
            )
            return _present(
                self._reuse_or_reread(
                    scoped.draft_id,
                    raw_bytes=raw_bytes,
                    filename=filename,
                    hint_subject=hint_subject,
                    refresh_notes=refresh_notes,
                )
            )

        pending_id = self._find_unreadable_pending(
            source_hash=source_hash,
            door=door,
            target_programme_id=explicit_programme_id if explicit_programme_id is not None else target_programme_id,
            group_id=group_id,
        )
        if pending_id is not None:
            return _present(
                self._reuse_or_reread(
                    pending_id,
                    raw_bytes=raw_bytes,
                    filename=filename,
                    hint_subject=hint_subject,
                    refresh_notes=refresh_notes,
                )
            )
        parsed = parse_submission_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)
        draft_id = f"sub-{uuid.uuid4().hex[:10]}"

        sim_set_id = attach_sim_set_id
        created_sim_id: str | None = None
        loss_files: list[LossFileRecord] = []
        extracted = parsed.extracted
        overall_conf = parsed.overall_confidence

        # YELT / ELT modelling files skip any LLM and go directly through existing SimSetStore ingest
        if event_rate_bytes and parsed.file_kind == IntakeFileKind.YELT:
            from app.services.event_rates import store_event_rate_table

            catalog_for_rates = (event_catalog_id or "").strip()
            if not catalog_for_rates:
                raise ValueError(
                    "An event-rate / event-info table needs a vendor catalogue id. Declare the catalogue on the upload."
                )
            store_event_rate_table(
                catalog_id=catalog_for_rates,
                raw_bytes=event_rate_bytes,
                filename=event_rate_filename or "event_rates.csv",
                vendor=vendor,
            )
        if parsed.file_kind == IntakeFileKind.YELT and parsed.yelt_spec is not None:
            spec = parsed.yelt_spec
            declared_trials = num_trials if num_trials not in (None, 0) else spec.num_trials
            if declared_trials is not None and not (MIN_YELT_TRIALS <= declared_trials <= MAX_YELT_TRIALS):
                raise ValueError(
                    f"YELT num_trials ({declared_trials:,}) must be between {MIN_YELT_TRIALS} and {MAX_YELT_TRIALS:,}."
                )
            sim_detail = self.sim_store.ingest_yelt_bytes(
                raw_bytes=raw_bytes,
                filename=filename,
                name=f"Submission YELT — {Path(filename).stem}",
                event_catalog_id=(event_catalog_id or "").strip() or "SUBMISSION_YELT",
                num_trials=declared_trials,
                currency=loss_currency,
                trial_col=spec.trial_col or "trial_id",
                event_col=spec.event_col or "event_id",
                loss_col=spec.loss_col,
                day_col=spec.day_col,
                region_peril_col=spec.region_peril_col,
                default_region_peril=spec.default_region_peril,
                is_industry_catalog=False,
                lineage=self.lineage,
                region=region,
                peril=peril,
                vendor=vendor,
                loss_unit=loss_unit or spec.loss_unit,
            )
            sim_set_id = sim_detail.sim_set_id
            created_sim_id = sim_set_id
            loss_files = list(sim_detail.loss_files)
            extracted = IntakeExtractedData(
                cedent_name="",
                programme_name=f"Loss Source Upload — {Path(filename).stem}",
                currency=shown_currency(sim_detail.currency),
                region_perils=list(sim_detail.region_perils),
                perils=[p.value for p in _valid_peril_codes([], sim_detail.region_perils)],
                field_confidence={"lossSource": 0.99, "regionPerils": 0.98},
                warnings=list(sim_detail.warnings or []),
                raw_excerpt=f"Ingested YELT '{filename}' ({sim_detail.total_events} events, {sim_detail.num_trials} trials, AAL {sim_detail.expected_annual_loss})",
            )
            overall_conf = 0.98

        elif parsed.file_kind == IntakeFileKind.ELT and parsed.elt_spec is not None:
            spec = parsed.elt_spec
            # The drop-in trial field is the YELT catalogue length. It is not the ELT simulation length.
            resolved_unit = None
            if loss_unit or spec.loss_unit:
                resolved_unit = resolve_loss_unit(
                    declared=loss_unit,
                    header_unit=spec.loss_unit,
                    column_unit=None,
                )
            catalog_id = (event_catalog_id or "").strip()
            if event_rate_bytes:
                from app.services.event_rates import store_event_rate_table

                if not catalog_id:
                    raise ValueError(
                        "An event-rate table needs a vendor catalogue id so the ELT can be paired. "
                        "Declare the catalogue on the upload."
                    )
                store_event_rate_table(
                    catalog_id=catalog_id,
                    raw_bytes=event_rate_bytes,
                    filename=event_rate_filename or "event_rates.csv",
                    vendor=vendor,
                )
            if spec.needs_rate_table and not catalog_id:
                raise ValueError(
                    "This ELT has no Rate column. Declare the vendor catalogue id and upload the "
                    "matching event-rate table. Rates are not invented."
                )
            if not catalog_id:
                # Unrelated drop-in ELTs must not share one occurrence set.
                catalog_id = f"SUBMISSION_ELT_{uuid.uuid4().hex[:10]}"
            # Typed on the upload first, then what the file carries. A clash is refused.
            elt_currency, _ = resolve_loss_file_currency(loss_currency, spec.currency, what=f"'{filename}'")
            sim_detail = self.sim_store.ingest_elt(
                EltIngestRequest(
                    name=f"Submission ELT — {Path(filename).stem}",
                    event_catalog_id=catalog_id,
                    num_trials=spec.num_trials,
                    currency=elt_currency if is_stated_currency(elt_currency) else None,
                    rows=spec.rows,
                    loss_unit=resolved_unit,
                    region=region,
                    peril=peril,
                    vendor=vendor,
                ),
                self.lineage,
            )
            sim_set_id = sim_detail.sim_set_id
            created_sim_id = sim_set_id
            loss_files = list(sim_detail.loss_files)
            extracted = IntakeExtractedData(
                cedent_name="",
                programme_name=f"ELT Loss Source — {Path(filename).stem}",
                currency=shown_currency(sim_detail.currency),
                region_perils=list(sim_detail.region_perils),
                perils=[p.value for p in _valid_peril_codes([], sim_detail.region_perils)],
                field_confidence={"lossSource": 0.97, "regionPerils": 0.96},
                warnings=list(sim_detail.warnings or []),
                raw_excerpt=f"Ingested ELT '{filename}' ({len(spec.rows)} ELT events -> {sim_detail.total_events} simulated events, AAL {sim_detail.expected_annual_loss})",
            )
            overall_conf = 0.96

        # Resolve target programme. Callers that already decided (email message, watched folder)
        # pass match_status so a second pass cannot route one file onto a different programme.
        try:
            caller_target = target_programme_id
            matched_contract: ContractFull | None = None
            stored_candidates = list(match_candidates or [])
            if match_status is None:
                if caller_target:
                    match_status = IntakeMatchStatus.EXPLICIT.value
                    stored_candidates = []
                elif skip_auto_match:
                    match_status = IntakeMatchStatus.UNMATCHED.value
                    stored_candidates = []
                elif door in (IntakeDoor.EMAIL, IntakeDoor.DROP_IN):
                    decision = self.decide_programme_match(
                        hint_subject,
                        filename,
                        extracted.cedent_name,
                        extracted.programme_name,
                    )
                    match_status = decision.status
                    stored_candidates = decision.candidates if decision.status == IntakeMatchStatus.AMBIGUOUS.value else []
                    if decision.status == IntakeMatchStatus.MATCHED.value and decision.programme_id:
                        target_programme_id = decision.programme_id
                else:
                    match_status = IntakeMatchStatus.UNMATCHED.value
                    stored_candidates = []
            elif match_status != IntakeMatchStatus.AMBIGUOUS.value:
                stored_candidates = []

            if target_programme_id:
                matched_contract = self.contract_store.get_contract(target_programme_id)

            if matched_contract and not extracted.cedent_name:
                extracted.cedent_name = matched_contract.cedent_name
            if matched_contract and (parsed.file_kind in (IntakeFileKind.YELT, IntakeFileKind.ELT)):
                extracted.programme_name = matched_contract.programme_name
                extracted.inception_date = matched_contract.inception_date
                extracted.expiry_date = matched_contract.expiry_date
                extracted.treaty_year = matched_contract.treaty_year
                extracted.renewal_period = matched_contract.renewal_period
            elif not extracted.cedent_name:
                extracted.cedent_name = f"{Path(filename).stem.replace('_', ' ').title()} Cedent (Draft)"

            # A slip with no loss file does not inherit the house catalogue.
            # A matched programme keeps the loss file already stored on it.
            if not sim_set_id:
                sim_set_id = (matched_contract.sim_set_id if matched_contract else "") or ""
            if not loss_files:
                _, loss_files = self._sim_set_metadata(sim_set_id)

            available_rps = {lf.region_peril for lf in loss_files}
            missing_rps = [rp for rp in extracted.region_perils if available_rps and rp not in available_rps]
            if missing_rps:
                extracted.warnings.append(
                    f"Region/peril key(s) {', '.join(missing_rps)} are not in loss source '{sim_set_id}' "
                    f"(available: {', '.join(sorted(available_rps))})."
                )

            graph = self.sketch_draft_graph(
                draft_id=draft_id,
                extracted=extracted,
                sim_set_id=sim_set_id,
                loss_files=loss_files,
                target_programme_id=target_programme_id,
            )

            norm_bucket = normalize_folder_bucket(folder_bucket)
            norm_stage = normalize_contract_stage(contract_stage)
            stage_source: str | None = None
            if norm_bucket == "LEGAL_CONTRACT":
                if norm_stage is not None:
                    stage_source = "MANUAL"
                else:
                    norm_stage, stage_source = classify_contract_stage(filename, extracted.raw_excerpt)
            else:
                norm_stage = None
                stage_source = None

            stored_rel_path = write_programme_bucket_file(
                contract=matched_contract,
                folder_bucket=norm_bucket,
                contract_stage=norm_stage,
                filename=filename,
                raw_bytes=raw_bytes,
                draft_id=draft_id,
            )
            extracted.folder_bucket = norm_bucket
            extracted.contract_stage = norm_stage
            extracted.contract_stage_source = stage_source
            extracted.stored_rel_path = stored_rel_path

            resolved_group = group_id or f"grp-drop-{draft_id}"
            rec = SubmissionDraftRecord(
                draft_id=draft_id,
                door=door.value,
                status=IntakeDraftStatus.PENDING_REVIEW.value,
                target_programme_id=target_programme_id,
                confirmed_programme_id=None,
                source_filename=filename,
                source_file_type=parsed.file_kind.value,
                source_ref=source_ref or filename,
                source_hash=source_hash,
                group_id=resolved_group,
                group_label=(group_label or filename)[:300],
                match_status=match_status or "",
                match_candidates_json=json.dumps([item.model_dump() for item in stored_candidates]),
                sim_set_id=sim_set_id,
                overall_confidence=overall_conf,
                extracted_json=extracted.model_dump_json(),
                graph_json=graph.model_dump_json(),
            )
        except Exception:
            if created_sim_id:
                self.sim_store.discard_sim_set(created_sim_id)
            raise
        try:
            with get_session() as db:
                try:
                    db.add(rec)
                    if dedup_key:
                        db.add(
                            WatchedIngestionRecord(
                                door=door.value,
                                programme_id=target_programme_id,
                                external_key=dedup_key,
                                draft_id=draft_id,
                            )
                        )
                    db.commit()
                    db.refresh(rec)
                except IntegrityError:
                    db.rollback()
                    if created_sim_id:
                        self.sim_store.discard_sim_set(created_sim_id)
                        created_sim_id = None
                    if dedup_key:
                        existing = self._get_draft_by_dedup_key(dedup_key)
                        if existing is not None:
                            sized = self._apply_group_sizes([existing])[0]
                            return _present(self._mark_reused(sized))
                    raise
                except Exception:
                    db.rollback()
                    raise
        except Exception:
            if created_sim_id:
                self.sim_store.discard_sim_set(created_sim_id)
            raise

        # Persist raw document bytes for non-YELT/ELT submissions so downstream hooks
        # (e.g. per-client claims extraction) can re-parse the original Excel/PDF/text file.
        if parsed.file_kind.value in _RAW_DOCUMENT_KINDS:
            self._persist_raw_submission_file(draft_id, filename, raw_bytes)

        if refresh_notes:
            self._refresh_note_drafts(target_programme_id, source_hash)
        gc.collect()
        return _present(self._apply_group_sizes([self._record_to_out(rec)])[0])

    def _mark_file_attached(self, draft_id: str, programme_id: str) -> SubmissionDraftOut:
        """File the draft on the programme without copying placeholder fields onto it.

        Dropping a file inside a programme stores and reads it. It does not add layers,
        change the loss source, or overwrite cedent, dates, or region.
        """
        now = _utcnow()
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if rec is None:
                raise KeyError(draft_id)
            if rec.status == IntakeDraftStatus.DISCARDED.value:
                raise ValueError(f"Draft '{draft_id}' was discarded and was not attached.")
            owned_here = not rec.target_programme_id or rec.target_programme_id == programme_id
            if owned_here and (
                rec.status != IntakeDraftStatus.CONFIRMED.value or rec.confirmed_programme_id != programme_id
            ):
                rec.status = IntakeDraftStatus.CONFIRMED.value
                rec.confirmed_programme_id = programme_id
                rec.target_programme_id = rec.target_programme_id or programme_id
                rec.decided_at = rec.decided_at or now
                rec.updated_at = now
                db.commit()
        attached = self.get_draft(draft_id)
        assert attached is not None
        return attached

    def reread_draft(self, draft_id: str) -> SubmissionDraftOut:
        """Read a stored PDF, spreadsheet, or text file again and refresh notes if the reading changes.

        Reviewer edits on the extraction are kept. Modelling files are left as stored.
        Location rows are not read.
        """
        from app.services.intake_parsers import parse_submission_bytes, preserve_edited_fields

        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if rec is None:
                raise KeyError(draft_id)
            if rec.status == IntakeDraftStatus.DISCARDED.value:
                raise ValueError(f"Draft '{draft_id}' was discarded and cannot be read again.")
            if rec.source_file_type in (IntakeFileKind.YELT.value, IntakeFileKind.ELT.value):
                raise ValueError("Modelling files are stored as a loss source and are not re-read as pictures.")
            filename = rec.source_filename or "submission"
            file_type = rec.source_file_type
            target_id = rec.confirmed_programme_id or rec.target_programme_id
            source_hash = rec.source_hash
        path = self._find_raw_submission_file(draft_id, filename)
        if path is None:
            raise FileNotFoundError("The stored file is no longer available to read again.")
        parsed = parse_submission_bytes(path.read_bytes(), filename=filename)
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if rec is None or rec.status == IntakeDraftStatus.DISCARDED.value:
                raise KeyError(draft_id)
            current_saved = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
            merged = preserve_edited_fields(current_saved, parsed.extracted)
            if "Re-read the stored file into this draft." not in merged.warnings:
                merged.warnings.append("Re-read the stored file into this draft.")
            rec.extracted_json = merged.model_dump_json()
            rec.overall_confidence = parsed.overall_confidence
            sim_id = rec.sim_set_id or ""
            _, loss_files = self._sim_set_metadata(sim_id)
            graph = self.sketch_draft_graph(
                draft_id=rec.draft_id,
                extracted=merged,
                sim_set_id=sim_id,
                loss_files=loss_files,
                target_programme_id=rec.target_programme_id,
            )
            rec.graph_json = graph.model_dump_json()
            rec.updated_at = _utcnow()
            db.commit()
        if file_type in _RAW_DOCUMENT_KINDS:
            self._refresh_note_drafts(target_id, source_hash)
        updated = self.get_draft(draft_id)
        assert updated is not None
        return updated

    def _refresh_note_drafts(self, programme_id: str | None, source_hash: str) -> None:
        """Refresh note sections after a new file is stored. A failure does not undo the file."""
        if not programme_id or not source_hash:
            return
        try:
            from app.services.kraken_ask import refresh_notes_for_new_file

            refresh_notes_for_new_file(programme_id, source_hash, self.contract_store)
        except Exception as exc:
            from app.services.kraken_ask import log_draft_error

            log_draft_error(programme_id, "submission", exc, trigger="FILES")

    # ─────────────────────────── Door 2: Email ───────────────────────────

    def get_email_status(self) -> EmailDoorStatus:
        inbox_address = os.getenv("ROARING_LION_SUBMISSIONS_EMAIL", "").strip() or None
        host = os.getenv("ROARING_LION_EMAIL_IMAP_HOST", "").strip()
        user = os.getenv("ROARING_LION_EMAIL_USERNAME", "").strip()
        password = os.getenv("ROARING_LION_EMAIL_PASSWORD", "").strip()
        connected = bool(host and user and password)
        if connected:
            return EmailDoorStatus(
                connected=True,
                inbox_address=inbox_address or user,
                provider="IMAP",
                message=f"Connected to {inbox_address or user} via IMAP ({host}).",
            )
        return EmailDoorStatus(
            connected=False,
            inbox_address=inbox_address,
            provider="NONE",
            message=(
                f"Submissions inbox ({inbox_address}) is not connected — IMAP credentials not configured."
                if inbox_address
                else "Submissions email inbox is not connected. Configure ROARING_LION_SUBMISSIONS_EMAIL and IMAP credentials, or test with fixture messages."
            ),
        )

    def _existing_email_attachment_drafts(self, message_id: str | None) -> list[SubmissionDraftRecord]:
        if not message_id:
            return []
        prefix = f"email:{message_id}:att:"
        escaped_prefix = f"email:{_escape_like(message_id)}:att:%"
        with get_session() as db:
            watch_rows = (
                db.query(WatchedIngestionRecord)
                .filter(WatchedIngestionRecord.external_key.like(escaped_prefix, escape="\\"))
                .all()
            )
            draft_ids = [w.draft_id for w in watch_rows if w.external_key.startswith(prefix)]
            if not draft_ids:
                return []
            return (
                db.query(SubmissionDraftRecord)
                .filter(SubmissionDraftRecord.draft_id.in_(draft_ids))
                .all()
            )

    def _record_quarantined_email_item(self, external_key: str, programme_id: str | None = None) -> None:
        with get_session() as db:
            try:
                db.add(
                    WatchedIngestionRecord(
                        door=IntakeDoor.EMAIL.value,
                        programme_id=programme_id,
                        external_key=external_key,
                        draft_id="QUARANTINED",
                    )
                )
                db.commit()
            except IntegrityError:
                db.rollback()

    def _ingest_email_parts(
        self,
        *,
        message_id: str | None,
        sender: str,
        subject: str,
        body_text: str,
        raw_attachments: list[tuple[int, str, bytes]],
        rejected_attachments: list[str] | None = None,
        has_existing_attachments: bool = False,
        quarantine_bad_attachments: bool = False,
    ) -> list[SubmissionDraftOut]:
        """Ingest decoded email attachments (or body text) through the unified pipeline."""
        group_id = self._email_group_id(message_id)
        group_label = (subject or "")[:300]
        extracted_names: list[str] = []
        for _idx, fname, raw in raw_attachments:
            extracted_names.append(fname)
            try:
                parsed_hint = parse_submission_bytes(raw, filename=fname, hint_subject=f"{subject}\n{body_text}")
            except Exception:
                continue
            if parsed_hint.extracted.cedent_name:
                extracted_names.append(parsed_hint.extracted.cedent_name)
            if parsed_hint.extracted.programme_name:
                extracted_names.append(parsed_hint.extracted.programme_name)
        if not raw_attachments:
            extracted_names.append(body_text)
        decision = self.decide_programme_match(subject, body_text, *extracted_names)
        target_prog_id = decision.programme_id if decision.status == IntakeMatchStatus.MATCHED.value else None
        email_match = {
            "group_id": group_id,
            "group_label": group_label,
            "match_status": decision.status,
            "match_candidates": decision.candidates if decision.status == IntakeMatchStatus.AMBIGUOUS.value else [],
            "skip_auto_match": True,
        }
        source_ref = f"Email from {sender}: {subject}"

        drafts: list[SubmissionDraftOut] = []
        quarantined_notes: list[str] = []

        if raw_attachments:
            # First ingest any modelling attachments so their sim_set_id can attach to sibling PDF/Excel drafts.
            # Also inspect already-stored sibling drafts from earlier polls of the same message_id.
            modelling_exts = {".csv", ".parquet"}
            existing_siblings = self._existing_email_attachment_drafts(message_id)
            attached_sim_id: str | None = next(
                (
                    s.sim_set_id
                    for s in existing_siblings
                    if s.source_file_type in (IntakeFileKind.YELT.value, IntakeFileKind.ELT.value) and s.sim_set_id
                ),
                None,
            )
            doc_items: list[tuple[int, str, bytes]] = []
            modelling_drafts: list[SubmissionDraftOut] = []

            for idx, fname, raw in raw_attachments:
                ext = Path(fname).suffix.lower()
                item_key = f"email:{message_id}:att:{idx}:{fname}" if message_id else None
                if ext in modelling_exts:
                    try:
                        d = self.ingest_file(
                            raw_bytes=raw,
                            filename=fname,
                            door=IntakeDoor.EMAIL,
                            source_ref=source_ref,
                            target_programme_id=target_prog_id,
                            hint_subject=f"{subject}\n{body_text}",
                            dedup_key=item_key,
                            **email_match,
                        )
                    except Exception as exc:
                        if quarantine_bad_attachments and _is_deterministic_content_error(exc):
                            logger.warning("Quarantining invalid email attachment '%s': %s", fname, exc)
                            q_key = item_key or f"email:quarantine:{message_id or 'anon'}:{idx}:{fname}"
                            self._record_quarantined_email_item(q_key, target_prog_id)
                            quarantined_notes.append(f"{fname} ({exc})")
                            continue
                        raise
                    if d.sim_set_id:
                        attached_sim_id = d.sim_set_id
                    modelling_drafts.append(d)
                else:
                    doc_items.append((idx, fname, raw))

            # Reverse cross-poll link: if a slip landed on an earlier poll and its YELT/ELT arrived now,
            # attach the new sim_set_id and re-sketch the earlier pending slip draft's graph.
            # Re-check rec.status inside the DB transaction so a concurrently confirmed/discarded draft is never overwritten.
            if attached_sim_id and existing_siblings:
                _, loss_files = self._sim_set_metadata(attached_sim_id)
                with get_session() as db:
                    for sib in existing_siblings:
                        if sib.source_file_type in (IntakeFileKind.YELT.value, IntakeFileKind.ELT.value):
                            continue
                        rec = db.get(SubmissionDraftRecord, sib.draft_id)
                        if (
                            rec is not None
                            and rec.status == IntakeDraftStatus.PENDING_REVIEW.value
                            and rec.sim_set_id != attached_sim_id
                        ):
                            ext_data = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
                            rec.sim_set_id = attached_sim_id
                            graph = self.sketch_draft_graph(
                                draft_id=rec.draft_id,
                                extracted=ext_data,
                                sim_set_id=attached_sim_id,
                                loss_files=loss_files,
                                target_programme_id=rec.target_programme_id,
                            )
                            rec.graph_json = graph.model_dump_json()
                            rec.updated_at = _utcnow()
                    db.commit()

            for idx, fname, raw in doc_items:
                item_key = f"email:{message_id}:att:{idx}:{fname}" if message_id else None
                try:
                    d = self.ingest_file(
                        raw_bytes=raw,
                        filename=fname,
                        door=IntakeDoor.EMAIL,
                        source_ref=source_ref,
                        target_programme_id=target_prog_id,
                        hint_subject=f"{subject}\n{body_text}",
                        attach_sim_set_id=attached_sim_id,
                        dedup_key=item_key,
                        **email_match,
                    )
                except Exception as exc:
                    if quarantine_bad_attachments and _is_deterministic_content_error(exc):
                        logger.warning("Quarantining invalid email attachment '%s': %s", fname, exc)
                        q_key = item_key or f"email:quarantine:{message_id or 'anon'}:{idx}:{fname}"
                        self._record_quarantined_email_item(q_key, target_prog_id)
                        quarantined_notes.append(f"{fname} ({exc})")
                        continue
                    raise
                drafts.append(d)

            if not doc_items:
                drafts.extend(modelling_drafts)
            else:
                drafts = modelling_drafts + drafts
        elif not has_existing_attachments:
            effective_body = body_text or subject
            if rejected_attachments:
                effective_body = (
                    f"{effective_body}\nRejected oversized attachment(s): {', '.join(rejected_attachments)}"
                ).strip()
            raw_body = effective_body.encode("utf-8")
            body_key = f"email:{message_id}:body" if message_id else None
            d = self.ingest_file(
                raw_bytes=raw_body,
                filename="email_body.txt",
                door=IntakeDoor.EMAIL,
                source_ref=source_ref,
                target_programme_id=target_prog_id,
                hint_subject=subject,
                dedup_key=body_key,
                **email_match,
            )
            drafts.append(d)

        extra_warnings: list[str] = []
        if rejected_attachments:
            extra_warnings.append(
                f"Skipped attachment(s): {', '.join(rejected_attachments)}"
            )
        if quarantined_notes:
            extra_warnings.append(
                f"Quarantined invalid attachment(s): {'; '.join(quarantined_notes)}"
            )
        reused_flags = [d.reused_existing for d in drafts]
        if extra_warnings and drafts:
            with get_session() as db:
                seen_ids: set[str] = set()
                for d in drafts:
                    if d.draft_id in seen_ids:
                        continue
                    seen_ids.add(d.draft_id)
                    rec = db.get(SubmissionDraftRecord, d.draft_id)
                    if rec:
                        ext_data = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
                        changed = False
                        for note in extra_warnings:
                            if note not in ext_data.warnings:
                                ext_data.warnings.append(note)
                                changed = True
                        if changed:
                            rec.extracted_json = ext_data.model_dump_json()
                db.commit()
            reloaded: list[SubmissionDraftOut] = []
            for draft, reused in zip(drafts, reused_flags):
                fresh = self.get_draft(draft.draft_id) or draft
                if reused:
                    fresh = fresh.model_copy(update={"reused_existing": True})
                reloaded.append(fresh)
            drafts = reloaded

        return self._apply_group_sizes(drafts)

    def ingest_email_message(self, msg: EmailMessageInput) -> list[SubmissionDraftOut]:
        """Process one email message (live or fixture): match programme and file drafts.

        Validates attachment count before decoding. A submission file is not rejected for size.
        Each attachment/body draft commits its dedup key in the same transaction as the draft
        so retries return existing draft(s) without duplicates.
        """
        if len(msg.attachments) > MAX_EMAIL_ATTACHMENTS:
            raise PayloadTooLargeError(
                f"Email contains {len(msg.attachments)} attachments, exceeding the {MAX_EMAIL_ATTACHMENTS}-attachment limit."
            )

        raw_attachments: list[tuple[int, str, bytes]] = []

        for idx, att in enumerate(msg.attachments):
            compact = "".join(att.content_base64.split())
            raw = base64.b64decode(compact, validate=True)
            raw_attachments.append((idx, att.filename, raw))

        return self._ingest_email_parts(
            message_id=msg.message_id,
            sender=msg.sender,
            subject=msg.subject,
            body_text=msg.body_text,
            raw_attachments=raw_attachments,
        )

    @as_system("Email intake")
    def poll_email_inbox(
        self,
        max_messages: int = 20,
        on_message: Callable[..., None] | None = None,
    ) -> EmailPollResult:
        """Poll configured IMAP inbox if credentials exist; otherwise report disconnected cleanly.

        Uses verified TLS (`ssl.create_default_context()`), fetches with `BODY.PEEK[]` so
        `\\Seen` is not set prematurely, and marks `\\Seen` only after ingest succeeds.
        A submission file is not skipped for size. Transient parse/ingest errors leave the
        message `UNSEEN` for retry on the next poll.
        """
        status = self.get_email_status()
        if not status.connected:
            return EmailPollResult(
                connected=False,
                inbox_address=status.inbox_address,
                processed_count=0,
                skipped_count=0,
                drafts=[],
            )

        host = os.getenv("ROARING_LION_EMAIL_IMAP_HOST", "").strip()
        port = int(os.getenv("ROARING_LION_EMAIL_IMAP_PORT", "993"))
        user = os.getenv("ROARING_LION_EMAIL_USERNAME", "").strip()
        password = os.getenv("ROARING_LION_EMAIL_PASSWORD", "").strip()

        drafts: list[SubmissionDraftOut] = []
        processed = 0
        skipped = 0
        ssl_ctx = ssl.create_default_context()

        with imaplib.IMAP4_SSL(host, port, ssl_context=ssl_ctx) as imap:
            imap.login(user, password)
            imap.select("INBOX")
            _, msg_nums = imap.search(None, "UNSEEN")
            ids = (msg_nums[0].split() if msg_nums and msg_nums[0] else [])[:max_messages]
            for num in ids:
                try:
                    # Check RFC822.SIZE before downloading the full message body.
                    # A message above the full-fetch threshold uses BODYSTRUCTURE and
                    # per-part BODY.PEEK. Parts are ingested whatever their size.
                    # A missing size never falls back to BODY.PEEK[].
                    _, size_data = imap.fetch(num, "(RFC822.SIZE)")
                    msg_size = _parse_rfc822_size(size_data)
                    max_single_fetch = _max_imap_message_bytes()

                    body_parts: list[str] = []
                    raw_attachments: list[tuple[int, str, bytes]] = []
                    rejected_attachments: list[str] = []
                    has_deferred_in_limit = False
                    already_stored_attachments = 0
                    att_idx = 0

                    # A missing size, or a message above the full-fetch threshold, uses
                    # BODYSTRUCTURE and per-part fetch. A part is not skipped for size.
                    if msg_size is None or msg_size > max_single_fetch:
                        _, hdr_data = imap.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT)])")
                        hdr_bytes = _extract_fetch_payload(hdr_data)
                        parsed_hdrs = email.message_from_bytes(hdr_bytes or b"")
                        msg_id = str(parsed_hdrs.get("Message-ID") or num.decode("utf-8", errors="ignore"))
                        sender = str(parsed_hdrs.get("From") or "unknown")
                        subject = str(parsed_hdrs.get("Subject") or "(No Subject)")

                        _, bs_data = imap.fetch(num, "(BODYSTRUCTURE)")
                        parts = _parse_imap_bodystructure(bs_data)
                        if not parts:
                            logger.warning(
                                "Skipping IMAP message %s: BODYSTRUCTURE unavailable; marking \\Seen",
                                num,
                            )
                            imap.store(num, "+FLAGS", "\\Seen")
                            skipped += 1
                            continue

                        msg_prefix = f"email:{msg_id}:"
                        escaped_msg_prefix = f"email:{_escape_like(msg_id)}:%"
                        with get_session() as db:
                            already_ingested_keys = {
                                r.external_key
                                for r in db.query(WatchedIngestionRecord.external_key)
                                .filter(WatchedIngestionRecord.external_key.like(escaped_msg_prefix, escape="\\"))
                                .all()
                                if r.external_key.startswith(msg_prefix)
                            }

                        for bp in parts:
                            # Match the walk() rule: only named parts or disposition="attachment" are files.
                            # Unnamed text/html alternatives and unnamed inline parts are never ingested as drafts.
                            is_att = bool(bp.filename) or bp.disposition == "attachment"
                            if not is_att:
                                if bp.media_type == "text/plain" and bp.size_octets <= 256 * 1024:
                                    _, part_data = imap.fetch(num, f"(BODY.PEEK[{bp.section}])")
                                    raw_p = _extract_fetch_payload(part_data)
                                    if raw_p:
                                        decoded_p = _decode_imap_part_bytes(raw_p, bp.encoding)
                                        body_parts.append(decoded_p.decode("utf-8", errors="replace"))
                                continue

                            safe_name = bp.filename or f"attachment_{att_idx}.bin"
                            item_key = f"email:{msg_id}:att:{att_idx}:{safe_name}"
                            if item_key in already_ingested_keys:
                                already_stored_attachments += 1
                                att_idx += 1
                                continue

                            if len(raw_attachments) >= MAX_EMAIL_ATTACHMENTS:
                                has_deferred_in_limit = True
                                att_idx += 1
                                continue

                            _, part_data = imap.fetch(num, f"(BODY.PEEK[{bp.section}])")
                            raw_p = _extract_fetch_payload(part_data)
                            if raw_p is None:
                                att_idx += 1
                                continue
                            payload = _decode_imap_part_bytes(raw_p, bp.encoding)
                            raw_attachments.append((att_idx, safe_name, payload))
                            att_idx += 1
                    else:
                        _, data = imap.fetch(num, "(BODY.PEEK[])")
                        if not data or not isinstance(data[0], tuple):
                            skipped += 1
                            continue
                        parsed_mail = email.message_from_bytes(data[0][1])
                        msg_id = str(parsed_mail.get("Message-ID") or num.decode("utf-8", errors="ignore"))
                        sender = str(parsed_mail.get("From") or "unknown")
                        subject = str(parsed_mail.get("Subject") or "(No Subject)")

                        msg_prefix = f"email:{msg_id}:"
                        escaped_msg_prefix = f"email:{_escape_like(msg_id)}:%"
                        with get_session() as db:
                            already_ingested_keys = {
                                r.external_key
                                for r in db.query(WatchedIngestionRecord.external_key)
                                .filter(WatchedIngestionRecord.external_key.like(escaped_msg_prefix, escape="\\"))
                                .all()
                                if r.external_key.startswith(msg_prefix)
                            }

                        for part in parsed_mail.walk():
                            disp = str(part.get("Content-Disposition") or "")
                            fname = part.get_filename()
                            if fname or "attachment" in disp.lower():
                                safe_name = fname or f"attachment_{att_idx}.bin"
                                item_key = f"email:{msg_id}:att:{att_idx}:{safe_name}"
                                if item_key in already_ingested_keys:
                                    already_stored_attachments += 1
                                    att_idx += 1
                                    continue
                                payload = part.get_payload(decode=True)
                                if payload is None:
                                    att_idx += 1
                                    continue
                                # Attachment count defers the rest of this poll. Size does not.
                                if len(raw_attachments) >= MAX_EMAIL_ATTACHMENTS:
                                    has_deferred_in_limit = True
                                    att_idx += 1
                                    continue
                                raw_attachments.append((att_idx, safe_name, payload))
                                att_idx += 1
                            elif part.get_content_type() == "text/plain":
                                payload = part.get_payload(decode=True)
                                if payload:
                                    body_parts.append(payload.decode("utf-8", errors="replace"))

                    if not raw_attachments and already_stored_attachments > 0:
                        # All attachments on this message are already stored (or deferred); never create a body draft.
                        created = []
                    elif not raw_attachments and f"email:{msg_id}:body" in already_ingested_keys:
                        created = []
                    else:
                        body_text = "\n".join(body_parts)
                        created = self._ingest_email_parts(
                            message_id=msg_id,
                            sender=sender,
                            subject=subject,
                            body_text=body_text,
                            raw_attachments=raw_attachments,
                            rejected_attachments=rejected_attachments,
                            has_existing_attachments=already_stored_attachments > 0,
                            quarantine_bad_attachments=True,
                        )
                        if on_message is not None and created:
                            try:
                                on_message(
                                    message_id=msg_id,
                                    subject=subject,
                                    body_text=body_text,
                                    attachments=[(name, payload) for _idx, name, payload in raw_attachments],
                                    drafts=created,
                                )
                            except Exception:
                                logger.exception("Email message hook failed")
                except Exception as exc:
                    if _is_deterministic_content_error(exc):
                        # Quarantine deterministically invalid content (corrupt file, YELT/ELT cap, bad base64, etc.)
                        # and mark \Seen so it cannot stall the UNSEEN prefix on subsequent polls.
                        num_str = num.decode("utf-8", errors="ignore") if isinstance(num, (bytes, bytearray)) else str(num)
                        q_key = f"email:quarantine:{locals().get('msg_id') or num_str}"
                        logger.warning(
                            "Quarantining deterministically invalid IMAP message %s (%s: %s); marking \\Seen",
                            num,
                            type(exc).__name__,
                            exc,
                        )
                        with get_session() as db:
                            try:
                                db.add(
                                    WatchedIngestionRecord(
                                        door=IntakeDoor.EMAIL.value,
                                        programme_id=None,
                                        external_key=q_key,
                                        draft_id="QUARANTINED",
                                    )
                                )
                                db.commit()
                            except IntegrityError:
                                db.rollback()
                        imap.store(num, "+FLAGS", "\\Seen")
                        skipped += 1
                        continue
                    # Transient connection/I/O/DB failure: leave UNSEEN so the next poll retries it.
                    logger.warning("Transient failure ingesting IMAP message %s; leaving UNSEEN for retry: %s", num, exc)
                    skipped += 1
                    continue

                # Only mark \Seen when every in-limit attachment has been stored (no deferred files left).
                if not has_deferred_in_limit:
                    imap.store(num, "+FLAGS", "\\Seen")
                if created:
                    processed += 1
                    drafts.extend(created)
                else:
                    skipped += 1

        return EmailPollResult(
            connected=True,
            inbox_address=status.inbox_address,
            processed_count=processed,
            skipped_count=skipped,
            drafts=drafts,
        )

    # ─────────────────────────── Door 3: Watched Folder ───────────────────────────

    def set_programme_watched_folder(self, programme_id: str, watched_folder: str | None) -> ContractFull:
        prog = self.contract_store.get_contract(programme_id)
        if not prog:
            raise KeyError(f"Programme not found: {programme_id}")
        cleaned: str | None = None
        if watched_folder and watched_folder.strip():
            cleaned, resolved = resolve_safe_watched_folder(watched_folder)
            resolved.mkdir(parents=True, exist_ok=True)
        updated = self.contract_store.update_contract(programme_id, ContractUpdate(watched_folder=cleaned))
        if not updated:
            raise KeyError(f"Programme not found: {programme_id}")
        if self.on_cms_mutated:
            self.on_cms_mutated()
        return updated

    def get_folder_status(self) -> FolderDoorStatus:
        root = get_submissions_folder_root()
        contracts = self.contract_store.list_contracts()
        with get_session() as db:
            ingested_keys = {
                r.external_key
                for r in db.query(WatchedIngestionRecord.external_key)
                .filter(WatchedIngestionRecord.door == IntakeDoor.FOLDER.value)
                .all()
            }

        watched: list[WatchedProgrammeFolder] = []
        for c in contracts:
            if not c.watched_folder:
                continue
            try:
                cleaned, resolved = resolve_safe_watched_folder(c.watched_folder)
            except ValueError:
                continue
            exists = resolved.is_dir()
            pending = 0
            if exists:
                for p in sorted(resolved.iterdir()):
                    if p.name.startswith(".") or p.suffix.lower() not in SUPPORTED_INTAKE_EXTS:
                        continue
                    st = _safe_lstat_regular_in_root(p, root)
                    if st is None:
                        continue
                    key = f"folder:{c.programme_id}:{p.name}:{st.st_mtime_ns}:{st.st_size}"
                    if key not in ingested_keys:
                        pending += 1
            watched.append(
                WatchedProgrammeFolder(
                    programme_id=c.programme_id,
                    cedent_name=c.cedent_name,
                    programme_name=c.programme_name,
                    watched_folder=cleaned,
                    resolved_exists=exists,
                    pending_files=pending,
                )
            )
        return FolderDoorStatus(root_dir=str(root), exists=root.is_dir(), watched_programmes=watched)

    @as_system("Folder intake")
    def scan_watched_folders(self, programme_id: str | None = None) -> FolderScanResult:
        """Scan configured programme watched folders and create drafts for new files."""
        root = get_submissions_folder_root()
        contracts = self.contract_store.list_contracts()
        if programme_id:
            contracts = [c for c in contracts if c.programme_id == programme_id]

        with get_session() as db:
            ingested_keys = {
                r.external_key
                for r in db.query(WatchedIngestionRecord.external_key)
                .filter(WatchedIngestionRecord.door == IntakeDoor.FOLDER.value)
                .all()
            }

        scanned = 0
        picked_up = 0
        skipped = 0
        drafts: list[SubmissionDraftOut] = []
        scan_token = uuid.uuid4().hex[:12]

        for c in contracts:
            if not c.watched_folder:
                continue
            try:
                cleaned, resolved = resolve_safe_watched_folder(c.watched_folder)
            except ValueError:
                continue
            if not resolved.is_dir():
                continue
            scanned += 1
            group_id = (
                "grp-folder-"
                + hashlib.sha256(f"{c.programme_id}:{scan_token}".encode()).hexdigest()[:16]
            )
            for p in sorted(resolved.iterdir()):
                if p.name.startswith(".") or p.suffix.lower() not in SUPPORTED_INTAKE_EXTS:
                    continue
                st = _safe_lstat_regular_in_root(p, root)
                if st is None:
                    skipped += 1
                    continue
                ext_key = f"folder:{c.programme_id}:{p.name}:{st.st_mtime_ns}:{st.st_size}"
                if ext_key in ingested_keys:
                    skipped += 1
                    continue
                read_res = _read_regular_file_nofollow(p, root, None)
                if read_res is None:
                    skipped += 1
                    continue
                raw, _ = read_res
                draft = self.ingest_file(
                    raw_bytes=raw,
                    filename=p.name,
                    door=IntakeDoor.FOLDER,
                    source_ref=f"{cleaned}/{p.name}",
                    target_programme_id=c.programme_id,
                    dedup_key=ext_key,
                    group_id=group_id,
                    group_label=cleaned[:300],
                    match_status=IntakeMatchStatus.EXPLICIT.value,
                    skip_auto_match=True,
                    explicit_programme_id=c.programme_id,
                )
                ingested_keys.add(ext_key)
                picked_up += 1
                drafts.append(draft)

        return FolderScanResult(
            root_dir=str(root),
            scanned_programmes=scanned,
            picked_up_count=picked_up,
            skipped_count=skipped,
            drafts=self._apply_group_sizes(drafts),
        )

    # ─────────────────────────── Review, Confirm, Discard ───────────────────────────

    def get_status(self) -> IntakeStatusResponse:
        with get_session() as db:
            pending_count = (
                db.query(SubmissionDraftRecord)
                .filter(SubmissionDraftRecord.status == IntakeDraftStatus.PENDING_REVIEW.value)
                .count()
            )
        return IntakeStatusResponse(
            email=self.get_email_status(),
            folder=self.get_folder_status(),
            pending_count=pending_count,
            max_upload_mb=0,
        )

    def list_drafts(
        self,
        *,
        status: IntakeDraftStatus | None = None,
        programme_id: str | None = None,
        door: IntakeDoor | None = None,
        group_id: str | None = None,
    ) -> list[SubmissionDraftOut]:
        with get_session() as db:
            q = db.query(SubmissionDraftRecord)
            if status is not None:
                q = q.filter(SubmissionDraftRecord.status == status.value)
            if programme_id is not None:
                q = q.filter(SubmissionDraftRecord.target_programme_id == programme_id)
            if door is not None:
                q = q.filter(SubmissionDraftRecord.door == door.value)
            if group_id is not None:
                q = q.filter(SubmissionDraftRecord.group_id == group_id)
            recs = q.order_by(SubmissionDraftRecord.created_at.desc()).all()

        contracts_by_id = {c.programme_id: c for c in self.contract_store.list_contracts()}
        sim_sets_by_id = {s.sim_set_id: (s.name, list(s.loss_files)) for s in self.sim_store.list_sim_sets()}
        return self._apply_group_sizes([
            self._record_to_out(r, contracts_by_id=contracts_by_id, sim_sets_by_id=sim_sets_by_id)
            for r in recs
        ])

    def get_draft(self, draft_id: str) -> SubmissionDraftOut | None:
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            out = self._record_to_out(rec) if rec else None
        if out is None:
            return None
        return self._apply_group_sizes([out])[0]

    def update_draft(self, draft_id: str, patch: SubmissionDraftUpdate) -> SubmissionDraftOut | None:
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if not rec:
                return None
            if rec.status != IntakeDraftStatus.PENDING_REVIEW.value:
                raise ValueError(f"Draft '{draft_id}' is already {rec.status} and cannot be modified.")

            extracted = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
            re_sketch = False

            if "target_programme_id" in patch.model_fields_set:
                rec.target_programme_id = patch.target_programme_id
                if patch.target_programme_id:
                    rec.match_status = IntakeMatchStatus.EXPLICIT.value
                else:
                    rec.match_status = IntakeMatchStatus.UNMATCHED.value
                rec.match_candidates_json = "[]"
                re_sketch = True
            if patch.sim_set_id is not None:
                rec.sim_set_id = patch.sim_set_id
                re_sketch = True
            if patch.extracted is not None:
                incoming = patch.extracted
                edited = set(extracted.edited_fields)
                for name in (
                    "cedent_name",
                    "programme_name",
                    "broker",
                    "inception_date",
                    "region_perils",
                    "layers",
                    "loss_history",
                    "raw_excerpt",
                ):
                    if getattr(incoming, name) != getattr(extracted, name):
                        edited.add(name)
                incoming.edited_fields = sorted(edited)
                if incoming.folder_bucket is None and extracted.folder_bucket is not None:
                    incoming.folder_bucket = extracted.folder_bucket
                    incoming.contract_stage = extracted.contract_stage
                    incoming.contract_stage_source = extracted.contract_stage_source
                    incoming.stored_rel_path = extracted.stored_rel_path
                extracted = incoming
                rec.extracted_json = extracted.model_dump_json()
                re_sketch = True

            if patch.graph is not None:
                rec.graph_json = patch.graph.model_dump_json()
            elif re_sketch:
                sim_id = rec.sim_set_id or ""
                _, loss_files = self._sim_set_metadata(sim_id)
                graph = self.sketch_draft_graph(
                    draft_id=rec.draft_id,
                    extracted=extracted,
                    sim_set_id=sim_id,
                    loss_files=loss_files,
                    target_programme_id=rec.target_programme_id,
                )
                rec.graph_json = graph.model_dump_json()

            rec.updated_at = _utcnow()
            db.commit()
            db.refresh(rec)
            out = self._record_to_out(rec)
        return self._apply_group_sizes([out])[0]

    def set_ignored_for_notes(self, draft_id: str, ignored: bool) -> SubmissionDraftOut:
        """Leave a stored file out of underwriting notes, or include it again.

        The file stays on the programme. Only the note context changes.
        """
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if rec is None:
                raise KeyError(draft_id)
            rec.ignored_for_notes = bool(ignored)
            rec.updated_at = _utcnow()
            db.commit()
            db.refresh(rec)
            out = self._record_to_out(rec)
        return self._apply_group_sizes([out])[0]

    def update_file_bucket(
        self,
        draft_id: str,
        *,
        folder_bucket: str | None = None,
        contract_stage: str | None = None,
    ) -> SubmissionDraftOut:
        """Move a programme file to a folder bucket and/or override its legal contract stage."""
        norm_bucket = normalize_folder_bucket(folder_bucket)
        norm_stage = normalize_contract_stage(contract_stage)
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if rec is None:
                raise KeyError(draft_id)
            extracted = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
            next_bucket = norm_bucket if folder_bucket is not None else extracted.folder_bucket
            if next_bucket == "LEGAL_CONTRACT":
                if norm_stage is not None:
                    next_stage = norm_stage
                    next_source = "MANUAL"
                elif extracted.folder_bucket == "LEGAL_CONTRACT" and extracted.contract_stage:
                    next_stage = extracted.contract_stage
                    next_source = extracted.contract_stage_source or "HEURISTIC"
                else:
                    next_stage, next_source = classify_contract_stage(rec.source_filename, extracted.raw_excerpt)
            else:
                next_stage = None
                next_source = None

            prog_id = rec.confirmed_programme_id or rec.target_programme_id
            contract = self.contract_store.get_contract(prog_id) if prog_id else None
            fallback_path = find_raw_submission_file(rec.draft_id, rec.source_filename)
            new_rel_path = move_programme_bucket_file(
                contract=contract,
                old_rel_path=extracted.stored_rel_path,
                folder_bucket=next_bucket,
                contract_stage=next_stage,
                filename=rec.source_filename,
                draft_id=rec.draft_id,
                fallback_bytes_path=fallback_path,
            )

            extracted.folder_bucket = next_bucket
            extracted.contract_stage = next_stage
            extracted.contract_stage_source = next_source
            extracted.stored_rel_path = new_rel_path
            rec.extracted_json = extracted.model_dump_json()
            rec.updated_at = _utcnow()
            db.commit()
            db.refresh(rec)
            out = self._record_to_out(rec)
        return self._apply_group_sizes([out])[0]

    def discard_draft(self, draft_id: str) -> SubmissionDraftOut | None:
        """Discard a draft without writing anything to CMS."""
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if not rec:
                return None
            if rec.status == IntakeDraftStatus.CONFIRMED.value:
                raise ValueError(f"Draft '{draft_id}' is already CONFIRMED and cannot be discarded.")
            rec.status = IntakeDraftStatus.DISCARDED.value
            rec.decided_at = _utcnow()
            rec.updated_at = _utcnow()
            db.commit()
            db.refresh(rec)
            return self._record_to_out(rec)

    def confirm_draft(self, draft_id: str, req: SubmissionConfirmRequest | None = None) -> SubmissionConfirmResponse:
        """Confirm a draft and write it into CMS as a SUBMISSION draft (never BOUND)."""
        req = req or SubmissionConfirmRequest()
        # Claim the draft atomically first (`PENDING_REVIEW -> CONFIRMING`) so concurrent double-clicks
        # cannot create duplicate programmes across separate DB sessions (`H-13.4`).
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id, with_for_update=True)
            if not rec:
                raise KeyError(f"Submission draft not found: {draft_id}")
            if rec.status != IntakeDraftStatus.PENDING_REVIEW.value:
                raise ValueError(f"Draft '{draft_id}' is already {rec.status}.")
            if (rec.match_status or "") == IntakeMatchStatus.AMBIGUOUS.value and not req.reviewed_match:
                raise ValueError("Ambiguous programme match must be reviewed before confirm.")
            rec.status = "CONFIRMING"
            rec.updated_at = _utcnow()
            db.commit()

        try:
            return self._confirm_draft_claimed(draft_id, req)
        except Exception:
            with get_session() as db:
                r_err = db.get(SubmissionDraftRecord, draft_id)
                if r_err is not None and r_err.status == "CONFIRMING":
                    r_err.status = IntakeDraftStatus.PENDING_REVIEW.value
                    r_err.updated_at = _utcnow()
                    db.commit()
            raise

    def _confirm_draft_claimed(self, draft_id: str, req: SubmissionConfirmRequest) -> SubmissionConfirmResponse:
        with get_session() as db:
            rec = db.get(SubmissionDraftRecord, draft_id)
            if not rec:
                raise KeyError(f"Submission draft not found: {draft_id}")

            stored_extracted = IntakeExtractedData(**json.loads(rec.extracted_json or "{}"))
            extracted = req.extracted or stored_extracted
            if extracted is not stored_extracted and extracted.folder_bucket is None and stored_extracted.folder_bucket is not None:
                extracted.folder_bucket = stored_extracted.folder_bucket
                extracted.contract_stage = stored_extracted.contract_stage
                extracted.contract_stage_source = stored_extracted.contract_stage_source
                extracted.stored_rel_path = stored_extracted.stored_rel_path
            target_id = req.target_programme_id if "target_programme_id" in req.model_fields_set else rec.target_programme_id
            sim_id = rec.sim_set_id or ""

            existing_prog = self.contract_store.get_contract(target_id) if target_id else None
            attach_existing = (req.mode == "ATTACH_EXISTING" and existing_prog is not None) or (
                req.mode is None and existing_prog is not None
            )

            if attach_existing and existing_prog is not None:
                # Attach loss source and/or layers to existing programme WITHOUT changing its status
                contract = existing_prog
                if sim_id and sim_id != contract.sim_set_id and rec.source_file_type in (IntakeFileKind.YELT.value, IntakeFileKind.ELT.value):
                    updated = self.contract_store.update_contract(contract.programme_id, ContractUpdate(sim_set_id=sim_id))
                    if updated:
                        contract = updated

                if extracted.layers:
                    layer_specs = [
                        _layer_spec_from_draft(
                            lyr,
                            layer_code=None,
                            fallback_name=lyr.layer_code or f"Layer {i + 1}",
                        )
                        for i, lyr in enumerate(extracted.layers)
                    ]
                    if signed_line_only(contract):
                        # Preserve explicit 0% signed line on bound addendum slips; only fill None (`H-14.3`).
                        layer_specs = unsigned_beside_signed(layer_specs, 1.0, signed=True, unstated=(None,))
                    updated = self.contract_store.add_layers(contract.programme_id, layer_specs)
                    if updated is None:
                        raise KeyError(f"Programme not found: {contract.programme_id}")
                    contract = updated

                action: str = "UPDATED_PROGRAMME"
            else:
                # Create a brand new SUBMISSION draft programme in CMS (never BOUND)
                _, loss_files = self._sim_set_metadata(sim_id)
                available_rps = {lf.region_peril for lf in loss_files}
                reviewed_rps = [rp for rp in extracted.region_perils if rp and rp != "ALL"]
                missing_rps = [rp for rp in reviewed_rps if available_rps and rp not in available_rps]
                if missing_rps:
                    avail_str = ", ".join(sorted(available_rps))
                    raise DraftValidationError(
                        f"Cannot confirm draft: region/peril key(s) {', '.join(missing_rps)} are not present in "
                        f"attached loss source '{sim_id}'. Available: {avail_str}. "
                        f"Update the reviewed region/perils or attach a matching loss file."
                    )
                final_rps = reviewed_rps

                layer_specs = [
                    _layer_spec_from_draft(
                        lyr,
                        layer_code=lyr.layer_code or f"L{i + 1}",
                        fallback_name=f"Layer {i + 1}",
                    )
                    for i, lyr in enumerate(extracted.layers)
                ]
                if extracted.layers:
                    total_limit = sum(l.limit for l in extracted.layers)
                    min_att = min(l.attachment for l in extracted.layers)
                    total_prem = sum(
                        l.deposit_premium if l.deposit_premium > 0 else round(l.limit * (l.rol or 0.0), 4)
                        for l in extracted.layers
                    )
                    eff_rol = round(total_prem / total_limit, 6) if total_limit > 0 else 0.0
                    signed_line = extracted.layers[0].signed_line
                    written_line = extracted.layers[0].written_line
                else:
                    # No extracted or added layers: leave the programme at zero terms until a layer is added.
                    total_limit = 0.0
                    min_att = 0.0
                    total_prem = 0.0
                    eff_rol = 0.0
                    signed_line = None
                    written_line = 1.0

                payload = ContractCreate(
                    cedent_name=extracted.cedent_name or "Draft Cedent",
                    programme_name=extracted.programme_name or f"Submission Draft ({rec.source_filename})",
                    treaty_year=extracted.treaty_year or 2027,
                    renewal_period=extracted.renewal_period or "J27",
                    broker=extracted.broker or "Direct",
                    status=ProgrammeStatus.SUBMISSION,
                    inception_date=extracted.inception_date or "2027-01-01",
                    expiry_date=extracted.expiry_date or "2027-12-31",
                    written_line=written_line,
                    signed_line=signed_line,
                    limit=total_limit,
                    attachment=min_att,
                    deposit_premium=total_prem,
                    rol=eff_rol,
                    currency=extracted.currency or "USD",
                    sim_set_id=sim_id,
                    region_perils=final_rps,
                    perils=_valid_peril_codes(extracted.perils, final_rps),
                    layers=layer_specs,
                    custom_tags=["INTAKE_DRAFT", f"DOOR_{rec.door}"],
                )
                contract = self.contract_store.create_contract(
                    payload,
                    self.lineage,
                    allow_empty_layers=not extracted.layers,
                )
                action = "CREATED_DRAFT_PROGRAMME"

            # Record intake provenance & loss history as an underwriting note on the programme
            note_lines = [
                f"Confirmed from submission intake ({rec.door}) — source: {rec.source_filename} ({rec.source_file_type}).",
            ]
            if extracted.loss_history:
                note_lines.append("Extracted Loss History:")
                for lh in extracted.loss_history:
                    yr_str = f"{lh.year} " if lh.year else ""
                    note_lines.append(f"- {yr_str}{lh.event_name}: {lh.currency} {lh.ground_up_loss_m:g}M")
            db.add(
                ContractNoteRecord(
                    note_id=f"note-{uuid.uuid4().hex[:8]}",
                    programme_id=contract.programme_id,
                    cedent_name=contract.cedent_name,
                    author="Submission Intake",
                    category="UNDERWRITING",
                    body="\n".join(note_lines),
                )
            )

            rec.status = IntakeDraftStatus.CONFIRMED.value
            rec.confirmed_programme_id = contract.programme_id
            rec.extracted_json = extracted.model_dump_json()
            rec.graph_json = contract.graph.model_dump_json()
            rec.decided_at = _utcnow()
            rec.updated_at = _utcnow()
            manifest = self.lineage.record_manifest(
                session=db,
                run_type="SUBMISSION_INTAKE_CONFIRM",
                programme_id=contract.programme_id,
                summary=f"Submission confirmed from {rec.source_filename}",
                input_hashes={"source": rec.source_hash, "draft": rec.draft_id},
                parameters={
                    "door": rec.door,
                    "source_file_type": rec.source_file_type,
                    "action": action,
                    "programme_id": contract.programme_id,
                },
                output_payload={
                    "programme_id": contract.programme_id,
                    "status": contract.status.value,
                    "sim_set_id": contract.sim_set_id,
                },
                breadcrumb=[
                    BreadcrumbStep(entity_type="SUBMISSION_DRAFT", entity_id=rec.draft_id, label=rec.source_filename, content_hash=rec.source_hash),
                    BreadcrumbStep(entity_type="CONTRACT", entity_id=contract.programme_id, label=contract.programme_name, content_hash=contract.content_hash),
                ],
            )
            db.commit()
            db.refresh(rec)

            if self.on_cms_mutated:
                self.on_cms_mutated()

            self._refresh_note_drafts(contract.programme_id, rec.source_hash)
            return SubmissionConfirmResponse(
                draft=self._record_to_out(rec),
                contract=contract,
                action=action,  # type: ignore[arg-type]
                manifest=manifest,
            )

    # ───────────────────── Per-Client Submission Claims Extraction ─────────────────────

    @staticmethod
    def _intake_files_dir() -> Path:
        return intake_files_dir()

    def _persist_raw_submission_file(self, draft_id: str, filename: str, raw_bytes: bytes) -> Path | None:
        ext = Path(filename).suffix.lower() or ".bin"
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
            ext = ".bin"
        try:
            dest = intake_files_dir() / f"{draft_id}{ext}"
            dest.write_bytes(raw_bytes)
            return dest
        except OSError as exc:
            logger.warning("Failed to persist raw intake file for draft %s: %s", draft_id, exc)
            return None

    def _find_raw_submission_file(self, draft_id: str, filename: str) -> Path | None:
        return find_raw_submission_file(draft_id, filename)

    def claims_pull_status(
        self,
        *,
        programme_id: str | None = None,
        cedent_name: str | None = None,
        job_id: str | None = None,
    ) -> IntakeClaimsPullResponse:
        """Latest scan for this programme, cedent, or upload job. Idle when none has started."""
        if (job_id or "").strip():
            key = f"upload:{job_id.strip()}"
        else:
            key = _claims_scan_key(programme_id, cedent_name)
        with _claims_jobs_guard:
            job = _claims_jobs.get(key)
        if job is None:
            return IntakeClaimsPullResponse(
                programme_id=programme_id,
                cedent_name=(cedent_name or "").strip() or None,
                job_id=(job_id or "").strip(),
                state="IDLE",
            )
        return job.snapshot()

    def start_claims_pull(
        self,
        *,
        programme_id: str | None = None,
        cedent_name: str | None = None,
        draft_ids: list[str] | None = None,
    ) -> IntakeClaimsPullResponse:
        """Start a claims scan and return while it is still running.

        The scan reuses text stored at ingest, skips ignored and duplicate files,
        and does not hold a database session or the ingest slot across the optional
        exposure call. A second click while the first is running returns that progress.
        """
        key = _claims_scan_key(programme_id, cedent_name, draft_ids)
        with _claims_jobs_guard:
            current = _claims_jobs.get(key)
            if current is not None and current.is_running():
                return current.snapshot()

        loaded = self._load_scan_drafts(
            programme_id=programme_id,
            cedent_name=cedent_name,
            draft_ids=draft_ids,
        )
        if isinstance(loaded, IntakeClaimsPullResponse):
            return loaded
        drafts, resolved_cedent, default_currency = loaded
        work, ignored_docs = _select_scan_drafts(drafts)
        job = _ClaimsScanJob(
            programme_id=programme_id,
            cedent_name=resolved_cedent or None,
            total=len(work),
        )
        if not work:
            job.finish(
                IntakeClaimsPullResponse(
                    programme_id=programme_id,
                    cedent_name=resolved_cedent or None,
                    documents_scanned=len(ignored_docs),
                    documents=ignored_docs,
                    state="DONE",
                    completed=0,
                    total=0,
                )
            )
            with _claims_jobs_guard:
                _claims_jobs[key] = job
            return job.snapshot()

        job.set_documents([*ignored_docs, *[_scanning_doc(draft) for draft in work]])
        with _claims_jobs_guard:
            current = _claims_jobs.get(key)
            if current is not None and current.is_running():
                return current.snapshot()
            _claims_jobs[key] = job
        threading.Thread(
            target=self._run_claims_scan,
            args=(job, work, ignored_docs, programme_id, resolved_cedent, default_currency),
            daemon=True,
            name="claims-scan",
        ).start()
        return job.snapshot()

    def start_claims_upload(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        programme_id: str | None = None,
    ) -> IntakeClaimsPullResponse:
        """Read an uploaded loss run off the request. Picture files return while vision is still running."""
        job_id = uuid.uuid4().hex
        contract = self.contract_store.get_contract(programme_id) if programme_id else None
        job = _ClaimsScanJob(
            programme_id=programme_id,
            cedent_name=contract.cedent_name if contract else None,
            total=1,
            job_id=job_id,
        )
        job.set_progress(f"Reading {filename}...")
        with _claims_jobs_guard:
            _claims_jobs[f"upload:{job_id}"] = job
        threading.Thread(
            target=self._run_claims_upload,
            args=(job, raw_bytes, filename, programme_id),
            daemon=True,
            name="claims-upload",
        ).start()
        return job.snapshot()

    def _run_claims_upload(
        self,
        job: _ClaimsScanJob,
        raw_bytes: bytes,
        filename: str,
        programme_id: str | None,
    ) -> None:
        try:
            response = self.extract_claims_from_upload(
                raw_bytes=raw_bytes,
                filename=filename,
                programme_id=programme_id,
                on_progress=job.set_progress,
            )
            job.finish(response)
        except Exception:
            logger.warning("Loss run extraction stopped")
            job.fail("The loss run extraction stopped.")
        finally:
            del raw_bytes
            gc.collect()

    def _load_scan_drafts(
        self,
        *,
        programme_id: str | None,
        cedent_name: str | None,
        draft_ids: list[str] | None,
    ) -> IntakeClaimsPullResponse | tuple[list[_ScanDraft], str, str]:
        """Copy the draft rows and close the session before any parsing."""
        contract = self.contract_store.get_contract(programme_id) if programme_id else None
        resolved_cedent = (cedent_name or (contract.cedent_name if contract else "") or "").strip()
        default_currency = contract.currency if contract else "USD"
        if not programme_id and not resolved_cedent and not draft_ids:
            return IntakeClaimsPullResponse(
                programme_id=None,
                cedent_name=None,
                documents_scanned=0,
                claims=[],
                documents=[],
                errors=["Provide programmeId, cedentName, or draftIds to pull claims from submission documents."],
                state="DONE",
            )

        with get_session() as db:
            q = db.query(SubmissionDraftRecord).filter(
                SubmissionDraftRecord.status != IntakeDraftStatus.DISCARDED.value
            )
            if draft_ids:
                q = q.filter(SubmissionDraftRecord.draft_id.in_(draft_ids))
                if programme_id:
                    q = q.filter(
                        or_(
                            SubmissionDraftRecord.target_programme_id == programme_id,
                            SubmissionDraftRecord.confirmed_programme_id == programme_id,
                        )
                    )
            elif programme_id:
                q = q.filter(
                    SubmissionDraftRecord.source_file_type.notin_(
                        [IntakeFileKind.YELT.value, IntakeFileKind.ELT.value]
                    ),
                    or_(
                        SubmissionDraftRecord.target_programme_id == programme_id,
                        SubmissionDraftRecord.confirmed_programme_id == programme_id,
                    ),
                )
            else:
                cedent_norm = resolved_cedent.lower()
                exact_prog_ids = [
                    c.programme_id
                    for c in self.contract_store.list_contracts()
                    if (c.cedent_name or "").strip().lower() == cedent_norm
                ]
                q = q.filter(
                    SubmissionDraftRecord.source_file_type.notin_(
                        [IntakeFileKind.YELT.value, IntakeFileKind.ELT.value]
                    )
                )
                cedent_filters = [
                    func.lower(SubmissionDraftRecord.extracted_json).contains(cedent_norm)
                ]
                if exact_prog_ids:
                    cedent_filters.append(SubmissionDraftRecord.target_programme_id.in_(exact_prog_ids))
                    cedent_filters.append(SubmissionDraftRecord.confirmed_programme_id.in_(exact_prog_ids))
                q = q.filter(or_(*cedent_filters))

            copied: list[_ScanDraft] = []
            for rec in q.order_by(SubmissionDraftRecord.created_at.desc()).all():
                if not draft_ids and not programme_id:
                    try:
                        payload = json.loads(rec.extracted_json or "{}")
                    except json.JSONDecodeError:
                        payload = {}
                    ext_ced = ""
                    if isinstance(payload, dict):
                        ext_ced = str(payload.get("cedent_name") or payload.get("cedentName") or "").strip().lower()
                    if ext_ced != resolved_cedent.lower():
                        continue
                copied.append(
                    _ScanDraft(
                        draft_id=rec.draft_id,
                        filename=rec.source_filename,
                        file_type=rec.source_file_type,
                        source_hash=rec.source_hash or "",
                        ignored=bool(rec.ignored_for_notes),
                        extracted_json=rec.extracted_json or "{}",
                    )
                )
        return copied, resolved_cedent, default_currency

    def _run_claims_scan(
        self,
        job: _ClaimsScanJob,
        work: list[_ScanDraft],
        ignored_docs: list[DocumentClaimExtractStatus],
        programme_id: str | None,
        cedent: str,
        currency: str,
    ) -> None:
        """Parse stored readings off the request. The session is already closed."""
        try:
            all_claims: list[ExtractedClaimRow] = []
            all_exposures: list[YearlyExposureFactor] = []
            documents: list[DocumentClaimExtractStatus] = [
                *ignored_docs,
                *[_scanning_doc(draft) for draft in work],
            ]
            offset = len(ignored_docs)
            errors: list[str] = []
            job.set_documents(documents)
            for index, draft in enumerate(work):
                def _progress(message: str, name: str = draft.filename) -> None:
                    text = (message or "").strip()
                    if text and name not in text:
                        job.set_progress(f"{name}: {text}")
                    else:
                        job.set_progress(text or f"Scanning {name}...")

                job.set_progress(f"Scanning {draft.filename}...")
                try:
                    claims, exposures, status, _text = _extract_stored_draft(
                        draft,
                        default_currency=currency,
                        on_progress=_progress,
                    )
                    all_claims.extend(claims)
                    all_exposures.extend(exposures)
                    documents[offset + index] = status
                    if status.error:
                        errors.append(status.error)
                except Exception:
                    logger.warning("Claims scan failed for draft %s", draft.draft_id)
                    message = f"Could not read '{draft.filename}'."
                    documents[offset + index] = _scan_doc(draft, claims=[], exposures=[], error=message)
                    errors.append(message)
                finally:
                    job.set_documents(documents)
                    job.advance()

            merged = _merge_yearly_exposures(all_exposures)
            enriched = self._attach_pcs_matches(all_claims, use_ai=False)
            gc.collect()
            job.finish(
                IntakeClaimsPullResponse(
                    programme_id=programme_id,
                    cedent_name=cedent or None,
                    documents_scanned=len(documents),
                    claims=enriched,
                    exposure_history=merged,
                    documents=documents,
                    errors=errors,
                    state="DONE",
                    completed=job.total,
                    total=job.total,
                    provider_error="",
                )
            )
        except Exception:
            logger.warning("Claims scan stopped")
            job.fail("The submission scan stopped.")

    @staticmethod
    def _attach_pcs_matches(claims: list[ExtractedClaimRow], *, use_ai: bool = False) -> list[ExtractedClaimRow]:
        if not claims:
            return []
        match_inputs: list[PcsMatchInputRow] = []
        valid_indices: list[int] = []
        for idx, c in enumerate(claims):
            try:
                safe_year = c.year if (c.year is not None and 1900 <= c.year <= 2100) else None
                safe_amt = (
                    c.amount_m
                    if (c.amount_m is not None and 0.0 <= c.amount_m <= 1_000_000.0)
                    else None
                )
                match_inputs.append(
                    PcsMatchInputRow(
                        occurrence_date=(c.occurrence_date or "").strip()[:32] or None,
                        year=safe_year,
                        description=(c.description or "").strip()[:250],
                        peril_cause=(c.peril_cause or "").strip()[:120] or None,
                        region_peril_key=(c.region_peril_key or "").strip()[:64] or None,
                        amount_m=safe_amt,
                    )
                )
                valid_indices.append(idx)
            except Exception as exc:
                logger.warning("Skipping PCS match input for claim row %d: %s", idx, exc)

        matched_by_idx: dict[int, PcsEventMatch | None] = {}
        if match_inputs:
            try:
                res = match_pcs_events(match_inputs, use_ai=use_ai)
                for local_i, orig_idx in enumerate(valid_indices):
                    if local_i < len(res.matches):
                        matched_by_idx[orig_idx] = res.matches[local_i]
            except Exception as exc:
                logger.warning("PCS batch matching failed during claims extraction; continuing unmapped: %s", exc)

        return [
            claim.model_copy(update={"pcs_match": matched_by_idx.get(idx)})
            for idx, claim in enumerate(claims)
        ]

    def extract_claims_from_upload(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        programme_id: str | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> IntakeClaimsPullResponse:
        """Extract claims and yearly exposure from an upload without mutating live claims."""
        contract = self.contract_store.get_contract(programme_id) if programme_id else None
        default_currency = contract.currency if contract else "USD"
        ext = Path(filename).suffix.lower()
        file_type = (
            IntakeFileKind.EXCEL.value
            if ext in EXCEL_INTAKE_EXTS
            else IntakeFileKind.PDF.value
            if ext == ".pdf"
            else IntakeFileKind.IMAGE.value
            if ext in IMAGE_INTAKE_EXTS
            else IntakeFileKind.TEXT.value
        )

        rows, exp_rows, err_msg, warnings = extract_claims_and_exposure_from_bytes(
            raw_bytes,
            filename=filename,
            default_currency=default_currency,
            allow_ai=True,
            on_progress=on_progress,
        )
        enriched_rows = self._attach_pcs_matches(rows, use_ai=False)
        gc.collect()

        if err_msg:
            return IntakeClaimsPullResponse(
                programme_id=programme_id,
                cedent_name=contract.cedent_name if contract else None,
                documents_scanned=1,
                claims=[],
                exposure_history=[],
                documents=[
                    DocumentClaimExtractStatus(
                        draft_id=None,
                        filename=filename,
                        file_type=file_type,
                        status="FAILED",
                        claims_count=0,
                        exposure_rows_count=0,
                        error=err_msg,
                        warnings=warnings,
                    )
                ],
                errors=[err_msg],
            )

        return IntakeClaimsPullResponse(
            programme_id=programme_id,
            cedent_name=contract.cedent_name if contract else None,
            documents_scanned=1,
            claims=enriched_rows,
            exposure_history=exp_rows,
            documents=[
                DocumentClaimExtractStatus(
                    draft_id=None,
                    filename=filename,
                    file_type=file_type,
                    status="EXTRACTED" if (enriched_rows or exp_rows) else "NO_CLAIMS_FOUND",
                    claims_count=len(enriched_rows),
                    exposure_rows_count=len(exp_rows),
                    warnings=warnings,
                )
            ],
            errors=[],
        )

