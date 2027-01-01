"""The loss table each programme uses in the book view.

Every book-level surface (rollup, CSV, tear sheet, optimizer, plan, deal analytics, ILW cost
of the book) adds programmes up year by year on the master's years. A programme on its own
loss table joins through the book view of that table. This is the only place that decides
which table that is.
"""

from __future__ import annotations

from typing import Any

from app.engine.sim_generator import YeltTable


def active_master_yelt(sim_store: Any, base_sim_id: str) -> YeltTable:
    """The master loss table in use, or the base table when the chosen master is not there."""
    from app.services.master_catalog import resolve_master_sim_set_id

    try:
        return sim_store.get_yelt(resolve_master_sim_set_id(base_sim_id))
    except KeyError:
        return sim_store.get_yelt(base_sim_id)


def book_yelts_for_deals(
    sim_store: Any,
    deals: list[Any],
    *,
    master_sim_id: str,
    base_sim_id: str,
    extra_sim_ids: tuple[str, ...] = (),
) -> dict[str, YeltTable]:
    """Master-aligned book view of each programme's table, keyed by the programme's sim_set_id.

    A programme on the master itself is left out: callers fall back to the master for it.
    `extra_sim_ids` adds tables no programme in `deals` names, for example the base table
    that a plan's new deals are written on.
    """
    from app.services.master_catalog import get_master_catalog_settings
    from app.services.vendor_yelts import has_explicit_loss_source

    settings = get_master_catalog_settings()
    source_by_sid: dict[str, str] = {}
    for deal in deals:
        sid = (getattr(deal, "sim_set_id", "") or "").strip()
        if not sid or sid in source_by_sid:
            continue
        source_id = sid
        if not has_explicit_loss_source(getattr(deal, "graph", None)):
            for view in getattr(deal, "model_views", None) or []:
                if view.vendor == settings.master_catalog_vendor and view.native_sim_set_id:
                    source_id = view.native_sim_set_id
                    break
        if source_id == master_sim_id and sid == master_sim_id:
            continue
        source_by_sid[sid] = source_id
    for sid in extra_sim_ids:
        if sid and sid != master_sim_id:
            source_by_sid.setdefault(sid, sid)
    # Resolve all views in one call: tables on one vendor catalogue must all sit on the
    # same catalogue year map, also when that map is rebuilt while the views are loaded.
    tables = sim_store.get_book_yelts(list(source_by_sid.values()), fallback_master_id=base_sim_id)
    return {sid: tables[source] for sid, source in source_by_sid.items() if source in tables}
