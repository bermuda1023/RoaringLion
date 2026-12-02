/**
 * Unified Mapbox GeoJSON renderer for live Exposure Eclipse weather layers:
 * - Observed IDW / GFS / ECMWF / Obs-vs-Model diff / 850-200 hPa shear heatmap
 * - NOAA NDBC buoys & NWS METAR/ASOS land station markers
 * - NHC live GIS (forecast track, prior advisories, cone, 34/50/64 kt radii, peak surge, coastal watches/warnings)
 * - JMA Western Pacific typhoon circles & paths
 * - SST (NOAA JPL MUR / ERDDAP)
 * - NASA FIRMS active-fire thermal anomalies & heat shapes
 * - NOAA NWM modelled riverine flood inundation polygons
 */

import mapboxgl, { type GeoJSONSource, type Map as MbMap } from 'mapbox-gl';
import { useEffect } from 'react';
import type {
  BuoyObs,
  LandStationObs,
  LiveStormBundle,
  SSTPoint,
  WindGridCell,
  WindMapMode,
} from './weatherTypes';

const EMPTY_FC: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };

const WIND_SRC = 'ee-live-wind-grid';
const SST_SRC = 'ee-live-sst-grid';
const BUOY_SRC = 'ee-live-buoys';
const LAND_SRC = 'ee-live-land-stations';
const NHC_CONE_SRC = 'ee-nhc-cone';
const NHC_RADII_SRC = 'ee-nhc-radii';
const NHC_SURGE_SRC = 'ee-nhc-surge';
const NHC_WW_SRC = 'ee-nhc-ww';
const NHC_TRACK_SRC = 'ee-nhc-forecast-track';
const NHC_PRIOR_SRC = 'ee-nhc-prior-tracks';
const JMA_CIRCLE_SRC = 'ee-jma-circles';
const JMA_PATH_SRC = 'ee-jma-paths';
const FIRMS_PTS_SRC = 'ee-firms-points';
const FIRMS_SHAPES_SRC = 'ee-firms-shapes';
const NWM_SRC = 'ee-nwm-inundation';

interface Props {
  map: MbMap | null;
  windCells: WindGridCell[];
  windStepDeg: number;
  windMode: WindMapMode | null;
  showWindHeatmap: boolean;
  sstPoints: SSTPoint[];
  showSst: boolean;
  buoys: BuoyObs[];
  landStations: LandStationObs[];
  showObsStations: boolean;
  bundle: LiveStormBundle | null | undefined;
  showNhcGis: boolean;
  firmsPoints?: { lat: number; lon: number; frpMw: number | null; satellite: string; acquiredAt: string }[];
  firmsShapes?: GeoJSON.FeatureCollection | null;
  nwmInundation?: GeoJSON.FeatureCollection | null;
}

function squarePoly(lat: number, lon: number, step: number): GeoJSON.Polygon {
  const h = step / 2;
  return {
    type: 'Polygon',
    coordinates: [
      [
        [lon - h, lat - h],
        [lon + h, lat - h],
        [lon + h, lat + h],
        [lon - h, lat + h],
        [lon - h, lat - h],
      ],
    ],
  };
}

function windColor(kt: number, isDiff: boolean): string {
  if (isDiff) {
    if (kt <= -15) return '#1d4ed8';
    if (kt <= -5) return '#60a5fa';
    if (kt < 5) return '#e2e8f0';
    if (kt < 15) return '#fb923c';
    return '#dc2626';
  }
  if (kt >= 96) return '#9333ea';
  if (kt >= 64) return '#dc2626';
  if (kt >= 50) return '#f97316';
  if (kt >= 34) return '#facc15';
  if (kt >= 20) return '#38bdf8';
  return '#bae6fd';
}

function sstColor(tempC: number): string {
  if (tempC >= 30) return '#991b1b';
  if (tempC >= 28.5) return '#dc2626';
  if (tempC >= 26.5) return '#f97316';
  if (tempC >= 24) return '#facc15';
  if (tempC >= 20) return '#38bdf8';
  return '#1d4ed8';
}

