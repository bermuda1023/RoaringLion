import { describe, expect, it } from 'vitest';
import type { FrontierExplorerPoint } from '../components/OptimizerCharts';
import {
  SHARE_MOVE_EPS,
  buildSavedRunBody,
  compareSavedRuns,
  constraintRowsFromWorkbench,
  median,
  metricsFromPoint,
  objectiveShortLabel,
  type SavedOptimizerRun,
  type SavedRunLayer,
  type WorkbenchPolicy,
} from './savedOptimizerRun';

const EMPTY_POLICY: WorkbenchPolicy = {
  maxSingleLayerLimitM: null,
  maxSingleLayerCapitalPct: null,
  maxAggregateSharePct: null,
  maxOccurrenceSharePct: null,
  minLayerRolPct: null,
  minLayerAdequacyMultiple: null,
  minLayerStandaloneRocPct: null,
  minAttachmentM: null,
  maxAttachmentM: null,
};

function layer(layerKey: string, deltaShare: number, name = layerKey): SavedRunLayer {
  return {
    layerKey,
    programmeId: layerKey,
    layerId: 'L1',
    cedentName: name,
    programmeName: 'Cat XL',
    layerName: '1st',
    direction: 'ASSUMED',
    status: 'BOUND',
    currentShare: 0.5,
    optimalShare: 0.5 + deltaShare,
    deltaShare,
  };
}

function run(
  runId: string,
  objective: SavedOptimizerRun['objective'],
  layers: SavedRunLayer[],
): SavedOptimizerRun {
  return {
    runId,
    savedAt: '2026-12-04T15:00:00Z',
    label: runId,
    objective,
    horizon: 'FORWARD_PLANNING',
    view: 'ADJUSTED',
    fundCapitalM: 450,
    minLineShare: 0,
    lockInForceHedges: true,
    retro: {
      enabled: false,
      includeAggXl: true,
      includeCatXl: true,
      costOfCapitalPct: 10,
      minPremiumM: null,
      maxPremiumM: null,
      minLayers: null,
      maxLayers: null,
      stackLayers: false,
      minLineShare: 0,
      minRolPct: null,
      maxRolPct: null,
    },
    constraints: [],
    selectedPointIndex: 2,
    selectedPointStatus: 'Optimal',
    selectedTargetTvar250M: 80,
    metrics: {
      expectedProfitM: 12,
      meanRocPct: 8,
      returnOnCollateralPct: 14,
      returnToStdDev: 1.7,
      stdDevM: 4,
      tvar100M: 60,
      tvar250M: 90,
      returnToTvar100: 0.2,
      returnToTvar250: 0.13,
      returnToTvar500: 0.1,
      returnToTvar1000: 0.08,
      tvar50M: 40,
      tvar500M: 110,
      tvar1000M: 140,
      var100M: 50,
      var250M: 70,
      deployedCollateralM: 100,
      fundCapitalM: 450,
      capitalUtilizationPct: 22,
      capitalHeadroomM: 350,
      grossPremiumM: 20,
      netPremiumM: 18,
      expectedLossM: 8,
      elCapitalRatio: 0.05,
      riskRewardRatio: 0.13,
      retroPremiumM: 0,
      retroExpectedRecoveryM: 0,
    },
    layers,
  };
}

