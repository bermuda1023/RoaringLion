import { describe, expect, it } from 'vitest';
import { programmeOurAmount } from './ourShare';

describe('programmeOurAmount', () => {
  it('sums placed shares on a bound programme and keeps a real zero', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 0.5,
      writtenLine: 1,
      limit: 30,
      depositPremium: 4,
      graph: {
        nodes: [
          { nodeType: 'OCC_XL', params: { occLimit: 10, depositPremium: 1, placedShare: 0.25 } },
          { nodeType: 'OCC_XL', params: { occLimit: 20, depositPremium: 3, placedShare: 0 } },
        ],
      },
    });
    expect(total.ourLimit).toBe(2.5);
    expect(total.ourPremium).toBe(0.25);
    expect(total.share).toBeNull();
  });

  it('uses the estimated signed line when a quoted deal has one', () => {
    const total = programmeOurAmount({
      status: 'QUOTED',
      signedLine: 0,
      estimatedSignedLine: 0.1,
      writtenLine: 0.4,
      graph: { nodes: [{ nodeType: 'OCC_XL', params: { occLimit: 50, depositPremium: 8, placedShare: 0 } }] },
    });
    expect(total.basis).toBe('ESTIMATED_SIGNED');
    expect(total.ourLimit).toBe(5);
    expect(total.ourPremium).toBe(0.8);
  });

  it('uses a positive signed line before the written line', () => {
    const total = programmeOurAmount({
      status: 'QUOTED',
      signedLine: 0.2,
      writtenLine: 1,
      graph: { nodes: [{ nodeType: 'AGG_XL', params: { aggLimit: 40, depositPremium: 6 } }] },
    });
    expect(total.ourLimit).toBe(8);
    expect(total.ourPremium).toBe(1.2);
  });

  it('does not invent a 100% share when no line is stored', () => {
    const total = programmeOurAmount({
      status: 'SUBMISSION',
      signedLine: null,
      estimatedSignedLine: null,
      writtenLine: null,
      limit: 25,
      depositPremium: 4,
      graph: { nodes: [{ nodeType: 'OCC_XL', params: { occLimit: 25 } }] },
    });
    expect(total.ourLimit).toBeNull();
    expect(total.ourPremium).toBeNull();
  });

  it('derives a surplus share 100% limit from lines times retention', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 0.25,
      graph: {
        nodes: [{ nodeType: 'SURPLUS_SHARE', params: { retentionLine: 25, numLines: 4, depositPremium: 3, placedShare: 0.25 } }],
      },
    });
    expect(total.limit100).toBe(100);
    expect(total.ourLimit).toBe(25);
    expect(total.ourPremium).toBe(0.75);
  });

  it('keeps an explicit surplus limit ahead of lines times retention', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 1,
      graph: { nodes: [{ nodeType: 'SURPLUS_SHARE', params: { occLimit: 40, retentionLine: 25, numLines: 4 } }] },
    });
    expect(total.limit100).toBe(40);
    expect(total.ourLimit).toBe(40);
  });

  it('scales a programme that has no layers', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 0.25,
      limit: 20,
      depositPremium: 2,
      graph: { nodes: [] },
    });
    expect(total.ourLimit).toBe(5);
    expect(total.ourPremium).toBe(0.5);
  });
});
