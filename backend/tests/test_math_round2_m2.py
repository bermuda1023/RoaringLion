"""Uplift calibration and the loss-table reshaper on state-level tables.

Every expected number comes from a plain Python walk over the rows, grouped by
(trial, event, day), never from the code under test.

The one test named ``*_needs_merged_kernel`` needs the kernel in which several curve rules of
one set read the same occurrence size. All others pass with the kernel of commit 5e9fac9.
"""

from __future__ import annotations

import time
import uuid
from collections import defaultdict

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine import yelt_reshaper as yr
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import apply_deal_view
from app.main import CONTRACT_STORE, LINEAGE, SIM_STORE, app
from app.models.domain import CurvePoint, UpliftRule, UpliftSet
from app.models.enums import ViewOfRisk
from app.services.currency import fx_rate_between

client = TestClient(app)
STATES = ["US-FL-WS", "US-GA-WS", "US-SC-WS", "US-NC-WS", "US-AL-WS"]


# ── tables and brute force ────────────────────────────────────────────────


def state_table(*, split: bool = True, trials: int = 3000, seed: int = 11, rate: float = 1.4) -> YeltTable:
    """Each event on 2 to 5 state rows (or the same events on one row each)."""
    rng = np.random.default_rng(seed)
    rows = []
    event = 1000
    for trial in range(1, trials + 1):
        for _ in range(rng.poisson(rate)):
            event += 1
            day = int(rng.integers(160, 320))
            size = float(rng.pareto(1.6) * 12.0 + 3.0)
            n = int(rng.integers(2, 6))
            picked = rng.permutation(5)[:n]
            share = rng.gamma(1.2, 1.0, size=n)
            share = share / share.sum()
            if split:
                rows += [(trial, day, event, int(s), size * float(w)) for s, w in zip(picked, share)]
            else:
                rows.append((trial, day, event, 0, size))
    return make_table(rows, trials)


def make_table(rows, trials: int, keys=STATES) -> YeltTable:
    rows = sorted(rows, key=lambda r: (r[0], r[1], r[2]))
    return YeltTable(
        sim_set_id=f"sim-m2-{uuid.uuid4().hex[:8]}",
        name="m2 state table",
        event_catalog_id="M2",
        num_trials=trials,
        currency="USD",
        trial_ids=np.array([r[0] for r in rows], dtype=np.uint32),
        event_ids=np.array([r[2] for r in rows], dtype=np.uint64),
        day_of_year=np.array([r[1] for r in rows], dtype=np.uint16),
        rp_ids=np.array([r[3] for r in rows], dtype=np.int32),
        losses=np.array([r[4] for r in rows], dtype=np.float64),
        content_hash=uuid.uuid4().hex,
        region_peril_keys=list(keys),
    )


def occurrences(table: YeltTable, losses=None, keys=None) -> dict[tuple[int, int, int], float]:
    wanted = None if keys is None else {table.region_peril_keys.index(k) for k in keys}
    values = table.losses if losses is None else losses
    out: dict[tuple[int, int, int], float] = defaultdict(float)
    for t, e, d, rp, loss in zip(
        table.trial_ids.tolist(), table.event_ids.tolist(), table.day_of_year.tolist(),
        table.rp_ids.tolist(), np.asarray(values).tolist(),
    ):
        if wanted is None or rp in wanted:
            out[(t, e, d)] += loss
    return out


def brute_layer_el(occ: dict, trials: int, attachment: float, limit: float, reinstatements: float | None) -> float:
    year: dict[int, float] = defaultdict(float)
    for (t, _e, _d), total in occ.items():
        year[t] += min(max(total - attachment, 0.0), limit)
    cap = float("inf") if reinstatements is None else limit * (1.0 + reinstatements)
    return sum(min(v, cap) for v in year.values()) / trials


def brute_oep(occ: dict, trials: int) -> list[float]:
    worst = [0.0] * trials
    for (t, _e, _d), total in occ.items():
        worst[t - 1] = max(worst[t - 1], total)
    return sorted(worst)


def at_rp(ordered: list[float], rp: float) -> float:
    n = len(ordered)
    return ordered[n - max(1, min(n, int(round(n / rp))))]


