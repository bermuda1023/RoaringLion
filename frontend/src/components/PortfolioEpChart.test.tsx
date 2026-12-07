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
        metric="aep"
      />,
    );
    expect(drawnOption().series.map((series) => series.name)).toEqual([
      'Net AEP TVaR',
      'Net AEP',
      'Net OEP',
      'Without Hedges AEP',
    ]);
  });

  it('draws exceedance and TVaR for adjusted and unadjusted, AEP and OEP, on the same return periods', () => {
    render(
      <PortfolioEpChart
        epCurve={[point(10, 1), point(25, 1)]}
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
    expect(option.series.map((series) => series.name)).toEqual([
      'Adjusted AEP',
      'Adjusted OEP',
      'Adjusted AEP TVaR',
      'Adjusted OEP TVaR',
      'Unadjusted AEP',
      'Unadjusted OEP',
      'Unadjusted AEP TVaR',
      'Unadjusted OEP TVaR',
    ]);
    const byName = Object.fromEntries(option.series.map((series) => [series.name, series.data]));
    expect(byName['Adjusted AEP']).toEqual([211, 226]);
    expect(byName['Adjusted OEP']).toEqual([11, 26]);
    expect(byName['Adjusted AEP TVaR']).toEqual([311, 326]);
    expect(byName['Adjusted OEP TVaR']).toEqual([111, 126]);
    expect(byName['Unadjusted AEP']).toEqual([260, 275]);
    expect(byName['Unadjusted OEP']).toEqual([60, 75]);
    expect(byName['Unadjusted AEP']).not.toEqual(byName['Unadjusted OEP']);
  });

  it('keeps Adjusted and Unadjusted colors when Unadjusted is the selected view', () => {
    render(
      <PortfolioEpChart
        epCurve={[point(10, 1)]}
        comparisonEpCurve={[point(10, 2)]}
        slices={[]}
        dimension="TOTAL"
        metric="aep"
        primaryLabel="Unadjusted"
        comparisonLabel="Adjusted"
        pairMeasures
      />,
    );
    const colors = Object.fromEntries(
      drawnOption().series.map((series) => [series.name, series.lineStyle?.color]),
    );
    expect(colors['Unadjusted AEP']).toBe(chartTheme.blue);
    expect(colors['Unadjusted OEP']).toBe(chartTheme.teal);
    expect(colors['Unadjusted AEP TVaR']).toBe(chartTheme.cyan);
    expect(colors['Unadjusted OEP TVaR']).toBe(chartTheme.slate);
    expect(colors['Adjusted AEP']).toBe(chartTheme.brass);
    expect(colors['Adjusted OEP']).toBe(chartTheme.positive);
    expect(colors['Adjusted AEP TVaR']).toBe(chartTheme.negative);
    expect(colors['Adjusted OEP TVaR']).toBe(chartTheme.violet);
  });
});

describe('PortfolioCompareEpChart matched bases', () => {
  beforeEach(() => {
    echartsMock.setOption.mockClear();
  });

  it('keeps the portfolio A versus B chart modes', () => {
    const epDeltas = [delta(10, 1), delta(25, 1)];
    render(<PortfolioCompareEpChart epDeltas={epDeltas} labelA="Book A" labelB="Book B" curveMode="aep_tvar" />);
    expect(drawnOption().series.map((series) => series.name)).toEqual([
      'Book A · AEP TVaR',
      'Book B · AEP TVaR',
      'Book A · AEP',
      'Book B · AEP',
    ]);
  });

  it('pairs with and without for every matched measure on both views', () => {
    render(
      <PortfolioCompareEpChart
        epDeltas={[delta(10, 1)]}
        labelA="With deal"
        labelB="Without deal"
        curveMode="matched"
        views={[
          { label: 'Adjusted', epDeltas: [delta(10, 1), delta(25, 1)] },
          { label: 'Unadjusted', epDeltas: [delta(25, 50), delta(10, 50)] },
        ]}
      />,
    );
    const option = drawnOption();
    expect(option.xAxis.data).toEqual(['1-in-10', '1-in-25']);
    expect(option.series.map((series) => series.name)).toEqual([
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
    const byName = Object.fromEntries(option.series.map((series) => [series.name, series.data]));
    expect(byName['With deal · Adjusted AEP']).toEqual([31, 46]);
    expect(byName['Without deal · Adjusted AEP']).toEqual([32, 47]);
    expect(byName['With deal · Adjusted OEP']).toEqual([11, 26]);
    expect(byName['With deal · Unadjusted OEP']).toEqual([60, 75]);
    expect(byName['With deal · Adjusted OEP']).not.toEqual(byName['With deal · Adjusted AEP']);
  });

  it('keeps each view on its own color when Unadjusted is listed first', () => {
    render(
      <PortfolioCompareEpChart
        epDeltas={[delta(10, 1)]}
        labelA="With deal"
        labelB="Without deal"
        curveMode="matched"
        views={[
          { label: 'Unadjusted', epDeltas: [delta(10, 50)] },
          { label: 'Adjusted', epDeltas: [delta(10, 1)] },
        ]}
      />,
    );
    const colors = Object.fromEntries(drawnOption().series.map((series) => [series.name, series.lineStyle?.color]));
    expect(colors['With deal · Unadjusted AEP']).toBe(chartTheme.blue);
    expect(colors['Without deal · Unadjusted AEP']).toBe(chartTheme.blue);
    expect(colors['With deal · Adjusted AEP']).toBe(chartTheme.brass);
    expect(colors['Without deal · Adjusted AEP']).toBe(chartTheme.brass);
    expect(colors['With deal · Unadjusted OEP TVaR']).toBe(chartTheme.slate);
    expect(colors['With deal · Adjusted OEP TVaR']).toBe(chartTheme.violet);
  });
});
