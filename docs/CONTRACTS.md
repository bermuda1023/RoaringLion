# CONTRACTS.md — Canonical Enums, Schemas & Rules (Single Source of Truth)

Aligned with `ExposureEclipse/docs/CONTRACTS.md`. Every wire enum is `UPPER_SNAKE_CASE`, JSON keys are `camelCase`, currencies are explicit ISO 4217 codes (never silently mixed), and every computed figure carries a breadcrumb manifest ID.

## 1. Views of Risk (`ViewOfRisk`)

Two views only per deal:
- `UNADJUSTED` — simulation set exactly as supplied.
- `ADJUSTED` — `UNADJUSTED` with that deal's own versioned uplift set applied.

## 2. Granular Region-Peril & Peril Codes (`PerilCode`)

Canonical peril codes (superset of ExposureEclipse):
- `WS` — Windstorm / Hurricane / Typhoon
- `EQ` — Earthquake
- `CS` — Convective Storm (SCS)
- `FL` — Flood
- `WF` — Wildfire
- `FR` — Fire
- `WT` — Winterstorm
- `TR` — Terrorism
- `CY` — Cyber
- `ALL` — Filter wildcard only

Granular region-peril keys follow `<COUNTRY>-<SUB_REGION>-<PERIL>` (e.g. `US-FL-WS`, `US-FL-TRI-WS`, `US-TX-WS`, `US-SE-WS`, `US-CA-EQ`, `JP-KANTO-EQ`, `EU-DE-WS`).

## 3. Canonical YELT Schema

Columnar sorted by `(trial_id, day_of_year, event_id)`:
- `trial_id`: `uint32` (1..N simulation years)
- `event_id`: `uint64` (event identifier within `event_catalog_id`)
- `day_of_year`: `uint16` (1..365)
- `region_peril_key`: `string` (dictionary/integer-encoded in kernel)
- `loss_amount`: `float64`
- `currency`: ISO 4217 (`USD`, `EUR`, `GBP`, `JPY`, ...)
- `event_catalog_id`: `string` (single catalogue assumed in Phase 0, e.g. `SYNTH_CAT_V1`)

## 4. Layer & DAG Node Types (`NodeType`)

