"""Screenshot PDFs are read by the configured provider, not a separate OCR engine.

The PDF in these tests is generated here. It is not a customer file.
The provider reply is mocked. Nothing calls the live API.
"""

from __future__ import annotations

import base64
import io
import json
import uuid

import httpx
from pypdf import PdfReader

from app.db.database import get_session
from app.db.models import AiNoteDraftRecord, SubmissionDraftRecord
from app.models.phase1 import ContractCreate
from app.services.contracts import ContractStore
from app.services.intake import intake_files_dir
from app.services.intake_gate import wait_for_note_refresh
from app.services.intake_parsers import (
    FIELDS_UNREAD_NO_KEY,
    PICTURES_UNREAD_NO_KEY,
    _READING_NOTE,
    parse_submission_bytes,
)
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
    assert set(image["image_url"]) == {"url"}
    assert image["image_url"]["url"].startswith("data:image/")
    encoded = image["image_url"]["url"].split(",", 1)[1]
    decoded = base64.b64decode(encoded)
    assert decoded.startswith(b"\xff\xd8\xff")
    assert jpeg.startswith(b"\xff\xd8\xff")
    from PIL import Image

    opened = Image.open(io.BytesIO(decoded))
    assert max(opened.size) <= 1700
    opened.close()
    assert isinstance(call["timeout"], httpx.Timeout)
    assert call["timeout"].read is None
    assert call["timeout"].connect == 30.0
    assert "temperature" not in call["body"]
    assert "response_format" not in call["body"]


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
    assert parsed.extracted.raw_excerpt == f"[Page 1]\n{_READING}"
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
    lines = [
        "Cedent: Pelican Bay Assurance",
        "Programme: Gulf Wind",
        "Inception: 2027-01-01",
        "Region: Florida wind",
        "Layer 1: 10m xs 20m",
    ]
    try:
        parsed = parse_submission_bytes(_text_pdf(lines), filename="pelican_slip.pdf")
    finally:
        _clear_settings()
    assert parsed.extracted.cedent_name == "Pelican Bay Assurance"
    assert parsed.extracted.layers[0].limit == 10.0


def test_notes_draft_from_the_mocked_vision_reading(monkeypatch):
    _forbid_location_reads(monkeypatch)
    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    raw = _screenshot_pdf(_DRAWN)
    calls = _mock_provider(monkeypatch, b"")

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
                extracted_json=json.dumps({"rawExcerpt": _READING, "cedentName": "Northwind Assurance"}),
                graph_json=json.dumps(
                    {"graphId": f"g-{draft_id}", "name": "partial_submission.pdf", "nodes": [], "edges": []}
                ),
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
        assert (saved.get("rawExcerpt") or saved.get("raw_excerpt")) == _READING
        assert (saved.get("cedentName") or saved.get("cedent_name")) == "Northwind Assurance"
        picture_calls = [
            call
            for call in calls
            if isinstance(call["body"].get("messages", [{}, {}])[-1].get("content"), list)
        ]
        assert picture_calls == []
    finally:
        _clear_settings()


def _mock_structured(monkeypatch) -> list[dict]:
    """Image calls return a reading. Text calls return the same reading when the file has no pictures."""
    calls: list[dict] = []
    answer = "Cedent: Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10."
    payload = {
        "answer": answer,
        "cedentName": "Northwind Assurance",
        "programmeName": "Gulf Wind",
        "layers": [
            {"layerCode": "L1", "limit": 40, "attachment": 10, "depositPremium": 7},
            {"layerCode": "L9", "limit": 25, "attachment": 5, "depositPremium": 1},
        ],
    }

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers or {}, "body": json or {}, "timeout": timeout})
        encoded = __import__("json").dumps(payload)
        return _Response(200, {"choices": [{"message": {"content": encoded}}]})

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    return calls


