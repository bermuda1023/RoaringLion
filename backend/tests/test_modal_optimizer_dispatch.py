"""Tests for Modal optimizer/frontier dispatch and local in-process fallback.

Verifies:
1. With no Modal token (or partial/blank token), dispatch stays local in-process even if
   `modal` cannot be imported (`ImportError`).
2. With both `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` configured (mocked, no network,
   no real token), dispatch selects Modal via `modal.Function.from_name(...).remote(payload)`.
3. Executing the serialized payload via `execute_optimizer_payload` (the Modal worker body)
   matches the local in-process result for `/solve`, `/frontier`, and `/explore`, and
   persists the returned `RunManifest` into the local lineage store.
4. Custom (non-builtin) YELT tables round-trip cleanly via compressed Parquet bytes.
"""

from __future__ import annotations

import builtins
import sys
import types
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.sim_generator import YeltTable
from app.main import LINEAGE, app
from app.services.optimizer_dispatch import (
    DEFAULT_MODAL_APP_NAME,
    MODAL_APP_NAME_ENV,
    MODAL_ENVIRONMENT_ENV,
    MODAL_FUNCTION_NAME,
    MODAL_TOKEN_ID_ENV,
    MODAL_TOKEN_SECRET_ENV,
    decode_yelt,
    encode_yelt,
    execute_optimizer_payload,
    is_modal_configured,
)

client = TestClient(app)


def _block_modal_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force any `import modal` to raise ImportError to prove local runs stay Modal-free."""
    monkeypatch.delitem(sys.modules, "modal", raising=False)
    real_import = builtins.__import__

    def _guarded_import(name: str, *args: Any, **kwargs: Any):
        if name == "modal" or name.startswith("modal."):
            raise ImportError("modal is not installed in this environment")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _guarded_import)


def _install_fake_modal(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Install a mock `modal` module in sys.modules that records calls and runs locally."""
    calls: list[dict[str, Any]] = []

    class _FakeRemoteFunction:
        def __init__(self, app_name: str, fn_name: str, environment_name: str | None = None) -> None:
            self.app_name = app_name
            self.fn_name = fn_name
            self.environment_name = environment_name

        def remote(self, payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(
                {
                    "app_name": self.app_name,
                    "fn_name": self.fn_name,
                    "environment_name": self.environment_name,
                    "operation": payload["operation"],
                    "yelt_kind": payload["yelt"]["kind"],
                    "ind_yelt_kind": payload["ind_yelt"]["kind"],
                }
            )
            return execute_optimizer_payload(payload)

    class _FakeFunctionNamespace:
        @classmethod
        def from_name(
            cls,
            app_name: str,
            name: str,
            *,
            environment_name: str | None = None,
        ) -> _FakeRemoteFunction:
            return _FakeRemoteFunction(app_name, name, environment_name=environment_name)

    fake_modal = types.ModuleType("modal")
    fake_modal.Function = _FakeFunctionNamespace  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)
    return calls


def test_is_modal_configured_requires_both_non_empty_env_vars():
    assert is_modal_configured({}) is False
    assert is_modal_configured({MODAL_TOKEN_ID_ENV: "id-only"}) is False
    assert is_modal_configured({MODAL_TOKEN_SECRET_ENV: "secret-only"}) is False
    assert is_modal_configured({MODAL_TOKEN_ID_ENV: "   ", MODAL_TOKEN_SECRET_ENV: "s"}) is False
    assert is_modal_configured({MODAL_TOKEN_ID_ENV: "id", MODAL_TOKEN_SECRET_ENV: "  "}) is False
    assert is_modal_configured({MODAL_TOKEN_ID_ENV: "ak-test", MODAL_TOKEN_SECRET_ENV: "as-test"}) is True


