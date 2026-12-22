"""PostgreSQL dialect, Alembic baseline, and SQLite-to-Postgres copy checks."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import Boolean, create_engine, inspect, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from app.db.database import (
    Base,
    boolean_server_default_sql,
    engine_kwargs,
    import_all_models,
    init_engine,
)
from app.db.models import ContractRecord, SubmissionDraftRecord

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATE_SCRIPT = BACKEND_ROOT / "scripts" / "migrate_sqlite_to_postgres.py"
POSTGRES_URL = os.getenv(
    "ROARING_LION_TEST_POSTGRES_URL",
    "postgresql+psycopg://roaringlion:roaringlion_dev@127.0.0.1:5432/roaringlion_migrate",
)


def _load_migrate():
    import importlib.util

    spec = importlib.util.spec_from_file_location("migrate_sqlite_to_postgres", MIGRATE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _postgres_available() -> bool:
    try:
        engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        engine.dispose()
        return True
    except Exception:
        return False


def _reset_postgres() -> None:
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


def _run_alembic(url: str, revision: str = "head") -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BACKEND_ROOT)
    env["ROARING_LION_DB_URL"] = url
    env.pop("DATABASE_URL", None)
    return subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", revision],
        cwd=str(BACKEND_ROOT),
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


def _postgres_or_skip() -> None:
    """Skip locally when Postgres is down. Fail when the suite itself is on Postgres.

    CI's Postgres job is the only place 0002 through 0005 are applied to a real server.
    A missing migration database there must not turn into a skip.
    """
    if _postgres_available():
        return
    if os.getenv("DATABASE_URL", "").startswith("postgres"):
        pytest.fail(
            f"PostgreSQL migration database is not reachable at {POSTGRES_URL}. "
            "Create it before pytest so revisions 0002 through 0005 actually run."
        )
    pytest.skip("live PostgreSQL is not available")


def _alembic_version(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _assert_0002_and_0003_applied(engine) -> None:
    names = set(inspect(engine).get_table_names())
    cols = {col["name"] for col in inspect(engine).get_columns("lineage_manifests")}
    contract_cols = {col["name"] for col in inspect(engine).get_columns("contracts")}
    rollup_cols = {col["name"] for col in inspect(engine).get_columns("exposure_geo_rollups")}
    assert _alembic_version(engine) == "0005"
    assert "fund_assumption_changes" in names
    assert {"category", "before_json", "actor_address", "system_job"} <= cols
    assert "seeded_demo" in contract_cols
    assert "attribute_slices_json" in rollup_cols


def test_metadata_registers_all_49_tables():
    import_all_models()
    assert len(Base.metadata.tables) == 49
    assert "fund_assumption_changes" in Base.metadata.tables


def test_ignored_for_notes_compiles_false_on_postgres_and_sqlite():
    import_all_models()
    table = SubmissionDraftRecord.__table__
    pg_ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
    sqlite_ddl = str(CreateTable(table).compile(dialect=sqlite.dialect()))
    assert "ignored_for_notes" in pg_ddl
    assert "DEFAULT false" in pg_ddl or "DEFAULT FALSE" in pg_ddl
    assert "DEFAULT 0" not in pg_ddl.split("ignored_for_notes", 1)[1].split(",", 1)[0]
    assert "ignored_for_notes" in sqlite_ddl
    compiled_default = table.c.ignored_for_notes.server_default.arg.compile(dialect=postgresql.dialect())
    assert "false" in str(compiled_default).lower()


def test_all_orm_tables_compile_on_postgresql_dialect():
    import_all_models()
    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=dialect))
        assert table.name in ddl
        for column in table.columns:
            if isinstance(column.type, Boolean) and column.server_default is not None:
                default_sql = str(column.server_default.arg.compile(dialect=dialect)).lower()
                assert "false" in default_sql or "true" in default_sql
                assert default_sql.strip() not in {"0", "1"}


def test_boolean_alter_default_is_dialect_safe():
    assert boolean_server_default_sql("postgresql") == "false"
    assert boolean_server_default_sql("sqlite") == "0"


def test_postgres_engine_uses_pre_ping_and_bounded_pool():
    kwargs = engine_kwargs("postgresql+psycopg://db/roaring")
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_size"] == 5
    assert kwargs["max_overflow"] == 5
    assert kwargs["pool_recycle"] == 1800
    sqlite_kwargs = engine_kwargs("sqlite:///:memory:")
    assert sqlite_kwargs["pool_pre_ping"] is True
    assert sqlite_kwargs["connect_args"]["check_same_thread"] is False
    assert "pool_size" not in sqlite_kwargs


def test_init_engine_adds_ignored_for_notes_on_legacy_sqlite(tmp_path):
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    raw = create_engine(url)
    with raw.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE submission_drafts ("
                "draft_id VARCHAR(80) PRIMARY KEY, "
                "door VARCHAR(20), "
                "status VARCHAR(30), "
                "target_programme_id VARCHAR(80), "
                "group_id VARCHAR(80), "
                "source_hash VARCHAR(64))"
            )
        )
    raw.dispose()

    import app.db.database as db_mod

    prev_engine, prev_session = db_mod._engine, db_mod._SessionLocal
    try:
        migrated = init_engine(url)
        cols = {col["name"] for col in inspect(migrated).get_columns("submission_drafts")}
        assert "ignored_for_notes" in cols
    finally:
        db_mod._engine, db_mod._SessionLocal = prev_engine, prev_session


def test_alembic_upgrade_head_on_fresh_sqlite(tmp_path):
    url = f"sqlite:///{tmp_path / 'alembic.db'}"
    result = _run_alembic(url)
    assert result.returncode == 0, result.stdout + result.stderr
    engine = create_engine(url)
    names = set(inspect(engine).get_table_names())
    engine.dispose()
    import_all_models()
    expected = set(Base.metadata.tables)
    assert expected <= names
    assert "alembic_version" in names
    assert len(expected) == 49
    assert "fund_assumption_changes" in names


def test_sqlite_to_postgres_copy_script_dry_run_and_parity(tmp_path):
    migrate = _load_migrate()
    sqlite_path = tmp_path / "source.db"
    sqlite_url = f"sqlite:///{sqlite_path}"
    import app.db.database as db_mod

    prev_engine, prev_session = db_mod._engine, db_mod._SessionLocal
    engine = init_engine(sqlite_url)
    now = datetime.now(timezone.utc)
    try:
        _run_copy_script_assertions(engine, sqlite_url, migrate, now)
    finally:
        if db_mod._engine is not None:
            db_mod._engine.dispose()
        db_mod._engine, db_mod._SessionLocal = prev_engine, prev_session


def _run_copy_script_assertions(engine, sqlite_url, migrate, now):
    with engine.begin() as conn:
        conn.execute(
            ContractRecord.__table__.insert(),
            {
                "programme_id": "P-COPY-1",
                "chain_id": "",
                "cedent_name": "Cedent",
                "programme_name": "Copy",
                "treaty_year": 2027,
                "renewal_period": "J27",
                "office": "BDA",
                "underwriter": "U",
                "broker": "B",
                "status": "QUOTED",
                "direction": "ASSUMED",
                "is_inwards_retro": False,
                "structure": "OCC_XL",
                "instrument": "UNL",
                "placement": "OPEN_MARKET",
                "hours_clause": 72,
                "written_line": 1.0,
                "signed_line": 1.0,
                "limit": 10.0,
                "attachment": 5.0,
                "deposit_premium": 1.0,
                "rol": 0.1,
                "brokerage_pct": 0.1,
                "fronting_fee_pct": 0.02,
                "collateral_required": 0.0,
                "currency": "USD",
                "sim_set_id": "S1",
                "region_perils_json": "[]",
                "perils_json": "[]",
                "custom_tags_json": "[]",
                "uplift_set_json": "{}",
                "graph_json": "{}",
                "profile_json": "{}",
                "version": 1,
                "content_hash": "",
                "updated_at": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO lineage_links (source_id, target_id, link_type, created_at) "
                "VALUES ('a', 'b', 'USES', :created_at)"
            ),
            {"created_at": now},
        )
    engine.dispose()

    with pytest.raises(ValueError, match="PostgreSQL"):
        migrate.normalize_postgres_url(sqlite_url)

    _postgres_or_skip()

    dry = migrate.migrate(sqlite_url, POSTGRES_URL, dry_run=True)
    assert dry["dry_run"] is True
    assert len(dry["tables"]) == 49
    assert dry["source_counts"]["contracts"] == 1
    assert dry["source_counts"]["lineage_links"] == 1

    _reset_postgres()
    result = migrate.migrate(sqlite_url, POSTGRES_URL, dry_run=False)
    assert result["row_counts_match"] is True
    assert result["copied"]["contracts"] == 1
    assert result["copied"]["lineage_links"] == 1
    assert "lineage_links.id" in result["sequences_reset"]
    stamped = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    with stamped.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    stamped.dispose()
    assert version == "0005"
    upgrade_again = _run_alembic(POSTGRES_URL)
    assert upgrade_again.returncode == 0, upgrade_again.stdout + upgrade_again.stderr

    dst = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    with dst.connect() as conn:
        programme = conn.execute(text("SELECT programme_id, is_inwards_retro FROM contracts")).one()
        assert programme[0] == "P-COPY-1"
        next_id = conn.execute(
            text(
                "INSERT INTO lineage_links (source_id, target_id, link_type, created_at) "
                "VALUES ('c', 'd', 'USES', NOW()) RETURNING id"
            )
        ).scalar_one()
        assert int(next_id) == 2
    dst.dispose()


def test_alembic_upgrade_head_on_fresh_postgres():
    """Empty database: upgrade head applies 0001, then 0002 through 0005."""
    _postgres_or_skip()
    _reset_postgres()
    result = _run_alembic(POSTGRES_URL)
    assert result.returncode == 0, result.stdout + result.stderr
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    _assert_0002_and_0003_applied(engine)
    names = set(inspect(engine).get_table_names())
    with engine.connect() as conn:
        ignored_default = conn.execute(
            text(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'submission_drafts' AND column_name = 'ignored_for_notes'"
            )
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO submission_drafts ("
                "draft_id, door, status, source_filename, source_file_type, source_ref, "
                "source_hash, group_label, match_status, match_candidates_json, "
                "overall_confidence, extracted_json, graph_json, created_at, updated_at"
                ") VALUES ("
                "'d1', 'DROP_IN', 'PENDING_REVIEW', 'a.pdf', 'PDF', '', "
                "'h', '', '', '[]', 0.5, '{}', '{}', NOW(), NOW())"
            )
        )
        ignored = conn.execute(
            text("SELECT ignored_for_notes FROM submission_drafts WHERE draft_id = 'd1'")
        ).scalar_one()
    engine.dispose()
    import_all_models()
    assert set(Base.metadata.tables) <= names
    assert "false" in str(ignored_default).lower()
    assert ignored is False


def test_alembic_upgrade_applies_0002_and_0003_on_older_startup_schema():
    """A database built by startup code from before 0002 has no alembic stamp.

    It has the baseline tables, no audit columns, and no fund-assumption table.
    upgrade head must apply 0002 through 0005 instead of running 0001 again.
    """
    _postgres_or_skip()
    _reset_postgres()
    created = _run_alembic(POSTGRES_URL, "0001")
    assert created.returncode == 0, created.stdout + created.stderr
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    cols = {col["name"] for col in inspect(engine).get_columns("lineage_manifests")}
    assert "category" not in cols and "before_json" not in cols
    assert "fund_assumption_changes" not in inspect(engine).get_table_names()
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
    engine.dispose()

    upgraded = _run_alembic(POSTGRES_URL)
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    _assert_0002_and_0003_applied(engine)
    engine.dispose()


def test_alembic_upgrade_applies_0005_when_startup_schema_stopped_at_0004():
    """A startup database that already has the 0004 columns still needs 0005.

    Stamping it at 0001 would replay 0002 and fail on columns that exist.
    """
    _postgres_or_skip()
    _reset_postgres()
    created = _run_alembic(POSTGRES_URL, "0004")
    assert created.returncode == 0, created.stdout + created.stderr
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    contract_cols = {col["name"] for col in inspect(engine).get_columns("contracts")}
    rollup_cols = {col["name"] for col in inspect(engine).get_columns("exposure_geo_rollups")}
    assert "seeded_demo" not in contract_cols
    assert "attribute_slices_json" not in rollup_cols
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
    engine.dispose()

    upgraded = _run_alembic(POSTGRES_URL)
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    _assert_0002_and_0003_applied(engine)
    engine.dispose()


def test_alembic_upgrade_stamps_schema_created_by_init_engine():
    _postgres_or_skip()
    _reset_postgres()
    import app.db.database as db_mod

    prev_engine, prev_session = db_mod._engine, db_mod._SessionLocal
    try:
        engine = init_engine(POSTGRES_URL)
        names = set(inspect(engine).get_table_names())
        import_all_models()
        assert set(Base.metadata.tables) <= names
        assert "alembic_version" not in names
        engine.dispose()
    finally:
        if db_mod._engine is not None:
            db_mod._engine.dispose()
        db_mod._engine, db_mod._SessionLocal = prev_engine, prev_session

    result = _run_alembic(POSTGRES_URL)
    assert result.returncode == 0, result.stdout + result.stderr
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    names = set(inspect(engine).get_table_names())
    engine.dispose()
    assert version == "0005"
    import_all_models()
    assert set(Base.metadata.tables) <= names


def test_init_engine_creates_schema_on_postgres():
    _postgres_or_skip()
    _reset_postgres()
    import app.db.database as db_mod

    prev_engine, prev_session = db_mod._engine, db_mod._SessionLocal
    try:
        engine = init_engine(POSTGRES_URL)
        names = set(inspect(engine).get_table_names())
        import_all_models()
        assert set(Base.metadata.tables) <= names
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO submission_drafts ("
                    "draft_id, door, status, source_filename, source_file_type, source_ref, "
                    "source_hash, group_label, match_status, match_candidates_json, "
                    "overall_confidence, extracted_json, graph_json, created_at, updated_at"
                    ") VALUES ("
                    "'d2', 'DROP_IN', 'PENDING_REVIEW', 'b.pdf', 'PDF', '', "
                    "'h2', '', '', '[]', 0.5, '{}', '{}', NOW(), NOW())"
                )
            )
            ignored = conn.execute(
                text("SELECT ignored_for_notes FROM submission_drafts WHERE draft_id = 'd2'")
            ).scalar_one()
        assert ignored is False
    finally:
        if db_mod._engine is not None:
            db_mod._engine.dispose()
        db_mod._engine, db_mod._SessionLocal = prev_engine, prev_session


def test_legacy_postgres_adds_ignored_for_notes_with_false_default():
    _postgres_or_skip()
    _reset_postgres()
    raw = create_engine(POSTGRES_URL, pool_pre_ping=True, future=True)
    with raw.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE submission_drafts ("
                "draft_id VARCHAR(80) PRIMARY KEY, "
                "door VARCHAR(20), "
                "status VARCHAR(30), "
                "target_programme_id VARCHAR(80), "
                "group_id VARCHAR(80), "
                "source_hash VARCHAR(64))"
            )
        )
    raw.dispose()

    import app.db.database as db_mod

    prev_engine, prev_session = db_mod._engine, db_mod._SessionLocal
    try:
        engine = init_engine(POSTGRES_URL)
        cols = {col["name"] for col in inspect(engine).get_columns("submission_drafts")}
        assert "ignored_for_notes" in cols
        with engine.connect() as conn:
            default = conn.execute(
                text(
                    "SELECT column_default FROM information_schema.columns "
                    "WHERE table_name = 'submission_drafts' AND column_name = 'ignored_for_notes'"
                )
            ).scalar_one()
        assert "false" in str(default).lower()
    finally:
        if db_mod._engine is not None:
            db_mod._engine.dispose()
        db_mod._engine, db_mod._SessionLocal = prev_engine, prev_session