describe('compareSavedRuns', () => {
  it('names the Sharpe objective by the ratio the solve already returns', () => {
    expect(objectiveShortLabel('MAX_RETURN_ON_STD_DEV')).toBe('Sharpe');
  });

  const sharpe = 'MAX_RISK_ADJUSTED_RETURN' as const;
  const tail = 'MAX_RETURN_ON_TVAR_100' as const;
  const runs = [
    run('a', sharpe, [layer('fl', 0.1, 'Florida'), layer('gulf', -0.1, 'Gulf'), layer('quake', 0.1, 'Quake'), layer('euro', 0.1, 'Euro'), layer('flat', 0, 'Flat')]),
    run('b', sharpe, [layer('fl', 0.08, 'Florida'), layer('gulf', -0.2, 'Gulf'), layer('quake', -0.1, 'Quake'), layer('euro', 0.1, 'Euro'), layer('flat', 0, 'Flat')]),
    run('c', tail, [layer('fl', 0.05, 'Florida'), layer('gulf', -0.05, 'Gulf'), layer('quake', 0.02, 'Quake'), layer('euro', 0, 'Euro'), layer('flat', 0, 'Flat')]),
    run('d', tail, [layer('fl', 0.04, 'Florida'), layer('gulf', -0.15, 'Gulf'), layer('quake', -0.04, 'Quake'), layer('euro', 0.1, 'Euro'), layer('flat', 0.0004, 'Flat')]),
  ];

  const themes = compareSavedRuns(runs);
  const byKey = Object.fromEntries(themes.map((row) => [row.layerKey, row]));

  it('calls a layer increased in every run beneficial, even when the objectives differ', () => {
    expect(byKey.fl.theme).toBe('BENEFICIAL');
    expect(byKey.fl.runCount).toBe(4);
    expect(byKey.fl.typicalDeltaShare).toBeCloseTo(median([0.1, 0.08, 0.05, 0.04]), 6);
    expect(byKey.fl.objectives).toEqual([sharpe, tail]);
  });

  it('calls a layer cut in every run destructive', () => {
    expect(byKey.gulf.theme).toBe('DESTRUCTIVE');
    expect(byKey.gulf.cutCount).toBe(4);
    expect(byKey.gulf.typicalDeltaShare).toBeCloseTo(median([-0.1, -0.2, -0.05, -0.15]), 6);
  });

  it('calls a layer that moves both ways mixed', () => {
    expect(byKey.quake.theme).toBe('MIXED');
    expect(byKey.quake.increasedCount).toBe(2);
    expect(byKey.quake.cutCount).toBe(2);
  });

  it('does not call a layer beneficial when one run leaves it flat', () => {
    expect(byKey.euro.theme).toBe('UNEVEN');
    expect(byKey.flat).toBeUndefined();
  });

  it('counts a share change of exactly 0.05 percentage points', () => {
    expect(moveWouldCount(SHARE_MOVE_EPS)).toBe(true);
    expect(moveWouldCount(SHARE_MOVE_EPS / 2)).toBe(false);
    const cut = compareSavedRuns([
      run('a', 'MAX_EXPECTED_PROFIT', [layer('x', -SHARE_MOVE_EPS, 'X')]),
      run('b', 'MAX_EXPECTED_PROFIT', [layer('x', -SHARE_MOVE_EPS, 'X')]),
    ]);
    expect(cut[0]?.theme).toBe('DESTRUCTIVE');
  });

  it('needs two runs', () => {
    expect(compareSavedRuns([runs[0]])).toEqual([]);
  });

  it('does not treat a layer missing from a run as increased in all of them', () => {
    const partial = compareSavedRuns([
      runs[0],
      run('e', tail, [layer('fl', 0.2, 'Florida')]),
    ]);
    expect(partial.find((row) => row.layerKey === 'gulf')?.theme).toBe('UNEVEN');
    expect(partial.find((row) => row.layerKey === 'gulf')?.runCount).toBe(1);
    expect(partial.find((row) => row.layerKey === 'fl')?.theme).toBe('BENEFICIAL');
  });
});

function moveWouldCount(delta: number): boolean {
  const rows = compareSavedRuns([
    run('a', 'MAX_EXPECTED_PROFIT', [layer('x', delta, 'X')]),
    run('b', 'MAX_EXPECTED_PROFIT', [layer('x', delta, 'X')]),
  ]);
  return rows.length === 1 && rows[0].theme === 'BENEFICIAL';
}

