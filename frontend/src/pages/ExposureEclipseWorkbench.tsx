import { useMutation, useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { ActorNameControl } from '../audit/ActorNameControl';
import {
  ExposureMap,
  SAFFIR_SIMPSON_COLORS,
  type ExposureMapDiffConfig,
  type ExposureMapMetric,
  type ExposureMapPoint,
  type HazardOverlayData,
  type HurricaneOverlayStorm,
  type ReconOverlayData,
} from '../components/ExposureMap';
import {
  CENTER_MIN,
  DRAWER_HEIGHT,
  LEFT_PANE,
  RIGHT_PANE,
  clampPane,
  drawerHeightLimit,
  fetchDrawerHeight,
  fetchPaneWidths,
  nextDrawerHeight,
  nextPaneWidth,
  readDrawerHeight,
  readPaneWidths,
  writeDrawerHeight,
  writePaneWidths,
  type PaneWidths,
} from '../components/exposureMap/paneLayout';
import type {
  BuoyObs,
  EnsembleRiskResponse,
  GTWOResponse,
  ImageryStatus,
  LandStationObs,
  LiveStormBundle,
  ModelTracksResponse,
  ObservedWindFieldResponse,
  SSTPoint,
  ShapeTivResponse,
  WindDiffGridResponse,
  WindGridCell,
  WindMapMode,
  WindModelGrid,
} from '../components/exposureMap/weatherTypes';
import { liveFeedStormIdOf } from '../components/exposureMap/liveStormId';
import { windDiffKindForMode } from '../components/exposureMap/windDiff';
import { HurricaneControls } from '../components/HurricaneControls';
import { SortableTh } from '../components/SortableTh';
import {
  HurricaneImpactPanel,
  type HurricaneImpactResponse,
  type PricedCounty,
} from '../components/HurricaneImpactPanel';
import { LiveStormPanel, type LiveStormsListResponse } from '../components/LiveStormPanel';
import { ProgrammeBreadcrumb, type WorkflowTab } from '../components/ProgrammeBreadcrumb';
import { ProgrammeHeader } from '../components/ProgrammeHeader';
import {
  customCountyLoss,
  fetchSshws,
  loadSshws,
  pcsCountyLoss,
  saveSshws,
  type DamageModel,
  type SshwsAssumptions,
} from '../utils/hurricaneLoss';
import '../styles/workbench-scope.css';
import '../styles/exposure-eclipse.css';
import type { ProgrammeDeal } from '../types/contracts';
import { fmtNum, fmtPct, fmtRatioPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { csvTextCell } from '../utils/csvCell';

interface ExposureGeoRow extends ExposureMapPoint {
  buildingM: number;
  contentsM: number;
  biM: number;
  coastalBand: string;
  priorTivM?: number | null;
  yoyDeltaTivM?: number | null;
  priorLocationCount?: number | null;
}

interface ExposureClientDetail {
  programmeId: string;
  exposureEclipseProgrammeId: string;
  cedentId: string;
  cedentName: string;
  programmeName: string;
  treatyYear: number;
  office: string;
  status: string;
  structure: string;
  currency: string;
  serverName: string;
  edmDatabaseName: string;
  sourceFileName?: string;
  ertStatus: string;
  totalTivM: number;
  priorTivM: number | null;
  yoyTivDeltaM?: number | null;
  yoyTivChangePct: number | null;
  priorProgrammeId?: string | null;
  priorProgrammeName?: string | null;
  priorTreatyYear?: number | null;
  priorUniqueCode?: string | null;
  priorEdmDatabaseName?: string | null;
  locationCount: number;
  locationCountProvided?: boolean;
  demoData?: boolean;
  limitM: number;
  attachmentM: number;
  signedLine: number;
  regionPerils: string[];
  perils: string[];
  granularTivM: Record<string, number>;
  segmentTivM: Record<string, number>;
  linkedEdmDatabaseName: string | null;
  linkedViaCatModelJob: string | null;
  geographies: ExposureGeoRow[];
  yoyGeographies?: ExposureGeoRow[];
  constructionMix: Record<string, number>;
  yearBuiltMix?: Record<string, number>;
  storiesMix?: Record<string, number>;
  distanceToCoastMix: Record<string, number>;
  layers: {
    layerId: string;
    layerCode: string;
    layerType: string;
    name: string;
    attachmentM: number;
    limitM: number;
    signedLine: number;
  }[];
}

interface ScenarioPreset {
  presetId: string;
  name: string;
  category: string;
  peril: string;
  regionPerils: string[];
  windMph: number | null;
  defaultDamageRatio: number;
  exposedFraction: number;
  description: string;
}

interface PushExposureResponse {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  exposureEclipseProgrammeId: string;
  currency: string;
  mode: string;
  curveSetId: string;
  curveSetLabel: string;
  regionPerilsEvaluated: string[];
  eventPeril?: string | null;
  eventRegions?: string[];
  eventRegionPerils?: string[];
  filteredOutLayerCount?: number;
  totalTivM: number;
  exposedTivM: number;
  exposedFraction: number;
  effectiveDamageRatio: number;
  groundUpLossM: number;
  lossBandM: { mean: number; p10: number; p50: number; p90: number };
  tivBySegmentM: Record<string, number>;
  tivByRegionPerilM: Record<string, number>;
  scenarios: {
    label: string | null;
    tivM: number | null;
    damageRatio: number | null;
    groundUpLossM: number;
    totalCededM: number;
    cedentNetLossM: number;
    layers: {
      layerId: string | null;
      layerCode: string | null;
      layerType: string;
      name: string | null;
      deductibleM: number;
      limitM: number;
      share: number;
      lossToLayerM: number;
      cededLossM: number;
      exhausted: boolean;
      filteredOut?: boolean;
      filterReason?: string | null;
      upstreamFilters?: string[];
    }[];
  }[];
  payoutSweep: {
    label: string | null;
    damageRatio: number | null;
    groundUpLossM: number;
    totalCededM: number;
    cedentNetLossM: number;
  }[];
  deterministicTrace: {
    totalGroundUp: number;
    totalCeded: number;
    totalRipDue: number;
    totalNetRetained: number;
    layerStatements: {
      layerId: string;
      layerName: string;
      layerType: string;
      totalSubjectLoss: number;
      totalCededLoss: number;
      totalRipDue: number;
      steps: {
        lossId: string;
        eventName: string;
        subjectLoss: number;
        cededLoss: number;
        ripDue: number;
        stateAfter: {
          remainingAggLimit: number;
          aggDeductibleEroded: number;
          reinstatementsUsed: number;
          exhausted: boolean;
        };
      }[];
    }[];
    manifest: { manifestId: string; outputHash: string };
  } | null;
  notes: string[];
}

interface PortfolioExposureResponse {
  currency: string;
  programmeCount: number;
  cedentCount: number;
  totalTivM: number;
  totalLocations: number | null;
  locationsProvided?: boolean;
  demoTivM?: number;
  realTivM?: number;
  demoProgrammeCount?: number;
  demoSeed?: { running: boolean; done: number; total: number };
  attributeExclusion?: { excludedProgrammeCount: number; excludedTivM: number };
  availableByOccupancyM?: Record<string, number>;
  availableByConstructionM?: Record<string, number>;
  availableByYearBuiltM?: Record<string, number>;
  availableByStoriesM?: Record<string, number>;
  availableByCoastalBandM?: Record<string, number>;
  byRegionPerilM: Record<string, number>;
  byPerilM: Record<string, number>;
  bySegmentM: Record<string, number>;
  byOccupancyM?: Record<string, number>;
  byConstructionM?: Record<string, number>;
  byYearBuiltM?: Record<string, number>;
  byStoriesM?: Record<string, number>;
  byCoastalBandM?: Record<string, number>;
  byStatusM?: Record<string, number>;
  availableStatuses?: string[];
  statusCounts?: Record<string, number>;
  availablePerils?: string[];
  availableRegions?: string[];
  availableOffices?: string[];
  availableCedents?: string[];
  mapFeatures: (ExposureMapPoint & { topCedents: string[] })[];
  clients: {
    programmeId: string;
    cedentName: string;
    programmeName: string;
    treatyYear: number;
    office: string;
    status: string;
    structure: string;
    totalTivM: number;
    locationCount: number;
    limitM: number;
    attachmentM: number;
    signedLine: number;
    perils: string[];
    edmDatabaseName: string;
    linkedViaCatModelJob: string | null;
  }[];
}

interface IndustryExposureResponse {
  datasetId: string;
  cedentId: string;
  cedentName: string;
  currency: string;
  source: string;
  segment: 'BUNDLED' | 'RESIDENTIAL' | 'COMMERCIAL' | 'AUTO';
  countyCount: number;
  totalTivM: number;
  segmentTotalsM: Record<string, number>;
  note: string;
  mapFeatures: (ExposureMapPoint & { residentialM?: number; commercialM?: number; autoM?: number })[];
}

interface HurricaneListResponse {
  live?: boolean;
  count: number;
  matchedTotal?: number;
  catalogTotal?: number;
  storms: HurricaneOverlayStorm[];
  source: string;
}

const EVENT_PERIL_OPTIONS: { code: string; label: string }[] = [
  { code: 'WS', label: 'WS · Hurricane / Windstorm' },
  { code: 'EQ', label: 'EQ · Earthquake' },
  { code: 'CS', label: 'CS · Convective Storm / Tornado' },
  { code: 'WF', label: 'WF · Wildfire' },
  { code: 'WT', label: 'WT · Winterstorm' },
  { code: 'FL', label: 'FL · Flood' },
];

const EVENT_REGION_OPTIONS: { code: string; label: string }[] = [
  { code: 'US-FL', label: 'US-FL · Florida' },
  { code: 'US-TX', label: 'US-TX · Texas / Gulf' },
  { code: 'US-SE', label: 'US-SE · US Southeast' },
  { code: 'US-NE', label: 'US-NE · US Northeast' },
  { code: 'US-CA', label: 'US-CA · California' },
  { code: 'US-PNW', label: 'US-PNW · Pacific NW' },
  { code: 'US-MW', label: 'US-MW · US Midwest' },
  { code: 'EU-DE', label: 'EU-DE · Europe' },
  { code: 'JP-TY', label: 'JP-TY · Japan Wind' },
  { code: 'JP-KANTO', label: 'JP-KANTO · Japan Kanto' },
  { code: 'AU-QLD', label: 'AU-QLD · Australia QLD' },
];

interface DrawnShapeTivProgrammeRow {
  programmeId: string;
  programmeName: string;
  cedentName: string;
  tivM: number;
}

interface DrawnShapeTivResponse {
  currency: string;
  peril: string | null;
  totalTivM: number;
  programmesImpacted: number;
  countiesTouched: number;
  statesTouched: string[];
  locationSource: string;
  byClient: { cedentName: string; tivM: number; programmeCount: number; programmeId?: string; programmeIds?: string[] }[];
  byProgramme?: DrawnShapeTivProgrammeRow[];
}

interface WildfireRadiusClauseResponse {
  currency: string;
  centerLat: number;
  centerLon: number;
  radiusMiles: number;
  circleGeoJson: GeoJSON.FeatureCollection;
  matchedFires: {
    fireId: string;
    name: string;
    state: string;
    acres: number;
    containmentPct: number | null;
    distanceMiles: number;
    lat: number;
    lon: number;
  }[];
  summary: {
    matchedFireCount: number;
    clientsImpacted: number;
    clientsInCircle: number;
    programmesInCircle: number;
    totalBurningFireTivM: number;
    totalCircleTivM: number;
    locationSource: string;
  };
  byClient: {
    cedentName: string;
    burningFireTivM: number;
    circleTivM: number;
    burningFireLocations: number;
    circleLocations: number;
    programmeCount: number;
    matchedFires: string[];
  }[];
  byProgramme?: {
    programmeId: string;
    cedentName: string;
    programmeName: string;
    burningFireTivM: number;
    circleTivM: number;
    matchedFires: string[];
  }[];
  notes: string[];
}

const WIND_GEN_HUBS: { label: string; lat: number; lon: number; heading: number }[] = [
  { label: 'Miami, FL', lat: 25.76, lon: -80.19, heading: 305 },
  { label: 'Tampa Bay, FL', lat: 27.77, lon: -82.64, heading: 40 },
  { label: 'Houston / Galveston, TX', lat: 29.30, lon: -94.80, heading: 340 },
  { label: 'New Orleans, LA', lat: 29.95, lon: -90.07, heading: 350 },
  { label: 'Charleston, SC', lat: 32.78, lon: -79.93, heading: 325 },
  { label: 'Long Island, NY', lat: 40.65, lon: -73.50, heading: 15 },
];

interface WildfireOverlayResponse {
  live: boolean;
  source: string;
  perimeters: GeoJSON.FeatureCollection;
  activeFires?: { lat: number; lon: number; frpMw: number | null; satellite: string; acquiredAt: string }[];
  heatShapes?: GeoJSON.FeatureCollection;
  affectedStates: { state: string; fireCount: number; acres: number }[];
  counts: { perimeters: number; activeFires?: number; heatShapes?: number };
  notes: string[];
}

interface FloodOverlayResponse {
  live: boolean;
  minSeverity: string;
  source: string;
  alerts: GeoJSON.FeatureCollection;
  inundation?: GeoJSON.FeatureCollection;
  inundationMeta?: { available: boolean; truncated: boolean; referenceTime: string | null };
  counts: { alerts: number; inundation?: number };
  notes: string[];
}

interface StressDimensionRow {
  key: string;
  programmeCount: number;
  impactedCount: number;
  exposedTivM: number;
  groundUpLossM: number;
  grossCededLossM: number;
  retroRecoveryM: number;
  netBookLossM: number;
}

interface PortfolioStressTestResponse {
  currency: string;
  eventKind: string;
  eventName: string;
  eventPeril: string | null;
  eventRegions: string[];
  eventRegionPerils: string[];
  curveSetId: string;
  summary: {
    programmesEvaluated: number;
    programmesImpacted: number;
    programmesFilteredOut: number;
    programmesNoOverlap: number;
    layersAttached: number;
    layersExhausted: number;
    layersFilteredOut: number;
    totalBookTivM: number;
    demoTivM?: number;
    realTivM?: number;
    occupancyProvided?: boolean;
    attributeExclusion?: { excludedProgrammeCount: number; excludedTivM: number };
    exposedTivM: number;
    totalGroundUpLossM: number;
    grossCededLossM: number;
    retroRecoveryM: number;
    netBookLossM: number;
    lossBandM: { mean: number; p10: number; p50: number; p90: number };
  };
  byCounty: {
    geographyId: string;
    name: string;
    state: string;
    region: string;
    lat: number;
    lon: number;
    peakWindMph: number;
    exposedTivM: number;
    groundUpLossM: number;
    attributedCededLossM: number;
    shareOfLossPct: number;
    programmeCount: number;
    cedents: string[];
  }[];
  byState: {
    state: string;
    region: string;
    peakWindMph: number;
    exposedTivM: number;
    groundUpLossM: number;
    attributedCededLossM: number;
    shareOfLossPct: number;
    countyCount: number;
    programmeCount: number;
  }[];
  byOffice: StressDimensionRow[];
  byCedent: StressDimensionRow[];
  byStatus: StressDimensionRow[];
  byStructure: StressDimensionRow[];
  programmes: {
    programmeId: string;
    cedentName: string;
    programmeName: string;
    treatyYear: number;
    office: string;
    status: string;
    direction: string;
    structure: string;
    demoData?: boolean;
    currency: string;
    totalTivM: number;
    exposedTivM: number;
    peakWindMph: number;
    groundUpLossM: number;
    cededLossM: number;
    impactStatus: 'EXHAUSTED' | 'ATTACHED' | 'CLEAN' | 'FILTERED_OUT' | 'NO_OVERLAP';
    layersTotal: number;
    layersAttached: number;
    layersExhausted: number;
    layersFilteredOut: number;
    topCounty: string | null;
  }[];
  notes: string[];
}

const BACKTEST_HURRICANES: { stormId: string; label: string; region: string }[] = [
  { stormId: 'AL092022', label: 'Hurricane Ian (2022 · Cat 4 FL)', region: 'US-FL' },
  { stormId: 'AL142024', label: 'Hurricane Milton (2024 · Cat 3 FL)', region: 'US-FL' },
  { stormId: 'AL092024', label: 'Hurricane Helene (2024 · Cat 4 FL/SE)', region: 'US-FL' },
  { stormId: 'AL041992', label: 'Hurricane Andrew (1992 · Cat 5 FL/LA)', region: 'US-FL' },
  { stormId: 'AL142018', label: 'Hurricane Michael (2018 · Cat 5 FL)', region: 'US-FL' },
  { stormId: 'AL112017', label: 'Hurricane Irma (2017 · Cat 4 FL)', region: 'US-FL' },
  { stormId: 'AL122005', label: 'Hurricane Katrina (2005 · Cat 3 LA/MS)', region: 'US-TX' },
  { stormId: 'AL092021', label: 'Hurricane Ida (2021 · Cat 4 LA)', region: 'US-TX' },
  { stormId: 'AL132020', label: 'Hurricane Laura (2020 · Cat 4 LA/TX)', region: 'US-TX' },
  { stormId: 'AL092017', label: 'Hurricane Harvey (2017 · Cat 4 TX)', region: 'US-TX' },
  { stormId: 'AL092008', label: 'Hurricane Ike (2008 · Cat 2 TX)', region: 'US-TX' },
  { stormId: 'AL182012', label: 'Hurricane Sandy (2012 · NE)', region: 'US-NE' },
];

interface PortfolioGeographyDetailResponse {
  geographyId: string;
  name: string;
  level: 'state' | 'county' | 'zone';
  currency: string;
  totalTivM: number;
  locationCount: number | null;
  locationCountProvided?: boolean;
  programmeCount: number;
  shareOfBookPct: number;
  industryTivM?: number | null;
  clientMarketSharePct?: number | null;
  programmes: {
    programmeId: string;
    cedentName: string;
    programmeName: string;
    treatyYear: number;
    office: string;
    status: string;
    structure: string;
    currency: string;
    tivM: number;
    shareOfAreaPct: number;
    locationCount: number;
    perils: string[];
    limitM: number;
    attachmentM: number;
    signedLine: number;
  }[];
  byOccupancyM: Record<string, number>;
  byConstructionM: Record<string, number>;
  byYearBuiltM: Record<string, number>;
  byStoriesM: Record<string, number>;
  byCoastalBandM: Record<string, number>;
}

interface ProgrammeGeographyDetailResponse {
  programmeId: string;
  geographyId: string;
  name: string;
  level: 'state' | 'county' | 'zone';
  currency: string;
  totalTivM: number;
  locationCount: number | null;
  locationCountProvided?: boolean;
  demoData?: boolean;
  excluded?: boolean;
  shareOfScopePct: number;
  industryTivM?: number | null;
  clientMarketSharePct?: number | null;
  perils: string[];
  byOccupancyM: Record<string, number>;
  byConstructionM: Record<string, number>;
  byYearBuiltM: Record<string, number>;
  byStoriesM: Record<string, number>;
  byCoastalBandM: Record<string, number>;
}

function computeDealFallbackMixes(
  detail: ExposureClientDetail,
  selectedGeoId: string | null,
  activePerils: string[],
): {
  totalTivM: number;
  locationCount: number;
  byConstructionM: Record<string, number>;
  byCoastalBandM: Record<string, number>;
  byYearBuiltM: Record<string, number>;
  byOccupancyM: Record<string, number>;
  byStoriesM: Record<string, number>;
} {
  const perilSet = activePerils.length ? new Set(activePerils) : null;
  const gidU = selectedGeoId ? selectedGeoId.trim().toUpperCase() : null;
  const isStateId = Boolean(gidU && gidU.length === 5 && gidU.startsWith('US-') && /^[A-Z]{2}$/.test(gidU.slice(3)));

  const matchedByGeo = new Map<string, ExposureGeoRow>();
  for (const g of detail.geographies) {
    if (perilSet && (!g.peril || !perilMatchesFilter(g.peril, perilSet))) continue;
    if (gidU) {
      const gIdU = g.geographyId.toUpperCase();
      const gRegU = g.region.toUpperCase();
      const hit =
        gIdU === gidU ||
        (isStateId && (gRegU === gidU || gIdU.startsWith(`${gidU}-`))) ||
        (!isStateId && gRegU === gidU);
      if (!hit) continue;
    }
    const prev = matchedByGeo.get(g.geographyId);
    if (!prev || g.tivM > prev.tivM) {
      matchedByGeo.set(g.geographyId, g);
    }
  }

  if (!gidU && !perilSet) {
    return {
      totalTivM: detail.totalTivM,
      locationCount: detail.locationCount,
      byConstructionM: detail.constructionMix ?? {},
      byCoastalBandM: detail.distanceToCoastMix ?? {},
      byYearBuiltM: detail.yearBuiltMix ?? {},
      byOccupancyM: detail.segmentTivM ?? {},
      byStoriesM: detail.storiesMix ?? {},
    };
  }

  let totalTivM = 0;
  let locationCount = 0;
  for (const g of matchedByGeo.values()) {
    totalTivM += g.tivM;
    if (g.locationCount != null) locationCount += g.locationCount;
  }

  return {
    totalTivM: Math.round(totalTivM * 100) / 100,
    locationCount,
    byConstructionM: {},
    byCoastalBandM: {},
    byYearBuiltM: {},
    byOccupancyM: {},
    byStoriesM: {},
  };
}

const ALL_PERILS = ['WS', 'EQ', 'CS', 'WF', 'WT'];

function perilMatchesFilter(stored: string | undefined, selected: Set<string>): boolean {
  if (!stored) return false;
  if (selected.has(stored)) return true;
  // RMS ert_fast stores fire TIV as FR. The map chip is WF.
  if (stored === 'FR' && selected.has('WF')) return true;
  if (stored === 'WF' && selected.has('FR')) return true;
  return false;
}

const STATE_TO_EVENT_REGION: Record<string, string> = {
  FL: 'US-FL',
  PR: 'US-FL',
  TX: 'US-TX',
  LA: 'US-TX',
  GA: 'US-SE',
  SC: 'US-SE',
  NC: 'US-SE',
  AL: 'US-SE',
  MS: 'US-SE',
  VA: 'US-SE',
};

function regionForState(state: string): string {
  return STATE_TO_EVENT_REGION[state] ?? (['MD', 'DE', 'NJ', 'NY', 'CT', 'RI', 'MA', 'NH', 'ME', 'PA'].includes(state) ? 'US-NE' : `US-${state}`);
}

function customStormPayload(storm: HurricaneOverlayStorm) {
  return {
    stormId: storm.stormId,
    name: storm.name,
    year: storm.year,
    landfallState: storm.landfallState,
    peakWindKt: storm.peakWindKt,
    peakWindMph: storm.peakWindMph,
    rmaxNm: storm.rmaxNm,
    hollandB: storm.hollandB ?? 1.35,
    regionPerils: storm.regionPerils,
    affectedStates: storm.affectedStates ?? [],
    track: storm.track.map((p) => ({
      lat: p.lat,
      lon: p.lon,
      windKt: p.windKt,
      pressureMb: p.pressureMb ?? null,
      recordId: p.isLandfall ? 'L' : '',
      status: p.windKt >= 64 ? 'HU' : 'TS',
    })),
  };
}

function statusBadgeClass(status: string): string {
  const s = status.toUpperCase();
  if (s === 'BOUND' || s === 'AUTHORIZED') return 'ee-badge ee-badge-ok';
  if (s === 'DECLINED' || s === 'EXPIRED' || s === 'NOT_TAKEN_UP') return 'ee-badge ee-badge-err';
  if (s === 'QUOTED' || s === 'INDICATED') return 'ee-badge ee-badge-info';
  return 'ee-badge ee-badge-warn';
}

function toggleInList(list: string[], item: string): string[] {
  return list.includes(item) ? list.filter((x) => x !== item) : [...list, item];
}

function pointInRing(lon: number, lat: number, ring: number[][]): boolean {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i]?.[0];
    const yi = ring[i]?.[1];
    const xj = ring[j]?.[0];
    const yj = ring[j]?.[1];
    if (xi === undefined || yi === undefined || xj === undefined || yj === undefined) continue;
    const intersect = yi > lat !== yj > lat && lon < ((xj - xi) * (lat - yi)) / (yj - yi + 1e-12) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function pointInFeatureCollection(
  lon: number,
  lat: number,
  fc: GeoJSON.FeatureCollection | null | undefined,
): boolean {
  if (!fc?.features?.length || !Number.isFinite(lon) || !Number.isFinite(lat)) return false;
  for (const feat of fc.features) {
    const geom = feat.geometry;
    if (!geom) continue;
    if (geom.type === 'Polygon') {
      const outer = geom.coordinates[0];
      if (outer && pointInRing(lon, lat, outer)) return true;
    } else if (geom.type === 'MultiPolygon') {
      for (const poly of geom.coordinates) {
        if (poly[0] && pointInRing(lon, lat, poly[0])) return true;
      }
    }
  }
  return false;
}

function dedupGeoMaxTiv(geos: ExposureGeoRow[]): ExposureGeoRow[] {
  const byGeo = new Map<string, ExposureGeoRow>();
  for (const g of geos) {
    const prev = byGeo.get(g.geographyId);
    if (!prev || g.tivM > prev.tivM) byGeo.set(g.geographyId, g);
  }
  return [...byGeo.values()];
}

function PaneDivider({
  testId,
  label,
  onDelta,
}: {
  testId: string;
  label: string;
  onDelta: (dx: number) => void;
}) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuemin={0}
      tabIndex={0}
      data-testid={testId}
      className="ee-pane-divider"
      onKeyDown={(event) => {
        const step = event.shiftKey ? 48 : 16;
        if (event.key === 'ArrowLeft') onDelta(-step);
        else if (event.key === 'ArrowRight') onDelta(step);
        else return;
        event.preventDefault();
      }}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        const target = event.currentTarget;
        target.setPointerCapture(event.pointerId);
        let last = event.clientX;
        const move = (ev: PointerEvent) => {
          const dx = ev.clientX - last;
          last = ev.clientX;
          if (dx !== 0) onDelta(dx);
        };
        const up = (ev: PointerEvent) => {
          if (target.hasPointerCapture(ev.pointerId)) target.releasePointerCapture(ev.pointerId);
          target.removeEventListener('pointermove', move);
          target.removeEventListener('pointerup', up);
        };
        target.addEventListener('pointermove', move);
        target.addEventListener('pointerup', up);
      }}
    />
  );
}

function DrawerDivider({
  testId,
  label,
  value,
  min,
  max,
  onDelta,
}: {
  testId: string;
  label: string;
  value: number;
  min: number;
  max: number;
  onDelta: (dy: number) => void;
}) {
  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      aria-label={label}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={value}
      tabIndex={0}
      data-testid={testId}
      className="ee-drawer-divider"
      onKeyDown={(event) => {
        const step = event.shiftKey ? 48 : 16;
        if (event.key === 'ArrowUp') onDelta(step);
        else if (event.key === 'ArrowDown') onDelta(-step);
        else return;
        event.preventDefault();
      }}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        const target = event.currentTarget;
        target.classList.add('is-dragging');
        const previousCursor = document.body.style.cursor;
        const previousUserSelect = document.body.style.userSelect;
        document.body.style.cursor = 'row-resize';
        document.body.style.userSelect = 'none';
        let last = event.clientY;
        const move = (ev: PointerEvent) => {
          const dy = ev.clientY - last;
          last = ev.clientY;
          // Dragging up grows the drawer.
          if (dy !== 0) onDelta(-dy);
        };
        const up = (ev: PointerEvent) => {
          target.classList.remove('is-dragging');
          document.body.style.cursor = previousCursor;
          document.body.style.userSelect = previousUserSelect;
          if (typeof target.hasPointerCapture === 'function' && target.hasPointerCapture(ev.pointerId)) {
            target.releasePointerCapture(ev.pointerId);
          }
          target.removeEventListener('pointermove', move);
          target.removeEventListener('pointerup', up);
          target.removeEventListener('pointercancel', up);
        };
        target.addEventListener('pointermove', move);
        target.addEventListener('pointerup', up);
        target.addEventListener('pointercancel', up);
        try {
          target.setPointerCapture(event.pointerId);
        } catch {
          /* Pointer capture needs an active pointer; listeners still track the drag. */
        }
      }}
    />
  );
}

