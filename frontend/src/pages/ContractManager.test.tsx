// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ContractManager } from './ContractManager';

vi.mock('echarts', () => ({
  init: () => ({
    setOption: vi.fn(),
    resize: vi.fn(),
    dispose: vi.fn(),
  }),
}));

function fillBlankNewDeal(attachmentLabel = 'Xs ($M)') {
  const cedent = screen.getByRole('combobox', { name: 'Cedent / Counterparty' }) as HTMLInputElement;
  if (!cedent.value) fireEvent.change(cedent, { target: { value: 'Coastal Shield Ins' } });
  const programme = screen.getByPlaceholderText('Programme Name') as HTMLInputElement;
  if (!programme.value) fireEvent.change(programme, { target: { value: 'FL Peak Cat XL 2027' } });
  fireEvent.change(screen.getByLabelText('New deal inception date'), { target: { value: '2027-01-01' } });
  fireEvent.change(screen.getByLabelText('New deal expiry date'), { target: { value: '2027-12-31' } });
  const region = screen.getByLabelText('Initial region peril filter') as HTMLSelectElement;
  if (!region.value) fireEvent.change(region, { target: { value: 'US-FL-WS' } });
  fireEvent.change(screen.getByLabelText('Layer ID'), { target: { value: 'L1' } });
  fireEvent.change(screen.getByLabelText('Limit ($M)'), { target: { value: '25' } });
  fireEvent.change(screen.getByLabelText(attachmentLabel), { target: { value: '90' } });
  fireEvent.change(screen.getByLabelText('ROL (%)'), { target: { value: '21' } });
  fireEvent.change(screen.getByLabelText('Brokerage (%)'), { target: { value: '10' } });
  fireEvent.change(screen.getByLabelText('Written (%)'), { target: { value: '15' } });
  fireEvent.change(screen.getByLabelText('Signed (%)'), { target: { value: '10' } });
}

const contractFixture = {
  programmeId: 'prog-farmers-us-27',
  chainId: 'chain-prog-farmers-us',
  priorContractId: null,
  cedentName: 'Farmers Group',
  programmeName: 'US Wind Occ + Agg Tower',
  treatyYear: 2027,
  renewalPeriod: 'J27',
  office: 'BDA',
  underwriter: 'Lead Underwriter',
  broker: 'Broker A',
  status: 'BOUND',
  direction: 'ASSUMED',
  isHedge: false,
  structure: 'OCC_XL',
  instrument: 'UNL',
  placement: 'OPEN_MARKET',
  hoursClause: 72,
  writtenLine: 1.0,
  signedLine: 1.0,
  limit: 85.0,
  attachment: 80.0,
  depositPremium: 19.3,
  rol: 0.2271,
  brokeragePct: 0.1,
  frontingFeePct: 0.02,
  collateralRequired: 85.0,
  currency: 'USD',
  simSetId: 'sim-1',
  regionPerils: ['US-FL-WS'],
  perils: ['WS'],
  customTags: [],
  upliftSet: { upliftSetId: 'u1', name: 'Uplift', version: 1, rules: [], contentHash: '' },
  graph: {
    graphId: 'g1',
    name: 'Graph',
    version: 1,
    currency: 'USD',
    nodes: [
      { nodeId: 'lyr-1', nodeType: 'OCC_XL', label: 'L1', params: { occLimit: 50, depositPremium: 11.5, placedShare: 1.0, rarcPct: 6.8 }, position: { x: 0, y: 0 } },
      { nodeId: 'lyr-2', nodeType: 'AGG_XL', label: 'L2', params: { aggLimit: 35, depositPremium: 7.8, placedShare: 1.0, rarcPct: 5.1 }, position: { x: 0, y: 120 } },
    ],
    edges: [],
    contentHash: '',
  },
  profile: {
    uniqueCode: 'RL-2027-001',
    programCode: 'PGM-001',
    legalEntity: 'RoaringLion Re Transformer',
    tradingUnit: 'N.A. Property',
    planningClass: 'Property CAT',
    newOrRenewal: 'RENEWAL',
    isMultiYear: false,
    cedentGroup: 'Farmers Group',
    cedentCountry: 'USA',
    cedentCreditRating: 'AM Best A',
    brokerGroup: 'Broker A',
    estimatedSignedPct: 1.0,
    limitBasis: 'UNL',
    claimTrigger: 'LOSSES_OCCURRING',
    lossEventType: '1ST_LOSS',
    reinstatementBasis: 'PRO_RATA_AMOUNT',
    economicInflationPct: 3.5,
    socialInflationPct: 1.2,
    gearingEffectPct: 14.5,
    rarcExposurePct: 1.8,
    rarcLayerPct: -2.1,
    rarcPricePct: 6.4,
    rarcTotalPct: 6.1,
  },
  version: 1,
  contentHash: 'abc',
};

const dossierFixture = {
  contract: contractFixture,
  relatedProgrammes: [],
  renewalChain: [],
  notes: [],
  pricingLink: {
    graphId: 'g1',
    graphVersion: 1,
    computeMs: 1.2,
    programmeLossRatio: 0.1095,
    unadjustedNodes: [],
    adjustedNodes: [
      { nodeId: 'lyr-1', nodeLabel: 'L1', nodeType: 'OCC_XL', el: 1.835, expectedRip: 0.414, elr: 0.154, epPoints: [] },
      { nodeId: 'lyr-2', nodeLabel: 'L2', nodeType: 'AGG_XL', el: 0.324, expectedRip: 0.0, elr: 0.0415, epPoints: [] },
    ],
  },
  exposureLink: null,
  modelingLink: { simSet: null, upliftSet: contractFixture.upliftSet, modelRuns: [] },
  claimsCount: 0,
  recentManifests: [],
};

