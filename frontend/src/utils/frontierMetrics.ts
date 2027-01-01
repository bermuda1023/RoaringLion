import type { FrontierExplorerPoint, PortfolioMetricsSnapshot } from '../components/OptimizerCharts';
import type { OptimizerObjective } from '../types/contracts';
import { fmtNum, fmtPct, moneyIn } from './format';
import { returnOnCollateralPct } from './optimizerObjectives';

export type XAxisKey =
  | 'tvar250M'
  | 'tvar100M'
  | 'tvar500M'
  | 'tvar1000M'
  | 'stdDevM'
  | 'deployedCollateralM';

export type YAxisKey =
  | 'returnToTvar250'
  | 'returnToTvar100'
  | 'returnToTvar1000'
  | 'returnToStdDev'
  | 'expectedProfitM'
  | 'meanRocPct'
  | 'returnOnCollateralPct';

export type RatioMetricKey =
  | 'returnToTvar100'
  | 'returnToTvar250'
  | 'returnToTvar500'
  | 'returnToTvar1000'
  | 'returnToStdDev';

export type FrontierPresetId = 'ratio250' | 'returnVsTvar' | 'rocVsRisk' | 'ratioStdDev';

export interface FrontierPreset {
  id: FrontierPresetId;
  label: string;
  xKey: XAxisKey;
  yKey: YAxisKey;
  defaultTangent: boolean;
}

export const FRONTIER_PRESETS: readonly FrontierPreset[] = [
  { id: 'ratio250', label: 'Ret / TVaR', xKey: 'tvar250M', yKey: 'returnToTvar250', defaultTangent: false },
  { id: 'returnVsTvar', label: 'Return vs TVaR', xKey: 'tvar250M', yKey: 'expectedProfitM', defaultTangent: true },
  { id: 'rocVsRisk', label: 'ROC vs Risk', xKey: 'tvar250M', yKey: 'meanRocPct', defaultTangent: false },
  { id: 'ratioStdDev', label: 'Ret / Std Dev', xKey: 'stdDevM', yKey: 'returnToStdDev', defaultTangent: false },
] as const;

export const X_AXIS_OPTIONS: readonly { key: XAxisKey; label: string; shortLabel: string }[] = [
  { key: 'tvar250M', label: '1-in-250 TVaR ($M)', shortLabel: 'TVaR 1-in-250' },
  { key: 'tvar100M', label: '1-in-100 TVaR ($M)', shortLabel: 'TVaR 1-in-100' },
  { key: 'tvar500M', label: '1-in-500 TVaR ($M)', shortLabel: 'TVaR 1-in-500' },
  { key: 'tvar1000M', label: '1-in-1000 TVaR ($M)', shortLabel: 'TVaR 1-in-1000' },
  { key: 'stdDevM', label: 'Loss Std Dev ($M)', shortLabel: 'Loss Std Dev' },
  { key: 'deployedCollateralM', label: 'Deployed Capital ($M)', shortLabel: 'Deployed Cap' },
] as const;

export const Y_AXIS_OPTIONS: readonly { key: YAxisKey; label: string; shortLabel: string }[] = [
  { key: 'returnToTvar250', label: 'Return / TVaR 1-in-250 (%)', shortLabel: 'Ret / TVaR 250' },
  { key: 'returnToTvar100', label: 'Return / TVaR 1-in-100 (%)', shortLabel: 'Ret / TVaR 100' },
  { key: 'returnToTvar1000', label: 'Return / TVaR 1-in-1000 (%)', shortLabel: 'Ret / TVaR 1000' },
  { key: 'returnToStdDev', label: 'Return / Std Dev (×)', shortLabel: 'Ret / Std Dev' },
  { key: 'expectedProfitM', label: 'Expected Return ($M)', shortLabel: 'Expected Return ($M)' },
  { key: 'meanRocPct', label: 'Mean return on capital (%)', shortLabel: 'Mean return on capital' },
  { key: 'returnOnCollateralPct', label: 'Return on collateral (%)', shortLabel: 'Return on collateral' },
] as const;

export const AXIS_LABELS: Record<XAxisKey | YAxisKey, string> = Object.fromEntries([
  ...X_AXIS_OPTIONS.map((o) => [o.key, o.label]),
  ...Y_AXIS_OPTIONS.map((o) => [o.key, o.label]),
]) as Record<XAxisKey | YAxisKey, string>;

