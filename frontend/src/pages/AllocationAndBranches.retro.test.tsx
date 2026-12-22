// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AllocationAndBranches } from './AllocationAndBranches';

const fetchJson = vi.hoisted(() => vi.fn());
const postJson = vi.hoisted(() => vi.fn(async (): Promise<Record<string, unknown>> => ({ waterfall: {}, layers: [], retroCostConservationError: 0 })));

vi.mock('../api/client', () => ({
  fetchJson,
  postJson,
}));

vi.mock('../components/RetroMarketCurveChart', () => ({
  RetroMarketCurveChart: ({
    title,
    points,
    onChange,
  }: {
    title: string;
    points: { lolPct: number; rolPct: number }[];
    onChange: (next: { lolPct: number; rolPct: number }[]) => void;
  }) => (
    <div>
      <div>{title}</div>
      <pre data-testid={`curve-${title}`}>{JSON.stringify(points)}</pre>
      <button type="button" onClick={() => onChange([{ lolPct: 8, rolPct: 13 }, { lolPct: 42, rolPct: 50 }])}>
        drag {title}
      </button>
    </div>
  ),
}));

const serverCurves = {
  bookId: 'fund-main-j27',
  aggregate: [
    { lolPct: 5, rolPct: 6 },
    { lolPct: 50, rolPct: 45 },
  ],
  occurrence: [
    { lolPct: 5, rolPct: 11 },
    { lolPct: 40, rolPct: 48 },
  ],
};

