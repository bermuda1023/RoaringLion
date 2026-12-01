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

from dataclasses import dataclass

from app.models.enums import NodeType
from app.models.phase1 import ContractFull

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


def apply_layer(gross_loss: float, terms: LayerTerms) -> LayerOutcome:
    """Run one gross loss ($M) through one layer."""
    gross = max(0.0, float(gross_loss))
    if terms.cession_share is not None:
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
        in_layer = max(0.0, min(gross - terms.deductible, terms.limit))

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


def apply_stack(
    gross_loss: float,
    layers: list[LayerTerms],
    *,
    industry_gross_loss: float | None = None,
) -> list[LayerOutcome]:
    """Run one gross loss through every layer in the stack independently.

    When ``industry_gross_loss`` is provided for a mixed stack containing both
    client-UNL layers and ILW layers, ILW layers are evaluated against
    ``industry_gross_loss`` while non-ILW layers use ``gross_loss``.
    """
    return [
        apply_layer(
            industry_gross_loss if (layer.is_ilw and industry_gross_loss is not None) else gross_loss,
            layer,
        )
        for layer in layers
    ]


def run_scenario(
    layers: list[LayerTerms],
    *,
    gross_loss: float | None = None,
    tiv: float | None = None,
    damage_ratio: float | None = None,
    label: str | None = None,
    industry_gross_loss: float | None = None,
) -> ScenarioResult:
    """Evaluate one deterministic scenario through the layer stack."""
    if gross_loss is None:
        if tiv is None or damage_ratio is None:
            raise ValueError("run_scenario needs either gross_loss or (tiv + damage_ratio)")
        gross_loss = tiv * damage_ratio
    elif tiv is not None and damage_ratio is None and tiv > 0:
        damage_ratio = gross_loss / tiv

    outcomes = apply_stack(gross_loss, layers, industry_gross_loss=industry_gross_loss)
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
) -> list[ScenarioResult]:
    """Run a TIV against a series of damage ratios — yields a payout curve."""
    return [
        run_scenario(
            layers,
            tiv=tiv,
            damage_ratio=dr,
            label=f"{dr * 100:g}% DR",
            industry_gross_loss=(industry_tiv * dr) if industry_tiv is not None else None,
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


def layers_from_contract(contract: ContractFull) -> list[LayerTerms]:
    """Extract deterministic LayerTerms ($M) from a RoaringLion ContractFull's graph."""
    terms: list[LayerTerms] = []
    default_share = max(0.0, min(1.0, _to_float(contract.signed_line, 1.0)))

    for idx, node in enumerate(contract.graph.nodes):
        p = node.params or {}
        code = str(p.get("layerCode") or f"L{idx + 1}")
        label = str(p.get("labelName") or node.label or code)
        share = max(0.0, min(1.0, _to_float(p.get("placedShare"), default_share)))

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
                    )
                )
        elif node.node_type == NodeType.AGG_XL:
            limit = _to_float(p.get("aggLimit"), 0.0)
            attach = _to_float(p.get("aggAttachment"), 0.0)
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
                    )
                )
        elif node.node_type == NodeType.CASCADING_TOWER:
            sub_layers = p.get("layers") or []
            for s_idx, sub in enumerate(sub_layers, start=1):
                limit = _to_float(sub.get("occLimit"), 0.0)
                attach = _to_float(sub.get("occAttachment"), 0.0)
                sub_share = max(0.0, min(1.0, _to_float(sub.get("placedShare"), share)))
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
                        )
                    )
        elif node.node_type in (NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE):
            cession = _to_float(p.get("cessionShare"), 0.25)
            event_cap = _to_float(p.get("eventCap"), 0.0) or _to_float(p.get("aggCap"), 0.0) or _to_float(contract.limit, 50.0)
            if event_cap > 0:
                terms.append(
                    LayerTerms(
                        deductible=0.0,
                        limit=event_cap,
                        share=share,
                        name=label,
                        layer_id=node.node_id,
                        layer_code=code,
                        layer_type=node.node_type.value,
                        cession_share=max(0.0, min(1.0, cession)),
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

    # Fallback if contract has no graph layer nodes yet (e.g. blank draft)
    if not terms and _to_float(contract.limit, 0.0) > 0:
        fallback_is_ilw = (
            contract.structure.value == "ILW"
            or contract.instrument.value == "INDUSTRY_INDEX"
        )
        ilw_spec = contract.ilw_spec or {}
        trigger_type = str(ilw_spec.get("triggerType") or "BINARY") if fallback_is_ilw else None
        ex_raw = ilw_spec.get("exhaustionBn") if fallback_is_ilw else None
        exhaustion_bn = _to_float(ex_raw, 0.0) if ex_raw not in (None, "") else None
        terms.append(
            LayerTerms(
                deductible=max(0.0, _to_float(contract.attachment, 0.0)),
                limit=_to_float(contract.limit, 0.0),
                share=default_share,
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
