// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchJson, postJson } from '../api/client';
import {
  PROGRAMME_STATUSES,
  type OptimizerCandidatesPage,
  type OptimizerLayerCatalogItem,
  type OptimizerMode,
  type ProgrammeStatus,
} from '../types/contracts';
import { defaultStatusesForMode } from '../utils/optimizerStatuses';
import { retroCurvesUrl } from '../utils/retroMarketCurve';
import { PortfolioOptimizer } from './PortfolioOptimizer';

vi.mock('../api/client', () => ({ fetchJson: vi.fn(), postJson: vi.fn() }));
vi.mock('../components/OptimizerCharts', () => ({
  LayerContributionBarChart: () => null,
  ParetoFrontierChart: () => null,
  PortfolioRadarChart: () => null,
  ReturnPeriodStackChart: () => null,
}));

const DEALS = [
  { programmeId: 'prog-farmers', cedentName: 'Farmers Group', status: 'BOUND' },
  { programmeId: 'prog-pacific', cedentName: 'Pacific Mutual', status: 'QUOTED' },
  { programmeId: 'prog-zed', cedentName: 'Zed Declined Re', status: 'DECLINED' },
] as const;

const METRICS = {
  expectedProfitM: 10,
  meanRocPct: 9,
  deployedCollateralM: 100,
  grossPremiumM: 20,
  expectedLossM: 8,
  elCapitalRatio: 0.05,
  riskRewardRatio: 0.1,
  tvar50M: 40,
  tvar100M: 60,
  tvar250M: 90,
  tvar500M: 110,
  tvar1000M: 120,
  var100M: 50,
  var250M: 80,
};

function dealsIn(statuses: readonly string[]) {
  return DEALS.filter((d) => statuses.includes(d.status));
}

/** Per-programme fields merged onto the frontier rows the share summary renders. */
let frontierOverrides: Record<string, Record<string, unknown>> = {};
/** Extra frontier rows appended after the catalogue deals. */
let frontierExtraLayers: Record<string, unknown>[] = [];

const HEDGE: OptimizerLayerCatalogItem = {
  layerKey: 'cand-retro-ilw-fl',
  programmeId: 'cand-retro-ilw-fl',
  layerId: 'cand-retro-ilw-fl',
  cedentName: 'ILW Market Hedge',
  programmeName: 'Retro FL ILW',
  layerName: 'Retro FL ILW',
  direction: 'EXTERNAL_RETRO',
  status: 'PLANNED',
  regionPerils: ['US-FL-WS'],
  currentShare: 0,
  limit1xM: 0,
  premium1xM: 5,
  el1xM: 0.6,
  expectedProfit1xM: -4.4,
  rolPct: 20,
  defaultMinShare: 0,
  defaultMaxShare: 1,
};

/** When false, the bound retro is quoted and no longer in force on the next candidates response. */
let hedgeInForce = true;
/** When true, the candidates page also pins the quoted retro structures James sees in the share summary. */
let includeQuotedHedges = false;

function candidatesPage(url: string): OptimizerCandidatesPage {
  const qs = new URL(url, 'http://x').searchParams;
  const picked = qs.getAll('includedStatuses') as ProgrammeStatus[];
  const mode = qs.get('mode') as OptimizerMode;
  const defaults = defaultStatusesForMode(mode);
  const statuses = picked.length ? picked : defaults;
  const deals = dealsIn(statuses);
  return {
    mode,
    view: 'ADJUSTED',
    includedStatuses: statuses,
    defaultStatuses: defaults,
    usesDefaultStatuses: !picked.length,
    statusCounts: PROGRAMME_STATUSES.map((status) => ({
      status,
      programmes: DEALS.filter((d) => d.status === status).length,
      included: statuses.includes(status),
      defaultIncluded: defaults.includes(status),
    })),
    universeProgrammes: deals.length,
    matchedProgrammes: 60,
    search: qs.get('search') ?? '',
    limit: Number(qs.get('limit')),
    offset: Number(qs.get('offset')),
    programmeIds: deals.map((d) => d.programmeId),
    layers: [
      ...deals.map((d) => ({
        layerKey: `${d.programmeId}::lyr`,
        programmeId: d.programmeId,
        layerId: 'lyr',
        cedentName: d.cedentName,
        programmeName: 'Cat XL',
        layerName: '1st Cat XL',
        direction: 'ASSUMED' as const,
        status: d.status,
        regionPerils: ['US-FL-WS'],
        currentShare: 0.5,
        limit1xM: 20,
        premium1xM: 3,
        el1xM: 1,
        expectedProfit1xM: 2,
        rolPct: 15,
        defaultMinShare: 0,
        defaultMaxShare: 1.0,
      })),
      // Still on the book, but quoted, so keep-in-force no longer holds it.
      ...(!hedgeInForce && hedgeMatchesSearch({ ...IN_FORCE_HEDGE, status: 'QUOTED' }, qs.get('search') ?? '')
        ? [{ ...IN_FORCE_HEDGE, status: 'QUOTED' as const }]
        : []),
    ],
    retroCandidate: HEDGE,
    inForceHedgeLayers: hedgeInForce
      ? [IN_FORCE_HEDGE].filter((layer) => hedgeMatchesSearch(layer, qs.get('search') ?? ''))
      : [],
    openHedgeLayers: includeQuotedHedges
      ? QUOTED_HEDGES.filter((layer) => hedgeMatchesSearch(layer, qs.get('search') ?? ''))
      : [],
  };
}

/** Same fields the candidates search uses: cedent, programme name, and programme id. */
function hedgeMatchesSearch(layer: OptimizerLayerCatalogItem, search: string): boolean {
  const term = search.trim().toLowerCase();
  if (!term) return true;
  return `${layer.cedentName} ${layer.programmeName} ${layer.programmeId}`.toLowerCase().includes(term);
}

const OFFPAGE: OptimizerLayerCatalogItem = {
  layerKey: 'prog-offpage::lyr',
  programmeId: 'prog-offpage',
  layerId: 'lyr',
  cedentName: 'Offpage Mutual',
  programmeName: 'Cat XL',
  layerName: 'SCS Occ XL — 30m xs 35m',
  direction: 'ASSUMED',
  status: 'BOUND',
  regionPerils: ['US-FL-WS'],
  currentShare: 0.2,
  limit1xM: 30,
  premium1xM: 4,
  attachment1xM: 35,
  el1xM: 0.29,
  expectedProfit1xM: 3,
  rolPct: 13,
  defaultMinShare: 0,
  defaultMaxShare: 1,
};

const QUOTED_HEDGES: OptimizerLayerCatalogItem[] = [
  {
    layerKey: 'prog-unl-book::L1',
    programmeId: 'prog-unl-book',
    layerId: 'L1',
    cedentName: 'RoaringLion UNL Book',
    programmeName: 'Whole-Account UNL Retro XL',
    layerName: 'Whole-Account UNL Retro XL 35m xs 45m',
    direction: 'EXTERNAL_RETRO',
    status: 'QUOTED',
    regionPerils: [],
    currentShare: 1,
    limit1xM: 35,
    premium1xM: 4,
    attachment1xM: 45,
    el1xM: 0.5,
    expectedProfit1xM: -1,
    rolPct: 11,
    defaultMinShare: 0,
    defaultMaxShare: 1,
  },
  {
    layerKey: 'prog-syn-038::L1',
    programmeId: 'prog-syn-038',
    layerId: 'L1',
    cedentName: 'RoaringLion UNL Retro',
    programmeName: 'Whole-Account Aggregate UNL Retro XL',
    layerName: 'Whole-Acct Agg Retro',
    direction: 'EXTERNAL_RETRO',
    status: 'QUOTED',
    regionPerils: [],
    currentShare: 1,
    limit1xM: 25,
    premium1xM: 3.5,
    attachment1xM: 55,
    el1xM: 0.4,
    expectedProfit1xM: -1,
    rolPct: 14,
    defaultMinShare: 0,
    defaultMaxShare: 1,
  },
];

const IN_FORCE_HEDGE: OptimizerLayerCatalogItem = {
  layerKey: 'prog-syn-037::L1',
  programmeId: 'prog-syn-037',
  layerId: 'L1',
  cedentName: 'RoaringLion UNL Retro',
  programmeName: 'US Peak Wind UNL Retro XL',
  layerName: 'US Wind UNL Retro',
  direction: 'EXTERNAL_RETRO',
  status: 'BOUND',
  regionPerils: ['US-FL-WS'],
  currentShare: 1,
  limit1xM: 30,
  premium1xM: 3.3,
  attachment1xM: 80,
  el1xM: 0.4,
  expectedProfit1xM: -1,
  rolPct: 11,
  defaultMinShare: 0,
  defaultMaxShare: 1,
};

function bookCatalog(url: string): OptimizerLayerCatalogItem[] {
  const page = candidatesPage(url);
  const book = hedgeInForce ? [...page.layers, OFFPAGE, IN_FORCE_HEDGE] : [...page.layers, OFFPAGE];
  return includeQuotedHedges ? [...book, ...QUOTED_HEDGES] : book;
}

function baselineResponse() {
  return {
    mode: 'FORWARD_PLANNING',
    view: 'ADJUSTED',
    includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
    fundCapitalM: 450,
    deployedCapitalM: 100,
    meanRocPct: 9,
    constraintEvaluations: [
      {
        key: 'fund_capital',
        label: 'Deployed Capital <= Fund Capital',
        currentValue: 100,
        targetValue: 450,
        delta: 350,
        unit: '$M',
        comparator: '<=',
        status: 'PASS',
      },
      {
        key: 'el_cap',
        label: 'Max EL / Capital Ratio',
        currentValue: 0.05,
        targetValue: 0.35,
        delta: 0.3,
        unit: 'ratio',
        comparator: '<=',
        status: 'PASS',
      },
    ],
    computeMs: 4,
  };
}

function routeOptimizerPost(url: string, body?: unknown) {
  if (url.startsWith('/api/optimizer/runs')) {
    return { runId: 'opt-posted', savedAt: '2026-12-04T15:00:00Z', ...(body as object) };
  }
  if (url.startsWith('/api/optimizer/baseline')) {
    return baselineResponse();
  }
  if (url.startsWith('/api/optimizer/retro-apply')) {
    const req = (body ?? {}) as { layers?: { structure: string; limitM: number; attachmentM: number; linePct: number; rolPct: number }[]; status?: string };
    const created = (req.layers ?? []).map((l, idx) => ({
      programmeId: `prog-retro-created-${idx + 1}`,
      programmeName: `Retro ${l.structure === 'AGGREGATE' ? 'Agg XL' : 'Cat XL'} ${l.limitM}M xs ${l.attachmentM.toFixed(1)}M`,
      structure: l.structure === 'AGGREGATE' ? 'AGG_XL' : 'OCC_XL',
      status: req.status ?? 'QUOTED',
      signedLine: l.linePct / 100,
      limit: l.limitM,
      attachment: l.attachmentM,
      depositPremium: (l.limitM * l.rolPct) / 100,
      rol: l.rolPct / 100,
    }));
    return { createdContracts: created, count: created.length, status: req.status ?? 'QUOTED' };
  }
  return exploreResponse(body as { includedStatuses: ProgrammeStatus[] | null; suggestRetroFromMarket?: boolean; lockInForceHedges?: boolean });
}

function frontierLayer(
  d: { programmeId: string; cedentName: string; status: string },
  extra: Record<string, unknown> = {},
) {
  return {
    layerKey: `${d.programmeId}::lyr`,
    programmeId: d.programmeId,
    layerId: 'lyr',
    cedentName: d.cedentName,
    programmeName: 'Cat XL',
    layerName: '1st Cat XL',
    direction: 'ASSUMED',
    status: d.status,
    regionPerils: ['US-FL-WS'],
    currentShare: 0.5,
    optimalShare: 0.75,
    deltaShare: 0.25,
    optimalLimitM: 15,
    optimalPremiumM: 2.25,
    optimalElM: 0.75,
    optimalExpectedProfitM: 1.5,
    coTvar100M: 5,
    coTvar250M: 8,
    coTvar250Pct: 30,
    coVar250M: 7,
    coVar250Pct: 30,
    ...extra,
  };
}

function exploreResponse(payload: { includedStatuses: ProgrammeStatus[] | null; suggestRetroFromMarket?: boolean; lockInForceHedges?: boolean }) {
  const statuses = payload.includedStatuses ?? defaultStatusesForMode('FORWARD_PLANNING');
  const layers = [...dealsIn(statuses).map((d) => frontierLayer(d, frontierOverrides[d.programmeId])),
    ...frontierExtraLayers,
  ...(includeQuotedHedges
    ? QUOTED_HEDGES.map((hedge) => ({
        layerKey: hedge.layerKey,
        programmeId: hedge.programmeId,
        layerId: hedge.layerId,
        cedentName: hedge.cedentName,
        programmeName: hedge.programmeName,
        layerName: hedge.layerName,
        direction: hedge.direction,
        status: hedge.status,
        regionPerils: hedge.regionPerils,
        currentShare: hedge.currentShare,
        optimalShare: 0.9,
        deltaShare: -0.1,
        limit1xM: hedge.limit1xM,
        attachment1xM: hedge.attachment1xM,
        optimalLimitM: 0,
        optimalPremiumM: hedge.premium1xM * 0.9,
        optimalElM: (hedge.el1xM ?? 0) * 0.9,
        optimalExpectedProfitM: (hedge.expectedProfit1xM ?? 0) * 0.9,
        coTvar100M: 1,
        coTvar250M: 1,
        coTvar250Pct: 1,
        coVar250M: 1,
        coVar250Pct: 1,
      }))
    : []),
  ];
  const retroStack = payload.suggestRetroFromMarket
    ? {
        layers: [
          {
            structure: 'OCCURRENCE' as const,
            stackPosition: 1,
            addedStep: 1,
            attachmentM: 30,
            limitM: 25,
            exhaustM: 55,
            linePct: 50,
            lineLimitM: 12.5,
            lolPct: 10,
            rolPct: 14,
            premiumM: 1.75,
            expectedRecoveryM: 1.25,
            netCostM: 0.5,
            tvar250ReliefM: 11,
            attachProbabilityPct: 12,
            exhaustProbabilityPct: 2,
          },
          {
            structure: 'OCCURRENCE' as const,
            stackPosition: 2,
            addedStep: 2,
            attachmentM: 55,
            limitM: 25,
            exhaustM: 80,
            linePct: 100,
            lineLimitM: 25,
            lolPct: 3,
            rolPct: 10,
            premiumM: 2.5,
            expectedRecoveryM: 0.75,
            netCostM: 1.75,
            tvar250ReliefM: 20,
            attachProbabilityPct: 2,
            exhaustProbabilityPct: 0.5,
          },
        ],
        premiumM: 4.25,
        expectedRecoveryM: 2,
        netCostM: 2.25,
        lineLimitM: 37.5,
        gross: { expectedLossM: 42, var100M: 80, tvar250M: 100 },
        current: { expectedLossM: 40, var100M: 72, tvar250M: 90 },
        after: { expectedLossM: 38, var100M: 50, tvar250M: 59 },
        tvar250ReliefM: 31,
        var100ReliefM: 22,
        considered: 12,
        costOfCapitalPct: 10,
        notes: [],
      }
    : null;
  return {
    mode: 'FORWARD_PLANNING',
    granularity: 'LAYER',
    view: 'ADJUSTED',
    includedStatuses: statuses,
    computeMs: 12,
    initialPortfolio: METRICS,
    initialLayers: layers,
    recommendedIndex: 0,
    inForceHedges:
      payload.lockInForceHedges !== false
        ? [
            {
              programmeId: 'prog-hedge-1',
              name: 'US Peak Wind UNL Retro XL',
              structure: 'OCC_XL',
              status: 'BOUND',
              linePct: 100,
              premiumM: 3.3,
              expectedRecoveryM: 0.3,
            },
          ]
        : [],
    frontier: [
      {
        pointIndex: 0,
        targetTvar250M: 115,
        status: 'Optimal',
        solver: 'HiGHS LP',
        metrics: payload.suggestRetroFromMarket
          ? { ...METRICS, retroPremiumM: 7.55, retroExpectedRecoveryM: 2.3, tvar250M: 59 }
          : METRICS,
        layers,
        constraints: [],
        returnPeriodContributions: [],
        retroStack,
      },
    ],
  };
}

const fetchMock = vi.mocked(fetchJson);
const postMock = vi.mocked(postJson);

function candidateUrls(): URLSearchParams[] {
  return fetchMock.mock.calls
    .map(([url]) => String(url))
    .filter((url) => url.includes('/api/optimizer/candidates'))
    .map((url) => new URL(url, 'http://x').searchParams);
}

interface ExplorePayload {
  includedStatuses: ProgrammeStatus[] | null;
  mode: string;
  objective?: string;
  lockInForceHedges?: boolean;
  layerBounds: { layerKey: string; minShare: number; maxShare: number; locked: boolean; excluded?: boolean }[];
}

