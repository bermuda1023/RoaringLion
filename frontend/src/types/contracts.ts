export type ViewOfRisk = 'UNADJUSTED' | 'ADJUSTED';
export type ModelVendor = 'RMS' | 'AIR';

export interface ModelView {
  vendor: ModelVendor;
  nativeSimSetId: string;
  bookSimSetId: string;
  regionPerils: string[];
  sourceFormat: string;
}
export type ContractDirection = 'ASSUMED' | 'INTERNAL_CEDED' | 'EXTERNAL_RETRO';
export type StructureType = 'OCC_XL' | 'AGG_XL' | 'QUOTA_SHARE' | 'STOP_LOSS' | 'CASCADING' | 'ILW' | 'CAT_BOND';
export type InstrumentType = 'UNL' | 'INDUSTRY_INDEX' | 'PARAMETRIC' | 'HYBRID';
export type IlwTriggerType = 'BINARY' | 'PRO_RATA' | 'AGGREGATE' | 'SECOND_EVENT';

export interface BreadcrumbStep {
  entityType: string;
  entityId: string;
  label: string;
  version?: string | null;
  contentHash?: string | null;
}

export interface RunManifest {
  manifestId: string;
  runType: string;
  createdAt: string;
  actor: string;
  engineVersion: string;
  inputHashes: Record<string, string>;
  parameters: Record<string, unknown>;
  outputHash: string;
  breadcrumb: BreadcrumbStep[];
}

export interface CurvePoint {
  lossThreshold: number;
  factor: number;
}

export interface UpliftRule {
  regionPerilKey: string;
  region?: string | null;
  peril?: string | null;
  /** Optional vendor scope (e.g. 'RMS', 'AIR'). Absent/null means shared across all models. */
  modelVendor?: string | null;
  /** Growth or scaling, including a quota share that was not in the cat model. 1 = no change. */
  growthFactor?: number | null;
  /** Insurance-to-value load. 1 = no load. */
  itvLoad?: number | null;
  /** Loss-and-expense load. 1 = no load. */
  leLoad?: number | null;
  /** growth × ITV × LAE (growthFactor × itvLoad × leLoad). This is the factor the kernel applies. */
  flatSeverityFactor: number;
  curvePoints: CurvePoint[];
  additiveLoad: number;
  minLoss?: number | null;
  maxLoss?: number | null;
  note?: string | null;
  /** PARETO when the curve was written by Pareto calibration. Absent on a hand-entered uplift. */
  calibrationSource?: 'PARETO' | null;
  calibrationMode?: 'OEP' | 'LAYER_EL' | null;
  /** Event-frequency scale applied with the curve. 1 means severity only. */
  frequencyFactor?: number | null;
}

export interface UpliftSet {
  upliftSetId: string;
  name: string;
  version: number;
  rules: UpliftRule[];
  contentHash: string;
}

export interface GraphNodeSpec {
  nodeId: string;
  nodeType: string;
  label: string;
  params: Record<string, unknown>;
  position: { x: number; y: number };
}

export interface GraphEdgeSpec {
  edgeId: string;
  source: string;
  target: string;
  sign: number;
  weight: number;
}

export interface GraphSpec {
  graphId: string;
  name: string;
  version: number;
  currency: string;
  nodes: GraphNodeSpec[];
  edges: GraphEdgeSpec[];
  contentHash: string;
}

export interface ProgrammeDeal {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  treatyYear: number;
  renewalPeriod: string;
  office: string;
  underwriter: string;
  broker: string;
  status: string;
  direction?: string;
  isHedge?: boolean;
  /** Long assumed retro. Standard reinsurance leaves this unset or false. */
  isInwardsRetro?: boolean;
  /** In-place UNL retro. Unset on a draft means the standard UNL / inwards retro / ILW rule. */
  retroEligible?: boolean | null;
  structure?: string;
  instrument?: string;
  inceptionDate?: string | null;
  expiryDate?: string | null;
  portfolioSnapshotDate?: string | null;
  currency: string;
  simSetId: string;
  modelViews?: ModelView[];
  activeModelView?: 'RMS' | 'AIR' | null;
  upliftSet: UpliftSet;
  graph: GraphSpec;
  writtenLine: number;
  signedLine: number;
  /** The contract lines as typed: what a layer with no line of its own uses. `writtenLine` and `signedLine` are averages of the layers. */
  contractWrittenLine?: number | null;
  contractSignedLine?: number | null;
  /** False when the contract signed line has not been set yet (TBD), true once explicitly set (including 0%). */
  contractSignedLineSet?: boolean | null;
  /** Share (0–1) for a written deal that is not yet signed. Null until set. */
  estimatedSignedLine?: number | null;
  depositPremium: number;
  limit: number;
  rol: number;
  brokeragePct?: number;
  collateralRequired: number;
  regionPerils: string[];
  version?: number;
}

