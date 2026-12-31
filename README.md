# Kraken (RoaringLion)

Model-agnostic catastrophe reinsurance underwriting, geospatial exposure & live-weather stress testing, historical burn & statistical tail fitting, visual DAG treaty structuring, collateralized fund portfolio analytics, business planning, and joint inwards/outwards optimization platform — powered by a compiled **Rust (PyO3 + Rayon)** simulation kernel and **HiGHS** LP/MILP/QP solver.

---

## System Architecture

| Tier | Directory | Stack & Responsibilities |
| :--- | :--- | :--- |
| **Rust Simulation Kernel** | `engine/` | Multi-threaded (`rayon`) PyO3 native extension (`roaring_lion_engine`, 27 compiled kernels): whole-DAG & parallel multi-deal batch executor (`dag.rs`), Iman-Conover copula rank-bridge & parallel YELT reshaper (`copula.rs`), parallel Beta ELT simulator & reconciliation (`elt.rs`), stateful `OccXL`/`AggXL`/`CascadingTower`/`QuotaShare`/`SurplusShare`/`ILWOption` (`terms.rs`), zero-HashMap parallel OEP/AEP EP splits, and exact Acerbi–Tasche Euler Co-TVaR (`metrics.rs`). |
| **FastAPI Backend & Solver** | `backend/` | Python 3.11+ FastAPI service, SQLAlchemy 2.0 + Alembic migrations (`0001`–`0008`, 50 ORM tables) targeting PostgreSQL (`psycopg` v3 connection pooling, SQLite local dev fallback), HiGHS LP/MILP/QP joint inwards + contiguous-retro optimizer (Charnes–Cooper Sharpe QP, Rockafellar–Uryasev CVaR, Dinkelbach/Kelley RoTVaR), streaming PyArrow `ert_fast` Location Parquet ingestion, HURDAT2 coastline & Holland wind physics, Burn/Pareto/GPD/Lognormal POT engine, and LLM-agnostic AI note/assistant endpoints. |
| **Enterprise Compute & Licensing** | `backend/app/worker_app.py`, `backend/app/modal_app.py` | Hardware-aware runtime profiles (`starter_cloud`, `onprem`, `enterprise_cloud`) via `runtime_profile.py`, cloud-agnostic authenticated HTTP compute workers for AWS/Azure/GCP/On-Prem (`KRAKEN_WORKER_URL`, timestamped + nonce-bound HMAC-SHA256, zero `pickle`), optional 8-CPU / 16-GiB **Modal** worker pool (`MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET`), and pure-stdlib offline RFC 8032 Ed25519 licensing + fail-closed corporate SSO proxy auth (`KRAKEN_AUTH_MODE=trusted_proxy`). Runs seamlessly in-process when remote workers are unset. |
| **React Workbench** | `frontend/` | React 18 + TypeScript + Vite workbench: `@xyflow/react` Structuring Studio DAG, Mapbox GL Exposure & Live Weather Map (with Drawn Shape & Wildfire Radius Clause tools), Apache ECharts EP/Pareto/Reshaper visualizations, Submissions Inbox, Programs CMS, Business Planning & Live Drift Variance Bridge, Portfolio Returns, Retro Allocation, Settings, and searchable/printable in-app **User Manual** (`/manual`). |
| **Benchmarks** | `bench/` | Reproducible kernel & solver benchmarks (`100k trials × 500 layers` Rust Rayon vs Python + HiGHS MILP/QP scaling). |

---

## Key Capabilities & Actuarial Guarantees

