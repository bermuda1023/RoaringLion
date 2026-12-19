"""On-disk location Parquet layout and bounded scanners.

Files are partitioned as ``edm_locations/{client}/{edm}/{portfolio}/locations.parquet``.
Readers project columns and iterate batches. They never materialize the full table.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterator

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from app.db.database import get_data_dir
from app.exposure.edm_schema import SCAN_BATCH_SIZE

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_segment(value: str, fallback: str = "unknown") -> str:
    cleaned = _SAFE.sub("_", (value or "").strip())[:80].strip("._-")
    return cleaned or fallback


def locations_root() -> Path:
    root = get_data_dir() / "edm_locations"
    root.mkdir(parents=True, exist_ok=True)
    return root


def snapshot_dir(
    client_key: str,
    edm_name: str,
    portfolio_id: str,
    programme_id: str | None = None,
) -> Path:
    path = locations_root() / safe_segment(client_key, "client")
    if programme_id:
        path = path / safe_segment(programme_id, "programme")
    path = path / safe_segment(edm_name, "edm") / safe_segment(str(portfolio_id), "portfolio")
    path.mkdir(parents=True, exist_ok=True)
    return path


def parquet_path_for(
    client_key: str,
    edm_name: str,
    portfolio_id: str,
    programme_id: str | None = None,
) -> Path:
    return snapshot_dir(client_key, edm_name, portfolio_id, programme_id) / "locations.parquet"


def manifest_path_for(
    client_key: str,
    edm_name: str,
    portfolio_id: str,
    programme_id: str | None = None,
) -> Path:
    return snapshot_dir(client_key, edm_name, portfolio_id, programme_id) / "manifest.json"


def write_manifest(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def parquet_schema_names(path: Path) -> list[str]:
    return list(pq.read_schema(path).names)


def iter_parquet_batches(
    path: Path,
    *,
    columns: list[str] | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    lat_col: str = "LATITUDE",
    lon_col: str = "LONGITUDE",
    batch_size: int = SCAN_BATCH_SIZE,
) -> Iterator[pa.RecordBatch]:
    """Yield projected batches. Optional bbox filter is applied by the Parquet scanner."""
    if not path.exists():
        return
    dataset = ds.dataset(str(path), format="parquet")
    names = set(dataset.schema.names)
    projected = [c for c in (columns or list(dataset.schema.names)) if c in names]
    filt = None
    if bbox is not None and lat_col in names and lon_col in names:
        west, south, east, north = bbox
        filt = (
            (ds.field(lon_col) >= west)
            & (ds.field(lon_col) <= east)
            & (ds.field(lat_col) >= south)
            & (ds.field(lat_col) <= north)
        )
    scanner = dataset.scanner(columns=projected or None, filter=filt, batch_size=batch_size)
    for batch in scanner.to_batches():
        if batch.num_rows:
            yield batch


def column_as_pylist(batch: pa.RecordBatch, name: str) -> list[Any]:
    if name not in batch.schema.names:
        return [None] * batch.num_rows
    return batch.column(name).to_pylist()


def numeric_or_zero(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class PartitionWriter:
    """Append projected location rows to one Parquet file without holding the source table."""

    def __init__(self, path: Path, schema: pa.Schema) -> None:
        self.path = path
        self.schema = schema
        self._writer: pq.ParquetWriter | None = None
        self.rows = 0

    def write_table(self, table: pa.Table) -> None:
        if table.num_rows == 0:
            return
        aligned = table.select(self.schema.names).cast(self.schema, safe=False)
        if self._writer is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._writer = pq.ParquetWriter(self.path, self.schema, compression="zstd")
        self._writer.write_table(aligned)
        self.rows += aligned.num_rows

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        elif not self.path.exists():
            empty = pa.Table.from_batches([], schema=self.schema)
            pq.write_table(empty, self.path)


def filter_batch_bbox(
    batch: pa.RecordBatch,
    bbox: tuple[float, float, float, float],
    lat_col: str,
    lon_col: str,
) -> pa.RecordBatch:
    west, south, east, north = bbox
    lat = batch.column(lat_col)
    lon = batch.column(lon_col)
    mask = pc.and_(
        pc.and_(pc.greater_equal(lon, west), pc.less_equal(lon, east)),
        pc.and_(pc.greater_equal(lat, south), pc.less_equal(lat, north)),
    )
    return batch.filter(mask)
