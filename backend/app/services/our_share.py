"""Our limit and our premium: the same share applied to 100% layer terms.

Limit and premium are shown together only on this basis. The share is chosen
once per layer and used for both figures.

* Bound, planned, declined, NTU, and expired deals use the signed line: the
  layer's placed share when it is stored, otherwise the programme signed line.
  A planned book has already written its target line into that placed share.
  A stored zero stays zero. A missing share is not replaced with 100%.
* "The programme line" for a layer with no line of its own is the contract line as
  typed (``contract_signed_line``, ``contract_written_line``). The average of the
  layers' lines is never a fallback: it moves each time a layer is edited.
* Any other status uses the signed line when it is explicitly set (including an
  explicit 0%), otherwise the estimated signed line, otherwise the written line
  (layer ``writtenLine`` or ``authorizedLine``). For each of the three the layer's
  own value comes before the programme's. A missing/None signed line means "not
  signed yet" (TBD), whereas an explicit 0% signed line stays 0% and does NOT
  fall back. An estimated line of zero is an estimate of zero.
* A cascading tower on such an open deal has each tranche on its own line. Its share is the
  average of those lines, weighted by limit; its limit and premium are summed per tranche.

A programme total is the sum of its layers. When the programme has no layer
limit (or no layer premium), the programme 100% figure is scaled by the same
rule. Nothing is invented when both the layer and the programme lack the figure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

_LAYER_LIMIT_KEYS = {
    "OCC_XL": "occLimit",
    "AGG_XL": "aggLimit",
    "ILW_OPTION": "limit",
    "QUOTA_SHARE": "aggCap",
    "AGG_QUOTA_SHARE": "aggCap",
}
_SIGNED_STATUSES = frozenset({"BOUND", "BOUND_FOR_OPS", "PLANNED", "DECLINED", "NTU", "EXPIRED"})
_DUST = 1e-9


@dataclass(frozen=True)
class ShareAmount:
    limit_100: float | None
    premium_100: float | None
    share: float | None
    basis: str
    basis_label: str
    our_limit: float | None
    our_premium: float | None
    uniform_share: bool = True


def _opt(value: Any) -> float | None:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _status(deal: Any) -> str:
    status = getattr(deal, "status", "") or ""
    return status.value if hasattr(status, "value") else str(status)


def _node_type(node: Any) -> str:
    raw = getattr(node, "node_type", "") or ""
    return raw.value if hasattr(raw, "value") else str(raw)


def _params(node: Any) -> dict[str, Any]:
    raw = getattr(node, "params", None) or {}
    return raw if isinstance(raw, dict) else {}


def _sum_present(values: list[Any]) -> float | None:
    nums = [_opt(v) for v in values]
    present = [n for n in nums if n is not None]
    if not present:
        return None
    return float(sum(present))


def layer_hundred(node: Any) -> tuple[float | None, float | None]:
    """100% limit and 100% deposit premium for one financial layer. Missing stays missing."""
    kind = _node_type(node)
    params = _params(node)
    if kind == "CASCADING_TOWER":
        subs = params.get("layers") or []
        if not isinstance(subs, list) or not subs:
            return _opt(params.get("occLimit") or params.get("limit")), _opt(params.get("depositPremium"))
        return (
            _sum_present([sub.get("occLimit") for sub in subs if isinstance(sub, dict)]),
            _sum_present([sub.get("depositPremium") for sub in subs if isinstance(sub, dict)]),
        )
    limit_key = _LAYER_LIMIT_KEYS.get(kind)
    if limit_key is None and kind not in ("SURPLUS_SHARE",):
        limit_key = "occLimit"
    limit = _opt(params.get(limit_key)) if limit_key else None
    if limit is None and kind in ("QUOTA_SHARE", "AGG_QUOTA_SHARE"):
        # The aggregate cap is the 100% limit. The event cap is that limit only when
        # no aggregate cap was stored. A missing cap stays missing: nothing invents 50.
        limit = _opt(params.get("eventCap"))
    if limit is None and kind not in _LAYER_LIMIT_KEYS and kind != "SURPLUS_SHARE":
        limit = _opt(params.get("limit"))
    if kind == "SURPLUS_SHARE":
        limit = _opt(params.get("occLimit"))
        if limit is None:
            limit = _opt(params.get("limit"))
        if limit is None:
            retention = _opt(params.get("retentionLine"))
            lines = _opt(params.get("numLines"))
            if retention is not None and lines is not None:
                limit = retention * lines
    return limit, _opt(params.get("depositPremium"))


def _effective_status(deal: Any, node: Any | None = None) -> str:
    """Resolve the active status for line-order rules.

    Programme-level PLANNED/DECLINED/NTU/EXPIRED override layer status.
    On a BOUND/BOUND_FOR_OPS deal (or an open deal with an individual BOUND/DECLINED layer),
    a layer's own `params['status']` governs so partly-bound deals keep open layers priced
    on their open-deal line rather than zeroing them out.
    """
    deal_status = _status(deal)
    if node is None or deal_status in {"PLANNED", "DECLINED", "NTU", "EXPIRED"}:
        return deal_status
    raw = _params(node).get("status")
    if raw is not None and str(raw).strip():
        return str(raw).strip().upper()
    return deal_status


def _placed_share(node: Any) -> float | None:
    params = _params(node)
    if _node_type(node) == "CASCADING_TOWER":
        subs = params.get("layers") or []
        if isinstance(subs, list):
            for sub in subs:
                if isinstance(sub, dict):
                    val = _opt(sub.get("placedShare"))
                    if val is not None:
                        return val
        return _opt(params.get("placedShare"))
    return _opt(params.get("placedShare"))


def _written_share(node: Any) -> float | None:
    params = _params(node)
    written = _opt(params.get("writtenLine"))
    if written is None:
        written = _opt(params.get("authorizedLine"))
    return written


def signed_line_unset(deal: Any) -> bool:
    """True when the contract is marked "not signed yet". The mark stands on the deal, on its
    profile, or in the stored profile text of a database row."""
    if getattr(deal, "contract_signed_line_set", None) is False:
        return True
    if getattr(getattr(deal, "profile", None), "contract_signed_line_set", None) is False:
        return True
    raw = getattr(deal, "profile_json", None)
    if not isinstance(raw, str) or "igned" not in raw:
        return False
    try:
        stored = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(stored, dict):
        return False
    return stored.get("contract_signed_line_set", stored.get("contractSignedLineSet")) is False


def contract_signed_line(deal: Any) -> float | None:
    """The signed line typed for the contract: what a layer with no line of its own uses.

    ``deal.signed_line`` is the limit-weighted average of the layers, so it is only used
    for an object that does not carry the typed line. When ``contract_signed_line_set`` is
    explicitly False, the contract has no signed line yet (TBD -> None)."""
    if signed_line_unset(deal):
        return None
    typed = _opt(getattr(deal, "contract_signed_line", None))
    if typed is not None:
        return typed
    return _opt(getattr(deal, "signed_line", None))


def contract_written_line(deal: Any) -> float | None:
    """The written line typed for the contract. Same rule as ``contract_signed_line``."""
    typed = _opt(getattr(deal, "contract_written_line", None))
    return typed if typed is not None else _opt(getattr(deal, "written_line", None))


def _unlined_layer_share(deal: Any) -> float | None:
    """The signed line of a layer with no line of its own: the contract line as typed.

    When no layer of the deal has its own line, the deal's average line is the typed line. An
    average of zero beside a typed line then means the deal was set to hold nothing, and the
    typed line must not bring a share back. Where some layer states a line, a zero average says
    nothing about the layers without one, so the typed line stays."""
    line = contract_signed_line(deal)
    if line and _opt(getattr(deal, "signed_line", None)) == 0.0:
        nodes = getattr(getattr(deal, "graph", None), "nodes", None) or []
        if not any(_states_a_line(n) for n in nodes if _is_layer_kind(_node_type(n))):
            return 0.0
    return line


def _states_a_line(node: Any) -> bool:
    params = _params(node)
    subs = params.get("layers") if _node_type(node) == "CASCADING_TOWER" else None
    parts = [params, *(s for s in (subs if isinstance(subs, list) else []) if isinstance(s, dict))]
    return any(_opt(p.get("placedShare")) is not None for p in parts)


def _is_layer_kind(kind: str) -> bool:
    return kind in _LAYER_LIMIT_KEYS or kind in ("SURPLUS_SHARE", "CASCADING_TOWER")


def _foreign_feeder_ids(deal: Any) -> set[str]:
    """Layer nodes that only price another programme's CMS layer.

    A layer that a Pricing Output on this same deal still prices stays in the total.
    """
    programme_id = str(getattr(deal, "programme_id", "") or "").strip()
    graph = getattr(deal, "graph", None)
    if not programme_id or graph is None:
        return set()
    nodes = list(getattr(graph, "nodes", None) or [])
    edges = list(getattr(graph, "edges", None) or [])
    by_id = {str(getattr(n, "node_id", "") or ""): n for n in nodes}
    foreign: set[str] = set()
    own_priced: set[str] = set()
    for node in nodes:
        if _node_type(node) != "PRICING_OUTPUT":
            continue
        params = _params(node)
        cid = str(params.get("contractId") or "").strip()
        lid = str(params.get("layerNodeId") or params.get("layerId") or "").strip()
        px_id = str(getattr(node, "node_id", "") or "")
        if cid == programme_id and lid:
            own_priced.add(lid)
        elif not cid and params.get("unlinked") is not True:
            for edge in edges:
                if str(getattr(edge, "target", "") or "") != px_id:
                    continue
                src = by_id.get(str(getattr(edge, "source", "") or ""))
                if src is not None and _is_layer_kind(_node_type(src)):
                    own_priced.add(str(getattr(src, "node_id", "") or ""))
        if not cid or cid == programme_id:
            continue
        for edge in edges:
            if str(getattr(edge, "target", "") or "") != px_id:
                continue
            src = by_id.get(str(getattr(edge, "source", "") or ""))
            if src is None:
                continue
            if _is_layer_kind(_node_type(src)):
                foreign.add(str(getattr(src, "node_id", "") or ""))
    return foreign - own_priced


def _layer_nodes(deal: Any) -> list[Any]:
    graph = getattr(deal, "graph", None)
    nodes = getattr(graph, "nodes", None) or []
    skip = _foreign_feeder_ids(deal)
    kept = []
    for node in nodes:
        kind = _node_type(node)
        nid = str(getattr(node, "node_id", "") or "")
        if nid in skip:
            continue
        if kind in _LAYER_LIMIT_KEYS or kind in ("SURPLUS_SHARE", "CASCADING_TOWER"):
            if not _counts_in_bound_totals(deal, node):
                continue
            kept.append(node)
    return kept


def _counts_in_bound_totals(deal: Any, node: Any) -> bool:
    from app.services.layer_bind import layer_counts_in_bound_totals

    return layer_counts_in_bound_totals(_status(deal), _params(node))


def signed_line_only(deal: Any, node: Any | None = None) -> bool:
    """Bound, planned and closed deals/layers use the signed line only."""
    return _effective_status(deal, node) in _SIGNED_STATUSES


def tower_amounts(deal: Any, node: Any) -> tuple[float, float, float, float, float] | None:
    """An open tower with each tranche on its own line: share, premium at 100%, our premium,
    limit at 100%, our limit. None for any other layer, and for a tower of a bound, planned or
    closed deal, which stays on its signed line."""
    if _node_type(node) != "CASCADING_TOWER" or signed_line_only(deal, node):
        return None
    subs = _params(node).get("layers")
    tranches = [t for t in subs if isinstance(t, dict)] if isinstance(subs, list) else []
    if not tranches or all(layer_share(deal, tranche_node(node, t))[0] is None for t in tranches):
        return None
    from app.engine.pricing_link import cascade_participation

    return cascade_participation(node, 0.0, deal)


def layer_share(deal: Any, node: Any | None = None) -> tuple[float | None, str, str]:
    """Return (share, basis, label) for one layer, or for the programme when node is None.

    Rule 1 (explicit 0% vs TBD null):
    - An explicit signed line (including 0.0%) is authoritative and never falls back.
    - Only None (not signed yet / TBD) falls back to estimatedSignedLine, then writtenLine.
    """
    status = _effective_status(deal, node)
    tower = tower_amounts(deal, node)
    if tower is not None:
        ruled = [layer_share(deal, tranche_node(node, t))[1:] for t in _params(node)["layers"] if isinstance(t, dict)]
        return tower[0], ruled[0][0], ruled[0][1] if len(set(ruled)) == 1 else "Our share"
    params = _params(node) if node is not None else {}
    own_placed = _placed_share(node) if node is not None else None
    explicit_unsigned_layer = node is not None and "placedShare" in params and own_placed is None
    if own_placed is not None:
        placed: float | None = own_placed
    elif explicit_unsigned_layer:
        placed = None
    elif node is not None:
        placed = _unlined_layer_share(deal)
    else:
        if signed_line_unset(deal):
            placed = None
        else:
            placed = _opt(getattr(deal, "signed_line", None))
    layer_est = _opt(params.get("estimatedSignedLine")) if node is not None else None
    programme_est = _opt(getattr(deal, "estimated_signed_line", None))
    estimated = layer_est if layer_est is not None else programme_est
    own_written = _written_share(node) if node is not None else None
    explicit_no_written = node is not None and "writtenLine" in params and own_written is None
    if own_written is not None:
        written: float | None = own_written
    elif explicit_no_written:
        written = None
    else:
        written = contract_written_line(deal) if node is not None else _opt(getattr(deal, "written_line", None))

    if status in _SIGNED_STATUSES:
        label = "Planned line" if status == "PLANNED" else "Signed line"
        if own_placed is not None:
            bound_placed: float | None = own_placed
        elif explicit_unsigned_layer:
            bound_placed = 0.0
        elif node is not None:
            unlined = _unlined_layer_share(deal)
            bound_placed = unlined if unlined is not None else _opt(getattr(deal, "signed_line", None))
        else:
            bound_placed = _opt(getattr(deal, "signed_line", None))
        return bound_placed, "SIGNED", label
    if placed is not None:
        return placed, "SIGNED", "Signed line"
    if estimated is not None:
        return estimated, "ESTIMATED_SIGNED", "Estimated signed line"
    if written is not None:
        return written, "WRITTEN", "Written line"
    if explicit_unsigned_layer and explicit_no_written:
        return 0.0, "SIGNED", "Signed line"
    return None, "SIGNED", "Signed line"


def tranche_node(node: Any, tranche: dict[str, Any]) -> Any:
    """One tranche of a tower, for ``layer_share``: its own lines, else those typed on the tower."""
    shared = {
        k: v
        for k, v in _params(node).items()
        if k in ("estimatedSignedLine", "writtenLine", "authorizedLine", "status")
    }
    return SimpleNamespace(params={**shared, **tranche}, node_type="OCC_XL")


def state_layer_line(node: Any, line: float) -> None:
    """Put a what-if line on a layer, on every tranche of a tower."""
    lines = {"placedShare": line, "estimatedSignedLine": line}
    node.params = {**_params(node), **lines}
    if _node_type(node) == "CASCADING_TOWER":
        node.params["layers"] = [{**t, **lines} if isinstance(t, dict) else t for t in node.params.get("layers") or []]


def _amount(limit_100: float | None, premium_100: float | None, share: float | None, basis: str, label: str) -> ShareAmount:
    our_limit = round(limit_100 * share, 6) if limit_100 is not None and share is not None else None
    our_premium = round(premium_100 * share, 6) if premium_100 is not None and share is not None else None
    return ShareAmount(
        limit_100=limit_100,
        premium_100=premium_100,
        share=None if share is None else round(share, 6),
        basis=basis,
        basis_label=label,
        our_limit=our_limit,
        our_premium=our_premium,
    )


def layer_our_amount(deal: Any, node: Any) -> ShareAmount:
    limit_100, premium_100 = layer_hundred(node)
    share, basis, label = layer_share(deal, node)
    amount = _amount(limit_100, premium_100, share, basis, label)
    tower = tower_amounts(deal, node)
    if tower is not None and premium_100 is not None:
        # The limit-weighted share is not the premium's share when the tranches differ.
        amount = replace(amount, our_premium=round(tower[2], 6))
    return amount


def programme_our_amount(deal: Any) -> ShareAmount:
    """Sum layer our-share amounts. Scale the programme figure only when layers have none."""
    layers = _layer_nodes(deal)
    rows = [layer_our_amount(deal, node) for node in layers]
    share, basis, label = layer_share(deal, None)
    if rows and len({row.basis for row in rows}) == 1:
        basis = rows[0].basis
        label = rows[0].basis_label
    shares = [row.share for row in rows]
    known = [s for s in shares if s is not None]
    uniform = bool(known) and all(abs(s - known[0]) <= _DUST for s in known) and len(known) == len(shares)
    if not rows:
        uniform = True

    limit_rows = [row for row in rows if row.limit_100 is not None and row.share is not None]
    premium_rows = [row for row in rows if row.premium_100 is not None and row.share is not None]
    if limit_rows:
        our_limit = round(sum(row.our_limit or 0.0 for row in limit_rows), 6)
        limit_100 = round(sum(row.limit_100 or 0.0 for row in limit_rows), 6)
    else:
        limit_100 = _opt(getattr(deal, "limit", None))
        our_limit = round(limit_100 * share, 6) if limit_100 is not None and share is not None else None
    if premium_rows:
        our_premium = round(sum(row.our_premium or 0.0 for row in premium_rows), 6)
        premium_100 = round(sum(row.premium_100 or 0.0 for row in premium_rows), 6)
    else:
        premium_100 = _opt(getattr(deal, "deposit_premium", None))
        our_premium = round(premium_100 * share, 6) if premium_100 is not None and share is not None else None

    shown_share = known[0] if uniform and known else (share if not rows and share is not None else None)
    if rows and not uniform:
        shown_share = None
    if rows and len({row.basis for row in rows}) > 1:
        label = "Our share"
    return ShareAmount(
        limit_100=limit_100,
        premium_100=premium_100,
        share=None if shown_share is None else round(shown_share, 6),
        basis=basis,
        basis_label=label,
        our_limit=our_limit,
        our_premium=our_premium,
        uniform_share=uniform if rows else True,
    )
