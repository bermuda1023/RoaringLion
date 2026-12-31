// Zone/peril choices for a filter, taken from the loss files on the upstream loss source.
// Mirrors backend/app/services/loss_files.py.

import type { GraphNodeSpec, GraphSpec } from '../types/contracts';

export interface LossFileRef {
  fileId?: string;
  simSetId?: string;
  name?: string;
  region: string;
  peril: string;
  regionPeril?: string;
  vendor?: string | null;
}

export interface PerilChoice {
  code: string;
  label: string;
}

export interface FilterChoiceSet {
  zones: string[];
  perils: PerilChoice[];
  regionPerils: string[];
  sourceLabels: string[];
}

export interface FilterTaxonomyRegion {
  regionCode: string;
  label?: string;
  country?: string;
  areas: string[];
}

export interface FilterRegionTaxonomy {
  active?: boolean;
  regions?: FilterTaxonomyRegion[];
}

function normRegionToken(raw: string): string {
  return raw
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '');
}
const PERIL_LABEL: Record<string, string> = {
  WS: 'WS (Windstorm)',
  EQ: 'EQ (Earthquake)',
  CS: 'CS (Convective Storm)',
  WF: 'WF (Wildfire)',
  WT: 'WT (Winterstorm)',
  FL: 'FL (Flood)',
  FR: 'FR (Fire)',
  TR: 'TR (Terrorism)',
};

function asFiles(raw: unknown): LossFileRef[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (item): item is LossFileRef =>
      Boolean(item) &&
      typeof item === 'object' &&
      typeof (item as LossFileRef).region === 'string' &&
      typeof (item as LossFileRef).peril === 'string' &&
      Boolean((item as LossFileRef).region) &&
      Boolean((item as LossFileRef).peril),
  );
}

export function lossFilesForSource(
  params: Record<string, unknown>,
  simFiles: Record<string, LossFileRef[]>,
  programmeSimSetId: string,
): LossFileRef[] {
  const explicit = asFiles(params.lossFiles);
  if (explicit.length > 0) return explicit;
  if (Array.isArray(params.selectedJobIds)) {
    const rawSids = Array.isArray(params.selectedSimSetIds)
      ? params.selectedSimSetIds.map((s) => String(s ?? '').trim()).filter(Boolean)
      : [];
    const singleSid = typeof params.simSetId === 'string' && params.simSetId.trim() ? params.simSetId.trim() : '';
    const simIds = rawSids.length > 0 ? rawSids : singleSid ? [singleSid] : [];
    if (simIds.length === 0) return [];
    const merged: LossFileRef[] = [];
    const seen = new Set<string>();
    for (const sid of simIds) {
      for (const item of simFiles[sid] ?? []) {
        const key = item.regionPeril || `${item.region}-${item.peril}`;
        if (!seen.has(key)) {
          seen.add(key);
          merged.push(item);
        }
      }
    }
    return merged;
  }
  const simSetId = typeof params.simSetId === 'string' && params.simSetId.trim() ? params.simSetId.trim() : programmeSimSetId;
  return simFiles[simSetId] ?? [];
}

const SOURCE_NODE_TYPES = new Set(['LOSS_SOURCE', 'INDUSTRY_INDEX_SOURCE', 'PORTFOLIO_ROLLUP']);

export function programmeLossFiles(
  graph: GraphSpec,
  simFiles: Record<string, LossFileRef[]>,
  programmeSimSetId: string,
): LossFileRef[] {
  return graph.nodes
    .filter((node) => SOURCE_NODE_TYPES.has(node.nodeType))
    .flatMap((node) => lossFilesForSource(node.params, simFiles, programmeSimSetId));
}

function upstreamSources(graph: GraphSpec, startId: string): GraphNodeSpec[] {
  const incoming = new Map<string, string[]>();
  for (const edge of graph.edges) {
    const list = incoming.get(edge.target) ?? [];
    list.push(edge.source);
    incoming.set(edge.target, list);
  }
  const byId = new Map(graph.nodes.map((node) => [node.nodeId, node]));
  const seen = new Set<string>();
  const stack = [...(incoming.get(startId) ?? [])];
  const sources: GraphNodeSpec[] = [];
  while (stack.length > 0) {
    const nodeId = stack.pop() as string;
    if (seen.has(nodeId)) continue;
    seen.add(nodeId);
    const node = byId.get(nodeId);
    if (!node) continue;
    if (SOURCE_NODE_TYPES.has(node.nodeType)) {
      sources.push(node);
      continue;
    }
    stack.push(...(incoming.get(nodeId) ?? []));
  }
  return sources;
}

