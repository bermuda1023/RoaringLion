// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ProgrammeBreadcrumb } from '../components/ProgrammeBreadcrumb';
import { ProgrammeHeader } from '../components/ProgrammeHeader';
import { CatModelsAndOps, ModelsAndOperations } from './CatModelsAndOps';
import { ProgrammeFiles } from './ProgrammeFiles';
import { UnderwritingNotes } from './UnderwritingNotes';
import type { ProgrammeDeal } from '../types/contracts';

const FARMERS: ProgrammeDeal = {
  programmeId: 'prog-farmers-us-27',
  cedentName: 'Farmers Group',
  programmeName: 'US Wind Occ + Agg Tower',
  treatyYear: 2027,
  renewalPeriod: 'J27',
  office: 'BDA',
  underwriter: 'Lead Underwriter',
  broker: 'Aon',
  status: 'BOUND',
  direction: 'ASSUMED',
  isHedge: false,
  structure: 'OCC_XL',
  instrument: 'UNL',
  inceptionDate: '2027-01-01',
  expiryDate: '2027-12-31',
  currency: 'USD',
  simSetId: 'sim-farmers-27',
  upliftSet: { upliftSetId: 'u1', name: 'u1', version: 1, rules: [], contentHash: 'h1' },
  graph: { graphId: 'g1', name: 'g1', version: 1, currency: 'USD', nodes: [], edges: [], contentHash: 'gh1' },
  writtenLine: 0.5,
  signedLine: 0.5,
  depositPremium: 7.8,
  limit: 35,
  rol: 0.2229,
  collateralRequired: 13.6,
  regionPerils: ['US-FL-WS'],
  version: 1,
};

const PACIFIC: ProgrammeDeal = {
  ...FARMERS,
  programmeId: 'prog-pacific-eq-27',
  cedentName: 'Pacific Coastal Ins',
  programmeName: 'CA Quake XL 2027',
  status: 'QUOTED',
};

function jsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function makeQueryClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  });
}

beforeEach(() => {
  vi.stubGlobal(
    'ResizeObserver',
    class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, '', '/');
});

describe('Workflow top bar and ProgrammeHeader band', () => {
  it('renders the top bar in workflow order with Files right-aligned and no duplicate metadata pill', () => {
    const onNavigate = vi.fn();
    render(
      <ProgrammeBreadcrumb
        current="notes"
        programmeId={FARMERS.programmeId}
        cedentName={FARMERS.cedentName}
        programmeName={FARMERS.programmeName}
        status={FARMERS.status}
        onNavigate={onNavigate}
      />,
    );

    const nav = screen.getByTestId('programme-breadcrumb');
    const buttons = within(nav).getAllByRole('button').map((b) => b.textContent?.trim());
    expect(buttons).toEqual([
      'Programs',
      'Cat Modeling',
      'Underwriting Notes',
      'Burn & Claims',
      'Structuring Studio',
      'Exposure & Map',
      'Files',
    ]);
    expect(within(nav).queryByText('Farmers Group')).toBeNull();
    expect(screen.getByTestId('breadcrumb-files-step').closest('.rl-breadcrumb-right')).toBeTruthy();

    fireEvent.click(screen.getByTestId('breadcrumb-files-step'));
    expect(onNavigate).toHaveBeenCalledWith('files');
  });

  it('shows programme identity and badges in ProgrammeHeader, or "No programme selected" when empty', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/dossier')) {
          return jsonResponse({
            contract: {
              ...FARMERS,
              profile: {
                uniqueCode: 'RL-2027-001',
                tradingUnit: 'Property Cat',
                planningClass: 'US Wind',
                cedentCreditRating: 'A',
              },
            },
          });
        }
        return jsonResponse([]);
      }),
    );

    const qc = makeQueryClient();
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <ProgrammeHeader programme={FARMERS} pageTitle="Underwriting Notes" />
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('programme-header-name').textContent).toContain('Farmers Group');
    expect(screen.getByTestId('programme-header-name').textContent).toContain('US Wind Occ + Agg Tower');
    expect(screen.getByTestId('programme-header-direction').textContent).toBe('Long');
    expect(screen.getByTestId('programme-header-type').textContent).toBe('UNL');
    expect(screen.getByTestId('programme-header-status').textContent).toBe('BOUND');
    expect(screen.getByTestId('programme-header-dates').textContent).toBe('2027-01-01 → 2027-12-31');
    expect(screen.getByTestId('programme-header-page-label').textContent).toBe('Underwriting Notes');

    await waitFor(() => {
      expect(screen.getByTestId('programme-header-code').textContent).toBe('RL-2027-001');
      expect(screen.getByTestId('programme-header-class').textContent).toContain('Property Cat · US Wind · A');
    });

    rerender(
      <QueryClientProvider client={qc}>
        <ProgrammeHeader programme={null} pageTitle="Underwriting Notes" />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId('programme-header-empty').textContent).toBe('No programme selected');
  });
});

