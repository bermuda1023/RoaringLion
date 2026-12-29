"""Canonical Parquet Simulation-Set Registry, Column Mapper, and Industry Catalog Store."""

from __future__ import annotations

import ctypes
import gc
import io
import json
import os
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.db.database import get_data_dir, get_session
from app.db.models import SimSetRecord
from app.engine.elt_simulator import simulate_elt_to_yelt
from app.engine.elt_simulator import VENDOR_ELT_TRIALS
from app.engine.sim_generator import REGION_PERILS, RP_TO_ID, YeltTable, generate_synthetic_sim_set, rp_keys_for
from app.engine.trial_map import BOOK_TRIALS, book_sim_set_id, is_book_sim_set_id, map_cross_vendor_to_master, map_to_book_view
from app.services.event_rates import apply_event_rates
from app.models.domain import BreadcrumbStep
from app.models.enums import SimSetFormat
from app.models.phase1 import EltIngestRequest, LossFileRecord, SimSetDetail
from app.services.loss_catalogue import (
    CatalogueError,
    check_elt_rows,
    check_yelt_arrays,
    convert_elt_row_units,
    declared_trial_count_from_rows,
    declared_unit_from_rows,
    find_named_col,
    parse_csv_rows,
    unit_from_header,
    LOSS_COL_ALIASES,
    TRIAL_COUNT_COLS,
    UNIT_COLS,
)
from app.services.loss_files import files_from_keys, files_from_stored, loss_file
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.runtime_profile import get_runtime_profile


# Base, industry, and a few programme or reshaped tables on 2 GB starter_cloud;
# scales to 512+ on onprem / enterprise_cloud via get_runtime_profile().
_YELT_CACHE_MAX = 6


def _effective_yelt_cache_max() -> int:
    prof = get_runtime_profile()
    if prof.profile == "starter_cloud" and "KRAKEN_YELT_CACHE_MAX" not in os.environ:
        return _YELT_CACHE_MAX
    return max(1, prof.yelt_cache_max)


