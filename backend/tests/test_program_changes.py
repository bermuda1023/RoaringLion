"""Synthetic programme change assessment. No location table and no model job."""

from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.db.database as dbmod
from app.db.database import get_session, init_engine
from app.db.models import ContractNoteRecord, ContractRecord, ProgrammeModelRecipeRecord, SubmissionDraftRecord
from app.models.intake import IntakeExtractedData, IntakeLayerDraft, YearlyExposureFactor
from app.routes_program_changes import create_program_changes_router
from app.services.program_changes import (
    accept_change_note,
    assess_intake_draft,
    assess_ready_drafts,
    dismiss_change_note,
    list_program_changes,
)

_FROZEN = (
    "status",
    "limit",
    "attachment",
    "deposit_premium",
    "rol",
    "written_line",
    "signed_line",
    "brokerage_pct",
    "currency",
    "sim_set_id",
    "region_perils_json",
    "perils_json",
    "graph_json",
    "custom_tags_json",
)


@pytest.fixture()
def isolated_db(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    dbmod._engine = None
    dbmod._SessionLocal = None
    init_engine(f"sqlite:///{tmp_path / 'changes.db'}")
    try:
        yield
    finally:
        if dbmod._engine is not None and dbmod._engine is not original_engine:
            dbmod._engine.dispose()
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def test_change_assessment_does_not_import_location_or_recipe_modules():
    root = Path(__file__).resolve().parents[1] / "app"
    for rel in ("services/program_changes.py", "routes_program_changes.py", "db/program_changes.py", "models/program_changes.py"):
        tree = ast.parse((root / rel).read_text())
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        assert not any("exposure" in name or "cat_model" in name or name.endswith(".main") for name in imported)


def _add_contract(
    programme_id: str,
    *,
    path: str = "",
    sim_set_id: str = "sim-base",
    perils: list[str] | None = None,
    regions: list[str] | None = None,
    currency: str = "USD",
) -> None:
    with get_session() as db:
        db.add(
            ContractRecord(
                programme_id=programme_id,
                chain_id=f"chain-{programme_id}",
                cedent_name="Apex Coastal",
                programme_name="Peak Cat",
                treaty_year=2027,
                renewal_period="J27",
                office="BDA",
                underwriter="Lead Underwriter",
                broker="Guy Carpenter",
                status="QUOTED",
                sim_set_id=sim_set_id,
                limit=25.0,
                attachment=50.0,
                deposit_premium=4.0,
                rol=0.16,
                written_line=0.15,
                signed_line=0.1,
                currency=currency,
                region_perils_json=json.dumps(regions or ["US-FL-WS"]),
                perils_json=json.dumps(perils or ["WS"]),
                profile_json=json.dumps({"unique_code": "APEX-27", "external_file_path": path}),
                graph_json=json.dumps({"graph_id": f"graph-{programme_id}", "name": "Peak", "nodes": [], "edges": []}),
            )
        )
        db.add(
            ContractNoteRecord(
                note_id=f"note-human-{programme_id}",
                programme_id=programme_id,
                cedent_name="Apex Coastal",
                author="Lead Underwriter",
                category="UNDERWRITING",
                body="Human: do not overwrite this slip note.",
            )
        )
        db.commit()


def _add_recipe(programme_id: str, *, status: str = "DRAFT", tiv: float = 1000.0, perils: list[str] | None = None) -> str:
    runs = [{"perils": perils or ["WS"], "model_version": "v23.0", "event_rate_set": "LONG_TERM", "vendor": "RMS"}]
    raw_runs = json.dumps(runs)
    with get_session() as db:
        db.add(
            ProgrammeModelRecipeRecord(
                programme_id=programme_id,
                status=status,
                peril_runs_json=raw_runs,
                peril_exposure_tiv_json=json.dumps({"WS": tiv}),
                content_hash="recipe-hash",
            )
        )
        db.commit()
    return raw_runs


def _add_draft(
    draft_id: str,
    *,
    programme_id: str | None,
    match_status: str,
    status: str = "PENDING_REVIEW",
    door: str = "EMAIL",
    file_type: str = "EXCEL",
    sim_set_id: str | None = None,
    source_ref: str = "Email from broker: Apex renewal",
    extracted: IntakeExtractedData | None = None,
    confirmed_programme_id: str | None = None,
    candidates: list[dict] | None = None,
    group_id: str | None = "grp-1",
) -> None:
    now = datetime.now(timezone.utc)
    body = extracted or IntakeExtractedData(cedent_name="Apex Coastal", programme_name="Peak Cat", broker="Direct")
    with get_session() as db:
        db.add(
            SubmissionDraftRecord(
                draft_id=draft_id,
                door=door,
                status=status,
                target_programme_id=programme_id,
                confirmed_programme_id=confirmed_programme_id,
                source_filename="apex.xlsx",
                source_file_type=file_type,
                source_ref=source_ref,
                source_hash=f"hash-{draft_id}",
                group_id=group_id,
                group_label="Apex renewal",
                match_status=match_status,
                match_candidates_json=json.dumps(candidates or []),
                sim_set_id=sim_set_id,
                overall_confidence=0.9,
                extracted_json=body.model_dump_json(),
                graph_json="{}",
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()


def _fingerprint(programme_id: str) -> dict:
    with get_session() as db:
        rec = db.get(ContractRecord, programme_id)
        assert rec is not None
        notes = (
            db.query(ContractNoteRecord)
            .filter(ContractNoteRecord.programme_id == programme_id)
            .order_by(ContractNoteRecord.note_id.asc())
            .all()
        )
        recipe = db.get(ProgrammeModelRecipeRecord, programme_id)
        return {
            "cols": {name: getattr(rec, name) for name in _FROZEN},
            "profile": json.loads(rec.profile_json or "{}"),
            "notes": [(n.note_id, n.body, n.author) for n in notes],
            "recipe_runs": recipe.peril_runs_json if recipe else None,
            "recipe_status": recipe.status if recipe else None,
            "recipe_tiv": recipe.peril_exposure_tiv_json if recipe else None,
        }


def test_matched_suggestion_cannot_mutate_or_flag_a_job(isolated_db):
    _add_contract("prog-apex")
    _add_recipe("prog-apex")
    before = _fingerprint("prog-apex")
    _add_draft(
        "draft-suggested",
        programme_id="prog-apex",
        match_status="MATCHED",
        door="EMAIL",
        file_type="YELT",
        sim_set_id="sim-new",
        extracted=IntakeExtractedData(
            cedent_name="Apex Coastal",
            programme_name="Peak Cat",
            perils=["WS", "EQ"],
            region_perils=["US-FL-WS", "US-TX-EQ"],
            field_confidence={"regionPerils": 0.98, "lossSource": 0.99},
            layers=[IntakeLayerDraft(layer_code="L1", limit=40, attachment=60, deposit_premium=8, rol=0.2)],
        ),
        candidates=[],
    )
    change = assess_intake_draft("draft-suggested", enable_rerun=True)
    assert change.link_authority == "SUGGESTED"
    assert change.match_status == "MATCHED"
    assert change.suggestion_verified is False
    assert change.outcome == "CHANGED"
    assert change.terms_changed is False
    assert change.job_launched is False
    assert change.applied_fields == []
    assert change.rerun.state == "BLOCKED"
    assert change.rerun.launched is False
    assert change.rerun.valid is False
    assert "simSetId" in change.rerun.model_input_keys
    assert any(item.kind == "FINANCIAL_REVIEW" and item.applied is False for item in change.items)
    assert any(item.kind == "MODELLING_TREATMENT" for item in change.items)
    assert _fingerprint("prog-apex") == before
    again = assess_intake_draft("draft-suggested", enable_rerun=True)
    assert again.change_id == change.change_id
    with pytest.raises(ValueError, match="Unverified programme suggestion"):
        accept_change_note(change.notes[0].note_id, author="Underwriter")
    assert _fingerprint("prog-apex") == before


def test_explicit_upload_and_resolved_confirm_are_choices_and_leave_terms(isolated_db):
    _add_contract("prog-apex", path="")
    before = _fingerprint("prog-apex")
    _add_draft(
        "draft-drop",
        programme_id="prog-apex",
        match_status="EXPLICIT",
        door="DROP_IN",
        source_ref="Drop-in: apex-slip.xlsx",
        extracted=IntakeExtractedData(
            broker="Aon",
            perils=["WS"],
            region_perils=["US-FL-WS"],
            field_confidence={"regionPerils": 0.9, "lossHistory": 0.85},
            loss_history=[],
        ),
    )
    # Broker differs and is not the default Direct, so this is a real informational diff.
    dropped = assess_intake_draft("draft-drop")
    assert dropped.link_authority == "CONFIRMED_CHOICE"
    assert dropped.suggestion_verified is True
    assert dropped.match_status == "EXPLICIT"
    assert dropped.door == "DROP_IN"
    assert "profile.external_file_path" in dropped.applied_fields
    assert dropped.rerun.state == "NOT_APPLICABLE"
    assert dropped.rerun.launched is False
    after = _fingerprint("prog-apex")
    assert after["cols"] == before["cols"]
    assert after["profile"]["unique_code"] == "APEX-27"
    assert after["profile"]["external_file_path"] == "Drop-in: apex-slip.xlsx"
    assert after["notes"] == before["notes"]

    _add_contract("prog-resolved", path="https://human.example/slip")
    human = _fingerprint("prog-resolved")
    _add_draft(
        "draft-ambiguous",
        programme_id="prog-resolved",
        match_status="AMBIGUOUS",
        candidates=[{"programmeId": "prog-resolved", "label": "Apex — Peak", "score": 4, "reason": "name"}],
    )
    ignored = assess_intake_draft("draft-ambiguous")
    assert ignored.outcome == "IGNORED_AMBIGUOUS"
    assert ignored.programme_id is None
    assert ignored.link_authority == "AMBIGUOUS"
    assert ignored.suggestion_verified is False
    assert list_program_changes("prog-resolved") == []
    assert _fingerprint("prog-resolved") == human

    _add_draft(
        "draft-confirmed",
        programme_id=None,
        match_status="AMBIGUOUS",
        status="CONFIRMED",
        confirmed_programme_id="prog-resolved",
        source_ref="Email from broker: resolved",
        door="EMAIL",
    )
    resolved = assess_intake_draft("draft-confirmed")
    assert resolved.link_authority == "CONFIRMED_CHOICE"
    assert resolved.match_status == "AMBIGUOUS"
    assert resolved.programme_id == "prog-resolved"
    assert resolved.applied_fields == []
    stayed = _fingerprint("prog-resolved")
    assert stayed["cols"] == human["cols"]
    assert stayed["profile"]["external_file_path"] == "https://human.example/slip"
    assert stayed["notes"] == human["notes"]
    accepted = accept_change_note(resolved.notes[0].note_id, author="Reviewer")
    assert accepted.status == "ACCEPTED"
    assert accepted.body == resolved.notes[0].body
    again = accept_change_note(resolved.notes[0].note_id, author="Reviewer")
    assert again.accepted_note_id == accepted.accepted_note_id
    final = _fingerprint("prog-resolved")
    assert final["cols"] == human["cols"]
    assert final["profile"] == stayed["profile"]
    assert human["notes"][0] in final["notes"]
    assert len(final["notes"]) == 2
    assert resolved.notes[0].body in {note[1] for note in final["notes"]}
    with pytest.raises(ValueError, match="accepted"):
        dismiss_change_note(resolved.notes[0].note_id)


def test_unchanged_duplicate_and_unresolved_are_ignored(isolated_db):
    _add_contract("prog-apex", path="Email from broker: same")
    _add_draft(
        "draft-same",
        programme_id="prog-apex",
        match_status="EXPLICIT",
        source_ref="Email from broker: same",
        file_type="TEXT",
        extracted=IntakeExtractedData(
            broker="Direct",
            perils=["WS"],
            region_perils=["US-FL-WS"],
            field_confidence={"regionPerils": 0.35},
        ),
    )
    before = _fingerprint("prog-apex")
    same = assess_intake_draft("draft-same")
    assert same.outcome == "UNCHANGED"
    assert same.notes == []
    assert same.applied_fields == []
    assert _fingerprint("prog-apex") == before
    repeat = assess_intake_draft("draft-same")
    assert repeat.change_id == same.change_id

    _add_draft(
        "draft-copy",
        programme_id="prog-apex",
        match_status="EXPLICIT",
        source_ref="Email from broker: same",
        file_type="TEXT",
        extracted=IntakeExtractedData(
            broker="Direct",
            perils=["WS"],
            region_perils=["US-FL-WS"],
            field_confidence={"regionPerils": 0.35},
        ),
    )
    copy = assess_intake_draft("draft-copy")
    assert copy.outcome == "DUPLICATE"
    assert copy.notes == []
    assert _fingerprint("prog-apex") == before

    _add_draft("draft-none", programme_id=None, match_status="UNMATCHED")
    missing = assess_intake_draft("draft-none")
    assert missing.outcome == "IGNORED_UNRESOLVED"
    assert missing.programme_id is None

    _add_draft(
        "draft-discarded",
        programme_id="prog-apex",
        match_status="EXPLICIT",
        status="DISCARDED",
    )
    discarded = assess_intake_draft("draft-discarded")
    assert discarded.outcome == "IGNORED_DISCARDED"

    _add_draft(
        "draft-legacy",
        programme_id="prog-apex",
        match_status="",
        source_ref="Email from broker: same",
        file_type="TEXT",
        extracted=IntakeExtractedData(
            broker="Direct",
            perils=["WS"],
            region_perils=["US-FL-WS"],
            field_confidence={"regionPerils": 0.35},
        ),
    )
    legacy = assess_intake_draft("draft-legacy")
    assert legacy.link_authority == "CONFIRMED_CHOICE"
    assert legacy.match_status == ""
    assert legacy.outcome == "DUPLICATE"
    assert legacy.applied_fields == []

    _add_draft("draft-ghost", programme_id="prog-missing", match_status="EXPLICIT")
    ghost = assess_intake_draft("draft-ghost")
    assert ghost.outcome == "PROGRAMME_NOT_FOUND"
    assert ghost.programme_id == "prog-missing"
    assert ghost.notes == []
    assert ghost.rerun.launched is False
    assert ghost.job_launched is False

    rows = list_program_changes("prog-apex")
    assert [row.outcome for row in rows] == ["DUPLICATE", "DUPLICATE", "UNCHANGED"]
    assert all(row.notes == [] and row.applied_fields == [] for row in rows)


def test_model_input_is_flagged_only_when_enabled_and_never_launched(isolated_db):
    _add_contract("prog-apex", path="folder/apex.csv")
    runs = _add_recipe("prog-apex", status="LOCKED_AT_BIND", tiv=1000.0)
    _add_draft(
        "draft-yelt",
        programme_id="prog-apex",
        match_status="EXPLICIT",
        door="FOLDER",
        file_type="YELT",
        sim_set_id="sim-vendor-update",
        source_ref="folder/apex.csv",
        extracted=IntakeExtractedData(
            perils=["WS"],
            region_perils=["US-FL-WS"],
            currency="USD",
            field_confidence={"regionPerils": 0.98},
            exposure_history=[YearlyExposureFactor(year=2026, tiv_m=1250.0, currency="USD")],
        ),
    )
    before = _fingerprint("prog-apex")
    review = assess_intake_draft("draft-yelt", enable_rerun=False)
    assert review.link_authority == "CONFIRMED_CHOICE"
    assert review.rerun.state == "REVIEW"
    assert review.rerun.valid is True
    assert review.rerun.enabled is False
    assert review.rerun.launched is False
    assert review.rerun.machinery == "app.services.cat_model_recipes.execute_programme_recipe"
    assert review.rerun.entry_point == "execute_programme_recipe"
    assert set(review.rerun.model_input_keys) == {"simSetId", "exposureTivM"}
    assert review.job_launched is False
    flagged = assess_intake_draft("draft-yelt", enable_rerun=True)
    assert flagged.change_id == review.change_id
    assert flagged.rerun.state == "FLAGGED"
    assert flagged.rerun.launched is False
    assert flagged.rerun.enabled is True
    after = _fingerprint("prog-apex")
    assert after["cols"] == before["cols"]
    assert after["recipe_runs"] == runs
    assert after["recipe_status"] == "LOCKED_AT_BIND"
    assert after["recipe_tiv"] == before["recipe_tiv"]
    assert after["notes"] == before["notes"]

    _add_contract("prog-fx", currency="USD", path="slip")
    _add_recipe("prog-fx", tiv=1000.0)
    _add_draft(
        "draft-fx",
        programme_id="prog-fx",
        match_status="EXPLICIT",
        file_type="EXCEL",
        source_ref="slip",
        extracted=IntakeExtractedData(
            perils=["WS"],
            region_perils=["US-FL-WS"],
            field_confidence={"regionPerils": 0.35},
            exposure_history=[YearlyExposureFactor(year=2026, tiv_m=1800.0, currency="EUR")],
        ),
    )
    fx_before = _fingerprint("prog-fx")
    fx = assess_intake_draft("draft-fx", enable_rerun=True)
    assert fx.rerun.state == "NOT_APPLICABLE"
    assert fx.rerun.launched is False
    assert all(item.kind != "MODEL_INPUT" for item in fx.items)
    assert any(item.key == "exposureTivM" and item.kind == "INFORMATIONAL" for item in fx.items)
    assert _fingerprint("prog-fx")["cols"] == fx_before["cols"]
    assert _fingerprint("prog-fx")["recipe_tiv"] == fx_before["recipe_tiv"]


def test_router_lists_history_and_does_not_rewrite_human_notes(isolated_db):
    _add_contract("prog-apex", path="")
    _add_draft(
        "draft-http",
        programme_id="prog-apex",
        match_status="MATCHED",
        extracted=IntakeExtractedData(
            broker="Aon",
            loss_history=[],
            field_confidence={"lossHistory": 0.85},
        ),
    )
    # Give the suggestion a stated broker change so a reviewable note exists.
    app = FastAPI()
    app.include_router(create_program_changes_router())
    client = TestClient(app)
    missing = client.post("/api/program-changes/assess", json={"draftId": "missing"})
    assert missing.status_code == 404

    suggested = client.post("/api/program-changes/assess", json={"draftId": "draft-http", "enableRerun": True})
    assert suggested.status_code == 200, suggested.text
    body = suggested.json()
    assert body["linkAuthority"] == "SUGGESTED"
    assert body["suggestionVerified"] is False
    assert body["termsChanged"] is False
    assert body["jobLaunched"] is False
    assert body["rerun"]["launched"] is False
    assert body["rerun"]["state"] == "BLOCKED"
    note_id = body["notes"][0]["noteId"]
    refused = client.post(f"/api/program-changes/notes/{note_id}/accept", json={"author": "Underwriter"})
    assert refused.status_code == 409
    assert "Unverified" in refused.json()["detail"]

    with get_session() as db:
        draft = db.get(SubmissionDraftRecord, "draft-http")
        assert draft is not None
        draft.match_status = "EXPLICIT"
        draft.updated_at = datetime.now(timezone.utc) + timedelta(seconds=1)
        db.commit()
    ready = client.post("/api/program-changes/assess-ready", json={"enableRerun": False, "limit": 20})
    assert ready.status_code == 200, ready.text
    changes = ready.json()["changes"]
    assert any(row["draftId"] == "draft-http" and row["linkAuthority"] == "CONFIRMED_CHOICE" for row in changes)
    listed = client.get("/api/program-changes", params={"programmeId": "prog-apex"})
    assert listed.status_code == 200
    assert len(listed.json()) >= 1
    chosen = next(row for row in listed.json() if row["linkAuthority"] == "CONFIRMED_CHOICE")
    assert "profile.external_file_path" in chosen["appliedFields"]
    accepted = client.post(
        f"/api/program-changes/notes/{chosen['notes'][0]['noteId']}/accept",
        json={"author": "Reviewer"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "ACCEPTED"
    assert accepted.json()["body"] == chosen["notes"][0]["body"]
    final = _fingerprint("prog-apex")
    assert final["cols"]["status"] == "QUOTED"
    assert final["cols"]["limit"] == 25.0
    assert final["cols"]["deposit_premium"] == 4.0
    assert final["cols"]["sim_set_id"] == "sim-base"
    assert ("note-human-prog-apex", "Human: do not overwrite this slip note.", "Lead Underwriter") in final["notes"]
    assert accepted.json()["body"] in {note[1] for note in final["notes"]}

    batch = assess_ready_drafts(enable_rerun=False, limit=20)
    assert all(change.job_launched is False and change.rerun.launched is False for change in batch.changes)