function lastExplorePayload() {
  const calls = postMock.mock.calls.filter(([url]) => url.startsWith('/api/optimizer/explore'));
  return calls[calls.length - 1][1] as ExplorePayload;
}

/** Solve, frontier, and explore posts. Baseline reads are not a run. */
function solverPosts() {
  return postMock.mock.calls.filter(([url]) =>
    /\/api\/optimizer\/(solve|frontier|explore)(\?|$)/.test(String(url)),
  );
}

/** Add a Tail VaR row and set its return period and max. A new row starts at 1-in-500. */
function addTvarConstraint(period: number, maxTvarM: number) {
  fireEvent.click(screen.getByRole('button', { name: '+ TVaR Cap' }));
  const periodSelects = screen.getAllByLabelText(/TVaR return period /);
  fireEvent.change(periodSelects[periodSelects.length - 1], { target: { value: String(period) } });
  const maxInputs = screen.getAllByLabelText(`Max 1-in-${period} TVaR $M`);
  fireEvent.change(maxInputs[maxInputs.length - 1], { target: { value: String(maxTvarM) } });
}

function browserStorageSnapshot(): string {
  const read = (store: Storage) =>
    Object.keys(store)
      .sort()
      .map((key) => `${key}=${store.getItem(key)}`)
      .join('\n');
  return `local\n${read(localStorage)}\nsession\n${read(sessionStorage)}`;
}

/** Run the explorer from the config tab and return the request it sent. */
async function runAndGetPayload(): Promise<ExplorePayload> {
  const beforeExplore = postMock.mock.calls.filter(([url]) => url.startsWith('/api/optimizer/explore')).length;
  fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
  await waitFor(() =>
    expect(postMock.mock.calls.filter(([url]) => url.startsWith('/api/optimizer/explore')).length).toBe(
      beforeExplore + 1,
    ),
  );
  const payload = lastExplorePayload();
  fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
  return payload;
}

function rowFor(cedent: string): HTMLElement {
  const row = screen.getAllByText(cedent)[0].closest('tr');
  if (!row) throw new Error(`no table row for ${cedent}`);
  return row;
}

async function openConfig() {
  fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
  return (await screen.findByRole('checkbox', { name: /^DECLINED\b/ })) as HTMLInputElement;
}

