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
});