describe('UnderwritingNotes and ProgrammeFiles standalone pages', () => {
  it('renders Underwriting Notes with memo, composer, discussion trail, and focused note highlight', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/dossier')) {
          return jsonResponse({
            contract: FARMERS,
            notes: [
              {
                noteId: 'note-1',
                programmeId: FARMERS.programmeId,
                cedentName: FARMERS.cedentName,
                author: 'Jane',
                category: 'UNDERWRITING',
                body: 'Hold 100m attachment floor.',
                createdAt: '2027-01-02T10:00:00Z',
              },
            ],
          });
        }
        if (url.includes('/uw-memo')) return jsonResponse({ sections: [], sources: [] });
        return jsonResponse([]);
      }),
    );

    render(
      <QueryClientProvider client={makeQueryClient()}>
        <UnderwritingNotes
          programme={FARMERS}
          programmes={[FARMERS, PACIFIC]}
          focusNoteId="note-1"
          onSelectProgramme={() => undefined}
          onClearProgramme={() => undefined}
        />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('Hold 100m attachment floor.')).toBeTruthy();
    const noteCard = document.querySelector('[data-note-id="note-1"]');
    expect(noteCard?.getAttribute('data-note-focus')).toBe('true');
    expect(screen.getByRole('button', { name: 'Post Timestamped Note' })).toBeTruthy();
  });

  it('renders ProgrammeFiles reusing ProgrammeIntakePanel with file upload and folder watch', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/dossier')) {
          return jsonResponse({ contract: { ...FARMERS, watchedFolder: 'farmers-2027' } });
        }
        return jsonResponse([]);
      }),
    );

    render(
      <QueryClientProvider client={makeQueryClient()}>
        <ProgrammeFiles
          programme={FARMERS}
          programmes={[FARMERS]}
          onSelectProgramme={() => undefined}
          onClearProgramme={() => undefined}
        />
      </QueryClientProvider>,
    );

    const section = await screen.findByTestId('programme-files-section');
    expect(section.textContent).toContain('the platform');
    const input = screen.getByTestId('submission-file-input') as HTMLInputElement;
    expect(input.accept).toContain('.png');
    expect(input.accept).toContain('.xls');
    expect(input.accept).toContain('.md');
  });
});

describe('Cat Modeling vs Models & Operations split', () => {
  const mockJobs = [
    {
      jobId: 'job-farmers',
      programmeId: FARMERS.programmeId,
      cedentName: 'Farmers Group',
      vendor: 'AIR',
      engine: 'AIR_TOUCHSTONE',
      modelVersion: 'v13.0',
      edmDatabaseName: 'CEDE_FARMERS_2027',
      status: 'completed',
      mode: 'MOCK',
      simSetId: 'sim-farmers-air',
      settingsSummary: ['WS'],
    },
    {
      jobId: 'job-pacific',
      programmeId: PACIFIC.programmeId,
      cedentName: 'Pacific Coastal Ins',
      vendor: 'RMS',
      engine: 'RMS_IRP',
      modelVersion: 'v23.0',
      edmDatabaseName: 'EDM_PACIFIC_2027',
      status: 'completed',
      mode: 'MOCK',
      simSetId: 'sim-pacific-rms',
      settingsSummary: ['EQ'],
    },
  ];

  function mockCatApi() {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/model-runs')) return jsonResponse(mockJobs);
        if (url.includes('/detected-assets')) {
          return jsonResponse({
            programmeId: FARMERS.programmeId,
            cedentName: FARMERS.cedentName,
            programmeName: FARMERS.programmeName,
            cedeDatabases: [],
            rmsDatabases: [],
            rpxFiles: [],
            clfFiles: [],
          });
        }
        if (url.includes('/model-recipe')) {
          return jsonResponse({
            programmeId: FARMERS.programmeId,
            recipeVersion: 1,
            status: 'DRAFT',
            perilRuns: [],
            perilExposureTivM: {},
            contentHash: 'abc12345',
          });
        }
        if (url.includes('/exposure-dbs')) return jsonResponse([]);
        if (url.includes('/fund-ops/investors')) {
          return jsonResponse([
            { seriesId: 'S-A', investorName: 'Fund LP', shareClass: 'Class A', navM: 120, trappedSidePocketM: 5 },
          ]);
        }
        if (url.includes('/market-marks')) return jsonResponse([]);
        if (url.includes('/master-catalog')) return jsonResponse({ entries: [], databases: [] });
        return jsonResponse([]);
      }),
    );
  }

  it('scopes Cat Modeling (deal mode) to the open programme with Show all deals toggle and omits book ops', async () => {
    mockCatApi();
    render(
      <QueryClientProvider client={makeQueryClient()}>
        <CatModelsAndOps mode="deal" programmes={[FARMERS, PACIFIC]} selectedProgId={FARMERS.programmeId} />
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('cat-model-launcher-card')).toBeTruthy();
    expect(screen.getByTestId('cat-model-recipe-card')).toBeTruthy();
    expect(screen.queryByTestId('fund-ops-utilities-card')).toBeNull();

    const monitor = screen.getByTestId('global-cat-jobs-monitor');
    await waitFor(() => expect(within(monitor).getByText('Farmers Group')).toBeTruthy());
    expect(within(monitor).queryByText('Pacific Coastal Ins')).toBeNull();

    fireEvent.click(screen.getByTestId('jobs-show-all-deals-toggle'));
    expect(await within(monitor).findByText('Pacific Coastal Ins')).toBeTruthy();
  });

  it('shows all deals jobs, Master Catalog, and Revaluation on Models & Operations without legacy Fund Ops / Slip Intake box', async () => {
    mockCatApi();
    render(
      <QueryClientProvider client={makeQueryClient()}>
        <ModelsAndOperations programmes={[FARMERS, PACIFIC]} selectedProgId={FARMERS.programmeId} />
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('models-operations-page')).toBeTruthy();
    expect(screen.queryByTestId('cat-model-launcher-card')).toBeNull();
    expect(screen.queryByTestId('fund-ops-utilities-card')).toBeNull();
    expect(screen.queryByText('Slip Intake')).toBeNull();
    expect(screen.queryByText('+ Generate Synthetic SimSet')).toBeNull();

    const monitor = screen.getByTestId('global-cat-jobs-monitor');
    await waitFor(() => {
      expect(within(monitor).getByText('Farmers Group')).toBeTruthy();
      expect(within(monitor).getByText('Pacific Coastal Ins')).toBeTruthy();
    });
  });
});

