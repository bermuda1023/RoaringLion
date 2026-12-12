"""Programme-watch ticks. IMAP is mocked. The scheduler starts only in tests that opt in."""

from __future__ import annotations

import base64
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_data_dir, get_session
from app.db.models import WatchedIngestionRecord
from app.main import app
from app.services.intake import SubmissionIntakeService
from app.services import program_watch as watch_mod

client = TestClient(app)


@pytest.fixture(autouse=True)
def _watch_flags(monkeypatch):
    monkeypatch.setenv("ROARING_LION_PROGRAM_WATCH_SYNTHETIC", "1")
    monkeypatch.delenv("ROARING_LION_PROGRAM_WATCH_SCHEDULER", raising=False)
    yield
    watch = getattr(client.app.state, "program_watch", None)
    if watch is not None:
        watch.stop_scheduler(timeout=2)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _events(kind: str | None = None) -> list[dict]:
    params = {}
    if kind:
        params["kind"] = kind
    res = client.get("/api/program-watch/events", params=params)
    assert res.status_code == 200, res.text
    return res.json()


def _keys_for(draft_id: str) -> list[str]:
    with get_session() as db:
        rows = (
            db.query(WatchedIngestionRecord)
            .filter(WatchedIngestionRecord.draft_id == draft_id)
            .order_by(WatchedIngestionRecord.created_at, WatchedIngestionRecord.id)
            .all()
        )
        return [r.external_key for r in rows]


def test_status_is_inactive_and_hides_credentials(monkeypatch):
    secret = "watch-secret-should-not-leak"
    monkeypatch.setenv("ROARING_LION_EMAIL_IMAP_HOST", "imap.example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_USERNAME", "submissions@example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_PASSWORD", secret)
    monkeypatch.setenv("ROARING_LION_SUBMISSIONS_EMAIL", "submissions@example.test")

    res = client.get("/api/program-watch/status")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["schedulerOptIn"] is False
    assert body["schedulerActive"] is False
    assert body["liveMail"] is False
    assert body["credentialsConfigured"] is True
    assert body["provider"] == "IMAP"
    assert body["inboxAddress"] == "submissions@example.test"
    assert secret not in res.text
    assert "password" not in body
    assert not any("program-watch" in t.name.lower() for t in threading.enumerate())


def test_disabled_email_source_keeps_the_fixture_queued(monkeypatch):
    monkeypatch.setattr(
        SubmissionIntakeService,
        "poll_email_inbox",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("live poll")),
    )
    client.put("/api/program-watch/sources/email", json={"enabled": False})
    queued = client.post(
        "/api/program-watch/synthetic/email",
        json={
            "messageId": "msg-held-1",
            "sender": "broker@example.test",
            "subject": "Hold this",
            "bodyText": "Not yet.",
            "attachments": [],
        },
    )
    assert queued.status_code == 200, queued.text
    tick = client.post("/api/program-watch/tick")
    assert tick.status_code == 200, tick.text
    assert tick.json()["emailProcessed"] == 0
    assert tick.json()["liveMail"] is False
    spool = get_data_dir() / "program_watch_spool" / queued.json()["spoolName"]
    assert spool.is_file()
    assert not any(ev["idempotencyKey"] == "email:msg-held-1:body" for ev in _events())


