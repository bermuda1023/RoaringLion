"""Layer-level bind rules.

A layer carries its own ProgrammeStatus on the graph node (`params.status`).
A layer can be bound only when that status is AUTHORIZED or FIRM_ORDER and a
Pricing Output on the same deal prices that same layer. Selected layers bind
together or not at all. Changing a deal's status never binds a layer.
"""

from __future__ import annotations

from app.models.domain import GraphSpec
from app.models.enums import NodeType, ProgrammeStatus

LAYER_TYPES = {
    NodeType.OCC_XL,
    NodeType.AGG_XL,
    NodeType.QUOTA_SHARE,
    NodeType.AGG_QUOTA_SHARE,
    NodeType.SURPLUS_SHARE,
    NodeType.CASCADING_TOWER,
    NodeType.ILW_OPTION,
}

BINDABLE_LAYER_STATUSES = frozenset({ProgrammeStatus.AUTHORIZED, ProgrammeStatus.FIRM_ORDER})
BOUND_LAYER_STATUSES = frozenset({ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS})
BOUND_DEAL_STATUSES = frozenset({ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS})

MOVE_TO_BINDABLE = "Move the layer to Authorized or Firm Order first."
STATUS_CHANGE_DOES_NOT_BIND = (
    "Changing a deal's status does not bind a layer. Choose the layers to bind, "
    "and move each chosen layer to Authorized or Firm Order first."
)
CREATE_BOUND_REFUSED = (
    "A new deal cannot start Bound. Create it unbound, move the layers to bind "
    "to Authorized or Firm Order, then bind those layers."
)
ACTOR_REQUIRED = "Enter the name of the person binding these layers."
LAYERS_REQUIRED = "Choose at least one layer to bind."
BOUND_LAYER_PRICING_LOCKED = (
    "A Bound layer must keep a Pricing Output that prices that same layer on this deal. "
    "Unbind the layer before removing or repointing its Pricing Output."
)


def _status_value(raw: object) -> ProgrammeStatus | None:
    if raw is None:
        return None
    text = str(raw).strip().upper()
    if not text:
        return None
    try:
        return ProgrammeStatus(text)
    except ValueError:
        return None


def deal_status_of(raw: object) -> ProgrammeStatus:
    if isinstance(raw, ProgrammeStatus):
        return raw
    parsed = _status_value(raw)
    return parsed or ProgrammeStatus.QUOTED


def layer_status(node_params: dict, deal_status: ProgrammeStatus | str) -> ProgrammeStatus:
    """Stored layer status, or the deal status when the layer has not been given one.

    A Bound deal does not imply a Bound layer. An unset layer on a Bound deal
    reads as Quoted until migration or an explicit layer status is written.
    """
    stored = _status_value(node_params.get("status"))
    if stored is not None:
        return stored
    deal = deal_status_of(deal_status)
    if deal in BOUND_DEAL_STATUSES:
        return ProgrammeStatus.QUOTED
    return deal


def is_bound_layer_status(status: ProgrammeStatus | str) -> bool:
    return deal_status_of(status) in BOUND_LAYER_STATUSES


_CLOSED_LAYER_STATUSES = frozenset({
    ProgrammeStatus.DECLINED,
    ProgrammeStatus.NTU,
    ProgrammeStatus.EXPIRED,
})


def layer_counts_in_bound_totals(deal_status: ProgrammeStatus | str, node_params: dict) -> bool:
    """Deal limit and premium count open layers, and only Bound layers once the deal is Bound.

    Declined, NTU, and Expired layers stay out of a deal that is still open.
    A deal that is itself Declined, NTU, or Expired keeps its layers. On a
    Bound or Bound-for-ops deal, a layer with a stored status counts only
    when that status is Bound.
    A missing status still counts: startup migration and a graph save write an
    explicit status, and a layer added on a bound deal is stored as Quoted.
    Before any layer is bound, every other layer counts.
    """
    stored = _status_value(node_params.get("status"))
    deal = deal_status_of(deal_status)
    if deal in BOUND_DEAL_STATUSES:
        if stored is None:
            return True
        return stored in BOUND_LAYER_STATUSES
    if deal not in _CLOSED_LAYER_STATUSES and stored in _CLOSED_LAYER_STATUSES:
        return False
    return True


def layer_nodes(graph: GraphSpec) -> list:
    return [n for n in graph.nodes if n.node_type in LAYER_TYPES]


def _pricing_ids(px) -> tuple[str, str]:
    cid = str(px.params.get("contractId") or "").strip()
    lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
    return cid, lid


