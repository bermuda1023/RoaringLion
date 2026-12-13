"""Hermetic pytest fixture: isolate SQLite + Parquet state into a temporary directory per test session."""

from __future__ import annotations

import os
import tempfile

import pytest

_tmp_dir = tempfile.mkdtemp(prefix="roaring_lion_pytest_")
os.environ["ROARING_LION_DATA_DIR"] = _tmp_dir


@pytest.fixture(autouse=True)
def _drain_background_note_refresh():
    """Drop-in returns before note refresh. Don't let that thread leak into the next test."""
    yield
    from app.services.intake_gate import wait_for_note_refresh

    wait_for_note_refresh(30)