describe('ContractManager CMS cleanups', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('displays read-only programme RARC rollup and ROL / Loss Ratio in summary without Tech ROL', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [contractFixture] };
        if (url.includes('/dossier')) return { ok: true, json: async () => dossierFixture };
        if (url.includes('/layers')) return { ok: true, json: async () => [] };
        return { ok: true, json: async () => [] };
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );

    fireEvent.click((await screen.findByText('Farmers Group')).closest('tr')!);

    // KPI ribbon shows ROL / Loss Ratio (22.7% / 11.0%), no Tech ROL
    expect(await screen.findByText('ROL / Loss Ratio')).toBeTruthy();
    expect(screen.getByText('22.7% / 11.0%')).toBeTruthy();
    expect(screen.queryByText(/Tech ROL/i)).toBeNull();

    // No prior year: the headline is not available. Stored RARC stays a named figure.
    const rarcReadonly = screen.getByTestId('programme-rarc-readonly');
    expect(rarcReadonly.textContent).toBe('not available');
    expect(screen.getByTestId('programme-stored-rarc').textContent).toContain('+6.10%');
    expect(screen.getByTestId('programme-stored-rarc-note').textContent).toContain('Stored RARC');
    expect(screen.queryByLabelText(/Risk-Adjusted Rate Change \(RARC\) %/i)).toBeNull();
    expect(screen.queryByTestId('programme-rate-change')).toBeNull();

    // Clicking "Edit per layer" switches to the Layers & Lines tab
    fireEvent.click(screen.getByRole('button', { name: /Edit per layer/i }));
    expect(await screen.findByText(/Layer Terms & Lines/i)).toBeTruthy();
  });

  it('says how many layers a deal status save will change', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [contractFixture] };
        if (url.includes('/dossier')) return { ok: true, json: async () => dossierFixture };
        return { ok: true, json: async () => [] };
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );
    fireEvent.click((await screen.findByText('Farmers Group')).closest('tr')!);
    expect(screen.queryByTestId('deal-status-layer-note')).toBeNull();
    fireEvent.change(await screen.findByLabelText('Deal Status'), { target: { value: 'AUTHORIZED' } });
    expect((await screen.findByTestId('deal-status-layer-note')).textContent).toBe(
      'Saving will change 2 layers to Authorized.',
    );
  });

  it('opens Exposure & Map for the programme and does not sync bound status or price a preset', async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push(`${init?.method ?? 'GET'} ${url}`);
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [contractFixture] };
        if (url.includes('/dossier')) return { ok: true, json: async () => dossierFixture };
        if (url.includes('/layers')) return { ok: true, json: async () => [] };
        return { ok: true, json: async () => [] };
      }),
    );

    const opened: string[] = [];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} onOpenExposure={(id) => opened.push(id)} />
      </QueryClientProvider>,
    );

    fireEvent.click((await screen.findByText('Farmers Group')).closest('tr')!);
    fireEvent.click(await screen.findByRole('button', { name: 'Exposure & Audit' }));

    expect(screen.queryByRole('button', { name: /Push Exposure Through Layers/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /Sync Bound/i })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Open Exposure & Map →' }));
    expect(opened).toEqual(['prog-farmers-us-27']);
    expect(calls.some((call) => call.includes('push-through-layers') || call.includes('sync-bound'))).toBe(false);
  });

  it('shows the rate change section only when a prior-year programme is linked', async () => {
    const linkedContract = { ...contractFixture, priorContractId: 'prog-farmers-us-26' };
    const linkedDossier = {
      ...dossierFixture,
      contract: linkedContract,
      rateChange: {
        priorProgrammeId: 'prog-farmers-us-26',
        priorProgrammeName: 'US Wind 2026',
        priorTreatyYear: 2026,
        currency: 'USD',
        basis: 'curve-interpolation',
        headlineLabel: 'Programme curve (EL% vs ROL%)',
        storedRarcPct: 6.1,
        views: {
          ADJUSTED: {
            view: 'ADJUSTED',
            headlinePct: 4.5,
            priorLayers: [],
            currentLayers: [],
            priorCurve: [{ elPct: 10, rolPct: 20 }, { elPct: 30, rolPct: 40 }],
            powerCurve: [],
            curveNote: 'Joined last year.',
            methods: [
              {
                methodId: 'curve-interpolation',
                label: 'Programme curve (EL% vs ROL%)',
                primary: true,
                usesExpectedLoss: true,
                independentOfUplift: false,
                programmeRateChangePct: 4.5,
                thisYearPremiumM: 19.3,
                theoreticalPremiumM: 18.47,
                premiumGapM: 0.83,
                note: 'Read on last year.',
                layers: [],
              },
            ],
          },
          UNADJUSTED: {
            view: 'UNADJUSTED',
            headlinePct: 3.1,
            priorLayers: [],
            currentLayers: [],
            priorCurve: [{ elPct: 8, rolPct: 18 }, { elPct: 24, rolPct: 36 }],
            powerCurve: [],
            curveNote: 'Joined last year.',
            methods: [
              {
                methodId: 'curve-interpolation',
                label: 'Programme curve (EL% vs ROL%)',
                primary: true,
                usesExpectedLoss: true,
                independentOfUplift: false,
                programmeRateChangePct: 3.1,
                thisYearPremiumM: 19.3,
                theoreticalPremiumM: 18.72,
                premiumGapM: 0.58,
                note: 'Read on last year.',
                layers: [],
              },
            ],
          },
        },
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [linkedContract] };
        if (url.includes('/dossier')) return { ok: true, json: async () => linkedDossier };
        if (url.includes('/layers')) return { ok: true, json: async () => [] };
        return { ok: true, json: async () => [] };
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );
    fireEvent.click((await screen.findByText('Farmers Group')).closest('tr')!);
    expect(await screen.findByTestId('programme-rate-change')).toBeTruthy();
    expect(screen.getByTestId('programme-header-rarc').textContent).toBe('+4.50%');
    expect(screen.getByTestId('programme-rarc-readonly').textContent).toBe('+4.50%');
    expect(screen.getByTestId('programme-stored-rarc').textContent).toContain('+6.10%');
    expect(screen.getByTestId('rate-change-adjusted-rate').textContent).toBe('+4.50%');
    expect(screen.getByTestId('rate-change-unadjusted-rate').textContent).toBe('+3.10%');
    expect(screen.getByTestId('rate-method-curve-interpolation').textContent).toContain('Programme curve (EL% vs ROL%)');
  });
});

