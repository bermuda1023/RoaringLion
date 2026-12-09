"""Modal dispatch for portfolio roll-ups and programme layer calculations.

Mirrors the optimizer tests:
- Both token env vars are required before a call leaves the process.
- If ``modal`` cannot be imported, the same calculation runs locally.
- The deployed functions keep a warm container (min containers and scaledown).
- A Modal execution of the serialized payload matches the in-process numbers.
"""

from __future__ import annotations

import builtins
import importlib
import json
import sys
import types
from typing import Any

import numpy as np
import pytest

from app.engine.slice_runner import clear_dag_cache
from app.models.enums import ViewOfRisk
from app.services import calc_dispatch as cd
from app.services.calc_dispatch import (
    CALC_FUNCTION_NAME,
    MODAL_PAGE_CALC_ENV,
    dispatch_portfolio_rollup,
    dispatch_programme_dag,
    execute_calc_payload,
    page_calc_uses_modal,
)
from app.services.lineage import LineageRegistry
from app.services.optimizer_dispatch import (
    DEFAULT_MODAL_APP_NAME,
    MODAL_TOKEN_ID_ENV,
    MODAL_TOKEN_SECRET_ENV,
)
from app.services.seed_data import create_phase0_state


def _block_modal_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "modal", raising=False)
    real_import = builtins.__import__

    def _guarded_import(name: str, *args: Any, **kwargs: Any):
        if name == "modal" or name.startswith("modal."):
            raise ImportError("modal is not installed in this environment")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _guarded_import)


