"""Platform records for a free-form Ask Kraken question.

The model sees saved underwriting notes, attached-file readings, claims, as-if
events, yearly exposure, stored cat summaries, and county or state exposure
totals. Location rows are never loaded. A database session is closed before
this function returns, so the caller can call the model afterwards.

A huge file is not cut off at 2,000 characters. The question's pages are kept,
with the opening of the file, and the omitted length is stated.
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import or_

from app.db.database import get_session
from app.db.models import (
    AsIfBurnEventRecord,
    BookRetroCurveRecord,
    CatModelRunRecord,
    ClaimRecord,
    ClaimVersionRecord,
    ContractNoteRecord,
    ExposureDatabaseRecord,
    ExposureTrendSettingRecord,
    OptimizerPortfolioResultRecord,
    ProgrammeModelRecipeRecord,
    SimSetRecord,
    SubmissionDraftRecord,
    UwMemoRecord,
    YearlyExposureFactorRecord,
)
from app.exposure.stored_exposure import portfolios_are_synthetic
from app.models.phase1 import ContractFull
from app.services.our_share import programme_our_amount

# Six saved underwriting boxes, in dossier order.
MEMO_FIELDS: tuple[tuple[str, str], ...] = (
    ("executive_summary", "Executive Summary"),
    ("exposure_tiv_movement", "Exposure & TIV"),
    ("loss_experience_burn", "Loss Experience"),
    ("structure_pricing_ep", "Structure & Pricing"),
    ("key_terms_concerns", "Key Terms"),
    ("recommendation_line_sizing", "Line Sizing"),
)

# A short file is copied in full. Longer readings keep a header and the pages
# that match the question. 2,000 is the old silent cap and is not reused.
_FILE_FULL = 12_000
_HEADER_CHARS = 700
_PAGE_CHARS = 3_500
_FOCUS_FILE_BUDGET = 48_000
_GLOBAL_FILE_BUDGET = 20_000
_CLAIM_CAP = 40
_SYNTH_SIM_PREFIXES = ("sim-synth", "ind-synth")
_PAGE_MARK = re.compile(r"\[Page\s+(\d+)\]", re.IGNORECASE)
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9&']{2,}")
_NOTES_ASK = re.compile(r"\b(?:notes?|memo|underwriting)\b", re.IGNORECASE)
_CAT_ASK = re.compile(r"\b(?:yelt|elt|oep|aep|cat|tail|model(?:ling|ing)?)\b", re.IGNORECASE)
_EXPOSURE_ASK = re.compile(r"\b(?:exposure|tiv|county|counties|state|trend)\b", re.IGNORECASE)
_CONTENT_STOP = frozenset(
    {
        "what",
        "whats",
        "what's",
        "when",
        "where",
        "which",
        "who",
        "why",
        "how",
        "the",
        "and",
        "for",
        "from",
        "with",
        "into",
        "that",
        "this",
        "these",
        "those",
        "our",
        "your",
        "their",
        "are",
        "was",
        "were",
        "been",
        "have",
        "has",
        "had",
        "did",
        "does",
        "can",
        "could",
        "would",
        "should",
        "think",
        "about",
        "please",
        "tell",
        "say",
        "says",
        "said",
        "mention",
        "mentioned",
        "saved",
        "save",
        "note",
        "notes",
        "memo",
        "memos",
        "underwriting",
        "file",
        "files",
        "attached",
        "document",
        "documents",
        "submission",
        "submissions",
        "page",
        "programme",
        "program",
        "programmes",
        "programs",
        "cedent",
        "cedents",
        "deal",
        "deals",
        "platform",
        "kraken",
        "claim",
        "claims",
        "ledger",
        "loss",
        "losses",
        "exposure",
        "layer",
        "layers",
        "section",
        "sections",
        "line",
        "lines",
        "size",
        "sizes",
        "last",
        "year",
        "years",
        "limit",
        "limits",
        "premium",
        "rate",
        "rates",
        "share",
        "signed",
        "written",
        "price",
        "pricing",
        "current",
        "portfolio",
        "contribution",
        "bound",
        "quoted",
        "total",
        "much",
        "many",
        "just",
        "only",
        "also",
        "any",
        "all",
        "not",
        "but",
        "its",
        "it's",
    }
)
_NAME_STOP = frozenset(
    {
        "re",
        "xl",
        "the",
        "and",
        "for",
        "cat",
        "us",
        "cedent",
        "cedents",
        "tower",
        "programme",
        "program",
        # Topic words are not a programme's name. "hurricane deductible" must not
        # select every programme that happens to be called Hurricane.
        "hurricane",
        "deductible",
        "wind",
        "flood",
        "quake",
        "earthquake",
        "wildfire",
        "storm",
        "coastal",
        "occurrence",
        "aggregate",
        "exposure",
        "claims",
        "underwriting",
        "sublimit",
        "catastrophe",
        "modeling",
        "modelling",
        "yearly",
        "trending",
    }
)
_CAT_METRIC_KEYS = ("oep", "aep", "el", "expectedLoss", "rol", "tvar250", "technicalPrice", "lossRatio")


def content_tokens(question: str) -> list[str]:
    """Words that can identify a note or a page. Question glue is left out."""
    found: list[str] = []
    for token in _TOKEN.findall(question or ""):
        key = token.lower()
        if key in _CONTENT_STOP or key in found:
            continue
        found.append(key)
    return found


def named_programme_ids(programmes: list[ContractFull], question: str) -> set[str]:
    """Programmes the question names, even when the question also names a topic."""
    text = (question or "").lower()
    matched: set[str] = set()
    for programme in programmes:
        cedent_words = [
            word.lower()
            for word in _TOKEN.findall(programme.cedent_name or "")
            if len(word) >= 4 and word.lower() not in _NAME_STOP
        ]
        if cedent_words and all(re.search(rf"\b{re.escape(word)}\b", text) for word in cedent_words):
            matched.add(programme.programme_id)
            continue
        for word in _TOKEN.findall(f"{programme.cedent_name} {programme.programme_name}"):
            key = word.lower()
            if len(key) >= 6 and key not in _NAME_STOP and re.search(rf"\b{re.escape(key)}\b", text):
                matched.add(programme.programme_id)
                break
    return matched


def _hits(text: str, tokens: list[str]) -> int:
    if not text or not tokens:
        return 0
    low = text.lower()
    return sum(low.count(token) for token in tokens)


def _pages_in(text: str) -> list[int]:
    pages: list[int] = []
    for match in _PAGE_MARK.finditer(text or ""):
        number = int(match.group(1))
        if number not in pages:
            pages.append(number)
    return pages


def _split_pages(text: str) -> list[tuple[int | None, str]]:
    matches = list(_PAGE_MARK.finditer(text or ""))
    if not matches:
        return [(None, text or "")]
    parts: list[tuple[int | None, str]] = []
    if matches[0].start() > 0:
        parts.append((None, text[: matches[0].start()]))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        parts.append((int(match.group(1)), text[match.start() : end]))
    return parts


def select_file_text(text: str, tokens: list[str], *, budget: int) -> dict[str, Any]:
    """Keep a full short reading, or the header plus the pages that match.

    ``omittedChars`` is the part of the stored reading that was not copied.
    A budget of zero still reports the length, so the file is not dropped quietly.
    """
    body = text or ""
    total = len(body)
    if total == 0 or budget <= 0:
        return {"text": "", "omittedChars": total, "pages": [], "copied": False}
    if total <= min(_FILE_FULL, budget):
        return {"text": body, "omittedChars": 0, "pages": _pages_in(body), "copied": True}
    pages = _split_pages(body)
    ranked = [(_hits(page, tokens), number, page) for number, page in pages]
    relevant = [item for item in ranked if item[0] > 0]
    ordered = relevant if tokens and relevant else ranked
    chunks: list[str] = []
    used = 0
    header = body[:_HEADER_CHARS]
    if header.strip():
        piece = header[:budget]
        chunks.append(piece)
        used += len(piece)
    seen_pages: list[int] = []
    for _score, number, page in ordered:
        if used >= budget:
            break
        if header and page.strip() and page.strip() in header:
            continue
        piece = page[: min(_PAGE_CHARS, budget - used)]
        if not piece.strip():
            continue
        chunks.append(piece)
        used += len(piece)
        if number is not None and number not in seen_pages:
            seen_pages.append(number)
    included = "\n".join(chunks).strip()
    omitted = max(0, total - len(included))
    if omitted and included:
        included = (
            f"{included}\n[Included {len(included)} of {total} characters from this file. "
            "The rest was not copied.]"
        )
    if not seen_pages:
        seen_pages = _pages_in(included)
    return {"text": included, "omittedChars": omitted, "pages": seen_pages, "copied": bool(included)}


def cite_file(filename: str, pages: list[int]) -> str:
    """``Company Update.pdf · p. 6`` when a page marker was kept."""
    name = filename or "submission"
    labels: list[str] = []
    for page in pages:
        label = f"p. {page}"
        if label not in labels:
            labels.append(label)
        if len(labels) == 4:
            break
    if not labels:
        return name
    return f"{name} · {', '.join(labels)}"


def _reading_text(raw: str) -> str:
    """Stored transcription only. The longer of the excerpt and the page list wins."""
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return ""
    if not isinstance(data, dict):
        return ""
    page_chunks: list[str] = []
    pages = data.get("pages") or data.get("visionPages") or data.get("vision_pages")
    if isinstance(pages, list):
        for item in pages:
            if isinstance(item, str) and item.strip():
                page_chunks.append(item.strip())
                continue
            if not isinstance(item, dict):
                continue
            page_body = str(item.get("text") or item.get("transcription") or "").strip()
            if not page_body:
                continue
            number = item.get("page") or item.get("pageNumber") or item.get("page_number")
            if number is None:
                page_chunks.append(page_body)
            else:
                page_chunks.append(f"[Page {number}]\n{page_body}")
    page_text = "\n".join(page_chunks).strip()
    excerpt = str(data.get("rawExcerpt") or data.get("raw_excerpt") or "").strip()
    if len(page_text) > len(excerpt):
        return page_text
    return excerpt


def _label(programme: ContractFull) -> str:
    return f"{programme.cedent_name} — {programme.programme_name}"


def _load_memos() -> dict[str, dict[str, Any]]:
    with get_session() as db:
        rows = db.query(UwMemoRecord.programme_id, UwMemoRecord.sections_json, UwMemoRecord.provider).all()
        copied = [(row.programme_id, row.sections_json or "{}", row.provider or "") for row in rows]
    memos: dict[str, dict[str, Any]] = {}
    for programme_id, raw, provider in copied:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        sections = []
        for field, label in MEMO_FIELDS:
            sections.append(
                {
                    "field": field,
                    "label": label,
                    "body": str(data.get(field) or ""),
                    "citation": f"Underwriting Notes — {label}",
                }
            )
        memos[programme_id] = {"provider": provider, "sections": sections}
    return memos


def _load_contract_notes() -> list[dict[str, str]]:
    with get_session() as db:
        rows = db.query(
            ContractNoteRecord.note_id,
            ContractNoteRecord.programme_id,
            ContractNoteRecord.category,
            ContractNoteRecord.author,
            ContractNoteRecord.body,
        ).all()
        return [
            {
                "noteId": row.note_id,
                "programmeId": row.programme_id,
                "category": row.category or "UNDERWRITING",
                "author": row.author or "",
                "body": row.body or "",
            }
            for row in rows
        ]


def _load_change_notes() -> list[dict[str, str]]:
    try:
        from app.db.program_changes import ProgramChangeNoteRecord
    except Exception:
        return []
    try:
        with get_session() as db:
            rows = (
                db.query(ProgramChangeNoteRecord)
                .filter(ProgramChangeNoteRecord.status.notin_(["DISCARDED", "DISMISSED"]))
                .all()
            )
            return [
                {
                    "noteId": row.note_id,
                    "programmeId": row.programme_id or "",
                    "category": row.category or "UNDERWRITING",
                    "status": row.status or "",
                    "body": row.body or "",
                }
                for row in rows
                if (row.body or "").strip()
            ]
    except Exception:
        return []


def _load_files() -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Non-ignored readings, plus the names of ignored files. JSON is dropped."""
    with get_session() as db:
        rows = db.query(
            SubmissionDraftRecord.draft_id,
            SubmissionDraftRecord.source_filename,
            SubmissionDraftRecord.target_programme_id,
            SubmissionDraftRecord.confirmed_programme_id,
            SubmissionDraftRecord.ignored_for_notes,
            SubmissionDraftRecord.extracted_json,
            SubmissionDraftRecord.source_file_type,
        ).all()
        stored = [
            (
                row.draft_id,
                row.source_filename or "submission",
                row.target_programme_id or "",
                row.confirmed_programme_id or "",
                bool(row.ignored_for_notes),
                row.extracted_json or "{}",
                row.source_file_type or "",
            )
            for row in rows
        ]
    kept: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    for draft_id, filename, target_id, confirmed_id, skip, extracted, file_type in stored:
        programme_id = confirmed_id or target_id
        if skip:
            ignored.append({"draftId": draft_id, "filename": filename, "programmeId": programme_id})
            continue
        kept.append(
            {
                "draftId": draft_id,
                "filename": filename,
                "programmeId": programme_id,
                "fileType": file_type,
                "text": _reading_text(extracted),
            }
        )
    return kept, ignored


