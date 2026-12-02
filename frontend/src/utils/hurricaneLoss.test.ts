import { describe, expect, it } from 'vitest';
import { DEFAULT_SSHWS, customCountyLoss, pcsCountyLoss, representativeBand, roundBandPercents } from './hurricaneLoss';

describe('hurricaneLoss (ExposureEclipse damage assumptions)', () => {
  it('prices each wind slice of a county with its own category ratio, not the peak', () => {
    const bands = [
      { category: -1, areaFraction: 0.5, maxWindKt: 0 },
      { category: 1, areaFraction: 0.3, maxWindKt: 80 },
      { category: 4, areaFraction: 0.2, maxWindKt: 120 },
    ];
    const loss = customCountyLoss(1000, bands, 1, DEFAULT_SSHWS);
    // 1000 * (0.3 * 1.4% + 0.2 * 14.2%) = 4.2 + 28.4
    expect(loss.mean).toBeCloseTo(32.6, 6);
    expect(loss.low).toBeLessThan(loss.mean);
    expect(loss.high).toBeGreaterThan(loss.mean);
    expect(customCountyLoss(1000, bands, 0.5, DEFAULT_SSHWS).mean).toBeCloseTo(16.3, 6);
    expect(customCountyLoss(1000, [{ category: -1, areaFraction: 1, maxWindKt: 0 }], 1, DEFAULT_SSHWS).mean).toBe(0);
  });

  it('applies the PCS holdout range and picks the dominant slice', () => {
    const b = pcsCountyLoss(20, 500, 0.5, { lowFactor: 0.596, highFactor: 1.862 });
    expect(b.mean).toBe(10);
    expect(b.low).toBeCloseTo(5.96, 6);
    expect(b.high).toBeCloseTo(18.62, 6);
    expect(
      representativeBand([
        { category: 4, areaFraction: 0.2, maxWindKt: 120 },
        { category: 2, areaFraction: 0.6, maxWindKt: 90 },
      ])?.category,
    ).toBe(2);
  });

  it('rounds wind-band percentages via largest remainder so they sum to 100%', () => {
    const bands = [
      { category: 1, areaFraction: 0.046, maxWindKt: 75 },
      { category: 2, areaFraction: 0.107, maxWindKt: 90 },
      { category: 3, areaFraction: 0.135, maxWindKt: 108 },
      { category: 4, areaFraction: 0.304, maxWindKt: 130 },
      { category: 5, areaFraction: 0.408, maxWindKt: 145 },
    ];
    const pcts = roundBandPercents(bands);
    expect(pcts.reduce((a, b) => a + b, 0)).toBe(100);
    expect(pcts).toEqual([5, 11, 13, 30, 41]);
  });
});
