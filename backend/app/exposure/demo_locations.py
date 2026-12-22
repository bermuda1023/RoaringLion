"""Demo location files in the shape of a real EDM.

Each seeded programme gets one file of ordinary buildings: homes mostly in the
hundreds of thousands to a few million, commercial and industrial higher,
spread on the county's interior sample points. County insured value still
matches the county schedule. The file is written once, in programme-sized
steps, and an interrupted run resumes. The request path does not build rows.
"""

from __future__ import annotations

import json
import logging
import os
import random
import tempfile
import threading
import time
from pathlib import Path

from app.exposure.edm_schema import PLATFORM_TO_ERT

log = logging.getLogger(__name__)

_PROGRESS_KEY = "demo_location_seed_v2"
_TARGET_MEAN = 1_600_000
_FULL_MIN = 100_000
_FULL_MAX = 250_000
_BATCH = 4_000

_PERIL_COLUMNS = {
    "EQ": "EQ_EXPLIM_NET",
    "WS": "WS_EXPLIM_NET",
    "CS": "CS_EXPLIM_NET",
    "FL": "FL_EXPLIM_NET",
    "FR": "FR_EXPLIM_NET",
    "TR": "TR_EXPLIM_NET",
    "CY": "CY_EXPLIM_NET",
}

# code, scheme, weight, low dollars, high dollars.
_OCC_BANDS = (
    ("1", "RMS", 88, 250_000, 2_200_000),
    ("2", "RMS", 6, 1_500_000, 15_000_000),
    ("3", "RMS", 2, 4_000_000, 30_000_000),
    ("4", "RMS", 2, 40_000, 400_000),
    ("99", "RMS", 1, 200_000, 4_000_000),
    (None, None, 1, 200_000, 2_000_000),
)
_OCC_WEIGHT = sum(row[2] for row in _OCC_BANDS)

_YEARS = (None, 999, 1958, 1984, 2003, 2016, None, 1966, 2008, 2012)
_STORIES = (None, 0, 1, 2, 5, 12, 3, None, 8, 4)
_COAST_MILES = (None, None, 0.0, 0.25, 0.75, 1.5, 3.5, 8.0, 20.0, None)
_COMMON_CONSTRUCTION = (
    (None, None),
    ("RMS", "99"),
    ("RMS", "1"),
    ("RMS", "2"),
    ("RMS", "3"),
    ("RMS", "4"),
    ("RMS", "1"),
    ("RMS", "2"),
)
_RARE_CONSTRUCTION = (("RMS", "5"), ("RMS", "6"))

_thread_guard = threading.Lock()
_thread: threading.Thread | None = None


