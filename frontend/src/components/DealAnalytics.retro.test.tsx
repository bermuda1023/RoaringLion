// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { EpDeltaPoint, PortfolioEpPoint } from '../types/contracts';
import type { DealAnalyticsResponse, EpPack, HorizonMarginal, MarginalCase, RetroCoverRow, ViewAnalytics } from '../types/dealAnalytics';
import { api } from '../api/client';
import { DealAnalytics } from './DealAnalytics';

vi.mock('echarts', () => ({
  init: () => ({
    setOption: vi.fn(),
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

function point(returnPeriod: number): PortfolioEpPoint {
  return {
    returnPeriod,
    probability: 1 / returnPeriod,
    oep: returnPeriod,
    oepTvar: returnPeriod,
    aep: returnPeriod,
    aepTvar: returnPeriod,
  };
}

function delta(returnPeriod: number): EpDeltaPoint {
  return {
    returnPeriod,
    probability: 1 / returnPeriod,
    oepA: 1,
    oepB: 2,
    deltaOep: -1,
    oepTvarA: 1,
    oepTvarB: 2,
    deltaOepTvar: -1,
    aepA: 1,
    aepB: 2,
    deltaAep: -1,
    aepTvarA: 1,
    aepTvarB: 2,
    deltaAepTvar: -1,
  };
}

function pack(): EpPack {
  return {
    epCurve: [point(10)],
    epByRegion: [],
    epByPeril: [],
    epByRegionPeril: [],
    expectedLoss: 1,
    premium: 2,
    expectedRip: 0,
    expectedProfit: 70,
  };
}

function marginal(): MarginalCase {
  return {
    withoutProfit: 1,
    withProfit: 2,
    deltaProfit: 1,
    returnImproves: true,
    hedgePremium: 0.2,
    grossPremiumWith: 4,
    netPremiumWith: 3,
    epDeltas: [delta(10)],
    withBook: pack(),
    withoutBook: pack(),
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

function cover(overrides: Partial<RetroCoverRow> = {}): RetroCoverRow {
  return {
    layerId: 'agg',
    layerName: 'Whole-Acct Agg Retro',
    programmeId: 'prog-syn-038',
    programmeName: 'Whole-Account Aggregate UNL Retro XL',
    costPerEl: 3,
    addedElFull: 10,
    addedElLine: 4,
    costFull: 30,
    costLine: 12,
    ...overrides,
  };
}

function horizon(overrides: Partial<HorizonMarginal> = {}): HorizonMarginal {
  const row = marginal();
  return {
    outwardsCostFull: 30,
    outwardsCostLine: 12,
    addedElFull: 10,
    addedElLine: 4,
    accretiveFull: true,
    accretiveLine: false,
    covers: [cover()],
    layers: [
      {
        layerId: 'lyr',
        layerName: '1st Cat XL',
        profitFull: 70,
        profitLine: 28,
        addedElFull: 10,
        addedElLine: 4,
        retroCostFull: 30,
        retroCostLine: 12,
        accretiveFull: true,
        accretiveLine: false,
      },
    ],
    grossFull: row,
    grossLine: row,
    netFull: row,
    netLine: row,
    ...overrides,
  };
}

function analytics(book: HorizonMarginal = horizon()): DealAnalyticsResponse {
  const view: ViewAnalytics = {
    programmeFull: pack(),
    programmeLine: pack(),
    nodes: [],
    current: book,
    planned: book,
  };
  return {
    programmeId: 'prog-1',
    currency: 'USD',
    status: 'QUOTED',
    writtenLine: 0.4,
    signedLine: 0,
    estimatedSignedLine: null,
    lineBasis: 'WRITTEN',
    lineBasisLabel: 'Written line',
    solverBasis: 'AEP',
    solverNote: 'The solver optimizes the aggregate (AEP) tail.',
    limitations: [],
    views: { ADJUSTED: view, UNADJUSTED: view },
  };
}

function renderAnalytics(book?: HorizonMarginal) {
  getDealAnalytics.mockResolvedValue(analytics(book));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <DealAnalytics programmeId="prog-1" selectedNodeId={null} />
    </QueryClientProvider>,
  );
}

describe('Upcoming retro purchase', () => {
  afterEach(() => {
    cleanup();
    getDealAnalytics.mockReset();
  });

  it('shows what is bought and what it costs, and opens the layer in a new window', async () => {
    renderAnalytics();

    const purchase = await screen.findByRole('region', { name: 'Upcoming retro purchase' });
    expect(purchase.textContent).toContain('What it costs');
    expect(purchase.textContent).toContain('$12.00m');
    expect(purchase.textContent).toContain('Extra recovery');
    expect(purchase.textContent).toContain('$4.00m');
    expect(purchase.textContent).toContain('Whole-Account Aggregate UNL Retro XL');
    expect(purchase.textContent).toContain('$3.00 of premium for each $1 of expected loss');
    expect(purchase.textContent).toContain('Profit is below this cost');
    expect(screen.queryByRole('columnheader', { name: 'Cost per EL' })).toBeNull();
    expect(screen.queryByRole('columnheader', { name: 'Added EL 100%' })).toBeNull();
    expect(screen.queryByRole('columnheader', { name: 'Cost 100%' })).toBeNull();

    const bought = screen.getByTestId('retro-cover-link-agg') as HTMLAnchorElement;
    expect(bought.getAttribute('href')).toBe('/prog-syn-038/contracts/layers');
    expect(bought.target).toBe('_blank');
    expect(bought.rel).toBe('noopener');
    expect(bought.textContent).toContain('Whole-Account Aggregate UNL Retro XL');
    expect(bought.getAttribute('aria-label')).toBe('Open Whole-Acct Agg Retro on Whole-Account Aggregate UNL Retro XL');

    const written = screen.getByTestId('deal-layer-link-lyr') as HTMLAnchorElement;
    expect(written.getAttribute('href')).toBe('/prog-1/contracts/layers');
    expect(written.target).toBe('_blank');
    expect(written.rel).toBe('noopener');

    fireEvent.change(screen.getByLabelText('Share aggregation'), { target: { value: 'full' } });
    await waitFor(() => expect(purchase.textContent).toContain('$30.00m'));
    expect(purchase.textContent).toContain('$10.00m');
    expect(purchase.textContent).toContain('Profit covers this cost');
    expect(purchase.textContent).toContain('100% of each layer');
  });

  it('names the programme the layer link opens', async () => {
    renderAnalytics(
      horizon({
        covers: [cover({ programmeId: 'home', programmeName: 'Layer Home', layerName: 'Quoted Agg' })],
      }),
    );

    const bought = (await screen.findByTestId('retro-cover-link-agg')) as HTMLAnchorElement;
    expect(bought.getAttribute('href')).toBe('/home/contracts/layers');
    expect(bought.textContent).toContain('Layer Home');
    expect(bought.textContent).toContain('Quoted Agg');
    expect(bought.getAttribute('aria-label')).toBe('Open Quoted Agg on Layer Home');
  });

  it('leaves the cost blank when the layer has no premium', async () => {
    renderAnalytics(
      horizon({
        outwardsCostFull: null,
        outwardsCostLine: null,
        accretiveFull: null,
        accretiveLine: null,
        covers: [cover({ costPerEl: null, costFull: null, costLine: null })],
        layers: [
          {
            layerId: 'lyr',
            layerName: '1st Cat XL',
            profitFull: 70,
            profitLine: 28,
            addedElFull: 10,
            addedElLine: 4,
            retroCostFull: null,
            retroCostLine: null,
            accretiveFull: null,
            accretiveLine: null,
          },
        ],
      }),
    );

    const purchase = await screen.findByRole('region', { name: 'Upcoming retro purchase' });
    expect(purchase.textContent).toContain('No premium on this layer, so the cost is blank.');
    expect(purchase.textContent).toContain('No price on the retro');
    expect(purchase.textContent).toContain('—');
    const bought = screen.getByTestId('retro-cover-link-agg') as HTMLAnchorElement;
    expect(bought.getAttribute('href')).toBe('/prog-syn-038/contracts/layers');
    expect(bought.target).toBe('_blank');
    expect(bought.rel).toBe('noopener');
  });

  it('says when there is no open retro to buy', async () => {
    renderAnalytics(
      horizon({
        outwardsCostFull: null,
        outwardsCostLine: null,
        addedElFull: 0,
        addedElLine: 0,
        accretiveFull: null,
        accretiveLine: null,
        covers: [],
        layers: [],
      }),
    );

    expect((await screen.findByTestId('deal-retro-covers')).textContent).toContain('No open retro layer on this book.');
    expect(screen.queryByRole('link', { name: /new window/ })).toBeNull();
  });

  it('shows in-place retro eligibility and saves a toggle', async () => {
    const updateContract = vi.mocked(api.updateContract);
    updateContract.mockResolvedValue({} as never);
    getDealAnalytics.mockResolvedValue({
      ...analytics(),
      retroEligible: true,
      retroEligibilityApplies: true,
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DealAnalytics programmeId="prog-1" selectedNodeId={null} />
      </QueryClientProvider>,
    );

    const box = (await screen.findByTestId('retro-eligible-toggle')) as HTMLInputElement;
    expect(box.checked).toBe(true);
    expect(screen.getByTestId('retro-eligible-note').textContent).toContain(
      'With Deal net re-prices in-place UNL retro that includes this programme.',
    );

    fireEvent.click(box);
    await waitFor(() => expect(updateContract).toHaveBeenCalledWith('prog-1', { retroEligible: false }));
  });

  it('hides in-place retro eligibility for an outwards hedge', async () => {
    getDealAnalytics.mockResolvedValue({
      ...analytics(),
      retroEligible: false,
      retroEligibilityApplies: false,
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DealAnalytics programmeId="prog-1" selectedNodeId={null} />
      </QueryClientProvider>,
    );

    await screen.findByTestId('deal-analytics');
    expect(screen.queryByTestId('retro-eligible-toggle')).toBeNull();
  });
});
