// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ContractManager } from './ContractManager';
import { currencyMark, fmtMoneyB, fmtMoneyM, moneyIn, unitIn } from '../utils/format';
import { detectOptimizerConflicts } from '../utils/optimizerConstraints';
import { paretoCurveSummary } from '../utils/upliftRows';

/** Two layers, 6.0 at 5% and 4.0 at 10%: the average is (6 x 5 + 4 x 10) / 10 = 7%. */
const contract = {
  programmeId: 'prog-eur',
  chainId: 'chain-eur',
  priorContractId: null,
  cedentName: 'Rhein Mutual',
  programmeName: 'EU Wind XL',
  treatyYear: 2027,
  renewalPeriod: 'J27',
  office: 'BDA',
  underwriter: 'U',
  broker: 'B',
  status: 'BOUND',
  direction: 'ASSUMED',
  isHedge: false,
  structure: 'OCC_XL',
  instrument: 'UNL',
  placement: 'OPEN_MARKET',
  hoursClause: 72,
  writtenLine: 1,
  signedLine: 1,
  limit: 85,
  attachment: 80,
  depositPremium: 10,
  rol: 0.1176,
  brokeragePct: 0.07,
  contractBrokeragePct: 0.1,
  frontingFeePct: 0,
  collateralRequired: 85,
  currency: 'EUR',
  simSetId: 'sim-1',
  regionPerils: ['EU-DE-WS'],
  perils: ['WS'],
  customTags: [],
  upliftSet: { upliftSetId: 'u1', name: 'U', version: 1, rules: [], contentHash: '' },
  graph: {
    graphId: 'g1',
    name: 'G',
    version: 1,
    currency: 'EUR',
    nodes: [
      { nodeId: 'l1', nodeType: 'OCC_XL', label: 'L1', params: { occLimit: 50, depositPremium: 6, placedShare: 1 }, position: { x: 0, y: 0 } },
      { nodeId: 'l2', nodeType: 'OCC_XL', label: 'L2', params: { occLimit: 35, depositPremium: 4, placedShare: 1 }, position: { x: 0, y: 99 } },
    ],
    edges: [],
    contentHash: '',
  },
  profile: {
    uniqueCode: 'RL-1',
    programCode: 'P1',
    legalEntity: 'E',
    tradingUnit: 'T',
    planningClass: 'Property CAT',
    newOrRenewal: 'NEW',
    isMultiYear: false,
    cedentGroup: 'Rhein Mutual',
    cedentCountry: 'DEU',
    cedentCreditRating: 'AM Best A',
    brokerGroup: 'B',
    estimatedSignedPct: 1,
    limitBasis: 'UNL',
    claimTrigger: 'LOSSES_OCCURRING',
    lossEventType: '1ST_LOSS',
    reinstatementBasis: 'PRO_RATA_AMOUNT',
    economicInflationPct: 0,
    socialInflationPct: 0,
    gearingEffectPct: 0,
    rarcExposurePct: 0,
    rarcLayerPct: 0,
    rarcPricePct: 0,
    rarcTotalPct: 0,
  },
  version: 7,
  contentHash: 'c',
};

const dossier = {
  contract,
  relatedProgrammes: [],
  renewalChain: [],
  notes: [],
  pricingLink: {
    graphId: 'g1',
    graphVersion: 1,
    computeMs: 1,
    programmeLossRatio: 0.2,
    unadjustedNodes: [],
    adjustedNodes: [
      { nodeId: 'l1', nodeLabel: 'L1', nodeType: 'OCC_XL', el: 1.5, expectedRip: 0, elr: 0.2, epPoints: [] },
      { nodeId: 'l2', nodeLabel: 'L2', nodeType: 'OCC_XL', el: 0.5, expectedRip: 0, elr: 0.1, epPoints: [] },
    ],
  },
  exposureLink: null,
  modelingLink: { simSet: null, upliftSet: contract.upliftSet, modelRuns: [] },
  claimsCount: 0,
  recentManifests: [],
};

function open(sent: { url: string; method: string; body: Record<string, unknown> }[] = []) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      if (method !== 'GET') sent.push({ url, method, body: JSON.parse(String(init?.body ?? '{}')) });
      const body = method !== 'GET' ? contract : url.endsWith('/api/contracts') ? [contract] : url.includes('/dossier') ? dossier : [];
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ContractManager onSelectProgramme={() => undefined} />
    </QueryClientProvider>,
  );
}

