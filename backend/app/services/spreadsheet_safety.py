"""Keep user text from running as a formula when an export is opened in a spreadsheet.

A cedent, layer or programme name such as ``=HYPERLINK(...)`` must reach Excel as
plain text. Numbers are never touched, so a real negative number stays a number.
"""

from __future__ import annotations

import csv
from typing import Any, Iterable

# Excel and LibreOffice read a cell starting with one of these as a formula.
# The full-width forms are accepted as formula starts in some locales.
_FORMULA_LEADS = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
_CONTROL_LEADS = ("\t", "\r", "\n")


def starts_like_formula(value: object) -> bool:
    """True for text a spreadsheet could evaluate. False for numbers, None and ordinary text."""
    if not isinstance(value, str) or not value:
        return False
    return value.startswith(_CONTROL_LEADS) or value.lstrip().startswith(_FORMULA_LEADS)


def csv_safe(value: Any) -> Any:
    """Prefix risky text with a single quote. Everything else is returned unchanged."""
    if starts_like_formula(value):
        return "'" + value
    return value


class SafeCsvWriter:
    """``csv.writer`` that neutralises formula-like text in every row it writes."""

    def __init__(self, fileobj: Any, **kwargs: Any) -> None:
        self._writer = csv.writer(fileobj, **kwargs)

    def writerow(self, row: Iterable[Any]) -> Any:
        return self._writer.writerow([csv_safe(v) for v in row])


def excel_text_cell(cell: Any) -> Any:
    """Store an openpyxl cell's text as a string, never as a formula. The text itself is unchanged."""
    if isinstance(cell.value, str):
        if cell.data_type != "s":
            cell.data_type = "s"
        if starts_like_formula(cell.value):
            # Excel keeps the cell as text even if the user edits it.
            cell.quotePrefix = True
    return cell