export interface EpPoint {
  returnPeriod: number;
  probability: number;
  var: number;
  tvar: number;
}

export interface RegionPerilContribution {
  regionPeril: string;
  el: number;
  share: number;
}

export interface NodeViewMetrics {
  nodeId: string;
  nodeLabel: string;
  nodeType: string;
  view: ViewOfRisk;
  currency: string;
  el: number;
  sd: number;
  maxOcc: number;
  maxYear: number;
  expectedRip: number;
  rol?: number | null;
  elr?: number | null;
  epPoints: EpPoint[];
  pricing?: PricingEconomics | null;
  contributions?: RegionPerilContribution[];
}

export interface PricingEconomics {
  source: 'LINKED' | 'UPSTREAM';
  /** Currency of every money figure in this block: the one of the deal that owns the layer. */
  currency?: string;
  contractId: string;
  contractCode: string;
  contractName: string;
  direction?: string;
  isHedge?: boolean;
  layerId?: string;
  layerNodeId: string;
  layerCode?: string;
  layerLabel: string;
  feederNodeId?: string | null;
  feederLayerCode?: string;
  feederLabel?: string;
  rollsUp?: boolean;
  limit?: number | null;
  attachment?: number | null;
  premium: number;
  writtenLine: number;
  signedLine: number;
  ourLimit?: number | null;
  ourPremium: number;
  brokeragePct: number;
  brokerage: number;
  netPremium: number;
  expectedLoss: number;
  expectedRip: number;
  expectedProfit: number;
  lossRatio?: number | null;
  combinedRatio?: number | null;
  rol?: number | null;
  lossOnLine?: number | null;
  multiple?: number | null;
  tvar250: number;
  returnOnTvar?: number | null;
  technicalPrice?: number | null;
  rateAdequacyPct?: number | null;
  technicalAssumptions?: {
    targetReturnOnCapital: number;
    brokeragePct: number;
    frontingAndTaxPct: number;
    operatingExpensePct: number;
    marginPct: number;
    brokerageSource: 'deal' | 'central' | 'request';
    saved: boolean;
  } | null;
  technicalComponents?: {
    expectedLoss?: number;
    capitalCharge?: number;
    lessExpectedRip?: number;
    expensesAndMargin?: number;
  } | null;
  technicalAssumptionsUnset?: boolean;
  technicalPriceNote?: string | null;
  marginPct?: number | null;
  warnings: string[];
}

export interface NodeYeltSummary {
  programmeId: string;
  nodeId: string;
  nodeLabel: string;
  view: ViewOfRisk;
  inputs: { nodeId: string; label: string }[];
  graphVersion: number;
  numTrials: number;
  eventRows: number;
  trialsWithLoss: number;
  aal: number;
  sd: number;
  maxEvent: number;
  maxYear: number;
  currency: string;
  topEvents: { trialId: number; eventId: number; dayOfYear: number; regionPeril: string; loss: number }[];
}

export interface DagEvalResponse {
  programmeId: string;
  graphId: string;
  graphVersion: number;
  currency: string;
  computeMs: number;
  cacheHits?: number;
  cacheMisses?: number;
  views: Record<string, NodeViewMetrics[]>;
  manifest: RunManifest;
}

export interface LayerCotvarPoint {
  standaloneTvar: number;
  eulerCotvar: number;
  diversificationCreditPct: number;
  marginalRocPct: number | null;
  marginalRocNote?: string | null;
}

