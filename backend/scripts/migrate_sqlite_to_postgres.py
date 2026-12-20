"""Copy the Kraken SQLite store into PostgreSQL.

Runs (or verifies) the destination schema, copies all 48 ORM tables in
SQLAlchemy metadata order, resets Postgres SERIAL/IDENTITY sequences, and
checks row-count parity.

    python backend/scripts/migrate_sqlite_to_postgres.py \\
        --sqlite-url sqlite:////data/roaring_lion.db \\
        --postgres-url postgresql+psycopg://user:pass@host:5432/roaringlion

    python backend/scripts/migrate_sqlite_to_postgres.py --dry-run \\
        --sqlite-url sqlite:////data/roaring_lion.db \\
        --postgres-url postgresql+psycopg://user:pass@host:5432/roaringlion
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Integer, create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.schema import MetaData, Table

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.db.database import (  # noqa: E402
    Base,
    _postgres_url_for_psycopg,
    engine_kwargs,
    import_all_models,
)

EXPECTED_TABLE_COUNT = 48
_COPY_BATCH = 500


def normalize_sqlite_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ValueError("sqlite URL is required")
    if raw.startswith("sqlite:"):
        return raw
    return f"sqlite:///{Path(raw).expanduser().resolve()}"


def normalize_postgres_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ValueError("postgres URL is required")
    rewritten = _postgres_url_for_psycopg(raw)
    if not rewritten.lower().startswith("postgresql"):
        raise ValueError(f"postgres URL must be a PostgreSQL URL, got {url!r}")
    return rewritten


def load_metadata() -> MetaData:
    import_all_models()
    tables = list(Base.metadata.tables)
    if len(tables) != EXPECTED_TABLE_COUNT:
        raise RuntimeError(f"expected {EXPECTED_TABLE_COUNT} ORM tables, found {len(tables)}: {sorted(tables)}")
    return Base.metadata


def ordered_tables(metadata: MetaData | None = None) -> list[Table]:
    meta = metadata if metadata is not None else load_metadata()
    return list(meta.sorted_tables)


def make_engine(url: str) -> Engine:
    return create_engine(url, **engine_kwargs(url))


def table_names(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def missing_tables(engine: Engine, metadata: MetaData | None = None) -> list[str]:
    expected = {table.name for table in ordered_tables(metadata)}
    return sorted(expected - table_names(engine))


def row_count(engine: Engine, table: Table) -> int:
    with engine.connect() as conn:
        return int(conn.execute(text(f'SELECT COUNT(*) FROM "{table.name}"')).scalar_one())


def destination_row_counts(engine: Engine, metadata: MetaData | None = None) -> dict[str, int]:
    present = table_names(engine)
    counts: dict[str, int] = {}
    for table in ordered_tables(metadata):
        counts[table.name] = row_count(engine, table) if table.name in present else 0
    return counts


def run_alembic_upgrade(url: str) -> None:
    """Apply Alembic head. Stamps when init_engine() already created the 48 tables."""
    from alembic import command
    from alembic.config import Config

    prev = os.environ.get("ROARING_LION_DB_URL")
    os.environ["ROARING_LION_DB_URL"] = url
    try:
        cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
        command.upgrade(cfg, "head")
    finally:
        if prev is None:
            os.environ.pop("ROARING_LION_DB_URL", None)
        else:
            os.environ["ROARING_LION_DB_URL"] = prev


def ensure_postgres_schema(engine: Engine, *, dry_run: bool = False) -> list[str]:
    """Create any missing ORM tables on the destination. Returns names that were missing."""
    metadata = load_metadata()
    missing = missing_tables(engine, metadata)
    if dry_run:
        return missing
    dest_url = engine.url.render_as_string(hide_password=False)
    run_alembic_upgrade(dest_url)
    metadata.create_all(bind=engine)
    still_missing = missing_tables(engine, metadata)
    if still_missing:
        raise RuntimeError(f"destination is still missing tables after schema apply: {still_missing}")
    if "alembic_version" not in table_names(engine):
        run_alembic_upgrade(dest_url)
    return missing


def _row_payload(table: Table, row: Any) -> dict[str, Any]:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    payload: dict[str, Any] = {}
    for column in table.columns:
        value = mapping[column.name]
        if value is not None and isinstance(column.type, Integer) is False:
            type_name = column.type.__class__.__name__.lower()
            if "boolean" in type_name:
                value = bool(value)
        payload[column.name] = value
    return payload


def copy_table(src: Engine, dst: Engine, table: Table) -> int:
    copied = 0
    with src.connect() as source, dst.begin() as dest:
        result = source.execute(table.select())
        batch: list[dict[str, Any]] = []
        for row in result:
            batch.append(_row_payload(table, row))
            if len(batch) >= _COPY_BATCH:
                dest.execute(table.insert(), batch)
                copied += len(batch)
                batch = []
        if batch:
            dest.execute(table.insert(), batch)
            copied += len(batch)
    return copied


def reset_postgres_sequences(engine: Engine, metadata: MetaData | None = None) -> list[str]:
    """Advance SERIAL/IDENTITY sequences to MAX(pk) so later inserts do not collide."""
    if engine.dialect.name != "postgresql":
        return []
    reset: list[str] = []
    with engine.begin() as conn:
        for table in ordered_tables(metadata):
            pk_cols = [col for col in table.primary_key.columns if col.autoincrement]
            integer_pks = [
                col
                for col in table.primary_key.columns
                if isinstance(col.type, Integer) and (col.autoincrement in (True, "auto"))
            ]
            columns = integer_pks or [
                col for col in pk_cols if isinstance(col.type, Integer)
            ]
            for column in columns:
                seq = conn.execute(
                    text("SELECT pg_get_serial_sequence(:tbl, :col)"),
                    {"tbl": table.name, "col": column.name},
                ).scalar()
                if not seq:
                    continue
                max_id = conn.execute(
                    text(f'SELECT COALESCE(MAX("{column.name}"), 0) FROM "{table.name}"')
                ).scalar_one()
                max_id = int(max_id or 0)
                if max_id <= 0:
                    conn.execute(text("SELECT setval(:seq, 1, false)"), {"seq": seq})
                else:
                    conn.execute(text("SELECT setval(:seq, :val, true)"), {"seq": seq, "val": max_id})
                reset.append(f"{table.name}.{column.name}")
    return reset


def verify_row_counts(src: Engine, dst: Engine, metadata: MetaData | None = None) -> dict[str, tuple[int, int]]:
    mismatches: dict[str, tuple[int, int]] = {}
    for table in ordered_tables(metadata):
        left = row_count(src, table)
        right = row_count(dst, table)
        if left != right:
            mismatches[table.name] = (left, right)
    return mismatches


def migrate(
    sqlite_url: str,
    postgres_url: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    metadata = load_metadata()
    src_url = normalize_sqlite_url(sqlite_url)
    dst_url = normalize_postgres_url(postgres_url)
    src = make_engine(src_url)
    dst = make_engine(dst_url)
    try:
        source_missing = missing_tables(src, metadata)
        dest_missing = missing_tables(dst, metadata)
        dest_counts = destination_row_counts(dst, metadata)
        occupied = {name: count for name, count in dest_counts.items() if count}
        plan = {
            "dry_run": dry_run,
            "sqlite_url": src_url,
            "postgres_url": dst_url,
            "tables": [table.name for table in ordered_tables(metadata)],
            "source_missing_tables": source_missing,
            "destination_missing_tables": dest_missing,
            "destination_occupied": occupied,
        }
        if source_missing:
            raise RuntimeError(f"SQLite source is missing tables: {source_missing}")
        if dry_run:
            plan["source_counts"] = {table.name: row_count(src, table) for table in ordered_tables(metadata)}
            return plan
        if occupied:
            raise RuntimeError(
                "PostgreSQL destination already has rows; refusing to copy. "
                f"Occupied tables: {occupied}"
            )
        ensure_postgres_schema(dst, dry_run=False)
        copied: dict[str, int] = {}
        for table in ordered_tables(metadata):
            copied[table.name] = copy_table(src, dst, table)
        sequences = reset_postgres_sequences(dst, metadata)
        mismatches = verify_row_counts(src, dst, metadata)
        if mismatches:
            raise RuntimeError(f"row-count mismatch after copy: {mismatches}")
        plan.update(
            {
                "copied": copied,
                "sequences_reset": sequences,
                "row_counts_match": True,
            }
        )
        return plan
    finally:
        src.dispose()
        dst.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Copy the Kraken SQLite store into PostgreSQL.")
    parser.add_argument("--sqlite-url", required=True, help="SQLite URL or filesystem path")
    parser.add_argument("--postgres-url", required=True, help="PostgreSQL URL")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without writing")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = migrate(args.sqlite_url, args.postgres_url, dry_run=args.dry_run)
    except Exception as exc:
        print(f"migrate_sqlite_to_postgres failed: {exc}", file=sys.stderr)
        return 1
    mode = "dry-run" if result["dry_run"] else "copied"
    print(f"{mode}: {len(result['tables'])} tables")
    if result["dry_run"]:
        print("source_missing_tables:", result["source_missing_tables"] or "none")
        print("destination_missing_tables:", result["destination_missing_tables"] or "none")
        print("destination_occupied:", result["destination_occupied"] or "none")
        for name, count in result.get("source_counts", {}).items():
            print(f"  {name}: {count}")
        return 0
    for name, count in result["copied"].items():
        print(f"  {name}: {count}")
    print("sequences_reset:", ", ".join(result["sequences_reset"]) or "none")
    print("row_counts_match: yes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
