"""Side paths that must work per occurrence, not per loss row.

An occurrence is the set of loss-table rows that share (trial_id, event_id, day_of_year).
One storm that hits three states is three rows and one occurrence. Every check here builds
its own answer in plain Python (dictionaries and loops, no product code) and compares.

Covered:
1. Retro hedge ideas and the hedge package price Cat XL on occurrence totals.
2. The deterministic (as-if) run adds up the rows of one occurrence, and accepts the
   region-peril keys of the programme's own loss table. Burn-cost as-if events do the same.
3. The optimizer's "OEP" basis is labelled as what it is: a sum of per-layer largest events.
4. Model YoY "max occ" is the largest occurrence, not the largest row.
5. The Python DAG fallback returns real annual totals for source, filter and uplift nodes.
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np
import pytest

from app.engine import retro_market as rm
from app.engine import slice_runner as sr
from app.engine.burn_cost import (
    AsIfBurnEventInput,
    BurnCostRequest,
    canonical_region_peril,
    evaluate_burning_cost,
    resolve_as_if_events,
)
from app.engine.occurrence_groups import largest_occurrence_by_trial, occurrence_index, occurrence_totals
from app.engine.optimizer import (
    OEP_BASIS_DETAIL,
    OEP_BASIS_LABEL,
    RetroHedgeIdeasRequest,
    RocConstraint,
    _loss_matrix_for,
    _portfolio_loss_vec,
    _roc_constraint_label,
)
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_deterministic_run, evaluate_programme_dag
from app.models.domain import (
    DeterministicLossRow,
    DeterministicRunRequest,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftSet,
)
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.lineage import LineageRegistry
from app.services.loss_files import files_from_keys
from app.services.model_yoy_ep import _largest_occurrence_total

STATE_KEYS = ["US-TX-WS", "US-AL-WS", "US-MS-WS", "US-FL-WS"]


# ───────────────────────────── shared builders ─────────────────────────────


def _split_table(
    n_trials: int,
    seed: int,
    *,
    repeat_event_ids: bool = False,
    keys: list[str] | None = None,
    mean_events: float = 2.5,
) -> YeltTable:
    """A state-level table: each occurrence is 1 to 4 rows. Sorted by (trial, day, event id).

    With `repeat_event_ids`, some trials reuse one event id on two different days. Those are
    two occurrences.
    """
    rng = np.random.default_rng(seed)
    keys = keys or STATE_KEYS
    rows: list[tuple[int, int, int, int, float]] = []
    next_id = 1000
    for trial in range(1, n_trials + 1):
        count = int(rng.poisson(mean_events))
        days = sorted(int(d) for d in rng.choice(np.arange(1, 366), size=count, replace=False))
        last_id = None
        for day in days:
            if repeat_event_ids and last_id is not None and rng.random() < 0.3:
                event_id = last_id
            else:
                next_id += 1
                event_id = next_id
            last_id = event_id
            total = float(rng.lognormal(3.0, 1.2))
            n_rows = int(rng.integers(1, 5))
            shares = rng.dirichlet(np.ones(n_rows))
            regions = rng.choice(len(keys), size=n_rows, replace=False)
            for share, region in zip(shares, regions):
                rows.append((trial, day, event_id, int(region), total * float(share)))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    return YeltTable(
        sim_set_id=f"sim-gap-{seed}",
        name="state level",
        event_catalog_id="GAP_CAT",
        num_trials=n_trials,
        currency="USD",
        trial_ids=np.array([r[0] for r in rows], dtype=np.uint32),
        event_ids=np.array([r[2] for r in rows], dtype=np.uint64),
        day_of_year=np.array([r[1] for r in rows], dtype=np.uint16),
        rp_ids=np.array([r[3] for r in rows], dtype=np.int32),
        losses=np.array([r[4] for r in rows], dtype=np.float64),
        content_hash=f"gap-{seed}-{n_trials}-{int(repeat_event_ids)}",
        region_peril_keys=list(keys),
    )


def _occurrence_dict(table: YeltTable, values: np.ndarray | None = None) -> dict[tuple[int, int], float]:
    """Plain-Python occurrence totals keyed strictly by (trial, event id) (Rule 2)."""
    vals = table.losses if values is None else values
    out: dict[tuple[int, int], float] = defaultdict(float)
    for t, e, v in zip(table.trial_ids.tolist(), table.event_ids.tolist(), vals.tolist()):
        out[(t, e)] += v
    return dict(out)


def _brute_cat_xl(
    occ: dict[tuple[int, int], float],
    n_trials: int,
    attachment: float,
    limit: float,
    reinstatements: float,
) -> np.ndarray:
    """Cat XL year recovery: each occurrence pays up to one limit, the year up to (1 + reinstatements) limits."""
    annual = [0.0] * n_trials
    for (trial, _event), loss in occ.items():
        annual[trial - 1] += min(max(loss - attachment, 0.0), limit)
    cap = (1.0 + reinstatements) * limit
    return np.array([min(v, cap) for v in annual])


def _brute_largest_by_trial(occ: dict[tuple[int, int], float], n_trials: int) -> np.ndarray:
    best = [0.0] * n_trials
    for (trial, _event), loss in occ.items():
        best[trial - 1] = max(best[trial - 1], loss)
    return np.array(best)


def _deal(
    nodes: list[GraphNodeSpec],
    edges: list[GraphEdgeSpec],
    *,
    sim_set_id: str = "sim-gap",
    programme_id: str = "P-GAP",
) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=programme_id,
        cedent_name="Cedent",
        programme_name=programme_id,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="UW",
        broker="B",
        status=ProgrammeStatus.BOUND,
        sim_set_id=sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u", name="u", rules=[]),
        graph=GraphSpec(graph_id=f"g-{programme_id}", name="g", nodes=nodes, edges=edges),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=10.0,
        limit=100.0,
        rol=0.1,
        brokerage_pct=0.0,
        collateral_required=0.0,
        currency="USD",
        region_perils=["US-FL-WS"],
        perils=[],
    )


def _node(node_id: str, node_type: NodeType, **params: object) -> GraphNodeSpec:
    return GraphNodeSpec(node_id=node_id, node_type=node_type, label=node_id, params=params)


def _edge(source: str, target: str) -> GraphEdgeSpec:
    return GraphEdgeSpec(edge_id=f"{source}-{target}", source=source, target=target, sign=1, weight=1.0)


def _loss(loss_id: str, name: str, when: str, key: str, amount: float) -> DeterministicLossRow:
    return DeterministicLossRow(
        loss_id=loss_id, event_name=name, occurrence_datetime=when, region_peril_key=key, ground_up_loss=amount
    )


# ───────────────────────── occurrence grouping helper ──────────────────────


def test_occurrence_totals_match_a_plain_dictionary_and_keep_days_apart():
    table = _split_table(400, seed=11, repeat_event_ids=True)
    ref = _occurrence_dict(table)
    # Rule 2: rows sharing (trial, event_id) aggregate across regional days into one occurrence.
    by_trial_event: dict[tuple[int, int], set[int]] = defaultdict(set)
    for trial, event, day in zip(table.trial_ids.tolist(), table.event_ids.tolist(), table.day_of_year.tolist()):
        by_trial_event[(trial, event)].add(day)
    assert any(len(days) > 1 for days in by_trial_event.values())

    group_trials, totals = occurrence_totals(table.losses, table.trial_ids, table.event_ids, table.day_of_year)
    assert len(totals) == len(ref)
    assert sorted(np.round(totals, 9).tolist()) == sorted(round(v, 9) for v in ref.values())
    assert float(np.sum(totals)) == pytest.approx(float(np.sum(table.losses)), rel=1e-12)
    assert np.array_equal(
        np.bincount(group_trials.astype(np.int64) - 1, minlength=table.num_trials),
        np.bincount(np.array([k[0] for k in ref]) - 1, minlength=table.num_trials),
    )

    # Row order must not matter: shuffle the rows and get the same totals per occurrence.
    perm = np.random.default_rng(5).permutation(len(table.losses))
    row_group, group_trials_p = occurrence_index(table.trial_ids[perm], table.event_ids[perm], table.day_of_year[perm])
    shuffled = np.bincount(row_group, weights=table.losses[perm], minlength=len(group_trials_p))
    assert np.allclose(np.sort(shuffled), np.sort(totals), rtol=0, atol=1e-9)

    largest = largest_occurrence_by_trial(
        table.losses, table.trial_ids, table.event_ids, table.day_of_year, table.num_trials
    )
    assert np.allclose(largest, _brute_largest_by_trial(ref, table.num_trials), rtol=0, atol=1e-9)

    # Hand case: event 7 across day 10 (60 + 60) and day 200 (90) aggregates to 210; distinct event IDs stay separate.
    _, hand = occurrence_totals(
        np.array([60.0, 60.0, 90.0]),
        np.array([1, 1, 1], dtype=np.uint32),
        np.array([7, 7, 7], dtype=np.uint64),
        np.array([10, 10, 200], dtype=np.uint16),
    )
    assert hand.tolist() == [210.0]
    _, hand_sep = occurrence_totals(
        np.array([60.0, 60.0, 90.0]),
        np.array([1, 1, 1], dtype=np.uint32),
        np.array([7, 7, 8], dtype=np.uint64),
        np.array([10, 10, 200], dtype=np.uint16),
    )
    assert hand_sep.tolist() == [120.0, 90.0]
    # No event ids: every row stands alone (the old behaviour for callers with one row per event).
    _, alone = occurrence_totals(np.array([60.0, 60.0]), np.array([1, 1], dtype=np.uint32), None)
    assert alone.tolist() == [60.0, 60.0]
    with pytest.raises(ValueError, match="do not line up"):
        occurrence_totals(np.array([1.0, 2.0]), np.array([1, 1], dtype=np.uint32), np.array([1], dtype=np.uint64))


# ───────────────────────── 1. retro hedge ideas / package ──────────────────


def test_retro_cat_xl_is_priced_on_occurrence_totals_not_rows():
    table = _split_table(1500, seed=7, repeat_event_ids=True)
    n = table.num_trials
    occ = _occurrence_dict(table)
    assert len(occ) < len(table.losses)  # the table really has split occurrences

    # Direct numbers: Cat XL 50 xs 80 with one reinstatement.
    group_trials, totals = occurrence_totals(table.losses, table.trial_ids, table.event_ids, table.day_of_year)
    per_occurrence = rm.occurrence_year_recovery(group_trials.astype(np.int64) - 1, totals, 80.0, 50.0, n, 1.0)
    per_row = rm.occurrence_year_recovery(table.trial_ids.astype(np.int64) - 1, table.losses, 80.0, 50.0, n, 1.0)
    brute = _brute_cat_xl(occ, n, 80.0, 50.0, 1.0)
    assert np.allclose(per_occurrence, brute, rtol=0, atol=1e-9)
    assert float(per_row.mean()) < float(brute.mean()) * 0.8  # the per-row answer is far too low

    req = RetroHedgeIdeasRequest(include_retro_agg_xl=False)
    reinstatements, _rate = rm.cat_xl_terms(req)
    annual = np.zeros(n)
    for (trial, _e, _d), loss in occ.items():
        annual[trial - 1] += loss

    ranked = rm.rank_unl_hedge_ideas(
        table.losses, table.trial_ids, n, req, None, event_ids=table.event_ids, day_of_year=table.day_of_year
    )
    cat_ideas = ranked["ideas"]
    assert cat_ideas and all(i["structure"] == "OCCURRENCE" for i in cat_ideas)
    for idea in cat_ideas:
        ref = _brute_cat_xl(occ, n, idea["attachment_m"], idea["limit_m"], reinstatements)
        assert idea["expected_recovery_m"] == pytest.approx(float(ref.mean()), abs=1e-4)
    assert ranked["subject_expected_loss_m"] == pytest.approx(float(annual.mean()), abs=1e-4)

    # Aggregate covers read the year's total, which the grouping must leave unchanged.
    agg_ranked = rm.rank_unl_hedge_ideas(
        table.losses, table.trial_ids, n, RetroHedgeIdeasRequest(include_retro_cat_xl=False), None,
        event_ids=table.event_ids, day_of_year=table.day_of_year,
    )
    assert agg_ranked["ideas"]
    for idea in agg_ranked["ideas"]:
        ref = np.clip(annual - idea["attachment_m"], 0.0, idea["limit_m"])
        assert idea["expected_recovery_m"] == pytest.approx(float(ref.mean()), abs=1e-4)

    # Same answer as a table that already has one row per occurrence.
    one_row = rm.rank_unl_hedge_ideas(totals, group_trials, n, req, None)
    assert one_row == ranked
    # And not the answer rows give when the ids are left out.
    rows_only = rm.rank_unl_hedge_ideas(table.losses, table.trial_ids, n, req, None)
    assert rows_only["ideas"] != cat_ideas


def test_retro_package_attaches_and_recovers_on_occurrence_totals():
    table = _split_table(1500, seed=7, repeat_event_ids=True)
    n = table.num_trials
    occ = _occurrence_dict(table)
    largest = _brute_largest_by_trial(occ, n)
    req = RetroHedgeIdeasRequest(include_retro_agg_xl=False)
    reinstatements, _rate = rm.cat_xl_terms(req)

    pkg = rm.build_hedge_package(
        table.losses, table.trial_ids, n, req, None, event_ids=table.event_ids, day_of_year=table.day_of_year
    )
    layers = [layer for layer in pkg["layers"] if layer["structure"] == "OCCURRENCE"]
    assert layers, "expected the package to hold a Cat XL"
    for layer in layers:
        att, lim, line = layer["attachment_m"], layer["limit_m"], layer["line_pct"] / 100.0
        ref = _brute_cat_xl(occ, n, att, lim, reinstatements)
        assert layer["expected_recovery_m"] == pytest.approx(line * float(ref.mean()), abs=1e-4)
        assert layer["attach_probability_pct"] == pytest.approx(float(np.mean(ref > 1e-9)) * 100.0, abs=0.01)
        assert layer["exhaust_probability_pct"] == pytest.approx(
            float(np.mean(largest >= att + lim - 1e-6)) * 100.0, abs=0.01
        )

    group_trials, totals = occurrence_totals(table.losses, table.trial_ids, table.event_ids, table.day_of_year)
    assert rm.build_hedge_package(totals, group_trials, n, req, None) == pkg
    rows_only = rm.build_hedge_package(table.losses, table.trial_ids, n, req, None)
    assert [layer["attachment_m"] for layer in rows_only["layers"]] != [layer["attachment_m"] for layer in layers]


def test_retro_ideas_net_of_in_force_hedges_stay_per_occurrence():
    table = _split_table(1200, seed=21)
    n = table.num_trials
    occ = _occurrence_dict(table)
    gross = np.zeros(n)
    for (trial, _e, _d), loss in occ.items():
        gross[trial - 1] += loss
    in_force = np.clip(gross - 60.0, 0.0, 40.0)
    # In-force hedges recover on the year, so each occurrence keeps the year's net-to-gross share.
    net = np.maximum(gross - in_force, 0.0)
    occ_net = {k: (v * net[k[0] - 1] / gross[k[0] - 1] if gross[k[0] - 1] > 1e-12 else 0.0) for k, v in occ.items()}

    req = RetroHedgeIdeasRequest(include_retro_agg_xl=False)
    reinstatements, _rate = rm.cat_xl_terms(req)
    ranked = rm.rank_unl_hedge_ideas(
        table.losses, table.trial_ids, n, req, in_force, event_ids=table.event_ids, day_of_year=table.day_of_year
    )
    assert ranked["ideas"]
    for idea in ranked["ideas"]:
        ref = _brute_cat_xl(occ_net, n, idea["attachment_m"], idea["limit_m"], reinstatements)
        assert idea["expected_recovery_m"] == pytest.approx(float(ref.mean()), abs=1e-4)
    assert ranked["subject_expected_loss_m"] == pytest.approx(float(net.mean()), abs=1e-4)


def test_retro_ideas_reject_ids_that_do_not_line_up():
    table = _split_table(50, seed=3)
    with pytest.raises(ValueError, match="do not line up"):
        rm.rank_unl_hedge_ideas(
            table.losses, table.trial_ids, table.num_trials, RetroHedgeIdeasRequest(), None,
            event_ids=table.event_ids[:-1], day_of_year=table.day_of_year,
        )


def test_retro_ideas_route_passes_the_master_tables_event_ids_and_days(monkeypatch: pytest.MonkeyPatch):
    """The route must hand both functions the event id and day of every snapshot row."""
    import os
    import sys

    if "app.main" not in sys.modules and not os.environ.get("KRAKEN_GAP_ROUTE_TEST"):
        # Starting the whole app takes about a minute. In the full suite it is already loaded.
        pytest.skip("needs the running app: runs inside the full suite, or with KRAKEN_GAP_ROUTE_TEST=1")
    from fastapi.testclient import TestClient

    import app.routes_extended as routes
    from app.main import app

    seen: list[tuple[str, int, dict]] = []
    real_package, real_ideas = routes.build_hedge_package, routes.rank_unl_hedge_ideas

    def spy_package(events, trial_ids, *args, **kwargs):
        seen.append(("package", len(events), dict(kwargs, n_trial_ids=len(trial_ids))))
        return real_package(events, trial_ids, *args, **kwargs)

    def spy_ideas(events, trial_ids, *args, **kwargs):
        seen.append(("ideas", len(events), dict(kwargs, n_trial_ids=len(trial_ids))))
        return real_ideas(events, trial_ids, *args, **kwargs)

    monkeypatch.setattr(routes, "build_hedge_package", spy_package)
    monkeypatch.setattr(routes, "rank_unl_hedge_ideas", spy_ideas)
    response = TestClient(app).post(
        "/api/optimizer/retro-ideas", json={"maxRetroLayers": 1, "includeInForceHedges": False}
    )
    assert response.status_code == 200, response.text
    assert sorted(name for name, _n, _kw in seen) == ["ideas", "package"]
    for _name, n_rows, kwargs in seen:
        assert n_rows > 0
        assert kwargs["n_trial_ids"] == n_rows
        assert kwargs.get("event_ids") is not None and len(kwargs["event_ids"]) == n_rows
        assert kwargs.get("day_of_year") is not None and len(kwargs["day_of_year"]) == n_rows


# ───────────────────────── 2. deterministic (as-if) run ────────────────────


def _det_reference(
    losses: list[DeterministicLossRow],
    *,
    kind: str,
    limit: float,
    attachment: float,
    reinstatements: float = 0.0,
    cession: float = 1.0,
    event_cap: float | None = None,
    share: float = 1.0,
) -> dict[str, float]:
    """Ceded loss per loss id for one layer, worked out by hand rules.

    Rows with the same event name on the same calendar date are one occurrence. Occurrences
    are taken in time order. The occurrence's ceded loss is shared by its rows in proportion
    to their size.
    """
    groups: dict[tuple[str, str], list[DeterministicLossRow]] = {}
    for row in sorted(losses, key=lambda r: r.occurrence_datetime):
        groups.setdefault((row.event_name.strip().casefold(), row.occurrence_datetime[:10]), []).append(row)
    ceded: dict[str, float] = defaultdict(float)
    paid_so_far = 0.0  # occurrence XL: limit used in the year
    cumulative = 0.0  # aggregate XL: subject so far in the year
    agg_paid = 0.0
    for rows in groups.values():
        total = sum(r.ground_up_loss for r in rows)
        if kind == "OCC_XL":
            pay = min(max(total - attachment, 0.0), limit)
            pay = min(pay, max((1.0 + reinstatements) * limit - paid_so_far, 0.0))
            paid_so_far += pay
        elif kind == "AGG_XL":
            cumulative += total
            target = min(max(cumulative - attachment, 0.0), limit)
            pay = target - agg_paid
            agg_paid = target
        else:  # quota share with a cap on the ceded amount of one occurrence
            pay = total * cession
            if event_cap is not None:
                pay = min(pay, event_cap)
        for r in rows:
            ceded[r.loss_id] += share * pay * (r.ground_up_loss / total if total > 0 else 0.0)
    return dict(ceded)


def test_deterministic_run_adds_up_the_rows_of_one_occurrence():
    deal = _deal(
        [
            _node("src", NodeType.LOSS_SOURCE),
            _node("occ", NodeType.OCC_XL, occLimit=50.0, occAttachment=100.0, placedShare=1.0,
                  depositPremium=5.0, reinstatements=1),
        ],
        [_edge("src", "occ")],
    )
    when = "2027-08-20T00:00:00"

    def run(losses: list[DeterministicLossRow]):
        return evaluate_deterministic_run(
            DeterministicRunRequest(programme_id=deal.programme_id, losses=losses), deal, LineageRegistry(persist=False)
        )

    # One storm entered as Florida 60 and Southeast 60. 120 through 50 xs 100 cedes 20.
    split = run([_loss("a", "Hurricane X", when, "US-FL-WS", 60.0), _loss("b", "Hurricane X", when, "US-SE-WS", 60.0)])
    assert split.total_ceded == pytest.approx(20.0)
    steps = split.layer_statements[0].steps
    assert [s.loss_id for s in steps] == ["a", "b"]
    assert [s.ceded_loss for s in steps] == pytest.approx([10.0, 10.0])
    assert [s.subject_loss for s in steps] == pytest.approx([60.0, 60.0])
    # Both rows show the layer before and after the whole occurrence.
    assert {s.state_before.remaining_agg_limit for s in steps} == {100.0}
    assert {s.state_after.remaining_agg_limit for s in steps} == {80.0}

    whole = run([_loss("a", "Hurricane X", when, "US-FL-WS", 120.0)])
    assert whole.total_ceded == pytest.approx(split.total_ceded)

    # Different storms on the same day, and the same name on another day, stay apart.
    two_names = run([_loss("a", "Hurricane X", when, "US-FL-WS", 60.0), _loss("b", "Hurricane Y", when, "US-SE-WS", 60.0)])
    assert two_names.total_ceded == pytest.approx(0.0)
    two_days = run([
        _loss("a", "Hurricane X", when, "US-FL-WS", 60.0),
        _loss("b", "Hurricane X", "2027-08-21T00:00:00", "US-SE-WS", 60.0),
    ])
    assert two_days.total_ceded == pytest.approx(0.0)
    # Same name and day-of-year but another calendar year is another occurrence.
    two_years = run([
        _loss("a", "Hurricane X", "2026-08-20T00:00:00", "US-FL-WS", 60.0),
        _loss("b", "Hurricane X", when, "US-SE-WS", 60.0),
    ])
    assert two_years.total_ceded == pytest.approx(0.0)
    # Blank names are matched on the loss id only.
    blank = run([_loss("a", "", when, "US-FL-WS", 60.0), _loss("b", "", when, "US-SE-WS", 60.0)])
    assert blank.total_ceded == pytest.approx(0.0)


@pytest.mark.parametrize("seed", range(12))
def test_deterministic_run_matches_hand_rules_on_random_split_lists(seed: int):
    rng = np.random.default_rng(100 + seed)
    keys = ["US-FL-WS", "US-SE-WS", "US-NE-WS", "US-TX-WS"]
    losses: list[DeterministicLossRow] = []
    n_events = int(rng.integers(3, 8))
    for e in range(n_events):
        day = int(rng.integers(1, 28))
        month = int(rng.integers(6, 11))
        when = f"2027-{month:02d}-{day:02d}T{int(rng.integers(0, 24)):02d}:00:00"
        total = float(rng.lognormal(4.2, 0.8))
        n_rows = int(rng.integers(1, 4))
        shares = rng.dirichlet(np.ones(n_rows))
        regions = rng.choice(len(keys), size=n_rows, replace=False)
        for j in range(n_rows):
            losses.append(_loss(f"L{e}-{j}", f"Storm {e}", when, keys[int(regions[j])], round(total * float(shares[j]), 4)))
    order = rng.permutation(len(losses))
    losses = [losses[i] for i in order]  # the request order must not matter

    occ_lim, occ_att = float(rng.choice([30.0, 50.0, 80.0])), float(rng.choice([40.0, 70.0, 100.0]))
    reinst = float(rng.choice([0.0, 1.0, 2.0]))
    occ_share = float(rng.choice([1.0, 0.5]))
    agg_lim, agg_att = float(rng.choice([60.0, 120.0])), float(rng.choice([100.0, 200.0]))
    qs_cap = float(rng.choice([25.0, 60.0]))
    deal = _deal(
        [
            _node("src", NodeType.LOSS_SOURCE),
            _node("occ", NodeType.OCC_XL, occLimit=occ_lim, occAttachment=occ_att, placedShare=occ_share,
                  depositPremium=5.0, reinstatements=reinst),
            _node("agg", NodeType.AGG_XL, aggLimit=agg_lim, aggAttachment=agg_att, placedShare=1.0, depositPremium=5.0),
            _node("qs", NodeType.QUOTA_SHARE, cessionShare=0.4, eventCap=qs_cap, placedShare=1.0, depositPremium=5.0),
        ],
        [_edge("src", "occ"), _edge("src", "agg"), _edge("src", "qs")],
    )
    res = evaluate_deterministic_run(
        DeterministicRunRequest(programme_id=deal.programme_id, losses=losses), deal, LineageRegistry(persist=False)
    )
    refs = {
        "occ": _det_reference(losses, kind="OCC_XL", limit=occ_lim, attachment=occ_att, reinstatements=reinst, share=occ_share),
        "agg": _det_reference(losses, kind="AGG_XL", limit=agg_lim, attachment=agg_att),
        "qs": _det_reference(losses, kind="QS", limit=0.0, attachment=0.0, cession=0.4, event_cap=qs_cap),
    }
    by_layer = {st.layer_id: st for st in res.layer_statements}
    assert set(by_layer) == set(refs)
    for layer_id, ref in refs.items():
        statement = by_layer[layer_id]
        got = {s.loss_id: s.ceded_loss for s in statement.steps}
        assert set(got) == set(ref)
        for loss_id, want in ref.items():
            assert got[loss_id] == pytest.approx(want, abs=2e-4), (layer_id, loss_id)
        assert statement.total_ceded_loss == pytest.approx(sum(ref.values()), abs=2e-3)
        assert statement.total_subject_loss == pytest.approx(sum(r.ground_up_loss for r in losses), abs=2e-3)
    assert res.total_ceded == pytest.approx(sum(sum(r.values()) for r in refs.values()), abs=5e-3)


def test_deterministic_run_accepts_the_programmes_own_region_keys():
    own = ["US-TX-WS", "US-AL-WS", "US-MS-WS"]
    sim_files = {"sim-own": files_from_keys(own, sim_set_id="sim-own", name="state table")}
    when = "2027-09-01T00:00:00"

    plain = _deal(
        [
            _node("src", NodeType.LOSS_SOURCE),
            _node("x", NodeType.OCC_XL, occLimit=100.0, occAttachment=40.0, placedShare=1.0,
                  depositPremium=5.0, reinstatementsUnlimited=True),
        ],
        [_edge("src", "x")],
        sim_set_id="sim-own",
    )

    def run(deal: ProgrammeDeal, losses: list[DeterministicLossRow]):
        return evaluate_deterministic_run(
            DeterministicRunRequest(programme_id=deal.programme_id, losses=losses),
            deal,
            LineageRegistry(persist=False),
            sim_files=sim_files,
        )

    # 90 through 100 xs 40 cedes 50, whichever of the table's keys carries it.
    for key in own:
        assert run(plain, [_loss("L1", "E", when, key, 90.0)]).total_ceded == pytest.approx(50.0), key
    # One storm over two of the table's own states: 60 + 60 = 120, cedes 80.
    both = run(plain, [_loss("a", "Storm", when, "US-AL-WS", 60.0), _loss("b", "Storm", when, "US-MS-WS", 60.0)])
    assert both.total_ceded == pytest.approx(80.0)
    # A key that is neither a house key nor one of the table's keys is still refused.
    with pytest.raises(ValueError, match="Unknown region-peril"):
        run(plain, [_loss("L1", "E", when, "US-ZZ-WS", 90.0)])
    # Without the table's keys the same Alabama row is refused, as before.
    other = _deal(plain.graph.nodes, plain.graph.edges, sim_set_id="sim-not-stored")
    with pytest.raises(ValueError, match="Unknown region-peril"):
        evaluate_deterministic_run(
            DeterministicRunRequest(programme_id=other.programme_id, losses=[_loss("L1", "E", when, "US-AL-WS", 90.0)]),
            other,
            LineageRegistry(persist=False),
            sim_files={},
        )

    # A region filter on one of the table's own keys keeps that key's rows and drops the rest.
    filtered = _deal(
        [
            _node("src", NodeType.LOSS_SOURCE),
            _node("f", NodeType.REGION_PERIL_FILTER, regionPerils=["US-AL-WS"]),
            _node("x", NodeType.OCC_XL, occLimit=100.0, occAttachment=40.0, placedShare=1.0,
                  depositPremium=5.0, reinstatementsUnlimited=True),
        ],
        [_edge("src", "f"), _edge("f", "x")],
        sim_set_id="sim-own",
    )
    kept = run(filtered, [_loss("a", "Storm", when, "US-AL-WS", 90.0), _loss("b", "Storm", when, "US-MS-WS", 500.0)])
    by_id = {s.loss_id: s.ceded_loss for s in kept.layer_statements[0].steps}
    assert by_id == pytest.approx({"a": 50.0, "b": 0.0})


def test_burn_cost_as_if_events_accept_the_programmes_own_region_keys():
    assert canonical_region_peril("us-fl", "ws") == "US-FL-WS"
    with pytest.raises(ValueError, match="Unknown region/peril"):
        canonical_region_peril("US-AL", "WS")
    assert canonical_region_peril("us-al", "ws", {"US-AL-WS"}) == "US-AL-WS"
    with pytest.raises(ValueError, match="Unknown region/peril"):
        canonical_region_peril("US-GA", "WS", {"US-AL-WS"})


def test_stored_table_keys_open_the_deterministic_run_and_the_as_if_burn():
    """The sim-set row stores the table's own key list. A client region such as GULF is one of them."""
    import json

    from app.db.database import get_session
    from app.db.models import SimSetRecord

    sim_id = "sim-gap-own-keys"
    table_keys = ["US-TX-WS", "US-AL-WS", "GULF", "US-MS-WS"]
    with get_session() as db:
        db.merge(
            SimSetRecord(
                sim_set_id=sim_id,
                name="state table",
                event_catalog_id="GAP_CAT",
                num_trials=10,
                total_events=0,
                parquet_path="",
                content_hash="gap-own-keys",
                region_perils_json=json.dumps(["US-AL-WS", "US-MS-WS", "US-TX-WS"]),
                rp_keys_json=json.dumps(table_keys),
            )
        )
        db.commit()
    try:
        deal = _deal(
            [
                _node("src", NodeType.LOSS_SOURCE),
                _node("x", NodeType.OCC_XL, occLimit=50.0, occAttachment=100.0, placedShare=1.0,
                      depositPremium=5.0, reinstatements=1),
            ],
            [_edge("src", "x")],
            sim_set_id=sim_id,
        )
        assert set(table_keys) <= sr.programme_own_rp_keys(deal)
        when = "2026-08-20T00:00:00Z"

        def run(losses: list[DeterministicLossRow]):
            return evaluate_deterministic_run(
                DeterministicRunRequest(programme_id=deal.programme_id, losses=losses), deal, LineageRegistry(persist=False)
            )

        # 130 through 50 xs 100 cedes 30, on a state key and on the client's own region key.
        for key in ("US-AL-WS", "GULF", "US-FL-WS"):
            assert run([_loss("L1", "E", when, key, 130.0)]).total_ceded == pytest.approx(30.0), key
        with pytest.raises(ValueError, match="Unknown region-peril"):
            run([_loss("L1", "E", when, "US-ZZ-WS", 130.0)])

        # As-if burn events: the same keys pass the check, and keep the table's spelling.
        alabama = AsIfBurnEventInput(year=2026, event_name="Hurricane X", region="us-al", peril="ws",
                                     ground_up_loss=60.0, occurrence_datetime=when)
        mississippi = alabama.model_copy(update={"region": "US-MS"})
        assert [e.region_peril_key for e in resolve_as_if_events([alabama, mississippi], deal)] == ["US-AL-WS", "US-MS-WS"]
        with pytest.raises(ValueError, match="Unknown region/peril"):
            resolve_as_if_events([alabama])  # no programme, so only house keys
        with pytest.raises(ValueError, match="Unknown region/peril"):
            resolve_as_if_events([alabama.model_copy(update={"region": "US-ZZ"})], deal)

        # One storm entered as Alabama 60 and Mississippi 60. With no hours clause the rows reach
        # the deterministic run as two rows, and must still be one 120 occurrence: 50 xs 100 cedes 20.
        for hours in (0, 72):
            burn = evaluate_burning_cost(
                BurnCostRequest(
                    programme_id=deal.programme_id, start_year=2026, end_year=2026, annual_severity_trend=0.0,
                    hours_clause=hours, events=[alabama, mississippi],
                ),
                deal,
                LineageRegistry(persist=False),
            )
            assert burn.yearly_rows[0].ceded_loss == pytest.approx(20.0), hours
            assert sum(row.ceded_loss for row in burn.event_rows) == pytest.approx(20.0), hours
    finally:
        with get_session() as db:
            rec = db.get(SimSetRecord, sim_id)
            if rec is not None:
                db.delete(rec)
                db.commit()