- Sources: `LOSS_SOURCE`, `PORTFOLIO_ROLLUP`, `INDUSTRY_INDEX_SOURCE`
- Transforms & Filters: `REGION_PERIL_FILTER`, `DATE_WINDOW_FILTER`, `LOSS_SIZE_FILTER`, `EVENT_ORDER_FILTER`, `COMBINATION`, `UPLIFT`, `FX_CONVERSION`
- Financial Terms: `OCC_XL`, `AGG_XL`, `QUOTA_SHARE`, `AGG_QUOTA_SHARE`, `SURPLUS_SHARE`, `STOP_LOSS`, `ILW_OPTION`, `GENERIC`
- Outputs: `PRICING_OUTPUT`, `YELT_OUTPUT`, `EP_OUTPUT`
  - `PRICING_OUTPUT` params `contractId` / `layerNodeId` link a CMS contract layer; its premium, written/signed lines and brokerage are applied to the node's input loss stream (restated to 100% of the upstream layer's placed share). Without a link it prices the layer feeding it. Results are returned as `pricing` on the node metrics. The link is 1:1: a second Pricing Output cannot claim the same CMS layer. When a programme graph uses any explicit link (or an explicitly unlinked Pricing Output), only linked Pricing Outputs roll up into contract totals, portfolio, optimizer and retro allocation.
  - `GET /api/graph-templates` returns blank-canvas node types (`source: BLANK`, `placement: BLANK`) and, for a programme, one CMS suggestion per contracted layer (`source: CMS`). `placement` is `EXISTING_LAYER` for this programme's own layer node, or `NEW_COPY` for a prior-year layer and for a programme whose graph has no layer node yet. Each CMS layer suggestion includes exactly one `pricingOutput` (`nodeType: PRICING_OUTPUT`, `offset` `{x: 320, y: 0}`). `params.contractId` is the programme that owns the contracted layer. `params.layerNodeId` is that layer's node id when the layer already exists; a programme with no layer node yet omits it, and placing the suggestion writes the new layer id onto the Pricing Output so the pair is still 1:1.
  - Dropping a CMS layer suggestion — by clicking it or dragging it onto the canvas — creates the layer only when that node is not already on the canvas, and ensures exactly one Pricing Output already joined by an edge. New nodes sit on the layer column (x of the existing layers, otherwise 600) with the Pricing Output on the same row. They are outside the blank-canvas drop zone (x 420–560 and y 80–260). If the 320 offset would fall inside that zone, the Pricing Output moves to x 600 on the same row. A layer already on the canvas is left where it is. A layer that already feeds a Pricing Output keeps that node and is not given a second one. The structuring palette shows that pair as a small tree (the layer, then its Pricing Output) before it is placed.
  - A Pricing Output accepts one incoming connection. Saving a second edge into a Pricing Output is rejected. Disconnect that edge the same way as any other edge, then connect the Pricing Output to a different graph layer. `contractId` and `layerNodeId` stay on the CMS layer that was bought. Rollup keeps that CMS layer's id, terms, signed line and premium, and uses the attached graph layer's losses. Premium and ROL are entered on the CMS layer. The graph layer shows deposit premium read-only through the pricing output attached to it. An unlinked Pricing Output can still be wired for a canvas preview and stays out of selective rollup.
  - A pricing output that already has a CMS identity and an incoming edge is bound. It is not offered again on a suggestion, click, drag, reconnect, or save, including on another programme. `GET /api/pricing-bindings` lists those bound CMS layers. The message is "This Pricing Output is already bound and cannot be used for another layer." Moving the feeder edge on the same graph does not change the CMS identity and is not a second bind.
  - A `LOSS_SOURCE` carries `lossFiles` from the ELT/YELT uploads on its sim set (region, peril, optional vendor such as RMS, AIR or KCC). An `INDUSTRY_INDEX_SOURCE` carries all `lossFiles` from the industry loss run so ILW programmes automatically expose every industry peril and region filter out of the box. A `PORTFOLIO_ROLLUP` carries `asOfDate` (point-in-time UNL portfolio snapshot date) and `lossFiles` from our own UNL portfolio so normal retro hedges automatically filter and price against our own UNL book at that point in time. A `REGION_PERIL_FILTER` offers only the regions, perils and exact pairs on the upstream source (`LOSS_SOURCE`, `INDUSTRY_INDEX_SOURCE`, or `PORTFOLIO_ROLLUP`). Saving a selection outside that set is rejected. Empty means unfiltered.
  - `GET /api/programmes/{id}/related` returns the renewal chain of that programme (same `chainId` or a `priorContractId` link), including the open programme. The structuring page uses that list. It does not load every programme.
  - `YELT_OUTPUT` param `view` (`ADJUSTED` | `UNADJUSTED`). `GET /api/programmes/{id}/nodes/{nodeId}/yelt` summarises the node's event losses, `/yelt/export?format=csv|parquet` downloads them, and `POST /yelt/save` registers them as a `DERIVED` simulation set.

Edge semantics:
- `sign`: `+1` (solid additive) or `-1` (dashed subtractive / inuring / deductible offset)
- `weight`: `float64` (default `1.0`)

## 5. Programme & Contract Status (`ProgrammeStatus`) & Direction (`ContractDirection`)

Aligned with ExposureEclipse (`BOUND` + dates in force = active portfolio):
- `SUBMISSION`, `INDICATIVE`, `QUOTED`, `AUTHORIZED`, `FIRM_ORDER`, `BOUND`, `BOUND_FOR_OPS`, `DECLINED`, `NTU`, `EXPIRED`, `PLANNED`