def test_provider_json_fills_visible_fields_and_drops_figures_not_in_the_reading(monkeypatch):
    raw = _screenshot_pdf(_DRAWN)
    calls = _mock_structured(monkeypatch)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="harbourline_partial.pdf")
    finally:
        _clear_settings()
    assert calls
    content = calls[0]["body"]["messages"][-1]["content"]
    request_text = content[0]["text"] if isinstance(content, list) else str(content)
    assert _DRAWN not in request_text
    assert "25" not in request_text
    assert parsed.extracted.cedent_name == "Northwind Assurance"
    assert parsed.extracted.programme_name == "Gulf Wind"
    assert len(parsed.extracted.layers) == 1
    assert parsed.extracted.layers[0].limit == 40
    assert parsed.extracted.layers[0].attachment == 10
    assert parsed.extracted.layers[0].deposit_premium == 0
    assert "25" not in parsed.extracted.raw_excerpt
    assert _READING_NOTE in parsed.extracted.warnings


def test_spreadsheet_and_text_use_the_same_reading(monkeypatch):
    import openpyxl

    _mock_structured(monkeypatch)
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["Narrative", "Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10."])
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    prose = b"Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.\n"
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        excel = parse_submission_bytes(buf.getvalue(), filename="schedule.xlsx")
        text = parse_submission_bytes(prose, filename="slip.txt")
    finally:
        _clear_settings()
    for parsed in (excel, text):
        assert parsed.extracted.cedent_name == "Northwind Assurance"
        assert parsed.extracted.layers[0].limit == 40
        assert all(layer.limit != 25 for layer in parsed.extracted.layers)


def test_mixed_pdf_keeps_the_text_layer_and_reads_the_picture(monkeypatch):
    from pypdf import PdfReader, PdfWriter

    calls = _mock_structured(monkeypatch)
    text = _text_pdf(
        [
            "Cedent: Pelican Bay Assurance",
            "Programme: Gulf Wind",
            "Inception: 2027-01-01",
            "Region: Florida wind",
        ]
    )
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(text)))
    writer.append(PdfReader(io.BytesIO(_screenshot_pdf(_DRAWN))))
    mixed = io.BytesIO()
    writer.write(mixed)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(mixed.getvalue(), filename="mixed.pdf")
    finally:
        _clear_settings()
    assert calls
    assert parsed.extracted.cedent_name == "Pelican Bay Assurance"
    assert parsed.extracted.layers[0].limit == 40
    assert all(layer.limit != 25 for layer in parsed.extracted.layers)


def test_text_without_a_key_reports_the_gap_and_does_not_invent(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("the provider was called without a saved key")

    monkeypatch.setattr("app.services.llm_router.httpx.post", boom)
    save_ai_settings(AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="", section_instructions={}))
    try:
        parsed = parse_submission_bytes(
            b"Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.\n",
            filename="slip.txt",
        )
    finally:
        _clear_settings()
    assert parsed.extracted.raw_excerpt
    assert "Northwind Assurance" not in parsed.extracted.cedent_name
    assert parsed.extracted.layers == []
    assert FIELDS_UNREAD_NO_KEY in parsed.extracted.warnings


