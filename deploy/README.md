# Kraken Containerization, Licensing & Enterprise Deployment Guide

For the full **closed-source licensing, binary appliance build (`Dockerfile.appliance`), Ed25519 offline license issuance, and S&P 500 Governance manual**, see **[docs/ENTERPRISE_LICENSING_AND_DEPLOYMENT.md](../docs/ENTERPRISE_LICENSING_AND_DEPLOYMENT.md)**.

Kraken ships in two container flavors:
1. **Developer / Internal SaaS (`Dockerfile` + `frontend/Dockerfile`)** — standard source-based multi-stage build (used for local dev, CI, and Render + Modal). The API runs as `UID 10001` and answers `503` on every data route until `KRAKEN_AUTH_MODE` is `trusted_proxy` or `api_key`, or the developer flag `KRAKEN_DEV_NO_AUTH=1` is set.
2. **Closed-Source Customer Appliance (`Dockerfile.appliance` + `frontend/Dockerfile.appliance` + `deploy/customer-bundle/`)** — compiles Rust + Cython `.so` native binaries, strips all `.py`/`.rs`/`.tsx` source code and sourcemaps, runs strictly as non-root (`UID 10001` / `UID 101`), enforces offline Ed25519 license keys (`KRAKEN_LICENSE_KEY`), and supports both **On-Premise (`KRAKEN_DEPLOYMENT_PROFILE=onprem`)** and **Corporate Cloud on AWS / Azure / GCP (`KRAKEN_DEPLOYMENT_PROFILE=enterprise_cloud` + `KRAKEN_WORKER_URL`)** with zero Kubernetes or Modal requirement.

## 1. Local / On-Prem POC (`docker compose`)
```bash
docker compose up --build
# Frontend: http://localhost:8080
# API Docs: http://localhost:8000/docs
```
This developer stack sets `KRAKEN_DEV_NO_AUTH=1` (no login) and publishes its ports on `127.0.0.1` only. It is not for client data and not for a shared server. The API starts as root only to fix the owner of an older data volume, then drops to `UID 10001`.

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

### SSO topologies (`KRAKEN_AUTH_MODE=trusted_proxy`)

The API believes an identity header only when the same request also carries `X-Kraken-Proxy-Secret` equal to `KRAKEN_AUTH_PROXY_SECRET`. So one rule decides every layout: **the hop that connects to the API must be the hop that sets both headers**, and it must first delete any copy the caller sent.

By default the bundled `web` nginx is not that hop. It serves the UI and removes `X-Kraken-Proxy-Secret`, `X-Auth-Request-*`, `X-Forwarded-User` / `-Email` / `-Groups` / `-Preferred-Username`, `X-Remote-User` and `Remote-User` from every request it passes to the API. A gateway that only sits in front of the web port (`8080`) therefore cannot pass an identity through it: API calls answer `401`. Headers cannot be put back after nginx has removed them. API keys and `X-Kraken-Actor-Name` pass through unchanged. If you ran a gateway in front of port `8080` with an earlier release, move to layout A or B.

**A. The gateway sends `/api` straight to the API (recommended).**
```text
browser ──TLS──> SSO gateway ──/api/*──────> api  (KRAKEN_API_BIND:KRAKEN_API_PORT, default 127.0.0.1:8000)
                             └─everything else─> web  (KRAKEN_HTTP_PORT, default 8080, static UI only)
```
The gateway checks the user's session, deletes any identity header the browser sent, then sets the identity header and the secret on `/api` requests. Example for an nginx gateway in front of oauth2-proxy:
```nginx
location /api/ {
    auth_request /oauth2/auth;
    auth_request_set $kraken_user $upstream_http_x_auth_request_user;
    proxy_set_header X-Auth-Request-User   $kraken_user;   # replaces whatever the caller sent
    proxy_set_header X-Auth-Request-Email  "";
    proxy_set_header X-Forwarded-User      "";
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
Set `KRAKEN_API_BIND` to an internal address when the gateway runs on another host, and firewall that port to the gateway. The Helm chart is layout A: its Ingress routes `/api` to the API service, so the ingress controller is the hop that must do the SSO check and set both headers (`ingress.annotations`).

**B. The bundled nginx does the SSO check itself (`auth_request`).**
```text
browser ──TLS──> load balancer ──> web :8080 ──(asks oauth2-proxy: is this user signed in?)──> api
```
Copy `deploy/customer-bundle/nginx.sso-auth-request.conf.example` to `nginx.sso.conf`, set the oauth2-proxy address and the secret in it, and mount it over the default config of the `web` service:
```yaml
    volumes:
      - ./nginx.sso.conf:/etc/nginx/conf.d/default.conf:ro
