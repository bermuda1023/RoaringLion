"""Persistent Contract Management System (CMS) Ledger & One-Click Sliced Rollup Service."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable
from types import SimpleNamespace
from datetime import datetime, timezone
from typing import Any, Literal

import threading

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError

from app.db.database import get_session
from app.db.models import ContractNoteRecord, ContractRecord, DeskPreferenceRecord, IssuedProgrammeIdRecord, SimSetRecord
from app.engine.pricing_link import _node_brokerage_pct, cascade_participation, deployed_capital_m, validate_layer_brokerage
from app.services.our_share import (
    _placed_share,
    _written_share,
    contract_signed_line,
    contract_written_line,
    layer_hundred,
    layer_our_amount,
    layer_share,
    programme_our_amount,
    signed_line_only,
    signed_line_unset,
    tower_amounts,
)
from app.models.domain import (
    MAX_BROKERAGE_PCT,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ModelView,
    ProgrammeDeal,
    UpliftRule,
    UpliftSet,
)
from app.models.enums import (
    ContractDirection,
    IlwTriggerType,
    InstrumentType,
    LinkType,
    NodeType,
    PerilCode,
    PlacementType,
    ProgrammeStatus,
    StructureType,
    is_hedge_direction,
)
from app.models.phase1 import (
    ContractCreate,
    ContractFull,
    ContractLayer,
    ContractLayerSpec,
    ContractLayerUpdate,
    ContractNoteCreate,
    ContractNoteOut,
    ContractUpdate,
    IlwPriceRequest,
    ProgrammeProfile,
    PricingBinding,
    RelatedProgramme,
    RenewalChainRow,
    RenewProgrammeRequest,
    SliceRollupRequest,
)
from app.services.contract_version import StaleContractVersion, assert_expected_version
from app.services.layer_bind import (
    BOUND_DEAL_STATUSES,
    CREATE_BOUND_REFUSED,
    STATUS_CHANGE_DOES_NOT_BIND,
    any_bound_layer,
    assert_bound_layers_stay_priced,
    assert_layer_status_update,
    assert_selected_layers_can_bind,
    bind_block_reason,
    clear_bound_status_for_renewal,
    default_new_layer_status,
    layer_counts_in_bound_totals,
    layer_nodes,
    layer_status,
    migrate_bound_deal_layers,
    assert_graph_does_not_bind,
    preserve_layer_status,
    stamp_new_layer_status,
    preview_layers,
    stamp_layer_status,
    BOUND_LAYER_STATUSES,
)
from app.services.layer_loss_data import (
    layer_no_loss_data,
    no_loss_data_note,
)
from app.services.currency import CurrencyError
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.model_views import (
    apply_active_view,
    dump_model_views,
    parse_model_views,
    sync_view_from_sim_set,
)
from app.services.node_labels import label_name, node_terms, relabel_graph, smart_label
from app.services.loss_files import (
    RegionFilterError,
    files_from_stored,
    is_all_code,
    programme_source_pairs,
    validate_filters_match_loss_files,
)
from app.services.portfolio_snapshot import (
    included_deals_for_scope,
    is_ilw_programme,
    is_unl_retro_hedge,
    preserve_scope_params,
    scope_from_params,
    select_unl_snapshot_contracts,
    snapshot_loss_files,
)
from app.services.pricing_bind import validate_pricing_output_single_connection
from app.services.safe_ids import safe_file_id
from app.services.seed_book import build_synthetic_book_records
from app.services.seed_data import _build_eurowind_programme, _build_farmers_programme, _build_pacific_eq_programme

DEFAULT_INDUSTRY_SIM_SET_ID = "ind-synth-cat-v1-100k"
HOUSE_SIM_SET_ID = "sim-synth-cat-v1-100k"
_LEGACY_CORE_SEED_IDS = frozenset({
    "prog-farmers-us-27",
    "prog-farmers-us-26",
    "prog-pacific-eq-27",
    "prog-eurowind-27",
    "prog-ilw-fl-wind-27",
    "prog-retro-unl-27",
})
_SOURCE_NODE_TYPES = (NodeType.LOSS_SOURCE, NodeType.INDUSTRY_INDEX_SOURCE, NodeType.PORTFOLIO_ROLLUP)


_OUTPUT_TYPES = (NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT)
_AUTO_LAYER_CODE_RE = re.compile(r"^L(\d+)$", re.IGNORECASE)
_RETIRED_PROGRAMME_STATUSES = frozenset({
    ProgrammeStatus.EXPIRED.value,
    ProgrammeStatus.DECLINED.value,
    ProgrammeStatus.NTU.value,
})


def _programme_id_key(programme_id: str) -> str:
    return f"programme_id:{programme_id.strip().lower()}"


def _unique_code_key(unique_code: str) -> str:
    return f"unique_code:{unique_code.strip().lower()}"


def _extract_unique_code(profile_json: str | None) -> str:
    if not profile_json:
        return ""
    try:
        raw = json.loads(profile_json)
    except Exception:
        return ""
    if not isinstance(raw, dict):
        return ""
    return str(raw.get("unique_code") or raw.get("uniqueCode") or "").strip()


def _register_issued_identifier(
    db,
    *,
    id_kind: Literal["PROGRAMME_ID", "UNIQUE_CODE"],
    identifier: str,
    programme_id: str,
    retired_at: datetime | None = None,
    allow_existing_owner: bool = False,
) -> None:
    cleaned = identifier.strip()
    if not cleaned:
        return
    id_key = _programme_id_key(cleaned) if id_kind == "PROGRAMME_ID" else _unique_code_key(cleaned)
    existing = db.get(IssuedProgrammeIdRecord, id_key)
    if existing is not None:
        label = "Programme ID" if id_kind == "PROGRAMME_ID" else "Programme unique code"
        if existing.programme_id != programme_id or not allow_existing_owner:
            raise ValueError(f"{label} '{cleaned}' was previously issued and cannot be reused")
        if retired_at is not None and existing.retired_at is None:
            existing.retired_at = retired_at
        return
    db.add(
        IssuedProgrammeIdRecord(
            id_key=id_key,
            id_kind=id_kind,
            identifier=cleaned,
            programme_id=programme_id,
            retired_at=retired_at,
        )
    )


def _retire_unique_code_if_unowned_or_owned(
    db,
    *,
    unique_code: str,
    programme_id: str,
    retired_at: datetime,
) -> None:
    """Ensure a retired/deleted programme's unique_code stays permanently reserved.

    If a legacy duplicate programme shares a unique_code whose registry row is already
    owned by another programme, leave that existing reservation intact so retiring or
    deleting the duplicate succeeds while the code remains permanently blocked from reuse.
    """
    cleaned = unique_code.strip()
    if not cleaned:
        return
    id_key = _unique_code_key(cleaned)
    existing = db.get(IssuedProgrammeIdRecord, id_key)
    if existing is None:
        db.add(
            IssuedProgrammeIdRecord(
                id_key=id_key,
                id_kind="UNIQUE_CODE",
                identifier=cleaned,
                programme_id=programme_id,
                retired_at=retired_at,
            )
        )
    elif existing.programme_id == programme_id and existing.retired_at is None:
        existing.retired_at = retired_at


def _sync_issued_registry(db) -> None:
    """Backfill the append-only issued-identifier registry from all existing contracts."""
    rows = db.query(ContractRecord.programme_id, ContractRecord.status, ContractRecord.profile_json).all()
    if not rows:
        return
    existing_keys = {r[0] for r in db.query(IssuedProgrammeIdRecord.id_key).all()}
    now = datetime.now(timezone.utc)
    added = False
    for pid, status, profile_json in rows:
        retired_at = now if status in _RETIRED_PROGRAMME_STATUSES else None
        pid_key = _programme_id_key(pid)
        if pid_key not in existing_keys:
            db.add(
                IssuedProgrammeIdRecord(
                    id_key=pid_key,
                    id_kind="PROGRAMME_ID",
                    identifier=pid.strip(),
                    programme_id=pid,
                    retired_at=retired_at,
                )
            )
            existing_keys.add(pid_key)
            added = True
        ucode = _extract_unique_code(profile_json)
        if ucode:
            ucode_key = _unique_code_key(ucode)
            if ucode_key not in existing_keys:
                db.add(
                    IssuedProgrammeIdRecord(
                        id_key=ucode_key,
                        id_kind="UNIQUE_CODE",
                        identifier=ucode,
                        programme_id=pid,
                        retired_at=retired_at,
                    )
                )
                existing_keys.add(ucode_key)
                added = True
    if added:
        db.commit()


def _is_programme_id_taken(db, programme_id: str) -> tuple[bool, bool]:
    """Return `(in_active_contracts, in_issued_registry)` case-insensitively."""
    cleaned_lower = programme_id.strip().lower()
    in_active = (
        db.query(ContractRecord.programme_id)
        .filter(func.lower(ContractRecord.programme_id) == cleaned_lower)
        .first()
        is not None
    )
    in_registry = db.get(IssuedProgrammeIdRecord, _programme_id_key(programme_id)) is not None
    return in_active, in_registry


def _is_unique_code_taken(db, unique_code: str, *, exclude_programme_id: str | None = None) -> tuple[bool, bool]:
    """Return `(in_active_contracts, in_issued_registry)` case-insensitively."""
    cleaned_lower = unique_code.strip().lower()
    in_active = False
    for pid, raw_prof in db.query(ContractRecord.programme_id, ContractRecord.profile_json).all():
        if exclude_programme_id and pid == exclude_programme_id:
            continue
        if _extract_unique_code(raw_prof).lower() == cleaned_lower:
            in_active = True
            break
    reg = db.get(IssuedProgrammeIdRecord, _unique_code_key(unique_code))
    in_registry = reg is not None and (exclude_programme_id is None or reg.programme_id != exclude_programme_id)
    return in_active, in_registry


_MAX_PROGRAMME_ID_LEN = 64


def _allocate_programme_id(db) -> str:
    for _ in range(64):
        candidate = f"prog-{uuid.uuid4().hex[:8]}"
        in_active, in_registry = _is_programme_id_taken(db, candidate)
        if not in_active and not in_registry:
            return candidate
    raise ValueError("Could not allocate a unique programme ID")


def _allocate_unique_code(db, treaty_year: int, prog_id: str) -> str:
    first = f"RL-{treaty_year}-{prog_id[-6:].upper()}"
    in_active, in_registry = _is_unique_code_taken(db, first)
    if not in_active and not in_registry:
        return first
    for _ in range(64):
        candidate = f"RL-{treaty_year}-{uuid.uuid4().hex[:6].upper()}"
        in_active, in_registry = _is_unique_code_taken(db, candidate)
        if not in_active and not in_registry:
            return candidate
    raise ValueError("Could not allocate a unique programme code")


def _next_layer_code(used_lower: set[str]) -> str:
    nums = [int(m.group(1)) for code in used_lower if (m := _AUTO_LAYER_CODE_RE.match(code))]
    n = max(nums, default=0) + 1
    while f"l{n}" in used_lower:
        n += 1
    return f"L{n}"


def ensure_layer_codes(graph: GraphSpec, *, strict: bool = True) -> GraphSpec:
    """Ensure every financial-terms layer node on a programme graph has a unique non-empty layerCode."""
    layer_nodes = [n for n in graph.nodes if n.node_type in _LAYER_TYPES]
    used_lower: set[str] = set()
    missing: list[GraphNodeSpec] = []
    for node in layer_nodes:
        raw = node.params.get("layerCode")
        code = str(raw).strip() if raw is not None else ""
        if code:
            key = code.lower()
            if key in used_lower:
                if strict:
                    raise ValueError(f"Duplicate layer identifier '{code}' within this programme")
                missing.append(node)
                continue
            used_lower.add(key)
            node.params = {**node.params, "layerCode": code}
        else:
            missing.append(node)
    for node in missing:
        code = _next_layer_code(used_lower)
        used_lower.add(code.lower())
        node.params = {**node.params, "layerCode": code}
    return graph


def unsigned_beside_signed(
    specs: list[ContractLayerSpec], written: float, *, signed: bool = False, unstated: tuple[float | None, ...] = (None,)
) -> list[ContractLayerSpec]:
    """New layers with no signed line stated and no estimate, beside a signed layer.

    Under Rule 1 (`C-05`), `None` means unsigned/TBD (naturally falling back to estimated ->
    written on open deals) and explicit `0.0` means 0% signed. Only when adding an unstated
    (`None`) layer onto an already-signed (`signed=True`) deal do we fill its signed line from
    written; explicit `0.0` is never overwritten (`H-14.3`)."""
    if not signed:
        return specs
    return [
        s
        if s.signed_line is not None or s.estimated_signed_line is not None
        else s.model_copy(update={"signed_line": written if s.written_line is None else s.written_line})
        for s in specs
    ]


def _layer_node(
    spec: ContractLayerSpec,
    node_id: str,
    written: float,
    signed: float | None,
    position: dict,
    *,
    status: ProgrammeStatus | None = None,
) -> GraphNodeSpec:
    signed_line = spec.signed_line if spec.signed_line is not None else signed
    if spec.written_line is not None:
        written_line = spec.written_line
    elif spec.signed_line:
        written_line = spec.signed_line
    else:
        written_line = max(written, signed_line or 0.0)
    if spec.layer_type == "AGG_XL":
        params: dict = {
            "aggLimit": spec.limit,
            "aggAttachment": spec.attachment,
            "perEventFranchise": 0.0,
            "depositPremium": spec.deposit_premium,
        }
        if spec.per_event_cap is not None:
            params["perEventCap"] = spec.per_event_cap
        node_type, default_name = NodeType.AGG_XL, "Agg XL"
    elif spec.layer_type == "ILW_OPTION":
        params = {
            "limit": spec.limit,
            "trigger": spec.attachment,
            "triggerType": spec.trigger_type.value if spec.trigger_type else IlwTriggerType.BINARY.value,
            "depositPremium": spec.deposit_premium,
        }
        if spec.exhaustion is not None:
            params["exhaustion"] = spec.exhaustion
        node_type, default_name = NodeType.ILW_OPTION, "ILW"
    else:
        params = {
            "occLimit": spec.limit,
            "occAttachment": spec.attachment,
            "occFranchise": 0.0,
            "reinstatements": spec.reinstatements,
            "ripRate": spec.rip_rate,
            "depositPremium": spec.deposit_premium,
        }
        node_type, default_name = NodeType.OCC_XL, "Cat XL"
    if signed_line is not None:
        params["placedShare"] = signed_line
    if spec.rol is not None:
        params["depositPremium"] = round(spec.rol * spec.limit, 6)
    params["writtenLine"] = written_line
    if spec.estimated_signed_line is not None:
        params["estimatedSignedLine"] = spec.estimated_signed_line
    if spec.brokerage_pct is not None:
        params["brokeragePct"] = spec.brokerage_pct
    if spec.rarc_pct is not None:
        params["rarcPct"] = spec.rarc_pct
    if spec.layer_code is not None and spec.layer_code.strip():
        params["layerCode"] = spec.layer_code.strip()
    params["labelName"] = (spec.name or "").strip() or default_name
    if status is not None:
        params["status"] = status.value
    return GraphNodeSpec(
        node_id=node_id,
        node_type=node_type,
        label=smart_label(node_type, params, params["labelName"]),
        params=params,
        position=position,
    )


_CLOSED_DEAL_STATUSES = frozenset({
    ProgrammeStatus.DECLINED,
    ProgrammeStatus.NTU,
    ProgrammeStatus.EXPIRED,
})


def _stored_programme_status(raw: object) -> ProgrammeStatus | None:
    if raw is None:
        return None
    text = str(raw).strip().upper()
    if not text:
        return None
    try:
        return ProgrammeStatus(text)
    except ValueError:
        return None


def apply_deal_status_to_layers(
    graph: GraphSpec,
    *,
    previous_deal_status: ProgrammeStatus,
    next_deal_status: ProgrammeStatus,
) -> list[dict[str, str | None]]:
    """Apply a deal status to the layers that follow it.

    A new status other than Bound is written onto open layers. Bound, Declined,
    NTU, and Expired layers keep their own status. Leaving Bound for an open
    status is the explicit unbind, so those Bound layers take the new status.
    Leaving Bound for Declined, NTU, or Expired is refused while a layer is
    still Bound. This never writes Bound onto a layer.
    """
    if next_deal_status in BOUND_DEAL_STATUSES or next_deal_status == previous_deal_status:
        return []
    nodes = layer_nodes(graph)
    bound_nodes = [
        node
        for node in nodes
        if _stored_programme_status(node.params.get("status")) in BOUND_LAYER_STATUSES
    ]
    if next_deal_status in _CLOSED_DEAL_STATUSES and bound_nodes:
        raise ValueError(
            "This deal still has bound layers. Set the deal to an open status to unbind them "
            f"before marking it {next_deal_status.value}."
        )
    release_bound = previous_deal_status in BOUND_DEAL_STATUSES
    changes: list[dict[str, str | None]] = []
    for node in nodes:
        stored = _stored_programme_status(node.params.get("status"))
        if stored in _CLOSED_DEAL_STATUSES:
            continue
        if stored in BOUND_LAYER_STATUSES and not release_bound:
            continue
        if stored == next_deal_status:
            continue
        node.params = {**node.params, "status": next_deal_status.value}
        changes.append({
            "node_id": node.node_id,
            "before": stored.value if stored else None,
            "after": next_deal_status.value,
        })
    return changes


def _pricing_node(programme_id: str, layer_id: str, layer_name: str, position: dict) -> GraphNodeSpec:
    params: dict = {"contractId": programme_id, "layerNodeId": layer_id, "layerId": layer_id} if programme_id else {}
    return GraphNodeSpec(
        node_id=f"px-{layer_id}",
        node_type=NodeType.PRICING_OUTPUT,
        label=f"Pricing · {layer_name}",
        params=params,
        position=position,
    )


def _ordinal_name(i: int, layer_type: str) -> str:
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(i if i < 20 else i % 10, "th")
    kind = "ILW" if layer_type == "ILW_OPTION" else ("Agg XL" if layer_type == "AGG_XL" else "Cat XL")
    return f"{i}{suffix} {kind}"


def _contract_layer_specs(c: ContractCreate, *, allow_empty: bool = False) -> list[ContractLayerSpec]:
    if c.layers:
        return [
            spec if (spec.name or "").strip() else spec.model_copy(update={"name": _ordinal_name(i + 1, spec.layer_type)})
            for i, spec in enumerate(c.layers)
        ]
    # An omitted layer list still becomes one layer from the programme terms.
    # Submission intake passes allow_empty when nothing was extracted or added.
    if allow_empty:
        return []
    if is_ilw_programme(c.structure, c.instrument):
        ilw_spec = c.ilw_spec or {}
        raw_trig_type = ilw_spec.get("trigger_type") or ilw_spec.get("triggerType")
        try:
            trig_type = IlwTriggerType(raw_trig_type) if raw_trig_type else IlwTriggerType.BINARY
        except ValueError as exc:
            # Another type pays on other years, so it is never swapped for BINARY.
            raise ValueError(
                f"Unknown ILW trigger type '{str(raw_trig_type)[:40]}'. "
                f"Use one of: {', '.join(t.value for t in IlwTriggerType)}."
            ) from exc
        exh = ilw_spec.get("exhaustion_bn") or ilw_spec.get("exhaustionBn")
        return [
            ContractLayerSpec(
                name=c.programme_name,
                layer_type="ILW_OPTION",
                limit=c.limit,
                attachment=c.attachment,
                deposit_premium=c.deposit_premium,
                trigger_type=trig_type,
                exhaustion=float(exh) if exh is not None else None,
                written_line=c.written_line,
                signed_line=c.signed_line,
            )
        ]
    return [
        ContractLayerSpec(
            name=c.programme_name,
            layer_type="AGG_XL" if c.structure == StructureType.AGG_XL else "OCC_XL",
            limit=c.limit,
            attachment=c.attachment,
            deposit_premium=c.deposit_premium,
            written_line=c.written_line,
            signed_line=c.signed_line,
        )
    ]


def _sim_loss_files(db) -> dict[str, list]:
    out: dict[str, list] = {}
    for rec in db.query(SimSetRecord).all():
        out[rec.sim_set_id] = files_from_stored(
            getattr(rec, "loss_files_json", "[]"),
            json.loads(rec.region_perils_json or "[]"),
            sim_set_id=rec.sim_set_id,
            name=rec.name,
        )
    return out


def _fx_faults(db, graph: GraphSpec, *, programme_id: str, name: str, currency: str, sim_set_id: str) -> list[str]:
    """What a run would say of this deal's FX nodes. The same check as at run time."""
    from app.engine.slice_runner import fx_node_faults

    sim = db.get(SimSetRecord, sim_set_id) if sim_set_id else None
    deal = SimpleNamespace(programme_id=programme_id, programme_name=name, currency=currency, graph=graph)
    # A deal with no loss table runs on an empty one, in USD.
    return fx_node_faults(deal, SimpleNamespace(currency=sim.currency if sim is not None else "USD"))


def _loss_files_for_sim(sim_set_id: str) -> list:
    with get_session() as db:
        rec = db.get(SimSetRecord, sim_set_id)
        if rec is None:
            return []
        return files_from_stored(
            getattr(rec, "loss_files_json", "[]"),
            json.loads(rec.region_perils_json or "[]"),
            sim_set_id=rec.sim_set_id,
            name=rec.name,
        )


def _build_source_node(
    *,
    src_id: str,
    direction: ContractDirection,
    structure: StructureType,
    instrument: InstrumentType,
    sim_set_id: str,
    portfolio_snapshot_date: str | None,
    inception_date: str | None,
    all_contracts: list[ContractFull] | None = None,
    programme_id: str = "",
    position: dict[str, float] | None = None,
) -> GraphNodeSpec:
    pos = position or {"x": 40, "y": 100}
    if is_ilw_programme(structure, instrument):
        ind_sim_id = sim_set_id if sim_set_id.startswith("ind-") else DEFAULT_INDUSTRY_SIM_SET_ID
        loss_files = _loss_files_for_sim(ind_sim_id)
        params: dict = {
            "simSetId": ind_sim_id,
            "sourceKind": "INDUSTRY_LOSS_RUN",
            "labelName": "Industry Loss Run",
        }
        if loss_files:
            params["lossFiles"] = loss_files
        return GraphNodeSpec(
            node_id=src_id,
            node_type=NodeType.INDUSTRY_INDEX_SOURCE,
            label=smart_label(NodeType.INDUSTRY_INDEX_SOURCE, params, "Industry Loss Run"),
            params=params,
            position=pos,
        )
    if is_unl_retro_hedge(direction, structure, instrument):
        as_of = (portfolio_snapshot_date or inception_date or "2027-01-01").strip()
        snap_contracts = select_unl_snapshot_contracts(
            all_contracts or [],
            as_of_date=as_of,
            exclude_programme_id=programme_id or None,
        )
        loss_files = snapshot_loss_files(snap_contracts, as_of_date=as_of, fallback_sim_set_id=sim_set_id)
        params = {
            "simSetId": sim_set_id,
            "sourceKind": "UNL_PORTFOLIO_SNAPSHOT",
            "asOfDate": as_of,
            "labelName": "UNL Portfolio",
            "lossFiles": loss_files,
        }
        return GraphNodeSpec(
            node_id=src_id,
            node_type=NodeType.PORTFOLIO_ROLLUP,
            label=smart_label(NodeType.PORTFOLIO_ROLLUP, params, "UNL Portfolio"),
            params=params,
            position=pos,
        )
    source_params: dict = {"simSetId": sim_set_id}
    loss_files = _loss_files_for_sim(sim_set_id) if sim_set_id else []
    if loss_files:
        source_params["lossFiles"] = loss_files
    source_label = f"Loss Source ({sim_set_id})" if sim_set_id else "Loss Source (none uploaded)"
    return GraphNodeSpec(
        node_id=src_id,
        node_type=NodeType.LOSS_SOURCE,
        label=source_label,
        params=source_params,
        position=pos,
    )


def _auto_wire_graph_source(
    graph: GraphSpec,
    *,
    direction: ContractDirection,
    structure: StructureType,
    instrument: InstrumentType,
    sim_set_id: str,
    portfolio_snapshot_date: str | None,
    inception_date: str | None,
    all_contracts: list[ContractFull] | None = None,
    programme_id: str = "",
) -> bool:
    """Re-wire the graph's primary loss source when direction/structure/snapshot date changes."""
    changed = False
    for idx, node in enumerate(graph.nodes):
        if node.node_type not in _SOURCE_NODE_TYPES:
            continue
        replacement = _build_source_node(
            src_id=node.node_id,
            direction=direction,
            structure=structure,
            instrument=instrument,
            sim_set_id=sim_set_id,
            portfolio_snapshot_date=portfolio_snapshot_date,
            inception_date=inception_date,
            all_contracts=all_contracts,
            programme_id=programme_id,
            position=node.position,
        )
        if (
            node.node_type == NodeType.PORTFOLIO_ROLLUP
            and replacement.node_type == NodeType.PORTFOLIO_ROLLUP
        ):
            merged = preserve_scope_params(node.params, replacement.params)
            merged["lossFiles"] = _scoped_rollup_loss_files(
                merged,
                as_of=str(merged.get("asOfDate") or ""),
                all_contracts=all_contracts,
                programme_id=programme_id,
                sim_set_id=sim_set_id,
            )
            replacement = replacement.model_copy(update={"params": merged})
        if node.node_type != replacement.node_type or node.params != replacement.params:
            graph.nodes[idx] = replacement
            changed = True
        break
    return changed


def _scoped_rollup_loss_files(
    params: dict,
    *,
    as_of: str,
    all_contracts: list[ContractFull] | None,
    programme_id: str,
    sim_set_id: str,
) -> list[dict]:
    scope = scope_from_params(params, as_of_fallback=as_of, exclude_programme_id=programme_id)
    included, _status, _name = included_deals_for_scope(
        all_contracts or [],
        scope,
        base_sim_id=sim_set_id,
        ind_sim_id=DEFAULT_INDUSTRY_SIM_SET_ID,
    )
    return snapshot_loss_files(
        included,
        as_of_date=scope.as_of_date or as_of,
        fallback_sim_set_id=sim_set_id,
    )


