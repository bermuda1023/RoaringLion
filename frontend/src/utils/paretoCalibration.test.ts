import { describe, expect, it } from 'vitest';
import type { GraphSpec } from '../types/contracts';
import type { FittedPerilModel } from './paretoMath';
import { evalPerilModelOnLayer } from './paretoMath';
import {
  buildCalibrateUpliftBody,
  layerElCalibrationTargets,
  mimicParetoDefaults,
  structureRegionPerilKeys,
} from './paretoCalibration';

function graph(
  nodes: Array<{ nodeId: string; nodeType: string; params?: Record<string, unknown> }>,
  edges: Array<{ source: string; target: string }>,
): GraphSpec {
  return {
    graphId: 'g',
    name: 'g',
    version: 1,
    currency: 'USD',
    contentHash: '',
    nodes: nodes.map((node) => ({
      position: { x: 0, y: 0 },
      params: {},
      label: node.nodeId,
      ...node,
    })),
    edges: edges.map((edge, index) => ({ edgeId: `e${index}`, sign: 1, weight: 1, ...edge })),
  };
}

const model: FittedPerilModel = {
  peril: 'WS',
  modelFamily: 'PARETO',
  thresholdM: 30,
  tailCapM: null,
  annualFrequencyLambda: 0.2,
  alpha: 1.2,
  xi: null,
  sigma: null,
  mu: null,
  numYears: 10,
  trendedEvents: [{ year: 2021, lossM: 80 }],
  catWeightPct: 100,
  burnWeightPct: 0,
  paretoWeightPct: 0,
};

const gulfstar = graph(
  [
    { nodeId: 'src', nodeType: 'LOSS_SOURCE' },
    { nodeId: 'flt', nodeType: 'REGION_PERIL_FILTER', params: { regionPerils: ['US-TX-WS', 'US-SE-WS'] } },
    {
      nodeId: 'lyr',
      nodeType: 'OCC_XL',
      params: { occAttachment: 35, occLimit: 20, reinstatements: 2 },
    },
  ],
  [
    { source: 'src', target: 'flt' },
    { source: 'flt', target: 'lyr' },
  ],
);

describe('Mimic Pareto calibration', () => {
  it('defaults the pull to 100% and layer expected loss', () => {
    expect(mimicParetoDefaults()).toEqual({
      mimicMode: 'PARETO',
      blendWeightPct: 100,
      calibrationMode: 'LAYER_EL',
    });
  });

  it('sends the structure filter and layer targets, and omits keys when the filter is open', () => {
    expect(structureRegionPerilKeys(gulfstar)).toEqual(['US-SE-WS', 'US-TX-WS']);
    const open = graph(
      [
        { nodeId: 'src', nodeType: 'LOSS_SOURCE' },
        { nodeId: 'flt', nodeType: 'REGION_PERIL_FILTER', params: {} },
        { nodeId: 'lyr', nodeType: 'OCC_XL', params: { occAttachment: 35, occLimit: 20, reinstatements: 1 } },
      ],
      [
        { source: 'src', target: 'flt' },
        { source: 'flt', target: 'lyr' },
      ],
    );
    expect(structureRegionPerilKeys(open)).toBeNull();

    const defaults = mimicParetoDefaults();
    const body = buildCalibrateUpliftBody({
      programmeId: 'prog-syn-002',
      peril: 'WS',
      graph: gulfstar,
      mimicMode: defaults.mimicMode,
      blendWeightPct: defaults.blendWeightPct,
      calibrationMode: defaults.calibrationMode,
      model,
      targetRpCurve: [{ returnPeriod: 10, targetLoss: 80 }],
      apply: true,
      reset: false,
    });
    expect(body.blendWeightPct).toBe(100);
    expect(body.calibrationMode).toBe('LAYER_EL');
    expect(body.calibrationSource).toBe('PARETO');
    expect(body.regionPerilKeys).toEqual(['US-SE-WS', 'US-TX-WS']);
    expect(body.annualFrequencyLambda).toBe(0.2);
    expect(body.thresholdM).toBe(30);
    const layers = body.layers as Array<{ attachment: number; limit: number; targetEl: number; reinstatements: number | null }>;
    expect(layers).toHaveLength(1);
    expect(layers[0].attachment).toBe(35);
    expect(layers[0].limit).toBe(20);
    expect(layers[0].reinstatements).toBe(2);
    expect(layers[0].targetEl).toBe(evalPerilModelOnLayer(model, 35, 20, 2).paretoEl100);
    expect(layerElCalibrationTargets(gulfstar, model)[0].targetEl).toBe(layers[0].targetEl);

    const unscoped = buildCalibrateUpliftBody({
      programmeId: 'prog-syn-002',
      peril: 'WS',
      graph: open,
      mimicMode: 'PARETO',
      blendWeightPct: 50,
      calibrationMode: 'OEP',
      model,
      targetRpCurve: [],
      apply: false,
      reset: false,
    });
    expect(unscoped.regionPerilKeys).toBeUndefined();
    expect(unscoped.calibrationMode).toBe('OEP');
    expect(unscoped.blendWeightPct).toBe(50);
    expect(unscoped.layers).toBeUndefined();
  });
});