1. **100% Database-Backed State:** Programmes, DAG graphs, uploaded YELT/ELT catalogues, EDM county/state exposure rollups, burn/Pareto peril fits, business plans, centralized fund & technical pricing assumptions, LLM provider settings, and SHA-256 content-hashed lineage breadcrumbs persist in PostgreSQL.
2. **Layer Geometry vs. Pricing Output Separation:** Layer nodes (`OCC_XL`, `AGG_XL`, `CASCADING_TOWER`, `QUOTA_SHARE`, `SURPLUS_SHARE`, `ILW_OPTION`) hold pure 100% treaty mechanics; commercial lines (`written_line`, `estimated_signed_line`, `signed_line`), brokerage, deposit premium, and experience blends sit on year-specific `PRICING_OUTPUT` nodes so a single structure can serve multiple renewal years.
3. **Zero Silent Invention & Strict Validation:**
   - Missing contractual terms (`placedShare`, `reinstatements` without `reinstatementsUnlimited`, or `cessionShare`) raise `MissingLayerTerm` rather than inventing defaults.
   - Unattached loss catalogues flag `noLossData: true` (*"Expected loss is unknown and not zero"*).
   - Uploaded YELT/ELT CSVs require explicit loss units (`USD`, `USD_M`, `USD_B`) and explicit `num_trials`, and reject ragged/truncated final rows.
   - Programme saves enforce optimistic concurrency (`expectedVersion` → HTTP `409 Conflict` on stale writes), and binding occurs strictly per authorized layer (`AUTHORIZED` / `FIRM_ORDER` wired to an own-deal `PRICING_OUTPUT`).
4. **Non-Circular Technical Pricing:** Solves closed-form `P_tech = (EL + CapitalCharge) / ((1 - e) + r)` using geometry-derived expected RIP ratio `r`, working identically on unquoted (`premium = 0`) and quoted deals. All 9 desk fund rates default to `0%` until explicitly saved in `/settings`.
5. **Non-Destructive Deal & Industry YELT Reshaping:** Adjusts region-peril severity, event arrival frequency (cloning/thinning real events), negative-binomial intra-year clustering dispersion, two-way return-period OEP targets, and optional Year-Block Resampling while preserving vendor catalogues untouched.
6. **Geospatial Exposure & Live Cat Stress Testing:** Streams RMS `ert_fast` Location Parquet batches into partitioned storage + SQL county/state rollups; evaluates coastline-accurate HURDAT2 tracks, segment-interpolated `Vmax`-anchored Holland wind fields, `Obs−GFS` / `Obs−ECMWF` diffs, auto-closing custom Drawn Shapes (e.g. tornado paths), and Wildfire-Only Radius Clauses (`WF Radius`).

---

## Repository Layout

```text
RoaringLion/
├── engine/                     # Compiled Rust PyO3 + Rayon simulation kernel
│   ├── Cargo.toml
│   └── src/                    # OccXL, AggXL, Cascading, Proportional, ILW, Co-TVaR, Deterministic
├── backend/
│   ├── alembic.ini             # Alembic configuration
│   ├── alembic/versions/       # Schema migrations 0001 through 0008 (50 ORM tables)
│   ├── scripts/                # Operational utilities (migrate_sqlite_to_postgres.py, compile_appliance.py, issue_license.py)
│   ├── app/
│   │   ├── api/                # FastAPI routers (contracts, exposure, live weather, optimizer, etc.)
│   │   ├── db/                 # SQLAlchemy models, Postgres/SQLite engine & session management
│   │   ├── engine/             # DAG evaluator, HiGHS optimizer, retro market, reshaper, technical pricing
│   │   ├── exposure/           # EDM Parquet ingest, HURDAT2 physics, drawn shapes, wildfire radius
│   │   ├── services/           # Catalogue validation, snapshot builder, RARC, lineage, fund settings, runtime_profile, licensing, http_worker
│   │   ├── worker_app.py       # Cloud-agnostic authenticated HTTP compute worker (AWS/Azure/GCP/On-Prem)
│   │   └── modal_app.py        # Optional 8-CPU / 16-GiB Modal remote compute worker
│   └── tests/                  # Pytest golden math, conservation, parity, schema, enterprise security & API tests
├── frontend/
│   ├── Dockerfile.appliance    # Closed-source unprivileged Nginx appliance image (UID 101, no sourcemaps)
│   └── src/
│       ├── pages/              # Workbench views (Programs, StructuringStudio, ExposureMap, UserManual, ...)
│       ├── components/         # ProfitBuildUp, TechnicalPriceNotice, NavIcon, AskKraken, ...
│       └── utils/              # URL router, share-basis resolver, formatters
├── deploy/
│   ├── README.md               # Docker Compose, PostgreSQL cutover, ECS & Helm deployment guide
│   ├── customer-bundle/        # Turnkey customer bundle (onprem/cloud compose, .env.example, install.sh, SSO nginx example)
│   └── enterprise/             # Closed-source appliance release & SBOM/CVE verification script
├── docs/
│   ├── API_GUIDE.md            # Headless REST API (/api/v1/*), scoped Service API keys & SDK codegen guide
│   ├── CONTRACTS.md            # Canonical enums, schemas, currency, lineage & DAG rules
│   ├── MULTI_VENDOR_ARCHITECTURE.md # Multi-vendor rollup, copula bridge & experience-mix equations
│   └── ENTERPRISE_LICENSING_AND_DEPLOYMENT.md # Closed-source licensing, Ed25519 keys & S&P 500 governance
├── bench/                      # Kernel & HiGHS solver benchmark harness
├── Dockerfile                  # Multi-stage Rust + Python developer/SaaS container
├── Dockerfile.appliance        # Closed-source compiled Rust + Cython .so appliance container (UID 10001)
├── render.yaml                 # Render Blueprint deployment definition
└── vercel.json                 # Vercel frontend build & SPA rewrite configuration
```

