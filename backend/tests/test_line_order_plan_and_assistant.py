"""F-026: the business plan and the assistant use the one line rule, layer by layer.

Open deal: signed, else estimated, else written. Bound and planned deals: the signed line only.
The loss of an open deal is checked against a bound twin, whose line is never in doubt.
"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from app.main import CONTRACT_STORE, LINEAGE, SIM_STORE, app
from app.models.enums import ProgrammeStatus
from app.services import business_planning as bp
from app.services import kraken_platform_ask as ask
from app.services import llm_router
from app.services.kraken_ask_context import _deal_terms
from app.services.our_share import programme_our_amount

client = TestClient(app)
MADE: list[str] = []
SIM = "sim-synth-cat-v1-100k"
TRANCHES = ((40.0, 20.0, 10.0), (60.0, 60.0, 6.0))  # limit, attachment, premium


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    yield
    for pid in MADE:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text


def _deal(status: str = "QUOTED", layers=({}, {}), **lines):
    """Two layers, 60m for 12m (A) and 60m for 6m (B), with the given params on each."""
    res = client.post("/api/contracts", json={
        "cedentName": "Plan Line Re", "programmeName": "Line order", "status": status, "currency": "USD", "brokeragePct": 0.1,
        "inceptionDate": "2027-01-01", "expiryDate": "2027-12-31",
        "regionPerils": ["US-FL-WS"], "perils": ["WS"], "simSetId": SIM, **lines,
        "layers": [
            {"layerCode": c, "name": c, "limit": 60.0, "attachment": att, "depositPremium": prem, "reinstatements": 1.0, "ripRate": 1.0}
            for c, att, prem in (("A", 40.0, 12.0), ("B", 100.0, 6.0))
        ],
    })
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    deal = CONTRACT_STORE.get_contract(MADE[-1]).model_copy(deep=True)
    for node, own in zip([n for n in deal.graph.nodes if n.node_type in bp._LAYER_TYPES], layers):
        node.params.update(own)
    return deal


def _towers(status: str, *towers, signed: float | None = 0.0, **lines):
    """The deal with its layers turned into towers. Each tower: (params, one line per tranche)."""
    deal = _deal(status, writtenLine=0.5, signedLine=signed, **lines)
    nodes = [n for n in deal.graph.nodes if n.node_type in bp._LAYER_TYPES]
    for node, (own, shares) in zip(nodes, towers):
        node.node_type = bp.NodeType.CASCADING_TOWER
        node.params = {"layerCode": node.node_id, **own, "layers": [
            {"occLimit": lim, "occAttachment": att, "depositPremium": prem, "reinstatements": 1.0, "ripRate": 1.0, "placedShare": s}
            for (lim, att, prem), s in zip(TRANCHES, shares)
        ]}
    extra = {n.node_id for n in nodes[len(towers):]}
    extra |= {n.node_id for n in deal.graph.nodes if str(n.params.get("layerNodeId") or "") in extra}
    deal.graph.nodes = [n for n in deal.graph.nodes if n.node_id not in extra]
    deal.graph.edges = [e for e in deal.graph.edges if not extra & {e.source, e.target}]
    deal.limit, deal.deposit_premium = 100.0 * len(towers), 16.0 * len(towers)
    return deal


def _plan(deal, **change):
    """(audit row, projected deal) of a plan for this one deal."""
    spec = bp.BusinessPlanSpec.model_validate({"includePipeline": True, **change})
    _, planned, rows, _, _ = bp.build_business_plan_portfolios(spec, [deal], base_sim_id=SIM, ind_sim_id="none")
    return rows[0], (planned or [None])[0]


def _priced(deal, **change) -> tuple[float, float]:
    """(expected loss, premium) the plan's own run gives for this one deal."""
    yelt = SIM_STORE.get_yelt(SIM)
    res = bp.evaluate_business_plan(
        bp.BusinessPlanSpec.model_validate({"includePipeline": True, **change}),
        all_contracts=[deal], yelt=yelt, ind_yelt=yelt, lineage=LINEAGE, base_sim_id=SIM, ind_sim_id=SIM,
    )
    return res.comparison.portfolio_a.expected_loss, res.comparison.portfolio_a.gross_premium


def _tranche_lines(deal) -> list[float]:
    return [t["placedShare"] for n in deal.graph.nodes if n.node_type.value == "CASCADING_TOWER" for t in n.params["layers"]]


# ── Business plan ──


