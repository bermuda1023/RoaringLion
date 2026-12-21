"""Audit trail: business events, paging, immutability, and a large history."""

from __future__ import annotations

import time
import tracemalloc
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, inspect, text

from app.db import database as dbmod
from app.db.database import init_engine
from app.db.models import LineageManifestRecord
from app.main import app


@pytest.fixture
def isolated_db(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    dbmod._engine = None
    dbmod._SessionLocal = None
    init_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    try:
        yield
    finally:
        if dbmod._engine is not None:
            dbmod._engine.dispose()
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def _client():
    return TestClient(app)


def _create_deal(client: TestClient, name: str) -> dict:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": f"{name} Mutual",
            "programmeName": f"{name} Tower",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "status": "QUOTED",
            "limit": 40.0,
            "attachment": 20.0,
            "depositPremium": 6.0,
            "layers": [
                {"layerCode": "L1", "name": "Working", "limit": 20.0, "attachment": 20.0, "depositPremium": 4.0, "signedLine": 0.5},
            ],
        },
    )
    assert created.status_code == 200, created.text
    return created.json()


def _events(client: TestClient, **params) -> dict:
    response = client.get("/api/audit/events", params={"limit": 50, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_bind_edit_and_setting_are_business_events(isolated_db):
    client = _client()
    deal = _create_deal(client, "AuditBind")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    working = layers[0]
    saved = client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": working["nodeId"], "status": "FIRM_ORDER"}]},
    )
    assert saved.status_code == 200, saved.text
    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Alex Binder"},
    )
    assert bound.status_code == 200, bound.text

    version = bound.json()["contract"]["version"]
    renamed = client.put(
        f"/api/contracts/{pid}",
        json={"broker": "Audit Broker", "expectedVersion": version},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["broker"] == "Audit Broker"

    pref = client.put("/api/preferences/desk-audit-note", json={"value": {"note": "saved from the test"}})
    assert pref.status_code == 200, pref.text

    fund = client.put(
        "/api/settings/fund-assumptions",
        json={
            "collateralYieldPct": 0.01,
            "managementFeePct": 0,
            "performanceFeePct": 0,
            "performanceHurdlePct": 0,
            "enteredName": "Fund Clerk",
        },
    )
    assert fund.status_code == 200, fund.text

    deal_page = _events(client, programmeId=pid, group="business")
    kinds = {item["eventType"] for item in deal_page["items"]}
    assert "DEAL_BIND" in kinds
    assert "DEAL_EDIT" in kinds or "AMEND" in kinds
    assert "DEAL_CREATE" in kinds
    bind = next(item for item in deal_page["items"] if item["eventType"] == "DEAL_BIND")
    assert bind["actorLabel"] == "Alex Binder"
    assert bind["nameUnverified"] is True
    assert "unverified" in bind["nameNote"].lower()
    assert bind["before"]["status"] != bind["after"]["status"]
    edit = next(item for item in deal_page["items"] if item["eventType"] in {"DEAL_EDIT", "AMEND"})
    assert edit["actorLabel"] == "not recorded"
    assert edit["nameUnverified"] is False
    assert "broker" in (edit["before"] or {})
    assert edit["after"]["broker"] == "Audit Broker"

    other = _create_deal(client, "OtherDeal")
    other_page = _events(client, programmeId=other["programmeId"], group="business")
    assert all(item["programmeId"] == other["programmeId"] for item in other_page["items"])
    assert all(item["eventType"] != "DEAL_BIND" for item in other_page["items"])

    named = _events(client, group="business", name="Alex Binder")
    assert any(item["eventId"] == bind["eventId"] for item in named["items"])

    settings = _events(client, group="business", eventType="SETTINGS_CHANGE")
    sources = {item["source"] for item in settings["items"] if "Fund" in (item["actorLabel"] or "") or "desk-audit" in item["summary"]}
    fund_rows = [item for item in settings["items"] if item["actorLabel"] == "Fund Clerk"]
    assert len(fund_rows) == 1
    assert fund_rows[0]["source"] == "fund_assumptions"
    pref_rows = [item for item in settings["items"] if "desk-audit-note" in item["summary"]]
    assert len(pref_rows) == 1
    assert pref_rows[0]["source"] == "lineage"
    assert sources


def test_page_view_does_not_add_a_business_event(isolated_db):
    client = _client()
    deal = _create_deal(client, "PageView")
    pid = deal["programmeId"]
    before = _events(client, programmeId=pid, group="business")["total"]
    first = client.get(f"/api/programmes/{pid}/exposure-lineage")
    second = client.get(f"/api/programmes/{pid}/exposure-lineage")
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["manifestId"]
    assert first.json()["manifestId"] == second.json()["manifestId"]
    after = _events(client, programmeId=pid, group="business")
    assert after["total"] == before
    routine = _events(client, programmeId=pid, group="routine", eventType="EXPOSURE_LINEAGE")
    assert routine["total"] == 1


def test_failed_bind_writes_no_bind_record(isolated_db, monkeypatch):
    client = _client()
    deal = _create_deal(client, "LockFail")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    working = layers[0]
    assert client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": working["nodeId"], "status": "FIRM_ORDER"}]},
    ).status_code == 200

    def boom(*_args, **_kwargs):
        raise RuntimeError("recipe lock failed")

    monkeypatch.setattr("app.services.cat_model_recipes.lock_programme_recipe_at_bind", boom)
    refused = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Should Not Stick"},
    )
    assert refused.status_code >= 400
    assert client.get(f"/api/programmes/{pid}").json()["status"] == "QUOTED"
    page = _events(client, programmeId=pid, group="business", eventType="DEAL_BIND")
    assert page["total"] == 0
    named = _events(client, group="business", name="Should Not Stick")
    assert named["total"] == 0