```
In this layout nginx is the hop that talks to the API: it clears caller headers, takes the user only from the SSO service's answer, and adds the secret. Service API-key clients that have no browser session should call the API port from layout A instead.

For both layouts: always set `KRAKEN_AUTH_PROXY_SECRET`. `KRAKEN_TRUSTED_PROXY_CIDRS` is an extra check on top, never a replacement, because the address the API sees can be the Docker bridge for every caller. If you change `KRAKEN_AUTH_USER_HEADER`, the hop that talks to the API must clear and set that header name too.

## 3. Hosted Commercial SaaS — AWS ECS Fargate
Best for running Kraken as a dedicated single-tenant cloud service with minimal DevOps overhead (one deployment per client; the data model has no tenant separation):
1. Push images to ECR (`kraken-appliance` / `roaringlion-api`, `kraken-web` / `roaringlion-web`).
2. Store `DATABASE_URL` (RDS Postgres), `KRAKEN_WORKER_SECRET` (for dedicated corporate VPC compute workers via `KRAKEN_WORKER_URL`, replacing Modal), `KRAKEN_AUTH_PROXY_SECRET` (secret name `roaringlion/auth-proxy-secret`, read by the task definition), and optional LLM keys in AWS Secrets Manager.
3. In `deploy/ecs/task-definition.json` replace `<IMAGE_TAG>` with the released version (never `latest`) and `<PUBLIC_HOSTNAME>` with the HTTPS host users open, then register it and point an Application Load Balancer (HTTPS listener) to the web container and `/api/*` to the API container on port `8000`.
4. The task definition sets `KRAKEN_AUTH_MODE=trusted_proxy`, a strict `CORS_ALLOW_ORIGINS`, `KRAKEN_DISABLE_OPENAPI_DOCS=1` and `KRAKEN_ENABLE_HSTS=1`. A load balancer on its own cannot add `X-Kraken-Proxy-Secret`, so until an SSO gateway that sets the identity header and the secret is the hop in front of the API (layout A above), every data route answers `401`. For service-only use set `KRAKEN_AUTH_MODE=api_key` and supply `KRAKEN_API_KEYS_JSON` from Secrets Manager.

## 4. Enterprise Client VPC / Self-Hosted — Kubernetes Helm Chart (Optional)
Best when selling to Tier-1 reinsurers or carriers requiring deployment inside their own EKS / AKS / OpenShift cluster:
```bash
kubectl create secret generic roaringlion-secrets \
  --from-literal=DATABASE_URL="postgresql+psycopg://..." \
  --from-literal=KRAKEN_AUTH_PROXY_SECRET="$(openssl rand -hex 32)" \
  --from-literal=KRAKEN_LICENSE_KEY="KRL1...."
kubectl create secret tls roaringlion-tls --cert=tls.crt --key=tls.key
helm upgrade --install roaringlion ./deploy/helm/roaringlion \
  --set api.image.tag=2027.1 --set web.image.tag=2027.1 \
  --set ingress.host=roaringlion.client-corp.internal
```
What the chart sets, and what it refuses:
- **Login is always on.** `api.authMode` is `trusted_proxy` (default) or `api_key`; any other value stops the install. The proxy secret, API keys and licence key are read from the Kubernetes Secret, never from `values.yaml`. A missing, empty or `CHANGE_ME` secret leaves the API closed (`503`), never open.
- **Image tags are required** (`api.image.tag`, `web.image.tag`); there is no default and `latest` is refused. Use `2027.1@sha256:<digest>` to pin by digest.
- **TLS:** the Ingress has a `tls` block from `ingress.tlsSecretName`. An empty value stops the install unless `ingress.allowPlainHttp=true` (TLS ends in front of the ingress).
- **CORS, docs, HSTS:** `CORS_ALLOW_ORIGINS` is `https://<ingress.host>` unless `api.corsAllowOrigins` is set; `KRAKEN_DISABLE_OPENAPI_DOCS=1`; `KRAKEN_ENABLE_HSTS=1`.
- **Pods:** non-root (`UID 10001` API, `UID 101` web), read-only root filesystem, all capabilities dropped, no privilege escalation.
- **One API replica** with a `PersistentVolumeClaim` for `/data` (`persistence.*`). The API keeps state on local disk and in memory, so do not raise `api.replicas` until shared storage exists.
- The Ingress sends `/api` straight to the API (layout A above): the ingress controller must do the SSO check and set the identity header and `X-Kraken-Proxy-Secret`. Pass its settings through `ingress.annotations`.
