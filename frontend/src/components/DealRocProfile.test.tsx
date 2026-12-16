// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PortfolioRoc, RocReading } from '../types/dealAnalytics';
import { chartTheme } from './chartTheme';
import { DealRocProfile } from './DealRocProfile';

const echartsMock = vi.hoisted(() => ({
  setOption: vi.fn(),
}));

vi.mock('echarts', () => ({
  init: () => ({
    setOption: echartsMock.setOption,
    resize: vi.fn(),
    dispose: vi.fn(),
  }),
}));

function reading(returnPeriod: number, overrides: Partial<RocReading> = {}): RocReading {
  return {
    returnPeriod,
    withoutCapital: 100,
    withCapital: 120,
    deltaCapital: 20,
    withoutRocPct: 10,
    withRocPct: 10,
    deltaBps: 0,
    marginalRocPct: 10,
    capitalReducing: false,
    ...overrides,
  };
}

function profile(collateral = true): PortfolioRoc {
  const tvar = [
    reading(10, { withoutRocPct: 8, withRocPct: 9, deltaBps: 100, withoutCapital: 125, withCapital: 133.3333, deltaCapital: 8.3333 }),
    reading(200, {
      withoutCapital: 100,
      withCapital: 80,
      deltaCapital: -20,
      withoutRocPct: 10,
      withRocPct: 15,
      deltaBps: 500,
      marginalRocPct: null,
      capitalReducing: true,
    }),
    reading(250),
    reading(1000, { withoutRocPct: 4, withRocPct: 4.2, deltaBps: 20 }),
  ];
  const varPoints = tvar.map((point) => reading(point.returnPeriod, {
    withoutCapital: 50,
    withCapital: 40,
    deltaCapital: -10,
    withoutRocPct: 20,
    withRocPct: 30,
    deltaBps: 1000,
    marginalRocPct: null,
    capitalReducing: true,
  }));
  const economic = tvar.map((point) => reading(point.returnPeriod, {
    withoutCapital: point.withoutCapital == null ? null : point.withoutCapital - 10,
    withCapital: point.withCapital == null ? null : point.withCapital - 12,
    deltaCapital: (point.withCapital ?? 0) - (point.withoutCapital ?? 0),
  }));
  return {
    withoutExpectedProfit: 10,
    withExpectedProfit: 12,
    deltaExpectedProfit: 2,
    withoutCollateral: collateral ? 200 : null,
    withCollateral: collateral ? 220 : null,
    collateralAvailable: collateral,
    series: [
      { basis: 'TVAR', tail: 'AEP', points: tvar },
      { basis: 'TVAR', tail: 'OEP', points: tvar.map((point) => ({ ...point, withoutRocPct: 6, withRocPct: 7, deltaBps: 100 })) },
      { basis: 'VAR', tail: 'AEP', points: varPoints },
      { basis: 'VAR', tail: 'OEP', points: varPoints },
      { basis: 'ECONOMIC', tail: 'AEP', points: economic },
      { basis: 'ECONOMIC', tail: 'OEP', points: economic },
      ...(collateral
        ? [{
          basis: 'COLLATERAL' as const,
          tail: 'BOOK' as const,
          points: tvar.map((point) => reading(point.returnPeriod, {
            withoutCapital: 200,
            withCapital: 220,
            deltaCapital: 20,
            withoutRocPct: 5,
            withRocPct: 5.4545,
            deltaBps: 45.45,
            marginalRocPct: 10,
            capitalReducing: false,
          })),
        }]
        : []),
    ],
  };
}

type DrawnSeries = { name?: string; data?: (number | null)[]; lineStyle?: { type?: string; color?: string } };
type DrawnChart = { series?: DrawnSeries[]; tooltip?: { formatter?: (params: unknown) => string } };

function lastChart(): DrawnChart {
  const calls = echartsMock.setOption.mock.calls;
  return calls[calls.length - 1][0] as DrawnChart;
}