Contract direction (`ContractDirection` + `isHedge`):
- `ASSUMED` (`isHedge: false`) — **Long** (we sell coverage; adds risk, limit/collateral, and premium to portfolio).
- `EXTERNAL_RETRO` / `INTERNAL_CEDED` (`isHedge: true`) — **Hedge** (we buy coverage; pays hedge premium and reduces portfolio tail loss via recoveries).
- ILWs (`structure: ILW`, `instrument: INDUSTRY_INDEX`) live as regular programmes in Contracts and participate in portfolio rollups with their direction sign.
- Portfolio comparison endpoints: `GET /api/portfolio/rollup?includeHedges=true|false` and `GET /api/portfolio/comparison` return gross/long-only (`withoutHedges`), net-of-hedges (`withHedges`), and `accretion` metrics. Each `PortfolioRollupResponse` includes live `epCurve` (`PortfolioEpPoint`: `returnPeriod`, `probability`, `oep`, `oepTvar`, `aep`, `aepTvar` at return periods `[10, 25, 50, 100, 250, 500, 1000]`) plus `epByRegion`, `epByPeril`, and `epByRegionPeril` (`PortfolioEpSlice`, `dimension`: `TOTAL` | `REGION` | `PERIL` | `REGION_PERIL`).
- Portfolio-to-portfolio timeline & basis comparison: `GET /api/portfolio/compare/options` returns available `treatyYears`, `statuses`, `renewalPeriods`, `regionPerils`, contract metadata, and data-driven `presets` (`plan-vs-current`, `yoy-book`, `yoy-renewals`, `net-vs-gross`). `POST /api/portfolio/compare` accepts `{ portfolioA, portfolioB }` (`PortfolioSliceSpec` with `treatyYears`, `statuses`, `inceptionFrom`, `inceptionTo`, `includeHedges`, `view`, `totalCapital`, `programmeIds`) and returns `PortfolioCompareResponse` (`currency`, `portfolioA`, `portfolioB`, `delta`, `epDeltas`, `regionDeltas`, `perilDeltas`, `regionPerilDeltas`, `manifest`). Mixing currencies between `portfolioA` and `portfolioB` without `FX_CONVERSION` is rejected with HTTP 422. `SliceRollupRequest` (`POST /api/portfolio/rollup/slice`) also supports `treatyYears`, `inceptionFrom`, and `inceptionTo`.

