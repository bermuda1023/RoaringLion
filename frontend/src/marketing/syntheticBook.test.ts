import { describe, expect, it } from 'vitest';
import {
  ADJUSTED_LOADS,
  DEFAULT_ATTACHMENT,
  DEFAULT_LIMIT,
  PERILS,
  expectedLayerLoss,
  layerPayment,
  layerReadout,
  quoteLayer,
  severityFactor,
  storyHedgeRecovery,
} from './syntheticBook';

function simpsonLayer(scale: number, shape: number, attachment: number, limit: number): number {
  const steps = 4000;
  const low = attachment;
  const high = attachment + limit;
  const survival = (x: number) => Math.pow(scale / (scale + x), shape);
  const width = (high - low) / steps;
  let acc = survival(low) + survival(high);
  for (let i = 1; i < steps; i += 1) {
    acc += (i % 2 === 0 ? 2 : 4) * survival(low + i * width);
  }
  return (acc * width) / 3;
}

describe('syntheticBook', () => {
  const wind = PERILS[0];

  it('uses the contract severity factor of growth, insurance-to-value, and loss adjustment', () => {
    expect(severityFactor('UNADJUSTED')).toBe(1);
    expect(severityFactor('ADJUSTED')).toBeCloseTo(
      ADJUSTED_LOADS.growth * ADJUSTED_LOADS.itv * ADJUSTED_LOADS.lae,
      10,
    );
  });

  it('matches a numerical integral and the unlimited mean', () => {
    const closed = expectedLayerLoss(wind, 25, 180, 1);
    expect(closed).toBeCloseTo(simpsonLayer(wind.scale, wind.shape, 25, 180), 2);
    const nearlyUnlimited = expectedLayerLoss(wind, 0, 1e12, 1);
    expect(nearlyUnlimited).toBeCloseTo(wind.scale / (wind.shape - 1), 2);
  });

  it('keeps layer payments inside the window and moves with the terms', () => {
    expect(layerPayment(10, 40, 160)).toBe(0);
    expect(layerPayment(500, 40, 160)).toBe(160);
    const base = expectedLayerLoss(wind, DEFAULT_ATTACHMENT, DEFAULT_LIMIT, 1);
    const wider = expectedLayerLoss(wind, DEFAULT_ATTACHMENT, DEFAULT_LIMIT + 40, 1);
    const higher = expectedLayerLoss(wind, DEFAULT_ATTACHMENT + 30, DEFAULT_LIMIT, 1);
    expect(wider).toBeGreaterThan(base);
    expect(higher).toBeLessThan(base);
    expect(base).toBeGreaterThan(0);
    expect(base).toBeLessThanOrEqual(DEFAULT_LIMIT);
  });

  it('changes the readout across perils without an em dash', () => {
    const windQuote = quoteLayer(wind, DEFAULT_ATTACHMENT, DEFAULT_LIMIT, 'UNADJUSTED');
    const quake = quoteLayer(PERILS[1], DEFAULT_ATTACHMENT, DEFAULT_LIMIT, 'UNADJUSTED');
    const adjusted = quoteLayer(wind, DEFAULT_ATTACHMENT, DEFAULT_LIMIT, 'ADJUSTED');
    expect(adjusted.expectedLoss).toBeGreaterThan(windQuote.expectedLoss);
    expect(windQuote.lossOnLine).toBeCloseTo(windQuote.expectedLoss / DEFAULT_LIMIT, 10);
    expect(layerReadout(windQuote)).toContain('loss on line');
    expect(layerReadout(windQuote)).not.toContain('rate on line');
    expect(layerReadout(windQuote)).not.toBe(layerReadout(quake));
    expect(layerReadout(windQuote)).not.toMatch(/[—–]/);
    expect(storyHedgeRecovery(70)).toBe(0);
    expect(storyHedgeRecovery(130)).toBeCloseTo(35, 5);
    expect(storyHedgeRecovery(250)).toBe(90);
  });
});
