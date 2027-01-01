"""Our limit and our premium stay on one share."""

from types import SimpleNamespace

from app.models.enums import ProgrammeStatus
from app.services.our_share import layer_our_amount, programme_our_amount


def _node(kind: str, **params):
    return SimpleNamespace(node_type=kind, params=params)


def _deal(status, *, signed=None, estimated=None, written=None, limit=None, premium=None, nodes=()):
    return SimpleNamespace(
        status=status,
        signed_line=signed,
        estimated_signed_line=estimated,
        written_line=written,
        limit=limit,
        deposit_premium=premium,
        graph=SimpleNamespace(nodes=list(nodes)),
    )


def test_bound_layers_sum_placed_shares_and_keep_a_real_zero():
    deal = _deal(
        ProgrammeStatus.BOUND,
        signed=0.5,
        written=1.0,
        limit=30.0,
        premium=4.0,
        nodes=[
            _node("OCC_XL", status="BOUND", occLimit=10, occAttachment=0, depositPremium=1, placedShare=0.25),
            _node("OCC_XL", status="BOUND", occLimit=20, occAttachment=10, depositPremium=3, placedShare=0.0),
        ],
    )
    first = layer_our_amount(deal, deal.graph.nodes[0])
    second = layer_our_amount(deal, deal.graph.nodes[1])
    total = programme_our_amount(deal)

    assert first.our_limit == 2.5
    assert first.our_premium == 0.25
    assert first.basis == "SIGNED"
    assert second.our_limit == 0.0
    assert second.our_premium == 0.0
    assert total.our_limit == 2.5
    assert total.our_premium == 0.25
    assert total.share is None
    assert total.limit_100 == 30.0
    assert total.premium_100 == 4.0


def test_quoted_deal_uses_estimated_signed_line_for_limit_and_premium():
    deal = _deal(
        "QUOTED",
        signed=None,
        estimated=0.1,
        written=0.4,
        limit=50,
        premium=8,
        nodes=[_node("OCC_XL", occLimit=50, depositPremium=8, placedShare=None)],
    )
    total = programme_our_amount(deal)
    assert total.basis == "ESTIMATED_SIGNED"
    assert total.share == 0.1
    assert total.our_limit == 5.0
    assert total.our_premium == 0.8


def test_quoted_deal_with_a_signed_line_and_no_estimate_uses_that_signed_line():
    deal = _deal(
        "QUOTED",
        signed=0.2,
        estimated=None,
        written=1.0,
        nodes=[_node("AGG_XL", aggLimit=40, depositPremium=6)],
    )
    total = programme_our_amount(deal)
    assert total.basis == "SIGNED"
    assert total.our_limit == 8.0
    assert total.our_premium == 1.2


def test_quoted_deal_without_a_signed_or_estimated_line_uses_the_written_line():
    deal = _deal(
        "QUOTED",
        signed=None,
        estimated=None,
        written=0.4,
        nodes=[_node("OCC_XL", occLimit=25, depositPremium=2)],
    )
    total = programme_our_amount(deal)
    assert total.basis == "WRITTEN"
    assert total.our_limit == 10.0
    assert total.our_premium == 0.8


def test_missing_lines_do_not_invent_a_full_share():
    deal = _deal(
        "SUBMISSION",
        signed=None,
        estimated=None,
        written=None,
        limit=25,
        premium=4,
        nodes=[_node("OCC_XL", occLimit=25)],
    )
    total = programme_our_amount(deal)
    assert total.share is None
    assert total.our_limit is None
    assert total.our_premium is None


def test_missing_premium_stays_missing_while_limit_is_scaled():
    deal = _deal(
        ProgrammeStatus.BOUND,
        signed=0.5,
        nodes=[_node("ILW_OPTION", status="BOUND", limit=20, placedShare=0.5)],
    )
    row = layer_our_amount(deal, deal.graph.nodes[0])
    assert row.limit_100 == 20
    assert row.premium_100 is None
    assert row.our_limit == 10
    assert row.our_premium is None


def test_declined_deal_uses_the_signed_zero_and_not_the_written_line():
    deal = _deal(
        "DECLINED",
        signed=0.0,
        written=1.0,
        nodes=[_node("OCC_XL", occLimit=15, depositPremium=1, placedShare=0.0)],
    )
    total = programme_our_amount(deal)
    assert total.our_limit == 0.0
    assert total.our_premium == 0.0
    assert total.basis == "SIGNED"


def test_planned_book_uses_the_placed_target_not_a_stale_estimate():
    deal = _deal(
        ProgrammeStatus.PLANNED,
        signed=0.15,
        estimated=0.05,
        written=0.15,
        limit=3.0,
        premium=0.3,
        nodes=[_node("OCC_XL", occLimit=20, depositPremium=2, placedShare=0.15)],
    )
    total = programme_our_amount(deal)
    assert total.basis_label == "Planned line"
    assert total.our_limit == 3.0
    assert total.our_premium == 0.3
    assert total.limit_100 == 20.0


