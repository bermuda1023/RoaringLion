"""Alembic environment: all 49 ORM tables, same URL rules as app.db.database."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import engine_from_config, inspect, pool

from app.db.database import Base, get_database_url, import_all_models

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

import_all_models()
target_metadata = Base.metadata


def _migration_url() -> str:
    """ROARING_LION_DB_URL wins, then DATABASE_URL, then the SQLite default.

    Bare postgresql:// and postgres:// are rewritten to postgresql+psycopg://.
    """
    override = config.get_main_option("sqlalchemy.url")
    env_set = bool(os.getenv("ROARING_LION_DB_URL") or os.getenv("DATABASE_URL"))
    if env_set:
        return get_database_url()
    if override and override != "sqlite:///roaring_lion.db":
        from app.db.database import _postgres_url_for_psycopg

        return _postgres_url_for_psycopg(override)
    return get_database_url()


def run_migrations_offline() -> None:
    url = _migration_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=url.startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = _migration_url()
    configuration = config.get_section(config.config_ini_section, {}) or {}
    configuration["sqlalchemy.url"] = url
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as probe:
        existing = set(inspect(probe).get_table_names())
        expected = set(target_metadata.tables)
        current = MigrationContext.configure(probe).get_current_revision()
        audit_cols: set[str] = set()
        fund_cols: set[str] = set()
        contract_cols: set[str] = set()
        rollup_cols: set[str] = set()
        if "lineage_manifests" in existing:
            audit_cols = {col["name"] for col in inspect(probe).get_columns("lineage_manifests")}
        if "fund_assumption_changes" in existing:
            fund_cols = {col["name"] for col in inspect(probe).get_columns("fund_assumption_changes")}
        if "contracts" in existing:
            contract_cols = {col["name"] for col in inspect(probe).get_columns("contracts")}
        if "exposure_geo_rollups" in existing:
            rollup_cols = {col["name"] for col in inspect(probe).get_columns("exposure_geo_rollups")}
        probe.rollback()
    # create_all / init_engine leaves no alembic_version. Stamp head only when
    # that schema already has the audit columns, the caller-address columns,
    # the fund-assumption table, and the exposure columns from 0005. An older
    # startup database has the baseline tables without those pieces. Stamp it
    # at 0001 so upgrade applies 0002 through 0005 instead of running 0001
    # again and failing on tables that already exist. A startup database that
    # already has the 0004 columns, but not the 0005 columns, is stamped at
    # 0004 so only 0005 runs. Replaying 0002 on that database would fail,
    # because those columns are already there.
    baseline = "contracts" in existing and "lineage_manifests" in existing
    if current is None and baseline:
        script = ScriptDirectory.from_config(config)
        audit_ready = {"category", "before_json", "actor_address", "system_job"} <= audit_cols
        fund_ready = "fund_assumption_changes" in existing and "actor_address" in fund_cols
        exposure_ready = "seeded_demo" in contract_cols and "attribute_slices_json" in rollup_cols
        complete = bool(expected) and expected <= existing and audit_ready and fund_ready and exposure_ready
        if complete:
            stamp = "head"
        elif audit_ready and fund_ready:
            stamp = "0004"
        else:
            stamp = "0001"
        with connectable.begin() as connection:
            MigrationContext.configure(connection).stamp(script, stamp)
        if complete:
            return
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=url.startswith("sqlite"),
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
