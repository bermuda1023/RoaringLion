import { describe, expect, it } from 'vitest';
import { layerPlacement, type RetroPackageLayer } from './RetroPackageSummary';

function layer(partial: Pick<RetroPackageLayer, 'attachmentM' | 'limitM' | 'exhaustM' | 'stackPosition'>): RetroPackageLayer {
  return {
    structure: 'OCCURRENCE',
    addedStep: partial.stackPosition,
    linePct: 100,
    lineLimitM: partial.limitM,
    lolPct: 5,
    rolPct: 10,
    premiumM: 1,
    expectedRecoveryM: 0.5,
    netCostM: 0.5,
    tvar250ReliefM: 1,
    attachProbabilityPct: 1,
    exhaustProbabilityPct: 0.1,
    ...partial,
  };
}

describe('layerPlacement', () => {
  it('names the cover that exhausts highest when several bands reach this attachment', () => {
    const layers = [
      layer({ stackPosition: 1, attachmentM: 1.6, limitM: 10, exhaustM: 11.6 }),
      layer({ stackPosition: 2, attachmentM: 5, limitM: 50, exhaustM: 55 }),
      layer({ stackPosition: 3, attachmentM: 20, limitM: 10, exhaustM: 30 }),
    ];
    expect(layerPlacement(layers, 2)).toContain('xs $5.0m');
    expect(layerPlacement(layers, 2)).toContain('A stack attaches at $55.0m');
  });

  it('ignores a cover this attachment has already passed', () => {
    const layers = [
      layer({ stackPosition: 1, attachmentM: 1.6, limitM: 50, exhaustM: 51.6 }),
      layer({ stackPosition: 2, attachmentM: 7.9, limitM: 10, exhaustM: 17.9 }),
      layer({ stackPosition: 3, attachmentM: 20, limitM: 10, exhaustM: 30 }),
    ];
    expect(layerPlacement(layers, 2)).toContain('xs $1.6m');
    expect(layerPlacement(layers, 2)).toContain('A stack attaches at $51.6m');
  });
});