describe('Portfolio return on capital', () => {
  afterEach(() => cleanup());

  it('plots with as a solid line and without as a dashed line, and defaults the benchmark to 1-in-250', () => {
    echartsMock.setOption.mockClear();
    render(<DealRocProfile profile={profile()} tail="AEP" currency="USD" />);

    expect(screen.getByTestId('deal-roc-chart').getAttribute('data-with-line')).toBe('solid');
    expect(screen.getByTestId('deal-roc-chart').getAttribute('data-without-line')).toBe('dashed');
    const drawn = lastChart();
    expect(drawn.series?.map((series) => series.name)).toEqual(['With Deal', 'Without Deal']);
    expect(drawn.series?.map((series) => series.lineStyle?.type)).toEqual(['solid', 'dashed']);
    expect(drawn.series?.[0]?.lineStyle?.color).toBe(chartTheme.brass);
    expect(drawn.series?.[1]?.lineStyle?.color).toBe(chartTheme.blue);
    expect(drawn.series?.[0]?.data).toEqual([9, 15, 10, 4.2]);

    expect((screen.getByLabelText('Benchmark return period') as HTMLSelectElement).value).toBe('250');
    expect(screen.getByTestId('deal-roc-without').textContent).toBe('10.00%');
    expect(screen.getByTestId('deal-roc-with').textContent).toBe('10.00%');
    expect(screen.getByTestId('deal-roc-delta').textContent).toBe('0.0 bps');
    expect(screen.getByTestId('deal-roc-marginal').textContent).toBe('10.00%');
    expect(screen.getByRole('columnheader', { name: 'Return Period' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'AEP (Without Deal)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'AEP (With Deal)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'TVaR (Without Deal)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'TVaR (With Deal)' })).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'Capital (Without Deal)' })).toBeNull();
    expect(screen.queryByRole('columnheader', { name: 'Delta (bps)' })).toBeNull();
    expect(screen.getByRole('columnheader', { name: 'RoC (Without Deal)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'RoC (With Deal)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'Marginal RoC' })).toBeTruthy();
    expect(screen.getByTestId('deal-roc-row-200').textContent).toContain('Capital-reducing');
    expect(screen.getByTestId('deal-roc-row-200').textContent).toContain('1-in-200');
    expect(screen.getByTestId('deal-roc-row-250').textContent).toContain('1-in-250');

    const tooltip = drawn.tooltip?.formatter?.([{ dataIndex: 1 }]);
    expect(tooltip).toContain('RoC (Without Deal)');
    expect(tooltip).toContain('RoC (With Deal)');
    expect(tooltip).toContain('Delta (bps)');
    expect(tooltip).toContain('Expected profit');
    expect(tooltip).toContain('Capital');
    expect(tooltip).toContain('Marginal RoC');
    expect(tooltip).toContain('Capital-reducing');
    expect(tooltip).toContain('1-in-200');

    fireEvent.change(screen.getByLabelText('Capital basis'), { target: { value: 'VAR' } });
    expect(screen.getByTestId('deal-roc-without').textContent).toBe('20.00%');
    expect(screen.getByTestId('deal-roc-marginal').textContent).toBe('Capital-reducing');
    expect(lastChart().series?.[0]?.data).toEqual([30, 30, 30, 30]);

    fireEvent.change(screen.getByLabelText('Capital basis'), { target: { value: 'ECONOMIC' } });
    expect(screen.getByTestId('deal-roc-profile').textContent).toContain('Economic Capital');
    expect(screen.getByRole('columnheader', { name: 'Capital (Without Deal)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'Capital (With Deal)' })).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'Delta (bps)' })).toBeNull();

    fireEvent.change(screen.getByLabelText('Capital basis'), { target: { value: 'COLLATERAL' } });
    expect(screen.getByText('Collateral does not change with the return period.')).toBeTruthy();
    expect(screen.getByTestId('deal-roc-without').textContent).toBe('5.00%');

    fireEvent.change(screen.getByLabelText('Benchmark return period'), { target: { value: '200' } });
    fireEvent.change(screen.getByLabelText('Capital basis'), { target: { value: 'TVAR' } });
    expect(screen.getByTestId('deal-roc-marginal').textContent).toBe('Capital-reducing');
    expect(screen.getByTestId('deal-roc-delta').textContent).toBe('+500.0 bps');
  });

  it('hides collateral when the book has no stored limit', () => {
    render(<DealRocProfile profile={profile(false)} tail="OEP" currency="USD" />);
    expect(screen.queryByRole('option', { name: 'Collateral / Limit' })).toBeNull();
    expect((screen.getByLabelText('Benchmark return period') as HTMLSelectElement).value).toBe('250');
    expect(screen.getByTestId('deal-roc-without').textContent).toBe('6.00%');
  });

  it('sorts the comparison table from the column head', () => {
    render(<DealRocProfile profile={profile()} tail="AEP" currency="USD" />);
    const withHeader = screen.getByRole('columnheader', { name: 'RoC (With Deal)' });
    const sortButton = withHeader.querySelector('button');
    expect(sortButton).toBeTruthy();
    fireEvent.click(sortButton!);
    const rows = screen.getAllByTestId(/deal-roc-row-/);
    expect(rows[0].getAttribute('data-testid')).toBe('deal-roc-row-1000');
    expect(rows[rows.length - 1].getAttribute('data-testid')).toBe('deal-roc-row-200');
  });
});
