// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { TechnicalPriceNotice, technicalAdequacyColor } from './TechnicalPriceNotice';

afterEach(() => {
  cleanup();
});

describe('technical price when settings are unset', () => {
  it('does not paint a high adequacy green and says the price is incomplete', () => {
    expect(technicalAdequacyColor(200, true)).toBe('var(--text-muted)');
    expect(technicalAdequacyColor(200, false)).toBe('var(--positive)');
    expect(technicalAdequacyColor(80, false)).toBe('var(--warning)');
    render(
      <TechnicalPriceNotice
        unset
        note="Target return, fronting and tax, operating expense, and margin are not set. This is not a full technical price."
        assumptions={{
          targetReturnOnCapital: 0,
          brokeragePct: 0.1,
          frontingAndTaxPct: 0,
          operatingExpensePct: 0,
          marginPct: 0,
          brokerageSource: 'deal',
          saved: false,
        }}
        components={{ expectedLoss: 10, capitalCharge: 0, expensesAndMargin: 1.1111, lessExpectedRip: 0 }}
        money={(value) => value.toFixed(2)}
      />,
    );
    expect(screen.getByText(/not a full technical price/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Settings' })).toBeTruthy();
    expect(screen.getByText(/Capital charge 0.00/)).toBeTruthy();
    expect(screen.getByText(/from this deal/)).toBeTruthy();
  });
});
