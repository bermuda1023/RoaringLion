import * as echarts from 'echarts';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { postJson, type SimSetDetail } from '../api/client';
import { chartTheme } from './chartTheme';
import { CurveShiftingMethodology } from './CurveShiftingMethodology';
import { moneyIn } from '../utils/format';
import { fmtInt, fmtNum } from '../utils/format';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

type FrequencyMode = 'POISSON' | 'NEGATIVE_BINOMIAL' | 'YEAR_BLOCK';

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
  frequencyMode?: string;
  beforeAal: number;
  afterAal: number;
  beforeEvents: number;
  afterEvents: number;
  beforeMultiEventYrPct?: number;
  afterMultiEventYrPct?: number;
  beforeAepOep10yr?: number;
  afterAepOep10yr?: number;
  curve: ReshapeCurveRow[];
  savedSimSetId: string | null;
  savedName: string | null;
  notes: string[];
}

function ReshapeBeforeAfterChart({
  curve,
  unitLabel,
  seriesMode,
}: {
  curve: ReshapeCurveRow[];
  unitLabel: string;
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

    const series: echarts.SeriesOption[] = [];
    if (seriesMode === 'BOTH' || seriesMode === 'OEP') {
      series.push(
        {
          name: 'Original OEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#94a3b8', width: 1.8, type: 'dashed' },
          itemStyle: { color: '#94a3b8' },
          data: curve.map((r) => [r.returnPeriod, r.beforeOep]),
        },
        {
          name: 'Reshaped OEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#0f766e', width: 2.3 },
          itemStyle: { color: '#0f766e' },
          data: curve.map((r) => [r.returnPeriod, r.afterOep]),
        },
      );
    }
    if (seriesMode === 'BOTH' || seriesMode === 'AEP') {
      series.push(
        {
          name: 'Original AEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#cbd5e1', width: 1.8, type: 'dotted' },
          itemStyle: { color: '#64748b' },
          data: curve.map((r) => [r.returnPeriod, r.beforeAep]),
        },
        {
          name: 'Reshaped AEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#1d4ed8', width: 2.5 },
          itemStyle: { color: '#1d4ed8' },
          data: curve.map((r) => [r.returnPeriod, r.afterAep]),
        },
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
        name: `Loss (${unitLabel})`,
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: { color: chartTheme.text, fontSize: 10 },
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
  }, [curve, unitLabel, seriesMode]);

  return <div ref={ref} style={{ width: '100%', height: 245, marginBottom: 10 }} />;
}

