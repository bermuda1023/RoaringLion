import * as echarts from 'echarts';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { api, fetchJson, postJson } from '../api/client';
import { chartTheme } from './chartTheme';
import { CurveShiftingMethodology } from './CurveShiftingMethodology';
import type { GraphSpec, NodeViewMetrics, ProgrammeDeal } from '../types/contracts';
import { fmtInt, fmtMoneyM, fmtNum, fmtPct } from '../utils/format';
import { LAYER_NODE_TYPES } from '../utils/nodeLabels';
import {
  evalPerilModelOnLayer,
  loadProgrammePerilModels,
  saveProgrammePerilModels,
  type FittedPerilModel,
} from '../utils/paretoMath';
import {
  buildCalibrateUpliftBody,
  layerElCalibrationTargets,
  mimicParetoDefaults,
  type CalibrationMode,
} from '../utils/paretoCalibration';

interface LayerPerilCatElRow {
  layerId: string;
  totalCatEl100M: number;
  byPeril: Record<string, number>;
}

type DealFreqMode = 'POISSON' | 'NEGATIVE_BINOMIAL' | 'YEAR_BLOCK';

interface DealYeltReshapeResponse {
  simSetId: string;
  regionPerilKey: string;
  isIndustryCatalog: boolean;
  unitLabel: string;
  frequencyMode?: string;
  beforeAal: number;
  afterAal: number;
  beforeEvents: number;
  afterEvents: number;
  beforeMultiEventYrPct?: number;
  afterMultiEventYrPct?: number;
  beforeAepOep10yr?: number;
  afterAepOep10yr?: number;
  curve: Array<{
    returnPeriod: number;
    beforeOep: number;
    afterOep: number;
    beforeAep: number;
    afterAep: number;
  }>;
  savedSimSetId: string | null;
  savedName: string | null;
  notes: string[];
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
  frequencyFactor?: number | null;
  calibrationMode?: CalibrationMode;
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

interface UnifiedEpRow {
  returnPeriod: number;
  beforeOep: number;
  currentOep?: number;
  afterOep: number;
  beforeAep: number;
  afterAep: number;
  targetOep?: number | null;
  targetAep?: number | null;
}

function SkewEpPreviewChart({
  rows,
  peril,
  seriesMode,
}: {
  rows: UnifiedEpRow[];
  peril: string;
  seriesMode: 'BOTH' | 'OEP' | 'AEP';
}) {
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

    const oepTargetPts = rows
      .filter((r) => r.targetOep != null && r.targetOep > 0)
      .map((r) => [r.returnPeriod, r.targetOep]);
    const aepTargetPts = rows
      .filter((r) => r.targetAep != null && r.targetAep > 0)
      .map((r) => [r.returnPeriod, r.targetAep]);
    const hasCurrentOep = rows.some((r) => r.currentOep != null && Math.abs(r.currentOep - r.beforeOep) > 1e-3);

    const series: echarts.SeriesOption[] = [];
    if (seriesMode === 'BOTH' || seriesMode === 'OEP') {
      series.push(
        {
          name: 'Original OEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#94a3b8', width: 2, type: 'dashed' },
          itemStyle: { color: '#94a3b8' },
          data: rows.map((r) => [r.returnPeriod, r.beforeOep]),
        },
        ...(hasCurrentOep
          ? [
              {
                name: 'Current Adj OEP',
                type: 'line' as const,
                smooth: true,
                lineStyle: { color: '#e8a84a', width: 1.8 },
                itemStyle: { color: '#e8a84a' },
                data: rows.map((r) => [r.returnPeriod, r.currentOep ?? r.beforeOep]),
              },
            ]
          : []),
        {
          name: 'Proposed OEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#0f766e', width: 2.5 },
          itemStyle: { color: '#0f766e' },
          data: rows.map((r) => [r.returnPeriod, r.afterOep]),
        },
        ...(oepTargetPts.length > 0
          ? [
              {
                name: 'OEP Targets',
                type: 'scatter' as const,
                symbolSize: 8,
                itemStyle: { color: '#10b981', borderColor: '#fff', borderWidth: 1 },
                data: oepTargetPts,
              },
            ]
          : []),
      );
    }

    if (seriesMode === 'BOTH' || seriesMode === 'AEP') {
      series.push(
        {
          name: 'Original AEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#cbd5e1', width: 2, type: 'dotted' },
          itemStyle: { color: '#64748b' },
          data: rows.map((r) => [r.returnPeriod, r.beforeAep]),
        },
        {
          name: 'Proposed AEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#1d4ed8', width: 2.6 },
          itemStyle: { color: '#1d4ed8' },
          data: rows.map((r) => [r.returnPeriod, r.afterAep]),
        },
        ...(aepTargetPts.length > 0
          ? [
              {
                name: 'AEP Targets',
                type: 'scatter' as const,
                symbol: 'diamond',
                symbolSize: 9,
                itemStyle: { color: '#4f46e5', borderColor: '#fff', borderWidth: 1 },
                data: aepTargetPts,
              },
            ]
          : []),
      );
    }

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
        name: `${peril} Ground-Up Loss ($M)`,
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `$${v}M` },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series,
    });

    const onResize = () => chart?.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart?.dispose();
    };
  }, [rows, peril, seriesMode]);

  return <div ref={ref} data-testid="skew-ep-preview-chart" style={{ width: '100%', height: 255, marginBottom: 10 }} />;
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
  const [chartSeriesMode, setChartSeriesMode] = useState<'BOTH' | 'OEP' | 'AEP'>('BOTH');
  const [yeltRpKey, setYeltRpKey] = useState<string>('');
  const [yeltSev, setYeltSev] = useState<string>('1.0');
  const [yeltFreq, setYeltFreq] = useState<string>('1.0');
  const [yeltFreqMode, setYeltFreqMode] = useState<DealFreqMode>('NEGATIVE_BINOMIAL');
  const [yeltDispersion, setYeltDispersion] = useState<string>('2.5');
  const [yeltSeed, setYeltSeed] = useState<string>('2027');
  const [yeltAepTargets, setYeltAepTargets] = useState<Array<{ rp: string; loss: string }>>([]);
  const [yeltPreview, setYeltPreview] = useState<DealYeltReshapeResponse | null>(null);
  const [weights, setWeights] = useState<Record<string, { cat: number; burn: number; pareto: number }>>({});
  const [saveMsg, setSaveMsg] = useState<string | null>(null);

  // Decoupled interactive Skew Adjusted View workbench state
  const paretoStart = mimicParetoDefaults();
  const [skewOpen, setSkewOpen] = useState(false);
  const [mimicMode, setMimicMode] = useState<SkewMimicMode>(paretoStart.mimicMode);
  const [skewStrengthPct, setSkewStrengthPct] = useState<number>(paretoStart.blendWeightPct);
  const [calibrationMode, setCalibrationMode] = useState<CalibrationMode>(paretoStart.calibrationMode);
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
    mutationFn: async (opts: {
      apply: boolean;
      reset?: boolean;
      blendWeightPct?: number;
      calibrationMode?: CalibrationMode;
      mimicMode?: SkewMimicMode;
    }) => {
      const body = buildCalibrateUpliftBody({
        programmeId,
        peril: selectedPeril || 'ALL',
        graph: draftGraph,
        mimicMode: opts.mimicMode ?? mimicMode,
        blendWeightPct: opts.blendWeightPct ?? skewStrengthPct,
        calibrationMode: opts.calibrationMode ?? calibrationMode,
        model: activeModel,
        targetRpCurve: parsedTargetCurve,
        apply: opts.apply,
        reset: Boolean(opts.reset),
      });
      try {
        return await postJson<CalibrateUpliftResponse>(
          `/api/programmes/${encodeURIComponent(programmeId)}/calibrate-uplift`,
          body,
        );
      } catch (err) {
        const msg = String((err as Error)?.message ?? '');
        if (!/not found|404/i.test(msg)) throw err;
        // Fallback when the calibrate route is not on this build yet: write the preview curve through the uplift save.
        if (opts.apply) {
          const explicit = Object.prototype.hasOwnProperty.call(body, 'regionPerilKeys');
          const perilKeys = (programme.regionPerils ?? []).filter(
            (rp) => !selectedPeril || selectedPeril === 'ALL' || rp.toUpperCase().endsWith(`-${selectedPeril}`),
          );
          const targetRps = explicit ? (body.regionPerilKeys as string[]) : perilKeys;
          if (targetRps.length === 0) {
            throw new Error('No in-scope region-perils for this peril on the structure.');
          }
          const existingRules = (programme.upliftSet?.rules ?? []).filter(
            (r) => !targetRps.includes(r.regionPerilKey),
          );
          const source = body.calibrationSource === 'PARETO' ? 'PARETO' : null;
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
                  ...(source
                    ? {
                        calibrationSource: 'PARETO' as const,
                        calibrationMode: (body.calibrationMode as CalibrationMode) ?? null,
                        frequencyFactor: previewData?.frequencyFactor ?? null,
                      }
                    : {}),
                })),
              ];
          await api.updateUplifts(programmeId, nextRules);
          return {
            programmeId,
            peril: selectedPeril || 'ALL',
            matchedRegionPerils: targetRps,
            blendWeightPct: Number(body.blendWeightPct),
            curvePoints: opts.reset ? [] : (previewData?.curvePoints ?? []),
            epPreview: previewData?.epPreview ?? [],
            unadjustedAal: previewData?.unadjustedAal ?? 0,
            currentAdjustedAal: previewData?.currentAdjustedAal ?? 0,
            proposedAdjustedAal: previewData?.proposedAdjustedAal ?? 0,
            applied: true,
            frequencyFactor: source ? previewData?.frequencyFactor ?? null : null,
            calibrationMode: (body.calibrationMode as CalibrationMode) ?? 'OEP',
            note: opts.reset ? 'Reset the in-scope uplift to unadjusted (1.0×).' : 'Applied curve to the adjusted view.',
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

  const invalidateProgrammeAnalytics = () => {
    qc.invalidateQueries({ queryKey: ['programmes'] });
    qc.invalidateQueries({ queryKey: ['dagEval'] });
    qc.invalidateQueries({ queryKey: ['deal-analytics', programmeId] });
    qc.invalidateQueries({ queryKey: ['deal-analytics'] });
    qc.invalidateQueries({ queryKey: ['contractLayers', programmeId] });
    qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['portfolio'] });
    qc.invalidateQueries({ queryKey: ['layerPerilCatEl', programmeId] });
    qc.invalidateQueries({ queryKey: ['simSets'] });
  };

  const parseTargetList = (list: Array<{ rp: string; loss: string }>) =>
    list
      .map((t) => ({ returnPeriod: Number(t.rp), targetLoss: Number(t.loss) }))
      .filter(
        (t) =>
          Number.isFinite(t.returnPeriod) &&
          t.returnPeriod > 1 &&
          Number.isFinite(t.targetLoss) &&
          t.targetLoss >= 0,
      );

  const parsedAepTargets = useMemo(
    () => parseTargetList(yeltAepTargets),
    [yeltAepTargets],
  );

  const sevNum = Number(yeltSev) || 1.0;
  const freqNum = Number(yeltFreq) || 1.0;
  const usesDealYeltMode =
    Math.abs(freqNum - 1.0) > 1e-4 ||
    Math.abs(sevNum - 1.0) > 1e-4 ||
    parsedAepTargets.length > 0;

  const effectiveScopeKey = yeltRpKey || selectedPeril || 'ALL';

  const dealReshapeMut = useMutation({
    mutationFn: (applyToProgramme: boolean) =>
      postJson<DealYeltReshapeResponse>(
        `/api/programmes/${encodeURIComponent(programmeId)}/reshape-yelt`,
        {
          regionPerilKey: effectiveScopeKey,
          severityFactor: sevNum,
          frequencyFactor: freqNum,
          frequencyMode: yeltFreqMode,
          clusteringDispersion: Number(yeltDispersion) || 2.5,
          oepTargets: parsedTargetCurve,
          aepTargets: parsedAepTargets,
          seed: Number(yeltSeed) || 2027,
          applyToProgramme,
        },
      ),
    onSuccess: (res, apply) => {
      setYeltPreview(res);
      setPreviewData(null);
      if (apply) {
        invalidateProgrammeAnalytics();
        setSaveMsg(
          `Applied deal-specific YELT (${res.savedName ?? res.savedSimSetId}) to this programme only — all other deals stay unmodified and roll up cleanly.`,
        );
      }
    },
  });

  const resetYeltMut = useMutation({
    mutationFn: () =>
      postJson<{ programmeId: string; simSetId: string }>(
        `/api/programmes/${encodeURIComponent(programmeId)}/reset-yelt`,
        {},
      ),
    onSuccess: (res) => {
      setYeltPreview(null);
      invalidateProgrammeAnalytics();
      setSaveMsg(`Reset this programme's modeling back to base Simulation Set (${res.simSetId}).`);
    },
  });

  const unifiedPreviewRows: UnifiedEpRow[] = useMemo(() => {
    if (yeltPreview && yeltPreview.curve.length > 0) {
      const oepMap = new Map(parsedTargetCurve.map((p) => [Math.round(p.returnPeriod), p.targetLoss]));
      const aepMap = new Map(parsedAepTargets.map((p) => [Math.round(p.returnPeriod), p.targetLoss]));
      return yeltPreview.curve.map((r) => ({
        returnPeriod: r.returnPeriod,
        beforeOep: r.beforeOep,
        afterOep: r.afterOep,
        beforeAep: r.beforeAep,
        afterAep: r.afterAep,
        targetOep: oepMap.get(r.returnPeriod) ?? null,
        targetAep: aepMap.get(r.returnPeriod) ?? null,
      }));
    }
    if (previewData && previewData.epPreview.length > 0) {
      return previewData.epPreview.map((r) => ({
        returnPeriod: r.returnPeriod,
        beforeOep: r.unadjustedOep,
        currentOep: r.currentAdjustedOep,
        afterOep: r.proposedAdjustedOep,
        beforeAep: r.unadjustedAep,
        afterAep: r.proposedAdjustedAep,
        targetOep: r.targetOep,
        targetAep: null,
      }));
    }
    return [];
  }, [yeltPreview, previewData, parsedTargetCurve, parsedAepTargets]);

  const isPreviewPending = runCalibrateMut.isPending || dealReshapeMut.isPending;
  const layerTargetsReady =
    calibrationMode === 'LAYER_EL' &&
    mimicMode === 'PARETO' &&
    layerElCalibrationTargets(draftGraph, activeModel).length > 0;

  const handleUnifiedPreview = () => {
    if (usesDealYeltMode) {
      dealReshapeMut.mutate(false);
    } else {
      setYeltPreview(null);
      runCalibrateMut.mutate({ apply: false });
    }
  };

  const handleUnifiedApply = () => {
    if (usesDealYeltMode) {
      dealReshapeMut.mutate(true);
    } else {
      setYeltPreview(null);
      runCalibrateMut.mutate({ apply: true });
    }
  };

  const handleUnifiedReset = () => {
    setYeltSev('1.0');
    setYeltFreq('1.0');
    setYeltAepTargets([]);
    setYeltPreview(null);
    runCalibrateMut.mutate({ apply: true, reset: true });
    if (programme.simSetId?.startsWith('sim-reshaped-')) {
      resetYeltMut.mutate();
    }
  };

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
      {dealReshapeMut.isError && (
        <div className="error-banner" style={{ marginBottom: 8 }}>
          {String((dealReshapeMut.error as Error).message)}
        </div>
      )}
      {resetYeltMut.isError && (
        <div className="error-banner" style={{ marginBottom: 8 }}>
          {String((resetYeltMut.error as Error).message)}
        </div>
      )}

      {/* Unified Interactive Adjusted View Curve Shaper (Severity, Frequency, Clustering, OEP & AEP Targets + Visual EP Graph) */}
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
          {/* Top header: title, Deal YELT status, and quick curve-mimic presets */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10, paddingBottom: 8, borderBottom: '1px solid var(--border)' }}>
            <div>
              <strong style={{ fontSize: 12.5, color: 'var(--accent-soft)' }}>
                Deal Curve Shaper (Severity, Frequency &amp; Clustering) — {effectiveScopeKey}
              </strong>
              <div style={{ fontSize: 11, color: 'var(--text-muted)', display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', marginTop: 2 }}>
                <span>
                  Deal YELT: <code>{programme.simSetId}</code>
                </span>
                {programme.simSetId?.startsWith('sim-reshaped-') && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    style={{ fontSize: 10.5, padding: '1px 7px' }}
                    disabled={resetYeltMut.isPending}
                    onClick={() => resetYeltMut.mutate()}
                  >
                    {resetYeltMut.isPending ? 'Resetting…' : 'Reset to Base YELT'}
                  </button>
                )}
              </div>
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              <button
                type="button"
                className={`tab ${mimicMode === 'PARETO' ? 'active' : ''}`}
                disabled={!activeModel}
                title={activeModel ? `Match the structure's layer expected loss to the saved ${activeModel.modelFamily} curve` : 'Save a Pareto/GPD fit in Burn & Claims first'}
                onClick={() => {
                  const next = mimicParetoDefaults();
                  setMimicMode(next.mimicMode);
                  setSkewStrengthPct(next.blendWeightPct);
                  setCalibrationMode(next.calibrationMode);
                  runCalibrateMut.mutate({
                    apply: false,
                    blendWeightPct: next.blendWeightPct,
                    calibrationMode: next.calibrationMode,
                    mimicMode: next.mimicMode,
                  });
                }}
              >
                Mimic {activeModel ? activeModel.modelFamily : 'Pareto'}
              </button>
              <button
                type="button"
                className={`tab ${mimicMode === 'BURN' ? 'active' : ''}`}
                disabled={!activeModel || !(activeModel.trendedEvents?.length)}
                onClick={() => {
                  setMimicMode('BURN');
                  setCalibrationMode('OEP');
                  runCalibrateMut.mutate({ apply: false, calibrationMode: 'OEP', mimicMode: 'BURN' });
                }}
              >
                Mimic Historical Burn
              </button>
              <button
                type="button"
                className={`tab ${mimicMode === 'CUSTOM' ? 'active' : ''}`}
                onClick={() => {
                  setMimicMode('CUSTOM');
                  setCalibrationMode('OEP');
                }}
              >
                Custom Targets
              </button>
            </div>
          </div>

          {mimicMode === 'PARETO' && !usesDealYeltMode && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Calibration</span>
              <button
                type="button"
                className={`tab ${calibrationMode === 'LAYER_EL' ? 'active' : ''}`}
                data-testid="calibration-mode-layer-el"
                onClick={() => setCalibrationMode('LAYER_EL')}
              >
                Layer EL (recommended)
              </button>
              <button
                type="button"
                className={`tab ${calibrationMode === 'OEP' ? 'active' : ''}`}
                data-testid="calibration-mode-oep"
                onClick={() => setCalibrationMode('OEP')}
              >
                OEP curve
              </button>
              <span style={{ fontSize: 11, color: 'var(--text-muted)', maxWidth: 520 }}>
                Layer EL fits the structure's layers so cat model expected loss lines up with the fitted Pareto. The platform writes that curve only on in-scope region-perils.
              </span>
            </div>
          )}

          {/* Row 1: Severity, Frequency, Clustering & Scope controls all in one place */}
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 10 }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
              Scope / Region-Peril
              <select
                aria-label="Deal Region-Peril"
                value={yeltRpKey || selectedPeril || 'ALL'}
                onChange={(e) => setYeltRpKey(e.target.value)}
                style={{ minWidth: 136 }}
              >
                <option value="ALL">ALL Region-Perils</option>
                {availablePerils.map((p) => (
                  <option key={`p-${p}`} value={p}>
                    Peril: {p}
                  </option>
                ))}
                {(programme.regionPerils ?? []).map((rp) => (
                  <option key={`rp-${rp}`} value={rp}>
                    {rp}
                  </option>
                ))}
              </select>
            </label>

            <label
              style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
              title="Flat severity multiplier on matching events (1.0 = unchanged)."
            >
              Severity ×
              <input
                aria-label="Deal Severity Multiplier"
                type="number"
                step="0.05"
                min="0.1"
                max="10"
                value={yeltSev}
                onChange={(e) => setYeltSev(e.target.value)}
                style={{ width: 68 }}
              />
            </label>

            <label
              style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
              title="Annual event frequency multiplier (>1 clones real events; <1 thins events). Key driver for Aggregate XL."
            >
              Frequency ×
              <input
                aria-label="Deal Frequency Multiplier"
                type="number"
                step="0.05"
                min="0.1"
                max="5"
                value={yeltFreq}
                onChange={(e) => setYeltFreq(e.target.value)}
                style={{ width: 68 }}
              />
            </label>

            <label
              style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
              title="Poisson: independent random years. Clustered NegBin: bursty active seasons (ideal for SCS/wildfire aggregates). Year-Block: clones whole active seasons, preserving correlation."
            >
              Frequency Mode
              <select
                aria-label="Deal Frequency Mode"
                value={yeltFreqMode}
                onChange={(e) => setYeltFreqMode(e.target.value as DealFreqMode)}
                style={{ minWidth: 158 }}
              >
                <option value="POISSON">Uniform (Poisson)</option>
                <option value="NEGATIVE_BINOMIAL">Clustered (NegBin)</option>
                <option value="YEAR_BLOCK">Year-Block Resampling</option>
              </select>
            </label>

            {yeltFreqMode === 'NEGATIVE_BINOMIAL' && (
              <label
                style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
                title="Variance-to-Mean ratio D = Var(N)/E[N]. 1.0 = Poisson; 2.5–4.0 = clustered burst seasons."
              >
                Dispersion (D)
                <input
                  aria-label="Deal Clustering Dispersion"
                  type="number"
                  step="0.25"
                  min="1.0"
                  max="20"
                  value={yeltDispersion}
                  onChange={(e) => setYeltDispersion(e.target.value)}
                  style={{ width: 68 }}
                />
              </label>
            )}

            {mimicMode !== 'CUSTOM' && !usesDealYeltMode && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
                <span>Pull Toward Target ({skewStrengthPct}%)</span>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <input
                    type="range"
                    min={10}
                    max={100}
                    step={5}
                    value={skewStrengthPct}
                    onChange={(e) => setSkewStrengthPct(Number(e.target.value))}
                    style={{ width: 120 }}
                    aria-label="Pull toward target"
                  />
                  <button type="button" className="btn btn-ghost" style={{ fontSize: 10.5, padding: '2px 6px' }} onClick={() => setSkewStrengthPct(100)}>
                    100% match
                  </button>
                  <button type="button" className="btn btn-ghost" style={{ fontSize: 10.5, padding: '2px 6px' }} onClick={() => setSkewStrengthPct(50)}>
                    50% credibility
                  </button>
                </div>
              </div>
            )}

            <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
              Seed
              <input
                type="number"
                step="1"
                value={yeltSeed}
                onChange={(e) => setYeltSeed(e.target.value)}
                style={{ width: 68 }}
              />
            </label>
          </div>

          {/* Row 2: OEP Return-Period Targets ($M) + AEP Targets ($M) */}
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 8 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)', fontWeight: 600, paddingBottom: 6 }}>
              OEP Targets ($M):
            </span>
            {EDITABLE_RPS.map((rp) => (
              <label key={rp} style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10.5, color: 'var(--text-muted)' }}>
                1-in-{rp}yr
                <input
                  type="number"
                  step="1"
                  placeholder="Auto"
                  value={customTargets[rp] ?? ''}
                  onChange={(e) => {
                    const v = e.target.value;
                    setCustomTargets((prev) => ({ ...prev, [rp]: v }));
                    setMimicMode('CUSTOM');
                    setCalibrationMode('OEP');
                  }}
                  style={{ width: 70, textAlign: 'right', fontSize: 11 }}
                />
              </label>
            ))}
            <button
              type="button"
              className="btn btn-ghost"
              style={{ fontSize: 11, padding: '4px 9px' }}
              title="Add Aggregate Exceedance Probability (AEP) target points for Aggregate XL deals."
              onClick={() =>
                setYeltAepTargets((prev) => [
                  ...prev,
                  { rp: prev.length === 0 ? '5' : prev.length === 1 ? '10' : '25', loss: '' },
                ])
              }
            >
              + Add AEP Target
            </button>
          </div>

          {yeltAepTargets.length > 0 && (
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
              <span style={{ fontSize: 11, color: '#1d4ed8', fontWeight: 600 }}>AEP Targets ($M):</span>
              {yeltAepTargets.map((t, idx) => (
                <div
                  key={idx}
                  style={{
                    display: 'inline-flex',
                    gap: 4,
                    alignItems: 'center',
                    background: 'var(--surface-1)',
                    padding: '3px 6px',
                    borderRadius: 6,
                    border: '1px solid rgba(29,78,216,0.28)',
                  }}
                >
                  <span style={{ fontSize: 11 }}>1-in-</span>
                  <input
                    type="number"
                    aria-label={`Deal AEP target ${idx + 1} return period`}
                    value={t.rp}
                    onChange={(e) =>
                      setYeltAepTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, rp: e.target.value } : r)))
                    }
                    style={{ width: 48, fontSize: 11 }}
                  />
                  <span style={{ fontSize: 11 }}>yr →</span>
                  <input
                    type="number"
                    step="0.5"
                    aria-label={`Deal AEP target ${idx + 1} loss`}
                    placeholder="$M"
                    value={t.loss}
                    onChange={(e) =>
                      setYeltAepTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, loss: e.target.value } : r)))
                    }
                    style={{ width: 64, fontSize: 11 }}
                  />
                  <button
                    type="button"
                    className="btn btn-ghost"
                    style={{ padding: '1px 5px', fontSize: 10 }}
                    onClick={() => setYeltAepTargets((prev) => prev.filter((_, j) => j !== idx))}
                  >
                    ×
                  </button>
                </div>
              ))}
            </div>
          )}

          {/* Row 3: Unified Preview, Apply & Reset Action Bar */}
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={isPreviewPending}
              onClick={handleUnifiedPreview}
            >
              {isPreviewPending ? 'Updating Preview…' : 'Preview Full EP Curve'}
            </button>
            <button
              type="button"
              className="btn"
              disabled={isPreviewPending || (!usesDealYeltMode && parsedTargetCurve.length === 0 && !layerTargetsReady)}
              onClick={handleUnifiedApply}
            >
              {isPreviewPending
                ? 'Applying…'
                : usesDealYeltMode
                  ? `Apply to This Programme Only (Deal YELT · ${effectiveScopeKey})`
                  : `Apply Severity Curve to Adjusted View (${selectedPeril || 'ALL'})`}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={isPreviewPending || resetYeltMut.isPending}
              onClick={handleUnifiedReset}
            >
              Reset {selectedPeril || 'Deal'} to Unadjusted
            </button>
            <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
              {usesDealYeltMode
                ? 'Saves a deal-specific YELT (frequency/clustering/AEP) for this programme only — rolls up cleanly with unmodified deals.'
                : layerTargetsReady
                  ? 'Matches layer expected loss on the structure’s in-scope region-perils and writes a Pareto-fitted severity curve.'
                  : 'Updates the uplift severity curve on the structure’s in-scope region-perils.'}
            </span>
          </div>

          {/* Visual EP Graph + Diagnostics Strip + Summary Table */}
          {unifiedPreviewRows.length > 0 && (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', fontSize: 11, marginBottom: 8, padding: '7px 10px', borderRadius: 6, background: 'var(--surface-1)', border: '1px solid var(--border)' }}>
                <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                  {yeltPreview ? (
                    <>
                      <span>AAL: <b>{fmtNum(yeltPreview.beforeAal, 2)} {yeltPreview.unitLabel}</b> → <b style={{ color: 'var(--accent)' }}>{fmtNum(yeltPreview.afterAal, 2)} {yeltPreview.unitLabel}</b></span>
                      <span>Events ({yeltPreview.regionPerilKey}): <b>{fmtInt(yeltPreview.beforeEvents)}</b> → <b>{fmtInt(yeltPreview.afterEvents)}</b></span>
                      {yeltPreview.beforeMultiEventYrPct != null && yeltPreview.afterMultiEventYrPct != null && (
                        <span>Multi-Event Yrs (≥2): <b>{fmtNum(yeltPreview.beforeMultiEventYrPct, 1)}%</b> → <b style={{ color: '#1d4ed8' }}>{fmtNum(yeltPreview.afterMultiEventYrPct, 1)}%</b></span>
                      )}
                      {yeltPreview.beforeAepOep10yr != null && yeltPreview.afterAepOep10yr != null && (
                        <span>10yr AEP/OEP: <b>{fmtNum(yeltPreview.beforeAepOep10yr, 2)}×</b> → <b style={{ color: '#1d4ed8' }}>{fmtNum(yeltPreview.afterAepOep10yr, 2)}×</b></span>
                      )}
                    </>
                  ) : previewData ? (
                    <>
                      <span>Unadjusted AAL: <b>{fmtMoneyM(previewData.unadjustedAal, 2)}</b></span>
                      <span>Current Adj AAL: <b>{fmtMoneyM(previewData.currentAdjustedAal, 2)}</b></span>
                      <span>Proposed Adj AAL: <b style={{ color: 'var(--accent)' }}>{fmtMoneyM(previewData.proposedAdjustedAal, 2)}</b></span>
                      {previewData.curvePoints.length > 0 && (
                        <span style={{ color: 'var(--text-muted)' }}>
                          Factors: {previewData.curvePoints.map((c) => `${fmtMoneyM(c.lossThreshold, 0)}→${c.factor.toFixed(2)}×`).join(', ')}
                        </span>
                      )}
                    </>
                  ) : null}
                </div>
                <div style={{ display: 'flex', gap: 4 }}>
                  {(['BOTH', 'OEP', 'AEP'] as const).map((m) => (
                    <button
                      key={m}
                      type="button"
                      className={chartSeriesMode === m ? 'btn' : 'btn btn-ghost'}
                      style={{ fontSize: 10.5, padding: '2px 7px' }}
                      onClick={() => setChartSeriesMode(m)}
                    >
                      {m === 'BOTH' ? 'OEP & AEP' : `${m} Only`}
                    </button>
                  ))}
                </div>
              </div>

              <SkewEpPreviewChart
                rows={unifiedPreviewRows}
                peril={effectiveScopeKey}
                seriesMode={chartSeriesMode}
              />

              <div className="table-wrap">
                <table className="dense-table">
                  <thead>
                    <tr>
                      <th>Return Period</th>
                      <th className="num">Original OEP</th>
                      <th className="num">Proposed OEP</th>
                      <th className="num">Original AEP</th>
                      <th className="num">Proposed AEP</th>
                    </tr>
                  </thead>
                  <tbody>
                    {unifiedPreviewRows.map((r) => (
                      <tr key={r.returnPeriod}>
                        <td>1-in-{r.returnPeriod} yr</td>
                        <td className="num">{fmtMoneyM(r.beforeOep, 2)}</td>
                        <td className="num" style={{ fontWeight: 600, color: '#0f766e' }}>
                          {fmtMoneyM(r.afterOep, 2)}
                        </td>
                        <td className="num">{fmtMoneyM(r.beforeAep, 2)}</td>
                        <td className="num" style={{ fontWeight: 600, color: '#1d4ed8' }}>
                          {fmtMoneyM(r.afterAep, 2)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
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