describe('money in the currency of the deal', () => {
  it('shows $ for dollars, the code for anything else, and a bare number when no currency was stated', () => {
    expect([undefined, '', 'USD', 'usd', 'EUR', 'gbp', 'CAD', 'XXX'].map((c) => currencyMark(c))).toEqual(['$', '$', '$', '$', 'EUR ', 'GBP ', 'CAD ', '']);
    expect(fmtMoneyM(-12.5)).toBe('-$12.50m');
    expect(fmtMoneyM(-12.5, 2, { currency: 'EUR' })).toBe('-EUR 12.50m');
    expect(moneyIn('JPY').fmtMoneyM(3, 1, { signed: true })).toBe('+JPY 3.0m');
    expect(fmtMoneyB(1.5, 1, { currency: 'XXX' })).toBe('1.5B');
    expect([unitIn('$M', 'EUR'), unitIn('$B', 'EUR'), unitIn('%', 'EUR'), unitIn('$M')]).toEqual(['EUR M', 'EUR B', '%', '$M']);
  });

  it('puts the currency in uplift knots and optimizer warnings', () => {
    const row = { calibrationSource: 'PARETO', curvePoints: [{ lossThreshold: 20, factor: 1.2 }, { lossThreshold: 90, factor: 1.5 }], frequencyFactor: 1 };
    const text = paretoCurveSummary(row as never, 'EUR') ?? '';
    expect(text).toContain('EUR 20m');
    expect(text).not.toContain('$');
    const layer = { programmeId: 'p', layerId: 'l', cedentName: 'C', layerName: 'L', limit1xM: 100, minShare: 0, maxShare: 1, currentShare: 0.2 };
    const conflicts = detectOptimizerConflicts({ currency: 'EUR', layers: [layer], bounds: [], maxSingleCedentLimitM: 5, fundCapitalM: 10, minLineSizeShare: 0.2, serverConflicts: [] } as never);
    expect(JSON.stringify(conflicts)).not.toContain('$');
  });
});

describe('contract page of a deal in euros', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('prints no dollar sign in the ledger row or the headline figures', async () => {
    open();
    const row = (await screen.findByText('Rhein Mutual')).closest('tr')!;
    expect(row.textContent).toContain('EUR 85.0m');
    expect(row.textContent).not.toContain('$');
    fireEvent.click(row);
    const ribbon = await screen.findByTestId('programme-summary-metrics');
    expect(ribbon.textContent).toContain('EUR 85.0m');
    expect(ribbon.textContent).toContain('EUR 2.00m');
    expect(ribbon.textContent).not.toContain('$');
  });

  it('shows the typed contract rate beside the layer average and saves only contractBrokeragePct', async () => {
    const sent: { url: string; method: string; body: Record<string, unknown> }[] = [];
    open(sent);
    fireEvent.click((await screen.findByText('Rhein Mutual')).closest('tr')!);
    const box = await screen.findByTestId('contract-brokerage');
    expect(box.querySelector('.kpi-val')?.textContent).toBe('10.00%');
    expect(box.textContent).toContain('Average over the layers: 7.00%');
    fireEvent.click(within(box).getByRole('button', { name: 'Change' }));
    const input = within(box).getByLabelText('Contract brokerage, percent');
    fireEvent.change(input, { target: { value: '95' } });
    expect((within(box).getByRole('button', { name: 'Save rate' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(input, { target: { value: '12.5' } });
    fireEvent.click(within(box).getByRole('button', { name: 'Save rate' }));
    await waitFor(() => expect(sent.length).toBe(1));
    expect(sent[0]).toEqual({ url: expect.stringContaining('/api/contracts/prog-eur'), method: 'PUT', body: { contractBrokeragePct: 0.125, expectedVersion: 7 } });
  });
});

describe('new deal form', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('shows the rate a blank contract brokerage gives, and sends one only when typed', async () => {
    const sent: { url: string; method: string; body: Record<string, unknown> }[] = [];
    open(sent);
    await screen.findByText('Rhein Mutual');
    fireEvent.click(screen.getByRole('button', { name: /New (Deal|Contract)/i }));
    const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fireEvent.change(screen.getByRole('combobox', { name: 'Cedent / Counterparty' }), { target: { value: 'C' } });
    fireEvent.change(screen.getByPlaceholderText('Programme Name'), { target: { value: 'P' } });
    type('New deal inception date', '2027-01-01');
    type('New deal expiry date', '2027-12-31');
    type('Initial region peril filter', 'US-FL-WS');
    type('Layer ID', 'L1');
    type('Limit ($M)', '60');
    type('Xs ($M)', '90');
    type('ROL (%)', '10');
    type('Brokerage (%)', '5');
    type('Written (%)', '15');
    type('Signed (%)', '10');
    fireEvent.click(screen.getByRole('button', { name: '+ Add layer' }));
    const second = (label: string, value: string) => fireEvent.change(screen.getAllByLabelText(label)[1], { target: { value } });
    second('Layer ID', 'L2');
    second('Limit ($M)', '40');
    second('Xs ($M)', '150');
    second('ROL (%)', '10');
    second('Brokerage (%)', '10');
    second('Written (%)', '15');
    second('Signed (%)', '10');
    // Premiums 6 and 4, so (6 x 5% + 4 x 10%) / 10 = 7%.
    expect(screen.getByTestId('new-deal-derived-brokerage').textContent).toContain('7.00%');
    fireEvent.click(screen.getByRole('button', { name: 'Save Contract' }));
    await waitFor(() => expect(sent.length).toBe(1));
    expect('contractBrokeragePct' in sent[0].body).toBe(false);
    expect('brokeragePct' in sent[0].body).toBe(false);
  });
});