export interface ActiveRiskHorizon {
  ratioKey: RatioMetricKey;
  riskKey: Exclude<XAxisKey, 'deployedCollateralM'>;
  shortLabel: string;
  label: string;
  isMultiple: boolean;
}

const RISK_HORIZONS: Record<RatioMetricKey, ActiveRiskHorizon> = {
  returnToTvar100: {
    ratioKey: 'returnToTvar100',
    riskKey: 'tvar100M',
    shortLabel: 'Ret/TVaR 100',
    label: 'Return / TVaR 1-in-100',
    isMultiple: false,
  },
  returnToTvar250: {
    ratioKey: 'returnToTvar250',
    riskKey: 'tvar250M',
    shortLabel: 'Ret/TVaR 250',
    label: 'Return / TVaR 1-in-250',
    isMultiple: false,
  },
  returnToTvar500: {
    ratioKey: 'returnToTvar500',
    riskKey: 'tvar500M',
    shortLabel: 'Ret/TVaR 500',
    label: 'Return / TVaR 1-in-500',
    isMultiple: false,
  },
  returnToTvar1000: {
    ratioKey: 'returnToTvar1000',
    riskKey: 'tvar1000M',
    shortLabel: 'Ret/TVaR 1000',
    label: 'Return / TVaR 1-in-1000',
    isMultiple: false,
  },
  returnToStdDev: {
    ratioKey: 'returnToStdDev',
    riskKey: 'stdDevM',
    shortLabel: 'Ret/Std Dev',
    label: 'Return / Std Dev',
    isMultiple: true,
  },
};

export function safeRatio(numerator: number, denominator: number): number {
  return denominator > 1e-6 && Number.isFinite(numerator) && Number.isFinite(denominator)
    ? numerator / denominator
    : 0;
}

/** Read a Return/Risk ratio from a snapshot, falling back cleanly if a response omits newer fields. */
export function getRatioValue(m: PortfolioMetricsSnapshot, key: RatioMetricKey): number {
  const direct = m[key];
  if (typeof direct === 'number' && Number.isFinite(direct)) return direct;
  switch (key) {
    case 'returnToTvar100':
      return safeRatio(m.expectedProfitM, m.tvar100M);
    case 'returnToTvar250':
      return typeof m.riskRewardRatio === 'number' && Number.isFinite(m.riskRewardRatio)
        ? m.riskRewardRatio
        : safeRatio(m.expectedProfitM, m.tvar250M);
    case 'returnToTvar500':
      return safeRatio(m.expectedProfitM, m.tvar500M);
    case 'returnToTvar1000':
      return safeRatio(m.expectedProfitM, m.tvar1000M);
    case 'returnToStdDev':
      return safeRatio(m.expectedProfitM, m.stdDevM ?? 0);
  }
}

/** Read any chart X/Y value in plot units (TVaR ratios plotted in percentage points so axes read 44.0%). */
export function getAxisPlotValue(m: PortfolioMetricsSnapshot, key: XAxisKey | YAxisKey): number {
  switch (key) {
    case 'returnToTvar100':
      return getRatioValue(m, 'returnToTvar100') * 100;
    case 'returnToTvar250':
      return getRatioValue(m, 'returnToTvar250') * 100;
    case 'returnToTvar1000':
      return getRatioValue(m, 'returnToTvar1000') * 100;
    case 'returnToStdDev':
      return getRatioValue(m, 'returnToStdDev');
    case 'returnOnCollateralPct':
      return collateralReturnPct(m);
    case 'stdDevM':
      return typeof m.stdDevM === 'number' && Number.isFinite(m.stdDevM) ? m.stdDevM : 0;
    default: {
      const v = m[key];
      return typeof v === 'number' && Number.isFinite(v) ? v : 0;
    }
  }
}

