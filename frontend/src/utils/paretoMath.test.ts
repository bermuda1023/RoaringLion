import { describe, expect, it } from 'vitest';
import { cappedAnnualEl, evalPerilModelOnLayer, fitTruncatedLognormal, type FittedPerilModel } from './paretoMath';

function model(overrides: Partial<FittedPerilModel> = {}): FittedPerilModel {
  return {
    peril: 'WS',
    modelFamily: 'PARETO',
    thresholdM: 1,
    tailCapM: null,
    annualFrequencyLambda: 4,
    alpha: 1.2,
    xi: null,
    sigma: null,
    mu: null,
    numYears: 1,
    trendedEvents: [
      { year: 2020, lossM: 20 },
      { year: 2020, lossM: 20 },
    ],
    catWeightPct: 100,
    burnWeightPct: 0,
    paretoWeightPct: 0,
    ...overrides,
  };
}

describe('paretoMath batch 3', () => {
  it('raises sigma when the lognormal sample is left-truncated', () => {
    const exceedances = [20, 25, 30, 40, 55, 80, 120, 200];
    const logs = exceedances.map((x) => Math.log(x));
    const mean = logs.reduce((s, v) => s + v, 0) / logs.length;
    const naive = Math.sqrt(logs.reduce((s, v) => s + (v - mean) ** 2, 0) / (logs.length - 1));
    const fitted = fitTruncatedLognormal(exceedances, 18);
    expect(fitted.sigma).toBeGreaterThan(naive);
  });

  it('caps the analytical year at (1 + reinstatements) times the limit', () => {
    const open = evalPerilModelOnLayer(model(), 0, 10, null);
    const closed = evalPerilModelOnLayer(model(), 0, 10, 0);
    expect(open.paretoEl100).toBeGreaterThan(10);
    expect(closed.paretoEl100).toBeLessThanOrEqual(10);
    expect(closed.paretoEl100).toBeCloseTo(cappedAnnualEl(4, open.paretoEl100 / 4, 10), 3);
  });

  it('caps historical burn by year the same way the backend does', () => {
    const row = evalPerilModelOnLayer(model({ annualFrequencyLambda: 0, alpha: null }), 0, 10, 0);
    expect(row.histBurnEl100).toBe(10);
    const open = evalPerilModelOnLayer(model({ annualFrequencyLambda: 0, alpha: null }), 0, 10, null);
    expect(open.histBurnEl100).toBe(20);
  });
});
