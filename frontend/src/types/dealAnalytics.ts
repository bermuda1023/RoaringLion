import type { EpDeltaPoint, PortfolioEpPoint, PortfolioEpSlice } from './contracts';

export interface EpPack {
  epCurve: PortfolioEpPoint[];
  epByRegion: PortfolioEpSlice[];
  epByPeril: PortfolioEpSlice[];
  epByRegionPeril: PortfolioEpSlice[];
  expectedLoss: number;
  premium: number;
  brokerage?: number;
  expectedRip: number;
  expectedProfit: number;
}

export interface NodeEp {
  nodeId: string;
  nodeLabel: string;
  nodeType: string;
  kind: 'SOURCE' | 'FILTER' | 'LAYER' | string;
  note: string;
  full: EpPack;
  line: EpPack;
}

export interface RetroCoverRow {
  layerId: string;
  layerName: string;
  programmeId: string;
  programmeName: string;
  costPerEl: number | null;
  addedElFull: number;
  addedElLine: number;
  costFull: number | null;
  costLine: number | null;
}

export interface LayerDragRow {
  layerId: string;
  layerName: string;
  profitFull: number;
  profitLine: number;
  addedElFull: number;
  addedElLine: number;
  retroCostFull: number | null;
  retroCostLine: number | null;
  accretiveFull: boolean | null;
  accretiveLine: boolean | null;
}

export interface RocReading {
  returnPeriod: number;
  withoutCapital: number | null;
  withCapital: number | null;
  deltaCapital: number | null;
  withoutRocPct: number | null;
  withRocPct: number | null;
  deltaBps: number | null;
  marginalRocPct: number | null;
  capitalReducing: boolean;
}

export interface RocSeries {
  basis: 'TVAR' | 'VAR' | 'ECONOMIC' | 'COLLATERAL' | string;
  tail: 'AEP' | 'OEP' | 'BOOK' | string;
  points: RocReading[];
}

export interface PortfolioRoc {
  withoutExpectedProfit: number;
  withExpectedProfit: number;
  deltaExpectedProfit: number;
  withoutCollateral: number | null;
  withCollateral: number | null;
  collateralAvailable: boolean;
  series: RocSeries[];
}

export interface MarginalCase {
  withoutProfit: number;
  withProfit: number;
  deltaProfit: number;
  returnImproves: boolean;
  hedgePremium: number;
  grossPremiumWith: number;
  netPremiumWith: number;
  epDeltas: EpDeltaPoint[];
  withBook: EpPack;
  withoutBook: EpPack;
  portfolioRoc: PortfolioRoc;
}

export interface HorizonMarginal {
  outwardsCostFull: number | null;
  outwardsCostLine: number | null;
  addedElFull: number;
  addedElLine: number;
  accretiveFull: boolean | null;
  accretiveLine: boolean | null;
  covers: RetroCoverRow[];
  layers: LayerDragRow[];
  grossFull: MarginalCase;
  grossLine: MarginalCase;
  netFull: MarginalCase;
  netLine: MarginalCase;
}

export interface ViewAnalytics {
  programmeFull: EpPack;
  programmeLine: EpPack;
  nodes: NodeEp[];
  current: HorizonMarginal;
  planned: HorizonMarginal;
}

export interface DealAnalyticsResponse {
  programmeId: string;
  currency: string;
  status: string;
  writtenLine: number;
  signedLine: number;
  estimatedSignedLine: number | null;
  lineBasis: 'SIGNED' | 'ESTIMATED_SIGNED' | 'WRITTEN' | string;
  lineBasisLabel: string;
  retroEligible?: boolean;
  /** False for an outwards hedge, which is not covered by in-place UNL retro. */
  retroEligibilityApplies?: boolean;
  solverBasis: string;
  solverNote: string;
  limitations: string[];
  /** Every layer is missing its loss file. Pack numbers from the empty table are not a modelled zero. */
  noLossData?: boolean;
  views: Record<string, ViewAnalytics>;
}

export interface TailBasisView {
  solverBasis: string;
  note: string;
  currency: string;
  epCurve: PortfolioEpPoint[];
  expectedProfit: number;
  expectedLoss: number;
  premium: number;
}