/** Resolve which Return/Risk ratio horizon is active for peak highlighting and tangent rays. */
export function activeRiskHorizon(xKey: XAxisKey, yKey: YAxisKey): ActiveRiskHorizon {
  if (yKey === 'returnToTvar100') return RISK_HORIZONS.returnToTvar100;
  if (yKey === 'returnToTvar250') return RISK_HORIZONS.returnToTvar250;
  if (yKey === 'returnToTvar1000') return RISK_HORIZONS.returnToTvar1000;
  if (yKey === 'returnToStdDev') return RISK_HORIZONS.returnToStdDev;
  if (xKey === 'tvar100M') return RISK_HORIZONS.returnToTvar100;
  if (xKey === 'tvar500M') return RISK_HORIZONS.returnToTvar500;
  if (xKey === 'tvar1000M') return RISK_HORIZONS.returnToTvar1000;
  if (xKey === 'stdDevM') return RISK_HORIZONS.returnToStdDev;
  return RISK_HORIZONS.returnToTvar250;
}

export function isRiskAxis(xKey: XAxisKey): xKey is Exclude<XAxisKey, 'deployedCollateralM'> {
  return xKey !== 'deployedCollateralM';
}

export function canShowTangent(xKey: XAxisKey, yKey: YAxisKey): boolean {
  return yKey === 'expectedProfitM' && isRiskAxis(xKey);
}

/**
 * Find the feasible frontier point maximizing Return/Risk for `ratioKey`.
 * Breaks near-ties (within `tieTol`, e.g. points on an initial linear ray) toward higher expected return.
 */
export function findPeakReturnRiskPoint(
  frontier: FrontierExplorerPoint[],
  ratioKey: RatioMetricKey,
  tieTol = 1e-3,
): FrontierExplorerPoint | null {
  const feasible = frontier.filter((p) => p.status === 'Optimal' || p.status === 'Feasible');
  if (!feasible.length) return null;
  let maxRatio = -Infinity;
  for (const p of feasible) {
    const r = getRatioValue(p.metrics, ratioKey);
    if (r > maxRatio) maxRatio = r;
  }
  const nearPeak = feasible.filter((p) => getRatioValue(p.metrics, ratioKey) >= maxRatio - tieTol);
  nearPeak.sort((a, b) => {
    if (b.metrics.expectedProfitM !== a.metrics.expectedProfitM) {
      return b.metrics.expectedProfitM - a.metrics.expectedProfitM;
    }
    return getRatioValue(b.metrics, ratioKey) - getRatioValue(a.metrics, ratioKey);
  });
  return nearPeak[0] ?? null;
}

function feasibleFrontier(frontier: FrontierExplorerPoint[]): FrontierExplorerPoint[] {
  return frontier.filter((p) => p.status === 'Optimal' || p.status === 'Feasible');
}

/** Feasible point with the highest score. Near-ties break toward higher expected profit. */
export function findPeakByScore(
  frontier: FrontierExplorerPoint[],
  score: (metrics: PortfolioMetricsSnapshot) => number,
  tieTol = 1e-6,
): FrontierExplorerPoint | null {
  const feasible = feasibleFrontier(frontier);
  if (!feasible.length) return null;
  let maxScore = -Infinity;
  for (const point of feasible) {
    const value = score(point.metrics);
    if (value > maxScore) maxScore = value;
  }
  const near = feasible.filter((point) => score(point.metrics) >= maxScore - tieTol);
  near.sort((a, b) => {
    if (b.metrics.expectedProfitM !== a.metrics.expectedProfitM) {
      return b.metrics.expectedProfitM - a.metrics.expectedProfitM;
    }
    return score(b.metrics) - score(a.metrics);
  });
  return near[0] ?? null;
}

/**
 * Feasible point that wins the objective the user selected.
 * This is a display choice. It does not change the solver's recommended index.
 */
export function findObjectivePeak(
  frontier: FrontierExplorerPoint[],
  objective: OptimizerObjective,
  riskAversionLambda = 0.15,
): FrontierExplorerPoint | null {
  switch (objective) {
    case 'MAX_EXPECTED_PROFIT':
      return findPeakByScore(frontier, (m) => m.expectedProfitM);
    case 'MAX_RETURN_ON_STD_DEV':
      return findPeakReturnRiskPoint(frontier, 'returnToStdDev');
    case 'MAX_RETURN_ON_COLLATERAL':
      return findPeakReturnOnCollateralPoint(frontier);
    case 'MAX_RETURN_ON_TVAR_100':
      return findPeakReturnRiskPoint(frontier, 'returnToTvar100');
    case 'MAX_RETURN_ON_TVAR_250':
      return findPeakReturnRiskPoint(frontier, 'returnToTvar250');
    case 'MAX_RETURN_ON_TVAR_1000':
      return findPeakReturnRiskPoint(frontier, 'returnToTvar1000');
    case 'MIN_TVAR_250':
      return findPeakByScore(frontier, (m) => -m.tvar250M);
    case 'MAX_RISK_ADJUSTED_RETURN':
      return findPeakByScore(frontier, (m) => m.expectedProfitM - riskAversionLambda * m.tvar250M);
  }
}

