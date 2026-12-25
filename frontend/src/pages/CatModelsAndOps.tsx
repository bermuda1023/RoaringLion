// Unified Cat Modeling Workbench: Verisk AIR Touchstone v13, Touchstone Re (CLF), and Moody's RMS IRP.
// Architectural Note: When Moody's RMS IRP API documentation is wired in, it will reuse this exact
// 3-step Run Builder (auto-detected databases -> clickable portfolios -> context-aware peril options),
// Live AIR & RMS Jobs Monitor, and Structuring Studio LOSS_SOURCE Model Result Runs selector.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { CatModelingMethodology } from '../components/CatModelingMethodology';
import { CatModelRecipeWorkbench } from '../components/CatModelRecipeCard';
import { MasterCatalogCard } from '../components/MasterCatalogCard';
import { SortableTh } from '../components/SortableTh';
import type { ProgrammeDeal } from '../types/contracts';
import { fmtMoneyM, fmtPct, fmtRatioPct } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

const CANONICAL_EDM_BY_PROGRAMME: Record<string, string> = {
  'prog-farmers-us-27': 'EDM_FARMERS_2027_Q1',
  'prog-farmers-us-26': 'EDM_FARMERS_2026_Q1',
  'prog-pacific-eq-27': 'EDM_PACIFIC_EQ_2027',
};

export function resolveEdmDatabaseName(
  programmeId: string,
  eeProgrammes?: { programmeId?: string; edmDatabaseName?: string }[],
  existingJobs?: { programmeId?: string; edmDatabaseName?: string }[],
): string {
  const fromEe = eeProgrammes?.find((p) => p.programmeId === programmeId && p.edmDatabaseName)?.edmDatabaseName;
  if (fromEe) return fromEe;
  const fromJobs = existingJobs?.find((j) => j.programmeId === programmeId && j.edmDatabaseName)?.edmDatabaseName;
  if (fromJobs) return fromJobs;
  if (CANONICAL_EDM_BY_PROGRAMME[programmeId]) return CANONICAL_EDM_BY_PROGRAMME[programmeId];
  return '';
}

type CatEngine = 'AIR_TOUCHSTONE' | 'AIR_TOUCHSTONE_RE' | 'RMS_IRP';

interface DetectedPortfolio {
  portfolioNum: number;
  portfolioCode: string;
  name: string;
  lob?: string;
  tivM?: number;
  locationCount?: number;
  supportedPerils?: string[];
}

interface DetectedDatabase {
  dbName: string;
  vendorFormat: 'AIR_CEDE' | 'RMS_EDM';
  valuationDate: string;
  totalTivM: number;
  source: string;
  portfolios: DetectedPortfolio[];
}

interface DetectedAssetsResponse {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  cedeDatabases: DetectedDatabase[];
  rmsDatabases: DetectedDatabase[];
  rpxFiles: { filename: string; label: string; description?: string }[];
  clfFiles: { filename: string; label: string; perils?: string[] }[];
}

const PERIL_OPTIONS: { code: string; label: string }[] = [
  { code: 'WS', label: 'Hurricane / Wind' },
  { code: 'EQ', label: 'Earthquake' },
  { code: 'CS', label: 'Severe Thunderstorm' },
  { code: 'WF', label: 'Wildfire' },
  { code: 'FL', label: 'Flood' },
  { code: 'TR', label: 'Terrorism' },
];

const SUB_PERILS_BY_PERIL: Record<string, string[]> = {
  WS: ['STORM_SURGE', 'PRECIP_FLOOD'],
  EQ: ['FIRE_FOLLOWING', 'SPRINKLER_LEAKAGE', 'LIQUEFACTION', 'LANDSLIDE', 'TSUNAMI'],
  CS: ['TORNADO', 'HAIL', 'STRAIGHT_LINE_WINDS'],
  WF: ['SMOKE'],
  FL: ['INLAND_FLOOD', 'COASTAL_FLOOD'],
  TR: [],
};

const ALL_DEFAULT_SUB_PERILS: string[] = Object.values(SUB_PERILS_BY_PERIL).flat();