---

## Local Development Quick Start

### 1. Build the Rust PyO3 Kernel
```bash
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install maturin
cd engine && maturin develop --release
```

### 2. Install Backend, Run Migrations & Start API (`:8000`)
```bash
cd ../backend
pip install -e ".[dev]"

# Apply Alembic schema migrations (defaults to local SQLite unless DATABASE_URL is set to Postgres)
alembic upgrade head

# Launch FastAPI server (KRAKEN_DEV_NO_AUTH=1 is the developer flag: no login, local use only)
KRAKEN_DEV_NO_AUTH=1 PYTHONPATH=. uvicorn app.main:app --reload --port 8000
```
Without `KRAKEN_DEV_NO_AUTH=1`, or a real `KRAKEN_AUTH_MODE` (`trusted_proxy` or `api_key`), the API answers `503` to every route except `/api/health` and `/api/system/deployment-status`.

> **Migrating an existing local SQLite database to PostgreSQL:**
> ```bash
> python backend/scripts/migrate_sqlite_to_postgres.py \
>   --sqlite-url sqlite:///backend/data/roaring_lion.db \
>   --postgres-url "postgresql+psycopg://user:pass@host:5432/kraken"
> ```

### 3. Install & Start Frontend Workbench (`:5173`)
```bash
cd ../frontend
npm install
npm run dev
```
Open `http://localhost:5173` (proxies `/api` to `http://localhost:8000`). Visit `http://localhost:5173/manual` for the complete in-app Underwriter & Operator Manual.

The site opens on a simple password box (`frontend/src/components/PasswordGate.tsx`). It is a courtesy gate for the demo, not access control: the password is in the source, and the browser remembers it after the first entry. Real access control is the API sign-in (`KRAKEN_AUTH_MODE`).

---

## Environment Variables

