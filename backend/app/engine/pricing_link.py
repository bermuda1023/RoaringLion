"""Pricing Output economics: contract-layer terms applied to the loss stream feeding the node."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.models.domain import MAX_BROKERAGE_PCT, PricingEconomics
from app.models.enums import ContractDirection, NodeType, is_hedge_direction
from app.services.layer_bind import layer_counts_in_bound_totals, layer_status

LAYER_NODE_TYPES = (
    NodeType.OCC_XL,
    NodeType.AGG_XL,
    NodeType.QUOTA_SHARE,
    NodeType.AGG_QUOTA_SHARE,
    NodeType.SURPLUS_SHARE,
    NodeType.ILW_OPTION,
    NodeType.CASCADING_TOWER,
)


@dataclass(slots=True)
class PricingLink:
    source: str
    contract_id: str
    contract_code: str
    contract_name: str
    layer_node_id: str
    layer_label: str
    limit: float | None
    attachment: float | None
    premium: float
    written_line: float
    signed_line: float
    brokerage_pct: float
    layer_code: str = ""
    direction: str = "ASSUMED"
    is_hedge: bool = False
    rolls_up: bool = False
    warnings: list[str] = field(default_factory=list)
    currency: str = ""  # currency of the contract that owns the layer; blank means the modelling programme's


@dataclass(slots=True)
class RollupLayerEntry:
    """One contract layer selected for portfolio rollup, optimizer, or retro allocation."""

    programme_id: str
    cedent_name: str
    programme_name: str
    status: str
    region_perils: list[str]
    layer_id: str
    layer_code: str
    layer_name: str
    signed_line: float
    limit_1x: float
    prem_1x: float
    limit: float
    premium: float
    loss_vec: np.ndarray
    rip_vec: np.ndarray
    loss_vec_1x: np.ndarray
    rip_vec_1x: np.ndarray
    direction: str = "ASSUMED"
    is_hedge: bool = False
    pricing_node_id: str | None = None
    feeder_node_id: str | None = None
    expected_rip: float = 0.0
    expected_rip_1x: float = 0.0
    event_node_id: str | None = None
    event_scale: float = 1.0
    event_scale_1x: float | None = None
    source_programme_id: str = ""
    layer_structure: str = "OCCURRENCE"
    attachment_1x_m: float | None = None
    # Largest event in each trial, scaled like loss_vec_1x. Empty unless a constraint asked for OEP.
    occ_vec_1x: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))
    # Fraction of gross premium. Falls back to the contract's brokerage_pct when omitted on the layer (0 on hedges).
    brokerage_pct: float = 0.0
    no_loss_data: bool = False
    # Contractual 100%-basis maximum paid RIP (`reinstatements * ripRate * prem_1x`; None = unlimited reinstatements).
    max_rip_1x: float | None = 0.0
    # Pro-rata RIP earned per $1M of layer loss (`ripRate * prem_1x / limit_1x`) when `model_el == 0`.
    rip_rate_per_loss: float = 0.0
    # True when the reinstatement amounts were restated on the owner's premium, so they are in
    # the currency of the programme that owns the layer and not of the one that models it.
    rip_in_owner_currency: bool = False
    # Rate from the owner's currency to the modelling programme's. Set when the entry is converted.
    owner_mix_rate: float = 1.0


def node_rip_cap_terms(node: Any, limit_1x: float, prem_1x: float) -> tuple[float | None, float]:
    """Return `(max_rip_1x, rip_rate_per_loss)` for `node` on a 100% basis."""
    if node is None:
        return None, 0.0
    nt = getattr(node, "node_type", None)
    params = getattr(node, "params", None) or {}
    if nt == NodeType.OCC_XL:
        rip_rate = _safe_float(params.get("ripRate"), 0.0)
        reinst = None if bool(params.get("reinstatementsUnlimited")) else _opt_float(params.get("reinstatements"))
        if rip_rate <= 1e-12 or float(prem_1x) <= 1e-12 or (reinst is not None and reinst <= 1e-12):
            return 0.0, 0.0
        max_rip = (float(reinst) * rip_rate * float(prem_1x)) if reinst is not None else None
        per_loss = (rip_rate * float(prem_1x) / float(limit_1x)) if float(limit_1x) > 1e-9 else 0.0
        return max_rip, per_loss
    if nt == NodeType.CASCADING_TOWER:
        subs = params.get("layers", []) or []
        total_cap = 0.0
        has_any_rip = False
        for sub in subs:
            if not isinstance(sub, dict):
                continue
            sr = _safe_float(sub.get("ripRate"), 0.0)
            sp = _safe_float(sub.get("depositPremium"), 0.0)
            if sr <= 1e-12 or sp <= 1e-12:
                continue
            if bool(sub.get("reinstatementsUnlimited")):
                return None, 0.0
            s_reinst = _opt_float(sub.get("reinstatements"))
            if s_reinst is None:
                return None, 0.0
            if s_reinst > 1e-12:
                has_any_rip = True
                total_cap += float(s_reinst) * sr * sp
        return (total_cap, 0.0) if has_any_rip else (None, 0.0)
    # COMBINATION / other layer nodes can aggregate upstream RIP; do not clamp their scaled RIP to 0.
    return None, 0.0


_EMPTY_F64 = np.empty(0, dtype=np.float64)


def deployed_capital_m(limit_m: float, premium_m: float, *, is_hedge: bool = False) -> float:
    """Collateralized fund deployed capital needed for a layer:
    - Assumed (Long): max(0, limit - deposit_premium) (collateral posted net of premium received).
    - Hedge (Ceded/Retro): max(0, deposit_premium) (upfront hedge purchase cost consuming deployable capital).
    """
    if is_hedge:
        return max(0.0, float(premium_m))
    return max(0.0, float(limit_m) - float(premium_m))


def _safe_float(raw: Any, default: float) -> float:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return default
    return float(raw)


def _opt_float(raw: Any) -> float | None:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None
    return float(raw)


_SHARE_EPS = 1e-12


def _blank_share(raw: Any) -> bool:
    return raw is None or (isinstance(raw, str) and raw.strip() == "")


def cascade_participation(node: Any, default_share: float) -> tuple[float, float, float, float, float]:
    """Per-tranche placed share of a cascading tower.

    Returns `(share, premium_100, premium_placed, limit_100, limit_placed)`.

    Each tranche uses its own `placedShare`. A blank tranche uses `default_share`
    (1.0 where the kernel does, the programme line where the book does). When every
    tranche resolves to the same share, that share is returned. When they differ,
    `share` is the limit-weighted average, and the placed premium and limit keep
    each tranche's own share.
    """
    subs = node.params.get("layers") or []
    layers = [layer for layer in subs if isinstance(layer, dict)] if isinstance(subs, list) else []
    if not layers:
        return default_share, 0.0, 0.0, 0.0, 0.0
    shares: list[float] = []
    prem_100 = prem_placed = lim_100 = lim_placed = 0.0
    for layer in layers:
        raw = layer.get("placedShare")
        share = default_share if _blank_share(raw) else float(raw)
        dep = _safe_float(layer.get("depositPremium"), 0.0)
        lim = _safe_float(layer.get("occLimit"), 0.0)
        shares.append(share)
        prem_100 += dep
        prem_placed += dep * share
        lim_100 += lim
        lim_placed += lim * share
    if all(abs(share - shares[0]) <= _SHARE_EPS for share in shares):
        share = shares[0]
    elif lim_100 > _SHARE_EPS:
        share = lim_placed / lim_100
    elif prem_100 > _SHARE_EPS:
        share = prem_placed / prem_100
    else:
        share = sum(shares) / len(shares)
    return share, prem_100, prem_placed, lim_100, lim_placed


def _kernel_share(node: Any, programme: Any = None, default_signed: float = 1.0) -> float:
    """The share the Rust kernel (`_priced_placed_share`) actually applied."""
    explicit = _opt_float(node.params.get("placedShare"))
    if programme is not None and node.node_type != NodeType.CASCADING_TOWER:
        from app.services.our_share import layer_share

        share, basis, _label = layer_share(programme, node)
        # A layer with no line of its own was priced at the programme's line, not at 100%.
        if share is not None and (explicit is None or (basis == "ESTIMATED_SIGNED" and explicit <= 1e-12)):
            return float(share)
    return default_signed if explicit is None else explicit


def _blank_line(programme: Any, default: float) -> float:
    """The line the programme gives a layer or tower tranche that has none of its own."""
    from types import SimpleNamespace

    from app.services.our_share import layer_share

    share, _basis, _label = layer_share(programme, SimpleNamespace(params={}, node_type="OCC_XL"))
    return default if share is None else float(share)


def _has_no_line(node: Any, programme: Any) -> bool:
    from app.services.our_share import layer_share

    return _opt_float(node.params.get("placedShare")) is None and layer_share(programme, node)[1] != "ESTIMATED_SIGNED"


def book_participation(node: Any, programme: Any) -> tuple[float, float, float, float | None, float | None]:
    """Our line on one layer, from the one share rule (`our_share.layer_share`).

    Returns `(share, premium_100, premium_placed, limit_100, limit_placed)`; the two limits are
    None outside a cascading tower. Pricing Output, slice rollup, optimizer, Deal Analytics, the
    tear sheets and the layer list all take our line from here or from `layer_share` directly.
    """
    from app.services.our_share import layer_share

    share, basis, _label = layer_share(programme, node)
    if node.node_type == NodeType.CASCADING_TOWER:
        placed = cascade_participation(node, _blank_line(programme, 1.0))
        if basis != "ESTIMATED_SIGNED" or share is None:
            return placed
        line = float(share)
        return line, placed[1], placed[1] * line, placed[3], placed[3] * line
    prem_100 = _safe_float(node.params.get("depositPremium"), 0.0)
    line = float(share) if share is not None else _kernel_share(node, programme)
    return line, prem_100, prem_100 * line, None, None


def _layer_share_and_premium(
    node: Any,
    default_signed: float = 1.0,
    programme: Any = None,
) -> tuple[float, float]:
    """Share the kernel applied, and deposit at 100% of limit.

    A missing placed share is the caller's booked share. A quote whose placed
    share is zero is priced at its estimated line, which is the share the kernel
    used. A cascading tower uses each tranche's own placed share.
    """
    p = node.params
    if node.node_type == NodeType.CASCADING_TOWER:
        default = default_signed if programme is None else _blank_line(programme, default_signed)
        share, prem_100, _, _, _ = cascade_participation(node, default)
        return share, prem_100
    return _kernel_share(node, programme, default_signed), _safe_float(p.get("depositPremium"), 0.0)


def _node_brokerage_pct(
    node: Any,
    *,
    is_hedge: bool,
    default_brokerage: float = 0.0,
) -> float:
    """The one brokerage rule. Every screen gets its rate from here.

    A layer uses its own `brokeragePct` when one is set, else the contract rate passed as
    `default_brokerage` (the rate the user typed for the deal, never a blended average).
    A hedge pays no brokerage. The rate is kept inside 0 to `MAX_BROKERAGE_PCT`; a value that
    is not a number counts as 0. The layer list (`graph_layers` in `contracts.py`), Pricing
    Output, Dossier, Portfolio Rollup, Optimizer, Deal Analytics and the tear sheets all call
    this function, so they cannot disagree.
    """
    if is_hedge:
        return 0.0
    raw = (getattr(node, "params", None) or {}).get("brokeragePct") if node is not None else None
    if raw is None or raw == "":
        raw = default_brokerage
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if value != value or value < 0.0:
        return 0.0
    return min(value, MAX_BROKERAGE_PCT)


def validate_layer_brokerage(graph: Any, previous: Any = None) -> None:
    """Refuse a graph sent by a client that carries a layer brokerage no other route would accept.

    The rate must be a number from 0 to `MAX_BROKERAGE_PCT`, or absent. Only routes that take a
    graph from outside call this. A rate already stored is priced at the bound
    (`_node_brokerage_pct`), so `previous` lets a save carry an older value it did not change."""
    before = {n.node_id: (n.params or {}).get("brokeragePct") for n in (previous.nodes if previous is not None else [])}
    for node in graph.nodes:
        if node.node_type not in LAYER_NODE_TYPES:
            continue
        raw = (node.params or {}).get("brokeragePct")
        if raw is None or raw == "":
            continue
        if node.node_id in before and type(before[node.node_id]) is type(raw) and before[node.node_id] == raw:
            continue
        ok = isinstance(raw, (int, float)) and not isinstance(raw, bool) and 0 <= raw <= MAX_BROKERAGE_PCT
        if not ok:
            raise ValueError(
                f"{node.label}: brokerage must be a number between 0% and {MAX_BROKERAGE_PCT:.0%}, or left out"
            )


def _layer_limit_1x(node: Any, fallback_limit: float) -> float:
    p = node.params
    if node.node_type == NodeType.CASCADING_TOWER:
        subs = p.get("layers", []) or []
        if not subs:
            return fallback_limit
        total = sum(_safe_float(layer.get("occLimit"), 0.0) for layer in subs)
        return total if total > 0 else fallback_limit
    for key in ("occLimit", "aggLimit", "limit", "aggCap"):
        val = _opt_float(p.get(key))
        if val is not None:
            return val
    return fallback_limit


def _layer_limit_attachment(node: Any) -> tuple[float | None, float | None]:
    p = node.params
    keys = {
        NodeType.OCC_XL: ("occLimit", "occAttachment"),
        NodeType.AGG_XL: ("aggLimit", "aggAttachment"),
        NodeType.ILW_OPTION: ("limit", "trigger"),
    }.get(node.node_type)
    if not keys:
        if node.node_type == NodeType.CASCADING_TOWER:
            subs = p.get("layers", []) or []
            if subs:
                return _opt_float(subs[0].get("occLimit")), _opt_float(subs[0].get("occAttachment"))
        return None, None
    return _opt_float(p.get(keys[0])), _opt_float(p.get(keys[1]))


def _layer_structure_type(node: Any) -> str:
    if node.node_type in (NodeType.AGG_XL, NodeType.AGG_QUOTA_SHARE):
        return "AGGREGATE"
    if node.node_type in (NodeType.QUOTA_SHARE, NodeType.SURPLUS_SHARE):
        return "PROPORTIONAL"
    if node.node_type == NodeType.ILW_OPTION:
        return "ILW"
    return "OCCURRENCE"


def _ratio(num: float, den: float | None) -> float | None:
    return num / den if den else None


def _fmt_m(v: float | None) -> str:
    return "—" if v is None else f"{v:,.4g}m"


def graph_uses_explicit_pricing_links(graph: Any) -> bool:
    """True when a programme graph uses explicit 1:1 Pricing Output -> CMS layer links (or explicitly unlinked outputs)."""
    for node in graph.nodes:
        if node.node_type != NodeType.PRICING_OUTPUT:
            continue
        if str(node.params.get("contractId") or "").strip() or node.params.get("unlinked") is True:
            return True
    return False


def pricing_wired_layer_ids(graph: Any, programme_id: str | None = None) -> set[str] | None:
    """Layer nodes that feed a Pricing Output on this programme.

    ``None`` means the graph has no Pricing Output, so every financial layer still counts.
    An empty set means Pricing Outputs exist and none of them is wired to a layer here.
    A cross-programme link (a different ``contractId``) does not wire this programme's layer.
    """
    nodes = list(getattr(graph, "nodes", []) or [])
    pricing = [node for node in nodes if node.node_type == NodeType.PRICING_OUTPUT]
    if not pricing:
        return None
    by_id = {node.node_id: node for node in nodes}
    edges = list(getattr(graph, "edges", []) or [])
    wired: set[str] = set()
    own = str(programme_id or "").strip()
    for px in pricing:
        cid = str(px.params.get("contractId") or "").strip()
        if cid and own and cid != own:
            continue
        if px.params.get("unlinked") is not True:
            lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            target = by_id.get(lid)
            if target is not None and target.node_type in LAYER_NODE_TYPES:
                wired.add(target.node_id)
        for edge in edges:
            if edge.target != px.node_id:
                continue
            src = by_id.get(edge.source)
            if src is not None and src.node_type in LAYER_NODE_TYPES:
                wired.add(src.node_id)
    return wired


def _feeder_metadata(in_edges: list[Any], nodes_by_id: dict[str, Any]) -> tuple[str | None, str, str]:
    if not in_edges:
        return None, "", ""
    if len(in_edges) == 1:
        src = nodes_by_id.get(in_edges[0].source)
        if src is None:
            return None, "", ""
        code = str(src.params.get("layerCode") or "").strip() if src.node_type in LAYER_NODE_TYPES else ""
        return src.node_id, code, src.label
    sources = [nodes_by_id[e.source] for e in in_edges if e.source in nodes_by_id]
    if not sources:
        return None, "", ""
    return sources[0].node_id, "", " + ".join(s.label for s in sources)


def _unit_rip_ratio(
    in_edges: list[Any],
    nodes_by_id: dict[str, Any],
    ann: np.ndarray,
    rip: np.ndarray,
    upstream_share: float,
    upstream_premium: float | None,
) -> float | None:
    """Expected reinstatement premium per $1 of deposit premium, even when no quote is stored."""
    if upstream_share <= 1e-12:
        return None
    if upstream_premium is not None and upstream_premium > 1e-12:
        if len(rip) == 0:
            return 0.0
        return max(0.0, (float(np.mean(rip)) / upstream_share) / upstream_premium)
    if len(in_edges) != 1:
        return None
    src = nodes_by_id.get(in_edges[0].source)
    if src is None or src.node_type != NodeType.OCC_XL:
        return None
    p = src.params or {}
    occ_limit = _opt_float(p.get("occLimit"))
    rip_rate = _opt_float(p.get("ripRate"))
    if occ_limit is None or occ_limit <= 1e-12 or rip_rate is None or rip_rate <= 1e-12:
        return 0.0
    ann_100 = np.asarray(ann, dtype=np.float64) / upstream_share
    if ann_100.size == 0:
        return 0.0
    raw_reinst = p.get("reinstatements")
    if raw_reinst is None or (isinstance(raw_reinst, str) and not raw_reinst.strip()):
        reinstated = np.maximum(ann_100, 0.0)
    else:
        reinst_count = max(0.0, float(raw_reinst))
        if reinst_count <= 1e-12:
            return 0.0
        reinstated = np.minimum(np.maximum(ann_100, 0.0), reinst_count * occ_limit)
    return max(0.0, float(np.mean(reinstated)) / occ_limit * rip_rate)


def link_loss_rate(link: PricingLink, programme: Any) -> float:
    """Multiplier from the modelling programme's currency to the one of the contract that owns the layer."""
    from app.services.currency import fx_rate, normalise_currency

    model_ccy = normalise_currency(getattr(programme, "currency", None))
    owner_ccy = normalise_currency(link.currency)
    if not model_ccy or not owner_ccy or model_ccy == owner_ccy:
        return 1.0
    return fx_rate(model_ccy, owner_ccy)


