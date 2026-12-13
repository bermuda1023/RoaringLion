"""Screenshot PDFs are read by the configured provider, not a separate OCR engine.

The PDF in these tests is generated here. It is not a customer file.
The provider reply is mocked. Nothing calls the live API.
"""

from __future__ import annotations

import base64
import io
import json
import uuid

from pypdf import PdfReader

from app.db.database import get_session
from app.db.models import AiNoteDraftRecord, SubmissionDraftRecord
from app.models.phase1 import ContractCreate
from app.services.contracts import ContractStore
from app.services.intake import intake_files_dir
from app.services.intake_parsers import PICTURES_UNREAD_NO_KEY, parse_submission_bytes
from app.services.kraken_ask import FALLBACK_OPENING, refresh_notes_for_new_file
from app.services.lineage import LineageRegistry
from app.services.llm_router import GROK_BASE_URL, SECTION_KEYS, AiSettingsUpdateRequest, save_ai_settings

_DRAWN = "Harbourline Mutual"
_READING = "Cedent: Northwind Assurance"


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


def _embedded_jpeg(raw: bytes) -> bytes:
    image = PdfReader(io.BytesIO(raw)).pages[0].images[0]
    data = bytes(image.data)
    assert data.startswith(b"\xff\xd8\xff")
    return data


def _forbid_location_reads(monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise AssertionError("location rows were read")

    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", _boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", _boom)
    monkeypatch.setattr("app.exposure.catalog.anchor_state_tiv", _boom)
    monkeypatch.setattr("app.exposure.catalog.build_client_exposure_detail", _boom)
    monkeypatch.setattr("app.exposure.shape_tiv._query_locations_for_counties", _boom)
    monkeypatch.setattr("app.services.kraken_ask.anchor_state_tiv", _boom)


def _clear_settings() -> None:
    save_ai_settings(
        AiSettingsUpdateRequest(
            provider="AUTO",
            model="",
            api_key="",
            section_modes={key: "OFF" for key in SECTION_KEYS},
            section_instructions={},
        )
    )


class _Response:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def _mock_provider(monkeypatch, jpeg: bytes) -> list[dict]:
    """Mock the existing chat call. Picture requests return the reading. Nothing else is answered."""
    calls: list[dict] = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers or {}, "body": json or {}, "timeout": timeout})
        content = ((json or {}).get("messages") or [{}, {}])[-1].get("content")
        if isinstance(content, list) and any(part.get("type") == "image_url" for part in content if isinstance(part, dict)):
            return _Response(200, {"choices": [{"message": {"content": _READING}}]})
        return _Response(503, {})

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    return calls


def _assert_page_image_was_sent(call: dict, jpeg: bytes) -> None:
    assert call["url"] == f"{GROK_BASE_URL}/chat/completions"
    assert call["headers"].get("Authorization") == "Bearer xai-test-key"
    messages = call["body"]["messages"]
    assert _DRAWN not in messages[0]["content"]
    assert "Northwind" not in messages[0]["content"]
    content = messages[1]["content"]
    assert isinstance(content, list)
    assert _DRAWN not in content[0]["text"]
    assert "Northwind" not in content[0]["text"]
    image = next(part for part in content if part.get("type") == "image_url")
    encoded = image["image_url"]["url"].split(",", 1)[1]
    assert base64.b64decode(encoded) == jpeg


def test_screenshot_excerpt_is_the_mocked_vision_reading(monkeypatch):
    raw = _screenshot_pdf(_DRAWN)
    assert _DRAWN not in _plain_text(raw)
    jpeg = _embedded_jpeg(raw)
    calls = _mock_provider(monkeypatch, jpeg)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="harbourline_partial.pdf")
    finally:
        _clear_settings()

    assert len(calls) == 1
    _assert_page_image_was_sent(calls[0], jpeg)
    assert parsed.extracted.raw_excerpt == _READING
    assert parsed.extracted.cedent_name == "Northwind Assurance"
    assert _DRAWN not in parsed.extracted.raw_excerpt
    assert "25" not in parsed.extracted.raw_excerpt


def test_screenshot_without_a_saved_key_says_the_pictures_were_not_read(monkeypatch):
    raw = _screenshot_pdf(_DRAWN)

    def boom(*_args, **_kwargs):
        raise AssertionError("the provider was called without a saved key")

    monkeypatch.setattr("app.services.llm_router.httpx.post", boom)
    save_ai_settings(AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="", section_instructions={}))
    try:
        parsed = parse_submission_bytes(raw, filename="harbourline_partial.pdf")
    finally:
        _clear_settings()

    assert parsed.extracted.raw_excerpt == PICTURES_UNREAD_NO_KEY
    assert _DRAWN not in parsed.extracted.raw_excerpt
    assert "Northwind" not in parsed.extracted.raw_excerpt
    assert PICTURES_UNREAD_NO_KEY in parsed.extracted.warnings


def test_text_pdf_is_not_sent_to_the_provider(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("a text page was sent to the provider")

    monkeypatch.setattr("app.services.llm_router.httpx.post", boom)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    sentence = "Cedent: Pelican Bay Assurance writes a Florida wind programme on this slip."
    try:
        parsed = parse_submission_bytes(_text_pdf([sentence]), filename="pelican_slip.pdf")
    finally:
        _clear_settings()
    assert "Pelican Bay Assurance" in parsed.extracted.raw_excerpt


def test_notes_draft_from_the_mocked_vision_reading(monkeypatch):
    _forbid_location_reads(monkeypatch)
    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    raw = _screenshot_pdf(_DRAWN)
    jpeg = _embedded_jpeg(raw)
    calls = _mock_provider(monkeypatch, jpeg)

    programme_id = f"prog-vision-{uuid.uuid4().hex[:8]}"
    draft_id = f"sub-vision-{uuid.uuid4().hex[:8]}"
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
            provider="GROK",
            model="grok-4",
            api_key="xai-test-key",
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
        assert "Northwind Assurance" in note.body
        assert _DRAWN not in note.body
        assert "Placeholder" not in note.body
        assert "25" not in note.body
        assert "No figure was invented." in note.body
        saved = json.loads(stored.extracted_json)
        assert saved["rawExcerpt"] == _READING
        picture_calls = [
            call
            for call in calls
            if isinstance(call["body"].get("messages", [{}, {}])[-1].get("content"), list)
        ]
        assert len(picture_calls) == 1
        _assert_page_image_was_sent(picture_calls[0], jpeg)
    finally:
        _clear_settings()
