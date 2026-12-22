"""Hermetic pytest fixture: isolate SQLite + Parquet state into a temporary directory per test session."""

from __future__ import annotations

import os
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