describe('PortfolioOptimizer deal status selection', () => {
  beforeEach(() => {
    hedgeInForce = true;
    frontierOverrides = {};
    frontierExtraLayers = [];
    includeQuotedHedges = false;
    fetchMock.mockImplementation(async (url: string) => {
      const target = String(url);
      if (target.startsWith('/api/optimizer/runs')) return [] as never;
      return (target.includes('/api/optimizer/layers') ? bookCatalog(target) : candidatesPage(target)) as never;
    });
    postMock.mockImplementation(async (url: string, body?: unknown) => routeOptimizerPost(url, body) as never);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('opens the method notes from the side, outside the optimizer steps', async () => {
    const methodBtn = screen.getByRole('button', { name: 'Method' });
    const steps = screen.getByRole('group', { name: 'Optimizer steps' });
    expect(steps.contains(methodBtn)).toBe(false);
    expect(methodBtn.className).toContain('method-side');
    expect(methodBtn.className).not.toContain('active');
    fireEvent.click(methodBtn);
    expect(methodBtn.className).toContain('active');
    const note = screen.getByTestId('optimizer-methodology');
    expect(note.textContent).toMatch(/Return on trust collateral/);
    expect(note.textContent).toMatch(/expected underwriting profit/);
    expect(note.textContent).toMatch(/one reinstatement at 100%/);
    expect(screen.queryByLabelText('Primary objective')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    expect(screen.getByLabelText('Primary objective')).toBeTruthy();
    expect(screen.queryByTestId('optimizer-methodology')).toBeNull();
  });

  it('opens on the 1. Optimization Config tab by default', async () => {
    const configBtn = screen.getByRole('button', { name: '1. Optimization Config' });
    expect(configBtn.className).toContain('active');
    expect(screen.getByText('Objectives & Solver Settings')).toBeTruthy();
  });

  it('does not solve, sweep, or explore until Run Frontier Explorer is clicked', async () => {
    await screen.findAllByText('Farmers Group');
    await waitFor(() =>
      expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/optimizer/baseline'))).toBe(true),
    );
    expect(solverPosts()).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() => expect(solverPosts()).toHaveLength(1));
    expect(String(solverPosts()[0][0])).toMatch(/^\/api\/optimizer\/explore\?/);
  });

  it('builds the portfolio from the default statuses until the user changes them', async () => {
    await screen.findAllByText('Farmers Group');
    expect(solverPosts()).toEqual([]);
    expect(candidateUrls().every((qs) => qs.getAll('includedStatuses').length === 0)).toBe(true);
    expect(within(rowFor('Farmers Group')).getByText('BOUND')).toBeTruthy();
    expect(within(rowFor('Pacific Mutual')).getByText('QUOTED')).toBeTruthy();
    expect(screen.queryByText('Zed Declined Re')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() => expect(lastExplorePayload().includedStatuses).toBeNull());

    const declined = await openConfig();
    expect(declined.checked).toBe(false);
    expect((screen.getByRole('checkbox', { name: /^BOUND\b/ }) as HTMLInputElement).checked).toBe(true);
  });

  it('includes declined deals once Declined is ticked and marks them in every table', async () => {
    fireEvent.click(await openConfig());

    // The deal list is re-queried with the wider status filter and shows the declined deal's status.
    await waitFor(() => expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toContain('DECLINED'));
    const defaults = defaultStatusesForMode('FORWARD_PLANNING');
    expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toEqual(
      PROGRAMME_STATUSES.filter((s) => s === 'DECLINED' || defaults.includes(s)),
    );
    const listed = await waitFor(() => rowFor('Zed Declined Re'));
    expect(within(listed).getByText('DECLINED')).toBeTruthy();
    expect(listed.className).toContain('row-off-risk');
    expect(screen.getByText(/Custom selection/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() => expect(lastExplorePayload().includedStatuses).toContain('DECLINED'));
    expect(lastExplorePayload().includedStatuses).toContain('BOUND');

    // Results dashboard: the declined deal is in the share summary with its status.
    const shareRow = await waitFor(() => rowFor('Zed Declined Re'));
    expect(within(shareRow).getByText('DECLINED')).toBeTruthy();
    expect(shareRow.className).toContain('row-off-risk');
    expect(screen.getByText(/includes deals that are not on risk \(1 DECLINED\)/)).toBeTruthy();

    // Portfolio dashboard: a Status column shows every deal's status.
    fireEvent.click(screen.getByRole('button', { name: '3. Portfolio Dashboard' }));
    expect(screen.getByRole('columnheader', { name: 'Status' })).toBeTruthy();
    expect(within(rowFor('Zed Declined Re')).getByText('DECLINED')).toBeTruthy();
    expect(within(rowFor('Farmers Group')).getByText('BOUND')).toBeTruthy();
  });

  it('keeps the share summary to one scrolling line and sorts every column', async () => {
    frontierOverrides = {
      'prog-farmers': { deltaShare: -0.1, optimalShare: 0.4, currentShare: 0.5 },
      'prog-pacific': {
        layerName: 'Whole-Acct Agg Retro — 25m xs 55m · 25m event cap',
        status: 'AUTHORIZED',
        deltaShare: 0.05,
        optimalShare: 0.55,
        currentShare: 0.5,
      },
    };
    frontierExtraLayers = [
      frontierLayer(
        { programmeId: 'prog-retro-unl', cedentName: 'RoaringLion UNL Book', status: 'QUOTED' },
        {
          layerName: 'Whole-Account UNL Retro XL — 35m xs 45m (1@100%)',
          direction: 'EXTERNAL_RETRO',
          status: 'QUOTED',
          currentShare: 1,
          optimalShare: 0.9,
          deltaShare: 0.2,
        },
      ),
    ];

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    const hedge = await waitFor(() => rowFor('RoaringLion UNL Book'));
    const hedgeText = hedge.textContent ?? '';
    expect(hedgeText).toMatch(/RoaringLion UNL Book · Whole-Account UNL Retro XL/);
    expect(hedgeText).not.toMatch(/35m xs 45m/);
    expect(within(hedge).getByText('QUOTED')).toBeTruthy();
    expect(within(hedge).getByText('90.0%')).toBeTruthy();
    expect(within(hedge).getByText('$35m')).toBeTruthy();
    expect(within(hedge).getByText('$45m')).toBeTruthy();
    expect(within(hedge).getByText('1@100%')).toBeTruthy();
    expect(hedge.querySelectorAll('.layer-name-text')).toHaveLength(1);

    const pacific = rowFor('Pacific Mutual');
    expect(pacific.textContent).toMatch(/Pacific Mutual · Whole-Acct Agg Retro/);
    expect(within(pacific).getByText('AUTHORIZED')).toBeTruthy();
    expect(within(pacific).getByText('$25m')).toBeTruthy();
    expect(within(pacific).getByText('$55m')).toBeTruthy();
    expect(within(pacific).getByText('—')).toBeTruthy();

    const farmers = rowFor('Farmers Group');
    expect(within(farmers).getByText('BOUND')).toBeTruthy();
    expect(farmers.textContent).not.toMatch(/1st Cat XL —/);

    const scroller = screen.getByTestId('share-summary-scroll');
    expect(scroller.style.maxHeight).toBe('240px');
    expect(scroller.style.overflowY).toBe('auto');
    expect(scroller.querySelector('thead')).toBeTruthy();

    const header = (name: string) =>
      within(scroller).getByRole('columnheader', { name: (accessibleName) => accessibleName === name });
    for (const name of ['Cedent', 'Status', 'Share', 'Δ Share', 'Lim', 'xs', 'Reinst.']) {
      expect(header(name)).toBeTruthy();
    }

    const names = () =>
      [...scroller.querySelectorAll('tbody tr')].map((row) => row.textContent ?? '');
    expect(names()[0]).toMatch(/Farmers Group/);

    fireEvent.click(within(header('Lim')).getByRole('button'));
    expect(names().map((text) => text.match(/Farmers Group|Pacific Mutual|RoaringLion UNL Book/)?.[0])).toEqual([
      'Pacific Mutual',
      'RoaringLion UNL Book',
      'Farmers Group',
    ]);

    fireEvent.click(within(header('xs')).getByRole('button'));
    expect(names()[0]).toMatch(/RoaringLion UNL Book/);
    expect(names()[1]).toMatch(/Pacific Mutual/);

    fireEvent.click(within(header('Status')).getByRole('button'));
    expect(names().map((text) => text.match(/AUTHORIZED|BOUND|QUOTED/)?.[0])).toEqual(['AUTHORIZED', 'BOUND', 'QUOTED']);

    fireEvent.click(within(header('Reinst.')).getByRole('button'));
    expect(names()[0]).toMatch(/RoaringLion UNL Book/);
    expect(header('Reinst.').getAttribute('aria-sort')).toBe('ascending');
  });

  it('lists book lines and the hedges this point buys, not every synthetic candidate', async () => {
    const sharedName = 'Retro Cat XL 25 xs 30.0';
    const economics = {
      optimalLimitM: 0,
      optimalPremiumM: 1,
      optimalElM: 0.2,
      optimalExpectedProfitM: -0.8,
      coTvar100M: 0,
      coTvar250M: 0,
      coTvar250Pct: 0,
      coVar250M: 0,
      coVar250Pct: 0,
      premium1xM: 2,
      limit1xM: 0,
    };
    const layer = (
      layerKey: string,
      cedentName: string,
      layerName: string,
      direction: string,
      status: string,
      currentShare: number,
      optimalShare: number,
    ) =>
      frontierLayer(
        { programmeId: layerKey, cedentName, status },
        {
          layerKey,
          programmeId: layerKey,
          layerName,
          direction,
          currentShare,
          optimalShare,
          deltaShare: Number((optimalShare - currentShare).toFixed(4)),
          ...economics,
        },
      );
    const originals = [
      layer('prog-farmers::lyr', 'Farmers Group', '1st Cat XL', 'ASSUMED', 'BOUND', 0.5, 0.75),
      layer('prog-unwind::lyr', 'Unwind Mutual', 'Cat XL', 'ASSUMED', 'BOUND', 0.4, 0),
      layer('prog-dormant::lyr', 'Dormant Mutual', 'Cat XL', 'ASSUMED', 'BOUND', 0, 0),
      layer('prog-held-retro::lyr', 'Held Retro', 'In-force UNL Retro', 'EXTERNAL_RETRO', 'BOUND', 1, 0),
      layer('prog-planned-hedge::lyr', 'Planned Book Hedge', 'Open retro', 'EXTERNAL_RETRO', 'PLANNED', 0.2, 0.4),
    ];
    const menu = (
      bought25: number,
      ilw: number,
      extra: ReturnType<typeof layer>[] = [],
    ) => [
      layer('retro-mkt-occurrence-25-xs-30.0', 'Retro Market', sharedName, 'EXTERNAL_RETRO', 'PLANNED', 0, bought25),
      layer('retro-mkt-aggregate-25-xs-30.0', 'Retro Market', sharedName, 'EXTERNAL_RETRO', 'PLANNED', 0, 0),
      layer('retro-mkt-occurrence-10-xs-20.0', 'Retro Market', 'Retro Cat XL 10 xs 20.0', 'EXTERNAL_RETRO', 'PLANNED', 0, 0),
      layer('retro-mkt-occurrence-5-xs-5.0', 'Retro Market', 'Retro Cat XL 5 xs 5.0', 'EXTERNAL_RETRO', 'PLANNED', 0, 0.0004),
      layer('cand-retro-ilw-fl', 'ILW Market Hedge', 'Retro FL ILW', 'EXTERNAL_RETRO', 'PLANNED', 0, ilw),
      ...extra,
    ];
    const point0Layers = [...originals, ...menu(0.5, 0)];
    const point1Layers = [
      ...originals,
      ...menu(0, 0.2, [
        layer('retro-mkt-aggregate-15-xs-40.0', 'Retro Market', 'Retro Agg XL 15 xs 40.0', 'EXTERNAL_RETRO', 'PLANNED', 0, 0.8),
      ]),
    ];
    const point = (pointIndex: number, layers: ReturnType<typeof layer>[], ret: number) => ({
      pointIndex,
      targetTvar250M: 100 + pointIndex,
      status: 'Optimal',
      solver: 'HiGHS LP',
      metrics: { ...METRICS, returnToTvar250: ret, riskRewardRatio: ret, expectedProfitM: 30 - pointIndex },
      layers,
      constraints: [],
      returnPeriodContributions: [],
      retroStack: null,
    });
    const response = {
      mode: 'FORWARD_PLANNING',
      granularity: 'LAYER',
      view: 'ADJUSTED',
      includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      computeMs: 18,
      initialPortfolio: METRICS,
      initialLayers: point0Layers,
      recommendedIndex: 0,
      frontier: [point(0, point0Layers, 0.4), point(1, point1Layers, 0.1)],
    };
    postMock.mockImplementation(async (url: string, body?: unknown) => {
      const target = String(url);
      if (target.startsWith('/api/optimizer/explore')) return response as never;
      if (target.startsWith('/api/branches')) return { branchId: 'br-1', name: 'Frontier branch' } as never;
      return routeOptimizerPost(target, body) as never;
    });

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    const summary = await waitFor(() => {
      const panel = screen.getByText(/Share Summary/).closest('.panel') as HTMLElement;
      expect(panel.textContent).toContain('Unwind Mutual');
      return panel;
    });
    const shareText = () => screen.getByTestId('share-summary-scroll').textContent ?? '';
    expect(shareText()).toContain('Dormant Mutual');
    expect(shareText()).toContain('Held Retro');
    expect(shareText()).toContain('50.0%');
    expect(shareText().split(sharedName).length - 1).toBe(1);
    expect(shareText()).not.toContain('10 xs 20.0');
    expect(shareText()).not.toContain('5 xs 5.0');
    expect(shareText()).not.toContain('ILW Market Hedge');
    expect(within(summary).getAllByText('Proposed hedge')).toHaveLength(1);
    expect(within(summary).getAllByText('HEDGE CANDIDATE')).toHaveLength(1);
    const bought = within(summary).getByText('50.0%').closest('tr') as HTMLElement;
    expect(within(bought).getByText('Proposed hedge')).toBeTruthy();
    expect(within(bought).queryByText('HEDGE CANDIDATE')).toBeNull();
    expect(within(bought).queryByText('BOUND')).toBeNull();
    const plannedBook = within(summary).getByText('Planned Book Hedge').closest('tr') as HTMLElement;
    expect(within(plannedBook).getByText('HEDGE CANDIDATE')).toBeTruthy();
    expect(within(plannedBook).queryByText('Proposed hedge')).toBeNull();
    const unwind = within(summary).getByText('Unwind Mutual').closest('tr') as HTMLElement;
    expect(within(unwind).getByText('0.0%')).toBeTruthy();
    const held = within(summary).getByText('Held Retro').closest('tr') as HTMLElement;
    expect(within(held).getByText('0.0%')).toBeTruthy();
    expect(within(held).getByText('HEDGE')).toBeTruthy();
    expect(within(held).getByText('BOUND')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '3. Portfolio Dashboard' }));
    const layerHeading = await screen.findByText(/Layer Summary/);
    expect(layerHeading.closest('.panel')?.textContent).not.toContain('10 xs 20.0');
    expect(layerHeading.closest('.panel')?.textContent).toContain('Held Retro');
    expect(layerHeading.closest('.panel')?.textContent).toContain('Proposed hedge');
    fireEvent.change(screen.getByLabelText('Saved run name'), { target: { value: 'Peak book' } });
    fireEvent.submit(screen.getByLabelText('Saved run name').closest('form') as HTMLFormElement);
    await waitFor(() =>
      expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/optimizer/runs'))).toBe(true),
    );
    const saved = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/runs')).at(-1)?.[1] as {
      layers: { layerKey: string; status: string; optimalShare: number }[];
    };
    expect(saved.layers.map((item) => item.layerKey)).toEqual(point0Layers.map((item) => String(item.layerKey)));
    expect(saved.layers.find((item) => item.layerKey === 'retro-mkt-occurrence-25-xs-30.0')).toMatchObject({
      status: 'PLANNED',
      optimalShare: 0.5,
    });

    fireEvent.click(screen.getByRole('button', { name: '2. Results Dashboard' }));
    fireEvent.change(screen.getByRole('slider', { name: 'Frontier point scrubber' }), { target: { value: '1' } });
    await screen.findByText(/Point 2 of 2/);
    const next = screen.getByTestId('share-summary-scroll').textContent ?? '';
    expect(next).toContain('Unwind Mutual');
    expect(next).toContain('Held Retro');
    expect(next).toContain('Dormant Mutual');
    expect(next).toContain('15 xs 40.0');
    expect(next).toContain('80.0%');
    expect(next).toContain('ILW Market Hedge');
    expect(next).toContain('20.0%');
    expect(next).not.toContain(sharedName);
    expect(next).not.toContain('10 xs 20.0');
    expect(next.split('Proposed hedge').length - 1).toBe(2);
    expect(next.split('HEDGE CANDIDATE').length - 1).toBe(1);

    fireEvent.click(screen.getByRole('button', { name: 'Fork Point → Portfolio Branch' }));
    await waitFor(() =>
      expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/branches'))).toBe(true),
    );
    const fork = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/branches')).at(-1)?.[1] as {
      signedLineOverrides: Record<string, number>;
    };
    expect(fork.signedLineOverrides['prog-unwind::lyr']).toBe(0);
    expect(fork.signedLineOverrides['prog-dormant::lyr']).toBe(0);
    expect(fork.signedLineOverrides['prog-farmers::lyr']).toBe(0.75);
    expect(fork.signedLineOverrides['retro-mkt-aggregate-15-xs-40.0']).toBeUndefined();
    expect(fork.signedLineOverrides['cand-retro-ilw-fl']).toBeUndefined();
  });

  it('shows treaty limit and retention when the layer label has no xs', async () => {
    frontierExtraLayers = [
      frontierLayer(
        { programmeId: 'prog-hedge-bare', cedentName: 'Bare Hedge Cedent', status: 'QUOTED' },
        {
          layerName: 'Whole-Account UNL Retro XL',
          direction: 'EXTERNAL_RETRO',
          status: 'QUOTED',
          currentShare: 1,
          optimalShare: 0.5,
          deltaShare: -0.5,
          limit1xM: 0,
          contractLimit1xM: 40,
          attachment1xM: 70,
        },
      ),
      frontierLayer(
        { programmeId: 'prog-assumed-bare', cedentName: 'Bare Assumed Cedent', status: 'BOUND' },
        {
          layerName: 'Cat XL',
          limit1xM: 0,
          contractLimit1xM: 18,
          attachment1xM: 22,
          deltaShare: 0.1,
        },
      ),
    ];

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    const hedge = await waitFor(() => rowFor('Bare Hedge Cedent'));
    expect(hedge.textContent).not.toMatch(/\$0/);
    expect(within(hedge).getByText('$40m')).toBeTruthy();
    expect(within(hedge).getByText('$70m')).toBeTruthy();

    const assumed = rowFor('Bare Assumed Cedent');
    expect(within(assumed).getByText('$18m')).toBeTruthy();
    expect(within(assumed).getByText('$22m')).toBeTruthy();

    const scroller = screen.getByTestId('share-summary-scroll');
    const lim = within(scroller).getByRole('columnheader', {
      name: (accessibleName: string) => accessibleName === 'Lim',
    });
    fireEvent.click(within(lim).getByRole('button'));
    const order = [...scroller.querySelectorAll('tbody tr')].map((row) => row.textContent ?? '');
    const hedgeAt = order.findIndex((text) => text.includes('Bare Hedge Cedent'));
    const assumedAt = order.findIndex((text) => text.includes('Bare Assumed Cedent'));
    expect(assumedAt).toBeGreaterThanOrEqual(0);
    expect(hedgeAt).toBeGreaterThan(assumedAt);
  });

  it('shows an ILW industry trigger in billions, not as millions of retention', async () => {
    frontierExtraLayers = [
      frontierLayer(
        { programmeId: 'prog-ilw-bare', cedentName: 'Bare ILW Cedent', status: 'BOUND' },
        {
          layerName: 'FL Wind ILW',
          direction: 'EXTERNAL_RETRO',
          layerStructure: 'ILW',
          limit1xM: 0,
          contractLimit1xM: 25,
          attachment1xM: 40,
          industryTriggerBn: 40,
          deltaShare: -0.2,
        },
      ),
      frontierLayer(
        { programmeId: 'prog-ilw-labeled', cedentName: 'Labeled ILW Cedent', status: 'QUOTED' },
        {
          layerName: 'FL Wind ILW — 25m @ 40bn industry',
          direction: 'EXTERNAL_RETRO',
          layerStructure: 'ILW',
          limit1xM: 0,
          contractLimit1xM: 25,
          attachment1xM: 40,
          deltaShare: 0.1,
        },
      ),
      frontierLayer(
        { programmeId: 'prog-xl-retention', cedentName: 'Retention Cedent', status: 'BOUND' },
        {
          layerName: 'Occ XL',
          limit1xM: 0,
          contractLimit1xM: 50,
          attachment1xM: 55,
          deltaShare: 0.05,
        },
      ),
    ];

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    const bare = await waitFor(() => rowFor('Bare ILW Cedent'));
    expect(within(bare).getByText('$40bn')).toBeTruthy();
    expect(within(bare).getByText('$25m')).toBeTruthy();
    expect(bare.textContent).not.toMatch(/\$40(?:\.0)?m/);

    const labeled = rowFor('Labeled ILW Cedent');
    expect(within(labeled).getByText('$40bn')).toBeTruthy();
    expect(labeled.textContent).not.toMatch(/\$40(?:\.0)?m/);

    const retention = rowFor('Retention Cedent');
    expect(within(retention).getByText('$55m')).toBeTruthy();
    expect(retention.textContent).not.toMatch(/bn/);

    const scroller = screen.getByTestId('share-summary-scroll');
    const xs = within(scroller).getByRole('columnheader', {
      name: (accessibleName: string) => accessibleName === 'xs',
    });
    fireEvent.click(within(xs).getByRole('button'));
    const order = [...scroller.querySelectorAll('tbody tr')].map((row) => row.textContent ?? '');
    const retentionAt = order.findIndex((text) => text.includes('Retention Cedent'));
    const ilwAt = order.findIndex((text) => text.includes('Bare ILW Cedent'));
    expect(retentionAt).toBeGreaterThanOrEqual(0);
    expect(ilwAt).toBeGreaterThan(retentionAt);
  });

  it('does not let a billions figure in the layer name replace retention', async () => {
    frontierExtraLayers = [
      frontierLayer(
        { programmeId: 'prog-xl-dollar', cedentName: 'Dollar Name Cedent', status: 'BOUND' },
        {
          layerName: 'ILW desk $90B — 35m xs 45m',
          contractLimit1xM: 35,
          attachment1xM: 45,
          deltaShare: -0.1,
        },
      ),
      frontierLayer(
        { programmeId: 'prog-xl-bn', cedentName: 'Billions Terms Cedent', status: 'BOUND' },
        {
          layerName: 'Cat XL — 50m xs 80m · 40bn industry',
          contractLimit1xM: 50,
          attachment1xM: 80,
          deltaShare: 0.05,
        },
      ),
      frontierLayer(
        { programmeId: 'prog-ilw-saved', cedentName: 'Saved Trigger Cedent', status: 'QUOTED' },
        {
          layerName: '90bn industry FL Wind ILW — 25m @ 12bn industry',
          direction: 'EXTERNAL_RETRO',
          layerStructure: 'ILW',
          limit1xM: 0,
          contractLimit1xM: 25,
          attachment1xM: 12,
          industryTriggerBn: 40,
          deltaShare: 0.2,
        },
      ),
      frontierLayer(
        { programmeId: 'prog-ilw-terms', cedentName: 'Terms Trigger Cedent', status: 'QUOTED' },
        {
          layerName: '90bn industry FL Wind ILW — 25m @ 40bn industry',
          direction: 'EXTERNAL_RETRO',
          layerStructure: 'ILW',
          limit1xM: 0,
          contractLimit1xM: 25,
          attachment1xM: 40,
          deltaShare: 0.15,
        },
      ),
    ];

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    const dollarName = await waitFor(() => rowFor('Dollar Name Cedent'));
    expect(within(dollarName).getByText('$45m')).toBeTruthy();
    expect(dollarName.textContent).not.toMatch(/\$90bn/);

    const billionsTerms = rowFor('Billions Terms Cedent');
    expect(within(billionsTerms).getByText('$80m')).toBeTruthy();
    expect(within(billionsTerms).getByText('$50m')).toBeTruthy();
    expect(billionsTerms.textContent).not.toMatch(/\$40bn/);

    const saved = rowFor('Saved Trigger Cedent');
    expect(within(saved).getByText('$40bn')).toBeTruthy();
    expect(saved.textContent).not.toMatch(/\$90bn/);
    expect(saved.textContent).not.toMatch(/\$12bn/);
    expect(saved.textContent).not.toMatch(/\$12(?:\.0)?m/);

    const terms = rowFor('Terms Trigger Cedent');
    expect(within(terms).getByText('$40bn')).toBeTruthy();
    expect(terms.textContent).not.toMatch(/\$90bn/);
    expect(terms.textContent).not.toMatch(/\$40(?:\.0)?m/);
  });

  it('goes back to the defaults on reset', async () => {
    fireEvent.click(await openConfig());
    await waitFor(() => expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toContain('DECLINED'));
    fireEvent.click(screen.getByRole('button', { name: 'Reset to default' }));
    await waitFor(() => expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toEqual([]));
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() => expect(lastExplorePayload().includedStatuses).toBeNull());
  });

  it('searches and pages the deal list on the server instead of loading every deal', async () => {
    await openConfig();
    const first = candidateUrls().at(-1)!;
    expect(first.get('limit')).toBe('25');
    expect(first.get('offset')).toBe('0');
    expect(await screen.findByText(/Programmes 1–2 of 60 · 2 layers/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(candidateUrls().at(-1)?.get('offset')).toBe('25'));

    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'zed' } });
    await waitFor(() => expect(candidateUrls().at(-1)?.get('search')).toBe('zed'));
    expect(candidateUrls().at(-1)?.get('offset')).toBe('0');
  });

  it('warns that results are out of date after the status selection changes', async () => {
    await screen.findAllByText('Farmers Group');
    expect(screen.queryByText(/status selection changed after this run/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await screen.findByText(/Point 1 of/);
    expect(screen.queryByText(/status selection changed after this run/)).toBeNull();
    fireEvent.click(await openConfig());
    fireEvent.click(screen.getByRole('button', { name: '2. Results Dashboard' }));
    expect(await screen.findByText(/status selection changed after this run/)).toBeTruthy();
  });

  it('selects every status with one click', async () => {
    await openConfig();
    fireEvent.click(screen.getByRole('button', { name: 'All statuses' }));
    await waitFor(() => expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toEqual([...PROGRAMME_STATUSES]));
    expect((await runAndGetPayload()).includedStatuses).toEqual([...PROGRAMME_STATUSES]);
  });

  it('treats a selection equal to the new mode\'s defaults as the defaults after a mode switch', async () => {
    await openConfig();
    for (const status of ['SUBMISSION', 'INDICATIVE', 'AUTHORIZED', 'BOUND_FOR_OPS', 'PLANNED']) {
      fireEvent.click(screen.getByRole('checkbox', { name: new RegExp(`^${status}\\b`) }));
    }
    await waitFor(() =>
      expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toEqual(['QUOTED', 'FIRM_ORDER', 'BOUND']),
    );
    expect(screen.getByText(/Custom selection/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/Horizon Mode/), { target: { value: 'CURRENT' } });
    await waitFor(() => expect(candidateUrls().at(-1)?.get('mode')).toBe('CURRENT'));
    expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toEqual([]);
    expect(await screen.findByText(/Default for Current Portfolio Rebalance/)).toBeTruthy();
    const payload = await runAndGetPayload();
    expect(payload.mode).toBe('CURRENT');
    expect(payload.includedStatuses).toBeNull();
  });

  it('keeps a custom selection that is not the new mode\'s defaults when the mode changes', async () => {
    fireEvent.click(await openConfig());
    fireEvent.change(screen.getByLabelText(/Horizon Mode/), { target: { value: 'CURRENT' } });
    await waitFor(() => expect(candidateUrls().at(-1)?.get('mode')).toBe('CURRENT'));
    expect(candidateUrls().at(-1)?.getAll('includedStatuses')).toContain('DECLINED');
    expect((await runAndGetPayload()).includedStatuses).toContain('DECLINED');
  });

  it('sends only the bounds the user set and keeps them across pages', async () => {
    await openConfig();
    expect((await runAndGetPayload()).layerBounds).toEqual([]);

    fireEvent.change(await screen.findByRole('spinbutton', { name: /Minimum share % for Farmers Group/ }), {
      target: { value: '10' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(candidateUrls().at(-1)?.get('offset')).toBe('25'));
    expect((await runAndGetPayload()).layerBounds).toEqual([
      {
        layerKey: 'prog-farmers::lyr',
        minShare: 0.1,
        maxShare: 1.0,
        locked: false,
        excluded: false,
      },
    ]);
  });

  it('applies Lock All and ±10% to every layer in the book, including one that is not on this page', async () => {
    await openConfig();
    await screen.findByText('ILW Market Hedge');
    expect(screen.getByText(/RoaringLion UNL Retro/)).toBeTruthy();
    expect(within(rowFor('RoaringLion UNL Retro')).getByText('BOUND')).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'Max lim' })).toBeNull();
    expect(screen.getByRole('columnheader', { name: 'Lim' })).toBeTruthy();
    const heldLock = screen.getByRole('checkbox', { name: /Lock RoaringLion UNL Retro/ }) as HTMLInputElement;
    expect(heldLock.checked).toBe(true);
    expect(heldLock.disabled).toBe(false);

    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'farm' } });
    await waitFor(() => expect(screen.queryByText('ILW Market Hedge')).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: 'Lock All' }));
    await waitFor(() => {
      const min = screen.getByRole('spinbutton', { name: /Minimum share % for Farmers Group/ }) as HTMLInputElement;
      expect(min.value).toBe('50');
    });
    const whileSearching = await runAndGetPayload();
    expect(whileSearching.layerBounds.map((b) => b.layerKey).sort()).toEqual([
      'prog-farmers::lyr',
      'prog-offpage::lyr',
      'prog-pacific::lyr',
    ]);
    expect(whileSearching.layerBounds.find((b) => b.layerKey === 'prog-offpage::lyr')).toMatchObject({
      minShare: 0.2,
      maxShare: 0.2,
      locked: true,
    });
    expect(whileSearching.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);
    expect(whileSearching.layerBounds.some((b) => b.layerKey === 'cand-retro-ilw-fl')).toBe(false);

    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: '' } });
    await screen.findByText('ILW Market Hedge');
    fireEvent.click(screen.getByRole('button', { name: 'Lock All' }));
    await waitFor(() => expect(screen.queryByText(/Applying/)).toBeNull());
    const hedge = (await runAndGetPayload()).layerBounds.find((b) => b.layerKey === 'cand-retro-ilw-fl');
    expect(hedge).toEqual({
      layerKey: 'cand-retro-ilw-fl',
      minShare: 0,
      maxShare: 0,
      locked: true,
      excluded: false,
    });

    fireEvent.click(screen.getByRole('button', { name: '±10%' }));
    await waitFor(() => {
      const min = screen.getByRole('spinbutton', { name: /Minimum share % for Farmers Group/ }) as HTMLInputElement;
      expect(min.value).toBe('45');
    });
    const banded = await runAndGetPayload();
    const farmers = banded.layerBounds.find((b) => b.layerKey === 'prog-farmers::lyr');
    const offpage = banded.layerBounds.find((b) => b.layerKey === 'prog-offpage::lyr');
    expect(farmers?.minShare).toBe(0.45);
    expect(farmers?.maxShare).toBe(0.55);
    expect(offpage?.minShare).toBe(0.18);
    expect(offpage?.maxShare).toBe(0.22);
    expect(banded.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);
    expect(screen.queryByRole('button', { name: '0–100% Open' })).toBeNull();
  });

  it('does not send a stored bound for an in-force hedge the search has hidden', async () => {
    await openConfig();
    await screen.findByText('RoaringLion UNL Retro');
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.click(screen.getByRole('button', { name: '±10%' }));
    await waitFor(() => {
      const min = screen.getByRole('spinbutton', {
        name: /Minimum share % for RoaringLion UNL Retro/,
      }) as HTMLInputElement;
      expect(min.value).toBe('90');
    });
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'farm' } });
    await waitFor(() => expect(screen.queryByText('RoaringLion UNL Retro')).toBeNull());

    const resized = await runAndGetPayload();
    expect(resized.lockInForceHedges).toBe(false);
    expect(resized.layerBounds.find((b) => b.layerKey === 'prog-syn-037::L1')).toMatchObject({
      minShare: 0.9,
      maxShare: 1,
    });

    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    const held = await runAndGetPayload();
    expect(held.lockInForceHedges).toBe(true);
    expect(held.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);
    expect(held.layerBounds.some((b) => b.layerKey === 'prog-farmers::lyr')).toBe(true);

    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: '' } });
    await screen.findByText('RoaringLion UNL Retro');
    fireEvent.click(screen.getByRole('checkbox', { name: /Exclude RoaringLion UNL Retro/ }));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'farm' } });
    await waitFor(() => expect(screen.queryByText('RoaringLion UNL Retro')).toBeNull());
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    const excluded = await runAndGetPayload();
    expect(excluded.lockInForceHedges).toBe(true);
    expect(excluded.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);
  });

  it('sends a stored bound again once the hedge leaves the in-force set', async () => {
    await openConfig();
    await screen.findByText('RoaringLion UNL Retro');
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.click(screen.getByRole('button', { name: '±10%' }));
    await waitFor(() => {
      const min = screen.getByRole('spinbutton', {
        name: /Minimum share % for RoaringLion UNL Retro/,
      }) as HTMLInputElement;
      expect(min.value).toBe('90');
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'farm' } });
    await waitFor(() => expect(screen.queryByText('RoaringLion UNL Retro')).toBeNull());
    const hidden = await runAndGetPayload();
    expect(hidden.lockInForceHedges).toBe(true);
    expect(hidden.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);

    hedgeInForce = false;
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: '' } });
    await waitFor(() => {
      const lock = screen.getByRole('checkbox', { name: /Lock RoaringLion UNL Retro/ }) as HTMLInputElement;
      expect(lock.disabled).toBe(false);
    });
    const released = await runAndGetPayload();
    expect(released.lockInForceHedges).toBe(true);
    expect(released.layerBounds.find((b) => b.layerKey === 'prog-syn-037::L1')).toMatchObject({
      minShare: 0.9,
      maxShare: 1,
      locked: false,
      excluded: false,
    });
  });

  it('lets you unlock an in-force hedge and size it in the solve', async () => {
    await openConfig();
    const lock = (await screen.findByRole('checkbox', {
      name: /Lock RoaringLion UNL Retro/,
    })) as HTMLInputElement;
    expect(lock.checked).toBe(true);
    expect(lock.disabled).toBe(false);
    fireEvent.click(lock);
    const min = screen.getByRole('spinbutton', {
      name: /Minimum share % for RoaringLion UNL Retro/,
    }) as HTMLInputElement;
    expect(min.disabled).toBe(false);
    fireEvent.change(min, { target: { value: '40' } });
    const payload = await runAndGetPayload();
    expect(payload.lockInForceHedges).toBe(true);
    expect(payload.layerBounds.find((b) => b.layerKey === 'prog-syn-037::L1')).toMatchObject({
      minShare: 0.4,
      maxShare: 1,
      locked: false,
      excluded: false,
    });
  });

  it('keeps an unlocked in-force hedge sized after leaving the min or max field', async () => {
    await openConfig();
    const lock = (await screen.findByRole('checkbox', {
      name: /Lock RoaringLion UNL Retro/,
    })) as HTMLInputElement;
    fireEvent.click(lock);
    const min = screen.getByRole('spinbutton', {
      name: /Minimum share % for RoaringLion UNL Retro/,
    }) as HTMLInputElement;
    const max = screen.getByRole('spinbutton', {
      name: /Maximum share % for RoaringLion UNL Retro/,
    }) as HTMLInputElement;
    fireEvent.change(min, { target: { value: '40' } });
    fireEvent.blur(min);
    fireEvent.change(max, { target: { value: '70' } });
    fireEvent.blur(max);

    const lockAfter = screen.getByRole('checkbox', { name: /Lock RoaringLion UNL Retro/ }) as HTMLInputElement;
    expect(lockAfter.checked).toBe(false);
    expect(min.disabled).toBe(false);
    expect(min.value).toBe('40');
    expect(max.value).toBe('70');

    const payload = await runAndGetPayload();
    expect(payload.lockInForceHedges).toBe(true);
    expect(payload.layerBounds.find((b) => b.layerKey === 'prog-syn-037::L1')).toMatchObject({
      minShare: 0.4,
      maxShare: 0.7,
      locked: false,
      excluded: false,
    });
  });

  it('counts locked quoted hedge premium in the fund-capital minimum before a run', async () => {
    includeQuotedHedges = true;
    cleanup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );
    await openConfig();
    await screen.findByRole('checkbox', { name: /Lock RoaringLion UNL Book/ });
    expect(screen.queryByTestId('optimizer-conflict-banner')).toBeNull();

    fireEvent.change(screen.getByLabelText(/Fund Capital \(\$M\)/), { target: { value: '9' } });
    const banner = await screen.findByTestId('optimizer-conflict-banner');
    expect(banner.textContent).toContain('$10.8m');
    expect(rowFor('RoaringLion UNL Book').className).toContain('row-conflict-error');

    fireEvent.click(screen.getByRole('checkbox', { name: /Lock RoaringLion UNL Book/ }));
    const min = screen.getByRole('spinbutton', {
      name: /Minimum share % for RoaringLion UNL Book/,
    });
    fireEvent.change(min, { target: { value: '0' } });
    fireEvent.blur(min);
    await waitFor(() => expect(screen.queryByTestId('optimizer-conflict-banner')).toBeNull());
  });

  it('lists every quoted retro row from the share summary, with its limit, until you unlock one', async () => {
    includeQuotedHedges = true;
    cleanup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );
    await openConfig();
    await screen.findByRole('checkbox', { name: /Lock RoaringLion UNL Book/ });
    const book = rowFor('RoaringLion UNL Book');
    expect(within(book).getByText('HEDGE')).toBeTruthy();
    expect(within(book).getByText('QUOTED')).toBeTruthy();
    expect(within(book).getByText('$35m')).toBeTruthy();
    expect(within(book).getByText('$45m')).toBeTruthy();
    const agg = screen.getByText(/Whole-Acct Agg Retro/).closest('tr') as HTMLElement;
    expect(within(agg).getByText('HEDGE')).toBeTruthy();
    expect(within(agg).getByText('QUOTED')).toBeTruthy();
    expect(within(agg).getByText('$25m')).toBeTruthy();
    expect(within(agg).getByText('$55m')).toBeTruthy();

    const beforeExplore = postMock.mock.calls.filter(([url]) => url.startsWith('/api/optimizer/explore')).length;
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() =>
      expect(postMock.mock.calls.filter(([url]) => url.startsWith('/api/optimizer/explore')).length).toBe(
        beforeExplore + 1,
      ),
    );
    const locked = lastExplorePayload();
    expect(locked.layerBounds.find((b) => b.layerKey === 'prog-unl-book::L1')).toMatchObject({
      minShare: 1,
      maxShare: 1,
      locked: true,
      excluded: false,
    });
    expect(locked.layerBounds.find((b) => b.layerKey === 'prog-syn-038::L1')).toMatchObject({
      minShare: 1,
      maxShare: 1,
      locked: true,
      excluded: false,
    });
    expect(locked.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);
    expect(screen.getByText(/Share Summary/)).toBeTruthy();
    expect(screen.getByText('RoaringLion UNL Book')).toBeTruthy();
    expect(screen.getByText(/Whole-Acct Agg Retro/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Lock RoaringLion UNL Book/ }));
    fireEvent.change(screen.getByRole('spinbutton', { name: /Minimum share % for RoaringLion UNL Book/ }), {
      target: { value: '40' },
    });
    const sized = await runAndGetPayload();
    expect(sized.layerBounds.find((b) => b.layerKey === 'prog-unl-book::L1')).toMatchObject({
      minShare: 0.4,
      maxShare: 1,
      locked: false,
    });
    expect(sized.layerBounds.find((b) => b.layerKey === 'prog-syn-038::L1')).toMatchObject({
      minShare: 1,
      maxShare: 1,
      locked: true,
    });

    const beforeLayers = fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/optimizer/layers')).length;
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'farm' } });
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/optimizer/layers')).length,
      ).toBeGreaterThan(beforeLayers),
    );
    await waitFor(() => expect(screen.queryByText('RoaringLion UNL Book')).toBeNull());
    const hidden = await runAndGetPayload();
    expect(hidden.layerBounds.find((b) => b.layerKey === 'prog-unl-book::L1')).toMatchObject({
      minShare: 0.4,
      maxShare: 1,
      locked: false,
    });
    expect(hidden.layerBounds.find((b) => b.layerKey === 'prog-syn-038::L1')).toMatchObject({
      minShare: 1,
      maxShare: 1,
      locked: true,
    });
  });

  it('sends a stored bound when a hedge leaves the in-force set during a search', async () => {
    await openConfig();
    await screen.findByText('RoaringLion UNL Retro');
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.click(screen.getByRole('button', { name: '±10%' }));
    await waitFor(() => {
      const min = screen.getByRole('spinbutton', {
        name: /Minimum share % for RoaringLion UNL Retro/,
      }) as HTMLInputElement;
      expect(min.value).toBe('90');
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'farm' } });
    await waitFor(() => expect(screen.queryByText('RoaringLion UNL Retro')).toBeNull());
    const hidden = await runAndGetPayload();
    expect(hidden.lockInForceHedges).toBe(true);
    expect(hidden.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);

    hedgeInForce = false;
    const layersBefore = fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/optimizer/layers')).length;
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'pacific' } });
    await waitFor(() => {
      const layersAfter = fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/optimizer/layers')).length;
      expect(layersAfter).toBeGreaterThan(layersBefore);
      expect(candidateUrls().at(-1)?.get('search')).toBe('pacific');
      expect(screen.queryByText('RoaringLion UNL Retro')).toBeNull();
    });
    const released = await runAndGetPayload();
    expect(released.lockInForceHedges).toBe(true);
    expect(released.layerBounds.find((b) => b.layerKey === 'prog-syn-037::L1')).toMatchObject({
      minShare: 0.9,
      maxShare: 1,
      locked: false,
      excluded: false,
    });
  });

  it('keeps a departed hedge bound when an older catalog read finishes after a newer one', async () => {
    await openConfig();
    await screen.findByText('RoaringLion UNL Retro');
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.click(screen.getByRole('button', { name: '±10%' }));
    await waitFor(() => {
      const min = screen.getByRole('spinbutton', {
        name: /Minimum share % for RoaringLion UNL Retro/,
      }) as HTMLInputElement;
      expect(min.value).toBe('90');
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /Keep in-force hedges/ }));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'farm' } });
    await waitFor(() => expect(screen.queryByText('RoaringLion UNL Retro')).toBeNull());
    const hidden = await runAndGetPayload();
    expect(hidden.layerBounds.some((b) => b.layerKey === 'prog-syn-037::L1')).toBe(false);

    const gates: { catalog: OptimizerLayerCatalogItem[]; release: () => void }[] = [];
    fetchMock.mockImplementation((url: string) => {
      const target = String(url);
      if (target.includes('/api/optimizer/layers')) {
        const catalog = bookCatalog(target);
        return new Promise((resolve) => {
          gates.push({ catalog, release: () => resolve(catalog) });
        }) as never;
      }
      return Promise.resolve(candidatesPage(target) as never);
    });

    fireEvent.change(screen.getByRole('searchbox', { name: 'Search deals' }), { target: { value: 'pacific' } });
    await waitFor(() => expect(gates.length).toBeGreaterThan(0));
    const staleRead = gates[0];
    expect(staleRead.catalog.some((layer) => layer.layerKey === 'prog-syn-037::L1' && layer.status === 'BOUND')).toBe(
      true,
    );

    hedgeInForce = false;
    fireEvent.click(screen.getByRole('button', { name: '±10%' }));
    await waitFor(() => expect(gates.length).toBeGreaterThan(1));
    const currentRead = gates[gates.length - 1];
    expect(currentRead.catalog.some((layer) => layer.layerKey === 'prog-syn-037::L1' && layer.status === 'BOUND')).toBe(
      false,
    );

    const exploreCount = () =>
      postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/explore')).length;
    const beforeRun = exploreCount();
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    expect(exploreCount()).toBe(beforeRun);

    currentRead.release();
    await waitFor(() => expect(exploreCount()).toBe(beforeRun + 1));
    expect(lastExplorePayload().layerBounds.find((b) => b.layerKey === 'prog-syn-037::L1')).toMatchObject({
      minShare: 0.9,
      maxShare: 1,
      locked: false,
      excluded: false,
    });

    await act(async () => {
      staleRead.release();
    });
    const afterStale = await runAndGetPayload();
    expect(afterStale.lockInForceHedges).toBe(true);
    expect(afterStale.layerBounds.find((b) => b.layerKey === 'prog-syn-037::L1')).toMatchObject({
      minShare: 0.9,
      maxShare: 1,
      locked: false,
      excluded: false,
    });
  });


  it('optimizes retro hedges jointly inside the frontier explorer and confirms adding the stack to the book', async () => {
    localStorage.setItem(
      'roaringlion.retroMarketCurves',
      JSON.stringify({
        aggregate: [
          { lolPct: 5, rolPct: 1 },
          { lolPct: 50, rolPct: 1 },
        ],
        occurrence: [
          { lolPct: 5, rolPct: 1 },
          { lolPct: 50, rolPct: 1 },
        ],
      }),
    );
    fetchMock.mockImplementation(async (url: string) => {
      if (url === retroCurvesUrl()) {
        return {
          bookId: 'fund-main-j27',
          aggregate: [
            { lolPct: 5, rolPct: 9 },
            { lolPct: 50, rolPct: 40 },
          ],
          occurrence: [
            { lolPct: 5, rolPct: 12 },
            { lolPct: 50, rolPct: 55 },
          ],
        } as never;
      }
      return candidatesPage(url) as never;
    });
    await openConfig();
    const off = (await runAndGetPayload()) as ExplorePayload & {
      suggestRetroFromMarket?: boolean;
      retroMarketCurves?: unknown[];
    };
    expect(off.suggestRetroFromMarket).toBe(false);
    expect(off.retroMarketCurves).toEqual([]);
    expect(screen.queryByRole('checkbox', { name: 'Include Candidate Retro FL ILW Hedge' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Try hedge ideas' })).toBeNull();

    // Turn on joint retro optimization and run Frontier Explorer.
    // Aggregate XL starts off; a tick is what turns it on for that run.
    fireEvent.click(screen.getByRole('checkbox', { name: /Optimize retro hedges with the frontier/ }));
    const aggXl = screen.getByRole('checkbox', { name: 'Aggregate XL' }) as HTMLInputElement;
    expect(aggXl.checked).toBe(false);
    const on = (await runAndGetPayload()) as ExplorePayload & {
      suggestRetroFromMarket?: boolean;
      includeRetroAggXl?: boolean;
      includeRetroCatXl?: boolean;
      retroStackLayers?: boolean;
      minRetroLineShare?: number;
      lockInForceHedges?: boolean;
      retroCostOfCapitalPct?: number;
      retroMarketCurves?: { structure: string; points: { rolPct: number }[] }[];
    };
    expect(on.suggestRetroFromMarket).toBe(true);
    expect(on.includeRetroAggXl).toBe(false);
    const aggOn = screen.getByRole('checkbox', { name: 'Aggregate XL' }) as HTMLInputElement;
    fireEvent.click(aggOn);
    expect(aggOn.checked).toBe(true);
    const withAgg = (await runAndGetPayload()) as ExplorePayload & { includeRetroAggXl?: boolean };
    expect(withAgg.includeRetroAggXl).toBe(true);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Aggregate XL' }));
    expect(on.includeRetroCatXl).toBe(true);
    expect(on.retroStackLayers).toBe(false);
    expect(on.minRetroLineShare).toBe(0.5);

    fireEvent.change(screen.getByRole('spinbutton', { name: 'Min line on a bought cover' }), { target: { value: '100' } });
    const whole = (await runAndGetPayload()) as { minRetroLineShare?: number };
    expect(whole.minRetroLineShare).toBe(1);
    expect(on.lockInForceHedges).toBe(true);
    expect(on.retroCostOfCapitalPct).toBe(10);
    expect(on.retroMarketCurves?.[0].points[0].rolPct).toBe(9);
    expect(localStorage.getItem('roaringlion.retroMarketCurves')).toContain('"rolPct":1');

    fireEvent.change(screen.getByRole('spinbutton', { name: 'Min line on a bought cover' }), { target: { value: '25' } });
    const sized = (await runAndGetPayload()) as { minRetroLineShare?: number };
    expect(sized.minRetroLineShare).toBe(0.25);

    fireEvent.click(screen.getByRole('checkbox', { name: /Stack retro in a non-overlapping tower/ }));
    const stacked = (await runAndGetPayload()) as { retroStackLayers?: boolean };
    expect(stacked.retroStackLayers).toBe(true);

    // Switch to Frontier results tab to inspect the joint retro stack for the active point
    fireEvent.click(screen.getByRole('button', { name: /2\. Results Dashboard/ }));
    const stackPanel = await screen.findByTestId('frontier-retro-stack');
    expect(within(stackPanel).getByTestId('frontier-retro-totals').textContent).toContain('$4.25');
    expect(within(stackPanel).getByText(/Layer 2 of the Cat XL tower/)).toBeTruthy();
    expect(within(stackPanel).getByRole('table', { name: 'Retro purchase impact' }).textContent).toContain('After in-force hedges');
    expect(within(screen.getByTestId('frontier-in-force-hedges')).getByText('US Peak Wind UNL Retro XL')).toBeTruthy();

    // Open confirm modal and Cancel -> book is NOT mutated
    fireEvent.click(screen.getByTestId('open-retro-apply-btn'));
    expect(screen.getByTestId('retro-apply-confirm-dialog')).toBeTruthy();
    fireEvent.click(screen.getByTestId('retro-apply-cancel-btn'));
    expect(screen.queryByTestId('retro-apply-confirm-dialog')).toBeNull();
    expect(postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/retro-apply'))).toHaveLength(0);

    // Open confirm modal and Confirm -> calls /api/optimizer/retro-apply with confirmed: true
    fireEvent.click(screen.getByTestId('open-retro-apply-btn'));
    fireEvent.click(screen.getByTestId('retro-apply-confirm-btn'));
    expect(await screen.findByTestId('retro-apply-success')).toBeTruthy();
    const applyCalls = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/retro-apply'));
    expect(applyCalls).toHaveLength(1);
    const applyBody = applyCalls[0][1] as { confirmed: boolean; status: string; layers: unknown[] };
    expect(applyBody.confirmed).toBe(true);
    expect(applyBody.status).toBe('QUOTED');
    expect(applyBody.layers).toHaveLength(2);

    // Simulate Book Again triggers a fresh frontier run with suggestRetroFromMarket: false
    const exploreCountBefore = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/explore')).length;
    fireEvent.click(screen.getByTestId('retro-apply-resimulate-btn'));
    await waitFor(() => {
      const exploreCalls = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/explore'));
      expect(exploreCalls.length).toBe(exploreCountBefore + 1);
      const lastBody = exploreCalls.at(-1)?.[1] as { suggestRetroFromMarket?: boolean };
      expect(lastBody.suggestRetroFromMarket).toBe(false);
    });

    // Toggling Catastrophe XL off is reflected in the frontier payload
    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Optimize retro hedges with the frontier/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Catastrophe XL' }));
    const aggOnly = (await runAndGetPayload()) as ExplorePayload & { includeRetroCatXl?: boolean };
    expect(aggOnly.includeRetroCatXl).toBe(false);
  });

  it('keeps in-force hedges in the optimized portfolio unless told otherwise', async () => {
    await openConfig();
    const locked = (await runAndGetPayload()) as ExplorePayload & { lockInForceHedges?: boolean };
    expect(locked.lockInForceHedges).toBe(true);

    fireEvent.click(screen.getByRole('checkbox', { name: 'Keep in-force hedges in the portfolio' }));
    const freed = (await runAndGetPayload()) as ExplorePayload & { lockInForceHedges?: boolean };
    expect(freed.lockInForceHedges).toBe(false);
  });

  it('still runs the frontier when the saved chart cannot be read and retro is off', async () => {
    await screen.findAllByText('Farmers Group');
    const retroReadsBefore = fetchMock.mock.calls.filter(([url]) => String(url) === retroCurvesUrl()).length;
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url) === retroCurvesUrl()) throw new Error('chart unavailable');
      return candidatesPage(url) as never;
    });
    const before = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/explore')).length;
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() =>
      expect(postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/explore')).length).toBe(before + 1),
    );
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === retroCurvesUrl()).length).toBe(retroReadsBefore);
    expect(screen.queryByText('chart unavailable')).toBeNull();
  });

  it('shows the server\'s reason when a run is rejected', async () => {
    await openConfig();
    postMock.mockRejectedValueOnce(new Error('No programmes match the selected deal statuses, so there is no portfolio to optimize'));
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    expect(await screen.findByText(/No programmes match the selected deal statuses/)).toBeTruthy();
  });

  it('offers a retry when the deal list cannot be loaded', async () => {
    const declined = await openConfig();
    fetchMock.mockRejectedValue(new Error('Backend unreachable'));
    fireEvent.click(declined);
    expect(await screen.findByText('Backend unreachable')).toBeTruthy();
    expect(screen.getByText('Deals could not be loaded')).toBeTruthy();

    fetchMock.mockImplementation(async (url: string) => candidatesPage(url) as never);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    const row = await waitFor(() => rowFor('Zed Declined Re'));
    expect(within(row).getByText('DECLINED')).toBeTruthy();
    expect(screen.queryByText('Backend unreachable')).toBeNull();
  });

  it('offers a retry when a frontier solve fails and succeeds on retry', async () => {
    await screen.findAllByText('Farmers Group');
    postMock.mockRejectedValueOnce(new Error('Could not reach backend API'));
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    expect(await screen.findByText('Could not reach backend API')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByText('Could not reach backend API')).toBeNull());
    expect(await screen.findByText(/Point 1 of/)).toBeTruthy();
  });

  it('offers return objectives and treats the 1-in-100 and 1-in-250 tail limits as constraints', async () => {
    await openConfig();
    const objective = screen.getByLabelText(/Primary objective/) as HTMLSelectElement;
    expect([...objective.options].map((option) => option.text)).toEqual([
      'Max expected return',
      'Best return per unit of tail',
      'Return on trust collateral',
      'Sharpe ratio',
    ]);
    expect(screen.queryByRole('option', { name: 'Min 1-in-250 TVaR' })).toBeNull();
    expect(screen.queryByRole('option', { name: /λ × 1-in-250 TVaR/ })).toBeNull();
    expect(screen.queryByText(/Target 1-in-250 TVaR/)).toBeNull();
    expect(screen.queryByText(/Max 1-in-100 TVaR/)).toBeNull();
    expect(screen.getByText(/Dynamic Portfolio Constraints \(0\)/)).toBeTruthy();
    expect(screen.getByText(/No extra constraints/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Remove' })).toBeNull();
    expect(screen.queryByLabelText('Max 1-in-100 TVaR $M')).toBeNull();
    expect(screen.queryByLabelText('Max 1-in-250 TVaR $M')).toBeNull();

    const storedBefore = browserStorageSnapshot();
    const seeded = (await runAndGetPayload()) as ExplorePayload & {
      maxTvar100M?: number | null;
      maxTvar250M?: number | null;
      maxElCapitalRatio?: number | null;
      maxSingleCedentLimitM?: number | null;
      regionPerilCaps?: unknown[];
      tvarCaps?: { returnPeriod: number; regionPerilKey: string | null; maxTvarM?: number }[];
      rocConstraints?: unknown[];
    };
    expect(seeded.objective).toBe('MAX_EXPECTED_PROFIT');
    expect(seeded.maxTvar100M).toBeNull();
    expect(seeded.maxTvar250M).toBeNull();
    expect(seeded.maxElCapitalRatio).toBeNull();
    expect(seeded.maxSingleCedentLimitM).toBeNull();
    expect(seeded.regionPerilCaps).toEqual([]);
    expect(seeded.tvarCaps).toEqual([]);
    expect(seeded.rocConstraints).toEqual([]);
    expect(browserStorageSnapshot()).toBe(storedBefore);

    fireEvent.change(screen.getByLabelText(/Primary objective/), { target: { value: 'TAIL' } });
    fireEvent.change(screen.getByLabelText('Tail return period'), { target: { value: '100' } });
    const at100 = (await runAndGetPayload()) as ExplorePayload;
    expect(at100.objective).toBe('MAX_RETURN_ON_TVAR_100');
    fireEvent.change(screen.getByLabelText('Tail return period'), { target: { value: '1000' } });
    const at1000 = (await runAndGetPayload()) as ExplorePayload;
    expect(at1000.objective).toBe('MAX_RETURN_ON_TVAR_1000');

    fireEvent.change(screen.getByLabelText(/Primary objective/), { target: { value: 'RETURN' } });
    addTvarConstraint(100, 95);
    addTvarConstraint(250, 115);
    const withRows = (await runAndGetPayload()) as ExplorePayload & {
      maxTvar100M?: number | null;
      maxTvar250M?: number | null;
      tvarCaps?: unknown[];
    };
    expect(withRows.objective).toBe('MAX_EXPECTED_PROFIT');
    expect(withRows.maxTvar100M).toBe(95);
    expect(withRows.maxTvar250M).toBe(115);
    expect(withRows.tvarCaps).toEqual([]);
    expect(browserStorageSnapshot()).toBe(storedBefore);

    const periodSelect = screen.getByLabelText('TVaR return period 2') as HTMLSelectElement;
    expect(periodSelect.value).toBe('250');
    fireEvent.click(within(periodSelect.closest('div') as HTMLElement).getByRole('button', { name: 'Remove' }));
    const freed = (await runAndGetPayload()) as ExplorePayload & { maxTvar250M?: number | null; maxTvar100M?: number | null };
    expect(freed.objective).toBe('MAX_EXPECTED_PROFIT');
    expect(freed.maxTvar250M).toBeNull();
    expect(freed.maxTvar100M).toBe(95);
    expect(browserStorageSnapshot()).toBe(storedBefore);

    fireEvent.click(screen.getByRole('button', { name: '+ Return on Capital' }));
    const withFloor = (await runAndGetPayload()) as ExplorePayload & {
      rocConstraints?: { metric: string; returnPeriod: number | null; minRocPct: number }[];
    };
    expect(withFloor.objective).toBe('MAX_EXPECTED_PROFIT');
    expect(withFloor.rocConstraints).toEqual([{ metric: 'VAR', returnPeriod: 10, minRocPct: 0 }]);
    expect(browserStorageSnapshot()).toBe(storedBefore);
  });

  it('shows AEP or OEP and VaR or TVaR on a tail cap, with peril and region as separate controls', async () => {
    await openConfig();
    fireEvent.click(screen.getByRole('button', { name: '+ TVaR Cap' }));
    const measure = screen.getByLabelText('Constraint tail measure 1') as HTMLSelectElement;
    const basis = screen.getByLabelText('Constraint tail basis 1') as HTMLSelectElement;
    const peril = screen.getByLabelText('Constraint peril 1') as HTMLSelectElement;
    const region = screen.getByLabelText('Constraint region 1') as HTMLSelectElement;
    expect(measure.value).toBe('TVAR');
    expect(basis.value).toBe('AEP');
    expect(screen.getByTestId('constraint-tail-label-0').textContent).toContain('AEP TVaR');
    expect(screen.getByTestId('constraint-tail-label-0').textContent).toContain('full-year total');
    const perilText = [...peril.options].map((option) => option.text).join(' ');
    const regionText = [...region.options].map((option) => option.text).join(' ');
    expect(perilText).toContain('Hurricane / Windstorm');
    expect(perilText).toContain('Earthquake');
    expect(regionText).toContain('California');
    expect(regionText).toContain('US Northeast');
    expect(peril).not.toBe(region);

    fireEvent.change(measure, { target: { value: 'VAR' } });
    fireEvent.change(basis, { target: { value: 'OEP' } });
    fireEvent.change(peril, { target: { value: 'EQ' } });
    expect(screen.getByTestId('constraint-tail-label-0').textContent).toContain('OEP VaR');
    expect(screen.getByTestId('constraint-tail-label-0').textContent).toContain('largest event');

    const sent = (await runAndGetPayload()) as ExplorePayload & {
      maxTvar100M?: number | null;
      maxTvar250M?: number | null;
      tvarCaps?: {
        returnPeriod: number;
        measure?: string;
        basis?: string;
        peril: string | null;
        region: string | null;
        regionPerilKey: string | null;
      }[];
    };
    expect(sent.maxTvar100M).toBeNull();
    expect(sent.maxTvar250M).toBeNull();
    expect(sent.tvarCaps).toEqual([
      {
        returnPeriod: 500,
        maxTvarM: 130,
        regionPerilKey: null,
        peril: 'EQ',
        region: null,
        measure: 'VAR',
        basis: 'OEP',
      },
    ]);
  });

  it('matches each Tail VaR chip to the cap that is sent', async () => {
    postMock.mockImplementation(async (url: string, body?: unknown) => {
      if (String(url).startsWith('/api/optimizer/baseline')) {
        const base = baselineResponse();
        return {
          ...base,
          constraintEvaluations: [
            ...base.constraintEvaluations,
            {
              key: 'max_tvar_100',
              label: 'Max 1-in-100 TVaR',
              currentValue: 40,
              targetValue: 95,
              delta: 55,
              unit: '$M',
              comparator: '<=',
              status: 'PASS',
            },
            {
              key: 'max_tvar_250',
              label: 'Max 1-in-250 TVaR',
              currentValue: 60,
              targetValue: 115,
              delta: 55,
              unit: '$M',
              comparator: '<=',
              status: 'PASS',
            },
            {
              key: 'tvar:0',
              label: 'Max 1-in-500 TVaR [US-FL-WS]',
              currentValue: 80,
              targetValue: 50,
              delta: -30,
              unit: '$M',
              comparator: '<=',
              status: 'BREACH',
            },
          ],
        };
      }
      return routeOptimizerPost(url, body);
    });
    await openConfig();
    fireEvent.change(screen.getByLabelText(/Fund Capital/), { target: { value: '451' } });
    addTvarConstraint(100, 95);
    addTvarConstraint(250, 115);

    const row100 = screen.getByLabelText('Max 1-in-100 TVaR $M').closest('div') as HTMLElement;
    const row250 = screen.getByLabelText('Max 1-in-250 TVaR $M').closest('div') as HTMLElement;
    await waitFor(() => expect(within(row100).getByTestId('baseline-chip-max_tvar_100')).toBeTruthy());
    expect(within(row100).getAllByText('Pass')).toHaveLength(1);
    expect(within(row100).queryByText(/Current book/)).toBeNull();
    expect(within(row100).queryByText('Breach')).toBeNull();
    expect(within(row250).getByTestId('baseline-chip-max_tvar_250')).toBeTruthy();
    expect(within(row250).getAllByText('Pass')).toHaveLength(1);
    expect(within(row250).queryByText(/Current book/)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '+ TVaR Cap' }));
    const extra = screen.getByLabelText('Max 1-in-500 TVaR $M').closest('div') as HTMLElement;
    fireEvent.change(within(extra).getAllByRole('combobox')[1], { target: { value: 'US-FL-WS' } });
    await waitFor(() => expect(within(extra).getByTestId('baseline-chip-tvar:0').textContent).toContain('Breach'));
    expect(within(extra).queryByText(/Current book/)).toBeNull();
  });

  it('prices Cat XL with one reinstatement at 100% unless the count and rate are changed', async () => {
    await openConfig();
    fireEvent.click(screen.getByRole('checkbox', { name: /Optimize retro hedges with the frontier/ }));
    const count = screen.getByRole('spinbutton', { name: 'Cat XL reinstatements' }) as HTMLInputElement;
    const rate = screen.getByRole('spinbutton', { name: 'Cat XL reinstatement percent' }) as HTMLInputElement;
    expect(count.value).toBe('1');
    expect(rate.value).toBe('100');

    const priced = (await runAndGetPayload()) as ExplorePayload & {
      catXlReinstatements?: number;
      catXlReinstatementPct?: number;
      includeRetroCatXl?: boolean;
    };
    expect(priced.includeRetroCatXl).toBe(true);
    expect(priced.catXlReinstatements).toBe(1);
    expect(priced.catXlReinstatementPct).toBe(100);

    fireEvent.change(screen.getByRole('spinbutton', { name: 'Cat XL reinstatements' }), { target: { value: '0' } });
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Cat XL reinstatement percent' }), { target: { value: '50' } });
    const changed = (await runAndGetPayload()) as ExplorePayload & {
      catXlReinstatements?: number;
      catXlReinstatementPct?: number;
    };
    expect(changed.catXlReinstatements).toBe(0);
    expect(changed.catXlReinstatementPct).toBe(50);

    fireEvent.click(screen.getByRole('button', { name: /2\. Results Dashboard/ }));
    await screen.findByTestId('frontier-retro-stack');
    fireEvent.click(screen.getByTestId('open-retro-apply-btn'));
    fireEvent.click(screen.getByTestId('retro-apply-confirm-btn'));
    await screen.findByTestId('retro-apply-success');
    const applyBody = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/retro-apply')).at(-1)?.[1] as {
      confirmed: boolean;
      layers: { structure: string; reinstatements?: number; reinstatementPct?: number }[];
    };
    expect(applyBody.confirmed).toBe(true);
    const catLayers = applyBody.layers.filter((layer) => layer.structure === 'OCCURRENCE');
    expect(catLayers.length).toBeGreaterThan(0);
    expect(catLayers.every((layer) => layer.reinstatements === 0 && layer.reinstatementPct === 50)).toBe(true);
  });
});

