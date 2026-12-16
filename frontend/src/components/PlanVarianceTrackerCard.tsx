import * as echarts from 'echarts';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { businessPlanningApi } from '../api/businessPlanning';
import { fetchJson } from '../api/client';
import { fetchPreference, persistPreference } from '../api/preferences';
import type { ViewOfRisk } from '../types/contracts';
import { fmtMoneyM, fmtPct } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { chartTheme } from './chartTheme';
import { SortableTh } from './SortableTh';

interface PlanPortfolioKpiPack {
  label: string;
  dealCount: number;
  grossPremiumM: number;
  netPremiumM: number;
  expectedLossM: number;
  expectedProfitM: number;
  meanRocPct: number;
  deployedCapitalM: number;
  oep100M: number;
  aep100M: number;
  tvar250M: number;
}

interface PlanEpDriftPoint {
  returnPeriod: number;
  boundAep: number;
  pipelineAep: number;
  plannedAep: number;
  boundOep: number;
  plannedOep: number;
}

interface PlanDealDriftRow {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  currentStatus: string;
  plannedDisposition: string;
  currentSignedPct: number;
  plannedSignedPct: number;
  currentOurGwpM: number;
  plannedOurGwpM: number;
  deltaGwpM: number;
  currentRolPct: number;
  plannedRolPct: number;
  driftTag: string;
}

interface BusinessPlanVarianceResponse {
  planId: string | null;
  planName: string;
  targetDate: string;
  gwpAchievedPct: number;
  profitAchievedPct: number;
  tvarUtilizationVsPlanPct: number;
  currentBound: PlanPortfolioKpiPack;
  boundPlusPipeline: PlanPortfolioKpiPack;
  plannedTarget: PlanPortfolioKpiPack;
  epCurve: PlanEpDriftPoint[];
  dealRows: PlanDealDriftRow[];
}

function PlanEpDriftChart({ points }: { points: PlanEpDriftPoint[] }) {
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
        min: 10,
        max: 500,
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `${v}yr` },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      yAxis: {
        type: 'value',
        name: 'Portfolio AEP Loss ($M)',
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: (v: number) => `$${v}M` },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series: [
        {
          name: 'Current Bound AEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#0f766e', width: 2.5 },
          itemStyle: { color: '#0f766e' },
          data: points.map((p) => [p.returnPeriod, p.boundAep]),
        },
        {
          name: 'Bound + Pipeline AEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#d97706', width: 2, type: 'dashed' },
          itemStyle: { color: '#d97706' },
          data: points.map((p) => [p.returnPeriod, p.pipelineAep]),
        },
        {
          name: 'Planned Target AEP',
          type: 'line',
          smooth: true,
          lineStyle: { color: '#1d4ed8', width: 2.6 },
          itemStyle: { color: '#1d4ed8' },
          data: points.map((p) => [p.returnPeriod, p.plannedAep]),
        },
      ],
    });

    const onResize = () => chart?.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart?.dispose();
    };
  }, [points]);

  return <div ref={ref} style={{ width: '100%', height: 245, marginBottom: 10 }} />;
}