const HEDGE_MOCK_CONTRACTS = [
  contractFixture,
  {
    ...contractFixture,
    programmeId: 'prog-ilw-fl-wind-27',
    chainId: 'chain-ilw',
    cedentName: 'ILW Market Protection',
    programmeName: 'US FL Wind $40B Binary ILW',
    direction: 'EXTERNAL_RETRO',
    isHedge: true,
    structure: 'ILW',
    instrument: 'INDUSTRY_INDEX',
    placement: 'PRIVATE',
    simSetId: 'ind-synth-cat-v1-100k',
    graph: {
      graphId: 'g2',
      name: 'g2',
      version: 1,
      currency: 'USD',
      nodes: [{ nodeId: 'ilw1', nodeType: 'ILW_OPTION', label: 'ILW', params: {}, position: { x: 0, y: 0 } }],
      edges: [],
      contentHash: '',
    },
    depositPremium: 3.5,
    limit: 25,
    attachment: 40,
    rol: 0.14,
    brokeragePct: 0,
    collateralRequired: 0,
    profile: { ...contractFixture.profile, uniqueCode: 'RL-2027-004', programCode: 'PGM-004', rarcTotalPct: -2.5 },
  },
  {
    ...contractFixture,
    programmeId: 'prog-retro-unl-27',
    chainId: 'chain-retro',
    cedentName: 'RoaringLion UNL Book',
    programmeName: 'Whole-Account UNL Retro XL',
    status: 'QUOTED',
    direction: 'EXTERNAL_RETRO',
    isHedge: true,
    structure: 'OCC_XL',
    instrument: 'UNL',
    portfolioSnapshotDate: '2027-01-01',
    placement: 'PRIVATE',
    graph: {
      graphId: 'g3',
      name: 'g3',
      version: 1,
      currency: 'USD',
      nodes: [{ nodeId: 'r1', nodeType: 'OCC_XL', label: 'Retro', params: {}, position: { x: 0, y: 0 } }],
      edges: [],
      contentHash: '',
    },
    depositPremium: 3.5,
    limit: 35,
    attachment: 45,
    rol: 0.1,
    brokeragePct: 0,
    collateralRequired: 0,
    regionPerils: [],
    profile: { ...contractFixture.profile, uniqueCode: 'RL-2027-005', programCode: 'PGM-005', rarcTotalPct: -1.0 },
  },
];

