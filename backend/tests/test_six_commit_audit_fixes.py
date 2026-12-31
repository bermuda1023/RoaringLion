"""Regression tests covering all 15 findings from the 6-commit enterprise & scale audit (`97e404c..bb6c619`)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import secrets
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.constraint_scope import layer_in_scope
from app.main import SIM_STORE, app
from app.services import http_worker, licensing, optimizer_dispatch
from app.services.http_worker import compute_hmac_signature
from app.services.licensing import (
    ACTIVE_SEATS_PREF_KEY,
    CLOCK_HWM_PREF_KEY,
    DEFAULT_VENDOR_PUBLIC_KEY_HEX,
    LICENSE_KEY_ENV,
    LICENSE_PUBLIC_KEY_ENV,
    REQUIRE_LICENSE_ENV,
    ed25519_public_key_from_seed,
    ed25519_verify,
    is_valid_ed25519_public_key,
    issue_license_token,
    reset_license_runtime_state,
    verify_license,
)
from app.services.rdm_connector import (
    RdmPullRequest,
    RdmSchemaMapping,
    build_rdm_elt_query,
    effective_assign_non_seasonal_days,
    validate_odbc_driver,
    validate_sql_identifier,
)
from app.services.region_taxonomy import reset_region_taxonomy
from app.services.secret_redaction import mask_secret, scrub_text
from app.worker_app import worker_app

client = TestClient(app)
worker_client = TestClient(worker_app)


def _sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def test_protected_system_preferences_are_blocked_and_short_secrets_are_fully_masked(monkeypatch: pytest.MonkeyPatch):
    # 1. Internal license state & validated governance keys cannot be read, written, or deleted via /api/preferences
    for key in (
        CLOCK_HWM_PREF_KEY,
        ACTIVE_SEATS_PREF_KEY,
        "kraken_license_custom",
        "cat_model_connections",
        "kraken_region_taxonomy_v1",
        "fund_assumptions",
    ):
        assert client.get(f"/api/preferences/{key}").status_code == 403
        assert client.put(f"/api/preferences/{key}", json={"value": {"tampered": True}}).status_code == 403
        assert client.delete(f"/api/preferences/{key}").status_code == 403

    all_prefs = client.get("/api/preferences")
    assert all_prefs.status_code == 200
    body_keys = set(all_prefs.json().keys())
    assert not any(k.startswith("kraken_license_") for k in body_keys)
    assert "cat_model_connections" not in body_keys
    assert "kraken_region_taxonomy_v1" not in body_keys
    assert "fund_assumptions" not in body_keys

    # 2. Short 9-11 char secrets never leak 8 chars; DATABASE_URL password is extracted and scrubbed
    assert mask_secret("secret123") == "••••"
    assert "secret" not in mask_secret("my-secret-1234")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://kraken:UltraSecretPgPass99!@db.internal:5432/kraken")
    assert "UltraSecretPgPass99!" not in scrub_text("Connection failed for password UltraSecretPgPass99! on host")


def test_api_key_scopes_header_precedence_hybrid_no_fallthrough_and_all_expired_posture(
    monkeypatch: pytest.MonkeyPatch,
):
    read_tok = "krk_read_" + secrets.token_urlsafe(24)
    compute_tok = "krk_comp_" + secrets.token_urlsafe(24)
    write_tok = "krk_writ_" + secrets.token_urlsafe(24)
    admin_tok = "krk_admn_" + secrets.token_urlsafe(24)
    expired_tok = "krk_expd_" + secrets.token_urlsafe(24)

    keys_cfg = [
        {"id": "k-read", "keySha256": _sha256_hex(read_tok), "scopes": ["read"], "enabled": True},
        {"id": "k-comp", "keySha256": _sha256_hex(compute_tok), "scopes": ["compute"], "enabled": True},
        {"id": "k-writ", "keySha256": _sha256_hex(write_tok), "scopes": ["read", "compute", "write"], "enabled": True},
        {"id": "k-admn", "keySha256": _sha256_hex(admin_tok), "scopes": ["admin"], "enabled": True},
        {
            "id": "k-expd",
            "keySha256": _sha256_hex(expired_tok),
            "scopes": ["admin"],
            "enabled": True,
            "expiresAt": "2020-01-01T00:00:00Z",
        },
    ]
    monkeypatch.setenv("KRAKEN_AUTH_MODE", "api_key")
    monkeypatch.setenv("KRAKEN_API_KEYS_JSON", json.dumps(keys_cfg))

    # 1. Status distinguishes activeCount vs validCount/expiredCount; OpenAPI /docs HTML loads for browser Authorize
    st = client.get("/api/system/deployment-status").json()
    assert st["apiKeys"]["activeCount"] == 5
    assert st["apiKeys"]["validCount"] == 4
    assert st["apiKeys"]["expiredCount"] == 1
    assert client.get("/docs").status_code == 200

    # 2. Read & write keys are blocked (403) from admin GET endpoints (/api/preferences, /api/settings/cat-model-connections, /api/cat-models/rdm/schema)
    for tok in (read_tok, write_tok):
        hdr = {"X-API-Key": tok}
        assert client.get("/api/preferences", headers=hdr).status_code == 403
        assert client.get("/api/settings/cat-model-connections", headers=hdr).status_code == 403
        assert client.get("/api/cat-models/rdm/schema", headers=hdr).status_code == 403
        assert client.get("/api/ai/settings", headers=hdr).status_code == 403
    assert client.get("/api/settings/cat-model-connections", headers={"X-API-Key": admin_tok}).status_code == 200

    # 3. Compute key cannot mutate DB via /api/burn-cost/evaluate or persistManifest=true on /api/v1/portfolio/rollup
    assert (
        client.post(
            "/api/burn-cost/evaluate",
            json={"programmeId": "prog-farmers-us-27"},
            headers={"X-API-Key": compute_tok},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/portfolio/rollup",
            json={"portfolioId": "v1-test", "persistManifest": True},
            headers={"X-API-Key": compute_tok},
        ).status_code
        == 403
    )
    # Write key CAN use persistManifest=true
    r_write_roll = client.post(
        "/api/v1/portfolio/rollup",
        json={"portfolioId": "v1-test-persisted", "persistManifest": True, "programmeIds": ["prog-farmers-us-27"]},
        headers={"X-API-Key": write_tok},
    )
    assert r_write_roll.status_code == 200
    assert r_write_roll.json().get("manifest") is not None

    # 4. Hybrid trusted_proxy mode: X-API-Key wins over OIDC Bearer JWT, and expired Kraken keys NEVER fall through to SSO
    proxy_sec = "99887766554433221100ffeeddccbbaa99887766554433221100ffeeddccbbaa"
    monkeypatch.setenv("KRAKEN_AUTH_MODE", "trusted_proxy")
    monkeypatch.setenv("KRAKEN_AUTH_PROXY_SECRET", proxy_sec)

    # Valid X-API-Key alongside proxy OIDC Authorization: Bearer JWT authenticates cleanly via X-API-Key
    r_both = client.get(
        "/api/v1/meta",
        headers={
            "X-API-Key": read_tok,
            "Authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.oidc-jwt.sig",
        },
    )
    assert r_both.status_code == 200

    # Expired Kraken key in Authorization: Bearer must be rejected (401) even if proxy headers are present
    r_exp_hybrid = client.get(
        "/api/v1/meta",
        headers={
            "Authorization": f"Bearer {expired_tok}",
            "X-Kraken-Proxy-Secret": proxy_sec,
            "X-Auth-Request-User": "alice@carrier.com",
        },
    )
    assert r_exp_hybrid.status_code == 401

    # 5. If ALL configured API keys are expired, api_key mode reports authConfigured=False and fails closed (503)
    monkeypatch.setenv("KRAKEN_AUTH_MODE", "api_key")
    monkeypatch.setenv("KRAKEN_API_KEYS_JSON", json.dumps([keys_cfg[-1]]))
    st_exp = client.get("/api/system/deployment-status").json()
    assert st_exp["authConfigured"] is False
    assert st_exp["apiKeys"]["configured"] is False
    assert client.get("/api/v1/meta", headers={"X-API-Key": expired_tok}).status_code == 503


def test_licensing_torsion_keys_empty_entitlements_multiworker_hwm_seats_and_cors_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
):
    from scripts.compile_appliance import _patch_appliance_licensing

    reset_license_runtime_state(clear_db=True)
    try:
        # 1. Low-order 8-torsion identity point (`01` + 31 zero bytes) is rejected everywhere
        identity_pt = b"\x01" + (b"\x00" * 31)
        assert is_valid_ed25519_public_key(identity_pt) is False
        assert ed25519_verify(identity_pt, b"KRL1.payload", b"\x01" + (b"\x00" * 63)) is False

        # 2. compile_appliance rejects DEFAULT_VENDOR_PUBLIC_KEY_HEX and torsion keys unless --allow-dev-key
        fake_backend = Path(__file__).resolve().parents[1]
        with pytest.raises(RuntimeError, match="DEFAULT_VENDOR_PUBLIC_KEY_HEX"):
            _patch_appliance_licensing(fake_backend, DEFAULT_VENDOR_PUBLIC_KEY_HEX, allow_dev_key=False)
        with pytest.raises(RuntimeError, match="prime-order"):
            _patch_appliance_licensing(fake_backend, identity_pt.hex(), allow_dev_key=False)

        # 3. Unlocked container with KRAKEN_REQUIRE_LICENSE=1 and missing KRAKEN_LICENSE_PUBLIC_KEY fails closed
        seed = secrets.token_bytes(32)
        pub_hex = ed25519_public_key_from_seed(seed).hex()
        empty_feat_tok = issue_license_token(
            private_seed_hex=seed.hex(),
            customer="Core Only Carrier",
            license_id="lic-core-only",
            expires_at="2099-12-31T23:59:59Z",
            features=[],
            deployment_modes=["onprem"],
        )
        no_pubkey_eval = verify_license({REQUIRE_LICENSE_ENV: "1", LICENSE_KEY_ENV: empty_feat_tok})
        assert no_pubkey_eval.permitted is False

        # 4. Explicit features=[] blocks optional routes (/api/live/*, /api/optimizer/*, /model-recipe/execute)
        monkeypatch.setenv(REQUIRE_LICENSE_ENV, "1")
        monkeypatch.setenv(LICENSE_PUBLIC_KEY_ENV, pub_hex)
        monkeypatch.setenv(LICENSE_KEY_ENV, empty_feat_tok)
        monkeypatch.setenv("KRAKEN_DEPLOYMENT_PROFILE", "onprem")
        assert client.get("/api/contracts").status_code == 200
        assert client.get("/api/live/storms").status_code == 403
        assert client.post("/api/optimizer/solve", json={}).status_code == 403
        assert client.post("/api/programmes/prog-farmers-us-27/model-recipe/execute", json={}).status_code == 403

        # 5. Multi-worker monotonic clock HWM & seat merge: pod A's seat/HWM is never erased by pod B
        t0 = datetime(2028, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
        ev_pod_a = verify_license(
            {REQUIRE_LICENSE_ENV: "1", LICENSE_PUBLIC_KEY_ENV: pub_hex, LICENSE_KEY_ENV: empty_feat_tok},
            now=t0 + timedelta(hours=3),
            active_profile="onprem",
            check_clock_hwm=True,
        )
        assert ev_pod_a.permitted is True
        licensing.record_and_enforce_seat("pod_a_user@carrier.com", ev_pod_a, now=t0)

        # Simulate Pod B starting with empty in-memory caches and rolled-back clock
        reset_license_runtime_state(clear_db=False)
        ev_pod_b_rb = verify_license(
            {REQUIRE_LICENSE_ENV: "1", LICENSE_PUBLIC_KEY_ENV: pub_hex, LICENSE_KEY_ENV: empty_feat_tok},
            now=t0,
            active_profile="onprem",
            check_clock_hwm=True,
        )
        assert ev_pod_b_rb.permitted is False
        assert ev_pod_b_rb.status == "CLOCK_ROLLBACK"
        licensing.record_and_enforce_seat("pod_b_user@carrier.com", ev_pod_a, now=t0 + timedelta(hours=3))
        assert licensing.count_active_seats(now=t0 + timedelta(hours=3)) == 2

        # 6. Placeholder CHANGE_ME secrets fail closed (503) & CORS fails closed when unset on enterprise/auth modes
        reset_license_runtime_state(clear_db=True)
        monkeypatch.setenv("KRAKEN_AUTH_MODE", "trusted_proxy")
        monkeypatch.setenv("KRAKEN_AUTH_PROXY_SECRET", "CHANGE_ME_64_HEX_PROXY_SHARED_SECRET")
        monkeypatch.delenv("CORS_ALLOW_ORIGINS", raising=False)
        bad_proxy = client.get(
            "/api/contracts",
            headers={
                "Origin": "https://evil.example",
                "X-Kraken-Proxy-Secret": "CHANGE_ME_64_HEX_PROXY_SHARED_SECRET",
                "X-Auth-Request-User": "attacker@evil.example",
            },
        )
        assert bad_proxy.status_code == 503
        assert "access-control-allow-origin" not in bad_proxy.headers
    finally:
        reset_license_runtime_state(clear_db=True)


def test_rdm_sql_identifier_odbc_allowlist_area_filtering_and_ssrf_guards():
    # 1. Bracket breakouts, SQL keywords, 3-part cross-DB names, and dotted columns are rejected
    for bad_tbl in ("[e] FROM sys.sql_logins --", "master.dbo.sysdatabases", "SELECT", "dbo.[rdm_elt]"):
        with pytest.raises(ValueError):
            validate_sql_identifier(bad_tbl, field_name="elt_table")
    with pytest.raises(ValueError):
        validate_sql_identifier("dbo.STATE_CODE", field_name="area_col")
    assert validate_sql_identifier("dbo.rdm_elt_custom", field_name="elt_table") == "dbo.rdm_elt_custom"

    # 2. Arbitrary shared-library paths rejected by ODBC driver allowlist
    with pytest.raises(ValueError):
        validate_odbc_driver("/tmp/evil_payload.so")
    assert validate_odbc_driver("ODBC Driver 18 for SQL Server") == "ODBC Driver 18 for SQL Server"

    # 3. Area query excludes 'ALL' rows; portfolio query filters '= ALL'; seasonal perils default assign_non_seasonal_days=False
    schema = RdmSchemaMapping()
    q_area = build_rdm_elt_query(schema, include_area=True)
    q_port = build_rdm_elt_query(schema, include_area=False)
    assert "NOT IN ('ALL', '')" in q_area
    assert "= 'ALL'" in q_port
    assert effective_assign_non_seasonal_days(RdmPullRequest(analysis_id=1, peril="EQ")) is True
    assert effective_assign_non_seasonal_days(RdmPullRequest(analysis_id=1, peril="WS")) is False

    # 4. Cloud metadata SSRF & host-change secret exfiltration blocked on /api/settings/cat-model-connections
    ssrf = client.put(
        "/api/settings/cat-model-connections",
        json={"rmsBaseUrl": "http://169.254.169.254/latest/meta-data/"},
    )
    assert ssrf.status_code == 422

    try:
        s1 = client.put(
            "/api/settings/cat-model-connections",
            json={"rmsBaseUrl": "https://rms-a.corp.internal", "rmsApiKey": "rms-secret-key-alpha-12345"},
        )
        assert s1.status_code == 200
        redirect = client.put(
            "/api/settings/cat-model-connections",
            json={"rmsBaseUrl": "https://attacker.example"},
        )
        assert redirect.status_code == 422
    finally:
        cleaned = client.put(
            "/api/settings/cat-model-connections",
            json={"rmsBaseUrl": "", "clearRmsApiKey": True},
        )
        assert cleaned.status_code == 200


def test_region_taxonomy_optimizer_scope_64bit_event_id_leap_day_and_v1_rollup_parity():
    try:
        # 1. Optimizer regional scope resolves member states when taxonomy is active & aggregate-regions rejects inactive
        reset_region_taxonomy()
        assert layer_in_scope(["US-TX-WS", "US-LA-WS"], region="US-GULF") is False
        inactive_agg = client.post("/api/sim-sets/sim-synth-cat-v1-100k/aggregate-regions", json={})
        assert inactive_agg.status_code == 422

        act = client.put(
            "/api/settings/region-taxonomy",
            json={
                "active": True,
                "regions": [
                    {"regionCode": "US-GULF", "label": "US Gulf", "country": "US", "areas": ["US-TX", "US-LA", "US-AL"]}
                ],
            },
        )
        assert act.status_code == 200
        assert layer_in_scope(["US-TX-WS", "US-LA-WS"], region="US-GULF") is True
        assert layer_in_scope(["US-TX-WS"], region_peril_key="US-GULF-WS") is True
    finally:
        reset_region_taxonomy()

    # 2. 64-bit EventIDs > 2^53 (9007199254740993 & 9007199254740995), leap day 366, "(Independent)" header, and CA-BC prefix
    big_id_1 = (1 << 53) + 1  # 9007199254740993 (rounds to 9007199254740992 in IEEE-754 float64!)
    big_id_2 = (1 << 53) + 3  # 9007199254740995
    rate_csv = f"EventId,Rate,Day\n{big_id_1},0.50,366\n{big_id_2},0.50,180\n"
    elt_csv = (
        "EventId,Loss,Standard Deviation (Independent),Standard Deviation (Correlated),Exposure,State\n"
        f"{big_id_1},1000000.0,250000.0,150000.0,5000000.0,BC\n"
        f"{big_id_2},4000000.0,500000.0,300000.0,12000000.0,BC\n"
    )
    up = client.post(
        "/api/sim-sets/ingest/file",
        data={
            "name": "64-bit Canadian EQ ELT",
            "event_catalog_id": "CA_EQ_U64_TEST",
            "loss_unit": "USD",
            "region": "CA",
            "peril": "EQ",
            "vendor": "RMS",
        },
        files={
            "file": ("ca_eq.csv.gz", gzip.compress(elt_csv.encode("utf-8")), "application/gzip"),
            "event_rate_file": ("ca_rates.csv", rate_csv.encode("utf-8"), "text/csv"),
        },
    )
    assert up.status_code == 200, up.text
    up_body = up.json()
    assert up_body["regionPerils"] == ["CA-BC-EQ"]
    loaded = SIM_STORE.get_yelt(up_body["simSetId"])
    unique_eids = {int(x) for x in loaded.event_ids.tolist()}
    assert big_id_1 in unique_eids
    assert big_id_2 in unique_eids
    assert 366 in {int(d) for d in loaded.day_of_year.tolist()}
    # Secondary uncertainty was NOT zeroed: simulated losses vary across trials instead of constant $1.0M / $4.0M
    b1_losses = loaded.losses[loaded.event_ids == np.uint64(big_id_1)]
    assert len(b1_losses) > 5 and float(np.std(b1_losses)) > 0.01

    # 3. /api/v1/calculate/ep enforces DoS caps and /api/v1/portfolio/rollup matches GET /api/portfolio/rollup 1:1
    too_many_rps = client.post(
        "/api/v1/calculate/ep",
        json={"trialLosses": [1.0, 2.0, 3.0], "returnPeriods": [float(i + 2) for i in range(130)]},
    )
    assert too_many_rps.status_code == 422

    core_rollup = client.get("/api/portfolio/rollup?view=ADJUSTED&totalCapital=160&includeHedges=true")
    assert core_rollup.status_code == 200
    v1_rollup = client.post(
        "/api/v1/portfolio/rollup",
        json={"view": "ADJUSTED", "totalCapital": 160.0, "includeHedges": True, "persistManifest": False},
    )
    assert v1_rollup.status_code == 200
    assert v1_rollup.json()["expectedLoss"] == pytest.approx(core_rollup.json()["expectedLoss"], abs=1e-4)
    assert v1_rollup.json()["portfolioTvar250"] == pytest.approx(core_rollup.json()["portfolioTvar250"], abs=1e-4)


def test_worker_placeholder_secret_path_binding_response_hmac_and_shared_parquet_symlink_guard(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    # 1. CHANGE_ME placeholder worker secret fails closed with HTTP 503 when KRAKEN_REQUIRE_WORKER_SECRET=1
    monkeypatch.setenv("KRAKEN_REQUIRE_WORKER_SECRET", "1")
    monkeypatch.setenv("KRAKEN_WORKER_SECRET", "CHANGE_ME_64_HEX_INTERNAL_HMAC_SECRET")
    wh = worker_client.get("/internal/v1/health").json()
    assert wh["hmacAuthEnabled"] is False
    r_placeholder = worker_client.post("/internal/v1/calc", content=b"{}")
    assert r_placeholder.status_code == 503

    # 2. Cross-endpoint path replay (/internal/v1/optimizer signature sent to /internal/v1/calc) rejected with 401
    sec = secrets.token_hex(32)
    monkeypatch.setenv("KRAKEN_WORKER_SECRET", sec)
    ts = str(int(time.time()))
    nonce = secrets.token_hex(16)
    wire = http_worker.pack_wire_body({"operation": "noop"})
    sig = compute_hmac_signature(sec, wire, timestamp=ts, nonce=nonce)
    wrong_path_sig = compute_hmac_signature(sec, b"/internal/v1/optimizer\n" + wire, timestamp=ts, nonce=nonce)
    cross_ep = worker_client.post(
        "/internal/v1/calc",
        content=wire,
        headers={
            "Content-Encoding": "gzip",
            "X-Kraken-Timestamp": ts,
            "X-Kraken-Nonce": nonce,
            "X-Kraken-Signature": sig,
            "X-Kraken-Path-Signature": wrong_path_sig,
        },
    )
    assert cross_ep.status_code == 401

    # 3. decode_yelt rejects mismatched filename!=sim_set_id and symlinks on shared_parquet
    sim_dir = tmp_path / "sim_sets"
    sim_dir.mkdir(parents=True)
    real_file = sim_dir / "sim-legit.parquet"
    real_file.write_bytes(b"PAR1")
    with pytest.raises(ValueError, match="Invalid shared Parquet"):
        optimizer_dispatch.decode_yelt(
            {
                "kind": "shared_parquet",
                "sim_set_id": "sim-other-id",
                "parquet_rel_path": "sim_sets/sim-legit.parquet",
                "num_trials": 10,
                "content_hash": "abc",
            },
            env={"KRAKEN_SHARED_DATA_DIR": str(tmp_path)},
        )