describe('saved run snapshot', () => {
  it('copies Sharpe from the solved point and does not divide profit by volatility', () => {
    const copied = metricsFromPoint({
      expectedProfitM: 10,
      meanRocPct: 9,
      stdDevM: 2,
      returnToStdDev: 1.5,
      deployedCollateralM: 100,
      grossPremiumM: 20,
      expectedLossM: 8,
      elCapitalRatio: 0.05,
      riskRewardRatio: 0.1,
      tvar50M: 40,
      tvar100M: 60,
      tvar250M: 90,
      tvar500M: 110,
      tvar1000M: 120,
      var100M: 50,
      var250M: 80,
    });
    expect(copied.returnToStdDev).toBe(1.5);
    expect(copied.expectedProfitM / copied.stdDevM).not.toBe(copied.returnToStdDev);
  });

  it('stores a missing Sharpe as zero instead of inventing the ratio', () => {
    const copied = metricsFromPoint({
      expectedProfitM: 10,
      meanRocPct: 9,
      stdDevM: 2,
      deployedCollateralM: 100,
      grossPremiumM: 20,
      expectedLossM: 8,
      elCapitalRatio: 0.05,
      riskRewardRatio: 0.1,
      tvar50M: 40,
      tvar100M: 60,
      tvar250M: 90,
      tvar500M: 110,
      tvar1000M: 120,
      var100M: 50,
      var250M: 80,
    });
    expect(copied.returnToStdDev).toBe(0);
  });

  it('keeps every constraint row that was set, and skips a blank policy field', () => {
    const rows = constraintRowsFromWorkbench(
      [
        { kind: 'TVAR', returnPeriod: 100, maxTvarM: 95, regionPerilKey: '' },
        { kind: 'CEDENT_CAP', maxLimitM: 85 },
        { kind: 'ROC', metric: 'TVAR', returnPeriod: 250, minRocPct: 8 },
      ],
      { ...EMPTY_POLICY, maxSingleLayerLimitM: 40 },
    );
    expect(rows.map((row) => row.label)).toEqual([
      '1-in-100 TVaR · all perils',
      'Single cedent',
      'Return on capital · 1-in-250 TVaR',
      'Max single layer limit',
    ]);
    expect(rows[0].detail).toContain('95');
    expect(rows[1].detail).toContain('85');
  });

  it('drops a constraint the solve itself omits', () => {
    const rows = constraintRowsFromWorkbench(
      [
        { kind: 'TVAR', returnPeriod: 250, maxTvarM: 0, regionPerilKey: '' },
        { kind: 'CEDENT_CAP', maxLimitM: 0 },
      ],
      { ...EMPTY_POLICY, maxSingleLayerLimitM: 0, maxAggregateSharePct: 0 },
    );
    expect(rows.map((row) => row.label)).toEqual(['Max aggregate mix']);
  });

  it('builds a save body from the selected point without repricing', () => {
    const point: FrontierExplorerPoint = {
      pointIndex: 3,
      targetTvar250M: 115,
      status: 'Optimal',
      solver: 'HiGHS',
      metrics: {
        expectedProfitM: 11,
        meanRocPct: 7.5,
        returnOnCollateralPct: 13,
        returnToStdDev: 2.2,
        stdDevM: 5,
        deployedCollateralM: 80,
        grossPremiumM: 16,
        expectedLossM: 5,
        elCapitalRatio: 0.04,
        riskRewardRatio: 0.12,
        tvar50M: 30,
        tvar100M: 55,
        tvar250M: 88,
        tvar500M: 100,
        tvar1000M: 130,
        var100M: 40,
        var250M: 70,
      },
      layers: [
        {
          layerKey: 'prog::L1',
          programmeId: 'prog',
          layerId: 'L1',
          cedentName: 'Florida Wind',
          programmeName: 'Cat',
          layerName: '1st',
          direction: 'ASSUMED',
          status: 'QUOTED',
          regionPerils: ['US-FL-WS'],
          currentShare: 0.4,
          optimalShare: 0.7,
          deltaShare: 0.3,
          optimalLimitM: 10,
          optimalPremiumM: 2,
          optimalElM: 1,
          optimalExpectedProfitM: 1,
          coTvar100M: 1,
          coTvar250M: 2,
          coTvar250Pct: 10,
          coVar250M: 1,
          coVar250Pct: 8,
        },
      ],
      constraints: [],
      returnPeriodContributions: [],
    };
    const body = buildSavedRunBody({
      label: '  Morning book  ',
      objective: 'MAX_RETURN_ON_TVAR_100',
      horizon: 'CURRENT',
      view: 'UNADJUSTED',
      fundCapitalM: 200,
      minLineShare: 0.05,
      lockInForceHedges: false,
      retro: {
        enabled: true,
        includeAggXl: true,
        includeCatXl: false,
        costOfCapitalPct: 12,
        minPremiumM: 1,
        maxPremiumM: 4,
        minLayers: 1,
        maxLayers: 2,
        stackLayers: true,
        minLineShare: 0.5,
        minRolPct: 5,
        maxRolPct: 20,
      },
      constraints: [{ kind: 'EL_CAP', maxRatio: 0.35 }],
      policy: EMPTY_POLICY,
      point,
    });
    expect(body.label).toBe('Morning book');
    expect(body.objective).toBe('MAX_RETURN_ON_TVAR_100');
    expect(body.horizon).toBe('CURRENT');
    expect(body.lockInForceHedges).toBe(false);
    expect(body.retro.enabled).toBe(true);
    expect(body.constraints).toEqual([{ kind: 'EL_CAP', label: 'EL / capital', detail: '≤ 0.35' }]);
    expect(body.layers[0]).toMatchObject({ layerKey: 'prog::L1', optimalShare: 0.7, deltaShare: 0.3 });
    expect(body.metrics.returnToStdDev).toBe(2.2);
    expect(body.metrics.tvar100M).toBe(55);
    expect(body.selectedPointIndex).toBe(3);
  });
});
