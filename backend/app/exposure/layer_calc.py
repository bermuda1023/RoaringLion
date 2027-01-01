"""Exposure Eclipse reinsurance layer calculation engine.

Ported directly from ExposureEclipse ``backend/app/services/layer_calc.py`` and
extended with a pure adapter to read a RoaringLion ``ContractFull`` layer stack
(OCC_XL, AGG_XL, CASCADING_TOWER, AGG_QUOTA_SHARE, ILW_OPTION) without mutating CMS.

Concepts (industry-standard XOL math):
    ground_up_loss = TIV * damage_ratio       (or supplied directly)
    loss_to_layer  = max(0, min(gross - deductible, limit))
    ceded_loss     = loss_to_layer * share
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.engine.pricing_link import LAYER_NODE_TYPES, pricing_wired_layer_ids
from app.models.enums import NodeType
from app.models.phase1 import ContractFull
from app.services.our_share import layer_hundred, layer_share, signed_line_only, tranche_node

DEFAULT_SWEEP_DAMAGE_RATIOS: tuple[float, ...] = (
    0.005, 0.01, 0.02, 0.05, 0.10, 0.15, 0.20, 0.30, 0.50, 0.75, 1.00,
)


@dataclass(slots=True, frozen=True)
class LayerTerms:
    """One layer's deterministic terms (all currency amounts in $M)."""

    deductible: float
    limit: float
    share: float = 1.0
    name: str | None = None
    layer_id: str | None = None
    layer_code: str | None = None
    layer_type: str = "OCC_XL"
    cession_share: float | None = None  # non-None for proportional/quota-share layers
    is_ilw: bool = False
    ilw_trigger_type: str | None = None  # BINARY | PRO_RATA
    ilw_exhaustion_bn: float | None = None
    franchise: float = 0.0
    per_event_cap: float | None = None
    num_lines: float = 0.0
    retention_line: float = 0.0
    subject_sum_insured: float = 0.0
    tower_id: str | None = None
    tower_index: int = 0
    # None is an unlimited annual cap. 0 is one occurrence limit for the year.
    reinstatements: float | None = None
    # False when the count was not stored. Pricing must not treat that as unlimited or as one shot.
    reinstatements_known: bool = True

    def __post_init__(self) -> None:
        if self.deductible < 0:
            raise ValueError(f"deductible must be >= 0, got {self.deductible}")
        if self.limit <= 0:
            raise ValueError(f"limit must be > 0, got {self.limit}")
        if not 0.0 <= self.share <= 1.0:
            raise ValueError(f"share must be in [0, 1], got {self.share}")


@dataclass(slots=True, frozen=True)
class LayerOutcome:
    """Per-layer result for one deterministic scenario ($M)."""

    layer_id: str | None
    layer_code: str | None
    layer_type: str
    name: str | None
    deductible: float
    limit: float
    share: float
    loss_to_layer: float
    ceded_loss: float
    exhausted: bool
    filtered_out: bool = False
    filter_reason: str | None = None
    upstream_filters: tuple[str, ...] = ()


@dataclass(slots=True, frozen=True)
class FilterRoutingResult:
    """Result of evaluating Structuring Studio REGION_PERIL_FILTER nodes upstream of a layer."""

    passed: bool
    filter_reason: str | None = None
    upstream_filters: tuple[str, ...] = ()


PERIL_ALIASES: dict[str, str] = {
    "WS": "WS",
    "WIND": "WS",
    "WINDSTORM": "WS",
    "HURRICANE": "WS",
    "US_HURRICANE": "WS",
    "TC": "WS",
    "TYPHOON": "WS",
    "CYCLONE": "WS",
    "EQ": "EQ",
    "EARTHQUAKE": "EQ",
    "US_EARTHQUAKE": "EQ",
    "WF": "WF",
    "WILDFIRE": "WF",
    "FIRE": "FR",
    "FR": "FR",
    "FL": "FL",
    "FLOOD": "FL",
    "CS": "CS",
    "SCS": "CS",
    "CONVECTIVE": "CS",
    "TORNADO": "CS",
    "HAIL": "CS",
    "WT": "WT",
    "WINTERSTORM": "WT",
    "WINTER_STORM": "WT",
    "FREEZE": "WT",
    "TR": "TR",
    "TERRORISM": "TR",
}

