import * as echarts from 'echarts';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { api, fetchJson, postJson } from '../api/client';
import { chartTheme } from './chartTheme';
import { CurveShiftingMethodology } from './CurveShiftingMethodology';
import type { GraphSpec, NodeViewMetrics, ProgrammeDeal } from '../types/contracts';
import { fmtMoneyM, fmtNum, fmtPct } from '../utils/format';
import { LAYER_NODE_TYPES } from '../utils/nodeLabels';
import {
  evalPerilModelOnLayer,
  loadProgrammePerilModels,
  saveProgrammePerilModels,
  type FittedPerilModel,
} from '../utils/paretoMath';

interface LayerPerilCatElRow {
  layerId: string;
  totalCatEl100M: number;
  byPeril: Record<string, number>;
}

interface CalibrateEpRow {
  returnPeriod: number;
  unadjustedOep: number;
  currentAdjustedOep: number;
  proposedAdjustedOep: number;
  targetOep: number | null;
  unadjustedAep: number;
  currentAdjustedAep: number;
  proposedAdjustedAep: number;
}

interface CalibrateUpliftResponse {
  programmeId: string;
  peril: string;
  matchedRegionPerils: string[];
  blendWeightPct: number;
  curvePoints: Array<{ lossThreshold: number; factor: number }>;
  epPreview: CalibrateEpRow[];
  unadjustedAal: number;
  currentAdjustedAal: number;
  proposedAdjustedAal: number;
  applied: boolean;
  note: string;
}

type SkewMimicMode = 'PARETO' | 'BURN' | 'CUSTOM';

const EDITABLE_RPS = [5, 10, 25, 50, 100, 250] as const;

function numParam(v: unknown): number {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}

function paretoTargetsFromModel(model: FittedPerilModel): Record<number, number> {
  const u = Math.max(0.1, model.thresholdM);
  const lam = Math.max(1e-6, model.annualFrequencyLambda);
  const out: Record<number, number> = {};
  for (const rp of EDITABLE_RPS) {
    const ts = -Math.log(1 - 1 / rp) / lam;
    let sev = u;
    if (ts < 1) {
      if (model.modelFamily === 'PARETO' && model.alpha) {
        sev = u * Math.max(ts, 1e-9) ** (-1 / model.alpha);
      } else if (model.modelFamily === 'GPD' && model.xi != null && model.sigma != null) {
        sev =
          Math.abs(model.xi) < 1e-6
            ? u - model.sigma * Math.log(Math.max(ts, 1e-9))
            : u + (model.sigma / model.xi) * (Math.max(ts, 1e-9) ** -model.xi - 1);
      } else {
        sev = u * (1 + Math.log(rp));
      }
    }
    if (model.tailCapM != null) sev = Math.min(sev, model.tailCapM);
    out[rp] = Number(sev.toFixed(2));
  }
  return out;
}

function burnTargetsFromModel(model: FittedPerilModel): Record<number, number> {
  const sorted = [...(model.trendedEvents ?? [])]
    .map((e) => e.lossM)
    .filter((v) => Number.isFinite(v) && v > 0)
    .sort((a, b) => b - a);
  const nSpan = Math.max(1, model.numYears);
  const empPts = sorted.map((loss, idx) => ({ rp: (nSpan + 1) / (idx + 1), loss }));
  const out: Record<number, number> = {};
  for (const rp of EDITABLE_RPS) {
    if (empPts.length === 0) continue;
    // Nearest / log-linear interpolation on empirical RP curve
    const asc = [...empPts].sort((a, b) => a.rp - b.rp);
    if (rp <= asc[0].rp) {
      out[rp] = Number(asc[0].loss.toFixed(2));
    } else if (rp >= asc[asc.length - 1].rp) {
      out[rp] = Number(asc[asc.length - 1].loss.toFixed(2));
    } else {
      for (let i = 0; i < asc.length - 1; i += 1) {
        if (rp >= asc[i].rp && rp <= asc[i + 1].rp) {
          const t = (Math.log(rp) - Math.log(asc[i].rp)) / Math.max(1e-9, Math.log(asc[i + 1].rp) - Math.log(asc[i].rp));
          out[rp] = Number((asc[i].loss + t * (asc[i + 1].loss - asc[i].loss)).toFixed(2));
          break;
        }
      }
    }
  }
  return out;
}

