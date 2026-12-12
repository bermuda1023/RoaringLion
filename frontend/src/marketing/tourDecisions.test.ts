import { describe, expect, it } from 'vitest';
import {
  BOOK_INPUTS,
  bookResult,
  evaluateLine,
  grossTail,
  netTail,
  optimizerDecision,
  peakLine,
  portfolioCurve,
  portfolioDecision,
  returnOnTail,
  round1,
} from './tourDecisions';

describe('tour decisions', () => {
  it('derives hedge profit, tail, and return from the same inputs', () => {
    const book = bookResult();
    expect(book.gross.profit).toBeCloseTo(BOOK_INPUTS.inwardsPremium - BOOK_INPUTS.expectedLoss, 8);
    expect(book.gross.profit).toBeCloseTo(51.1, 8);
    expect(book.net.profit).toBeCloseTo(book.gross.profit - BOOK_INPUTS.hedgePremium, 8);
    expect(book.net.profit).toBeCloseTo(42.8, 8);
    expect(book.gross.tvar250).toBe(171);
    expect(book.net.tvar250).toBe(140);
    expect(book.profitChange).toBeCloseTo(-8.3, 8);
    expect(book.tailChange).toBe(-31);
    expect(book.gross.returnOnTail).toBeCloseTo(51.1 / 171, 8);
    expect(book.net.returnOnTail).toBeCloseTo(42.8 / 140, 8);
    expect(round1(book.gross.returnOnTail * 100)).toBe(29.9);
    expect(round1(book.net.returnOnTail * 100)).toBe(30.6);
    expect(book.returnLiftPoints).toBeCloseTo(0.7, 8);
    expect(portfolioDecision()).toContain('29.9 percent to 30.6 percent');
    expect(portfolioDecision()).toContain('0.7 points');
    expect(portfolioDecision()).not.toMatch(/34\.8|36\.4/);
  });

  it('uses the same 1-in-250 tail on the exceedance curve', () => {
    const book = bookResult();
    const at250 = portfolioCurve().find((point) => point.returnPeriod === 250);
    expect(grossTail(250)).toBe(book.gross.tvar250);
    expect(netTail(250)).toBe(book.net.tvar250);
    expect(at250?.aepTvarB).toBe(book.gross.tvar250);
    expect(at250?.aepTvarA).toBe(book.net.tvar250);
    expect(at250?.deltaAepTvar).toBe(book.tailChange);
    for (const point of portfolioCurve()) {
      expect(point.aepTvarB).toBeGreaterThan(0);
      expect(point.aepTvarA).toBeLessThanOrEqual(point.aepTvarB);
      if (point.returnPeriod >= 100) expect(point.aepTvarB - point.aepTvarA).toBe(BOOK_INPUTS.tailCap);
    }
  });

  it('derives optimizer peaks and keeps every ratio equal to its inputs', () => {
    for (const line of [20, 45, 61, 100]) {
      const point = evaluateLine(line);
      expect(point.perTail).toBeCloseTo(returnOnTail(point.profit, point.tail), 10);
      expect(point.collateralReturn).toBeCloseTo(point.profit / point.collateral, 10);
      expect(point.profit).toBeCloseTo(point.premium - point.expectedLoss - 1.2, 8);
    }
    expect(peakLine('profit').line).toBe(100);
    expect(peakLine('tail').line).toBe(45);
    expect(peakLine('collateral').line).toBe(61);
    expect(new Set([peakLine('profit').line, peakLine('tail').line, peakLine('collateral').line]).size).toBe(3);
    expect(optimizerDecision('tail')).toContain('Recommend 45 percent');
    expect(optimizerDecision('profit')).toContain('signed line stays 100 percent');
    expect(optimizerDecision('tail')).toContain('signed line stays 100 percent');
  });
});