export interface LayerAllocationRow {
  programmeId: string;
  programmeName?: string;
  layerId: string;
  layerName: string;
  cedentName: string;
  direction?: string;
  isHedge?: boolean;
  limit: number;
  premium: number;
  signedLine: number;
  el: number | null;
  noLossData?: boolean;
  expectedRip: number;
  /** Brokerage on this layer's line premium, $M. 0 on a hedge. Missing on older saved results. */
  brokerage?: number | null;
  expectedProfit?: number | null;
  standaloneTvar250: number;
  eulerCotvar250: number;
  diversificationCreditPct: number;
  marginalRocPct: number | null;
  marginalRocNote?: string | null;
  cotvarByRp?: Record<string, LayerCotvarPoint>;
}

export interface PortfolioEpPoint {
  returnPeriod: number;
  probability: number;
  oep: number;
  oepTvar: number;
  aep: number;
  aepTvar: number;
}

export interface PortfolioEpSlice {
  key: string;
  label: string;
  dimension: 'TOTAL' | 'REGION' | 'PERIL' | 'REGION_PERIL' | string;
  aal: number;
  sd: number;
  maxOcc: number;
  maxYear: number;
  epPoints: PortfolioEpPoint[];
}

export interface ProfitBuildUpLine {
  key: string;
  label: string;
  amountM: number;
  ratePct?: number | null;
  capitalM?: number | null;
}

export interface ProfitBuildUp {
  label: string;
  capitalM: number;
  expectedProfitM: number;
  lines: ProfitBuildUpLine[];
  note?: string | null;
}

export interface PortfolioRollupResponse {
  portfolioId: string;
  portfolioName: string;
  view: ViewOfRisk;
  currency: string;
  numTrials: number;
  computeMs: number;
  includeHedges?: boolean;
  hedgeCount?: number;
  totalCapital: number;
  deployedCollateral: number;
  deployedCapitalBasis?: string;
  lossDataIncomplete?: boolean;
  capitalUtilizationPct?: number;
  capitalHeadroomM?: number;
  capitalExceeded?: boolean;
  grossPremium: number;
  hedgePremium?: number;
  netPremium?: number;
  expectedRip: number;
  expectedLoss: number;
  expectedHedgeRecovery?: number;
  expectedProfit: number;
  brokerage?: number;
  profitBuildUp?: ProfitBuildUp | null;
  meanRocPct: number;
  noEventRocPct: number;
  breakEvenProbPct: number;
  returnOnTvarPct?: number;
  portfolioVar250: number;
  portfolioTvar250: number;
  cotvarSumCheckDiff: number;
  cdfCurve: { cumulativeProb: number; rocPct: number }[];
  quantiles: Record<string, number>;
  guidelines: {
    percentile: number;
    label: string;
    thresholdRocPct: number;
    actualRocPct: number;
    passed: boolean;
  }[];
  epCurve?: PortfolioEpPoint[];
  epByRegion?: PortfolioEpSlice[];
  epByPeril?: PortfolioEpSlice[];
  epByRegionPeril?: PortfolioEpSlice[];
  layerAllocations: LayerAllocationRow[];
  manifest: RunManifest;
}

export interface PortfolioSliceSpec {
  label: string;
  view?: ViewOfRisk;
  totalCapital?: number;
  includeHedges?: boolean;
  statuses?: string[] | null;
  treatyYears?: number[] | null;
  renewalPeriods?: string[] | null;
  inceptionFrom?: string | null;
  inceptionTo?: string | null;
  regionPerils?: string[] | null;
  programmeIds?: string[] | null;
  businessPlanId?: string | null;
  businessPlanSide?: 'PROFORMA' | 'SNAPSHOT' | null;
  branchId?: string | null;
}

export interface PortfolioCompareRequest {
  portfolioA: PortfolioSliceSpec;
  portfolioB: PortfolioSliceSpec;
}

export interface EpDeltaPoint {
  returnPeriod: number;
  probability: number;
  oepA: number;
  oepB: number;
  deltaOep: number;
  oepTvarA: number;
  oepTvarB: number;
  deltaOepTvar: number;
  aepA: number;
  aepB: number;
  deltaAep: number;
  aepTvarA: number;
  aepTvarB: number;
  deltaAepTvar: number;
}

