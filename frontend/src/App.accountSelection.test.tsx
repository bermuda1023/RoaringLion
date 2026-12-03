// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ProgrammeDeal } from './types/contracts';
import {
  ACCOUNT_SELECTION_KEY,
  BOOK_SELECTION_KEY,
  FUND_SELECTION_KEY,
  LAST_PAGE_KEY,
  openProgrammeId,
} from './utils/browserSelection';

const selectionKeys = [ACCOUNT_SELECTION_KEY, BOOK_SELECTION_KEY, FUND_SELECTION_KEY, LAST_PAGE_KEY];

function programme(programmeId: string, cedentName: string): ProgrammeDeal {
  return {
    programmeId,
    cedentName,
    programmeName: `${cedentName} tower`,
    treatyYear: 2027,
    renewalPeriod: 'J27',
    office: 'BDA',
    underwriter: 'Lead',
    broker: 'Broker A',
    status: 'BOUND',
    direction: 'ASSUMED',
    structure: 'OCC_XL',
    instrument: 'UNL',
    currency: 'USD',
    simSetId: 'sim-1',
    upliftSet: { upliftSetId: 'u', name: 'u', version: 1, rules: [], contentHash: 'h' },
    graph: {
      graphId: `g-${programmeId}`,
      name: cedentName,
      version: 1,
      currency: 'USD',
      nodes: [],
      edges: [],
      contentHash: 'h',
    },
    writtenLine: 1,
    signedLine: 1,
    depositPremium: 1,
    limit: 10,
    rol: 0.1,
    collateralRequired: 10,
    regionPerils: ['US-FL-WS'],
  };
}

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('openProgrammeId', () => {
  it('stays empty until a click, and does not fall back to the first row', () => {
    const rows = [{ programmeId: 'prog-api-default' }, { programmeId: 'prog-other' }];
    expect(openProgrammeId(rows, null)).toBe('');
    expect(openProgrammeId(rows, 'prog-deleted')).toBe('');
    expect(openProgrammeId(rows, 'prog-other')).toBe('prog-other');
    expect(openProgrammeId([], 'prog-other')).toBe('');
  });
});

describe('opening the app', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    window.location.hash = '';
  });

  it('does not read or write the account-selection key', async () => {
    const rememberedId = 'prog-remembered-account';
    for (const key of selectionKeys) {
      localStorage.setItem(key, rememberedId);
      sessionStorage.setItem(key, rememberedId);
    }

    const storageReads: string[] = [];
    const storageWrites: string[] = [];
    const origGet = Storage.prototype.getItem;
    const origSet = Storage.prototype.setItem;
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function (this: Storage, key: string) {
      storageReads.push(key);
      return origGet.call(this, key);
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      storageWrites.push(key);
      return origSet.call(this, key, value);
    });

    const idbOpens: string[] = [];
    if (typeof indexedDB !== 'undefined' && typeof indexedDB.open === 'function') {
      const open = indexedDB.open.bind(indexedDB);
      vi.spyOn(indexedDB, 'open').mockImplementation((name: string, version?: number) => {
        idbOpens.push(String(name));
        return open(name, version);
      });
    }

    const apiDefault = programme('prog-api-default', 'Harbour Mutual');
    const remembered = programme(rememberedId, 'Remembered Account');
    const farmers = programme('prog-farmers-us-27', 'Farmers Group');

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/health')) return jsonResponse({ status: 'ok', programmesLoaded: 3 });
        if (url.includes('/related')) {
          return jsonResponse(
            [apiDefault, remembered, farmers].map((row) => ({
              programmeId: row.programmeId,
              cedentName: row.cedentName,
              programmeName: row.programmeName,
              treatyYear: row.treatyYear,
              renewalPeriod: row.renewalPeriod,
              status: row.status,
            })),
          );
        }
        if (url.endsWith('/api/programmes') || url.includes('/api/programmes?')) {
          return jsonResponse([apiDefault, remembered, farmers]);
        }
        if (url.includes('/evaluate')) return jsonResponse({ views: { UNADJUSTED: [], ADJUSTED: [] } });
        return jsonResponse([]);
      }),
    );

    class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', ResizeObserver);
    window.location.hash = '';

    const { App } = await import('./App');
    const renderApp = () => {
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      return render(
        <QueryClientProvider client={queryClient}>
          <App />
        </QueryClientProvider>,
      );
    };
    const { unmount } = renderApp();

    expect(await screen.findByTestId('programme-chooser')).toBeTruthy();
    expect(screen.queryByLabelText('Linked programmes')).toBeNull();
    expect(screen.queryByText(/Programme/)).toBeTruthy();

    fireEvent.click(await screen.findByRole('button', { name: /Remembered Account/ }));
    const linked = (await screen.findByLabelText('Linked programmes')) as HTMLSelectElement;
    await waitFor(() => expect(linked.value).toBe(rememberedId));
    expect(screen.queryByTestId('programme-chooser')).toBeNull();

    unmount();
    renderApp();
    expect(await screen.findByTestId('programme-chooser')).toBeTruthy();
    expect(screen.queryByLabelText('Linked programmes')).toBeNull();

    for (const key of selectionKeys) {
      expect(storageReads).not.toContain(key);
      expect(storageWrites).not.toContain(key);
      expect(idbOpens).not.toContain(key);
    }
    expect(origGet.call(localStorage, ACCOUNT_SELECTION_KEY)).toBe(rememberedId);
    expect(origGet.call(sessionStorage, ACCOUNT_SELECTION_KEY)).toBe(rememberedId);
  });
});