def _env_cap() -> int | None:
    raw = os.getenv("ROARING_LION_DEMO_LOCATION_CAP", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return None


def _budget_label() -> str:
    cap = _env_cap()
    return "full" if cap is None else f"cap-{cap}"


def _blocking() -> bool:
    return os.getenv("ROARING_LION_DEMO_SEED_BLOCKING", "").strip().lower() in {"1", "true", "yes", "on"}


def _fix_drift(out: dict, target: int, order: list) -> dict:
    drift = target - sum(out.values())
    if not order:
        return out
    index = 0
    guard = 0
    while drift != 0 and guard < len(order) * 4:
        key = order[index % len(order)]
        if drift > 0:
            out[key] += 1
            drift -= 1
        elif out[key] > 1:
            out[key] -= 1
            drift += 1
        else:
            guard += 1
        index += 1
        guard += 1
    if drift != 0 and order:
        out[order[0]] += drift
    return out


def plan_location_counts(dollars: dict, *, full: bool = False) -> dict:
    """How many buildings each county gets. Keys are whatever the caller uses.

    ``full`` ignores the test cap and aims at 100,000 to 250,000 buildings
    when the dollars support an ordinary building value.
    """
    positive = {key: int(value) for key, value in dollars.items() if int(value) > 0}
    if not positive:
        return {}
    raw = {key: max(1, min(value, int(round(value / _TARGET_MEAN)))) for key, value in positive.items()}
    total = sum(raw.values())
    cap = None if full else _env_cap()
    target: int | None
    if cap is not None:
        target = cap
    elif total > _FULL_MAX:
        target = _FULL_MAX
    elif total < _FULL_MIN and sum(positive.values()) // _FULL_MIN >= 250_000:
        target = _FULL_MIN
    else:
        target = None
    if target is None or total == target:
        return raw
    target = max(target, len(raw))
    if total > target:
        extra = target - len(raw)
        weights = {key: max(0, count - 1) for key, count in raw.items()}
        weight_sum = sum(weights.values()) or 1
        out = {key: 1 + int(extra * weights[key] / weight_sum) for key in raw}
    else:
        room = {key: max(0, positive[key] - raw[key]) for key in raw}
        room_sum = sum(room.values()) or 1
        extra = min(target - total, sum(room.values()))
        out = {key: raw[key] + int(extra * room[key] / room_sum) for key in raw}
        target = sum(raw.values()) + extra
    order = sorted(out, key=lambda key: positive[key], reverse=True)
    return _fix_drift(out, target, order)


def _pick_band(rng: random.Random) -> tuple:
    pick = rng.randrange(_OCC_WEIGHT)
    cursor = 0
    for band in _OCC_BANDS:
        cursor += band[2]
        if pick < cursor:
            return band
    return _OCC_BANDS[0]


def _scale_weights(weights: list[int], total: int) -> list[int]:
    """Integer pieces that sum to ``total``. Each piece stays at least 1 when the total allows it."""
    count = len(weights)
    total = int(total)
    if count == 0:
        return []
    if count == 1:
        return [total]
    safe = [max(1, weight) for weight in weights]
    weight_sum = sum(safe)
    out = [int(total * weight / weight_sum) for weight in safe]
    drift = total - sum(out)
    order = sorted(range(count), key=lambda index: safe[index], reverse=True)
    step = 0
    while drift > 0:
        out[order[step % count]] += 1
        drift -= 1
        step += 1
    while drift < 0 and step < count * 5:
        index = order[step % count]
        if out[index] > 0:
            out[index] -= 1
            drift += 1
        step += 1
    if drift != 0:
        out[order[0]] += drift
    return out


def split_location_dollars(total: int, count: int, rng: random.Random) -> list[int]:
    """Split a county's dollars into building values that sum exactly."""
    total = int(total)
    count = max(1, min(int(count), max(1, total)))
    if count == 1:
        return [total]
    weights = []
    for _ in range(count):
        band = _pick_band(rng)
        weights.append(rng.randint(band[3], band[4]))
    return _scale_weights(weights, total)


def _us_fips(geography_id: str) -> tuple[str, str] | None:
    parts = geography_id.split("-")
    if len(parts) == 3 and parts[0] == "US" and len(parts[1]) == 2 and len(parts[2]) == 5 and parts[2].isdigit():
        return parts[1], parts[2]
    return None


def place_demo_points(geography_id: str, lat: float, lon: float, count: int) -> list[tuple[float, float]]:
    """Points inside the county, on land where the state polygon confirms it."""
    from app.exposure.hurricane_impact import county_geo
    from app.exposure.state_geo import state_containing

    count = max(0, int(count))
    parsed = _us_fips(geography_id)
    if parsed:
        meta = county_geo().get(parsed[1])
        if meta is not None and meta.samples:
            on_land = [point for point in meta.samples if state_containing(point[0], point[1]) == meta.state_usps]
            samples = on_land or list(meta.samples)
            return [samples[index % len(samples)] for index in range(count)]
        if meta is not None:
            return [(meta.lat, meta.lon)] * count
    points: list[tuple[float, float]] = []
    for index in range(count):
        row, col = divmod(index % 49, 7)
        points.append((float(lat) + (row - 3) * 0.004, float(lon) + (col - 3) * 0.004))
    return points


def _construction_pool(programme_id: str) -> tuple:
    """Most programmes write homes and commercial. About a quarter skip the rare codes."""
    rng = random.Random(f"roaring-lion-demo-v2-pool:{programme_id}")
    if rng.random() < 0.25:
        return _COMMON_CONSTRUCTION
    return _COMMON_CONSTRUCTION + _RARE_CONSTRUCTION


def county_targets(contract) -> dict[str, dict]:
    """County schedule for one programme: name, coordinate, and dollars by peril column."""
    from app.exposure.catalog import seed_county_targets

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
                "lat": float(target.lat or 0.0),
                "lon": float(target.lon or 0.0),
                "perils": {},
            }
            grouped[target.geography_id] = slot
        dollars = int(round(float(target.tiv_m) * 1_000_000))
        slot["perils"][column] = slot["perils"].get(column, 0) + dollars
    return grouped


