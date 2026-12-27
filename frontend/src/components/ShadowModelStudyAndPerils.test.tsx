// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as apiClient from '../api/client';
import { PortfolioTimelineCompareView } from './PortfolioTimelineCompare';
import { ModelsAndOperations, CatModelsAndOps } from '../pages/CatModelsAndOps';
import type { GraphSpec, PortfolioCompareOptionsResponse, ProgrammeDeal } from '../types/contracts';
import { CONSTRAINT_PERILS } from '../utils/constraintScope';
import { filterChoices } from '../utils/filterOptions';
import { perilLabel, regionLabel } from '../utils/upliftRows';

vi.mock('./PortfolioEpChart', () => ({
  PortfolioCompareEpChart: ({ labelA, labelB }: { labelA: string; labelB: string }) => (
    <div data-testid="mock-compare-ep-chart">
      {labelA} vs {labelB}
    </div>
  ),
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SAMPLE_PROGS: ProgrammeDeal[] = [
  {
    programmeId: 'prog-farmers-us-27',
    uniqueCode: 'RL-2027-001',
    cedentName: 'Farmers Group',
    programmeName: 'US Wind Occ + Agg Tower',
    treatyYear: 2027,
    inceptionDate: '2027-01-01',
    expirationDate: '2027-12-31',
    currency: 'USD',
    status: 'BOUND',
    direction: 'ASSUMED',
    structure: 'OCC_XL',
    perils: ['WS', 'CS', 'WT'],
    regionPerils: ['US-FL-WS', 'US-NE-WT'],
    simSetId: 'sim-synth-cat-v1-100k',
    signedLine: 0.5,
    writtenLine: 1.0,
    graph: {
      graphId: 'g-farmers',
      version: 1,
      contentHash: 'h1',
      nodes: [],
      edges: [],
    },
    upliftSet: {
      upliftSetId: 'u-farmers',
      version: 1,
      contentHash: 'u1',
      rules: [],
    },
  } as unknown as ProgrammeDeal,
];

describe('Core 5 Perils (Winterstorm WT threaded, Cyber CY removed) & Shadow Model-Update Study', () => {
  it('includes Winterstorm (WT) across peril scopes, filters, and uplift labels with Cyber (CY) removed', () => {
    const constraintCodes = CONSTRAINT_PERILS.map((p) => p.code);
    expect([...constraintCodes].sort()).toEqual(['CS', 'EQ', 'WF', 'WS', 'WT']);
    expect(constraintCodes).not.toContain('CY');

    expect(perilLabel('WT')).toBe('Winterstorm');
    expect(regionLabel('US-NE')).toBe('New England');

    const g: GraphSpec = {
      graphId: 'g-wt',
      name: 'WT Graph',
      currency: 'USD',
      version: 1,
      contentHash: 'h',
      nodes: [
        { nodeId: 'src', nodeType: 'LOSS_SOURCE', label: 'Source', params: { simSetId: 'sim-1' }, position: { x: 0, y: 0 } },
        { nodeId: 'flt', nodeType: 'REGION_PERIL_FILTER', label: 'Filter', params: {}, position: { x: 100, y: 0 } },
      ],
      edges: [{ edgeId: 'e1', source: 'src', target: 'flt', sign: 1, weight: 1 }],
    };
    const choices = filterChoices(
      g,
      'flt',
      { 'sim-1': [{ region: 'US-NE', peril: 'WT', regionPeril: 'US-NE-WT' }] },
      'sim-1',
    );
    expect(choices.perils).toEqual([{ code: 'WT', label: 'WT (Winterstorm)' }]);
  });

  it('exposes Winterstorm (WT) and Freeze / Snow / Winter Wind sub-perils in Cat Modeling Run Builder', async () => {
    vi.spyOn(apiClient, 'fetchJson').mockImplementation(async (path: string) => {
      if (path.includes('/detected-assets')) {
        return {
          programmeId: 'prog-farmers-us-27',
          cedentName: 'Farmers Group',
          programmeName: 'US Wind Occ + Agg Tower',
          cedeDatabases: [
            {
              dbName: 'CEDE_FARMERS_2027',
              vendorFormat: 'AIR_CEDE',
              valuationDate: '2027-01-01',
              totalTivM: 12000,
              source: 'SEED',
              portfolios: [{ portfolioNum: 1, portfolioCode: 'P1', name: 'All Property', tivM: 12000 }],
            },
          ],
          rmsDatabases: [],
          rpxFiles: [],
          clfFiles: [],
        } as never;
      }
      if (path === '/api/model-runs') return [] as never;
      if (path === '/api/cat-models/exposure-dbs') return [] as never;
      if (path.includes('/model-recipe')) {
        return {
          programmeId: 'prog-farmers-us-27',
          recipeVersion: 1,
          status: 'LOCKED_AT_BIND',
          perilRuns: [],
          perilExposureTivM: {},
          contentHash: 'abc12345',
        } as never;
      }
      return [] as never;
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <CatModelsAndOps mode="deal" programmes={SAMPLE_PROGS} selectedProgId="prog-farmers-us-27" />
      </QueryClientProvider>,
    );

    const wtBtn = await screen.findByRole('button', { name: /Winterstorm/i });
    expect(wtBtn).toBeTruthy();
    expect(screen.queryByText(/Cyber/i)).toBeNull();

    fireEvent.click(wtBtn);
    expect(await screen.findByText(/Winterstorm Sub-Perils/i)).toBeTruthy();
    expect(screen.getByText('Freeze / Pipe Burst')).toBeTruthy();
    expect(screen.getByText('Snow & Ice Load')).toBeTruthy();
    expect(screen.getByText('Extratropical / Winter Wind')).toBeTruthy();
  });

  it('launches a non-destructive Shadow Model-Update Study in Models & Operations and navigates to Portfolio Compare', async () => {
    vi.spyOn(apiClient, 'fetchJson').mockImplementation(async (path: string) => {
      if (path === '/api/model-runs') {
        return [
          {
            jobId: 'job-air-shd01',
            vendor: 'AIR',
            engine: 'AIR_TOUCHSTONE',
            modelVersion: 'v13.0',
            programmeId: 'prog-farmers-us-27',
            cedentName: 'Farmers Group',
            edmDatabaseName: 'CEDE_FARMERS_2027',
            portfolioId: 'P1',
            status: 'completed',
            mode: 'mock',
            simSetId: 'sim-shadow-job-air-01',
            isShadow: true,
            settingsSummary: ['SHADOW · AIR WS v13 Study', 'WS'],
          },
        ] as never;
      }
      if (path === '/api/cat-models/exposure-dbs') return [] as never;
      if (path === '/api/cat-models/master-catalog') {
        return {
          masterCatalogVendor: 'RMS',
          defaultRho: 0.7,
          rhoByRegionPeril: {},
        } as never;
      }
      return [] as never;
    });

    const postSpy = vi.spyOn(apiClient, 'postJson').mockImplementation(async (path: string, body: unknown) => {
      if (path === '/api/cat-models/book-revaluation') {
        const req = body as Record<string, unknown>;
        return {
          vendor: String(req.vendor),
          targetPeril: String(req.targetPeril),
          toVersion: String(req.toVersion),
          scope: String(req.scope),
          campaignId: 'study-abc123',
          branchId: 'br-study01',
          branchName: 'AIR WS v13 Study',
          jobsLaunched: 3,
          affectedDealsCount: 3,
          totalDealsEvaluated: 12,
          beforePortfolioElM: 28.4,
          afterPortfolioElM: 31.2,
          deltaPortfolioElM: 2.8,
          deltaPortfolioElPct: 9.86,
          beforeExpectedProfitM: 44.1,
          afterExpectedProfitM: 41.3,
          beforeOep100M: 112.0,
          afterOep100M: 121.5,
          beforeAep100M: 128.0,
          afterAep100M: 138.4,
          beforeTvar250M: 175.2,
          afterTvar250M: 189.6,
          deltaTvar250M: 14.4,
          manifestId: 'mf-shadow-01',
          deals: [
            {
              programmeId: 'prog-farmers-us-27',
              cedentName: 'Farmers Group',
              programmeName: 'US Wind Occ + Agg Tower',
              status: 'BOUND',
              vendor: 'AIR',
              matchedPerils: ['WS'],
              edmDatabaseName: 'CEDE_FARMERS_2027',
              portfoliosUsed: 'P1',
              fromVersion: 'v12.0',
              toVersion: 'v13.0',
              beforeElM: 4.1,
              afterElM: 4.65,
              deltaElM: 0.55,
              deltaElPct: 13.4,
              ourPremiumM: 11.2,
              beforeLrPct: 36.6,
              afterLrPct: 41.5,
              shadowJobId: 'job-air-shd01',
              shadowSimSetId: 'sim-shadow-comp-study-abc123-prog-farmers-us-27',
            },
          ],
          note: 'Shadow Model-Update Study',
        } as never;
      }
      return {} as never;
    });

    const onOpenCompare = vi.fn();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ModelsAndOperations
          programmes={SAMPLE_PROGS}
          selectedProgId="prog-farmers-us-27"
          onOpenPortfolioCompare={onOpenCompare}
        />
      </QueryClientProvider>,
    );

    const studyInput = await screen.findByLabelText('Study Name');
    fireEvent.change(studyInput, { target: { value: 'AIR WS v13 Study' } });

    const versionSelect = screen.getByDisplayValue('RMS / HD v24.0');
    fireEvent.change(versionSelect, { target: { value: 'v13.0' } });

    fireEvent.click(screen.getByRole('button', { name: /Rerun Portfolio on Updated Model/i }));

    await waitFor(() => {
      expect(postSpy).toHaveBeenCalledWith(
        '/api/cat-models/book-revaluation',
        expect.objectContaining({
          toVersion: 'v13.0',
          studyName: 'AIR WS v13 Study',
          launchShadowJobs: true,
          saveAsBranch: true,
        }),
      );
    });

    expect(await screen.findByTestId('shadow-study-banner')).toBeTruthy();
    expect(screen.getByTestId('shadow-jobs-count').textContent).toContain('3 Shadow Jobs Launched');
    expect(screen.getByTestId('shadow-branch-name').textContent).toBe('AIR WS v13 Study');
    expect(screen.getByText('job-air-shd01')).toBeTruthy();

    fireEvent.click(screen.getByTestId('open-study-in-portfolio-compare'));
    expect(onOpenCompare).toHaveBeenCalledWith('br-study01');
  });

  it('auto-selects and compares a saved Shadow Model-Update Study branch in PortfolioTimelineCompareView', async () => {
    const options: PortfolioCompareOptionsResponse = {
      treatyYears: [2027, 2026],
      statuses: [{ status: 'BOUND', count: 3 }],
      renewalPeriods: ['1/1'],
      regionPerils: ['US-FL-WS', 'US-NE-WT'],
      presets: [
        {
          id: 'study-br-study01',
          name: 'AIR WS v13 Study',
          description: 'Shadow Model-Update Study vs Current As-Bound Book',
          portfolioA: {
            label: 'Current As-Bound Book',
            programmeIds: ['prog-farmers-us-27'],
            includeHedges: true,
          },
          portfolioB: {
            label: 'AIR WS v13 Study',
            includeHedges: true,
            branchId: 'br-study01',
          },
        },
      ],
      branches: [
        {
          branchId: 'br-study01',
          name: 'AIR WS v13 Study',
          description: 'Shadow Model-Update Study',
          scopeProgrammeIds: ['prog-farmers-us-27'],
          simSetOverrides: { 'prog-farmers-us-27': 'sim-shadow-comp-study-abc123-prog-farmers-us-27' },
        },
      ],
      contracts: [
        {
          programmeId: 'prog-farmers-us-27',
          treatyYear: 2027,
          status: 'BOUND',
          direction: 'ASSUMED',
          isHedge: false,
          inceptionDate: '2027-01-01',
          renewalPeriod: '1/1',
        },
      ],
    };

    const onRunCompare = vi.fn();
    render(
      <PortfolioTimelineCompareView
        options={options}
        result={null}
        isPending={false}
        error={null}
        defaultCapital={450}
        defaultView="ADJUSTED"
        initialPresetId="study-br-study01"
        onRunCompare={onRunCompare}
      />,
    );

    await waitFor(() => {
      expect(onRunCompare).toHaveBeenCalledWith(
        expect.objectContaining({
          portfolioA: expect.objectContaining({
            label: 'Current As-Bound Book',
            programmeIds: ['prog-farmers-us-27'],
          }),
          portfolioB: expect.objectContaining({
            label: 'AIR WS v13 Study',
            branchId: 'br-study01',
          }),
        }),
      );
    });

    const branchSelectB = screen.getByLabelText(/Portfolio B.*what-if branch/i) as HTMLSelectElement;
    expect(branchSelectB.value).toBe('br-study01');
  });
});
