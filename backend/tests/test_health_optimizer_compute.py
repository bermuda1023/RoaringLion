"""Optimizer capacity on GET /api/health.

The field follows Modal token configuration. It must not call Modal or echo tokens.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.optimizer_dispatch import MODAL_TOKEN_ID_ENV, MODAL_TOKEN_SECRET_ENV

client = TestClient(app)

_HOST = {"cpuCores": 1, "memoryGb": 2}
_MODAL = {"cpuCores": 8, "memoryGb": 16}


def _clear_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MODAL_TOKEN_ID_ENV, raising=False)
    monkeypatch.delenv(MODAL_TOKEN_SECRET_ENV, raising=False)


def test_health_reports_api_host_when_modal_tokens_are_unset(monkeypatch: pytest.MonkeyPatch):
    _clear_tokens(monkeypatch)
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["optimizerCompute"] == _HOST
    assert "MODAL_TOKEN" not in json.dumps(body)


def test_health_stays_on_api_host_when_only_one_token_is_set(monkeypatch: pytest.MonkeyPatch):
    _clear_tokens(monkeypatch)
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-test")
    assert client.get("/api/health").json()["optimizerCompute"] == _HOST

    monkeypatch.delenv(MODAL_TOKEN_ID_ENV, raising=False)
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "as-test")
    assert client.get("/api/health").json()["optimizerCompute"] == _HOST


def test_health_reports_modal_worker_only_when_both_tokens_are_set(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-test")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "as-test")
    body = client.get("/api/health").json()
    assert body["optimizerCompute"] == _MODAL
    dumped = json.dumps(body)
    assert "ak-test" not in dumped
    assert "as-test" not in dumped


def test_health_treats_blank_tokens_as_api_host(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "   ")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "as-test")
    assert client.get("/api/health").json()["optimizerCompute"] == _HOST
