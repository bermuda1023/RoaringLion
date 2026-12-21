"""Alembic environment: all 48 ORM tables, same URL rules as app.db.database."""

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
        probe.rollback()
    # create_all / init_engine may already have built the tables.
    # Stamp head only when the audit columns are already there. An older
    # database that has the baseline tables but not those columns is stamped
    # at 0001 so upgrade applies 0002 instead of skipping it.
    if current is None and expected and expected <= existing:
        script = ScriptDirectory.from_config(config)
        audit_ready = False
        if "lineage_manifests" in existing:
            audit_cols = {col["name"] for col in inspect(connectable).get_columns("lineage_manifests")}
            audit_ready = "category" in audit_cols and "before_json" in audit_cols
        with connectable.begin() as connection:
            MigrationContext.configure(connection).stamp(script, "head" if audit_ready else "0001")
        if audit_ready:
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