# ───────────────────────── 3. optimizer OEP labelling ──────────────────────


def test_optimizer_oep_is_labelled_as_a_sum_of_layer_largest_events():
    # Layer A pays 50 on event 1. Layer B pays 50 on event 2, same year.
    layer_events = {"A": {1: 50.0, 2: 0.0}, "B": {1: 0.0, 2: 50.0}}
    mat = np.array([[50.0], [50.0]], dtype=np.float32)
    occ = np.array([[max(layer_events["A"].values())], [max(layer_events["B"].values())]], dtype=np.float32)
    weights = np.array([1.0, 1.0])
    solver_oep = _portfolio_loss_vec(_loss_matrix_for("OEP", mat, occ), weights)
    sum_of_layer_largest = sum(max(ev.values()) for ev in layer_events.values())
    book_largest_event = max(sum(ev[e] for ev in layer_events.values()) for e in (1, 2))
    assert sum_of_layer_largest == pytest.approx(100.0)
    assert float(solver_oep[0]) == pytest.approx(sum_of_layer_largest)
    assert book_largest_event == pytest.approx(50.0)  # what a true book OEP would say

    # With a hedge on another event the figure is too low, so it is not called an upper bound.
    hedge_occ = np.array([[50.0], [-50.0]], dtype=np.float32)
    assert float(_portfolio_loss_vec(_loss_matrix_for("OEP", mat, hedge_occ), weights)[0]) == pytest.approx(0.0)

    assert "layer sum" in OEP_BASIS_LABEL
    assert "not the book's largest event" in OEP_BASIS_DETAIL
    oep_label = _roc_constraint_label(RocConstraint(metric="TVAR", return_period=10, basis="OEP"))
    assert OEP_BASIS_LABEL in oep_label
    aep_label = _roc_constraint_label(RocConstraint(metric="VAR", return_period=10))
    assert aep_label == "Min 1-in-10 RoC (VaR) (%)"


