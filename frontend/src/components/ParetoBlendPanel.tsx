import * as echarts from 'echarts';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { chartTheme } from './chartTheme';
import { escapeHtml } from '../utils/escapeHtml';
import { fmtNum, fmtPct, moneyIn } from '../utils/format';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import {
  cappedAnnualEl,
  fitTruncatedLognormal,
  loadProgrammePerilModels,
  saveProgrammePerilModels,
  type CurveFamily,
  type FittedPerilModel,
} from '../utils/paretoMath';

export type { CurveFamily };

export interface ParetoEventInput {
  year: number;
  eventName: string;
  peril: string;
  regionPeril: string;
  lossM: number;
  included?: boolean;
}

export interface ParetoRpPoint {
  returnPeriod: number;
  severityM: number;
}

export interface ParetoLayerResult {
  layerId: string;
  layerCode: string;
  label: string;
  attachment: number;
  limit: number;
  modeledElM: number | null;
  histBurnElM: number | null;
  paretoElM: number;
  paretoLrPct: number | null;
}

export interface ParetoFitResponse {
  programmeId: string;
  modelFamily: CurveFamily;
  thresholdM: number;
  nExceedances: number;
  numYears: number;
  annualFrequencyLambda: number;
  alpha: number | null;
  xi: number | null;
  sigma: number | null;
  mu: number | null;
  ksStat: number;
  returnPeriodCurve: ParetoRpPoint[];
  layers: ParetoLayerResult[];
  note: string;
}

export interface LayerElBlendItem {
  layerId: string;
  catModelWeight: number;
  histBurnWeight: number;
  paretoWeight: number;
  histBurnElM: number | null;
  paretoElM: number | null;
  paretoModel: string | null;
}

export interface LayerPerilElFitItem {
  layerId: string;
  peril: string;
  catModelEl100M: number | null;
  histBurnEl100M: number | null;
  paretoEl100M: number | null;
  paretoModel: string | null;
  catModelWeight: number;
  histBurnWeight: number;
  paretoWeight: number;
}

interface LayerPerilCatElRow {
  layerId: string;
  totalCatEl100M: number;
  byPeril: Record<string, number>;
}

interface ContractLayerBrief {
  nodeId: string;
  nodeType?: string;
  layerCode?: string;
  label: string;
  name?: string;
  attachment?: number | null;
  limit?: number | null;
  reinstatements?: number | null;
  depositPremium?: number;
  signedLine?: number;
  /** The line the losses of this layer are at. */
  ourShare?: number | null;
  expectedLoss?: number | null;
}

