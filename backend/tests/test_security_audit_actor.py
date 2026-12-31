"""A signed-in identity is the audit actor. A typed name never replaces it."""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import LineageManifestRecord
from app.main import app
from app.services.actor_identity import (
    ActorIdentity,
    reset_request_identity,
    set_request_identity,
)
from app.services.audit_trail import actor_display
from app.services.lineage import LineageRegistry

client = TestClient(app)

PROXY_SECRET = "sec-audit-proxy-secret-5f1c2e9a7b3d"
ALICE = "alice.junior@corp.com"
NO_LOGIN = "There is no login"


@pytest.fixture(autouse=True)
def _remove_programmes_created_here():
    before = {row["programmeId"] for row in client.get("/api/contracts").json()}
    yield
    for row in client.get("/api/contracts").json():
        if row["programmeId"] not in before:
            client.delete(
                f"/api/contracts/{row['programmeId']}",
                params={"purgeCompletely": True, "forceBound": True},
            )


def _create_deal(name: str) -> dict:
    """Made in developer mode, before the test turns sign-in on."""
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": f"{name} Mutual",
            "programmeName": f"{name} Tower",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "status": "QUOTED",
            "limit": 20.0,
            "attachment": 20.0,
            "depositPremium": 4.0,
            "layers": [
                {"layerCode": "L1", "name": "Working", "limit": 20.0, "attachment": 20.0, "depositPremium": 4.0, "signedLine": 0.5},
            ],
        },
    )
    assert created.status_code == 200, created.text
    return created.json()


def _sso(monkeypatch: pytest.MonkeyPatch, user: str = ALICE) -> dict[str, str]:
    monkeypatch.setenv("KRAKEN_AUTH_MODE", "trusted_proxy")
    monkeypatch.setenv("KRAKEN_AUTH_PROXY_SECRET", PROXY_SECRET)
    monkeypatch.delenv("KRAKEN_TRUSTED_PROXY_CIDRS", raising=False)
    monkeypatch.delenv("KRAKEN_AUTH_USER_HEADER", raising=False)
    return {"X-Kraken-Proxy-Secret": PROXY_SECRET, "X-Auth-Request-User": user}


def _api_keys(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, str]]:
    headers: dict[str, dict[str, str]] = {}
    entries = []
    for key_id, scopes in (("sec-write", ["read", "compute", "write"]), ("sec-admin", ["admin"])):
        token = f"krk_{key_id}_" + secrets.token_urlsafe(24)
        entries.append(
            {
                "id": key_id,
                "keySha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
                "scopes": scopes,
                "enabled": True,
            }
        )
        headers[key_id] = {"X-API-Key": token}
    monkeypatch.setenv("KRAKEN_AUTH_MODE", "api_key")
    monkeypatch.setenv("KRAKEN_API_KEYS_JSON", json.dumps(entries))
    monkeypatch.delenv("KRAKEN_API_KEYS_FILE", raising=False)
    return headers


