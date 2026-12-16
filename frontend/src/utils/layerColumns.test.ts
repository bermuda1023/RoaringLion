// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_LAYER_COLUMN_ORDER,
  LAYER_COLUMNS_STORAGE_KEY,
  clampColumnWidth,
  fetchLayerColumnPrefs,
  isDefaultLayerColumnPrefs,
  loadLayerColumnPrefs,
  moveColumn,
  reorderColumns,
  resetLayerColumnPrefs,
  sanitizeLayerColumnPrefs,
  saveLayerColumnPrefs,
  shareLayoutForWidth,
  shownLayerColumns,
} from './layerColumns';
import { unlinkedLayersForBind } from './pricingBind';
import type { GraphSpec } from '../types/contracts';

describe('layerColumns preferences', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('persists reordered and resized columns to the backend database and resets cleanly without browser storage', async () => {
    const db = new Map<string, unknown>();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        const key = decodeURIComponent(url.split('/api/preferences/')[1] ?? '');
        if (method === 'PUT') {
          const parsed = JSON.parse(String(init?.body ?? '{}')) as { value: unknown };
          db.set(key, parsed.value);
          return new Response(JSON.stringify({ prefKey: key, value: parsed.value }), { status: 200 });
        }
        if (method === 'DELETE') {
          db.delete(key);
          return new Response(JSON.stringify({ deleted: true, prefKey: key }), { status: 200 });
        }
        return new Response(JSON.stringify({ prefKey: key, value: db.get(key) ?? null }), { status: 200 });
      }),
    );

    const initial = loadLayerColumnPrefs();
    expect(initial.order).toEqual(DEFAULT_LAYER_COLUMN_ORDER);
    expect(isDefaultLayerColumnPrefs(initial)).toBe(true);

    const reordered = reorderColumns(initial.order, 'lr', 'label');
    expect(reordered.indexOf('lr')).toBe(1);
    const shifted = moveColumn(reordered, 'lr', -1);
    expect(shifted[0]).toBe('lr');

    const clamped = clampColumnWidth('label', 999);
    expect(clamped).toBe(340);
    expect(clampColumnWidth('label', 10)).toBe(84);

    saveLayerColumnPrefs({ order: shifted, widths: { label: 160 } });
    await Promise.resolve();
    expect(window.localStorage.getItem(LAYER_COLUMNS_STORAGE_KEY)).toBeNull();
    expect(db.has(LAYER_COLUMNS_STORAGE_KEY)).toBe(true);

    const loaded = await fetchLayerColumnPrefs();
    expect(loaded.order).toEqual(shifted);
    expect(loaded.widths.label).toBe(160);
    expect(isDefaultLayerColumnPrefs(loaded)).toBe(false);

    const reset = resetLayerColumnPrefs();
    await Promise.resolve();
    expect(reset.order).toEqual(DEFAULT_LAYER_COLUMN_ORDER);
    expect(reset.widths).toEqual({});
    expect(isDefaultLayerColumnPrefs(reset)).toBe(true);
    expect(db.has(LAYER_COLUMNS_STORAGE_KEY)).toBe(false);
  });

  it('turns a saved Our share column into Our Limit, Our Gross, and Our Net', () => {
    const saved = sanitizeLayerColumnPrefs({
      order: ['label', 'ours', 'layerCode'],
      widths: { ours: 80, label: 160 },
    });
    expect(saved.order.slice(0, 4)).toEqual(['label', 'ourLimit', 'ourGross', 'ourNet']);
    expect(saved.order).toContain('layerCode');
    expect('ours' in saved.widths).toBe(false);
    expect(saved.widths.label).toBe(160);
  });

  it('uses three share columns only when the table is wide enough', () => {
    expect(shareLayoutForWidth(999)).toBe('stack');
    expect(shareLayoutForWidth(1000)).toBe('columns');
    const wide = shownLayerColumns(['label', 'ourLimit', 'ourGross', 'ourNet'], 'columns');
    expect(wide.map((col) => col.kind === 'column' ? col.id : 'stack')).toEqual(['label', 'ourLimit', 'ourGross', 'ourNet']);
    const narrow = shownLayerColumns(['label', 'ourLimit', 'type', 'ourGross', 'ourNet'], 'stack');
    expect(narrow).toEqual([
      { kind: 'column', id: 'label' },
      { kind: 'shareStack' },
      { kind: 'column', id: 'type' },
    ]);
  });
});

describe('unlinkedLayersForBind', () => {
  it('flags layers missing a connected Pricing Output node and clears once linked', () => {
    const unlinkedGraph: GraphSpec = {
      graphId: 'g-1',
      name: 'G1',
      version: 1,
      currency: 'USD',
      nodes: [
        { nodeId: 'lyr-p1-1', nodeType: 'OCC_XL', label: '1st Cat XL', params: { layerCode: 'L1' }, position: { x: 0, y: 0 } },
      ],
      edges: [],
      contentHash: '',
    };
    expect(unlinkedLayersForBind('p1', unlinkedGraph)).toHaveLength(1);

    const linkedGraph: GraphSpec = {
      ...unlinkedGraph,
      nodes: [
        ...unlinkedGraph.nodes,
        {
          nodeId: 'px-lyr-p1-1',
          nodeType: 'PRICING_OUTPUT',
          label: 'Pricing · 1st Cat XL',
          params: { contractId: 'p1', layerNodeId: 'lyr-p1-1', layerId: 'lyr-p1-1' },
          position: { x: 300, y: 0 },
        },
      ],
      edges: [{ edgeId: 'e1', source: 'lyr-p1-1', target: 'px-lyr-p1-1', sign: 1, weight: 1 }],
    };
    expect(unlinkedLayersForBind('p1', linkedGraph)).toHaveLength(0);
  });
});
