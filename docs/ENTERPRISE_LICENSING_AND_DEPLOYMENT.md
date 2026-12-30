# Kraken Enterprise Distribution, Licensing & S&P 500 Governance Guide

This document explains:
1. **How you (the IP owner / licensor) package and license Kraken to external reinsurance firms without ever distributing source code.**
2. **How a customer's IT team installs and operates Kraken internally — either On-Premise or inside their corporate AWS / Microsoft Azure / Google Cloud VPC (no Kubernetes and no Modal required).**
3. **How the architecture satisfies S&P 500 InfoSec, SOC 2, CIS Container, and M&A Technical Due-Diligence governance requirements.**

---

## 1. Closed-Source Delivery Model (How Licensees Run Kraken Without Source Code)

Licensees **never** receive git access, `.rs` Rust files, `.ts`/`.tsx` React files, or `.py` Python source files.

Instead, your release pipeline (`deploy/enterprise/package_release.sh`) builds **two closed-source binary OCI container images** and a **4-file plain configuration folder** (`deploy/customer-bundle/`):

| Artifact | Shipped to Customer? | Contents |
| :--- | :--- | :--- |
| **`kraken-appliance:<version>`** (`Dockerfile.appliance`) | **Yes** (compiled binary container) | Compiled & stripped Rust PyO3 kernel (`roaring_lion_engine*.so`), Cython-compiled native C-extension `.so` binaries (`backend/scripts/compile_appliance.py`) for all proprietary pricing, optimizer, exposure, adapter, and licensing modules, `-OO` docstring-stripped ASGI wiring bytecode, and Alembic SQL schema migrations. **Zero `.rs`, `.c`, or `.py` source files.** Runs as non-root `UID 10001` with `APPLIANCE_LOCKED=True` + the vendor's Ed25519 public key compiled directly into the native `.so` binary so env vars can never disable licensing or spoof the key. |
| **`kraken-web:<version>`** (`frontend/Dockerfile.appliance`) | **Yes** (compiled web container) | Minified static JS/CSS bundle compiled with `--sourcemap false` (no `.ts`/`.tsx` source maps) served by unprivileged Nginx (`UID 101`, port `8080`, `server_tokens off`, security headers). |
| **`deploy/customer-bundle/`** | **Yes** (4 config files) | `docker-compose.onprem.yml`, `docker-compose.cloud.yml`, `.env.example`, and `install.sh`. |
| **`KRL1.<payload>.<sig>`** | **Yes** (per-client signed string) | Offline Ed25519 cryptographically signed license certificate pasted into the customer's `.env` as `KRAKEN_LICENSE_KEY=...`. |
| **Git repo + Ed25519 Private Seed** | **NEVER** (Vendor-only IP) | Held strictly by the IP owner / acquirer. |

### Step-by-Step Vendor Workflow (Issuing a Release & License)

1. **Generate your offline Ed25519 vendor signing keypair (once, store private seed in hardware vault / 1Password):**
   ```bash
   python backend/scripts/issue_license.py --generate-keypair
   ```
   - Save `privateSeedHex_KEEP_OFFLINE_SECRET` offline (**never** commit to git or ship in containers).
   - Pass `publicKeyHex_EMBED_IN_APPLIANCE` at appliance build time (or set `DEFAULT_VENDOR_PUBLIC_KEY_HEX` in `backend/app/services/licensing.py`).

2. **Build & audit the closed-source binary containers:**
   ```bash
   KRAKEN_VENDOR_PUBLIC_KEY="<64-char-public-key-hex>" \
   EXPORT_OFFLINE_TAR=1 \
   ./deploy/enterprise/package_release.sh 2027.1
   ```
   `package_release.sh` automatically runs an IP & security gate against the built image verifying:
   - Container runs as non-root `UID 10001`.
   - Zero non-empty `.py` source files exist under `/app/backend/app`.
   - `issue_license.py` and `compile_appliance.py` do **not** exist inside the customer image.

