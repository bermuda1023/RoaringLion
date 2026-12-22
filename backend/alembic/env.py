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
    # Keep application loggers alive. The default disables every logger that
    # already exists, so a migration test would silence later failure logs.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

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
        if "lineage_manifests" in existing:
            audit_cols = {col["name"] for col in inspect(probe).get_columns("lineage_manifests")}
        if "fund_assumption_changes" in existing:
            fund_cols = {col["name"] for col in inspect(probe).get_columns("fund_assumption_changes")}
        probe.rollback()
    # create_all / init_engine leaves no alembic_version. Stamp head only when
    # that schema already has the audit columns, the caller-address columns, and
    # the fund-assumption table. An older startup database has the baseline
    # tables without those pieces. Stamp it at 0001 so upgrade applies 0002,
    # 0003, and 0004 instead of running 0001 again and failing on tables that
    # already exist.
    baseline = "contracts" in existing and "lineage_manifests" in existing
    if current is None and baseline:
        script = ScriptDirectory.from_config(config)
        audit_ready = {"category", "before_json", "actor_address", "system_job"} <= audit_cols
        fund_ready = "fund_assumption_changes" in existing and "actor_address" in fund_cols
        complete = bool(expected) and expected <= existing and audit_ready and fund_ready
        with connectable.begin() as connection:
            MigrationContext.configure(connection).stamp(script, "head" if complete else "0001")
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