def test_business_records_cannot_be_changed_through_the_api(isolated_db):
    client = _client()
    deal = _create_deal(client, "Immutable")
    page = _events(client, programmeId=deal["programmeId"], group="business", eventType="DEAL_CREATE")
    assert page["total"] >= 1
    event_id = page["items"][0]["eventId"]
    assert client.put(f"/api/audit/events/{event_id}", json={"summary": "rewritten"}).status_code == 405
    assert client.delete(f"/api/audit/events/{event_id}").status_code == 405
    assert client.post("/api/audit/events", json={"summary": "invented"}).status_code == 405
    assert client.delete(f"/api/lineage/manifests/{event_id}").status_code == 405
    again = _events(client, programmeId=deal["programmeId"], group="business", eventType="DEAL_CREATE")
    assert again["items"][0]["eventId"] == event_id
    assert again["items"][0]["summary"] != "rewritten"


def test_secrets_are_not_stored_on_a_settings_event(isolated_db):
    client = _client()
    secret = "sk-live-secret-value-123456"
    saved = client.put("/api/preferences/mail-audit", json={"value": {"apiKey": secret, "host": "mail.example"}})
    assert saved.status_code == 200, saved.text
    page = _events(client, group="business", eventType="SETTINGS_CHANGE")
    match = next(item for item in page["items"] if "mail-audit" in item["summary"])
    dumped = str(match["before"]) + str(match["after"])
    assert secret not in dumped
    assert "mail.example" in dumped


def test_history_of_one_hundred_thousand_stays_paged(isolated_db):
    now = datetime.now(timezone.utc)
    rows = [
        {
            "manifest_id": f"man-bulk-{index:06d}",
            "run_type": "PORTFOLIO_ROLLUP",
            "created_at": now,
            "actor": "",
            "engine_version": "test",
            "input_hashes_json": "{}",
            "parameters_json": "{}",
            "output_hash": f"{index:032d}"[-32:],
            "breadcrumb_json": "[]",
            "category": "routine",
            "programme_id": "bulk",
            "layer_id": None,
            "layers_json": None,
            "actor_name": None,
            "summary": "Portfolio rollup",
            "before_json": None,
            "after_json": None,
        }
        for index in range(100_000)
    ]
    rows.append(
        {
            "manifest_id": "man-bulk-business",
            "run_type": "DEAL_BIND",
            "created_at": now,
            "actor": "",
            "engine_version": "test",
            "input_hashes_json": "{}",
            "parameters_json": '{"actor_name": "Speed Tester"}',
            "output_hash": "business-row",
            "breadcrumb_json": "[]",
            "category": "business",
            "programme_id": "deal-speed",
            "layer_id": "layer-1",
            "layers_json": '["layer-1"]',
            "actor_name": "Speed Tester",
            "summary": "Layers bound",
            "before_json": '{"status": "QUOTED"}',
            "after_json": '{"status": "BOUND"}',
        }
    )
    engine = dbmod._engine
    with engine.begin() as conn:
        for start in range(0, len(rows), 2000):
            conn.execute(insert(LineageManifestRecord), rows[start : start + 2000])

    from app.services.audit_trail import search_audit

    tracemalloc.start()
    started = time.perf_counter()
    page = search_audit(group="routine", limit=50, offset=0)
    elapsed = time.perf_counter() - started
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert page.total >= 100_000
    assert len(page.items) == 50
    assert elapsed < 5
    assert peak < 40_000_000

    found = search_audit(group="business", programme_id="deal-speed", name="Speed Tester", limit=50)
    assert found.total == 1
    assert found.items[0].actor_label == "Speed Tester"
    assert found.items[0].before == {"status": "QUOTED"}


