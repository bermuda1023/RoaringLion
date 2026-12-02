export interface RetroCurvePoint {
  lolPct: number;
  rolPct: number;
}

export interface RetroMarketCurves {
  aggregate: RetroCurvePoint[];
  occurrence: RetroCurvePoint[];
}

export const RETRO_CURVE_STORAGE_KEY = 'roaringlion.retroMarketCurves';

export const DEFAULT_RETRO_CURVES: RetroMarketCurves = {
  aggregate: [
    { lolPct: 5, rolPct: 6 },
    { lolPct: 15, rolPct: 14 },
    { lolPct: 30, rolPct: 28 },
    { lolPct: 50, rolPct: 45 },
  ],
  occurrence: [
    { lolPct: 5, rolPct: 10 },
    { lolPct: 15, rolPct: 22 },
    { lolPct: 30, rolPct: 40 },
    { lolPct: 50, rolPct: 65 },
  ],
};

function isPoint(value: unknown): value is RetroCurvePoint {
  if (!value || typeof value !== 'object') return false;
  const point = value as RetroCurvePoint;
  return Number.isFinite(point.lolPct) && Number.isFinite(point.rolPct);
}

export function normalizeCurve(points: RetroCurvePoint[] | undefined, fallback: RetroCurvePoint[]): RetroCurvePoint[] {
  const clean = (points ?? []).filter(isPoint).slice(0, 6);
  const source = clean.length >= 2 ? clean : fallback;
  return [...source].sort((a, b) => a.lolPct - b.lolPct);
}

export function loadRetroCurves(): RetroMarketCurves {
  try {
    const raw = localStorage.getItem(RETRO_CURVE_STORAGE_KEY);
    if (!raw) return DEFAULT_RETRO_CURVES;
    const parsed = JSON.parse(raw) as Partial<RetroMarketCurves>;
    return {
      aggregate: normalizeCurve(parsed.aggregate, DEFAULT_RETRO_CURVES.aggregate),
      occurrence: normalizeCurve(parsed.occurrence, DEFAULT_RETRO_CURVES.occurrence),
    };
  } catch {
    return DEFAULT_RETRO_CURVES;
  }
}

export function saveRetroCurves(curves: RetroMarketCurves): void {
  localStorage.setItem(RETRO_CURVE_STORAGE_KEY, JSON.stringify(curves));
}

/** Keep a dragged point between its neighbours so the curve stays ordered. */
export function clampDraggedPoint(
  points: RetroCurvePoint[],
  index: number,
  lolPct: number,
  rolPct: number,
): RetroCurvePoint[] {
  const next = points.map((p) => ({ ...p }));
  const left = index === 0 ? 0 : next[index - 1].lolPct + 0.5;
  const right = index === next.length - 1 ? 80 : next[index + 1].lolPct - 0.5;
  next[index] = {
    lolPct: Math.min(right, Math.max(left, lolPct)),
    rolPct: Math.min(150, Math.max(0, rolPct)),
  };
  return next;
}