describe('App sidebar order and legacy link forwarding', () => {
  function mockAppApi() {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/health')) return jsonResponse({ status: 'ok', programmesLoaded: 2 });
        if (url.endsWith('/api/programmes') || url.includes('/api/programmes?')) {
          return jsonResponse([FARMERS, PACIFIC]);
        }
        if (url.includes('/dossier')) return jsonResponse({ contract: FARMERS, notes: [] });
        if (url.includes('/uw-memo')) return jsonResponse({ sections: [], sources: [] });
        if (url.includes('/burn-cost')) {
          return jsonResponse({ programmeId: FARMERS.programmeId, averageAnnualBurnM: 0, eventRows: [], yearlyRows: [], events: [] });
        }
        return jsonResponse([]);
      }),
    );
  }

  it('renders Underwriting and Data & Models sidebar groups in the planned order', async () => {
    mockAppApi();
    window.history.replaceState(null, '', '/prog-farmers-us-27/notes');
    const { App } = await import('../App');
    render(
      <QueryClientProvider client={makeQueryClient()}>
        <App />
      </QueryClientProvider>,
    );

    const sidebar = await screen.findByTestId('kraken-sidebar');
    const groups = Array.from(sidebar.querySelectorAll('.nav-group'));
    const byLabel = new Map(
      groups.map((g) => [
        g.querySelector('.nav-group-label')?.textContent?.trim() ?? '',
        Array.from(g.querySelectorAll('button .nav-label')).map((el) => el.textContent?.trim()),
      ]),
    );

    expect(byLabel.get('Underwriting')).toEqual([
      'Programs',
      'Cat Modeling',
      'Underwriting Notes',
      'Burn & Claims',
      'Structuring Studio',
      'Exposure & Map',
      'Files',
    ]);
    expect(byLabel.get('Data & Models')).toEqual(['Simulation Sets', 'Models & Operations']);
  }, 15_000);

  it('forwards legacy /contracts/notes, /contracts/burnclaims, and /contracts/intake URLs to the new pages', async () => {
    mockAppApi();
    const { App } = await import('../App');

    for (const [legacyPath, expectedPath, expectedTestId] of [
      ['/prog-farmers-us-27/contracts/notes', '/prog-farmers-us-27/notes', 'underwriting-notes-page'],
      ['/prog-farmers-us-27/contracts/intake', '/prog-farmers-us-27/files', 'programme-files-page'],
      ['/prog-farmers-us-27/contracts/burnclaims', '/prog-farmers-us-27/burn', 'burn-claims-prog-farmers-us-27'],
    ] as const) {
      window.history.replaceState(null, '', legacyPath);
      const { unmount } = render(
        <QueryClientProvider client={makeQueryClient()}>
          <App />
        </QueryClientProvider>,
      );

      await waitFor(() => expect(window.location.pathname).toBe(expectedPath));
      expect(await screen.findByTestId(expectedTestId)).toBeTruthy();
      unmount();
    }
  });
});