# ───────────────────────── 4. model YoY max occ ────────────────────────────


def test_model_yoy_max_occ_is_the_largest_occurrence():
    assert _largest_occurrence_total(
        np.array([60.0, 60.0, 80.0]),
        np.array([1, 1, 2], dtype=np.uint32),
        np.array([777, 777, 888], dtype=np.uint64),
        np.array([220, 220, 250], dtype=np.uint16),
    ) == pytest.approx(120.0)
    assert _largest_occurrence_total(
        np.zeros(0), np.zeros(0, dtype=np.uint32), np.zeros(0, dtype=np.uint64), np.zeros(0, dtype=np.uint16)
    ) == 0.0

    table = _split_table(800, seed=33, repeat_event_ids=True)
    occ = _occurrence_dict(table)
    want = max(occ.values())
    got = _largest_occurrence_total(table.losses, table.trial_ids, table.event_ids, table.day_of_year)
    assert got == pytest.approx(want, abs=1e-4)
    assert got > float(np.max(table.losses)) + 1e-6  # the largest row is smaller than the largest occurrence


# ───────────────────────── 5. Python DAG fallback totals ───────────────────


def _fallback_graph() -> tuple[list[GraphNodeSpec], list[GraphEdgeSpec]]:
    nodes = [
        _node("src", NodeType.LOSS_SOURCE),
        _node("rpf", NodeType.REGION_PERIL_FILTER, regionPerils=["US-AL-WS", "US-MS-WS"]),
        _node("dwf", NodeType.DATE_WINDOW_FILTER, startDay=150, endDay=300),
        _node("lsf", NodeType.LOSS_SIZE_FILTER, minLoss=30.0),
        _node("eof", NodeType.EVENT_ORDER_FILTER, minOrder=2, minLossThreshold=0.0),
        _node("upl", NodeType.UPLIFT, factor=1.25, additiveLoad=0.0),
        _node("occ", NodeType.OCC_XL, occLimit=50.0, occAttachment=40.0, placedShare=1.0,
              depositPremium=5.0, reinstatements=1),
        _node("out", NodeType.YELT_OUTPUT),
    ]
    edges = [_edge("src", k) for k in ("rpf", "dwf", "lsf", "eof", "upl", "occ")] + [_edge("lsf", "out")]
    return nodes, edges