def test_retry_keeps_a_manual_edit_and_fills_the_unread_fields(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    raw = _screenshot_pdf(_DRAWN)
    _clear_settings()
    first = client.post("/api/intake/drop-in", files={"file": ("shot.pdf", raw, "application/pdf")})
    assert first.status_code == 200, first.text
    draft = first.json()
    assert PICTURES_UNREAD_NO_KEY in draft["extracted"]["warnings"]
    patched = client.patch(
        f"/api/intake/drafts/{draft['draftId']}",
        json={"extracted": {**draft["extracted"], "cedentName": "Manual Cedent"}},
    )
    assert patched.status_code == 200, patched.text
    _mock_structured(monkeypatch)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        second = client.post("/api/intake/drop-in", files={"file": ("shot.pdf", raw, "application/pdf")})
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["draftId"] == draft["draftId"]
        assert body["reusedExisting"] is False
        assert body["extracted"]["cedentName"] == "Manual Cedent"
        assert body["extracted"]["programmeName"] == "Gulf Wind"
        assert body["extracted"]["layers"][0]["limit"] == 40
        assert all(layer["limit"] != 25 for layer in body["extracted"]["layers"])
        assert "Re-read the stored file into this draft." in body["extracted"]["warnings"]
    finally:
        wait_for_note_refresh()
        _clear_settings()
        client.post(f"/api/intake/drafts/{draft['draftId']}/discard")


def test_two_files_are_quoted_together_and_an_edited_note_stays(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    _forbid_location_reads(monkeypatch)
    client = TestClient(app)
    created = client.post(
        "/api/contracts",
        json={"cedentName": "Placeholder Cedent", "programmeName": "Partial XL", "limit": 25},
    )
    assert created.status_code == 200, created.text
    programme_id = created.json()["programmeId"]
    slip = _text_pdf(
        [
            "Cedent: Pelican Bay Assurance",
            "Programme: Gulf Wind",
            "Inception: 2027-01-01",
            "Region: Florida wind",
            "Layer 1: 10m xs 20m",
        ]
    )
    text_drop = client.post(
        "/api/intake/drop-in",
        data={"programme_id": programme_id},
        files={"file": ("pelican_slip.pdf", slip, "application/pdf")},
    )
    assert text_drop.status_code == 200, text_drop.text
    assert text_drop.json()["extracted"]["cedentName"] == "Pelican Bay Assurance"

    calls: list[dict] = []
    answer = "Cedent: Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10."

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"body": json or {}})
        content = ((json or {}).get("messages") or [{}, {}])[-1].get("content")
        text = content if isinstance(content, str) else ""
        if "submissionFiles" in text:
            return _Response(503, {})
        return _Response(200, {"choices": [{"message": {"content": json_lib_answer(answer)}}]})

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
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
        shot = client.post(
            "/api/intake/drop-in",
            data={"programme_id": programme_id},
            files={"file": ("shot.pdf", _screenshot_pdf(_DRAWN), "application/pdf")},
        )
        assert shot.status_code == 200, shot.text
        assert shot.json()["extracted"]["cedentName"] == "Northwind Assurance"
        assert shot.json()["extracted"]["layers"][0]["limit"] == 40
        wait_for_note_refresh()
        listed = client.get("/api/ai/drafts", params={"programmeId": programme_id, "status": "PENDING_REVIEW"})
        assert listed.status_code == 200, listed.text
        note = next(item for item in listed.json() if item["section"] == "EXECUTIVE_SUMMARY")
        assert "Northwind Assurance" in note["body"]
        assert "Pelican Bay Assurance" in note["body"]
        assert "Placeholder" not in note["body"]
        assert "25" not in note["body"]
        edited = "Underwriter kept this sentence about the submission."
        patched = client.patch(f"/api/ai/drafts/{note['draftId']}", json={"body": edited})
        assert patched.status_code == 200, patched.text
        refresh_notes_for_new_file(programme_id, shot.json()["sourceHash"], ContractStore())
        again = client.get(f"/api/ai/drafts/{note['draftId']}")
        assert again.json()["body"] == edited
        extra = client.post(
            "/api/intake/drop-in",
            data={"programme_id": programme_id},
            files={"file": ("extra.txt", b"Cedent: Pelican Bay Assurance\nProgramme: Gulf Wind\n", "text/plain")},
        )
        assert extra.status_code == 200, extra.text
        wait_for_note_refresh()
        kept = client.get(f"/api/ai/drafts/{note['draftId']}")
        assert kept.json()["status"] == "PENDING_REVIEW"
        assert kept.json()["body"] == edited
        pending = client.get("/api/ai/drafts", params={"programmeId": programme_id, "status": "PENDING_REVIEW"})
        summaries = [item for item in pending.json() if item["section"] == "EXECUTIVE_SUMMARY"]
        assert [item["draftId"] for item in summaries] == [note["draftId"]]
    finally:
        wait_for_note_refresh()
        _clear_settings()


def _stack_pdfs(parts: list[bytes]) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for part in parts:
        writer.append(PdfReader(io.BytesIO(part)))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _large_jpeg_page() -> tuple[bytes, int]:
    """One screenshot page whose embedded JPEG is larger than the old 1.5 MB skip."""
    import os

    from PIL import Image

    side = 1800
    image = Image.frombytes("L", (side, side), os.urandom(side * side)).convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="PDF")
    raw = buf.getvalue()
    embedded = len(_embedded_jpeg(raw))
    assert embedded > 1_500_000
    return raw, embedded


def _request_pages(call: dict) -> list[int]:
    content = call["body"]["messages"][1]["content"]
    text = content[0]["text"] if isinstance(content, list) else content
    return list(json.loads(text)["pages"])


