# Multi-Vendor Catastrophe Modeling, Copula Bridging & Experience Mix Architecture

Behind-the-scenes mathematical and systems reference for how RoaringLion / Kraken resolves Moody's RMS, Verisk AIR Touchstone / Touchstone Re, KCC, Historical Burn, and Parametric Pareto models across Structuring Studio, Deal Analytics, Deal Tear-Sheets, Portfolio Rollups, the Rust/HiGHS Portfolio Optimizer (local and Modal), Renewal Rate Change (RARC), and Exposure & Map.

---

## 1. Two Firm-Wide Governance Settings (`/settings` → Cat Model Connections)

Persisted in `DeskPreferenceRecord` (`cat_model_connections` and `cat-master-catalog`, kept bi-directionally synchronized in `backend/app/services/cat_model_connections.py` and `backend/app/services/master_catalog.py`):

1. **Primary Portfolio Rollup Model (`primaryRollupVendor`: `"RMS"` | `"AIR"`, default `"RMS"`)**
   - Defines the active 100,000-year master simulation clock for all portfolio-level trial math (`OEP`, `AEP`, `VaR`, `TVaR`, `Euler Co-TVaR`, `Return-on-TVaR` optimization) and all `UNADJUSTED` portfolio metrics.
2. **Preferred Exposure Database (`defaultExposureSource`: `"RMS"` | `"AIR"`, default `"RMS"`)**
   - Resolves geospatial TIV when *both* an `RMS EDM` run and an `AIR CEDE` run are ticked on a programme's `LOSS_SOURCE` node for the same peril, guaranteeing county/location TIV is never double-counted across vendor schemas.

---

## 2. Canonical Vendor YELT Resolution (`backend/app/services/vendor_yelts.py`)

Every evaluation endpoint (`POST /api/programmes/{id}/evaluate`, `GET /api/programmes/{id}/layer-peril-el`, `GET /api/programmes/{id}/deal-analytics`, `GET /api/portfolio/rollup`, `POST /api/optimizer/*`, and Tear-Sheet / Dossier exports) resolves a contract's simulation table through `resolve_contract_model_selection(c, requested_vendor=..., requested_sim_set_id=...)`.

### 2.1 Strict Per-Run Peril Masking
Each ticked `CatModelRunRecord` in `LOSS_SOURCE.params.selectedJobIds` is masked strictly to its own `perils_json` (normalizing `SCS -> CS` and `FR -> WF`) *before* any merge or DAG pass. A single-peril job (e.g. `AIR WS`) backed by a multi-peril underlying simulation file never leaks unselected perils. If `selectedJobIds` is an empty list `[]`, the deal resolves to an empty `YeltTable` and `layer_no_loss_data` flags `noLossData = True`.

### 2.2 Additive Same-Vendor Sub-Portfolio Merging & Custom Groupings
Because excess-of-loss deductibles and limits are non-linear:
$$\min(L, \max(0, X_1 + X_2 - A)) \neq \min(L, \max(0, X_1 - A)) + \min(L, \max(0, X_2 - A))$$
multiple ticked runs belonging to the **same vendor** (e.g. Personal Lines `PORT_1_RES` + Commercial Lines `PORT_2_COM`, or separate `WS` + `CS` runs) are merged additively at `(trial_id, day_of_year, event_id, rp_id)` via vectorized `np.lexsort` + `np.add.reduceat` into a deterministic cached `sim-vmerge-{vendor}-{hash}` `YeltTable` (excluded from user-facing `/api/sim-sets` listings) *before* entering the DAG:
- **Custom Groupings (`YeltTable.group_losses`)**: When runs carry free-text labels in `LOSS_SOURCE.params.groupingByRun` (e.g. `Personal`, `Commercial`), `ensure_merged_yelt_id` stores 1:1 index-aligned unadjusted per-group loss arrays on `YeltTable.group_losses` (transported inside zstd Parquet columns `grp::<GROUP>` to stateless Modal workers in `optimizer_dispatch.py`). Downstream `REGION_PERIL_FILTER` nodes with `params.customGroupings` multiply each combined occurrence by $\text{clip}(\sum_{g \in G} X_{i,g} / X_i, 0, 1)$, routing sub-portfolios cleanly to dedicated layer towers while unfiltered branches still erode attachments against combined loss $X_i$.
- **Duplicate Portfolio/Peril Guardrail**: `findOverlappingSameVendorRuns` in `LossSourceRunsModal.tsx` detects when two ticked runs share the same `Vendor + Portfolio + overlapping Peril`, displaying an amber `!` warning banner while permitting intentional additive summing.