def test_local_path_runs_without_modal_token_or_modal_package(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(MODAL_TOKEN_ID_ENV, raising=False)
    monkeypatch.delenv(MODAL_TOKEN_SECRET_ENV, raising=False)
    _block_modal_import(monkeypatch)

    req_body = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "view": "ADJUSTED",
        "totalCapital": 160.0,
        "maxDeployedCollateral": 160.0,
        "maxTvar100M": 95.0,
        "maxTvar250M": 115.0,
    }

    r_solve = client.post("/api/optimizer/solve", json=req_body)
    assert r_solve.status_code == 200
    solve_body = r_solve.json()
    assert solve_body["status"] in ("Optimal", "Feasible")
    assert solve_body["manifest"]["manifestId"].startswith("man-portfolio_optimizer-")

    r_frontier = client.post("/api/optimizer/frontier?num_points=4", json=req_body)
    assert r_frontier.status_code == 200
    assert len(r_frontier.json()) == 4

    r_explore = client.post("/api/optimizer/explore?num_points=5", json=req_body)
    assert r_explore.status_code == 200
    explore_body = r_explore.json()
    assert len(explore_body["frontier"]) == 5
    assert explore_body["manifest"]["manifestId"].startswith("man-frontier_explorer-")


def test_dispatch_selects_modal_only_when_token_configured_and_matches_local(
    monkeypatch: pytest.MonkeyPatch,
):
    req_body = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "view": "ADJUSTED",
        "totalCapital": 160.0,
        "maxDeployedCollateral": 160.0,
        "maxTvar100M": 95.0,
        "maxTvar250M": 115.0,
    }

    # 1. Baseline local run with no token
    monkeypatch.delenv(MODAL_TOKEN_ID_ENV, raising=False)
    monkeypatch.delenv(MODAL_TOKEN_SECRET_ENV, raising=False)
    local_solve = client.post("/api/optimizer/solve", json=req_body).json()
    local_explore = client.post("/api/optimizer/explore?num_points=5", json=req_body).json()

    # 2. Configure mock Modal token + mock modal SDK (no network, no real token)
    calls = _install_fake_modal(monkeypatch)
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-mock-unit-test")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "as-mock-unit-test")
    monkeypatch.delenv(MODAL_APP_NAME_ENV, raising=False)
    monkeypatch.delenv(MODAL_ENVIRONMENT_ENV, raising=False)

    modal_solve_res = client.post("/api/optimizer/solve", json=req_body)
    assert modal_solve_res.status_code == 200
    modal_solve = modal_solve_res.json()

    modal_frontier_res = client.post("/api/optimizer/frontier?num_points=4", json=req_body)
    assert modal_frontier_res.status_code == 200
    assert len(modal_frontier_res.json()) == 4

    monkeypatch.setenv(MODAL_APP_NAME_ENV, "custom-optimizer-app")
    monkeypatch.setenv(MODAL_ENVIRONMENT_ENV, "staging")
    modal_explore_res = client.post("/api/optimizer/explore?num_points=5", json=req_body)
    assert modal_explore_res.status_code == 200
    modal_explore = modal_explore_res.json()

    # Verify Modal dispatch occurred for all three endpoints with expected lookup args
    assert [c["operation"] for c in calls] == ["solve", "frontier", "explore"]
    assert calls[0]["app_name"] == DEFAULT_MODAL_APP_NAME
    assert calls[0]["fn_name"] == MODAL_FUNCTION_NAME
    assert calls[0]["environment_name"] is None
    assert calls[0]["yelt_kind"] == "builtin_synthetic"
    assert calls[0]["ind_yelt_kind"] == "builtin_synthetic"

    assert calls[2]["app_name"] == "custom-optimizer-app"
    assert calls[2]["fn_name"] == MODAL_FUNCTION_NAME
    assert calls[2]["environment_name"] == "staging"

    # Verify numerical parity between Modal worker execution and local in-process run
    assert modal_solve["status"] == local_solve["status"]
    assert abs(modal_solve["afterExpectedProfitM"] - local_solve["afterExpectedProfitM"]) < 1e-6
    assert abs(modal_solve["afterTvar250M"] - local_solve["afterTvar250M"]) < 1e-6

    assert len(modal_explore["frontier"]) == len(local_explore["frontier"])
    assert modal_explore["recommendedIndex"] == local_explore["recommendedIndex"]
    m_rec = modal_explore["frontier"][modal_explore["recommendedIndex"]]["metrics"]
    l_rec = local_explore["frontier"][local_explore["recommendedIndex"]]["metrics"]
    assert abs(m_rec["expectedProfitM"] - l_rec["expectedProfitM"]) < 1e-6
    assert abs(m_rec["tvar250M"] - l_rec["tvar250M"]) < 1e-6

    # Verify manifests returned from Modal were persisted to local lineage store
    assert LINEAGE.get_manifest(modal_solve["manifest"]["manifestId"]) is not None
    assert LINEAGE.get_manifest(modal_explore["manifest"]["manifestId"]) is not None