def _default_graph_for_contract(
    c: ContractCreate,
    prog_id: str,
    *,
    all_contracts: list[ContractFull] | None = None,
    allow_empty_layers: bool = False,
) -> GraphSpec:
    """Loss source -> zone/peril filter -> one node per layer, each priced, with a programme-total YELT.

    ILW programmes auto-wire to the Industry Loss Run (`INDUSTRY_INDEX_SOURCE`) with all industry
    regions & perils available on the filter out of the box.
    Normal retro hedges auto-wire to our own UNL Portfolio Snapshot (`PORTFOLIO_ROLLUP`) as of
    `portfolio_snapshot_date`.
    """
    src_id, flt_id, out_id = f"src-{prog_id}", f"flt-{prog_id}", f"out-{prog_id}"
    src_node = _build_source_node(
        src_id=src_id,
        direction=c.direction,
        structure=c.structure,
        instrument=c.instrument,
        sim_set_id=c.sim_set_id,
        portfolio_snapshot_date=c.portfolio_snapshot_date,
        inception_date=c.inception_date,
        all_contracts=all_contracts,
        programme_id=prog_id,
        position={"x": 40, "y": 100},
    )
    flt_rps = [rp for rp in c.region_perils if rp and rp != "ALL"]
    nodes = [
        src_node,
        GraphNodeSpec(
            node_id=flt_id,
            node_type=NodeType.REGION_PERIL_FILTER,
            label=f"Zone Peril ({', '.join(flt_rps)})" if flt_rps else "Zone Peril — All zones & perils",
            params={"regionPerils": flt_rps, "labelName": "Zone Peril"},
            position={"x": 300, "y": 100},
        ),
    ]
    edges = [GraphEdgeSpec(edge_id=f"e1-{prog_id}", source=src_id, target=flt_id, sign=1, weight=1.0)]
    specs = _contract_layer_specs(c, allow_empty=allow_empty_layers)
    for i, spec in enumerate(specs):
        lyr_id = f"lyr-{prog_id}" if i == 0 else f"lyr-{prog_id}-{i + 1}"
        y = 20 + i * 140
        layer = _layer_node(
            spec,
            lyr_id,
            c.written_line,
            c.signed_line,
            {"x": 600, "y": y},
            status=default_new_layer_status(c.status),
        )
        nodes.append(layer)
        nodes.append(_pricing_node(prog_id, lyr_id, layer.params["labelName"], {"x": 920, "y": y}))
        edges += [
            GraphEdgeSpec(edge_id=f"e-in-{lyr_id}", source=flt_id, target=lyr_id, sign=1, weight=1.0),
            GraphEdgeSpec(edge_id=f"e-px-{lyr_id}", source=lyr_id, target=f"px-{lyr_id}", sign=1, weight=1.0),
            GraphEdgeSpec(edge_id=f"e-out-{lyr_id}", source=lyr_id, target=out_id, sign=1, weight=1.0),
        ]
    nodes.append(
        GraphNodeSpec(
            node_id=out_id,
            node_type=NodeType.YELT_OUTPUT,
            label="Programme YELT",
            params={"view": "ADJUSTED"},
            position={"x": 1220, "y": 20 + max(len(specs) - 1, 0) * 70},
        )
    )
    graph = GraphSpec(
        graph_id=f"grp-{prog_id}",
        name=f"{c.cedent_name} — {c.programme_name}",
        version=1,
        currency=c.currency,
        nodes=nodes,
        edges=edges,
        content_hash="",
    )
    ensure_layer_codes(graph, strict=True)
    relabel_graph(graph)
    graph.content_hash = canonical_hash({"nodes": [n.model_dump() for n in nodes], "edges": [e.model_dump() for e in edges]})
    return graph


def add_layer_to_graph(
    graph: GraphSpec,
    spec: ContractLayerSpec,
    written: float,
    signed: float | None,
    *,
    programme_id: str = "",
) -> str:
    """Add a layer wired like its siblings (same inputs), with its own Pricing Output. A YELT fed by
    every existing layer is the programme total, so the new layer joins it too. The first layer on
    an empty programme feeds the unconnected programme total, or creates one when it is missing."""
    ensure_layer_codes(graph, strict=False)
    layers = [n for n in graph.nodes if n.node_type in _LAYER_TYPES]
    layer_ids = {n.node_id for n in layers}
    used_codes = {str(n.params.get("layerCode") or "").strip().lower() for n in layers}
    if spec.layer_code is not None and spec.layer_code.strip():
        code = spec.layer_code.strip()
        if code.lower() in used_codes:
            raise ValueError(f"Layer identifier '{code}' already exists on this programme")
    else:
        code = _next_layer_code(used_codes)
    if layers:
        inputs = [(e.source, e.sign, e.weight) for e in graph.edges if e.target == layers[0].node_id]
    else:
        anchor = next(
            (
                n
                for t in (
                    NodeType.REGION_PERIL_FILTER,
                    NodeType.LOSS_SOURCE,
                    NodeType.INDUSTRY_INDEX_SOURCE,
                    NodeType.PORTFOLIO_ROLLUP,
                )
                for n in graph.nodes
                if n.node_type == t
            ),
            None,
        )
        if anchor is None:
            raise ValueError("Add a loss source to the programme's structure before adding layers")
        inputs = [(anchor.node_id, 1, 1.0)]
    lyr_id = f"lyr-{programme_id}-{uuid.uuid4().hex[:6]}" if programme_id else f"lyr-{uuid.uuid4().hex[:8]}"
    x = layers[0].position.get("x", 600) if layers else 600
    y = max((n.position.get("y", 0) for n in layers), default=-120) + 140
    name = spec.name if (spec.name or "").strip() else _ordinal_name(len(layers) + 1, spec.layer_type)
    layer = _layer_node(spec.model_copy(update={"name": name, "layer_code": code}), lyr_id, written, signed, {"x": x, "y": y})
    graph.nodes.append(layer)
    graph.nodes.append(_pricing_node(programme_id, lyr_id, layer.params["labelName"], {"x": x + 320, "y": y}))
    for src, sign, weight in inputs:
        graph.edges.append(GraphEdgeSpec(edge_id=f"e-{uuid.uuid4().hex[:8]}", source=src, target=lyr_id, sign=sign, weight=weight))
    graph.edges.append(GraphEdgeSpec(edge_id=f"e-px-{lyr_id}", source=lyr_id, target=f"px-{lyr_id}", sign=1, weight=1.0))
    programme_outputs = [n for n in graph.nodes if n.node_type == NodeType.YELT_OUTPUT]
    if not programme_outputs:
        out_id = f"out-{programme_id}" if programme_id else f"out-{uuid.uuid4().hex[:8]}"
        if any(n.node_id == out_id for n in graph.nodes):
            out_id = f"out-{uuid.uuid4().hex[:8]}"
        created = GraphNodeSpec(
            node_id=out_id,
            node_type=NodeType.YELT_OUTPUT,
            label="Programme YELT",
            params={"view": "ADJUSTED"},
            position={"x": x + 620, "y": y},
        )
        graph.nodes.append(created)
        programme_outputs = [created]
    for out in programme_outputs:
        fed_by = {e.source for e in graph.edges if e.target == out.node_id}
        # Equal sets: every current layer already feeds this total, including the empty set
        # on a programme that has no layers yet.
        if fed_by == layer_ids:
            graph.edges.append(GraphEdgeSpec(edge_id=f"e-{uuid.uuid4().hex[:8]}", source=lyr_id, target=out.node_id, sign=1, weight=1.0))
    return lyr_id


def remove_layer_from_graph(graph: GraphSpec, node_id: str, *, programme_id: str = "") -> None:
    """Remove a layer and any output nodes left with nothing feeding them."""
    node = next((n for n in graph.nodes if n.node_id == node_id), None)
    if node is None or node.node_type not in _LAYER_TYPES:
        raise KeyError(f"Layer {node_id} not found on this programme")
    if sum(1 for n in graph.nodes if n.node_type in _LAYER_TYPES) <= 1:
        raise ValueError("A programme needs at least one layer")
    fed = {e.target for e in graph.edges if e.source == node_id}
    graph.nodes = [n for n in graph.nodes if n.node_id != node_id]
    graph.edges = [e for e in graph.edges if node_id not in (e.source, e.target)]
    still_fed = {e.target for e in graph.edges}
    orphans = {n.node_id for n in graph.nodes if n.node_id in fed and n.node_type in _OUTPUT_TYPES and n.node_id not in still_fed}
    graph.nodes = [n for n in graph.nodes if n.node_id not in orphans]
    graph.edges = [e for e in graph.edges if e.source not in orphans and e.target not in orphans]
    for n in graph.nodes:
        if n.node_type == NodeType.PRICING_OUTPUT and n.params.get("layerNodeId") == node_id:
            if not programme_id or n.params.get("contractId") == programme_id:
                p = {k: v for k, v in n.params.items() if k not in ("contractId", "layerNodeId", "linkedLabel")}
                p["unlinked"] = True
                n.params = p


_VALID_PERIL_VALUES = frozenset(p.value for p in PerilCode)
_PERIL_LIST_KEYS = frozenset({"perils", "supportedPerils", "supported_perils", "selectedPerils", "matchedPerils", "matched_perils"})
_PERIL_SINGLE_KEYS = frozenset({"peril", "perilCode", "peril_code", "targetPeril", "target_peril"})


def _sanitize_cyber_in_obj(obj: Any) -> tuple[Any, bool]:
    """Recursively replace retired Cyber (`CY` / `GL-CY-CY` / `GL-CY`) tokens in parsed JSON structures with `WT` / `US-NE-WT`."""
    if isinstance(obj, str):
        u = obj.strip().upper()
        if u == "GL-CY-CY":
            return "US-NE-WT", True
        if u == "GL-CY":
            return "US-NE", True
        if "GL-CY-CY" in obj:
            return obj.replace("GL-CY-CY", "US-NE-WT"), True
        if "gl-cy-cy" in obj.lower():
            return re.sub(r"gl-cy-cy", "US-NE-WT", obj, flags=re.IGNORECASE), True
        return obj, False
    if isinstance(obj, list):
        changed = False
        out_list: list[Any] = []
        for item in obj:
            new_item, item_changed = _sanitize_cyber_in_obj(item)
            changed = changed or item_changed
            if isinstance(new_item, str) and new_item == "US-NE-WT" and "US-NE-WT" in out_list:
                continue
            if isinstance(new_item, str) and new_item == "US-NE" and "US-NE" in out_list:
                continue
            out_list.append(new_item)
        return (out_list, True) if changed else (obj, False)
    if isinstance(obj, dict):
        changed = False
        out_dict: dict[str, Any] = {}
        for k, v in obj.items():
            if k in _PERIL_SINGLE_KEYS and isinstance(v, str) and v.strip().upper() == "CY":
                out_dict[k] = "WT"
                changed = True
                continue
            if k in _PERIL_LIST_KEYS and isinstance(v, list):
                new_perils: list[Any] = []
                list_changed = False
                for pv in v:
                    if isinstance(pv, str) and pv.strip().upper() == "CY":
                        list_changed = True
                        if "WT" not in new_perils:
                            new_perils.append("WT")
                    else:
                        if pv not in new_perils:
                            new_perils.append(pv)
                if list_changed:
                    out_dict[k] = new_perils
                    changed = True
                    continue
            new_v, v_changed = _sanitize_cyber_in_obj(v)
            changed = changed or v_changed
            out_dict[k] = new_v
        return (out_dict, True) if changed else (obj, False)
    return obj, False


def _normalize_legacy_region_perils(raw_json: str | None) -> list[str]:
    items = json.loads(raw_json or "[]")
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items:
        s = str(item or "").strip()
        if not s:
            continue
        if s.upper() == "GL-CY-CY":
            s = "US-NE-WT"
        elif s.upper().endswith("-CY"):
            s = f"{s[:-3]}-WT"
        if s not in out:
            out.append(s)
    return out


def _deserialize_peril_codes(raw_json: str | None) -> list[PerilCode]:
    items = json.loads(raw_json or "[]")
    if not isinstance(items, list):
        return []
    out: list[PerilCode] = []
    seen: set[str] = set()
    for item in items:
        code = str(item or "").strip().upper()
        if not code:
            continue
        if code == "CY":
            code = "WT"
        if code in _VALID_PERIL_VALUES and code not in seen:
            seen.add(code)
            out.append(PerilCode(code))
    return out


def _uplift_from_stored_json(raw: str | None, programme_id: str) -> UpliftSet:
    """The column default `{}` still loads. Anything else that is not an uplift set is left unread."""
    text = (raw or "").strip()
    if text in ("", "{}"):
        return UpliftSet(uplift_set_id=f"upl-{programme_id}", name="Unspecified")
    data = json.loads(text)
    if "CY" in text:
        data, _ = _sanitize_cyber_in_obj(data)
    if isinstance(data, dict) and (
        (data.get("upliftSetId") and data.get("name")) or (data.get("uplift_set_id") and data.get("name"))
    ):
        return UpliftSet(**data)
    raise ValueError(f"Programme {programme_id} has an uplift set that cannot be read.")


def _graph_from_stored_json(raw: str | None, programme_id: str, programme_name: str) -> GraphSpec:
    text = (raw or "").strip()
    if text in ("", "{}"):
        return GraphSpec(
            graph_id=f"graph-{programme_id}",
            name=programme_name or programme_id,
            nodes=[],
            edges=[],
        )
    data = json.loads(text)
    if "CY" in text:
        data, _ = _sanitize_cyber_in_obj(data)
        if isinstance(data, dict):
            for n in data.get("nodes") or []:
                if isinstance(n, dict) and isinstance(n.get("label"), str) and "GL-CY-CY" in n["label"]:
                    n["label"] = n["label"].replace("GL-CY-CY", "US-NE-WT")
    if isinstance(data, dict) and (
        (data.get("graphId") or data.get("graph_id")) and "nodes" in data and "edges" in data
    ):
        return GraphSpec(**data)
    raise ValueError(f"Programme {programme_id} has a graph that cannot be read.")


def _resolved_retro_eligible(deal: Any) -> bool:
    from app.services.portfolio_snapshot import resolved_retro_eligible

    return resolved_retro_eligible(deal)


def _profile_payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _profile_from_payload(data: dict[str, Any]) -> ProgrammeProfile:
    if not data:
        return ProgrammeProfile()
    return ProgrammeProfile(**data)


def _first_broker_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def coalesce_programme_broker(broker: str | None, profile: dict[str, Any] | ProgrammeProfile | None) -> str:
    """Prefer the saved broker, then a legacy placing or closing broker name."""
    placing = ""
    closing = ""
    if isinstance(profile, dict):
        placing = _first_broker_text(profile.get("placing_broker"), profile.get("placingBroker"))
        closing = _first_broker_text(profile.get("closing_broker"), profile.get("closingBroker"))
    elif profile is not None:
        placing = _first_broker_text(getattr(profile, "placing_broker", None))
        closing = _first_broker_text(getattr(profile, "closing_broker", None))
    return _first_broker_text(broker) or placing or closing


def _sync_profile_broker_fields(profile: ProgrammeProfile, broker: str) -> ProgrammeProfile:
    """Keep the single saved broker on broker_group. Fill empty legacy aliases only."""
    saved = (broker or "").strip()
    profile.broker_group = saved
    if not _first_broker_text(profile.placing_broker):
        profile.placing_broker = saved or None
    if not _first_broker_text(profile.closing_broker):
        profile.closing_broker = saved or None
    return profile


def _contract_matches_search(contract: ContractFull, term: str) -> bool:
    needle = term.lower()
    haystacks = [
        contract.cedent_name,
        contract.programme_name,
        contract.broker,
        contract.programme_id,
        getattr(contract.profile, "placing_broker", None),
        getattr(contract.profile, "closing_broker", None),
    ]
    return any(needle in str(value or "").lower() for value in haystacks)


def _record_to_full(r: ContractRecord) -> ContractFull:
    direction = ContractDirection(r.direction)
    profile_data = _profile_payload(r.profile_json)
    profile = _profile_from_payload(profile_data)
    broker = coalesce_programme_broker(r.broker, profile_data) or (r.broker or "")
    graph = _graph_from_stored_json(r.graph_json, r.programme_id, r.programme_name)
    return ContractFull(
        programme_id=r.programme_id,
        chain_id=r.chain_id,
        prior_contract_id=r.prior_contract_id,
        cedent_name=r.cedent_name,
        programme_name=r.programme_name,
        treaty_year=r.treaty_year,
        renewal_period=r.renewal_period,
        office=r.office,
        underwriter=r.underwriter,
        secondary_underwriter=r.secondary_underwriter,
        broker=broker,
        fronting_carrier=r.fronting_carrier,
        collateral_cell=r.collateral_cell,
        status=ProgrammeStatus(r.status),
        direction=direction,
        is_hedge=is_hedge_direction(direction),
        is_inwards_retro=bool(getattr(r, "is_inwards_retro", False)) and not is_hedge_direction(direction),
        retro_eligible=_resolved_retro_eligible(r),
        structure=StructureType(r.structure),
        instrument=InstrumentType(r.instrument),
        placement=PlacementType(r.placement),
        inception_date=r.inception_date,
        expiry_date=r.expiry_date,
        portfolio_snapshot_date=getattr(r, "portfolio_snapshot_date", None),
        hours_clause=r.hours_clause,
        written_line=r.written_line if r.written_line is not None else 1.0,
        signed_line=r.signed_line,
        estimated_signed_line=getattr(r, "estimated_signed_line", None),
        limit=r.limit,
        attachment=r.attachment,
        deposit_premium=r.deposit_premium,
        rol=r.rol,
        # The stored column is the contract rate as typed. The blended figure is display only.
        brokerage_pct=blended_brokerage_pct(r, graph),
        contract_brokerage_pct=r.brokerage_pct,
        # The stored line columns are averages over the layers; the typed lines sit in the profile.
        contract_written_line=(
            profile.contract_written_line if profile.contract_written_line is not None else r.written_line
        ),
        contract_signed_line=(
            profile.contract_signed_line if profile.contract_signed_line is not None else r.signed_line
        ),
        contract_signed_line_set=profile.contract_signed_line_set,
        fronting_fee_pct=r.fronting_fee_pct,
        collateral_required=r.collateral_required,
        currency=r.currency,
        sim_set_id=r.sim_set_id,
        model_views=parse_model_views((getattr(r, "model_views_json", "[]") or "[]").replace("GL-CY-CY", "US-NE-WT")),
        active_model_view=getattr(r, "active_model_view", None) or None,
        exposure_eclipse_programme_id=r.exposure_eclipse_programme_id,
        watched_folder=getattr(r, "watched_folder", None),
        region_perils=_normalize_legacy_region_perils(r.region_perils_json),
        perils=_deserialize_peril_codes(r.perils_json),
        custom_tags=json.loads(r.custom_tags_json),
        uplift_set=_uplift_from_stored_json(r.uplift_set_json, r.programme_id),
        graph=graph,
        ilw_spec=json.loads(r.ilw_spec_json) if r.ilw_spec_json else None,
        profile=profile,
        version=r.version,
        content_hash=r.content_hash,
        updated_at=r.updated_at,
    )


def _resolve_ticked_sim_set_id(c: ContractFull) -> str:
    """Strictly respect ticked LOSS_SOURCE runs when explicitly configured on the graph."""
    from app.services.vendor_yelts import resolve_contract_model_selection

    sid, _ = resolve_contract_model_selection(c)
    return sid


def contract_to_programme_deal(
    c: ContractFull,
    *,
    requested_vendor: str | None = None,
    requested_sim_set_id: str | None = None,
    sim_store: Any = None,
) -> ProgrammeDeal:
    from app.services.vendor_yelts import resolve_contract_model_selection

    eff_sim_set_id, eff_vendor = resolve_contract_model_selection(
        c,
        sim_store=sim_store,
        requested_vendor=requested_vendor,
        requested_sim_set_id=requested_sim_set_id,
    )
    fallback_view = (
        c.active_model_view.value
        if hasattr(c.active_model_view, "value")
        else (str(c.active_model_view) if c.active_model_view else None)
    )
    return ProgrammeDeal(
        programme_id=c.programme_id,
        cedent_name=c.cedent_name,
        programme_name=c.programme_name,
        treaty_year=c.treaty_year,
        renewal_period=c.renewal_period,
        office=c.office,
        underwriter=c.underwriter,
        broker=c.broker,
        status=c.status,
        direction=c.direction,
        is_hedge=is_hedge_direction(c.direction),
        is_inwards_retro=bool(c.is_inwards_retro) and not is_hedge_direction(c.direction),
        retro_eligible=c.retro_eligible,
        structure=c.structure,
        instrument=c.instrument,
        inception_date=c.inception_date,
        expiry_date=c.expiry_date,
        portfolio_snapshot_date=c.portfolio_snapshot_date,
        currency=c.currency,
        sim_set_id=eff_sim_set_id,
        model_views=list(c.model_views or []),
        active_model_view=eff_vendor or fallback_view,
        uplift_set=c.uplift_set,
        graph=c.graph,
        written_line=c.written_line,
        signed_line=c.signed_line,
        estimated_signed_line=c.estimated_signed_line,
        # What a layer with no line of its own uses. Never the average over the layers.
        contract_written_line=contract_written_line(c),
        contract_signed_line=contract_signed_line(c),
        contract_signed_line_set=getattr(c, "contract_signed_line_set", None),
        deposit_premium=c.deposit_premium,
        limit=c.limit,
        rol=c.rol,
        # The deal carries the contract rate as typed: it is the fallback the rule function uses.
        brokerage_pct=contract_brokerage_rate(c),
        collateral_required=c.collateral_required,
        region_perils=c.region_perils,
        perils=c.perils,
        version=c.version,
    )



_LAYER_TYPES = {
    NodeType.OCC_XL: ("occLimit", "occAttachment"),
    NodeType.AGG_XL: ("aggLimit", "aggAttachment"),
    NodeType.ILW_OPTION: ("limit", "trigger"),
    NodeType.QUOTA_SHARE: ("aggCap", None),
    NodeType.AGG_QUOTA_SHARE: ("aggCap", None),
    NodeType.SURPLUS_SHARE: (None, None),
    NodeType.CASCADING_TOWER: (None, None),
}


def _opt_float(v) -> float | None:
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    return float(v)


def compute_weighted_rarc(layers: list[ContractLayer]) -> float | None:
    """Line-size-weighted average RARC (in percentage points) across layers with RARC set.

    Weighting hierarchy:
    1. Signed line size: ``limit * signed_line`` (our placed exposure in $M).
    2. Written line size: ``limit * written_line`` when total signed line size across RARC layers is 0.
    3. 100% layer limit: ``limit`` when both signed and written line sizes are 0.
    """
    with_rarc = [l for l in layers if l.rarc_pct is not None and (l.limit or 0.0) > 0]
    if not with_rarc:
        return None
    for weight_fn in (
        lambda l: (l.limit or 0.0) * (l.signed_line or 0.0),
        lambda l: (l.limit or 0.0) * l.written_line,
        lambda l: (l.limit or 0.0),
    ):
        total_w = sum(weight_fn(l) for l in with_rarc)
        if total_w > 0:
            return round(sum(weight_fn(l) * (l.rarc_pct or 0.0) for l in with_rarc) / total_w, 4)
    return None


def displayed_programme_rarc(
    graph: GraphSpec,
    *,
    deal_status: ProgrammeStatus | str,
    written_line: float = 1.0,
    signed_line: float = 1.0,
    programme_id: str | None = None,
) -> float | None:
    """Entered RARC on the layers that count in the deal total.

    The same layers as limit and premium: bound layers once the deal is Bound
    or Bound-for-ops, and open layers otherwise. A typed 0% stays 0%. A layer
    that does not count keeps its own typed rate and does not supply this
    figure. When none of the counting layers has a typed rate, the figure is
    not entered, and a stored profile default of 0 is not one.
    """
    nodes_by_id = {node.node_id: node for node in graph.nodes}
    layers = [
        layer
        for layer in graph_layers(
            graph,
            written_line if written_line is not None else 1.0,
            signed_line if signed_line is not None else 0.0,
            programme_id=programme_id,
            deal_status=deal_status,
        )
        if layer.node_id in nodes_by_id
        and layer_counts_in_bound_totals(deal_status, nodes_by_id[layer.node_id].params)
    ]
    return compute_weighted_rarc(layers)


def enrich_layers_with_loss_ratio(
    layers: list[ContractLayer],
    adjusted_nodes: list,
    programme_id: str,
) -> list[ContractLayer]:
    """Attach read-only modelled metrics from linked Pricing Output nodes to each ContractLayer."""
    pricing_by_layer: dict[str, object] = {}
    for m in adjusted_nodes:
        p = getattr(m, "pricing", None)
        if p is None or p.contract_id != programme_id:
            continue
        lid = getattr(p, "layer_id", None) or p.layer_node_id
        if lid and (lid not in pricing_by_layer or getattr(p, "source", "") == "LINKED"):
            pricing_by_layer[lid] = p
    node_by_id = {m.node_id: m for m in adjusted_nodes}
    for l in layers:
        if l.no_loss_data:
            l.expected_loss = None
            l.expected_profit = None
            l.loss_ratio = None
            continue
        p = pricing_by_layer.get(l.node_id)
        if p is not None:
            l.expected_loss = round(float(p.expected_loss), 6)
            l.expected_rip = round(float(p.expected_rip), 6)
            l.expected_profit = round(float(p.expected_profit), 6)
            l.loss_ratio = p.loss_ratio
            l.technical_price = getattr(p, "technical_price", None)
            l.rate_adequacy_pct = getattr(p, "rate_adequacy_pct", None)
            l.technical_assumptions = getattr(p, "technical_assumptions", None)
            l.technical_components = getattr(p, "technical_components", None)
            l.technical_assumptions_unset = bool(getattr(p, "technical_assumptions_unset", False))
            l.technical_price_note = getattr(p, "technical_price_note", None)
            l.margin_pct = getattr(p, "margin_pct", None)
            continue
        m = node_by_id.get(l.node_id)
        if m is not None:
            l.expected_loss = round(float(m.el), 6)
            l.expected_rip = round(float(m.expected_rip), 6)
            if m.elr is not None:
                l.loss_ratio = m.elr
            elif l.our_premium > 0:
                income = l.our_premium + (l.expected_rip or 0.0)
                l.loss_ratio = round(l.expected_loss / income, 6) if income > 0 else None
            else:
                l.loss_ratio = None
    return layers


def compute_programme_loss_ratio(
    layers: list[ContractLayer],
    adjusted_nodes: list,
    programme_id: str,
) -> float | None:
    """Programme-level Loss Ratio = sum(Adjusted EL) / sum(Our Deposit Premium + Expected RIP)."""
    enriched = enrich_layers_with_loss_ratio(
        [l.model_copy() for l in layers],
        adjusted_nodes,
        programme_id,
    )
    linked = [l for l in enriched if l.linked_pricing_node_id]
    active = linked if linked else enriched
    total_el = 0.0
    total_income = 0.0
    for l in active:
        if l.expected_loss is None or l.our_premium <= 0:
            continue
        total_el += l.expected_loss
        total_income += l.our_premium + (l.expected_rip or 0.0)
    return round(total_el / total_income, 6) if total_income > 0 else None


