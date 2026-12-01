import mapboxgl from 'mapbox-gl';
import 'mapbox-gl/dist/mapbox-gl.css';
import MapboxWorker from 'mapbox-gl/dist/mapbox-gl-csp-worker.js?worker';
import { useEffect, useMemo, useRef, useState } from 'react';
import { colorForValue, NO_DATA_COLOR, quantileStops } from '../utils/exposureColorRamp';
import { fmtMoneyB, fmtMoneyM, fmtNum } from '../utils/format';
import {
  COUNTY_BAR_HEIGHT_STOPS,
  STATE_BAR_HEIGHT_STOPS,
  barHeightExpression,
} from './exposureMap/barHeight';
import { countyLineOpacityExpression } from './exposureMap/countyLine';
import {
  countyGeographyIdFromGeoid,
  partsFromGeographyId,
  placeLevel,
  stateGeographyIdFromFips,
  stateNameFromUsps,
  type PlaceLevel,
} from './exposureMap/fipsToUsps';

// Exposure Eclipse MapView (frontend/src/components/Map/MapView.tsx):
// Mapbox light-v11, mercator, and the state/county vector tilesets colored
// with feature-state. Live storm, wildfire, and flood overlays stay in
// Exposure Eclipse; this surface is the exposure choropleth.
mapboxgl.workerClass = class extends MapboxWorker {
  constructor(_name?: unknown) {
    super();
  }
};

const TOKEN = import.meta.env.VITE_MAPBOX_TOKEN ?? '';

const STATE_TILESET = {
  src: 'boundaries-states',
  url: 'mapbox://bermuda1023.tdub0xmgbp11',
  layer: 'fa8d0f12ddc097d30cfe',
  keyField: 'STATE',
};
const COUNTY_TILESET = {
  src: 'boundaries-counties',
  url: 'mapbox://bermuda1023.wnwbodo0p98t',
  layer: 'b2e6c22804c918d996b3',
  keyField: 'GEOID',
};

const STATE_FILL = 'state-fill';
const STATE_LINE = 'state-line';
const STATE_LINE_CASING = 'state-line-casing';
const COUNTY_FILL = 'county-fill';
const COUNTY_LINE = 'county-line';
const STATE_BARS = 'state-bars';
const COUNTY_BARS = 'county-bars';
const BAR_FALLBACK_LAND = '#f4f3f0';
const COUNTY_THRESHOLD = 4.0;
const STATE_ENV: [number, number] = [0, COUNTY_THRESHOLD];
const COUNTY_ENV: [number, number] = [COUNTY_THRESHOLD, 22];
const OUTSIDE_US = 'rl-outside-us';

export interface ExposureMapPoint {
  geographyId: string;
  name: string;
  country: string;
  region: string;
  lat: number;
  lon: number;
  tivM: number;
  locationCount?: number;
  shareOfPortfolioPct?: number;
  programmeCount?: number;
  perils?: string[];
  peril?: string;
  regionPeril?: string;
}

interface ExposureMapProps {
  points: ExposureMapPoint[];
  currency?: string;
  title?: string;
  height?: number;
  selectedGeoId?: string | null;
  onSelectGeo?: (point: ExposureMapPoint) => void;
}

type Grain = 'state' | 'county';

interface PaintedFeature {
  geographyId: string;
  name: string;
  level: PlaceLevel;
  tileId: string;
  tivM: number;
  locationCount: number;
  sharePct: number;
  perils: string[];
  programmeCount?: number;
  point: ExposureMapPoint;
}

interface HoverInfo {
  feature: PaintedFeature;
  x: number;
  y: number;
}

function formatTivShort(tivM: number, currency: string): string {
  const num = tivM >= 1000 ? fmtMoneyB(tivM / 1000, 2) : fmtMoneyM(tivM, 1);
  return currency === 'USD' ? num : `${currency} ${num.replace(/^\$/, '')}`;
}

function levelForZoom(zoom: number): Grain {
  return zoom >= COUNTY_THRESHOLD ? 'county' : 'state';
}