function SkewEpPreviewChart({ rows, peril }: { rows: CalibrateEpRow[]; peril: string }) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el || typeof window === 'undefined') return;
    if (el.clientWidth === 0 && el.clientHeight === 0) return;
    let chart: echarts.ECharts | null = null;
    try {
      chart = echarts.init(el, undefined, { renderer: 'svg' });
    } catch {
      return;
    }

    const targetPts = rows
      .filter((r) => r.targetOep != null && r.targetOep > 0)
      .map((r) => [r.returnPeriod, r.targetOep]);

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: chartTheme.tooltipBg,
        borderColor: chartTheme.tooltipBorder,
        textStyle: { color: chartTheme.textStrong, fontSize: 11 },
      },
      legend: { top: 0, textStyle: { color: chartTheme.text, fontSize: 11 } },
      grid: { left: 58, right: 20, top: 34, bottom: 34 },
      xAxis: {
        type: 'log',
        name: 'Return Period (Years)',
        nameLocation: 'middle',
        nameGap: 22,
        min: 2,
        max: 500,
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `${v}yr` },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      yAxis: {
        type: 'value',
        name: `${peril} Ground-Up OEP ($M)`,
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `$${v}M` },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series: [
        {
          name: 'Unadjusted Cat Model',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#94a3b8', width: 2, type: 'dashed' },
          itemStyle: { color: '#94a3b8' },
          data: rows.map((r) => [r.returnPeriod, r.unadjustedOep]),
        },
        {
          name: 'Current Adjusted View',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#e8a84a', width: 2 },
          itemStyle: { color: '#e8a84a' },
          data: rows.map((r) => [r.returnPeriod, r.currentAdjustedOep]),
        },
        {
          name: 'Proposed Skewed Adjusted',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#0284c7', width: 2.8 },
          itemStyle: { color: '#0284c7' },
          data: rows.map((r) => [r.returnPeriod, r.proposedAdjustedOep]),
        },
        ...(targetPts.length > 0
          ? [
              {
                name: 'Target Points',
                type: 'scatter' as const,
                symbolSize: 8,
                itemStyle: { color: '#10b981', borderColor: '#fff', borderWidth: 1 },
                data: targetPts,
              },
            ]
          : []),
      ],
    });

    const onResize = () => chart?.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart?.dispose();
    };
  }, [rows, peril]);

  return <div ref={ref} data-testid="skew-ep-preview-chart" style={{ width: '100%', height: 250, marginBottom: 10 }} />;
}

