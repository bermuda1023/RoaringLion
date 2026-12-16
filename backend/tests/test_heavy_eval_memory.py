"""Single-flight heavy evaluations, the YELT cache cap, and Pareto scratch buffers."""

from __future__ import annotations

import threading

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.sim_generator import blank_yelt
from app.engine.yelt_reshaper import LayerElTarget
from app.main import app
from app.services.heavy_eval import heavy_eval
from app.services.sim_sets import SimSetStore, _YELT_CACHE_MAX

client = TestClient(app)


def test_heavy_eval_runs_one_walk_at_a_time_and_trims(monkeypatch):
    order: list[str] = []
    monkeypatch.setattr("app.services.heavy_eval._trim_memory", lambda: order.append("trim"))
    started = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with heavy_eval():
            order.append("first")
            started.set()
            assert release.wait(2)

    first = threading.Thread(target=hold)
    first.start()
    assert started.wait(2)

    def follow() -> None:
        with heavy_eval():
            order.append("second")

    second = threading.Thread(target=follow)
    second.start()
    second.join(0.05)
    assert second.is_alive()
    release.set()
    first.join(2)
    second.join(2)
    assert order == ["first", "trim", "second", "trim"]


def test_heavy_eval_trims_and_unlocks_when_the_walk_fails(monkeypatch):
    trimmed: list[str] = []
    monkeypatch.setattr("app.services.heavy_eval._trim_memory", lambda: trimmed.append("trim"))
    with pytest.raises(RuntimeError, match="boom"):
        with heavy_eval():
            raise RuntimeError("boom")
    assert trimmed == ["trim"]
    with heavy_eval():
        trimmed.append("next")
    assert trimmed == ["trim", "next", "trim"]


def test_missing_programme_still_trims_the_heavy_routes(monkeypatch):
    trimmed: list[str] = []
    monkeypatch.setattr("app.services.heavy_eval._trim_memory", lambda: trimmed.append("trim"))
    assert client.post("/api/programmes/missing-prog/evaluate").status_code == 404
    assert client.get("/api/programmes/missing-prog/deal-analytics").status_code == 404
    assert client.get("/api/programmes/missing-prog/layer-peril-el").status_code == 404
    assert client.post(
        "/api/programmes/missing-prog/calibrate-uplift",
        json={"programmeId": "missing-prog", "peril": "WS"},
    ).status_code == 404
    assert trimmed == ["trim", "trim", "trim", "trim"]


def test_sim_set_cache_drops_the_least_recently_used_table():
    store = SimSetStore()
    tables = [blank_yelt(num_trials=4, sim_set_id=f"sim-{index}") for index in range(_YELT_CACHE_MAX + 2)]
    for table in tables:
        store.remember_yelt(table)
    assert len(store._cache) == _YELT_CACHE_MAX
    assert "sim-0" not in store._cache
    assert "sim-1" not in store._cache
    assert tables[-1].sim_set_id in store._cache

    store.remember_yelt(tables[2])
    store.remember_yelt(blank_yelt(num_trials=4, sim_set_id="sim-new"))
    assert tables[2].sim_set_id in store._cache
    assert "sim-3" not in store._cache
    assert "sim-new" in store._cache

    touched = store.get_yelt(tables[4].sim_set_id)
    assert touched is tables[4]
    store.remember_yelt(blank_yelt(num_trials=4, sim_set_id="sim-newer"))
    assert tables[4].sim_set_id in store._cache


def test_layer_el_bisection_reuses_one_event_buffer(monkeypatch):
    from app.engine import yelt_reshaper

    seen: list[np.ndarray | None] = []
    real = yelt_reshaper._occurrence_layer_el

    def wrapped(*args, **kwargs):
        seen.append(kwargs.get("raw"))
        return real(*args, **kwargs)

    monkeypatch.setattr(yelt_reshaper, "_occurrence_layer_el", wrapped)
    losses = np.linspace(5.0, 80.0, 48)
    trial_ids = np.array([(index % 8) + 1 for index in range(48)], dtype=np.uint32)
    event_ids = np.arange(1, 49, dtype=np.uint64)
    yelt_reshaper._fit_layer_el_curve(
        losses,
        trial_ids,
        event_ids,
        8,
        [LayerElTarget(attachment=10, limit=20, target_el=2.0)],
        1.0,
        None,
        None,
    )
    assert len(seen) > 2
    assert seen[0] is not None
    assert all(buffer is seen[0] for buffer in seen)