def test_body_only_update_uses_the_intake_body_key_once(monkeypatch):
    monkeypatch.setattr(
        SubmissionIntakeService,
        "poll_email_inbox",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("live poll")),
    )
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    message = {
        "messageId": "msg-body-1",
        "sender": "broker@example.test",
        "subject": "Farmers renewal note",
        "bodyText": "Subject only update: signed line unchanged.",
        "attachments": [],
    }
    assert client.post("/api/program-watch/synthetic/email", json=message).status_code == 200
    first = client.post("/api/program-watch/tick")
    assert first.status_code == 200, first.text
    assert first.json()["emailProcessed"] >= 1

    pending = [ev for ev in _events("DRAFT_PENDING") if ev["idempotencyKey"] == "email:msg-body-1:body"]
    assert len(pending) == 1
    ev = pending[0]
    assert ev["bodyOnly"] is True
    assert ev["emailText"] is None
    assert ev["sourceFilename"] == "email_body.txt"
    assert ev["door"] == "EMAIL"
    assert _keys_for(ev["draftId"]) == ["email:msg-body-1:body"]

    drafts = client.get("/api/intake/drafts", params={"door": "EMAIL"}).json()
    matches = [d for d in drafts if d["sourceRef"].endswith("Farmers renewal note") or d["groupLabel"] == "Farmers renewal note"]
    body_drafts = [d for d in matches if d["sourceFilename"] == "email_body.txt"]
    assert len(body_drafts) == 1

    assert client.post("/api/program-watch/synthetic/email", json=message).status_code == 200
    second = client.post("/api/program-watch/tick")
    assert second.status_code == 200, second.text
    assert second.json()["emailProcessed"] == 1
    again = [ev for ev in _events("DRAFT_PENDING") if ev["idempotencyKey"] == "email:msg-body-1:body"]
    assert len(again) == 1
    assert len(_keys_for(ev["draftId"])) == 1


def test_attachment_keeps_relevant_text_once_and_skips_a_duplicate_body(monkeypatch):
    monkeypatch.setattr(
        SubmissionIntakeService,
        "poll_email_inbox",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("live poll")),
    )
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    note = "Layer schedule attached."
    commentary = "Please review the limit change before confirming."
    queued = client.post(
        "/api/program-watch/synthetic/email",
        json={
            "messageId": "msg-note-1",
            "sender": "broker@example.test",
            "subject": "Farmers slip",
            "bodyText": f"Farmers slip\n> quoted thread\n{commentary}",
            "attachments": [{"filename": "slip.txt", "contentBase64": _b64(note)}],
        },
    )
    assert queued.status_code == 200, queued.text
    tick = client.post("/api/program-watch/tick")
    assert tick.status_code == 200, tick.text
    key = "email:msg-note-1:att:0:slip.txt"
    pending = [ev for ev in _events("DRAFT_PENDING") if ev["idempotencyKey"] == key]
    assert len(pending) == 1
    assert pending[0]["emailText"] == commentary
    assert pending[0]["bodyOnly"] is False
    assert pending[0]["sourceFilename"] == "slip.txt"
    assert _keys_for(pending[0]["draftId"])[0] == key
    assert not any(ev["idempotencyKey"] == "email:msg-note-1:body" for ev in _events())

    dup = client.post(
        "/api/program-watch/synthetic/email",
        json={
            "messageId": "msg-dup-1",
            "sender": "broker@example.test",
            "subject": "Same text",
            "bodyText": note,
            "attachments": [{"filename": "slip.txt", "contentBase64": _b64(note)}],
        },
    )
    assert dup.status_code == 200, dup.text
    assert client.post("/api/program-watch/tick").status_code == 200
    dup_events = [ev for ev in _events("DRAFT_PENDING") if ev["idempotencyKey"] == "email:msg-dup-1:att:0:slip.txt"]
    assert len(dup_events) == 1
    assert dup_events[0]["emailText"] is None
    assert not any(ev["idempotencyKey"] == "email:msg-dup-1:body" for ev in _events())