@pytest.mark.parametrize("status, second, ours", [("QUOTED", 0.5, (48.0, 6.6)), ("PLANNED", 0.0, (18.0, 3.6))])
def test_plan_starts_from_the_line_each_layer_has(status, second, ours):
    """An unsigned layer beside a signed one: its written line while open, nothing once planned."""
    deal = _deal(status, layers=({"placedShare": 0.3}, {"placedShare": None if status == "QUOTED" else 0.0}), writtenLine=0.5, signedLine=0.15)
    row, planned = _plan(deal)
    assert [(l.baseline_share, l.projected_share) for l in row.layers] == [(0.3, 0.3), (second, second)]
    _share, limit, premium = bp._programme_our_position(bp.contract_to_programme_deal(deal))
    assert (limit, premium) == pytest.approx(ours)
    assert (row.baseline_our_limit_m, row.baseline_our_premium_m) == (limit, premium)
    assert (row.projected_our_limit_m, row.projected_our_premium_m) == (limit, premium)


def test_plan_line_of_the_deal_comes_from_its_layers():
    """Estimates typed on the layers only: the deal's own written line is not the line in use."""
    row, _ = _plan(_deal(layers=({"estimatedSignedLine": 0.2}, {"estimatedSignedLine": 0.2}), writtenLine=0.5, signedLine=None))
    assert (row.baseline_signed_line, row.projected_signed_line) == (0.2, 0.2)
    assert row.baseline_our_premium_m == 3.6


def test_plan_of_an_open_unsigned_tower_has_the_loss_of_its_line():
    deal = _towers("QUOTED", ({}, (None, None)), signed=None, estimatedSignedLine=0.2)
    row, planned = _plan(deal)
    assert _tranche_lines(planned) == [0.2, 0.2]
    assert (row.projected_signed_line, row.projected_our_limit_m, row.projected_our_premium_m) == (0.2, 20.0, 3.2)
    twin = _priced(_towers("BOUND", ({}, (0.2, 0.2)), signed=0.2))
    assert twin[0] > 0.0
    assert _priced(deal) == pytest.approx(twin, abs=1e-6)


def test_plan_row_of_an_open_tower_with_two_lines_agrees_with_its_loss():
    deal = _towers("QUOTED", ({"estimatedSignedLine": 0.2}, (0.4, None)), signed=None)
    row, planned = _plan(deal)
    assert _tranche_lines(planned) == [0.4, 0.2]
    # 40m at 40% and 60m at 20%; 10m at 40% and 6m at 20%
    assert (row.projected_our_limit_m, row.projected_our_premium_m) == (28.0, 5.2)
    assert (row.baseline_our_limit_m, row.baseline_our_premium_m) == (28.0, 5.2)
    assert row.layers[0].projected_share == 0.28
    loss, premium = _priced(deal)
    twin = _priced(_towers("BOUND", ({}, (0.4, 0.2)), signed=0.28))
    assert (loss, premium) == pytest.approx(twin, abs=1e-6)
    assert premium == pytest.approx(row.projected_our_premium_m, abs=1e-6)


@pytest.mark.parametrize("status", ["QUOTED", "BOUND"])
def test_a_planned_change_of_line_reaches_every_tranche(status):
    deal = _towers(status, ({}, (0.4, 0.3)), signed=0.4)
    node_id = next(n.node_id for n in deal.graph.nodes if n.node_type.value == "CASCADING_TOWER")
    pid = deal.programme_id

    def lines(**override):
        return _tranche_lines(_plan(deal, dealOverrides=[{"programmeId": pid, **override}])[1])

    assert lines(targetSignedLine=0.1) == [0.1, 0.1]
    assert lines(targetSignedLine=0.0) == [0.0, 0.0]
    assert lines(layerOverrides=[{"nodeId": node_id, "placedShare": 0.25}]) == [0.25, 0.25]
    assert lines(lineScaleFactor=0.5) == [0.2, 0.15]
    assert lines(lineScaleFactor=3.0) == pytest.approx([1.0, 0.9])
    assert _plan(deal, dealOverrides=[{"programmeId": pid, "layerOverrides": [{"nodeId": node_id, "excluded": True}]}])[1] is None
    assert _priced(deal, dealOverrides=[{"programmeId": pid, "targetSignedLine": 0.0}]) == (0.0, 0.0)


@pytest.mark.parametrize("status", ["BOUND", "PLANNED"])
def test_a_tower_on_its_signed_line_keeps_each_tranche_when_no_line_changes(status):
    """The estimate and the written line never count, also where a tranche is signed at 0."""
    deal = _towers(status, ({"estimatedSignedLine": 0.9}, (0.4, 0.0)), signed=0.4)
    before = [dict(t) for n in deal.graph.nodes for t in n.params.get("layers") or []]
    row, planned = _plan(deal)
    assert [t for n in planned.graph.nodes for t in n.params.get("layers") or []] == before
    assert (row.layers[0].baseline_share, row.layers[0].projected_share) == (0.4, 0.4)


