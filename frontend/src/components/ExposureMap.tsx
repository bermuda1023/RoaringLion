import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import * as maplibregl from 'maplibre-gl';
import type { Map as MlMap } from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';

// MapLibre v6 looks for its worker beside the library module. Vite folds that
// module into the app chunk, so the sibling URL 404s and the map stays blank.
// Point at the worker file Vite actually emits, once, before any Map is created.
maplibregl.setWorkerUrl(maplibreWorkerUrl);
import { useEffect, useMemo, useRef, useState } from 'react';
import { feature as topoToGeo } from 'topojson-client';
import type { Topology } from 'topojson-specification';
import usStatesTopo from 'us-atlas/states-10m.json';
import {
  colorForValue,
  NO_DATA_COLOR,
  quantileStops,
  SELECTED_OUTLINE,
} from '../utils/exposureColorRamp';
import { fmtMoneyB, fmtMoneyM, fmtNum } from '../utils/format';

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

type ViewportKey = 'FIT' | 'US' | 'EU' | 'APAC' | 'WORLD';

const VIEWPORT_BOUNDS: Record<Exclude<ViewportKey, 'FIT'>, [[number, number], [number, number]]> = {
  US: [
    [-125.5, 24.0],
    [-66.5, 49.5],
  ],
  EU: [
    [-11.0, 42.5],
    [22.0, 60.5],
  ],
  APAC: [
    [113.0, -39.0],
    [156.0, 45.5],
  ],
  WORLD: [
    [-130.0, -38.0],
    [155.0, 60.0],
  ],
};

// Free, tokenless Carto Positron GL basemap — matches PerilVista's Mapbox light-v11 cartography
const CARTO_POSITRON_STYLE = 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json';

// FIPS state code -> USPS postal code (mirrors ExposureEclipse fipsToUsps.ts)
const FIPS_TO_USPS: Record<string, string> = {
  '01': 'AL', '02': 'AK', '04': 'AZ', '05': 'AR', '06': 'CA',
  '08': 'CO', '09': 'CT', '10': 'DE', '11': 'DC', '12': 'FL',
  '13': 'GA', '15': 'HI', '16': 'ID', '17': 'IL', '18': 'IN',
  '19': 'IA', '20': 'KS', '21': 'KY', '22': 'LA', '23': 'ME',
  '24': 'MD', '25': 'MA', '26': 'MI', '27': 'MN', '28': 'MS',
  '29': 'MO', '30': 'MT', '31': 'NE', '32': 'NV', '33': 'NH',
  '34': 'NJ', '35': 'NM', '36': 'NY', '37': 'NC', '38': 'ND',
  '39': 'OH', '40': 'OK', '41': 'OR', '42': 'PA', '44': 'RI',
  '45': 'SC', '46': 'SD', '47': 'TN', '48': 'TX', '49': 'UT',
  '50': 'VT', '51': 'VA', '53': 'WA', '54': 'WV', '55': 'WI',
  '56': 'WY',
};

const STATE_SRC = 'rl-us-states';
const ZONE_SRC = 'rl-exposure-zones';

interface HoverInfo {
  title: string;
  subtitle: string;
  tivM: number;
  locationCount?: number;
  sharePct?: number;
  programmeCount?: number;
  perils: string[];
  x: number;
  y: number;
}

function formatTivShort(tivM: number, currency: string): string {
  const num = tivM >= 1000 ? fmtMoneyB(tivM / 1000, 2) : fmtMoneyM(tivM, 1);
  return currency === 'USD' ? num : `${currency} ${num.replace(/^\$/, '')}`;
}

function hasWebGLSupport(): boolean {
  if (typeof window === 'undefined' || typeof document === 'undefined') return false;
  if (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent || '')) return false;
  try {
    const canvas = document.createElement('canvas');
    const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
    return Boolean(gl);
  } catch {
    return false;
  }
}

