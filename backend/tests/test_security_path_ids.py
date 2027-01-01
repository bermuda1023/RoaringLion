"""Security: ids that become file names, folder names or outbound URL paths are checked first.

Covers the event-rate catalogue id (path traversal), the EDM location folders
(two names sharing one folder), and the live-weather storm id (text sent to NOAA).
Each test shows the attack is refused and the normal case still works.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.database import get_data_dir, get_session
from app.db.models import EventRateTableRecord
from app.exposure import edm_store
from app.routes_live_weather import create_live_weather_router
from app.services import event_rates
from app.services.safe_ids import assert_inside_root, is_safe_file_id, safe_file_id

RATE_CSV = b"event_id,rate,day\n1,0.01,200\n2,0.02,210\n"

# Catalogue ids that are in use in the seeded data, the UI default and the tests.
REAL_CATALOG_IDS = [
    "SYNTH_CAT_V1",
    "RMS_HI_WS_V1",
    "RMS24_US_EQ_TEST",
    "AIR_CA_EQ_V1",
    "RMS_RDM_CATALOG",
    "SUBMISSION_ELT_0123456789",
    "oep-retro",
    "catalog-synth",
    "t",
]

TRAVERSAL_IDS = [
    "../../victim/important_yelt",
    "../escaped",
    "..",
    ".",
    ".hidden",
    "a/b",
    "a\\b",
    "/sec-no-such-dir/rates",  # absolute path; the folder does not exist, so nothing can land there
    "C:\\temp\\x",
    "sub/../../x",
    "a b",
    "a\x00b",
    "a\nb",
    "caf\u00e9",
    "x" * 121,
]


def _rate_dir() -> Path:
    path = get_data_dir() / "event_rates"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _rate_files() -> set[str]:
    return {p.name for p in _rate_dir().iterdir()}


def _target_of(bad_id: str) -> Path:
    """Where the old code would have written this id's table."""
    return _rate_dir() / f"{bad_id.strip()}.parquet"


# ── Shared helper ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", REAL_CATALOG_IDS + ["AIR.v10.2", "A" * 120, "-leading-dash", "_x"])
def test_safe_file_id_keeps_real_ids_unchanged(value: str):
    assert safe_file_id(value, "catalogue id") == value
    assert is_safe_file_id(value)


@pytest.mark.parametrize("value", TRAVERSAL_IDS + ["", None, 5, b"abc"])
def test_safe_file_id_refuses_paths_and_odd_text(value):
    assert not is_safe_file_id(value)
    with pytest.raises(ValueError) as err:
        safe_file_id(value, "catalogue id")
    # Plain message, and it never echoes the hostile text back.
    assert "catalogue id" in str(err.value)
    assert "letters, digits" in str(err.value)


def test_safe_file_id_length_limit_can_be_lowered_but_not_raised():
    assert safe_file_id("x" * 80, "id", max_len=80) == "x" * 80
    with pytest.raises(ValueError):
        safe_file_id("x" * 81, "id", max_len=80)
    with pytest.raises(ValueError):
        safe_file_id("x" * 121, "id", max_len=500)