US_STATE_CODES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO",
    "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA",
    "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "PR",
})


def normalize_peril_code(peril: str | None) -> str | None:
    if not peril:
        return None
    raw = peril.strip().upper().replace(" ", "_").replace("-", "_")
    return PERIL_ALIASES.get(raw, raw)


def normalize_region_code(region: str | None) -> str | None:
    if not region:
        return None
    r = region.strip().upper()
    if not r:
        return None
    if r in US_STATE_CODES:
        return f"US-{r}"
    return r


def normalize_event_region_perils(
    *,
    event_peril: str | None = None,
    event_regions: list[str] | None = None,
    event_region_perils: list[str] | None = None,
) -> tuple[str | None, list[str], list[str]]:
    """Normalize event loss-type tags into (peril_code, regions, region_peril_keys)."""
    peril = normalize_peril_code(event_peril)
    regions: list[str] = []
    for r in event_regions or []:
        nr = normalize_region_code(r)
        if nr and nr not in regions:
            regions.append(nr)

    rps: list[str] = []
    for rp in event_region_perils or []:
        cleaned = rp.strip().upper()
        if cleaned and cleaned not in rps:
            rps.append(cleaned)
            if "-" in cleaned:
                reg_part, p_part = cleaned.rsplit("-", 1)
                if not peril:
                    peril = normalize_peril_code(p_part)
                if reg_part not in regions:
                    regions.append(reg_part)

    if peril and regions and not rps:
        rps = [f"{r}-{peril}" for r in regions]
    return peril, regions, rps


def _filter_node_matches(
    params: dict,
    *,
    event_peril: str | None,
    event_regions: list[str],
    event_rps: list[str],
) -> tuple[bool, str]:
    """Evaluate one Structuring Studio REGION_PERIL_FILTER node against event loss tags."""
    explicit = [str(k).strip().upper() for k in (params.get("regionPerils") or []) if str(k).strip()]
    zones = [str(z).strip().upper() for z in (params.get("zones") or params.get("regions") or []) if str(z).strip()]
    perils = [normalize_peril_code(str(p)) or str(p).strip().upper() for p in (params.get("perils") or []) if str(p).strip()]

    if params.get("matchNone") is True and not explicit and not zones and not perils:
        return False, "NONE"
    if ("ALL" in explicit and not zones and not perils) or (not explicit and not zones and not perils):
        return True, "ALL"

    # Describe filter scope for clear user feedback
    criteria_parts: list[str] = []
    if explicit and "ALL" not in explicit:
        criteria_parts.append(", ".join(explicit))
    if zones and "ALL" not in zones:
        criteria_parts.append("Zones: " + ", ".join(zones))
    if perils and "ALL" not in perils:
        criteria_parts.append("Perils: " + ", ".join(perils))
    criteria_desc = "; ".join(criteria_parts) or "ALL"

    # Build candidate (region, peril, rp) tuples from event tags
    candidates: list[tuple[str | None, str | None, str | None]] = []
    if event_rps:
        for rp in event_rps:
            if "-" in rp:
                reg, p = rp.rsplit("-", 1)
                candidates.append((reg, normalize_peril_code(p), rp))
            else:
                candidates.append((None, event_peril, rp))
    elif event_regions:
        for reg in event_regions:
            rp = f"{reg}-{event_peril}" if event_peril else None
            candidates.append((reg, event_peril, rp))
    elif event_peril:
        candidates.append((None, event_peril, None))
    else:
        return True, criteria_desc

    explicit_set = {k for k in explicit if k != "ALL"}
    zone_set = {z for z in zones if z != "ALL"}
    peril_set = {p for p in perils if p != "ALL"}

    for cand_reg, cand_peril, cand_rp in candidates:
        # 1. Explicit regionPerils match
        if explicit_set and cand_rp:
            if cand_rp in explicit_set:
                return True, criteria_desc
            # Also allow zone-level prefix match when explicit has e.g. US-FL-WS and cand_rp is US-FL-WS
            if cand_peril and cand_reg:
                for exp_key in explicit_set:
                    if "-" in exp_key:
                        exp_reg, exp_p = exp_key.rsplit("-", 1)
                        if exp_p == cand_peril and (cand_reg == exp_reg or cand_reg.startswith(exp_reg + "-")):
                            return True, criteria_desc

        # 2. Zones / perils criteria match
        if zone_set or peril_set:
            zone_ok = True
            if zone_set:
                zone_ok = bool(
                    cand_reg
                    and any(cand_reg == z or cand_reg.startswith(z + "-") or z.startswith(cand_reg + "-") for z in zone_set)
                )
            peril_ok = True
            if peril_set:
                peril_ok = bool(cand_peril and cand_peril in peril_set)
            if zone_ok and peril_ok:
                return True, criteria_desc

    return False, criteria_desc


