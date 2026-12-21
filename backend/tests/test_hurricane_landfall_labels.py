"""US hurricane landfall labels use state geometry and landfall wind, not bounding boxes."""

from __future__ import annotations

from pathlib import Path

from app.exposure.hurdat2 import (
    affected_states_for_track,
    parse_hurdat2,
    preset_id_for_landfall,
    state_for_point,
)
from app.exposure.state_geo import jurisdiction_for_landfall_record, state_containing

FIXTURE = Path(__file__).parent / "fixtures" / "hurdat2_landfall_tracks.txt"


def _storms():
    return {s.storm_id: s for s in parse_hurdat2(FIXTURE.read_text())}


def test_sandy_new_jersey_landfall_record_maps_to_the_state():
    # HURDAT2 marks Sandy's post-tropical landfall as L at 39.4N 74.4W, 70 kt.
    assert jurisdiction_for_landfall_record(39.4, -74.4) == "NJ"


def test_gulf_point_inside_old_florida_box_is_not_florida():
    # Rafael's strongest point inside the old FL bounding box.
    assert state_for_point(24.4, -87.6) is None
    assert state_containing(24.4, -87.6) is None


def test_andrew_and_ian_use_landfall_record_wind_and_keep_later_states():
    storms = _storms()
    andrew = storms["AL041992"]
    assert andrew.landfall_status == "landfall"
    assert andrew.landfall_state == "FL"
    assert andrew.landfall_category == 5  # L wind 145 kt, not a later Gulf peak
    andrew_states = affected_states_for_track(andrew.track, landfall_state=andrew.landfall_state)
    assert "FL" in andrew_states and "LA" in andrew_states

    ian = storms["AL092022"]
    assert ian.landfall_status == "landfall"
    assert ian.landfall_state == "FL"
    assert ian.landfall_category == 4  # strongest US L is 130 kt at Cayo Costa, not the 110 kt Keys L
    ian_states = affected_states_for_track(ian.track, landfall_state=ian.landfall_state)
    assert "FL" in ian_states and "SC" in ian_states
    assert preset_id_for_landfall(ian.landfall_state) == "preset-ian-2022"


def test_rafael_cuba_landfall_is_not_a_florida_landfall():
    rafael = _storms()["AL182024"]
    assert jurisdiction_for_landfall_record(22.7, -82.7) is None
    assert rafael.landfall_status == "none"
    assert rafael.landfall_state is None
    assert rafael.landfall_category == -2
    assert preset_id_for_landfall(rafael.landfall_state) == ""


def test_eloise_and_allen_landfalls_without_relying_on_a_missing_label_guess():
    storms = _storms()
    eloise = storms["AL131975"]
    assert eloise.landfall_status == "landfall"
    assert eloise.landfall_state == "FL"
    assert eloise.landfall_category == 3  # Sep 2026 HURDAT L, 110 kt

    allen = storms["AL041980"]
    assert allen.landfall_status == "landfall"
    assert allen.landfall_state == "TX"
    assert allen.landfall_category == 3
    assert allen.peak_wind_kt > 130  # category is landfall wind, not the Caribbean peak


def test_flagged_offshore_storms_are_not_given_a_us_landfall():
    storms = _storms()
    for storm_id in ("AL112009", "AL162005", "AL081963", "AL041953"):
        storm = storms[storm_id]
        assert storm.landfall_status == "none", storm_id
        assert storm.landfall_state is None
        assert preset_id_for_landfall(storm.landfall_state) == ""

    # Ida still crossed the Alabama coast after becoming extratropical, and Ophelia
    # put hurricane winds on the North Carolina coast. Those states stay affected.
    ida_states = affected_states_for_track(storms["AL112009"].track)
    assert "AL" in ida_states
    ophelia_states = affected_states_for_track(storms["AL162005"].track)
    assert "NC" in ophelia_states


def test_marilyn_is_a_virgin_islands_landfall_not_puerto_rico():
    marilyn = _storms()["AL151995"]
    assert marilyn.landfall_status == "landfall"
    assert marilyn.landfall_state == "VI"
    assert marilyn.landfall_category == 2
    states = affected_states_for_track(marilyn.track, landfall_state=marilyn.landfall_state)
    assert "VI" in states
    assert "PR" in states


def test_frederic_landfall_category_uses_coast_crossing_wind():
    frederic = _storms()["AL111979"]
    assert frederic.landfall_status == "landfall"
    assert frederic.landfall_state == "AL"
    # 00Z fix is 115 kt and still offshore; interpolated coast wind is 105 kt, category 3.
    assert frederic.landfall_category == 3


def test_marco_shallow_louisiana_clip_is_not_a_landfall():
    marco = _storms()["AL142020"]
    assert marco.landfall_status == "none"
    assert marco.landfall_state is None
