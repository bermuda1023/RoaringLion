import type { OptimizerObjective } from '../types/contracts';
import type { FrontierExplorerPoint, PortfolioMetricsSnapshot } from '../components/OptimizerCharts';
import { fmtMoneyM, fmtPct } from './format';

/** A share move smaller than this (0.05 percentage points) is not a change. Matches the share table. */
export const SHARE_MOVE_EPS = 0.0005;

export type RunTheme = 'BENEFICIAL' | 'DESTRUCTIVE' | 'MIXED' | 'UNEVEN';

export interface SavedRunConstraint {
  kind: string;
  label: string;
  detail: string;
}

export interface SavedLayerBound {
  layerKey: string;
  minShare: number;
  maxShare: number;
  locked: boolean;
  excluded: boolean;
}

export interface SavedRunRetro {
  enabled: boolean;
  includeAggXl: boolean;
  includeCatXl: boolean;
  costOfCapitalPct: number;
  minPremiumM: number | null;
  maxPremiumM: number | null;
  minLayers: number | null;
  maxLayers: number | null;
  stackLayers: boolean;
  minLineShare: number;
  minRolPct: number | null;
  maxRolPct: number | null;
  catXlReinstatements?: number;
  catXlReinstatementPct?: number;
}

export interface SavedRunLayer {
  layerKey: string;
  programmeId: string;
  layerId: string;
  cedentName: string;
  programmeName: string;
  layerName: string;
  direction: string;
  status: string;
  currentShare: number;
  optimalShare: number;
  deltaShare: number;
}

/** Metrics copied from the solved point. Sharpe is `returnToStdDev`, not a new ratio. */
export interface SavedRunMetrics {
  expectedProfitM: number;
  meanRocPct: number;
  returnOnCollateralPct: number;
  returnToStdDev: number;
  stdDevM: number;
  tvar100M: number;
  tvar250M: number;
  returnToTvar100: number;
  returnToTvar250: number;
  returnToTvar500: number;
  returnToTvar1000: number;
  tvar50M: number;
  tvar500M: number;
  tvar1000M: number;
  var100M: number;
  var250M: number;
  deployedCollateralM: number;
  fundCapitalM: number;
  capitalUtilizationPct: number;
  capitalHeadroomM: number;
  grossPremiumM: number;
  netPremiumM: number;
  expectedLossM: number;
  elCapitalRatio: number;
  riskRewardRatio: number;
  retroPremiumM: number;
  retroExpectedRecoveryM: number;
}

export interface SolvedRunInputs {
  objective: OptimizerObjective;
  horizon: 'CURRENT' | 'FORWARD_PLANNING';
  view: 'ADJUSTED' | 'UNADJUSTED';
  fundCapitalM: number;
  minLineShare: number;
  lockInForceHedges: boolean;
  /** Null when the horizon's default statuses were used. */
  includedStatuses: string[] | null;
  layerBounds: SavedLayerBound[];
  retro: SavedRunRetro;
  constraints: WorkbenchConstraint[];
  policy: WorkbenchPolicy;
}

export interface SaveOptimizerRunBody {
  label: string;
  objective: OptimizerObjective;
  horizon: 'CURRENT' | 'FORWARD_PLANNING';
  view: 'ADJUSTED' | 'UNADJUSTED';
  fundCapitalM: number;
  minLineShare: number;
  lockInForceHedges: boolean;
  /** Null when the horizon's default statuses were used. Omitted on older saves. */
  includedStatuses?: string[] | null;
  layerBounds?: SavedLayerBound[];
  retro: SavedRunRetro;
  constraints: SavedRunConstraint[];
  selectedPointIndex: number;
  selectedPointStatus: string;
  selectedTargetTvar250M: number;
  metrics: SavedRunMetrics;
  layers: SavedRunLayer[];
}

export interface SavedOptimizerRun extends SaveOptimizerRunBody {
  runId: string;
  savedAt: string;
}

export interface ThemeRow {
  layerKey: string;
  cedentName: string;
  layerName: string;
  direction: string;
  theme: RunTheme;
  runCount: number;
  selectedCount: number;
  increasedCount: number;
  cutCount: number;
  typicalDeltaShare: number;
  objectives: string[];
}

