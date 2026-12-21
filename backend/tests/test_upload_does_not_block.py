"""Drop-in ingest must not stall the one API event loop, and must not hold SQLite across AI calls.

Provider calls are mocked. Nothing in this module contacts a live model.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.database import get_session
from app.db.models import AiNoteDraftRecord, SubmissionDraftRecord
from app.main import app
from app.services import kraken_ask
from app.services.contracts import ContractStore
from app.services.intake import intake_files_dir
from app.services.intake_gate import wait_for_note_refresh
from app.services.intake_parsers import parse_submission_bytes
from app.services.llm_router import SECTION_KEYS, AiSettingsUpdateRequest, save_ai_settings

_SLIP = b"Cedent: Northwind Assurance\nProgramme: Gulf Wind\nCover 40 excess 10.\n"


def _forbid_location_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args, **_kwargs):
        raise AssertionError("location rows were read")

    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", _boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", _boom)
    monkeypatch.setattr("app.exposure.catalog.anchor_state_tiv", _boom)
    monkeypatch.setattr("app.exposure.catalog.build_client_exposure_detail", _boom)
    monkeypatch.setattr("app.services.kraken_ask.anchor_state_tiv", _boom)


def _forbid_live_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args, **_kwargs):
        raise AssertionError("live AI call")

    monkeypatch.setattr("app.services.llm_router.httpx.post", _boom)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        timeout=30.0,
    )


async def _wait_until(flag: threading.Event, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not flag.is_set():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for ingest to reach the blocked call")
        await asyncio.sleep(0.02)


def test_sqlite_connection_uses_wal_and_a_30s_busy_timeout() -> None:
    with get_session() as db:
        dialect = db.get_bind().dialect.name
        if dialect == "sqlite":
            mode = db.execute(text("PRAGMA journal_mode")).scalar()
            busy = db.execute(text("PRAGMA busy_timeout")).scalar()
            sync = db.execute(text("PRAGMA synchronous")).scalar()
            assert str(mode).lower() == "wal"
            assert int(busy) == 30000
            # NORMAL is 1. FULL is 2.
            assert int(sync) == 1
            return
        assert dialect == "postgresql"
        # Postgres has no SQLite journal. WAL is the server default, and a reader
        # must still see committed rows while another session holds a write.
        wal = db.execute(text("SHOW wal_level")).scalar()
        assert str(wal).lower() in {"replica", "logical"}
        isolation = db.execute(text("SHOW default_transaction_isolation")).scalar()
        assert str(isolation).lower() == "read committed"


def test_health_and_reads_stay_up_while_ingest_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blocked parse used to freeze the event loop. Health and a DB read must return anyway."""
    _forbid_location_reads(monkeypatch)
    _forbid_live_ai(monkeypatch)
    entered = threading.Event()
    release = threading.Event()

    def blocked(raw_bytes: bytes, *, filename: str, hint_subject: str = ""):
        entered.set()
        assert release.wait(8), "parse was not released"
        return parse_submission_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)

    monkeypatch.setattr("app.services.intake.parse_submission_bytes", blocked)

    async def _run() -> None:
        async with _client() as client:
            task = asyncio.create_task(
                client.post("/api/intake/drop-in", files={"file": ("slip.txt", _SLIP, "text/plain")})
            )
            try:
                await _wait_until(entered)
                started = time.perf_counter()
                health = await client.get("/api/health")
                contracts = await client.get("/api/contracts")
                options = await client.options(
                    "/api/health",
                    headers={
                        "Origin": "https://desk.example",
                        "Access-Control-Request-Method": "GET",
                    },
                )
                elapsed = time.perf_counter() - started
            finally:
                release.set()
                response = await task
        assert response.status_code == 200, response.text
        assert health.status_code == 200, health.text
        assert health.json()["status"] == "ok"
        assert contracts.status_code == 200, contracts.text
        assert elapsed < 1.0, f"health and contract list took {elapsed:.2f}s while parse was blocked"
        assert options.status_code in (200, 204)
        allow = options.headers.get("access-control-allow-origin")
        assert allow in ("*", "https://desk.example")

    try:
        asyncio.run(_run())
    finally:
        release.set()
        wait_for_note_refresh()