describe('ContractManager ILW, Retro Hedge, and Long direction support', () => {
  let createdPayloads: Record<string, unknown>[] = [];

  beforeEach(() => {
    createdPayloads = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/api/contracts') && (!init?.method || init.method === 'GET')) {
          return new Response(JSON.stringify(HEDGE_MOCK_CONTRACTS), { status: 200 });
        }
        if (url.endsWith('/api/contracts') && init?.method === 'POST') {
          const parsed = JSON.parse(String(init.body)) as Record<string, unknown>;
          createdPayloads.push(parsed);
          return new Response(JSON.stringify({ ...HEDGE_MOCK_CONTRACTS[1], programmeId: 'prog-new-ilw' }), { status: 200 });
        }
        if (url.includes('/dossier')) {
          return new Response(JSON.stringify(dossierFixture), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    cleanup();
  });

  it('shows ILWs and UNL Retro Hedges in Contracts ledger with direction/type filters and auto-wired New Deal creation', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText('US FL Wind $40B Binary ILW')).toBeTruthy();
      expect(screen.getByText('Whole-Account UNL Retro XL')).toBeTruthy();
    });

    expect(document.querySelector('.kraken-ledger')).toBeTruthy();
    const dirs = document.querySelectorAll('.kraken-ledger td[data-col="dir"] .dir-text');
    expect(dirs.length).toBeGreaterThan(0);
    for (const el of dirs) {
      expect(el.className).not.toMatch(/badge/);
      expect(el.textContent).toMatch(/^(Hedge|Long)$/);
    }
    expect(document.querySelector('.kraken-ledger td[data-col="limit"].num')).toBeTruthy();
    expect(document.querySelector('.kraken-ledger .badge.status-bound')?.textContent).toBe('BOUND');
    expect(document.querySelector('.kraken-ledger .badge.status-quoted')?.textContent).toBe('QUOTED');

    // Filter by Dir = Hedge -> hides Long Farmers programme
    fireEvent.change(screen.getByLabelText('Filter Dir'), { target: { value: 'Hedge' } });
    expect(screen.queryByText('US Wind Occ + Agg Tower')).toBeNull();
    expect(screen.getByText('US FL Wind $40B Binary ILW')).toBeTruthy();
    expect(screen.getByText('Whole-Account UNL Retro XL')).toBeTruthy();

    // Filter by Type = ILW -> shows only ILW
    fireEvent.change(screen.getByLabelText('Filter Type'), { target: { value: 'ILW' } });
    expect(screen.getByText('US FL Wind $40B Binary ILW')).toBeTruthy();
    expect(screen.queryByText('Whole-Account UNL Retro XL')).toBeNull();

    // Open + New Deal and verify UNL Retro Snapshot & ILW Industry auto-wiring controls
    fireEvent.click(screen.getByRole('button', { name: '+ New Deal' }));
    fireEvent.change(screen.getByLabelText('Deal direction'), { target: { value: 'EXTERNAL_RETRO' } });
    expect(screen.getByText(/connects directly to our own UNL Portfolio Snapshot/i)).toBeTruthy();
    expect(screen.getByLabelText(/UNL Snapshot As-Of/i)).toBeTruthy();

    // Switch basis to ILW -> shows Industry Loss Run auto-wiring & Trigger ($B)
    fireEvent.change(screen.getByLabelText('Programme basis'), { target: { value: 'ILW' } });
    expect(screen.getByText(/connects directly to the Industry Loss Run/i)).toBeTruthy();
    expect(screen.getByLabelText('ILW trigger type')).toBeTruthy();

    fillBlankNewDeal('Trigger ($B)');
    fireEvent.click(screen.getByRole('button', { name: 'Save Contract' }));
    await waitFor(() => {
      expect(createdPayloads.length).toBe(1);
    });
    expect(createdPayloads[0]).toMatchObject({
      direction: 'EXTERNAL_RETRO',
      isHedge: true,
      structure: 'ILW',
      instrument: 'INDUSTRY_INDEX',
    });
  });

  it('saves the exact stored cedent when a suggestion is picked and leaves name, year, and structure alone', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await screen.findByText('US Wind Occ + Agg Tower');
    fireEvent.click(screen.getByRole('button', { name: '+ New Deal' }));

    const cedent = screen.getByRole('combobox', { name: 'Cedent / Counterparty' }) as HTMLInputElement;
    const programme = screen.getByPlaceholderText('Programme Name') as HTMLInputElement;
    expect(cedent.value).toBe('');
    expect(programme.value).toBe('');
    expect((screen.getByLabelText('New deal inception date') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('New deal expiry date') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Initial region peril filter') as HTMLSelectElement).value).toBe('');
    expect((screen.getByLabelText('Layer ID') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Limit ($M)') as HTMLInputElement).value).toBe('');
    expect((screen.getByRole('button', { name: 'Save Contract' }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(cedent, { target: { value: 'farm' } });
    fireEvent.click(screen.getByRole('option', { name: 'Farmers Group' }));
    expect(cedent.value).toBe('Farmers Group');
    expect(programme.value).toBe('');
    fireEvent.change(programme, { target: { value: 'Separate Tower' } });

    fillBlankNewDeal();
    fireEvent.click(screen.getByRole('button', { name: 'Save Contract' }));
    await waitFor(() => {
      expect(createdPayloads.length).toBe(1);
    });
    expect(createdPayloads[0]).toMatchObject({
      cedentName: 'Farmers Group',
      programmeName: 'Separate Tower',
      treatyYear: 2027,
      structure: 'OCC_XL',
    });
  });

  it('saves a new cedent spelling as its own string', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await screen.findByText('US Wind Occ + Agg Tower');
    fireEvent.click(screen.getByRole('button', { name: '+ New Deal' }));
    fireEvent.change(screen.getByRole('combobox', { name: 'Cedent / Counterparty' }), {
      target: { value: 'Farmers Groupe' },
    });
    expect(screen.queryByRole('option', { name: 'Farmers Group' })).toBeNull();
    fireEvent.change(screen.getByPlaceholderText('Programme Name'), { target: { value: 'New Spelling Tower' } });
    fillBlankNewDeal();
    fireEvent.click(screen.getByRole('button', { name: 'Save Contract' }));
    await waitFor(() => {
      expect(createdPayloads.length).toBe(1);
    });
    expect(createdPayloads[0]).toMatchObject({
      cedentName: 'Farmers Groupe',
      programmeName: 'New Spelling Tower',
      treatyYear: 2027,
      structure: 'OCC_XL',
    });
  });

  it('re-fetches contracts when expectedCount disagrees with stale cached rows and surfaces refresh errors', async () => {
    const makeBatch = (n: number) =>
      Array.from({ length: n }, (_, i) => ({
        ...contractFixture,
        programmeId: i === 0 ? 'prog-farmers-us-27' : `prog-syn-${String(i).padStart(3, '0')}`,
        cedentName: `Cedent ${i + 1}`,
        programmeName: `Programme ${i + 1}`,
        profile: { ...contractFixture.profile, uniqueCode: `RL-2027-${String(i + 1).padStart(3, '0')}` },
      }));

    let fetchCount = 0;
    let shouldFail = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/contracts')) {
          fetchCount += 1;
          if (shouldFail) {
            return new Response('Bad Gateway', { status: 502 });
          }
          return new Response(JSON.stringify(fetchCount === 1 ? makeBatch(6) : makeBatch(48)), { status: 200 });
        }
        if (url.includes('/dossier')) {
          return new Response(JSON.stringify(dossierFixture), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} expectedCount={6} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('6 of 6')).toBeTruthy();

    // Header pill updates to 48 (e.g. after backend redeploy): ledger must re-fetch and match 48 of 48
    rerender(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} expectedCount={48} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('48 of 48')).toBeTruthy();
    expect(fetchCount).toBe(2);

    // If a subsequent refresh fails with 502, an explicit error banner + Retry button appear
    shouldFail = true;
    rerender(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} expectedCount={49} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Could not load contracts ledger/i)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('renders opened programme dossier inline directly beneath the clicked row and embeds Burn & Claims', async () => {
    const secondContract = {
      ...contractFixture,
      programmeId: 'prog-pacific-27',
      cedentName: 'Pacific Coastal Ins',
      programmeName: 'CA Quake XL 2027',
      profile: { ...contractFixture.profile, uniqueCode: 'RL-2027-002' },
    };
    const secondDossier = {
      ...dossierFixture,
      contract: secondContract,
    };

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/contracts')) {
          return new Response(JSON.stringify([contractFixture, secondContract]), { status: 200 });
        }
        if (url.includes('prog-pacific-27/dossier')) {
          return new Response(JSON.stringify(secondDossier), { status: 200 });
        }
        if (url.includes('/dossier')) {
          return new Response(JSON.stringify(dossierFixture), { status: 200 });
        }
        if (url.includes('/api/burn-cost/evaluate')) {
          return new Response(
            JSON.stringify({
              programmeId: 'prog-pacific-27',
              programmeName: 'CA Quake XL 2027',
              currency: 'USD',
              startYear: 1990,
              endYear: 2025,
              numYears: 36,
              averageAnnualBurnM: 2.1,
              exLargestBurnM: 1.5,
              burningCostRatePct: 2.5,
              modelledElM: 2.0,
              credibilityBlendedElM: 2.03,
              recommendedTechnicalRolPct: 4.5,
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
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    // A click opens the dossier inline directly under its own <tr>. Nothing is open before that.
    const firstRow = (await screen.findByText('Farmers Group')).closest('tr')!;
    expect(screen.queryByTestId('dossier-row-prog-farmers-us-27')).toBeNull();
    fireEvent.click(firstRow);
    const firstExpanded = await screen.findByTestId('dossier-row-prog-farmers-us-27');
    expect(firstRow.nextElementSibling).toBe(firstExpanded);

    // Click second row: its detail renders directly underneath the second row (not at bottom of page)
    const secondRow = screen.getByText('Pacific Coastal Ins').closest('tr')!;
    fireEvent.click(secondRow);
    const secondExpanded = await screen.findByTestId('dossier-row-prog-pacific-27');
    expect(secondRow.nextElementSibling).toBe(secondExpanded);
    expect(screen.queryByTestId('dossier-row-prog-farmers-us-27')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Files' }));
    expect(await screen.findByText(/attached to this programme and read on the platform/)).toBeTruthy();
    expect(screen.queryByTestId('submission-review-card')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Watched folder' })).toBeNull();

    // Burn & Claims tab is embedded right inside the deal dossier
    fireEvent.click(await screen.findByRole('button', { name: /Burn & Claims/ }));
    expect(await screen.findByTestId('burn-claims-prog-pacific-27')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Pull Claims from Submissions' })).toBeTruthy();

    // Clicking the open row again collapses it cleanly
    fireEvent.click(secondRow);
    await waitFor(() => expect(screen.queryByTestId('dossier-row-prog-pacific-27')).toBeNull());
  });

  it('displays inception/expiry dates in ledger and inline dossier and opens Bind so a layer without a Pricing Output can be explained', async () => {
    const datedUnlinkedContract = {
      ...contractFixture,
      programmeId: 'prog-unlinked-quoted',
      cedentName: 'Unlinked Cedent',
      programmeName: 'Unlinked Tower',
      status: 'QUOTED',
      inceptionDate: '2027-04-01',
      expiryDate: '2028-03-31',
      graph: {
        ...contractFixture.graph,
        nodes: [
          {
            nodeId: 'lyr-prog-unlinked-quoted',
            nodeType: 'OCC_XL',
            label: '1st Cat XL',
            params: { layerCode: 'L1', occLimit: 50, depositPremium: 10, placedShare: 1.0 },
            position: { x: 0, y: 0 },
          },
        ],
        edges: [],
      },
    };
    const unlinkedDossier = {
      ...dossierFixture,
      contract: datedUnlinkedContract,
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/contracts')) {
          return new Response(JSON.stringify([datedUnlinkedContract]), { status: 200 });
        }
        if (url.includes('/dossier')) {
          return new Response(JSON.stringify(unlinkedDossier), { status: 200 });
        }
        if (url.includes('/bind-preview')) {
          return new Response(
            JSON.stringify([
              {
                nodeId: 'lyr-prog-unlinked-quoted',
                layerCode: 'L1',
                label: '1st Cat XL',
                status: 'QUOTED',
                canBind: false,
                reason: 'L1 (1st Cat XL) is QUOTED. Move the layer to Authorized or Firm Order first. Only Authorized or Firm Order layers can be bound.',
                pricingNodeId: null,
                noLossData: true,
                noLossDataWarning: 'This layer has no loss data. Its expected loss is unknown and not zero.',
              },
            ]),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('Unlinked Cedent')).toBeTruthy();
    fireEvent.click(screen.getByText('More columns'));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Incep / Exp' }));
    // Inception & expiry dates appear in the programme ledger row
    expect(await screen.findByText('2027-04-01')).toBeTruthy();
    fireEvent.click(screen.getByText('Unlinked Cedent').closest('tr')!);
    expect(screen.getByText('2028-03-31')).toBeTruthy();

    const bindBtn = screen.getByRole('button', { name: 'Bind' }) as HTMLButtonElement;
    expect(bindBtn.disabled).toBe(false);
    fireEvent.click(bindBtn);
    expect(await screen.findByText(/Move the layer to Authorized or Firm Order first/)).toBeTruthy();
    expect(screen.getByText(/expected loss is unknown and not zero/)).toBeTruthy();

    // Inline dossier shows inception -> expiry badge and editable date inputs
    const termBadge = await screen.findByTestId('dossier-term-dates');
    expect(termBadge.textContent).toContain('2027-04-01');
    expect(termBadge.textContent).toContain('2028-03-31');
    expect((screen.getByLabelText('Inception Date') as HTMLInputElement).value).toBe('2027-04-01');
    expect((screen.getByLabelText('Expiry Date') as HTMLInputElement).value).toBe('2028-03-31');
  });

  it('locks Programme ID and Unique Code as read-only in Programme Profile and preserves immutable identifiers on save', async () => {
    const putPayloads: any[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        if (url.endsWith('/api/contracts') && method === 'GET') {
          return new Response(JSON.stringify([contractFixture]), { status: 200 });
        }
        if (url.includes('/dossier')) {
          return new Response(JSON.stringify(dossierFixture), { status: 200 });
        }
        if (url.includes('/api/contracts/prog-farmers-us-27') && method === 'PUT') {
          putPayloads.push(JSON.parse(String(init?.body ?? '{}')));
          return new Response(JSON.stringify(contractFixture), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    fireEvent.click((await screen.findByText('Farmers Group')).closest('tr')!);
    const progIdInput = (await screen.findByTestId('programme-id-readonly')) as HTMLInputElement;
    const uniqueCodeInput = screen.getByTestId('unique-code-readonly') as HTMLInputElement;

    expect(progIdInput.value).toBe('prog-farmers-us-27');
    expect(progIdInput.readOnly).toBe(true);
    expect(progIdInput.getAttribute('aria-readonly')).toBe('true');

    expect(uniqueCodeInput.value).toBe('RL-2027-001');
    expect(uniqueCodeInput.readOnly).toBe(true);
    expect(uniqueCodeInput.getAttribute('aria-readonly')).toBe('true');

    const programCodeInput = screen.getByTestId('program-code-readonly') as HTMLInputElement;
    expect(programCodeInput.value).toBe('PGM-001');
    expect(programCodeInput.readOnly).toBe(true);
    expect(programCodeInput.getAttribute('aria-readonly')).toBe('true');
    expect(screen.getByRole('combobox', { name: 'Credit Rating' }).tagName).toBe('SELECT');
    expect(screen.getByRole('combobox', { name: 'Lead Underwriter' }).tagName).toBe('SELECT');
    expect(screen.getByRole('combobox', { name: 'Pricing Analyst' }).tagName).toBe('SELECT');
    expect(screen.getByRole('combobox', { name: 'Broker' })).toBeTruthy();
    expect(screen.queryByRole('combobox', { name: 'Placing Broker' })).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Closing Broker' })).toBeNull();
    expect(screen.queryByLabelText('Deal Simulation Set')).toBeNull();
    const teamPair = screen.getByTestId('programme-team-pair');
    expect(within(teamPair).getByRole('combobox', { name: 'Lead Underwriter' })).toBeTruthy();
    expect(within(teamPair).getByRole('combobox', { name: 'Pricing Analyst' })).toBeTruthy();

    // Attempting to fire change events cannot mutate either identifier
    fireEvent.change(progIdInput, { target: { value: 'prog-hacked' } });
    fireEvent.change(uniqueCodeInput, { target: { value: 'RL-9999-XXX' } });
    fireEvent.change(programCodeInput, { target: { value: 'PGM-HACK' } });
    expect(progIdInput.value).toBe('prog-farmers-us-27');
    expect(uniqueCodeInput.value).toBe('RL-2027-001');
    expect(programCodeInput.value).toBe('PGM-001');

    // Saving profile sends the immutable uniqueCode and programCode and never sends a modified programmeId
    fireEvent.click(screen.getByRole('button', { name: 'Save Programme Profile' }));
    await waitFor(() => expect(putPayloads.length).toBe(1));
    expect(putPayloads[0].programmeId).toBeUndefined();
    expect(putPayloads[0].profile.uniqueCode).toBe('RL-2027-001');
    expect(putPayloads[0].profile.programCode).toBe('PGM-001');
    expect(putPayloads[0].broker).toBe('Broker A');
    expect(putPayloads[0].simSetId).toBeUndefined();
  });

  it('shows one Broker field and coalesces a saved closing broker when broker is blank', async () => {
    const legacy = {
      ...contractFixture,
      programmeId: 'prog-legacy-broker',
      broker: '',
      profile: {
        ...contractFixture.profile,
        placingBroker: '',
        closingBroker: 'Howden Tiger',
      },
    };
    const putPayloads: Array<Record<string, unknown>> = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        if (url.endsWith('/api/contracts') && method === 'GET') {
          return new Response(JSON.stringify([legacy]), { status: 200 });
        }
        if (url.includes('/dossier')) {
          return new Response(JSON.stringify({ ...dossierFixture, contract: legacy }), { status: 200 });
        }
        if (url.includes('/api/contracts/prog-legacy-broker') && method === 'PUT') {
          putPayloads.push(JSON.parse(String(init?.body ?? '{}')));
          return new Response(JSON.stringify(legacy), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    fireEvent.click((await screen.findByText('Farmers Group')).closest('tr')!);
    const broker = (await screen.findByRole('combobox', { name: 'Broker' })) as HTMLInputElement;
    expect(broker.value).toBe('Howden Tiger');
    expect(screen.queryByRole('combobox', { name: 'Placing Broker' })).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Closing Broker' })).toBeNull();
    expect(screen.queryByText('Simulation Set (Deal YELT)')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Save Programme Profile' }));
    await waitFor(() => expect(putPayloads.length).toBe(1));
    expect(putPayloads[0].broker).toBe('Howden Tiger');
    expect(putPayloads[0].simSetId).toBeUndefined();
    expect((putPayloads[0].profile as { closingBroker?: string }).closingBroker).toBe('Howden Tiger');
  });

  it('places Estimated signed between Written and Signed and saves that field only', async () => {
    const quoted = {
      ...contractFixture,
      programmeId: 'prog-quoted-line',
      cedentName: 'Gulf Mutual',
      programmeName: 'Gulf Wind XL',
      status: 'QUOTED',
      writtenLine: 0.2,
      signedLine: 0.12,
      estimatedSignedLine: null,
      brokeragePct: 0.04,
      profile: { ...contractFixture.profile, uniqueCode: 'RL-2027-020' },
    };
    const bound = {
      ...contractFixture,
      programmeId: 'prog-bound-line',
      cedentName: 'Bound Mutual',
      programmeName: 'Bound Wind XL',
      status: 'BOUND',
      writtenLine: 0.25,
      signedLine: 0.18,
      estimatedSignedLine: 0.11,
      brokeragePct: 0,
      profile: { ...contractFixture.profile, uniqueCode: 'RL-2027-021' },
    };
    const puts: { url: string; body: Record<string, unknown> }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        if (url.endsWith('/api/contracts') && method === 'GET') {
          return new Response(JSON.stringify([quoted, bound]), { status: 200 });
        }
        if (method === 'PUT' && url.includes('/api/contracts/')) {
          puts.push({ url, body: JSON.parse(String(init?.body ?? '{}')) });
          return new Response(JSON.stringify({ ...quoted, estimatedSignedLine: 0.15 }), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('Gulf Mutual')).toBeTruthy();
    fireEvent.click(screen.getByText('More columns'));
    for (const name of ['Fund', 'Written', 'Estimated signed', 'Signed', 'Brokerage']) {
      fireEvent.click(screen.getByRole('checkbox', { name }));
    }
    const labels = within(screen.getByTestId('deal-list'))
      .getAllByRole('columnheader')
      .map((th) => (th.textContent ?? '').replace(/[▲▼]/g, '').trim());
    expect(labels.filter((label) => ['Written', 'Estimated signed', 'Signed', 'Brokerage'].includes(label))).toEqual([
      'Written',
      'Estimated signed',
      'Signed',
      'Brokerage',
    ]);
    expect(labels).toContain('Fund');
    expect(labels).not.toContain('Per');
    expect(screen.getAllByText('J27').length).toBeGreaterThan(0);

    expect(screen.getByTestId('brokerage-prog-quoted-line').textContent).toBe('4.0%');
    expect(screen.getByTestId('brokerage-prog-bound-line').textContent).toBe('0.0%');

    const quotedLine = screen.getByTestId('estimated-signed-prog-quoted-line') as HTMLInputElement;
    const boundLine = screen.getByTestId('estimated-signed-prog-bound-line') as HTMLInputElement;
    expect(quotedLine.value).toBe('');
    expect(quotedLine.title).toMatch(/written line/i);
    expect(boundLine.value).toBe('11');
    expect(boundLine.title).toMatch(/saved on this contract/i);

    fireEvent.blur(quotedLine);
    fireEvent.change(quotedLine, { target: { value: '15' } });
    fireEvent.blur(quotedLine);
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].url).toContain('/api/contracts/prog-quoted-line');
    expect(puts[0].body).toEqual({ estimatedSignedLine: 0.15, expectedVersion: 1 });
    expect(puts[0].body).not.toHaveProperty('brokeragePct');

    fireEvent.change(boundLine, { target: { value: '' } });
    fireEvent.blur(boundLine);
    await waitFor(() => expect(puts).toHaveLength(2));
    expect(puts[1].body).toEqual({ estimatedSignedLine: null, expectedVersion: 1 });
  });

  it('defaults a new deal brokerage to 10% and saves a changed brokerage', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ContractManager onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await screen.findByText('US Wind Occ + Agg Tower');
    fireEvent.click(screen.getByText('More columns'));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Brokerage' }));
    expect(screen.getByTestId('brokerage-prog-farmers-us-27').textContent).toBe('10.0%');
    expect(screen.getByTestId('brokerage-prog-retro-unl-27').textContent).toBe('0.0%');

    fireEvent.click(screen.getByRole('button', { name: '+ New Deal' }));
    const brokerage = screen.getByLabelText('Brokerage (%)') as HTMLInputElement;
    expect(brokerage.value).toBe('10');
    fireEvent.change(brokerage, { target: { value: '4' } });
    expect(brokerage.value).toBe('4');

    fillBlankNewDeal();
    fireEvent.change(screen.getByLabelText('Brokerage (%)'), { target: { value: '4' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Contract' }));
    await waitFor(() => expect(createdPayloads.length).toBe(1));
    const layers = createdPayloads[0].layers as { brokeragePct: number }[];
    expect(layers[0].brokeragePct).toBeCloseTo(0.04);
    expect(createdPayloads[0]).not.toHaveProperty('brokeragePct');
  });
});

describe('ContractManager missing loss and rate change', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  function renderDeal(contract: object, dossier: object) {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [contract] };
        if (url.includes('/dossier')) return { ok: true, json: async () => dossier };
        if (url.includes('/layers')) return { ok: true, json: async () => [] };
        return { ok: true, json: async () => [] };
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );
  }

  it('says unknown and not available for a new deal with no loss file and no prior year', async () => {
    const bare = {
      ...contractFixture,
      programmeId: 'prog-harbour',
      priorContractId: null,
      cedentName: 'Harbour Mutual',
      programmeName: 'Atlantic Tower',
      simSetId: '',
      rol: 0.2,
      signedLine: 0.5,
      writtenLine: 0.5,
      graph: {
        ...contractFixture.graph,
        nodes: [
          {
            nodeId: 'lyr-h',
            nodeType: 'OCC_XL',
            label: 'L1',
            params: { occLimit: 20, depositPremium: 4, placedShare: 0.5 },
            position: { x: 0, y: 0 },
          },
        ],
      },
      profile: { ...contractFixture.profile, uniqueCode: 'RL-2027-706D0F', rarcTotalPct: 0, newOrRenewal: 'NEW' },
    };
    const dossier = {
      ...dossierFixture,
      contract: bare,
      renewalChain: [
        {
          programmeId: 'prog-harbour',
          uniqueCode: 'RL-2027-706D0F',
          programmeName: 'Atlantic Tower',
          treatyYear: 2027,
          renewalPeriod: 'J27',
          status: 'BOUND',
          priorContractId: null,
          limit: 20,
          attachment: 20,
          depositPremium: 4,
          rolPct: 20,
          signedLine: 0.5,
          rarcTotalPct: null,
          ourLimit: 10,
          ourPremium: 2,
          isCurrent: true,
        },
      ],
      pricingLink: {
        ...dossierFixture.pricingLink,
        programmeLossRatio: null,
        programmeExpectedLoss: null,
        noLossData: true,
        lossDataIncomplete: false,
        adjustedNodes: [
          { nodeId: 'lyr-h', nodeLabel: 'L1', nodeType: 'OCC_XL', el: 0, expectedRip: 0, elr: 0, epPoints: [] },
        ],
      },
    };
    renderDeal(bare, dossier);
    fireEvent.click((await screen.findByText('Harbour Mutual')).closest('tr')!);
    expect((await screen.findByTestId('programme-header-el')).textContent).toBe('unknown');
    expect(screen.getByText('No loss file. Expected loss is unknown, not zero.')).toBeTruthy();
    expect(screen.getByTestId('programme-header-rarc').textContent).toBe('not available');
    expect(screen.getByTestId('programme-rarc-readonly').textContent).toBe('not available');
    expect(screen.getByText('20.0% / unknown')).toBeTruthy();
    expect(screen.queryByText('$0.00m')).toBeNull();
    expect(screen.queryByText('+0.00%')).toBeNull();
    expect(screen.queryByText(/Rate increase/)).toBeNull();
    fireEvent.click(screen.getByText('More columns'));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Stored RARC' }));
    expect(screen.getByTestId('programme-header-rarc').textContent).toBe('not available');
    expect(screen.getByTestId('programme-stored-rarc').textContent).toBe('Stored RARC not entered');
    expect(screen.getAllByText('not entered').length).toBeGreaterThan(0);
  });

  it('keeps a modelled zero and an entered flat rate change as zero', async () => {
    const flat = {
      ...contractFixture,
      programmeId: 'prog-flat',
      priorContractId: null,
      cedentName: 'Flat Mutual',
      programmeName: 'Flat Tower',
      graph: {
        ...contractFixture.graph,
        nodes: [
          {
            nodeId: 'lyr-f',
            nodeType: 'OCC_XL',
            label: 'L1',
            params: { occLimit: 20, depositPremium: 4, placedShare: 1, rarcPct: 0 },
            position: { x: 0, y: 0 },
          },
        ],
      },
      profile: { ...contractFixture.profile, uniqueCode: 'RL-2027-FLAT', rarcTotalPct: 0 },
    };
    const dossier = {
      ...dossierFixture,
      contract: flat,
      pricingLink: {
        ...dossierFixture.pricingLink,
        programmeLossRatio: 0,
        programmeExpectedLoss: 0,
        noLossData: false,
        lossDataIncomplete: false,
        adjustedNodes: [
          { nodeId: 'lyr-f', nodeLabel: 'L1', nodeType: 'OCC_XL', el: 0, expectedRip: 0, elr: 0, epPoints: [] },
        ],
      },
    };
    renderDeal(flat, dossier);
    fireEvent.click((await screen.findByText('Flat Mutual')).closest('tr')!);
    expect((await screen.findByTestId('programme-header-el')).textContent).toBe('$0.00m');
    expect(screen.getByTestId('programme-header-rarc').textContent).toBe('not available');
    expect(screen.getByTestId('programme-stored-rarc').textContent).toContain('0.00%');
    expect(screen.queryByText('No loss file. Expected loss is unknown, not zero.')).toBeNull();
  });
});

describe('ContractManager Files tab', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('renames the section to Files and hides the six summary metrics', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [contractFixture] };
        if (url.includes('/dossier')) return { ok: true, json: async () => dossierFixture };
        if (url.includes('/layers')) return { ok: true, json: async () => [] };
        return { ok: true, json: async () => [] };
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );

    fireEvent.click((await screen.findByText('Farmers Group')).closest('tr')!);
    const metrics = await screen.findByTestId('programme-summary-metrics');
    expect(metrics.textContent).toContain('Our Limit');
    expect(metrics.textContent).toContain('Our Premium');
    expect(screen.queryByRole('button', { name: 'Watched folder' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Files' }));

    expect(await screen.findByTestId('programme-files-section')).toBeTruthy();
    expect(screen.queryByTestId('programme-summary-metrics')).toBeNull();
    expect(screen.queryByText('ROL / Loss Ratio')).toBeNull();
    expect(screen.queryByText('Rate change')).toBeNull();
    expect(screen.queryByText('Modelled EL (Adj)')).toBeNull();
    expect(screen.queryByText('Signed / Written')).toBeNull();
    expect(screen.queryByText(/Create a new programme/i)).toBeNull();
    const section = screen.getByTestId('programme-files-section');
    expect(section.textContent).toContain('the platform');
    expect(section.textContent?.toLowerCase()).not.toMatch(/\bdesk\b/);
    const input = screen.getByTestId('submission-file-input') as HTMLInputElement;
    expect(input.accept).toContain('.png');
    expect(input.accept).toContain('.xls');
    expect(input.accept).toContain('.md');

    fireEvent.click(screen.getByRole('button', { name: 'Programme Profile' }));
    expect((await screen.findByTestId('programme-summary-metrics')).textContent).toContain('Our Limit');
  });

  it('shows empty exposure, notes, and pricing for a programme with no uploads', async () => {
    const emptyContract = {
      ...contractFixture,
      programmeId: 'prog-amfam',
      cedentName: 'American Family',
      programmeName: 'XOL SUBMISSION',
      status: 'QUOTED',
      simSetId: '',
      graph: { ...contractFixture.graph, graphId: 'g-amfam', nodes: [], edges: [] },
    };
    const emptyDossier = {
      ...dossierFixture,
      contract: emptyContract,
      notes: [],
      claimsCount: 0,
      pricingLink: {
        graphId: 'g-amfam',
        graphVersion: 1,
        computeMs: 0,
        programmeLossRatio: 0,
        unadjustedNodes: [],
        adjustedNodes: [],
      },
      exposureLink: {
        edmDatabaseName: '',
        serverName: '',
        totalTivM: 0,
        locationCount: 0,
        geographies: [],
        granularTivM: {},
        currency: 'USD',
      },
      modelingLink: { simSet: null, upliftSet: emptyContract.upliftSet, modelRuns: [] },
      recentManifests: [],
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [emptyContract] };
        if (url.includes('/dossier')) return { ok: true, json: async () => emptyDossier };
        if (url.includes('/notes')) return { ok: true, json: async () => [] };
        if (url.includes('/claims')) return { ok: true, json: async () => [] };
        if (url.includes('/burn-cost')) {
          return {
            ok: true,
            json: async () => ({ programmeId: 'prog-amfam', averageAnnualBurnM: 0, eventRows: [], yearlyRows: [], events: [] }),
          };
        }
        return { ok: true, json: async () => [] };
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );

    fireEvent.click((await screen.findByText('American Family')).closest('tr')!);
    expect(await screen.findByTestId('dossier-row-prog-amfam')).toBeTruthy();

    fireEvent.click(await screen.findByRole('button', { name: /Underwriting Notes/ }));
    expect(await screen.findByText('No notes recorded yet.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Exposure & Audit' }));
    expect((await screen.findByTestId('dossier-no-exposure')).textContent).toContain(
      'No exposure uploaded for this programme',
    );
    expect(screen.queryByText(/Miami-Dade/)).toBeNull();
    expect(screen.queryByText(/PORT_1_RES_COAST/)).toBeNull();
  });
});

describe('Programme business type', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  function cell(programme: string, col: string): string {
    const row = screen.getByText(programme).closest('tr');
    if (!row) throw new Error(`missing row ${programme}`);
    return row.querySelector(`td[data-col="${col}"]`)?.textContent ?? '';
  }

  it('shows Long + Retro UNL for inwards retro and plain UNL for reinsurance', async () => {
    const rows = [
      contractFixture,
      {
        ...contractFixture,
        programmeId: 'prog-inwards-retro',
        cedentName: 'Harbour Retro',
        programmeName: 'Assumed Retro XL',
        direction: 'ASSUMED',
        isHedge: false,
        isInwardsRetro: true,
        structure: 'OCC_XL',
        instrument: 'UNL',
      },
      {
        ...HEDGE_MOCK_CONTRACTS[2],
      },
    ];
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: true, json: async () => rows })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );
    await screen.findByText('US Wind Occ + Agg Tower');
    expect(cell('US Wind Occ + Agg Tower', 'dir')).toBe('Long');
    expect(cell('US Wind Occ + Agg Tower', 'type')).toBe('UNL');
    expect(cell('US Wind Occ + Agg Tower', 'type')).not.toContain('Reinsurance');
    expect(cell('Assumed Retro XL', 'dir')).toBe('Long');
    expect(cell('Assumed Retro XL', 'type')).toBe('Retro UNL');
    expect(cell('Whole-Account UNL Retro XL', 'dir')).toBe('Hedge');
    expect(cell('Whole-Account UNL Retro XL', 'type')).toBe('Retro UNL');
  });

  it('sends the inwards retro flag when a programme is created and when its metadata is saved', async () => {
    const writes: { method: string; body: Record<string, unknown> }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (method === 'POST' || method === 'PUT') {
          writes.push({ method, body: JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown> });
          return { ok: true, json: async () => ({ ...contractFixture, programmeId: 'prog-new', isInwardsRetro: true }) };
        }
        if (url.endsWith('/api/contracts')) return { ok: true, json: async () => [contractFixture] };
        if (url.includes('/dossier')) return { ok: true, json: async () => dossierFixture };
        return { ok: true, json: async () => [] };
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );
    await screen.findByText('US Wind Occ + Agg Tower');
    fireEvent.click(screen.getByRole('button', { name: '+ New Deal' }));
    expect(screen.getByLabelText('New programme business type')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('New programme business type'), { target: { value: 'INWARDS_RETRO' } });
    fillBlankNewDeal();
    fireEvent.click(screen.getByRole('button', { name: 'Save Contract' }));
    await waitFor(() => expect(writes.some((row) => row.method === 'POST')).toBe(true));
    const created = writes.find((row) => row.method === 'POST');
    expect(created?.body).toMatchObject({ direction: 'ASSUMED', isHedge: false, isInwardsRetro: true });

    fireEvent.click(screen.getByText('US Wind Occ + Agg Tower').closest('tr')!);
    const business = await screen.findByLabelText('Programme business type');
    fireEvent.change(business, { target: { value: 'INWARDS_RETRO' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Programme Profile' }));
    await waitFor(() => expect(writes.some((row) => row.method === 'PUT')).toBe(true));
    const saved = writes.find((row) => row.method === 'PUT');
    expect(saved?.body).toMatchObject({ direction: 'ASSUMED', isHedge: false, isInwardsRetro: true });
  });
});