def test_programme_without_layers_scales_the_programme_figures():
    deal = _deal("BOUND", signed=0.25, written=1, limit=20, premium=2, nodes=[])
    total = programme_our_amount(deal)
    assert total.our_limit == 5.0
    assert total.our_premium == 0.5
    assert total.share == 0.25


def test_cascading_tower_sums_tranche_limit_and_premium_at_the_first_share():
    deal = _deal(
        "BOUND",
        signed=1.0,
        nodes=[
            _node(
                "CASCADING_TOWER",
                status="BOUND",
                layers=[
                    {"occLimit": 10, "depositPremium": 1, "placedShare": 0.2},
                    {"occLimit": 15, "depositPremium": 2, "placedShare": 0.2},
                ],
            )
        ],
    )
    total = programme_our_amount(deal)
    assert total.limit_100 == 25
    assert total.premium_100 == 3
    assert total.our_limit == 5
    assert total.our_premium == 0.6


def test_surplus_share_limit_is_retention_times_lines_when_no_limit_is_named():
    deal = _deal(
        "BOUND",
        signed=0.25,
        nodes=[_node("SURPLUS_SHARE", status="BOUND", retentionLine=25, numLines=4, depositPremium=3, placedShare=0.25)],
    )
    total = programme_our_amount(deal)
    layer = layer_our_amount(deal, deal.graph.nodes[0])
    assert total.limit_100 == 100
    assert total.our_limit == 25
    assert total.our_premium == 0.75
    assert layer.limit_100 == 100
    assert layer.our_limit == 25


def test_programme_our_share_ignores_a_layer_that_prices_another_programme():
    own = SimpleNamespace(
        node_id="lyr-own",
        node_type="OCC_XL",
        params={"status": "BOUND", "occLimit": 35, "depositPremium": 7.8, "placedShare": 0.5},
    )
    foreign = SimpleNamespace(
        node_id="lyr-foreign",
        node_type="OCC_XL",
        params={"occLimit": 50, "depositPremium": 13.5, "placedShare": 1.0},
    )
    px_own = SimpleNamespace(
        node_id="px-own",
        node_type="PRICING_OUTPUT",
        params={"contractId": "prog-2027", "layerNodeId": "lyr-own"},
    )
    px_foreign = SimpleNamespace(
        node_id="px-foreign",
        node_type="PRICING_OUTPUT",
        params={"contractId": "prog-2026", "layerNodeId": "lyr-2026"},
    )
    deal = SimpleNamespace(
        programme_id="prog-2027",
        status=ProgrammeStatus.BOUND,
        signed_line=0.5,
        estimated_signed_line=None,
        written_line=1.0,
        limit=35.0,
        deposit_premium=7.8,
        graph=SimpleNamespace(
            nodes=[own, foreign, px_own, px_foreign],
            edges=[
                SimpleNamespace(source="lyr-own", target="px-own"),
                SimpleNamespace(source="lyr-foreign", target="px-foreign"),
            ],
        ),
    )
    total = programme_our_amount(deal)
    assert total.our_limit == 17.5
    assert total.our_premium == 3.9


def test_programme_our_share_keeps_an_own_layer_that_also_prices_another_programme():
    own = SimpleNamespace(
        node_id="lyr-own",
        node_type="OCC_XL",
        params={"status": "BOUND", "occLimit": 40, "depositPremium": 8.0, "placedShare": 1.0},
    )
    px_own = SimpleNamespace(
        node_id="px-own",
        node_type="PRICING_OUTPUT",
        params={"contractId": "prog-host", "layerNodeId": "lyr-own"},
    )
    px_foreign = SimpleNamespace(
        node_id="px-foreign",
        node_type="PRICING_OUTPUT",
        params={"contractId": "prog-inwards", "layerNodeId": "lyr-inwards"},
    )
    deal = SimpleNamespace(
        programme_id="prog-host",
        status=ProgrammeStatus.BOUND,
        signed_line=1.0,
        estimated_signed_line=None,
        written_line=1.0,
        limit=40.0,
        deposit_premium=8.0,
        graph=SimpleNamespace(
            nodes=[own, px_own, px_foreign],
            edges=[
                SimpleNamespace(source="lyr-own", target="px-own"),
                SimpleNamespace(source="lyr-own", target="px-foreign"),
            ],
        ),
    )
    total = programme_our_amount(deal)
    assert total.our_limit == 40.0
    assert total.our_premium == 8.0


def test_surplus_share_keeps_an_explicit_limit():
    deal = _deal(
        "BOUND",
        signed=1.0,
        nodes=[_node("SURPLUS_SHARE", status="BOUND", occLimit=40, retentionLine=25, numLines=4, depositPremium=1)],
    )
    total = programme_our_amount(deal)
    assert total.limit_100 == 40
    assert total.our_limit == 40
