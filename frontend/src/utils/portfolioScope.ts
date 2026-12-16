import type { PortfolioSnapshotProgramme } from '../types/contracts';

export type BookSource = 'CURRENT' | 'PLANNED';

export interface PortfolioScopeState {
  bookSource: BookSource;
  plannedPortfolioId: string | null;
  asOfDate: string;
  includeProgrammeIds: string[];
  excludeProgrammeIds: string[];
  includeLayerIds: string[];
  excludeLayerIds: string[];
}

const SCOPE_KEYS = [
  'bookSource',
  'plannedPortfolioId',
  'includeProgrammeIds',
  'excludeProgrammeIds',
  'includeLayerIds',
  'excludeLayerIds',
] as const;

export function layerKey(programmeId: string, nodeId: string): string {
  return `${programmeId}|${nodeId}`;
}

function idList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of value) {
    const text = String(item ?? '').trim();
    if (text && !seen.has(text)) {
      seen.add(text);
      out.push(text);
    }
  }
  return out.sort();
}

export function readScope(params: Record<string, unknown>, asOfFallback = ''): PortfolioScopeState {
  const book = String(params.bookSource ?? 'CURRENT').trim().toUpperCase();
  const bookSource: BookSource = book === 'PLANNED' ? 'PLANNED' : 'CURRENT';
  const planId = String(params.plannedPortfolioId ?? '').trim() || null;
  const asOf = String(params.asOfDate ?? asOfFallback ?? '').trim();
  return {
    bookSource,
    plannedPortfolioId: bookSource === 'PLANNED' ? planId : null,
    asOfDate: asOf,
    includeProgrammeIds: idList(params.includeProgrammeIds),
    excludeProgrammeIds: idList(params.excludeProgrammeIds),
    includeLayerIds: idList(params.includeLayerIds),
    excludeLayerIds: idList(params.excludeLayerIds),
  };
}

export function scopeParams(current: Record<string, unknown>, scope: PortfolioScopeState): Record<string, unknown> {
  const next: Record<string, unknown> = { ...current, sourceKind: 'UNL_PORTFOLIO_SNAPSHOT' };
  next.bookSource = scope.bookSource;
  next.plannedPortfolioId = scope.bookSource === 'PLANNED' ? scope.plannedPortfolioId ?? '' : '';
  next.asOfDate = scope.asOfDate;
  next.includeProgrammeIds = [...scope.includeProgrammeIds];
  next.excludeProgrammeIds = [...scope.excludeProgrammeIds];
  next.includeLayerIds = [...scope.includeLayerIds];
  next.excludeLayerIds = [...scope.excludeLayerIds];
  return next;
}

export function hiddenScopeParam(key: string): boolean {
  return (SCOPE_KEYS as readonly string[]).includes(key);
}

export function layerOn(
  programmeId: string,
  nodeId: string,
  scope: PortfolioScopeState,
  defaultOn: boolean,
): boolean {
  const key = layerKey(programmeId, nodeId);
  if (scope.includeLayerIds.includes(key)) return true;
  if (scope.excludeLayerIds.includes(key)) return false;
  if (scope.includeProgrammeIds.includes(programmeId)) return true;
  if (scope.excludeProgrammeIds.includes(programmeId)) return false;
  return defaultOn;
}

export function includedLayerIds(programme: PortfolioSnapshotProgramme, scope: PortfolioScopeState): string[] {
  if (programme.layers.length === 0) {
    return layerOn(programme.programmeId, '', scope, programme.defaultIncluded) ? [''] : [];
  }
  return programme.layers
    .filter((layer) => layerOn(programme.programmeId, layer.nodeId, scope, programme.defaultIncluded))
    .map((layer) => layer.nodeId);
}

export function programmeDiffers(programme: PortfolioSnapshotProgramme, scope: PortfolioScopeState): boolean {
  if (programme.layers.length === 0) {
    const on = layerOn(programme.programmeId, '', scope, programme.defaultIncluded);
    return on !== programme.defaultIncluded;
  }
  return programme.layers.some(
    (layer) => layerOn(programme.programmeId, layer.nodeId, scope, programme.defaultIncluded) !== programme.defaultIncluded,
  );
}

export interface ScopeSummary {
  includedProgrammes: number;
  includedLayers: number;
  layerTotal: number;
  overrides: number;
  perils: string[];
}

export function summarizeScope(programmes: PortfolioSnapshotProgramme[], scope: PortfolioScopeState): ScopeSummary {
  let includedProgrammes = 0;
  let includedLayers = 0;
  let layerTotal = 0;
  let overrides = 0;
  const perils: string[] = [];
  for (const programme of programmes) {
    const on = includedLayerIds(programme, scope);
    layerTotal += programme.layers.length;
    if (on.length > 0) {
      includedProgrammes += 1;
      includedLayers += programme.layers.length === 0 ? 1 : on.length;
      for (const peril of programme.regionPerils) {
        if (peril && !perils.includes(peril)) perils.push(peril);
      }
    }
    if (programmeDiffers(programme, scope)) overrides += 1;
  }
  return { includedProgrammes, includedLayers, layerTotal, overrides, perils };
}

/** Turn an explicit on/off choice for every candidate into programme and layer override lists. */
export function normalizeSelection(
  programmes: PortfolioSnapshotProgramme[],
  chosen: Map<string, Set<string>>,
  base: Pick<PortfolioScopeState, 'bookSource' | 'plannedPortfolioId' | 'asOfDate'>,
): PortfolioScopeState {
  const includeProgrammeIds: string[] = [];
  const excludeProgrammeIds: string[] = [];
  const includeLayerIds: string[] = [];
  const excludeLayerIds: string[] = [];
  for (const programme of programmes) {
    const picked = chosen.get(programme.programmeId) ?? new Set<string>();
    const ids = programme.layers.map((layer) => layer.nodeId);
    if (ids.length === 0) {
      const on = picked.has('');
      if (on && !programme.defaultIncluded) includeProgrammeIds.push(programme.programmeId);
      if (!on && programme.defaultIncluded) excludeProgrammeIds.push(programme.programmeId);
      continue;
    }
    const onCount = ids.filter((id) => picked.has(id)).length;
    if (onCount === ids.length) {
      if (!programme.defaultIncluded) includeProgrammeIds.push(programme.programmeId);
      continue;
    }
    if (onCount === 0) {
      if (programme.defaultIncluded) excludeProgrammeIds.push(programme.programmeId);
      continue;
    }
    for (const id of ids) {
      const on = picked.has(id);
      if (on === programme.defaultIncluded) continue;
      (on ? includeLayerIds : excludeLayerIds).push(layerKey(programme.programmeId, id));
    }
  }
  return {
    ...base,
    includeProgrammeIds: includeProgrammeIds.sort(),
    excludeProgrammeIds: excludeProgrammeIds.sort(),
    includeLayerIds: includeLayerIds.sort(),
    excludeLayerIds: excludeLayerIds.sort(),
  };
}

export function selectionFromScope(
  programmes: PortfolioSnapshotProgramme[],
  scope: PortfolioScopeState,
): Map<string, Set<string>> {
  const chosen = new Map<string, Set<string>>();
  for (const programme of programmes) {
    chosen.set(programme.programmeId, new Set(includedLayerIds(programme, scope)));
  }
  return chosen;
}
