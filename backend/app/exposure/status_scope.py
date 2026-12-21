"""Exposure "All" means active deals.

Expired, declined, and NTU stay out of All. A request that names one of those
statuses still includes it.
"""

from __future__ import annotations

from app.models.enums import ProgrammeStatus

INACTIVE_EXPOSURE_STATUSES = frozenset({"EXPIRED", "DECLINED", "NTU"})
ACTIVE_SCOPE_LABEL = "All active deals. Expired, declined, and NTU are not included."


def active_exposure_statuses() -> set[str]:
    return {status.value for status in ProgrammeStatus if status.value not in INACTIVE_EXPOSURE_STATUSES}


def _tokens(raw: list[str] | str | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = raw.split(",")
    else:
        parts = list(raw)
    return [part.strip().upper() for part in parts if part and part.strip()]


def resolve_exposure_statuses(raw: list[str] | str | None) -> tuple[set[str], str]:
    """Return the statuses to keep, and whether the request asked for All.

    The scope is ``active`` when the request is omitted, blank, or All.
    The scope is ``selected`` when the request names statuses. Those names are
    kept, including expired, declined, and NTU.
    """
    tokens = [token for token in _tokens(raw) if token != "ALL"]
    if not tokens:
        return active_exposure_statuses(), "active"
    return set(tokens), "selected"
