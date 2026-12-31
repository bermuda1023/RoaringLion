# Kraken Enterprise Distribution, Licensing & S&P 500 Governance Guide

This document explains:
1. **How you (the IP owner / licensor) package and license Kraken to external reinsurance firms without ever distributing source code.**
2. **How a customer's IT team installs and operates Kraken internally — either On-Premise or inside their corporate AWS / Microsoft Azure / Google Cloud VPC (no Kubernetes and no Modal required).**
3. **How the architecture satisfies S&P 500 InfoSec, SOC 2, CIS Container, and M&A Technical Due-Diligence governance requirements.**

---

## 1. Closed-Source Delivery Model (How Licensees Run Kraken Without Source Code)

Licensees **never** receive git access, `.rs` Rust files, `.ts`/`.tsx` React files, or `.py` Python source files.

Instead, your release pipeline (`deploy/enterprise/package_release.sh`) builds **two closed-source binary OCI container images** and a **5-file plain configuration folder** (`deploy/customer-bundle/`):

| Artifact | Shipped to Customer? | Contents |
| :--- | :--- | :--- |
| **`kraken-appliance:<version>`** (`Dockerfile.appliance`) | **Yes** (compiled binary container) | Compiled & stripped Rust PyO3 kernel (`roaring_lion_engine*.so`), Cython-compiled native C-extension `.so` binaries (`backend/scripts/compile_appliance.py`) for all proprietary pricing, optimizer, exposure, adapter, and licensing modules, `-OO` docstring-stripped ASGI wiring bytecode, and Alembic SQL schema migrations. **Zero `.rs`, `.c`, or `.py` source files.** Runs as non-root `UID 10001` with `APPLIANCE_LOCKED=True` + the vendor's Ed25519 public key compiled directly into the native `.so` binary so env vars can never disable licensing or spoof the key. |
| **`kraken-web:<version>`** (`frontend/Dockerfile.appliance`) | **Yes** (compiled web container) | Minified static JS/CSS bundle compiled with `--sourcemap false` (no `.ts`/`.tsx` source maps) served by unprivileged Nginx (`UID 101`, port `8080`, `server_tokens off`, security headers including a Content-Security-Policy; removes caller-supplied identity headers before proxying to the API). |
| **`deploy/customer-bundle/`** | **Yes** (5 config files) | `docker-compose.onprem.yml`, `docker-compose.cloud.yml`, `.env.example`, `install.sh`, and `nginx.sso-auth-request.conf.example` (SSO layout B below). This document ships in the same folder. |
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
Best for a dedicated **32–48 core AMD EPYC (12-channel DDR5)** server with **384–512 GB DDR5 ECC RAM** (128 GB minimum for regional books; 384–512 GB recommended for 500 state-level + SCS programmes), dual PCIe Gen4/Gen5 NVMe SSDs, and a 10 GbE link to internal RMS RDM / Touchstone SQL Servers serving ~40 concurrent underwriters:
```bash
cp .env.example .env
# Edit .env: set KRAKEN_LICENSE_KEY, POSTGRES_PASSWORD, CORS_ALLOW_ORIGINS, KRAKEN_AUTH_PROXY_SECRET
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
- **`api`** (`KRAKEN_ROLE=api`) handles all 40 interactive users, CMS, Burn & Claims, Exposure Map, and fast single-deal DAG evaluations. **Sizing & Scaling rule:** Keep `api` at **1 vertically scaled memory-optimized instance** — e.g. AWS `r7a.12xlarge` (48 vCPU / 384 GB RAM), Azure `Standard_E48ads_v5`, or GCP `n2d-highmem-48` — so GIL-free Rust `py.allow_threads` + `heavy_eval` scales across cores while keeping all 500 state-level YELTs and Deal Analytics caches 100% coherent across users. Scale **`worker` horizontally** (`KRAKEN_WORKER_REPLICAS=2..4`) on compute-optimized instances (e.g. AWS `c7a.8xlarge` / `c7a.16xlarge`).
- **`worker`** (`KRAKEN_ROLE=worker`, horizontally scalable stateless replicas from the **exact same `kraken-appliance` image**) runs `app.worker_app:worker_app` on internal port `8001`.
- **Shared Read-Only Parquet Mount (`KRAKEN_WORKER_USE_SHARED_STORAGE=1`):** Mount the shared Parquet directory read-only (`/data:ro` via AWS EFS / FSx for Lustre, Azure Files, GCP Filestore, or NFS) onto workers so `api` sends ~300-byte content-hashed path references instead of shipping hundreds of MB of raw state-level SCS Parquet bytes over HTTP (strictly validated against path traversal and cached in each worker's bounded in-RAM LRU). Falls back transparently to inline zstd Parquet bytes for unsaved/transient YELTs.
- `api` dispatches heavy Optimizer / Frontier sweeps (and optional page rollups when `KRAKEN_WORKER_PAGE_CALC=1`) to `KRAKEN_WORKER_URL` over gzip-compressed JSON authenticated via **timestamped + nonce-bound constant-time HMAC-SHA256 (`X-Kraken-Timestamp` + `X-Kraken-Nonce` + `X-Kraken-Signature`)** backed by a bounded TTL `NonceReplayGuard` (defeating both cross-window and intra-window replays) and streaming gzip-bomb size caps (`HTTP 413`, `backend/app/services/http_worker.py`).

### Option C — Developer / Demo Cloud (`KRAKEN_DEPLOYMENT_PROFILE=starter_cloud`, Default)
When `KRAKEN_DEPLOYMENT_PROFILE` is unset, Kraken preserves the lightweight 1 vCPU / 2 GB baseline (`pool_size=5`, `YELT_CACHE_MAX=6`, single-flight `heavy_eval` with `malloc_trim`, and optional Modal offload when `MODAL_TOKEN_ID` + `MODAL_TOKEN_SECRET` are present).

### Single Sign-On Layouts (`KRAKEN_AUTH_MODE=trusted_proxy`)

The API believes an identity header only when the same request also carries `X-Kraken-Proxy-Secret` equal to `KRAKEN_AUTH_PROXY_SECRET`. One rule decides every layout: **the hop that connects to the API must be the hop that sets both headers**, and it must first delete any copy the caller sent. The API reads the user from the one header named in `KRAKEN_AUTH_USER_HEADER` (default `X-Auth-Request-User`) and from no other header.

The bundled `web` container is not that hop by default. It serves the UI and removes `X-Kraken-Proxy-Secret`, `X-Auth-Request-*`, `X-Forwarded-User` / `-Email` / `-Groups` / `-Preferred-Username`, `X-Remote-User` and `Remote-User` from every request it passes to the API. API keys pass through unchanged.

**Upgrade note.** In earlier releases a gateway that only fronted the web port (`8080`) could pass the identity through the web container. That no longer works: every API call answers `401`. Before upgrading, move to layout A or B. Also check two settings: `KRAKEN_AUTH_PROXY_SECRET` must be set (an address list in `KRAKEN_TRUSTED_PROXY_CIDRS` alone now answers `503`), and if your gateway sends the user in `X-Forwarded-User` or `X-Auth-Request-Email`, set `KRAKEN_AUTH_USER_HEADER` to that name.

**A. The gateway sends `/api` straight to the API (recommended).**
```text
browser ──TLS──> SSO gateway ──/api/*──────────> api  (KRAKEN_API_BIND:KRAKEN_API_PORT, default 127.0.0.1:8000)
                             └─everything else─> web  (KRAKEN_HTTP_PORT, default 8080, static UI only)
```
The gateway checks the user's session, deletes any identity header the browser sent, then sets the identity header and the secret on `/api` requests. Example for an nginx gateway in front of oauth2-proxy:
```nginx
location /api/ {
    auth_request /oauth2/auth;
    auth_request_set $kraken_user $upstream_http_x_auth_request_user;
    proxy_set_header X-Auth-Request-User   $kraken_user;   # replaces whatever the caller sent
    proxy_set_header X-Kraken-Proxy-Secret "<value of KRAKEN_AUTH_PROXY_SECRET>";
    proxy_pass http://<kraken-host>:8000;
    client_max_body_size 512m;
    proxy_read_timeout 600s;
}
location / {
    auth_request /oauth2/auth;
    proxy_pass http://<kraken-host>:8080;
}
```
Set `KRAKEN_API_BIND` to an internal address when the gateway runs on another host, and firewall that port to the gateway.

**B. The bundled nginx does the SSO check itself (`auth_request`).**
```text
browser ──TLS──> load balancer ──> web :8080 ──(asks oauth2-proxy: is this user signed in?)──> api
```
Copy `nginx.sso-auth-request.conf.example` (in this folder) to `nginx.sso.conf`, set the oauth2-proxy address and the secret in it, and mount it over the default config of the `web` service in the compose file:
```yaml
    volumes:
      - ./nginx.sso.conf:/etc/nginx/conf.d/default.conf:ro
```
In this layout nginx is the hop that talks to the API: it clears caller headers, takes the user only from the SSO service's answer, and adds the secret. Service API-key clients with no browser session should call the API port from layout A.

For both layouts `KRAKEN_TRUSTED_PROXY_CIDRS` is an extra check on top of the secret, never a replacement, because the address the API sees can be the Docker bridge for every caller.

---

## 3. S&P 500 InfoSec, Governance & M&A Due-Diligence Checklist

| Governance Domain | Implementation in Kraken | Verification Path |
| :--- | :--- | :--- |
| **Non-Root Containers (CIS Benchmark)** | Appliance API/Worker runs as `UID 10001:10001` (`kraken`); Web runs as `UID 101:101`; Compose sets `no-new-privileges:true`. | `Dockerfile.appliance`, `frontend/Dockerfile.appliance`, `package_release.sh` |
| **Tamper-Resistant Offline Licensing & Entitlements** | Compiled appliance bakes `APPLIANCE_LOCKED=True` and the 32-byte Ed25519 public key into the `.so` binary (ignoring env overrides), persists a monotonic UTC clock high-water mark (`CLOCK_ROLLBACK` defense), enforces `maxProgrammes` centrally across all creation/ILW/renewal/intake paths, gates licensed `features`, and enforces rolling 30-day `maxSeats` across verified SSO users. | `backend/app/services/licensing.py`, `backend/app/services/contracts.py`, `Dockerfile.appliance` |
| **Zero Mandatory External Egress** | Pricing, simulation, optimizer, exposure physics, and Ed25519 license verification run 100% offline inside the customer perimeter. External AI/weather calls are strictly opt-in. | `backend/app/services/licensing.py` |
| **Fail-Closed Enterprise SSO Identity** | Every build fails closed (`HTTP 503`) until an auth mode is configured; an unknown `KRAKEN_AUTH_MODE` value also answers `503`. `KRAKEN_AUTH_MODE=trusted_proxy` requires a constant-time shared `KRAKEN_AUTH_PROXY_SECRET` (`X-Kraken-Proxy-Secret`), optionally narrowed by socket-peer `KRAKEN_TRUSTED_PROXY_CIDRS`; an address list with no secret answers `503`. The user is read from the one header named in `KRAKEN_AUTH_USER_HEADER` and from no other. The hop that connects to the API (the customer's SSO gateway, or the bundled Nginx running the `auth_request` config) must set the identity header and the secret; the bundled `web` Nginx removes caller-supplied identity headers and the secret, so a browser cannot pass its own. | `backend/app/main.py` (`enterprise_governance_middleware`), `frontend/nginx.appliance.conf` |
| **Zero Pickle & Nonce Anti-Replay / Gzip-Bomb Defense** | Internal `api` ↔ `worker` transport uses strict JSON + base64 byte buffers (`Parquet`/`NPZ`), timestamped + per-request nonce (`X-Kraken-Nonce`) HMAC-SHA256 signing backed by a bounded TTL `NonceReplayGuard` (blocks intra-window replays), streaming decompression caps (`HTTP 413`), and independent worker concurrency bounds — never Python `pickle`. | `backend/app/services/http_worker.py`, `backend/app/worker_app.py` |
| **Supply-Chain SBOM & CVE Scanning** | `package_release.sh` generates CycloneDX SBOMs (`syft`) and Trivy HIGH/CRITICAL CVE reports (`REQUIRE_SECURITY_SCAN=1` enforces a hard gate). | `deploy/enterprise/package_release.sh` |
| **HTTP Security & SIEM Correlation** | Every API response sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security` (under HTTPS / `KRAKEN_ENABLE_HSTS=1`), and `X-Request-ID`. The web container sets the same headers on the static UI plus a `Content-Security-Policy` (scripts from the app's own origin only, no inline script, `frame-ancestors 'none'`); it still allows Google Fonts, Mapbox and the public satellite/radar tile hosts the map uses. OpenAPI `/docs` disabled via `KRAKEN_DISABLE_OPENAPI_DOCS=1`. | `backend/app/main.py` (`enterprise_governance_middleware`), `frontend/nginx.appliance.conf` |
| **Automatic Secret & License Redaction** | Response middleware and log scrubber mask API keys, DB URLs, worker secrets, and `KRL1.*` license tokens across all JSON payloads and error traces. | `backend/app/services/secret_redaction.py` |
| **Actuarial & SOX Audit Trail** | Every bind, pricing run, rollup, optimizer solve, and assumption edit writes an immutable SHA-256 content-hashed `LineageManifestRecord` with actor identity, IP, and before/after diffs; contract writes enforce optimistic concurrency (`HTTP 409`). | `backend/app/services/lineage.py`, `backend/app/db/models.py` |
| **Operational Readiness Probe** | `GET /api/health` (liveness) and `GET /api/system/deployment-status` (active profile, compute mode, DB dialect, hardware limits, and redacted license entitlement status). | `backend/app/main.py` |

---

## 4. License Entitlements, Feature Gating & Readiness Diagnostics

Every `KRL1.<payload>.<sig>` certificate enforces four runtime controls offline with zero external network calls:

1. **Feature Route Gating (`features` claim):** Passing `--features all` (default) unlocks every module. Restricting `features` gates specific API route families (`HTTP 403` with `licenseStatus: "FEATURE_NOT_LICENSED"`):
   - `optimizer` → `/api/optimizer/*`
   - `live_weather` → `/api/live/*`, `/api/exposure/live-weather/*`, `/api/live-weather/*`, and `/api/exposure/overlays/{live-storms,recon,wildfire,flood}`
   - `shadow_revaluation` → `/api/cat-models/book-revaluation`
   - `cat_model_api` → `/api/cat-models/*`, `/api/model-runs/*`, `/api/settings/cat-model-connections*`, `/api/programmes/*/model-recipe/execute`, and `/api/program-changes/*/rerun`
   - Core underwriting routes (Programs, Burn & Claims, Structuring Studio, Portfolio Returns, Exposure Map, Exports) remain accessible under any valid license.
2. **Central Programme Cap (`maxProgrammes` claim):** Enforced centrally inside `ContractStore.create_contract` and `enforce_programme_cap`, covering every creation path (`/api/contracts`, `/api/ilw/promote`, `/api/contracts/{id}/renew`, and `/api/submissions/{id}/confirm`). Exceeding the cap returns `HTTP 403` (`PROGRAMME_CAP_REACHED`).
3. **Rolling 30-Day Active Seat Cap (`maxSeats` claim):** Under `KRAKEN_AUTH_MODE=trusted_proxy`, verified SSO user identities are tracked in a rolling 30-day window (`SEAT_WINDOW_DAYS = 30`, persisted in `DeskPreferenceRecord`). New users beyond `maxSeats` receive `HTTP 403` (`SEAT_LIMIT_REACHED`).
4. **Monotonic Clock-Rollback Defense (`CLOCK_ROLLBACK`):** A UTC high-water mark is persisted in `DeskPreferenceRecord` with a 15-minute benign NTP drift tolerance (`CLOCK_ROLLBACK_TOLERANCE_S = 900`). Rolling a server's clock back beyond 15 minutes fails closed with `HTTP 403` (`CLOCK_ROLLBACK`).

### Readiness Endpoint (`GET /api/system/deployment-status`)
Exempt from license/auth blocking so load balancers and SIEM monitors can always inspect appliance state without leaking secrets. Its top-level `status` reports:
- `"ok"` — license is `VALID` / `GRACE_PERIOD` (or dev unenforced) **and** authentication posture is properly configured.
- `"license_blocked"` — license is `MISSING`, `INVALID_FORMAT`, `INVALID_SIGNATURE`, `EXPIRED`, `CLOCK_ROLLBACK`, or `MODE_NOT_PERMITTED`.
- `"auth_unconfigured"` — `APPLIANCE_LOCKED=True` with no valid proxy trust (non-placeholder `KRAKEN_AUTH_PROXY_SECRET`), no valid non-expired `KRAKEN_API_KEYS_JSON` / `KRAKEN_API_KEYS_FILE`, and `KRAKEN_ALLOW_UNAUTHENTICATED_LAN` off; or `KRAKEN_AUTH_MODE=trusted_proxy` / `api_key` missing its required credentials. The bundled `web` Nginx container (`docker-compose.onprem.yml` / `docker-compose.cloud.yml`) serves the UI only: it removes identity headers and `X-Kraken-Proxy-Secret` from every request, so an SSO gateway that only fronts port `8080` gets `401` on API calls. Either route `/api/*` from the gateway straight to the API port (`KRAKEN_API_BIND:KRAKEN_API_PORT`, default `127.0.0.1:8000`) and have the gateway set the identity header and the secret, or mount the `auth_request` config (`nginx.sso-auth-request.conf.example`) so the bundled Nginx does the SSO check and sets them itself. Always set `KRAKEN_AUTH_PROXY_SECRET`; Docker bridge CIDRs alone are not enough.

---

## 5. Enterprise Environment Variable Reference

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `KRAKEN_DEPLOYMENT_PROFILE` | `starter_cloud` | `starter_cloud` (2 GB baseline), `onprem` (high-RAM bare-metal/VM), or `enterprise_cloud` (managed DB + HTTP workers). |
| `KRAKEN_HOST_CPU_CORES` / `KRAKEN_HOST_MEMORY_GB` | Auto-detected | Optional container/host CPU and GiB RAM overrides for runtime sizing. |
| `KRAKEN_HEAVY_CONCURRENCY` / `RAYON_NUM_THREADS` | Profile-scaled | Bounds concurrent heavy evaluations (`heavy_eval` / worker semaphore) and Rust Rayon threads per evaluation. |
| `KRAKEN_YELT_CACHE_MAX` / `KRAKEN_DEAL_ANALYTICS_CACHE_MAX` | Profile-scaled | Max in-RAM YELT tables (`6` → `512`) and Deal Analytics LRU entries (`64` → `1024`). |
| `KRAKEN_DB_POOL_SIZE` / `KRAKEN_DB_MAX_OVERFLOW` | Profile-scaled | PostgreSQL SQLAlchemy pool bounds (`5+5` starter, `24+36` onprem, `20+30` enterprise_cloud). |
| `KRAKEN_TRIM_MEMORY` | Profile-scaled | Forces glibc `malloc_trim` after heavy evals (`true` on `<8 GB`, `false` on high-RAM `onprem`/`enterprise_cloud`). |
| `KRAKEN_LICENSE_KEY` | *(required in appliance)* | Signed offline Ed25519 certificate `KRL1.<payload>.<signature>`. |
| `KRAKEN_REQUIRE_LICENSE` | `0` (forced `1` in appliance) | Enables license verification in non-appliance builds (`APPLIANCE_LOCKED=True` ignores overrides). |
| `KRAKEN_AUTH_MODE` | *(unset)* (`trusted_proxy` in customer bundle, Helm chart and ECS task) | Set `trusted_proxy` for Entra ID / Okta / OIDC reverse-proxy SSO, or `api_key` for headless service-key engine operation (`/api/v1/*`). Unset or `none` answers `HTTP 503` on every data route unless `KRAKEN_DEV_NO_AUTH` or `KRAKEN_ALLOW_UNAUTHENTICATED_LAN` is set; an unknown value always answers `503`. |
| `KRAKEN_DEV_NO_AUTH` | `0` | Developer flag for source builds only: `1` serves with no login (local development, tests, the public synthetic-data demo). Ignored by locked appliances. Never set it where client data is held. |
| `KRAKEN_API_KEYS_FILE` / `KRAKEN_API_KEYS_JSON` | *(unset)* | Scoped SHA-256 service API keys (`read`, `compute`, `write`, `admin`) for `KRAKEN_AUTH_MODE=api_key` or hybrid SSO + programmatic access. |
| `KRAKEN_AUTH_USER_HEADER` | `X-Auth-Request-User` | Header injected by the trusted SSO reverse proxy carrying the authenticated user identity. It is the only header read as an identity; set it to your gateway's header name (for example `X-Forwarded-User`) if that differs. |
| `KRAKEN_AUTH_PROXY_SECRET` | *(unset)* | Shared secret set as `X-Kraken-Proxy-Secret` by the hop that connects to the API (verified constant-time). An empty or `CHANGE_ME` value leaves the API closed. |
| `KRAKEN_TRUSTED_PROXY_CIDRS` | *(unset)* | Comma-separated IP/CIDR allowlist of trusted reverse-proxy socket peers (e.g. `10.0.1.0/24`). An extra check on top of `KRAKEN_AUTH_PROXY_SECRET`; on its own it does not turn sign-in on. |
| `KRAKEN_ALLOW_UNAUTHENTICATED_LAN` | `0` | Explicit opt-in to run a locked appliance without SSO proxy on an isolated single-desk evaluation LAN. |
| `KRAKEN_WORKER_URL` / `KRAKEN_WORKER_SECRET` | *(unset)* | Internal HTTP worker endpoint (`http://worker:8001`) and shared HMAC-SHA256 secret. The worker answers `503` to every job until the secret is set; only a source build with `KRAKEN_DEV_NO_AUTH=1` runs unsigned jobs. |
| `KRAKEN_WORKER_PAGE_CALC` | `0` | Set to `1` to also offload interactive portfolio/deal page rollups to `KRAKEN_WORKER_URL`. |
| `KRAKEN_WORKER_USE_SHARED_STORAGE` / `KRAKEN_SHARED_DATA_DIR` | `0` (`1` in cloud bundle) / `ROARING_LION_DATA_DIR` | Sends compact content-hashed Parquet references to HTTP workers sharing a read-only `/data:ro` mount (EFS / FSx / Azure Files / Filestore / NFS) with worker-side LRU caching and strict path-traversal validation. |
| `KRAKEN_WORKER_MAX_SKEW_S` | `300` | Maximum allowed clock skew (seconds) on signed worker requests; nonce cache TTL is `2 × skew`. |
| `KRAKEN_WORKER_MAX_BODY_MB` / `KRAKEN_WORKER_MAX_DECOMPRESSED_MB` | `256` / `512` | Streaming compressed and decompressed payload safety caps on worker endpoints (`HTTP 413`). |
| `CORS_ALLOW_ORIGINS` | *(unset)* | Comma-separated allowed browser origins; never reflected on untrusted origins or 500 error responses. When unset, no cross-origin browser access is allowed on locked appliances, with an auth mode set, or on the `onprem` / `enterprise_cloud` profiles; only a no-login developer run on `starter_cloud` allows any origin. |
| `KRAKEN_DISABLE_OPENAPI_DOCS` / `KRAKEN_ENABLE_HSTS` | `0` (`1` in bundle, Helm chart and ECS task) | Disables `/docs`, `/redoc`, `/openapi.json` and emits `Strict-Transport-Security`. |
| `KRAKEN_AI_DISABLED` | `0` | `1` switches AI off for the whole deployment: no model call leaves the server and the AI settings page says so. |
| `KRAKEN_AI_ALLOWED_HOSTS` | *(unset)* | Comma-separated hosts that may receive AI calls, on top of the built-in vendor hosts (OpenAI, Anthropic, Google, xAI, Modal). An exact host (`llm-gateway.corp.internal`) may sit on the company network. An entry starting with a dot (`.openai.azure.com`) approves every host under it, public addresses only. An endpoint saved in Settings on any other host is stored but never called; the AI settings page shows why. |
| `KRAKEN_AI_HOSTS_RESOLVED_BY_PROXY` | `0` | Before each AI call the server looks the host name up and refuses a name that does not resolve. Set `1` only when the server reaches the network through an egress proxy (`HTTPS_PROXY`) that does the lookup; a host named exactly in `KRAKEN_AI_ALLOWED_HOSTS` or `ROARING_LION_AI_BASE_URL` is then called even if its name does not resolve on the server. |
| `ROARING_LION_AI_BASE_URL` | *(unset)* | Base URL of your own OpenAI-compatible gateway or self-hosted model. Its host counts as approved. |
| `KRAKEN_ALLOW_INSECURE_OUTBOUND` | `0` | Outbound AI and cat-model addresses must use `https://`. `1` allows plain `http://` for a loopback address, and for an AI host named exactly in `KRAKEN_AI_ALLOWED_HOSTS` or `ROARING_LION_AI_BASE_URL` (for example a vLLM server on the company network). Keys sent over `http://` are not encrypted in transit. |
