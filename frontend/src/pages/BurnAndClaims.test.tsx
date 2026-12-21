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

    // 2. Trend & Push uses the earliest extracted year through the current calendar year.
    await waitFor(() => {
      expect(
        (screen.getByRole('button', { name: /Trend & Push Through Deal Layers/ }) as HTMLButtonElement).disabled,
      ).toBe(false);
    });
    fireEvent.click(screen.getByRole('button', { name: /Trend & Push Through Deal Layers/ }));
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      expect(burnCalls.length).toBeGreaterThanOrEqual(2);
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.startYear).toBe(2017);
      expect(latest.body.endYear).toBe(new Date().getFullYear());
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

    // 3. Push extracted history -> start year is the event year, end year is the current year, and TIV factors are sent
    fireEvent.click(screen.getByRole('button', { name: /Trend & Push Through Deal Layers/ }));
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.startYear).toBe(2022);
      expect(latest.body.endYear).toBe(new Date().getFullYear());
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
      expect(latest.body.endYear).toBe(new Date().getFullYear());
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
    fireEvent.doubleClick(screen.getByRole('button', { name: 'Premium for 2020' }));
    fireEvent.change(screen.getByLabelText('Premium for 2020'), { target: { value: '80' } });
    fireEvent.blur(screen.getByLabelText('Premium for 2020'));
    await waitFor(() => {
      const burnCalls = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate'));
      expect(burnCalls.length).toBeGreaterThan(beforeEditCount);
      const latest = burnCalls[burnCalls.length - 1];
      const row2020 = latest.body.yearlyExposureFactors.find((r: any) => r.year === 2020);
      expect(row2020.premiumM).toBe(80);
    });

    // 8. Entering customFactor=0 while basis is PREMIUM omits customFactor instead of sending invalid 0 (Bugbot #5)
    const beforeCustomZero = calls.filter((c) => c.url.includes('/api/burn-cost/evaluate')).length;
    fireEvent.doubleClick(screen.getByRole('button', { name: 'Custom factor for 2020' }));
    fireEvent.change(screen.getByLabelText('Custom factor for 2020'), { target: { value: '0' } });
    fireEvent.blur(screen.getByLabelText('Custom factor for 2020'));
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
    expect(screen.getByRole('button', { name: 'Edit burn event 2022 Hurricane Ian' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete burn event 2022 Hurricane Ian' })).toBeTruthy();
    expect(screen.getAllByText('PCS 44').length).toBeGreaterThan(0);
    expect(screen.queryByRole('columnheader', { name: 'Layer' })).toBeNull();
    expect(screen.queryByText('Included')).toBeNull();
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
    expect(screen.getAllByText('California Quake').length).toBeGreaterThan(0);
    expect(screen.queryByRole('columnheader', { name: 'Layer' })).toBeNull();
    expect(screen.queryByText('Excluded')).toBeNull();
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
    expect(screen.queryByRole('button', { name: 'Use Benchmark' })).toBeNull();
    expect(screen.queryByText(/Benchmark/)).toBeNull();
    expect(screen.queryByText(/Hurricane Andrew/)).toBeNull();
    expect(burnBodies().some((body) => body.events === undefined && body.customOwnHistory === undefined)).toBe(false);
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

  it('edits every live claim field, saves, deletes, and hides the Layer column', async () => {
    const calls: { url: string; method: string; body: any }[] = [];
    let ledger = [
      {
        claimId: 'clm-1',
        claimNo: 'CLM-100',
        programmeId: 'prog-farmers-us-27',
        eventName: 'Hurricane Irma',
        occurrenceDatetime: '2017-09-10T12:00:00Z',
        regionPerilKey: 'US-FL-WS',
        currency: 'USD',
        currentVersion: 1,
        latestStatus: 'ESTIMATE',
        latestGroundUpLoss: 62,
        versions: [
          { version: 1, status: 'ESTIMATE', groundUpLoss: 62, note: 'Initial', advisedAt: '2017-09-11T00:00:00Z' },
        ],
      },
    ];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        calls.push({ url, method, body });
        if (url.includes('/api/burn-cost/evaluate')) {
          const useHistory = Array.isArray(body?.customOwnHistory);
          const history = useHistory ? body.customOwnHistory : [];
          const eventRows = useHistory
            ? history.map((row: any) => ({
                year: row.year,
                eventName: row.eventName,
                pcsId: null,
                pcsStatus: 'UNMAPPED',
                region: 'US-FL',
                peril: 'WS',
                rawGroundUp: row.groundUpLoss,
                trendedGroundUp: row.groundUpLoss,
                structureIncluded: true,
                cededLoss: 1,
              }))
            : [
                {
                  year: 2017,
                  eventName: 'Shown Storm',
                  pcsId: null,
                  pcsStatus: 'UNMAPPED',
                  region: 'US-FL',
                  peril: 'WS',
                  rawGroundUp: 10,
                  trendedGroundUp: 11,
                  structureIncluded: true,
                  cededLoss: 4,
                },
              ];
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              startYear: body?.startYear ?? 1990,
              endYear: body?.endYear ?? 2025,
              numYears: 1,
              averageAnnualBurnM: history.length ? history[0].groundUpLoss : 10,
              eventRows,
              yearlyRows: [],
              hasPriorYearBurn: false,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/claims/clm-1') && (method === 'PUT' || method === 'PATCH')) {
          ledger = [
            {
              ...ledger[0],
              claimNo: body.claimNo,
              eventName: body.eventName,
              occurrenceDatetime: body.occurrenceDatetime,
              regionPerilKey: body.regionPerilKey,
              currency: body.currency,
              latestStatus: body.status,
              latestGroundUpLoss: body.groundUpLoss,
              currentVersion: 2,
              versions: [
                ledger[0].versions[0],
                { version: 2, status: body.status, groundUpLoss: body.groundUpLoss, note: body.note, advisedAt: '2018-09-14T00:00:00Z' },
              ],
            },
          ];
          return new Response(JSON.stringify(ledger[0]), { status: 200 });
        }
        if (url.includes('/api/claims/clm-1') && method === 'DELETE') {
          const removed = ledger[0];
          ledger = [];
          return new Response(JSON.stringify(removed), { status: 200 });
        }
        if (url.includes('/api/claims')) {
          return new Response(JSON.stringify(ledger), { status: 200 });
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
            cedentName: 'Farmers Group',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS', 'US-TX-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('Hurricane Irma')).toBeTruthy();
    expect(screen.queryByText('Shown Storm')).toBeNull();
    expect(screen.queryByText(/Hurricane Andrew/)).toBeNull();
    expect(screen.queryByRole('columnheader', { name: 'Layer' })).toBeNull();
    expect(screen.queryByText('Included')).toBeNull();
    expect(await screen.findByRole('button', { name: 'Edit burn event 2017 Hurricane Irma' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete burn event 2017 Hurricane Irma' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Edit burn event 2017 Hurricane Irma' }));
    fireEvent.change(screen.getByLabelText('Claim number for CLM-100'), { target: { value: 'CLM-200' } });
    fireEvent.change(screen.getByLabelText('Event for CLM-100'), { target: { value: 'Hurricane Edited' } });
    fireEvent.change(screen.getByLabelText('Occurrence date for CLM-100'), { target: { value: '2018-09-14' } });
    fireEvent.change(screen.getByLabelText('Region peril for CLM-100'), { target: { value: 'US-TX-WS' } });
    fireEvent.change(screen.getByLabelText('Status for CLM-100'), { target: { value: 'PAID' } });
    fireEvent.change(screen.getByLabelText('Ground-up loss for CLM-100'), { target: { value: '42.5' } });
    fireEvent.change(screen.getByLabelText('Currency for CLM-100'), { target: { value: 'EUR' } });
    fireEvent.change(screen.getByLabelText('Note for CLM-100'), { target: { value: 'Updated after bordereau' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save claim CLM-100' }));

    expect(await screen.findByTestId('claim-action-notice')).toHaveProperty('textContent', 'Saved claim CLM-200.');
    const saved = calls.filter((call) => call.method === 'PUT' && call.url.includes('/api/claims/clm-1'));
    expect(saved).toHaveLength(1);
    expect(saved[0].body).toEqual({
      claimNo: 'CLM-200',
      eventName: 'Hurricane Edited',
      occurrenceDatetime: '2018-09-14T12:00:00Z',
      regionPerilKey: 'US-TX-WS',
      currency: 'EUR',
      groundUpLoss: 42.5,
      status: 'PAID',
      note: 'Updated after bordereau',
    });
    await waitFor(() => {
      const burnCalls = calls.filter((call) => call.url.includes('/api/burn-cost/evaluate') && call.body?.customOwnHistory);
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.customOwnHistory).toEqual([
        {
          year: 2018,
          eventName: 'Hurricane Edited',
          occurrenceDatetime: '2018-09-14T12:00:00Z',
          regionPerilKey: 'US-TX-WS',
          groundUpLoss: 42.5,
          ldf: 1,
          sourceRef: 'claim:clm-1',
        },
      ]);
    });

    expect(await screen.findByRole('button', { name: 'Delete burn event 2018 Hurricane Edited' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Live Claims Ledger/ }));
    expect(await screen.findByRole('button', { name: 'Edit claim CLM-200' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete claim CLM-200' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Delete claim CLM-200' }));
    expect(await screen.findByText('Deleted claim CLM-200.')).toBeTruthy();
    expect(calls.some((call) => call.method === 'DELETE' && call.url.includes('/api/claims/clm-1'))).toBe(true);
    expect(screen.queryByText('CLM-200')).toBeNull();
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Pareto \/ GPD Curve Fitting \(0\)/ })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Historical Burn & Trending' }));
    expect(screen.queryByRole('columnheader', { name: 'Layer' })).toBeNull();
  });

  it('edits and deletes a historical loss-history row and persists the claim', async () => {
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
              eventRows: [
                {
                  year: 2022,
                  eventName: 'Shown Storm',
                  region: 'US-FL',
                  peril: 'WS',
                  rawGroundUp: 1,
                  trendedGroundUp: 1,
                  structureIncluded: true,
                  cededLoss: 0,
                },
              ],
              yearlyRows: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/intake/claims/pull')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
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
                  claimNo: 'CLM-IAN',
                  status: 'ESTIMATE',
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
        if (method === 'POST' && url.includes('/api/claims') && !url.includes('/api/claims/')) {
          return new Response(
            JSON.stringify({
              claimId: 'clm-hist',
              claimNo: body.claimNo,
              programmeId: body.programmeId,
              eventName: body.eventName,
              occurrenceDatetime: body.occurrenceDatetime,
              regionPerilKey: body.regionPerilKey,
              currency: body.currency,
              currentVersion: 1,
              latestStatus: body.status,
              latestGroundUpLoss: body.groundUpLoss,
              versions: [{ version: 1, status: body.status, groundUpLoss: body.groundUpLoss, note: body.note }],
            }),
            { status: 200 },
          );
        }
        if (method === 'DELETE' && url.includes('/api/claims/clm-hist')) {
          return new Response(JSON.stringify({ claimId: 'clm-hist', claimNo: 'CLM-HIST' }), { status: 200 });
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
            cedentName: 'Farmers Group',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS', 'US-TX-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('Shown Storm')).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'Layer' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Pull Claims from Submissions' }));
    expect(await screen.findByRole('button', { name: 'Edit loss history Hurricane Ian' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Edit loss history Hurricane Ian' }));
    fireEvent.change(screen.getByLabelText('Loss history date for Hurricane Ian'), { target: { value: '2019-10-01' } });
    fireEvent.change(screen.getByLabelText('Loss history description for Hurricane Ian'), { target: { value: 'Hurricane Edited' } });
    fireEvent.change(screen.getByLabelText('Loss history claim number for Hurricane Ian'), { target: { value: 'CLM-HIST' } });
    fireEvent.change(screen.getByLabelText('Loss history status for Hurricane Ian'), { target: { value: 'PAID' } });
    fireEvent.change(screen.getByLabelText('Loss history currency for Hurricane Ian'), { target: { value: 'EUR' } });
    fireEvent.change(screen.getByLabelText('Loss history note for Hurricane Ian'), { target: { value: 'Bordereau note' } });
    fireEvent.change(screen.getByLabelText('Loss history peril for Hurricane Ian'), { target: { value: 'Flood' } });
    fireEvent.change(screen.getByLabelText('Loss history region for Hurricane Ian'), { target: { value: 'US-TX-WS' } });
    fireEvent.change(screen.getByLabelText('Loss history reported loss for Hurricane Ian'), { target: { value: '33.25' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save loss history Hurricane Ian' }));

    expect(await screen.findByText('Saved claim CLM-HIST.')).toBeTruthy();
    const created = calls.filter((call) => call.method === 'POST' && /\/api\/claims$/.test(call.url.split('?')[0]));
    expect(created).toHaveLength(1);
    expect(created[0].body).toMatchObject({
      claimNo: 'CLM-HIST',
      eventName: 'Hurricane Edited',
      occurrenceDatetime: '2019-10-01T12:00:00Z',
      regionPerilKey: 'US-TX-WS',
      groundUpLoss: 33.25,
      status: 'PAID',
      currency: 'EUR',
      note: 'Bordereau note',
    });
    await waitFor(() => {
      const burnCalls = calls.filter((call) => call.url.includes('/api/burn-cost/evaluate') && Array.isArray(call.body?.customOwnHistory));
      const latest = burnCalls[burnCalls.length - 1];
      expect(latest.body.customOwnHistory[0]).toMatchObject({
        year: 2019,
        eventName: 'Hurricane Edited',
        groundUpLoss: 33.25,
        regionPerilKey: 'US-TX-WS',
      });
    });

    fireEvent.click(screen.getByRole('button', { name: 'Delete loss history Hurricane Edited' }));
    expect(await screen.findByText('Deleted claim Hurricane Edited.')).toBeTruthy();
    expect(calls.some((call) => call.method === 'DELETE' && call.url.includes('/api/claims/clm-hist'))).toBe(true);
    expect(screen.queryByRole('button', { name: 'Delete loss history Hurricane Edited' })).toBeNull();
    expect(screen.queryByRole('columnheader', { name: 'Layer' })).toBeNull();
  });

  it('badges ignored files as skipped and names the files being scanned', async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          const method = init?.method ?? 'GET';
          if (url.includes('/api/burn-cost/evaluate')) {
            return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27' }), { status: 200 });
          }
          if (url.includes('/api/intake/claims/pull') && method === 'POST') {
            return new Response(
              JSON.stringify({
                state: 'RUNNING',
                completed: 0,
                total: 1,
                progress: 'Scanning loss.pdf...',
                documentsScanned: 2,
                claims: [],
                exposureHistory: [],
                documents: [
                  {
                    filename: 'notes.pdf',
                    fileType: 'PDF',
                    status: 'IGNORED',
                    claimsCount: 0,
                    warnings: ['Ignored for notes and claims scanning; not scanned.'],
                  },
                  {
                    filename: 'loss.pdf',
                    fileType: 'PDF',
                    status: 'SCANNING',
                    claimsCount: 0,
                    warnings: [],
                  },
                ],
                errors: [],
              }),
              { status: 200 },
            );
          }
          if (url.includes('/api/intake/claims/pull')) {
            return new Response(
              JSON.stringify({
                state: 'DONE',
                completed: 1,
                total: 1,
                progress: '',
                documentsScanned: 2,
                claims: [],
                exposureHistory: [],
                documents: [
                  {
                    filename: 'notes.pdf',
                    fileType: 'PDF',
                    status: 'IGNORED',
                    claimsCount: 0,
                    warnings: ['Ignored for notes and claims scanning; not scanned.'],
                  },
                  {
                    filename: 'loss.pdf',
                    fileType: 'PDF',
                    status: 'EXTRACTED',
                    claimsCount: 1,
                    exposureRowsCount: 0,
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
      await vi.advanceTimersByTimeAsync(1);
      expect(screen.getByText('notes.pdf: Ignored (skipped)')).toBeTruthy();
      expect(screen.getByText('loss.pdf: Scanning')).toBeTruthy();
      expect(screen.queryByText('notes.pdf: No claims found')).toBeNull();
      await vi.advanceTimersByTimeAsync(500);
      expect(screen.getByText('notes.pdf: Ignored (skipped)')).toBeTruthy();
      expect(screen.getByText('loss.pdf: 1 claim')).toBeTruthy();
      expect(screen.queryByText('loss.pdf: Scanning')).toBeNull();
      expect(screen.queryByText('notes.pdf: No claims found')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps a new programme with no claims empty and shows edit controls only for real rows', async () => {
    const calls: { url: string; body: any }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        calls.push({ url, body });
        if (url.includes('/api/burn-cost/evaluate')) {
          const history = Array.isArray(body?.customOwnHistory) ? body.customOwnHistory : [];
          const events = Array.isArray(body?.events) ? body.events : [];
          const rows = history.length ? history : events;
          return new Response(
            JSON.stringify({
              programmeId: 'prog-amfam',
              averageAnnualBurnM: 0,
              eventRows: rows.map((row: any) => ({
                year: row.year,
                eventName: row.eventName,
                sourceRef: row.sourceRef ?? null,
                region: row.region ?? 'US-FL',
                peril: row.peril ?? 'WS',
                pcsStatus: 'UNMAPPED',
                rawGroundUp: row.groundUpLoss,
                trendedGroundUp: row.groundUpLoss,
                structureIncluded: true,
                cededLoss: 0,
              })),
              yearlyRows: [],
              hasPriorYearBurn: false,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/events')) {
          return new Response(JSON.stringify({ programmeId: 'prog-amfam', events: [] }), { status: 200 });
        }
        if (url.includes('/api/claims')) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-amfam',
            cedentName: 'American Family',
            programmeName: 'XOL SUBMISSION',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId('burn-events-empty')).toBeTruthy();
    expect(screen.getByText('No loss history')).toBeTruthy();
    const thisYear = String(new Date().getFullYear());
    expect((screen.getByLabelText('Start Year') as HTMLInputElement).value).toBe(thisYear);
    expect((screen.getByLabelText('End Year') as HTMLInputElement).value).toBe(thisYear);
    expect(screen.queryByText(/Hurricane Andrew/)).toBeNull();
    expect(screen.queryByText(/Northridge/)).toBeNull();
    expect(screen.queryByText(/Katrina/)).toBeNull();
    expect(screen.queryByRole('columnheader', { name: 'Layer' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Use Benchmark' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Edit burn event/ })).toBeNull();
    await waitFor(() => {
      const burn = calls.filter((call) => call.url.includes('/api/burn-cost/evaluate'));
      expect(burn.length).toBeGreaterThan(0);
      expect(burn[0].body.customOwnHistory).toEqual([]);
      expect(burn[0].body.events).toBeUndefined();
    });

    fireEvent.click(screen.getByRole('button', { name: /Live Claims Ledger/ }));
    expect(await screen.findByText(/No claims logged for this programme yet/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Delete claim/ })).toBeNull();
  });

  it('double-click edits as-if cells, cancels with Escape, and reloads the saved events', async () => {
    let storedEvents: any[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        if (url.includes('/api/burn-cost/events') && method === 'GET') {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27', events: storedEvents }), { status: 200 });
        }
        if (url.includes('/api/burn-cost/evaluate')) {
          if (Array.isArray(body?.events)) {
            storedEvents = body.events.map((event: any) => ({
              year: event.year,
              eventName: event.eventName,
              occurrenceDatetime: `${event.year}-09-01T12:00:00Z`,
              region: event.region,
              peril: event.peril,
              regionPerilKey: `${event.region}-${event.peril}`,
              groundUpLoss: event.groundUpLoss,
              ldf: 1,
              pcsId: event.pcsId ?? null,
              pcsStatus: event.pcsId ? 'KNOWN' : 'UNMAPPED',
              industryLossM: event.industryLossM ?? null,
            }));
          }
          const events = Array.isArray(body?.events) ? body.events : [];
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              averageAnnualBurnM: events.length ? 4 : 0,
              eventRows: events.map((event: any) => ({
                year: event.year,
                eventName: event.eventName,
                region: event.region,
                peril: event.peril,
                pcsId: event.pcsId ?? null,
                pcsStatus: event.pcsId ? 'KNOWN' : 'UNMAPPED',
                rawGroundUp: event.groundUpLoss,
                trendedGroundUp: event.groundUpLoss,
                structureIncluded: true,
                cededLoss: 1,
              })),
              yearlyRows: [],
              hasPriorYearBurn: false,
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const programme = {
      programmeId: 'prog-farmers-us-27',
      cedentName: 'Farmers Group',
      programmeName: 'US Wind',
      regionPerils: ['US-FL-WS'],
      currency: 'USD',
    };
    const mount = () => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
      return render(
        <QueryClientProvider client={qc}>
          <BurnAndClaims programme={programme} />
        </QueryClientProvider>,
      );
    };

    const first = mount();
    fireEvent.change(screen.getByLabelText('As-if event year'), { target: { value: '2018' } });
    fireEvent.change(screen.getByLabelText('As-if event name'), { target: { value: 'Bob' } });
    fireEvent.change(screen.getByLabelText('As-if region'), { target: { value: 'US-FL' } });
    fireEvent.change(screen.getByLabelText('As-if peril'), { target: { value: 'WS' } });
    fireEvent.change(screen.getByLabelText('As-if raw ground-up'), { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add as-if event' }));
    expect(await screen.findByRole('button', { name: 'As-if event name Bob' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete burn event 2018 Bob' })).toBeTruthy();
    expect(screen.getAllByTestId('burn-event-table')).toHaveLength(1);
    expect(screen.queryByTestId('as-if-events-table')).toBeNull();
    await screen.findByText('Saved');

    fireEvent.doubleClick(screen.getByRole('button', { name: 'As-if event name Bob' }));
    const nameInput = screen.getByLabelText('As-if event name Bob');
    fireEvent.change(nameInput, { target: { value: 'Charles' } });
    fireEvent.keyDown(nameInput, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'As-if event name Bob' })).toBeTruthy();
    expect(storedEvents.some((event) => event.eventName === 'Charles')).toBe(false);

    fireEvent.doubleClick(screen.getByRole('button', { name: 'As-if event name Bob' }));
    const renamed = screen.getByLabelText('As-if event name Bob');
    fireEvent.change(renamed, { target: { value: 'Charles' } });
    fireEvent.blur(renamed);
    await waitFor(() => {
      expect(storedEvents.some((event) => event.eventName === 'Charles' && event.groundUpLoss === 12)).toBe(true);
    });
    expect(await screen.findByRole('button', { name: 'As-if event name Charles' })).toBeTruthy();

    fireEvent.doubleClick(screen.getByRole('button', { name: 'As-if raw ground-up for Charles' }));
    const lossInput = screen.getByLabelText('As-if raw ground-up for Charles');
    fireEvent.change(lossInput, { target: { value: '18' } });
    fireEvent.keyDown(lossInput, { key: 'Enter' });
    await waitFor(() => {
      expect(storedEvents.some((event) => event.eventName === 'Charles' && event.groundUpLoss === 18)).toBe(true);
    });

    first.unmount();
    const second = mount();
    expect(await screen.findByRole('button', { name: 'As-if event name Charles' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete burn event 2018 Charles' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Delete burn event 2018 Charles' }));
    await waitFor(() => {
      expect(storedEvents).toEqual([]);
    });
    second.unmount();
    mount();
    await waitFor(() => {
      expect(screen.queryByTestId('as-if-events-table')).toBeNull();
    });
  });

  it('saves extracted exposure rows and reloads them after Burn & Claims unmounts', async () => {
    let exposure = {
      programmeId: 'prog-farmers-us-27',
      exposureTrendBasis: 'NONE' as string,
      trendReferenceYear: null as number | null,
      rows: [] as any[],
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        if (url.includes('/api/burn-cost/exposure') && method === 'PUT') {
          const incoming = Array.isArray(body?.rows) ? body.rows : [];
          if (body?.mode === 'merge') {
            const byYear = new Map(exposure.rows.map((row) => [row.year, { ...row }]));
            for (const row of incoming) {
              const prev = byYear.get(row.year) ?? {};
              byYear.set(row.year, {
                ...prev,
                ...row,
                policyCount: row.policyCount ?? prev.policyCount ?? null,
                premiumM: row.premiumM ?? prev.premiumM ?? null,
                tivM: row.tivM ?? prev.tivM ?? null,
              });
            }
            exposure = {
              programmeId: 'prog-farmers-us-27',
              exposureTrendBasis: body.exposureTrendBasis ?? exposure.exposureTrendBasis,
              trendReferenceYear: body.trendReferenceYear ?? exposure.trendReferenceYear,
              rows: [...byYear.values()].sort((a, b) => a.year - b.year),
            };
          } else {
            exposure = {
              programmeId: 'prog-farmers-us-27',
              exposureTrendBasis: body.exposureTrendBasis ?? 'NONE',
              trendReferenceYear: body.trendReferenceYear ?? null,
              rows: incoming,
            };
          }
          return new Response(JSON.stringify(exposure), { status: 200 });
        }
        if (url.includes('/api/burn-cost/exposure')) {
          return new Response(JSON.stringify(exposure), { status: 200 });
        }
        if (url.includes('/api/intake/claims/pull')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              documentsScanned: 1,
              claims: [
                {
                  occurrenceDate: '2022-09-28',
                  year: 2022,
                  amountM: 40,
                  currency: 'USD',
                  description: 'Hurricane Ian',
                  perilCause: 'Wind',
                  regionPerilKey: 'US-FL-WS',
                  sourceFilename: 'loss.xlsx',
                  confidence: 0.8,
                },
              ],
              exposureHistory: [
                { year: 2019, premiumM: 40, tivM: 1000, currency: 'USD', sourceFilename: 'loss.xlsx' },
                { year: 2020, premiumM: 55, tivM: 1500, currency: 'USD', sourceFilename: 'loss.xlsx' },
              ],
              documents: [
                {
                  filename: 'loss.xlsx',
                  fileType: 'xlsx',
                  status: 'EXTRACTED',
                  claimsCount: 1,
                  exposureRowsCount: 2,
                  warnings: [],
                },
              ],
              errors: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/claims') && method === 'POST') {
          return new Response(
            JSON.stringify({
              claimId: 'clm-hist',
              claimNo: body.claimNo,
              eventName: body.eventName,
              occurrenceDatetime: body.occurrenceDatetime,
              regionPerilKey: body.regionPerilKey,
              currency: body.currency,
              latestStatus: body.status,
              latestGroundUpLoss: body.groundUpLoss,
              currentVersion: 1,
              versions: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/evaluate')) {
          const history = Array.isArray(body?.customOwnHistory) ? body.customOwnHistory : [];
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              averageAnnualBurnM: history.length ? 3 : 0,
              eventRows: history.map((row: any) => ({
                year: row.year,
                eventName: row.eventName,
                sourceRef: row.sourceRef ?? null,
                region: 'US-FL',
                peril: 'WS',
                pcsStatus: 'UNMAPPED',
                rawGroundUp: row.groundUpLoss,
                trendedGroundUp: row.groundUpLoss,
                structureIncluded: true,
                cededLoss: 1,
              })),
              yearlyRows: [],
              hasPriorYearBurn: false,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/claims')) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const programme = {
      programmeId: 'prog-farmers-us-27',
      cedentName: 'Farmers Group',
      programmeName: 'US Wind',
      regionPerils: ['US-FL-WS'],
      currency: 'USD',
    };
    const mount = () => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
      return render(
        <QueryClientProvider client={qc}>
          <BurnAndClaims programme={programme} />
        </QueryClientProvider>,
      );
    };

    const first = mount();
    fireEvent.click(screen.getByRole('button', { name: 'Pull Claims from Submissions' }));
    expect(await screen.findByRole('button', { name: 'Premium for 2019' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Premium for 2020' })).toBeTruthy();
    await waitFor(() => {
      expect(exposure.rows.map((row) => row.year)).toEqual([2019, 2020]);
      expect(exposure.exposureTrendBasis).toBe('TIV');
    });

    fireEvent.doubleClick(screen.getByRole('button', { name: 'Premium for 2020' }));
    const premium = screen.getByLabelText('Premium for 2020');
    fireEvent.change(premium, { target: { value: '1' } });
    fireEvent.keyDown(premium, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'Premium for 2020' }).textContent).toBe('55');

    fireEvent.doubleClick(screen.getByRole('button', { name: 'Premium for 2020' }));
    const premiumEdit = screen.getByLabelText('Premium for 2020');
    fireEvent.change(premiumEdit, { target: { value: '77' } });
    fireEvent.blur(premiumEdit);
    await waitFor(() => {
      expect(exposure.rows.find((row) => row.year === 2020).premiumM).toBe(77);
    });

    fireEvent.click(screen.getByRole('button', { name: '+ Add Year' }));
    await waitFor(() => {
      expect(exposure.rows.some((row) => row.year === 2021)).toBe(true);
    });

    fireEvent.doubleClick(screen.getByRole('button', { name: 'Loss history description for Hurricane Ian' }));
    const description = screen.getByLabelText('Loss history description for Hurricane Ian');
    fireEvent.change(description, { target: { value: 'Temp storm' } });
    fireEvent.keyDown(description, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'Loss history description for Hurricane Ian' })).toBeTruthy();

    fireEvent.doubleClick(screen.getByRole('button', { name: 'Loss history description for Hurricane Ian' }));
    const descriptionEdit = screen.getByLabelText('Loss history description for Hurricane Ian');
    fireEvent.change(descriptionEdit, { target: { value: 'Hurricane Ian revised' } });
    fireEvent.keyDown(descriptionEdit, { key: 'Enter' });
    await waitFor(() => {
      const posts = vi.mocked(globalThis.fetch).mock.calls.filter((call) => {
        const init = call[1] as RequestInit | undefined;
        return String(call[0]).includes('/api/claims') && init?.method === 'POST';
      });
      const sent = JSON.parse(String((posts.at(-1)?.[1] as RequestInit).body));
      expect(sent.eventName).toBe('Hurricane Ian revised');
    });

    first.unmount();
    mount();
    expect(await screen.findByRole('button', { name: 'Premium for 2019' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Premium for 2020' }).textContent).toBe('77');
    expect(screen.getByRole('button', { name: 'Premium for 2021' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Remove exposure year 2021' })).toBeTruthy();
  });

  it('double-clicks a live claim and a burn event cell to save', async () => {
    const calls: { url: string; method: string; body: any }[] = [];
    let ledger = [
      {
        claimId: 'clm-1',
        claimNo: 'CLM-100',
        programmeId: 'prog-farmers-us-27',
        eventName: 'Hurricane Irma',
        occurrenceDatetime: '2017-09-10T12:00:00Z',
        regionPerilKey: 'US-FL-WS',
        currency: 'USD',
        currentVersion: 1,
        latestStatus: 'ESTIMATE',
        latestGroundUpLoss: 62,
        versions: [{ version: 1, status: 'ESTIMATE', groundUpLoss: 62, note: 'Initial', advisedAt: '2017-09-11T00:00:00Z' }],
      },
    ];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        calls.push({ url, method, body });
        if (url.includes('/api/burn-cost/evaluate')) {
          const history = Array.isArray(body?.customOwnHistory) ? body.customOwnHistory : [];
          return new Response(
            JSON.stringify({
              programmeId: 'prog-farmers-us-27',
              averageAnnualBurnM: 1,
              eventRows: history.map((row: any) => ({
                year: row.year,
                eventName: row.eventName,
                sourceRef: row.sourceRef,
                region: 'US-FL',
                peril: 'WS',
                pcsStatus: 'UNMAPPED',
                rawGroundUp: row.groundUpLoss,
                trendedGroundUp: row.groundUpLoss,
                structureIncluded: true,
                cededLoss: 1,
              })),
              yearlyRows: [],
              hasPriorYearBurn: false,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/claims/clm-1') && method === 'PUT') {
          ledger = [{ ...ledger[0], eventName: body.eventName, latestGroundUpLoss: body.groundUpLoss, currentVersion: 2 }];
          return new Response(JSON.stringify(ledger[0]), { status: 200 });
        }
        if (url.includes('/api/claims')) {
          return new Response(JSON.stringify(ledger), { status: 200 });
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
            cedentName: 'Farmers Group',
            programmeName: 'US Wind',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );

    expect(await screen.findByRole('button', { name: 'Burn event name 2017 Hurricane Irma' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete burn event 2017 Hurricane Irma' })).toBeTruthy();
    fireEvent.doubleClick(screen.getByRole('button', { name: 'Burn raw ground-up 2017 Hurricane Irma' }));
    const raw = screen.getByLabelText('Burn raw ground-up 2017 Hurricane Irma');
    fireEvent.change(raw, { target: { value: '1' } });
    fireEvent.keyDown(raw, { key: 'Escape' });
    expect(calls.filter((call) => call.method === 'PUT')).toHaveLength(0);

    fireEvent.doubleClick(screen.getByRole('button', { name: 'Burn event name 2017 Hurricane Irma' }));
    const eventName = screen.getByLabelText('Burn event name 2017 Hurricane Irma');
    fireEvent.change(eventName, { target: { value: 'Irma revised' } });
    fireEvent.blur(eventName);
    await waitFor(() => {
      const saved = calls.filter((call) => call.method === 'PUT' && call.url.includes('/api/claims/clm-1'));
      expect(saved.at(-1)?.body.eventName).toBe('Irma revised');
      expect(saved.at(-1)?.body.groundUpLoss).toBe(62);
    });

    fireEvent.click(screen.getByRole('button', { name: /Live Claims Ledger/ }));
    expect(await screen.findByRole('button', { name: 'Claim event CLM-100' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete claim CLM-100' })).toBeTruthy();
    fireEvent.doubleClick(screen.getByRole('button', { name: 'Claim note CLM-100' }));
    const note = screen.getByLabelText('Claim note CLM-100');
    fireEvent.change(note, { target: { value: 'Bordereau update' } });
    fireEvent.keyDown(note, { key: 'Enter' });
    await waitFor(() => {
      const saved = calls.filter((call) => call.method === 'PUT' && call.url.includes('/api/claims/clm-1'));
      expect(saved.at(-1)?.body.note).toBe('Bordereau update');
    });
  });

  it('shows the source page and verbatim snippet for extracted claims, exposure, and the ledger', async () => {
    const snippet = '2017 1744 09/10/2017 FL Hurricane Irma Hurricane 62000000';
    const calls: { url: string; method: string; body: any }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        calls.push({ url, method, body });
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(JSON.stringify({ programmeId: 'prog-farmers-us-27' }), { status: 200 });
        }
        if (url.includes('/api/intake/claims/pull') && method === 'POST') {
          return new Response(
            JSON.stringify({
              state: 'DONE',
              documentsScanned: 2,
              claims: [
                {
                  occurrenceDate: '2017-09-10',
                  year: 2017,
                  amountM: 62,
                  currency: 'USD',
                  description: 'Hurricane Irma',
                  sourceFilename: 'Company Update.pdf',
                  sourceDocument: 'Company Update.pdf',
                  sourcePage: '6',
                  sourceSnippet: snippet,
                  confidence: 0.9,
                },
              ],
              exposureHistory: [
                {
                  year: 2023,
                  premiumM: 17200,
                  policyCount: 1200,
                  currency: 'USD',
                  sourceFilename: 'Company Update.pdf',
                  sourceDocument: 'Company Update.pdf',
                  sourcePage: '2',
                  sourceSnippet: 'Direct Premium Written 2023 $17.2B policy count 1,200',
                },
              ],
              documents: [
                {
                  filename: 'Company Update.pdf',
                  fileType: 'PDF',
                  status: 'EXTRACTED',
                  claimsCount: 1,
                  exposureRowsCount: 1,
                  warnings: [],
                  pagesRead: 12,
                  visionPagesRead: 4,
                  pageCount: 12,
                  readSummary: 'Read 12 pages, 4 by vision',
                },
                {
                  filename: 'Picture Deck.pdf',
                  fileType: 'PDF',
                  status: 'NO_CLAIMS_FOUND',
                  claimsCount: 0,
                  exposureRowsCount: 0,
                  warnings: [],
                  pagesRead: 11,
                  visionPagesRead: 0,
                  pageCount: 12,
                  readSummary: 'Read 11 pages, 0 by vision. Page 12 was not read because the model rejected image inputs.',
                },
              ],
              errors: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/claims/import-batch') && method === 'POST') {
          return new Response(JSON.stringify({ importedCount: 1, skippedCount: 0 }), { status: 200 });
        }
        if (url.includes('/api/claims')) {
          return new Response(
            JSON.stringify([
              {
                claimId: 'clm-irma',
                claimNo: 'PCS 1744',
                programmeId: 'prog-farmers-us-27',
                eventName: 'Hurricane Irma',
                occurrenceDatetime: '2017-09-10T12:00:00Z',
                regionPerilKey: 'US-FL-WS',
                currency: 'USD',
                currentVersion: 1,
                latestStatus: 'ESTIMATE',
                latestGroundUpLoss: 62,
                sourceDocument: 'Company Update.pdf',
                sourcePage: '6',
                sourceSnippet: snippet,
                versions: [{ version: 1, status: 'ESTIMATE', groundUpLoss: 62, note: '', advisedAt: '2026-01-01T00:00:00Z' }],
              },
            ]),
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
    expect((await screen.findAllByText('Company Update.pdf · p. 6')).length).toBeGreaterThan(0);
    expect(screen.getByText('Company Update.pdf · p. 2')).toBeTruthy();
    expect(screen.getAllByText(snippet).length).toBeGreaterThan(0);
    expect(screen.getByText('Company Update.pdf: 1 claim · 1 exp yrs').getAttribute('title')).toContain(
      'Read 12 pages, 4 by vision',
    );
    const failed = screen.getByText('Picture Deck.pdf: No claims found · page read failed');
    expect(failed.getAttribute('title')).toContain('model rejected image inputs');

    fireEvent.click(screen.getByRole('button', { name: 'Import to Claims Ledger' }));
    await waitFor(() => {
      const imported = calls.find((call) => call.url.includes('/api/claims/import-batch'));
      expect(imported?.body?.claims?.[0]).toMatchObject({
        sourceDocument: 'Company Update.pdf',
        sourcePage: '6',
        sourceSnippet: snippet,
      });
    });

    fireEvent.click(screen.getByRole('button', { name: /Live Claims Ledger/ }));
    expect(await screen.findByText('Company Update.pdf · p. 6')).toBeTruthy();
    expect(screen.getByText(snippet)).toBeTruthy();
  });

  it('lists each historical burn event once and marks outside, zero, and out-of-scope rows', async () => {
    const year = new Date().getFullYear();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        if (url.includes('/api/burn-cost/evaluate')) {
          const events = Array.isArray(body?.events) ? body.events : [];
          return new Response(
            JSON.stringify({
              programmeId: 'prog-syn-002',
              startYear: body?.startYear,
              endYear: body?.endYear,
              eventRows: events.map((event: any) => ({
                year: event.year,
                eventName: event.eventName,
                region: event.region,
                peril: event.peril,
                pcsStatus: 'UNMAPPED',
                rawGroundUp: event.eventName === 'Zero storm' ? 0 : event.groundUpLoss,
                trendedGroundUp: event.eventName === 'Zero storm' ? 0 : event.groundUpLoss,
                structureIncluded: !(event.region === 'US-FL' && event.peril === 'WS'),
                cededLoss: 0,
              })),
              yearlyRows: [],
              hasPriorYearBurn: false,
              averageAnnualBurnM: 1,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/year-window')) {
          return new Response(
            JSON.stringify({ programmeId: 'prog-syn-002', saved: false, startYear: null, endYear: null }),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/events')) {
          return new Response(JSON.stringify({ programmeId: 'prog-syn-002', events: [] }), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <BurnAndClaims
          programme={{
            programmeId: 'prog-syn-002',
            cedentName: 'Synthetic',
            programmeName: 'Tower',
            regionPerils: ['US-TX-WS', 'US-SE-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );

    const add = async (eventYear: string, name: string, region: string, peril: string, loss: string) => {
      fireEvent.change(screen.getByLabelText('As-if event year'), { target: { value: eventYear } });
      fireEvent.change(screen.getByLabelText('As-if event name'), { target: { value: name } });
      fireEvent.change(screen.getByLabelText('As-if region'), { target: { value: region } });
      fireEvent.change(screen.getByLabelText('As-if peril'), { target: { value: peril } });
      fireEvent.change(screen.getByLabelText('As-if raw ground-up'), { target: { value: loss } });
      fireEvent.click(screen.getByRole('button', { name: 'Add as-if event' }));
      expect(await screen.findByRole('button', { name: `As-if event name ${name}` })).toBeTruthy();
    };

    await add('2016', 'In window', 'US-TX', 'WS', '25');
    await add('2018', 'Florida wind', 'US-FL', 'WS', '40');
    await add('2015', 'Zero storm', 'US-TX', 'WS', '0');
    await add('2010', 'Early storm', 'US-TX', 'WS', '10');

    fireEvent.change(screen.getByLabelText('Start Year'), { target: { value: '2012' } });

    expect(screen.getAllByTestId('burn-event-table')).toHaveLength(1);
    expect(screen.queryByTestId('as-if-events-table')).toBeNull();

    const outOfScope = (await screen.findByText('Excluded · Out of scope (US-FL-WS)')).closest('tr');
    const zero = screen.getByText('Excluded · $0 loss').closest('tr');
    const outside = await screen.findByText(`Excluded · Outside 2012–${year}`);
    expect(outOfScope?.classList.contains('burn-row-excluded')).toBe(true);
    expect(outOfScope?.getAttribute('data-inclusion')).toBe('excluded');
    expect(outOfScope?.querySelector('.burn-exclusion-badge')?.getAttribute('title')).toMatch(/Region\/Peril/);
    expect(zero?.classList.contains('burn-row-excluded')).toBe(true);
    expect(outside.closest('tr')?.getAttribute('data-inclusion')).toBe('excluded');
    const included = screen.getByRole('button', { name: 'As-if event name In window' }).closest('tr');
    expect(included?.getAttribute('data-inclusion')).toBe('included');
    expect(included?.classList.contains('burn-row-excluded')).toBe(false);

    fireEvent.doubleClick(screen.getByRole('button', { name: 'As-if event name In window' }));
    const nameInput = screen.getByLabelText('As-if event name In window');
    fireEvent.change(nameInput, { target: { value: 'Renamed' } });
    fireEvent.keyDown(nameInput, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'As-if event name In window' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Delete burn event 2016 In window' }));
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: 'As-if event name In window' })).toBeNull();
    });

    fireEvent.click(screen.getByRole('button', { name: /Pareto \/ GPD Curve Fitting/ }));
    expect(
      await screen.findByText(
        "In scope means the event's Region-Peril passes this programme structure's filter (US-TX-WS, US-SE-WS).",
      ),
    ).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: /In-scope events only/ })).toBeTruthy();
  });

  it('defaults an unsaved burn window to the earliest event and current year, then reloads saved years', async () => {
    const year = new Date().getFullYear();
    let savedWindow: { startYear: number; endYear: number } | null = null;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
        if (url.includes('/api/burn-cost/year-window') && method === 'PUT') {
          savedWindow = { startYear: body.startYear, endYear: body.endYear };
          return new Response(
            JSON.stringify({
              programmeId: 'prog-syn-002',
              saved: true,
              startYear: body.startYear,
              endYear: body.endYear,
              annualSeverityTrend: body.annualSeverityTrend ?? null,
              credibilityWeightBurn: body.credibilityWeightBurn ?? null,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/year-window')) {
          return new Response(
            JSON.stringify(
              savedWindow
                ? { programmeId: 'prog-syn-002', saved: true, startYear: savedWindow.startYear, endYear: savedWindow.endYear }
                : { programmeId: 'prog-syn-002', saved: false, startYear: null, endYear: null },
            ),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-syn-002',
              eventRows: [],
              yearlyRows: [],
              hasPriorYearBurn: false,
              averageAnnualBurnM: 0,
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/claims')) {
          return new Response(
            JSON.stringify([
              {
                claimId: 'clm-old',
                claimNo: 'CLM-1',
                programmeId: 'prog-syn-002',
                eventName: 'Early hail',
                occurrenceDatetime: '2014-06-01T12:00:00Z',
                regionPerilKey: 'US-TX-WS',
                currency: 'USD',
                latestGroundUpLoss: 15,
                latestStatus: 'ESTIMATE',
                versions: [],
              },
            ]),
            { status: 200 },
          );
        }
        if (url.includes('/api/burn-cost/events')) {
          return new Response(JSON.stringify({ programmeId: 'prog-syn-002', events: [] }), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const programme = {
      programmeId: 'prog-syn-002',
      cedentName: 'Synthetic',
      programmeName: 'Tower',
      regionPerils: ['US-TX-WS'],
      currency: 'USD',
    };
    const mount = () => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
      return render(
        <QueryClientProvider client={qc}>
          <BurnAndClaims programme={programme} />
        </QueryClientProvider>,
      );
    };

    const first = mount();
    await waitFor(() => {
      expect((screen.getByLabelText('Start Year') as HTMLInputElement).value).toBe('2014');
      expect((screen.getByLabelText('End Year') as HTMLInputElement).value).toBe(String(year));
    });

    fireEvent.change(screen.getByLabelText('Start Year'), { target: { value: '2001' } });
    fireEvent.change(screen.getByLabelText('End Year'), { target: { value: '2019' } });
    await waitFor(() => {
      expect(savedWindow).toEqual({ startYear: 2001, endYear: 2019 });
    });

    first.unmount();
    mount();
    await waitFor(() => {
      expect((screen.getByLabelText('Start Year') as HTMLInputElement).value).toBe('2001');
      expect((screen.getByLabelText('End Year') as HTMLInputElement).value).toBe('2019');
    });
  });

  it('shows an unknown recommended technical rate when there is no loss, not zero', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-empty',
              programmeName: 'Empty',
              currency: 'USD',
              startYear: 2026,
              endYear: 2026,
              numYears: 1,
              averageAnnualBurnM: 0,
              exLargestBurnM: 0,
              burningCostRatePct: 0,
              modelledElM: null,
              noLossData: true,
              credibilityBlendedElM: null,
              recommendedTechnicalRolPct: null,
              yearlyRows: [],
              eventRows: [],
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
            programmeId: 'prog-empty',
            cedentName: 'Cedent',
            programmeName: 'Empty',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );
    const rol = await screen.findByTestId('rec-technical-rol');
    expect(rol.textContent).toBe('unknown');
    expect(rol.textContent).not.toContain('0.00');
    expect(screen.getByText('No loss file. This rate is unknown, not zero.')).toBeTruthy();
    expect(screen.queryByTestId('technical-price-note')).toBeNull();
  });

  it('shows the technical build-up and incomplete note, and does not paint an unset rate green', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-priced',
              programmeName: 'Priced',
              currency: 'USD',
              startYear: 2026,
              endYear: 2026,
              numYears: 1,
              averageAnnualBurnM: 0,
              exLargestBurnM: 0,
              burningCostRatePct: 0,
              modelledElM: 10,
              noLossData: false,
              credibilityBlendedElM: 7,
              recommendedTechnicalRolPct: 11.111,
              recommendedTechnicalPremiumM: 11.1111,
              recommendedTechnicalAssumptionsUnset: true,
              recommendedTechnicalNote:
                'Target return, fronting and tax, operating expense, and margin are not set. This is not a full technical price.',
              recommendedTechnicalAssumptions: {
                targetReturnOnCapital: 0,
                brokeragePct: 0.1,
                frontingAndTaxPct: 0,
                operatingExpensePct: 0,
                marginPct: 0,
                brokerageSource: 'deal',
                saved: false,
              },
              recommendedTechnicalComponents: {
                expectedLoss: 7,
                capitalCharge: 0,
                lessExpectedRip: 0,
                expensesAndMargin: 1.1111,
              },
              yearlyRows: [],
              eventRows: [],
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
            programmeId: 'prog-priced',
            cedentName: 'Cedent',
            programmeName: 'Priced',
            regionPerils: ['US-FL-WS'],
            currency: 'USD',
          }}
        />
      </QueryClientProvider>,
    );
    const rol = await screen.findByTestId('rec-technical-rol');
    expect(rol.textContent).toContain('11.11');
    expect(rol.style.color).toBe('var(--text-muted)');
    expect(screen.getByTestId('technical-price-note').textContent).toContain('not a full technical price');
    expect(screen.getByTestId('technical-price-note').textContent).toContain('from this deal');
    expect(screen.getByRole('button', { name: 'Settings' })).toBeTruthy();
  });
});
