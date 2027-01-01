"""Region and peril of each uploaded loss file, carried onto the loss source.

A cat-model loss file (RMS, Verisk, KCC, or a direct ELT/YELT upload) is one region
and one peril when the upload says so. A file that does not declare them contributes
one entry for each region-peril key actually present in the file. The zone/peril
filter may only offer what those files contain.
"""

from __future__ import annotations

import json
from contextvars import ContextVar, Token
from typing import Any

from app.models.domain import GraphSpec
from app.models.enums import NodeType

# A Modal worker has no copy of the API database. Dispatch binds the sim-set
# loss files for the duration of the job so a zone/peril filter uses the same
# pairs the in-process path reads. None means "ask the database".
_sim_loss_files: ContextVar[dict[str, list[dict[str, Any]]] | None] = ContextVar(
    "roaring_lion_sim_loss_files",
    default=None,
)


class RegionFilterError(ValueError):
    """A zone/peril filter that keeps nothing of a deal's loss table.

    It is a `ValueError`, so every existing `except ValueError` still catches it. The API
    turns any that escapes into a 422 with the message (like `CurrencyError`), never a 500.
    The message names every deal, layer and filter at fault, so they can be fixed in one go.
    """


def split_region_peril(key: str) -> tuple[str, str] | None:
    text = str(key or "").strip()
    if not text or text == "ALL" or "-" not in text:
        return None
    region, peril = text.rsplit("-", 1)
    if not region or not peril:
        return None
    return region, peril


def is_all_code(code: Any) -> bool:
    """True for the code that means "every one", in any letter case."""
    return str(code or "").strip().upper() == "ALL"


def loss_file(
    *,
    sim_set_id: str,
    name: str,
    region: str,
    peril: str,
    vendor: str | None = None,
) -> dict[str, Any]:
    region_peril = f"{region}-{peril}"
    return {
        "fileId": f"{sim_set_id}:{region_peril}",
        "simSetId": sim_set_id,
        "name": name,
        "region": region,
        "peril": peril,
        "regionPeril": region_peril,
        "vendor": vendor or None,
    }


def files_from_keys(
    keys: list[str],
    *,
    sim_set_id: str,
    name: str,
    vendor: str | None = None,
) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in keys:
        parts = split_region_peril(str(key))
        if parts is None:
            continue
        region_peril = f"{parts[0]}-{parts[1]}"
        if region_peril in seen:
            continue
        seen.add(region_peril)
        files.append(loss_file(sim_set_id=sim_set_id, name=name, region=parts[0], peril=parts[1], vendor=vendor))
    return files


def files_from_stored(
    loss_files_json: str | None,
    region_perils: list[str],
    *,
    sim_set_id: str,
    name: str,
) -> list[dict[str, Any]]:
    """Prefer the stored per-file records. Older sim sets only have a flat key list."""
    try:
        stored = json.loads(loss_files_json or "[]")
    except json.JSONDecodeError:
        stored = []
    if isinstance(stored, list) and any(isinstance(item, dict) and item.get("region") and item.get("peril") for item in stored):
        return [item for item in stored if isinstance(item, dict)]
    return files_from_keys(region_perils, sim_set_id=sim_set_id, name=name)


def _explicit_files(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and item.get("region") and item.get("peril")]


def files_for_loss_source(
    params: dict[str, Any],
    sim_files: dict[str, list[dict[str, Any]]],
    programme_sim_set_id: str,
    *,
    node_type: NodeType | None = None,
) -> list[dict[str, Any]]:
    """Files attached to a loss source. An explicit ``lossFiles`` list wins.

    When ``selectedJobIds`` is present on the node, only the explicitly selected
    sim sets (``selectedSimSetIds`` / ``simSetId``) supply files — an empty
    selection returns no files instead of falling back to the programme sim set.
    """
    explicit = _explicit_files(params.get("lossFiles"))
    if explicit:
        return explicit
    raw_sel = params.get("selectedJobIds")
    if isinstance(raw_sel, list):
        if len(raw_sel) == 0:
            return []
        raw_sids = params.get("selectedSimSetIds")
        sim_ids: list[str] = []
        if isinstance(raw_sids, list):
            sim_ids = [str(s).strip() for s in raw_sids if str(s).strip()]
        if not sim_ids:
            if (
                (node_type is None or node_type == NodeType.LOSS_SOURCE)
                and str(programme_sim_set_id or "").startswith("sim-vmerge-")
                and programme_sim_set_id in sim_files
            ):
                return list(sim_files.get(programme_sim_set_id) or [])
            single = str(params.get("simSetId") or "").strip()
            if single:
                sim_ids = [single]
        if not sim_ids:
            return []
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for sid in sim_ids:
            for item in sim_files.get(sid) or []:
                rp = str(item.get("regionPeril") or f"{item.get('region')}-{item.get('peril')}")
                if rp not in seen:
                    seen.add(rp)
                    merged.append(item)
        if not merged and (
            (node_type is None or node_type == NodeType.LOSS_SOURCE)
            and str(programme_sim_set_id or "").startswith("sim-vmerge-")
            and programme_sim_set_id in sim_files
        ):
            return list(sim_files.get(programme_sim_set_id) or [])
        return merged
    if (
        (node_type is None or node_type == NodeType.LOSS_SOURCE)
        and not str(params.get("industrySimSetId") or "").strip()
        and str(programme_sim_set_id or "").startswith("sim-vmerge-")
        and programme_sim_set_id in sim_files
    ):
        return list(sim_files.get(programme_sim_set_id) or [])
    sim_set_id = str(params.get("simSetId") or "").strip() or programme_sim_set_id
    return list(sim_files.get(sim_set_id) or [])


