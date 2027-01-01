// House uplift rows, one per region-peril pair on the loss source.
// The three recorded factors multiply into the severity factor the kernel already applies.

import { currencyMark } from './format';
import type { CurvePoint, UpliftRule } from '../types/contracts';
import type { LossFileRef } from './filterOptions';

export interface UpliftDraftRow {
  region: string;
  peril: string;
  regionPerilKey: string;
  modelVendor?: string | null;
  growthFactor: number;
  itvLoad: number;
  leLoad: number;
  curvePoints: CurvePoint[];
  additiveLoad: number;
  minLoss?: number | null;
  maxLoss?: number | null;
  note?: string | null;
  calibrationSource?: 'PARETO' | null;
  calibrationMode?: 'OEP' | 'LAYER_EL' | null;
  frequencyFactor?: number | null;
}

/** Names for region codes the loss files and filters already use. Unknown codes stay as the code. */
const REGION_LABEL: Record<string, string> = {
  'US-FL': 'Florida',
  'US-TX': 'Texas',
  'US-SE': 'Southeast',
  'US-NE': 'New England',
  'US-CA': 'California',
  'US-PNW': 'Pacific Northwest',
  'US-MW': 'Midwest',
  'JP-TY': 'Japan',
  'JP-KANTO': 'Japan',
  'EU-DE': 'Germany',
  'AU-QLD': 'Queensland',
  ALL: 'All regions',
};

const PERIL_NAME: Record<string, string> = {
  WS: 'Wind',
  EQ: 'Quake',
  CS: 'Convective storm',
  FL: 'Flood',
  WF: 'Wildfire',
  FR: 'Fire',
  WT: 'Winterstorm',
  TR: 'Terrorism',
  ALL: 'All perils',
};

export function regionLabel(region: string): string {
  return REGION_LABEL[region] ?? region;
}

export function perilLabel(peril: string): string {
  return PERIL_NAME[peril] ?? peril;
}

/** Applied severity factor. 1 on a column means that column adds no load. */
export function appliedUpliftFactor(growthFactor: number, itvLoad: number, leLoad: number): number {
  return growthFactor * itvLoad * leLoad;
}

function formatMillions(value: number, currency: string | undefined): string {
  const abs = Math.abs(value);
  const digits = abs >= 100 ? 0 : abs >= 10 ? 1 : 2;
  const text = value.toFixed(digits).replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
  return `${currencyMark(currency)}${text}m`;
}

/** Knot range and frequency for a Pareto-fitted row. Null for a hand-entered uplift. */
export function paretoCurveSummary(row: Pick<UpliftDraftRow, 'calibrationSource' | 'curvePoints' | 'frequencyFactor'>, currency?: string): string | null {
  if (row.calibrationSource !== 'PARETO') return null;
  const points = [...(row.curvePoints ?? [])]
    .filter((point) => Number.isFinite(point.lossThreshold) && Number.isFinite(point.factor))
    .sort((a, b) => a.lossThreshold - b.lossThreshold);
  const bits: string[] = [];
  if (points.length) {
    const factors = points.map((point) => point.factor);
    const lo = Math.min(...factors);
    const hi = Math.max(...factors);
    const range = Math.abs(lo - hi) < 0.005 ? `${lo.toFixed(2)}×` : `${lo.toFixed(2)}–${hi.toFixed(2)}×`;
    const knots = points.map((point) => `${formatMillions(point.lossThreshold, currency)}→${point.factor.toFixed(2)}×`).join(', ');
    bits.push(`${range} at ${knots}`);
  }
  if (row.frequencyFactor != null && Math.abs(row.frequencyFactor - 1) > 0.01) {
    bits.push(`frequency ${row.frequencyFactor.toFixed(2)}×`);
  }
  return bits.length ? bits.join(' · ') : null;
}

function paretoFields(rule: UpliftRule | undefined): Pick<UpliftDraftRow, 'calibrationSource' | 'calibrationMode' | 'frequencyFactor'> {
  if (rule?.calibrationSource !== 'PARETO') {
    return { calibrationSource: null, calibrationMode: null, frequencyFactor: null };
  }
  const mode = rule.calibrationMode === 'LAYER_EL' || rule.calibrationMode === 'OEP' ? rule.calibrationMode : null;
  const frequency = rule.frequencyFactor != null && Math.abs(rule.frequencyFactor - 1) > 0.01 ? rule.frequencyFactor : null;
  return { calibrationSource: 'PARETO', calibrationMode: mode, frequencyFactor: frequency };
}