/** Chart axes that match the selected objective. The user can still switch them afterwards. */
/** Caption under the frontier chart. The label is the axis the solver actually stepped. */
export function frontierAxisCaption(label: string | null | undefined, occurrence: boolean): string {
  const axis = label && label.trim() ? label.trim() : "the solver's aggregate 1-in-250 tail";
  const tail = occurrence ? ' Occurrence is the readout above, on these shares.' : '';
  return `Frontier axis is ${axis}.${tail}`;
}

export function axesForObjective(objective: OptimizerObjective): { xKey: XAxisKey; yKey: YAxisKey } {
  switch (objective) {
    case 'MAX_EXPECTED_PROFIT':
      return { xKey: 'tvar250M', yKey: 'expectedProfitM' };
    case 'MAX_RETURN_ON_STD_DEV':
      return { xKey: 'stdDevM', yKey: 'returnToStdDev' };
    case 'MAX_RETURN_ON_COLLATERAL':
      // Trust collateral, not mean ROC. Mean ROC is return on fund capital.
      return { xKey: 'deployedCollateralM', yKey: 'returnOnCollateralPct' };
    case 'MAX_RETURN_ON_TVAR_100':
      return { xKey: 'tvar100M', yKey: 'returnToTvar100' };
    case 'MAX_RETURN_ON_TVAR_250':
      return { xKey: 'tvar250M', yKey: 'returnToTvar250' };
    case 'MAX_RETURN_ON_TVAR_1000':
      return { xKey: 'tvar1000M', yKey: 'returnToTvar1000' };
    case 'MIN_TVAR_250':
    case 'MAX_RISK_ADJUSTED_RETURN':
      return { xKey: 'tvar250M', yKey: 'expectedProfitM' };
  }
}

/** Short name of the objective star, used on the chart legend and the jump button. */
export function objectivePeakLabel(objective: OptimizerObjective): string {
  switch (objective) {
    case 'MAX_EXPECTED_PROFIT':
      return 'Expected return';
    case 'MAX_RETURN_ON_STD_DEV':
      return 'Sharpe';
    case 'MAX_RETURN_ON_COLLATERAL':
      return 'On collateral';
    case 'MAX_RETURN_ON_TVAR_100':
      return 'Ret/TVaR 100';
    case 'MAX_RETURN_ON_TVAR_250':
      return 'Ret/TVaR 250';
    case 'MAX_RETURN_ON_TVAR_1000':
      return 'Ret/TVaR 1000';
    case 'MIN_TVAR_250':
      return 'TVaR 250';
    case 'MAX_RISK_ADJUSTED_RETURN':
      return 'Risk-adjusted return';
  }
}

export type ObjectiveHighlight =
  | 'profit'
  | 'returnToStdDev'
  | 'collateral'
  | 'returnToTvar100'
  | 'returnToTvar250'
  | 'returnToTvar1000'
  | 'tvar';

/** Which results card is the selected objective. */
export function objectiveHighlight(objective: OptimizerObjective): ObjectiveHighlight {
  switch (objective) {
    case 'MAX_EXPECTED_PROFIT':
    case 'MAX_RISK_ADJUSTED_RETURN':
      return 'profit';
    case 'MAX_RETURN_ON_STD_DEV':
      return 'returnToStdDev';
    case 'MAX_RETURN_ON_COLLATERAL':
      return 'collateral';
    case 'MAX_RETURN_ON_TVAR_100':
      return 'returnToTvar100';
    case 'MAX_RETURN_ON_TVAR_250':
      return 'returnToTvar250';
    case 'MAX_RETURN_ON_TVAR_1000':
      return 'returnToTvar1000';
    case 'MIN_TVAR_250':
      return 'tvar';
  }
}

/**
 * Expected underwriting profit as a percent of trust collateral.
 * Uses the snapshot's return when the solver sent it, otherwise profit ÷ deployed collateral.
 * Deployed collateral for an assumed deal is max(0, limit − premium) × line.
 */