function stateLabel(stateId: string, stateUsps: string | null, fallback: string): string {
  const named = stateNameFromUsps(stateUsps);
  if (!named) return fallback || stateId;
  if (!fallback || fallback === stateId || /^US-[A-Z]{2}$/.test(fallback)) return named;
  return fallback;
}

export function ExposureMap({
  points,
  currency = 'USD',
  title = 'Exposure Footprint Map',
  height = 360,
  selectedGeoId,
  onSelectGeo,
}: ExposureMapProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<mapboxgl.Map | null>(null);
  const [mapReady, setMapReady] = useState(false);
  const [grain, setGrain] = useState<Grain>('state');
  const [hover, setHover] = useState<HoverInfo | null>(null);
  const onSelectRef = useRef(onSelectGeo);
  onSelectRef.current = onSelectGeo;
  const hasToken = TOKEN.length > 0;

  const mergedPoints = useMemo(() => {
    const byId = new Map<string, ExposureMapPoint>();
    for (const p of points) {
      const prev = byId.get(p.geographyId);
      const perils = new Set<string>([
        ...(prev?.perils ?? []),
        ...(p.perils ?? []),
        ...(p.peril ? [p.peril] : []),
      ]);
      if (!prev || p.tivM > prev.tivM) {
        byId.set(p.geographyId, { ...p, perils: [...perils].sort() });
      } else {
        byId.set(p.geographyId, { ...prev, perils: [...perils].sort() });
      }
    }
    return [...byId.values()].sort((a, b) => b.tivM - a.tivM);
  }, [points]);

  const totalTivM = useMemo(
    () => mergedPoints.reduce((acc, p) => acc + Math.max(p.tivM, 0), 0),
    [mergedPoints],
  );

  const { stateFeatures, countyFeatures, outsidePoints } = useMemo(() => {
    const states = new Map<string, PaintedFeature>();
    const counties: PaintedFeature[] = [];
    const outside: ExposureMapPoint[] = [];
    for (const p of mergedPoints) {
      const parts = partsFromGeographyId(p.geographyId);
      const sharePct =
        p.shareOfPortfolioPct !== undefined
          ? p.shareOfPortfolioPct
          : totalTivM > 0
            ? (p.tivM / totalTivM) * 100
            : 0;
      if (parts.level === 'county' && parts.countyGeoid && parts.stateFips) {
        counties.push({
          geographyId: p.geographyId,
          name: p.name,
          level: 'county',
          tileId: parts.countyGeoid,
          tivM: p.tivM,
          locationCount: p.locationCount ?? 0,
          sharePct,
          perils: p.perils ?? [],
          programmeCount: p.programmeCount,
          point: p,
        });
        const stateId = stateGeographyIdFromFips(parts.stateFips);
        if (stateId && parts.stateFips) {
          const stateName = stateLabel(stateId, parts.stateUsps, p.region);
          const prev = states.get(stateId);
          if (!prev) {
            states.set(stateId, {
              geographyId: stateId,
              name: stateName,
              level: 'state',
              tileId: parts.stateFips,
              tivM: p.tivM,
              locationCount: p.locationCount ?? 0,
              sharePct: 0,
              perils: [...(p.perils ?? [])],
              programmeCount: p.programmeCount,
              point: { ...p, geographyId: stateId, name: stateName },
            });
          } else {
            const anchorTiv = prev.point.tivM;
            prev.tivM += p.tivM;
            prev.locationCount += p.locationCount ?? 0;
            prev.perils = [...new Set([...prev.perils, ...(p.perils ?? [])])].sort();
            if (prev.name === stateId || /^US-[A-Z]{2}$/.test(prev.name)) prev.name = stateName;
            if (p.tivM > anchorTiv) {
              prev.point = { ...p, geographyId: stateId, name: prev.name };
            } else {
              prev.point = { ...prev.point, name: prev.name };
            }
          }
        }
      } else if (parts.level === 'state' && parts.stateFips) {
        const stateName = stateLabel(p.geographyId, parts.stateUsps, p.name);
        const prev = states.get(p.geographyId);
        if (!prev) {
          states.set(p.geographyId, {
            geographyId: p.geographyId,
            name: stateName,
            level: 'state',
            tileId: parts.stateFips,
            tivM: p.tivM,
            locationCount: p.locationCount ?? 0,
            sharePct,
            perils: p.perils ?? [],
            programmeCount: p.programmeCount,
            point: { ...p, name: stateName },
          });
        } else {
          prev.tivM += p.tivM;
          prev.locationCount += p.locationCount ?? 0;
          if (prev.name === p.geographyId || /^US-[A-Z]{2}$/.test(prev.name)) {
            prev.name = stateName;
            prev.point = { ...prev.point, name: stateName };
          }
        }
      } else {
        outside.push(p);
      }
    }
    for (const feature of states.values()) {
      feature.sharePct = totalTivM > 0 ? (feature.tivM / totalTivM) * 100 : 0;
      feature.point = { ...feature.point, tivM: feature.tivM, locationCount: feature.locationCount };
    }
    return { stateFeatures: [...states.values()], countyFeatures: counties, outsidePoints: outside };
  }, [mergedPoints, totalTivM]);

  const painted = grain === 'county' ? countyFeatures : stateFeatures;
  // Same stops paint the fills and the legend. At state zoom that is the
  // rolled-up state totals. Outside-US circles use this ramp too, and fall
  // back to their own values only when nothing is painted on the tiles.
  const rampStops = useMemo(() => {
    const paintedValues = painted.map((f) => f.tivM).filter((v) => v > 0);
    if (paintedValues.length > 0) return quantileStops(paintedValues);
    return quantileStops(outsidePoints.map((p) => p.tivM).filter((v) => v > 0));
  }, [painted, outsidePoints]);

  const paintedRef = useRef(painted);
  paintedRef.current = painted;
  const rampRef = useRef(rampStops);
  rampRef.current = rampStops;
  const outsideRef = useRef(outsidePoints);
  outsideRef.current = outsidePoints;
  const stateIdsRef = useRef<Set<string>>(new Set());
  const countyIdsRef = useRef<Set<string>>(new Set());

  const fitToPoints = (map: mapboxgl.Map, pts: ExposureMapPoint[]) => {
    const located = pts.filter((p) => Number.isFinite(p.lon) && Number.isFinite(p.lat));
    if (!located.length) return;
    if (located.length === 1) {
      map.easeTo({ center: [located[0]!.lon, located[0]!.lat], zoom: 5.6, duration: 450 });
      return;
    }
    const bounds = new mapboxgl.LngLatBounds();
    for (const p of located) bounds.extend([p.lon, p.lat]);
    map.fitBounds(bounds, {
      padding: { top: 44, bottom: 54, left: 48, right: 48 },
      maxZoom: 6.2,
      duration: 450,
    });
  };

  useEffect(() => {
    if (!hasToken || !containerRef.current || mapRef.current) return;
    mapboxgl.accessToken = TOKEN;
    let map: mapboxgl.Map;
    try {
      map = new mapboxgl.Map({
        container: containerRef.current,
        style: 'mapbox://styles/mapbox/light-v11',
        center: [-97, 38],
        zoom: 3.6,
        minZoom: 2,
        maxZoom: 12,
        projection: 'mercator',
      });
    } catch {
      return;
    }
    try {
      map.setProjection('mercator');
    } catch {
      /* older versions error harmlessly */
    }
    map.addControl(new mapboxgl.NavigationControl({ showCompass: false }), 'top-right');
    map.addControl(new mapboxgl.ScaleControl({ unit: 'imperial' }), 'bottom-left');

    map.on('load', () => {
      // Slot the choropleth under the first symbol layer so light-v11
      // place names stay visible above the fills and boundaries.
      const labelAnchor = map.getStyle()?.layers?.find((l) => l.type === 'symbol')?.id;
      const addChoropleth = (layer: mapboxgl.AnyLayer) => {
        if (labelAnchor && map.getLayer(labelAnchor)) map.addLayer(layer, labelAnchor);
        else map.addLayer(layer);
      };
      map.addSource(STATE_TILESET.src, {
        type: 'vector',
        url: STATE_TILESET.url,
        promoteId: { [STATE_TILESET.layer]: STATE_TILESET.keyField },
      });
      addChoropleth({
        id: STATE_FILL,
        type: 'fill',
        source: STATE_TILESET.src,
        'source-layer': STATE_TILESET.layer,
        minzoom: STATE_ENV[0],
        maxzoom: STATE_ENV[1],
        paint: {
          'fill-color': ['coalesce', ['feature-state', 'fill'], NO_DATA_COLOR],
          'fill-opacity': ['case', ['boolean', ['feature-state', 'hasData'], false], 0.8, 0.04],
        },
      });
      map.addSource(COUNTY_TILESET.src, {
        type: 'vector',
        url: COUNTY_TILESET.url,
        promoteId: { [COUNTY_TILESET.layer]: COUNTY_TILESET.keyField },
      });
      addChoropleth({
        id: COUNTY_FILL,
        type: 'fill',
        source: COUNTY_TILESET.src,
        'source-layer': COUNTY_TILESET.layer,
        minzoom: COUNTY_ENV[0],
        maxzoom: COUNTY_ENV[1],
        paint: {
          'fill-color': ['coalesce', ['feature-state', 'fill'], NO_DATA_COLOR],
          'fill-opacity': ['case', ['boolean', ['feature-state', 'hasData'], false], 0.8, 0.04],
        },
      });
      addChoropleth({
        id: COUNTY_LINE,
        type: 'line',
        source: COUNTY_TILESET.src,
        'source-layer': COUNTY_TILESET.layer,
        minzoom: 0,
        maxzoom: COUNTY_ENV[1],
        paint: {
          'line-color': '#2c3a52',
          'line-width': 0.3,
          'line-opacity': countyLineOpacityExpression(COUNTY_THRESHOLD),
        },
      });
      addChoropleth({
        id: STATE_LINE_CASING,
        type: 'line',
        source: STATE_TILESET.src,
        'source-layer': STATE_TILESET.layer,
        minzoom: COUNTY_THRESHOLD,
        maxzoom: COUNTY_ENV[1],
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: {
          'line-color': '#ffffff',
          'line-width': ['interpolate', ['linear'], ['zoom'], COUNTY_THRESHOLD, 2.4, 7, 3.2, 10, 4.2],
          'line-opacity': 0.95,
        },
      });
      addChoropleth({
        id: STATE_LINE,
        type: 'line',
        source: STATE_TILESET.src,
        'source-layer': STATE_TILESET.layer,
        minzoom: STATE_ENV[0],
        maxzoom: COUNTY_ENV[1],
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: {
          'line-color': '#000000',
          'line-width': [
            'interpolate',
            ['linear'],
            ['zoom'],
            2, 0.7,
            COUNTY_THRESHOLD - 0.01, 0.9,
            COUNTY_THRESHOLD, 1.45,
            7, 2.05,
            10, 2.7,
          ],
          'line-opacity': 1,
        },
      });

      const bg = map.getStyle()?.layers?.find((l) => l.type === 'background') as
        | { paint?: Record<string, unknown> }
        | undefined;
      const landRaw = bg?.paint?.['background-color'];
      const land = typeof landRaw === 'string' ? landRaw : BAR_FALLBACK_LAND;
      const barColor = [
        'case',
        ['boolean', ['feature-state', 'hasData'], false],
        ['coalesce', ['feature-state', 'fill'], NO_DATA_COLOR],
        land,
      ] as mapboxgl.ExpressionSpecification;
      for (const [id, tiles, env, heightStops] of [
        [STATE_BARS, STATE_TILESET, STATE_ENV, STATE_BAR_HEIGHT_STOPS],
        [COUNTY_BARS, COUNTY_TILESET, COUNTY_ENV, COUNTY_BAR_HEIGHT_STOPS],
      ] as const) {
        addChoropleth({
          id,
          type: 'fill-extrusion',
          source: tiles.src,
          'source-layer': tiles.layer,
          minzoom: env[0],
          maxzoom: env[1],
          layout: { visibility: 'none' },
          paint: {
            'fill-extrusion-color': barColor,
            'fill-extrusion-height': barHeightExpression(heightStops),
            'fill-extrusion-base': 0,
            'fill-extrusion-opacity': 0.84,
            'fill-extrusion-vertical-gradient': true,
          },
        });
      }

      map.addSource(OUTSIDE_US, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${OUTSIDE_US}-circles`,
        type: 'circle',
        source: OUTSIDE_US,
        paint: {
          'circle-radius': ['get', 'radius'],
          'circle-color': ['get', 'fill'],
          'circle-opacity': 0.9,
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 1.5,
        },
      });
      map.addLayer({
        id: `${OUTSIDE_US}-labels`,
        type: 'symbol',
        source: OUTSIDE_US,
        layout: {
          'text-field': ['get', 'name'],
          'text-font': ['DIN Pro Medium', 'Arial Unicode MS Regular'],
          'text-size': 11,
          'text-variable-anchor': ['top', 'bottom', 'left', 'right'],
          'text-radial-offset': 0.8,
          'text-allow-overlap': false,
          'text-ignore-placement': false,
          'text-optional': true,
          'text-padding': 4,
        },
        paint: {
          'text-color': '#0f172a',
          'text-halo-color': '#ffffff',
          'text-halo-width': 1.4,
        },
      });

      setMapReady(true);
    });

    const onZoom = () => setGrain(levelForZoom(map.getZoom()));
    map.on('zoomend', onZoom);
    map.on('moveend', onZoom);

    const resizeObserver = new ResizeObserver(() => {
      try {
        map.resize();
      } catch {
        /* map removed */
      }
    });
    if (containerRef.current) resizeObserver.observe(containerRef.current);
    mapRef.current = map;

    return () => {
      resizeObserver.disconnect();
      map.remove();
      mapRef.current = null;
      setMapReady(false);
      stateIdsRef.current.clear();
      countyIdsRef.current.clear();
    };
  }, [hasToken]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const targetIsCounty = grain === 'county';
    const targetSrc = targetIsCounty ? COUNTY_TILESET : STATE_TILESET;
    const targetIds = targetIsCounty ? countyIdsRef : stateIdsRef;
    const otherIds = targetIsCounty ? stateIdsRef : countyIdsRef;
    const otherSrc = targetIsCounty ? STATE_TILESET : COUNTY_TILESET;
    for (const id of otherIds.current) {
      map.removeFeatureState({ source: otherSrc.src, sourceLayer: otherSrc.layer, id });
    }
    otherIds.current.clear();

    let maxAbs = 0;
    for (const f of painted) {
      if (Number.isFinite(f.tivM)) maxAbs = Math.max(maxAbs, Math.abs(f.tivM));
    }
    const desired = new Set<string>();
    for (const f of painted) {
      desired.add(f.tileId);
      map.setFeatureState(
        { source: targetSrc.src, sourceLayer: targetSrc.layer, id: f.tileId },
        {
          fill: colorForValue(f.tivM, rampStops),
          hasData: true,
          bar: maxAbs > 0 ? Math.abs(f.tivM) / maxAbs : 0,
        },
      );
    }
    for (const id of targetIds.current) {
      if (!desired.has(id)) {
        map.removeFeatureState({ source: targetSrc.src, sourceLayer: targetSrc.layer, id });
      }
    }
    targetIds.current = desired;

    const src = map.getSource(OUTSIDE_US) as mapboxgl.GeoJSONSource | undefined;
    const maxOutside = Math.max(...outsidePoints.map((p) => p.tivM), 1);
    src?.setData({
      type: 'FeatureCollection',
      features: outsidePoints.map((p) => ({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [p.lon, p.lat] },
        properties: {
          geographyId: p.geographyId,
          name: p.name.split(',')[0] ?? p.name,
          fill: colorForValue(p.tivM, rampStops),
          radius: 5.5 + 8.5 * Math.sqrt(Math.max(p.tivM, 0) / maxOutside),
        },
      })),
    });
  }, [mapReady, grain, painted, rampStops, outsidePoints]);

  const pointsSignature = useMemo(
    () => mergedPoints.map((p) => `${p.geographyId}:${p.lon}:${p.lat}`).join('|'),
    [mergedPoints],
  );
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    fitToPoints(map, mergedPoints);
  }, [mapReady, pointsSignature]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const byTile = new Map(paintedRef.current.map((f) => [f.tileId, f]));
    const outsideById = new Map(outsideRef.current.map((p) => [p.geographyId, p]));

    const onMove = (e: mapboxgl.MapMouseEvent) => {
      const outsideHits = map.queryRenderedFeatures(e.point, { layers: [`${OUTSIDE_US}-circles`] });
      const outsideId = outsideHits[0]?.properties?.geographyId;
      if (outsideId && outsideById.has(String(outsideId))) {
        const p = outsideById.get(String(outsideId))!;
        setHover({
          feature: {
            geographyId: p.geographyId,
            name: p.name,
            level: placeLevel(p.geographyId),
            tileId: p.geographyId,
            tivM: p.tivM,
            locationCount: p.locationCount ?? 0,
            sharePct: p.shareOfPortfolioPct ?? (totalTivM > 0 ? (p.tivM / totalTivM) * 100 : 0),
            perils: p.perils ?? [],
            programmeCount: p.programmeCount,
            point: p,
          },
          x: e.point.x,
          y: e.point.y,
        });
        map.getCanvas().style.cursor = 'pointer';
        return;
      }
      const isCounty = map.getZoom() >= COUNTY_THRESHOLD;
      const feats = map.queryRenderedFeatures(e.point, { layers: [isCounty ? COUNTY_FILL : STATE_FILL] });
      const props = feats[0]?.properties as Record<string, unknown> | undefined;
      const gid = isCounty
        ? countyGeographyIdFromGeoid(props?.GEOID as string | undefined)
        : stateGeographyIdFromFips(props?.STATE as string | undefined);
      const tileId = isCounty ? String(props?.GEOID ?? '').padStart(5, '0') : String(props?.STATE ?? '').padStart(2, '0');
      const match = gid ? byTile.get(tileId) : undefined;
      if (match) {
        setHover({ feature: match, x: e.point.x, y: e.point.y });
        map.getCanvas().style.cursor = 'pointer';
        return;
      }
      setHover(null);
      map.getCanvas().style.cursor = '';
    };
    const onLeave = () => {
      setHover(null);
      map.getCanvas().style.cursor = '';
    };
    const onClick = (e: mapboxgl.MapMouseEvent) => {
      const outsideHits = map.queryRenderedFeatures(e.point, { layers: [`${OUTSIDE_US}-circles`] });
      const outsideId = outsideHits[0]?.properties?.geographyId;
      if (outsideId && outsideById.has(String(outsideId))) {
        onSelectRef.current?.(outsideById.get(String(outsideId))!);
        return;
      }
      const isCounty = map.getZoom() >= COUNTY_THRESHOLD;
      const feats = map.queryRenderedFeatures(e.point, { layers: [isCounty ? COUNTY_FILL : STATE_FILL] });
      const props = feats[0]?.properties as Record<string, unknown> | undefined;
      const tileId = isCounty ? String(props?.GEOID ?? '').padStart(5, '0') : String(props?.STATE ?? '').padStart(2, '0');
      const match = byTile.get(tileId);
      if (match) onSelectRef.current?.(match.point);
    };
    map.on('mousemove', onMove);
    map.on('mouseleave', onLeave);
    map.on('click', onClick);
    return () => {
      map.off('mousemove', onMove);
      map.off('mouseleave', onLeave);
      map.off('click', onClick);
    };
  }, [mapReady, totalTivM, painted]);

  const zoneLabel = mergedPoints.length === 1 ? 'zone' : 'zones';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
          {title} ({mergedPoints.length} {zoneLabel})
        </span>
        {hasToken && (
          <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Zoom-level: <strong>{grain}</strong>
          </span>
        )}
      </div>
      <div
        role="img"
        aria-label={title}
        style={{
          position: 'relative',
          height,
          borderRadius: 8,
          border: '1px solid #cbd5e1',
          background: '#e8eef5',
          overflow: 'hidden',
        }}
        onMouseLeave={() => setHover(null)}
      >
        {hasToken ? (
          <div ref={containerRef} style={{ position: 'absolute', inset: 0 }} />
        ) : (
          <div style={{ padding: 12, overflow: 'auto', height: '100%' }}>
            <div
              style={{
                background: '#fff7ed',
                border: '1px solid #f59e0b',
                color: '#9a3412',
                padding: 8,
                borderRadius: 4,
                fontSize: '0.8rem',
                marginBottom: 10,
              }}
            >
              <strong>VITE_MAPBOX_TOKEN is not configured.</strong> Showing the same data as a table so the
              workflow stays usable.
            </div>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.85rem' }}>
              <thead>
                <tr style={{ textAlign: 'left', borderBottom: '1px solid #e2e8f0' }}>
                  <th style={{ padding: '4px 8px' }}>Geography</th>
                  <th style={{ padding: '4px 8px', textAlign: 'right' }}>TIV</th>
                  <th style={{ padding: '4px 8px', textAlign: 'right' }}>Locations</th>
                </tr>
              </thead>
              <tbody>
                {mergedPoints.map((p) => (
                  <tr key={p.geographyId} style={{ background: p.geographyId === selectedGeoId ? '#e0ecff' : undefined }}>
                    <td style={{ padding: '4px 8px' }}>{p.name}</td>
                    <td style={{ padding: '4px 8px', textAlign: 'right' }}>{formatTivShort(p.tivM, currency)}</td>
                    <td style={{ padding: '4px 8px', textAlign: 'right' }}>{fmtNum(p.locationCount ?? 0, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {hover && (
          <div
            style={{
              position: 'absolute',
              left: Math.min(Math.max(hover.x + 14, 8), Math.max(8, (containerRef.current?.clientWidth ?? 520) - 250)),
              top: Math.min(Math.max(hover.y + 14, 8), Math.max(8, height - 150)),
              background: 'rgba(255,255,255,0.97)',
              border: '1px solid #cbd5e1',
              borderRadius: 6,
              padding: '8px 10px',
              fontSize: '0.78rem',
              maxWidth: 280,
              boxShadow: '0 4px 10px rgba(15, 23, 42, 0.14)',
              pointerEvents: 'none',
              zIndex: 5,
              lineHeight: 1.4,
              color: '#0f172a',
            }}
          >
            <div style={{ fontWeight: 600 }}>{hover.feature.name}</div>
            <div style={{ color: '#64748b', fontSize: '0.72rem', marginBottom: 6 }}>
              {hover.feature.level} · {currency}
            </div>
            <div style={{ background: '#f3f7fc', border: '1px solid #3f80c5', borderRadius: 4, padding: '5px 7px' }}>
              <div style={{ fontSize: '0.66rem', fontWeight: 700, letterSpacing: '0.05em', textTransform: 'uppercase', color: '#173762' }}>
                TIV
              </div>
              <div style={{ fontWeight: 700 }}>{formatTivShort(hover.feature.tivM, currency)}</div>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 4, marginTop: 6, fontSize: 11 }}>
              <span>Share</span>
              <strong>{hover.feature.sharePct.toFixed(1)}%</strong>
              <span>Locations</span>
              <strong>{fmtNum(hover.feature.locationCount, 0)}</strong>
              {hover.feature.perils.length > 0 && (
                <>
                  <span>Perils</span>
                  <strong>{hover.feature.perils.join(', ')}</strong>
                </>
              )}
            </div>
          </div>
        )}

        {rampStops.length > 0 && (
          <div
            style={{
              position: 'absolute',
              left: 10,
              bottom: 28,
              background: 'rgba(255, 255, 255, 0.95)',
              border: '1px solid #cbd5e1',
              borderRadius: 6,
              padding: '6px 9px',
              boxShadow: '0 2px 6px rgba(15, 23, 42, 0.1)',
              color: '#0f172a',
              fontSize: 11,
              zIndex: 5,
            }}
          >
            <div style={{ fontWeight: 700, fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.05em', color: '#475569', marginBottom: 4 }}>
              TIV Scale ({currency})
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {rampStops.map((s, idx) => (
                <span key={idx} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <span style={{ width: 11, height: 11, borderRadius: 2, background: s.color, border: '1px solid rgba(15,23,42,0.18)', display: 'inline-block' }} />
                  <span>{s.value >= 1000 ? fmtMoneyB(s.value / 1000, 1) : fmtMoneyM(s.value, 0)}</span>
                </span>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
