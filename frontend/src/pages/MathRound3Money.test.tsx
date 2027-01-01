// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { LayerContributionBarChart } from '../components/OptimizerCharts';
import { PlanVarianceTrackerCard } from '../components/PlanVarianceTrackerCard';
import { StudioPerilBlendPanel } from '../components/StudioPerilBlendPanel';
import { BookCurrency } from '../utils/moneyContext';
import { OPTIMIZER_OBJECTIVES } from '../utils/optimizerObjectives';
import { AllocationAndBranches } from './AllocationAndBranches';
import { BusinessPlanning } from './BusinessPlanning';
import { PortfolioOptimizer } from './PortfolioOptimizer';
import { PortfolioReturnsView } from './PortfolioReturns';

/** What each chart was given, newest last. */
const charts = vi.hoisted(() => [] as any[]);
vi.mock('echarts', () => ({
  init: () => ({ setOption: (o: unknown) => charts.push(o), on: () => {}, off: () => {}, resize: () => {}, dispose: () => {} }),
  graphic: { LinearGradient: class {} },
}));

vi.mock('../components/RetroMarketCurveChart', () => ({ RetroMarketCurveChart: () => null }));

/** jsdom has no layout, and some charts wait for a size. */
const giveSize = () => vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(400);

type Sent = { url: string; body: any };

/** Answers by the first key found in the URL; anything else gets an empty list. */
function serve(replies: Record<string, unknown>): Sent[] {
  const sent: Sent[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.body) sent.push({ url, body: JSON.parse(String(init.body)) });
      const key = Object.keys(replies).find((k) => url.includes(k));
      return new Response(JSON.stringify(key ? replies[key] : []), { status: 200 });
    }),
  );
  return sent;
}

const show = (ui: ReactElement) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  charts.length = 0;
});

describe('curve panel: a sterling deal on a dollar loss table', () => {
  const graph = {
    graphId: 'g',
    name: 'g',
    version: 1,
    currency: 'GBP',
    contentHash: '',
    edges: [],
    nodes: [{ nodeId: 'l1', nodeType: 'OCC_XL', label: 'L1', params: { occLimit: 40, occAttachment: 60, depositPremium: 5 }, position: { x: 0, y: 0 } }],
  };
  const programme = {
    programmeId: 'p-gbp',
    currency: 'GBP',
    simSetId: 'sim-usd',
    regionPerils: ['US-FL-WS'],
    upliftSet: { version: 1, rules: [] },
    graph,
  } as never;
  const ep = { returnPeriod: 50, unadjustedOep: 79, currentAdjustedOep: 79, proposedAdjustedOep: 87, targetOep: 87, unadjustedAep: 91, currentAdjustedAep: 91, proposedAdjustedAep: 95 };
  const calibrated = {
    programmeId: 'p-gbp',
    peril: 'WS',
    matchedRegionPerils: ['US-FL-WS'],
    blendWeightPct: 100,
    curvePoints: [{ lossThreshold: 127, factor: 1.1 }],
    epPreview: [ep],
    unadjustedAal: 7.9,
    currentAdjustedAal: 7.9,
    proposedAdjustedAal: 8.6,
    applied: false,
    note: '',
    currency: 'GBP',
    curveCurrency: 'USD',
  };

  async function openPanel(lossCurrency: string) {
    giveSize();
    const sent = serve({
      'calibrate-uplift': calibrated,
      'reshape-yelt': {
        regionPerilKey: 'WS', unitLabel: '$M', beforeAal: 7.9, afterAal: 9.9, beforeEvents: 10, afterEvents: 12,
        curve: [{ returnPeriod: 50, beforeOep: 79, afterOep: 88, beforeAep: 91, afterAep: 99 }],
      },
    });
    show(<StudioPerilBlendPanel programme={programme} draftGraph={graph as never} adjById={{}} lossCurrency={lossCurrency} />);
    fireEvent.click(await screen.findByRole('button', { name: /Skew Adjusted View/ }));
    await screen.findByText(/Unadjusted AAL/);
    return { sent, bench: screen.getByTestId('adjusted-view-skew-workbench') };
  }

  it('labels targets, averages, table and chart in pounds and only the curve thresholds in dollars', async () => {
    const { bench } = await openPanel('USD');
    const text = bench.textContent ?? '';
    expect(text).toContain('OEP Targets (GBP M):');
    expect(text).toContain('Unadjusted AAL: GBP 7.90m');
    expect(text).toContain('Proposed Adj AAL: GBP 8.60m');
    expect(text).toContain('GBP 79.00m');
    expect(text).toContain('GBP 95.00m');
    expect(text.match(/\$[\d.]+m?/g)).toEqual(['$127m']);
    expect(text).toContain('Factors: $127m→1.10× (thresholds in USD)');
    const axis = charts.at(-1).yAxis;
    expect(axis.name).toBe('WS Ground-Up Loss (GBP M)');
    expect(axis.axisLabel.formatter(20)).toBe('GBP 20M');
  });

  it('labels aggregate targets and the reshaped average in pounds too, whatever unit the reply names', async () => {
    const { bench, sent } = await openPanel('GBP');
    fireEvent.click(screen.getByRole('button', { name: '+ Add AEP Target' }));
    const box = screen.getByLabelText('Deal AEP target 1 loss') as HTMLInputElement;
    expect(box.placeholder).toBe('GBP M');
    expect(bench.textContent).toContain('AEP Targets (GBP M):');
    fireEvent.change(box, { target: { value: '100' } });
    fireEvent.click(screen.getByRole('button', { name: 'Preview Full EP Curve' }));
    await waitFor(() => expect(bench.textContent).toContain('AAL: GBP 7.90m → GBP 9.90m'));
    expect(bench.textContent).not.toContain('$');
    // The number goes out as typed: the route reads it in the deal's currency.
    expect(sent.find((s) => s.url.includes('reshape-yelt'))?.body.aepTargets).toEqual([{ returnPeriod: 5, targetLoss: 100 }]);
  });
});

