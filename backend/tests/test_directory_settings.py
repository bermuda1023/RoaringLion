"""Directory settings bootstrap from real contracts, CRUD, and programme-code lock."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import ContractRecord, DeskPreferenceRecord
from app.main import app
from app.services.directory_settings import DIRECTORY_PREF_KEY
from app.services.llm_router import AI_SETTINGS_PREF_KEY, AiSettingsUpdateRequest, get_ai_settings, save_ai_settings

client = TestClient(app)


def _fold(names: set[str]) -> set[str]:
    return {name.casefold() for name in names if name and name.strip()}


def _profile_text(raw: str | None, *keys: str) -> str:
    import json

    if not raw:
        return ""
    try:
        data = json.loads(raw)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _names_on_contracts() -> tuple[set[str], set[str], set[str], set[str]]:
    underwriters: set[str] = set()
    analysts: set[str] = set()
    companies: set[str] = set()
    contacts: set[str] = set()
    with get_session() as db:
        for rec in db.query(ContractRecord).all():
            if (rec.underwriter or "").strip():
                underwriters.add(rec.underwriter.strip())
            if (rec.broker or "").strip():
                companies.add(rec.broker.strip())
            analysts_name = _profile_text(rec.profile_json, "pricing_analyst", "pricingAnalyst")
            if analysts_name:
                analysts.add(analysts_name)
            placing = _profile_text(rec.profile_json, "placing_broker", "placingBroker")
            if placing:
                companies.add(placing)
            closing = _profile_text(rec.profile_json, "closing_broker", "closingBroker")
            if closing:
                companies.add(closing)
            contact = _profile_text(rec.profile_json, "broker_contact", "brokerContact")
            if contact:
                contacts.add(contact)
    return underwriters, analysts, companies, contacts


def _clear_directory() -> None:
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, DIRECTORY_PREF_KEY)
        if rec is not None:
            db.delete(rec)
            db.commit()


def _purge(programme_id: str) -> None:
    client.delete(f"/api/contracts/{programme_id}", params={"purgeCompletely": True, "forceBound": True})


@pytest.fixture(autouse=True)
def _reset_directory():
    _clear_directory()
    yield
    _clear_directory()


def _create_marker(suffix: str) -> str:
    underwriter = f"Ada Underwriter {suffix}"
    broker = f"Harbour Re {suffix}"
    closing = f"Closing House {suffix}"
    analyst = f"Priya Pricing {suffix}"
    contact = f"Sam Contact {suffix}"
    unique = f"RL-2027-D{suffix[:5].upper()}"
    response = client.post(
        "/api/contracts",
        json={
            "cedentName": f"Directory {suffix}",
            "programmeName": "Directory Marker XL",
            "treatyYear": 2027,
            "renewalPeriod": "AP27",
            "office": "BDA",
            "underwriter": underwriter,
            "broker": broker,
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "inceptionDate": "2027-04-01",
            "expiryDate": "2028-03-31",
            "profile": {
                "uniqueCode": unique,
                "programCode": f"PGM-{suffix[:4].upper()}",
                "pricingAnalyst": analyst,
                "closingBroker": closing,
                "brokerContact": contact,
            },
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["programmeId"]


def test_directory_bootstraps_from_contracts_without_synthetic_names_or_a_saved_row():
    suffix = uuid.uuid4().hex[:8]
    programme_id = _create_marker(suffix)
    try:
        response = client.get("/api/settings/directory")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"] == "bootstrap"
        db_uw, db_pa, db_co, db_ct = _names_on_contracts()
        assert _fold({row["name"] for row in body["underwriters"]}) == _fold(db_uw)
        assert _fold({row["name"] for row in body["pricingAnalysts"]}) == _fold(db_pa)
        assert _fold({row["name"] for row in body["brokerCompanies"]}) == _fold(db_co)
        assert _fold({row["name"] for row in body["brokerContacts"]}) == _fold(db_ct)
        assert f"not a real person {suffix}" not in _fold({row["name"] for row in body["underwriters"]})
        assert all(row["email"] is None and row["phone"] is None for row in body["brokerContacts"])
        contact = next(row for row in body["brokerContacts"] if row["name"] == f"Sam Contact {suffix}")
        company = next(row for row in body["brokerCompanies"] if row["id"] == contact["companyId"])
        assert company["name"] == f"Harbour Re {suffix}"
        with get_session() as db:
            assert db.get(DeskPreferenceRecord, DIRECTORY_PREF_KEY) is None
    finally:
        _purge(programme_id)


def test_directory_crud_persists_and_removal_is_not_restored_from_contracts():
    suffix = uuid.uuid4().hex[:8]
    programme_id = _create_marker(suffix)
    marker = f"Ada Underwriter {suffix}"
    try:
        current = client.get("/api/settings/directory").json()
        added = [*current["underwriters"], {"id": f"uw-added-{suffix}", "name": f"Added Writer {suffix}"}]
        saved = client.put(
            "/api/settings/directory",
            json={
                "underwriters": added,
                "pricingAnalysts": current["pricingAnalysts"],
                "brokerCompanies": current["brokerCompanies"],
                "brokerContacts": current["brokerContacts"],
            },
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["source"] == "saved"
        assert any(row["name"] == f"Added Writer {suffix}" for row in saved.json()["underwriters"])

        renamed = [
            {**row, "name": f"Renamed Writer {suffix}"} if row["name"] == f"Added Writer {suffix}" else row
            for row in saved.json()["underwriters"]
        ]
        renamed_res = client.put(
            "/api/settings/directory",
            json={
                "underwriters": renamed,
                "pricingAnalysts": current["pricingAnalysts"],
                "brokerCompanies": current["brokerCompanies"],
                "brokerContacts": current["brokerContacts"],
            },
        )
        assert renamed_res.status_code == 200, renamed_res.text
        kept = [row for row in renamed_res.json()["underwriters"] if row["name"] != marker]
        removed = client.put(
            "/api/settings/directory",
            json={
                "underwriters": kept,
                "pricingAnalysts": current["pricingAnalysts"],
                "brokerCompanies": current["brokerCompanies"],
                "brokerContacts": current["brokerContacts"],
            },
        )
        assert removed.status_code == 200, removed.text
        names = {row["name"] for row in removed.json()["underwriters"]}
        assert marker not in names
        assert f"Renamed Writer {suffix}" in names
        again = client.get("/api/settings/directory").json()
        assert again["source"] == "saved"
        assert marker not in {row["name"] for row in again["underwriters"]}
    finally:
        _purge(programme_id)


def test_upsert_saves_new_broker_company_and_contact_linked_to_it():
    suffix = uuid.uuid4().hex[:8]
    programme_id = _create_marker(suffix)
    company_name = f"New Harbour {suffix}"
    contact_name = f"New Sam {suffix}"
    try:
        company = client.post("/api/settings/directory/broker-companies", json={"name": company_name})
        assert company.status_code == 200, company.text
        company_id = company.json()["id"]
        assert company.json()["name"] == company_name

        contact = client.post(
            "/api/settings/directory/broker-contacts",
            json={
                "name": contact_name,
                "companyName": company_name,
                "email": "sam@harbour.example",
                "phone": "+1 441 555 0100",
            },
        )
        assert contact.status_code == 200, contact.text
        assert contact.json()["companyId"] == company_id
        assert contact.json()["email"] == "sam@harbour.example"
        assert contact.json()["phone"] == "+1 441 555 0100"

        again = client.post(
            "/api/settings/directory/broker-contacts",
            json={"name": contact_name, "companyId": company_id, "phone": "+1 441 555 0199"},
        )
        assert again.status_code == 200, again.text
        assert again.json()["id"] == contact.json()["id"]
        assert again.json()["phone"] == "+1 441 555 0199"

        body = client.get("/api/settings/directory").json()
        assert body["source"] == "saved"
        assert company_name in {row["name"] for row in body["brokerCompanies"]}
        assert f"Ada Underwriter {suffix}" in {row["name"] for row in body["underwriters"]}
        matches = [row for row in body["brokerContacts"] if row["name"] == contact_name and row["companyId"] == company_id]
        assert len(matches) == 1
    finally:
        _purge(programme_id)


def test_directory_writes_do_not_change_saved_ai_model():
    with get_session() as db:
        prior = db.get(DeskPreferenceRecord, AI_SETTINGS_PREF_KEY)
        prior_json = prior.value_json if prior is not None else None
    try:
        save_ai_settings(AiSettingsUpdateRequest(provider="GROK", model="grok-4-user-kept", api_key="xai-directory-test"))
        with get_session() as db:
            before = db.get(DeskPreferenceRecord, AI_SETTINGS_PREF_KEY).value_json
        current = client.get("/api/settings/directory").json()
        saved = client.put("/api/settings/directory", json={
            "underwriters": current["underwriters"],
            "pricingAnalysts": current["pricingAnalysts"],
            "brokerCompanies": [*current["brokerCompanies"], {"id": "br-ai-guard", "name": "AI Guard Broker"}],
            "brokerContacts": current["brokerContacts"],
        })
        assert saved.status_code == 200, saved.text
        posted = client.post("/api/settings/directory/broker-companies", json={"name": "AI Guard Broker"})
        assert posted.status_code == 200, posted.text
        with get_session() as db:
            after = db.get(DeskPreferenceRecord, AI_SETTINGS_PREF_KEY).value_json
            directory = db.get(DeskPreferenceRecord, DIRECTORY_PREF_KEY)
        assert after == before
        assert "grok-4-user-kept" in after
        assert get_ai_settings().model == "grok-4-user-kept"
        assert directory is not None
        assert "grok-4-user-kept" not in (directory.value_json or "")
    finally:
        with get_session() as db:
            rec = db.get(DeskPreferenceRecord, AI_SETTINGS_PREF_KEY)
            if prior_json is None:
                if rec is not None:
                    db.delete(rec)
            elif rec is None:
                db.add(DeskPreferenceRecord(pref_key=AI_SETTINGS_PREF_KEY, value_json=prior_json))
            else:
                rec.value_json = prior_json
            db.commit()


def test_program_code_is_preserved_on_update_and_copied_on_renewal():
    suffix = uuid.uuid4().hex[:8]
    program_code = f"PGM-{suffix[:4].upper()}"
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": f"Code Lock {suffix}",
            "programmeName": "Code Lock XL",
            "treatyYear": 2027,
            "renewalPeriod": "AP27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "inceptionDate": "2027-04-01",
            "expiryDate": "2028-03-31",
            "profile": {
                "uniqueCode": f"RL-2027-C{suffix[:5].upper()}",
                "programCode": program_code,
                "brokerGroup": "Old Group",
            },
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    programme_id = body["programmeId"]
    unique_code = body["profile"]["uniqueCode"]
    assert body["profile"]["programCode"] == program_code
    renewed_id = None
    try:
        updated = client.put(
            f"/api/contracts/{programme_id}",
            json={"profile": {**body["profile"], "programCode": "PGM-CHANGED", "cedentCreditRating": "S&P AA-"}},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["profile"]["programCode"] == program_code
        assert updated.json()["profile"]["uniqueCode"] == unique_code
        assert updated.json()["profile"]["cedentCreditRating"] == "S&P AA-"

        partial = client.put(
            f"/api/contracts/{programme_id}",
            json={"profile": {"programCode": ""}},
        )
        assert partial.status_code == 200, partial.text
        assert partial.json()["profile"]["programCode"] == program_code

        broker = client.put(f"/api/contracts/{programme_id}", json={"broker": f"Sync Broker {suffix}"})
        assert broker.status_code == 200, broker.text
        assert broker.json()["broker"] == f"Sync Broker {suffix}"
        assert broker.json()["profile"]["brokerGroup"] == f"Sync Broker {suffix}"
        assert broker.json()["profile"]["programCode"] == program_code

        renewed = client.post(f"/api/contracts/{programme_id}/renew", json={"treatyYear": 2028, "renewalPeriod": "J28"})
        assert renewed.status_code == 200, renewed.text
        renewed_body = renewed.json()
        renewed_id = renewed_body["programmeId"]
        assert renewed_id != programme_id
        assert renewed_body["profile"]["programCode"] == program_code
        assert renewed_body["profile"]["uniqueCode"] != unique_code
        assert renewed_body["profile"]["uniqueCode"]
    finally:
        if renewed_id:
            _purge(renewed_id)
        _purge(programme_id)
