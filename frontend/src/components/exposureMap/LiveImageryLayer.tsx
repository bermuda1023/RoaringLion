/**
 * Geostationary satellite (GOES-East/West, Himawari, Meteosat), NEXRAD radar,
 * and GOES-East GLM lightning raster layers.
 * Ported from ExposureEclipse (`frontend/src/components/Map/LiveImageryLayer.tsx`).
 */

import type { Map as MbMap } from 'mapbox-gl';
import { useEffect, useState } from 'react';
import {
  GLM_PRODUCT,
  LATEST_URL,
  formatGibsTime,
  formatStamp,
  gibsProbeUrl,
  glmCovers,
  satelliteFor,
  tileTemplate,
} from './satelliteChoice';
import { radarCovers, radarTileUrl } from './radarChoice';
import type { ImageryStatus } from './weatherTypes';

const SAT_SRC = 'ee-live-satellite';
const SAT_LAYER = 'ee-live-satellite';
const RADAR_SRC = 'ee-live-radar';
const RADAR_LAYER = 'ee-live-radar';
const GLM_SRC = 'ee-live-lightning';
const GLM_LAYER = 'ee-live-lightning';

interface Props {
  map: MbMap | null;
  showSatellite: boolean;
  showRadar: boolean;
  showLightning: boolean;
  anchor?: { lat: number; lon: number } | null;
  onStatusChange?: (status: ImageryStatus | null) => void;
}

function drop(map: MbMap, src: string, layer: string) {
  try {
    if (map.getLayer(layer)) map.removeLayer(layer);
    if (map.getSource(src)) map.removeSource(src);
  } catch {
    /* ignore */
  }
}

function upsertRaster(
  map: MbMap,
  src: string,
  layer: string,
  tiles: string,
  maxzoom: number,
  attribution: string,
  opacity: number,
) {
  drop(map, src, layer);
  map.addSource(src, {
    type: 'raster',
    tiles: [tiles],
    tileSize: 256,
    maxzoom,
    attribution,
  });
  const beforeId = map.getLayer('ee-live-wind-fill')
    ? 'ee-live-wind-fill'
    : map.getLayer('ee-hurricane-swaths-fill')
      ? 'ee-hurricane-swaths-fill'
      : undefined;
  map.addLayer(
    {
      id: layer,
      type: 'raster',
      source: src,
      paint: { 'raster-opacity': opacity, 'raster-fade-duration': 0 },
    },
    beforeId,
  );
}

