"""The person on a business event is an address the server reads, plus an optional name."""

from __future__ import annotations

import inspect

import pytest
from fastapi.testclient import TestClient

from app.db import database as dbmod
from app.db.database import get_session, init_engine
from app.db.models import FundAssumptionChangeRecord, LineageManifestRecord
from app.main import app
from app.models.domain import BreadcrumbStep
from app.services import exports
from app.services.actor_identity import (
    ActorIdentity,
    client_address,
    set_request_identity,
    system_actor,
)
from app.services.audit_trail import search_audit
from app.services.lineage import LineageRegistry


@pytest.fixture
def isolated_db(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    dbmod._engine = None
    dbmod._SessionLocal = None
    init_engine(f"sqlite:///{tmp_path / 'actor.db'}")
    try:
        yield
    finally:
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def test_direct_connection_ignores_a_forged_forwarding_header():
    assert (
        client_address(
            peer="8.8.8.8",
            forwarded_for="1.1.1.1",
            connecting_ip="9.9.9.9",
        )
        == "8.8.8.8"
    )


def test_trusted_proxy_uses_the_rightmost_public_forwarded_address():
    assert client_address(peer="10.0.0.5", forwarded_for="1.1.1.1, 8.8.8.8") == "8.8.8.8"


def test_cloudflare_header_wins_over_a_spoofed_forwarded_list():
    assert (
        client_address(
            peer="10.0.0.5",
            forwarded_for="1.1.1.1",
            connecting_ip="2606:4700:4700::1111",
        )
        == "2606:4700:4700::1111"
    )


def test_ipv6_and_mapped_ipv4_are_normalised():
    assert client_address(peer="2606:4700:4700::1111") == "2606:4700:4700::1111"
    assert client_address(peer="::ffff:8.8.8.8") == "8.8.8.8"
    assert client_address(peer="not-an-address") is None


def test_loopback_is_the_local_caller_not_a_proxy():
    assert client_address(peer="127.0.0.1", forwarded_for="203.0.113.7") == "127.0.0.1"


def _fund_body() -> dict:
    return {
        "collateralYieldPct": 0.02,
        "managementFeePct": 0,
        "performanceFeePct": 0,
        "performanceHurdlePct": 0,
    }


def test_a_save_records_the_socket_address_and_needs_no_name(isolated_db):
    client = TestClient(app, client=("8.8.8.8", 50000))
    saved = client.put(
        "/api/settings/fund-assumptions",
        json=_fund_body(),
        headers={"X-Forwarded-For": "1.1.1.1", "CF-Connecting-IP": "9.9.9.9"},
    )
    assert saved.status_code == 200, saved.text
    row = saved.json()["history"][0]
    assert row["enteredName"] == ""
    assert row["actorAddress"] == "8.8.8.8"
    assert row["actorLabel"] == "IP 8.8.8.8"
    assert row["nameUnverified"] is False


def test_a_proxy_peer_keeps_the_appended_address_not_a_caller_prefix(isolated_db):
    client = TestClient(app, client=("10.0.0.5", 50000))
    saved = client.put(
        "/api/settings/fund-assumptions",
        json=_fund_body(),
        headers={"X-Forwarded-For": "1.1.1.1, 8.8.8.8"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["history"][0]["actorAddress"] == "8.8.8.8"
    cloudflare = TestClient(app, client=("10.0.0.5", 50000))
    overwritten = cloudflare.put(
        "/api/settings/fund-assumptions",
        json={**_fund_body(), "collateralYieldPct": 0.03},
        headers={"X-Forwarded-For": "1.1.1.1", "CF-Connecting-IP": "9.9.9.9"},
    )
    assert overwritten.json()["history"][0]["actorAddress"] == "9.9.9.9"


def test_an_optional_name_is_shown_unverified_beside_the_address(isolated_db):
    client = TestClient(app, client=("8.8.8.8", 50000))
    saved = client.put(
        "/api/settings/fund-assumptions",
        json=_fund_body(),
        headers={"X-Kraken-Actor-Name": "Alex Binder"},
    )
    row = saved.json()["history"][0]
    assert row["enteredName"] == "Alex Binder"
    assert row["actorAddress"] == "8.8.8.8"
    assert row["nameUnverified"] is True
    page = client.get("/api/audit/events", params={"name": "IP 8.8.8.8"})
    assert page.status_code == 200
    assert any(item["actorAddress"] == "8.8.8.8" for item in page.json()["items"])


def test_a_bad_name_is_rejected_and_writes_nothing(isolated_db):
    client = TestClient(app, client=("8.8.8.8", 50000))
    saved = client.put(
        "/api/settings/fund-assumptions",
        json=_fund_body(),
        headers={"X-Kraken-Actor-Name": "12345"},
    )
    assert saved.status_code == 422
    with get_session() as db:
        assert db.query(FundAssumptionChangeRecord).count() == 0


def test_a_get_with_a_bad_name_header_is_not_rejected(isolated_db):
    client = TestClient(app)
    loaded = client.get("/api/settings/fund-assumptions", headers={"X-Kraken-Actor-Name": "12345"})
    assert loaded.status_code == 200


def test_a_system_job_records_the_job_and_no_address(isolated_db):
    registry = LineageRegistry()
    with system_actor("Email intake"):
        manifest = registry.record_manifest(
            run_type="SUBMISSION_INTAKE_CONFIRM",
            input_hashes={},
            parameters={"actor_name": "should not stick"},
            output_payload={},
            breadcrumb=[BreadcrumbStep(entity_type="draft", entity_id="draft-1", label="Email")],
            actor_name="Alex Binder",
            summary="Email intake confirmed a draft",
        )
    with get_session() as db:
        row = db.get(LineageManifestRecord, manifest.manifest_id)
        assert row is not None
        assert row.system_job == "Email intake"
        assert row.actor_address is None
        assert row.actor_name is None


def test_a_routine_run_does_not_store_the_caller_address(isolated_db):
    token = set_request_identity(ActorIdentity(name="Alex Binder", address="203.0.113.7"))
    try:
        registry = LineageRegistry()
        manifest = registry.record_manifest(
            run_type="PORTFOLIO_ROLLUP",
            input_hashes={},
            parameters={},
            output_payload={},
            breadcrumb=[BreadcrumbStep(entity_type="book", entity_id="book-1", label="Rollup")],
            summary="Rolled the book",
        )
    finally:
        from app.services.actor_identity import reset_request_identity

        reset_request_identity(token)
    with get_session() as db:
        row = db.get(LineageManifestRecord, manifest.manifest_id)
        assert row is not None
        assert row.actor_address is None
        assert row.actor_name is None
        assert "203.0.113.7" not in (row.parameters_json or "")


def test_search_matches_an_address(isolated_db):
    token = set_request_identity(ActorIdentity(address="203.0.113.7"))
    try:
        registry = LineageRegistry()
        registry.record_manifest(
            run_type="SETTINGS_CHANGE",
            input_hashes={},
            parameters={},
            output_payload={},
            breadcrumb=[BreadcrumbStep(entity_type="settings", entity_id="fund", label="Fund")],
            summary="Saved fund assumptions",
        )
    finally:
        from app.services.actor_identity import reset_request_identity

        reset_request_identity(token)
    found = search_audit(name="ip 203.0.113.7")
    assert any(event.actor_address == "203.0.113.7" for event in found.items)


def test_client_exports_do_not_include_the_address():
    assert "actor_address" not in inspect.getsource(exports)
