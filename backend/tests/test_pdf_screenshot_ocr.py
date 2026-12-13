"""Screenshot PDFs have no text layer. OCR must supply the excerpt notes draft from.

The PDF in these tests is generated here. It is not a customer file.
"""

from __future__ import annotations

import io
import json
import uuid

from pypdf import PdfReader

from app.db.database import get_session
from app.db.models import AiNoteDraftRecord, SubmissionDraftRecord
from app.models.phase1 import ContractCreate
from app.services.contracts import ContractStore
from app.services.intake import intake_files_dir
from app.services.intake_parsers import parse_submission_bytes
from app.services.kraken_ask import FALLBACK_OPENING, refresh_notes_for_new_file
from app.services.lineage import LineageRegistry
from app.services.llm_router import SECTION_KEYS, AiSettingsUpdateRequest, save_ai_settings

_COMPANY = "Harbourline Mutual"


def _screenshot_pdf(company: str) -> bytes:
    """One-page PDF whose only content is an image of the company name."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1400, 360), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=48)
    draw.text((40, 120), f"Cedent: {company}", fill="black", font=font)
    buf = io.BytesIO()
    image.save(buf, format="PDF")
    return buf.getvalue()


def _text_pdf(lines: list[str]) -> bytes:
    escaped = []
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped.append(f"({safe}) Tj T*")
    stream = f"BT /F1 12 Tf 50 750 Td 16 TL {' '.join(escaped)} ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("latin-1")
    )
    return bytes(out)


def _plain_text(raw: bytes) -> str:
    reader = PdfReader(io.BytesIO(raw))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _forbid_location_reads(monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise AssertionError("location rows were read")

    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", _boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", _boom)
    monkeypatch.setattr("app.exposure.catalog.anchor_state_tiv", _boom)
    monkeypatch.setattr("app.exposure.catalog.build_client_exposure_detail", _boom)
    monkeypatch.setattr("app.exposure.shape_tiv._query_locations_for_counties", _boom)
    monkeypatch.setattr("app.services.kraken_ask.anchor_state_tiv", _boom)


def test_image_only_pdf_excerpt_is_the_company_name_in_the_picture():
    raw = _screenshot_pdf(_COMPANY)
    assert _COMPANY not in _plain_text(raw)

    parsed = parse_submission_bytes(raw, filename="harbourline_partial.pdf")

    assert parsed.extracted.cedent_name == _COMPANY
    assert _COMPANY in parsed.extracted.raw_excerpt
    assert "25" not in parsed.extracted.raw_excerpt


def test_text_pdf_uses_its_text_layer(monkeypatch):
    def boom(_page):
        raise AssertionError("OCR ran on a page that already has text")

    monkeypatch.setattr("app.services.intake_parsers._ocr_page_images", boom)
    sentence = "Cedent: Pelican Bay Assurance writes a Florida wind programme on this slip."
    parsed = parse_submission_bytes(_text_pdf([sentence]), filename="pelican_slip.pdf")
    assert "Pelican Bay Assurance" in parsed.extracted.raw_excerpt


def test_notes_draft_from_a_stored_screenshot_when_the_excerpt_was_empty(monkeypatch):
    _forbid_location_reads(monkeypatch)
    seen: list[dict] = []

    def _no_provider(*, system_prompt, user_payload, timeout_s=22.0):
        del system_prompt, timeout_s
        seen.append(user_payload)
        return None, "DATA_SYNTHESIS", "actuarial-deterministic-v1"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", _no_provider)
    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])

    raw = _screenshot_pdf(_COMPANY)
    assert _COMPANY not in _plain_text(raw)

    programme_id = f"prog-ocr-{uuid.uuid4().hex[:8]}"
    draft_id = f"sub-ocr-{uuid.uuid4().hex[:8]}"
    source_hash = f"hash-{draft_id}"
    store = ContractStore()
    store.create_contract(
        ContractCreate(
            programme_id=programme_id,
            cedent_name="Placeholder Cedent",
            programme_name="Partial XL",
            limit=25.0,
        ),
        LineageRegistry(persist=False),
        record_lineage=False,
    )
    (intake_files_dir() / f"{draft_id}.pdf").write_bytes(raw)
    with get_session() as db:
        db.add(
            SubmissionDraftRecord(
                draft_id=draft_id,
                door="DROP_IN",
                status="CONFIRMED",
                target_programme_id=programme_id,
                confirmed_programme_id=programme_id,
                source_filename="partial_submission.pdf",
                source_file_type="PDF",
                source_ref="partial_submission.pdf",
                source_hash=source_hash,
                extracted_json=json.dumps({"rawExcerpt": "", "cedentName": ""}),
            )
        )
        db.commit()

    save_ai_settings(
        AiSettingsUpdateRequest(
            section_modes={key: "ON_NEW_FILES" if key == "EXECUTIVE_SUMMARY" else "OFF" for key in SECTION_KEYS},
            section_instructions={},
        )
    )
    try:
        created = refresh_notes_for_new_file(programme_id, source_hash, store)
        assert created
        with get_session() as db:
            note = db.get(AiNoteDraftRecord, created[0])
            stored = db.get(SubmissionDraftRecord, draft_id)
        assert note is not None and stored is not None
        assert note.body.startswith(FALLBACK_OPENING)
        assert _COMPANY in note.body
        assert "Placeholder" not in note.body
        assert "25" not in note.body
        saved = json.loads(stored.extracted_json)
        assert _COMPANY in saved["rawExcerpt"]
        assert seen
        assert _COMPANY in seen[0]["submissionFiles"][0]["excerpt"]
        assert "25" not in seen[0]["submissionFiles"][0]["excerpt"]
    finally:
        save_ai_settings(
            AiSettingsUpdateRequest(
                section_modes={key: "OFF" for key in SECTION_KEYS},
                section_instructions={},
            )
        )
