"""Picture PDFs keep historical loss tables, and every figure cites its page.

A deck page can have a short text header and a raster PCS table. An earlier
premium-only excerpt must not block a later read of that picture. Amounts cite
the document, page, and the verbatim row.
"""

from __future__ import annotations

import io
import json
import time
import uuid

import httpx
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from sqlalchemy import create_engine, inspect, text

from app.db.database import ensure_claim_source_columns, get_session
from app.db.models import SubmissionDraftRecord
from app.main import app
from app.services.intake_gate import wait_for_note_refresh
from app.services.intake_parsers import (
    _CLAIMS_AI_SYSTEM_PROMPT,
    _DOWNSCALE_MAX_SIDE,
    _JPEG_QUALITY,
    _STRUCTURED_SYSTEM,
    extract_claims_and_exposure_from_bytes,
    extract_claims_and_exposure_from_text,
    page_read_summary,
    pdf_text_from_bytes,
    stored_reading_misses_picture_losses,
)
from app.services.llm_router import GROK_BASE_URL, SECTION_KEYS, AiSettingsUpdateRequest, save_ai_settings

client = TestClient(app)
PROGRAMME = "prog-farmers-us-27"

LOSS_TABLE = "\n".join(
    [
        "| Year | PCS | Event date | State | Event name | Peril | Ultimate loss | Net loss | Trended loss | As-if loss |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        "| 2017 | 1744 | 09/10/2017 | FL | Hurricane Irma | Hurricane | 62.0M | 50.0M | 70.0M | 80.0M |",
        "| 2022 | 2258 | 09/28/2022 | FL | Hurricane Ian | Hurricane | 85.5M | 70.0M | 90.0M | 95.0M |",
        "2019 1940 09/01/2019 NC Hurricane Dorian Hurricane net loss 18.0",
        "2020 2044 08/27/2020 LA Hurricane Laura Hurricane trended loss 22.0",
        "2021 2117 08/29/2021 LA Hurricane Ida Hurricane as-if loss 41.0",
    ]
)
PREMIUM_ONLY = (
    "Company update. Direct Premium Written 2023 $17.2B. Policy count 1,200,000. "
    "Written premium and policies in force are shown in the header. "
    "No event list was transcribed from the pictures on the later pages of this file."
)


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


def _image_pdf(width: int = 2000, height: int = 900) -> bytes:
    from PIL import Image

    image = Image.new("RGB", (width, height), "white")
    buf = io.BytesIO()
    image.save(buf, format="PDF")
    image.close()
    return buf.getvalue()


def _stack(parts: list[bytes]) -> bytes:
    writer = PdfWriter()
    for part in parts:
        writer.append(PdfReader(io.BytesIO(part)))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _mixed_slide() -> bytes:
    """A text header plus a large embedded picture, the shape of a deck slide."""
    text = PdfReader(
        io.BytesIO(
            _text_pdf(
                [
                    "Historical Loss Exhibit",
                    "Direct Premium Written 2023 $17.2B. Policy count 1,200,000 across the book.",
                ]
            )
        )
    )
    picture = PdfReader(io.BytesIO(_image_pdf()))
    writer = PdfWriter()
    writer.add_page(text.pages[0])
    writer.pages[0].merge_page(picture.pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class _Response:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


def _mock_provider(monkeypatch, *, fail_images: bool = False) -> list[dict]:
    calls: list[dict] = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers or {}, "body": json or {}, "timeout": timeout})
        content = ((json or {}).get("messages") or [{}, {}])[-1].get("content")
        has_image = isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        )
        if has_image and fail_images:
            return _Response(503, {"error": {"message": "The model rejected image inputs."}})
        if has_image:
            return _Response(200, {"choices": [{"message": {"content": LOSS_TABLE}}]})
        claims = {
            "claims": [
                {
                    "year": 2017,
                    "occurrenceDate": "2017-09-10",
                    "pcsNumber": "1744",
                    "eventName": "Hurricane Irma",
                    "description": "Hurricane Irma",
                    "amountM": 62,
                    "sourcePage": 12,
                    "sourceSnippet": "Hurricane Irma ultimate loss 62.0M",
                }
            ],
            "exposureHistory": [
                {
                    "year": 2023,
                    "premiumM": 17200,
                    "policyCount": 1200000,
                    "sourcePage": 1,
                    "sourceSnippet": "Direct Premium Written 2023 $17.2B",
                }
            ],
        }
        return _Response(200, {"choices": [{"message": {"content": json.dumps(claims)}}]})

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    return calls


