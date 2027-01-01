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
    """Master-aligned book view of each programme's table.

    Direct sim-set mappings (`source_id == sid`) are keyed by `sim_set_id`.
    Per-programme `model_views` overrides (`source_id != sid`) are keyed by
    `prog:<programme_id>` so two deals sharing a default `sim_set_id` (such as
    `sim-synth-cat-v1-100k`) NEVER contaminate each other's book-view losses (C-01).

    A programme on the master itself is left out: callers fall back to the master for it.
    `extra_sim_ids` adds tables no programme in `deals` names, for example the base table
    that a plan's new deals are written on.
    """
    from app.services.master_catalog import get_master_catalog_settings
    from app.services.vendor_yelts import has_explicit_loss_source

    settings = get_master_catalog_settings()
    direct_sids: dict[str, str] = {}
    prog_overrides: dict[str, str] = {}
    for deal in deals:
        sid = (getattr(deal, "sim_set_id", "") or "").strip()
        pid = (getattr(deal, "programme_id", "") or "").strip()
        if not sid:
            continue
        source_id = sid
        if not has_explicit_loss_source(getattr(deal, "graph", None)):
            for view in getattr(deal, "model_views", None) or []:
                if view.vendor == settings.master_catalog_vendor and view.native_sim_set_id:
                    source_id = view.native_sim_set_id
                    break
        if source_id != sid and pid:
            if source_id != master_sim_id:
                prog_overrides[f"prog:{pid}"] = source_id
        elif sid != master_sim_id:
            direct_sids.setdefault(sid, sid)
    for sid in extra_sim_ids:
        if sid and sid != master_sim_id:
            direct_sids.setdefault(sid, sid)
    unique_sources = list(dict.fromkeys([*direct_sids.values(), *prog_overrides.values()]))
    # Resolve all views in one call: tables on one vendor catalogue must all sit on the
    # same catalogue year map, also when that map is rebuilt while the views are loaded.
    tables = sim_store.get_book_yelts(unique_sources, fallback_master_id=base_sim_id)
    out: dict[str, YeltTable] = {sid: tables[src] for sid, src in direct_sids.items() if src in tables}
    for pkey, src in prog_overrides.items():
        if src in tables:
            out[pkey] = tables[src]
    return out
