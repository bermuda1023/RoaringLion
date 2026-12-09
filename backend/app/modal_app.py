"""Modal CPU compute app for optimizer, frontier, portfolio roll-up, and layer calc jobs.

Deploy once with a Modal account configured:
    modal deploy backend/app/modal_app.py

Smoke-test ephemerally during local development:
    modal run backend/app/modal_app.py

This module is intentionally never imported on the FastAPI request path. The API
calls the optimizer worker when both Modal token variables are set. Programme
evaluation, deal analytics, and portfolio roll-ups stay in the API process
unless ``MODAL_PAGE_CALC`` is also set.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import modal


def _resolve_repo_root(module_file: str | Path) -> Path:
    """Return the checkout root when this file is still ``backend/app/modal_app.py``.

    ``modal deploy`` imports the file from the checkout. ``parents[2]`` is then the
    repo root, and the image build copies ``engine/`` and ``backend/app`` from there.

    Inside the container Modal imports the same module as ``/root/modal_app.py``.
    That path has only two parents (``/root`` and ``/``), so ``parents[2]`` raises
    ``IndexError`` and the container dies before ``run_optimizer_job`` runs. The
    image was already built on the client; fall back to the module directory.
    """
    resolved = Path(module_file).resolve()
    if len(resolved.parents) >= 3:
        return resolved.parents[2]
    return resolved.parent


REPO_ROOT = _resolve_repo_root(__file__)
ENGINE_DIR = REPO_ROOT / "engine"
BACKEND_APP_DIR = REPO_ROOT / "backend" / "app"

APP_NAME = "roaring-lion-optimizer"
CPU_CORES = 8.0
MEMORY_MIB = 16384
# A joint frontier prices every $5m cover and may solve an integer programme at
# each point. Each solve stops at 120 seconds. The worker allows two hours for the job.
TIMEOUT_SECONDS = 7200
# One container stays running so the next solve, roll-up, or layer calc does not
# wait for a cold start. The scaledown window keeps an idle container up between
# jobs as well; min_containers is what stops the last container from exiting.
MIN_CONTAINERS = 1
SCALEDOWN_WINDOW_SECONDS = 600

# Exact pin, same as backend/pyproject.toml. The worker imports the ORM
# (optimizer_dispatch -> lineage -> app.db). sqlalchemy.orm.context then
# loads sqlalchemy.sql.base as an attribute (`sql.base`). An unpinned
# sqlalchemy>=2.0 floats to the newest release; 2.0.58 still exposes it.
SQLALCHEMY_REQUIREMENT = "sqlalchemy==2.0.58"

app = modal.App(name=APP_NAME)

optimizer_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("build-essential", "curl", "ca-certificates", "pkg-config", "libgomp1")
    .run_commands(
        "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs "
        "| sh -s -- -y --profile minimal --default-toolchain stable"
    )
    .env(
        {
            "RUSTUP_HOME": "/root/.rustup",
            "CARGO_HOME": "/root/.cargo",
            "PATH": "/root/.cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "PYTHONPATH": "/app/backend",
            "RAYON_NUM_THREADS": str(int(CPU_CORES)),
            # Linear solves run dual SIP across these cores. Integer solves search
            # the tree across them, and each node stays serial dual simplex.
            # The API host does not set it, so that process stays on one core.
            "ROARINGLION_OPTIMIZER_CORES": str(int(CPU_CORES)),
            "MALLOC_ARENA_MAX": "2",
        }
    )
    .uv_pip_install("maturin>=1.7,<2.0")
    .add_local_dir(
        str(ENGINE_DIR),
        remote_path="/build/engine",
        copy=True,
        ignore=["target", "*.so", "*.dylib", "*.dll"],
    )
    .run_commands(
        "cd /build/engine && maturin build --release --out /tmp/wheels "
        "&& pip install --no-cache-dir /tmp/wheels/*.whl "
        "&& rm -rf /tmp/wheels /build/engine/target"
    )
    .uv_pip_install(
        "fastapi>=0.115",
        "pydantic>=2.9",
        "numpy>=2.0",
        "polars>=1.0",
        "pyarrow>=17.0",
        "highspy>=1.8",
        SQLALCHEMY_REQUIREMENT,
        "httpx>=0.27",
        "pypdf>=5.0",
        "openpyxl>=3.1",
    )
    .add_local_dir(str(BACKEND_APP_DIR), remote_path="/app/backend/app")
)


def _worker_limits() -> dict[str, Any]:
    return {
        "image": optimizer_image,
        "cpu": CPU_CORES,
        "memory": MEMORY_MIB,
        "timeout": TIMEOUT_SECONDS,
        "min_containers": MIN_CONTAINERS,
        "scaledown_window": SCALEDOWN_WINDOW_SECONDS,
    }


@app.function(**_worker_limits())
def run_optimizer_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Execute a serialized optimizer or efficient-frontier job on Modal CPU cores."""
    from app.services.optimizer_dispatch import execute_optimizer_payload

    return execute_optimizer_payload(payload)


@app.function(**_worker_limits())
def run_calc_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Execute a serialized roll-up or programme-layer calculation on Modal CPU cores."""
    from app.services.calc_dispatch import execute_calc_payload

    return execute_calc_payload(payload)


@app.local_entrypoint()
def main(operation: str = "solve", num_points: int = 6) -> None:
    """Ephemeral smoke test for `modal run backend/app/modal_app.py`."""
    import sys

    backend_dir = str(REPO_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    from app.engine.optimizer import OptimizerRequest
    from app.services.optimizer_dispatch import build_optimizer_payload
    from app.services.seed_data import create_phase0_state
    from app.services.sim_sets import build_aligned_industry_catalog

    sim_sets, programmes_by_id = create_phase0_state(num_trials=100_000)
    yelt = next(iter(sim_sets.values()))
    ind_yelt = build_aligned_industry_catalog(yelt)
    deals = list(programmes_by_id.values())
    payload = build_optimizer_payload(
        operation=operation,  # type: ignore[arg-type]
        req=OptimizerRequest(),
        programmes=deals,
        yelt=yelt,
        ind_yelt=ind_yelt,
        all_programmes=programmes_by_id,
        num_points=num_points if operation in ("frontier", "explore") else None,
    )
    envelope = run_optimizer_job.remote(payload)
    print(f"Modal {envelope['operation']} completed successfully.")