const OBJECTIVE_SHORT: Record<string, string> = {
  MAX_EXPECTED_PROFIT: 'Expected return',
  MAX_RETURN_ON_COLLATERAL: 'Return on collateral',
  MAX_RETURN_ON_TVAR_100: 'Profit ÷ 1-in-100 TVaR',
  MAX_RETURN_ON_TVAR_250: 'Profit ÷ 1-in-250 TVaR',
  MAX_RETURN_ON_TVAR_1000: 'Profit ÷ 1-in-1000 TVaR',
  MIN_TVAR_250: 'Min 1-in-250 TVaR',
  MAX_RISK_ADJUSTED_RETURN: 'Profit − λ × TVaR',
  MAX_RETURN_ON_STD_DEV: 'Sharpe',
};

const THEME_RANK: Record<RunTheme, number> = {
  BENEFICIAL: 0,
  DESTRUCTIVE: 1,
  MIXED: 2,
  UNEVEN: 3,
};

export function objectiveShortLabel(objective: string): string {
  return OBJECTIVE_SHORT[objective] ?? objective.replaceAll('_', ' ').toLowerCase();
}

export function themeLabel(theme: RunTheme): string {
  if (theme === 'BENEFICIAL') return 'Beneficial';
  if (theme === 'DESTRUCTIVE') return 'Destructive';
  if (theme === 'MIXED') return 'Mixed';
  return 'Uneven';
}

export function median(values: readonly number[]): number {
  if (values.length === 0) return 0;
  const ordered = [...values].sort((a, b) => a - b);
  const mid = Math.floor(ordered.length / 2);
  if (ordered.length % 2 === 1) return ordered[mid];
  return (ordered[mid - 1] + ordered[mid]) / 2;
}

function moveSign(delta: number): -1 | 0 | 1 {
  // Smaller than 0.05 percentage points is flat. Exactly that size is a move, as on the share table.
  if (delta >= SHARE_MOVE_EPS) return 1;
  if (delta <= -SHARE_MOVE_EPS) return -1;
  return 0;
}

/**
 * Layers whose share moves the same way across the selected runs.
 * Beneficial: increased in every selected run. Destructive: cut in every selected run.
 * Mixed: increased in some and cut in others. A flat share is not a move.
 */
export function compareSavedRuns(runs: readonly SavedOptimizerRun[]): ThemeRow[] {
  if (runs.length < 2) return [];
  const selectedCount = runs.length;
  const byKey = new Map<
    string,
    { layer: SavedRunLayer; deltas: number[]; objectives: string[] }
  >();
  for (const run of runs) {
    const seen = new Set<string>();
    for (const layer of run.layers) {
      if (seen.has(layer.layerKey)) continue;
      seen.add(layer.layerKey);
      const slot = byKey.get(layer.layerKey) ?? { layer, deltas: [], objectives: [] };
      slot.deltas.push(layer.deltaShare);
      if (!slot.objectives.includes(run.objective)) slot.objectives.push(run.objective);
      byKey.set(layer.layerKey, slot);
    }
  }

  const rows: ThemeRow[] = [];
  for (const [layerKey, slot] of byKey) {
    const signs = slot.deltas.map(moveSign);
    const increasedCount = signs.filter((sign) => sign === 1).length;
    const cutCount = signs.filter((sign) => sign === -1).length;
    let theme: RunTheme | null = null;
    if (increasedCount > 0 && cutCount > 0) theme = 'MIXED';
    else if (increasedCount === selectedCount) theme = 'BENEFICIAL';
    else if (cutCount === selectedCount) theme = 'DESTRUCTIVE';
    else if (increasedCount > 0 || cutCount > 0) theme = 'UNEVEN';
    if (!theme) continue;
    rows.push({
      layerKey,
      cedentName: slot.layer.cedentName,
      layerName: slot.layer.layerName,
      direction: slot.layer.direction,
      theme,
      runCount: slot.deltas.length,
      selectedCount,
      increasedCount,
      cutCount,
      typicalDeltaShare: median(slot.deltas),
      objectives: slot.objectives,
    });
  }

  rows.sort((a, b) => {
    const rank = THEME_RANK[a.theme] - THEME_RANK[b.theme];
    if (rank !== 0) return rank;
    const magnitude = Math.abs(b.typicalDeltaShare) - Math.abs(a.typicalDeltaShare);
    if (magnitude !== 0) return magnitude;
    return `${a.cedentName} ${a.layerName}`.localeCompare(`${b.cedentName} ${b.layerName}`, undefined, {
      numeric: true,
      sensitivity: 'base',
    });
  });
  return rows;
}

