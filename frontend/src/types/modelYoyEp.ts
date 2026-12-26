export interface ModelYoyEpPoint {
  returnPeriod: number;
  probability: number;
  oep: number;
  oepTvar: number;
  aep: number;
  aepTvar: number;
}

export interface ModelYoyNodeOption {
  nodeId: string;
  label: string;
  nodeType: string;
  kind: 'SOURCE' | 'FILTER' | 'LAYER' | 'OTHER';
}

export interface ModelYoyEpSlice {
  key: string;
  label: string;
  aal: number;
  sd: number;
  maxOcc: number;
  maxYear: number;
  epPoints: ModelYoyEpPoint[];
}

export interface ModelYoyVendorYearCurves {
  vendor: string;
  simSetId: string;
  numTrials: number;
  nodeId: string;
  nodeLabel: string;
  total: ModelYoyEpSlice;
  byPeril: ModelYoyEpSlice[];
  byRegionPeril: ModelYoyEpSlice[];
}

export interface ModelYoyVendorComparison {
  vendor: string;
  current: ModelYoyVendorYearCurves | null;
  prior: ModelYoyVendorYearCurves | null;
}

export interface ModelYoyEpRequest {
  nodeId?: string | null;
  priorNodeId?: string | null;
  view?: 'UNADJUSTED' | 'ADJUSTED';
  returnPeriods?: number[];
  draftGraph?: unknown;
}

export interface ModelYoyEpResponse {
  programmeId: string;
  programmeName: string;
  treatyYear: number;
  currency: string;
  priorProgrammeId: string | null;
  priorProgrammeName: string | null;
  priorTreatyYear: number | null;
  view: 'UNADJUSTED' | 'ADJUSTED';
  returnPeriods: number[];
  selectedNodeId: string | null;
  selectedNodeLabel: string | null;
  selectedNodeType: string | null;
  matchedPriorNodeId: string | null;
  matchedPriorNodeLabel: string | null;
  nodes: ModelYoyNodeOption[];
  priorNodes: ModelYoyNodeOption[];
  vendors: ModelYoyVendorComparison[];
  allPerils: string[];
  allRegionPerils: string[];
  perilLabels: Record<string, string>;
}

export const DEFAULT_MODEL_YOY_RETURN_PERIODS: readonly number[] = [
  5, 10, 25, 50, 100, 200, 250, 500, 1000, 10000,
];
