"""Run a platform calculation Ask Kraken already knows how to evaluate.

The three calculations are the ones the app already serves: the bound-book
portfolio rollup, one programme's layer calculation, and deal analytics (the
exceedance curve and marginal impact). Nothing here loads or maps a location
table, and a missing input is reported instead of a made-up figure.
"""

from __future__ import annotations

from typing import Any

from app.models.enums import ProgrammeStatus, ViewOfRisk
from app.services.contracts import ContractStore
from app.services.llm_router import _extract_json_dict

_PORTFOLIO_CAPITAL_DEFAULT = 160.0

# Names the platform already runs. layer_calc is the programme DAG evaluation.
_OPERATIONS = {
    "portfolio_rollup": "portfolio_rollup",
    "programme_dag": "programme_dag",
    "layer_calc": "programme_dag",
    "deal_analytics": "deal_analytics",
    "cat_ep": "deal_analytics",
}

_OMIT = {
    "epByRegion",
    "epByPeril",
    "epByRegionPeril",
    "ep_by_region",
    "ep_by_peril",
    "ep_by_region_peril",
    "manifest",
    "cdfCurve",
    "cdf_curve",
    "guidelines",
    "breadcrumb",
    "inputHashes",
    "outputHashes",
}


def calculation_request(parsed: dict[str, Any] | None) -> dict[str, Any] | None:
    """A calculation request is JSON naming one platform calculation and no prose answer."""
    if not isinstance(parsed, dict):
        return None
    if parsed.get("calculation") and not str(parsed.get("answer") or "").strip():
        return parsed
    answer = str(parsed.get("answer") or "").strip()
    inner = _extract_json_dict(answer)
    if not isinstance(inner, dict) or not inner.get("calculation"):
        return None
    if str(inner.get("answer") or "").strip():
        return None
    start = answer.find("{")
    end = answer.rfind("}")
    if start < 0 or end < start:
        return None
    if answer[:start].strip() or answer[end + 1 :].strip():
        return None
    return inner


def run_platform_calculation(
    store: ContractStore,
    request: dict[str, Any],
    *,
    open_programme_id: str | None = None,
) -> dict[str, Any]:
    """Run one existing calculation. Missing inputs come back without a figure."""
    raw_name = str(request.get("calculation") or "").strip()
    operation = _OPERATIONS.get(raw_name.lower().replace("-", "_").replace(" ", "_"))
    if operation is None:
        return {
            "calculation": raw_name or None,
            "missing": [
                "That is not a platform calculation. "
                "The platform can run portfolio_rollup, programme_dag, or deal_analytics."
            ],
        }
    try:
        if operation == "portfolio_rollup":
            return _portfolio_rollup(store, request)
        if operation == "programme_dag":
            return _programme_dag(store, request, open_programme_id)
        return _deal_analytics(store, request, open_programme_id)
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        text = str(detail).strip() or "The calculation failed before it produced a figure."
        return {"calculation": operation, "missing": [text]}


def _programme_id(request: dict[str, Any], open_programme_id: str | None) -> str:
    raw = request.get("programmeId", request.get("programme_id"))
    if raw is None or str(raw).strip().lower() in {"", "null", "none"}:
        return (open_programme_id or "").strip()
    return str(raw).strip()


def _view_name(request: dict[str, Any]) -> str | None:
    raw = request.get("view")
    if raw is None or str(raw).strip() == "":
        return ViewOfRisk.ADJUSTED.value
    text = str(raw).strip().upper()
    if text in {ViewOfRisk.ADJUSTED.value, ViewOfRisk.UNADJUSTED.value}:
        return text
    return None


def _portfolio_rollup(store: ContractStore, request: dict[str, Any]) -> dict[str, Any]:
    view_name = _view_name(request)
    if view_name is None:
        return {"calculation": "portfolio_rollup", "missing": ["view must be ADJUSTED or UNADJUSTED."]}
    bound = [row for row in store.list_contracts() if row.status == ProgrammeStatus.BOUND]
    if not bound:
        return {
            "calculation": "portfolio_rollup",
            "missing": ["No bound programme is stored, so there is no book to roll up."],
        }
    capital, capital_note = _capital(request)
    if capital is None:
        return {"calculation": "portfolio_rollup", "missing": [capital_note or "totalCapital is missing."]}
    from app.main import get_portfolio_rollup

    result = get_portfolio_rollup(
        view=ViewOfRisk(view_name),
        total_capital=capital,
        include_hedges=True,
    )
    body = _prune(result.model_dump(mode="json", by_alias=True))
    return {
        "calculation": "portfolio_rollup",
        "inputs": {
            "view": view_name,
            "totalCapital": capital,
            "totalCapitalSource": capital_note,
            "boundProgrammeCount": len(bound),
        },
        "result": body,
    }


def _capital(request: dict[str, Any]) -> tuple[float | None, str]:
    raw = request.get("totalCapital", request.get("total_capital"))
    if raw is None or str(raw).strip().lower() in {"", "null", "none"}:
        return _PORTFOLIO_CAPITAL_DEFAULT, "platform default used by the portfolio rollup"
    try:
        capital = float(raw)
    except (TypeError, ValueError):
        return None, "totalCapital is not a number."
    if capital <= 0:
        return None, "totalCapital must be greater than zero."
    return capital, "request"


def _programme_dag(
    store: ContractStore,
    request: dict[str, Any],
    open_programme_id: str | None,
) -> dict[str, Any]:
    view_name = _view_name(request)
    if view_name is None:
        return {"calculation": "programme_dag", "missing": ["view must be ADJUSTED or UNADJUSTED."]}
    programme_id = _programme_id(request, open_programme_id)
    if not programme_id:
        return {
            "calculation": "programme_dag",
            "missing": ["programmeId is missing. Name a programme from the book."],
        }
    contract = store.get_contract(programme_id)
    if contract is None:
        return {
            "calculation": "programme_dag",
            "missing": [f"No programme is stored for {programme_id}."],
        }
    from app.main import LINEAGE, _evaluate_contract

    response, _vectors, _yelt = _evaluate_contract(contract, LINEAGE, views=[ViewOfRisk(view_name)])
    return {
        "calculation": "programme_dag",
        "inputs": {"programmeId": programme_id, "view": view_name},
        "result": _prune(response.model_dump(mode="json", by_alias=True)),
    }


def _deal_analytics(
    store: ContractStore,
    request: dict[str, Any],
    open_programme_id: str | None,
) -> dict[str, Any]:
    programme_id = _programme_id(request, open_programme_id)
    if not programme_id:
        return {
            "calculation": "deal_analytics",
            "missing": ["programmeId is missing. Name a programme from the book."],
        }
    if store.get_contract(programme_id) is None:
        return {
            "calculation": "deal_analytics",
            "missing": [f"No programme is stored for {programme_id}."],
        }
    from app.main import get_deal_analytics

    response = get_deal_analytics(programme_id)
    return {
        "calculation": "deal_analytics",
        "inputs": {"programmeId": programme_id},
        "result": _prune(response.model_dump(mode="json", by_alias=True)),
    }


def _prune(value: Any) -> Any:
    if isinstance(value, dict):
        kept: dict[str, Any] = {}
        for key, item in value.items():
            if key in _OMIT or item is None:
                continue
            pruned = _prune(item)
            if pruned in ({}, []):
                continue
            kept[key] = pruned
        return kept
    if isinstance(value, list):
        return [_prune(item) for item in value]
    if isinstance(value, float):
        return round(value, 6)
    return value
