/** Database-backed sizes for the Exposure & Map left, center, and right panes, and the bottom drawer. */
import { fetchPreference, persistPreference } from '../../api/preferences';

export const PANE_WIDTH_KEY = 'exposure-pane-widths';
export const DRAWER_HEIGHT_KEY = 'exposure-drawer-height';

export const LEFT_PANE = { min: 220, max: 560, fallback: 300 };
export const RIGHT_PANE = { min: 260, max: 640, fallback: 320 };
export const CENTER_MIN = 280;
/** Open height of the bottom workbench. maxRatio is of the center column. */
export const DRAWER_HEIGHT = { min: 150, maxRatio: 0.78, fallback: 320, absoluteMax: 4000 };
/** Matches `.ee-map-stage { min-height }`. The drawer cannot eat this strip. */
export const MAP_STAGE_MIN = 240;

export interface PaneWidths {
  left: number;
  right: number;
}

export function clampPane(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return Math.round(Math.min(max, Math.max(min, value)));
}

export function defaultPaneWidths(): PaneWidths {
  return { left: LEFT_PANE.fallback, right: RIGHT_PANE.fallback };
}

export function sanitizePaneWidths(raw: unknown): PaneWidths {
  if (!raw || typeof raw !== 'object') return defaultPaneWidths();
  const parsed = raw as Partial<PaneWidths>;
  return {
    left: clampPane(parsed.left ?? LEFT_PANE.fallback, LEFT_PANE.min, LEFT_PANE.max),
    right: clampPane(parsed.right ?? RIGHT_PANE.fallback, RIGHT_PANE.min, RIGHT_PANE.max),
  };
}

export function readPaneWidths(): PaneWidths {
  return defaultPaneWidths();
}

export async function fetchPaneWidths(): Promise<PaneWidths> {
  const saved = await fetchPreference<unknown>(PANE_WIDTH_KEY);
  return sanitizePaneWidths(saved);
}

export function writePaneWidths(widths: PaneWidths): void {
  void persistPreference(PANE_WIDTH_KEY, widths);
}

export function readDrawerHeight(): number {
  return DRAWER_HEIGHT.fallback;
}

export function sanitizeDrawerHeight(raw: unknown): number {
  const value = typeof raw === 'number' ? raw : DRAWER_HEIGHT.fallback;
  return clampPane(value, DRAWER_HEIGHT.min, DRAWER_HEIGHT.absoluteMax);
}

export async function fetchDrawerHeight(): Promise<number> {
  const saved = await fetchPreference<unknown>(DRAWER_HEIGHT_KEY);
  return sanitizeDrawerHeight(saved);
}

export function writeDrawerHeight(height: number): void {
  void persistPreference(DRAWER_HEIGHT_KEY, height);
}

/** Tallest drawer that stays under maxRatio and leaves the map its minimum strip. */
export function drawerHeightLimit(containerHeight: number, chromeHeight: number): number {
  if (!(containerHeight > 0)) return DRAWER_HEIGHT.absoluteMax;
  const room = containerHeight - Math.max(0, chromeHeight) - MAP_STAGE_MIN;
  const byRatio = Math.floor(containerHeight * DRAWER_HEIGHT.maxRatio);
  return Math.max(
    DRAWER_HEIGHT.min,
    Math.min(DRAWER_HEIGHT.absoluteMax, byRatio, Math.max(DRAWER_HEIGHT.min, room)),
  );
}

/** Keep a draggable pane inside its limits and leave the map a usable strip. */
export function nextPaneWidth(
  current: number,
  delta: number,
  bounds: { min: number; max: number },
  room: number,
): number {
  const cap = Math.max(bounds.min, Math.min(bounds.max, room));
  return clampPane(current + delta, bounds.min, cap);
}

/** Apply a vertical drag to the bottom panel and keep it inside `limit`. */
export function nextDrawerHeight(current: number, delta: number, limit: number): number {
  const cap = Math.max(DRAWER_HEIGHT.min, limit);
  return clampPane(current + delta, DRAWER_HEIGHT.min, cap);
}