def _request_images(call: dict) -> list[bytes]:
    content = call["body"]["messages"][1]["content"]
    blobs: list[bytes] = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "image_url":
            blobs.append(base64.b64decode(part["image_url"]["url"].split(",", 1)[1]))
    return blobs


def _mock_pages(monkeypatch, answers_for) -> list[dict]:
    """answers_for(pages) returns the message content, or None to fail the call."""
    calls: list[dict] = []

    def fake_post(url, headers=None, json=None, timeout=None):
        import json as json_lib

        calls.append({"url": url, "headers": headers or {}, "body": json or {}, "timeout": timeout})
        content = ((json or {}).get("messages") or [{}, {}])[-1].get("content")
        text = content[0]["text"] if isinstance(content, list) else ""
        pages = list(json_lib.loads(text).get("pages") or [])
        reply = answers_for(pages)
        if reply is None:
            return _Response(503, {})
        return _Response(200, {"choices": [{"message": {"content": reply}}]})

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    return calls


def test_pages_past_eight_and_over_one_megabyte_are_read_through_intake(monkeypatch):
    """A picture after page eight, and a picture over 1.5 MB, still fills the draft."""
    from fastapi.testclient import TestClient

    from app.main import app

    large_pdf, original_bytes = _large_jpeg_page()
    raw = _stack_pdfs([*[_screenshot_pdf(f"Page {number}") for number in range(1, 9)], large_pdf])

    def answers_for(pages: list[int]) -> str:
        if 9 in pages:
            return json_lib_answer("Cedent: Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.")
        return "No figures on this page."

    calls = _mock_pages(monkeypatch, answers_for)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    client = TestClient(app)
    try:
        response = client.post("/api/intake/drop-in", files={"file": ("many.pdf", raw, "application/pdf")})
    finally:
        wait_for_note_refresh()
        _clear_settings()
    assert response.status_code == 200, response.text
    body = response.json()
    sent_pages = [page for call in calls for page in _request_pages(call)]
    assert sorted(sent_pages) == list(range(1, 10))
    late = next(call for call in calls if 9 in _request_pages(call))
    late_images = _request_images(late)
    assert len(late_images) == 1
    assert all(len(_request_pages(call)) == 1 for call in calls)
    assert all(isinstance(call["timeout"], httpx.Timeout) and call["timeout"].read is None for call in calls)
    assert all("temperature" not in call["body"] and "response_format" not in call["body"] for call in calls)
    assert late_images[0].startswith(b"\xff\xd8\xff")
    assert len(late_images[0]) < 1_500_000
    assert len(late_images[0]) < original_bytes
    extracted = body["extracted"]
    assert extracted["cedentName"] == "Northwind Assurance"
    assert extracted["programmeName"] == "Gulf Wind"
    assert extracted["layers"][0]["limit"] == 40
    assert extracted["layers"][0]["attachment"] == 10
    assert extracted["layers"][0]["depositPremium"] == 0
    assert all(layer["limit"] != 25 for layer in extracted["layers"])
    assert not any("Page 9" in warning or "Pages 9" in warning for warning in extracted["warnings"])
    client.post(f"/api/intake/drafts/{body['draftId']}/discard")


def test_a_failed_batch_is_named_and_a_later_page_is_still_read(monkeypatch):
    large_pdf, _original = _large_jpeg_page()
    raw = _stack_pdfs([*[_screenshot_pdf(f"Page {number}") for number in range(1, 9)], large_pdf])

    def answers_for(pages: list[int]) -> str | None:
        if pages and set(pages) <= {5, 6, 7, 8}:
            return None
        if 9 in pages:
            return json_lib_answer("Cedent: Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.")
        return "No figures on this page."

    calls = _mock_pages(monkeypatch, answers_for)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="many.pdf")
    finally:
        _clear_settings()
    assert parsed.extracted.cedent_name == "Northwind Assurance"
    assert parsed.extracted.layers[0].limit == 40
    assert all(len(_request_pages(call)) == 1 for call in calls)
    assert "Pages 5-8 were not read because the AI call failed: HTTP 503." in parsed.extracted.warnings
    assert not any("Page 9" in warning for warning in parsed.extracted.warnings)