def graph_layers(
    graph: GraphSpec,
    default_written: float,
    default_signed: float | None,
    *,
    default_brokerage: float = 0.10,
    programme_id: str | None = None,
    pricing_link_map: dict[str, tuple[str, str, str | None, str | None]] | None = None,
    deal_status: ProgrammeStatus | str | None = None,
    sim_set_id: str | None = None,
    contracts: list | None = None,
    estimated_signed_line: float | None = None,
    deal_signed_line: float | None = None,
    is_hedge: bool = False,
    contract_signed_line_set: bool | None = None,
) -> list[ContractLayer]:
    """Financial-terms nodes of a programme graph presented as contract layers (limits at 100%).
    Each layer carries its own price, lines, brokerage and RARC; contract values are defaults.

    `default_brokerage` is the contract rate as typed. `is_hedge` says the deal buys protection;
    a hedge layer shows 0% brokerage and a net premium equal to its premium, as every profit
    screen prices it."""
    out: list[ContractLayer] = []
    used_codes: set[str] = set()
    assigned_codes: dict[str, str] = {}
    for node in graph.nodes:
        if node.node_type not in _LAYER_TYPES:
            continue
        raw = node.params.get("layerCode")
        code = str(raw).strip() if raw is not None else ""
        if code and code.lower() not in used_codes:
            used_codes.add(code.lower())
            assigned_codes[node.node_id] = code
    for node in graph.nodes:
        if node.node_type not in _LAYER_TYPES or node.node_id in assigned_codes:
            continue
        code = _next_layer_code(used_codes)
        used_codes.add(code.lower())
        assigned_codes[node.node_id] = code

    link_by_layer: dict[str, tuple[str, str, str | None, str | None]] = dict(pricing_link_map or {})
    if programme_id:
        nodes_by_id = {n.node_id: n for n in graph.nodes}
        for px in graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(px.params.get("contractId") or "").strip()
            lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            in_srcs = [nodes_by_id[e.source] for e in graph.edges if e.target == px.node_id and e.source in nodes_by_id]
            feeder_id = in_srcs[0].node_id if in_srcs else None
            feeder_label = " + ".join(s.label for s in in_srcs) if in_srcs else None
            if cid == programme_id and lid and lid not in link_by_layer:
                link_by_layer[lid] = (px.node_id, px.label, feeder_id, feeder_label)
            elif not cid and not px.params.get("unlinked") and feeder_id and feeder_id not in link_by_layer:
                if nodes_by_id[feeder_id].node_type in _LAYER_TYPES:
                    link_by_layer[feeder_id] = (px.node_id, px.label, feeder_id, feeder_label)

    # A canvas layer that only prices another programme stays off this list.
    # Keep a layer that a Pricing Output on this same deal still prices.
    foreign_feeders: set[str] = set()
    own_priced: set[str] = set()
    if programme_id:
        nodes_by_id = {n.node_id: n for n in graph.nodes}
        for px in graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(px.params.get("contractId") or "").strip()
            lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            if cid == programme_id and lid:
                own_priced.add(lid)
            elif not cid and not px.params.get("unlinked"):
                for edge in graph.edges:
                    if edge.target != px.node_id:
                        continue
                    src = nodes_by_id.get(edge.source)
                    if src is not None and src.node_type in _LAYER_TYPES:
                        own_priced.add(src.node_id)
            if not cid or cid == programme_id:
                continue
            for edge in graph.edges:
                if edge.target != px.node_id:
                    continue
                src = nodes_by_id.get(edge.source)
                if src is not None and src.node_type in _LAYER_TYPES:
                    foreign_feeders.add(src.node_id)
        foreign_feeders -= own_priced

    eff_default_signed = None if contract_signed_line_set is False else default_signed
    deal_view = SimpleNamespace(
        status=deal_status or ProgrammeStatus.QUOTED,
        signed_line=(0.0 if eff_default_signed is None else eff_default_signed) if deal_signed_line is None else deal_signed_line,
        written_line=default_written,
        contract_signed_line=eff_default_signed,
        contract_written_line=default_written,
        contract_signed_line_set=contract_signed_line_set,
        estimated_signed_line=estimated_signed_line,
        programme_id=programme_id or "",
        graph=graph,
    )

    for node in graph.nodes:
        if node.node_type not in _LAYER_TYPES:
            continue
        if node.node_id in foreign_feeders:
            continue
        p = node.params
        limit_key, attach_key = _LAYER_TYPES[node.node_type]
        editable = ["layerCode", "label", "depositPremium", "writtenLine", "estimatedSignedLine", "signedLine", "brokeragePct", "rarcPct"]
        if node.node_type == NodeType.CASCADING_TOWER:
            subs = p.get("layers", []) or []
            limit = sum(_opt_float(l.get("occLimit")) or 0.0 for l in subs) or None
            att_vals = [_opt_float(l.get("occAttachment")) for l in subs]
            attachment = min((a for a in att_vals if a is not None), default=None)
            premium = sum(_opt_float(l.get("depositPremium")) or 0.0 for l in subs)
            sub_signed = _opt_float(subs[0].get("placedShare")) if subs else None
            signed: float | None = eff_default_signed if sub_signed is None else sub_signed
            if not signed_line_only(deal_view):
                # What is signed so far, by limit: a tranche not signed yet adds nothing. Our share
                # of the tower, with estimates and written lines, is `our_share`.
                # A tranche whose line was cleared is not signed; one that never had the key follows the contract.
                lines = [
                    _opt_float(l.get("placedShare")) if "placedShare" in l else eff_default_signed for l in subs
                ]
                filled = [{**l, "placedShare": line or 0.0} for l, line in zip(subs, lines)]
                signed = (
                    cascade_participation(SimpleNamespace(params={"layers": filled}), 0.0)[0]
                    if any(line is not None for line in lines)
                    else None
                )
            editable = [f for f in editable if f != "depositPremium"]
        else:
            limit = _opt_float(p.get(limit_key)) if limit_key else None
            attachment = _opt_float(p.get(attach_key)) if attach_key else None
            premium = _opt_float(p.get("depositPremium")) or 0.0
            signed_val = _opt_float(p.get("placedShare"))
            # A line cleared on an open layer is "not signed", also where the contract has one (as `layer_share`).
            cleared = "placedShare" in p and not signed_line_only(deal_view, node)
            signed = eff_default_signed if signed_val is None and not cleared else signed_val
            if limit_key:
                editable += ["limit", "rol"]
            if attach_key:
                editable.append("attachment")
            if node.node_type == NodeType.OCC_XL:
                editable += ["reinstatements", "ripRate"]
        raw_written = _opt_float(p.get("writtenLine"))
        if raw_written is None:
            raw_written = _opt_float(p.get("authorizedLine"))
        written = raw_written if raw_written is not None else max(default_written, signed or 0.0)
        est_signed = _opt_float(p.get("estimatedSignedLine"))
        # Same rule function as every profit screen: own rate, else the contract rate, 0 on a hedge.
        brokerage = _node_brokerage_pct(node, is_hedge=is_hedge, default_brokerage=default_brokerage)
        if is_hedge:
            # A hedge pays no brokerage, so there is nothing to type here.
            editable = [f for f in editable if f != "brokeragePct"]
        rarc_pct = _opt_float(p.get("rarcPct"))
        hundred_limit, hundred_premium = layer_hundred(node)
        if hundred_limit is not None:
            limit = hundred_limit
        if node.node_type != NodeType.CASCADING_TOWER and hundred_premium is not None:
            premium = hundred_premium
        amount = layer_our_amount(deal_view, node)
        label = node.label
        # Not on a typed label: the editor shows that one as text to edit, and would save this with it.
        if signed is None and p.get("autoLabel") is not False and not signed_line_only(deal_view, node):
            label = f"{label} · not signed"
        rol = premium / limit if limit else None
        fallback_s = signed or 0.0
        our_premium = amount.our_premium if amount.our_premium is not None else premium * fallback_s
        our_limit = amount.our_limit if amount.our_limit is not None else (round(limit * fallback_s, 6) if limit else None)
        link_info = link_by_layer.get(node.node_id)
        out.append(
            ContractLayer(
                node_id=node.node_id,
                layer_id=node.node_id,
                programme_id=programme_id or "",
                layer_code=assigned_codes[node.node_id],
                label=label,
                node_type=node.node_type.value,
                limit=limit,
                attachment=attachment,
                deposit_premium=round(premium, 6),
                rol=round(rol, 6) if rol is not None else None,
                reinstatements=_opt_float(p.get("reinstatements")) if node.node_type == NodeType.OCC_XL else None,
                rip_rate=_opt_float(p.get("ripRate")) if node.node_type == NodeType.OCC_XL else None,
                written_line=written,
                estimated_signed_line=est_signed,
                signed_line=signed,
                our_limit=round(our_limit, 6) if our_limit is not None else None,
                our_premium=round(our_premium, 6),
                our_share=amount.share,
                brokerage_pct=brokerage,
                our_net_premium=round(our_premium * (1 - brokerage), 6),
                rarc_pct=rarc_pct,
                editable=editable,
                name=label_name(p, node.label),
                terms=node_terms(node.node_type, p),
                auto_label=p.get("autoLabel") is not False,
                has_linked_pricing_output=bool(link_info and link_info[2]),
                linked_pricing_node_id=link_info[0] if link_info else None,
                linked_pricing_label=link_info[1] if link_info else None,
                linked_feeder_node_id=link_info[2] if link_info else None,
                linked_feeder_label=link_info[3] if link_info else None,
                status=layer_status(p, deal_status or ProgrammeStatus.QUOTED).value,
                bind_block_reason=(
                    bind_block_reason(programme_id, graph, node, deal_status or ProgrammeStatus.QUOTED)
                    if programme_id
                    else None
                ),
                no_loss_data=(
                    layer_no_loss_data(
                        graph,
                        node.node_id,
                        sim_set_id=sim_set_id or "",
                        programme_id=programme_id or "",
                        contracts=contracts,
                    )
                    if sim_set_id is not None
                    else False
                ),
            )
        )
    return out


def contract_layers(c: ContractFull, *, all_contracts: list[ContractFull] | None = None) -> list[ContractLayer]:
    link_map: dict[str, tuple[str, str, str | None, str | None]] = {}
    if all_contracts:
        for other in all_contracts:
            nodes_by_id = {n.node_id: n for n in other.graph.nodes}
            for px in other.graph.nodes:
                if px.node_type != NodeType.PRICING_OUTPUT:
                    continue
                cid = str(px.params.get("contractId") or "").strip()
                lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
                if cid == c.programme_id and lid and lid not in link_map:
                    in_srcs = [nodes_by_id[e.source] for e in other.graph.edges if e.target == px.node_id and e.source in nodes_by_id]
                    feeder_id = in_srcs[0].node_id if in_srcs else None
                    feeder_label = " + ".join(s.label for s in in_srcs) if in_srcs else None
                    link_map[lid] = (px.node_id, px.label, feeder_id, feeder_label)
    return graph_layers(
        c.graph,
        contract_written_line(c),
        contract_signed_line(c),
        default_brokerage=contract_brokerage_rate(c),
        programme_id=c.programme_id,
        pricing_link_map=link_map,
        deal_status=c.status,
        sim_set_id=c.sim_set_id,
        contracts=all_contracts,
        estimated_signed_line=c.estimated_signed_line,
        deal_signed_line=c.signed_line,
        is_hedge=is_hedge_direction(c.direction),
        contract_signed_line_set=getattr(c, "contract_signed_line_set", None),
    )


def validate_global_layer_ids_unique(
    programme_id: str,
    graph: GraphSpec,
    all_contracts: list[ContractFull] | None = None,
    *,
    existing_graph_rows: list[tuple[str, str]] | None = None,
) -> None:
    """Enforce globally unique layer IDs across all programmes in the system."""
    seen_here: set[str] = set()
    layer_nodes = [n for n in graph.nodes if n.node_type in _LAYER_TYPES]
    for node in layer_nodes:
        nid = (node.node_id or "").strip()
        if not nid:
            raise ValueError("Every layer must have a non-empty unique layer ID")
        if nid in seen_here:
            raise ValueError(f"Duplicate layer ID '{nid}' within programme '{programme_id}'")
        seen_here.add(nid)

    other_layer_owners: dict[str, str] = {}
    if existing_graph_rows is not None:
        layer_type_vals = {t.value for t in _LAYER_TYPES}
        for other_pid, raw_g in existing_graph_rows:
            if other_pid == programme_id or not raw_g:
                continue
            try:
                gdict = json.loads(raw_g)
            except Exception:
                continue
            for n in gdict.get("nodes") or []:
                ntype = str(n.get("node_type") or n.get("nodeType") or "")
                nid = str(n.get("node_id") or n.get("nodeId") or "").strip()
                if ntype in layer_type_vals and nid:
                    other_layer_owners[nid] = other_pid
    elif all_contracts is not None:
        for other in all_contracts:
            if other.programme_id == programme_id:
                continue
            for node in other.graph.nodes:
                if node.node_type in _LAYER_TYPES and node.node_id:
                    other_layer_owners[node.node_id] = other.programme_id

    for nid in seen_here:
        owner = other_layer_owners.get(nid)
        if owner is not None:
            raise ValueError(
                f"Layer ID '{nid}' is already used by programme '{owner}'. "
                "Layer IDs must be globally unique across all programmes."
            )


def validate_layers_have_pricing_outputs_for_bind(
    programme_id: str,
    graph: GraphSpec,
    all_contracts: list[ContractFull],
) -> None:
    """Hard bind guard: every layer on a programme must have a linked Pricing Output node before binding."""
    layer_nodes = [n for n in graph.nodes if n.node_type in _LAYER_TYPES]
    if not layer_nodes:
        raise ValueError(
            f"Cannot bind programme '{programme_id}': no layers found. "
            "Add at least one layer with a linked Pricing Output node before binding."
        )

    linked_layers: set[str] = set()

    # Check Pricing Output nodes on this programme's graph
    nodes_by_id = {n.node_id: n for n in graph.nodes}
    for px in graph.nodes:
        if px.node_type != NodeType.PRICING_OUTPUT:
            continue
        in_edges = [e for e in graph.edges if e.target == px.node_id and e.source in nodes_by_id]
        if not in_edges:
            continue
        cid = str(px.params.get("contractId") or "").strip()
        lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
        if cid == programme_id and lid:
            linked_layers.add(lid)
        elif not cid and not px.params.get("unlinked"):
            for e in in_edges:
                if nodes_by_id[e.source].node_type in _LAYER_TYPES:
                    linked_layers.add(e.source)

    # Also check cross-programme explicit Pricing Output links pointing to this programme
    for other in all_contracts:
        if other.programme_id == programme_id:
            continue
        other_nodes = {n.node_id: n for n in other.graph.nodes}
        for px in other.graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(px.params.get("contractId") or "").strip()
            lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            if cid != programme_id or not lid:
                continue
            if any(e.target == px.node_id and e.source in other_nodes for e in other.graph.edges):
                linked_layers.add(lid)

    missing = [n for n in layer_nodes if n.node_id not in linked_layers]
    if missing:
        names = ", ".join(
            f"{str(n.params.get('layerCode') or '').strip() or n.node_id} ({n.label})"
            for n in missing
        )
        raise ValueError(
            f"Cannot bind programme: layer(s) {names} do not have a linked Pricing Output node. "
            "Link a Pricing Output node to every layer in Structuring Studio before binding."
        )


def _remap_cloned_graph_layer_ids(
    graph: GraphSpec,
    new_programme_id: str,
    *,
    src_programme_id: str | None = None,
    old_unique_code: str = "",
    new_unique_code: str = "",
) -> GraphSpec:
    """Remap layer and pricing-output node IDs on a cloned graph so they are globally unique to new_programme_id."""
    cloned = graph.model_copy(deep=True)
    id_map: dict[str, str] = {}
    layer_idx = 0
    for node in cloned.nodes:
        if node.node_type in _LAYER_TYPES:
            layer_idx += 1
            new_lyr_id = f"lyr-{new_programme_id}" if layer_idx == 1 else f"lyr-{new_programme_id}-{layer_idx}"
            id_map[node.node_id] = new_lyr_id
            node.node_id = new_lyr_id

    for node in cloned.nodes:
        if node.node_type == NodeType.PRICING_OUTPUT:
            p = dict(node.params)
            old_lid = str(p.get("layerNodeId") or p.get("layerId") or "").strip()
            new_lid = id_map.get(old_lid, old_lid)
            cid = str(p.get("contractId") or "").strip()
            if src_programme_id and cid == src_programme_id:
                p["contractId"] = new_programme_id
            if new_lid:
                p["layerNodeId"] = new_lid
                p["layerId"] = new_lid
            if old_unique_code and new_unique_code and isinstance(p.get("linkedLabel"), str):
                p["linkedLabel"] = p["linkedLabel"].replace(old_unique_code, new_unique_code)
            node.params = p
            if new_lid and new_lid != old_lid:
                new_px_id = f"px-{new_lid}"
                id_map[node.node_id] = new_px_id
                node.node_id = new_px_id
            elif not old_lid:
                # Legacy upstream pricing output: remap node_id based on incoming edge
                in_edge = next((e for e in cloned.edges if e.target == node.node_id and e.source in id_map), None)
                if in_edge is not None:
                    new_px_id = f"px-{id_map[in_edge.source]}"
                    id_map[node.node_id] = new_px_id
                    node.node_id = new_px_id

    for edge in cloned.edges:
        if edge.source in id_map:
            edge.source = id_map[edge.source]
        if edge.target in id_map:
            edge.target = id_map[edge.target]

    return cloned


def validate_pricing_links_one_to_one(
    programme_id: str,
    graph: GraphSpec,
    all_contracts: list[ContractFull],
) -> None:
    """Enforce strict 1:1 mapping between Pricing Output nodes and CMS contract layers across all contracts."""
    contracts_by_id: dict[str, ContractFull] = {c.programme_id: c for c in all_contracts}
    if programme_id in contracts_by_id:
        contracts_by_id[programme_id] = contracts_by_id[programme_id].model_copy(update={"graph": graph})

    # Collect (target_contract_id, target_layer_node_id) already linked by OTHER saved contracts
    other_claims: dict[tuple[str, str], tuple[str, str]] = {}
    for other in all_contracts:
        if other.programme_id == programme_id:
            continue
        owner_code = other.profile.unique_code or other.programme_id
        for px in other.graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(px.params.get("contractId") or "").strip()
            if not cid:
                continue
            target = contracts_by_id.get(cid)
            if target is None:
                continue
            t_layers = contract_layers(target)
            if not t_layers:
                continue
            wanted = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            if not wanted:
                continue
            t_layer = next((l for l in t_layers if l.node_id == wanted), None)
            if t_layer is None:
                continue
            other_claims[(cid, t_layer.node_id)] = (owner_code, px.label)

    seen_in_graph: dict[tuple[str, str], str] = {}
    for px in graph.nodes:
        if px.node_type != NodeType.PRICING_OUTPUT:
            continue
        cid = str(px.params.get("contractId") or "").strip()
        if not cid:
            continue
        target = contracts_by_id.get(cid)
        if target is None:
            raise ValueError(f"Pricing Output '{px.label}' links to unknown contract '{cid}'")
        t_layers = contract_layers(target)
        if not t_layers:
            raise ValueError(f"Contract '{target.profile.unique_code or cid}' has no CMS layers to link")
        wanted = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
        if wanted:
            t_layer = next((l for l in t_layers if l.node_id == wanted), None)
            if t_layer is None:
                raise ValueError(
                    f"Pricing Output '{px.label}' links to unknown layer '{wanted}' on contract '{target.profile.unique_code or cid}'"
                )
            px.params = {**px.params, "layerNodeId": t_layer.node_id, "layerId": t_layer.node_id}
        else:
            raise ValueError(
                f"Pricing Output '{px.label}' names contract '{target.profile.unique_code or cid}' "
                "but not which layer. Choose the layer before saving."
            )

        key = (cid, t_layer.node_id)
        layer_desc = f"{t_layer.layer_code} ({t_layer.name or t_layer.label})" if t_layer.layer_code else (t_layer.name or t_layer.label)
        target_code = target.profile.unique_code or cid
        if key in seen_in_graph:
            raise ValueError(
                f"CMS layer {layer_desc} on {target_code} is already linked to Pricing Output '{seen_in_graph[key]}'. "
                "Pricing Outputs must be 1:1 with contract layers."
            )
        if key in other_claims:
            owner_code, owner_label = other_claims[key]
            raise ValueError(
                f"CMS layer {layer_desc} on {target_code} is already linked to '{owner_label}' on {owner_code}. "
                "Unlink it there first — Pricing Outputs must be 1:1 with contract layers."
            )
        seen_in_graph[key] = px.label


def apply_layer_updates(
    graph: GraphSpec,
    updates: list[ContractLayerUpdate],
    *,
    programme_id: str = "",
    deal_status: ProgrammeStatus | str = ProgrammeStatus.QUOTED,
    is_hedge: bool = False,
) -> GraphSpec:
    ensure_layer_codes(graph, strict=False)
    nodes = {n.node_id: n for n in graph.nodes}
    for u in updates:
        node = nodes.get(u.node_id)
        if node is None or node.node_type not in _LAYER_TYPES:
            raise KeyError(f"Layer {u.node_id} not found on this programme")
        if u.status is not None:
            assert_layer_status_update(programme_id, graph, node, deal_status, u.status)
        for name, val in (
            ("Written line", u.written_line),
            ("Estimated signed line", u.estimated_signed_line),
            ("Signed line", u.signed_line),
        ):
            if val is not None and not 0.0 <= val <= 1.0:
                raise ValueError(f"{node.label}: {name} must be between 0% and 100%")
        if u.brokerage_pct is not None and not 0.0 <= u.brokerage_pct <= MAX_BROKERAGE_PCT:
            raise ValueError(f"{node.label}: brokerage must be between 0% and {MAX_BROKERAGE_PCT:.0%}")
        if is_hedge and u.brokerage_pct:
            raise ValueError(f"{node.label}: a hedge pays no brokerage, so a brokerage rate cannot be set on its layers")
        if u.rol is not None and not 0.0 <= u.rol <= 5.0:
            raise ValueError(f"{node.label}: ROL must be between 0% and 500%")
        if u.rarc_pct is not None and not -100.0 <= u.rarc_pct <= 500.0:
            raise ValueError(f"{node.label}: RARC must be between -100% and 500%")
        p = dict(node.params)
        p.pop("authorizedLine", None)
        p.pop("technicalRol", None)
        if u.layer_code is not None:
            code = u.layer_code.strip()
            if not code:
                raise ValueError(f"{node.label}: layer identifier is required")
            p["layerCode"] = code
        limit_key, attach_key = _LAYER_TYPES[node.node_type]
        if u.label is not None:
            if p.get("autoLabel") is False:
                if u.label.strip():
                    node.label = u.label.strip()
            else:
                p["labelName"] = u.label.strip()
        if node.node_type == NodeType.CASCADING_TOWER:
            if "signed_line" in u.model_fields_set:
                if u.signed_line is None:
                    p["layers"] = [{**l, "placedShare": None} for l in p.get("layers", []) or []]
                else:
                    p["layers"] = [{**l, "placedShare": u.signed_line} for l in p.get("layers", []) or []]
        else:
            if u.limit is not None and limit_key:
                if u.limit <= 0:
                    raise ValueError(f"{node.label}: limit must be greater than 0")
                p[limit_key] = u.limit
            if u.attachment is not None and attach_key:
                if u.attachment < 0:
                    raise ValueError(f"{node.label}: attachment must be 0 or more")
                p[attach_key] = u.attachment
            if u.deposit_premium is not None:
                if u.deposit_premium < 0:
                    raise ValueError(f"{node.label}: premium must be 0 or more")
                p["depositPremium"] = u.deposit_premium
            elif u.rol is not None and limit_key and p.get(limit_key):
                p["depositPremium"] = round(u.rol * float(p[limit_key]), 6)
            if u.reinstatements is not None and node.node_type == NodeType.OCC_XL:
                p["reinstatements"] = u.reinstatements
            if u.rip_rate is not None and node.node_type == NodeType.OCC_XL:
                p["ripRate"] = u.rip_rate
            if "signed_line" in u.model_fields_set:
                p["placedShare"] = u.signed_line
        if u.written_line is not None:
            p["writtenLine"] = u.written_line
        if "estimated_signed_line" in u.model_fields_set:
            if u.estimated_signed_line is None:
                p.pop("estimatedSignedLine", None)
            else:
                p["estimatedSignedLine"] = u.estimated_signed_line
        # Clearing layer brokerage (`null`) reverts the layer to inherit contract brokerage (`H-13.3`).
        if "brokerage_pct" in u.model_fields_set and not is_hedge:
            if u.brokerage_pct is None:
                p.pop("brokeragePct", None)
            else:
                p["brokeragePct"] = u.brokerage_pct
        if "rarc_pct" in u.model_fields_set:
            if u.rarc_pct is None:
                p.pop("rarcPct", None)
            else:
                p["rarcPct"] = u.rarc_pct
        if u.status is not None:
            p["status"] = u.status.value
        node.params = p
        node.label = smart_label(node.node_type, p, node.label)
    ensure_layer_codes(graph, strict=True)
    return graph


