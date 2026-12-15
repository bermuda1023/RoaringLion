// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CatModelRecipeWorkbench } from '../components/CatModelRecipeCard';
import type { ProgrammeDeal } from '../types/contracts';
import { resolveEdmDatabaseName } from './CatModelsAndOps';
import { ExposureEclipseWorkbench } from './ExposureEclipseWorkbench';
import { StructuringStudio } from './StructuringStudio';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function emptyDetail(programmeId: string) {
  return {
    programmeId,
    exposureEclipseProgrammeId: '',
    cedentId: '',
    cedentName: 'American Family',
    chainId: '',
    programmeName: 'XOL SUBMISSION',
    treatyYear: 2027,
    office: 'BDA',
    status: 'QUOTED',
    direction: 'ASSUMED',
    structure: 'OCC_XL',
    currency: 'USD',
    serverName: '',
    edmDatabaseName: '',
    ertStatus: 'NO_EXPOSURE',
    exposureDataCutoffDate: '',
    totalTivM: 0,
    priorTivM: null,
    yoyTivChangePct: null,
    locationCount: 0,
    limitM: 25,
    attachmentM: 50,
    signedLine: 1,
    regionPerils: ['US-FL-WS'],
    perils: ['WS'],
    granularTivM: {},
    segmentTivM: {},
    linkedEdmDatabaseName: null,
    linkedViaCatModelJob: null,
    geographies: [],
    constructionMix: {},
    yearBuiltMix: {},
    storiesMix: {},
    distanceToCoastMix: {},
    layers: [],
  };
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('empty programme states', () => {
  it('does not invent an EDM name for a programme with no exposure database', () => {
    expect(resolveEdmDatabaseName('prog-american-family', [], [])).toBe('');
    expect(resolveEdmDatabaseName('prog-farmers-us-27', [], [])).toBe('EDM_FARMERS_2027_Q1');
  });

  it('shows no exposure uploaded on the exposure page', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/exposure/programmes/')) return jsonResponse(emptyDetail('prog-af'));
        if (url.includes('/api/exposure/presets')) return jsonResponse([]);
        if (url.includes('/api/exposure/portfolio')) {
          return jsonResponse({
            programmeCount: 0,
            totalTivM: 0,
            locationCount: 0,
            mapFeatures: [],
            currency: 'USD',
          });
        }
        if (url.includes('/api/exposure/industry')) return jsonResponse({ rows: [], totalTivM: 0 });
        return jsonResponse([]);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ExposureEclipseWorkbench
          programmes={
            [
              {
                programmeId: 'prog-af',
                cedentName: 'American Family',
                programmeName: 'XOL SUBMISSION',
                treatyYear: 2027,
                status: 'QUOTED',
              },
            ] as unknown as ProgrammeDeal[]
          }
          selectedProgId="prog-af"
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    expect((await screen.findByTestId('no-exposure-uploaded')).textContent).toContain(
      'No exposure uploaded for this programme',
    );
    expect(screen.getByTestId('exposure-empty-state').textContent).toContain(
      'No exposure uploaded for this programme',
    );
  });

  it('shows no exposure uploaded on the cat modeling recipe', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/api/cat-models/exposure-dbs')) return jsonResponse([]);
        if (url.includes('/model-recipe')) {
          return jsonResponse({
            programmeId: 'prog-af',
            recipeVersion: 1,
            status: 'DRAFT',
            perilRuns: [],
            perilExposureTivM: {},
            compositeSimSetId: null,
            contentHash: '',
          });
        }
        return jsonResponse([]);
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <CatModelRecipeWorkbench
          programmes={
            [
              {
                programmeId: 'prog-af',
                cedentName: 'American Family',
                programmeName: 'XOL SUBMISSION',
              },
            ] as unknown as ProgrammeDeal[]
          }
          selectedProgId="prog-af"
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    expect((await screen.findByTestId('no-cat-exposure')).textContent).toContain(
      'No exposure uploaded for this programme',
    );
  });

  it('shows no YELT uploaded in Structuring Studio', async () => {
    class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', ResizeObserver);
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse([])));
    const programme = {
      programmeId: 'prog-af',
      cedentName: 'American Family',
      programmeName: 'XOL SUBMISSION',
      treatyYear: 2027,
      status: 'QUOTED',
      direction: 'ASSUMED',
      structure: 'OCC_XL',
      instrument: 'UNL',
      simSetId: '',
      isHedge: false,
      currency: 'USD',
      upliftSet: { upliftSetId: 'u-af', name: 'None', version: 1, rules: [], contentHash: '' },
      graph: {
        graphId: 'g-af',
        name: 'American Family',
        version: 1,
        currency: 'USD',
        nodes: [],
        edges: [],
      },
    } as unknown as ProgrammeDeal;

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <StructuringStudio
          selectedProg={programme}
          allProgrammes={[programme]}
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('no-yelt-uploaded').textContent).toContain('No YELT uploaded for this programme');
    });
  });
});
