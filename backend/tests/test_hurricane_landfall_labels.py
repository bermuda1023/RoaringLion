"""US hurricane landfall labels use state geometry and landfall wind, not bounding boxes."""

from __future__ import annotations

from pathlib import Path

from app.exposure.hurdat2 import (
    HurdatStorm,
    affected_states_for_track,
    generate_parametric_wind_field,
    landfall_phrase,
    parse_hurdat2,
    preset_id_for_landfall,
    region_perils_for_states,
    state_for_point,
    stress_event_title,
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
    assert [(lf.state, lf.category) for lf in andrew.landfalls] == [("FL", 5), ("LA", 3)]
    assert landfall_phrase(andrew.landfalls, status="landfall") == "Cat 5 FL · also Cat 3 LA"
    andrew_states = affected_states_for_track(
        andrew.track,
        landfall_state=andrew.landfall_state,
        landfall_states=tuple(lf.state for lf in andrew.landfalls),
    )
    assert "FL" in andrew_states and "LA" in andrew_states

    ian = storms["AL092022"]
    assert ian.landfall_status == "landfall"
    assert ian.landfall_state == "FL"
    assert ian.landfall_category == 4  # strongest US L is 130 kt at Cayo Costa, not the 110 kt Keys L
    assert [(lf.state, lf.category) for lf in ian.landfalls] == [("FL", 3), ("FL", 4), ("SC", 1)]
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


def test_multiple_us_landfalls_are_all_listed_and_the_headline_prefers_the_mainland():
    storms = _storms()
    hugo = storms["AL111989"]
    assert [(lf.state, lf.category, lf.wind_kt) for lf in hugo.landfalls] == [
        ("VI", 4, 120),
        ("PR", 3, 110),
        ("SC", 4, 120),
    ]
    assert hugo.landfall_state == "SC"
    assert hugo.landfall_category == 4
    assert landfall_phrase(hugo.landfalls, status="landfall") == "Cat 4 SC · also Cat 4 VI, Cat 3 PR"
    assert preset_id_for_landfall(hugo.landfall_state) == "preset-ne-cat3"
    states = affected_states_for_track(
        hugo.track,
        landfall_states=tuple(lf.state for lf in hugo.landfalls),
    )
    assert {"SC", "VI", "PR"} <= set(states)
    perils = region_perils_for_states(states)
    assert "US-SE-WS" in perils and "US-FL-WS" in perils

    katrina = storms["AL122005"]
    assert [(lf.state, lf.category) for lf in katrina.landfalls] == [("FL", 1), ("LA", 3)]
    assert katrina.landfall_state == "LA"
    assert landfall_phrase(katrina.landfalls, status="landfall") == "Cat 3 LA · also Cat 1 FL"

    ida = storms["AL092021"]
    assert [(lf.state, lf.category) for lf in ida.landfalls] == [("LA", 4)]
    assert ida.landfall_state == "LA"
    assert landfall_phrase(ida.landfalls, status="landfall") == "Cat 4 LA"


def test_marco_shallow_louisiana_clip_is_not_a_landfall():
    marco = _storms()["AL142020"]
    assert marco.landfall_status == "none"
    assert marco.landfall_state is None


def test_stress_title_says_peak_or_unknown_and_does_not_store_that_as_a_landfall():
    carol = _storms()["AL041953"]
    assert carol.landfall_status == "none"
    assert carol.landfall_category == -2
    assert carol.landfalls == ()
    assert preset_id_for_landfall(carol.landfall_state) == ""
    assert stress_event_title(carol) == "Hurricane CAROL (1953) · Peak Cat 5, no US landfall"

    paloma = HurdatStorm(
        storm_id="AL172008",
        name="PALOMA",
        year=2008,
        track=(),
        landfall_category=-2,
        landfall_state=None,
        peak_wind_kt=125,
        landfall_status="none",
    )
    assert stress_event_title(paloma) == "Hurricane PALOMA (2008) · Peak Cat 4, no US landfall"
    assert paloma.landfall_category == -2

    for storm_id, name, year in (
        ("AL032015", "CLAUDETTE", 2015),
        ("AL162007", "NOEL", 2007),
        ("AL052001", "DEAN", 2001),
        ("AL021992", "UNNAMED", 1992),
        ("AL011987", "UNNAMED", 1987),
    ):
        storm = HurdatStorm(
            storm_id=storm_id,
            name=name,
            year=year,
            track=(),
            landfall_category=-2,
            landfall_state=None,
            peak_wind_kt=90,
            landfall_status="unknown",
        )
        title = stress_event_title(storm)
        assert title == f"Hurricane {name} ({year}) · landfall unknown"
        assert "Cat" not in title
        assert storm.landfall_category == -2

    offshore = generate_parametric_wind_field(
        name="OFFSHORE CAT 4",
        landfall_lat=28.0,
        landfall_lon=-55.0,
        heading_deg=300.0,
        peak_wind_kt=130,
    )
    assert offshore["landfallStatus"] != "landfall"
    assert offshore["landfallCategory"] == -2
    assert offshore["peakWindKt"] >= 113
    assert offshore["landfallState"] == ""
    assert offshore["presetId"] == ""
