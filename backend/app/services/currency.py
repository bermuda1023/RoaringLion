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

This module imports nothing from the engine, so models, services and the engine can
all use it. `app.engine.pricing_periods_fx` re-exports the table and the lookup.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.models.common import CamelModel

# The one reporting currency for book-level totals of a mixed-currency book.
REPORTING_CURRENCY = "USD"

# The one plan rate table. Client-set rates are a product decision that is not made yet.
FX_PLAN_PROFILE_ID = "FX-2027-PLAN"

# In-memory and stored label of a loss table whose currency nobody stated. It is the
# ISO 4217 code for "no currency". A table with this label is read as the programme's
# currency, is never converted, and puts a warning on the result.
CURRENCY_NOT_STATED = "XXX"


class CurrencyError(ValueError):
    """A currency problem the user can fix: an unknown code, a missing rate, mixed currencies.

    It is a `ValueError`, so every existing `except ValueError` still catches it. The API
    also turns any that escapes into a 422 with the message, so it is never a 500.
    """


class FxRateTable(CamelModel):
    profile_id: str
    as_of_date: str
    base_currency: str = "USD"
    rates_to_base: dict[str, float]  # e.g. EUR: 1.09, GBP: 1.27, JPY: 0.0067


DEFAULT_FX_TABLES: dict[str, FxRateTable] = {
    "FX-2027-PLAN": FxRateTable(
        profile_id="FX-2027-PLAN",
        as_of_date="2027-01-01",
        base_currency="USD",
        rates_to_base={
            "USD": 1.0,
            "EUR": 1.09,
            "GBP": 1.27,
            "JPY": 0.0067,
            "AUD": 0.66,
            "CAD": 0.73,
            "CHF": 1.13,
            "NZD": 0.60,
            "BMD": 1.0,
        },
    ),
}


def fx_rate_between(from_ccy: str, to_ccy: str, profile_id: str = "FX-2027-PLAN") -> float:
    """Return exact conversion multiplier from `from_ccy` into `to_ccy` using the named FX profile."""
    src = (from_ccy or "USD").strip().upper()
    dst = (to_ccy or "USD").strip().upper()
    if src == dst:
        return 1.0
    tbl = DEFAULT_FX_TABLES.get(profile_id)
    if not tbl:
        raise CurrencyError(f"Unknown FX profile: {profile_id}")
    if src not in tbl.rates_to_base or dst not in tbl.rates_to_base:
        raise CurrencyError(f"Currency pair {src}/{dst} missing from FX profile {profile_id}")
    return float(tbl.rates_to_base[src]) / float(tbl.rates_to_base[dst])


def normalise_currency(raw: Any) -> str:
    """Upper-case, trimmed currency code. Blank stays blank."""
    return str(raw or "").strip().upper()


def known_currencies(profile_id: str = FX_PLAN_PROFILE_ID) -> list[str]:
    """Currency codes the plan rate table can convert, in a stable order."""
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
        raise CurrencyError(f"{what} is blank. Use one of: {', '.join(allowed)}.")
    if code not in allowed:
        raise CurrencyError(
            f"{what} '{code[:40]}' is not in the FX rate table {FX_PLAN_PROFILE_ID}. "
            f"Use one of: {', '.join(allowed)}."
        )
    return code


def fx_rate(from_ccy: Any, to_ccy: Any, profile_id: str = FX_PLAN_PROFILE_ID) -> float:
    """Multiplier that turns an amount in `from_ccy` into `to_ccy` at the plan rate.

    Raises `ValueError` when either currency is not in the table.
    """
    return fx_rate_between(normalise_currency(from_ccy) or "USD", normalise_currency(to_ccy) or "USD", profile_id=profile_id)