function finiteOr(value: number | null | undefined, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function clipShare(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(1, Math.max(0, value));
}

function clipDelta(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(1, Math.max(-1, value));
}

/** Copy the solved metrics. Does not divide profit by volatility or tail. */
export function metricsFromPoint(metrics: PortfolioMetricsSnapshot): SavedRunMetrics {
  return {
    expectedProfitM: finiteOr(metrics.expectedProfitM),
    meanRocPct: finiteOr(metrics.meanRocPct),
    returnOnCollateralPct: finiteOr(metrics.returnOnCollateralPct),
    returnToStdDev: finiteOr(metrics.returnToStdDev),
    stdDevM: finiteOr(metrics.stdDevM),
    tvar100M: finiteOr(metrics.tvar100M),
    tvar250M: finiteOr(metrics.tvar250M),
    returnToTvar100: finiteOr(metrics.returnToTvar100),
    returnToTvar250: finiteOr(metrics.returnToTvar250),
    returnToTvar500: finiteOr(metrics.returnToTvar500),
    returnToTvar1000: finiteOr(metrics.returnToTvar1000),
    tvar50M: finiteOr(metrics.tvar50M),
    tvar500M: finiteOr(metrics.tvar500M),
    tvar1000M: finiteOr(metrics.tvar1000M),
    var100M: finiteOr(metrics.var100M),
    var250M: finiteOr(metrics.var250M),
    deployedCollateralM: finiteOr(metrics.deployedCollateralM),
    fundCapitalM: finiteOr(metrics.fundCapitalM),
    capitalUtilizationPct: finiteOr(metrics.capitalUtilizationPct),
    capitalHeadroomM: finiteOr(metrics.capitalHeadroomM),
    grossPremiumM: finiteOr(metrics.grossPremiumM),
    netPremiumM: finiteOr(metrics.netPremiumM),
    expectedLossM: finiteOr(metrics.expectedLossM),
    elCapitalRatio: finiteOr(metrics.elCapitalRatio),
    riskRewardRatio: finiteOr(metrics.riskRewardRatio),
    retroPremiumM: finiteOr(metrics.retroPremiumM),
    retroExpectedRecoveryM: finiteOr(metrics.retroExpectedRecoveryM),
  };
}

export type WorkbenchConstraint =
  | {
      kind: 'TVAR';
      returnPeriod: number;
      maxTvarM: number;
      regionPerilKey: string;
      peril?: string;
      region?: string;
      measure?: 'TVAR' | 'VAR';
      basis?: 'AEP' | 'OEP';
    }
  | { kind: 'RP_CAP'; regionPerilKey: string; peril?: string; region?: string; maxLimitM: number }
  | { kind: 'EL_CAP'; maxRatio: number }
  | { kind: 'CEDENT_CAP'; maxLimitM: number }
  | {
      kind: 'ROC';
      metric: 'VAR' | 'TVAR' | 'EXPECTED';
      returnPeriod: number | null;
      minRocPct: number;
      basis?: 'AEP' | 'OEP';
    };

export interface WorkbenchPolicy {
  maxSingleLayerLimitM: number | null;
  maxSingleLayerCapitalPct: number | null;
  maxAggregateSharePct: number | null;
  maxOccurrenceSharePct: number | null;
  minLayerRolPct: number | null;
  minLayerAdequacyMultiple: number | null;
  minLayerStandaloneRocPct: number | null;
  minAttachmentM: number | null;
  maxAttachmentM: number | null;
}

function positiveOrNull(value: number | null): number | null {
  return value != null && Number.isFinite(value) && value > 0 ? value : null;
}

function finiteOrNull(value: number | null): number | null {
  return value != null && Number.isFinite(value) ? value : null;
}

export function constraintRowsFromWorkbench(
  constraints: readonly WorkbenchConstraint[],
  policy: WorkbenchPolicy,
): SavedRunConstraint[] {
  const rows: SavedRunConstraint[] = [];
  for (const row of constraints) {
    if (row.kind === 'TVAR') {
      if (!Number.isFinite(row.maxTvarM) || row.maxTvarM <= 0) continue;
      const where = row.regionPerilKey
        ? ` · ${row.regionPerilKey}`
        : row.peril && row.region
          ? ` · ${row.region}-${row.peril}`
          : row.peril
            ? ` · ${row.peril}`
            : row.region
              ? ` · ${row.region}`
              : ' · all perils';
      const named = row.measure || row.basis;
      const word = row.measure === 'VAR' ? 'VaR' : 'TVaR';
      const basisWord = row.basis === 'OEP' ? 'OEP ' : row.basis === 'AEP' ? 'AEP ' : '';
      rows.push({
        kind: 'TVAR',
        label: named ? `1-in-${row.returnPeriod} ${basisWord}${word}${where}` : `1-in-${row.returnPeriod} TVaR${where}`,
        detail: `≤ ${fmtMoneyM(row.maxTvarM, 1)}`,
      });
    } else if (row.kind === 'RP_CAP') {
      rows.push({
        kind: 'RP_CAP',
        label: `${
          row.regionPerilKey ||
          (row.peril || row.region ? [row.region, row.peril].filter(Boolean).join('-') : row.regionPerilKey)
        } limit`,
        detail: `≤ ${fmtMoneyM(row.maxLimitM, 1)}`,
      });
    } else if (row.kind === 'EL_CAP') {
      rows.push({
        kind: 'EL_CAP',
        label: 'EL / capital',
        detail: `≤ ${row.maxRatio}`,
      });
    } else if (row.kind === 'CEDENT_CAP') {
      if (!Number.isFinite(row.maxLimitM) || row.maxLimitM <= 0) continue;
      rows.push({
        kind: 'CEDENT_CAP',
        label: 'Single cedent',
        detail: `≤ ${fmtMoneyM(row.maxLimitM, 1)}`,
      });
    } else {
      const tailWord = row.metric === 'VAR' ? 'VaR' : 'TVaR';
      const basisWord = row.basis === 'OEP' ? 'OEP ' : row.basis === 'AEP' ? 'AEP ' : '';
      const basis =
        row.metric === 'EXPECTED' ? 'mean' : `1-in-${row.returnPeriod ?? ''} ${basisWord}${tailWord}`;
      rows.push({
        kind: 'ROC',
        label: `Return on capital · ${basis}`,
        detail: `≥ ${fmtPct(row.minRocPct, 1)}`,
      });
    }
  }

  const policyRows: {
    key: keyof WorkbenchPolicy;
    label: string;
    detail: (n: number) => string;
    positiveOnly: boolean;
  }[] = [
    { key: 'maxSingleLayerLimitM', label: 'Max single layer limit', detail: (n) => `≤ ${fmtMoneyM(n, 1)}`, positiveOnly: true },
    { key: 'maxSingleLayerCapitalPct', label: 'Max single layer share of capital', detail: (n) => `≤ ${fmtPct(n, 1)}`, positiveOnly: true },
    { key: 'maxAggregateSharePct', label: 'Max aggregate mix', detail: (n) => `≤ ${fmtPct(n, 1)}`, positiveOnly: false },
    { key: 'maxOccurrenceSharePct', label: 'Max occurrence mix', detail: (n) => `≤ ${fmtPct(n, 1)}`, positiveOnly: false },
    { key: 'minLayerRolPct', label: 'Min layer ROL', detail: (n) => `≥ ${fmtPct(n, 1)}`, positiveOnly: true },
    { key: 'minLayerAdequacyMultiple', label: 'Min adequacy', detail: (n) => `≥ ${n}×`, positiveOnly: true },
    { key: 'minLayerStandaloneRocPct', label: 'Min standalone return on capital', detail: (n) => `≥ ${fmtPct(n, 1)}`, positiveOnly: false },
    { key: 'minAttachmentM', label: 'Min attachment', detail: (n) => `≥ ${fmtMoneyM(n, 1)}`, positiveOnly: true },
    { key: 'maxAttachmentM', label: 'Max attachment', detail: (n) => `≤ ${fmtMoneyM(n, 1)}`, positiveOnly: true },
  ];
  for (const field of policyRows) {
    const value = field.positiveOnly ? positiveOrNull(policy[field.key]) : finiteOrNull(policy[field.key]);
    if (value == null) continue;
    rows.push({ kind: 'POLICY', label: field.label, detail: field.detail(value) });
  }
  return rows;
}

export function constraintSummary(rows: readonly SavedRunConstraint[]): string {
  if (rows.length === 0) return 'None';
  return rows.map((row) => (row.detail ? `${row.label} ${row.detail}` : row.label)).join(' · ');
}

export interface SolveCallFields {
  objective: OptimizerObjective;
  mode: 'CURRENT' | 'FORWARD_PLANNING';
  view: 'ADJUSTED' | 'UNADJUSTED';
  totalCapital: number;
  minLineSizeShare: number;
  lockInForceHedges: boolean;
  includedStatuses: readonly string[] | null;
  layerBounds: readonly SavedLayerBound[];
  suggestRetroFromMarket: boolean;
  includeRetroAggXl: boolean;
  includeRetroCatXl: boolean;
  retroCostOfCapitalPct: number;
  minRetroPremiumM: number | null;
  maxRetroPremiumM: number | null;
  minRetroLayers: number | null;
  maxRetroLayers: number | null;
  retroStackLayers: boolean;
  minRetroLineShare: number;
  minRetroRolPct: number | null;
  maxRetroRolPct: number | null;
  catXlReinstatements: number;
  catXlReinstatementPct: number;
}

export function solvedInputsFromCall(
  call: SolveCallFields,
  constraints: readonly WorkbenchConstraint[],
  policy: WorkbenchPolicy,
): SolvedRunInputs {
  return {
    objective: call.objective,
    horizon: call.mode,
    view: call.view,
    fundCapitalM: call.totalCapital,
    minLineShare: call.minLineSizeShare,
    lockInForceHedges: call.lockInForceHedges,
    includedStatuses: call.includedStatuses ? [...call.includedStatuses] : null,
    layerBounds: call.layerBounds.map((bound) => ({ ...bound })),
    retro: {
      enabled: call.suggestRetroFromMarket,
      includeAggXl: call.includeRetroAggXl,
      includeCatXl: call.includeRetroCatXl,
      costOfCapitalPct: call.retroCostOfCapitalPct,
      minPremiumM: call.minRetroPremiumM,
      maxPremiumM: call.maxRetroPremiumM,
      minLayers: call.minRetroLayers,
      maxLayers: call.maxRetroLayers,
      stackLayers: call.retroStackLayers,
      minLineShare: call.minRetroLineShare,
      minRolPct: call.minRetroRolPct,
      maxRolPct: call.maxRetroRolPct,
      catXlReinstatements: call.catXlReinstatements,
      catXlReinstatementPct: call.catXlReinstatementPct,
    },
    constraints: constraints.map((row) => ({ ...row })),
    policy: { ...policy },
  };
}

export function sameSolvedInputs(left: SolvedRunInputs, right: SolvedRunInputs): boolean {
  return JSON.stringify(solvedInputsKey(left)) === JSON.stringify(solvedInputsKey(right));
}

function solvedInputsKey(input: SolvedRunInputs) {
  return {
    objective: input.objective,
    horizon: input.horizon,
    view: input.view,
    fundCapitalM: input.fundCapitalM,
    minLineShare: input.minLineShare,
    lockInForceHedges: input.lockInForceHedges,
    includedStatuses: input.includedStatuses ? [...input.includedStatuses] : null,
    layerBounds: [...input.layerBounds]
      .map((bound) => ({ ...bound }))
      .sort((a, b) => a.layerKey.localeCompare(b.layerKey)),
    retro: input.retro,
    constraints: input.constraints,
    policy: input.policy,
  };
}

export interface BuildSavedRunInput {
  label: string;
  objective: OptimizerObjective;
  horizon: 'CURRENT' | 'FORWARD_PLANNING';
  view: 'ADJUSTED' | 'UNADJUSTED';
  fundCapitalM: number;
  minLineShare: number;
  lockInForceHedges: boolean;
  includedStatuses?: readonly string[] | null;
  layerBounds?: readonly SavedLayerBound[];
  retro: SavedRunRetro;
  constraints: readonly WorkbenchConstraint[];
  policy: WorkbenchPolicy;
  point: FrontierExplorerPoint;
}

export function buildSavedRunBody(input: BuildSavedRunInput): SaveOptimizerRunBody {
  return {
    label: input.label.trim(),
    objective: input.objective,
    horizon: input.horizon,
    view: input.view,
    fundCapitalM: input.fundCapitalM,
    minLineShare: input.minLineShare,
    lockInForceHedges: input.lockInForceHedges,
    includedStatuses: input.includedStatuses ? [...input.includedStatuses] : null,
    layerBounds: (input.layerBounds ?? []).map((bound) => ({ ...bound })),
    retro: input.retro,
    constraints: constraintRowsFromWorkbench(input.constraints, input.policy),
    selectedPointIndex: input.point.pointIndex,
    selectedPointStatus: input.point.status,
    selectedTargetTvar250M: finiteOr(input.point.targetTvar250M),
    metrics: metricsFromPoint(input.point.metrics),
    layers: input.point.layers.map((layer) => ({
      layerKey: layer.layerKey,
      programmeId: layer.programmeId,
      layerId: layer.layerId,
      cedentName: layer.cedentName,
      programmeName: layer.programmeName,
      layerName: layer.layerName,
      direction: layer.direction,
      status: layer.status,
      currentShare: clipShare(layer.currentShare),
      optimalShare: clipShare(layer.optimalShare),
      deltaShare: clipDelta(layer.deltaShare),
    })),
  };
}