def evaluate_layer_filter_routing(
    contract: ContractFull,
    *,
    event_peril: str | None = None,
    event_regions: list[str] | None = None,
    event_region_perils: list[str] | None = None,
) -> dict[str, FilterRoutingResult]:
    """Traverse the programme's Structuring Studio DAG to evaluate REGION_PERIL_FILTER nodes per layer.

    A layer receives the event if AT LEAST ONE upstream path from a source/root node
    passes every REGION_PERIL_FILTER node along that path. If ALL upstream paths are
    blocked by non-matching filter nodes, the layer is marked ``passed=False`` with
    the exact blocking filter node label(s) and allowed criteria.
    """
    peril, regions, rps = normalize_event_region_perils(
        event_peril=event_peril,
        event_regions=event_regions,
        event_region_perils=event_region_perils,
    )
    if not peril and not regions and not rps:
        return {}

    event_desc = ", ".join(rps) if rps else " / ".join(filter(None, [peril, ", ".join(regions)]))
    nodes_by_id = {n.node_id: n for n in contract.graph.nodes}
    incoming: dict[str, list[str]] = {n.node_id: [] for n in contract.graph.nodes}
    for e in contract.graph.edges:
        if e.target in incoming:
            incoming[e.target].append(e.source)

    source_types = {NodeType.LOSS_SOURCE, NodeType.INDUSTRY_INDEX_SOURCE, NodeType.PORTFOLIO_ROLLUP}
    layer_types = {
        NodeType.OCC_XL,
        NodeType.AGG_XL,
        NodeType.CASCADING_TOWER,
        NodeType.QUOTA_SHARE,
        NodeType.AGG_QUOTA_SHARE,
        NodeType.SURPLUS_SHARE,
        NodeType.ILW_OPTION,
    }

    routing: dict[str, FilterRoutingResult] = {}

    for node in contract.graph.nodes:
        if node.node_type not in layer_types:
            continue

        # Collect all upstream paths from source/root to this layer (bounded for safety)
        paths: list[list[str]] = []

        def _dfs(curr: str, path: list[str]) -> None:
            if len(paths) >= 64:
                return
            parents = [p for p in incoming.get(curr, []) if p in nodes_by_id and p not in path]
            if not parents or nodes_by_id[curr].node_type in source_types:
                paths.append(list(reversed(path)))
                return
            for p in parents:
                _dfs(p, [*path, p])

        _dfs(node.node_id, [node.node_id])

        seen_filters: list[str] = []
        blocking_msgs: list[str] = []
        any_path_open = False

        for path in paths:
            path_blocked = False
            for nid in path[:-1]:
                up_node = nodes_by_id[nid]
                if up_node.node_type == NodeType.REGION_PERIL_FILTER:
                    lbl = up_node.label or up_node.node_id
                    if lbl not in seen_filters:
                        seen_filters.append(lbl)
                    matched, criteria = _filter_node_matches(
                        up_node.params or {},
                        event_peril=peril,
                        event_regions=regions,
                        event_rps=rps,
                    )
                    if not matched:
                        path_blocked = True
                        msg = f"Filtered out by '{lbl}' (allows {criteria}; event is {event_desc})"
                        if msg not in blocking_msgs:
                            blocking_msgs.append(msg)
                        break
            if not path_blocked:
                any_path_open = True

        res = FilterRoutingResult(
            passed=any_path_open,
            filter_reason=None if any_path_open else (blocking_msgs[0] if blocking_msgs else "Filtered out by upstream filter node"),
            upstream_filters=tuple(seen_filters),
        )
        routing[node.node_id] = res
        # Propagate to CASCADING_TOWER tranches
        if node.node_type == NodeType.CASCADING_TOWER:
            for s_idx in range(1, len((node.params or {}).get("layers") or []) + 1):
                routing[f"{node.node_id}-t{s_idx}"] = res

    return routing


