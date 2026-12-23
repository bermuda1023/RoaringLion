// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { EpDeltaPoint, PortfolioEpPoint } from '../types/contracts';
import type { DealAnalyticsResponse, EpPack, HorizonMarginal, MarginalCase, ViewAnalytics } from '../types/dealAnalytics';
import { chartTheme } from './chartTheme';
import { DealAnalytics } from './DealAnalytics';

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

const getDealAnalytics = vi.fn();
const getProgramme = vi.fn();
const updateContract = vi.fn();

vi.mock('../api/client', () => ({
  api: {
    getDealAnalytics: (...args: unknown[]) => getDealAnalytics(...args),
    getProgramme: (...args: unknown[]) => getProgramme(...args),
    updateContract: (...args: unknown[]) => updateContract(...args),
  },
}));

function point(returnPeriod: number, scale: number): PortfolioEpPoint {
  return {
    returnPeriod,
    probability: 1 / returnPeriod,
    oep: returnPeriod + scale,
    oepTvar: returnPeriod + scale + 100,
    aep: returnPeriod + scale + 200,
    aepTvar: returnPeriod + scale + 300,
  };
}

function delta(returnPeriod: number, scale: number): EpDeltaPoint {
  return {
    returnPeriod,
    probability: 1 / returnPeriod,
    oepA: returnPeriod + scale,
    oepB: returnPeriod + scale + 1,
    deltaOep: -1,
    oepTvarA: returnPeriod + scale + 10,
    oepTvarB: returnPeriod + scale + 11,
    deltaOepTvar: -1,
    aepA: returnPeriod + scale + 20,
    aepB: returnPeriod + scale + 21,
    deltaAep: -1,
    aepTvarA: returnPeriod + scale + 30,
    aepTvarB: returnPeriod + scale + 31,
    deltaAepTvar: -1,
  };
}

function slice(label: string, dimension: 'REGION' | 'PERIL' | 'REGION_PERIL', scale: number, order: number[]) {
  return {
    key: label,
    label,
    dimension,
    aal: 1,
    sd: 1,
    maxOcc: 1,
    maxYear: 1,
    epPoints: order.map((rp) => point(rp, scale)),
  };
}

function pack(scale: number, order: number[]): EpPack {
  return {
    epCurve: order.map((rp) => point(rp, scale)),
    epByRegion: [slice('Florida', 'REGION', scale, order)],
    epByPeril: [slice('Wind', 'PERIL', scale, order)],
    epByRegionPeril: [slice('Florida Wind', 'REGION_PERIL', scale, order)],
    expectedLoss: 1,
    premium: 2,
    expectedRip: 0,
    expectedProfit: 3,
  };
}

function marginal(scale: number, order: number[]): MarginalCase {
  return {
    withoutProfit: 1,
    withProfit: 2,
    deltaProfit: 1,
    returnImproves: true,
    hedgePremium: 0.2,
    grossPremiumWith: 4,
    netPremiumWith: 3,
    epDeltas: order.map((rp) => delta(rp, scale)),
    withBook: pack(scale, order),
    withoutBook: pack(scale + 1, order),
    portfolioRoc: {
      withoutExpectedProfit: 1,
      withExpectedProfit: 2,
      deltaExpectedProfit: 1,
      withoutCollateral: null,
      withCollateral: null,
      collateralAvailable: false,
      series: [],
    },
  };
}

function horizonBook(scale: number, order: number[]): HorizonMarginal {
  const row = marginal(scale, order);
  return {
    outwardsCostFull: null,
    outwardsCostLine: null,
    addedElFull: 0,
    addedElLine: 0,
    accretiveFull: null,
    accretiveLine: null,
    covers: [],
    layers: [],
    grossFull: row,
    grossLine: row,
    netFull: row,
    netLine: row,
  };
}

function viewOf(scale: number, order: number[]): ViewAnalytics {
  return {
    programmeFull: pack(scale, order),
    programmeLine: pack(scale, order),
    nodes: [],
    current: horizonBook(scale, order),
    planned: horizonBook(scale, order),
  };
}

function analytics(): DealAnalyticsResponse {
  return {
    programmeId: 'prog-1',
    currency: 'USD',
    status: 'QUOTED',
    writtenLine: 1,
    signedLine: 0,
    estimatedSignedLine: null,
    lineBasis: 'WRITTEN',
    lineBasisLabel: 'Written line',
    solverBasis: 'AEP',
    solverNote: 'The solver optimizes the aggregate (AEP) tail.',
    limitations: [],
    views: {
      ADJUSTED: viewOf(1, [10, 25]),
      UNADJUSTED: viewOf(50, [25, 10]),
    },
  };
}

