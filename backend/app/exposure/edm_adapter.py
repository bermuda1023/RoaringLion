"""Snapshot adapters for location exposure.

``ert_fast`` Parquet is the current source. An RMS API adapter will write the
same Parquet + manifest contract later; ingest and shape scans stay unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from app.exposure.edm_schema import SOURCE_ERT_FAST, SOURCE_RMS_API


class LocationSnapshotAdapter(Protocol):
    source_type: str

    def materialize_parquet(self, dest: Path) -> Path:
        """Write a Location Parquet at ``dest`` and return that path."""


class ErtFastParquetAdapter:
    source_type = SOURCE_ERT_FAST

    def __init__(self, source_path: Path) -> None:
        self.source_path = source_path

    def materialize_parquet(self, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if self.source_path.resolve() != dest.resolve():
            with self.source_path.open("rb") as src, dest.open("wb") as out:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
        return dest


class RmsApiSnapshotAdapter:
    """Placeholder for a later RMS API pull that writes the same Location Parquet."""

    source_type = SOURCE_RMS_API

    def materialize_parquet(self, dest: Path) -> Path:
        raise NotImplementedError(
            "RMS API snapshots are not wired yet. Write the ert_fast Location Parquet "
            "and manifest contract, then ingest with source_type='rms_api'."
        )


def adapter_for(source_type: str, source_path: Path | None) -> LocationSnapshotAdapter:
    kind = (source_type or SOURCE_ERT_FAST).strip() or SOURCE_ERT_FAST
    if kind == SOURCE_RMS_API:
        return RmsApiSnapshotAdapter()
    if source_path is None:
        raise ValueError("ert_fast Parquet ingest requires a Location file.")
    return ErtFastParquetAdapter(source_path)