def _events(headers: dict[str, str], **params) -> list[dict]:
    res = client.get("/api/audit/events", params=params, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["items"]


def _stored(manifest_id: str) -> tuple[str | None, str, dict]:
    with get_session() as db:
        rec = db.get(LineageManifestRecord, manifest_id)
        assert rec is not None
        return rec.actor_name, rec.actor, json.loads(rec.parameters_json)


def _claim_body(programme_id: str, **extra) -> dict:
    return {
        "claimNo": f"SEC-{uuid.uuid4().hex[:8]}",
        "programmeId": programme_id,
        "eventName": "Security Probe Storm",
        "occurrenceDatetime": "2027-09-01T00:00:00Z",
        "regionPerilKey": "US-FL-HU",
        "groundUpLoss": 12.5,
        **extra,
    }


@pytest.mark.parametrize("user", [ALICE, "alice_junior", "a.b+uw@corp.example"])
def test_sso_email_identity_can_save_a_setting_and_is_recorded_verified(monkeypatch, user):
    headers = _sso(monkeypatch, user)
    key = f"sec-audit-{uuid.uuid4().hex[:8]}"
    try:
        saved = client.put(f"/api/preferences/{key}", json={"value": {"marker": key}}, headers=headers)
        assert saved.status_code == 200, saved.text

        rows = [row for row in _events(headers, eventType="SETTINGS_CHANGE", name=user) if key in row["summary"]]
        assert len(rows) == 1
        row = rows[0]
        assert row["actorName"] == user
        assert row["actorLabel"] == user
        assert row["nameUnverified"] is False
        assert "verified" in row["nameNote"] and "single sign-on" in row["nameNote"]
        assert NO_LOGIN not in row["nameNote"]

        actor_name, actor, params = _stored(row["eventId"])
        assert actor_name == user
        assert actor == user
        assert params["actor_verified"] is True
        assert params["actor_source"] == "sso"
    finally:
        client.delete(f"/api/preferences/{key}", headers=headers)


def test_sso_email_identity_can_edit_a_contract(monkeypatch):
    pid = _create_deal("SsoEdit")["programmeId"]
    headers = _sso(monkeypatch)

    # A typed name in the sidebar header is ignored once a person is signed in.
    edited = client.put(
        f"/api/contracts/{pid}",
        json={"broker": "Verified Broker Ltd"},
        headers={**headers, "X-Kraken-Actor-Name": "Bob Boss"},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["broker"] == "Verified Broker Ltd"

    row = _events(headers, programmeId=pid, eventType="DEAL_EDIT")[0]
    assert row["actorName"] == ALICE
    assert row["nameUnverified"] is False
    assert NO_LOGIN not in row["nameNote"]
    assert "Bob Boss" not in json.dumps(row)


def test_sso_requests_without_the_proxy_secret_are_still_refused(monkeypatch):
    pid = _create_deal("SsoSpoof")["programmeId"]
    headers = _sso(monkeypatch)
    spoofed = client.put(
        f"/api/contracts/{pid}",
        json={"broker": "Spoofed Broker"},
        headers={"X-Auth-Request-User": ALICE},
    )
    assert spoofed.status_code == 401
    assert _events(headers, programmeId=pid, eventType="DEAL_EDIT") == []


def test_api_key_actor_can_make_audited_writes(monkeypatch):
    pid = _create_deal("KeyWrite")["programmeId"]
    keys = _api_keys(monkeypatch)
    write, admin = keys["sec-write"], keys["sec-admin"]

    assert client.put(f"/api/contracts/{pid}", json={"broker": "Nobody"}).status_code == 401

    edited = client.put(f"/api/contracts/{pid}", json={"broker": "Key Broker Ltd"}, headers=write)
    assert edited.status_code == 200, edited.text
    row = _events(write, programmeId=pid, eventType="DEAL_EDIT")[0]
    assert row["actorName"] == "api:sec-write"
    assert row["nameUnverified"] is False
    assert row["nameNote"].startswith("API key, verified.")
    assert NO_LOGIN not in row["nameNote"]
    _name, _actor, params = _stored(row["eventId"])
    assert params["actor_verified"] is True
    assert params["actor_source"] == "api_key"

    claim = client.post("/api/claims", json=_claim_body(pid), headers=write)
    assert claim.status_code == 200, claim.text
    assert _events(write, programmeId=pid, eventType="CLAIM_EDIT")[0]["actorName"] == "api:sec-write"

    key = f"sec-audit-{uuid.uuid4().hex[:8]}"
    try:
        saved = client.put(f"/api/preferences/{key}", json={"value": {"marker": key}}, headers=admin)
        assert saved.status_code == 200, saved.text
        rows = [r for r in _events(admin, eventType="SETTINGS_CHANGE", name="api:sec-admin") if key in r["summary"]]
        assert len(rows) == 1 and rows[0]["nameUnverified"] is False
    finally:
        client.delete(f"/api/preferences/{key}", headers=admin)


def test_a_body_name_cannot_replace_the_signed_in_identity_on_bind(monkeypatch):
    deal = _create_deal("BindActor")
    pid = deal["programmeId"]
    layer = client.get(f"/api/contracts/{pid}/layers").json()[0]
    authorised = client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": layer["nodeId"], "status": "FIRM_ORDER"}]},
    )
    assert authorised.status_code == 200, authorised.text

    headers = _sso(monkeypatch)
    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [layer["nodeId"]], "actorName": "Bob Boss"},
        headers={**headers, "X-Kraken-Actor-Name": "Bob Boss"},
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["contract"]["status"] == "BOUND"

    actor_name, actor, params = _stored(bound.json()["bindManifestId"])
    assert actor_name == ALICE
    assert actor == ALICE
    assert params["actor_name"] == ALICE
    assert params["actor_verified"] is True
    assert params["actor_source"] == "sso"

    row = _events(headers, programmeId=pid, eventType="DEAL_BIND")[0]
    assert row["actorName"] == ALICE
    assert row["actorLabel"] == ALICE
    assert row["nameUnverified"] is False
    assert _events(headers, programmeId=pid, name="Bob Boss") == []


def test_a_bind_with_no_typed_name_is_still_attributed_when_signed_in(monkeypatch):
    deal = _create_deal("BindNoName")
    pid = deal["programmeId"]
    layer = client.get(f"/api/contracts/{pid}/layers").json()[0]
    client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": layer["nodeId"], "status": "FIRM_ORDER"}]},
    )
    headers = _sso(monkeypatch)
    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [layer["nodeId"]], "actorName": ""},
        headers=headers,
    )
    assert bound.status_code == 200, bound.text
    actor_name, _actor, params = _stored(bound.json()["bindManifestId"])
    assert actor_name == ALICE
    assert params["actor_verified"] is True