def _sim_dir() -> Path:
    d = get_data_dir() / "sim_sets"
    d.mkdir(parents=True, exist_ok=True)
    return d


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
    n = int(len(table.losses))
    chunk = 250_000
    writer = None
    group_losses = getattr(table, "group_losses", None) or {}
    valid_groups = {
        str(k): np.asarray(v, dtype=np.float64)
        for k, v in group_losses.items()
        if str(k) and len(v) == n
    }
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
                writer = pq.ParquetWriter(path, pa_table.schema, compression="zstd")
            if n:
                writer.write_table(pa_table)
            del pa_table
            pa.default_memory_pool().release_unused()
            if not n:
                break
    finally:
        if writer is not None:
            writer.close()
    pvm = getattr(table, "peril_vendor_map", None)
    vm_path = _vmeta_path(path)
    try:
        if isinstance(pvm, dict) and pvm:
            vm_path.write_text(json.dumps({"peril_vendor_map": dict(pvm)}), encoding="utf-8")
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
        p = _sim_dir() / f"{table.sim_set_id}.parquet"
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
        path = _sim_dir() / f"{sid}.parquet"
        with get_session() as db:
            rec = db.get(SimSetRecord, sid)
            stored = Path(rec.parquet_path) if rec and rec.parquet_path else path
            if rec:
                db.delete(rec)
                db.commit()
        for candidate in {path, stored}:
            try:
                if candidate.exists():
                    candidate.unlink()
            except OSError:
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

    def _read_book_sig(self, book_id: str) -> str:
        meta_path = self._book_meta_path(book_id)
        if not meta_path.exists():
            return ""
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
            return str(payload.get("master_sig") or "")
        except Exception:
            return ""

    def _write_book_sig(self, book_id: str, sig: str) -> None:
        meta_path = self._book_meta_path(book_id)
        meta_path.write_text(json.dumps({"master_sig": sig}), encoding="utf-8")

    def book_pointer(self, sim_set_id: str, *, fallback_master_id: str = "sim-synth-cat-v1-100k") -> str:
        sid = (sim_set_id or "").strip()
        if not sid:
            return ""
        from app.services.master_catalog import (
            get_master_catalog_settings,
            master_config_signature,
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
            expected_sig = master_config_signature(settings, master_sim_id)
            existing = db.get(SimSetRecord, book_id)
            if (
                existing is not None
                and Path(existing.parquet_path).exists()
                and self._read_book_sig(book_id) == expected_sig
            ):
                return book_id
        return self.ensure_book_view(sid, fallback_master_id=fallback_master_id)

    def get_book_yelt(self, sim_set_id: str, *, fallback_master_id: str = "sim-synth-cat-v1-100k") -> YeltTable:
        """100k book view aligned to the active master catalogue for portfolio UNL."""
        return self.get_yelt(self.book_pointer(sim_set_id, fallback_master_id=fallback_master_id))

    def ensure_book_view(self, sim_set_id: str, *, fallback_master_id: str = "sim-synth-cat-v1-100k") -> str:
        """Persist a 100k master-aligned book view for short or cross-vendor tables."""
        from app.services.master_catalog import (
            get_master_catalog_settings,
            master_config_signature,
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
            if sid == master_sim_id or (same_vendor and int(native.num_trials) == BOOK_TRIALS):
                if native_rec is not None and (native_rec.book_sim_set_id or "").strip() != sid:
                    native_rec.book_sim_set_id = sid
                    db.commit()
                return sid
        book_id = book_sim_set_id(sid)
        expected_sig = master_config_signature(settings, master_sim_id)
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
        target = None
        try:
            target = self.get_yelt(master_sim_id)
        except KeyError:
            target = None
        book = map_cross_vendor_to_master(
            native,
            target,
            book_trials=BOOK_TRIALS,
            sim_set_id=book_id,
            default_overlap_rho=settings.default_overlap_rho,
            peril_region_rho=settings.peril_region_rho,
            same_vendor=same_vendor,
        )
        if getattr(native, "peril_vendor_map", None):
            book.peril_vendor_map = dict(native.peril_vendor_map)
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
        self._write_book_sig(book_id, expected_sig)
        if get_runtime_profile().trim_memory_after_eval:
            self._cache.pop(native.sim_set_id, None)
            self._cache.pop(book_id, None)
            _trim_memory()
        return book_id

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
        currency: str,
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
    ) -> SimSetDetail:
        import polars as pl

        header_unit = None
        column_unit = None
        file_trials = None
        csv_rows: list[dict[str, str]] | None = None
        header: list[str] = []

        if filename.lower().endswith(".parquet"):
            df = pl.read_parquet(io.BytesIO(raw_bytes))
            header = list(df.columns)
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

        if filename.lower().endswith(".parquet"):
            count_col = find_named_col(header, TRIAL_COUNT_COLS)
            if count_col:
                vals = {int(v) for v in df[count_col].to_list() if v is not None}
                if len(vals) != 1:
                    raise CatalogueError("Parquet num_trials column must contain one catalogue length.")
                file_trials = vals.pop()
            unit_col = find_named_col(header, UNIT_COLS)
            if unit_col:
                units = {str(v) for v in df[unit_col].to_list() if v is not None}
                if len(units) != 1:
                    raise CatalogueError("Parquet loss_unit column must contain one unit.")
                column_unit = units.pop()

        declared_trials = num_trials if num_trials not in (None, 0) else file_trials
        if num_trials not in (None, 0) and file_trials is not None and int(num_trials) != int(file_trials):
            raise CatalogueError(
                f"Declared trial count {int(num_trials):,} does not match the file num_trials column ({int(file_trials):,}). "
                "Use one catalogue length."
            )

        try:
            trial_ids = df[trial_col].cast(pl.Int64).to_numpy()
            event_ids = df[event_col].cast(pl.UInt64).to_numpy()
            raw_losses = df[loss_col].cast(pl.Float64).to_numpy()
        except Exception as exc:
            raise CatalogueError(
                "trial_id, event_id, or loss values could not be read as numbers. "
                "Fix blank or text cells and upload the full catalogue again."
            ) from exc

        day_name = day_col if day_col and day_col in df.columns else None
        if day_name is None:
            day_name = find_named_col(header, {"day_of_year", "day", "doy", "event_day", "eventday"})
        if day_name is None:
            from app.services.event_rates import load_event_rate_table

            rate_table = load_event_rate_table(event_catalog_id)
            if rate_table is None:
                raise CatalogueError(
                    "A day_of_year column is required (1–365), or an event-info table with Day for this catalogue. "
                    "A missing day is not filled in."
                )
            event_ids_for_day = df[event_col].cast(pl.UInt64).to_numpy()
            filled: list[int] = []
            for event_id in event_ids_for_day:
                info = rate_table.get(int(event_id))
                if not info or not info[1]:
                    raise CatalogueError(
                        f"EventID {int(event_id)} has no day of year on the file or the event-info table."
                    )
                filled.append(int(info[1]))
            days = np.asarray(filled, dtype=np.int64)
        else:
            days = df[day_name].cast(pl.Int64).to_numpy()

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
                    parameters={"filename": filename, "num_trials": num_trials, "event_catalog_id": event_catalog_id, "loss_unit": check.loss_unit},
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

    def ingest_elt(self, req: EltIngestRequest, lineage: LineageRegistry) -> SimSetDetail:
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
        converted = [row.model_copy() for row in req.rows]
        for row in converted:
            convert_elt_row_units(row, unit, industry=req.is_industry_catalog)
            if declared_key and not (row.region_peril_key or "").strip():
                row.region_peril_key = declared_key
        vendor_days = any(int(row.day_of_year or 0) < 1 for row in converted)
        missing_rate = any(float(row.annual_rate or 0.0) <= 0.0 for row in converted)
        apply_event_rates(
            converted,
            catalog_id=req.event_catalog_id,
            require_vendor_day=vendor_days or missing_rate,
        )
        sim_id = f"{'ind' if req.is_industry_catalog else 'sim'}-elt-{uuid.uuid4().hex[:8]}"
        deal_seed = int(uuid.uuid4().hex[:8], 16)
        table, theoretical_aal = simulate_elt_to_yelt(
            sim_set_id=sim_id,
            name=req.name,
            event_catalog_id=req.event_catalog_id,
            rows=converted,
            num_trials=VENDOR_ELT_TRIALS,
            currency=req.currency,
            seed=req.seed,
            deal_seed=deal_seed,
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
                    parameters={"num_trials": VENDOR_ELT_TRIALS, "seed": req.seed, "event_catalog_id": req.event_catalog_id, "loss_unit": unit},
                    output_payload={"sim_set_id": sim_id, "simulated_aal": sim_aal, "theoretical_aal": round(theoretical_aal, 4), "warnings": warnings},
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

    def register_derived(
        self,
        table: YeltTable,
        lineage: LineageRegistry,
        *,
        breadcrumb: list[BreadcrumbStep],
        parameters: dict,
        is_industry: bool = False,
    ) -> SimSetDetail:
        """Persist a YELT produced by a graph node or curve reshaper so it can be priced, exported or reused like any sim set."""
        with get_session() as db:
            rec = self._persist(db, table, SimSetFormat.DERIVED, is_industry=is_industry)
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