| Variable | Scope | Purpose |
| :--- | :--- | :--- |
| `DATABASE_URL` | Backend | PostgreSQL connection URL (`postgresql://...` or `postgresql+psycopg://...`). Falls back to local SQLite when unset in dev. |
| `KRAKEN_DEPLOYMENT_PROFILE` | Backend | Runtime sizing profile: `starter_cloud` (default 2 GB / 1 vCPU baseline), `onprem` (32–48 core bare-metal/VM, large RAM caches & Postgres pool `24+36`), or `enterprise_cloud` (AWS/Azure/GCP managed Postgres + workers, pool `20+30`). |
| `KRAKEN_WORKER_URL` / `KRAKEN_WORKER_SECRET` | Backend | Routes heavy optimizer/frontier sweeps (and page rollups when `KRAKEN_WORKER_PAGE_CALC=1`) to stateless HTTP compute worker containers (`worker_app.py`) over gzip JSON + timestamped/nonce-bound HMAC-SHA256. Replaces Modal in corporate VPCs. The worker answers `503` to every job until `KRAKEN_WORKER_SECRET` is set; only a source build with `KRAKEN_DEV_NO_AUTH=1` runs unsigned jobs. |
| `KRAKEN_LICENSE_KEY` / `KRAKEN_REQUIRE_LICENSE` | Backend | Offline Ed25519 license certificate (`KRL1.<payload>.<sig>`). Compiled appliances (`Dockerfile.appliance`) bake `APPLIANCE_LOCKED=True` and the vendor public key into the `.so` binary so licensing cannot be bypassed via env vars. |
| `KRAKEN_AUTH_MODE` / `KRAKEN_AUTH_PROXY_SECRET` / `KRAKEN_TRUSTED_PROXY_CIDRS` | Backend | Set `KRAKEN_AUTH_MODE=trusted_proxy` behind corporate Entra ID / Okta / ALB OIDC reverse proxies. Verified via constant-time `X-Kraken-Proxy-Secret` (required), optionally narrowed by a socket-peer CIDR allowlist; an allowlist with no secret answers `503`. The user is read only from `KRAKEN_AUTH_USER_HEADER` (default `X-Auth-Request-User`). Every build fails closed (`HTTP 503`) until an auth mode is configured. The only ways to serve without login are `KRAKEN_DEV_NO_AUTH=1` (source builds, local development and the public synthetic-data demo only; ignored by locked appliances) and `KRAKEN_ALLOW_UNAUTHENTICATED_LAN=1` (isolated single-desk evaluations). |
| `CORS_ALLOW_ORIGINS` | Backend | Comma-separated allowed frontend origins for production CORS (never reflected on untrusted error responses). |
| `KRAKEN_DISABLE_OPENAPI_DOCS` / `KRAKEN_ENABLE_HSTS` | Backend | Set to `1` in production to disable `/docs`, `/redoc`, `/openapi.json` and enforce `Strict-Transport-Security`. |
| `GEMINI_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `XAI_API_KEY` | Backend | Optional environment fallback LLM keys (can also be configured in `/settings`, where stored keys are redacted on all API reads). |
| `KRAKEN_AI_DISABLED` / `KRAKEN_AI_ALLOWED_HOSTS` / `ROARING_LION_AI_BASE_URL` | Backend | `KRAKEN_AI_DISABLED=1` switches AI off for the deployment. AI calls go only to the built-in vendor hosts (OpenAI, Anthropic, Google, xAI, Modal) and to hosts listed in `KRAKEN_AI_ALLOWED_HOSTS` (comma-separated; an exact host may be on the company network, a leading dot approves every host under it) or named by `ROARING_LION_AI_BASE_URL`. An endpoint saved in `/settings` on any other host is stored but never called, and the AI settings page shows why. |
| `KRAKEN_AI_HOSTS_RESOLVED_BY_PROXY` | Backend | Set to `1` only when the server reaches the network through an egress proxy that does the name lookup. A host named exactly in `KRAKEN_AI_ALLOWED_HOSTS` / `ROARING_LION_AI_BASE_URL` is then called even if its name does not resolve on the server. Off by default: an approved name that does not resolve is refused. |
| `KRAKEN_ALLOW_INSECURE_OUTBOUND` | Backend | Outbound AI and cat-model addresses must use `https://`. Set to `1` to allow plain `http://` for a loopback address, or for an AI host named exactly in `KRAKEN_AI_ALLOWED_HOSTS` / `ROARING_LION_AI_BASE_URL`. For a local Ollama: `KRAKEN_ALLOW_INSECURE_OUTBOUND=1 KRAKEN_AI_ALLOWED_HOSTS=localhost`. |
| `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` | Backend | Enables remote 8-CPU / 16-GiB Modal offload for `/api/optimizer/solve`, `/frontier`, and `/explore`. |
| `MODAL_APP_NAME` / `MODAL_ENVIRONMENT` | Backend | Optional Modal app override (defaults to `roaring-lion-optimizer`). |
| `MODAL_PAGE_CALC` | Backend | Set to `1` only for very large books where interactive page rollups should also route to Modal; defaults to `0` (in-process). |
| `VITE_API_BASE_URL` | Frontend (Build) | Backend base URL (e.g. `https://roaringlion-api.onrender.com`). |
| `VITE_MAPBOX_TOKEN` | Frontend (Build) | Public Mapbox GL token for the Exposure & Live Weather map (never commit secrets to git). |

