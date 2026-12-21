import { fetchJson, putJson } from '../api/client';

export interface FundAssumptionChange {
  changeId: string;
  changedAt: string;
  enteredName: string;
  actorAddress?: string | null;
  actorLabel?: string;
  nameUnverified: boolean;
  nameNote: string;
  collateralYieldPct: number;
  managementFeePct: number;
  performanceFeePct: number;
  performanceHurdlePct: number;
  targetReturnOnCapital: number | null;
  brokeragePct: number | null;
  frontingAndTaxPct: number | null;
  operatingExpensePct: number | null;
  marginPct: number | null;
}

export interface FundAssumptions {
  collateralYieldPct: number;
  managementFeePct: number;
  performanceFeePct: number;
  performanceHurdlePct: number;
  targetReturnOnCapital: number;
  brokeragePct: number;
  frontingAndTaxPct: number;
  operatingExpensePct: number;
  marginPct: number;
  technicalAssumptionsSaved: boolean;
  source: 'default' | 'saved';
  netYieldPct: number;
  history: FundAssumptionChange[];
}

export function getFundAssumptions(): Promise<FundAssumptions> {
  return fetchJson<FundAssumptions>('/api/settings/fund-assumptions');
}

export function saveFundAssumptions(body: {
  collateralYieldPct: number;
  managementFeePct: number;
  performanceFeePct: number;
  performanceHurdlePct: number;
  targetReturnOnCapital: number;
  brokeragePct: number;
  frontingAndTaxPct: number;
  operatingExpensePct: number;
  marginPct: number;
  enteredName?: string;
}): Promise<FundAssumptions> {
  return putJson<FundAssumptions>('/api/settings/fund-assumptions', body);
}

export function percentFromFraction(fraction: number): string {
  return String(Math.round(fraction * 1000000) / 10000);
}

export function fractionFromPercent(text: string): number {
  const value = Number(text);
  if (!Number.isFinite(value)) throw new Error('Enter a percent');
  return value / 100;
}