def capital_in_currency(total_capital: float, target: Any) -> float:
    """Fund capital restated in the currency of the book it is measured against.

    Fund capital is always typed in the reporting currency. A book in one other currency
    stays in its own currency, so the capital is converted before the two are compared.
    """
    return float(total_capital) * fx_rate(REPORTING_CURRENCY, target)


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
            raise CurrencyError(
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


# ---------------------------------------------------------------------------
# Currency of an uploaded loss file
# ---------------------------------------------------------------------------

# Column names that hold a currency code, compared lower-case with spaces, dashes and underscores removed.
_CURRENCY_COLUMN_NAMES = frozenset({"currency", "ccy", "curr", "currencycode", "losscurrency", "lossccy", "cur"})


def _clean_header(name: Any) -> str:
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def find_currency_column(header: Iterable[Any]) -> str | None:
    """Name of the column that holds a currency code, or None."""
    for name in header:
        if _clean_header(name) in _CURRENCY_COLUMN_NAMES:
            return str(name)
    return None


def currency_from_values(values: Iterable[Any], *, what: str = "The loss file") -> str | None:
    """The one currency a currency column holds. None when the column is empty.

    More than one currency is refused: rows in different currencies cannot be added.
    An unknown code is refused too.
    """
    seen = {normalise_currency(v) for v in values}
    seen.discard("")
    seen.discard("NONE")
    seen.discard("NULL")
    seen.discard("NAN")
    if not seen:
        return None
    if len(seen) > 1:
        # A wrongly mapped column can hold thousands of values, so name only the first few.
        shown = ", ".join(value[:20] for value in sorted(seen)[:8])
        more = f" and {len(seen) - 8:,} more" if len(seen) > 8 else ""
        raise CurrencyError(
            f"{what} holds more than one currency ({shown}{more}). "
            "Split it by currency and upload each part on its own."
        )
    return require_known_currency(next(iter(seen)), what=f"{what} currency")


def currency_from_header(column_name: Any) -> str | None:
    """Currency named in a loss column header, e.g. `loss_eur` or `Loss (GBP m)`. None when there is none.

    The upload template's own unit headers (`loss_usd`, `loss_usd_m`, `mean_loss_usd_k` and the
    like) use "usd" as a unit word: whole amounts, thousands or millions. They are used for
    files in any currency, so they do not count as stating the currency.
    """
    from app.services.loss_catalogue import unit_from_header

    if unit_from_header(str(column_name or "")) is not None:
        return None
    token = ""
    tokens: list[str] = []
    for ch in str(column_name or ""):
        if ch.isalpha():
            token += ch
        else:
            if token:
                tokens.append(token)
            token = ""
    if token:
        tokens.append(token)
    allowed = set(known_currencies())
    found = {t.upper() for t in tokens if len(t) == 3 and t.upper() in allowed}
    return next(iter(found)) if len(found) == 1 else None


def resolve_loss_file_currency(
    stated: Any,
    file_currency: str | None,
    *,
    what: str = "The loss file",
) -> tuple[str, list[str]]:
    """Decide the currency label of an uploaded loss file. Returns `(label, warnings)`.

    Order: the currency the user typed on the upload, then the currency the file
    itself carries. When neither exists the label is `CURRENCY_NOT_STATED` and a
    warning says so. Nothing is stamped USD by default, because the label drives
    automatic conversion.
    """
    typed = normalise_currency(stated)
    if typed == CURRENCY_NOT_STATED:
        typed = ""
    if typed:
        typed = require_known_currency(typed, what="The currency typed on the upload")
        if file_currency and file_currency != typed:
            raise CurrencyError(
                f"{what} says its currency is {file_currency}, but {typed} was typed on the upload. "
                "Correct one of them."
            )
        return typed, []
    if file_currency:
        return file_currency, []
    return CURRENCY_NOT_STATED, [
        f"{what} does not state a currency. It will be read as the currency of each programme "
        "that uses it, with no conversion. State the currency on the upload if it is different."
    ]


def is_stated_currency(raw: Any) -> bool:
    code = normalise_currency(raw)
    return bool(code) and code != CURRENCY_NOT_STATED


def shown_currency(raw: Any, default: Any = "USD") -> str:
    """Currency to show for a loss table: its own, or `default` when it was never stated."""
    return normalise_currency(raw) if is_stated_currency(raw) else normalise_currency(default) or "USD"


# ---------------------------------------------------------------------------
# Book-level totals in one currency
# ---------------------------------------------------------------------------

def convert_rollup_entries(entries: Iterable[Any], currency_of: dict[str, str], target: Any) -> dict[tuple[str, str], float]:
    """Restate rollup layer entries in the book currency `target`, in place.

    `entries` are `RollupLayerEntry` objects (one contract layer each). `currency_of`
    maps a programme id to the currency that programme is priced in.

    Two rates can apply to one entry. Terms (limit, premium, attachment, RIP cap) are
    in the currency of the programme that owns the layer. Loss vectors come from the
    programme that models the layer, which a pricing link can make a different programme.
    Reinstatement amounts follow the model too, unless the link already restated them on
    the owner's premium (`rip_in_owner_currency`). Each part is converted from its own
    currency.

    Returns `(programme id, layer id) -> loss rate` for entries that were converted,
    so a caller can restate amounts it adds later (such as an experience blend).
    An entry already in the book currency is left untouched, bit for bit.
    """
    dst = normalise_currency(target) or REPORTING_CURRENCY
    converted: dict[tuple[str, str], float] = {}
    for entry in entries:
        owner_ccy = normalise_currency(currency_of.get(entry.programme_id)) or dst
        source_id = getattr(entry, "source_programme_id", "") or entry.programme_id
        model_ccy = normalise_currency(currency_of.get(source_id)) or owner_ccy
        if owner_ccy == dst and model_ccy == dst:
            continue
        try:
            term_rate = fx_rate(owner_ccy, dst)
            loss_rate = fx_rate(model_ccy, dst)
        except ValueError as exc:
            raise CurrencyError(
                f"Layer '{entry.layer_name}' of programme {entry.programme_id} cannot be converted to the "
                f"book currency {dst}: {exc}"
            ) from exc
        entry.owner_mix_rate = term_rate / loss_rate
        if abs(term_rate - 1.0) > 1e-15:
            entry.limit_1x = float(entry.limit_1x) * term_rate
            entry.prem_1x = float(entry.prem_1x) * term_rate
            entry.limit = float(entry.limit) * term_rate
            entry.premium = float(entry.premium) * term_rate
            if entry.attachment_1x_m is not None:
                entry.attachment_1x_m = float(entry.attachment_1x_m) * term_rate
            if entry.max_rip_1x is not None:
                entry.max_rip_1x = float(entry.max_rip_1x) * term_rate
        if abs(loss_rate - 1.0) > 1e-15:
            # New arrays: the originals can be shared with the programme's own result maps.
            entry.loss_vec = entry.loss_vec * loss_rate
            entry.loss_vec_1x = entry.loss_vec_1x * loss_rate
            entry.occ_vec_1x = entry.occ_vec_1x * loss_rate
            # Event streams are scaled by `event_scale` when they are added to the book.
            entry.event_scale = float(entry.event_scale) * loss_rate
            if entry.event_scale_1x is not None:
                entry.event_scale_1x = float(entry.event_scale_1x) * loss_rate
        rip_rate = term_rate if getattr(entry, "rip_in_owner_currency", False) else loss_rate
        if abs(rip_rate - 1.0) > 1e-15:
            entry.rip_vec = entry.rip_vec * rip_rate
            entry.rip_vec_1x = entry.rip_vec_1x * rip_rate
            entry.expected_rip = float(entry.expected_rip) * rip_rate
            entry.expected_rip_1x = float(entry.expected_rip_1x) * rip_rate
        converted[(entry.programme_id, entry.layer_id)] = loss_rate
    return converted
