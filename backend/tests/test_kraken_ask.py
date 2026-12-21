"""Ask Kraken settings, sourced comparisons, manual drafts, and renewal generation."""

from __future__ import annotations

import inspect
import json
import logging
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from datetime import datetime, timezone

from app.db.models import AiNoteDraftRecord, SubmissionDraftRecord
from app.exposure.catalog import (
    REGION_PERIL_GEOS,
    _base_tiv_m_for_contract,
    _deterministic_unit,
    anchor_state_tiv,
)
from app.main import app
from app.models.phase1 import ContractFull
from app.services.contracts import ContractStore
from app.services.kraken_ask import (
    FALLBACK_OPENING,
    _compose,
    _fallback_body,
    _format_metric,
    WebExcerpt,
    build_comparison,
    refresh_notes_for_new_file,
    schedule_renewal_generations,
    section_may_use_web,
    tiv_delta,
)

client = TestClient(app)
_STORE = ContractStore()
_CREATED: list[str] = []


@pytest.fixture(autouse=True)
def _cleanup_created_programmes():
    """These tests add BOUND, EUR, and unknown-peril deals. Later rollup and optimizer routes read the whole book."""
    _CREATED.clear()
    yield
    for programme_id in list(_CREATED):
        deleted = client.delete(
            f"/api/contracts/{programme_id}",
            params={"forceBound": True, "purgeCompletely": True},
        )
        assert deleted.status_code in {200, 404}, deleted.text
    _CREATED.clear()


def _settings(**extra) -> dict:
    body = {
        "provider": "AUTO",
        "model": "",
        "baseUrl": "",
        "automationMode": "COPILOT",
        "sectionModes": {key: "OFF" for key in (
            "EXECUTIVE_SUMMARY",
            "EXPOSURE_TIV",
            "LOSS_EXPERIENCE",
            "STRUCTURE_PRICING",
            "KEY_TERMS",
            "LINE_SIZING",
        )},
        "sectionInstructions": {},
    }
    body.update(extra)
    res = client.put("/api/ai/settings", json=body)
    assert res.status_code == 200, res.text
    return res.json()