def one_read(table: YeltTable, points, keys=None) -> np.ndarray:
    """The shared size rule by hand: one factor per occurrence, read at its untouched total."""
    size = occurrences(table)
    xs, ys = [p.loss_threshold for p in points], [p.factor for p in points]
    wanted = set(range(len(table.region_peril_keys))) if keys is None else {table.region_peril_keys.index(k) for k in keys}
    out = []
    for t, e, d, rp, loss in zip(
        table.trial_ids.tolist(), table.event_ids.tolist(), table.day_of_year.tolist(),
        table.rp_ids.tolist(), table.losses.tolist(),
    ):
        out.append(loss * float(np.interp(size[(t, e, d)], xs, ys)) if rp in wanted else loss)
    return np.array(out)


def tower(occ: dict, trials: int, lifts) -> list[yr.LayerElTarget]:
    curve = brute_oep(occ, trials)
    a = [at_rp(curve, 4), at_rp(curve, 15), at_rp(curve, 60)]
    limits = [a[1] - a[0], a[2] - a[1], a[2]]
    return [
        yr.LayerElTarget(
            attachment=a[i], limit=limits[i], reinstatements=1.0,
            target_el=lifts[i] * brute_layer_el(occ, trials, a[i], limits[i], 1.0),
        )
        for i in range(3)
    ]


def priced(table: YeltTable, rules, vendor: str | None = None) -> np.ndarray:
    return apply_deal_view(
        table, UpliftSet(uplift_set_id="u", name="u", rules=list(rules)), ViewOfRisk.ADJUSTED, model_vendor=vendor
    )


def calibrated_rules(fit, keys, existing=(), mode="LAYER_EL"):
    return yr.uplift_rules_for_calibration(
        list(existing), list(keys), fit.curve_points, reset=False, calibration_source="PARETO",
        calibration_mode=mode, frequency_factor=fit.frequency_factor,
    )


# ── calibration: the fit ──────────────────────────────────────────────────


@pytest.mark.parametrize("split", [True, False])
def test_layer_fit_meets_every_layer_when_the_curve_is_read_once_per_occurrence(split):
    table = state_table(split=split)
    layers = tower(occurrences(table), table.num_trials, [1.15, 1.4, 1.8])
    fit = yr.calibrate_uplift_curve(
        table, "WS", [], 100.0, region_peril_keys=STATES, calibration_mode="LAYER_EL", layers=layers
    )
    got = occurrences(table, one_read(table, fit.curve_points))
    for layer in layers:
        el = brute_layer_el(got, table.num_trials, layer.attachment, layer.limit, 1.0)
        assert el == pytest.approx(layer.target_el, rel=1e-3)


def test_a_part_of_an_event_prices_at_its_target_and_the_preview_is_the_price():
    """One state of a multi-state event: the curve is read at the whole event's size."""
    table = state_table()
    scope = ["US-FL-WS"]
    layers = tower(occurrences(table, keys=scope), table.num_trials, [1.3, 1.5, 1.2])
    fit = yr.calibrate_uplift_curve(
        table, "WS", [], 100.0, region_peril_keys=scope, calibration_mode="LAYER_EL", layers=layers
    )
    adjusted = priced(table, calibrated_rules(fit, scope))
    np.testing.assert_allclose(adjusted, one_read(table, fit.curve_points, scope), rtol=1e-12)
    occ = occurrences(table, adjusted, scope)
    for layer, row in zip(layers, fit.layer_preview):
        el = brute_layer_el(occ, table.num_trials, layer.attachment, layer.limit, 1.0)
        assert el == pytest.approx(layer.target_el, rel=1e-3)
        assert row.proposed_el == pytest.approx(el, abs=1e-6)
    assert fit.proposed_adjusted_aal == pytest.approx(sum(occ.values()) / table.num_trials, abs=1e-4)


def test_oep_fit_on_a_part_of_an_event_prices_at_its_targets():
    table = state_table()
    scope = ["US-FL-WS", ]
    curve = brute_oep(occurrences(table, keys=scope), table.num_trials)
    targets = [yr.OepTargetPoint(return_period=rp, target_loss=lift * at_rp(curve, rp)) for rp, lift in ((10, 1.1), (50, 1.3), (250, 1.5))]
    fit = yr.calibrate_uplift_curve(table, "WS", targets, 100.0, region_peril_keys=scope)
    after = brute_oep(occurrences(table, priced(table, calibrated_rules(fit, scope, mode="OEP")), scope), table.num_trials)
    preview = {row.return_period: row for row in fit.ep_preview}
    for target in targets:
        rp = int(target.return_period)
        assert at_rp(after, rp) == pytest.approx(target.target_loss, rel=2e-3)
        assert preview[rp].proposed_adjusted_oep == pytest.approx(at_rp(after, rp), abs=1e-3)