def _latest_claims(programme_ids: set[str], tokens: list[str]) -> list[dict[str, Any]]:
    if not programme_ids and not tokens:
        return []
    with get_session() as db:
        rows: list[ClaimRecord] = []
        if programme_ids:
            rows.extend(db.query(ClaimRecord).filter(ClaimRecord.programme_id.in_(programme_ids)).all())
        if tokens:
            clauses = [ClaimRecord.event_name.ilike(f"%{token}%") for token in tokens[:6]]
            clauses.extend(ClaimRecord.source_snippet.ilike(f"%{token}%") for token in tokens[:4])
            rows.extend(db.query(ClaimRecord).filter(or_(*clauses)).limit(_CLAIM_CAP).all())
        by_id: dict[str, ClaimRecord] = {}
        for row in rows:
            by_id[row.claim_id] = row
        claim_ids = list(by_id)
        versions = (
            db.query(ClaimVersionRecord).filter(ClaimVersionRecord.claim_id.in_(claim_ids)).all() if claim_ids else []
        )
        latest: dict[str, ClaimVersionRecord] = {}
        for version in versions:
            current = latest.get(version.claim_id)
            if current is None or version.version >= current.version:
                latest[version.claim_id] = version
        copied: list[dict[str, Any]] = []
        for claim in list(by_id.values())[:_CLAIM_CAP]:
            version = latest.get(claim.claim_id)
            copied.append(
                {
                    "claimId": claim.claim_id,
                    "claimNo": claim.claim_no,
                    "programmeId": claim.programme_id,
                    "eventName": claim.event_name,
                    "occurrence": claim.occurrence_datetime,
                    "regionPeril": claim.region_peril_key,
                    "currency": claim.currency,
                    "status": version.status if version is not None else "",
                    "groundUpLoss": version.ground_up_loss if version is not None else None,
                    "sourceDocument": claim.source_document or "",
                    "sourcePage": claim.source_page or "",
                    "note": (version.note if version is not None else "") or "",
                    "citation": "Claims Ledger",
                }
            )
    return copied