---

## Verification, Testing & Benchmarks

```bash
# 1. Rust simulation kernel unit tests
cd engine && cargo test

# 2. Backend pytest suite (golden math, closed-form, parity, migrations, API guardrails)
cd ../backend && PYTHONPATH=. pytest -v

# 3. Frontend TypeScript strict check & Vitest unit tests
cd ../frontend && npx tsc --noEmit && npm test -- --run

# 4. Kernel & HiGHS solver throughput benchmark
python ../bench/benchmark_kernel.py
```

---

## Production Deployment

1. **Backend Container (`Dockerfile` / `render.yaml`):** Multi-stage Docker build compiles `engine/` in release mode with Rust/maturin, installs `backend/`, runs schema checks, and serves `uvicorn app.main:app` on `$PORT` with health check `/api/health`.
2. **Modal Compute Worker (Optional):** Install `pip install -e "./backend[modal]"`, run `modal deploy backend/app/modal_app.py`, and set `MODAL_TOKEN_ID` + `MODAL_TOKEN_SECRET` on the API container.
3. **Frontend (`vercel.json`):** Builds `frontend/dist` with SPA route rewrites for all deep links (`/contracts`, `/exposuremap`, `/burn`, `/structuring`, `/portfolio`, `/planning`, `/optimizer`, `/retro`, `/manual`, etc.). Set `VITE_API_BASE_URL` and `VITE_MAPBOX_TOKEN` in Vercel environment settings and redeploy when changed.
4. **Closed-Source Enterprise Appliance (On-Premise & AWS/Azure/GCP):** See **[docs/ENTERPRISE_LICENSING_AND_DEPLOYMENT.md](docs/ENTERPRISE_LICENSING_AND_DEPLOYMENT.md)** and **[deploy/README.md](deploy/README.md)** for compiling the zero-source Rust + Cython `.so` appliance images (`Dockerfile.appliance` + `frontend/Dockerfile.appliance`), minting offline Ed25519 customer license keys (`issue_license.py`), and installing via the 5-file turnkey bundle in `deploy/customer-bundle/` (two compose files, `.env.example`, `install.sh`, and the SSO `nginx.sso-auth-request.conf.example`) (`./install.sh onprem` or `./install.sh cloud`). Check live runtime sizing, worker topology, auth posture, and redacted license entitlements at `GET /api/system/deployment-status`.

---

## Architectural Note on Workstation Actor Identity & Enterprise SSO
- **Developer / Local Audit Label (`frontend/src/audit/rememberedName.ts`):** All underwriting, pricing, preferences, and fund settings persist to PostgreSQL. In unauthenticated local dev, the optional sidebar actor name (`kraken.auditName` sent via `X-Kraken-Actor-Name`) is kept in browser `localStorage` so one workstation does not overwrite another colleague's label.
- **Enterprise SSO Proxy Mode (`KRAKEN_AUTH_MODE=trusted_proxy`):** In production and compiled customer appliances, `backend/app/main.py` authenticates every request against your corporate Entra ID / Okta / AWS ALB OIDC reverse proxy using `KRAKEN_AUTH_PROXY_SECRET` (`X-Kraken-Proxy-Secret`, required; `KRAKEN_TRUSTED_PROXY_CIDRS` is an optional extra check), binds the verified SSO identity header (`KRAKEN_AUTH_USER_HEADER`) into the immutable audit trail and rolling 30-day license seat counter, and ignores untrusted client-supplied actor headers. Locked appliances fail closed (`HTTP 503`) until authentication is configured.
