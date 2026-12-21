"""Programme broker is a single field, coalesced from legacy placing/closing names."""

from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import ContractRecord
from app.main import app
from app.services.contracts import coalesce_programme_broker

client = TestClient(app)


def _purge(programme_id: str) -> None:
    client.delete(f"/api/contracts/{programme_id}", params={"purgeCompletely": True, "forceBound": True})


def _create(**overrides):
    payload = {
        "cedentName": f"Broker Cedent {uuid.uuid4().hex[:6]}",
        "programmeName": "Broker Field XL",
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
        "simSetId": "sim-synth-cat-v1-100k",
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
    }
    payload.update(overrides)
    response = client.post("/api/contracts", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_coalesce_programme_broker_prefers_broker_then_placing_then_closing():
    assert coalesce_programme_broker("Aon", {"placing_broker": "Guy Carpenter", "closing_broker": "Howden"}) == "Aon"
    assert coalesce_programme_broker("", {"placingBroker": "Guy Carpenter", "closingBroker": "Howden"}) == "Guy Carpenter"
    assert coalesce_programme_broker("  ", {"closing_broker": "Howden"}) == "Howden"
    assert coalesce_programme_broker("", {}) == ""


def test_read_coalesces_legacy_closing_broker_when_contract_broker_is_blank():
    created = _create(broker="", profile={"closingBroker": "Howden Tiger", "pricingAnalyst": "Priya Pricing"})
    programme_id = created["programmeId"]
    try:
        assert created["broker"] == "Howden Tiger"
        listed = next(row for row in client.get("/api/contracts").json() if row["programmeId"] == programme_id)
        assert listed["broker"] == "Howden Tiger"
        dossier = client.get(f"/api/contracts/{programme_id}/dossier").json()["contract"]
        assert dossier["broker"] == "Howden Tiger"
        assert dossier["profile"]["pricingAnalyst"] == "Priya Pricing"
        assert dossier["simSetId"] == "sim-synth-cat-v1-100k"
    finally:
        _purge(programme_id)


def test_read_coalesces_legacy_placing_broker_from_stored_profile_json():
    created = _create(broker="Broker A")
    programme_id = created["programmeId"]
    try:
        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            assert rec is not None
            profile = json.loads(rec.profile_json or "{}")
            profile["placing_broker"] = "Guy Carpenter"
            rec.broker = ""
            rec.profile_json = json.dumps(profile)
            db.commit()
        loaded = client.get(f"/api/contracts/{programme_id}/dossier").json()["contract"]
        assert loaded["broker"] == "Guy Carpenter"
    finally:
        _purge(programme_id)


def test_saving_broker_writes_one_name_and_leaves_simulation_set_intact():
    created = _create(
        broker="",
        profile={"closingBroker": "Howden Tiger", "placingBroker": "Howden Tiger"},
        simSetId="sim-synth-cat-v1-100k",
    )
    programme_id = created["programmeId"]
    try:
        saved = client.put(
            f"/api/contracts/{programme_id}",
            json={
                "broker": "Gallagher Re",
                "underwriter": "Lead Underwriter",
                "profile": {
                    "pricingAnalyst": "Priya Pricing",
                    "brokerGroup": "Gallagher Re",
                },
            },
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["broker"] == "Gallagher Re"
        assert body["profile"]["brokerGroup"] == "Gallagher Re"
        assert body["profile"]["placingBroker"] == "Gallagher Re"
        assert body["profile"]["closingBroker"] == "Gallagher Re"
        assert body["profile"]["pricingAnalyst"] == "Priya Pricing"
        assert body["simSetId"] == "sim-synth-cat-v1-100k"
        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            assert rec is not None
            assert rec.broker == "Gallagher Re"
            assert rec.sim_set_id == "sim-synth-cat-v1-100k"
    finally:
        _purge(programme_id)
