/**
 * Continental US NEXRAD composite radar helper (Iowa Environmental Mesonet).
 * Ported from ExposureEclipse (`frontend/src/components/Map/radarChoice.ts`).
 */

const RADAR_ROOT = 'https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0';

export const RADAR_MAX_AGE_MIN = 55;

export function radarCovers(lat: number, lon: number): boolean {
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return false;
  return lat >= 18 && lat <= 52 && lon >= -128 && lon <= -64;
}

export function radarAgeMin(ageMin: number): number {
  if (!Number.isFinite(ageMin) || ageMin <= 2) return 0;
  const snapped = Math.round(ageMin / 5) * 5;
  return Math.min(RADAR_MAX_AGE_MIN, Math.max(5, snapped));
}

export function radarTileUrl(ageMin: number, cacheKey: number): string {
  const age = radarAgeMin(ageMin);
  const layer = age === 0
    ? 'nexrad-n0q-900913'
    : `nexrad-n0q-900913-m${String(age).padStart(2, '0')}m`;
  return `${RADAR_ROOT}/${layer}/{z}/{x}/{y}.png?r=${cacheKey}`;
}

export function radarLoopAges(): number[] {
  const ages: number[] = [];
  for (let age = 50; age >= 0; age -= 10) ages.push(age);
  return ages;
}
