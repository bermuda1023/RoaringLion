"""Which layers a portfolio constraint applies to, and which tail number it reads.

Peril and region codes are the ones already on the structuring filters and the
optimizer catalogue (`REGION_PERILS` in the synthetic loss set). Nothing here
invents a geography. An empty region is the whole peril. An empty peril is every
peril in the chosen region. Both empty, and no legacy region-peril key, is the
whole book.

The tail number is an existing VaR or TVaR of the trial vector the solver already
uses. AEP is that vector's full-year total. OEP is the largest event in each of
those same trials.
"""

from __future__ import annotations

from app.services.loss_files import split_region_peril


def clean_code(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def layer_in_scope(
    region_perils: list[str],
    *,
    peril: str | None = None,
    region: str | None = None,
    region_peril_key: str | None = None,
) -> bool:
    """True when a layer's region-peril keys meet the constraint scope."""
    peril_code = clean_code(peril)
    region_code = clean_code(region)
    legacy = clean_code(region_peril_key)
    if peril_code or region_code:
        for key in region_perils:
            parsed = split_region_peril(key)
            if parsed is None:
                continue
            reg, per = parsed
            if peril_code and per != peril_code:
                continue
            if region_code and reg != region_code:
                continue
            return True
        return False
    if legacy:
        return legacy in region_perils
    return True


def scope_is_whole_book(
    *,
    peril: str | None = None,
    region: str | None = None,
    region_peril_key: str | None = None,
) -> bool:
    return not clean_code(peril) and not clean_code(region) and not clean_code(region_peril_key)


def scope_phrase(
    *,
    peril: str | None = None,
    region: str | None = None,
    region_peril_key: str | None = None,
) -> str:
    """Short suffix for a constraint name. Empty when the scope is the whole book."""
    peril_code = clean_code(peril)
    region_code = clean_code(region)
    legacy = clean_code(region_peril_key)
    if peril_code and region_code:
        return f" [{region_code}-{peril_code}]"
    if peril_code:
        return f" [{peril_code}]"
    if region_code:
        return f" [{region_code}]"
    if legacy:
        return f" [{legacy}]"
    return ""


def tail_statistic(var_value: float, tvar_value: float, measure: str) -> float:
    """VaR is the quantile. TVaR is the mean of the tail beyond it. Same trials."""
    if measure == "VAR":
        return float(var_value)
    return float(tvar_value)