describe('PortfolioOptimizer Return / Risk views and peak jump', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  function renderWithMultiPointFrontier() {
    const layers = dealsIn(['BOUND', 'QUOTED']).map((d) => ({
      layerKey: `${d.programmeId}::lyr`,
      programmeId: d.programmeId,
      layerId: 'lyr',
      cedentName: d.cedentName,
      programmeName: 'Cat XL',
      layerName: '1st Cat XL',
      direction: 'ASSUMED',
      status: d.status,
      regionPerils: ['US-FL-WS'],
      currentShare: 0.5,
      optimalShare: 0.75,
      deltaShare: 0.25,
      optimalLimitM: 15,
      optimalPremiumM: 2.25,
      optimalElM: 0.75,
      optimalExpectedProfitM: 1.5,
      coTvar100M: 5,
      coTvar250M: 8,
      coTvar250Pct: 30,
      coVar250M: 7,
      coVar250Pct: 30,
    }));

    const multiResp = {
      mode: 'FORWARD_PLANNING',
      granularity: 'LAYER',
      view: 'ADJUSTED',
      includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      computeMs: 18,
      initialPortfolio: {
        ...METRICS,
        expectedProfitM: 25.0,
        tvar100M: 60.0,
        tvar250M: 80.0,
        tvar1000M: 95.0,
        stdDevM: 10.0,
        riskRewardRatio: 0.3125,
        returnToTvar100: 0.4167,
        returnToTvar250: 0.3125,
        returnToTvar500: 0.28,
        returnToTvar1000: 0.2632,
        returnToStdDev: 2.5,
      },
      initialLayers: layers,
      recommendedIndex: 2,
      sweepAxis: { key: 'tvar_250', label: '1-in-250 AEP TVaR', anchorMin: 35, anchorMax: 90 },
      peakReturnToTvar100Index: 1,
      peakReturnToTvar250Index: 1,
      peakReturnToTvar1000Index: 2,
      peakReturnToStdDevIndex: 2,
      frontier: [
        {
          pointIndex: 0,
          targetTvar250M: 35,
          status: 'Optimal',
          solver: 'HiGHS LP',
          metrics: {
            ...METRICS,
            expectedProfitM: 15.0,
            meanRocPct: 12.38,
            tvar100M: 32.0,
            tvar250M: 35.0,
            tvar1000M: 50.0,
            stdDevM: 5.5,
            riskRewardRatio: 0.4286,
            returnToTvar100: 0.4688,
            returnToTvar250: 0.4286,
            returnToTvar500: 0.35,
            returnToTvar1000: 0.3,
            returnToStdDev: 2.73,
          },
          layers,
          constraints: [],
          returnPeriodContributions: [],
        },
        {
          pointIndex: 1,
          targetTvar250M: 52,
          status: 'Optimal',
          solver: 'HiGHS LP',
          metrics: {
            ...METRICS,
            expectedProfitM: 23.0,
            meanRocPct: 17.38,
            tvar100M: 48.0,
            tvar250M: 52.0,
            tvar1000M: 74.0,
            stdDevM: 8.1,
            riskRewardRatio: 0.4423,
            returnToTvar100: 0.4792,
            returnToTvar250: 0.4423,
            returnToTvar500: 0.36,
            returnToTvar1000: 0.3108,
            returnToStdDev: 2.84,
          },
          layers,
          constraints: [],
          returnPeriodContributions: [],
        },
        {
          pointIndex: 2,
          targetTvar250M: 75,
          status: 'Optimal',
          solver: 'HiGHS LP',
          metrics: {
            ...METRICS,
            expectedProfitM: 28.5,
            meanRocPct: 20.81,
            tvar100M: 60.5,
            tvar250M: 74.5,
            tvar1000M: 89.0,
            stdDevM: 9.4,
            riskRewardRatio: 0.3826,
            returnToTvar100: 0.4711,
            returnToTvar250: 0.3826,
            returnToTvar500: 0.34,
            returnToTvar1000: 0.3202,
            returnToStdDev: 3.03,
          },
          layers,
          constraints: [],
          returnPeriodContributions: [],
        },
      ],
    };

    fetchMock.mockImplementation(async (url: string) => candidatesPage(url) as never);
    postMock.mockImplementation(async (url: string, body?: unknown) =>
      url.startsWith('/api/optimizer/baseline') ? (baselineResponse() as never) : (multiResp as never),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );
  }

  it('displays Return / TVaR ratios on KPI strip and jumps directly to the peak point', async () => {
    renderWithMultiPointFrontier();
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    fireEvent.click(screen.getByRole('button', { name: '2. Results Dashboard' }));
    await screen.findByText(/Point 3 of 3/);

    // KPI strip displays Return / TVaR 100, 250, 1000 and Ret / Std Dev
    const kpiStrip = document.querySelector('.grid-kpi') as HTMLElement;
    expect(within(kpiStrip).getByText('Ret / TVaR 100')).toBeTruthy();
    expect(within(kpiStrip).getByText('Ret / TVaR 250')).toBeTruthy();
    expect(within(kpiStrip).getByText('Ret / TVaR 1000')).toBeTruthy();
    expect(within(kpiStrip).getByText('Ret / Std Dev')).toBeTruthy();
    expect(within(kpiStrip).getByText('per $ of 1-in-100 TVaR')).toBeTruthy();
    expect(within(kpiStrip).getByText('per $ of profit std dev')).toBeTruthy();
    expect(within(kpiStrip).getByText('38.3%')).toBeTruthy();
    expect(document.querySelector('.kraken-optimizer')).toBeTruthy();
    expect(screen.getByTestId('recommended-result').textContent).toMatch(/\$28\.50m/);
    expect(screen.getByText('Active objective')).toBeTruthy();
    expect(screen.getByText('Constraint Diagnostics & Shadow Prices (Duals)')).toBeTruthy();
    expect(screen.getByLabelText('Y-axis metric')).toBeTruthy();
    expect(screen.getByTestId('frontier-axis-note').textContent).toBe('Frontier axis is 1-in-250 AEP TVaR.');

    // Max expected return wins at point #3 ($28.50m), not the Ret/TVaR 250 peak.
    expect(screen.getByRole('button', { name: /At Peak Expected return \(#3 · \$28\.50m\)/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Ret\/TVaR 250/ })).toBeNull();
    const ySelect = screen.getByLabelText('Y-axis metric') as HTMLSelectElement;
    expect(ySelect.value).toBe('expectedProfitM');
  });

  it('switches chart presets, toggles the tangent line on Return vs TVaR, and supports Max Return/TVaR objective', async () => {
    renderWithMultiPointFrontier();
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    fireEvent.click(screen.getByRole('button', { name: '2. Results Dashboard' }));
    await screen.findByText(/Point 3 of 3/);

    const ySelect = screen.getByLabelText('Y-axis metric') as HTMLSelectElement;
    const xSelect = screen.getByLabelText('X-axis metric') as HTMLSelectElement;
    expect(ySelect.value).toBe('expectedProfitM');
    expect(xSelect.value).toBe('tvar250M');
    const tangentBox = screen.getByLabelText(/Tangent/) as HTMLInputElement;
    expect(tangentBox.checked).toBe(true);

    // Switch to Return vs TVaR preset -> keeps expected return on Y
    fireEvent.click(screen.getByRole('button', { name: 'Return vs TVaR' }));
    expect(ySelect.value).toBe('expectedProfitM');
    expect(xSelect.value).toBe('tvar250M');
    expect(tangentBox.checked).toBe(true);

    // Switching axes does not move the objective star off expected return.
    fireEvent.click(screen.getByRole('button', { name: 'Ret / Std Dev' }));
    expect(ySelect.value).toBe('returnToStdDev');
    expect(xSelect.value).toBe('stdDevM');
    expect(screen.getByRole('button', { name: /At Peak Expected return \(#3 · \$28\.50m\)/ })).toBeTruthy();

    // Choose best return per unit of tail. The default return period is 1-in-250.
    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    fireEvent.change(screen.getByLabelText(/Primary objective/), {
      target: { value: 'TAIL' },
    });
    expect(screen.getByTestId('objective-definition').textContent).toMatch(/1-in-250/);
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() => expect(lastExplorePayload().objective).toBe('MAX_RETURN_ON_TVAR_250'));

    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    const objectiveSelect = screen.getByLabelText(/Primary objective/) as HTMLSelectElement;
    expect(Array.from(objectiveSelect.options).map((o) => o.value)).toEqual(['RETURN', 'TAIL', 'COLLATERAL', 'SHARPE']);
    fireEvent.change(objectiveSelect, { target: { value: 'COLLATERAL' } });
    expect(screen.getByTestId('objective-definition').textContent).toMatch(/trust collateral/);
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() => expect(lastExplorePayload().objective).toBe('MAX_RETURN_ON_COLLATERAL'));
  });

  it('stars the Sharpe point, charts Ret/Std Dev, and lists that ratio on the share summary', async () => {
    includeQuotedHedges = false;
    frontierExtraLayers = [];
    frontierOverrides = {};
    fetchMock.mockImplementation(async (url: string) => candidatesPage(url) as never);
    postMock.mockImplementation(async (url: string, body?: unknown) => {
      if (String(url).startsWith('/api/optimizer/baseline')) return baselineResponse() as never;
      const res = exploreResponse(body as { includedStatuses: ProgrammeStatus[] | null }) as {
        recommendedIndex: number;
        frontier: { pointIndex: number; metrics: Record<string, number> }[];
      };
      const base = res.frontier[0];
      res.recommendedIndex = 1;
      res.frontier = [
        {
          ...base,
          pointIndex: 0,
          metrics: { ...base.metrics, expectedProfitM: 10, stdDevM: 2, returnToStdDev: 4.5 },
        },
        {
          ...base,
          pointIndex: 1,
          metrics: { ...base.metrics, expectedProfitM: 28, stdDevM: 20, returnToStdDev: 1.2 },
        },
      ];
      return res as never;
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    fireEvent.change(screen.getByLabelText(/Primary objective/), { target: { value: 'SHARPE' } });
    expect(screen.getByTestId('objective-definition').textContent).toMatch(/Sharpe ratio/);
    expect(screen.getByTestId('objective-definition').textContent).toMatch(/does not subtract a risk-free rate/);

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() => expect(lastExplorePayload().objective).toBe('MAX_RETURN_ON_STD_DEV'));
    await screen.findByText(/Point 1 of 2/);

    expect((screen.getByLabelText('Y-axis metric') as HTMLSelectElement).value).toBe('returnToStdDev');
    expect((screen.getByLabelText('X-axis metric') as HTMLSelectElement).value).toBe('stdDevM');
    expect(screen.getByRole('button', { name: /At Peak Sharpe \(#1 · 4\.50×\)/ })).toBeTruthy();

    const sharpeCard = within(document.querySelector('.grid-kpi') as HTMLElement)
      .getByText('Ret / Std Dev')
      .closest('.kpi') as HTMLElement;
    expect(within(sharpeCard).getByText('Peak')).toBeTruthy();
    expect(within(sharpeCard).getByText('4.50×')).toBeTruthy();

    const summary = screen.getByText(/Share Summary/).closest('.panel') as HTMLElement;
    expect(within(summary).getAllByText('4.50×')).toHaveLength(2);
    const header = within(summary).getByRole('columnheader', {
      name: (accessibleName: string) => accessibleName === 'Sharpe',
    });
    fireEvent.click(within(header).getByRole('button'));
    expect(header.getAttribute('aria-sort')).toBe('ascending');
  });

  it('peaks on return on trust collateral and highlights that percent, not Ret/TVaR 250', async () => {
    renderWithMultiPointFrontier();
    const layer = {
      layerKey: 'prog-farmers::lyr',
      programmeId: 'prog-farmers',
      layerId: 'lyr',
      cedentName: 'Farmers Group',
      programmeName: 'Cat XL',
      layerName: '1st Cat XL',
      direction: 'ASSUMED',
      status: 'BOUND',
      regionPerils: ['US-FL-WS'],
      currentShare: 0.5,
      optimalShare: 0.75,
      deltaShare: 0.25,
      optimalLimitM: 15,
      optimalPremiumM: 2.25,
      optimalElM: 0.75,
      optimalExpectedProfitM: 1.5,
      coTvar100M: 5,
      coTvar250M: 8,
      coTvar250Pct: 30,
      coVar250M: 7,
      coVar250Pct: 30,
    };
    // Profit ÷ trust collateral. The 78.4% Ret/TVaR point is not the collateral peak,
    // and the server's recommended index points at that Ret/TVaR point.
    const point = (pointIndex: number, profit: number, collateral: number, retTvar250: number) => ({
      pointIndex,
      targetTvar250M: 50 + pointIndex,
      status: 'Optimal',
      solver: 'HiGHS LP',
      metrics: {
        ...METRICS,
        expectedProfitM: profit,
        deployedCollateralM: collateral,
        returnToTvar250: retTvar250,
        riskRewardRatio: retTvar250,
      },
      layers: [layer],
      constraints: [],
      returnPeriodContributions: [],
    });
    const collateralFrontier = {
      mode: 'FORWARD_PLANNING',
      granularity: 'LAYER',
      view: 'ADJUSTED',
      includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      computeMs: 18,
      initialPortfolio: { ...METRICS, expectedProfitM: 20, deployedCollateralM: 80 },
      initialLayers: [layer],
      recommendedIndex: 1,
      frontier: [
        point(0, 20, 80, 0.2),
        point(1, 30, 200, 0.784),
        point(2, 40, 400, 0.3),
      ],
    };
    postMock.mockImplementation(async (url: string) =>
      url.startsWith('/api/optimizer/baseline') ? (baselineResponse() as never) : (collateralFrontier as never),
    );

    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    fireEvent.change(screen.getByLabelText(/Primary objective/), { target: { value: 'COLLATERAL' } });
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    fireEvent.click(screen.getByRole('button', { name: '2. Results Dashboard' }));

    expect(await screen.findByText(/Point 1 of 3/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Ret\/TVaR 250/ })).toBeNull();
    expect(screen.getByRole('button', { name: /At Peak On collateral \(#1 · 25\.00%\)/ })).toBeTruthy();
    const ySelect = screen.getByLabelText('Y-axis metric') as HTMLSelectElement;
    expect(ySelect.value).toBe('returnOnCollateralPct');
    fireEvent.change(ySelect, { target: { value: 'meanRocPct' } });
    expect(ySelect.value).toBe('meanRocPct');
    expect(screen.getByRole('button', { name: /At Peak On collateral \(#1 · 25\.00%\)/ })).toBeTruthy();
    fireEvent.change(ySelect, { target: { value: 'returnOnCollateralPct' } });

    const card = screen.getByTestId('expected-return-kpi');
    expect(card.className).toContain('kpi-highlight');
    expect(within(card).getByTestId('on-collateral-return').textContent).toMatch(/On collateral 25\.00%/);
    expect(document.querySelectorAll('.kpi.kpi-highlight')).toHaveLength(1);

    const tvarCard = screen.getByText('Ret / TVaR 250').closest('.kpi') as HTMLElement;
    expect(tvarCard.classList.contains('kpi-highlight')).toBe(false);
    expect(within(tvarCard).queryByText('Peak')).toBeNull();

    fireEvent.change(screen.getByRole('slider', { name: 'Frontier point scrubber' }), { target: { value: '1' } });
    expect(await screen.findByText(/Point 2 of 3/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Ret\/TVaR 250/ })).toBeNull();
    const jump = screen.getByRole('button', { name: /Jump to Peak On collateral \(#1 · 25\.00%\)/ });
    const viewingTvarPeak = screen.getByTestId('expected-return-kpi');
    expect(viewingTvarPeak.className).toContain('kpi-highlight');
    expect(within(viewingTvarPeak).getByTestId('on-collateral-return').textContent).toMatch(/On collateral 15\.00%/);
    expect(within(viewingTvarPeak).queryByText('78.4%')).toBeNull();
    const tvarWhileViewing = screen.getByText('Ret / TVaR 250').closest('.kpi') as HTMLElement;
    expect(tvarWhileViewing.classList.contains('kpi-highlight')).toBe(false);
    expect(within(tvarWhileViewing).getByText('78.4%')).toBeTruthy();

    fireEvent.click(jump);
    expect(await screen.findByText(/Point 1 of 3/)).toBeTruthy();
    expect(screen.getByRole('button', { name: /At Peak On collateral \(#1 · 25\.00%\)/ })).toBeTruthy();
  });

  it('stops the scrubber on the feasible points when a 12-point request returns fewer', async () => {
    const point = (pointIndex: number, profit: number, status: string) => ({
      pointIndex,
      targetTvar250M: 40 + pointIndex,
      status,
      solver: 'HiGHS LP',
      metrics: { ...METRICS, expectedProfitM: profit, tvar250M: 40 + pointIndex },
      layers: [],
      constraints: [],
      returnPeriodContributions: [],
    });
    // Seven feasible portfolios, with pointIndex values that are not their array positions,
    // then five infeasible budgets. The old scrubber treated pointIndex as an array index
    // and still offered all 12 stops.
    const feasibleIndexes = [0, 2, 4, 6, 8, 10, 11];
    const frontier = [
      ...feasibleIndexes.map((pointIndex, position) =>
        point(pointIndex, position === 2 ? 40 : 10 + position, 'Optimal'),
      ),
      ...[1, 3, 5, 7, 9].map((pointIndex, position) => point(pointIndex, 90 + position, 'Infeasible')),
    ];
    const response = {
      mode: 'FORWARD_PLANNING',
      granularity: 'LAYER',
      view: 'ADJUSTED',
      includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      computeMs: 20,
      initialPortfolio: METRICS,
      initialLayers: [],
      recommendedIndex: 11,
      frontier,
    };
    fetchMock.mockImplementation(async (url: string) => {
      const target = String(url);
      if (target.startsWith('/api/optimizer/runs')) return [] as never;
      return candidatesPage(target) as never;
    });
    postMock.mockImplementation(async (url: string) =>
      String(url).startsWith('/api/optimizer/baseline') ? (baselineResponse() as never) : (response as never),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    const label = await screen.findByTestId('frontier-point-label');
    expect(label.textContent).toBe('Point 3 of 7');
    expect(screen.getByTestId('frontier-shortfall').textContent).toBe('7 feasible of 12 requested');
    expect(screen.getByRole('button', { name: /At Peak Expected return \(#3 ·/ })).toBeTruthy();
    expect(screen.getByTestId('expected-return-kpi').textContent).toContain('$40.00m');
    expect(screen.queryByText(/Point 12 of 12/)).toBeNull();
    expect(screen.queryByText(/of 12,/)).toBeNull();

    const slider = screen.getByRole('slider', { name: 'Frontier point scrubber' }) as HTMLInputElement;
    expect(slider.max).toBe('6');
    expect(slider.value).toBe('2');
    expect((screen.getByRole('button', { name: 'Next frontier point' }) as HTMLButtonElement).disabled).toBe(false);

    fireEvent.change(slider, { target: { value: '11' } });
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 7 of 7');
    expect(slider.value).toBe('6');
    expect(screen.getByTestId('expected-return-kpi').textContent).toContain('$16.00m');

    fireEvent.change(slider, { target: { value: '2' } });
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 3 of 7');
    expect(screen.getByTestId('expected-return-kpi').textContent).toContain('$40.00m');

    fireEvent.click(screen.getByRole('button', { name: 'Next frontier point' }));
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 4 of 7');

    fireEvent.keyDown(slider, { key: 'ArrowRight' });
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 5 of 7');
    fireEvent.keyDown(slider, { key: 'End' });
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 7 of 7');
    fireEvent.keyDown(slider, { key: 'ArrowRight' });
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 7 of 7');
    expect((screen.getByRole('button', { name: 'Next frontier point' }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.keyDown(slider, { key: 'Home' });
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 1 of 7');
    expect((screen.getByRole('button', { name: 'Previous frontier point' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(slider, { key: 'ArrowLeft' });
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 1 of 7');
    fireEvent.click(screen.getByRole('button', { name: 'Next frontier point' }));
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 2 of 7');
    fireEvent.click(screen.getByRole('button', { name: 'Previous frontier point' }));
    expect(screen.getByTestId('frontier-point-label').textContent).toBe('Point 1 of 7');
  });
});

describe('PortfolioOptimizer capital, relative banding, 100% cap & single-cedent conflicts', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  function renderBandingAndConflictScenario() {
    const customLayers: OptimizerLayerCatalogItem[] = [
      {
        layerKey: 'prog-bound-10::lyr',
        programmeId: 'prog-bound-10',
        layerId: 'lyr',
        cedentName: 'TenPct Mutual',
        programmeName: 'Cat XL',
        layerName: '1st Cat XL',
        direction: 'ASSUMED',
        status: 'BOUND',
        regionPerils: ['US-FL-WS'],
        currentShare: 0.1,
        limit1xM: 50,
        premium1xM: 10,
        capital1xM: 40,
        el1xM: 3,
        expectedProfit1xM: 7,
        rolPct: 20,
        defaultMinShare: 0,
        defaultMaxShare: 1.0,
      },
      {
        layerKey: 'prog-bound-90::lyr',
        programmeId: 'prog-bound-90',
        layerId: 'lyr',
        cedentName: 'NinetyPct Re',
        programmeName: 'Cat XL',
        layerName: '2nd Cat XL',
        direction: 'ASSUMED',
        status: 'BOUND',
        regionPerils: ['US-CA-EQ'],
        currentShare: 0.9,
        limit1xM: 80,
        premium1xM: 16,
        capital1xM: 64,
        el1xM: 4,
        expectedProfit1xM: 12,
        rolPct: 20,
        defaultMinShare: 0,
        defaultMaxShare: 1.0,
      },
      {
        layerKey: 'prog-zero::lyr',
        programmeId: 'prog-zero',
        layerId: 'lyr',
        cedentName: 'ZeroLine Prospect',
        programmeName: 'Cat XL',
        layerName: 'Open XL',
        direction: 'ASSUMED',
        status: 'QUOTED',
        regionPerils: ['US-TX-WS'],
        currentShare: 0,
        limit1xM: 30,
        premium1xM: 6,
        capital1xM: 24,
        el1xM: 2,
        expectedProfit1xM: 4,
        rolPct: 20,
        defaultMinShare: 0,
        defaultMaxShare: 1.0,
      },
    ];

    const customPage: OptimizerCandidatesPage = {
      mode: 'FORWARD_PLANNING',
      view: 'ADJUSTED',
      includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      defaultStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      usesDefaultStatuses: true,
      statusCounts: PROGRAMME_STATUSES.map((status) => ({
        status,
        programmes: status === 'BOUND' ? 2 : status === 'QUOTED' ? 1 : 0,
        included: defaultStatusesForMode('FORWARD_PLANNING').includes(status),
        defaultIncluded: defaultStatusesForMode('FORWARD_PLANNING').includes(status),
      })),
      universeProgrammes: 3,
      matchedProgrammes: 3,
      search: '',
      limit: 25,
      offset: 0,
      programmeIds: ['prog-bound-10', 'prog-bound-90', 'prog-zero'],
      layers: customLayers,
      retroCandidate: HEDGE,
      universeDeployedCapitalM: 61.6,
      universeMaxLayerLimit1xM: 80,
      universeMaxLayerLabel: 'NinetyPct Re · 2nd Cat XL',
      universeMaxCedentLimit1xM: 80,
      universeMaxCedentName: 'NinetyPct Re',
    };

    const customResp = {
      mode: 'FORWARD_PLANNING',
      granularity: 'LAYER',
      view: 'ADJUSTED',
      includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      fundCapitalM: 450,
      computeMs: 10,
      initialPortfolio: {
        ...METRICS,
        deployedCollateralM: 61.6,
        fundCapitalM: 450,
        capitalUtilizationPct: 13.69,
        capitalHeadroomM: 388.4,
        capitalExceeded: false,
      },
      initialLayers: customLayers.map((l) => ({
        layerKey: l.layerKey,
        programmeId: l.programmeId,
        layerId: l.layerId,
        cedentName: l.cedentName,
        programmeName: l.programmeName,
        layerName: l.layerName,
        direction: l.direction,
        status: l.status,
        regionPerils: l.regionPerils,
        currentShare: l.currentShare,
        optimalShare: l.currentShare,
        deltaShare: 0,
        optimalLimitM: l.limit1xM * l.currentShare,
        optimalPremiumM: l.premium1xM * l.currentShare,
        optimalCapitalM: (l.capital1xM ?? 0) * l.currentShare,
        optimalElM: (l.el1xM ?? 0) * l.currentShare,
        optimalExpectedProfitM: (l.expectedProfit1xM ?? 0) * l.currentShare,
        coTvar100M: 5,
        coTvar250M: 8,
        coTvar250Pct: 30,
        coVar250M: 7,
        coVar250Pct: 30,
      })),
      recommendedIndex: 0,
      frontier: [
        {
          pointIndex: 0,
          targetTvar250M: 115,
          status: 'Optimal',
          solver: 'HiGHS LP',
          metrics: { ...METRICS, deployedCollateralM: 61.6 },
          layers: [],
          constraints: [],
          returnPeriodContributions: [],
        },
      ],
      conflicts: [],
    };

    fetchMock.mockImplementation(async (url: string) =>
      (String(url).includes('/api/optimizer/layers') ? customLayers : customPage) as never,
    );
    postMock.mockImplementation(async (url: string, body?: unknown) =>
      url.startsWith('/api/optimizer/baseline') ? (baselineResponse() as never) : (customResp as never),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );
  }

  it('auto-calculates Deployed Capital read-only, warns when Fund Capital < Deployed Capital, and caps solver at Fund Capital', async () => {
    renderBandingAndConflictScenario();
    await openConfig();
    await screen.findByText('TenPct Mutual');

    // Deployed Capital is read-only (no editable Max Deployed Collateral input)
    expect(screen.queryByLabelText(/Max Deployed Collateral/)).toBeNull();
    const depBox = screen.getByTestId('optimizer-deployed-capital-readonly');
    expect(depBox.textContent).toContain('$61.60m');
    expect(screen.queryByTestId('optimizer-capital-warning')).toBeNull();

    // Lower Fund Capital below Deployed Capital ($50m < $61.60m) -> shows over-deployed warning
    const fundInput = screen.getByLabelText(/Fund Capital \(\$M\)/) as HTMLInputElement;
    fireEvent.change(fundInput, { target: { value: '50' } });
    expect(screen.getByTestId('optimizer-capital-warning').textContent).toContain('exceeds Fund Capital');

    // Payload sends maxDeployedCollateral === totalCapital (50)
    const payload = (await runAndGetPayload()) as ExplorePayload & {
      totalCapital?: number;
      maxDeployedCollateral?: number;
    };
    expect(payload.totalCapital).toBe(50);
    expect(payload.maxDeployedCollateral).toBe(50);
  });

  it('applies relative ±25% auto banding on bound deals, caps max at 100%, and keeps 0%-line deals open', async () => {
    renderBandingAndConflictScenario();
    await openConfig();
    await screen.findByText('TenPct Mutual');

    fireEvent.click(screen.getByRole('button', { name: '±25% Band' }));

    // 10% ± 25% -> 7.5% to 12.5%
    await waitFor(() => {
      const box = screen.getByRole('spinbutton', { name: /Minimum share % for TenPct Mutual/ }) as HTMLInputElement;
      expect(box.value).toBe('7.5');
    });
    const tenMin = screen.getByRole('spinbutton', { name: /Minimum share % for TenPct Mutual/ }) as HTMLInputElement;
    const tenMax = screen.getByRole('spinbutton', { name: /Maximum share % for TenPct Mutual/ }) as HTMLInputElement;
    expect(tenMin.value).toBe('7.5');
    expect(tenMax.value).toBe('12.5');

    // 90% ± 25% -> 67.5% to 100% (hard capped at 100%, never 112.5%)
    const ninetyMin = screen.getByRole('spinbutton', { name: /Minimum share % for NinetyPct Re/ }) as HTMLInputElement;
    const ninetyMax = screen.getByRole('spinbutton', { name: /Maximum share % for NinetyPct Re/ }) as HTMLInputElement;
    expect(ninetyMin.value).toBe('67.5');
    expect(ninetyMax.value).toBe('100');

    // 0%-line deal stays optimizable at 0%–100%
    const zeroMin = screen.getByRole('spinbutton', { name: /Minimum share % for ZeroLine Prospect/ }) as HTMLInputElement;
    const zeroMax = screen.getByRole('spinbutton', { name: /Maximum share % for ZeroLine Prospect/ }) as HTMLInputElement;
    expect(zeroMin.value).toBe('0');
    expect(zeroMax.value).toBe('100');

    // Manual input > 100% is hard-capped at 100%
    fireEvent.change(tenMax, { target: { value: '150' } });
    expect(tenMax.value).toBe('100');
  });

  it('detects Single Cedent Max conflicts in real time, shows conflict banner, and highlights offending rows', async () => {
    renderBandingAndConflictScenario();
    await openConfig();
    await screen.findByText('NinetyPct Re');

    // Add Single Cedent constraint (default $85m > largest layer max $80m -> warning highlighting NinetyPct Re)
    fireEvent.click(screen.getByRole('button', { name: '+ Single Cedent' }));
    const bannerWarn = screen.getByTestId('optimizer-conflict-banner');
    expect(bannerWarn.textContent).toContain('NinetyPct Re');
    expect(bannerWarn.textContent).toContain('$85.0m');
    expect(rowFor('NinetyPct Re').className).toContain('row-conflict-warn');

    // Now lock NinetyPct Re at 90% ($72m required) and lower Single Cedent Max to $50m -> red CONFLICT error!
    fireEvent.click(screen.getByRole('checkbox', { name: /Lock NinetyPct Re/ }));
    const cedCapInputs = screen.getAllByLabelText(/Max Limit \$M/) as HTMLInputElement[];
    const cedCapInput = cedCapInputs[cedCapInputs.length - 1];
    fireEvent.change(cedCapInput, { target: { value: '50' } });

    const bannerErr = screen.getByTestId('optimizer-conflict-banner');
    expect(bannerErr.className).toContain('error');
    expect(bannerErr.textContent).toContain('CONFLICT');
    expect(bannerErr.textContent).toContain('NinetyPct Re');
    expect(bannerErr.textContent).toContain('$72.0m');
    expect(bannerErr.textContent).toContain('$50.0m');

    const offendingRow = rowFor('NinetyPct Re');
    expect(offendingRow.className).toContain('row-conflict-error');
    expect(within(offendingRow).getByText(/Min \$72\.0m > Cedent Max \$50\.0m/)).toBeTruthy();
    // Non-offending TenPct Mutual (min $0m, max $50m <= $50m cap) is NOT highlighted
    expect(rowFor('TenPct Mutual').className).not.toContain('row-conflict-error');

    // Run infeasible solve returning server conflicts, then resolve the constraint and verify banner clears immediately
    postMock.mockResolvedValueOnce({
      mode: 'FORWARD_PLANNING',
      granularity: 'LAYER',
      view: 'ADJUSTED',
      includedStatuses: defaultStatusesForMode('FORWARD_PLANNING'),
      fundCapitalM: 450,
      computeMs: 5,
      initialPortfolio: { ...METRICS, deployedCollateralM: 61.6 },
      initialLayers: [],
      recommendedIndex: 0,
      frontier: [{ pointIndex: 0, targetTvar250M: 115, status: 'Infeasible', solver: 'HiGHS LP', metrics: METRICS, layers: [], constraints: [], returnPeriodContributions: [] }],
      conflicts: [
        {
          kind: 'SINGLE_CEDENT_MIN_EXCEEDS_CAP',
          severity: 'ERROR',
          cedentName: 'NinetyPct Re',
          capLimitM: 50,
          requiredMinLimitM: 72,
          maxPossibleLimitM: 72,
          excessM: 22,
          message: 'Server conflict for NinetyPct Re',
          offendingLayers: [
            {
              layerKey: 'prog-bound-90::lyr',
              programmeId: 'prog-bound-90',
              layerId: 'lyr',
              cedentName: 'NinetyPct Re',
              layerName: '2nd Cat XL',
              minShare: 0.9,
              maxShare: 0.9,
              locked: true,
              limit1xM: 80,
              minLimitM: 72,
              maxLimitM: 72,
            },
          ],
        },
      ],
    } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    expect(await screen.findByTestId('results-conflict-banner')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    // Remove Single Cedent constraint -> stale server conflict banner and red highlight clear immediately!
    const removeButtons = screen.getAllByRole('button', { name: 'Remove' });
    fireEvent.click(removeButtons[removeButtons.length - 1]);
    expect(screen.queryByTestId('optimizer-conflict-banner')).toBeNull();
    expect(rowFor('NinetyPct Re').className).not.toContain('row-conflict-error');
  });
});

describe('saved optimization runs on the portfolio dashboard', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  function renderOptimizer() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PortfolioOptimizer />
      </QueryClientProvider>,
    );
  }

  it('compares saved runs with different objectives without solving or binding', async () => {
    const stored = [
      {
        runId: 'opt-tail',
        savedAt: '2026-12-04T12:00:00Z',
        label: 'Tail run',
        objective: 'MAX_RETURN_ON_TVAR_100',
        horizon: 'FORWARD_PLANNING',
        view: 'ADJUSTED',
        fundCapitalM: 450,
        minLineShare: 0,
        lockInForceHedges: true,
        retro: {
          enabled: false,
          includeAggXl: true,
          includeCatXl: true,
          costOfCapitalPct: 10,
          minPremiumM: null,
          maxPremiumM: null,
          minLayers: null,
          maxLayers: null,
          stackLayers: false,
          minLineShare: 0,
          minRolPct: null,
          maxRolPct: null,
        },
        constraints: [{ kind: 'TVAR', label: '1-in-100 TVaR · all perils', detail: '≤ $95.0m' }],
        selectedPointIndex: 1,
        selectedPointStatus: 'Optimal',
        selectedTargetTvar250M: 90,
        metrics: {
          expectedProfitM: 9,
          meanRocPct: 6,
          returnOnCollateralPct: 11,
          returnToStdDev: 1.2,
          stdDevM: 4,
          tvar100M: 50,
          tvar250M: 80,
          returnToTvar100: 0.18,
          returnToTvar250: 0.11,
          returnToTvar500: 0.08,
          returnToTvar1000: 0.06,
          tvar50M: 30,
          tvar500M: 100,
          tvar1000M: 120,
          var100M: 40,
          var250M: 60,
          deployedCollateralM: 90,
          fundCapitalM: 450,
          capitalUtilizationPct: 20,
          capitalHeadroomM: 360,
          grossPremiumM: 18,
          netPremiumM: 16,
          expectedLossM: 7,
          elCapitalRatio: 0.04,
          riskRewardRatio: 0.11,
          retroPremiumM: 0,
          retroExpectedRecoveryM: 0,
        },
        layers: [
          {
            layerKey: 'fl',
            programmeId: 'fl',
            layerId: 'L1',
            cedentName: 'Florida Wind',
            programmeName: 'Cat',
            layerName: '1st',
            direction: 'ASSUMED',
            status: 'BOUND',
            currentShare: 0.4,
            optimalShare: 0.55,
            deltaShare: 0.15,
          },
          {
            layerKey: 'gulf',
            programmeId: 'gulf',
            layerId: 'L1',
            cedentName: 'Gulf Coast',
            programmeName: 'Cat',
            layerName: '1st',
            direction: 'ASSUMED',
            status: 'QUOTED',
            currentShare: 0.5,
            optimalShare: 0.3,
            deltaShare: -0.2,
          },
        ],
      },
      {
        runId: 'opt-sharpe',
        savedAt: '2026-12-04T15:00:00Z',
        label: 'Sharpe run',
        objective: 'MAX_RISK_ADJUSTED_RETURN',
        horizon: 'CURRENT',
        view: 'UNADJUSTED',
        fundCapitalM: 320,
        minLineShare: 0.1,
        lockInForceHedges: false,
        retro: {
          enabled: true,
          includeAggXl: false,
          includeCatXl: true,
          costOfCapitalPct: 12,
          minPremiumM: 1,
          maxPremiumM: 3,
          minLayers: null,
          maxLayers: 2,
          stackLayers: false,
          minLineShare: 0.5,
          minRolPct: null,
          maxRolPct: null,
        },
        constraints: [{ kind: 'CEDENT_CAP', label: 'Single cedent', detail: '≤ $40.0m' }],
        selectedPointIndex: 4,
        selectedPointStatus: 'Optimal',
        selectedTargetTvar250M: 70,
        metrics: {
          expectedProfitM: 7,
          meanRocPct: 5,
          returnOnCollateralPct: 9,
          returnToStdDev: 2.5,
          stdDevM: 3,
          tvar100M: 40,
          tvar250M: 66,
          returnToTvar100: 0.17,
          returnToTvar250: 0.1,
          returnToTvar500: 0.07,
          returnToTvar1000: 0.05,
          tvar50M: 20,
          tvar500M: 90,
          tvar1000M: 110,
          var100M: 30,
          var250M: 50,
          deployedCollateralM: 70,
          fundCapitalM: 320,
          capitalUtilizationPct: 22,
          capitalHeadroomM: 250,
          grossPremiumM: 12,
          netPremiumM: 11,
          expectedLossM: 5,
          elCapitalRatio: 0.03,
          riskRewardRatio: 0.1,
          retroPremiumM: 1,
          retroExpectedRecoveryM: 0.2,
        },
        layers: [
          {
            layerKey: 'fl',
            programmeId: 'fl',
            layerId: 'L1',
            cedentName: 'Florida Wind',
            programmeName: 'Cat',
            layerName: '1st',
            direction: 'ASSUMED',
            status: 'BOUND',
            currentShare: 0.4,
            optimalShare: 0.5,
            deltaShare: 0.1,
          },
          {
            layerKey: 'gulf',
            programmeId: 'gulf',
            layerId: 'L1',
            cedentName: 'Gulf Coast',
            programmeName: 'Cat',
            layerName: '1st',
            direction: 'ASSUMED',
            status: 'QUOTED',
            currentShare: 0.5,
            optimalShare: 0.2,
            deltaShare: -0.3,
          },
        ],
      },
    ];
    fetchMock.mockImplementation(async (url: string) => {
      const target = String(url);
      if (target.startsWith('/api/optimizer/runs')) return stored as never;
      if (target.includes('/api/optimizer/layers')) return bookCatalog(target) as never;
      return candidatesPage(target) as never;
    });
    postMock.mockImplementation(async (url: string, body?: unknown) => routeOptimizerPost(url, body) as never);
    renderOptimizer();

    fireEvent.click(screen.getByRole('button', { name: '3. Portfolio Dashboard' }));
    expect(await screen.findByText('Tail run')).toBeTruthy();
    expect(screen.getByText('Sharpe run')).toBeTruthy();
    expect(screen.getByText(/does not change the live book/)).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Tail run' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Sharpe run' }));

    const florida = await screen.findByTestId('theme-row-fl');
    expect(within(florida).getByText('Beneficial')).toBeTruthy();
    expect(florida.textContent).toContain('Profit ÷ 1-in-100 TVaR');
    expect(florida.textContent).toContain('Profit − λ × TVaR');
    const gulf = screen.getByTestId('theme-row-gulf');
    expect(within(gulf).getByText('Destructive')).toBeTruthy();
    expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/optimizer/explore'))).toBe(false);
    expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/optimizer/retro-apply'))).toBe(false);
  });

  it('saves the solved point, not controls changed after the run, and does not buy retro', async () => {
    const stored: unknown[] = [];
    fetchMock.mockImplementation(async (url: string) => {
      const target = String(url);
      if (target.startsWith('/api/optimizer/runs')) return [...stored] as never;
      if (target.includes('/api/optimizer/layers')) return bookCatalog(target) as never;
      return candidatesPage(target) as never;
    });
    postMock.mockImplementation(async (url: string, body?: unknown) => {
      if (String(url).startsWith('/api/optimizer/runs')) {
        const posted = body as { label?: string };
        const run = {
          runId: 'opt-saved',
          savedAt: '2026-12-04T16:00:00Z',
          ...(posted as object),
          label: posted.label || 'Expected return · point 1 · Forward',
        };
        stored.splice(0, stored.length, run);
        return run as never;
      }
      if (String(url).startsWith('/api/optimizer/explore')) {
        const solved = routeOptimizerPost(url, body) as {
          frontier: {
            pointIndex: number;
            metrics: Record<string, number>;
            layers: { deltaShare: number; optimalShare: number }[];
          }[];
        };
        const profitPeak = solved.frontier[0];
        const tailPeak = {
          ...profitPeak,
          pointIndex: 1,
          metrics: { ...profitPeak.metrics, expectedProfitM: 4, riskRewardRatio: 0.9 },
          layers: profitPeak.layers.map((layer) => ({ ...layer, deltaShare: -0.4, optimalShare: 0.1 })),
        };
        return { ...solved, frontier: [profitPeak, tailPeak] } as never;
      }
      return routeOptimizerPost(url, body) as never;
    });
    renderOptimizer();

    fireEvent.click(await screen.findByRole('button', { name: '+ Single Cedent' }));
    fireEvent.click(screen.getByRole('button', { name: 'Run Frontier Explorer' }));
    await waitFor(() =>
      expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/optimizer/explore'))).toBe(true),
    );
    const explores = postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/explore')).length;

    fireEvent.click(screen.getByRole('button', { name: '1. Optimization Config' }));
    fireEvent.change(screen.getByLabelText(/Primary objective/), { target: { value: 'TAIL' } });
    fireEvent.click(screen.getByRole('button', { name: '3. Portfolio Dashboard' }));
    await waitFor(() =>
      expect((screen.getByRole('button', { name: 'Save this point' }) as HTMLButtonElement).disabled).toBe(false),
    );
    expect(screen.getByTestId('saved-run-solve-note').textContent).toMatch(/last solve/);
    fireEvent.change(screen.getByRole('textbox', { name: 'Saved run name' }), { target: { value: 'December book' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save this point' }));

    await screen.findByText('December book');
    const saveCall = postMock.mock.calls.find(([url]) => String(url).startsWith('/api/optimizer/runs'));
    expect(saveCall).toBeTruthy();
    const body = saveCall?.[1] as {
      objective: string;
      horizon: string;
      view: string;
      fundCapitalM: number;
      minLineShare: number;
      lockInForceHedges: boolean;
      includedStatuses: string[] | null;
      layerBounds: unknown[];
      retro: { enabled: boolean; catXlReinstatements: number; catXlReinstatementPct: number };
      constraints: { kind: string; label: string }[];
      layers: { deltaShare: number }[];
      metrics: { expectedProfitM: number; returnToStdDev: number; tvar100M: number; tvar250M: number; meanRocPct: number };
      selectedPointIndex: number;
      clientRequestId: string;
    };
    expect(body.objective).toBe('MAX_EXPECTED_PROFIT');
    expect(body.selectedPointIndex).toBe(0);
    expect(body.metrics.expectedProfitM).toBe(10);
    expect(body.clientRequestId.length).toBeGreaterThanOrEqual(8);
    expect(body.horizon).toBe('FORWARD_PLANNING');
    expect(body.view).toBe('ADJUSTED');
    expect(body.fundCapitalM).toBe(450);
    expect(body.minLineShare).toBe(0);
    expect(body.lockInForceHedges).toBe(true);
    expect(body.retro.enabled).toBe(false);
    expect(body.retro.catXlReinstatements).toBe(1);
    expect(body.retro.catXlReinstatementPct).toBe(100);
    expect(body.includedStatuses).toBeNull();
    expect(body.layerBounds).toEqual([]);
    expect(body.constraints.some((row) => row.kind === 'CEDENT_CAP' && row.label === 'Single cedent')).toBe(true);
    expect(body.layers.some((row) => row.deltaShare === 0.25)).toBe(true);
    expect(body.metrics.expectedProfitM).toBe(10);
    expect(body.metrics.meanRocPct).toBe(9);
    expect(body.metrics.tvar100M).toBe(60);
    expect(body.metrics.tvar250M).toBe(90);
    expect(body.metrics.returnToStdDev).toBe(0);
    expect(body.selectedPointIndex).toBe(0);
    expect(postMock.mock.calls.filter(([url]) => String(url).startsWith('/api/optimizer/explore')).length).toBe(explores);
    expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/optimizer/retro-apply'))).toBe(false);
  });

  it('shows a portfolio stored on the server without solving again', async () => {
    const point = {
      pointIndex: 0,
      targetTvar250M: 55,
      status: 'Optimal',
      solver: 'HiGHS LP',
      metrics: { ...METRICS, tvar250M: 55, expectedProfitM: 12.5 },
      layers: [
        {
          layerKey: 'prog-farmers::lyr',
          programmeId: 'prog-farmers',
          layerId: 'lyr',
          cedentName: 'Farmers Group',
          programmeName: 'Cat XL',
          layerName: '1st',
          direction: 'ASSUMED',
          status: 'BOUND',
          regionPerils: ['US-FL-WS'],
          currentShare: 0.5,
          optimalShare: 0.75,
          deltaShare: 0.25,
          optimalLimitM: 15,
          optimalPremiumM: 2.25,
          optimalElM: 0.8,
          optimalExpectedProfitM: 1.45,
          coTvar100M: 3,
          coTvar250M: 6,
          coTvar250Pct: 10.9,
          coVar250M: 4,
          coVar250Pct: 7.3,
        },
      ],
      constraints: [],
      returnPeriodContributions: [],
    };
    fetchMock.mockImplementation(async (url: string) => {
      const target = String(url);
      if (target === '/api/optimizer/portfolios') {
        return [
          {
            resultId: 'pfl-kept',
            savedAt: '2026-12-07T09:00:00Z',
            label: 'Expected return · point 1',
            objective: 'MAX_EXPECTED_PROFIT',
            pointIndex: 0,
            status: 'Optimal',
            expectedProfitM: 12.5,
            tvar250M: 55,
            meanRocPct: 8,
          },
        ] as never;
      }
      if (target === '/api/optimizer/portfolios/pfl-kept') {
        return {
          resultId: 'pfl-kept',
          savedAt: '2026-12-07T09:00:00Z',
          label: 'Expected return · point 1',
          objective: 'MAX_EXPECTED_PROFIT',
          pointIndex: 0,
          status: 'Optimal',
          expectedProfitM: 12.5,
          tvar250M: 55,
          meanRocPct: 8,
          point,
        } as never;
      }
      if (target.startsWith('/api/optimizer/runs')) return [] as never;
      if (target.includes('/api/optimizer/layers')) return bookCatalog(target) as never;
      return candidatesPage(target) as never;
    });
    postMock.mockImplementation(async (url: string, body?: unknown) => routeOptimizerPost(url, body) as never);
    renderOptimizer();
    fireEvent.click(screen.getByRole('button', { name: '3. Portfolio Dashboard' }));
    expect(await screen.findByTestId('stored-portfolio-pfl-kept')).toBeTruthy();
    expect(await screen.findByText('Farmers Group')).toBeTruthy();
    expect(screen.getByText(/kept in the application database/i)).toBeTruthy();
    expect(postMock.mock.calls.some(([url]) => String(url).startsWith('/api/optimizer/explore'))).toBe(false);
  });

  it('shows Book Source with Live Book and disables Horizon Mode and status filters when a Business Plan is selected', async () => {
    fetchMock.mockImplementation(async (target: string) => {
      if (target === '/api/business-plans') {
        return [
          {
            planId: 'bp-2027',
            name: '2027 Renewal Plan',
            targetDate: '2027-01-01',
          },
        ] as never;
      }
      if (target.startsWith('/api/optimizer/runs') || target.startsWith('/api/optimizer/portfolios')) return [] as never;
      if (target.includes('/api/optimizer/layers')) return bookCatalog(target) as never;
      return candidatesPage(target) as never;
    });
    renderOptimizer();
    await openConfig();

    const bookSource = (await screen.findByLabelText('Book Source')) as HTMLSelectElement;
    expect(screen.queryByLabelText('Projected Business Plan')).toBeNull();
    const options = Array.from(bookSource.options).map((o) => o.textContent);
    expect(options[0]).toBe('Live Book');
    expect(options.join(' ')).not.toMatch(/CMS/);

    const horizonMode = screen.getByLabelText(/Horizon Mode/) as HTMLSelectElement;
    expect(horizonMode.disabled).toBe(false);
    expect((screen.getByRole('checkbox', { name: /^BOUND\b/ }) as HTMLInputElement).disabled).toBe(false);

    fireEvent.change(bookSource, { target: { value: 'bp-2027' } });
    await waitFor(() => expect(horizonMode.disabled).toBe(true));
    for (const cb of screen.getAllByRole('checkbox') as HTMLInputElement[]) {
      if (cb.closest('.status-filter')) {
        expect(cb.disabled).toBe(true);
      }
    }
    expect(screen.getByText(/All deals from 2027 Renewal Plan/)).toBeTruthy();

    fireEvent.change(bookSource, { target: { value: '' } });
    await waitFor(() => expect(horizonMode.disabled).toBe(false));
    expect((screen.getByRole('checkbox', { name: /^BOUND\b/ }) as HTMLInputElement).disabled).toBe(false);
  });
});
