"""Real exposure databases versus rows the platform used to invent.

A programme shows exposure only when someone stored an exposure database for it.
The startup demo book is a separate set of programme ids. Those programmes keep
their own catalog profiles. A newly created programme is not one of them, and
it never inherits their rows.

Synthetic databases are the four-portfolio fingerprint written by the old
read-time seeder. They are not uploads. Startup removes them so a programme
such as American Family is empty after deploy even if a previous process
wrote the rows.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache

from app.db.database import get_session
from app.db.models import ContractRecord, DeskPreferenceRecord, ExposureDatabaseRecord, ProgrammeModelRecipeRecord

_SEEDED_DEMO_PREFERENCE = "seeded_demo_origin_v1"

SYNTHETIC_PORTFOLIO_CODES = frozenset(
    {
        "PORT_1_RES_COAST",
        "PORT_2_COMM",
        "PORT_3_HAB_CONDO",
        "PORT_4_INLAND_SCS",
    }
)

_CORE_DEMO_IDS = frozenset(
    {
        "prog-farmers-us-27",
        "prog-farmers-us-26",
        "prog-pacific-eq-27",
        "prog-eurowind-27",
        "prog-ilw-fl-wind-27",
        "prog-retro-unl-27",
    }
)


@lru_cache(maxsize=1)
def seeded_demo_programme_ids() -> frozenset[str]:
    """Programme ids created by startup seeding. Not a fallback for other programmes."""
    from app.services.seed_book import _synthetic_programme_specs

    return _CORE_DEMO_IDS | frozenset(spec.programme_id for spec in _synthetic_programme_specs())


def is_seeded_demo_programme(programme_id: str) -> bool:
    """True only when the seeder wrote this row and no upload has replaced it.

    The flag is stored on the row. A cedent name never decides this.
    """
    pid = (programme_id or "").strip()
    if not pid or programme_has_real_upload(pid):
        return False
    with get_session() as db:
        rec = db.get(ContractRecord, pid)
        return bool(rec and rec.seeded_demo)


def seed_demo_book_enabled() -> bool:
    """Unset keeps today's startup book. ``0`` / ``false`` / ``no`` / ``off`` starts empty."""
    raw = os.getenv("ROARING_LION_SEED_DEMO_BOOK", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def programme_has_real_upload(programme_id: str) -> bool:
    if real_exposure_for_programme(programme_id) is not None:
        return True
    from app.exposure.edm_rollups import programme_has_location_snapshot

    return programme_has_location_snapshot(programme_id)


def clear_seeded_demo(programme_id: str) -> None:
    pid = (programme_id or "").strip()
    if not pid:
        return
    with get_session() as db:
        rec = db.get(ContractRecord, pid)
        if rec is not None and rec.seeded_demo:
            rec.seeded_demo = False
            db.commit()


def backfill_seeded_demo_flags() -> None:
    """Mark seeder-created rows once. Uploads stay unmarked. Nothing is deleted."""
    with get_session() as db:
        if db.get(DeskPreferenceRecord, _SEEDED_DEMO_PREFERENCE) is not None:
            return
        ids = seeded_demo_programme_ids()
        rows = db.query(ContractRecord).all()
        pending = [rec.programme_id for rec in rows if rec.programme_id in ids and not rec.seeded_demo]
    for pid in pending:
        if programme_has_real_upload(pid):
            continue
        with get_session() as db:
            rec = db.get(ContractRecord, pid)
            if rec is not None and not rec.seeded_demo:
                rec.seeded_demo = True
                db.commit()
    with get_session() as db:
        if db.get(DeskPreferenceRecord, _SEEDED_DEMO_PREFERENCE) is None:
            db.add(DeskPreferenceRecord(pref_key=_SEEDED_DEMO_PREFERENCE, value_json="true"))
            db.commit()


def portfolios_are_synthetic(raw_json: str | None) -> bool:
    try:
        rows = json.loads(raw_json or "[]")
    except json.JSONDecodeError:
        return False
    if not isinstance(rows, list) or len(rows) != 4:
        return False
    codes = set()
    for row in rows:
        if not isinstance(row, dict):
            return False
        codes.add(str(row.get("portfolio_code") or row.get("portfolioCode") or ""))
    return codes == SYNTHETIC_PORTFOLIO_CODES


def purge_synthetic_exposure_databases() -> int:
    """Delete invented exposure databases and drop recipe runs that only pointed at them.

    Returns the number of exposure-database rows removed. The session is closed
    before the caller does anything else.
    """
    with get_session() as db:
        removed = 0
        for rec in db.query(ExposureDatabaseRecord).all():
            if portfolios_are_synthetic(rec.portfolios_json):
                db.delete(rec)
                removed += 1
        if removed:
            db.flush()
        real_names = {
            rec.db_name
            for rec in db.query(ExposureDatabaseRecord).all()
            if not portfolios_are_synthetic(rec.portfolios_json)
        }
        for recipe in db.query(ProgrammeModelRecipeRecord).all():
            runs = json.loads(recipe.peril_runs_json or "[]")
            if not isinstance(runs, list):
                continue
            kept = [run for run in runs if isinstance(run, dict) and str(run.get("edm_database_name") or run.get("edmDatabaseName") or "") in real_names]
            if len(kept) == len(runs):
                continue
            recipe.peril_runs_json = json.dumps(kept)
            recipe.peril_exposure_tiv_json = "{}"
            if recipe.bound_snapshot_json:
                try:
                    snap = json.loads(recipe.bound_snapshot_json)
                except json.JSONDecodeError:
                    snap = None
                if isinstance(snap, dict):
                    snap_runs = snap.get("peril_runs") or snap.get("perilRuns") or []
                    if isinstance(snap_runs, list):
                        snap["peril_runs"] = [
                            run
                            for run in snap_runs
                            if isinstance(run, dict)
                            and str(run.get("edm_database_name") or run.get("edmDatabaseName") or "") in real_names
                        ]
                        snap["peril_exposure_tiv_m"] = {}
                        snap["perilExposureTivM"] = {}
                        recipe.bound_snapshot_json = json.dumps(snap)
        db.commit()
        return removed


def real_exposure_for_programme(programme_id: str) -> tuple[str, float, int, str] | None:
    """Uploaded exposure totals for one programme: (db name, TIV $M, locations, currency).

    Synthetic fingerprint rows are ignored. The session is closed before return.
    """
    pid = (programme_id or "").strip()
    if not pid:
        return None
    with get_session() as db:
        rows = (
            db.query(ExposureDatabaseRecord)
            .filter(ExposureDatabaseRecord.programme_id == pid)
            .all()
        )
        copied: list[tuple[str, str, str]] = [
            (rec.db_name, rec.portfolios_json or "[]", rec.currency or "USD")
            for rec in rows
        ]
    names: list[str] = []
    tiv = 0.0
    locations = 0
    currencies: set[str] = set()
    found = False
    for db_name, raw, currency in copied:
        if portfolios_are_synthetic(raw):
            continue
        try:
            ports = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(ports, list) or not ports:
            continue
        found = True
        names.append(db_name)
        currencies.add(currency or "USD")
        for port in ports:
            if not isinstance(port, dict):
                continue
            tiv += float(port.get("tiv_m") or port.get("tivM") or 0.0)
            locations += int(port.get("location_count") or port.get("locationCount") or 0)
    if not found:
        return None
    if len(currencies) > 1:
        return names[0], 0.0, 0, "MIXED"
    return names[0], round(tiv, 2), locations, next(iter(currencies), "USD")
