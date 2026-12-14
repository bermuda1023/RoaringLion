"""Direct Premium Written is not a claim, and a later PCS event list is not dropped.

James switched the platform model to grok-4-fast-non-reasoning and Pull Claims
turned a Direct Premium Written sentence into the only claim, while an
Enterprise Historical PCS Event List on a later page never appeared.
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.intake_parsers import (
    _extract_claims_and_exposure_with_ai,
    _extract_claims_from_text_lines,
    extract_claims_and_exposure_from_text,
)
from app.services.llm_router import _extract_json_dict

client = TestClient(app)

DPW_LINE = (
    "Company Update. AMERICAN FAMILY INSURANCE. Direct Premium Written (+18%), "
    "2022 $14.6B (+18%), 2023 $17.2B (+14%), 2024 $19.6B (+6%), 2025 $18.5B (0%), "
    "2026 YE Forecast pending."
)

PCS_EVENTS = (
    ("2017", "1744", "09/10/2017", "FL", "Hurricane Irma", "Hurricane", "62000000", 62.0),
    ("2020", "2044", "08/27/2020", "LA", "Hurricane Laura", "Hurricane", "125400000", 125.4),
    ("2021", "2117", "08/29/2021", "LA", "Hurricane Ida", "Hurricane", "41000000", 41.0),
    ("2022", "2258", "09/28/2022", "FL", "Hurricane Ian", "Hurricane", "85500000", 85.5),
)


def _pcs_section() -> str:
    rows = [
        "Enterprise Historical PCS Event List",
        "Year PCS Number Date State Description Peril Ultimate Net Incurred",
    ]
    for year, pcs, date, state, name, peril, amount, _millions in PCS_EVENTS:
        rows.append(f"{year} {pcs} {date} {state} {name} {peril} {amount}")
    return "\n".join(rows)


def _long_submission() -> str:
    """Page 1 is premium. More than 12,000 characters of narrative follow. Then the PCS list."""
    filler_line = "Underwriting background for this account. No loss events are listed on this page."
    filler = "\n".join([filler_line] * 200)
    assert len(DPW_LINE) + len(filler) > 12_000
    return f"{DPW_LINE}\n{filler}\n{_pcs_section()}\n"


def _make_multipage_pdf(pages: list[list[str]]) -> bytes:
    page_count = len(pages)
    font_id = 3 + page_count * 2
    page_ids = [3 + index * 2 for index in range(page_count)]
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects: list[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {page_count} >> endobj\n".encode("latin-1"),
    ]
    for index, lines in enumerate(pages):
        escaped = []
        for line in lines:
            safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            escaped.append(f"({safe}) Tj T*")
        stream = f"BT /F1 9 Tf 36 760 Td 11 TL {' '.join(escaped)} ET".encode("latin-1")
        page_id = page_ids[index]
        content_id = page_id + 1
        objects.append(
            (
                f"{page_id} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >> endobj\n"
            ).encode("latin-1")
        )
        objects.append(
            f"{content_id} 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1")
            + stream
            + b"\nendstream endobj\n"
        )
    objects.append(
        f"{font_id} 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n".encode("latin-1")
    )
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


def _submission_pages() -> list[list[str]]:
    filler = "Underwriting background for this account. No loss events are listed on this page."
    pages = [[DPW_LINE]]
    # Two filler pages keep the PCS list past the old 12,000-character AI slice.
    for _ in range(2):
        pages.append([filler] * 80)
    pcs_lines = [
        "Enterprise Historical PCS Event List",
        "Year PCS Number Date State Description Peril Ultimate Net Incurred",
    ]
    for year, pcs, date, state, name, peril, amount, _millions in PCS_EVENTS:
        pcs_lines.append(f"{year} {pcs} {date} {state} {name} {peril} {amount}")
    pages.append(pcs_lines)
    return pages


def _assert_pcs_not_premium(claims: list, exposures: list) -> None:
    descriptions = " ".join(str(claim.get("description") or getattr(claim, "description", "")) for claim in claims)
    assert "Direct Premium" not in descriptions
    assert "Premium Written" not in descriptions
    assert "$17.2B" not in descriptions
    assert "$19.6B" not in descriptions
    found = {
        str(claim.get("description") or getattr(claim, "description", ""))
        for claim in claims
    }
    for _year, _pcs, _date, _state, name, _peril, _amount, millions in PCS_EVENTS:
        match = next(claim for claim in claims if name in (claim.get("description") if isinstance(claim, dict) else claim.description))
        amount = match["amountM"] if isinstance(match, dict) else match.amount_m
        assert amount == pytest.approx(millions)
        assert name in found
    premiums = {
        (row["year"] if isinstance(row, dict) else row.year): (
            row.get("premiumM") if isinstance(row, dict) else row.premium_m
        )
        for row in exposures
    }
    assert premiums.get(2023) == pytest.approx(17_200)
    assert premiums.get(2024) == pytest.approx(19_600)


def test_deterministic_parser_rejects_direct_premium_written_and_keeps_pcs_rows():
    claims = _extract_claims_from_text_lines(_long_submission(), filename="Company Update.pdf")
    descriptions = " ".join(claim.description for claim in claims)
    assert "Direct Premium" not in descriptions
    assert "17.2B" not in descriptions
    assert len(claims) == 4
    assert {claim.description for claim in claims} == {
        "Hurricane Irma",
        "Hurricane Laura",
        "Hurricane Ida",
        "Hurricane Ian",
    }
    ian = next(claim for claim in claims if claim.description == "Hurricane Ian")
    assert ian.occurrence_date == "2022-09-28"
    assert ian.claim_no == "PCS 2258"
    assert ian.amount_m == pytest.approx(85.5)

    _claims, exposures, error, _warnings = extract_claims_and_exposure_from_text(
        DPW_LINE,
        filename="Company Update.pdf",
        allow_ai=False,
    )
    assert error is None
    assert _claims == []
    by_year = {row.year: row.premium_m for row in exposures}
    assert by_year[2022] == pytest.approx(14_600)
    assert by_year[2023] == pytest.approx(17_200)
    assert by_year[2024] == pytest.approx(19_600)
    assert by_year[2025] == pytest.approx(18_500)
    assert 2026 not in by_year


def test_long_text_is_chunked_so_the_pcs_list_past_12k_is_extracted(monkeypatch):
    from app.services import llm_router

    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4-fast-non-reasoning", "xai-test-key", "https://api.x.ai/v1"),
    )
    calls: list[str] = []

    def _fake_complete(*, system_prompt, user_payload, **_kwargs):
        assert "grok-4" not in system_prompt
        assert "Enterprise Historical PCS" in system_prompt
        assert "Direct Premium Written" in system_prompt
        assert "policyholder surplus" in system_prompt
        text = user_payload["text"]
        calls.append(text)
        assert _kwargs.get("max_output_tokens") == 8192
        if "Enterprise Historical PCS" in text:
            return (
                {
                    "claims": [
                        {
                            "year": int(year),
                            "occurrenceDate": date,
                            "pcsNumber": pcs,
                            "description": name,
                            "peril": peril,
                            "amountM": millions,
                        }
                        for year, pcs, date, _state, name, peril, _amount, millions in PCS_EVENTS
                    ],
                    "exposureHistory": [],
                },
                "GROK",
                "grok-4-fast-non-reasoning",
            )
        if "Direct Premium Written" in text:
            return (
                {
                    "claims": [
                        {
                            "year": 2022,
                            "description": "Direct Premium Written (+18%), 2023 $17.2B (+14%), 2024 $19.6B",
                            "amountM": 17200,
                        }
                    ],
                    "exposureHistory": [{"year": 2023, "premiumM": 17200}],
                },
                "GROK",
                "grok-4-fast-non-reasoning",
            )
        return {"claims": [], "exposureHistory": []}, "GROK", "grok-4-fast-non-reasoning"

    monkeypatch.setattr(llm_router, "complete_json_agnostic", _fake_complete)
    claims, exposures, error = _extract_claims_and_exposure_with_ai(
        _long_submission(),
        filename="Company Update.pdf",
    )
    assert error == ""
    assert len(calls) >= 2
    assert "Enterprise Historical PCS" not in calls[0]
    assert any("Enterprise Historical PCS" in text and "Hurricane Ian" in text for text in calls)
    assert all("Direct Premium" not in claim.description for claim in claims)
    assert {claim.description for claim in claims} == {
        "Hurricane Irma",
        "Hurricane Laura",
        "Hurricane Ida",
        "Hurricane Ian",
    }
    assert any(row.year == 2023 and row.premium_m == pytest.approx(17200) for row in exposures)

    merged, merged_exposure, merged_error, _warnings = extract_claims_and_exposure_from_text(
        _long_submission(),
        filename="Company Update.pdf",
        allow_ai=True,
    )
    assert merged_error is None
    _assert_pcs_not_premium(
        [claim.model_dump(by_alias=True) for claim in merged],
        [row.model_dump(by_alias=True) for row in merged_exposure],
    )


def test_fenced_and_truncated_grok_json_keeps_complete_pcs_rows(monkeypatch):
    fenced = """Here are the events:
