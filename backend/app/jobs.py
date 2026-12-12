"""Startup registration for programme monitoring and change assessment.

The watch runner starts only when `ROARING_LION_PROGRAM_WATCH_SCHEDULER` is set.
Enabling a source does not start it. A tick calls the existing IMAP poll when
that source is enabled and credentials are configured. Change assessment is
mounted here. The tick calls `assess_ready_drafts` with rerun flagging off and
does not call `opt_in_recipe_rerun`.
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
    router, watch = create_program_watch_router(
        contract_store=contract_store,
        sim_store=sim_store,
        lineage=lineage,
        base_sim_id=base_sim_id,
        on_cms_mutated=on_cms_mutated,
    )
    app.state.program_watch = watch
    app.include_router(router)
    if watch.start_scheduler_if_deployed():
        logger.info("Programme watch scheduler started.")
    app.on_event("shutdown")(watch.stop_scheduler)
    _register_program_changes(app)


def _register_program_changes(app: FastAPI) -> None:
    """Mount change assessment. `init_engine()` has already run."""
    from app.db.program_changes import ensure_program_change_tables
    from app.routes_program_changes import create_program_changes_router

    ensure_program_change_tables()
    app.include_router(create_program_changes_router())
    logger.info("Registered programme-change routes.")