@pytest.fixture(autouse=True)
def _isolated_provider(monkeypatch):
    monkeypatch.setattr(
        "app.services.llm_router.resolve_active_provider",
        lambda raw=None: ("DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""),
    )
    yield
    _settings()


def _create(name: str, **overrides) -> dict:
    payload = {
        "cedentName": f"{name} Re",
        "programmeName": f"{name} XL",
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


def _manual(programme_id: str, section: str, question: str = "What changed?") -> dict:
    res = client.post(
        "/api/ai/drafts",
        json={"programmeId": programme_id, "section": section, "scope": "programme", "question": question},
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_prose_states_millions_and_rate_changes_in_points(monkeypatch):
    prior = _create(
        "UnitPrior",
        status="BOUND",
        limit=40,
        rol=0.20,
        currency="USD",
        regionPerils=["US-FL-WS"],
        treatyYear=2026,
        renewalPeriod="J26",
    )
    current = _create(
        "UnitCurrent",
        limit=50,
        rol=0.18,
        currency="USD",
        regionPerils=["US-FL-WS"],
        priorContractId=prior["programmeId"],
    )
    programme = _STORE.get_contract(current["programmeId"])
    assert programme is not None
    comparison = build_comparison(_STORE, programme)
    limit = next(metric for metric in comparison.metrics if metric.key == "limitM")
    rol = next(metric for metric in comparison.metrics if metric.key == "rolPct")
    assert _format_metric(limit) == "Limit: USD 50m versus USD 40m. Change USD 10m (25%). Source contract.limit."
    assert "50 USD" not in _format_metric(limit)
    rol_text = _format_metric(rol)
    assert rol_text == "Rate on line: 18% versus 20%. Change -2 percentage points. Source contract.rol."
    assert "-10" not in rol_text
    tiv = _fallback_body("EXPOSURE_TIV", comparison, "")
    florida = next(line for line in tiv.splitlines() if line.startswith("FL:"))
    assert florida.startswith("FL: USD ")
    assert "m versus USD " in florida
    assert florida.endswith("Source exposure.anchor_state_aggregate.")
    assert "deltaPct" not in florida
    assert " FL USD" not in florida

    captured: dict[str, object] = {}

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        captured["system"] = system_prompt
        captured["payload"] = user_payload
        return {"headline": "Noted", "answer": "Provider prose."}, "GEMINI", "gemini-2.5-flash"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    _compose(
        programme_id=current["programmeId"],
        section="STRUCTURE_PRICING",
        instruction="Keep the limit in millions.",
        question="What changed?",
        comparison=comparison,
        note_sources=[],
    )
    system = str(captured["system"])
    assert "USD 50m" in system
    assert "never 50 USD" in system
    assert "-2 percentage points, not -10%" in system
    payload = captured["payload"]
    assert isinstance(payload, dict)
    assert "USD 50m" in payload["units"]["money"]
    assert "percentage points" in payload["units"]["rates"]
    sent_limit = next(metric for metric in payload["comparison"]["metrics"] if metric["key"] == "limitM")
    sent_rol = next(metric for metric in payload["comparison"]["metrics"] if metric["key"] == "rolPct")
    assert sent_limit["current"] == 50.0
    assert sent_limit["delta"] == 10.0
    assert sent_rol["current"] == 18.0
    assert sent_rol["delta"] == -2.0
    assert sent_rol["delta_pct"] == -10.0


def test_tiv_delta_guards_zero_and_missing():
    assert tiv_delta(5.0, 0.0, enabled=True) == (5.0, None, "Prior TIV is zero.")
    assert tiv_delta(0.0, 0.0, enabled=True) == (0.0, None, "Prior TIV is zero.")
    assert tiv_delta(None, 0.0, enabled=True) == (None, None, None)
    assert tiv_delta(12.0, 8.0, enabled=False) == (None, None, None)
    assert tiv_delta(12.0, 8.0, enabled=True) == (4.0, 50.0, None)


def test_settings_are_per_section_and_omitted_fields_stay():
    saved = _settings(
        sectionModes={"EXPOSURE_TIV": "DRAFT_ON_RENEWAL", "STRUCTURE_PRICING": "MANUAL"},
        sectionInstructions={"EXPOSURE_TIV": "Lead with Florida."},
    )
    assert saved["sectionModes"]["EXPOSURE_TIV"] == "ON_NEW_FILES"
    assert saved["sectionModes"]["STRUCTURE_PRICING"] == "ON_NEW_FILES"
    assert saved["sectionModes"]["EXECUTIVE_SUMMARY"] == "OFF"
    assert saved["sectionInstructions"]["EXPOSURE_TIV"] == "Lead with Florida."

    kept = client.put(
        "/api/ai/settings",
        json={"provider": "AUTO", "model": "", "baseUrl": "", "automationMode": "COPILOT"},
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["sectionModes"]["EXPOSURE_TIV"] == "ON_NEW_FILES"
    assert kept.json()["sectionModes"]["STRUCTURE_PRICING"] == "ON_NEW_FILES"
    assert kept.json()["sectionInstructions"]["EXPOSURE_TIV"] == "Lead with Florida."

    replaced = _settings(sectionModes={"STRUCTURE_PRICING": "ON_NEW_FILES"})
    assert replaced["sectionModes"]["EXPOSURE_TIV"] == "OFF"
    assert replaced["sectionModes"]["STRUCTURE_PRICING"] == "ON_NEW_FILES"

    unknown = client.put(
        "/api/ai/settings",
        json={"provider": "AUTO", "model": "", "baseUrl": "", "automationMode": "COPILOT", "sectionModes": {"NOT_A_SECTION": "MANUAL"}},
    )
    assert unknown.status_code == 422
    too_long = client.put(
        "/api/ai/settings",
        json={
            "provider": "AUTO",
            "model": "",
            "baseUrl": "",
            "automationMode": "COPILOT",
            "sectionInstructions": {"KEY_TERMS": "x" * 2001},
        },
    )
    assert too_long.status_code == 422


def test_no_provider_ask_and_manual_draft_are_sourced_fallbacks():
    _settings(sectionModes={"STRUCTURE_PRICING": "MANUAL"})
    prior = _create("FallbackPrior", status="BOUND", limit=40, treatyYear=2026, renewalPeriod="J26")
    current = _create("FallbackCurrent", limit=50, priorContractId=prior["programmeId"])
    asked = client.post(
        "/api/ai/ask",
        json={"programmeId": current["programmeId"], "section": "STRUCTURE_PRICING", "question": "What changed?"},
    )
    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["sourcedFallback"] is True
    assert body["providerUsed"] == "DATA_SYNTHESIS"
    assert body["answer"].startswith(FALLBACK_OPENING)
    assert body["wroteNote"] is False
    assert "USD 50m" in body["answer"]
    assert "50 USD" not in body["answer"]
    assert "50.0000 USD" not in body["answer"]
    rol_line = next(line for line in body["answer"].splitlines() if line.startswith("Rate on line:"))
    assert rol_line == "Rate on line: 20% versus 20%. Change 0 percentage points. Source contract.rol."
    limit_source = next(source for source in body["sources"] if source["id"] == "contract.limit")
    assert limit_source["detail"] == "Limit: USD 50m versus USD 40m. Change USD 10m (25%). Source contract.limit."
    assert body["comparison"]["comparable"] is True

    draft = _manual(current["programmeId"], "STRUCTURE_PRICING")
    assert draft["sourcedFallback"] is True
    assert draft["provider"] == "DATA_SYNTHESIS"
    assert draft["body"].startswith(FALLBACK_OPENING)
    assert draft["body"] == draft["body"]


def test_manual_rerun_is_a_new_id_and_stale_accept_does_not_save_it():
    _settings(sectionModes={"LINE_SIZING": "MANUAL"})
    programme = _create("RerunLines")
    first = _manual(programme["programmeId"], "LINE_SIZING", question="First pass")
    second = _manual(programme["programmeId"], "LINE_SIZING", question="Second pass")
    assert first["draftId"] != second["draftId"]
    assert second["supersedesDraftId"] == first["draftId"]
    assert second["status"] == "PENDING_REVIEW"
    reread = client.get(f"/api/ai/drafts/{first['draftId']}")
    assert reread.status_code == 200
    assert reread.json()["status"] == "SUPERSEDED"
    assert reread.json()["body"] == first["body"]
    stale = client.post(f"/api/ai/drafts/{first['draftId']}/accept", json={"author": "Underwriter"})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "This draft was superseded by a later run."
    notes_before = client.get(f"/api/contracts/{programme['programmeId']}/notes").json()
    accepted = client.post(f"/api/ai/drafts/{second['draftId']}/accept", json={"author": "Reviewer"})
    assert accepted.status_code == 200, accepted.text
    note_id = accepted.json()["acceptedNoteId"]
    notes = client.get(f"/api/contracts/{programme['programmeId']}/notes").json()
    saved = next(note for note in notes if note["noteId"] == note_id)
    assert saved["body"] == second["body"]
    assert len(notes) == len(notes_before) + 1
    again = client.post(f"/api/ai/drafts/{second['draftId']}/accept", json={"author": "Reviewer"})
    assert again.json()["acceptedNoteId"] == note_id
    assert len(client.get(f"/api/contracts/{programme['programmeId']}/notes").json()) == len(notes)


def test_accept_does_not_change_existing_notes_or_the_memo():
    _settings(sectionModes={"KEY_TERMS": "MANUAL"})
    programme = _create("KeepNotes")
    pid = programme["programmeId"]
    original = client.post(
        f"/api/contracts/{pid}/notes",
        json={"author": "Desk", "category": "UNDERWRITING", "body": "Hand-written note stays."},
    )
    assert original.status_code == 200, original.text
    memo_before = client.get(f"/api/programmes/{pid}/uw-memo").json()
    draft = _manual(pid, "KEY_TERMS")
    dismissed = client.post(f"/api/ai/drafts/{draft['draftId']}/dismiss")
    assert dismissed.status_code == 200, dismissed.text
    notes_after_dismiss = client.get(f"/api/contracts/{pid}/notes").json()
    assert [note["body"] for note in notes_after_dismiss] == ["Hand-written note stays."]
    second = _manual(pid, "KEY_TERMS", question="Again")
    client.post(f"/api/ai/drafts/{second['draftId']}/accept", json={"author": "Underwriter"})
    notes = client.get(f"/api/contracts/{pid}/notes").json()
    hand = next(note for note in notes if note["noteId"] == original.json()["noteId"])
    assert hand["body"] == "Hand-written note stays."
    assert client.get(f"/api/programmes/{pid}/uw-memo").json()["sections"] == memo_before["sections"]
    off = client.post(
        "/api/ai/drafts",
        json={"programmeId": pid, "section": "EXECUTIVE_SUMMARY", "question": "No"},
    )
    assert off.status_code == 409
    assert off.json()["detail"] == "Note drafts are off for this section."


def test_scope_limits_notes_and_comparison_stays_on_the_programme():
    prior = _create("ScopePrior", status="BOUND", cedentName="Scope Cedent", limit=30, treatyYear=2026, renewalPeriod="J26")
    current = _create("ScopeCurrent", cedentName="Scope Cedent", limit=35, priorContractId=prior["programmeId"])
    other = _create("ScopeOther", cedentName="Scope Cedent", limit=90)
    noted = client.post(
        f"/api/contracts/{other['programmeId']}/notes",
        json={"author": "Desk", "category": "PRICING", "body": "Cedent-only observation."},
    )
    assert noted.status_code == 200, noted.text
    note_id = noted.json()["noteId"]
    programme_scope = client.post(
        "/api/ai/ask",
        json={"programmeId": current["programmeId"], "section": "EXECUTIVE_SUMMARY", "scope": "programme", "question": "Summarise the renewal."},
    )
    assert programme_scope.status_code == 200, programme_scope.text
    assert all(source["id"] != f"note:{note_id}" for source in programme_scope.json()["sources"])
    cedent_scope = client.post(
        "/api/ai/ask",
        json={"programmeId": current["programmeId"], "section": "EXECUTIVE_SUMMARY", "scope": "cedent", "question": "Summarise the renewal."},
    )
    assert cedent_scope.status_code == 200, cedent_scope.text
    assert any(source["id"] == f"note:{note_id}" for source in cedent_scope.json()["sources"])
    comparison = cedent_scope.json()["comparison"]
    assert comparison["currentProgrammeId"] == current["programmeId"]
    assert comparison["priorProgrammeId"] == prior["programmeId"]
    assert comparison["priorProgrammeId"] != other["programmeId"]


def test_comparison_is_sourced_and_does_not_invent_currency_or_states(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("location rows were read")

    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", _boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", _boom)
    source = inspect.getsource(__import__("app.services.kraken_ask", fromlist=["build_comparison"]))
    assert "build_client_exposure_detail" not in source
    assert "get_yelt" not in source

    prior = _create(
        "TruthPrior",
        status="BOUND",
        limit=40,
        attachment=10,
        depositPremium=8,
        rol=0.2,
        currency="USD",
        regionPerils=["US-TX-WS"],
        treatyYear=2026,
        renewalPeriod="J26",
    )
    quoted = _create(
        "TruthQuoted",
        status="QUOTED",
        limit=1,
        currency="USD",
        regionPerils=["US-FL-WS"],
        priorContractId=prior["programmeId"],
    )
    current = _create(
        "TruthCurrent",
        limit=50,
        attachment=10,
        depositPremium=9,
        rol=0.18,
        currency="EUR",
        regionPerils=["US-FL-WS"],
        priorContractId=quoted["programmeId"],
    )
    programme = _STORE.get_contract(current["programmeId"])
    assert programme is not None
    comparison = build_comparison(_STORE, programme)
    assert comparison.comparable is True
    assert comparison.prior_programme_id == prior["programmeId"]
    assert comparison.skipped_prior_ids == [quoted["programmeId"]]
    assert comparison.currency_note == "EUR and USD are not converted."
    limit = next(metric for metric in comparison.metrics if metric.key == "limitM")
    assert limit.current == 50.0
    assert limit.prior == 40.0
    assert limit.delta is None
    assert limit.delta_pct is None
    assert limit.source == "contract.limit"
    rol = next(metric for metric in comparison.metrics if metric.key == "rolPct")
    assert rol.current == 18.0
    assert rol.prior == 20.0
    assert rol.delta == -2.0
    florida = next(row for row in comparison.state_changes if row.state == "FL")
    assert florida.current_tiv_m is not None and florida.current_tiv_m > 0
    assert florida.prior_tiv_m is None
    assert florida.delta_tiv_m is None
    assert florida.delta_pct is None
    assert florida.unavailable_reason == "Currencies are not converted."
    assert comparison.anchor_total.delta_tiv_m is None
    assert comparison.anchor_total.delta_pct is None

    zero_prior = _create(
        "ZeroStatePrior",
        status="BOUND",
        limit=40,
        attachment=60,
        currency="USD",
        regionPerils=["US-TX-WS"],
        treatyYear=2026,
        renewalPeriod="J26",
    )
    zero_current = _create(
        "ZeroStateCurrent",
        limit=50,
        attachment=60,
        currency="USD",
        regionPerils=["US-FL-WS"],
        priorContractId=zero_prior["programmeId"],
    )
    zero_full = _STORE.get_contract(zero_current["programmeId"])
    assert zero_full is not None
    zero_compared = build_comparison(_STORE, zero_full)
    florida_zero = next(row for row in zero_compared.state_changes if row.state == "FL")
    assert florida_zero.prior_tiv_m == 0.0
    assert florida_zero.current_tiv_m is not None and florida_zero.current_tiv_m > 0
    assert florida_zero.delta_pct is None
    assert florida_zero.unavailable_reason == "Prior TIV is zero."
    assert florida_zero.delta_tiv_m == florida_zero.current_tiv_m
    texas = next(row for row in zero_compared.state_changes if row.state == "TX")
    assert texas.current_tiv_m == 0.0
    assert texas.prior_tiv_m is not None and texas.prior_tiv_m > 0
    assert texas.delta_pct == -100.0

    same_ccy_prior = _create(
        "PctPrior",
        status="BOUND",
        limit=40,
        attachment=60,
        currency="USD",
        regionPerils=["US-FL-WS"],
        treatyYear=2026,
        renewalPeriod="J26",
    )
    same_ccy = _create(
        "PctCurrent",
        limit=50,
        attachment=60,
        currency="USD",
        regionPerils=["US-FL-WS"],
        priorContractId=same_ccy_prior["programmeId"],
    )
    current_full = _STORE.get_contract(same_ccy["programmeId"])
    prior_full = _STORE.get_contract(same_ccy_prior["programmeId"])
    assert isinstance(current_full, ContractFull)
    assert isinstance(prior_full, ContractFull)
    priced = build_comparison(_STORE, current_full)
    current_anchor = anchor_state_tiv(current_full)
    prior_anchor = anchor_state_tiv(prior_full)
    florida_same = next(row for row in priced.state_changes if row.state == "FL")
    assert florida_same.current_tiv_m == current_anchor.states["FL"]
    assert florida_same.prior_tiv_m == prior_anchor.states["FL"]
    assert florida_same.delta_pct == round((florida_same.current_tiv_m / florida_same.prior_tiv_m - 1.0) * 100.0, 4)
    assert priced.anchor_total.delta_pct == round(
        (priced.anchor_total.current_tiv_m / priced.anchor_total.prior_tiv_m - 1.0) * 100.0,
        4,
    )
    expected_fl = _expected_state_tiv(current_full, "FL")
    assert florida_same.current_tiv_m == expected_fl

    missing = _create("MissingPeril", regionPerils=["XX-NO-SUCH"], priorContractId=same_ccy_prior["programmeId"])
    missing_full = _STORE.get_contract(missing["programmeId"])
    assert missing_full is not None
    incomplete = build_comparison(_STORE, missing_full)
    assert any(item.region_peril == "XX-NO-SUCH" for item in incomplete.missing_region_perils)
    assert incomplete.anchor_total.delta_tiv_m is None
    assert incomplete.anchor_total.delta_pct is None
    assert all(row.delta_tiv_m is None for row in incomplete.state_changes)
    assert "US-FL-WS" not in {item.region_peril for item in incomplete.missing_region_perils if item.programme_id == missing["programmeId"]}

    alone = _create("NoPriorChain")
    alone_full = _STORE.get_contract(alone["programmeId"])
    assert alone_full is not None
    empty = build_comparison(_STORE, alone_full)
    assert empty.comparable is False
    assert empty.unavailable_reason == "No prior bound programme on this renewal chain."
    assert empty.metrics == []


def _expected_state_tiv(programme: ContractFull, state: str) -> float:
    """Independent copy of the anchor-state sum for one fully anchored programme."""
    region_perils = [rp for rp in programme.region_perils if rp]
    base = _base_tiv_m_for_contract(programme)
    weights = [0.55 + _deterministic_unit(f"rp:{programme.programme_id}:{rp}") for rp in region_perils]
    weight_sum = sum(weights) or 1.0
    total = 0.0
    for region_peril, weight in zip(region_perils, weights):
        share = round(base * (weight / weight_sum), 2)
        for anchor in REGION_PERIL_GEOS[region_peril]:
            name = anchor.region[3:5] if anchor.region.startswith("US-") else anchor.region
            if name != state:
                continue
            jitter = 0.88 + 0.24 * _deterministic_unit(
                f"geo:{programme.programme_id}:{region_peril}:{anchor.geography_id}"
            )
            total = round(total + round(share * anchor.weight * jitter, 2), 2)
    return total


def _add_submission(programme_id: str, *, filename: str, excerpt: str, source_hash: str) -> str:
    draft_id = f"sub-{uuid.uuid4().hex[:10]}"
    with get_session() as db:
        db.add(
            SubmissionDraftRecord(
                draft_id=draft_id,
                door="DROP_IN",
                status="PENDING_REVIEW",
                target_programme_id=programme_id,
                source_filename=filename,
                source_file_type="TEXT",
                source_ref=filename,
                source_hash=source_hash,
                extracted_json=json.dumps({"rawExcerpt": excerpt, "cedentName": "Farmers"}),
                graph_json=json.dumps(
                    {"graphId": f"g-{source_hash}", "name": filename, "nodes": [], "edges": []}
                ),
            )
        )
        db.commit()
    return draft_id


def _await_note_refresh(programme_id: str) -> dict:
    """POST starts the refresh. Poll until it has stopped so a slow model cannot hold the test."""
    started = client.post("/api/ai/notes/refresh", json={"programmeId": programme_id})
    assert started.status_code == 200, started.text
    body = started.json()
    deadline = time.time() + 10
    while body.get("state") == "RUNNING" and time.time() < deadline:
        time.sleep(0.02)
        polled = client.get("/api/ai/notes/refresh", params={"programmeId": programme_id})
        assert polled.status_code == 200, polled.text
        body = polled.json()
    assert body.get("state") == "DONE", body
    return body


def _forbid_location_reads(monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise AssertionError("location rows were read")

    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", _boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", _boom)
    monkeypatch.setattr("app.exposure.catalog.anchor_state_tiv", _boom)
    monkeypatch.setattr("app.exposure.catalog.build_client_exposure_detail", _boom)
    monkeypatch.setattr("app.services.kraken_ask.anchor_state_tiv", _boom)


def test_section_stays_until_a_new_file_then_the_draft_can_be_edited(monkeypatch):
    _forbid_location_reads(monkeypatch)
    web_calls: list[str] = []

    def fake_web(query: str):
        web_calls.append(query)
        return [
            WebExcerpt(
                title="Farmers public page",
                url="https://example.test/farmers",
                excerpt="The public page names the group and gives no limit.",
            )
        ]

    calls: list[dict] = []

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        calls.append({"system": system_prompt, "payload": user_payload})
        lines = [f"- **{item['filename']}:** {item['excerpt']}" for item in user_payload["submissionFiles"]]
        for item in user_payload.get("webExcerpts") or []:
            lines.append(f"- **Public web context:** {item['excerpt']} ({item['url']}) (public web)")
        return {"headline": user_payload["section"], "answer": "\n".join(lines)}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", fake_web)
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    _settings(
        sectionModes={
            "EXECUTIVE_SUMMARY": "ON_NEW_FILES",
            "KEY_TERMS": "ON_NEW_FILES",
            "LINE_SIZING": "OFF",
        },
        sectionInstructions={
            "EXECUTIVE_SUMMARY": "Record the public web separately from the submission.",
            "KEY_TERMS": "Quote the slip only.",
        },
    )
    programme = _create("FileStable", status="BOUND")
    pid = programme["programmeId"]
    assert schedule_renewal_generations(pid, _STORE) == []
    renewed = client.post(f"/api/contracts/{pid}/renew", json={})
    assert renewed.status_code == 200, renewed.text
    new_id = renewed.json()["programmeId"]
    assert client.get("/api/ai/drafts", params={"programmeId": new_id, "status": "PENDING_REVIEW"}).json() == []
    assert calls == []
    assert web_calls == []
    assert client.get("/api/ai/drafts", params={"programmeId": pid, "status": "PENDING_REVIEW"}).json() == []

    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-slip-40")
    created = refresh_notes_for_new_file(pid, "hash-slip-40", _STORE)
    assert len(created) == 2
    assert len(calls) == 2
    assert web_calls == [f"{programme['cedentName']} {programme['programmeName']}"]
    executive_call = next(item for item in calls if item["payload"]["section"] == "EXECUTIVE_SUMMARY")
    terms_call = next(item for item in calls if item["payload"]["section"] == "KEY_TERMS")
    assert "Do not invent" in executive_call["system"]
    assert "start it with 'From the submission:'" not in executive_call["system"]
    assert "start it with 'From the web:'" not in executive_call["system"]
    assert "bold lead-in" in executive_call["system"]
    assert "Markdown table" in executive_call["system"]
    assert "empty string" in executive_call["system"]
    assert "Public web context" in executive_call["system"]
    assert "(public web)" in executive_call["system"]
    assert "disallows the web" in executive_call["system"]
    assert "Do not use the web" not in executive_call["system"]
    assert "start it with 'From the submission:'" not in terms_call["system"]
    assert "Do not use the web" in terms_call["system"]
    assert "Public web context" not in terms_call["system"]
    assert "bold lead-in" in terms_call["system"]
    assert executive_call["payload"]["instruction"] == "Record the public web separately from the submission."
    assert executive_call["payload"]["webExcerpts"][0]["url"] == "https://example.test/farmers"
    assert executive_call["payload"]["submissionFiles"][0]["excerpt"] == "Limit USD 40m."
    assert "webExcerpts" not in terms_call["payload"]
    assert "location" not in executive_call["system"].lower()

    pending = client.get("/api/ai/drafts", params={"programmeId": pid, "status": "PENDING_REVIEW"}).json()
    by_section = {item["section"]: item for item in pending}
    assert set(by_section) == {"EXECUTIVE_SUMMARY", "KEY_TERMS"}
    first = by_section["EXECUTIVE_SUMMARY"]
    assert "Limit USD 40m." in first["body"]
    assert "https://example.test/farmers" in first["body"]
    assert "The public page names the group and gives no limit." in first["body"]
    assert "(public web)" in first["body"]
    assert "USD 999" not in first["body"]
    submission_source = next(source for source in first["sources"] if source["id"].startswith("submission:"))
    web_source = next(source for source in first["sources"] if source["id"].startswith("web:"))
    assert submission_source["label"] == "Submission"
    assert "Limit USD 40m." in submission_source["detail"]
    assert web_source["label"] == "Public web"
    assert web_source["id"] == "web:https://example.test/farmers"
    assert web_source["id"] != submission_source["id"]
    terms = by_section["KEY_TERMS"]
    assert "From the web" not in terms["body"]
    assert "(public web)" not in terms["body"]
    assert "https://example.test" not in terms["body"]
    assert "Limit USD 40m." in terms["body"]
    assert all(not source["id"].startswith("web:") for source in terms["sources"])

    calls_after = len(calls)
    web_after = len(web_calls)
    assert refresh_notes_for_new_file(pid, "hash-slip-40", _STORE) == []
    assert len(calls) == calls_after
    assert len(web_calls) == web_after
    reread = client.get(f"/api/ai/drafts/{first['draftId']}").json()
    assert reread["status"] == "PENDING_REVIEW"
    assert reread["body"] == first["body"]
    listed = client.get("/api/ai/drafts", params={"programmeId": pid, "status": "PENDING_REVIEW"}).json()
    assert [item["draftId"] for item in listed if item["section"] == "EXECUTIVE_SUMMARY"] == [first["draftId"]]
    assert len(calls) == calls_after

    _add_submission(pid, filename="slip-2.txt", excerpt="Limit USD 55m.", source_hash="hash-slip-55")
    second = refresh_notes_for_new_file(pid, "hash-slip-55", _STORE)
    assert len(second) == 2
    assert len(calls) == calls_after + 2
    superseded = client.get(f"/api/ai/drafts/{first['draftId']}").json()
    assert superseded["status"] == "SUPERSEDED"
    assert superseded["body"] == first["body"]
    stale = client.patch(f"/api/ai/drafts/{first['draftId']}", json={"body": "This edit must not land."})
    assert stale.status_code == 409
    pending_now = client.get("/api/ai/drafts", params={"programmeId": pid, "status": "PENDING_REVIEW"}).json()
    latest = next(item for item in pending_now if item["section"] == "EXECUTIVE_SUMMARY")
    assert latest["draftId"] != first["draftId"]
    assert latest["status"] == "PENDING_REVIEW"
    assert "Limit USD 55m." in latest["body"]
    assert "https://example.test/farmers" in latest["body"]
    assert "(public web)" in latest["body"]
    web_ids = [source["id"] for source in latest["sources"] if source["label"] == "Public web"]
    submission_ids = [source["id"] for source in latest["sources"] if source["label"] == "Submission"]
    assert web_ids == ["web:https://example.test/farmers"]
    assert submission_ids and all(item.startswith("submission:") for item in submission_ids)
    assert set(web_ids).isdisjoint(submission_ids)

    edited = "- **Limit:** USD 55m. Underwriter reviewed this before accepting."
    patched = client.patch(f"/api/ai/drafts/{latest['draftId']}", json={"body": edited})
    assert patched.status_code == 200, patched.text
    assert patched.json()["body"] == edited
    accepted = client.post(f"/api/ai/drafts/{latest['draftId']}/accept", json={"author": "Underwriter"})
    assert accepted.status_code == 200, accepted.text
    notes = client.get(f"/api/contracts/{pid}/notes").json()
    saved = next(note for note in notes if note["noteId"] == accepted.json()["acceptedNoteId"])
    assert saved["body"] == edited


def test_file_refresh_without_a_provider_quotes_sources_and_does_not_invent(monkeypatch):
    _forbid_location_reads(monkeypatch)

    def fail(*, system_prompt, user_payload, timeout_s=22.0):
        return None, "DATA_SYNTHESIS", "actuarial-deterministic-v1"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fail)
    monkeypatch.setattr(
        "app.services.kraken_ask.fetch_public_web",
        lambda query: [WebExcerpt(title="Page", url="https://example.test/page", excerpt="Web line with no limit.")],
    )
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES", "LOSS_EXPERIENCE": "ON_NEW_FILES"},
        sectionInstructions={
            "EXECUTIVE_SUMMARY": "Record the public web separately from the submission.",
            "LOSS_EXPERIENCE": "Use the submission only.",
        },
    )
    programme = _create("FileFallback")
    pid = programme["programmeId"]
    _add_submission(pid, filename="loss.txt", excerpt="One claim of USD 3m.", source_hash="hash-loss-3")
    refresh_notes_for_new_file(pid, "hash-loss-3", _STORE)
    pending = client.get("/api/ai/drafts", params={"programmeId": pid, "status": "PENDING_REVIEW"}).json()
    executive = next(item for item in pending if item["section"] == "EXECUTIVE_SUMMARY")
    loss = next(item for item in pending if item["section"] == "LOSS_EXPERIENCE")
    assert executive["sourcedFallback"] is True
    assert executive["body"].startswith(FALLBACK_OPENING)
    assert "From the submission (loss.txt): One claim of USD 3m." in executive["body"]
    assert "From the web (https://example.test/page): Web line with no limit." in executive["body"]
    assert "USD 999" not in executive["body"]
    assert {source["label"] for source in executive["sources"]} == {"Submission", "Public web"}
    assert "From the web" not in loss["body"]
    assert "No public web excerpt was used." in loss["body"]
    assert "One claim of USD 3m." in loss["body"]
    assert all(source["label"] == "Submission" for source in loss["sources"])


def test_renewal_survives_a_drafting_error_without_logging_note_text(monkeypatch, caplog):
    secret = "SECRET-NOTE-BODY-do-not-log"

    def explode(programme_id: str, store: ContractStore) -> list[str]:
        del programme_id, store
        raise RuntimeError(secret)

    monkeypatch.setattr("app.routes_extended.schedule_renewal_generations", explode)
    programme = _create("ExplodeRenew", status="BOUND")
    with caplog.at_level(logging.WARNING):
        renewed = client.post(f"/api/contracts/{programme['programmeId']}/renew", json={})
    assert renewed.status_code == 200, renewed.text
    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text
    assert renewed.json()["programmeId"] != programme["programmeId"]


def test_free_question_without_provider_uses_stored_line_and_contribution(monkeypatch):
    from datetime import datetime, timezone

    from app.services.kraken_platform_ask import _ccy, _in_portfolio, _line_size, _qty

    def _boom(*_args, **_kwargs):
        raise AssertionError("location rows were read")

    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", _boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", _boom)
    monkeypatch.setattr("app.exposure.catalog.anchor_state_tiv", _boom)
    monkeypatch.setattr("app.services.kraken_ask.anchor_state_tiv", _boom)

    farmers = _create(
        "FarmersAsk",
        status="BOUND",
        cedentName="Farmers Group",
        programmeName="Farmers Ask Tower",
        treatyYear=2027,
        limit=85,
        signedLine=1.0,
        writtenLine=1.0,
        depositPremium=19.3,
    )
    other = _create(
        "OtherBook",
        status="BOUND",
        limit=15,
        signedLine=1.0,
        writtenLine=1.0,
        depositPremium=3.0,
        treatyYear=2027,
    )
    _create("QuotedSide", status="QUOTED", limit=100, signedLine=1.0, depositPremium=40)

    asked = client.post("/api/ai/ask", json={"question": "what is our line size for Farmers last year"})
    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["sourcedFallback"] is True
    assert body["providerUsed"] == "DATA_SYNTHESIS"
    assert body["programmeId"] == farmers["programmeId"]
    assert "Data-only answer. No provider is configured" in body["answer"]
    assert "Location rows were not read." in body["answer"]
    missing_year = datetime.now(timezone.utc).year - 1
    assert f"No matching programme is stored for {missing_year}." in body["answer"]
    assert "Treaty year 2027." in body["answer"]
    assert "USD 85m" in body["answer"]
    book = [item for item in _STORE.list_contracts() if _in_portfolio(item) and _ccy(item.currency) == "USD"]
    total = sum(_line_size(item)[0] or 0.0 for item in book)
    farmers_share = round(85.0 / total * 100.0, 4)
    other_share = round(15.0 / total * 100.0, 4)
    assert f"Line size is {_qty(farmers_share)}% of the current bound portfolio" in body["answer"]
    assert "QuotedSide" not in body["answer"]
    assert body["comparison"]["comparable"] is False
    limit_source = next(source for source in body["sources"] if source["id"] == "contract.limit")
    assert "USD 85m" in limit_source["detail"]

    contribution = client.post(
        "/api/ai/ask",
        json={
            "question": "what is the contribution in the current portfolio of this deal",
            "contextProgrammeId": other["programmeId"],
        },
    )
    assert contribution.status_code == 200, contribution.text
    contribution_body = contribution.json()["answer"]
    assert "USD 15m" in contribution_body
    assert f"Line size is {_qty(other_share)}% of the current bound portfolio" in contribution_body
    assert other["programmeId"] in contribution_body

    missing = client.post("/api/ai/ask", json={"question": "what is the line size for Zephyr Cedent"})
    assert missing.status_code == 200, missing.text
    assert "No programme matching zephyr" in missing.json()["answer"]
    assert "USD" not in missing.json()["answer"]


def test_free_question_uses_the_provider_when_one_is_configured(monkeypatch):
    captured: dict = {}

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        captured["payload"] = user_payload
        return {"headline": "Farmers line", "answer": "Signed line size is USD 85m."}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.llm_router.resolve_active_provider", lambda raw=None: ("GEMINI", "gemini-test", "key", ""))
    monkeypatch.setattr("app.services.llm_router.complete_json_agnostic", fake)
    programme = _create(
        "ProviderFarmers",
        status="BOUND",
        cedentName="Farmers Group",
        programmeName="Provider Tower",
        limit=85,
        signedLine=1.0,
        writtenLine=1.0,
        depositPremium=19.3,
    )
    asked = client.post("/api/ai/ask", json={"question": "what is our line size for Farmers"})
    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["sourcedFallback"] is False
    assert body["providerUsed"] == "GEMINI"
    assert body["answer"] == "Signed line size is USD 85m."
    assert body["headline"] == "Farmers line"
    facts = captured["payload"]["facts"]
    matched = next(fact for fact in facts if fact["programmeId"] == programme["programmeId"])
    assert matched["lineSizeM"] == 85.0
    assert "locationRows" not in captured["payload"]
    dumped = str(captured["payload"])
    assert "build_client_exposure_detail" not in dumped


def test_negative_instructions_disable_web_for_every_section():
    denied = [
        "Do not use the web.",
        "Don't use the web.",
        "Do not use the internet.",
        "no web",
        "no internet",
        "submission only",
        "Quote the slip only.",
    ]
    for text in denied:
        assert section_may_use_web("EXECUTIVE_SUMMARY", text) is False
        assert section_may_use_web("KEY_TERMS", text) is False
    assert section_may_use_web("EXECUTIVE_SUMMARY", "Record the public web separately from the submission.") is True
    assert section_may_use_web("KEY_TERMS", "Check the public web.") is True
    assert section_may_use_web("EXECUTIVE_SUMMARY", "See the company website.") is True
    assert section_may_use_web("KEY_TERMS", "See the company website.") is False


def test_an_empty_note_rewrite_includes_gated_web_excerpts(monkeypatch):
    _forbid_location_reads(monkeypatch)
    web_calls: list[str] = []

    def fake_web(query: str):
        web_calls.append(query)
        return [
            WebExcerpt(
                title="Farmers public page",
                url="https://example.test/farmers",
                excerpt="The public page names the group and gives no limit.",
            )
        ]

    calls: list[dict] = []

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        calls.append(user_payload)
        lines = [
            f"- **Public web context:** {item['excerpt']} ({item['url']}) (public web)"
            for item in user_payload.get("webExcerpts") or []
        ]
        return {"headline": "Rewritten", "answer": "\n".join(lines) or "No web."}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", fake_web)
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES"},
        sectionInstructions={"EXECUTIVE_SUMMARY": "Record the public web separately from the submission."},
    )
    programme = _create("EmptyRewrite", status="BOUND")
    pid = programme["programmeId"]
    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-empty-web")
    now = datetime.now(timezone.utc)
    draft_id = f"aid-empty-{uuid.uuid4().hex[:8]}"
    with get_session() as db:
        db.add(
            AiNoteDraftRecord(
                draft_id=draft_id,
                programme_id=pid,
                section="EXECUTIVE_SUMMARY",
                category="UNDERWRITING",
                scope="programme",
                status="PENDING_REVIEW",
                body="The pictures were not read.",
                sourced_fallback=True,
                trigger="FILES",
                idempotency_key=f"files:{pid}:EXECUTIVE_SUMMARY:hash-empty-web",
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()
    created = refresh_notes_for_new_file(pid, "hash-empty-web", _STORE)
    assert created == []
    assert web_calls == [f"{programme['cedentName']} {programme['programmeName']}"]
    assert calls and calls[0]["webExcerpts"][0]["url"] == "https://example.test/farmers"
    saved = client.get(f"/api/ai/drafts/{draft_id}").json()
    assert "https://example.test/farmers" in saved["body"]
    assert "The public page names the group and gives no limit." in saved["body"]
    assert "(public web)" in saved["body"]
    assert any(source["id"] == "web:https://example.test/farmers" for source in saved["sources"])


def test_a_new_reading_of_the_same_file_refreshes_unedited_notes(monkeypatch):
    _forbid_location_reads(monkeypatch)

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        lines = [f"- **{item['filename']}:** {item['excerpt']}" for item in user_payload["submissionFiles"]]
        return {"headline": user_payload["section"], "answer": "\n".join(lines)}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES"},
        sectionInstructions={"EXECUTIVE_SUMMARY": "Quote the slip only."},
    )
    programme = _create("RereadNote")
    pid = programme["programmeId"]
    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-same-bytes")
    first_ids = refresh_notes_for_new_file(pid, "hash-same-bytes", _STORE)
    assert len(first_ids) == 1
    with get_session() as db:
        row = db.query(SubmissionDraftRecord).filter(SubmissionDraftRecord.source_hash == "hash-same-bytes").one()
        data = json.loads(row.extracted_json)
        data["rawExcerpt"] = "Limit USD 55m transcribed from the picture."
        row.extracted_json = json.dumps(data)
        db.commit()
    second_ids = refresh_notes_for_new_file(pid, "hash-same-bytes", _STORE)
    assert len(second_ids) == 1
    assert second_ids != first_ids
    superseded = client.get(f"/api/ai/drafts/{first_ids[0]}").json()
    assert superseded["status"] == "SUPERSEDED"
    latest = client.get(f"/api/ai/drafts/{second_ids[0]}").json()
    assert "Limit USD 55m transcribed from the picture." in latest["body"]
    assert refresh_notes_for_new_file(pid, "hash-same-bytes", _STORE) == []


def test_refresh_notes_runs_again_and_keeps_an_edit_and_reports_a_provider_error(monkeypatch):
    _forbid_location_reads(monkeypatch)
    calls: list[dict] = []

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        calls.append(user_payload)
        excerpt = user_payload["submissionFiles"][0]["excerpt"]
        return {"headline": "Fresh", "answer": f"- **Limit:** {excerpt}"}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES"},
        sectionInstructions={"EXECUTIVE_SUMMARY": "Quote the slip only."},
    )
    programme = _create("ManualRefresh")
    pid = programme["programmeId"]
    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-manual")
    created = refresh_notes_for_new_file(pid, "hash-manual", _STORE)
    assert len(created) == 1
    calls_after = len(calls)

    body = _await_note_refresh(pid)
    assert body["programmeId"] == pid
    assert body["providerError"] == ""
    assert len(body["draftIds"]) == 1
    assert body["draftIds"][0] != created[0]
    assert len(calls) == calls_after + 1
    assert client.get(f"/api/ai/drafts/{created[0]}").json()["status"] == "SUPERSEDED"
    fresh = client.get(f"/api/ai/drafts/{body['draftIds'][0]}").json()
    assert "Limit USD 40m." in fresh["body"]

    edited = "- **Limit:** USD 40m. Reviewer kept this wording."
    patched = client.patch(f"/api/ai/drafts/{fresh['draftId']}", json={"body": edited})
    assert patched.status_code == 200, patched.text
    calls_before_edit = len(calls)
    held = _await_note_refresh(pid)
    assert held["draftIds"] == []
    assert len(calls) == calls_before_edit
    kept = client.get(f"/api/ai/drafts/{fresh['draftId']}").json()
    assert kept["status"] == "PENDING_REVIEW"
    assert kept["body"] == edited

    secret = "xai-do-not-show-key"
    from app.services.llm_router import complete_json_agnostic

    monkeypatch.setattr(
        "app.services.llm_router.resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4", secret, "https://api.x.ai/v1"),
    )
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", complete_json_agnostic)

    class Denied:
        status_code = 400
        text = secret

        def json(self):
            return {"error": {"message": f"model overloaded {secret}"}}

    monkeypatch.setattr("app.services.llm_router.httpx.post", lambda *args, **kwargs: Denied())
    # The edited draft blocks a replacement. Clear it so the failed call is the one that runs.
    client.post(f"/api/ai/drafts/{fresh['draftId']}/accept", json={"author": "Underwriter"})
    failed = _await_note_refresh(pid)
    assert failed["providerError"] == "HTTP 400: model overloaded [redacted]"
    assert secret not in json.dumps(failed)
    memo = client.get(f"/api/programmes/{pid}/uw-memo").json()
    assert "Limit USD 40m." in memo["sections"]["executiveSummary"]
    assert "Sourced fallback" not in json.dumps(memo["sections"])
    missing = client.post("/api/ai/notes/refresh", json={"programmeId": "missing-programme"})
    assert missing.status_code == 404


