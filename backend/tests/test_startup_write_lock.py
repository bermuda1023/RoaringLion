"""Start-up must not lock itself out of its own SQLite file.

The clean-up of retired peril codes runs two deletes. SQLite takes the write lock for them also when
they match no row. That session stayed open, so when a stored deal still needed its layer status, the
next start-up step waited 30 seconds on its own process and the app did not start.
"""

from __future__ import annotations

import sqlite3

import pytest

from app.db.database import get_data_dir, get_database_url, get_session
from app.main import CONTRACT_STORE


def test_the_start_up_clean_up_gives_the_write_lock_back():
    if not get_database_url().startswith("sqlite"):
        pytest.skip("the lock is SQLite's")
    with get_session() as db:
        CONTRACT_STORE._migrate_legacy_cyber_records(db, "sim-synth-cat-v1-100k", allow_demo_upgrade=True)
        other = sqlite3.connect(get_data_dir() / "roaring_lion.db", timeout=0.2)
        try:
            other.execute("BEGIN IMMEDIATE")  # raises "database is locked" while the lock is held
            other.rollback()
        finally:
            other.close()
