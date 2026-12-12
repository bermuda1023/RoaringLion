"""Startup registration for programme monitoring and change assessment.

Monitoring runs only on `POST /api/program-watch/tick`. That tick does not open
a mailbox. Change assessment is mounted here and called from the tick. It does
not register itself and does not start a thread.
"""

from __future__ import annotations

import logging
from typing import Callable

from fastapi import FastAPI

from app.routes_program_watch import create_program_watch_router
from app.services.contracts import ContractStore
from app.services.lineage import LineageRegistry
from app.services.sim_sets import SimSetStore

logger = logging.getLogger(__name__)


def register_background_jobs(
    app: FastAPI,
    *,
    contract_store: ContractStore,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    base_sim_id: str,
    on_cms_mutated: Callable[[], None] | None = None,
) -> None:
    app.state.contract_store = contract_store
    app.state.sim_store = sim_store
    app.state.lineage = lineage
    app.state.base_sim_id = base_sim_id
    app.state.on_cms_mutated = on_cms_mutated
    app.include_router(
        create_program_watch_router(
            contract_store=contract_store,
            sim_store=sim_store,
            lineage=lineage,
            base_sim_id=base_sim_id,
            on_cms_mutated=on_cms_mutated,
        )
    )
    _register_program_changes(app)


def _register_program_changes(app: FastAPI) -> None:
    """Mount change assessment. `init_engine()` has already run."""
    from app.db.program_changes import ensure_program_change_tables
    from app.routes_program_changes import create_program_changes_router

    ensure_program_change_tables()
    app.include_router(create_program_changes_router())
    logger.info("Registered programme-change routes.")