export function LiveImageryLayer({
  map,
  showSatellite,
  showRadar,
  showLightning,
  anchor = null,
  onStatusChange,
}: Props) {
  const [tick, setTick] = useState(0);
  const [stampSat, setStampSat] = useState<string | null>(null);
  const [stampGlm, setStampGlm] = useState<string | null>(null);
  const [gibsTime, setGibsTime] = useState<string | null>(null);
  const [view, setView] = useState<{ lat: number; lon: number }>({ lat: 26, lon: -80 });

  useEffect(() => {
    if (!showSatellite && !showRadar && !showLightning) return;
    const id = window.setInterval(() => setTick((n) => n + 1), 10 * 60 * 1000);
    return () => window.clearInterval(id);
  }, [showSatellite, showRadar, showLightning]);

  useEffect(() => {
    if (!map || anchor) return;
    const read = () => {
      const c = map.getCenter();
      setView({ lat: c.lat, lon: c.lng });
    };
    read();
    map.on('moveend', read);
    return () => {
      map.off('moveend', read);
    };
  }, [map, anchor]);

  const lat = anchor?.lat ?? view.lat;
  const lon = anchor?.lon ?? view.lon;
  const sat = satelliteFor(lon);
  const glmOk = glmCovers(lat, lon);
  const radarOk = radarCovers(lat, lon);

  useEffect(() => {
    if (!showSatellite || sat.host !== 'realearth' || !sat.product) {
      setStampSat(null);
      return;
    }
    let cancel = false;
    void fetch(`${LATEST_URL}?products=${encodeURIComponent(sat.product)}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((b: Record<string, unknown> | null) => {
        if (!cancel && b && typeof b[sat.product!] === 'string') setStampSat(b[sat.product!] as string);
      })
      .catch(() => {});
    return () => {
      cancel = true;
    };
  }, [showSatellite, sat.host, sat.product, tick]);

  useEffect(() => {
    if (!showSatellite || sat.host !== 'gibs' || !sat.tiles) {
      setGibsTime(null);
      return;
    }
    let cancel = false;
    void fetch(gibsProbeUrl(sat.tiles), { method: 'HEAD' })
      .then((r) => {
        if (!cancel && r.ok) setGibsTime(r.headers.get('layer-time-actual'));
      })
      .catch(() => {});
    return () => {
      cancel = true;
    };
  }, [showSatellite, sat.host, sat.tiles, tick]);

  useEffect(() => {
    if (!showLightning || !glmOk) {
      setStampGlm(null);
      return;
    }
    let cancel = false;
    void fetch(`${LATEST_URL}?products=${encodeURIComponent(GLM_PRODUCT)}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((b: Record<string, unknown> | null) => {
        if (!cancel && b && typeof b[GLM_PRODUCT] === 'string') setStampGlm(b[GLM_PRODUCT] as string);
      })
      .catch(() => {});
    return () => {
      cancel = true;
    };
  }, [showLightning, glmOk, tick]);

  useEffect(() => {
    if (!map) return;
    const apply = () => {
      if (showSatellite) {
        const tiles =
          sat.host === 'gibs' && sat.tiles
            ? `${sat.tiles}?r=${tick}`
            : tileTemplate(sat.product ?? '', stampSat);
        upsertRaster(map, SAT_SRC, SAT_LAYER, tiles, sat.maxzoom, sat.attribution, 0.72);
      } else {
        drop(map, SAT_SRC, SAT_LAYER);
      }

      if (showRadar && radarOk) {
        upsertRaster(map, RADAR_SRC, RADAR_LAYER, radarTileUrl(0, tick), 7, 'Iowa Environmental Mesonet', 0.78);
      } else {
        drop(map, RADAR_SRC, RADAR_LAYER);
      }

      if (showLightning && glmOk) {
        upsertRaster(map, GLM_SRC, GLM_LAYER, tileTemplate(GLM_PRODUCT, stampGlm), 7, 'SSEC RealEarth', 0.85);
      } else {
        drop(map, GLM_SRC, GLM_LAYER);
      }
    };
    if (map.isStyleLoaded()) apply();
    else map.once('style.load', apply);
  }, [map, showSatellite, showRadar, showLightning, sat, radarOk, glmOk, stampSat, stampGlm, tick]);

  useEffect(() => {
    if (!onStatusChange) return;
    if (!showSatellite && !showRadar && !showLightning) {
      onStatusChange(null);
      return;
    }
    const satWhen = sat.host === 'gibs' ? formatGibsTime(gibsTime) ?? 'latest' : formatStamp(stampSat) ?? 'latest';
    const glmWhen = formatStamp(stampGlm) ?? 'latest';
    onStatusChange({
      satellite: showSatellite ? `${sat.label} · ${satWhen}` : null,
      radar: !showRadar ? null : radarOk ? 'NEXRAD composite · latest (IEM)' : 'NEXRAD outside coverage',
      lightning: !showLightning ? null : glmOk ? `GOES-East GLM · ${glmWhen}` : 'GLM outside coverage',
    });
  }, [showSatellite, showRadar, showLightning, sat.host, sat.label, gibsTime, stampSat, stampGlm, radarOk, glmOk, onStatusChange]);

  useEffect(() => {
    return () => {
      if (!map) return;
      drop(map, SAT_SRC, SAT_LAYER);
      drop(map, RADAR_SRC, RADAR_LAYER);
      drop(map, GLM_SRC, GLM_LAYER);
    };
  }, [map]);

  return null;
}