def test_a_body_name_cannot_replace_the_signed_in_identity_on_a_claim(monkeypatch):
    pid = _create_deal("ClaimActor")["programmeId"]
    headers = _sso(monkeypatch)

    created = client.post("/api/claims", json=_claim_body(pid, enteredName="Bob Boss"), headers=headers)
    assert created.status_code == 200, created.text
    claim_id = created.json()["claimId"]
    revised = client.post(
        f"/api/claims/{claim_id}/revise",
        json={"groundUpLoss": 20.0, "status": "CASE_RESERVE", "note": "revised", "enteredName": "Bob Boss"},
        headers=headers,
    )
    assert revised.status_code == 200, revised.text
    deleted = client.delete(f"/api/claims/{claim_id}", params={"enteredName": "Bob Boss"}, headers=headers)
    assert deleted.status_code == 200, deleted.text

    rows = _events(headers, programmeId=pid, eventType="CLAIM_EDIT")
    assert len(rows) == 3
    for row in rows:
        assert row["actorName"] == ALICE
        assert row["actorLabel"] == ALICE
        assert row["nameUnverified"] is False
        # The typed name is kept, apart, and is called unverified.
        assert "Bob Boss" in row["nameNote"] and "not verified" in row["nameNote"]
        actor_name, actor, params = _stored(row["eventId"])
        assert actor_name == ALICE
        assert actor == ALICE
        assert params["typed_name_unverified"] == "Bob Boss"
    assert _events(headers, programmeId=pid, name="Bob Boss") == []


def test_a_typed_name_in_developer_mode_stays_typed_and_unverified():
    pid = _create_deal("DevTyped")["programmeId"]
    created = client.post("/api/claims", json=_claim_body(pid, enteredName="Bob Boss"))
    assert created.status_code == 200, created.text
    row = _events({}, programmeId=pid, eventType="CLAIM_EDIT")[0]
    assert row["actorName"] == "Bob Boss"
    assert row["nameUnverified"] is True
    assert NO_LOGIN in row["nameNote"]


def _record(registry: LineageRegistry, **kwargs):
    return registry.record_manifest(
        input_hashes={},
        output_payload={"ok": True},
        breadcrumb=[],
        **kwargs,
    )


def test_a_caller_cannot_mark_its_own_typed_name_as_verified():
    registry = LineageRegistry(persist=False)
    forged = {"actor_name": "Bob Boss", "actor_verified": True, "actor_source": "sso"}
    for identity in (None, ActorIdentity(name="Bob Boss", address="8.8.8.8")):
        token = set_request_identity(identity) if identity is not None else None
        try:
            manifest = _record(registry, run_type="CLAIM_EDIT", parameters=dict(forged))
        finally:
            if token is not None:
                reset_request_identity(token)
        assert manifest.parameters["actor_verified"] is False
        assert manifest.parameters["actor_source"] == "entered"
        _name, _label, unverified, note = actor_display("Bob Boss", manifest.actor, manifest.parameters)
        assert unverified is True
        assert NO_LOGIN in note


def test_a_self_typed_name_still_has_to_be_a_name():
    registry = LineageRegistry(persist=False)
    token = set_request_identity(ActorIdentity(name=None, address="8.8.8.8"))
    try:
        with pytest.raises(ValueError):
            _record(registry, run_type="CLAIM_EDIT", parameters={}, actor_name="bob@corp.com")
        with pytest.raises(ValueError):
            _record(registry, run_type="CLAIM_EDIT", parameters={}, actor_name="api:sec-admin")
    finally:
        reset_request_identity(token)


def test_a_signed_in_calculation_run_records_who_ran_it():
    registry = LineageRegistry(persist=False)
    token = set_request_identity(ActorIdentity(name="api:pricing-bot", address="8.8.8.8", verified=True))
    try:
        manifest = _record(registry, run_type="DAG_EVAL", parameters={"programme_id": "prog-x"})
    finally:
        reset_request_identity(token)
    assert manifest.actor == "api:pricing-bot"
    assert manifest.parameters["actor_verified"] is True
    assert manifest.parameters["actor_source"] == "api_key"

    # With nobody signed in, a calculation run names nobody, as before.
    anonymous = _record(registry, run_type="DAG_EVAL", parameters={"programme_id": "prog-x"})
    assert anonymous.actor == "not recorded"
    assert "actor_verified" not in anonymous.parameters
