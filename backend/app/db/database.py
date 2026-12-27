"""SQLAlchemy 2.0 database engine & session factory (SQLite default, Postgres-ready)."""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


def get_data_dir() -> Path:
    base = Path(os.getenv("ROARING_LION_DATA_DIR", str(Path(__file__).resolve().parents[3] / ".data")))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _postgres_url_for_psycopg(url: str) -> str:
    """SQLAlchemy's bare postgresql:// dialect imports psycopg2. This app depends on psycopg 3."""
    lower = url.lower()
    if lower.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    if lower.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    return url


def get_database_url() -> str:
    # Compose, ECS, and Helm set DATABASE_URL. ROARING_LION_DB_URL still wins when both are set.
    env_url = os.getenv("ROARING_LION_DB_URL") or os.getenv("DATABASE_URL")
    if env_url:
        return _postgres_url_for_psycopg(env_url)
    db_path = get_data_dir() / "roaring_lion.db"
    return f"sqlite:///{db_path}"


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None

# One API process on a 2 GB RAM / 1 CPU host. Keep the pool small so Postgres
# backends stay inside that memory budget; overflow covers a short burst.
_POSTGRES_POOL_SIZE = 5
_POSTGRES_MAX_OVERFLOW = 5
_POSTGRES_POOL_TIMEOUT = 30
_POSTGRES_POOL_RECYCLE = 1800


def import_all_models() -> None:
    """Register every ORM table on Base.metadata (49 tables across three modules)."""
    from app.db import models as _models  # noqa: F401
    from app.db import program_changes as _program_changes  # noqa: F401
    from app.services import program_watch_store as _program_watch_store  # noqa: F401


def boolean_server_default_sql(dialect_name: str) -> str:
    """Literal DEFAULT for a BOOLEAN column. Postgres rejects integer 0."""
    return "false" if dialect_name == "postgresql" else "0"


def engine_kwargs(url: str) -> dict:
    """create_engine kwargs. SQLite keeps the local-dev connect args; Postgres gets a bounded pool."""
    kwargs: dict = {"future": True, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        # timeout is the sqlite3 busy handler, in seconds. The connect listener also
        # sets PRAGMA busy_timeout so a pooled connection waits the same 30s.
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30.0}
        return kwargs
    kwargs.update(
        {
            "pool_size": _POSTGRES_POOL_SIZE,
            "max_overflow": _POSTGRES_MAX_OVERFLOW,
            "pool_timeout": _POSTGRES_POOL_TIMEOUT,
            "pool_recycle": _POSTGRES_POOL_RECYCLE,
        }
    )
    return kwargs


