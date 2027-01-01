"""Canonical Parquet Simulation-Set Registry, Column Mapper, and Industry Catalog Store."""

from __future__ import annotations

import ctypes
import gc
import io
import json
import os
import re
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.db.database import get_data_dir, get_session
from app.db.models import SimSetRecord
from app.engine.elt_simulator import (
    VENDOR_ELT_TRIALS,
    elt_content_seed,
    elt_input_warnings,
    elt_rows_to_arrays,
    made_up_day_warning,
    repeat_days_for,
    simulate_elt_arrays_to_yelt,
    simulate_elt_to_yelt,
)
from app.engine.sim_generator import REGION_PERILS, RP_TO_ID, YeltTable, generate_synthetic_sim_set, rp_keys_for
from app.engine.trial_map import (
    BOOK_TRIALS,
    BookYearMap,
    book_sim_set_id,
    book_view_report,
    build_book_year_map,
    is_book_sim_set_id,
    keys_missing_from_year_map,
    map_cross_vendor_to_master,
    map_to_book_view,
    merge_sketches,
    occurrence_sketch,
    sketch_overlap,
    year_map_hash,
)
from app.services.event_rates import apply_event_rates, join_event_rates_with_day_source
from app.models.domain import BreadcrumbStep
from app.models.enums import SimSetFormat
from app.models.phase1 import EltIngestRequest, LossFileRecord, SimSetDetail
from app.services.loss_catalogue import (
    CatalogueError,
    check_elt_rows,
    check_yelt_arrays,
    convert_elt_row_units,
    convert_to_stored,
    declared_trial_count_from_rows,
    declared_unit_from_rows,
    find_named_col,
    maybe_decompress_gzip,
    normalize_unit,
    parse_csv_rows,
    require_known_region_peril,
    resolve_loss_unit,
    resolve_num_trials,
    size_warning,
    unit_from_header,
    validate_csv_not_truncated,
    LOSS_COL_ALIASES,
    MEAN_COL_ALIASES,
    TRIAL_COUNT_COLS,
    UNIT_COLS,
)
from app.services.loss_files import files_from_keys, files_from_stored, loss_file
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.runtime_profile import get_runtime_profile
from app.services.safe_ids import assert_inside_root, safe_file_id


# Base, industry, and a few programme or reshaped tables on 2 GB starter_cloud;
# scales to 512+ on onprem / enterprise_cloud via get_runtime_profile().
_YELT_CACHE_MAX = 6


def _effective_yelt_cache_max() -> int:
    prof = get_runtime_profile()
    if prof.profile == "starter_cloud" and "KRAKEN_YELT_CACHE_MAX" not in os.environ:
        return _YELT_CACHE_MAX
    return max(1, prof.yelt_cache_max)


# One book view is built at a time, so two tables on one catalogue cannot write its year map at once.
_BOOK_VIEW_LOCK = threading.RLock()
# A table joins a catalogue's shared year map when at least this share of its (trial, event)
# pairs (or of the map's) is found in the other. Unrelated tables that only share a label score near 0.
_SAME_CATALOGUE_MIN_OVERLAP = 0.25


def _catalogue_key(vendor: Any, event_catalog_id: str, num_trials: int) -> str:
    """Label part of the 'same vendor catalogue' test: vendor, catalogue id and native trial count."""
    vendor_txt = str(getattr(vendor, "value", vendor) or "NONE").upper()
    return f"{vendor_txt}|{(event_catalog_id or '').strip()}|{int(num_trials)}"


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _sim_dir() -> Path:
    d = get_data_dir() / "sim_sets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sim_parquet_path(sim_set_id: str) -> Path:
    """The file for a sim set. Refuses an id that is not a plain file name or that leaves the folder."""
    root = _sim_dir()
    path = root / f"{safe_file_id(sim_set_id, 'sim set id')}.parquet"
    assert_inside_root(path, root, "sim set")
    return path


def _trim_memory() -> None:
    """Release unused PyArrow/Python/glibc heap pages back to the OS (keeps RSS within the 1400 MB process cap on 2 GB RAM containers)."""
    try:
        pa.default_memory_pool().release_unused()
    except Exception:
        pass
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


_GROUP_COL_PREFIX = "grp__"


def _vmeta_path(parquet_path: Path) -> Path:
    return parquet_path.with_suffix(".vmeta.json")


