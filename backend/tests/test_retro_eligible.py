"""In-place retro eligibility: defaults, persistence, portfolio scope, and With Deal re-pricing."""

from __future__ import annotations

import numpy as np
from fastapi.testclient import TestClient

from app.engine.deal_analytics import build_deal_analytics
from app.engine.sim_generator import YeltTable
from app.main import app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import (
    ContractDirection,
    InstrumentType,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
)
from app.services.portfolio_snapshot import (
    PortfolioScope,
    apply_scope,
    compute_unl_portfolio_events,
    default_included,
    make_snapshot_resolver,
    programme_in_rollup_scope,
    resolved_retro_eligible,
    scope_from_params,
)

client = TestClient(app)


def _create(**extra) -> dict:
    payload = {
        "cedentName": "Retro Eligibility Desk",
        "programmeName": extra.pop("programmeName", "Eligibility XL"),
        "status": "QUOTED",
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "instrument": "UNL",
        "limit": 25.0,
        "attachment": 10.0,
        "depositPremium": 4.0,
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
        "layers": [
            {"name": "Cat XL", "layerType": "OCC_XL", "limit": 25.0, "attachment": 10.0, "depositPremium": 4.0},
        ],
    }
    payload.update(extra)
    res = client.post("/api/contracts", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def test_defaults_follow_programme_kind():
    unl = _create(programmeName="Eligible UNL")
    assert unl["retroEligible"] is True
    assert unl["isInwardsRetro"] is False

    retro = _create(programmeName="Inwards Retro Out", isInwardsRetro=True)
    assert retro["retroEligible"] is False

    ilw = _create(
        programmeName="Inwards ILW Out",
        structure="ILW",
        instrument="INDUSTRY_INDEX",
        layers=[{"name": "ILW", "layerType": "ILW_OPTION", "limit": 10.0, "attachment": 20.0, "depositPremium": 1.5}],
    )
    assert ilw["retroEligible"] is False
    assert ilw["structure"] == "ILW"

    hedge = _create(programmeName="Outwards Hedge Out", direction="EXTERNAL_RETRO", isHedge=True)
    assert hedge["isHedge"] is True
    assert hedge["retroEligible"] is False


def test_retro_eligible_persists_on_the_programme_and_renewal():
    created = _create(programmeName="Toggle Me")
    pid = created["programmeId"]
    assert created["retroEligible"] is True

    turned_off = client.put(f"/api/contracts/{pid}", json={"retroEligible": False})
    assert turned_off.status_code == 200, turned_off.text
    assert turned_off.json()["retroEligible"] is False

    programme = client.get(f"/api/programmes/{pid}")
    assert programme.status_code == 200
    assert programme.json()["retroEligible"] is False

    listed = next(row for row in client.get("/api/contracts").json() if row["programmeId"] == pid)
    assert listed["retroEligible"] is False

    renewed = client.post(f"/api/contracts/{pid}/renew", json={})
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["retroEligible"] is False
    assert renewed.json()["programmeId"] != pid

    cleared = client.put(f"/api/contracts/{pid}", json={"retroEligible": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["retroEligible"] is True


def test_snapshot_scope_uses_retro_eligible_and_keeps_hedge_overrides():
    unl = _deal("unl")
    retro = _deal("retro", is_inwards_retro=True)
    ilw = _deal("ilw", structure=StructureType.ILW, instrument=InstrumentType.INDUSTRY_INDEX)
    opted_out = _deal("opt-out", retro_eligible=False)
    opted_in = _deal("opt-in", is_inwards_retro=True, retro_eligible=True)
    hedge = _deal("hedge", direction=ContractDirection.EXTERNAL_RETRO, retro_eligible=True)

    assert resolved_retro_eligible(unl) is True
    assert resolved_retro_eligible(retro) is False
    assert resolved_retro_eligible(ilw) is False
    assert default_included(opted_out) is False
    assert default_included(opted_in) is True
    assert default_included(hedge) is False

    scope = PortfolioScope()
    included = {deal.programme_id for deal in apply_scope([unl, retro, ilw, opted_out, opted_in, hedge], scope)}
    assert included == {"unl", "opt-in"}

    forced = PortfolioScope(include_programme_ids=("opt-out",), exclude_programme_ids=("unl",))
    assert programme_in_rollup_scope(opted_out, forced) is True
    assert programme_in_rollup_scope(unl, forced) is False
    overridden = {deal.programme_id for deal in apply_scope([unl, opted_out], forced)}
    assert overridden == {"opt-out"}

    yelt = _yelt([0.0, 10.0, 40.0])
    resolver, _loads = _resolver([unl, retro, ilw, opted_out, hedge], yelt)
    vector = _vec(resolver, {})
    only_unl, _hash = compute_unl_portfolio_events([unl], yelt, ViewOfRisk.UNADJUSTED, all_deals={"unl": unl})
    assert np.allclose(vector, only_unl)

    forced_vec = _vec(resolver, {"includeProgrammeIds": ["retro", "ilw"]})
    assert not np.allclose(forced_vec, only_unl)


def test_with_deal_reprices_eligible_unl_retro_and_leaves_ineligible_unchanged():
    yelt = _yelt([0.0, 100.0, 0.0, 100.0])
    gross = _priced("gross", limit=40.0, attachment=0.0, premium=10.0, status=ProgrammeStatus.BOUND)
    subject = _priced("subject", limit=80.0, attachment=0.0, premium=20.0, status=ProgrammeStatus.QUOTED)
    inwards = _priced(
        "inwards",
        limit=80.0,
        attachment=0.0,
        premium=20.0,
        status=ProgrammeStatus.QUOTED,
        is_inwards_retro=True,
    )
    hedge = _retro_hedge("hedge")
    excluded = _retro_hedge("hedge-out", exclude_ids=["subject"])
    book_deals = [gross, subject, hedge]

    eligible = _analytics(subject, book_deals, yelt)
    ineligible = _analytics(subject.model_copy(update={"retro_eligible": False}), book_deals, yelt)
    by_kind = _analytics(inwards, [gross, inwards, hedge], yelt)
    kept_out = _analytics(subject, [gross, subject, excluded], yelt)

    eligible_net = eligible.views["UNADJUSTED"].current.net_full
    ineligible_net = ineligible.views["UNADJUSTED"].current.net_full
    kind_net = by_kind.views["UNADJUSTED"].current.net_full
    excluded_net = kept_out.views["UNADJUSTED"].current.net_full

    assert eligible.retro_eligible is True
    assert eligible.retro_eligibility_applies is True
    assert ineligible.retro_eligible is False
    assert by_kind.retro_eligible is False

    assert eligible_net.with_profit > ineligible_net.with_profit + 30
    assert abs(eligible_net.without_profit - ineligible_net.without_profit) < 1e-6
    assert abs(kind_net.with_profit - ineligible_net.with_profit) < 1e-6
    assert abs(excluded_net.with_profit - ineligible_net.with_profit) < 1e-6
    assert abs(eligible.views["UNADJUSTED"].current.gross_full.with_profit - ineligible.views["UNADJUSTED"].current.gross_full.with_profit) < 1e-6

    assert _tail(eligible_net, "TVAR") < _tail(ineligible_net, "TVAR") - 20
    assert _tail(eligible_net, "VAR") < _tail(ineligible_net, "VAR") - 20
    assert _tail(eligible_net, "ECONOMIC") < _tail(ineligible_net, "ECONOMIC")
    assert eligible_net.portfolio_roc.with_expected_profit > ineligible_net.portfolio_roc.with_expected_profit + 30
    eligible_roc = _roc(eligible_net)
    ineligible_roc = _roc(ineligible_net)
    assert eligible_roc is not None and ineligible_roc is not None
    assert eligible_roc > ineligible_roc

    bound = subject.model_copy(update={"status": ProgrammeStatus.BOUND})
    bound_view = _analytics(bound, [gross, bound, hedge], yelt).views["UNADJUSTED"].current.net_full
    assert abs(bound_view.without_profit - eligible_net.without_profit) < 1e-6
    assert abs(bound_view.with_profit - eligible_net.with_profit) < 1e-6
    assert _tail(bound_view, "TVAR") == _tail(eligible_net, "TVAR")


def _tail(marginal, basis: str) -> float:
    series = next(row for row in marginal.portfolio_roc.series if row.basis == basis and row.tail == "AEP")
    point = max(series.points, key=lambda row: row.return_period)
    assert point.with_capital is not None
    return float(point.with_capital)


def _roc(marginal) -> float | None:
    series = next(row for row in marginal.portfolio_roc.series if row.basis == "TVAR" and row.tail == "AEP")
    point = max(series.points, key=lambda row: row.return_period)
    return point.with_roc_pct


def _yelt(values: list[float]) -> YeltTable:
    losses = np.asarray(values, dtype=np.float64)
    n = len(losses)
    return YeltTable(
        sim_set_id="t",
        name="t",
        event_catalog_id="t",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.zeros(n, dtype=np.int32),
        losses=losses,
        content_hash="t",
    )


def _graph(nodes: list[GraphNodeSpec], edges: list[GraphEdgeSpec]) -> GraphSpec:
    return GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges)


def _deal(
    pid: str,
    *,
    structure: StructureType = StructureType.OCC_XL,
    instrument: InstrumentType = InstrumentType.UNL,
    direction: ContractDirection = ContractDirection.ASSUMED,
    is_inwards_retro: bool = False,
    retro_eligible: bool | None = None,
    status: ProgrammeStatus = ProgrammeStatus.BOUND,
) -> ProgrammeDeal:
    source = GraphNodeSpec(node_id=f"{pid}-src", node_type=NodeType.LOSS_SOURCE, label="Loss", params={})
    layer = _occ(f"{pid}-lyr", limit=10.0, attachment=0.0, premium=1.0)
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=pid,
        programme_name=pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=status,
        direction=direction,
        is_inwards_retro=is_inwards_retro,
        retro_eligible=retro_eligible,
        structure=structure,
        instrument=instrument,
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=_graph([source, layer], [_edge(f"{pid}-e", source.node_id, layer.node_id)]),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=1.0,
        limit=10.0,
        rol=0.1,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def _priced(
    pid: str,
    *,
    limit: float,
    attachment: float,
    premium: float,
    status: ProgrammeStatus,
    is_inwards_retro: bool = False,
) -> ProgrammeDeal:
    source = GraphNodeSpec(node_id=f"{pid}-src", node_type=NodeType.LOSS_SOURCE, label="Loss", params={})
    layer = _occ(f"{pid}-lyr", limit=limit, attachment=attachment, premium=premium)
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=pid,
        programme_name=pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=status,
        direction=ContractDirection.ASSUMED,
        is_inwards_retro=is_inwards_retro,
        structure=StructureType.OCC_XL,
        instrument=InstrumentType.UNL,
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id=f"u-{pid}", name="u"),
        graph=_graph([source, layer], [_edge(f"{pid}-e", source.node_id, layer.node_id)]),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=premium,
        limit=limit,
        rol=0.1,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def _retro_hedge(pid: str, exclude_ids: list[str] | None = None) -> ProgrammeDeal:
    params: dict = {"sourceKind": "UNL_PORTFOLIO_SNAPSHOT"}
    if exclude_ids:
        params["excludeProgrammeIds"] = exclude_ids
    source = GraphNodeSpec(node_id=f"{pid}-src", node_type=NodeType.PORTFOLIO_ROLLUP, label="UNL", params=params)
    layer = _occ(f"{pid}-lyr", limit=100.0, attachment=50.0, premium=8.0)
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=pid,
        programme_name=pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.EXTERNAL_RETRO,
        structure=StructureType.OCC_XL,
        instrument=InstrumentType.UNL,
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id=f"u-{pid}", name="u"),
        graph=_graph([source, layer], [_edge(f"{pid}-e", source.node_id, layer.node_id)]),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=8.0,
        limit=100.0,
        rol=0.08,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def _occ(node_id: str, *, limit: float, attachment: float, premium: float) -> GraphNodeSpec:
    return GraphNodeSpec(
        node_id=node_id,
        node_type=NodeType.OCC_XL,
        label=node_id,
        params={
            "occLimit": limit,
            "occAttachment": attachment,
            "occFranchise": 0.0,
            "reinstatements": 0.0,
            "ripRate": 0.0,
            "depositPremium": premium,
            "placedShare": 1.0,
            "writtenLine": 1.0,
            "labelName": node_id,
            "status": "BOUND",
        },
    )


def _edge(edge_id: str, source: str, target: str) -> GraphEdgeSpec:
    return GraphEdgeSpec(edge_id=edge_id, source=source, target=target)


def _resolver(deals: list[ProgrammeDeal], yelt: YeltTable):
    loads = {"n": 0}

    def load_yelt() -> YeltTable:
        loads["n"] += 1
        return yelt

    resolver = make_snapshot_resolver(
        load_current=lambda: list(deals),
        load_yelt=load_yelt,
        load_industry_yelt=lambda: yelt,
    )
    return resolver, loads


def _vec(resolver, params: dict) -> np.ndarray:
    scope = scope_from_params(params)
    vector, _hash = resolver(scope, ViewOfRisk.UNADJUSTED)
    return vector


def _analytics(subject: ProgrammeDeal, book: list[ProgrammeDeal], yelt: YeltTable):
    catalog = {prog.programme_id: prog for prog in book}
    catalog[subject.programme_id] = subject
    resolver, _loads = _resolver(book, yelt)
    return build_deal_analytics(
        subject=subject,
        book=book,
        yelt=yelt,
        industry_yelt=None,
        all_programmes=catalog,
        portfolio_unl_resolver=resolver,
    )