3. **Mint a per-customer license certificate (`KRL1...`):**
   ```bash
   python backend/scripts/issue_license.py --sign \
     --private-key "<64-char-private-seed-hex>" \
     --customer "Arch Reinsurance Ltd." \
     --license-id "lic-arch-2027-001" \
     --expires "2028-01-31T23:59:59Z" \
     --grace-days 14 \
     --max-programmes 500 \
     --max-seats 40 \
     --modes onprem,enterprise_cloud
   ```
   - Verified **100% offline** in `<0.5 ms` via pure RFC 8032 Ed25519 (`backend/app/services/licensing.py`) — zero external "phone-home" network egress required.
   - Includes a configurable **renewal grace window** (`graceDays`, default 14 days) where status reports `GRACE_PERIOD` so a carrier is never abruptly locked out mid-1/1 renewal over wire-transfer timing, followed by clean HTTP `403` enforcement once past grace.

---

## 2. How Customer IT Deploys Kraken Internally (Zero Kubernetes Required)

The customer's sysadmin receives `dist/customer-release-2027.1/` (plus either pull access to your private container registry or `kraken-images-2027.1.tar.gz` for air-gapped networks):

### Option A — On-Premise Bare-Metal / Internal VM (`KRAKEN_DEPLOYMENT_PROFILE=onprem`)
Best for a dedicated 32–48 core AMD EPYC server with 128–384 GB DDR5 RAM and NVMe SSDs serving ~40 users and ~500 property clients:
```bash
cp .env.example .env
# Edit .env: set KRAKEN_LICENSE_KEY, POSTGRES_PASSWORD, CORS_ALLOW_ORIGINS
./install.sh onprem kraken-images-2027.1.tar.gz
```
What `KRAKEN_DEPLOYMENT_PROFILE=onprem` (`backend/app/services/runtime_profile.py`) automatically configures:
- Auto-detects host CPU cores and physical/cgroup RAM.
- Scales concurrent heavy evaluations (`heavy_eval` bounded semaphore up to 16 parallel walks on 256–384 GB RAM) and **disables** `malloc_trim` heap thrashing.
- Expands the in-RAM YELT cache (`512` tables ≈ all 500 clients warm in RAM) and Deal Analytics LRU cache (`1,024` entries).
- Expands the PostgreSQL SQLAlchemy pool (`pool_size=24`, `max_overflow=36`) and tunes bundled PostgreSQL 16 (`shared_buffers=8GB`, `effective_cache_size=32GB`).

### Option B — Corporate Cloud VPC on AWS / Azure / GCP (`KRAKEN_DEPLOYMENT_PROFILE=enterprise_cloud`)
Best when the carrier runs Managed PostgreSQL (**AWS RDS / Aurora**, **Azure Database for PostgreSQL**, **GCP Cloud SQL**) and wants dedicated compute workers on **AWS EC2 / ECS**, **Azure VMs / Azure Container Apps**, or **GCP Compute Engine / Cloud Run** — with **zero Modal dependency**:
```bash
cp .env.example .env
# Edit .env: set DATABASE_URL (RDS/Azure/CloudSQL), KRAKEN_LICENSE_KEY, KRAKEN_WORKER_SECRET
./install.sh cloud
```
How the multi-tier cloud topology works:
- **`api`** (`KRAKEN_ROLE=api`) handles all 40 interactive users, CMS, Burn & Claims, Exposure Map, and fast single-deal DAG evaluations. **Scaling rule:** Keep `api` at **1 vertically scaled instance** (GIL-free Rust `py.allow_threads` + `heavy_eval` semaphore scales across 32–48 cores while keeping in-process YELT and Deal Analytics caches 100% coherent across users) and scale **`worker` horizontally** (`KRAKEN_WORKER_REPLICAS=2..N`).
- **`worker`** (`KRAKEN_ROLE=worker`, horizontally scalable stateless replicas from the **exact same `kraken-appliance` image**) runs `app.worker_app:worker_app` on internal port `8001`.
- `api` dispatches heavy Optimizer / Frontier sweeps (and optional page rollups when `KRAKEN_WORKER_PAGE_CALC=1`) to `KRAKEN_WORKER_URL` over gzip-compressed JSON authenticated via **timestamped constant-time HMAC-SHA256 (`X-Kraken-Timestamp` + `X-Kraken-Signature`)** with anti-replay skew checks and streaming gzip-bomb size caps (`backend/app/services/http_worker.py`).

