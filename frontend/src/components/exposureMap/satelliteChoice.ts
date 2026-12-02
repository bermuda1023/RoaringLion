/**
 * Geostationary satellite (GOES-East, GOES-West, Himawari, Meteosat) and
 * GOES-East GLM lightning tile selector.
 * Ported from ExposureEclipse (`frontend/src/components/Map/satelliteChoice.ts`).
 */

export type SatId = 'goes-east' | 'goes-west' | 'himawari' | 'meteosat';
export type ImageryHost = 'gibs' | 'realearth';

export interface SatChoice {
  id: SatId;
  host: ImageryHost;
  product: string | null;
  tiles: string | null;
  maxzoom: number;
  attribution: string;
  label: string;
  note: string;
}

interface Bird extends SatChoice {
  lon: number;
}

const GIBS = 'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best';

function gibsTiles(layer: string, level: number, ext: 'jpg' | 'png'): string {
  return `${GIBS}/${layer}/default/default/GoogleMapsCompatible_Level${level}/{z}/{y}/{x}.${ext}`;
}

const BIRDS: readonly Bird[] = [
  {
    id: 'goes-east',
    lon: -75.2,
    host: 'gibs',
    product: null,
    tiles: gibsTiles('GOES-East_ABI_GeoColor', 7, 'jpg'),
    maxzoom: 7,
    attribution: 'NASA GIBS',
    label: 'GOES-East true color',
    note: 'GOES-East full disk from NASA GIBS.',
  },
  {
    id: 'goes-west',
    lon: -137.2,
    host: 'gibs',
    product: null,
    tiles: gibsTiles('GOES-West_ABI_GeoColor', 7, 'jpg'),
    maxzoom: 7,
    attribution: 'NASA GIBS',
    label: 'GOES-West true color',
    note: 'GOES-West full disk from NASA GIBS.',
  },
  {
    id: 'himawari',
    lon: 140.7,
    host: 'gibs',
    product: null,
    tiles: gibsTiles('Himawari_AHI_Band13_Clean_Infrared', 6, 'png'),
    maxzoom: 6,
    attribution: 'NASA GIBS',
    label: 'Himawari infrared',
    note: 'Himawari clean infrared (10.4 µm).',
  },
  {
    id: 'meteosat',
    lon: 0,
    host: 'realearth',
    product: 'Met11-SEVIRI-FD-BAND09-enh',
    tiles: null,
    maxzoom: 7,
    attribution: 'SSEC RealEarth',
    label: 'Meteosat infrared',
    note: 'Meteosat-11 enhanced clean infrared (10.8 µm).',
  },
];

export const GLM_PRODUCT = 'glmgroupdensity';
export const LATEST_URL = 'https://realearth.ssec.wisc.edu/api/latest';

const GLM_SUBPOINT = -75.2;
const GLM_REACH_DEG = 60;
const TILE_ROOT = 'https://realearth.ssec.wisc.edu/tiles';

export function wrapLon(lon: number): number {
  let x = lon;
  while (x > 180) x -= 360;
  while (x < -180) x += 360;
  return x;
}

function angularDegrees(a: number, b: number): number {
  const d = Math.abs(wrapLon(a) - wrapLon(b)) % 360;
  return Math.min(d, 360 - d);
}

export function satelliteFor(lon: number): SatChoice {
  const x = wrapLon(lon);
  let best = BIRDS[0]!;
  let bestD = angularDegrees(x, best.lon);
  for (const bird of BIRDS) {
    const d = angularDegrees(x, bird.lon);
    if (d < bestD) {
      best = bird;
      bestD = d;
    }
  }
  const edge = bestD > 55 ? ' Near disk edge.' : '';
  return {
    id: best.id,
    host: best.host,
    product: best.product,
    tiles: best.tiles,
    maxzoom: best.maxzoom,
    attribution: best.attribution,
    label: best.label,
    note: best.note + edge,
  };
}

export function glmCovers(lat: number, lon: number): boolean {
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return false;
  if (Math.abs(lat) > 55) return false;
  return angularDegrees(lon, GLM_SUBPOINT) <= GLM_REACH_DEG;
}

export function stampPath(stamp: string | null | undefined): string | null {
  if (!stamp || !/^\d{8}\.\d{6}$/.test(stamp)) return null;
  const [day, clock] = stamp.split('.');
  return `${day}/${clock}`;
}

export function tileTemplate(product: string, stamp: string | null): string {
  const path = stampPath(stamp);
  if (!path) return `${TILE_ROOT}/${product}/{z}/{x}/{y}.png`;
  return `${TILE_ROOT}/${product}/${path}/{z}/{x}/{y}.png`;
}

export function formatStamp(stamp: string | null | undefined): string | null {
  const path = stampPath(stamp);
  if (!path || !stamp) return null;
  const day = stamp.slice(0, 8);
  const clock = stamp.slice(9, 13);
  return `${day.slice(0, 4)}-${day.slice(4, 6)}-${day.slice(6, 8)} ${clock.slice(0, 2)}:${clock.slice(2, 4)} UTC`;
}

export function formatGibsTime(iso: string | null | undefined): string | null {
  if (!iso || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(iso)) return null;
  return `${iso.slice(0, 10)} ${iso.slice(11, 16)} UTC`;
}

export function gibsTilesAt(tiles: string, iso: string): string {
  return tiles.replace('/default/default/', `/default/${iso}/`);
}

export function gibsProbeUrl(tiles: string): string {
  return tiles.replace('{z}', '0').replace('{y}', '0').replace('{x}', '0');
}
