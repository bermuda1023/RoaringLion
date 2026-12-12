"""Synthetic programme change assessment. No location table and no model job."""

from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import text

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.db.database as dbmod
from app.db.database import get_session, init_engine
from app.db.models import (
    ContractNoteRecord,
    ContractRecord,
    ProgrammeModelRecipeRecord,
    SimSetRecord,
    SubmissionDraftRecord,
)
from app.models.intake import IntakeExtractedData, IntakeLayerDraft, YearlyExposureFactor
from app.routes_program_changes import create_program_changes_router
from app.services import program_changes
from app.services.program_changes import (
    accept_change_note,
    assess_intake_draft,
    assess_ready_drafts,
    dismiss_change_note,
    list_program_changes,
    opt_in_recipe_rerun,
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


def _imported_modules(node: ast.AST) -> list[str]:
    imported: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Import):
            imported.extend(alias.name for alias in child.names)
        elif isinstance(child, ast.ImportFrom) and child.module:
            imported.append(child.module)
    return imported


def _banned_import(name: str) -> bool:
    return "exposure" in name or "cat_model" in name or name.endswith(".main")


def test_change_assessment_does_not_import_location_or_recipe_modules():
    root = Path(__file__).resolve().parents[1] / "app"
    service = ast.parse((root / "services/program_changes.py").read_text())
    executor = next(
        node for node in service.body if isinstance(node, ast.FunctionDef) and node.name == "_default_recipe_executor"
    )
    assert _imported_modules(executor) == [
        "app.services.cat_model_recipes",
        "app.services.contracts",
        "app.services.lineage",
        "app.services.sim_sets",
    ]
    attached_false = False
    for child in ast.walk(executor):
        if not isinstance(child, ast.Call) or not isinstance(child.func, ast.Name):
            continue
        assert child.func.id not in {
            "run_book_model_revaluation",
            "get_or_init_programme_recipe",
            "ensure_exposure_databases_seeded",
        }
        if child.func.id == "ExecuteRecipeRequest":
            attached_false = any(
                kw.arg == "attach_to_programme" and isinstance(kw.value, ast.Constant) and kw.value.value is False
                for kw in child.keywords
            )
    assert attached_false
    for node in service.body:
        if node is executor:
            continue
        assert not any(_banned_import(name) for name in _imported_modules(node))
    for rel in ("routes_program_changes.py", "db/program_changes.py", "models/program_changes.py"):
        tree = ast.parse((root / rel).read_text())
        assert not any(_banned_import(name) for name in _imported_modules(tree))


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
    source_filename: str = "apex.xlsx",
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
                source_filename=source_filename,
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
    assert dropped.notes
    assert "Modelling:" not in dropped.notes[0].body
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
    note = review.notes[0].body
    assert "Modelling:" in note
    assert "sim-base" in note and "sim-vendor-update" in note
    assert "submission.yelt" in note
    assert "programme_model_recipes.peril_exposure_tiv" in note
    assert "1250" in note
    assert "Location rows were not read" in note
    assert "flagged label does not start" in note
    assert "bind snapshot is locked" in note
    assert "folder/apex.csv" in note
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


def _add_sim(sim_id: str, *, trials: int = 100, events: int = 10, currency: str = "USD") -> None:
    with get_session() as db:
        db.add(
            SimSetRecord(
                sim_set_id=sim_id,
                name=sim_id,
                event_catalog_id="catalog-synth",
                num_trials=trials,
                total_events=events,
                currency=currency,
                parquet_path=f"synthetic/{sim_id}.parquet",
                content_hash=f"hash-{sim_id}",
            )
        )
        db.commit()