def test_folder_scan_reuses_folder_key_and_confirm_emits_once(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ROARING_LION_SUBMISSIONS_FOLDER_ROOT", str(tmp_path / "submissions_watch"))
    programme_id = "prog-farmers-us-27"
    other_id = "prog-pacific-eq-27"
    assert client.put(
        f"/api/intake/programmes/{programme_id}/watched-folder",
        json={"watchedFolder": "farmers-2027"},
    ).status_code == 200
    assert client.put(
        f"/api/intake/programmes/{other_id}/watched-folder",
        json={"watchedFolder": "pacific-2027"},
    ).status_code == 200
    assert client.put(f"/api/program-watch/sources/folders/{programme_id}", json={"enabled": True}).status_code == 200
    assert client.put(f"/api/program-watch/sources/folders/{other_id}", json={"enabled": True}).status_code == 200

    root = tmp_path / "submissions_watch"
    (root / "farmers-2027" / "note.txt").write_text("Farmers folder note\n", encoding="utf-8")
    (root / "pacific-2027" / "note.txt").write_text("Pacific folder note\n", encoding="utf-8")

    first = client.post("/api/program-watch/tick")
    assert first.status_code == 200, first.text
    assert first.json()["foldersScanned"] == 1
    assert first.json()["filesPickedUp"] == 1

    second = client.post("/api/program-watch/tick")
    assert second.status_code == 200, second.text
    assert second.json()["filesPickedUp"] == 1

    folder_events = [
        ev for ev in _events("DRAFT_PENDING") if ev["door"] == "FOLDER" and ev["sourceFilename"] == "note.txt"
    ]
    assert len(folder_events) == 2
    programmes = {ev["programmeId"] for ev in folder_events}
    assert programmes == {programme_id, other_id}
    for ev in folder_events:
        keys = _keys_for(ev["draftId"])
        assert ev["idempotencyKey"] in keys
        assert ev["idempotencyKey"].startswith(f"folder:{ev['programmeId']}:note.txt:")
        assert ev["matchStatus"] == "EXPLICIT"

    third = client.post("/api/program-watch/tick")
    assert third.json()["filesPickedUp"] == 0
    assert len([ev for ev in _events("DRAFT_PENDING") if ev["door"] == "FOLDER" and ev["sourceFilename"] == "note.txt"]) == 2

    farmers = next(ev for ev in folder_events if ev["programmeId"] == programme_id)
    conf = client.post(f"/api/intake/drafts/{farmers['draftId']}/confirm", json={})
    assert conf.status_code == 200, conf.text
    assert conf.json()["draft"]["status"] == "CONFIRMED"

    after = client.post("/api/program-watch/tick")
    assert after.status_code == 200, after.text
    confirmed = [
        ev for ev in _events("DRAFT_CONFIRMED") if ev["draftId"] == farmers["draftId"]
    ]
    assert len(confirmed) == 1
    assert confirmed[0]["idempotencyKey"] == f"{farmers['idempotencyKey']}@confirmed"
    assert confirmed[0]["programmeId"] == programme_id
    assert confirmed[0]["emailText"] is None

    repeat = client.post("/api/program-watch/tick")
    assert len([ev for ev in _events("DRAFT_CONFIRMED") if ev["draftId"] == farmers["draftId"]]) == 1

    client.put(f"/api/program-watch/sources/folders/{programme_id}", json={"enabled": False})
    client.put(f"/api/program-watch/sources/folders/{other_id}", json={"enabled": False})
    client.put(f"/api/intake/programmes/{programme_id}/watched-folder", json={"watchedFolder": None})
    client.put(f"/api/intake/programmes/{other_id}/watched-folder", json={"watchedFolder": None})


def test_transient_email_retries_and_a_bad_fixture_does_not_block_the_next(monkeypatch):
    monkeypatch.setattr(watch_mod, "retry_delay_seconds", lambda attempt: 0)
    real = SubmissionIntakeService.ingest_email_message
    state = {"flaky": 0}

    def wrapped(self, msg):
        if msg.message_id == "msg-bad-1":
            raise ValueError("deterministic fixture failure")
        if msg.message_id == "msg-flaky-1" and state["flaky"] == 0:
            state["flaky"] += 1
            raise OSError("temporary spool read")
        return real(self, msg)

    monkeypatch.setattr(SubmissionIntakeService, "ingest_email_message", wrapped)
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    for message_id, subject in (("msg-bad-1", "Bad"), ("msg-ok-1", "Ok")):
        res = client.post(
            "/api/program-watch/synthetic/email",
            json={
                "messageId": message_id,
                "sender": "broker@example.test",
                "subject": subject,
                "bodyText": subject,
                "attachments": [],
            },
        )
        assert res.status_code == 200, res.text
    settled = client.post("/api/program-watch/tick")
    assert settled.status_code == 200, settled.text
    assert settled.json()["emailFailed"] >= 1
    assert any(ev["idempotencyKey"] == "email:msg-ok-1:body" for ev in _events("DRAFT_PENDING"))
    assert not any(ev["idempotencyKey"].startswith("email:msg-bad-1:") for ev in _events())

    flaky = client.post(
        "/api/program-watch/synthetic/email",
        json={
            "messageId": "msg-flaky-1",
            "sender": "broker@example.test",
            "subject": "Flaky",
            "bodyText": "Flaky",
            "attachments": [],
        },
    )
    assert flaky.status_code == 200, flaky.text
    first = client.post("/api/program-watch/tick")
    assert first.status_code == 200, first.text
    assert first.json()["emailRetried"] >= 1
    assert not any(ev["idempotencyKey"] == "email:msg-flaky-1:body" for ev in _events())
    second = client.post("/api/program-watch/tick")
    assert second.status_code == 200, second.text
    assert [ev for ev in _events("DRAFT_PENDING") if ev["idempotencyKey"] == "email:msg-flaky-1:body"]


def test_assessment_cursor_keeps_same_timestamp_retries_failure_and_sees_confirm(monkeypatch):
    """Same updated_at is not dropped, a failed tick does not move the cursor, a confirm is a new row."""
    from datetime import datetime, timezone

    from app.db.models import SubmissionDraftRecord
    from app.db.program_changes import ProgramChangeRecord
    from app.models.program_changes import AssessReadyResult
    from app.services import program_changes as changes

    real = changes.assess_ready_drafts
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    monkeypatch.setattr(changes, "assess_ready_drafts", lambda **kwargs: AssessReadyResult())
    draft_ids: list[str] = []
    for message_id, subject in (
        ("msg-cursor-b", "prog-farmers-us-27 second"),
        ("msg-cursor-a", "prog-farmers-us-27 first"),
    ):
        queued = client.post(
            "/api/program-watch/synthetic/email",
            json={
                "messageId": message_id,
                "sender": "broker@example.test",
                "subject": subject,
                "bodyText": subject,
                "attachments": [],
            },
        )
        assert queued.status_code == 200, queued.text
    ingested = client.post("/api/program-watch/tick")
    assert ingested.status_code == 200, ingested.text
    for message_id in ("msg-cursor-b", "msg-cursor-a"):
        match = [ev for ev in _events("DRAFT_PENDING") if ev["idempotencyKey"] == f"email:{message_id}:body"]
        assert len(match) == 1
        draft_ids.append(match[0]["draftId"])

    stamp = datetime(2020, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    from app.services.program_watch_store import ProgramWatchCursorRecord

    with get_session() as db:
        for draft_id in draft_ids:
            row = db.get(SubmissionDraftRecord, draft_id)
            assert row is not None
            row.updated_at = stamp
        cursor = db.get(ProgramWatchCursorRecord, "assess_ready")
        if cursor is None:
            db.add(ProgramWatchCursorRecord(cursor_name="assess_ready", stamp=stamp.isoformat(), row_id=""))
        else:
            cursor.stamp = stamp.isoformat()
            cursor.row_id = ""
        db.commit()

    state = {"fail": True}

    def flaky(**kwargs):
        if state["fail"]:
            state["fail"] = False
            raise OSError("assessment store unavailable")
        return real(**kwargs)

    monkeypatch.setattr(changes, "assess_ready_drafts", flaky)
    monkeypatch.setattr(watch_mod, "MAX_DRAFTS_PER_TICK", 1)
    failed = client.post("/api/program-watch/tick")
    assert failed.status_code == 200, failed.text
    assert failed.json()["changesAssessed"] == 0
    with get_session() as db:
        assert db.query(ProgramChangeRecord).filter(ProgramChangeRecord.draft_id.in_(draft_ids)).count() == 0

    monkeypatch.setattr(changes, "assess_ready_drafts", real)
    first = client.post("/api/program-watch/tick")
    second = client.post("/api/program-watch/tick")
    assert first.status_code == 200 and second.status_code == 200
    with get_session() as db:
        rows = (
            db.query(ProgramChangeRecord)
            .filter(ProgramChangeRecord.draft_id.in_(draft_ids))
            .all()
        )
        seen = {r.draft_id for r in rows}
    assert seen == set(draft_ids)

    confirmed_id = sorted(draft_ids)[0]
    conf = client.post(f"/api/intake/drafts/{confirmed_id}/confirm", json={})
    assert conf.status_code == 200, conf.text
    monkeypatch.setattr(watch_mod, "MAX_DRAFTS_PER_TICK", 50)
    again = client.post("/api/program-watch/tick")
    assert again.status_code == 200, again.text
    with get_session() as db:
        authorities = {
            r.link_authority
            for r in db.query(ProgramChangeRecord).filter(ProgramChangeRecord.draft_id == confirmed_id).all()
        }
    assert "SUGGESTED" in authorities
    assert "CONFIRMED_CHOICE" in authorities


def test_unknown_programme_and_missing_message_id_are_rejected():
    missing = client.put("/api/program-watch/sources/folders/prog-does-not-exist", json={"enabled": True})
    assert missing.status_code == 404
    no_id = client.post(
        "/api/program-watch/synthetic/email",
        json={"sender": "broker@example.test", "subject": "No id", "bodyText": "x", "attachments": []},
    )
    assert no_id.status_code == 422


def test_synthetic_email_is_absent_without_the_flag(monkeypatch):
    monkeypatch.delenv("ROARING_LION_PROGRAM_WATCH_SYNTHETIC", raising=False)
    missing = client.post(
        "/api/program-watch/synthetic/email",
        json={
            "messageId": "msg-hidden",
            "sender": "broker@example.test",
            "subject": "Hidden",
            "bodyText": "Hidden",
            "attachments": [],
        },
    )
    assert missing.status_code == 404


def test_every_message_excerpt_event_is_committed_before_assessment(monkeypatch):
    """Several messages in one tick each have a committed excerpt event before assessment runs."""
    from app.services import program_changes as changes
    from app.services.program_watch_store import ProgramWatchEventRecord

    snapshots: list[dict[str, str]] = []
    real = changes.assess_ready_drafts

    def spy(**kwargs):
        with get_session() as db:
            rows = db.query(ProgramWatchEventRecord).all()
        snapshots.append({row.idempotency_key: row.email_text or "" for row in rows})
        return real(**kwargs)

    monkeypatch.setattr(changes, "assess_ready_drafts", spy)
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    alpha = "Watch excerpt alpha: raise the occurrence retention."
    beta = "Watch excerpt beta: hold the ceded commission."
    for message_id, sentence in (("msg-order-1", alpha), ("msg-order-2", beta)):
        queued = client.post(
            "/api/program-watch/synthetic/email",
            json={
                "messageId": message_id,
                "sender": "broker@example.test",
                "subject": f"prog-farmers-us-27 {message_id}",
                "bodyText": f"prog-farmers-us-27\n{sentence}",
                "attachments": [{"filename": "slip.txt", "contentBase64": _b64("schedule rows only")}],
            },
        )
        assert queued.status_code == 200, queued.text
    tick = client.post("/api/program-watch/tick")
    assert tick.status_code == 200, tick.text
    assert snapshots, "assessment did not run"
    for snap in snapshots:
        assert alpha in snap.get("email:msg-order-1:att:0:slip.txt", "")
        assert beta in snap.get("email:msg-order-2:att:0:slip.txt", "")


def test_mocked_imap_commits_each_excerpt_before_assessment(monkeypatch):
    import socket
    from email.message import EmailMessage

    import app.services.intake as intake_mod
    from app.services import program_changes as changes
    from app.services.program_watch_store import ProgramWatchEventRecord

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live socket")),
    )
    alpha = "Watch excerpt alpha from imap."
    beta = "Watch excerpt beta from imap."
    raws: dict[bytes, bytes] = {}
    for num, sentence, message_id in (
        (b"1", alpha, "imap-order-1"),
        (b"2", beta, "imap-order-2"),
    ):
        message = EmailMessage()
        message["Message-ID"] = f"<{message_id}@test>"
        message["From"] = "broker@example.test"
        message["Subject"] = f"prog-farmers-us-27 {message_id}"
        message.set_content(f"prog-farmers-us-27\n{sentence}\n")
        message.add_attachment(b"schedule rows only\n", maintype="text", subtype="plain", filename="slip.txt")
        raws[num] = message.as_bytes()

    class FakeIMAP:
        def __init__(self, host, port, ssl_context=None):
            self.host = host

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, password):
            return ("OK", [b"ok"])

        def select(self, mailbox):
            return ("OK", [b"2"])

        def search(self, charset, criterion):
            assert criterion == "UNSEEN"
            return ("OK", [b"1 2"])

        def fetch(self, num, cmd):
            if "RFC822.SIZE" in cmd:
                return ("OK", [f"{num.decode()} (RFC822.SIZE {len(raws[num])})".encode()])
            return ("OK", [(b"1 (BODY[] {10})", raws[num])])

        def store(self, num, op, flags):
            return ("OK", [b"ok"])

    monkeypatch.setattr(intake_mod.imaplib, "IMAP4_SSL", FakeIMAP)
    snapshots: list[dict[str, str]] = []
    real = changes.assess_ready_drafts

    def spy(**kwargs):
        with get_session() as db:
            rows = db.query(ProgramWatchEventRecord).all()
        snapshots.append({row.idempotency_key: row.email_text or "" for row in rows})
        return real(**kwargs)

    monkeypatch.setattr(changes, "assess_ready_drafts", spy)
    monkeypatch.setenv("ROARING_LION_EMAIL_IMAP_HOST", "imap.example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_USERNAME", "submissions@example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_PASSWORD", "secret")
    monkeypatch.setenv("ROARING_LION_SUBMISSIONS_EMAIL", "submissions@example.test")
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    tick = client.post("/api/program-watch/tick")
    assert tick.status_code == 200, tick.text
    assert tick.json()["liveMail"] is True
    assert tick.json()["emailProcessed"] >= 2
    assert snapshots
    for snap in snapshots:
        joined = "\n".join(snap.values())
        assert alpha in joined
        assert beta in joined
    from app.db.program_changes import ProgramChangeRerunRecord

    with get_session() as db:
        assert db.query(ProgramChangeRerunRecord).count() == 0