def test_partial_modal_token_falls_back_to_local_without_calling_modal(
    monkeypatch: pytest.MonkeyPatch,
):
    calls = _install_fake_modal(monkeypatch)
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-mock-only")
    monkeypatch.delenv(MODAL_TOKEN_SECRET_ENV, raising=False)

    r = client.post("/api/optimizer/frontier?num_points=4", json={"totalCapital": 160.0})
    assert r.status_code == 200
    assert len(r.json()) == 4
    assert calls == []


def test_custom_yelt_round_trips_via_parquet_bytes():
    custom = YeltTable(
        sim_set_id="sim-custom-upload-1",
        name="Custom Uploaded YELT",
        event_catalog_id="CUSTOM_CAT",
        num_trials=10,
        currency="USD",
        trial_ids=np.array([1, 2, 5, 10], dtype=np.uint32),
        event_ids=np.array([101, 102, 103, 104], dtype=np.uint64),
        day_of_year=np.array([12, 180, 240, 300], dtype=np.uint16),
        rp_ids=np.array([0, 1, 2, 3], dtype=np.int32),
        losses=np.array([5.5, 12.25, 40.0, 100.75], dtype=np.float64),
        content_hash="abc123custom",
    )
    encoded = encode_yelt(custom, is_industry=False)
    assert encoded["kind"] == "parquet"
    assert isinstance(encoded["parquet_bytes"], bytes)

    decoded = decode_yelt(encoded)
    assert decoded.sim_set_id == custom.sim_set_id
    assert decoded.content_hash == custom.content_hash
    assert decoded.num_trials == custom.num_trials
    assert np.array_equal(decoded.trial_ids, custom.trial_ids)
    assert np.array_equal(decoded.event_ids, custom.event_ids)
    assert np.array_equal(decoded.day_of_year, custom.day_of_year)
    assert np.array_equal(decoded.rp_ids, custom.rp_ids)
    assert np.allclose(decoded.losses, custom.losses)


def test_modal_app_definition_requests_cpu_and_memory(monkeypatch: pytest.MonkeyPatch):
    """Verify modal_app.py uses the current Modal 1.x API (App, Image, cpu, memory) without network."""
    import importlib

    recorded: dict[str, Any] = {}

    class _FakeImage:
        def __getattr__(self, _name: str):
            def _chain(*_args: Any, **_kwargs: Any):
                return self

            return _chain

        @classmethod
        def debian_slim(cls, *, python_version: str = "3.12"):
            recorded["python_version"] = python_version
            return cls()

    class _FakeApp:
        def __init__(self, *, name: str) -> None:
            recorded["app_name"] = name

        def function(self, **kwargs: Any):
            recorded["function_kwargs"] = kwargs

            def _decorator(fn):
                return fn

            return _decorator

        def local_entrypoint(self):
            def _decorator(fn):
                return fn

            return _decorator

    fake_modal = types.ModuleType("modal")
    fake_modal.App = _FakeApp  # type: ignore[attr-defined]
    fake_modal.Image = _FakeImage  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)
    monkeypatch.delitem(sys.modules, "app.modal_app", raising=False)

    modal_app = importlib.import_module("app.modal_app")
    assert recorded["app_name"] == DEFAULT_MODAL_APP_NAME
    assert recorded["python_version"] == "3.12"
    assert recorded["function_kwargs"]["cpu"] == 8.0
    assert recorded["function_kwargs"]["memory"] == 16384
    assert recorded["function_kwargs"]["timeout"] == 600
    assert modal_app.run_optimizer_job.__name__ == MODAL_FUNCTION_NAME
