import { describe, expect, it } from 'vitest';
import type { ProgrammeDeal } from '../types/contracts';
import { fuzzySearchProgrammes } from './programmeSearch';

function makeProg(
  programmeId: string,
  cedentName: string,
  programmeName: string,
  extras: Partial<ProgrammeDeal> = {},
): ProgrammeDeal {
  return {
    programmeId,
    cedentName,
    programmeName,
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
    simSetId: 'sim-1',
    upliftSet: { upliftSetId: 'u', name: 'u', version: 1, rules: [], contentHash: 'h' },
    graph: {
      graphId: `g-${programmeId}`,
      name: cedentName,
      version: 1,
      currency: 'USD',
      nodes: [],
      edges: [],
      contentHash: 'h',
    },
    writtenLine: 1,
    signedLine: 1,
    depositPremium: 1,
    limit: 10,
    rol: 0.1,
    collateralRequired: 10,
    regionPerils: ['US-FL-WS'],
    ...extras,
  };
}

const CATALOG: ProgrammeDeal[] = [
  makeProg('prog-farmers-us-27', 'Farmers Group', 'US Wind Occ + Agg Tower', {
    regionPerils: ['US-FL-WS', 'US-TX-WS'],
    renewalPeriod: 'J27',
  }),
  makeProg('prog-farmers-eq-26', 'Farmers Mutual', 'California Quake XL', {
    treatyYear: 2026,
    renewalPeriod: 'A26',
    regionPerils: ['US-CA-EQ'],
  }),
  makeProg('prog-pacific-eq-27', 'Pacific Rim Re', 'Kanto Earthquake Tower', {
    office: 'TYO',
    regionPerils: ['JP-EQ'],
  }),
  makeProg('prog-harbour-fl-27', 'Harbour Mutual', 'Florida Hurricane Layers', {
    broker: 'Aon',
    regionPerils: ['US-FL-WS'],
  }),
];

describe('fuzzySearchProgrammes', () => {
  it('returns nothing when the query is blank so no full list is dumped', () => {
    expect(fuzzySearchProgrammes(CATALOG, '')).toEqual([]);
    expect(fuzzySearchProgrammes(CATALOG, '   ')).toEqual([]);
  });

  it('matches fuzzy abbreviations, acronyms, perils, and multi-word queries', () => {
    // Dropped vowels / fuzzy subsequence
    expect(fuzzySearchProgrammes(CATALOG, 'frmrs').map((p) => p.programmeId)).toEqual([
      'prog-farmers-us-27',
      'prog-farmers-eq-26',
    ]);

    // Separator-free region peril
    expect(fuzzySearchProgrammes(CATALOG, 'caeq').map((p) => p.programmeId)).toEqual(['prog-farmers-eq-26']);

    // Multi-token narrowing across cedent + peril/year
    expect(fuzzySearchProgrammes(CATALOG, 'farmers wind').map((p) => p.programmeId)).toEqual([
      'prog-farmers-us-27',
    ]);
    expect(fuzzySearchProgrammes(CATALOG, 'farmers 2026').map((p) => p.programmeId)).toEqual([
      'prog-farmers-eq-26',
    ]);
  });

  it('narrows monotonically (never grows) as more characters are typed', () => {
    const sequences = ['f', 'fa', 'far', 'farm', 'farme', 'farmer', 'farmers', 'farmers w', 'farmers wi', 'farmers win'];
    let prevIds = new Set(CATALOG.map((p) => p.programmeId));

    for (const q of sequences) {
      const next = fuzzySearchProgrammes(CATALOG, q, 0);
      const nextIds = new Set(next.map((p) => p.programmeId));
      expect(nextIds.size).toBeLessThanOrEqual(prevIds.size);
      for (const id of nextIds) {
        expect(prevIds.has(id)).toBe(true);
      }
      prevIds = nextIds;
    }

    expect([...prevIds]).toEqual(['prog-farmers-us-27']);
  });
});