### 2.3 Multi-Vendor Ordering & Missing-Peril Iman-Conover Copula Bridging
When two or more vendors (e.g. `RMS` and `AIR`) are ticked on a deal:
1. **Per-Vendor Studio Evaluation**: Structuring Studio orders columns with `primaryRollupVendor` first (`studioModelSpecs[0]`) and evaluates each vendor column via explicit `?vendor=RMS` and `?vendor=AIR` passes (never overwriting secondary vendor requests with `LOSS_SOURCE.params.simSetId`).
2. **Overlapping Perils in Portfolio Rollup**: Any peril present in `primaryRollupVendor` (e.g. `WS` modelled in both `RMS` and `AIR`) uses **only `primaryRollupVendor` (`RMS`)** in the deal's trial vector — zero double-counting.
3. **Missing Peril in Primary Model (`AIR -> RMS Equivalent` Bridge)**:
   - If a peril (e.g. `CS` or `WF`) is modelled in a secondary ticked vendor (`AIR`) and **completely absent** from `primaryRollupVendor` (`RMS`), omitting it would create a portfolio tail blind spot and a `$0`-TVaR free-lunch exploit in the HiGHS/Rust optimizer.
   - `resolve_contract_model_selection` extracts only the missing peril(s) (`missing_perils = sec_perils - covered_perils`) from `AIR`, maps them onto the `RMS` 100,000-year master clock via `map_cross_vendor_to_master` (`backend/app/engine/trial_map.py`) using an **Iman-Conover Gaussian Copula** at configured peril-region correlation $\rho$ (default $\rho = 0.70$ when the master catalog has activity in that region-peril, or $\rho = 0.00$ independent years when absent from master), and merges them into the deal's composite rollup `YeltTable` for **both `UNADJUSTED` and `ADJUSTED`** views. Tables on one vendor catalogue share one whole-year map onto the master clock, so the same vendor event lands in the same book year for every deal; the full rules are in `docs/CONTRACTS.md` (Portfolio master catalogue & cross-vendor roll-up).
   - **Performance & Persistence**: Computing a 100,000-year Iman-Conover rank map takes **~15–40 ms per peril** in NumPy ($O(N \log N)$ `argsort` + `searchsorted`) and is **persisted once** as a content-hashed `-b100k` Parquet file. Subsequent Deal Analytics, Portfolio Rollup, and Optimizer calls read the cached 100k table directly without re-running the copula.
   - **Per-Peril Vendor Uplift Provenance (`YeltTable.peril_vendor_map`)**: Records `{peril: source_vendor}` (e.g. `{"WS": "RMS", "CS": "AIR"}`). On `ViewOfRisk.ADJUSTED`, `apply_deal_view` (`backend/app/engine/slice_runner.py`) applies `RMS`'s `UpliftRule`s to `WS` and `AIR`'s `UpliftRule`s to bridged `CS` when `Scale models separately` is active.
   - **Explicit Audit/UI Disclosure**: Bridged perils are surfaced on the `LOSS_SOURCE` node inspector (`Copula peril bridge: CS (AIR -> RMS 100k clock)`) and in `DealAnalyticsResponse.limitations`.

---

