"""PORTFOLIO_ROLLUP scope: defaults, opt-ins, layer exclusions, planned books, cache, auto-wire."""

from __future__ import annotations

import numpy as np
import pytest

from app.engine.sim_generator import YeltTable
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
from app.services.contracts import _auto_wire_graph_source
from app.services.portfolio_snapshot import (
    apply_scope,
    compute_unl_portfolio_events,
    make_snapshot_resolver,
    scope_from_params,
)


def _yelt(values: list[float], *, sim_set_id: str = "t") -> YeltTable:
    losses = np.asarray(values, dtype=np.float64)
    n = len(losses)
    return YeltTable(
        sim_set_id=sim_set_id,
        name=sim_set_id,
        event_catalog_id="t",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.zeros(n, dtype=np.int32),
        losses=losses,
        content_hash=sim_set_id,
    )


def _graph(nodes: list[GraphNodeSpec], edges: list[GraphEdgeSpec]) -> GraphSpec:
    return GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges)


def _deal(
    pid: str,
    graph: GraphSpec,
    *,
    structure: StructureType = StructureType.OCC_XL,
    instrument: InstrumentType = InstrumentType.UNL,
    direction: ContractDirection = ContractDirection.ASSUMED,
    is_inwards_retro: bool = False,
    signed: float = 1.0,
) -> ProgrammeDeal:
    for node in graph.nodes:
        if node.node_type in (
            NodeType.OCC_XL,
            NodeType.AGG_XL,
            NodeType.QUOTA_SHARE,
            NodeType.SURPLUS_SHARE,
            NodeType.ILW_OPTION,
        ) and "status" not in (node.params or {}):
            node.params = {**(node.params or {}), "status": ProgrammeStatus.BOUND.value}
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=f"Cedent {pid}",
        programme_name=pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=ProgrammeStatus.BOUND,
        direction=direction,
        is_inwards_retro=is_inwards_retro,
        structure=structure,
        instrument=instrument,
        inception_date="2026-01-01",
        expiry_date="2027-12-31",
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=graph,
        written_line=signed,
        signed_line=signed,
        deposit_premium=1.0,
        limit=30.0,
        rol=0.1,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def _occ(node_id: str, *, limit: float, attachment: float, share: float = 1.0) -> GraphNodeSpec:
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
            "depositPremium": 1.0,
            "placedShare": share,
            "labelName": node_id,
        },
    )


def _edge(edge_id: str, source: str, target: str) -> GraphEdgeSpec:
    return GraphEdgeSpec(edge_id=edge_id, source=source, target=target)


def _book() -> tuple[ProgrammeDeal, ProgrammeDeal, ProgrammeDeal, ProgrammeDeal]:
    source = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Loss", params={})
    unl = _deal(
        "unl",
        _graph(
            [source, _occ("l1", limit=10.0, attachment=0.0), _occ("l2", limit=20.0, attachment=30.0)],
            [_edge("e1", "src", "l1"), _edge("e2", "src", "l2")],
        ),
    )
    retro = _deal(
        "retro-in",
        _graph(
            [
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Loss", params={}),
                _occ("lr", limit=15.0, attachment=0.0),
            ],
            [_edge("er", "src", "lr")],
        ),
        is_inwards_retro=True,
    )
    industry = GraphNodeSpec(
        node_id="ind",
        node_type=NodeType.INDUSTRY_INDEX_SOURCE,
        label="Industry",
        params={"sourceKind": "INDUSTRY_LOSS_RUN"},
    )
    ilw_layer = GraphNodeSpec(
        node_id="ilw1",
        node_type=NodeType.ILW_OPTION,
        label="ILW",
        params={"limit": 4.0, "trigger": 20.0, "triggerType": "BINARY", "placedShare": 1.0, "depositPremium": 1.0},
    )
    ilw = _deal(
        "ilw-in",
        _graph([industry, ilw_layer], [_edge("ei", "ind", "ilw1")]),
        structure=StructureType.ILW,
        instrument=InstrumentType.INDUSTRY_INDEX,
    )
    hedge = _deal(
        "hedge",
        _graph(
            [
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Loss", params={}),
                _occ("lh", limit=50.0, attachment=0.0),
            ],
            [_edge("eh", "src", "lh")],
        ),
        direction=ContractDirection.EXTERNAL_RETRO,
    )
    return unl, retro, ilw, hedge


