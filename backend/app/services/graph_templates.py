"""Structuring Studio palette: blank-canvas nodes and CMS layer suggestions.

A CMS layer suggestion always carries exactly one Pricing Output. Dropping it
places that pair on the layer column, never in the blank-canvas scatter box,
and keeps the Pricing Output 1:1 with the contracted layer.

The placement rules are mirrored in `frontend/src/utils/cmsLayerSuggestion.ts`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field

from app.models.common import CamelModel
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec
from app.models.enums import NodeType, StructureType
from app.models.phase1 import ContractFull, ContractLayer
from app.services.contracts import _next_layer_code, _ordinal_name, contract_layers
from app.services.node_labels import smart_label
from app.services.our_share import contract_signed_line, layer_share, signed_line_only
from app.services.pricing_bind import ALREADY_BOUND

# Blank-canvas palette drops use this box (see StructuringStudio `addTemplateNode`).
# CMS layer suggestions must not be placed inside it.
BLANK_CANVAS_X = (420.0, 560.0)
BLANK_CANVAS_Y = (80.0, 260.0)
LAYER_COLUMN_X = 600.0
LAYER_ROW_GAP = 140.0
PRICING_OFFSET_X = 320.0
PRICING_OFFSET_Y = 0.0
SUGGESTED_FROM_PARAM = "suggestedFrom"

LAYER_NODE_TYPES = frozenset({
    "OCC_XL",
    "AGG_XL",
    "QUOTA_SHARE",
    "AGG_QUOTA_SHARE",
    "SURPLUS_SHARE",
    "CASCADING_TOWER",
    "ILW_OPTION",
})

# Cascading is a tower structure you build on the canvas. It is not a layer type,
# so a suggested or saved CMS layer is never stored as one.
_NOT_A_LAYER_TYPE = frozenset({"CASCADING", "CASCADING_TOWER"})

class GraphTemplateOffset(CamelModel):
    x: float = PRICING_OFFSET_X
    y: float = PRICING_OFFSET_Y


class GraphTemplatePricingOutput(CamelModel):
    """The single Pricing Output that belongs to a CMS layer suggestion."""

    node_type: Literal["PRICING_OUTPUT"] = "PRICING_OUTPUT"
    label: str = "Pricing"
    params: dict[str, Any] = Field(default_factory=dict)
    offset: GraphTemplateOffset = Field(default_factory=GraphTemplateOffset)


class GraphTemplate(CamelModel):
    template_id: str
    category: str
    source: Literal["CMS", "BLANK"]
    label: str
    node_type: str
    params: dict[str, Any] = Field(default_factory=dict)
    layer_code: str | None = None
    layer_node_id: str | None = None
    contract_id: str | None = None
    # EXISTING_LAYER reuses this programme's layer node. NEW_COPY drops a fresh
    # layer (prior-year or a programme that has no layer node yet). BLANK is the
    # unlinked palette and is never used for a CMS layer.
    placement: Literal["EXISTING_LAYER", "NEW_COPY", "BLANK"] = "BLANK"
    position: dict[str, float] | None = None
    pricing_output: GraphTemplatePricingOutput | None = None
    # True when this suggestion's pricing output is already bound, so it is not offered.
    pricing_bound: bool = False


@dataclass
class CmsLayerPlacement:
    graph: GraphSpec
    selected_node_id: str
    added_node_ids: list[str] = field(default_factory=list)
    added_edge_ids: list[str] = field(default_factory=list)
    layer_node_id: str = ""
    pricing_node_id: str = ""
    linked: bool = False
    changed: bool = False


def in_blank_canvas(position: dict[str, Any] | None) -> bool:
    if not position:
        return False
    x = float(position.get("x", 0))
    y = float(position.get("y", 0))
    return BLANK_CANVAS_X[0] <= x <= BLANK_CANVAS_X[1] and BLANK_CANVAS_Y[0] <= y <= BLANK_CANVAS_Y[1]


def _uuid_factory(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _link_key(params: dict[str, Any]) -> tuple[str, str] | None:
    cid = str(params.get("contractId") or "").strip()
    lid = str(params.get("layerNodeId") or params.get("layerId") or "").strip()
    return (cid, lid) if cid and lid else None


def _xy(position: dict[str, Any] | None, default_x: float = 0.0, default_y: float = 0.0) -> dict[str, float]:
    src = position or {}
    return {"x": float(src.get("x", default_x)), "y": float(src.get("y", default_y))}


def _used_ids(graph: GraphSpec) -> set[str]:
    return {n.node_id for n in graph.nodes} | {e.edge_id for e in graph.edges}


def _fresh_id(graph: GraphSpec, preferred: str, factory: Callable[[str], str], prefix: str) -> str:
    used = _used_ids(graph)
    if preferred and preferred not in used:
        return preferred
    nid = factory(prefix)
    while not nid or nid in used:
        nid = factory(prefix)
    return nid


def _layer_nodes(graph: GraphSpec) -> list[GraphNodeSpec]:
    return [n for n in graph.nodes if getattr(n.node_type, "value", n.node_type) in LAYER_NODE_TYPES]


def _column_x(graph: GraphSpec) -> float:
    layers = _layer_nodes(graph)
    if not layers:
        return LAYER_COLUMN_X
    return float(layers[0].position.get("x", LAYER_COLUMN_X))


def _next_row_y(graph: GraphSpec) -> float:
    layers = _layer_nodes(graph)
    if not layers:
        return 40.0
    return max(float(n.position.get("y", 0)) for n in layers) + LAYER_ROW_GAP


def beside(layer_pos: dict[str, Any], offset: tuple[float, float]) -> dict[str, float]:
    """Pricing-node position on the same row as the layer, outside the blank-canvas box."""
    pos = {"x": float(layer_pos.get("x", 0)) + offset[0], "y": float(layer_pos.get("y", 0)) + offset[1]}
    if in_blank_canvas(pos):
        pos = {"x": BLANK_CANVAS_X[1] + 40.0, "y": float(layer_pos.get("y", 0))}
        if in_blank_canvas(pos):
            pos = {"x": pos["x"], "y": BLANK_CANVAS_Y[1] + 40.0}
    return pos


def _layer_anchor(graph: GraphSpec, anchor: dict[str, Any] | None, offset: tuple[float, float]) -> dict[str, float]:
    """A new layer position on the structure column, not in the blank-canvas box."""
    pos = _xy(anchor, _column_x(graph), _next_row_y(graph)) if anchor else {"x": _column_x(graph), "y": _next_row_y(graph)}
    if in_blank_canvas(pos) or in_blank_canvas(beside(pos, offset)):
        pos = {"x": LAYER_COLUMN_X, "y": float(pos["y"])}
    if in_blank_canvas(pos) or in_blank_canvas(beside(pos, offset)):
        pos = {"x": LAYER_COLUMN_X, "y": BLANK_CANVAS_Y[1] + LAYER_ROW_GAP}
    return pos


def _contract_code(contract: ContractFull) -> str:
    return (contract.profile.unique_code or "").strip() or contract.programme_id


def _linked_label(contract: ContractFull, layer_code: str, layer_name: str) -> str:
    summary = " · ".join(part for part in (layer_code, layer_name) if part)
    return " · ".join(part for part in (_contract_code(contract), summary) if part)


def _pricing_output(contract: ContractFull, layer_code: str, layer_name: str, layer_node_id: str | None) -> GraphTemplatePricingOutput:
    params: dict[str, Any] = {
        "contractId": contract.programme_id,
        "labelName": "Pricing",
        "linkedLabel": _linked_label(contract, layer_code, layer_name),
    }
    if layer_node_id:
        params["layerNodeId"] = layer_node_id
        params["layerId"] = layer_node_id
    return GraphTemplatePricingOutput(params=params)


def _cms_layer_template(
    contract: ContractFull,
    layer: ContractLayer,
    node: GraphNodeSpec | None,
    *,
    template_id: str,
    category: str,
    placement: Literal["EXISTING_LAYER", "NEW_COPY"],
) -> GraphTemplate:
    params = dict(node.params) if node else {}
    params["layerCode"] = layer.layer_code
    return GraphTemplate(
        template_id=template_id,
        layer_code=layer.layer_code,
        layer_node_id=layer.node_id,
        contract_id=contract.programme_id,
        category=category,
        source="CMS",
        label=layer.label,
        node_type=layer.node_type,
        params=params,
        placement=placement,
        position=_xy(node.position) if node and placement == "EXISTING_LAYER" else None,
        pricing_output=_pricing_output(contract, layer.layer_code, layer.name or layer.label, layer.node_id),
    )


def _node_type_value(node: GraphNodeSpec | None) -> str:
    if node is None:
        return ""
    return str(getattr(node.node_type, "value", node.node_type))


def _is_cascading_tower(node: GraphNodeSpec | None, layer: ContractLayer) -> bool:
    return _node_type_value(node) == NodeType.CASCADING_TOWER.value or layer.node_type == NodeType.CASCADING_TOWER.value


def _tower_tranches(node: GraphNodeSpec | None) -> list[dict[str, Any]]:
    if node is None:
        return []
    raw = node.params.get("layers") or []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _blank_term(raw: Any) -> bool:
    """Blank the same way the tower reader does: None or a whitespace string."""
    return raw is None or (isinstance(raw, str) and raw.strip() == "")


def _copied_reinstatements(tranche: dict[str, Any]) -> Any:
    """Match the cascading tower's reinstatement read.

    A missing key prices as no reinstatement. A present blank prices as
    unlimited, and an occurrence layer prices that same blank as unlimited.
    """
    if "reinstatements" not in tranche:
        return 0.0
    raw = tranche["reinstatements"]
    if _blank_term(raw):
        return None
    return raw


def _copied_rip_rate(tranche: dict[str, Any]) -> Any:
    """A missing or blank ripRate prices at 0 on the tower."""
    raw = tranche.get("ripRate")
    if _blank_term(raw):
        return 0.0
    return raw


def _occurrence_params(
    tranche: dict[str, Any],
    *,
    layer_code: str,
    name: str,
    node: GraphNodeSpec | None,
    layer: ContractLayer,
) -> dict[str, Any]:
    """Occurrence terms for one tranche. The cascading tower stays a structure node."""
    parent = node.params if node is not None else {}
    params: dict[str, Any] = {
        "layerCode": layer_code,
        "labelName": name,
        "occLimit": tranche.get("occLimit", layer.limit),
        "occAttachment": tranche.get("occAttachment", layer.attachment),
        "occFranchise": 0.0 if tranche.get("occFranchise") in (None, "") else tranche.get("occFranchise", 0.0),
        "reinstatements": _copied_reinstatements(tranche),
        "ripRate": _copied_rip_rate(tranche),
        "depositPremium": 0.0 if tranche.get("depositPremium") in (None, "") else tranche.get("depositPremium", 0.0),
        "placedShare": tranche.get("placedShare", parent.get("placedShare", layer.signed_line)),
    }
    written = parent.get("writtenLine", layer.written_line)
    if written is not None:
        params["writtenLine"] = written
    brokerage = parent.get("brokeragePct", layer.brokerage_pct)
    if brokerage is not None:
        params["brokeragePct"] = brokerage
    rarc = parent.get("rarcPct", layer.rarc_pct)
    if rarc is not None:
        params["rarcPct"] = rarc
    return params


def cms_saved_layer(node_type: str, params: dict[str, Any], label: str) -> tuple[str, dict[str, Any], str]:
    """Persist a CMS suggestion as a real layer type.

    A cascading tower is only the blank-canvas structure used to assemble a
    Florida-style tower. Accepting a suggestion must not save that structure
    as the layer.
    """
    if node_type not in _NOT_A_LAYER_TYPE:
        return node_type, params, label
    saved = dict(params)
    raw_layers = saved.pop("layers", None) or []
    first = next((item for item in raw_layers if isinstance(item, dict)), None)
    if first is not None and saved.get("occLimit") in (None, ""):
        saved["occLimit"] = first.get("occLimit")
        saved["occAttachment"] = first.get("occAttachment")
        saved["occFranchise"] = 0.0 if first.get("occFranchise") in (None, "") else first.get("occFranchise", 0.0)
        if "reinstatements" in first:
            saved["reinstatements"] = first.get("reinstatements")
        if "ripRate" in first:
            saved["ripRate"] = first.get("ripRate")
        if first.get("depositPremium") not in (None, ""):
            saved["depositPremium"] = first.get("depositPremium")
        if first.get("placedShare") not in (None, ""):
            saved["placedShare"] = first.get("placedShare")
    stored_name = saved.get("labelName")
    if not isinstance(stored_name, str) or "cascad" in stored_name.lower():
        saved["labelName"] = "Cat XL"
    clean_label = "Cat XL" if "cascad" in (label or "").lower() else label
    return "OCC_XL", saved, smart_label("OCC_XL", saved, saved["labelName"] or clean_label)


def _cms_layer_suggestions(
    contract: ContractFull,
    layer: ContractLayer,
    node: GraphNodeSpec | None,
    taken_codes: set[str],
    *,
    template_id: str,
    category_for_code: Callable[[str], str],
    placement: Literal["EXISTING_LAYER", "NEW_COPY"],
) -> list[GraphTemplate]:
    """One suggestion per contracted layer. A cascading tower contributes its tranches as occurrence XL."""
    if not _is_cascading_tower(node, layer):
        return [_cms_layer_template(
            contract,
            layer,
            node,
            template_id=template_id,
            category=category_for_code(layer.layer_code),
            placement=placement,
        )]
    tranches = _tower_tranches(node)
    if not tranches:
        tranches = [{
            "occLimit": layer.limit if layer.limit is not None else contract.limit,
            "occAttachment": layer.attachment if layer.attachment is not None else contract.attachment,
            "occFranchise": 0.0,
            "reinstatements": layer.reinstatements if layer.reinstatements is not None else 1.0,
            "ripRate": layer.rip_rate if layer.rip_rate is not None else 1.0,
            "depositPremium": layer.deposit_premium,
            "placedShare": layer.signed_line,
        }]
    suggestions: list[GraphTemplate] = []
    for index, tranche in enumerate(tranches):
        code = _next_layer_code(taken_codes)
        taken_codes.add(code.lower())
        name = _ordinal_name(index + 1, "OCC_XL")
        params = _occurrence_params(tranche, layer_code=code, name=name, node=node, layer=layer)
        suggestions.append(GraphTemplate(
            template_id=f"{template_id}-occ-{index + 1}",
            layer_code=code,
            contract_id=contract.programme_id,
            category=category_for_code(code),
            source="CMS",
            label=smart_label("OCC_XL", params, name),
            node_type="OCC_XL",
            params=params,
            placement="NEW_COPY",
            pricing_output=_pricing_output(contract, code, name, None),
        ))
    return suggestions


def _fallback_layer_template(contract: ContractFull) -> GraphTemplate:
    # CASCADING is not a layer type. A programme with that structure and no
    # layer node yet still suggests an occurrence layer. The tower itself is
    # the blank-canvas node.
    struct_node = {
        StructureType.OCC_XL: "OCC_XL",
        StructureType.AGG_XL: "AGG_XL",
        StructureType.QUOTA_SHARE: "AGG_QUOTA_SHARE",
        StructureType.ILW: "ILW_OPTION",
    }.get(contract.structure, "OCC_XL")
    if struct_node == "AGG_XL":
        params: dict[str, Any] = {
            "layerCode": "L1",
            "aggLimit": contract.limit,
            "aggAttachment": contract.attachment,
            "perEventFranchise": 0.0,
            "perEventCap": None,
            "depositPremium": contract.deposit_premium,
            "placedShare": contract.signed_line,
        }
    elif struct_node == "AGG_QUOTA_SHARE":
        params = {
            "layerCode": "L1",
            # Here the cession carries our line: the one in use, as an unsigned deal is stored at 0.
            "cessionShare": layer_share(contract)[0],
            "eventCap": contract.limit,
            "aggCap": contract.limit,
            "depositPremium": contract.deposit_premium,
            "placedShare": 1.0,
        }
    elif struct_node == "ILW_OPTION":
        ilw_spec = contract.ilw_spec or {}
        params = {
            "layerCode": "L1",
            "limit": contract.limit,
            "trigger": contract.attachment,
            "triggerType": str(ilw_spec.get("triggerType") or ilw_spec.get("trigger_type") or "BINARY"),
            "depositPremium": contract.deposit_premium,
            "placedShare": contract.signed_line,
        }
    else:
        params = {
            "layerCode": "L1",
            "occLimit": contract.limit,
            "occAttachment": contract.attachment,
            "occFranchise": 0.0,
            "reinstatements": 1.0,
            "ripRate": 1.0,
            "depositPremium": contract.deposit_premium,
            "placedShare": contract.signed_line,
        }
    return GraphTemplate(
        template_id=f"cms-layer-{contract.programme_id}",
        layer_code="L1",
        contract_id=contract.programme_id,
        category="CMS Layer · L1",
        source="CMS",
        label=f"{contract.programme_name} ({contract.limit:g}m xs {contract.attachment:g}m)",
        node_type=struct_node,
        params=params,
        placement="NEW_COPY",
        pricing_output=_pricing_output(contract, "L1", contract.programme_name, None),
    )


def _blank_templates(contract: ContractFull | None = None) -> list[GraphTemplate]:
    # A new layer of an open deal starts on the deal's signed line, 0 when it is not signed yet.
    # Beside a signed layer a 0 with no estimate would count as 0, so there it keeps 100%.
    line = 1.0
    if contract is not None and not signed_line_only(contract):
        alone = not contract.signed_line or contract.estimated_signed_line is not None
        line = contract_signed_line(contract) or (0.0 if alone else 1.0)
    rows: list[tuple[str, str, str, str, dict[str, Any]]] = [
        ("blank-occ-xl", "Financial Terms", "Occurrence XL", "OCC_XL", {
            "occLimit": "", "occAttachment": "", "occFranchise": 0.0, "reinstatements": 0.0,
            "ripRate": 0.0, "placedShare": line,
        }),
        ("blank-agg-xl", "Financial Terms", "Aggregate XL", "AGG_XL", {
            "aggLimit": "", "aggAttachment": "", "perEventFranchise": 0.0, "perEventCap": "",
            "placedShare": line,
        }),
        ("blank-qs", "Financial Terms", "Quota Share", "AGG_QUOTA_SHARE", {
            "cessionShare": "", "eventCap": "", "aggCap": "", "placedShare": line,
        }),
        ("blank-surplus", "Financial Terms", "Surplus Share", "SURPLUS_SHARE", {
            "retentionLine": "", "numLines": "", "placedShare": line,
        }),
        ("blank-cascading", "Financial Terms", "Cascading Tower", "CASCADING_TOWER", {
            "occLimit": "", "placedShare": line, "layers": [],
        }),
        ("blank-ilw", "Financial Terms", "ILW Option", "ILW_OPTION", {
            "limit": 25.0, "trigger": 40.0, "triggerType": "BINARY", "placedShare": line,
        }),
        ("blank-src-industry", "Sources", "Industry Loss Run", "INDUSTRY_INDEX_SOURCE", {
            "simSetId": "ind-synth-cat-v1-100k", "sourceKind": "INDUSTRY_LOSS_RUN",
        }),
        ("blank-src-portfolio", "Sources", "UNL Portfolio Snapshot", "PORTFOLIO_ROLLUP", {
            "sourceKind": "UNL_PORTFOLIO_SNAPSHOT", "asOfDate": "2027-01-01",
        }),
        ("blank-flt-rp", "Filters", "Zone / Peril Filter", "REGION_PERIL_FILTER", {
            "zones": [], "perils": [], "regionPerils": [],
        }),
        ("blank-flt-order", "Filters", "Event Order Filter", "EVENT_ORDER_FILTER", {
            "minOrder": 2, "maxOrder": "", "minLossThreshold": 0.0,
        }),
        ("blank-combo", "Transforms", "Combination (+/- Inuring)", "COMBINATION", {}),
        # No rate to type: the node marks where its stream is converted, from the loss table's
        # currency to the programme's currency, at the plan rate. Put it before the layers.
        ("blank-fx", "Transforms", "FX Conversion (plan rate)", "FX_CONVERSION", {}),
        ("blank-out-pricing", "Outputs", "Pricing Output", "PRICING_OUTPUT", {}),
        ("blank-out-yelt", "Outputs", "YELT Output", "YELT_OUTPUT", {"view": "ADJUSTED"}),
    ]
    return [
        GraphTemplate(
            template_id=template_id,
            category=category,
            source="BLANK",
            label=label,
            node_type=node_type,
            params=params,
            placement="BLANK",
        )
        for template_id, category, label, node_type, params in rows
    ]


def build_graph_templates(
    contract: ContractFull | None,
    prior: ContractFull | None = None,
    bound_slots: set[tuple[str, str]] | None = None,
) -> list[GraphTemplate]:
    """Blank-canvas node types, plus one CMS suggestion per contracted layer.

    A prior-year copy stays available even when last year's CMS layer is already bound,
    because placing it creates an unlinked modelling layer rather than a second bind.
    """
    _ = bound_slots
    templates: list[GraphTemplate] = []
    if contract is not None:
        layers = contract_layers(contract)
        nodes_by_id = {n.node_id: n for n in contract.graph.nodes}
        if layers:
            taken_codes = {str(layer.layer_code or "").strip().lower() for layer in layers}
            taken_codes.discard("")
            for layer in layers:
                templates.extend(_cms_layer_suggestions(
                    contract,
                    layer,
                    nodes_by_id.get(layer.node_id),
                    taken_codes,
                    template_id=f"cms-layer-{contract.programme_id}-{layer.node_id}",
                    category_for_code=lambda code: f"CMS Layer · {code}",
                    placement="EXISTING_LAYER",
                ))
        else:
            templates.append(_fallback_layer_template(contract))
        if contract.region_perils:
            templates.append(GraphTemplate(
                template_id=f"cms-perils-{contract.programme_id}",
                category="Suggested from CMS",
                source="CMS",
                label=f"Programme Perils ({', '.join(contract.region_perils)})",
                node_type="REGION_PERIL_FILTER",
                params={"regionPerils": list(contract.region_perils)},
            ))
        if prior is not None:
            prior_layers = contract_layers(prior)
            prior_nodes = {n.node_id: n for n in prior.graph.nodes}
            prior_codes = {str(layer.layer_code or "").strip().lower() for layer in prior_layers}
            prior_codes.discard("")
            for layer in prior_layers:
                for suggestion in _cms_layer_suggestions(
                    prior,
                    layer,
                    prior_nodes.get(layer.node_id),
                    prior_codes,
                    template_id=f"cms-prior-{prior.programme_id}-{layer.node_id}",
                    category_for_code=lambda code, year=prior.treaty_year: f"Prior UY ({year}) · {code}",
                    placement="NEW_COPY",
                ):
                    # A prior-year copy is an unlinked modelling layer on this canvas.
                    # Pricing Output nodes are 1:1 with contracted layers and cannot be reused,
                    # so prior-year suggestions carry only the layer structure (no Pricing Output).
                    suggestion.pricing_output = None
                    templates.append(suggestion)
    templates.extend(_blank_templates(contract))
    return templates


def apply_cms_layer_suggestion(
    graph: GraphSpec,
    template: GraphTemplate,
    *,
    claimed_elsewhere: set[tuple[str, str]] | None = None,
    id_factory: Callable[[str], str] | None = None,
) -> CmsLayerPlacement:
    """Place a CMS layer suggestion with exactly one Pricing Output beside it.

    Assumptions, chosen so each CMS layer keeps a single Pricing Output:
    - A layer that already feeds a Pricing Output keeps that node. It is not
      duplicated and an unlinked feeder is not relinked, so a legacy tower does
      not flip into selective rollup merely by clicking a layer that is already paired.
    - When the layer has no Pricing Output, one is added on the same row. It
      takes the 1:1 CMS link when that `(contractId, layerNodeId)` slot is free.
    - If another programme already holds the link, placement is refused. A bound
      pricing output is not created again for another layer.
    - Prior-year suggestions (`NEW_COPY`) mint a new layer id and an unlinked
      Pricing Output. They do not bind last year's CMS layer. A second click
      selects the copy.
    """
    prior_year = str(template.template_id or "").startswith("cms-prior-")
    pricing = template.pricing_output
    suggested_type, _, _ = cms_saved_layer(template.node_type, dict(template.params), template.label)
    if (pricing is None and not prior_year) or template.source != "CMS" or suggested_type not in LAYER_NODE_TYPES:
        raise ValueError("Only a CMS layer suggestion with a pricing output can be placed on the canvas")

    g = graph.model_copy(deep=True)
    factory = id_factory or _uuid_factory
    offset = (float(pricing.offset.x), float(pricing.offset.y)) if pricing is not None else (PRICING_OFFSET_X, PRICING_OFFSET_Y)
    link_params = dict(pricing.params) if pricing is not None else {}
    contract_id = str(link_params.get("contractId") or template.contract_id or "").strip()
    contracted_layer_id = str(link_params.get("layerNodeId") or template.layer_node_id or "").strip()
    external = set(claimed_elsewhere or ())
    added_nodes: list[str] = []
    added_edges: list[str] = []

    def linked_node(cid: str, lid: str) -> GraphNodeSpec | None:
        if not cid or not lid:
            return None
        for node in g.nodes:
            if node.node_type == NodeType.PRICING_OUTPUT and _link_key(node.params) == (cid, lid):
                return node
        return None

    def slot_taken(cid: str, lid: str) -> bool:
        if not cid or not lid:
            return False
        return (cid, lid) in external or linked_node(cid, lid) is not None

    def fed_by(layer_id: str) -> GraphNodeSpec | None:
        targets = {e.target for e in g.edges if e.source == layer_id}
        for node in g.nodes:
            if node.node_id in targets and node.node_type == NodeType.PRICING_OUTPUT:
                return node
        return None

    def ensure_edge(source: str, target: str) -> None:
        if any(e.source == source and e.target == target for e in g.edges):
            return
        edge_id = _fresh_id(g, f"e-px-{target}", factory, "e")
        g.edges.append(GraphEdgeSpec(edge_id=edge_id, source=source, target=target, sign=1, weight=1.0))
        added_edges.append(edge_id)

    def add_pricing(layer_id: str, layer_pos: dict[str, Any], link_to: str | None) -> GraphNodeSpec:
        if contract_id and link_to and slot_taken(contract_id, link_to):
            raise ValueError(ALREADY_BOUND)
        use_link = bool(contract_id and link_to)
        if use_link:
            params = dict(link_params)
            params["contractId"] = contract_id
            params["layerNodeId"] = link_to
            params["layerId"] = link_to
            params.pop("unlinked", None)
            params.setdefault("labelName", "Pricing")
        else:
            params = {"labelName": "Pricing"}
        node_id = _fresh_id(g, f"px-{layer_id}", factory, "px")
        node = GraphNodeSpec(
            node_id=node_id,
            node_type=NodeType.PRICING_OUTPUT,
            label=smart_label("PRICING_OUTPUT", params, pricing.label or "Pricing"),
            params=params,
            position=beside(layer_pos, offset),
        )
        g.nodes.append(node)
        added_nodes.append(node_id)
        ensure_edge(layer_id, node_id)
        return node

    def add_layer(node_id: str, params: dict[str, Any], position: dict[str, float]) -> GraphNodeSpec:
        node_type, saved_params, saved_label = cms_saved_layer(template.node_type, params, template.label)
        node = GraphNodeSpec(
            node_id=node_id,
            node_type=NodeType(node_type),
            label=smart_label(node_type, saved_params, saved_label),
            params=saved_params,
            position=position,
        )
        g.nodes.append(node)
        added_nodes.append(node_id)
        return node

    def finish(layer_id: str, pricing_id: str) -> CmsLayerPlacement:
        px = next(n for n in g.nodes if n.node_id == pricing_id)
        return CmsLayerPlacement(
            graph=g,
            selected_node_id=pricing_id,
            added_node_ids=list(added_nodes),
            added_edge_ids=list(added_edges),
            layer_node_id=layer_id,
            pricing_node_id=pricing_id,
            linked=_link_key(px.params) is not None,
            changed=bool(added_nodes or added_edges),
        )

    if template.placement == "EXISTING_LAYER" and contracted_layer_id:
        layer = next((n for n in g.nodes if n.node_id == contracted_layer_id), None)
        if layer is not None and getattr(layer.node_type, "value", layer.node_type) in LAYER_NODE_TYPES:
            fed = fed_by(layer.node_id)
            if fed is not None:
                return finish(layer.node_id, fed.node_id)
            existing = linked_node(contract_id, contracted_layer_id)
            if existing is not None:
                ensure_edge(layer.node_id, existing.node_id)
                return finish(layer.node_id, existing.node_id)
            created = add_pricing(layer.node_id, layer.position, contracted_layer_id)
            return finish(layer.node_id, created.node_id)

        existing = linked_node(contract_id, contracted_layer_id)
        if existing is not None:
            left_of_pricing = {
                "x": float(existing.position.get("x", 0)) - offset[0],
                "y": float(existing.position.get("y", 0)) - offset[1],
            }
            # Keep the restored layer with its pricing node, and pull the pair out of the blank box.
            if in_blank_canvas(existing.position) or in_blank_canvas(left_of_pricing):
                layer_pos = _layer_anchor(g, None, offset)
                existing.position = beside(layer_pos, offset)
            else:
                layer_pos = left_of_pricing
            restored_id = contracted_layer_id if contracted_layer_id not in _used_ids(g) else _fresh_id(g, "", factory, "lyr")
            restored = add_layer(restored_id, dict(template.params), layer_pos)
            ensure_edge(restored.node_id, existing.node_id)
            return finish(restored.node_id, existing.node_id)

        layer_pos = _layer_anchor(g, template.position, offset)
        restored = add_layer(_fresh_id(g, contracted_layer_id, factory, "lyr"), dict(template.params), layer_pos)
        created = add_pricing(restored.node_id, restored.position, contracted_layer_id)
        return finish(restored.node_id, created.node_id)

    existing_copy = next(
        (
            n for n in g.nodes
            if str(n.params.get(SUGGESTED_FROM_PARAM) or "") == template.template_id
            and getattr(n.node_type, "value", n.node_type) in LAYER_NODE_TYPES
        ),
        None,
    )
    if existing_copy is not None:
        if prior_year:
            return CmsLayerPlacement(
                graph=g,
                selected_node_id=existing_copy.node_id,
                added_node_ids=[],
                added_edge_ids=[],
                layer_node_id=existing_copy.node_id,
                pricing_node_id="",
                linked=False,
                changed=False,
            )
        fed = fed_by(existing_copy.node_id)
        if fed is not None:
            return finish(existing_copy.node_id, fed.node_id)
        created = add_pricing(
            existing_copy.node_id,
            existing_copy.position,
            contracted_layer_id or existing_copy.node_id,
        )
        return finish(existing_copy.node_id, created.node_id)

    layer_pos = _layer_anchor(g, None, offset)
    params = dict(template.params)
    params[SUGGESTED_FROM_PARAM] = template.template_id
    params["layerCode"] = _assign_layer_code(g, str(params.get("layerCode") or template.layer_code or ""))
    copy = add_layer(_fresh_id(g, "", factory, "lyr"), params, layer_pos)
    if prior_year:
        # Prior-year copies are structure-only modelling layers; Pricing Output
        # nodes are strictly 1:1 with contracted layers and are never attached here.
        return CmsLayerPlacement(
            graph=g,
            selected_node_id=copy.node_id,
            added_node_ids=list(added_nodes),
            added_edge_ids=list(added_edges),
            layer_node_id=copy.node_id,
            pricing_node_id="",
            linked=False,
            changed=True,
        )
    created = add_pricing(
        copy.node_id,
        copy.position,
        contracted_layer_id or copy.node_id,
    )
    return finish(copy.node_id, created.node_id)


def _assign_layer_code(graph: GraphSpec, candidate: str) -> str:
    used = {str(n.params.get("layerCode") or "").strip().lower() for n in _layer_nodes(graph)}
    used.discard("")
    code = candidate.strip()
    if code and code.lower() not in used:
        return code
    return _next_layer_code(used)