def test_manual_refresh_returns_before_the_model_and_reports_progress(monkeypatch):
    """The click returns while the model is still working.

    Several sections start as one combined call (completed 0, total 1). When that
    reply is not a full section list, the counter steps through each section.
    """
    _forbid_location_reads(monkeypatch)
    release = threading.Event()
    entered = threading.Event()
    combined_gate = threading.Event()
    saw_combined = threading.Event()

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        if isinstance(user_payload.get("sections"), list):
            saw_combined.set()
            assert combined_gate.wait(5)
            return {"headline": "nope", "answer": "not split"}, "GEMINI", "gemini-test"
        if user_payload["section"] == "KEY_TERMS":
            entered.set()
            assert release.wait(5)
        return {
            "headline": user_payload["section"],
            "answer": "- **Limit:** USD 40m.",
        }, "GEMINI", "gemini-test"

    def boom(*_args, **_kwargs):
        raise AssertionError("note refresh re-read a stored file")

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    monkeypatch.setattr("app.services.intake_parsers.parse_submission_bytes", boom)
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES", "KEY_TERMS": "ON_NEW_FILES"},
        sectionInstructions={"EXECUTIVE_SUMMARY": "Quote the slip only.", "KEY_TERMS": "Quote the slip only."},
    )
    programme = _create("FastRefresh")
    pid = programme["programmeId"]
    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-fast")
    began = time.perf_counter()
    started = client.post("/api/ai/notes/refresh", json={"programmeId": pid})
    elapsed = time.perf_counter() - began
    try:
        assert started.status_code == 200, started.text
        assert elapsed < 1.0
        body = started.json()
        assert body["state"] == "RUNNING"
        assert body["completed"] == 0
        assert body["total"] == 1
        assert body["draftIds"] == []
        again = client.post("/api/ai/notes/refresh", json={"programmeId": pid})
        assert again.status_code == 200, again.text
        assert again.json()["state"] == "RUNNING"
        assert again.json()["total"] == 1
        assert saw_combined.wait(5)
        combined_gate.set()
        assert entered.wait(5)
        seen = 0
        stepped_total = 0
        deadline = time.time() + 5
        while time.time() < deadline:
            polled = client.get("/api/ai/notes/refresh", params={"programmeId": pid}).json()
            seen = polled["completed"]
            stepped_total = polled["total"]
            if seen >= 1 and polled["total"] == 2 and polled["state"] == "RUNNING":
                break
            time.sleep(0.02)
        assert seen >= 1
        assert stepped_total == 2
    finally:
        combined_gate.set()
        release.set()
    done: dict = {}
    deadline = time.time() + 5
    while time.time() < deadline:
        done = client.get("/api/ai/notes/refresh", params={"programmeId": pid}).json()
        if done.get("state") == "DONE":
            break
        time.sleep(0.02)
    assert done["state"] == "DONE"
    assert done["completed"] == 2
    assert done["total"] == 2
    assert len(done["draftIds"]) == 2
    assert done["providerError"] == ""


