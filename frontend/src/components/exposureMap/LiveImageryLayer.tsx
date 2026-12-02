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
import { dropRaster, syncRaster } from './imageryRaster';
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

function imageryUnder(map: MbMap): string | undefined {
  if (map.getLayer('ee-live-wind-fill')) return 'ee-live-wind-fill';
  if (map.getLayer('ee-hurricane-swaths-fill')) return 'ee-hurricane-swaths-fill';
  return undefined;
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

  const satTiles =
    sat.host === 'gibs' && sat.tiles ? `${sat.tiles}?r=${tick}` : tileTemplate(sat.product ?? '', stampSat);
  const radarTiles = radarTileUrl(0, tick);
  const glmTiles = tileTemplate(GLM_PRODUCT, stampGlm);

  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const under = imageryUnder(map);
      if (showSatellite) {
        syncRaster(map, SAT_SRC, SAT_LAYER, satTiles, sat.maxzoom, sat.attribution, 0.72, under);
      } else {
        dropRaster(map, SAT_SRC, SAT_LAYER);
      }

      if (showRadar && radarOk) {
        syncRaster(map, RADAR_SRC, RADAR_LAYER, radarTiles, 7, 'Iowa Environmental Mesonet', 0.78, under);
      } else {
        dropRaster(map, RADAR_SRC, RADAR_LAYER);
      }

      if (showLightning && glmOk) {
        syncRaster(map, GLM_SRC, GLM_LAYER, glmTiles, 7, 'SSEC RealEarth', 0.85, under);
      } else {
        dropRaster(map, GLM_SRC, GLM_LAYER);
      }
    };
    if (map.isStyleLoaded()) apply();
    else map.once('style.load', apply);
    return () => {
      map.off('style.load', apply);
    };
  }, [
    map,
    showSatellite,
    showRadar,
    showLightning,
    radarOk,
    glmOk,
    satTiles,
    radarTiles,
    glmTiles,
    sat.maxzoom,
    sat.attribution,
  ]);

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
      dropRaster(map, SAT_SRC, SAT_LAYER);
      dropRaster(map, RADAR_SRC, RADAR_LAYER);
      dropRaster(map, GLM_SRC, GLM_LAYER);
    };
  }, [map]);

  return null;
}