def test_pages_past_the_cap_are_named(monkeypatch):
    monkeypatch.setattr("app.services.intake_parsers._MAX_PICTURE_PAGES", 2)
    raw = _stack_pdfs([_screenshot_pdf(f"Page {number}") for number in range(1, 4)])
    calls = _mock_pages(monkeypatch, lambda pages: "No figures on this page.")
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="three.pdf")
    finally:
        _clear_settings()
    sent = [page for call in calls for page in _request_pages(call)]
    assert sorted(sent) == [1, 2]
    assert "Page 3 was not read. Only the first 2 pages are sent." in parsed.extracted.warnings


def test_a_picture_too_large_to_decode_is_named_and_not_loaded(monkeypatch):
    import struct
    import zlib

    from app.services import intake_parsers

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 20000, 20000, 8, 2, 0, 0, 0)
    bomb = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")
    bomb = bomb + b"\x00" * (1_600_000 - len(bomb))
    assert intake_parsers._downscale_image(bomb) == "too-large"

    large_pdf, _original = _large_jpeg_page()
    raw = _stack_pdfs([large_pdf, _screenshot_pdf(_DRAWN)])

    real_downscale = intake_parsers._downscale_image

    def refuse_oversized(blob: bytes):
        if len(blob) > 1_500_000:
            return "too-large"
        return real_downscale(blob)

    monkeypatch.setattr(intake_parsers, "_downscale_image", refuse_oversized)

    def answers_for(pages: list[int]) -> str:
        if 2 in pages:
            return json_lib_answer("Cedent: Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.")
        return "No figures on this page."

    calls = _mock_pages(monkeypatch, answers_for)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="broken.pdf")
    finally:
        _clear_settings()
    assert parsed.extracted.cedent_name == "Northwind Assurance"
    assert (
        "Page 1 was not read because the picture is too large to decode within the memory limit."
        in parsed.extracted.warnings
    )
    sent = [page for call in calls for page in _request_pages(call)]
    assert sent == [2]


def _drop_provider_env(monkeypatch) -> None:
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "XAI_API_KEY",
        "ROARING_LION_OPENAI_API_KEY",
        "ROARING_LION_ANTHROPIC_API_KEY",
        "ROARING_LION_GEMINI_API_KEY",
        "ROARING_LION_AI_PROVIDER",
        "ROARING_LION_AI_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_an_environment_key_fills_fields_when_nothing_is_saved(monkeypatch):
    _drop_provider_env(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-intake-key")
    calls: list[str] = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        assert (headers or {}).get("Authorization") == "Bearer sk-env-intake-key"
        return _Response(
            200,
            {"choices": [{"message": {"content": '{"answer": "Cedent: Northwind Assurance"}'}}]},
        )

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    _clear_settings()
    try:
        parsed = parse_submission_bytes(
            b"Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.\n",
            filename="slip.txt",
        )
    finally:
        _clear_settings()
    assert calls
    assert FIELDS_UNREAD_NO_KEY not in parsed.extracted.warnings
    assert "pictures were not read" not in " ".join(parsed.extracted.warnings).lower()


def test_auto_without_any_key_says_no_key_is_configured(monkeypatch):
    _drop_provider_env(monkeypatch)

    def boom(*_args, **_kwargs):
        raise AssertionError("the provider was called without a key")

    monkeypatch.setattr("app.services.llm_router.httpx.post", boom)
    _clear_settings()
    try:
        parsed = parse_submission_bytes(
            b"Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.\n",
            filename="slip.txt",
        )
    finally:
        _clear_settings()
    assert FIELDS_UNREAD_NO_KEY in parsed.extracted.warnings
    assert "no AI key is configured" in FIELDS_UNREAD_NO_KEY


def test_a_text_pdf_names_pages_and_characters_that_were_cut(monkeypatch):
    _drop_provider_env(monkeypatch)

    def boom(*_args, **_kwargs):
        raise AssertionError("a capped text page was sent to the provider")

    monkeypatch.setattr("app.services.llm_router.httpx.post", boom)
    line = "Cedent Northwind Assurance writes a Gulf wind programme with a stated limit and attachment."
    _clear_settings()
    try:
        monkeypatch.setattr("app.services.intake_parsers._MAX_PICTURE_PAGES", 2)
        paged = parse_submission_bytes(_stack_pdfs([_text_pdf([line]) for _ in range(3)]), filename="paged.pdf")
        monkeypatch.setattr("app.services.intake_parsers._MAX_PICTURE_PAGES", 48)
        monkeypatch.setattr("app.services.intake_parsers.MAX_TEXT_CHARS", 30)
        clipped = parse_submission_bytes(_text_pdf([line]), filename="clipped.pdf")
    finally:
        _clear_settings()
    assert "Page 3 was not read. Only the first 2 pages are sent." in paged.extracted.warnings
    assert "The text was cut at 30 characters. Later text was not read." in clipped.extracted.warnings


def _png_bytes(width: int, height: int, *, noise: bool = False) -> bytes:
    import os

    from PIL import Image

    if noise:
        image = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
    else:
        image = Image.new("RGB", (width, height), "white")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    image.close()
    return buf.getvalue()


def _sent_image(call: dict) -> tuple[str, bytes]:
    content = call["body"]["messages"][-1]["content"]
    image = next(part for part in content if isinstance(part, dict) and part.get("type") == "image_url")
    header, encoded = image["image_url"]["url"].split(",", 1)
    mime = header.split(":", 1)[1].split(";", 1)[0]
    return mime, base64.b64decode(encoded)


def test_standalone_png_is_read_by_the_saved_provider(monkeypatch):
    raw = _png_bytes(900, 400)
    assert len(raw) > 800
    calls = _mock_provider(monkeypatch, raw)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="harbourline.png")
    finally:
        _clear_settings()

    assert parsed.file_kind.value == "IMAGE"
    assert len(calls) == 1
    mime, sent = _sent_image(calls[0])
    assert mime == "image/jpeg"
    assert sent.startswith(b"\xff\xd8\xff")
    from PIL import Image

    opened = Image.open(io.BytesIO(sent))
    assert opened.size == (900, 400)
    assert max(opened.size) <= 1700
    opened.close()
    assert _READING in parsed.extracted.raw_excerpt
    assert parsed.extracted.raw_excerpt.startswith("[Page 1]\n")
    assert parsed.extracted.cedent_name == "Northwind Assurance"


