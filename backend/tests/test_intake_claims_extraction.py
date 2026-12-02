"""Tests for per-client submission claims extraction (Excel, PDF, text, and parse failures)."""

from __future__ import annotations

import io

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _make_sample_xlsx(rows: list[list[object]], sheet_name: str = "Loss Run") -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_minimal_pdf(lines: list[str]) -> bytes:
    """Create a valid minimal single-page PDF with extractable text lines."""
    escaped = []
    for ln in lines:
        s = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped.append(f"({s}) Tj T*")
    stream = f"BT /F1 10 Tf 50 750 Td 14 TL {' '.join(escaped)} ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return bytes(out)


def test_pull_claims_from_ingested_excel_and_pdf_submissions():
    # 1. Ingest a non-standard Excel loss run for Farmers Group
    xlsx_bytes = _make_sample_xlsx(
        [
            ["Cedent", "Farmers Group"],
            ["Programme", "US Wind Occ + Agg Tower"],
            [],
            ["Date of Loss", "Catastrophe Description", "Cause of Loss", "Total Incurred ($)", "Status"],
            ["2022-09-28", "Hurricane Ian - SW Florida", "Hurricane Wind", 85_500_000, "Paid"],
            ["2017-09-10", "Hurricane Irma - Keys & Naples", "Windstorm", 62_000_000, "Final"],
            ["Total", "", "", 147_500_000, ""],
        ]
    )
    r_up_xl = client.post(
        "/api/intake/drop-in",
        files={
            "file": (
                "farmers_loss_run_2026.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"programme_id": "prog-farmers-us-27"},
    )
    assert r_up_xl.status_code == 200, r_up_xl.text
    xl_draft_id = r_up_xl.json()["draftId"]

    # 2. Ingest a PDF loss history memo with a completely different layout
    pdf_bytes = _make_minimal_pdf(
        [
            "Cedent: Farmers Group",
            "Historical Catastrophe Loss Summary",
            "10/10/2024 | Hurricane Milton Tampa Bay | Windstorm | $74.2M | Open",
            "2021-08-29 | Hurricane Ida Gulf Coast | Flood & Wind | $41.0M | Settled",
        ]
    )
    r_up_pdf = client.post(
        "/api/intake/drop-in",
        files={"file": ("farmers_cat_memo.pdf", pdf_bytes, "application/pdf")},
        data={"programme_id": "prog-farmers-us-27"},
    )
    assert r_up_pdf.status_code == 200, r_up_pdf.text
    pdf_draft_id = r_up_pdf.json()["draftId"]

    # 3. Pull claims via the intake hook (without mutating live claims!)
    before_claims = client.get("/api/claims", params={"programmeId": "prog-farmers-us-27"}).json()
    r_pull = client.post(
        "/api/intake/claims/pull",
        json={"programmeId": "prog-farmers-us-27", "draftIds": [xl_draft_id, pdf_draft_id]},
    )
    assert r_pull.status_code == 200, r_pull.text
    body = r_pull.json()
    assert body["documentsScanned"] == 2
    assert body["errors"] == []
    assert len(body["claims"]) == 4

    amounts = sorted(round(c["amountM"], 2) for c in body["claims"])
    assert amounts == [41.0, 62.0, 74.2, 85.5]
    descriptions = " ".join(c["description"] for c in body["claims"])
    assert "Hurricane Ian" in descriptions
    assert "Hurricane Milton" in descriptions
    assert any(c["perilCause"] for c in body["claims"])
    assert any(c["occurrenceDate"] == "2022-09-28" for c in body["claims"])
    assert any(c["occurrenceDate"] == "2024-10-10" for c in body["claims"])

    # Pulling claims must NOT auto-mutate live claims
    after_claims = client.get("/api/claims", params={"programmeId": "prog-farmers-us-27"}).json()
    assert len(after_claims) == len(before_claims)


def test_extract_claims_direct_upload_and_clean_failure_on_corrupt_pdf():
    # Direct Excel upload with varied column names ($M header)
    xlsx_bytes = _make_sample_xlsx(
        [
            ["Loss Year", "Storm Name", "Hazard", "GU Loss ($M)"],
            [2022, "Hurricane Ian", "FL Wind", 91.25],
            [2018, "Hurricane Michael", "FL Wind", 48.0],
        ]
    )
    r_ok = client.post(
        "/api/intake/claims/extract",
        files={
            "file": (
                "varied_template.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"programme_id": "prog-farmers-us-27"},
    )
    assert r_ok.status_code == 200, r_ok.text
    ok_body = r_ok.json()
    assert ok_body["errors"] == []
    assert len(ok_body["claims"]) == 2
    assert ok_body["documents"][0]["status"] == "EXTRACTED"

    # Corrupt PDF must return a clear failure and NEVER invent claim rows
    r_bad = client.post(
        "/api/intake/claims/extract",
        files={"file": ("broken_loss_run.pdf", b"%PDF-1.4\nnot-a-valid-pdf-stream", "application/pdf")},
        data={"programme_id": "prog-farmers-us-27"},
    )
    assert r_bad.status_code == 200, r_bad.text
    bad_body = r_bad.json()
    assert bad_body["claims"] == []
    assert len(bad_body["errors"]) == 1
    assert "Could not parse PDF" in bad_body["errors"][0]
    assert bad_body["documents"][0]["status"] == "FAILED"


def test_amount_scaling_treats_bare_dollars_as_dollars_and_explicit_millions_as_millions():
    # Bare numeric column (AUTO): 50000 -> $0.05M (never $50,000M)
    auto_xlsx = _make_sample_xlsx(
        [
            ["Date of Loss", "Description", "Cause of Loss", "Loss Amount"],
            ["2023-05-12", "Midwest Hail Event", "Hail", 50000],
        ]
    )
    r_auto = client.post(
        "/api/intake/claims/extract",
        files={"file": ("bare_amount.xlsx", auto_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_auto.status_code == 200, r_auto.text
    auto_claims = r_auto.json()["claims"]
    assert len(auto_claims) == 1
    assert auto_claims[0]["amountM"] == 0.05

    # Explicit dollars ($) column (RAW): 500 -> $0.0005M (never $500M)
    raw_xlsx = _make_sample_xlsx(
        [
            ["Date of Loss", "Description", "Cause of Loss", "Incurred ($)"],
            ["2023-06-01", "Minor Wind Claim", "Windstorm", 500],
        ]
    )
    r_raw = client.post(
        "/api/intake/claims/extract",
        files={"file": ("raw_dollars.xlsx", raw_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_raw.status_code == 200, r_raw.text
    raw_claims = r_raw.json()["claims"]
    assert len(raw_claims) == 1
    assert raw_claims[0]["amountM"] == 0.0005

    # Explicit millions ($M) column: 91.25 -> $91.25M
    mil_xlsx = _make_sample_xlsx(
        [
            ["Loss Year", "Event Name", "Peril", "GU Loss ($M)"],
            [2022, "Hurricane Ian", "Windstorm", 91.25],
        ]
    )
    r_mil = client.post(
        "/api/intake/claims/extract",
        files={"file": ("explicit_millions.xlsx", mil_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_mil.status_code == 200, r_mil.text
    mil_claims = r_mil.json()["claims"]
    assert len(mil_claims) == 1
    assert mil_claims[0]["amountM"] == 91.25


def test_pull_claims_scopes_strictly_to_programme_and_does_not_mix_shared_cedent_tokens():
    # Ingest a submission for a different programme whose cedent name shares the word "Group"
    other_xlsx = _make_sample_xlsx(
        [
            ["Cedent", "Other Group Mutual"],
            [],
            ["Loss Year", "Event Name", "GU Loss ($M)"],
            [2023, "Unrelated Other Group Loss", 77.7],
        ]
    )
    contracts = client.get("/api/contracts").json()
    other_prog = next(c["programmeId"] for c in contracts if c["programmeId"] != "prog-farmers-us-27")
    r_other = client.post(
        "/api/intake/drop-in",
        files={"file": ("other_group_loss.xlsx", other_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"programme_id": other_prog},
    )
    assert r_other.status_code == 200, r_other.text

    # Pull for prog-farmers-us-27 (even if cedentName is supplied) must NOT include other_prog's claims
    r_pull = client.post(
        "/api/intake/claims/pull",
        json={"programmeId": "prog-farmers-us-27", "cedentName": "Group"},
    )
    assert r_pull.status_code == 200, r_pull.text
    descs = [c["description"] for c in r_pull.json()["claims"]]
    assert "Unrelated Other Group Loss" not in descs

    # Cedent-only lookup with short shared token "Group" must NOT match "Other Group Mutual"
    r_tok = client.post(
        "/api/intake/claims/pull",
        json={"cedentName": "Group"},
    )
    assert r_tok.status_code == 200, r_tok.text
    assert all(c["description"] != "Unrelated Other Group Loss" for c in r_tok.json()["claims"])


def test_claims_batch_import_is_atomic_and_idempotent():
    prog_id = "prog-farmers-us-27"
    before = client.get("/api/claims", params={"programmeId": prog_id}).json()

    # 1. Atomic rollback: one valid row + one mismatched programmeId -> 422 and zero rows committed
    r_fail = client.post(
        "/api/claims/import-batch",
        json={
            "programmeId": prog_id,
            "claims": [
                {
                    "claimNo": "BATCH-ATOMIC-1",
                    "programmeId": prog_id,
                    "eventName": "Atomic Test Storm",
                    "occurrenceDatetime": "2024-08-15T12:00:00Z",
                    "regionPerilKey": "US-FL-WS",
                    "groundUpLoss": 12.5,
                    "status": "ESTIMATE",
                },
                {
                    "claimNo": "BATCH-ATOMIC-2",
                    "programmeId": "prog-other-mismatch",
                    "eventName": "Bad Target Storm",
                    "occurrenceDatetime": "2024-09-15T12:00:00Z",
                    "regionPerilKey": "US-FL-WS",
                    "groundUpLoss": 5.0,
                    "status": "ESTIMATE",
                },
            ],
        },
    )
    assert r_fail.status_code == 422
    after_fail = client.get("/api/claims", params={"programmeId": prog_id}).json()
    assert len(after_fail) == len(before)

    # 2. Idempotent batch import + in-batch dedupe + safe retry
    batch_payload = {
        "programmeId": prog_id,
        "claims": [
            {
                "claimNo": "BATCH-IDEM-1",
                "programmeId": prog_id,
                "eventName": "Idempotent Hurricane One",
                "occurrenceDatetime": "2022-09-28T12:00:00Z",
                "regionPerilKey": "US-FL-WS",
                "groundUpLoss": 33.4,
                "status": "PAID",
            },
            {
                # Duplicate of the first row inside the same batch with a different generated claimNo
                "claimNo": "BATCH-IDEM-DUP",
                "programmeId": prog_id,
                "eventName": "Idempotent Hurricane One",
                "occurrenceDatetime": "2022-09-28T12:00:00Z",
                "regionPerilKey": "US-FL-WS",
                "groundUpLoss": 33.4,
                "status": "PAID",
            },
        ],
    }
    r1 = client.post("/api/claims/import-batch", json=batch_payload)
    assert r1.status_code == 200, r1.text
    assert r1.json()["importedCount"] == 1
    assert r1.json()["skippedCount"] == 1

    # Retrying the same batch inserts 0 duplicates
    r2 = client.post("/api/claims/import-batch", json=batch_payload)
    assert r2.status_code == 200, r2.text
    assert r2.json()["importedCount"] == 0
    assert r2.json()["skippedCount"] == 2

