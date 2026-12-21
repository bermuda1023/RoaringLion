"""Priced layer terms. A missing share, reinstatement count, or cession is an error.

An unfinished draft can still be saved. Pricing and binding call these helpers and
stop. Unlimited reinstatements are an explicit choice, not a missing number.
"""

from __future__ import annotations

from typing import Any


class MissingLayerTerm(ValueError):
    """A layer cannot be priced or bound until this term is entered."""


def _params(node_or_params: Any) -> dict:
    if isinstance(node_or_params, dict):
        return node_or_params
    raw = getattr(node_or_params, "params", None)
    return raw if isinstance(raw, dict) else {}


def _blank(raw: Any) -> bool:
    return raw is None or (isinstance(raw, str) and not raw.strip())


def _where(node: Any) -> str:
    label = str(getattr(node, "label", "") or getattr(node, "node_id", "") or "layer")
    return label


def _kind(node: Any) -> str:
    raw = getattr(node, "node_type", "")
    return raw.value if hasattr(raw, "value") else str(raw)


def placed_share_or_error(params: dict, *, where: str) -> float:
    raw = params.get("placedShare")
    if _blank(raw):
        raise MissingLayerTerm(
            f"{where}: placed share is missing. Enter the share before this layer can be priced or bound."
        )
    return float(raw)


def reinstatements_or_error(params: dict, *, where: str) -> float | None:
    """None means unlimited, and only when that choice is stored."""
    if params.get("reinstatementsUnlimited") is True:
        return None
    if "reinstatements" not in params or _blank(params.get("reinstatements")):
        raise MissingLayerTerm(
            f"{where}: reinstatements are missing. Enter a count, or mark the layer Unlimited."
        )
    return float(params["reinstatements"])


def cession_or_error(params: dict, *, where: str) -> float:
    raw = params.get("cessionShare")
    if _blank(raw):
        raise MissingLayerTerm(
            f"{where}: cession is missing. Enter the cession before this layer can be priced or bound."
        )
    return float(raw)


def require_priced_terms(node: Any) -> None:
    """Raise MissingLayerTerm when a financial layer is missing a term pricing must not invent."""
    kind = _kind(node)
    params = _params(node)
    where = _where(node)
    if kind == "CASCADING_TOWER":
        steps = params.get("layers") or []
        if not isinstance(steps, list) or not steps:
            raise MissingLayerTerm(f"{where}: the tower has no steps.")
        for index, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                raise MissingLayerTerm(f"{where} step {index}: the step is not a layer.")
            placed_share_or_error(step, where=f"{where} step {index}")
            reinstatements_or_error(step, where=f"{where} step {index}")
        return
    if kind in ("OCC_XL", "AGG_XL", "QUOTA_SHARE", "AGG_QUOTA_SHARE", "SURPLUS_SHARE", "ILW_OPTION"):
        placed_share_or_error(params, where=where)
    if kind == "OCC_XL":
        reinstatements_or_error(params, where=where)
    if kind in ("QUOTA_SHARE", "AGG_QUOTA_SHARE"):
        cession_or_error(params, where=where)


def priced_placed_share(node: Any) -> float:
    """The share sent to the kernel. Cascade steps are checked one by one."""
    require_priced_terms(node)
    params = _params(node)
    if _kind(node) == "CASCADING_TOWER":
        return placed_share_or_error(params["layers"][0], where=_where(node))
    return placed_share_or_error(params, where=_where(node))