export function filterChoices(
  graph: GraphSpec,
  filterId: string,
  simFiles: Record<string, LossFileRef[]>,
  programmeSimSetId: string,
  taxonomy?: FilterRegionTaxonomy | null,
): FilterChoiceSet {
  const sources = upstreamSources(graph, filterId);
  const files = sources.flatMap((source) => lossFilesForSource(source.params, simFiles, programmeSimSetId));
  const zones = new Set<string>();
  const perils = new Set<string>();
  const regionPerils = new Set<string>();
  for (const file of files) {
    zones.add(file.region);
    perils.add(file.peril);
    regionPerils.add(file.regionPeril || `${file.region}-${file.peril}`);
  }
  if (taxonomy?.active && Array.isArray(taxonomy.regions)) {
    for (const reg of taxonomy.regions) {
      const rc = normRegionToken(reg.regionCode || '');
      if (!rc) continue;
      const country = normRegionToken(reg.country || '');
      const memberTokens = new Set<string>([rc]);
      const bareStateTokens = new Set<string>();
      for (const rawArea of reg.areas || []) {
        const ac = normRegionToken(rawArea);
        if (!ac) continue;
        memberTokens.add(ac);
        if (ac.includes('-')) {
          const [pfx, sfx] = ac.split('-', 2);
          if (pfx.length === 2 && sfx.length === 2 && /^[A-Z]{2}$/.test(sfx)) {
            bareStateTokens.add(sfx);
          }
        } else if (country && ac.length === 2 && /^[A-Z]{2}$/.test(ac)) {
          memberTokens.add(`${country}-${ac}`);
        }
      }
      for (const file of files) {
        const fileReg = normRegionToken(file.region);
        if (memberTokens.has(fileReg) || bareStateTokens.has(fileReg)) {
          zones.add(rc);
          regionPerils.add(`${rc}-${file.peril}`);
        }
      }
    }
  }
  return {
    zones: [...zones].sort(),
    perils: [...perils].sort().map((code) => ({ code, label: PERIL_LABEL[code] ?? code })),
    regionPerils: [...regionPerils].sort(),
    sourceLabels: sources.map((source) => source.label),
  };
}

export interface FilterSelection {
  zones: string[];
  perils: string[];
  regionPerils: string[];
  /** Set when Remove dropped every pair. Empty lists alone still mean unfiltered. */
  matchNone?: boolean;
}

function pairKey(region: string, peril: string): string {
  return `${region}-${peril}`;
}

/** A zone can be added only when every already selected peril pairs with it on the source. */
function canAddZone(zone: string, choices: FilterChoiceSet, selectedPerils: string[]): boolean {
  if (!choices.zones.includes(zone)) return false;
  if (selectedPerils.length === 0) return true;
  return selectedPerils.every((peril) => choices.regionPerils.includes(pairKey(zone, peril)));
}

/** A peril can be added only when every already selected zone pairs with it on the source. */
function canAddPeril(peril: string, choices: FilterChoiceSet, selectedZones: string[]): boolean {
  if (!choices.perils.some((item) => item.code === peril)) return false;
  if (selectedZones.length === 0) return true;
  return selectedZones.every((zone) => choices.regionPerils.includes(pairKey(zone, peril)));
}

/**
 * Chips a filter may show. Codes that are not on the loss source are omitted.
 * A zone and a peril that do not form a pair on the source cannot be selected together.
 * A code that is already selected stays visible so it can be turned off.
 */
export function offeredFilterChoices(choices: FilterChoiceSet, selected: FilterSelection): FilterChoiceSet {
  return {
    zones: choices.zones.filter((zone) => selected.zones.includes(zone) || canAddZone(zone, choices, selected.perils)),
    perils: choices.perils.filter(
      (peril) => selected.perils.includes(peril.code) || canAddPeril(peril.code, choices, selected.zones),
    ),
    regionPerils: choices.regionPerils.filter((pair) => choices.regionPerils.includes(pair)),
    sourceLabels: choices.sourceLabels,
  };
}

/** A selection with no zone, peril, or pair. Without matchNone this would pass every loss. */
function matchNothing(): FilterSelection {
  return { zones: [], perils: [], regionPerils: [], matchNone: true };
}

/**
 * Drop selections that are not on the loss source.
 * A zone and a peril selected together become the exact pairs that exist.
 * Leaving the zones selected with no perils would keep every peril in those zones.
 * If none of those pairs exist, the result matches nothing. It does not become unfiltered.
 */
export function filterSelectionAfterRemove(choices: FilterChoiceSet, selected: FilterSelection): FilterSelection {
  const pairSet = new Set(choices.regionPerils);
  const zones = selected.zones.filter((zone) => choices.zones.includes(zone));
  const perils = selected.perils.filter((peril) => choices.perils.some((item) => item.code === peril));
  const regionPerils = selected.regionPerils.filter((pair) => pairSet.has(pair));
  if (zones.length > 0 && perils.length > 0) {
    const kept = new Set(regionPerils);
    for (const zone of zones) {
      for (const peril of perils) {
        const pair = pairKey(zone, peril);
        if (pairSet.has(pair)) kept.add(pair);
      }
    }
    if (kept.size === 0) return matchNothing();
    return { zones: [], perils: [], regionPerils: [...kept].sort() };
  }
  if (zones.length === 0 && perils.length === 0 && regionPerils.length === 0) return matchNothing();
  return { zones, perils, regionPerils };
}

export function selectionOutsideSource(choices: FilterChoiceSet, selected: FilterSelection): string[] {
  const pairs = new Set(choices.regionPerils);
  const missing = [
    ...selected.zones.filter((zone) => !choices.zones.includes(zone)),
    ...selected.perils.filter((peril) => !choices.perils.some((item) => item.code === peril)),
    ...selected.regionPerils.filter((pair) => !pairs.has(pair)),
    ...selected.zones.flatMap((zone) =>
      selected.perils.filter((peril) => !pairs.has(pairKey(zone, peril))).map((peril) => pairKey(zone, peril)),
    ),
  ];
  return [...new Set(missing)];
}
