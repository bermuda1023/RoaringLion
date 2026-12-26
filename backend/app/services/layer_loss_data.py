"""Whether a layer has loss data to model.

A missing loss file is not a modelled zero. Evaluation prices a blank
simulation set from an empty loss table, so expected loss comes out 0 even
though the loss is unknown. This flag is computed from the loss input the
layer actually uses, and it clears once that input is attached.
"""

from __future__ import annotations

from types import SimpleNamespace

from app.db.database import get_session
from app.db.models import ContractRecord, SimSetRecord
from app.models.domain import GraphSpec
from app.models.enums import NodeType

DEFAULT_INDUSTRY_SIM_SET_ID = "ind-synth-cat-v1-100k"

NO_LOSS_DATA_WARNING = (
    "This layer has no loss data. Its expected loss is unknown and not zero."
)

_SOURCE_TYPES = {
    NodeType.LOSS_SOURCE,
    NodeType.INDUSTRY_INDEX_SOURCE,
    NodeType.PORTFOLIO_ROLLUP,
}


def sim_set_is_stored(sim_set_id: str) -> bool:
    sid = (sim_set_id or "").strip()
    if not sid:
        return False
    with get_session() as db:
        return db.get(SimSetRecord, sid) is not None


def programme_has_loss_file(sim_set_id: str) -> bool:
    """True when the programme's own simulation set is stored.

    A blank id does not inherit the house catalogue. A stored set with losses
    that never reach the layer is still loss data; the modelled result can be zero.
    """
    return sim_set_is_stored(sim_set_id)


def _upstream_sources(graph: GraphSpec, layer_id: str) -> list:
    nodes = {n.node_id: n for n in graph.nodes}
    incoming: dict[str, list[str]] = {n.node_id: [] for n in graph.nodes}
    for edge in graph.edges:
        if edge.target in incoming:
            incoming[edge.target].append(edge.source)
    seen: set[str] = set()
    stack = list(incoming.get(layer_id, []))
    sources = []
    while stack:
        node_id = stack.pop()
        if node_id in seen:
            continue
        seen.add(node_id)
        node = nodes.get(node_id)
        if node is None:
            continue
        if node.node_type in _SOURCE_TYPES:
            sources.append(node)
            continue
        stack.extend(incoming.get(node_id, []))
    return sources


def _industry_sim_id(node) -> str:
    custom = str(node.params.get("simSetId") or "").strip()
    return custom or DEFAULT_INDUSTRY_SIM_SET_ID


def _book_contracts() -> list:
    with get_session() as db:
        return [
            SimpleNamespace(programme_id=row.programme_id, sim_set_id=row.sim_set_id)
            for row in db.query(ContractRecord.programme_id, ContractRecord.sim_set_id).all()
        ]


def _snapshot_has_loss_file(contracts: list | None, *, exclude_programme_id: str) -> bool:
    rows = contracts if contracts is not None else _book_contracts()
    if not rows:
        return False
    for other in rows:
        programme_id = getattr(other, "programme_id", "") or ""
        if programme_id == exclude_programme_id:
            continue
        if programme_has_loss_file(getattr(other, "sim_set_id", "") or ""):
            return True
    return False


def layer_no_loss_data(
    graph: GraphSpec,
    layer_id: str,
    *,
    sim_set_id: str,
    programme_id: str = "",
    contracts: list | None = None,
) -> bool:
    """True when this layer has no loss input, so its expected loss is unknown.

    An unwired layer, and a layer fed by a loss source, use the programme loss
    file. An industry-index source uses the industry catalogue. A portfolio
    rollup uses other deals that themselves have a loss file.
    """
    sources = _upstream_sources(graph, layer_id)
    if not sources:
        return not programme_has_loss_file(sim_set_id)
    for source in sources:
        if source.node_type == NodeType.LOSS_SOURCE:
            raw_sel = (source.params or {}).get("selectedJobIds")
            if isinstance(raw_sel, list):
                if len(raw_sel) == 0:
                    continue
                cand_sids: list[str] = []
                raw_sids = (source.params or {}).get("selectedSimSetIds")
                if isinstance(raw_sids, list):
                    cand_sids.extend(str(s).strip() for s in raw_sids if str(s).strip())
                src_sid = str((source.params or {}).get("simSetId") or "").strip()
                if src_sid:
                    cand_sids.append(src_sid)
                if sim_set_id:
                    cand_sids.append(sim_set_id)
                if any(programme_has_loss_file(sid) for sid in cand_sids):
                    return False
                continue
            if programme_has_loss_file(sim_set_id):
                return False
        if source.node_type == NodeType.INDUSTRY_INDEX_SOURCE and sim_set_is_stored(_industry_sim_id(source)):
            return False
        if source.node_type == NodeType.PORTFOLIO_ROLLUP and _snapshot_has_loss_file(
            contracts, exclude_programme_id=programme_id
        ):
            return False
    return True


def no_loss_data_note(layer_ids: list[str]) -> str | None:
    if not layer_ids:
        return None
    named = ", ".join(layer_ids)
    return (
        f"Bound without loss data: {named}. "
        "Expected loss is unknown and not zero."
    )