export interface EpSplitDeltaRow {
  key: string;
  label: string;
  dimension: string;
  aalA: number;
  aalB: number;
  deltaAal: number;
  oep100A: number;
  oep100B: number;
  deltaOep100: number;
  oep250A: number;
  oep250B: number;
  deltaOep250: number;
  aep100A: number;
  aep100B: number;
  deltaAep100: number;
  aep250A: number;
  aep250B: number;
  deltaAep250: number;
  tvar250A: number;
  tvar250B: number;
  deltaTvar250: number;
}

export interface PortfolioDeltaSummary {
  programmeCountA: number;
  programmeCountB: number;
  layerCountA: number;
  layerCountB: number;
  deltaNetPremiumM: number;
  deltaGrossPremiumM: number;
  deltaExpectedLossM: number;
  deltaExpectedProfitM: number;
  deltaMeanRocPct: number;
  deltaNoEventRocPct: number;
  deltaBreakEvenProbPct: number;
  deltaReturnOnTvarPct: number;
  deltaVar250M: number;
  deltaTvar250M: number;
  deltaOep100M: number;
  deltaOep250M: number;
  deltaAep100M: number;
  deltaAep250M: number;
}

export interface PortfolioCompareResponse {
  currency: string;
  portfolioA: PortfolioRollupResponse;
  portfolioB: PortfolioRollupResponse;
  programmeCountA: number;
  programmeCountB: number;
  delta: PortfolioDeltaSummary;
  epDeltas: EpDeltaPoint[];
  regionDeltas: EpSplitDeltaRow[];
  perilDeltas: EpSplitDeltaRow[];
  regionPerilDeltas: EpSplitDeltaRow[];
  manifest: RunManifest;
}

export interface PortfolioComparePreset {
  id: string;
  name: string;
  description: string;
  portfolioA: PortfolioSliceSpec;
  portfolioB: PortfolioSliceSpec;
}

export interface PortfolioCompareContractMeta {
  programmeId: string;
  treatyYear: number;
  status: string;
  direction: string;
  isHedge: boolean;
  inceptionDate: string;
  renewalPeriod: string;
}

export interface PortfolioBranchOption {
  branchId: string;
  name: string;
  description?: string;
  simSetOverrides?: Record<string, string>;
  scopeProgrammeIds?: string[];
  studyMeta?: Record<string, unknown> | null;
}

export interface PortfolioCompareOptionsResponse {
  treatyYears: number[];
  statuses: { status: string; count: number }[];
  renewalPeriods: string[];
  regionPerils: string[];
  presets: PortfolioComparePreset[];
  businessPlans?: {
    planId: string;
    name: string;
    snapshotDate: string;
    targetDate: string;
    targetCapitalM: number;
  }[];
  branches?: PortfolioBranchOption[];
  contracts: PortfolioCompareContractMeta[];
}

export interface HedgeAccretionSummary {
  hasHedges: boolean;
  hedgeLayerCount: number;
  hedgePremiumM: number;
  expectedHedgeRecoveryM: number;
  netHedgeCostM: number;
  deltaExpectedProfitM: number;
  deltaMeanRocPct: number;
  deltaNoEventRocPct: number;
  deltaBreakEvenProbPct: number;
  deltaVar250M: number;
  deltaTvar250M: number;
  tvar250ReductionM: number;
  grossReturnOnTvarPct: number;
  netReturnOnTvarPct: number;
  deltaReturnOnTvarPct: number;
  costPerDollarTvarSaved?: number | null;
  guidelinesBreachedWithout: number;
  guidelinesBreachedWith: number;
  isAccretive: boolean;
  accretionVerdict: string;
  accretionReason: string;
}

export interface PortfolioHedgeComparisonResponse {
  withHedges: PortfolioRollupResponse;
  withoutHedges: PortfolioRollupResponse;
  accretion: HedgeAccretionSummary;
  manifest: RunManifest;
}