function ParetoFitChart({
  events,
  numYears,
  fitResult,
  layers,
  currency,
}: {
  events: ParetoEventInput[];
  numYears: number;
  fitResult: ParetoFitResponse | null;
  layers: ContractLayerBrief[];
  currency?: string;
}) {
  const { fmtMoneyM, unitM, mark } = moneyIn(currency);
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

    const sortedDesc = [...events].sort((a, b) => b.lossM - a.lossM);
    const nSpan = Math.max(1, numYears);
    const empiricalPts = sortedDesc.map((ev, idx) => {
      const rp = (nSpan + 1) / (idx + 1);
      return {
        value: [Number(rp.toFixed(2)), Number(ev.lossM.toFixed(2))],
        eventName: ev.eventName,
        year: ev.year,
        peril: ev.regionPeril || ev.peril,
      };
    });

    const curvePts = (fitResult?.returnPeriodCurve ?? []).map((p) => [p.returnPeriod, p.severityM]);

    const layerMarkLines = layers
      .filter((l) => l.nodeType !== 'ILW_OPTION' && (l.attachment ?? 0) > 0)
      .slice(0, 4)
      .map((l) => ({
        yAxis: Number(l.attachment),
        name: `${l.layerCode || l.label} Att (${fmtMoneyM(l.attachment ?? 0, 0)})`,
      }));

    const option: echarts.EChartsOption = {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'item',
        backgroundColor: chartTheme.tooltipBg,
        borderColor: chartTheme.tooltipBorder,
        textStyle: { color: chartTheme.textStrong, fontSize: 11 },
        formatter: (params: unknown) => {
          const p = params as { seriesName?: string; data?: { value?: [number, number]; eventName?: string; year?: number; peril?: string } | [number, number] };
          if (p.seriesName === 'Historical Trended Events' && p.data && !Array.isArray(p.data)) {
            const [rp, loss] = p.data.value ?? [0, 0];
            return `<strong>${escapeHtml(p.data.eventName)} (${escapeHtml(p.data.year)})</strong><br/>${escapeHtml(p.data.peril)}<br/>Trended GU: <b>${fmtMoneyM(loss, 2)}</b><br/>Empirical RP: <b>1-in-${escapeHtml(rp)} yr</b>`;
          }
          const arr = Array.isArray(p.data) ? p.data : p.data?.value;
          if (arr) {
            return `<strong>${escapeHtml(p.seriesName)}</strong><br/>1-in-${escapeHtml(arr[0])} yr: <b>${fmtMoneyM(arr[1], 2)}</b>`;
          }
          return '';
        },
      },
      legend: {
        top: 0,
        textStyle: { color: chartTheme.text, fontSize: 11 },
      },
      grid: { left: 56, right: 20, top: 32, bottom: 38 },
      xAxis: {
        type: 'log',
        name: 'Return Period (Years)',
        nameLocation: 'middle',
        nameGap: 24,
        min: 1,
        max: 250,
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `${v}yr` },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      yAxis: {
        type: 'value',
        name: `Ground-Up Loss (${unitM})`,
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `${mark}${v}M` },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series: [
        {
          name: 'Historical Trended Events',
          type: 'scatter',
          symbolSize: 8,
          itemStyle: { color: '#e8a84a', borderColor: '#fff', borderWidth: 1 },
          data: empiricalPts,
        },
        ...(curvePts.length > 0
          ? [
              {
                name: `Fitted ${fitResult?.modelFamily ?? 'PARETO'} Curve`,
                type: 'line' as const,
                smooth: true,
                symbol: 'circle',
                symbolSize: 5,
                lineStyle: { color: '#38bdf8', width: 2.5 },
                itemStyle: { color: '#38bdf8' },
                data: curvePts,
                markLine:
                  layerMarkLines.length > 0
                    ? {
                        silent: true,
                        symbol: 'none',
                        lineStyle: { type: 'dashed' as const, color: '#94a3b8', width: 1 },
                        label: { color: chartTheme.text, fontSize: 10, position: 'insideEndTop' as const, formatter: '{b}' },
                        data: layerMarkLines,
                      }
                    : undefined,
              },
            ]
          : []),
      ],
    };

    chart.setOption(option);
    const onResize = () => chart?.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart?.dispose();
    };
  }, [events, numYears, fitResult, layers, currency]);

  return (
    <div
      ref={ref}
      data-testid="pareto-fit-chart"
      style={{ width: '100%', height: 260, marginBottom: 10 }}
    />
  );
}

