import { describe, expect, it } from 'vitest';
import type { FrontierExplorerPoint, PortfolioMetricsSnapshot } from '../components/OptimizerCharts';
import {
  activeRiskHorizon,
  canShowTangent,
  collateralReturnPct,
  computeTangentRay,
  detectActivePreset,
  axesForObjective,
  findObjectivePeak,
  findPeakReturnOnCollateralPoint,
  findPeakReturnRiskPoint,
  clampFrontierIndex,
  formatAxisTick,
  formatAxisValue,
  formatRatioDual,
  formatRatioHeadline,
  frontierAxisCaption,
  frontierPointLabel,
  frontierShortfallNote,
  getAxisPlotValue,
  getRatioValue,
  navigableFrontier,
  navigableIndexForFrontierSlot,
  stepFrontierIndex,
} from './frontierMetrics';

function makeMetrics(overrides: Partial<PortfolioMetricsSnapshot> = {}): PortfolioMetricsSnapshot {
  return {
    expectedProfitM: 20,
    meanRocPct: 15.5,
    deployedCollateralM: 120,
    grossPremiumM: 26,
    expectedLossM: 6,
    elCapitalRatio: 0.0375,
    riskRewardRatio: 0.4,
    stdDevM: 8,
    returnToTvar100: 0.45,
    returnToTvar250: 0.4,
    returnToTvar500: 0.34,
    returnToTvar1000: 0.3,
    returnToStdDev: 2.5,
    tvar50M: 35,
    tvar100M: 44.44,
    tvar250M: 50,
    tvar500M: 58.82,
    tvar1000M: 66.67,
    var100M: 38,
    var250M: 45,
    ...overrides,
  };
}

function makePoint(pointIndex: number, overrides: Partial<PortfolioMetricsSnapshot>, status = 'Optimal'): FrontierExplorerPoint {
  return {
    pointIndex,
    targetTvar250M: overrides.tvar250M ?? 50,
    status,
    solver: 'HiGHS LP',
    metrics: makeMetrics(overrides),
    layers: [],
    constraints: [],
    returnPeriodContributions: [],
  };
}