export function SimSetReshaperCard({ simSets }: { simSets: SimSetDetail[] }) {
  const qc = useQueryClient();
  const [simSetId, setSimSetId] = useState('');
  const [regionPerilKey, setRegionPerilKey] = useState('ALL');
  const [severityFactor, setSeverityFactor] = useState('1.0');
  const [frequencyFactor, setFrequencyFactor] = useState('1.0');
  const [frequencyMode, setFrequencyMode] = useState<FrequencyMode>('POISSON');
  const [clusteringDispersion, setClusteringDispersion] = useState('2.5');
  const [seed, setSeed] = useState('2027');
  const [oepTargets, setOepTargets] = useState<Array<{ rp: string; loss: string }>>([]);
  const [aepTargets, setAepTargets] = useState<Array<{ rp: string; loss: string }>>([]);
  const [seriesMode, setSeriesMode] = useState<'BOTH' | 'OEP' | 'AEP'>('BOTH');
  const [saveAsName, setSaveAsName] = useState('');
  const [result, setResult] = useState<YeltReshapeResponse | null>(null);
  const [curveSort, setCurveSort] = useState<TableSort | null>(null);
  const [showMethod, setShowMethod] = useState(false);

  useEffect(() => {
    if (!simSetId && simSets.length > 0) {
      const ind = simSets.find((s) => s.isIndustryCatalog) ?? simSets[0];
      setSimSetId(ind.simSetId);
    }
  }, [simSets, simSetId]);

  const activeSim = simSets.find((s) => s.simSetId === simSetId) ?? null;
  const simMoney = moneyIn(activeSim?.currency);

  const parseTargets = (list: Array<{ rp: string; loss: string }>) =>
    list
      .map((t) => ({ returnPeriod: Number(t.rp), targetLoss: Number(t.loss) }))
      .filter(
        (t) =>
          Number.isFinite(t.returnPeriod) &&
          t.returnPeriod > 1 &&
          Number.isFinite(t.targetLoss) &&
          t.targetLoss >= 0,
      );

  const reshapeMut = useMutation({
    mutationFn: (save: boolean) =>
      postJson<YeltReshapeResponse>('/api/sim-sets/reshape', {
        simSetId,
        regionPerilKey,
        severityFactor: Number(severityFactor) || 1.0,
        frequencyFactor: Number(frequencyFactor) || 1.0,
        frequencyMode,
        clusteringDispersion: Number(clusteringDispersion) || 2.5,
        oepTargets: parseTargets(oepTargets),
        aepTargets: parseTargets(aepTargets),
        seed: Number(seed) || 2027,
        saveAsName: save
          ? saveAsName.trim() || `${activeSim?.name ?? simSetId} (Reshaped ${regionPerilKey})`
          : null,
      }),
    onSuccess: (res, save) => {
      setResult(res);
      if (save) {
        qc.invalidateQueries({ queryKey: ['simSets'] });
        qc.invalidateQueries({ queryKey: ['portfolio'] });
        qc.invalidateQueries({ queryKey: ['deal-analytics'] });
      }
    },
  });

  if (simSets.length === 0) return null;

  if (showMethod) {
    return (
      <div className="card" data-testid="sim-set-reshaper-card">
        <CurveShiftingMethodology onClose={() => setShowMethod(false)} />
      </div>
    );
  }

  return (
    <div className="card" data-testid="sim-set-reshaper-card">
      <div className="card-title" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
        <span>Reshape / Skew Industry or Programme Curve (Non-Destructive YELT Reshaper)</span>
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
      <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginBottom: 10 }}>
        Adjust severity, frequency (Uniform Poisson, Clustered Negative Binomial for aggregate burst seasons, or Year-Block Resampling for cross-programme correlation), and two-way OEP or AEP exceedance targets. Saves as a new Simulation Set without modifying the original vendor catalogue.
      </div>

      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 10 }}>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Source Simulation Set
          <select
            value={simSetId}
            onChange={(e) => {
              setSimSetId(e.target.value);
              setRegionPerilKey('ALL');
              setResult(null);
            }}
            style={{ minWidth: 215 }}
          >
            {simSets.map((s) => (
              <option key={s.simSetId} value={s.simSetId}>
                {s.name} ({s.isIndustryCatalog ? `INDUSTRY ${moneyIn(s.currency).unitB}` : moneyIn(s.currency).unitM})
              </option>
            ))}
          </select>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Region-Peril
          <select value={regionPerilKey} onChange={(e) => setRegionPerilKey(e.target.value)} style={{ minWidth: 132 }}>
            <option value="ALL">ALL Region-Perils</option>
            {(activeSim?.regionPerils ?? []).map((rp) => (
              <option key={rp} value={rp}>
                {rp}
              </option>
            ))}
          </select>
        </label>

        <label
          style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
          title="Multiplies individual event losses by this factor (does not change event count)."
        >
          Severity ×
          <input
            type="number"
            step="0.05"
            min="0.1"
            max="10"
            value={severityFactor}
            onChange={(e) => setSeverityFactor(e.target.value)}
            style={{ width: 72 }}
          />
        </label>

        <label
          style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
          title="Scales annual event count (>1 clones real events; <1 thins events). Key driver for Aggregate XL."
        >
          Frequency ×
          <input
            type="number"
            step="0.05"
            min="0.1"
            max="5"
            value={frequencyFactor}
            onChange={(e) => setFrequencyFactor(e.target.value)}
            style={{ width: 72 }}
          />
        </label>

        <label
          style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
          title="Poisson: independent random years. Clustered NegBin: Gamma-Poisson bursts into active years (ideal for SCS/wildfire aggregates). Year-Block: clones whole active seasons, preserving cross-programme correlation."
        >
          Frequency Mode
          <select
            aria-label="Frequency Mode"
            value={frequencyMode}
            onChange={(e) => setFrequencyMode(e.target.value as FrequencyMode)}
            style={{ minWidth: 162 }}
          >
            <option value="POISSON">Uniform (Poisson)</option>
            <option value="NEGATIVE_BINOMIAL">Clustered (NegBin)</option>
            <option value="YEAR_BLOCK">Year-Block Resampling</option>
          </select>
        </label>

        {frequencyMode === 'NEGATIVE_BINOMIAL' && (
          <label
            style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}
            title="Variance-to-Mean ratio D = Var(N)/E[N] for injected events. 1.0 = Poisson; 2.5–4.0 = realistic clustered SCS/hurricane seasons."
          >
            Dispersion (D)
            <input
              aria-label="Clustering Dispersion"
              type="number"
              step="0.25"
              min="1.0"
              max="20"
              value={clusteringDispersion}
              onChange={(e) => setClusteringDispersion(e.target.value)}
              style={{ width: 74 }}
            />
          </label>
        )}

        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
          Seed
          <input type="number" step="1" value={seed} onChange={(e) => setSeed(e.target.value)} style={{ width: 72 }} />
        </label>
      </div>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
        <button
          type="button"
          className="btn btn-ghost"
          title="Match exact single-event Occurrence Exceedance Probability (OEP) return-period losses."
          onClick={() =>
            setOepTargets((prev) => [
              ...prev,
              { rp: prev.length === 0 ? '10' : prev.length === 1 ? '50' : '100', loss: '' },
            ])
          }
        >
          + Add OEP Target
        </button>

        <button
          type="button"
          className="btn btn-ghost"
          title="Match exact annual Aggregate Exceedance Probability (AEP) return-period losses — built for Aggregate XL deals."
          onClick={() =>
            setAepTargets((prev) => [
              ...prev,
              { rp: prev.length === 0 ? '5' : prev.length === 1 ? '10' : '25', loss: '' },
            ])
          }
        >
          + Add AEP Target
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

      {oepTargets.length > 0 && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 8 }}>
          <span style={{ fontSize: 11, color: 'var(--text-muted)', fontWeight: 600 }}>
            OEP Targets ({activeSim?.isIndustryCatalog ? simMoney.unitB : simMoney.unitM}):
          </span>
          {oepTargets.map((t, idx) => (
            <div
              key={idx}
              style={{
                display: 'inline-flex',
                gap: 4,
                alignItems: 'center',
                background: 'var(--surface-2)',
                padding: '4px 6px',
                borderRadius: 6,
              }}
            >
              <span style={{ fontSize: 11 }}>1-in-</span>
              <input
                type="number"
                aria-label={`OEP target ${idx + 1} return period`}
                value={t.rp}
                onChange={(e) =>
                  setOepTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, rp: e.target.value } : r)))
                }
                style={{ width: 52, fontSize: 11 }}
              />
              <span style={{ fontSize: 11 }}>yr →</span>
              <input
                type="number"
                step="0.5"
                aria-label={`OEP target ${idx + 1} loss`}
                placeholder={activeSim?.isIndustryCatalog ? simMoney.unitB : simMoney.unitM}
                value={t.loss}
                onChange={(e) =>
                  setOepTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, loss: e.target.value } : r)))
                }
                style={{ width: 68, fontSize: 11 }}
              />
              <button
                type="button"
                className="btn btn-ghost"
                style={{ padding: '1px 5px', fontSize: 10 }}
                onClick={() => setOepTargets((prev) => prev.filter((_, j) => j !== idx))}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}

      {aepTargets.length > 0 && (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
          <span style={{ fontSize: 11, color: '#1d4ed8', fontWeight: 600 }}>
            AEP Targets ({activeSim?.isIndustryCatalog ? simMoney.unitB : simMoney.unitM}):
          </span>
          {aepTargets.map((t, idx) => (
            <div
              key={idx}
              style={{
                display: 'inline-flex',
                gap: 4,
                alignItems: 'center',
                background: 'var(--surface-2)',
                border: '1px solid rgba(29,78,216,0.22)',
                padding: '4px 6px',
                borderRadius: 6,
              }}
            >
              <span style={{ fontSize: 11 }}>1-in-</span>
              <input
                type="number"
                aria-label={`AEP target ${idx + 1} return period`}
                value={t.rp}
                onChange={(e) =>
                  setAepTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, rp: e.target.value } : r)))
                }
                style={{ width: 52, fontSize: 11 }}
              />
              <span style={{ fontSize: 11 }}>yr →</span>
              <input
                type="number"
                step="0.5"
                aria-label={`AEP target ${idx + 1} loss`}
                placeholder={activeSim?.isIndustryCatalog ? simMoney.unitB : simMoney.unitM}
                value={t.loss}
                onChange={(e) =>
                  setAepTargets((prev) => prev.map((r, j) => (j === idx ? { ...r, loss: e.target.value } : r)))
                }
                style={{ width: 68, fontSize: 11 }}
              />
              <button
                type="button"
                className="btn btn-ghost"
                style={{ padding: '1px 5px', fontSize: 10 }}
                onClick={() => setAepTargets((prev) => prev.filter((_, j) => j !== idx))}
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
          <div
            style={{
              display: 'flex',
              gap: 16,
              flexWrap: 'wrap',
              fontSize: 11.5,
              marginBottom: 8,
              padding: '8px 10px',
              borderRadius: 6,
              background: 'var(--surface-2)',
            }}
          >
            <span>
              AAL: <b>{fmtNum(result.beforeAal, 3)} {result.unitLabel}</b> →{' '}
              <b style={{ color: 'var(--accent)' }}>{fmtNum(result.afterAal, 3)} {result.unitLabel}</b>
            </span>
            <span>
              Events ({result.regionPerilKey}): <b>{fmtInt(result.beforeEvents)}</b> → <b>{fmtInt(result.afterEvents)}</b>
            </span>
            {result.beforeMultiEventYrPct != null && result.afterMultiEventYrPct != null && (
              <span title="Percentage of simulated years with 2 or more events in this region-peril — key indicator of aggregate erosion.">
                Multi-Event Yrs (≥2): <b>{fmtNum(result.beforeMultiEventYrPct, 1)}%</b> →{' '}
                <b style={{ color: '#1d4ed8' }}>{fmtNum(result.afterMultiEventYrPct, 1)}%</b>
              </span>
            )}
            {result.beforeAepOep10yr != null && result.afterAepOep10yr != null && (
              <span title="Ratio of 1-in-10yr AEP to 1-in-10yr OEP. Higher ratio means multi-event aggregate stacking increased relative to single-event severity.">
                10yr AEP/OEP: <b>{fmtNum(result.beforeAepOep10yr, 2)}×</b> →{' '}
                <b style={{ color: '#1d4ed8' }}>{fmtNum(result.afterAepOep10yr, 2)}×</b>
              </span>
            )}
            {result.notes.length > 0 && <span style={{ color: 'var(--text-muted)' }}>{result.notes.join(' · ')}</span>}
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 4, marginBottom: 4 }}>
            {(['BOTH', 'OEP', 'AEP'] as const).map((m) => (
              <button
                key={m}
                type="button"
                className={seriesMode === m ? 'btn' : 'btn btn-ghost'}
                style={{ fontSize: 10.5, padding: '2px 8px' }}
                onClick={() => setSeriesMode(m)}
              >
                {m === 'BOTH' ? 'OEP & AEP' : `${m} Only`}
              </button>
            ))}
          </div>

          <ReshapeBeforeAfterChart curve={result.curve} unitLabel={result.unitLabel} seriesMode={seriesMode} />

          <div className="table-wrap" style={{ marginBottom: 10 }}>
            <table className="dense-table">
              <thead>
                <tr>
                  <SortableTh column="rp" sort={curveSort} onSort={(column) => setCurveSort((current) => toggleSort(current, column))}>Return Period</SortableTh>
                  <SortableTh column="oep0" sort={curveSort} onSort={(column) => setCurveSort((current) => toggleSort(current, column))} className="num">Original OEP ({result.unitLabel})</SortableTh>
                  <SortableTh column="oep1" sort={curveSort} onSort={(column) => setCurveSort((current) => toggleSort(current, column))} className="num">Reshaped OEP ({result.unitLabel})</SortableTh>
                  <SortableTh column="aep0" sort={curveSort} onSort={(column) => setCurveSort((current) => toggleSort(current, column))} className="num">Original AEP ({result.unitLabel})</SortableTh>
                  <SortableTh column="aep1" sort={curveSort} onSort={(column) => setCurveSort((current) => toggleSort(current, column))} className="num">Reshaped AEP ({result.unitLabel})</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(result.curve, curveSort, (r, column) => {
                  if (column === 'rp') return r.returnPeriod;
                  if (column === 'oep0') return r.beforeOep;
                  if (column === 'oep1') return r.afterOep;
                  if (column === 'aep0') return r.beforeAep;
                  if (column === 'aep1') return r.afterAep;
                  return null;
                }).map((r) => (
                  <tr key={r.returnPeriod}>
                    <td>1-in-{r.returnPeriod} yr</td>
                    <td className="num">{fmtNum(r.beforeOep, 2)}</td>
                    <td className="num" style={{ fontWeight: 600, color: '#0f766e' }}>
                      {fmtNum(r.afterOep, 2)}
                    </td>
                    <td className="num">{fmtNum(r.beforeAep, 2)}</td>
                    <td className="num" style={{ fontWeight: 600, color: '#1d4ed8' }}>
                      {fmtNum(r.afterAep, 2)}
                    </td>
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