def test_a_second_upload_waits_until_the_first_parse_finishes(monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_location_reads(monkeypatch)
    _forbid_live_ai(monkeypatch)
    first_inside = threading.Event()
    release_first = threading.Event()
    order: list[tuple[str, str]] = []
    guard = threading.Lock()

    def blocked(raw_bytes: bytes, *, filename: str, hint_subject: str = ""):
        with guard:
            order.append(("enter", filename))
        try:
            if filename == "first.txt":
                first_inside.set()
                assert release_first.wait(8), "first parse was not released"
            return parse_submission_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)
        finally:
            with guard:
                order.append(("exit", filename))

    monkeypatch.setattr("app.services.intake.parse_submission_bytes", blocked)

    async def _run() -> None:
        async with _client() as client:
            first = asyncio.create_task(
                client.post("/api/intake/drop-in", files={"file": ("first.txt", _SLIP, "text/plain")})
            )
            second = asyncio.create_task(
                client.post("/api/intake/drop-in", files={"file": ("second.txt", _SLIP, "text/plain")})
            )
            try:
                await _wait_until(first_inside)
                await asyncio.sleep(0.3)
                with guard:
                    assert order == [("enter", "first.txt")]
            finally:
                release_first.set()
                first_response, second_response = await asyncio.gather(first, second)
        assert first_response.status_code == 200, first_response.text
        assert second_response.status_code == 200, second_response.text
        with guard:
            assert order.index(("exit", "first.txt")) < order.index(("enter", "second.txt"))

    try:
        asyncio.run(_run())
    finally:
        release_first.set()
        wait_for_note_refresh()