describe('fund capital is typed in dollars', () => {
  // The reviewer's book: 450 typed, 376.4866 of collateral, EUR 1 = $1.09.
  const capital = 450 / 1.09;
  const rollup = (deployed: number) => ({
    portfolioId: 'b', portfolioName: 'b', view: 'ADJUSTED', currency: 'EUR', numTrials: 1000, computeMs: 1, includeHedges: true,
    hedgeCount: 0, totalCapital: capital, deployedCollateral: deployed, grossPremium: 40, hedgePremium: 0, netPremium: 40,
    expectedRip: 0, expectedLoss: 10, expectedHedgeRecovery: 0, expectedProfit: 30, meanRocPct: 7, noEventRocPct: 9,
    breakEvenProbPct: 90, returnOnTvarPct: 20, portfolioVar250: 90, portfolioTvar250: 100, cotvarSumCheckDiff: 0,
    capitalUtilizationPct: (deployed / capital) * 100, capitalHeadroomM: capital - deployed, capitalExceeded: deployed > capital,
    cdfCurve: [], quantiles: {}, guidelines: [], epCurve: [], epByRegion: [], epByPeril: [], epByRegionPeril: [], layerAllocations: [],
  });
  const portfolio = (deployed: number) =>
    show(
      <PortfolioReturnsView
        data={{
          view: 'ADJUSTED', withHedges: rollup(deployed), withoutHedges: rollup(deployed),
          accretion: { hasHedges: false, isAccretive: false, deltaMeanRocPct: 0, verdict: '', rationale: '' },
        } as never}
        portfolioView="ADJUSTED"
        onChangeView={() => {}}
        totalCapital={450}
        onChangeCapital={() => {}}
      />,
    );

  it('marks the portfolio box $M on a euro book and shows the capital the server used in euros', () => {
    portfolio(376.4866);
    expect((screen.getByLabelText('Fund Capital ($M)') as HTMLInputElement).value).toBe('450');
    const kpi = screen.getByTestId('deployed-capital-kpi').textContent ?? '';
    // 376.4866 / 412.844 = 91.2%, and 412.844 - 376.487 = 36.4.
    expect(kpi).toContain('91.2% of EUR 413m · EUR 36.4m headroom');
    expect(kpi).not.toContain('450');
  });

  it('names the converted capital when it is exceeded', () => {
    portfolio(420);
    expect(screen.getByTestId('capital-exceeded-banner').textContent).toContain('(EUR 412.84m) by EUR 7.16m');
  });

  it('marks the two plan boxes $M on a euro plan', async () => {
    const side = { ...rollup(300), probNegativeReturn: 0.1, medianRocPct: 1, portfolioVar100: 1, rocCdf: [] };
    const plan = {
      spec: {}, deals: [],
      counts: { snapshotDeals: 1, carryoverDeals: 0, renewedDeals: 1, nonRenewedDeals: 0, pipelineDeals: 0, hypotheticalDeals: 0, proformaDeals: 1 },
      comparison: { currency: 'EUR', portfolioA: side, portfolioB: side, delta: {}, epDeltas: [], regionDeltas: [], perilDeltas: [], regionPerilDeltas: [] },
    };
    serve({ '/evaluate': plan });
    show(<BusinessPlanning />);
    expect((await screen.findByTestId('proforma-kpi-summary')).textContent).toContain('EUR 300.0m');
    expect(screen.getByLabelText('Snapshot Capital ($M)')).toBeTruthy();
    expect(screen.getByLabelText('Target Pro-Forma Capital ($M)')).toBeTruthy();
  });

  it('says beside the optimizer box that Fund Capital is entered in USD ($M) and converted to the book currency', async () => {
    const page = { layers: [], statusCounts: [], includedStatuses: [], defaultStatuses: [], programmeIds: [], matchedProgrammes: 0, offset: 0, limit: 25, currency: 'EUR' };
    serve({ '/api/optimizer/baseline': { currency: 'EUR', constraintEvaluations: [] }, '/api/optimizer/layers': [], '/api/optimizer/candidates': page });
    show(<PortfolioOptimizer />);
    fireEvent.click(await screen.findByRole('button', { name: '1. Optimization Config' }));
    const note = await screen.findByTestId('fund-capital-currency-note');
    expect(note.textContent).toContain('Entered in USD ($M)');
    expect(note.textContent).toContain('EUR');
    expect(screen.getByLabelText(/Fund Capital \(\$M\)/)).toBeTruthy();
  });
});

