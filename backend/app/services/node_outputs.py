"""Output-node services: Pricing Output contract links and YELT Output extraction/export."""

from __future__ import annotations

import io
from collections.abc import Callable

import numpy as np
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from app.engine.pricing_link import LAYER_NODE_TYPES, PricingLink, graph_uses_explicit_pricing_links
from app.engine.sim_generator import REGION_PERILS, YeltTable
from app.models.domain import GraphSpec
from app.models.enums import NodeType, is_hedge_direction
from app.models.phase1 import ContractFull, ContractLayer
from app.services.contracts import contract_layers
from app.services.lineage import canonical_hash
from app.services.our_share import _placed_share, layer_share
from app.services.spreadsheet_safety import csv_safe


def _participation_line(contract: ContractFull, layer: ContractLayer) -> float:
    """The line the price uses: the same share rule as the layer list and every rollup.

    One difference is kept: a quoted layer that has a signed line of its own and an estimated
    line is priced here, as on the canvas, at its signed line. `layer.signed_line` cannot tell:
    it is filled from the contract when the layer has none."""
    node = next((item for item in contract.graph.nodes if item.node_id == layer.node_id), None)
    if node is None:
        return layer.signed_line
    share, basis, _label = layer_share(contract, node)
    own = _placed_share(node)
    if share is None or (basis == "ESTIMATED_SIGNED" and own is not None and own > 1e-12):
        return layer.signed_line
    return float(share)


def _link_from_layer(source: str, contract: ContractFull, layer: ContractLayer, *, rolls_up: bool = False) -> PricingLink:
    return PricingLink(
        source=source,
        contract_id=contract.programme_id,
        contract_code=contract.profile.unique_code or contract.programme_id,
        contract_name=f"{contract.cedent_name} — {contract.programme_name}",
        direction=contract.direction.value,
        is_hedge=is_hedge_direction(contract.direction),
        layer_node_id=layer.node_id,
        layer_code=layer.layer_code,
        layer_label=layer.label,
        limit=layer.limit,
        attachment=layer.attachment,
        premium=layer.deposit_premium,
        written_line=layer.written_line,
        signed_line=_participation_line(contract, layer),
        brokerage_pct=layer.brokerage_pct,
        rolls_up=rolls_up,
        currency=contract.currency,
    )


def resolve_pricing_links(
    graph: GraphSpec,
    current: ContractFull | None,
    get_contract: Callable[[str], ContractFull | None],
) -> dict[str, PricingLink]:
    """Each Pricing Output always takes its loss stream from its feeder connection; its economics
    come from the 1:1 linked CMS contract layer (which rolls up), or else from its feeder layer on
    the canvas for exploratory pricing."""
    nodes_by_id = {n.node_id: n for n in graph.nodes}
    explicit = graph_uses_explicit_pricing_links(graph)
    links: dict[str, PricingLink] = {}
    for node in graph.nodes:
        if node.node_type != NodeType.PRICING_OUTPUT:
            continue
        contract_id = str(node.params.get("contractId") or "").strip()
        if contract_id:
            contract = current if current and current.programme_id == contract_id else get_contract(contract_id)
            if contract is None:
                continue
            layers = contract_layers(contract)
            if not layers:
                continue
            wanted = str(node.params.get("layerNodeId") or node.params.get("layerId") or "").strip()
            if not wanted:
                continue
            layer = next((l for l in layers if l.node_id == wanted), None)
            if layer is None:
                continue
            links[node.node_id] = _link_from_layer("LINKED", contract, layer, rolls_up=True)
            continue
        if current is None:
            continue
        upstream = [
            e.source for e in graph.edges
            if e.target == node.node_id and e.source in nodes_by_id and nodes_by_id[e.source].node_type in LAYER_NODE_TYPES
        ]
        if not upstream:
            continue
        layers = {l.node_id: l for l in contract_layers(current.model_copy(update={"graph": graph}))}
        if upstream[0] in layers:
            links[node.node_id] = _link_from_layer("UPSTREAM", current, layers[upstream[0]], rolls_up=not explicit)
    return links