def init_engine(db_url: str | None = None):
    global _engine, _SessionLocal
    url = db_url or get_database_url()
    import_all_models()
    _engine = create_engine(url, **engine_kwargs(url))
    if url.startswith("sqlite"):
        # WAL lets a health read proceed during a short write. synchronous=NORMAL
        # is the usual partner of WAL on a local disk. busy_timeout is milliseconds.
        # sqlite3 keeps its own transaction mode. A manual BEGIN on every session
        # deadlocks the other connection in this process.
        # SQLite's own lower() only folds ASCII, so a case-insensitive search would miss "Élan" for "élan".
        @event.listens_for(_engine, "connect")
        def _sqlite_on_connect(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.fetchall()
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.fetchall()
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.fetchall()
            cursor.close()
            dbapi_connection.create_function(
                "lower", 1, lambda v: v.lower() if isinstance(v, str) else v, deterministic=True
            )

    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=_engine)
    # Lightweight additive column check so existing local SQLite DBs pick up new columns seamlessly
    insp = inspect(_engine)
    if "contracts" in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns("contracts")}
        if "profile_json" not in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN profile_json TEXT DEFAULT '{}'"))
        if "authorized_line" in cols:
            with _engine.begin() as conn:
                if "written_line" in cols:
                    conn.execute(
                        text(
                            "UPDATE contracts SET written_line = authorized_line "
                            "WHERE written_line IS NULL AND authorized_line IS NOT NULL"
                        )
                    )
                conn.execute(text("ALTER TABLE contracts DROP COLUMN authorized_line"))
        if "technical_rol" in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts DROP COLUMN technical_rol"))
        if "portfolio_snapshot_date" not in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN portfolio_snapshot_date VARCHAR(30)"))
        if "watched_folder" not in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN watched_folder VARCHAR(260)"))
        if "estimated_signed_line" not in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN estimated_signed_line FLOAT"))
        if "seeded_demo" not in cols:
            with _engine.begin() as conn:
                default_sql = boolean_server_default_sql(_engine.dialect.name)
                conn.execute(
                    text(
                        f"ALTER TABLE contracts ADD COLUMN seeded_demo BOOLEAN NOT NULL DEFAULT {default_sql}"
                    )
                )
        if "is_inwards_retro" not in cols:
            with _engine.begin() as conn:
                default_sql = boolean_server_default_sql(_engine.dialect.name)
                conn.execute(
                    text(
                        f"ALTER TABLE contracts ADD COLUMN is_inwards_retro BOOLEAN NOT NULL DEFAULT {default_sql}"
                    )
                )
        if "retro_eligible" not in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN retro_eligible BOOLEAN"))
        if "model_views_json" not in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN model_views_json TEXT DEFAULT '[]'"))
        if "active_model_view" not in cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN active_model_view VARCHAR(8)"))
        if "unique_code_key" not in cols:
            import json as _json

            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contracts ADD COLUMN unique_code_key VARCHAR(120)"))
                rows = conn.execute(text("SELECT programme_id, profile_json FROM contracts")).fetchall()
                seen_codes: set[str] = set()
                for pid, raw_prof in rows:
                    if not raw_prof:
                        continue
                    try:
                        prof = _json.loads(raw_prof)
                    except Exception:
                        continue
                    if not isinstance(prof, dict):
                        continue
                    code = str(prof.get("unique_code") or prof.get("uniqueCode") or "").strip().lower()
                    if code and code not in seen_codes:
                        seen_codes.add(code)
                        conn.execute(
                            text("UPDATE contracts SET unique_code_key = :code WHERE programme_id = :pid"),
                            {"code": code, "pid": pid},
                        )
        with _engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_contracts_unique_code_key "
                    "ON contracts (unique_code_key) WHERE unique_code_key IS NOT NULL"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_contracts_programme_id_lower "
                    "ON contracts (lower(programme_id))"
                )
            )
    if "sim_sets" in insp.get_table_names():
        sim_cols = {c["name"] for c in insp.get_columns("sim_sets")}
        if "rp_keys_json" not in sim_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE sim_sets ADD COLUMN rp_keys_json TEXT DEFAULT '[]'"))
        if "book_sim_set_id" not in sim_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE sim_sets ADD COLUMN book_sim_set_id VARCHAR(80) DEFAULT ''"))
    if "optimizer_saved_runs" in insp.get_table_names():
        run_cols = {c["name"] for c in insp.get_columns("optimizer_saved_runs")}
        if "client_request_id" not in run_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE optimizer_saved_runs ADD COLUMN client_request_id VARCHAR(80)"))
        with _engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_optimizer_saved_runs_client_request "
                    "ON optimizer_saved_runs (client_request_id) WHERE client_request_id IS NOT NULL"
                )
            )
    if "sim_sets" in insp.get_table_names():
        sim_cols = {c["name"] for c in insp.get_columns("sim_sets")}
        if "loss_files_json" not in sim_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE sim_sets ADD COLUMN loss_files_json TEXT DEFAULT '[]'"))
    if "submission_drafts" in insp.get_table_names():
        draft_cols = {c["name"] for c in insp.get_columns("submission_drafts")}
        draft_alters: list[str] = []
        if "group_id" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN group_id VARCHAR(80)")
        if "group_label" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN group_label VARCHAR(300) DEFAULT ''")
        if "match_status" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN match_status VARCHAR(20) DEFAULT ''")
        if "match_candidates_json" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN match_candidates_json TEXT DEFAULT '[]'")
        if "ignored_for_notes" not in draft_cols:
            default_sql = boolean_server_default_sql(_engine.dialect.name)
            draft_alters.append(
                "ALTER TABLE submission_drafts ADD COLUMN ignored_for_notes "
                f"BOOLEAN NOT NULL DEFAULT {default_sql}"
            )
        if "folder_bucket" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN folder_bucket VARCHAR(30)")
        if "contract_stage" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN contract_stage VARCHAR(20)")
        if "contract_stage_source" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN contract_stage_source VARCHAR(20)")
        if "stored_rel_path" not in draft_cols:
            draft_alters.append("ALTER TABLE submission_drafts ADD COLUMN stored_rel_path VARCHAR(500)")
        if draft_alters:
            with _engine.begin() as conn:
                for stmt in draft_alters:
                    conn.execute(text(stmt))
        with _engine.begin() as conn:
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_submission_drafts_group_id ON submission_drafts (group_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_submission_drafts_source_hash ON submission_drafts (source_hash)"))
    ensure_fund_assumption_pricing_columns(_engine)
    ensure_lineage_audit_columns(_engine)
    ensure_claim_source_columns(_engine)
    ensure_exposure_source_columns(_engine)
    ensure_layer_peril_fit_columns(_engine)
    ensure_exposure_geo_rollup_columns(_engine)
    ensure_exposure_snapshot_client_index(_engine)
    if "uw_memos" in insp.get_table_names():
        memo_cols = {c["name"] for c in insp.get_columns("uw_memos")}
        if "note_meta_json" not in memo_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE uw_memos ADD COLUMN note_meta_json TEXT DEFAULT '{}'"))
    return _engine


def ensure_layer_peril_fit_columns(engine) -> None:
    """Add the unadjusted cat-model columns to an existing fits table. Safe to run twice."""
    insp = inspect(engine)
    if "layer_peril_el_fits" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("layer_peril_el_fits")}
    alters: list[str] = []
    if "unadjusted_weight" not in cols:
        alters.append("ALTER TABLE layer_peril_el_fits ADD COLUMN unadjusted_weight FLOAT DEFAULT 0")
    if "unadjusted_el_100_m" not in cols:
        alters.append("ALTER TABLE layer_peril_el_fits ADD COLUMN unadjusted_el_100_m FLOAT")
    if "extra_models_json" not in cols:
        alters.append("ALTER TABLE layer_peril_el_fits ADD COLUMN extra_models_json TEXT DEFAULT '[]'")
    if not alters:
        return
    with engine.begin() as conn:
        for stmt in alters:
            conn.execute(text(stmt))