def _fallback_reference(table: YeltTable) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Annual total and largest occurrence per trial for each simple node, in plain Python."""
    n = table.num_trials
    keys = table.region_peril_keys or []
    rows = list(zip(
        table.trial_ids.tolist(), table.event_ids.tolist(), table.day_of_year.tolist(),
        table.rp_ids.tolist(), table.losses.tolist(),
    ))
    occ_total: dict[tuple[int, int, int], float] = defaultdict(float)
    for t, e, d, _r, v in rows:
        occ_total[(t, e, d)] += v
    # Order of each occurrence inside its trial: by day, then event id.
    rank: dict[tuple[int, int, int], int] = {}
    per_trial: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for t, e, d in occ_total:
        per_trial[t].append((d, e))
    for t, items in per_trial.items():
        for position, (d, e) in enumerate(sorted(items), start=1):
            rank[(t, e, d)] = position

    def keep(node: str, t: int, e: int, d: int, r: int, v: float) -> float:
        if node == "src":
            return v
        if node == "rpf":
            return v if keys[r] in ("US-AL-WS", "US-MS-WS") else 0.0
        if node == "dwf":
            return v if 150 <= d <= 300 else 0.0
        if node in ("lsf", "out"):
            return v if occ_total[(t, e, d)] >= 30.0 else 0.0
        if node == "eof":
            return v if rank[(t, e, d)] >= 2 else 0.0
        return v * 1.25  # upl

    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for node in ("src", "rpf", "dwf", "lsf", "eof", "upl", "out"):
        annual = [0.0] * n
        by_occ: dict[tuple[int, int, int], float] = defaultdict(float)
        for t, e, d, r, v in rows:
            kept = keep(node, t, e, d, r, v)
            annual[t - 1] += kept
            by_occ[(t, e, d)] += kept
        largest = [0.0] * n
        for (t, _e, _d), v in by_occ.items():
            largest[t - 1] = max(largest[t - 1], v)
        out[node] = (np.array(annual), np.array(largest))
    return out


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_python_fallback_returns_real_totals_for_source_filter_and_uplift_nodes(
    seed: int, monkeypatch: pytest.MonkeyPatch
):
    table = _split_table(300, seed=seed)
    nodes, edges = _fallback_graph()
    deal = _deal(nodes, edges, sim_set_id=table.sim_set_id)
    sim_files = {table.sim_set_id: files_from_keys(STATE_KEYS, sim_set_id=table.sim_set_id, name="t")}
    ref = _fallback_reference(table)
    assert float(ref["src"][0].sum()) > 0 and float(ref["eof"][0].sum()) > 0

    def run(need_occurrence: bool, need_events: bool = True):
        _resp, vecs = evaluate_programme_dag(
            deal, table, LineageRegistry(persist=False), views=[ViewOfRisk.UNADJUSTED],
            compute_metrics=False, need_events=need_events, need_occurrence=need_occurrence, sim_files=sim_files,
        )
        return vecs

    rust = run(need_occurrence=True)
    monkeypatch.setattr(sr, "_compile_rust_dag_plan", lambda **_kwargs: None)  # force the Python path
    python = run(need_occurrence=True)
    python_no_occ = run(need_occurrence=False)

    for node, (annual_ref, largest_ref) in ref.items():
        for name, vecs in (("rust", rust), ("python", python), ("python_no_occ", python_no_occ)):
            got = np.asarray(vecs["annual"]["UNADJUSTED"][node], dtype=np.float64)
            assert np.allclose(got, annual_ref, rtol=0, atol=1e-8), (node, name)
        for name, vecs in (("rust", rust), ("python", python)):
            got = np.asarray(vecs["occurrence"]["UNADJUSTED"][node], dtype=np.float64)
            assert np.allclose(got, largest_ref, rtol=0, atol=1e-8), (node, name)
    # The layer was already right on both paths. It must stay equal.
    assert np.allclose(
        python["annual"]["UNADJUSTED"]["occ"], rust["annual"]["UNADJUSTED"]["occ"], rtol=0, atol=1e-8
    )

    # With no event streams asked for, the output node still carries the real total.
    lean = run(need_occurrence=False, need_events=False)
    assert np.allclose(lean["annual"]["UNADJUSTED"]["out"], ref["out"][0], rtol=0, atol=1e-8)
