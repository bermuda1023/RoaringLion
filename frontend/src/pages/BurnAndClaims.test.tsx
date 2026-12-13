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

  it('enters name, PCS, region and peril, and shows last-year ground-up only when a prior burn exists', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        if (url.includes('/api/burn-cost/region-perils')) {
          return new Response(
            JSON.stringify({
              regionPerils: ['US-FL-WS', 'US-TX-WS', 'US-CA-EQ'],
              regions: ['US-CA', 'US-FL', 'US-TX'],
              perils: ['EQ', 'WS'],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/events')) {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27', events: [] }), { status: 200 });
        }
        if (url.includes('/api/burn-cost/evaluate')) {
          const events = Array.isArray(body?.events) ? body.events : [];
          const hasPrior = events.some((event: { pcsId?: string }) => !event.pcsId);
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              programmeName: 'US Wind Occ + Agg Tower',
              currency: 'USD',
              startYear: body?.startYear ?? 1990,
              endYear: body?.endYear ?? 2025,
              numYears: 1,
              averageAnnualBurnM: 12,
              exLargestBurnM: 8,
              burningCostRatePct: 10,
              modelledElM: 9,
              credibilityBlendedElM: 10,
              recommendedTechnicalRolPct: 15,
              hasPriorYearBurn: hasPrior,
              yearlyRows: [],
              eventRows: events.map((event: any) => ({
                year: event.year,
                eventName: event.eventName,
                pcsId: event.pcsId ?? null,
                pcsStatus: event.pcsId ? 'KNOWN' : 'UNMAPPED',
                region: event.region,
                peril: event.peril,
                industryLossM: event.industryLossM ?? null,
                exposureFactor: 1,
                rawGroundUp: event.groundUpLoss,
                trendedGroundUp: event.groundUpLoss,
                priorYearRawGroundUp: hasPrior ? (event.pcsId ? 100 : 40) : null,
                structureIncluded: event.peril === 'WS',
                cededLoss: event.peril === 'WS' ? 50 : 0,
              })),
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

    expect(screen.queryByRole('columnheader', { name: 'Last year raw GU ($M)' })).toBeNull();

    fireEvent.change(screen.getByLabelText('As-if event year'), { target: { value: '2022' } });
    fireEvent.change(screen.getByLabelText('As-if event name'), { target: { value: 'Hurricane Ian' } });
    fireEvent.change(screen.getByLabelText('As-if PCS id'), { target: { value: 'PCS 44' } });
    fireEvent.change(screen.getByLabelText('As-if region'), { target: { value: 'US-FL' } });
    fireEvent.change(screen.getByLabelText('As-if peril'), { target: { value: 'WS' } });
    fireEvent.change(screen.getByLabelText('As-if industry loss'), { target: { value: '1200' } });
    fireEvent.change(screen.getByLabelText('As-if raw ground-up'), { target: { value: '200' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add as-if event' }));
    fireEvent.click(screen.getByRole('button', { name: 'Run Burn Cost' }));

    expect(await screen.findByText('Known')).toBeTruthy();
    expect(screen.getAllByText('PCS 44').length).toBeGreaterThan(0);
    expect(screen.getByText('Included')).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'Last year raw GU ($M)' })).toBeNull();

    const fetchMock = vi.mocked(globalThis.fetch);
    const burnCalls = () =>
      fetchMock.mock.calls.filter((call) => String(call[0]).includes('/api/burn-cost/evaluate'));
    await waitFor(() => {
      const latest = burnCalls().at(-1);
      const init = latest?.[1] as RequestInit;
      const sent = JSON.parse(String(init.body));
      expect(sent.events).toEqual([
        {
          year: 2022,
          eventName: 'Hurricane Ian',
          region: 'US-FL',
          peril: 'WS',
          groundUpLoss: 200,
          pcsId: 'PCS 44',
          industryLossM: 1200,
        },
      ]);
    });

    fireEvent.change(screen.getByLabelText('As-if event year'), { target: { value: '2021' } });
    fireEvent.change(screen.getByLabelText('As-if event name'), { target: { value: 'Hail outbreak' } });
    fireEvent.change(screen.getByLabelText('As-if PCS id'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('As-if region'), { target: { value: 'US-TX' } });
    fireEvent.change(screen.getByLabelText('As-if peril'), { target: { value: 'WS' } });
    fireEvent.change(screen.getByLabelText('As-if industry loss'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('As-if raw ground-up'), { target: { value: '55' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add as-if event' }));

    fireEvent.change(screen.getByLabelText('As-if event name'), { target: { value: 'California Quake' } });
    fireEvent.change(screen.getByLabelText('As-if PCS id'), { target: { value: 'PCS 1' } });
    fireEvent.change(screen.getByLabelText('As-if region'), { target: { value: 'US-CA' } });
    fireEvent.change(screen.getByLabelText('As-if peril'), { target: { value: 'EQ' } });
    fireEvent.change(screen.getByLabelText('As-if raw ground-up'), { target: { value: '200' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add as-if event' }));
    fireEvent.click(screen.getByRole('button', { name: 'Run Burn Cost' }));

    expect(await screen.findByRole('columnheader', { name: 'Last year raw GU ($M)' })).toBeTruthy();
    expect(screen.getAllByText('$100.00m').length).toBeGreaterThan(0);
    expect(screen.getByText('$40.00m')).toBeTruthy();
    expect(screen.getByText('Unmapped')).toBeTruthy();
    expect(screen.getByText('Excluded')).toBeTruthy();
    await waitFor(() => {
      const latest = burnCalls().at(-1);
      const init = latest?.[1] as RequestInit;
      const sent = JSON.parse(String(init.body));
      expect(sent.events.map((event: { eventName: string; pcsId?: string; region: string; peril: string }) => ({
        eventName: event.eventName,
        pcsId: event.pcsId ?? null,
        region: event.region,
        peril: event.peril,
      }))).toEqual([
        { eventName: 'Hurricane Ian', pcsId: 'PCS 44', region: 'US-FL', peril: 'WS' },
        { eventName: 'Hail outbreak', pcsId: null, region: 'US-TX', peril: 'WS' },
        { eventName: 'California Quake', pcsId: 'PCS 1', region: 'US-CA', peril: 'EQ' },
      ]);
    });
  });

  it('omits manual events when the client loss run or the benchmark is requested', async () => {
    const calls: { url: string; body: any }[] = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        calls.push({ url, body });
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27', eventRows: [], hasPriorYearBurn: false }), { status: 200 });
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
                  description: 'Hurricane Ian',
                  sourceFilename: 'farmers_loss_run.xlsx',
                  confidence: 0.9,
                },
              ],
              documents: [],
              errors: [],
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

    fireEvent.change(screen.getByLabelText('As-if event year'), { target: { value: '2022' } });
    fireEvent.change(screen.getByLabelText('As-if event name'), { target: { value: 'Hurricane Ian' } });
    fireEvent.change(screen.getByLabelText('As-if raw ground-up'), { target: { value: '100' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add as-if event' }));
    fireEvent.click(screen.getByRole('button', { name: 'Run Burn Cost' }));

    const burnBodies = () => calls.filter((call) => call.url.includes('/api/burn-cost/evaluate')).map((call) => call.body);
    await waitFor(() => {
      expect(burnBodies().at(-1).events).toHaveLength(1);
    });

    fireEvent.click(screen.getByRole('button', { name: 'Pull Claims from Submissions' }));
    await screen.findByRole('button', { name: /Trend & Push Through Deal Layers/ });
    fireEvent.click(screen.getByRole('button', { name: /Trend & Push Through Deal Layers/ }));
    await waitFor(() => {
      const latest = burnBodies().at(-1);
      expect(latest.customOwnHistory).toHaveLength(1);
      expect(latest.events).toBeUndefined();
    });
    expect(screen.getByText(/Client Loss Run/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Use Benchmark' }));
    await waitFor(() => {
      const latest = burnBodies().at(-1);
      expect(latest.events).toBeUndefined();
      expect(latest.customOwnHistory).toBeUndefined();
      expect(latest.startYear).toBe(1990);
      expect(latest.endYear).toBe(2025);
    });
    expect(screen.getByText(/Benchmark 1990/)).toBeTruthy();
  });

  it('polls a running scan, shows the extracted rows, and clears Scanning Submissions', async () => {
    let polls = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27', eventRows: [] }), { status: 200 });
        }
        if (url.includes('/api/intake/claims/pull') && method === 'POST') {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              state: 'RUNNING',
              completed: 0,
              total: 2,
              documentsScanned: 0,
              claims: [],
              documents: [],
              errors: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/intake/claims/pull')) {
          polls += 1;
          if (polls === 1) {
            return new Response(
              JSON.stringify({
                programmeId: 'prog-farmers-us-27',
                state: 'RUNNING',
                completed: 1,
                total: 2,
                documentsScanned: 0,
                claims: [],
                documents: [],
                errors: [],
              }),
              { status: 200 },
            );
          }
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              state: 'DONE',
              completed: 2,
              total: 2,
              documentsScanned: 1,
              claims: [
                {
                  occurrenceDate: '2022-09-28',
                  year: 2022,
                  amountM: 40,
                  currency: 'USD',
                  description: 'Hurricane Helene',
                  sourceFilename: 'amfam.pdf',
                  confidence: 0.9,
                },
              ],
              exposureHistory: [{ year: 2022, tivM: 1000 }],
              documents: [
                {
                  draftId: 'sub-9',
                  filename: 'amfam.pdf',
                  fileType: 'PDF',
                  status: 'EXTRACTED',
                  claimsCount: 1,
                  exposureRowsCount: 1,
                  warnings: [],
                },
              ],
              errors: [],
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-farmers-us-27',
            cedentName: 'American Family',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByTestId('pull-claims'));
    expect((await screen.findByTestId('pull-claims')).textContent).toMatch(/Scanning Submissions/);
    expect(await screen.findByText('Hurricane Helene')).toBeTruthy();
    expect(screen.getByTestId('claims-scan-notice').textContent).toMatch(/Extracted 1 claim and 1 exposure year/);
    const button = screen.getByTestId('pull-claims') as HTMLButtonElement;
    expect(button.textContent).toBe('Pull Claims from Submissions');
    expect(button.disabled).toBe(false);
    expect(polls).toBeGreaterThanOrEqual(2);
  });

  it('clears Scanning Submissions when the scan request fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27' }), { status: 200 });
        }
        if (url.includes('/api/intake/claims/pull')) {
          throw new TypeError('Failed to fetch');
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-farmers-us-27',
            cedentName: 'American Family',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByTestId('pull-claims'));
    expect(await screen.findByTestId('claims-scan-error')).toBeTruthy();
    expect(screen.getByTestId('claims-scan-error').textContent).toMatch(/Could not reach backend API|Failed to fetch/);
    const button = screen.getByTestId('pull-claims') as HTMLButtonElement;
    expect(button.textContent).toBe('Pull Claims from Submissions');
    expect(button.disabled).toBe(false);
  });

  it('reports an empty scan and a provider error without leaving the button busy', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27' }), { status: 200 });
        }
        if (url.includes('/api/intake/claims/pull')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              state: 'DONE',
              completed: 1,
              total: 1,
              documentsScanned: 1,
              claims: [],
              exposureHistory: [],
              documents: [
                {
                  filename: 'empty.pdf',
                  fileType: 'PDF',
                  status: 'NO_CLAIMS_FOUND',
                  claimsCount: 0,
                  exposureRowsCount: 0,
                  warnings: [],
                },
              ],
              errors: [],
              providerError: 'HTTP 429: rate limit',
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-farmers-us-27',
            cedentName: 'American Family',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByTestId('pull-claims'));
    expect(await screen.findByTestId('claims-scan-notice')).toBeTruthy();
    expect(screen.getByTestId('claims-scan-notice').textContent).toBe('No claims or exposure tables found.');
    expect(screen.getByTestId('claims-scan-error').textContent).toBe('HTTP 429: rate limit');
    const button = screen.getByTestId('pull-claims') as HTMLButtonElement;
    expect(button.textContent).toBe('Pull Claims from Submissions');
    expect(button.disabled).toBe(false);
  });

  it('clears Extracting when the loss-run upload fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27' }), { status: 200 });
        }
        if (url.includes('/api/intake/claims/extract')) {
          return new Response(JSON.stringify({ detail: 'Could not parse the loss run.' }), { status: 400 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-farmers-us-27',
            cedentName: 'American Family',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );
    const input = screen.getByTestId('upload-loss-run-input') as HTMLInputElement;
    const file = new File(['not a workbook'], 'loss.pdf', { type: 'application/pdf' });
    fireEvent.change(input, { target: { files: [file] } });
    expect(await screen.findByText('Could not parse the loss run.')).toBeTruthy();
    const button = screen.getByTestId('upload-loss-run') as HTMLButtonElement;
    expect(button.textContent).toBe('Upload Loss Run (Excel / PDF)');
    expect(button.disabled).toBe(false);
  });

  it('keeps polling a long picture read and shows which file is being read', async () => {
    vi.useFakeTimers();
    let polls = 0;
    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          const method = init?.method ?? 'GET';
          if (url.includes('/api/intake/claims/pull') && method === 'POST') {
            return new Response(
              JSON.stringify({
                state: 'RUNNING',
                completed: 0,
                total: 2,
                progress: 'Reading Company Update.pdf...',
                documentsScanned: 0,
                claims: [],
                exposureHistory: [],
                documents: [],
                errors: [],
              }),
              { status: 200 },
            );
          }
          if (url.includes('/api/intake/claims/pull')) {
            polls += 1;
            if (polls < 160) {
              return new Response(
                JSON.stringify({
                  state: 'RUNNING',
                  completed: 1,
                  total: 2,
                  progress: 'Reading Company Update.pdf...',
                  documentsScanned: 0,
                  claims: [],
                  exposureHistory: [],
                  documents: [],
                  errors: [],
                }),
                { status: 200 },
              );
            }
            return new Response(
              JSON.stringify({
                state: 'DONE',
                completed: 2,
                total: 2,
                progress: '',
                documentsScanned: 1,
                claims: [
                  {
                    occurrenceDate: '2024-09-27',
                    year: 2024,
                    amountM: 40,
                    currency: 'USD',
                    description: 'Hurricane Helene',
                    sourceFilename: 'Company Update.pdf',
                    confidence: 0.9,
                  },
                ],
                exposureHistory: [{ year: 2023, tivM: 10000, premiumM: 50, policyCount: 1200 }],
                documents: [],
                errors: [],
              }),
              { status: 200 },
            );
          }
          return new Response(JSON.stringify([]), { status: 200 });
        }),
      );
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
      render(
        <QueryClientProvider client={qc}>
          <BurnAndClaims
            programme={{
              programmeId: 'prog-farmers-us-27',
              cedentName: 'American Family',
              programmeName: 'US Wind',
              regionPerils: ['US-FL-WS'],
              currency: 'USD',
            }}
          />
        </QueryClientProvider>,
      );
      fireEvent.click(screen.getByTestId('pull-claims'));
      await vi.advanceTimersByTimeAsync(1);
      expect(screen.getByTestId('pull-claims').textContent).toMatch(/Reading Company Update\.pdf/);
      await vi.advanceTimersByTimeAsync(400 * 170);
      expect(polls).toBeGreaterThanOrEqual(160);
      expect(screen.getByText('Hurricane Helene')).toBeTruthy();
      const button = screen.getByTestId('pull-claims') as HTMLButtonElement;
      expect(button.textContent).toBe('Pull Claims from Submissions');
      expect(button.disabled).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('polls an uploaded picture until the platform finishes reading it', async () => {
    let polls = 0;
    let sawSignal = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (init?.signal) sawSignal = true;
        if (url.includes('/api/intake/claims/extract') && method === 'POST') {
          return new Response(
            JSON.stringify({
              state: 'RUNNING',
              jobId: 'upload-1',
              completed: 0,
              total: 1,
              progress: 'Reading Company Update.pdf...',
              documentsScanned: 0,
              claims: [],
              exposureHistory: [],
              documents: [],
              errors: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('jobId=upload-1')) {
          polls += 1;
          const done = polls >= 2;
          return new Response(
            JSON.stringify({
              state: done ? 'DONE' : 'RUNNING',
              jobId: 'upload-1',
              completed: done ? 1 : 0,
              total: 1,
              progress: done ? '' : 'Extracting claims & exposure with AI...',
              documentsScanned: done ? 1 : 0,
              claims: done
                ? [
                    {
                      year: 2024,
                      amountM: 40,
                      currency: 'USD',
                      description: 'Hurricane Helene',
                      sourceFilename: 'Company Update.pdf',
                      confidence: 0.9,
                    },
                  ]
                : [],
              exposureHistory: done ? [{ year: 2023, tivM: 10000 }] : [],
              documents: [],
              errors: [],
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-farmers-us-27',
            cedentName: 'American Family',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );
    const input = screen.getByTestId('upload-loss-run-input') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(['%PDF'], 'Company Update.pdf', { type: 'application/pdf' })] },
    });
    expect((await screen.findByTestId('upload-loss-run')).textContent).toMatch(/Reading Company Update\.pdf/);
    expect(await screen.findByText('Hurricane Helene')).toBeTruthy();
    expect(screen.getByTestId('claims-scan-notice').textContent).toMatch(/Extracted 1 claim and 1 exposure year/);
    const button = screen.getByTestId('upload-loss-run') as HTMLButtonElement;
    expect(button.textContent).toBe('Upload Loss Run (Excel / PDF)');
    expect(button.disabled).toBe(false);
    expect(sawSignal).toBe(false);
    expect(polls).toBeGreaterThanOrEqual(2);
  });
});