export function ExposureEclipseWorkbench({
  programmes,
  selectedProgId,
  onSelectProgramme,
  initialSubView = 'deal',
  subView: controlledSubView,
  onChangeSubView,
  embedded = false,
  onNavigateTab,
  onOpenStructure,
  onBackToMenu,
}: {
  programmes: ProgrammeDeal[];
  selectedProgId: string;
  onSelectProgramme: (id: string) => void;
  initialSubView?: 'deal' | 'portfolio';
  subView?: 'deal' | 'portfolio';
  onChangeSubView?: (next: 'deal' | 'portfolio') => void;
  embedded?: boolean;
  onNavigateTab?: (tab: WorkflowTab) => void;
  onOpenStructure?: (programmeId: string) => void;
  onBackToMenu?: () => void;
}) {
  // Shell & panel layout state
  const [subView, setSubViewState] = useState<'deal' | 'portfolio'>(controlledSubView ?? initialSubView);
  const subViewRef = useRef(subView);
  subViewRef.current = subView;
  useEffect(() => {
    if (controlledSubView !== undefined && controlledSubView !== subViewRef.current) {
      subViewRef.current = controlledSubView;
      setSubViewState(controlledSubView);
    }
  }, [controlledSubView]);
  const setSubView = (next: 'deal' | 'portfolio') => {
    subViewRef.current = next;
    setSubViewState(next);
    onChangeSubView?.(next);
  };
  const [industryActive, setIndustryActive] = useState(false);
  const [industrySegment, setIndustrySegment] = useState<'BUNDLED' | 'RESIDENTIAL' | 'COMMERCIAL' | 'AUTO'>('BUNDLED');
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const centerRef = useRef<HTMLDivElement>(null);
  const [paneWidths, setPaneWidths] = useState<PaneWidths>(readPaneWidths);
  useEffect(() => {
    let active = true;
    void fetchPaneWidths().then((saved) => {
      if (active) setPaneWidths(saved);
    });
    return () => {
      active = false;
    };
  }, []);
  const resizePane = (side: 'left' | 'right', dx: number) => {
    setPaneWidths((prev) => {
      const measured = bodyRef.current?.clientWidth ?? 0;
      const body = measured > 0 ? measured : window.innerWidth;
      const other = side === 'left' ? (rightOpen ? prev.right : 28) : leftOpen ? prev.left : 28;
      const room = body - other - CENTER_MIN - 24;
      const bounds = side === 'left' ? LEFT_PANE : RIGHT_PANE;
      const nextWidth = nextPaneWidth(prev[side], side === 'left' ? dx : -dx, bounds, room);
      if (nextWidth === prev[side]) return prev;
      const next = { ...prev, [side]: nextWidth };
      writePaneWidths(next);
      return next;
    });
  };
  // Map-dominant layout matching PerilVista: bottom drawer starts collapsed and opens when pushing or inspecting.
  // Height is remembered across Hide/Show and stored with the other pane sizes.
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerHeight, setDrawerHeight] = useState(readDrawerHeight);
  const [drawerLimit, setDrawerLimit] = useState(() => drawerHeightLimit(window.innerHeight, 0));
  const [drawerTab, setDrawerTab] = useState<'layers' | 'stress' | 'pivot' | 'ledger'>('layers');
  useEffect(() => {
    let active = true;
    void fetchDrawerHeight().then((saved) => {
      if (!active) return;
      setDrawerHeight((current) => (current === DRAWER_HEIGHT.fallback ? saved : current));
    });
    return () => {
      active = false;
    };
  }, []);
  useEffect(() => {
    const el = centerRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const measure = () => {
      const container = el.clientHeight;
      let chrome = 0;
      if (container > 0) {
        for (const child of Array.from(el.children)) {
          const node = child as HTMLElement;
          if (node.classList.contains('ee-bottom-drawer') || node.classList.contains('ee-map-stage')) continue;
          chrome += node.offsetHeight;
        }
      }
      const next = container > 0 ? drawerHeightLimit(container, chrome) : drawerHeightLimit(window.innerHeight, 0);
      setDrawerLimit((prev) => (prev === next ? prev : next));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const shownDrawerHeight = clampPane(drawerHeight, DRAWER_HEIGHT.min, Math.max(DRAWER_HEIGHT.min, drawerLimit));
  const resizeDrawer = (delta: number) => {
    setDrawerHeight((prev) => {
      const base = clampPane(prev, DRAWER_HEIGHT.min, Math.max(DRAWER_HEIGHT.min, drawerLimit));
      const nextHeight = nextDrawerHeight(base, delta, drawerLimit);
      if (nextHeight === prev) return prev;
      writeDrawerHeight(nextHeight);
      return nextHeight;
    });
  };
  const [pivotGroupBy, setPivotGroupBy] = useState<'geo' | 'regionPeril' | 'coastal' | 'construction' | 'segment' | 'yearBuilt' | 'stories'>('geo');
  const [focusedCounty, setFocusedCounty] = useState<{ geoid: string; name: string; state: string; lat: number; lon: number } | null>(null);
  const [stressSlice, setStressSlice] = useState<'programmes' | 'counties' | 'states' | 'cedents' | 'offices' | 'statuses' | 'structures'>('programmes');
  const [stressStatusFilter, setStressStatusFilter] = useState<'ALL' | 'IMPACTED' | 'EXHAUSTED' | 'FILTERED_OUT' | 'NO_OVERLAP'>('ALL');
  const [stressStormId, setStressStormId] = useState<string>('AL092022');
  const [stressResult, setStressResult] = useState<PortfolioStressTestResponse | null>(null);
  const [layerImpactSort, setLayerImpactSort] = useState<TableSort | null>(null);
  const [stressProgSort, setStressProgSort] = useState<TableSort | null>(null);
  const [stressCountySort, setStressCountySort] = useState<TableSort | null>(null);
  const [stressStateSort, setStressStateSort] = useState<TableSort | null>(null);
  const [stressGroupSort, setStressGroupSort] = useState<TableSort | null>(null);
  const [pivotGeoSort, setPivotGeoSort] = useState<TableSort | null>(null);
  const [pivotBucketSort, setPivotBucketSort] = useState<TableSort | null>(null);
  const [ledgerSort, setLedgerSort] = useState<TableSort | null>(null);
  const onLayerImpactSort = (column: string) => setLayerImpactSort((current) => toggleSort(current, column));
  const onStressProgSort = (column: string) => setStressProgSort((current) => toggleSort(current, column));
  const onStressCountySort = (column: string) => setStressCountySort((current) => toggleSort(current, column));
  const onStressStateSort = (column: string) => setStressStateSort((current) => toggleSort(current, column));
  const onStressGroupSort = (column: string) => setStressGroupSort((current) => toggleSort(current, column));
  const onPivotGeoSort = (column: string) => setPivotGeoSort((current) => toggleSort(current, column));
  const onPivotBucketSort = (column: string) => setPivotBucketSort((current) => toggleSort(current, column));
  const onLedgerSort = (column: string) => setLedgerSort((current) => toggleSort(current, column));

  // Map toolbar controls (PerilVista feature set)
  const [activePerils, setActivePerils] = useState<string[]>([]);
  const [metric, setMetric] = useState<ExposureMapMetric>('TIV');
  const [mapDisplay, setMapDisplay] = useState<'fill' | 'bars'>('fill');
  const [grainOverride, setGrainOverride] = useState<'auto' | 'state' | 'county'>('auto');
  const [yoyMode, setYoyMode] = useState(false);
  const [diffUnit, setDiffUnit] = useState<'PCT' | 'USD_M'>('PCT');
  const [selectedGeo, setSelectedGeo] = useState<ExposureMapPoint | null>(null);

  // Overlays: PerilVista multi-track HURDAT2 Hurricanes, floating Live Storm + Recon, Hazard, Wildfire, Flood
  const [hurrEnabled, setHurrEnabled] = useState(false);
  const [hurrYearMin, setHurrYearMin] = useState(2010);
  const [hurrYearMax, setHurrYearMax] = useState(() => new Date().getUTCFullYear());
  const [hurrMinCat, setHurrMinCat] = useState(1);
  const [hurrLandfallOnly, setHurrLandfallOnly] = useState(true);
  const [hurrLandfallStates, setHurrLandfallStates] = useState<string[]>([]);
  const [selectedStormId, setSelectedStormId] = useState<string | null>(null);
  const [generatedStorm, setGeneratedStorm] = useState<HurricaneOverlayStorm | null>(null);
  const [impactDocked, setImpactDocked] = useState(false);
  const [liveStormOpen, setLiveStormOpen] = useState(false);
  const [liveStormCollapsed, setLiveStormCollapsed] = useState(false);
  const [reconEnabled, setReconEnabled] = useState(false);
  const [damageModel, setDamageModel] = useState<DamageModel>('custom');
  const [sshws, setSshwsState] = useState<SshwsAssumptions>(() => loadSshws());
  useEffect(() => {
    let active = true;
    void fetchSshws().then((saved) => {
      if (active) setSshwsState(saved);
    });
    return () => {
      active = false;
    };
  }, []);
  const setSshws = (next: SshwsAssumptions) => {
    setSshwsState(next);
    saveSshws(next);
  };
  const [countyExposure, setCountyExposure] = useState<Record<string, number>>({});
  const [activeHazard, setActiveHazard] = useState<'tornado' | 'hail' | 'wildfire' | null>(null);
  const [wildfireEnabled, setWildfireEnabled] = useState(false);
  // Interactive map tools: drawn shape deterministic stress & wildfire-only radius clause
  const [mapToolMode, setMapToolMode] = useState<'default' | 'draw-shape' | 'wildfire-radius'>('default');
  const [drawVertices, setDrawVertices] = useState<[number, number][]>([]);
  const [drawnPolygon, setDrawnPolygon] = useState<GeoJSON.Polygon | GeoJSON.MultiPolygon | null>(null);
  const [shapeEventPeril, setShapeEventPeril] = useState<string>('CS');
  const [shapeRegionPerilOverride, setShapeRegionPerilOverride] = useState<string>('');
  const [shapeDamagePct, setShapeDamagePct] = useState<number>(20);
  const [wfRadiusCenter, setWfRadiusCenter] = useState<{ lat: number; lon: number } | null>(null);
  const [wfRadiusMiles, setWfRadiusMiles] = useState<number>(150);
  const [wfRadiusDamagePct, setWfRadiusDamagePct] = useState<number>(35);
  const [wfRadiusUseCircleTiv, setWfRadiusUseCircleTiv] = useState<boolean>(false);
  const shapeFileInputRef = useRef<HTMLInputElement | null>(null);
  const [floodEnabled, setFloodEnabled] = useState(false);
  const [floodMinSeverity, setFloodMinSeverity] = useState<'Minor' | 'Moderate' | 'Severe'>('Minor');
  const [nwmInundationEnabled, setNwmInundationEnabled] = useState(false);

  // Exposure Eclipse live weather layers
  const [showGtwo, setShowGtwo] = useState(false);
  const [showNhcGis, setShowNhcGis] = useState(false);
  const [showModelTracks, setShowModelTracks] = useState(false);
  const [showStrikeProb, setShowStrikeProb] = useState(false);
  const [showObsStations, setShowObsStations] = useState(false);
  const [showSst, setShowSst] = useState(false);
  const [showSatellite, setShowSatellite] = useState(false);
  const [showRadar, setShowRadar] = useState(false);
  const [showLightning, setShowLightning] = useState(false);
  const [imageryStatus, setImageryStatus] = useState<ImageryStatus | null>(null);
  const [windMode, setWindMode] = useState<WindMapMode | null>(null);
  const [showWindParticles, setShowWindParticles] = useState(true);

  // Simplified deterministic push-through-layers state (Event -> Loss Type Tag -> Push)
  const [mode, setMode] = useState<'PRESET' | 'WIND_CURVE' | 'DAMAGE_RATIO' | 'DIRECT_LOSS'>('PRESET');
  const [presetId, setPresetId] = useState<string>('');
  const [windMph, setWindMph] = useState<number>(145);
  const [damageRatioPct, setDamageRatioPct] = useState<number>(4.5);
  const [directLossM, setDirectLossM] = useState<number>(120);
  const [exposedFractionPct, setExposedFractionPct] = useState<number>(45);
  const [eventPeril, setEventPeril] = useState<string>('WS');
  const [eventRegion, setEventRegion] = useState<string>('US-FL');

  // Portfolio slice-and-dice filters (multi-select across ALL RoaringLion statuses, perils, regions, offices, cedents)
  const [portStatuses, setPortStatuses] = useState<string[]>(['BOUND']);
  const [portPerils, setPortPerils] = useState<string[]>([]);
  const [portRegions, setPortRegions] = useState<string[]>([]);
  const [portOffices, setPortOffices] = useState<string[]>([]);
  const [portCedent, setPortCedent] = useState<string>('');
  const [portSearch, setPortSearch] = useState<string>('');
  // Exposure Eclipse property attribute filters (Occupancy, Build Material, Year Built, Stories, Distance to Coast)
  const [attrOccupancies, setAttrOccupancies] = useState<string[]>([]);
  const [attrConstructions, setAttrConstructions] = useState<string[]>([]);
  const [attrYearBuilt, setAttrYearBuilt] = useState<string[]>([]);
  const [attrStories, setAttrStories] = useState<string[]>([]);
  const [attrCoastalBands, setAttrCoastalBands] = useState<string[]>([]);

  // Queries
  const detailQ = useQuery({
    queryKey: ['exposureDetail', selectedProgId],
    queryFn: () => fetchJson<ExposureClientDetail>(`/api/exposure/programmes/${selectedProgId}`),
    enabled: Boolean(selectedProgId),
  });

  const presetsQ = useQuery({
    queryKey: ['exposurePresets'],
    queryFn: () => fetchJson<ScenarioPreset[]>('/api/exposure/presets'),
  });

  const buildPortfolioFilterParams = () => {
    const qs = new URLSearchParams();
    qs.set('statuses', portStatuses.length ? portStatuses.join(',') : 'ALL');
    if (portPerils.length) qs.set('perils', portPerils.join(','));
    if (portRegions.length) qs.set('regions', portRegions.join(','));
    if (portOffices.length) qs.set('offices', portOffices.join(','));
    if (portCedent) qs.set('cedents', portCedent);
    if (portSearch.trim()) qs.set('search', portSearch.trim());
    if (attrOccupancies.length) qs.set('occupancies', attrOccupancies.join(','));
    if (attrConstructions.length) qs.set('constructions', attrConstructions.join(','));
    if (attrYearBuilt.length) qs.set('yearBuilt', attrYearBuilt.join(','));
    if (attrStories.length) qs.set('stories', attrStories.join(','));
    if (attrCoastalBands.length) qs.set('coastalBands', attrCoastalBands.join(','));
    return qs;
  };

  const portfolioQ = useQuery({
    queryKey: [
      'exposurePortfolio',
      portStatuses, portPerils, portRegions, portOffices, portCedent, portSearch,
      attrOccupancies, attrConstructions, attrYearBuilt, attrStories, attrCoastalBands,
    ],
    queryFn: () => fetchJson<PortfolioExposureResponse>(`/api/exposure/portfolio?${buildPortfolioFilterParams().toString()}`),
    enabled: subView === 'portfolio',
    refetchInterval: (query) => (query.state.data?.demoSeed?.running ? 2000 : false),
  });

  const effectivePortfolioPerils = useMemo(() => {
    if (portPerils.length && activePerils.length) {
      const activeSet = new Set(activePerils);
      const inter = portPerils.filter((p) => activeSet.has(p));
      return inter.length ? inter : ['__NONE__'];
    }
    return portPerils.length ? portPerils : activePerils;
  }, [portPerils, activePerils]);

  const portfolioGeoQ = useQuery({
    queryKey: [
      'exposurePortfolioGeo',
      selectedGeo?.geographyId,
      portStatuses, effectivePortfolioPerils, portRegions, portOffices, portCedent, portSearch,
      attrOccupancies, attrConstructions, attrYearBuilt, attrStories, attrCoastalBands,
    ],
    queryFn: () => {
      const qs = buildPortfolioFilterParams();
      if (effectivePortfolioPerils.length) qs.set('perils', effectivePortfolioPerils.join(','));
      else qs.delete('perils');
      return fetchJson<PortfolioGeographyDetailResponse>(
        `/api/exposure/portfolio/geography/${encodeURIComponent(selectedGeo!.geographyId)}?${qs.toString()}`,
      );
    },
    enabled: subView === 'portfolio' && !industryActive && Boolean(selectedGeo?.geographyId),
  });

  const dealGeoQ = useQuery({
    queryKey: [
      'exposureDealGeo',
      selectedProgId,
      selectedGeo?.geographyId,
      activePerils,
    ],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (activePerils.length) qs.set('perils', activePerils.join(','));
      const q = qs.toString();
      return fetchJson<ProgrammeGeographyDetailResponse>(
        `/api/exposure/programmes/${encodeURIComponent(selectedProgId)}/geography/${encodeURIComponent(selectedGeo!.geographyId)}${q ? `?${q}` : ''}`,
      );
    },
    enabled: subView === 'deal' && !industryActive && Boolean(selectedProgId) && Boolean(selectedGeo?.geographyId),
  });

  const [comparePanelOpen, setComparePanelOpen] = useState(false);
  const [compareLeftEdm, setCompareLeftEdm] = useState('');
  const [compareRightEdm, setCompareRightEdm] = useState('');

  const structuringBreadcrumbsQ = useQuery({
    queryKey: ['structuringBreadcrumbs', selectedProgId],
    queryFn: () =>
      fetchJson<{
        programmeId: string;
        linkedCount: number;
        clfOnlyCount: number;
        unlinkedCount: number;
        sources: {
          nodeId: string;
          nodeName: string;
          simSetId: string;
          perils: string[];
          edmName: string | null;
          portfolioId: string | null;
          sourceType: string | null;
          vendor: string | null;
          lossRunId: string | null;
          status: 'linked' | 'clf_results_only' | 'unlinked';
          hasExposure: boolean;
        }[];
        activeExposureDbs: {
          edmName: string;
          portfolioId: string;
          sourceType: string;
          vendor?: string;
          perils: string[];
        }[];
        displayedExposureDbs?: {
          edmName: string;
          portfolioId: string;
          sourceType: string;
          vendor?: string;
          perils: string[];
        }[];
      }>(`/api/exposure/programmes/${encodeURIComponent(selectedProgId)}/structuring-breadcrumbs`),
    enabled: subView === 'deal' && !industryActive && Boolean(selectedProgId),
  });

  const comparePerilParam = activePerils.length === 1 ? activePerils[0] : 'ALL';
  const compareSourcesQ = useQuery({
    queryKey: ['exposureCompareSources', selectedProgId, comparePerilParam, compareLeftEdm, compareRightEdm],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (comparePerilParam) qs.set('peril', comparePerilParam);
      if (compareLeftEdm) qs.set('leftEdm', compareLeftEdm);
      if (compareRightEdm) qs.set('rightEdm', compareRightEdm);
      return fetchJson<{
        programmeId: string;
        peril: string;
        comparable: boolean;
        availableSources: {
          edmName: string;
          sourceType: string;
          portfolioIds: string[];
          totalTivM: number;
          locationCount: number;
        }[];
        leftEdm: string | null;
        rightEdm: string | null;
        leftSourceType: string;
        rightSourceType: string;
        leftTotalTivM: number;
        rightTotalTivM: number;
        leftTotalLocations?: number;
        rightTotalLocations?: number;
        deltaTivM: number;
        deltaPct: number;
        geographies?: {
          geographyId: string;
          name: string;
          state: string;
          country?: string;
          region?: string;
          lat: number;
          lon: number;
          perils?: string[];
          leftTivM: number;
          rightTivM: number;
          deltaTivM: number;
          deltaPct: number;
          leftLocationCount?: number;
          rightLocationCount?: number;
          deltaLocationCount?: number;
        }[];
        topDivergentCounties: {
          geographyId: string;
          name: string;
          state: string;
          leftTivM: number;
          rightTivM: number;
          deltaTivM: number;
          deltaPct: number;
        }[];
        byState: {
          state: string;
          leftTivM: number;
          rightTivM: number;
          deltaTivM: number;
          deltaPct: number;
        }[];
      }>(`/api/exposure/programmes/${encodeURIComponent(selectedProgId)}/compare-sources?${qs.toString()}`);
    },
    enabled: subView === 'deal' && !industryActive && Boolean(selectedProgId),
  });

  const industryQ = useQuery({
    queryKey: ['exposureIndustry', industrySegment],
    queryFn: () => fetchJson<IndustryExposureResponse>(`/api/exposure/industry?segment=${industrySegment}`),
    enabled: industryActive,
  });

  const hurricanesQ = useQuery({
    queryKey: ['exposureHurricanes', hurrYearMin, hurrYearMax, hurrMinCat, hurrLandfallOnly, hurrLandfallStates],
    queryFn: () => {
      const qs = new URLSearchParams();
      qs.set('yearMin', String(hurrYearMin));
      qs.set('yearMax', String(hurrYearMax));
      qs.set('minCategory', String(hurrMinCat));
      qs.set('landfallOnly', String(hurrLandfallOnly));
      qs.set('limit', '300');
      qs.set('includeSwaths', 'false');
      if (hurrLandfallStates.length) qs.set('landfallStates', hurrLandfallStates.join(','));
      return fetchJson<HurricaneListResponse>(`/api/exposure/overlays/hurricanes?${qs.toString()}`);
    },
    enabled: hurrEnabled,
    staleTime: 5 * 60_000,
  });

  const liveStormsQ = useQuery({
    queryKey: ['exposureLiveStorms'],
    queryFn: () => fetchJson<LiveStormsListResponse>('/api/exposure/overlays/live-storms'),
    enabled: liveStormOpen,
    staleTime: 5 * 60_000,
  });

  const reconQ = useQuery({
    queryKey: ['exposureRecon'],
    queryFn: () => fetchJson<ReconOverlayData>('/api/exposure/overlays/recon'),
    enabled: reconEnabled,
    refetchInterval: reconEnabled ? 30_000 : false,
  });

  const generateWindFieldMut = useMutation({
    mutationFn: async (params: {
      name: string;
      landfallLat: number;
      landfallLon: number;
      headingDeg: number;
      peakWindKt: number;
      rmaxNm: number;
      hollandB: number;
    }) =>
      postJson<HurricaneOverlayStorm>('/api/exposure/overlays/wind-field/generate', {
        name: params.name,
        landfallLat: params.landfallLat,
        landfallLon: params.landfallLon,
        headingDeg: params.headingDeg,
        forwardSpeedKt: 12,
        peakWindKt: params.peakWindKt,
        rmaxNm: params.rmaxNm,
        hollandB: params.hollandB,
      }),
    onSuccess: (storm) => {
      setGeneratedStorm(storm);
      setSelectedStormId(storm.stormId);
      setFocusedCounty(null);
      setLiveStormCollapsed(true);
    },
  });

  const hazardQ = useQuery({
    queryKey: ['exposureHazard', activeHazard],
    queryFn: () => fetchJson<HazardOverlayData>(`/api/exposure/overlays/hazards/${activeHazard}`),
    enabled: Boolean(activeHazard),
  });

  const wildfireQ = useQuery({
    queryKey: ['exposureWildfire'],
    queryFn: () => fetchJson<WildfireOverlayResponse>('/api/exposure/overlays/wildfire'),
    enabled: wildfireEnabled,
  });

  const floodQ = useQuery({
    queryKey: ['exposureFlood', floodMinSeverity, nwmInundationEnabled],
    queryFn: () => {
      const qs = new URLSearchParams({ minSeverity: floodMinSeverity });
      if (nwmInundationEnabled) {
        qs.set('includeInundation', 'true');
        qs.set('bbox', '-96.2,28.5,-93.2,30.8');
      }
      return fetchJson<FloodOverlayResponse>(`/api/exposure/overlays/flood?${qs.toString()}`);
    },
    enabled: floodEnabled,
  });

  // Live weather overlay queries (only enabled when toggled on)
  const weatherBboxStr = '-98,18,-72,36';
  const weatherBboxTuple: [number, number, number, number] = [-98, 18, -72, 36];

  const gtwoQ = useQuery({
    queryKey: ['liveGtwo'],
    queryFn: () => fetchJson<GTWOResponse>('/api/live/gtwo?basin=atl'),
    enabled: showGtwo,
  });

  const activeLiveStormId = selectedStormId ?? liveStormsQ.data?.active?.[0]?.stormId ?? null;

  const liveFeedStormId = liveFeedStormIdOf(activeLiveStormId);

  const liveBundleQ = useQuery({
    queryKey: ['liveStormBundle', liveFeedStormId],
    queryFn: () => fetchJson<LiveStormBundle>(`/api/live/storms/${encodeURIComponent(liveFeedStormId ?? '')}`),
    enabled: Boolean(liveFeedStormId) && showNhcGis,
  });

  const modelTracksQ = useQuery({
    queryKey: ['liveModelTracks', liveFeedStormId],
    queryFn: () =>
      fetchJson<ModelTracksResponse>(`/api/live/storms/${encodeURIComponent(liveFeedStormId ?? '')}/models`),
    enabled: Boolean(liveFeedStormId) && showModelTracks,
  });

  const ensembleRiskQ = useQuery({
    queryKey: ['liveEnsembleRisk', liveFeedStormId],
    queryFn: () =>
      fetchJson<EnsembleRiskResponse>(`/api/live/storms/${encodeURIComponent(liveFeedStormId ?? '')}/ensemble-risk`),
    enabled: Boolean(liveFeedStormId) && showStrikeProb,
  });

  const windDiffKind = windDiffKindForMode(windMode);

  const windFieldQ = useQuery({
    queryKey: ['liveWindField', weatherBboxStr],
    queryFn: () => fetchJson<ObservedWindFieldResponse>(`/api/live/wind-field?bbox=${weatherBboxStr}`),
    enabled: windMode === 'observed' || windMode === 'diff-gfs' || windMode === 'diff-ecmwf',
  });

  const nwpModelKey = windMode === 'ecmwf' || windMode === 'shear-ecmwf' ? 'ecmwf' : 'gfs';
  const windModelQ = useQuery({
    queryKey: ['liveWindModel', nwpModelKey, weatherBboxStr],
    queryFn: () => fetchJson<WindModelGrid>(`/api/live/wind-model-grid?bbox=${weatherBboxStr}&model=${nwpModelKey}`),
    enabled: windMode === 'gfs' || windMode === 'ecmwf',
  });

  const windDiffQ = useQuery({
    queryKey: ['liveWindDiff', windDiffKind, weatherBboxStr],
    queryFn: () => fetchJson<WindDiffGridResponse>(`/api/live/wind-diff-grid?bbox=${weatherBboxStr}&kind=${windDiffKind}`),
    enabled: windDiffKind !== null,
  });

  const windShearQ = useQuery({
    queryKey: ['liveWindShear', nwpModelKey, weatherBboxStr],
    queryFn: () => fetchJson<WindModelGrid>(`/api/live/wind-shear-grid?bbox=${weatherBboxStr}&model=${nwpModelKey}`),
    enabled: windMode === 'shear-gfs' || windMode === 'shear-ecmwf',
  });

  const buoysQ = useQuery({
    queryKey: ['liveBuoys', weatherBboxStr],
    queryFn: () => fetchJson<{ buoys: BuoyObs[] }>(`/api/live/buoys?bbox=${weatherBboxStr}`),
    enabled: showObsStations,
  });

  const landStationsQ = useQuery({
    queryKey: ['liveLandStations', weatherBboxStr],
    queryFn: () => fetchJson<{ stations: LandStationObs[] }>(`/api/live/land-stations?bbox=${weatherBboxStr}&maxStations=60`),
    enabled: showObsStations,
  });

  const sstQ = useQuery({
    queryKey: ['liveSst', weatherBboxStr],
    queryFn: () => fetchJson<{ points: SSTPoint[]; source: string }>(`/api/live/sst?bbox=${weatherBboxStr}`),
    enabled: showSst,
  });

  const wwPolyGeoms = useMemo(
    () =>
      (liveBundleQ.data?.watchesWarnings ?? [])
        .filter((w) => w.geometry && (w.geometry.type === 'Polygon' || w.geometry.type === 'MultiPolygon'))
        .map((w) => ({ label: w.event, geometry: w.geometry! })),
    [liveBundleQ.data?.watchesWarnings],
  );

  const wwExposureQ = useQuery({
    queryKey: ['liveWwExposure', activeLiveStormId, wwPolyGeoms.length],
    queryFn: () => postJson<ShapeTivResponse>('/api/live/watches-warnings/exposure', { items: wwPolyGeoms }),
    enabled: showNhcGis && wwPolyGeoms.length > 0,
  });

  const resolvedWindGrid = useMemo(() => {
    if (!windMode) return { cells: [] as WindGridCell[], stepDeg: 0.25, bbox: weatherBboxTuple };
    if (windMode === 'observed') {
      return {
        cells: windFieldQ.data?.cells ?? [],
        stepDeg: windFieldQ.data?.stepDeg ?? 0.25,
        bbox: windFieldQ.data?.bbox ?? weatherBboxTuple,
      };
    }
    if (windMode === 'shear-gfs' || windMode === 'shear-ecmwf') {
      const g = windShearQ.data;
      const f0 = g?.frames?.[0];
      const cells: WindGridCell[] =
        g && f0
          ? g.cells
              .map((c, i) => ({
                lat: c.lat,
                lon: c.lon,
                windKt: f0.windKt[i] ?? 0,
                windDirDeg: f0.windDirDeg[i] ?? null,
              }))
              .filter((c) => c.windKt > 0)
          : [];
      return { cells, stepDeg: g?.stepDeg ?? 0.5, bbox: weatherBboxTuple };
    }
    const g = windModelQ.data;
    const f0 = g?.frames?.[0];
    const modelCells: WindGridCell[] =
      g && f0
        ? g.cells.map((c, i) => ({
            lat: c.lat,
            lon: c.lon,
            windKt: f0.windKt[i] ?? 0,
            windDirDeg: f0.windDirDeg[i] ?? null,
          }))
        : [];
    if (windMode === 'gfs' || windMode === 'ecmwf') {
      return { cells: modelCells, stepDeg: g?.stepDeg ?? 0.5, bbox: weatherBboxTuple };
    }
    return {
      cells: windDiffQ.data?.cells ?? [],
      stepDeg: windDiffQ.data?.stepDeg ?? 0.25,
      bbox: windDiffQ.data?.bbox ?? weatherBboxTuple,
    };
  }, [windMode, windFieldQ.data, windModelQ.data, windShearQ.data, windDiffQ.data]);

  const matchingPresets = useMemo(() => {
    const all = Array.isArray(presetsQ.data) ? presetsQ.data : [];
    const rps = new Set(detailQ.data?.regionPerils ?? []);
    if (!rps.size) return all;
    const matched = all.filter((p) => p.regionPerils.some((rp) => rps.has(rp)));
    return matched.length ? matched : all;
  }, [presetsQ.data, detailQ.data?.regionPerils]);

  const resolvedPreset = useMemo(
    () => matchingPresets.find((p) => p.presetId === presetId) ?? matchingPresets[0] ?? null,
    [matchingPresets, presetId],
  );

  // Scope deterministic layer results strictly to selectedProgId & latest request
  const [pushResult, setPushResult] = useState<PushExposureResponse | null>(null);
  const runSeqRef = useRef(0);
  const selectedProgRef = useRef(selectedProgId);
  selectedProgRef.current = selectedProgId;

  useEffect(() => {
    setPushResult(null);
    setSelectedGeo(null);
    setCompareLeftEdm('');
    setCompareRightEdm('');
    setComparePanelOpen(false);
    setYoyMode(false);
  }, [selectedProgId]);

  useEffect(() => {
    if (resolvedPreset && resolvedPreset.presetId !== presetId) {
      setPresetId(resolvedPreset.presetId);
      setExposedFractionPct(Math.round(resolvedPreset.exposedFraction * 100));
      setEventPeril(resolvedPreset.peril || 'WS');
      const firstRp = resolvedPreset.regionPerils[0];
      if (firstRp && firstRp.includes('-')) {
        setEventRegion(firstRp.split('-').slice(0, -1).join('-'));
      }
    }
  }, [resolvedPreset, presetId]);

  const pushMut = useMutation({
    mutationFn: async (overrides?: {
      programmeId?: string;
      mode?: 'PRESET' | 'WIND_CURVE' | 'DAMAGE_RATIO' | 'DIRECT_LOSS';
      presetId?: string;
      eventName?: string;
      eventPeril?: string;
      eventRegions?: string[];
      windMph?: number;
      damageRatio?: number;
      grossLossM?: number;
      exposedFraction?: number;
    }) => {
      const seq = ++runSeqRef.current;
      const targetProgId = overrides?.programmeId ?? selectedProgId;
      const targetMode = overrides?.mode ?? mode;
      const targetPresetId = overrides?.presetId ?? resolvedPreset?.presetId;
      const targetFraction = overrides?.exposedFraction ?? exposedFractionPct / 100;
      const targetPeril = overrides?.eventPeril ?? eventPeril;
      const targetRegions = overrides?.eventRegions ?? (eventRegion ? [eventRegion] : []);
      const data = await postJson<PushExposureResponse>('/api/exposure/push-through-layers', {
        programmeId: targetProgId,
        mode: targetMode,
        presetId: targetMode === 'PRESET' ? targetPresetId || undefined : undefined,
        eventName: overrides?.eventName,
        eventPeril: targetPeril || undefined,
        eventRegions: targetRegions.length ? targetRegions : undefined,
        eventRegionPerils:
          targetPeril && targetRegions.length ? targetRegions.map((r) => `${r}-${targetPeril}`) : undefined,
        windMph: targetMode === 'WIND_CURVE' ? (overrides?.windMph ?? windMph) : undefined,
        damageRatio: targetMode === 'DAMAGE_RATIO' ? (overrides?.damageRatio ?? damageRatioPct / 100) : undefined,
        grossLossM: targetMode === 'DIRECT_LOSS' ? (overrides?.grossLossM ?? directLossM) : undefined,
        exposedFraction: targetFraction,
        view: 'ADJUSTED',
        includeSweep: false,
        runRoaringLionTrace: true,
      });
      return { seq, data };
    },
    onSuccess: ({ seq, data }) => {
      if (seq === runSeqRef.current && data.programmeId === selectedProgRef.current) {
        setPushResult(data);
      }
    },
  });

  const stressMut = useMutation({
    mutationFn: async (overrides?: {
      eventKind?: 'HURRICANE' | 'WILDFIRE' | 'FLOOD' | 'PRESET' | 'CUSTOM' | 'SHAPE' | 'WILDFIRE_RADIUS';
      stormId?: string;
      customStorm?: HurricaneOverlayStorm;
      presetId?: string;
      eventName?: string;
      eventPeril?: string;
      eventRegions?: string[];
      eventRegionPerils?: string[];
      damageRatio?: number;
      shapeGeometry?: GeoJSON.Polygon | GeoJSON.MultiPolygon;
      shapePerilTiv?: string | null;
      radiusCenterLat?: number;
      radiusCenterLon?: number;
      radiusMiles?: number;
      radiusUseCircleTiv?: boolean;
      radiusPerimeters?: GeoJSON.FeatureCollection;
    }) => {
      const kind = overrides?.eventKind ?? 'HURRICANE';
      const payload: Record<string, unknown> = {
        statuses: portStatuses.length ? portStatuses : ['ALL'],
        perils: portPerils.length ? portPerils : undefined,
        regions: portRegions.length ? portRegions : undefined,
        offices: portOffices.length ? portOffices : undefined,
        cedents: portCedent ? [portCedent] : undefined,
        search: portSearch.trim() || undefined,
        occupancies: attrOccupancies.length ? attrOccupancies : undefined,
        constructions: attrConstructions.length ? attrConstructions : undefined,
        yearBuilt: attrYearBuilt.length ? attrYearBuilt : undefined,
        stories: attrStories.length ? attrStories : undefined,
        coastalBands: attrCoastalBands.length ? attrCoastalBands : undefined,
        eventKind: kind,
        eventName: overrides?.eventName,
        eventPeril: overrides?.eventPeril,
        eventRegions: overrides?.eventRegions,
        eventRegionPerils: overrides?.eventRegionPerils,
        damageRatio: overrides?.damageRatio,
        damageModel,
        byCategory: sshws,
      };
      if (kind === 'HURRICANE') {
        if (overrides?.customStorm) {
          payload.customStorm = customStormPayload(overrides.customStorm);
        } else {
          payload.stormId = overrides?.stormId ?? stressStormId;
        }
      } else if (kind === 'PRESET') {
        payload.presetId = overrides?.presetId;
      } else if (kind === 'SHAPE') {
        payload.shapeGeometry = overrides?.shapeGeometry;
        payload.shapePerilTiv = overrides?.shapePerilTiv ?? undefined;
      } else if (kind === 'WILDFIRE_RADIUS') {
        payload.radiusCenterLat = overrides?.radiusCenterLat;
        payload.radiusCenterLon = overrides?.radiusCenterLon;
        payload.radiusMiles = overrides?.radiusMiles;
        payload.radiusUseCircleTiv = overrides?.radiusUseCircleTiv ?? false;
        payload.radiusPerimeters = overrides?.radiusPerimeters;
      }
      return postJson<PortfolioStressTestResponse>('/api/exposure/portfolio/stress-test', payload);
    },
    onSuccess: (data) => {
      setStressResult(data);
    },
  });

  // Latched peril TIV from the top-of-page peril filter (no separate dropdown needed)
  const latchedShapeTivPeril = activePerils.length === 1 ? activePerils[0] : null;

  // Auto-closed polygon: uses loaded GeoJSON polygon or automatically closes 3+ drawn vertices
  const effectiveDrawnPolygon = useMemo<GeoJSON.Polygon | GeoJSON.MultiPolygon | null>(() => {
    if (drawnPolygon) return drawnPolygon;
    if (drawVertices.length >= 3) {
      return { type: 'Polygon', coordinates: [[...drawVertices, drawVertices[0]]] };
    }
    return null;
  }, [drawnPolygon, drawVertices]);

  const simRegionPerilsQ = useQuery({
    queryKey: ['simSetRegionPerils'],
    queryFn: () =>
      fetchJson<{ regionPerils: string[]; regions: string[]; perils: string[] }>('/api/burn-cost/region-perils'),
    staleTime: 10 * 60_000,
  });

  const simRegionPerilOptions = useMemo(() => {
    const raw = (simRegionPerilsQ.data?.regionPerils ?? []).filter((rp) => !rp.endsWith('-CY'));
    if (!latchedShapeTivPeril) return raw;
    const suffix = `-${latchedShapeTivPeril}`;
    const matching = raw.filter((rp) => rp.endsWith(suffix));
    const rest = raw.filter((rp) => !rp.endsWith(suffix));
    return [...matching, ...rest];
  }, [simRegionPerilsQ.data, latchedShapeTivPeril]);

  const drawnShapeTivQ = useQuery({
    queryKey: ['drawnShapeTiv', effectiveDrawnPolygon, latchedShapeTivPeril, portStatuses],
    queryFn: () =>
      postJson<DrawnShapeTivResponse>('/api/exposure/drawn-shape-tiv', {
        geometry: effectiveDrawnPolygon,
        peril: latchedShapeTivPeril,
        statuses: portStatuses.length ? portStatuses : ['ALL'],
      }),
    enabled: Boolean(effectiveDrawnPolygon),
    staleTime: 30_000,
  });

  const wfRadiusQ = useQuery({
    queryKey: ['wfRadiusClause', wfRadiusCenter, wfRadiusMiles, wildfireQ.data?.perimeters, portStatuses, portOffices, portCedent, portSearch],
    queryFn: () =>
      postJson<WildfireRadiusClauseResponse>('/api/exposure/wildfire/radius-clause', {
        centerLat: wfRadiusCenter!.lat,
        centerLon: wfRadiusCenter!.lon,
        radiusMiles: wfRadiusMiles,
        perimeters: wildfireQ.data?.perimeters ?? undefined,
        statuses: portStatuses.length ? portStatuses : ['ALL'],
        offices: portOffices.length ? portOffices : undefined,
        cedents: portCedent ? [portCedent] : undefined,
        search: portSearch.trim() || undefined,
      }),
    enabled: Boolean(wfRadiusCenter) && (wildfireEnabled || activePerils.includes('WF')),
    staleTime: 30_000,
  });

  const drawnShapeGeoJson = useMemo<GeoJSON.FeatureCollection | null>(() => {
    const features: GeoJSON.Feature[] = [];
    if (drawnPolygon) {
      features.push({ type: 'Feature', properties: { kind: 'closed' }, geometry: drawnPolygon });
    } else if (drawVertices.length >= 1) {
      if (drawVertices.length >= 3) {
        features.push({
          type: 'Feature',
          properties: { kind: 'draft' },
          geometry: { type: 'Polygon', coordinates: [[...drawVertices, drawVertices[0]]] },
        });
      } else if (drawVertices.length === 2) {
        features.push({
          type: 'Feature',
          properties: { kind: 'line' },
          geometry: { type: 'LineString', coordinates: drawVertices },
        });
      }
      for (const pt of drawVertices) {
        features.push({
          type: 'Feature',
          properties: { kind: 'vertex' },
          geometry: { type: 'Point', coordinates: pt },
        });
      }
    }
    return features.length ? { type: 'FeatureCollection', features } : null;
  }, [drawnPolygon, drawVertices]);

  const wildfireRadiusGeoJson = useMemo<GeoJSON.FeatureCollection | null>(() => {
    if (!wfRadiusCenter) return null;
    const features: GeoJSON.Feature[] = [];
    if (wfRadiusQ.data?.circleGeoJson?.features?.length) {
      features.push(...wfRadiusQ.data.circleGeoJson.features);
    } else {
      // Render the exact geodesic circle immediately on click / radius change without waiting on the API
      const earthMiles = 3958.7613;
      const latR = (wfRadiusCenter.lat * Math.PI) / 180;
      const lonR = (wfRadiusCenter.lon * Math.PI) / 180;
      const angDist = Math.max(0, wfRadiusMiles) / earthMiles;
      const steps = 72;
      const ring: [number, number][] = [];
      for (let i = 0; i <= steps; i += 1) {
        const brg = (2 * Math.PI * i) / steps;
        const lat2 = Math.asin(
          Math.max(
            -1,
            Math.min(
              1,
              Math.sin(latR) * Math.cos(angDist) + Math.cos(latR) * Math.sin(angDist) * Math.cos(brg),
            ),
          ),
        );
        const lon2 =
          lonR +
          Math.atan2(
            Math.sin(brg) * Math.sin(angDist) * Math.cos(latR),
            Math.cos(angDist) - Math.sin(latR) * Math.sin(lat2),
          );
        ring.push([Number(((lon2 * 180) / Math.PI).toFixed(5)), Number(((lat2 * 180) / Math.PI).toFixed(5))]);
      }
      features.push({
        type: 'Feature',
        properties: { radiusMiles: wfRadiusMiles, centerLat: wfRadiusCenter.lat, centerLon: wfRadiusCenter.lon },
        geometry: { type: 'Polygon', coordinates: [ring] },
      });
    }
    features.push({
      type: 'Feature',
      properties: { kind: 'center', radiusMiles: wfRadiusMiles },
      geometry: { type: 'Point', coordinates: [wfRadiusCenter.lon, wfRadiusCenter.lat] },
    });
    return { type: 'FeatureCollection', features };
  }, [wfRadiusCenter, wfRadiusQ.data, wfRadiusMiles]);

  const handleCloseDrawnShape = () => {
    if (drawVertices.length < 3) return;
    setDrawnPolygon({
      type: 'Polygon',
      coordinates: [[...drawVertices, drawVertices[0]]],
    });
    setMapToolMode('default');
    if (activePerils.length === 1) {
      const p = activePerils[0];
      setShapeEventPeril(p);
      setShapeDamagePct(p === 'CS' ? 20 : p === 'WF' ? 35 : p === 'EQ' ? 15 : p === 'WS' ? 10 : 12);
    }
  };

  const handleLoadShapeGeoJson = async (file: File | null) => {
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text()) as Record<string, unknown>;
      let geom: GeoJSON.Polygon | GeoJSON.MultiPolygon | null = null;
      if (parsed.type === 'Polygon' || parsed.type === 'MultiPolygon') {
        geom = parsed as unknown as GeoJSON.Polygon | GeoJSON.MultiPolygon;
      } else if (parsed.type === 'Feature' && parsed.geometry && typeof parsed.geometry === 'object') {
        const g = parsed.geometry as { type?: string };
        if (g.type === 'Polygon' || g.type === 'MultiPolygon') {
          geom = g as unknown as GeoJSON.Polygon | GeoJSON.MultiPolygon;
        }
      } else if (parsed.type === 'FeatureCollection' && Array.isArray(parsed.features)) {
        const polys: GeoJSON.Position[][][] = [];
        for (const f of parsed.features as { geometry?: GeoJSON.Geometry }[]) {
          if (f?.geometry?.type === 'Polygon') polys.push(f.geometry.coordinates);
          else if (f?.geometry?.type === 'MultiPolygon') polys.push(...f.geometry.coordinates);
        }
        if (polys.length === 1) geom = { type: 'Polygon', coordinates: polys[0] };
        else if (polys.length > 1) geom = { type: 'MultiPolygon', coordinates: polys };
      }
      if (geom) {
        setDrawVertices([]);
        setDrawnPolygon(geom);
        setMapToolMode('default');
      }
    } catch {
      // Ignore malformed JSON file
    }
  };

  const detail = detailQ.data?.programmeId === selectedProgId ? detailQ.data : undefined;
  const noUploadedExposure = Boolean(
    detail && detail.totalTivM === 0 && detail.locationCount === 0 && detail.geographies.length === 0,
  );

  const matchedDealGeo = useMemo(() => {
    if (subView !== 'deal' || industryActive || !selectedGeo || !dealGeoQ.data) return null;
    if (dealGeoQ.data.programmeId !== selectedProgId) return null;
    if (dealGeoQ.data.geographyId.toUpperCase() !== selectedGeo.geographyId.toUpperCase()) return null;
    return dealGeoQ.data;
  }, [subView, industryActive, selectedGeo, dealGeoQ.data, selectedProgId]);

  const matchedPortfolioGeo = useMemo(() => {
    if (subView !== 'portfolio' || industryActive || !selectedGeo || !portfolioGeoQ.data) return null;
    if (portfolioGeoQ.data.geographyId.toUpperCase() !== selectedGeo.geographyId.toUpperCase()) return null;
    return portfolioGeoQ.data;
  }, [subView, industryActive, selectedGeo, portfolioGeoQ.data]);

  const dealPanelMixes = useMemo(() => {
    if (!detail || subView !== 'deal' || industryActive) return null;
    if (matchedDealGeo) {
      return {
        byConstructionM: matchedDealGeo.byConstructionM,
        byCoastalBandM: matchedDealGeo.byCoastalBandM,
        byYearBuiltM: matchedDealGeo.byYearBuiltM,
        byOccupancyM: matchedDealGeo.byOccupancyM,
        byStoriesM: matchedDealGeo.byStoriesM,
      };
    }
    return computeDealFallbackMixes(detail, selectedGeo?.geographyId ?? null, activePerils);
  }, [detail, subView, industryActive, matchedDealGeo, selectedGeo?.geographyId, activePerils]);
  const activeProgMeta = programmes.find((p) => p.programmeId === selectedProgId);
  const pushRes = pushResult?.programmeId === selectedProgId ? pushResult : null;
  const primaryScenario = pushRes?.scenarios?.[0];

  const hurricaneTracks: HurricaneOverlayStorm[] = useMemo(
    () => (hurrEnabled ? hurricanesQ.data?.storms ?? [] : []),
    [hurrEnabled, hurricanesQ.data],
  );

  // Selected storm comes either from a custom wind field, clicking a HURDAT2 track on the map,
  // or picking a storm in the Live Storm / Replay panel.
  const baseSelectedStorm: HurricaneOverlayStorm | null = useMemo(() => {
    if (generatedStorm) return generatedStorm;
    if (!selectedStormId) return null;
    const fromTracks = hurricaneTracks.find((s) => s.stormId === selectedStormId);
    if (fromTracks) return fromTracks;
    const fromLive = [...(liveStormsQ.data?.active ?? []), ...(liveStormsQ.data?.replay ?? [])].find(
      (s) => s.stormId === selectedStormId,
    );
    if (fromLive) {
      return {
        stormId: fromLive.stormId,
        name: fromLive.name,
        year: fromLive.year ?? new Date().getUTCFullYear(),
        landfallState: fromLive.landfallState ?? '',
        landfallCategory: fromLive.landfallCategory ?? -2,
        peakWindKt: fromLive.intensityKt,
        peakWindMph: Math.round(fromLive.intensityKt * 1.15078 * 10) / 10,
        presetId: '',
        regionPerils: fromLive.landfallState ? [`US-${fromLive.landfallState}-WS`] : [],
        track: [],
        windSwaths: { type: 'FeatureCollection', features: [] },
      };
    }
    return null;
  }, [generatedStorm, selectedStormId, hurricaneTracks, liveStormsQ.data]);

  const needsReplayTrack = Boolean(baseSelectedStorm && !baseSelectedStorm.synthetic && baseSelectedStorm.track.length === 0);
  const replayStormQ = useQuery({
    queryKey: ['exposureHurricaneSwath', baseSelectedStorm?.stormId],
    queryFn: () =>
      fetchJson<HurricaneOverlayStorm>(`/api/exposure/overlays/hurricanes/${baseSelectedStorm!.stormId}/wind-field`),
    enabled: needsReplayTrack,
  });

  const selectedStorm: HurricaneOverlayStorm | null = useMemo(() => {
    if (!baseSelectedStorm) return null;
    if (needsReplayTrack && replayStormQ.data?.stormId === baseSelectedStorm.stormId) {
      return replayStormQ.data;
    }
    return baseSelectedStorm;
  }, [baseSelectedStorm, needsReplayTrack, replayStormQ.data]);

  // County-level wind-field impact (Exposure Eclipse HurricaneImpactPanel) for the deal or the sliced book
  const impactScope: 'deal' | 'portfolio' = subView === 'portfolio' ? 'portfolio' : 'deal';
  const impactEnabled = Boolean(selectedStorm) && !industryActive && (impactScope === 'portfolio' || Boolean(selectedProgId));
  const hurricaneImpactQ = useQuery({
    queryKey: [
      'hurricaneImpact',
      selectedStorm?.stormId,
      selectedStorm?.synthetic ? selectedStorm.peakWindKt : null,
      impactScope,
      impactScope === 'deal'
        ? selectedProgId
        : [
            portStatuses, portPerils, portRegions, portOffices, portCedent, portSearch,
            attrOccupancies, attrConstructions, attrYearBuilt, attrStories, attrCoastalBands,
          ],
    ],
    queryFn: () =>
      postJson<HurricaneImpactResponse>('/api/exposure/hurricanes/impact', {
        scope: impactScope,
        programmeId: impactScope === 'deal' ? selectedProgId : undefined,
        stormId: selectedStorm?.synthetic ? undefined : selectedStorm?.stormId,
        customStorm: selectedStorm?.synthetic ? customStormPayload(selectedStorm) : undefined,
        statuses: impactScope === 'portfolio' ? (portStatuses.length ? portStatuses : ['ALL']) : undefined,
        perils: impactScope === 'portfolio' && portPerils.length ? portPerils : undefined,
        regions: impactScope === 'portfolio' && portRegions.length ? portRegions : undefined,
        offices: impactScope === 'portfolio' && portOffices.length ? portOffices : undefined,
        cedents: impactScope === 'portfolio' && portCedent ? [portCedent] : undefined,
        search: impactScope === 'portfolio' ? portSearch.trim() || undefined : undefined,
        occupancies: impactScope === 'portfolio' && attrOccupancies.length ? attrOccupancies : undefined,
        constructions: impactScope === 'portfolio' && attrConstructions.length ? attrConstructions : undefined,
        yearBuilt: impactScope === 'portfolio' && attrYearBuilt.length ? attrYearBuilt : undefined,
        stories: impactScope === 'portfolio' && attrStories.length ? attrStories : undefined,
        coastalBands: impactScope === 'portfolio' && attrCoastalBands.length ? attrCoastalBands : undefined,
      }),
    enabled: impactEnabled,
    retry: false,
  });
  const impactData =
    impactEnabled &&
    hurricaneImpactQ.data?.stormId === selectedStorm?.stormId &&
    hurricaneImpactQ.data?.scope === impactScope &&
    (impactScope === 'portfolio' || hurricaneImpactQ.data?.programmeId === selectedProgId)
      ? hurricaneImpactQ.data
      : undefined;

  useEffect(() => {
    setCountyExposure({});
    setFocusedCounty(null);
  }, [selectedStorm?.stormId]);

  const pricedCounties: PricedCounty[] = useMemo(() => {
    if (!impactData) return [];
    return impactData.counties.map((c) => {
      const exp = countyExposure[c.geoid] ?? 1;
      const loss =
        damageModel === 'pcs'
          ? pcsCountyLoss(c.pcsLossM, c.tivM, exp, impactData.panelBand)
          : customCountyLoss(c.tivM, c.windBands, exp, sshws);
      return { ...c, exposedFraction: exp, loss };
    });
  }, [impactData, countyExposure, damageModel, sshws]);

  const impactTotals = useMemo(
    () =>
      pricedCounties.reduce(
        (acc, c) => ({ mean: acc.mean + c.loss.mean, low: acc.low + c.loss.low, high: acc.high + c.loss.high }),
        { mean: 0, low: 0, high: 0 },
      ),
    [pricedCounties],
  );

  const impactTopRegion = useMemo(() => {
    const byState = new Map<string, number>();
    for (const c of pricedCounties) byState.set(c.state, (byState.get(c.state) ?? 0) + c.loss.mean);
    const top = [...byState.entries()].sort((a, b) => b[1] - a[1])[0]?.[0];
    return top ? regionForState(top) : null;
  }, [pricedCounties]);

  // Available perils for PerilSelector
  const availablePerils = useMemo(() => {
    if (industryActive) return new Set(['WS']);
    if (subView === 'portfolio') return new Set(portfolioQ.data?.availablePerils ?? ALL_PERILS);
    return new Set(detail?.perils ?? []);
  }, [industryActive, subView, portfolioQ.data?.availablePerils, detail?.perils]);

  const hasYoyData = useMemo(
    () =>
      Boolean(
        detail &&
          (detail.yoyTivChangePct != null || (detail.yoyGeographies?.length ?? 0) > 0),
      ),
    [detail],
  );

  const activeMapDiff: ExposureMapDiffConfig | null = useMemo(() => {
    if (subView !== 'deal' || industryActive) return null;
    if (comparePanelOpen && compareSourcesQ.data?.comparable) {
      const leftLabel = compareSourcesQ.data.leftEdm || 'Left DB';
      const rightLabel = compareSourcesQ.data.rightEdm || 'Right DB';
      return {
        kind: 'SOURCE_DIFF',
        unit: diffUnit,
        baselineLabel: leftLabel,
        currentLabel: rightLabel,
        title:
          diffUnit === 'USD_M'
            ? `Source Diff Δ TIV (${rightLabel} − ${leftLabel})`
            : `Source Diff Δ % (${rightLabel} vs ${leftLabel})`,
      };
    }
    if (yoyMode && hasYoyData && detail) {
      const priorLabel = detail.priorTreatyYear
        ? `${detail.priorTreatyYear} Prior`
        : 'Prior Year';
      const curLabel = `${detail.treatyYear} Current`;
      return {
        kind: 'YOY',
        unit: diffUnit,
        baselineLabel: priorLabel,
        currentLabel: curLabel,
        title: diffUnit === 'USD_M' ? `YoY Δ TIV (${detail.currency || 'USD'})` : 'YoY Change',
      };
    }
    return null;
  }, [subView, industryActive, comparePanelOpen, compareSourcesQ.data, yoyMode, hasYoyData, detail, diffUnit]);

  // Map points based on active scope (Industry vs Deal vs Portfolio vs Map Diff) + PerilSelector filter
  const mapPoints: ExposureMapPoint[] = useMemo(() => {
    if (industryActive) {
      return industryQ.data?.mapFeatures ?? [];
    }
    if (subView === 'deal' && comparePanelOpen && compareSourcesQ.data?.comparable) {
      const diffRows = compareSourcesQ.data.geographies?.length
        ? compareSourcesQ.data.geographies
        : compareSourcesQ.data.topDivergentCounties.map((c) => ({
            ...c,
            country: 'US',
            region: c.state ? `US-${c.state}` : 'US',
            lat: 0,
            lon: 0,
            perils: [] as string[],
            leftLocationCount: undefined,
            rightLocationCount: undefined,
          }));
      const mapped: ExposureMapPoint[] = diffRows.map((g) => ({
        geographyId: g.geographyId,
        name: g.name,
        country: g.country || 'US',
        region: g.region || (g.state ? `US-${g.state}` : 'US'),
        lat: g.lat,
        lon: g.lon,
        tivM: g.rightTivM,
        baselineTivM: g.leftTivM,
        deltaTivM: g.deltaTivM,
        yoyPct: g.deltaPct,
        locationCount: g.rightLocationCount ?? 0,
        baselineLocationCount: g.leftLocationCount ?? null,
        perils: g.perils ?? [],
      }));
      if (!activePerils.length) return mapped;
      const set = new Set(activePerils);
      return mapped.filter((p) => !p.perils?.length || p.perils.some((pe) => perilMatchesFilter(pe, set)));
    }
    const base: ExposureMapPoint[] =
      subView === 'portfolio'
        ? (portfolioQ.data?.demoSeed?.running ? [] : (portfolioQ.data?.mapFeatures ?? []))
        : yoyMode && (detail?.yoyGeographies?.length ?? 0) > 0
          ? detail!.yoyGeographies!.map((g) => {
              const prior = g.priorTivM ?? null;
              const delta = g.yoyDeltaTivM != null ? g.yoyDeltaTivM : prior != null ? g.tivM - prior : null;
              const pct =
                g.yoyPct != null
                  ? g.yoyPct
                  : prior != null
                    ? prior > 1e-9
                      ? ((g.tivM - prior) / prior) * 100
                      : g.tivM > 1e-9
                        ? 100
                        : 0
                    : detail?.yoyTivChangePct ?? null;
              return {
                ...g,
                baselineTivM: prior,
                deltaTivM: delta,
                yoyPct: pct,
                baselineLocationCount: g.priorLocationCount ?? null,
              };
            })
          : (detail?.geographies ?? []).map((g) => {
              const prior = g.priorTivM ?? null;
              const delta = g.yoyDeltaTivM != null ? g.yoyDeltaTivM : prior != null ? g.tivM - prior : null;
              return {
                ...g,
                baselineTivM: prior,
                deltaTivM: delta,
                yoyPct: g.yoyPct ?? detail?.yoyTivChangePct ?? null,
                baselineLocationCount: g.priorLocationCount ?? null,
              };
            });
    if (!activePerils.length) return base;
    const set = new Set(activePerils);
    return base
      .filter((p) => {
        if (p.peril && perilMatchesFilter(p.peril, set)) return true;
        if (p.perils?.some((pe) => perilMatchesFilter(pe, set))) return true;
        return false;
      })
      .map(({ shareOfPortfolioPct: _staleShare, ...rest }) => rest);
  }, [
    industryActive,
    industryQ.data,
    subView,
    comparePanelOpen,
    compareSourcesQ.data,
    portfolioQ.data,
    yoyMode,
    detail,
    activePerils,
  ]);

  // Compute overlay-exposed TIV strictly from real geographic overlap with the active programme.
  // Never fall back to a fabricated percentage of totalTivM when there is zero overlap.
  const activeOverlayImpact = useMemo(() => {
    if (!detail || subView !== 'deal' || industryActive) return null;
    const uniqueGeos = dedupGeoMaxTiv(detail.geographies);

    if (selectedStorm && impactData) {
      const tivInField = impactData.summary.tivInFieldM;
      const hasOverlap = tivInField > 0 && impactTotals.mean > 0;
      return {
        kind: 'HURRICANE' as const,
        hasOverlap,
        title: `Hurricane ${selectedStorm.name} (${selectedStorm.year}) · ${impactData.summary.countiesImpacted} counties in wind field`,
        exposedTivM: Math.round(tivInField),
        exposedFraction: Number(Math.min(1, impactData.summary.exposedFraction).toFixed(6)),
        windMph: impactData.summary.peakWindMph,
        lossMeanM: impactTotals.mean,
        presetId: selectedStorm.presetId,
        eventPeril: 'WS',
        eventRegion: impactTopRegion ?? (selectedStorm.landfallState ? `US-${selectedStorm.landfallState}` : ''),
      };
    }
    if (selectedStorm) {
      // The impact request is still loading. Do not preview a share of county value.
      return null;
    }
    if (wildfireEnabled && wildfireQ.data) {
      const states = new Set(wildfireQ.data.affectedStates.map((s) => `US-${s.state.toUpperCase()}`));
      let matchedTiv = 0;
      for (const g of uniqueGeos) {
        const inPerimeter = pointInFeatureCollection(g.lon, g.lat, wildfireQ.data.perimeters);
        const inState = states.has(g.region.toUpperCase());
        if (inPerimeter || inState) matchedTiv += g.tivM;
      }
      const hasOverlap = matchedTiv > 0;
      const exposedTivM = hasOverlap ? Math.min(detail.totalTivM, matchedTiv) : 0;
      const frac = hasOverlap && detail.totalTivM > 0 ? Math.min(1, exposedTivM / detail.totalTivM) : 0;
      const topWfState = wildfireQ.data.affectedStates[0]?.state?.toUpperCase() || 'CA';
      return {
        kind: 'WILDFIRE' as const,
        hasOverlap,
        title: `Wildfire Footprint (${wildfireQ.data.counts.perimeters} active perimeters)`,
        exposedTivM: Math.round(exposedTivM),
        exposedFraction: Number(frac.toFixed(4)),
        damageRatio: 0.045,
        eventPeril: 'WF',
        eventRegion: `US-${topWfState}`,
      };
    }
    if (floodEnabled && floodQ.data) {
      const alertStates = new Set<string>();
      for (const feat of floodQ.data.alerts?.features ?? []) {
        const st = (feat.properties as Record<string, unknown> | null)?.state;
        if (typeof st === 'string' && st.trim()) alertStates.add(`US-${st.trim().toUpperCase()}`);
      }
      let matchedTiv = 0;
      for (const g of uniqueGeos) {
        const inAlertPoly = pointInFeatureCollection(g.lon, g.lat, floodQ.data.alerts);
        const inAlertState = alertStates.size > 0 && alertStates.has(g.region.toUpperCase());
        if (inAlertPoly || inAlertState) matchedTiv += g.tivM;
      }
      const hasOverlap = matchedTiv > 0;
      const exposedTivM = hasOverlap ? Math.min(detail.totalTivM, matchedTiv) : 0;
      const frac = hasOverlap && detail.totalTivM > 0 ? Math.min(1, exposedTivM / detail.totalTivM) : 0;
      const firstAlertRegion = [...alertStates][0] || 'US-FL';
      return {
        kind: 'FLOOD' as const,
        hasOverlap,
        title: `Flood Alert Footprint (${floodQ.data.counts.alerts} ${floodMinSeverity}+ alerts)`,
        exposedTivM: Math.round(exposedTivM),
        exposedFraction: Number(frac.toFixed(4)),
        damageRatio: 0.03,
        eventPeril: 'FL',
        eventRegion: firstAlertRegion,
      };
    }
    return null;
  }, [detail, subView, industryActive, selectedStorm, impactData, impactTotals.mean, impactTopRegion, wildfireEnabled, wildfireQ.data, floodEnabled, floodQ.data, floodMinSeverity]);

  // Auto-populate the editable event loss-type tag (Peril + Region) when an active map overlay changes
  useEffect(() => {
    if (activeOverlayImpact) {
      setEventPeril(activeOverlayImpact.eventPeril);
      setEventRegion(activeOverlayImpact.eventRegion);
    }
  }, [activeOverlayImpact?.kind, activeOverlayImpact?.eventPeril, activeOverlayImpact?.eventRegion]);

  const handlePushOverlayThroughLayers = () => {
    if (!activeOverlayImpact || !activeOverlayImpact.hasOverlap || !detail) return;
    setDrawerOpen(true);
    setDrawerTab('layers');
    const pct = Math.max(1, Math.round(activeOverlayImpact.exposedFraction * 100));
    setExposedFractionPct(pct);
    setEventPeril(activeOverlayImpact.eventPeril);
    setEventRegion(activeOverlayImpact.eventRegion);
    if (activeOverlayImpact.kind === 'HURRICANE' && 'lossMeanM' in activeOverlayImpact && activeOverlayImpact.lossMeanM) {
      // County-level wind-field loss goes through the programme's layers as the event's ground-up loss.
      const gross = Number(activeOverlayImpact.lossMeanM.toFixed(4));
      setMode('DIRECT_LOSS');
      setDirectLossM(gross);
      pushMut.mutate({
        programmeId: detail.programmeId,
        mode: 'DIRECT_LOSS',
        eventName: activeOverlayImpact.title,
        eventPeril: activeOverlayImpact.eventPeril,
        eventRegions: [activeOverlayImpact.eventRegion],
        grossLossM: gross,
        exposedFraction: activeOverlayImpact.exposedFraction,
      });
    } else if (activeOverlayImpact.kind === 'HURRICANE') {
      setMode('WIND_CURVE');
      setWindMph(activeOverlayImpact.windMph);
      pushMut.mutate({
        programmeId: detail.programmeId,
        mode: 'WIND_CURVE',
        eventName: activeOverlayImpact.title,
        eventPeril: activeOverlayImpact.eventPeril,
        eventRegions: [activeOverlayImpact.eventRegion],
        windMph: activeOverlayImpact.windMph,
        exposedFraction: activeOverlayImpact.exposedFraction,
      });
    } else {
      const dr = activeOverlayImpact.damageRatio ?? 0.04;
      setMode('DAMAGE_RATIO');
      setDamageRatioPct(Number((dr * 100).toFixed(2)));
      pushMut.mutate({
        programmeId: detail.programmeId,
        mode: 'DAMAGE_RATIO',
        eventName: activeOverlayImpact.title,
        eventPeril: activeOverlayImpact.eventPeril,
        eventRegions: [activeOverlayImpact.eventRegion],
        damageRatio: dr,
        exposedFraction: activeOverlayImpact.exposedFraction,
      });
    }
  };

  const handleStressTestFromOverlay = () => {
    setDrawerOpen(true);
    setDrawerTab('stress');
    if (selectedStorm) {
      if (selectedStorm.synthetic) {
        stressMut.mutate({
          eventKind: 'HURRICANE',
          customStorm: selectedStorm,
          eventName: `Hurricane ${selectedStorm.name} (${selectedStorm.year})`,
        });
      } else {
        setStressStormId(selectedStorm.stormId);
        stressMut.mutate({
          eventKind: 'HURRICANE',
          stormId: selectedStorm.stormId,
        });
      }
    } else if (wildfireEnabled && wildfireQ.data) {
      const wfRegions = wildfireQ.data.affectedStates.map((s) => `US-${s.state.toUpperCase()}`);
      stressMut.mutate({
        eventKind: 'WILDFIRE',
        eventName: `Wildfire Footprint (${wildfireQ.data.counts.perimeters} perimeters)`,
        eventPeril: 'WF',
        eventRegions: wfRegions.length ? wfRegions : ['US-CA'],
      });
    } else if (floodEnabled && floodQ.data) {
      const flRegions = [
        ...new Set(
          (floodQ.data.alerts?.features ?? [])
            .map((f) => (f.properties as Record<string, unknown> | null)?.state)
            .filter((s): s is string => typeof s === 'string' && Boolean(s.trim()))
            .map((s) => `US-${s.trim().toUpperCase()}`),
        ),
      ];
      stressMut.mutate({
        eventKind: 'FLOOD',
        eventName: `Flood Alert Footprint (${floodQ.data.counts.alerts} ${floodMinSeverity}+ alerts)`,
        eventPeril: 'FL',
        eventRegions: flRegions.length ? flRegions : ['US-FL', 'US-TX'],
      });
    }
  };

  // The currency of what is on the map and in the side panels now.
  const shownCurrency = industryActive ? 'USD' : subView === 'portfolio' ? portfolioQ.data?.currency : detail?.currency;
  const { fmtMoneyM, fmtMoneyB, unitM } = moneyIn(shownCurrency);
  const pushMoney = moneyIn(pushRes?.currency ?? detail?.currency);
  const stressMoney = moneyIn(stressResult?.currency);

  const handleExportImpactCsv = () => {
    if (!impactData) return;
    const { unitM } = moneyIn(impactData.currency);
    const rows = [
      ['GEOID', 'County', 'State', 'Peak Wind (kt)', 'TS %', 'Cat1 %', 'Cat2 %', 'Cat3 %', 'Cat4 %', 'Cat5 %', `TIV (${unitM})`, 'Exposed %', `Loss Mean (${unitM})`, `Loss Low (${unitM})`, `Loss High (${unitM})`],
      ...pricedCounties.map((c) => {
        const pct = (cat: number) => String(Math.round((c.windBands.find((b) => b.category === cat)?.areaFraction ?? 0) * 1000) / 10);
        return [
          csvTextCell(c.geoid),
          csvTextCell(c.name),
          csvTextCell(c.state),
          String(c.maxWindKt),
          pct(0), pct(1), pct(2), pct(3), pct(4), pct(5),
          String(c.tivM),
          String(Math.round(c.exposedFraction * 100)),
          c.loss.mean.toFixed(3),
          c.loss.low.toFixed(3),
          c.loss.high.toFixed(3),
        ];
      }),
    ];
    const blob = new Blob([rows.map((r) => r.join(',')).join('\n')], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `hurricane-impact-${impactData.stormName.toLowerCase().replace(/[^a-z0-9]+/g, '-')}-${impactData.scope}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleExportStressCsv = () => {
    if (!stressResult) return;
    const { unitM } = moneyIn(stressResult.currency);
    const rows = [
      ['Programme ID', 'Cedent', 'Programme', 'Office', 'Status', 'Direction', 'Structure', 'Demo data', `Exposed TIV (${unitM})`, 'Peak Wind (mph)', `Ground-Up Loss (${unitM})`, `Ceded Loss (${unitM})`, 'Impact Status', 'Top County'],
      ...stressResult.programmes.map((p) => [
        csvTextCell(p.programmeId),
        csvTextCell(p.cedentName),
        csvTextCell(p.programmeName),
        csvTextCell(p.office),
        csvTextCell(p.status),
        csvTextCell(p.direction),
        csvTextCell(p.structure),
        p.demoData ? 'Demo data' : '',
        String(p.exposedTivM),
        String(p.peakWindMph),
        String(p.groundUpLossM),
        String(p.cededLossM),
        csvTextCell(p.impactStatus),
        csvTextCell(p.topCounty ?? ''),
      ]),
    ];
    const csv = rows.map((r) => r.join(',')).join('\n');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `portfolio-stress-test-${stressResult.eventName.toLowerCase().replace(/[^a-z0-9]+/g, '-')}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleExportCsv = () => {
    const rows = activeMapDiff
      ? [
          [
            'Geography ID',
            'Name',
            'Region',
            csvTextCell(`${activeMapDiff.baselineLabel} (${unitM})`),
            csvTextCell(`${activeMapDiff.currentLabel} (${unitM})`),
            `Delta TIV (${unitM})`,
            'Delta (%)',
            'Locations',
            'Perils',
          ],
          ...mapPoints.map((p) => {
            const base = p.baselineTivM ?? 0;
            const delta = p.deltaTivM ?? p.tivM - base;
            const pct = p.yoyPct ?? (base > 1e-9 ? ((p.tivM - base) / base) * 100 : p.tivM > 1e-9 ? 100 : 0);
            return [
              csvTextCell(p.geographyId),
              csvTextCell(p.name),
              csvTextCell(p.region),
              base.toFixed(4),
              p.tivM.toFixed(4),
              delta.toFixed(4),
              pct.toFixed(2),
              String(p.locationCount ?? 0),
              csvTextCell((p.perils ?? (p.peril ? [p.peril] : [])).join('|')),
            ];
          }),
        ]
      : [
          ['Geography ID', 'Name', 'Region', `TIV (${unitM})`, 'Locations', 'Perils'],
          ...mapPoints.map((p) => [
            csvTextCell(p.geographyId),
            csvTextCell(p.name),
            csvTextCell(p.region),
            String(p.tivM),
            p.locationCount == null || (p as { locationCountProvided?: boolean }).locationCountProvided === false
              ? 'Not provided'
              : String(p.locationCount),
            csvTextCell((p.perils ?? (p.peril ? [p.peril] : [])).join('|')),
          ]),
        ];
    const csv = rows.map((r) => r.join(',')).join('\n');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = industryActive
      ? `exposure-eclipse-industry-${industrySegment.toLowerCase()}.csv`
      : subView === 'portfolio'
        ? 'exposure-eclipse-portfolio.csv'
        : activeMapDiff?.kind === 'SOURCE_DIFF'
          ? `exposure-diff-${selectedProgId}.csv`
          : activeMapDiff?.kind === 'YOY'
            ? `exposure-yoy-${selectedProgId}.csv`
            : `exposure-eclipse-${selectedProgId}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const mapTitle = industryActive
    ? `Industry (US Windstorm · ${industrySegment})`
    : subView === 'portfolio'
      ? 'Portfolio Exposure Map (Across Book)'
      : activeMapDiff?.kind === 'SOURCE_DIFF' && compareSourcesQ.data
        ? `${detail?.cedentName ?? selectedProgId} — ${compareSourcesQ.data.rightEdm} vs ${compareSourcesQ.data.leftEdm}`
        : activeMapDiff?.kind === 'YOY' && detail
          ? `${detail.cedentName} — YoY Exposure (${detail.priorTreatyYear ?? detail.treatyYear - 1} → ${detail.treatyYear})`
          : detail
            ? `${detail.cedentName} — Exposure Footprint`
            : 'Exposure Footprint';

  const activeFilterCount =
    portPerils.length + portRegions.length + portOffices.length + (portCedent ? 1 : 0) + (portSearch.trim() ? 1 : 0);

  return (
    <div className={`wb-scope ee-workspace ${embedded ? 'ee-embedded' : ''}`} data-testid="exposure-eclipse-workspace">
      <div className="ee-body" ref={bodyRef}>
        {/* LEFT RAIL: replaces the Kraken navigation while on Exposure, with a way back */}
        {!leftOpen ? (
          <div className="ee-collapsed-rail ee-rail-navy" data-testid="ee-left-collapsed">
            {onBackToMenu && (
              <button
                type="button"
                className="ee-rail-icon-btn"
                onClick={onBackToMenu}
                aria-label="Back to Kraken menu"
                title="Back to Kraken menu"
              >
                ←
              </button>
            )}
            <button
              type="button"
              className="ee-collapsed-btn"
              onClick={() => setLeftOpen(true)}
              style={{ transform: 'rotate(180deg)', color: '#e2e8f0' }}
              aria-label="Show Exposure sidebar"
            >
              ▶ {subView === 'portfolio' ? 'Portfolio' : 'Programme'}
            </button>
          </div>
        ) : (
          <aside
            className="ee-left-rail"
            aria-label="Exposure sidebar"
            data-testid="ee-left-sidebar"
            style={{ width: paneWidths.left, maxWidth: 'none' }}
          >
            <div className="ee-rail-brand">
              <div style={{ display: 'flex', alignItems: 'center', gap: 9, minWidth: 0 }}>
                <div className="ee-rail-brand-mark">K</div>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 700, fontSize: 14, color: '#fff', lineHeight: 1.15 }}>Kraken</div>
                  <div style={{ fontSize: 10.5, color: '#94a3b8' }}>Exposure &amp; Impact</div>
                </div>
              </div>
              <button
                type="button"
                className="ee-rail-icon-btn"
                onClick={() => setLeftOpen(false)}
                aria-label="Collapse sidebar"
                title="Hide sidebar"
              >
                ◀
              </button>
            </div>
            {onBackToMenu && (
              <button
                type="button"
                className="ee-rail-back"
                onClick={onBackToMenu}
                data-testid="ee-back-to-menu"
              >
                ← Back to main menu
              </button>
            )}
            <span className="ee-section-label" style={{ margin: 0 }}>
              {subView === 'portfolio' ? 'Portfolio Slice & Dice' : 'Active Programme Scope'}
            </span>

            {/* Mode switcher: Deal Scope vs Portfolio View */}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 5 }}>
              <button
                type="button"
                className={`ee-btn ${subView === 'deal' ? 'ee-btn-primary' : ''}`}
                style={{ justifyContent: 'center', fontSize: 11.5 }}
                onClick={() => {
                  setSubView('deal');
                  setIndustryActive(false);
                  setDrawerTab('layers');
                }}
              >
                Deal Exposure &amp; Layer Calc
              </button>
              <button
                type="button"
                className={`ee-btn ${subView === 'portfolio' ? 'ee-btn-primary' : ''}`}
                style={{ justifyContent: 'center', fontSize: 11.5 }}
                onClick={() => {
                  setSubView('portfolio');
                  setIndustryActive(false);
                  setDrawerTab('stress');
                }}
              >
                Portfolio Exposure View
              </button>
            </div>

            {/* INDUSTRY EXPOSURE CARD (always clickable in both Deal Scope & Portfolio View) */}
            <div
              className={`ee-card ${industryActive ? 'ee-card-active' : ''}`}
              style={{ cursor: 'pointer' }}
              onClick={() => setIndustryActive((v) => !v)}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  setIndustryActive((v) => !v);
                }
              }}
              data-testid="ee-industry-card"
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                <strong style={{ fontSize: 12.5, color: 'var(--ee-ink-900)' }}>Industry</strong>
                <span className="ee-badge ee-badge-info">US-WS · 1,276 Counties</span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--ee-ink-500)', marginTop: 3, lineHeight: 1.35 }}>
                US windstorm industry TIV ($67.0T bundled). Res / Com / Auto segments — never summed into portfolio TIV.
              </div>
              <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--ee-brand-700)', marginTop: 4 }}>
                {industryActive ? '● Viewing Industry Layer (click to return)' : 'Click to view Industry Exposure →'}
              </div>
            </div>

            {/* ── DEAL SCOPE SIDEBAR (strictly scoped to the active programme; does NOT list other programmes) ── */}
            {subView === 'deal' && (
              <>
                {detail ? (
                  <>
                    <div
                      className={`ee-card ${!industryActive ? 'ee-card-active' : ''}`}
                      onClick={() => industryActive && setIndustryActive(false)}
                      style={{ cursor: industryActive ? 'pointer' : 'default' }}
                      data-testid="ee-active-programme-card"
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 6 }}>
                        <div>
                          <div style={{ fontWeight: 700, fontSize: 13.5, color: 'var(--ee-ink-900)' }}>
                            {detail.cedentName}
                          </div>
                          <div style={{ fontSize: 11.5, color: 'var(--ee-ink-600)', marginTop: 1 }}>
                            {detail.programmeName}
                          </div>
                        </div>
                        <span className={statusBadgeClass(detail.status)}>{detail.status}</span>
                      </div>

                      <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap', marginTop: 7 }}>
                        <span className="ee-badge ee-badge-info">{detail.office}</span>
                        <span className="ee-badge ee-badge-info">{detail.treatyYear}</span>
                        {detail.demoData ? <span className="ee-badge" data-testid="ee-demo-data">Demo data</span> : null}
                        {detail.ertStatus && !['ERT_READY', 'UPLOADED', 'NO_EXPOSURE'].includes(detail.ertStatus) ? (
                          <span className="ee-badge ee-badge-ok">{detail.ertStatus}</span>
                        ) : null}
                      </div>

                      <div
                        style={{
                          marginTop: 9,
                          paddingTop: 8,
                          borderTop: '1px solid var(--ee-ink-200)',
                          display: 'grid',
                          gridTemplateColumns: '1fr auto',
                          gap: '4px 8px',
                          fontSize: 11.5,
                        }}
                      >
                        <span style={{ color: 'var(--ee-ink-500)' }}>Total Client TIV</span>
                        <strong>
                          {detail.totalTivM >= 1000
                            ? fmtMoneyB(detail.totalTivM / 1000, 2)
                            : fmtMoneyM(detail.totalTivM, 1)}
                        </strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Locations</span>
                        <strong>{detail.locationCountProvided === false ? 'Not provided' : fmtNum(detail.locationCount, 0)}</strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Structure</span>
                        <strong>
                          {fmtMoneyM(detail.limitM, 0)} xs {fmtMoneyM(detail.attachmentM, 0)}
                        </strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Layers / Signed</span>
                        <strong>
                          {detail.layers.length} · {fmtRatioPct(detail.signedLine, 1)}
                        </strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Database</span>
                        <strong data-testid="ee-active-db" style={{ fontSize: 11, wordBreak: 'break-all' }}>
                          {detail.edmDatabaseName || 'None'}
                        </strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>File</span>
                        <strong data-testid="ee-source-file" style={{ fontSize: 11, wordBreak: 'break-all' }}>
                          {detail.sourceFileName || 'Not provided'}
                        </strong>
                      </div>

                      {/* Linked Prior-Year Deal & YoY Exposure Summary */}
                      <div
                        data-testid="ee-prior-year-link"
                        style={{
                          marginTop: 8,
                          paddingTop: 7,
                          borderTop: '1px dashed var(--ee-ink-200)',
                          fontSize: 11,
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                          <span style={{ color: 'var(--ee-ink-500)', fontWeight: 600 }}>Prior Year (YoY)</span>
                          {detail.priorProgrammeId ? (
                            <span style={{ fontWeight: 700, color: 'var(--ee-ink-900)' }}>
                              {detail.priorTreatyYear ? `${detail.priorTreatyYear} · ` : ''}
                              {detail.priorUniqueCode || detail.priorProgrammeId}
                            </span>
                          ) : (
                            <span style={{ color: 'var(--ee-ink-400)' }}>Not linked</span>
                          )}
                        </div>
                        {detail.priorProgrammeId && (
                          <>
                            {detail.priorProgrammeName && (
                              <div
                                style={{
                                  fontSize: 10.5,
                                  color: 'var(--ee-ink-600)',
                                  marginTop: 2,
                                  overflow: 'hidden',
                                  textOverflow: 'ellipsis',
                                  whiteSpace: 'nowrap',
                                }}
                                title={`${detail.priorProgrammeName} (${detail.priorProgrammeId})`}
                              >
                                {detail.priorProgrammeName}
                              </div>
                            )}
                            {detail.priorTivM != null ? (
                              <div
                                style={{
                                  display: 'flex',
                                  justifyContent: 'space-between',
                                  alignItems: 'center',
                                  gap: 6,
                                  marginTop: 4,
                                }}
                              >
                                <span style={{ color: 'var(--ee-ink-600)' }}>
                                  Prior:{' '}
                                  <strong>
                                    {detail.priorTivM >= 1000
                                      ? fmtMoneyB(detail.priorTivM / 1000, 2)
                                      : fmtMoneyM(detail.priorTivM, 1)}
                                  </strong>
                                  {detail.yoyTivChangePct != null && (
                                    <span
                                      style={{
                                        marginLeft: 5,
                                        fontWeight: 700,
                                        color:
                                          detail.yoyTivChangePct > 0.05
                                            ? '#1d4ed8'
                                            : detail.yoyTivChangePct < -0.05
                                              ? '#b91c1c'
                                              : 'var(--ee-ink-700)',
                                      }}
                                    >
                                      ({detail.yoyTivChangePct >= 0 ? '+' : ''}
                                      {fmtPct(detail.yoyTivChangePct, 1)})
                                    </span>
                                  )}
                                </span>
                                {hasYoyData && (
                                  <button
                                    type="button"
                                    className={`ee-btn ${yoyMode ? 'ee-btn-primary' : ''}`}
                                    style={{ padding: '1px 7px', fontSize: 10.5 }}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setYoyMode((prev) => {
                                        const next = !prev;
                                        if (next) {
                                          setComparePanelOpen(false);
                                          setDiffUnit('PCT');
                                        }
                                        return next;
                                      });
                                    }}
                                  >
                                    {yoyMode ? '● YoY Active' : 'Map YoY'}
                                  </button>
                                )}
                              </div>
                            ) : (
                              <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginTop: 2 }}>
                                Linked — no prior-year exposure uploaded
                              </div>
                            )}
                          </>
                        )}
                      </div>

                      {noUploadedExposure && (
                        <p data-testid="no-exposure-uploaded" style={{ margin: '8px 0 0', fontSize: 12, color: 'var(--ee-ink-700)' }}>
                          No exposure uploaded for this programme
                        </p>
                      )}

                      {onOpenStructure && (
                        <button
                          type="button"
                          className="ee-btn ee-btn-primary"
                          style={{ width: '100%', justifyContent: 'center', marginTop: 9 }}
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenStructure(detail.programmeId);
                          }}
                        >
                          Open Programme Structure →
                        </button>
                      )}
                    </div>

                    {/* Region-Peril TIV Breakdown */}
                    <div className="ee-card">
                      <div className="ee-section-label">Region-Peril Footprint</div>
                      <div style={{ display: 'grid', gap: 4 }}>
                        {Object.entries(detail.granularTivM).map(([rp, tiv]) => (
                          <div
                            key={rp}
                            style={{
                              display: 'flex',
                              justifyContent: 'space-between',
                              fontSize: 11.5,
                              padding: '2px 0',
                              borderBottom: '1px solid var(--ee-ink-100)',
                            }}
                          >
                            <span style={{ fontWeight: 600, color: 'var(--ee-brand-700)' }}>{rp}</span>
                            <span>
                              <strong>{fmtMoneyM(tiv, 0)}</strong>{' '}
                              <span style={{ color: 'var(--ee-ink-500)', fontSize: 10.5 }}>
                                ({fmtPct((tiv / Math.max(detail.totalTivM, 1)) * 100, 0)})
                              </span>
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </>
                ) : !selectedProgId ? (
                  <div className="ee-card" style={{ color: 'var(--ee-ink-600)', fontSize: 12 }}>
                    <div style={{ fontWeight: 600, marginBottom: 6 }}>No deal selected</div>
                    <div style={{ marginBottom: 8 }}>
                      Search and pick a programme in the chooser above, or switch to the Portfolio Book map view.
                    </div>
                    <button
                      type="button"
                      className="ee-btn ee-btn-primary"
                      onClick={() => setSubView('portfolio')}
                    >
                      View Full Portfolio Book →
                    </button>
                  </div>
                ) : (
                  <div className="ee-card" style={{ color: 'var(--ee-ink-500)', fontSize: 12 }}>
                    Loading programme exposure…
                  </div>
                )}
              </>
            )}

            {/* ── PORTFOLIO SLICE & DICE SIDEBAR ── */}
            {subView === 'portfolio' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }} data-testid="ee-portfolio-filters">
                <div>
                  <label className="ee-section-label" style={{ display: 'block' }}>
                    Search Cedent / Programme
                  </label>
                  <input
                    className="ee-input"
                    type="search"
                    placeholder="cedent / programme / id…"
                    value={portSearch}
                    onChange={(e) => setPortSearch(e.target.value)}
                    style={{ width: '100%' }}
                  />
                </div>

                {/* Status multi-select slice & dice */}
                <div className="ee-card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <span className="ee-section-label" style={{ margin: 0 }}>
                      Status ({portStatuses.length ? portStatuses.length : 'All active'})
                    </span>
                    <div style={{ display: 'flex', gap: 4 }}>
                      <button
                        type="button"
                        className="ee-btn-ghost"
                        style={{ fontSize: 10.5, padding: '1px 5px', border: 'none', cursor: 'pointer' }}
                        onClick={() => setPortStatuses(['BOUND'])}
                      >
                        Bound
                      </button>
                      <button
                        type="button"
                        className="ee-btn-ghost"
                        style={{ fontSize: 10.5, padding: '1px 5px', border: 'none', cursor: 'pointer' }}
                        onClick={() => setPortStatuses([])}
                        title="Active deals only. Expired, declined, and NTU stay out unless you select those statuses."
                      >
                        All active
                      </button>
                    </div>
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {(portfolioQ.data?.availableStatuses ?? ['BOUND', 'QUOTED', 'AUTHORIZED', 'DRAFT', 'DECLINED', 'EXPIRED']).map(
                      (st) => {
                        const active = portStatuses.includes(st);
                        const cnt = portfolioQ.data?.statusCounts?.[st];
                        return (
                          <button
                            key={st}
                            type="button"
                            className={`ee-chip ${active ? 'active' : ''}`}
                            onClick={() => setPortStatuses((prev) => toggleInList(prev, st))}
                          >
                            {st}
                            {cnt !== undefined && <span style={{ opacity: 0.75 }}>({cnt})</span>}
                          </button>
                        );
                      },
                    )}
                  </div>
                </div>

                {/* Peril multi-select */}
                <div className="ee-card">
                  <div className="ee-section-label">Peril</div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {(portfolioQ.data?.availablePerils ?? ALL_PERILS)
                      .map((p) => (
                      <button
                        key={p}
                        type="button"
                        className={`ee-chip ${portPerils.includes(p) ? 'active' : ''}`}
                        onClick={() => setPortPerils((prev) => toggleInList(prev, p))}
                      >
                        {p}
                      </button>
                    ))}
                  </div>
                </div>

                {/* Region multi-select */}
                <div className="ee-card">
                  <div className="ee-section-label">Region</div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {(portfolioQ.data?.availableRegions ?? ['US-FL', 'US-TX', 'US-SE', 'US-NE', 'US-CA', 'EU-DE', 'JP-TY', 'AU-QLD']).map(
                      (r) => (
                        <button
                          key={r}
                          type="button"
                          className={`ee-chip ${portRegions.includes(r) ? 'active' : ''}`}
                          onClick={() => setPortRegions((prev) => toggleInList(prev, r))}
                        >
                          {r}
                        </button>
                      ),
                    )}
                  </div>
                </div>

                {/* Office multi-select */}
                <div className="ee-card">
                  <div className="ee-section-label">Office</div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {(portfolioQ.data?.availableOffices ?? ['BDA', 'LON', 'ZRH']).map((o) => (
                      <button
                        key={o}
                        type="button"
                        className={`ee-chip ${portOffices.includes(o) ? 'active' : ''}`}
                        onClick={() => setPortOffices((prev) => toggleInList(prev, o))}
                      >
                        {o}
                      </button>
                    ))}
                  </div>
                </div>

                {/* Cedent filter */}
                <div>
                  <label className="ee-section-label" style={{ display: 'block' }}>
                    Cedent
                  </label>
                  <select
                    className="ee-select"
                    value={portCedent}
                    onChange={(e) => setPortCedent(e.target.value)}
                    style={{ width: '100%' }}
                    aria-label="Filter by cedent"
                  >
                    <option value="">All Cedents ({portfolioQ.data?.availableCedents?.length ?? '—'})</option>
                    {(portfolioQ.data?.availableCedents ?? []).map((ced) => (
                      <option key={ced} value={ced}>
                        {ced}
                      </option>
                    ))}
                  </select>
                </div>

                {/* Property Attributes (Exposure Eclipse visual pivot filters) */}
                <div className="ee-card" data-testid="ee-attribute-filters">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <span className="ee-section-label" style={{ margin: 0 }}>
                      Property Attributes
                    </span>
                    {(attrOccupancies.length + attrConstructions.length + attrYearBuilt.length + attrStories.length + attrCoastalBands.length) > 0 && (
                      <button
                        type="button"
                        className="ee-btn-ghost"
                        style={{ fontSize: 10.5, padding: '1px 5px', border: 'none', cursor: 'pointer' }}
                        onClick={() => {
                          setAttrOccupancies([]);
                          setAttrConstructions([]);
                          setAttrYearBuilt([]);
                          setAttrStories([]);
                          setAttrCoastalBands([]);
                        }}
                      >
                        Clear
                      </button>
                    )}
                  </div>
                  <div style={{ display: 'grid', gap: 7 }}>
                    {(
                      [
                        ['Occupancy', portfolioQ.data?.availableByOccupancyM, attrOccupancies, setAttrOccupancies],
                        ['Build Material', portfolioQ.data?.availableByConstructionM, attrConstructions, setAttrConstructions],
                        ['Property Age (Year Built)', portfolioQ.data?.availableByYearBuiltM, attrYearBuilt, setAttrYearBuilt],
                        ['Stories', portfolioQ.data?.availableByStoriesM, attrStories, setAttrStories],
                      ] as const
                    ).map(([label, available, selected, setSelected]) => {
                      const options = Object.keys(available ?? {});
                      const shown = [...new Set([...options, ...selected])];
                      return (
                        <div key={label}>
                          <div style={{ fontSize: 10, fontWeight: 700, color: 'var(--ee-ink-500)', marginBottom: 3 }}>{label}</div>
                          {shown.length === 0 ? (
                            <div style={{ fontSize: 11, color: 'var(--ee-ink-500)' }}>Not provided</div>
                          ) : (
                            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 3 }}>
                              {shown.map((option) => (
                                <button
                                  key={option}
                                  type="button"
                                  className={`ee-chip ${selected.includes(option) ? 'active' : ''}`}
                                  onClick={() => setSelected((prev) => toggleInList(prev, option))}
                                >
                                  {option}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>

                {(activeFilterCount > 0 || portStatuses.length > 0 || attrOccupancies.length > 0 || attrConstructions.length > 0 || attrYearBuilt.length > 0 || attrStories.length > 0 || attrCoastalBands.length > 0) && (
                  <button
                    type="button"
                    className="ee-btn"
                    style={{ justifyContent: 'center' }}
                    onClick={() => {
                      setPortStatuses([]);
                      setPortPerils([]);
                      setPortRegions([]);
                      setPortOffices([]);
                      setPortCedent('');
                      setPortSearch('');
                      setAttrOccupancies([]);
                      setAttrConstructions([]);
                      setAttrYearBuilt([]);
                      setAttrStories([]);
                      setAttrCoastalBands([]);
                    }}
                  >
                    Reset all portfolio filters
                  </button>
                )}

                {portfolioQ.data?.demoSeed?.running ? (
                  <div className="ee-card" style={{ background: 'var(--ee-brand-50)', borderColor: 'var(--ee-brand-400)' }} data-testid="ee-demo-seed-loading">
                    <div style={{ fontSize: 11, color: 'var(--ee-brand-700)', fontWeight: 700 }}>
                      DEMO DATA
                    </div>
                    <div style={{ fontSize: 16, fontWeight: 800, color: 'var(--ee-ink-900)', marginTop: 2 }}>
                      Demo data is loading
                    </div>
                    <div style={{ fontSize: 11, color: 'var(--ee-ink-600)', marginTop: 4 }}>
                      {portfolioQ.data.demoSeed.done} of {portfolioQ.data.demoSeed.total} programmes
                    </div>
                  </div>
                ) : portfolioQ.data && (
                  <div className="ee-card" style={{ background: 'var(--ee-brand-50)', borderColor: 'var(--ee-brand-400)' }}>
                    <div style={{ fontSize: 11, color: 'var(--ee-brand-700)', fontWeight: 700 }}>
                      MATCHED BOOK SUMMARY
                    </div>
                    <div style={{ fontSize: 18, fontWeight: 800, color: 'var(--ee-ink-900)', marginTop: 2 }}>
                      {fmtMoneyB(portfolioQ.data.totalTivM / 1000, 2)}
                    </div>
                    <div style={{ fontSize: 11, color: 'var(--ee-ink-600)' }}>
                      {portfolioQ.data.programmeCount} programmes · {portfolioQ.data.cedentCount} cedents ·{' '}
                      {portfolioQ.data.locationsProvided === false ? 'locations not provided' : `${fmtNum(portfolioQ.data.totalLocations, 0)} locs`}
                    </div>
                    {(portfolioQ.data.demoTivM ?? 0) > 0 && (portfolioQ.data.realTivM ?? 0) > 0 ? (
                      <div style={{ fontSize: 11, color: 'var(--ee-ink-700)', marginTop: 4 }}>
                        Demo data is {fmtMoneyM(portfolioQ.data.demoTivM ?? 0, 1)} of this total. Uploaded exposure is {fmtMoneyM(portfolioQ.data.realTivM ?? 0, 1)}.
                      </div>
                    ) : (portfolioQ.data.demoTivM ?? 0) > 0 ? (
                      <div style={{ fontSize: 11, color: 'var(--ee-ink-700)', marginTop: 4 }} data-testid="ee-book-demo-data">
                        Demo data. Sample location rows, in the same shape as an upload.
                      </div>
                    ) : null}
                    {(portfolioQ.data.attributeExclusion?.excludedProgrammeCount ?? 0) > 0 ? (
                      <div style={{ fontSize: 11, color: 'var(--ee-ink-700)', marginTop: 4 }} data-testid="ee-attribute-exclusion">
                        Left out {portfolioQ.data.attributeExclusion?.excludedProgrammeCount} programmes
                        {' '}({fmtMoneyM(portfolioQ.data.attributeExclusion?.excludedTivM ?? 0, 1)}) with no matching attribute.
                      </div>
                    ) : null}
                  </div>
                )}
              </div>
            )}
            <div className="ee-rail-footer">Built by Anfossi Capital</div>
          </aside>
        )}

        {leftOpen && (
          <PaneDivider
            testId="ee-pane-divider-left"
            label="Resize exposure sidebar"
            onDelta={(dx) => resizePane('left', dx)}
          />
        )}

        {/* ────────────────── CENTER MAP + BOTTOM WORKBENCH ────────────────── */}
        <section className="ee-center" ref={centerRef}>
          {(onNavigateTab || onOpenStructure) && (
            <>
              <div className="ee-topstrip" data-testid="ee-topstrip">
                <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0, flex: '1 1 auto' }}>
                  <ActorNameControl />
                  {onNavigateTab ? (
                    <ProgrammeBreadcrumb
                      current="exposure"
                      variant="ee"
                      onNavigate={onNavigateTab}
                    />
                  ) : null}
                </div>
                {onOpenStructure && selectedProgId && (
                  <button
                    type="button"
                    className="ee-btn ee-btn-primary"
                    style={{ fontSize: 11.5, padding: '3px 10px', flexShrink: 0 }}
                    onClick={() => onOpenStructure(selectedProgId)}
                  >
                    Open Structure →
                  </button>
                )}
              </div>
              <ProgrammeHeader
                variant="ee"
                programme={
                  activeProgMeta ??
                  (detail && selectedProgId
                    ? ({
                        programmeId: selectedProgId,
                        cedentName: detail.cedentName,
                        programmeName: detail.programmeName,
                        status: detail.status,
                      } as ProgrammeDeal)
                    : null)
                }
                pageTitle="Exposure & Map"
              />
            </>
          )}
          {/* Exposure Eclipse MapToolbar */}
          <div className="ee-toolbar" data-testid="ee-map-toolbar">
            <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
              <span
                style={{
                  fontSize: 11,
                  fontWeight: 700,
                  textTransform: 'uppercase',
                  letterSpacing: '0.04em',
                  color: industryActive ? '#92400e' : 'var(--ee-brand-700)',
                  background: industryActive ? 'var(--ee-warn-100)' : 'var(--ee-brand-50)',
                  border: `1px solid ${industryActive ? 'var(--ee-warn-500)' : 'var(--ee-brand-400)'}`,
                  padding: '2px 8px',
                  borderRadius: 999,
                }}
              >
                {industryActive
                  ? `Industry · ${industrySegment}`
                  : subView === 'portfolio'
                    ? `Portfolio · ${portfolioQ.data?.programmeCount ?? 0} deals`
                    : detail?.cedentName ?? 'Deal'}
              </span>

              {/* PerilSelector */}
              <div
                role="group"
                aria-label="Peril filter"
                style={{
                  display: 'inline-flex',
                  gap: 2,
                  padding: '2px 3px',
                  background: 'var(--ee-ink-0)',
                  border: '1px solid var(--ee-ink-300)',
                  borderRadius: 999,
                }}
              >
                <button
                  type="button"
                  className={`ee-chip ${activePerils.length === 0 ? 'active' : ''}`}
                  style={{ border: 'none' }}
                  onClick={() => setActivePerils([])}
                >
                  ALL
                </button>
                {ALL_PERILS.map((p) => {
                  const enabled = availablePerils.size === 0 || availablePerils.has(p);
                  return (
                    <button
                      key={p}
                      type="button"
                      disabled={!enabled}
                      className={`ee-chip ${activePerils.includes(p) && enabled ? 'active' : ''}`}
                      style={{ border: 'none' }}
                      onClick={() => enabled && setActivePerils((prev) => toggleInList(prev, p))}
                    >
                      {p}
                    </button>
                  );
                })}
              </div>

              {/* PerilVista Historical HURDAT2 Tracks & Filters */}
              <HurricaneControls
                enabled={hurrEnabled}
                onToggle={() => {
                  const next = !hurrEnabled;
                  setHurrEnabled(next);
                  if (!next) {
                    setSelectedStormId(null);
                    setGeneratedStorm(null);
                    setFocusedCounty(null);
                    setImpactDocked(false);
                  }
                }}
                yearMin={hurrYearMin}
                yearMax={hurrYearMax}
                onYearRange={(min, max) => {
                  setHurrYearMin(min);
                  setHurrYearMax(max);
                }}
                minCategory={hurrMinCat}
                onMinCategory={setHurrMinCat}
                landfallOnly={hurrLandfallOnly}
                onLandfallOnly={setHurrLandfallOnly}
                landfallStates={hurrLandfallStates}
                onToggleState={(code) => setHurrLandfallStates((prev) => toggleInList(prev, code))}
                onClearStates={() => setHurrLandfallStates([])}
                storms={hurricaneTracks}
                activeStormId={selectedStorm?.stormId ?? null}
                onSelectStorm={(sid) => {
                  setGeneratedStorm(null);
                  setSelectedStormId(sid);
                  setFocusedCounty(null);
                  if (!sid) setImpactDocked(false);
                }}
                loading={hurricanesQ.isFetching}
              />

              {/* PerilVista Live Storm & Recon cyan pill */}
              <button
                type="button"
                className="ee-chip"
                data-testid="ee-live-storm-toggle"
                aria-pressed={liveStormOpen}
                onClick={() => {
                  if (liveStormOpen) {
                    setLiveStormOpen(false);
                  } else {
                    setLiveStormCollapsed(false);
                    setLiveStormOpen(true);
                  }
                }}
                style={
                  liveStormOpen || reconEnabled || Boolean(generatedStorm)
                    ? { background: '#0891b2', borderColor: '#0891b2', color: '#fff' }
                    : undefined
                }
                title="Active NHC Atlantic storms, Hurricane Hunter aircraft (HDOB/VDM), Replay storms, and Custom Wind Field generator"
              >
                {selectedStorm && liveStormOpen ? `Live: ${selectedStorm.name}` : 'Live storm'}
              </button>

              {/* Hazard Risk Overlays (Tornado / Hail / Wildfire Climatology) */}
              <div
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 3,
                  padding: '2px 6px',
                  background: 'var(--ee-ink-0)',
                  border: '1px solid var(--ee-ink-200)',
                  borderRadius: 999,
                  fontSize: 11,
                }}
              >
                <span style={{ fontWeight: 700, color: 'var(--ee-ink-500)', fontSize: 10.5 }}>Risk:</span>
                {(['tornado', 'hail'] as const).map((h) => (
                  <button
                    key={h}
                    type="button"
                    className={`ee-chip ${activeHazard === h ? 'active' : ''}`}
                    style={
                      activeHazard === h
                        ? {
                            background: h === 'tornado' ? '#dc2626' : '#3730a3',
                            borderColor: 'transparent',
                            color: '#fff',
                          }
                        : undefined
                    }
                    onClick={() => setActiveHazard((prev) => (prev === h ? null : h))}
                  >
                    {h === 'tornado' ? 'Tornado' : 'Hail'}
                  </button>
                ))}
              </div>

              {/* Live Wildfire & Flood overlays */}
              <button
                type="button"
                className="ee-chip"
                style={
                  wildfireEnabled
                    ? { background: '#ea580c', borderColor: '#ea580c', color: '#fff' }
                    : undefined
                }
                aria-pressed={wildfireEnabled}
                onClick={() => {
                  const next = !wildfireEnabled;
                  setWildfireEnabled(next);
                  if (!next && mapToolMode === 'wildfire-radius') {
                    setMapToolMode('default');
                    setWfRadiusCenter(null);
                  }
                }}
              >
                Wildfire (live)
              </button>
              {(wildfireEnabled || activePerils.includes('WF')) && (
                <button
                  type="button"
                  className="ee-chip"
                  data-testid="ee-wf-radius-btn"
                  style={
                    mapToolMode === 'wildfire-radius' || Boolean(wfRadiusCenter)
                      ? { background: '#c2410c', borderColor: '#c2410c', color: '#fff' }
                      : undefined
                  }
                  aria-pressed={mapToolMode === 'wildfire-radius'}
                  title="Wildfire-only Radius Clause: click the map to set a center point and aggregate burning-fire TIV within R miles by client"
                  onClick={() => {
                    if (mapToolMode === 'wildfire-radius') {
                      setMapToolMode('default');
                    } else {
                      setWildfireEnabled(true);
                      setMapToolMode('wildfire-radius');
                    }
                  }}
                >
                  WF Radius ({wfRadiusMiles}mi)
                </button>
              )}
              <button
                type="button"
                className="ee-chip"
                data-testid="ee-draw-shape-btn"
                style={
                  mapToolMode === 'draw-shape' || Boolean(drawnPolygon)
                    ? { background: '#6d28d9', borderColor: '#6d28d9', color: '#fff' }
                    : undefined
                }
                aria-pressed={mapToolMode === 'draw-shape'}
                title="Draw a custom footprint (e.g. tornado path) on the map, latch TIV to the top peril filter, and push deterministically through book structures"
                onClick={() => {
                  if (mapToolMode === 'draw-shape') {
                    setMapToolMode('default');
                  } else {
                    setDrawnPolygon(null);
                    setDrawVertices([]);
                    setMapToolMode('draw-shape');
                  }
                }}
              >
                {mapToolMode === 'draw-shape' ? 'Drawing Shape…' : drawnPolygon ? 'Custom Shape ✓' : 'Draw Shape'}
              </button>
              <button
                type="button"
                className="ee-chip"
                style={
                  floodEnabled
                    ? { background: '#1d4ed8', borderColor: '#1d4ed8', color: '#fff' }
                    : undefined
                }
                aria-pressed={floodEnabled}
                onClick={() => setFloodEnabled((v) => !v)}
              >
                Flood (live)
              </button>
              {floodEnabled && (
                <>
                  <select
                    className="ee-select"
                    value={floodMinSeverity}
                    onChange={(e) => setFloodMinSeverity(e.target.value as 'Minor' | 'Moderate' | 'Severe')}
                    aria-label="Flood severity filter"
                    style={{ fontSize: 11, padding: '2px 5px' }}
                  >
                    <option value="Minor">Minor+</option>
                    <option value="Moderate">Moderate+</option>
                    <option value="Severe">Severe+</option>
                  </select>
                  <button
                    type="button"
                    className="ee-chip"
                    aria-pressed={nwmInundationEnabled}
                    onClick={() => setNwmInundationEnabled((v) => !v)}
                    style={
                      nwmInundationEnabled
                        ? { background: '#0369a1', borderColor: '#0369a1', color: '#fff' }
                        : undefined
                    }
                    title="NOAA National Water Model modelled riverine inundation extent"
                  >
                    NWM Inundation
                  </button>
                </>
              )}
            </div>

            {/* Right toolbar controls: Industry segment, Metric, Grain, Fill/3D, YoY, Export */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              {industryActive && (
                <select
                  className="ee-select"
                  value={industrySegment}
                  onChange={(e) => setIndustrySegment(e.target.value as typeof industrySegment)}
                  aria-label="Industry segment"
                  style={{ fontSize: 11.5, padding: '3px 6px' }}
                >
                  <option value="BUNDLED">Bundled</option>
                  <option value="RESIDENTIAL">Residential</option>
                  <option value="COMMERCIAL">Commercial</option>
                  <option value="AUTO">Auto</option>
                </select>
              )}

              <select
                className="ee-select"
                value={metric}
                onChange={(e) => setMetric(e.target.value as ExposureMapMetric)}
                aria-label="Map metric"
                style={{ fontSize: 11.5, padding: '3px 6px' }}
              >
                <option value="TIV">Metric: TIV</option>
                <option value="LOCATION_COUNT">Metric: Locations</option>
                <option value="CONCENTRATION">Metric: Concentration %</option>
                <option value="MARKET_SHARE">Metric: Client Market Share</option>
              </select>

              <select
                className="ee-select"
                value={grainOverride}
                onChange={(e) => setGrainOverride(e.target.value as 'auto' | 'state' | 'county')}
                aria-label="Map granularity"
                style={{ fontSize: 11.5, padding: '3px 6px' }}
              >
                <option value="auto">Grain: Auto</option>
                <option value="state">Grain: State</option>
                <option value="county">Grain: County</option>
              </select>

              <div
                role="group"
                aria-label="Map display"
                style={{ display: 'inline-flex', border: '1px solid var(--ee-ink-300)', borderRadius: 5, overflow: 'hidden' }}
              >
                {(['fill', 'bars'] as const).map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setMapDisplay(m)}
                    style={{
                      fontSize: 11,
                      fontWeight: 600,
                      padding: '3px 8px',
                      border: 'none',
                      cursor: 'pointer',
                      background: mapDisplay === m ? 'var(--ee-brand-700)' : 'var(--ee-ink-0)',
                      color: mapDisplay === m ? '#fff' : 'var(--ee-ink-700)',
                    }}
                  >
                    {m === 'fill' ? 'Fill' : '3D bars'}
                  </button>
                ))}
              </div>

              <button
                type="button"
                className={`ee-btn ${yoyMode ? 'ee-btn-primary' : ''}`}
                disabled={subView !== 'deal' || industryActive || !hasYoyData}
                onClick={() => {
                  setYoyMode((prev) => {
                    const next = !prev;
                    if (next) {
                      setComparePanelOpen(false);
                      setDiffUnit('PCT');
                    }
                    return next;
                  });
                }}
                style={{ padding: '3px 8px', fontSize: 11 }}
                data-testid="ee-yoy-btn"
                title={
                  subView !== 'deal' || industryActive
                    ? 'Switch to Deal Exposure view to inspect Year-over-Year changes'
                    : !detail?.priorProgrammeId
                      ? 'No prior-year programme linked to this deal'
                      : !hasYoyData
                        ? `Linked to ${detail.priorUniqueCode || detail.priorProgrammeId}, but prior year has no uploaded exposure`
                        : `Toggle Year-over-Year spatial exposure map vs ${detail.priorTreatyYear ?? ''} ${detail.priorUniqueCode || detail.priorProgrammeId}`.trim()
                }
              >
                YoY
              </button>

              <button
                type="button"
                className="ee-btn"
                onClick={handleExportCsv}
                style={{ padding: '3px 8px', fontSize: 11 }}
              >
                Export CSV
              </button>
              {subView === 'deal' && !industryActive && Boolean(selectedProgId) && (
                <button
                  type="button"
                  className={`ee-btn ${comparePanelOpen ? 'ee-btn-primary' : ''}`}
                  onClick={() => {
                    setComparePanelOpen((prev) => {
                      const next = !prev;
                      if (next) {
                        setYoyMode(false);
                        setDiffUnit('USD_M');
                      }
                      return next;
                    });
                  }}
                  style={{ padding: '3px 8px', fontSize: 11 }}
                  title="Map county- and state-level Net Exposed Limit (EXPLIM_NET) differences between RMS EDM and AIR CEDE"
                  data-testid="ee-compare-edm-cede-btn"
                >
                  Compare EDM vs CEDE
                  {(compareSourcesQ.data?.availableSources?.length ?? 0) >= 2
                    ? ` (${compareSourcesQ.data!.availableSources.length})`
                    : ''}
                </button>
              )}
            </div>
          </div>

          {/* Structuring Studio Loss-to-Exposure Breadcrumb Bar (Deal View) */}
          {subView === 'deal' &&
            !industryActive &&
            Boolean(selectedProgId) &&
            ((structuringBreadcrumbsQ.data?.sources?.length ?? 0) > 0 ||
              (structuringBreadcrumbsQ.data?.displayedExposureDbs?.length ?? 0) > 0 ||
              Boolean(detail?.edmDatabaseName)) && (
            <div
              data-testid="ee-structuring-breadcrumbs"
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                flexWrap: 'wrap',
                padding: '5px 12px',
                background: 'var(--ee-ink-50)',
                borderBottom: '1px solid var(--ee-ink-200)',
                fontSize: 11,
                color: 'var(--ee-ink-700)',
              }}
            >
              <strong style={{ color: 'var(--ee-ink-900)', textTransform: 'uppercase', letterSpacing: '0.03em' }}>
                Loss → Exposure Lineage:
              </strong>
              {(structuringBreadcrumbsQ.data?.sources ?? []).map((src) => (
                <span
                  key={src.nodeId}
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 4,
                    padding: '2px 7px',
                    borderRadius: 999,
                    border: `1px solid ${
                      src.status === 'linked'
                        ? 'var(--ee-brand-400)'
                        : src.status === 'clf_results_only'
                          ? 'var(--ee-warn-500)'
                          : '#d97706'
                    }`,
                    background:
                      src.status === 'linked'
                        ? 'var(--ee-brand-50)'
                        : src.status === 'clf_results_only'
                          ? 'var(--ee-warn-100)'
                          : '#fffbeb',
                  }}
                  title={`Structuring node ${src.nodeName} (${src.simSetId || 'no sim set'})`}
                >
                  <strong>{src.perils.length ? src.perils.join('/') : 'ALL'}</strong>
                  <span>→</span>
                  {src.status === 'linked' ? (
                    <span>
                      {src.edmName}
                      {src.portfolioId && src.portfolioId !== src.edmName ? ` · ${src.portfolioId}` : ''}
                      {src.vendor ? ` (${src.vendor})` : ''}
                    </span>
                  ) : src.status === 'clf_results_only' ? (
                    <span style={{ color: '#92400e', fontWeight: 600 }}>
                      {src.edmName} · CLF Results-Only (No Location Exposure)
                    </span>
                  ) : (
                    <span style={{ color: '#92400e' }}>
                      {src.edmName || src.simSetId || src.nodeName} (Not linked to an EDM/CEDE — save a ticked run in Structuring Studio)
                    </span>
                  )}
                </span>
              ))}
              {(() => {
                const linkedCount = structuringBreadcrumbsQ.data?.linkedCount ?? 0;
                const displayed = structuringBreadcrumbsQ.data?.displayedExposureDbs ?? [];
                if (linkedCount > 0) return null;
                if (displayed.length > 0) {
                  return displayed.map((db) => (
                    <span
                      key={`${db.edmName}:${db.portfolioId}`}
                      data-testid="ee-displayed-db-pill"
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 4,
                        padding: '2px 7px',
                        borderRadius: 999,
                        border: '1px solid var(--ee-brand-400)',
                        background: 'var(--ee-brand-50)',
                        color: 'var(--ee-ink-900)',
                      }}
                    >
                      <strong>Map DB:</strong>
                      <span>
                        {db.edmName}
                        {db.portfolioId && db.portfolioId !== db.edmName ? ` · ${db.portfolioId}` : ''}
                        {db.vendor ? ` (${db.vendor})` : ''}
                      </span>
                    </span>
                  ));
                }
                if (detail?.edmDatabaseName) {
                  return (
                    <span
                      data-testid="ee-displayed-db-pill"
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 4,
                        padding: '2px 7px',
                        borderRadius: 999,
                        border: '1px solid var(--ee-brand-400)',
                        background: 'var(--ee-brand-50)',
                        color: 'var(--ee-ink-900)',
                      }}
                    >
                      <strong>Map DB:</strong>
                      <span>{detail.edmDatabaseName}</span>
                    </span>
                  );
                }
                return null;
              })()}
            </div>
          )}

          {/* Compact Map-Driven Diff Control Strip (YoY Mode OR Compare EDM vs CEDE Mode) */}
          {subView === 'deal' && !industryActive && Boolean(selectedProgId) && yoyMode && detail && hasYoyData && (
            <div
              data-testid="ee-yoy-map-banner"
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 10,
                flexWrap: 'wrap',
                padding: '6px 12px',
                background: 'var(--ee-brand-50)',
                borderBottom: '1px solid var(--ee-brand-300)',
                fontSize: 11.5,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <strong style={{ color: 'var(--ee-ink-900)' }}>
                  YoY Spatial Diff ({activePerils.length ? activePerils.join('/') : 'ALL'}):
                </strong>
                <span>
                  <strong>
                    {detail.priorTreatyYear ?? detail.treatyYear - 1} (
                    {detail.priorUniqueCode || detail.priorProgrammeId || 'Prior'}):
                  </strong>{' '}
                  {detail.priorTivM != null
                    ? detail.priorTivM >= 1000
                      ? fmtMoneyB(detail.priorTivM / 1000, 2)
                      : fmtMoneyM(detail.priorTivM, 1)
                    : '—'}
                </span>
                <span style={{ color: 'var(--ee-ink-400)' }}>→</span>
                <span>
                  <strong>{detail.treatyYear} Current:</strong>{' '}
                  {detail.totalTivM >= 1000
                    ? fmtMoneyB(detail.totalTivM / 1000, 2)
                    : fmtMoneyM(detail.totalTivM, 1)}
                </span>
                {detail.priorTivM != null && (
                  <span
                    style={{
                      fontWeight: 700,
                      color:
                        detail.totalTivM - detail.priorTivM > 0.05
                          ? '#1d4ed8'
                          : detail.totalTivM - detail.priorTivM < -0.05
                            ? '#b91c1c'
                            : '#15803d',
                    }}
                  >
                    Δ {detail.totalTivM - detail.priorTivM >= 0 ? '+' : '-'}
                    {Math.abs(detail.totalTivM - detail.priorTivM) >= 1000
                      ? fmtMoneyB(Math.abs(detail.totalTivM - detail.priorTivM) / 1000, 2)
                      : fmtMoneyM(Math.abs(detail.totalTivM - detail.priorTivM), 1)}
                    {detail.yoyTivChangePct != null
                      ? ` (${detail.yoyTivChangePct >= 0 ? '+' : ''}${fmtPct(detail.yoyTivChangePct, 1)})`
                      : ''}
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <div
                  role="group"
                  aria-label="YoY map diff basis"
                  style={{
                    display: 'inline-flex',
                    border: '1px solid var(--ee-ink-300)',
                    borderRadius: 5,
                    overflow: 'hidden',
                  }}
                >
                  {(['PCT', 'USD_M'] as const).map((u) => (
                    <button
                      key={u}
                      type="button"
                      onClick={() => setDiffUnit(u)}
                      style={{
                        fontSize: 11,
                        fontWeight: 600,
                        padding: '2px 8px',
                        border: 'none',
                        cursor: 'pointer',
                        background: diffUnit === u ? 'var(--ee-brand-700)' : 'var(--ee-ink-0)',
                        color: diffUnit === u ? '#fff' : 'var(--ee-ink-700)',
                      }}
                    >
                      {u === 'PCT' ? 'Δ %' : `Δ ${unitM}`}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  className="ee-btn"
                  style={{ padding: '2px 7px', fontSize: 11 }}
                  onClick={() => setYoyMode(false)}
                >
                  Exit YoY ✕
                </button>
              </div>
            </div>
          )}

          {subView === 'deal' && !industryActive && Boolean(selectedProgId) && comparePanelOpen && (
            <div
              data-testid="ee-compare-edm-cede-panel"
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 10,
                flexWrap: 'wrap',
                padding: '6px 12px',
                background: 'var(--ee-brand-50)',
                borderBottom: '1px solid var(--ee-brand-300)',
                fontSize: 11.5,
              }}
            >
              {!compareSourcesQ.data?.comparable ? (
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%', gap: 8 }}>
                  <span style={{ color: 'var(--ee-ink-700)' }}>
                    <strong>Compare EDM vs. CEDE:</strong>{' '}
                    {compareSourcesQ.isLoading
                      ? 'Loading stored exposure databases…'
                      : `This programme currently has ${compareSourcesQ.data?.availableSources?.length ?? 0} stored exposure database(s)${
                          compareSourcesQ.data?.availableSources?.length
                            ? ` (${compareSourcesQ.data.availableSources.map((s) => s.edmName).join(', ')})`
                            : ''
                        }. Ingest both an RMS EDM and an AIR CEDE to map spatial differences.`}
                  </span>
                  <button
                    type="button"
                    className="ee-btn"
                    style={{ padding: '2px 7px', fontSize: 11 }}
                    onClick={() => setComparePanelOpen(false)}
                  >
                    ✕
                  </button>
                </div>
              ) : (
                <>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <strong style={{ color: 'var(--ee-ink-900)' }}>
                      Map Diff ({comparePerilParam}):
                    </strong>
                    <select
                      className="ee-select"
                      style={{ fontSize: 11, padding: '2px 6px' }}
                      value={compareLeftEdm || compareSourcesQ.data.leftEdm || ''}
                      onChange={(e) => setCompareLeftEdm(e.target.value)}
                      aria-label="Left exposure database"
                    >
                      {compareSourcesQ.data.availableSources.map((s) => (
                        <option key={s.edmName} value={s.edmName}>
                          {s.edmName} ({s.sourceType === 'air_cede' ? 'AIR CEDE' : 'RMS EDM'})
                        </option>
                      ))}
                    </select>
                    <span style={{ fontSize: 11, color: 'var(--ee-ink-700)' }}>
                      <strong>
                        {compareSourcesQ.data.leftTotalTivM >= 1000
                          ? fmtMoneyB(compareSourcesQ.data.leftTotalTivM / 1000, 2)
                          : fmtMoneyM(compareSourcesQ.data.leftTotalTivM, 1)}
                      </strong>
                    </span>
                    <button
                      type="button"
                      className="ee-btn"
                      style={{ padding: '1px 6px', fontSize: 11 }}
                      title="Swap Left and Right databases"
                      onClick={() => {
                        const curL = compareLeftEdm || compareSourcesQ.data?.leftEdm || '';
                        const curR = compareRightEdm || compareSourcesQ.data?.rightEdm || '';
                        setCompareLeftEdm(curR);
                        setCompareRightEdm(curL);
                      }}
                    >
                      ⇄
                    </button>
                    <select
                      className="ee-select"
                      style={{ fontSize: 11, padding: '2px 6px' }}
                      value={compareRightEdm || compareSourcesQ.data.rightEdm || ''}
                      onChange={(e) => setCompareRightEdm(e.target.value)}
                      aria-label="Right exposure database"
                    >
                      {compareSourcesQ.data.availableSources.map((s) => (
                        <option key={s.edmName} value={s.edmName}>
                          {s.edmName} ({s.sourceType === 'air_cede' ? 'AIR CEDE' : 'RMS EDM'})
                        </option>
                      ))}
                    </select>
                    <span style={{ fontSize: 11, color: 'var(--ee-ink-700)' }}>
                      <strong>
                        {compareSourcesQ.data.rightTotalTivM >= 1000
                          ? fmtMoneyB(compareSourcesQ.data.rightTotalTivM / 1000, 2)
                          : fmtMoneyM(compareSourcesQ.data.rightTotalTivM, 1)}
                      </strong>
                    </span>
                    <span
                      style={{
                        fontWeight: 700,
                        color:
                          compareSourcesQ.data.deltaTivM > 0.05
                            ? '#1d4ed8'
                            : compareSourcesQ.data.deltaTivM < -0.05
                              ? '#b91c1c'
                              : '#15803d',
                      }}
                    >
                      Δ {compareSourcesQ.data.deltaTivM >= 0 ? '+' : '-'}
                      {Math.abs(compareSourcesQ.data.deltaTivM) >= 1000
                        ? fmtMoneyB(Math.abs(compareSourcesQ.data.deltaTivM) / 1000, 2)
                        : fmtMoneyM(Math.abs(compareSourcesQ.data.deltaTivM), 1)}{' '}
                      ({compareSourcesQ.data.deltaPct >= 0 ? '+' : ''}
                      {fmtPct(compareSourcesQ.data.deltaPct, 2)})
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <div
                      role="group"
                      aria-label="Source diff basis"
                      style={{
                        display: 'inline-flex',
                        border: '1px solid var(--ee-ink-300)',
                        borderRadius: 5,
                        overflow: 'hidden',
                      }}
                    >
                      {(['USD_M', 'PCT'] as const).map((u) => (
                        <button
                          key={u}
                          type="button"
                          onClick={() => setDiffUnit(u)}
                          style={{
                            fontSize: 11,
                            fontWeight: 600,
                            padding: '2px 8px',
                            border: 'none',
                            cursor: 'pointer',
                            background: diffUnit === u ? 'var(--ee-brand-700)' : 'var(--ee-ink-0)',
                            color: diffUnit === u ? '#fff' : 'var(--ee-ink-700)',
                          }}
                        >
                          {u === 'USD_M' ? `Δ ${unitM}` : 'Δ %'}
                        </button>
                      ))}
                    </div>
                    <button
                      type="button"
                      className="ee-btn"
                      style={{ padding: '2px 7px', fontSize: 11 }}
                      onClick={() => setComparePanelOpen(false)}
                    >
                      Exit Diff ✕
                    </button>
                  </div>
                </>
              )}
            </div>
          )}

          {/* MAP STAGE (dominant PerilVista map canvas with floating Live Storm & Hurricane Impact panels) */}
          <div className="ee-map-stage">
            {/* Compact top bar only for Wildfire / Flood overlays (Hurricanes use the floating PerilVista HurricaneImpactPanel) */}
            {subView === 'portfolio' && !industryActive && !selectedStorm && ((wildfireEnabled && wildfireQ.data) || (floodEnabled && floodQ.data)) && (
              <div className="ee-impact-bar" data-testid="ee-portfolio-overlay-bar">
                <div style={{ fontSize: 12 }}>
                  <strong>
                    {wildfireEnabled && wildfireQ.data
                      ? `Wildfire Footprint (${wildfireQ.data.counts.perimeters} active perimeters)`
                      : `Flood Alert Footprint (${floodQ.data?.counts.alerts ?? 0} ${floodMinSeverity}+ alerts)`}
                  </strong>{' '}
                  · Portfolio Scope: <strong>{portfolioQ.data?.programmeCount ?? '—'} programmes</strong>
                  {stressResult && (
                    <>
                      {' '}· Net Book Loss:{' '}
                      <strong style={{ color: '#5eead4' }}>{stressMoney.fmtMoneyM(stressResult.summary.netBookLossM, 1)}</strong> (
                      {stressResult.summary.programmesImpacted} impacted)
                    </>
                  )}
                </div>
                <button
                  type="button"
                  className="ee-btn ee-btn-amber"
                  onClick={handleStressTestFromOverlay}
                  disabled={stressMut.isPending}
                  data-testid="ee-portfolio-overlay-stress-btn"
                >
                  {stressMut.isPending ? 'Running Book Stress Test…' : 'Stress Test Full Book →'}
                </button>
              </div>
            )}

            {activeOverlayImpact && activeOverlayImpact.kind !== 'HURRICANE' && (
              <div className="ee-impact-bar" data-testid="ee-overlay-impact-bar">
                <div style={{ fontSize: 12 }}>
                  <strong>{activeOverlayImpact.title}</strong> ·{' '}
                  {activeOverlayImpact.hasOverlap ? (
                    <>
                      Estimated Exposed TIV:{' '}
                      <strong style={{ color: '#5eead4' }}>{fmtMoneyM(activeOverlayImpact.exposedTivM, 0)}</strong> (
                      {Math.round(activeOverlayImpact.exposedFraction * 100)}% of {detail?.cedentName})
                    </>
                  ) : (
                    <>
                      No geographic overlap with {detail?.cedentName} · Exposed TIV:{' '}
                      <strong style={{ color: '#cbd5e1' }}>{fmtMoneyM(0, 1)}</strong> (0%)
                    </>
                  )}
                </div>
                <button
                  type="button"
                  className="ee-btn ee-btn-amber"
                  onClick={handlePushOverlayThroughLayers}
                  disabled={!activeOverlayImpact.hasOverlap || pushMut.isPending}
                  title={
                    activeOverlayImpact.hasOverlap
                      ? 'Push exposed TIV through programme layers deterministically'
                      : 'Overlay footprint does not intersect this programme’s geographies'
                  }
                >
                  {pushMut.isPending
                    ? 'Evaluating…'
                    : activeOverlayImpact.hasOverlap
                      ? 'Push Exposed TIV Through Layers →'
                      : 'No Geographic Overlap'}
                </button>
              </div>
            )}

            {/* Floating top-left Live Storm & Recon panel (PerilVista LiveStormPanel) */}
            <LiveStormPanel
              open={liveStormOpen}
              collapsed={liveStormCollapsed}
              onCollapsed={setLiveStormCollapsed}
              onClose={() => {
                setLiveStormOpen(false);
                setLiveStormCollapsed(false);
                setReconEnabled(false);
                if (!hurrEnabled) {
                  setSelectedStormId(null);
                  setGeneratedStorm(null);
                  setFocusedCounty(null);
                }
              }}
              listData={liveStormsQ.data}
              listLoading={liveStormsQ.isFetching}
              activeStormId={selectedStorm?.stormId ?? null}
              activeStorm={selectedStorm}
              onPickStorm={(sid) => {
                setGeneratedStorm(null);
                setSelectedStormId(sid);
                setFocusedCounty(null);
                setImpactDocked(false);
              }}
              reconEnabled={reconEnabled}
              onToggleRecon={() => setReconEnabled((v) => !v)}
              reconData={reconQ.data}
              onRunCountyImpact={() => {
                setImpactDocked(true);
                setRightOpen(true);
              }}
              onGenerateCustomStorm={(params) => generateWindFieldMut.mutate(params)}
              generatingCustom={generateWindFieldMut.isPending}
              weatherControls={{
                showGtwo,
                onToggleGtwo: () => setShowGtwo((v) => !v),
                gtwoCount: gtwoQ.data?.count,
                showNhcGis,
                onToggleNhcGis: () => setShowNhcGis((v) => !v),
                showModelTracks,
                onToggleModelTracks: () => setShowModelTracks((v) => !v),
                modelTrackCount: modelTracksQ.data?.trackCount,
                showStrikeProb,
                onToggleStrikeProb: () => setShowStrikeProb((v) => !v),
                showObsStations,
                onToggleObsStations: () => setShowObsStations((v) => !v),
                obsCount: (buoysQ.data?.buoys?.length ?? 0) + (landStationsQ.data?.stations?.length ?? 0),
                showSst,
                onToggleSst: () => setShowSst((v) => !v),
                showSatellite,
                onToggleSatellite: () => setShowSatellite((v) => !v),
                showRadar,
                onToggleRadar: () => setShowRadar((v) => !v),
                showLightning,
                onToggleLightning: () => setShowLightning((v) => !v),
                imageryStatus,
                windMode,
                onWindMode: setWindMode,
                showWindParticles,
                onToggleWindParticles: () => setShowWindParticles((v) => !v),
                watchesWarnCount: liveBundleQ.data?.watchesWarnings?.length ?? 0,
                watchesWarnTivM: wwExposureQ.data ? wwExposureQ.data.totalTivM : null,
              }}
            />

            {/* Floating bottom-left Hurricane Impact panel (PerilVista HurricaneImpactPanel) */}
            {selectedStorm && !industryActive && !impactDocked && (
              <HurricaneImpactPanel
                floating
                data={impactData}
                rows={pricedCounties}
                totals={impactTotals}
                damageModel={damageModel}
                onDamageModel={setDamageModel}
                assumptions={sshws}
                onAssumptions={setSshws}
                onCountyExposure={(geoid, fraction) =>
                  setCountyExposure((prev) => {
                    const next = { ...prev };
                    if (fraction == null) delete next[geoid];
                    else next[geoid] = fraction;
                    return next;
                  })
                }
                onAction={
                  impactScope === 'deal'
                    ? handlePushOverlayThroughLayers
                    : () => {
                        setDrawerOpen(true);
                        setDrawerTab('stress');
                        handleStressTestFromOverlay();
                      }
                }
                actionLabel={
                  impactScope === 'deal'
                    ? impactTotals.mean > 0
                      ? 'Push county loss through layers →'
                      : 'No Geographic Overlap'
                    : 'Stress test full book →'
                }
                actionPending={impactScope === 'deal' ? pushMut.isPending : stressMut.isPending}
                onExport={handleExportImpactCsv}
                onDockToDetail={() => {
                  setImpactDocked(true);
                  setRightOpen(true);
                }}
                onClose={() => {
                  setSelectedStormId(null);
                  setGeneratedStorm(null);
                  setImpactDocked(false);
                  setFocusedCounty(null);
                }}
                selectedCountyGeoid={focusedCounty?.geoid ?? null}
                onSelectCounty={(c) =>
                  setFocusedCounty(c ? { geoid: c.geoid, name: c.name, state: c.state, lat: c.lat, lon: c.lon } : null)
                }
                onOpenProgramme={(pid) => {
                  onSelectProgramme(pid);
                  setSubView('deal');
                  setDrawerTab('layers');
                }}
                isLoading={hurricaneImpactQ.isFetching}
                error={hurricaneImpactQ.isError ? String((hurricaneImpactQ.error as Error)?.message ?? 'error') : null}
              />
            )}

            {subView === 'deal' && noUploadedExposure && !industryActive && (
              <div className="ee-card" data-testid="exposure-empty-state" style={{ margin: '8px 12px 0' }}>
                No exposure uploaded for this programme
              </div>
            )}

            {/* Floating Drawn Shape & Deterministic Stress Panel */}
            {(mapToolMode === 'draw-shape' || Boolean(effectiveDrawnPolygon)) && (
              <div
                data-testid="ee-drawn-shape-panel"
                style={{
                  position: 'absolute',
                  top: 12,
                  right: 12,
                  zIndex: 25,
                  width: 340,
                  maxHeight: '72%',
                  overflowY: 'auto',
                  background: 'rgba(15, 23, 42, 0.94)',
                  color: '#f8fafc',
                  border: '1px solid #6d28d9',
                  borderRadius: 10,
                  padding: '10px 12px',
                  boxShadow: '0 8px 24px rgba(15,23,42,0.35)',
                  fontSize: 12,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <strong style={{ color: '#c4b5fd' }}>Custom Shape Footprint</strong>
                  <div style={{ display: 'flex', gap: 4 }}>
                    <input
                      ref={shapeFileInputRef}
                      type="file"
                      accept=".geojson,.json"
                      style={{ display: 'none' }}
                      onChange={(e) => {
                        void handleLoadShapeGeoJson(e.target.files?.[0] ?? null);
                        e.target.value = '';
                      }}
                    />
                    {drawVertices.length > 0 && !drawnPolygon && (
                      <button
                        type="button"
                        className="ee-chip"
                        style={{ fontSize: 10, padding: '1px 6px' }}
                        onClick={() => setDrawVertices((prev) => prev.slice(0, -1))}
                      >
                        Undo Pt
                      </button>
                    )}
                    <button
                      type="button"
                      className="ee-chip"
                      style={{ fontSize: 10, padding: '1px 6px' }}
                      onClick={() => shapeFileInputRef.current?.click()}
                    >
                      Load GeoJSON
                    </button>
                    <button
                      type="button"
                      className="ee-chip"
                      style={{ fontSize: 10, padding: '1px 6px' }}
                      onClick={() => {
                        setDrawVertices([]);
                        setDrawnPolygon(null);
                        setMapToolMode('default');
                      }}
                    >
                      Clear
                    </button>
                  </div>
                </div>

                {!effectiveDrawnPolygon ? (
                  <div style={{ color: '#cbd5e1', fontSize: 11 }}>
                    Click at least 3 points on the map to form a closed shape ({drawVertices.length}/3 pts), or load a GeoJSON file.
                  </div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <div style={{ fontSize: 11, color: '#cbd5e1' }}>
                      TIV Peril (from top filter):{' '}
                      <strong style={{ color: '#e2e8f0' }}>{latchedShapeTivPeril ?? 'ALL (max across perils)'}</strong>
                      {mapToolMode === 'draw-shape' && (
                        <span style={{ color: '#94a3b8' }}> · {drawVertices.length} pts (auto-closed)</span>
                      )}
                    </div>
                    {drawnShapeTivQ.isFetching ? (
                      <div style={{ color: '#94a3b8' }}>Computing in-shape TIV…</div>
                    ) : drawnShapeTivQ.isError ? (
                      <div style={{ color: '#fca5a5', fontSize: 11 }}>
                        {drawnShapeTivQ.error instanceof Error
                          ? drawnShapeTivQ.error.message
                          : 'Could not compute in-shape TIV.'}
                      </div>
                    ) : drawnShapeTivQ.data ? (
                      <div
                        style={{
                          display: 'grid',
                          gridTemplateColumns: '1fr 1fr',
                          gap: 6,
                          padding: '6px 8px',
                          background: 'rgba(30,41,59,0.8)',
                          borderRadius: 6,
                        }}
                      >
                        <div>
                          <div style={{ fontSize: 10, color: '#94a3b8' }}>In-Shape TIV</div>
                          <strong style={{ color: '#5eead4', fontSize: 14 }}>
                            {moneyIn(drawnShapeTivQ.data.currency).fmtMoneyM(drawnShapeTivQ.data.totalTivM, 1)}
                          </strong>
                        </div>
                        <div>
                          <div style={{ fontSize: 10, color: '#94a3b8' }}>Programmes / States</div>
                          <strong>
                            {drawnShapeTivQ.data.programmesImpacted ?? 0} ·{' '}
                            {(drawnShapeTivQ.data.statesTouched ?? []).slice(0, 4).join(', ') || '—'}
                          </strong>
                        </div>
                      </div>
                    ) : null}

                    {drawnShapeTivQ.data && ((drawnShapeTivQ.data.byProgramme ?? []).length > 0 || (drawnShapeTivQ.data.byClient ?? []).length > 0) && (
                      <div style={{ maxHeight: 110, overflowY: 'auto', fontSize: 11 }} data-testid="ee-drawn-shape-programmes">
                        {((drawnShapeTivQ.data.byProgramme ?? []).length > 0
                          ? (drawnShapeTivQ.data.byProgramme ?? []).map((row) => ({
                              key: row.programmeId,
                              programmeId: row.programmeId,
                              label: row.cedentName,
                              tivM: row.tivM,
                            }))
                          : (drawnShapeTivQ.data.byClient ?? []).map((cl) => ({
                              key: cl.programmeId ?? cl.cedentName,
                              programmeId: cl.programmeId ?? (cl.programmeIds?.length === 1 ? cl.programmeIds[0] : undefined),
                              label: cl.cedentName,
                              tivM: cl.tivM,
                            }))
                        )
                          .slice(0, 8)
                          .map((row) => (
                          <div key={row.key} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 0', borderBottom: '1px solid rgba(148,163,184,0.15)' }}>
                            {row.programmeId ? (
                              <button
                                type="button"
                                data-testid={`ee-drawn-shape-programme-${row.programmeId}`}
                                onClick={() => {
                                  onSelectProgramme(row.programmeId!);
                                  setSubView('deal');
                                  setDrawerTab('layers');
                                }}
                                style={{
                                  overflow: 'hidden',
                                  textOverflow: 'ellipsis',
                                  whiteSpace: 'nowrap',
                                  maxWidth: 210,
                                  background: 'none',
                                  border: 'none',
                                  padding: 0,
                                  color: '#c4b5fd',
                                  cursor: 'pointer',
                                  textAlign: 'left',
                                  textDecoration: 'underline',
                                  fontSize: 11,
                                }}
                              >
                                {row.label}
                              </button>
                            ) : (
                              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 210 }}>{row.label}</span>
                            )}
                            <strong style={{ color: '#5eead4' }}>{fmtMoneyM(row.tivM, 1)}</strong>
                          </div>
                        ))}
                      </div>
                    )}

                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 90px', gap: 6 }}>
                      <label style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10, color: '#cbd5e1' }}>
                        Simulation Set Region-Peril
                        <select
                          className="ee-select"
                          value={shapeRegionPerilOverride}
                          onChange={(e) => {
                            const rp = e.target.value;
                            setShapeRegionPerilOverride(rp);
                            const p = rp ? rp.split('-').pop() || latchedShapeTivPeril || 'CS' : (latchedShapeTivPeril || 'CS');
                            setShapeEventPeril(p);
                            setShapeDamagePct(p === 'CS' || p === 'SCS' ? 20 : p === 'WF' ? 35 : p === 'EQ' ? 15 : p === 'WS' ? 10 : 12);
                          }}
                          style={{ fontSize: 11 }}
                        >
                          <option value="">Auto ({latchedShapeTivPeril ?? 'peril'} + states)</option>
                          {simRegionPerilOptions.map((rp) => (
                            <option key={rp} value={rp}>{rp}</option>
                          ))}
                        </select>
                      </label>
                      <label style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10, color: '#cbd5e1' }}>
                        Damage (%)
                        <input
                          type="number"
                          min={0}
                          max={100}
                          step={1}
                          value={shapeDamagePct}
                          onChange={(e) => setShapeDamagePct(Math.max(0, Math.min(100, Number(e.target.value) || 0)))}
                          className="ee-select"
                          style={{ fontSize: 11 }}
                        />
                      </label>
                    </div>

                    <button
                      type="button"
                      className="ee-btn ee-btn-amber"
                      disabled={stressMut.isPending}
                      onClick={() => {
                        setDrawnPolygon(effectiveDrawnPolygon);
                        setMapToolMode('default');
                        const rpTrim = shapeRegionPerilOverride.trim();
                        const resolvedPeril = rpTrim
                          ? (rpTrim.split('-').pop() || latchedShapeTivPeril || shapeEventPeril || 'CS')
                          : (latchedShapeTivPeril || shapeEventPeril || 'CS');
                        stressMut.mutate(
                          {
                            eventKind: 'SHAPE',
                            eventName: `Drawn ${rpTrim || resolvedPeril} Shape (${shapeDamagePct}% DR)`,
                            shapeGeometry: effectiveDrawnPolygon,
                            shapePerilTiv: latchedShapeTivPeril,
                            eventPeril: resolvedPeril,
                            eventRegionPerils: rpTrim ? [rpTrim] : undefined,
                            damageRatio: shapeDamagePct / 100,
                          },
                          {
                            onSuccess: () => {
                              setDrawerTab('stress');
                              setDrawerOpen(true);
                            },
                          },
                        );
                      }}
                    >
                      {stressMut.isPending ? 'Running Through Structures…' : 'Run Shape Through Book Structures →'}
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* Floating Wildfire-Only Radius Clause Panel */}
            {(wildfireEnabled || activePerils.includes('WF')) &&
              (mapToolMode === 'wildfire-radius' || Boolean(wfRadiusCenter)) && (
                <div
                  data-testid="ee-wf-radius-panel"
                  style={{
                    position: 'absolute',
                    top: mapToolMode === 'draw-shape' || Boolean(drawnPolygon) ? 310 : 12,
                    right: 12,
                    zIndex: 24,
                    width: 350,
                    maxHeight: '68%',
                    overflowY: 'auto',
                    background: 'rgba(15, 23, 42, 0.94)',
                    color: '#f8fafc',
                    border: '1px solid #ea580c',
                    borderRadius: 10,
                    padding: '10px 12px',
                    boxShadow: '0 8px 24px rgba(15,23,42,0.35)',
                    fontSize: 12,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <strong style={{ color: '#fdba74' }}>Wildfire Radius Clause (WF Only)</strong>
                    <div style={{ display: 'flex', gap: 4 }}>
                      <button
                        type="button"
                        className="ee-chip"
                        style={{ fontSize: 10, padding: '1px 6px' }}
                        onClick={() => setMapToolMode('wildfire-radius')}
                      >
                        {mapToolMode === 'wildfire-radius' ? 'Click Map…' : 'Move Center'}
                      </button>
                      <button
                        type="button"
                        className="ee-chip"
                        style={{ fontSize: 10, padding: '1px 6px' }}
                        onClick={() => {
                          setWfRadiusCenter(null);
                          if (mapToolMode === 'wildfire-radius') setMapToolMode('default');
                        }}
                      >
                        Clear
                      </button>
                    </div>
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 8, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 11, color: '#cbd5e1' }}>Radius (mi):</span>
                    <input
                      type="number"
                      min={1}
                      max={1000}
                      step={5}
                      value={wfRadiusMiles}
                      onChange={(e) => setWfRadiusMiles(Math.max(1, Math.min(1000, Number(e.target.value) || 150)))}
                      className="ee-select"
                      style={{ width: 64, fontSize: 11 }}
                    />
                    {[50, 100, 150, 200, 250].map((r) => (
                      <button
                        key={r}
                        type="button"
                        className={`ee-chip ${wfRadiusMiles === r ? 'active' : ''}`}
                        style={{ fontSize: 10, padding: '1px 5px' }}
                        onClick={() => setWfRadiusMiles(r)}
                      >
                        {r}
                      </button>
                    ))}
                  </div>

                  {!wfRadiusCenter ? (
                    <div style={{ color: '#cbd5e1', fontSize: 11 }}>
                      Click anywhere on the map to place the Radius Clause center point. All active burning wildfires
                      within <strong>{wfRadiusMiles} miles</strong> will be aggregated by client.
                    </div>
                  ) : wfRadiusQ.isFetching ? (
                    <div style={{ color: '#94a3b8' }}>Aggregating wildfire TIV within {wfRadiusMiles} mi…</div>
                  ) : wfRadiusQ.isError ? (
                    <div style={{ color: '#fca5a5', fontSize: 11 }}>
                      {wfRadiusQ.error instanceof Error
                        ? wfRadiusQ.error.message
                        : 'Could not aggregate wildfire radius TIV.'}
                    </div>
                  ) : wfRadiusQ.data ? (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div style={{ fontSize: 10, color: '#94a3b8' }}>
                        Center: {wfRadiusCenter.lat.toFixed(3)}, {wfRadiusCenter.lon.toFixed(3)} ·{' '}
                        <strong>{wfRadiusQ.data.summary.matchedFireCount}</strong> burning fire(s) within {wfRadiusMiles} mi
                      </div>
                      <div
                        style={{
                          display: 'grid',
                          gridTemplateColumns: '1fr 1fr',
                          gap: 6,
                          padding: '6px 8px',
                          background: 'rgba(30,41,59,0.8)',
                          borderRadius: 6,
                        }}
                      >
                        <div>
                          <div style={{ fontSize: 10, color: '#94a3b8' }}>Burning-Fire WF TIV</div>
                          <strong style={{ color: '#fb923c', fontSize: 14 }}>
                            {fmtMoneyM(wfRadiusQ.data.summary.totalBurningFireTivM, 1)}
                          </strong>
                        </div>
                        <div>
                          <div style={{ fontSize: 10, color: '#94a3b8' }}>Total Circle WF TIV</div>
                          <strong style={{ color: '#5eead4', fontSize: 14 }}>
                            {fmtMoneyM(wfRadiusQ.data.summary.totalCircleTivM, 1)}
                          </strong>
                        </div>
                      </div>

                      {(wfRadiusQ.data.byProgramme ?? []).length > 0 || wfRadiusQ.data.byClient.length > 0 ? (
                        <div style={{ maxHeight: 150, overflowY: 'auto', fontSize: 11 }} data-testid="ee-wf-radius-programmes">
                          <div style={{ display: 'grid', gridTemplateColumns: '1fr auto auto', gap: 8, fontSize: 10, color: '#94a3b8', paddingBottom: 3, borderBottom: '1px solid rgba(148,163,184,0.25)' }}>
                            <span>Programme</span>
                            <span>Burning TIV</span>
                            <span>Circle TIV</span>
                          </div>
                          {((wfRadiusQ.data.byProgramme ?? []).length > 0
                            ? (wfRadiusQ.data.byProgramme ?? []).map((p) => ({
                                key: p.programmeId,
                                programmeId: p.programmeId,
                                label: p.cedentName,
                                burningFireTivM: p.burningFireTivM,
                                circleTivM: p.circleTivM,
                                matchedFires: p.matchedFires,
                              }))
                            : wfRadiusQ.data.byClient.map((cl) => ({
                                key: cl.cedentName,
                                programmeId: undefined as string | undefined,
                                label: cl.cedentName,
                                burningFireTivM: cl.burningFireTivM,
                                circleTivM: cl.circleTivM,
                                matchedFires: cl.matchedFires,
                              }))
                          ).map((row) => (
                            <div
                              key={row.key}
                              style={{
                                display: 'grid',
                                gridTemplateColumns: '1fr auto auto',
                                gap: 8,
                                padding: '3px 0',
                                borderBottom: '1px solid rgba(148,163,184,0.12)',
                              }}
                              title={row.matchedFires.length ? `Fires: ${row.matchedFires.join(', ')}` : 'Inside radius circle'}
                            >
                              {row.programmeId ? (
                                <button
                                  type="button"
                                  data-testid={`ee-wf-radius-programme-${row.programmeId}`}
                                  onClick={() => {
                                    onSelectProgramme(row.programmeId!);
                                    setSubView('deal');
                                    setDrawerTab('layers');
                                  }}
                                  style={{
                                    overflow: 'hidden',
                                    textOverflow: 'ellipsis',
                                    whiteSpace: 'nowrap',
                                    background: 'none',
                                    border: 'none',
                                    padding: 0,
                                    color: '#c4b5fd',
                                    cursor: 'pointer',
                                    textAlign: 'left',
                                    textDecoration: 'underline',
                                    fontSize: 11,
                                  }}
                                >
                                  {row.label}
                                </button>
                              ) : (
                                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{row.label}</span>
                              )}
                              <strong style={{ color: '#fb923c' }}>{fmtMoneyM(row.burningFireTivM, 1)}</strong>
                              <span style={{ color: '#cbd5e1' }}>{fmtMoneyM(row.circleTivM, 1)}</span>
                            </div>
                          ))}
                        </div>
                      ) : (
                        <div style={{ fontSize: 11, color: '#94a3b8' }}>No Wildfire client TIV inside this radius.</div>
                      )}

                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 10, color: '#cbd5e1' }}>
                          <input
                            type="checkbox"
                            checked={wfRadiusUseCircleTiv}
                            onChange={(e) => setWfRadiusUseCircleTiv(e.target.checked)}
                          />
                          Use full circle TIV
                        </label>
                        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 10, color: '#cbd5e1' }}>
                          DR %
                          <input
                            type="number"
                            min={1}
                            max={100}
                            value={wfRadiusDamagePct}
                            onChange={(e) => setWfRadiusDamagePct(Math.max(1, Math.min(100, Number(e.target.value) || 35)))}
                            className="ee-select"
                            style={{ width: 52, fontSize: 11 }}
                          />
                        </label>
                      </div>

                      <button
                        type="button"
                        className="ee-btn ee-btn-amber"
                        disabled={stressMut.isPending}
                        onClick={() => {
                          stressMut.mutate(
                            {
                              eventKind: 'WILDFIRE_RADIUS',
                              eventName: `WF Radius Clause (${wfRadiusMiles} mi · ${wfRadiusQ.data?.summary.matchedFireCount ?? 0} fires)`,
                              radiusCenterLat: wfRadiusCenter.lat,
                              radiusCenterLon: wfRadiusCenter.lon,
                              radiusMiles: wfRadiusMiles,
                              radiusUseCircleTiv: wfRadiusUseCircleTiv,
                              radiusPerimeters: wildfireQ.data?.perimeters ?? undefined,
                              eventPeril: 'WF',
                              damageRatio: wfRadiusDamagePct / 100,
                            },
                            {
                              onSuccess: () => {
                                setDrawerTab('stress');
                                setDrawerOpen(true);
                              },
                            },
                          );
                        }}
                      >
                        {stressMut.isPending ? 'Pushing Through Structures…' : 'Push Radius Losses Through Structures →'}
                      </button>
                    </div>
                  ) : null}
                </div>
              )}

            <ExposureMap
              points={mapPoints}
              currency={industryActive ? 'USD' : subView === 'portfolio' ? portfolioQ.data?.currency ?? 'USD' : detail?.currency ?? 'USD'}
              title={mapTitle}
              fillContainer
              hideHeader
              selectedGeoId={selectedGeo?.geographyId}
              onSelectGeo={(pt) => {
                setSelectedGeo(pt);
                setRightOpen(true);
              }}
              metric={metric}
              mapDisplay={mapDisplay}
              yoyMode={Boolean(activeMapDiff)}
              diffConfig={activeMapDiff}
              grainOverride={grainOverride}
              isIndustryMode={industryActive}
              hurricaneStorm={selectedStorm}
              hurricaneTracks={hurricaneTracks}
              activeHurricaneStormId={selectedStorm?.stormId ?? null}
              onSelectHurricaneStorm={(sid) => {
                setGeneratedStorm(null);
                setSelectedStormId(sid);
                setFocusedCounty(null);
                setImpactDocked(false);
              }}
              hazardOverlay={activeHazard ? hazardQ.data ?? null : null}
              wildfireGeoJson={wildfireEnabled ? wildfireQ.data?.perimeters ?? null : null}
              floodGeoJson={floodEnabled ? floodQ.data?.alerts ?? null : null}
              reconOverlay={reconEnabled ? reconQ.data ?? null : null}
              focusedCounty={focusedCounty}
              weatherLayers={{
                showGtwo,
                gtwoData: gtwoQ.data ?? null,
                showModelTracks,
                modelTracksData: modelTracksQ.data ?? null,
                showStrikeProb,
                ensembleRiskData: ensembleRiskQ.data ?? null,
                showSatellite,
                showRadar,
                showLightning,
                onImageryStatus: setImageryStatus,
                showWindHeatmap: Boolean(windMode),
                showWindParticles: showWindParticles && Boolean(windMode) && !windMode?.startsWith('diff-'),
                windMode,
                windCells: resolvedWindGrid.cells,
                windObs: windFieldQ.data?.obsPool ?? windDiffQ.data?.obsPool ?? [],
                particleCells: resolvedWindGrid.cells,
                windStepDeg: resolvedWindGrid.stepDeg,
                windBbox: resolvedWindGrid.bbox,
                showSst,
                sstPoints: sstQ.data?.points ?? liveBundleQ.data?.sst ?? [],
                showObsStations,
                buoys: buoysQ.data?.buoys ?? liveBundleQ.data?.buoys ?? [],
                landStations: landStationsQ.data?.stations ?? liveBundleQ.data?.landStations ?? [],
                showNhcGis,
                liveBundle: liveBundleQ.data ?? null,
                firmsPoints: wildfireEnabled ? wildfireQ.data?.activeFires ?? [] : [],
                firmsShapes: wildfireEnabled ? wildfireQ.data?.heatShapes ?? null : null,
                nwmInundation: floodEnabled && nwmInundationEnabled ? floodQ.data?.inundation ?? null : null,
              }}
              hurricaneImpact={
                impactData
                  ? {
                      geojson: impactData.geojson,
                      counties: pricedCounties.map((c) => ({
                        geoid: c.geoid,
                        name: c.name,
                        state: c.state,
                        lat: c.lat,
                        lon: c.lon,
                        category: c.maxCategory,
                        tivM: c.tivM,
                        lossMeanM: c.loss.mean,
                      })),
                    }
                  : null
              }
              interactionMode={mapToolMode}
              drawnShapeGeoJson={drawnShapeGeoJson}
              wildfireRadiusGeoJson={wildfireRadiusGeoJson}
              onMapDrawVertex={(lon, lat) => {
                setDrawVertices((prev) => [...prev, [Number(lon.toFixed(5)), Number(lat.toFixed(5))]]);
              }}
              onMapDrawFinish={handleCloseDrawnShape}
              onRadiusCenterPick={(lon, lat) => {
                setWfRadiusCenter({ lat: Number(lat.toFixed(5)), lon: Number(lon.toFixed(5)) });
                setMapToolMode('default');
              }}
            />
          </div>

          {/* COLLAPSIBLE BOTTOM WORKBENCH (Layer Calc, Pivot, Client Ledger) */}
          <div
            className={`ee-bottom-drawer ${drawerOpen ? 'open' : 'collapsed'}`}
            style={drawerOpen ? { height: shownDrawerHeight } : undefined}
            data-testid="ee-bottom-drawer"
          >
            {drawerOpen && (
              <DrawerDivider
                testId="ee-drawer-divider"
                label="Resize bottom panel"
                value={shownDrawerHeight}
                min={DRAWER_HEIGHT.min}
                max={Math.max(DRAWER_HEIGHT.min, drawerLimit)}
                onDelta={resizeDrawer}
              />
            )}
            <div className="ee-drawer-header">
              <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                {subView === 'deal' && (
                  <button
                    type="button"
                    className={`ee-btn ${drawerOpen && drawerTab === 'layers' ? 'ee-btn-primary' : ''}`}
                    style={{ fontSize: 11.5, padding: '3px 9px' }}
                    onClick={() => {
                      setDrawerOpen(true);
                      setDrawerTab('layers');
                    }}
                  >
                    Deterministic Layer Calc
                  </button>
                )}
                {subView === 'portfolio' && (
                  <button
                    type="button"
                    className={`ee-btn ${drawerOpen && drawerTab === 'stress' ? 'ee-btn-primary' : ''}`}
                    style={{ fontSize: 11.5, padding: '3px 9px' }}
                    onClick={() => {
                      setDrawerOpen(true);
                      setDrawerTab('stress');
                    }}
                  >
                    Book Stress Test &amp; Backtest
                  </button>
                )}
                <button
                  type="button"
                  className={`ee-btn ${drawerOpen && drawerTab === 'pivot' ? 'ee-btn-primary' : ''}`}
                  style={{ fontSize: 11.5, padding: '3px 9px' }}
                  onClick={() => {
                    setDrawerOpen(true);
                    setDrawerTab('pivot');
                  }}
                >
                  Pivot &amp; Exposure Table ({mapPoints.length})
                </button>
                {subView === 'portfolio' && (
                  <button
                    type="button"
                    className={`ee-btn ${drawerOpen && drawerTab === 'ledger' ? 'ee-btn-primary' : ''}`}
                    style={{ fontSize: 11.5, padding: '3px 9px' }}
                    onClick={() => {
                      setDrawerOpen(true);
                      setDrawerTab('ledger');
                    }}
                  >
                    Client Ledger ({portfolioQ.data?.clients.length ?? 0})
                  </button>
                )}
              </div>

              <button
                type="button"
                className="ee-btn ee-btn-ghost"
                style={{ fontSize: 11 }}
                onClick={() => setDrawerOpen((v) => !v)}
              >
                {drawerOpen ? 'Hide ▾' : 'Show ▴'}
              </button>
            </div>

            {drawerOpen && (
              <div className="ee-drawer-body" data-testid="ee-drawer-body">
                {/* ── TAB 1: SIMPLIFIED DETERMINISTIC EVENT PUSH (FILTER-NODE AWARE) ── */}
                {drawerTab === 'layers' && subView === 'deal' && detail && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }} data-testid="ee-deterministic-panel">
                    {/* Single-row KPI strip */}
                    <div className="ee-kpi-strip">
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Exposed TIV</div>
                        <div className="ee-kpi-box-val">
                          {pushRes
                            ? pushRes.exposedTivM >= 1000
                              ? pushMoney.fmtMoneyB(pushRes.exposedTivM / 1000, 2)
                              : pushMoney.fmtMoneyM(pushRes.exposedTivM, 1)
                            : detail.totalTivM >= 1000
                              ? fmtMoneyB(detail.totalTivM / 1000, 2)
                              : fmtMoneyM(detail.totalTivM, 1)}
                        </div>
                        <div className="ee-kpi-box-sub">
                          {pushRes ? `${Math.round(pushRes.exposedFraction * 100)}% of ${fmtMoneyM(detail.totalTivM, 0)}` : `${detail.currency} · ${fmtNum(detail.locationCount, 0)} locs`}
                        </div>
                      </div>
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Ground-Up Loss</div>
                        <div className="ee-kpi-box-val">{pushRes ? pushMoney.fmtMoneyM(pushRes.groundUpLossM, 2) : '—'}</div>
                        <div className="ee-kpi-box-sub">
                          {pushRes
                            ? `DR ${fmtPct(pushRes.effectiveDamageRatio * 100, 2)} · Tag ${eventRegion}-${eventPeril}`
                            : 'Select event & push'}
                        </div>
                      </div>
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Ceded Loss (Our Share)</div>
                        <div className="ee-kpi-box-val" style={{ color: 'var(--ee-brand-700)' }}>
                          {primaryScenario ? pushMoney.fmtMoneyM(primaryScenario.totalCededM, 2) : '—'}
                        </div>
                        <div className="ee-kpi-box-sub">
                          {primaryScenario
                            ? `Net Retained ${pushMoney.fmtMoneyM(primaryScenario.cedentNetLossM, 1)}`
                            : `${detail.layers.length} layers`}
                        </div>
                      </div>
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Filter-Node Routing</div>
                        <div
                          className="ee-kpi-box-val"
                          style={{
                            color: (pushRes?.filteredOutLayerCount ?? 0) > 0 ? '#b45309' : 'var(--ee-ok-700)',
                            fontSize: 15,
                          }}
                        >
                          {primaryScenario
                            ? `${primaryScenario.layers.filter((l) => !l.filteredOut).length} / ${primaryScenario.layers.length} Matched`
                            : `${detail.layers.length} Layers`}
                        </div>
                        <div className="ee-kpi-box-sub">
                          {(pushRes?.filteredOutLayerCount ?? 0) > 0
                            ? `${pushRes?.filteredOutLayerCount} filtered out by DAG`
                            : 'Respects Structuring Studio filters'}
                        </div>
                      </div>
                    </div>

                    {/* Streamlined single-row Event -> Loss Type (Peril + Region) -> Push bar */}
                    <div
                      style={{
                        display: 'flex',
                        gap: 8,
                        flexWrap: 'wrap',
                        alignItems: 'flex-end',
                        padding: '8px 10px',
                        background: 'var(--ee-ink-50)',
                        border: '1px solid var(--ee-ink-200)',
                        borderRadius: 6,
                      }}
                    >
                      <div>
                        <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                          1. Event / Scenario
                        </div>
                        <select
                          className="ee-select"
                          aria-label="Deterministic event scenario"
                          value={mode === 'DIRECT_LOSS' ? '__direct__' : resolvedPreset?.presetId ?? ''}
                          onChange={(e) => {
                            const val = e.target.value;
                            if (val === '__direct__') {
                              setMode('DIRECT_LOSS');
                              return;
                            }
                            setMode('PRESET');
                            setPresetId(val);
                            const nextPreset = matchingPresets.find((p) => p.presetId === val);
                            if (nextPreset) {
                              setExposedFractionPct(Math.round(nextPreset.exposedFraction * 100));
                              setEventPeril(nextPreset.peril || 'WS');
                              const firstRp = nextPreset.regionPerils[0];
                              if (firstRp && firstRp.includes('-')) {
                                setEventRegion(firstRp.split('-').slice(0, -1).join('-'));
                              }
                            }
                          }}
                          style={{ minWidth: 220 }}
                        >
                          {matchingPresets.map((p) => (
                            <option key={p.presetId} value={p.presetId}>
                              {p.name}
                            </option>
                          ))}
                          <option value="__direct__">Custom Direct Loss ({unitM})…</option>
                        </select>
                      </div>

                      {mode === 'DIRECT_LOSS' && (
                        <div>
                          <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                            Ground-Up Loss ({unitM})
                          </div>
                          <input
                            className="ee-input"
                            type="number"
                            min={0}
                            step={5}
                            aria-label={`Custom direct loss (${unitM})`}
                            value={directLossM}
                            onChange={(e) => setDirectLossM(Number(e.target.value) || 0)}
                            style={{ width: 92 }}
                          />
                        </div>
                      )}

                      <div>
                        <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                          Exposed TIV (%)
                        </div>
                        <input
                          className="ee-input"
                          type="number"
                          min={1}
                          max={100}
                          aria-label="Exposed TIV percent"
                          value={exposedFractionPct}
                          onChange={(e) => setExposedFractionPct(Math.max(1, Math.min(100, Number(e.target.value) || 45)))}
                          style={{ width: 72 }}
                        />
                      </div>

                      <div>
                        <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                          2. Loss Type: Peril
                        </div>
                        <select
                          className="ee-select"
                          aria-label="Event loss peril tag"
                          data-testid="ee-event-peril-select"
                          value={eventPeril}
                          onChange={(e) => setEventPeril(e.target.value)}
                        >
                          {EVENT_PERIL_OPTIONS.map((opt) => (
                            <option key={opt.code} value={opt.code}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div>
                        <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                          Region / State
                        </div>
                        <select
                          className="ee-select"
                          aria-label="Event loss region tag"
                          data-testid="ee-event-region-select"
                          value={eventRegion}
                          onChange={(e) => setEventRegion(e.target.value)}
                        >
                          {EVENT_REGION_OPTIONS.map((opt) => (
                            <option key={opt.code} value={opt.code}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div style={{ display: 'flex', gap: 6, marginLeft: 'auto' }}>
                        <button
                          type="button"
                          className="ee-btn ee-btn-primary"
                          onClick={() => pushMut.mutate(undefined)}
                          disabled={pushMut.isPending}
                          data-testid="ee-push-layers-btn"
                        >
                          {pushMut.isPending ? 'Evaluating…' : '3. Push Through Layers →'}
                        </button>
                        {onOpenStructure && (
                          <button
                            type="button"
                            className="ee-btn"
                            onClick={() => onOpenStructure(detail.programmeId)}
                          >
                            Edit Filters in Studio →
                          </button>
                        )}
                      </div>
                    </div>

                    {/* Clean Layer-by-Layer Impact Table */}
                    {pushRes && primaryScenario && (
                      <div>
                        <div
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            marginBottom: 5,
                            fontSize: 11.5,
                          }}
                        >
                          <strong style={{ color: 'var(--ee-brand-700)' }}>
                            Layer-by-Layer Impact — {primaryScenario.label} ({eventRegion}-{eventPeril})
                          </strong>
                          <span style={{ fontSize: 11, color: 'var(--ee-ink-500)' }}>
                            PCS P10–P90: {pushMoney.fmtMoneyM(pushRes.lossBandM.p10, 1)}–{pushMoney.fmtMoneyM(pushRes.lossBandM.p90, 1)}
                            {pushRes.deterministicTrace && (
                              <> · Manifest <code>{pushRes.deterministicTrace.manifest.manifestId}</code></>
                            )}
                          </span>
                        </div>
                        <table className="ee-table" data-testid="ee-layer-impact-table">
                          <thead>
                            <tr>
                              <SortableTh column="layer" sort={layerImpactSort} onSort={onLayerImpactSort}>Layer</SortableTh>
                              <SortableTh column="type" sort={layerImpactSort} onSort={onLayerImpactSort}>Type</SortableTh>
                              <SortableTh column="attach" sort={layerImpactSort} onSort={onLayerImpactSort} className="num">Attach</SortableTh>
                              <SortableTh column="limit" sort={layerImpactSort} onSort={onLayerImpactSort} className="num">Limit</SortableTh>
                              <SortableTh column="line" sort={layerImpactSort} onSort={onLayerImpactSort} className="num">Line</SortableTh>
                              <SortableTh column="loss" sort={layerImpactSort} onSort={onLayerImpactSort} className="num">Loss to Layer</SortableTh>
                              <SortableTh column="ceded" sort={layerImpactSort} onSort={onLayerImpactSort} className="num">Ceded</SortableTh>
                              <SortableTh column="status" sort={layerImpactSort} onSort={onLayerImpactSort} className="num">Status</SortableTh>
                            </tr>
                          </thead>
                          <tbody>
                            {sortBy(primaryScenario.layers, layerImpactSort, (l, column) => {
                              switch (column) {
                                case 'layer':
                                  return l.name ?? l.layerCode;
                                case 'type':
                                  return l.layerType;
                                case 'attach':
                                  return l.deductibleM;
                                case 'limit':
                                  return l.limitM;
                                case 'line':
                                  return l.share;
                                case 'loss':
                                  return l.lossToLayerM;
                                case 'ceded':
                                  return l.cededLossM;
                                case 'status':
                                  return l.filteredOut ? 'Filtered Out' : l.exhausted ? 'Exhausted' : l.lossToLayerM > 0 ? 'Attached' : 'Clean';
                                default:
                                  return null;
                              }
                            }).map((l, i) => (
                              <tr
                                key={l.layerId ?? i}
                                style={l.filteredOut ? { opacity: 0.62, background: '#f8fafc' } : undefined}
                              >
                                <td>
                                  <div style={{ fontWeight: 600 }}>{l.name ?? l.layerCode}</div>
                                  {l.filteredOut && l.filterReason && (
                                    <div style={{ fontSize: 10.5, color: '#b45309', marginTop: 1 }}>
                                      {l.filterReason}
                                    </div>
                                  )}
                                </td>
                                <td style={{ color: 'var(--ee-ink-500)', fontSize: 11 }}>{l.layerType}</td>
                                <td className="num">{pushMoney.fmtMoneyM(l.deductibleM, 1)}</td>
                                <td className="num">{pushMoney.fmtMoneyM(l.limitM, 1)}</td>
                                <td className="num">{fmtRatioPct(l.share, 1)}</td>
                                <td className="num">{pushMoney.fmtMoneyM(l.lossToLayerM, 2)}</td>
                                <td
                                  className="num"
                                  style={{
                                    fontWeight: 700,
                                    color: l.filteredOut ? 'var(--ee-ink-400)' : 'var(--ee-brand-700)',
                                  }}
                                >
                                  {pushMoney.fmtMoneyM(l.cededLossM, 2)}
                                </td>
                                <td className="num">
                                  {l.filteredOut ? (
                                    <span
                                      className="ee-badge"
                                      style={{ background: '#e2e8f0', color: '#475569' }}
                                      title={l.filterReason ?? 'Filtered out by Structuring Studio filter node'}
                                    >
                                      Filtered Out
                                    </span>
                                  ) : (
                                    <span
                                      className={
                                        l.exhausted
                                          ? 'ee-badge ee-badge-err'
                                          : l.lossToLayerM > 0
                                            ? 'ee-badge ee-badge-warn'
                                            : 'ee-badge ee-badge-ok'
                                      }
                                    >
                                      {l.exhausted ? 'Exhausted' : l.lossToLayerM > 0 ? 'Attached' : 'Clean'}
                                    </span>
                                  )}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                )}

                {/* ── TAB 1B: PORTFOLIO BOOK STRESS TEST & HISTORICAL BACKTEST ── */}
                {drawerTab === 'stress' && subView === 'portfolio' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }} data-testid="ee-portfolio-stress-panel">
                    {/* 3-step controls: Backtest/Stress Event -> Loss Type Tag -> Run Full Book */}
                    <div
                      style={{
                        display: 'flex',
                        gap: 8,
                        flexWrap: 'wrap',
                        alignItems: 'flex-end',
                        padding: '8px 10px',
                        background: 'var(--ee-ink-50)',
                        border: '1px solid var(--ee-ink-200)',
                        borderRadius: 6,
                      }}
                    >
                      <div>
                        <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                          1. Historical Backtest / Active Storm
                        </div>
                        <select
                          className="ee-select"
                          aria-label="Portfolio backtest storm"
                          data-testid="ee-stress-storm-select"
                          value={stressStormId}
                          onChange={(e) => {
                            const nextId = e.target.value;
                            setStressStormId(nextId);
                            const match = BACKTEST_HURRICANES.find((b) => b.stormId === nextId);
                            if (match) {
                              setEventPeril('WS');
                              setEventRegion(match.region);
                            }
                          }}
                          style={{ minWidth: 245 }}
                        >
                          {selectedStorm?.synthetic && (
                            <option value="__active_custom__">
                              [Active Custom] {selectedStorm.name} ({selectedStorm.peakWindMph} mph)
                            </option>
                          )}
                          {BACKTEST_HURRICANES.map((h) => (
                            <option key={h.stormId} value={h.stormId}>
                              {h.label}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div>
                        <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                          2. Filter Tag: Peril
                        </div>
                        <select
                          className="ee-select"
                          aria-label="Portfolio stress peril tag"
                          value={eventPeril}
                          onChange={(e) => setEventPeril(e.target.value)}
                        >
                          {EVENT_PERIL_OPTIONS.map((opt) => (
                            <option key={opt.code} value={opt.code}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div>
                        <div style={{ fontSize: 10.5, fontWeight: 600, color: 'var(--ee-ink-600)', marginBottom: 2 }}>
                          Region Override
                        </div>
                        <select
                          className="ee-select"
                          aria-label="Portfolio stress region tag"
                          value={eventRegion}
                          onChange={(e) => setEventRegion(e.target.value)}
                        >
                          <option value="">Auto (from storm track)</option>
                          {EVENT_REGION_OPTIONS.map((opt) => (
                            <option key={opt.code} value={opt.code}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div style={{ display: 'flex', gap: 6, marginLeft: 'auto' }}>
                        <button
                          type="button"
                          className="ee-btn ee-btn-primary"
                          data-testid="ee-run-book-stress-btn"
                          disabled={stressMut.isPending}
                          onClick={() => {
                            if (stressStormId === '__active_custom__' && selectedStorm?.synthetic) {
                              stressMut.mutate({
                                eventKind: 'HURRICANE',
                                customStorm: selectedStorm,
                                eventName: `Hurricane ${selectedStorm.name} (${selectedStorm.year})`,
                                eventPeril,
                                eventRegions: eventRegion ? [eventRegion] : undefined,
                              });
                            } else {
                              stressMut.mutate({
                                eventKind: 'HURRICANE',
                                stormId: stressStormId,
                                eventPeril,
                                eventRegions: eventRegion ? [eventRegion] : undefined,
                              });
                            }
                          }}
                        >
                          {stressMut.isPending ? 'Running Book…' : '3. Run Book Stress Test →'}
                        </button>
                        {stressResult && (
                          <button type="button" className="ee-btn" onClick={handleExportStressCsv}>
                            Export Report CSV
                          </button>
                        )}
                      </div>
                    </div>

                    {stressResult ? (
                      <>
                        {/* Single-row 4-KPI Book Summary Strip */}
                        <div className="ee-kpi-strip" data-testid="ee-portfolio-stress-kpis">
                          <div className="ee-kpi-box">
                            <div className="ee-kpi-box-label">Exposed Book TIV</div>
                            <div className="ee-kpi-box-val">
                              {stressResult.summary.exposedTivM >= 1000
                                ? stressMoney.fmtMoneyB(stressResult.summary.exposedTivM / 1000, 2)
                                : stressMoney.fmtMoneyM(stressResult.summary.exposedTivM, 1)}
                            </div>
                            <div className="ee-kpi-box-sub">
                              {stressResult.summary.programmesEvaluated} programmes · {stressResult.summary.programmesImpacted} impacted
                              {(stressResult.summary.demoTivM ?? 0) > 0 && (stressResult.summary.realTivM ?? 0) > 0
                                ? ` · Demo data ${stressMoney.fmtMoneyM(stressResult.summary.demoTivM ?? 0, 1)}`
                                : (stressResult.summary.demoTivM ?? 0) > 0
                                  ? ' · Demo data'
                                  : ''}
                              {stressResult.summary.occupancyProvided === false ? ' · Occupancy not provided' : ''}
                            </div>
                          </div>
                          <div className="ee-kpi-box">
                            <div className="ee-kpi-box-label">Total Ground-Up Loss</div>
                            <div className="ee-kpi-box-val">{stressMoney.fmtMoneyM(stressResult.summary.totalGroundUpLossM, 1)}</div>
                            <div className="ee-kpi-box-sub">
                              P10–P90: {stressMoney.fmtMoneyM(stressResult.summary.lossBandM.p10, 0)}–{stressMoney.fmtMoneyM(stressResult.summary.lossBandM.p90, 0)}
                            </div>
                          </div>
                          <div className="ee-kpi-box">
                            <div className="ee-kpi-box-label">Gross Assumed / Retro</div>
                            <div className="ee-kpi-box-val" style={{ color: 'var(--ee-brand-700)' }}>
                              {stressMoney.fmtMoneyM(stressResult.summary.grossCededLossM, 2)}
                            </div>
                            <div className="ee-kpi-box-sub">
                              Retro Recovery: {stressMoney.fmtMoneyM(stressResult.summary.retroRecoveryM, 2)}
                            </div>
                          </div>
                          <div className="ee-kpi-box">
                            <div className="ee-kpi-box-label">Net Book Loss</div>
                            <div className="ee-kpi-box-val" style={{ color: stressResult.summary.netBookLossM > 0 ? '#991b1b' : 'var(--ee-ok-700)' }}>
                              {stressMoney.fmtMoneyM(stressResult.summary.netBookLossM, 2)}
                            </div>
                            <div className="ee-kpi-box-sub">
                              {stressResult.summary.layersAttached} att · {stressResult.summary.layersExhausted} exh · {stressResult.summary.layersFilteredOut} filtered
                            </div>
                          </div>
                        </div>

                        {/* Slice & Dice Dimension Selector */}
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center' }}>
                            <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--ee-ink-500)' }}>Slice by:</span>
                            {(
                              [
                                ['programmes', `Programmes (${stressResult.programmes.length})`],
                                ['counties', `Top Counties (${stressResult.byCounty.length})`],
                                ['states', `States (${stressResult.byState.length})`],
                                ['cedents', `Cedents (${stressResult.byCedent.length})`],
                                ['offices', `Offices (${stressResult.byOffice.length})`],
                                ['statuses', `Status (${stressResult.byStatus.length})`],
                                ['structures', `Structure (${stressResult.byStructure.length})`],
                              ] as const
                            ).map(([k, lbl]) => (
                              <button
                                key={k}
                                type="button"
                                className={`ee-chip ${stressSlice === k ? 'active' : ''}`}
                                onClick={() => setStressSlice(k)}
                              >
                                {lbl}
                              </button>
                            ))}
                          </div>

                          {stressSlice === 'programmes' && (
                            <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                              {(['ALL', 'IMPACTED', 'EXHAUSTED', 'FILTERED_OUT', 'NO_OVERLAP'] as const).map((st) => (
                                <button
                                  key={st}
                                  type="button"
                                  className={`ee-chip ${stressStatusFilter === st ? 'active' : ''}`}
                                  onClick={() => setStressStatusFilter(st)}
                                >
                                  {st.replace('_', ' ')}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>

                        {/* Slice Table: Programmes */}
                        {stressSlice === 'programmes' && (
                          <table className="ee-table" data-testid="ee-stress-programmes-table">
                            <thead>
                              <tr>
                                <SortableTh column="cedent" sort={stressProgSort} onSort={onStressProgSort}>Cedent / Programme</SortableTh>
                                <SortableTh column="office" sort={stressProgSort} onSort={onStressProgSort}>Office</SortableTh>
                                <SortableTh column="status" sort={stressProgSort} onSort={onStressProgSort}>Status</SortableTh>
                                <SortableTh column="county" sort={stressProgSort} onSort={onStressProgSort}>Top County</SortableTh>
                                <SortableTh column="wind" sort={stressProgSort} onSort={onStressProgSort} className="num">Peak Wind</SortableTh>
                                <SortableTh column="tiv" sort={stressProgSort} onSort={onStressProgSort} className="num">Exposed TIV</SortableTh>
                                <SortableTh column="gu" sort={stressProgSort} onSort={onStressProgSort} className="num">Ground-Up</SortableTh>
                                <SortableTh column="ceded" sort={stressProgSort} onSort={onStressProgSort} className="num">Ceded (Ours)</SortableTh>
                                <SortableTh column="impact" sort={stressProgSort} onSort={onStressProgSort} className="num">Impact</SortableTh>
                                <SortableTh column="action" sort={stressProgSort} onSort={onStressProgSort}>{''}</SortableTh>
                              </tr>
                            </thead>
                            <tbody>
                              {sortBy(
                                stressResult.programmes.filter((p) => {
                                  if (stressStatusFilter === 'ALL') return true;
                                  if (stressStatusFilter === 'IMPACTED') return p.impactStatus === 'ATTACHED' || p.impactStatus === 'EXHAUSTED';
                                  return p.impactStatus === stressStatusFilter;
                                }),
                                stressProgSort,
                                (p, column) => {
                                  switch (column) {
                                    case 'cedent':
                                      return `${p.cedentName} ${p.programmeName}`;
                                    case 'office':
                                      return p.office;
                                    case 'status':
                                      return p.status;
                                    case 'county':
                                      return p.topCounty;
                                    case 'wind':
                                      return p.peakWindMph > 0 ? p.peakWindMph : null;
                                    case 'tiv':
                                      return p.exposedTivM;
                                    case 'gu':
                                      return p.groundUpLossM;
                                    case 'ceded':
                                      return p.cededLossM;
                                    case 'impact':
                                      return p.impactStatus.replace('_', ' ');
                                    case 'action':
                                      return onOpenStructure ? 'Deal Studio' : 'Deal';
                                    default:
                                      return null;
                                  }
                                },
                              ).map((p) => (
                                  <tr key={p.programmeId} style={p.impactStatus === 'FILTERED_OUT' || p.impactStatus === 'NO_OVERLAP' ? { opacity: 0.65 } : undefined}>
                                    <td>
                                      <div style={{ fontWeight: 600 }}>{p.cedentName}</div>
                                      <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)' }}>{p.programmeName}</div>
                                    </td>
                                    <td>{p.office}</td>
                                    <td><span className={statusBadgeClass(p.status)}>{p.status}</span></td>
                                    <td style={{ fontSize: 11 }}>{p.topCounty ?? '—'}</td>
                                    <td className="num">{p.peakWindMph > 0 ? `${p.peakWindMph.toFixed(0)} mph` : '—'}</td>
                                    <td className="num">{stressMoney.fmtMoneyM(p.exposedTivM, 0)}</td>
                                    <td className="num">{stressMoney.fmtMoneyM(p.groundUpLossM, 2)}</td>
                                    <td className="num" style={{ fontWeight: 700, color: p.cededLossM > 0 ? 'var(--ee-brand-700)' : 'var(--ee-ink-400)' }}>
                                      {stressMoney.fmtMoneyM(p.cededLossM, 2)}
                                    </td>
                                    <td className="num">
                                      <span
                                        className={
                                          p.impactStatus === 'EXHAUSTED'
                                            ? 'ee-badge ee-badge-err'
                                            : p.impactStatus === 'ATTACHED'
                                              ? 'ee-badge ee-badge-warn'
                                              : p.impactStatus === 'CLEAN'
                                                ? 'ee-badge ee-badge-ok'
                                                : 'ee-badge'
                                        }
                                        style={p.impactStatus === 'FILTERED_OUT' || p.impactStatus === 'NO_OVERLAP' ? { background: '#e2e8f0', color: '#475569' } : undefined}
                                      >
                                        {p.impactStatus.replace('_', ' ')}
                                      </span>
                                    </td>
                                    <td style={{ display: 'flex', gap: 4, justifyContent: 'flex-end' }}>
                                      <button
                                        type="button"
                                        className="ee-btn"
                                        style={{ fontSize: 10.5, padding: '2px 6px' }}
                                        onClick={() => {
                                          onSelectProgramme(p.programmeId);
                                          setSubView('deal');
                                          setDrawerTab('layers');
                                        }}
                                      >
                                        Deal →
                                      </button>
                                      {onOpenStructure && (
                                        <button
                                          type="button"
                                          className="ee-btn ee-btn-primary"
                                          style={{ fontSize: 10.5, padding: '2px 6px' }}
                                          onClick={() => onOpenStructure(p.programmeId)}
                                        >
                                          Studio
                                        </button>
                                      )}
                                    </td>
                                  </tr>
                                ))}
                            </tbody>
                          </table>
                        )}

                        {/* Slice Table: Top Counties */}
                        {stressSlice === 'counties' && (
                          <table className="ee-table" data-testid="ee-stress-counties-table">
                            <thead>
                              <tr>
                                <SortableTh column="county" sort={stressCountySort} onSort={onStressCountySort}>County / Geography</SortableTh>
                                <SortableTh column="state" sort={stressCountySort} onSort={onStressCountySort}>State</SortableTh>
                                <SortableTh column="wind" sort={stressCountySort} onSort={onStressCountySort} className="num">Peak Wind</SortableTh>
                                <SortableTh column="tiv" sort={stressCountySort} onSort={onStressCountySort} className="num">Exposed TIV</SortableTh>
                                <SortableTh column="gu" sort={stressCountySort} onSort={onStressCountySort} className="num">Ground-Up Loss</SortableTh>
                                <SortableTh column="ceded" sort={stressCountySort} onSort={onStressCountySort} className="num">Attributed Ceded</SortableTh>
                                <SortableTh column="share" sort={stressCountySort} onSort={onStressCountySort} className="num">Share of Loss</SortableTh>
                                <SortableTh column="programmes" sort={stressCountySort} onSort={onStressCountySort} className="num">Programmes</SortableTh>
                              </tr>
                            </thead>
                            <tbody>
                              {sortBy(stressResult.byCounty, stressCountySort, (c, column) => {
                                switch (column) {
                                  case 'county':
                                    return c.name;
                                  case 'state':
                                    return c.state;
                                  case 'wind':
                                    return c.peakWindMph > 0 ? c.peakWindMph : null;
                                  case 'tiv':
                                    return c.exposedTivM;
                                  case 'gu':
                                    return c.groundUpLossM;
                                  case 'ceded':
                                    return c.attributedCededLossM;
                                  case 'share':
                                    return c.shareOfLossPct;
                                  case 'programmes':
                                    return c.programmeCount;
                                  default:
                                    return null;
                                }
                              }).map((c) => (
                                <tr key={c.geographyId}>
                                  <td style={{ fontWeight: 600 }}>{c.name}</td>
                                  <td>{c.state}</td>
                                  <td className="num">{c.peakWindMph > 0 ? `${c.peakWindMph.toFixed(1)} mph` : '—'}</td>
                                  <td className="num">{stressMoney.fmtMoneyM(c.exposedTivM, 0)}</td>
                                  <td className="num" style={{ fontWeight: 700 }}>{stressMoney.fmtMoneyM(c.groundUpLossM, 2)}</td>
                                  <td className="num" style={{ fontWeight: 700, color: 'var(--ee-brand-700)' }}>{stressMoney.fmtMoneyM(c.attributedCededLossM, 2)}</td>
                                  <td className="num">{c.shareOfLossPct.toFixed(1)}%</td>
                                  <td className="num">{c.programmeCount}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}

                        {/* Slice Table: States */}
                        {stressSlice === 'states' && (
                          <table className="ee-table" data-testid="ee-stress-states-table">
                            <thead>
                              <tr>
                                <SortableTh column="state" sort={stressStateSort} onSort={onStressStateSort}>State / Region</SortableTh>
                                <SortableTh column="wind" sort={stressStateSort} onSort={onStressStateSort} className="num">Peak Wind</SortableTh>
                                <SortableTh column="counties" sort={stressStateSort} onSort={onStressStateSort} className="num">Counties</SortableTh>
                                <SortableTh column="programmes" sort={stressStateSort} onSort={onStressStateSort} className="num">Programmes</SortableTh>
                                <SortableTh column="tiv" sort={stressStateSort} onSort={onStressStateSort} className="num">Exposed TIV</SortableTh>
                                <SortableTh column="gu" sort={stressStateSort} onSort={onStressStateSort} className="num">Ground-Up Loss</SortableTh>
                                <SortableTh column="ceded" sort={stressStateSort} onSort={onStressStateSort} className="num">Attributed Ceded</SortableTh>
                                <SortableTh column="share" sort={stressStateSort} onSort={onStressStateSort} className="num">Share of Loss</SortableTh>
                              </tr>
                            </thead>
                            <tbody>
                              {sortBy(stressResult.byState, stressStateSort, (s, column) => {
                                switch (column) {
                                  case 'state':
                                    return `${s.state} (${s.region})`;
                                  case 'wind':
                                    return s.peakWindMph > 0 ? s.peakWindMph : null;
                                  case 'counties':
                                    return s.countyCount;
                                  case 'programmes':
                                    return s.programmeCount;
                                  case 'tiv':
                                    return s.exposedTivM;
                                  case 'gu':
                                    return s.groundUpLossM;
                                  case 'ceded':
                                    return s.attributedCededLossM;
                                  case 'share':
                                    return s.shareOfLossPct;
                                  default:
                                    return null;
                                }
                              }).map((s) => (
                                <tr key={s.state}>
                                  <td style={{ fontWeight: 700 }}>{s.state} <span style={{ fontWeight: 400, color: 'var(--ee-ink-500)', fontSize: 11 }}>({s.region})</span></td>
                                  <td className="num">{s.peakWindMph > 0 ? `${s.peakWindMph.toFixed(1)} mph` : '—'}</td>
                                  <td className="num">{s.countyCount}</td>
                                  <td className="num">{s.programmeCount}</td>
                                  <td className="num">{stressMoney.fmtMoneyM(s.exposedTivM, 0)}</td>
                                  <td className="num" style={{ fontWeight: 700 }}>{stressMoney.fmtMoneyM(s.groundUpLossM, 2)}</td>
                                  <td className="num" style={{ fontWeight: 700, color: 'var(--ee-brand-700)' }}>{stressMoney.fmtMoneyM(s.attributedCededLossM, 2)}</td>
                                  <td className="num">{s.shareOfLossPct.toFixed(1)}%</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}

                        {/* Slice Table: Cedents / Offices / Statuses / Structures */}
                        {(stressSlice === 'cedents' || stressSlice === 'offices' || stressSlice === 'statuses' || stressSlice === 'structures') && (
                          <table className="ee-table" data-testid={`ee-stress-${stressSlice}-table`}>
                            <thead>
                              <tr>
                                <SortableTh column="key" sort={stressGroupSort} onSort={onStressGroupSort}>
                                  {stressSlice === 'cedents' ? 'Cedent' : stressSlice === 'offices' ? 'Office' : stressSlice === 'statuses' ? 'Status' : 'Structure'}
                                </SortableTh>
                                <SortableTh column="programmes" sort={stressGroupSort} onSort={onStressGroupSort} className="num">Programmes</SortableTh>
                                <SortableTh column="impacted" sort={stressGroupSort} onSort={onStressGroupSort} className="num">Impacted</SortableTh>
                                <SortableTh column="tiv" sort={stressGroupSort} onSort={onStressGroupSort} className="num">Exposed TIV</SortableTh>
                                <SortableTh column="gu" sort={stressGroupSort} onSort={onStressGroupSort} className="num">Ground-Up Loss</SortableTh>
                                <SortableTh column="gross" sort={stressGroupSort} onSort={onStressGroupSort} className="num">Gross Assumed</SortableTh>
                                <SortableTh column="retro" sort={stressGroupSort} onSort={onStressGroupSort} className="num">Retro Recovery</SortableTh>
                                <SortableTh column="net" sort={stressGroupSort} onSort={onStressGroupSort} className="num">Net Book Loss</SortableTh>
                              </tr>
                            </thead>
                            <tbody>
                              {sortBy(
                                stressSlice === 'cedents'
                                  ? stressResult.byCedent
                                  : stressSlice === 'offices'
                                    ? stressResult.byOffice
                                    : stressSlice === 'statuses'
                                      ? stressResult.byStatus
                                      : stressResult.byStructure,
                                stressGroupSort,
                                (row, column) => {
                                  switch (column) {
                                    case 'key':
                                      return row.key;
                                    case 'programmes':
                                      return row.programmeCount;
                                    case 'impacted':
                                      return row.impactedCount;
                                    case 'tiv':
                                      return row.exposedTivM;
                                    case 'gu':
                                      return row.groundUpLossM;
                                    case 'gross':
                                      return row.grossCededLossM;
                                    case 'retro':
                                      return row.retroRecoveryM;
                                    case 'net':
                                      return row.netBookLossM;
                                    default:
                                      return null;
                                  }
                                },
                              ).map((row) => (
                                <tr key={row.key}>
                                  <td style={{ fontWeight: 600 }}>{row.key}</td>
                                  <td className="num">{row.programmeCount}</td>
                                  <td className="num">{row.impactedCount}</td>
                                  <td className="num">{stressMoney.fmtMoneyM(row.exposedTivM, 0)}</td>
                                  <td className="num">{stressMoney.fmtMoneyM(row.groundUpLossM, 2)}</td>
                                  <td className="num" style={{ fontWeight: 700, color: 'var(--ee-brand-700)' }}>{stressMoney.fmtMoneyM(row.grossCededLossM, 2)}</td>
                                  <td className="num" style={{ color: 'var(--ee-ok-700)' }}>{stressMoney.fmtMoneyM(row.retroRecoveryM, 2)}</td>
                                  <td className="num" style={{ fontWeight: 700 }}>{stressMoney.fmtMoneyM(row.netBookLossM, 2)}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}
                      </>
                    ) : (
                      <div className="ee-card" style={{ fontSize: 12, color: 'var(--ee-ink-600)' }}>
                        Pick any historical HURDAT2 storm (or toggle a Hurricane / Wind Field / Wildfire / Flood overlay on the map) and click{' '}
                        <strong>3. Run Book Stress Test →</strong> to evaluate all scoped programmes simultaneously and slice loss drivers by county, state, cedent, office, status, and structure.
                      </div>
                    )}
                  </div>
                )}

                {/* ── TAB 2: PIVOT & EXPOSURE TABLE ── */}
                {drawerTab === 'pivot' && (
                  <div>
                    <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 8, flexWrap: 'wrap' }}>
                      <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--ee-ink-500)' }}>Group by:</span>
                      {(
                        [
                          ['geo', 'Geography'],
                          ['regionPeril', 'Region-Peril'],
                          ['segment', 'Occupancy'],
                          ['construction', 'Build Material'],
                          ['yearBuilt', 'Property Age'],
                          ['stories', 'Stories'],
                          ['coastal', 'Distance to Coast'],
                        ] as const
                      ).map(([k, label]) => (
                        <button
                          key={k}
                          type="button"
                          className={`ee-chip ${pivotGroupBy === k ? 'active' : ''}`}
                          onClick={() => setPivotGroupBy(k)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>

                    {pivotGroupBy === 'geo' ? (
                      <table className="ee-table">
                        <thead>
                          <tr>
                            <SortableTh column="geo" sort={pivotGeoSort} onSort={onPivotGeoSort}>Geography</SortableTh>
                            <SortableTh column="region" sort={pivotGeoSort} onSort={onPivotGeoSort}>Region</SortableTh>
                            <SortableTh column="perils" sort={pivotGeoSort} onSort={onPivotGeoSort}>Perils</SortableTh>
                            <SortableTh column="tiv" sort={pivotGeoSort} onSort={onPivotGeoSort} className="num">TIV ({unitM})</SortableTh>
                            <SortableTh column="locations" sort={pivotGeoSort} onSort={onPivotGeoSort} className="num">Locations</SortableTh>
                            <SortableTh column="share" sort={pivotGeoSort} onSort={onPivotGeoSort} className="num">Client Mkt Share</SortableTh>
                          </tr>
                        </thead>
                        <tbody>
                          {sortBy(mapPoints.slice(0, 50), pivotGeoSort, (p, column) => {
                            switch (column) {
                              case 'geo':
                                return p.name;
                              case 'region':
                                return p.region;
                              case 'perils':
                                return (p.perils ?? (p.peril ? [p.peril] : [])).join(', ');
                              case 'tiv':
                                return p.tivM;
                              case 'locations':
                                return p.locationCount ?? 0;
                              case 'share':
                                return p.clientMarketSharePct;
                              default:
                                return null;
                            }
                          }).map((p) => (
                            <tr
                              key={p.geographyId}
                              style={{ cursor: 'pointer' }}
                              onClick={() => {
                                setSelectedGeo(p);
                                setRightOpen(true);
                              }}
                            >
                              <td style={{ fontWeight: 600 }}>{p.name}</td>
                              <td>{p.region}</td>
                              <td>{(p.perils ?? (p.peril ? [p.peril] : [])).join(', ')}</td>
                              <td className="num">{fmtMoneyM(p.tivM, 1)}</td>
                              <td className="num">{fmtNum(p.locationCount ?? 0, 0)}</td>
                              <td className="num">
                                {p.clientMarketSharePct != null ? `${p.clientMarketSharePct.toFixed(2)}%` : '—'}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : (
                      <table className="ee-table" data-testid="ee-visual-pivot-table">
                        <thead>
                          <tr>
                            <SortableTh column="bucket" sort={pivotBucketSort} onSort={onPivotBucketSort}>Bucket</SortableTh>
                            <SortableTh column="visual" sort={pivotBucketSort} onSort={onPivotBucketSort}>Visual Share</SortableTh>
                            <SortableTh column="tiv" sort={pivotBucketSort} onSort={onPivotBucketSort} className="num">TIV ({unitM})</SortableTh>
                            <SortableTh column="pct" sort={pivotBucketSort} onSort={onPivotBucketSort} className="num">%</SortableTh>
                          </tr>
                        </thead>
                        <tbody>
                          {(() => {
                            const entries = Object.entries(
                              pivotGroupBy === 'regionPeril'
                                ? (subView === 'portfolio' ? portfolioQ.data?.byRegionPerilM : detail?.granularTivM) ?? {}
                                : pivotGroupBy === 'coastal'
                                  ? (subView === 'portfolio' ? portfolioQ.data?.byCoastalBandM : detail?.distanceToCoastMix) ?? {}
                                  : pivotGroupBy === 'construction'
                                    ? (subView === 'portfolio' ? portfolioQ.data?.byConstructionM : detail?.constructionMix) ?? {}
                                    : pivotGroupBy === 'yearBuilt'
                                      ? (subView === 'portfolio' ? portfolioQ.data?.byYearBuiltM : detail?.yearBuiltMix) ?? {}
                                      : pivotGroupBy === 'stories'
                                        ? (subView === 'portfolio' ? portfolioQ.data?.byStoriesM : detail?.storiesMix) ?? {}
                                        : (subView === 'portfolio' ? portfolioQ.data?.byOccupancyM ?? portfolioQ.data?.bySegmentM : detail?.segmentTivM) ?? {},
                            );
                            const sumVal = entries.reduce((acc, [, v]) => acc + v, 0) || 1;
                            const maxVal = Math.max(1e-6, ...entries.map(([, v]) => v));
                            return sortBy(entries, pivotBucketSort, ([k, v], column) => {
                              switch (column) {
                                case 'bucket':
                                  return k;
                                case 'visual':
                                  return v;
                                case 'tiv':
                                  return v;
                                case 'pct':
                                  return (v / sumVal) * 100;
                                default:
                                  return null;
                              }
                            }).map(([k, v]) => {
                              const pct = (v / sumVal) * 100;
                              const isFilterable =
                                subView === 'portfolio' &&
                                (pivotGroupBy === 'segment' || pivotGroupBy === 'construction' || pivotGroupBy === 'yearBuilt' || pivotGroupBy === 'stories' || pivotGroupBy === 'coastal');
                              return (
                                <tr
                                  key={k}
                                  style={isFilterable ? { cursor: 'pointer' } : undefined}
                                  onClick={() => {
                                    if (!isFilterable) return;
                                    if (pivotGroupBy === 'segment') setAttrOccupancies((p) => toggleInList(p, k));
                                    else if (pivotGroupBy === 'construction') setAttrConstructions((p) => toggleInList(p, k));
                                    else if (pivotGroupBy === 'yearBuilt') setAttrYearBuilt((p) => toggleInList(p, k));
                                    else if (pivotGroupBy === 'stories') setAttrStories((p) => toggleInList(p, k));
                                    else if (pivotGroupBy === 'coastal') setAttrCoastalBands((p) => toggleInList(p, k));
                                  }}
                                  title={isFilterable ? `Click to filter map by ${k}` : undefined}
                                >
                                  <td style={{ fontWeight: 600 }}>{k}</td>
                                  <td>
                                    <div style={{ height: 8, background: 'var(--ee-ink-100)', borderRadius: 4, overflow: 'hidden' }}>
                                      <div style={{ width: `${Math.max(2, (v / maxVal) * 100)}%`, height: '100%', background: 'var(--ee-brand-600)', borderRadius: 4 }} />
                                    </div>
                                  </td>
                                  <td className="num">{fmtMoneyM(v, 1)}</td>
                                  <td className="num" style={{ color: 'var(--ee-ink-500)' }}>{pct.toFixed(1)}%</td>
                                </tr>
                              );
                            });
                          })()}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}

                {/* ── TAB 3: CLIENT LEDGER (PORTFOLIO MODE) ── */}
                {drawerTab === 'ledger' && subView === 'portfolio' && portfolioQ.data && (
                  <table className="ee-table">
                    <thead>
                      <tr>
                        <SortableTh column="cedent" sort={ledgerSort} onSort={onLedgerSort}>Cedent</SortableTh>
                        <SortableTh column="programme" sort={ledgerSort} onSort={onLedgerSort}>Programme</SortableTh>
                        <SortableTh column="status" sort={ledgerSort} onSort={onLedgerSort}>Status</SortableTh>
                        <SortableTh column="office" sort={ledgerSort} onSort={onLedgerSort}>Office</SortableTh>
                        <SortableTh column="edm" sort={ledgerSort} onSort={onLedgerSort}>EDM Database</SortableTh>
                        <SortableTh column="tiv" sort={ledgerSort} onSort={onLedgerSort} className="num">Total TIV ({unitM})</SortableTh>
                        <SortableTh column="limit" sort={ledgerSort} onSort={onLedgerSort} className="num">Limit</SortableTh>
                        <SortableTh column="signed" sort={ledgerSort} onSort={onLedgerSort} className="num">Signed</SortableTh>
                        <SortableTh column="action" sort={ledgerSort} onSort={onLedgerSort}>{''}</SortableTh>
                      </tr>
                    </thead>
                    <tbody>
                      {sortBy(portfolioQ.data.clients, ledgerSort, (c, column) => {
                        switch (column) {
                          case 'cedent':
                            return c.cedentName;
                          case 'programme':
                            return c.programmeName;
                          case 'status':
                            return c.status;
                          case 'office':
                            return c.office;
                          case 'edm':
                            return c.edmDatabaseName;
                          case 'tiv':
                            return c.totalTivM;
                          case 'limit':
                            return c.limitM;
                          case 'signed':
                            return c.signedLine;
                          case 'action':
                            return onOpenStructure ? 'Open Deal Structure' : 'Open Deal';
                          default:
                            return null;
                        }
                      }).map((c) => (
                        <tr key={c.programmeId}>
                          <td style={{ fontWeight: 600 }}>{c.cedentName}</td>
                          <td>{c.programmeName}</td>
                          <td>
                            <span className={statusBadgeClass(c.status)}>{c.status}</span>
                          </td>
                          <td>{c.office}</td>
                          <td style={{ fontFamily: 'var(--mono)', fontSize: 11 }}>{c.edmDatabaseName}</td>
                          <td className="num">{fmtMoneyM(c.totalTivM, 0)}</td>
                          <td className="num">{fmtMoneyM(c.limitM, 0)}</td>
                          <td className="num">{fmtRatioPct(c.signedLine, 1)}</td>
                          <td style={{ display: 'flex', gap: 5, justifyContent: 'flex-end' }}>
                            <button
                              type="button"
                              className="ee-btn"
                              style={{ fontSize: 11, padding: '2px 7px' }}
                              onClick={() => {
                                onSelectProgramme(c.programmeId);
                                setSubView('deal');
                                setIndustryActive(false);
                                setDrawerTab('layers');
                              }}
                            >
                              Open Deal →
                            </button>
                            {onOpenStructure && (
                              <button
                                type="button"
                                className="ee-btn ee-btn-primary"
                                style={{ fontSize: 11, padding: '2px 7px' }}
                                onClick={() => onOpenStructure(c.programmeId)}
                              >
                                Structure →
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}
          </div>
        </section>

        {rightOpen && (
          <PaneDivider
            testId="ee-pane-divider-right"
            label="Resize detail panel"
            onDelta={(dx) => resizePane('right', dx)}
          />
        )}

        {/* ────────────────── RIGHT COLLAPSIBLE DETAIL RAIL ────────────────── */}
        {!rightOpen ? (
          <div className="ee-collapsed-rail" style={{ borderLeft: '1px solid var(--ee-ink-200)' }}>
            <button
              type="button"
              className="ee-collapsed-btn"
              onClick={() => setRightOpen(true)}
              aria-label="Show Detail panel"
            >
              ◀ Detail
            </button>
            {(selectedGeo || activeOverlayImpact) && (
              <span
                aria-hidden
                style={{
                  position: 'absolute',
                  top: 8,
                  left: 7,
                  width: 13,
                  height: 13,
                  borderRadius: '50%',
                  background: '#dc2626',
                  color: '#fff',
                  fontSize: 9,
                  fontWeight: 700,
                  display: 'grid',
                  placeItems: 'center',
                }}
              >
                !
              </span>
            )}
          </div>
        ) : (
          <aside
            className="ee-right-rail"
            aria-label="Geography detail panel"
            data-testid="ee-right-sidebar"
            style={{ width: paneWidths.right, maxWidth: 'none' }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="ee-section-label" style={{ margin: 0 }}>
                Exposure Detail
              </span>
              <button
                type="button"
                className="ee-btn"
                style={{ padding: '1px 6px', fontSize: 11 }}
                onClick={() => setRightOpen(false)}
                aria-label="Hide Detail panel"
              >
                ▶
              </button>
            </div>

            {selectedStorm && !industryActive && impactDocked && (
              <HurricaneImpactPanel
                data={impactData}
                rows={pricedCounties}
                totals={impactTotals}
                damageModel={damageModel}
                onDamageModel={setDamageModel}
                assumptions={sshws}
                onAssumptions={setSshws}
                onCountyExposure={(geoid, fraction) =>
                  setCountyExposure((prev) => {
                    const next = { ...prev };
                    if (fraction == null) delete next[geoid];
                    else next[geoid] = fraction;
                    return next;
                  })
                }
                onAction={
                  impactScope === 'deal'
                    ? handlePushOverlayThroughLayers
                    : () => {
                        setDrawerOpen(true);
                        setDrawerTab('stress');
                        handleStressTestFromOverlay();
                      }
                }
                actionLabel={
                  impactScope === 'deal'
                    ? impactTotals.mean > 0
                      ? 'Push county loss through layers →'
                      : 'No Geographic Overlap'
                    : 'Stress test full book →'
                }
                actionPending={impactScope === 'deal' ? pushMut.isPending : stressMut.isPending}
                onExport={handleExportImpactCsv}
                onPopToMap={() => setImpactDocked(false)}
                onClose={() => {
                  setSelectedStormId(null);
                  setGeneratedStorm(null);
                  setImpactDocked(false);
                  setFocusedCounty(null);
                }}
                selectedCountyGeoid={focusedCounty?.geoid ?? null}
                onSelectCounty={(c) =>
                  setFocusedCounty(c ? { geoid: c.geoid, name: c.name, state: c.state, lat: c.lat, lon: c.lon } : null)
                }
                onOpenProgramme={(pid) => {
                  onSelectProgramme(pid);
                  setSubView('deal');
                  setDrawerTab('layers');
                }}
                isLoading={hurricaneImpactQ.isFetching}
                error={hurricaneImpactQ.isError ? String((hurricaneImpactQ.error as Error)?.message ?? 'error') : null}
              />
            )}

            {selectedGeo ? (() => {
              const displayTivM =
                matchedDealGeo?.totalTivM ??
                matchedPortfolioGeo?.totalTivM ??
                selectedGeo.tivM;
              const displayLocations =
                matchedDealGeo?.locationCount ??
                matchedPortfolioGeo?.locationCount ??
                selectedGeo.locationCount ??
                0;
              const displaySharePct =
                matchedDealGeo?.shareOfScopePct ??
                matchedPortfolioGeo?.shareOfBookPct ??
                selectedGeo.shareOfPortfolioPct;
              const displayIndustryTivM =
                matchedDealGeo?.industryTivM ??
                matchedPortfolioGeo?.industryTivM ??
                selectedGeo.industryTivM;
              const displayMarketSharePct =
                matchedDealGeo?.clientMarketSharePct ??
                matchedPortfolioGeo?.clientMarketSharePct ??
                selectedGeo.clientMarketSharePct;
              return (
                <div className="ee-card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                    <div>
                      <div style={{ fontWeight: 700, fontSize: 13.5 }}>{selectedGeo.name}</div>
                      <div style={{ fontSize: 11, color: 'var(--ee-ink-500)' }}>
                        {selectedGeo.geographyId} · {selectedGeo.region}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="ee-btn"
                      style={{ padding: '1px 6px', fontSize: 11 }}
                      onClick={() => setSelectedGeo(null)}
                    >
                      ✕
                    </button>
                  </div>

                  <div
                    style={{
                      marginTop: 8,
                      display: 'grid',
                      gridTemplateColumns: '1fr auto',
                      gap: '4px 8px',
                      fontSize: 11.5,
                    }}
                  >
                    {activeMapDiff && selectedGeo.baselineTivM != null ? (
                      <>
                        <span style={{ color: 'var(--ee-ink-500)' }}>{activeMapDiff.baselineLabel}</span>
                        <strong>{fmtMoneyM(selectedGeo.baselineTivM, 1)}</strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>{activeMapDiff.currentLabel}</span>
                        <strong>{fmtMoneyM(selectedGeo.tivM, 1)}</strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Δ TIV</span>
                        <strong
                          style={{
                            color:
                              (selectedGeo.deltaTivM ?? selectedGeo.tivM - selectedGeo.baselineTivM) > 0.005
                                ? '#1d4ed8'
                                : (selectedGeo.deltaTivM ?? selectedGeo.tivM - selectedGeo.baselineTivM) < -0.005
                                  ? '#b91c1c'
                                  : 'var(--ee-ink-900)',
                          }}
                        >
                          {(selectedGeo.deltaTivM ?? selectedGeo.tivM - selectedGeo.baselineTivM) >= 0 ? '+' : '-'}
                          {fmtMoneyM(Math.abs(selectedGeo.deltaTivM ?? selectedGeo.tivM - selectedGeo.baselineTivM), 1)}
                        </strong>
                        {selectedGeo.yoyPct != null && (
                          <>
                            <span style={{ color: 'var(--ee-ink-500)' }}>Δ %</span>
                            <strong
                              style={{
                                color:
                                  selectedGeo.yoyPct > 0.05
                                    ? '#1d4ed8'
                                    : selectedGeo.yoyPct < -0.05
                                      ? '#b91c1c'
                                      : 'var(--ee-ink-900)',
                              }}
                            >
                              {selectedGeo.yoyPct >= 0 ? '+' : ''}
                              {fmtPct(selectedGeo.yoyPct, 1)}
                            </strong>
                          </>
                        )}
                      </>
                    ) : (
                      <>
                        <span style={{ color: 'var(--ee-ink-500)' }}>TIV</span>
                        <strong>{fmtMoneyM(displayTivM, 1)}</strong>
                      </>
                    )}
                    <span style={{ color: 'var(--ee-ink-500)' }}>Locations</span>
                    <strong>
                      {displayLocations == null ||
                      matchedDealGeo?.locationCountProvided === false ||
                      matchedPortfolioGeo?.locationCountProvided === false
                        ? 'Not provided'
                        : fmtNum(displayLocations, 0)}
                    </strong>
                    {displaySharePct != null && (
                      <>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Share of Scope</span>
                        <strong>{displaySharePct.toFixed(1)}%</strong>
                      </>
                    )}
                    {displayIndustryTivM != null && (
                      <>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Industry TIV (US-WS)</span>
                        <strong>{moneyIn('USD').fmtMoneyB(displayIndustryTivM / 1000, 2)}</strong>
                      </>
                    )}
                    {displayMarketSharePct != null && (
                      <>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Client Market Share</span>
                        <strong>{displayMarketSharePct.toFixed(2)}%</strong>
                      </>
                    )}
                  </div>
                </div>
              );
            })() : (
              <div className="ee-card" style={{ fontSize: 11.5, color: 'var(--ee-ink-500)' }}>
                Click any state, county, or zone on the map to inspect TIV, market share, and coastal breakdowns.
              </div>
            )}

            {subView === 'deal' && !industryActive && detail && dealPanelMixes && (
              <>
                {(
                  [
                    ['Construction Mix', dealPanelMixes.byConstructionM, 'ee-geo-mix-construction'],
                    ['Distance to Coast', dealPanelMixes.byCoastalBandM, 'ee-geo-mix-coastal'],
                    ['Property Age', dealPanelMixes.byYearBuiltM, 'ee-geo-mix-age'],
                    ['Occupancy', dealPanelMixes.byOccupancyM, 'ee-geo-mix-occupancy'],
                    ['Stories', dealPanelMixes.byStoriesM, 'ee-geo-mix-stories'],
                  ] as const
                ).map(([title, mapObj, testId]) => {
                  const rows = Object.entries(mapObj);
                  if (!rows.length) {
                    return (
                      <div key={title} className="ee-card" data-testid={testId}>
                        <div className="ee-section-label">{title}</div>
                        <div style={{ fontSize: 12, color: 'var(--ee-ink-500)', marginTop: 4 }}>Not provided</div>
                      </div>
                    );
                  }
                  const total = rows.reduce((a, [, v]) => a + v, 0) || 1;
                  return (
                    <div key={title} className="ee-card" data-testid={testId}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 6 }}>
                        <div className="ee-section-label">{title}</div>
                        <span style={{ fontSize: 10, color: 'var(--ee-ink-500)' }}>
                          {selectedGeo ? selectedGeo.name : 'Full programme'}
                        </span>
                      </div>
                      <div style={{ display: 'grid', gap: 5, fontSize: 11 }}>
                        {rows.map(([k, v]) => {
                          const pct = (v / total) * 100;
                          return (
                            <div key={k}>
                              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                                <span style={{ color: 'var(--ee-ink-700)' }}>{k}</span>
                                <span>
                                  <strong>{fmtMoneyM(v, v >= 10 ? 0 : 1)}</strong>{' '}
                                  <span style={{ color: 'var(--ee-ink-500)', fontSize: 10 }}>({pct.toFixed(0)}%)</span>
                                </span>
                              </div>
                              <div style={{ height: 5, background: 'var(--ee-ink-100)', borderRadius: 3, overflow: 'hidden', marginTop: 2 }}>
                                <div style={{ width: `${Math.max(2, pct)}%`, height: '100%', background: 'var(--ee-brand-500)' }} />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </>
            )}

            {subView === 'portfolio' && selectedGeo && portfolioGeoQ.data && (
              <>
                <div className="ee-card" data-testid="ee-geo-programmes-card">
                  <div className="ee-section-label">
                    Programmes in {portfolioGeoQ.data.name} ({portfolioGeoQ.data.programmeCount})
                  </div>
                  <div style={{ display: 'grid', gap: 6 }}>
                    {portfolioGeoQ.data.programmes.map((p) => (
                      <div
                        key={p.programmeId}
                        style={{
                          paddingBottom: 6,
                          borderBottom: '1px solid var(--ee-ink-100)',
                          fontSize: 11,
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 6 }}>
                          <button
                            type="button"
                            data-testid={`ee-geo-programme-${p.programmeId}`}
                            onClick={() => {
                              onSelectProgramme(p.programmeId);
                              setSubView('deal');
                              setDrawerTab('layers');
                            }}
                            style={{
                              background: 'none',
                              border: 'none',
                              padding: 0,
                              color: 'var(--ee-ink-900)',
                              cursor: 'pointer',
                              textAlign: 'left',
                              textDecoration: 'underline',
                              fontWeight: 700,
                              fontSize: 11,
                            }}
                          >
                            {p.cedentName}
                          </button>
                          <strong style={{ color: 'var(--ee-brand-700)' }}>{fmtMoneyM(p.tivM, 0)}</strong>
                        </div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: 'var(--ee-ink-500)', marginTop: 1 }}>
                          <span>{p.programmeName} · {p.perils.join(', ')}</span>
                          <span>{p.shareOfAreaPct.toFixed(1)}%</span>
                        </div>
                        <div style={{ height: 5, background: 'var(--ee-ink-100)', borderRadius: 3, overflow: 'hidden', margin: '4px 0' }}>
                          <div style={{ width: `${Math.max(2, p.shareOfAreaPct)}%`, height: '100%', background: 'var(--ee-brand-600)' }} />
                        </div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 3 }}>
                          <span className={statusBadgeClass(p.status)}>{p.status}</span>
                          <div style={{ display: 'flex', gap: 4 }}>
                            <button
                              type="button"
                              className="ee-btn"
                              style={{ fontSize: 10, padding: '1px 6px' }}
                              onClick={() => {
                                onSelectProgramme(p.programmeId);
                                setSubView('deal');
                                setDrawerTab('layers');
                              }}
                            >
                              Deal →
                            </button>
                            {onOpenStructure && (
                              <button
                                type="button"
                                className="ee-btn ee-btn-primary"
                                style={{ fontSize: 10, padding: '1px 6px' }}
                                onClick={() => onOpenStructure(p.programmeId)}
                              >
                                Studio
                              </button>
                            )}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Clickable visual attribute pivot bars for this clicked state/county */}
                {(
                  [
                    ['Construction Mix', portfolioGeoQ.data.byConstructionM, attrConstructions, setAttrConstructions, 'ee-geo-mix-construction'],
                    ['Distance to Coast', portfolioGeoQ.data.byCoastalBandM, attrCoastalBands, setAttrCoastalBands, 'ee-geo-mix-coastal'],
                    ['Property Age', portfolioGeoQ.data.byYearBuiltM, attrYearBuilt, setAttrYearBuilt, 'ee-geo-mix-age'],
                    ['Occupancy', portfolioGeoQ.data.byOccupancyM, attrOccupancies, setAttrOccupancies, 'ee-geo-mix-occupancy'],
                    ['Stories', portfolioGeoQ.data.byStoriesM, attrStories, setAttrStories, 'ee-geo-mix-stories'],
                  ] as const
                ).map(([title, mapObj, activeList, setter, testId]) => {
                  const rows = Object.entries(mapObj);
                  if (!rows.length) {
                    return (
                      <div key={title} className="ee-card" data-testid={testId}>
                        <div className="ee-section-label">{title}</div>
                        <div style={{ fontSize: 12, color: 'var(--ee-ink-500)', marginTop: 4 }}>Not provided</div>
                      </div>
                    );
                  }
                  const total = rows.reduce((a, [, v]) => a + v, 0) || 1;
                  return (
                    <div key={title} className="ee-card" data-testid={testId}>
                      <div className="ee-section-label">{title} (click bar to filter)</div>
                      <div style={{ display: 'grid', gap: 5, fontSize: 11 }}>
                        {rows.map(([k, v]) => {
                          const pct = (v / total) * 100;
                          const on = activeList.includes(k);
                          return (
                            <div
                              key={k}
                              onClick={() => setter((prev) => toggleInList(prev, k))}
                              style={{ cursor: 'pointer', padding: '2px 4px', borderRadius: 4, background: on ? 'var(--ee-brand-50)' : undefined }}
                            >
                              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                                <span style={{ fontWeight: on ? 700 : 500, color: on ? 'var(--ee-brand-700)' : 'var(--ee-ink-700)' }}>{k}</span>
                                <span><strong>{fmtMoneyM(v, v >= 10 ? 0 : 1)}</strong> <span style={{ color: 'var(--ee-ink-500)', fontSize: 10 }}>({pct.toFixed(0)}%)</span></span>
                              </div>
                              <div style={{ height: 5, background: 'var(--ee-ink-100)', borderRadius: 3, overflow: 'hidden', marginTop: 2 }}>
                                <div style={{ width: `${Math.max(2, pct)}%`, height: '100%', background: on ? '#0f766e' : 'var(--ee-brand-400)' }} />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </>
            )}

            {subView === 'portfolio' && portfolioQ.data?.byStatusM && (
              <div className="ee-card">
                <div className="ee-section-label">TIV by Deal Status</div>
                <div style={{ display: 'grid', gap: 4, fontSize: 11.5 }}>
                  {Object.entries(portfolioQ.data.byStatusM).map(([st, v]) => (
                    <div key={st} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span className={statusBadgeClass(st)}>{st}</span>
                      <strong>{fmtMoneyB(v / 1000, 2)}</strong>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}