describe('branch diff and backtest', () => {
  it('prints the diff in the currency of the reply and sends the fund capital to the backtest', async () => {
    const sent = serve({
      'retro-market-curves': { bookId: 'b', aggregate: [], occurrence: [] },
      'inwards-retro-points': { bookId: 'b', points: [] },
      '/diff': {
        branchName: 'B', currency: 'GBP', baselineMeanRocPct: 1, branchMeanRocPct: 2, deltaMeanRocPct: 1,
        baselineTvar250: 90, branchTvar250: 70, deltaTvar250: -20,
      },
      '/api/branches': [{ branchId: 'br-1', name: 'Saved one' }],
      'backtest/matrix': { baselineAvgRocPct: 1, branchAvgRocPct: 2, worstYearBaseline: 1990, worstYearRocPct: 1 },
    });
    show(<AllocationAndBranches totalCapital={450} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Saved one' }));
    const diff = (await screen.findByText(/Branch Diff/)).parentElement?.textContent ?? '';
    expect(diff).toContain('TVaR 250 GBP 90.0m → GBP 70.0m (-GBP 20.0m)');
    await waitFor(() => expect(sent.find((s) => s.url.includes('backtest/matrix'))?.body.totalCapital).toBe(450));
  });
});

describe('optimizer and plan charts', () => {
  it('has no dollar unit in any goal text', () => {
    expect(OPTIMIZER_OBJECTIVES.filter((o) => o.definition.includes('$'))).toEqual([]);
  });

  it.each([['EUR', 'EUR {value}m'], ['USD', '${value}m']])('marks the expected loss axis in %s', (currency, label) => {
    render(
      <BookCurrency.Provider value={currency}>
        <LayerContributionBarChart labels={['a']} values={[1]} unit="$M" color="#000" />
      </BookCurrency.Provider>,
    );
    expect(charts.at(-1).yAxis.axisLabel.formatter).toBe(label);
  });

  it.each([['GBP', 'Portfolio AEP Loss (GBP M)', 'GBP 12.5M'], ['USD', 'Portfolio AEP Loss ($M)', '$12.5M']])(
    'marks the plan variance chart in %s',
    async (currency, name, label) => {
      giveSize();
      const pack = { label: 'x', dealCount: 1, grossPremiumM: 6, netPremiumM: 6, expectedLossM: 1, expectedProfitM: 5, meanRocPct: 1, deployedCapitalM: 1, oep100M: 1, aep100M: 1, tvar250M: 1 };
      serve({
        'business-plans-variance': {
          planId: null, planName: 'P', targetDate: '2027-07-01', gwpAchievedPct: 1, profitAchievedPct: 1, tvarUtilizationVsPlanPct: 1,
          currentBound: pack, boundPlusPipeline: pack, plannedTarget: pack, dealRows: [], currency,
          epCurve: [{ returnPeriod: 10, boundAep: 40, pipelineAep: 40, plannedAep: 40, boundOep: 40, plannedOep: 40 }],
        },
      });
      show(<PlanVarianceTrackerCard totalCapital={450} portfolioView="ADJUSTED" />);
      await waitFor(() => expect(charts.length).toBeGreaterThan(0));
      const axis = charts.at(-1).yAxis;
      expect([axis.name, axis.axisLabel.formatter(12.5)]).toEqual([name, label]);
    },
  );
});
