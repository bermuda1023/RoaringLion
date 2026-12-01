import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { ExposureMap, type ExposureMapPoint } from '../components/ExposureMap';
import type { ProgrammeDeal, ViewOfRisk } from '../types/contracts';
import { fmtMoneyB, fmtMoneyM, fmtNum, fmtPct, fmtRatioPct } from '../utils/format';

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
  geographies: (ExposureMapPoint & { buildingM: number; contentsM: number; biM: number; coastalBand: string })[];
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

function PayoutSweepChart({ sweep, currency }: { sweep: PushExposureResponse['payoutSweep']; currency: string }) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!ref.current || !sweep.length) return;
    const chart = echarts.init(ref.current);
    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      legend: {
        top: 4,
        textStyle: { color: '#94a3b8', fontSize: 11 },
      },
      grid: { left: 56, right: 20, top: 36, bottom: 34 },
      xAxis: {
        type: 'category',
        data: sweep.map((s) => `${((s.damageRatio ?? 0) * 100).toFixed(1)}%`),
        axisLabel: { color: '#94a3b8', fontSize: 10 },
        name: 'Damage Ratio',
        nameLocation: 'middle',
        nameGap: 22,
        nameTextStyle: { color: '#94a3b8', fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: '#94a3b8', fontSize: 10, formatter: (v: number) => `${v}M` },
        splitLine: { lineStyle: { color: 'rgba(148,163,184,0.12)' } },
        name: currency + ' ($M)',
        nameTextStyle: { color: '#94a3b8', fontSize: 10 },
      },
      series: [
        {
          name: 'Ceded Loss (Our Share)',
          type: 'line',
          smooth: true,
          data: sweep.map((s) => s.totalCededM),
          lineStyle: { color: '#d4a353', width: 2.5 },
          itemStyle: { color: '#d4a353' },
          areaStyle: { color: 'rgba(212, 163, 83, 0.16)' },
        },
        {
          name: 'Ground-Up Loss',
          type: 'line',
          smooth: true,
          data: sweep.map((s) => s.groundUpLossM),
          lineStyle: { color: '#38bdf8', width: 1.5, type: 'dashed' },
          itemStyle: { color: '#38bdf8' },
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

  return <div ref={ref} style={{ width: '100%', height: 240 }} />;
}

export function ExposureEclipseWorkbench({
  programmes,
  selectedProgId,
  onSelectProgramme,
  initialSubView = 'deal',
}: {
  programmes: ProgrammeDeal[];
  selectedProgId: string;
  onSelectProgramme: (id: string) => void;
  initialSubView?: 'deal' | 'portfolio';
}) {
  const qc = useQueryClient();
  const [subView, setSubView] = useState<'deal' | 'portfolio'>(initialSubView);
  const [mode, setMode] = useState<'PRESET' | 'WIND_CURVE' | 'DAMAGE_RATIO' | 'DIRECT_LOSS'>('PRESET');
  const [presetId, setPresetId] = useState<string>('');
  const [windMph, setWindMph] = useState<number>(145);
  const [damageRatioPct, setDamageRatioPct] = useState<number>(4.5);
  const [directLossM, setDirectLossM] = useState<number>(120);
  const [exposedFractionPct, setExposedFractionPct] = useState<number>(45);
  const [riskView, setRiskView] = useState<ViewOfRisk>('ADJUSTED');
  const [vendor, setVendor] = useState<string>('RMS');

  // Portfolio filters
  const [portStatuses, setPortStatuses] = useState<string>('BOUND');
  const [portPeril, setPortPeril] = useState<string>('ALL');
  const [portOffice, setPortOffice] = useState<string>('ALL');
  const [portSearch, setPortSearch] = useState<string>('');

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
    queryKey: ['exposurePortfolio', portStatuses, portPeril, portOffice, portSearch],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (portStatuses) qs.set('statuses', portStatuses);
      if (portPeril !== 'ALL') qs.set('peril', portPeril);
      if (portOffice !== 'ALL') qs.set('office', portOffice);
      if (portSearch.trim()) qs.set('search', portSearch.trim());
      return fetchJson<PortfolioExposureResponse>(`/api/exposure/portfolio?${qs.toString()}`);
    },
    enabled: subView === 'portfolio',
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

  // Scope deterministic layer results strictly to the currently selected programme & latest request
  const [pushResult, setPushResult] = useState<PushExposureResponse | null>(null);
  const runSeqRef = useRef(0);
  const selectedProgRef = useRef(selectedProgId);
  selectedProgRef.current = selectedProgId;

  useEffect(() => {
    setPushResult(null);
  }, [selectedProgId]);

  useEffect(() => {
    if (resolvedPreset && resolvedPreset.presetId !== presetId) {
      setPresetId(resolvedPreset.presetId);
      setExposedFractionPct(Math.round(resolvedPreset.exposedFraction * 100));
    }
  }, [resolvedPreset, presetId]);

  const pushMut = useMutation({
    mutationFn: async (overrides?: { programmeId?: string; presetId?: string; exposedFraction?: number }) => {
      const seq = ++runSeqRef.current;
      const targetProgId = overrides?.programmeId ?? selectedProgId;
      const targetPresetId = overrides?.presetId ?? resolvedPreset?.presetId;
      const targetFraction = overrides?.exposedFraction ?? exposedFractionPct / 100;
      const data = await postJson<PushExposureResponse>('/api/exposure/push-through-layers', {
        programmeId: targetProgId,
        mode,
        presetId: mode === 'PRESET' ? targetPresetId || undefined : undefined,
        windMph: mode === 'WIND_CURVE' ? windMph : undefined,
        damageRatio: mode === 'DAMAGE_RATIO' ? damageRatioPct / 100 : undefined,
        grossLossM: mode === 'DIRECT_LOSS' ? directLossM : undefined,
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
        presetId: resolvedPreset.presetId,
        exposedFraction: effectiveFraction,
      });
    }
  }, [subView, selectedProgId, detailQ.data?.programmeId, resolvedPreset?.presetId]);

  const detail = detailQ.data?.programmeId === selectedProgId ? detailQ.data : undefined;
  const pushRes = pushResult?.programmeId === selectedProgId ? pushResult : null;
  const primaryScenario = pushRes?.scenarios?.[0];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Top mode switcher: Deal vs Portfolio Exposure */}
      <div className="card" style={{ padding: '10px 14px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <div style={{ display: 'flex', gap: 8 }}>
            <button
              type="button"
              className={`btn ${subView === 'deal' ? '' : 'btn-ghost'}`}
              onClick={() => setSubView('deal')}
            >
              Deal Exposure &amp; Layer Calc
            </button>
            <button
              type="button"
              className={`btn ${subView === 'portfolio' ? '' : 'btn-ghost'}`}
              onClick={() => setSubView('portfolio')}
            >
              Portfolio Exposure View
            </button>
          </div>

          {subView === 'deal' && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <label style={{ fontSize: 12, color: 'var(--text-muted)' }}>Client / Programme:</label>
              <select
                value={selectedProgId}
                onChange={(e) => onSelectProgramme(e.target.value)}
                style={{ minWidth: 280 }}
                aria-label="Select client programme"
              >
                {programmes.map((p) => (
                  <option key={p.programmeId} value={p.programmeId}>
                    {p.cedentName} — {p.programmeName} ({p.treatyYear} · {p.status})
                  </option>
                ))}
              </select>
            </div>
          )}
        </div>
      </div>

      {/* ────────────────── DEAL EXPOSURE & DETERMINISTIC LAYER CALC ────────────────── */}
      {subView === 'deal' && detail && (
        <>
          {/* KPI strip */}
          <div className="kpi-grid">
            <div className="kpi">
              <div className="kpi-label">Total Client TIV (Max Across Perils)</div>
              <div className="kpi-value">
                {detail.totalTivM >= 1000 ? fmtMoneyB(detail.totalTivM / 1000, 2) : fmtMoneyM(detail.totalTivM, 1)}
              </div>
              <div className="kpi-sub">
                {detail.currency} · {fmtNum(detail.locationCount, 0)} locations
                {detail.yoyTivChangePct !== null ? ` · YoY ${detail.yoyTivChangePct >= 0 ? '+' : ''}${detail.yoyTivChangePct.toFixed(1)}%` : ''}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Layer Structure ({detail.structure})</div>
              <div className="kpi-value">
                {fmtMoneyM(detail.limitM, 0)} xs {fmtMoneyM(detail.attachmentM, 0)}
              </div>
              <div className="kpi-sub">
                Signed Line: {fmtRatioPct(detail.signedLine, 1)} · {detail.layers.length} {detail.layers.length === 1 ? 'layer' : 'layers'}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Deterministic Ground-Up Loss</div>
              <div className="kpi-value">{pushRes ? fmtMoneyM(pushRes.groundUpLossM, 2) : '—'}</div>
              <div className="kpi-sub">
                {pushRes
                  ? `Eff. DR ${fmtPct(pushRes.effectiveDamageRatio * 100, 2)} on ${fmtMoneyM(pushRes.exposedTivM, 0)} exposed TIV`
                  : 'Run scenario below'}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Ceded Loss (Our Share)</div>
              <div className="kpi-value" style={{ color: 'var(--accent-soft)' }}>
                {primaryScenario ? fmtMoneyM(primaryScenario.totalCededM, 2) : '—'}
              </div>
              <div className="kpi-sub">
                {pushRes?.deterministicTrace
                  ? `Rust RIP Due: ${fmtMoneyM(pushRes.deterministicTrace.totalRipDue, 2)} · Net Retained: ${fmtMoneyM(primaryScenario?.cedentNetLossM ?? 0, 1)}`
                  : 'Analytical — does not modify CMS'}
              </div>
            </div>
          </div>

          {/* Map + Cat Model Run Linkage */}
          <div className="grid-2">
            <div className="card">
              <ExposureMap
                points={detail.geographies}
                currency={detail.currency}
                title={`${detail.cedentName} — Exposure Footprint`}
                height={270}
              />
            </div>

            <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="card-title">
                <span>Cat Model API Run &amp; EDM Linkage</span>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <select value={vendor} onChange={(e) => setVendor(e.target.value)} aria-label="Cat model vendor">
                    <option value="RMS">Moody&apos;s RMS IRP</option>
                    <option value="AIR">Verisk AIR Touchstone</option>
                    <option value="KCC">KCC RiskInsight</option>
                    <option value="OASIS">Oasis LMF</option>
                  </select>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => runCatModelMut.mutate()}
                    disabled={runCatModelMut.isPending}
                  >
                    {runCatModelMut.isPending ? 'Running…' : 'Run Cat Model & Link'}
                  </button>
                </div>
              </div>

              <div style={{ fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.5 }}>
                <div>
                  <strong>EDM Database:</strong> <code>{detail.edmDatabaseName}</code> ·{' '}
                  <strong>Server:</strong> {detail.serverName} · <span className="pass">{detail.ertStatus}</span>
                </div>
                {detail.linkedViaCatModelJob && (
                  <div style={{ color: 'var(--teal)', marginTop: 4 }}>
                    Linked from Cat Model Run <code>{detail.linkedViaCatModelJob}</code>
                    {detail.linkedEdmDatabaseName ? ` (${detail.linkedEdmDatabaseName})` : ''}
                  </div>
                )}
                {runCatModelMut.isSuccess && (
                  <div style={{ color: 'var(--teal)', marginTop: 4 }}>
                    Completed job <code>{runCatModelMut.data.jobId}</code> → linked exposures ({fmtMoneyM(runCatModelMut.data.linkedTotalTivM, 0)} TIV) to programme.
                  </div>
                )}
              </div>

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Region-Peril</th>
                      <th className="num">Exposed TIV ($M)</th>
                      <th className="num">Share</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(detail.granularTivM).map(([rp, tiv]) => (
                      <tr key={rp}>
                        <td style={{ color: 'var(--accent-soft)', fontWeight: 600 }}>{rp}</td>
                        <td className="num">{fmtMoneyM(tiv, 0)}</td>
                        <td className="num">{fmtPct((tiv / Math.max(detail.totalTivM, 1)) * 100, 1)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', fontSize: 11, color: 'var(--text-muted)' }}>
                {Object.entries(detail.segmentTivM).map(([seg, val]) => (
                  <span key={seg}>
                    <strong>{seg}:</strong> {fmtMoneyM(val, 0)}
                  </span>
                ))}
              </div>
            </div>
          </div>

          {/* Deterministic Engine Controls */}
          <div className="card">
            <div className="card-title">
              <span>Push Exposure, Loss &amp; TIV Through Client Layers (Exposure Eclipse + Rust Deterministic Engine)</span>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Read-only analysis · Does not bind or modify CMS
              </span>
            </div>

            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 14 }}>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Engine Mode</div>
                <select value={mode} onChange={(e) => setMode(e.target.value as typeof mode)}>
                  <option value="PRESET">Storm / Event Preset (PCS-Calibrated)</option>
                  <option value="WIND_CURVE">Custom Wind Speed (mph)</option>
                  <option value="DAMAGE_RATIO">Damage Ratio (% of Exposed TIV)</option>
                  <option value="DIRECT_LOSS">Direct Ground-Up Loss ($M)</option>
                </select>
              </div>

              {mode === 'PRESET' && (
                <div>
                  <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Footprint Preset</div>
                  <select
                    value={resolvedPreset?.presetId ?? ''}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      setPresetId(nextId);
                      const nextPreset = matchingPresets.find((p) => p.presetId === nextId);
                      if (nextPreset) {
                        setExposedFractionPct(Math.round(nextPreset.exposedFraction * 100));
                      }
                    }}
                    style={{ minWidth: 260 }}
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
                  <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Marine Wind (mph)</div>
                  <input
                    type="number"
                    min={40}
                    max={200}
                    value={windMph}
                    onChange={(e) => setWindMph(Number(e.target.value) || 0)}
                    style={{ width: 95 }}
                  />
                </div>
              )}

              {mode === 'DAMAGE_RATIO' && (
                <div>
                  <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Damage Ratio (%)</div>
                  <input
                    type="number"
                    min={0.1}
                    max={100}
                    step={0.5}
                    value={damageRatioPct}
                    onChange={(e) => setDamageRatioPct(Number(e.target.value) || 0)}
                    style={{ width: 95 }}
                  />
                </div>
              )}

              {mode === 'DIRECT_LOSS' && (
                <div>
                  <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Ground-Up Loss ($M)</div>
                  <input
                    type="number"
                    min={0}
                    step={5}
                    value={directLossM}
                    onChange={(e) => setDirectLossM(Number(e.target.value) || 0)}
                    style={{ width: 105 }}
                  />
                </div>
              )}

              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Exposed TIV (%)</div>
                <input
                  type="number"
                  min={1}
                  max={100}
                  value={exposedFractionPct}
                  onChange={(e) => setExposedFractionPct(Math.max(1, Math.min(100, Number(e.target.value) || 45)))}
                  style={{ width: 85 }}
                />
              </div>

              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>RoaringLion View</div>
                <select value={riskView} onChange={(e) => setRiskView(e.target.value as ViewOfRisk)}>
                  <option value="ADJUSTED">ADJUSTED (House Uplift)</option>
                  <option value="UNADJUSTED">UNADJUSTED</option>
                </select>
              </div>

              <button
                type="button"
                className="btn"
                onClick={() => pushMut.mutate(undefined)}
                disabled={pushMut.isPending}
              >
                {pushMut.isPending ? 'Evaluating…' : 'Push Through Client Layers'}
              </button>
            </div>

            {pushRes && primaryScenario && (
              <div className="grid-2">
                <div>
                  <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 8 }}>
                    Layer-by-Layer Payout — {primaryScenario.label}
                  </div>
                  <div className="table-wrap">
                    <table>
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
                            <td style={{ fontSize: 11, color: 'var(--text-muted)' }}>{l.layerType}</td>
                            <td className="num">{fmtMoneyM(l.deductibleM, 1)}</td>
                            <td className="num">{fmtMoneyM(l.limitM, 1)}</td>
                            <td className="num">{fmtRatioPct(l.share, 1)}</td>
                            <td className="num">{fmtMoneyM(l.lossToLayerM, 2)}</td>
                            <td className="num" style={{ fontWeight: 600, color: 'var(--accent-soft)' }}>
                              {fmtMoneyM(l.cededLossM, 2)}
                            </td>
                            <td className={`num ${l.exhausted ? 'fail' : 'pass'}`}>
                              {l.exhausted ? 'Exhausted' : l.lossToLayerM > 0 ? 'Attached' : 'Clean'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>

                  {/* PCS-Calibrated uncertainty band + Rust Manifest */}
                  <div style={{ marginTop: 10, fontSize: 11, color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <div>
                      <strong>PCS-Calibrated Band ({pushRes.curveSetId}):</strong>{' '}
                      P10 {fmtMoneyM(pushRes.lossBandM.p10, 1)} · P50 {fmtMoneyM(pushRes.lossBandM.p50, 1)} · Mean{' '}
                      {fmtMoneyM(pushRes.lossBandM.mean, 1)} · P90 {fmtMoneyM(pushRes.lossBandM.p90, 1)}
                    </div>
                    {pushRes.deterministicTrace && (
                      <div>
                        <strong>RoaringLion Rust Trace:</strong> Ceded{' '}
                        {fmtMoneyM(pushRes.deterministicTrace.totalCeded, 2)} · RIP Due{' '}
                        {fmtMoneyM(pushRes.deterministicTrace.totalRipDue, 2)} · Manifest{' '}
                        <code>{pushRes.deterministicTrace.manifest.manifestId}</code>
                      </div>
                    )}
                    {pushRes.notes.map((n, i) => (
                      <div key={i} style={{ color: 'var(--teal)' }}>{n}</div>
                    ))}
                  </div>
                </div>

                <div>
                  <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 4 }}>
                    Damage-Ratio Payout Curve (0.5% → 100% DR on {fmtMoneyM(pushRes.exposedTivM, 0)} Exposed TIV)
                  </div>
                  <PayoutSweepChart sweep={pushRes.payoutSweep} currency={pushRes.currency} />
                </div>
              </div>
            )}
          </div>
        </>
      )}

      {/* ────────────────── PORTFOLIO EXPOSURE VIEW ────────────────── */}
      {subView === 'portfolio' && (
        <>
          <div className="card" style={{ padding: '10px 14px' }}>
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <label style={{ fontSize: 12, color: 'var(--text-muted)' }}>Book:</label>
              <select value={portStatuses} onChange={(e) => setPortStatuses(e.target.value)}>
                <option value="BOUND">In-Force (BOUND)</option>
                <option value="ALL">All Programmes (48+)</option>
                <option value="BOUND,AUTHORIZED,QUOTED">Bound + Pipeline</option>
                <option value="EXPIRED">Expiring / Prior Year</option>
              </select>

              <label style={{ fontSize: 12, color: 'var(--text-muted)' }}>Peril:</label>
              <select value={portPeril} onChange={(e) => setPortPeril(e.target.value)}>
                <option value="ALL">All Perils</option>
                <option value="WS">Windstorm (WS)</option>
                <option value="EQ">Earthquake (EQ)</option>
                <option value="CS">Convective Storm (CS)</option>
                <option value="WF">Wildfire (WF)</option>
                <option value="CY">Cyber (CY)</option>
              </select>

              <label style={{ fontSize: 12, color: 'var(--text-muted)' }}>Office:</label>
              <select value={portOffice} onChange={(e) => setPortOffice(e.target.value)}>
                <option value="ALL">All Offices</option>
                <option value="BDA">BDA</option>
                <option value="LON">LON</option>
                <option value="ZRH">ZRH</option>
              </select>

              <input
                type="search"
                placeholder="Filter cedent or programme…"
                value={portSearch}
                onChange={(e) => setPortSearch(e.target.value)}
                style={{ minWidth: 200 }}
              />
            </div>
          </div>

          {portfolioQ.data && (
            <>
              <div className="kpi-grid">
                <div className="kpi">
                  <div className="kpi-label">Portfolio Total TIV</div>
                  <div className="kpi-value">{fmtMoneyB(portfolioQ.data.totalTivM / 1000, 2)}</div>
                  <div className="kpi-sub">Combined max-across-perils ({portfolioQ.data.currency})</div>
                </div>
                <div className="kpi">
                  <div className="kpi-label">Programmes Covered</div>
                  <div className="kpi-value">{portfolioQ.data.programmeCount}</div>
                  <div className="kpi-sub">{portfolioQ.data.cedentCount} distinct cedents</div>
                </div>
                <div className="kpi">
                  <div className="kpi-label">Insured Locations</div>
                  <div className="kpi-value">{fmtNum(portfolioQ.data.totalLocations, 0)}</div>
                  <div className="kpi-sub">{portfolioQ.data.mapFeatures.length} active exposure zones</div>
                </div>
                <div className="kpi">
                  <div className="kpi-label">Top Concentration Zone</div>
                  <div className="kpi-value" style={{ fontSize: 18 }}>
                    {portfolioQ.data.mapFeatures[0]?.name ?? '—'}
                  </div>
                  <div className="kpi-sub">
                    {portfolioQ.data.mapFeatures[0]
                      ? `${fmtMoneyB(portfolioQ.data.mapFeatures[0].tivM / 1000, 2)} (${(portfolioQ.data.mapFeatures[0].shareOfPortfolioPct ?? 0).toFixed(1)}% of book)`
                      : '—'}
                  </div>
                </div>
              </div>

              <div className="grid-2">
                <div className="card">
                  <ExposureMap
                    points={portfolioQ.data.mapFeatures}
                    currency={portfolioQ.data.currency}
                    title="Portfolio Exposure Map (Across Book)"
                    height={300}
                  />
                </div>

                <div className="card">
                  <div className="card-title">
                    <span>Top Geographic Concentrations</span>
                  </div>
                  <div className="table-wrap" style={{ maxHeight: 330, overflowY: 'auto' }}>
                    <table>
                      <thead>
                        <tr>
                          <th>Zone</th>
                          <th>Perils</th>
                          <th className="num">Programmes</th>
                          <th className="num">TIV ($M)</th>
                          <th className="num">Book Share</th>
                        </tr>
                      </thead>
                      <tbody>
                        {portfolioQ.data.mapFeatures.slice(0, 15).map((f) => (
                          <tr key={f.geographyId}>
                            <td style={{ fontWeight: 600 }}>{f.name}</td>
                            <td style={{ fontSize: 11, color: 'var(--accent-soft)' }}>{(f.perils ?? []).join(', ')}</td>
                            <td className="num">{f.programmeCount}</td>
                            <td className="num">{fmtMoneyM(f.tivM, 0)}</td>
                            <td className="num">{fmtPct(f.shareOfPortfolioPct ?? 0, 1)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>

              <div className="card">
                <div className="card-title">
                  <span>Client Exposure Ledger ({portfolioQ.data.clients.length} programmes) — click any deal to push through layers</span>
                </div>
                <div className="table-wrap" style={{ maxHeight: 360, overflowY: 'auto' }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Cedent</th>
                        <th>Programme</th>
                        <th>Status</th>
                        <th>EDM Database</th>
                        <th className="num">Total TIV ($M)</th>
                        <th className="num">Layer Limit</th>
                        <th className="num">Signed</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {portfolioQ.data.clients.map((c) => (
                        <tr key={c.programmeId}>
                          <td style={{ fontWeight: 600 }}>{c.cedentName}</td>
                          <td>{c.programmeName}</td>
                          <td>{c.status}</td>
                          <td style={{ fontFamily: 'var(--mono)', fontSize: 11 }}>{c.edmDatabaseName}</td>
                          <td className="num">{fmtMoneyM(c.totalTivM, 0)}</td>
                          <td className="num">{fmtMoneyM(c.limitM, 0)}</td>
                          <td className="num">{fmtRatioPct(c.signedLine, 1)}</td>
                          <td>
                            <button
                              type="button"
                              className="btn btn-sm btn-ghost"
                              onClick={() => {
                                onSelectProgramme(c.programmeId);
                                setSubView('deal');
                              }}
                            >
                              Open Deal →
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