def test_the_fit_allows_for_the_rules_that_stay_on_the_deal():
    """A house growth factor on ALL and a flat Georgia rule stay. The layer still hits its target."""
    table = state_table()
    scope = ["US-FL-WS"]
    house = [
        UpliftRule(region_peril_key="ALL", growth_factor=1.2, flat_severity_factor=1.2),
        UpliftRule(region_peril_key="US-GA-WS", growth_factor=1.5, flat_severity_factor=1.5),
        UpliftRule(region_peril_key="US-FL-WS", growth_factor=3.0, flat_severity_factor=3.0),
    ]
    layers = tower(occurrences(table, keys=scope), table.num_trials, [1.3, 1.5, 1.2])
    fit = yr.calibrate_uplift_curve(
        table, "WS", [], 100.0, current_rules=house, region_peril_keys=scope, calibration_mode="LAYER_EL", layers=layers
    )
    occ = occurrences(table, priced(table, calibrated_rules(fit, scope, house)), scope)
    for layer in layers:
        assert brute_layer_el(occ, table.num_trials, layer.attachment, layer.limit, 1.0) == pytest.approx(
            layer.target_el, rel=1e-3
        )
    # "Current" is what the deal prices at today: Florida at 1.2 x 3.0.
    before = sum(occurrences(table, keys=scope).values()) / table.num_trials
    assert fit.current_adjusted_aal == pytest.approx(3.6 * before, rel=1e-4)


def test_a_target_out_of_reach_ends_at_the_limit_and_shows_its_miss():
    table = state_table()
    layers = tower(occurrences(table), table.num_trials, [1.1, 1.2, 1.2])
    layers[2] = layers[2].model_copy(update={"target_el": 2.5 * layers[2].limit})
    fit = yr.calibrate_uplift_curve(
        table, "WS", [], 100.0, region_peril_keys=STATES, calibration_mode="LAYER_EL", layers=layers
    )
    assert all(0.2 <= p.factor <= 5.0 for p in fit.curve_points)
    assert fit.curve_points[-1].factor == pytest.approx(5.0)
    low = layers[0]
    got = brute_layer_el(occurrences(table, one_read(table, fit.curve_points)), table.num_trials, low.attachment, low.limit, 1.0)
    assert got == pytest.approx(low.target_el, rel=1e-3), "a layer that can be met still is"
    assert fit.layer_preview[2].proposed_el < 0.9 * layers[2].target_el, "the miss is shown, not hidden"


def test_preview_is_the_priced_view_with_one_rule_per_state():
    """Preview equals priced whatever the kernel does with several curve rules."""
    table = state_table()
    layers = tower(occurrences(table), table.num_trials, [1.15, 1.4, 1.8])
    fit = yr.calibrate_uplift_curve(
        table, "WS", [], 100.0, region_peril_keys=STATES, calibration_mode="LAYER_EL", layers=layers
    )
    occ = occurrences(table, priced(table, calibrated_rules(fit, STATES)))
    for layer, row in zip(layers, fit.layer_preview):
        assert row.proposed_el == pytest.approx(
            brute_layer_el(occ, table.num_trials, layer.attachment, layer.limit, 1.0), abs=1e-6
        )
    after = brute_oep(occ, table.num_trials)
    for row in fit.ep_preview:
        assert row.proposed_adjusted_oep == pytest.approx(at_rp(after, row.return_period), abs=1e-3)


def test_one_rule_per_state_prices_at_the_target_needs_merged_kernel():
    """Needs the kernel where keyed curve rules of one set all read the same occurrence size."""
    table = state_table()
    layers = tower(occurrences(table), table.num_trials, [1.15, 1.4, 1.8])
    fit = yr.calibrate_uplift_curve(
        table, "WS", [], 100.0, region_peril_keys=STATES, calibration_mode="LAYER_EL", layers=layers
    )
    occ = occurrences(table, priced(table, calibrated_rules(fit, STATES)))
    for layer in layers:
        assert brute_layer_el(occ, table.num_trials, layer.attachment, layer.limit, 1.0) == pytest.approx(
            layer.target_el, rel=1e-3
        )


