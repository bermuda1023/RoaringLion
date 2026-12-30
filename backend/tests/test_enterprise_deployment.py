"""Tests for Enterprise On-Prem / Corporate Cloud Runtime Profiles, Offline RFC 8032 Ed25519
Licensing, Authenticated HTTP Compute Worker Dispatch, and S&P 500 Governance Headers.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import secrets
import threading

import pytest
from fastapi.testclient import TestClient

from app.db.database import engine_kwargs
from app.main import CONTRACT_STORE, app
from app.services import http_worker
from app.services.heavy_eval import heavy_eval
from app.services.licensing import (
    LICENSE_KEY_ENV,
    LICENSE_PUBLIC_KEY_ENV,
    REQUIRE_LICENSE_ENV,
    ed25519_public_key_from_seed,
    ed25519_sign,
    ed25519_verify,
    issue_license_token,
    verify_license,
)
from app.services.runtime_profile import (
    HOST_CPU_ENV,
    HOST_MEM_ENV,
    PROFILE_ENV,
    get_runtime_profile,
)
from app.services.secret_redaction import scrub_text
from app.worker_app import worker_app

client = TestClient(app)
worker_client = TestClient(worker_app)


def test_ed25519_matches_official_rfc8032_test_vectors():
    # RFC 8032 Section 7.1 — TEST 1 (empty message)
    sk1 = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    expected_pk1 = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    expected_sig1 = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    assert ed25519_public_key_from_seed(sk1) == expected_pk1
    assert ed25519_sign(sk1, b"") == expected_sig1
    assert ed25519_verify(expected_pk1, b"", expected_sig1) is True
    assert ed25519_verify(expected_pk1, b"x", expected_sig1) is False

    # RFC 8032 Section 7.1 — TEST 2 (1-byte 0x72 message)
    sk2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
    expected_pk2 = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
    expected_sig2 = bytes.fromhex(
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
    )
    assert ed25519_public_key_from_seed(sk2) == expected_pk2
    assert ed25519_sign(sk2, b"\x72") == expected_sig2
    assert ed25519_verify(expected_pk2, b"\x72", expected_sig2) is True


def test_offline_license_issuance_tamper_rejection_expiry_and_grace_window():
    seed = secrets.token_bytes(32)
    pub_hex = ed25519_public_key_from_seed(seed).hex()

    token = issue_license_token(
        private_seed_hex=seed.hex(),
        customer="Bermuda Reinsurance Group Ltd.",
        license_id="lic-bmd-2027-01",
        expires_at="2027-12-31T23:59:59Z",
        grace_days=14,
        max_programmes=500,
        max_seats=40,
        deployment_modes=["onprem", "enterprise_cloud"],
    )
    env = {
        REQUIRE_LICENSE_ENV: "1",
        LICENSE_PUBLIC_KEY_ENV: pub_hex,
        LICENSE_KEY_ENV: token,
    }

    # 1. Valid before expiry
    ok_eval = verify_license(
        env,
        now=datetime(2027, 6, 15, tzinfo=timezone.utc),
        active_profile="onprem",
    )
    assert ok_eval.permitted is True
    assert ok_eval.status == "VALID"
    assert ok_eval.customer == "Bermuda Reinsurance Group Ltd."
    assert ok_eval.max_programmes == 500
    assert ok_eval.max_seats == 40

    # 2. Within 14-day grace period -> permitted with GRACE_PERIOD warning
    grace_eval = verify_license(
        env,
        now=datetime(2028, 1, 5, tzinfo=timezone.utc),
        active_profile="onprem",
    )
    assert grace_eval.permitted is True
    assert grace_eval.status == "GRACE_PERIOD"

    # 3. Past grace period -> blocked with EXPIRED
    exp_eval = verify_license(
        env,
        now=datetime(2028, 1, 20, tzinfo=timezone.utc),
        active_profile="onprem",
    )
    assert exp_eval.permitted is False
    assert exp_eval.status == "EXPIRED"

    # 4. Unauthorized deployment profile -> blocked with MODE_NOT_PERMITTED
    only_onprem = issue_license_token(
        private_seed_hex=seed.hex(),
        customer="Air-Gapped Carrier",
        license_id="lic-onprem-only",
        expires_at="2028-12-31T23:59:59Z",
        deployment_modes=["onprem"],
    )
    mode_eval = verify_license(
        {**env, LICENSE_KEY_ENV: only_onprem},
        now=datetime(2027, 6, 15, tzinfo=timezone.utc),
        active_profile="enterprise_cloud",
    )
    assert mode_eval.permitted is False
    assert mode_eval.status == "MODE_NOT_PERMITTED"

    # 5. Tampered payload rejected by Ed25519 signature verification
    parts = token.split(".")
    flipped = parts[1][:-2] + ("AA" if parts[1][-2:] != "AA" else "BB")
    tampered = f"{parts[0]}.{flipped}.{parts[2]}"
    bad_eval = verify_license(
        {**env, LICENSE_KEY_ENV: tampered},
        now=datetime(2027, 6, 15, tzinfo=timezone.utc),
    )
    assert bad_eval.permitted is False
    assert bad_eval.status in ("INVALID_SIGNATURE", "INVALID_FORMAT")

    # 6. Secret redaction masks KRL1 license certificates in logs/text
    scrubbed = scrub_text(f"Loaded license {token} for startup")
    assert token not in scrubbed


def test_middleware_enforces_license_gate_max_programmes_and_security_headers(monkeypatch: pytest.MonkeyPatch):
    seed = secrets.token_bytes(32)
    pub_hex = ed25519_public_key_from_seed(seed).hex()

    monkeypatch.setenv(REQUIRE_LICENSE_ENV, "1")
    monkeypatch.setenv(LICENSE_PUBLIC_KEY_ENV, pub_hex)
    monkeypatch.delenv(LICENSE_KEY_ENV, raising=False)

    # 1. Missing license blocks /api/contracts with 403 + security headers, while /api/health stays live
    blocked = client.get("/api/contracts", headers={"X-Request-ID": "req-audit-001", "X-Forwarded-Proto": "https"})
    assert blocked.status_code == 403
    assert blocked.json()["licenseStatus"] == "MISSING"
    assert blocked.headers["x-request-id"] == "req-audit-001"
    assert blocked.headers["x-content-type-options"] == "nosniff"
    assert blocked.headers["x-frame-options"] == "DENY"
    assert "max-age=" in blocked.headers["strict-transport-security"]

    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200

    status_blocked = client.get("/api/system/deployment-status")
    assert status_blocked.status_code == 200
    assert status_blocked.json()["status"] == "license_blocked"

    # 2. Valid license with maxProgrammes=1 allows 1 customer deal and rejects the 2nd
    existing_live = CONTRACT_STORE.count_customer_contracts()
    token = issue_license_token(
        private_seed_hex=seed.hex(),
        customer="S&P 500 Carrier Inc.",
        license_id="lic-sp500-2027",
        expires_at="2099-12-31T23:59:59Z",
        max_programmes=existing_live + 1,
        max_seats=40,
    )
    monkeypatch.setenv(LICENSE_KEY_ENV, token)

    status_ok = client.get("/api/system/deployment-status")
    assert status_ok.status_code == 200
    s_body = status_ok.json()
    assert s_body["status"] == "ok"
    assert s_body["license"]["customer"] == "S&P 500 Carrier Inc."
    assert token not in json.dumps(s_body)

    from app.main import _sync_memory_aliases

    created_id: str | None = None
    try:
        r1 = client.post(
            "/api/contracts",
            json={
                "cedentName": "Licensed Carrier Test",
                "programmeName": "2027 Property Cat XL",
                "treatyYear": 2027,
                "renewalPeriod": "J27",
                "office": "BDA",
                "underwriter": "UW",
                "broker": "Broker A",
                "status": "QUOTED",
                "structure": "OCC_XL",
                "limit": 25.0,
                "attachment": 50.0,
                "depositPremium": 3.0,
                "signedLine": 0.5,
                "writtenLine": 0.5,
                "perils": ["WS"],
                "regionPerils": ["US-FL-WS"],
            },
        )
        assert r1.status_code == 200, r1.text
        created_id = r1.json()["programmeId"]

        r2 = client.post(
            "/api/contracts",
            json={
                "cedentName": "Over Cap Carrier",
                "programmeName": "2027 Excess Tower",
                "treatyYear": 2027,
                "renewalPeriod": "J27",
                "office": "BDA",
                "underwriter": "UW",
                "broker": "Broker A",
                "status": "QUOTED",
                "structure": "OCC_XL",
                "limit": 25.0,
                "attachment": 75.0,
                "depositPremium": 2.5,
                "signedLine": 0.5,
                "writtenLine": 0.5,
                "perils": ["WS"],
                "regionPerils": ["US-FL-WS"],
            },
        )
        assert r2.status_code == 403
        assert "Licensed programme cap reached" in r2.json()["detail"]

        # 3. ILW promotion and renewal paths MUST NOT bypass maxProgrammes either
        ilw_blocked = client.post(
            "/api/ilw/promote",
            json={
                "name": "Cap Bypass Attempt ILW",
                "regionPerils": ["US-FL-WS"],
                "triggerType": "BINARY",
                "triggerBn": 50.0,
                "limitM": 20.0,
                "rol": 0.15,
                "direction": "EXTERNAL_RETRO",
            },
        )
        assert ilw_blocked.status_code == 403
        assert ilw_blocked.json()["licenseStatus"] == "PROGRAMME_CAP_REACHED"

        renew_blocked = client.post(f"/api/contracts/{created_id}/renew", json={})
        assert renew_blocked.status_code == 403
        assert renew_blocked.json()["licenseStatus"] == "PROGRAMME_CAP_REACHED"
    finally:
        from app.services.licensing import reset_license_runtime_state

        if created_id:
            CONTRACT_STORE.delete_contract(created_id, purge_completely=True)
            _sync_memory_aliases()
        reset_license_runtime_state(clear_db=True)


def test_runtime_profiles_scale_onprem_and_cloud_without_changing_starter_defaults(monkeypatch: pytest.MonkeyPatch):
    # 1. Default starter_cloud baseline
    starter = get_runtime_profile({})
    assert starter.profile == "starter_cloud"
    assert starter.heavy_concurrency == 1
    assert starter.trim_memory_after_eval is True
    assert starter.yelt_cache_max == 6
    assert starter.db_pool_size == 5
    assert starter.db_max_overflow == 5

    # 2. On-Prem 48-core / 384 GB EPYC profile
    onprem_env = {
        PROFILE_ENV: "onprem",
        HOST_CPU_ENV: "48",
        HOST_MEM_ENV: "384",
    }
    onprem = get_runtime_profile(onprem_env)
    assert onprem.profile == "onprem"
    assert onprem.cpu_cores == 48
    assert onprem.memory_gb == 384
    assert onprem.heavy_concurrency == 16
    assert onprem.trim_memory_after_eval is False
    assert onprem.yelt_cache_max == 512
    assert onprem.deal_analytics_cache_max == 1024
    assert onprem.db_pool_size == 24
    assert onprem.db_max_overflow == 36
    assert onprem.recommended_rayon_threads == 3

    pg_kwargs = engine_kwargs("postgresql+psycopg://db/kraken", env=onprem_env)
    assert pg_kwargs["pool_size"] == 24
    assert pg_kwargs["max_overflow"] == 36

    # 3. Verify heavy_eval permits parallel execution and skips _trim_memory on onprem profile
    monkeypatch.setenv(PROFILE_ENV, "onprem")
    monkeypatch.setenv(HOST_CPU_ENV, "32")
    monkeypatch.setenv(HOST_MEM_ENV, "128")
    trims: list[str] = []
    monkeypatch.setattr("app.services.heavy_eval._trim_memory", lambda: trims.append("trim"))

    barrier = threading.Barrier(2, timeout=3.0)
    entered: list[int] = []

    def _parallel_worker(idx: int) -> None:
        with heavy_eval():
            barrier.wait()
            entered.append(idx)

    t1 = threading.Thread(target=_parallel_worker, args=(1,))
    t2 = threading.Thread(target=_parallel_worker, args=(2,))
    t1.start()
    t2.start()
    t1.join(4)
    t2.join(4)
    assert sorted(entered) == [1, 2]
    assert trims == []


def test_http_compute_worker_hmac_auth_and_end_to_end_optimizer_and_calc_dispatch(
    monkeypatch: pytest.MonkeyPatch,
):
    shared_secret = "9f4c2e1b8a7d6c5b4a3f2e1d0c9b8a7f6e5d4c3b2a190817263544536271809a"

    def _asgi_bridge(url: str, body: bytes, headers: dict[str, str], _timeout: float) -> tuple[int, bytes]:
        path = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
        resp = worker_client.post(path, content=body, headers=headers)
        return resp.status_code, resp.content

    monkeypatch.setattr(http_worker, "_CUSTOM_TRANSPORT_DISPATCHER", _asgi_bridge)
    monkeypatch.setenv("KRAKEN_WORKER_SECRET", shared_secret)
    monkeypatch.setenv("KRAKEN_REQUIRE_WORKER_SECRET", "1")

    # 1. Worker health check & HMAC rejection on unsigned / bad-signature calls
    wh = worker_client.get("/internal/v1/health")
    assert wh.status_code == 200
    assert wh.json()["hmacAuthEnabled"] is True

    bad_resp = worker_client.post(
        "/internal/v1/optimizer",
        content=b"{}",
        headers={"X-Kraken-Signature": "sha256=deadbeef"},
    )
    assert bad_resp.status_code == 401

    # 2. Baseline in-process optimizer solve
    monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
    monkeypatch.delenv("MODAL_TOKEN_SECRET", raising=False)
    monkeypatch.delenv("KRAKEN_WORKER_URL", raising=False)
    req_body = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "view": "ADJUSTED",
        "totalCapital": 160.0,
        "maxDeployedCollateral": 160.0,
        "maxTvar100M": 95.0,
        "maxTvar250M": 115.0,
    }
    local_solve = client.post("/api/optimizer/solve", json=req_body)
    assert local_solve.status_code == 200, local_solve.text

    # 3. Remote HTTP compute worker solve matches in-process numerically & reports worker capacity on /api/health
    monkeypatch.setenv("KRAKEN_WORKER_URL", "http://kraken-worker.internal:8001")
    monkeypatch.setenv("KRAKEN_WORKER_CPU_CORES", "32")
    monkeypatch.setenv("KRAKEN_WORKER_MEMORY_GB", "128")

    health_body = client.get("/api/health").json()
    assert health_body["optimizerCompute"] == {"cpuCores": 32, "memoryGb": 128}

    remote_solve = client.post("/api/optimizer/solve", json=req_body)
    assert remote_solve.status_code == 200, remote_solve.text
    assert remote_solve.json()["afterExpectedProfitM"] == pytest.approx(
        local_solve.json()["afterExpectedProfitM"], abs=1e-4
    )
    assert remote_solve.json()["afterTvar250M"] == pytest.approx(
        local_solve.json()["afterTvar250M"], abs=1e-4
    )

    # 4. Remote HTTP compute worker page-calc offload (Deal Analytics) matches in-process
    monkeypatch.setenv("KRAKEN_WORKER_PAGE_CALC", "0")
    local_da = client.get("/api/programmes/prog-farmers-us-27/deal-analytics")
    assert local_da.status_code == 200, local_da.text

    from app.services.deal_analytics_cache import clear_deal_analytics_cache

    clear_deal_analytics_cache()
    monkeypatch.setenv("KRAKEN_WORKER_PAGE_CALC", "1")
    remote_da = client.get("/api/programmes/prog-farmers-us-27/deal-analytics")
    assert remote_da.status_code == 200, remote_da.text
    assert remote_da.json()["views"]["ADJUSTED"]["programmeLine"]["expectedLoss"] == pytest.approx(
        local_da.json()["views"]["ADJUSTED"]["programmeLine"]["expectedLoss"], abs=1e-4
    )

    # 5. Anti-replay timestamp + nonce replay guard & gzip decompression-bomb (HTTP 413) protection
    import gzip
    import time
    from app.services.http_worker import compute_hmac_signature

    stale_ts = str(int(time.time()) - 900)
    stale_nonce = secrets.token_hex(16)
    stale_body = gzip.compress(b'{"operation":"solve"}')
    stale_sig = compute_hmac_signature(shared_secret, stale_body, timestamp=stale_ts, nonce=stale_nonce)
    replay_resp = worker_client.post(
        "/internal/v1/optimizer",
        content=stale_body,
        headers={
            "Content-Encoding": "gzip",
            "X-Kraken-Timestamp": stale_ts,
            "X-Kraken-Nonce": stale_nonce,
            "X-Kraken-Signature": stale_sig,
        },
    )
    assert replay_resp.status_code == 401
    assert replay_resp.headers["x-content-type-options"] == "nosniff"
    assert replay_resp.headers["x-frame-options"] == "DENY"

    # Intra-window replay of a validly signed fresh payload (same nonce within ±300s) MUST return 401
    fresh_ts = str(int(time.time()))
    reused_nonce = secrets.token_hex(16)
    tiny_body = gzip.compress(b"not-json")
    reused_sig = compute_hmac_signature(shared_secret, tiny_body, timestamp=fresh_ts, nonce=reused_nonce)
    replay_hdrs = {
        "Content-Encoding": "gzip",
        "X-Kraken-Timestamp": fresh_ts,
        "X-Kraken-Nonce": reused_nonce,
        "X-Kraken-Signature": reused_sig,
    }
    first_try = worker_client.post("/internal/v1/calc", content=tiny_body, headers=replay_hdrs)
    assert first_try.status_code == 400  # Passed HMAC + nonce gate; failed JSON unpack
    second_try = worker_client.post("/internal/v1/calc", content=tiny_body, headers=replay_hdrs)
    assert second_try.status_code == 401
    assert "Replayed" in second_try.json()["detail"]

    # Gzip bomb: 2 MB of spaces compresses to ~2 KB, exceeding 1 MB decompressed cap -> HTTP 413
    monkeypatch.setenv("KRAKEN_WORKER_MAX_DECOMPRESSED_MB", "1")
    bomb_body = gzip.compress(b"{" + (b" " * (2 * 1024 * 1024)) + b"}")
    bomb_ts = str(int(time.time()))
    bomb_nonce = secrets.token_hex(16)
    bomb_sig = compute_hmac_signature(shared_secret, bomb_body, timestamp=bomb_ts, nonce=bomb_nonce)
    bomb_resp = worker_client.post(
        "/internal/v1/optimizer",
        content=bomb_body,
        headers={
            "Content-Encoding": "gzip",
            "X-Kraken-Timestamp": bomb_ts,
            "X-Kraken-Nonce": bomb_nonce,
            "X-Kraken-Signature": bomb_sig,
        },
    )
    assert bomb_resp.status_code == 413


def test_appliance_lock_blocks_env_license_bypass_and_sso_and_cors_hardening(monkeypatch: pytest.MonkeyPatch):
    from datetime import timedelta
    from app.main import _cors_headers_for_origin
    from app.services import licensing

    licensing.reset_license_runtime_state(clear_db=True)
    try:
        # 1. APPLIANCE_LOCKED prevents env-var bypass of enforcement or public-key substitution
        monkeypatch.setattr(licensing, "APPLIANCE_LOCKED", True)
        rogue_seed = secrets.token_bytes(32)
        rogue_pub = ed25519_public_key_from_seed(rogue_seed).hex()
        rogue_token = issue_license_token(
            private_seed_hex=rogue_seed.hex(),
            customer="Self-Signed Attacker",
            license_id="lic-rogue",
            expires_at="2099-12-31T23:59:59Z",
        )
        bypass_env = {
            REQUIRE_LICENSE_ENV: "0",
            LICENSE_PUBLIC_KEY_ENV: rogue_pub,
            LICENSE_KEY_ENV: rogue_token,
        }
        assert licensing.is_license_enforced(bypass_env) is True
        assert licensing.resolve_public_key_bytes(bypass_env) == bytes.fromhex(
            licensing.DEFAULT_VENDOR_PUBLIC_KEY_HEX
        )
        ev = verify_license(bypass_env)
        assert ev.permitted is False
        assert ev.status == "INVALID_SIGNATURE"

        # 1b. Locked appliance fails closed (HTTP 503) when unauthenticated even WITH a valid license
        vendor_seed = secrets.token_bytes(32)
        vendor_pub = ed25519_public_key_from_seed(vendor_seed).hex()
        monkeypatch.setattr(licensing, "DEFAULT_VENDOR_PUBLIC_KEY_HEX", vendor_pub)
        valid_locked_tok = issue_license_token(
            private_seed_hex=vendor_seed.hex(),
            customer="Locked Carrier",
            license_id="lic-locked-1",
            expires_at="2099-12-31T23:59:59Z",
            max_seats=2,
            features=["live_weather"],
        )
        monkeypatch.setenv(LICENSE_KEY_ENV, valid_locked_tok)
        monkeypatch.setenv("KRAKEN_AUTH_MODE", "none")
        monkeypatch.delenv("KRAKEN_ALLOW_UNAUTHENTICATED_LAN", raising=False)

        locked_unauth = client.get("/api/contracts")
        assert locked_unauth.status_code == 503
        st_unauth = client.get("/api/system/deployment-status").json()
        assert st_unauth["status"] == "auth_unconfigured"
        assert st_unauth["authConfigured"] is False

        # Restore unlocked mode for CORS tests
        monkeypatch.setattr(licensing, "APPLIANCE_LOCKED", False)

        # 2. Strict CORS_ALLOW_ORIGINS never reflects untrusted origins on 500 error responses
        monkeypatch.setenv("CORS_ALLOW_ORIGINS", "https://kraken.carrier.com,https://uw.carrier.com")
        ok_cors = _cors_headers_for_origin("https://kraken.carrier.com")
        assert ok_cors["Access-Control-Allow-Origin"] == "https://kraken.carrier.com"
        assert ok_cors["Access-Control-Allow-Credentials"] == "true"

        bad_cors = _cors_headers_for_origin("https://evil-attacker.example")
        assert "Access-Control-Allow-Origin" not in bad_cors

        # 3. Trusted-proxy SSO auth mode fails closed without proxy secret/CIDR and rejects spoofed headers
        monkeypatch.setenv(REQUIRE_LICENSE_ENV, "1")
        monkeypatch.setenv(LICENSE_PUBLIC_KEY_ENV, vendor_pub)
        monkeypatch.setenv("KRAKEN_AUTH_MODE", "trusted_proxy")
        monkeypatch.setenv("KRAKEN_AUTH_USER_HEADER", "X-Auth-Request-User")
        monkeypatch.delenv("KRAKEN_AUTH_PROXY_SECRET", raising=False)
        monkeypatch.delenv("KRAKEN_TRUSTED_PROXY_CIDRS", raising=False)

        no_anchor = client.get("/api/contracts", headers={"X-Auth-Request-User": "alice@carrier.com"})
        assert no_anchor.status_code == 503

        proxy_secret = "proxy-trust-secret-8f4e2a1c9b7d6e5f"
        monkeypatch.setenv("KRAKEN_AUTH_PROXY_SECRET", proxy_secret)

        # Spoofed SSO header without proxy secret -> 401
        spoofed = client.get("/api/contracts", headers={"X-Auth-Request-User": "ceo@carrier.com"})
        assert spoofed.status_code == 401

        # Missing SSO user header even with proxy secret -> 401
        missing_user = client.get("/api/contracts", headers={"X-Kraken-Proxy-Secret": proxy_secret})
        assert missing_user.status_code == 401

        # 4. Seat cap (maxSeats=2) and feature-flag gating (features=["live_weather"]) enforced live
        h_alice = {"X-Kraken-Proxy-Secret": proxy_secret, "X-Auth-Request-User": "alice@carrier.com"}
        h_bob = {"X-Kraken-Proxy-Secret": proxy_secret, "X-Auth-Request-User": "bob@carrier.com"}
        h_charlie = {"X-Kraken-Proxy-Secret": proxy_secret, "X-Auth-Request-User": "charlie@carrier.com"}

        assert client.get("/api/contracts", headers=h_alice).status_code == 200
        assert client.get("/api/contracts", headers=h_bob).status_code == 200
        assert client.get("/api/contracts", headers=h_alice).status_code == 200

        # 3rd unique SSO user exceeds maxSeats=2 -> 403 SEAT_LIMIT_REACHED
        third_seat = client.get("/api/contracts", headers=h_charlie)
        assert third_seat.status_code == 403
        assert third_seat.json()["licenseStatus"] == "SEAT_LIMIT_REACHED"

        probe = client.get("/api/system/deployment-status").json()
        assert probe["status"] == "ok"
        assert probe["authMode"] == "trusted_proxy"
        assert probe["authConfigured"] is True
        assert probe["usage"]["activeSeats"] == 2

        # Unlicensed feature route (/api/optimizer/* when only live_weather is licensed) -> 403 FEATURE_NOT_LICENSED
        feat_blocked = client.post("/api/optimizer/solve", json={}, headers=h_alice)
        assert feat_blocked.status_code == 403
        assert feat_blocked.json()["licenseStatus"] == "FEATURE_NOT_LICENSED"

        # 5. Monotonic server clock-rollback protection blocks backward clock tampering
        licensing.reset_license_runtime_state(clear_db=True)
        t_high = datetime(2028, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        t_rolled_back = t_high - timedelta(hours=2)
        env_clk = {
            REQUIRE_LICENSE_ENV: "1",
            LICENSE_PUBLIC_KEY_ENV: vendor_pub,
            LICENSE_KEY_ENV: valid_locked_tok,
        }
        ev_hi = verify_license(env_clk, now=t_high, check_clock_hwm=True)
        assert ev_hi.permitted is True
        ev_rb = verify_license(env_clk, now=t_rolled_back, check_clock_hwm=True)
        assert ev_rb.permitted is False
        assert ev_rb.status == "CLOCK_ROLLBACK"
    finally:
        licensing.reset_license_runtime_state(clear_db=True)