export interface PortfolioSnapshotLayer {
  nodeId: string;
  layerCode: string;
  label: string;
  nodeType: string;
  limit: number | null;
  attachment: number | null;
  trigger: number | null;
  signedLine: number | null;
  premium: number | null;
  ourLimit?: number | null;
  ourPremium?: number | null;
  ourShare?: number | null;
  shareBasis?: string | null;
  shareBasisLabel?: string | null;
  regionPerils: string[];
}

export interface PortfolioSnapshotProgramme {
  programmeId: string;
  uniqueCode: string;
  cedentName: string;
  programmeName: string;
  treatyYear: number | null;
  office: string;
  underwriter: string;
  secondaryUnderwriter: string | null;
  regionPerils: string[];
  instrument: string;
  structure: string;
  isInwardsRetro: boolean;
  dealKind: string;
  status: string;
  inceptionDate: string | null;
  expiryDate: string | null;
  limit: number;
  signedLine: number;
  ourLimit?: number | null;
  ourPremium?: number | null;
  ourShare?: number | null;
  shareBasis?: string | null;
  shareBasisLabel?: string | null;
  defaultIncluded: boolean;
  layers: PortfolioSnapshotLayer[];
}

export interface PortfolioSnapshotInfo {
  asOfDate: string | null;
  bookSource?: string;
  plannedPortfolioId?: string | null;
  planStatus?: string;
  planName?: string | null;
  programmeCount: number;
  includedByDefaultCount?: number;
  programmes: PortfolioSnapshotProgramme[];
  regionPerils: string[];
  lossFiles?: {
    fileId: string;
    simSetId: string;
    name: string;
    region: string;
    peril: string;
    regionPeril: string;
    vendor?: string | null;
  }[];
}

export interface DeterministicLossRow {
  lossId: string;
  eventName: string;
  occurrenceDatetime: string;
  regionPerilKey: string;
  groundUpLoss: number;
  currency?: string;
}

export interface DeterministicLayerStatement {
  layerId: string;
  layerName: string;
  layerType: string;
  totalSubjectLoss: number;
  totalCededLoss: number;
  totalRipDue: number;
  steps: {
    lossId: string;
    eventName: string;
    occurrenceDatetime: string;
    regionPerilKey: string;
    groundUpLoss: number;
    subjectLoss: number;
    lossToLayer: number;
    cededLoss: number;
    ripDue: number;
    netRetained: number;
    stateBefore: {
      remainingAggLimit: number;
      aggDeductibleEroded: number;
      reinstatementsUsed: number;
      reinstatementsRemaining?: number | null;
      exhausted: boolean;
    };
    stateAfter: {
      remainingAggLimit: number;
      aggDeductibleEroded: number;
      reinstatementsUsed: number;
      reinstatementsRemaining?: number | null;
      exhausted: boolean;
    };
  }[];
}

export interface DeterministicRunResponse {
  programmeId: string;
  view: ViewOfRisk;
  currency: string;
  hoursClause: number;
  totalGroundUp: number;
  totalCeded: number;
  totalRipDue: number;
  totalNetRetained: number;
  /** Layers counted in the totals. 0 with statements present: no layer is linked to pricing. */
  layersInTotal?: number | null;
  layerStatements: DeterministicLayerStatement[];
  manifest: RunManifest;
}

/** One Pricing Output bound 1:1 to a CMS layer suggestion. `offset` is from the layer node. */
export interface GraphTemplatePricingOutput {
  nodeType: 'PRICING_OUTPUT';
  label: string;
  params: Record<string, unknown>;
  offset: { x: number; y: number };
}

/**
 * Palette entry. CMS layer suggestions (`source: 'CMS'` and a financial-terms `nodeType`)
 * always include `pricingOutput`. `BLANK` entries are the unlinked canvas palette.
 */
export interface GraphTemplate {
  templateId: string;
  layerCode?: string;
  layerNodeId?: string;
  contractId?: string;
  category: string;
  source?: 'CMS' | 'BLANK';
  label: string;
  nodeType: string;
  params: Record<string, unknown>;
  placement?: 'EXISTING_LAYER' | 'NEW_COPY' | 'BLANK';
  position?: { x: number; y: number } | null;
  pricingOutput?: GraphTemplatePricingOutput | null;
  /** The suggestion's pricing output is already bound, so it is not offered. */
  pricingBound?: boolean;
}