def _resolver(deals: list[ProgrammeDeal], yelt: YeltTable, industry: YeltTable, *, plan_deals: dict[str, list[ProgrammeDeal]] | None = None):
    books = plan_deals or {}
    loads = {"n": 0}

    def load_yelt() -> YeltTable:
        loads["n"] += 1
        return yelt

    def plan_loader(plan_id: str):
        if plan_id not in books:
            return [], "missing"
        return books[plan_id], "ok"

    resolver = make_snapshot_resolver(
        load_current=lambda: list(deals),
        load_yelt=load_yelt,
        load_industry_yelt=lambda: industry,
        plan_loader=plan_loader,
    )
    return resolver, loads


def _vec(resolver, params: dict) -> np.ndarray:
    scope = scope_from_params(params, as_of_fallback="2027-01-01")
    vector, _hash = resolver(scope, ViewOfRisk.UNADJUSTED)
    return vector


def test_legacy_node_excludes_inwards_retro_and_ilw_and_hedges():
    unl, retro, ilw, hedge = _book()
    yelt = _yelt([0.0, 10.0, 40.0, 80.0])
    industry = _yelt([0.0, 5.0, 25.0, 10.0], sim_set_id="ind")
    resolver, _loads = _resolver([unl, retro, ilw, hedge], yelt, industry)
    legacy = _vec(resolver, {"asOfDate": "2027-01-01"})
    only_unl, _ = compute_unl_portfolio_events([unl], yelt, ViewOfRisk.UNADJUSTED, all_deals={"unl": unl})
    assert np.allclose(legacy, only_unl)
    assert float(np.sum(legacy)) > 0.0
    included = apply_scope([unl, retro, ilw, hedge], scope_from_params({"asOfDate": "2027-01-01"}))
    assert [d.programme_id for d in included] == ["unl"]


def test_opt_in_inwards_retro_and_inwards_ilw_changes_the_vector():
    unl, retro, ilw, hedge = _book()
    yelt = _yelt([0.0, 10.0, 40.0, 80.0])
    industry = _yelt([0.0, 5.0, 25.0, 10.0], sim_set_id="ind")
    resolver, _loads = _resolver([unl, retro, ilw, hedge], yelt, industry)
    base = _vec(resolver, {})
    with_retro = _vec(resolver, {"includeProgrammeIds": ["retro-in"]})
    with_ilw = _vec(resolver, {"includeProgrammeIds": ["ilw-in"]})
    with_hedge = _vec(resolver, {"includeProgrammeIds": ["hedge"]})
    assert not np.allclose(with_retro, base)
    assert not np.allclose(with_ilw, base)
    assert np.allclose(with_hedge, base)
    retro_only, _ = compute_unl_portfolio_events([retro], yelt, ViewOfRisk.UNADJUSTED)
    ilw_only, _ = compute_unl_portfolio_events(
        [ilw], yelt, ViewOfRisk.UNADJUSTED, industry_yelt=industry
    )
    assert np.allclose(with_retro, base + retro_only)
    assert np.allclose(with_ilw, base + ilw_only)
    assert float(np.sum(ilw_only)) > 0.0


def test_programme_and_layer_exclusions_change_the_rollup_exactly():
    unl, retro, ilw, _hedge = _book()
    yelt = _yelt([0.0, 10.0, 40.0, 80.0])
    industry = _yelt([0.0, 5.0, 25.0, 10.0], sim_set_id="ind")
    resolver, _loads = _resolver([unl, retro, ilw], yelt, industry)
    both = _vec(resolver, {})
    dropped = _vec(resolver, {"excludeProgrammeIds": ["unl"]})
    only_l1 = _vec(resolver, {"excludeLayerIds": ["unl|l2"]})
    only_l2 = _vec(resolver, {"excludeLayerIds": ["unl|l1"]})
    assert np.allclose(dropped, 0.0)
    assert not np.allclose(only_l1, both)
    assert not np.allclose(only_l2, both)
    assert np.allclose(only_l1 + only_l2, both)