def test_drop_in_returns_before_note_refresh_and_health_stays_up(monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_location_reads(monkeypatch)
    _forbid_live_ai(monkeypatch)
    started = threading.Event()
    hold = threading.Event()
    response_sent = threading.Event()

    def refresh(programme_id: str, source_hash: str, store: ContractStore) -> list[str]:
        del programme_id, source_hash, store
        started.set()
        assert hold.wait(8), "note refresh was not released"
        return []

    monkeypatch.setattr("app.services.kraken_ask.refresh_notes_for_new_file", refresh)

    async def _run() -> None:
        async with _client() as client:
            created = await client.post(
                "/api/contracts",
                json={
                    "cedentName": "Slot Re",
                    "programmeName": "Slot XL",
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
                },
            )
            assert created.status_code == 200, created.text
            programme_id = created.json()["programmeId"]

            async def _upload() -> httpx.Response:
                response = await client.post(
                    "/api/intake/drop-in",
                    data={"programme_id": programme_id},
                    files={"file": ("slip.txt", _SLIP, "text/plain")},
                )
                response_sent.set()
                return response

            task = asyncio.create_task(_upload())
            try:
                await _wait_until(started)
                for _ in range(50):
                    if response_sent.is_set():
                        break
                    await asyncio.sleep(0.02)
                assert response_sent.is_set(), "upload response waited for note refresh"
                started_at = time.perf_counter()
                health = await client.get("/api/health")
                elapsed = time.perf_counter() - started_at
            finally:
                hold.set()
                response = await task
        assert response.status_code == 200, response.text
        assert response.json()["targetProgrammeId"] == programme_id
        assert health.status_code == 200, health.text
        assert elapsed < 1.0

    try:
        asyncio.run(_run())
    finally:
        hold.set()
        wait_for_note_refresh()


def test_file_reread_and_note_compose_close_the_session_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """A note refresh uses the stored excerpt. The provider call does not hold a session."""
    _forbid_location_reads(monkeypatch)
    _forbid_live_ai(monkeypatch)
    depth = {"n": 0}
    real_get = kraken_ask.get_session

    class _Tracking:
        def __init__(self) -> None:
            self._session = real_get()

        def __enter__(self):
            depth["n"] += 1
            return self._session.__enter__()

        def __exit__(self, exc_type, exc, tb):
            try:
                return self._session.__exit__(exc_type, exc, tb)
            finally:
                depth["n"] -= 1

    monkeypatch.setattr(kraken_ask, "get_session", lambda: _Tracking())
    saw = {"parse": 0, "compose": 0}

    def _parse(raw_bytes: bytes, *, filename: str, hint_subject: str = ""):
        assert depth["n"] == 0, "parse_submission_bytes ran with a database session open"
        saw["parse"] += 1
        return parse_submission_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)

    def _compose(*, system_prompt: str, user_payload: dict, timeout_s: float = 22.0, images=None):
        del system_prompt, timeout_s, images
        assert depth["n"] == 0, "the provider call ran with a database session open"
        saw["compose"] += 1
        return {"headline": "Heard", "answer": "From the submission: quoted slip."}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.intake_parsers.parse_submission_bytes", _parse)
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", _compose)
    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])

    client = TestClient(app)
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Session Re",
            "programmeName": "Session XL",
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
        },
    )
    assert created.status_code == 200, created.text
    programme_id = created.json()["programmeId"]
    source_hash = "hash-session-close"
    draft_id = f"sub-{uuid.uuid4().hex[:10]}"
    (intake_files_dir() / f"{draft_id}.txt").write_bytes(_SLIP)
    now = datetime.now(timezone.utc)
    with get_session() as db:
        db.add(
            SubmissionDraftRecord(
                draft_id=draft_id,
                door="DROP_IN",
                status="PENDING_REVIEW",
                target_programme_id=programme_id,
                source_filename="slip.txt",
                source_file_type="TEXT",
                source_ref="slip.txt",
                source_hash=source_hash,
                extracted_json="{}",
                graph_json='{"graph_id":"graph-session-close","name":"Session","nodes":[],"edges":[]}',
            )
        )
        db.add(
            AiNoteDraftRecord(
                draft_id=f"aid-{uuid.uuid4().hex[:8]}",
                programme_id=programme_id,
                section="EXECUTIVE_SUMMARY",
                category="UNDERWRITING",
                scope="programme",
                status="PENDING_REVIEW",
                body="No figures were extracted from the stored file.",
                trigger="FILES",
                idempotency_key=f"files:{programme_id}:EXECUTIVE_SUMMARY:{source_hash}",
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()
    saved = client.put(
        "/api/ai/settings",
        json={
            "provider": "AUTO",
            "model": "",
            "baseUrl": "",
            "automationMode": "COPILOT",
            "sectionModes": {
                "EXECUTIVE_SUMMARY": "ON_NEW_FILES",
                "EXPOSURE_TIV": "OFF",
                "LOSS_EXPERIENCE": "OFF",
                "STRUCTURE_PRICING": "OFF",
                "KEY_TERMS": "OFF",
                "LINE_SIZING": "OFF",
            },
            "sectionInstructions": {},
        },
    )
    assert saved.status_code == 200, saved.text

    try:
        kraken_ask.refresh_notes_for_new_file(programme_id, source_hash, ContractStore())

        assert saw["parse"] == 0
        assert saw["compose"] >= 1
        assert depth["n"] == 0
        listed = client.get("/api/ai/drafts", params={"programmeId": programme_id, "status": "PENDING_REVIEW"})
        assert listed.status_code == 200, listed.text
        note = next(item for item in listed.json() if item["section"] == "EXECUTIVE_SUMMARY")
        assert "From the submission: quoted slip." in note["body"]
    finally:
        save_ai_settings(
            AiSettingsUpdateRequest(
                provider="AUTO",
                model="",
                api_key="",
                section_modes={key: "OFF" for key in SECTION_KEYS},
                section_instructions={},
            )
        )
        with get_session() as db:
            draft_row = db.get(SubmissionDraftRecord, draft_id)
            if draft_row is not None:
                db.delete(draft_row)
            db.query(AiNoteDraftRecord).filter(AiNoteDraftRecord.programme_id == programme_id).delete()
            db.commit()
