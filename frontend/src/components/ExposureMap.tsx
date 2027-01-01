import mapboxgl from 'mapbox-gl';
import 'mapbox-gl/dist/mapbox-gl.css';
import MapboxWorker from 'mapbox-gl/dist/mapbox-gl-csp-worker.js?worker';
import { useEffect, useMemo, useRef, useState } from 'react';
import { colorForValue, divergingStops, NO_DATA_COLOR, quantileStops } from '../utils/exposureColorRamp';
import { SortableTh } from './SortableTh';
import { fmtMoneyB, fmtMoneyM, fmtNum } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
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
import { LiveImageryLayer } from './exposureMap/LiveImageryLayer';
import { WindMapLegend } from './exposureMap/WindMapLegend';
import { reconHoverHtml, vortexHoverHtml } from './exposureMap/eclipseWindInspect';
import { LiveWeatherOverlayLayer } from './exposureMap/LiveWeatherOverlayLayer';
import { ModelTrackLayer } from './exposureMap/ModelTrackLayer';
import { StrikeProbabilityLayer } from './exposureMap/StrikeProbabilityLayer';
import { TWOLayer } from './exposureMap/TWOLayer';
import { WindParticleLayer, type ParticleCell } from './exposureMap/WindParticleLayer';
import type {
  BuoyObs,
  EnsembleRiskResponse,
  GTWOResponse,
  ImageryStatus,
  LandStationObs,
  LiveStormBundle,
  ModelTracksResponse,
  SSTPoint,
  WindGridCell,
  WindMapMode,
} from './exposureMap/weatherTypes';

// Exposure Eclipse MapView (frontend/src/components/Map/MapView.tsx):
// Mapbox light-v11, mercator, state/county vector tilesets colored with
// feature-state, 3D fill-extrusion bars, plus Hurricane wind-field, Hazard
// risk (tornado/hail), Wildfire, and Flood overlays.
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

// Overlay source/layer IDs
const HURR_SWATH_SRC = 'ee-hurricane-swaths';
const HURR_TRACK_SRC = 'ee-hurricane-track';
const HAZARD_SRC = 'ee-hazard-grid';
const WILDFIRE_SRC = 'ee-wildfire-perimeters';
const FLOOD_SRC = 'ee-flood-alerts';
const RECON_TRACK_SRC = 'ee-recon-tracks';
const RECON_FIXES_SRC = 'ee-recon-fixes';
const RECON_AIRCRAFT_SRC = 'ee-recon-aircraft';
const RECON_VORTEX_SRC = 'ee-recon-vortex';
const IMPACT_CONE_SRC = 'ee-hurricane-impact-cone';
const IMPACT_COUNTY_SRC = 'ee-hurricane-impact-counties';
const HURR_MULTI_SRC = 'ee-hurricanes-multi';
const HURR_MULTI_PTS_SRC = 'ee-hurricanes-multi-pts';
const IMPACT_FOCUS_SRC = 'ee-hurricane-focus-county';
const DRAWN_SHAPE_SRC = 'ee-drawn-shape';
const WF_RADIUS_SRC = 'ee-wf-radius';

export interface HurricaneImpactOverlay {
  geojson: GeoJSON.FeatureCollection;
  counties: { geoid: string; name: string; state: string; lat: number; lon: number; category: number; tivM: number; lossMeanM: number }[];
}

// PerilVista (ExposureEclipse) NHC Saffir-Simpson colour scale
export const SAFFIR_SIMPSON_COLORS: Record<number, string> = {
  [-1]: '#94a3b8',
  0: '#06b6d4',
  1: '#facc15',
  2: '#fb923c',
  3: '#ef4444',
  4: '#b91c1c',
  5: '#c026d3',
};

export const SAFFIR_SIMPSON_LABEL: Record<number, string> = {
  [-2]: 'No landfall',
  [-1]: 'Tropical Depression',
  0: 'Tropical Storm',
  1: 'Cat 1',
  2: 'Cat 2',
  3: 'Cat 3',
  4: 'Cat 4',
  5: 'Cat 5',
};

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
  industryTivM?: number | null;
  clientMarketSharePct?: number | null;
  yoyPct?: number | null;
  baselineTivM?: number | null;
  deltaTivM?: number | null;
  baselineLocationCount?: number | null;
}

export interface ExposureMapDiffConfig {
  kind: 'YOY' | 'SOURCE_DIFF';
  unit: 'PCT' | 'USD_M';
  baselineLabel: string;
  currentLabel: string;
  title?: string;
}

export interface HurricaneLandfall {
  state: string;
  category: number;
  windKt: number;
}

export function hurricaneLandfallText(storm: {
  landfallStatus?: string;
  landfallLabel?: string;
  landfallState?: string;
  landfallCategory?: number;
}): string {
  if (storm.landfallLabel) return storm.landfallLabel;
  if (storm.landfallStatus === 'unknown') return 'landfall unknown';
  if (storm.landfallState) return `Cat ${storm.landfallCategory} ${storm.landfallState}`;
  return 'no US landfall';
}

export interface HurricaneOverlayStorm {
  stormId: string;
  name: string;
  year: number;
  landfallState: string;
  landfallCategory: number;
  landfallStatus?: 'landfall' | 'none' | 'unknown';
  landfallLabel?: string;
  landfalls?: HurricaneLandfall[];
  peakWindKt: number;
  peakWindMph: number;
  presetId: string;
  regionPerils: string[];
  affectedStates?: string[];
  synthetic?: boolean;
  rmaxNm?: number;
  hollandB?: number;
  model?: string;
  track: { lat: number; lon: number; windKt: number; windMph: number; category: number; pressureMb?: number | null; isLandfall?: boolean }[];
  windSwaths: GeoJSON.FeatureCollection;
}

export interface ReconOverlayData {
  live: boolean;
  mode: 'live' | 'replay';
  source: string;
  aircraft: {
    aircraft: string;
    aircraftType: string;
    missionId: string;
    stormName: string;
    lat: number;
    lon: number;
    headingDeg: number;
    latestSurfaceKt: number;
    latestSurfaceMph: number;
    peakSurfaceKt: number;
    peakSurfaceMph: number;
    fixCount: number;
    observedAt: string;
  }[];
  fixes: {
    lat: number;
    lon: number;
    observedAt: string;
    surfaceKt: number;
    surfaceMph: number;
    surfaceSource: string;
    aircraft: string;
    stormName: string;
    missionId: string;
  }[];
  tracks: GeoJSON.FeatureCollection;
  vortexFixes: {
    lat: number;
    lon: number;
    observedAt: string;
    pressureMb: number | null;
    maxFlWindKt: number | null;
    aircraft: string;
    stormName: string;
    missionId: string;
  }[];
  activeStorms?: {
    stormId: string;
    name: string;
    classification: string;
    intensityKt: number;
    pressureMb: number | null;
    lat: number | null;
    lon: number | null;
  }[];
  counts: { aircraft: number; fixes: number; vortexFixes: number; activeStorms: number };
  notes: string[];
}

export interface HazardOverlayData {
  hazard: 'tornado' | 'hail' | 'wildfire';
  stepDeg: number;
  grid: { lat: number; lon: number; raw: number; normalised: number }[];
  legend: {
    title: string;
    unit: string;
    source: string;
    rawMin: number;
    rawMax: number;
    palette: string[];
    stops: number[];
    note?: string;
  };
}

export interface WeatherLayersProps {
  showGtwo: boolean;
  gtwoData?: GTWOResponse | null;
  showModelTracks: boolean;
  modelTracksData?: ModelTracksResponse | null;
  showStrikeProb: boolean;
  ensembleRiskData?: EnsembleRiskResponse | null;
  showSatellite: boolean;
  showRadar: boolean;
  showLightning: boolean;
  onImageryStatus?: (status: ImageryStatus | null) => void;
  showWindHeatmap: boolean;
  showWindParticles: boolean;
  windMode: WindMapMode | null;
  windCells: WindGridCell[];
  windObs?: { lat: number; lon: number; windKt: number }[];
  particleCells: ParticleCell[];
  windStepDeg: number;
  windBbox: [number, number, number, number] | null;
  showSst: boolean;
  sstPoints: SSTPoint[];
  showObsStations: boolean;
  buoys: BuoyObs[];
  landStations: LandStationObs[];
  showNhcGis: boolean;
  liveBundle?: LiveStormBundle | null;
  firmsPoints?: { lat: number; lon: number; frpMw: number | null; satellite: string; acquiredAt: string }[];
  firmsShapes?: GeoJSON.FeatureCollection | null;
  nwmInundation?: GeoJSON.FeatureCollection | null;
}

export type ExposureMapMetric = 'TIV' | 'LOCATION_COUNT' | 'CONCENTRATION' | 'MARKET_SHARE';

