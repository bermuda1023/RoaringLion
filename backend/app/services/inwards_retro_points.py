"""Inwards retro layers for the Catastrophe XL chart.

Reads stored programme flags, layer terms, and unadjusted expected loss.
Does not run a YELT or any other loss simulation.
"""

from __future__ import annotations

import json

from pydantic import Field

from app.db.database import get_session
from app.db.models import ContractRecord, LayerPerilElFitRecord
from app.models.common import CamelModel
from app.models.enums import is_hedge_direction

# Draft, quoted, bound, and declined. Firm order and authorized sit with quoted.
# NTU, expired, and planned stays are left out.
INWARDS_RETRO_POINT_STATUSES = frozenset(
    {
        "SUBMISSION",
        "INDICATIVE",
        "QUOTED",
        "AUTHORIZED",
        "FIRM_ORDER",
        "BOUND",
        "BOUND_FOR_OPS",
        "DECLINED",
    }
)

_LIMIT_KEYS = {
    "OCC_XL": "occLimit",
    "AGG_XL": "aggLimit",
    "ILW_OPTION": "limit",
    "QUOTA_SHARE": "aggCap",
    "AGG_QUOTA_SHARE": "aggCap",
}


class InwardsRetroPoint(CamelModel):
    programme_id: str
    programme_name: str
    layer_id: str
    layer_name: str
    status: str
    unadjusted_lol_pct: float
    quoted_rol_pct: float


class InwardsRetroPoints(CamelModel):
    book_id: str
    points: list[InwardsRetroPoint] = Field(default_factory=list)


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _layer_name(params: dict, label: str, node_id: str) -> str:
    named = params.get("labelName") or params.get("label_name") or label or node_id
    text = str(named).strip()
    return text or node_id


def list_inwards_retro_points(book_id: str) -> InwardsRetroPoints:
    """Layers on inwards retro programmes that already have both stored rates.

    Loss on line is stored unadjusted expected loss at 100% divided by the
    layer limit. Rate on line is the stored deposit premium divided by that
    limit. A layer missing either figure is omitted. Nothing is filled in.
    """
    with get_session() as db:
        programmes = (
            db.query(ContractRecord)
            .filter(ContractRecord.is_inwards_retro.is_(True))
            .filter(ContractRecord.direction == "ASSUMED")
            .filter(ContractRecord.status.in_(INWARDS_RETRO_POINT_STATUSES))
            .all()
        )
        programme_ids = [row.programme_id for row in programmes if not is_hedge_direction(row.direction)]
        fits: list[LayerPerilElFitRecord] = []
        if programme_ids:
            fits = (
                db.query(LayerPerilElFitRecord)
                .filter(LayerPerilElFitRecord.programme_id.in_(programme_ids))
                .all()
            )
        by_programme = {row.programme_id: row for row in programmes}
        el_by_layer: dict[tuple[str, str], list[float]] = {}
        for fit in fits:
            if fit.programme_id not in by_programme:
                continue
            amount = _finite(fit.unadjusted_el_100_m)
            if amount is None:
                continue
            el_by_layer.setdefault((fit.programme_id, fit.layer_id), []).append(amount)

        points: list[InwardsRetroPoint] = []
        for programme_id in programme_ids:
            programme = by_programme[programme_id]
            try:
                graph = json.loads(programme.graph_json or "{}")
            except json.JSONDecodeError:
                continue
            nodes = graph.get("nodes") or []
            if not isinstance(nodes, list):
                continue
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                node_type = str(node.get("node_type") or node.get("nodeType") or "")
                limit_key = _LIMIT_KEYS.get(node_type)
                if not limit_key:
                    continue
                params = node.get("params") or {}
                if not isinstance(params, dict):
                    continue
                limit = _finite(params.get(limit_key))
                premium = _finite(params.get("depositPremium"))
                if limit is None or premium is None or limit <= 0 or premium <= 0:
                    continue
                node_id = str(node.get("node_id") or node.get("nodeId") or "")
                if not node_id:
                    continue
                amounts = el_by_layer.get((programme_id, node_id))
                if not amounts:
                    code = str(params.get("layerCode") or "").strip()
                    if code:
                        amounts = el_by_layer.get((programme_id, code))
                if not amounts:
                    continue
                expected = sum(amounts)
                if expected < 0:
                    continue
                points.append(
                    InwardsRetroPoint(
                        programme_id=programme_id,
                        programme_name=programme.programme_name,
                        layer_id=node_id,
                        layer_name=_layer_name(params, str(node.get("label") or ""), node_id),
                        status=programme.status,
                        unadjusted_lol_pct=round(expected / limit * 100.0, 4),
                        quoted_rol_pct=round(premium / limit * 100.0, 4),
                    )
                )
    points.sort(key=lambda row: (row.programme_name.lower(), row.layer_name.lower(), row.layer_id))
    return InwardsRetroPoints(book_id=book_id, points=points)
