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
import { useEffect, useRef } from 'react';
import { fetchJson } from '../../api/client';
import {
  DraggablePopup,
  OBS_LABEL_MIN_ZOOM,
  SHEAR_COLOR,
  WIND_DIFF_COLOR,
  WIND_MAP_COLOR,
  buoyHoverHtml,
  cellFromFeature,
  obsIdwAt,
  renderShearPopup,
  renderWindPopupHtml,
  watchHoverHtml,
  type PointForecastModel,
  type WindObsSample,
} from './eclipseWindInspect';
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
  windObs?: WindObsSample[];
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

function stationLabelLayer(id: string, source: string): mapboxgl.SymbolLayer {
  return {
    id,
    type: 'symbol',
    source,
    minzoom: OBS_LABEL_MIN_ZOOM,
    layout: {
      'text-field': ['concat', ['to-string', ['round', ['coalesce', ['get', 'windKt'], 0]]], ' kt'],
      'text-size': 10,
      'text-offset': [0, -1.1],
      'text-anchor': 'bottom',
      'text-allow-overlap': false,
      'text-ignore-placement': false,
    },
    paint: {
      'text-color': '#0f172a',
      'text-halo-color': '#ffffff',
      'text-halo-width': 1.5,
    },
  };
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
  windObs = [],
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
  const windModeRef = useRef(windMode);
  windModeRef.current = windMode;
  const windObsRef = useRef(windObs);
  windObsRef.current = windObs;

  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const isDiff = !!windMode && windMode.startsWith('diff-');
      const isShear = !!windMode && windMode.startsWith('shear-');

      // 1. Wind / Diff / Shear grid. Palette matches Exposure Eclipse.
      const windFc: GeoJSON.FeatureCollection =
        showWindHeatmap && windCells.length > 0
          ? {
              type: 'FeatureCollection',
              features: windCells.map((c) => ({
                type: 'Feature',
                geometry: squarePoly(c.lat, c.lon, windStepDeg),
                properties: {
                  windKt: c.windKt,
                  diff: isDiff ? c.windKt : 0,
                  windDirDeg: c.windDirDeg,
                  sources: c.sources ?? 0,
                  confidence: c.confidence ?? null,
                  nearestObsKm: c.nearestObsKm ?? null,
                  distScore: c.distScore ?? null,
                  countScore: c.countScore ?? null,
                  agreementScore: c.agreementScore ?? null,
                  contributorSpreadKt: c.contributorSpreadKt ?? null,
                  lat: c.lat,
                  lon: c.lon,
                  field: isShear ? 'shear' : '',
                },
              })),
            }
          : EMPTY_FC;
      setGeo(map, WIND_SRC, windFc);
      const paintExpr = (isShear ? SHEAR_COLOR : isDiff ? WIND_DIFF_COLOR : WIND_MAP_COLOR) as unknown as mapboxgl.ExpressionSpecification;
      const fillOpacity = isShear ? 0.18 : isDiff ? 0.62 : 0.5;
      if (!map.getLayer('ee-live-wind-fill')) {
        map.addLayer({
          id: 'ee-live-wind-fill',
          type: 'fill',
          source: WIND_SRC,
          paint: {
            'fill-color': paintExpr,
            'fill-opacity': fillOpacity,
            'fill-outline-color': 'rgba(0,0,0,0)',
            'fill-antialias': false,
          },
        });
      } else {
        map.setPaintProperty('ee-live-wind-fill', 'fill-color', paintExpr);
        map.setPaintProperty('ee-live-wind-fill', 'fill-opacity', fillOpacity);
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
                  properties: {
                    event: w.event,
                    color: w.color,
                    headline: w.headline,
                    areasAffected: w.areasAffected,
                  },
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
                  kind: 'buoy',
                  windKt: b.windKt,
                  gustKt: b.gustKt,
                  pressureMb: b.pressureMb,
                  observedAt: b.observedAt,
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
      if (!map.getLayer('ee-live-buoys-label')) {
        map.addLayer(stationLabelLayer('ee-live-buoys-label', BUOY_SRC));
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
                  kind: 'land',
                  name: s.name,
                  windKt: s.windKt,
                  gustKt: s.gustKt,
                  pressureMb: s.pressureMb,
                  observedAt: s.observedAt,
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
      if (!map.getLayer('ee-live-land-label')) {
        map.addLayer(stationLabelLayer('ee-live-land-label', LAND_SRC));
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

  // Station, watch, and wind-field interactions. Bound on the map so a layer
  // that appears after the first paint still receives hover and click, and so
  // the cursor never rebuilds the NEXRAD source.
  useEffect(() => {
    if (!map) return;
    let hover: mapboxgl.Popup | null = null;
    let inspect: DraggablePopup | null = null;
    const stationLayers = ['ee-live-buoys-dot', 'ee-live-land-dot'];

    const showHover = (lngLat: mapboxgl.LngLat, html: string) => {
      if (!hover) hover = new mapboxgl.Popup({ closeButton: false, closeOnClick: false, offset: 12 });
      hover.setLngLat(lngLat).setHTML(html);
      if (!hover.isOpen()) hover.addTo(map);
      map.getCanvas().style.cursor = 'pointer';
    };

    const onMove = (e: mapboxgl.MapMouseEvent) => {
      const stations = stationLayers.filter((id) => map.getLayer(id));
      const station = stations.length ? map.queryRenderedFeatures(e.point, { layers: stations })[0] : undefined;
      if (station?.properties) {
        const kind = station.layer?.id === 'ee-live-land-dot' ? 'land' : 'buoy';
        showHover(e.lngLat, buoyHoverHtml(station.properties as Record<string, unknown>, kind));
        return;
      }
      if (map.getLayer('ee-nhc-ww-fill')) {
        const watch = map.queryRenderedFeatures(e.point, { layers: ['ee-nhc-ww-fill'] })[0];
        if (watch?.properties) {
          showHover(e.lngLat, watchHoverHtml(watch.properties as Record<string, unknown>));
          return;
        }
      }
      if (hover) {
        hover.remove();
        hover = null;
      }
      if (windModeRef.current && map.getLayer('ee-live-wind-fill')) {
        const wind = map.queryRenderedFeatures(e.point, { layers: ['ee-live-wind-fill'] })[0];
        if (wind) map.getCanvas().style.cursor = 'pointer';
      }
    };

    const onLeave = () => {
      hover?.remove();
      hover = null;
    };

    const onClick = (e: mapboxgl.MapMouseEvent) => {
      if (!windModeRef.current || !map.getLayer('ee-live-wind-fill')) return;
      const hit = map.queryRenderedFeatures(e.point, { layers: ['ee-live-wind-fill'] })[0];
      if (!hit?.properties) return;
      const mode = windModeRef.current;
      const cell = cellFromFeature(hit.properties as Record<string, unknown>);
      const obsAtClick = obsIdwAt(e.lngLat.lat, e.lngLat.lng, windObsRef.current);
      inspect?.remove();
      const container = document.createElement('div');
      container.style.cssText = 'font-size:11px;line-height:1.5;min-width:260px;max-width:300px';
      if (cell.field === 'shear') {
        container.innerHTML = renderShearPopup(cell, mode);
        inspect = new DraggablePopup(map, e.lngLat).setContent(container);
        return;
      }
      container.innerHTML = renderWindPopupHtml(cell, null, false, mode, obsAtClick);
      inspect = new DraggablePopup(map, e.lngLat).setContent(container);
      const popup = inspect;
      void fetchJson<{ forecasts: PointForecastModel[] }>(
        `/api/live/wind-forecast?lat=${e.lngLat.lat}&lon=${e.lngLat.lng}`,
      )
        .then((forecast) => {
          if (popup.isOpen()) popup.setContent(renderWindPopupHtml(cell, forecast, true, mode, obsAtClick));
        })
        .catch(() => {
          if (popup.isOpen()) popup.setContent(renderWindPopupHtml(cell, null, true, mode, obsAtClick));
        });
    };

    map.on('mousemove', onMove);
    map.on('mouseleave', onLeave);
    map.on('click', onClick);
    return () => {
      map.off('mousemove', onMove);
      map.off('mouseleave', onLeave);
      map.off('click', onClick);
      hover?.remove();
      inspect?.remove();
    };
  }, [map]);

  return null;
}