@dataclass(slots=True, frozen=True)
class ScenarioResult:
    """One deterministic loss scenario evaluated through the client's layer stack."""

    label: str | None
    tiv: float | None
    damage_ratio: float | None
    ground_up_loss: float
    layers: list[LayerOutcome]
    total_ceded: float
    cedent_net_loss: float


def _surplus_theta(terms: LayerTerms) -> float:
    """Kernel surplus cession. A missing sum insured is full capacity, not zero."""
    lines = terms.num_lines
    retention = terms.retention_line
    if lines <= 0.0 or retention <= 0.0:
        return 0.0
    full_capacity = (lines + 1.0) * retention
    sum_insured = terms.subject_sum_insured if terms.subject_sum_insured > 0.0 else full_capacity
    full_share = lines / (lines + 1.0)
    if sum_insured > 0.0:
        return min(full_share, max(0.0, (sum_insured - retention) / sum_insured))
    return full_share


def _surplus_pre_share(loss: float, terms: LayerTerms) -> float:
    theta = _surplus_theta(terms)
    if terms.num_lines <= 0.0 or terms.retention_line <= 0.0 or loss <= 0.0 or theta <= 0.0:
        return 0.0
    cap = terms.num_lines * terms.retention_line
    return min(cap, theta * loss)


def _outcome(terms: LayerTerms, in_layer: float) -> LayerOutcome:
    ceded = in_layer * terms.share
    return LayerOutcome(
        layer_id=terms.layer_id,
        layer_code=terms.layer_code,
        layer_type=terms.layer_type,
        name=terms.name,
        deductible=round(terms.deductible, 4),
        limit=round(terms.limit, 4),
        share=round(terms.share, 6),
        loss_to_layer=round(in_layer, 4),
        ceded_loss=round(ceded, 4),
        exhausted=in_layer >= terms.limit - 1e-9,
    )


def apply_aggregate_year(losses: list[float], terms: LayerTerms) -> list[LayerOutcome]:
    """One year of an aggregate XL. Each event sees the subject already used this year.

    A single call to apply_layer has no memory of an earlier event, so two events in
    one year were each priced as if the aggregate had not moved. This walks the year
    the same way the kernel does: subject accumulates, and the layer pays the new
    slice of the aggregate limit.
    """
    if terms.layer_type != NodeType.AGG_XL.value:
        return [apply_layer(loss, terms) for loss in losses]
    cum_subject = 0.0
    cum_layer = 0.0
    attachment = max(terms.deductible, 0.0)
    outcomes: list[LayerOutcome] = []
    for raw in losses:
        gross = max(0.0, float(raw))
        if gross <= 0.0 or (terms.franchise > 0.0 and gross < terms.franchise):
            outcomes.append(_outcome(terms, 0.0))
            continue
        capped = min(gross, terms.per_event_cap) if (terms.per_event_cap is not None and terms.per_event_cap >= 0.0) else gross
        cum_subject += capped
        target = min(max(cum_subject - attachment, 0.0), max(terms.limit, 0.0))
        in_layer = max(target - cum_layer, 0.0)
        cum_layer += in_layer
        outcomes.append(_outcome(terms, in_layer))
    return outcomes


