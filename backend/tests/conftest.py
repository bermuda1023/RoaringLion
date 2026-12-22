"""Hermetic pytest fixture: one seeded database per test file, Parquet in a session directory."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import pytest
from starlette.testclient import TestClient

_tmp_dir = tempfile.mkdtemp(prefix="roaring_lion_pytest_")
os.environ["ROARING_LION_DATA_DIR"] = _tmp_dir
# The full demo book is about 150,000 buildings. Tests keep a smaller file and
# wait for it, so a request never races an unfinished seed.
os.environ["ROARING_LION_DEMO_LOCATION_CAP"] = "12000"
os.environ["ROARING_LION_DEMO_SEED_BLOCKING"] = "1"

# Filled after collection, once the app has seeded the session database.
_SUITE_URL: str | None = None
_SEED_SQLITE: Path | None = None
_PG_TEMPLATE = "rl_pytest_seed"
_ACTIVE_PG_DB: str | None = None

_ORIG_REQUEST = TestClient.request


def _programme_id_from_path(path: str) -> str | None:
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "api" and parts[1] in {"contracts", "programmes"}:
        return parts[2]
    return None


def _current_version(programme_id: str) -> int | None:
    from app.main import CONTRACT_STORE

    contract = CONTRACT_STORE.get_contract(programme_id)
    return None if contract is None else int(contract.version)


def _inject_expected_version(method: str, url: str, kwargs: dict) -> tuple[str, dict]:
    """Keep older tests working: fill expectedVersion when the call omitted it.

    Versioning tests send expectedVersion themselves, including a stale value.
    """
    verb = method.upper()
    parsed = urlparse(str(url))
    path = parsed.path
    query = parse_qs(parsed.query, keep_blank_values=True)
    programme_id = _programme_id_from_path(path)
    if not programme_id or verb not in {"PUT", "POST", "DELETE"}:
        return url, kwargs

    needs_query = (
        (verb == "PUT" and (path.endswith("/graph") or path.endswith("/uplifts")))
        or (verb == "POST" and path.endswith("/layers"))
        or (verb == "DELETE" and "/layers/" in path)
        or (verb == "POST" and path.endswith("/link-prior"))
    )
    needs_body = verb == "PUT" and (
        path.rstrip("/").endswith(programme_id) or path.endswith("/layers")
    ) and "/programmes/" not in path

    if needs_query and "expectedVersion" not in query:
        version = _current_version(programme_id)
        if version is not None:
            query["expectedVersion"] = [str(version)]
            url = urlunparse(parsed._replace(query=urlencode(query, doseq=True)))
    if needs_body:
        payload = kwargs.get("json")
        if isinstance(payload, dict) and "expectedVersion" not in payload:
            version = _current_version(programme_id)
            if version is not None:
                kwargs = dict(kwargs)
                kwargs["json"] = {**payload, "expectedVersion": version}
    if verb == "POST" and path.endswith("/bind"):
        payload = kwargs.get("json")
        if payload is None:
            payload = {}
        if isinstance(payload, dict):
            filled = dict(payload)
            if "expectedVersion" not in filled and programme_id:
                version = _current_version(programme_id)
                if version is not None:
                    filled["expectedVersion"] = version
            if "layerIds" not in filled and programme_id:
                from app.main import CONTRACT_STORE

                preview = CONTRACT_STORE.bind_preview(programme_id) or []
                filled["layerIds"] = [row["nodeId"] for row in preview if row.get("canBind")]
            kwargs = dict(kwargs)
            kwargs["json"] = filled
    if verb == "POST" and path.endswith("/link-prior"):
        payload = kwargs.get("json")
        if isinstance(payload, dict) and "expectedVersion" not in payload:
            version = _current_version(programme_id)
            if version is not None:
                kwargs = dict(kwargs)
                kwargs["json"] = {**payload, "expectedVersion": version}
    return url, kwargs


def _request_with_version(self, method, url, *args, **kwargs):
    url, kwargs = _inject_expected_version(method, url, kwargs)
    return _ORIG_REQUEST(self, method, url, *args, **kwargs)


TestClient.request = _request_with_version  # type: ignore[method-assign]


def _is_postgres(url: str) -> bool:
    return url.startswith("postgresql") or url.startswith("postgres")


def _pg_conn(dbname: str):
    import psycopg
    from sqlalchemy.engine import make_url

    url = make_url(_SUITE_URL or "")
    return psycopg.connect(
        host=url.host or "127.0.0.1",
        port=url.port or 5432,
        dbname=dbname,
        user=url.username,
        password=url.password,
        autocommit=True,
    )


def _pg_terminate(dbname: str) -> None:
    with _pg_conn("postgres") as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (dbname,),
        )


def _pg_drop(dbname: str) -> None:
    from psycopg import sql

    _pg_terminate(dbname)
    with _pg_conn("postgres") as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(dbname)))


def _dispose_engine() -> None:
    import app.db.database as dbmod

    if dbmod._engine is not None:
        dbmod._engine.dispose()
    dbmod._engine = None
    dbmod._SessionLocal = None


def _rebind(url: str) -> None:
    """Point this process, and any child it starts, at one file's database."""
    from app.db.database import init_engine
    from app.engine.slice_runner import clear_dag_cache
    from app.main import SIM_STORE, _sync_memory_aliases
    from app.services.optimizer_dispatch import _REMOTE_YELT_CACHE

    _dispose_engine()
    os.environ["ROARING_LION_DB_URL"] = url
    init_engine(url)
    clear_dag_cache()
    SIM_STORE._cache.clear()
    _REMOTE_YELT_CACHE.clear()
    _sync_memory_aliases()