def _install_fake_modal(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record Function.from_name calls and run the worker body in-process."""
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
                }
            )
            return execute_calc_payload(payload)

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


def _small_book():
    sim_sets, programmes = create_phase0_state(num_trials=40)
    yelt = next(iter(sim_sets.values()))
    programme = next(iter(programmes.values()))
    return yelt, programme, programmes


def _layer_el(response, view: str = "ADJUSTED") -> float:
    layers = [row for row in response.views[view] if row.el]
    assert layers
    return layers[0].el


def test_dispatch_selects_modal_only_when_both_tokens_are_set(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(MODAL_TOKEN_ID_ENV, raising=False)
    monkeypatch.delenv(MODAL_TOKEN_SECRET_ENV, raising=False)
    monkeypatch.delenv(MODAL_PAGE_CALC_ENV, raising=False)
    assert page_calc_uses_modal() is False
    yelt, programme, programmes = _small_book()
    lineage = LineageRegistry(persist=False)
    local_resp, local_vecs = dispatch_programme_dag(
        programme,
        yelt,
        lineage,
        views=[ViewOfRisk.ADJUSTED],
        return_vectors=True,
    )
    local_rollup = dispatch_portfolio_rollup(
        portfolio_id="book",
        portfolio_name="Book",
        programmes=[programme],
        yelt=yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=160.0,
        lineage=lineage,
        all_programmes=programmes,
    )

    calls = _install_fake_modal(monkeypatch)
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-mock-only")
    monkeypatch.delenv(MODAL_TOKEN_SECRET_ENV, raising=False)
    partial = dispatch_programme_dag(
        programme,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.ADJUSTED],
        return_vectors=True,
    )
    assert calls == []
    assert _layer_el(partial[0]) == _layer_el(local_resp)

    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-mock-unit-test")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "as-mock-unit-test")
    # Optimizer tokens stay on. Page reads do not become Modal jobs until asked.
    assert page_calc_uses_modal() is False
    stayed, _stayed_vecs = dispatch_programme_dag(
        programme,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.ADJUSTED],
        return_vectors=True,
    )
    assert calls == []
    assert _layer_el(stayed) == _layer_el(local_resp)

    monkeypatch.setenv(MODAL_PAGE_CALC_ENV, "1")
    assert page_calc_uses_modal() is True
    modal_lineage = LineageRegistry(persist=False)
    modal_resp, modal_vecs = dispatch_programme_dag(
        programme,
        yelt,
        modal_lineage,
        views=[ViewOfRisk.ADJUSTED],
        return_vectors=True,
    )
    modal_rollup = dispatch_portfolio_rollup(
        portfolio_id="book",
        portfolio_name="Book",
        programmes=[programme],
        yelt=yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=160.0,
        lineage=modal_lineage,
        all_programmes=programmes,
    )

    assert [call["operation"] for call in calls] == ["programme_dag", "portfolio_rollup"]
    assert calls[0]["app_name"] == DEFAULT_MODAL_APP_NAME
    assert calls[0]["fn_name"] == CALC_FUNCTION_NAME
    assert calls[0]["environment_name"] is None
    assert _layer_el(modal_resp) == _layer_el(local_resp)
    assert modal_resp.manifest.output_hash == local_resp.manifest.output_hash
    node_id = next(iter(local_vecs["annual"]["ADJUSTED"]))
    assert np.array_equal(modal_vecs["annual"]["ADJUSTED"][node_id], local_vecs["annual"]["ADJUSTED"][node_id])
    assert modal_rollup.expected_loss == pytest.approx(local_rollup.expected_loss)
    assert modal_rollup.portfolio_tvar_250 == pytest.approx(local_rollup.portfolio_tvar_250)
    assert modal_rollup.mean_roc_pct == pytest.approx(local_rollup.mean_roc_pct)
    assert modal_rollup.manifest.output_hash == local_rollup.manifest.output_hash
    assert modal_lineage.get_manifest(modal_resp.manifest.manifest_id) is not None
    assert "ak-mock-unit-test" not in repr(calls)
    assert "as-mock-unit-test" not in repr(calls)


def test_dispatch_falls_back_locally_when_modal_cannot_be_imported(monkeypatch: pytest.MonkeyPatch):
    yelt, programme, _programmes = _small_book()
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-mock-unit-test")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "as-mock-unit-test")
    monkeypatch.setenv(MODAL_PAGE_CALC_ENV, "1")
    _block_modal_import(monkeypatch)

    direct, direct_vecs = cd.evaluate_programme_dag(
        programme,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.ADJUSTED],
    )
    fallback, fallback_vecs = dispatch_programme_dag(
        programme,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.ADJUSTED],
        return_vectors=True,
    )
    assert _layer_el(fallback) == _layer_el(direct)
    node_id = next(iter(direct_vecs["annual"]["ADJUSTED"]))
    assert np.array_equal(
        fallback_vecs["annual"]["ADJUSTED"][node_id],
        direct_vecs["annual"]["ADJUSTED"][node_id],
    )


def test_optimizer_and_calc_functions_keep_a_warm_container(monkeypatch: pytest.MonkeyPatch):
    recorded: dict[str, Any] = {"functions": []}

    class _FakeImage:
        def __getattr__(self, _name: str):
            def _chain(*_args: Any, **_kwargs: Any):
                return self

            return _chain

        @classmethod
        def debian_slim(cls, *, python_version: str = "3.12"):
            return cls()

    class _FakeApp:
        def __init__(self, *, name: str) -> None:
            recorded["app_name"] = name

        def function(self, **kwargs: Any):
            def _decorator(fn):
                recorded["functions"].append({"name": fn.__name__, "kwargs": kwargs})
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
    by_name = {item["name"]: item["kwargs"] for item in recorded["functions"]}
    assert set(by_name) >= {"run_optimizer_job", "run_calc_job"}
    for name in ("run_optimizer_job", "run_calc_job"):
        kwargs = by_name[name]
        assert kwargs["min_containers"] == modal_app.MIN_CONTAINERS
        assert kwargs["scaledown_window"] == modal_app.SCALEDOWN_WINDOW_SECONDS
        assert kwargs["min_containers"] >= 1
        assert kwargs["scaledown_window"] >= 120
        assert kwargs["cpu"] == 8.0
        assert kwargs["memory"] == 16384
    assert modal_app.run_calc_job.__name__ == CALC_FUNCTION_NAME


def _node_el(response, node_id: str, view: str = "ADJUSTED") -> float:
    return next(row.el for row in response.views[view] if row.node_id == node_id)


class _SimRows:
    """Stand-in for the sim-set query. ``rows`` is swapped to imitate the worker database."""

    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def query(self, *_args: Any, **_kwargs: Any) -> "_SimRows":
        return self

    def all(self) -> list[Any]:
        return list(self.rows)

    def __enter__(self) -> "_SimRows":
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False


def test_worker_without_sim_loss_files_keeps_layer_expected_loss(monkeypatch: pytest.MonkeyPatch):
    """A Modal container has no sim-set rows. The filter must still use the API catalog.

    Without those files the zone/peril filter matches nothing, the job still
    succeeds, and every layer and pricing figure under the filter comes back as 0.
    """
    from app.engine.sim_generator import REGION_PERILS

    clear_dag_cache()
    yelt, _programme, programmes = _small_book()
    programme = programmes["prog-farmers-us-27"]
    catalog_row = types.SimpleNamespace(
        sim_set_id=yelt.sim_set_id,
        name=yelt.name,
        loss_files_json="[]",
        region_perils_json=json.dumps(REGION_PERILS),
    )
    database = _SimRows([catalog_row])

    import app.db.database as db

    monkeypatch.setattr(db, "get_session", lambda: database)

    lineage = LineageRegistry(persist=False)
    local, _vecs = dispatch_programme_dag(
        programme,
        yelt,
        lineage,
        views=[ViewOfRisk.ADJUSTED],
    )
    local_rollup = dispatch_portfolio_rollup(
        portfolio_id="book",
        portfolio_name="Book",
        programmes=[programme],
        yelt=yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=160.0,
        lineage=lineage,
    )
    assert _node_el(local, "flt-us-wind") > 0
    assert _node_el(local, "lyr-occ-1") > 0

    captured: dict[str, dict[str, Any]] = {}

    class _WorkerFunction:
        def remote(self, payload: dict[str, Any]) -> dict[str, Any]:
            captured[payload["operation"]] = payload
            database.rows = []
            # The worker is a different process, so it does not share the API cache.
            clear_dag_cache()
            try:
                return execute_calc_payload(payload)
            finally:
                database.rows = [catalog_row]

    class _WorkerNamespace:
        @classmethod
        def from_name(cls, *_args: Any, **_kwargs: Any) -> _WorkerFunction:
            return _WorkerFunction()

    fake_modal = types.ModuleType("modal")
    fake_modal.Function = _WorkerNamespace  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "ak-mock-unit-test")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "as-mock-unit-test")
    monkeypatch.setenv(MODAL_PAGE_CALC_ENV, "1")

    modal_resp, _modal_vecs = dispatch_programme_dag(
        programme,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.ADJUSTED],
    )
    modal_rollup = dispatch_portfolio_rollup(
        portfolio_id="book",
        portfolio_name="Book",
        programmes=[programme],
        yelt=yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=160.0,
        lineage=LineageRegistry(persist=False),
    )

    payload = captured["programme_dag"]
    assert payload["sim_loss_files"]
    assert "ak-mock-unit-test" not in repr(payload)
    assert "as-mock-unit-test" not in repr(payload)

    database.rows = []
    clear_dag_cache()
    stripped = dict(payload)
    stripped.pop("sim_loss_files")
    bare = execute_calc_payload(stripped)
    database.rows = [catalog_row]
    bare_filter = next(
        row["el"] for row in bare["result"]["views"]["ADJUSTED"] if row["node_id"] == "flt-us-wind"
    )
    bare_layer = next(
        row["el"] for row in bare["result"]["views"]["ADJUSTED"] if row["node_id"] == "lyr-occ-1"
    )
    assert bare_filter == 0
    assert bare_layer == 0

    assert _node_el(modal_resp, "flt-us-wind") == _node_el(local, "flt-us-wind")
    assert _node_el(modal_resp, "lyr-occ-1") == _node_el(local, "lyr-occ-1")
    local_layer = next(row for row in local.views["ADJUSTED"] if row.node_id == "lyr-occ-1")
    modal_layer = next(row for row in modal_resp.views["ADJUSTED"] if row.node_id == "lyr-occ-1")
    assert modal_layer.expected_rip == local_layer.expected_rip
    for node_id in ("out-pricing-occ", "px-lyr-agg-1"):
        local_px = next(row for row in local.views["ADJUSTED"] if row.node_id == node_id)
        modal_px = next(row for row in modal_resp.views["ADJUSTED"] if row.node_id == node_id)
        if local_px.pricing is None and modal_px.pricing is None:
            continue
        assert local_px.pricing is not None and modal_px.pricing is not None
        assert modal_px.pricing.expected_loss == pytest.approx(local_px.pricing.expected_loss)
    assert modal_rollup.expected_loss == pytest.approx(local_rollup.expected_loss)
    assert modal_rollup.expected_loss > 0
    assert modal_rollup.portfolio_tvar_250 == pytest.approx(local_rollup.portfolio_tvar_250)
    assert modal_rollup.mean_roc_pct == pytest.approx(local_rollup.mean_roc_pct)
