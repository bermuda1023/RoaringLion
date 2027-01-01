import type { PortfolioCompareResponse, ViewOfRisk } from './contracts';

export type PlanDisposition = 'CARRYOVER' | 'RENEWED' | 'NON_RENEWED' | 'PIPELINE' | 'NEW_DEAL';

export interface MarketCohortRule {
  ruleId: string;
  label: string;
  renewalPeriod: string;
  region: string;
  peril: string;
  direction: 'ASSUMED' | 'HEDGE' | 'ALL';
  rateChangePct: number;
  exposureGrowthPct: number;
  lineScaleFactor: number;
  attachmentShiftPct: number;
}

export interface LayerPlanOverride {
  nodeId: string;
  excluded: boolean;
  attachment?: number | null;
  limit?: number | null;
  rolPct?: number | null;
  placedShare?: number | null;
}

export interface DealPlanOverride {
  programmeId: string;
  nonRenew: boolean;
  rateChangePct?: number | null;
  exposureGrowthPct?: number | null;
  lineScaleFactor?: number | null;
  targetSignedLine?: number | null;
  layerOverrides: LayerPlanOverride[];
}

export interface HypotheticalLayerSpec {
  layerCode: string;
  name: string;
  layerType: 'OCC_XL' | 'AGG_XL' | 'ILW_OPTION';
  attachment: number;
  limit: number;
  rolPct: number;
  reinstatements: number;
}

export interface HypotheticalPlanDeal {
  dealId: string;
  cedentName: string;
  programmeName: string;
  direction: 'ASSUMED' | 'EXTERNAL_RETRO';
  structure: 'OCC_XL' | 'AGG_XL' | 'ILW';
  renewalPeriod: string;
  office: string;
  regionPerils: string[];
  signedLine: number;
  layers: HypotheticalLayerSpec[];
}

export interface BusinessPlanSpec {
  snapshotDate: string;
  targetDate: string;
  view: ViewOfRisk;
  baselineCapitalM: number;
  targetCapitalM: number;
  includeHedges: boolean;
  includePipeline: boolean;
  applyRulesToCarryover: boolean;
  cohortRules: MarketCohortRule[];
  dealOverrides: DealPlanOverride[];
  hypotheticalDeals: HypotheticalPlanDeal[];
}

export interface BusinessPlanWrite {
  name: string;
  description: string;
  spec: BusinessPlanSpec;
}

export interface BusinessPlanOut {
  planId: string;
  name: string;
  description: string;
  spec: BusinessPlanSpec;
  contentHash: string;
  createdAt: string;
  updatedAt: string;
}

export interface BusinessPlanSummary {
  planId: string;
  name: string;
  description: string;
  snapshotDate: string;
  targetDate: string;
  view: ViewOfRisk;
  targetCapitalM: number;
  cohortRuleCount: number;
  dealOverrideCount: number;
  hypotheticalDealCount: number;
  updatedAt: string;
}

export interface ProjectedLayerRow {
  nodeId: string;
  layerCode: string;
  layerName: string;
  layerType: string;
  excluded: boolean;
  baselineAttachmentM: number | null;
  projectedAttachmentM: number | null;
  baselineLimit1xM: number;
  projectedLimit1xM: number;
  baselineRolPct: number;
  projectedRolPct: number;
  baselineShare: number;
  projectedShare: number;
  baselineOurPremiumM: number;
  projectedOurPremiumM: number;
}

export interface ProjectedDealRow {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  direction: string;
  isHedge: boolean;
  structure: string;
  status: string;
  renewalPeriod: string;
  projectedRenewalPeriod: string;
  regionPerils: string[];
  inceptionDate: string;
  expiryDate: string;
  projectedInceptionDate: string;
  projectedExpiryDate: string;
  renewalCycles: number;
  disposition: PlanDisposition;
  matchedRules: string[];
  effectiveRateChangePct: number;
  effectiveExposureGrowthPct: number;
  baselineSignedLine: number;
  projectedSignedLine: number;
  baselineOurLimitM: number;
  projectedOurLimitM: number;
  baselineOurPremiumM: number;
  projectedOurPremiumM: number;
  baselineRolPct: number;
  projectedRolPct: number;
  layers: ProjectedLayerRow[];
  /** Currency of the amounts on this row: the plan currency. */
  currency?: string;
  /** The deal's own currency. Its layer rows and typed terms are in it. */
  dealCurrency?: string;
}

export interface BusinessPlanCounts {
  snapshotDeals: number;
  carryoverDeals: number;
  renewedDeals: number;
  nonRenewedDeals: number;
  pipelineDeals: number;
  hypotheticalDeals: number;
  proformaDeals: number;
}

export interface BusinessPlanEvaluateResponse {
  spec: BusinessPlanSpec;
  counts: BusinessPlanCounts;
  deals: ProjectedDealRow[];
  comparison: PortfolioCompareResponse;
}
