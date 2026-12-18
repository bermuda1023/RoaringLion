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

export function chooseEcGfsStep(west: number, south: number, east: number, north: number): number {
  const spanLat = Math.max(north - south, 0.25);
  const spanLon = Math.max(east - west, 0.25);
  let step = 0.25;
  while (step < 2) {
    const nlat = Math.floor(spanLat / step) + 1;
    const nlon = Math.floor(spanLon / step) + 1;
    if (nlat * nlon <= 3000) return Math.round(step * 100) / 100;
    step = Math.round((step + 0.25) * 100) / 100;
  }
  return 2;
}

export function ecmwfMinusGfs(
  ecmwf: WindModelGrid,
  gfs: WindModelGrid,
  bbox?: [number, number, number, number],
  stepDeg?: number,
): { lat: number; lon: number; windKt: number }[] {
  const eLookup = modelWindLookup(ecmwf);
  const gLookup = modelWindLookup(gfs);
  if (eLookup.size === 0 || gLookup.size === 0) return [];

  let west: number;
  let south: number;
  let east: number;
  let north: number;
  if (bbox) {
    [west, south, east, north] = bbox;
  } else {
    const coords = [...ecmwf.cells, ...gfs.cells];
    west = Math.min(...coords.map((c) => c.lon));
    east = Math.max(...coords.map((c) => c.lon));
    south = Math.min(...coords.map((c) => c.lat));
    north = Math.max(...coords.map((c) => c.lat));
  }
  const step = stepDeg && stepDeg > 0 ? stepDeg : chooseEcGfsStep(west, south, east, north);
  const out: { lat: number; lon: number; windKt: number }[] = [];
  for (let lat = south; lat <= north + 1e-9; lat += step) {
    for (let lon = west; lon <= east + 1e-9; lon += step) {
      const plat = Math.round(lat * 1000) / 1000;
      const plon = Math.round(lon * 1000) / 1000;
      const eKt = sampleModelWind(ecmwf, plat, plon, eLookup);
      const gKt = sampleModelWind(gfs, plat, plon, gLookup);
      if (eKt == null || gKt == null) continue;
      out.push({ lat: plat, lon: plon, windKt: Math.round((eKt - gKt) * 10) / 10 });
    }
  }
  return out;
}
