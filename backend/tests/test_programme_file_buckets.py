"""Tests for lazy per-programme file buckets and Legal Contract stage classification."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.db.database import get_session
from app.db.models import SubmissionDraftRecord
from app.main import app
from app.services.programme_files import programme_files_root

client = TestClient(app)


@pytest.fixture(autouse=True)
def _cleanup_created_bucket_deals_and_drafts():
    before_ids = {c["programmeId"] for c in client.get("/api/contracts").json()}
    with get_session() as db:
        before_drafts = {d.draft_id for d in db.query(SubmissionDraftRecord).all()}
    yield
    after_ids = {c["programmeId"] for c in client.get("/api/contracts").json()}
    for pid in after_ids - before_ids:
        client.delete(f"/api/contracts/{pid}")
    with get_session() as db:
        for d in db.query(SubmissionDraftRecord).all():
            if d.draft_id not in before_drafts:
                db.delete(d)
        db.commit()
    root = programme_files_root()
    yr_dir = root / "2027"
    if yr_dir.is_dir():
        for sub in yr_dir.iterdir():
            if sub.is_dir() and sub.name.startswith("Harbour Mutual"):
                shutil.rmtree(sub, ignore_errors=True)


def _create_deal(name: str = "Bucket Test Tower") -> dict:
    res = client.post(
        "/api/contracts",
        json={
            "cedentName": "Harbour Mutual",
            "programmeName": name,
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Aon",
            "status": "QUOTED",
            "limit": 50.0,
            "attachment": 100.0,
            "depositPremium": 10.0,
            "rol": 0.2,
            "regionPerils": ["US-FL-WS"],
        },
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_lazy_folder_buckets_create_only_on_drop_and_reuse_existing_folder():
    deal = _create_deal("Lazy Folder Tower")
    prog_id = deal["programmeId"]
    root = programme_files_root()

    # Drop first file into SUBMISSION
    r1 = client.post(
        "/api/intake/drop-in",
        data={"programme_id": prog_id, "attach": "true", "folder_bucket": "SUBMISSION"},
        files={"file": ("broker_slip.txt", b"Harbour Mutual 50m xs 100m slip.", "text/plain")},
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["folderBucket"] == "SUBMISSION"
    assert d1["contractStage"] is None
    assert d1["storedRelPath"]
    p1 = root / d1["storedRelPath"]
    assert p1.is_file()
    assert p1.parent.name == "Submission"

    prog_dir = p1.parent.parent
    # Only Submission subfolder exists — Legal Contract, Correspondence, and Pricing were NOT created lazily.
    assert sorted(p.name for p in prog_dir.iterdir() if p.is_dir()) == ["Submission"]

    # Drop a second file into SUBMISSION — reuses the already-created Submission folder.
    r2 = client.post(
        "/api/intake/drop-in",
        data={"programme_id": prog_id, "attach": "true", "folder_bucket": "SUBMISSION"},
        files={"file": ("loss_exhibit.txt", b"Historical hurricane losses 2020-2026.", "text/plain")},
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    p2 = root / d2["storedRelPath"]
    assert p2.is_file()
    assert p2.parent == p1.parent
    assert sorted(p.name for p in prog_dir.iterdir() if p.is_dir()) == ["Submission"]


def test_legal_contract_auto_classifies_draft_fot_final_and_allows_manual_move():
    deal = _create_deal("Contract Stage Tower")
    prog_id = deal["programmeId"]
    root = programme_files_root()

    # 1. FOT document auto-detected into Legal Contract/FOT
    r_fot = client.post(
        "/api/intake/drop-in",
        data={"programme_id": prog_id, "attach": "true", "folder_bucket": "LEGAL_CONTRACT"},
        files={"file": ("Harbour_2027_FOT_Slip.txt", b"Firm Order Terms: 50m xs 100m at 20% ROL.", "text/plain")},
    )
    assert r_fot.status_code == 200, r_fot.text
    fot = r_fot.json()
    assert fot["folderBucket"] == "LEGAL_CONTRACT"
    assert fot["contractStage"] == "FOT"
    assert fot["contractStageSource"] in ("AI", "HEURISTIC")
    fot_path = root / fot["storedRelPath"]
    assert fot_path.is_file()
    assert fot_path.parent.name == "FOT"
    assert fot_path.parent.parent.name == "Legal Contract"

    # 2. Override stage FOT -> FINAL via PATCH /bucket; file moves to Final/ and empty FOT/ is pruned
    r_patch = client.patch(
        f"/api/intake/drafts/{fot['draftId']}/bucket",
        json={"folderBucket": "LEGAL_CONTRACT", "contractStage": "FINAL"},
    )
    assert r_patch.status_code == 200, r_patch.text
    updated = r_patch.json()
    assert updated["contractStage"] == "FINAL"
    assert updated["contractStageSource"] == "MANUAL"
    final_path = root / updated["storedRelPath"]
    assert final_path.is_file()
    assert final_path.parent.name == "Final"
    assert not fot_path.exists()
    assert not fot_path.parent.exists()

    # 3. Move to PRICING; contractStage clears and empty Legal Contract/Final is pruned
    r_move = client.patch(
        f"/api/intake/drafts/{fot['draftId']}/bucket",
        json={"folderBucket": "PRICING"},
    )
    assert r_move.status_code == 200, r_move.text
    moved = r_move.json()
    assert moved["folderBucket"] == "PRICING"
    assert moved["contractStage"] is None
    pricing_path = root / moved["storedRelPath"]
    assert pricing_path.is_file()
    assert pricing_path.parent.name == "Pricing"
    assert not final_path.exists()