def _as_if_events(programme_ids: set[str], tokens: list[str]) -> list[dict[str, Any]]:
    if not programme_ids and not tokens:
        return []
    with get_session() as db:
        rows: list[AsIfBurnEventRecord] = []
        if programme_ids:
            rows.extend(
                db.query(AsIfBurnEventRecord)
                .filter(AsIfBurnEventRecord.programme_id.in_(programme_ids))
                .order_by(AsIfBurnEventRecord.sort_order.asc())
                .all()
            )
        if tokens:
            clauses = [AsIfBurnEventRecord.event_name.ilike(f"%{token}%") for token in tokens[:6]]
            rows.extend(db.query(AsIfBurnEventRecord).filter(or_(*clauses)).limit(40).all())
        seen: set[str] = set()
        copied: list[dict[str, Any]] = []
        for row in rows:
            if row.event_id in seen:
                continue
            seen.add(row.event_id)
            copied.append(
                {
                    "eventId": row.event_id,
                    "programmeId": row.programme_id,
                    "year": row.year,
                    "eventName": row.event_name,
                    "occurrence": row.occurrence_datetime,
                    "region": row.region,
                    "peril": row.peril,
                    "regionPeril": row.region_peril_key,
                    "groundUpLoss": row.raw_ground_up,
                    "ldf": row.ldf,
                    "industryLossM": row.industry_loss_m,
                    "pcsStatus": row.pcs_status,
                    "citation": "Historical Burn / As-If",
                }
            )
    return copied[:40]


