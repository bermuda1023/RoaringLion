"""Region-peril EL shares from a layer event stream already in memory."""

import numpy as np

from app.engine.experience_blend import region_peril_contributions


def test_splits_layer_el_across_region_perils():
    events = np.array([2.0, 0.0, 6.0, 4.0])
    rp_ids = np.array([0, 1, 0, 4])  # US-FL-WS, US-TX-WS (zero), US-FL-WS, JP-KANTO-EQ
    rows = region_peril_contributions(events, rp_ids, num_trials=2)
    # Means: FL (2+6)/2 = 4, JP 4/2 = 2. Shares 4/6 and 2/6.
    assert rows == [
        ("US-FL-WS", 4.0, 0.6667),
        ("JP-KANTO-EQ", 2.0, 0.3333),
    ]


def test_single_contributor_is_returned_without_a_dummy_split():
    events = np.array([3.0, 0.0])
    rp_ids = np.array([0, 2])
    assert region_peril_contributions(events, rp_ids, num_trials=1) == [("US-FL-WS", 3.0, 1.0)]


def test_unknown_ids_and_misaligned_streams_add_nothing():
    events = np.array([5.0, 1.0])
    assert region_peril_contributions(events, np.array([99, -1]), num_trials=1) == []
    assert region_peril_contributions(events, np.array([0]), num_trials=1) == []
    assert region_peril_contributions(None, np.array([0]), num_trials=1) == []