def own_deal_pricing_output(programme_id: str, graph: GraphSpec, layer_id: str):
    """Pricing Output on this graph that is attached to this layer and prices it on this deal.

    An output that points at another deal or another year does not count.
    An output on another programme's graph does not count.
    """
    nodes_by_id = {n.node_id: n for n in graph.nodes}
    for px in graph.nodes:
        if px.node_type != NodeType.PRICING_OUTPUT:
            continue
        feeders = [
            nodes_by_id[e.source]
            for e in graph.edges
            if e.target == px.node_id and e.source in nodes_by_id
        ]
        if not any(src.node_id == layer_id for src in feeders):
            continue
        if px.params.get("unlinked") is True:
            continue
        cid, lid = _pricing_ids(px)
        if cid and cid != programme_id:
            continue
        if lid and lid != layer_id:
            continue
        if cid == programme_id and (not lid or lid == layer_id):
            return px
        if not cid and not lid:
            return px
        if not cid and lid == layer_id:
            return px
    return None


def layer_label(node) -> str:
    code = str(node.params.get("layerCode") or "").strip()
    return f"{code} ({node.label})" if code else (node.label or node.node_id)


def has_signed_line(node) -> bool:
    """A bound layer is held at its signed line only, so a layer at 0% would bind at nothing.
    On a tower every step needs one."""
    tranches = node.params.get("layers") if node.node_type == NodeType.CASCADING_TOWER else None
    lines = [t for t in tranches if isinstance(t, dict)] if isinstance(tranches, list) and tranches else [node.params]
    return all(float(line.get("placedShare") or 0.0) > 1e-9 for line in lines)


def _unsigned_as_zero(node):
    def stated(line: dict) -> dict:
        return {**line, "placedShare": 0.0} if line.get("placedShare") in (None, "") else line

    params = dict(node.params)
    if node.node_type != NodeType.CASCADING_TOWER:
        params = stated(params)
    elif isinstance(params.get("layers"), list):
        params["layers"] = [stated(t) if isinstance(t, dict) else t for t in params["layers"]]
    return node.model_copy(update={"params": params})


def bind_block_reason(
    programme_id: str,
    graph: GraphSpec,
    node,
    deal_status: ProgrammeStatus | str,
) -> str | None:
    status = layer_status(node.params, deal_status)
    name = layer_label(node)
    if status in BOUND_LAYER_STATUSES:
        return f"{name} is already Bound."
    if status not in BINDABLE_LAYER_STATUSES:
        return (
            f"{name} is {status.value}. {MOVE_TO_BINDABLE} "
            "Only Authorized or Firm Order layers can be bound."
        )
    from app.services.layer_terms import MissingLayerTerm, require_priced_terms

    try:
        # A line not signed yet is checked below, with a message that says what to enter.
        require_priced_terms(_unsigned_as_zero(node))
    except MissingLayerTerm as exc:
        return str(exc)
    px = own_deal_pricing_output(programme_id, graph, node.node_id)
    if px is None:
        foreign = _foreign_pricing_note(programme_id, graph, node.node_id)
        if foreign:
            return (
                f"{name} cannot be bound: {foreign} "
                "A Pricing Output must price this same layer on this same deal."
            )
        return (
            f"{name} cannot be bound: attach a Pricing Output that prices this same layer "
            "on this same deal."
        )
    if not has_signed_line(node):
        what = "a step of the tower has no signed line" if node.node_type == NodeType.CASCADING_TOWER else (
            "its signed line is 0%" if node.params.get("placedShare") not in (None, "") else "it is not signed yet, so its signed line is 0%"
        )
        return f"{name} cannot be bound: {what}. Enter the signed line first."
    return None


def _foreign_pricing_note(programme_id: str, graph: GraphSpec, layer_id: str) -> str | None:
    nodes_by_id = {n.node_id: n for n in graph.nodes}
    for px in graph.nodes:
        if px.node_type != NodeType.PRICING_OUTPUT:
            continue
        feeders = [e.source for e in graph.edges if e.target == px.node_id and e.source in nodes_by_id]
        if layer_id not in feeders:
            continue
        cid, lid = _pricing_ids(px)
        if cid and cid != programme_id:
            return f"its Pricing Output points at contract {cid}."
        if lid and lid != layer_id:
            return f"its Pricing Output prices layer {lid}."
        if px.params.get("unlinked") is True:
            return "its Pricing Output is unlinked."
    return None