interface ExposureMapProps {
  points: ExposureMapPoint[];
  currency?: string;
  title?: string;
  height?: number;
  fillContainer?: boolean;
  hideHeader?: boolean;
  selectedGeoId?: string | null;
  onSelectGeo?: (point: ExposureMapPoint) => void;
  metric?: ExposureMapMetric;
  mapDisplay?: 'fill' | 'bars';
  yoyMode?: boolean;
  diffConfig?: ExposureMapDiffConfig | null;
  grainOverride?: 'auto' | 'state' | 'county';
  isIndustryMode?: boolean;
  hurricaneStorm?: HurricaneOverlayStorm | null;
  hurricaneTracks?: HurricaneOverlayStorm[];
  activeHurricaneStormId?: string | null;
  onSelectHurricaneStorm?: (stormId: string) => void;
  hazardOverlay?: HazardOverlayData | null;
  wildfireGeoJson?: GeoJSON.FeatureCollection | null;
  floodGeoJson?: GeoJSON.FeatureCollection | null;
  reconOverlay?: ReconOverlayData | null;
  hurricaneImpact?: HurricaneImpactOverlay | null;
  focusedCounty?: { geoid: string; name: string; state: string; lat: number; lon: number } | null;
  weatherLayers?: WeatherLayersProps | null;
  interactionMode?: 'default' | 'draw-shape' | 'wildfire-radius';
  drawnShapeGeoJson?: GeoJSON.FeatureCollection | null;
  wildfireRadiusGeoJson?: GeoJSON.FeatureCollection | null;
  onMapDrawVertex?: (lon: number, lat: number) => void;
  onMapDrawFinish?: () => void;
  onRadiusCenterPick?: (lon: number, lat: number) => void;
}

type Grain = 'state' | 'county';

