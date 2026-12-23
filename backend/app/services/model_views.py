"""AIR and RMS model views on a programme. Uplift stays UNADJUSTED / ADJUSTED."""

from __future__ import annotations

import json
from typing import Any

from app.db.models import ContractRecord, SimSetRecord
from app.models.domain import GraphSpec, ModelView
from app.models.enums import ModelVendor, NodeType


def parse_model_views(raw: str | None) -> list[ModelView]:
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, list):
        return []
    out: list[ModelView] = []
    for item in payload:
        try:
            out.append(ModelView.model_validate(item))
        except Exception:
            continue
    return out


def dump_model_views(views: list[ModelView]) -> str:
    return json.dumps([view.model_dump(mode="json", by_alias=True) for view in views])


def vendor_from_sim(rec: SimSetRecord | None) -> ModelVendor | None:
    if rec is None:
        return None
    files = []
    try:
        files = json.loads(rec.loss_files_json or "[]")
    except json.JSONDecodeError:
        files = []
    for item in files:
        vendor = str((item or {}).get("vendor") or "").strip().upper()
        if vendor in {ModelVendor.RMS.value, ModelVendor.AIR.value}:
            return ModelVendor(vendor)
    name = f"{rec.name} {rec.event_catalog_id}".upper()
    if "AIR" in name and "RMS" not in name:
        return ModelVendor.AIR
    if "RMS" in name:
        return ModelVendor.RMS
    return None


def view_from_sim(rec: SimSetRecord, vendor: ModelVendor) -> ModelView:
    book = (getattr(rec, "book_sim_set_id", None) or "").strip() or rec.sim_set_id
    region_perils = []
    try:
        region_perils = [str(x) for x in json.loads(rec.region_perils_json or "[]")]
    except json.JSONDecodeError:
        region_perils = []
    return ModelView(
        vendor=vendor,
        native_sim_set_id=rec.sim_set_id,
        book_sim_set_id=book,
        region_perils=region_perils,
        source_format=rec.source_format or "YELT",
    )


def upsert_view(views: list[ModelView], incoming: ModelView) -> list[ModelView]:
    kept = [view for view in views if view.vendor != incoming.vendor]
    kept.append(incoming)
    kept.sort(key=lambda view: view.vendor.value)
    return kept


def native_id_for_vendor(views: list[ModelView], vendor: str | ModelVendor | None) -> str | None:
    if vendor is None:
        return None
    key = vendor.value if isinstance(vendor, ModelVendor) else str(vendor).strip().upper()
    for view in views:
        if view.vendor.value == key:
            return view.native_sim_set_id
    return None


def graph_model_vendors(graph: GraphSpec) -> list[str]:
    found: list[str] = []
    for node in graph.nodes:
        if node.node_type not in (NodeType.PRICING_OUTPUT, NodeType.REGION_PERIL_FILTER):
            continue
        vendor = str(node.params.get("modelVendor") or "").strip().upper()
        if vendor in {ModelVendor.RMS.value, ModelVendor.AIR.value} and vendor not in found:
            found.append(vendor)
    return found


def override_node_ids(graph: GraphSpec, vendor: str) -> set[str]:
    """Nodes priced on this vendor: the override node and everything downstream of it."""
    key = str(vendor or "").strip().upper()
    seeds = {
        node.node_id
        for node in graph.nodes
        if node.node_type in (NodeType.PRICING_OUTPUT, NodeType.REGION_PERIL_FILTER)
        and str(node.params.get("modelVendor") or "").strip().upper() == key
    }
    if not seeds:
        return set()
    children: dict[str, list[str]] = {}
    for edge in graph.edges:
        children.setdefault(edge.source, []).append(edge.target)
    found = set(seeds)
    stack = list(seeds)
    while stack:
        current = stack.pop()
        for nxt in children.get(current, []):
            if nxt not in found:
                found.add(nxt)
                stack.append(nxt)
    return found


def apply_active_view(rec: ContractRecord, vendor: ModelVendor) -> None:
    views = parse_model_views(getattr(rec, "model_views_json", "[]"))
    native = native_id_for_vendor(views, vendor)
    if not native:
        raise ValueError(f"No {vendor.value} model view is stored on this programme.")
    rec.active_model_view = vendor.value
    rec.sim_set_id = native


def sync_view_from_sim_set(rec: ContractRecord, sim: SimSetRecord | None, *, activate: bool = False) -> None:
    vendor = vendor_from_sim(sim)
    if sim is None or vendor is None:
        return
    views = parse_model_views(getattr(rec, "model_views_json", "[]"))
    views = upsert_view(views, view_from_sim(sim, vendor))
    rec.model_views_json = dump_model_views(views)
    if activate or not (getattr(rec, "active_model_view", None) or "").strip():
        rec.active_model_view = vendor.value
    if (rec.active_model_view or "") == vendor.value:
        rec.sim_set_id = sim.sim_set_id