def preview_layers(
    programme_id: str,
    graph: GraphSpec,
    deal_status: ProgrammeStatus | str,
    *,
    sim_set_id: str = "",
    contracts: list | None = None,
) -> list[dict]:
    from app.services.layer_loss_data import NO_LOSS_DATA_WARNING, layer_no_loss_data

    rows = []
    for node in layer_nodes(graph):
        status = layer_status(node.params, deal_status)
        reason = bind_block_reason(programme_id, graph, node, deal_status)
        px = own_deal_pricing_output(programme_id, graph, node.node_id)
        missing = layer_no_loss_data(
            graph,
            node.node_id,
            sim_set_id=sim_set_id,
            programme_id=programme_id,
            contracts=contracts,
        )
        rows.append(
            {
                "nodeId": node.node_id,
                "layerCode": str(node.params.get("layerCode") or "").strip(),
                "label": node.label,
                "status": status.value,
                "canBind": reason is None,
                "reason": reason,
                "pricingNodeId": px.node_id if px is not None else None,
                "noLossData": missing,
                "noLossDataWarning": NO_LOSS_DATA_WARNING if missing else None,
            }
        )
    return rows


def assert_selected_layers_can_bind(
    programme_id: str,
    graph: GraphSpec,
    deal_status: ProgrammeStatus | str,
    layer_ids: list[str],
) -> list:
    if not layer_ids:
        raise ValueError(LAYERS_REQUIRED)
    nodes = {n.node_id: n for n in layer_nodes(graph)}
    missing = [lid for lid in layer_ids if lid not in nodes]
    if missing:
        raise ValueError("Unknown layer(s) on this deal: " + ", ".join(missing))
    # Preserve caller order, drop duplicates.
    chosen = []
    seen: set[str] = set()
    for lid in layer_ids:
        if lid in seen:
            continue
        seen.add(lid)
        chosen.append(nodes[lid])
    reasons = []
    for node in chosen:
        reason = bind_block_reason(programme_id, graph, node, deal_status)
        if reason:
            reasons.append(reason)
    if reasons:
        raise ValueError("Cannot bind the selected layers. " + " ".join(reasons))
    return chosen


def stamp_layer_status(graph: GraphSpec, layer_ids: set[str], status: ProgrammeStatus) -> None:
    for node in graph.nodes:
        if node.node_id in layer_ids and node.node_type in LAYER_TYPES:
            node.params = {**node.params, "status": status.value}


def default_new_layer_status(deal_status: ProgrammeStatus | str) -> ProgrammeStatus:
    deal = deal_status_of(deal_status)
    if deal in BOUND_DEAL_STATUSES:
        return ProgrammeStatus.QUOTED
    return deal


def sync_unbound_layers_to_deal_status(
    graph: GraphSpec,
    *,
    previous_deal_status: ProgrammeStatus | str,
    next_deal_status: ProgrammeStatus | str,
) -> None:
    """When the deal moves among unbound statuses, layers that were following the deal follow it.

    Bound layers keep Bound. A layer with its own different status, such as Declined, keeps it.
    This never writes Bound onto a layer.
    """
    prev = deal_status_of(previous_deal_status)
    nxt = deal_status_of(next_deal_status)
    if nxt in BOUND_DEAL_STATUSES:
        return
    for node in layer_nodes(graph):
        current = layer_status(node.params, prev)
        if current in BOUND_LAYER_STATUSES:
            continue
        stored = _status_value(node.params.get("status"))
        if stored is None or stored == prev:
            node.params = {**node.params, "status": nxt.value}


def unbind_bound_layers(graph: GraphSpec, next_status: ProgrammeStatus) -> None:
    target = next_status if next_status not in BOUND_DEAL_STATUSES else ProgrammeStatus.QUOTED
    for node in layer_nodes(graph):
        if layer_status(node.params, ProgrammeStatus.BOUND) in BOUND_LAYER_STATUSES:
            node.params = {**node.params, "status": target.value}


def any_bound_layer(graph: GraphSpec, deal_status: ProgrammeStatus | str) -> bool:
    return any(is_bound_layer_status(layer_status(n.params, deal_status)) for n in layer_nodes(graph))