def _yearly_exposure(programme_ids: set[str]) -> list[dict[str, Any]]:
    if not programme_ids:
        return []
    with get_session() as db:
        factors = (
            db.query(YearlyExposureFactorRecord)
            .filter(YearlyExposureFactorRecord.programme_id.in_(programme_ids))
            .order_by(YearlyExposureFactorRecord.year.asc())
            .all()
        )
        settings = (
            db.query(ExposureTrendSettingRecord)
            .filter(ExposureTrendSettingRecord.programme_id.in_(programme_ids))
            .all()
        )
        factor_rows = [
            {
                "programmeId": row.programme_id,
                "year": row.year,
                "policyCount": row.policy_count,
                "premiumM": row.premium_m,
                "tivM": row.tiv_m,
                "customFactor": row.custom_factor,
                "currency": row.currency or "USD",
                "sourceFilename": row.source_filename or "",
                "sourceDocument": row.source_document or "",
                "sourcePage": row.source_page or "",
            }
            for row in factors
        ]
        basis = {
            row.programme_id: {"basis": row.basis or "NONE", "referenceYear": row.reference_year} for row in settings
        }
    return [
        {
            "programmeId": programme_id,
            "basis": basis.get(programme_id, {}).get("basis", "NONE"),
            "referenceYear": basis.get(programme_id, {}).get("referenceYear"),
            "rows": [row for row in factor_rows if row["programmeId"] == programme_id],
            "citation": "Yearly Exposure & Trending Factors",
        }
        for programme_id in sorted(programme_ids)
        if any(row["programmeId"] == programme_id for row in factor_rows) or programme_id in basis
    ]


def _recipe_tiv(programme_id: str) -> dict[str, float]:
    with get_session() as db:
        row = db.get(ProgrammeModelRecipeRecord, programme_id)
        raw = row.peril_exposure_tiv_json if row is not None else "{}"
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    parsed: dict[str, float] = {}
    for key, value in data.items():
        try:
            parsed[str(key)] = float(value)
        except (TypeError, ValueError):
            continue
    return parsed


def _county_totals(port: dict[str, Any]) -> dict[str, float]:
    """County totals already stored on a portfolio. A location row is skipped."""
    totals: dict[str, float] = {}
    for key in ("counties", "countyTotals", "county_totals", "byCounty"):
        rows = port.get(key)
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict):
                continue
            if any(field in item for field in ("lat", "latitude", "address", "locationId", "location_id")):
                continue
            tiv = item.get("tivM", item.get("tiv_m"))
            label = item.get("county") or item.get("name")
            if tiv is None or not label:
                continue
            try:
                amount = float(tiv)
            except (TypeError, ValueError):
                continue
            name = str(label)
            totals[name] = round(totals.get(name, 0.0) + amount, 4)
    return totals


def _exposure_aggregate(programme_id: str) -> dict[str, Any]:
    with get_session() as db:
        rows = db.query(ExposureDatabaseRecord).filter(ExposureDatabaseRecord.programme_id == programme_id).all()
        copied = [
            (row.db_name, row.portfolios_json or "[]", row.currency or "USD")
            for row in rows
        ]
    states: dict[str, float] = {}
    counties: dict[str, float] = {}
    total = 0.0
    currency = ""
    database = ""
    currencies: set[str] = set()
    for db_name, raw, stored_currency in copied:
        if portfolios_are_synthetic(raw):
            continue
        try:
            ports = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(ports, list) or not ports:
            continue
        database = db_name
        currency = stored_currency
        currencies.add(stored_currency or "USD")
        for port in ports:
            if not isinstance(port, dict):
                continue
            try:
                tiv = float(port.get("tiv_m") or port.get("tivM") or 0.0)
            except (TypeError, ValueError):
                tiv = 0.0
            total += tiv
            region = str(port.get("state") or port.get("region") or "").strip()
            if region:
                states[region] = round(states.get(region, 0.0) + tiv, 4)
            for name, amount in _county_totals(port).items():
                counties[name] = round(counties.get(name, 0.0) + amount, 4)
    peril = _recipe_tiv(programme_id)
    stored = bool(states or counties or total > 0 or peril)
    if not stored:
        return {
            "programmeId": programme_id,
            "stored": False,
            "note": "No county or state exposure aggregate is stored. Location rows were not read.",
            "citation": "Exposure aggregate",
        }
    if len(currencies) > 1:
        return {
            "programmeId": programme_id,
            "stored": True,
            "database": database,
            "currency": "MIXED",
            "totalTivM": 0.0,
            "byStateOrRegion": {},
            "byCounty": {},
            "perilTivM": {},
            "note": "Exposure spans multiple currencies; totals are not combinable without FX conversion.",
            "citation": "Exposure aggregate",
        }
    return {
        "programmeId": programme_id,
        "stored": True,
        "database": database,
        "currency": currency or "USD",
        "totalTivM": round(total, 4),
        "byStateOrRegion": states,
        "byCounty": counties,
        "perilTivM": peril,
        "note": "County and state totals already stored on the programme. Location rows were not read.",
        "citation": "Exposure aggregate",
    }


