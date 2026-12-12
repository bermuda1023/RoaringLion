export type LayerColumnId =
  | 'layerCode'
  | 'label'
  | 'type'
  | 'xs'
  | 'price'
  | 'lines'
  | 'rarc'
  | 'lr'
  | 'el'
  | 'ours';

export interface LayerColumnDef {
  id: LayerColumnId;
  /** Full heading, also the accessible name for move and resize controls. */
  label: string;
  /** Stacked heading lines. Defaults to a single line of `label`. */
  labelLines?: readonly string[];
  title: string;
  defaultWidth: number;
  minWidth: number;
  maxWidth: number;
  numeric?: boolean;
}

export const LAYER_COLUMN_DEFS: readonly LayerColumnDef[] = [
  {
    id: 'layerCode',
    label: 'ID',
    title: 'Layer code (globally unique layer ID shown on hover / detail)',
    defaultWidth: 64,
    minWidth: 48,
    maxWidth: 96,
  },
  {
    id: 'label',
    label: 'Name',
    title: 'Layer name (truncated — hover for full name & terms)',
    defaultWidth: 136,
    minWidth: 84,
    maxWidth: 340,
  },
  {
    id: 'type',
    label: 'Type',
    title: 'Layer type',
    defaultWidth: 52,
    minWidth: 44,
    maxWidth: 96,
  },
  {
    id: 'xs',
    label: 'Limit xs attachment',
    labelLines: ['Limit xs', 'attachment'],
    title: 'Limit and attachment, $ millions at 100%',
    defaultWidth: 156,
    minWidth: 140,
    maxWidth: 240,
  },
  {
    id: 'price',
    label: 'Premium / ROL',
    labelLines: ['Premium', '/ ROL'],
    title: 'Deposit premium, $ millions at 100%, and rate on line',
    defaultWidth: 140,
    minWidth: 124,
    maxWidth: 220,
  },
  {
    id: 'lines',
    label: 'Written / Signed / Brokerage',
    labelLines: ['Written / Signed', '/ Brokerage'],
    title: 'Written line, signed line, and brokerage, percent',
    defaultWidth: 196,
    minWidth: 180,
    maxWidth: 280,
  },
  {
    id: 'rarc',
    label: 'Rate change',
    labelLines: ['Rate', 'change'],
    title: 'Risk-adjusted rate change for this layer, percent',
    defaultWidth: 68,
    minWidth: 48,
    maxWidth: 120,
    numeric: true,
  },
  {
    id: 'lr',
    label: 'Loss ratio',
    labelLines: ['Loss', 'ratio'],
    title: 'Modelled loss ratio: adjusted expected loss divided by deposit premium plus expected reinstatement premium',
    defaultWidth: 64,
    minWidth: 52,
    maxWidth: 120,
    numeric: true,
  },
  {
    id: 'el',
    label: 'EL / adequacy',
    labelLines: ['EL /', 'adequacy'],
    title: 'Adjusted expected loss, $ millions, and rate adequacy',
    defaultWidth: 72,
    minWidth: 64,
    maxWidth: 160,
    numeric: true,
  },
  {
    id: 'ours',
    label: 'Our share',
    labelLines: ['Our', 'share'],
    title: 'Our limit, our premium, and our premium after brokerage',
    defaultWidth: 64,
    minWidth: 56,
    maxWidth: 140,
  },
] as const;

export const LAYER_COLUMN_BY_ID: Record<LayerColumnId, LayerColumnDef> = Object.fromEntries(
  LAYER_COLUMN_DEFS.map((c) => [c.id, c]),
) as Record<LayerColumnId, LayerColumnDef>;

export const DEFAULT_LAYER_COLUMN_ORDER: LayerColumnId[] = LAYER_COLUMN_DEFS.map((c) => c.id);

export interface LayerColumnPrefs {
  order: LayerColumnId[];
  widths: Partial<Record<LayerColumnId, number>>;
}

import { clearPreference, fetchPreference, persistPreference } from '../api/preferences';

