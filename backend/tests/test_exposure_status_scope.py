"""All on an exposure screen means active deals, not expired, declined, or NTU."""

from app.exposure.status_scope import resolve_exposure_statuses


def test_all_means_active_deals_and_an_explicit_status_is_kept():
    active, scope = resolve_exposure_statuses("ALL")
    assert scope == "active"
    assert "EXPIRED" not in active
    assert "DECLINED" not in active
    assert "NTU" not in active
    assert "BOUND" in active

    omitted, omitted_scope = resolve_exposure_statuses(None)
    assert omitted_scope == "active"
    assert omitted == active

    blank, blank_scope = resolve_exposure_statuses(["ALL"])
    assert blank_scope == "active"
    assert blank == active

    expired, selected = resolve_exposure_statuses("EXPIRED")
    assert selected == "selected"
    assert expired == {"EXPIRED"}

    mixed, mixed_scope = resolve_exposure_statuses(["BOUND", "NTU"])
    assert mixed_scope == "selected"
    assert mixed == {"BOUND", "NTU"}
