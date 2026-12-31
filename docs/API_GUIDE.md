# Kraken / RoaringLion — Headless Engine & REST API Integration Guide

The Kraken platform separates the **React workbench UI** completely from the **FastAPI + Rust + HiGHS compute engine**. Enterprise licensees can run the full web application, operate the backend **headless** behind their own internal underwriting UI / policy admin system / Python quant desk, or embed the compiled `roaring_lion_engine` Rust wheel directly inside Databricks/Snowflake pipelines.

---

## 1. Interactive OpenAPI Docs & SDK Generation

Every running API container serves live, auto-generated OpenAPI 3.1 documentation directly from the Pydantic schemas (disable in strict air-gapped frontends via `KRAKEN_DISABLE_OPENAPI_DOCS=1`):

| Surface | URL | Purpose |
|---|---|---|
| **OpenAPI 3.1 JSON** | `GET /openapi.json` | Machine-readable contract for SDK codegen & API gateways |
| **Swagger UI** | `GET /docs` | Interactive browser playground grouped by domain tags |
| **ReDoc** | `GET /redoc` | Clean printable reference documentation |
| **Engine Metadata** | `GET /api/v1/meta` | Compiled Rust kernel inventory, supported perils/nodes, auth posture |

### Export a Static OpenAPI Snapshot & Generate Typed Clients

```bash
# 1. Export OpenAPI 3.1 JSON from the appliance/backend
python backend/scripts/export_openapi.py --out docs/openapi.json

# 2. Generate a typed Python SDK
pipx run openapi-python-client generate --path docs/openapi.json --output-path ./kraken-python-sdk

# 3. Generate TypeScript types for an internal React/Angular frontend
npx openapi-typescript docs/openapi.json -o ./src/kraken-api.d.ts
```

---

## 2. Authentication (SSO Proxy vs. Scoped Service API Keys)

Kraken supports two enterprise authentication modes — and both can run **side-by-side** (human underwriters via corporate SSO proxy; programmatic pipelines via scoped Bearer API keys):

### Mode A: Pure Headless Engine (`KRAKEN_AUTH_MODE=api_key`)

Set `KRAKEN_AUTH_MODE=api_key` and provide keys via `KRAKEN_API_KEYS_FILE` (recommended: mounted Docker/K8s secret) or `KRAKEN_API_KEYS_JSON`. Production deployments should store **SHA-256 hashes** (`keySha256`), never raw secrets:

```bash
# Generate a 256-bit API key and its SHA-256 digest
python -c 'import secrets, hashlib; k="krk_"+secrets.token_urlsafe(32); print("KEY:", k); print("SHA256:", hashlib.sha256(k.encode()).hexdigest())'
```

```json
[
  {
    "id": "svc-databricks-pricing",
    "name": "Databricks Quant Desk",
    "keySha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "scopes": ["read", "compute"],
    "enabled": true,
    "expiresAt": "2028-12-31T23:59:59Z"
  },
  {
    "id": "svc-policy-admin-sync",
    "name": "Guidewire / Duck Creek Sync",
    "keySha256": "3b4f9e2a7c8d1e5f6a0b9c8d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e8f",
    "scopes": ["read", "compute", "write"],
    "enabled": true
  }
]
```

Present the key using either header:
- `Authorization: Bearer krk_...`
- `X-API-Key: krk_...`

### Scope Matrix

| Scope | Permitted Operations |
|---|---|
| `read` | Non-admin `GET` / `HEAD` endpoints (`/api/v1/meta`, `/api/v1/contracts`, `/api/sim-sets`, `/api/settings/region-taxonomy`, exports, lineage) |
| `compute` | All analytical `POST` compute routes (`/api/v1/calculate/dag`, `/api/v1/calculate/ep`, `/api/v1/portfolio/rollup` with `persistManifest=false`, `/api/portfolio/rollup*`, `/api/optimizer/solve`, `/api/optimizer/frontier`, `/api/optimizer/explore`, `/api/programmes/*/evaluate`, `/api/programmes/*/deal-analytics`, `/api/ilw/price`, `/api/deterministic/run`) |
| `write` | All `compute` routes + creating/updating contracts, `persistManifest=true`, uploading YELTs/ELTs, editing DAGs & uplifts |
| `admin` | All scopes + `DELETE` operations and `/api/preferences*`, `/api/settings/cat-model-connections*`, `/api/cat-models/rdm/*`, `/api/ai/settings*`, `/api/settings/*` mutations, `/api/directory`, `/api/master-catalog` |

