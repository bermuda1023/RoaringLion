import { describe, expect, it } from 'vitest';
import { applySourcePreset, blendReady, blendedEl100, weightTotal, weightsFromSaved } from './experienceBlend';
import type { BlendLayerInput, SavedLayerPerilFit } from './experienceBlend';

const layer: BlendLayerInput = {
  layerId: 'L1',
  code: 'A',
  label: 'Layer A',
  attachment: 10,
  limit: 10,
  reinstatements: null,
  premium: 2,
};

describe('experience blend weights', () => {
  it('defaults a layer with no saved mix to 100% adjusted cat model', () => {
    const weights = weightsFromSaved([layer], ['WS'], []);
    expect(weights['L1::WS']).toEqual({ unadj: 0, adj: 100, burn: 0, pareto: 0 });
    expect(blendReady(weights['L1::WS'])).toBe(true);
  });

  it('keeps a saved mix that does not total 100', () => {
    const saved: SavedLayerPerilFit[] = [
      { layerId: 'L1', peril: 'WS', unadjustedWeight: 0.6, catModelWeight: 0.6, histBurnWeight: 0, paretoWeight: 0 },
    ];
    const weights = weightsFromSaved([layer], ['WS'], saved);
    expect(weightTotal(weights['L1::WS'])).toBe(120);
    expect(blendReady(weights['L1::WS'])).toBe(false);
    expect(blendedEl100(weights['L1::WS'], { unadj: 1, adj: 2, burn: 3, pareto: 4 })).toBeNull();
  });

  it('sets one source and clears the other three', () => {
    expect(applySourcePreset('burn', 50)).toEqual({ unadj: 0, adj: 0, burn: 50, pareto: 0 });
    expect(applySourcePreset('adj', 100)).toEqual({ unadj: 0, adj: 100, burn: 0, pareto: 0 });
  });

  it('blends the four expected losses only at 100', () => {
    const els = { unadj: 4, adj: 2, burn: 1, pareto: 3 };
    const ready = { unadj: 25, adj: 25, burn: 25, pareto: 25 };
    expect(blendedEl100(ready, els)).toBe(2.5);
  });
});
