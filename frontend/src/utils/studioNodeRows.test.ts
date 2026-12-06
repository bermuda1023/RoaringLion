import { describe, expect, it } from 'vitest';
import { filterStudioRows, type StudioNodeScope } from './studioNodeRows';

const rows = [
  { u: { nodeType: 'LOSS_SOURCE', nodeId: 'src' } },
  { u: { nodeType: 'REGION_PERIL_FILTER', nodeId: 'flt' } },
  { u: { nodeType: 'OCC_XL', nodeId: 'l1' } },
  { u: { nodeType: 'AGG_XL', nodeId: 'l2' } },
  { u: { nodeType: 'PRICING_OUTPUT', nodeId: 'px' } },
  { u: { nodeType: 'YELT_OUTPUT', nodeId: 'y' } },
];

function ids(scope: StudioNodeScope): string[] {
  return filterStudioRows(rows, scope).map((row) => row.u.nodeId);
}

describe('filterStudioRows', () => {
  it('defaults the programme to real layers', () => {
    expect(ids('layers')).toEqual(['l1', 'l2']);
  });

  it('keeps sources, filters, and outputs behind the other choice', () => {
    expect(ids('sources-filters-outputs')).toEqual(['src', 'flt', 'px', 'y']);
  });

  it('can show every node', () => {
    expect(ids('all')).toEqual(['src', 'flt', 'l1', 'l2', 'px', 'y']);
  });
});