export function collateralReturnPct(
  m: Pick<PortfolioMetricsSnapshot, 'returnOnCollateralPct' | 'expectedProfitM' | 'deployedCollateralM'>,
): number {
  if (typeof m.returnOnCollateralPct === 'number' && Number.isFinite(m.returnOnCollateralPct)) {
    return m.returnOnCollateralPct;
  }
  return returnOnCollateralPct(m.expectedProfitM, m.deployedCollateralM);
}

/**
 * Feasible frontier point with the highest return on trust collateral.
 * Near-ties (within `tieTol` percentage points) break toward higher expected profit.
 */
export function findPeakReturnOnCollateralPoint(
  frontier: FrontierExplorerPoint[],
  tieTol = 1e-3,
): FrontierExplorerPoint | null {
  const feasible = frontier.filter((p) => p.status === 'Optimal' || p.status === 'Feasible');
  if (!feasible.length) return null;
  let maxPct = -Infinity;
  for (const p of feasible) {
    const r = collateralReturnPct(p.metrics);
    if (r > maxPct) maxPct = r;
  }
  const nearPeak = feasible.filter((p) => collateralReturnPct(p.metrics) >= maxPct - tieTol);
  nearPeak.sort((a, b) => {
    if (b.metrics.expectedProfitM !== a.metrics.expectedProfitM) {
      return b.metrics.expectedProfitM - a.metrics.expectedProfitM;
    }
    return collateralReturnPct(b.metrics) - collateralReturnPct(a.metrics);
  });
  return nearPeak[0] ?? null;
}

/** Format a raw ratio (e.g. 0.4405 -> "44.1%", or multiple 2.85 -> "2.85×"). */
export function formatRatioHeadline(ratio: number, isMultiple = false): string {
  if (!Number.isFinite(ratio)) return '—';
  return isMultiple ? `${fmtNum(ratio, 2)}×` : fmtPct(ratio * 100, 1);
}

/** Format a raw ratio with both percentage and multiple for TVaR ratios (e.g. "44.1% (0.441×)"). */
export function formatRatioDual(ratio: number, isMultiple = false): string {
  if (!Number.isFinite(ratio)) return '—';
  if (isMultiple) return `${fmtNum(ratio, 2)}×`;
  return `${fmtPct(ratio * 100, 1)} (${fmtNum(ratio, 3)}×)`;
}

/** An axis or option label in the book's currency. */
export function axisLabelIn(label: string, currency?: string): string {
  return label.replace('$M', moneyIn(currency).unitM);
}

/** Format a plotted axis value with appropriate units for tooltips. */
export function formatAxisValue(key: XAxisKey | YAxisKey, plotValue: number, currency?: string): string {
  const { fmtMoneyM } = moneyIn(currency);
  if (!Number.isFinite(plotValue)) return '—';
  if (key === 'returnToTvar100' || key === 'returnToTvar250' || key === 'returnToTvar1000') {
    return `${fmtPct(plotValue, 1)} (${fmtNum(plotValue / 100, 3)}×)`;
  }
  if (key === 'returnToStdDev') return `${fmtNum(plotValue, 2)}×`;
  if (key === 'meanRocPct' || key === 'returnOnCollateralPct') return fmtPct(plotValue, 2);
  return fmtMoneyM(plotValue, 2);
}

/** Format compact tick labels on chart axes. */
export function formatAxisTick(key: XAxisKey | YAxisKey, plotValue: number, currency?: string): string {
  const { fmtMoneyM } = moneyIn(currency);
  if (!Number.isFinite(plotValue)) return '';
  if (key === 'returnToTvar100' || key === 'returnToTvar250' || key === 'returnToTvar1000') {
    return `${plotValue.toFixed(1)}%`;
  }
  if (key === 'returnToStdDev') return `${plotValue.toFixed(2)}×`;
  if (key === 'meanRocPct' || key === 'returnOnCollateralPct') return `${plotValue.toFixed(1)}%`;
  return fmtMoneyM(plotValue, 0);
}

export interface TangentRaySpec {
  points: [number, number][];
  slope: number;
  label: string;
}

