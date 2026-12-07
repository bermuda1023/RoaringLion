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

vi.mock('../api/client', () => ({
  api: {
    getDealAnalytics: (...args: unknown[]) => getDealAnalytics(...args),
    updateContract: vi.fn(),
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

function pack(scale: number, order: number[]): EpPack {
  return {
    epCurve: order.map((rp) => point(rp, scale)),
    epByRegion: [],
    epByPeril: [],
    epByRegionPeril: [],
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

function seriesNames(call: number): string[] {
  const option = echartsMock.setOption.mock.calls[call][0] as { series: { name: string }[] };
  return option.series.map((series) => series.name);
}

describe('Deal analytics exceedance charts', () => {
  beforeEach(() => {
    echartsMock.setOption.mockClear();
    getDealAnalytics.mockResolvedValue(analytics());
  });

  it('draws a matched set on the programme chart and the with-deal chart, and leaves the basis on AEP', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DealAnalytics programmeId="prog-1" selectedNodeId={null} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(echartsMock.setOption).toHaveBeenCalledTimes(2));
    expect((screen.getByLabelText('Tail basis') as HTMLSelectElement).value).toBe('AEP');
    expect(screen.getByTestId('deal-marginal').textContent).toContain('adjusted and unadjusted, AEP and OEP');
    expect(seriesNames(0)).toEqual([
      'Adjusted AEP',
      'Adjusted OEP',
      'Adjusted AEP TVaR',
      'Adjusted OEP TVaR',
      'Unadjusted AEP',
      'Unadjusted OEP',
      'Unadjusted AEP TVaR',
      'Unadjusted OEP TVaR',
    ]);
    expect(seriesNames(1)).toEqual([
      'With deal · Adjusted AEP',
      'Without deal · Adjusted AEP',
      'With deal · Adjusted OEP',
      'Without deal · Adjusted OEP',
      'With deal · Adjusted AEP TVaR',
      'Without deal · Adjusted AEP TVaR',
      'With deal · Adjusted OEP TVaR',
      'Without deal · Adjusted OEP TVaR',
      'With deal · Unadjusted AEP',
      'Without deal · Unadjusted AEP',
      'With deal · Unadjusted OEP',
      'Without deal · Unadjusted OEP',
      'With deal · Unadjusted AEP TVaR',
      'Without deal · Unadjusted AEP TVaR',
      'With deal · Unadjusted OEP TVaR',
      'Without deal · Unadjusted OEP TVaR',
    ]);
    expect(screen.getByRole('columnheader', { name: 'Without AEP' })).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Uplift view'), { target: { value: 'UNADJUSTED' } });
    await waitFor(() => {
      const full = fullChartOptions();
      expect(full.some((option) => option.series[0]?.name === 'Unadjusted AEP')).toBe(true);
      expect(full.some((option) => option.series[0]?.name === 'With deal · Unadjusted AEP')).toBe(true);
    });
    const programme = lastChart((option) => option.series.some((series) => series.name === 'Unadjusted AEP' && !series.name.includes('·')));
    const marginal = lastChart((option) => option.series.some((series) => series.name === 'With deal · Unadjusted AEP'));
    expect(programme?.series[0]?.name).toBe('Unadjusted AEP');
    expect(marginal?.series[0]?.name).toBe('With deal · Unadjusted AEP');
    const sameColor: [string, string, string][] = [
      ['Unadjusted AEP', 'With deal · Unadjusted AEP', chartTheme.blue],
      ['Unadjusted OEP', 'With deal · Unadjusted OEP', chartTheme.teal],
      ['Unadjusted AEP TVaR', 'With deal · Unadjusted AEP TVaR', chartTheme.cyan],
      ['Unadjusted OEP TVaR', 'With deal · Unadjusted OEP TVaR', chartTheme.slate],
      ['Adjusted AEP', 'With deal · Adjusted AEP', chartTheme.brass],
      ['Adjusted OEP', 'With deal · Adjusted OEP', chartTheme.positive],
      ['Adjusted AEP TVaR', 'With deal · Adjusted AEP TVaR', chartTheme.negative],
      ['Adjusted OEP TVaR', 'With deal · Adjusted OEP TVaR', chartTheme.violet],
    ];
    for (const [programmeName, marginalName, color] of sameColor) {
      expect(programme?.series.find((series) => series.name === programmeName)?.lineStyle?.color).toBe(color);
      expect(marginal?.series.find((series) => series.name === marginalName)?.lineStyle?.color).toBe(color);
      expect(marginal?.series.find((series) => series.name === marginalName.replace('With deal', 'Without deal'))?.lineStyle?.color).toBe(color);
    }
  });
});

type DrawnSeries = { name: string; lineStyle?: { color?: string } };
type DrawnChart = { series: DrawnSeries[] };

function fullChartOptions(): DrawnChart[] {
  return echartsMock.setOption.mock.calls
    .map((call) => call[0] as { series?: DrawnSeries[] })
    .filter((option): option is DrawnChart => (option.series?.length ?? 0) >= 8);
}

function lastChart(match: (option: DrawnChart) => boolean): DrawnChart | undefined {
  const charts = fullChartOptions();
  for (let index = charts.length - 1; index >= 0; index -= 1) {
    if (match(charts[index])) return charts[index];
  }
  return undefined;
}