def apply_layer(gross_loss: float, terms: LayerTerms) -> LayerOutcome:
    """Run one gross loss ($M) through one layer."""
    gross = max(0.0, float(gross_loss))
    if terms.layer_type == NodeType.SURPLUS_SHARE.value:
        in_layer = _surplus_pre_share(gross, terms)
    elif terms.layer_type in (NodeType.QUOTA_SHARE.value, NodeType.AGG_QUOTA_SHARE.value):
        if terms.cession_share is None:
            raise ValueError("Cession is missing. Enter the cession before this layer can be priced.")
        in_layer = min(gross * terms.cession_share, terms.limit)
    elif terms.cession_share is not None:
        in_layer = min(gross * terms.cession_share, terms.limit)
    elif terms.is_ilw:
        # ILW trigger/exhaustion are in $Bn while gross_loss is in $M
        gross_bn = gross / 1000.0
        trigger_bn = terms.deductible
        if gross_bn < trigger_bn:
            in_layer = 0.0
        elif (terms.ilw_trigger_type or "BINARY").upper() == "PRO_RATA" and terms.ilw_exhaustion_bn and terms.ilw_exhaustion_bn > trigger_bn:
            frac = min(1.0, (gross_bn - trigger_bn) / (terms.ilw_exhaustion_bn - trigger_bn))
            in_layer = terms.limit * frac
        else:
            in_layer = terms.limit
    else:
        if terms.franchise > 0.0 and gross < terms.franchise:
            in_layer = 0.0
        else:
            subject = (
                min(gross, terms.per_event_cap)
                if (terms.layer_type == NodeType.AGG_XL.value and terms.per_event_cap is not None and terms.per_event_cap >= 0.0)
                else gross
            )
            in_layer = max(0.0, min(subject - terms.deductible, terms.limit))

    return _outcome(terms, in_layer)


def apply_cascading_period(losses: list[float], tranches: list[LayerTerms]) -> list[list[LayerOutcome]]:
    """One year of a cascading tower. Later events drop by limit already eroded below them.

    A franchise that is not reached pays nothing and does not erode the layer. The corridor
    between attachments stays retained until the underlying limit is used.
    """
    cum_used = [0.0] * len(tranches)
    annual_caps: list[float] = []
    for terms in tranches:
        if not terms.reinstatements_known:
            name = terms.name or terms.layer_id or "layer"
            raise ValueError(
                f"{name}: reinstatements are missing. Enter a count, or mark the layer Unlimited."
            )
        if terms.reinstatements is None:
            annual_caps.append(float("inf"))
        else:
            annual_caps.append((1.0 + max(0.0, float(terms.reinstatements))) * terms.limit)
    events: list[list[LayerOutcome]] = []
    for raw in losses:
        gross = max(0.0, float(raw))
        eroded_below = 0.0
        cursor = 0.0
        row: list[LayerOutcome] = []
        for index, terms in enumerate(tranches):
            cap = annual_caps[index]
            if math.isfinite(cap):
                rem_before = max(cap - cum_used[index], 0.0)
                eroded_here = max(cap - rem_before, 0.0)
            else:
                rem_before = float("inf")
                eroded_here = 0.0
            attachment = max(terms.deductible, 0.0)
            a_eff = attachment if index == 0 else max(cursor, max(attachment - eroded_below, 0.0))
            franchise_blocks = terms.franchise > 0.0 and gross < terms.franchise
            in_layer = 0.0
            if not franchise_blocks:
                avail = min(max(terms.limit, 0.0), rem_before)
                if avail > 1e-12:
                    in_layer = min(max(gross - a_eff, 0.0), avail)
                if in_layer > 0.0:
                    cum_used[index] += in_layer
                cursor = a_eff + in_layer
            eroded_below += eroded_here
            row.append(_outcome(terms, in_layer))
        events.append(row)
    return events