// Decode the bundled 1:10m US state boundaries once per session
let cachedStatesGeo: GeoJSON.FeatureCollection | null = null;
function getUsStatesGeoJson(): GeoJSON.FeatureCollection {
  if (cachedStatesGeo) return cachedStatesGeo;
  const topo = usStatesTopo as unknown as Topology;
  const fc = topoToGeo(topo, topo.objects.states as Parameters<typeof topoToGeo>[1]) as unknown as GeoJSON.FeatureCollection;
  cachedStatesGeo = fc;
  return fc;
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
  const mapRef = useRef<MlMap | null>(null);
  const [mapReady, setMapReady] = useState(false);
  const [activeViewport, setActiveViewport] = useState<ViewportKey>('FIT');
  const [hoverInfo, setHoverInfo] = useState<HoverInfo | null>(null);
  const onSelectRef = useRef(onSelectGeo);
  onSelectRef.current = onSelectGeo;
  const currencyRef = useRef(currency);
  currencyRef.current = currency;

  // Deduplicate multi-peril rows at the same geographyId (MAX_ACROSS_PERILS_AT_VIEW_GRAIN)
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

  // Aggregate US points to state level for the PerilVista choropleth fill
  const stateSummaryByUsps = useMemo(() => {
    const map = new Map<
      string,
      { usps: string; tivM: number; locationCount: number; programmeCount: number; perils: Set<string> }
    >();
    for (const p of mergedPoints) {
      if (p.country !== 'US') continue;
      const usps = p.region?.startsWith('US-') ? p.region.slice(3, 5) : p.geographyId.slice(3, 5);
      if (!usps || usps.length !== 2) continue;
      const cur = map.get(usps) ?? {
        usps,
        tivM: 0,
        locationCount: 0,
        programmeCount: 0,
        perils: new Set<string>(),
      };
      cur.tivM += p.tivM;
      cur.locationCount += p.locationCount ?? 0;
      cur.programmeCount = Math.max(cur.programmeCount, p.programmeCount ?? 1);
      for (const peril of p.perils ?? []) cur.perils.add(peril);
      map.set(usps, cur);
    }
    return map;
  }, [mergedPoints]);

  const stops = useMemo(() => {
    const vals = mergedPoints.map((p) => p.tivM).filter((v) => v > 0);
    return quantileStops(vals);
  }, [mergedPoints]);

  const stateStops = useMemo(() => {
    const vals = [...stateSummaryByUsps.values()].map((s) => s.tivM).filter((v) => v > 0);
    return quantileStops(vals);
  }, [stateSummaryByUsps]);

  const statesFeatureCollection = useMemo<GeoJSON.FeatureCollection>(() => {
    const base = getUsStatesGeoJson();
    return {
      type: 'FeatureCollection',
      features: base.features.map((f) => {
        const fips = String(f.id ?? '').padStart(2, '0');
        const usps = FIPS_TO_USPS[fips] ?? '';
        const st = usps ? stateSummaryByUsps.get(usps) : undefined;
        const hasData = Boolean(st && st.tivM > 0);
        const fill = hasData ? colorForValue(st!.tivM, stateStops) : NO_DATA_COLOR;
        const sharePct = hasData && totalTivM > 0 ? (st!.tivM / totalTivM) * 100 : 0;
        return {
          ...f,
          properties: {
            ...(f.properties ?? {}),
            usps,
            hasData,
            fill,
            tivM: st ? Number(st.tivM.toFixed(2)) : 0,
            locationCount: st?.locationCount ?? 0,
            programmeCount: st?.programmeCount ?? 0,
            sharePct: Number(sharePct.toFixed(1)),
            perils: st ? [...st.perils].sort().join(', ') : '',
          },
        };
      }),
    };
  }, [stateSummaryByUsps, stateStops, totalTivM]);

  const zonesFeatureCollection = useMemo<GeoJSON.FeatureCollection>(() => {
    const maxTiv = Math.max(...mergedPoints.map((p) => p.tivM), 1);
    return {
      type: 'FeatureCollection',
      features: mergedPoints.map((p) => {
        const fill = colorForValue(p.tivM, stops);
        const sharePct =
          p.shareOfPortfolioPct !== undefined
            ? p.shareOfPortfolioPct
            : totalTivM > 0
              ? (p.tivM / totalTivM) * 100
              : 0;
        const radius = 5.5 + 8.5 * Math.sqrt(Math.max(p.tivM, 0) / maxTiv);
        return {
          type: 'Feature',
          geometry: { type: 'Point', coordinates: [p.lon, p.lat] },
          properties: {
            geographyId: p.geographyId,
            name: p.name,
            shortLabel: p.name.split(',')[0] ?? p.name,
            country: p.country,
            region: p.region,
            tivM: Number(p.tivM.toFixed(2)),
            locationCount: p.locationCount ?? 0,
            programmeCount: p.programmeCount ?? 0,
            sharePct: Number(sharePct.toFixed(1)),
            perils: (p.perils ?? []).join(', '),
            fill,
            radius: Number(radius.toFixed(2)),
            selected: p.geographyId === selectedGeoId,
          },
        };
      }),
    };
  }, [mergedPoints, stops, totalTivM, selectedGeoId]);

  const pointById = useMemo(
    () => new Map(mergedPoints.map((p) => [p.geographyId, p])),
    [mergedPoints],
  );
  const pointByIdRef = useRef(pointById);
  pointByIdRef.current = pointById;

  const fitMapToPoints = (map: MlMap, pts: ExposureMapPoint[], animate = true) => {
    if (!pts.length) return;
    if (pts.length === 1) {
      map.easeTo({
        center: [pts[0]!.lon, pts[0]!.lat],
        zoom: 5.5,
        duration: animate ? 450 : 0,
      });
      return;
    }
    const bounds = new maplibregl.LngLatBounds();
    for (const p of pts) bounds.extend([p.lon, p.lat]);
    map.fitBounds(bounds, {
      padding: { top: 44, bottom: 54, left: 48, right: 48 },
      maxZoom: 6.2,
      duration: animate ? 450 : 0,
    });
  };

  // Initialize MapLibre GL map once
  useEffect(() => {
    if (!containerRef.current || mapRef.current || !hasWebGLSupport()) return;

    let map: MlMap;
    try {
      map = new maplibregl.Map({
        container: containerRef.current,
        style: CARTO_POSITRON_STYLE,
        center: [-96, 37.5],
        zoom: 3.4,
        minZoom: 1.3,
        maxZoom: 11,
        attributionControl: { compact: true },
      });
    } catch {
      return;
    }

    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
    map.addControl(new maplibregl.ScaleControl({ unit: 'imperial' }), 'bottom-right');
    mapRef.current = map;

    map.on('load', () => {
      // Place choropleth fills under basemap place labels so city/country names remain crisp
      const firstSymbolId = map
        .getStyle()
        ?.layers?.find((l) => l.type === 'symbol')?.id;

      map.addSource(STATE_SRC, {
        type: 'geojson',
        data: statesFeatureCollection,
      });
      map.addLayer(
        {
          id: 'rl-state-fill',
          type: 'fill',
          source: STATE_SRC,
          paint: {
            'fill-color': ['get', 'fill'],
            'fill-opacity': ['case', ['boolean', ['get', 'hasData'], false], 0.72, 0.04],
          },
        },
        firstSymbolId,
      );
      map.addLayer(
        {
          id: 'rl-state-line-casing',
          type: 'line',
          source: STATE_SRC,
          layout: { 'line-join': 'round', 'line-cap': 'round' },
          paint: {
            'line-color': '#ffffff',
            'line-width': ['interpolate', ['linear'], ['zoom'], 2, 1.4, 6, 2.6],
            'line-opacity': ['case', ['boolean', ['get', 'hasData'], false], 0.9, 0.25],
          },
        },
        firstSymbolId,
      );
      map.addLayer(
        {
          id: 'rl-state-line',
          type: 'line',
          source: STATE_SRC,
          layout: { 'line-join': 'round', 'line-cap': 'round' },
          paint: {
            'line-color': '#1e293b',
            'line-width': ['interpolate', ['linear'], ['zoom'], 2, 0.65, 6, 1.35],
            'line-opacity': ['case', ['boolean', ['get', 'hasData'], false], 0.88, 0.28],
          },
        },
        firstSymbolId,
      );

      // Exposure zone markers + WebGL collision-avoiding labels
      map.addSource(ZONE_SRC, {
        type: 'geojson',
        data: zonesFeatureCollection,
      });
      map.addLayer({
        id: 'rl-zone-halo',
        type: 'circle',
        source: ZONE_SRC,
        paint: {
          'circle-radius': ['+', ['get', 'radius'], 4],
          'circle-color': SELECTED_OUTLINE,
          'circle-opacity': ['case', ['boolean', ['get', 'selected'], false], 0.28, 0.0],
        },
      });
      map.addLayer({
        id: 'rl-zone-circles',
        type: 'circle',
        source: ZONE_SRC,
        paint: {
          'circle-radius': [
            'interpolate',
            ['linear'],
            ['zoom'],
            2,
            ['*', ['get', 'radius'], 0.65],
            5,
            ['get', 'radius'],
            8,
            ['*', ['get', 'radius'], 1.25],
          ],
          'circle-color': ['get', 'fill'],
          'circle-opacity': 0.9,
          'circle-stroke-color': [
            'case',
            ['boolean', ['get', 'selected'], false],
            SELECTED_OUTLINE,
            '#ffffff',
          ],
          'circle-stroke-width': ['case', ['boolean', ['get', 'selected'], false], 2.4, 1.5],
        },
      });
      map.addLayer({
        id: 'rl-zone-labels',
        type: 'symbol',
        source: ZONE_SRC,
        layout: {
          'text-field': ['get', 'shortLabel'],
          'text-font': ['Montserrat SemiBold', 'Open Sans Bold'],
          'text-size': ['interpolate', ['linear'], ['zoom'], 2, 10, 6, 11.5],
          'text-variable-anchor': ['top', 'bottom', 'left', 'right'],
          'text-radial-offset': 0.9,
          'text-justify': 'auto',
          'text-allow-overlap': false,
          'text-ignore-placement': false,
          'text-optional': true,
          'text-padding': 6,
          'symbol-sort-key': ['-', ['get', 'tivM']],
        },
        paint: {
          'text-color': '#0f172a',
          'text-halo-color': 'rgba(255, 255, 255, 0.96)',
          'text-halo-width': 1.8,
        },
      });

      // Hover & click interactions (zone circles take priority over state polygons)
      map.on('mousemove', (e) => {
        const zoneHits = map.queryRenderedFeatures(e.point, { layers: ['rl-zone-circles'] });
        if (zoneHits.length > 0) {
          const props = zoneHits[0]!.properties ?? {};
          map.getCanvas().style.cursor = 'pointer';
          setHoverInfo({
            title: String(props.name ?? props.geographyId ?? ''),
            subtitle: `Exposure Zone · ${currencyRef.current}`,
            tivM: Number(props.tivM ?? 0),
            locationCount: Number(props.locationCount ?? 0) || undefined,
            sharePct: Number(props.sharePct ?? 0),
            programmeCount: Number(props.programmeCount ?? 0) || undefined,
            perils: String(props.perils ?? '')
              .split(',')
              .map((s) => s.trim())
              .filter(Boolean),
            x: e.point.x,
            y: e.point.y,
          });
          return;
        }
        const stateHits = map.queryRenderedFeatures(e.point, { layers: ['rl-state-fill'] });
        if (stateHits.length > 0 && stateHits[0]!.properties?.hasData) {
          const props = stateHits[0]!.properties ?? {};
          map.getCanvas().style.cursor = 'pointer';
          setHoverInfo({
            title: `${String(props.name ?? props.usps)} (${String(props.usps)})`,
            subtitle: `State Rollup · ${currencyRef.current}`,
            tivM: Number(props.tivM ?? 0),
            locationCount: Number(props.locationCount ?? 0) || undefined,
            sharePct: Number(props.sharePct ?? 0),
            programmeCount: Number(props.programmeCount ?? 0) || undefined,
            perils: String(props.perils ?? '')
              .split(',')
              .map((s) => s.trim())
              .filter(Boolean),
            x: e.point.x,
            y: e.point.y,
          });
          return;
        }
        map.getCanvas().style.cursor = '';
        setHoverInfo(null);
      });

      map.on('mouseleave', 'rl-zone-circles', () => {
        map.getCanvas().style.cursor = '';
      });

      map.on('click', 'rl-zone-circles', (e) => {
        const gid = e.features?.[0]?.properties?.geographyId;
        if (gid && onSelectRef.current) {
          const match = pointByIdRef.current.get(String(gid));
          if (match) onSelectRef.current(match);
        }
      });

      setMapReady(true);
    });

    const onResize = () => map.resize();
    window.addEventListener('resize', onResize);

    return () => {
      window.removeEventListener('resize', onResize);
      setMapReady(false);
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Push updated GeoJSON sources whenever points / selection change
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const stateSrc = map.getSource(STATE_SRC) as maplibregl.GeoJSONSource | undefined;
    const zoneSrc = map.getSource(ZONE_SRC) as maplibregl.GeoJSONSource | undefined;
    stateSrc?.setData(statesFeatureCollection);
    zoneSrc?.setData(zonesFeatureCollection);
  }, [mapReady, statesFeatureCollection, zonesFeatureCollection]);

  // Refit map when points change and viewport is on FIT
  const pointsSignature = useMemo(
    () => mergedPoints.map((p) => p.geographyId).join('|'),
    [mergedPoints],
  );
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady || activeViewport !== 'FIT' || !mergedPoints.length) return;
    fitMapToPoints(map, mergedPoints, true);
  }, [mapReady, pointsSignature, activeViewport]);

  const handleViewportClick = (vp: ViewportKey) => {
    setActiveViewport(vp);
    const map = mapRef.current;
    if (!map || !mapReady) return;
    if (vp === 'FIT') {
      fitMapToPoints(map, mergedPoints, true);
    } else {
      map.fitBounds(VIEWPORT_BOUNDS[vp], { padding: 28, duration: 450 });
    }
  };

  const legendStops = stateStops.length > 0 ? stateStops : stops;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
          {title} ({mergedPoints.length} {mergedPoints.length === 1 ? 'zone' : 'zones'})
        </span>
        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
          {(
            [
              ['FIT', 'Fit Exposure'],
              ['US', 'US'],
              ['EU', 'Europe'],
              ['APAC', 'Japan & ANZ'],
              ['WORLD', 'Global'],
            ] as [ViewportKey, string][]
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={`btn btn-sm ${activeViewport === k ? '' : 'btn-ghost'}`}
              style={{ padding: '3px 8px', fontSize: 11 }}
              onClick={() => handleViewportClick(k)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div
        style={{
          position: 'relative',
          height,
          borderRadius: 8,
          border: '1px solid #cbd5e1',
          background: '#e8eef5',
          overflow: 'hidden',
        }}
        onMouseLeave={() => setHoverInfo(null)}
      >
        <div
          ref={containerRef}
          role="img"
          aria-label={title}
          style={{ width: '100%', height: '100%' }}
        />

        {/* PerilVista-style floating white hover tooltip */}
        {hoverInfo && (
          <div
            style={{
              position: 'absolute',
              left: Math.min(
                Math.max(hoverInfo.x + 14, 10),
                Math.max(10, (containerRef.current?.clientWidth ?? 520) - 240),
              ),
              top: Math.min(
                Math.max(hoverInfo.y - 12, 10),
                Math.max(10, height - 165),
              ),
              background: 'rgba(255, 255, 255, 0.97)',
              border: '1px solid #cbd5e1',
              borderRadius: 6,
              padding: '8px 10px',
              fontSize: 12,
              minWidth: 195,
              maxWidth: 280,
              boxShadow: '0 4px 10px rgba(15, 23, 42, 0.14)',
              color: '#0f172a',
              pointerEvents: 'none',
              zIndex: 10,
              lineHeight: 1.4,
            }}
          >
            <div style={{ fontWeight: 700, color: '#0f172a' }}>{hoverInfo.title}</div>
            <div style={{ fontSize: 11, color: '#64748b', marginBottom: 6 }}>{hoverInfo.subtitle}</div>
            <div
              style={{
                background: '#f3f7fc',
                border: '1px solid #3f80c5',
                borderRadius: 4,
                padding: '5px 7px',
                marginBottom: 6,
              }}
            >
              <div style={{ fontSize: 10, fontWeight: 700, color: '#173762', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
                Exposed TIV
              </div>
              <div style={{ fontSize: 14, fontWeight: 700, color: '#0f172a' }}>
                {formatTivShort(hoverInfo.tivM, currency)}
              </div>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 4, fontSize: 11, color: '#334155' }}>
              {hoverInfo.sharePct !== undefined && (
                <>
                  <span>Share of Footprint</span>
                  <strong>{hoverInfo.sharePct.toFixed(1)}%</strong>
                </>
              )}
              {hoverInfo.locationCount !== undefined && (
                <>
                  <span>Locations</span>
                  <strong>{fmtNum(hoverInfo.locationCount, 0)}</strong>
                </>
              )}
              {hoverInfo.programmeCount !== undefined && hoverInfo.programmeCount > 1 && (
                <>
                  <span>Programmes</span>
                  <strong>{hoverInfo.programmeCount}</strong>
                </>
              )}
              {hoverInfo.perils.length > 0 && (
                <>
                  <span>Perils</span>
                  <strong>{hoverInfo.perils.join(', ')}</strong>
                </>
              )}
            </div>
          </div>
        )}

        {/* PerilVista-style floating bottom-left PuBu legend card */}
        {legendStops.length > 0 && (
          <div
            style={{
              position: 'absolute',
              left: 10,
              bottom: 10,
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
              {legendStops.map((s, idx) => (
                <span key={idx} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <span
                    style={{
                      width: 11,
                      height: 11,
                      borderRadius: 2,
                      background: s.color,
                      border: '1px solid rgba(15, 23, 42, 0.18)',
                      display: 'inline-block',
                    }}
                  />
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