def test_a_status_change_rewrites_open_layers_in_one_event(isolated_db):
    client = _client()
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Cascade Mutual",
            "programmeName": "Cascade Tower",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "status": "AUTHORIZED",
            "limit": 40.0,
            "attachment": 20.0,
            "depositPremium": 6.0,
            "layers": [
                {"layerCode": "L1", "name": "Working", "limit": 20.0, "attachment": 20.0, "depositPremium": 4.0, "signedLine": 0.5},
                {"layerCode": "L2", "name": "Top", "limit": 20.0, "attachment": 40.0, "depositPremium": 2.0, "signedLine": 0.5},
            ],
        },
    )
    assert created.status_code == 200, created.text
    deal = created.json()
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert {row["layerCode"]: row["status"] for row in layers} == {"L1": "AUTHORIZED", "L2": "AUTHORIZED"}

    top = next(row for row in layers if row["layerCode"] == "L2")
    marked = client.put(
        f"/api/contracts/{pid}/layers",
        json={"expectedVersion": deal["version"], "layers": [{"nodeId": top["nodeId"], "status": "DECLINED"}]},
    )
    assert marked.status_code == 200, marked.text
    current = client.get(f"/api/programmes/{pid}").json()
    moved = client.put(
        f"/api/contracts/{pid}",
        json={"status": "FIRM_ORDER", "expectedVersion": current["version"]},
    )
    assert moved.status_code == 200, moved.text
    assert {row["layerCode"]: row["status"] for row in client.get(f"/api/contracts/{pid}/layers").json()} == {
        "L1": "FIRM_ORDER",
        "L2": "DECLINED",
    }
    status_events = _events(client, programmeId=pid, group="business", eventType="STATUS_CHANGE")
    assert status_events["total"] == 1
    event = status_events["items"][0]
    assert event["before"]["status"] == "AUTHORIZED"
    assert event["after"]["status"] == "FIRM_ORDER"
    assert list(event["after"]["layers"].values()) == ["FIRM_ORDER"]
    assert top["nodeId"] not in event["after"]["layers"]

    working = next(row for row in client.get(f"/api/contracts/{pid}/layers").json() if row["layerCode"] == "L1")
    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Alex Binder", "expectedVersion": moved.json()["version"]},
    )
    assert bound.status_code == 200, bound.text
    refused = client.put(
        f"/api/contracts/{pid}",
        json={"status": "DECLINED", "expectedVersion": bound.json()["contract"]["version"]},
    )
    assert refused.status_code == 422, refused.text
    assert "bound layers" in refused.json()["detail"]
    assert client.get(f"/api/programmes/{pid}").json()["status"] == "BOUND"

    released = client.put(
        f"/api/contracts/{pid}",
        json={"status": "QUOTED", "expectedVersion": bound.json()["contract"]["version"]},
    )
    assert released.status_code == 200, released.text
    assert {row["layerCode"]: row["status"] for row in client.get(f"/api/contracts/{pid}/layers").json()} == {
        "L1": "QUOTED",
        "L2": "DECLINED",
    }
    unbound = _events(client, programmeId=pid, group="business", eventType="UNBIND")
    assert unbound["total"] == 1
    assert list(unbound["items"][0]["after"]["layers"].values()) == ["QUOTED"]


def test_alembic_adds_audit_columns_on_sqlite_and_an_existing_database(tmp_path):
    from alembic import command
    from alembic.config import Config

    url = f"sqlite:///{tmp_path / 'migrate.db'}"
    cfg = Config(str(__import__("pathlib").Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    import os

    previous = os.environ.get("ROARING_LION_DB_URL")
    os.environ["ROARING_LION_DB_URL"] = url
    try:
        command.upgrade(cfg, "0001")
        from sqlalchemy import create_engine

        engine = create_engine(url)
        names = {col["name"] for col in inspect(engine).get_columns("lineage_manifests")}
        assert "category" not in names
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO lineage_manifests (manifest_id, run_type, created_at, actor, engine_version, "
                    "input_hashes_json, parameters_json, output_hash, breadcrumb_json) "
                    "VALUES ('old-bind', 'DEAL_BIND', :created, 'underwriter', '0', '{}', "
                    "'{\"programme_id\": \"old-deal\", \"actor_name\": \"Pat Binder\"}', 'abc', '[]')"
                ),
                {"created": datetime.now(timezone.utc)},
            )
        command.upgrade(cfg, "head")
        names = {col["name"] for col in inspect(engine).get_columns("lineage_manifests")}
        assert {"category", "programme_id", "actor_name", "before_json", "after_json"} <= names
        with engine.connect() as conn:
            stored = conn.execute(
                text(
                    "SELECT category, programme_id, actor_name, actor FROM lineage_manifests "
                    "WHERE manifest_id = 'old-bind'"
                )
            ).one()
        assert stored.category == "business"
        assert stored.programme_id == "old-deal"
        assert stored.actor_name == "Pat Binder"
        assert stored.actor == "underwriter"
        engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("ROARING_LION_DB_URL", None)
        else:
            os.environ["ROARING_LION_DB_URL"] = previous
