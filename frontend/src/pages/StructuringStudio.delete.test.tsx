// @vitest-environment jsdom
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ProgrammeDeal } from '../types/contracts';
import { StructuringStudio } from './StructuringStudio';

const updateGraph = vi.fn(async (_id: string, graph: unknown) => ({ graph }));

type SavedGraph = { nodes: { nodeId: string; params?: { layerCode?: string } }[]; edges: { target: string }[] };

vi.mock('../api/client', () => ({
  apiUrl: (path: string) => path,
  api: {
    updateGraph: (...args: unknown[]) => updateGraph(...(args as [string, unknown])),
    listSimSets: async () => [],
    listPricingBindings: async () => [],
    listGraphTemplates: async () => [],
    listRelatedProgrammes: async () => [],
    listProgrammes: () => new Promise(() => []),
    getPortfolioSnapshotInfo: async () => null,
    getDealAnalytics: () => new Promise(() => ({})),
    updateContract: async () => ({}),
    evaluateProgramme: async () => ({
      computeMs: 1,
      cacheHits: 0,
      cacheMisses: 0,
      views: {
        UNADJUSTED: [
          {
            nodeId: 'lyr-agg-1',
            nodeLabel: 'Annual Agg XL',
            nodeType: 'AGG_XL',
            view: 'UNADJUSTED',
            currency: 'USD',
            el: 0.22,
            sd: 0,
            maxOcc: 0,
            maxYear: 0,
            expectedRip: 0,
            epPoints: [],
          },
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
            nodeId: 'lyr-agg-1',
            nodeLabel: 'Annual Agg XL',
            nodeType: 'AGG_XL',
            view: 'ADJUSTED',
            currency: 'USD',
            el: 0.32,
            sd: 0,
            maxOcc: 0,
            maxYear: 0,
            expectedRip: 0,
            epPoints: [{ returnPeriod: 250, tvar: 0, var: 0, probability: 0.004 }],
          },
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
    getProgramme: async () => ({ version: 1 }),
    bindPreview: async () => [],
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
  status: 'QUOTED',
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
  updateGraph.mockReset();
  updateGraph.mockImplementation(async (_id: string, graph: unknown) => ({ graph }));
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
    const saved = updateGraph.mock.calls[0][1] as SavedGraph;
    expect(saved.nodes.map((n) => n.nodeId)).toEqual(['lyr-agg-1']);
    expect(saved.edges).toEqual([]);
  });

  it('keeps an edit made while the delete save is in flight', async () => {
    let resolveDelete: (value: unknown) => void = () => {};
    updateGraph.mockImplementation(
      (_id, graph) =>
        new Promise((resolve) => {
          resolveDelete = () => resolve({ graph });
        }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const serverGraph = {
      ...programme.graph,
      version: 2,
      nodes: programme.graph.nodes.filter((n) => n.nodeId !== 'out-yelt-agg'),
      edges: [],
    };
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <StructuringStudio selectedProg={programme} onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getAllByText('YELT Output (Agg XL)').length).toBeGreaterThan(0));
    fireEvent.click(screen.getAllByText('YELT Output (Agg XL)')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Delete Node' }));
    fireEvent.click(screen.getByRole('button', { name: /Review Statistics/ }));
    await waitFor(() => expect(screen.getAllByTestId('node-stat-row').length).toBeGreaterThan(0));
    const layerCell = screen.getAllByText('Annual Agg XL').find((el) => el.closest('tr'));
    fireEvent.click(layerCell ?? screen.getAllByText('Annual Agg XL')[0]);
    fireEvent.change(screen.getByPlaceholderText('e.g. L1'), { target: { value: 'L9' } });
    resolveDelete({});
    rerender(
      <QueryClientProvider client={qc}>
        <StructuringStudio
          selectedProg={{ ...programme, graph: serverGraph }}
          onSelectProgramme={() => {}}
        />
      </QueryClientProvider>,
    );

    expect(screen.getByPlaceholderText('e.g. L1')).toHaveProperty('value', 'L9');
    expect(updateGraph.mock.calls.every((call) => !(call[1] as SavedGraph).nodes.some((n) => n.nodeId === 'out-yelt-agg'))).toBe(true);
  });

  it('does not let a slower save restore a node deleted while that save was in flight', async () => {
    const pending: Array<() => void> = [];
    updateGraph.mockImplementation(
      (_id, graph) =>
        new Promise((resolve) => {
          pending.push(() => resolve({ graph }));
        }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <StructuringStudio selectedProg={programme} onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByRole('button', { name: 'Save & Re-Price DAG' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Save & Re-Price DAG' }));
    fireEvent.click(screen.getAllByText('YELT Output (Agg XL)')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Delete Node' }));
    expect(updateGraph).toHaveBeenCalledTimes(1);
    pending[0]();

    await waitFor(() => expect(updateGraph).toHaveBeenCalledTimes(2));
    pending[1]();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save & Re-Price DAG' })).toBeTruthy());
    await Promise.resolve();
    expect(updateGraph).toHaveBeenCalledTimes(2);
    const last = updateGraph.mock.calls[1][1] as SavedGraph;
    expect(last.nodes.map((n) => n.nodeId)).toEqual(['lyr-agg-1']);
    expect(last.edges).toEqual([]);
    expect(updateGraph.mock.calls[0][0]).toBe('prog-farmers-us-27');
    expect(updateGraph.mock.calls[1][0]).toBe('prog-farmers-us-27');
  });

  it('does not write the current draft onto the previous programme when a save is in flight', async () => {
    let resolveSave: () => void = () => {};
    updateGraph.mockImplementation(
      (_id, graph) =>
        new Promise((resolve) => {
          resolveSave = () => resolve({ graph });
        }),
    );
    const other = {
      ...programme,
      programmeId: 'prog-other',
      programmeName: 'Other Tower',
      graph: {
        ...programme.graph,
        graphId: 'grp-other',
        version: 1,
        nodes: [{ nodeId: 'lyr-other', nodeType: 'OCC_XL', label: 'Other Layer', params: { layerCode: 'L1' }, position: { x: 0, y: 0 } }],
        edges: [],
      },
    } as ProgrammeDeal;
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <StructuringStudio selectedProg={programme} onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByRole('button', { name: 'Save & Re-Price DAG' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Save & Re-Price DAG' }));
    rerender(
      <QueryClientProvider client={qc}>
        <StructuringStudio selectedProg={other} onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );
    resolveSave();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save & Re-Price DAG' })).toBeTruthy());
    await Promise.resolve();
    expect(updateGraph).toHaveBeenCalledTimes(1);
    expect(updateGraph.mock.calls[0][0]).toBe('prog-farmers-us-27');
    const saved = updateGraph.mock.calls[0][1] as SavedGraph;
    expect(saved.nodes.some((n) => n.nodeId === 'lyr-other')).toBe(false);
  });

  it('keeps a deleted node gone when switching away before the cache updates and switching back', async () => {
    let resolveDelete: () => void = () => {};
    updateGraph.mockImplementation(
      (_id, graph) =>
        new Promise((resolve) => {
          resolveDelete = () => resolve({ graph });
        }),
    );
    const other = {
      ...programme,
      programmeId: 'prog-other',
      programmeName: 'Other Tower',
      graph: {
        ...programme.graph,
        graphId: 'grp-other',
        version: 1,
        nodes: [{ nodeId: 'lyr-other', nodeType: 'OCC_XL', label: 'Other Layer', params: { layerCode: 'L1' }, position: { x: 0, y: 0 } }],
        edges: [],
      },
    } as ProgrammeDeal;
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(['programmes'], [programme, other]);

    function Harness() {
      const { data } = useQuery({
        queryKey: ['programmes'],
        queryFn: () => new Promise<ProgrammeDeal[]>(() => undefined),
        initialData: [programme, other],
      });
      const [id, setId] = useState(programme.programmeId);
      const selected = data.find((prog) => prog.programmeId === id) ?? data[0];
      return (
        <>
          <button type="button" onClick={() => setId(other.programmeId)}>Show other</button>
          <button type="button" onClick={() => setId(programme.programmeId)}>Show farmers</button>
          <StructuringStudio selectedProg={selected} onSelectProgramme={setId} />
        </>
      );
    }

    render(
      <QueryClientProvider client={qc}>
        <Harness />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getAllByText('YELT Output (Agg XL)').length).toBeGreaterThan(0));
    fireEvent.click(screen.getAllByText('YELT Output (Agg XL)')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Delete Node' }));
    fireEvent.click(screen.getByRole('button', { name: 'Show other' }));
    resolveDelete();
    await waitFor(() => {
      const cached = qc.getQueryData<ProgrammeDeal[]>(['programmes']);
      const saved = cached?.find((prog) => prog.programmeId === programme.programmeId);
      expect(saved?.graph.nodes.some((node) => node.nodeId === 'out-yelt-agg')).toBe(false);
    });
    fireEvent.click(screen.getByRole('button', { name: 'Show farmers' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save & Re-Price DAG' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Save & Re-Price DAG' }));
    await waitFor(() => expect(updateGraph).toHaveBeenCalledTimes(2));
    expect(updateGraph.mock.calls.every((call) => call[0] === programme.programmeId)).toBe(true);
    expect(
      updateGraph.mock.calls.every((call) => !(call[1] as SavedGraph).nodes.some((node) => node.nodeId === 'out-yelt-agg')),
    ).toBe(true);
  });

  it('keeps the server graph, including codes, labels, normalized params, and version', async () => {
    const clientNode = {
      nodeId: 'lyr-agg-1',
      nodeType: 'AGG_XL',
      label: 'Client draft layer',
      params: { layerCode: '', aggLimit: '50', aggAttachment: '10.0' },
      position: { x: 0, y: 0 },
    };
    const draftProgramme = {
      ...programme,
      graph: {
        ...programme.graph,
        version: 1,
        contentHash: 'client-hash',
        nodes: [clientNode],
        edges: [],
      },
    } as ProgrammeDeal;
    const serverGraph = {
      ...draftProgramme.graph,
      version: 7,
      contentHash: 'server-hash',
      nodes: [
        {
          ...clientNode,
          label: 'Server Agg XL',
          params: { layerCode: 'L4', aggLimit: 50, aggAttachment: 10 },
          position: { x: 12, y: 24 },
        },
      ],
    };
    updateGraph.mockImplementation(async () => ({ ...draftProgramme, graph: serverGraph }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(['programmes'], [draftProgramme]);

    function Harness() {
      const { data } = useQuery({
        queryKey: ['programmes'],
        queryFn: () => new Promise<ProgrammeDeal[]>(() => undefined),
        initialData: [draftProgramme],
      });
      return <StructuringStudio selectedProg={data[0]} onSelectProgramme={() => {}} />;
    }

    render(
      <QueryClientProvider client={qc}>
        <Harness />
      </QueryClientProvider>,
    );

    const canvasOf = () => {
      const canvas = document.querySelector('.studio-canvas');
      expect(canvas).toBeTruthy();
      return within(canvas as HTMLElement);
    };
    await waitFor(() => expect(canvasOf().getByText('Client draft layer')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Save & Re-Price DAG' }));

    await waitFor(() => expect(canvasOf().getByText('Server Agg XL')).toBeTruthy());
    expect(canvasOf().queryByText('Client draft layer')).toBeNull();
    expect(screen.getAllByText('L4').length).toBeGreaterThan(0);

    const cached = qc.getQueryData<ProgrammeDeal[]>(['programmes']);
    expect(cached?.[0].graph).toEqual(serverGraph);

    fireEvent.click(canvasOf().getByText('Server Agg XL'));
    expect(screen.getByPlaceholderText('e.g. L1')).toHaveProperty('value', 'L4');
    expect(screen.getByPlaceholderText('e.g. 95')).toHaveProperty('value', '10');
    expect(screen.getByPlaceholderText('e.g. 35')).toHaveProperty('value', '50');

    const sent = updateGraph.mock.calls[0][1] as { version: number; nodes: { label: string; params: { layerCode: string } }[] };
    expect(sent.version).toBe(1);
    expect(sent.nodes[0].label).toBe('Client draft layer');
    expect(sent.nodes[0].params.layerCode).toBe('');
  });
});

describe('StructuringStudio workbench chrome', () => {
  it('keeps the canvas in front of a quiet inspector and rings a selected node in navy', async () => {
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

    const root = await screen.findByTestId('structuring-studio');
    expect(root.className).toContain('wb-scope');
    expect(root.className).toContain('studio-work');

    const save = screen.getByRole('button', { name: 'Save & Re-Price DAG' });
    expect(save.className).toBe('btn');
    save.focus();
    expect(document.activeElement).toBe(save);

    const canvas = document.querySelector('.studio-canvas');
    expect(canvas).toBeTruthy();
    fireEvent.click(within(canvas as HTMLElement).getByText('Annual Agg XL'));
    const inspector = screen.getByTestId('node-inspector');
    expect(inspector.className).toContain('studio-panel');
    expect(root.contains(canvas)).toBe(true);
    expect(document.querySelector('.studio-layout')).toBeTruthy();

    const painted = canvas?.innerHTML ?? '';
    expect(painted).not.toContain('232, 168, 74');
    expect(painted).toContain('--wb-navy');
  });

  it('starts review statistics collapsed and brings the table back', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <StructuringStudio selectedProg={programme} onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    const toggle = await screen.findByRole('button', { name: /Review Statistics/ });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByTestId('node-stat-row')).toBeNull();
    expect(screen.queryByLabelText('Node types in the review table')).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    await waitFor(() => expect(screen.getAllByTestId('node-stat-row').length).toBeGreaterThan(0));
    expect(screen.getByLabelText('Node types in the review table')).toBeTruthy();

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByTestId('node-stat-row')).toBeNull();
  });

  it('locks a BOUND programme by default and unlocks only after explicit confirmation', async () => {
    const boundProg = { ...programme, status: 'BOUND' } as ProgrammeDeal;
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <StructuringStudio selectedProg={boundProg} onSelectProgramme={() => {}} />
      </QueryClientProvider>,
    );

    const banner = await screen.findByTestId('bound-deal-guard-banner');
    expect(banner.textContent).toContain('Bound programme (Locked)');
    const save = screen.getByRole('button', { name: 'Save & Re-Price DAG' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);

    fireEvent.click(screen.getByTestId('unlock-bound-deal-btn'));
    fireEvent.click(screen.getByTestId('confirm-unlock-bound-deal'));

    expect(save.disabled).toBe(false);
    expect(screen.getByTestId('bound-deal-guard-banner').textContent).toContain('unlocked for editing');
  });
});