describe('frontierMetrics helpers', () => {
  it('computes fallback ratios when newer backend fields are absent', () => {
    const legacy = makeMetrics({
      expectedProfitM: 25,
      tvar100M: 50,
      tvar250M: 62.5,
      tvar1000M: 100,
      stdDevM: 10,
      returnToTvar100: undefined,
      returnToTvar250: undefined,
      returnToTvar1000: undefined,
      returnToStdDev: undefined,
      riskRewardRatio: 0.4,
    });
    expect(getRatioValue(legacy, 'returnToTvar100')).toBeCloseTo(0.5, 4);
    expect(getRatioValue(legacy, 'returnToTvar250')).toBeCloseTo(0.4, 4);
    expect(getRatioValue(legacy, 'returnToTvar1000')).toBeCloseTo(0.25, 4);
    expect(getRatioValue(legacy, 'returnToStdDev')).toBeCloseTo(2.5, 4);
    expect(getAxisPlotValue(legacy, 'returnToTvar250')).toBeCloseTo(40, 4);
    expect(getAxisPlotValue(legacy, 'returnToStdDev')).toBeCloseTo(2.5, 4);
  });

  it('resolves the active risk horizon from Y ratio or X risk axis', () => {
    expect(activeRiskHorizon('tvar250M', 'returnToTvar100').ratioKey).toBe('returnToTvar100');
    expect(activeRiskHorizon('tvar100M', 'expectedProfitM').ratioKey).toBe('returnToTvar100');
    expect(activeRiskHorizon('tvar1000M', 'expectedProfitM').ratioKey).toBe('returnToTvar1000');
    expect(activeRiskHorizon('stdDevM', 'expectedProfitM').ratioKey).toBe('returnToStdDev');
    expect(activeRiskHorizon('deployedCollateralM', 'expectedProfitM').ratioKey).toBe('returnToTvar250');
    expect(canShowTangent('tvar250M', 'expectedProfitM')).toBe(true);
    expect(canShowTangent('deployedCollateralM', 'expectedProfitM')).toBe(false);
    expect(canShowTangent('tvar250M', 'returnToTvar250')).toBe(false);
  });

  it('finds the peak Return/Risk point and breaks near-ties in favor of the higher-return knee', () => {
    const frontier = [
      makePoint(0, { expectedProfitM: 12, tvar250M: 27.25, returnToTvar250: 0.4404 }),
      makePoint(1, { expectedProfitM: 23, tvar250M: 52.3, returnToTvar250: 0.4398 }), // knee within 0.001
      makePoint(2, { expectedProfitM: 28, tvar250M: 74.4, returnToTvar250: 0.3763 }),
      makePoint(3, { expectedProfitM: 40, tvar250M: 50, returnToTvar250: 0.8 }, 'Infeasible'),
    ];
    const peak = findPeakReturnRiskPoint(frontier, 'returnToTvar250');
    expect(peak?.pointIndex).toBe(1);
  });

  it('peaks on return on trust collateral, not the 1-in-250 TVaR ratio', () => {
    const frontier = [
      makePoint(0, { expectedProfitM: 20, deployedCollateralM: 80, returnToTvar250: 0.2, returnToStdDev: 4.5, stdDevM: 2 }),
      makePoint(1, { expectedProfitM: 30, deployedCollateralM: 200, returnToTvar250: 0.784, returnToStdDev: 1.2, stdDevM: 20 }),
      makePoint(2, { expectedProfitM: 40, deployedCollateralM: 400, returnToTvar250: 0.3 }, 'Infeasible'),
    ];
    expect(collateralReturnPct(frontier[0].metrics)).toBeCloseTo(25, 4);
    expect(collateralReturnPct(frontier[1].metrics)).toBeCloseTo(15, 4);
    expect(findPeakReturnOnCollateralPoint(frontier)?.pointIndex).toBe(0);
    expect(findObjectivePeak(frontier, 'MAX_RETURN_ON_COLLATERAL')?.pointIndex).toBe(0);
    expect(findObjectivePeak(frontier, 'MAX_EXPECTED_PROFIT')?.pointIndex).toBe(1);
    expect(axesForObjective('MAX_RETURN_ON_COLLATERAL')).toEqual({
      xKey: 'deployedCollateralM',
      yKey: 'returnOnCollateralPct',
    });
    expect(axesForObjective('MAX_EXPECTED_PROFIT').yKey).toBe('expectedProfitM');
    expect(findObjectivePeak(frontier, 'MAX_RETURN_ON_STD_DEV')?.pointIndex).toBe(0);
    expect(axesForObjective('MAX_RETURN_ON_STD_DEV')).toEqual({ xKey: 'stdDevM', yKey: 'returnToStdDev' });
    expect(getAxisPlotValue(frontier[0].metrics, 'returnOnCollateralPct')).toBeCloseTo(25, 4);
  });

  it('builds an origin iso-ratio tangent ray through the peak point', () => {
    const p0 = makePoint(0, { expectedProfitM: 15, tvar250M: 35, returnToTvar250: 0.4286 });
    const p1 = makePoint(1, { expectedProfitM: 23, tvar250M: 52, returnToTvar250: 0.4423 });
    const p2 = makePoint(2, { expectedProfitM: 28, tvar250M: 74, returnToTvar250: 0.3784 });
    const init = makeMetrics({ expectedProfitM: 25, tvar250M: 79, returnToTvar250: 0.3165 });
    const ray = computeTangentRay([p0, p1, p2], init, 'tvar250M', 'expectedProfitM', p1);
    expect(ray).not.toBeNull();
    expect(ray!.points[0]).toEqual([0, 0]);
    expect(ray!.points[1]).toEqual([52, 23]);
    expect(ray!.slope).toBeCloseTo(23 / 52, 4);
    expect(ray!.points[2][1]).toBeCloseTo(ray!.slope * ray!.points[2][0], 4);
    expect(ray!.label).toContain('44.2%');
    expect(computeTangentRay([p0, p1, p2], init, 'tvar250M', 'returnToTvar250', p1)).toBeNull();
  });

  it('formats ratios, axis ticks, and detects presets cleanly', () => {
    expect(formatRatioHeadline(0.4405)).toBe('44.1%');
    expect(formatRatioHeadline(2.85, true)).toBe('2.85×');
    expect(formatRatioDual(0.4405)).toBe('44.1% (0.441×)');
    expect(formatAxisTick('returnToTvar250', 44.1)).toBe('44.1%');
    expect(formatAxisTick('tvar250M', 52)).toBe('$52m');
    expect(formatAxisTick('expectedProfitM', -5)).toBe('-$5m');
    expect(formatAxisValue('returnToTvar250', 44.1)).toBe('44.1% (0.441×)');
    expect(detectActivePreset('tvar250M', 'returnToTvar250')).toBe('ratio250');
    expect(detectActivePreset('tvar250M', 'expectedProfitM')).toBe('returnVsTvar');
    expect(detectActivePreset('tvar100M', 'returnToTvar1000')).toBeNull();
  });

  it('clamps scrubbing to the feasible points when fewer than requested were solved', () => {
    const frontier = [
      makePoint(0, { expectedProfitM: 10 }),
      makePoint(2, { expectedProfitM: 12 }),
      makePoint(5, { expectedProfitM: 18 }),
      makePoint(8, { expectedProfitM: 40 }, 'Infeasible'),
      makePoint(11, { expectedProfitM: 50 }, 'Infeasible'),
    ];
    const nav = navigableFrontier(frontier);
    expect(nav.map((point) => point.pointIndex)).toEqual([0, 2, 5]);
    expect(frontierPointLabel(2, nav.length)).toBe('Point 3 of 3');
    expect(frontierPointLabel(11, nav.length)).toBe('Point 3 of 3');
    expect(clampFrontierIndex(11, nav.length)).toBe(2);
    expect(clampFrontierIndex(-4, nav.length)).toBe(0);
    expect(clampFrontierIndex(Number.NaN, nav.length)).toBe(0);
    expect(stepFrontierIndex(0, -1, nav.length)).toBe(0);
    expect(stepFrontierIndex(2, 1, nav.length)).toBe(2);
    expect(stepFrontierIndex(1, 1, nav.length)).toBe(2);
    expect(stepFrontierIndex(11, 1, 7)).toBe(6);
    // A click reports the array slot. pointIndex 5 sits at slot 2, which is scrubber stop 3.
    expect(navigableIndexForFrontierSlot(frontier, 2)).toBe(2);
    // An infeasible slot past the curve clamps onto the last plotted stop instead of indexing off the array.
    expect(navigableIndexForFrontierSlot(frontier, 11)).toBe(2);
    expect(navigableIndexForFrontierSlot(frontier, 4)).toBe(2);
    expect(frontierShortfallNote(12, 7, 12)).toBe('7 feasible of 12 requested');
    expect(frontierShortfallNote(7, 7, 12)).toBe('7 of 12 requested');
    expect(frontierShortfallNote(12, 12, 12)).toBeNull();
  });

  it('keeps an all-infeasible frontier navigable so the diagnostics stay reachable', () => {
    const frontier = [
      makePoint(0, { expectedProfitM: 10 }, 'Infeasible'),
      makePoint(4, { expectedProfitM: 11 }, 'Infeasible'),
    ];
    expect(navigableFrontier(frontier)).toHaveLength(2);
    expect(frontierPointLabel(4, 2)).toBe('Point 2 of 2');
    expect(stepFrontierIndex(1, 1, 2)).toBe(1);
  });

  it('names the swept frontier axis and keeps the old 1-in-250 caption when the response has none', () => {
    expect(frontierAxisCaption('1-in-100 AEP TVaR', false)).toBe('Frontier axis is 1-in-100 AEP TVaR.');
    expect(frontierAxisCaption('deployed trust collateral', false)).toBe(
      'Frontier axis is deployed trust collateral.',
    );
    expect(frontierAxisCaption('the standard deviation of annual profit', true)).toBe(
      "Frontier axis is the standard deviation of annual profit. Occurrence is the readout above, on these shares.",
    );
    expect(frontierAxisCaption(null, false)).toBe("Frontier axis is the solver's aggregate 1-in-250 tail.");
    expect(frontierAxisCaption('  ', true)).toBe(
      "Frontier axis is the solver's aggregate 1-in-250 tail. Occurrence is the readout above, on these shares.",
    );
  });
});