def test_opt_in_rerun_uses_mocked_executor_only_after_gates(isolated_db):
    calls: list[tuple[str, str]] = []
    mode = {"raise": False}

    def spy(programme_id: str, base_sim_set_id: str) -> dict[str, str]:
        calls.append((programme_id, base_sim_set_id))
        if mode["raise"]:
            raise RuntimeError("synthetic")
        return {"simSetId": "sim-derived", "recipeHash": "recipe-hash"}

    original = program_changes._recipe_executor
    program_changes._recipe_executor = spy
    try:
        _add_contract("prog-run", sim_set_id="sim-base")
        runs = _add_recipe("prog-run", status="DRAFT", tiv=1000.0)
        _add_draft(
            "draft-run",
            programme_id="prog-run",
            match_status="EXPLICIT",
            door="DROP_IN",
            file_type="YELT",
            sim_set_id="sim-applied",
            source_ref="drop/apex.yelt",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                currency="USD",
                field_confidence={"regionPerils": 0.95},
                exposure_history=[YearlyExposureFactor(year=2026, tiv_m=1000.0, currency="USD")],
            ),
        )
        before = _fingerprint("prog-run")
        flagged = assess_intake_draft("draft-run", enable_rerun=True)
        assert flagged.rerun.state == "FLAGGED"
        assert flagged.rerun.launched is False
        assert flagged.job_launched is False
        assert calls == []
        note = flagged.notes[0].body
        assert "Modelling:" in note
        assert "sim-base" in note and "sim-applied" in note
        assert "submission.yelt" in note
        assert "Location rows were not read" in note
        assert "flagged label does not start" in note
        assert "drop/apex.yelt" in note

        with pytest.raises(ValueError, match="flagged label"):
            opt_in_recipe_rerun(flagged.change_id, opt_in=False, base_sim_set_id="sim-house")
        early = opt_in_recipe_rerun(flagged.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert early.rerun.state == "REFUSED"
        assert early.rerun.refusal_code == "NOT_APPLIED"
        assert early.rerun.launched is False
        assert early.job_launched is False
        assert calls == []

        with get_session() as db:
            contract = db.get(ContractRecord, "prog-run")
            assert contract is not None
            contract.sim_set_id = "sim-applied"
            db.commit()
        _add_sim("sim-applied", trials=200_000)
        _add_sim("sim-house", trials=100)
        over = opt_in_recipe_rerun(flagged.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert over.rerun.refusal_code == "OVER_BUDGET"
        assert calls == []
        with get_session() as db:
            applied = db.get(SimSetRecord, "sim-applied")
            assert applied is not None
            applied.num_trials = 100
            recipe = db.get(ProgrammeModelRecipeRecord, "prog-run")
            assert recipe is not None
            recipe.status = "LOCKED_AT_BIND"
            recipe.bound_snapshot_json = json.dumps({"recipe_hash": "stale-hash", "sim_set_id": "sim-applied"})
            db.commit()
        stale = opt_in_recipe_rerun(flagged.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert stale.rerun.refusal_code == "STALE_RECIPE"
        assert "stale" in stale.rerun.reason.lower()
        assert calls == []
        with get_session() as db:
            recipe = db.get(ProgrammeModelRecipeRecord, "prog-run")
            assert recipe is not None
            recipe.status = "DRAFT"
            recipe.bound_snapshot_json = None
            db.commit()

        unset = opt_in_recipe_rerun(flagged.change_id, opt_in=True, base_sim_set_id=None)
        assert unset.rerun.refusal_code == "BASE_SIM_UNSET"
        scaled = opt_in_recipe_rerun(flagged.change_id, opt_in=True, base_sim_set_id="sim-applied")
        assert scaled.rerun.refusal_code == "SUBMISSION_FILE_AS_BASE"
        assert calls == []

        mode["raise"] = True
        failed = opt_in_recipe_rerun(flagged.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert failed.rerun.state == "FAILED"
        assert failed.rerun.launched is False
        assert failed.job_launched is False
        assert failed.rerun.reason.startswith("Recipe execution failed (RuntimeError)")
        assert calls == [("prog-run", "sim-house")]
        mode["raise"] = False

        app = FastAPI()
        app.include_router(create_program_changes_router())
        client = TestClient(app)
        refused = client.post(
            f"/api/program-changes/{flagged.change_id}/rerun",
            json={"optIn": False, "baseSimSetId": "sim-house"},
        )
        assert refused.status_code == 422
        assert "flagged label" in refused.json()["detail"]
        missing = client.post(
            "/api/program-changes/missing-change/rerun",
            json={"optIn": True, "baseSimSetId": "sim-house"},
        )
        assert missing.status_code == 404
        ran = client.post(
            f"/api/program-changes/{flagged.change_id}/rerun",
            json={"optIn": True, "baseSimSetId": "sim-house"},
        )
        assert ran.status_code == 200, ran.text
        body = ran.json()
        assert body["rerun"]["state"] == "EXECUTED"
        assert body["rerun"]["launched"] is True
        assert body["rerun"]["optIn"] is True
        assert body["rerun"]["refusalCode"] is None
        assert body["jobLaunched"] is True
        assert body["termsChanged"] is False
        assert calls == [("prog-run", "sim-house"), ("prog-run", "sim-house")]
        again = client.post(
            f"/api/program-changes/{flagged.change_id}/rerun",
            json={"optIn": True, "baseSimSetId": "sim-house"},
        )
        assert again.status_code == 200, again.text
        assert again.json()["rerun"]["state"] == "DUPLICATE"
        assert again.json()["rerun"]["refusalCode"] == "DUPLICATE"
        assert again.json()["rerun"]["launched"] is False
        assert again.json()["jobLaunched"] is False
        assert calls == [("prog-run", "sim-house"), ("prog-run", "sim-house")]

        after = _fingerprint("prog-run")
        assert after["cols"]["sim_set_id"] == "sim-applied"
        assert after["cols"]["status"] == before["cols"]["status"]
        assert after["cols"]["limit"] == before["cols"]["limit"]
        assert after["cols"]["deposit_premium"] == before["cols"]["deposit_premium"]
        assert after["cols"]["perils_json"] == before["cols"]["perils_json"]
        assert after["recipe_runs"] == runs
        assert after["recipe_status"] == "DRAFT"
        assert after["recipe_tiv"] == before["recipe_tiv"]
        assert ("note-human-prog-run", "Human: do not overwrite this slip note.", "Lead Underwriter") in after["notes"]
        accepted = accept_change_note(flagged.notes[0].note_id, author="Reviewer")
        assert accepted.body == note
        assert "Modelling:" in accepted.body
        assert "submission.yelt" in accepted.body
        stored = _fingerprint("prog-run")
        assert accepted.body in {row[1] for row in stored["notes"]}
        assert ("note-human-prog-run", "Human: do not overwrite this slip note.", "Lead Underwriter") in stored["notes"]

        _add_contract("prog-tiv", sim_set_id="sim-base")
        _add_recipe("prog-tiv", tiv=1000.0)
        _add_draft(
            "draft-tiv",
            programme_id="prog-tiv",
            match_status="EXPLICIT",
            file_type="EXCEL",
            source_ref="slip/apex.xlsx",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                currency="USD",
                field_confidence={"regionPerils": 0.95},
                exposure_history=[YearlyExposureFactor(year=2026, tiv_m=1250.0, currency="USD")],
            ),
        )
        tiv_only = assess_intake_draft("draft-tiv", enable_rerun=True)
        assert any(item.key == "exposureTivM" and item.kind == "MODEL_INPUT" for item in tiv_only.items)
        tiv_refused = opt_in_recipe_rerun(tiv_only.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert tiv_refused.rerun.refusal_code == "NOT_APPLIED"
        assert "portfolio weights" in tiv_refused.rerun.reason
        assert "Modelling:" in tiv_only.notes[0].body
        assert "programme_model_recipes.peril_exposure_tiv" in tiv_only.notes[0].body

        _add_contract("prog-suggest")
        _add_recipe("prog-suggest")
        _add_draft(
            "draft-suggest",
            programme_id="prog-suggest",
            match_status="MATCHED",
            file_type="YELT",
            sim_set_id="sim-other",
        )
        suggestion = assess_intake_draft("draft-suggest", enable_rerun=True)
        blocked = opt_in_recipe_rerun(suggestion.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert blocked.rerun.refusal_code == "NOT_CONFIRMED"
        assert blocked.rerun.launched is False

        _add_contract("prog-legacy", sim_set_id="sim-base")
        _add_recipe("prog-legacy")
        _add_draft(
            "draft-legacy",
            programme_id="prog-legacy",
            match_status="",
            file_type="YELT",
            sim_set_id="sim-legacy",
        )
        legacy = assess_intake_draft("draft-legacy", enable_rerun=True)
        assert legacy.link_authority == "CONFIRMED_CHOICE"
        inferred = opt_in_recipe_rerun(legacy.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert inferred.rerun.refusal_code == "INFERRED_MATCH"
        assert inferred.rerun.launched is False

        _add_contract("prog-same", path="Email from broker: same")
        _add_draft(
            "draft-quiet",
            programme_id="prog-same",
            match_status="EXPLICIT",
            source_ref="Email from broker: same",
            file_type="TEXT",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                field_confidence={"regionPerils": 0.2},
            ),
        )
        quiet = assess_intake_draft("draft-quiet", enable_rerun=True)
        assert quiet.outcome == "UNCHANGED"
        immaterial = opt_in_recipe_rerun(quiet.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert immaterial.rerun.refusal_code == "NOT_MATERIAL"
        assert calls == [("prog-run", "sim-house"), ("prog-run", "sim-house")]
    finally:
        program_changes._recipe_executor = original


def _add_group_email_text(
    group_id: str,
    excerpt: str,
    *,
    body_only: bool = False,
    subject: str = "",
) -> None:
    """Row shape from program watch c6c8297: one excerpt per group_id."""
    with get_session() as db:
        db.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS program_watch_email_text (
                    group_id VARCHAR(80) PRIMARY KEY,
                    subject VARCHAR(512) DEFAULT '',
                    excerpt TEXT DEFAULT '',
                    body_only BOOLEAN DEFAULT 0
                )
                """
            )
        )
        db.execute(
            text(
                """
                INSERT INTO program_watch_email_text (group_id, subject, excerpt, body_only)
                VALUES (:group_id, :subject, :excerpt, :body_only)
                """
            ),
            {
                "group_id": group_id,
                "subject": subject,
                "excerpt": excerpt,
                "body_only": body_only,
            },
        )
        db.commit()


def test_wording_only_clarification_is_a_note_and_does_not_rerun(isolated_db):
    calls: list[tuple[str, str]] = []

    def spy(programme_id: str, base_sim_set_id: str) -> dict[str, str]:
        calls.append((programme_id, base_sim_set_id))
        return {"simSetId": "sim-derived", "recipeHash": "recipe-hash"}

    original = program_changes._recipe_executor
    program_changes._recipe_executor = spy
    try:
        email_body = (
            "Apex renewal\n"
            "Please model the Florida wind as a secondary modifier only. Limits and TIV are unchanged.\n"
            "> Please model the quoted hurricane aggregate from last year."
        )
        _add_group_email_text(
            "grp-1",
            "Please model the body-only watch row instead of the draft.",
            body_only=True,
            subject="Apex renewal",
        )
        _add_contract("prog-mail", path="Email from broker: Apex renewal")
        _add_recipe("prog-mail", tiv=1000.0)
        before_mail = _fingerprint("prog-mail")
        _add_draft(
            "draft-mail",
            programme_id="prog-mail",
            match_status="MATCHED",
            door="EMAIL",
            file_type="TEXT",
            source_filename="email_body.txt",
            source_ref="Email from broker: Apex renewal",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                currency="USD",
                field_confidence={"regionPerils": 0.95},
                exposure_history=[YearlyExposureFactor(year=2026, tiv_m=1000.0, currency="USD")],
                raw_excerpt=email_body,
            ),
        )
        mail = assess_intake_draft("draft-mail", enable_rerun=True)
        assert mail.link_authority == "SUGGESTED"
        assert mail.outcome == "CHANGED"
        assert mail.rerun.state == "BLOCKED"
        assert mail.rerun.launched is False
        assert mail.job_launched is False
        assert mail.applied_fields == []
        assert all(item.kind not in {"MODEL_INPUT", "MODELLING_TREATMENT"} for item in mail.items)
        assert any(item.key == "modellingClarification" and item.source == "submission.rawExcerpt" for item in mail.items)
        body = mail.notes[0].body
        assert mail.notes[0].category == "MODELING"
        assert "Modelling clarification:" in body
        assert "Please model the Florida wind as a secondary modifier only." in body
        assert "Limits and TIV are unchanged." in body
        assert "submission.rawExcerpt" in body
        assert "prose alone does not start a run" in body
        assert "quoted hurricane aggregate" not in body
        assert "body-only watch row" not in body
        assert "Apex renewal" not in body.split("Modelling clarification:", 1)[1].split("Source ", 1)[0]
        again = assess_intake_draft("draft-mail", enable_rerun=True)
        assert again.change_id == mail.change_id
        with pytest.raises(ValueError, match="Unverified"):
            accept_change_note(mail.notes[0].note_id)
        assert _fingerprint("prog-mail")["cols"] == before_mail["cols"]
        assert _fingerprint("prog-mail")["notes"] == before_mail["notes"]

        _add_contract("prog-text", path="")
        _add_recipe("prog-text", tiv=1000.0)
        _add_draft(
            "draft-text",
            programme_id="prog-text",
            match_status="EXPLICIT",
            door="FOLDER",
            file_type="TEXT",
            source_filename="modelling-note.txt",
            source_ref="folder/modelling-note.txt",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                currency="USD",
                field_confidence={"regionPerils": 0.95},
                raw_excerpt=(
                    "Please model this as earthquake rather than wind. "
                    "The schedule perils stay WS and the limit stays 25."
                ),
            ),
        )
        text_change = assess_intake_draft("draft-text", enable_rerun=True)
        assert text_change.link_authority == "CONFIRMED_CHOICE"
        assert text_change.rerun.state == "NOT_APPLICABLE"
        assert text_change.rerun.launched is False
        assert text_change.job_launched is False
        assert "profile.external_file_path" in text_change.applied_fields
        assert all(item.kind != "MODELLING_TREATMENT" and item.kind != "MODEL_INPUT" for item in text_change.items)
        text_body = text_change.notes[0].body
        assert "Please model this as earthquake rather than wind." in text_body
        assert "submission.rawExcerpt" in text_body
        assert text_body.index("Modelling clarification:") < text_body.index("folder/modelling-note.txt")
        refused = opt_in_recipe_rerun(text_change.change_id, opt_in=True, base_sim_set_id="sim-house")
        assert refused.rerun.refusal_code == "NOT_MATERIAL"
        assert refused.rerun.launched is False
        stored = _fingerprint("prog-text")
        assert stored["cols"]["perils_json"] == json.dumps(["WS"])
        assert stored["cols"]["limit"] == 25.0
        assert stored["cols"]["sim_set_id"] == "sim-base"
        assert stored["profile"]["unique_code"] == "APEX-27"
        assert stored["profile"]["external_file_path"] == "folder/modelling-note.txt"
        assert ("note-human-prog-text", "Human: do not overwrite this slip note.", "Lead Underwriter") in stored["notes"]

        _add_contract("prog-attach", path="Email from broker: schedule")
        _add_recipe("prog-attach")
        with get_session() as db:
            db.execute(
                text(
                    """
                    CREATE TABLE other_watch_notes (
                        id VARCHAR(40) PRIMARY KEY,
                        group_id VARCHAR(80),
                        email_text TEXT
                    )
                    """
                )
            )
            db.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS program_watch_events (
                        event_id VARCHAR(40) PRIMARY KEY,
                        draft_id VARCHAR(80),
                        group_id VARCHAR(80),
                        kind VARCHAR(30),
                        email_text TEXT
                    )
                    """
                )
            )
            db.execute(
                text(
                    "INSERT INTO other_watch_notes (id, group_id, email_text) VALUES ('decoy', 'grp-mail', :text)"
                ),
                {"text": "Please model the decoy hurricane aggregate only."},
            )
            columns = {
                str(row[1])
                for row in db.execute(text("PRAGMA table_info(program_watch_events)")).fetchall()
            }
            params: dict[str, object] = {
                "event_id": "evt-decoy",
                "draft_id": "draft-sibling",
                "group_id": "grp-mail",
                "kind": "DRAFT_PENDING",
                "email_text": "Please model only the pending event copy.",
            }
            names = ["event_id", "draft_id", "group_id", "kind", "email_text"]
            extras = {
                "idempotency_key": "evt-decoy",
                "door": "EMAIL",
                "body_only": 0,
                "payload_json": "{}",
                "created_at": "2026-12-12T12:00:00",
            }
            for name, value in extras.items():
                if name in columns:
                    names.append(name)
                    params[name] = value
            collist = ", ".join(names)
            vallist = ", ".join(f":{name}" for name in names)
            db.execute(text(f"INSERT INTO program_watch_events ({collist}) VALUES ({vallist})"), params)
            db.commit()
        first_excerpt = (
            "Schedule for Apex\n"
            "Please model the Florida wind as a secondary modifier only. Limits and TIV are unchanged."
        )
        _add_group_email_text("grp-mail", first_excerpt, subject="Schedule for Apex")
        _add_draft(
            "draft-attach",
            programme_id="prog-attach",
            match_status="MATCHED",
            door="EMAIL",
            file_type="EXCEL",
            source_filename="schedule.xlsx",
            source_ref="Email from broker: schedule",
            group_id="grp-mail",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                raw_excerpt="Totals attached for review.",
            ),
        )
        attached = assess_intake_draft("draft-attach", enable_rerun=True)
        assert attached.rerun.state == "BLOCKED"
        assert attached.rerun.launched is False
        assert attached.job_launched is False
        assert all(item.kind not in {"MODEL_INPUT", "MODELLING_TREATMENT"} for item in attached.items)
        assert any(item.source == "program_watch.emailText" for item in attached.items)
        attached_body = attached.notes[0].body
        assert "Please model the Florida wind as a secondary modifier only." in attached_body
        assert "program_watch.emailText" in attached_body
        assert "Totals attached for review." not in attached_body
        assert "decoy hurricane" not in attached_body
        assert "pending event copy" not in attached_body
        assert "Schedule for Apex" not in attached_body
        assert assess_intake_draft("draft-attach", enable_rerun=True).change_id == attached.change_id

        _add_group_email_text("grp-mail-retry", first_excerpt, subject="Schedule for Apex")
        _add_draft(
            "draft-retry",
            programme_id="prog-attach",
            match_status="MATCHED",
            door="EMAIL",
            file_type="EXCEL",
            source_filename="schedule.xlsx",
            source_ref="Email from broker: schedule",
            group_id="grp-mail-retry",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                raw_excerpt="Totals attached for review.",
            ),
        )
        retry = assess_intake_draft("draft-retry", enable_rerun=True)
        assert retry.outcome == "DUPLICATE"
        assert retry.notes == []
        assert retry.rerun.launched is False
        assert retry.job_launched is False
        assert assess_intake_draft("draft-retry", enable_rerun=True).change_id == retry.change_id

        _add_group_email_text(
            "grp-mail-revised",
            "Please model the Florida wind as an occurrence aggregate instead. Limits and TIV are unchanged.",
            subject="Schedule for Apex",
        )
        _add_draft(
            "draft-revised",
            programme_id="prog-attach",
            match_status="MATCHED",
            door="EMAIL",
            file_type="EXCEL",
            source_filename="schedule.xlsx",
            source_ref="Email from broker: schedule",
            group_id="grp-mail-revised",
            extracted=IntakeExtractedData(
                perils=["WS"],
                region_perils=["US-FL-WS"],
                raw_excerpt="Totals attached for review.",
            ),
        )
        revised = assess_intake_draft("draft-revised", enable_rerun=True)
        assert revised.outcome == "CHANGED"
        assert revised.change_id != attached.change_id
        assert revised.rerun.state == "BLOCKED"
        assert revised.rerun.launched is False
        assert "occurrence aggregate" in revised.notes[0].body
        assert "secondary modifier" not in revised.notes[0].body
        assert "program_watch.emailText" in revised.notes[0].body
        assert assess_intake_draft("draft-revised", enable_rerun=True).change_id == revised.change_id
        assert calls == []
    finally:
        program_changes._recipe_executor = original