```json
{"claims":[{"year":2020,"occurrenceDate":"2020-08-27","description":"Hurricane Laura","amountM":125.4,"pcsNumber":"2044"}],"exposureHistory":[]}
```
"""
    parsed = _extract_json_dict(fenced)
    assert parsed is not None
    assert parsed["claims"][0]["description"] == "Hurricane Laura"

    truncated = (
        '{"claims":['
        '{"year":2020,"occurrenceDate":"2020-08-27","description":"Hurricane Laura","amountM":125.4},'
        '{"year":2021,"description":"Hurri'
    )
    salvaged = _extract_json_dict(truncated)
    assert salvaged is not None
    assert len(salvaged["claims"]) == 1
    assert salvaged["claims"][0]["description"] == "Hurricane Laura"

    from app.services import llm_router

    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4-fast-non-reasoning", "xai-test-key", "https://api.x.ai/v1"),
    )
    captured: dict = {}

    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": fenced}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["body"] = json or {}
        captured["url"] = url
        return Response()

    monkeypatch.setattr(llm_router.httpx, "post", fake_post)
    claims, _exposures, error = _extract_claims_and_exposure_with_ai(
        "Enterprise Historical PCS Event List\n2020 2044 08/27/2020 LA Hurricane Laura Hurricane 125.4",
        filename="Company Update.pdf",
    )
    assert error == ""
    assert claims[0].description == "Hurricane Laura"
    assert claims[0].claim_no == "PCS 2044"
    assert captured["body"]["model"] == "grok-4-fast-non-reasoning"
    assert "response_format" not in captured["body"]
    assert "temperature" not in captured["body"]
    assert captured["body"]["max_tokens"] == 8192
    assert captured["url"] == "https://api.x.ai/v1/chat/completions"


def test_ai_failure_does_not_invent_a_premium_claim(monkeypatch):
    from app.services import llm_router

    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4-fast-non-reasoning", "xai-test-key", "https://api.x.ai/v1"),
    )

    def _fail(**_kwargs):
        llm_router._remember_provider_error("the provider timed out")
        return None, "DATA_SYNTHESIS", "actuarial-deterministic-v1"

    monkeypatch.setattr(llm_router, "complete_json_agnostic", _fail)
    claims, exposures, error, warnings = extract_claims_and_exposure_from_text(
        DPW_LINE,
        filename="Company Update.pdf",
        allow_ai=True,
    )
    assert claims == []
    assert any(row.year == 2023 and row.premium_m == pytest.approx(17_200) for row in exposures)
    assert error is None
    assert any("timed out" in warning for warning in warnings)


def _await_claims_pull(payload: dict, *, timeout_s: float = 8.0) -> dict:
    started = client.post("/api/intake/claims/pull", json=payload)
    assert started.status_code == 200, started.text
    body = started.json()
    deadline = time.monotonic() + timeout_s
    while body.get("state") == "RUNNING" and time.monotonic() < deadline:
        time.sleep(0.05)
        status = client.get(
            "/api/intake/claims/pull",
            params={"programmeId": payload["programmeId"]},
        )
        assert status.status_code == 200, status.text
        body = status.json()
    assert body.get("state") != "RUNNING", body
    return body


def _set_excerpt(draft_id: str, text: str) -> None:
    from app.db.database import get_session
    from app.db.models import SubmissionDraftRecord

    with get_session() as db:
        rec = db.get(SubmissionDraftRecord, draft_id)
        assert rec is not None
        payload = json.loads(rec.extracted_json or "{}")
        payload["raw_excerpt"] = text
        rec.extracted_json = json.dumps(payload)
        db.commit()


def _upload_pack(name: str, *, note: str = "") -> str:
    pages = _submission_pages()
    if note:
        pages[0] = [note, *pages[0]]
    uploaded = client.post(
        "/api/intake/drop-in",
        files={"file": (name, _make_multipage_pdf(pages), "application/pdf")},
        data={"programme_id": "prog-farmers-us-27"},
    )
    assert uploaded.status_code == 200, uploaded.text
    return uploaded.json()["draftId"]


def test_truncated_excerpt_rereads_the_stored_pdf_and_finds_later_pcs_pages():
    draft_id = _upload_pack("Company Update.pdf")
    from app.db.database import get_session
    from app.db.models import SubmissionDraftRecord

    with get_session() as db:
        rec = db.get(SubmissionDraftRecord, draft_id)
        stored = json.loads(rec.extracted_json)["raw_excerpt"]
    assert "Enterprise Historical PCS" in stored
    preview = stored[:2000]
    assert "Enterprise Historical PCS" not in preview
    _set_excerpt(draft_id, preview)

    body = _await_claims_pull({"programmeId": "prog-farmers-us-27", "draftIds": [draft_id]})
    assert body["errors"] == []
    _assert_pcs_not_premium(body["claims"], body["exposureHistory"])
    company = next(doc for doc in body["documents"] if doc["filename"] == "Company Update.pdf")
    assert company["status"] == "EXTRACTED"
    assert company["claimsCount"] == 4

    with get_session() as db:
        rec = db.get(SubmissionDraftRecord, draft_id)
        saved = json.loads(rec.extracted_json)["raw_excerpt"]
    assert "Enterprise Historical PCS" in saved
    assert "Hurricane Ian" in saved


def test_unread_pages_note_rereads_instead_of_stopping(monkeypatch):
    draft_id = _upload_pack("New Chat.pdf", note="Chat export cover.")
    _set_excerpt(
        draft_id,
        "Pages 3-4 were not read. Only the first 2 pages are sent.\n" + DPW_LINE,
    )

    def _vision(*_args, **_kwargs):
        raise AssertionError("a text PDF with an unread-page note was sent through vision")

    monkeypatch.setattr("app.services.intake.pdf_text_from_bytes", _vision)
    body = _await_claims_pull({"programmeId": "prog-farmers-us-27", "draftIds": [draft_id]})
    assert body["errors"] == []
    _assert_pcs_not_premium(body["claims"], body["exposureHistory"])
    badge = next(doc for doc in body["documents"] if doc["filename"] == "New Chat.pdf")
    assert badge["status"] == "EXTRACTED"
    assert badge["claimsCount"] == 4
    assert "Direct Premium" not in " ".join(claim["description"] for claim in body["claims"])
