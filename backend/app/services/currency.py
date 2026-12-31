"""Currency rules in one place.

Three things live here and nowhere else:

1. The reporting currency for book-level totals (`REPORTING_CURRENCY`).
2. The id of the plan FX rate table every conversion uses (`FX_PLAN_PROFILE_ID`).
3. The checks that say whether a currency code can be used at all.

Rules the rest of the code follows:

- A programme is priced in its own currency. Its loss table is converted to that
  currency at the plan rate (see `app.engine.slice_runner`).
- Book totals (rollup, optimizer, deal analytics book lines, portfolio exports,
  hedge snapshots) are stated in the book currency. `book_currency` picks it: when
  every programme in the book shares one currency the book stays in that currency
  and nothing is converted. When the book holds more than one currency every
  programme is converted to `REPORTING_CURRENCY`.
- Every conversion states the rate and the rate table id. Use `fx_tag`.
- A currency that is not in the plan rate table cannot be converted. Callers get a
  `ValueError` (the API turns it into a 422). Nothing is added one-for-one.

The rate table itself stays in `app.engine.pricing_periods_fx`. It is imported
inside the functions because that module imports the DAG runner.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# The one reporting currency for book-level totals of a mixed-currency book.
REPORTING_CURRENCY = "USD"

# The one plan rate table. Client-set rates are a product decision that is not made yet.
FX_PLAN_PROFILE_ID = "FX-2027-PLAN"

# How a loss table came by its currency label.
CURRENCY_STATED = "STATED"    # read from the file, or typed in by the user
CURRENCY_ASSUMED = "ASSUMED"  # nothing said what it was, so a default was written


def normalise_currency(raw: Any) -> str:
    """Upper-case, trimmed currency code. Blank stays blank."""
    return str(raw or "").strip().upper()


def known_currencies(profile_id: str = FX_PLAN_PROFILE_ID) -> list[str]:
    """Currency codes the plan rate table can convert, in a stable order."""
    from app.engine.pricing_periods_fx import DEFAULT_FX_TABLES

    table = DEFAULT_FX_TABLES.get(profile_id)
    return sorted(table.rates_to_base) if table else []


def is_known_currency(raw: Any, profile_id: str = FX_PLAN_PROFILE_ID) -> bool:
    code = normalise_currency(raw)
    return bool(code) and code in known_currencies(profile_id)


def require_known_currency(raw: Any, *, what: str = "Currency") -> str:
    """Return the clean code, or raise `ValueError` that names the allowed codes.

    Used when a contract or a loss table is saved, so a blank or unknown code is
    refused at the door and not later in the middle of a calculation.
    """
    code = normalise_currency(raw)
    allowed = known_currencies()
    if not code:
        raise ValueError(f"{what} is blank. Use one of: {', '.join(allowed)}.")
    if code not in allowed:
        raise ValueError(
            f"{what} '{code}' is not in the FX rate table {FX_PLAN_PROFILE_ID}. "
            f"Use one of: {', '.join(allowed)}."
        )
    return code


def fx_rate(from_ccy: Any, to_ccy: Any, profile_id: str = FX_PLAN_PROFILE_ID) -> float:
    """Multiplier that turns an amount in `from_ccy` into `to_ccy` at the plan rate.

    Raises `ValueError` when either currency is not in the table.
    """
    from app.engine.pricing_periods_fx import fx_rate_between

    return fx_rate_between(normalise_currency(from_ccy) or "USD", normalise_currency(to_ccy) or "USD", profile_id=profile_id)


def fx_tag(from_ccy: Any, to_ccy: Any, rate: float) -> str:
    """Short record of one conversion, e.g. `USD->EUR@0.917431`."""
    return f"{normalise_currency(from_ccy)}->{normalise_currency(to_ccy)}@{float(rate):.6f}"


def book_currency(currencies: Iterable[Any], *, fallback: Any = None) -> str:
    """Currency that book-level totals are stated in.

    One currency in the book: the book stays in it. More than one: the reporting
    currency. An empty book uses `fallback`, then the reporting currency.
    """
    seen = {normalise_currency(c) for c in currencies}
    seen.discard("")
    if len(seen) == 1:
        return next(iter(seen))
    if not seen:
        return normalise_currency(fallback) or REPORTING_CURRENCY
    return REPORTING_CURRENCY


def programme_currency(programme: Any, fallback: Any = None) -> str:
    """Currency a programme is priced in. Blank falls back to `fallback`, then USD."""
    return normalise_currency(getattr(programme, "currency", None)) or normalise_currency(fallback) or "USD"


def book_fx_rates(programmes: Iterable[Any], target: Any) -> dict[str, float]:
    """`programme_id -> multiplier` into the book currency `target` at the plan rate.

    Raises `ValueError` naming the programme when its currency is not in the table,
    so one bad deal is reported by name and is never added one-for-one.
    """
    dst = normalise_currency(target) or REPORTING_CURRENCY
    out: dict[str, float] = {}
    for prog in programmes:
        src = programme_currency(prog, dst)
        if src == dst:
            out[prog.programme_id] = 1.0
            continue
        try:
            out[prog.programme_id] = fx_rate(src, dst)
        except ValueError as exc:
            name = getattr(prog, "programme_name", "") or prog.programme_id
            raise ValueError(
                f"Programme '{name}' ({prog.programme_id}) is in {src}, which cannot be converted to the "
                f"book currency {dst}: {exc}"
            ) from exc
    return out


def book_fx_record(programmes: Iterable[Any], target: Any) -> dict[str, Any]:
    """What a book-level result must say about currency: the currency, the table, the rates used."""
    progs = list(programmes)
    dst = normalise_currency(target) or REPORTING_CURRENCY
    rates = book_fx_rates(progs, dst)
    by_ccy: dict[str, float] = {}
    for prog in progs:
        src = programme_currency(prog, dst)
        if src != dst:
            by_ccy[src] = rates[prog.programme_id]
    return {
        "currency": dst,
        "fxProfile": FX_PLAN_PROFILE_ID,
        "ratesToBookCurrency": {src: round(rate, 9) for src, rate in sorted(by_ccy.items())},
    }


def book_fx_manifest_entries(programmes: Iterable[Any], target: Any) -> dict[str, str]:
    """Manifest `input_hashes` entries for a book-level run. Always states the currency and table."""
    record = book_fx_record(programmes, target)
    entries = {"book_currency": record["currency"], "fx_profile": record["fxProfile"]}
    for src, rate in record["ratesToBookCurrency"].items():
        entries[f"fx_conversion:{src}"] = fx_tag(src, record["currency"], rate)
    return entries


_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "AUD": "A$", "CAD": "C$", "NZD": "NZ$", "CHF": "CHF ", "BMD": "BD$"}


def money_prefix(currency: Any) -> str:
    """Text printed in front of an amount. USD keeps the dollar sign. Unknown codes print the code."""
    code = normalise_currency(currency) or "USD"
    return _SYMBOLS.get(code, f"{code} ")