describe('Deal analytics exceedance charts', () => {
  beforeEach(() => {
    echartsMock.setOption.mockClear();
    getDealAnalytics.mockResolvedValue(analytics());
    getProgramme.mockResolvedValue({
      programmeId: 'prog-1',
      version: 1,
      simSetId: 'sim-rms',
      activeModelView: 'RMS',
      modelViews: [
        { vendor: 'RMS', nativeSimSetId: 'sim-rms', bookSimSetId: 'sim-rms-b100k', regionPerils: ['US-FL-WS'], sourceFormat: 'YELT' },
        { vendor: 'AIR', nativeSimSetId: 'sim-air', bookSimSetId: 'sim-air-b100k', regionPerils: ['US-FL-WS'], sourceFormat: 'YELT' },
      ],
    });
    updateContract.mockResolvedValue({});
  });

  it('follows the page dropdowns and leaves the basis on AEP exceedance', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DealAnalytics programmeId="prog-1" selectedNodeId={null} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByTestId('portfolio-ep-chart').getAttribute('data-series')).toBe('Adjusted AEP'));
    await waitFor(() => expect((screen.getByLabelText('Model view') as HTMLSelectElement).value).toBe('RMS'));
    expect(screen.getByTestId('deal-model-views').textContent).toContain('AIR');
    expect((screen.getByLabelText('Tail basis') as HTMLSelectElement).value).toBe('AEP');
    expect((screen.getByLabelText('Loss statistic') as HTMLSelectElement).value).toBe('exceedance');
    expect(screen.getByTestId('portfolio-compare-ep-chart').getAttribute('data-series')).toBe(
      'With Deal · Adjusted AEP|Without Deal · Adjusted AEP',
    );
    expect(screen.getByTestId('deal-marginal').textContent).toContain('Portfolio AEP exceedance');
    expect(screen.getByRole('columnheader', { name: 'AEP (Without Deal)' })).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'Delta' })).toBeNull();
    expect(lastChart((option) => option.series[0]?.name === 'Adjusted AEP')?.series[0]?.lineStyle?.color).toBe(chartTheme.brass);
    expect(lastChart((option) => option.series[0]?.name === 'With Deal · Adjusted AEP')?.series.map((series) => series.lineStyle?.color)).toEqual([
      chartTheme.brass,
      chartTheme.brass,
    ]);

    fireEvent.change(screen.getByLabelText('Uplift view'), { target: { value: 'UNADJUSTED' } });
    fireEvent.change(screen.getByLabelText('Tail basis'), { target: { value: 'OEP' } });
    fireEvent.change(screen.getByLabelText('Loss statistic'), { target: { value: 'tvar' } });
    await waitFor(() => expect(screen.getByTestId('portfolio-ep-chart').getAttribute('data-series')).toBe('Unadjusted OEP TVaR'));
    expect(screen.getByTestId('portfolio-compare-ep-chart').getAttribute('data-series')).toBe(
      'With Deal · Unadjusted OEP TVaR|Without Deal · Unadjusted OEP TVaR',
    );
    expect(lastChart((option) => option.series[0]?.name === 'Unadjusted OEP TVaR')?.series[0]?.lineStyle?.color).toBe(chartTheme.slate);
    const marginal = lastChart((option) => option.series[0]?.name === 'With Deal · Unadjusted OEP TVaR');
    expect(marginal?.series.map((series) => series.name)).toEqual([
      'With Deal · Unadjusted OEP TVaR',
      'Without Deal · Unadjusted OEP TVaR',
    ]);
    expect(marginal?.series.map((series) => series.lineStyle?.color)).toEqual([chartTheme.slate, chartTheme.slate]);
    expect(screen.getByRole('columnheader', { name: 'OEP (Without Deal)' })).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: 'TVaR (Without Deal)' })).toBeTruthy();

    for (const [dimension, seriesName] of [
      ['PERIL', 'Wind'],
      ['REGION', 'Florida'],
      ['REGION_PERIL', 'Florida Wind'],
    ] as const) {
      fireEvent.change(screen.getByLabelText('EP split'), { target: { value: dimension } });
      await waitFor(() => expect(screen.getByTestId('portfolio-ep-chart').getAttribute('data-series')).toBe(seriesName));
      expect(screen.getByTestId('portfolio-compare-ep-chart').getAttribute('data-series')).toBe(
        'With Deal · Unadjusted OEP TVaR|Without Deal · Unadjusted OEP TVaR',
      );
      const split = lastChart((option) => option.series.length === 1 && option.series[0]?.name === seriesName);
      expect(split?.series[0]?.data).toEqual([175, 160]);
    }
  });
});

type DrawnSeries = { name: string; data?: (number | null)[]; lineStyle?: { color?: string } };
type DrawnChart = { series: DrawnSeries[] };

function lastChart(match: (option: DrawnChart) => boolean): DrawnChart | undefined {
  const charts = echartsMock.setOption.mock.calls
    .map((call) => call[0] as { series?: DrawnSeries[] })
    .filter((option): option is DrawnChart => (option.series?.length ?? 0) > 0);
  for (let index = charts.length - 1; index >= 0; index -= 1) {
    if (match(charts[index])) return charts[index];
  }
  return undefined;
}