export function CatModelsAndOps({
  programmes = [],
  selectedProgId = '',
  onSelectProgramme,
  subView,
  onSubViewChange,
}: {
  programmes?: ProgrammeDeal[];
  selectedProgId?: string;
  onSelectProgramme?: (id: string) => void;
  onOpenStructure?: (id: string) => void;
  onOpenExposure?: (id: string) => void;
  subView?: 'workbench' | 'method' | null;
  onSubViewChange?: (next: 'workbench' | 'method') => void;
} = {}) {
  const qc = useQueryClient();
  const [localSubTab, setLocalSubTab] = useState<'workbench' | 'method'>(subView === 'method' ? 'method' : 'workbench');
  const activeSubTab: 'workbench' | 'method' = subView === 'method' || subView === 'workbench' ? subView : localSubTab;
  const setSubTab = (next: 'workbench' | 'method') => {
    setLocalSubTab(next);
    onSubViewChange?.(next);
  };

  // Guided Run Builder State
  const [engine, setEngine] = useState<CatEngine>('AIR_TOUCHSTONE');
  const [selectedDbName, setSelectedDbName] = useState('');
  const [selectedPortfolioNums, setSelectedPortfolioNums] = useState<number[]>([1]);
  // Per-portfolio RPX underlying coverage pairing (portfolioNum -> rpxFilename)
  const [rpxByPortfolio, setRpxByPortfolio] = useState<Record<number, string>>({});
  const [facInuring, setFacInuring] = useState<'INURE_BEFORE_TREATIES' | 'PARALLEL_FIRST_LEVEL' | 'NONE'>('INURE_BEFORE_TREATIES');
  const [selectedClf, setSelectedClf] = useState('');
  const [selectedPerils, setSelectedPerils] = useState<string[]>(['WS']);

  // Real Verisk Touchstone v13 / Touchstone Re per-peril options (all toggles ON by default per peril)
  const [catalogMode, setCatalogMode] = useState<'STANDARD' | 'WSST' | 'HISTORICAL'>('STANDARD');
  const [subPerils, setSubPerils] = useState<string[]>(ALL_DEFAULT_SUB_PERILS);
  const [surgeLeakagePct, setSurgeLeakagePct] = useState<number>(0);
  const [enableDemandSurge, setEnableDemandSurge] = useState(true);
  const [inducedSeismicity, setInducedSeismicity] = useState(true);
  const [timeDependentSeismicity, setTimeDependentSeismicity] = useState(true);
  const [onFloodplain, setOnFloodplain] = useState(true);
  const [offFloodplain, setOffFloodplain] = useState(true);
  const [multiYearAnalysis, setMultiYearAnalysis] = useState(false);

  // Advanced Touchstone toggles (hidden in collapsible drawer for non-cat modelers)
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [enableCorrelation, setEnableCorrelation] = useState(true);
  const [applyDisaggregation, setApplyDisaggregation] = useState(true);
  const [isNgm, setIsNgm] = useState(true);
  const [runExposureConcentration, setRunExposureConcentration] = useState(true);

  // Global Jobs Monitor filter + sort
  const [jobVendorFilter, setJobVendorFilter] = useState<'ALL' | 'AIR' | 'RMS'>('ALL');
  const [jobStatusFilter, setJobStatusFilter] = useState<'ALL' | 'ACTIVE' | 'COMPLETED'>('ALL');
  const [jobSort, setJobSort] = useState<TableSort | null>(null);
  const [invSort, setInvSort] = useState<TableSort | null>(null);
  const [launchNotice, setLaunchNotice] = useState<string | null>(null);

  // Collapsible bottom utility panels
  const [showBottomOps, setShowBottomOps] = useState(false);
  const [synthRp, setSynthRp] = useState('US-CA-WF');
  const [slipText, setSlipText] = useState('');

  const onJobSort = (column: string) => setJobSort((current) => toggleSort(current, column));
  const onInvSort = (column: string) => setInvSort((current) => toggleSort(current, column));

  const jobsQ = useQuery({
    queryKey: ['modelRuns'],
    queryFn: () => fetchJson<any[]>('/api/model-runs'),
    refetchInterval: 15000,
  });
  const assetsQ = useQuery({
    queryKey: ['detectedCatAssets', selectedProgId],
    queryFn: () =>
      fetchJson<DetectedAssetsResponse>(`/api/cat-models/programmes/${encodeURIComponent(selectedProgId)}/detected-assets`),
    enabled: Boolean(selectedProgId),
  });
  const invQ = useQuery({ queryKey: ['investors'], queryFn: () => fetchJson<any[]>('/api/fund-ops/investors') });
  const marksQ = useQuery({ queryKey: ['marks'], queryFn: () => fetchJson<any[]>('/api/market-marks') });

  const availableDbs: DetectedDatabase[] = useMemo(() => {
    if (!assetsQ.data) return [];
    const list = engine === 'RMS_IRP' ? assetsQ.data.rmsDatabases : assetsQ.data.cedeDatabases;
    return Array.isArray(list) ? list : [];
  }, [assetsQ.data, engine]);

  const activeDb = useMemo(
    () => availableDbs.find((d) => d.dbName === selectedDbName) ?? availableDbs[0] ?? null,
    [availableDbs, selectedDbName],
  );

  // Auto-select first detected database & portfolio whenever programme or engine changes
  useEffect(() => {
    if (engine === 'AIR_TOUCHSTONE_RE') {
      const firstClf = assetsQ.data?.clfFiles?.[0]?.filename ?? '';
      setSelectedClf(firstClf);
      return;
    }
    const firstDb = availableDbs[0];
    if (firstDb) {
      setSelectedDbName(firstDb.dbName);
      const firstPort = firstDb.portfolios?.[0]?.portfolioNum ?? 1;
      setSelectedPortfolioNums([firstPort]);
      setRpxByPortfolio({});
    } else {
      setSelectedDbName('');
      setSelectedPortfolioNums([1]);
    }
  }, [selectedProgId, engine, availableDbs, assetsQ.data?.clfFiles]);

  const toggleSubPeril = (code: string) => {
    setSubPerils((prev) => (prev.includes(code) ? prev.filter((x) => x !== code) : [...prev, code]));
  };

  const togglePeril = (code: string) => {
    setSelectedPerils((prev) => {
      if (prev.includes(code)) {
        return prev.length > 1 ? prev.filter((x) => x !== code) : prev;
      }
      return [...prev, code];
    });
  };

  const togglePortfolioNum = (num: number) => {
    setSelectedPortfolioNums((prev) => {
      if (prev.includes(num)) {
        return prev.length > 1 ? prev.filter((x) => x !== num) : prev;
      }
      return [...prev, num].sort((a, b) => a - b);
    });
  };

  const launchRunMut = useMutation({
    mutationFn: async () => {
      if (!selectedProgId) throw new Error('Select a client programme first.');
      if (engine === 'AIR_TOUCHSTONE_RE') {
        if (!selectedClf) throw new Error('No .clf Company Loss File detected for this client.');
        return postJson('/api/model-runs', {
          vendor: 'AIR',
          engine: 'AIR_TOUCHSTONE_RE',
          programmeId: selectedProgId,
          edmDatabaseName: selectedClf,
          modelVersion: 'v13.0',
          numTrials: 25000,
          perils: selectedPerils,
          fileKind: 'CLF',
          clfFilename: selectedClf,
          enableDemandSurge,
          timeDependentSeismicity,
          multiYearAnalysis,
        });
      }

      if (!activeDb) throw new Error('No exposure database detected for this client.');
      const vendor = engine === 'RMS_IRP' ? 'RMS' : 'AIR';
      const modelVersion = vendor === 'AIR' ? 'v13.0' : 'v23.0';

      // Group selected portfolios by their paired RPX file so each unique RPX pairing launches cleanly
      const groups = new Map<string, number[]>();
      for (const pNum of selectedPortfolioNums) {
        const rpx = engine === 'AIR_TOUCHSTONE' ? (rpxByPortfolio[pNum] || '') : '';
        const list = groups.get(rpx) ?? [];
        list.push(pNum);
        groups.set(rpx, list);
      }

      const allowedSubPerils = new Set(selectedPerils.flatMap((p) => SUB_PERILS_BY_PERIL[p] ?? []));
      const scopedSubPerils = subPerils.filter((sp) => allowedSubPerils.has(sp));

      const results = [];
      for (const [rpx, pNums] of groups.entries()) {
        const portCodes = pNums
          .map((n) => activeDb.portfolios.find((p) => p.portfolioNum === n)?.portfolioCode ?? `P${n}`)
          .join('+');
        const res = await postJson('/api/model-runs', {
          vendor,
          engine,
          programmeId: selectedProgId,
          edmDatabaseName: activeDb.dbName,
          modelVersion,
          numTrials: 25000,
          portfolioId: portCodes,
          portfolioNums: pNums,
          perils: selectedPerils,
          fileKind: vendor === 'AIR' ? (rpx ? 'CEDE_RPX' : 'CEDE') : 'RMS_EDM',
          catalogMode: selectedPerils.includes('WS') ? catalogMode : 'STANDARD',
          subPerils: scopedSubPerils,
          surgeLeakagePct: selectedPerils.includes('WS') ? surgeLeakagePct : 0,
          inducedSeismicity: selectedPerils.includes('EQ') ? inducedSeismicity : false,
          timeDependentSeismicity: selectedPerils.includes('EQ') ? timeDependentSeismicity : false,
          onFloodplain: selectedPerils.includes('FL') ? onFloodplain : true,
          offFloodplain: selectedPerils.includes('FL') ? offFloodplain : true,
          rpxFilename: rpx || null,
          facInuring,
          enableDemandSurge,
          enableCorrelation,
          applyDisaggregation,
          isNgm,
          runExposureConcentration,
        });
        results.push(res);
      }
      return results;
    },
    onSuccess: (res) => {
      const count = Array.isArray(res) ? res.length : 1;
      setLaunchNotice(
        `Launched ${count} ${engine === 'RMS_IRP' ? 'RMS' : engine === 'AIR_TOUCHSTONE_RE' ? 'Touchstone Re' : 'Touchstone v13'} job${count > 1 ? 's' : ''} and saved all peril/portfolio/RPX settings to this deal's modeling recipe.`,
      );
      qc.invalidateQueries({ queryKey: ['modelRuns'] });
      qc.invalidateQueries({ queryKey: ['simSets'] });
      qc.invalidateQueries({ queryKey: ['programmeModelRecipe', selectedProgId] });
      qc.invalidateQueries({ queryKey: ['exposureDetail', selectedProgId] });
      qc.invalidateQueries({ queryKey: ['structuringBreadcrumbs', selectedProgId] });
      qc.invalidateQueries({ queryKey: ['dossier', selectedProgId] });
    },
  });

  const synthMut = useMutation({
    mutationFn: () =>
      postJson<any>('/api/synthetic/generate', {
        name: `${synthRp} Synthetic Freq-Sev`,
        regionPerilKey: synthRp,
        numTrials: 20000,
        meanFrequency: 2.0,
        severityDist: 'LOGNORMAL',
        paramMu: 18,
        paramSigma: 24,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['simSets'] }),
  });

  const slipMut = useMutation({
    mutationFn: () => postJson<any>('/api/intake/parse-slip', { rawText: slipText }),
  });

  const filteredJobs = useMemo(() => {
    const raw = Array.isArray(jobsQ.data) ? jobsQ.data : [];
    return raw.filter((j) => {
      if (jobVendorFilter !== 'ALL' && String(j.vendor || '').toUpperCase() !== jobVendorFilter) return false;
      const st = String(j.status || '').toLowerCase();
      if (jobStatusFilter === 'ACTIVE' && st !== 'queued' && st !== 'running') return false;
      if (jobStatusFilter === 'COMPLETED' && st !== 'completed') return false;
      return true;
    });
  }, [jobsQ.data, jobVendorFilter, jobStatusFilter]);

  const jobs = sortBy(filteredJobs, jobSort, (j, column) => {
    switch (column) {
      case 'client':
        return j.cedentName || j.programmeId;
      case 'vendor':
        return `${j.vendor} ${j.modelVersion}`;
      case 'edm':
        return j.edmDatabaseName;
      case 'status':
        return j.status;
      case 'simset':
        return j.simSetId;
      default:
        return null;
    }
  });

  const activeJobsCount = useMemo(
    () => (Array.isArray(jobsQ.data) ? jobsQ.data : []).filter((j) => ['queued', 'running'].includes(String(j.status || '').toLowerCase())).length,
    [jobsQ.data],
  );

  const investors = sortBy(Array.isArray(invQ.data) ? invQ.data : [], invSort, (inv, column) => {
    switch (column) {
      case 'series':
        return inv.seriesId;
      case 'investor':
        return inv.investorName;
      case 'class':
        return inv.shareClass;
      case 'nav':
        return inv.navM;
      case 'pocket':
        return inv.trappedSidePocketM;
      default:
        return null;
    }
  });

  const hasPeril = (p: string) => selectedPerils.includes(p);

  return (
    <>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          marginBottom: 12,
          flexWrap: 'wrap',
        }}
      >
        <div className="tabs" role="tablist" aria-label="Cat Modeling sections" style={{ marginBottom: 0 }}>
          <button
            type="button"
            role="tab"
            aria-selected={activeSubTab === 'workbench'}
            className={`tab${activeSubTab === 'workbench' ? ' active' : ''}`}
            onClick={() => setSubTab('workbench')}
            data-testid="cat-modeling-tab-workbench"
          >
            Workbench
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeSubTab === 'method'}
            className={`tab${activeSubTab === 'method' ? ' active' : ''}`}
            onClick={() => setSubTab('method')}
            data-testid="cat-modeling-tab-method"
          >
            Method
          </button>
        </div>
        <button
          type="button"
          className={`method-side${activeSubTab === 'method' ? ' active' : ''}`}
          onClick={() => setSubTab(activeSubTab === 'method' ? 'workbench' : 'method')}
        >
          {activeSubTab === 'method' ? '← Back to Workbench' : 'Method'}
        </button>
      </div>

      {activeSubTab === 'method' ? (
        <CatModelingMethodology />
      ) : (
        <>
          {/* 1. GUIDED 3-STEP CAT MODELING RUN BUILDER (ZERO MANUAL TYPING) */}
          <div className="card" style={{ marginBottom: 14 }} data-testid="cat-model-launcher-card">
            <div className="card-title" style={{ flexWrap: 'wrap', gap: 10 }}>
              <span>Cat Modeling Run Builder</span>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                {programmes.length > 0 && onSelectProgramme && (
                  <select
                    value={selectedProgId}
                    onChange={(e) => {
                      setLaunchNotice(null);
                      if (e.target.value) onSelectProgramme(e.target.value);
                    }}
                    aria-label="Target programme for cat model run"
                    style={{ maxWidth: 260 }}
                  >
                    <option value="">Select a client programme…</option>
                    {programmes.map((p) => (
                      <option key={p.programmeId} value={p.programmeId}>
                        {p.cedentName} — {p.programmeName}
                      </option>
                    ))}
                  </select>
                )}
                <select
                  value={engine}
                  onChange={(e) => {
                    setLaunchNotice(null);
                    setEngine(e.target.value as CatEngine);
                  }}
                  aria-label="Cat modeling engine"
                >
                  <option value="AIR_TOUCHSTONE">Verisk AIR Touchstone v13 (CEDE)</option>
                  <option value="AIR_TOUCHSTONE_RE">Verisk AIR Touchstone Re v13 (CLF)</option>
                  <option value="RMS_IRP">Moody&apos;s RMS IRP (EDM)</option>
                </select>
                <button
                  type="button"
                  className="btn"
                  disabled={
                    !selectedProgId ||
                    launchRunMut.isPending ||
                    (engine === 'AIR_TOUCHSTONE_RE' ? !selectedClf : !activeDb || selectedPortfolioNums.length === 0)
                  }
                  onClick={() => {
                    setLaunchNotice(null);
                    launchRunMut.mutate();
                  }}
                  data-testid="launch-cat-model-btn"
                >
                  {launchRunMut.isPending ? 'Launching…' : 'Save Settings & Launch Run'}
                </button>
              </div>
            </div>

            {launchNotice && (
              <div className="success-banner" style={{ marginBottom: 10 }}>
                {launchNotice}
              </div>
            )}
            {launchRunMut.isError && (
              <div className="error-banner" style={{ marginBottom: 10 }}>
                {String((launchRunMut.error as Error).message)}
              </div>
            )}

            {!selectedProgId ? (
              <div style={{ fontSize: 12.5, color: 'var(--text-muted)', padding: '10px 0' }}>
                Select a client programme above to automatically load its detected CEDE / EDM databases, internal portfolios, and `.rpx` / `.clf` files.
              </div>
            ) : (
              <div style={{ display: 'grid', gap: 14 }}>
                {/* STEP 1: DETECTED FILES & PORTFOLIOS */}
                <div
                  style={{
                    padding: '12px 14px',
                    background: 'var(--surface-sunken)',
                    border: '1px solid var(--border)',
                    borderRadius: 8,
                  }}
                >
                  <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 8 }}>
                    1. Detected {engine === 'AIR_TOUCHSTONE_RE' ? 'Company Loss Files (.clf)' : engine === 'RMS_IRP' ? 'RMS EDM & Portfolios' : 'AIR CEDE Files, Portfolios & Underlying Coverage (.rpx)'}
                  </div>
                  {assetsQ.isLoading && (
                    <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>Loading detected client files…</div>
                  )}
                  {assetsQ.isError && (
                    <div className="error-banner" style={{ marginBottom: 8 }}>
                      Could not load detected files: {String((assetsQ.error as Error).message)}
                    </div>
                  )}

                  {engine === 'AIR_TOUCHSTONE_RE' ? (
                    <div style={{ display: 'grid', gap: 8 }}>
                      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                        {(assetsQ.data?.clfFiles ?? []).map((clf) => {
                          const active = selectedClf === clf.filename;
                          return (
                            <button
                              key={clf.filename}
                              type="button"
                              className="btn btn-ghost"
                              style={{
                                borderColor: active ? 'var(--teal)' : undefined,
                                color: active ? 'var(--teal)' : undefined,
                                fontWeight: active ? 700 : 500,
                              }}
                              onClick={() => setSelectedClf(clf.filename)}
                            >
                              {clf.filename}
                            </button>
                          );
                        })}
                      </div>
                      <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                        CLF files contain pre-baked loss results only (no location-level exposure). Exposure &amp; Map will automatically flag this deal as <strong>CLF Results-Only</strong> rather than showing $0 exposure.
                      </div>
                    </div>
                  ) : (
                    <>
                      {/* Detected CEDE / EDM list */}
                      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                        {availableDbs.map((db) => {
                          const active = activeDb?.dbName === db.dbName;
                          return (
                            <button
                              key={db.dbName}
                              type="button"
                              className="btn btn-ghost"
                              style={{
                                borderColor: active ? 'var(--teal)' : undefined,
                                color: active ? 'var(--teal)' : undefined,
                                fontWeight: active ? 700 : 500,
                                fontSize: 12,
                              }}
                              onClick={() => {
                                setSelectedDbName(db.dbName);
                                const firstP = db.portfolios?.[0]?.portfolioNum ?? 1;
                                setSelectedPortfolioNums([firstP]);
                                setRpxByPortfolio({});
                              }}
                            >
                              {db.dbName} · {db.portfolios.length} portfolio{db.portfolios.length === 1 ? '' : 's'}
                            </button>
                          );
                        })}
                      </div>

                      {/* Clickable Portfolios + Inline RPX Underlying Coverage Pairing */}
                      {activeDb && (
                        <div style={{ display: 'grid', gap: 6 }}>
                          {activeDb.portfolios.map((port) => {
                            const checked = selectedPortfolioNums.includes(port.portfolioNum);
                            const pairedRpx = rpxByPortfolio[port.portfolioNum] ?? '';
                            return (
                              <div
                                key={port.portfolioNum}
                                style={{
                                  display: 'flex',
                                  alignItems: 'center',
                                  justifyContent: 'space-between',
                                  gap: 10,
                                  flexWrap: 'wrap',
                                  padding: '7px 10px',
                                  borderRadius: 6,
                                  background: checked ? 'var(--surface)' : 'transparent',
                                  border: `1px solid ${checked ? 'var(--teal)' : 'var(--border)'}`,
                                }}
                              >
                                <label style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 12 }}>
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={() => togglePortfolioNum(port.portfolioNum)}
                                  />
                                  <span>
                                    <strong>Portfolio {port.portfolioNum}</strong> · {port.name}{' '}
                                    <span style={{ color: 'var(--text-muted)', fontFamily: 'var(--mono)', fontSize: 11 }}>
                                      ({port.portfolioCode})
                                    </span>
                                  </span>
                                </label>

                                {engine === 'AIR_TOUCHSTONE' && checked && (assetsQ.data?.rpxFiles?.length ?? 0) > 0 && (
                                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                    <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Underlying (.rpx):</span>
                                    <select
                                      value={pairedRpx}
                                      onChange={(e) =>
                                        setRpxByPortfolio((prev) => ({
                                          ...prev,
                                          [port.portfolioNum]: e.target.value,
                                        }))
                                      }
                                      aria-label={`Pair RPX underlying coverage for Portfolio ${port.portfolioNum}`}
                                      style={{ fontSize: 11.5, maxWidth: 250 }}
                                    >
                                      <option value="">None (Gross / No Inuring RPX)</option>
                                      {assetsQ.data!.rpxFiles.map((rpx) => (
                                        <option key={rpx.filename} value={rpx.filename}>
                                          {rpx.filename}
                                        </option>
                                      ))}
                                    </select>
                                    {pairedRpx && (
                                      <select
                                        value={facInuring}
                                        onChange={(e) =>
                                          setFacInuring(
                                            e.target.value as 'INURE_BEFORE_TREATIES' | 'PARALLEL_FIRST_LEVEL' | 'NONE',
                                          )
                                        }
                                        aria-label="Facultative inuring order"
                                        style={{ fontSize: 11.5 }}
                                        title="Touchstone FacultativeReinsuranceOptions: controls how facultative cessions inure relative to the RPX treaty"
                                      >
                                        <option value="INURE_BEFORE_TREATIES">Fac Inures Before RPX</option>
                                        <option value="PARALLEL_FIRST_LEVEL">Fac Parallel w/ 1st Level</option>
                                        <option value="NONE">No Fac Inuring</option>
                                      </select>
                                    )}
                                  </div>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </>
                  )}
                </div>

                {/* STEP 2: PERIL SELECTION & CONTEXT-AWARE TOUCHSTONE / RE OPTIONS */}
                <div
                  style={{
                    padding: '12px 14px',
                    background: 'var(--surface-sunken)',
                    border: '1px solid var(--border)',
                    borderRadius: 8,
                  }}
                >
                  <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 8 }}>
                    2. Select Peril(s) &amp; Model Options
                  </div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 12 }}>
                    {PERIL_OPTIONS.map((p) => {
                      const active = hasPeril(p.code);
                      return (
                        <button
                          key={p.code}
                          type="button"
                          className="btn btn-ghost"
                          style={{
                            padding: '4px 10px',
                            fontSize: 12,
                            borderColor: active ? 'var(--teal)' : undefined,
                            color: active ? 'var(--teal)' : undefined,
                            fontWeight: active ? 700 : 500,
                          }}
                          onClick={() => togglePeril(p.code)}
                        >
                          {p.label} ({p.code})
                        </button>
                      );
                    })}
                  </div>

                  {/* Context-aware options: Touchstone Re vs Touchstone DLA / RMS */}
                  {engine === 'AIR_TOUCHSTONE_RE' ? (
                    <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center', fontSize: 12 }}>
                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                        <input
                          type="checkbox"
                          checked={enableDemandSurge}
                          onChange={(e) => setEnableDemandSurge(e.target.checked)}
                        />
                        Demand Surge
                      </label>
                      <label
                        style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                        title="Touchstone Re IncludeIncreasedSeismicity option"
                      >
                        <input
                          type="checkbox"
                          checked={timeDependentSeismicity}
                          onChange={(e) => setTimeDependentSeismicity(e.target.checked)}
                        />
                        Include Increased Seismicity
                      </label>
                      <label
                        style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                        title="Touchstone Re MultiYearAnalysis for multi-year contracts & cat bonds"
                      >
                        <input
                          type="checkbox"
                          checked={multiYearAnalysis}
                          onChange={(e) => setMultiYearAnalysis(e.target.checked)}
                        />
                        Multi-Year Analysis
                      </label>
                    </div>
                  ) : (
                    <div style={{ display: 'grid', gap: 10, fontSize: 12 }}>
                      {/* Global Demand Surge */}
                      <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                        <label
                          style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                          title="Includes post-event labor and material cost inflation (Touchstone EnableDemandSurge)"
                        >
                          <input
                            type="checkbox"
                            checked={enableDemandSurge}
                            onChange={(e) => setEnableDemandSurge(e.target.checked)}
                          />
                          <strong>Demand Surge</strong> (Post-Event Inflation)
                        </label>
                      </div>

                      {/* HURRICANE OPTIONS */}
                      {hasPeril('WS') && (
                        <div style={{ padding: '8px 10px', background: 'var(--surface)', borderRadius: 6, border: '1px solid var(--border)' }}>
                          <div style={{ fontSize: 11.5, fontWeight: 700, marginBottom: 6 }}>Hurricane / Tropical Cyclone Options</div>
                          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                              <span>Catalog:</span>
                              <select
                                value={catalogMode}
                                onChange={(e) => setCatalogMode(e.target.value as 'STANDARD' | 'WSST' | 'HISTORICAL')}
                                title="Standard long-term catalog vs Warm Sea Surface Temperature (WSST) near-term hurricane activity"
                              >
                                <option value="STANDARD">Standard / Long-Term Catalog</option>
                                <option value="WSST">Warm Sea Surface Temp (WSST)</option>
                                <option value="HISTORICAL">Historical Events Only</option>
                              </select>
                            </label>
                            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                              <input
                                type="checkbox"
                                checked={subPerils.includes('STORM_SURGE')}
                                onChange={() => toggleSubPeril('STORM_SURGE')}
                              />
                              Include Storm Surge
                            </label>
                            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                              <input
                                type="checkbox"
                                checked={subPerils.includes('PRECIP_FLOOD')}
                                onChange={() => toggleSubPeril('PRECIP_FLOOD')}
                              />
                              Include Precipitation Flood
                            </label>
                            <label
                              style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                              title="Touchstone PerilImpactFactors: % of Storm Surge / Flood loss leaking into Wind coverage"
                            >
                              <span>Surge Leakage into Wind (%):</span>
                              <input
                                type="number"
                                min={0}
                                max={100}
                                step={5}
                                value={surgeLeakagePct}
                                onChange={(e) => setSurgeLeakagePct(Number(e.target.value) || 0)}
                                style={{ width: 64 }}
                              />
                            </label>
                          </div>
                        </div>
                      )}

                      {/* EARTHQUAKE OPTIONS */}
                      {hasPeril('EQ') && (
                        <div style={{ padding: '8px 10px', background: 'var(--surface)', borderRadius: 6, border: '1px solid var(--border)' }}>
                          <div style={{ fontSize: 11.5, fontWeight: 700, marginBottom: 6 }}>Earthquake Sub-Perils &amp; Seismicity</div>
                          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
                            {[
                              { code: 'FIRE_FOLLOWING', label: 'Fire Following' },
                              { code: 'SPRINKLER_LEAKAGE', label: 'Sprinkler Leakage' },
                              { code: 'LIQUEFACTION', label: 'Liquefaction' },
                              { code: 'LANDSLIDE', label: 'Landslide' },
                              { code: 'TSUNAMI', label: 'Tsunami' },
                            ].map((sp) => (
                              <label key={sp.code} style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <input
                                  type="checkbox"
                                  checked={subPerils.includes(sp.code)}
                                  onChange={() => toggleSubPeril(sp.code)}
                                />
                                {sp.label}
                              </label>
                            ))}
                            <label
                              style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                              title="Touchstone EarthquakeOptions.IsSeismicityEventEnabled"
                            >
                              <input
                                type="checkbox"
                                checked={timeDependentSeismicity}
                                onChange={(e) => setTimeDependentSeismicity(e.target.checked)}
                              />
                              Time-Dependent Seismicity
                            </label>
                            <label
                              style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                              title="Touchstone EarthquakeOptions.IsInducedEventsEnabled (man-made / fracking seismicity)"
                            >
                              <input
                                type="checkbox"
                                checked={inducedSeismicity}
                                onChange={(e) => setInducedSeismicity(e.target.checked)}
                              />
                              Induced Seismicity
                            </label>
                          </div>
                        </div>
                      )}

                      {/* SEVERE THUNDERSTORM OPTIONS */}
                      {hasPeril('CS') && (
                        <div style={{ padding: '8px 10px', background: 'var(--surface)', borderRadius: 6, border: '1px solid var(--border)' }}>
                          <div style={{ fontSize: 11.5, fontWeight: 700, marginBottom: 6 }}>Severe Thunderstorm (SCS) Sub-Perils</div>
                          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                            {[
                              { code: 'TORNADO', label: 'Tornado' },
                              { code: 'HAIL', label: 'Hail' },
                              { code: 'STRAIGHT_LINE_WINDS', label: 'Straight-Line Winds' },
                            ].map((sp) => (
                              <label key={sp.code} style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                                <input
                                  type="checkbox"
                                  checked={subPerils.includes(sp.code)}
                                  onChange={() => toggleSubPeril(sp.code)}
                                />
                                {sp.label}
                              </label>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* WILDFIRE OPTIONS */}
                      {hasPeril('WF') && (
                        <div style={{ padding: '8px 10px', background: 'var(--surface)', borderRadius: 6, border: '1px solid var(--border)' }}>
                          <div style={{ fontSize: 11.5, fontWeight: 700, marginBottom: 6 }}>Wildfire Sub-Perils</div>
                          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                            <input
                              type="checkbox"
                              checked={subPerils.includes('SMOKE')}
                              onChange={() => toggleSubPeril('SMOKE')}
                            />
                            Include Smoke Damage
                          </label>
                        </div>
                      )}

                      {/* FLOOD OPTIONS */}
                      {hasPeril('FL') && (
                        <div style={{ padding: '8px 10px', background: 'var(--surface)', borderRadius: 6, border: '1px solid var(--border)' }}>
                          <div style={{ fontSize: 11.5, fontWeight: 700, marginBottom: 6 }}>Flood Options</div>
                          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                              <input
                                type="checkbox"
                                checked={subPerils.includes('INLAND_FLOOD')}
                                onChange={() => toggleSubPeril('INLAND_FLOOD')}
                              />
                              Inland Flood
                            </label>
                            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                              <input
                                type="checkbox"
                                checked={subPerils.includes('COASTAL_FLOOD')}
                                onChange={() => toggleSubPeril('COASTAL_FLOOD')}
                              />
                              Coastal Flood
                            </label>
                            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                              <input
                                type="checkbox"
                                checked={onFloodplain}
                                onChange={(e) => setOnFloodplain(e.target.checked)}
                              />
                              On-Floodplain
                            </label>
                            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                              <input
                                type="checkbox"
                                checked={offFloodplain}
                                onChange={(e) => setOffFloodplain(e.target.checked)}
                              />
                              Off-Floodplain
                            </label>
                          </div>
                        </div>
                      )}

                      {/* COLLAPSIBLE ADVANCED SETTINGS */}
                      <div>
                        <button
                          type="button"
                          className="btn btn-ghost"
                          style={{ padding: '2px 8px', fontSize: 11, color: 'var(--text-muted)' }}
                          onClick={() => setShowAdvanced((v) => !v)}
                        >
                          {showAdvanced ? '▾ Hide' : '▸ Show'} Advanced Actuarial Settings (Defaults Recommended)
                        </button>
                        {showAdvanced && (
                          <div
                            style={{
                              marginTop: 8,
                              padding: '8px 10px',
                              background: 'var(--surface)',
                              borderRadius: 6,
                              border: '1px solid var(--border)',
                              display: 'flex',
                              gap: 14,
                              flexWrap: 'wrap',
                              fontSize: 11.5,
                            }}
                          >
                            <label
                              style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                              title="Touchstone EnableCorrelation: Secondary Uncertainty spatial & coverage correlation across locations. Keep ON for standard AIR runs."
                            >
                              <input
                                type="checkbox"
                                checked={enableCorrelation}
                                onChange={(e) => setEnableCorrelation(e.target.checked)}
                              />
                              Secondary Uncertainty Correlation
                            </label>
                            <label
                              style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                              title="Disaggregates aggregate / ZIP-level exposure to finer resolution"
                            >
                              <input
                                type="checkbox"
                                checked={applyDisaggregation}
                                onChange={(e) => setApplyDisaggregation(e.target.checked)}
                              />
                              Apply Disaggregation
                            </label>
                            <label
                              style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                              title="Touchstone Next-Gen Financial Model (IsNGM) engine"
                            >
                              <input
                                type="checkbox"
                                checked={isNgm}
                                onChange={(e) => setIsNgm(e.target.checked)}
                              />
                              Next-Gen Financial Engine (NGM)
                            </label>
                            {engine === 'AIR_TOUCHSTONE' && (
                              <label
                                style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}
                                title="Runs Touchstone Exposure Concentration (EC_ByLocation) to produce exact Net Exposed Limit (EXPLIM_NET) for Exposure & Map"
                              >
                                <input
                                  type="checkbox"
                                  checked={runExposureConcentration}
                                  onChange={(e) => setRunExposureConcentration(e.target.checked)}
                                />
                                Run Exposure Concentration (EC_ByLocation)
                              </label>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* 2. GLOBAL CAT MODEL JOBS MONITOR (AIR & RMS) — REPLACES EXPOSURE ECLIPSE BRIDGE */}
          <div className="card" style={{ marginBottom: 14 }} data-testid="global-cat-jobs-monitor">
            <div className="card-title" style={{ flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span>Live Cat Model Jobs Monitor · AIR &amp; RMS</span>
                <span className="badge" style={{ fontSize: 11 }}>
                  {activeJobsCount} active · {(jobsQ.data ?? []).length} total
                </span>
              </div>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                {(['ALL', 'AIR', 'RMS'] as const).map((v) => (
                  <button
                    key={v}
                    type="button"
                    className="btn btn-ghost"
                    style={{
                      padding: '2px 8px',
                      fontSize: 11,
                      borderColor: jobVendorFilter === v ? 'var(--teal)' : undefined,
                      color: jobVendorFilter === v ? 'var(--teal)' : undefined,
                    }}
                    onClick={() => setJobVendorFilter(v)}
                  >
                    {v === 'ALL' ? 'All Vendors' : v}
                  </button>
                ))}
                {(['ALL', 'ACTIVE', 'COMPLETED'] as const).map((st) => (
                  <button
                    key={st}
                    type="button"
                    className="btn btn-ghost"
                    style={{
                      padding: '2px 8px',
                      fontSize: 11,
                      borderColor: jobStatusFilter === st ? 'var(--teal)' : undefined,
                      color: jobStatusFilter === st ? 'var(--teal)' : undefined,
                    }}
                    onClick={() => setJobStatusFilter(st)}
                  >
                    {st === 'ALL' ? 'All Statuses' : st === 'ACTIVE' ? 'Running / Queued' : 'Completed'}
                  </button>
                ))}
              </div>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <SortableTh column="client" sort={jobSort} onSort={onJobSort}>Client / Deal</SortableTh>
                    <SortableTh column="vendor" sort={jobSort} onSort={onJobSort}>Engine</SortableTh>
                    <SortableTh column="edm" sort={jobSort} onSort={onJobSort}>CEDE / EDM / CLF &amp; Portfolio</SortableTh>
                    <th>Saved Settings</th>
                    <SortableTh column="status" sort={jobSort} onSort={onJobSort}>Status</SortableTh>
                    <SortableTh column="simset" sort={jobSort} onSort={onJobSort}>Output SimSet</SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {jobs.length === 0 && (
                    <tr>
                      <td colSpan={6} className="empty-cell">
                        No model runs match the current filter. Launch a run above to track AIR and RMS jobs here.
                      </td>
                    </tr>
                  )}
                  {jobs.map((j) => (
                    <tr key={j.jobId}>
                      <td style={{ fontWeight: 600 }}>{j.cedentName || j.programmeId}</td>
                      <td>
                        <span className="badge" style={{ fontSize: 10.5 }}>
                          {j.engine === 'AIR_TOUCHSTONE_RE'
                            ? 'Touchstone Re'
                            : j.vendor === 'AIR'
                              ? 'AIR Touchstone'
                              : j.vendor}{' '}
                          {j.modelVersion}
                        </span>
                      </td>
                      <td style={{ fontFamily: 'var(--mono)', fontSize: 11 }}>
                        <div>{j.edmDatabaseName}</div>
                        {j.portfolioId && j.portfolioId !== j.edmDatabaseName && (
                          <div style={{ color: 'var(--text-muted)', fontSize: 10.5 }}>Portfolio: {j.portfolioId}</div>
                        )}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                          {(j.settingsSummary ?? []).length > 0 ? (
                            (j.settingsSummary as string[]).map((pill) => (
                              <span key={pill} className="badge" style={{ fontSize: 10 }}>
                                {pill}
                              </span>
                            ))
                          ) : (
                            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Standard</span>
                          )}
                        </div>
                      </td>
                      <td>
                        <span className="pass">{j.status}</span>{' '}
                        <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>({j.mode})</span>
                      </td>
                      <td style={{ fontFamily: 'var(--mono)', color: 'var(--teal)', fontSize: 11 }}>
                        {j.simSetId || '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* 3. COLLAPSIBLE BOTTOM ADMIN & BOOK-WIDE TOOLS (MINIMIZED BY DEFAULT) */}
          <CatModelRecipeWorkbench
            programmes={programmes}
            selectedProgId={selectedProgId}
            onSelectProgramme={onSelectProgramme}
            showRecipe={true}
            showRevaluation={false}
            recipeDefaultCollapsed={true}
          />

          <MasterCatalogCard defaultCollapsed={true} />

          <CatModelRecipeWorkbench
            programmes={programmes}
            selectedProgId={selectedProgId}
            onSelectProgramme={onSelectProgramme}
            showRecipe={false}
            showRevaluation={true}
            revaluationDefaultCollapsed={true}
          />

          {/* Collapsible Fund Ops, Slip Intake & Dev Synthetic Utility */}
          <div className="card" style={{ marginBottom: 14 }}>
            <div className="card-title">
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => setShowBottomOps((v) => !v)}
                style={{ padding: '2px 8px', fontSize: 12, fontWeight: 700, border: 'none' }}
                aria-expanded={showBottomOps}
              >
                {showBottomOps ? '▾' : '▸'} Fund Operations, Slip Intake &amp; Synthetic Test Generator
              </button>
            </div>
            {showBottomOps && (
              <div className="grid-2" style={{ marginTop: 10 }}>
                <div>
                  <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 6 }}>Fund Operations · NAV &amp; Side Pockets</div>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <SortableTh column="series" sort={invSort} onSort={onInvSort}>Series</SortableTh>
                          <SortableTh column="investor" sort={invSort} onSort={onInvSort}>Investor</SortableTh>
                          <SortableTh column="class" sort={invSort} onSort={onInvSort}>Class</SortableTh>
                          <SortableTh column="nav" sort={invSort} onSort={onInvSort} className="num">NAV ($M)</SortableTh>
                          <SortableTh column="pocket" sort={invSort} onSort={onInvSort} className="num">Side Pocket</SortableTh>
                        </tr>
                      </thead>
                      <tbody>
                        {investors.map((inv) => (
                          <tr key={inv.seriesId}>
                            <td style={{ fontFamily: 'var(--mono)' }}>{inv.seriesId}</td>
                            <td>{inv.investorName}</td>
                            <td><span className="badge">{inv.shareClass}</span></td>
                            <td className="num">{fmtMoneyM(inv.navM, 1)}</td>
                            <td className="num">{fmtMoneyM(inv.trappedSidePocketM, 1)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <div style={{ marginTop: 8, fontSize: 11, color: 'var(--text-muted)' }}>
                    Market Marks: {marksQ.data?.map((m) => `${m.name} (${fmtPct(m.indicativeSpreadPct, 2)})`).join(' | ')}
                  </div>
                </div>

                <div style={{ display: 'grid', gap: 12 }}>
                  <div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                      <span style={{ fontSize: 12, fontWeight: 700 }}>Slip Intake</span>
                      <button className="btn" disabled={!slipText.trim() || slipMut.isPending} onClick={() => slipMut.mutate()}>
                        Extract Draft Terms
                      </button>
                    </div>
                    <textarea
                      value={slipText}
                      autoComplete="off"
                      placeholder="Paste slip wording"
                      onChange={(e) => setSlipText(e.target.value)}
                      rows={3}
                      style={{
                        width: '100%',
                        background: 'var(--surface-sunken)',
                        color: 'var(--text)',
                        border: '1px solid var(--border-strong)',
                        borderRadius: 6,
                        padding: 8,
                        fontSize: 12,
                      }}
                    />
                    {slipMut.data && (
                      <div style={{ marginTop: 8, padding: 8, background: 'var(--surface-sunken)', borderRadius: 6, fontSize: 12, color: 'var(--teal)' }}>
                        Extracted Draft: <strong>{slipMut.data.cedentName}</strong> · {fmtMoneyM(slipMut.data.limitM, 1)} xs {fmtMoneyM(slipMut.data.attachmentM, 1)} · ROL {fmtRatioPct(slipMut.data.rol, 1)} · {slipMut.data.hoursClause}h · {slipMut.data.regionPerils.join(', ')}
                      </div>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>Synthetic Freq-Sev Utility:</span>
                    <select
                      aria-label="Synthetic generator region-peril"
                      value={synthRp}
                      onChange={(e) => setSynthRp(e.target.value)}
                      style={{ width: 120 }}
                    >
                      {['US-CA-WF', 'US-FL-WS', 'US-MW-CS', 'US-CA-EQ', 'EU-DE-WS', 'JP-KANTO-EQ'].map((rp) => (
                        <option key={rp} value={rp}>{rp}</option>
                      ))}
                    </select>
                    <button className="btn btn-ghost" onClick={() => synthMut.mutate()}>
                      + Generate Synthetic SimSet
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </>
  );
}