def _capture_seed() -> None:
    """Keep the database the app seeded, before any test file writes to it."""
    global _SUITE_URL, _SEED_SQLITE
    if _SUITE_URL is not None:
        return
    import app.main  # noqa: F401  — seeds the session database on first import
    from app.db.database import get_database_url
    import app.db.database as dbmod

    _SUITE_URL = get_database_url()
    if _is_postgres(_SUITE_URL):
        from psycopg import sql
        from sqlalchemy.engine import make_url

        source = make_url(_SUITE_URL).database
        assert source
        _dispose_engine()
        _pg_drop(_PG_TEMPLATE)
        _pg_terminate(source)
        with _pg_conn("postgres") as conn:
            conn.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                    sql.Identifier(_PG_TEMPLATE),
                    sql.Identifier(source),
                )
            )
        return

    if dbmod._engine is not None:
        with dbmod._engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    sqlite_path = Path(_SUITE_URL.removeprefix("sqlite:///"))
    _SEED_SQLITE = Path(_tmp_dir) / "seed.db"
    shutil.copy2(sqlite_path, _SEED_SQLITE)


def _file_token(module_file: str) -> str:
    return hashlib.sha1(module_file.encode()).hexdigest()[:12]


def _activate_file_database(module_file: str) -> None:
    global _ACTIVE_PG_DB
    _capture_seed()
    token = _file_token(module_file)
    if _SEED_SQLITE is not None:
        dest = Path(_tmp_dir) / f"file_{token}.db"
        shutil.copy2(_SEED_SQLITE, dest)
        _rebind(f"sqlite:///{dest}")
        return

    from psycopg import sql
    from sqlalchemy.engine import make_url

    clone = f"rl_f_{token}"
    _dispose_engine()
    if _ACTIVE_PG_DB:
        _pg_drop(_ACTIVE_PG_DB)
    _pg_drop(clone)
    with _pg_conn("postgres") as conn:
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(clone),
                sql.Identifier(_PG_TEMPLATE),
            )
        )
    _ACTIVE_PG_DB = clone
    url = make_url(_SUITE_URL).set(database=clone)
    _rebind(url.render_as_string(hide_password=False))


def pytest_collection_finish(session: pytest.Session) -> None:
    # Snapshot the seed after imports and before the first test writes.
    if session.items:
        _capture_seed()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _SUITE_URL and _is_postgres(_SUITE_URL):
        _dispose_engine()
        if _ACTIVE_PG_DB:
            _pg_drop(_ACTIVE_PG_DB)
        _pg_drop(_PG_TEMPLATE)


@pytest.fixture(scope="module", autouse=True)
def _own_database_per_test_file(request: pytest.FixtureRequest):
    """Each test file starts from the seeded book, not from what an earlier file left."""
    _activate_file_database(str(request.path))
    yield


@pytest.fixture(autouse=True)
def _drain_background_note_refresh():
    """Drop-in returns before note refresh. Don't let that thread leak into the next test."""
    yield
    from app.services.intake_gate import wait_for_note_refresh

    wait_for_note_refresh(30)


@pytest.fixture(autouse=True)
def _sim_sets_keep_readable_parquet():
    """A catalogue row whose Parquet file is gone poisons every later book-wide route."""
    yield
    from app.db.database import get_session
    from app.db.models import SimSetRecord

    with get_session() as db:
        missing = [
            f"{row.sim_set_id} -> {row.parquet_path}"
            for row in db.query(SimSetRecord).all()
            if row.parquet_path and not Path(row.parquet_path).exists()
        ]
    assert not missing, "sim sets left pointing at missing parquet: " + ", ".join(missing)