Every authenticated API key call is automatically stamped into audit logs and calculation manifests as `api:<key-id>`.

### Mode B: Corporate SSO Reverse Proxy (`KRAKEN_AUTH_MODE=trusted_proxy`)

For interactive browser users, place Entra ID / Okta / OAuth2-Proxy / Nginx in front of Kraken with `KRAKEN_AUTH_PROXY_SECRET` (required; `KRAKEN_TRUSTED_PROXY_CIDRS` is an optional extra check and does not turn sign-in on by itself). The signed-in user is read only from the header named in `KRAKEN_AUTH_USER_HEADER`. If `KRAKEN_API_KEYS_JSON` / `KRAKEN_API_KEYS_FILE` is also configured, machine callers presenting a valid Bearer or `X-API-Key` header authenticate directly while unauthenticated requests remain blocked.

---

## 3. Core Headless Integration Workflows

All JSON payloads use canonical **camelCase** field names (see [docs/CONTRACTS.md](CONTRACTS.md) for canonical enums, currency rules, and lineage guarantees).

### Workflow 1 — Discover Engine Capabilities & Rust Kernels

```bash
curl -sS https://kraken.internal/api/v1/meta \
  -H "Authorization: Bearer $KRAKEN_API_KEY" | jq
```

Returns `rustKernels` (including `eval_dag_rust`, `eval_dags_batch_rust`, `map_cross_vendor_perils_rust`, `simulate_elt_beta_parallel`, `portfolio_ep_splits`, `euler_cotvar_multi`), `supportedNodeTypes`, `supportedPerils`, and `authMode`.

### Workflow 2 — Stateless DAG Pricing (Zero Database Writes)

Price any treaty structure (Occ XL, Agg XL, Quota Share, Surplus Share, Cascading Tower, ILW Option, filters, uplifts, combinations) against a registered simulation set without creating a contract in the CMS:

```python
import httpx

client = httpx.Client(
    base_url="https://kraken.internal",
    headers={"Authorization": "Bearer krk_your_service_key"},
    timeout=60.0,
)

payload = {
    "simSetId": "sim-synth-cat-v1-100k",
    "views": ["UNADJUSTED", "ADJUSTED"],
    "signedLine": 0.25,
    "writtenLine": 0.25,
    "depositPremium": 12.0,
    "limit": 50.0,
    "graph": {
        "graphId": "g-stateless-1",
        "name": "FL Wind 50m xs 50m",
        "nodes": [
            {"nodeId": "src", "nodeType": "LOSS_SOURCE", "label": "Loss Source", "params": {}},
            {
                "nodeId": "flt",
                "nodeType": "REGION_PERIL_FILTER",
                "label": "US-FL Wind",
                "params": {"regionPerils": ["US-FL-WS"]},
            },
            {
                "nodeId": "occ",
                "nodeType": "OCC_XL",
                "label": "50m xs 50m",
                "params": {
                    "occLimit": 50.0,
                    "occAttachment": 50.0,
                    "reinstatements": 1,
                    "ripRate": 1.0,
                    "depositPremium": 12.0,
                    "placedShare": 0.25,
                },
            },
        ],
        "edges": [
            {"edgeId": "e1", "source": "src", "target": "flt", "sign": 1, "weight": 1.0},
            {"edgeId": "e2", "source": "flt", "target": "occ", "sign": 1, "weight": 1.0},
        ],
    },
}

resp = client.post("/api/v1/calculate/dag", json=payload)
resp.raise_for_status()
data = resp.json()
occ = next(n for n in data["views"]["UNADJUSTED"] if n["nodeId"] == "occ")
print(f"EL=${occ['el']:.3f}m  RIP=${occ['expectedRip']:.3f}m  ROL={occ['rol']*100:.2f}%  ELR={occ['elr']*100:.2f}%")
```

### Workflow 3 — Stateless EP / VaR / TVaR / OEP / AEP Curves

Compute exact Rust-accelerated EP curves and region/peril slices for either a stored `simSetId` or a raw vector of trial losses:

```bash
curl -sS -X POST https://kraken.internal/api/v1/calculate/ep \
  -H "Authorization: Bearer $KRAKEN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "simSetId": "sim-synth-cat-v1-100k",
    "returnPeriods": [5, 10, 25, 50, 100, 250, 500, 1000],
    "includeSplits": true
  }' | jq '{el, sd, curve: .oepAepCurve[:3], perils: [.byPeril[].key]}'
```