interface PaintedFeature {
  geographyId: string;
  name: string;
  level: PlaceLevel;
  tileId: string;
  tivM: number;
  baselineTivM: number | null;
  deltaTivM: number | null;
  diffPct: number | null;
  metricValue: number;
  locationCount: number;
  baselineLocationCount: number | null;
  sharePct: number;
  marketSharePct: number | null;
  industryTivM: number | null;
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

function formatSignedTivShort(deltaM: number, currency: string): string {
  if (!Number.isFinite(deltaM) || Math.abs(deltaM) < 0.005) {
    return formatTivShort(0, currency);
  }
  const sign = deltaM > 0 ? '+' : '-';
  const abs = Math.abs(deltaM);
  return `${sign}${formatTivShort(abs, currency)}`;
}

function formatMetricVal(
  val: number,
  metric: ExposureMapMetric,
  currency: string,
  diffConfig: ExposureMapDiffConfig | null,
): string {
  if (diffConfig) {
    if (diffConfig.unit === 'USD_M') return formatSignedTivShort(val, currency);
    return `${val >= 0 ? '+' : ''}${val.toFixed(1)}%`;
  }
  if (metric === 'LOCATION_COUNT') return fmtNum(val, 0);
  if (metric === 'CONCENTRATION') return `${val.toFixed(1)}%`;
  if (metric === 'MARKET_SHARE') return `${val.toFixed(2)}%`;
  return formatTivShort(val, currency);
}

export type ExposureMapGrainOverride = 'auto' | 'state' | 'county';

export function resolveChoroplethLayerConfig(
  grainOverride: ExposureMapGrainOverride,
  mapDisplay: 'fill' | 'bars',
): {
  stateFillVis: 'visible' | 'none';
  countyFillVis: 'visible' | 'none';
  stateBarsVis: 'visible' | 'none';
  countyBarsVis: 'visible' | 'none';
  stateZoomRange: [number, number];
  countyZoomRange: [number, number];
} {
  const isBars = mapDisplay === 'bars';
  if (grainOverride === 'state') {
    return {
      stateFillVis: isBars ? 'none' : 'visible',
      countyFillVis: 'none',
      stateBarsVis: isBars ? 'visible' : 'none',
      countyBarsVis: 'none',
      stateZoomRange: [0, 22],
      countyZoomRange: COUNTY_ENV,
    };
  }
  if (grainOverride === 'county') {
    return {
      stateFillVis: 'none',
      countyFillVis: isBars ? 'none' : 'visible',
      stateBarsVis: 'none',
      countyBarsVis: isBars ? 'visible' : 'none',
      stateZoomRange: STATE_ENV,
      countyZoomRange: [0, 22],
    };
  }
  return {
    stateFillVis: isBars ? 'none' : 'visible',
    countyFillVis: isBars ? 'none' : 'visible',
    stateBarsVis: isBars ? 'visible' : 'none',
    countyBarsVis: isBars ? 'visible' : 'none',
    stateZoomRange: STATE_ENV,
    countyZoomRange: COUNTY_ENV,
  };
}

export function resolveActiveChoroplethLayer(grain: 'state' | 'county', mapDisplay: 'fill' | 'bars'): string {
  const isCounty = grain === 'county';
  return mapDisplay === 'bars'
    ? (isCounty ? COUNTY_BARS : STATE_BARS)
    : (isCounty ? COUNTY_FILL : STATE_FILL);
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

function pickMetricValue(
  f: {
    tivM: number;
    locationCount: number;
    sharePct: number;
    marketSharePct: number | null;
    yoyPct?: number | null;
    deltaTivM?: number | null;
  },
  metric: ExposureMapMetric,
  diffConfig: ExposureMapDiffConfig | null,
): number {
  if (diffConfig) {
    if (diffConfig.unit === 'USD_M') return f.deltaTivM ?? 0;
    return f.yoyPct ?? 0;
  }
  if (metric === 'LOCATION_COUNT') return f.locationCount;
  if (metric === 'CONCENTRATION') return f.sharePct;
  if (metric === 'MARKET_SHARE') return f.marketSharePct ?? 0;
  return f.tivM;
}

export function ExposureMap({
  points,
  currency = 'USD',
  title = 'Exposure Footprint Map',
  height = 360,
  fillContainer = false,
  hideHeader = false,
  selectedGeoId,
  onSelectGeo,
  metric = 'TIV',
  mapDisplay = 'fill',
  yoyMode = false,
  diffConfig = null,
  grainOverride = 'auto',
  isIndustryMode = false,
  hurricaneStorm = null,
  hurricaneTracks = [],
  activeHurricaneStormId = null,
  onSelectHurricaneStorm,
  hazardOverlay = null,
  wildfireGeoJson = null,
  floodGeoJson = null,
  reconOverlay = null,
  hurricaneImpact = null,
  focusedCounty = null,
  weatherLayers = null,
  interactionMode = 'default',
  drawnShapeGeoJson = null,
  wildfireRadiusGeoJson = null,
  onMapDrawVertex,
  onMapDrawFinish,
  onRadiusCenterPick,
}: ExposureMapProps) {
  const interactionModeRef = useRef(interactionMode);
  interactionModeRef.current = interactionMode;
  const onDrawVertexRef = useRef(onMapDrawVertex);
  onDrawVertexRef.current = onMapDrawVertex;
  const onDrawFinishRef = useRef(onMapDrawFinish);
  onDrawFinishRef.current = onMapDrawFinish;
  const onRadiusPickRef = useRef(onRadiusCenterPick);
  onRadiusPickRef.current = onRadiusCenterPick;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<mapboxgl.Map | null>(null);
  const [mapReady, setMapReady] = useState(false);
  const [fallbackSort, setFallbackSort] = useState<TableSort | null>(null);
  const onFallbackSort = (column: string) => setFallbackSort((current) => toggleSort(current, column));
  const [zoomGrain, setZoomGrain] = useState<Grain>('state');
  const [hover, setHover] = useState<HoverInfo | null>(null);
  const [hoveredTrack, setHoveredTrack] = useState<{
    stormId: string;
    name: string;
    year: number;
    landfallCategory: number;
    landfallState: string;
    landfallStatus?: string;
    landfallLabel?: string;
    peakWindKt: number;
    windKt: number;
    cat: number;
    x: number;
    y: number;
  } | null>(null);
  const onSelectRef = useRef(onSelectGeo);
  onSelectRef.current = onSelectGeo;
  const onSelectStormRef = useRef(onSelectHurricaneStorm);
  onSelectStormRef.current = onSelectHurricaneStorm;
  const hasToken = TOKEN.length > 0;

  const grain: Grain = grainOverride === 'auto' ? zoomGrain : grainOverride;

  const activeDiff: ExposureMapDiffConfig | null = useMemo(() => {
    if (diffConfig) return diffConfig;
    if (yoyMode) {
      return {
        kind: 'YOY',
        unit: 'PCT',
        baselineLabel: 'Prior Year',
        currentLabel: 'Current Year',
        title: 'YoY Change',
      };
    }
    return null;
  }, [diffConfig, yoyMode]);
  const isDiffMode = activeDiff !== null;

  const mergedPoints = useMemo(() => {
    const byId = new Map<string, ExposureMapPoint>();
    for (const p of points) {
      const prev = byId.get(p.geographyId);
      const perils = new Set<string>([
        ...(prev?.perils ?? []),
        ...(p.perils ?? []),
        ...(p.peril ? [p.peril] : []),
      ]);
      if (!prev) {
        byId.set(p.geographyId, { ...p, perils: [...perils].sort() });
      } else {
        const nextTiv = Math.max(prev.tivM, p.tivM);
        const nextLocs = Math.max(prev.locationCount ?? 0, p.locationCount ?? 0);
        const hasBase = prev.baselineTivM != null || p.baselineTivM != null;
        const nextBase = hasBase ? Math.max(prev.baselineTivM ?? 0, p.baselineTivM ?? 0) : null;
        const nextBaseLocs =
          prev.baselineLocationCount != null || p.baselineLocationCount != null
            ? Math.max(prev.baselineLocationCount ?? 0, p.baselineLocationCount ?? 0)
            : null;
        const nextDelta =
          nextBase != null
            ? nextTiv - nextBase
            : p.deltaTivM != null || prev.deltaTivM != null
              ? (p.tivM >= prev.tivM ? p.deltaTivM ?? prev.deltaTivM : prev.deltaTivM ?? p.deltaTivM) ?? null
              : null;
        const nextPct =
          nextBase != null
            ? nextBase > 1e-9
              ? ((nextTiv - nextBase) / nextBase) * 100
              : nextTiv > 1e-9
                ? 100
                : 0
            : (p.tivM >= prev.tivM ? p.yoyPct ?? prev.yoyPct : prev.yoyPct ?? p.yoyPct) ?? null;
        const winner =
          p.tivM > prev.tivM || (p.tivM === prev.tivM && (p.baselineTivM ?? 0) > (prev.baselineTivM ?? 0))
            ? p
            : prev;
        byId.set(p.geographyId, {
          ...winner,
          tivM: nextTiv,
          locationCount: nextLocs,
          baselineTivM: nextBase,
          baselineLocationCount: nextBaseLocs,
          deltaTivM: nextDelta,
          yoyPct: nextPct,
          perils: [...perils].sort(),
        });
      }
    }
    return [...byId.values()].sort((a, b) => {
      if (isDiffMode) {
        const av = activeDiff?.unit === 'USD_M' ? Math.abs(a.deltaTivM ?? 0) : Math.abs(a.yoyPct ?? 0);
        const bv = activeDiff?.unit === 'USD_M' ? Math.abs(b.deltaTivM ?? 0) : Math.abs(b.yoyPct ?? 0);
        return bv - av || b.tivM - a.tivM;
      }
      return b.tivM - a.tivM;
    });
  }, [points, isDiffMode, activeDiff?.unit]);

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
      const mktShare =
        p.clientMarketSharePct !== undefined && p.clientMarketSharePct !== null
          ? p.clientMarketSharePct
          : p.industryTivM && p.industryTivM > 0
            ? (p.tivM / p.industryTivM) * 100
            : null;
      const pBase = p.baselineTivM ?? null;
      const pDelta = p.deltaTivM != null ? p.deltaTivM : pBase != null ? p.tivM - pBase : null;
      const pPct =
        p.yoyPct != null
          ? p.yoyPct
          : pBase != null
            ? pBase > 1e-9
              ? ((p.tivM - pBase) / pBase) * 100
              : p.tivM > 1e-9
                ? 100
                : 0
            : null;
      if (parts.level === 'county' && parts.countyGeoid && parts.stateFips) {
        counties.push({
          geographyId: p.geographyId,
          name: p.name,
          level: 'county',
          tileId: parts.countyGeoid,
          tivM: p.tivM,
          baselineTivM: pBase,
          deltaTivM: pDelta,
          diffPct: pPct,
          metricValue: pickMetricValue(
            {
              tivM: p.tivM,
              locationCount: p.locationCount ?? 0,
              sharePct,
              marketSharePct: mktShare,
              yoyPct: pPct,
              deltaTivM: pDelta,
            },
            metric,
            activeDiff,
          ),
          locationCount: p.locationCount ?? 0,
          baselineLocationCount: p.baselineLocationCount ?? null,
          sharePct,
          marketSharePct: mktShare,
          industryTivM: p.industryTivM ?? null,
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
              baselineTivM: pBase,
              deltaTivM: pDelta,
              diffPct: pPct,
              metricValue: 0,
              locationCount: p.locationCount ?? 0,
              baselineLocationCount: p.baselineLocationCount ?? null,
              sharePct: 0,
              marketSharePct: null,
              industryTivM: p.industryTivM ?? null,
              perils: [...(p.perils ?? [])],
              programmeCount: p.programmeCount,
              point: { ...p, geographyId: stateId, name: stateName },
            });
          } else {
            const anchorTiv = prev.point.tivM;
            prev.tivM += p.tivM;
            if (pBase != null) prev.baselineTivM = (prev.baselineTivM ?? 0) + pBase;
            prev.locationCount += p.locationCount ?? 0;
            if (p.baselineLocationCount != null) {
              prev.baselineLocationCount = (prev.baselineLocationCount ?? 0) + p.baselineLocationCount;
            }
            if (p.industryTivM) prev.industryTivM = (prev.industryTivM ?? 0) + p.industryTivM;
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
            baselineTivM: pBase,
            deltaTivM: pDelta,
            diffPct: pPct,
            metricValue: 0,
            locationCount: p.locationCount ?? 0,
            baselineLocationCount: p.baselineLocationCount ?? null,
            sharePct,
            marketSharePct: mktShare,
            industryTivM: p.industryTivM ?? null,
            perils: p.perils ?? [],
            programmeCount: p.programmeCount,
            point: { ...p, name: stateName },
          });
        } else {
          prev.tivM += p.tivM;
          if (pBase != null) prev.baselineTivM = (prev.baselineTivM ?? 0) + pBase;
          prev.locationCount += p.locationCount ?? 0;
          if (p.baselineLocationCount != null) {
            prev.baselineLocationCount = (prev.baselineLocationCount ?? 0) + p.baselineLocationCount;
          }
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
      feature.marketSharePct =
        feature.industryTivM && feature.industryTivM > 0 ? (feature.tivM / feature.industryTivM) * 100 : null;
      if (feature.baselineTivM != null) {
        feature.deltaTivM = feature.tivM - feature.baselineTivM;
        feature.diffPct =
          feature.baselineTivM > 1e-9
            ? ((feature.tivM - feature.baselineTivM) / feature.baselineTivM) * 100
            : feature.tivM > 1e-9
              ? 100
              : 0;
      } else {
        feature.deltaTivM = feature.point.deltaTivM ?? null;
        feature.diffPct = feature.point.yoyPct ?? null;
      }
      feature.metricValue = pickMetricValue(
        {
          tivM: feature.tivM,
          locationCount: feature.locationCount,
          sharePct: feature.sharePct,
          marketSharePct: feature.marketSharePct,
          yoyPct: feature.diffPct,
          deltaTivM: feature.deltaTivM,
        },
        metric,
        activeDiff,
      );
      feature.point = {
        ...feature.point,
        tivM: feature.tivM,
        baselineTivM: feature.baselineTivM,
        deltaTivM: feature.deltaTivM,
        yoyPct: feature.diffPct,
        locationCount: feature.locationCount,
        baselineLocationCount: feature.baselineLocationCount,
        industryTivM: feature.industryTivM,
        clientMarketSharePct: feature.marketSharePct,
        shareOfPortfolioPct: feature.sharePct,
      };
    }
    return { stateFeatures: [...states.values()], countyFeatures: counties, outsidePoints: outside };
  }, [mergedPoints, totalTivM, metric, activeDiff]);

  const painted = grain === 'county' ? countyFeatures : stateFeatures;

  const rampStops = useMemo(() => {
    const paintedValues = painted
      .map((f) => f.metricValue)
      .filter((v) => Number.isFinite(v) && (isDiffMode || v > 0));
    if (isDiffMode) {
      return divergingStops(paintedValues.length > 0 ? paintedValues : [-10, 0, 10]);
    }
    if (paintedValues.length > 0) return quantileStops(paintedValues);
    return quantileStops(outsidePoints.map((p) => p.tivM).filter((v) => v > 0));
  }, [painted, outsidePoints, isDiffMode]);

  const paintedRef = useRef(painted);
  paintedRef.current = painted;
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
      padding: { top: 48, bottom: 56, left: 48, right: 48 },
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

      // ── Overlay sources & layers (Hazard grid, Wildfire, Flood, Hurricane swaths & track) ──
      map.addSource(HAZARD_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${HAZARD_SRC}-circles`,
        type: 'circle',
        source: HAZARD_SRC,
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 3, 5, 6, 12, 9, 20],
          'circle-color': ['get', 'color'],
          'circle-opacity': 0.45,
          'circle-blur': 0.5,
        },
      });

      map.addSource(WILDFIRE_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${WILDFIRE_SRC}-fill`,
        type: 'fill',
        source: WILDFIRE_SRC,
        paint: { 'fill-color': '#ea580c', 'fill-opacity': 0.42 },
      });
      map.addLayer({
        id: `${WILDFIRE_SRC}-line`,
        type: 'line',
        source: WILDFIRE_SRC,
        paint: { 'line-color': '#9a3412', 'line-width': 1.6 },
      });

      map.addSource(FLOOD_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${FLOOD_SRC}-fill`,
        type: 'fill',
        source: FLOOD_SRC,
        paint: { 'fill-color': '#1d4ed8', 'fill-opacity': 0.34 },
      });
      map.addLayer({
        id: `${FLOOD_SRC}-line`,
        type: 'line',
        source: FLOOD_SRC,
        paint: { 'line-color': '#1e3a8a', 'line-width': 1.4 },
      });

      // Custom drawn shape overlay (tornado path, hail swath, arbitrary polygon)
      map.addSource(DRAWN_SHAPE_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${DRAWN_SHAPE_SRC}-fill`,
        type: 'fill',
        source: DRAWN_SHAPE_SRC,
        filter: ['==', '$type', 'Polygon'],
        paint: { 'fill-color': '#7c3aed', 'fill-opacity': 0.24 },
      });
      map.addLayer({
        id: `${DRAWN_SHAPE_SRC}-line`,
        type: 'line',
        source: DRAWN_SHAPE_SRC,
        paint: {
          'line-color': '#6d28d9',
          'line-width': 2.5,
          'line-dasharray': [2, 1.5],
        },
      });
      map.addLayer({
        id: `${DRAWN_SHAPE_SRC}-pts`,
        type: 'circle',
        source: DRAWN_SHAPE_SRC,
        filter: ['==', '$type', 'Point'],
        paint: {
          'circle-radius': 4.5,
          'circle-color': '#ffffff',
          'circle-stroke-color': '#6d28d9',
          'circle-stroke-width': 2,
        },
      });

      // Wildfire Radius Clause circle & center point
      map.addSource(WF_RADIUS_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${WF_RADIUS_SRC}-fill`,
        type: 'fill',
        source: WF_RADIUS_SRC,
        filter: ['==', '$type', 'Polygon'],
        paint: { 'fill-color': '#f97316', 'fill-opacity': 0.14 },
      });
      map.addLayer({
        id: `${WF_RADIUS_SRC}-line`,
        type: 'line',
        source: WF_RADIUS_SRC,
        filter: ['==', '$type', 'Polygon'],
        paint: {
          'line-color': '#c2410c',
          'line-width': 2.4,
          'line-dasharray': [3, 2],
        },
      });
      map.addLayer({
        id: `${WF_RADIUS_SRC}-center`,
        type: 'circle',
        source: WF_RADIUS_SRC,
        filter: ['==', '$type', 'Point'],
        paint: {
          'circle-radius': 6,
          'circle-color': '#ea580c',
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 2.2,
        },
      });

      map.addSource(HURR_SWATH_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${HURR_SWATH_SRC}-fill`,
        type: 'fill',
        source: HURR_SWATH_SRC,
        paint: {
          'fill-color': ['get', 'color'],
          'fill-opacity': ['get', 'opacity'],
        },
      });
      map.addLayer({
        id: `${HURR_SWATH_SRC}-line`,
        type: 'line',
        source: HURR_SWATH_SRC,
        paint: {
          'line-color': ['get', 'color'],
          'line-width': 1.4,
          'line-dasharray': [2, 1.5],
        },
      });

      map.addSource(HURR_TRACK_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${HURR_TRACK_SRC}-line`,
        type: 'line',
        source: HURR_TRACK_SRC,
        filter: ['==', ['geometry-type'], 'LineString'],
        paint: {
          'line-color': '#0f172a',
          'line-width': 2.6,
        },
      });
      map.addLayer({
        id: `${HURR_TRACK_SRC}-pts`,
        type: 'circle',
        source: HURR_TRACK_SRC,
        filter: ['==', ['geometry-type'], 'Point'],
        paint: {
          'circle-radius': 5.5,
          'circle-color': ['get', 'color'],
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 1.6,
        },
      });

      // Exposure Eclipse / PerilVista wind-field cone: asymmetric R64 annulus + Rmax eyewall,
      // rendered underneath county-line so county outlines remain crisp on top of the wind field.
      const coneStepColor: mapboxgl.Expression = [
        'step',
        ['coalesce', ['get', 'windKt'], 0],
        '#fde047',
        83, '#fb923c',
        96, '#ea580c',
        113, '#b91c1c',
        137, '#581c87',
      ];
      const belowCountyLine = map.getLayer(COUNTY_LINE) ? COUNTY_LINE : `${HURR_TRACK_SRC}-line`;
      map.addSource(IMPACT_CONE_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      map.addLayer(
        {
          id: `${IMPACT_CONE_SRC}-r64`,
          type: 'fill',
          source: IMPACT_CONE_SRC,
          filter: ['==', ['get', 'layer'], 'r64'],
          paint: { 'fill-color': coneStepColor, 'fill-opacity': 0.22, 'fill-outline-color': 'rgba(0,0,0,0)' },
        },
        belowCountyLine,
      );
      map.addLayer(
        {
          id: `${IMPACT_CONE_SRC}-rmax`,
          type: 'fill',
          source: IMPACT_CONE_SRC,
          filter: ['==', ['get', 'layer'], 'rmax'],
          paint: { 'fill-color': coneStepColor, 'fill-opacity': 0.55, 'fill-outline-color': 'rgba(0,0,0,0)' },
        },
        belowCountyLine,
      );

      // PerilVista multi-track historical HURDAT2 layer (all matching storms rendered per-segment by SSHWS)
      const trackCatStops: (string | number)[] = [
        SAFFIR_SIMPSON_COLORS[-1],
        0, SAFFIR_SIMPSON_COLORS[0],
        1, SAFFIR_SIMPSON_COLORS[1],
        2, SAFFIR_SIMPSON_COLORS[2],
        3, SAFFIR_SIMPSON_COLORS[3],
        4, SAFFIR_SIMPSON_COLORS[4],
        5, SAFFIR_SIMPSON_COLORS[5],
      ];
      map.addSource(HURR_MULTI_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      map.addSource(HURR_MULTI_PTS_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      map.addLayer({
        id: `${HURR_MULTI_SRC}-line`,
        type: 'line',
        source: HURR_MULTI_SRC,
        paint: {
          'line-color': ['step', ['coalesce', ['get', 'cat'], -1], ...trackCatStops] as unknown as mapboxgl.Expression,
          'line-width': ['interpolate', ['linear'], ['coalesce', ['get', 'cat'], -1], -1, 1.2, 0, 1.5, 1, 2.0, 2, 2.5, 3, 3.0, 4, 3.5, 5, 4.0],
          'line-opacity': 0.92,
        },
      });
      map.addLayer({
        id: `${HURR_MULTI_PTS_SRC}-pts`,
        type: 'circle',
        source: HURR_MULTI_PTS_SRC,
        paint: {
          'circle-radius': 4.5,
          'circle-color': '#ffffff',
          'circle-stroke-color': ['step', ['coalesce', ['get', 'cat'], -1], ...trackCatStops] as unknown as mapboxgl.Expression,
          'circle-stroke-width': 2,
        },
      });

      map.on('mousemove', `${HURR_MULTI_SRC}-line`, (e) => {
        const props = e.features?.[0]?.properties as Record<string, unknown> | undefined;
        if (!props) {
          setHoveredTrack(null);
          return;
        }
        map.getCanvas().style.cursor = 'pointer';
        setHoveredTrack({
          stormId: String(props.stormId ?? ''),
          name: String(props.name ?? ''),
          year: Number(props.year ?? 0),
          landfallCategory: Number(props.landfallCategory ?? -1),
          landfallState: String(props.landfallState ?? ''),
          landfallStatus: String(props.landfallStatus ?? ''),
          landfallLabel: String(props.landfallLabel ?? ''),
          peakWindKt: Number(props.peakWindKt ?? 0),
          windKt: Number(props.windKt ?? 0),
          cat: Number(props.cat ?? -1),
          x: e.point.x,
          y: e.point.y,
        });
      });
      map.on('mouseleave', `${HURR_MULTI_SRC}-line`, () => {
        setHoveredTrack(null);
        map.getCanvas().style.cursor = '';
      });
      map.on('click', `${HURR_MULTI_SRC}-line`, (e) => {
        const sid = e.features?.[0]?.properties?.stormId;
        if (sid && onSelectStormRef.current) {
          onSelectStormRef.current(String(sid));
        }
      });
      map.addSource(IMPACT_COUNTY_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      map.addLayer({
        id: `${IMPACT_COUNTY_SRC}-pts`,
        type: 'circle',
        source: IMPACT_COUNTY_SRC,
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['coalesce', ['get', 'lossScale'], 0], 0, 3.5, 1, 13],
          'circle-color': [
            'match',
            ['get', 'category'],
            0, SAFFIR_SIMPSON_COLORS[0],
            1, SAFFIR_SIMPSON_COLORS[1],
            2, SAFFIR_SIMPSON_COLORS[2],
            3, SAFFIR_SIMPSON_COLORS[3],
            4, SAFFIR_SIMPSON_COLORS[4],
            5, SAFFIR_SIMPSON_COLORS[5],
            '#94a3b8',
          ],
          'circle-opacity': ['case', ['get', 'hasTiv'], 0.9, 0.35],
          'circle-stroke-color': '#0f172a',
          'circle-stroke-width': ['case', ['get', 'hasTiv'], 1.2, 0.4],
        },
      });

      map.addSource(IMPACT_FOCUS_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      map.addLayer({
        id: `${IMPACT_FOCUS_SRC}-ring`,
        type: 'circle',
        source: IMPACT_FOCUS_SRC,
        paint: {
          'circle-radius': 16,
          'circle-color': 'rgba(245, 179, 1, 0.28)',
          'circle-stroke-color': '#0a1f3a',
          'circle-stroke-width': 3,
        },
      });
      map.addLayer({
        id: `${IMPACT_FOCUS_SRC}-label`,
        type: 'symbol',
        source: IMPACT_FOCUS_SRC,
        layout: {
          'text-field': ['get', 'label'],
          'text-size': 11.5,
          'text-offset': [0, -1.7],
          'text-anchor': 'bottom',
          'text-allow-overlap': true,
        },
        paint: {
          'text-color': '#0a1f3a',
          'text-halo-color': '#ffffff',
          'text-halo-width': 2,
        },
      });

      // Hurricane Hunter Reconnaissance (USAF WC-130J & NOAA WP-3D flight tracks, HDOB wind obs, aircraft, VDM eye fix)
      map.addSource(RECON_TRACK_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${RECON_TRACK_SRC}-line`,
        type: 'line',
        source: RECON_TRACK_SRC,
        paint: {
          'line-color': [
            'interpolate',
            ['linear'],
            ['coalesce', ['get', 'surfaceKt'], 40],
            34, '#38bdf8',
            64, '#f59e0b',
            96, '#ec4899',
            120, '#a21caf',
          ],
          'line-width': 2.5,
          'line-dasharray': [3, 1.5],
        },
      });

      map.addSource(RECON_FIXES_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${RECON_FIXES_SRC}-pts`,
        type: 'circle',
        source: RECON_FIXES_SRC,
        paint: {
          'circle-radius': 4,
          'circle-color': [
            'interpolate',
            ['linear'],
            ['coalesce', ['get', 'surfaceKt'], 40],
            34, '#38bdf8',
            64, '#f59e0b',
            96, '#ec4899',
            120, '#86198f',
          ],
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 1,
        },
      });

      map.addSource(RECON_AIRCRAFT_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${RECON_AIRCRAFT_SRC}-halo`,
        type: 'circle',
        source: RECON_AIRCRAFT_SRC,
        paint: {
          'circle-radius': 9,
          'circle-color': '#c026d3',
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 2.2,
        },
      });
      map.addLayer({
        id: `${RECON_AIRCRAFT_SRC}-label`,
        type: 'symbol',
        source: RECON_AIRCRAFT_SRC,
        layout: {
          'text-field': ['get', 'label'],
          'text-size': 11,
          'text-offset': [0, -1.4],
          'text-anchor': 'bottom',
          'text-allow-overlap': true,
        },
        paint: {
          'text-color': '#701a75',
          'text-halo-color': '#ffffff',
          'text-halo-width': 1.5,
        },
      });

      map.addSource(RECON_VORTEX_SRC, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: `${RECON_VORTEX_SRC}-ring`,
        type: 'circle',
        source: RECON_VORTEX_SRC,
        paint: {
          'circle-radius': 8,
          'circle-color': 'rgba(220, 38, 38, 0.18)',
          'circle-stroke-color': '#dc2626',
          'circle-stroke-width': 2.5,
        },
      });
      map.addLayer({
        id: `${RECON_VORTEX_SRC}-label`,
        type: 'symbol',
        source: RECON_VORTEX_SRC,
        layout: {
          'text-field': ['get', 'label'],
          'text-size': 10.5,
          'text-offset': [0, 1.3],
          'text-anchor': 'top',
          'text-allow-overlap': true,
        },
        paint: {
          'text-color': '#991b1b',
          'text-halo-color': '#ffffff',
          'text-halo-width': 1.5,
        },
      });

      setMapReady(true);
    });

    const onZoom = () => setZoomGrain(levelForZoom(map.getZoom()));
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

  // Synchronize 2D fill vs 3D bars AND pinned grainOverride zoom ranges / visibility
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const cfg = resolveChoroplethLayerConfig(grainOverride, mapDisplay);
    try {
      map.setLayerZoomRange(STATE_FILL, cfg.stateZoomRange[0], cfg.stateZoomRange[1]);
      map.setLayerZoomRange(STATE_BARS, cfg.stateZoomRange[0], cfg.stateZoomRange[1]);
      map.setLayerZoomRange(COUNTY_FILL, cfg.countyZoomRange[0], cfg.countyZoomRange[1]);
      map.setLayerZoomRange(COUNTY_BARS, cfg.countyZoomRange[0], cfg.countyZoomRange[1]);
      map.setLayoutProperty(STATE_FILL, 'visibility', cfg.stateFillVis);
      map.setLayoutProperty(COUNTY_FILL, 'visibility', cfg.countyFillVis);
      map.setLayoutProperty(STATE_BARS, 'visibility', cfg.stateBarsVis);
      map.setLayoutProperty(COUNTY_BARS, 'visibility', cfg.countyBarsVis);
      map.easeTo({ pitch: mapDisplay === 'bars' ? 48 : 0, duration: 350 });
    } catch {
      /* layer not mounted yet */
    }
  }, [mapReady, mapDisplay, grainOverride]);

  // Paint choropleth feature-state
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
      if (Number.isFinite(f.metricValue)) maxAbs = Math.max(maxAbs, Math.abs(f.metricValue));
    }
    const desired = new Set<string>();
    for (const f of painted) {
      desired.add(f.tileId);
      map.setFeatureState(
        { source: targetSrc.src, sourceLayer: targetSrc.layer, id: f.tileId },
        {
          fill: colorForValue(f.metricValue, rampStops),
          hasData: true,
          bar: maxAbs > 0 ? Math.abs(f.metricValue) / maxAbs : 0,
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
    const maxOutside = Math.max(
      ...outsidePoints.map((p) => Math.max(p.tivM, p.baselineTivM ?? 0)),
      1,
    );
    src?.setData({
      type: 'FeatureCollection',
      features: outsidePoints.map((p) => {
        const val = activeDiff
          ? activeDiff.unit === 'USD_M'
            ? p.deltaTivM ?? (p.baselineTivM != null ? p.tivM - p.baselineTivM : 0)
            : p.yoyPct ?? 0
          : p.tivM;
        const sizeAnchor = Math.max(p.tivM, p.baselineTivM ?? 0);
        return {
          type: 'Feature',
          geometry: { type: 'Point', coordinates: [p.lon, p.lat] },
          properties: {
            geographyId: p.geographyId,
            name: p.name.split(',')[0] ?? p.name,
            fill: colorForValue(val, rampStops),
            radius: 5.5 + 8.5 * Math.sqrt(Math.max(sizeAnchor, 0) / maxOutside),
          },
        };
      }),
    });
  }, [mapReady, grain, painted, rampStops, outsidePoints, activeDiff]);

  // Sync overlay GeoJSON sources (Hurricane, Hazard, Wildfire, Flood)
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;

    const swathSrc = map.getSource(HURR_SWATH_SRC) as mapboxgl.GeoJSONSource | undefined;
    const trackSrc = map.getSource(HURR_TRACK_SRC) as mapboxgl.GeoJSONSource | undefined;
    const coneSrc = map.getSource(IMPACT_CONE_SRC) as mapboxgl.GeoJSONSource | undefined;
    const countySrc = map.getSource(IMPACT_COUNTY_SRC) as mapboxgl.GeoJSONSource | undefined;
    if (hurricaneImpact) {
      coneSrc?.setData({
        type: 'FeatureCollection',
        features: hurricaneImpact.geojson.features.filter((f) => {
          const layer = (f.properties as { layer?: string } | null)?.layer;
          return layer === 'r64' || layer === 'rmax';
        }),
      });
      const maxLoss = Math.max(1e-9, ...hurricaneImpact.counties.map((c) => c.lossMeanM));
      countySrc?.setData({
        type: 'FeatureCollection',
        features: hurricaneImpact.counties.map((c) => ({
          type: 'Feature',
          properties: {
            geoid: c.geoid,
            category: c.category,
            hasTiv: c.tivM > 0,
            lossScale: c.lossMeanM / maxLoss,
            label: `${c.name}, ${c.state}`,
          },
          geometry: { type: 'Point', coordinates: [c.lon, c.lat] },
        })),
      });
    } else {
      coneSrc?.setData({ type: 'FeatureCollection', features: [] });
      countySrc?.setData({ type: 'FeatureCollection', features: [] });
    }

    const multiSrc = map.getSource(HURR_MULTI_SRC) as mapboxgl.GeoJSONSource | undefined;
    const multiPtsSrc = map.getSource(HURR_MULTI_PTS_SRC) as mapboxgl.GeoJSONSource | undefined;
    if (hurricaneTracks.length > 0) {
      const segs: GeoJSON.Feature[] = [];
      const landfalls: GeoJSON.Feature[] = [];
      for (const s of hurricaneTracks) {
        for (let i = 0; i < s.track.length - 1; i++) {
          const a = s.track[i]!;
          const b = s.track[i + 1]!;
          segs.push({
            type: 'Feature',
            properties: {
              stormId: s.stormId,
              name: s.name,
              year: s.year,
              landfallCategory: s.landfallCategory,
              landfallState: s.landfallState,
              landfallStatus: s.landfallStatus ?? '',
              landfallLabel: s.landfallLabel ?? '',
              peakWindKt: s.peakWindKt,
              windKt: Math.max(a.windKt, b.windKt),
              cat: Math.max(a.category, b.category),
            },
            geometry: { type: 'LineString', coordinates: [[a.lon, a.lat], [b.lon, b.lat]] },
          });
        }
        for (const pt of s.track) {
          if (pt.isLandfall) {
            landfalls.push({
              type: 'Feature',
              properties: { stormId: s.stormId, cat: pt.category },
              geometry: { type: 'Point', coordinates: [pt.lon, pt.lat] },
            });
          }
        }
      }
      multiSrc?.setData({ type: 'FeatureCollection', features: segs });
      multiPtsSrc?.setData({ type: 'FeatureCollection', features: landfalls });

      // PerilVista spotlight: dim non-selected storms to 0.04 opacity when one is clicked
      if (map.getLayer(`${HURR_MULTI_SRC}-line`)) {
        if (activeHurricaneStormId) {
          const opExpr = ['case', ['==', ['get', 'stormId'], activeHurricaneStormId], 0.65, 0.04] as unknown as mapboxgl.Expression;
          map.setPaintProperty(`${HURR_MULTI_SRC}-line`, 'line-opacity', opExpr);
          map.setPaintProperty(`${HURR_MULTI_PTS_SRC}-pts`, 'circle-opacity', opExpr);
          map.setPaintProperty(`${HURR_MULTI_PTS_SRC}-pts`, 'circle-stroke-opacity', opExpr);
        } else {
          map.setPaintProperty(`${HURR_MULTI_SRC}-line`, 'line-opacity', 0.92);
          map.setPaintProperty(`${HURR_MULTI_PTS_SRC}-pts`, 'circle-opacity', 1);
          map.setPaintProperty(`${HURR_MULTI_PTS_SRC}-pts`, 'circle-stroke-opacity', 1);
        }
      }
    } else {
      multiSrc?.setData({ type: 'FeatureCollection', features: [] });
      multiPtsSrc?.setData({ type: 'FeatureCollection', features: [] });
    }

    if (hurricaneStorm) {
      swathSrc?.setData(hurricaneImpact ? { type: 'FeatureCollection', features: [] } : hurricaneStorm.windSwaths);
      const showSingleTrack = hurricaneStorm.synthetic || hurricaneTracks.length === 0;
      if (showSingleTrack) {
        const lineFeature: GeoJSON.Feature = {
          type: 'Feature',
          properties: { stormId: hurricaneStorm.stormId, name: hurricaneStorm.name },
          geometry: {
            type: 'LineString',
            coordinates: hurricaneStorm.track.map((pt) => [pt.lon, pt.lat]),
          },
        };
        const ptFeatures: GeoJSON.Feature[] = hurricaneStorm.track.map((pt) => ({
          type: 'Feature',
          properties: {
            windKt: pt.windKt,
            category: pt.category,
            color: SAFFIR_SIMPSON_COLORS[pt.category] ?? '#94a3b8',
          },
          geometry: { type: 'Point', coordinates: [pt.lon, pt.lat] },
        }));
        trackSrc?.setData({ type: 'FeatureCollection', features: [lineFeature, ...ptFeatures] });
      } else {
        trackSrc?.setData({ type: 'FeatureCollection', features: [] });
      }
    } else {
      swathSrc?.setData({ type: 'FeatureCollection', features: [] });
      trackSrc?.setData({ type: 'FeatureCollection', features: [] });
    }

    const hazSrc = map.getSource(HAZARD_SRC) as mapboxgl.GeoJSONSource | undefined;
    if (hazardOverlay && hazardOverlay.grid.length > 0) {
      const palette = hazardOverlay.legend.palette;
      hazSrc?.setData({
        type: 'FeatureCollection',
        features: hazardOverlay.grid.map((c) => {
          const idx = Math.min(palette.length - 1, Math.floor(c.normalised * palette.length));
          return {
            type: 'Feature',
            properties: { raw: c.raw, color: palette[idx] ?? '#f97316' },
            geometry: { type: 'Point', coordinates: [c.lon, c.lat] },
          };
        }),
      });
    } else {
      hazSrc?.setData({ type: 'FeatureCollection', features: [] });
    }

    const wfSrc = map.getSource(WILDFIRE_SRC) as mapboxgl.GeoJSONSource | undefined;
    wfSrc?.setData(wildfireGeoJson ?? { type: 'FeatureCollection', features: [] });

    const flSrc = map.getSource(FLOOD_SRC) as mapboxgl.GeoJSONSource | undefined;
    flSrc?.setData(floodGeoJson ?? { type: 'FeatureCollection', features: [] });

    const reconTrackSrc = map.getSource(RECON_TRACK_SRC) as mapboxgl.GeoJSONSource | undefined;
    const reconFixesSrc = map.getSource(RECON_FIXES_SRC) as mapboxgl.GeoJSONSource | undefined;
    const reconAcSrc = map.getSource(RECON_AIRCRAFT_SRC) as mapboxgl.GeoJSONSource | undefined;
    const reconVortexSrc = map.getSource(RECON_VORTEX_SRC) as mapboxgl.GeoJSONSource | undefined;
    if (reconOverlay) {
      reconTrackSrc?.setData(reconOverlay.tracks);
      reconFixesSrc?.setData({
        type: 'FeatureCollection',
        features: reconOverlay.fixes.map((f) => ({
          type: 'Feature',
          properties: {
            aircraft: f.aircraft,
            surfaceKt: f.surfaceKt,
            surfaceSource: f.surfaceSource,
            missionId: f.missionId,
            observedAt: f.observedAt,
          },
          geometry: { type: 'Point', coordinates: [f.lon, f.lat] },
        })),
      });
      reconAcSrc?.setData({
        type: 'FeatureCollection',
        features: reconOverlay.aircraft.map((ac) => ({
          type: 'Feature',
          properties: {
            aircraft: ac.aircraft,
            label: `${ac.aircraft} · ${Math.round(ac.peakSurfaceKt)} kt`,
          },
          geometry: { type: 'Point', coordinates: [ac.lon, ac.lat] },
        })),
      });
      reconVortexSrc?.setData({
        type: 'FeatureCollection',
        features: reconOverlay.vortexFixes.map((v) => ({
          type: 'Feature',
          properties: {
            aircraft: v.aircraft,
            pressureMb: v.pressureMb,
            maxFlWindKt: v.maxFlWindKt,
            observedAt: v.observedAt,
            missionId: v.missionId,
            label: v.pressureMb ? `EYE ${Math.round(v.pressureMb)} mb` : `EYE (${v.aircraft})`,
          },
          geometry: { type: 'Point', coordinates: [v.lon, v.lat] },
        })),
      });
    } else {
      const empty: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
      reconTrackSrc?.setData(empty);
      reconFixesSrc?.setData(empty);
      reconAcSrc?.setData(empty);
      reconVortexSrc?.setData(empty);
    }
    const focusSrc = map.getSource(IMPACT_FOCUS_SRC) as mapboxgl.GeoJSONSource | undefined;
    if (focusedCounty) {
      focusSrc?.setData({
        type: 'FeatureCollection',
        features: [
          {
            type: 'Feature',
            properties: { geoid: focusedCounty.geoid, label: `${focusedCounty.name}, ${focusedCounty.state}` },
            geometry: { type: 'Point', coordinates: [focusedCounty.lon, focusedCounty.lat] },
          },
        ],
      });
    } else {
      focusSrc?.setData({ type: 'FeatureCollection', features: [] });
    }
  }, [mapReady, hurricaneStorm, hurricaneTracks, activeHurricaneStormId, hurricaneImpact, focusedCounty, hazardOverlay, wildfireGeoJson, floodGeoJson, reconOverlay]);

  // Pan/zoom only when the focused county identity changes. Overlay refreshes and recon
  // polls re-enter the sync effect above and must not call easeTo or force zoom.
  const lastFocusedGeoidRef = useRef<string | null>(null);
  const focusedGeoid = focusedCounty?.geoid ?? null;
  const focusedLat = focusedCounty?.lat;
  const focusedLon = focusedCounty?.lon;
  useEffect(() => {
    const map = mapRef.current;
    if (!focusedGeoid) {
      lastFocusedGeoidRef.current = null;
      return;
    }
    if (!map || !mapReady || focusedLat == null || focusedLon == null) return;
    if (focusedGeoid === lastFocusedGeoidRef.current) return;
    lastFocusedGeoidRef.current = focusedGeoid;
    map.easeTo({
      center: [focusedLon, focusedLat],
      zoom: Math.max(map.getZoom(), 6.8),
      duration: 450,
    });
  }, [mapReady, focusedGeoid, focusedLat, focusedLon]);

  const pointsSignature = useMemo(
    () =>
      mergedPoints.length > 80
        ? `bulk:${mergedPoints.length}:${mergedPoints[0]?.geographyId ?? ''}`
        : mergedPoints.map((p) => `${p.geographyId}:${p.lon}:${p.lat}`).join('|'),
    [mergedPoints],
  );
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    if (isIndustryMode) {
      map.easeTo({ center: [-96, 37.8], zoom: 4.2, duration: 400 });
      return;
    }
    fitToPoints(map, mergedPoints);
  }, [mapReady, pointsSignature, isIndustryMode]);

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
        const sharePct = p.shareOfPortfolioPct ?? (totalTivM > 0 ? (p.tivM / totalTivM) * 100 : 0);
        const pBase = p.baselineTivM ?? null;
        const pDelta = p.deltaTivM != null ? p.deltaTivM : pBase != null ? p.tivM - pBase : null;
        const pPct =
          p.yoyPct != null
            ? p.yoyPct
            : pBase != null
              ? pBase > 1e-9
                ? ((p.tivM - pBase) / pBase) * 100
                : p.tivM > 1e-9
                  ? 100
                  : 0
              : null;
        setHover({
          feature: {
            geographyId: p.geographyId,
            name: p.name,
            level: placeLevel(p.geographyId),
            tileId: p.geographyId,
            tivM: p.tivM,
            baselineTivM: pBase,
            deltaTivM: pDelta,
            diffPct: pPct,
            metricValue: pickMetricValue(
              {
                tivM: p.tivM,
                locationCount: p.locationCount ?? 0,
                sharePct,
                marketSharePct: p.clientMarketSharePct ?? null,
                yoyPct: pPct,
                deltaTivM: pDelta,
              },
              metric,
              activeDiff,
            ),
            locationCount: p.locationCount ?? 0,
            baselineLocationCount: p.baselineLocationCount ?? null,
            sharePct,
            marketSharePct: p.clientMarketSharePct ?? null,
            industryTivM: p.industryTivM ?? null,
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
      const isCounty = grain === 'county';
      const targetLayer = resolveActiveChoroplethLayer(grain, mapDisplay);
      const feats = map.queryRenderedFeatures(e.point, { layers: [targetLayer] });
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
      if (interactionModeRef.current === 'draw-shape') {
        onDrawVertexRef.current?.(e.lngLat.lng, e.lngLat.lat);
        return;
      }
      if (interactionModeRef.current === 'wildfire-radius') {
        onRadiusPickRef.current?.(e.lngLat.lng, e.lngLat.lat);
        return;
      }
      const outsideHits = map.queryRenderedFeatures(e.point, { layers: [`${OUTSIDE_US}-circles`] });
      const outsideId = outsideHits[0]?.properties?.geographyId;
      if (outsideId && outsideById.has(String(outsideId))) {
        onSelectRef.current?.(outsideById.get(String(outsideId))!);
        return;
      }
      const isCounty = grain === 'county';
      const targetLayer = resolveActiveChoroplethLayer(grain, mapDisplay);
      const feats = map.queryRenderedFeatures(e.point, { layers: [targetLayer] });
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
  }, [mapReady, totalTivM, painted, grain, mapDisplay, metric, activeDiff]);

  // Sync custom drawn shape & wildfire radius circle overlays + interactive mode cursor/dblclick
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const drawSrc = map.getSource(DRAWN_SHAPE_SRC) as mapboxgl.GeoJSONSource | undefined;
    drawSrc?.setData(drawnShapeGeoJson ?? { type: 'FeatureCollection', features: [] });
  }, [mapReady, drawnShapeGeoJson]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const radSrc = map.getSource(WF_RADIUS_SRC) as mapboxgl.GeoJSONSource | undefined;
    radSrc?.setData(wildfireRadiusGeoJson ?? { type: 'FeatureCollection', features: [] });
  }, [mapReady, wildfireRadiusGeoJson]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const canvas = map.getCanvas();
    canvas.style.cursor = interactionMode === 'default' ? '' : 'crosshair';
    const onDblClick = (e: mapboxgl.MapMouseEvent) => {
      if (interactionModeRef.current === 'draw-shape') {
        e.preventDefault();
        onDrawFinishRef.current?.();
      }
    };
    map.on('dblclick', onDblClick);
    return () => {
      map.off('dblclick', onDblClick);
      canvas.style.cursor = '';
    };
  }, [mapReady, interactionMode]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    let popup: mapboxgl.Popup | null = null;
    const layers = [`${RECON_FIXES_SRC}-pts`, `${RECON_VORTEX_SRC}-ring`];
    const onMove = (e: mapboxgl.MapMouseEvent) => {
      const present = layers.filter((id) => map.getLayer(id));
      if (!present.length) return;
      const hit = map.queryRenderedFeatures(e.point, { layers: present })[0];
      if (!hit?.properties) {
        popup?.remove();
        popup = null;
        return;
      }
      const props = hit.properties as Record<string, unknown>;
      const html = hit.layer?.id === `${RECON_VORTEX_SRC}-ring` ? vortexHoverHtml(props) : reconHoverHtml(props);
      if (!popup) popup = new mapboxgl.Popup({ closeButton: false, closeOnClick: false, offset: 10 });
      popup.setLngLat(e.lngLat).setHTML(html);
      if (!popup.isOpen()) popup.addTo(map);
    };
    map.on('mousemove', onMove);
    return () => {
      map.off('mousemove', onMove);
      popup?.remove();
    };
  }, [mapReady]);

  const zoneLabel = mergedPoints.length === 1 ? 'zone' : 'zones';
  const metricTitle = activeDiff
    ? activeDiff.title ??
      (activeDiff.kind === 'YOY'
        ? activeDiff.unit === 'USD_M'
          ? `YoY Δ TIV (${currency})`
          : 'YoY Change'
        : activeDiff.unit === 'USD_M'
          ? `EDM vs CEDE Δ TIV (${currency})`
          : 'EDM vs CEDE Δ %')
    : metric === 'LOCATION_COUNT'
      ? 'Location Count'
      : metric === 'CONCENTRATION'
        ? 'Concentration'
        : metric === 'MARKET_SHARE'
          ? 'Client Market Share'
          : isIndustryMode
            ? `Industry TIV (${currency})`
            : `TIV Scale (${currency})`;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: hideHeader ? 0 : 8, height: fillContainer ? '100%' : undefined }}>
      {!hideHeader && (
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
      )}
      <div
        role="img"
        aria-label={title}
        style={{
          position: 'relative',
          height: fillContainer ? '100%' : height,
          flex: fillContainer ? '1 1 0%' : undefined,
          borderRadius: fillContainer ? 0 : 8,
          border: fillContainer ? 'none' : '1px solid #cbd5e1',
          background: '#e8eef5',
          overflow: 'hidden',
        }}
        onMouseLeave={() => setHover(null)}
      >
        {hasToken ? (
          <>
            <div ref={containerRef} style={{ position: 'absolute', inset: 0 }} />
            {weatherLayers?.showWindHeatmap && weatherLayers.windMode && (
              <WindMapLegend mode={weatherLayers.windMode} hazardActive={Boolean(hazardOverlay)} />
            )}
            {mapReady && weatherLayers && (
              <>
                <LiveImageryLayer
                  map={mapRef.current}
                  showSatellite={weatherLayers.showSatellite}
                  showRadar={weatherLayers.showRadar}
                  showLightning={weatherLayers.showLightning}
                  onStatusChange={weatherLayers.onImageryStatus}
                />
                <LiveWeatherOverlayLayer
                  map={mapRef.current}
                  windCells={weatherLayers.windCells}
                  windStepDeg={weatherLayers.windStepDeg}
                  windMode={weatherLayers.windMode}
                  showWindHeatmap={weatherLayers.showWindHeatmap}
                  windObs={weatherLayers.windObs}
                  sstPoints={weatherLayers.sstPoints}
                  showSst={weatherLayers.showSst}
                  buoys={weatherLayers.buoys}
                  landStations={weatherLayers.landStations}
                  showObsStations={weatherLayers.showObsStations}
                  bundle={weatherLayers.liveBundle}
                  showNhcGis={weatherLayers.showNhcGis}
                  firmsPoints={weatherLayers.firmsPoints}
                  firmsShapes={weatherLayers.firmsShapes}
                  nwmInundation={weatherLayers.nwmInundation}
                />
                <TWOLayer
                  map={mapRef.current}
                  show={weatherLayers.showGtwo}
                  data={weatherLayers.gtwoData}
                />
                <ModelTrackLayer
                  map={mapRef.current}
                  show={weatherLayers.showModelTracks}
                  data={weatherLayers.modelTracksData}
                />
                <StrikeProbabilityLayer
                  map={mapRef.current}
                  show={weatherLayers.showStrikeProb}
                  data={weatherLayers.ensembleRiskData}
                />
                <WindParticleLayer
                  map={mapRef.current}
                  enabled={weatherLayers.showWindParticles && weatherLayers.showWindHeatmap}
                  cells={weatherLayers.particleCells}
                  bbox={weatherLayers.windBbox}
                  stepDeg={weatherLayers.windStepDeg}
                />
              </>
            )}
          </>
        ) : (
          <div style={{ padding: 12, overflow: 'auto', height: '100%', background: '#ffffff', color: '#0f172a' }}>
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
            <table className="map-fallback-table">
              <thead>
                <tr style={{ textAlign: 'left', borderBottom: '1px solid #e2e8f0' }}>
                  <SortableTh column="geo" sort={fallbackSort} onSort={onFallbackSort}>Geography</SortableTh>
                  {activeDiff ? (
                    <>
                      <SortableTh column="baseline" sort={fallbackSort} onSort={onFallbackSort} className="num">
                        {activeDiff.baselineLabel}
                      </SortableTh>
                      <SortableTh column="tiv" sort={fallbackSort} onSort={onFallbackSort} className="num">
                        {activeDiff.currentLabel}
                      </SortableTh>
                      <SortableTh column="delta" sort={fallbackSort} onSort={onFallbackSort} className="num">
                        Δ TIV
                      </SortableTh>
                      <SortableTh column="pct" sort={fallbackSort} onSort={onFallbackSort} className="num">
                        Δ %
                      </SortableTh>
                    </>
                  ) : (
                    <>
                      <SortableTh column="tiv" sort={fallbackSort} onSort={onFallbackSort} className="num">TIV</SortableTh>
                      <SortableTh column="locations" sort={fallbackSort} onSort={onFallbackSort} className="num">Locations</SortableTh>
                    </>
                  )}
                </tr>
              </thead>
              <tbody>
                {sortBy(mergedPoints.slice(0, 60), fallbackSort, (p, column) => {
                  switch (column) {
                    case 'geo':
                      return p.name;
                    case 'baseline':
                      return p.baselineTivM ?? 0;
                    case 'tiv':
                      return p.tivM;
                    case 'delta':
                      return p.deltaTivM ?? (p.baselineTivM != null ? p.tivM - p.baselineTivM : 0);
                    case 'pct':
                      return p.yoyPct ?? 0;
                    case 'locations':
                      return p.locationCount ?? 0;
                    default:
                      return null;
                  }
                }).map((p) => {
                  const rowDelta = p.deltaTivM ?? (p.baselineTivM != null ? p.tivM - p.baselineTivM : 0);
                  const rowPct = p.yoyPct ?? 0;
                  return (
                    <tr
                      key={p.geographyId}
                      onClick={() => onSelectRef.current?.(p)}
                      style={{
                        cursor: onSelectGeo ? 'pointer' : undefined,
                        background: p.geographyId === selectedGeoId ? '#e0ecff' : undefined,
                      }}
                    >
                      <td style={{ padding: '4px 8px' }}>{p.name}</td>
                      {activeDiff ? (
                        <>
                          <td style={{ padding: '4px 8px', textAlign: 'right' }}>
                            {formatTivShort(p.baselineTivM ?? 0, currency)}
                          </td>
                          <td style={{ padding: '4px 8px', textAlign: 'right' }}>
                            {formatTivShort(p.tivM, currency)}
                          </td>
                          <td
                            style={{
                              padding: '4px 8px',
                              textAlign: 'right',
                              fontWeight: 600,
                              color: rowDelta > 0.005 ? '#1d4ed8' : rowDelta < -0.005 ? '#b91c1c' : '#475569',
                            }}
                          >
                            {formatSignedTivShort(rowDelta, currency)}
                          </td>
                          <td
                            style={{
                              padding: '4px 8px',
                              textAlign: 'right',
                              fontWeight: 600,
                              color: rowPct > 0.05 ? '#1d4ed8' : rowPct < -0.05 ? '#b91c1c' : '#475569',
                            }}
                          >
                            {rowPct >= 0 ? '+' : ''}
                            {rowPct.toFixed(1)}%
                          </td>
                        </>
                      ) : (
                        <>
                          <td style={{ padding: '4px 8px', textAlign: 'right' }}>{formatTivShort(p.tivM, currency)}</td>
                          <td style={{ padding: '4px 8px', textAlign: 'right' }}>{fmtNum(p.locationCount ?? 0, 0)}</td>
                        </>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {hover && (
          <div
            style={{
              position: 'absolute',
              left: Math.min(Math.max(hover.x + 14, 8), Math.max(8, (containerRef.current?.clientWidth ?? 520) - 250)),
              top: Math.min(Math.max(hover.y + 14, 8), Math.max(8, (containerRef.current?.clientHeight ?? height) - 160)),
              background: 'rgba(255,255,255,0.97)',
              border: '1px solid #cbd5e1',
              borderRadius: 6,
              padding: '8px 10px',
              fontSize: '0.78rem',
              maxWidth: 280,
              boxShadow: '0 4px 10px rgba(15, 23, 42, 0.14)',
              pointerEvents: 'none',
              zIndex: 7,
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
                {metricTitle}
              </div>
              <div style={{ fontWeight: 700 }}>
                {formatMetricVal(hover.feature.metricValue, metric, currency, activeDiff)}
              </div>
            </div>
            {activeDiff ? (
              <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 4, marginTop: 6, fontSize: 11 }}>
                {hover.feature.baselineTivM != null && (
                  <>
                    <span>{activeDiff.baselineLabel}</span>
                    <strong>{formatTivShort(hover.feature.baselineTivM, currency)}</strong>
                  </>
                )}
                <span>{activeDiff.currentLabel}</span>
                <strong>{formatTivShort(hover.feature.tivM, currency)}</strong>
                {hover.feature.deltaTivM != null && (
                  <>
                    <span>Δ TIV</span>
                    <strong
                      style={{
                        color:
                          hover.feature.deltaTivM > 0.005
                            ? '#1d4ed8'
                            : hover.feature.deltaTivM < -0.005
                              ? '#b91c1c'
                              : '#0f172a',
                      }}
                    >
                      {formatSignedTivShort(hover.feature.deltaTivM, currency)}
                    </strong>
                  </>
                )}
                {hover.feature.diffPct != null && (
                  <>
                    <span>Δ %</span>
                    <strong
                      style={{
                        color:
                          hover.feature.diffPct > 0.05
                            ? '#1d4ed8'
                            : hover.feature.diffPct < -0.05
                              ? '#b91c1c'
                              : '#0f172a',
                      }}
                    >
                      {hover.feature.diffPct >= 0 ? '+' : ''}
                      {hover.feature.diffPct.toFixed(1)}%
                    </strong>
                  </>
                )}
                {(hover.feature.locationCount > 0 || (hover.feature.baselineLocationCount ?? 0) > 0) && (
                  <>
                    <span>Locations</span>
                    <strong>
                      {hover.feature.baselineLocationCount != null
                        ? `${fmtNum(hover.feature.baselineLocationCount, 0)} → ${fmtNum(hover.feature.locationCount, 0)}`
                        : fmtNum(hover.feature.locationCount, 0)}
                    </strong>
                  </>
                )}
                {hover.feature.perils.length > 0 && (
                  <>
                    <span>Perils</span>
                    <strong>{hover.feature.perils.join(', ')}</strong>
                  </>
                )}
              </div>
            ) : (
              <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 4, marginTop: 6, fontSize: 11 }}>
                <span>TIV</span>
                <strong>{formatTivShort(hover.feature.tivM, currency)}</strong>
                <span>Share</span>
                <strong>{hover.feature.sharePct.toFixed(1)}%</strong>
                {hover.feature.locationCount > 0 && (
                  <>
                    <span>Locations</span>
                    <strong>{fmtNum(hover.feature.locationCount, 0)}</strong>
                  </>
                )}
                {hover.feature.marketSharePct !== null && !isIndustryMode && (
                  <>
                    <span>Client Market Share</span>
                    <strong>{hover.feature.marketSharePct.toFixed(2)}%</strong>
                  </>
                )}
                {hover.feature.perils.length > 0 && (
                  <>
                    <span>Perils</span>
                    <strong>{hover.feature.perils.join(', ')}</strong>
                  </>
                )}
              </div>
            )}
          </div>
        )}

        {/* PerilVista Hurricane Track Hover Tooltip */}
        {hoveredTrack && (
          <div
            style={{
              position: 'absolute',
              left: Math.min(hoveredTrack.x + 14, 900),
              top: Math.min(hoveredTrack.y + 14, 620),
              pointerEvents: 'none',
              zIndex: 8,
              background: 'rgba(255, 255, 255, 0.97)',
              border: '1px solid #cbd5e1',
              borderRadius: 6,
              padding: '7px 10px',
              boxShadow: '0 4px 12px rgba(15, 23, 42, 0.14)',
              color: '#0f172a',
              fontSize: 11.5,
              minWidth: 195,
            }}
          >
            <div style={{ fontWeight: 700 }}>
              {hoveredTrack.name} ({hoveredTrack.year})
            </div>
            <div style={{ color: '#64748b', fontSize: 10.5, marginTop: 1 }}>
              Landfall: {hurricaneLandfallText(hoveredTrack)}
            </div>
            <div style={{ borderTop: '1px solid #e2e8f0', margin: '5px 0 4px' }} />
            <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 4, fontSize: 11 }}>
              <span style={{ color: '#475569' }}>Peak wind</span>
              <strong>{hoveredTrack.peakWindKt} kt</strong>
              <span style={{ color: '#475569' }}>Segment wind</span>
              <strong>
                {hoveredTrack.windKt} kt — {SAFFIR_SIMPSON_LABEL[hoveredTrack.cat] ?? '—'}
              </strong>
            </div>
            <div style={{ fontSize: 10, color: '#2563eb', marginTop: 4, fontWeight: 600 }}>
              Click track for county wind-field impact
            </div>
          </div>
        )}

        {/* Primary Choropleth Legend */}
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
              {metricTitle}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {rampStops.map((s, idx) => (
                <span key={idx} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <span style={{ width: 11, height: 11, borderRadius: 2, background: s.color, border: '1px solid rgba(15,23,42,0.18)', display: 'inline-block' }} />
                  <span>
                    {metric === 'TIV' && !activeDiff
                      ? s.value >= 1000
                        ? fmtMoneyB(s.value / 1000, 1, { currency })
                        : fmtMoneyM(s.value, 0, { currency })
                      : formatMetricVal(s.value, metric, currency, activeDiff)}
                  </span>
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Active Hazard / Overlay Legend (bottom-right) */}
        {(hazardOverlay || hurricaneStorm || wildfireGeoJson || floodGeoJson) && (
          <div
            style={{
              position: 'absolute',
              right: 10,
              bottom: 28,
              background: 'rgba(255, 255, 255, 0.96)',
              border: '1px solid #cbd5e1',
              borderRadius: 6,
              padding: '6px 9px',
              boxShadow: '0 2px 6px rgba(15, 23, 42, 0.12)',
              color: '#0f172a',
              fontSize: 10.5,
              zIndex: 5,
              display: 'flex',
              flexDirection: 'column',
              gap: 4,
              maxWidth: 420,
            }}
          >
            {hurricaneStorm && (
              <div>
                <div style={{ fontWeight: 700, color: '#0f172a' }}>
                  {hurricaneStorm.name} ({hurricaneStorm.year}) · {hurricaneLandfallText(hurricaneStorm)} ({hurricaneStorm.peakWindMph} mph)
                </div>
                <div style={{ display: 'flex', gap: 6, marginTop: 2, fontSize: 10, color: '#475569' }}>
                  <span><b style={{ color: '#dc2626' }}>■</b> 64kt</span>
                  <span><b style={{ color: '#f59e0b' }}>■</b> 50kt</span>
                  <span><b style={{ color: '#38bdf8' }}>■</b> 34kt</span>
                </div>
              </div>
            )}
            {hazardOverlay && (
              <div>
                <div style={{ fontWeight: 700 }}>{hazardOverlay.legend.title}</div>
                <div style={{ display: 'flex', gap: 3, marginTop: 3 }}>
                  {hazardOverlay.legend.palette.map((c, i) => (
                    <span key={i} style={{ width: 18, height: 7, borderRadius: 2, background: c }} />
                  ))}
                </div>
                <div style={{ fontSize: 9.5, color: '#64748b', marginTop: 2 }}>
                  {hazardOverlay.legend.rawMin} – {hazardOverlay.legend.rawMax} {hazardOverlay.legend.unit}
                </div>
              </div>
            )}
            {wildfireGeoJson && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <span style={{ width: 10, height: 10, background: '#ea580c', borderRadius: 2, display: 'inline-block' }} />
                <span>Wildfire Perimeters ({wildfireGeoJson.features.length})</span>
              </div>
            )}
            {floodGeoJson && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <span style={{ width: 10, height: 10, background: '#1d4ed8', borderRadius: 2, display: 'inline-block' }} />
                <span>Flood Alert Polygons ({floodGeoJson.features.length})</span>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