export const LAYER_COLUMNS_STORAGE_KEY = 'cms-layer-columns';

export function defaultLayerColumnPrefs(): LayerColumnPrefs {
  return { order: [...DEFAULT_LAYER_COLUMN_ORDER], widths: {} };
}

export function clampColumnWidth(id: LayerColumnId, width: number): number {
  const def = LAYER_COLUMN_BY_ID[id];
  if (!def || !Number.isFinite(width)) return def?.defaultWidth ?? 80;
  return Math.round(Math.min(def.maxWidth, Math.max(def.minWidth, width)));
}

export function sanitizeLayerColumnPrefs(raw: unknown): LayerColumnPrefs {
  const validSet = new Set<string>(DEFAULT_LAYER_COLUMN_ORDER);
  let order: LayerColumnId[] = [...DEFAULT_LAYER_COLUMN_ORDER];
  const widths: Partial<Record<LayerColumnId, number>> = {};

  if (raw && typeof raw === 'object') {
    const obj = raw as { order?: unknown; widths?: unknown };
    if (Array.isArray(obj.order)) {
      const seen = new Set<LayerColumnId>();
      const next: LayerColumnId[] = [];
      for (const item of obj.order) {
        if (typeof item === 'string' && validSet.has(item) && !seen.has(item as LayerColumnId)) {
          seen.add(item as LayerColumnId);
          next.push(item as LayerColumnId);
        }
      }
      for (const id of DEFAULT_LAYER_COLUMN_ORDER) {
        if (!seen.has(id)) next.push(id);
      }
      order = next;
    }
    if (obj.widths && typeof obj.widths === 'object') {
      for (const [k, v] of Object.entries(obj.widths as Record<string, unknown>)) {
        if (validSet.has(k) && typeof v === 'number' && Number.isFinite(v)) {
          widths[k as LayerColumnId] = clampColumnWidth(k as LayerColumnId, v);
        }
      }
    }
  }
  return { order, widths };
}

export function loadLayerColumnPrefs(): LayerColumnPrefs {
  return defaultLayerColumnPrefs();
}

export async function fetchLayerColumnPrefs(): Promise<LayerColumnPrefs> {
  const saved = await fetchPreference<unknown>(LAYER_COLUMNS_STORAGE_KEY);
  if (!saved) return defaultLayerColumnPrefs();
  return sanitizeLayerColumnPrefs(saved);
}

export function saveLayerColumnPrefs(prefs: LayerColumnPrefs): void {
  void persistPreference(LAYER_COLUMNS_STORAGE_KEY, prefs);
}

export function resetLayerColumnPrefs(): LayerColumnPrefs {
  void clearPreference(LAYER_COLUMNS_STORAGE_KEY);
  return defaultLayerColumnPrefs();
}

export function isDefaultLayerColumnPrefs(prefs: LayerColumnPrefs): boolean {
  if (Object.keys(prefs.widths).length > 0) return false;
  if (prefs.order.length !== DEFAULT_LAYER_COLUMN_ORDER.length) return false;
  return prefs.order.every((id, idx) => id === DEFAULT_LAYER_COLUMN_ORDER[idx]);
}

export function reorderColumns(order: LayerColumnId[], fromId: LayerColumnId, toId: LayerColumnId): LayerColumnId[] {
  if (fromId === toId) return order;
  const fromIdx = order.indexOf(fromId);
  const toIdx = order.indexOf(toId);
  if (fromIdx < 0 || toIdx < 0) return order;
  const next = [...order];
  const [moved] = next.splice(fromIdx, 1);
  next.splice(toIdx, 0, moved);
  return next;
}

export function moveColumn(order: LayerColumnId[], id: LayerColumnId, delta: -1 | 1): LayerColumnId[] {
  const idx = order.indexOf(id);
  const target = idx + delta;
  if (idx < 0 || target < 0 || target >= order.length) return order;
  const next = [...order];
  [next[idx], next[target]] = [next[target], next[idx]];
  return next;
}
