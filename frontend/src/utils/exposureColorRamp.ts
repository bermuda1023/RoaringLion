/**
 * Color ramp helpers ported from ExposureEclipse (frontend/src/components/Map/colorRamp.ts).
 * Sequential ramp for unsigned metrics (TIV); diverging around 0 for signed metrics (YoY change).
 */

export interface RampStop {
  value: number;
  color: string;
}

const SEQ_COLORS = ['#74a9cf', '#3b9ab2', '#2b8cbe', '#d4a353', '#c96f32'] as const;

const DIVERGING_COLORS = [
  '#b2182b',
  '#ef8a62',
  '#fddbc7',
  '#e2e8f0',
  '#d1e5f0',
  '#67a9cf',
  '#2166ac',
] as const;

export const NO_DATA_COLOR = '#64748b';

export function quantileStops(values: number[], colors: readonly string[] = SEQ_COLORS): RampStop[] {
  const finite = values.filter((v) => Number.isFinite(v));
  if (finite.length === 0) return [];
  const sorted = [...finite].sort((a, b) => a - b);
  const stops: RampStop[] = [];
  for (let i = 0; i < colors.length; i++) {
    const q = i / (colors.length - 1 || 1);
    const idx = Math.min(sorted.length - 1, Math.floor(q * (sorted.length - 1)));
    stops.push({ value: sorted[idx]!, color: colors[i]! });
  }
  for (let i = 1; i < stops.length; i++) {
    if (stops[i]!.value <= stops[i - 1]!.value) {
      stops[i]!.value = stops[i - 1]!.value + 1e-9;
    }
  }
  return stops;
}

export function divergingStops(values: number[]): RampStop[] {
  const abs = values.map(Math.abs).filter((v) => Number.isFinite(v));
  if (abs.length === 0) return [];
  const max = Math.max(...abs);
  if (max === 0) return [{ value: 0, color: DIVERGING_COLORS[3]! }];
  const bounds = [-max, -max / 2, -max / 4, 0, max / 4, max / 2, max];
  return bounds.map((value, i) => ({ value, color: DIVERGING_COLORS[i]! }));
}

export function colorForValue(value: number | null | undefined, stops: RampStop[]): string {
  if (value === null || value === undefined || !Number.isFinite(value) || stops.length === 0) {
    return NO_DATA_COLOR;
  }
  let chosen = stops[0]!.color;
  for (const stop of stops) {
    if (value >= stop.value) chosen = stop.color;
    else break;
  }
  return chosen;
}