def _sim_meta(sim_set_id: str) -> dict[str, Any] | None:
    if not sim_set_id or sim_set_id.startswith(_SYNTH_SIM_PREFIXES):
        return None
    with get_session() as db:
        row = db.get(SimSetRecord, sim_set_id)
        if row is None:
            return None
        try:
            perils = json.loads(row.region_perils_json or "[]")
        except json.JSONDecodeError:
            perils = []
        return {
            "simSetId": row.sim_set_id,
            "name": row.name,
            "sourceFormat": row.source_format,
            "numTrials": row.num_trials,
            "totalEvents": row.total_events,
            "currency": row.currency,
            "regionPerils": perils if isinstance(perils, list) else [],
        }


def _cat_runs(programme_id: str) -> list[dict[str, Any]]:
    with get_session() as db:
        rows = (
            db.query(CatModelRunRecord)
            .filter(CatModelRunRecord.programme_id == programme_id)
            .order_by(CatModelRunRecord.created_at.desc())
            .limit(3)
            .all()
        )
        copied = []
        for row in rows:
            item: dict[str, Any] = {
                "vendor": row.vendor,
                "modelVersion": row.model_version,
                "status": row.status,
                "mode": row.mode,
            }
            if (row.mode or "").lower() != "mock" and row.linked_total_tiv_m is not None:
                item["linkedTotalTivM"] = row.linked_total_tiv_m
            copied.append(item)
    return copied


def _cat_summary(programme: ContractFull, book_row: dict[str, Any]) -> dict[str, Any]:
    metrics: list[dict[str, Any]] = []
    for calc in book_row.get("storedCalcs") or []:
        if not isinstance(calc, dict):
            continue
        picked = {key: calc[key] for key in _CAT_METRIC_KEYS if key in calc}
        if picked:
            metrics.append({"label": calc.get("label") or calc.get("nodeType") or "Stored calc", **picked})
    uploaded = _sim_meta(programme.sim_set_id or "")
    runs = [run for run in _cat_runs(programme.programme_id) if (run.get("mode") or "").lower() != "mock"]
    empty = not metrics and uploaded is None and not runs
    if empty:
        note = "No uploaded YELT or ELT is stored. OEP, AEP, EL, ROL, and tail metrics are not stored."
    elif not metrics:
        note = "Uploaded model metadata is stored. OEP, AEP, EL, ROL, and tail metrics are not stored on the programme."
    else:
        note = ""
    return {
        "programmeId": programme.programme_id,
        "storedMetrics": metrics,
        "uploadedModel": uploaded,
        "runs": runs,
        "empty": empty,
        "note": note,
        "citation": "Cat Modeling",
    }


def _optimizer_results() -> list[dict[str, Any]]:
    try:
        with get_session() as db:
            rows = (
                db.query(
                    OptimizerPortfolioResultRecord.label,
                    OptimizerPortfolioResultRecord.objective,
                    OptimizerPortfolioResultRecord.status,
                    OptimizerPortfolioResultRecord.expected_profit_m,
                    OptimizerPortfolioResultRecord.tvar_250_m,
                    OptimizerPortfolioResultRecord.mean_roc_pct,
                )
                .order_by(OptimizerPortfolioResultRecord.saved_at.desc())
                .limit(5)
                .all()
            )
    except Exception:
        return []
    return [
        {
            "label": row.label,
            "objective": row.objective,
            "status": row.status,
            "expectedProfitM": row.expected_profit_m,
            "tvar250M": row.tvar_250_m,
            "meanRocPct": row.mean_roc_pct,
        }
        for row in rows
    ]


def _retro_summary() -> dict[str, Any]:
    """Stored retro points only. A missing chart is not filled with a default curve."""
    try:
        with get_session() as db:
            rows = db.query(BookRetroCurveRecord.book_id, BookRetroCurveRecord.curves_json).limit(4).all()
            copied = [(row.book_id, row.curves_json or "{}") for row in rows]
    except Exception:
        return {"stored": False, "note": "No retro market curve is stored."}
    books: list[dict[str, Any]] = []
    for book_id, raw in copied:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        aggregate = _curve_points(data.get("aggregate"))
        occurrence = _curve_points(data.get("occurrence"))
        if not aggregate and not occurrence:
            continue
        books.append({"bookId": book_id, "aggregate": aggregate, "occurrence": occurrence})
    if not books:
        return {"stored": False, "note": "No retro market curve is stored."}
    return {"stored": True, "books": books, "citation": "Retro"}


