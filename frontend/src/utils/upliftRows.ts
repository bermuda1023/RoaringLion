// House uplift rows, one per region-peril pair on the loss source.
// The three recorded factors multiply into the severity factor the kernel already applies.

import type { CurvePoint, UpliftRule } from '../types/contracts';
import type { LossFileRef } from './filterOptions';

export interface UpliftDraftRow {
  region: string;
  peril: string;
  regionPerilKey: string;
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
  'GL-CY': 'Global',
  ALL: 'All regions',
};

const PERIL_NAME: Record<string, string> = {
  WS: 'Wind',
  EQ: 'Quake',
  CS: 'Convective storm',
  FL: 'Flood',
  WF: 'Wildfire',
  FR: 'Fire',
  WT: 'Winter storm',
  TR: 'Terrorism',
  CY: 'Cyber',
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

function formatMillions(value: number): string {
  const abs = Math.abs(value);
  const digits = abs >= 100 ? 0 : abs >= 10 ? 1 : 2;
  const text = value.toFixed(digits).replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
  return `$${text}m`;
}

/** Knot range and frequency for a Pareto-fitted row. Null for a hand-entered uplift. */
export function paretoCurveSummary(row: Pick<UpliftDraftRow, 'calibrationSource' | 'curvePoints' | 'frequencyFactor'>): string | null {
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
    const knots = points.map((point) => `${formatMillions(point.lossThreshold)}→${point.factor.toFixed(2)}×`).join(', ');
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
export function upliftRowsFromSource(files: LossFileRef[], rules: UpliftRule[]): UpliftDraftRow[] {
  const byKey = new Map<string, UpliftRule>();
  for (const rule of rules) {
    if (!byKey.has(rule.regionPerilKey)) byKey.set(rule.regionPerilKey, rule);
  }
  const seen = new Set<string>();
  const rows: UpliftDraftRow[] = [];
  for (const file of files) {
    const region = file.region;
    const peril = file.peril;
    const regionPerilKey = file.regionPeril || `${region}-${peril}`;
    if (seen.has(regionPerilKey)) continue;
    seen.add(regionPerilKey);
    const rule = byKey.get(regionPerilKey);
    rows.push({
      region,
      peril,
      regionPerilKey,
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
  const allRule = rules.find((rule) => rule.regionPerilKey === 'ALL');
  if (allRule) {
    rows.unshift({
      region: 'ALL',
      peril: 'ALL',
      regionPerilKey: 'ALL',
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
    return {
      regionPerilKey: house ? 'ALL' : `${row.region}-${row.peril}`,
      ...(house ? {} : { region: row.region, peril: row.peril }),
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
