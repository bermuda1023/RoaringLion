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
import importlib
import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.sim_generator import YeltTable
from app.main import LINEAGE, app
from app.engine.optimizer import OptimizerRequest
from app.engine.retro_market import RETRO_ENGINE_REV
from app.services import optimizer_dispatch as od
from app.services.optimizer_dispatch import (
    DEFAULT_MODAL_APP_NAME,
    MODAL_APP_NAME_ENV,
    MODAL_ENVIRONMENT_ENV,
    MODAL_FUNCTION_NAME,
    MODAL_TOKEN_ID_ENV,
    MODAL_TOKEN_SECRET_ENV,
    MODAL_WORKER_CPU_CORES,
    MODAL_WORKER_MEMORY_GB,
    decode_yelt,
    encode_yelt,
    execute_optimizer_payload,
    explore_retro_worker_is_current,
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
    assert recorded["function_kwargs"]["timeout"] == 7200
    assert recorded["function_kwargs"]["min_containers"] == modal_app.MIN_CONTAINERS
    assert recorded["function_kwargs"]["scaledown_window"] == modal_app.SCALEDOWN_WINDOW_SECONDS
    assert modal_app.MIN_CONTAINERS == 0
    assert modal_app.SCALEDOWN_WINDOW_SECONDS >= 120
    assert modal_app.CPU_CORES == float(MODAL_WORKER_CPU_CORES)
    assert modal_app.MEMORY_MIB == MODAL_WORKER_MEMORY_GB * 1024
    assert modal_app.run_optimizer_job.__name__ == MODAL_FUNCTION_NAME


def _install_recording_modal(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fake ``modal`` that records image mounts and function resources. No network."""
    recorded: dict[str, Any] = {"local_dirs": []}

    class _FakeImage:
        def apt_install(self, *_args: Any, **_kwargs: Any) -> _FakeImage:
            return self

        def run_commands(self, *_args: Any, **_kwargs: Any) -> _FakeImage:
            return self

        def env(self, env_map: dict[str, str] | None = None, **kwargs: Any) -> _FakeImage:
            recorded.setdefault("env", {}).update(env_map or {})
            recorded.setdefault("env", {}).update(kwargs)
            return self

        def uv_pip_install(self, *args: Any, **_kwargs: Any) -> _FakeImage:
            recorded.setdefault("pip_packages", []).extend(str(arg) for arg in args)
            return self

        def add_local_dir(self, local_path: str, remote_path: str, **kwargs: Any) -> _FakeImage:
            recorded["local_dirs"].append(
                {"local_path": str(local_path), "remote_path": remote_path, **kwargs}
            )
            return self

        @classmethod
        def debian_slim(cls, *, python_version: str = "3.12") -> _FakeImage:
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
    return recorded


def test_modal_app_repo_layout_mounts_engine_and_backend_app(monkeypatch: pytest.MonkeyPatch):
    """Client-side import (modal deploy) still finds engine/ and backend/app."""
    recorded = _install_recording_modal(monkeypatch)
    monkeypatch.delitem(sys.modules, "app.modal_app", raising=False)

    modal_app = importlib.import_module("app.modal_app")
    repo_root = Path(__file__).resolve().parents[2]
    assert modal_app.ENGINE_DIR == repo_root / "engine"
    assert modal_app.BACKEND_APP_DIR == repo_root / "backend" / "app"
    assert modal_app.ENGINE_DIR.is_dir()
    assert modal_app.BACKEND_APP_DIR.is_dir()

    engine_mount, backend_mount = recorded["local_dirs"]
    assert engine_mount["local_path"] == str(modal_app.ENGINE_DIR)
    assert engine_mount["remote_path"] == "/build/engine"
    assert engine_mount["copy"] is True
    assert engine_mount["ignore"] == ["target", "*.so", "*.dylib", "*.dll"]
    assert backend_mount["local_path"] == str(modal_app.BACKEND_APP_DIR)
    assert backend_mount["remote_path"] == "/app/backend/app"

    assert recorded["app_name"] == DEFAULT_MODAL_APP_NAME
    assert recorded["function_kwargs"]["cpu"] == 8.0
    assert recorded["function_kwargs"]["memory"] == 16384
    assert recorded["function_kwargs"]["timeout"] == 7200
    assert recorded["function_kwargs"]["min_containers"] == modal_app.MIN_CONTAINERS
    assert recorded["function_kwargs"]["scaledown_window"] == modal_app.SCALEDOWN_WINDOW_SECONDS
    assert recorded["env"]["RAYON_NUM_THREADS"] == "8"
    assert recorded["env"]["ROARINGLION_OPTIMIZER_CORES"] == "8"
    assert modal_app.run_optimizer_job.__name__ == MODAL_FUNCTION_NAME


def test_modal_app_container_root_import_does_not_raise_index_error(
    monkeypatch: pytest.MonkeyPatch,
):
    """Importing the entrypoint as /root/modal_app.py must not raise IndexError.

    Modal places the deployed file at /root/modal_app.py. That path has no
    parents[2], which is the container startup crash.
    """
    recorded = _install_recording_modal(monkeypatch)
    source_path = Path(__file__).resolve().parents[1] / "app" / "modal_app.py"
    source = source_path.read_text(encoding="utf-8")
    container_file = "/root/modal_app.py"
    namespace: dict[str, Any] = {
        "__file__": container_file,
        "__name__": "modal_app_container_root",
        "__package__": None,
    }
    try:
        exec(compile(source, container_file, "exec"), namespace)
    except IndexError as exc:
        raise AssertionError(
            f"importing modal_app with __file__={container_file!r} raised IndexError: {exc}"
        ) from exc

    assert len(Path(container_file).resolve().parents) == 2
    assert namespace["_resolve_repo_root"](container_file) == Path("/root")
    assert namespace["run_optimizer_job"].__name__ == MODAL_FUNCTION_NAME
    assert namespace["run_calc_job"].__name__ == "run_calc_job"
    assert recorded["app_name"] == DEFAULT_MODAL_APP_NAME
    assert recorded["python_version"] == "3.12"
    assert recorded["function_kwargs"]["cpu"] == 8.0
    assert recorded["function_kwargs"]["memory"] == 16384
    assert recorded["function_kwargs"]["timeout"] == 7200
    assert recorded["function_kwargs"]["min_containers"] == namespace["MIN_CONTAINERS"]
    assert recorded["function_kwargs"]["scaledown_window"] == namespace["SCALEDOWN_WINDOW_SECONDS"]
    assert namespace["MIN_CONTAINERS"] == 0
    assert namespace["SCALEDOWN_WINDOW_SECONDS"] >= 120


def test_modal_image_pins_sqlalchemy_that_exposes_sql_base(monkeypatch: pytest.MonkeyPatch):
    """The Modal image must not install an unpinned sqlalchemy>=2.0.

    The worker imports the ORM. sqlalchemy.orm.context then does attribute
    access ``sql.base`` (module sqlalchemy.sql). 2.0.58 still provides that
    attribute and matches the backend dependency.
    """
    import sqlalchemy.sql as sql
    import sqlalchemy.sql.base as sql_base

    recorded = _install_recording_modal(monkeypatch)
    monkeypatch.delitem(sys.modules, "app.modal_app", raising=False)
    modal_app = importlib.import_module("app.modal_app")

    sql_specs = [pkg for pkg in recorded["pip_packages"] if pkg.startswith("sqlalchemy")]
    assert sql_specs == ["sqlalchemy==2.0.58"]
    assert modal_app.SQLALCHEMY_REQUIREMENT == "sqlalchemy==2.0.58"
    assert "sqlalchemy>=2.0" not in recorded["pip_packages"]

    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert '"sqlalchemy==2.0.58"' in pyproject
    assert "sqlalchemy>=2.0" not in pyproject

    # Attribute access is the path that raises `module 'sqlalchemy.sql' has no attribute 'base'`.
    assert getattr(sql, "base") is sql_base
    from sqlalchemy.sql.base import CompileState

    assert CompileState is sql_base.CompileState


def _retro_request() -> OptimizerRequest:
    return OptimizerRequest(
        suggest_retro_from_market=True,
        retro_stack_layers=True,
        min_retro_line_share=1.0,
    )


def test_a_worker_without_the_retro_revision_is_not_current():
    class _Stack:
        retro_engine_rev = None

    class _Point:
        retro_stack = _Stack()

    class _Result:
        frontier = [_Point()]

    assert explore_retro_worker_is_current(_Result()) is False

    class _Current:
        retro_engine_rev = RETRO_ENGINE_REV

    class _CurrentPoint:
        retro_stack = _Current()

    class _CurrentResult:
        frontier = [_CurrentPoint()]

    assert explore_retro_worker_is_current(_CurrentResult()) is True

    class _Empty:
        frontier = []

    assert explore_retro_worker_is_current(_Empty()) is True


def test_stale_modal_retro_worker_is_replaced_by_the_local_engine(monkeypatch: pytest.MonkeyPatch):
    """The live worker still returns $50m xs $1.6m at a partial line and omits the revision.

    Validating that package reports the tower as off and the minimum as zero. The API has
    the current engine, so the joint frontier is solved again here with the request intact.
    """
    od._retro_worker_stale_until = 0.0
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "id")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "secret")
    modal_calls: list[int] = []
    local_calls: list[OptimizerRequest] = []

    def invoke(payload: dict[str, Any], env: Any = None) -> dict[str, Any]:
        modal_calls.append(1)
        return {"operation": "explore", "result": {}}

    class _Stale:
        retro_engine_rev = None

    class _Point:
        retro_stack = _Stale()

    class _Remote:
        frontier = [_Point()]
        manifest = None

    def local(**kwargs: Any) -> _Remote:
        local_calls.append(kwargs["req"])
        fresh = _Remote()
        fresh.frontier = [type("P", (), {"retro_stack": type("S", (), {"retro_engine_rev": RETRO_ENGINE_REV})()})()]
        return fresh

    monkeypatch.setattr(od, "build_optimizer_payload", lambda **kwargs: {"operation": "explore"})
    monkeypatch.setattr(od, "_invoke_modal_function", invoke)
    monkeypatch.setattr(od, "deserialize_optimizer_result", lambda operation, envelope: _Remote())
    monkeypatch.setattr(od, "explore_efficient_frontier", local)

    req = _retro_request()
    try:
        first = od.dispatch_optimizer_run(
            operation="explore",
            req=req,
            programmes=[],
            yelt=None,  # type: ignore[arg-type]
            ind_yelt=None,  # type: ignore[arg-type]
            lineage=None,  # type: ignore[arg-type]
        )
        assert modal_calls == [1]
        assert len(local_calls) == 1
        assert local_calls[0].retro_stack_layers is True
        assert local_calls[0].min_retro_line_share == 1.0
        assert first.frontier[0].retro_stack.retro_engine_rev == RETRO_ENGINE_REV

        second = od.dispatch_optimizer_run(
            operation="explore",
            req=req,
            programmes=[],
            yelt=None,  # type: ignore[arg-type]
            ind_yelt=None,  # type: ignore[arg-type]
            lineage=None,  # type: ignore[arg-type]
        )
        assert modal_calls == [1]
        assert len(local_calls) == 2
        assert second.frontier[0].retro_stack.retro_engine_rev == RETRO_ENGINE_REV
    finally:
        od._retro_worker_stale_until = 0.0


def test_a_worker_that_rejects_a_null_tail_cap_is_resolved_locally(monkeypatch: pytest.MonkeyPatch):
    """The deployed worker still requires a number. Null is an empty row, solved here with no default cap."""
    od._retro_worker_stale_until = 0.0
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "id")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "secret")
    local_reqs: list[OptimizerRequest] = []

    def invoke(payload: dict[str, Any], env: Any = None) -> dict[str, Any]:
        raise ValueError(
            "2 validation errors for OptimizerRequest\n"
            "max_tvar_100_m\n  Input should be a valid number [type=float_type, input_value=None, input_type=NoneType]\n"
            "max_tvar_250_m\n  Input should be a valid number [type=float_type, input_value=None, input_type=NoneType]"
        )

    def local(**kwargs: Any) -> Any:
        local_reqs.append(kwargs["req"])
        return type("E", (), {"frontier": [], "recommended_index": 0, "manifest": None})()

    monkeypatch.setattr(od, "build_optimizer_payload", lambda **kwargs: {"operation": kwargs["operation"]})
    monkeypatch.setattr(od, "_invoke_modal_function", invoke)
    monkeypatch.setattr(od, "_run_optimizer_locally", local)
    req = OptimizerRequest(objective="MAX_RETURN_ON_COLLATERAL", max_tvar_100_m=None, max_tvar_250_m=None)
    try:
        od.dispatch_optimizer_run(
            operation="explore",
            req=req,
            programmes=[],
            yelt=None,  # type: ignore[arg-type]
            ind_yelt=None,  # type: ignore[arg-type]
            lineage=None,  # type: ignore[arg-type]
        )
        assert len(local_reqs) == 1
        assert local_reqs[0].max_tvar_100_m is None
        assert local_reqs[0].max_tvar_250_m is None
        assert local_reqs[0].objective == "MAX_RETURN_ON_COLLATERAL"
    finally:
        od._retro_worker_stale_until = 0.0


def test_a_worker_that_rejects_one_null_tail_cap_keeps_the_set_one(monkeypatch: pytest.MonkeyPatch):
    """One empty row and one set row: the error names only the empty field, and the set cap stays."""
    od._retro_worker_stale_until = 0.0
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "id")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "secret")
    local_reqs: list[OptimizerRequest] = []

    def invoke(payload: dict[str, Any], env: Any = None) -> dict[str, Any]:
        sent = payload["req"]
        empty = "max_tvar_100_m" if sent.max_tvar_100_m is None else "max_tvar_250_m"
        raise ValueError(
            "1 validation error for OptimizerRequest\n"
            f"{empty}\n  Input should be a valid number [type=float_type, input_value=None, input_type=NoneType]"
        )

    def local(**kwargs: Any) -> Any:
        local_reqs.append(kwargs["req"])
        return type("E", (), {"frontier": [], "recommended_index": 0, "manifest": None})()

    monkeypatch.setattr(
        od, "build_optimizer_payload", lambda **kwargs: {"operation": kwargs["operation"], "req": kwargs["req"]}
    )
    monkeypatch.setattr(od, "_invoke_modal_function", invoke)
    monkeypatch.setattr(od, "_run_optimizer_locally", local)
    cases = (
        OptimizerRequest(objective="MAX_RETURN_ON_COLLATERAL", max_tvar_100_m=None, max_tvar_250_m=70.0),
        OptimizerRequest(objective="MAX_RETURN_ON_COLLATERAL", max_tvar_100_m=50.0, max_tvar_250_m=None),
    )
    try:
        for req in cases:
            od._retro_worker_stale_until = 0.0
            od.dispatch_optimizer_run(
                operation="explore",
                req=req,
                programmes=[],
                yelt=None,  # type: ignore[arg-type]
                ind_yelt=None,  # type: ignore[arg-type]
                lineage=None,  # type: ignore[arg-type]
            )
        assert len(local_reqs) == 2
        assert local_reqs[0].max_tvar_100_m is None
        assert local_reqs[0].max_tvar_250_m == pytest.approx(70.0)
        assert local_reqs[1].max_tvar_100_m == pytest.approx(50.0)
        assert local_reqs[1].max_tvar_250_m is None
    finally:
        od._retro_worker_stale_until = 0.0


def test_a_worker_without_the_solver_revision_is_resolved_locally_for_every_run(
    monkeypatch: pytest.MonkeyPatch,
):
    """Solve, frontier, and explore all drop a worker that predates hard portfolio constraints."""
    od._retro_worker_stale_until = 0.0
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "id")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "secret")
    modal_ops: list[str] = []
    local_ops: list[str] = []

    def invoke(payload: dict[str, Any], env: Any = None) -> dict[str, Any]:
        modal_ops.append(payload["operation"])
        return {"operation": payload["operation"], "result": {}}

    def local(**kwargs: Any) -> Any:
        local_ops.append(kwargs["operation"])
        operation = kwargs["operation"]
        if operation == "solve":
            return type("S", (), {"status": "Optimal", "deals": [], "after_tvar_100_m": 10.0, "after_tvar_250_m": 20.0, "manifest": None})()
        if operation == "frontier":
            return [type("F", (), {"status": "Optimal", "actual_tvar_250_m": 20.0, "max_tvar_250_m": 70.0})()]
        return type("E", (), {"frontier": [], "recommended_index": 0, "manifest": None})()

    monkeypatch.setattr(od, "build_optimizer_payload", lambda **kwargs: {"operation": kwargs["operation"]})
    monkeypatch.setattr(od, "_invoke_modal_function", invoke)
    monkeypatch.setattr(od, "_run_optimizer_locally", local)
    req = OptimizerRequest(max_tvar_100_m=50.0, max_tvar_250_m=70.0)
    try:
        for operation in ("solve", "frontier", "explore"):
            od._retro_worker_stale_until = 0.0
            od.dispatch_optimizer_run(
                operation=operation,  # type: ignore[arg-type]
                req=req,
                programmes=[],
                yelt=None,  # type: ignore[arg-type]
                ind_yelt=None,  # type: ignore[arg-type]
                lineage=None,  # type: ignore[arg-type]
            )
        assert modal_ops == ["solve", "frontier", "explore"]
        assert local_ops == ["solve", "frontier", "explore"]
        od.dispatch_optimizer_run(
            operation="solve",
            req=req,
            programmes=[],
            yelt=None,  # type: ignore[arg-type]
            ind_yelt=None,  # type: ignore[arg-type]
            lineage=None,  # type: ignore[arg-type]
        )
        assert modal_ops == ["solve", "frontier", "explore"]
        assert local_ops[-1] == "solve"
    finally:
        od._retro_worker_stale_until = 0.0


def test_a_current_worker_point_over_a_set_tail_row_is_not_optimal(monkeypatch: pytest.MonkeyPatch):
    """The API does not keep an Optimal label on a book the response itself shows over the cap."""
    od._retro_worker_stale_until = 0.0
    monkeypatch.setenv(MODAL_TOKEN_ID_ENV, "id")
    monkeypatch.setenv(MODAL_TOKEN_SECRET_ENV, "secret")

    class _Metrics:
        tvar_50_m = 1.0
        tvar_100_m = 89.6
        tvar_250_m = 106.5
        tvar_500_m = 120.0
        tvar_1000_m = 140.0
        el_capital_ratio = 0.1
        deployed_collateral_m = 40.0
        expected_profit_m = 5.0
        return_to_tvar_100 = 0.0
        return_to_tvar_250 = 0.0
        return_to_tvar_1000 = 0.0
        return_to_std_dev = 0.0

    class _Point:
        status = "Optimal"
        metrics = _Metrics()
        layers = []
        point_index = 10

    class _Result:
        frontier = [_Point()]
        recommended_index = 0
        manifest = None

    def invoke(payload: dict[str, Any], env: Any = None) -> dict[str, Any]:
        return {"operation": "explore", "result": {}, "solver_engine_rev": od.SOLVER_ENGINE_REV}

    def local(**kwargs: Any) -> Any:
        raise AssertionError("a current worker is not solved a second time")

    monkeypatch.setattr(od, "build_optimizer_payload", lambda **kwargs: {"operation": "explore"})
    monkeypatch.setattr(od, "_invoke_modal_function", invoke)
    monkeypatch.setattr(od, "deserialize_optimizer_result", lambda operation, envelope: _Result())
    monkeypatch.setattr(od, "_run_optimizer_locally", local)
    try:
        result = od.dispatch_optimizer_run(
            operation="explore",
            req=OptimizerRequest(max_tvar_100_m=50.0, max_tvar_250_m=70.0, objective="MAX_RETURN_ON_COLLATERAL"),
            programmes=[],
            yelt=None,  # type: ignore[arg-type]
            ind_yelt=None,  # type: ignore[arg-type]
            lineage=None,  # type: ignore[arg-type]
        )
    finally:
        od._retro_worker_stale_until = 0.0
    assert result.frontier[0].status == "Infeasible"
    assert result.recommended_index == 0


def test_demoting_a_frontier_point_rebuilds_stability_without_that_book():
    """A book marked Infeasible must leave the stability counts and the recommended share."""
    from app.engine.optimizer import (
        FrontierExplorerPoint,
        FrontierExplorerResponse,
        OptimizedLayerRow,
        PortfolioMetricsSnapshot,
        compute_deal_stability,
        guard_returned_optimizer_result,
    )

    def layer(share: float) -> OptimizedLayerRow:
        return OptimizedLayerRow(
            layer_key="lyr-1",
            programme_id="p1",
            layer_id="l1",
            cedent_name="Cedent",
            programme_name="Prog",
            layer_name="Layer",
            direction="ASSUMED",
            region_perils=["US-FL-WS"],
            current_share=0.4,
            optimal_share=share,
            delta_share=share - 0.4,
            optimal_limit_m=share * 10,
            optimal_premium_m=1.0,
            optimal_el_m=0.5,
            optimal_expected_profit_m=share,
            optimal_capital_m=share * 5,
            co_tvar_100_m=1.0,
            co_tvar_250_m=1.0,
            co_tvar_250_pct=10.0,
            co_var_250_m=1.0,
            co_var_250_pct=10.0,
        )

    def metrics(tvar_100: float, tvar_250: float) -> PortfolioMetricsSnapshot:
        return PortfolioMetricsSnapshot(
            expected_profit_m=1.0,
            mean_roc_pct=1.0,
            deployed_collateral_m=10.0,
            gross_premium_m=1.0,
            expected_loss_m=1.0,
            el_capital_ratio=0.1,
            risk_reward_ratio=0.1,
            return_on_collateral_pct=5.0,
            tvar_50_m=1.0,
            tvar_100_m=tvar_100,
            tvar_250_m=tvar_250,
            tvar_500_m=tvar_250,
            tvar_1000_m=tvar_250,
            var_100_m=1.0,
            var_250_m=1.0,
        )

    legal = FrontierExplorerPoint(
        point_index=0,
        target_tvar_250_m=40.0,
        status="Optimal",
        solver="HiGHS MILP",
        metrics=metrics(20.0, 40.0),
        layers=[layer(0.2)],
        constraints=[],
        return_period_contributions=[],
    )
    illegal = FrontierExplorerPoint(
        point_index=1,
        target_tvar_250_m=70.0,
        status="Optimal",
        solver="HiGHS MILP",
        metrics=metrics(89.6, 106.5),
        layers=[layer(0.9)],
        constraints=[],
        return_period_contributions=[],
    )
    initial = layer(0.4)
    bounds = {"lyr-1": (0.0, 1.0, False)}
    stale = compute_deal_stability(
        initial_layers=[initial],
        frontier_pts=[legal, illegal],
        resolved_bounds_by_key=bounds,
        recommended_index=1,
    )
    assert stale.feasible_point_count == 2
    assert stale.deals[0].recommended_share == pytest.approx(0.9)
    assert stale.deals[0].max_share == pytest.approx(0.9)

    result = FrontierExplorerResponse.model_construct(
        recommended_index=1,
        frontier=[legal, illegal],
        initial_layers=[initial],
        deal_stability=stale,
    )
    guarded = guard_returned_optimizer_result(
        "explore",
        result,
        req=OptimizerRequest(max_tvar_100_m=50.0, max_tvar_250_m=70.0, objective="MAX_RETURN_ON_COLLATERAL"),
    )
    assert guarded.frontier[1].status == "Infeasible"
    assert guarded.frontier[0].status == "Optimal"
    assert guarded.recommended_index == 0
    assert guarded.deal_stability.feasible_point_count == 1
    assert guarded.deal_stability.total_point_count == 2
    assert guarded.deal_stability.deals[0].recommended_share == pytest.approx(0.2)
    assert guarded.deal_stability.deals[0].min_share == pytest.approx(0.2)
    assert guarded.deal_stability.deals[0].max_share == pytest.approx(0.2)


def test_stale_rev1_modal_worker_is_rejected_and_resolved_locally(monkeypatch):
    """A deployed Modal worker still stamping rev 1 must be bypassed so tower/math fixes take effect."""
    od._retro_worker_stale_until = 0.0
    monkeypatch.setenv("MODAL_TOKEN_ID", "tok-id")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "tok-sec")

    local_calls: list[OptimizerRequest] = []
    fresh = type("Fresh", (), {"frontier": [], "manifest": None})()

    def invoke(payload: dict[str, Any], env: Any = None) -> dict[str, Any]:
        return {"operation": "explore", "result": {}, "solver_engine_rev": 1}

    def local(**kwargs: Any) -> Any:
        local_calls.append(kwargs["req"])
        return fresh

    monkeypatch.setattr(od, "build_optimizer_payload", lambda **kwargs: {"operation": "explore"})
    monkeypatch.setattr(od, "_invoke_modal_function", invoke)
    monkeypatch.setattr(od, "_run_optimizer_locally", local)
    try:
        out = od.dispatch_optimizer_run(
            operation="explore",
            req=OptimizerRequest(
                suggest_retro_from_market=True,
                include_retro_cat_xl=True,
                retro_stack_layers=True,
                min_retro_line_share=0.5,
            ),
            programmes=[],
            yelt=None,  # type: ignore[arg-type]
            ind_yelt=None,  # type: ignore[arg-type]
            lineage=None,  # type: ignore[arg-type]
        )
    finally:
        od._retro_worker_stale_until = 0.0
    assert od.SOLVER_ENGINE_REV >= 2
    assert RETRO_ENGINE_REV >= 2
    assert out is fresh
    assert len(local_calls) == 1


def test_guard_demotes_published_overlapping_retro_tower():
    """Belt-and-suspenders: guard_returned_optimizer_result demotes any overlapping/gapped tower point."""
    from types import SimpleNamespace
    from app.engine.optimizer import guard_returned_optimizer_result

    class _Point:
        def __init__(self, idx: int, layers: list[Any]):
            self.point_index = idx
            self.status = "Optimal"
            self.metrics = SimpleNamespace(
                expected_profit_m=10.0,
                tvar_100_m=30.0,
                tvar_250_m=40.0,
                tvar_1000_m=50.0,
                deployed_collateral_m=50.0,
                return_to_tvar_100=0.3,
                return_to_tvar_250=0.25,
                return_to_tvar_1000=0.2,
                return_to_std_dev=1.0,
                return_on_collateral_pct=20.0,
                mean_roc_pct=10.0,
            )
            self.layers = []
            self.retro_stack = SimpleNamespace(layers=layers)

    overlapping = _Point(
        0,
        [
            SimpleNamespace(structure="OCCURRENCE", attachment_m=5.0, exhaust_m=55.0),
            SimpleNamespace(structure="OCCURRENCE", attachment_m=30.0, exhaust_m=35.0),
        ],
    )
    clean_stack = _Point(
        1,
        [
            SimpleNamespace(structure="OCCURRENCE", attachment_m=5.0, exhaust_m=55.0),
            SimpleNamespace(structure="OCCURRENCE", attachment_m=55.0, exhaust_m=60.0),
        ],
    )
    res = SimpleNamespace(frontier=[overlapping, clean_stack], recommended_index=0, deal_stability=None)
    guarded = guard_returned_optimizer_result(
        "explore",
        res,
        req=OptimizerRequest(retro_stack_layers=True, suggest_retro_from_market=True),
    )
    assert guarded.frontier[0].status == "Infeasible"
    assert guarded.frontier[1].status == "Optimal"
    assert guarded.recommended_index == 1


def test_concurrent_identical_modal_calls_coalesce_into_single_job(monkeypatch: pytest.MonkeyPatch):
    """If a gateway timeout retries an identical request while Modal is still running, only 1 Modal job fires."""
    import threading

    started = threading.Event()
    release = threading.Event()
    remote_calls = 0
    lock = threading.Lock()

    def _slow_remote(payload: dict[str, Any], *, env=None) -> dict[str, Any]:
        nonlocal remote_calls
        with lock:
            remote_calls += 1
        started.set()
        release.wait(timeout=5.0)
        return {"operation": payload["operation"], "result": {"ok": True}, "solver_engine_rev": od.SOLVER_ENGINE_REV}

    monkeypatch.setattr(od, "_invoke_modal_function", _slow_remote)
    payload = {
        "operation": "explore",
        "num_points": 12,
        "req": {"mode": "CURRENT", "suggestRetroFromMarket": True},
        "yelt": {"content_hash": "h1"},
        "ind_yelt": {"content_hash": "h2"},
        "programmes": [{"programmeId": "p1", "version": 1, "updatedAt": "2026-12-22"}],
    }
    results: list[dict[str, Any]] = []

    def _caller():
        results.append(od._invoke_modal_singleflight(payload))

    t1 = threading.Thread(target=_caller)
    t2 = threading.Thread(target=_caller)
    t3 = threading.Thread(target=_caller)
    t1.start()
    assert started.wait(timeout=2.0)
    t2.start()
    t3.start()
    threading.Event().wait(0.05)
    release.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)
    t3.join(timeout=2.0)

    assert remote_calls == 1
    assert len(results) == 3
    assert all(r["result"] == {"ok": True} for r in results)
