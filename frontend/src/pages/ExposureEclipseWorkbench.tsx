import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import {
  ExposureMap,
  SAFFIR_SIMPSON_COLORS,
  type ExposureMapMetric,
  type ExposureMapPoint,
  type HazardOverlayData,
  type HurricaneOverlayStorm,
} from '../components/ExposureMap';
import { ProgrammeBreadcrumb, type WorkflowTab } from '../components/ProgrammeBreadcrumb';
import '../styles/exposure-eclipse.css';
import type { ProgrammeDeal, ViewOfRisk } from '../types/contracts';
import { fmtMoneyB, fmtMoneyM, fmtNum, fmtPct, fmtRatioPct } from '../utils/format';

interface ExposureGeoRow extends ExposureMapPoint {
  buildingM: number;
  contentsM: number;
  biM: number;
  coastalBand: string;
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
  ertStatus: string;
  totalTivM: number;
  priorTivM: number | null;
  yoyTivChangePct: number | null;
  locationCount: number;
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
  constructionMix: Record<string, number>;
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
  totalLocations: number;
  byRegionPerilM: Record<string, number>;
  byPerilM: Record<string, number>;
  bySegmentM: Record<string, number>;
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
  count: number;
  storms: HurricaneOverlayStorm[];
  source: string;
}

interface WildfireOverlayResponse {
  live: boolean;
  source: string;
  perimeters: GeoJSON.FeatureCollection;
  affectedStates: { state: string; fireCount: number; acres: number }[];
  counts: { perimeters: number };
  notes: string[];
}

interface FloodOverlayResponse {
  live: boolean;
  minSeverity: string;
  source: string;
  alerts: GeoJSON.FeatureCollection;
  counts: { alerts: number };
  notes: string[];
}

const ALL_PERILS = ['WS', 'EQ', 'CS', 'WF', 'CY'];

function PayoutSweepChart({ sweep, currency }: { sweep: PushExposureResponse['payoutSweep']; currency: string }) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!ref.current || !sweep.length) return;
    const chart = echarts.init(ref.current);
    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      legend: { top: 2, textStyle: { color: '#475569', fontSize: 11 } },
      grid: { left: 54, right: 18, top: 30, bottom: 30 },
      xAxis: {
        type: 'category',
        data: sweep.map((s) => `${((s.damageRatio ?? 0) * 100).toFixed(1)}%`),
        axisLabel: { color: '#475569', fontSize: 10 },
        name: 'Damage Ratio',
        nameLocation: 'middle',
        nameGap: 20,
        nameTextStyle: { color: '#64748b', fontSize: 10 },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: '#475569', fontSize: 10, formatter: (v: number) => `${v}M` },
        splitLine: { lineStyle: { color: '#e2e8f0' } },
        name: `${currency} ($M)`,
        nameTextStyle: { color: '#64748b', fontSize: 10 },
      },
      series: [
        {
          name: 'Ceded Loss (Our Share)',
          type: 'line',
          smooth: true,
          data: sweep.map((s) => s.totalCededM),
          lineStyle: { color: '#173762', width: 2.5 },
          itemStyle: { color: '#173762' },
          areaStyle: { color: 'rgba(23, 55, 98, 0.14)' },
        },
        {
          name: 'Ground-Up Loss',
          type: 'line',
          smooth: true,
          data: sweep.map((s) => s.groundUpLossM),
          lineStyle: { color: '#d97706', width: 1.6, type: 'dashed' },
          itemStyle: { color: '#d97706' },
        },
      ],
    });
    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [sweep, currency]);

  return <div ref={ref} style={{ width: '100%', height: 210 }} />;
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