@pytest.mark.parametrize("split", [True, False])
def test_frequency_factor_counts_occurrences_not_rows(split):
    table = state_table(split=split)
    occ = occurrences(table)
    rate = len(occ) / table.num_trials
    layer = tower(occ, table.num_trials, [1.1, 1.0, 1.0])[:1]
    kwargs = dict(
        region_peril_keys=STATES, calibration_mode="LAYER_EL", layers=layer, threshold_m=2.0 * layer[0].attachment
    )
    same = yr.calibrate_uplift_curve(table, "WS", [], 100.0, annual_frequency_lambda=rate, **kwargs)
    assert same.frequency_factor is None
    half = yr.calibrate_uplift_curve(table, "WS", [], 100.0, annual_frequency_lambda=0.5 * rate, **kwargs)
    assert half.frequency_factor == pytest.approx(0.5, abs=1e-4)
    left = sum(1 for v in occurrences(table, priced(table, calibrated_rules(half, STATES))).values() if v > 0)
    assert 0.45 < left / len(occ) < 0.55


# ── calibration: the real routes, three currencies ────────────────────────


def _register(table: YeltTable) -> str:
    return SIM_STORE.register_derived(table, LINEAGE, breadcrumb=[], parameters={}).sim_set_id


def _deal(sim_set_id: str, currency: str, attachment: float, limit: float, scope: list[str]) -> str:
    k = fx_rate_between("USD", currency)
    tag = uuid.uuid4().hex[:6]
    graph = {
        "graphId": f"g-{tag}",
        "name": "m2",
        "nodes": [
            {"nodeId": "src", "nodeType": "LOSS_SOURCE", "label": "src", "params": {"simSetId": sim_set_id}, "position": {"x": 0, "y": 0}},
            {"nodeId": "flt", "nodeType": "REGION_PERIL_FILTER", "label": "flt", "params": {"regionPerils": scope}, "position": {"x": 1, "y": 0}},
            {"nodeId": f"xl-{tag}", "nodeType": "OCC_XL", "label": "xl", "params": {
                "occLimit": limit * k, "occAttachment": attachment * k, "placedShare": 1.0,
                "depositPremium": 5.0 * k, "reinstatements": 1, "ripRate": 1.0}, "position": {"x": 2, "y": 0}},
        ],
        "edges": [
            {"edgeId": "e1", "source": "src", "target": "flt", "sign": 1, "weight": 1.0},
            {"edgeId": "e2", "source": "flt", "target": f"xl-{tag}", "sign": 1, "weight": 1.0},
        ],
    }
    res = client.post("/api/contracts", json={
        "cedentName": f"M2 {tag}", "programmeName": f"m2 {currency} {tag}", "treatyYear": 2027, "renewalPeriod": "J27",
        "office": "BDA", "underwriter": "U", "broker": "B", "status": "QUOTED", "direction": "ASSUMED",
        "structure": "OCC_XL", "currency": currency, "limit": limit * k, "attachment": attachment * k,
        "depositPremium": 5.0 * k, "writtenLine": 1.0, "signedLine": 1.0, "brokeragePct": 0.1,
        "collateralRequired": 0.0, "simSetId": sim_set_id, "regionPerils": scope, "perils": ["WS"], "graph": graph,
    })
    assert res.status_code == 200, res.text
    SAVED.append(res.json()["programmeId"])
    return SAVED[-1]


SAVED: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    """Later test files read the whole book, so the deals saved here must not stay in it."""
    yield
    for pid in SAVED:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text
    SAVED.clear()


def _layer_el(programme_id: str, view: str) -> float:
    res = client.post(f"/api/programmes/{programme_id}/evaluate")
    assert res.status_code == 200, res.text
    return next(row for row in res.json()["views"][view] if row["nodeId"].startswith("xl-"))["el"]


@pytest.fixture(scope="module")
def stored_table():
    table = state_table(trials=2000, seed=5)
    return table, _register(table)