SOURCE_NODE_TYPES = (
    NodeType.LOSS_SOURCE,
    NodeType.INDUSTRY_INDEX_SOURCE,
    NodeType.PORTFOLIO_ROLLUP,
)


def _upstream_sources(graph: GraphSpec, start_id: str) -> list[Any]:
    incoming: dict[str, list[str]] = {}
    for edge in graph.edges:
        incoming.setdefault(edge.target, []).append(edge.source)
    by_id = {node.node_id: node for node in graph.nodes}
    seen: set[str] = set()
    stack = list(incoming.get(start_id, []))
    sources = []
    while stack:
        node_id = stack.pop()
        if node_id in seen:
            continue
        seen.add(node_id)
        node = by_id.get(node_id)
        if node is None:
            continue
        if node.node_type in SOURCE_NODE_TYPES:
            sources.append(node)
            continue
        stack.extend(incoming.get(node_id, []))
    return sources


def choices_from_files(files: list[dict[str, Any]]) -> tuple[set[str], set[str], set[str]]:
    regions: set[str] = set()
    perils: set[str] = set()
    pairs: set[str] = set()
    for item in files:
        region = str(item.get("region") or "").strip()
        peril = str(item.get("peril") or "").strip()
        if region:
            regions.add(region)
        if peril:
            perils.add(peril)
        if region and peril:
            pairs.add(str(item.get("regionPeril") or f"{region}-{peril}"))
    return regions, perils, pairs


def validate_filters_match_loss_files(
    graph: GraphSpec,
    sim_files: dict[str, list[dict[str, Any]]],
    programme_sim_set_id: str,
) -> None:
    """Reject a zone/peril selection that no upstream loss file actually contains."""
    for node in graph.nodes:
        if node.node_type != NodeType.REGION_PERIL_FILTER:
            continue
        sources = _upstream_sources(graph, node.node_id)
        files: list[dict[str, Any]] = []
        for source in sources:
            files.extend(
                files_for_loss_source(
                    source.params, sim_files, programme_sim_set_id, node_type=source.node_type
                )
            )
        # No loss file has been uploaded. The filter cannot invent one, and it
        # is not contradicting a file that does not exist.
        if not files:
            continue
        regions, perils, pairs = choices_from_files(files)
        # When firm Region Mapping Taxonomy is active, allow firm region codes (e.g. US-GULF)
        # whose member areas (e.g. US-TX, US-LA, US-AL) exist on the upstream loss source.
        try:
            from app.services.region_taxonomy import build_area_lookup, load_region_taxonomy, resolve_region_peril

            tax = load_region_taxonomy()
            if tax.active:
                lookup = build_area_lookup(tax.regions)
                for p_key in list(pairs):
                    resolved = resolve_region_peril(p_key, tax.regions, lookup=lookup)
                    if resolved.matched_rule and resolved.mapped_region:
                        regions.add(resolved.mapped_region)
                        if resolved.mapped_region_peril:
                            pairs.add(resolved.mapped_region_peril)
        except Exception:
            pass
        zones = [str(z) for z in (node.params.get("zones") or []) if z and not is_all_code(z)]
        peril_sel = [str(p) for p in (node.params.get("perils") or []) if p and not is_all_code(p)]
        explicit = [str(k) for k in (node.params.get("regionPerils") or []) if k and not is_all_code(k)]
        # matchNone keeps no pairs. It is not an unfiltered filter and names no missing code.
        if node.params.get("matchNone") is True and not zones and not peril_sel and not explicit:
            continue
        # A zone and a peril selected together are the pair zone-peril. That pair
        # has to be on the loss source; the two codes existing on different rows is not enough.
        # Codes are compared ignoring case and outer spaces, the same way the engine
        # matches them, so a selection the engine can price is not turned away here.
        regions_u = {str(r).strip().upper() for r in regions}
        perils_u = {str(p).strip().upper() for p in perils}
        pairs_u = {str(p).strip().upper() for p in pairs}
        crossed = [
            f"{zone}-{peril}"
            for zone in zones
            for peril in peril_sel
            if f"{zone.strip()}-{peril.strip()}".upper() not in pairs_u
        ]
        missing = [z for z in zones if z.strip().upper() not in regions_u] + [
            p for p in peril_sel if p.strip().upper() not in perils_u
        ] + [k for k in explicit if k.strip().upper() not in pairs_u] + crossed
        if not missing:
            continue
        available = ", ".join(sorted(pairs)) or "none"
        raise RegionFilterError(
            f"Zone/peril filter '{node.label}' can only use regions and perils from the loss files "
            f"on the upstream loss source. Not in those files: {', '.join(missing)}. "
            f"Available: {available}."
        )