export function PlanVarianceTrackerCard({
  totalCapital,
  portfolioView,
  initialPlanId,
}: {
  totalCapital: number;
  portfolioView: ViewOfRisk;
  initialPlanId?: string | null;
}) {
  const [selectedPlanId, setSelectedPlanId] = useState<string>(initialPlanId ?? '');
  const [pinnedPlanId, setPinnedPlanId] = useState<string>('');
  const [metricSort, setMetricSort] = useState<TableSort | null>(null);
  const [dealSort, setDealSort] = useState<TableSort | null>(null);

  useEffect(() => {
    if (initialPlanId) {
      setSelectedPlanId(initialPlanId);
      return;
    }
    let active = true;
    void fetchPreference<string>('pinned-target-plan').then((saved) => {
      if (active && saved) {
        setPinnedPlanId(saved);
        setSelectedPlanId((prev) => prev || saved);
      }
    });
    return () => {
      active = false;
    };
  }, [initialPlanId]);

  const plansQ = useQuery({
    queryKey: ['businessPlans'],
    queryFn: () => businessPlanningApi.listPlans(),
  });

  const varianceQ = useQuery({
    queryKey: ['businessPlanVariance', selectedPlanId, totalCapital, portfolioView],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (selectedPlanId) qs.set('planId', selectedPlanId);
      qs.set('totalCapital', String(totalCapital));
      qs.set('view', portfolioView);
      return fetchJson<BusinessPlanVarianceResponse>(`/api/business-plans-variance?${qs.toString()}`);
    },
  });

  const handlePinPlan = () => {
    const target = selectedPlanId || varianceQ.data?.planId || '';
    if (!target) return;
    setPinnedPlanId(target);
    void persistPreference('pinned-target-plan', target);
  };

  const v = varianceQ.data;

  return (
    <div className="card" data-testid="plan-variance-tracker-card">
      <div className="card-title" style={{ flexWrap: 'wrap', gap: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span>Current Portfolio vs. Planned Portfolio (Live Execution &amp; Drift Tracker)</span>
          {v?.planId && v.planId === pinnedPlanId && (
            <span className="badge" style={{ background: 'var(--positive-bg)', color: 'var(--positive)' }}>
              Pinned Target Plan
            </span>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <select
            aria-label="Target business plan"
            value={selectedPlanId}
            onChange={(e) => setSelectedPlanId(e.target.value)}
            style={{ minWidth: 220 }}
          >
            <option value="">Latest Saved / Default Target Plan</option>
            {(plansQ.data ?? []).map((p) => (
              <option key={p.planId} value={p.planId}>
                {p.name} (→ {p.targetDate})
              </option>
            ))}
          </select>
          {(selectedPlanId || v?.planId) && (
            <button
              type="button"
              className="btn btn-ghost"
              onClick={handlePinPlan}
              title="Pin this Business Plan as the platform's active Target Plan across sessions."
            >
              Pin as Target Plan
            </button>
          )}
        </div>
      </div>

      {varianceQ.isError && (
        <div className="error-banner">{String((varianceQ.error as Error).message)}</div>
      )}

      {!v ? (
        <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '12px 0' }}>
          Evaluating Current Bound Book vs. Pipeline vs. Planned Target Portfolio…
        </div>
      ) : (
        <>
          {/* Progress-to-Plan KPI Ribbon */}
          <div className="grid-kpi" style={{ marginBottom: 12 }}>
            <div className="kpi" title="Bound Gross Written Premium as a percentage of Planned Target GWP.">
              <div className="kpi-label">GWP Progress to Plan</div>
              <div className="kpi-val">{fmtPct(v.gwpAchievedPct, 1)}</div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {fmtMoneyM(v.currentBound.grossPremiumM, 1)} Bound / {fmtMoneyM(v.plannedTarget.grossPremiumM, 1)} Plan
              </div>
            </div>
            <div className="kpi" title="Current Bound Expected Net Profit vs. Planned Target Net Profit.">
              <div className="kpi-label">Expected Profit vs. Plan</div>
              <div className="kpi-val">{fmtPct(v.profitAchievedPct, 1)}</div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {fmtMoneyM(v.currentBound.expectedProfitM, 1)} Bound / {fmtMoneyM(v.plannedTarget.expectedProfitM, 1)} Plan
              </div>
            </div>
            <div className="kpi" title="1-in-250 AEP TVaR tail consumption vs. Planned Target TVaR.">
              <div className="kpi-label">250yr TVaR vs. Plan</div>
              <div className="kpi-val" style={{ color: v.tvarUtilizationVsPlanPct > 105 ? 'var(--negative)' : 'var(--accent)' }}>
                {fmtPct(v.tvarUtilizationVsPlanPct, 1)}
              </div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {fmtMoneyM(v.currentBound.tvar250M, 1)} Bound / {fmtMoneyM(v.plannedTarget.tvar250M, 1)} Plan
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Mean RoC (Bound / Pipe / Plan)</div>
              <div className="kpi-val">
                {fmtPct(v.currentBound.meanRocPct, 1)} / {fmtPct(v.boundPlusPipeline.meanRocPct, 1)} /{' '}
                {fmtPct(v.plannedTarget.meanRocPct, 1)}
              </div>
            </div>
          </div>

          {/* 3-Column Portfolio Snapshot Table */}
          <div className="table-wrap" style={{ marginBottom: 12 }}>
            <table className="dense-table">
              <thead>
                <tr>
                  <SortableTh column="metric" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))}>Portfolio Metric</SortableTh>
                  <SortableTh column="bound" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">Current Bound ({v.currentBound.dealCount})</SortableTh>
                  <SortableTh column="pipe" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">Bound + Pipeline ({v.boundPlusPipeline.dealCount})</SortableTh>
                  <SortableTh column="plan" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">Target Plan: {v.planName} ({v.plannedTarget.dealCount})</SortableTh>
                  <SortableTh column="variance" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">Variance (Bound − Plan)</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy([
                  {
                    lbl: 'Gross Written Premium',
                    b: v.currentBound.grossPremiumM,
                    pipe: v.boundPlusPipeline.grossPremiumM,
                    p: v.plannedTarget.grossPremiumM,
                  },
                  {
                    lbl: 'Expected Annual Loss',
                    b: v.currentBound.expectedLossM,
                    pipe: v.boundPlusPipeline.expectedLossM,
                    p: v.plannedTarget.expectedLossM,
                  },
                  {
                    lbl: 'Expected Net Profit',
                    b: v.currentBound.expectedProfitM,
                    pipe: v.boundPlusPipeline.expectedProfitM,
                    p: v.plannedTarget.expectedProfitM,
                  },
                  {
                    lbl: 'Deployed Collateral',
                    b: v.currentBound.deployedCapitalM,
                    pipe: v.boundPlusPipeline.deployedCapitalM,
                    p: v.plannedTarget.deployedCapitalM,
                  },
                  {
                    lbl: '1-in-100 AEP Loss',
                    b: v.currentBound.aep100M,
                    pipe: v.boundPlusPipeline.aep100M,
                    p: v.plannedTarget.aep100M,
                  },
                  {
                    lbl: '1-in-250 AEP TVaR',
                    b: v.currentBound.tvar250M,
                    pipe: v.boundPlusPipeline.tvar250M,
                    p: v.plannedTarget.tvar250M,
                  },
                ], metricSort, (row, column) => {
                  if (column === 'metric') return row.lbl;
                  if (column === 'bound') return row.b;
                  if (column === 'pipe') return row.pipe;
                  if (column === 'plan') return row.p;
                  if (column === 'variance') return row.b - row.p;
                  return null;
                }).map((row) => {
                  const diff = row.b - row.p;
                  return (
                    <tr key={row.lbl}>
                      <td><strong>{row.lbl}</strong></td>
                      <td className="num">{fmtMoneyM(row.b, 2)}</td>
                      <td className="num" style={{ color: 'var(--text-muted)' }}>{fmtMoneyM(row.pipe, 2)}</td>
                      <td className="num" style={{ fontWeight: 600 }}>{fmtMoneyM(row.p, 2)}</td>
                      <td className="num" style={{ color: Math.abs(diff) < 0.05 ? 'var(--text-muted)' : diff >= 0 ? 'var(--teal)' : 'var(--warning)' }}>
                        {diff >= 0 ? '+' : ''}
                        {fmtMoneyM(diff, 2)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <PlanEpDriftChart points={v.epCurve} />

          {/* Deal-by-Deal Drift Table */}
          <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 6 }}>
            Deal-by-Deal Execution vs. Planned Line &amp; GWP
          </div>
          <div className="table-wrap">
            <table className="dense-table">
              <thead>
                <tr>
                  <SortableTh column="programme" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))}>Programme</SortableTh>
                  <SortableTh column="status" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))}>CMS Status</SortableTh>
                  <SortableTh column="drift" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))}>Drift Status</SortableTh>
                  <SortableTh column="boundShare" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Bound Share %</SortableTh>
                  <SortableTh column="planShare" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Planned Share %</SortableTh>
                  <SortableTh column="boundGwp" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Bound GWP</SortableTh>
                  <SortableTh column="planGwp" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Planned GWP</SortableTh>
                  <SortableTh column="delta" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Δ GWP</SortableTh>
                  <SortableTh column="rol" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">ROL (Actual / Plan)</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(v.dealRows.slice(0, 25), dealSort, (r, column) => {
                  if (column === 'programme') return `${r.cedentName} ${r.programmeName}`;
                  if (column === 'status') return r.currentStatus;
                  if (column === 'drift') return r.driftTag;
                  if (column === 'boundShare') return r.currentSignedPct;
                  if (column === 'planShare') return r.plannedSignedPct;
                  if (column === 'boundGwp') return r.currentOurGwpM;
                  if (column === 'planGwp') return r.plannedOurGwpM;
                  if (column === 'delta') return r.deltaGwpM;
                  if (column === 'rol') return r.currentRolPct;
                  return null;
                }).map((r) => (
                  <tr key={r.programmeId}>
                    <td>
                      <strong>{r.cedentName}</strong> — {r.programmeName}
                    </td>
                    <td><span className="badge">{r.currentStatus}</span></td>
                    <td>
                      <span
                        className="badge"
                        style={{
                          background:
                            r.driftTag === 'ON_TRACK'
                              ? 'var(--positive-bg)'
                              : r.driftTag === 'PIPELINE_PENDING' || r.driftTag === 'HYPOTHETICAL_TARGET'
                                ? 'var(--warning-bg)'
                                : 'var(--surface-2)',
                          color:
                            r.driftTag === 'ON_TRACK'
                              ? 'var(--positive)'
                              : r.driftTag === 'PIPELINE_PENDING' || r.driftTag === 'HYPOTHETICAL_TARGET'
                                ? 'var(--warning)'
                                : 'var(--text)',
                        }}
                      >
                        {r.driftTag.replace(/_/g, ' ')}
                      </span>
                    </td>
                    <td className="num">{r.currentSignedPct.toFixed(1)}%</td>
                    <td className="num">{r.plannedSignedPct.toFixed(1)}%</td>
                    <td className="num">{fmtMoneyM(r.currentOurGwpM, 2)}</td>
                    <td className="num">{fmtMoneyM(r.plannedOurGwpM, 2)}</td>
                    <td className="num" style={{ color: r.deltaGwpM >= 0 ? 'var(--teal)' : 'var(--warning)' }}>
                      {r.deltaGwpM >= 0 ? '+' : ''}
                      {fmtMoneyM(r.deltaGwpM, 2)}
                    </td>
                    <td className="num">
                      {r.currentRolPct.toFixed(1)}% / {r.plannedRolPct.toFixed(1)}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
