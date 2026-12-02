// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest';
import {
  DEFAULT_LAYER_COLUMN_ORDER,
  LAYER_COLUMNS_STORAGE_KEY,
  clampColumnWidth,
  isDefaultLayerColumnPrefs,
  loadLayerColumnPrefs,
  moveColumn,
  reorderColumns,
  resetLayerColumnPrefs,
  saveLayerColumnPrefs,
} from './layerColumns';
import { unlinkedLayersForBind } from './pricingBind';
import type { GraphSpec } from '../types/contracts';

describe('layerColumns preferences', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('persists reordered and resized columns and resets cleanly', () => {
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
    expect(window.localStorage.getItem(LAYER_COLUMNS_STORAGE_KEY)).toBeTruthy();

    const loaded = loadLayerColumnPrefs();
    expect(loaded.order).toEqual(shifted);
    expect(loaded.widths.label).toBe(160);
    expect(isDefaultLayerColumnPrefs(loaded)).toBe(false);

    const reset = resetLayerColumnPrefs();
    expect(reset.order).toEqual(DEFAULT_LAYER_COLUMN_ORDER);
    expect(reset.widths).toEqual({});
    expect(isDefaultLayerColumnPrefs(reset)).toBe(true);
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