def programme_source_pairs(
    graph: GraphSpec,
    sim_files: dict[str, list[dict[str, Any]]],
    programme_sim_set_id: str,
) -> set[str]:
    """Region-peril pairs on this programme's loss sources.

    An explicit ``lossFiles`` list on the source wins. Otherwise the sim set
    named on the node, then the programme sim set, supplies the pairs.
    """
    pairs: set[str] = set()
    for node in graph.nodes:
        if node.node_type not in SOURCE_NODE_TYPES:
            continue
        _, _, node_pairs = choices_from_files(
            files_for_loss_source(node.params, sim_files, programme_sim_set_id, node_type=node.node_type)
        )
        pairs.update(node_pairs)
    return pairs


def explicit_upstream_pairs(
    graph: GraphSpec,
    start_id: str,
    sim_files: dict[str, list[dict[str, Any]]] | None = None,
    programme_sim_set_id: str = "",
) -> set[str] | None:
    """Pairs on the upstream loss sources, using the same files the filter chips use.

    ``None`` when nothing upstream is a loss source, so an unconnected filter still
    matches the catalogue. Otherwise every upstream source contributes
    ``files_for_loss_source``: an explicit file list wins, and a missing or empty
    list falls back to that source's sim set. A blank list does not wipe pairs
    from the sim set or from a sibling source.
    """
    sources = _upstream_sources(graph, start_id)
    if not sources:
        return None
    files: list[dict[str, Any]] = []
    for source in sources:
        files.extend(
            files_for_loss_source(source.params, sim_files or {}, programme_sim_set_id, node_type=source.node_type)
        )
    _, _, pairs = choices_from_files(files)
    return pairs


def _sources_need_sim_catalog(graph: GraphSpec) -> bool:
    for node in graph.nodes:
        if node.node_type not in SOURCE_NODE_TYPES:
            continue
        if not _explicit_files(node.params.get("lossFiles")):
            return True
    return False


def bind_sim_loss_files(catalog: dict[str, list[dict[str, Any]]]) -> Token:
    """Use this catalog instead of the process database until ``reset_sim_loss_files``."""
    return _sim_loss_files.set(catalog)


def reset_sim_loss_files(token: Token) -> None:
    _sim_loss_files.reset(token)


def load_sim_loss_files() -> dict[str, list[dict[str, Any]]]:
    """Loss files stored on each sim set. Same fallback the filter chips use.

    A bound catalog, when the calc worker set one, wins over this process's
    database. The worker database does not hold the API's sim-set rows.
    """
    bound = _sim_loss_files.get()
    if bound is not None:
        return bound
    from app.db.database import get_session
    from app.db.models import SimSetRecord

    out: dict[str, list[dict[str, Any]]] = {}
    with get_session() as db:
        for rec in db.query(SimSetRecord).all():
            out[rec.sim_set_id] = files_from_stored(
                getattr(rec, "loss_files_json", "[]"),
                json.loads(rec.region_perils_json or "[]"),
                sim_set_id=rec.sim_set_id,
                name=rec.name,
            )
    return out


def filter_pair_universes(
    graph: GraphSpec,
    programme_sim_set_id: str,
    sim_files: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, set[str] | None]:
    """Region-peril universe for each filter node. Evaluation and the chips share this."""
    filter_ids = [node.node_id for node in graph.nodes if node.node_type == NodeType.REGION_PERIL_FILTER]
    if not filter_ids:
        return {}
    catalog = sim_files
    if catalog is None and _sources_need_sim_catalog(graph):
        catalog = load_sim_loss_files()
    catalog = catalog or {}
    return {
        node_id: explicit_upstream_pairs(graph, node_id, catalog, programme_sim_set_id)
        for node_id in filter_ids
    }