### Option C — Developer / Demo Cloud (`KRAKEN_DEPLOYMENT_PROFILE=starter_cloud`, Default)
When `KRAKEN_DEPLOYMENT_PROFILE` is unset, Kraken preserves the lightweight 1 vCPU / 2 GB baseline (`pool_size=5`, `YELT_CACHE_MAX=6`, single-flight `heavy_eval` with `malloc_trim`, and optional Modal offload when `MODAL_TOKEN_ID` + `MODAL_TOKEN_SECRET` are present).

---

## 3. S&P 500 InfoSec, Governance & M&A Due-Diligence Checklist

| Governance Domain | Implementation in Kraken | Verification Path |
| :--- | :--- | :--- |
| **Non-Root Containers (CIS Benchmark)** | Appliance API/Worker runs as `UID 10001:10001` (`kraken`); Web runs as `UID 101:101`; Compose sets `no-new-privileges:true`. | `Dockerfile.appliance`, `frontend/Dockerfile.appliance`, `package_release.sh` |
| **Tamper-Resistant Offline Licensing & Entitlements** | Compiled appliance bakes `APPLIANCE_LOCKED=True` and the 32-byte Ed25519 public key into the `.so` binary (ignoring env overrides), persists a monotonic UTC clock high-water mark (`CLOCK_ROLLBACK` defense), enforces `maxProgrammes` centrally across all creation/ILW/renewal/intake paths, gates licensed `features`, and enforces rolling 30-day `maxSeats` across verified SSO users. | `backend/app/services/licensing.py`, `backend/app/services/contracts.py`, `Dockerfile.appliance` |
| **Zero Mandatory External Egress** | Pricing, simulation, optimizer, exposure physics, and Ed25519 license verification run 100% offline inside the customer perimeter. External AI/weather calls are strictly opt-in. | `backend/app/services/licensing.py` |
| **Fail-Closed Enterprise SSO Identity** | Locked customer appliances fail closed (`HTTP 503`) until configured. `KRAKEN_AUTH_MODE=trusted_proxy` requires a constant-time shared `KRAKEN_AUTH_PROXY_SECRET` (`X-Kraken-Proxy-Secret`) and/or socket-peer `KRAKEN_TRUSTED_PROXY_CIDRS` so client-supplied headers can never spoof Entra ID / Okta / ALB OIDC identities. | `backend/app/main.py` (`enterprise_governance_middleware`) |
| **Zero Pickle & Nonce Anti-Replay / Gzip-Bomb Defense** | Internal `api` ↔ `worker` transport uses strict JSON + base64 byte buffers (`Parquet`/`NPZ`), timestamped + per-request nonce (`X-Kraken-Nonce`) HMAC-SHA256 signing backed by a bounded TTL `NonceReplayGuard` (blocks intra-window replays), streaming decompression caps (`HTTP 413`), and independent worker concurrency bounds — never Python `pickle`. | `backend/app/services/http_worker.py`, `backend/app/worker_app.py` |
| **Supply-Chain SBOM & CVE Scanning** | `package_release.sh` generates CycloneDX SBOMs (`syft`) and Trivy HIGH/CRITICAL CVE reports (`REQUIRE_SECURITY_SCAN=1` enforces a hard gate). | `deploy/enterprise/package_release.sh` |
| **HTTP Security & SIEM Correlation** | Every API response sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security` (under HTTPS / `KRAKEN_ENABLE_HSTS=1`), and `X-Request-ID`. OpenAPI `/docs` disabled via `KRAKEN_DISABLE_OPENAPI_DOCS=1`. | `backend/app/main.py` (`enterprise_governance_middleware`) |
| **Automatic Secret & License Redaction** | Response middleware and log scrubber mask API keys, DB URLs, worker secrets, and `KRL1.*` license tokens across all JSON payloads and error traces. | `backend/app/services/secret_redaction.py` |
| **Actuarial & SOX Audit Trail** | Every bind, pricing run, rollup, optimizer solve, and assumption edit writes an immutable SHA-256 content-hashed `LineageManifestRecord` with actor identity, IP, and before/after diffs; contract writes enforce optimistic concurrency (`HTTP 409`). | `backend/app/services/lineage.py`, `backend/app/db/models.py` |
| **Operational Readiness Probe** | `GET /api/health` (liveness) and `GET /api/system/deployment-status` (active profile, compute mode, DB dialect, hardware limits, and redacted license entitlement status). | `backend/app/main.py` |
