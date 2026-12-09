// @vitest-environment jsdom
import { render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { EpDeltaPoint, PortfolioEpPoint } from '../types/contracts';
import { chartTheme } from './chartTheme';
import { PortfolioCompareEpChart, PortfolioEpChart } from './PortfolioEpChart';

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

type Drawn = {
  xAxis: { data: string[] };
  yAxis: { name: string };
  series: { name: string; data: (number | null)[]; lineStyle?: { color?: string } }[];
};

function drawnOption(call = 0): Drawn {
  return echartsMock.setOption.mock.calls[call][0] as Drawn;
}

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

describe('PortfolioEpChart matched bases', () => {
  beforeEach(() => {
    echartsMock.setOption.mockClear();
  });

  it('keeps the portfolio return chart on its existing series', () => {
    render(
      <PortfolioEpChart
        epCurve={[point(10, 1), point(25, 1)]}
        comparisonEpCurve={[point(10, 2), point(25, 2)]}
        slices={[]}
        dimension="TOTAL"
        metric="oepTvar"
      />,
    );
    expect(drawnOption().series.map((series) => series.name)).toEqual([
      'Net AEP TVaR',
      'Net AEP',
      'Net OEP',
      'Without Hedges AEP',
    ]);
  });

  it('draws only the selected metric for the selected view, on sorted return periods', () => {
    render(
      <PortfolioEpChart
        epCurve={[point(25, 1), point(10, 1)]}
        comparisonEpCurve={[point(25, 50), point(10, 50)]}
        slices={[]}
        dimension="TOTAL"
        metric="aep"
        primaryLabel="Adjusted"
        comparisonLabel="Unadjusted"
        pairMeasures
      />,
    );
    const option = drawnOption();
    expect(option.xAxis.data).toEqual(['1-in-10', '1-in-25']);
    expect(option.series.map((series) => series.name)).toEqual(['Adjusted AEP']);
    expect(option.series[0].data).toEqual([211, 226]);
    expect(option.series[0].lineStyle?.color).toBe(chartTheme.brass);
  });

  it('keeps the Unadjusted color for the selected OEP TVaR series', () => {
    render(
      <PortfolioEpChart
        epCurve={[point(10, 1)]}
        comparisonEpCurve={[point(10, 2)]}
        slices={[]}
        dimension="TOTAL"
        metric="oepTvar"
        primaryLabel="Unadjusted"
        comparisonLabel="Adjusted"
        pairMeasures
      />,
    );
    const option = drawnOption();
    expect(option.series.map((series) => series.name)).toEqual(['Unadjusted OEP TVaR']);
    expect(option.series[0].data).toEqual([111]);
    expect(option.series[0].lineStyle?.color).toBe(chartTheme.slate);
  });

  it('plots only the selected metric on a peril, region, or region-peril split', () => {
    const slice = {
      key: 'FL-WS',
      label: 'Florida Wind',
      dimension: 'REGION_PERIL' as const,
      aal: 1,
      sd: 1,
      maxOcc: 1,
      maxYear: 1,
      epPoints: [point(10, 1), point(25, 1)],
    };
    render(
      <PortfolioEpChart
        epCurve={[point(10, 1), point(25, 1)]}
        slices={[slice]}
        dimension="REGION_PERIL"
        metric="oep"
        primaryLabel="Adjusted"
        pairMeasures
      />,
    );
    const option = drawnOption();
    expect(option.series.map((series) => series.name)).toEqual(['Florida Wind']);
    expect(option.series[0].data).toEqual([11, 26]);
    expect(option.yAxis.name).toBe('OEP (USD M)');
  });
});

describe('PortfolioCompareEpChart matched bases', () => {
  beforeEach(() => {
    echartsMock.setOption.mockClear();
  });

  it('keeps the portfolio A versus B chart modes', () => {
    const epDeltas = [delta(10, 1), delta(25, 1)];
    render(<PortfolioCompareEpChart epDeltas={epDeltas} labelA="Book A" labelB="Book B" curveMode="aep_tvar" metric="oep" />);
    expect(drawnOption().series.map((series) => series.name)).toEqual([
      'Book A · AEP TVaR',
      'Book B · AEP TVaR',
      'Book A · AEP',
      'Book B · AEP',
    ]);
  });

  it('pairs with and without for the selected metric only', () => {
    render(
      <PortfolioCompareEpChart
        epDeltas={[delta(10, 1)]}
        labelA="With deal"
        labelB="Without deal"
        curveMode="matched"
        metric="aep"
        views={[{ label: 'Adjusted', epDeltas: [delta(25, 1), delta(10, 1)] }]}
      />,
    );
    const option = drawnOption();
    expect(option.xAxis.data).toEqual(['1-in-10', '1-in-25']);
    expect(option.series.map((series) => series.name)).toEqual([
      'With deal · Adjusted AEP',
      'Without deal · Adjusted AEP',
    ]);
    expect(option.series[0].data).toEqual([31, 46]);
    expect(option.series[1].data).toEqual([32, 47]);
    expect(option.series[0].lineStyle?.color).toBe(chartTheme.brass);
    expect(option.series[1].lineStyle?.color).toBe(chartTheme.brass);
    expect(option.series[0].data).not.toEqual([11, 26]);
  });

  it('keeps the Unadjusted color when that view is selected', () => {
    render(
      <PortfolioCompareEpChart
        epDeltas={[delta(10, 1)]}
        labelA="With deal"
        labelB="Without deal"
        curveMode="matched"
        metric="oepTvar"
        views={[{ label: 'Unadjusted', epDeltas: [delta(10, 50)] }]}
      />,
    );
    const option = drawnOption();
    expect(option.series.map((series) => series.name)).toEqual([
      'With deal · Unadjusted OEP TVaR',
      'Without deal · Unadjusted OEP TVaR',
    ]);
    expect(option.series[0].lineStyle?.color).toBe(chartTheme.slate);
    expect(option.series[1].lineStyle?.color).toBe(chartTheme.slate);
    expect(option.series[0].data).toEqual([70]);
  });
});