def compute_pricing_economics(
    link: PricingLink,
    in_edges: list[Any],
    nodes_by_id: dict[str, Any],
    ann: np.ndarray,
    rip: np.ndarray,
    tvar_250: float,
    *,
    view: str = "ADJUSTED",
    modelling_programme_id: str | None = None,
    programme: Any = None,
) -> PricingEconomics:
    """Losses arriving at the node are already at the upstream layer's placed share; restate them at
    100% and re-apply the linked contract's signed line so a different contract can be priced
    against the same modelled structure.

    The block is in the currency of the contract that owns the layer. The modelled loss is
    converted to it at the plan rate."""
    from app.services.currency import normalise_currency

    warnings = list(link.warnings)
    model_ccy = normalise_currency(getattr(programme, "currency", None))
    currency = normalise_currency(link.currency) or model_ccy
    to_owner = link_loss_rate(link, programme)
    feeder_node_id, feeder_layer_code, feeder_label = _feeder_metadata(in_edges, nodes_by_id)
    upstream_share = 1.0
    upstream_premium: float | None = None
    layer_inputs = [e for e in in_edges if nodes_by_id[e.source].node_type in LAYER_NODE_TYPES]
    if len(in_edges) == 1 and layer_inputs:
        e = layer_inputs[0]
        src = nodes_by_id[e.source]
        share, upstream_premium = _layer_share_and_premium(src, programme=programme)
        upstream_share = share * e.sign * e.weight
        if link.source == "LINKED":
            lim, att = _layer_limit_attachment(src)
            lim = None if lim is None else lim * to_owner
            if att is not None and src.node_type != NodeType.ILW_OPTION:  # an index trigger is never converted
                att *= to_owner
            # Terms typed in two currencies are rounded in each, so a hundredth is not a mismatch.
            tol = 1e-6 if to_owner == 1.0 else 0.01
            if (link.limit is not None and lim is not None and abs(link.limit - lim) > tol) or (
                link.attachment is not None and att is not None and abs(link.attachment - att) > tol
            ):
                unit = "" if to_owner == 1.0 else f" {currency}"
                warnings.append(
                    f"Linked layer is {_fmt_m(link.limit)} xs {_fmt_m(link.attachment)}{unit} but the modelled layer is "
                    f"{_fmt_m(lim)} xs {_fmt_m(att)}{unit}; losses follow the graph."
                )
    elif len(in_edges) > 1:
        warnings.append("Several inputs feed this node; their combined loss is treated as 100% of the linked layer.")
    elif not in_edges:
        warnings.append("Nothing is connected to this node yet.")

    scale = link.signed_line / upstream_share if upstream_share > 0 else 0.0
    # A reinstatement premium restated on the owner's premium is already in the owner's currency.
    rip_scale = scale * to_owner
    if upstream_premium and upstream_premium > 0:
        rip_scale = scale * (link.premium / upstream_premium)

    our_premium = link.premium * link.signed_line
    model_loss = float(np.mean(ann)) * scale
    exp_loss = model_loss
    raw_exp_rip = float(np.mean(rip)) * rip_scale
    exp_rip = raw_exp_rip
    if view == "ADJUSTED" and abs(link.signed_line) > 1e-12:
        from app.engine.experience_blend import economics_expected_rip, economics_from_candidates

        candidates: list[tuple[str, str]] = []
        feeder_src = nodes_by_id.get(feeder_node_id) if feeder_node_id else None
        if (
            modelling_programme_id
            and feeder_node_id
            and feeder_src is not None
            and feeder_src.node_type in LAYER_NODE_TYPES
        ):
            candidates.append((modelling_programme_id, feeder_node_id))
        if link.contract_id and link.layer_node_id:
            candidates.append((link.contract_id, link.layer_node_id))
        exp_loss = economics_from_candidates(
            candidates,
            model_loss,
            float(link.signed_line),
            active_vendor=getattr(programme, "active_model_view", None),
            # A mix saved under the owner's layer is already in the owner's currency.
            rates={link.contract_id: 1.0 / to_owner} if link.contract_id else None,
        ) * to_owner
        model_loss *= to_owner
        max_rip_1x, per_loss = node_rip_cap_terms(feeder_src, float(link.limit or 0.0), float(link.premium or 0.0))
        if max_rip_1x is not None and feeder_src.node_type == NodeType.CASCADING_TOWER and upstream_premium:
            # A tower states its cap on its own premiums. Restate it like the paid amounts.
            max_rip_1x *= link.premium / upstream_premium
        max_rip_line = None if max_rip_1x is None else max_rip_1x * float(link.signed_line)
        exp_rip = economics_expected_rip(
            raw_exp_rip,
            model_loss,
            exp_loss,
            max_rip=max_rip_line,
            rip_rate_per_loss=per_loss,
            view=view,
            is_hedge=bool(link.is_hedge),
        )
    else:
        model_loss *= to_owner
        exp_loss = model_loss
    income = our_premium + exp_rip
    if link.is_hedge:
        # Buying protection: we pay premium + RIP and receive expected recoveries (exp_loss)
        brokerage = 0.0
        net_premium = our_premium
        profit = exp_loss - our_premium - exp_rip
        combined_ratio = (exp_loss / income) if income > 0 else None
    else:
        brokerage = our_premium * link.brokerage_pct
        net_premium = our_premium - brokerage
        profit = income - brokerage - exp_loss
        combined_ratio = ((exp_loss + brokerage) / income) if income > 0 else None
    our_tvar = tvar_250 * scale * to_owner
    rol = _ratio(link.premium, link.limit)
    # Rate change reads this. It stays on the modelled mean, not the experience mix.
    loss_on_line = _ratio(model_loss / link.signed_line, link.limit) if link.signed_line > 0 else None
    if link.premium <= 0:
        warnings.append("Linked layer has no premium, so ratios are unavailable.")

    our_limit_val = link.limit * link.signed_line if link.limit else None
    technical_price: float | None = None
    rate_adequacy_pct: float | None = None
    technical_assumptions = None
    technical_components = None
    technical_assumptions_unset = False
    technical_price_note = None
    if our_limit_val and our_limit_val > 0 and not link.is_hedge:
        from app.services.fund_assumptions import price_for_deal

        unit_rip_ratio = _unit_rip_ratio(in_edges, nodes_by_id, ann, rip, upstream_share, upstream_premium)
        tech = price_for_deal(
            expected_loss_m=max(0.0, exp_loss),
            allocated_capital_m=max(0.0, our_tvar),
            limit_m=our_limit_val,
            expected_rip_m=max(0.0, exp_rip),
            expected_rip_ratio=unit_rip_ratio,
            quoted_rol_pct=(rol * 100.0) if rol is not None else None,
            deal_brokerage=link.brokerage_pct,
        )
        technical_price = tech.technical_premium_m
        rate_adequacy_pct = tech.rate_adequacy_pct
        technical_assumptions = (
            tech.technical_assumptions.model_dump(by_alias=True) if tech.technical_assumptions is not None else None
        )
        technical_components = tech.components_m
        technical_assumptions_unset = tech.assumptions_unset
        technical_price_note = tech.note

    margin_pct = round((profit / our_premium) * 100.0, 2) if our_premium > 0 else None

    return PricingEconomics(
        source=link.source,
        currency=currency,
        contract_id=link.contract_id,
        contract_code=link.contract_code,
        contract_name=link.contract_name,
        direction=link.direction,
        is_hedge=link.is_hedge,
        layer_id=link.layer_node_id,
        layer_node_id=link.layer_node_id,
        layer_code=link.layer_code,
        layer_label=link.layer_label,
        feeder_node_id=feeder_node_id,
        feeder_layer_code=feeder_layer_code,
        feeder_label=feeder_label,
        rolls_up=link.rolls_up,
        limit=link.limit,
        attachment=link.attachment,
        premium=round(link.premium, 6),
        written_line=link.written_line,
        signed_line=link.signed_line,
        our_limit=round(our_limit_val, 6) if our_limit_val else None,
        our_premium=round(our_premium, 6),
        brokerage_pct=0.0 if link.is_hedge else link.brokerage_pct,
        brokerage=round(brokerage, 6),
        net_premium=round(net_premium, 6),
        expected_loss=round(exp_loss, 6),
        expected_rip=round(exp_rip, 6),
        expected_profit=round(profit, 6),
        loss_ratio=round(exp_loss / income, 6) if income > 0 else None,
        combined_ratio=round(combined_ratio, 6) if combined_ratio is not None else None,
        rol=round(rol, 6) if rol is not None else None,
        loss_on_line=round(loss_on_line, 6) if loss_on_line is not None else None,
        multiple=round(rol / loss_on_line, 4) if rol and loss_on_line else None,
        tvar_250=round(our_tvar, 6),
        return_on_tvar=round(profit / our_tvar, 6) if our_tvar > 0 else None,
        technical_price=technical_price,
        rate_adequacy_pct=rate_adequacy_pct,
        technical_assumptions=technical_assumptions,
        technical_components=technical_components,
        technical_assumptions_unset=technical_assumptions_unset,
        technical_price_note=technical_price_note,
        margin_pct=margin_pct,
        warnings=warnings,
    )


