import { describe, expect, it } from 'vitest';
import {
  extraWeightsFromSaved,
  percentsFromFractions,
  perilElsFor,
  weightsFromSaved,
  type BlendLayerInput,
  type CatElRow,
  type SavedLayerPerilFit,
} from './experienceBlend';
import { fmtMoneyB, fmtMoneyM } from './format';
import { layerShare, programmeOurAmount } from './ourShare';
import type { FittedPerilModel } from './paretoMath';

const SAMPLE_FITTED_MODEL: FittedPerilModel = {
  peril: 'WS',
  modelFamily: 'PARETO',
  thresholdM: 25,
  tailCapM: null,
  annualFrequencyLambda: 0.45,
  alpha: 1.8,
  xi: null,
  sigma: null,
  mu: null,
  numYears: 20,
  trendedEvents: [
    { year: 2010, lossM: 30 },
    { year: 2017, lossM: 55 },
    { year: 2022, lossM: 80 },
  ],
  catWeightPct: 100,
  burnWeightPct: 0,
  paretoWeightPct: 0,
};

const SAMPLE_CAT_ROW: CatElRow = {
  layerId: 'l1',
  totalCatEl100M: 4.5,
  byPeril: { WS: 4.5 },
  unadjustedTotal100M: 4.0,
  unadjustedByPeril: { WS: 4.0 },
  modelledPerils: ['WS'],
};