def test_assert_inside_root_refuses_dotdot_and_symlinks(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.parquet"
    outside.write_bytes(b"secret")

    assert assert_inside_root(root / "ok.parquet", root) == (root / "ok.parquet").resolve()
    assert assert_inside_root(root / "sub" / ".." / "ok.parquet", root) == (root / "ok.parquet").resolve()

    with pytest.raises(ValueError):
        assert_inside_root(root / ".." / "outside.parquet", root)
    with pytest.raises(ValueError):
        assert_inside_root(outside, root)
    # A sibling folder whose name merely starts with the root name is still outside.
    (tmp_path / "root_evil").mkdir()
    with pytest.raises(ValueError):
        assert_inside_root(tmp_path / "root_evil" / "x.parquet", root)

    link = root / "link.parquet"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        return
    with pytest.raises(ValueError):
        assert_inside_root(link, root)


# ── Event-rate tables (c-injection-1, m-sim-7) ─────────────────────────────────


@pytest.mark.parametrize("bad_id", TRAVERSAL_IDS)
def test_event_rate_upload_refuses_ids_that_are_not_plain_file_names(bad_id: str):
    before = _rate_files()
    assert not _target_of(bad_id).exists()
    with pytest.raises(ValueError):
        event_rates.store_event_rate_table(catalog_id=bad_id, raw_bytes=RATE_CSV, filename="rates.csv")
    with pytest.raises(ValueError):
        event_rates.store_event_rate_arrays(
            catalog_id=bad_id,
            event_ids=np.array([1, 2], dtype=np.uint64),
            rates=np.array([0.01, 0.02], dtype=np.float64),
        )
    assert not _target_of(bad_id).exists()
    assert _rate_files() == before
    with get_session() as db:
        # Compared here, not in the query: Postgres refuses a query that holds a NUL character.
        stored = {row[0] for row in db.query(EventRateTableRecord.catalog_id).all()}
    assert bad_id.strip() not in stored


def test_event_rate_upload_cannot_overwrite_a_file_outside_the_rate_folder(tmp_path: Path):
    data_dir = get_data_dir()
    # A stored loss set next to the rate folder, and a file somewhere else on disk.
    victim_rel = data_dir / "sim_sets" / "sec-victim-yelt.parquet"
    victim_rel.parent.mkdir(parents=True, exist_ok=True)
    victim_rel.write_bytes(b"ORIGINAL LOSS SET")
    victim_abs = tmp_path / "important.parquet"
    victim_abs.write_bytes(b"ORIGINAL FILE")

    attacks = [
        "../sim_sets/sec-victim-yelt",  # relative climb out of event_rates/
        str(victim_abs.with_suffix("")),  # absolute path
    ]
    try:
        for bad_id in attacks:
            with pytest.raises(ValueError):
                event_rates.store_event_rate_table(catalog_id=bad_id, raw_bytes=RATE_CSV, filename="rates.csv")
            with pytest.raises(ValueError):
                event_rates.store_event_rate_arrays(
                    catalog_id=bad_id,
                    event_ids=np.array([1], dtype=np.uint64),
                    rates=np.array([0.5], dtype=np.float64),
                )
        assert victim_rel.read_bytes() == b"ORIGINAL LOSS SET"
        assert victim_abs.read_bytes() == b"ORIGINAL FILE"
    finally:
        victim_rel.unlink(missing_ok=True)


@pytest.mark.parametrize("catalog_id", ["SEC_RMS_HI_WS_V1", "sec-oep.retro_1", "  SEC_PADDED_ID  "])
def test_event_rate_upload_and_read_still_work_for_real_ids(catalog_id: str):
    clean = catalog_id.strip()
    stored = event_rates.store_event_rate_table(
        catalog_id=catalog_id, raw_bytes=RATE_CSV, filename="rates.csv", vendor="RMS"
    )
    assert len(stored) == 2

    rate_dir = (get_data_dir() / "event_rates").resolve()
    expected = rate_dir / f"{clean}.parquet"
    assert expected.is_file()
    with get_session() as db:
        rec = db.get(EventRateTableRecord, clean)
        assert rec is not None
        assert Path(rec.parquet_path).resolve() == expected

    assert event_rates.load_event_rate_table(clean) == {1: (0.01, 200), 2: (0.02, 210)}

    # The RDM pull path stores arrays under the same id and replaces the table.
    count = event_rates.store_event_rate_arrays(
        catalog_id=catalog_id,
        event_ids=np.array([7, 5], dtype=np.uint64),
        rates=np.array([0.7, 0.5], dtype=np.float64),
    )
    assert count == 2
    ev, rt, _dy = event_rates.load_event_rate_arrays(clean)
    assert ev.tolist() == [5, 7]
    assert rt.tolist() == [0.5, 0.7]


def test_catalogue_id_limit_matches_the_database_column():
    event_rates.store_event_rate_table(catalog_id="S" * 80, raw_bytes=RATE_CSV, filename="rates.csv")
    assert event_rates.load_event_rate_table("S" * 80) is not None
    with pytest.raises(ValueError):
        event_rates.store_event_rate_table(catalog_id="S" * 81, raw_bytes=RATE_CSV, filename="rates.csv")


def _write_rate_parquet(path: Path) -> None:
    pq.write_table(
        pa.table({
            "event_id": pa.array([11, 12], type=pa.uint64()),
            "rate": pa.array([0.11, 0.12], type=pa.float64()),
            "day_of_year": pa.array([0, 0], type=pa.int16()),
        }),
        path,
    )


def test_rate_table_stored_before_the_check_still_loads():
    """A table saved earlier under a name with spaces sits inside the rate folder, so it still reads."""
    legacy_id = "SEC LEGACY 24.0 NAHU"
    rate_dir = get_data_dir() / "event_rates"
    rate_dir.mkdir(parents=True, exist_ok=True)
    legacy_path = rate_dir / f"{legacy_id}.parquet"
    _write_rate_parquet(legacy_path)
    with get_session() as db:
        db.merge(EventRateTableRecord(catalog_id=legacy_id, parquet_path=str(legacy_path), event_count=2))
        db.commit()
    try:
        assert event_rates.load_event_rate_table(legacy_id) == {11: (0.11, None), 12: (0.12, None)}
    finally:
        with get_session() as db:
            rec = db.get(EventRateTableRecord, legacy_id)
            if rec is not None:
                db.delete(rec)
                db.commit()
        legacy_path.unlink(missing_ok=True)


def test_rate_record_that_points_outside_the_rate_folder_is_not_read(tmp_path: Path):
    outside = tmp_path / "planted.parquet"
    _write_rate_parquet(outside)
    planted_id = "SEC_PLANTED_RECORD"
    with get_session() as db:
        db.merge(EventRateTableRecord(catalog_id=planted_id, parquet_path=str(outside), event_count=2))
        db.commit()
    try:
        assert event_rates.load_event_rate_arrays(planted_id) is None
        assert event_rates.load_event_rate_table(planted_id) is None
    finally:
        with get_session() as db:
            rec = db.get(EventRateTableRecord, planted_id)
            if rec is not None:
                db.delete(rec)
                db.commit()


# ── EDM location folders (c-injection-19) ──────────────────────────────────────


def _store_snapshot(client: str, edm: str, portfolio: str, programme: str | None, body: bytes) -> Path:
    """Write the two files an ingest writes, through the public path helpers."""
    parquet = edm_store.parquet_path_for(client, edm, portfolio, programme)
    parquet.write_bytes(body)
    edm_store.write_manifest(
        edm_store.manifest_path_for(client, edm, portfolio, programme),
        {"client_key": client, "edm_name": edm, "portfolio_id": portfolio, "programme_id": programme},
    )
    return parquet


def test_names_that_clean_to_the_same_text_do_not_share_a_folder():
    first = _store_snapshot("Sec A&B Re", "EDM/2026", "1", "prog-sec-19a", b"FIRST CLIENT")
    second = _store_snapshot("Sec A B Re", "EDM 2026", "1", "prog-sec-19a", b"SECOND CLIENT")

    assert first != second
    assert first.parent != second.parent
    # The second upload did not replace the first client's locations.
    assert first.read_bytes() == b"FIRST CLIENT"
    assert second.read_bytes() == b"SECOND CLIENT"
    # Each name finds its own folder again on the next upload.
    assert edm_store.parquet_path_for("Sec A&B Re", "EDM/2026", "1", "prog-sec-19a") == first
    assert edm_store.parquet_path_for("Sec A B Re", "EDM 2026", "1", "prog-sec-19a") == second
    assert json.loads((first.parent / "manifest.json").read_text())["client_key"] == "Sec A&B Re"


def test_plain_names_keep_the_same_folder_layout_as_before():
    root = edm_store.locations_root()
    path = edm_store.parquet_path_for("SecPlain_Re", "EDM_ACME_2026", "7", "prog-sec-19b")
    assert path == root / "SecPlain_Re" / "prog-sec-19b" / "EDM_ACME_2026" / "7" / "locations.parquet"
    no_programme = edm_store.parquet_path_for("SecPlain_Re", "EDM_ACME_2026", "7")
    assert no_programme == root / "SecPlain_Re" / "EDM_ACME_2026" / "7" / "locations.parquet"


def test_folder_written_before_the_fix_is_reused_by_its_owner_only():
    """Stored files are not moved: the owner named in the manifest keeps its old folder."""
    root = edm_store.locations_root()
    old_folder = root / "Sec_Legacy_Fire_Co" / "prog-sec-19c" / "DEMO_prog-sec-19c" / "1"
    old_folder.mkdir(parents=True, exist_ok=True)
    (old_folder / "locations.parquet").write_bytes(b"OWNER DATA")
    (old_folder / "manifest.json").write_text(
        json.dumps({
            "client_key": "Sec Legacy & Fire Co.",
            "edm_name": "DEMO_prog-sec-19c",
            "portfolio_id": "1",
            "programme_id": "prog-sec-19c",
        }),
        encoding="utf-8",
    )

    owner = edm_store.parquet_path_for("Sec Legacy & Fire Co.", "DEMO_prog-sec-19c", "1", "prog-sec-19c")
    assert owner == old_folder / "locations.parquet"

    # Another client whose name cleans to the same text, and one that is that text exactly.
    for other_client in ("Sec Legacy Fire Co", "Sec_Legacy_Fire_Co"):
        other = edm_store.parquet_path_for(other_client, "DEMO_prog-sec-19c", "1", "prog-sec-19c")
        assert other.parent != old_folder
        other.write_bytes(b"OTHER DATA")
    assert (old_folder / "locations.parquet").read_bytes() == b"OWNER DATA"


def test_location_folders_never_leave_the_locations_root():
    root = edm_store.locations_root().resolve()
    for client, edm, portfolio, programme in [
        ("../../etc", "..", "/x", "../p"),
        ("/abs/client", "a/../../b", "..\\..\\w", None),
        ("", "", "", ""),
    ]:
        folder = edm_store.snapshot_dir(client, edm, portfolio, programme).resolve()
        assert folder != root
        assert folder.is_relative_to(root)


# ── Live-weather storm id (c-injection-11) ─────────────────────────────────────

_OUTBOUND = [
    "fetch_live_recon",
    "fetch_official_fixes",
    "fetch_forecast_track",
    "fetch_track_cone",
    "fetch_wind_radii",
    "fetch_peak_surge",
    "fetch_prior_forecast_tracks",
    "fetch_active_nhc_storms",
    "fetch_typhoon",
    "buoys_in_bbox",
    "land_stations_in_bbox",
    "sst_field",
    "_safe_alerts",
    "wind_field_grid",
    "regrid_with_recon",
]

BAD_STORM_IDS = [
    "AL14%3F2024",  # '?' starts a query string on the NOAA URL
    "AL142024%23frag",
    "AL142024_TRACK_latest.kmz%3Fx=1",
    "..%5C..%5Cx",
    "SYN-250840-120",
    "AL1420245",
    "A1422024",
    "al14-2024",
    "TC" + "9" * 40,
    "AL14202\u0664",  # Arabic-Indic digit
    "\uff21\uff2c142024",  # full-width letters
    "%20",
]


def _weather_client() -> TestClient:
    api = FastAPI()
    api.include_router(create_live_weather_router(contract_store=None))  # type: ignore[arg-type]
    return TestClient(api)


@pytest.mark.parametrize("bad_id", BAD_STORM_IDS)
def test_storm_routes_refuse_bad_ids_before_any_outbound_call(bad_id: str):
    client = _weather_client()
    calls: list[str] = []

    def recorder(name: str):
        def _called(*_args, **_kwargs):
            calls.append(name)
            raise AssertionError(f"{name} must not be called for a refused storm id")

        return _called

    patches = [patch(f"app.routes_live_weather.{name}", side_effect=recorder(name)) for name in _OUTBOUND]
    for p in patches:
        p.start()
    try:
        bundle = client.get(f"/api/live/storms/{bad_id}")
        recon = client.get(f"/api/live/storms/{bad_id}/recon", params={"bbox": "-90,20,-70,35"})
    finally:
        for p in patches:
            p.stop()

    assert bundle.status_code == 422, bundle.text
    assert recon.status_code == 422, recon.text
    assert "Storm id" in bundle.json()["detail"]
    assert calls == []


@pytest.mark.parametrize("storm_id", ["AL142024", "al142024", "EP092023"])
def test_storm_routes_still_serve_real_nhc_ids(storm_id: str):
    client = _weather_client()
    seen_urls: list[str] = []

    def fake_track(url, **_kwargs):
        seen_urls.append(url)
        return []

    with (
        patch("app.routes_live_weather.fetch_live_recon", return_value={"fixes": [], "activeStorms": []}),
        patch("app.routes_live_weather.fetch_official_fixes", return_value=[]),
        patch("app.routes_live_weather.fetch_forecast_track", side_effect=fake_track),
        patch("app.routes_live_weather.fetch_track_cone", return_value=[]),
        patch("app.routes_live_weather.fetch_wind_radii", return_value=[]),
        patch("app.routes_live_weather.fetch_peak_surge", return_value=[]),
        patch("app.routes_live_weather.fetch_active_nhc_storms", return_value=[]),
        patch("app.routes_live_weather.buoys_in_bbox", return_value=[]),
        patch("app.routes_live_weather.land_stations_in_bbox", return_value=[]),
        patch("app.routes_live_weather.sst_field", return_value=([], "unavailable")),
        patch("app.routes_live_weather._safe_alerts", return_value=([], None)),
        patch("app.routes_live_weather.wind_field_grid", return_value=([], 0.25, [])),
        patch("app.routes_live_weather.regrid_with_recon", return_value=None),
    ):
        bundle = client.get(f"/api/live/storms/{storm_id}")
        recon = client.get(f"/api/live/storms/{storm_id}/recon", params={"bbox": "-90,20,-70,35"})

    assert bundle.status_code == 200, bundle.text
    assert bundle.json()["storm"]["stormId"] == storm_id.upper()
    assert recon.status_code == 200, recon.text
    assert recon.json()["stormId"] == storm_id.upper()
    # The only text that reaches the NOAA URL is the checked, upper-cased id.
    expected = f"https://www.nhc.noaa.gov/storm_graphics/api/{storm_id.upper()}_TRACK_latest.kmz"
    assert seen_urls and set(seen_urls) == {expected}


def test_storm_bundle_still_routes_jma_ids_to_the_jma_feed():
    client = _weather_client()
    with patch("app.routes_live_weather.fetch_typhoon", return_value=None) as jma:
        res = client.get("/api/live/storms/tc2501")
    # Accepted as a JMA id (so not 422), then reported as not found by the feed lookup.
    assert res.status_code == 404, res.text
    assert jma.call_args.args[0] == "TC2501"


# ── The upload routes turn the refusal into a 4xx (slow: needs the full app) ───


def test_upload_routes_answer_422_for_a_traversal_catalogue_id():
    from app.main import app

    client = TestClient(app)
    data_dir = get_data_dir()
    before = _rate_files()
    escaped = data_dir.parent / "sec_escaped_http.parquet"
    assert not escaped.exists()
    bad_id = f"../../{escaped.stem}"
    assert _target_of(bad_id).resolve() == escaped.resolve()

    direct = client.post(
        "/api/sim-sets/event-rates",
        data={"event_catalog_id": bad_id},
        files={"file": ("rates.csv", RATE_CSV, "text/csv")},
    )
    assert direct.status_code == 422, direct.text
    assert "vendor catalogue id" in direct.json()["detail"]

    for route in ("/api/sim-sets/ingest/yelt", "/api/sim-sets/ingest/file"):
        res = client.post(
            route,
            data={"name": "sec traversal probe", "event_catalog_id": bad_id},
            files={
                "file": ("yelt.csv", b"trial_id,event_id,loss_amount\n1,1,100\n", "text/csv"),
                "event_rate_file": ("rates.csv", RATE_CSV, "text/csv"),
            },
        )
        assert res.status_code == 422, f"{route}: {res.text}"

    try:
        assert not escaped.exists()
    finally:
        escaped.unlink(missing_ok=True)
    assert _rate_files() == before

    ok = client.post(
        "/api/sim-sets/event-rates",
        data={"event_catalog_id": "SEC_HTTP_OK-1.0", "vendor": "RMS"},
        files={"file": ("rates.csv", RATE_CSV, "text/csv")},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"catalogId": "SEC_HTTP_OK-1.0", "eventCount": 2}
    assert (data_dir / "event_rates" / "SEC_HTTP_OK-1.0.parquet").is_file()
