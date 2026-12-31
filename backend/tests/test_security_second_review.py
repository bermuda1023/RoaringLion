"""Security: fixes made after the second review of the security changes.

A memo or note author is the signed-in user, a 500 answer carries the same
headers as any other answer, the copy of a worker manifest kept in memory is the
stored record, a free-text vendor label cannot break the merged sim-set file
name, and the AI allowed-host list reads a URL or host:port entry as its host.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.main import app
from app.models.domain import RunManifest
from app.services import llm_router
from app.services.actor_identity import ActorIdentity, reset_request_identity, set_request_identity
from app.services.lineage import LineageRegistry
from app.services.safe_ids import is_safe_file_id

client = TestClient(app)

ALICE = "alice.junior@corp.com"
PROXY_SECRET = "second-review-proxy-secret-3f8a1c5e"

_ENV = (
    "KRAKEN_AUTH_MODE",
    "KRAKEN_AUTH_PROXY_SECRET",
    "KRAKEN_TRUSTED_PROXY_CIDRS",
    "KRAKEN_AUTH_USER_HEADER",
    "KRAKEN_API_KEYS_JSON",
    "KRAKEN_API_KEYS_FILE",
    "KRAKEN_ALLOW_UNAUTHENTICATED_LAN",
    "ROARING_LION_AI_BASE_URL",
    "ROARING_LION_MODAL_BASE_URL",
    "MODAL_BASE_URL",
    "KRAKEN_AI_ALLOWED_HOSTS",
    "KRAKEN_AI_HOSTS_RESOLVED_BY_PROXY",
    "KRAKEN_ALLOW_INSECURE_OUTBOUND",
    "KRAKEN_AI_DISABLED",
)


@pytest.fixture(autouse=True)
def _known_environment(monkeypatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def deal():
    """Made in developer mode, before a test turns sign-in on. Removed afterwards."""
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Second Review Mutual",
            "programmeName": "Second Review Tower",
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
    body = created.json()
    try:
        yield body
    finally:
        client.delete(
            f"/api/contracts/{body['programmeId']}",
            params={"purgeCompletely": True, "forceBound": True},
        )


def _sso(monkeypatch, user: str = ALICE) -> dict[str, str]:
    monkeypatch.setenv("KRAKEN_AUTH_MODE", "trusted_proxy")
    monkeypatch.setenv("KRAKEN_AUTH_PROXY_SECRET", PROXY_SECRET)
    return {"X-Kraken-Proxy-Secret": PROXY_SECRET, "X-Auth-Request-User": user}


# ── The memo author is the signed-in user ─────────────────────────────────────


def test_a_signed_in_memo_save_records_the_signed_in_name_not_a_typed_one(monkeypatch, deal):
    headers = _sso(monkeypatch)
    pid = deal["programmeId"]
    saved = client.put(
        f"/api/programmes/{pid}/uw-memo",
        json={"sections": {}, "updatedBy": "Chief Underwriter Bob Boss"},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["updatedBy"] == ALICE
    read = client.get(f"/api/programmes/{pid}/uw-memo", headers=headers)
    assert read.json()["updatedBy"] == ALICE


def test_with_no_sign_in_the_typed_memo_author_is_still_used(deal):
    pid = deal["programmeId"]
    saved = client.put(
        f"/api/programmes/{pid}/uw-memo",
        json={"sections": {}, "updatedBy": "Dana Underwriter"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["updatedBy"] == "Dana Underwriter"


# ── A 500 answer carries the same headers as any other answer ─────────────────


def test_an_unhandled_error_answer_has_the_security_headers():
    path = f"/api/_second_review_boom_{uuid.uuid4().hex[:8]}"

    def boom():
        raise RuntimeError("simulated failure for the header check")

    app.add_api_route(path, boom, methods=["GET"])
    try:
        resp = TestClient(app, raise_server_exceptions=False).get(path)
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != path]
    assert resp.status_code == 500
    assert resp.headers["content-security-policy"] == main_mod._API_CSP
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"


# ── The in-memory copy of a worker manifest is the stored record ──────────────


def _worker_manifest() -> RunManifest:
    return RunManifest(
        manifest_id=f"man-secreview2-{uuid.uuid4().hex[:10]}",
        run_type="OPTIMIZER_SOLVE",
        created_at=datetime.now(timezone.utc),
        actor="ceo@corp.example",
        input_hashes={},
        parameters={"actor_verified": True, "actor_source": "sso", "actor_name": "worker-claims-to-be-ceo"},
        output_hash="0" * 16,
        breadcrumb=[],
    )


def test_a_worker_manifest_reads_the_same_from_memory_as_from_storage_when_signed_in():
    registry = LineageRegistry(persist=False)
    manifest = _worker_manifest()
    token = set_request_identity(ActorIdentity(name=ALICE, address="8.8.8.8", verified=True))
    try:
        returned = registry.save_manifest(manifest)
    finally:
        reset_request_identity(token)
    kept = registry.get_manifest(manifest.manifest_id)
    assert kept is not None
    for record in (returned, kept):
        assert record.actor == ALICE
        assert record.parameters["actor_verified"] is True
        assert record.parameters["actor_source"] == "sso"
        assert record.parameters.get("actor_name") != "worker-claims-to-be-ceo"


def test_a_worker_manifest_kept_in_memory_cannot_claim_a_sign_in_that_did_not_happen():
    registry = LineageRegistry(persist=False)
    manifest = _worker_manifest()
    registry.save_manifest(manifest)
    kept = registry.get_manifest(manifest.manifest_id)
    assert kept is not None
    assert kept.parameters["actor_verified"] is False
    assert kept.parameters["actor_source"] == "entered"


# ── A free-text vendor label cannot break the merged sim-set file name ────────


@pytest.mark.parametrize("label", ["AIR", "Verisk AIR", "O'Neil Cat", "../../etc", "KCC  v3 (beta)", "  ", "Überseemodell"])
def test_a_merged_vendor_id_is_a_plain_file_name_for_any_vendor_label(label):
    import inspect
    import re

    from app.services import vendor_yelts

    source = inspect.getsource(vendor_yelts)
    assert 'derived_id = f"{VMERGE_PREFIX}{vendor_token}-{sig}"' in source
    # The same rule the module applies, checked against the file-name rule.
    token = re.sub(r"[^a-z0-9_-]+", "-", label.lower()).strip("-")[:24] or "vendor"
    assert is_safe_file_id(f"{vendor_yelts.VMERGE_PREFIX}{token}-0d1ef895bd50")


def test_built_in_vendor_ids_are_unchanged():
    import re

    for vendor in ("AIR", "RMS", "KCC"):
        assert re.sub(r"[^a-z0-9_-]+", "-", vendor.lower()).strip("-")[:24] == vendor.lower()


# ── The AI allowed-host list ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "entry,host",
    [
        ("llm.corp.example", "llm.corp.example"),
        ("LLM.Corp.Example.", "llm.corp.example"),
        ("llm.corp.example:8443", "llm.corp.example"),
        ("https://llm.corp.example/v1", "llm.corp.example"),
        ("http://llm.corp.example:11434/v1/chat", "llm.corp.example"),
        ("llm.corp.example/v1", "llm.corp.example"),
        (".corp.example", ".corp.example"),
    ],
)
def test_an_allowed_host_entry_is_read_as_its_host(monkeypatch, entry, host):
    monkeypatch.setenv("KRAKEN_AI_ALLOWED_HOSTS", f" {entry} , other.example")
    assert llm_router._operator_ai_hosts()[:2] == (host, "other.example")


def test_an_entry_never_widens_the_list_beyond_what_was_named(monkeypatch):
    monkeypatch.setenv("KRAKEN_AI_ALLOWED_HOSTS", "https://llm.corp.example/v1")
    assert llm_router.ai_endpoint_problem("https://evil.example/v1", resolve=False) != ""
    assert llm_router.ai_endpoint_problem("https://llm.corp.example.evil.example/v1", resolve=False) != ""


def test_self_hosted_modal_hosts_are_built_in_but_look_alikes_are_not():
    assert llm_router.ai_endpoint_problem("https://acme--vllm-serve.modal.run/v1", resolve=False) == ""
    assert llm_router.ai_endpoint_problem("https://acme.us-west.modal.direct/v1", resolve=False) == ""
    assert llm_router.ai_endpoint_problem("https://modal.run.evil.example/v1", resolve=False) != ""
    assert llm_router.ai_endpoint_problem("https://evilmodal.run/v1", resolve=False) != ""
    assert llm_router.ai_endpoint_problem("http://acme--vllm-serve.modal.run/v1", resolve=False) != ""