export function ExposureEclipseWorkbench({
  programmes,
  selectedProgId,
  onSelectProgramme,
  initialSubView = 'deal',
  onNavigateTab,
  onOpenStructure,
  onExitToRoaringLion,
}: {
  programmes: ProgrammeDeal[];
  selectedProgId: string;
  onSelectProgramme: (id: string) => void;
  initialSubView?: 'deal' | 'portfolio';
  onNavigateTab?: (tab: WorkflowTab) => void;
  onOpenStructure?: (programmeId: string) => void;
  onExitToRoaringLion?: () => void;
}) {
  const qc = useQueryClient();

  // Shell & panel layout state
  const [subView, setSubView] = useState<'deal' | 'portfolio'>(initialSubView);
  const [industryActive, setIndustryActive] = useState(false);
  const [industrySegment, setIndustrySegment] = useState<'BUNDLED' | 'RESIDENTIAL' | 'COMMERCIAL' | 'AUTO'>('BUNDLED');
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(true);
  const [drawerTab, setDrawerTab] = useState<'layers' | 'pivot' | 'ledger'>('layers');
  const [pivotGroupBy, setPivotGroupBy] = useState<'geo' | 'regionPeril' | 'coastal' | 'construction' | 'segment'>('geo');

  // Map toolbar controls (true Exposure Eclipse feature set)
  const [activePerils, setActivePerils] = useState<string[]>([]);
  const [metric, setMetric] = useState<ExposureMapMetric>('TIV');
  const [mapDisplay, setMapDisplay] = useState<'fill' | 'bars'>('fill');
  const [grainOverride, setGrainOverride] = useState<'auto' | 'state' | 'county'>('auto');
  const [yoyMode, setYoyMode] = useState(false);
  const [selectedGeo, setSelectedGeo] = useState<ExposureMapPoint | null>(null);

  // Overlays: Hurricanes, Hazard (Tornado/Hail), Live Wildfire, Live Flood
  const [hurrEnabled, setHurrEnabled] = useState(false);
  const [hurrMinCat, setHurrMinCat] = useState(1);
  const [selectedStormId, setSelectedStormId] = useState<string>('AL092022'); // Ian default
  const [activeHazard, setActiveHazard] = useState<'tornado' | 'hail' | null>(null);
  const [wildfireEnabled, setWildfireEnabled] = useState(false);
  const [floodEnabled, setFloodEnabled] = useState(false);
  const [floodMinSeverity, setFloodMinSeverity] = useState<'Minor' | 'Moderate' | 'Severe'>('Minor');

  // Deterministic push-through-layers controls
  const [mode, setMode] = useState<'PRESET' | 'WIND_CURVE' | 'DAMAGE_RATIO' | 'DIRECT_LOSS'>('PRESET');
  const [presetId, setPresetId] = useState<string>('');
  const [windMph, setWindMph] = useState<number>(145);
  const [damageRatioPct, setDamageRatioPct] = useState<number>(4.5);
  const [directLossM, setDirectLossM] = useState<number>(120);
  const [exposedFractionPct, setExposedFractionPct] = useState<number>(45);
  const [riskView, setRiskView] = useState<ViewOfRisk>('ADJUSTED');
  const [vendor, setVendor] = useState<string>('RMS');

  // Portfolio slice-and-dice filters (multi-select across ALL RoaringLion statuses, perils, regions, offices, cedents)
  const [portStatuses, setPortStatuses] = useState<string[]>(['BOUND']);
  const [portPerils, setPortPerils] = useState<string[]>([]);
  const [portRegions, setPortRegions] = useState<string[]>([]);
  const [portOffices, setPortOffices] = useState<string[]>([]);
  const [portCedent, setPortCedent] = useState<string>('');
  const [portSearch, setPortSearch] = useState<string>('');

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

  const portfolioQ = useQuery({
    queryKey: ['exposurePortfolio', portStatuses, portPerils, portRegions, portOffices, portCedent, portSearch],
    queryFn: () => {
      const qs = new URLSearchParams();
      qs.set('statuses', portStatuses.length ? portStatuses.join(',') : 'ALL');
      if (portPerils.length) qs.set('perils', portPerils.join(','));
      if (portRegions.length) qs.set('regions', portRegions.join(','));
      if (portOffices.length) qs.set('offices', portOffices.join(','));
      if (portCedent) qs.set('cedents', portCedent);
      if (portSearch.trim()) qs.set('search', portSearch.trim());
      return fetchJson<PortfolioExposureResponse>(`/api/exposure/portfolio?${qs.toString()}`);
    },
    enabled: subView === 'portfolio',
  });

  const industryQ = useQuery({
    queryKey: ['exposureIndustry', industrySegment],
    queryFn: () => fetchJson<IndustryExposureResponse>(`/api/exposure/industry?segment=${industrySegment}`),
    enabled: industryActive,
  });

  const hurricanesQ = useQuery({
    queryKey: ['exposureHurricanes', hurrMinCat],
    queryFn: () => fetchJson<HurricaneListResponse>(`/api/exposure/overlays/hurricanes?minCategory=${hurrMinCat}`),
    enabled: hurrEnabled,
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
    queryKey: ['exposureFlood', floodMinSeverity],
    queryFn: () => fetchJson<FloodOverlayResponse>(`/api/exposure/overlays/flood?minSeverity=${floodMinSeverity}`),
    enabled: floodEnabled,
  });

  const matchingPresets = useMemo(() => {
    const all = presetsQ.data ?? [];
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
  }, [selectedProgId]);

  useEffect(() => {
    if (resolvedPreset && resolvedPreset.presetId !== presetId) {
      setPresetId(resolvedPreset.presetId);
      setExposedFractionPct(Math.round(resolvedPreset.exposedFraction * 100));
    }
  }, [resolvedPreset, presetId]);

  const pushMut = useMutation({
    mutationFn: async (overrides?: {
      programmeId?: string;
      mode?: 'PRESET' | 'WIND_CURVE' | 'DAMAGE_RATIO' | 'DIRECT_LOSS';
      presetId?: string;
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
      const data = await postJson<PushExposureResponse>('/api/exposure/push-through-layers', {
        programmeId: targetProgId,
        mode: targetMode,
        presetId: targetMode === 'PRESET' ? targetPresetId || undefined : undefined,
        windMph: targetMode === 'WIND_CURVE' ? (overrides?.windMph ?? windMph) : undefined,
        damageRatio: targetMode === 'DAMAGE_RATIO' ? (overrides?.damageRatio ?? damageRatioPct / 100) : undefined,
        grossLossM: targetMode === 'DIRECT_LOSS' ? (overrides?.grossLossM ?? directLossM) : undefined,
        exposedFraction: targetFraction,
        view: riskView,
        includeSweep: true,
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

  const runCatModelMut = useMutation({
    mutationFn: () =>
      postJson<{ jobId: string; simSetId: string; linkedTotalTivM: number }>('/api/model-runs', {
        vendor,
        programmeId: selectedProgId,
        edmDatabaseName: detailQ.data?.edmDatabaseName ?? `EDM_${selectedProgId.toUpperCase()}`,
        numTrials: 25000,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['exposureDetail', selectedProgId] });
      qc.invalidateQueries({ queryKey: ['exposurePortfolio'] });
      qc.invalidateQueries({ queryKey: ['modelRuns'] });
      qc.invalidateQueries({ queryKey: ['dossier', selectedProgId] });
    },
  });

  // Auto-run deterministic push when switching client in deal view, keeping exposedFraction synced with UI
  useEffect(() => {
    if (subView === 'deal' && selectedProgId && detailQ.data?.programmeId === selectedProgId && resolvedPreset) {
      const presetChanged = resolvedPreset.presetId !== presetId;
      const effectiveFraction = presetChanged ? resolvedPreset.exposedFraction : exposedFractionPct / 100;
      pushMut.mutate({
        programmeId: selectedProgId,
        mode: 'PRESET',
        presetId: resolvedPreset.presetId,
        exposedFraction: effectiveFraction,
      });
    }
  }, [subView, selectedProgId, detailQ.data?.programmeId, resolvedPreset?.presetId]);

  const detail = detailQ.data?.programmeId === selectedProgId ? detailQ.data : undefined;
  const activeProgMeta = programmes.find((p) => p.programmeId === selectedProgId);
  const pushRes = pushResult?.programmeId === selectedProgId ? pushResult : null;
  const primaryScenario = pushRes?.scenarios?.[0];

  const selectedStorm: HurricaneOverlayStorm | null = useMemo(() => {
    if (!hurrEnabled || !hurricanesQ.data?.storms?.length) return null;
    return hurricanesQ.data.storms.find((s) => s.stormId === selectedStormId) ?? hurricanesQ.data.storms[0] ?? null;
  }, [hurrEnabled, hurricanesQ.data, selectedStormId]);

  // Available perils for PerilSelector
  const availablePerils = useMemo(() => {
    if (industryActive) return new Set(['WS']);
    if (subView === 'portfolio') return new Set(portfolioQ.data?.availablePerils ?? ALL_PERILS);
    return new Set(detail?.perils ?? []);
  }, [industryActive, subView, portfolioQ.data?.availablePerils, detail?.perils]);

  // Map points based on active scope (Industry vs Deal vs Portfolio) + PerilSelector filter
  const mapPoints: ExposureMapPoint[] = useMemo(() => {
    if (industryActive) {
      return industryQ.data?.mapFeatures ?? [];
    }
    const base: ExposureMapPoint[] =
      subView === 'portfolio'
        ? (portfolioQ.data?.mapFeatures ?? [])
        : (detail?.geographies ?? []).map((g) => ({
            ...g,
            yoyPct: detail?.yoyTivChangePct ?? null,
          }));
    if (!activePerils.length) return base;
    const set = new Set(activePerils);
    return base.filter((p) => {
      if (p.peril && set.has(p.peril)) return true;
      if (p.perils?.some((pe) => set.has(pe))) return true;
      return false;
    });
  }, [industryActive, industryQ.data, subView, portfolioQ.data, detail, activePerils]);

  // Compute overlay-exposed TIV strictly from real geographic overlap with the active programme.
  // Never fall back to a fabricated percentage of totalTivM when there is zero overlap.
  const activeOverlayImpact = useMemo(() => {
    if (!detail || subView !== 'deal' || industryActive) return null;
    const uniqueGeos = dedupGeoMaxTiv(detail.geographies);

    if (selectedStorm) {
      const rpSet = new Set(selectedStorm.regionPerils);
      let matchedTiv = 0;
      if (uniqueGeos.length > 0) {
        const hasSwaths = (selectedStorm.windSwaths?.features?.length ?? 0) > 0;
        for (const g of uniqueGeos) {
          const inSwath = hasSwaths && pointInFeatureCollection(g.lon, g.lat, selectedStorm.windSwaths);
          const inRp = Boolean(g.regionPeril && rpSet.has(g.regionPeril));
          if (inSwath || inRp) matchedTiv += g.tivM;
        }
      } else {
        matchedTiv = Object.entries(detail.granularTivM)
          .filter(([rp]) => rpSet.has(rp))
          .reduce((acc, [, v]) => acc + v, 0);
      }
      const hasOverlap = matchedTiv > 0;
      const exposedTivM = hasOverlap ? Math.min(detail.totalTivM, matchedTiv * 0.45) : 0;
      const frac = hasOverlap && detail.totalTivM > 0 ? Math.min(1, exposedTivM / detail.totalTivM) : 0;
      return {
        kind: 'HURRICANE' as const,
        hasOverlap,
        title: `Hurricane ${selectedStorm.name} (${selectedStorm.year}) · Cat ${selectedStorm.landfallCategory} (${selectedStorm.peakWindMph} mph)`,
        exposedTivM: Math.round(exposedTivM),
        exposedFraction: Number(frac.toFixed(4)),
        windMph: selectedStorm.peakWindMph,
        presetId: selectedStorm.presetId,
      };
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
      const exposedTivM = hasOverlap ? Math.min(detail.totalTivM, matchedTiv * 0.28) : 0;
      const frac = hasOverlap && detail.totalTivM > 0 ? Math.min(1, exposedTivM / detail.totalTivM) : 0;
      return {
        kind: 'WILDFIRE' as const,
        hasOverlap,
        title: `Wildfire Footprint (${wildfireQ.data.counts.perimeters} active perimeters)`,
        exposedTivM: Math.round(exposedTivM),
        exposedFraction: Number(frac.toFixed(4)),
        damageRatio: 0.045,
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
      const exposedTivM = hasOverlap ? Math.min(detail.totalTivM, matchedTiv * 0.22) : 0;
      const frac = hasOverlap && detail.totalTivM > 0 ? Math.min(1, exposedTivM / detail.totalTivM) : 0;
      return {
        kind: 'FLOOD' as const,
        hasOverlap,
        title: `Flood Alert Footprint (${floodQ.data.counts.alerts} ${floodMinSeverity}+ alerts)`,
        exposedTivM: Math.round(exposedTivM),
        exposedFraction: Number(frac.toFixed(4)),
        damageRatio: 0.03,
      };
    }
    return null;
  }, [detail, subView, industryActive, selectedStorm, wildfireEnabled, wildfireQ.data, floodEnabled, floodQ.data, floodMinSeverity]);

  const handlePushOverlayThroughLayers = () => {
    if (!activeOverlayImpact || !activeOverlayImpact.hasOverlap || !detail) return;
    setDrawerOpen(true);
    setDrawerTab('layers');
    const pct = Math.max(1, Math.round(activeOverlayImpact.exposedFraction * 100));
    setExposedFractionPct(pct);
    if (activeOverlayImpact.kind === 'HURRICANE') {
      setMode('WIND_CURVE');
      setWindMph(activeOverlayImpact.windMph);
      pushMut.mutate({
        programmeId: detail.programmeId,
        mode: 'WIND_CURVE',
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
        damageRatio: dr,
        exposedFraction: activeOverlayImpact.exposedFraction,
      });
    }
  };

  const handleExportCsv = () => {
    const rows = [
      ['Geography ID', 'Name', 'Region', 'TIV ($M)', 'Locations', 'Perils'],
      ...mapPoints.map((p) => [
        p.geographyId,
        `"${p.name.replace(/"/g, '""')}"`,
        p.region,
        String(p.tivM),
        String(p.locationCount ?? 0),
        (p.perils ?? (p.peril ? [p.peril] : [])).join('|'),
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
        : `exposure-eclipse-${selectedProgId}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const mapTitle = industryActive
    ? `Industry (US Windstorm · ${industrySegment})`
    : subView === 'portfolio'
      ? 'Portfolio Exposure Map (Across Book)'
      : detail
        ? `${detail.cedentName} — Exposure Footprint`
        : 'Exposure Footprint';

  const activeFilterCount =
    portPerils.length + portRegions.length + portOffices.length + (portCedent ? 1 : 0) + (portSearch.trim() ? 1 : 0);

  return (
    <div className="ee-workspace" data-testid="exposure-eclipse-workspace">
      {/* ────────────────── EXPOSURE ECLIPSE NAVY HEADER + BREADCRUMB ────────────────── */}
      <header className="ee-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          {onExitToRoaringLion && (
            <button
              type="button"
              className="ee-btn-header"
              onClick={onExitToRoaringLion}
              title="Return to RoaringLion main workspace"
            >
              ← RoaringLion
            </button>
          )}
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <div
              style={{
                width: 28,
                height: 28,
                borderRadius: 6,
                background: 'linear-gradient(135deg, #f5b301 0%, #d97706 100%)',
                color: '#0a1f3a',
                fontWeight: 800,
                fontSize: 12,
                display: 'grid',
                placeItems: 'center',
              }}
            >
              EE
            </div>
            <div>
              <div style={{ fontWeight: 700, fontSize: 14, letterSpacing: '0.01em', lineHeight: 1.15 }}>
                Exposure Eclipse <span style={{ fontWeight: 400, opacity: 0.72, fontSize: 12 }}>· Peril Vista</span>
              </div>
              <div style={{ fontSize: 10.5, opacity: 0.7 }}>
                {industryActive
                  ? 'Industry Exposure Layer (US Windstorm · 1,276 Counties)'
                  : subView === 'portfolio'
                    ? 'Portfolio Exposure Slice & Dice'
                    : detail
                      ? `${detail.cedentName} · ${detail.programmeName} (${detail.treatyYear})`
                      : 'Embedded Property Cat Exposure Workbench'}
              </div>
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          {onNavigateTab && (
            <ProgrammeBreadcrumb
              current="exposure"
              variant="ee"
              programmeId={selectedProgId}
              cedentName={detail?.cedentName ?? activeProgMeta?.cedentName}
              programmeName={detail?.programmeName ?? activeProgMeta?.programmeName}
              status={detail?.status ?? activeProgMeta?.status}
              onNavigate={onNavigateTab}
            />
          )}
          {onOpenStructure && selectedProgId && (
            <button
              type="button"
              className="ee-btn-header"
              onClick={() => onOpenStructure(selectedProgId)}
              style={{ background: '#f5b301', color: '#0a1f3a', borderColor: '#f5b301', fontWeight: 700 }}
            >
              Open Structure →
            </button>
          )}
        </div>
      </header>

      {/* ────────────────── 3-PANE EXPOSURE ECLIPSE SHELL ────────────────── */}
      <div className="ee-body">
        {/* LEFT SIDEBAR (full swap from RoaringLion sidebar) */}
        {!leftOpen ? (
          <div className="ee-collapsed-rail" style={{ borderRight: '1px solid var(--ee-ink-200)' }}>
            <button
              type="button"
              className="ee-collapsed-btn"
              onClick={() => setLeftOpen(true)}
              style={{ transform: 'rotate(180deg)' }}
              aria-label="Show Exposure Eclipse sidebar"
            >
              ▶ {subView === 'portfolio' ? 'Portfolio' : 'Programme'}
            </button>
          </div>
        ) : (
          <aside className="ee-left-rail" aria-label="Exposure Eclipse sidebar" data-testid="ee-left-sidebar">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="ee-section-label" style={{ margin: 0 }}>
                {subView === 'portfolio' ? 'Portfolio Slice & Dice' : 'Active Programme Scope'}
              </span>
              <button
                type="button"
                className="ee-btn"
                style={{ padding: '1px 6px', fontSize: 11 }}
                onClick={() => setLeftOpen(false)}
                aria-label="Collapse sidebar"
                title="Hide sidebar"
              >
                ◀
              </button>
            </div>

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
                  setDrawerTab('ledger');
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
                        <span className="ee-badge ee-badge-ok">{detail.ertStatus}</span>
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
                        <strong>{fmtNum(detail.locationCount, 0)}</strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Structure</span>
                        <strong>
                          {fmtMoneyM(detail.limitM, 0)} xs {fmtMoneyM(detail.attachmentM, 0)}
                        </strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>Layers / Signed</span>
                        <strong>
                          {detail.layers.length} · {fmtRatioPct(detail.signedLine, 1)}
                        </strong>
                        <span style={{ color: 'var(--ee-ink-500)' }}>EDM</span>
                        <code style={{ fontSize: 10.5, color: 'var(--ee-brand-700)', wordBreak: 'break-all' }}>
                          {detail.edmDatabaseName}
                        </code>
                      </div>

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

                    {/* Cat Model API Run & EDM Linkage */}
                    <div className="ee-card">
                      <div className="ee-section-label">Cat Model API &amp; EDM Link</div>
                      <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                        <select
                          className="ee-select"
                          value={vendor}
                          onChange={(e) => setVendor(e.target.value)}
                          aria-label="Cat model vendor"
                          style={{ flex: 1 }}
                        >
                          <option value="RMS">Moody&apos;s RMS IRP</option>
                          <option value="AIR">Verisk AIR Touchstone</option>
                          <option value="KCC">KCC RiskInsight</option>
                          <option value="OASIS">Oasis LMF</option>
                        </select>
                        <button
                          type="button"
                          className="ee-btn ee-btn-primary"
                          onClick={() => runCatModelMut.mutate()}
                          disabled={runCatModelMut.isPending}
                        >
                          {runCatModelMut.isPending ? 'Running…' : 'Run & Link'}
                        </button>
                      </div>
                      <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginTop: 6 }}>
                        Server: <strong>{detail.serverName}</strong>
                        {detail.linkedViaCatModelJob && (
                          <div style={{ color: 'var(--ee-ok-700)', marginTop: 2 }}>
                            Linked via <code>{detail.linkedViaCatModelJob}</code>
                          </div>
                        )}
                        {runCatModelMut.isSuccess && (
                          <div style={{ color: 'var(--ee-ok-700)', marginTop: 2 }}>
                            Linked {runCatModelMut.data.jobId} ({fmtMoneyM(runCatModelMut.data.linkedTotalTivM, 0)} TIV)
                          </div>
                        )}
                      </div>
                    </div>
                  </>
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
                      Status ({portStatuses.length ? portStatuses.length : 'All'})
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
                      >
                        All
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
                    {(portfolioQ.data?.availablePerils ?? ALL_PERILS).map((p) => (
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

                {(activeFilterCount > 0 || portStatuses.length > 0) && (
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
                    }}
                  >
                    Reset all portfolio filters
                  </button>
                )}

                {portfolioQ.data && (
                  <div className="ee-card" style={{ background: 'var(--ee-brand-50)', borderColor: 'var(--ee-brand-400)' }}>
                    <div style={{ fontSize: 11, color: 'var(--ee-brand-700)', fontWeight: 700 }}>
                      MATCHED BOOK SUMMARY
                    </div>
                    <div style={{ fontSize: 18, fontWeight: 800, color: 'var(--ee-ink-900)', marginTop: 2 }}>
                      {fmtMoneyB(portfolioQ.data.totalTivM / 1000, 2)}
                    </div>
                    <div style={{ fontSize: 11, color: 'var(--ee-ink-600)' }}>
                      {portfolioQ.data.programmeCount} programmes · {portfolioQ.data.cedentCount} cedents ·{' '}
                      {fmtNum(portfolioQ.data.totalLocations, 0)} locs
                    </div>
                  </div>
                )}
              </div>
            )}
          </aside>
        )}

        {/* ────────────────── CENTER MAP + BOTTOM WORKBENCH ────────────────── */}
        <section className="ee-center">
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

              {/* Hurricanes wind-field toggle & storm picker */}
              <button
                type="button"
                className={`ee-btn ${hurrEnabled ? 'ee-btn-amber' : ''}`}
                aria-pressed={hurrEnabled}
                onClick={() => setHurrEnabled((v) => !v)}
                style={{ padding: '3px 9px', fontSize: 11.5 }}
              >
                Hurricanes
              </button>
              {hurrEnabled && (
                <>
                  <select
                    className="ee-select"
                    value={selectedStorm?.stormId ?? selectedStormId}
                    onChange={(e) => setSelectedStormId(e.target.value)}
                    aria-label="Select hurricane wind field"
                    style={{ fontSize: 11.5, padding: '3px 6px' }}
                  >
                    {(hurricanesQ.data?.storms ?? []).map((s) => (
                      <option key={s.stormId} value={s.stormId}>
                        {s.name} ({s.year}) · Cat {s.landfallCategory} {s.landfallState}
                      </option>
                    ))}
                  </select>
                  <select
                    className="ee-select"
                    value={hurrMinCat}
                    onChange={(e) => setHurrMinCat(Number(e.target.value))}
                    aria-label="Minimum hurricane category"
                    style={{ fontSize: 11.5, padding: '3px 6px' }}
                  >
                    <option value={1}>≥ Cat 1</option>
                    <option value={3}>≥ Cat 3</option>
                    <option value={4}>≥ Cat 4</option>
                    <option value={5}>Cat 5</option>
                  </select>
                  <span
                    title="Saffir-Simpson wind scale"
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 2, fontSize: 10, color: 'var(--ee-ink-500)' }}
                  >
                    {[1, 2, 3, 4, 5].map((c) => (
                      <span
                        key={c}
                        style={{ width: 10, height: 7, borderRadius: 2, background: SAFFIR_SIMPSON_COLORS[c], display: 'inline-block' }}
                      />
                    ))}
                  </span>
                </>
              )}

              {/* Hazard Risk Overlays (Tornado / Hail) */}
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
                        ? { background: h === 'tornado' ? '#dc2626' : '#3730a3', borderColor: 'transparent', color: '#fff' }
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
                onClick={() => setWildfireEnabled((v) => !v)}
              >
                Wildfire (live)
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
                disabled={subView !== 'deal' || industryActive || detail?.yoyTivChangePct == null}
                onClick={() => setYoyMode((v) => !v)}
                style={{ padding: '3px 8px', fontSize: 11 }}
                title="Toggle Year-over-Year change view"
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
            </div>
          </div>

          {/* MAP STAGE */}
          <div className="ee-map-stage">
            {activeOverlayImpact && (
              <div className="ee-impact-bar" data-testid="ee-overlay-impact-bar">
                <div style={{ fontSize: 12 }}>
                  <strong>{activeOverlayImpact.title}</strong> ·{' '}
                  {activeOverlayImpact.hasOverlap ? (
                    <>
                      Estimated Exposed TIV:{' '}
                      <strong style={{ color: '#f5b301' }}>{fmtMoneyM(activeOverlayImpact.exposedTivM, 0)}</strong> (
                      {Math.round(activeOverlayImpact.exposedFraction * 100)}% of {detail?.cedentName})
                    </>
                  ) : (
                    <>
                      No geographic overlap with {detail?.cedentName} · Exposed TIV:{' '}
                      <strong style={{ color: '#cbd5e1' }}>$0.0m</strong> (0%)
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
              yoyMode={yoyMode}
              grainOverride={grainOverride}
              isIndustryMode={industryActive}
              hurricaneStorm={selectedStorm}
              hazardOverlay={activeHazard ? hazardQ.data ?? null : null}
              wildfireGeoJson={wildfireEnabled ? wildfireQ.data?.perimeters ?? null : null}
              floodGeoJson={floodEnabled ? floodQ.data?.alerts ?? null : null}
            />
          </div>

          {/* COLLAPSIBLE BOTTOM WORKBENCH (Layer Calc, Pivot, Client Ledger) */}
          <div className={`ee-bottom-drawer ${drawerOpen ? '' : 'collapsed'}`}>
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
              <div className="ee-drawer-body">
                {/* ── TAB 1: DETERMINISTIC LAYER CALC (DEAL SCOPE) ── */}
                {drawerTab === 'layers' && subView === 'deal' && detail && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    <div className="ee-kpi-strip">
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Total Client TIV</div>
                        <div className="ee-kpi-box-val">
                          {detail.totalTivM >= 1000 ? fmtMoneyB(detail.totalTivM / 1000, 2) : fmtMoneyM(detail.totalTivM, 1)}
                        </div>
                        <div className="ee-kpi-box-sub">
                          {detail.currency} · {fmtNum(detail.locationCount, 0)} locs
                        </div>
                      </div>
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Layer Structure ({detail.structure})</div>
                        <div className="ee-kpi-box-val">
                          {fmtMoneyM(detail.limitM, 0)} xs {fmtMoneyM(detail.attachmentM, 0)}
                        </div>
                        <div className="ee-kpi-box-sub">
                          Signed {fmtRatioPct(detail.signedLine, 1)} · {detail.layers.length} layers
                        </div>
                      </div>
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Ground-Up Loss</div>
                        <div className="ee-kpi-box-val">{pushRes ? fmtMoneyM(pushRes.groundUpLossM, 2) : '—'}</div>
                        <div className="ee-kpi-box-sub">
                          {pushRes
                            ? `DR ${fmtPct(pushRes.effectiveDamageRatio * 100, 2)} on ${fmtMoneyM(pushRes.exposedTivM, 0)}`
                            : 'Select footprint below'}
                        </div>
                      </div>
                      <div className="ee-kpi-box">
                        <div className="ee-kpi-box-label">Ceded Loss (Our Share)</div>
                        <div className="ee-kpi-box-val" style={{ color: 'var(--ee-brand-700)' }}>
                          {primaryScenario ? fmtMoneyM(primaryScenario.totalCededM, 2) : '—'}
                        </div>
                        <div className="ee-kpi-box-sub">
                          {pushRes?.deterministicTrace
                            ? `RIP ${fmtMoneyM(pushRes.deterministicTrace.totalRipDue, 2)} · Net ${fmtMoneyM(primaryScenario?.cedentNetLossM ?? 0, 1)}`
                            : 'Read-only · Does not modify CMS'}
                        </div>
                      </div>
                    </div>

                    {/* Controls row */}
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                      <div>
                        <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginBottom: 2 }}>Engine Mode</div>
                        <select
                          className="ee-select"
                          value={mode}
                          onChange={(e) => setMode(e.target.value as typeof mode)}
                        >
                          <option value="PRESET">Storm / Event Preset (PCS-Calibrated)</option>
                          <option value="WIND_CURVE">Custom Wind Speed (mph)</option>
                          <option value="DAMAGE_RATIO">Damage Ratio (% of Exposed TIV)</option>
                          <option value="DIRECT_LOSS">Direct Ground-Up Loss ($M)</option>
                        </select>
                      </div>

                      {mode === 'PRESET' && (
                        <div>
                          <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginBottom: 2 }}>Footprint Preset</div>
                          <select
                            className="ee-select"
                            value={resolvedPreset?.presetId ?? ''}
                            onChange={(e) => {
                              const nextId = e.target.value;
                              setPresetId(nextId);
                              const nextPreset = matchingPresets.find((p) => p.presetId === nextId);
                              if (nextPreset) {
                                setExposedFractionPct(Math.round(nextPreset.exposedFraction * 100));
                              }
                            }}
                            style={{ minWidth: 230 }}
                          >
                            {matchingPresets.map((p) => (
                              <option key={p.presetId} value={p.presetId}>
                                {p.name} ({p.category})
                              </option>
                            ))}
                          </select>
                        </div>
                      )}

                      {mode === 'WIND_CURVE' && (
                        <div>
                          <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginBottom: 2 }}>Wind (mph)</div>
                          <input
                            className="ee-input"
                            type="number"
                            min={40}
                            max={200}
                            value={windMph}
                            onChange={(e) => setWindMph(Number(e.target.value) || 0)}
                            style={{ width: 82 }}
                          />
                        </div>
                      )}

                      {mode === 'DAMAGE_RATIO' && (
                        <div>
                          <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginBottom: 2 }}>Damage Ratio (%)</div>
                          <input
                            className="ee-input"
                            type="number"
                            min={0.1}
                            max={100}
                            step={0.5}
                            value={damageRatioPct}
                            onChange={(e) => setDamageRatioPct(Number(e.target.value) || 0)}
                            style={{ width: 85 }}
                          />
                        </div>
                      )}

                      {mode === 'DIRECT_LOSS' && (
                        <div>
                          <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginBottom: 2 }}>Loss ($M)</div>
                          <input
                            className="ee-input"
                            type="number"
                            min={0}
                            step={5}
                            value={directLossM}
                            onChange={(e) => setDirectLossM(Number(e.target.value) || 0)}
                            style={{ width: 92 }}
                          />
                        </div>
                      )}

                      <div>
                        <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginBottom: 2 }}>Exposed TIV (%)</div>
                        <input
                          className="ee-input"
                          type="number"
                          min={1}
                          max={100}
                          value={exposedFractionPct}
                          onChange={(e) => setExposedFractionPct(Math.max(1, Math.min(100, Number(e.target.value) || 45)))}
                          style={{ width: 76 }}
                        />
                      </div>

                      <div>
                        <div style={{ fontSize: 10.5, color: 'var(--ee-ink-500)', marginBottom: 2 }}>View</div>
                        <select
                          className="ee-select"
                          value={riskView}
                          onChange={(e) => setRiskView(e.target.value as ViewOfRisk)}
                        >
                          <option value="ADJUSTED">ADJUSTED</option>
                          <option value="UNADJUSTED">UNADJUSTED</option>
                        </select>
                      </div>

                      <button
                        type="button"
                        className="ee-btn ee-btn-primary"
                        onClick={() => pushMut.mutate(undefined)}
                        disabled={pushMut.isPending}
                      >
                        {pushMut.isPending ? 'Evaluating…' : 'Push Through Client Layers'}
                      </button>
                    </div>

                    {pushRes && primaryScenario && (
                      <div style={{ display: 'grid', gridTemplateColumns: '1.25fr 1fr', gap: 14, alignItems: 'start' }}>
                        <div>
                          <div style={{ fontWeight: 700, fontSize: 11.5, color: 'var(--ee-brand-700)', marginBottom: 5 }}>
                            Layer-by-Layer Payout — {primaryScenario.label}
                          </div>
                          <table className="ee-table">
                            <thead>
                              <tr>
                                <th>Layer</th>
                                <th>Type</th>
                                <th className="num">Attach</th>
                                <th className="num">Limit</th>
                                <th className="num">Line</th>
                                <th className="num">Loss to Layer</th>
                                <th className="num">Ceded</th>
                                <th className="num">Status</th>
                              </tr>
                            </thead>
                            <tbody>
                              {primaryScenario.layers.map((l, i) => (
                                <tr key={l.layerId ?? i}>
                                  <td style={{ fontWeight: 600 }}>{l.name ?? l.layerCode}</td>
                                  <td style={{ color: 'var(--ee-ink-500)', fontSize: 11 }}>{l.layerType}</td>
                                  <td className="num">{fmtMoneyM(l.deductibleM, 1)}</td>
                                  <td className="num">{fmtMoneyM(l.limitM, 1)}</td>
                                  <td className="num">{fmtRatioPct(l.share, 1)}</td>
                                  <td className="num">{fmtMoneyM(l.lossToLayerM, 2)}</td>
                                  <td className="num" style={{ fontWeight: 700, color: 'var(--ee-brand-700)' }}>
                                    {fmtMoneyM(l.cededLossM, 2)}
                                  </td>
                                  <td className="num">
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
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>

                          <div style={{ marginTop: 7, fontSize: 11, color: 'var(--ee-ink-600)', display: 'grid', gap: 2 }}>
                            <div>
                              <strong>PCS Band ({pushRes.curveSetId}):</strong> P10 {fmtMoneyM(pushRes.lossBandM.p10, 1)} ·
                              P50 {fmtMoneyM(pushRes.lossBandM.p50, 1)} · Mean {fmtMoneyM(pushRes.lossBandM.mean, 1)} · P90{' '}
                              {fmtMoneyM(pushRes.lossBandM.p90, 1)}
                            </div>
                            {pushRes.deterministicTrace && (
                              <div>
                                <strong>RoaringLion Rust Trace:</strong> Ceded{' '}
                                {fmtMoneyM(pushRes.deterministicTrace.totalCeded, 2)} · RIP{' '}
                                {fmtMoneyM(pushRes.deterministicTrace.totalRipDue, 2)} · Manifest{' '}
                                <code>{pushRes.deterministicTrace.manifest.manifestId}</code>
                              </div>
                            )}
                          </div>
                        </div>

                        <div>
                          <div style={{ fontWeight: 700, fontSize: 11.5, color: 'var(--ee-brand-700)', marginBottom: 4 }}>
                            Damage-Ratio Payout Curve ({fmtMoneyM(pushRes.exposedTivM, 0)} Exposed TIV)
                          </div>
                          <PayoutSweepChart sweep={pushRes.payoutSweep} currency={pushRes.currency} />
                        </div>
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
                          ['coastal', 'Distance to Coast'],
                          ['construction', 'Construction'],
                          ['segment', 'Segment'],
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
                            <th>Geography</th>
                            <th>Region</th>
                            <th>Perils</th>
                            <th className="num">TIV ($M)</th>
                            <th className="num">Locations</th>
                            <th className="num">Client Mkt Share</th>
                          </tr>
                        </thead>
                        <tbody>
                          {mapPoints.slice(0, 50).map((p) => (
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
                      <table className="ee-table">
                        <thead>
                          <tr>
                            <th>Bucket</th>
                            <th className="num">TIV ($M)</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(
                            pivotGroupBy === 'regionPeril'
                              ? (subView === 'portfolio' ? portfolioQ.data?.byRegionPerilM : detail?.granularTivM) ?? {}
                              : pivotGroupBy === 'coastal'
                                ? detail?.distanceToCoastMix ?? {}
                                : pivotGroupBy === 'construction'
                                  ? detail?.constructionMix ?? {}
                                  : (subView === 'portfolio' ? portfolioQ.data?.bySegmentM : detail?.segmentTivM) ?? {},
                          ).map(([k, v]) => (
                            <tr key={k}>
                              <td style={{ fontWeight: 600 }}>{k}</td>
                              <td className="num">{fmtMoneyM(v, 1)}</td>
                            </tr>
                          ))}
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
                        <th>Cedent</th>
                        <th>Programme</th>
                        <th>Status</th>
                        <th>Office</th>
                        <th>EDM Database</th>
                        <th className="num">Total TIV ($M)</th>
                        <th className="num">Limit</th>
                        <th className="num">Signed</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {portfolioQ.data.clients.map((c) => (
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
          <aside className="ee-right-rail" aria-label="Geography detail panel">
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

            {selectedGeo ? (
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
                  <span style={{ color: 'var(--ee-ink-500)' }}>TIV</span>
                  <strong>{fmtMoneyM(selectedGeo.tivM, 1)}</strong>
                  <span style={{ color: 'var(--ee-ink-500)' }}>Locations</span>
                  <strong>{fmtNum(selectedGeo.locationCount ?? 0, 0)}</strong>
                  {selectedGeo.shareOfPortfolioPct != null && (
                    <>
                      <span style={{ color: 'var(--ee-ink-500)' }}>Share of Scope</span>
                      <strong>{selectedGeo.shareOfPortfolioPct.toFixed(1)}%</strong>
                    </>
                  )}
                  {selectedGeo.industryTivM != null && (
                    <>
                      <span style={{ color: 'var(--ee-ink-500)' }}>Industry TIV (US-WS)</span>
                      <strong>{fmtMoneyB(selectedGeo.industryTivM / 1000, 2)}</strong>
                    </>
                  )}
                  {selectedGeo.clientMarketSharePct != null && (
                    <>
                      <span style={{ color: 'var(--ee-ink-500)' }}>Client Market Share</span>
                      <strong>{selectedGeo.clientMarketSharePct.toFixed(2)}%</strong>
                    </>
                  )}
                </div>
              </div>
            ) : (
              <div className="ee-card" style={{ fontSize: 11.5, color: 'var(--ee-ink-500)' }}>
                Click any state, county, or zone on the map to inspect TIV, market share, and coastal breakdowns.
              </div>
            )}

            {subView === 'deal' && detail && (
              <>
                <div className="ee-card">
                  <div className="ee-section-label">Construction Mix</div>
                  <div style={{ display: 'grid', gap: 3, fontSize: 11.5 }}>
                    {Object.entries(detail.constructionMix).map(([k, v]) => (
                      <div key={k} style={{ display: 'flex', justifyContent: 'space-between' }}>
                        <span style={{ color: 'var(--ee-ink-600)' }}>{k}</span>
                        <strong>{fmtMoneyM(v, 0)}</strong>
                      </div>
                    ))}
                  </div>
                </div>
                <div className="ee-card">
                  <div className="ee-section-label">Distance to Coast</div>
                  <div style={{ display: 'grid', gap: 3, fontSize: 11.5 }}>
                    {Object.entries(detail.distanceToCoastMix).map(([k, v]) => (
                      <div key={k} style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                        <span style={{ color: 'var(--ee-ink-600)' }}>{k}</span>
                        <strong>{fmtMoneyM(v, 0)}</strong>
                      </div>
                    ))}
                  </div>
                </div>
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