def migrate_bound_deal_layers(programme_id: str, graph: GraphSpec, deal_status: ProgrammeStatus | str) -> bool:
    """Stamp layer status on a deal that is already Bound. Idempotent.

    A layer becomes Bound only when a Pricing Output on this deal prices that same layer.
    Other layers become Quoted. Returns True when the graph changed.
    """
    deal = deal_status_of(deal_status)
    if deal not in BOUND_DEAL_STATUSES:
        changed = False
        for node in layer_nodes(graph):
            if _status_value(node.params.get("status")) is None:
                node.params = {**node.params, "status": deal.value}
                changed = True
        return changed
    changed = False
    bound_status = ProgrammeStatus.BOUND_FOR_OPS if deal == ProgrammeStatus.BOUND_FOR_OPS else ProgrammeStatus.BOUND
    held = {ProgrammeStatus.DECLINED, ProgrammeStatus.NTU, ProgrammeStatus.EXPIRED}
    for node in layer_nodes(graph):
        stored = _status_value(node.params.get("status"))
        if stored in BOUND_LAYER_STATUSES or stored in held:
            continue
        if own_deal_pricing_output(programme_id, graph, node.node_id) is not None:
            next_status = bound_status
        else:
            next_status = ProgrammeStatus.QUOTED
        if stored != next_status:
            node.params = {**node.params, "status": next_status.value}
            changed = True
    return changed


def preserve_layer_status(before: GraphSpec, after: GraphSpec) -> None:
    """A graph save that omits layer status keeps the status already stored."""
    previous = {
        n.node_id: n.params.get("status")
        for n in layer_nodes(before)
        if n.params.get("status")
    }
    for node in layer_nodes(after):
        if not node.params.get("status") and node.node_id in previous:
            node.params = {**node.params, "status": previous[node.node_id]}


def stamp_new_layer_status(before: GraphSpec, after: GraphSpec, deal_status: ProgrammeStatus | str) -> None:
    """A layer added on a graph save gets an explicit status. A Bound deal does not bind it."""
    previous = {n.node_id for n in layer_nodes(before)}
    for node in layer_nodes(after):
        if node.node_id in previous:
            continue
        if _status_value(node.params.get("status")) is None:
            node.params = {**node.params, "status": default_new_layer_status(deal_status).value}


def assert_graph_does_not_bind(before: GraphSpec, after: GraphSpec) -> None:
    """A graph save cannot mark a layer Bound. Bind is the only way onto the bound book."""
    previous = {n.node_id: _status_value(n.params.get("status")) for n in layer_nodes(before)}
    for node in layer_nodes(after):
        stored = _status_value(node.params.get("status"))
        if stored in BOUND_LAYER_STATUSES and previous.get(node.node_id) not in BOUND_LAYER_STATUSES:
            raise ValueError(
                f"{layer_label(node)} cannot be set to {stored.value} from a graph save. "
                "Use Bind and choose the layers to bind."
            )


def clear_bound_status_for_renewal(graph: GraphSpec) -> None:
    for node in layer_nodes(graph):
        node.params = {**node.params, "status": ProgrammeStatus.QUOTED.value}


def assert_bound_layers_stay_priced(programme_id: str, before: GraphSpec, after: GraphSpec, deal_status: ProgrammeStatus | str) -> None:
    before_nodes = {n.node_id: n for n in layer_nodes(before)}
    after_nodes = {n.node_id: n for n in layer_nodes(after)}
    for layer_id, node in before_nodes.items():
        if not is_bound_layer_status(layer_status(node.params, deal_status)):
            continue
        if layer_id not in after_nodes:
            raise ValueError(
                f"{layer_label(node)} is Bound and cannot be removed. Unbind the layer first."
            )
        if own_deal_pricing_output(programme_id, after, layer_id) is None:
            raise ValueError(f"{layer_label(node)}: {BOUND_LAYER_PRICING_LOCKED}")
        after_status = layer_status(after_nodes[layer_id].params, deal_status)
        if after_status not in BOUND_LAYER_STATUSES:
            raise ValueError(
                f"{layer_label(node)} is Bound. Unbind it from the deal before changing its status."
            )


def assert_layer_status_update(
    programme_id: str,
    graph: GraphSpec,
    node,
    deal_status: ProgrammeStatus | str,
    next_status: ProgrammeStatus,
) -> None:
    current = layer_status(node.params, deal_status)
    if next_status in BOUND_LAYER_STATUSES:
        raise ValueError(
            f"{layer_label(node)} cannot be set to {next_status.value} from a status edit. "
            "Use Bind and choose the layers to bind."
        )
    if current in BOUND_LAYER_STATUSES:
        raise ValueError(
            f"{layer_label(node)} is Bound. Unbind the deal before changing this layer's status."
        )
    if next_status not in ProgrammeStatus:
        raise ValueError(f"Unknown layer status {next_status}")
    # Pricing is checked at bind time. Status can move to Authorized or Firm Order first.
    _ = programme_id, graph