def test_planned_book_uses_projected_deals_and_missing_plan_is_empty():
    unl, _retro, _ilw, _hedge = _book()
    projected = unl.model_copy(deep=True)
    for node in projected.graph.nodes:
        if node.node_type == NodeType.OCC_XL:
            node.params = {**node.params, "placedShare": 0.5}
    yelt = _yelt([0.0, 10.0, 40.0, 80.0])
    industry = _yelt([0.0, 0.0, 0.0, 0.0], sim_set_id="ind")
    resolver, _loads = _resolver([unl], yelt, industry, plan_deals={"plan-1": [projected]})
    current = _vec(resolver, {"bookSource": "CURRENT"})
    planned = _vec(resolver, {"bookSource": "PLANNED", "plannedPortfolioId": "plan-1"})
    missing = _vec(resolver, {"bookSource": "PLANNED", "plannedPortfolioId": "plan-gone"})
    assert float(np.sum(current)) > 0.0
    assert np.allclose(planned, current * 0.5)
    assert np.allclose(missing, 0.0)
    _current_vec, current_hash = resolver(scope_from_params({"asOfDate": "2027-01-01"}), ViewOfRisk.UNADJUSTED)
    _planned_vec, planned_hash = resolver(
        scope_from_params({"bookSource": "PLANNED", "plannedPortfolioId": "plan-1", "asOfDate": "2027-01-01"}),
        ViewOfRisk.UNADJUSTED,
    )
    assert current_hash != planned_hash


def test_same_date_scopes_do_not_share_a_cache_entry_and_the_cache_stays_bounded():
    unl, _retro, _ilw, _hedge = _book()
    yelt = _yelt([0.0, 10.0, 40.0, 80.0])
    industry = _yelt([0.0, 0.0, 0.0, 0.0], sim_set_id="ind")
    resolver, loads = _resolver([unl], yelt, industry)
    full = _vec(resolver, {"asOfDate": "2027-01-01"})
    excluded = _vec(resolver, {"asOfDate": "2027-01-01", "excludeProgrammeIds": ["unl"]})
    assert not np.allclose(full, excluded)
    assert loads["n"] == 2
    for idx in range(3):
        _vec(resolver, {"asOfDate": "2027-01-01", "excludeProgrammeIds": [f"other-{idx}"]})
    assert len(resolver.cache) == 4
    before = loads["n"]
    _vec(resolver, {"asOfDate": "2027-01-01"})
    assert loads["n"] == before + 1
    assert len(resolver.cache) == 4


def test_auto_wire_keeps_scope_overrides_and_takes_the_new_snapshot_date():
    unl, _retro, _ilw, _hedge = _book()
    rollup = GraphNodeSpec(
        node_id="src",
        node_type=NodeType.PORTFOLIO_ROLLUP,
        label="UNL Portfolio",
        params={
            "sourceKind": "UNL_PORTFOLIO_SNAPSHOT",
            "asOfDate": "2027-01-01",
            "bookSource": "PLANNED",
            "plannedPortfolioId": "plan-keep",
            "includeProgrammeIds": ["retro-in"],
            "excludeLayerIds": ["unl|l2"],
            "lossFiles": [{"fileId": "stale"}],
        },
    )
    graph = GraphSpec(
        graph_id="hedge-g",
        name="hedge",
        nodes=[rollup],
        edges=[],
    )
    changed = _auto_wire_graph_source(
        graph,
        direction=ContractDirection.EXTERNAL_RETRO,
        structure=StructureType.OCC_XL,
        instrument=InstrumentType.UNL,
        sim_set_id="sim-synth-cat-v1-100k",
        portfolio_snapshot_date="2026-06-15",
        inception_date="2027-01-01",
        all_contracts=[],
        programme_id="hedge-1",
    )
    assert changed is True
    params = graph.nodes[0].params
    assert params["asOfDate"] == "2026-06-15"
    assert params["bookSource"] == "PLANNED"
    assert params["plannedPortfolioId"] == "plan-keep"
    assert params["includeProgrammeIds"] == ["retro-in"]
    assert params["excludeLayerIds"] == ["unl|l2"]
    assert params["lossFiles"] == []
    assert graph.nodes[0].node_type == NodeType.PORTFOLIO_ROLLUP
    assert unl.programme_id == "unl"