def ensure_exposure_snapshot_client_index(engine) -> None:
    """Scope snapshot uniqueness to client + EDM + portfolio. Safe to run twice."""
    insp = inspect(engine)
    if "exposure_snapshots" not in insp.get_table_names():
        return
    indexes = {idx["name"] for idx in insp.get_indexes("exposure_snapshots")}
    with engine.begin() as conn:
        if "uq_exposure_snapshot_edm_port" in indexes:
            conn.execute(text("DROP INDEX IF EXISTS uq_exposure_snapshot_edm_port"))
        if "uq_exposure_snapshot_client_edm_port" in indexes:
            conn.execute(text("DROP INDEX IF EXISTS uq_exposure_snapshot_client_edm_port"))
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_exposure_snapshot_prog_client_edm_port "
                "ON exposure_snapshots (programme_id, client_key, edm_name, portfolio_id)"
            )
        )


def ensure_exposure_geo_rollup_columns(engine) -> None:
    """Add currency and attribute slices to an existing geo-rollup table. Safe to run twice."""
    insp = inspect(engine)
    if "exposure_geo_rollups" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("exposure_geo_rollups")}
    alters: list[str] = []
    if "currency" not in cols:
        alters.append("ALTER TABLE exposure_geo_rollups ADD COLUMN currency VARCHAR(12) DEFAULT 'USD'")
    if "attribute_slices_json" not in cols:
        alters.append("ALTER TABLE exposure_geo_rollups ADD COLUMN attribute_slices_json TEXT DEFAULT '[]'")
    if not alters:
        return
    with engine.begin() as conn:
        for stmt in alters:
            conn.execute(text(stmt))


def ensure_fund_assumption_pricing_columns(engine) -> None:
    """Add technical-pricing columns to an existing fund-assumption history. Safe to run twice."""
    insp = inspect(engine)
    if "fund_assumption_changes" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("fund_assumption_changes")}
    alters = [
        name
        for name in (
            "target_return_on_capital",
            "brokerage_pct",
            "fronting_and_tax_pct",
            "operating_expense_pct",
            "margin_pct",
            "actor_address",
        )
        if name not in cols
    ]
    if not alters:
        return
    with engine.begin() as conn:
        for name in alters:
            kind = "VARCHAR(64)" if name == "actor_address" else "FLOAT"
            conn.execute(text(f"ALTER TABLE fund_assumption_changes ADD COLUMN {name} {kind}"))


