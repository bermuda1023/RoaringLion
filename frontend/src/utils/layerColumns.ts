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
  | 'ourLimit'
  | 'ourGross'
  | 'ourNet';

export interface LayerColumnDef {
  id: LayerColumnId;
  /** Full heading, also the accessible name for move and resize controls. */
  label: string;
  title: string;
  defaultWidth: number;
  minWidth: number;
  maxWidth: number;
  numeric?: boolean;
}

/** The three share figures. A saved `ours` column expands into these, in this order. */
export const SHARE_COLUMN_IDS: readonly LayerColumnId[] = ['ourLimit', 'ourGross', 'ourNet'];

/**
 * Container width at which Our Limit, Our Gross, and Our Net fit as their own
 * columns with single-line headings. Narrower tables use one labeled stack.
 * Measured against the layer table, not the browser window: the sidebar and
 * the dossier padding sit between the viewport and this table.
 */
export const SHARE_COLUMNS_MIN_WIDTH = 1000;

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
    defaultWidth: 148,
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
    title: 'Limit and attachment, millions at 100%',
    defaultWidth: 168,
    minWidth: 120,
    maxWidth: 260,
  },
  {
    id: 'price',
    label: 'Premium / ROL',
    title: 'Deposit premium, millions at 100%, and rate on line',
    defaultWidth: 128,
    minWidth: 96,
    maxWidth: 220,
  },
  {
    id: 'lines',
    label: 'Written / Signed / Brokerage',
    title: 'Written line, estimated signed line, signed line, and brokerage, percent',
    defaultWidth: 220,
    minWidth: 168,
    maxWidth: 320,
  },
  {
    id: 'rarc',
    label: 'Rate change',
    title: 'Risk-adjusted rate change for this layer, percent',
    defaultWidth: 92,
    minWidth: 72,
    maxWidth: 140,
    numeric: true,
  },
  {
    id: 'lr',
    label: 'Loss ratio',
    title: 'Modelled loss ratio: adjusted expected loss divided by deposit premium plus expected reinstatement premium',
    defaultWidth: 84,
    minWidth: 64,
    maxWidth: 140,
    numeric: true,
  },
  {
    id: 'el',
    label: 'EL / adequacy',
    title: 'Adjusted expected loss, millions, and rate adequacy',
    defaultWidth: 104,
    minWidth: 80,
    maxWidth: 180,
    numeric: true,
  },
  {
    id: 'ourLimit',
    label: 'Our Limit',
    title: 'Our limit: 100% limit times our line (signed, else estimated, else written; signed only once bound)',
    defaultWidth: 88,
    minWidth: 72,
    maxWidth: 160,
    numeric: true,
  },
  {
    id: 'ourGross',
    label: 'Our Gross',
    title: 'Our gross premium: 100% deposit premium times our line (signed, else estimated, else written; signed only once bound)',
    defaultWidth: 92,
    minWidth: 76,
    maxWidth: 160,
    numeric: true,
  },
  {
    id: 'ourNet',
    label: 'Our Net',
    title: 'Our premium after brokerage',
    defaultWidth: 84,
    minWidth: 68,
    maxWidth: 160,
    numeric: true,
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
        if (typeof item !== 'string') continue;
        const expanded: LayerColumnId[] =
          item === 'ours' ? [...SHARE_COLUMN_IDS] : validSet.has(item) ? [item as LayerColumnId] : [];
        for (const id of expanded) {
          if (!seen.has(id)) {
            seen.add(id);
            next.push(id);
          }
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

export type ShareLayout = 'columns' | 'stack';

export function shareLayoutForWidth(width: number): ShareLayout {
  return width >= SHARE_COLUMNS_MIN_WIDTH ? 'columns' : 'stack';
}

export type ShownLayerColumn =
  | { kind: 'column'; id: LayerColumnId }
  | { kind: 'shareStack' };

const SHARE_COLUMN_SET = new Set<string>(SHARE_COLUMN_IDS);

export function shownLayerColumns(order: LayerColumnId[], layout: ShareLayout): ShownLayerColumn[] {
  if (layout === 'columns') return order.map((id) => ({ kind: 'column', id }));
  const out: ShownLayerColumn[] = [];
  let placed = false;
  for (const id of order) {
    if (SHARE_COLUMN_SET.has(id)) {
      if (!placed) {
        out.push({ kind: 'shareStack' });
        placed = true;
      }
    } else {
      out.push({ kind: 'column', id });
    }
  }
  if (!placed) out.push({ kind: 'shareStack' });
  return out;
}

/** Keep the three share columns together and slide that block by one slot. */
export function moveShareBlock(order: LayerColumnId[], delta: -1 | 1): LayerColumnId[] {
  const shareCols = order.filter((id) => SHARE_COLUMN_SET.has(id));
  if (shareCols.length === 0) return order;
  const rest = order.filter((id) => !SHARE_COLUMN_SET.has(id));
  const firstIdx = order.findIndex((id) => SHARE_COLUMN_SET.has(id));
  const current = order.slice(0, firstIdx).filter((id) => !SHARE_COLUMN_SET.has(id)).length;
  const insertAt = Math.min(rest.length, Math.max(0, current + delta));
  const next = [...rest];
  next.splice(insertAt, 0, ...shareCols);
  return next;
}

/** Drop the share block in front of `beforeId`, or at the end when `beforeId` is null. */
export function placeShareBlock(order: LayerColumnId[], beforeId: LayerColumnId | null): LayerColumnId[] {
  const shareCols = order.filter((id) => SHARE_COLUMN_SET.has(id));
  const rest = order.filter((id) => !SHARE_COLUMN_SET.has(id));
  const insertAt = beforeId == null ? rest.length : Math.max(0, rest.indexOf(beforeId));
  const at = beforeId != null && rest.indexOf(beforeId) < 0 ? rest.length : insertAt;
  const next = [...rest];
  next.splice(at, 0, ...shareCols);
  return next;
}

export const SHARE_STACK_WIDTH = 120;

export function moveColumn(order: LayerColumnId[], id: LayerColumnId, delta: -1 | 1): LayerColumnId[] {
  const idx = order.indexOf(id);
  const target = idx + delta;
  if (idx < 0 || target < 0 || target >= order.length) return order;
  const next = [...order];
  [next[idx], next[target]] = [next[target], next[idx]];
  return next;
}