@pytest.mark.parametrize("currency", ["USD", "GBP", "JPY"])
def test_route_prices_the_saved_uplift_at_the_target_in_the_deals_currency(stored_table, currency):
    table, sim_set_id = stored_table
    scope = ["US-FL-WS"]
    occ = occurrences(table, keys=scope)
    layer = tower(occ, table.num_trials, [1.6, 1.0, 1.0])[0]
    k = fx_rate_between("USD", currency)
    pid = _deal(sim_set_id, currency, layer.attachment, layer.limit, scope)
    # The set-up first: the unadjusted price is the brute-force one.
    base = brute_layer_el(occ, table.num_trials, layer.attachment, layer.limit, 1.0)
    assert _layer_el(pid, "UNADJUSTED") / k == pytest.approx(base, rel=1e-3)

    def calibrate(**extra):
        res = client.post(f"/api/programmes/{pid}/calibrate-uplift", json={
            "programmeId": pid, "peril": "WS", "blendWeightPct": 100, "applyToUpliftSet": True,
            "calibrationSource": "PARETO", **extra,
        })
        assert res.status_code == 200, res.text
        return res.json()

    body = calibrate(calibrationMode="LAYER_EL", layers=[{
        "attachment": layer.attachment * k, "limit": layer.limit * k, "reinstatements": 1, "targetEl": layer.target_el * k,
    }])
    assert _layer_el(pid, "ADJUSTED") / k == pytest.approx(layer.target_el, rel=1e-3)
    assert body["layerPreview"][0]["proposedEl"] / k == pytest.approx(layer.target_el, rel=1e-3)
    assert body["unadjustedAal"] / k == pytest.approx(sum(occ.values()) / table.num_trials, rel=1e-4)
    assert (body["currency"], body["curveCurrency"]) == (currency, "USD")
    # The rule is stored in the table's currency.
    saved = CONTRACT_STORE.get_contract(pid).uplift_set.rules
    assert [r.region_peril_key for r in saved] == scope
    in_usd = yr.calibrate_uplift_curve(
        table, "WS", [], 100.0, region_peril_keys=scope, calibration_mode="LAYER_EL", layers=[layer]
    )
    assert saved[0].curve_points[0].loss_threshold == pytest.approx(in_usd.curve_points[0].loss_threshold, abs=1e-2)
    assert saved[0].curve_points[0].factor == pytest.approx(in_usd.curve_points[0].factor, abs=2e-4)

    curve = brute_oep(occ, table.num_trials)
    wanted = 1.25 * at_rp(curve, 50)
    body = calibrate(calibrationMode="OEP", targetRpCurve=[{"returnPeriod": 50, "targetLoss": wanted * k}])
    row = next(r for r in body["epPreview"] if r["returnPeriod"] == 50)
    assert row["proposedAdjustedOep"] / k == pytest.approx(wanted, rel=2e-3)
    saved = CONTRACT_STORE.get_contract(pid).uplift_set.rules
    after = brute_oep(occurrences(table, priced(table, saved), scope), table.num_trials)
    assert at_rp(after, 50) == pytest.approx(wanted, rel=2e-3)


def test_route_names_a_layer_it_could_not_meet_and_a_manual_fit_uses_no_frequency(stored_table):
    table, sim_set_id = stored_table
    scope = ["US-FL-WS"]
    pid = _deal(sim_set_id, "GBP", 10.0, 10.0, scope)
    ask = {
        "programmeId": pid, "peril": "WS", "blendWeightPct": 100, "calibrationMode": "LAYER_EL",
        "annualFrequencyLambda": 0.05, "thresholdM": 50.0,
        "layers": [{"attachment": 8.0, "limit": 8.0, "reinstatements": 1, "targetEl": 15.9}],
    }
    manual = client.post(f"/api/programmes/{pid}/calibrate-uplift", json={**ask, "calibrationSource": "MANUAL"}).json()
    assert manual["frequencyFactor"] is None, "a manual rule stores no frequency, so its fit may not use one"
    assert "Target not met" in manual["note"] and "8 xs 8" in manual["note"]
    assert "USD" in manual["note"] and "GBP" in manual["note"]
    pareto = client.post(f"/api/programmes/{pid}/calibrate-uplift", json={**ask, "calibrationSource": "PARETO"}).json()
    assert pareto["frequencyFactor"] < 0.2


