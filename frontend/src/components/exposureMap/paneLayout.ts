/** Database-backed sizes for the Exposure & Map left, center, and right panes. */
import { fetchPreference, persistPreference } from '../../api/preferences';

export const PANE_WIDTH_KEY = 'exposure-pane-widths';

export const LEFT_PANE = { min: 220, max: 560, fallback: 300 };
export const RIGHT_PANE = { min: 260, max: 640, fallback: 320 };
export const CENTER_MIN = 280;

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