## 3. Unadjusted vs. Adjusted Portfolio & Experience Mix Math

### 3.1 Exact 100%-Basis Per-Peril Layer Attribution
`GET /api/programmes/{id}/layer-peril-el` divides each layer's Rust event stream by `_priced_placed_share(node, programme=prog)` — the exact participation factor `slice_runner.py` multiplied into the kernel payout — guaranteeing `(Review Statistics Placed-Share EL) / PlacedShare === (Experience Mix 100%-Basis EL)` across both primary and secondary vendor columns.

### 3.2 `Not Modelled (—)` vs. `Modelled $0.00m`
`LayerPerilCatElRow.modelled_perils` lists every peril actually present in that vendor's YELT / ticked runs:
- Peril $\in \text{modelled\_perils}$ with zero layer recovery $\implies$ **`$0.00m`** (genuine modelled zero, e.g. high attachment).
- Peril $\notin \text{modelled\_perils}$ $\implies$ **`null` (`—` Not Modelled)** in `perilElsFor` and secondary vendor `elByLayerPeril`.
- Any peril that is `Not Modelled` in `primaryRollupVendor` and modelled in an active secondary vendor automatically defaults its Experience Mix row to **100% Secondary Vendor Adjusted** (e.g. `100% AIR Adjusted`).
- **Transparent `100%` Column Presets & Manual Overrides**: Clicking a `100%` column-header preset (e.g. `100% AIR Adjusted` or `100% RMS Adjusted`) automatically shifts any unmodelled (`—`) peril rows onto `100%` in an available model directly in the UI so displayed weights and `Mix EL` always match Deal Analytics to the penny. Underwriters can still override any individual row afterward; if weight is manually placed on an unmodelled (`—`) cell, the amber badge explicitly warns that Deal Analytics falls back to the Adjusted cat model until changed.

### 3.3 Vendor-Keyed Blend Persistence & Invariance Under Primary Model Switches
`LayerPerilElFitRecord.extra_models_json` persists `{"primaryVendor": "RMS", "extraModels": [...]}` (`backend/app/engine/pareto_burn.py`):
- Swapping `primaryRollupVendor` in Settings between `RMS` and `AIR` preserves each vendor's exact saved percentage weights (`weightsFromSaved` / `extraWeightsFromSaved` in `experienceBlend.ts` and `_row_delta(..., active_vendor=...)` in `experience_blend.py`).
- Saving `/graph`, `/uplifts`, or Skew calibration triggers `refresh_saved_peril_el_snapshots` on the server and `mark_results_stale()` on `calc_cache.py`, keeping stored 100%-basis EL baselines and cached portfolio rollups synchronized without waiting for browser mount cycles.

### 3.4 Adjusted Expected Loss & Reinstatement Premium (`Expected RIP`) Scaling
- **`UNADJUSTED` View**: Portfolio & deal EP curves, `EL`, `Expected RIP`, and `Expected Profit` come strictly from the unadjusted `Primary Portfolio Rollup Model` (plus any unadjusted copula-bridged missing perils). Experience Mix is never read on `UNADJUSTED`.
- **`ADJUSTED` View**:
  - **Risk / Tail Curves (`OEP`, `AEP`, `VaR`, `TVaR`, `Euler Co-TVaR`)**: Come from the `Primary Portfolio Rollup Model` with Adjusted house uplifts / skew curves applied.
  - **Expected Loss (`EL`)**: Applies Experience Mix delta $\Delta_{\text{EL}} = (\text{EL}_{\text{blended},100\%} - \text{EL}_{\text{baseline},100\%}) \cdot s$ for every peril row whose weights sum to `100%`.
  - **Expected Reinstatement Premium (`economics_expected_rip`)**: On `OCC_XL` layers with paid reinstatements ($K$ reinstatements at rate $r$ on deposit premium $P_s = P_{100\%} \cdot s$), Expected RIP scales consistently with the blended Expected Loss and caps strictly at maximum contractual reinstatements:
    $$\text{RIP}_{\text{adj}} = \min\!\left(K \cdot r \cdot P_s,\; \text{RIP}_{\text{model}} \cdot \frac{\text{EL}_{\text{blended}}}{\text{EL}_{\text{model}}}\right)$$
    (using pro-rata fallback $\min(K \cdot r \cdot P_s,\; \text{EL}_{\text{blended}} \cdot r \cdot P_s / L_s)$ when $\text{EL}_{\text{model}} = 0$ and $\text{EL}_{\text{blended}} > 0$). Applied identically across `pricing_link.py`, `deal_analytics.py`, `slice_runner.py`, `optimizer.py`, and `allocation.py`.