def _request_pages(call: dict) -> list[int]:
    try:
        content = call["body"]["messages"][1]["content"]
        text_part = content[0]["text"] if isinstance(content, list) else content
        return list(json.loads(text_part).get("pages") or [])
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return []


def _sent_image_size(call: dict) -> tuple[int, int]:
    import base64

    from PIL import Image

    content = call["body"]["messages"][1]["content"]
    image = next(part for part in content if isinstance(part, dict) and part.get("type") == "image_url")
    blob = base64.b64decode(image["image_url"]["url"].split(",", 1)[1])
    opened = Image.open(io.BytesIO(blob))
    size = opened.size
    opened.close()
    return size


def _save_grok() -> None:
    save_ai_settings(
        AiSettingsUpdateRequest(provider="GROK", model="grok-4-fast-non-reasoning", api_key="xai-test-key", section_instructions={})
    )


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


def _await_pull(draft_id: str) -> dict:
    payload = {"programmeId": PROGRAMME, "draftIds": [draft_id]}
    started = client.post("/api/intake/claims/pull", json=payload)
    assert started.status_code == 200, started.text
    body = started.json()
    deadline = time.monotonic() + 12.0
    while body.get("state") == "RUNNING" and time.monotonic() < deadline:
        time.sleep(0.05)
        status = client.get("/api/intake/claims/pull", params={"programmeId": PROGRAMME})
        assert status.status_code == 200, status.text
        body = status.json()
    assert body.get("state") != "RUNNING", body
    return body


def _set_excerpt(draft_id: str, excerpt: str) -> None:
    with get_session() as db:
        rec = db.get(SubmissionDraftRecord, draft_id)
        assert rec is not None
        payload = json.loads(rec.extracted_json or "{}")
        payload["raw_excerpt"] = excerpt
        rec.extracted_json = json.dumps(payload)
        db.commit()


def test_prompts_name_pcs_ultimate_net_trended_and_as_if_rows():
    for prompt in (_STRUCTURED_SYSTEM, _CLAIMS_AI_SYSTEM_PROMPT):
        lowered = prompt.lower()
        assert "pcs" in lowered
        assert "event history" in lowered
        assert "ultimate loss" in lowered
        assert "net loss" in lowered
        assert "trended loss" in lowered
        assert "as-if loss" in lowered
        assert "as if loss" in lowered
    assert "never summarize" in _STRUCTURED_SYSTEM.lower() or "never drop" in _STRUCTURED_SYSTEM.lower()
    assert _DOWNSCALE_MAX_SIDE == 1700
    assert _JPEG_QUALITY == 85


def test_premium_only_excerpt_is_reread_and_a_loss_transcription_is_not():
    assert stored_reading_misses_picture_losses(PREMIUM_ONLY) is True
    assert stored_reading_misses_picture_losses(PREMIUM_ONLY + "\nVision pages read: 12.") is False
    assert stored_reading_misses_picture_losses("2017 PCS 1744 Hurricane Irma ultimate loss 62") is False


def test_picture_page_after_page_ten_and_a_mixed_slide_keep_loss_rows(monkeypatch):
    token = uuid.uuid4().hex[:8]
    text_pages = [
        _text_pdf(
            [
                f"Cover {token} page {number}.",
                "Direct Premium Written 2023 $17.2B. Policy count 1,200,000.",
            ]
        )
        for number in range(1, 12)
    ]
    raw = _stack([*text_pages, _image_pdf()])
    mixed = _mixed_slide()
    calls = _mock_provider(monkeypatch)
    _save_grok()
    try:
        reading = pdf_text_from_bytes(raw)
        long_calls = list(calls)
        mixed_reading = pdf_text_from_bytes(mixed)
        claims, exposures, error, _warnings = extract_claims_and_exposure_from_text(
            reading,
            filename="Company Update.pdf",
            allow_ai=True,
        )
        mixed_claims, _mixed_exp, mixed_error, _mixed_warnings = extract_claims_and_exposure_from_text(
            mixed_reading,
            filename="Picture Deck.pdf",
            allow_ai=False,
        )
    finally:
        _clear_settings()

    image_calls = [call for call in long_calls if _request_pages(call)]
    sent_pages = [page for call in image_calls for page in _request_pages(call)]
    assert sent_pages == [12]
    late = next(call for call in image_calls if 12 in _request_pages(call))
    assert max(_sent_image_size(late)) <= 1700
    assert late["body"]["model"] == "grok-4-fast-non-reasoning"
    assert "temperature" not in late["body"]
    assert "response_format" not in late["body"]
    assert isinstance(late["timeout"], httpx.Timeout)
    assert "[Page 12]" in reading
    assert "Vision pages read: 12." in reading
    assert error is None
    names = {claim.description for claim in claims}
    assert any("Irma" in name for name in names)
    assert any("Ian" in name for name in names)
    assert any("Dorian" in name for name in names)
    assert any("Laura" in name for name in names)
    assert any("Ida" in name for name in names)
    irma = next(claim for claim in claims if "Irma" in claim.description)
    assert irma.source_document == "Company Update.pdf"
    assert irma.source_page == "12"
    assert "Irma" in irma.source_snippet
    assert irma.amount_m == 62
    premium = next(row for row in exposures if row.year == 2023)
    assert premium.source_document == "Company Update.pdf"
    assert premium.source_page
    assert premium.source_snippet
    assert "Direct Premium" not in " ".join(claim.description for claim in claims)
    assert mixed_error is None
    assert any("Irma" in claim.description for claim in mixed_claims)
    mixed_irma = next(claim for claim in mixed_claims if "Irma" in claim.description)
    assert mixed_irma.source_page == "1"
    pages_read, vision_pages, page_count, summary = page_read_summary(reading)
    assert pages_read >= 12
    assert vision_pages == 1
    assert page_count == 12
    assert "12" in summary
    assert "vision" in summary


