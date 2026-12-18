/**
 * Client helpers for live wind-field difference overlays.
 * The map reads aligned cells from `/api/live/wind-diff-grid`; these helpers
 * keep mode wiring and a local interpolator for tests / inspect copy.
 */

import type { WindDiffKind, WindMapMode, WindModelGrid } from './weatherTypes';

export function windDiffKindForMode(mode: WindMapMode | null): WindDiffKind | null {
  if (mode === 'diff-gfs') return 'obs-gfs';
  if (mode === 'diff-ecmwf') return 'obs-ecmwf';
  if (mode === 'diff-ec-gfs') return 'ec-gfs';
  return null;
}

function coordKey(lat: number, lon: number): string {
  return `${lat.toFixed(3)},${lon.toFixed(3)}`;
}

export function modelWindLookup(grid: WindModelGrid): Map<string, number> {
  const lookup = new Map<string, number>();
  const speeds = grid.frames[0]?.windKt ?? [];
  grid.cells.forEach((cell, i) => {
    const kt = speeds[i];
    if (kt == null || !Number.isFinite(kt)) return;
    lookup.set(coordKey(cell.lat, cell.lon), kt);
  });
  return lookup;
}

export function sampleModelWind(grid: WindModelGrid, lat: number, lon: number, lookup = modelWindLookup(grid)): number | null {
  if (lookup.size === 0) return null;
  let south = Infinity;
  let west = Infinity;
  let north = -Infinity;
  let east = -Infinity;
  for (const key of lookup.keys()) {
    const [la, lo] = key.split(',').map(Number);
    south = Math.min(south, la);
    west = Math.min(west, lo);
    north = Math.max(north, la);
    east = Math.max(east, lo);
  }
  const step = grid.stepDeg > 0 ? grid.stepDeg : 0.25;
  const pad = step * 1.05;
  if (lat < south - pad || lat > north + pad || lon < west - pad || lon > east + pad) return null;

  const fy = (lat - south) / step;
  const fx = (lon - west) / step;
  const i0 = Math.floor(fy);
  const j0 = Math.floor(fx);
  const ty = fy - i0;
  const tx = fx - j0;
  const at = (ii: number, jj: number) => lookup.get(coordKey(south + ii * step, west + jj * step));
  const v00 = at(i0, j0);
  const v10 = at(i0 + 1, j0);
  const v01 = at(i0, j0 + 1);
  const v11 = at(i0 + 1, j0 + 1);
  if (v00 != null && v10 != null && v01 != null && v11 != null) {
    const a = v00 * (1 - tx) + v01 * tx;
    const b = v10 * (1 - tx) + v11 * tx;
    return Math.round((a * (1 - ty) + b * ty) * 100) / 100;
  }

  const radius = step * 1.6;
  const r2 = radius * radius;
  let wSum = 0;
  let vSum = 0;
  let nearest: { d2: number; kt: number } | null = null;
  for (const [key, kt] of lookup) {
    const [mlat, mlon] = key.split(',').map(Number);
    const dlat = mlat - lat;
    const dlon = mlon - lon;
    const d2 = dlat * dlat + dlon * dlon;
    if (!nearest || d2 < nearest.d2) nearest = { d2, kt };
    if (d2 > r2) continue;
    const w = 1 / (d2 + 1e-6);
    wSum += w;
    vSum += w * kt;
  }
  if (wSum > 0) return Math.round((vSum / wSum) * 100) / 100;
  if (nearest && nearest.d2 <= (step * 1.5) ** 2) return Math.round(nearest.kt * 100) / 100;
  return null;
}

/** Old matcher: only cells that share a 0.25° key survive. Kept for regression tests. */
export function legacyQuarterDegreeMatchCount(
  obsCells: { lat: number; lon: number }[],
  modelCells: { lat: number; lon: number }[],
): number {
  const keys = new Set(modelCells.map((c) => `${Math.round(c.lat * 4)},${Math.round(c.lon * 4)}`));
  return obsCells.filter((c) => keys.has(`${Math.round(c.lat * 4)},${Math.round(c.lon * 4)}`)).length;
}

export function obsMinusModelAt(
  obsCells: { lat: number; lon: number; windKt: number }[],
  model: WindModelGrid,
): { lat: number; lon: number; windKt: number }[] {
  const lookup = modelWindLookup(model);
  if (!obsCells.length || lookup.size === 0) return [];
  const out: { lat: number; lon: number; windKt: number }[] = [];
  for (const cell of obsCells) {
    const modelKt = sampleModelWind(model, cell.lat, cell.lon, lookup);
    if (modelKt == null) continue;
    out.push({ lat: cell.lat, lon: cell.lon, windKt: Math.round((cell.windKt - modelKt) * 10) / 10 });
  }
  return out;
}

export function ecmwfMinusGfs(
  ecmwf: WindModelGrid,
  gfs: WindModelGrid,
): { lat: number; lon: number; windKt: number }[] {
  const eLookup = modelWindLookup(ecmwf);
  const gLookup = modelWindLookup(gfs);
  if (eLookup.size === 0 || gLookup.size === 0) return [];
  const points = new Map<string, { lat: number; lon: number }>();
  for (const cell of ecmwf.cells) points.set(coordKey(cell.lat, cell.lon), cell);
  for (const cell of gfs.cells) {
    const key = coordKey(cell.lat, cell.lon);
    if (!points.has(key)) points.set(key, cell);
  }
  const out: { lat: number; lon: number; windKt: number }[] = [];
  for (const cell of points.values()) {
    const eKt = sampleModelWind(ecmwf, cell.lat, cell.lon, eLookup);
    const gKt = sampleModelWind(gfs, cell.lat, cell.lon, gLookup);
    if (eKt == null || gKt == null) continue;
    out.push({ lat: cell.lat, lon: cell.lon, windKt: Math.round((eKt - gKt) * 10) / 10 });
  }
  return out;
}