export function factorsFromRule(rule: UpliftRule | undefined): {
  growthFactor: number;
  itvLoad: number;
  leLoad: number;
} {
  if (!rule) return { growthFactor: 1, itvLoad: 1, leLoad: 1 };
  const hasComponent = rule.growthFactor != null || rule.itvLoad != null || rule.leLoad != null;
  if (!hasComponent) {
    return { growthFactor: rule.flatSeverityFactor ?? 1, itvLoad: 1, leLoad: 1 };
  }
  return {
    growthFactor: rule.growthFactor ?? 1,
    itvLoad: rule.itvLoad ?? 1,
    leLoad: rule.leLoad ?? 1,
  };
}

/** One row per pair on the loss files. A saved rule for a pair that is not on the source is left out. */
export function upliftRowsFromSource(
  files: LossFileRef[],
  rules: UpliftRule[],
  options?: { modelVendor?: string | null },
): UpliftDraftRow[] {
  const targetVendor = (options?.modelVendor ?? '').trim().toUpperCase() || null;
  const sharedByKey = new Map<string, UpliftRule>();
  const vendorByKey = new Map<string, UpliftRule>();
  for (const rule of rules) {
    const rv = (rule.modelVendor ?? '').trim().toUpperCase() || null;
    if (!rv) {
      if (!sharedByKey.has(rule.regionPerilKey)) sharedByKey.set(rule.regionPerilKey, rule);
    } else if (targetVendor && rv === targetVendor) {
      if (!vendorByKey.has(rule.regionPerilKey)) vendorByKey.set(rule.regionPerilKey, rule);
    }
  }
  const pickRule = (key: string): UpliftRule | undefined =>
    targetVendor ? (vendorByKey.get(key) ?? sharedByKey.get(key)) : sharedByKey.get(key);
  const seen = new Set<string>();
  const rows: UpliftDraftRow[] = [];
  for (const file of files) {
    const region = file.region;
    const peril = file.peril;
    const regionPerilKey = file.regionPeril || `${region}-${peril}`;
    if (seen.has(regionPerilKey)) continue;
    seen.add(regionPerilKey);
    const rule = pickRule(regionPerilKey);
    rows.push({
      region,
      peril,
      regionPerilKey,
      ...(targetVendor ? { modelVendor: targetVendor } : {}),
      ...factorsFromRule(rule),
      curvePoints: rule?.curvePoints ?? [],
      additiveLoad: rule?.additiveLoad ?? 0,
      minLoss: rule?.minLoss,
      maxLoss: rule?.maxLoss,
      note: rule?.note,
      ...paretoFields(rule),
    });
  }
  rows.sort((a, b) => a.region.localeCompare(b.region) || a.peril.localeCompare(b.peril));
  const allRule = pickRule('ALL');
  if (allRule) {
    rows.unshift({
      region: 'ALL',
      peril: 'ALL',
      regionPerilKey: 'ALL',
      ...(targetVendor ? { modelVendor: targetVendor } : {}),
      ...factorsFromRule(allRule),
      curvePoints: allRule.curvePoints ?? [],
      additiveLoad: allRule.additiveLoad ?? 0,
      minLoss: allRule.minLoss,
      maxLoss: allRule.maxLoss,
      note: allRule.note,
      ...paretoFields(allRule),
    });
  }
  return rows;
}

export function upliftRulesFromRows(rows: UpliftDraftRow[]): UpliftRule[] {
  return rows.map((row) => {
    const house = row.regionPerilKey === 'ALL';
    const mv = (row.modelVendor ?? '').trim().toUpperCase() || null;
    return {
      regionPerilKey: house ? 'ALL' : `${row.region}-${row.peril}`,
      ...(house ? {} : { region: row.region, peril: row.peril }),
      ...(mv ? { modelVendor: mv } : {}),
      growthFactor: row.growthFactor,
      itvLoad: row.itvLoad,
      leLoad: row.leLoad,
      flatSeverityFactor: appliedUpliftFactor(row.growthFactor, row.itvLoad, row.leLoad),
      curvePoints: row.curvePoints,
      additiveLoad: row.additiveLoad,
      minLoss: row.minLoss,
      maxLoss: row.maxLoss,
      note: row.note,
      ...(row.calibrationSource === 'PARETO'
        ? {
            calibrationSource: 'PARETO' as const,
            calibrationMode: row.calibrationMode ?? null,
            frequencyFactor: row.frequencyFactor ?? null,
          }
        : {}),
    };
  });
}
