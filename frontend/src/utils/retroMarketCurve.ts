import { fetchJson } from '../api/client';

export interface RetroCurvePoint {
  lolPct: number;
  rolPct: number;
}

export interface RetroMarketCurves {
  aggregate: RetroCurvePoint[];
  occurrence: RetroCurvePoint[];
  outOfDate?: boolean;
}

/** The UNL book the Retro & Scenarios chart belongs to. */
export const RETRO_BOOK_ID = 'fund-main-j27';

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

export interface CurveLineDomain {
  lolMin: number;
  lolMax: number;
  rolMin: number;
  rolMax: number;
}

/** Neither axis shows a rate or loss on line above this. */
export const AXIS_CAP_PCT = 40;

export interface ChartRelationship {
  /** Natural ends of the relationship. The line runs from these minima to these maxima. */
  domain: CurveLineDomain;
  /** Visible axes. Capped at 40%, or the data's own min and max when those sit inside the cap. */
  axis: CurveLineDomain;
  line: RetroCurvePoint[];
}

/** Zoom an axis to the data when that range is inside the cap, otherwise stop at the cap. */
export function zoomedAxis(naturalMin: number, naturalMax: number, cap = AXIS_CAP_PCT): { min: number; max: number } {
  if (naturalMax <= cap) return { min: naturalMin, max: naturalMax };
  const min = Math.min(naturalMin, cap);
  if (min < cap) return { min, max: cap };
  // The whole curve is past the cap. Min and max would both be the cap and the axis would collapse.
  return { min: 0, max: cap };
}