ROLLUP_TERM_TYPES = (
    NodeType.OCC_XL,
    NodeType.AGG_XL,
    NodeType.QUOTA_SHARE,
    NodeType.AGG_QUOTA_SHARE,
    NodeType.SURPLUS_SHARE,
    NodeType.ILW_OPTION,
    NodeType.CASCADING_TOWER,
)


def link_catalog_for_programmes(
    programmes: list[Any],
    all_programmes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Contracts a Pricing Output may resolve for this rollup.

    The requested programme set is the scope. A link cannot bring in a contract
    that was not asked for. `all_programmes` may still carry the wider book for
    UNL snapshots; only ids already in `programmes` are kept here.
    """
    allowed = {p.programme_id: p for p in programmes}
    if all_programmes:
        for pid, deal in all_programmes.items():
            if pid in allowed:
                allowed[pid] = allowed[pid]
    return allowed


def extract_rollup_layers(
    programmes: list[Any],
    ann_by_prog: dict[str, dict[str, np.ndarray]],
    rip_by_prog: dict[str, dict[str, np.ndarray]],
    *,
    all_programmes: dict[str, Any] | None = None,
    include_1x: bool = True,
    include_placed: bool = True,
    include_rip_vecs: bool = True,
    consume_maps: bool = False,
    occ_by_prog: dict[str, dict[str, np.ndarray]] | None = None,
    kernel_maps: bool = False,
) -> list[RollupLayerEntry]:
    """Select the layers that roll up into portfolio / optimizer / retro allocation.

    When a programme graph uses explicit 1:1 Pricing Output -> CMS layer links (or explicitly unlinked
    Pricing Outputs), ONLY the linked Pricing Outputs roll up: each takes its modelled loss stream from
    its feeder connection and applies the linked CMS contract layer's terms & signed line. Unlinked
    Pricing Outputs and exploratory canvas layers are excluded from rollups.

    Legacy graphs without any configured Pricing Output links fall back to rolling up their financial-terms
    nodes (skipping any layer already claimed by a linked Pricing Output on another programme).

    Pass `kernel_maps=True` whenever the loss maps come from the kernel. The kernel prices a layer
    with no line of its own at the programme's line (`_priced_placed_share`), so that line is
    divided out before ours goes on. Without the flag such a layer's map is read as 100%.
    """

    def applied_share(node: Any, programme: Any) -> tuple[float, float]:
        share, premium = _layer_share_and_premium(node, programme=programme)
        if not kernel_maps and node.node_type != NodeType.CASCADING_TOWER and _has_no_line(node, programme):
            share = 1.0
        return share, premium

    catalog: dict[str, Any] = dict(all_programmes or {})
    for p in programmes:
        # Prefer the programme instance in `programmes` (preserves branch signed-line overrides).
        catalog[p.programme_id] = p

    entries: list[RollupLayerEntry] = []
    claimed_targets: set[tuple[str, str]] = set()
    legacy_progs: list[Any] = []

    # Pass 1: explicit 1:1 linked Pricing Outputs
    for prog in programmes:
        if not graph_uses_explicit_pricing_links(prog.graph):
            legacy_progs.append(prog)
            continue
        nodes_by_id = {n.node_id: n for n in prog.graph.nodes}
        ann_map = ann_by_prog.pop(prog.programme_id) if consume_maps else ann_by_prog[prog.programme_id]
        rip_map = rip_by_prog.pop(prog.programme_id) if consume_maps else rip_by_prog[prog.programme_id]

        for px in prog.graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            target_cid = str(px.params.get("contractId") or "").strip()
            if not target_cid:
                continue
            target_prog = catalog.get(target_cid)
            if target_prog is None:
                continue
            target_layers = [n for n in target_prog.graph.nodes if n.node_type in LAYER_NODE_TYPES]
            if not target_layers:
                continue
            wanted_lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            if not wanted_lid:
                continue
            target_layer = next((n for n in target_layers if n.node_id == wanted_lid), None)
            if target_layer is None:
                continue
            if not layer_counts_in_bound_totals(target_prog.status, target_layer.params):
                continue
            target_key = (target_prog.programme_id, target_layer.node_id)
            if target_key in claimed_targets:
                continue
            claimed_targets.add(target_key)

            target_signed, target_prem_1x, target_prem_placed, target_limit_1x, target_lim_placed = book_participation(
                target_layer, target_prog
            )
            if target_limit_1x is None or target_lim_placed is None:
                target_limit_1x = _layer_limit_1x(target_layer, target_prog.limit)
                target_lim_placed = target_limit_1x * target_signed
            _, target_att_1x = _layer_limit_attachment(target_layer)
            target_struct = _layer_structure_type(target_layer)

            in_edges = [e for e in prog.graph.edges if e.target == px.node_id and e.source in nodes_by_id]
            feeder_id, _, _ = _feeder_metadata(in_edges, nodes_by_id)
            raw_ann = ann_map[px.node_id]
            raw_rip = rip_map[px.node_id]
            raw_occ = None
            if occ_by_prog is not None:
                raw_occ = (occ_by_prog.get(prog.programme_id) or {}).get(px.node_id)

            layer_inputs: list[Any] = []
            rip_on_owner_premium = False
            if not in_edges:
                inv_up = 0.0
                rip_mult = 1.0
                loss_scale_placed = 0.0
                rip_scale_placed = 0.0
            else:
                upstream_share = 1.0
                upstream_premium: float | None = None
                layer_inputs = [e for e in in_edges if nodes_by_id[e.source].node_type in LAYER_NODE_TYPES]
                if len(in_edges) == 1 and layer_inputs:
                    e = layer_inputs[0]
                    # Restate from the exact share `_priced_placed_share(node, programme=prog)` used in the kernel.
                    share, upstream_premium = applied_share(nodes_by_id[e.source], prog)
                    upstream_share = share * e.sign * e.weight
                inv_up = (1.0 / upstream_share) if upstream_share > 1e-12 else 0.0
                rip_on_owner_premium = bool(upstream_premium and upstream_premium > 0)
                rip_mult = (target_prem_1x / upstream_premium) if (upstream_premium and upstream_premium > 0) else 1.0
                loss_scale_placed = inv_up * target_signed
                rip_scale_placed = inv_up * rip_mult * target_signed

            mean_raw_rip = float(np.mean(raw_rip)) if len(raw_rip) else 0.0
            exp_rip_1x = mean_raw_rip * inv_up * rip_mult
            exp_rip_placed = exp_rip_1x * target_signed

            if include_1x:
                loss_1x = raw_ann if abs(inv_up - 1.0) < 1e-12 else (np.zeros_like(raw_ann) if inv_up == 0.0 else raw_ann * inv_up)
                rip_1x = (
                    (raw_rip if abs(inv_up * rip_mult - 1.0) < 1e-12 else (np.zeros_like(raw_rip) if inv_up == 0.0 else raw_rip * (inv_up * rip_mult)))
                    if include_rip_vecs
                    else _EMPTY_F64
                )
            else:
                loss_1x = _EMPTY_F64
                rip_1x = _EMPTY_F64

            occ_1x = _EMPTY_F64
            if include_1x and raw_occ is not None and len(raw_occ):
                if abs(inv_up - 1.0) < 1e-12:
                    occ_1x = raw_occ
                elif inv_up == 0.0:
                    occ_1x = np.zeros_like(raw_occ)
                else:
                    occ_1x = raw_occ * inv_up

            if include_placed:
                if abs(loss_scale_placed - 1.0) < 1e-12:
                    loss_placed = raw_ann
                elif loss_scale_placed == 0.0:
                    loss_placed = np.zeros_like(raw_ann)
                else:
                    loss_placed = raw_ann * loss_scale_placed
                if include_rip_vecs:
                    if abs(rip_scale_placed - 1.0) < 1e-12:
                        rip_placed = raw_rip
                    elif rip_scale_placed == 0.0:
                        rip_placed = np.zeros_like(raw_rip)
                    else:
                        rip_placed = raw_rip * rip_scale_placed
                else:
                    rip_placed = _EMPTY_F64
            else:
                loss_placed = _EMPTY_F64
                rip_placed = _EMPTY_F64

            target_dir = getattr(target_prog, "direction", ContractDirection.ASSUMED)
            target_dir_val = target_dir.value if hasattr(target_dir, "value") else str(target_dir)
            target_is_hedge = is_hedge_direction(target_dir)
            rip_cap_node = (
                nodes_by_id[layer_inputs[0].source]
                if (len(in_edges) == 1 and layer_inputs)
                else target_layer
            )
            max_rip_1x, rip_per_loss = node_rip_cap_terms(rip_cap_node, target_limit_1x, target_prem_1x)
            if (
                max_rip_1x is not None
                and rip_cap_node is not target_layer
                and rip_cap_node.node_type == NodeType.CASCADING_TOWER
            ):
                # A tower states its cap on its own premiums. Restate it like the paid amounts.
                max_rip_1x *= rip_mult
            entries.append(
                RollupLayerEntry(
                    programme_id=target_prog.programme_id,
                    cedent_name=target_prog.cedent_name,
                    programme_name=target_prog.programme_name,
                    status=layer_status(target_layer.params, target_prog.status).value,
                    region_perils=list(target_prog.region_perils),
                    layer_id=target_layer.node_id,
                    layer_code=str(target_layer.params.get("layerCode") or "").strip(),
                    layer_name=target_layer.label,
                    signed_line=target_signed,
                    limit_1x=target_limit_1x,
                    prem_1x=target_prem_1x,
                    limit=target_lim_placed,
                    premium=target_prem_placed,
                    loss_vec=loss_placed,
                    rip_vec=rip_placed,
                    loss_vec_1x=loss_1x,
                    rip_vec_1x=rip_1x,
                    direction=target_dir_val,
                    is_hedge=target_is_hedge,
                    pricing_node_id=px.node_id,
                    feeder_node_id=feeder_id,
                    expected_rip=exp_rip_placed,
                    expected_rip_1x=exp_rip_1x,
                    event_node_id=px.node_id,
                    event_scale=loss_scale_placed,
                    event_scale_1x=inv_up,
                    source_programme_id=prog.programme_id,
                    layer_structure=target_struct,
                    attachment_1x_m=target_att_1x,
                    occ_vec_1x=occ_1x,
                    brokerage_pct=_node_brokerage_pct(
                        target_layer,
                        is_hedge=target_is_hedge,
                        default_brokerage=float(getattr(target_prog, "brokerage_pct", 0.0) or 0.0),
                    ),
                    max_rip_1x=max_rip_1x,
                    rip_rate_per_loss=rip_per_loss,
                    rip_in_owner_currency=rip_on_owner_premium,
                )
            )

    # Pass 2: legacy fallback for graphs with no configured Pricing Output links
    for prog in legacy_progs:
        ann_map = ann_by_prog.pop(prog.programme_id) if consume_maps else ann_by_prog[prog.programme_id]
        rip_map = rip_by_prog.pop(prog.programme_id) if consume_maps else rip_by_prog[prog.programme_id]
        prog_dir = getattr(prog, "direction", ContractDirection.ASSUMED)
        prog_dir_val = prog_dir.value if hasattr(prog_dir, "value") else str(prog_dir)
        prog_is_hedge = is_hedge_direction(prog_dir)
        for node in prog.graph.nodes:
            if node.node_type not in ROLLUP_TERM_TYPES:
                continue
            if (prog.programme_id, node.node_id) in claimed_targets:
                continue
            if not layer_counts_in_bound_totals(prog.status, node.params):
                continue
            kernel_share, _ = applied_share(node, prog)
            book_share, prem_1x, prem_placed, lim_1x, lim_placed = book_participation(node, prog)
            if lim_1x is None or lim_placed is None:
                lim_1x = _layer_limit_1x(node, prog.limit)
                lim_placed = lim_1x * book_share
            placed = book_share
            _, att_1x = _layer_limit_attachment(node)
            node_struct = _layer_structure_type(node)
            inv_placed = (1.0 / kernel_share) if kernel_share > 1e-8 else 0.0
            book_over_kernel = (book_share / kernel_share) if kernel_share > 1e-8 else 0.0
            raw_loss = ann_map[node.node_id]
            raw_rip = rip_map[node.node_id]
            raw_occ = None
            if occ_by_prog is not None:
                raw_occ = (occ_by_prog.get(prog.programme_id) or {}).get(node.node_id)
            mean_rip = float(np.mean(raw_rip)) if len(raw_rip) else 0.0
            exp_rip_1x = mean_rip * inv_placed
            exp_rip_placed = exp_rip_1x * book_share
            if include_placed and abs(book_over_kernel - 1.0) < 1e-12:
                loss_placed = raw_loss
            elif include_placed:
                loss_placed = raw_loss * book_over_kernel
            else:
                loss_placed = _EMPTY_F64
            if include_placed and include_rip_vecs:
                rip_placed = raw_rip if abs(book_over_kernel - 1.0) < 1e-12 else raw_rip * book_over_kernel
            else:
                rip_placed = _EMPTY_F64
            if include_1x:
                loss_1x = raw_loss if abs(inv_placed - 1.0) < 1e-12 else raw_loss * inv_placed
                rip_1x = (
                    (raw_rip if abs(inv_placed - 1.0) < 1e-12 else raw_rip * inv_placed)
                    if include_rip_vecs
                    else _EMPTY_F64
                )
            else:
                loss_1x = _EMPTY_F64
                rip_1x = _EMPTY_F64
            occ_1x = _EMPTY_F64
            if include_1x and raw_occ is not None and len(raw_occ):
                if abs(inv_placed - 1.0) < 1e-12:
                    occ_1x = raw_occ
                else:
                    occ_1x = raw_occ * inv_placed
            max_rip_1x, rip_per_loss = node_rip_cap_terms(node, lim_1x, prem_1x)
            entries.append(
                RollupLayerEntry(
                    programme_id=prog.programme_id,
                    cedent_name=prog.cedent_name,
                    programme_name=prog.programme_name,
                    status=layer_status(node.params, prog.status).value,
                    region_perils=list(prog.region_perils),
                    layer_id=node.node_id,
                    layer_code=str(node.params.get("layerCode") or "").strip(),
                    layer_name=node.label,
                    signed_line=placed,
                    limit_1x=lim_1x,
                    prem_1x=prem_1x,
                    limit=lim_placed,
                    premium=prem_placed,
                    loss_vec=loss_placed,
                    rip_vec=rip_placed,
                    loss_vec_1x=loss_1x,
                    rip_vec_1x=rip_1x,
                    direction=prog_dir_val,
                    is_hedge=prog_is_hedge,
                    pricing_node_id=None,
                    feeder_node_id=node.node_id,
                    expected_rip=exp_rip_placed,
                    expected_rip_1x=exp_rip_1x,
                    event_node_id=node.node_id,
                    event_scale=book_over_kernel,
                    event_scale_1x=inv_placed,
                    source_programme_id=prog.programme_id,
                    layer_structure=node_struct,
                    attachment_1x_m=att_1x,
                    occ_vec_1x=occ_1x,
                    brokerage_pct=_node_brokerage_pct(
                        node,
                        is_hedge=prog_is_hedge,
                        default_brokerage=float(getattr(prog, "brokerage_pct", 0.0) or 0.0),
                    ),
                    max_rip_1x=max_rip_1x,
                    rip_rate_per_loss=rip_per_loss,
                )
            )

    return entries
