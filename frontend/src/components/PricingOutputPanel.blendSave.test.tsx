// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { GraphSpec, ProgrammeDeal } from '../types/contracts';
import { BookQueryClient } from '../utils/bookQueryClient';
import { PricingOutputPanel } from './OutputNodePanels';

const graph: GraphSpec = {
  graphId: 'g', name: 'g', version: 1, currency: 'USD', edges: [], contentHash: 'test',
  nodes: [
    { nodeId: 'px', nodeType: 'PRICING_OUTPUT', label: 'Pricing', params: { contractId: 'owner', layerNodeId: 'lyr' }, position: { x: 0, y: 0 } },
  ],
};
const deal = { programmeId: 'owner', cedentName: 'Owner', programmeName: 'Cat', treatyYear: 2027, status: 'BOUND', simSetId: 's' } as unknown as ProgrammeDeal;
const fit = {
  layerId: 'lyr', peril: 'WS', catModelEl100M: 7, histBurnEl100M: null, paretoEl100M: null, paretoModel: null,
  unadjustedEl100M: 5, catModelWeight: 1, histBurnWeight: 0, paretoWeight: 0, unadjustedWeight: 0,
};

describe('pricing output panel, peril blend save', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('marks the stored figures of the book pages as out of date', async () => {
    const saves: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'PUT') saves.push(url);
      const body = url.includes('peril-el-fits') ? [fit] : url.includes('/layers') ? [{ nodeId: 'lyr', layerCode: 'A', label: 'A' }] : [];
      return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } });
    }));
    const qc = new BookQueryClient({ defaultOptions: { queries: { retry: false } } });
    const pages = [['portfolio', 'rollup'], ['optimizerCandidates', 'ADJUSTED'], ['contracts']];
    for (const key of pages) qc.setQueryData(key, { old: true });
    render(
      <QueryClientProvider client={qc}>
        <PricingOutputPanel node={graph.nodes[0]} graph={graph} allProgrammes={[deal]} onParams={() => undefined} />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Save Peril Blends' }));
    await waitFor(() => expect(saves).toHaveLength(1));
    await waitFor(() => {
      for (const key of pages) expect(qc.getQueryState(key)?.isInvalidated, key[0]).toBe(true);
    });
  });
});
