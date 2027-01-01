import { describe, expect, it } from 'vitest';
import { layerShare, shareOfLosses } from './ourShare';

/** signed (null = TBD, 0 = explicit 0%), estimated, written -> the line in use before a deal is bound. */
const ORDER: [number | null, number | null, number, number, string][] = [
  [0.3, 0.2, 0.5, 0.3, 'SIGNED'],
  [0.3, null, 0.5, 0.3, 'SIGNED'],
  [0, 0.2, 0.5, 0, 'SIGNED'],
  [0, null, 0.5, 0, 'SIGNED'],
  [null, 0.2, 0.5, 0.2, 'ESTIMATED_SIGNED'],
  [null, 0, 0.5, 0, 'ESTIMATED_SIGNED'],
  [null, null, 0.5, 0.5, 'WRITTEN'],
];

describe('signed line, else estimated, else written (0% = 0%, null = TBD)', () => {
  it.each(ORDER)('signed %s, estimated %s, written %s', (signed, estimated, written, line, basis) => {
    const lines = { placedShare: signed, estimatedSignedLine: estimated, writtenLine: written };
    const onDeal = {
      signedLine: signed ?? 0,
      contractSignedLineSet: signed !== null,
      estimatedSignedLine: estimated,
      writtenLine: written,
    };
    for (const [deal, params] of [[{ signedLine: 0, contractSignedLineSet: false, writtenLine: 0.9 }, lines], [onDeal, {}]] as const) {
      const node = { nodeType: 'OCC_XL', params };
      expect(layerShare({ status: 'QUOTED', ...deal }, node)).toMatchObject({ share: line, basis });
      expect(layerShare({ status: 'BOUND', ...deal }, node)).toMatchObject({ share: signed ?? 0, basis: 'SIGNED' });
      expect(shareOfLosses({ status: 'QUOTED', ...deal }, node)).toBe(line || 1);
    }
  });

  it('uses the estimate, then its own written line, for an unsigned (null) layer of a partly signed deal', () => {
    const deal = { status: 'QUOTED', signedLine: 0.25, estimatedSignedLine: 0.2, writtenLine: 0.5 };
    const layer = (params: object) => ({ nodeType: 'OCC_XL', params: { placedShare: null, writtenLine: 0.5, ...params } });
    expect(layerShare(deal, layer({}))).toMatchObject({ share: 0.2, basis: 'ESTIMATED_SIGNED' });
    const noEstimate = { ...deal, estimatedSignedLine: null };
    expect(layerShare(noEstimate, layer({}))).toMatchObject({ share: 0.5, basis: 'WRITTEN' });
    expect(layerShare(noEstimate, layer({ writtenLine: null }))).toMatchObject({ share: 0, basis: 'SIGNED' });
    expect(layerShare(deal, layer({ estimatedSignedLine: 0.15 }))).toMatchObject({ share: 0.15, basis: 'ESTIMATED_SIGNED' });
    // Explicit 0% signed line on the layer stays 0% signed (does not fall back).
    expect(layerShare(deal, layer({ placedShare: 0 }))).toMatchObject({ share: 0, basis: 'SIGNED' });
  });
});
