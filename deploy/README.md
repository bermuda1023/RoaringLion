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
   `upgrade head` is safe in both cases: an empty database gets revision `0001`, and a database that already has the 48 ORM tables is stamped at head instead of failing with DuplicateTable.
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

The API process pool is sized for a 2 GB RAM / 1 CPU host: `pool_pre_ping=True`, `pool_size=5`, `max_overflow=5`.

## 2. Hosted Commercial SaaS — AWS ECS Fargate (Recommended First)
Best for running RoaringLion as a multi-tenant or dedicated single-tenant SaaS with minimal DevOps overhead:
1. Push images to ECR (`roaringlion-api`, `roaringlion-web`).
2. Store `DATABASE_URL` (RDS Postgres) and optional `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` / LLM keys in AWS Secrets Manager.
3. Register `deploy/ecs/task-definition.json` and point an Application Load Balancer to port `80` (`roaringlion-web`) and `/api/*` (`roaringlion-api:8000`).

## 3. Enterprise Client VPC / Self-Hosted — Kubernetes Helm Chart
Best when selling to Tier-1 reinsurers or carriers requiring deployment inside their own EKS / AKS / OpenShift cluster:
```bash
kubectl create secret generic roaringlion-secrets \
  --from-literal=DATABASE_URL="postgresql+psycopg://..."
helm upgrade --install roaringlion ./deploy/helm/roaringlion \
  --set ingress.host=roaringlion.client-corp.internal
```
