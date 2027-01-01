// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as apiClient from '../api/client';
import { MasterCatalogCard } from './MasterCatalogCard';

const NOTE = 'The event ids of this table follow a rule. It has its own years in the book.';

function show(bookViews?: { simSetId: string; yearsNote?: string }[]) {
  vi.spyOn(apiClient, 'fetchJson').mockResolvedValue({
    masterCatalogVendor: 'RMS',
    masterCatalogId: '',
    defaultOverlapRho: 0.7,
    perilRegionRho: {},
    resolvedMasterSimSetId: 'sim-m',
    resolvedMasterCatalogId: 'cat',
    availableMasters: [],
    bookViews,
  } as never);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MasterCatalogCard />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('tables that could not be matched to another catalogue', () => {
  it('names them with the reason', async () => {
    show([{ simSetId: 'sim-a', yearsNote: NOTE }, { simSetId: 'sim-b' }, { simSetId: 'sim-c', yearsNote: NOTE }]);
    const box = await screen.findByTestId('master-catalog-own-years');
    expect(box.textContent).toContain(NOTE);
    expect(box.textContent).toContain('Tables: sim-a, sim-c.');
    expect(box.textContent).not.toContain('sim-b');
  });

  it('says nothing when there are none, or when the server sends no list', async () => {
    show([{ simSetId: 'sim-b' }]);
    await screen.findByTestId('master-catalog-card');
    expect(screen.queryByTestId('master-catalog-own-years')).toBeNull();
    cleanup();
    show(undefined);
    await screen.findByTestId('master-catalog-card');
    expect(screen.queryByTestId('master-catalog-own-years')).toBeNull();
  });
});