def contract_brokerage_rate(c: Any) -> float:
    """The contract rate as typed, read from a `ContractFull`.

    `ContractFull.brokerage_pct` is the blended display figure, so the fallback for a layer with
    no rate of its own must come from `contract_brokerage_pct`. An object built by hand without
    it has only the one number, and that number is used."""
    typed = getattr(c, "contract_brokerage_pct", None)
    if typed is None:
        typed = getattr(c, "brokerage_pct", 0.0)
    try:
        return float(typed or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _average_over_layers(graph: GraphSpec, value_of, weight_of) -> float | None:
    """Weighted average of a figure over the layers that carry one of their own. None when none does."""
    rows: list[tuple[float, float]] = []
    for node in graph.nodes:
        if node.node_type not in _LAYER_TYPES:
            continue
        value = value_of(node)
        if value is not None:
            rows.append((max(0.0, weight_of(node) or 0.0), float(value)))
    if not rows:
        return None
    total = sum(w for w, _ in rows)
    if total > 0:
        return round(sum(w * v for w, v in rows) / total, 6)
    return round(sum(v for _, v in rows) / len(rows), 6)


def _brokerage_from_layers(graph: GraphSpec) -> float | None:
    """Contract rate for a new deal whose rate was not sent: the premium-weighted rate of its layers."""
    return _average_over_layers(
        graph, lambda n: _opt_float((n.params or {}).get("brokeragePct")), lambda n: layer_hundred(n)[1]
    )


def _same_figure(a: float, b: float) -> bool:
    """Equal at the 6 decimals the API prints."""
    return abs(float(a) - float(b)) <= 5e-7


_LINE_FIELDS = {
    "written_line": {"field": "writtenLine", "typed_field": "contractWrittenLine"},
    "signed_line": {"field": "signedLine", "typed_field": "contractSignedLine"},
}

# A value this close to the average shown on screen may just be that average, rounded.
_NEAR_SHOWN = 0.005


def _typed_value_from_shown_field(value: float, *, typed: float, shown: float, field: str, typed_field: str) -> float | None:
    """Read an update to a field that shows an average of the layers as the typed contract figure.

    Returns the new typed figure, or None when the value is exactly what is already shown (a
    client saving back what it read), which changes nothing. Refuses a value that could be
    either: close to the average but not it, while the average is not the typed figure."""
    if _same_figure(value, typed):
        return float(value)
    if _same_figure(value, shown):
        return None
    if not _same_figure(shown, typed) and abs(float(value) - shown) < _NEAR_SHOWN:
        raise ValueError(
            f"{field} {float(value):.4%} is too close to the average over the layers ({shown:.4%}) to tell whether it "
            f"is a new contract figure or that average rounded. Send {typed_field} to set the contract figure."
        )
    return float(value)


def _rate_from_legacy_field(rec: ContractRecord, value: float, *, hedge_after: bool) -> float | None:
    """`brokeragePct` on an update, read as the typed contract rate. See `_typed_value_from_shown_field`.

    On a hedge the field always shows 0%, so a value sent there says nothing about the contract
    rate. It is refused unless it is the typed rate itself."""
    typed = float(rec.brokerage_pct or 0.0)
    if _same_figure(value, typed):
        return float(value)
    if hedge_after or is_hedge_direction(rec.direction):
        raise ValueError(
            "brokeragePct on a hedge only shows 0% and cannot set a rate. "
            "Send contractBrokeragePct to set the contract rate."
        )
    shown = blended_brokerage_pct(rec, _graph_from_stored_json(rec.graph_json, rec.programme_id, rec.programme_name))
    return _typed_value_from_shown_field(
        value, typed=typed, shown=shown, field="brokeragePct", typed_field="contractBrokeragePct"
    )


def contract_lines(rec: ContractRecord) -> tuple[float, float]:
    """(written, signed) line typed for the contract. Before the first layer save the columns hold them."""
    prof = _profile_payload(rec.profile_json)
    written = _opt_float(prof.get("contract_written_line"))
    signed = _opt_float(prof.get("contract_signed_line"))
    if written is None:
        written = float(rec.written_line) if rec.written_line is not None else 1.0
    if signed is None:
        signed = float(rec.signed_line) if rec.signed_line is not None else 0.0
    return written, signed


def _store_contract_lines(
    rec: ContractRecord,
    written: float,
    signed: float,
    *,
    signed_set: bool | None = None,
) -> None:
    prof = ProgrammeProfile(**json.loads(rec.profile_json)) if rec.profile_json else ProgrammeProfile()
    next_set = prof.contract_signed_line_set if signed_set is None else signed_set
    if (
        prof.contract_written_line == written
        and prof.contract_signed_line == signed
        and prof.contract_signed_line_set == next_set
    ):
        return
    prof.contract_written_line = written
    prof.contract_signed_line = signed
    prof.contract_signed_line_set = next_set
    rec.profile_json = prof.model_dump_json()


_LINE_PARAMS = {"written_line": "writtenLine", "signed_line": "placedShare"}


def _move_layers_with_contract_line(graph: GraphSpec, name: str, old: float, new: float) -> tuple[bool, bool]:
    """Give the contract's new line to the layers that hold its old one.

    Creating a deal writes the contract line into each layer that was sent without a line, so a
    layer that still holds that figure follows the contract. A layer with another line was set on
    its own and stays. Returns (a layer was changed, a layer takes its line from the contract)."""
    key = _LINE_PARAMS[name]
    changed = follows = False

    def moved(holder: dict[str, Any]) -> dict[str, Any]:
        nonlocal changed, follows
        own = _opt_float(holder.get(key))
        if own is None:
            follows = True
        elif _same_figure(own, old):
            changed = follows = True
            return {**holder, key: new}
        return holder

    for node in graph.nodes:
        if node.node_type not in _LAYER_TYPES:
            continue
        tranches = node.params.get("layers") if node.node_type == NodeType.CASCADING_TOWER else None
        if name == "signed_line" and tranches:
            node.params = {**node.params, "layers": [moved(t) for t in tranches]}
        else:
            node.params = moved(node.params)
        # The automatic layer name prints our share.
        node.label = smart_label(node.node_type, node.params, node.label)
    return changed, follows


def _assert_reads_back(rec: ContractRecord) -> None:
    """Refuse a save the contract list could not read back: one such row stops the list for everyone."""
    try:
        _record_to_full(rec).model_dump_json()
    except (ValueError, TypeError) as exc:
        raise ValueError("Not saved: a value in this deal cannot be stored as text or a number.") from exc


def _deal_collateral(deal: Any, line: float | None = None) -> float:
    """Our share of the contract's own limit less premium, on `line`, else on the line in use. A hedge
    posts none."""
    if is_hedge_direction(deal.direction):
        return 0.0
    share = (layer_share(deal)[0] or 0.0) if line is None else line
    return round(deployed_capital_m(deal.limit * share, deal.deposit_premium * share, is_hedge=False), 6)


def _record_line_view(rec: ContractRecord, graph: GraphSpec) -> SimpleNamespace:
    """The lines of a stored deal, as `layer_share` reads them."""
    written, signed = contract_lines(rec)
    return SimpleNamespace(
        status=rec.status,
        signed_line=rec.signed_line,
        estimated_signed_line=rec.estimated_signed_line,
        written_line=rec.written_line,
        contract_signed_line=signed,
        contract_written_line=written,
        contract_signed_line_set=False if signed_line_unset(rec) else None,
        graph=graph,
    )


def _layers_line_in_use(rec: ContractRecord, graph: GraphSpec) -> float | None:
    """The line of an open deal: the lines in use on the layers that count, weighted by limit.
    None for a bound or closed deal, and when no layer has a limit."""
    deal = _record_line_view(rec, graph)
    if signed_line_only(deal):
        return None
    nodes = {n.node_id: n for n in graph.nodes}
    sized = [l for l in _active_rollup_layers(rec, graph, check_loss_data=False) if (l.limit or 0.0) > 0]
    total = sum(l.limit for l in sized)
    if not total:
        return None
    return sum(l.limit * (layer_share(deal, nodes[l.node_id])[0] or 0.0) for l in sized) / total


def _layers_collateral(rec: ContractRecord, layers: list[ContractLayer], graph: GraphSpec) -> float:
    """Our share of limit less premium, layer by layer, on the line in use. A hedge posts none."""
    if is_hedge_direction(rec.direction):
        return 0.0
    deal = _record_line_view(rec, graph)
    nodes = {n.node_id: n for n in graph.nodes}
    total = 0.0
    for l in layers:
        tower = tower_amounts(deal, nodes[l.node_id])
        if tower is not None:
            total += deployed_capital_m(tower[4], tower[2], is_hedge=False)
            continue
        share = layer_share(deal, nodes[l.node_id])[0] or 0.0
        total += deployed_capital_m((l.limit or 0.0) * share, l.deposit_premium * share, is_hedge=False)
    return round(total, 6)


# Last blended rate per programme, with everything it was worked out from. Reading the book
# lists every contract many times a second; an unchanged contract reuses its figure.
_BLEND_MEMO: dict[str, tuple[tuple[Any, ...], float]] = {}


def blended_brokerage_pct(rec: ContractRecord, graph: GraphSpec) -> float:
    """Premium-weighted brokerage over the layers that count in the deal total. Display only.

    Each layer's rate comes from the one rule function (own rate, else the contract rate, 0 on a
    hedge). The result is worked out when a contract is read and is never written back, so
    it cannot leak into the contract rate. With no counted premium it is the rate a layer with
    no rate of its own would get."""
    inputs = (
        rec.graph_json,
        rec.brokerage_pct,
        str(rec.direction),
        str(rec.status),
        rec.written_line,
        rec.signed_line,
    )
    memo = _BLEND_MEMO.get(rec.programme_id)
    if memo is not None and memo[0] == inputs:
        return memo[1]
    value = _blended_brokerage_uncached(rec, graph)
    _BLEND_MEMO[rec.programme_id] = (inputs, value)
    return value


def _blended_brokerage_uncached(rec: ContractRecord, graph: GraphSpec) -> float:
    fallback = _node_brokerage_pct(
        None,
        is_hedge=is_hedge_direction(rec.direction),
        default_brokerage=rec.brokerage_pct,
    )
    try:
        layers = _active_rollup_layers(rec, graph, check_loss_data=False)
    except Exception:
        # A stored graph the layer list cannot read must not stop the contract from loading.
        # The figure is display only, so show the contract rate.
        return fallback
    premium = sum(l.deposit_premium for l in layers)
    if premium <= 0:
        return fallback
    return round(sum(l.deposit_premium * l.brokerage_pct for l in layers) / premium, 6)


def _active_rollup_layers(
    rec: ContractRecord,
    graph: GraphSpec,
    *,
    check_loss_data: bool = True,
) -> list[ContractLayer]:
    """Layers that count in the deal totals. `check_loss_data=False` skips the loss-file look-up
    for callers that only need premium and rates."""
    nodes_by_id = {n.node_id: n for n in graph.nodes}
    prof = _profile_payload(rec.profile_json)
    all_layers = [
        l for l in graph_layers(
            graph,
            *contract_lines(rec),
            default_brokerage=rec.brokerage_pct,
            programme_id=rec.programme_id,
            deal_status=rec.status,
            sim_set_id=rec.sim_set_id if check_loss_data else None,
            is_hedge=is_hedge_direction(rec.direction),
            contract_signed_line_set=prof.get("contract_signed_line_set", prof.get("contractSignedLineSet")),
        )
        if l.limit and layer_counts_in_bound_totals(
            rec.status,
            nodes_by_id[l.node_id].params if l.node_id in nodes_by_id else {},
        )
    ]
    linked_ids = {
        str(n.params.get("layerNodeId") or n.params.get("layerId") or "").strip()
        for n in graph.nodes
        if n.node_type == NodeType.PRICING_OUTPUT
        and str(n.params.get("contractId") or "").strip() == rec.programme_id
        and str(n.params.get("layerNodeId") or n.params.get("layerId") or "").strip()
    }
    return [l for l in all_layers if l.node_id in linked_ids] if linked_ids else all_layers


def _sync_profile_rarc_from_layers(
    rec: ContractRecord,
    layers: list[ContractLayer],
    *,
    clear_if_empty: bool = False,
) -> None:
    weighted_rarc = compute_weighted_rarc(layers)
    if weighted_rarc is None and not clear_if_empty:
        return
    prof = ProgrammeProfile(**json.loads(rec.profile_json)) if rec.profile_json else ProgrammeProfile()
    prof.rarc_total_pct = weighted_rarc if weighted_rarc is not None else 0.0
    rec.profile_json = prof.model_dump_json()


def _roll_up_layers(rec: ContractRecord, graph: GraphSpec, *, clear_rarc_if_empty: bool = False) -> None:
    """Programme totals follow the layers: summed 100% limit/premium, limit-weighted lines,
    and line-size-weighted RARC. When the graph has explicit Pricing
    Output -> CMS links for this programme, only those linked CMS layers roll up into contract
    totals (unlinked exploratory canvas layers stay out of the booked totals).

    The contract brokerage rate is NOT rolled up. It is what the user typed and it is the
    fallback for layers with no rate of their own, so a save must never replace it with an
    average. The blended rate shown on screens is worked out on read by `blended_brokerage_pct`.

    The typed lines are kept the same way: they are the fallback for layers with no line of
    their own, so they are stored apart (`contract_lines`) before the averages are written to
    the contract's line columns."""
    layers = _active_rollup_layers(rec, graph)
    total_limit = sum(l.limit or 0.0 for l in layers)
    if total_limit <= 0:
        return

    def by_limit(get) -> float:
        return round(sum((l.limit or 0) * get(l) for l in layers) / total_limit, 6)

    _store_contract_lines(rec, *contract_lines(rec))
    rec.limit = round(total_limit, 6)
    rec.deposit_premium = round(sum(l.deposit_premium for l in layers), 6)
    rec.rol = round(rec.deposit_premium / total_limit, 6)
    rec.written_line = by_limit(lambda l: l.written_line)
    rec.signed_line = by_limit(lambda l: l.signed_line or 0.0)
    attachments = [l.attachment for l in layers if l.attachment is not None]
    if attachments:
        rec.attachment = min(attachments)
    rec.collateral_required = _layers_collateral(rec, layers, graph)
    _sync_profile_rarc_from_layers(rec, layers, clear_if_empty=clear_rarc_if_empty)


def attach_bind_link(db, programme_id: str, manifest_id: str, created_at) -> None:
    """Point the deal at its bind event. Same session as the bind; no commit."""
    from app.db.models import LineageLinkRecord

    db.add(
        LineageLinkRecord(
            source_id=programme_id,
            target_id=manifest_id,
            link_type=LinkType.BOUND_AS.value,
            created_at=created_at,
        )
    )


class ContractStore:
    """SQLAlchemy-backed CMS Contract Ledger."""

    def __init__(self) -> None:
        self._write_lock = threading.RLock()

    def _locked_contract(self, db, programme_id: str):
        return db.get(ContractRecord, programme_id, with_for_update=True)

    def _migrate_legacy_cyber_records(self, db, default_sim_set_id: str, *, allow_demo_upgrade: bool) -> None:
        """Idempotently migrate pre-WT persisted databases containing retired `CY` / `GL-CY-CY` perils."""
        from app.db.models import (
            BusinessPlanRecord,
            ExposureDatabaseRecord,
            ExposureGeoRollupRecord,
            ExposureSnapshotRecord,
            LayerPerilElFitRecord,
            ProgrammeModelRecipeRecord,
            SubmissionDraftRecord,
        )

        changed_any = False
        all_recs = db.query(ContractRecord).all()

        # 1. If seeded demo deals prog-syn-022 / prog-syn-023 still carry legacy Cyber metadata, upgrade them to WT
        if allow_demo_upgrade:
            legacy_demo_targets = [
                r
                for r in all_recs
                if r.programme_id in ("prog-syn-022", "prog-syn-023")
                and (
                    "CY" in (r.perils_json or "")
                    or "GL-CY" in (r.region_perils_json or "")
                    or "cyber" in (r.cedent_name or "").lower()
                )
            ]
            if legacy_demo_targets:
                sim_files = _sim_loss_files(db)
                non_target_full = [
                    _record_to_full(r)
                    for r in all_recs
                    if r.programme_id not in ("prog-syn-022", "prog-syn-023")
                ]
                fresh_recs, fresh_notes = build_synthetic_book_records(
                    default_sim_set_id=default_sim_set_id,
                    base_loss_files=sim_files.get(default_sim_set_id, []),
                    ind_loss_files=sim_files.get(DEFAULT_INDUSTRY_SIM_SET_ID, []),
                    existing_contracts=non_target_full,
                    roll_up_layers_fn=_roll_up_layers,
                )
                fresh_by_id = {r.programme_id: r for r in fresh_recs}
                notes_by_prog = {n.programme_id: n for n in fresh_notes}
                for rec in legacy_demo_targets:
                    repl = fresh_by_id.get(rec.programme_id)
                    if repl is None:
                        continue
                    rec.cedent_name = repl.cedent_name
                    rec.programme_name = repl.programme_name
                    rec.office = repl.office
                    rec.underwriter = repl.underwriter
                    rec.broker = repl.broker
                    rec.structure = repl.structure
                    rec.limit = repl.limit
                    rec.attachment = repl.attachment
                    rec.deposit_premium = repl.deposit_premium
                    rec.rol = repl.rol
                    rec.written_line = repl.written_line
                    rec.signed_line = repl.signed_line
                    rec.brokerage_pct = repl.brokerage_pct
                    rec.region_perils_json = repl.region_perils_json
                    rec.perils_json = repl.perils_json
                    rec.custom_tags_json = repl.custom_tags_json
                    rec.uplift_set_json = repl.uplift_set_json
                    rec.graph_json = repl.graph_json
                    rec.profile_json = repl.profile_json
                    rec.content_hash = repl.content_hash
                    note = notes_by_prog.get(rec.programme_id)
                    if note is not None:
                        db.merge(note)
                    demo_db_names = [
                        f"DEMO_{rec.programme_id}",
                        f"DEMO_{rec.programme_id.upper().replace('-', '_')}",
                    ]
                    db.query(ExposureDatabaseRecord).filter(
                        (ExposureDatabaseRecord.programme_id == rec.programme_id)
                        | (ExposureDatabaseRecord.db_name.in_(demo_db_names))
                    ).delete(synchronize_session=False)
                    db.query(ExposureGeoRollupRecord).filter(
                        ExposureGeoRollupRecord.programme_id == rec.programme_id
                    ).delete(synchronize_session=False)
                    db.query(ExposureSnapshotRecord).filter(
                        ExposureSnapshotRecord.programme_id == rec.programme_id
                    ).delete(synchronize_session=False)
                    changed_any = True
                upgraded_ids = {r.programme_id for r in legacy_demo_targets}
                seed_pref = db.get(DeskPreferenceRecord, "demo_location_seed_v2")
                if seed_pref is not None and seed_pref.value_json:
                    try:
                        pref_obj = json.loads(seed_pref.value_json)
                        if isinstance(pref_obj, dict) and isinstance(pref_obj.get("done"), list):
                            filtered_done = [pid for pid in pref_obj["done"] if pid not in upgraded_ids]
                            if len(filtered_done) != len(pref_obj["done"]):
                                pref_obj["done"] = filtered_done
                                seed_pref.value_json = json.dumps(pref_obj)
                                changed_any = True
                    except Exception:
                        pass

        # 2. Sanitize any remaining CY / GL-CY-CY tokens on all contracts (including prog-syn-038 & custom deals)
        for rec in all_recs:
            raw_p = rec.perils_json or "[]"
            if '"CY"' in raw_p:
                rec.perils_json = json.dumps([p.value for p in _deserialize_peril_codes(raw_p)])
                changed_any = True
            raw_rp = rec.region_perils_json or "[]"
            if "CY" in raw_rp:
                rec.region_perils_json = json.dumps(_normalize_legacy_region_perils(raw_rp))
                changed_any = True
            if rec.graph_json and "CY" in rec.graph_json:
                g_obj, g_changed = _sanitize_cyber_in_obj(json.loads(rec.graph_json))
                if isinstance(g_obj, dict):
                    for n in g_obj.get("nodes") or []:
                        if isinstance(n, dict) and isinstance(n.get("label"), str) and "GL-CY-CY" in n["label"]:
                            n["label"] = n["label"].replace("GL-CY-CY", "US-NE-WT")
                            g_changed = True
                if g_changed:
                    rec.graph_json = json.dumps(g_obj)
                    changed_any = True
            if rec.uplift_set_json and "CY" in rec.uplift_set_json:
                u_obj, u_changed = _sanitize_cyber_in_obj(json.loads(rec.uplift_set_json))
                if u_changed:
                    rec.uplift_set_json = json.dumps(u_obj)
                    changed_any = True
            mv_raw = getattr(rec, "model_views_json", None)
            if mv_raw and "CY" in mv_raw:
                mv_obj, mv_changed = _sanitize_cyber_in_obj(json.loads(mv_raw))
                if mv_changed:
                    rec.model_views_json = json.dumps(mv_obj)
                    changed_any = True

        # 3. Clean auxiliary tables that could store retired CY / GL-CY-CY peril keys
        del_fits = (
            db.query(LayerPerilElFitRecord)
            .filter(LayerPerilElFitRecord.peril.in_(["CY", "GL-CY-CY"]))
            .delete(synchronize_session=False)
        )
        del_rolls = (
            db.query(ExposureGeoRollupRecord)
            .filter(ExposureGeoRollupRecord.peril == "CY")
            .delete(synchronize_session=False)
        )
        if del_fits or del_rolls:
            changed_any = True

        for srec in db.query(SimSetRecord).all():
            for attr in ("region_perils_json", "rp_keys_json", "loss_files_json"):
                val = getattr(srec, attr, None)
                if val and "CY" in val:
                    s_obj, s_changed = _sanitize_cyber_in_obj(json.loads(val))
                    if s_changed:
                        setattr(srec, attr, json.dumps(s_obj))
                        changed_any = True

        for edb in db.query(ExposureDatabaseRecord).all():
            if edb.portfolios_json and "CY" in edb.portfolios_json:
                e_obj, e_changed = _sanitize_cyber_in_obj(json.loads(edb.portfolios_json))
                if e_changed:
                    edb.portfolios_json = json.dumps(e_obj)
                    changed_any = True

        for rrec in db.query(ProgrammeModelRecipeRecord).all():
            for attr in ("peril_runs_json", "bound_snapshot_json"):
                val = getattr(rrec, attr, None)
                if val and "CY" in val:
                    r_obj, r_changed = _sanitize_cyber_in_obj(json.loads(val))
                    if r_changed:
                        setattr(rrec, attr, json.dumps(r_obj))
                        changed_any = True
            if rrec.peril_exposure_tiv_json and '"CY"' in rrec.peril_exposure_tiv_json:
                tiv_obj = json.loads(rrec.peril_exposure_tiv_json)
                if isinstance(tiv_obj, dict) and "CY" in tiv_obj:
                    cy_tiv = tiv_obj.pop("CY")
                    tiv_obj["WT"] = tiv_obj.get("WT", 0.0) + float(cy_tiv or 0.0)
                    rrec.peril_exposure_tiv_json = json.dumps(tiv_obj)
                    changed_any = True

        for bprec in db.query(BusinessPlanRecord).all():
            if bprec.spec_json and "CY" in bprec.spec_json:
                bp_obj, bp_changed = _sanitize_cyber_in_obj(json.loads(bprec.spec_json))
                if bp_changed:
                    bprec.spec_json = json.dumps(bp_obj)
                    changed_any = True

        for drec in db.query(SubmissionDraftRecord).all():
            if drec.extracted_json and "CY" in drec.extracted_json:
                d_obj, d_changed = _sanitize_cyber_in_obj(json.loads(drec.extracted_json))
                if d_changed:
                    drec.extracted_json = json.dumps(d_obj)
                    changed_any = True

        # Close the write either way. The two deletes above take SQLite's write lock also when they
        # match no row, and the start-up steps that follow write through their own session.
        if changed_any:
            db.commit()
        else:
            db.rollback()

    def ensure_seeded(self, default_sim_set_id: str) -> None:
        from app.exposure.stored_exposure import backfill_seeded_demo_flags, seed_demo_book_enabled

        need_post_seed_migrate = False
        need_post_seed_demo = False
        with get_session() as db:
            existing_ids = {r[0] for r in db.query(ContractRecord.programme_id).all()}
            if existing_ids:
                self._migrate_legacy_cyber_records(
                    db,
                    default_sim_set_id,
                    allow_demo_upgrade=seed_demo_book_enabled(),
                )
            if not seed_demo_book_enabled():
                # A customer install can start empty. An existing book is left as it is.
                if existing_ids:
                    _sync_issued_registry(db)
                    db.commit()
                    need_post_seed_migrate = True
            elif existing_ids:
                # Top up legacy 6-contract dev databases once without overriding user-modified books.
                if existing_ids.issubset(_LEGACY_CORE_SEED_IDS) and db.get(DeskPreferenceRecord, "synthetic_book_topup_v1") is None:
                    sim_files = _sim_loss_files(db)
                    existing_recs = db.query(ContractRecord).all()
                    existing_full = [_record_to_full(r) for r in existing_recs]
                    syn_recs, syn_notes = build_synthetic_book_records(
                        default_sim_set_id=default_sim_set_id,
                        base_loss_files=sim_files.get(default_sim_set_id, []),
                        ind_loss_files=sim_files.get(DEFAULT_INDUSTRY_SIM_SET_ID, []),
                        existing_contracts=existing_full,
                        roll_up_layers_fn=_roll_up_layers,
                    )
                    db.add_all(syn_recs)
                    for note in syn_notes:
                        db.merge(note)
                    db.flush()
                    # Refresh source lossFiles on legacy core ILW/UNL-retro graphs for expanded region-perils.
                    all_full = [_record_to_full(r) for r in db.query(ContractRecord).all()]
                    for rec in existing_recs:
                        if rec.programme_id not in ("prog-ilw-fl-wind-27", "prog-retro-unl-27"):
                            continue
                        graph = GraphSpec(**json.loads(rec.graph_json))
                        changed = False
                        for node in graph.nodes:
                            if node.node_type == NodeType.INDUSTRY_INDEX_SOURCE:
                                ind_id = str(node.params.get("simSetId") or DEFAULT_INDUSTRY_SIM_SET_ID).strip()
                                if ind_id in sim_files:
                                    node.params = {**node.params, "lossFiles": sim_files[ind_id]}
                                    changed = True
                            elif node.node_type == NodeType.PORTFOLIO_ROLLUP:
                                as_of = str(node.params.get("asOfDate") or rec.portfolio_snapshot_date or "2027-01-01").strip()
                                node.params = {
                                    **node.params,
                                    "lossFiles": _scoped_rollup_loss_files(
                                        node.params,
                                        as_of=as_of,
                                        all_contracts=all_full,
                                        programme_id=rec.programme_id,
                                        sim_set_id=default_sim_set_id,
                                    ),
                                }
                                changed = True
                        if changed:
                            graph.content_hash = canonical_hash({
                                "nodes": [n.model_dump() for n in graph.nodes],
                                "edges": [e.model_dump() for e in graph.edges],
                            })
                            rec.graph_json = graph.model_dump_json()
                    db.add(DeskPreferenceRecord(pref_key="synthetic_book_topup_v1", value_json="true"))
                    db.commit()
                _sync_issued_registry(db)
                db.commit()
                need_post_seed_migrate = True
                need_post_seed_demo = True
        if need_post_seed_migrate:
            # Run nested write sessions only after the outer session is closed (`H-13.4`).
            self.migrate_layer_bind_status()
            if need_post_seed_demo:
                backfill_seeded_demo_flags()
                from app.exposure.demo_locations import schedule_demo_location_seed

                schedule_demo_location_seed()
            return
        if not seed_demo_book_enabled():
            return
        with get_session() as db:
            for idx, prog in enumerate((
                _build_farmers_programme(default_sim_set_id),
                _build_pacific_eq_programme(default_sim_set_id),
                _build_eurowind_programme(default_sim_set_id),
            ), start=1):
                is_farmers = "farmers" in prog.programme_id
                is_pacific = "pacific" in prog.programme_id
                ee_id = "ee-prog-farmers-27" if is_farmers else ("ee-prog-pacific-27" if is_pacific else f"ee-{prog.programme_id}")
                profile = ProgrammeProfile(
                    unique_code=f"RL-{prog.treaty_year}-{idx:03d}",
                    program_code=f"PGM-{idx:03d}",
                    legal_entity="RoaringLion Re Transformer",
                    trading_unit="N.A. Property" if (is_farmers or is_pacific) else "International Property",
                    planning_class="Property CAT",
                    new_or_renewal="RENEWAL",
                    is_multi_year=False,
                    written_date="2026-11-18",
                    external_file_path=f"https://docs.internal/reinsurance/{prog.treaty_year}/{prog.programme_id}",
                    cedent_group=prog.cedent_name,
                    cedent_country="USA" if is_farmers else ("USA / JP" if is_pacific else "DE"),
                    cedent_credit_rating="AM Best A" if is_farmers else ("AM Best A-" if is_pacific else "S&P A+"),
                    broker_group=prog.broker,
                    closing_broker=prog.broker,
                    broker_contact="Lead Treaty Desk",
                    pricing_analyst="Cat Modeling Desk",
                    offered_line=prog.written_line,
                    estimated_signed_pct=1.0,
                    limit_basis="UNL",
                    claim_trigger="LOSSES_OCCURRING",
                    loss_event_type="1ST_LOSS",
                    reinstatement_basis="PRO_RATA_AMOUNT",
                    inuring_note="Underlying QS inures prior to 1st Cat XL" if is_farmers else "Clean occurrence tower",
                    economic_inflation_pct=3.5 if is_farmers else 2.5,
                    social_inflation_pct=1.2 if is_farmers else 0.0,
                    gearing_effect_pct=14.5 if is_farmers else 6.0,
                    rarc_exposure_pct=1.8 if is_farmers else 0.6,
                    rarc_layer_pct=-2.1 if is_farmers else 0.4,
                    rarc_price_pct=6.4 if is_farmers else (4.2 if is_pacific else 3.1),
                    rarc_total_pct=6.1 if is_farmers else (5.2 if is_pacific else 4.1),
                    prior_year_limit_m=round(prog.limit * 0.94, 2),
                    prior_year_premium_m=round(prog.deposit_premium * 0.91, 2),
                    prior_year_rol_pct=round(prog.rol * 94.0, 2),
                    prior_year_signed_line=prog.signed_line,
                )
                chash = canonical_hash(prog.model_dump())
                chain_key = "chain-prog-farmers-us" if is_farmers else f"chain-{prog.programme_id}"
                prior_id = "prog-farmers-us-26" if is_farmers else None
                rec = ContractRecord(
                    programme_id=prog.programme_id,
                    unique_code_key=profile.unique_code.strip().lower() or None,
                    chain_id=chain_key,
                    prior_contract_id=prior_id,
                    cedent_name=prog.cedent_name,
                    programme_name=prog.programme_name,
                    treaty_year=prog.treaty_year,
                    renewal_period=prog.renewal_period,
                    office=prog.office,
                    underwriter=prog.underwriter,
                    broker=prog.broker,
                    fronting_carrier="RoaringLion Re Transformer",
                    collateral_cell=f"Cell-{prog.renewal_period}",
                    status=prog.status.value,
                    direction=ContractDirection.ASSUMED.value,
                    structure=StructureType.OCC_XL.value,
                    instrument=InstrumentType.UNL.value,
                    placement=PlacementType.OPEN_MARKET.value,
                    inception_date=f"{prog.treaty_year}-01-01",
                    expiry_date=f"{prog.treaty_year}-12-31",
                    hours_clause=72,
                    written_line=prog.written_line,
                    signed_line=prog.signed_line,
                    limit=prog.limit,
                    attachment=80.0 if is_farmers else (70.0 if is_pacific else 45.0),
                    deposit_premium=prog.deposit_premium,
                    rol=prog.rol,
                    brokerage_pct=0.10,
                    fronting_fee_pct=0.02,
                    collateral_required=prog.collateral_required,
                    currency=prog.currency,
                    sim_set_id=prog.sim_set_id,
                    exposure_eclipse_programme_id=ee_id,
                    region_perils_json=json.dumps(prog.region_perils),
                    perils_json=json.dumps([p.value for p in prog.perils]),
                    custom_tags_json=json.dumps(["Peak" if "US-FL-WS" in prog.region_perils else "Diversifier"]),
                    uplift_set_json=prog.uplift_set.model_dump_json(),
                    graph_json=prog.graph.model_dump_json(),
                    profile_json=profile.model_dump_json(),
                    version=1,
                    content_hash=chash,
                )
                db.add(rec)
                if is_farmers:
                    prior_profile = ProgrammeProfile(
                        unique_code="RL-2026-001",
                        program_code="PGM-001",
                        legal_entity="RoaringLion Re Transformer",
                        trading_unit="N.A. Property",
                        planning_class="Property CAT",
                        new_or_renewal="RENEWAL",
                        written_date="2025-11-20",
                        cedent_group=prog.cedent_name,
                        cedent_country="USA",
                        cedent_credit_rating="AM Best A",
                        broker_group=prog.broker,
                        closing_broker=prog.broker,
                        broker_contact="Lead Treaty Desk",
                        pricing_analyst="Cat Modeling Desk",
                        offered_line=1.0,
                        estimated_signed_pct=1.0,
                        limit_basis="UNL",
                        claim_trigger="LOSSES_OCCURRING",
                        loss_event_type="1ST_LOSS",
                        reinstatement_basis="PRO_RATA_AMOUNT",
                        inuring_note="Underlying QS inures prior to 1st Cat XL",
                        economic_inflation_pct=3.0,
                        rarc_total_pct=4.5,
                    )
                    prior_uplift = prog.uplift_set.model_copy(
                        update={"uplift_set_id": "upl-farmers-us-26", "name": "Farmers US 2026 House Uplift"}
                    )
                    prior_graph = _remap_cloned_graph_layer_ids(
                        prog.graph.model_copy(
                            deep=True,
                            update={"graph_id": "grp-farmers-us-26", "name": "Farmers US Wind Tower 2026"},
                        ),
                        "prog-farmers-us-26",
                        src_programme_id=prog.programme_id,
                    )
                    for n in prior_graph.nodes:
                        if n.node_type in _LAYER_TYPES:
                            n.params = {**n.params, "rarcPct": 4.5}
                    prior_graph.content_hash = canonical_hash({
                        "nodes": [n.model_dump() for n in prior_graph.nodes],
                        "edges": [e.model_dump() for e in prior_graph.edges],
                    })
                    db.add(
                        ContractRecord(
                            programme_id="prog-farmers-us-26",
                            unique_code_key="rl-2026-001",
                            chain_id="chain-prog-farmers-us",
                            prior_contract_id=None,
                            cedent_name=prog.cedent_name,
                            programme_name="US Wind Occ + Agg Tower (2026 Expiring)",
                            treaty_year=2026,
                            renewal_period="J26",
                            office=prog.office,
                            underwriter=prog.underwriter,
                            broker=prog.broker,
                            fronting_carrier="RoaringLion Re Transformer",
                            collateral_cell="Cell-J26",
                            status=ProgrammeStatus.EXPIRED.value,
                            direction=ContractDirection.ASSUMED.value,
                            structure=StructureType.OCC_XL.value,
                            instrument=InstrumentType.UNL.value,
                            placement=PlacementType.OPEN_MARKET.value,
                            inception_date="2026-01-01",
                            expiry_date="2026-12-31",
                            hours_clause=72,
                            written_line=1.0,
                            signed_line=1.0,
                            limit=80.0,
                            attachment=75.0,
                            deposit_premium=17.6,
                            rol=0.22,
                            brokerage_pct=0.10,
                            fronting_fee_pct=0.02,
                            collateral_required=62.4,
                            currency=prog.currency,
                            sim_set_id=prog.sim_set_id,
                            exposure_eclipse_programme_id=ee_id,
                            region_perils_json=json.dumps(prog.region_perils),
                            perils_json=json.dumps([p.value for p in prog.perils]),
                            custom_tags_json=json.dumps(["Peak", "Expiring"]),
                            uplift_set_json=prior_uplift.model_dump_json(),
                            graph_json=prior_graph.model_dump_json(),
                            profile_json=prior_profile.model_dump_json(),
                            version=1,
                            content_hash=canonical_hash({"id": "prog-farmers-us-26", "year": 2026}),
                        )
                    )
                    db.add(
                        ContractNoteRecord(
                            note_id="note-seed-farmers-1",
                            programme_id=prog.programme_id,
                            cedent_name=prog.cedent_name,
                            author=prog.underwriter,
                            category="UNDERWRITING",
                            body="FL Wind house uplift +10% applied (Adjusted view). Attachment raised +5m YoY; risk-adjusted rate change +6.1% meets fund hurdle.",
                        )
                    )
            db.flush()

            # Seed the ~42 realistic synthetic clients/programmes in the same transaction
            sim_files = _sim_loss_files(db)
            core_full = [_record_to_full(r) for r in db.query(ContractRecord).all()]
            syn_recs, syn_notes = build_synthetic_book_records(
                default_sim_set_id=default_sim_set_id,
                base_loss_files=sim_files.get(default_sim_set_id, []),
                ind_loss_files=sim_files.get(DEFAULT_INDUSTRY_SIM_SET_ID, []),
                existing_contracts=core_full,
                roll_up_layers_fn=_roll_up_layers,
            )
            db.add_all(syn_recs)
            db.add_all(syn_notes)
            db.commit()

        # Seed a bound ILW hedge (auto-wired to Industry Loss Run) and a quoted UNL retro hedge
        # (auto-wired to our own UNL Portfolio Snapshot) so both live as regular Contracts programmes.
        existing = self.list_contracts()
        seed_lineage = LineageRegistry(persist=False)
        self.create_contract(
            ContractCreate(
                programme_id="prog-ilw-fl-wind-27",
                cedent_name="ILW Market Protection",
                programme_name="US FL Wind $40B Binary ILW",
                treaty_year=2027,
                renewal_period="J27",
                office="BDA",
                underwriter="Lead Underwriter",
                broker="Broker C",
                status=ProgrammeStatus.BOUND,
                direction=ContractDirection.EXTERNAL_RETRO,
                is_hedge=True,
                structure=StructureType.ILW,
                instrument=InstrumentType.INDUSTRY_INDEX,
                placement=PlacementType.PRIVATE,
                inception_date="2027-01-01",
                expiry_date="2027-12-31",
                limit=25.0,
                attachment=40.0,
                deposit_premium=3.5,
                rol=0.14,
                brokerage_pct=0.0,
                collateral_required=0.0,
                currency="USD",
                sim_set_id=DEFAULT_INDUSTRY_SIM_SET_ID,
                exposure_eclipse_programme_id="ee-prog-ilw-fl-wind-27",
                region_perils=["US-FL-WS"],
                perils=[PerilCode.WS],
                custom_tags=["ILW", "Hedge", "FL Wind"],
                ilw_spec={
                    "industrySimSetId": DEFAULT_INDUSTRY_SIM_SET_ID,
                    "regionPerils": ["US-FL-WS"],
                    "triggerType": "BINARY",
                    "triggerBn": 40.0,
                    "limitM": 25.0,
                    "rol": 0.14,
                    "direction": "EXTERNAL_RETRO",
                },
                profile=ProgrammeProfile(
                    unique_code="RL-2027-004",
                    program_code="PGM-004",
                    legal_entity="RoaringLion Re Transformer",
                    trading_unit="Retro & Hedging",
                    planning_class="ILW Hedge",
                    new_or_renewal="NEW",
                    written_date="2026-11-22",
                    cedent_group="RoaringLion Cat Fund (Ceded)",
                    cedent_country="BMU",
                    cedent_credit_rating="Collateralized",
                    broker_group="Broker C",
                    limit_basis="INDUSTRY_INDEX",
                    inuring_note="PCS Florida Wind industry loss warranty hedging peak FL tail.",
                    rarc_total_pct=-2.5,
                ),
            ),
            seed_lineage,
            _existing_contracts=existing,
            _enforce_license=False,
        )
        self.create_contract(
            ContractCreate(
                programme_id="prog-retro-unl-27",
                cedent_name="RoaringLion UNL Book",
                programme_name="Whole-Account UNL Retro XL",
                treaty_year=2027,
                renewal_period="J27",
                office="BDA",
                underwriter="Lead Underwriter",
                broker="Broker A",
                status=ProgrammeStatus.QUOTED,
                direction=ContractDirection.EXTERNAL_RETRO,
                is_hedge=True,
                structure=StructureType.OCC_XL,
                instrument=InstrumentType.UNL,
                placement=PlacementType.PRIVATE,
                inception_date="2027-01-01",
                expiry_date="2027-12-31",
                portfolio_snapshot_date="2027-01-01",
                written_line=1.0,
                signed_line=1.0,
                limit=35.0,
                attachment=45.0,
                deposit_premium=3.5,
                rol=0.10,
                brokerage_pct=0.0,
                collateral_required=0.0,
                currency="USD",
                sim_set_id=default_sim_set_id,
                exposure_eclipse_programme_id="ee-prog-retro-unl-27",
                region_perils=[],
                perils=[PerilCode.WS, PerilCode.EQ],
                custom_tags=["Retro", "Hedge", "UNL"],
                profile=ProgrammeProfile(
                    unique_code="RL-2027-005",
                    program_code="PGM-005",
                    legal_entity="RoaringLion Re Transformer",
                    trading_unit="Retro & Hedging",
                    planning_class="UNL Retrocession",
                    new_or_renewal="NEW",
                    written_date="2026-11-24",
                    cedent_group="RoaringLion Cat Fund (Ceded)",
                    cedent_country="BMU",
                    cedent_credit_rating="AM Best A",
                    broker_group="Broker A",
                    limit_basis="UNL",
                    inuring_note="Occurrence retrocession attaching over our own bound UNL portfolio snapshot as of 2027-01-01.",
                    rarc_total_pct=-1.0,
                ),
            ),
            seed_lineage,
            _existing_contracts=existing,
            _enforce_license=False,
        )
        with get_session() as db:
            _sync_issued_registry(db)
        self.migrate_layer_bind_status()
        backfill_seeded_demo_flags()
        if seed_demo_book_enabled():
            from app.exposure.demo_locations import schedule_demo_location_seed

            schedule_demo_location_seed()

    def migrate_layer_bind_status(self) -> None:
        """Write layer status onto existing graphs. Safe to run on every startup."""
        with get_session() as db:
            changed_any = False
            for rec in db.query(ContractRecord).all():
                graph = GraphSpec(**json.loads(rec.graph_json))
                if migrate_bound_deal_layers(rec.programme_id, graph, rec.status):
                    rec.graph_json = graph.model_dump_json()
                    _roll_up_layers(rec, graph)
                    changed_any = True
            if changed_any:
                db.commit()

    def count_all_contracts(self) -> int:
        """Fast SQL count of all stored programmes without deserializing graph/profile JSON."""
        with get_session() as db:
            return int(db.query(ContractRecord).count())

    def count_customer_contracts(self) -> int:
        """Fast SQL count of non-demo customer programmes (excludes startup seeded_demo rows)."""
        with get_session() as db:
            return int(db.query(ContractRecord).filter(ContractRecord.seeded_demo.is_(False)).count())

    def list_contracts(
        self,
        *,
        status: ProgrammeStatus | None = None,
        direction: ContractDirection | None = None,
        underwriter: str | None = None,
        office: str | None = None,
        renewal_period: str | None = None,
        search: str | None = None,
    ) -> list[ContractFull]:
        with get_session() as db:
            q = db.query(ContractRecord)
            if status:
                q = q.filter(ContractRecord.status == status.value)
            if direction:
                q = q.filter(ContractRecord.direction == direction.value)
            if underwriter:
                q = q.filter(ContractRecord.underwriter == underwriter)
            if office:
                q = q.filter(ContractRecord.office == office)
            if renewal_period:
                q = q.filter(ContractRecord.renewal_period == renewal_period)
            recs = q.order_by(ContractRecord.updated_at.desc()).all()
            out = [_record_to_full(r) for r in recs]
            if search:
                out = [c for c in out if _contract_matches_search(c, search)]
            return out

    def query_contracts(
        self,
        *,
        statuses: Iterable[ProgrammeStatus] | None = None,
        programme_ids: Iterable[str] | None = None,
        exclude_structures: Iterable[StructureType] = (),
        search: str | None = None,
        order_by: Literal["RECENT", "NAME"] = "RECENT",
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[list[ContractFull], int]:
        """Filter, search and page contracts in SQL. Returns (page, total rows matching the filters).

        `statuses` / `programme_ids` of None mean "no filter"; an empty collection matches nothing.
        """
        status_values = None if statuses is None else sorted({s.value for s in statuses})
        id_values = None if programme_ids is None else sorted(set(programme_ids))
        if status_values == [] or id_values == []:
            return [], 0
        with get_session() as db:
            q = db.query(ContractRecord)
            if status_values is not None:
                q = q.filter(ContractRecord.status.in_(status_values))
            if id_values is not None:
                q = q.filter(ContractRecord.programme_id.in_(id_values))
            excluded = [s.value for s in exclude_structures]
            if excluded:
                q = q.filter(ContractRecord.structure.notin_(excluded))
            term = (search or "").strip()
            if order_by == "NAME":
                q = q.order_by(ContractRecord.cedent_name, ContractRecord.programme_name, ContractRecord.programme_id)
            else:
                q = q.order_by(ContractRecord.updated_at.desc(), ContractRecord.programme_id)
            if term:
                # Search after coalescing so a blank stored broker still matches placing/closing names.
                # `_` and `%` stay literal, matching the previous escaped ILIKE behaviour.
                rows = [c for c in (_record_to_full(r) for r in q.all()) if _contract_matches_search(c, term)]
                total = len(rows)
                if offset:
                    rows = rows[offset:]
                if limit is not None:
                    rows = rows[:limit]
                return rows, total
            total = q.count()
            if offset:
                q = q.offset(offset)
            if limit is not None:
                q = q.limit(limit)
            return [_record_to_full(r) for r in q.all()], total

    def count_by_status(self, *, exclude_structures: Iterable[StructureType] = ()) -> dict[ProgrammeStatus, int]:
        """Number of contracts per status, counted in SQL."""
        with get_session() as db:
            q = db.query(ContractRecord.status, func.count(ContractRecord.programme_id))
            excluded = [s.value for s in exclude_structures]
            if excluded:
                q = q.filter(ContractRecord.structure.notin_(excluded))
            return {ProgrammeStatus(status): int(n) for status, n in q.group_by(ContractRecord.status).all()}

    def optimizer_universe_currency(self, statuses: Iterable[ProgrammeStatus]) -> str:
        """Book currency of the whole optimizer book for these statuses. Column-only SQL.

        The book is every non-ILW programme in the statuses plus the ILW hedges already bought.
        """
        from app.services.currency import book_currency

        wanted = list(statuses)
        held = [s.value for s in wanted if s in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS)]
        hedges = [d.value for d in ContractDirection if is_hedge_direction(d)]
        with get_session() as db:
            rows = (
                db.query(ContractRecord.currency)
                .filter(
                    ContractRecord.status.in_([s.value for s in wanted]),
                    or_(
                        ContractRecord.structure != StructureType.ILW.value,
                        and_(ContractRecord.status.in_(held), ContractRecord.direction.in_(hedges)),
                    ),
                )
                .distinct()
                .all()
            )
        return book_currency(row[0] for row in rows)

    def summarize_optimizer_universe(
        self,
        *,
        statuses: Iterable[ProgrammeStatus],
        link_target_statuses: Iterable[ProgrammeStatus],
        exclude_structures: Iterable[StructureType] = (StructureType.ILW,),
        target_currency: str | None = None,
    ) -> dict[str, object]:
        """Lightweight column-only SQL summary of auto-calculated Deployed Capital and max 1x limits.

        Respects selective Pricing Output rollup (including cross-contract links) and currency rules
        without hydrating full ContractFull / UpliftSet / ProgrammeProfile objects or running YELT.
        """
        status_vals = [s.value for s in statuses]
        if not status_vals:
            return {
                "deployed_capital_m": 0.0,
                "max_layer_limit_1x_m": 0.0,
                "max_layer_label": "",
                "max_cedent_limit_1x_m": 0.0,
                "max_cedent_name": "",
            }
        excluded = [s.value for s in exclude_structures]
        layer_type_vals = {t.value for t in _LAYER_TYPES}

        def _nid(n: dict) -> str:
            return str(n.get("node_id") or n.get("nodeId") or "")

        def _ntype(n: dict) -> str:
            return str(n.get("node_type") or n.get("nodeType") or "")

        def _extract_layer_nodes(graph_dict: dict) -> dict[str, dict]:
            return {
                _nid(n): n
                for n in (graph_dict.get("nodes") or [])
                if _ntype(n) in layer_type_vals
            }

        def _node_terms_1x(node: dict, fallback_limit: float, lines: SimpleNamespace) -> tuple[float, float, float, float, str]:
            from app.services.our_share import tower_amounts

            ntype = _ntype(node)
            p = node.get("params") or {}
            node_ns = SimpleNamespace(params=p, node_type=ntype)
            if ntype == NodeType.CASCADING_TOWER.value:
                subs = [l for l in (p.get("layers") or []) if isinstance(l, dict)]
                lim1x = sum(_opt_float(l.get("occLimit")) or 0.0 for l in subs) or fallback_limit
                prem1x = sum(_opt_float(l.get("depositPremium")) or 0.0 for l in subs)
                tw = tower_amounts(lines, node_ns)
                if tw is not None:
                    our_lim, our_prem = float(tw[4]), float(tw[2])
                    return float(lim1x), float(prem1x), our_lim, our_prem, str(node.get("label") or "")
            else:
                lim1x = fallback_limit
                for key in ("occLimit", "aggLimit", "limit", "aggCap"):
                    v = _opt_float(p.get(key))
                    if v is not None:
                        lim1x = v
                        break
                prem1x = _opt_float(p.get("depositPremium")) or 0.0
            share = max(0.0, float(layer_share(lines, node_ns)[0] or 0.0))
            return float(lim1x), float(prem1x), float(lim1x) * share, float(prem1x) * share, str(node.get("label") or "")

        with get_session() as db:
            cols = (
                ContractRecord.programme_id,
                ContractRecord.cedent_name,
                ContractRecord.direction,
                ContractRecord.currency,
                ContractRecord.signed_line,
                ContractRecord.estimated_signed_line,
                ContractRecord.written_line,
                ContractRecord.status,
                ContractRecord.limit,
                ContractRecord.graph_json,
                ContractRecord.profile_json,
            )

            def _lines(
                signed: float | None,
                estimated: float | None,
                written: float | None,
                status: str,
                pjson: str | None,
                gdict: dict,
            ) -> SimpleNamespace:
                prof = _profile_payload(pjson)
                cw = _opt_float(prof.get("contract_written_line"))
                cs = _opt_float(prof.get("contract_signed_line"))
                cs_set = prof.get("contract_signed_line_set", prof.get("contractSignedLineSet"))
                return SimpleNamespace(
                    signed_line=float(signed or 0.0),
                    estimated_signed_line=estimated,
                    written_line=written,
                    contract_written_line=written if cw is None else cw,
                    contract_signed_line=(None if cs_set is False else (float(signed or 0.0) if cs is None else cs)),
                    contract_signed_line_set=cs_set,
                    status=status,
                    graph=SimpleNamespace(
                        nodes=[
                            SimpleNamespace(node_type=_ntype(n), params=n.get("params") or {})
                            for n in (gdict.get("nodes") or [])
                        ]
                    ),
                )

            q = db.query(*cols).filter(ContractRecord.status.in_(status_vals))
            if excluded:
                q = q.filter(ContractRecord.structure.notin_(excluded))
            rows = q.all()

            parsed: dict[str, tuple[str, str, str, SimpleNamespace, float, dict]] = {}
            linked_ids: set[str] = set()
            for pid, ced, direction, currency, signed, est, written, status, limit, gjson, pjson in rows:
                gdict = json.loads(gjson) if gjson else {}
                parsed[pid] = (ced, direction, currency, _lines(signed, est, written, status, pjson, gdict), float(limit or 0.0), gdict)
                for n in gdict.get("nodes") or []:
                    if _ntype(n) == NodeType.PRICING_OUTPUT.value:
                        cid = str((n.get("params") or {}).get("contractId") or "").strip()
                        if cid and cid not in parsed:
                            linked_ids.add(cid)

            target_map = dict(parsed)
            missing_ids = linked_ids - set(target_map)
            if missing_ids:
                lt_vals = [s.value for s in link_target_statuses]
                tq = db.query(*cols).filter(ContractRecord.programme_id.in_(missing_ids))
                if lt_vals:
                    tq = tq.filter(ContractRecord.status.in_(lt_vals))
                if excluded:
                    tq = tq.filter(ContractRecord.structure.notin_(excluded))
                for pid, ced, direction, currency, signed, est, written, status, limit, gjson, pjson in tq.all():
                    gdict = json.loads(gjson) if gjson else {}
                    target_map[pid] = (
                        ced,
                        direction,
                        currency,
                        _lines(signed, est, written, status, pjson, gdict),
                        float(limit or 0.0),
                        gdict,
                    )

        claimed: set[tuple[str, str]] = set()
        legacy_pids: list[str] = []
        # (ced, label, currency, lim1x, prem1x, our_lim, our_prem, is_hedge)
        rolled_layers: list[tuple[str, str, str, float, float, float, float, bool]] = []

        for pid, (_, _, _, _, _, gdict) in parsed.items():
            nodes = gdict.get("nodes") or []
            explicit = any(
                _ntype(n) == NodeType.PRICING_OUTPUT.value
                and (str((n.get("params") or {}).get("contractId") or "").strip() or (n.get("params") or {}).get("unlinked") is True)
                for n in nodes
            )
            if not explicit:
                legacy_pids.append(pid)
                continue
            for n in nodes:
                if _ntype(n) != NodeType.PRICING_OUTPUT.value:
                    continue
                p = n.get("params") or {}
                cid = str(p.get("contractId") or "").strip()
                if not cid or cid not in target_map:
                    continue
                t_ced, t_dir, t_cur, t_lines, t_lim, t_graph = target_map[cid]
                t_layers = _extract_layer_nodes(t_graph)
                if not t_layers:
                    continue
                wanted = str(p.get("layerNodeId") or "").strip()
                t_node = t_layers.get(wanted) or next(iter(t_layers.values()))
                if not layer_counts_in_bound_totals(t_lines.status, t_node.get("params") or {}):
                    continue
                key = (cid, _nid(t_node))
                if key in claimed:
                    continue
                claimed.add(key)
                lim1x, prem1x, our_lim, our_prem, lbl = _node_terms_1x(t_node, t_lim, t_lines)
                rolled_layers.append((t_ced, lbl, t_cur, lim1x, prem1x, our_lim, our_prem, is_hedge_direction(t_dir)))

        for pid in legacy_pids:
            ced, direction, cur, lines, lim, gdict = parsed[pid]
            h_flag = is_hedge_direction(direction)
            for lid, node in _extract_layer_nodes(gdict).items():
                if (pid, lid) in claimed:
                    continue
                if not layer_counts_in_bound_totals(lines.status, node.get("params") or {}):
                    continue
                lim1x, prem1x, our_lim, our_prem, lbl = _node_terms_1x(node, lim, lines)
                rolled_layers.append((ced, lbl, cur, lim1x, prem1x, our_lim, our_prem, h_flag))

        # Never add two currencies one-for-one: each layer is converted to the book currency first.
        from app.services.currency import book_currency, fx_rate

        target = target_currency or book_currency(cur for _, _, cur, _, _, _, _, _ in rolled_layers)

        u_deployed = 0.0
        u_max_layer = 0.0
        u_max_layer_label = ""
        u_cedent_totals: dict[str, float] = {}
        for ced, lbl, cur, lim1x, prem1x, our_lim, our_prem, h_flag in rolled_layers:
            rate = fx_rate(cur or target, target)
            lim1x, our_lim, our_prem = lim1x * rate, our_lim * rate, our_prem * rate
            u_deployed += deployed_capital_m(our_lim, our_prem, is_hedge=h_flag)
            if not h_flag:
                if lim1x > u_max_layer:
                    u_max_layer = lim1x
                    u_max_layer_label = f"{ced} · {lbl}"
                u_cedent_totals[ced] = u_cedent_totals.get(ced, 0.0) + lim1x

        if u_cedent_totals:
            u_max_cedent_name, u_max_cedent = max(u_cedent_totals.items(), key=lambda kv: kv[1])
        else:
            u_max_cedent_name, u_max_cedent = "", 0.0

        return {
            "deployed_capital_m": round(u_deployed, 2),
            "max_layer_limit_1x_m": round(u_max_layer, 2),
            "max_layer_label": u_max_layer_label,
            "max_cedent_limit_1x_m": round(u_max_cedent, 2),
            "max_cedent_name": u_max_cedent_name,
        }

    def get_contract(self, programme_id: str) -> ContractFull | None:
        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            return _record_to_full(rec) if rec else None

    def create_contract(
        self,
        payload: ContractCreate,
        lineage: LineageRegistry,
        *,
        _existing_contracts: list[ContractFull] | None = None,
        session: Any | None = None,
        commit: bool = True,
        record_lineage: bool = True,
        allow_empty_layers: bool = False,
        _enforce_license: bool = True,
    ) -> ContractFull:
        direction = payload.direction
        if payload.is_hedge is True and not is_hedge_direction(direction):
            direction = ContractDirection.EXTERNAL_RETRO
        elif payload.is_hedge is False and is_hedge_direction(direction):
            direction = ContractDirection.ASSUMED

        structure = payload.structure
        instrument = payload.instrument
        sim_set_id = (payload.sim_set_id or "").strip()
        if is_ilw_programme(structure, instrument):
            structure = StructureType.ILW
            instrument = InstrumentType.INDUSTRY_INDEX
            # An ILW prices the industry loss catalogue, which is a reference file,
            # not the cedent's own YELT. A blank id selects that catalogue.
            if not sim_set_id or sim_set_id == "sim-synth-cat-v1-100k":
                sim_set_id = DEFAULT_INDUSTRY_SIM_SET_ID
        elif is_unl_retro_hedge(direction, structure, instrument) and not sim_set_id:
            # The UNL snapshot is indexed on the house catalogue. The hedge does not
            # invent a cedent loss file; it reads the in-force book.
            sim_set_id = "sim-synth-cat-v1-100k"

        snapshot_date = payload.portfolio_snapshot_date
        if is_unl_retro_hedge(direction, structure, instrument) and not snapshot_date:
            snapshot_date = payload.inception_date or f"{payload.treaty_year}-01-01"

        owns_session = session is None
        with self._write_lock:
            db = session if session is not None else get_session()
            return self._create_contract_locked(
                db=db,
                owns_session=owns_session,
                payload=payload,
                lineage=lineage,
                direction=direction,
                structure=structure,
                instrument=instrument,
                sim_set_id=sim_set_id,
                snapshot_date=snapshot_date,
                _existing_contracts=_existing_contracts,
                commit=commit,
                record_lineage=record_lineage,
                allow_empty_layers=allow_empty_layers,
                _enforce_license=_enforce_license,
            )

    def _create_contract_locked(
        self,
        *,
        db: Any,
        owns_session: bool,
        payload: ContractCreate,
        lineage: LineageRegistry,
        direction: ContractDirection,
        structure: StructureType,
        instrument: InstrumentType,
        sim_set_id: str,
        snapshot_date: str | None,
        _existing_contracts: list[ContractFull] | None,
        commit: bool,
        record_lineage: bool,
        allow_empty_layers: bool,
        _enforce_license: bool,
    ) -> ContractFull:
        try:
            if _enforce_license:
                from app.services.licensing import enforce_programme_cap

                persisted_live = int(db.query(ContractRecord).filter(ContractRecord.seeded_demo.is_(False)).count())
                pending_live = sum(
                    1
                    for obj in getattr(db, "new", ())
                    if isinstance(obj, ContractRecord) and not bool(getattr(obj, "seeded_demo", False))
                )
                enforce_programme_cap(persisted_live + pending_live)
            if payload.programme_id is not None:
                prog_id = payload.programme_id.strip()
                if not prog_id:
                    raise ValueError("Programme ID must not be empty")
                # The id becomes part of file names (shadow sim sets), so it must be a plain file-safe token.
                safe_file_id(prog_id, "programme ID", max_len=_MAX_PROGRAMME_ID_LEN)
                in_active, in_registry = _is_programme_id_taken(db, prog_id)
                if in_active:
                    raise ValueError(f"Programme ID '{prog_id}' already exists")
                if in_registry:
                    raise ValueError(f"Programme ID '{prog_id}' was previously issued and cannot be reused")
            else:
                prog_id = _allocate_programme_id(db)

            profile = (
                payload.profile.model_copy()
                if payload.profile is not None
                else ProgrammeProfile(cedent_group=payload.cedent_name)
            )
            resolved_broker = (payload.broker or "").strip() or coalesce_programme_broker("", profile)
            requested_code = (profile.unique_code or "").strip()
            if requested_code:
                code_active, code_registry = _is_unique_code_taken(db, requested_code)
                if code_active:
                    raise ValueError(f"Programme unique code '{requested_code}' already exists")
                if code_registry:
                    raise ValueError(f"Programme unique code '{requested_code}' was previously issued and cannot be reused")
                profile.unique_code = requested_code
            else:
                profile.unique_code = _allocate_unique_code(db, payload.treaty_year, prog_id)

            existing_rows = db.query(ContractRecord.programme_id, ContractRecord.graph_json).all()

            # Rule 1 (`C-05`): None / omitted signedLine on an open deal means "not signed yet / TBD"
            # (falls back to estimated -> written); explicit 0.0 means 0% signed. Bound deals default to 1.0.
            unsigned = payload.signed_line is None and not signed_line_only(payload)
            default_signed_for_create = 1.0 if (payload.signed_line is None and signed_line_only(payload)) else payload.signed_line
            layer_specs = payload.layers
            profile.contract_signed_line_set = not unsigned
            normalized_payload = payload.model_copy(
                update={
                    "layers": layer_specs,
                    "direction": direction,
                    "is_hedge": is_hedge_direction(direction),
                    "structure": structure,
                    "instrument": instrument,
                    "sim_set_id": sim_set_id,
                    "portfolio_snapshot_date": snapshot_date,
                    "profile": profile,
                    "broker": resolved_broker or payload.broker,
                    "signed_line": default_signed_for_create,
                }
            )

            uplift = normalized_payload.uplift_set or UpliftSet(
                uplift_set_id=f"upl-{prog_id}",
                name=f"{normalized_payload.programme_name} Uplift",
                version=1,
                rules=[],
                content_hash=canonical_hash([]),
            )
            need_existing = normalized_payload.graph is not None or is_unl_retro_hedge(direction, structure, instrument)
            all_existing = (
                _existing_contracts
                if _existing_contracts is not None
                else ([_record_to_full(r) for r in db.query(ContractRecord).all()] if need_existing else [])
            )
            graph = normalized_payload.graph or _default_graph_for_contract(
                normalized_payload,
                prog_id,
                all_contracts=all_existing,
                allow_empty_layers=allow_empty_layers,
            )
            sim_files = _sim_loss_files(db)
            if normalized_payload.graph is None and sim_set_id == HOUSE_SIM_SET_ID:
                from app.engine.slice_runner import filters_keeping_nothing

                # The house catalogue is a stand-in, not the cedent's own table. When it holds none
                # of the deal's regions there is no loss data for the deal: it is saved with no loss
                # table, so every screen says the expected loss is unknown, and the book still runs.
                if any(n.node_type == NodeType.LOSS_SOURCE for n in graph.nodes) and filters_keeping_nothing(
                    graph, sim_set_id, sim_files
                ):
                    sim_set_id = ""
                    normalized_payload = normalized_payload.model_copy(update={"sim_set_id": ""})
                    graph = _default_graph_for_contract(
                        normalized_payload, prog_id, all_contracts=all_existing, allow_empty_layers=allow_empty_layers
                    )
            # The same checks a graph save runs, for a deal made from a graph and from the form: a
            # filter that keeps nothing and an FX node that cannot convert are refused here, before
            # they can stop every book-level run.
            validate_filters_match_loss_files(graph, sim_files, sim_set_id)
            fx_faults = _fx_faults(
                db,
                graph,
                programme_id=prog_id,
                name=normalized_payload.programme_name,
                currency=normalized_payload.currency,
                sim_set_id=sim_set_id,
            )
            if fx_faults:
                raise CurrencyError(" ".join(fx_faults))
            if normalized_payload.graph is not None:
                ensure_layer_codes(graph, strict=True)
                validate_pricing_links_one_to_one(prog_id, graph, all_existing)
                validate_layer_brokerage(graph)
            # Contract figures that were not sent are worked out once, from the layers that carry
            # their own. Only when no layer does is the model default used (0% on hedges, `H-13.3`).
            sent = payload.model_fields_set
            if payload.contract_brokerage_pct is not None:
                contract_rate = payload.contract_brokerage_pct
            elif "brokerage_pct" in sent:
                contract_rate = payload.brokerage_pct
            elif is_hedge_direction(direction):
                contract_rate = 0.0
            else:
                from_layers = _brokerage_from_layers(graph)
                contract_rate = payload.brokerage_pct if from_layers is None else from_layers
            line_w = None if "written_line" in sent else _average_over_layers(graph, _written_share, lambda n: layer_hundred(n)[0])
            line_s = None if ("signed_line" in sent and payload.signed_line is not None) else _average_over_layers(graph, _placed_share, lambda n: layer_hundred(n)[0])
            validate_global_layer_ids_unique(prog_id, graph, existing_graph_rows=existing_rows)
            migrate_bound_deal_layers(prog_id, graph, normalized_payload.status)
            if normalized_payload.status in BOUND_DEAL_STATUSES and not any_bound_layer(graph, normalized_payload.status):
                raise ValueError(
                    f"Cannot create programme '{prog_id}' as Bound: no layer has a Pricing Output "
                    "that prices that same layer on this deal."
                )
            stored_signed_col = float(
                normalized_payload.signed_line
                if normalized_payload.signed_line is not None
                else (line_s if line_s is not None else 0.0)
            )
            collateral = (
                _deal_collateral(normalized_payload)
                if "collateral_required" not in payload.model_fields_set
                else normalized_payload.collateral_required
            )
            chash = canonical_hash({
                "programme_id": prog_id,
                "direction": direction.value,
                "structure": structure.value,
                "limit": normalized_payload.limit,
                "signed_line": stored_signed_col,
                "rol": normalized_payload.rol,
                "graph": graph.content_hash,
                "uplift": uplift.content_hash,
            })
            rec = ContractRecord(
                programme_id=prog_id,
                unique_code_key=profile.unique_code.strip().lower() or None,
                chain_id=normalized_payload.chain_id or f"chain-{prog_id}",
                prior_contract_id=normalized_payload.prior_contract_id,
                cedent_name=normalized_payload.cedent_name,
                programme_name=normalized_payload.programme_name,
                treaty_year=normalized_payload.treaty_year,
                renewal_period=normalized_payload.renewal_period,
                office=normalized_payload.office,
                underwriter=normalized_payload.underwriter,
                secondary_underwriter=normalized_payload.secondary_underwriter,
                broker=normalized_payload.broker,
                fronting_carrier=normalized_payload.fronting_carrier,
                collateral_cell=normalized_payload.collateral_cell,
                status=normalized_payload.status.value,
                direction=direction.value,
                is_inwards_retro=bool(normalized_payload.is_inwards_retro) and not is_hedge_direction(direction),
                retro_eligible=normalized_payload.retro_eligible,
                structure=structure.value,
                instrument=instrument.value,
                placement=normalized_payload.placement.value,
                inception_date=normalized_payload.inception_date,
                expiry_date=normalized_payload.expiry_date,
                portfolio_snapshot_date=snapshot_date,
                hours_clause=normalized_payload.hours_clause,
                written_line=normalized_payload.written_line,
                signed_line=stored_signed_col,
                estimated_signed_line=normalized_payload.estimated_signed_line,
                limit=normalized_payload.limit,
                attachment=normalized_payload.attachment,
                deposit_premium=normalized_payload.deposit_premium,
                rol=normalized_payload.rol,
                brokerage_pct=contract_rate,
                fronting_fee_pct=normalized_payload.fronting_fee_pct,
                collateral_required=collateral,
                currency=normalized_payload.currency,
                sim_set_id=sim_set_id,
                model_views_json="[]",
                active_model_view=None,
                exposure_eclipse_programme_id=normalized_payload.exposure_eclipse_programme_id,
                watched_folder=normalized_payload.watched_folder,
                region_perils_json=json.dumps(normalized_payload.region_perils),
                perils_json=json.dumps([p.value for p in normalized_payload.perils]),
                custom_tags_json=json.dumps(normalized_payload.custom_tags),
                uplift_set_json=uplift.model_dump_json(),
                graph_json=graph.model_dump_json(),
                ilw_spec_json=json.dumps(normalized_payload.ilw_spec) if normalized_payload.ilw_spec else None,
                profile_json=profile.model_dump_json(),
                version=1,
                content_hash=chash,
            )
            _store_contract_lines(
                rec,
                float(normalized_payload.written_line if line_w is None else line_w),
                stored_signed_col,
                signed_set=not unsigned,
            )
            if sim_set_id:
                sync_view_from_sim_set(rec, db.get(SimSetRecord, sim_set_id), activate=True)
            if normalized_payload.layers and normalized_payload.graph is None:
                _roll_up_layers(rec, graph)
            else:
                _sync_profile_rarc_from_layers(rec, _active_rollup_layers(rec, graph))
            retired_at = datetime.now(timezone.utc) if normalized_payload.status.value in _RETIRED_PROGRAMME_STATUSES else None
            db.add(rec)
            _register_issued_identifier(
                db,
                id_kind="PROGRAMME_ID",
                identifier=prog_id,
                programme_id=prog_id,
                retired_at=retired_at,
                allow_existing_owner=False,
            )
            _register_issued_identifier(
                db,
                id_kind="UNIQUE_CODE",
                identifier=profile.unique_code,
                programme_id=prog_id,
                retired_at=retired_at,
                allow_existing_owner=False,
            )
            try:
                from app.services.audit_trail import note_contract_created

                note_contract_created(db, rec, persist=lineage.persist and record_lineage)
                db.flush()
                _assert_reads_back(rec)
                if commit:
                    db.commit()
                else:
                    db.flush()
            except IntegrityError as exc:
                db.rollback()
                raise ValueError(
                    f"Programme identifier '{prog_id}' or unique code '{profile.unique_code}' is already in use"
                ) from exc
            db.refresh(rec)
            full = _record_to_full(rec)
        finally:
            if owns_session:
                db.close()

        if record_lineage:
            if sim_set_id:
                lineage.add_link(prog_id, sim_set_id, LinkType.USES_LOSSES)
            lineage.add_link(prog_id, graph.graph_id, LinkType.USES_STRUCTURE)
        return full

    def delete_contract(
        self,
        programme_id: str,
        *,
        purge_completely: bool = False,
        force_bound: bool = False,
    ) -> list[str] | None:
        """Delete a programme, cascading child records and either retiring or completely purging its identifiers."""
        from app.db.models import (
            AsIfBurnEventRecord,
            CatModelRunRecord,
            ClaimRecord,
            ClaimVersionRecord,
            ContractNoteRecord,
            DeskPreferenceRecord,
            ExposureSyncEventRecord,
            IssuedProgrammeIdRecord,
            LayerElBlendRecord,
            LayerPerilElFitRecord,
            ProgrammeModelRecipeRecord,
            UwMemoRecord,
            WatchedIngestionRecord,
        )

        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            if not rec:
                return None
            if rec.status in (ProgrammeStatus.BOUND.value, ProgrammeStatus.BOUND_FOR_OPS.value) and not force_bound:
                raise ValueError(f"Cannot delete bound live-book programme '{programme_id}'")
            now = datetime.now(timezone.utc)
            ucode = _extract_unique_code(rec.profile_json)
            retired: list[str] = []
            if purge_completely:
                db.query(IssuedProgrammeIdRecord).filter(
                    IssuedProgrammeIdRecord.programme_id == programme_id
                ).delete(synchronize_session=False)
                if ucode:
                    db.query(IssuedProgrammeIdRecord).filter(
                        IssuedProgrammeIdRecord.identifier == ucode
                    ).delete(synchronize_session=False)
            else:
                retired.append(rec.programme_id)
                _register_issued_identifier(
                    db,
                    id_kind="PROGRAMME_ID",
                    identifier=rec.programme_id,
                    programme_id=rec.programme_id,
                    retired_at=now,
                    allow_existing_owner=True,
                )
                if ucode:
                    _retire_unique_code_if_unowned_or_owned(
                        db,
                        unique_code=ucode,
                        programme_id=rec.programme_id,
                        retired_at=now,
                    )
                    retired.append(ucode)

            # Cascade child tables referencing programme_id
            claim_ids = [
                cid for (cid,) in db.query(ClaimRecord.claim_id).filter(ClaimRecord.programme_id == programme_id).all()
            ]
            if claim_ids:
                db.query(ClaimVersionRecord).filter(ClaimVersionRecord.claim_id.in_(claim_ids)).delete(
                    synchronize_session=False
                )
                db.query(ClaimRecord).filter(ClaimRecord.programme_id == programme_id).delete(synchronize_session=False)
            for child_cls in (
                ContractNoteRecord,
                AsIfBurnEventRecord,
                WatchedIngestionRecord,
                CatModelRunRecord,
                ExposureSyncEventRecord,
                UwMemoRecord,
                LayerElBlendRecord,
                LayerPerilElFitRecord,
                ProgrammeModelRecipeRecord,
            ):
                db.query(child_cls).filter(child_cls.programme_id == programme_id).delete(synchronize_session=False)
            db.query(DeskPreferenceRecord).filter(
                DeskPreferenceRecord.pref_key.like(f"%::{programme_id}")
            ).delete(synchronize_session=False)

            # Unlink prior_contract_id & cross-programme PRICING_OUTPUT references on sibling deals
            for other in db.query(ContractRecord).filter(ContractRecord.programme_id != programme_id).all():
                if other.prior_contract_id == programme_id:
                    other.prior_contract_id = None
                if programme_id in (other.graph_json or ""):
                    try:
                        g_raw = json.loads(other.graph_json)
                        changed_g = False
                        for node in g_raw.get("nodes") or []:
                            params = node.get("params") or {}
                            if params.get("contractId") == programme_id:
                                params["contractId"] = ""
                                params["layerId"] = ""
                                params["layerNodeId"] = ""
                                changed_g = True
                        if changed_g:
                            # Bump graph & contract version/hashes so caches invalidate cleanly (`H-13.2`).
                            g_raw["version"] = int(g_raw.get("version") or 1) + 1
                            g_raw["contentHash"] = canonical_hash({
                                "nodes": g_raw.get("nodes") or [],
                                "edges": g_raw.get("edges") or [],
                            })
                            other.graph_json = json.dumps(g_raw)
                            other.version = int(other.version or 1) + 1
                            other.content_hash = canonical_hash({
                                "programme_id": other.programme_id,
                                "graph": g_raw["contentHash"],
                                "version": other.version,
                            })
                            other.updated_at = datetime.now(timezone.utc)
                    except Exception:
                        pass

            from app.services.audit_trail import note_contract_deleted

            note_contract_deleted(db, rec)
            db.delete(rec)
            db.commit()
            return retired

    def update_contract(
        self,
        programme_id: str,
        patch: ContractUpdate,
        *,
        require_version: bool = False,
    ) -> ContractFull | None:
        with self._write_lock:
            return self._update_contract_locked(programme_id, patch, require_version=require_version)

    def _update_contract_locked(
        self,
        programme_id: str,
        patch: ContractUpdate,
        *,
        require_version: bool = False,
    ) -> ContractFull | None:
        with get_session() as db:
            rec = self._locked_contract(db, programme_id)
            if not rec:
                return None
            from app.services.audit_trail import commercial_snapshot, note_contract_updated

            before_row = commercial_snapshot(rec)
            before_profile = json.loads(rec.profile_json) if rec.profile_json else {}
            assert_expected_version(
                programme_id,
                rec.version,
                patch.expected_version,
                required=require_version,
            )
            data = patch.model_dump(exclude_unset=True)
            data.pop("expected_version", None)
            audit_name = str(data.pop("audit_name", "") or "").strip() or None
            # Null in a field every deal must have means the same as leaving it out.
            columns = ContractRecord.__table__.columns
            for key in [k for k, v in data.items() if v is None and k != "programme_id"]:
                column = columns.get(key, columns.get(f"{key}_json"))
                if column is not None and not column.nullable:
                    data.pop(key)
            previous_status = ProgrammeStatus(rec.status)
            previous_sim_set_id, previous_graph_json = rec.sim_set_id, rec.graph_json
            if "programme_id" in patch.model_fields_set:
                incoming_pid = (patch.programme_id or "").strip() if patch.programme_id is not None else ""
                if incoming_pid != rec.programme_id:
                    raise ValueError(
                        f"Programme ID '{rec.programme_id}' is immutable once assigned and cannot be modified"
                    )
                data.pop("programme_id", None)
            if data.pop("currency", None) is not None:
                from app.services.currency import normalise_currency

                wanted, held = normalise_currency(patch.currency), normalise_currency(rec.currency)
                if wanted != held:
                    raise ValueError(
                        f"The currency of a saved deal cannot be changed (it is {held}, '{wanted[:20]}' was sent). "
                        "Its limits and premiums are amounts in that currency. Create a new deal in the other currency."
                    )
            rewire_needed = False
            if "is_hedge" in data and data["is_hedge"] is not None:
                want_hedge = bool(data.pop("is_hedge"))
                if "direction" not in data or data["direction"] is None:
                    data["direction"] = (
                        ContractDirection.EXTERNAL_RETRO if want_hedge else ContractDirection.ASSUMED
                    )
            else:
                data.pop("is_hedge", None)
            if data.get("is_inwards_retro") is None:
                data.pop("is_inwards_retro", None)

            explicit_stage = data.pop("workflow_stage", None)
            # Contract brokerage rate (the fallback for layers with no rate of their own).
            # `contract_brokerage_pct` is the field that sets it. `brokerage_pct` shows a blend on
            # read, so on write it is taken, left alone or refused, never guessed at.
            typed_rate = data.pop("contract_brokerage_pct", None)
            legacy_rate = data.pop("brokerage_pct", None)
            if typed_rate is None and legacy_rate is not None:
                typed_rate = _rate_from_legacy_field(
                    rec,
                    legacy_rate,
                    hedge_after=is_hedge_direction(data.get("direction") or rec.direction),
                )
            if typed_rate is not None:
                rec.brokerage_pct = float(typed_rate)
            # Contract lines, the same way: the line fields show averages over the layers.
            lines = dict(zip(("written_line", "signed_line"), contract_lines(rec)))
            typed_sent: list[str] = []
            line_graph = _graph_from_stored_json(rec.graph_json, rec.programme_id, rec.programme_name)
            graph_before_lines = line_graph.model_copy(deep=True)
            has_layers = any(n.node_type in _LAYER_TYPES for n in line_graph.nodes)
            lines_moved = False
            for name, typed in tuple(lines.items()):
                explicit = data.pop(f"contract_{name}", None)
                if explicit is not None:
                    lines[name] = float(explicit)
                    typed_sent.append(name)
                elif data.get(name) is not None and getattr(rec, name) is not None:
                    new = _typed_value_from_shown_field(
                        data[name], typed=typed, shown=getattr(rec, name), **_LINE_FIELDS[name]
                    )
                    lines[name] = typed if new is None else new
                    if has_layers:
                        typed_sent.append(name)
                if _same_figure(lines[name], typed):
                    continue
                changed, follows = _move_layers_with_contract_line(line_graph, name, typed, lines[name])
                lines_moved = lines_moved or changed
                if explicit is None and has_layers and not follows:
                    raise ValueError(
                        f"{_LINE_FIELDS[name]['field']} was not changed: every layer of this deal has a line of its own. "
                        "Change the line on the layers."
                    )
            if lines_moved:
                line_graph.version += 1
                line_graph.content_hash = canonical_hash({
                    "nodes": [n.model_dump() for n in line_graph.nodes],
                    "edges": [e.model_dump() for e in line_graph.edges],
                })
                rec.graph_json = line_graph.model_dump_json()
                from app.services.audit_trail import note_layers

                note_layers(db, programme_id, graph_before_lines, line_graph)
            _store_contract_lines(
                rec,
                lines["written_line"],
                lines["signed_line"],
                signed_set=True if "signed_line" in typed_sent else None,
            )
            if typed_sent:
                # The shown averages move with the contract line when a layer uses it.
                counted = _active_rollup_layers(
                    rec, _graph_from_stored_json(rec.graph_json, rec.programme_id, rec.programme_name), check_loss_data=False
                )
                weight = sum(l.limit or 0.0 for l in counted)
                for name in typed_sent:
                    data[name] = (
                        round(sum((l.limit or 0.0) * (getattr(l, name) or 0.0) for l in counted) / weight, 6)
                        if weight > 0
                        else lines[name]
                    )
            for k, v in data.items():
                if k == "custom_tags":
                    rec.custom_tags_json = json.dumps(v)
                elif k == "model_views":
                    views = [ModelView.model_validate(item) for item in (v or [])]
                    rec.model_views_json = dump_model_views(views)
                elif k == "active_model_view":
                    if v is not None:
                        apply_active_view(rec, v)
                        rewire_needed = True
                elif k == "profile" and v is not None:
                    prev_prof = ProgrammeProfile(**json.loads(rec.profile_json)) if rec.profile_json else ProgrammeProfile()
                    prev_code = (prev_prof.unique_code or "").strip()
                    if patch.profile is not None and "unique_code" in patch.profile.model_fields_set:
                        incoming_code = (patch.profile.unique_code or "").strip()
                        if prev_code and incoming_code != prev_code:
                            raise ValueError(
                                f"Programme unique code '{prev_code}' is immutable once assigned and cannot be modified"
                            )
                        if not prev_code and incoming_code:
                            code_active, code_registry = _is_unique_code_taken(
                                db, incoming_code, exclude_programme_id=rec.programme_id
                            )
                            if code_active:
                                raise ValueError(f"Programme unique code '{incoming_code}' already exists")
                            if code_registry:
                                raise ValueError(
                                    f"Programme unique code '{incoming_code}' was previously issued and cannot be reused"
                                )
                            _register_issued_identifier(
                                db,
                                id_kind="UNIQUE_CODE",
                                identifier=incoming_code,
                                programme_id=rec.programme_id,
                                allow_existing_owner=False,
                            )
                            rec.unique_code_key = incoming_code.lower()
                    merged = prev_prof.model_dump()
                    merged.update(v)
                    next_prof = ProgrammeProfile(**merged)
                    next_prof.unique_code = prev_code or (next_prof.unique_code or "").strip()
                    # Program code is a family label shared across renewal years. Profile edits cannot change it.
                    # Renewal still copies it by cloning the profile, which does not come through this patch.
                    next_prof.program_code = prev_prof.program_code or ""
                    next_prof.rarc_total_pct = prev_prof.rarc_total_pct
                    next_prof.contract_written_line = prev_prof.contract_written_line
                    next_prof.contract_signed_line = prev_prof.contract_signed_line
                    next_prof.contract_signed_line_set = prev_prof.contract_signed_line_set
                    rec.profile_json = next_prof.model_dump_json()
                    _sync_profile_rarc_from_layers(
                        rec,
                        _active_rollup_layers(rec, GraphSpec(**json.loads(rec.graph_json))),
                    )
                elif hasattr(v, "value"):
                    setattr(rec, k, v.value)
                else:
                    setattr(rec, k, v)
                if k in ("direction", "structure", "instrument", "portfolio_snapshot_date", "sim_set_id"):
                    rewire_needed = True

            if "sim_set_id" in data and rec.sim_set_id:
                sync_view_from_sim_set(rec, db.get(SimSetRecord, rec.sim_set_id), activate=True)

            if rec.inception_date and rec.expiry_date and rec.expiry_date < rec.inception_date:
                raise ValueError("expiryDate must be on or after inceptionDate")

            layer_changes: list[dict[str, str | None]] = []
            if "status" in data:
                next_status = ProgrammeStatus(rec.status)
                if next_status in BOUND_DEAL_STATUSES and previous_status not in BOUND_DEAL_STATUSES:
                    raise ValueError(STATUS_CHANGE_DOES_NOT_BIND)
                graph = GraphSpec(**json.loads(rec.graph_json))
                layer_changes = apply_deal_status_to_layers(
                    graph,
                    previous_deal_status=previous_status,
                    next_deal_status=next_status,
                )
                rec.graph_json = graph.model_dump_json()
                _roll_up_layers(rec, graph)

            # Persist explicit workflow_stage or auto-advance on commercial status transition
            if explicit_stage is not None or "status" in data:
                try:
                    prof_obj = ProgrammeProfile(**json.loads(rec.profile_json)) if rec.profile_json else ProgrammeProfile()
                except Exception:
                    prof_obj = ProgrammeProfile()
                if explicit_stage is not None:
                    prof_obj.workflow_stage = str(explicit_stage).strip().upper()
                elif not prof_obj.workflow_stage or prof_obj.workflow_stage != "BOUND_BOOKED":
                    if rec.status in (ProgrammeStatus.BOUND.value, ProgrammeStatus.BOUND_FOR_OPS.value):
                        prof_obj.workflow_stage = "BOUND_BOOKED"
                    elif rec.status == ProgrammeStatus.FIRM_ORDER.value:
                        prof_obj.workflow_stage = "FOT_RECEIVED"
                    elif rec.status == ProgrammeStatus.QUOTED.value and not prof_obj.workflow_stage:
                        prof_obj.workflow_stage = "WAITING_FOR_FOT"
                rec.profile_json = prof_obj.model_dump_json()

            cur_dir = ContractDirection(rec.direction)
            if is_hedge_direction(cur_dir):
                rec.is_inwards_retro = False
            elif getattr(rec, "is_inwards_retro", None) is None:
                rec.is_inwards_retro = False
            cur_struct = StructureType(rec.structure)
            cur_inst = InstrumentType(rec.instrument)
            if is_ilw_programme(cur_struct, cur_inst):
                rec.structure = StructureType.ILW.value
                rec.instrument = InstrumentType.INDUSTRY_INDEX.value
                cur_struct = StructureType.ILW
                cur_inst = InstrumentType.INDUSTRY_INDEX
                if rec.sim_set_id == "sim-synth-cat-v1-100k":
                    rec.sim_set_id = DEFAULT_INDUSTRY_SIM_SET_ID
            elif is_unl_retro_hedge(cur_dir, cur_struct, cur_inst):
                if not rec.portfolio_snapshot_date:
                    rec.portfolio_snapshot_date = rec.inception_date or f"{rec.treaty_year}-01-01"

            by_layer = has_layers and not any(k in data for k in ("limit", "deposit_premium"))
            if (lines_moved or (by_layer and any(k in data for k in ("direction", "signed_line")))) and "collateral_required" not in data:
                # Layers can be at different lines: their own figures, not the contract's average.
                graph = _graph_from_stored_json(rec.graph_json, rec.programme_id, rec.programme_name)
                rec.collateral_required = _layers_collateral(
                    rec, _active_rollup_layers(rec, graph, check_loss_data=False), graph
                )
            elif (
                any(k in data for k in ("direction", "limit", "deposit_premium", "signed_line"))
                and "collateral_required" not in data
            ):
                graph = _graph_from_stored_json(rec.graph_json, rec.programme_id, rec.programme_name)
                rec.collateral_required = _deal_collateral(rec, _layers_line_in_use(rec, graph))

            graph_changed = False
            if rewire_needed:
                all_contracts = [_record_to_full(r) for r in db.query(ContractRecord).all()]
                graph = GraphSpec(**json.loads(rec.graph_json))
                graph_changed = _auto_wire_graph_source(
                    graph,
                    direction=cur_dir,
                    structure=cur_struct,
                    instrument=cur_inst,
                    sim_set_id=rec.sim_set_id,
                    portfolio_snapshot_date=rec.portfolio_snapshot_date,
                    inception_date=rec.inception_date,
                    all_contracts=all_contracts,
                    programme_id=rec.programme_id,
                )
                # Keep single-layer node type aligned when toggling to/from ILW structure
                layer_nodes = [n for n in graph.nodes if n.node_type in _LAYER_TYPES]
                if "structure" in data and len(layer_nodes) == 1:
                    ln = layer_nodes[0]
                    if cur_struct == StructureType.ILW and ln.node_type in (NodeType.OCC_XL, NodeType.AGG_XL):
                        lim_val = ln.params.get("occLimit") or ln.params.get("aggLimit") or rec.limit
                        att_val = ln.params.get("occAttachment") or ln.params.get("aggAttachment") or rec.attachment
                        ln.node_type = NodeType.ILW_OPTION
                        ln.params = {
                            "layerCode": ln.params.get("layerCode", "L1"),
                            "labelName": ln.params.get("labelName") or rec.programme_name,
                            "limit": float(lim_val),
                            "trigger": float(att_val),
                            "triggerType": "BINARY",
                            "depositPremium": float(ln.params.get("depositPremium", rec.deposit_premium) or 0.0),
                            **(
                                {}
                                if ln.params.get("placedShare") in (None, "")
                                else {"placedShare": float(ln.params.get("placedShare"))}
                            ),
                            "writtenLine": float(ln.params.get("writtenLine", contract_lines(rec)[0]) or 1.0),
                            **(
                                {}
                                if ln.params.get("brokeragePct") in (None, "")
                                else {"brokeragePct": ln.params.get("brokeragePct")}
                            ),
                        }
                        graph_changed = True
                if graph_changed:
                    relabel_graph(graph)
                    graph.version += 1
                    graph.content_hash = canonical_hash({
                        "nodes": [n.model_dump() for n in graph.nodes],
                        "edges": [e.model_dump() for e in graph.edges],
                    })
                    rec.graph_json = graph.model_dump_json()

            if graph_changed or rec.sim_set_id != previous_sim_set_id:
                # Another loss table, or another loss source after a change of direction, structure
                # or snapshot date, can leave a filter with nothing to keep or an FX node with the
                # wrong currency. Refuse the change instead of saving a deal that stops every
                # book-level run. A filter that still keeps some of its picks prices, so that is allowed.
                from app.engine.slice_runner import filters_keeping_nothing

                def faults(graph_json: str, sim_id: str) -> tuple[list[str], list[str]]:
                    graph = GraphSpec(**json.loads(graph_json))
                    return filters_keeping_nothing(graph, sim_id, _sim_loss_files(db)), _fx_faults(
                        db,
                        graph,
                        programme_id=rec.programme_id,
                        name=rec.programme_name,
                        currency=rec.currency,
                        sim_set_id=sim_id,
                    )

                dead, bad_fx = faults(rec.graph_json, rec.sim_set_id)
                if (dead or bad_fx) and rec.sim_set_id == previous_sim_set_id:
                    # The deal already had this fault: an edit that does not add it is not blocked.
                    was_dead, was_bad_fx = faults(previous_graph_json, previous_sim_set_id)
                    dead, bad_fx = ([] if was_dead else dead), ([] if was_bad_fx else bad_fx)
                what = "loss table" if rec.sim_set_id != previous_sim_set_id else "loss source"
                kept = f"The {what} of programme '{rec.programme_name}' ({rec.programme_id}) was not changed. "
                if dead:
                    raise RegionFilterError(
                        f"{kept}{' '.join(dead)} Set the filter to ALL first, then change the {what}."
                    )
                if bad_fx:
                    raise CurrencyError(f"{kept}{' '.join(bad_fx)}")

            if "status" in data and rec.status in _RETIRED_PROGRAMME_STATUSES:
                now = datetime.now(timezone.utc)
                _register_issued_identifier(
                    db,
                    id_kind="PROGRAMME_ID",
                    identifier=rec.programme_id,
                    programme_id=rec.programme_id,
                    retired_at=now,
                    allow_existing_owner=True,
                )
                ucode = _extract_unique_code(rec.profile_json)
                if ucode:
                    _retire_unique_code_if_unowned_or_owned(
                        db,
                        unique_code=ucode,
                        programme_id=rec.programme_id,
                        retired_at=now,
                    )

            if "broker" in patch.model_fields_set:
                try:
                    broker_prof = ProgrammeProfile(**json.loads(rec.profile_json)) if rec.profile_json else ProgrammeProfile()
                except Exception:
                    broker_prof = ProgrammeProfile()
                _sync_profile_broker_fields(broker_prof, rec.broker or "")
                rec.profile_json = broker_prof.model_dump_json()

            rec.version += 1
            rec.content_hash = canonical_hash({
                "programme_id": rec.programme_id,
                "version": rec.version,
                "status": rec.status,
                "direction": rec.direction,
                "structure": rec.structure,
                "signed_line": rec.signed_line,
                "limit": rec.limit,
                "rol": rec.rol,
            })
            rec.updated_at = datetime.now(timezone.utc)
            try:
                note_contract_updated(
                    db,
                    rec,
                    before_row,
                    before_profile if isinstance(before_profile, dict) else {},
                    layer_changes=layer_changes,
                    actor_name=audit_name,
                )
                db.flush()
                _assert_reads_back(rec)
                db.commit()
            except IntegrityError as exc:
                db.rollback()
                raise ValueError(f"Programme unique code for '{rec.programme_id}' is already in use") from exc
            db.refresh(rec)
            return _record_to_full(rec)

    def advance_workflow_stage(self, programme_id: str, target_stage: str, *, only_if_earlier: bool = True) -> None:
        """Advance a deal's operational workflow stage without bumping version/content_hash."""
        order = {
            "SUBMISSION_IN": 0,
            "EXPOSURE_QC": 1,
            "MODELING_SENT": 2,
            "MODELING_BACK": 3,
            "BURN_PARETO_READY": 4,
            "PRICING_COMPLETE": 5,
            "NOTES_DONE": 6,
            "WAITING_FOR_FOT": 7,
            "FOT_RECEIVED": 8,
            "READY_TO_BIND": 9,
            "BOUND_BOOKED": 10,
        }
        tgt = (target_stage or "").strip().upper()
        if tgt not in order:
            return
        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            if not rec:
                return
            try:
                prof = ProgrammeProfile(**json.loads(rec.profile_json)) if rec.profile_json else ProgrammeProfile()
            except Exception:
                prof = ProgrammeProfile()
            cur_idx = order.get((prof.workflow_stage or "").upper(), -1)
            if only_if_earlier and cur_idx >= order[tgt]:
                return
            previous_stage = prof.workflow_stage or ""
            prof.workflow_stage = tgt
            rec.profile_json = prof.model_dump_json()
            from app.services.audit_trail import note_workflow

            note_workflow(db, programme_id, previous_stage, tgt)
            db.commit()

    def uplift_source_pairs(self, programme_id: str) -> set[str]:
        """Region-peril keys an UpliftRule may target on this programme's loss source(s)."""
        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            if not rec:
                return set()
            graph = GraphSpec(**json.loads(rec.graph_json))
            return set(programme_source_pairs(graph, _sim_loss_files(db), rec.sim_set_id))

    def update_uplifts(
        self,
        programme_id: str,
        rules: list[UpliftRule],
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        with self._write_lock:
            return self._update_uplifts_locked(
                programme_id,
                rules,
                expected_version=expected_version,
                require_version=require_version,
            )

    def _update_uplifts_locked(
        self,
        programme_id: str,
        rules: list[UpliftRule],
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        with get_session() as db:
            rec = self._locked_contract(db, programme_id)
            if not rec:
                return None
            assert_expected_version(
                programme_id,
                rec.version,
                expected_version,
                required=require_version,
            )
            graph = GraphSpec(**json.loads(rec.graph_json))
            pairs = programme_source_pairs(graph, _sim_loss_files(db), rec.sim_set_id)
            # ALL is the house factor saved before rows were per pair. It stays until the client leaves it out.
            missing = [
                rule.region_peril_key
                for rule in rules
                if rule.region_peril_key != "ALL" and rule.region_peril_key not in pairs
            ]
            if missing:
                available = ", ".join(sorted(pairs)) or "none"
                raise ValueError(
                    "Uplift rows can only use region-peril pairs on the loss source. "
                    f"Not on that source: {', '.join(missing)}. Available: {available}."
                )
            uplift = UpliftSet(**json.loads(rec.uplift_set_json))
            before_rules = [rule.model_dump() for rule in uplift.rules]
            uplift.version += 1
            uplift.rules = rules
            uplift.content_hash = canonical_hash([r.model_dump() for r in rules])
            rec.uplift_set_json = uplift.model_dump_json()
            rec.version += 1
            rec.content_hash = canonical_hash({"programme_id": rec.programme_id, "version": rec.version, "uplift": uplift.content_hash})
            rec.updated_at = datetime.now(timezone.utc)
            from app.services.audit_trail import note_uplifts

            note_uplifts(db, programme_id, before_rules, [rule.model_dump() for rule in rules])
            db.flush()
            _assert_reads_back(rec)
            db.commit()
            db.refresh(rec)
            return _record_to_full(rec)

    def update_layers(
        self,
        programme_id: str,
        updates: list[ContractLayerUpdate],
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        clear_rarc = any("rarc_pct" in u.model_fields_set for u in updates)
        return self._edit_layers(
            programme_id,
            lambda graph, rec: apply_layer_updates(
                graph,
                updates,
                programme_id=programme_id,
                deal_status=rec.status,
                is_hedge=is_hedge_direction(rec.direction),
            ),
            clear_rarc_if_empty=clear_rarc,
            expected_version=expected_version,
            require_version=require_version,
        )

    def add_layer(
        self,
        programme_id: str,
        spec: ContractLayerSpec,
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        def edit(graph: GraphSpec, rec: ContractRecord) -> GraphSpec:
            before = {n.node_id for n in graph.nodes}
            cw, cs = contract_lines(rec)
            prof = _profile_payload(rec.profile_json)
            eff_cs = None if prof.get("contract_signed_line_set", prof.get("contractSignedLineSet")) is False else cs
            eff_spec = spec.model_copy(update={"brokerage_pct": None}) if is_hedge_direction(rec.direction) else spec
            add_layer_to_graph(graph, eff_spec, cw, eff_cs, programme_id=programme_id)
            for node in graph.nodes:
                if node.node_id not in before and node.node_type in _LAYER_TYPES:
                    node.params = {**node.params, "status": default_new_layer_status(rec.status).value}
            return graph

        return self._edit_layers(
            programme_id,
            edit,
            expected_version=expected_version,
            require_version=require_version,
        )

    def add_layers(self, programme_id: str, specs: list[ContractLayerSpec]) -> ContractFull | None:
        """Atomically append multiple layers in a single DB transaction (no partial commits on error)."""
        if not specs:
            return self.get_contract(programme_id)

        def edit(graph: GraphSpec, rec: ContractRecord) -> GraphSpec:
            before = {n.node_id for n in graph.nodes}
            for spec in specs:
                add_layer_to_graph(graph, spec, *contract_lines(rec), programme_id=programme_id)
            for node in graph.nodes:
                if node.node_id not in before and node.node_type in _LAYER_TYPES:
                    node.params = {**node.params, "status": default_new_layer_status(rec.status).value}
            return graph

        return self._edit_layers(programme_id, edit)

    def remove_layer(
        self,
        programme_id: str,
        node_id: str,
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        def edit(graph: GraphSpec, rec: ContractRecord) -> GraphSpec:
            remove_layer_from_graph(graph, node_id, programme_id=programme_id)
            return graph

        return self._edit_layers(
            programme_id,
            edit,
            clear_rarc_if_empty=True,
            expected_version=expected_version,
            require_version=require_version,
        )

    def _edit_layers(
        self,
        programme_id: str,
        edit,
        *,
        clear_rarc_if_empty: bool = False,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        from app.engine.slice_runner import validate_dag_acyclic

        with self._write_lock:
            return self._edit_layers_locked(
                programme_id,
                edit,
                clear_rarc_if_empty=clear_rarc_if_empty,
                expected_version=expected_version,
                require_version=require_version,
            )

    def _edit_layers_locked(
        self,
        programme_id: str,
        edit,
        *,
        clear_rarc_if_empty: bool = False,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        from app.engine.slice_runner import validate_dag_acyclic

        with get_session() as db:
            rec = self._locked_contract(db, programme_id)
            if not rec:
                return None
            assert_expected_version(
                programme_id,
                rec.version,
                expected_version,
                required=require_version,
            )
            old_graph = GraphSpec(**json.loads(rec.graph_json))
            before_graph = old_graph.model_copy(deep=True)
            graph = edit(old_graph.model_copy(deep=True), rec)
            preserve_layer_status(old_graph, graph)
            stamp_new_layer_status(old_graph, graph, rec.status)
            assert_graph_does_not_bind(old_graph, graph)
            assert_bound_layers_stay_priced(programme_id, old_graph, graph, rec.status)
            validate_dag_acyclic(graph)
            existing_rows = db.query(ContractRecord.programme_id, ContractRecord.graph_json).all()
            validate_global_layer_ids_unique(programme_id, graph, existing_graph_rows=existing_rows)
            graph.version += 1
            graph.content_hash = canonical_hash({
                "nodes": [n.model_dump() for n in graph.nodes],
                "edges": [e.model_dump() for e in graph.edges],
            })
            rec.graph_json = graph.model_dump_json()

            _roll_up_layers(rec, graph, clear_rarc_if_empty=clear_rarc_if_empty)

            rec.version += 1
            rec.content_hash = canonical_hash({"programme_id": rec.programme_id, "version": rec.version, "graph": graph.content_hash})
            rec.updated_at = datetime.now(timezone.utc)
            from app.services.audit_trail import note_layers

            note_layers(db, programme_id, before_graph, graph)
            db.flush()
            _assert_reads_back(rec)
            db.commit()
            db.refresh(rec)
            return _record_to_full(rec)

    def update_graph(
        self,
        programme_id: str,
        graph: GraphSpec,
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        with self._write_lock:
            return self._update_graph_locked(
                programme_id,
                graph,
                expected_version=expected_version,
                require_version=require_version,
            )

    def _update_graph_locked(
        self,
        programme_id: str,
        graph: GraphSpec,
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        with get_session() as db:
            rec = self._locked_contract(db, programme_id)
            if not rec:
                return None
            assert_expected_version(
                programme_id,
                rec.version,
                expected_version,
                required=require_version,
            )
            all_contracts = [_record_to_full(r) for r in db.query(ContractRecord).all()]
            old_graph = GraphSpec(**json.loads(rec.graph_json))
            preserve_layer_status(old_graph, graph)
            stamp_new_layer_status(old_graph, graph, rec.status)
            validate_layer_brokerage(graph, previous=old_graph)
            assert_graph_does_not_bind(old_graph, graph)
            assert_bound_layers_stay_priced(programme_id, old_graph, graph, rec.status)
            for node in graph.nodes:
                if node.node_type == NodeType.PORTFOLIO_ROLLUP:
                    as_of = str(node.params.get("asOfDate") or rec.portfolio_snapshot_date or rec.inception_date or "2027-01-01").strip()
                    rec.portfolio_snapshot_date = as_of
                    p = dict(node.params)
                    p["asOfDate"] = as_of
                    p["sourceKind"] = "UNL_PORTFOLIO_SNAPSHOT"
                    p["lossFiles"] = _scoped_rollup_loss_files(
                        p,
                        as_of=as_of,
                        all_contracts=all_contracts,
                        programme_id=programme_id,
                        sim_set_id=rec.sim_set_id,
                    )
                    node.params = p
                elif node.node_type == NodeType.INDUSTRY_INDEX_SOURCE:
                    ind_sim_id = str(node.params.get("simSetId") or DEFAULT_INDUSTRY_SIM_SET_ID).strip()
                    p = dict(node.params)
                    p["simSetId"] = ind_sim_id
                    p["sourceKind"] = "INDUSTRY_LOSS_RUN"
                    ind_files = _sim_loss_files(db).get(ind_sim_id)
                    if ind_files is not None:
                        p["lossFiles"] = ind_files
                    node.params = p
            ensure_layer_codes(graph, strict=True)
            validate_global_layer_ids_unique(programme_id, graph, all_contracts)
            validate_pricing_output_single_connection(graph)
            validate_filters_match_loss_files(graph, _sim_loss_files(db), rec.sim_set_id)
            fx_faults = _fx_faults(
                db,
                graph,
                programme_id=programme_id,
                name=rec.programme_name,
                currency=rec.currency,
                sim_set_id=rec.sim_set_id,
            )
            if fx_faults:
                raise CurrencyError(" ".join(fx_faults))
            validate_pricing_links_one_to_one(programme_id, graph, all_contracts)
            relabel_graph(graph)
            graph.version = old_graph.version + 1
            graph.content_hash = canonical_hash({
                "nodes": [n.model_dump() for n in graph.nodes],
                "edges": [e.model_dump() for e in graph.edges],
            })
            rec.graph_json = graph.model_dump_json()
            _roll_up_layers(rec, graph)
            rec.version += 1
            rec.content_hash = canonical_hash({"programme_id": rec.programme_id, "version": rec.version, "graph": graph.content_hash})
            rec.updated_at = datetime.now(timezone.utc)
            from app.services.audit_trail import note_graph, note_layers

            note_graph(db, programme_id, old_graph, graph)
            note_layers(db, programme_id, old_graph, graph)
            db.flush()
            _assert_reads_back(rec)
            db.commit()
            db.refresh(rec)
            return _record_to_full(rec)

    def bind_preview(self, programme_id: str) -> list[dict] | None:
        full = self.get_contract(programme_id)
        if not full:
            return None
        return preview_layers(
            programme_id,
            full.graph,
            full.status,
            sim_set_id=full.sim_set_id,
            contracts=self.list_contracts(),
        )

    def bind_deal(
        self,
        programme_id: str,
        lineage: LineageRegistry,
        *,
        layer_ids: list[str],
        actor_name: str,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> tuple[ContractFull, str] | None:
        from app.models.domain import BreadcrumbStep
        from app.services.cat_model_recipes import lock_programme_recipe_at_bind

        from app.services.actor_identity import (
            ActorNameError,
            current_identity,
            validate_actor_name,
            verified_actor_name,
            verified_actor_source,
        )

        # A signed-in identity (SSO or API key) is who bound the deal. A name sent in the
        # request never replaces it, and the typed-name rule is not applied to it.
        actor = verified_actor_name()
        actor_verified = actor is not None
        actor_source = verified_actor_source(actor) if actor_verified else "entered"
        if actor is None:
            try:
                actor = validate_actor_name(actor_name)
            except ActorNameError as exc:
                raise ValueError(str(exc)) from exc
            if actor is None:
                ident = current_identity()
                actor = ident.name if ident is not None and not ident.system_job else None
        actor = actor or ""

        def layer_row(node, deal_status: str) -> dict:
            status = layer_status(node.params, deal_status)
            return {
                "layer_id": node.node_id,
                "layer_code": str(node.params.get("layerCode") or "").strip(),
                "label": node.label,
                "status": status.value,
            }

        def apply(db):
            rec = self._locked_contract(db, programme_id)
            if not rec:
                return None
            assert_expected_version(
                programme_id,
                rec.version,
                expected_version,
                required=require_version,
            )
            previous_status = rec.status
            graph = GraphSpec(**json.loads(rec.graph_json))
            chosen_layers = assert_selected_layers_can_bind(programme_id, graph, rec.status, layer_ids)
            missing = [
                n.node_id
                for n in chosen_layers
                if layer_no_loss_data(
                    graph,
                    n.node_id,
                    sim_set_id=rec.sim_set_id,
                    programme_id=programme_id,
                    contracts=self.list_contracts(),
                )
            ]
            layers_before = [layer_row(n, previous_status) for n in chosen_layers]
            stamp_layer_status(graph, {n.node_id for n in chosen_layers}, ProgrammeStatus.BOUND)
            graph.version = graph.version + 1
            graph.content_hash = canonical_hash({
                "nodes": [n.model_dump() for n in graph.nodes],
                "edges": [e.model_dump() for e in graph.edges],
            })
            rec.graph_json = graph.model_dump_json()
            rec.status = ProgrammeStatus.BOUND.value
            _roll_up_layers(rec, graph)
            rec.version += 1
            rec.content_hash = canonical_hash({
                "programme_id": rec.programme_id,
                "version": rec.version,
                "status": "BOUND",
                "layers": [n.node_id for n in chosen_layers],
            })
            rec.updated_at = datetime.now(timezone.utc)
            layers_after = [layer_row(n, ProgrammeStatus.BOUND.value) for n in chosen_layers]
            return _record_to_full(rec), chosen_layers, missing, previous_status, layers_before, layers_after

        with self._write_lock:
            # One transaction: layer change, recipe lock, bind link, and the audit
            # event commit together. Any failure rolls all of them back.
            with get_session() as db:
                from app.db.models import ProgrammeModelRecipeRecord

                prepared = apply(db)
                if prepared is None:
                    return None
                full, chosen, missing_loss, previous_status, layers_before, layers_after = prepared
                recipe_row = db.get(ProgrammeModelRecipeRecord, programme_id)
                was_locked = (
                    recipe_row is not None
                    and recipe_row.status == "LOCKED_AT_BIND"
                    and bool(recipe_row.bound_snapshot_json)
                )
                recipe_note = "No model recipe stored"
                if not is_hedge_direction(full.direction):
                    lock_programme_recipe_at_bind(full, [], lineage, session=db, record_event=False)
                    recipe_row = db.get(ProgrammeModelRecipeRecord, programme_id)
                    if recipe_row is not None and recipe_row.status == "LOCKED_AT_BIND":
                        recipe_note = (
                            "Model recipe was already locked"
                            if was_locked
                            else "Model recipe locked at bind"
                        )
                deal_name = f"{full.cedent_name} — {full.programme_name}"
                manifest = lineage.record_manifest(
                    session=db,
                    run_type="DEAL_BIND",
                    actor_name=actor,
                    programme_id=programme_id,
                    layer_ids=[n.node_id for n in chosen],
                    summary=f"Bound {deal_name}",
                    before={
                        "status": previous_status,
                        "programme_name": full.programme_name,
                        "cedent_name": full.cedent_name,
                        "layers": layers_before,
                    },
                    after={
                        "status": "BOUND",
                        "programme_name": full.programme_name,
                        "cedent_name": full.cedent_name,
                        "version": full.version,
                        "layers": layers_after,
                        "recipe_lock": recipe_note,
                    },
                    input_hashes={
                        "contract": full.content_hash,
                        "graph": full.graph.content_hash,
                        "uplift": full.uplift_set.content_hash,
                    },
                    parameters={
                        "programme_id": programme_id,
                        "signed_line": full.signed_line,
                        "rol": full.rol,
                        "layer_ids": [n.node_id for n in chosen],
                        "actor_name": actor,
                        "actor_verified": actor_verified,
                        "actor_source": actor_source,
                        "layers_without_loss_data": missing_loss,
                        "no_loss_data_note": no_loss_data_note(missing_loss),
                    },
                    output_payload={
                        "status": "BOUND",
                        "version": full.version,
                        "layer_ids": [n.node_id for n in chosen],
                        "actor_name": actor,
                        "actor_verified": actor_verified,
                        "layers_without_loss_data": missing_loss,
                        "no_loss_data_note": no_loss_data_note(missing_loss),
                        "recipe_lock": recipe_note,
                    },
                    breadcrumb=[
                        BreadcrumbStep(
                            entity_type="PROGRAMME",
                            entity_id=full.programme_id,
                            label=deal_name,
                            version=f"v{full.version}",
                            content_hash=full.content_hash,
                        ),
                        BreadcrumbStep(
                            entity_type="DAG_GRAPH",
                            entity_id=full.graph.graph_id,
                            label=full.graph.name,
                            version=f"v{full.graph.version}",
                            content_hash=full.graph.content_hash,
                        ),
                    ],
                )
                if (
                    not was_locked
                    and recipe_row is not None
                    and recipe_row.status == "LOCKED_AT_BIND"
                    and recipe_row.bound_snapshot_json
                ):
                    snapshot = json.loads(recipe_row.bound_snapshot_json)
                    if isinstance(snapshot, dict):
                        snapshot["manifest_id"] = manifest.manifest_id
                        recipe_row.bound_snapshot_json = json.dumps(snapshot)
                    recipe_row.manifest_id = manifest.manifest_id
                attach_bind_link(db, programme_id, manifest.manifest_id, manifest.created_at)
                db.commit()
        return full, manifest.manifest_id

    def promote_ilw(self, req: IlwPriceRequest, lineage: LineageRegistry) -> ContractFull:
        from app.engine.ilw import us_all_keys

        if req.industry_sim_set_id != DEFAULT_INDUSTRY_SIM_SET_ID:
            # Every ILW in the book is triggered on the one house industry table, so a deal quoted
            # on another table would be booked at another value, or stop the book on a region that
            # the house table does not have.
            raise ValueError(
                f"This ILW was priced on the industry table '{req.industry_sim_set_id[:80]}'. The book runs its ILWs "
                f"on '{DEFAULT_INDUSTRY_SIM_SET_ID}', so it would not pay what was quoted. "
                "Price the ILW on that table to promote it."
            )
        # The deal keeps the keys a shortcut stands for, so the book reads the same rows as the
        # quote. ALL beside other codes is every row, also as in the quote.
        region_perils = ["ALL"] if any(is_all_code(code) for code in req.region_perils) else []
        if not region_perils:
            files = _loss_files_for_sim(req.industry_sim_set_id)
            table_keys = [str(f.get("regionPeril") or f"{f.get('region')}-{f.get('peril')}") for f in files]
            for code in req.region_perils:
                found = us_all_keys(table_keys, code) if code.strip().upper().startswith("US-ALL-") else [code]
                region_perils += [key for key in found if key not in region_perils]
        payload = ContractCreate(
            cedent_name="ILW Market Counterparty",
            programme_name=req.name,
            treaty_year=2027,
            renewal_period="J27",
            office="BDA",
            underwriter="Lead Underwriter",
            broker="Broker C",
            status=ProgrammeStatus.BOUND,
            direction=req.direction,
            structure=StructureType.ILW,
            instrument=InstrumentType.INDUSTRY_INDEX,
            placement=PlacementType.PRIVATE,
            limit=req.limit_m,
            attachment=req.trigger_bn,
            deposit_premium=round(req.limit_m * req.rol, 4),
            rol=req.rol,
            collateral_required=(
                0.0
                if is_hedge_direction(req.direction)
                else round(
                    deployed_capital_m(
                        req.limit_m,
                        round(req.limit_m * req.rol, 4),
                        is_hedge=False,
                    ),
                    6,
                )
            ),
            currency=req.currency,
            sim_set_id=req.industry_sim_set_id,
            region_perils=region_perils,
            perils=[PerilCode.WS if "WS" in rp else PerilCode.EQ for rp in region_perils[:1]],
            custom_tags=["ILW", req.trigger_type.value],
            ilw_spec=req.model_dump(mode="json"),
        )
        return self.create_contract(payload, lineage)

    def select_slice(self, req: SliceRollupRequest) -> list[ContractFull]:
        all_c = self.list_contracts()
        out: list[ContractFull] = []
        inc_from = (req.inception_from or "").strip() or None
        inc_to = (req.inception_to or "").strip() or None
        for c in all_c:
            if req.programme_ids and c.programme_id not in req.programme_ids:
                continue
            if req.statuses and c.status not in req.statuses:
                continue
            if req.directions and c.direction not in req.directions:
                continue
            if req.underwriters and c.underwriter not in req.underwriters:
                continue
            if req.offices and c.office not in req.offices:
                continue
            if req.treaty_years and c.treaty_year not in req.treaty_years:
                continue
            if req.renewal_periods and c.renewal_period not in req.renewal_periods:
                continue
            if inc_from or inc_to:
                eff_inc = (c.inception_date or f"{c.treaty_year}-01-01").strip()
                if inc_from and eff_inc < inc_from:
                    continue
                if inc_to and eff_inc > inc_to:
                    continue
            if req.region_perils and not any(rp in c.region_perils for rp in req.region_perils):
                continue
            out.append(c)
        return out

    def list_notes(self, programme_id: str, scope: str = "programme") -> list[ContractNoteOut]:
        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            if not rec:
                return []
            q = db.query(ContractNoteRecord)
            if scope == "cedent":
                q = q.filter(ContractNoteRecord.cedent_name == rec.cedent_name)
            else:
                q = q.filter(ContractNoteRecord.programme_id == programme_id)
            rows = q.order_by(ContractNoteRecord.created_at.desc()).all()
            return [
                ContractNoteOut(
                    note_id=n.note_id,
                    programme_id=n.programme_id,
                    cedent_name=n.cedent_name,
                    author=n.author,
                    category=n.category,
                    body=n.body,
                    created_at=n.created_at,
                )
                for n in rows
            ]

    def add_note(self, programme_id: str, payload: ContractNoteCreate) -> ContractNoteOut | None:
        with get_session() as db:
            rec = db.get(ContractRecord, programme_id)
            if not rec:
                return None
            note = ContractNoteRecord(
                note_id=f"note-{uuid.uuid4().hex[:8]}",
                programme_id=programme_id,
                cedent_name=rec.cedent_name,
                author=payload.author.strip() or "Lead Underwriter",
                category=payload.category.upper(),
                body=payload.body.strip(),
            )
            db.add(note)
            db.commit()
            db.refresh(note)
            return ContractNoteOut(
                note_id=note.note_id,
                programme_id=note.programme_id,
                cedent_name=note.cedent_name,
                author=note.author,
                category=note.category,
                body=note.body,
                created_at=note.created_at,
            )

    def link_prior_programme(
        self,
        programme_id: str,
        prior_contract_id: str | None,
        lineage: LineageRegistry,
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        """Link or unlink a programme to its prior underwriting year, unifying chain_id and copying prior-year metrics."""
        with self._write_lock:
            return self._link_prior_programme_locked(
                programme_id,
                prior_contract_id,
                lineage,
                expected_version=expected_version,
                require_version=require_version,
            )

    def _link_prior_programme_locked(
        self,
        programme_id: str,
        prior_contract_id: str | None,
        lineage: LineageRegistry,
        *,
        expected_version: int | None = None,
        require_version: bool = False,
    ) -> ContractFull | None:
        with get_session() as db:
            rec = self._locked_contract(db, programme_id)
            if not rec:
                return None
            assert_expected_version(
                programme_id,
                rec.version,
                expected_version,
                required=require_version,
            )

            if prior_contract_id is None or prior_contract_id == "":
                rec.prior_contract_id = None
                rec.version += 1
                rec.updated_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(rec)
                return _record_to_full(rec)

            if prior_contract_id == programme_id:
                raise ValueError("A programme cannot link to itself as prior year")

            prior = db.get(ContractRecord, prior_contract_id)
            if not prior:
                raise KeyError(f"Prior programme not found: {prior_contract_id}")

            # Cycle check: walk prior's ancestors to ensure programme_id is not already an ancestor
            cursor = prior.prior_contract_id
            seen = {programme_id, prior_contract_id}
            while cursor:
                if cursor in seen:
                    raise ValueError("Linking these programmes would create a renewal cycle")
                seen.add(cursor)
                anc = db.get(ContractRecord, cursor)
                cursor = anc.prior_contract_id if anc else None

            old_chain = rec.chain_id
            target_chain = prior.chain_id or f"chain-{prior.programme_id}"
            prior.chain_id = target_chain
            rec.prior_contract_id = prior_contract_id
            rec.chain_id = target_chain

            # Also bring any descendants of rec onto the unified chain_id
            if old_chain and old_chain != target_chain:
                for desc in db.query(ContractRecord).filter(ContractRecord.chain_id == old_chain).all():
                    desc.chain_id = target_chain

            prof = ProgrammeProfile(**json.loads(rec.profile_json)) if rec.profile_json else ProgrammeProfile()
            prof.prior_year_limit_m = prior.limit
            prof.prior_year_premium_m = prior.deposit_premium
            prof.prior_year_rol_pct = round(prior.rol * 100.0, 2)
            prof.prior_year_signed_line = prior.signed_line
            rec.profile_json = prof.model_dump_json()

            rec.version += 1
            rec.updated_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(rec)
            out = _record_to_full(rec)

        lineage.add_link(programme_id, prior_contract_id, LinkType.SUPERSEDES)
        return out

    def renew_programme(
        self,
        programme_id: str,
        req: RenewProgrammeRequest,
        lineage: LineageRegistry,
    ) -> ContractFull | None:
        """Clone an existing programme into the next underwriting year, linked via prior_contract_id + shared chain_id."""
        with self._write_lock:
            return self._renew_programme_locked(programme_id, req, lineage)

    def _renew_programme_locked(
        self,
        programme_id: str,
        req: RenewProgrammeRequest,
        lineage: LineageRegistry,
    ) -> ContractFull | None:
        with get_session() as db:
            src = db.get(ContractRecord, programme_id)
            if not src:
                return None

            next_year = req.treaty_year or (src.treaty_year + 1)
            next_period = req.renewal_period
            if not next_period:
                yr_short = str(next_year)[-2:]
                prefix = "".join(ch for ch in src.renewal_period if ch.isalpha()) or "J"
                next_period = f"{prefix}{yr_short}"

            new_id = _allocate_programme_id(db)
            chain_id = src.chain_id or f"chain-{src.programme_id}"
            src.chain_id = chain_id

            new_limit = req.limit if req.limit is not None else src.limit
            new_att = req.attachment if req.attachment is not None else src.attachment
            new_rol = req.rol if req.rol is not None else src.rol
            new_signed = req.signed_line if req.signed_line is not None else src.signed_line
            new_prem = round(new_limit * new_rol, 4)

            src_prof = ProgrammeProfile(**json.loads(src.profile_json)) if src.profile_json else ProgrammeProfile()
            new_unique_code = _allocate_unique_code(db, next_year, new_id)
            new_prof = src_prof.model_copy(
                update={
                    "unique_code": new_unique_code,
                    "new_or_renewal": "RENEWAL",
                    "prior_year_limit_m": src.limit,
                    "prior_year_premium_m": src.deposit_premium,
                    "prior_year_rol_pct": round(src.rol * 100.0, 2),
                    "prior_year_signed_line": src.signed_line,
                    # A line asked for on the renewal is the new contract line. Otherwise last year's stays.
                    **(
                        {}
                        if req.signed_line is None
                        else {
                            "contract_written_line": req.signed_line,
                            "contract_signed_line": req.signed_line,
                            "contract_signed_line_set": True,
                        }
                    ),
                    "rarc_total_pct": req.rarc_total_pct if req.rarc_total_pct is not None else src_prof.rarc_total_pct,
                    "rate_change_basis": "power-curve",
                    "rate_change_custom_pct": None,
                    "rate_change_note": "",
                    "rate_change_entered_name": "",
                    "rate_change_model_vendor": "PRIMARY",
                }
            )

            src_uplift = UpliftSet(**json.loads(src.uplift_set_json))
            src_uplift.uplift_set_id = f"upl-{new_id}"
            src_uplift.version = 1

            src_graph = _remap_cloned_graph_layer_ids(
                GraphSpec(**json.loads(src.graph_json)),
                new_id,
                src_programme_id=src.programme_id,
                old_unique_code=src_prof.unique_code,
                new_unique_code=new_prof.unique_code,
            )
            prior_ids: set[str] = set()
            cursor = src.prior_contract_id
            while cursor and cursor not in prior_ids:
                prior_ids.add(cursor)
                ancestor = db.get(ContractRecord, cursor)
                cursor = ancestor.prior_contract_id if ancestor else None
            if prior_ids:
                for node in src_graph.nodes:
                    if node.node_type != NodeType.PRICING_OUTPUT:
                        continue
                    cid = str(node.params.get("contractId") or "").strip()
                    if cid and cid in prior_ids:
                        node.params = {
                            k: v
                            for k, v in node.params.items()
                            if k not in ("contractId", "layerNodeId", "layerId", "linkedLabel")
                        }
                        node.params["unlinked"] = True
            ensure_layer_codes(src_graph, strict=False)
            for node in src_graph.nodes:
                if node.node_type in _LAYER_TYPES and req.rarc_total_pct is not None:
                    node.params = {**node.params, "rarcPct": req.rarc_total_pct}
            clear_bound_status_for_renewal(src_graph)
            src_graph.graph_id = f"grp-{new_id}"
            src_graph.version = 1
            src_graph.content_hash = canonical_hash({
                "nodes": [n.model_dump() for n in src_graph.nodes],
                "edges": [e.model_dump() for e in src_graph.edges],
            })

            def _shift_iso_year(raw_date: str | None, delta_years: int, fallback: str) -> str:
                if raw_date and len(raw_date) == 10 and raw_date[:4].isdigit():
                    yr = int(raw_date[:4]) + delta_years
                    # Handle Feb 29 -> Feb 28 cleanly
                    mm_dd = "02-28" if raw_date[5:] == "02-29" and (yr % 4 != 0 or (yr % 100 == 0 and yr % 400 != 0)) else raw_date[5:]
                    return f"{yr:04d}-{mm_dd}"
                return fallback

            year_delta = next_year - src.treaty_year
            next_inception = req.inception_date or _shift_iso_year(src.inception_date, year_delta, f"{next_year}-01-01")
            next_expiry = req.expiry_date or _shift_iso_year(src.expiry_date, year_delta, f"{next_year}-12-31")
            if next_expiry < next_inception:
                raise ValueError("expiryDate must be on or after inceptionDate")

            base_name = src.programme_name.replace(f" ({src.treaty_year} Expiring)", "").strip()
            from app.services.licensing import enforce_programme_cap

            live_count = int(db.query(ContractRecord).filter(ContractRecord.seeded_demo.is_(False)).count())
            enforce_programme_cap(live_count)
            rec = ContractRecord(
                programme_id=new_id,
                unique_code_key=new_unique_code.strip().lower() or None,
                chain_id=chain_id,
                prior_contract_id=src.programme_id,
                cedent_name=src.cedent_name,
                programme_name=base_name,
                treaty_year=next_year,
                renewal_period=next_period,
                office=src.office,
                underwriter=src.underwriter,
                secondary_underwriter=src.secondary_underwriter,
                broker=coalesce_programme_broker(src.broker, src_prof) or (src.broker or ""),
                fronting_carrier=src.fronting_carrier,
                collateral_cell=f"Cell-{next_period}",
                status=ProgrammeStatus.QUOTED.value,
                direction=src.direction,
                is_inwards_retro=bool(getattr(src, "is_inwards_retro", False)) and not is_hedge_direction(src.direction),
                retro_eligible=getattr(src, "retro_eligible", None),
                structure=src.structure,
                instrument=src.instrument,
                placement=src.placement,
                inception_date=next_inception,
                expiry_date=next_expiry,
                portfolio_snapshot_date=(next_inception if src.portfolio_snapshot_date else None),
                hours_clause=src.hours_clause,
                # A deal that was never signed keeps its written line.
                written_line=src.written_line if req.signed_line is None and not new_signed else new_signed,
                signed_line=new_signed,
                estimated_signed_line=src.estimated_signed_line,
                limit=new_limit,
                attachment=new_att,
                deposit_premium=new_prem,
                rol=new_rol,
                brokerage_pct=src.brokerage_pct,
                fronting_fee_pct=src.fronting_fee_pct,
                currency=src.currency,
                sim_set_id=src.sim_set_id,
                exposure_eclipse_programme_id=src.exposure_eclipse_programme_id,
                region_perils_json=src.region_perils_json,
                perils_json=src.perils_json,
                custom_tags_json=src.custom_tags_json,
                uplift_set_json=src_uplift.model_dump_json(),
                graph_json=src_graph.model_dump_json(),
                ilw_spec_json=src.ilw_spec_json,
                profile_json=new_prof.model_dump_json(),
                version=1,
                content_hash=canonical_hash({"id": new_id, "prior": src.programme_id, "year": next_year}),
            )
            rec.collateral_required = _deal_collateral(
                rec, _layers_line_in_use(rec, src_graph) if req.signed_line is None else None
            )
            # New terms asked for on the renewal are on the contract only, so its own figures count then.
            new_terms = (req.limit, req.attachment, req.rol, req.signed_line)
            renewed_layers = [] if any(v is not None for v in new_terms) else _active_rollup_layers(rec, src_graph, check_loss_data=False)
            if renewed_layers:
                rec.collateral_required = _layers_collateral(rec, renewed_layers, src_graph)
            db.add(rec)
            from app.services.audit_trail import note_renewal

            note_renewal(db, rec, programme_id)
            _register_issued_identifier(
                db, id_kind="PROGRAMME_ID", identifier=new_id, programme_id=new_id, allow_existing_owner=False
            )
            _register_issued_identifier(
                db,
                id_kind="UNIQUE_CODE",
                identifier=new_unique_code,
                programme_id=new_id,
                allow_existing_owner=False,
            )
            try:
                db.flush()
                _assert_reads_back(rec)
                db.commit()
            except IntegrityError as exc:
                db.rollback()
                raise ValueError(
                    f"Programme identifier '{new_id}' or unique code '{new_unique_code}' is already in use"
                ) from exc
            db.refresh(rec)
            out = _record_to_full(rec)

        lineage.add_link(new_id, programme_id, LinkType.SUPERSEDES)
        lineage.add_link(new_id, out.sim_set_id, LinkType.USES_LOSSES)
        lineage.add_link(new_id, out.graph.graph_id, LinkType.USES_STRUCTURE)
        return out

    def _chain_records(self, db, programme_id: str) -> list[ContractRecord]:
        """Programmes linked to this one by chain id or prior-year links. Never the whole book."""
        target = db.get(ContractRecord, programme_id)
        if not target:
            return []
        chain_recs: dict[str, ContractRecord] = {target.programme_id: target}
        if target.chain_id:
            for rec in db.query(ContractRecord).filter(ContractRecord.chain_id == target.chain_id).all():
                chain_recs[rec.programme_id] = rec
        changed = True
        while changed:
            changed = False
            for rec in list(chain_recs.values()):
                if rec.prior_contract_id and rec.prior_contract_id not in chain_recs:
                    prior = db.get(ContractRecord, rec.prior_contract_id)
                    if prior:
                        chain_recs[prior.programme_id] = prior
                        changed = True
            if chain_recs:
                for child in db.query(ContractRecord).filter(ContractRecord.prior_contract_id.in_(list(chain_recs.keys()))).all():
                    if child.programme_id not in chain_recs:
                        chain_recs[child.programme_id] = child
                        changed = True
        return sorted(chain_recs.values(), key=lambda rec: (rec.treaty_year, rec.programme_id))

    def related_programmes(self, programme_id: str) -> list[RelatedProgramme] | None:
        with get_session() as db:
            target = db.get(ContractRecord, programme_id)
            if not target:
                return None
            return [
                RelatedProgramme(
                    programme_id=rec.programme_id,
                    cedent_name=rec.cedent_name,
                    programme_name=rec.programme_name,
                    treaty_year=rec.treaty_year,
                    renewal_period=rec.renewal_period,
                    inception_date=rec.inception_date,
                    expiry_date=rec.expiry_date,
                    status=rec.status,
                    direction=rec.direction,
                    is_hedge=is_hedge_direction(rec.direction),
                    structure=rec.structure,
                )
                for rec in self._chain_records(db, programme_id)
            ]

    def bound_pricing_slots(self) -> list[PricingBinding]:
        """Pricing outputs that already have a CMS layer and an incoming edge, across programmes."""
        found: list[PricingBinding] = []
        with get_session() as db:
            rows = db.query(ContractRecord.programme_id, ContractRecord.graph_json).all()
            for programme_id, raw in rows:
                graph = GraphSpec.model_validate_json(raw)
                incoming = {edge.target for edge in graph.edges}
                for node in graph.nodes:
                    if node.node_type != NodeType.PRICING_OUTPUT or node.node_id not in incoming:
                        continue
                    contract_id = str(node.params.get("contractId") or "").strip()
                    layer_id = str(node.params.get("layerNodeId") or node.params.get("layerId") or "").strip()
                    if contract_id and layer_id:
                        found.append(PricingBinding(
                            contract_id=contract_id,
                            layer_id=layer_id,
                            layer_node_id=layer_id,
                            programme_id=programme_id,
                        ))
        return found

    def get_renewal_chain(self, programme_id: str) -> list[RenewalChainRow]:
        """Return all programmes in the YoY renewal chain ordered newest year first, with YoY deltas."""
        with get_session() as db:
            ordered_asc = self._chain_records(db, programme_id)
            if not ordered_asc:
                return []
            by_id = {r.programme_id: r for r in ordered_asc}

            ours_by_id = {}
            for r in ordered_asc:
                graph = _graph_from_stored_json(r.graph_json, r.programme_id, r.programme_name)
                ours_by_id[r.programme_id] = programme_our_amount(
                    SimpleNamespace(
                        programme_id=r.programme_id,
                        status=r.status,
                        signed_line=r.signed_line,
                        estimated_signed_line=getattr(r, "estimated_signed_line", None),
                        contract_written_line=contract_lines(r)[0],
                        contract_signed_line=contract_lines(r)[1],
                        contract_signed_line_set=False if signed_line_unset(r) else None,
                        written_line=r.written_line,
                        limit=r.limit,
                        deposit_premium=r.deposit_premium,
                        graph=graph,
                    )
                )

            rows: list[RenewalChainRow] = []
            for idx, r in enumerate(ordered_asc):
                prof = ProgrammeProfile(**json.loads(r.profile_json)) if r.profile_json else ProgrammeProfile()
                prior_rec = by_id.get(r.prior_contract_id) if r.prior_contract_id else (ordered_asc[idx - 1] if idx > 0 else None)
                yoy_lim = round(r.limit - prior_rec.limit, 2) if prior_rec else None
                yoy_rol = round((r.rol - prior_rec.rol) * 100.0, 2) if prior_rec else None
                yoy_prem = round(r.deposit_premium - prior_rec.deposit_premium, 2) if prior_rec else None
                ours = ours_by_id[r.programme_id]
                chain_graph = _graph_from_stored_json(r.graph_json, r.programme_id, r.programme_name)
                prior_ours = ours_by_id.get(prior_rec.programme_id) if prior_rec else None
                yoy_our_lim = (
                    round(ours.our_limit - prior_ours.our_limit, 2)
                    if prior_ours and ours.our_limit is not None and prior_ours.our_limit is not None
                    else None
                )
                yoy_our_prem = (
                    round(ours.our_premium - prior_ours.our_premium, 2)
                    if prior_ours and ours.our_premium is not None and prior_ours.our_premium is not None
                    else None
                )
                rows.append(
                    RenewalChainRow(
                        programme_id=r.programme_id,
                        unique_code=prof.unique_code or r.programme_id,
                        programme_name=r.programme_name,
                        treaty_year=r.treaty_year,
                        renewal_period=r.renewal_period,
                        inception_date=r.inception_date,
                        expiry_date=r.expiry_date,
                        status=r.status,
                        prior_contract_id=r.prior_contract_id,
                        limit=r.limit,
                        attachment=r.attachment,
                        deposit_premium=r.deposit_premium,
                        rol_pct=round(r.rol * 100.0, 2),
                        signed_line=r.signed_line,
                        rarc_total_pct=displayed_programme_rarc(
                            chain_graph,
                            deal_status=r.status,
                            written_line=contract_lines(r)[0],
                            signed_line=contract_lines(r)[1],
                            programme_id=r.programme_id,
                        ),
                        yoy_limit_delta_m=yoy_lim,
                        yoy_rol_delta_pts=yoy_rol,
                        yoy_premium_delta_m=yoy_prem,
                        our_limit=ours.our_limit,
                        our_premium=ours.our_premium,
                        share_basis=ours.basis,
                        yoy_our_limit_delta_m=yoy_our_lim,
                        yoy_our_premium_delta_m=yoy_our_prem,
                        is_current=(r.programme_id == programme_id),
                    )
                )
            return list(reversed(rows))

    def current_entity_hashes(self) -> dict[str, str]:
        hashes: dict[str, str] = {}
        for c in self.list_contracts():
            hashes[c.programme_id] = c.content_hash
            hashes[c.uplift_set.uplift_set_id] = c.uplift_set.content_hash
            hashes[c.graph.graph_id] = c.graph.content_hash
        return hashes
