import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { fetchJson, postJson, putJson } from '../api/client';
import type { ProgrammeDeal } from '../types/contracts';
import { fmtInt, fmtMoneyM, fmtPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { SortableTh } from './SortableTh';

interface EdmPortfolioItem {
  portfolioNum: number;
  portfolioCode: string;
  name: string;
  lob: string;
  region: string;
  tivM: number;
  locationCount: number;
  geocodingPct: number;
  supportedPerils: string[];
}

interface ExposureDatabaseOut {
  dbName: string;
  vendorFormat: 'RMS_EDM' | 'AIR_CEDE';
  cedentName: string;
  programmeId?: string | null;
  valuationDate: string;
  currency: string;
  totalTivM: number;
  totalLocations: number;
  portfolios: EdmPortfolioItem[];
  contentHash: string;
}

interface PerilPortfolioRunSpec {
  runId: string;
  perils: string[];
  vendor: string;
  edmDatabaseName: string;
  portfolioNums: number[];
  modelVersion: string;
  eventRateSet: 'LONG_TERM' | 'MEDIUM_TERM_WARM_SST' | 'NEAR_TERM_CLIMATE_CONDITIONED';
  demandSurge: boolean;
  stormSurge: boolean;
  secondaryUncertainty: boolean;
  lossAmplificationFactor: number;
  activeTivM: number;
  outputSimSetId?: string | null;
}

interface BoundModelSnapshot {
  lockedAt: string;
  programmeId: string;
  treatyYear: number;
  statusAtLock: string;
  recipeVersion: number;
  recipeHash: string;
  simSetId: string;
  graphHash: string;
  upliftHash: string;
  perilRuns: PerilPortfolioRunSpec[];
  perilExposureTivM: Record<string, number>;
  manifestId?: string | null;
}

interface ProgrammeModelRecipeOut {
  programmeId: string;
  recipeVersion: number;
  status: string;
  perilRuns: PerilPortfolioRunSpec[];
  perilExposureTivM: Record<string, number>;
  compositeSimSetId?: string | null;
  manifestId?: string | null;
  contentHash: string;
  boundSnapshot?: BoundModelSnapshot | null;
  lockedAt?: string | null;
}

interface BookRevaluationDealRow {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  status: string;
  vendor: string;
  matchedPerils: string[];
  edmDatabaseName: string;
  portfoliosUsed: string;
  fromVersion: string;
  toVersion: string;
  beforeElM: number;
  afterElM: number;
  deltaElM: number;
  deltaElPct: number;
  ourPremiumM: number;
  beforeLrPct?: number | null;
  afterLrPct?: number | null;
  shadowJobId?: string | null;
  shadowSimSetId?: string | null;
}

interface BookRevaluationResponse {
  vendor: string;
  targetPeril: string;
  toVersion: string;
  scope: string;
  currency?: string;
  campaignId?: string | null;
  branchId?: string | null;
  branchName?: string | null;
  jobsLaunched?: number;
  affectedDealsCount: number;
  totalDealsEvaluated: number;
  beforePortfolioElM: number;
  afterPortfolioElM: number;
  deltaPortfolioElM: number;
  deltaPortfolioElPct: number;
  beforeExpectedProfitM: number;
  afterExpectedProfitM: number;
  beforeOep100M: number;
  afterOep100M: number;
  beforeAep100M: number;
  afterAep100M: number;
  beforeTvar250M: number;
  afterTvar250M: number;
  deltaTvar250M: number;
  manifestId: string;
  deals: BookRevaluationDealRow[];
  note: string;
}

const PERIL_OPTIONS = ['WS', 'CS', 'EQ', 'WF', 'WT', 'FL', 'ALL'];

export function CatModelRecipeWorkbench({
  programmes,
  selectedProgId,
  onSelectProgramme,
  onOpenPortfolioCompare,
  showRecipe = true,
  showRevaluation = true,
  recipeDefaultCollapsed = false,
  revaluationDefaultCollapsed = false,
}: {
  programmes: ProgrammeDeal[];
  selectedProgId: string;
  onSelectProgramme?: (id: string) => void;
  onOpenPortfolioCompare?: (branchId?: string | null) => void;
  showRecipe?: boolean;
  showRevaluation?: boolean;
  recipeDefaultCollapsed?: boolean;
  revaluationDefaultCollapsed?: boolean;
}) {
  const qc = useQueryClient();
  const [recipeCollapsed, setRecipeCollapsed] = useState(recipeDefaultCollapsed);
  const [revalCollapsed, setRevalCollapsed] = useState(revaluationDefaultCollapsed);
  const edmsQ = useQuery({
    queryKey: ['catExposureDbs'],
    queryFn: () => fetchJson<ExposureDatabaseOut[]>('/api/cat-models/exposure-dbs'),
  });

  const recipeQ = useQuery({
    queryKey: ['programmeModelRecipe', selectedProgId],
    queryFn: () => fetchJson<ProgrammeModelRecipeOut>(`/api/programmes/${encodeURIComponent(selectedProgId)}/model-recipe`),
    enabled: Boolean(selectedProgId),
  });

  const [draftRuns, setDraftRuns] = useState<PerilPortfolioRunSpec[]>([]);
  const [recipeSort, setRecipeSort] = useState<TableSort | null>(null);
  const [revalSort, setRevalSort] = useState<TableSort | null>(null);
  const [recipeNotice, setRecipeNotice] = useState<string | null>(null);

  // Book-wide revaluation controls
  const [revalStudyName, setRevalStudyName] = useState('');
  const [revalVendor, setRevalVendor] = useState('ALL');
  const [revalPeril, setRevalPeril] = useState('WS');
  const [revalToVersion, setRevalToVersion] = useState('v24.0');
  const [revalRateSet, setRevalRateSet] = useState<string>('');
  const [revalScope, setRevalScope] = useState<'BOUND_ONLY' | 'BOUND_AND_PIPELINE'>('BOUND_ONLY');
  const [revalResult, setRevalResult] = useState<BookRevaluationResponse | null>(null);

  useEffect(() => {
    if (recipeQ.data) {
      setDraftRuns(recipeQ.data.perilRuns);
      setRecipeNotice(null);
    }
  }, [recipeQ.data?.programmeId, recipeQ.data?.recipeVersion]);

  const edms = edmsQ.data ?? [];
  const selectedProg = programmes.find((p) => p.programmeId === selectedProgId) ?? null;
  const activeEdmName =
    draftRuns[0]?.edmDatabaseName ?? edms.find((e) => e.programmeId === selectedProgId)?.dbName ?? '';
  const activeEdm = edms.find((e) => e.dbName === activeEdmName) ?? null;
  const { fmtMoneyM: fmtTivM } = moneyIn(activeEdm?.currency);

  const saveRecipeMut = useMutation({
    mutationFn: () =>
      putJson<ProgrammeModelRecipeOut>(
        `/api/programmes/${encodeURIComponent(selectedProgId)}/model-recipe`,
        { perilRuns: draftRuns },
      ),
    onSuccess: (res) => {
      qc.setQueryData(['programmeModelRecipe', selectedProgId], res);
      setRecipeNotice(`Saved modeling recipe v${res.recipeVersion} (hash #${res.contentHash.slice(0, 8)}).`);
    },
  });

  const executeRecipeMut = useMutation({
    mutationFn: async () => {
      await putJson<ProgrammeModelRecipeOut>(
        `/api/programmes/${encodeURIComponent(selectedProgId)}/model-recipe`,
        { perilRuns: draftRuns },
      );
      return postJson<ProgrammeModelRecipeOut>(
        `/api/programmes/${encodeURIComponent(selectedProgId)}/model-recipe/execute`,
        { attachToProgramme: true },
      );
    },
    onSuccess: (res) => {
      qc.setQueryData(['programmeModelRecipe', selectedProgId], res);
      qc.invalidateQueries({ queryKey: ['simSets'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['dagEval'] });
      qc.invalidateQueries({ queryKey: ['deal-analytics'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      setRecipeNotice(
        `Executed Peril × Portfolio recipe → attached composite YELT (${res.compositeSimSetId}) with lineage manifest ${res.manifestId ?? ''}.`,
      );
    },
  });

  const lockRecipeMut = useMutation({
    mutationFn: () =>
      postJson<ProgrammeModelRecipeOut>(
        `/api/programmes/${encodeURIComponent(selectedProgId)}/model-recipe/lock`,
        {},
      ),
    onSuccess: (res) => {
      qc.setQueryData(['programmeModelRecipe', selectedProgId], res);
      setRecipeNotice(`Locked immutable Bind Snapshot (#${res.contentHash.slice(0, 8)} · manifest ${res.manifestId ?? ''}).`);
    },
  });

  const revalMut = useMutation({
    mutationFn: () =>
      postJson<BookRevaluationResponse>('/api/cat-models/book-revaluation', {
        vendor: revalVendor,
        targetPeril: revalPeril,
        toVersion: revalToVersion,
        eventRateSetOverride: revalRateSet || null,
        scope: revalScope,
        studyName: revalStudyName.trim() || null,
        launchShadowJobs: true,
        saveAsBranch: true,
      }),
    onSuccess: (res) => {
      setRevalResult(res);
      qc.invalidateQueries({ queryKey: ['modelRuns'] });
      qc.invalidateQueries({ queryKey: ['branches'] });
      qc.invalidateQueries({ queryKey: ['portfolio', 'compare-options'] });
    },
  });

  const togglePortfolio = (runIdx: number, portNum: number) => {
    setDraftRuns((prev) =>
      prev.map((r, i) => {
        if (i !== runIdx) return r;
        const exists = r.portfolioNums.includes(portNum);
        const nextNums = exists
          ? r.portfolioNums.filter((n) => n !== portNum)
          : [...r.portfolioNums, portNum].sort((a, b) => a - b);
        return { ...r, portfolioNums: nextNums.length ? nextNums : [portNum] };
      }),
    );
  };

  const addPerilRun = () => {
    const fallbackDb = activeEdmName;
    setDraftRuns((prev) => [
      ...prev,
      {
        runId: `prun-${Math.random().toString(36).slice(2, 8)}`,
        perils: ['CS'],
        vendor: 'RMS',
        edmDatabaseName: fallbackDb,
        portfolioNums: [4],
        modelVersion: 'v23.0',
        eventRateSet: 'LONG_TERM',
        demandSurge: true,
        stormSurge: false,
        secondaryUncertainty: true,
        lossAmplificationFactor: 1.0,
        activeTivM: 0,
      },
    ]);
  };

  const recipe = recipeQ.data;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14, marginBottom: 14 }}>
      {/* 1. EDM / CEDE Multi-Portfolio x Peril Recipe & Bind Snapshot */}
      {showRecipe && (
      <div className="card" data-testid="cat-model-recipe-card">
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setRecipeCollapsed((v) => !v)}
              style={{ padding: '2px 8px', fontSize: 12, fontWeight: 700, border: 'none' }}
              aria-expanded={!recipeCollapsed}
            >
              {recipeCollapsed ? '▸' : '▾'} Saved Deal Modeling Recipe &amp; Bind Snapshot
            </button>
            {recipe && (
              <span
                className="badge"
                style={{
                  background: recipe.status === 'LOCKED_AT_BIND' ? 'var(--positive-bg)' : 'var(--surface-2)',
                  color: recipe.status === 'LOCKED_AT_BIND' ? 'var(--positive)' : 'var(--text-muted)',
                  fontWeight: 600,
                }}
                title="Automatically locks an immutable snapshot of EDM/CEDE portfolios and vendor settings when the deal binds."
              >
                {recipe.status === 'LOCKED_AT_BIND' ? `LOCKED AT BIND · v${recipe.recipeVersion}` : `DRAFT · v${recipe.recipeVersion}`}
              </span>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            {programmes.length > 0 && onSelectProgramme && (
              <select
                aria-label="Recipe target programme"
                value={selectedProgId}
                onChange={(e) => e.target.value && onSelectProgramme(e.target.value)}
                style={{ maxWidth: 240 }}
              >
                <option value="">Select programme…</option>
                {programmes.map((p) => (
                  <option key={p.programmeId} value={p.programmeId}>
                    {p.cedentName} — {p.programmeName} ({p.status})
                  </option>
                ))}
              </select>
            )}
            <button type="button" className="btn btn-ghost" disabled={!selectedProgId} onClick={addPerilRun}>
              + Add Peril Run
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={!selectedProgId || saveRecipeMut.isPending}
              onClick={() => saveRecipeMut.mutate()}
            >
              {saveRecipeMut.isPending ? 'Saving…' : 'Save Recipe'}
            </button>
            <button
              type="button"
              className="btn"
              disabled={!selectedProgId || executeRecipeMut.isPending || draftRuns.length === 0}
              onClick={() => executeRecipeMut.mutate()}
              title="Runs each peril against its selected EDM/CEDE portfolios & settings, records lineage breadcrumbs, and updates this deal's Simulation Set."
            >
              {executeRecipeMut.isPending ? 'Running Recipe…' : 'Execute Recipe → Deal YELT'}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={!selectedProgId || lockRecipeMut.isPending}
              onClick={() => lockRecipeMut.mutate()}
              title="Freeze an immutable Bind Snapshot of exact portfolios, model versions, and settings for future model-update reruns."
            >
              {lockRecipeMut.isPending ? 'Locking…' : 'Lock Bind Snapshot'}
            </button>
          </div>
        </div>

        {!recipeCollapsed && (
        <>
        <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginBottom: 10 }}>
          Map each peril (e.g. <strong>Portfolios 1, 2, 3 → WS Hurricane</strong> and <strong>Portfolio 4 → CS Severe Convective Storm</strong>, or one portfolio across all perils) along with vendor model version, SST rate set, demand surge, and storm surge. Bound deals freeze this exact breadcrumb trail so future model updates can replay the entire book repeatably.
        </div>

        {recipeNotice && <div className="success-banner" style={{ marginBottom: 10 }}>{recipeNotice}</div>}

        {!selectedProgId ? (
          <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '8px 0' }}>
            Select a programme above to inspect its EDM / CEDE internal portfolios and configure its peril modeling recipe.
          </div>
        ) : !activeEdm && draftRuns.length === 0 ? (
          <div data-testid="no-cat-exposure" style={{ fontSize: 12, color: 'var(--text-muted)', padding: '8px 0' }}>
            No exposure uploaded for this programme
          </div>
        ) : (
          <>
            {/* Internal Portfolios defined inside the EDM / CEDE file */}
            {activeEdm && (
              <div
                style={{
                  padding: 10,
                  borderRadius: 8,
                  background: 'var(--surface-2)',
                  border: '1px solid var(--border)',
                  marginBottom: 10,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, marginBottom: 6, fontSize: 11.5 }}>
                  <span>
                    Exposure Database: <strong className="mono">{activeEdm.dbName}</strong> ({activeEdm.vendorFormat === 'AIR_CEDE' ? 'Verisk CEDE / Seed' : "Moody's RMS EDM"}) · Valuation {activeEdm.valuationDate}
                  </span>
                  <span>
                    Total DB TIV: <strong>{fmtTivM(activeEdm.totalTivM, 0)}</strong> · Locations: <strong>{fmtInt(activeEdm.totalLocations)}</strong> · Hash <code>#{activeEdm.contentHash.slice(0, 8)}</code>
                  </span>
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 8 }}>
                  {activeEdm.portfolios.map((p) => (
                    <div
                      key={p.portfolioNum}
                      style={{
                        padding: '6px 8px',
                        borderRadius: 6,
                        background: 'var(--surface-1)',
                        border: '1px solid var(--border)',
                        fontSize: 11,
                      }}
                    >
                      <div style={{ fontWeight: 650, color: 'var(--text-strong)' }}>{p.name}</div>
                      <div style={{ color: 'var(--text-muted)', marginTop: 2 }}>
                        TIV <b>{fmtTivM(p.tivM, 0)}</b> · {fmtInt(p.locationCount)} locs · Geocoded {p.geocodingPct}%
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Per-Peril Portfolio & Settings Table */}
            <div className="table-wrap" style={{ marginBottom: 10 }}>
              <table className="dense-table">
                <thead>
                  <tr>
                    <SortableTh column="peril" sort={recipeSort} onSort={(column) => setRecipeSort((current) => toggleSort(current, column))}>Peril(s)</SortableTh>
                    <SortableTh column="vendor" sort={recipeSort} onSort={(column) => setRecipeSort((current) => toggleSort(current, column))}>Vendor &amp; Version</SortableTh>
                    <SortableTh column="edm" sort={recipeSort} onSort={(column) => setRecipeSort((current) => toggleSort(current, column))}>EDM / CEDE File</SortableTh>
                    <SortableTh column="ports" sort={recipeSort} onSort={(column) => setRecipeSort((current) => toggleSort(current, column))}>Selected Portfolios</SortableTh>
                    <SortableTh column="rate" sort={recipeSort} onSort={(column) => setRecipeSort((current) => toggleSort(current, column))}>Event Rate Set</SortableTh>
                    <SortableTh column="settings" sort={recipeSort} onSort={(column) => setRecipeSort((current) => toggleSort(current, column))}>Settings (DS / Surge / SecUnc)</SortableTh>
                    <SortableTh column="tiv" sort={recipeSort} onSort={(column) => setRecipeSort((current) => toggleSort(current, column))} className="num">Modeled TIV</SortableTh>
                    <SortableTh column="remove" sort={recipeSort} onSort={() => undefined} sortable={false} resizable={false}>{''}</SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {sortBy(draftRuns.map((run, idx) => ({ run, idx })), recipeSort, ({ run }, column) => {
                    if (column === 'peril') return run.perils[0] ?? '';
                    if (column === 'vendor') return `${run.vendor} ${run.modelVersion}`;
                    if (column === 'edm') return run.edmDatabaseName;
                    if (column === 'ports') return run.portfolioNums.join(',');
                    if (column === 'rate') return run.eventRateSet;
                    if (column === 'settings') return `${Number(run.demandSurge)}${Number(run.stormSurge)}${Number(run.secondaryUncertainty)}`;
                    if (column === 'tiv') return run.activeTivM;
                    return null;
                  }).map(({ run, idx }) => {
                    const rowEdm = edms.find((e) => e.dbName === run.edmDatabaseName) ?? activeEdm;
                    const ports = rowEdm?.portfolios ?? [];
                    const calcTiv = ports
                      .filter((p) => run.portfolioNums.includes(p.portfolioNum))
                      .reduce((s, p) => s + p.tivM, 0);
                    return (
                      <tr key={run.runId}>
                        <td>
                          <select
                            aria-label={`Run ${idx + 1} peril`}
                            value={run.perils[0] ?? 'WS'}
                            onChange={(e) =>
                              setDraftRuns((prev) =>
                                prev.map((r, i) => (i === idx ? { ...r, perils: [e.target.value] } : r)),
                              )
                            }
                          >
                            {PERIL_OPTIONS.map((po) => (
                              <option key={po} value={po}>
                                {po === 'ALL' ? 'ALL Perils' : po}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <div style={{ display: 'flex', gap: 4 }}>
                            <select
                              value={run.vendor}
                              onChange={(e) =>
                                setDraftRuns((prev) =>
                                  prev.map((r, i) =>
                                    i === idx
                                      ? {
                                          ...r,
                                          vendor: e.target.value,
                                          modelVersion: e.target.value === 'AIR' ? 'v11.0' : 'v23.0',
                                        }
                                      : r,
                                  ),
                                )
                              }
                              style={{ width: 72 }}
                            >
                              <option value="RMS">RMS</option>
                              <option value="AIR">AIR</option>
                              <option value="KCC">KCC</option>
                              <option value="OASIS">OASIS</option>
                            </select>
                            <input
                              value={run.modelVersion}
                              onChange={(e) =>
                                setDraftRuns((prev) =>
                                  prev.map((r, i) => (i === idx ? { ...r, modelVersion: e.target.value } : r)),
                                )
                              }
                              style={{ width: 64 }}
                              title="Vendor model version (e.g. v23.0, v24.0, v11.0, v12.0)"
                            />
                          </div>
                        </td>
                        <td>
                          <select
                            value={run.edmDatabaseName}
                            onChange={(e) =>
                              setDraftRuns((prev) =>
                                prev.map((r, i) => (i === idx ? { ...r, edmDatabaseName: e.target.value } : r)),
                              )
                            }
                            style={{ maxWidth: 195 }}
                          >
                            {edms.map((e) => (
                              <option key={e.dbName} value={e.dbName}>
                                {e.dbName}
                              </option>
                            ))}
                            {!edms.some((e) => e.dbName === run.edmDatabaseName) && (
                              <option value={run.edmDatabaseName}>{run.edmDatabaseName}</option>
                            )}
                          </select>
                        </td>
                        <td>
                          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                            {(ports.length ? ports.map((p) => p.portfolioNum) : [1, 2, 3, 4]).map((num) => {
                              const on = run.portfolioNums.includes(num);
                              const pMeta = ports.find((p) => p.portfolioNum === num);
                              return (
                                <button
                                  key={num}
                                  type="button"
                                  className={on ? 'btn' : 'btn btn-ghost'}
                                  style={{ padding: '2px 7px', fontSize: 10.5 }}
                                  title={pMeta ? `${pMeta.name} (${fmtTivM(pMeta.tivM, 0)})` : `Portfolio ${num}`}
                                  onClick={() => togglePortfolio(idx, num)}
                                >
                                  P{num}
                                </button>
                              );
                            })}
                          </div>
                        </td>
                        <td>
                          <select
                            value={run.eventRateSet}
                            onChange={(e) =>
                              setDraftRuns((prev) =>
                                prev.map((r, i) =>
                                  i === idx
                                    ? { ...r, eventRateSet: e.target.value as PerilPortfolioRunSpec['eventRateSet'] }
                                    : r,
                                ),
                              )
                            }
                            style={{ width: 155 }}
                          >
                            <option value="LONG_TERM">Long-Term Historical</option>
                            <option value="MEDIUM_TERM_WARM_SST">Medium-Term (Warm SST)</option>
                            <option value="NEAR_TERM_CLIMATE_CONDITIONED">Near-Term Climate</option>
                          </select>
                        </td>
                        <td>
                          <div style={{ display: 'flex', gap: 8, fontSize: 10.5, alignItems: 'center' }}>
                            <label title="Post-event Demand Surge / Loss Amplification">
                              <input
                                type="checkbox"
                                checked={run.demandSurge}
                                onChange={(e) =>
                                  setDraftRuns((prev) =>
                                    prev.map((r, i) => (i === idx ? { ...r, demandSurge: e.target.checked } : r)),
                                  )
                                }
                              />{' '}
                              DS
                            </label>
                            <label title="Coastal Storm Surge / Flood Leakage">
                              <input
                                type="checkbox"
                                checked={run.stormSurge}
                                onChange={(e) =>
                                  setDraftRuns((prev) =>
                                    prev.map((r, i) => (i === idx ? { ...r, stormSurge: e.target.checked } : r)),
                                  )
                                }
                              />{' '}
                              Surge
                            </label>
                            <label title="Secondary Uncertainty (Beta / Damage Dispersion)">
                              <input
                                type="checkbox"
                                checked={run.secondaryUncertainty}
                                onChange={(e) =>
                                  setDraftRuns((prev) =>
                                    prev.map((r, i) =>
                                      i === idx ? { ...r, secondaryUncertainty: e.target.checked } : r,
                                    ),
                                  )
                                }
                              />{' '}
                              SecUnc
                            </label>
                          </div>
                        </td>
                        <td className="num" style={{ fontWeight: 600 }}>
                          {fmtTivM(calcTiv || run.activeTivM, 0)}
                        </td>
                        <td>
                          {draftRuns.length > 1 && (
                            <button
                              type="button"
                              className="btn btn-ghost"
                              style={{ padding: '1px 6px', fontSize: 11 }}
                              onClick={() => setDraftRuns((prev) => prev.filter((_, i) => i !== idx))}
                            >
                              ×
                            </button>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {/* Bound Snapshot Breadcrumb Footer */}
            {recipe?.boundSnapshot && (
              <div
                style={{
                  fontSize: 11,
                  padding: '7px 10px',
                  borderRadius: 6,
                  background: 'var(--positive-bg)',
                  color: 'var(--positive)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 8,
                }}
              >
                <span>
                  <strong>Bound Snapshot Recorded</strong> ({selectedProg?.cedentName} · {recipe.boundSnapshot.statusAtLock}):{' '}
                  {recipe.boundSnapshot.perilRuns
                    .map((r) => `${r.perils.join('+')} → ${r.edmDatabaseName}[P${r.portfolioNums.join(',')}] (${r.vendor} ${r.modelVersion})`)
                    .join(' | ')}
                </span>
                <span className="mono">
                  Recipe #{recipe.boundSnapshot.recipeHash.slice(0, 8)} · SimSet {recipe.boundSnapshot.simSetId}
                </span>
              </div>
            )}
          </>
        )}
        </>
        )}
      </div>
      )}

      {/* 2. Portfolio-Wide Model-Update Impact Revaluation */}
      {showRevaluation && (
      <div className="card" data-testid="book-model-revaluation-card">
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 10 }}>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => setRevalCollapsed((v) => !v)}
            style={{ padding: '2px 8px', fontSize: 12, fontWeight: 700, border: 'none' }}
            aria-expanded={!revalCollapsed}
          >
            {revalCollapsed ? '▸' : '▾'} Portfolio-Wide Model Update Impact Rerun (Replay Saved Deal Settings)
          </button>
          {!revalCollapsed && (
          <button
            type="button"
            className="btn"
            disabled={revalMut.isPending}
            onClick={() => revalMut.mutate()}
          >
            {revalMut.isPending ? 'Replaying Portfolio…' : 'Rerun Portfolio on Updated Model'}
          </button>
          )}
        </div>
        {!revalCollapsed && (
        <>
        <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginBottom: 10 }}>
          Non-destructively launches shadow cat-model runs per affected deal (replacing only the selected peril’s loss runs while keeping historical as-bound pricing, other perils, and locked bind snapshots untouched), saves a What-If Portfolio Branch, and diffs full portfolio rollups (EL, Profit, 100yr OEP/AEP, 250yr TVaR).
        </div>

        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 10 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Study Name (optional)
            <input
              aria-label="Study Name"
              placeholder="Auto-named (e.g. AIR WS → v13.0)"
              value={revalStudyName}
              onChange={(e) => setRevalStudyName(e.target.value)}
              style={{ width: 205 }}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Vendor Filter
            <select value={revalVendor} onChange={(e) => setRevalVendor(e.target.value)} style={{ width: 125 }}>
              <option value="ALL">All Vendors</option>
              <option value="RMS">Moody&apos;s RMS</option>
              <option value="AIR">Verisk AIR</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Updated Peril
            <select value={revalPeril} onChange={(e) => setRevalPeril(e.target.value)} style={{ width: 125 }}>
              <option value="WS">WS (Hurricane)</option>
              <option value="CS">CS (SCS / Hail)</option>
              <option value="EQ">EQ (Earthquake)</option>
              <option value="WF">WF (Wildfire)</option>
              <option value="WT">WT (Winterstorm)</option>
              <option value="ALL">ALL Perils</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Target Model Version
            <select value={revalToVersion} onChange={(e) => setRevalToVersion(e.target.value)} style={{ width: 155 }}>
              <option value="v24.0">RMS / HD v24.0</option>
              <option value="v25.0">RMS / HD v25.0</option>
              <option value="v13.0">AIR Touchstone v13.0</option>
              <option value="v14.0">AIR Touchstone v14.0</option>
              <option value="v12.0">AIR Touchstone v12.0</option>
              <option value="v22.0">Prior v22.0 Backtest</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Rate Set Override
            <select value={revalRateSet} onChange={(e) => setRevalRateSet(e.target.value)} style={{ width: 185 }}>
              <option value="">Keep Recorded Deal Rate Set</option>
              <option value="MEDIUM_TERM_WARM_SST">Medium-Term (Warm SST)</option>
              <option value="NEAR_TERM_CLIMATE_CONDITIONED">Near-Term Climate</option>
              <option value="LONG_TERM">Long-Term Historical</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Book Scope
            <select
              value={revalScope}
              onChange={(e) => setRevalScope(e.target.value as 'BOUND_ONLY' | 'BOUND_AND_PIPELINE')}
              style={{ width: 155 }}
            >
              <option value="BOUND_ONLY">Bound Book Only</option>
              <option value="BOUND_AND_PIPELINE">Bound + Pipeline</option>
            </select>
          </label>
        </div>

        {revalMut.isError && (
          <div className="error-banner" style={{ marginBottom: 8 }}>
            {String((revalMut.error as Error).message)}
          </div>
        )}

        {revalResult && (() => {
          const revalCcy = revalResult.currency ?? 'USD';
          return (
          <div>
            <div
              data-testid="shadow-study-banner"
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 8,
                padding: '8px 12px',
                marginBottom: 10,
                borderRadius: 8,
                background: 'var(--surface-2)',
                border: '1px solid var(--border)',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 11.5 }}>
                <span className="badge status-bound">SHADOW STUDY · Official As-Bound Book Untouched</span>
                {(revalResult.jobsLaunched ?? 0) > 0 && (
                  <span className="badge" data-testid="shadow-jobs-count">
                    {revalResult.jobsLaunched} Shadow {revalResult.jobsLaunched === 1 ? 'Job' : 'Jobs'} Launched
                  </span>
                )}
                {revalResult.branchName && (
                  <span style={{ color: 'var(--text-strong)' }}>
                    What-If Portfolio Saved: <strong data-testid="shadow-branch-name">{revalResult.branchName}</strong>
                  </span>
                )}
              </div>
              {onOpenPortfolioCompare && revalResult.branchId && (
                <button
                  type="button"
                  className="btn"
                  data-testid="open-study-in-portfolio-compare"
                  onClick={() => onOpenPortfolioCompare(revalResult.branchId)}
                >
                  Compare Full EP Curves in Portfolio Returns →
                </button>
              )}
            </div>

            <div className="grid-kpi" style={{ marginBottom: 10 }}>
              <div className="kpi">
                <div className="kpi-label">Affected / Total Deals</div>
                <div className="kpi-val">
                  {revalResult.affectedDealsCount} / {revalResult.totalDealsEvaluated}
                </div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Portfolio EL Impact ({revalCcy})</div>
                <div className="kpi-val" style={{ color: revalResult.deltaPortfolioElM > 0 ? 'var(--warning)' : 'var(--positive)' }}>
                  {fmtMoneyM(revalResult.beforePortfolioElM, 2, { currency: revalCcy })} → {fmtMoneyM(revalResult.afterPortfolioElM, 2, { currency: revalCcy })} (
                  {fmtPct(revalResult.deltaPortfolioElPct, 1, { signed: true })})
                </div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Expected Net Profit ({revalCcy})</div>
                <div className="kpi-val">
                  {fmtMoneyM(revalResult.beforeExpectedProfitM, 2, { currency: revalCcy })} → {fmtMoneyM(revalResult.afterExpectedProfitM, 2, { currency: revalCcy })}
                </div>
              </div>
              <div className="kpi">
                <div className="kpi-label">1-in-250 AEP TVaR ({revalCcy})</div>
                <div className="kpi-val" style={{ color: revalResult.deltaTvar250M > 0 ? 'var(--negative)' : 'var(--positive)' }}>
                  {fmtMoneyM(revalResult.beforeTvar250M, 1, { currency: revalCcy })} → {fmtMoneyM(revalResult.afterTvar250M, 1, { currency: revalCcy })} (
                  {fmtMoneyM(revalResult.deltaTvar250M, 1, { signed: true, currency: revalCcy })})
                </div>
              </div>
            </div>

            {revalResult.deals.length > 0 && (
              <div className="table-wrap">
                <table className="dense-table">
                  <thead>
                    <tr>
                      <SortableTh column="deal" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))}>Deal</SortableTh>
                      <SortableTh column="edm" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))}>EDM / Portfolios Replayed</SortableTh>
                      <SortableTh column="shift" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))}>Model Shift</SortableTh>
                      <SortableTh column="job" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))}>Shadow Job</SortableTh>
                      <SortableTh column="before" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))} className="num">Before EL ({revalCcy})</SortableTh>
                      <SortableTh column="after" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))} className="num">After EL ({revalCcy})</SortableTh>
                      <SortableTh column="delta" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))} className="num">Δ EL ({revalCcy})</SortableTh>
                      <SortableTh column="lr" sort={revalSort} onSort={(column) => setRevalSort((current) => toggleSort(current, column))} className="num">Loss Ratio Shift</SortableTh>
                    </tr>
                  </thead>
                  <tbody>
                    {sortBy(revalResult.deals, revalSort, (d, column) => {
                      if (column === 'deal') return `${d.cedentName} ${d.programmeName}`;
                      if (column === 'edm') return `${d.edmDatabaseName} ${d.portfoliosUsed}`;
                      if (column === 'shift') return `${d.vendor} ${d.fromVersion} ${d.toVersion}`;
                      if (column === 'job') return d.shadowJobId ?? '';
                      if (column === 'before') return d.beforeElM;
                      if (column === 'after') return d.afterElM;
                      if (column === 'delta') return d.deltaElM;
                      if (column === 'lr') return d.afterLrPct != null && d.beforeLrPct != null ? d.afterLrPct - d.beforeLrPct : null;
                      return null;
                    }).slice(0, 15).map((d) => (
                      <tr key={d.programmeId}>
                        <td>
                          <strong>{d.cedentName}</strong> — {d.programmeName}
                        </td>
                        <td className="mono" style={{ fontSize: 10.5 }}>
                          {d.edmDatabaseName} [{d.portfoliosUsed}]
                        </td>
                        <td>
                          {d.vendor} {d.matchedPerils.join('+')} ({d.fromVersion} → <b>{d.toVersion}</b>)
                        </td>
                        <td className="mono" style={{ fontSize: 10.5 }}>
                          {d.shadowJobId ? <span className="badge">{d.shadowJobId}</span> : '—'}
                        </td>
                        <td className="num">{fmtMoneyM(d.beforeElM, 2, { currency: revalCcy })}</td>
                        <td className="num" style={{ fontWeight: 600 }}>{fmtMoneyM(d.afterElM, 2, { currency: revalCcy })}</td>
                        <td className="num" style={{ color: d.deltaElM > 0 ? 'var(--negative)' : 'var(--positive)' }}>
                          {fmtMoneyM(d.deltaElM, 2, { signed: true, currency: revalCcy })} ({fmtPct(d.deltaElPct, 1, { signed: true })})
                        </td>
                        <td className="num">
                          {d.beforeLrPct != null && d.afterLrPct != null
                            ? `${d.beforeLrPct.toFixed(1)}% → ${d.afterLrPct.toFixed(1)}%`
                            : '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div style={{ fontSize: 10.5, color: 'var(--text-muted)', marginTop: 6 }}>
              {revalResult.note} · Lineage Manifest: <code>{revalResult.manifestId}</code>
            </div>
          </div>
          );
        })()}
        </>
        )}
      </div>
      )}
    </div>
  );
}