export function ParetoBlendPanel({
  programmeId,
  events,
  numYears,
  histBurnElByLayer,
  onRunBurn,
  burnPending = false,
  scopeFilterKeys = [],
  currency,
}: {
  programmeId: string;
  events: ParetoEventInput[];
  numYears: number;
  histBurnElByLayer?: Record<string, number>;
  onRunBurn?: () => void;
  burnPending?: boolean;
  /** Programme structure Region/Peril keys, e.g. US-TX-WS. Shown on the in-scope hint. */
  scopeFilterKeys?: string[];
  currency?: string;
}) {
  const { fmtMoneyM, unitM } = moneyIn(currency);
  const qc = useQueryClient();
  const [family, setFamily] = useState<CurveFamily>('PARETO');
  const [selectedPeril, setSelectedPeril] = useState<string>('');
  const [inScopeOnly, setInScopeOnly] = useState<boolean>(true);
  const [thresholdStr, setThresholdStr] = useState('');
  const [tailCapStr, setTailCapStr] = useState('');
  const [fitResult, setFitResult] = useState<ParetoFitResponse | null>(null);
  const [layerSort, setLayerSort] = useState<TableSort | null>(null);
  const [saveMsg, setSaveMsg] = useState<string | null>(null);

  const hasScopeFlags = useMemo(() => events.some((e) => e.included === true), [events]);
  const scopeKeys = useMemo(
    () => scopeFilterKeys.map((key) => key.trim()).filter(Boolean),
    [scopeFilterKeys],
  );
  const scopeHint = scopeKeys.length
    ? `In scope means the event's Region-Peril passes this programme structure's filter (${scopeKeys.join(', ')}).`
    : "In scope means the event's Region-Peril passes this programme structure's filter.";
  const scopedEvents = useMemo(
    () => (inScopeOnly && hasScopeFlags ? events.filter((e) => e.included !== false) : events),
    [events, inScopeOnly, hasScopeFlags],
  );

  const perilOptions = useMemo(() => {
    const counts = new Map<string, number>();
    for (const ev of scopedEvents) {
      const p = (ev.peril || 'ALL').toUpperCase();
      counts.set(p, (counts.get(p) ?? 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [scopedEvents]);

  useEffect(() => {
    if (perilOptions.length === 0) {
      setSelectedPeril('ALL');
      return;
    }
    if (!selectedPeril || (selectedPeril !== 'ALL' && !perilOptions.some(([p]) => p === selectedPeril))) {
      setSelectedPeril(perilOptions[0][0]);
    }
  }, [perilOptions, selectedPeril]);

  const filteredEvents = useMemo(() => {
    if (!selectedPeril || selectedPeril === 'ALL') return scopedEvents;
    return scopedEvents.filter((ev) => (ev.peril || 'ALL').toUpperCase() === selectedPeril);
  }, [scopedEvents, selectedPeril]);

  const layersQ = useQuery({
    queryKey: ['contractLayers', programmeId],
    queryFn: () => fetchJson<ContractLayerBrief[]>(`/api/contracts/${encodeURIComponent(programmeId)}/layers`),
    staleTime: 30_000,
  });
  const layers = Array.isArray(layersQ.data) ? layersQ.data : [];

  const existingBlendsQ = useQuery({
    queryKey: ['layerElBlends', programmeId],
    queryFn: () => fetchJson<LayerElBlendItem[]>(`/api/programmes/${encodeURIComponent(programmeId)}/el-blends`),
    staleTime: 30_000,
  });

function fitParetoLocal(
  programmeId: string,
  losses: number[],
  numYears: number,
  family: CurveFamily,
  thresholdInput: number | null,
  tailCap: number | null,
  layers: ContractLayerBrief[],
  histBurnElByLayer?: Record<string, number>,
  lossYears?: number[],
): ParetoFitResponse {
  const pos = losses.filter((x) => Number.isFinite(x) && x > 1e-9).sort((a, b) => a - b);
  let u = thresholdInput != null && thresholdInput > 0 ? thresholdInput : Math.max(0.1, (pos[0] ?? 1) * 0.95);
  let exc = pos.filter((x) => x >= u);
  if (exc.length < 2) {
    u = Math.max(0.1, (pos[0] ?? 1) * 0.95);
    exc = [...pos];
  }
  const n = exc.length;
  const lam = n / Math.max(1, numYears);
  let alpha: number | null = null;
  let xi: number | null = null;
  let sigma: number | null = null;
  let mu: number | null = null;

  let surv: (x: number) => number;
  let invSurv: (p: number) => number;

  if (family === 'PARETO') {
    const logSum = exc.reduce((s, x) => s + Math.log(Math.max(x / u, 1 + 1e-9)), 0);
    alpha = Math.max(1.05, Math.min(8.0, n / Math.max(logSum, 1e-6)));
    const aVal = alpha;
    surv = (x) => (x <= u ? 1 : (u / x) ** aVal);
    invSurv = (p) => u * Math.max(p, 1e-9) ** (-1 / aVal);
  } else if (family === 'GPD') {
    const ys = exc.map((x) => x - u);
    const meanY = ys.reduce((s, y) => s + y, 0) / Math.max(1, n);
    if (n >= 3) {
      // Hosking & Wallis (1987) PWM: a1 = (1/n) sum (1 - p_j) y_(j), p_j = (j - 0.35)/n; xi = 2 - a0/(a0 - 2 a1)
      const t1 = ys.reduce((s, y, idx) => s + y * (1 - (idx + 0.65) / n), 0) / n;
      xi = Math.max(-0.25, Math.min(0.75, 2 - meanY / Math.max(meanY - 2 * t1, 1e-6)));
    } else {
      xi = 0.25;
    }
    sigma = Math.max(1e-4, meanY * (1 - xi));
    const xiVal = xi;
    const sigVal = sigma;
    surv = (x) => {
      if (x <= u) return 1;
      const y = x - u;
      if (Math.abs(xiVal) < 1e-6) return Math.exp(-y / sigVal);
      const arg = 1 + (xiVal * y) / sigVal;
      return arg <= 0 ? 0 : arg ** (-1 / xiVal);
    };
    invSurv = (p) => {
      const pc = Math.max(p, 1e-9);
      if (Math.abs(xiVal) < 1e-6) return u - sigVal * Math.log(pc);
      return u + (sigVal / xiVal) * (pc ** -xiVal - 1);
    };
  } else {
    const fitted = fitTruncatedLognormal(exc, u);
    mu = fitted.mu;
    sigma = fitted.sigma;
    const muVal = mu;
    const sigVal = sigma;
    const erf = (z: number) => {
      const sign = z < 0 ? -1 : 1;
      const x = Math.abs(z);
      const t = 1 / (1 + 0.3275911 * x);
      const y = 1 - (((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t) * Math.exp(-x * x);
      return sign * y;
    };
    // Peaks-over-threshold: condition on X >= u so S(u) = 1 and the RP curve is monotonic.
    const rawSurv = (x: number) => 0.5 * (1 - erf((Math.log(Math.max(x, 1e-9)) - muVal) / (sigVal * Math.SQRT2)));
    const sU = Math.max(1e-12, rawSurv(u));
    surv = (x) => (x <= u ? 1 : Math.min(1, rawSurv(x) / sU));
    invSurv = (p) => {
      let lo = u;
      let hi = Math.max((exc[n - 1] ?? 100) * 25, 1000);
      for (let i = 0; i < 48; i += 1) {
        const mid = 0.5 * (lo + hi);
        if (surv(mid) > p) lo = mid;
        else hi = mid;
      }
      return 0.5 * (lo + hi);
    };
  }

  let ks = 0;
  for (let i = 0; i < n; i += 1) {
    const mc = 1 - surv(exc[i]);
    ks = Math.max(ks, Math.abs((i + 1) / n - mc), Math.abs(mc - i / n));
  }

  const returnPeriodCurve: ParetoRpPoint[] = [2, 5, 10, 25, 50, 100, 250].map((rp) => {
    const ts = -Math.log(1 - 1 / rp) / Math.max(lam, 1e-9);
    let sev = ts >= 1 ? u : invSurv(ts);
    if (tailCap != null) sev = Math.min(sev, tailCap);
    return { returnPeriod: rp, severityM: Number(sev.toFixed(3)) };
  });

  const integrate = (a: number, b: number) => {
    if (b <= a + 1e-9) return 0;
    const steps = 160;
    const h = (b - a) / steps;
    let sum = 0.5 * (surv(a) + surv(b));
    for (let i = 1; i < steps; i += 1) sum += surv(a + i * h);
    return sum * h;
  };

  const layerResults: ParetoLayerResult[] = layers.map((l) => {
    const isIlw = l.nodeType === 'ILW_OPTION';
    const a = isIlw ? 0 : Math.max(0, l.attachment ?? 0);
    const lim = isIlw ? 0 : Math.max(0, l.limit ?? 0);
    const b = tailCap != null ? Math.min(a + lim, tailCap) : a + lim;
    const sev = integrate(a, b);
    const annualCap =
      l.reinstatements != null && Number.isFinite(l.reinstatements)
        ? lim * (1 + Math.max(0, l.reinstatements))
        : null;
    const paretoEl = Number(cappedAnnualEl(lam, sev, annualCap).toFixed(4));
    const yearsAlign = lossYears != null && lossYears.length === losses.length;
    let empTotal = 0;
    if (yearsAlign && annualCap != null) {
      const byYear = new Map<number, number>();
      losses.forEach((x, idx) => {
        const layerLoss = Math.min(Math.max(x - a, 0), lim);
        if (layerLoss <= 0) return;
        const year = lossYears![idx];
        byYear.set(year, Math.min(annualCap, (byYear.get(year) ?? 0) + layerLoss));
      });
      byYear.forEach((v) => {
        empTotal += v;
      });
    } else {
      empTotal = pos.reduce((acc, x) => acc + Math.min(Math.max(x - a, 0), lim), 0);
    }
    const empHistBurn = Number((empTotal / Math.max(1, numYears)).toFixed(4));
    const dep = l.depositPremium ?? 0;
    const line = l.ourShare ?? l.signedLine;
    const share = line && line > 1e-6 ? line : 1;
    const catEl100 = l.expectedLoss != null ? Number((l.expectedLoss / share).toFixed(4)) : null;
    return {
      layerId: l.nodeId,
      layerCode: l.layerCode ?? '',
      label: l.name || l.label,
      attachment: Number(a.toFixed(3)),
      limit: Number(lim.toFixed(3)),
      modeledElM: catEl100,
      histBurnElM: histBurnElByLayer?.[l.nodeId] ?? empHistBurn,
      paretoElM: paretoEl,
      paretoLrPct: dep > 1e-6 ? Number(((paretoEl / dep) * 100).toFixed(2)) : null,
    };
  });

  return {
    programmeId,
    modelFamily: family,
    thresholdM: Number(u.toFixed(3)),
    nExceedances: n,
    numYears,
    annualFrequencyLambda: Number(lam.toFixed(4)),
    alpha: alpha != null ? Number(alpha.toFixed(4)) : null,
    xi: xi != null ? Number(xi.toFixed(4)) : null,
    sigma: sigma != null ? Number(sigma.toFixed(4)) : null,
    mu: mu != null ? Number(mu.toFixed(4)) : null,
    ksStat: Number(ks.toFixed(4)),
    returnPeriodCurve,
    layers: layerResults,
    note: 'Analytical Pareto/GPD expected losses feed optional per-layer Loss Ratio blending; correlated portfolio EP/TVaR rollups remain on the 100k cat YELT.',
  };
}

  const perilCatElQ = useQuery({
    queryKey: ['layerPerilCatEl', programmeId],
    queryFn: async () => {
      try {
        const res = await fetchJson<LayerPerilCatElRow[]>(`/api/programmes/${encodeURIComponent(programmeId)}/layer-peril-el`);
        return Array.isArray(res) ? res : [];
      } catch {
        return [];
      }
    },
    staleTime: 30_000,
  });
  const perilCatByLayer = new Map((perilCatElQ.data ?? []).map((r) => [r.layerId, r]));

  const savedModelsQ = useQuery({
    queryKey: ['programmePerilModels', programmeId],
    queryFn: () => loadProgrammePerilModels(programmeId),
    staleTime: 30_000,
  });
  const savedPerilSummary = useMemo(
    () => (savedModelsQ.data ?? []).map((m) => [m.peril, m.modelFamily] as const),
    [savedModelsQ.data],
  );

  const catEl100ForLayer = (l: ContractLayerBrief, peril: string): number | null => {
    const row = perilCatByLayer.get(l.nodeId);
    if (row) {
      if (peril && peril !== 'ALL') {
        if (row.byPeril[peril] !== undefined) return row.byPeril[peril];
        return 0;
      }
      return row.totalCatEl100M;
    }
    if (l.expectedLoss == null) return null;
    const line = l.ourShare ?? l.signedLine;
    const share = line && line > 1e-6 ? line : 1;
    return Number((l.expectedLoss / share).toFixed(4));
  };

  const histBurn100ForLayer = (l: ContractLayerBrief): number => {
    if (l.nodeType === 'ILW_OPTION') return 0;
    const a = Math.max(0, l.attachment ?? 0);
    const lim = Math.max(0, l.limit ?? 0);
    if (lim <= 1e-9) return 0;
    const annualCap =
      l.reinstatements != null && Number.isFinite(l.reinstatements)
        ? lim * (1 + Math.max(0, l.reinstatements))
        : Number.POSITIVE_INFINITY;
    const byYear = new Map<number, number>();
    for (const ev of filteredEvents) {
      const layerLoss = Math.min(Math.max(ev.lossM - a, 0), lim);
      if (layerLoss > 0) {
        const cur = byYear.get(ev.year) ?? 0;
        byYear.set(ev.year, Math.min(annualCap, cur + layerLoss));
      }
    }
    let total = 0;
    byYear.forEach((v) => {
      total += v;
    });
    return Number((total / Math.max(1, numYears)).toFixed(4));
  };

  const lowestLayerAtt = useMemo(() => {
    const atts = layers.filter((l) => l.nodeType !== 'ILW_OPTION').map((l) => l.attachment ?? 0).filter((a) => a > 0);
    return atts.length > 0 ? Math.min(...atts) : null;
  }, [layers]);

  const highestLayerExhaust = useMemo(() => {
    const ex = layers.filter((l) => l.nodeType !== 'ILW_OPTION').map((l) => (l.attachment ?? 0) + (l.limit ?? 0)).filter((v) => v > 0);
    return ex.length > 0 ? Math.max(...ex) : null;
  }, [layers]);

  const fitMut = useMutation({
    mutationFn: async () => {
      const parsedThr = thresholdStr.trim() === '' ? null : Number(thresholdStr);
      const parsedCap = tailCapStr.trim() === '' ? null : Number(tailCapStr);
      const thrVal = parsedThr != null && Number.isFinite(parsedThr) && parsedThr > 0 ? parsedThr : null;
      const capVal = parsedCap != null && Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : null;
      const layerInputs = layers
        .filter((l) => l.nodeType !== 'ILW_OPTION')
        .map((l) => ({
          layerId: l.nodeId,
          layerCode: l.layerCode ?? '',
          label: l.name || l.label,
          attachment: l.attachment ?? 0,
          limit: l.limit ?? 0,
          depositPremium: l.depositPremium ?? 0,
          modeledEl: catEl100ForLayer(l, selectedPeril),
          histBurnEl: histBurnElByLayer?.[l.nodeId] ?? histBurn100ForLayer(l),
          reinstatements:
            l.reinstatements != null && Number.isFinite(l.reinstatements) ? l.reinstatements : null,
        }));
      try {
        return await postJson<ParetoFitResponse>('/api/burn-cost/fit-pareto', {
          programmeId,
          trendedLosses: filteredEvents.map((e) => e.lossM),
          lossYears: filteredEvents.map((e) => e.year),
          numYears: Math.max(1, numYears),
          thresholdM: thrVal,
          modelFamily: family,
          tailCapM: capVal,
          layers: layerInputs,
        });
      } catch (err) {
        const msg = String((err as Error)?.message ?? '');
        if (/not found|404/i.test(msg)) {
          const local = fitParetoLocal(
            programmeId,
            filteredEvents.map((e) => e.lossM),
            Math.max(1, numYears),
            family,
            thrVal,
            capVal,
            layers,
            histBurnElByLayer,
            filteredEvents.map((e) => e.year),
          );
          return {
            ...local,
            layers: local.layers.map((row) => {
              const src = layers.find((l) => l.nodeId === row.layerId);
              return src ? { ...row, modeledElM: catEl100ForLayer(src, selectedPeril) } : row;
            }),
          };
        }
        throw err;
      }
    },
    onSuccess: (res) => {
      setFitResult(res);
      setSaveMsg(null);
    },
  });

  const saveFittedMut = useMutation({
    mutationFn: async () => {
      if (!fitResult) return [];
      const perilKey = (selectedPeril || 'ALL').toUpperCase();
      const existing = savedModelsQ.data ?? [];
      const prev = existing.find((m) => m.peril === perilKey);
      const parsedCap = tailCapStr.trim() === '' ? null : Number(tailCapStr);
      const nextModel: FittedPerilModel = {
        peril: perilKey,
        modelFamily: fitResult.modelFamily,
        thresholdM: fitResult.thresholdM,
        tailCapM: parsedCap != null && Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : null,
        annualFrequencyLambda: fitResult.annualFrequencyLambda,
        alpha: fitResult.alpha,
        xi: fitResult.xi,
        sigma: fitResult.sigma,
        mu: fitResult.mu,
        numYears: fitResult.numYears,
        trendedEvents: filteredEvents.map((e) => ({ year: e.year, lossM: e.lossM })),
        catWeightPct: prev?.catWeightPct ?? 100,
        burnWeightPct: prev?.burnWeightPct ?? 0,
        paretoWeightPct: prev?.paretoWeightPct ?? 0,
      };
      const merged = [...existing.filter((m) => m.peril !== perilKey), nextModel];
      return saveProgrammePerilModels(programmeId, merged);
    },
    onSuccess: (saved) => {
      qc.setQueryData(['programmePerilModels', programmeId], saved);
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      setSaveMsg(
        `Saved ${selectedPeril} ${fitResult?.modelFamily ?? 'Pareto'} parametrization to Structuring Studio — it will now flow live through your layer attachments & limits (defaulted to 100% Cat Model until blended).`,
      );
    },
  });

  return (
    <div className="panel" data-testid="pareto-blend-panel" style={{ marginTop: 14 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
        <div>
          <div className="panel-title" style={{ marginBottom: 2 }}>
            By-Peril Statistical Curve Fitting (Pareto / GPD / Lognormal)
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Fit a severity tail by peril to trended historical events and inspect the visual fit against your layer structure. Save fitted ELs here, then optionally blend with Cat Model EL on the Pricing Output node in Structuring Studio.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Peril
            <select
              aria-label="Peril to fit"
              value={selectedPeril}
              onChange={(e) => {
                setSelectedPeril(e.target.value);
                setFitResult(null);
              }}
              style={{ fontSize: 12, minWidth: 140 }}
            >
              {perilOptions.map(([p, cnt]) => (
                <option key={p} value={p}>
                  {p} ({cnt} events)
                </option>
              ))}
              <option value="ALL">All Perils ({scopedEvents.length} events)</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Distribution
            <select
              aria-label="Severity curve family"
              value={family}
              onChange={(e) => setFamily(e.target.value as CurveFamily)}
              style={{ fontSize: 12, minWidth: 175 }}
            >
              <option value="PARETO">Pareto (Type I MLE)</option>
              <option value="GPD">Generalized Pareto (GPD PWM)</option>
              <option value="LOGNORMAL">Lognormal (MLE)</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Threshold ({unitM})
            <input
              type="number"
              step="1"
              placeholder="Auto"
              value={thresholdStr}
              onChange={(e) => setThresholdStr(e.target.value)}
              style={{ width: 105, fontSize: 12 }}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
            Tail Cap ({unitM})
            <input
              type="number"
              step="10"
              placeholder="None"
              value={tailCapStr}
              onChange={(e) => setTailCapStr(e.target.value)}
              style={{ width: 105, fontSize: 12 }}
            />
          </label>
          {hasScopeFlags && (
            <label
              title={scopeHint}
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'flex-start',
                gap: 2,
                fontSize: 11,
                color: 'var(--text-muted)',
                paddingBottom: 6,
              }}
            >
              <span style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <input
                  type="checkbox"
                  checked={inScopeOnly}
                  aria-describedby="pareto-in-scope-hint"
                  title={scopeHint}
                  onChange={(e) => {
                    setInScopeOnly(e.target.checked);
                    setFitResult(null);
                  }}
                />
                In-scope events only
              </span>
              <span id="pareto-in-scope-hint" className="pareto-scope-hint">
                {scopeHint}
              </span>
            </label>
          )}
          {filteredEvents.length === 0 && onRunBurn ? (
            <button
              type="button"
              className="btn"
              onClick={onRunBurn}
              disabled={burnPending}
            >
              {burnPending ? 'Loading Events…' : 'Load Historical Burn Events'}
            </button>
          ) : (
            <button
              type="button"
              className="btn"
              onClick={() => fitMut.mutate()}
              disabled={fitMut.isPending || filteredEvents.length === 0}
            >
              {fitMut.isPending ? 'Fitting…' : `Fit ${family} (${filteredEvents.length} ${selectedPeril} events)`}
            </button>
          )}
        </div>
      </div>

      {fitMut.isError && <div className="error-banner">{String((fitMut.error as Error).message)}</div>}
      {saveFittedMut.isError && <div className="error-banner">{String((saveFittedMut.error as Error).message)}</div>}
      {saveMsg && <div className="success-banner" style={{ marginBottom: 8 }}>{saveMsg}</div>}
      {savedPerilSummary.length > 0 && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 8, fontSize: 11 }}>
          <span style={{ color: 'var(--text-muted)' }}>Saved Peril Fits (100% basis):</span>
          {savedPerilSummary.map(([p, mod]) => (
            <span key={p} className="badge">{p}: {mod}</span>
          ))}
        </div>
      )}

      {filteredEvents.length > 0 && (
        <ParetoFitChart
          events={filteredEvents}
          numYears={numYears}
          fitResult={fitResult}
          layers={layers}
          currency={currency}
        />
      )}

      {fitResult && (
        <div style={{ marginBottom: 12 }}>
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              gap: 14,
              padding: '8px 10px',
              borderRadius: 6,
              background: 'var(--surface-2)',
              border: '1px solid var(--surface-3)',
              fontSize: 11,
              marginBottom: 8,
            }}
          >
            <span>Peril: <b>{selectedPeril}</b></span>
            <span>Threshold u: <b>{fmtMoneyM(fitResult.thresholdM, 2)}</b></span>
            <span>Exceedances: <b>{fitResult.nExceedances}</b> ({fitResult.numYears} yrs)</span>
            <span>Annual Freq λ: <b>{fmtNum(fitResult.annualFrequencyLambda, 3)}/yr</b></span>
            {fitResult.alpha != null && <span>Pareto α: <b>{fmtNum(fitResult.alpha, 3)}</b></span>}
            {fitResult.xi != null && <span>GPD ξ: <b>{fmtNum(fitResult.xi, 3)}</b></span>}
            {fitResult.sigma != null && <span>Scale σ: <b>{fmtNum(fitResult.sigma, 3)}</b></span>}
            {fitResult.mu != null && <span>Log-Mean μ: <b>{fmtNum(fitResult.mu, 3)}</b></span>}
            <span>KS Stat: <b>{fmtNum(fitResult.ksStat, 3)}</b></span>
          </div>

          {fitResult.modelFamily !== 'LOGNORMAL' &&
            highestLayerExhaust != null &&
            fitResult.thresholdM >= highestLayerExhaust - 1e-6 && (
              <div className="warning-banner" style={{ marginBottom: 8, display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span>
                  Threshold u ({fmtMoneyM(fitResult.thresholdM, 1)}) is above the tower&apos;s top exhaustion ({fmtMoneyM(highestLayerExhaust, 1)}), so every fitted exceedance exhausts all layers (Fitted EL = λ × Limit = Historical Burn). Lower Threshold to model partial-layer severity.
                </span>
                {lowestLayerAtt != null && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    style={{ fontSize: 11, padding: '3px 8px' }}
                    onClick={() => {
                      setThresholdStr(String(lowestLayerAtt));
                    }}
                  >
                    Set Threshold = {fmtMoneyM(lowestLayerAtt, 0)} (L1 Att)
                  </button>
                )}
              </div>
            )}

          {fitResult.layers.length > 0 && (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 6 }}>
                <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--accent-soft)' }}>
                  Fitted Layer Expected Losses — 100% Basis ({fitResult.modelFamily} · Peril: {selectedPeril})
                </span>
                <button
                  type="button"
                  className="btn"
                  onClick={() => saveFittedMut.mutate()}
                  disabled={saveFittedMut.isPending}
                >
                  {saveFittedMut.isPending ? 'Saving…' : `Save ${selectedPeril} Parametrization to Structuring Studio`}
                </button>
              </div>
              <div className="table-wrap">
                <table className="dense-table">
                  <thead>
                    <tr>
                      <SortableTh column="layer" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))}>Layer (100% Basis)</SortableTh>
                      <SortableTh column="limit" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Limit xs Att</SortableTh>
                      <SortableTh column="model" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Cat Model EL ({selectedPeril}, 100%)</SortableTh>
                      <SortableTh column="burn" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Hist Burn EL ({selectedPeril}, 100%)</SortableTh>
                      <SortableTh column="fitted" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Fitted {fitResult.modelFamily} EL ({selectedPeril}, 100%)</SortableTh>
                      <SortableTh column="lr" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Implied {fitResult.modelFamily} LR</SortableTh>
                    </tr>
                  </thead>
                  <tbody>
                    {sortBy(fitResult.layers, layerSort, (r, column) => {
                      if (column === 'layer') return `${r.layerCode} ${r.label}`;
                      if (column === 'limit') return r.limit;
                      if (column === 'model') return r.modeledElM;
                      if (column === 'burn') return r.histBurnElM;
                      if (column === 'fitted') return r.paretoElM;
                      if (column === 'lr') return r.paretoLrPct;
                      return null;
                    }).map((r) => (
                      <tr key={r.layerId}>
                        <td>
                          <span className="mono" style={{ marginRight: 5, color: 'var(--text-muted)' }}>{r.layerCode}</span>
                          {r.label}
                        </td>
                        <td className="num">{fmtMoneyM(r.limit, 1)} xs {fmtMoneyM(r.attachment, 1)}</td>
                        <td className="num">{r.modeledElM != null ? fmtMoneyM(r.modeledElM, 3) : '—'}</td>
                        <td className="num">{r.histBurnElM != null ? fmtMoneyM(r.histBurnElM, 3) : '—'}</td>
                        <td className="num" style={{ fontWeight: 600, color: 'var(--accent)' }}>{fmtMoneyM(r.paretoElM, 3)}</td>
                        <td className="num">{r.paretoLrPct != null ? fmtPct(r.paretoLrPct, 1) : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