def apply_stack(
    gross_loss: float,
    layers: list[LayerTerms],
    *,
    industry_gross_loss: float | None = None,
    filter_routing: dict[str, FilterRoutingResult] | None = None,
) -> list[LayerOutcome]:
    """Run one gross loss through every layer in the stack, respecting Structuring Studio filter nodes.

    When ``industry_gross_loss`` is provided for a mixed stack containing both
    client-UNL layers and ILW layers, ILW layers are evaluated against
    ``industry_gross_loss`` while non-ILW layers use ``gross_loss``.
    When ``filter_routing`` marks a layer as filtered out, that layer receives
    $0 loss and is tagged with ``filtered_out=True`` and ``filter_reason``.
    """
    outcomes: list[LayerOutcome] = []
    index = 0
    while index < len(layers):
        layer = layers[index]
        group_end = index + 1
        if layer.tower_id:
            while group_end < len(layers) and layers[group_end].tower_id == layer.tower_id:
                group_end += 1
        group = layers[index:group_end]
        index = group_end
        route = filter_routing.get(layer.layer_id or "") if filter_routing else None
        if route is not None and not route.passed:
            outcomes.append(
                LayerOutcome(
                    layer_id=layer.layer_id,
                    layer_code=layer.layer_code,
                    layer_type=layer.layer_type,
                    name=layer.name,
                    deductible=round(layer.deductible, 4),
                    limit=round(layer.limit, 4),
                    share=round(layer.share, 6),
                    loss_to_layer=0.0,
                    ceded_loss=0.0,
                    exhausted=False,
                    filtered_out=True,
                    filter_reason=route.filter_reason,
                    upstream_filters=route.upstream_filters,
                )
            )
            for _extra in group[1:]:
                outcomes.append(
                    LayerOutcome(
                        layer_id=_extra.layer_id,
                        layer_code=_extra.layer_code,
                        layer_type=_extra.layer_type,
                        name=_extra.name,
                        deductible=round(_extra.deductible, 4),
                        limit=round(_extra.limit, 4),
                        share=round(_extra.share, 6),
                        loss_to_layer=0.0,
                        ceded_loss=0.0,
                        exhausted=False,
                        filtered_out=True,
                        filter_reason=route.filter_reason,
                        upstream_filters=route.upstream_filters,
                    )
                )
            continue

        if layer.tower_id:
            bases = apply_cascading_period([gross_loss], group)[0]
        else:
            bases = [
                apply_layer(
                    industry_gross_loss if (one.is_ilw and industry_gross_loss is not None) else gross_loss,
                    one,
                )
                for one in group
            ]
        for base in bases:
            if route is not None and route.upstream_filters:
                outcomes.append(
                    LayerOutcome(
                        layer_id=base.layer_id,
                        layer_code=base.layer_code,
                        layer_type=base.layer_type,
                        name=base.name,
                        deductible=base.deductible,
                        limit=base.limit,
                        share=base.share,
                        loss_to_layer=base.loss_to_layer,
                        ceded_loss=base.ceded_loss,
                        exhausted=base.exhausted,
                        filtered_out=False,
                        filter_reason=None,
                        upstream_filters=route.upstream_filters,
                    )
                )
            else:
                outcomes.append(base)
    return outcomes


def run_scenario(
    layers: list[LayerTerms],
    *,
    gross_loss: float | None = None,
    tiv: float | None = None,
    damage_ratio: float | None = None,
    label: str | None = None,
    industry_gross_loss: float | None = None,
    filter_routing: dict[str, FilterRoutingResult] | None = None,
) -> ScenarioResult:
    """Evaluate one deterministic scenario through the layer stack."""
    if gross_loss is None:
        if tiv is None or damage_ratio is None:
            raise ValueError("run_scenario needs either gross_loss or (tiv + damage_ratio)")
        gross_loss = tiv * damage_ratio
    elif tiv is not None and damage_ratio is None and tiv > 0:
        damage_ratio = gross_loss / tiv

    outcomes = apply_stack(
        gross_loss,
        layers,
        industry_gross_loss=industry_gross_loss,
        filter_routing=filter_routing,
    )
    total_ceded = sum(o.ceded_loss for o in outcomes)
    return ScenarioResult(
        label=label,
        tiv=round(tiv, 4) if tiv is not None else None,
        damage_ratio=round(damage_ratio, 6) if damage_ratio is not None else None,
        ground_up_loss=round(gross_loss, 4),
        layers=outcomes,
        total_ceded=round(total_ceded, 4),
        cedent_net_loss=round(max(0.0, gross_loss - total_ceded), 4),
    )


def run_sweep(
    layers: list[LayerTerms],
    tiv: float,
    damage_ratios: tuple[float, ...] = DEFAULT_SWEEP_DAMAGE_RATIOS,
    *,
    industry_tiv: float | None = None,
    filter_routing: dict[str, FilterRoutingResult] | None = None,
) -> list[ScenarioResult]:
    """Run a TIV against a series of damage ratios — yields a payout curve."""
    return [
        run_scenario(
            layers,
            tiv=tiv,
            damage_ratio=dr,
            label=f"{dr * 100:g}% DR",
            industry_gross_loss=(industry_tiv * dr) if industry_tiv is not None else None,
            filter_routing=filter_routing,
        )
        for dr in damage_ratios
    ]


