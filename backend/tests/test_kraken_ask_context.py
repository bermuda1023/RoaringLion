"""Ask Kraken reads saved notes, file readings, and stored programme records.

Location rows and YELT tables stay unread. A configured model is not replaced,
and the database session is closed before that model is called.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import (
    AsIfBurnEventRecord,
    CatModelRunRecord,
    ContractNoteRecord,
    ContractRecord,
    ExposureDatabaseRecord,
    SimSetRecord,
    SubmissionDraftRecord,
)
from app.db.program_changes import ProgramChangeNoteRecord
from app.main import app
from app.services.kraken_ask_context import cite_file, named_programme_ids, select_file_text

client = TestClient(app)
_CREATED: list[str] = []
_SIM_IDS: list[str] = []


def _cleanup_ask_context_rows() -> None:
    with get_session() as db:
        for sim_id in list(_SIM_IDS):
            sim = db.get(SimSetRecord, sim_id)
            if sim is not None:
                db.delete(sim)
        db.commit()
    for programme_id in list(_CREATED):
        with get_session() as db:
            for draft in (
                db.query(SubmissionDraftRecord)
                .filter(
                    (SubmissionDraftRecord.target_programme_id == programme_id)
                    | (SubmissionDraftRecord.confirmed_programme_id == programme_id)
                )
                .all()
            ):
                db.delete(draft)
            # Contract purge does not remove exposure databases. A row whose
            # portfolios omit portfolio_num makes every later catalogue read fail.
            db.query(ExposureDatabaseRecord).filter(
                ExposureDatabaseRecord.programme_id == programme_id
            ).delete(synchronize_session=False)
            db.query(ProgramChangeNoteRecord).filter(
                ProgramChangeNoteRecord.programme_id == programme_id
            ).delete(synchronize_session=False)
            db.commit()
        deleted = client.delete(
            f"/api/contracts/{programme_id}",
            params={"forceBound": True, "purgeCompletely": True},
        )
        assert deleted.status_code in {200, 404}, deleted.text
    _CREATED.clear()
    _SIM_IDS.clear()


@pytest.fixture(autouse=True)
def _cleanup_ask_context_state():
    """The unread-catalogue fixture must not leave a missing Parquet path or an empty draft graph."""
    _CREATED.clear()
    _SIM_IDS.clear()
    yield
    _cleanup_ask_context_rows()


def test_a_longer_topic_word_does_not_hide_the_programme_name():
    class Programme:
        def __init__(self, programme_id: str, cedent_name: str, programme_name: str) -> None:
            self.programme_id = programme_id
            self.cedent_name = cedent_name
            self.programme_name = programme_name

    programmes = [
        Programme("p-family", "American Family", "Homeowners"),
        Programme("p-zephyr", "Zephyr", "Cat XL"),
    ]
    ids = named_programme_ids(
        programmes,  # type: ignore[arg-type]
        "What do the saved notes for American Family say about the hurricane deductible?",
    )
    assert ids == {"p-family"}


def test_a_long_reading_keeps_the_matching_page_instead_of_stopping_at_two_thousand_characters():
    pages = [f"[Page {number}]\n" + ("Schedule filler about the account. " * 80) for number in range(1, 6)]
    pages.append("[Page 6]\nThe Boca Raton wind sublimit is 15 million.\n")
    text = "\n".join(pages)
    assert len(text) > 12_000
    assert text.find("Boca Raton") > 2_000
    picked = select_file_text(text, ["boca", "sublimit"], budget=8_000)
    assert "The Boca Raton wind sublimit is 15 million." in picked["text"]
    assert 6 in picked["pages"]
    assert picked["omittedChars"] > 2_000
    assert "was not copied" in picked["text"]
    assert cite_file("Company Update.pdf", picked["pages"]) == "Company Update.pdf · p. 6"

    slip = ("Schedule filler about the account. " * 80) + "The occurrence limit on the slip is forty million."
    assert 2_000 < len(slip) <= 12_000
    full = select_file_text(slip, [], budget=20_000)
    assert full["omittedChars"] == 0
    assert "forty million" in full["text"]
    assert "was not copied" not in full["text"]


def _create(name: str, **overrides) -> dict:
    payload = {
        "cedentName": name,
        "programmeName": f"{name} Tower",
        "treatyYear": 2027,
        "renewalPeriod": "J27",
        "office": "BDA",
        "underwriter": "Lead Underwriter",
        "broker": "Broker A",
        "status": "QUOTED",
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "limit": 40.0,
        "attachment": 60.0,
        "depositPremium": 8.0,
        "rol": 0.2,
        "writtenLine": 0.5,
        "signedLine": 0.4,
        "brokeragePct": 0.1,
        "currency": "USD",
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
        "simSetId": "sim-synth-cat-v1-100k",
    }
    payload.update(overrides)
    res = client.post("/api/contracts", json=payload)
    assert res.status_code == 200, res.text
    body = res.json()
    _CREATED.append(body["programmeId"])
    return body


def _submission(programme_id: str, filename: str, excerpt: str, *, ignored: bool = False) -> None:
    with get_session() as db:
        db.add(
            SubmissionDraftRecord(
                draft_id=f"sub-{uuid.uuid4().hex[:10]}",
                door="DROP_IN",
                status="PENDING_REVIEW",
                target_programme_id=programme_id,
                confirmed_programme_id=programme_id,
                source_filename=filename,
                source_file_type="PDF" if filename.lower().endswith(".pdf") else "TEXT",
                source_ref=filename,
                source_hash=uuid.uuid4().hex,
                ignored_for_notes=ignored,
                extracted_json=json.dumps({"rawExcerpt": excerpt}),
                graph_json="{}",
            )
        )
        db.commit()


def test_ask_quotes_saved_notes_files_and_programme_records_without_reading_locations(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("location rows or a YELT table were read")

    marker = uuid.uuid4().hex[:8]
    note = f"The saved hurricane deductible is two percent of TIV. Marker {marker}-NOTES."
    page = f"The Boca Raton wind sublimit is 15 million. Marker {marker}-PAGE."
    slip_phrase = f"The occurrence limit on the slip is forty million. Marker {marker}-SLIP."
    secret = f"IGNORED SECRET PHRASE marker {marker}-SECRET"
    deal_note = f"The broker confirmed the hours clause is 168 hours. Marker {marker}-DEAL."
    change_note = f"The endorsement changes the reinstatement. Marker {marker}-CHANGE."
    topic_note = f"The xylophone deductible applies only to this cedent. Marker {marker}-TOPIC."

    prior = _create("American Family", programmeName=f"Prior Tower {marker}", treatyYear=2026, status="BOUND")
    sim_id = f"sim-uploaded-{marker}"
    _SIM_IDS.append(sim_id)
    with get_session() as db:
        db.add(
            SimSetRecord(
                sim_set_id=sim_id,
                name=f"Uploaded YELT {marker}",
                source_format="YELT",
                event_catalog_id="vendor",
                num_trials=5000,
                total_events=120,
                currency="USD",
                region_perils_json='["US-FL-WS"]',
                loss_files_json="[]",
                parquet_path=f"/tmp/not-read-{marker}.parquet",
                content_hash=marker,
                is_industry_catalog=False,
            )
        )
        db.commit()
    programme = _create(
        "American Family",
        programmeName=f"Ask Notes Tower {marker}",
        priorContractId=prior["programmeId"],
        limit=40,
    )
    pid = programme["programmeId"]
    # Point the programme at the uploaded catalogue without reading its parquet.
    with get_session() as db:
        row = db.get(ContractRecord, pid)
        assert row is not None
        row.sim_set_id = sim_id
        db.commit()
    other = _create("Xylophone Cedent", programmeName=f"Topic Tower {marker}")

    saved = client.put(
        f"/api/programmes/{pid}/uw-memo",
        json={"updatedBy": "Underwriter", "sections": {"executiveSummary": note}},
    )
    assert saved.status_code == 200, saved.text
    topic = client.put(
        f"/api/programmes/{other['programmeId']}/uw-memo",
        json={"updatedBy": "Underwriter", "sections": {"keyTermsConcerns": topic_note}},
    )
    assert topic.status_code == 200, topic.text

    pages = [f"[Page {number}]\n" + ("Schedule filler about the account. " * 80) for number in range(1, 6)]
    pages.append(f"[Page 6]\n{page}\n")
    long_text = "\n".join(pages)
    assert len(long_text) > 12_000 and long_text.find(page) > 2_000
    slip = ("Schedule filler about the account. " * 80) + slip_phrase
    assert slip.find(slip_phrase) > 2_000
    _submission(pid, "Company Update.pdf", long_text)
    _submission(pid, "slip.txt", slip)
    _submission(pid, "private-reserve.pdf", secret, ignored=True)

    with get_session() as db:
        ProgramChangeNoteRecord.__table__.create(bind=db.get_bind(), checkfirst=True)
        db.add(
            ContractNoteRecord(
                note_id=f"note-{marker}",
                programme_id=pid,
                cedent_name="American Family",
                category="UNDERWRITING",
                author="Underwriter",
                body=deal_note,
            )
        )
        db.add(
            ProgramChangeNoteRecord(
                note_id=f"chg-{marker}",
                change_id=f"change-{marker}",
                programme_id=pid,
                status="PENDING_REVIEW",
                category="UNDERWRITING",
                body=change_note,
            )
        )
        db.add(
            AsIfBurnEventRecord(
                event_id=f"asif-{marker}",
                programme_id=pid,
                sort_order=0,
                year=2022,
                event_name=f"Hurricane Ian As If {marker}",
                occurrence_datetime="2022-09-28",
                pcs_status="FINAL",
                region="FL",
                peril="WS",
                region_peril_key="US-FL-WS",
                industry_loss_m=50.0,
                raw_ground_up=9.5,
                ldf=1.0,
            )
        )
        db.add(
            ExposureDatabaseRecord(
                db_name=f"edm-ask-{marker}",
                vendor_format="RMS_EDM",
                cedent_name="American Family",
                programme_id=pid,
                currency="USD",
                portfolios_json=json.dumps(
                    [
                        {
                            "portfolio_code": f"FL_WIND_{marker}",
                            "name": "Florida",
                            "region": "FL",
                            "tiv_m": 4200,
                            "counties": [{"county": "Miami-Dade", "state": "FL", "tivM": 900}],
                        },
                        {
                            "portfolio_code": f"TX_WIND_{marker}",
                            "name": "Texas",
                            "region": "TX",
                            "tiv_m": 1800,
                        },
                    ]
                ),
                content_hash=marker,
            )
        )
        db.add(
            CatModelRunRecord(
                job_id=f"job-{marker}",
                vendor="RMS",
                model_version="v23",
                programme_id=pid,
                edm_database_name=f"edm-ask-{marker}",
                status="completed",
                mode="live",
                sim_set_id=sim_id,
                linked_total_tiv_m=6000,
            )
        )
        db.commit()

    claim = client.post(
        "/api/claims",
        json={
            "claimNo": f"AF-{marker}",
            "programmeId": pid,
            "eventName": f"Hurricane Ian {marker}",
            "occurrenceDatetime": "2022-09-28T00:00:00Z",
            "regionPerilKey": "US-FL-WS",
            "groundUpLoss": 12.4,
            "status": "CASE_RESERVE",
            "note": "Bordereau",
        },
    )
    assert claim.status_code == 200, claim.text
    exposure = client.put(
        "/api/burn-cost/exposure",
        json={
            "programmeId": pid,
            "exposureTrendBasis": "TIV",
            "trendReferenceYear": 2026,
            "rows": [{"year": 2024, "tivM": 8800, "premiumM": 12.5, "policyCount": 1400}],
        },
    )
    assert exposure.status_code == 200, exposure.text
    layer = client.post(
        f"/api/contracts/{pid}/layers",
        json={"name": f"Coastal Occurrence {marker}", "limit": 25, "attachment": 50},
    )
    assert layer.status_code == 200, layer.text

    monkeypatch.setattr("app.services.llm_router.resolve_active_provider", lambda raw=None: ("DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""))
    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", boom)
    monkeypatch.setattr("app.exposure.catalog.anchor_state_tiv", boom)
    monkeypatch.setattr("app.exposure.catalog.build_client_exposure_detail", boom)
    monkeypatch.setattr("app.services.kraken_ask.anchor_state_tiv", boom)
    monkeypatch.setattr("app.services.sim_sets.SimSetStore.get_yelt", boom)

    viewed = client.post(
        "/api/ai/ask",
        json={
            "question": "what is the hurricane deductible in the saved notes",
            "programmeId": pid,
            "screen": "cms/notes",
        },
    )
    assert viewed.status_code == 200, viewed.text
    viewed_body = viewed.json()
    assert viewed_body["programmeId"] == pid
    assert note in viewed_body["answer"]
    assert "Underwriting Notes — Executive Summary" in viewed_body["answer"]
    assert deal_note in viewed_body["answer"]
    assert "Programme Notes — UNDERWRITING" in viewed_body["answer"]
    assert change_note in viewed_body["answer"]
    assert secret not in viewed_body["answer"]
    assert any(source["id"] == f"uw-memo:{pid}:executive_summary" for source in viewed_body["sources"])

    named = client.post(
        "/api/ai/ask",
        json={"question": "What do the saved notes for American Family say about the hurricane deductible?"},
    )
    assert named.status_code == 200, named.text
    assert note in named.json()["answer"]
    assert "Underwriting Notes — Executive Summary" in named.json()["answer"]

    topical = client.post("/api/ai/ask", json={"question": f"where is the xylophone deductible marker {marker}-TOPIC"})
    assert topical.status_code == 200, topical.text
    assert topic_note in topical.json()["answer"]

    asked = client.post(
        "/api/ai/ask",
        json={
            "question": (
                "What do Company Update.pdf and the slip say about the Boca Raton wind sublimit "
                "and the occurrence limit? Include claims, as-if events, yearly exposure, "
                f"the coastal layer, and cat results. Marker {marker}."
            ),
            "contextProgrammeId": pid,
            "screen": "cms/intake",
        },
    )
    assert asked.status_code == 200, asked.text
    answer = asked.json()["answer"]
    assert page in answer
    assert "Company Update.pdf · p. 6" in answer
    assert "was not copied" in answer
    assert slip_phrase in answer
    assert secret not in answer
    assert "private-reserve.pdf" in answer
    assert f"AF-{marker}" in answer
    assert "Claims Ledger" in answer
    assert f"Hurricane Ian As If {marker}" in answer
    assert "Historical Burn / As-If" in answer
    assert "9.5" in answer
    assert "Yearly Exposure & Trending Factors" in answer
    assert "8800" in answer
    assert f"Coastal Occurrence {marker}" in answer
    assert prior["programmeName"] in answer
    assert "FL 4200" in answer
    assert "Miami-Dade 900" in answer
    assert "TX 1800" in answer
    assert "Location rows were not read." in answer
    assert "5000 trials" in answer
    assert "OEP, AEP, EL, ROL, and tail metrics are not stored" in answer
    assert any(source["id"].startswith("file:") for source in asked.json()["sources"])
    assert any(source["id"] == "claims.ledger" for source in asked.json()["sources"])
    assert any(source["id"] == "burn.as-if" for source in asked.json()["sources"])
    assert any(source["id"] == "burn.yearly" for source in asked.json()["sources"])
    assert any(source["id"] == f"exposure.aggregate:{pid}" for source in asked.json()["sources"])
    assert any(source["id"] == f"cat.summary:{pid}" for source in asked.json()["sources"])


def test_the_configured_model_receives_the_records_after_the_session_closes(monkeypatch):
    marker = uuid.uuid4().hex[:8]
    sentence = f"Underwriter wrote the deductible note. Marker {marker}."
    programme = _create("Quokka Notes", programmeName=f"Model Tower {marker}")
    pid = programme["programmeId"]
    saved = client.put(
        f"/api/programmes/{pid}/uw-memo",
        json={"updatedBy": "Underwriter", "sections": {"executiveSummary": sentence}},
    )
    assert saved.status_code == 200, saved.text

    depth = {"n": 0}
    real_session = get_session

    @contextmanager
    def wrapped():
        depth["n"] += 1
        try:
            with real_session() as db:
                yield db
        finally:
            depth["n"] -= 1

    captured: dict = {}

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        captured["system"] = system_prompt
        captured["payload"] = user_payload
        captured["depth"] = depth["n"]
        return {"headline": "Deductible", "answer": sentence}, "GEMINI", "gemini-settings-model"

    monkeypatch.setattr("app.db.database.get_session", wrapped)
    monkeypatch.setattr("app.services.kraken_ask_context.get_session", wrapped)
    monkeypatch.setattr("app.services.contracts.get_session", wrapped)
    monkeypatch.setattr(
        "app.services.llm_router.resolve_active_provider",
        lambda raw=None: ("GEMINI", "gemini-settings-model", "key", ""),
    )
    monkeypatch.setattr("app.services.llm_router.complete_json_agnostic", fake)

    asked = client.post("/api/ai/ask", json={"question": "what is the deductible in the saved notes", "programmeId": pid})
    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["providerUsed"] == "GEMINI"
    assert body["modelUsed"] == "gemini-settings-model"
    assert body["sourcedFallback"] is False
    assert body["answer"] == sentence
    assert captured["depth"] == 0
    assert "platform" in captured["system"].lower()
    assert "desk" not in captured["system"].lower()
    assert "Underwriting Notes — Executive Summary" in captured["system"]
    notes = captured["payload"]["platformRecords"]["underwritingNotes"]
    assert any(item["body"] == sentence for item in notes)
    assert captured["payload"]["platformRecords"]["readLocationTable"] is False
    dumped = json.dumps(captured["payload"])
    assert "locationRows" not in dumped
    assert "build_client_exposure_detail" not in dumped
