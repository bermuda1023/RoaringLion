"""The API serves no data unless a sign-in mode is set or an operator has said, explicitly, to run open."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.main import CONTRACT_STORE, app

client = TestClient(app)

_AUTH_ENV = (
    "KRAKEN_AUTH_MODE",
    "KRAKEN_DEV_NO_AUTH",
    "KRAKEN_ALLOW_UNAUTHENTICATED_LAN",
    "KRAKEN_API_KEYS_JSON",
    "KRAKEN_API_KEYS_FILE",
    "KRAKEN_AUTH_PROXY_SECRET",
    "KRAKEN_TRUSTED_PROXY_CIDRS",
)

_NEW_DEAL = {
    "cedentName": "Security Probe Mutual",
    "programmeName": "Should Never Exist",
    "treatyYear": 2027,
    "renewalPeriod": "J27",
    "status": "QUOTED",
    "limit": 10.0,
    "attachment": 5.0,
    "depositPremium": 1.0,
}


@pytest.fixture
def bare_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """A fresh install: no sign-in mode, no keys, no flag."""
    for name in _AUTH_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _status() -> dict:
    res = client.get("/api/system/deployment-status")
    assert res.status_code == 200, res.text
    return res.json()


def test_nothing_configured_refuses_every_data_route_and_keeps_health(bare_env):
    deals_before = CONTRACT_STORE.count_all_contracts()

    read = client.get("/api/contracts")
    assert read.status_code == 503
    assert "KRAKEN_AUTH_MODE" in read.json()["detail"]
    assert client.get("/api/preferences").status_code == 503
    assert client.get("/api/audit/events").status_code == 503
    assert client.get("/openapi.json").status_code == 503
    # A typed name is not a credential.
    assert client.get("/api/contracts", headers={"X-Kraken-Actor-Name": "Chief Executive"}).status_code == 503

    assert client.post("/api/contracts", json=_NEW_DEAL).status_code == 503
    assert client.put("/api/preferences/security-probe", json={"value": {"x": 1}}).status_code == 503
    assert client.delete("/api/preferences/security-probe").status_code == 503
    assert CONTRACT_STORE.count_all_contracts() == deals_before

    assert client.get("/api/health").status_code == 200
    status = _status()
    assert status["status"] == "auth_unconfigured"
    assert status["authMode"] == "none"
    assert status["authConfigured"] is False
    assert status["unauthenticatedAccess"] is False
    assert status["devNoAuth"] is False


@pytest.mark.parametrize("value", ["1", "true", "YES", "on"])
def test_the_developer_flag_serves_data_and_says_so(bare_env, value):
    bare_env.setenv("KRAKEN_DEV_NO_AUTH", value)
    assert client.get("/api/preferences").status_code == 200
    assert client.get("/api/contracts").status_code == 200
    status = _status()
    assert status["status"] == "ok"
    assert status["authMode"] == "none"
    assert status["authConfigured"] is True
    assert status["unauthenticatedAccess"] is True
    assert status["devNoAuth"] is True


@pytest.mark.parametrize("value", ["0", "false", "no", "", "maybe"])
def test_a_flag_that_does_not_say_yes_keeps_the_api_closed(bare_env, value):
    bare_env.setenv("KRAKEN_DEV_NO_AUTH", value)
    assert client.get("/api/preferences").status_code == 503
    assert client.get("/api/health").status_code == 200


def test_the_lan_flag_still_serves_data(bare_env):
    bare_env.setenv("KRAKEN_ALLOW_UNAUTHENTICATED_LAN", "1")
    assert client.get("/api/preferences").status_code == 200
    status = _status()
    assert status["unauthenticatedAccess"] is True
    assert status["devNoAuth"] is False


@pytest.mark.parametrize("mode", ["oidc", "saml", "trustedproxy", "required", "on", "api key"])
def test_an_unknown_mode_is_refused_even_with_the_developer_flag(bare_env, mode):
    bare_env.setenv("KRAKEN_AUTH_MODE", mode)
    bare_env.setenv("KRAKEN_DEV_NO_AUTH", "1")
    bare_env.setenv("KRAKEN_ALLOW_UNAUTHENTICATED_LAN", "1")

    refused = client.get("/api/preferences")
    assert refused.status_code == 503
    assert "KRAKEN_AUTH_MODE" in refused.json()["detail"]
    assert client.post("/api/contracts", json=_NEW_DEAL).status_code == 503

    assert client.get("/api/health").status_code == 200
    status = _status()
    assert status["status"] == "auth_unconfigured"
    assert status["authConfigured"] is False
    assert status["unauthenticatedAccess"] is False


@pytest.mark.parametrize("mode", ["none", "NONE", " none "])
def test_mode_none_is_the_same_as_unset(bare_env, mode):
    bare_env.setenv("KRAKEN_AUTH_MODE", mode)
    assert client.get("/api/preferences").status_code == 503
    bare_env.setenv("KRAKEN_DEV_NO_AUTH", "1")
    assert client.get("/api/preferences").status_code == 200


def test_a_locked_appliance_ignores_the_developer_flag(bare_env):
    from app.services import licensing

    bare_env.setattr(licensing, "APPLIANCE_LOCKED", True)
    bare_env.setenv("KRAKEN_DEV_NO_AUTH", "1")
    assert app_main._dev_no_auth() is False
    assert app_main._is_auth_configured() is False
    # Refused by the licence check or by the sign-in check, never served.
    assert client.get("/api/preferences").status_code in (403, 503)

    bare_env.setenv("KRAKEN_ALLOW_UNAUTHENTICATED_LAN", "1")
    assert app_main._is_auth_configured() is True


def _key(key_id: str, scopes: list[str], **extra) -> tuple[str, dict]:
    token = f"krk_{key_id}_" + secrets.token_urlsafe(24)
    entry = {
        "id": key_id,
        "keySha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "scopes": scopes,
        "enabled": True,
        **extra,
    }
    return token, entry


@pytest.mark.parametrize("open_flag", [None, "KRAKEN_DEV_NO_AUTH", "KRAKEN_ALLOW_UNAUTHENTICATED_LAN"])
def test_keys_without_a_mode_still_need_a_key(bare_env, open_flag):
    read_tok, read_entry = _key("sec-read", ["read"])
    admin_tok, admin_entry = _key("sec-admin", ["admin"])
    bare_env.setenv("KRAKEN_API_KEYS_JSON", json.dumps([read_entry, admin_entry]))
    if open_flag:
        bare_env.setenv(open_flag, "1")
    deals_before = CONTRACT_STORE.count_all_contracts()

    # Sending no key is not a way round the scope check.
    assert client.get("/api/v1/meta").status_code == 401
    assert client.get("/openapi.json").status_code == 401
    assert client.post("/api/contracts", json=_NEW_DEAL).status_code == 401
    assert client.delete("/api/preferences/security-probe").status_code == 401
    assert client.get("/api/v1/meta", headers={"X-API-Key": "krk_wrong"}).status_code == 401
    assert client.post("/api/contracts", json=_NEW_DEAL, headers={"X-API-Key": read_tok}).status_code == 403
    assert CONTRACT_STORE.count_all_contracts() == deals_before

    assert client.get("/api/v1/meta", headers={"X-API-Key": read_tok}).status_code == 200
    assert client.get("/api/preferences", headers={"X-API-Key": admin_tok}).status_code == 200
    status = _status()
    assert status["authMode"] == "api_key"
    assert status["authConfigured"] is True
    assert status["unauthenticatedAccess"] is False


def test_a_key_list_with_no_usable_key_closes_the_api(bare_env):
    _tok, expired = _key("sec-old", ["admin"], expiresAt="2020-01-01T00:00:00Z")
    bare_env.setenv("KRAKEN_DEV_NO_AUTH", "1")

    bare_env.setenv("KRAKEN_API_KEYS_JSON", json.dumps([expired]))
    assert client.get("/api/preferences").status_code == 503
    assert _status()["authConfigured"] is False

    bare_env.setenv("KRAKEN_API_KEYS_JSON", "{not json")
    assert client.get("/api/preferences").status_code == 503
    assert client.get("/api/health").status_code == 200


def test_start_up_says_loudly_when_the_api_is_open(bare_env, caplog):
    bare_env.setenv("KRAKEN_DEV_NO_AUTH", "1")
    with caplog.at_level(logging.INFO, logger=app_main.logger.name):
        app_main._log_auth_posture()
    loud = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert loud and "NO SIGN-IN" in loud[0].getMessage()

    caplog.clear()
    bare_env.delenv("KRAKEN_DEV_NO_AUTH")
    with caplog.at_level(logging.INFO, logger=app_main.logger.name):
        app_main._log_auth_posture()
    assert any(rec.levelno >= logging.ERROR and "refused" in rec.getMessage() for rec in caplog.records)

    caplog.clear()
    bare_env.setenv("KRAKEN_AUTH_MODE", "oidc")
    with caplog.at_level(logging.INFO, logger=app_main.logger.name):
        app_main._log_auth_posture()
    assert any(rec.levelno >= logging.ERROR and "KRAKEN_AUTH_MODE" in rec.getMessage() for rec in caplog.records)