def test_manual_refresh_uses_one_call_and_falls_back_when_the_reply_is_not_split(monkeypatch):
    _forbid_location_reads(monkeypatch)
    calls: list[dict] = []
    prompts: list[str] = []

    def combined(*, system_prompt, user_payload, timeout_s=22.0):
        prompts.append(system_prompt)
        calls.append(user_payload)
        return {
            "sections": [
                {
                    "section": item["section"],
                    "headline": item["section"],
                    "answer": f"- **{item['section']}:** noted",
                }
                for item in user_payload["sections"]
            ]
        }, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", combined)
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES", "KEY_TERMS": "ON_NEW_FILES"},
        sectionInstructions={"EXECUTIVE_SUMMARY": "Quote the slip only.", "KEY_TERMS": "Quote the slip only."},
    )
    programme = _create("OneCall")
    pid = programme["programmeId"]
    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-one")
    done = _await_note_refresh(pid)
    assert len(calls) == 1
    assert isinstance(calls[0].get("sections"), list)
    assert len(calls[0]["sections"]) == 2
    assert "Limit USD 40m." in json.dumps(calls)
    assert len(done["draftIds"]) == 2
    assert done["completed"] == 1
    assert done["total"] == 1
    assert prompts
    combined_prompt = prompts[0]
    assert "start it with 'From the submission:'" not in combined_prompt
    assert "bold lead-in" in combined_prompt
    assert "Markdown table" in combined_prompt
    assert "empty string" in combined_prompt
    assert "Do not use the web" in combined_prompt

    def unsplit(*, system_prompt, user_payload, timeout_s=22.0):
        calls.append(user_payload)
        if isinstance(user_payload.get("sections"), list):
            return {"headline": "nope", "answer": "not split"}, "GEMINI", "gemini-test"
        return {
            "headline": user_payload["section"],
            "answer": f"- **{user_payload['section']}:** noted",
        }, "GEMINI", "gemini-test"

    calls.clear()
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", unsplit)
    other = _create("SplitFallback")
    other_id = other["programmeId"]
    _add_submission(other_id, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-split")
    fallback = _await_note_refresh(other_id)
    combined_calls = [item for item in calls if isinstance(item.get("sections"), list)]
    single_calls = [item for item in calls if isinstance(item.get("section"), str)]
    assert len(combined_calls) == 1
    assert len(single_calls) == 2
    assert len(fallback["draftIds"]) == 2
    assert fallback["providerError"] == ""


def test_ignored_files_stay_out_of_note_refresh_until_included(monkeypatch):
    _forbid_location_reads(monkeypatch)
    calls: list[dict] = []

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        calls.append(user_payload)
        return {"headline": "Fresh", "answer": "- **Kept:** on file"}, "GEMINI", "gemini-test"

    def boom(*_args, **_kwargs):
        raise AssertionError("note refresh re-read a stored file")

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    monkeypatch.setattr("app.services.intake_parsers.parse_submission_bytes", boom)
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES"},
        sectionInstructions={"EXECUTIVE_SUMMARY": "Quote the slip only."},
    )
    programme = _create("IgnoreFile")
    pid = programme["programmeId"]
    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-keep")
    noise_id = _add_submission(
        pid, filename="sov.xlsx", excerpt="IGNORE THIS SOV ROW", source_hash="hash-noise"
    )
    toggled = client.post(f"/api/intake/drafts/{noise_id}/ignore", json={"ignored": True})
    assert toggled.status_code == 200, toggled.text
    assert toggled.json()["ignoredForNotes"] is True
    listed = client.get(f"/api/intake/drafts/{noise_id}")
    assert listed.status_code == 200, listed.text
    assert listed.json()["ignoredForNotes"] is True

    created = refresh_notes_for_new_file(pid, "hash-keep", _STORE)
    assert len(created) == 1
    blob = json.dumps(calls)
    assert "Limit USD 40m." in blob
    assert "IGNORE THIS SOV ROW" not in blob

    restored = client.post(f"/api/intake/drafts/{noise_id}/ignore", json={"ignored": False})
    assert restored.status_code == 200, restored.text
    assert restored.json()["ignoredForNotes"] is False
    calls.clear()
    again = refresh_notes_for_new_file(pid, "hash-keep", _STORE)
    assert len(again) == 1
    assert "IGNORE THIS SOV ROW" in json.dumps(calls)
    missing = client.post("/api/intake/drafts/missing-file/ignore", json={"ignored": True})
    assert missing.status_code == 404