def test_snapshot_info_lists_inwards_ilw_and_a_saved_plan():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    snap = client.get("/api/portfolio/snapshot-info?asOfDate=2027-01-01").json()
    assert snap["bookSource"] == "CURRENT"
    assert snap["planStatus"] == "current"
    assert snap["programmeCount"] >= 3
    ids = {row["programmeId"] for row in snap["programmes"]}
    assert "prog-retro-unl-27" not in ids
    assert "prog-ilw-fl-wind-27" not in ids
    ilws = [row for row in snap["programmes"] if row["dealKind"] == "ILW"]
    assert ilws
    assert all(row["defaultIncluded"] is False for row in ilws)
    assert ilws[0]["layers"]
    assert "office" in ilws[0] and "underwriter" in ilws[0]
    sample = next(row for row in snap["programmes"] if row["defaultIncluded"])
    assert sample["layers"]
    assert {"nodeId", "limit", "attachment", "signedLine", "ourLimit", "ourPremium"} <= set(sample["layers"][0])
    layer = sample["layers"][0]
    if layer["limit"] is not None and layer["ourShare"] is not None:
        assert layer["ourLimit"] == pytest.approx(layer["limit"] * layer["ourShare"])
    if layer["premium"] is not None and layer["ourShare"] is not None:
        assert layer["ourPremium"] == pytest.approx(layer["premium"] * layer["ourShare"])

    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Inwards Retro Desk",
            "programmeName": "Assumed Retro XL",
            "status": "BOUND",
            "direction": "ASSUMED",
            "isInwardsRetro": True,
            "structure": "OCC_XL",
            "instrument": "UNL",
            "inceptionDate": "2027-01-01",
            "expiryDate": "2027-12-31",
            "office": "LON",
            "underwriter": "Retro UW",
            "secondaryUnderwriter": "Second UW",
            "limit": 20.0,
            "attachment": 10.0,
            "depositPremium": 2.0,
            "rol": 0.1,
            "signedLine": 0.25,
            "regionPerils": ["EU-DE-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    retro_id = created.json()["programmeId"]
    plan_id = None
    try:
        again = client.get("/api/portfolio/snapshot-info?asOfDate=2027-01-01").json()
        retro_row = next(row for row in again["programmes"] if row["programmeId"] == retro_id)
        assert retro_row["dealKind"] == "INWARDS_RETRO"
        assert retro_row["isInwardsRetro"] is True
        assert retro_row["defaultIncluded"] is False
        assert retro_row["office"] == "LON"
        assert retro_row["underwriter"] == "Retro UW"
        assert retro_row["secondaryUnderwriter"] == "Second UW"
        assert retro_row["regionPerils"] == ["EU-DE-WS"]
        assert retro_row["signedLine"] == pytest.approx(0.25)
        assert retro_row["shareBasis"] == "SIGNED"
        assert retro_row["ourLimit"] == pytest.approx(5.0)
        assert retro_row["ourPremium"] == pytest.approx(0.5)
        assert retro_row["layers"][0]["ourLimit"] == pytest.approx(5.0)
        assert retro_row["layers"][0]["ourPremium"] == pytest.approx(0.5)

        empty = client.get("/api/portfolio/snapshot-info?asOfDate=2020-01-01").json()
        assert empty["programmeCount"] == 0
        assert empty["programmes"] == []
        assert empty["regionPerils"] == []

        target = sample["programmeId"]
        saved = client.post(
            "/api/business-plans",
            json={
                "name": "Scope probe plan",
                "spec": {
                    "snapshotDate": "2027-01-15",
                    "targetDate": "2028-01-15",
                    "includeHedges": True,
                    "dealOverrides": [{"programmeId": target, "nonRenew": True, "layerOverrides": []}],
                    "hypotheticalDeals": [
                        {
                            "dealId": "plan-deal-scope-probe",
                            "cedentName": "Scope Probe Mutual",
                            "programmeName": "Probe XL",
                            "direction": "ASSUMED",
                            "structure": "OCC_XL",
                            "signedLine": 0.15,
                            "office": "BDA",
                            "regionPerils": ["US-FL-WS"],
                            "layers": [
                                {
                                    "layerCode": "L1",
                                    "name": "Probe layer",
                                    "layerType": "OCC_XL",
                                    "attachment": 10.0,
                                    "limit": 20.0,
                                    "rolPct": 10.0,
                                    "reinstatements": 1.0,
                                }
                            ],
                        }
                    ],
                },
            },
        )
        assert saved.status_code == 200, saved.text
        plan_id = saved.json()["planId"]
        planned = client.get(
            f"/api/portfolio/snapshot-info?plannedPortfolioId={plan_id}&excludeContractId=prog-retro-unl-27"
        ).json()
        assert planned["planStatus"] == "ok"
        assert planned["planName"] == "Scope probe plan"
        assert planned["bookSource"] == "PLANNED"
        planned_ids = {row["programmeId"] for row in planned["programmes"]}
        assert target not in planned_ids
        assert "prog-retro-unl-27" not in planned_ids
        assert "prog-ilw-fl-wind-27" not in planned_ids
        probe = next(row for row in planned["programmes"] if row["programmeId"] == "plan-deal-scope-probe")
        assert probe["defaultIncluded"] is True
        assert probe["signedLine"] == pytest.approx(0.15)
        assert probe["shareBasis"] == "SIGNED"
        assert probe["shareBasisLabel"] == "Planned line"
        assert probe["ourLimit"] == pytest.approx(3.0)
        assert probe["ourPremium"] == pytest.approx(0.3)
        assert probe["layers"]
        assert probe["layers"][0]["label"]
        client.delete(f"/api/business-plans/{plan_id}")
        plan_id = None
        missing = client.get("/api/portfolio/snapshot-info?plannedPortfolioId=plan-does-not-exist").json()
        assert missing["planStatus"] == "missing"
        assert missing["programmes"] == []
        assert missing["programmeCount"] == 0
        assert missing["regionPerils"] == []
    finally:
        if plan_id:
            client.delete(f"/api/business-plans/{plan_id}")
        client.delete(f"/api/contracts/{retro_id}")


def test_auto_wire_route_preserves_overrides_on_snapshot_date_edit():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Scope Wire Desk",
            "programmeName": "Scope wire retro",
            "status": "QUOTED",
            "direction": "EXTERNAL_RETRO",
            "structure": "OCC_XL",
            "instrument": "UNL",
            "portfolioSnapshotDate": "2027-01-01",
            "limit": 10.0,
            "attachment": 20.0,
            "depositPremium": 1.0,
            "rol": 0.1,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    pid = body["programmeId"]
    try:
        graph = body["graph"]
        src = next(node for node in graph["nodes"] if node["nodeType"] == "PORTFOLIO_ROLLUP")
        src["params"]["includeProgrammeIds"] = ["prog-farmers-us-26"]
        src["params"]["excludeLayerIds"] = ["prog-farmers-us-26|lyr-keep"]
        src["params"]["bookSource"] = "CURRENT"
        saved = client.put(f"/api/programmes/{pid}/graph", json=graph)
        assert saved.status_code == 200, saved.text
        edited = client.put(f"/api/contracts/{pid}", json={"portfolioSnapshotDate": "2026-06-15"})
        assert edited.status_code == 200, edited.text
        params = next(node for node in edited.json()["graph"]["nodes"] if node["nodeType"] == "PORTFOLIO_ROLLUP")["params"]
        assert params["asOfDate"] == "2026-06-15"
        assert params["includeProgrammeIds"] == ["prog-farmers-us-26"]
        assert params["excludeLayerIds"] == ["prog-farmers-us-26|lyr-keep"]
        assert params["bookSource"] == "CURRENT"
    finally:
        client.delete(f"/api/contracts/{pid}")
