import * as echarts from 'echarts';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { postJson, type SimSetDetail } from '../api/client';
import { chartTheme } from './chartTheme';
import { fmtInt, fmtNum } from '../utils/format';

interface ReshapeCurveRow {
  returnPeriod: number;
  beforeOep: number;
  afterOep: number;
  beforeAep: number;
  afterAep: number;
}

interface YeltReshapeResponse {
  simSetId: string;
  regionPerilKey: string;
  isIndustryCatalog: boolean;
  unitLabel: string;
  beforeAal: number;
  afterAal: number;
  beforeEvents: number;
  afterEvents: number;
  curve: ReshapeCurveRow[];
  savedSimSetId: string | null;
  savedName: string | null;
  notes: string[];
}

function ReshapeBeforeAfterChart({
  curve,
  unitLabel,
}: {
  curve: ReshapeCurveRow[];
  unitLabel: string;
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

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: chartTheme.tooltipBg,
        borderColor: chartTheme.tooltipBorder,
        textStyle: { color: chartTheme.textStrong, fontSize: 11 },
      },
      legend: { top: 0, textStyle: { color: chartTheme.text, fontSize: 11 } },
      grid: { left: 56, right: 20, top: 32, bottom: 34 },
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
        name: `OEP Loss (${unitLabel})`,
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: { color: chartTheme.text, fontSize: 10 },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series: [
        {
          name: 'Original OEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#94a3b8', width: 2, type: 'dashed' },
          itemStyle: { color: '#94a3b8' },
          data: curve.map((r) => [r.returnPeriod, r.beforeOep]),
        },
        {
          name: 'Reshaped OEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#38bdf8', width: 2.5 },
          itemStyle: { color: '#38bdf8' },
          data: curve.map((r) => [r.returnPeriod, r.afterOep]),
        },
      ],
    });

    const onResize = () => chart?.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart?.dispose();
    };
  }, [curve, unitLabel]);

  return <div ref={ref} style={{ width: '100%', height: 240, marginBottom: 10 }} />;
}

