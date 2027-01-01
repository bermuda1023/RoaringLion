import { describe, expect, it } from 'vitest';
import { fmtMoneyM } from './format';

describe('fmtMoneyM currency', () => {
  it('prints the currency of the amount', () => {
    expect(fmtMoneyM(15.2, 2)).toBe('$15.20m');
    expect(fmtMoneyM(15.2, 2, { currency: 'USD' })).toBe('$15.20m');
    expect(fmtMoneyM(-15.2, 2, { currency: 'GBP' })).toBe('-£15.20m');
    expect(fmtMoneyM(1343.28, 1, { signed: true, currency: 'JPY' })).toBe('+¥1,343.3m');
    expect(fmtMoneyM(2, 1, { currency: 'AUD' })).toBe('AUD 2.0m');
  });
});
