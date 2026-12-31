// @vitest-environment jsdom
/**
 * Chart tooltips print names that users and upstream files control. Each test
 * runs the real ECharts build, opens the tooltip, and checks that a name
 * holding markup is shown as text and never becomes an element.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render } from '@testing-library/react';
import type * as EChartsModule from 'echarts';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type * as ApiClientModule from '../api/client';
import type { EpDeltaPoint, PortfolioRollupResponse } from '../types/contracts';
import { ParetoBlendPanel } from './ParetoBlendPanel';
import { PortfolioCompareEpChart } from './PortfolioEpChart';
import { ProgrammeRateChange, type RateChangeComparison } from './ProgrammeRateChange';
import { RetroMarketCurveChart } from './RetroMarketCurveChart';
import { RocCdfChart } from './RocCdfChart';

type ShowTip = { type: 'showTip'; seriesIndex: number; dataIndex: number };
const live = vi.hoisted(() => ({ charts: [] as { dispatchAction: (action: ShowTip) => void }[] }));

vi.mock('echarts', async (importOriginal) => {
  const real = await importOriginal<typeof EChartsModule>();
  // jsdom has no canvas and no layout: estimate text width and draw with SVG at a fixed size.
  real.setPlatformAPI({ measureText: (text?: string) => ({ width: (text ?? '').length * 6 }) });
  return {
    ...real,
    init: (el: HTMLElement) => {
      const chart = real.init(el, undefined, { renderer: 'svg', width: 480, height: 280 });
      live.charts.push(chart);
      return chart;
    },
  };
});

vi.mock('../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof ApiClientModule>();
  return { ...real, fetchJson: vi.fn(async () => []), postJson: vi.fn(async () => ({})) };
});

const HOSTILE = '<img src=x onerror=alert(1)>';

function showTip(seriesIndex: number, dataIndex: number) {
  live.charts[live.charts.length - 1].dispatchAction({ type: 'showTip', seriesIndex, dataIndex });
}

function expectNoLiveMarkup(container: HTMLElement) {
  expect(container.querySelector('img')).toBeNull();
  expect(container.querySelector('[onerror]')).toBeNull();
  expect(container.querySelector('script')).toBeNull();
}

/** Text of the tooltip box only, so axis and legend text cannot satisfy a check. */
function tipText(container: HTMLElement): string {
  const boxes = Array.from(container.querySelectorAll('div')).filter((node) => node.style.position === 'absolute');
  return boxes.map((node) => node.textContent ?? '').join('\n');
}

function delta(returnPeriod: number): EpDeltaPoint {
  return {
    returnPeriod,
    probability: 1 / returnPeriod,
    oepA: returnPeriod + 1,
    oepB: returnPeriod + 2,
    deltaOep: -1,
    oepTvarA: returnPeriod + 10,
    oepTvarB: returnPeriod + 11,
    deltaOepTvar: -1,
    aepA: returnPeriod + 20,
    aepB: returnPeriod + 21,
    deltaAep: -1,
    aepTvarA: returnPeriod + 30,
    aepTvarB: returnPeriod + 31,
    deltaAepTvar: -1,
  };
}

function rateComparison(layerLabel: string): RateChangeComparison {
  const layer = { layerId: 'c1', label: layerLabel, elPct: 20, rolPct: 36 };
  return {
    priorProgrammeId: 'prog-prior',
    priorProgrammeName: 'Tower (2026)',
    priorTreatyYear: 2026,
    currency: 'USD',
    views: {
      ADJUSTED: {
        view: 'ADJUSTED',
        priorLayers: [{ layerId: 'p1', label: 'Prior', elPct: 10, rolPct: 20 }],
        currentLayers: [layer],
        priorCurve: [
          { elPct: 10, rolPct: 20 },
          { elPct: 30, rolPct: 40 },
        ],
        powerCurve: [],
        curveNote: 'Joined last year.',
        methods: [
          {
            methodId: 'curve-interpolation',
            label: 'Programme curve (EL% vs ROL%)',
            primary: true,
            usesExpectedLoss: true,
            independentOfUplift: false,
            programmeRateChangePct: 20,
            thisYearPremiumM: 18,
            theoreticalPremiumM: 15,
            premiumGapM: 3,
            note: 'Read on last year.',
            layers: [
              {
                ...layer,
                premiumM: 18,
                theoreticalRolPct: 30,
                theoreticalPremiumM: 15,
                rateChangePct: 20,
                inHeadline: true,
                note: null,
              },
            ],
          },
        ],
      },
    },
  };
}

const clientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth');