def test_a_rule_kept_for_the_priced_vendor_does_not_hide_the_calibrated_one(stored_table):
    """Florida has a rule for RMS, the vendor this deal is priced under. The new rule replaces it."""
    table, sim_set_id = stored_table
    scope = ["US-FL-WS"]
    occ = occurrences(table, keys=scope)
    layer = tower(occ, table.num_trials, [1.3, 1.0, 1.0])[0]
    pid = _deal(sim_set_id, "USD", layer.attachment, layer.limit, scope)
    CONTRACT_STORE.update_uplifts(pid, [
        UpliftRule(region_peril_key="US-FL-WS", model_vendor="RMS", growth_factor=2.0, flat_severity_factor=2.0),
        UpliftRule(region_peril_key="US-FL-WS", model_vendor="AIR", growth_factor=3.0, flat_severity_factor=3.0),
    ])
    res = client.post(f"/api/programmes/{pid}/calibrate-uplift", json={
        "programmeId": pid, "peril": "WS", "blendWeightPct": 100, "applyToUpliftSet": True,
        "calibrationMode": "LAYER_EL", "calibrationSource": "PARETO",
        "layers": [{"attachment": layer.attachment, "limit": layer.limit, "reinstatements": 1, "targetEl": layer.target_el}],
    })
    assert res.status_code == 200, res.text
    assert _layer_el(pid, "ADJUSTED") == pytest.approx(layer.target_el, rel=1e-3)
    flats = {r.model_vendor: r.flat_severity_factor for r in CONTRACT_STORE.get_contract(pid).uplift_set.rules}
    assert flats == {"RMS": 1.0, "AIR": 3.0}


def test_deal_reshape_reads_its_targets_in_the_deals_currency(stored_table):
    table, sim_set_id = stored_table
    occ = occurrences(table)
    wanted = 0.8 * at_rp(brute_oep(occ, table.num_trials), 50)
    for currency in ("USD", "JPY"):
        k = fx_rate_between("USD", currency)
        pid = _deal(sim_set_id, currency, 20.0, 20.0, list(STATES))
        res = client.post(f"/api/programmes/{pid}/reshape-yelt", json={
            "regionPerilKey": "ALL", "oepTargets": [{"returnPeriod": 50, "targetLoss": wanted * k}], "applyToProgramme": True,
        })
        assert res.status_code == 200, res.text
        body = res.json()
        new = occurrences(SIM_STORE.get_yelt(body["savedSimSetId"]))
        assert sum(1 for v in brute_oep(new, table.num_trials) if v > wanted) == table.num_trials // 50
        assert body["beforeAal"] / k == pytest.approx(sum(occ.values()) / table.num_trials, rel=1e-3)


# ── reshaper ──────────────────────────────────────────────────────────────


def _reshape(table: YeltTable, **kwargs):
    return yr.reshape_yelt_curve(table, yr.YeltReshapeRequest(sim_set_id=table.sim_set_id, **kwargs))


def _shapes(table: YeltTable) -> dict:
    rows: dict = defaultdict(list)
    for t, e, d, rp, loss in zip(
        table.trial_ids.tolist(), table.event_ids.tolist(), table.day_of_year.tolist(),
        table.rp_ids.tolist(), table.losses.tolist(),
    ):
        rows[(t, e, d)].append((rp, loss))
    return {key: tuple(sorted(value)) for key, value in rows.items()}