def test_ignored_for_notes_column_is_added_to_an_existing_table(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from app.db.database import init_engine

    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    raw = create_engine(url)
    with raw.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE submission_drafts ("
                "draft_id VARCHAR(80) PRIMARY KEY, "
                "door VARCHAR(20), "
                "status VARCHAR(30), "
                "target_programme_id VARCHAR(80), "
                "group_id VARCHAR(80), "
                "source_hash VARCHAR(64))"
            )
        )
    raw.dispose()

    import app.db.database as db_mod

    prev_engine, prev_session = db_mod._engine, db_mod._SessionLocal
    try:
        migrated = init_engine(url)
        cols = {col["name"] for col in inspect(migrated).get_columns("submission_drafts")}
        assert "ignored_for_notes" in cols
        init_engine(url)
        cols_again = {col["name"] for col in inspect(db_mod._engine).get_columns("submission_drafts")}
        assert "ignored_for_notes" in cols_again
    finally:
        db_mod._engine, db_mod._SessionLocal = prev_engine, prev_session


def test_topic_boxes_take_the_answer_and_a_saved_edit_is_kept(monkeypatch):
    """Each topic is the model's answer, including a blank one. A saved edit stays."""
    _forbid_location_reads(monkeypatch)
    prompts: list[str] = []

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        prompts.append(system_prompt)
        section = str(user_payload.get("section") or "")
        if section == "KEY_TERMS":
            return {"headline": "Terms", "answer": ""}, "GEMINI", "gemini-test"
        return {"headline": "Summary", "answer": "- **Limit:** USD 40m."}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.kraken_ask.fetch_public_web", lambda query: [])
    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    _settings(
        sectionModes={"EXECUTIVE_SUMMARY": "ON_NEW_FILES", "KEY_TERMS": "ON_NEW_FILES"},
        sectionInstructions={
            "EXECUTIVE_SUMMARY": "Quote the slip only.",
            "KEY_TERMS": "Quote the slip only.",
        },
    )
    programme = _create("TopicBoxes")
    pid = programme["programmeId"]
    _add_submission(pid, filename="slip.txt", excerpt="Limit USD 40m.", source_hash="hash-topics")
    refresh_notes_for_new_file(pid, "hash-topics", _STORE)
    memo = client.get(f"/api/programmes/{pid}/uw-memo").json()["sections"]
    assert memo["executiveSummary"] == "- **Limit:** USD 40m."
    assert memo["keyTermsConcerns"] == ""
    assert "Sourced fallback" not in json.dumps(memo)
    assert prompts
    for prompt in prompts:
        assert "start it with 'From the submission:'" not in prompt
        assert "bold lead-in" in prompt
        assert "Markdown table" in prompt
        assert "empty string" in prompt
        assert "Do not use the web" in prompt
        assert "Public web context" not in prompt

    saved = client.put(
        f"/api/programmes/{pid}/uw-memo",
        json={
            "updatedBy": "Underwriter",
            "sections": {**memo, "executiveSummary": "Underwriter wrote this."},
        },
    )
    assert saved.status_code == 200, saved.text

    def later(*, system_prompt, user_payload, timeout_s=22.0):
        section = str(user_payload.get("section") or "")
        if section == "KEY_TERMS":
            return {"headline": "Terms", "answer": "- **Flood:** exclusion applies."}, "GEMINI", "gemini-test"
        return {"headline": "Summary", "answer": "- **Limit:** this must not replace the edit."}, "GEMINI", "gemini-test"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", later)
    _add_submission(pid, filename="endorsement.txt", excerpt="Flood exclusion.", source_hash="hash-topics-2")
    refresh_notes_for_new_file(pid, "hash-topics-2", _STORE)
    again = client.get(f"/api/programmes/{pid}/uw-memo").json()["sections"]
    assert again["executiveSummary"] == "Underwriter wrote this."
    assert again["keyTermsConcerns"] == "- **Flood:** exclusion applies."
    assert "Sourced fallback" not in json.dumps(again)

    def fail(*, system_prompt, user_payload, timeout_s=22.0):
        return None

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fail)
    _add_submission(pid, filename="note.txt", excerpt="No new terms.", source_hash="hash-topics-3")
    refresh_notes_for_new_file(pid, "hash-topics-3", _STORE)
    held = client.get(f"/api/programmes/{pid}/uw-memo").json()["sections"]
    assert held["executiveSummary"] == "Underwriter wrote this."
    assert held["keyTermsConcerns"] == "- **Flood:** exclusion applies."
    assert "Sourced fallback" not in json.dumps(held)