### 3.5 Bounded Deal Analytics LRU Cache (`backend/app/services/deal_analytics_cache.py`)
Because changing Experience Mix weights on a deal **never** changes any 100k-trial EP curve, `VaR`, `TVaR`, or retro recovery (only `ADJUSTED`-view scalar `EL`, `Expected RIP`, `Expected Profit`, `Economic Capital = TVaR - Profit`, and `RoC`):
- `dispatch_deal_analytics` caches the compact JSON `DealAnalyticsResponse` (~30–60 KB, zero 100k-trial arrays) in a thread-safe bounded LRU (`MAX_ENTRIES = 64`, ~3–4 MB RAM total across all concurrent users) keyed by the SHA-256 structural hash of `(subject, book, other deals' Experience Mix fits, all YELT content hashes, primaryRollupVendor)`.
- On Experience-Mix-only edits, `_reproject_response` updates `ADJUSTED` node/programme/marginal economics and recomputes `build_portfolio_roc` in **~2–5 ms** without re-evaluating 500 book programmes or waking a Modal container, with an automatic invariant check falling back to full evaluation for linked foreign layers or zero-clamped edge cases.

---

## 4. Apples-to-Apples YoY Renewal Rate Change (`profile.rateChangeModelVendor`)

Stored on `ProgrammeProfile.rate_change_model_vendor` (`"PRIMARY"` | `"RMS"` | `"AIR"`, default `"PRIMARY"`):
- Defaults to `"PRIMARY"` (evaluating YoY RARC on the firm's Primary Portfolio Rollup Model).
- When last year's expiring treaty (`priorContractId`) was priced in the other vendor model (e.g. `AIR`), selecting `"AIR"` (or `"RMS"`) on the Rate Change panel evaluates both `current` and `prior` DAGs on that vendor (`requested_vendor=rc_req_v`) across Programs Dossier, Deal Tear-Sheet, and UW Memo without modifying portfolio rollup settings.

---

## 5. Geospatial Exposure Lineage Parity (`backend/app/exposure/`)

`active_exposure_spec_for_contract` (`edm_lineage.py`) traces ticked `LOSS_SOURCE` runs back to exact `(edmName, portfolioId, perils, vendor)` tuples and enforces identical filtering across:
1. County choropleths & TIV histograms (`geography_rows_for_programme` & `programme_rollup_currencies` in `edm_rollups.py`)
2. Drawn-Shape polygon TIV scans (`parquet_paths_for_programme(..., contract=c)` in `shape_tiv.py`)
3. Wildfire Radius Clause scans (`wildfire_radius.py`)
4. Deterministic portfolio & deal location stress tests (`portfolio_stress.py`)
5. Kraken Ask state-level exposure comparisons (`kraken_ask.py`)
6. **Spatial Diff Map Modes & Active DB Lineage (`catalog.py`, `edm_rollups.py`, `ExposureMap.tsx`)**:
   - **Active `Map DB:` & Single-DB Deduplication**: When no explicit `LOSS_SOURCE` run is saved yet, `_filter_rollup_rows_by_contract` selects the single preferred stored database (avoiding summing `DEMO_*` + `RMS EDM` + `AIR CEDE` together) and displays the active database on both the programme card (`Database`) and the `Loss → Exposure Lineage` bar (`Map DB:`).
   - **Per-County & Per-State `YoY` Map (`yoy_geographies`)**: Joins current-year geographies with `prior_contract_id` geographies by `(geography_id, peril)`, including dropped prior-year counties (`tiv_m = 0, yoy_pct = -100%`) without polluting normal TIV mode, and exposes prior-year linkage metadata (`priorProgrammeId`, `priorTreatyYear`, `priorUniqueCode`, `yoyTivDeltaM`) on the active programme card.
   - **Map-Driven `Compare EDM vs CEDE`**: `compare_programme_exposure_sources` returns full map-ready county geometries (`geographies`) so differences (`Right − Left`) render directly on the Mapbox diverging choropleth / 3D-bar layer with `Δ $M` | `Δ %` toggle and `⇄` database swap.

---

## 6. Region-Peril Experience Mix & Quoted Estimated-Line Scaling

- **Expandable Peril → Region-Peril Blending (`experience_blend.py`, `pareto_burn.py`, `LayerElBlendMatrix.tsx`)**:
  - `LayerPerilElFitRecord.peril` stores either a canonical parent peril code (`WS`, `EQ`, `CS`, `WF`, `WT`) or a hyphenated Region-Peril key (`US-FL-WS`, `US-TX-WS`, `US-NE-WT`, etc.).
  - When any child Region-Peril fit for `(layer_id, parent_peril)` sums to `100% ± 0.5%`, `_experience_delta` adds `parent_peril` to `rp_covered_perils` and skips the parent row so losses are never double-counted.
  - Full weight saves (`save_layer_peril_fits(..., losses_only=False)`) automatically prune omitted hyphenated Region-Peril rows for the saved layers so switching back to a parent peril takes effect immediately.
- **Quoted Estimated-Line `1x` Event Scaling (`pricing_link.py`, `deal_analytics.py`)**:
  - `RollupLayerEntry.event_scale_1x` carries the direct `1.0 / kernel_share` multiplier separately from `event_scale` (`book_share / kernel_share`), ensuring `_full_events` in `deal_analytics.py` preserves exact `100%` and `estimated_signed_line` curves even when `signed_line == 0.0` on a `QUOTED` deal.

---

## 7. Model Comparison YoY EP & Formula-Driven Excel Tear-Sheet

- **Model Comparison · Year-over-Year EP (`backend/app/services/model_yoy_ep.py`, `ModelYoyComparison.tsx`)**:
  - `POST /api/programmes/{programme_id}/model-yoy-ep` evaluates any DAG node (defaulting to `LOSS_SOURCE`, rescaling Layer nodes to `100%` basis for like-for-like YoY comparison across changing shares) through the Rust `portfolio_ep_splits` kernel at user-editable return periods (`[5, 10, 25, 50, 100, 200, 250, 500, 1000, 10000]` by default, displayed High → Low with header click-to-reverse sorting).
  - Resolves `prior_contract_id`, auto-matches the equivalent prior-year node, normalizes cross-vendor peril codes (`SCS` → `CS`, `FR` → `WF`), and aligns active vendors strictly without leaking unticked models.
- **Formula-Driven 6-Tab Excel Deal Tear-Sheet (`backend/app/services/tearsheet_excel.py`)**:
  - `GET /api/exports/programme-tearsheet/{programme_id}/excel` produces a color-coded `.xlsx` workbook (`Executive Summary`, `Layer Structure`, `Experience Mix`, `Marginal & RoC`, `Model EP YoY (Unadj)`, `Model EP YoY (Adj)`) using live Excel formulas (`SUM`, `SUMIF`, `IF`, and cross-sheet references).
  - `Layer Structure` separates Active/Bound rollup layers from excluded/unplaced/foreign-linked canvas layers; `Experience Mix` marks overridden parent rows `"RP OVERRIDE"`, marks incomplete rows `"NO"`, and totals `Base`, `Blended`, and `Delta` strictly over active rows with `=SUMIF(..., "YES", ...)` so neither overridden parents nor incomplete leftover rows are counted; `Marginal & RoC` emits a single `Deployed Collateral` row and links High → Low tail RoC capital directly to the Marginal Tail Impact table.

---

## 8. Shadow Model-Update Campaigns, What-If Portfolio Branches & Lazy Deal File Buckets

- **Core 5 Peril Taxonomy (`docs/CONTRACTS.md`, `enums.py`, `sim_generator.py`)**:
  - Core catastrophe perils across simulation catalogues, cat-model recipes, exposure rollups, burn/PCS catalogs, and optimizer tail constraints are `WS` (Hurricane / Windstorm), `EQ` (Earthquake), `CS` (Severe Convective Storm / SCS), `WF` (Wildfire), and `WT` (Winterstorm, e.g. `US-NE-WT`), alongside secondary perils `FL`, `FR`, and `TR` (`CY` Cyber removed).
- **Non-Destructive Shadow Model-Update Campaigns (`cat_models.py`, `cat_model_recipes.py`, `branching.py`, `main.py`)**:
  - `POST /api/cat-models/book-revaluation` executes a non-destructive model-update study (e.g. `AIR WS → v13.0`):
    1. Resolves each evaluated deal's active 100k-master-aligned `YeltTable` and records real shadow jobs (`is_shadow=True`, `campaign_id`, `sim-shadow-job-...`) in `CatModelOrchestrator` (`GET /api/model-runs`) without mutating contract `sim_set_id`, `exposure_eclipse_programme_id`, `lineage_links`, `programme_model_recipes`, or ticked `LOSS_SOURCE` runs.
    2. Splices **only** the updated peril's events into a persisted shadow composite `SimSet` (`sim-shadow-comp-{campaign_id}-{programme_id}`, filtered out of user-facing `/api/sim-sets` listings alongside `sim-vmerge-*`) while keeping all other perils, layer structures, signed lines, and experience blends identical to the as-bound deal.
    3. Saves a **What-If Portfolio Branch** (`PortfolioBranchRecord.overrides_json` storing `simSetOverrides`, `scopeProgrammeIds`, and `studyMeta`). `apply_branch_overrides` deep-copies affected `ProgrammeDeal`s and rewrites `LOSS_SOURCE` nodes on the shadow copy to point to the spliced shadow `SimSet`.
    4. Exposes saved studies as 1-click presets (`study-{branchId}`) and selectable What-If Branches in `GET /api/portfolio/compare/options` and `POST /api/portfolio/compare` (`/portfolio/compare`) for full side-by-side 100k-trial OEP, AEP, TVaR, and Region/Peril/Region-Peril comparison against the untouched `Current As-Bound Book`.
- **Lazy Programme File Buckets & AI Legal Contract Stage Triage (`programme_files.py`, `routes_intake.py`, `ProgrammeIntakePanel.tsx`)**:
  - Files dropped on `/<programmeId>/files` target four canonical buckets (`SUBMISSION`, `LEGAL_CONTRACT`, `CORRESPONDENCE`, `PRICING`) stored under `<data_dir>/programme_files/<TreatyYear>/<Cedent - Programme>/<Bucket>[/<Stage>]/`.
  - Directories are created lazily on disk only when the first file is placed into a bucket and pruned automatically via `prune_empty_bucket_dirs` whenever files are moved or deleted.
  - Files dropped into `LEGAL_CONTRACT` run `classify_legal_contract_stage` (LLM JSON classification via `complete_json_agnostic` with deterministic filename/text keyword fallback) to route into `Draft`, `FOT`, or `Final`, with manual 1-click stage/bucket relocation via `PATCH /api/programmes/{id}/files/{draft_id}/{att_idx}/location`.