def test_as_if_net_and_trended_headers_are_claim_amounts():
    text = "\n".join(
        [
            "[Sheet: Event History]",
            "| Year | Event date | Event name | Net loss |",
            "| 2018 | 10/10/2018 | Hurricane Michael | 40.0M |",
            "[Page 4]",
            "| Year | Event name | Trended loss |",
            "| 2020 | Hurricane Laura | 22.0M |",
            "[Page 5]",
            "| Year | Event name | As-if loss |",
            "| 2021 | Hurricane Ida | 41.0M |",
        ]
    )
    claims, _exposures, error, _warnings = extract_claims_and_exposure_from_text(
        text,
        filename="Event History.xlsx",
        allow_ai=False,
    )
    assert error is None
    by_name = {claim.description: claim for claim in claims}
    assert by_name["Hurricane Michael"].amount_m == 40
    assert by_name["Hurricane Michael"].source_page == "Event History"
    assert "Michael" in by_name["Hurricane Michael"].source_snippet
    assert by_name["Hurricane Laura"].source_page == "4"
    assert by_name["Hurricane Ida"].source_page == "5"
    assert by_name["Hurricane Ida"].amount_m == 41


def test_excel_sheet_and_import_keep_the_source_snippet():
    import openpyxl

    book = openpyxl.Workbook()
    losses = book.active
    losses.title = "Event History"
    losses.append(["Year", "PCS", "Event date", "State", "Event name", "Peril", "Ultimate Net Incurred ($M)"])
    losses.append([2017, 1744, "2017-09-10", "FL", "Hurricane Irma", "Hurricane", 62])
    exposure = book.create_sheet("Premium")
    exposure.append(["Year", "Written Premium", "Policy Count"])
    exposure.append([2023, 17200, 1200000])
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    claims, exposures, error, _warnings = extract_claims_and_exposure_from_bytes(
        buf.getvalue(),
        filename="Company Update.xlsx",
        allow_ai=False,
    )
    assert error is None
    irma = next(claim for claim in claims if "Irma" in claim.description)
    assert irma.source_document == "Company Update.xlsx"
    assert irma.source_page == "Event History"
    assert "Irma" in irma.source_snippet
    year = next(row for row in exposures if row.year == 2023)
    assert year.source_page == "Premium"
    assert year.source_snippet
    snippet = "2017 PCS 1744 Hurricane Irma ultimate loss 62"
    claim_no = f"PCS-IRMA-{uuid.uuid4().hex[:6]}"
    imported = client.post(
        "/api/claims/import-batch",
        json={
            "programmeId": PROGRAMME,
            "claims": [
                {
                    "claimNo": claim_no,
                    "programmeId": PROGRAMME,
                    "eventName": "Hurricane Irma",
                    "occurrenceDatetime": "2017-09-10T12:00:00Z",
                    "regionPerilKey": "US-FL-WS",
                    "groundUpLoss": 62,
                    "sourceDocument": "Company Update.pdf",
                    "sourcePage": "12",
                    "sourceSnippet": snippet,
                }
            ],
        },
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()
    assert body["importedCount"] == 1
    saved = body["claims"][0]
    assert saved["sourceDocument"] == "Company Update.pdf"
    assert saved["sourcePage"] == "12"
    assert saved["sourceSnippet"] == snippet
    listed = client.get("/api/claims", params={"programmeId": PROGRAMME})
    assert listed.status_code == 200
    again = next(row for row in listed.json() if row["claimNo"] == claim_no)
    assert again["sourceDocument"] == "Company Update.pdf"
    assert again["sourcePage"] == "12"
    assert again["sourceSnippet"] == snippet


def test_existing_claims_table_gains_source_columns():
    from app.db.database import ensure_exposure_source_columns

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE claims (claim_id VARCHAR(40) PRIMARY KEY, claim_no VARCHAR(80))"))
        conn.execute(
            text(
                "CREATE TABLE yearly_exposure_factors ("
                "factor_id VARCHAR(80) PRIMARY KEY, programme_id VARCHAR(80), year INTEGER)"
            )
        )
    ensure_claim_source_columns(engine)
    ensure_claim_source_columns(engine)
    ensure_exposure_source_columns(engine)
    ensure_exposure_source_columns(engine)
    claims = {column["name"] for column in inspect(engine).get_columns("claims")}
    exposure = {column["name"] for column in inspect(engine).get_columns("yearly_exposure_factors")}
    assert {"source_document", "source_page", "source_snippet"} <= claims
    assert {"source_document", "source_page", "source_snippet"} <= exposure


def test_stale_premium_excerpt_rereads_the_picture_and_reports_a_vision_error(monkeypatch):
    token = uuid.uuid4().hex[:8]
    raw = _stack(
        [
            *[
                _text_pdf(
                    [
                        f"Schedule {token} page {number}.",
                        "Direct Premium Written 2023 $17.2B. Policy count 1,200,000.",
                    ]
                )
                for number in range(1, 12)
            ],
            _image_pdf(width=900, height=500),
        ]
    )
    calls = _mock_provider(monkeypatch)
    _save_grok()
    draft_id = ""
    try:
        uploaded = client.post(
            "/api/intake/drop-in",
            files={"file": (f"company-update-{token}.pdf", raw, "application/pdf")},
            data={"programme_id": PROGRAMME},
        )
        assert uploaded.status_code == 200, uploaded.text
        draft_id = uploaded.json()["draftId"]
        wait_for_note_refresh()
        _set_excerpt(draft_id, PREMIUM_ONLY)
        before = len(calls)
        body = _await_pull(draft_id)
    finally:
        wait_for_note_refresh()
        _clear_settings()
        if draft_id:
            client.post(f"/api/intake/drafts/{draft_id}/discard")

    later = [call for call in calls[before:] if 12 in _request_pages(call)]
    assert later, "Pull Claims did not vision-read the picture page"
    assert body["errors"] == []
    company = next(doc for doc in body["documents"] if doc["draftId"] == draft_id)
    assert company["status"] == "EXTRACTED"
    assert company["claimsCount"] >= 1
    assert company["pagesRead"] >= 12
    assert company["visionPagesRead"] >= 1
    assert "vision" in (company["readSummary"] or "").lower()
    irma = next(claim for claim in body["claims"] if "Irma" in claim["description"])
    assert irma["sourceDocument"].endswith(".pdf")
    assert irma["sourcePage"] == "12"
    assert irma["sourceSnippet"]
    assert not any("Direct Premium" in claim["description"] for claim in body["claims"])


def test_a_rejected_image_is_named_on_the_file_instead_of_a_silent_miss(monkeypatch):
    token = uuid.uuid4().hex[:8]
    raw = _image_pdf(width=900, height=500)
    _mock_provider(monkeypatch, fail_images=True)
    _save_grok()
    draft_id = ""
    try:
        uploaded = client.post(
            "/api/intake/drop-in",
            files={"file": (f"pictures-{token}.pdf", raw, "application/pdf")},
            data={"programme_id": PROGRAMME},
        )
        assert uploaded.status_code == 200, uploaded.text
        draft_id = uploaded.json()["draftId"]
        wait_for_note_refresh()
        _set_excerpt(draft_id, PREMIUM_ONLY)
        body = _await_pull(draft_id)
    finally:
        wait_for_note_refresh()
        _clear_settings()
        if draft_id:
            client.post(f"/api/intake/drafts/{draft_id}/discard")

    company = next(doc for doc in body["documents"] if doc["draftId"] == draft_id)
    warnings = company.get("warnings") or []
    detail = " ".join([company.get("readSummary") or "", company.get("error") or "", *warnings])
    assert "not read" in detail.lower()
    assert "rejected image inputs" in detail.lower() or "503" in detail
    assert company["visionPagesRead"] == 0