def test_failed_folder_file_stays_in_place(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ROARING_LION_SUBMISSIONS_FOLDER_ROOT", str(tmp_path / "root"))
    programme_id = "prog-eurowind-27"
    assert client.put(
        f"/api/intake/programmes/{programme_id}/watched-folder",
        json={"watchedFolder": "euro-2027"},
    ).status_code == 200
    assert client.put(f"/api/program-watch/sources/folders/{programme_id}", json={"enabled": True}).status_code == 200
    folder = tmp_path / "root" / "euro-2027"
    folder.mkdir(parents=True, exist_ok=True)
    bad = folder / "bad.xlsx"
    good = folder / "note.txt"
    bad_bytes = b"this is not a workbook"
    bad.write_bytes(bad_bytes)
    good.write_text("Euro wind folder note\n", encoding="utf-8")
    modified = bad.stat().st_mtime_ns
    tick = client.post("/api/program-watch/tick")
    assert tick.status_code == 200, tick.text
    assert bad.read_bytes() == bad_bytes
    assert bad.stat().st_mtime_ns == modified
    assert good.read_text(encoding="utf-8") == "Euro wind folder note\n"
    assert not (folder / ".program_watch_rejected").exists()
    rejected = client.get("/api/program-watch/rejections", params={"programmeId": programme_id}).json()
    assert any(
        row["filename"] == "bad.xlsx" and row["fingerprint"].startswith(f"folder:{programme_id}:bad.xlsx:")
        for row in rejected
    )
    assert any(
        ev["sourceFilename"] == "note.txt" and ev["programmeId"] == programme_id for ev in _events("DRAFT_PENDING")
    )
    client.put(f"/api/program-watch/sources/folders/{programme_id}", json={"enabled": False})
    client.put(f"/api/intake/programmes/{programme_id}/watched-folder", json={"watchedFolder": None})


def test_scheduler_stays_off_until_deployment_opt_in_and_ticks_on_a_mock(monkeypatch):
    import socket

    import app.services.intake as intake_mod
    from app.db.program_changes import ProgramChangeRerunRecord
    from app.models.intake import EmailPollResult

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live socket")),
    )
    monkeypatch.setattr(
        intake_mod.imaplib,
        "IMAP4_SSL",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live imap")),
    )
    calls = {"n": 0}

    def fake_poll(self, max_messages=20, on_message=None):
        calls["n"] += 1
        return EmailPollResult(
            connected=True,
            inbox_address="submissions@example.test",
            processed_count=0,
            skipped_count=0,
            drafts=[],
        )

    monkeypatch.setattr(SubmissionIntakeService, "poll_email_inbox", fake_poll)
    svc = client.app.state.program_watch
    with get_session() as db:
        reruns_before = db.query(ProgramChangeRerunRecord).count()
    assert svc.start_scheduler_if_deployed() is False
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    with get_session() as db:
        assert db.query(ProgramChangeRerunRecord).count() == reruns_before
    quiet = client.get("/api/program-watch/status").json()
    assert quiet["schedulerOptIn"] is False
    assert quiet["schedulerActive"] is False
    assert not any(thread.name == "program-watch" for thread in threading.enumerate())

    monkeypatch.setenv("ROARING_LION_EMAIL_IMAP_HOST", "imap.example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_USERNAME", "submissions@example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_PASSWORD", "secret")
    monkeypatch.setenv("ROARING_LION_SUBMISSIONS_EMAIL", "submissions@example.test")
    armed = client.get("/api/program-watch/status").json()
    assert armed["liveMail"] is True
    assert armed["schedulerActive"] is False

    assert svc.start_scheduler(interval_seconds=0.05) is True
    assert svc.start_scheduler(interval_seconds=0.05) is False
    assert len([thread for thread in threading.enumerate() if thread.name == "program-watch"]) == 1
    deadline = time.time() + 2
    while calls["n"] < 2 and time.time() < deadline:
        time.sleep(0.02)
    assert calls["n"] >= 2
    svc.stop_scheduler(timeout=2)
    assert svc._runner.running() is False
    stopped = calls["n"]
    time.sleep(0.25)
    assert calls["n"] == stopped

    monkeypatch.setenv("ROARING_LION_PROGRAM_WATCH_SCHEDULER", "1")
    assert svc.start_scheduler_if_deployed() is True
    assert client.get("/api/program-watch/status").json()["schedulerOptIn"] is True
    svc.stop_scheduler(timeout=2)


