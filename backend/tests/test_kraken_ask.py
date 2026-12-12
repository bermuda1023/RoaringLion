"""Ask Kraken settings, sourced comparisons, manual drafts, and renewal generation."""

from __future__ import annotations

import inspect
import logging

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import AiGenerationRecord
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
    build_comparison,
    run_renewal_generation,
    schedule_renewal_generations,
    tiv_delta,
)

client = TestClient(app)
_STORE = ContractStore()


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
    }
    payload.update(overrides)
    res = client.post("/api/contracts", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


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
    assert saved["sectionModes"]["EXPOSURE_TIV"] == "DRAFT_ON_RENEWAL"
    assert saved["sectionModes"]["EXECUTIVE_SUMMARY"] == "OFF"
    assert saved["sectionInstructions"]["EXPOSURE_TIV"] == "Lead with Florida."

    kept = client.put(
        "/api/ai/settings",
        json={"provider": "AUTO", "model": "", "baseUrl": "", "automationMode": "COPILOT"},
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["sectionModes"]["EXPOSURE_TIV"] == "DRAFT_ON_RENEWAL"
    assert kept.json()["sectionInstructions"]["EXPOSURE_TIV"] == "Lead with Florida."

    replaced = _settings(sectionModes={"STRUCTURE_PRICING": "MANUAL"})
    assert replaced["sectionModes"]["EXPOSURE_TIV"] == "OFF"
    assert replaced["sectionModes"]["STRUCTURE_PRICING"] == "MANUAL"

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


def test_renewal_calls_the_provider_without_waiting_in_the_response(monkeypatch):
    instruction = "Name the cedent before the limit."
    answer = "Name the cedent before the limit. Provider wrote this renewal note."
    calls: list[dict] = []

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        calls.append({"system": system_prompt, "payload": user_payload})
        return {"headline": "Renewal note", "answer": answer}, "GEMINI", "gemini-2.5-flash"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    _settings(
        sectionModes={"EXPOSURE_TIV": "DRAFT_ON_RENEWAL"},
        sectionInstructions={"EXPOSURE_TIV": instruction},
    )
    bound = _create("ProviderPrior", status="BOUND", limit=40, treatyYear=2026, renewalPeriod="J26")
    created = schedule_renewal_generations(bound["programmeId"], _STORE)
    assert created
    assert calls == []
    run_renewal_generation(created[0])
    assert len(calls) == 1
    assert calls[0]["payload"]["instruction"] == instruction
    assert "Follow the section instruction" in calls[0]["system"]
    assert "USD 50m" in calls[0]["system"]
    assert "never 50 USD" in calls[0]["system"]
    assert "percentage points" in calls[0]["system"]
    assert "delta_pct" in calls[0]["system"]
    assert "USD 50m" in calls[0]["payload"]["units"]["money"]
    assert "percentage points" in calls[0]["payload"]["units"]["rates"]

    renewed = client.post(f"/api/contracts/{bound['programmeId']}/renew", json={})
    assert renewed.status_code == 200, renewed.text
    assert answer not in renewed.text
    new_id = renewed.json()["programmeId"]
    generations = client.get("/api/ai/generations", params={"programmeId": new_id})
    assert generations.status_code == 200, generations.text
    rows = generations.json()
    assert [row["section"] for row in rows] == ["EXPOSURE_TIV"]
    assert rows[0]["state"] == "READY"
    assert rows[0]["draftId"]
    draft = client.get(f"/api/ai/drafts/{rows[0]['draftId']}").json()
    assert draft["body"] == answer
    assert draft["sourcedFallback"] is False
    assert draft["provider"] == "GEMINI"
    assert draft["instruction"] == instruction
    assert draft["trigger"] == "RENEWAL"
    assert draft["priorProgrammeId"] == bound["programmeId"]
    calls_before_repeat = len(calls)
    assert schedule_renewal_generations(new_id, _STORE) == []
    assert len(calls) == calls_before_repeat
    accepted = client.post(f"/api/ai/drafts/{draft['draftId']}/accept", json={"author": "Underwriter"})
    assert accepted.status_code == 200, accepted.text
    notes = client.get(f"/api/contracts/{new_id}/notes").json()
    saved = next(note for note in notes if note["noteId"] == accepted.json()["acceptedNoteId"])
    assert saved["body"] == answer


def test_late_provider_result_does_not_replace_manual_or_accepted_work(monkeypatch):
    answer = "Late provider text that must not be saved."
    _settings(
        sectionModes={"STRUCTURE_PRICING": "DRAFT_ON_RENEWAL"},
        sectionInstructions={"STRUCTURE_PRICING": "Keep the pricing sentence."},
    )
    programme = _create("LateManual", status="BOUND", limit=40)
    generation_ids = schedule_renewal_generations(programme["programmeId"], _STORE)
    manual = _manual(programme["programmeId"], "STRUCTURE_PRICING", question="I already wrote this.")
    assert manual["body"].startswith(FALLBACK_OPENING)
    assert answer not in manual["body"]

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        return {"headline": "Late", "answer": answer}, "GEMINI", "gemini-2.5-flash"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    with get_session() as db:
        row = db.get(AiGenerationRecord, generation_ids[0])
        assert row is not None
        row.state = "RUNNING"
        row.finished_at = None
        db.commit()
    run_renewal_generation(generation_ids[0])
    reread = client.get(f"/api/ai/drafts/{manual['draftId']}").json()
    assert reread["status"] == "PENDING_REVIEW"
    assert reread["body"] == manual["body"]
    assert answer not in reread["body"]
    pending = client.get("/api/ai/drafts", params={"programmeId": programme["programmeId"], "status": "PENDING_REVIEW"}).json()
    assert [item["draftId"] for item in pending] == [manual["draftId"]]
    generation = client.get("/api/ai/generations", params={"programmeId": programme["programmeId"]}).json()[0]
    assert generation["state"] == "DISCARDED"
    assert generation["draftId"] is None

    with get_session() as db:
        row = db.get(AiGenerationRecord, generation_ids[0])
        assert row is not None
        row.state = "RUNNING"
        row.finished_at = None
        row.draft_id = None
        db.commit()
    accepted = client.post(f"/api/ai/drafts/{manual['draftId']}/accept", json={"author": "Underwriter"})
    assert accepted.status_code == 200, accepted.text
    run_renewal_generation(generation_ids[0])
    notes = client.get(f"/api/contracts/{programme['programmeId']}/notes").json()
    saved = next(note for note in notes if note["noteId"] == accepted.json()["acceptedNoteId"])
    assert saved["body"] == manual["body"]
    assert answer not in saved["body"]
    still = client.get(f"/api/ai/drafts/{manual['draftId']}").json()
    assert still["status"] == "ACCEPTED"
    assert still["body"] == manual["body"]
    final_gen = client.get("/api/ai/generations", params={"programmeId": programme["programmeId"]}).json()[0]
    assert final_gen["state"] == "DISCARDED"


def test_late_provider_result_does_not_replace_a_dismissed_draft(monkeypatch):
    answer = "Late provider text after dismiss."
    _settings(sectionModes={"KEY_TERMS": "DRAFT_ON_RENEWAL"}, sectionInstructions={"KEY_TERMS": "Keep the terms."})
    programme = _create("LateDismiss", status="BOUND", limit=40)
    notes_before = client.get(f"/api/contracts/{programme['programmeId']}/notes").json()
    generation_ids = schedule_renewal_generations(programme["programmeId"], _STORE)
    manual = _manual(programme["programmeId"], "KEY_TERMS", question="Dismiss this draft.")
    dismissed = client.post(f"/api/ai/drafts/{manual['draftId']}/dismiss")
    assert dismissed.status_code == 200, dismissed.text

    def fake(*, system_prompt, user_payload, timeout_s=22.0):
        return {"headline": "Late", "answer": answer}, "GEMINI", "gemini-2.5-flash"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fake)
    with get_session() as db:
        row = db.get(AiGenerationRecord, generation_ids[0])
        assert row is not None
        row.state = "RUNNING"
        row.finished_at = None
        db.commit()
    run_renewal_generation(generation_ids[0])
    reread = client.get(f"/api/ai/drafts/{manual['draftId']}").json()
    assert reread["status"] == "DISMISSED"
    assert reread["body"] == manual["body"]
    assert answer not in reread["body"]
    assert client.get(f"/api/contracts/{programme['programmeId']}/notes").json() == notes_before
    generation = client.get("/api/ai/generations", params={"programmeId": programme["programmeId"]}).json()[0]
    assert generation["state"] == "DISCARDED"
    assert generation["draftId"] is None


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


def test_provider_failure_on_renewal_stores_a_fallback_draft(monkeypatch):
    def fail(*, system_prompt, user_payload, timeout_s=22.0):
        return None, "DATA_SYNTHESIS", "actuarial-deterministic-v1"

    monkeypatch.setattr("app.services.kraken_ask.complete_json_agnostic", fail)
    _settings(sectionModes={"LOSS_EXPERIENCE": "DRAFT_ON_RENEWAL"}, sectionInstructions={"LOSS_EXPERIENCE": "Mention claims only."})
    programme = _create("FallbackRenew", status="BOUND", treatyYear=2026, renewalPeriod="J26")
    renewed = client.post(f"/api/contracts/{programme['programmeId']}/renew", json={})
    assert renewed.status_code == 200, renewed.text
    new_id = renewed.json()["programmeId"]
    generation = client.get("/api/ai/generations", params={"programmeId": new_id}).json()[0]
    assert generation["state"] == "FALLBACK"
    draft = client.get(f"/api/ai/drafts/{generation['draftId']}").json()
    assert draft["sourcedFallback"] is True
    assert draft["provider"] == "DATA_SYNTHESIS"
    assert draft["body"].startswith(FALLBACK_OPENING)
    assert "Mention claims only." in draft["body"]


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