def _to_float(value, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _blank(raw) -> bool:
    return raw is None or (isinstance(raw, str) and not raw.strip())


def _franchise_of(params: dict) -> float:
    raw = params.get("occFranchise")
    if _blank(raw):
        raw = params.get("perEventFranchise")
    return max(0.0, _to_float(raw, 0.0))


def _reinstatements_of(params: dict) -> float | None:
    """Unlimited is the stored choice. A number is that count. A missing key is not a count."""
    if params.get("reinstatementsUnlimited") is True:
        return None
    if "reinstatements" not in params or _blank(params.get("reinstatements")):
        return None
    return float(params["reinstatements"])


def layers_from_contract(contract: ContractFull) -> list[LayerTerms]:
    """Extract deterministic LayerTerms ($M) from a RoaringLion ContractFull's graph.

    When the graph has a Pricing Output, only layers wired to one are returned. A graph
    with no Pricing Output still returns every financial layer.
    """
    terms: list[LayerTerms] = []
    wired = pricing_wired_layer_ids(contract.graph, contract.programme_id)

    def _kept(node_id: str) -> bool:
        return wired is None or node_id in wired

    from app.services.layer_bind import layer_counts_in_bound_totals

    for idx, node in enumerate(contract.graph.nodes):
        if not _kept(node.node_id):
            continue
        if not layer_counts_in_bound_totals(contract.status, node.params or {}):
            continue
        p = node.params or {}
        code = str(p.get("layerCode") or f"L{idx + 1}")
        label = str(p.get("labelName") or node.label or code)
        share_value, _, _ = layer_share(contract, node)
        share = 0.0 if share_value is None else max(0.0, min(1.0, share_value))
        franchise = _franchise_of(p)

        if node.node_type == NodeType.OCC_XL:
            limit = _to_float(p.get("occLimit"), 0.0)
            attach = _to_float(p.get("occAttachment"), 0.0)
            if limit > 0:
                terms.append(
                    LayerTerms(
                        deductible=attach,
                        limit=limit,
                        share=share,
                        name=label,
                        layer_id=node.node_id,
                        layer_code=code,
                        layer_type=node.node_type.value,
                        franchise=franchise,
                    )
                )
        elif node.node_type == NodeType.AGG_XL:
            limit = _to_float(p.get("aggLimit"), 0.0)
            attach = _to_float(p.get("aggAttachment"), 0.0)
            cap_raw = p.get("perEventCap")
            per_event_cap = None if _blank(cap_raw) else max(0.0, _to_float(cap_raw, 0.0))
            if limit > 0:
                terms.append(
                    LayerTerms(
                        deductible=attach,
                        limit=limit,
                        share=share,
                        name=label,
                        layer_id=node.node_id,
                        layer_code=code,
                        layer_type=node.node_type.value,
                        franchise=franchise,
                        per_event_cap=per_event_cap,
                    )
                )
        elif node.node_type == NodeType.CASCADING_TOWER:
            sub_layers = p.get("layers") or []
            for s_idx, sub in enumerate(sub_layers, start=1):
                limit = _to_float(sub.get("occLimit"), 0.0)
                attach = _to_float(sub.get("occAttachment"), 0.0)
                sub_share = layer_share(contract, tranche_node(node, sub))[0]
                if sub_share is None or (_blank(sub.get("placedShare")) and signed_line_only(contract)):
                    sub_share = share
                sub_share = max(0.0, min(1.0, sub_share))
                known = sub.get("reinstatementsUnlimited") is True or (
                    "reinstatements" in sub and not _blank(sub.get("reinstatements"))
                )
                if limit > 0:
                    terms.append(
                        LayerTerms(
                            deductible=attach,
                            limit=limit,
                            share=sub_share,
                            name=f"{label} — Tranche {s_idx}",
                            layer_id=f"{node.node_id}-t{s_idx}",
                            layer_code=f"{code}.{s_idx}",
                            layer_type=node.node_type.value,
                            franchise=_franchise_of(sub),
                            tower_id=node.node_id,
                            tower_index=s_idx,
                            reinstatements=_reinstatements_of(sub) if known else None,
                            reinstatements_known=known,
                        )
                    )
        elif node.node_type == NodeType.SURPLUS_SHARE:
            lines = _to_float(p.get("numLines"), 0.0)
            retention = _to_float(p.get("retentionLine"), 0.0)
            capacity = lines * retention
            subject = _to_float(p.get("subjectSumInsured"), 0.0)
            if subject <= 0.0:
                subject = _to_float(p.get("insuredValue"), 0.0)
            if lines > 0.0 and retention > 0.0 and capacity > 0.0:
                terms.append(
                    LayerTerms(
                        deductible=retention,
                        limit=capacity,
                        share=share,
                        name=label,
                        layer_id=node.node_id,
                        layer_code=code,
                        layer_type=node.node_type.value,
                        num_lines=lines,
                        retention_line=retention,
                        subject_sum_insured=max(0.0, subject),
                    )
                )
        elif node.node_type in (NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE):
            hundred, _premium = layer_hundred(node)
            cession_raw = p.get("cessionShare")
            cession = None if _blank(cession_raw) else max(0.0, min(1.0, _to_float(cession_raw, 0.0)))
            if hundred is not None and hundred > 0:
                terms.append(
                    LayerTerms(
                        deductible=0.0,
                        limit=hundred,
                        share=share,
                        name=label,
                        layer_id=node.node_id,
                        layer_code=code,
                        layer_type=node.node_type.value,
                        cession_share=cession,
                    )
                )
        elif node.node_type == NodeType.ILW_OPTION:
            limit = _to_float(p.get("limit"), 0.0) or _to_float(contract.limit, 0.0)
            trigger_bn = _to_float(p.get("trigger"), 0.0) or _to_float(contract.attachment, 0.0)
            ex_raw = p.get("exhaustion")
            exhaustion_bn = _to_float(ex_raw, 0.0) if ex_raw not in (None, "") else None
            if limit > 0:
                terms.append(
                    LayerTerms(
                        deductible=trigger_bn,
                        limit=limit,
                        share=share,
                        name=label,
                        layer_id=node.node_id,
                        layer_code=code,
                        layer_type=node.node_type.value,
                        is_ilw=True,
                        ilw_trigger_type=str(p.get("triggerType") or "BINARY"),
                        ilw_exhaustion_bn=exhaustion_bn,
                    )
                )

    # Fallback if contract has no graph layer nodes yet (e.g. blank draft).
    # A graph that has layers, none of them wired to a Pricing Output, stays empty.
    has_layer_nodes = any(node.node_type in LAYER_NODE_TYPES for node in contract.graph.nodes)
    if not terms and not has_layer_nodes and _to_float(contract.limit, 0.0) > 0:
        fallback_is_ilw = (
            contract.structure.value == "ILW"
            or contract.instrument.value == "INDUSTRY_INDEX"
        )
        ilw_spec = contract.ilw_spec or {}
        trigger_type = str(ilw_spec.get("triggerType") or "BINARY") if fallback_is_ilw else None
        ex_raw = ilw_spec.get("exhaustionBn") if fallback_is_ilw else None
        exhaustion_bn = _to_float(ex_raw, 0.0) if ex_raw not in (None, "") else None
        programme_share, _, _ = layer_share(contract, None)
        if programme_share is None:
            return terms
        terms.append(
            LayerTerms(
                deductible=max(0.0, _to_float(contract.attachment, 0.0)),
                limit=_to_float(contract.limit, 0.0),
                share=max(0.0, min(1.0, programme_share)),
                name=contract.programme_name,
                layer_id=f"lyr-{contract.programme_id}",
                layer_code="L1",
                layer_type=NodeType.ILW_OPTION.value if fallback_is_ilw else contract.structure.value,
                is_ilw=fallback_is_ilw,
                ilw_trigger_type=trigger_type,
                ilw_exhaustion_bn=exhaustion_bn,
            )
        )
    return terms