/** `ProgrammeStatus` wire enum, in the order of docs/CONTRACTS.md §5. */
export const PROGRAMME_STATUSES = [
  'SUBMISSION',
  'INDICATIVE',
  'QUOTED',
  'AUTHORIZED',
  'FIRM_ORDER',
  'BOUND',
  'BOUND_FOR_OPS',
  'DECLINED',
  'NTU',
  'EXPIRED',
  'PLANNED',
] as const;

export type ProgrammeStatus = (typeof PROGRAMME_STATUSES)[number];

export type OptimizerMode = 'CURRENT' | 'FORWARD_PLANNING';
export type OptimizerObjective =
  | 'MAX_EXPECTED_PROFIT'
  | 'MAX_RETURN_ON_COLLATERAL'
  | 'MAX_RETURN_ON_TVAR_250'
  | 'MAX_RETURN_ON_TVAR_100'
  | 'MAX_RETURN_ON_TVAR_1000'
  | 'MIN_TVAR_250'
  | 'MAX_RISK_ADJUSTED_RETURN'
  | 'MAX_RETURN_ON_STD_DEV';

/** One layer-level decision variable of the optimizer, at 100% share. `status` is the deal's status. */
export interface OptimizerLayerCatalogItem {
  layerKey: string;
  programmeId: string;
  layerId: string;
  cedentName: string;
  programmeName: string;
  layerName: string;
  direction: string;
  status: string;
  regionPerils: string[];
  currentShare: number;
  limit1xM: number;
  premium1xM: number;
  capital1xM?: number;
  el1xM: number | null;
  noLossData?: boolean;
  expectedProfit1xM: number | null;
  rolPct: number;
  layerStructure?: string;
  attachment1xM?: number | null;
  adequacyMultiple?: number | null;
  standaloneRocPct?: number;
  defaultMinShare: number;
  defaultMaxShare: number;
}

export type RocMetricType = 'VAR' | 'TVAR' | 'EXPECTED';

export interface RocConstraint {
  metric: RocMetricType;
  returnPeriod?: number | null;
  minRocPct: number;
}

export type ConstraintBaselineUnit = '$M' | '%' | 'x' | 'ratio';

export interface ConstraintBaselineReadout {
  key: string;
  label: string;
  currentValue: number;
  targetValue: number;
  delta: number;
  unit: ConstraintBaselineUnit;
  comparator: '<=' | '>=';
  status: 'PASS' | 'BREACH';
  detail?: string;
}

export interface OptimizerBaselineResponse {
  mode: string;
  view: string;
  includedStatuses: ProgrammeStatus[];
  fundCapitalM: number;
  deployedCapitalM: number;
  meanRocPct: number;
  returnOnCollateralPct?: number;
  expectedProfitM?: number;
  constraintEvaluations: ConstraintBaselineReadout[];
  computeMs: number;
  /** Currency every amount is stated in. */
  currency?: string;
}

export interface OptimizerStatusCount {
  status: ProgrammeStatus;
  programmes: number;
  included: boolean;
  defaultIncluded: boolean;
}

/** `GET /api/optimizer/candidates`: one page of the deals a portfolio is built from. */
export interface OptimizerCandidatesPage {
  mode: OptimizerMode;
  view: ViewOfRisk;
  includedStatuses: ProgrammeStatus[];
  defaultStatuses: ProgrammeStatus[];
  usesDefaultStatuses: boolean;
  statusCounts: OptimizerStatusCount[];
  universeProgrammes: number;
  matchedProgrammes: number;
  search: string;
  limit: number;
  offset: number;
  programmeIds: string[];
  layers: OptimizerLayerCatalogItem[];
  /** In-force retro already on the book, including ILW hedges the assumed page leaves out. */
  inForceHedgeLayers?: OptimizerLayerCatalogItem[];
  /** Quoted and other selected hedges that are not in force. Pinned beside the in-force hedges. */
  openHedgeLayers?: OptimizerLayerCatalogItem[];
  retroCandidate: OptimizerLayerCatalogItem | null;
  universeDeployedCapitalM?: number;
  universeMaxLayerLimit1xM?: number;
  universeMaxLayerLabel?: string;
  universeMaxCedentLimit1xM?: number;
  universeMaxCedentName?: string;
}

