// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { OptimizerMethodology } from './OptimizerMethodology';

describe('OptimizerMethodology', () => {
  afterEach(() => cleanup());

  it('names HiGHS, the YELT, and the trust-collateral formula', () => {
    render(<OptimizerMethodology />);
    const text = screen.getByTestId('optimizer-methodology').textContent ?? '';
    expect(text).toMatch(/HiGHS/);
    expect(text).toMatch(/YELT/);
    expect(text).toMatch(/max\(0, limit − premium\) × line/);
    expect(text).toMatch(/within 0\.5% of the best portfolio found/);
  });

  it('explains why a minimum line or a non-overlapping tower takes longer', () => {
    render(<OptimizerMethodology />);
    const text = screen.getByTestId('optimizer-methodology').textContent ?? '';
    expect(text).toMatch(/Why the solve takes seconds or minutes/);
    expect(text).toMatch(/continuous dial from 0 to 100%/);
    expect(text).toMatch(/one linear programme, by dual simplex/);
    expect(text).toMatch(/branch-and-bound/);
    expect(text).toMatch(/sits near one core/);
    expect(text).toMatch(/Extra CPU cores and a GPU do not remove that search/);
    expect(text).toMatch(/40%, 30%, and 30%/);
    expect(text).toMatch(/out\/out\/out through in\/in\/in/);
    expect(text).toMatch(/one node at a time/);
    expect(screen.getByRole('img', { name: /two heaviest years, 50 and 30/ })).toBeTruthy();
  });
});
