// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ProgrammeDeal } from '../types/contracts';
import { StructuringStudio } from './StructuringStudio';

const updateGraph = vi.fn(async (_id: string, graph: unknown) => ({ graph }));

vi.mock('../api/client', () => ({
  apiUrl: (path: string) => path,
  api: {
    updateGraph: (...args: unknown[]) => updateGraph(...(args as [string, unknown])),
    listSimSets: async () => [],
    listPricingBindings: async () => [],
    listGraphTemplates: async () => [],
    listRelatedProgrammes: async () => [],
    getPortfolioSnapshotInfo: async () => null,
    evaluateProgramme: async () => ({
      computeMs: 1,
      cacheHits: 0,
      cacheMisses: 0,
      views: {
        UNADJUSTED: [
          {
            nodeId: 'out-yelt-agg',
            nodeLabel: 'YELT Output (Agg XL)',
            nodeType: 'YELT_OUTPUT',
            view: 'UNADJUSTED',
            currency: 'USD',
            el: 0.22,
            sd: 0,
            maxOcc: 0,
            maxYear: 0,
            expectedRip: 0,
            epPoints: [],
          },
        ],
        ADJUSTED: [
          {
            nodeId: 'out-yelt-agg',
            nodeLabel: 'YELT Output (Agg XL)',
            nodeType: 'YELT_OUTPUT',
            view: 'ADJUSTED',
            currency: 'USD',
            el: 0.32,
            sd: 0,
            maxOcc: 0,
            maxYear: 0,
            expectedRip: 0,
            epPoints: [{ returnPeriod: 250, tvar: 0, var: 0, probability: 0.004 }],
          },
        ],
      },
    }),
    updateUplifts: async () => ({}),
    bindProgramme: async () => ({}),
  },
}));

const programme = {
  programmeId: 'prog-farmers-us-27',
  cedentName: 'Farmers Group',
  programmeName: 'US Wind Occ + Agg Tower',
  treatyYear: 2027,
  renewalPeriod: 'J27',
  office: 'BDA',
  underwriter: 'Lead',
  broker: 'Broker A',
  status: 'BOUND',
  direction: 'ASSUMED',
  structure: 'OCC_XL',
  instrument: 'UNL',
  currency: 'USD',
  simSetId: 'sim-synth-cat-v1-100k',
  upliftSet: { upliftSetId: 'u', name: 'u', version: 1, rules: [], contentHash: 'h' },
  writtenLine: 1,
  signedLine: 1,
  depositPremium: 19.3,
  limit: 85,
  rol: 0.22,
  collateralRequired: 65,
  regionPerils: ['US-FL-WS'],
  perils: ['WS'],
  graph: {
    graphId: 'grp-farmers-us-27',
    name: 'Farmers',
    version: 1,
    currency: 'USD',
    contentHash: 'h',
    nodes: [
      { nodeId: 'lyr-agg-1', nodeType: 'AGG_XL', label: 'Annual Agg XL', params: { layerCode: 'L2' }, position: { x: 0, y: 0 } },
      { nodeId: 'out-yelt-agg', nodeType: 'YELT_OUTPUT', label: 'YELT Output (Agg XL)', params: {}, position: { x: 100, y: 0 } },
    ],
    edges: [{ edgeId: 'e5', source: 'lyr-agg-1', target: 'out-yelt-agg', sign: 1, weight: 1 }],
  },
} as ProgrammeDeal;

afterEach(() => {
  cleanup();
  updateGraph.mockClear();
});

describe('StructuringStudio node delete', () => {
  it('saves the graph without a deleted YELT output so a refresh cannot restore it', async () => {
    class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', ResizeObserver);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <StructuringStudio selectedProg={programme} onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText('YELT Output (Agg XL)')).toBeTruthy());
    fireEvent.click(screen.getByText('YELT Output (Agg XL)'));
    fireEvent.click(screen.getByRole('button', { name: 'Delete Node' }));

    await waitFor(() => expect(updateGraph).toHaveBeenCalledTimes(1));
    const saved = updateGraph.mock.calls[0][1] as { nodes: { nodeId: string }[]; edges: { target: string }[] };
    expect(saved.nodes.map((n) => n.nodeId)).toEqual(['lyr-agg-1']);
    expect(saved.edges).toEqual([]);
  });
});