def write_demo_location_parquet(contract, dest: Path, *, slots: dict | None = None, counts: dict | None = None) -> int:
    """Write the programme's buildings. Returns the number of rows."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from app.exposure.edm_ingest import demo_edm_name

    slots = county_targets(contract) if slots is None else slots
    if counts is None:
        dollars = {
            geography_id: int(max(slot["perils"].values()))
            for geography_id, slot in slots.items()
            if slot["perils"]
        }
        counts = plan_location_counts(dollars)
    schema = pa.schema(
        [
            ("LOCID", pa.string()),
            ("LATITUDE", pa.float64()),
            ("LONGITUDE", pa.float64()),
            ("STATECODE", pa.string()),
            ("COUNTY", pa.string()),
            ("COUNTYCODE", pa.string()),
            ("GEOID", pa.string()),
            ("PORTNUM", pa.string()),
            ("PORTNAME", pa.string()),
            ("PORTID", pa.string()),
            ("YEARBUILT", pa.float64()),
            ("CONSTRSCHEME", pa.string()),
            ("CONSTRCODE", pa.string()),
            ("OCCTYPE", pa.string()),
            ("OCCSCHEME", pa.string()),
            ("NUMSTORIES", pa.float64()),
            ("DISTCOAST", pa.float64()),
            *[(column, pa.float64()) for column in _PERIL_COLUMNS.values()],
        ]
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    writer = None
    batch: list[dict] = []
    written = 0
    pool = _construction_pool(contract.programme_id)
    edm = demo_edm_name(contract.programme_id)

    def flush() -> None:
        nonlocal writer
        if not batch:
            return
        table = pa.Table.from_pylist(batch, schema=schema)
        if writer is None:
            writer = pq.ParquetWriter(dest, schema, compression="zstd")
        writer.write_table(table)
        batch.clear()

    for geography_id in sorted(slots):
        slot = slots[geography_id]
        if not slot["perils"]:
            continue
        count = max(1, int(counts.get(geography_id, 1)))
        display = int(max(slot["perils"].values()))
        rng = random.Random(f"roaring-lion-demo-v2:{contract.programme_id}:{geography_id}")
        drawn: list[tuple[int, tuple]] = []
        for _ in range(count):
            band = _pick_band(rng)
            drawn.append((rng.randint(band[3], band[4]), band))
        display_column = max(slot["perils"], key=lambda column: slot["perils"][column])
        pieces = _scale_weights([weight for weight, _band in drawn], display)
        fips = _us_fips(geography_id)
        county_name = str(slot["name"] or geography_id).split(",")[0].strip()
        points = place_demo_points(geography_id, slot["lat"], slot["lon"], count)
        for index, (_weight, band) in enumerate(drawn):
            lat, lon = points[index]
            record = {
                "LOCID": f"{contract.programme_id}:{geography_id}:{index + 1}",
                "LATITUDE": float(lat),
                "LONGITUDE": float(lon),
                "STATECODE": fips[0] if fips else "",
                "COUNTY": county_name,
                "COUNTYCODE": fips[1] if fips else "",
                "GEOID": "" if fips else geography_id,
                "PORTNUM": "1",
                "PORTNAME": "Demo",
                "PORTID": edm,
            }
            scheme, code = pool[rng.randrange(len(pool))]
            record.update(
                {
                    "YEARBUILT": _YEARS[rng.randrange(len(_YEARS))],
                    "CONSTRSCHEME": scheme,
                    "CONSTRCODE": code,
                    "OCCTYPE": band[0],
                    "OCCSCHEME": band[1],
                    "NUMSTORIES": _STORIES[rng.randrange(len(_STORIES))],
                    "DISTCOAST": _COAST_MILES[rng.randrange(len(_COAST_MILES))],
                }
            )
            for column in _PERIL_COLUMNS.values():
                dollars = int(slot["perils"].get(column, 0))
                if column == display_column:
                    record[column] = float(pieces[index])
                elif display:
                    record[column] = float(int(round(dollars * pieces[index] / display)))
                else:
                    record[column] = 0.0
            batch.append(record)
            written += 1
            if len(batch) >= _BATCH:
                flush()
        flush()
    if writer is not None:
        writer.close()
    return written


def _progress() -> set[str]:
    from app.db.database import get_session
    from app.db.models import DeskPreferenceRecord

    with get_session() as db:
        row = db.get(DeskPreferenceRecord, _PROGRESS_KEY)
        if row is None:
            return set()
        try:
            data = json.loads(row.value_json or "{}")
        except json.JSONDecodeError:
            return set()
        if data.get("version") != 2 or data.get("budget") != _budget_label():
            return set()
        return {str(item) for item in data.get("done") or []}


def _mark_done(programme_id: str) -> None:
    from app.db.database import get_session
    from app.db.models import DeskPreferenceRecord

    with get_session() as db:
        row = db.get(DeskPreferenceRecord, _PROGRESS_KEY)
        data = {"version": 2, "budget": _budget_label(), "done": []}
        if row is not None:
            try:
                loaded = json.loads(row.value_json or "{}")
            except json.JSONDecodeError:
                loaded = {}
            if loaded.get("version") == 2 and loaded.get("budget") == _budget_label():
                data = loaded
        done = [str(item) for item in data.get("done") or []]
        if programme_id not in done:
            done.append(programme_id)
        data["done"] = done
        payload = json.dumps(data)
        if row is None:
            db.add(DeskPreferenceRecord(pref_key=_PROGRESS_KEY, value_json=payload))
        else:
            row.value_json = payload
        db.commit()


def _demo_snapshot_ready(programme_id: str) -> bool:
    """True when this programme already has its demo location file stored."""
    from app.db.database import get_session
    from app.db.models import ExposureSnapshotRecord
    from app.exposure.edm_ingest import demo_edm_name

    expected = demo_edm_name(programme_id)
    with get_session() as db:
        rows = (
            db.query(ExposureSnapshotRecord.location_count)
            .filter(
                ExposureSnapshotRecord.programme_id == programme_id,
                ExposureSnapshotRecord.edm_name == expected,
            )
            .all()
        )
    return any(int(count or 0) > 0 for (count,) in rows)


def demo_seed_status() -> dict[str, int | bool]:
    """How far the background demo seed has got. Totals stay hidden while it runs."""
    from app.db.database import get_session
    from app.db.models import ContractRecord
    from app.exposure.stored_exposure import seed_demo_book_enabled

    if not seed_demo_book_enabled():
        return {"running": False, "done": 0, "total": 0}
    with get_session() as db:
        flagged = [
            pid
            for (pid,) in db.query(ContractRecord.programme_id)
            .filter(ContractRecord.seeded_demo.is_(True))
            .all()
        ]
    done_ids = _progress()
    done = 0
    for pid in flagged:
        if pid in done_ids or _demo_snapshot_ready(pid) or not _demo_file_only(pid):
            done += 1
    total = len(flagged)
    alive = _thread is not None and _thread.is_alive()
    return {"running": bool(alive or (total > 0 and done < total)), "done": done, "total": total}


def _demo_file_only(programme_id: str) -> bool:
    from app.db.database import get_session
    from app.db.models import ExposureSnapshotRecord
    from app.exposure.edm_ingest import demo_edm_name

    expected = demo_edm_name(programme_id)
    with get_session() as db:
        names = [
            name
            for (name,) in db.query(ExposureSnapshotRecord.edm_name)
            .filter(ExposureSnapshotRecord.programme_id == programme_id)
            .all()
        ]
    return not names or all(name == expected for name in names)


def seed_demo_locations() -> None:
    """Write and ingest the demo file for each seeded programme that still needs it.

    The startup flag off does not write a file and does not delete one. A
    programme that already has a real upload is left alone.
    """
    import fcntl

    from app.db.database import get_data_dir, get_session
    from app.db.models import ContractRecord
    from app.exposure.edm_ingest import demo_edm_name, ingest_ert_fast_parquet
    from app.exposure.stored_exposure import seed_demo_book_enabled
    from app.services.actor_identity import system_actor
    from app.services.contracts import ContractStore

    if not seed_demo_book_enabled():
        return
    lock_path = get_data_dir() / "demo-location-seed.lock"
    lock_file = lock_path.open("a+")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return
    try:
        done = _progress()
        pending = []
        for contract in ContractStore().list_contracts():
            if contract.programme_id in done:
                continue
            with get_session() as db:
                rec = db.get(ContractRecord, contract.programme_id)
                flagged = bool(rec and rec.seeded_demo)
            if not flagged:
                continue
            if not _demo_file_only(contract.programme_id):
                _mark_done(contract.programme_id)
                continue
            if _demo_snapshot_ready(contract.programme_id):
                # A restart must not write the file again when it is already stored.
                _mark_done(contract.programme_id)
                continue
            pending.append(contract)
        if not pending:
            return
        grouped = {contract.programme_id: county_targets(contract) for contract in pending}
        dollars = {
            (programme_id, geography_id): int(max(slot["perils"].values()))
            for programme_id, slots in grouped.items()
            for geography_id, slot in slots.items()
            if slot["perils"]
        }
        counts = plan_location_counts(dollars)
        with system_actor("Demo book"):
            for contract in pending:
                programme_id = contract.programme_id
                try:
                    slots = grouped[programme_id]
                    programme_counts = {
                        geography_id: counts.get((programme_id, geography_id), 1)
                        for geography_id in slots
                    }
                    dest = Path(tempfile.mkdtemp(prefix="rl-demo-")) / "locations.parquet"
                    written = write_demo_location_parquet(
                        contract,
                        dest,
                        slots=slots,
                        counts=programme_counts,
                    )
                    if written > 0:
                        from app.exposure.edm_ingest import EXPOSURE_WRITE_LOCK, IngestError

                        with EXPOSURE_WRITE_LOCK:
                            # Recheck under the same lock the upload uses. An
                            # upload that finished while the file was written
                            # must not sit beside these demo rows.
                            if not _demo_file_only(programme_id):
                                _mark_done(programme_id)
                                continue
                            try:
                                ingest_ert_fast_parquet(
                                    dest,
                                    edm_name=demo_edm_name(programme_id),
                                    programme_id=programme_id,
                                    cedent_name=contract.cedent_name,
                                    currency=contract.currency or "USD",
                                    keep_demo=True,
                                )
                            except IngestError:
                                if not _demo_file_only(programme_id):
                                    _mark_done(programme_id)
                                    continue
                                raise
                    _mark_done(programme_id)
                except Exception:
                    log.exception("Demo location seed failed for %s", programme_id)
                    if _blocking():
                        raise
    finally:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()


def schedule_demo_location_seed() -> None:
    """Seed in the background so the process can serve health immediately.

    Tests set ``ROARING_LION_DEMO_SEED_BLOCKING`` and wait for the seed.
    """
    from app.exposure.stored_exposure import seed_demo_book_enabled

    if not seed_demo_book_enabled():
        return
    if _blocking():
        seed_demo_locations()
        return
    global _thread
    with _thread_guard:
        if _thread is not None and _thread.is_alive():
            return
        def _background() -> None:
            # Let the process bind its port before the first programme is written.
            time.sleep(0.5)
            seed_demo_locations()

        _thread = threading.Thread(target=_background, name="demo-location-seed", daemon=True)
        _thread.start()