def test_each_tower_of_a_deal_counts_its_own_limit_and_premium():
    """The whole deal's limit and premium used to be counted once per tower. This moves bound deals too."""
    for status in ("QUOTED", "BOUND"):
        row, planned = _plan(_towers(status, ({}, (0.2, 0.2)), ({}, (0.2, 0.2)), signed=0.2))
        assert [l.baseline_limit_1x_m for l in row.layers] == [100.0, 100.0]
        assert (row.baseline_our_limit_m, row.baseline_our_premium_m) == (40.0, 6.4)
        assert (row.projected_our_limit_m, row.projected_our_premium_m) == (40.0, 6.4)
        assert (planned.limit, planned.deposit_premium) == (200.0, 32.0)


# ── Assistant ──


def test_assistant_reads_the_lines_of_the_layers():
    deal = _deal(layers=({"estimatedSignedLine": 0.2}, {"estimatedSignedLine": 0.1}), writtenLine=0.5, signedLine=None)
    assert ask._line_size(deal)[0] == 18.0
    assert ask._our_premium(deal)[0] == 3.0
    assert "estimated signed line" in ask._line_size(deal)[1]
    mixed = _deal(layers=({"placedShare": 0.3}, {"placedShare": None, "estimatedSignedLine": 0.1}), writtenLine=0.5, signedLine=0.15)
    assert ask._line_size(mixed) == (24.0, "our share size (limit × our share of each layer)")
    assert ask._our_premium(mixed) == (4.2, "deposit × our share of each layer")


def test_assistant_names_the_line_that_is_zero():
    bound = _deal("BOUND", layers=({"placedShare": 0.0}, {"placedShare": 0.0}), writtenLine=0.5, signedLine=0.0)
    assert ask._line_size(bound) == (None, "Signed line is 0, so line size was not calculated.")
    assert ask._our_premium(bound) == (None, "Signed line is 0, so our premium was not calculated.")
    estimate = _deal(writtenLine=0.5, signedLine=None, estimatedSignedLine=0.0)
    assert ask._line_size(estimate)[1] == "Signed and estimated lines are 0, so line size was not calculated."
    nothing = _deal(writtenLine=0.0, signedLine=None)
    assert ask._line_size(nothing)[1] == "Signed, estimated and written lines are 0, so line size was not calculated."


def test_assistant_keeps_its_words_for_a_deal_on_one_line():
    signed = _deal("BOUND", writtenLine=0.5, signedLine=0.3)
    assert ask._line_size(signed) == (36.0, "signed line size (limit × signed line)")
    assert ask._our_premium(signed) == (5.4, "deposit × signed line")
    written = _deal(writtenLine=0.5, signedLine=None)
    assert ask._line_size(written) == (60.0, "written line size (limit × written line). Signed line is 0.")
    assert ask._our_premium(written) == (9.0, "deposit × written line. Signed line is 0.")


def test_assistant_facts_carry_the_estimate_and_the_line_in_use():
    deal = _deal(writtenLine=0.5, signedLine=None, estimatedSignedLine=0.2)
    store, plans = NS(list_contracts=lambda: [deal], get_contract=lambda _pid: deal), NS(list_plans=lambda: [])

    def context(role):
        return llm_router._gather_agent_context(NS(agent_role=role, user_prompt="", programme_id=deal.programme_id), store, plans)

    for facts in (context("DEAL_DOSSIER_ANALYST")["programme"], ask._fact(deal, [deal])):
        assert (facts["signedLinePct"], facts["estimatedSignedLinePct"], facts["writtenLinePct"]) == (0.0, 20.0, 50.0)
        assert (facts["lineInUsePct"], facts["lineInUseBasis"]) == (20.0, "Estimated signed line")
    for facts in (_deal_terms(deal), ask._book_row(deal)):
        assert facts["estimatedSignedLine"] == 0.2
        assert (facts["lineInUse"], facts["lineInUseBasis"]) == (0.2, "Estimated signed line")
    # Pipeline premium: layer by layer, the same figure every page shows.
    layers = [n for n in deal.graph.nodes if n.node_type in bp._LAYER_TYPES]
    layers[0].params["estimatedSignedLine"] = 0.1
    assert deal.status == ProgrammeStatus.QUOTED
    assert context("PORTFOLIO_PLAN_ANALYST")["pipelineOurGwpM"] == programme_our_amount(deal).our_premium == 2.4
