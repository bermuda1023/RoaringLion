"""A deal set to hold nothing holds nothing, also on layers with no line of their own."""
from types import SimpleNamespace as NS

import pytest

from app.services.our_share import contract_signed_line, layer_share


def _deal(signed, typed, *lines):
    nodes = [
        NS(node_id=f"L{i}", node_type="OCC_XL", params={"occLimit": 10.0} | ({} if s is None else {"placedShare": s}))
        for i, s in enumerate(lines)
    ]
    return NS(
        programme_id="P", status="BOUND", signed_line=signed, written_line=0.5, contract_signed_line=typed,
        contract_written_line=0.5, estimated_signed_line=None, graph=NS(nodes=nodes, edges=[]),
    )


@pytest.mark.parametrize(
    "signed, typed, lines, expect",
    [
        (0.0, 0.5, (None, None), 0.0),  # the deal was set to zero: no share comes back
        (0.5, 0.5, (None, None), 0.5),  # the plain case
        (0.25, 0.5, (0.0, None), 0.5),  # one layer at zero, the other at the typed line
        (0.0, 0.5, (0.0, None), 0.5),  # a new layer beside a zero layer, average not yet saved
        (0.0, None, (None,), 0.0),  # no typed line stored
    ],
)
def test_line_of_a_layer_without_its_own(signed, typed, lines, expect):
    deal = _deal(signed, typed, *lines)
    assert layer_share(deal, deal.graph.nodes[-1])[0] == expect
    # What the user typed is never changed by this.
    assert contract_signed_line(deal) == (typed if typed is not None else signed)