describe('Audit 5caf43b — frontend math, currency, and Rule 1 regressions', () => {
  it('C-10.2: perilElsFor suppresses burn/pareto on ILW, Quota Share, Surplus Share, and zero-limit layers', () => {
    const baseLayer: BlendLayerInput = {
      layerId: 'l1',
      code: 'L1',
      label: 'Layer 1',
      nodeType: 'OCC_XL',
      attachment: 20,
      limit: 50,
      reinstatements: 1,
      premium: 8,
    };

    const occRes = perilElsFor(baseLayer, 'WS', [SAMPLE_FITTED_MODEL], [SAMPLE_CAT_ROW]);
    expect(occRes.adj).toBe(4.5);
    expect(occRes.burn).not.toBeNull();
    expect(occRes.pareto).not.toBeNull();

    for (const nodeType of ['ILW_OPTION', 'QUOTA_SHARE', 'AGG_QUOTA_SHARE', 'SURPLUS_SHARE'] as const) {
      const res = perilElsFor(
        { ...baseLayer, nodeType },
        'WS',
        [SAMPLE_FITTED_MODEL],
        [SAMPLE_CAT_ROW],
      );
      expect(res.adj).toBe(4.5);
      expect(res.unadj).toBe(4.0);
      expect(res.burn).toBeNull();
      expect(res.pareto).toBeNull();
      expect(res.paretoModel).toBeNull();
    }

    const zeroLimRes = perilElsFor(
      { ...baseLayer, limit: 0 },
      'WS',
      [SAMPLE_FITTED_MODEL],
      [SAMPLE_CAT_ROW],
    );
    expect(zeroLimRes.burn).toBeNull();
    expect(zeroLimRes.pareto).toBeNull();
  });

  it('C-10.3: unified largest-remainder rounding across primary + extraModels sums to 100%', () => {
    const layer: BlendLayerInput = {
      layerId: 'l1',
      code: 'L1',
      label: 'Layer 1',
      nodeType: 'OCC_XL',
      attachment: 20,
      limit: 50,
      reinstatements: 1,
      premium: 8,
    };
    const saved: SavedLayerPerilFit[] = [
      {
        layerId: 'l1',
        peril: 'WS',
        primaryVendor: 'RMS',
        unadjustedWeight: 0,
        catModelWeight: 1 / 3,
        histBurnWeight: 1 / 3,
        paretoWeight: 0,
        extraModels: [
          {
            vendor: 'AIR',
            unadjustedEl100M: 4.0,
            catModelEl100M: 4.2,
            unadjustedWeight: 0,
            catModelWeight: 1 / 3,
          },
        ],
      },
    ];
    const primary = weightsFromSaved([layer], ['WS'], saved, 'RMS')['l1::WS'];
    const extras = extraWeightsFromSaved([layer], ['WS'], saved, 'RMS')['l1::WS'];
    const total =
      primary.unadj +
      primary.adj +
      primary.burn +
      primary.pareto +
      (extras?.AIR?.unadj ?? 0) +
      (extras?.AIR?.adj ?? 0);
    expect(total).toBe(100);
    expect(percentsFromFractions([1 / 3, 1 / 3, 1 / 3])).toEqual([34, 33, 33]);
  });

  it('Rule 1 (C-05): explicit 0% signed line stays 0% while null signed line falls back to estimated/written', () => {
    const explicitZero = layerShare(
      {
        status: 'QUOTED',
        signedLine: 0,
        contractSignedLine: 0,
        contractSignedLineSet: true,
        estimatedSignedLine: 0.25,
        writtenLine: 0.4,
      },
      {
        nodeId: 'l1',
        nodeType: 'OCC_XL',
        params: { occLimit: 50, depositPremium: 5, placedShare: 0, writtenLine: 0.4 },
      },
    );
    expect(explicitZero.share).toBe(0);
    expect(explicitZero.basis).toBe('SIGNED');

    const nullSigned = layerShare(
      {
        status: 'QUOTED',
        signedLine: null,
        contractSignedLine: null,
        contractSignedLineSet: false,
        estimatedSignedLine: 0.25,
        writtenLine: 0.4,
      },
      {
        nodeId: 'l1',
        nodeType: 'OCC_XL',
        params: { occLimit: 50, depositPremium: 5, placedShare: null, writtenLine: 0.4 },
      },
    );
    expect(nullSigned.share).toBe(0.25);
    expect(nullSigned.basis).toBe('ESTIMATED_SIGNED');

    const nullSignedNoEst = layerShare(
      {
        status: 'QUOTED',
        signedLine: null,
        contractSignedLine: null,
        contractSignedLineSet: false,
        estimatedSignedLine: null,
        writtenLine: 0.4,
      },
      {
        nodeId: 'l1',
        nodeType: 'OCC_XL',
        params: { occLimit: 50, depositPremium: 5, placedShare: null, writtenLine: 0.4 },
      },
    );
    expect(nullSignedNoEst.share).toBe(0.4);
    expect(nullSignedNoEst.basis).toBe('WRITTEN');
  });

  it('Rule 1 partly-signed deal: unsigned layer with placedShare: null does not inherit another layer signed line', () => {
    const deal = {
      status: 'QUOTED',
      signedLine: 0.2,
      contractSignedLine: 0.2,
      contractSignedLineSet: true,
      estimatedSignedLine: 0.15,
      writtenLine: 0.5,
      graph: {
        nodes: [
          {
            nodeId: 'l1',
            nodeType: 'OCC_XL',
            params: { occLimit: 20, depositPremium: 2, placedShare: 0.2, writtenLine: 0.5 },
          },
          {
            nodeId: 'l2',
            nodeType: 'OCC_XL',
            params: { occLimit: 20, depositPremium: 2, placedShare: null, writtenLine: 0.3 },
          },
        ],
      },
    };
    const l2 = layerShare(deal, deal.graph.nodes[1]);
    expect(l2.share).toBe(0.15);
    expect(l2.basis).toBe('ESTIMATED_SIGNED');

    const total = programmeOurAmount(deal);
    expect(total.ourLimit).toBeCloseTo(20 * 0.2 + 20 * 0.15, 6);
  });

  it('Tier 4: fmtMoneyM and fmtMoneyB suppress negative zero (-$0.00m / -$0.00B)', () => {
    expect(fmtMoneyM(-0.0001)).toBe('$0.00m');
    expect(fmtMoneyM(-0.0001, 2, { signed: true })).toBe('$0.00m');
    expect(fmtMoneyM(-0.0001, 2, { currency: 'EUR' })).toBe('EUR 0.00m');
    expect(fmtMoneyB(-0.0001)).toBe('$0.00B');
    expect(fmtMoneyM(-0.05)).toBe('-$0.05m');
  });
});
