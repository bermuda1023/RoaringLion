// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { WindMapLegend } from './WindMapLegend';

afterEach(() => {
  cleanup();
});

describe('WindMapLegend difference labels', () => {
  it.each([
    ['diff-gfs', 'Obs vs GFS (Δ kt)', 'GFS more', 'Obs more'],
    ['diff-ecmwf', 'Obs vs ECMWF (Δ kt)', 'ECMWF more', 'Obs more'],
    ['diff-ec-gfs', 'ECMWF vs GFS (Δ kt)', 'GFS more', 'ECMWF more'],
  ] as const)('keeps %s labels separated', (mode, title, left, right) => {
    render(<WindMapLegend mode={mode} />);
    expect(screen.getByText(title)).toBeTruthy();
    const row = screen.getByTestId('ee-wind-diff-legend-labels');
    const spans = Array.from(row.querySelectorAll('span'));
    expect(spans).toHaveLength(3);
    expect(spans[0].textContent).toBe(`− ${left}`);
    expect(spans[1].textContent).toBe('even');
    expect(spans[2].textContent).toBe(`${right} +`);
    expect(spans[0].style.whiteSpace).toBe('nowrap');
    expect(spans[1].style.whiteSpace).toBe('nowrap');
    expect(spans[2].style.whiteSpace).toBe('nowrap');
    expect(row.style.display).toBe('grid');
    expect(row.style.columnGap).toBe('10px');
  });
});
