import * as echarts from 'echarts';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { chartTheme } from './chartTheme';
import { fmtMoneyM, fmtNum, fmtPct } from '../utils/format';

export type CurveFamily = 'PARETO' | 'GPD' | 'LOGNORMAL';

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

interface ContractLayerBrief {
  nodeId: string;
  layerCode?: string;
  label: string;
  attachment?: number | null;
  limit?: number | null;
  depositPremium?: number;
  expectedLoss?: number | null;
}

function ParetoFitChart({
  events,
  numYears,
  fitResult,
  layers,
}: {
  events: ParetoEventInput[];
  numYears: number;
  fitResult: ParetoFitResponse | null;
  layers: ContractLayerBrief[];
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
      .filter((l) => (l.attachment ?? 0) > 0)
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
            return `<strong>${p.data.eventName} (${p.data.year})</strong><br/>${p.data.peril}<br/>Trended GU: <b>${fmtMoneyM(loss, 2)}</b><br/>Empirical RP: <b>1-in-${rp} yr</b>`;
          }
          const arr = Array.isArray(p.data) ? p.data : p.data?.value;
          if (arr) {
            return `<strong>${p.seriesName}</strong><br/>1-in-${arr[0]} yr: <b>${fmtMoneyM(arr[1], 2)}</b>`;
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
        name: 'Ground-Up Loss ($M)',
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `$${v}M` },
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
  }, [events, numYears, fitResult, layers]);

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
}: {
  programmeId: string;
  events: ParetoEventInput[];
  numYears: number;
  histBurnElByLayer?: Record<string, number>;
  onRunBurn?: () => void;
  burnPending?: boolean;
}) {
  const qc = useQueryClient();
  const [family, setFamily] = useState<CurveFamily>('PARETO');
  const [selectedPeril, setSelectedPeril] = useState<string>('');
  const [inScopeOnly, setInScopeOnly] = useState<boolean>(true);
  const [thresholdStr, setThresholdStr] = useState('');
  const [tailCapStr, setTailCapStr] = useState('');
  const [fitResult, setFitResult] = useState<ParetoFitResponse | null>(null);
  const [saveMsg, setSaveMsg] = useState<string | null>(null);

  const hasScopeFlags = useMemo(() => events.some((e) => e.included === true), [events]);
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

  const fitMut = useMutation({
    mutationFn: () => {
      const parsedThr = thresholdStr.trim() === '' ? null : Number(thresholdStr);
      const parsedCap = tailCapStr.trim() === '' ? null : Number(tailCapStr);
      return postJson<ParetoFitResponse>('/api/burn-cost/fit-pareto', {
        programmeId,
        trendedLosses: filteredEvents.map((e) => e.lossM),
        numYears: Math.max(1, numYears),
        thresholdM: parsedThr != null && Number.isFinite(parsedThr) && parsedThr > 0 ? parsedThr : null,
        modelFamily: family,
        tailCapM: parsedCap != null && Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : null,
        layers: layers.map((l) => ({
          layerId: l.nodeId,
          layerCode: l.layerCode ?? '',
          label: l.label,
          attachment: l.attachment ?? 0,
          limit: l.limit ?? 0,
          depositPremium: l.depositPremium ?? 0,
          modeledEl: l.expectedLoss ?? null,
          histBurnEl: histBurnElByLayer?.[l.nodeId] ?? null,
        })),
      });
    },
    onSuccess: (res) => {
      setFitResult(res);
      setSaveMsg(null);
    },
  });

  const saveFittedMut = useMutation({
    mutationFn: () => {
      const existing = new Map(
        (Array.isArray(existingBlendsQ.data) ? existingBlendsQ.data : []).map((b) => [b.layerId, b]),
      );
      const payload: LayerElBlendItem[] = layers.map((l) => {
        const prev = existing.get(l.nodeId);
        const fitRow = fitResult?.layers.find((r) => r.layerId === l.nodeId);
        return {
          layerId: l.nodeId,
          catModelWeight: prev?.catModelWeight ?? 1.0,
          histBurnWeight: prev?.histBurnWeight ?? 0.0,
          paretoWeight: prev?.paretoWeight ?? 0.0,
          histBurnElM: histBurnElByLayer?.[l.nodeId] ?? prev?.histBurnElM ?? null,
          paretoElM: fitRow?.paretoElM ?? prev?.paretoElM ?? null,
          paretoModel: fitResult ? `${fitResult.modelFamily} (${selectedPeril})` : prev?.paretoModel ?? null,
        };
      });
      return fetchJson<LayerElBlendItem[]>(`/api/programmes/${encodeURIComponent(programmeId)}/el-blends`, {
        method: 'PUT',
        body: JSON.stringify({ blends: payload }),
      });
    },
    onSuccess: (saved) => {
      qc.setQueryData(['layerElBlends', programmeId], saved);
      setSaveMsg('Fitted Pareto & Burn ELs saved to programme — adjust optional Cat / Burn / Pareto blend weights on any Pricing Output node in Structuring Studio.');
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
            Threshold ($M)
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
            Tail Cap ($M)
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
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 5,
                fontSize: 11,
                color: 'var(--text-muted)',
                paddingBottom: 6,
              }}
            >
              <input
                type="checkbox"
                checked={inScopeOnly}
                onChange={(e) => {
                  setInScopeOnly(e.target.checked);
                  setFitResult(null);
                }}
              />
              In-scope events only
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

      {filteredEvents.length > 0 && (
        <ParetoFitChart
          events={filteredEvents}
          numYears={numYears}
          fitResult={fitResult}
          layers={layers}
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

          {fitResult.layers.length > 0 && (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--accent-soft)' }}>
                  Fitted Layer Expected Losses ({fitResult.modelFamily} · {selectedPeril})
                </span>
                <button
                  type="button"
                  className="btn"
                  onClick={() => saveFittedMut.mutate()}
                  disabled={saveFittedMut.isPending}
                >
                  {saveFittedMut.isPending ? 'Saving…' : 'Save Fitted ELs to Structuring Studio'}
                </button>
              </div>
              <div className="table-wrap">
                <table className="dense-table">
                  <thead>
                    <tr>
                      <th>Layer</th>
                      <th className="num">Limit xs Att</th>
                      <th className="num">Cat Model EL</th>
                      <th className="num">Hist Burn EL</th>
                      <th className="num">Fitted {fitResult.modelFamily} EL</th>
                      <th className="num">Implied {fitResult.modelFamily} LR</th>
                    </tr>
                  </thead>
                  <tbody>
                    {fitResult.layers.map((r) => (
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
