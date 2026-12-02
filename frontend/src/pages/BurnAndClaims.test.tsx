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

  it('supports PCS mapping & manual override, adjustable year range, override loss precedence, and yearly exposure trending', async () => {
    const calls: { url: string; method: string; body: any }[] = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        calls.push({ url, method, body });

        if (url.includes('/api/pcs/events')) {
          return new Response(
            JSON.stringify({
              catalogSize: 2,
              events: [
                {
                  pcsSerial: 'PCS 2258',
                  eventName: 'Hurricane Ian',
                  startDate: '2022-09-28',
                  year: 2022,
                  peril: 'Hurricane / Tropical Storm',
                  states: ['FL'],
                  industryLossM: 54500.0,
                  aliases: ['Ian'],
                },
                {
                  pcsSerial: 'PCS 2451',
                  eventName: 'Hurricane Milton',
                  startDate: '2024-10-09',
                  year: 2024,
                  peril: 'Hurricane / Tropical Storm',
                  states: ['FL'],
                  industryLossM: 26000.0,
                  aliases: ['Milton'],
                },
              ],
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
                  occurrenceDate: '2022-09-28',
                  year: 2022,
                  amountM: 85.5,
                  currency: 'USD',
                  perilCause: 'Windstorm',
                  regionPerilKey: 'US-FL-WS',
                  description: 'Hurricane Ian FL',
                  sourceFilename: 'farmers_pack.xlsx',
                  confidence: 0.92,
                  pcsMatch: {
                    pcsSerial: 'PCS 2258',
                    eventName: 'Hurricane Ian',
                    eventDate: '2022-09-28',
                    year: 2022,
                    peril: 'Hurricane / Tropical Storm',
                    states: ['FL'],
                    industryLossM: 54500.0,
                    confidence: 0.96,
                    matchMethod: 'DETERMINISTIC',
                    rationale: "date within 0d (2022-09-28); name match 'Ian'",
                    confirmed: false,
                  },
                },
              ],
              exposureHistory: [
                { year: 2020, policyCount: 25000, premiumM: 60.0, tivM: 12000.0 },
                { year: 2022, policyCount: 37500, premiumM: 90.0, tivM: 18000.0 },
                { year: 2024, policyCount: 50000, premiumM: 120.0, tivM: 24000.0 },
              ],
              documents: [
                {
                  draftId: 'sub-2',
                  filename: 'farmers_pack.xlsx',
                  fileType: 'EXCEL',
                  status: 'EXTRACTED',
                  claimsCount: 1,
                  exposureRowsCount: 3,
                  warnings: [],
                },
              ],
              errors: [],
            }),
            { status: 200 },
          );
        }

        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              programmeName: 'US Wind Occ + Agg Tower',
              currency: 'USD',
              startYear: body?.startYear ?? 1990,
              endYear: body?.endYear ?? 2025,
              numYears: (body?.endYear ?? 2025) - (body?.startYear ?? 1990) + 1,
              averageAnnualBurnM: 14.0,
              exLargestBurnM: 9.0,
              burningCostRatePct: 16.0,
              modelledElM: 10.2,
              credibilityBlendedElM: 11.3,
              recommendedTechnicalRolPct: 20.1,
              yearlyRows: [
                {
                  year: 2022,
                  eventsCount: 1,
                  exposureFactor: 1.3333,
                  rawGroundUp: 110.0,
                  trendedGroundUp: 146.67,
                  cededLoss: 45.0,
                  ripDue: 4.5,
                  burningCostRatePct: 45.0,
                },
              ],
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

    // 1. Pull claims & exposure history
    fireEvent.click(screen.getByRole('button', { name: 'Pull Claims from Submissions' }));
    await screen.findByText('PCS 2258');

    // Exposure table auto-populated and auto-selected TIV basis with 2.000× for 2020 vs 2024
    expect((screen.getByLabelText('Exposure Trend Basis') as HTMLSelectElement).value).toBe('TIV');
    expect(screen.getByText('2.000×')).toBeTruthy();

    // 2. Manual PCS override via dropdown
    const pcsSelect = screen.getByLabelText('PCS event for Hurricane Ian FL') as HTMLSelectElement;
    fireEvent.change(pcsSelect, { target: { value: 'PCS 2451' } });
    expect(await screen.findByText('PCS 2451')).toBeTruthy();

    // 3. Push extracted history -> sets start/end year to 2022..2022 and passes TIV exposure factors
    fireEvent.click(screen.getByRole('button', { name: /Trend & Push Through Deal Layers/ }));
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.startYear).toBe(2022);
      expect(latest.body.endYear).toBe(2022);
      expect(latest.body.exposureTrendBasis).toBe('TIV');
      expect(latest.body.yearlyExposureFactors).toHaveLength(3);
    });

    // 4. Enter Override Loss ($M) -> immediately recalculates with overrideLoss=110 while reported stays 85.5
    const overrideInput = screen.getByLabelText('Override loss for Hurricane Ian FL');
    fireEvent.change(overrideInput, { target: { value: '110' } });
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.customOwnHistory[0].groundUpLoss).toBe(85.5);
      expect(latest.body.customOwnHistory[0].overrideLoss).toBe(110);
    });

    // 5. Adjust Start Year & End Year controls -> immediately recalculates burn window
    fireEvent.change(screen.getByLabelText('Start Year'), { target: { value: '2018' } });
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.startYear).toBe(2018);
      expect(latest.body.endYear).toBe(2022);
    });

    fireEvent.change(screen.getByLabelText('End Year'), { target: { value: '2024' } });
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.startYear).toBe(2018);
      expect(latest.body.endYear).toBe(2024);
    });

    // 6. Switch exposure trend basis -> recalculates with PREMIUM basis
    fireEvent.change(screen.getByLabelText('Exposure Trend Basis'), { target: { value: 'PREMIUM' } });
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.exposureTrendBasis).toBe('PREMIUM');
    });

    // 7. Editing an exposure field immediately triggers burn recalculation (Bugbot #6)
    const beforeEditCount = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate')).length;
    fireEvent.change(screen.getByLabelText('Premium for 2020'), { target: { value: '80' } });
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      expect(burnCalls.length).toBeGreaterThan(beforeEditCount);
      const latest = burnCalls[burnCalls.length - 1];
      const row2020 = latest.body.yearlyExposureFactors.find((r: any) => r.year === 2020);
      expect(row2020.premiumM).toBe(80);
    });

    // 8. Entering customFactor=0 while basis is PREMIUM omits customFactor instead of sending invalid 0 (Bugbot #5)
    const beforeCustomZero = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate')).length;
    fireEvent.change(screen.getByLabelText('Custom factor for 2020'), { target: { value: '0' } });
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      expect(burnCalls.length).toBeGreaterThan(beforeCustomZero);
      const latest = burnCalls[burnCalls.length - 1];
      const row2020 = latest.body.yearlyExposureFactors.find((r: any) => r.year === 2020);
      expect(row2020.customFactor).toBeUndefined();
    });
  });
});