describe('Retro market curves', () => {
  beforeEach(() => {
    localStorage.clear();
    fetchJson.mockReset();
    postJson.mockClear();
  });

  afterEach(() => {
    cleanup();
  });

  it('hides Aggregate XL and shows the Catastrophe XL chart', async () => {
    fetchJson.mockImplementation(async (url: string) => (String(url).includes('retro-market-curves') ? serverCurves : []));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AllocationAndBranches />
      </QueryClientProvider>,
    );
    expect(await screen.findByText('Catastrophe XL')).toBeTruthy();
    expect(screen.queryByText('Aggregate XL')).toBeNull();
    expect(screen.getByText(/No inwards retro layers priced yet/)).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Fit curve to points' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('fits the Catastrophe XL curve to inwards retro points and saves it', async () => {
    const deals = {
      bookId: 'fund-main-j27',
      points: [
        {
          programmeId: 'prog-a',
          programmeName: 'Alpha Retro',
          layerId: 'lyr-a',
          layerName: 'Low',
          status: 'QUOTED',
          unadjustedLolPct: 4,
          quotedRolPct: 12,
        },
        {
          programmeId: 'prog-b',
          programmeName: 'Beta Retro',
          layerId: 'lyr-b',
          layerName: 'High',
          status: 'BOUND',
          unadjustedLolPct: 14,
          quotedRolPct: 28,
        },
      ],
    };
    fetchJson.mockImplementation(async (url: string, init?: RequestInit) => {
      if (String(url).includes('inwards-retro-points')) return deals;
      if (String(url).includes('/api/books/fund-main-j27/retro-market-curves')) {
        if (init?.method === 'PUT') return { bookId: 'fund-main-j27', ...JSON.parse(String(init.body)) };
        return serverCurves;
      }
      return [];
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AllocationAndBranches />
      </QueryClientProvider>,
    );
    const fit = await screen.findByRole('button', { name: 'Fit curve to points' });
    expect((fit as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText(/No inwards retro layers priced yet/)).toBeNull();
    fireEvent.click(fit);
    await waitFor(() => {
      const puts = fetchJson.mock.calls.filter((call) => call[1]?.method === 'PUT');
      expect(puts).toHaveLength(1);
      const body = JSON.parse(String(puts[0][1].body));
      expect(body.aggregate[0].rolPct).toBe(6);
      expect(body.occurrence.length).toBeGreaterThanOrEqual(2);
      for (const point of body.occurrence) {
        expect(point.lolPct).toBeGreaterThanOrEqual(2);
        expect(point.lolPct).toBeLessThanOrEqual(20);
        expect(point.rolPct).toBeGreaterThanOrEqual(5);
        expect(point.rolPct).toBeLessThanOrEqual(40);
      }
    });
  });

  it('loads the Cat XL chart from the book on the server instead of localStorage', async () => {
    localStorage.setItem(
      'roaringlion.retroMarketCurves',
      JSON.stringify({
        aggregate: [{ lolPct: 1, rolPct: 2 }],
        occurrence: [{ lolPct: 3, rolPct: 99 }],
      }),
    );
    fetchJson.mockImplementation(async (url: string, init?: RequestInit) => {
      if (String(url).includes('/api/books/fund-main-j27/retro-market-curves')) {
        if (init?.method === 'PUT') return { bookId: 'fund-main-j27', ...JSON.parse(String(init.body)) };
        return serverCurves;
      }
      return [];
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AllocationAndBranches />
      </QueryClientProvider>,
    );

    const cat = await screen.findByTestId('curve-Catastrophe XL');
    expect(cat.textContent).toContain('"rolPct":11');
    expect(cat.textContent).not.toContain('99');
    expect(localStorage.getItem('roaringlion.retroMarketCurves')).toContain('99');

    fireEvent.click(screen.getByRole('button', { name: 'drag Catastrophe XL' }));
    await waitFor(() => {
      const puts = fetchJson.mock.calls.filter((call) => call[1]?.method === 'PUT');
      expect(puts).toHaveLength(1);
      expect(String(puts[0][0])).toBe('/api/books/fund-main-j27/retro-market-curves');
      const body = JSON.parse(String(puts[0][1].body));
      expect(body.occurrence[0]).toEqual({ lolPct: 8, rolPct: 13 });
      expect(body.aggregate[0].rolPct).toBe(6);
    });
    expect(localStorage.getItem('roaringlion.retroMarketCurves')).toContain('99');
    expect(screen.getByTestId('curve-Catastrophe XL').textContent).toContain('"rolPct":13');
  });

  it('does not offer a drag until the book curve has loaded', async () => {
    let release: (value: unknown) => void = () => undefined;
    fetchJson.mockImplementation(async (url: string, init?: RequestInit) => {
      if (String(url).includes('/api/books/fund-main-j27/retro-market-curves')) {
        if (init?.method === 'PUT') return { bookId: 'fund-main-j27', ...JSON.parse(String(init.body)) };
        return new Promise((resolve) => {
          release = resolve;
        });
      }
      return [];
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AllocationAndBranches />
      </QueryClientProvider>,
    );

    expect(screen.queryByRole('button', { name: 'drag Catastrophe XL' })).toBeNull();
    expect(screen.getByText(/Loading the chart saved on this book/)).toBeTruthy();
    release(serverCurves);
    await screen.findByTestId('curve-Catastrophe XL');
    fireEvent.click(screen.getByRole('button', { name: 'drag Catastrophe XL' }));
    await waitFor(() => {
      const puts = fetchJson.mock.calls.filter((call) => call[1]?.method === 'PUT');
      expect(puts).toHaveLength(1);
      const body = JSON.parse(String(puts[0][1].body));
      expect(body.aggregate[0].rolPct).toBe(6);
      expect(body.occurrence[0]).toEqual({ lolPct: 8, rolPct: 13 });
    });
  });

  it('does not save the built-in curve when the book curve fails to load', async () => {
    fetchJson.mockImplementation(async (url: string) => {
      if (String(url).includes('retro-market-curves')) throw new Error('curve store down');
      return [];
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AllocationAndBranches />
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/curve store down/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'drag Catastrophe XL' })).toBeNull();
    expect(fetchJson.mock.calls.filter((call) => call[1]?.method === 'PUT')).toHaveLength(0);
  });

  it('shows recovery above layer losses only when the overlay surplus is not zero', async () => {
    fetchJson.mockImplementation(async (url: string) => (String(url).includes('retro-market-curves') ? serverCurves : []));
    const waterfall = {
      grossMeanRocPct: 1,
      netMeanRocPct: 1,
      netEffectiveIrrPct: 1,
      expectedTrappedCollateral: 0,
      grossTvar250: 1,
      netTvar250: 1,
      expectedNetProfit: 1,
    };
    const layer = {
      programmeId: 'long',
      layerId: 'xl',
      cedentName: 'Cedent',
      layerName: 'XL',
      grossCotvar250: 1,
      grossMrocPct: 1,
      allocatedRetroCost: 0,
      allocatedRetroRecovery: 0,
      retroTvarRelief: 0,
      netCotvar250: 1,
      netMrocPct: 1,
    };
    postJson.mockResolvedValueOnce({
      waterfall,
      layers: [layer],
      retroCostConservationError: 0,
      recoveryAboveLayerLosses: {
        expectedRecovery: 25,
        netExpectedLoss: -25,
        cotvarNote: 'Co-TVaR is blank.',
      },
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AllocationAndBranches />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Compute Gross vs Net' }));
    expect(await screen.findByText('Recovery above layer losses')).toBeTruthy();
    expect(screen.getByText(/overlay recovery that no assumed layer absorbs/)).toBeTruthy();

    postJson.mockResolvedValueOnce({
      waterfall,
      layers: [layer],
      retroCostConservationError: 0,
      recoveryAboveLayerLosses: { expectedRecovery: 0, netExpectedLoss: 0, cotvarNote: 'Co-TVaR is blank.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Compute Gross vs Net' }));
    await waitFor(() => expect(screen.queryByText('Recovery above layer losses')).toBeNull());
  });
});