export interface ConflictLayerDetail {
  layerKey: string;
  programmeId: string;
  layerId: string;
  cedentName: string;
  layerName: string;
  minShare: number;
  maxShare: number;
  locked: boolean;
  limit1xM: number;
  minLimitM: number;
  maxLimitM: number;
  capital1xM?: number;
  minCapitalM?: number;
}

export type ConstraintConflictKind =
  | 'SINGLE_CEDENT_MIN_EXCEEDS_CAP'
  | 'SINGLE_CEDENT_MILP_BLOCKS_LAYER'
  | 'SINGLE_CEDENT_CLIPS_LAYER_MAX'
  | 'SINGLE_CEDENT_CAP_EXCEEDS_LARGEST_MAX'
  | 'FUND_CAPITAL_MIN_EXCEEDS_CAP'
  | 'LAYER_BOUND_CONFLICT';

export interface ConstraintConflict {
  kind: ConstraintConflictKind;
  severity: 'ERROR' | 'WARNING';
  cedentName?: string | null;
  capLimitM: number;
  requiredMinLimitM: number;
  maxPossibleLimitM: number;
  excessM: number;
  message: string;
  offendingLayers: ConflictLayerDetail[];
}

export type DealStabilityBucket = 'CONSISTENT_GROW' | 'CONSISTENT_SHRINK' | 'UNSTABLE';

export interface DealStabilityThresholds {
  boundTolerance: number;
  deltaTolerance: number;
  consensusFraction: number;
  dispersionIqrCutoff: number;
  dispersionStdCutoff: number;
}

export interface DealStabilityRow {
  layerKey: string;
  programmeId: string;
  layerId: string;
  cedentName: string;
  programmeName: string;
  layerName: string;
  direction: string;
  status: string;
  regionPerils: string[];
  classification: DealStabilityBucket;
  locked: boolean;
  stabilityScore: number;
  currentShare: number;
  recommendedShare: number;
  minShare: number;
  medianShare: number;
  maxShare: number;
  meanShare: number;
  stdShare: number;
  iqrShare: number;
  boundMinShare: number;
  boundMaxShare: number;
  medianDeltaShare: number;
  pctAtMax: number;
  pctAtMin: number;
  pctGrown: number;
  pctShrunk: number;
  growSupport: number;
  shrinkSupport: number;
  currentCapitalM: number;
  meanOptimalCapitalM: number;
  currentExpectedProfitM: number;
  meanOptimalExpectedProfitM: number;
}

export interface StabilityThemeItem {
  dimension: 'CEDENT' | 'REGION' | 'PERIL';
  key: string;
  dealCount: number;
  deployedCapitalM: number;
  shareOfDeployedCapitalPct: number;
  expectedReturnM: number;
  shareOfExpectedReturnPct: number;
}

export interface StabilityBucketThemes {
  dealCount: number;
  deployedCapitalM: number;
  shareOfDeployedCapitalPct: number;
  expectedReturnM: number;
  shareOfExpectedReturnPct: number;
  topCedents: StabilityThemeItem[];
  topRegions: StabilityThemeItem[];
  topPerils: StabilityThemeItem[];
}

export interface DealStabilitySummary {
  feasiblePointCount: number;
  totalPointCount: number;
  consistentGrowCount: number;
  consistentShrinkCount: number;
  unstableCount: number;
  thresholds: DealStabilityThresholds;
  growThemes: StabilityBucketThemes;
  shrinkThemes: StabilityBucketThemes;
  deals: DealStabilityRow[];
}

/** CPU and memory the optimizer runs on. From `GET /api/health`. */
export interface OptimizerComputeStatus {
  cpuCores: number;
  memoryGb: number;
}

export interface HealthStatus {
  status: string;
  engine?: string;
  simSetsLoaded?: number;
  industryCatalogsLoaded?: number;
  programmesLoaded?: number;
  optimizerCompute?: OptimizerComputeStatus;
}