def _curve_points(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    points: list[dict[str, Any]] = []
    for row in rows[:6]:
        if not isinstance(row, dict):
            continue
        points.append(
            {
                "lolPct": row.get("lolPct", row.get("lol_pct")),
                "rolPct": row.get("rolPct", row.get("rol_pct")),
            }
        )
    return points


def _renewal_chain(programme: ContractFull, by_id: dict[str, ContractFull]) -> list[dict[str, Any]]:
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    cursor = programme.prior_contract_id
    while cursor and cursor not in seen:
        seen.add(cursor)
        prior = by_id.get(cursor)
        if prior is None:
            chain.append({"programmeId": cursor, "stored": False})
            break
        chain.append(
            {
                "programmeId": prior.programme_id,
                "label": _label(prior),
                "treatyYear": prior.treaty_year,
                "status": prior.status.value,
                "limitM": float(prior.limit),
                "currency": (prior.currency or "").upper(),
            }
        )
        cursor = prior.prior_contract_id
    return chain


def _deal_terms(programme: ContractFull) -> dict[str, Any]:
    in_use = programme_our_amount(programme)
    terms: dict[str, Any] = {
        "broker": programme.broker,
        "underwriter": programme.underwriter,
        "structure": programme.structure.value,
        "direction": programme.direction.value,
        "instrument": programme.instrument.value,
        "placement": programme.placement.value,
        "inceptionDate": programme.inception_date,
        "expiryDate": programme.expiry_date,
        "hoursClauseHours": programme.hours_clause,
        "brokeragePct": programme.brokerage_pct,
        "writtenLine": programme.written_line,
        "signedLine": programme.signed_line,
        "estimatedSignedLine": programme.estimated_signed_line,
        # Our share of the deal. Empty when the layers have different lines.
        "lineInUse": in_use.share,
        "lineInUseBasis": in_use.basis_label,
        "currency": (programme.currency or "").upper(),
        "renewalPeriod": programme.renewal_period,
        "treatyYear": programme.treaty_year,
        "status": programme.status.value,
        "priorProgrammeId": programme.prior_contract_id,
    }
    note = (programme.profile.inuring_note or "").strip()
    if note:
        terms["inuringNote"] = note
    code = (programme.profile.unique_code or "").strip()
    if code:
        terms["uniqueCode"] = code
    return terms


def _select_files(
    files: list[dict[str, Any]],
    *,
    focus_ids: set[str],
    tokens: list[str],
) -> list[dict[str, Any]]:
    scored: list[tuple[int, bool, dict[str, Any]]] = []
    for item in files:
        focused = item["programmeId"] in focus_ids
        score = _hits(item.get("text") or "", tokens)
        if item["programmeId"] in focus_ids:
            score += 1
        scored.append((score, focused, item))
    scored.sort(key=lambda row: (row[1], row[0]), reverse=True)
    focus_left = _FOCUS_FILE_BUDGET
    global_left = _GLOBAL_FILE_BUDGET
    selected: list[dict[str, Any]] = []
    for score, focused, item in scored:
        if not focused and score <= 0:
            continue
        budget = focus_left if focused else global_left
        picked = select_file_text(item.get("text") or "", tokens if score > 0 else [], budget=budget)
        citation = cite_file(item["filename"], picked["pages"])
        if not picked["text"]:
            if not focused:
                continue
            selected.append(
                {
                    "draftId": item["draftId"],
                    "programmeId": item["programmeId"],
                    "filename": item["filename"],
                    "fileType": item["fileType"],
                    "text": (
                        f"{item['filename']}: stored reading is {picked['omittedChars']} characters "
                        "and was not copied because the prompt budget was used by closer files."
                    ),
                    "omittedChars": picked["omittedChars"],
                    "pages": [],
                    "citation": item["filename"],
                }
            )
            continue
        if focused:
            focus_left = max(0, focus_left - len(picked["text"]))
        else:
            global_left = max(0, global_left - len(picked["text"]))
        selected.append(
            {
                "draftId": item["draftId"],
                "programmeId": item["programmeId"],
                "filename": item["filename"],
                "fileType": item["fileType"],
                "text": picked["text"],
                "omittedChars": picked["omittedChars"],
                "pages": picked["pages"],
                "citation": citation,
            }
        )
    return selected


def _section_matches(body: str, tokens: list[str]) -> bool:
    return bool(tokens) and bool(body.strip()) and _hits(body, tokens) > 0


def build_platform_records(
    programmes: list[ContractFull],
    *,
    book_rows: list[dict[str, Any]],
    question: str,
    focus_ids: set[str],
    screen: str,
) -> dict[str, Any]:
    """Assemble the records. Every session opened here is closed before return."""
    by_id = {programme.programme_id: programme for programme in programmes}
    labels = {programme.programme_id: _label(programme) for programme in programmes}
    tokens = content_tokens(question)
    focus = set(focus_ids) | named_programme_ids(programmes, question)
    book_by_id = {row.get("programmeId"): row for row in book_rows if isinstance(row, dict)}

    memos = _load_memos()
    contract_notes = _load_contract_notes()
    change_notes = _load_change_notes()
    files, ignored_files = _load_files()

    note_sections: list[dict[str, Any]] = []
    note_index: list[dict[str, Any]] = []
    for programme_id, memo in memos.items():
        filled = [section["label"] for section in memo["sections"] if str(section["body"]).strip()]
        if filled:
            note_index.append(
                {
                    "programmeId": programme_id,
                    "label": labels.get(programme_id, programme_id),
                    "sections": filled,
                }
            )
        for section in memo["sections"]:
            body = str(section["body"])
            in_focus = programme_id in focus
            if in_focus or _section_matches(body, tokens):
                if not in_focus and not body.strip():
                    continue
                note_sections.append(
                    {
                        "programmeId": programme_id,
                        "label": labels.get(programme_id, programme_id),
                        "section": section["label"],
                        "body": body,
                        "provider": memo["provider"],
                        "citation": section["citation"],
                        "sourceId": f"uw-memo:{programme_id}:{section['field']}",
                    }
                )
    for note in contract_notes:
        body = note["body"]
        in_focus = note["programmeId"] in focus
        if not body.strip():
            continue
        if in_focus or _hits(body, tokens) > 0:
            note_sections.append(
                {
                    "programmeId": note["programmeId"],
                    "label": labels.get(note["programmeId"], note["programmeId"]),
                    "section": note["category"],
                    "body": body,
                    "provider": note["author"],
                    "citation": f"Programme Notes — {note['category']}",
                    "sourceId": f"note:{note['noteId']}",
                }
            )
    for note in change_notes:
        if note["programmeId"] in focus or _hits(note["body"], tokens) > 0:
            note_sections.append(
                {
                    "programmeId": note["programmeId"],
                    "label": labels.get(note["programmeId"], note["programmeId"]),
                    "section": note["category"],
                    "body": note["body"],
                    "provider": note["status"],
                    "citation": f"Programme Notes — {note['category']}",
                    "sourceId": f"note:{note['noteId']}",
                }
            )

    # Notes that matched by text pull that programme into the same record set.
    for section in note_sections:
        if section["programmeId"]:
            focus.add(section["programmeId"])

    selected_files = _select_files(files, focus_ids=focus, tokens=tokens)
    for item in selected_files:
        if item["programmeId"]:
            focus.add(item["programmeId"])

    claims = _latest_claims(focus, tokens)
    as_if = _as_if_events(focus, tokens)
    yearly = _yearly_exposure(focus)
    exposure = [_exposure_aggregate(programme_id) for programme_id in sorted(focus)]
    cat = [
        _cat_summary(by_id[programme_id], book_by_id.get(programme_id) or {})
        for programme_id in sorted(focus)
        if programme_id in by_id
    ]
    details = []
    for programme_id in sorted(focus):
        programme = by_id.get(programme_id)
        if programme is None:
            continue
        book_row = book_by_id.get(programme_id) or {}
        details.append(
            {
                "programmeId": programme_id,
                "label": _label(programme),
                "dealTerms": _deal_terms(programme),
                "layers": book_row.get("layers") or [],
                "renewalHistory": _renewal_chain(programme, by_id),
                "submissions": [
                    {"filename": item["filename"], "draftId": item["draftId"]}
                    for item in files
                    if item["programmeId"] == programme_id
                ],
            }
        )

    sources = _source_rows(note_sections, selected_files, claims, as_if, yearly, exposure, cat)
    return {
        "screen": screen or "",
        "openProgrammeIds": sorted(focus),
        "underwritingNotes": note_sections,
        "noteIndex": note_index,
        "attachedFiles": selected_files,
        "filesSearched": len(files) + len(ignored_files),
        "claims": claims,
        "asIfEvents": as_if,
        "yearlyExposure": yearly,
        "exposureAggregates": exposure,
        "catSummaries": cat,
        "programmeDetails": details,
        "optimizerResults": _optimizer_results(),
        "retro": _retro_summary(),
        "sources": sources,
        "ignoredFiles": [item for item in ignored_files if item["programmeId"] in focus],
        "readLocationTable": False,
    }


def _source_rows(
    notes: list[dict[str, Any]],
    files: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    as_if: list[dict[str, Any]],
    yearly: list[dict[str, Any]],
    exposure: list[dict[str, Any]],
    cat: list[dict[str, Any]],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(source_id: str, label: str, detail: str) -> None:
        if not source_id or source_id in seen:
            return
        seen.add(source_id)
        rows.append({"id": source_id, "label": label, "detail": detail[:240]})

    for note in notes:
        if not str(note.get("body") or "").strip():
            continue
        add(str(note.get("sourceId") or ""), str(note.get("citation") or "Underwriting Notes"), str(note.get("body") or ""))
    for item in files:
        add(f"file:{item.get('draftId')}", str(item.get("citation") or item.get("filename") or "File"), str(item.get("text") or ""))
    if claims:
        add("claims.ledger", "Claims Ledger", "; ".join(str(item.get("eventName") or "") for item in claims[:6]))
    if as_if:
        add("burn.as-if", "Historical Burn / As-If", "; ".join(str(item.get("eventName") or "") for item in as_if[:6]))
    if yearly:
        add("burn.yearly", "Yearly Exposure & Trending Factors", f"{len(yearly)} programme exposure tables")
    for item in exposure:
        if item.get("stored"):
            add(f"exposure.aggregate:{item.get('programmeId')}", "Exposure aggregate", str(item.get("note") or ""))
    for item in cat:
        if not item.get("empty"):
            add(f"cat.summary:{item.get('programmeId')}", "Cat Modeling", str(item.get("note") or "Stored cat summary"))
    return rows


def render_platform_answer(records: dict[str, Any], *, question: str) -> list[str]:
    """Lines a data-only answer can quote. Empty boxes stay out unless notes were asked for."""
    lines: list[str] = []
    asks_notes = _NOTES_ASK.search(question or "") is not None
    for note in records.get("underwritingNotes") or []:
        body = str(note.get("body") or "").strip()
        citation = str(note.get("citation") or "Underwriting Notes")
        label = str(note.get("label") or "").strip()
        prefix = f"{citation} ({label})" if label else citation
        if body:
            lines.append(f"{prefix}: {body}")
        elif asks_notes:
            lines.append(f"{prefix}: this section is empty.")
    for item in records.get("attachedFiles") or []:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        citation = str(item.get("citation") or item.get("filename") or "File")
        lines.append(f"{citation}: {text}")
    if records.get("ignoredFiles"):
        names = ", ".join(str(item.get("filename") or "") for item in records["ignoredFiles"][:8] if item.get("filename"))
        if names:
            lines.append(f"Ignored files were left out of the reading: {names}.")
    for claim in records.get("claims") or []:
        amount = claim.get("groundUpLoss")
        amount_text = f" ground-up {amount} million {claim.get('currency') or ''}".rstrip() if amount is not None else ""
        lines.append(
            "Claims Ledger: "
            f"{claim.get('claimNo') or claim.get('claimId')} {claim.get('eventName') or ''} "
            f"status {claim.get('status') or 'unknown'}{amount_text}."
        )
    for event in records.get("asIfEvents") or []:
        lines.append(
            "Historical Burn / As-If: "
            f"{event.get('year')} {event.get('eventName')} {event.get('region')}-{event.get('peril')} "
            f"ground-up {event.get('groundUpLoss')}."
        )
    for table in records.get("yearlyExposure") or []:
        if not table.get("rows"):
            continue
        bits = [
            f"{row.get('year')}: TIV {row.get('tivM')} premium {row.get('premiumM')} policies {row.get('policyCount')}"
            for row in table["rows"][:12]
        ]
        lines.append(
            "Yearly Exposure & Trending Factors: "
            f"basis {table.get('basis') or 'NONE'}. " + "; ".join(bits) + "."
        )
    for item in records.get("exposureAggregates") or []:
        if not item.get("stored"):
            if _EXPOSURE_ASK.search(question or ""):
                lines.append(str(item.get("note") or "No county or state exposure aggregate is stored."))
            continue
        states = item.get("byStateOrRegion") or {}
        counties = item.get("byCounty") or {}
        state_text = ", ".join(f"{name} {amount}" for name, amount in states.items()) or "none stored"
        county_text = ", ".join(f"{name} {amount}" for name, amount in counties.items()) or "none stored"
        lines.append(
            "Exposure aggregate: "
            f"total TIV {item.get('totalTivM')} {item.get('currency') or ''}. "
            f"By state or region: {state_text}. By county: {county_text}. "
            "Location rows were not read."
        )
    for item in records.get("catSummaries") or []:
        uploaded = item.get("uploadedModel") or {}
        metrics = item.get("storedMetrics") or []
        if item.get("empty") and _CAT_ASK.search(question or "") is None and not uploaded and not metrics:
            continue
        if item.get("empty"):
            if _CAT_ASK.search(question or ""):
                lines.append(f"Cat Modeling: {item.get('note')}")
            continue
        parts = [str(item.get("note") or "").strip()]
        if uploaded:
            parts.append(
                f"{uploaded.get('name') or uploaded.get('simSetId')} "
                f"{uploaded.get('sourceFormat')} {uploaded.get('numTrials')} trials "
                f"{uploaded.get('totalEvents')} events."
            )
        for metric in metrics:
            parts.append(str(metric))
        lines.append("Cat Modeling: " + " ".join(part for part in parts if part))
    for detail in records.get("programmeDetails") or []:
        layers = detail.get("layers") or []
        if not layers:
            continue
        rendered = []
        for layer in layers[:8]:
            if not isinstance(layer, dict):
                continue
            limit = layer.get("occLimit", layer.get("aggLimit", layer.get("limit")))
            attachment = layer.get("occAttachment", layer.get("aggAttachment", layer.get("attachment")))
            bits = [str(layer.get("label") or layer.get("nodeType") or "Layer")]
            if limit is not None:
                bits.append(f"limit {limit}")
            if attachment is not None:
                bits.append(f"attachment {attachment}")
            rendered.append(" ".join(bits))
        if rendered:
            lines.append(f"Layers ({detail.get('label')}): " + "; ".join(rendered) + ".")
        history = detail.get("renewalHistory") or []
        if history:
            lines.append(
                "Renewal history: "
                + "; ".join(
                    f"{item.get('label') or item.get('programmeId')} {item.get('treatyYear') or ''} {item.get('status') or ''}".strip()
                    for item in history[:6]
                )
                + "."
            )
    retro = records.get("retro") or {}
    if retro.get("stored") and re.search(r"\bretro\b", question or "", re.IGNORECASE):
        lines.append("Retro: stored market curve points are on the platform.")
    return lines