The Portfolio Optimizer chooses its deals by status:
- `includedStatuses` lists the statuses whose deals form the portfolio. Any status is allowed, including `DECLINED`, `NTU` and `EXPIRED`. It is a body field on `POST /api/optimizer/solve`, `/frontier` and `/explore`, and a repeated query parameter on `GET /api/optimizer/candidates` and `/layers`.
- When it is omitted, `mode: CURRENT` uses `QUOTED`, `FIRM_ORDER`, `BOUND`, and `mode: FORWARD_PLANNING` uses every status except `DECLINED`, `NTU`, `EXPIRED`. An empty list is rejected with 422. `/solve`, `/frontier` and `/explore` also return 422 when the selection leaves no layer to optimize; `/candidates` and `/layers` return 200 with no deals. Assumed ILW-structure contracts never enter, whatever their status. Bound in-force ILW hedges are listed with the other in-force hedges so the participation book can see them; the solver still includes each hedge once.
- Every optimizer row (`deals[]`, `layers[]`, `initialLayers[]`) carries the deal's `status`. The candidate retro ILW hedge row is not a deal; it has `direction: EXTERNAL_RETRO` and `status: PLANNED`. The `/solve` and `/explore` responses echo the `includedStatuses` they were built from, and their manifest `parameters` record `included_statuses` (as requested, `null` for the defaults) and `effective_statuses`. Selecting a status never changes a deal's status.
- A deal enters at its recorded signed line whatever its status. A layer recorded at a 0% line (usual for a declined or NTU deal) has `currentShare` 0. It is evaluated at 100%, together with any 0%-line layer feeding it, so that its 100%-share loss, premium and limit are real figures the optimizer can scale; held layers keep the losses of the stored graph. At `granularity: DEAL`, a deal none of whose layers is held has `currentShare` 0 and its 100% is 100% of every layer.
- A layer priced through a Pricing Output link rolls up under the linked contract's status, and only when the programme whose graph prices it is itself in the portfolio (at `granularity: DEAL` the linked contract must be in it as well). With `includedStatuses` set, the linked contract's status must be selected too. Without it, the link resolves as it always has, against every contract that is not `DECLINED`, `NTU` or `EXPIRED`, so sending a mode's default statuses explicitly is not the same request as omitting the field.
- `GET /api/optimizer/candidates` lists the deals a portfolio would be built from, one page of programmes at a time (`limit` up to 100, `offset`, ordered by cedent, programme, id). `search` matches cedent, programme, broker or programme id, ignoring case. It returns:
  - `mode`, `view`, `search`, `limit` and `offset` as applied;
  - `includedStatuses` (the statuses in effect), `defaultStatuses` (the mode's defaults) and `usesDefaultStatuses` (true when the request named none);
  - `statusCounts[]`: `status`, `programmes`, `included`, `defaultIncluded` for every status;
  - `universeProgrammes` (programmes in the selected statuses) and `matchedProgrammes` (those also matching `search`);
  - `programmeIds` for the page and `layers[]`, the assumed layers those programmes' graphs roll up, each with its deal `status`. A layer that another programme's graph prices is listed with that programme;
  - `inForceHedgeLayers`, the bound and bound-for-ops retro already on the book (UNL and ILW) for the selected statuses, filtered by `search`. These are the same hedges `lockInForceHedges` holds. They are not copied into `layers[]` and they are not a second decision variable;
  - `retroCandidate`, the candidate retro ILW hedge, separate from the deals.
- `GET /api/optimizer/layers` is the unpaged catalog. It includes the non-ILW deals plus bound ILW hedges. The workbench's ±10%, ±band, and Lock All buttons apply to that catalog, not to the visible page. While `lockInForceHedges` is true the workbench shows those hedges locked at their current line and does not send a participation bound for them, including a band, lock, or exclusion stored earlier for a hedge the current search no longer lists, so the solver's keep-in-force path still wins. A layer that leaves the in-force set sends that stored bound again, including while a search is active and the hedge is absent from the filtered candidates page. The unpaged catalog is what decides that. A hedge that is still in force and only hidden by search still omits its bound. A candidates page past the last programme shows the go-back message; pinned in-force hedges are not drawn as that page's rows. The workbench no longer sends `maxLimitM` or `maxPremiumM`; the API still accepts both.
- Portfolio Optimizer objectives (`OptimizerObjective` on `POST /api/optimizer/solve`, `/frontier`, `/explore`): `MAX_EXPECTED_PROFIT`, `MAX_RETURN_ON_COLLATERAL`, `MAX_RETURN_ON_TVAR_250`, `MAX_RETURN_ON_TVAR_100`, `MAX_RETURN_ON_TVAR_1000`, `MAX_RISK_ADJUSTED_RETURN`, `MIN_TVAR_250`. The workbench dropdown offers three: max expected return (`MAX_EXPECTED_PROFIT`), best return per unit of tail, and return on trust collateral (`MAX_RETURN_ON_COLLATERAL`, expected underwriting profit divided by trust collateral). The tail choice is a return period of 1-in-100, 1-in-250, or 1-in-1000, sent as `MAX_RETURN_ON_TVAR_100`, `MAX_RETURN_ON_TVAR_250`, or `MAX_RETURN_ON_TVAR_1000`. `MAX_RISK_ADJUSTED_RETURN` and `MIN_TVAR_250` remain accepted by the solver and are not shown in the workbench. The tail-ratio and collateral objectives solve a fractional LP/MILP via Dinkelbach's method with a max-return polish, subject to every constraint row that is set (including `maxTvar100M` and `maxTvar250M` when those rows are present).
- The workbench's 1-in-100 and 1-in-250 tail limits are ordinary Tail VaR constraint rows (the screen opens at $95m and $115m, all perils). The tightest portfolio-wide row at each of those return periods is sent as `maxTvar100M` or `maxTvar250M`. A Tail VaR row with a region, or any other return period, stays in `tvarCaps`. Every set row — Tail VaR, region-peril, EL/capital, return on capital, single cedent, and the cat-portfolio policy rows — is a hard limit in the same HiGHS model. An empty or removed row is `null` and is not a cap. The old `1000000` figure is ignored, not applied. A solved book that breaks any set row is `Infeasible`, not `Optimal`. Return on Capital (`rocConstraints`) stays a minimum return at a return period, not an objective.
- Optimizer Return / Risk metrics:
  - `PortfolioMetricsSnapshot` (on `/explore`) exposes `stdDevM`, `returnToTvar100`, `returnToTvar250` (matching `riskRewardRatio`), `returnToTvar500`, `returnToTvar1000`, `returnToStdDev`, and `returnOnCollateralPct` (expected underwriting profit as a percent of deployed collateral, 0 when no collateral is posted), alongside auto-calculated `deployedCollateralM` (`sum(max(0, (limit - depositPremium) * share))` for assumed layers plus `sum(max(0, depositPremium * share))` for hedge positions), `fundCapitalM`, `capitalUtilizationPct`, `capitalHeadroomM`, and `capitalExceeded`.
  - **Fund Capital vs Deployed Capital**: `totalCapital` (Fund Capital) is user-configurable; Deployed Capital is always derived via `max(0, (limit - depositPremium) * signedLine)` for assumed (`Long`) layers plus `max(0, depositPremium * signedLine)` for hedge (`EXTERNAL_RETRO` / `INTERNAL_CEDED`) layers (since buying a hedge consumes upfront cash from deployable capital). `PortfolioRollupResponse` exposes `capitalUtilizationPct`, `capitalHeadroomM`, and `capitalExceeded`. The optimizer enforces `Deployed Capital <= Fund Capital` across both assumed and hedge positions (with `effective_max_deployed = min(totalCapital, maxDeployedCollateral)` when `maxDeployedCollateral` is also given). `OptimizerLayerCatalogItem` exposes `capital1xM`, `OptimizedLayerRow` exposes `limit1xM`, `premium1xM`, and `optimalCapitalM`, `OptimizerCandidatesPage` exposes `universeDeployedCapitalM`, `universeMaxLayerLimit1xM`, `universeMaxLayerLabel`, `universeMaxCedentLimit1xM`, and `universeMaxCedentName`, and `OptimizerResponse` / `FrontierExplorerResponse` expose `fundCapitalM` (plus `beforeDeployedCapitalM` / `afterDeployedCapitalM` on `/solve`).
  - **Line Participation Bounds & Auto Banding**: `LayerParticipationBound.minShare`, `maxShare`, `OptimizerRequest.maxLineSizeShare`, and catalog `defaultMaxShare` are hard-capped at `1.0` (`100%`), with `0 <= minShare <= maxShare <= 1.0`. Relative `±X%` auto-banding scales held lines (`currentShare > 0`) to `[cur * (1 - X/100), min(100%, cur * (1 + X/100))]` and keeps 0%-line deals optimizable at `0%–100%`.
  - **Constraint Conflict Detection**: `OptimizerResponse` and `FrontierExplorerResponse` expose structured `conflicts[]` (`ConstraintConflict`: `kind`, `severity` in `ERROR | WARNING`, `cedentName`, `capLimitM`, `requiredMinLimitM`, `maxPossibleLimitM`, `excessM`, `message`, `offendingLayers[]` of `ConflictLayerDetail`) covering `SINGLE_CEDENT_MIN_EXCEEDS_CAP`, `SINGLE_CEDENT_MILP_BLOCKS_LAYER`, `SINGLE_CEDENT_CLIPS_LAYER_MAX`, `SINGLE_CEDENT_CAP_EXCEEDS_LARGEST_MAX`, and `FUND_CAPITAL_MIN_EXCEEDS_CAP`; infeasible submissions return `status: "Infeasible"` with full structured `conflicts[]`.
  - The workbench stars and selects the feasible frontier point that wins the objective that was run, and it opens the chart on that objective's axes. Max expected return uses expected return on Y. Return on trust collateral uses return on collateral on Y, not mean return on fund capital. A tail objective uses that tail ratio on Y. Mean return on capital stays a Y axis the user can switch to. Switching axes does not move the star. `recommendedIndex` is unchanged.
  - `FrontierExplorerResponse` exposes `peakReturnToTvar100Index`, `peakReturnToTvar250Index`, `peakReturnToTvar1000Index`, and `peakReturnToStdDevIndex`. The curve is traced by maximizing expected profit at each 1-in-250 budget that does not exceed a set 1-in-250 cap. A set 1-in-100 cap stays at that row; it is not replaced by the 1-in-250 budget. For `MAX_RETURN_ON_TVAR_*` and `MAX_RETURN_ON_COLLATERAL`, `/explore` places the exact fractional solution on the frontier only when that book meets every set constraint. `recommendedIndex` is a point whose status is `Optimal` or `Feasible` under those constraints. For a tail-ratio objective it is the legal point with the highest ratio for the selected return period. For `MAX_RETURN_ON_COLLATERAL` it is the exact slot when that slot is legal, otherwise the legal point with the highest collateral return. For `MAX_EXPECTED_PROFIT` it is the pinned budget point when that solve is legal, otherwise the legal point with the highest expected profit. If no point is legal, every point is `Infeasible` and `recommendedIndex` is 0.
  - **Frontier Deal Stability (`dealStability`)**: `FrontierExplorerResponse` exposes `dealStability` (`DealStabilitySummary`), derived strictly from the solver's actual participation vectors `W = [w_1, ..., w_K]` across all feasible (`Optimal` / `Feasible`) frontier points, resolved participation bounds `[lb, ub]`, and `currentShare` (no independent deal re-scoring). Each candidate row (`DealStabilityRow`) is classified into one of three `DealStabilityBucket` values (`CONSISTENT_GROW`, `CONSISTENT_SHRINK`, `UNSTABLE`) using explicit thresholds (`DealStabilityThresholds`):
    - `boundTolerance = 0.02`, `deltaTolerance = 0.02`, scaled down to `0.20 * (ub - lb)` for narrow bands so min/max bands stay disjoint; `consensusFraction = 0.70`; dispersion cutoffs `dispersionIqrCutoff = 0.25` (interquartile range `Q3 - Q1`) and `dispersionStdCutoff = 0.30` (population std dev `ddof=0`).
    - Locked / zero-span layers (`locked` or `ub - lb <= 1e-6`) classify as `UNSTABLE` (`locked: true`, `stabilityScore: 0`).
    - At each feasible point `k`: `atMax = w_k >= ub - effBoundTol`, `atMin = w_k <= lb + effBoundTol`, `grown = w_k >= currentShare + effDeltaTol`, `shrunk = w_k <= currentShare - effDeltaTol`, `growSignal = (atMax and not shrunk) or grown`, `shrinkSignal = (atMin and not grown) or shrunk`.
    - A deal is `UNSTABLE` if `iqrShare >= 0.25` or `stdShare >= 0.30`; else `CONSISTENT_GROW` if `growSupport >= 0.70` and `shrinkSupport < 0.30`; else `CONSISTENT_SHRINK` if `shrinkSupport >= 0.70` and `growSupport < 0.30`; else `UNSTABLE`.
    - `growThemes` and `shrinkThemes` (`StabilityBucketThemes`) aggregate top cedents, regions, and perils (counts, deployed capital `$M` & `%`, expected return `$M` & `%`) from the same participation vectors (`growThemes` uses frontier-mean optimal capital/return over frontier-mean portfolio totals; `shrinkThemes` uses current-book capital/return over initial portfolio totals; multi-region/peril layers apportion evenly across unique regions and perils to conserve totals).
  - `OptimizerResponse` (on `/solve`) echoes `objective` alongside `before/afterTvar100M`, `before/afterTvar1000M`, and `before/afterReturnToTvar100/250/1000`; `FrontierPoint` (on `/frontier`) exposes `returnToTvar250`.

## 6. Deterministic Loss Source Types (`LossSourceType`)

- `MANUAL`, `BORDEREAUX_UPLOAD`, `EXPOSURE_ECLIPSE`, `HISTORICAL_EVENT`, `PROGRAMME_HISTORY`, `CLAIM`, `STOCHASTIC_PICK`, `SCENARIO_INVENTED`, `SCENARIO_PERTURBED`

## 7. Lineage Link Types (`LinkType`)

- `DERIVED_FROM`, `USES_STRUCTURE`, `USES_LOSSES`, `USES_UPLIFT`, `BRANCHED_FROM`, `BOUND_AS`, `SUPERSEDES`, `HEDGED_BY`, `EXPORTED_FROM`

## 8. Currency & Traceability Rules

1. Never silently mix currencies. Every monetary field carries `currency`.
2. Every calculated response carries `manifestId` and `breadcrumb[]` linking back to input entity IDs, versions, content hashes, and assumptions.
3. Deterministic and stochastic runs call the exact same financial-terms code in `engine/` (verified by parity tests).