### Workflow 4 — Ingest Vendor YELT / ELT or Pull Direct from RMS RDM

- **Upload CSV / Gzip / Parquet YELT or ELT:** `POST /api/sim-sets/ingest/file` (multipart form with `file`, `name`, `vendor`, `loss_unit`, `num_trials`, `event_catalog_id`, optional `region`/`peril`, `assign_non_seasonal_days`, and `event_rate_file`).
- **Pull directly from RMS SQL Server RDM:** `POST /api/cat-models/rdm/pull` (`admin` scope; streaming `pyodbc`/`pyarrow` batches into Rust Rayon ELT Beta simulation + licensee-configured Area-to-Region taxonomy).
- **Configure Firm Region Mapping Taxonomy:** `GET / PUT /api/settings/region-taxonomy` (map US states / vendor area codes into firm-defined regions like `US-GULF`, `US-SE`, `US-NE`).

### Workflow 5 — Rust-Batched Portfolio Rollup & HiGHS Portfolio Optimizer

Run a full book rollup with parallel Rayon DAG batching, zero-HashMap EP splits, and Euler Co-TVaR allocation:

```bash
curl -sS -X POST https://kraken.internal/api/v1/portfolio/rollup \
  -H "Authorization: Bearer $KRAKEN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "portfolioId": "q1-book",
    "portfolioName": "Q1 Bound Book",
    "view": "ADJUSTED",
    "totalCapital": 1000.0,
    "includeHedges": true
  }' | jq '{expectedLoss, netPremium, portfolioTvar250, layerCount: (.layerAllocations | length)}'
```

Invoke the HiGHS LP/MILP portfolio optimizer (`POST /api/optimizer/solve`) or efficient frontier sweep (`POST /api/optimizer/frontier`) using the exact same Bearer API key (`compute` scope).

### Workflow 6 — Export Formula-Driven Excel Tear-Sheet

Download a live `.xlsx` tear-sheet with dynamic Excel formulas across Executive Summary, Layer Structure, Experience Mix, Marginal & RoC, and Model EP YoY tabs:

```bash
curl -sSL https://kraken.internal/api/exports/programme-tearsheet/prog-farmers-us-27/excel \
  -H "Authorization: Bearer $KRAKEN_API_KEY" \
  -o farmers-2027-tearsheet.xlsx
```

---

## 4. Direct Rust Wheel Embedding (Optional Deep Integration)

For quantitative research desks running Python in Databricks, Snowflake Snowpark, or internal pricing grids without an HTTP hop, the compiled `roaring_lion_engine` PyO3 wheel exposes all 27 native Rust + Rayon kernels directly on contiguous NumPy arrays (GIL released):

- **Whole-DAG & Batch Execution:** `eval_dag_rust`, `eval_dags_batch_rust`
- **Treaty Terms & Uplifts:** `apply_uplifts_and_thin_yelt`, `eval_occ_xl_yelt`, `eval_agg_xl_yelt`, `eval_quota_share_yelt`, `eval_surplus_share_yelt`, `eval_event_order_filter_yelt`, `eval_cascading_yelt`, `eval_retro_cat_xl_batch`
- **Portfolio Risk & Attribution:** `ep_stats`, `portfolio_ep_splits`, `euler_cotvar`, `euler_cotvar_multi`, `portfolio_tvar_weighted_f32`, `loss_covariance_f32`
- **ELT Simulation, Copula Rank-Bridge & Reshaper:** `simulate_elt_beta_parallel`, `reconcile_area_yelt_to_all`, `aggregate_yelt_rows_parallel`, `iman_conover_sources_rust`, `emit_mapped_years_rust`, `map_cross_vendor_perils_rust`, `sort_yelt_parallel_rust`, `oep_aep_and_rps_rust`

---

## 5. Versioning, Errors & Governance Guarantees

- **Version Stability:** Routes under `/api/v1/*` follow additive backwards-compatibility rules; breaking changes require `/api/v2/*`.
- **Error Envelope:** Standard JSON `{"detail": "..."}` with HTTP `401` (unauthenticated/expired key), `403` (insufficient scope or license/feature restriction), `404` (missing entity), `409` (optimistic contract version conflict), and `422` (validation or DAG cycle error).
- **Traceability:** Every response includes `X-Request-ID` plus security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `HSTS` on TLS).
- **Secret Redaction:** `krk_*` tokens, `KRL1.*` licenses, and `Bearer` headers are automatically scrubbed from response bodies and error traces.