export interface PlotRect {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

function inAxis(point: RetroCurvePoint, axis: CurveLineDomain, eps = 1e-6): boolean {
  return (
    point.lolPct >= axis.lolMin - eps &&
    point.lolPct <= axis.lolMax + eps &&
    point.rolPct >= axis.rolMin - eps &&
    point.rolPct <= axis.rolMax + eps
  );
}

/** Where the segment from an inside point to an outside point leaves the visible axis. */
function segmentExit(origin: RetroCurvePoint, target: RetroCurvePoint, axis: CurveLineDomain): RetroCurvePoint {
  const dLol = target.lolPct - origin.lolPct;
  const dRol = target.rolPct - origin.rolPct;
  const candidates = [0];
  if (Math.abs(dLol) > 1e-12) {
    candidates.push((axis.lolMin - origin.lolPct) / dLol, (axis.lolMax - origin.lolPct) / dLol);
  }
  if (Math.abs(dRol) > 1e-12) {
    candidates.push((axis.rolMin - origin.rolPct) / dRol, (axis.rolMax - origin.rolPct) / dRol);
  }
  let best = 0;
  for (const t of candidates) {
    if (t < -1e-9 || t > 1 + 1e-6) continue;
    const candidate = { lolPct: origin.lolPct + t * dLol, rolPct: origin.rolPct + t * dRol };
    if (!inAxis(candidate, axis)) continue;
    if (t >= best) best = t;
  }
  return { lolPct: origin.lolPct + best * dLol, rolPct: origin.rolPct + best * dRol };
}

/**
 * Pixel anchor for a drag handle. A point inside the axes stays on itself.
 * A point past the cap sits where its segment leaves the visible plot, so the
 * handle stays on the drawn line.
 */
export function handleAnchor(line: RetroCurvePoint[], index: number, axis: CurveLineDomain): RetroCurvePoint {
  const point = line[index] ?? { lolPct: axis.lolMin, rolPct: axis.rolMin };
  if (inAxis(point, axis)) return { lolPct: point.lolPct, rolPct: point.rolPct };
  const neighbors = [index - 1, index + 1].filter((i) => i >= 0 && i < line.length);
  for (const neighborIndex of neighbors) {
    const neighbor = line[neighborIndex];
    if (inAxis(neighbor, axis)) return segmentExit(neighbor, point, axis);
  }
  for (const neighborIndex of neighbors) {
    const exit = segmentExit(line[neighborIndex], point, axis);
    const neighbor = line[neighborIndex];
    if (exit.lolPct !== neighbor.lolPct || exit.rolPct !== neighbor.rolPct) return exit;
  }
  return {
    lolPct: Math.min(axis.lolMax, Math.max(axis.lolMin, point.lolPct)),
    rolPct: Math.min(axis.rolMax, Math.max(axis.rolMin, point.rolPct)),
  };
}

/** Keep a drag handle on the visible plot when its point sits past the axis cap. */
export function clampPixelToPlot(pixel: readonly [number, number], plot: PlotRect, inset = 0): [number, number] {
  const left = Math.min(plot.left, plot.right);
  const right = Math.max(plot.left, plot.right);
  const top = Math.min(plot.top, plot.bottom);
  const bottom = Math.max(plot.top, plot.bottom);
  const padX = Math.min(Math.max(0, inset), Math.max(0, right - left) / 2);
  const padY = Math.min(Math.max(0, inset), Math.max(0, bottom - top) / 2);
  return [
    Math.min(right - padX, Math.max(left + padX, pixel[0])),
    Math.min(bottom - padY, Math.max(top + padY, pixel[1])),
  ];
}

function isPoint(value: unknown): value is RetroCurvePoint {
  if (!value || typeof value !== 'object') return false;
  const point = value as RetroCurvePoint;
  return Number.isFinite(point.lolPct) && Number.isFinite(point.rolPct);
}

export function normalizeCurve(points: RetroCurvePoint[] | undefined, fallback: RetroCurvePoint[]): RetroCurvePoint[] {
  const clean = (points ?? []).filter(isPoint).slice(0, 6);
  const source = clean.length >= 2 ? clean : fallback;
  return [...source].sort((a, b) => a.lolPct - b.lolPct || a.rolPct - b.rolPct);
}

export function retroCurvesUrl(bookId = RETRO_BOOK_ID): string {
  return `/api/books/${encodeURIComponent(bookId)}/retro-market-curves`;
}

/** Load the chart saved on the book. Browser storage is not consulted. */
export async function fetchRetroCurves(bookId = RETRO_BOOK_ID): Promise<RetroMarketCurves> {
  const doc = await fetchJson<(Partial<RetroMarketCurves> & { outOfDate?: boolean }) | null>(retroCurvesUrl(bookId));
  const raw = doc && typeof doc === 'object' ? doc : {};
  return {
    aggregate: normalizeCurve(raw.aggregate, DEFAULT_RETRO_CURVES.aggregate),
    occurrence: normalizeCurve(raw.occurrence, DEFAULT_RETRO_CURVES.occurrence),
    outOfDate: raw.outOfDate === true,
  };
}

/** Save the chart on the book. This does not bind a programme or create a contract. */
export async function saveRetroCurves(curves: RetroMarketCurves, bookId = RETRO_BOOK_ID): Promise<RetroMarketCurves> {
  const body = {
    aggregate: normalizeCurve(curves.aggregate, DEFAULT_RETRO_CURVES.aggregate),
    occurrence: normalizeCurve(curves.occurrence, DEFAULT_RETRO_CURVES.occurrence),
  };
  const doc = await fetchJson<Partial<RetroMarketCurves> | null>(retroCurvesUrl(bookId), {
    method: 'PUT',
    body: JSON.stringify(body),
  });
  const raw = doc && typeof doc === 'object' ? doc : body;
  return {
    aggregate: normalizeCurve(raw.aggregate, body.aggregate),
    occurrence: normalizeCurve(raw.occurrence, body.occurrence),
  };
}

/**
 * Displayed line and the zoomed axes.
 *
 * The line runs from the natural minimum loss on line and rate on line to the
 * natural maximum, and every point sits on it. Each axis stops at 40%, or
 * tighter when that curve's own min and max are already inside 40%. Pricing
 * interpolation is unchanged; this is only what the chart draws.
 */
export function chartRelationship(points: RetroCurvePoint[]): ChartRelationship {
  const line = normalizeCurve(points, DEFAULT_RETRO_CURVES.occurrence);
  const lol = line.map((p) => p.lolPct);
  const rol = line.map((p) => p.rolPct);
  const domain = {
    lolMin: Math.min(...lol),
    lolMax: Math.max(...lol),
    rolMin: Math.min(...rol),
    rolMax: Math.max(...rol),
  };
  const lolAxis = zoomedAxis(domain.lolMin, domain.lolMax);
  const rolAxis = zoomedAxis(domain.rolMin, domain.rolMax);
  return {
    domain,
    axis: { lolMin: lolAxis.min, lolMax: lolAxis.max, rolMin: rolAxis.min, rolMax: rolAxis.max },
    line,
  };
}

/** Rate on line of the displayed relationship at a loss on line. Flat outside the ends. */
export function relationshipRol(line: RetroCurvePoint[], lolPct: number): number {
  const pts = chartRelationship(line).line;
  if (lolPct <= pts[0].lolPct) return pts[0].rolPct;
  const last = pts[pts.length - 1];
  if (lolPct >= last.lolPct) return last.rolPct;
  for (let i = 0; i < pts.length - 1; i += 1) {
    const a = pts[i];
    const b = pts[i + 1];
    if (a.lolPct <= lolPct && lolPct <= b.lolPct) {
      const span = b.lolPct - a.lolPct;
      if (span <= 1e-9) return b.rolPct;
      return a.rolPct + ((lolPct - a.lolPct) / span) * (b.rolPct - a.rolPct);
    }
  }
  return last.rolPct;
}

/** True when the point is a vertex or sits on a segment of the relationship line. */
export function pointLiesOnRelationship(line: RetroCurvePoint[], point: RetroCurvePoint, eps = 1e-6): boolean {
  const pts = chartRelationship(line).line;
  for (const vertex of pts) {
    if (Math.abs(vertex.lolPct - point.lolPct) <= eps && Math.abs(vertex.rolPct - point.rolPct) <= eps) return true;
  }
  return Math.abs(relationshipRol(pts, point.lolPct) - point.rolPct) <= eps && point.lolPct >= pts[0].lolPct - eps && point.lolPct <= pts[pts.length - 1].lolPct + eps;
}

/** Catastrophe XL axes stay put. They do not follow the knots. */
export const CATASTROPHE_XL_AXIS: CurveLineDomain = {
  lolMin: 2,
  lolMax: 20,
  rolMin: 5,
  rolMax: 40,
};

/** 2, 5, 8, 11, 14, 17, 20 */
export const CATASTROPHE_XL_X_INTERVAL = 3;
/** 5, 10, 15, 20, 25, 30, 35, 40 */
export const CATASTROPHE_XL_Y_INTERVAL = 5;
export const CATASTROPHE_XL_STEP = 0.1;

export interface InwardsRetroPoint {
  programmeId: string;
  programmeName: string;
  layerId: string;
  layerName: string;
  status: string;
  unadjustedLolPct: number;
  quotedRolPct: number;
}

/** One decimal, so a drag never stores a raw binary fraction. */
export function roundMarketPct(value: number, step = CATASTROPHE_XL_STEP): number {
  if (!Number.isFinite(value)) return value;
  const rounded = Math.round(value / step) * step;
  const places = step >= 1 ? 0 : Math.max(0, Math.round(-Math.log10(step)));
  return Number(rounded.toFixed(places));
}

export function formatMarketPct(value: number): string {
  if (!Number.isFinite(value)) return '';
  return `${roundMarketPct(value).toFixed(1)}%`;
}

function clampCatastrophePair(lolPct: number, rolPct: number): RetroCurvePoint {
  return {
    lolPct: roundMarketPct(Math.min(CATASTROPHE_XL_AXIS.lolMax, Math.max(CATASTROPHE_XL_AXIS.lolMin, lolPct))),
    rolPct: roundMarketPct(Math.min(CATASTROPHE_XL_AXIS.rolMax, Math.max(CATASTROPHE_XL_AXIS.rolMin, rolPct))),
  };
}

/** Keep a dragged Catastrophe XL knot inside the locked axes and on a 0.1% step. */
export function clampCatastropheKnot(
  points: RetroCurvePoint[],
  index: number,
  lolPct: number,
  rolPct: number,
): RetroCurvePoint[] {
  const next = points.map((point) => ({ ...point }));
  const gap = CATASTROPHE_XL_STEP;
  const left = index === 0 ? CATASTROPHE_XL_AXIS.lolMin : roundMarketPct(next[index - 1].lolPct + gap);
  const right = index === next.length - 1 ? CATASTROPHE_XL_AXIS.lolMax : roundMarketPct(next[index + 1].lolPct - gap);
  const lo = Math.min(left, right);
  const hi = Math.max(left, right);
  const boxed = clampCatastrophePair(Math.min(hi, Math.max(lo, lolPct)), rolPct);
  const lol = Math.min(hi, Math.max(lo, boxed.lolPct));
  next[index] = {
    lolPct: roundMarketPct(Math.min(CATASTROPHE_XL_AXIS.lolMax, Math.max(CATASTROPHE_XL_AXIS.lolMin, lol))),
    rolPct: boxed.rolPct,
  };
  return next;
}

function isotonicRol(points: RetroCurvePoint[]): RetroCurvePoint[] {
  const blocks: { lol: number[]; rol: number; weight: number }[] = points.map((point) => ({
    lol: [point.lolPct],
    rol: point.rolPct,
    weight: 1,
  }));
  let index = 0;
  while (index < blocks.length - 1) {
    if (blocks[index].rol <= blocks[index + 1].rol + 1e-9) {
      index += 1;
      continue;
    }
    const weight = blocks[index].weight + blocks[index + 1].weight;
    const rol = (blocks[index].rol * blocks[index].weight + blocks[index + 1].rol * blocks[index + 1].weight) / weight;
    blocks.splice(index, 2, {
      lol: [...blocks[index].lol, ...blocks[index + 1].lol],
      rol,
      weight,
    });
    if (index > 0) index -= 1;
  }
  const out: RetroCurvePoint[] = [];
  for (const block of blocks) {
    for (const lolPct of block.lol) out.push({ lolPct, rolPct: block.rol });
  }
  return out;
}

function separateKnots(knots: RetroCurvePoint[]): RetroCurvePoint[] {
  const next = knots.map((point) => clampCatastrophePair(point.lolPct, point.rolPct));
  if (next.length === 0) return next;
  if (next.length === 1) {
    const only = next[0];
    const shifted = only.lolPct <= CATASTROPHE_XL_AXIS.lolMax - CATASTROPHE_XL_STEP
      ? roundMarketPct(only.lolPct + CATASTROPHE_XL_STEP)
      : roundMarketPct(only.lolPct - CATASTROPHE_XL_STEP);
    const second = clampCatastrophePair(shifted, only.rolPct);
    return only.lolPct <= second.lolPct ? [only, second] : [second, only];
  }
  for (let i = 1; i < next.length; i += 1) {
    if (next[i].lolPct <= next[i - 1].lolPct) {
      next[i].lolPct = roundMarketPct(Math.min(CATASTROPHE_XL_AXIS.lolMax, next[i - 1].lolPct + CATASTROPHE_XL_STEP));
    }
    if (next[i].rolPct + 1e-9 < next[i - 1].rolPct) next[i].rolPct = next[i - 1].rolPct;
  }
  for (let i = next.length - 2; i >= 0; i -= 1) {
    if (next[i].lolPct >= next[i + 1].lolPct) {
      next[i].lolPct = roundMarketPct(Math.max(CATASTROPHE_XL_AXIS.lolMin, next[i + 1].lolPct - CATASTROPHE_XL_STEP));
    }
  }
  return next.filter((point, index, rows) => index === 0 || point.lolPct > rows[index - 1].lolPct + 1e-9);
}

/**
 * Monotonic piecewise fit of inwards retro points, clamped to the Catastrophe XL axes.
 * Fewer than two finite points returns an empty list. No sample points are added.
 */
export function fitCatastropheCurve(points: { lolPct: number; rolPct: number }[]): RetroCurvePoint[] {
  const raw = points
    .filter((point) => Number.isFinite(point.lolPct) && Number.isFinite(point.rolPct))
    .map((point) => ({ lolPct: point.lolPct, rolPct: point.rolPct }))
    .sort((a, b) => a.lolPct - b.lolPct || a.rolPct - b.rolPct);
  if (raw.length < 2) return [];
  const fitted = isotonicRol(raw);
  const knots: RetroCurvePoint[] = [];
  fitted.forEach((point, index) => {
    const previous = knots[knots.length - 1];
    const atEnd = index === 0 || index === fitted.length - 1;
    const rolChanged = !previous || Math.abs(previous.rolPct - point.rolPct) > 1e-6;
    if (atEnd || rolChanged) knots.push({ lolPct: point.lolPct, rolPct: point.rolPct });
  });
  let reduced = knots;
  if (reduced.length > 6) {
    const picked: RetroCurvePoint[] = [];
    for (let i = 0; i < 6; i += 1) {
      const at = Math.round((i * (reduced.length - 1)) / 5);
      picked.push(reduced[at]);
    }
    reduced = picked;
  }
  const separated = separateKnots(reduced);
  return separated.length >= 2 ? separated : separateKnots(reduced.slice(0, 1));
}

export function inwardsRetroPointsUrl(bookId = RETRO_BOOK_ID): string {
  return `/api/books/${encodeURIComponent(bookId)}/inwards-retro-points`;
}

function isInwardsRetroPoint(value: unknown): value is InwardsRetroPoint {
  if (!value || typeof value !== 'object') return false;
  const row = value as InwardsRetroPoint;
  return (
    typeof row.programmeId === 'string' &&
    typeof row.programmeName === 'string' &&
    typeof row.layerId === 'string' &&
    typeof row.layerName === 'string' &&
    typeof row.status === 'string' &&
    Number.isFinite(row.unadjustedLolPct) &&
    Number.isFinite(row.quotedRolPct)
  );
}

/** Stored inwards retro layers. An empty list is empty — nothing is invented. */
export async function fetchInwardsRetroPoints(bookId = RETRO_BOOK_ID): Promise<InwardsRetroPoint[]> {
  const doc = await fetchJson<unknown>(inwardsRetroPointsUrl(bookId));
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) return [];
  const points = (doc as { points?: unknown }).points;
  if (!Array.isArray(points)) return [];
  return points.filter(isInwardsRetroPoint);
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
  const right = index === next.length - 1 ? 200 : next[index + 1].lolPct - 0.5;
  next[index] = {
    lolPct: Math.min(right, Math.max(left, lolPct)),
    rolPct: Math.min(500, Math.max(0, rolPct)),
  };
  return next;
}
