// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BurnAndClaims } from './BurnAndClaims';

describe('BurnAndClaims per-deal behaviour', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('scopes claims pull strictly to programmeId, uses exact client year span for burn cost, and imports via atomic batch', async () => {
    const calls: { url: string; method: string; body: any }[] = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        calls.push({ url, method, body });

        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              programmeName: 'US Wind Occ + Agg Tower',
              currency: 'USD',
              startYear: body?.startYear ?? 1990,
              endYear: body?.endYear ?? 2025,
              numYears: (body?.endYear ?? 2025) - (body?.startYear ?? 1990) + 1,
              averageAnnualBurnM: 12.5,
              exLargestBurnM: 8.0,
              burningCostRatePct: 14.7,
              modelledElM: 10.2,
              credibilityBlendedElM: 10.9,
              recommendedTechnicalRolPct: 19.5,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/intake/claims/pull')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              cedentName: 'Farmers Group',
              documentsScanned: 1,
              claims: [
                {
                  occurrenceDate: '2017-09-10',
                  year: 2017,
                  amountM: 62.0,
                  currency: 'USD',
                  perilCause: 'Windstorm',
                  regionPerilKey: 'US-FL-WS',
                  description: 'Hurricane Irma',
                  sourceFilename: 'farmers_loss_run.xlsx',
                  confidence: 0.9,
                },
                {
                  occurrenceDate: '2022-09-28',
                  year: 2022,
                  amountM: 85.5,
                  currency: 'USD',
                  perilCause: 'Windstorm',
                  regionPerilKey: 'US-FL-WS',
                  description: 'Hurricane Ian',
                  sourceFilename: 'farmers_loss_run.xlsx',
                  confidence: 0.9,
                },
              ],
              documents: [
                {
                  draftId: 'sub-1',
                  filename: 'farmers_loss_run.xlsx',
                  fileType: 'EXCEL',
                  status: 'EXTRACTED',
                  claimsCount: 2,
                  warnings: [],
                },
              ],
              errors: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/claims/import-batch')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              importedCount: 2,
              skippedCount: 0,
              claims: [],
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-farmers-us-27',
            cedentName: 'Farmers Group',
            programmeName: 'US Wind Occ + Agg Tower',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );

    // 1. Pull claims sends ONLY programmeId (never cedentName)
    fireEvent.click(screen.getByRole('button', { name: 'Pull Claims from Submissions' }));
    await screen.findByText('Hurricane Ian');
    const pullCall = calls.find((c) => c.url.includes('/api/intake/claims/pull'))!;
    expect(pullCall.body).toEqual({ programmeId: 'prog-farmers-us-27' });

    // 2. Trend & Push Through Deal Layers uses exact client claim span (2017–2022, NOT padded 1990–2025)
    fireEvent.click(screen.getByRole('button', { name: /Trend & Push Through Deal Layers/ }));
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      expect(burnCalls.length).toBeGreaterThanOrEqual(2);
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.startYear).toBe(2017);
      expect(latest.body.endYear).toBe(2022);
      expect(latest.body.customOwnHistory).toHaveLength(2);
    });

    // 3. Import to Claims Ledger sends a single atomic batch request
    fireEvent.click(screen.getByRole('button', { name: 'Import to Claims Ledger' }));
    expect(await screen.findByText(/Imported 2 extracted claims/)).toBeTruthy();
    const batchCalls = calls.filter((c) => c.url.includes('/api/claims/import-batch'));
    expect(batchCalls).toHaveLength(1);
    expect(batchCalls[0].body.programmeId).toBe('prog-farmers-us-27');
    expect(batchCalls[0].body.claims).toHaveLength(2);
  });
});
