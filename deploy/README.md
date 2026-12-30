# Kraken Containerization, Licensing & Enterprise Deployment Guide

For the full **closed-source licensing, binary appliance build (`Dockerfile.appliance`), Ed25519 offline license issuance, and S&P 500 Governance manual**, see **[docs/ENTERPRISE_LICENSING_AND_DEPLOYMENT.md](../docs/ENTERPRISE_LICENSING_AND_DEPLOYMENT.md)**.

Kraken ships in two container flavors:
1. **Developer / Internal SaaS (`Dockerfile` + `frontend/Dockerfile`)** — standard source-based multi-stage build (used for local dev, CI, and Render + Modal).
2. **Closed-Source Customer Appliance (`Dockerfile.appliance` + `frontend/Dockerfile.appliance` + `deploy/customer-bundle/`)** — compiles Rust + Cython `.so` native binaries, strips all `.py`/`.rs`/`.tsx` source code and sourcemaps, runs strictly as non-root (`UID 10001` / `UID 101`), enforces offline Ed25519 license keys (`KRAKEN_LICENSE_KEY`), and supports both **On-Premise (`KRAKEN_DEPLOYMENT_PROFILE=onprem`)** and **Corporate Cloud on AWS / Azure / GCP (`KRAKEN_DEPLOYMENT_PROFILE=enterprise_cloud` + `KRAKEN_WORKER_URL`)** with zero Kubernetes or Modal requirement.

## 1. Local / On-Prem POC (`docker compose`)
```bash
docker compose up --build
# Frontend: http://localhost:8080
# API Docs: http://localhost:8000/docs
```

Local `uvicorn` still defaults to SQLite at `{ROARING_LION_DATA_DIR}/roaring_lion.db` when neither `ROARING_LION_DB_URL` nor `DATABASE_URL` is set.

## PostgreSQL cutover

1. Provision PostgreSQL 16 and set `DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:5432/DB` (bare `postgresql://` and `postgres://` are rewritten to the psycopg 3 driver).
2. Apply the schema on an empty database, or stamp/upgrade a database the API already created with `init_engine()`:
   ```bash
   cd backend && PYTHONPATH=. alembic upgrade head
   ```
   `upgrade head` is safe in both cases: an empty database gets revision `0001` through `0008`, and a database that already has the 50 ORM tables is stamped at head instead of failing with DuplicateTable.
3. Copy an existing SQLite file:
   ```bash
   python backend/scripts/migrate_sqlite_to_postgres.py --dry-run \
     --sqlite-url sqlite:////data/roaring_lion.db \
     --postgres-url "$DATABASE_URL"
   python backend/scripts/migrate_sqlite_to_postgres.py \
     --sqlite-url sqlite:////data/roaring_lion.db \
     --postgres-url "$DATABASE_URL"
   ```
4. Copy Parquet and upload files (`sim_sets/`, `edm_locations/`, `intake_files/`, watch/spool folders) onto the same `ROARING_LION_DATA_DIR` the API process reads. Those bytes stay on disk; Postgres holds catalogue rows and paths.
5. Start the API. `init_engine()` still creates missing tables and applies additive SQLite/Postgres column patches so existing local DBs keep working. After the API has started once, `alembic upgrade head` remains safe.

Database connection pools and in-process caches scale automatically from `KRAKEN_DEPLOYMENT_PROFILE` (`backend/app/services/runtime_profile.py`):
- **`starter_cloud` (default — 2 GB RAM / 1 CPU host):** `pool_pre_ping=True`, `pool_size=5`, `max_overflow=5`, `YELT_CACHE_MAX=6`, `heavy_concurrency=1`, with post-eval `malloc_trim`.
- **`onprem` (dedicated 32–48 core / 384–512 GB DDR5 server recommended for 500 state-level + SCS clients; 128 GB minimum):** `pool_size=24`, `max_overflow=36`, `YELT_CACHE_MAX=512`, `DEAL_ANALYTICS_CACHE_MAX=1024`, `heavy_concurrency` up to `16`, `malloc_trim` disabled.
- **`enterprise_cloud` (AWS `r7a.12xlarge` / Azure `E48ads_v5` / GCP `n2d-highmem-48` API + `c7a` HTTP workers with `KRAKEN_WORKER_USE_SHARED_STORAGE=1` read-only Parquet mount):** `pool_size=20`, `max_overflow=30`, `YELT_CACHE_MAX` up to `512`, `DEAL_ANALYTICS_CACHE_MAX=512`, `heavy_concurrency` up to `12`, `malloc_trim` disabled.
- Override any pool bound explicitly via `KRAKEN_DB_POOL_SIZE` and `KRAKEN_DB_MAX_OVERFLOW`.

## 2. Turnkey Customer Appliance (`deploy/customer-bundle/`, Zero Kubernetes / Zero Modal)
For licensed on-premise or corporate cloud VPC installations without source code:
```bash
cd deploy/customer-bundle
cp .env.example .env
# Set KRAKEN_LICENSE_KEY, POSTGRES_PASSWORD or DATABASE_URL, KRAKEN_AUTH_PROXY_SECRET, CORS_ALLOW_ORIGINS
./install.sh onprem      # Bundled PostgreSQL 16 + API + unprivileged Nginx Web
# OR for AWS RDS / Azure Postgres / GCP Cloud SQL + stateless HTTP compute workers:
./install.sh cloud       # API + horizontally scalable worker replicas (KRAKEN_WORKER_URL) + Web
```
Verify health, runtime sizing, auth status, and redacted license entitlements via `GET /api/system/deployment-status`.

## 3. Hosted Commercial SaaS — AWS ECS Fargate
Best for running Kraken as a multi-tenant or dedicated single-tenant cloud service with minimal DevOps overhead:
1. Push images to ECR (`kraken-appliance` / `roaringlion-api`, `kraken-web` / `roaringlion-web`).
2. Store `DATABASE_URL` (RDS Postgres), `KRAKEN_WORKER_SECRET` (for dedicated corporate VPC compute workers via `KRAKEN_WORKER_URL`, replacing Modal), `KRAKEN_AUTH_PROXY_SECRET`, and optional LLM keys in AWS Secrets Manager.
3. Register `deploy/ecs/task-definition.json` and point an Application Load Balancer to port `8080` (`kraken-web`) and `/api/*` (`kraken-appliance:8000`).

## 4. Enterprise Client VPC / Self-Hosted — Kubernetes Helm Chart (Optional)
Best when selling to Tier-1 reinsurers or carriers requiring deployment inside their own EKS / AKS / OpenShift cluster:
```bash
kubectl create secret generic roaringlion-secrets \
  --from-literal=DATABASE_URL="postgresql+psycopg://..."
helm upgrade --install roaringlion ./deploy/helm/roaringlion \
  --set ingress.host=roaringlion.client-corp.internal
```