export function StudioPerilBlendPanel({
  programme,
  draftGraph,
  adjById,
}: {
  programme: ProgrammeDeal;
  draftGraph: GraphSpec;
  adjById: Record<string, NodeViewMetrics>;
}) {
  const qc = useQueryClient();
  const programmeId = programme.programmeId;

  const invalidateAllDealViews = () => {
    qc.invalidateQueries({ queryKey: ['programmes'] });
    qc.invalidateQueries({ queryKey: ['dagEval'] });
    qc.invalidateQueries({ queryKey: ['deal-analytics', programmeId] });
    qc.invalidateQueries({ queryKey: ['deal-analytics'] });
    qc.invalidateQueries({ queryKey: ['contractLayers', programmeId] });
    qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['portfolio'] });
    qc.invalidateQueries({ queryKey: ['layerPerilCatEl', programmeId] });
  };

  const modelsQ = useQuery({
    queryKey: ['programmePerilModels', programmeId],
    queryFn: () => loadProgrammePerilModels(programmeId),
    staleTime: 30_000,
  });

  const perilCatElQ = useQuery({
    queryKey: ['layerPerilCatEl', programmeId],
    queryFn: async () => {
      try {
        const res = await fetchJson<LayerPerilCatElRow[]>(
          `/api/programmes/${encodeURIComponent(programmeId)}/layer-peril-el`,
        );
        return Array.isArray(res) ? res : [];
      } catch {
        return [];
      }
    },
    staleTime: 30_000,
  });

  const perilCatByLayer = useMemo(
    () => new Map((perilCatElQ.data ?? []).map((r) => [r.layerId, r])),
    [perilCatElQ.data],
  );

  const savedModels = modelsQ.data ?? [];

  const availablePerils = useMemo(() => {
    const set = new Set<string>();
    for (const rp of programme.regionPerils ?? []) {
      const p = rp.split('-').pop()?.toUpperCase();
      if (p) set.add(p);
    }
    for (const m of savedModels) {
      if (m.peril) set.add(m.peril.toUpperCase());
    }
    return [...set];
  }, [programme.regionPerils, savedModels]);

  const [selectedPeril, setSelectedPeril] = useState<string>('');
  const [showMethod, setShowMethod] = useState(false);
  const [weights, setWeights] = useState<Record<string, { cat: number; burn: number; pareto: number }>>({});
  const [saveMsg, setSaveMsg] = useState<string | null>(null);

  // Decoupled interactive Skew Adjusted View workbench state
  const [skewOpen, setSkewOpen] = useState(false);
  const [mimicMode, setMimicMode] = useState<SkewMimicMode>('PARETO');
  const [skewStrengthPct, setSkewStrengthPct] = useState<number>(50);
  const [customTargets, setCustomTargets] = useState<Record<number, string>>({});
  const [previewData, setPreviewData] = useState<CalibrateUpliftResponse | null>(null);

  useEffect(() => {
    if (availablePerils.length > 0 && (!selectedPeril || !availablePerils.includes(selectedPeril))) {
      setSelectedPeril(savedModels[0]?.peril ?? availablePerils[0]);
    }
  }, [availablePerils, selectedPeril, savedModels]);

  useEffect(() => {
    const next: Record<string, { cat: number; burn: number; pareto: number }> = {};
    for (const p of availablePerils) {
      const m = savedModels.find((x) => x.peril === p);
      next[p] = {
        cat: m?.catWeightPct ?? 100,
        burn: m?.burnWeightPct ?? 0,
        pareto: m?.paretoWeightPct ?? 0,
      };
    }
    setWeights(next);
    setSaveMsg(null);
  }, [programmeId, modelsQ.data, availablePerils.join(',')]);

  const activeModel = savedModels.find((m) => m.peril === selectedPeril) ?? null;

  // Populate editable target RP inputs whenever mimicMode or selectedPeril changes
  useEffect(() => {
    if (!skewOpen) return;
    if (mimicMode === 'PARETO' && activeModel) {
      const t = paretoTargetsFromModel(activeModel);
      const next: Record<number, string> = {};
      for (const rp of EDITABLE_RPS) next[rp] = t[rp] != null ? String(t[rp]) : '';
      setCustomTargets(next);
    } else if (mimicMode === 'BURN' && activeModel) {
      const t = burnTargetsFromModel(activeModel);
      const next: Record<number, string> = {};
      for (const rp of EDITABLE_RPS) next[rp] = t[rp] != null ? String(t[rp]) : '';
      setCustomTargets(next);
    } else if (mimicMode === 'CUSTOM' && previewData?.epPreview?.length) {
      const next: Record<number, string> = {};
      for (const rp of EDITABLE_RPS) {
        const row = previewData.epPreview.find((r) => r.returnPeriod === rp);
        next[rp] = row ? String(row.currentAdjustedOep || row.unadjustedOep) : '';
      }
      setCustomTargets(next);
    }
  }, [skewOpen, mimicMode, selectedPeril, activeModel?.peril, activeModel?.modelFamily]);

  const parsedTargetCurve = useMemo(
    () =>
      EDITABLE_RPS.map((rp) => ({
        returnPeriod: rp,
        targetLoss: Number(customTargets[rp]),
      })).filter((p) => Number.isFinite(p.targetLoss) && p.targetLoss > 0),
    [customTargets],
  );

  const saveWeightsMut = useMutation({
    mutationFn: (nextWeights: Record<string, { cat: number; burn: number; pareto: number }>) => {
      const updated: FittedPerilModel[] = savedModels.map((m) => {
        const w = nextWeights[m.peril] ?? { cat: 100, burn: 0, pareto: 0 };
        return { ...m, catWeightPct: w.cat, burnWeightPct: w.burn, paretoWeightPct: w.pareto };
      });
      return saveProgrammePerilModels(programmeId, updated);
    },
    onSuccess: (res) => {
      qc.setQueryData(['programmePerilModels', programmeId], res);
      setSaveMsg('Per-peril Loss Ratio blend weights saved (Adjusted View YELT unchanged).');
    },
  });

  const runCalibrateMut = useMutation({
    mutationFn: async (opts: { apply: boolean; reset?: boolean }) => {
      const targetRpCurve = opts.reset ? [] : parsedTargetCurve;
      try {
        return await postJson<CalibrateUpliftResponse>(
          `/api/programmes/${encodeURIComponent(programmeId)}/calibrate-uplift`,
          {
            programmeId,
            peril: selectedPeril || 'ALL',
            targetRpCurve,
            blendWeightPct: mimicMode === 'CUSTOM' ? 100 : skewStrengthPct,
            applyToUpliftSet: opts.apply,
            resetToUnadjusted: Boolean(opts.reset),
          },
        );
      } catch (err) {
        const msg = String((err as Error)?.message ?? '');
        if (!/not found|404/i.test(msg)) throw err;
        // Fallback when backend hasn't finished deploying /calibrate-uplift: apply curvePoints directly via live PUT /uplifts
        if (opts.apply) {
          const matchedRps = (programme.regionPerils ?? []).filter(
            (rp) => !selectedPeril || selectedPeril === 'ALL' || rp.toUpperCase().endsWith(`-${selectedPeril}`),
          );
          const targetRps = matchedRps.length > 0 ? matchedRps : ['ALL'];
          const existingRules = (programme.upliftSet?.rules ?? []).filter(
            (r) => !targetRps.includes(r.regionPerilKey),
          );
          const nextRules = opts.reset
            ? existingRules
            : [
                ...existingRules,
                ...targetRps.map((rpKey) => ({
                  regionPerilKey: rpKey,
                  growthFactor: 1.0,
                  itvLoad: 1.0,
                  leLoad: 1.0,
                  flatSeverityFactor: 1.0,
                  curvePoints: previewData?.curvePoints ?? [],
                  additiveLoad: 0.0,
                })),
              ];
          await api.updateUplifts(programmeId, nextRules);
          return {
            programmeId,
            peril: selectedPeril || 'ALL',
            matchedRegionPerils: targetRps,
            blendWeightPct: skewStrengthPct,
            curvePoints: opts.reset ? [] : (previewData?.curvePoints ?? []),
            epPreview: previewData?.epPreview ?? [],
            unadjustedAal: previewData?.unadjustedAal ?? 0,
            currentAdjustedAal: previewData?.currentAdjustedAal ?? 0,
            proposedAdjustedAal: previewData?.proposedAdjustedAal ?? 0,
            applied: true,
            note: opts.reset ? 'Reset peril to Unadjusted (1.0×).' : 'Applied curve to Adjusted View.',
          };
        }
        throw new Error('Preview endpoint is still deploying on the backend — try again in a moment.');
      }
    },
    onSuccess: (res, opts) => {
      setPreviewData(res);
      if (opts.apply) {
        invalidateAllDealViews();
        setSaveMsg(
          opts.reset
            ? `Reset ${selectedPeril} back to Unadjusted (1.0×) — Structuring Studio, Deal Analytics, Portfolio Returns & Optimizer refreshed.`
            : `Applied ${selectedPeril} skewed severity curve (${res.curvePoints.length} piecewise points) to Adjusted View — Structuring Studio, Deal Analytics, Portfolio Returns & Optimizer refreshed (Loss Ratio blend left untouched at 100% Cat Model so there is no double-counting).`,
        );
      }
    },
  });

  // Auto-run non-destructive EP preview when opening the Skew workbench
  useEffect(() => {
    if (skewOpen && selectedPeril) {
      runCalibrateMut.mutate({ apply: false });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [skewOpen, selectedPeril]);

  const activeW = weights[selectedPeril] ?? { cat: 100, burn: 0, pareto: 0 };
  const wSum = Math.max(1, activeW.cat + activeW.burn + activeW.pareto);

  const graphLayers = useMemo(
    () =>
      draftGraph.nodes.filter(
        (n) => LAYER_NODE_TYPES.includes(n.nodeType) && n.nodeType !== 'CASCADING_TOWER',
      ),
    [draftGraph.nodes],
  );

  if (graphLayers.length === 0) return null;

  if (showMethod) {
    return (
      <div className="card" data-testid="studio-peril-blend-panel" style={{ marginTop: 12 }}>
        <CurveShiftingMethodology onClose={() => setShowMethod(false)} />
      </div>
    );
  }

  return (
    <div className="card" data-testid="studio-peril-blend-panel" style={{ marginTop: 12 }}>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: 10,
          flexWrap: 'wrap',
          marginBottom: 8,
        }}
      >
        <div>
          <div className="panel-title" style={{ marginBottom: 2 }}>
            Adjusted View Curve Skew &amp; Per-Peril Experience Blending (100% Basis)
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Either skew the <b>Adjusted View EP curve</b> directly (flows into Structuring Studio, Deal Analytics, Portfolio Rollups &amp; Optimizer) or keep the cat model as-is and blend Loss Ratios on the side.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          {availablePerils.map((p) => {
            const hasFit = savedModels.some((m) => m.peril === p);
            return (
              <button
                key={p}
                type="button"
                className={`tab ${selectedPeril === p ? 'active' : ''}`}
                onClick={() => {
                  setSelectedPeril(p);
                  setSaveMsg(null);
                  setPreviewData(null);
                }}
              >
                {p}
                {hasFit ? ' · Fitted' : ' · 100% Cat'}
              </button>
            );
          })}
          <button
            type="button"
            className="btn"
            style={{ fontSize: 11, padding: '4px 10px' }}
            onClick={() => setSkewOpen((v) => !v)}
          >
            {skewOpen ? 'Close Adjusted View Shaper' : `Skew Adjusted View (${selectedPeril || 'Peril'})…`}
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => setShowMethod(true)}
            title="How severity uplifts, Poisson vs Clustered Negative Binomial frequency, Year-Block resampling, and OEP/AEP targeting work"
            style={{ fontSize: 11, padding: '3px 9px', color: 'var(--text-muted)' }}
          >
            Method
          </button>
        </div>
      </div>

      {saveMsg && <div className="success-banner" style={{ marginBottom: 8 }}>{saveMsg}</div>}
      {runCalibrateMut.isError && (
        <div className="error-banner" style={{ marginBottom: 8 }}>
          {String((runCalibrateMut.error as Error).message)}
        </div>
      )}

      {/* Decoupled Interactive Adjusted View Curve Shaper (Preview Full EP Curve Before Committing) */}
      {skewOpen && (
        <div
          data-testid="adjusted-view-skew-workbench"
          style={{
            padding: 12,
            borderRadius: 8,
            background: 'var(--surface-2)',
            border: '1px solid var(--border-strong)',
            marginBottom: 12,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
            <div>
              <strong style={{ fontSize: 12, color: 'var(--accent-soft)' }}>
                Skew Adjusted View EP Curve — Peril: {selectedPeril || 'ALL'}
              </strong>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Choose a target to mimic or edit individual return-period OEP losses ($M), preview the full EP impact below, then commit to the programme&apos;s UpliftSet.
              </div>
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              <button
                type="button"
                className={`tab ${mimicMode === 'PARETO' ? 'active' : ''}`}
                disabled={!activeModel}
                title={activeModel ? `Mimic saved ${activeModel.modelFamily} curve` : 'Save a Pareto/GPD fit in Burn & Claims first'}
                onClick={() => setMimicMode('PARETO')}
              >
                Mimic {activeModel ? activeModel.modelFamily : 'Pareto'}
              </button>
              <button
                type="button"
                className={`tab ${mimicMode === 'BURN' ? 'active' : ''}`}
                disabled={!activeModel || !(activeModel.trendedEvents?.length)}
                onClick={() => setMimicMode('BURN')}
              >
                Mimic Historical Burn
              </button>
              <button
                type="button"
                className={`tab ${mimicMode === 'CUSTOM' ? 'active' : ''}`}
                onClick={() => setMimicMode('CUSTOM')}
              >
                Custom RP Targets
              </button>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 10 }}>
            {mimicMode !== 'CUSTOM' && (
              <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
                Pull Toward Target ({skewStrengthPct}%)
                <input
                  type="range"
                  min={10}
                  max={100}
                  step={5}
                  value={skewStrengthPct}
                  onChange={(e) => setSkewStrengthPct(Number(e.target.value))}
                  style={{ width: 150 }}
                />
              </label>
            )}
            {EDITABLE_RPS.map((rp) => (
              <label key={rp} style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10.5, color: 'var(--text-muted)' }}>
                1-in-{rp}yr ($M)
                <input
                  type="number"
                  step="1"
                  placeholder="Auto"
                  value={customTargets[rp] ?? ''}
                  onChange={(e) => {
                    const v = e.target.value;
                    setCustomTargets((prev) => ({ ...prev, [rp]: v }));
                    setMimicMode('CUSTOM');
                  }}
                  style={{ width: 76, textAlign: 'right', fontSize: 11 }}
                />
              </label>
            ))}
            <button
              type="button"
              className="btn"
              style={{ fontSize: 11, padding: '5px 10px' }}
              disabled={runCalibrateMut.isPending}
              onClick={() => runCalibrateMut.mutate({ apply: false })}
            >
              {runCalibrateMut.isPending ? 'Updating…' : 'Preview Full EP Curve'}
            </button>
          </div>

          {previewData && previewData.epPreview.length > 0 && (
            <>
              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 11, marginBottom: 8, padding: '6px 10px', borderRadius: 6, background: 'var(--surface)' }}>
                <span>Unadjusted AAL: <b>{fmtMoneyM(previewData.unadjustedAal, 2)}</b></span>
                <span>Current Adjusted AAL: <b>{fmtMoneyM(previewData.currentAdjustedAal, 2)}</b></span>
                <span>
                  Proposed Adjusted AAL:{' '}
                  <b style={{ color: 'var(--accent)' }}>{fmtMoneyM(previewData.proposedAdjustedAal, 2)}</b>
                </span>
                {previewData.curvePoints.length > 0 && (
                  <span style={{ color: 'var(--text-muted)' }}>
                    Piecewise factors:{' '}
                    {previewData.curvePoints.map((c) => `${fmtMoneyM(c.lossThreshold, 0)}→${c.factor.toFixed(2)}×`).join(', ')}
                  </span>
                )}
              </div>

              <SkewEpPreviewChart rows={previewData.epPreview} peril={selectedPeril || 'ALL'} />

              <div className="table-wrap" style={{ marginBottom: 10 }}>
                <table className="dense-table">
                  <thead>
                    <tr>
                      <th>Return Period</th>
                      <th className="num">Unadjusted OEP</th>
                      <th className="num">Current Adj OEP</th>
                      <th className="num">Proposed Adj OEP</th>
                      <th className="num">Unadjusted AEP</th>
                      <th className="num">Proposed Adj AEP</th>
                    </tr>
                  </thead>
                  <tbody>
                    {previewData.epPreview.map((r) => (
                      <tr key={r.returnPeriod}>
                        <td>1-in-{r.returnPeriod} yr</td>
                        <td className="num">{fmtMoneyM(r.unadjustedOep, 2)}</td>
                        <td className="num">{fmtMoneyM(r.currentAdjustedOep, 2)}</td>
                        <td className="num" style={{ fontWeight: 600, color: 'var(--accent)' }}>
                          {fmtMoneyM(r.proposedAdjustedOep, 2)}
                        </td>
                        <td className="num">{fmtMoneyM(r.unadjustedAep, 2)}</td>
                        <td className="num">{fmtMoneyM(r.proposedAdjustedAep, 2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn"
              disabled={runCalibrateMut.isPending || parsedTargetCurve.length === 0}
              onClick={() => runCalibrateMut.mutate({ apply: true })}
            >
              {runCalibrateMut.isPending ? 'Applying…' : `Apply Skew to Adjusted View (${selectedPeril})`}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={runCalibrateMut.isPending}
              onClick={() => runCalibrateMut.mutate({ apply: true, reset: true })}
            >
              Reset {selectedPeril} to Unadjusted (1.0×)
            </button>
            <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
              Updates UpliftSet directly — propagates to Structuring Studio, Deal Analytics, Portfolio Returns &amp; Optimizer.
            </span>
          </div>
        </div>
      )}

      {/* Optional Side-by-Side Loss Ratio Blending (No YELT modification) */}
      {activeModel ? (
        <>
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: 12,
              padding: '8px 10px',
              borderRadius: 6,
              background: 'var(--surface-2)',
              border: '1px solid var(--surface-3)',
              marginBottom: 10,
              fontSize: 11,
            }}
          >
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
              <span className="badge">{activeModel.peril} · {activeModel.modelFamily}</span>
              <span>u = <b>{fmtMoneyM(activeModel.thresholdM, 1)}</b></span>
              <span>λ = <b>{fmtNum(activeModel.annualFrequencyLambda, 3)}/yr</b></span>
              {activeModel.alpha != null && <span>α = <b>{fmtNum(activeModel.alpha, 3)}</b></span>}
              {activeModel.xi != null && <span>ξ = <b>{fmtNum(activeModel.xi, 3)}</b></span>}
              {activeModel.sigma != null && <span>σ = <b>{fmtNum(activeModel.sigma, 3)}</b></span>}
              {activeModel.mu != null && <span>μ = <b>{fmtNum(activeModel.mu, 3)}</b></span>}
            </div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <span style={{ color: 'var(--text-muted)', fontSize: 10.5 }}>LR Blend (Optional):</span>
              <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                Cat %
                <input
                  type="number"
                  min={0}
                  max={100}
                  step={5}
                  value={activeW.cat}
                  onChange={(e) => {
                    const n = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                    setWeights((prev) => ({ ...prev, [selectedPeril]: { ...activeW, cat: n } }));
                    setSaveMsg(null);
                  }}
                  style={{ width: 54, textAlign: 'right', fontSize: 11 }}
                />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                Burn %
                <input
                  type="number"
                  min={0}
                  max={100}
                  step={5}
                  value={activeW.burn}
                  onChange={(e) => {
                    const n = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                    setWeights((prev) => ({ ...prev, [selectedPeril]: { ...activeW, burn: n } }));
                    setSaveMsg(null);
                  }}
                  style={{ width: 54, textAlign: 'right', fontSize: 11 }}
                />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                {activeModel.modelFamily} %
                <input
                  type="number"
                  min={0}
                  max={100}
                  step={5}
                  value={activeW.pareto}
                  onChange={(e) => {
                    const n = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                    setWeights((prev) => ({ ...prev, [selectedPeril]: { ...activeW, pareto: n } }));
                    setSaveMsg(null);
                  }}
                  style={{ width: 54, textAlign: 'right', fontSize: 11 }}
                />
              </label>
              <button
                type="button"
                className="btn"
                style={{ fontSize: 11, padding: '4px 10px' }}
                disabled={saveWeightsMut.isPending}
                onClick={() => saveWeightsMut.mutate(weights)}
              >
                {saveWeightsMut.isPending ? 'Saving…' : 'Save LR Blend'}
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                style={{ fontSize: 11, padding: '4px 8px' }}
                disabled={saveWeightsMut.isPending}
                onClick={() => {
                  const next = { ...weights, [selectedPeril]: { cat: 100, burn: 0, pareto: 0 } };
                  setWeights(next);
                  saveWeightsMut.mutate(next);
                }}
              >
                100% Cat
              </button>
            </div>
          </div>

          <div className="table-wrap">
            <table className="dense-table">
              <thead>
                <tr>
                  <th>Live Graph Layer (100% Basis)</th>
                  <th className="num">Live Limit xs Att</th>
                  <th className="num">Cat Model EL ({selectedPeril}, 100%)</th>
                  <th className="num">Live Hist Burn ({selectedPeril}, 100%)</th>
                  <th className="num">Live {activeModel.modelFamily} ({selectedPeril}, 100%)</th>
                  <th className="num">Blended EL ({selectedPeril}, 100%)</th>
                  <th className="num">Blended LR</th>
                </tr>
              </thead>
              <tbody>
                {graphLayers.map((node) => {
                  const p = node.params ?? {};
                  const att = numParam(p.occAttachment ?? p.aggAttachment ?? p.trigger ?? 0);
                  const lim = numParam(p.occLimit ?? p.aggLimit ?? p.limit ?? 0);
                  const reinst = p.reinstatements != null && p.reinstatements !== '' ? Number(p.reinstatements) : null;
                  const dep = numParam(p.depositPremium ?? 0);

                  const catRow = perilCatByLayer.get(node.nodeId);
                  let catEl100: number | null = null;
                  if (catRow) {
                    catEl100 =
                      selectedPeril && selectedPeril !== 'ALL'
                        ? (catRow.byPeril[selectedPeril] ?? 0)
                        : catRow.totalCatEl100M;
                  } else if (adjById[node.nodeId]) {
                    const share = numParam(p.placedShare) > 1e-6 ? numParam(p.placedShare) : 1;
                    catEl100 = Number((adjById[node.nodeId].el / share).toFixed(4));
                  }

                  const liveEval = evalPerilModelOnLayer(activeModel, att, lim, reinst);
                  const blendedEl =
                    (activeW.cat * (catEl100 ?? 0) +
                      activeW.burn * liveEval.histBurnEl100 +
                      activeW.pareto * liveEval.paretoEl100) /
                    wSum;
                  const blendedLrPct = dep > 1e-6 ? (blendedEl / dep) * 100 : null;

                  return (
                    <tr key={node.nodeId}>
                      <td>
                        <span className="mono" style={{ marginRight: 5, color: 'var(--text-muted)' }}>
                          {String(p.layerCode ?? '')}
                        </span>
                        {String(p.labelName || node.label).split(' — ')[0]}
                      </td>
                      <td className="num">{fmtMoneyM(lim, 1)} xs {fmtMoneyM(att, 1)}</td>
                      <td className="num">{catEl100 != null ? fmtMoneyM(catEl100, 3) : '—'}</td>
                      <td className="num">{fmtMoneyM(liveEval.histBurnEl100, 3)}</td>
                      <td className="num">{fmtMoneyM(liveEval.paretoEl100, 3)}</td>
                      <td className="num" style={{ fontWeight: 600, color: 'var(--accent)' }}>
                        {fmtMoneyM(blendedEl, 3)}
                      </td>
                      <td className="num" style={{ fontWeight: 600 }}>
                        {blendedLrPct != null ? fmtPct(blendedLrPct, 1) : '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
          No Burn/Pareto parametrization saved for <b>{selectedPeril || 'this peril'}</b> yet — defaulted to <b>100% Cat Model</b>. Click <b>Skew Adjusted View…</b> above to shape custom return-period targets directly, or fit a curve in <b>Burn &amp; Claims</b>.
        </div>
      )}
    </div>
  );
}