export function SimSetReshaperCard({ simSets }: { simSets: SimSetDetail[] }) {
  const qc = useQueryClient();
  const [simSetId, setSimSetId] = useState('');
  const [regionPerilKey, setRegionPerilKey] = useState('ALL');
  const [severityFactor, setSeverityFactor] = useState('1.0');
  const [frequencyFactor, setFrequencyFactor] = useState('1.0');
  const [seed, setSeed] = useState('2027');
  const [targets, setTargets] = useState<Array<{ rp: string; loss: string }>>([]);
  const [saveAsName, setSaveAsName] = useState('');
  const [result, setResult] = useState<YeltReshapeResponse | null>(null);

  useEffect(() => {
    if (!simSetId && simSets.length > 0) {
      const ind = simSets.find((s) => s.isIndustryCatalog) ?? simSets[0];
      setSimSetId(ind.simSetId);
    }
  }, [simSets, simSetId]);

  const activeSim = simSets.find((s) => s.simSetId === simSetId) ?? null;

  const reshapeMut = useMutation({
    mutationFn: (save: boolean) => {
      const parsedTargets = targets
        .map((t) => ({ returnPeriod: Number(t.rp), targetLoss: Number(t.loss) }))
        .filter((t) => Number.isFinite(t.returnPeriod) && t.returnPeriod > 1 && Number.isFinite(t.targetLoss) && t.targetLoss >= 0);
      return postJson<YeltReshapeResponse>('/api/sim-sets/reshape', {
        simSetId,
        regionPerilKey,
        severityFactor: Number(severityFactor) || 1.0,
        frequencyFactor: Number(frequencyFactor) || 1.0,
        oepTargets: parsedTargets,
        seed: Number(seed) || 2027,
        saveAsName: save ? (saveAsName.trim() || `${activeSim?.name ?? simSetId} (Reshaped ${regionPerilKey})`) : null,
      });
    },
    onSuccess: (res, save) => {
      setResult(res);
      if (save) {
        qc.invalidateQueries({ queryKey: ['simSets'] });
      }
    },
  });

  if (simSets.length === 0) return null;

  return (
    <div className="card" data-testid="sim-set-reshaper-card">
      <div className="card-title">
        <span>Reshape / Skew Industry or Programme Curve (Non-Destructive YELT Reshaper)</span>
      </div>
      <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginBottom: 10 }}>
        Adjust severity, frequency, and/or two-way OEP exceedance targets (cloning or thinning real events by Region-Peril while preserving event IDs and cross-peril correlation). Saves as a new Simulation Set without modifying the original vendor catalogue.
      </div>

      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 10 }}>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Source Simulation Set
          <select value={simSetId} onChange={(e) => { setSimSetId(e.target.value); setRegionPerilKey('ALL'); setResult(null); }} style={{ minWidth: 220 }}>
            {simSets.map((s) => (
              <option key={s.simSetId} value={s.simSetId}>
                {s.name} ({s.isIndustryCatalog ? 'INDUSTRY $B' : '$M'})
              </option>
            ))}
          </select>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Region-Peril
          <select value={regionPerilKey} onChange={(e) => setRegionPerilKey(e.target.value)} style={{ minWidth: 140 }}>
            <option value="ALL">ALL Region-Perils</option>
            {(activeSim?.regionPerils ?? []).map((rp) => (
              <option key={rp} value={rp}>{rp}</option>
            ))}
          </select>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Severity ×
          <input type="number" step="0.05" min="0.1" max="10" value={severityFactor} onChange={(e) => setSeverityFactor(e.target.value)} style={{ width: 78 }} />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Frequency ×
          <input type="number" step="0.05" min="0.1" max="5" value={frequencyFactor} onChange={(e) => setFrequencyFactor(e.target.value)} style={{ width: 78 }} />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Seed
          <input type="number" step="1" value={seed} onChange={(e) => setSeed(e.target.value)} style={{ width: 78 }} />
        </label>

        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => setTargets((prev) => [...prev, { rp: prev.length === 0 ? '10' : prev.length === 1 ? '50' : '100', loss: '' }])}
        >
          + Add OEP Target
        </button>

        <button
          type="button"
          className="btn"
          disabled={!simSetId || reshapeMut.isPending}
          onClick={() => reshapeMut.mutate(false)}
        >
          {reshapeMut.isPending ? 'Reshaping…' : 'Preview Reshaped Curve'}
        </button>
      </div>

      {targets.length > 0 && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
          <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            OEP Targets ({activeSim?.isIndustryCatalog ? '$B' : '$M'}):
          </span>
          {targets.map((t, idx) => (
            <div key={idx} style={{ display: 'inline-flex', gap: 4, alignItems: 'center', background: 'var(--surface-2)', padding: '4px 6px', borderRadius: 6 }}>
              <span style={{ fontSize: 11 }}>1-in-</span>
              <input
                type="number"
                value={t.rp}
                onChange={(e) => setTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, rp: e.target.value } : r)))}
                style={{ width: 52, fontSize: 11 }}
              />
              <span style={{ fontSize: 11 }}>yr →</span>
              <input
                type="number"
                step="0.5"
                placeholder={activeSim?.isIndustryCatalog ? '$B' : '$M'}
                value={t.loss}
                onChange={(e) => setTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, loss: e.target.value } : r)))}
                style={{ width: 68, fontSize: 11 }}
              />
              <button
                type="button"
                className="btn btn-ghost"
                style={{ padding: '1px 5px', fontSize: 10 }}
                onClick={() => setTargets((prev) => prev.filter((_, j) => j !== idx))}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}

      {reshapeMut.isError && <div className="error-banner">{String((reshapeMut.error as Error).message)}</div>}

      {result && (
        <div style={{ marginTop: 8 }}>
          {result.savedSimSetId && (
            <div className="success-banner" style={{ marginBottom: 8 }}>
              Saved as new Simulation Set <strong>{result.savedName}</strong> (<code>{result.savedSimSetId}</code>) — ready for ILW pricing, Structuring Studio, and Portfolio Rollups.
            </div>
          )}
          <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 11.5, marginBottom: 8, padding: '8px 10px', borderRadius: 6, background: 'var(--surface-2)' }}>
            <span>AAL: <b>{fmtNum(result.beforeAal, 3)} {result.unitLabel}</b> → <b style={{ color: 'var(--accent)' }}>{fmtNum(result.afterAal, 3)} {result.unitLabel}</b></span>
            <span>Events ({result.regionPerilKey}): <b>{fmtInt(result.beforeEvents)}</b> → <b>{fmtInt(result.afterEvents)}</b></span>
            {result.notes.length > 0 && <span style={{ color: 'var(--text-muted)' }}>{result.notes.join(' · ')}</span>}
          </div>

          <ReshapeBeforeAfterChart curve={result.curve} unitLabel={result.unitLabel} />

          <div className="table-wrap" style={{ marginBottom: 10 }}>
            <table className="dense-table">
              <thead>
                <tr>
                  <th>Return Period</th>
                  <th className="num">Original OEP ({result.unitLabel})</th>
                  <th className="num">Reshaped OEP ({result.unitLabel})</th>
                  <th className="num">Original AEP ({result.unitLabel})</th>
                  <th className="num">Reshaped AEP ({result.unitLabel})</th>
                </tr>
              </thead>
              <tbody>
                {result.curve.map((r) => (
                  <tr key={r.returnPeriod}>
                    <td>1-in-{r.returnPeriod} yr</td>
                    <td className="num">{fmtNum(r.beforeOep, 2)}</td>
                    <td className="num" style={{ fontWeight: 600, color: 'var(--accent)' }}>{fmtNum(r.afterOep, 2)}</td>
                    <td className="num">{fmtNum(r.beforeAep, 2)}</td>
                    <td className="num">{fmtNum(r.afterAep, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <input
              value={saveAsName}
              onChange={(e) => setSaveAsName(e.target.value)}
              placeholder={`${activeSim?.name ?? 'Catalog'} (Reshaped ${regionPerilKey})`}
              style={{ width: 280 }}
            />
            <button
              type="button"
              className="btn"
              disabled={reshapeMut.isPending}
              onClick={() => reshapeMut.mutate(true)}
            >
              {reshapeMut.isPending ? 'Saving…' : 'Save as New Simulation Set'}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
