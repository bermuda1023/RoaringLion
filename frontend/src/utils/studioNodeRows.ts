import { LAYER_NODE_TYPES } from './nodeLabels';

/** Which rows the structuring review table shows. Layers are the programme being priced. */
export type StudioNodeScope = 'layers' | 'sources-filters-outputs' | 'all';

export function isStudioLayerType(nodeType: string): boolean {
  return LAYER_NODE_TYPES.includes(nodeType);
}

export function filterStudioRows<T extends { u: { nodeType: string } }>(
  rows: readonly T[],
  scope: StudioNodeScope,
): T[] {
  if (scope === 'all') return [...rows];
  if (scope === 'layers') return rows.filter((row) => isStudioLayerType(row.u.nodeType));
  return rows.filter((row) => !isStudioLayerType(row.u.nodeType));
}
