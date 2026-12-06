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
    };
  });
}