def write_yelt_parquet(table: YeltTable, path: Path) -> None:
    """Write a YELT Parquet file atomically via a temporary sibling file + `os.replace`.

    Guarantees read-only shared-storage compute workers (`/data:ro`) never observe a
    partially written Parquet file or incomplete footer.
    """
    n = int(len(table.losses))
    chunk = 250_000
    writer = None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex[:10]}.tmp")
    group_losses = getattr(table, "group_losses", None) or {}
    valid_groups = {
        str(k): np.asarray(v, dtype=np.float64)
        for k, v in group_losses.items()
        if str(k) and len(v) == n
    }
    succeeded = False
    try:
        for start in range(0, max(n, 1), chunk):
            end = min(n, start + chunk) if n else 0
            cols: dict[str, Any] = {
                "trial_id": pa.array(table.trial_ids[start:end], type=pa.uint32()),
                "event_id": pa.array(table.event_ids[start:end], type=pa.uint64()),
                "day_of_year": pa.array(table.day_of_year[start:end], type=pa.uint16()),
                "rp_id": pa.array(table.rp_ids[start:end], type=pa.int32()),
                "loss_amount": pa.array(table.losses[start:end], type=pa.float64()),
            }
            for g_name, g_arr in sorted(valid_groups.items()):
                cols[f"{_GROUP_COL_PREFIX}{g_name}"] = pa.array(g_arr[start:end], type=pa.float64())
            pa_table = pa.table(cols)
            if writer is None:
                writer = pq.ParquetWriter(tmp_path, pa_table.schema, compression="zstd")
            if n:
                writer.write_table(pa_table)
            del pa_table
            pa.default_memory_pool().release_unused()
            if not n:
                break
        if writer is not None:
            writer.close()
            writer = None
        os.replace(tmp_path, path)
        succeeded = True
    finally:
        if writer is not None:
            writer.close()
        if not succeeded and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    pvm = getattr(table, "peril_vendor_map", None)
    vm_path = _vmeta_path(path)
    try:
        if isinstance(pvm, dict) and pvm:
            tmp_vm = vm_path.with_name(f".{vm_path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp_vm.write_text(json.dumps({"peril_vendor_map": dict(pvm)}), encoding="utf-8")
            os.replace(tmp_vm, vm_path)
        elif vm_path.exists():
            vm_path.unlink(missing_ok=True)
    except Exception:
        pass
    _trim_memory()


def _stored_rp_keys(rec: SimSetRecord) -> list[str] | None:
    raw = getattr(rec, "rp_keys_json", None) or "[]"
    try:
        keys = json.loads(raw)
    except json.JSONDecodeError:
        keys = []
    if isinstance(keys, list) and keys:
        return [str(k) for k in keys]
    return None


def read_yelt_parquet(rec: SimSetRecord) -> YeltTable:
    pa_table = pq.read_table(rec.parquet_path)
    group_losses: dict[str, np.ndarray] | None = None
    grp_cols = [c for c in pa_table.column_names if c.startswith(_GROUP_COL_PREFIX)]
    if grp_cols:
        group_losses = {
            c[len(_GROUP_COL_PREFIX) :]: np.ascontiguousarray(pa_table[c].to_numpy(), dtype=np.float64)
            for c in grp_cols
        }
    pvm: dict[str, str] | None = None
    try:
        vm_path = _vmeta_path(Path(rec.parquet_path))
        if vm_path.exists():
            raw_vm = json.loads(vm_path.read_text(encoding="utf-8"))
            if isinstance(raw_vm, dict) and isinstance(raw_vm.get("peril_vendor_map"), dict):
                pvm = {str(k): str(v) for k, v in raw_vm["peril_vendor_map"].items()}
    except Exception:
        pvm = None
    out = YeltTable(
        sim_set_id=rec.sim_set_id,
        name=rec.name,
        event_catalog_id=rec.event_catalog_id,
        num_trials=rec.num_trials,
        currency=rec.currency,
        trial_ids=np.ascontiguousarray(pa_table["trial_id"].to_numpy(), dtype=np.uint32),
        event_ids=np.ascontiguousarray(pa_table["event_id"].to_numpy(), dtype=np.uint64),
        day_of_year=np.ascontiguousarray(pa_table["day_of_year"].to_numpy(), dtype=np.uint16),
        rp_ids=np.ascontiguousarray(pa_table["rp_id"].to_numpy(), dtype=np.int32),
        losses=np.ascontiguousarray(pa_table["loss_amount"].to_numpy(), dtype=np.float64),
        content_hash=rec.content_hash,
        region_peril_keys=_stored_rp_keys(rec),
        group_losses=group_losses,
        peril_vendor_map=pvm,
    )
    del pa_table
    pa.default_memory_pool().release_unused()
    return out


def _upload_currency(
    stated: str | None,
    df: Any,
    header: list[str],
    loss_col: str | None,
    *,
    what: str,
) -> tuple[str, list[str]]:
    """Currency label for an uploaded loss file, and the warnings that go with it.

    Order: the currency typed on the upload, a currency column in the file (one value
    only; mixed values are refused), a currency named in the loss column header. When
    none of these exists the label is "not stated". Nothing is stamped USD by default,
    because the label drives automatic conversion.
    """
    from app.services.currency import (
        currency_from_header,
        currency_from_values,
        find_currency_column,
        resolve_loss_file_currency,
    )

    try:
        file_currency = None
        col = find_currency_column(header)
        if col and col in getattr(df, "columns", []):
            file_currency = currency_from_values(df[col].unique().to_list(), what=what)
        if file_currency is None:
            file_currency = currency_from_header(loss_col)
        return resolve_loss_file_currency(stated, file_currency, what=what)
    except CatalogueError:
        raise
    except ValueError as exc:
        raise CatalogueError(str(exc)) from exc


def build_aligned_industry_catalog(base_yelt: YeltTable, seed: int = 20269999) -> YeltTable:
    """Build an event-aligned Industry Loss YELT ($B) sharing the exact (trial_id, event_id) space.

    Industry losses are correlated with cedent indemnity losses (realistic market-share scaling
    plus idiosyncratic basis noise) so ILW basis risk & hedge effectiveness are authentic.
    """
    rng = np.random.default_rng(seed)
    # Market-share inverse multipliers converting cedent $M loss to industry $B loss
    # e.g., $100M cedent FL wind loss ~ $50B industry event on average
    rp_scale_to_bn = np.array(
        [
            0.48, 0.42, 0.38, 0.55, 0.50, 0.32,  # original 6
            0.40, 0.45, 0.25, 0.28, 0.36, 0.30, 0.35,  # expanded 7
        ],
        dtype=np.float64,
    )
    scales = rp_scale_to_bn[np.clip(base_yelt.rp_ids, 0, len(rp_scale_to_bn) - 1)]
    # LogNormal basis noise (mean ~ 1.0, CV ~ 22%) so indemnity vs index has realistic basis risk
    basis_noise = rng.lognormal(mean=-0.024, sigma=0.22, size=len(base_yelt.losses))
    ind_losses_bn = np.ascontiguousarray(base_yelt.losses * scales * basis_noise, dtype=np.float64)

    sim_id = "ind-synth-cat-v1-100k"
    chash = canonical_hash({
        "sim_set_id": sim_id,
        "parent_catalog": base_yelt.event_catalog_id,
        "num_trials": base_yelt.num_trials,
        "sum_bn": round(float(ind_losses_bn.sum()), 4),
    })
    return YeltTable(
        sim_set_id=sim_id,
        name="Background Industry Loss Catalog — SYNTH_CAT_V1 ($B)",
        event_catalog_id=base_yelt.event_catalog_id,
        num_trials=base_yelt.num_trials,
        currency="USD",
        trial_ids=base_yelt.trial_ids.copy(),
        event_ids=base_yelt.event_ids.copy(),
        day_of_year=base_yelt.day_of_year.copy(),
        rp_ids=base_yelt.rp_ids.copy(),
        losses=ind_losses_bn,
        content_hash=chash,
    )


def _loss_file_models(rec: SimSetRecord) -> list[LossFileRecord]:
    files = files_from_stored(
        getattr(rec, "loss_files_json", "[]"),
        json.loads(rec.region_perils_json or "[]"),
        sim_set_id=rec.sim_set_id,
        name=rec.name,
    )
    return [LossFileRecord.model_validate(item) for item in files]


class SimSetStore:
    """Persistent Parquet + SQLite registry for YELT, ELT-simulated, and Industry simulation sets."""

    def __init__(self) -> None:
        self._cache: OrderedDict[str, YeltTable] = OrderedDict()
        self._aal_cache: OrderedDict[tuple[str, str], float] = OrderedDict()
        # Catalogue year-map index files read from disk, keyed by path, with the file stamp they were read at.
        self._year_map_index_memo: dict[str, tuple[tuple[int, int], dict]] = {}
        self._year_map_memo: OrderedDict[tuple[str, str], BookYearMap] = OrderedDict()
        # Counts year-map builds, so a caller loading several book views can tell that one changed under it.
        self._year_map_builds = 0

    def _remember_aal(self, sim_set_id: str, content_hash: str, aal: float) -> None:
        key = (sim_set_id, content_hash or "")
        if key in self._aal_cache:
            self._aal_cache.move_to_end(key)
        self._aal_cache[key] = aal
        while len(self._aal_cache) > 256:
            self._aal_cache.popitem(last=False)

    def remember_yelt(self, table: YeltTable) -> None:
        """Keep a loaded table, dropping the least recently used past the cap."""
        sid = table.sim_set_id
        self._remember_aal(
            sid,
            getattr(table, "content_hash", "") or "",
            round(float(table.losses.sum()) / max(table.num_trials, 1), 4),
        )
        if sid in self._cache:
            self._cache.move_to_end(sid)
        self._cache[sid] = table
        cap = _effective_yelt_cache_max()
        while len(self._cache) > cap:
            self._cache.popitem(last=False)

    def ensure_seeded(self, num_trials: int = 100_000) -> tuple[YeltTable, YeltTable]:
        with get_session() as db:
            base_rec = db.get(SimSetRecord, "sim-synth-cat-v1-100k")
            ind_rec = db.get(SimSetRecord, "ind-synth-cat-v1-100k")

            base_rps = set(json.loads(base_rec.region_perils_json or "[]")) if base_rec else set()
            ind_rps = set(json.loads(ind_rec.region_perils_json or "[]")) if ind_rec else set()
            expected_rps = set(REGION_PERILS)

            if base_rec and Path(base_rec.parquet_path).exists() and expected_rps.issubset(base_rps):
                base_yelt = self.get_yelt(base_rec.sim_set_id)
            else:
                base_yelt = generate_synthetic_sim_set(num_trials=num_trials)
                self._persist(db, base_yelt, SimSetFormat.SYNTHETIC, is_industry=False)

            if ind_rec and Path(ind_rec.parquet_path).exists() and expected_rps.issubset(ind_rps):
                ind_yelt = self.get_yelt(ind_rec.sim_set_id)
            else:
                ind_yelt = build_aligned_industry_catalog(base_yelt)
                self._persist(db, ind_yelt, SimSetFormat.SYNTHETIC, is_industry=True)

            db.commit()
            _trim_memory()
            return base_yelt, ind_yelt

    def _persist(
        self,
        db,
        table: YeltTable,
        fmt: SimSetFormat,
        *,
        is_industry: bool,
        loss_files: list[dict] | None = None,
        vendor: str | None = None,
        book_sim_set_id: str | None = None,
    ) -> SimSetRecord:
        p = _sim_parquet_path(table.sim_set_id)
        write_yelt_parquet(table, p)
        keys = rp_keys_for(table)
        unique_rps = sorted({keys[int(i)] for i in np.unique(table.rp_ids) if 0 <= int(i) < len(keys)})
        files = loss_files if loss_files is not None else files_from_keys(
            unique_rps, sim_set_id=table.sim_set_id, name=table.name, vendor=vendor,
        )
        file_keys = sorted({str(item.get("regionPeril")) for item in files if item.get("regionPeril")})
        book_id = (book_sim_set_id or "").strip()
        if not book_id and int(table.num_trials) == BOOK_TRIALS:
            book_id = table.sim_set_id
        rec = SimSetRecord(
            sim_set_id=table.sim_set_id,
            name=table.name,
            source_format=fmt.value,
            event_catalog_id=table.event_catalog_id,
            num_trials=table.num_trials,
            total_events=int(len(table.losses)),
            currency=table.currency,
            region_perils_json=json.dumps(
                []
                if (len(table.losses) == 0 and str(table.sim_set_id).startswith("sim-vmerge-"))
                else (file_keys or unique_rps or REGION_PERILS)
            ),
            rp_keys_json=json.dumps(keys),
            book_sim_set_id=book_id,
            loss_files_json=json.dumps(files),
            parquet_path=str(p),
            content_hash=(table.content_hash or "")[:32],
            is_industry_catalog=is_industry,
        )
        db.merge(rec)
        self.remember_yelt(table)
        return rec

    def discard_sim_set(self, sim_set_id: str) -> None:
        """Remove a sim set that failed after persist so a rejected upload leaves nothing behind."""
        sid = (sim_set_id or "").strip()
        if not sid:
            return
        self._cache.pop(sid, None)
        try:
            path: Path | None = _sim_parquet_path(sid)
        except ValueError:
            path = None
        with get_session() as db:
            rec = db.get(SimSetRecord, sid)
            stored = Path(rec.parquet_path) if rec and rec.parquet_path else path
            if rec:
                db.delete(rec)
                db.commit()
        for candidate in {path, stored}:
            if candidate is None:
                continue
            try:
                # Only ever delete inside the sim-set folder, whatever the stored record says.
                assert_inside_root(candidate, _sim_dir(), "sim set")
                if candidate.exists():
                    candidate.unlink()
            except (OSError, ValueError):
                pass

    def get_yelt(self, sim_set_id: str) -> YeltTable:
        cached = self._cache.get(sim_set_id)
        if cached is not None:
            self._cache.move_to_end(sim_set_id)
            return cached
        with get_session() as db:
            rec = db.get(SimSetRecord, sim_set_id)
            if not rec:
                raise KeyError(f"SimSet not found: {sim_set_id}")
            table = read_yelt_parquet(rec)
            self.remember_yelt(table)
            return table

    def programme_yelt(self, sim_set_id: str, *, num_trials: int) -> YeltTable:
        """The programme's own YELT, or an empty table when none was uploaded."""
        from app.engine.sim_generator import blank_yelt

        sid = (sim_set_id or "").strip()
        if not sid:
            return blank_yelt(num_trials=num_trials)
        return self.get_yelt(sid)

    def invalidate_book_views_cache(self) -> None:
        """Evict cached book views after the active master catalogue or rho settings change."""
        for key in list(self._cache.keys()):
            if is_book_sim_set_id(key):
                self._cache.pop(key, None)

    def _book_meta_path(self, book_id: str) -> Path:
        return _sim_dir() / f"{book_id}.meta.json"

    def _read_book_meta(self, book_id: str) -> dict:
        meta_path = self._book_meta_path(book_id)
        if not meta_path.exists():
            return {}
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except Exception:
            return {}

    def _read_book_sig(self, book_id: str) -> str:
        return str(self._read_book_meta(book_id).get("master_sig") or "")

    def _write_book_sig(self, book_id: str, sig: str, info: dict | None = None) -> None:
        meta_path = self._book_meta_path(book_id)
        payload: dict[str, Any] = {"master_sig": sig}
        if info is not None:
            payload["book_view"] = info
        meta_path.write_text(json.dumps(payload), encoding="utf-8")

    def book_view_info(self, sim_set_id: str) -> dict | None:
        """What the book mapper applied to this table: rho per key, master keys tied, keys not tied."""
        sid = (sim_set_id or "").strip()
        if not sid:
            return None
        info = self._read_book_meta(book_sim_set_id(sid)).get("book_view")
        return info if isinstance(info, dict) else None

    # --- catalogue year maps -------------------------------------------------
    # Tables on one vendor catalogue share ONE native-year to book-year map. The maps
    # of a catalogue label are kept in one index file; each entry ("family") is a set
    # of tables that really share occurrences, with the map they all use.

    def _year_map_index_path(self, catalogue_key: str) -> Path:
        return _sim_dir() / f"bookmaps-{canonical_hash({'catalogue': catalogue_key})}.json"

    def _read_year_map_index(self, catalogue_key: str) -> dict:
        path = self._year_map_index_path(catalogue_key)
        try:
            st = path.stat()
        except OSError:
            return {"catalogue_key": catalogue_key, "families": []}
        stamp = (int(st.st_mtime_ns), int(st.st_size))
        memo = self._year_map_index_memo.get(str(path))
        if memo is not None and memo[0] == stamp:
            return memo[1]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            payload = None
        if not isinstance(payload, dict) or not isinstance(payload.get("families"), list):
            payload = {"catalogue_key": catalogue_key, "families": []}
        self._year_map_index_memo[str(path)] = (stamp, payload)
        return payload

    def _write_year_map_index(self, catalogue_key: str, families: list[dict]) -> None:
        path = self._year_map_index_path(catalogue_key)
        payload = {"catalogue_key": catalogue_key, "families": families}
        _write_atomic(path, json.dumps(payload).encode("utf-8"))
        self._year_map_index_memo.pop(str(path), None)

    def _family_file(self, family_id: str, kind: str) -> Path:
        return _sim_dir() / f"bookmap-{safe_file_id(family_id, 'year map')}.{kind}.npy"

    def _load_family_array(self, family_id: str, kind: str, dtype: Any) -> np.ndarray | None:
        try:
            path = self._family_file(family_id, kind)
            return np.ascontiguousarray(np.load(path, allow_pickle=False), dtype=dtype)
        except Exception:
            return None

    def _save_family_array(self, family_id: str, kind: str, arr: np.ndarray) -> None:
        buf = io.BytesIO()
        np.save(buf, arr, allow_pickle=False)
        _write_atomic(self._family_file(family_id, kind), buf.getvalue())

    def _drop_family_files(self, family_id: str) -> None:
        for kind in ("years", "sketch"):
            try:
                self._family_file(family_id, kind).unlink()
            except (OSError, ValueError):
                pass

    def _load_family_map(self, family: dict) -> BookYearMap | None:
        memo_key = (str(family.get("family_id") or ""), str(family.get("map_hash") or ""))
        hit = self._year_map_memo.get(memo_key)
        if hit is not None:
            self._year_map_memo.move_to_end(memo_key)
            return hit
        years = self._load_family_array(memo_key[0], "years", np.int32)
        if years is None or int(years.size) != int(family.get("book_trials") or 0):
            return None
        year_map = BookYearMap.from_payload(family, years)
        # A map file that does not match its recorded hash is not used; the map is built again.
        stored_ok = (
            years.size > 0
            and int(years.min()) >= 0
            and int(years.max()) < int(year_map.num_native_trials)
            and year_map_hash(year_map.catalogue_key, year_map.num_native_trials, year_map.book_trials, years)
            == year_map.map_hash
        )
        if not stored_ok:
            return None
        self._year_map_memo[memo_key] = year_map
        while len(self._year_map_memo) > 8:
            self._year_map_memo.popitem(last=False)
        return year_map

    @staticmethod
    def _master_content_hash(db: Any, master_sim_id: str) -> str:
        """Content hash of the master table as stored now."""
        master_rec = db.get(SimSetRecord, master_sim_id)
        return (master_rec.content_hash or "") if master_rec is not None else ""

    def _book_master_sig(self, settings: Any, master_sim_id: str, master_hash: str) -> tuple[str, dict[str, list[str]]]:
        from app.services.master_catalog import book_region_members, master_config_signature

        region_members, region_sig = book_region_members()
        sig = master_config_signature(
            settings,
            master_sim_id,
            region_mapping_sig=region_sig,
            master_content_hash=(master_hash or "")[:32],
        )
        return sig, region_members

    @staticmethod
    def _book_view_sig(master_sig: str, map_hash: str, native_hash: str) -> str:
        return canonical_hash({"master_sig": master_sig, "year_map": map_hash, "native": (native_hash or "")[:32]})

    def _current_book_sig(self, settings: Any, master_sim_id: str, master_hash: str, rec: SimSetRecord, vendor: Any) -> str:
        """Signature a stored book view of `rec` must carry to be served. Empty when it has to be rebuilt."""
        master_sig, _members = self._book_master_sig(settings, master_sim_id, master_hash)
        if int(rec.total_events or 0) == 0:
            return self._book_view_sig(master_sig, "empty", rec.content_hash)
        index = self._read_year_map_index(_catalogue_key(vendor, rec.event_catalog_id, rec.num_trials))
        for family in index.get("families", []):
            if rec.sim_set_id in (family.get("member_ids") or []):
                if family.get("master_sig") != master_sig or not family.get("map_hash"):
                    return ""
                return self._book_view_sig(master_sig, str(family["map_hash"]), rec.content_hash)
        return ""

    def _year_map_for(
        self,
        native: YeltTable,
        vendor: Any,
        target: YeltTable | None,
        settings: Any,
        master_sig: str,
        region_members: dict[str, list[str]],
    ) -> BookYearMap:
        """The shared year map of the catalogue `native` sits on, built or extended when needed."""
        cat_key = _catalogue_key(vendor, native.event_catalog_id, native.num_trials)
        families = [dict(f) for f in self._read_year_map_index(cat_key).get("families", [])]
        sketch, complete = occurrence_sketch(native)

        # Families this table belongs to: already a member, or it shares occurrences with them.
        hits: list[int] = []
        fam_sketch: dict[int, tuple[np.ndarray, bool]] = {}
        for i, family in enumerate(families):
            stored = self._load_family_array(str(family.get("family_id") or ""), "sketch", np.uint64)
            fam_sketch[i] = (stored if stored is not None else np.zeros(0, dtype=np.uint64), bool(family.get("sketch_complete", False)))
            if native.sim_set_id in (family.get("member_ids") or []):
                hits.append(i)
            elif sketch_overlap(sketch, complete, *fam_sketch[i]) >= _SAME_CATALOGUE_MIN_OVERLAP:
                hits.append(i)

        year_map: BookYearMap | None = None
        changed = True
        if not hits:
            family = {
                "family_id": canonical_hash({"catalogue": cat_key, "first": native.sim_set_id}),
                "reference_ids": [],
                "member_ids": [],
            }
            families.append(family)
            merged_sketch, merged_complete = sketch, complete
        else:
            family = families[hits[0]]
            merged_sketch, merged_complete = merge_sketches(*fam_sketch[hits[0]], sketch, complete)
            if len(hits) == 1 and family.get("master_sig") == master_sig:
                year_map = self._load_family_map(family)
                # Nothing to store when the table is already a member and the map stands.
                changed = native.sim_set_id not in (family.get("member_ids") or [])
            # The table ties several families together: they become one family with one map.
            for j in hits[1:]:
                other = families[j]
                family["reference_ids"] = list(dict.fromkeys(list(family.get("reference_ids") or []) + list(other.get("reference_ids") or [])))
                family["member_ids"] = list(dict.fromkeys(list(family.get("member_ids") or []) + list(other.get("member_ids") or [])))
                merged_sketch, merged_complete = merge_sketches(merged_sketch, merged_complete, *fam_sketch[j])
                self._drop_family_files(str(other.get("family_id") or ""))
            families = [f for i, f in enumerate(families) if i not in hits[1:]]

        if year_map is not None and keys_missing_from_year_map(year_map, native, target, region_members=region_members):
            year_map = None
        if year_map is None:
            changed = True
            ref_tables: list[YeltTable] = []
            for rid in family.get("reference_ids") or []:
                if rid == native.sim_set_id:
                    continue
                try:
                    ref = self.get_yelt(rid)
                except KeyError:
                    continue
                if int(ref.num_trials) == int(native.num_trials):
                    ref_tables.append(ref)

            def _build(tables: list[YeltTable]) -> BookYearMap:
                return build_book_year_map(
                    tables,
                    target,
                    book_trials=BOOK_TRIALS,
                    catalogue_key=cat_key,
                    default_overlap_rho=settings.default_overlap_rho,
                    peril_region_rho=settings.peril_region_rho,
                    region_members=region_members,
                )

            was_reference = native.sim_set_id in (family.get("reference_ids") or [])
            if ref_tables and not was_reference:
                year_map = _build(ref_tables)
                if keys_missing_from_year_map(year_map, native, target, region_members=region_members):
                    ref_tables.append(native)
                    year_map = _build(ref_tables)
            else:
                ref_tables.append(native)
                year_map = _build(ref_tables)
            self._year_map_builds += 1
            family.update(year_map.to_payload())
            family["master_sig"] = master_sig
            self._save_family_array(str(family["family_id"]), "years", year_map.source_year_for_dest)
            self._year_map_memo.pop((str(family["family_id"]), year_map.map_hash), None)

        if changed:
            members = list(family.get("member_ids") or [])
            if native.sim_set_id not in members:
                members.append(native.sim_set_id)
            family["member_ids"] = members
            family["sketch_complete"] = bool(merged_complete)
            self._save_family_array(str(family["family_id"]), "sketch", merged_sketch)
            self._write_year_map_index(cat_key, families)
        return year_map

    def book_pointer(self, sim_set_id: str, *, fallback_master_id: str = "sim-synth-cat-v1-100k") -> str:
        sid = (sim_set_id or "").strip()
        if not sid:
            return ""
        from app.services.master_catalog import (
            get_master_catalog_settings,
            resolve_master_sim_set_id,
        )
        from app.services.model_views import vendor_from_sim

        settings = get_master_catalog_settings()
        master_sim_id = resolve_master_sim_set_id(fallback_master_id, settings)
        if sid == master_sim_id:
            return sid
        with get_session() as db:
            rec = db.get(SimSetRecord, sid)
            if rec is None:
                return sid
            vendor = vendor_from_sim(rec)
            same_vendor = vendor is None or vendor == settings.master_catalog_vendor
            if same_vendor and int(rec.num_trials) == BOOK_TRIALS:
                return sid
            book_id = book_sim_set_id(sid)
            existing = db.get(SimSetRecord, book_id)
            if existing is not None and Path(existing.parquet_path).exists():
                master_hash = self._master_content_hash(db, master_sim_id)
                expected_sig = self._current_book_sig(settings, master_sim_id, master_hash, rec, vendor)
                if expected_sig and self._read_book_sig(book_id) == expected_sig:
                    return book_id
        return self.ensure_book_view(sid, fallback_master_id=fallback_master_id)

    def get_book_yelt(self, sim_set_id: str, *, fallback_master_id: str = "sim-synth-cat-v1-100k") -> YeltTable:
        """100k book view aligned to the active master catalogue for portfolio UNL."""
        return self.get_yelt(self.book_pointer(sim_set_id, fallback_master_id=fallback_master_id))

    def get_book_yelts(
        self,
        sim_set_ids: list[str],
        *,
        fallback_master_id: str = "sim-synth-cat-v1-100k",
    ) -> dict[str, YeltTable]:
        """Book views for several tables that are going to be added together.

        A catalogue year map can be rebuilt while the views are resolved (a table brings
        regions the map did not know). Views resolved before that would sit on the old map,
        so when any map was built during the first pass every view is resolved again.
        Unknown ids are left out.
        """
        ids = list(dict.fromkeys((s or "").strip() for s in sim_set_ids if (s or "").strip()))
        builds_before = self._year_map_builds
        pointers: dict[str, str] = {}
        for sid in ids:
            try:
                pointers[sid] = self.book_pointer(sid, fallback_master_id=fallback_master_id)
            except KeyError:
                continue
        if self._year_map_builds != builds_before:
            for sid in list(pointers):
                try:
                    pointers[sid] = self.book_pointer(sid, fallback_master_id=fallback_master_id)
                except KeyError:
                    pointers.pop(sid, None)
        out: dict[str, YeltTable] = {}
        for sid, pointer in pointers.items():
            try:
                out[sid] = self.get_yelt(pointer)
            except KeyError:
                continue
        return out

    def ensure_book_view(self, sim_set_id: str, *, fallback_master_id: str = "sim-synth-cat-v1-100k") -> str:
        """Persist a 100k master-aligned book view for short or cross-vendor tables."""
        from app.services.master_catalog import (
            get_master_catalog_settings,
            resolve_master_sim_set_id,
        )
        from app.services.model_views import vendor_from_sim

        sid = (sim_set_id or "").strip()
        settings = get_master_catalog_settings()
        master_sim_id = resolve_master_sim_set_id(fallback_master_id, settings)
        native = self.get_yelt(sid)
        with get_session() as db:
            native_rec = db.get(SimSetRecord, sid)
            vendor = vendor_from_sim(native_rec)
            same_vendor = vendor is None or vendor == settings.master_catalog_vendor
            native_hash = native_rec.content_hash if native_rec is not None else (native.content_hash or "")
            if sid == master_sim_id or (same_vendor and int(native.num_trials) == BOOK_TRIALS):
                if native_rec is not None and (native_rec.book_sim_set_id or "").strip() != sid:
                    native_rec.book_sim_set_id = sid
                    db.commit()
                return sid
        book_id = book_sim_set_id(sid)
        target = None
        try:
            target = self.get_yelt(master_sim_id)
        except KeyError:
            target = None
        with get_session() as db:
            master_hash = self._master_content_hash(db, master_sim_id)
        master_sig, region_members = self._book_master_sig(settings, master_sim_id, master_hash)
        with _BOOK_VIEW_LOCK:
            year_map: BookYearMap | None = None
            if native.losses.size == 0:
                expected_sig = self._book_view_sig(master_sig, "empty", native_hash)
            else:
                year_map = self._year_map_for(native, vendor, target, settings, master_sig, region_members)
                expected_sig = self._book_view_sig(master_sig, year_map.map_hash, native_hash)
            with get_session() as db:
                existing = db.get(SimSetRecord, book_id)
                native_rec = db.get(SimSetRecord, sid)
                if (
                    existing is not None
                    and Path(existing.parquet_path).exists()
                    and self._read_book_sig(book_id) == expected_sig
                ):
                    if native_rec is not None and native_rec.book_sim_set_id != book_id:
                        native_rec.book_sim_set_id = book_id
                        db.commit()
                    return book_id
            book = map_cross_vendor_to_master(
                native,
                target,
                book_trials=BOOK_TRIALS,
                sim_set_id=book_id,
                default_overlap_rho=settings.default_overlap_rho,
                peril_region_rho=settings.peril_region_rho,
                same_vendor=same_vendor,
                year_map=year_map,
                region_members=region_members,
            )
            if getattr(native, "peril_vendor_map", None):
                book.peril_vendor_map = dict(native.peril_vendor_map)
            info = (
                book_view_report(native, year_map, target, region_members=region_members)
                if year_map is not None
                else None
            )
            with get_session() as db:
                native_rec = db.get(SimSetRecord, sid)
                files = json.loads(native_rec.loss_files_json) if native_rec and native_rec.loss_files_json else None
                self._persist(
                    db,
                    book,
                    SimSetFormat.DERIVED,
                    is_industry=bool(native_rec.is_industry_catalog) if native_rec else False,
                    loss_files=files,
                    book_sim_set_id=book_id,
                )
                if native_rec is not None:
                    native_rec.book_sim_set_id = book_id
                db.commit()
            self._write_book_sig(book_id, expected_sig, info)
        if get_runtime_profile().trim_memory_after_eval:
            self._cache.pop(native.sim_set_id, None)
            self._cache.pop(book_id, None)
            _trim_memory()
        return book_id

    def count_visible_sim_sets(self) -> tuple[int, int]:
        """Lightweight `(non_industry_count, industry_count)` for `/api/health` without JSON parsing."""
        with get_session() as db:
            rows = db.query(SimSetRecord.sim_set_id, SimSetRecord.is_industry_catalog).all()
        non_ind = 0
        ind = 0
        for sid, is_ind in rows:
            s = str(sid or "")
            if is_book_sim_set_id(s) or s.startswith("sim-vmerge-") or s.startswith("sim-shadow-"):
                continue
            if is_ind:
                ind += 1
            else:
                non_ind += 1
        return non_ind, ind

    def list_sim_sets(self, *, industry_only: bool | None = None) -> list[SimSetDetail]:
        with get_session() as db:
            q = db.query(SimSetRecord)
            if industry_only is True:
                q = q.filter(SimSetRecord.is_industry_catalog.is_(True))
            elif industry_only is False:
                q = q.filter(SimSetRecord.is_industry_catalog.is_(False))
            recs = q.order_by(SimSetRecord.created_at.desc()).all()
            out: list[SimSetDetail] = []
            for r in recs:
                if (
                    is_book_sim_set_id(r.sim_set_id)
                    or str(r.sim_set_id or "").startswith("sim-vmerge-")
                    or str(r.sim_set_id or "").startswith("sim-shadow-")
                ):
                    continue
                aal = self._aal_cache.get((r.sim_set_id, r.content_hash or ""))
                if aal is None and r.sim_set_id in self._cache:
                    t = self._cache[r.sim_set_id]
                    if (getattr(t, "content_hash", "") or "") == (r.content_hash or ""):
                        aal = round(float(t.losses.sum()) / max(t.num_trials, 1), 4)
                        self._remember_aal(r.sim_set_id, r.content_hash or "", aal)
                out.append(
                    SimSetDetail(
                        sim_set_id=r.sim_set_id,
                        name=r.name,
                        source_format=SimSetFormat(r.source_format),
                        event_catalog_id=r.event_catalog_id,
                        num_trials=r.num_trials,
                        total_events=r.total_events,
                        currency=r.currency,
                        region_perils=json.loads(r.region_perils_json),
                        loss_files=_loss_file_models(r),
                        content_hash=r.content_hash,
                        parquet_path=r.parquet_path,
                        is_industry_catalog=r.is_industry_catalog,
                        expected_annual_loss=aal,
                        warnings=[],
                    )
                )
            return out

    def ingest_yelt_bytes(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        name: str,
        event_catalog_id: str,
        num_trials: int | None,
        currency: str | None,
        trial_col: str,
        event_col: str,
        loss_col: str,
        day_col: str | None,
        region_peril_col: str | None,
        default_region_peril: str,
        is_industry_catalog: bool,
        lineage: LineageRegistry,
        region: str | None = None,
        peril: str | None = None,
        vendor: str | None = None,
        loss_unit: str | None = None,
        allow_non_seasonal_days: bool = False,
    ) -> SimSetDetail:
        import polars as pl
        from app.services.loss_catalogue import peek_csv_event_col_override, polars_series_to_u64

        raw_bytes, filename = maybe_decompress_gzip(raw_bytes, filename)
        header_unit = None
        column_unit = None
        file_trials = None
        header: list[str] = []

        if filename.lower().endswith(".parquet"):
            df = pl.read_parquet(io.BytesIO(raw_bytes))
            header = [str(c).strip() for c in df.columns]
            if header != list(df.columns):
                df = df.rename(dict(zip(df.columns, header)))
        elif len(raw_bytes) > 2 * 1024 * 1024:
            # Fast columnar Polars CSV reader for large 2MB-500MB vendor YELTs/PLTs
            validate_csv_not_truncated(raw_bytes)
            ev_overrides = peek_csv_event_col_override(
                raw_bytes, {"event_id", "eventid", "event", "evt_id"}, explicit_col=event_col
            )
            try:
                df = pl.read_csv(
                    io.BytesIO(raw_bytes),
                    infer_schema_length=10_000,
                    truncate_ragged_lines=False,
                    schema_overrides=ev_overrides or None,
                )
            except Exception as exc:
                raise CatalogueError(f"CSV could not be parsed cleanly (check for truncated or ragged rows): {exc}") from exc
            header = [str(c).strip() for c in df.columns]
            if header != list(df.columns):
                df = df.rename(dict(zip(df.columns, header)))
            if df.height == 0:
                raise CatalogueError("The CSV has a header but no data rows. Upload the full catalogue.")
        else:
            header, csv_rows = parse_csv_rows(raw_bytes)
            df = pl.DataFrame(csv_rows)
            file_trials = declared_trial_count_from_rows(csv_rows, header)
            column_unit = declared_unit_from_rows(csv_rows, header)

        if trial_col not in df.columns:
            found = find_named_col(header, {"trial_id", "trial", "sim_year", "simulation_year", "year_id", "year", "yearid", "period", "period_id"})
            if found:
                trial_col = found
        if event_col not in df.columns:
            found = find_named_col(header, {"event_id", "eventid", "event", "evt_id"})
            if found:
                event_col = found
        if loss_col not in df.columns:
            found = find_named_col(header, LOSS_COL_ALIASES)
            if found:
                loss_col = found
        if trial_col not in df.columns or loss_col not in df.columns:
            raise CatalogueError(
                "The file is missing a year/trial column or a loss column. "
                "Name the columns on the upload form, or use Year, EventID, Day, and Loss."
            )
        if event_col not in df.columns:
            # AIR YLT without EventID: one synthetic event id per row, stable in file order.
            df = df.with_columns(pl.arange(1, df.height + 1).alias("_synth_event_id"))
            event_col = "_synth_event_id"
        header_unit = unit_from_header(loss_col)
        # Currency: typed on the upload, else read from the file, else recorded as not stated.
        currency, currency_warnings = _upload_currency(currency, df, header, loss_col, what=f"'{filename}'")

        if filename.lower().endswith(".parquet") or len(raw_bytes) > 2 * 1024 * 1024:
            count_col = find_named_col(header, TRIAL_COUNT_COLS)
            if count_col:
                uniq_vals = df[count_col].drop_nulls().unique().to_list()
                vals = {int(float(v)) for v in uniq_vals}
                if len(vals) != 1:
                    raise CatalogueError("num_trials column must contain one catalogue length.")
                file_trials = vals.pop()
            unit_col = find_named_col(header, UNIT_COLS)
            if unit_col:
                uniq_u = df[unit_col].drop_nulls().unique().to_list()
                units = {normalize_unit(str(v)) for v in uniq_u}
                if None in units or len(units) != 1:
                    raise CatalogueError("loss_unit column must contain one valid unit.")
                column_unit = units.pop()

        declared_trials = num_trials if num_trials not in (None, 0) else file_trials
        if num_trials not in (None, 0) and file_trials is not None and int(num_trials) != int(file_trials):
            raise CatalogueError(
                f"Declared trial count {int(num_trials):,} does not match the file num_trials column ({int(file_trials):,}). "
                "Use one catalogue length."
            )

        if df[trial_col].null_count() > 0 or df[loss_col].null_count() > 0:
            raise CatalogueError(
                "trial_id, event_id, or loss values could not be read as numbers. "
                "Fix blank or text cells and upload the full catalogue again."
            )
        try:
            trial_ids = df[trial_col].cast(pl.Int64, strict=True).to_numpy()
            event_ids = polars_series_to_u64(df[event_col], label="YELT")
            raw_losses = df[loss_col].cast(pl.Float64, strict=True).to_numpy()
        except CatalogueError:
            raise
        except Exception as exc:
            raise CatalogueError(
                "trial_id, event_id, or loss values could not be read as numbers. "
                "Fix blank or text cells and upload the full catalogue again."
            ) from exc

        day_name = day_col if day_col and day_col in df.columns else None
        if day_name is None:
            day_name = find_named_col(header, {"day_of_year", "day", "doy", "event_day", "eventday"})
        if day_name is None:
            from app.engine.elt_simulator import deterministic_non_seasonal_day
            from app.services.event_rates import load_event_rate_arrays

            rate_arrays = load_event_rate_arrays(event_catalog_id)
            if rate_arrays is None and not allow_non_seasonal_days:
                raise CatalogueError(
                    "A day_of_year column is required (1–366), or an event-info table with Day for this catalogue. "
                    "A missing day is not filled in."
                )
            filled_days = np.zeros(len(event_ids), dtype=np.int64)
            if rate_arrays is not None and len(rate_arrays[0]) > 0:
                t_ev, _t_rt, t_dy = rate_arrays
                pos = np.searchsorted(t_ev, event_ids)
                in_b = pos < len(t_ev)
                safe_p = np.where(in_b, pos, 0)
                hit = in_b & (t_ev[safe_p] == event_ids) & (t_dy[safe_p] > 0)
                if np.any(hit):
                    filled_days[hit] = t_dy[safe_p[hit]].astype(np.int64)
            missing_day = filled_days <= 0
            if np.any(missing_day):
                if allow_non_seasonal_days:
                    for idx in np.flatnonzero(missing_day).tolist():
                        filled_days[idx] = deterministic_non_seasonal_day(event_catalog_id, int(event_ids[idx]))
                else:
                    first_missing_eid = int(event_ids[int(np.flatnonzero(missing_day)[0])])
                    raise CatalogueError(
                        f"EventID {first_missing_eid} has no day of year on the file or the event-info table."
                    )
            days = filled_days
        else:
            if df[day_name].null_count() > 0:
                raise CatalogueError("day_of_year column contains blank or null values.")
            days = df[day_name].cast(pl.Int64, strict=True).to_numpy()

        declared_region = (region or "").strip()
        declared_peril = (peril or "").strip()
        declared = bool(declared_region and declared_peril)
        rp_name = region_peril_col if region_peril_col and region_peril_col in df.columns else None
        if rp_name is None:
            rp_name = find_named_col(header, {"region_peril_key", "region_peril", "regionperil", "peril_region", "zone_peril"})
        rp_strs: list[str] | None = None
        if rp_name:
            rp_strs = [str(s).strip() if s is not None else "" for s in df[rp_name].to_list()]
        elif declared:
            default_region_peril = f"{declared_region}-{declared_peril}"
        elif default_region_peril and default_region_peril != "US-FL-WS":
            pass
        else:
            # A missing region-peril column is not filled in as Florida wind.
            if not declared:
                raise CatalogueError(
                    "The YELT has no region-peril column. Add region_peril_key, or declare the region and peril on the upload. "
                    "Rows are not mapped to US-FL-WS by default."
                )

        check = check_yelt_arrays(
            trial_ids=[int(t) for t in trial_ids],
            losses=[float(v) for v in raw_losses],
            days=[int(d) for d in days],
            region_perils=rp_strs,
            declared_trials=int(declared_trials) if declared_trials not in (None, 0) else None,
            declared_unit=loss_unit,
            header_unit=header_unit,
            column_unit=column_unit,
            industry=is_industry_catalog,
        )
        num_trials = check.num_trials
        losses = np.asarray(check.losses_stored, dtype=np.float64)

        from app.services.loss_catalogue import require_known_region_peril

        if rp_strs is not None:
            checked = [require_known_region_peril(s, row_label="YELT row") for s in rp_strs]
            keys: list[str] = []
            index: dict[str, int] = {}
            for key in checked:
                if key not in index:
                    index[key] = len(keys)
                    keys.append(key)
            rp_ids = np.array([index[s] for s in checked], dtype=np.int32)
            file_keys = [s for s in checked if s]
        else:
            require_known_region_peril(default_region_peril, row_label="Declared region-peril")
            keys = [default_region_peril]
            rp_ids = np.zeros(len(losses), dtype=np.int32)
            file_keys = [default_region_peril]

        if declared and rp_strs is not None:
            declared_key = f"{declared_region}-{declared_peril}"
            require_known_region_peril(declared_key, row_label="Declared region-peril")

        order = np.lexsort((event_ids, days, trial_ids))
        trial_ids = np.ascontiguousarray(trial_ids[order], dtype=np.uint32)
        event_ids = np.ascontiguousarray(event_ids[order], dtype=np.uint64)
        days = np.ascontiguousarray(days[order], dtype=np.uint16)
        rp_ids = np.ascontiguousarray(rp_ids[order], dtype=np.int32)
        losses = np.ascontiguousarray(losses[order], dtype=np.float64)

        sim_id = f"{'ind' if is_industry_catalog else 'sim'}-{uuid.uuid4().hex[:10]}"
        chash = canonical_hash({
            "sim_set_id": sim_id,
            "filename": filename,
            "total_events": int(len(losses)),
            "sum_loss": round(float(losses.sum()), 4),
        })
        check.warnings.extend(currency_warnings)
        table = YeltTable(
            sim_set_id=sim_id,
            name=name,
            event_catalog_id=event_catalog_id,
            num_trials=num_trials,
            currency=currency,
            trial_ids=trial_ids,
            event_ids=event_ids,
            day_of_year=days,
            rp_ids=rp_ids,
            losses=losses,
            content_hash=chash,
            region_peril_keys=keys,
        )

        if declared:
            uploaded = [loss_file(sim_set_id=sim_id, name=name, region=declared_region, peril=declared_peril, vendor=vendor)]
        else:
            uploaded = files_from_keys(file_keys, sim_set_id=sim_id, name=name, vendor=vendor)
        try:
            aal = round(float(losses.sum()) / max(num_trials, 1), 4)
            with get_session() as db:
                rec = self._persist(db, table, SimSetFormat.YELT, is_industry=is_industry_catalog, loss_files=uploaded, vendor=vendor)
                manifest = lineage.record_manifest(
                    session=db,
                    run_type="SIM_SET_INGEST_YELT",
                    summary=f"Loss data uploaded: {filename}",
                    input_hashes={"upload": chash},
                    parameters={"filename": filename, "num_trials": num_trials, "event_catalog_id": event_catalog_id, "loss_unit": check.loss_unit, "currency": currency},
                    output_payload={"sim_set_id": sim_id, "aal": aal, "total_events": int(len(losses)), "warnings": check.warnings},
                    breadcrumb=[BreadcrumbStep(entity_type="SIM_SET", entity_id=sim_id, label=name, content_hash=chash)],
                )
                db.commit()
        except Exception:
            self.discard_sim_set(sim_id)
            raise
        if int(rec.num_trials) != BOOK_TRIALS:
            self.ensure_book_view(sim_id)
        return SimSetDetail(
            sim_set_id=rec.sim_set_id,
            name=rec.name,
            source_format=SimSetFormat.YELT,
            event_catalog_id=rec.event_catalog_id,
            num_trials=rec.num_trials,
            total_events=rec.total_events,
            currency=rec.currency,
            region_perils=json.loads(rec.region_perils_json),
            loss_files=_loss_file_models(rec),
            content_hash=rec.content_hash,
            parquet_path=rec.parquet_path,
            is_industry_catalog=rec.is_industry_catalog,
            expected_annual_loss=aal,
            warnings=check.warnings,
            manifest=manifest,
        )

    def ingest_elt_bytes(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        name: str,
        event_catalog_id: str,
        currency: str | None,
        lineage: LineageRegistry,
        loss_unit: str | None = None,
        region: str | None = None,
        peril: str | None = None,
        vendor: str | None = None,
        is_industry_catalog: bool = False,
        seed: int = 42,
        event_col: str = "",
        loss_col: str = "",
        sd_indep_col: str | None = None,
        sd_corr_col: str | None = None,
        max_loss_col: str | None = None,
        day_col: str | None = None,
        region_peril_col: str | None = None,
        allow_non_seasonal_days: bool = False,
    ) -> SimSetDetail:
        """Columnar Polars/PyArrow + Rust Rayon ELT ingest (handles 450k-row EQ & 3M+ SCS ELTs)."""
        import polars as pl
        from app.services.loss_catalogue import peek_csv_event_col_override, polars_series_to_u64

        data, clean_name = maybe_decompress_gzip(raw_bytes, filename or "")
        if clean_name.lower().endswith(".parquet"):
            df = pl.read_parquet(io.BytesIO(data))
        else:
            validate_csv_not_truncated(data)
            ev_overrides = peek_csv_event_col_override(
                data, {"event_id", "eventid", "event", "evt_id"}, explicit_col=event_col
            )
            try:
                df = pl.read_csv(
                    io.BytesIO(data),
                    infer_schema_length=10_000,
                    truncate_ragged_lines=False,
                    schema_overrides=ev_overrides or None,
                )
            except Exception as exc:
                raise CatalogueError(f"ELT CSV could not be parsed cleanly: {exc}") from exc

        header = [str(c).strip() for c in df.columns]
        if header != list(df.columns):
            df = df.rename(dict(zip(df.columns, header)))
        if df.height == 0:
            raise CatalogueError("The ELT has no data rows.")
        if df.height > 5_000_000:
            raise CatalogueError("This ELT exceeds 5,000,000 rows. Split by peril or pull via RDM.")

        ev_name = event_col if event_col and event_col in df.columns else find_named_col(
            header, {"event_id", "eventid", "event", "evt_id"}
        )
        val_name = loss_col if loss_col and loss_col in df.columns else (
            find_named_col(header, MEAN_COL_ALIASES) or find_named_col(header, LOSS_COL_ALIASES)
        )
        rate_name = find_named_col(header, {"annual_rate", "rate", "frequency", "freq", "annual_frequency"})
        sdi_name = (
            sd_indep_col
            if sd_indep_col and sd_indep_col in df.columns
            else find_named_col(
                header,
                {
                    "sd_indep", "sdi", "std_indep", "sd_independent", "stddevi",
                    "standard_deviation_independent", "independent_standard_deviation",
                },
            )
        )
        sdc_name = (
            sd_corr_col
            if sd_corr_col and sd_corr_col in df.columns
            else find_named_col(
                header,
                {
                    "sd_corr", "sdc", "std_corr", "sd_correlated", "stddevc",
                    "standard_deviation_correlated", "correlated_standard_deviation",
                },
            )
        )
        cap_name = (
            max_loss_col
            if max_loss_col and max_loss_col in df.columns
            else find_named_col(header, {"max_loss", "exp_value", "exposure", "max_payout"})
        )
        dy_name = day_col if day_col and day_col in df.columns else find_named_col(
            header, {"day_of_year", "day", "doy", "event_day", "eventday"}
        )
        rp_name = region_peril_col if region_peril_col and region_peril_col in df.columns else find_named_col(
            header, {"region_peril_key", "region_peril", "regionperil", "peril_region", "zone_peril"}
        )
        area_name = find_named_col(header, {"area", "area_code", "state", "state_code", "sub_region", "cresta"})

        if not ev_name or not val_name:
            raise CatalogueError("ELT requires EventID and Loss (or mean_loss) columns.")
        # Currency: typed on the upload, else read from the file, else recorded as not stated.
        currency, currency_warnings = _upload_currency(currency, df, header, val_name, what=f"'{filename}'")

        header_unit = unit_from_header(val_name)
        column_unit = None
        unit_col = find_named_col(header, UNIT_COLS)
        if unit_col:
            uniq_u = df[unit_col].drop_nulls().unique().to_list()
            units = {normalize_unit(str(v)) for v in uniq_u}
            if None in units or len(units) != 1:
                raise CatalogueError("ELT loss_unit column must contain one valid unit.")
            column_unit = units.pop()

        unit = resolve_loss_unit(declared=loss_unit, header_unit=header_unit, column_unit=column_unit)

        ev_arr = polars_series_to_u64(df[ev_name], label="ELT")
        if df[val_name].null_count() > 0:
            raise CatalogueError("ELT contains blank or null Loss values.")
        try:
            mean_raw = df[val_name].cast(pl.Float64, strict=True).to_numpy()
        except Exception as exc:
            raise CatalogueError(
                "ELT EventID or Loss values could not be read as numbers. Fix blank or text cells and upload again."
            ) from exc

        if np.any(~np.isfinite(mean_raw)) or np.any(mean_raw < 0):
            raise CatalogueError("ELT contains negative, NaN, or non-finite Loss values.")

        scale = convert_to_stored(1.0, unit, industry=is_industry_catalog)
        mean_arr = np.ascontiguousarray(mean_raw * scale, dtype=np.float64)

        if rate_name:
            if df[rate_name].null_count() > 0:
                raise CatalogueError("ELT Rate column has blank or null values.")
            try:
                rate_arr = np.ascontiguousarray(
                    df[rate_name].cast(pl.Float64, strict=True).to_numpy(), dtype=np.float64
                )
            except Exception as exc:
                raise CatalogueError("ELT Rate column has non-numeric values.") from exc
            if np.any(~np.isfinite(rate_arr)) or np.any(rate_arr < 0):
                raise CatalogueError("ELT Rate column contains negative or non-finite values.")
        else:
            rate_arr = np.zeros(len(ev_arr), dtype=np.float64)

        if sdi_name:
            try:
                sdi_arr = np.ascontiguousarray(
                    df[sdi_name].cast(pl.Float64, strict=True).fill_null(0.0).to_numpy() * scale,
                    dtype=np.float64,
                )
            except Exception as exc:
                raise CatalogueError("ELT Standard Deviation Independent has non-numeric values.") from exc
            if np.any(~np.isfinite(sdi_arr)) or np.any(sdi_arr < 0):
                raise CatalogueError("ELT Standard Deviation Independent contains negative or non-finite values.")
        else:
            sdi_arr = np.zeros(len(ev_arr), dtype=np.float64)

        if sdc_name:
            try:
                sdc_arr = np.ascontiguousarray(
                    df[sdc_name].cast(pl.Float64, strict=True).fill_null(0.0).to_numpy() * scale,
                    dtype=np.float64,
                )
            except Exception as exc:
                raise CatalogueError("ELT Standard Deviation Correlated has non-numeric values.") from exc
            if np.any(~np.isfinite(sdc_arr)) or np.any(sdc_arr < 0):
                raise CatalogueError("ELT Standard Deviation Correlated contains negative or non-finite values.")
        else:
            sdc_arr = np.zeros(len(ev_arr), dtype=np.float64)

        if cap_name:
            try:
                cap_arr = np.ascontiguousarray(
                    df[cap_name].cast(pl.Float64, strict=True).fill_null(0.0).to_numpy() * scale,
                    dtype=np.float64,
                )
            except Exception as exc:
                raise CatalogueError("ELT Exposure / max_loss has non-numeric values.") from exc
            if np.any(~np.isfinite(cap_arr)) or np.any(cap_arr < 0):
                raise CatalogueError("ELT Exposure / max_loss contains negative or non-finite values.")
        else:
            cap_arr = np.zeros(len(ev_arr), dtype=np.float64)

        if dy_name:
            try:
                dy_f = df[dy_name].cast(pl.Float64, strict=True).fill_null(0.0).to_numpy()
            except Exception as exc:
                raise CatalogueError("ELT day_of_year has non-numeric values.") from exc
            if np.any(~np.isfinite(dy_f)):
                raise CatalogueError("ELT day_of_year contains NaN or non-finite values.")
            nz_dy = dy_f[dy_f != 0.0]
            if len(nz_dy) > 0 and (np.any(nz_dy < 1) or np.any(nz_dy > 366)):
                raise CatalogueError("ELT day_of_year values must be between 1 and 366.")
            dy_arr = np.ascontiguousarray(dy_f.astype(np.uint16), dtype=np.uint16)
        else:
            dy_arr = np.zeros(len(ev_arr), dtype=np.uint16)

        declared_region = (region or "").strip()
        declared_peril = (peril or "").strip().upper()
        declared_key = f"{declared_region}-{declared_peril}" if declared_region and declared_peril else None

        if rp_name:
            raw_rp_col = df[rp_name].cast(pl.Utf8).fill_null("")
            uniq_rps = [str(v).strip() for v in raw_rp_col.unique().to_list()]
            key_list: list[str] = []
            key_map: dict[str, int] = {}
            for raw_k in uniq_rps:
                resolved_k = raw_k if raw_k else (declared_key or "")
                require_known_region_peril(resolved_k, row_label="ELT region-peril")
                if resolved_k not in key_map:
                    key_map[resolved_k] = len(key_list)
                    key_list.append(resolved_k)
            rp_ids = np.array(
                [key_map[str(v).strip() or (declared_key or "")] for v in raw_rp_col.to_list()],
                dtype=np.int32,
            )
        elif area_name and declared_peril:
            raw_area_col = df[area_name].cast(pl.Utf8).fill_null("")
            raw_country_tok = declared_region.split("-", 1)[0].strip().upper() if declared_region else ""
            country_pfx = raw_country_tok if (len(raw_country_tok) == 2 and raw_country_tok.isalpha()) else "US"
            key_list = []
            key_map = {}
            rp_list_idx: list[int] = []
            for a_raw in raw_area_col.to_list():
                a_clean = str(a_raw).strip().upper()
                if not a_clean:
                    a_clean = declared_region or f"{country_pfx}-ALL"
                if "-" not in a_clean and len(a_clean) == 2 and a_clean.isalpha():
                    k_str = f"{country_pfx}-{a_clean}-{declared_peril}"
                else:
                    k_str = f"{a_clean}-{declared_peril}"
                require_known_region_peril(k_str, row_label="ELT area-peril")
                if k_str not in key_map:
                    key_map[k_str] = len(key_list)
                    key_list.append(k_str)
                rp_list_idx.append(key_map[k_str])
            rp_ids = np.array(rp_list_idx, dtype=np.int32)
        elif declared_key:
            require_known_region_peril(declared_key, row_label="Declared region-peril")
            key_list = [declared_key]
            rp_ids = np.zeros(len(ev_arr), dtype=np.int32)
        else:
            raise CatalogueError(
                "The ELT has no region-peril column. Add region_peril_key (or area + peril), "
                "or declare region and peril on the upload. Blank codes are not mapped to US-FL-WS."
            )

        # When Rate column is present on the file, skip inactive zero-rate rows instead of treating them as missing
        if rate_name is not None:
            active_mask = rate_arr > 0.0
            if not np.any(active_mask):
                raise CatalogueError("The ELT has no event rows with positive Rate.")
            if not np.all(active_mask):
                ev_arr = np.ascontiguousarray(ev_arr[active_mask], dtype=np.uint64)
                mean_raw = mean_raw[active_mask]
                mean_arr = np.ascontiguousarray(mean_arr[active_mask], dtype=np.float64)
                rate_arr = np.ascontiguousarray(rate_arr[active_mask], dtype=np.float64)
                sdi_arr = np.ascontiguousarray(sdi_arr[active_mask], dtype=np.float64)
                sdc_arr = np.ascontiguousarray(sdc_arr[active_mask], dtype=np.float64)
                cap_arr = np.ascontiguousarray(cap_arr[active_mask], dtype=np.float64)
                dy_arr = np.ascontiguousarray(dy_arr[active_mask], dtype=np.uint16)
                rp_ids = np.ascontiguousarray(rp_ids[active_mask], dtype=np.int32)

        warnings: list[str] = list(currency_warnings)
        w = size_warning(mean_raw, unit, industry=is_industry_catalog)
        if w:
            warnings.append(w)

        norm_headers = {re.sub(r"[^a-z0-9]+", "_", h.strip().lower()).strip("_") for h in header}
        rms_vendor_cols = {
            "standard_deviation_independent",
            "standard_deviation_correlated",
            "stddevi",
            "stddevc",
            "exposure",
        }
        is_vendor_elt = bool(rate_name is None or (norm_headers & rms_vendor_cols))
        rate_arr, dy_arr, made_up_days = join_event_rates_with_day_source(
            ev_arr,
            rate_arr,
            dy_arr,
            catalog_id=event_catalog_id,
            require_vendor_day=is_vendor_elt,
            allow_non_seasonal_days=allow_non_seasonal_days,
        )
        if not allow_non_seasonal_days:
            day_note = made_up_day_warning(ev_arr, made_up_days)
            if day_note:
                warnings.append(day_note)

        sim_id = f"{'ind' if is_industry_catalog else 'sim'}-elt-{uuid.uuid4().hex[:8]}"
        # The per-deal seed comes from the ELT itself, so the same file always gives the same losses.
        deal_seed = elt_content_seed(
            event_catalog_id=event_catalog_id,
            seed=seed,
            num_trials=VENDOR_ELT_TRIALS,
            event_ids=ev_arr,
            annual_rates=rate_arr,
            mean_losses=mean_arr,
            sd_indep=sdi_arr,
            sd_corr=sdc_arr,
            max_losses=cap_arr,
            days=dy_arr,
            rp_ids=rp_ids,
            region_peril_keys=key_list,
        )
        elt_warnings, elt_report = elt_input_warnings(
            event_ids=ev_arr,
            annual_rates=rate_arr,
            mean_losses=mean_arr,
            sd_indep=sdi_arr,
            sd_corr=sdc_arr,
            max_losses=cap_arr,
            rp_ids=rp_ids,
            region_peril_keys=key_list,
            unit_scale=scale,
            unit=unit,
        )
        warnings.extend(elt_warnings)
        table, theoretical_aal = simulate_elt_arrays_to_yelt(
            sim_set_id=sim_id,
            name=name,
            event_catalog_id=event_catalog_id,
            event_ids=ev_arr,
            annual_rates=rate_arr,
            mean_losses=mean_arr,
            sd_indep=sdi_arr,
            sd_corr=sdc_arr,
            max_losses=cap_arr,
            days=dy_arr,
            rp_ids=rp_ids,
            region_peril_keys=key_list,
            num_trials=VENDOR_ELT_TRIALS,
            currency=currency,
            seed=seed,
            deal_seed=deal_seed,
            allow_non_seasonal_days=allow_non_seasonal_days,
            repeat_days=repeat_days_for(allow_non_seasonal_days),
            assigned_days=made_up_days,
        )
        if declared_region and declared_peril and len(key_list) == 1 and not rp_name and not area_name:
            uploaded = [loss_file(
                sim_set_id=sim_id, name=name, region=declared_region, peril=declared_peril, vendor=vendor,
            )]
        else:
            uploaded = files_from_keys(key_list, sim_set_id=sim_id, name=name, vendor=vendor)

        try:
            sim_aal = round(float(table.losses.sum()) / max(table.num_trials, 1), 4)
            with get_session() as db:
                rec = self._persist(
                    db,
                    table,
                    SimSetFormat.ELT,
                    is_industry=is_industry_catalog,
                    loss_files=uploaded,
                    vendor=vendor,
                )
                manifest = lineage.record_manifest(
                    session=db,
                    run_type="SIM_SET_INGEST_ELT",
                    summary=f"Loss data uploaded: {name}",
                    input_hashes={"elt_file": canonical_hash({"filename": filename, "rows": int(len(ev_arr)), "sum_mean": round(float(mean_arr.sum()), 6)})},
                    parameters={
                        "num_trials": VENDOR_ELT_TRIALS,
                        "seed": seed,
                        "deal_seed": deal_seed,
                        "event_catalog_id": event_catalog_id,
                        "loss_unit": unit,
                        "currency": currency,
                        "elt_rows": int(len(ev_arr)),
                        "allow_non_seasonal_days": allow_non_seasonal_days,
                    },
                    output_payload={
                        "sim_set_id": sim_id,
                        "simulated_aal": sim_aal,
                        "theoretical_aal": round(theoretical_aal, 4),
                        "theoretical_aal_after_exposure_cap": round(float(elt_report["simulated_aal"]), 4),
                        "warnings": warnings,
                    },
                    breadcrumb=[BreadcrumbStep(entity_type="SIM_SET", entity_id=sim_id, label=name, content_hash=table.content_hash)],
                )
                db.commit()
        except Exception:
            self.discard_sim_set(sim_id)
            raise
        if int(rec.num_trials) != BOOK_TRIALS:
            self.ensure_book_view(sim_id)
        return SimSetDetail(
            sim_set_id=rec.sim_set_id,
            name=rec.name,
            source_format=SimSetFormat.ELT,
            event_catalog_id=rec.event_catalog_id,
            num_trials=rec.num_trials,
            total_events=rec.total_events,
            currency=rec.currency,
            region_perils=json.loads(rec.region_perils_json),
            loss_files=_loss_file_models(rec),
            content_hash=rec.content_hash,
            parquet_path=rec.parquet_path,
            is_industry_catalog=rec.is_industry_catalog,
            expected_annual_loss=sim_aal,
            warnings=warnings,
            manifest=manifest,
        )

    def ingest_elt(
        self,
        req: EltIngestRequest,
        lineage: LineageRegistry,
        *,
        allow_non_seasonal_days: bool = False,
    ) -> SimSetDetail:
        declared_region = (req.region or "").strip()
        declared_peril = (req.peril or "").strip()
        declared_key = f"{declared_region}-{declared_peril}" if declared_region and declared_peril else None
        unit, warnings = check_elt_rows(
            req.rows,
            declared_unit=req.loss_unit,
            header_unit=None,
            industry=req.is_industry_catalog,
            declared_region_peril=declared_key,
        )
        from app.services.currency import resolve_loss_file_currency

        try:
            req_currency, currency_warnings = resolve_loss_file_currency(req.currency, None, what=f"'{req.name}'")
        except ValueError as exc:
            raise CatalogueError(str(exc)) from exc
        warnings = [*warnings, *currency_warnings]
        converted = [row.model_copy() for row in req.rows]
        for row in converted:
            convert_elt_row_units(row, unit, industry=req.is_industry_catalog)
            if declared_key and not (row.region_peril_key or "").strip():
                row.region_peril_key = declared_key
        # A day the caller left out is a missing day, not day 240: ask the event table first.
        day_left_out = ["day_of_year" not in row.model_fields_set for row in converted]
        vendor_days = any(int(row.day_of_year or 0) < 1 for row in converted)
        missing_rate = any(float(row.annual_rate or 0.0) <= 0.0 for row in converted)
        for row, left_out in zip(converted, day_left_out):
            if left_out:
                row.day_of_year = 0
        made_up_days = apply_event_rates(
            converted,
            catalog_id=req.event_catalog_id,
            require_vendor_day=vendor_days or missing_rate,
            allow_non_seasonal_days=allow_non_seasonal_days,
        )
        sim_id = f"{'ind' if req.is_industry_catalog else 'sim'}-elt-{uuid.uuid4().hex[:8]}"
        # The per-deal seed comes from the ELT itself, so the same rows always give the same losses.
        elt_arrays, elt_keys = elt_rows_to_arrays(converted)
        if not allow_non_seasonal_days:
            day_note = made_up_day_warning(elt_arrays["event_ids"], made_up_days)
            if day_note:
                warnings = [*warnings, day_note]
        deal_seed = elt_content_seed(
            event_catalog_id=req.event_catalog_id,
            seed=req.seed,
            num_trials=VENDOR_ELT_TRIALS,
            region_peril_keys=elt_keys,
            **elt_arrays,
        )
        elt_warnings, elt_report = elt_input_warnings(
            event_ids=elt_arrays["event_ids"],
            annual_rates=elt_arrays["annual_rates"],
            mean_losses=elt_arrays["mean_losses"],
            sd_indep=elt_arrays["sd_indep"],
            sd_corr=elt_arrays["sd_corr"],
            max_losses=elt_arrays["max_losses"],
            rp_ids=elt_arrays["rp_ids"],
            region_peril_keys=elt_keys,
            unit_scale=convert_to_stored(1.0, unit, industry=req.is_industry_catalog),
            unit=unit,
        )
        warnings = list(warnings) + elt_warnings
        table, theoretical_aal = simulate_elt_to_yelt(
            sim_set_id=sim_id,
            name=req.name,
            event_catalog_id=req.event_catalog_id,
            rows=converted,
            num_trials=VENDOR_ELT_TRIALS,
            currency=req_currency,
            seed=req.seed,
            deal_seed=deal_seed,
            allow_non_seasonal_days=allow_non_seasonal_days,
            repeat_days=repeat_days_for(allow_non_seasonal_days),
            assigned_days=made_up_days,
        )
        if declared_region and declared_peril:
            uploaded = [loss_file(
                sim_set_id=sim_id, name=req.name, region=declared_region, peril=declared_peril, vendor=req.vendor,
            )]
        else:
            uploaded = files_from_keys(
                [row.region_peril_key for row in converted],
                sim_set_id=sim_id,
                name=req.name,
                vendor=req.vendor,
            )
        try:
            sim_aal = round(float(table.losses.sum()) / max(table.num_trials, 1), 4)
            with get_session() as db:
                rec = self._persist(db, table, SimSetFormat.ELT, is_industry=req.is_industry_catalog, loss_files=uploaded, vendor=req.vendor)
                manifest = lineage.record_manifest(
                    session=db,
                    run_type="SIM_SET_INGEST_ELT",
                    summary=f"Loss data uploaded: {req.name}",
                    input_hashes={"elt_rows": canonical_hash([r.model_dump() for r in req.rows])},
                    parameters={"num_trials": VENDOR_ELT_TRIALS, "seed": req.seed, "deal_seed": deal_seed, "event_catalog_id": req.event_catalog_id, "loss_unit": unit, "currency": req_currency},
                    output_payload={
                        "sim_set_id": sim_id,
                        "simulated_aal": sim_aal,
                        "theoretical_aal": round(theoretical_aal, 4),
                        "theoretical_aal_after_exposure_cap": round(float(elt_report["simulated_aal"]), 4),
                        "warnings": warnings,
                    },
                    breadcrumb=[BreadcrumbStep(entity_type="SIM_SET", entity_id=sim_id, label=req.name, content_hash=table.content_hash)],
                )
                db.commit()
        except Exception:
            self.discard_sim_set(sim_id)
            raise
        if int(rec.num_trials) != BOOK_TRIALS:
            self.ensure_book_view(sim_id)
        return SimSetDetail(
            sim_set_id=rec.sim_set_id,
            name=rec.name,
            source_format=SimSetFormat.ELT,
            event_catalog_id=rec.event_catalog_id,
            num_trials=rec.num_trials,
            total_events=rec.total_events,
            currency=rec.currency,
            region_perils=json.loads(rec.region_perils_json),
            loss_files=_loss_file_models(rec),
            content_hash=rec.content_hash,
            parquet_path=rec.parquet_path,
            is_industry_catalog=rec.is_industry_catalog,
            expected_annual_loss=sim_aal,
            warnings=warnings,
            manifest=manifest,
        )

    def _derived_loss_files(self, db, table: YeltTable, source_sim_set_id: str) -> list[dict] | None:
        """Loss files for a table made from another table, with the source's vendor on each.

        The file list is still one entry per key the new table holds. Only the vendor is
        carried over: from the source file with the same key, else the vendor the table
        or the source records for that peril, else the one vendor the whole source has.
        Returns None when the source has no vendor, so nothing changes for such tables.
        """
        src = db.get(SimSetRecord, source_sim_set_id) if source_sim_set_id else None
        if src is None or src.sim_set_id == table.sim_set_id:
            return None
        from app.services.model_views import vendor_from_sim

        try:
            src_files = json.loads(src.loss_files_json or "[]")
        except json.JSONDecodeError:
            src_files = []
        by_key: dict[str, str] = {}
        by_peril: dict[str, set[str]] = {}
        every: set[str] = set()
        for item in src_files if isinstance(src_files, list) else []:
            if not isinstance(item, dict):
                continue
            vendor = str(item.get("vendor") or "").strip()
            if not vendor:
                continue
            every.add(vendor)
            pair = str(item.get("regionPeril") or f"{item.get('region')}-{item.get('peril')}").strip().upper()
            by_key.setdefault(pair, vendor)
            by_peril.setdefault(str(item.get("peril") or "").strip().upper(), set()).add(vendor)
        guessed = vendor_from_sim(src)
        whole = next(iter(every)) if len(every) == 1 else (guessed.value if guessed is not None and not every else None)
        table_perils = {
            str(k).strip().upper(): str(v).strip()
            for k, v in (getattr(table, "peril_vendor_map", None) or {}).items()
            if str(v or "").strip()
        }
        if not by_key and not table_perils and not whole:
            return None

        keys = rp_keys_for(table)
        present = sorted({keys[int(i)] for i in np.unique(table.rp_ids) if 0 <= int(i) < len(keys)})
        files: list[dict] = []
        for key in present:
            peril = str(key).rsplit("-", 1)[-1].strip().upper() if "-" in str(key) else ""
            same_peril = by_peril.get(peril) or set()
            vendor = (
                by_key.get(str(key).strip().upper())
                or table_perils.get(peril)
                or (next(iter(same_peril)) if len(same_peril) == 1 else None)
                or whole
            )
            files.extend(files_from_keys([key], sim_set_id=table.sim_set_id, name=table.name, vendor=vendor))
        return files

    def register_derived(
        self,
        table: YeltTable,
        lineage: LineageRegistry,
        *,
        breadcrumb: list[BreadcrumbStep],
        parameters: dict,
        is_industry: bool = False,
        source_sim_set_id: str | None = None,
    ) -> SimSetDetail:
        """Persist a YELT produced by a graph node or curve reshaper so it can be priced, exported or reused like any sim set.

        The saved table keeps the vendor of the table it was made from. The source is
        ``source_sim_set_id`` when given, otherwise the first sim set in ``breadcrumb``.
        """
        source_id = (source_sim_set_id or "").strip()
        if not source_id:
            source_id = next(
                (str(step.entity_id) for step in breadcrumb if step.entity_type == "SIM_SET" and step.entity_id),
                "",
            )
        with get_session() as db:
            files = self._derived_loss_files(db, table, source_id)
            rec = self._persist(db, table, SimSetFormat.DERIVED, is_industry=is_industry, loss_files=files)
            db.commit()
        aal = round(float(table.losses.sum()) / max(table.num_trials, 1), 4)
        manifest = lineage.record_manifest(
            run_type="SIM_SET_FROM_NODE",
            input_hashes={step.entity_type.lower(): step.content_hash for step in breadcrumb if step.content_hash},
            parameters=parameters,
            output_payload={"sim_set_id": table.sim_set_id, "aal": aal, "total_events": int(len(table.losses))},
            breadcrumb=[
                *breadcrumb,
                BreadcrumbStep(entity_type="SIM_SET", entity_id=table.sim_set_id, label=table.name, content_hash=table.content_hash),
            ],
        )
        return SimSetDetail(
            sim_set_id=rec.sim_set_id,
            name=rec.name,
            source_format=SimSetFormat.DERIVED,
            event_catalog_id=rec.event_catalog_id,
            num_trials=rec.num_trials,
            total_events=rec.total_events,
            currency=rec.currency,
            region_perils=json.loads(rec.region_perils_json),
            loss_files=_loss_file_models(rec),
            content_hash=rec.content_hash,
            parquet_path=rec.parquet_path,
            is_industry_catalog=is_industry,
            expected_annual_loss=aal,
            manifest=manifest,
        )