def node_currency_is_guess(graph: GraphSpec, node_id: str, yelt: YeltTable) -> bool:
    """True when a node's losses come from a table that does not state its currency.

    Such a table is read as the programme's currency. That is a guess, and it stays one until
    an FX conversion node on the way states the currency.
    """
    from app.services.currency import is_stated_currency

    if is_stated_currency(yelt.currency):
        return False
    nodes = {n.node_id: n for n in graph.nodes}
    feeds: dict[str, list[str]] = {}
    for edge in graph.edges:
        feeds.setdefault(edge.target, []).append(edge.source)
    todo, seen = [node_id], set()
    while todo:
        nid = todo.pop()
        node = nodes.get(nid)
        if node is None or nid in seen:
            continue
        seen.add(nid)
        if node.node_type == NodeType.FX_CONVERSION:
            continue
        sources = feeds.get(nid, [])
        if not sources and node.node_type not in (NodeType.PORTFOLIO_ROLLUP, NodeType.INDUSTRY_INDEX_SOURCE):
            return True
        todo.extend(sources)
    return False


def node_yelt_table(
    yelt: YeltTable,
    events: np.ndarray,
    *,
    sim_set_id: str,
    name: str,
    lineage_key: dict,
    currency: str | None = None,
) -> YeltTable:
    """Event-level losses of a node as a canonical YELT (zero-loss rows dropped)."""
    mask = events > 0.0
    losses = np.ascontiguousarray(events[mask], dtype=np.float64)
    out_ccy = (currency or yelt.currency or "USD").strip().upper()
    return YeltTable(
        sim_set_id=sim_set_id,
        name=name,
        event_catalog_id=yelt.event_catalog_id,
        num_trials=yelt.num_trials,
        currency=out_ccy,
        trial_ids=np.ascontiguousarray(yelt.trial_ids[mask]),
        event_ids=np.ascontiguousarray(yelt.event_ids[mask]),
        day_of_year=np.ascontiguousarray(yelt.day_of_year[mask]),
        rp_ids=np.ascontiguousarray(yelt.rp_ids[mask]),
        losses=losses,
        content_hash=canonical_hash({**lineage_key, "currency": out_ccy, "events": int(len(losses)), "sum": round(float(losses.sum()), 6)}),
        region_peril_keys=list(yelt.region_peril_keys) if yelt.region_peril_keys is not None else None,
        peril_vendor_map=dict(yelt.peril_vendor_map) if yelt.peril_vendor_map is not None else None,
    )


def _region_peril_names(rp_ids: np.ndarray, keys: list[str] | None = None) -> list[str]:
    catalog = list(keys) if keys else list(REGION_PERILS)
    names = np.array(catalog + ["UNKNOWN"], dtype=object)
    return names[np.where((rp_ids >= 0) & (rp_ids < len(catalog)), rp_ids, len(catalog))].tolist()


def yelt_export_bytes(table: YeltTable, fmt: str) -> bytes:
    keys = list(getattr(table, "region_peril_keys", None) or REGION_PERILS)
    if fmt != "parquet":
        # Region-peril names come from uploaded files. In a CSV they must open as text, never as a formula.
        keys = [csv_safe(key) for key in keys]
    pa_table = pa.table({
        "trial_id": pa.array(table.trial_ids, type=pa.uint32()),
        "event_id": pa.array(table.event_ids, type=pa.uint64()),
        "day_of_year": pa.array(table.day_of_year, type=pa.uint16()),
        "region_peril": pa.array(_region_peril_names(table.rp_ids, keys), type=pa.string()),
        "loss_amount": pa.array(table.losses, type=pa.float64()),
    })
    buf = io.BytesIO()
    if fmt == "parquet":
        pq.write_table(pa_table, buf, compression="zstd")
    else:
        pacsv.write_csv(pa_table, buf)
    return buf.getvalue()


def yelt_summary(table: YeltTable, top_n: int = 8) -> dict:
    losses = table.losses
    n = table.num_trials
    annual = np.bincount(table.trial_ids.astype(np.int64) - 1, weights=losses, minlength=n) if len(losses) else np.zeros(n)
    order = np.argsort(losses)[::-1][:top_n]
    names = _region_peril_names(table.rp_ids[order], getattr(table, "region_peril_keys", None)) if len(order) else []
    return {
        "numTrials": n,
        "eventRows": int(len(losses)),
        "trialsWithLoss": int(np.count_nonzero(annual)),
        "aal": round(float(annual.mean()), 6) if n else 0.0,
        "sd": round(float(annual.std()), 6) if n else 0.0,
        "maxEvent": round(float(losses.max()), 6) if len(losses) else 0.0,
        "maxYear": round(float(annual.max()), 6) if n else 0.0,
        "currency": table.currency,
        "topEvents": [
            {
                "trialId": int(table.trial_ids[i]),
                "eventId": int(table.event_ids[i]),
                "dayOfYear": int(table.day_of_year[i]),
                "regionPeril": names[k],
                "loss": round(float(losses[i]), 6),
            }
            for k, i in enumerate(order)
        ],
    }
