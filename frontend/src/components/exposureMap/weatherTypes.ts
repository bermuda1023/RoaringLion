export type ModelFamily =
  | 'official'
  | 'consensus'
  | 'ai'
  | 'gfs_det'
  | 'gefs_mean'
  | 'gefs_ens'
  | 'ecmwf_det'
  | 'ecmwf_mean'
  | 'ecmwf_ens'
  | 'regional'
  | 'cmc'
  | 'ukmet'
  | 'navgem'
  | 'baseline'
  | 'analysis'
  | 'other';

export interface WindGridCell {
  lat: number;
  lon: number;
  windKt: number;
  windDirDeg: number | null;
  sources?: number;
  confidence?: number;
  nearestObsKm?: number | null;
  distScore?: number;
  countScore?: number;
  agreementScore?: number;
  contributorSpreadKt?: number | null;
}

export interface WindModelFrame {
  hour: number;
  validTimeUtc: string;
  windKt: (number | null)[];
  windDirDeg: (number | null)[];
}

export interface WindModelGrid {
  model: 'gfs' | 'ecmwf' | string;
  stepDeg: number;
  validTimeUtc: string;
  rateLimited?: boolean;
  cells: { lat: number; lon: number }[];
  frames: WindModelFrame[];
}

export interface PointForecastResponse {
  lat: number;
  lon: number;
  fetchedAtUtc: string;
  forecasts: {
    model: string;
    validTimeUtc: string;
    windKt: number;
    windDirDeg: number | null;
    windGustKt: number | null;
  }[];
}

export interface DailyForecastResponse {
  lat: number;
  lon: number;
  timezone: string | null;
  fetchedAtUtc: string;
  models: {
    model: string;
    days: {
      date: string;
      weatherCode: number | null;
      tempMaxF: number | null;
      tempMinF: number | null;
      precipIn: number | null;
      windMaxKt: number | null;
      gustMaxKt: number | null;
      windDirDeg: number | null;
    }[];
  }[];
}

export interface ObservedWindFieldResponse {
  bbox: [number, number, number, number];
  stepDeg: number;
  cells: WindGridCell[];
  obsPool: {
    lat: number;
    lon: number;
    windKt: number;
    windDirDeg: number | null;
    source: string;
    stationId: string;
    observedAt: string;
    weight: number;
  }[];
  counts: { cells: number; obs: number };
}

export interface GTWOArea {
  basin: string;
  chancePct: number;
  chanceBucket: 'none' | 'low' | 'medium' | 'high' | string;
  label: string;
  description: string;
  ring: [number, number][];
  marker: [number, number] | null;
}

export interface GTWOResponse {
  basin: string;
  count: number;
  issuedNote: string | null;
  areas: GTWOArea[];
  notes: string[];
}

export interface ModelFix {
  hoursOut: number;
  lat: number;
  lon: number;
  windKt: number;
  pressureMb: number | null;
}

export interface ModelTrack {
  techId: string;
  label: string;
  family: ModelFamily;
  initCycle: string;
  fixes: ModelFix[];
}

export interface EnsembleEnvelope {
  membersUsed: number;
  ring: [number, number][];
  anchorHulls?: Record<string, { hoursOut: number; lat: number; lon: number }[]>;
}

export interface ModelTracksResponse {
  stormId: string;
  availableCycles: string[];
  trackCount: number;
  tracks: ModelTrack[];
  envelope: EnsembleEnvelope | null;
  aiEnvelope: EnsembleEnvelope | null;
}

export interface CountyStrikeProb {
  geoid: string;
  geographyId: string;
  name: string;
  stateUsps: string;
  centroidLat: number;
  centroidLon: number;
  strikeProbability: number;
  memberCount: number;
  ensembleTotal: number;
  maxIntensityKt: number;
}

export interface EnsembleRiskResponse {
  stormId: string;
  initCycle: string | null;
  ensembleTotal: number;
  thresholdNm: number;
  strikeByCounty: CountyStrikeProb[];
  intensityByLead: {
    hoursOut: number;
    memberCount: number;
    minKt: number;
    meanKt: number;
    maxKt: number;
    stdKt: number;
  }[];
}