def test_scheduled_mocked_imap_fills_email_text_for_assessment(monkeypatch):
    """The scheduler's mocked IMAP poll writes program_watch_email_text, and assessment quotes that row."""
    import socket
    from email.message import EmailMessage

    import app.services.intake as intake_mod
    from app.db.program_changes import ProgramChangeRerunRecord
    from app.services.program_watch_store import ProgramWatchEmailTextRecord

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live socket")),
    )
    sentence = "Please model the Florida wind as a secondary modifier only. Limits and TIV are unchanged."
    message = EmailMessage()
    message["Message-ID"] = "<imap-sched-model@test>"
    message["From"] = "broker@example.test"
    message["Subject"] = "Submission for prog-farmers-us-27"
    message.set_content(f"{sentence}\n> Please model the quoted hurricane aggregate from last year.\n")
    message.add_attachment(b"schedule rows only\n", maintype="text", subtype="plain", filename="sched-slip.txt")
    raw = message.as_bytes()

    class FakeIMAP:
        def __init__(self, host, port, ssl_context=None):
            self.host = host

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, password):
            return ("OK", [b"ok"])

        def select(self, mailbox):
            return ("OK", [b"1"])

        def search(self, charset, criterion):
            assert criterion == "UNSEEN"
            return ("OK", [b"1"])

        def fetch(self, num, cmd):
            if "RFC822.SIZE" in cmd:
                return ("OK", [f"1 (RFC822.SIZE {len(raw)})".encode()])
            return ("OK", [(b"1 (BODY[] {10})", raw)])

        def store(self, num, op, flags):
            return ("OK", [b"ok"])

    monkeypatch.setattr(intake_mod.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setenv("ROARING_LION_EMAIL_IMAP_HOST", "imap.example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_USERNAME", "submissions@example.test")
    monkeypatch.setenv("ROARING_LION_EMAIL_PASSWORD", "secret")
    monkeypatch.setenv("ROARING_LION_SUBMISSIONS_EMAIL", "submissions@example.test")
    svc = client.app.state.program_watch
    quiet = client.get("/api/program-watch/status").json()
    assert quiet["schedulerOptIn"] is False
    assert quiet["schedulerActive"] is False
    client.put("/api/program-watch/sources/email", json={"enabled": True})
    with get_session() as db:
        reruns_before = db.query(ProgramChangeRerunRecord).count()
    assert svc.start_scheduler(interval_seconds=0.05) is True
    active = client.get("/api/program-watch/status").json()
    assert active["schedulerActive"] is True
    try:
        excerpt_row = None
        deadline = time.time() + 6
        while time.time() < deadline and excerpt_row is None:
            with get_session() as db:
                excerpt_row = next(
                    (
                        row
                        for row in db.query(ProgramWatchEmailTextRecord).all()
                        if sentence in (row.excerpt or "") and row.body_only is False
                    ),
                    None,
                )
            if excerpt_row is None:
                time.sleep(0.05)
        assert excerpt_row is not None, "program_watch_email_text did not receive the attachment commentary"
        note = ""
        deadline = time.time() + 6
        while time.time() < deadline and not note:
            listed = client.get("/api/program-changes", params={"programmeId": "prog-farmers-us-27"})
            assert listed.status_code == 200, listed.text
            for change in listed.json():
                if change.get("sourceFilename") != "sched-slip.txt":
                    continue
                assert change["jobLaunched"] is False
                assert change["rerun"]["launched"] is False
                assert change["rerun"]["state"] != "EXECUTED"
                body = "\n".join(item.get("body") or "" for item in change.get("notes") or [])
                if sentence in body and "program_watch.emailText" in body:
                    note = body
            if not note:
                time.sleep(0.05)
        assert "program_watch.emailText" in note
        assert "quoted hurricane aggregate" not in note
        with get_session() as db:
            assert db.query(ProgramChangeRerunRecord).count() == reruns_before
    finally:
        svc.stop_scheduler(timeout=2)
        assert svc._runner.running() is False