beforeAll(() => {
  // The loss-fit chart does not draw into a box with no size, and jsdom reports none.
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 480 });
});

afterAll(() => {
  if (clientWidth) Object.defineProperty(HTMLElement.prototype, 'clientWidth', clientWidth);
});

afterEach(() => {
  cleanup();
  live.charts.length = 0;
});

describe('chart tooltips show names as text', () => {
  it('portfolio compare EP chart: a portfolio name with markup stays text', () => {
    const { container } = render(
      <PortfolioCompareEpChart epDeltas={[delta(100), delta(250)]} labelA={HOSTILE} labelB="Plan & Budget 2027" />,
    );
    showTip(0, 1);
    const text = tipText(container);
    expect(text).toContain(`${HOSTILE} · AEP`);
    expect(text).toContain('Plan & Budget 2027 · AEP');
    expect(text).toContain('1-in-250');
    expectNoLiveMarkup(container);
    // The colour swatch ECharts adds for each series is still drawn as markup.
    expect(text).not.toContain('<span');
  });

  it('return on capital chart: a series label with markup stays text', () => {
    const data = {
      view: 'ADJUSTED',
      cdfCurve: [
        { cumulativeProb: 10, rocPct: -4 },
        { cumulativeProb: 90, rocPct: 12.5 },
      ],
    } as unknown as PortfolioRollupResponse;
    const { container } = render(
      <RocCdfChart data={data} comparisonData={data} primaryLabel={HOSTILE} comparisonLabel="Without Hedges" />,
    );
    showTip(0, 1);
    const text = tipText(container);
    expect(text).toContain(`${HOSTILE}: 12.50%`);
    expect(text).toContain('Without Hedges: 12.50%');
    expect(text).toContain('Cumulative Prob: 90.00%');
    expectNoLiveMarkup(container);
  });

  it('rate change chart: a layer label with markup stays text', () => {
    const { container } = render(<ProgrammeRateChange comparison={rateComparison(HOSTILE)} />);
    showTip(2, 0);
    const text = tipText(container);
    expect(text).toContain(HOSTILE);
    expect(text).toContain('This year');
    expect(text).toContain('EL 20.00% · ROL 36.00%');
    expectNoLiveMarkup(container);
  });

  it('rate change chart: an ordinary layer label reads as before', () => {
    const { container } = render(<ProgrammeRateChange comparison={rateComparison('1st Cat XL')} />);
    showTip(2, 0);
    expect(tipText(container)).toContain('1st Cat XLThis yearEL 20.00% · ROL 36.00%');
  });

  it('loss fit chart: an event name and region-peril from a loss run stay text', () => {
    const events = [
      { year: 2017, eventName: HOSTILE, peril: 'WS', regionPeril: '<b onmouseover=alert(2)>WS</b>', lossM: 120 },
      { year: 2005, eventName: 'Katrina', peril: 'WS', regionPeril: 'US-GULF-WS', lossM: 80 },
    ];
    const { container } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ParetoBlendPanel programmeId="prog-1" events={events} numYears={20} />
      </QueryClientProvider>,
    );
    const chartBox = container.querySelector('[data-testid="pareto-fit-chart"]') as HTMLElement;
    showTip(0, 0);
    const hostile = tipText(chartBox);
    expect(hostile).toContain(`${HOSTILE} (2017)`);
    expect(hostile).toContain('<b onmouseover=alert(2)>WS</b>');
    expectNoLiveMarkup(chartBox);
    expect(chartBox.querySelector('[onmouseover]')).toBeNull();

    showTip(0, 1);
    const ordinary = tipText(chartBox);
    expect(ordinary).toContain('Katrina (2005)');
    expect(ordinary).toContain('US-GULF-WS');
    expect(ordinary).toContain('Trended GU: $80.00m');
  });

  it('retro market curve: a programme name with markup stays text', () => {
    const deal = {
      programmeId: 'prog-retro',
      programmeName: HOSTILE,
      layerId: 'lyr-1',
      layerName: '1st Cat XL',
      status: 'QUOTED',
      unadjustedLolPct: 8.2,
      quotedRolPct: 15.4,
    };
    const { container } = render(
      <RetroMarketCurveChart
        title="Catastrophe XL"
        points={[
          { lolPct: 6, rolPct: 12 },
          { lolPct: 14, rolPct: 24 },
        ]}
        scatter={[deal]}
        onChange={() => undefined}
      />,
    );
    showTip(1, 0);
    const text = tipText(container);
    expect(text).toContain(HOSTILE);
    expect(text).toContain('1st Cat XL');
    expectNoLiveMarkup(container);
  });
});