function setGeo(map: MbMap, id: string, data: GeoJSON.FeatureCollection) {
  const s = map.getSource(id) as GeoJSONSource | undefined;
  if (s) s.setData(data);
  else map.addSource(id, { type: 'geojson', data });
}

export function LiveWeatherOverlayLayer({
  map,
  windCells,
  windStepDeg,
  windMode,
  showWindHeatmap,
  sstPoints,
  showSst,
  buoys,
  landStations,
  showObsStations,
  bundle,
  showNhcGis,
  firmsPoints = [],
  firmsShapes = null,
  nwmInundation = null,
}: Props) {
  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const isDiff = !!windMode && windMode.startsWith('diff-');

      // 1. Wind / Diff / Shear grid
      const windFc: GeoJSON.FeatureCollection =
        showWindHeatmap && windCells.length > 0
          ? {
              type: 'FeatureCollection',
              features: windCells.map((c) => ({
                type: 'Feature',
                geometry: squarePoly(c.lat, c.lon, windStepDeg),
                properties: {
                  windKt: c.windKt,
                  color: windColor(c.windKt, isDiff),
                },
              })),
            }
          : EMPTY_FC;
      setGeo(map, WIND_SRC, windFc);
      if (!map.getLayer('ee-live-wind-fill')) {
        map.addLayer({
          id: 'ee-live-wind-fill',
          type: 'fill',
          source: WIND_SRC,
          paint: {
            'fill-color': ['get', 'color'] as unknown as never,
            'fill-opacity': 0.36,
          },
        });
      }

      // 2. SST grid
      const sstFc: GeoJSON.FeatureCollection =
        showSst && sstPoints.length > 0
          ? {
              type: 'FeatureCollection',
              features: sstPoints.map((p) => ({
                type: 'Feature',
                geometry: squarePoly(p.lat, p.lon, 0.35),
                properties: { tempC: p.tempC, color: sstColor(p.tempC) },
              })),
            }
          : EMPTY_FC;
      setGeo(map, SST_SRC, sstFc);
      if (!map.getLayer('ee-live-sst-fill')) {
        map.addLayer({
          id: 'ee-live-sst-fill',
          type: 'fill',
          source: SST_SRC,
          paint: {
            'fill-color': ['get', 'color'] as unknown as never,
            'fill-opacity': 0.32,
          },
        });
      }

      // 3. NHC GIS: cone, radii, surge, watches/warnings, forecast track, prior tracks
      const coneFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle && bundle.cone.length >= 4
          ? {
              type: 'FeatureCollection',
              features: [
                {
                  type: 'Feature',
                  geometry: { type: 'Polygon', coordinates: [bundle.cone] },
                  properties: {},
                },
              ],
            }
          : EMPTY_FC;
      setGeo(map, NHC_CONE_SRC, coneFc);
      if (!map.getLayer('ee-nhc-cone-fill')) {
        map.addLayer({
          id: 'ee-nhc-cone-fill',
          type: 'fill',
          source: NHC_CONE_SRC,
          paint: { 'fill-color': '#ffffff', 'fill-opacity': 0.28 },
        });
        map.addLayer({
          id: 'ee-nhc-cone-line',
          type: 'line',
          source: NHC_CONE_SRC,
          paint: { 'line-color': '#0f172a', 'line-width': 2, 'line-dasharray': [4, 2] },
        });
      }

      const radiiFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle && bundle.windRadii.length > 0
          ? {
              type: 'FeatureCollection',
              features: bundle.windRadii.map((r) => ({
                type: 'Feature',
                geometry: { type: 'Polygon', coordinates: [r.ring] },
                properties: {
                  windKt: r.windKt,
                  color: r.windKt >= 64 ? '#dc2626' : r.windKt >= 50 ? '#f97316' : '#38bdf8',
                },
              })),
            }
          : EMPTY_FC;
      setGeo(map, NHC_RADII_SRC, radiiFc);
      if (!map.getLayer('ee-nhc-radii-fill')) {
        map.addLayer({
          id: 'ee-nhc-radii-fill',
          type: 'fill',
          source: NHC_RADII_SRC,
          paint: { 'fill-color': ['get', 'color'] as unknown as never, 'fill-opacity': 0.22 },
        });
        map.addLayer({
          id: 'ee-nhc-radii-line',
          type: 'line',
          source: NHC_RADII_SRC,
          paint: { 'line-color': ['get', 'color'] as unknown as never, 'line-width': 1.4 },
        });
      }

      const surgeFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle && bundle.peakSurge.length > 0
          ? {
              type: 'FeatureCollection',
              features: bundle.peakSurge.map((s) => ({
                type: 'Feature',
                geometry: { type: 'Polygon', coordinates: [s.ring] },
                properties: { surgeRange: s.surgeRange, color: '#0284c7' },
              })),
            }
          : EMPTY_FC;
      setGeo(map, NHC_SURGE_SRC, surgeFc);
      if (!map.getLayer('ee-nhc-surge-fill')) {
        map.addLayer({
          id: 'ee-nhc-surge-fill',
          type: 'fill',
          source: NHC_SURGE_SRC,
          paint: { 'fill-color': '#0284c7', 'fill-opacity': 0.35 },
        });
      }

      const wwFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle && bundle.watchesWarnings.length > 0
          ? {
              type: 'FeatureCollection',
              features: bundle.watchesWarnings
                .filter((w) => w.geometry != null)
                .map((w) => ({
                  type: 'Feature' as const,
                  geometry: w.geometry!,
                  properties: { event: w.event, color: w.color, headline: w.headline },
                })),
            }
          : EMPTY_FC;
      setGeo(map, NHC_WW_SRC, wwFc);
      if (!map.getLayer('ee-nhc-ww-fill')) {
        map.addLayer({
          id: 'ee-nhc-ww-fill',
          type: 'fill',
          source: NHC_WW_SRC,
          paint: { 'fill-color': ['get', 'color'] as unknown as never, 'fill-opacity': 0.3 },
        });
        map.addLayer({
          id: 'ee-nhc-ww-line',
          type: 'line',
          source: NHC_WW_SRC,
          paint: { 'line-color': ['get', 'color'] as unknown as never, 'line-width': 2 },
        });
      }

      const priorFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle && bundle.priorTracks.length > 0
          ? {
              type: 'FeatureCollection',
              features: bundle.priorTracks
                .filter((pt) => pt.fixes.length >= 2)
                .map((pt) => ({
                  type: 'Feature' as const,
                  geometry: { type: 'LineString' as const, coordinates: pt.fixes.map((f) => [f.lon, f.lat]) },
                  properties: { advisory: pt.advisory },
                })),
            }
          : EMPTY_FC;
      setGeo(map, NHC_PRIOR_SRC, priorFc);
      if (!map.getLayer('ee-nhc-prior-line')) {
        map.addLayer({
          id: 'ee-nhc-prior-line',
          type: 'line',
          source: NHC_PRIOR_SRC,
          paint: { 'line-color': '#64748b', 'line-width': 1.5, 'line-dasharray': [2, 2], 'line-opacity': 0.7 },
        });
      }

      const fcTrackFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle && bundle.forecastTrack.length >= 2
          ? {
              type: 'FeatureCollection',
              features: [
                {
                  type: 'Feature',
                  geometry: {
                    type: 'LineString',
                    coordinates: bundle.forecastTrack.map((f) => [f.lon, f.lat]),
                  },
                  properties: {},
                },
              ],
            }
          : EMPTY_FC;
      setGeo(map, NHC_TRACK_SRC, fcTrackFc);
      if (!map.getLayer('ee-nhc-forecast-line')) {
        map.addLayer({
          id: 'ee-nhc-forecast-line',
          type: 'line',
          source: NHC_TRACK_SRC,
          paint: { 'line-color': '#0f172a', 'line-width': 3 },
        });
      }

      // 4. JMA Western Pacific typhoon circles & paths
      const jmaCirclesFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle?.jma && bundle.jma.circles.length > 0
          ? {
              type: 'FeatureCollection',
              features: bundle.jma.circles.map((c) => ({
                type: 'Feature',
                geometry: { type: 'Polygon', coordinates: [c.ring] },
                properties: {
                  kind: c.kind,
                  label: c.label,
                  color: c.kind === 'storm' ? '#dc2626' : c.kind === 'gale' ? '#f59e0b' : '#2563eb',
                },
              })),
            }
          : EMPTY_FC;
      setGeo(map, JMA_CIRCLE_SRC, jmaCirclesFc);
      if (!map.getLayer('ee-jma-circles-line')) {
        map.addLayer({
          id: 'ee-jma-circles-line',
          type: 'line',
          source: JMA_CIRCLE_SRC,
          paint: {
            'line-color': ['get', 'color'] as unknown as never,
            'line-width': 1.8,
            'line-dasharray': [3, 2],
          },
        });
      }

      const jmaPathsFc: GeoJSON.FeatureCollection =
        showNhcGis && bundle?.jma && bundle.jma.paths.length > 0
          ? {
              type: 'FeatureCollection',
              features: bundle.jma.paths.map((p) => ({
                type: 'Feature',
                geometry: { type: 'LineString', coordinates: p.coordinates },
                properties: { kind: p.kind },
              })),
            }
          : EMPTY_FC;
      setGeo(map, JMA_PATH_SRC, jmaPathsFc);
      if (!map.getLayer('ee-jma-paths-line')) {
        map.addLayer({
          id: 'ee-jma-paths-line',
          type: 'line',
          source: JMA_PATH_SRC,
          paint: { 'line-color': '#0f172a', 'line-width': 1.4, 'line-opacity': 0.8 },
        });
      }

      // 5. NDBC Buoys & NWS METAR/ASOS Land Stations
      const buoyFc: GeoJSON.FeatureCollection =
        showObsStations && buoys.length > 0
          ? {
              type: 'FeatureCollection',
              features: buoys.map((b) => ({
                type: 'Feature',
                geometry: { type: 'Point', coordinates: [b.lon, b.lat] },
                properties: {
                  stationId: b.stationId,
                  windKt: b.windKt ?? 0,
                  gustKt: b.gustKt ?? 0,
                  pressureMb: b.pressureMb ?? 0,
                  waveHeightFt: b.waveHeightFt ?? 0,
                },
              })),
            }
          : EMPTY_FC;
      setGeo(map, BUOY_SRC, buoyFc);
      if (!map.getLayer('ee-live-buoys-dot')) {
        map.addLayer({
          id: 'ee-live-buoys-dot',
          type: 'circle',
          source: BUOY_SRC,
          paint: {
            'circle-radius': 4.5,
            'circle-color': '#0ea5e9',
            'circle-stroke-color': '#0f172a',
            'circle-stroke-width': 1,
          },
        });
      }

      const landFc: GeoJSON.FeatureCollection =
        showObsStations && landStations.length > 0
          ? {
              type: 'FeatureCollection',
              features: landStations.map((s) => ({
                type: 'Feature',
                geometry: { type: 'Point', coordinates: [s.lon, s.lat] },
                properties: {
                  stationId: s.stationId,
                  name: s.name,
                  windKt: s.windKt ?? 0,
                  gustKt: s.gustKt ?? 0,
                  pressureMb: s.pressureMb ?? 0,
                },
              })),
            }
          : EMPTY_FC;
      setGeo(map, LAND_SRC, landFc);
      if (!map.getLayer('ee-live-land-dot')) {
        map.addLayer({
          id: 'ee-live-land-dot',
          type: 'circle',
          source: LAND_SRC,
          paint: {
            'circle-radius': 4,
            'circle-color': '#10b981',
            'circle-stroke-color': '#0f172a',
            'circle-stroke-width': 1,
          },
        });
      }

      // 6. NASA FIRMS thermal anomalies + heat shapes
      const firmsPtsFc: GeoJSON.FeatureCollection =
        firmsPoints.length > 0
          ? {
              type: 'FeatureCollection',
              features: firmsPoints.map((p) => ({
                type: 'Feature',
                geometry: { type: 'Point', coordinates: [p.lon, p.lat] },
                properties: { frpMw: p.frpMw ?? 0, satellite: p.satellite },
              })),
            }
          : EMPTY_FC;
      setGeo(map, FIRMS_PTS_SRC, firmsPtsFc);
      if (!map.getLayer('ee-firms-points-dot')) {
        map.addLayer({
          id: 'ee-firms-points-dot',
          type: 'circle',
          source: FIRMS_PTS_SRC,
          paint: {
            'circle-radius': 3,
            'circle-color': '#f97316',
            'circle-opacity': 0.85,
            'circle-stroke-color': '#7c2d12',
            'circle-stroke-width': 0.5,
          },
        });
      }

      setGeo(map, FIRMS_SHAPES_SRC, firmsShapes ?? EMPTY_FC);
      if (!map.getLayer('ee-firms-shapes-fill')) {
        map.addLayer({
          id: 'ee-firms-shapes-fill',
          type: 'fill',
          source: FIRMS_SHAPES_SRC,
          paint: { 'fill-color': '#ea580c', 'fill-opacity': 0.28 },
        });
        map.addLayer({
          id: 'ee-firms-shapes-line',
          type: 'line',
          source: FIRMS_SHAPES_SRC,
          paint: { 'line-color': '#c2410c', 'line-width': 1.4 },
        });
      }

      // 7. NOAA NWM Flood Inundation
      setGeo(map, NWM_SRC, nwmInundation ?? EMPTY_FC);
      if (!map.getLayer('ee-nwm-inundation-fill')) {
        map.addLayer({
          id: 'ee-nwm-inundation-fill',
          type: 'fill',
          source: NWM_SRC,
          paint: { 'fill-color': '#0284c7', 'fill-opacity': 0.45 },
        });
        map.addLayer({
          id: 'ee-nwm-inundation-line',
          type: 'line',
          source: NWM_SRC,
          paint: { 'line-color': '#0369a1', 'line-width': 1.1 },
        });
      }
    };

    if (map.isStyleLoaded()) apply();
    else map.once('style.load', apply);
  }, [
    map,
    windCells,
    windStepDeg,
    windMode,
    showWindHeatmap,
    sstPoints,
    showSst,
    buoys,
    landStations,
    showObsStations,
    bundle,
    showNhcGis,
    firmsPoints,
    firmsShapes,
    nwmInundation,
  ]);

  // Station hover popups for NDBC buoys & NWS METAR stations
  useEffect(() => {
    if (!map) return;
    let popup: mapboxgl.Popup | null = null;
    const onEnter = (e: mapboxgl.MapMouseEvent) => {
      const f = (e as unknown as { features?: mapboxgl.GeoJSONFeature[] }).features?.[0];
      if (!f?.properties) return;
      const p = f.properties as {
        stationId?: string;
        name?: string;
        windKt?: number;
        gustKt?: number;
        pressureMb?: number;
        waveHeightFt?: number;
      };
      popup?.remove();
      popup = new mapboxgl.Popup({ closeButton: false, closeOnClick: false })
        .setLngLat(e.lngLat)
        .setHTML(
          `<div style="font-size:11px;line-height:1.4">
            <strong>${p.stationId ?? ''}${p.name ? ` · ${p.name}` : ''}</strong>
            <div>Wind: ${p.windKt ?? 0} kt${p.gustKt ? ` (gust ${p.gustKt} kt)` : ''}</div>
            ${p.pressureMb ? `<div>Pressure: ${p.pressureMb} mb</div>` : ''}
            ${p.waveHeightFt ? `<div>Wave: ${p.waveHeightFt} ft</div>` : ''}
          </div>`,
        )
        .addTo(map);
    };
    const onLeave = () => {
      popup?.remove();
      popup = null;
    };
    const reg = () => {
      for (const layerId of ['ee-live-buoys-dot', 'ee-live-land-dot']) {
        if (map.getLayer(layerId)) {
          map.on('mouseenter', layerId, onEnter as never);
          map.on('mouseleave', layerId, onLeave);
        }
      }
    };
    if (map.isStyleLoaded()) reg();
    else map.once('idle', reg);
    return () => {
      try {
        for (const layerId of ['ee-live-buoys-dot', 'ee-live-land-dot']) {
          map.off('mouseenter', layerId, onEnter as never);
          map.off('mouseleave', layerId, onLeave);
        }
      } catch {
        /* ignore */
      }
      popup?.remove();
    };
  }, [map]);

  return null;
}
