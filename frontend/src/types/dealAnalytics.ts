import type { EpDeltaPoint, PortfolioEpPoint, PortfolioEpSlice } from './contracts';

export interface EpPack {
  epCurve: PortfolioEpPoint[];
  epByRegion: PortfolioEpSlice[];
  epByPeril: PortfolioEpSlice[];
  epByRegionPeril: PortfolioEpSlice[];
  expectedLoss: number;
  premium: number;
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
  solverBasis: string;
  solverNote: string;
  limitations: string[];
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
