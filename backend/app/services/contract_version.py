"""Optimistic concurrency for programme writes.

A save carries the version the client loaded. A stale or missing version is
refused so the later writer cannot silently overwrite the earlier one.
"""

from __future__ import annotations

STALE_SAVE_PREFIX = "This deal was saved from an outdated version"
MISSING_VERSION_MESSAGE = (
    "Save refused: expectedVersion is required so a newer save is not overwritten."
)


class StaleContractVersion(Exception):
    """The client saved from a version that is no longer current."""

    def __init__(self, programme_id: str, expected: int, current: int) -> None:
        self.programme_id = programme_id
        self.expected = expected
        self.current = current
        super().__init__(
            f"{STALE_SAVE_PREFIX}. Loaded version {expected}, current version {current}. "
            "Reload the latest deal before saving. Your unsaved edits are still on this screen."
        )


def require_expected_version(expected_version: int | None, *, required: bool) -> None:
    if required and expected_version is None:
        raise ValueError(MISSING_VERSION_MESSAGE)


def assert_expected_version(programme_id: str, current: int, expected_version: int | None, *, required: bool) -> None:
    require_expected_version(expected_version, required=required)
    if expected_version is None:
        return
    if int(current) != int(expected_version):
        raise StaleContractVersion(programme_id, int(expected_version), int(current))