def test_png_under_the_send_cap_is_still_shrunk_to_1700(monkeypatch):
    """A wide screenshot under 1.5 MB is still a 1700px JPEG, not the original PNG."""
    raw = _png_bytes(2000, 1400)
    assert len(raw) < 1_500_000
    assert max(2000, 1400) > 1700
    calls = _mock_provider(monkeypatch, raw)
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="wide-slide.png")
    finally:
        _clear_settings()

    assert parsed.file_kind.value == "IMAGE"
    assert len(calls) == 1
    mime, sent = _sent_image(calls[0])
    assert mime == "image/jpeg"
    assert sent.startswith(b"\xff\xd8\xff")
    assert len(sent) <= 1_500_000
    from PIL import Image

    opened = Image.open(io.BytesIO(sent))
    assert opened.size == (1700, 1190)
    assert max(opened.size) <= 1700
    opened.close()


def test_large_standalone_png_is_downscaled_one_at_a_time(monkeypatch):
    raw = _png_bytes(1800, 1800, noise=True)
    assert len(raw) > 1_500_000
    calls = _mock_provider(monkeypatch, b"")
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4", api_key="xai-test-key", section_instructions={})
    )
    try:
        parsed = parse_submission_bytes(raw, filename="large-photo.png")
    finally:
        _clear_settings()

    assert parsed.file_kind.value == "IMAGE"
    assert len(calls) == 1
    mime, sent = _sent_image(calls[0])
    assert mime == "image/jpeg"
    assert sent.startswith(b"\xff\xd8\xff")
    assert len(sent) <= 1_500_000
    assert len(sent) < len(raw)