def ensure_lineage_audit_columns(engine) -> None:
    """Add audit search columns to an existing lineage table. Safe to run twice.

    Fills the new columns from the event that was already stored. It does not
    change the original actor, parameters, or breadcrumb.
    """
    insp = inspect(engine)
    if "lineage_manifests" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("lineage_manifests")}
    alters = {
        "category": "ALTER TABLE lineage_manifests ADD COLUMN category VARCHAR(20)",
        "programme_id": "ALTER TABLE lineage_manifests ADD COLUMN programme_id VARCHAR(80)",
        "layer_id": "ALTER TABLE lineage_manifests ADD COLUMN layer_id VARCHAR(80)",
        "layers_json": "ALTER TABLE lineage_manifests ADD COLUMN layers_json TEXT",
        "actor_name": "ALTER TABLE lineage_manifests ADD COLUMN actor_name VARCHAR(120)",
        "actor_address": "ALTER TABLE lineage_manifests ADD COLUMN actor_address VARCHAR(64)",
        "system_job": "ALTER TABLE lineage_manifests ADD COLUMN system_job VARCHAR(80)",
        "summary": "ALTER TABLE lineage_manifests ADD COLUMN summary TEXT",
        "before_json": "ALTER TABLE lineage_manifests ADD COLUMN before_json TEXT",
        "after_json": "ALTER TABLE lineage_manifests ADD COLUMN after_json TEXT",
    }
    missing = [sql for name, sql in alters.items() if name not in cols]
    if missing:
        with engine.begin() as conn:
            for stmt in missing:
                conn.execute(text(stmt))
    indexes = {
        "ix_lineage_manifests_created_at": "CREATE INDEX IF NOT EXISTS ix_lineage_manifests_created_at ON lineage_manifests (created_at)",
        "ix_lineage_manifests_category_created": "CREATE INDEX IF NOT EXISTS ix_lineage_manifests_category_created ON lineage_manifests (category, created_at)",
        "ix_lineage_manifests_programme_created": "CREATE INDEX IF NOT EXISTS ix_lineage_manifests_programme_created ON lineage_manifests (programme_id, created_at)",
        "ix_lineage_manifests_layer_id": "CREATE INDEX IF NOT EXISTS ix_lineage_manifests_layer_id ON lineage_manifests (layer_id)",
        "ix_lineage_manifests_actor_name": "CREATE INDEX IF NOT EXISTS ix_lineage_manifests_actor_name ON lineage_manifests (actor_name)",
        "ix_lineage_manifests_actor_address": "CREATE INDEX IF NOT EXISTS ix_lineage_manifests_actor_address ON lineage_manifests (actor_address)",
        "ix_lineage_manifests_run_output": "CREATE INDEX IF NOT EXISTS ix_lineage_manifests_run_output ON lineage_manifests (run_type, output_hash)",
    }
    with engine.begin() as conn:
        for stmt in indexes.values():
            conn.execute(text(stmt))
    from app.services.audit_trail import backfill_lineage_indexes

    backfill_lineage_indexes(engine)


def ensure_claim_source_columns(engine) -> None:
    """Add provenance columns to an existing claims table. Safe to run twice."""
    insp = inspect(engine)
    if "claims" not in insp.get_table_names():
        return
    claim_cols = {c["name"] for c in insp.get_columns("claims")}
    claim_alters: list[str] = []
    if "source_document" not in claim_cols:
        claim_alters.append("ALTER TABLE claims ADD COLUMN source_document VARCHAR(260) DEFAULT ''")
    if "source_page" not in claim_cols:
        claim_alters.append("ALTER TABLE claims ADD COLUMN source_page VARCHAR(80) DEFAULT ''")
    if "source_snippet" not in claim_cols:
        claim_alters.append("ALTER TABLE claims ADD COLUMN source_snippet TEXT DEFAULT ''")
    if not claim_alters:
        return
    with engine.begin() as conn:
        for stmt in claim_alters:
            conn.execute(text(stmt))


def ensure_exposure_source_columns(engine) -> None:
    """Add provenance columns to an existing yearly exposure table. Safe to run twice."""
    insp = inspect(engine)
    if "yearly_exposure_factors" not in insp.get_table_names():
        return
    columns = {c["name"] for c in insp.get_columns("yearly_exposure_factors")}
    alters: list[str] = []
    if "source_document" not in columns:
        alters.append("ALTER TABLE yearly_exposure_factors ADD COLUMN source_document VARCHAR(260) DEFAULT ''")
    if "source_page" not in columns:
        alters.append("ALTER TABLE yearly_exposure_factors ADD COLUMN source_page VARCHAR(80) DEFAULT ''")
    if "source_snippet" not in columns:
        alters.append("ALTER TABLE yearly_exposure_factors ADD COLUMN source_snippet TEXT DEFAULT ''")
    if not alters:
        return
    with engine.begin() as conn:
        for stmt in alters:
            conn.execute(text(stmt))


def get_session() -> Session:
    global _SessionLocal
    if _SessionLocal is None:
        init_engine()
    return _SessionLocal()
