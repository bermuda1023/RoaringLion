import { describe, expect, it } from 'vitest';
import type { GraphSpec } from '../types/contracts';
import {
  filterChoices,
  offeredFilterChoices,
  selectionOutsideSource,
  type FilterRegionTaxonomy,
  type LossFileRef,
} from './filterOptions';

const STATE_GRAPH: GraphSpec = {
  graphId: 'g-state-tax',
  name: 'State Taxonomy Graph',
  version: 1,
  currency: 'USD',
  contentHash: 'h1',
  nodes: [
    {
      nodeId: 'src',
      nodeType: 'LOSS_SOURCE',
      label: 'State Source',
      position: { x: 0, y: 0 },
      params: { simSetId: 'sim-states' },
    },
    {
      nodeId: 'flt',
      nodeType: 'REGION_PERIL_FILTER',
      label: 'Gulf Filter',
      position: { x: 200, y: 0 },
      params: {},
    },
  ],
  edges: [{ edgeId: 'e1', source: 'src', target: 'flt', sign: 1, weight: 1 }],
};

const SIM_FILES: Record<string, LossFileRef[]> = {
  'sim-states': [
    { region: 'US-TX', peril: 'WS', regionPeril: 'US-TX-WS' },
    { region: 'US-LA', peril: 'WS', regionPeril: 'US-LA-WS' },
    { region: 'US-CA', peril: 'EQ', regionPeril: 'US-CA-EQ' },
  ],
};

const TAXONOMY_ACTIVE: FilterRegionTaxonomy = {
  active: true,
  regions: [
    { regionCode: 'US-GULF', label: 'US Gulf', country: 'US', areas: ['US-TX', 'US-LA', 'US-AL'] },
    { regionCode: 'US-NE', label: 'US Northeast', country: 'US', areas: ['US-NY', 'US-MA'] },
  ],
};

describe('filterChoices with Firm Region Mapping Taxonomy', () => {
  it('keeps raw state choices unchanged when taxonomy is omitted or inactive', () => {
    const base = filterChoices(STATE_GRAPH, 'flt', SIM_FILES, 'sim-states');
    expect(base.zones).toEqual(['US-CA', 'US-LA', 'US-TX']);
    expect(base.regionPerils).toEqual(['US-CA-EQ', 'US-LA-WS', 'US-TX-WS']);

    const inactive = filterChoices(STATE_GRAPH, 'flt', SIM_FILES, 'sim-states', {
      ...TAXONOMY_ACTIVE,
      active: false,
    });
    expect(inactive.zones).toEqual(['US-CA', 'US-LA', 'US-TX']);
    expect(selectionOutsideSource(inactive, { zones: ['US-GULF'], perils: ['WS'], regionPerils: [] })).toContain(
      'US-GULF',
    );
  });

  it('offers mapped firm region chips only for perils actually present on member areas', () => {
    const choices = filterChoices(STATE_GRAPH, 'flt', SIM_FILES, 'sim-states', TAXONOMY_ACTIVE);
    // US-GULF has member states US-TX and US-LA on WS, whereas US-NE has no member states on source
    expect(choices.zones).toEqual(['US-CA', 'US-GULF', 'US-LA', 'US-TX']);
    expect(choices.regionPerils).toEqual(['US-CA-EQ', 'US-GULF-WS', 'US-LA-WS', 'US-TX-WS']);
    expect(choices.regionPerils).not.toContain('US-GULF-EQ');

    // Selecting US-GULF + WS produces zero false "outside source" warnings
    expect(selectionOutsideSource(choices, { zones: ['US-GULF'], perils: ['WS'], regionPerils: [] })).toEqual([]);

    // Selecting EQ filters offered zones so US-GULF is not offered for EQ
    const eqOffered = offeredFilterChoices(choices, { zones: [], perils: ['EQ'], regionPerils: [] });
    expect(eqOffered.zones).toEqual(['US-CA']);
  });
});