export interface BuoyObs {
  stationId: string;
  lat: number;
  lon: number;
  windKt: number | null;
  windDirDeg: number | null;
  gustKt: number | null;
  waveHeightFt: number | null;
  pressureMb: number | null;
  observedAt: string;
}

export interface LandStationObs {
  stationId: string;
  name: string;
  lat: number;
  lon: number;
  windKt: number | null;
  windDirDeg: number | null;
  gustKt: number | null;
  pressureMb: number | null;
  tempF: number | null;
  observedAt: string;
}

export interface SSTPoint {
  lat: number;
  lon: number;
  tempC: number;
  favorableForIntensification: boolean;
}

export interface NHCWatchWarn {
  alertId: string;
  event: string;
  family: string;
  color: string;
  rank: number;
  headline: string;
  severity: string;
  areasAffected: string;
  geometry: GeoJSON.Geometry | null;
}

export interface JmaStormData {
  issuedAt: string;
  typhoonNumber: string;
  categoryJp: string;
  intensity: string | null;
  windMs: number | null;
  gustMs: number | null;
  gustKt: number | null;
  galeRanges: string[];
  stormRanges: string[];
  note: string;
  observed: [number, number][];
  fixes: {
    hoursOut: number;
    validTime: string;
    lat: number;
    lon: number;
    windKt: number | null;
    pressureMb: number | null;
    categoryEn: string;
  }[];
  circles: {
    kind: string;
    hoursOut: number;
    label: string;
    centerLon: number;
    centerLat: number;
    radiusM: number;
    ring: [number, number][];
  }[];
  paths: {
    kind: string;
    hoursOut: number;
    coordinates: [number, number][];
  }[];
}

export interface LiveStormBundle {
  storm: {
    stormId: string;
    name: string;
    classification: string;
    intensityKt: number;
    lat: number | null;
    lon: number | null;
    isLive: boolean;
    agency?: string;
    label?: string;
  };
  bbox: [number, number, number, number];
  forecastTrack: { lat: number; lon: number; windKt: number; hoursOut: number; validTime: string }[];
  priorTracks: { advisory: string; fixes: { lat: number; lon: number; windKt: number; hoursOut: number; validTime: string }[] }[];
  cone: [number, number][];
  windRadii: { windKt: number; ring: [number, number][] }[];
  peakSurge: { surgeRange: string; color: string; ring: [number, number][] }[];
  watchesWarnings: NHCWatchWarn[];
  alerts: { alertId: string; event: string; headline: string; severity: string; areasAffected: string; geometry: GeoJSON.Geometry | null }[];
  buoys: BuoyObs[];
  landStations: LandStationObs[];
  sst: SSTPoint[];
  sstSource: string;
  windMap: WindGridCell[];
  windMapMeta: { stepDeg: number; obsCount: number };
  jma?: JmaStormData;
  notes: string[];
}

export interface ShapeTivResponse {
  totalTivM: number;
  locationsInside: number;
  locationsEvaluated: number;
  countiesQueried: number;
  shapeAreaDeg2: number;
  maxAreaDeg2: number;
  currency: string;
  synthetic: boolean;
  byClient: { client: string; tivM: number; locations: number; programmeId?: string; programmeIds?: string[] }[];
  byProgramme?: { programmeId: string; programmeName: string; cedentName: string; tivM: number; locations: number }[];
  perPolygon: { index: number; label: string; areaDeg2: number; totalTivM: number; locationsInside: number }[];
  notes: string[];
}

export type WindMapMode =
  | 'observed'
  | 'gfs'
  | 'ecmwf'
  | 'diff-gfs'
  | 'diff-ecmwf'
  | 'diff-ec-gfs'
  | 'shear-gfs'
  | 'shear-ecmwf';

export type WindDiffKind = 'obs-gfs' | 'obs-ecmwf' | 'ec-gfs';

export interface WindDiffGridResponse {
  bbox: [number, number, number, number];
  kind: WindDiffKind | string;
  stepDeg: number;
  rateLimited?: boolean;
  cells: WindGridCell[];
  obsPool: ObservedWindFieldResponse['obsPool'];
  counts: { cells: number; obs: number };
}

export interface ImageryStatus {
  satellite: string | null;
  lightning: string | null;
  radar: string | null;
}
