/**
 * Add or refresh a Mapbox raster layer without tearing it down.
 * Dropping the source on every render reloads tiles and restacks the layer,
 * which is what made NEXRAD flicker under the cursor.
 */

import type { Map as MbMap, RasterTileSource } from 'mapbox-gl';

const placed = new Map<string, string>();

export function rasterKey(tiles: string, maxzoom: number, attribution: string): string {
  return `${tiles}|${maxzoom}|${attribution}`;
}

export function dropRaster(map: MbMap, src: string, layer: string): void {
  placed.delete(src);
  try {
    if (map.getLayer(layer)) map.removeLayer(layer);
    if (map.getSource(src)) map.removeSource(src);
  } catch {
    /* style already gone */
  }
}

export function syncRaster(
  map: MbMap,
  src: string,
  layer: string,
  tiles: string,
  maxzoom: number,
  attribution: string,
  opacity: number,
  beforeId?: string,
): void {
  const key = rasterKey(tiles, maxzoom, attribution);
  const existing = map.getSource(src);
  if (existing && existing.type === 'raster' && placed.get(src) === key && map.getLayer(layer)) {
    return;
  }
  if (existing && existing.type === 'raster' && map.getLayer(layer)) {
    (existing as RasterTileSource).setTiles([tiles]);
    placed.set(src, key);
    return;
  }
  dropRaster(map, src, layer);
  map.addSource(src, {
    type: 'raster',
    tiles: [tiles],
    tileSize: 256,
    maxzoom,
    attribution,
  });
  const before = beforeId && map.getLayer(beforeId) ? beforeId : undefined;
  map.addLayer(
    {
      id: layer,
      type: 'raster',
      source: src,
      paint: {
        'raster-opacity': opacity,
        'raster-opacity-transition': { duration: 0, delay: 0 },
        'raster-fade-duration': 0,
      },
    },
    before,
  );
  placed.set(src, key);
}