/** Compute an origin iso-ratio tangent ray through the peak Return/Risk point for Return-vs-Risk charts. */
export function computeTangentRay(
  frontier: FrontierExplorerPoint[],
  initial: PortfolioMetricsSnapshot,
  xKey: XAxisKey,
  yKey: YAxisKey,
  peak: FrontierExplorerPoint | null,
): TangentRaySpec | null {
  if (!canShowTangent(xKey, yKey) || !peak) return null;
  const peakX = getAxisPlotValue(peak.metrics, xKey);
  const peakY = getAxisPlotValue(peak.metrics, yKey);
  if (peakX <= 1e-6 || peakY <= 1e-6) return null;

  const slope = peakY / peakX;
  const horizon = activeRiskHorizon(xKey, yKey);
  const xs = [initial, ...frontier.map((p) => p.metrics)].map((m) => getAxisPlotValue(m, xKey));
  const ys = [initial, ...frontier.map((p) => p.metrics)].map((m) => getAxisPlotValue(m, yKey));
  const maxX = Math.max(peakX, ...xs);
  const maxY = Math.max(peakY, ...ys);
  // Extend past the peak without blowing up the Y scale above the frontier
  const endX = Math.max(peakX, Math.min(maxX * 1.04, (maxY * 1.12) / slope));
  const endY = slope * endX;

  return {
    points: [
      [0, 0],
      [peakX, peakY],
      [endX, endY],
    ],
    slope,
    label: `Peak ${formatRatioHeadline(slope, horizon.isMultiple)}`,
  };
}

export function detectActivePreset(xKey: XAxisKey, yKey: YAxisKey): FrontierPresetId | null {
  const match = FRONTIER_PRESETS.find((p) => p.xKey === xKey && p.yKey === yKey);
  return match ? match.id : null;
}

export function isPlottedFrontierPoint(status: string): boolean {
  return status === 'Optimal' || status === 'Feasible';
}

/**
 * Points the scrubber can land on.
 * Feasible points are the ones drawn on the frontier. Infeasible budgets stay in the
 * response but are not a stop, unless every budget failed — then the full list stays
 * so the infeasible diagnostics are still reachable.
 */
export function navigableFrontier<T extends { status: string }>(points: readonly T[]): T[] {
  const feasible = points.filter((point) => isPlottedFrontierPoint(point.status));
  return feasible.length > 0 ? feasible : [...points];
}

/** Clamp a scrubber index into `[0, count - 1]`. An empty frontier stays at 0. */
export function clampFrontierIndex(index: number, count: number): number {
  if (count <= 0 || !Number.isFinite(index)) return 0;
  const whole = Math.trunc(index);
  if (whole < 0) return 0;
  if (whole >= count) return count - 1;
  return whole;
}

/** Step a scrubber index by `delta` and clamp to the navigable list. */
export function stepFrontierIndex(index: number, delta: number, count: number): number {
  if (count <= 0) return 0;
  return clampFrontierIndex(clampFrontierIndex(index, count) + delta, count);
}

/**
 * Map a slot in the returned frontier array onto the scrubber.
 * `frontierIndex` is an array position, not `pointIndex`.
 */
export function navigableIndexForFrontierSlot<T extends { status: string }>(
  points: readonly T[],
  frontierIndex: number,
): number {
  const nav = navigableFrontier(points);
  if (nav.length === 0) return 0;
  const point = Number.isInteger(frontierIndex) ? points[frontierIndex] : undefined;
  if (point) {
    const at = nav.indexOf(point);
    if (at >= 0) return at;
  }
  return clampFrontierIndex(frontierIndex, nav.length);
}

/** 1-based label for the scrubber, bound to the navigable count. */
export function frontierPointLabel(index: number, count: number): string {
  if (count <= 0) return 'Point 0 of 0';
  return `Point ${clampFrontierIndex(index, count) + 1} of ${count}`;
}

/**
 * Short note when the curve has fewer stops than the user asked for.
 * `navigableCount` is the scrubber length. `returnedCount` is `frontier.length`.
 */
export function frontierShortfallNote(
  returnedCount: number,
  navigableCount: number,
  requestedCount: number,
): string | null {
  if (!Number.isFinite(requestedCount) || requestedCount <= 0 || navigableCount >= requestedCount) return null;
  if (navigableCount < returnedCount) {
    return `${navigableCount} feasible of ${requestedCount} requested`;
  }
  return `${returnedCount} of ${requestedCount} requested`;
}
