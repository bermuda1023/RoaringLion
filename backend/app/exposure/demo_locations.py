"""One demo location file per seeded programme, in the shape of a real EDM.

The rows are written once, with a fixed seed, and loaded through the same
ingest as an upload. County insured value matches the county schedule the map
already used. Year built, construction, occupancy, storeys, and distance to
coast are RMS fields on the row, including blanks and unknown codes. The
request path does not build these rows.
"""

from __future__ import annotations

import random
import tempfile
from pathlib import Path

from app.exposure.edm_schema import PLATFORM_TO_ERT

_PERIL_COLUMNS = {
    "EQ": "EQ_EXPLIM_NET",
    "WS": "WS_EXPLIM_NET",
    "CS": "CS_EXPLIM_NET",
    "FL": "FL_EXPLIM_NET",
    "FR": "FR_EXPLIM_NET",
    "TR": "TR_EXPLIM_NET",
    "CY": "CY_EXPLIM_NET",
}

# Fixed positions so every file has blanks and at least one unknown code.
_YEARS = (None, 999, 1958, 1984, 2003, 2016, None, 1966, 2008, 2012)
_CONSTRUCTION = (
    (None, None),
    ("RMS", "99"),
    ("RMS", "1"),
    ("RMS", "2"),
    ("RMS", "3"),
    ("RMS", "4"),
    ("RMS", "5"),
    ("RMS", "6"),
    (None, None),
    ("RMS", "1"),
)
_OCCUPANCY = (None, "99", "1", "2", "3", "4", "1", "2", None, "2")
_STORIES = (None, 0, 1, 2, 5, 12, 3, None, 8, 4)
_COAST_MILES = (None, None, 0.0, 0.25, 0.75, 1.5, 3.5, 8.0, 20.0, None)


def _dollars(tiv_m: float) -> float:
    return float(int(round(float(tiv_m) * 1_000_000)))


def _row_attributes(programme_id: str, geography_id: str) -> dict[str, object]:
    rng = random.Random(f"roaring-lion-demo-v1:{programme_id}:{geography_id}")
    year = _YEARS[rng.randrange(len(_YEARS))]
    scheme, code = _CONSTRUCTION[rng.randrange(len(_CONSTRUCTION))]
    occupancy = _OCCUPANCY[rng.randrange(len(_OCCUPANCY))]
    stories = _STORIES[rng.randrange(len(_STORIES))]
    coast = _COAST_MILES[rng.randrange(len(_COAST_MILES))]
    return {
        "YEARBUILT": year,
        "CONSTRSCHEME": scheme,
        "CONSTRCODE": code,
        "OCCTYPE": occupancy,
        "OCCSCHEME": "RMS" if occupancy is not None else None,
        "NUMSTORIES": stories,
        "DISTCOAST": coast,
    }


def _us_fips(geography_id: str) -> tuple[str, str] | None:
    parts = geography_id.split("-")
    if len(parts) == 3 and parts[0] == "US" and len(parts[1]) == 2 and len(parts[2]) == 5 and parts[2].isdigit():
        return parts[1], parts[2]
    return None


def write_demo_location_parquet(contract, dest: Path) -> int:
    """Write one location row per county. Returns the number of rows."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from app.exposure.catalog import seed_county_targets
    from app.exposure.edm_ingest import demo_edm_name

    grouped: dict[str, dict] = {}
    for target in seed_county_targets(contract):
        if target.tiv_m <= 0 or not target.geography_id:
            continue
        prefix = PLATFORM_TO_ERT.get(target.peril, target.peril)
        column = _PERIL_COLUMNS.get(prefix)
        if column is None:
            continue
        slot = grouped.get(target.geography_id)
        if slot is None:
            slot = {
                "name": target.name,
                "lat": target.lat,
                "lon": target.lon,
                "perils": {},
            }
            grouped[target.geography_id] = slot
        slot["perils"][column] = slot["perils"].get(column, 0.0) + _dollars(target.tiv_m)

    rows: list[dict] = []
    for index, (geography_id, slot) in enumerate(sorted(grouped.items())):
        fips = _us_fips(geography_id)
        county_name = str(slot["name"] or geography_id).split(",")[0].strip()
        record = {
            "LOCID": f"{contract.programme_id}-{index + 1}",
            "LATITUDE": float(slot["lat"] or 0.0),
            "LONGITUDE": float(slot["lon"] or 0.0),
            "STATECODE": fips[0] if fips else "",
            "COUNTY": county_name,
            "COUNTYCODE": fips[1] if fips else "",
            "GEOID": "" if fips else geography_id,
            "PORTNUM": "1",
            "PORTNAME": "Demo",
            "PORTID": demo_edm_name(contract.programme_id),
        }
        record.update(_row_attributes(contract.programme_id, geography_id))
        for column in _PERIL_COLUMNS.values():
            record[column] = float(slot["perils"].get(column, 0.0))
        rows.append(record)
    if not rows:
        return 0
    columns = list(rows[0].keys())
    table = pa.table({name: [row[name] for row in rows] for name in columns})
    dest.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, dest)
    return len(rows)


def seed_demo_locations() -> None:
    """Ingest a demo location file for each seeded programme that does not have one.

    An existing upload is left alone. The startup flag off does not write a file
    and does not delete one.
    """
    from app.db.database import get_session
    from app.db.models import ContractRecord
    from app.exposure.edm_ingest import demo_edm_name, ingest_ert_fast_parquet
    from app.exposure.edm_rollups import programme_has_location_snapshot
    from app.exposure.stored_exposure import seed_demo_book_enabled
    from app.services.actor_identity import system_actor
    from app.services.contracts import ContractStore

    if not seed_demo_book_enabled():
        return
    pending = []
    for contract in ContractStore().list_contracts():
        with get_session() as db:
            rec = db.get(ContractRecord, contract.programme_id)
            flagged = bool(rec and rec.seeded_demo)
        if not flagged or programme_has_location_snapshot(contract.programme_id):
            continue
        pending.append(contract)
    if not pending:
        return
    with system_actor("Demo book"):
        for contract in pending:
            dest = Path(tempfile.mkdtemp(prefix="rl-demo-")) / "locations.parquet"
            written = write_demo_location_parquet(contract, dest)
            if written <= 0:
                continue
            ingest_ert_fast_parquet(
                dest,
                edm_name=demo_edm_name(contract.programme_id),
                programme_id=contract.programme_id,
                cedent_name=contract.cedent_name,
                currency=contract.currency or "USD",
                keep_demo=True,
            )
            with get_session() as db:
                rec = db.get(ContractRecord, contract.programme_id)
                if rec is not None:
                    rec.seeded_demo = True
                    db.commit()