@pytest.mark.parametrize("lift", [0.8, 1.25])
@pytest.mark.parametrize("split", [True, False])
def test_oep_target_moves_whole_occurrences_and_hits_the_count(split, lift):
    table = state_table(split=split)
    n = table.num_trials
    before = brute_oep(occurrences(table), n)
    targets = [(100, lift * at_rp(before, 100)), (20, lift * at_rp(before, 20))]
    out, resp = _reshape(table, oep_targets=[yr.OepTargetPoint(return_period=rp, target_loss=x) for rp, x in targets])
    after = brute_oep(occurrences(out), n)
    for rp, x in targets:
        assert sum(1 for v in after if v > x) == n // rp
    # Every occurrence in the new table is a whole event of the old one.
    whole = {(key[1], shape) for key, shape in _shapes(table).items()}
    assert all((key[1], shape) in whole for key, shape in _shapes(out).items())
    # The note gives the number of years that moved.
    moved = abs(sum(1 for v in before if v > targets[0][1]) - n // 100)
    assert any(f" {moved:,} " in note for note in resp.notes if note.startswith("1-in-100yr"))


def test_oep_target_with_no_event_large_enough_says_so():
    table = make_table([(t, 200, 900 + t, 0, 10.0) for t in range(1, 11)], 100)
    _out, resp = _reshape(table, oep_targets=[yr.OepTargetPoint(return_period=10, target_loss=50.0)])
    assert any("target not reached" in note for note in resp.notes)


def test_aep_target_clones_whole_occurrences():
    table = state_table()
    totals: dict[int, float] = defaultdict(float)
    for (t, _e, _d), v in occurrences(table).items():
        totals[t] += v
    years = sorted([totals.get(t, 0.0) for t in range(1, table.num_trials + 1)])
    target = 1.3 * at_rp(years, 20)
    out, _resp = _reshape(table, aep_targets=[yr.OepTargetPoint(return_period=20, target_loss=target)])
    after: dict[int, float] = defaultdict(float)
    for (t, _e, _d), v in occurrences(out).items():
        after[t] += v
    assert sum(1 for v in after.values() if v > target) == table.num_trials // 20
    whole = {(key[1], shape) for key, shape in _shapes(table).items()}
    assert all((key[1], shape) in whole for key, shape in _shapes(out).items())


def test_an_event_on_the_same_day_every_year_is_cloned_fast_and_exactly():
    """Event 7 sits on day 1 of every year, so a clone of it has no free year to go to."""
    n = 20_000
    rng = np.random.default_rng(3)
    rows = [(t, 1, 7, 0, 5.0) for t in range(1, n + 1)]
    seen = {(t, 1, 7) for t in range(1, n + 1)}
    for t, e, d in zip(rng.integers(1, n + 1, 10 * n).tolist(), rng.integers(1000, 5_000_000, 10 * n).tolist(), rng.integers(1, 366, 10 * n).tolist()):
        if (t, d, e) not in seen:
            seen.add((t, d, e))
            rows.append((t, d, e, 0, 3.0))
    table = make_table(rows, n)
    started = time.process_time()
    out, _resp = _reshape(table, frequency_factor=2.0)
    used = time.process_time() - started
    assert len(occurrences(out)) == 2 * len(rows)
    assert len(out.losses) == 2 * len(rows)
    assert used < 1.5, f"took {used:.2f}s of CPU (2.4 s or more before the fix)"


@pytest.mark.parametrize("key", ["US-ZZ-WS", "GULF-WS", "EQ"])
def test_a_reshape_of_a_key_the_table_does_not_have_is_refused(stored_table, key):
    _table, sim_set_id = stored_table
    n_before = len(SIM_STORE.list_sim_sets())
    res = client.post("/api/sim-sets/reshape", json={
        "simSetId": sim_set_id, "regionPerilKey": key, "severityFactor": 2.0, "saveAsName": "nothing moved",
    })
    assert res.status_code == 422, res.text
    assert key in res.json()["detail"] and "US-FL-WS" in res.json()["detail"]
    pid = _deal(sim_set_id, "USD", 20.0, 20.0, list(STATES))
    res = client.post(f"/api/programmes/{pid}/reshape-yelt", json={
        "regionPerilKey": key, "severityFactor": 2.0, "applyToProgramme": True,
    })
    assert res.status_code == 422, res.text
    assert len(SIM_STORE.list_sim_sets()) == n_before
    assert CONTRACT_STORE.get_contract(pid).sim_set_id == sim_set_id


def test_a_client_region_reshapes_the_states_the_firm_map_gives_it(monkeypatch):
    from app.services import region_taxonomy as rt

    tax = rt.RegionTaxonomyConfig(
        active=True, regions=[rt.RegionDefinition(region_code="GULF", label="Gulf", areas=["US-FL", "US-AL"])]
    )
    monkeypatch.setattr(rt, "load_region_taxonomy", lambda *a, **k: tax)
    table = state_table(trials=300)
    gulf = ["US-FL-WS", "US-AL-WS"]
    total = float(table.losses.sum())
    moved = sum(occurrences(table, keys=gulf).values())
    for key in ("GULF-WS", "GULF"):
        out, _resp = _reshape(table, region_peril_key=key, severity_factor=2.0)
        assert float(out.losses.sum()) == pytest.approx(total + moved, rel=1e-12)