def test_unreadable_heic_is_a_picture_and_is_not_decoded_as_text(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("the provider was called for a picture that could not be decoded")

    monkeypatch.setattr("app.services.llm_router.httpx.post", boom)
    _clear_settings()
    blob = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 900
    parsed = parse_submission_bytes(blob, filename="photo.heic")
    assert parsed.file_kind.value == "IMAGE"
    joined = " ".join(parsed.extracted.warnings).lower()
    assert "could not be decoded" in joined or "not supported" in joined
    assert "\x00" not in parsed.extracted.raw_excerpt


def test_yelt_csv_and_markdown_are_not_treated_as_pictures(monkeypatch):
    calls: list[str] = []

    def dead(*_args, **_kwargs):
        calls.append("post")

        class _Dead:
            status_code = 503

            def json(self):
                return {}

        return _Dead()

    monkeypatch.setattr("app.services.llm_router.httpx.post", dead)
    _clear_settings()
    yelt = parse_submission_bytes(
        b"trial_id,event_id,loss_amount\n1,10,1000\n",
        filename="losses.csv",
    )
    assert calls == []
    note = parse_submission_bytes(
        b"Cedent: Northwind Assurance\nProgramme: Gulf Wind\n",
        filename="slip.md",
    )
    assert yelt.file_kind.value == "YELT"
    assert yelt.yelt_spec is not None
    assert note.file_kind.value == "TEXT"
    assert note.extracted.cedent_name == "Northwind Assurance"


def test_xls_name_on_an_xlsx_workbook_stays_excel(monkeypatch):
    import openpyxl

    def dead(*_args, **_kwargs):
        class _Dead:
            status_code = 503

            def json(self):
                return {}

        return _Dead()

    monkeypatch.setattr("app.services.llm_router.httpx.post", dead)
    _clear_settings()
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["Cedent", "Northwind Assurance"])
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    parsed = parse_submission_bytes(buf.getvalue(), filename="schedule.xls")
    assert parsed.file_kind.value == "EXCEL"
    assert parsed.extracted.cedent_name == "Northwind Assurance"


def test_legacy_xls_workbook_is_read_as_excel(monkeypatch):
    from pathlib import Path

    def dead(*_args, **_kwargs):
        class _Dead:
            status_code = 503

            def json(self):
                return {}

        return _Dead()

    monkeypatch.setattr("app.services.llm_router.httpx.post", dead)
    _clear_settings()
    raw = Path(__file__).parent.joinpath("fixtures", "tiny_schedule.xls").read_bytes()
    assert not raw.startswith(b"PK")
    parsed = parse_submission_bytes(raw, filename="tiny_schedule.xls")
    assert parsed.file_kind.value == "EXCEL"
    assert parsed.extracted.cedent_name == "Northwind Assurance"


def test_picture_extensions_are_accepted_by_folder_watch():
    from app.services.intake import SUPPORTED_INTAKE_EXTS

    for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".xls", ".md", ".pdf", ".csv", ".parquet"):
        assert ext in SUPPORTED_INTAKE_EXTS



def test_an_oversized_jpeg_is_refused_from_its_header():
    from PIL import Image

    from app.services.intake_parsers import _DECODE_MAX_PIXELS, _downscale_image

    def jpeg_header(width: int, height: int) -> bytes:
        sof = bytes(
            [
                0xFF,
                0xC0,
                0x00,
                0x11,
                0x08,
                (height >> 8) & 0xFF,
                height & 0xFF,
                (width >> 8) & 0xFF,
                width & 0xFF,
                0x03,
                0x01,
                0x11,
                0x00,
                0x02,
                0x11,
                0x00,
                0x03,
                0x11,
                0x00,
            ]
        )
        app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        return b"\xff\xd8" + app0 + sof + b"\xff\xd9"

    wide, tall = 5000, 4000
    assert wide * tall > _DECODE_MAX_PIXELS
    blob = jpeg_header(wide, tall)
    with Image.open(io.BytesIO(blob)) as header:
        assert header.size == (wide, tall)
    loads = {"count": 0}
    real_load = Image.Image.load

    def counting_load(self, *args, **kwargs):
        loads["count"] += 1
        return real_load(self, *args, **kwargs)

    Image.Image.load = counting_load
    try:
        assert _downscale_image(blob) == "too-large"
    finally:
        Image.Image.load = real_load
    assert loads["count"] == 0


def json_lib_answer(answer: str) -> str:
    return json.dumps(
        {
            "answer": answer,
            "cedentName": "Northwind Assurance",
            "programmeName": "Gulf Wind",
            "layers": [
                {"layerCode": "L1", "limit": 40, "attachment": 10, "depositPremium": 7},
                {"layerCode": "L9", "limit": 25, "attachment": 5, "depositPremium": 1},
            ],
        }
    )
