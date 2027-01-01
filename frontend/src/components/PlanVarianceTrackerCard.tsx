import * as echarts from 'echarts';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { businessPlanningApi } from '../api/businessPlanning';
import { fetchJson } from '../api/client';
import { fetchPreference, persistPreference } from '../api/preferences';
import type { ViewOfRisk } from '../types/contracts';
import { fmtMoneyM, fmtPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { buildAppPath } from '../utils/urlRouting';
import { chartTheme } from './chartTheme';
import { SortableTh } from './SortableTh';

interface PlanPortfolioKpiPack {
  label: string;
  dealCount: number;
  assumedCount?: number;
  hedgeCount?: number;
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

interface PlanDealLayerRow {
  layerId: string;
  layerName: string;
  structure: string;
  currentSharePct: number;
  plannedSharePct: number;
  ourLimitM: number;
  plannedOurLimitM: number;
  ourPremiumM: number;
  plannedOurPremiumM: number;
  driftTag: string;
}

interface PlanDealDriftRow {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  currentStatus: string;
  plannedDisposition: string;
  direction?: string;
  isHedge?: boolean;
  currentSignedPct: number;
  plannedSignedPct: number;
  currentOurGwpM: number;
  plannedOurGwpM: number;
  deltaGwpM: number;
  currentOurLimitM?: number;
  plannedOurLimitM?: number;
  currentRolPct: number;
  plannedRolPct: number;
  driftTag: string;
  layers?: PlanDealLayerRow[];
}

interface VarianceBridgeStep {
  stepId: string;
  label: string;
  detail: string;
  assumedCount: number;
  hedgeCount: number;
  grossPremiumM: number;
  expectedLossM: number;
  expectedProfitM: number;
  aep100M: number;
  tvar250M: number;
}

interface VarianceBridge {
  explanation: string;
  steps: VarianceBridgeStep[];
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
  bridge?: VarianceBridge;
  epCurve: PlanEpDriftPoint[];
  dealRows: PlanDealDriftRow[];
  currency?: string;
}

function bookCountLabel(pack: PlanPortfolioKpiPack): string | null {
  if (typeof pack.assumedCount !== 'number' || typeof pack.hedgeCount !== 'number') return null;
  const assumed = `${pack.assumedCount} assumed`;
  const hedges = `${pack.hedgeCount} ${pack.hedgeCount === 1 ? 'hedge' : 'hedges'}`;
  return `${assumed}, ${hedges}`;
}

function programmeHref(row: PlanDealDriftRow): string | null {
  if (!row.programmeId || row.currentStatus === 'NOT_IN_CMS') return null;
  return buildAppPath({ tab: 'cms', programmeId: row.programmeId, subView: null });
}

function signedMoney(value: number, currency?: string): string {
  return fmtMoneyM(value, 2, { signed: true, currency });
}

function bridgeTone(kind: 'premium' | 'loss' | 'profit', value: number): string | undefined {
  if (Math.abs(value) < 0.005) return 'var(--text-muted)';
  const favorable = kind === 'loss' ? value < 0 : value > 0;
  return favorable ? 'var(--teal)' : 'var(--warning)';
}

const PIPELINE_STEP_IDS = new Set(['PIPELINE_ASSUMED', 'PIPELINE_HEDGES']);

function PlanEpDriftChart({ points, currency }: { points: PlanEpDriftPoint[]; currency?: string }) {
  const { mark, unitM } = moneyIn(currency);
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
        name: `Portfolio AEP Loss (${unitM})`,
        nameTextStyle: { color: chartTheme.text, fontSize: 10 },
        axisLabel: {
          color: chartTheme.text,
          fontSize: 10,
          formatter: (v: number) => (v < 0 ? `-${mark}${Math.abs(v)}M` : `${mark}${v}M`),
        },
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
  }, [points, mark, unitM]);

  return <div ref={ref} style={{ width: '100%', height: 245, marginBottom: 10 }} />;
}

function DriftBadge({ tag }: { tag: string }) {
  const pending = tag === 'PIPELINE_PENDING' || tag === 'HYPOTHETICAL_TARGET';
  return (
    <span
      className="badge"
      style={{
        background: tag === 'ON_TRACK' ? 'var(--positive-bg)' : pending ? 'var(--warning-bg)' : 'var(--surface-2)',
        color: tag === 'ON_TRACK' ? 'var(--positive)' : pending ? 'var(--warning)' : 'var(--text)',
      }}
    >
      {tag.replace(/_/g, ' ')}
    </span>
  );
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
  const [bridgeSort, setBridgeSort] = useState<TableSort | null>(null);
  const [openProgrammes, setOpenProgrammes] = useState<Set<string>>(() => new Set());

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
                {fmtMoneyM(v.currentBound.grossPremiumM, 1, { currency: v.currency })} Bound / {fmtMoneyM(v.plannedTarget.grossPremiumM, 1, { currency: v.currency })} Plan
              </div>
            </div>
            <div className="kpi" title="Current Bound Expected Net Profit vs. Planned Target Net Profit.">
              <div className="kpi-label">Expected Profit vs. Plan</div>
              <div className="kpi-val">{fmtPct(v.profitAchievedPct, 1)}</div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {fmtMoneyM(v.currentBound.expectedProfitM, 1, { currency: v.currency })} Bound / {fmtMoneyM(v.plannedTarget.expectedProfitM, 1, { currency: v.currency })} Plan
              </div>
            </div>
            <div className="kpi" title="1-in-250 AEP TVaR tail consumption vs. Planned Target TVaR.">
              <div className="kpi-label">250yr TVaR vs. Plan</div>
              <div className="kpi-val" style={{ color: v.tvarUtilizationVsPlanPct > 105 ? 'var(--negative)' : 'var(--accent)' }}>
                {fmtPct(v.tvarUtilizationVsPlanPct, 1)}
              </div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {fmtMoneyM(v.currentBound.tvar250M, 1, { currency: v.currency })} Bound / {fmtMoneyM(v.plannedTarget.tvar250M, 1, { currency: v.currency })} Plan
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
              <colgroup>
                <col style={{ width: '22%' }} />
                <col style={{ width: '18%' }} />
                <col style={{ width: '20%' }} />
                <col style={{ width: '22%' }} />
                <col style={{ width: '18%' }} />
              </colgroup>
              <thead>
                <tr>
                  <SortableTh column="metric" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))}>Portfolio Metric</SortableTh>
                  <SortableTh column="bound" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">
                    <span>Current Bound ({v.currentBound.dealCount})</span>
                    {bookCountLabel(v.currentBound) && (
                      <span style={{ display: 'block', fontWeight: 400, fontSize: 10 }}>{bookCountLabel(v.currentBound)}</span>
                    )}
                  </SortableTh>
                  <SortableTh column="pipe" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">
                    <span>Bound + Pipeline ({v.boundPlusPipeline.dealCount})</span>
                    {bookCountLabel(v.boundPlusPipeline) && (
                      <span style={{ display: 'block', fontWeight: 400, fontSize: 10 }}>{bookCountLabel(v.boundPlusPipeline)}</span>
                    )}
                  </SortableTh>
                  <SortableTh column="plan" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">
                    <span>Target Plan: {v.planName} ({v.plannedTarget.dealCount})</span>
                    {bookCountLabel(v.plannedTarget) && (
                      <span style={{ display: 'block', fontWeight: 400, fontSize: 10 }}>{bookCountLabel(v.plannedTarget)}</span>
                    )}
                  </SortableTh>
                  <SortableTh column="variance" sort={metricSort} onSort={(column) => setMetricSort((current) => toggleSort(current, column))} className="num">Variance (Bound − Plan)</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy([
                  {
                    lbl: 'Gross Written Premium',
                    kind: 'premium' as const,
                    b: v.currentBound.grossPremiumM,
                    pipe: v.boundPlusPipeline.grossPremiumM,
                    p: v.plannedTarget.grossPremiumM,
                  },
                  {
                    lbl: 'Expected Annual Loss',
                    kind: 'loss' as const,
                    b: v.currentBound.expectedLossM,
                    pipe: v.boundPlusPipeline.expectedLossM,
                    p: v.plannedTarget.expectedLossM,
                  },
                  {
                    lbl: 'Expected Net Profit',
                    kind: 'profit' as const,
                    b: v.currentBound.expectedProfitM,
                    pipe: v.boundPlusPipeline.expectedProfitM,
                    p: v.plannedTarget.expectedProfitM,
                  },
                  {
                    lbl: 'Deployed Collateral',
                    kind: 'neutral' as const,
                    b: v.currentBound.deployedCapitalM,
                    pipe: v.boundPlusPipeline.deployedCapitalM,
                    p: v.plannedTarget.deployedCapitalM,
                  },
                  {
                    lbl: '1-in-100 AEP Loss',
                    kind: 'loss' as const,
                    b: v.currentBound.aep100M,
                    pipe: v.boundPlusPipeline.aep100M,
                    p: v.plannedTarget.aep100M,
                  },
                  {
                    lbl: '1-in-250 AEP TVaR',
                    kind: 'loss' as const,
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
                  const tone =
                    Math.abs(diff) < 0.05
                      ? 'var(--text-muted)'
                      : row.kind === 'neutral'
                        ? 'var(--text)'
                        : bridgeTone(row.kind, diff);
                  return (
                    <tr key={row.lbl}>
                      <td><strong>{row.lbl}</strong></td>
                      <td className="num">{fmtMoneyM(row.b, 2, { currency: v.currency })}</td>
                      <td className="num" style={{ color: 'var(--text-muted)' }}>{fmtMoneyM(row.pipe, 2, { currency: v.currency })}</td>
                      <td className="num" style={{ fontWeight: 600 }}>{fmtMoneyM(row.p, 2, { currency: v.currency })}</td>
                      <td className="num" style={{ color: tone }}>
                        {signedMoney(diff, v.currency)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {v.bridge && v.bridge.steps.length > 0 && (
            <div data-testid="variance-bridge" style={{ marginBottom: 12 }}>
              <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 4 }}>Variance Bridge / Drivers</div>
              <p data-testid="variance-bridge-explanation" style={{ fontSize: 12, lineHeight: 1.45, margin: '0 0 8px' }}>
                {v.bridge.explanation}
              </p>
              <div className="table-wrap">
                <table className="dense-table">
                  <colgroup>
                    <col style={{ width: '28%' }} />
                    <col style={{ width: '14%' }} />
                    <col style={{ width: '14%' }} />
                    <col style={{ width: '14%' }} />
                    <col style={{ width: '15%' }} />
                    <col style={{ width: '15%' }} />
                  </colgroup>
                  <thead>
                    <tr>
                      <SortableTh column="driver" sort={bridgeSort} onSort={(column) => setBridgeSort((current) => toggleSort(current, column))}>Driver</SortableTh>
                      <SortableTh column="gwp" sort={bridgeSort} onSort={(column) => setBridgeSort((current) => toggleSort(current, column))} className="num">GWP / Our Premium</SortableTh>
                      <SortableTh column="el" sort={bridgeSort} onSort={(column) => setBridgeSort((current) => toggleSort(current, column))} className="num">Expected Annual Loss</SortableTh>
                      <SortableTh column="profit" sort={bridgeSort} onSort={(column) => setBridgeSort((current) => toggleSort(current, column))} className="num">Expected Net Profit</SortableTh>
                      <SortableTh column="aep" sort={bridgeSort} onSort={(column) => setBridgeSort((current) => toggleSort(current, column))} className="num">1-in-100 AEP</SortableTh>
                      <SortableTh column="tvar" sort={bridgeSort} onSort={(column) => setBridgeSort((current) => toggleSort(current, column))} className="num">1-in-250 TVaR</SortableTh>
                    </tr>
                  </thead>
                  <tbody>
                    {sortBy(v.bridge.steps, bridgeSort, (step, column) => {
                      if (column === 'driver') return step.label;
                      if (column === 'gwp') return step.grossPremiumM;
                      if (column === 'el') return step.expectedLossM;
                      if (column === 'profit') return step.expectedProfitM;
                      if (column === 'aep') return step.aep100M;
                      if (column === 'tvar') return step.tvar250M;
                      return null;
                    }).map((step) => (
                      <tr key={step.stepId} data-testid={`bridge-${step.stepId}`}>
                        <td>
                          <strong>{step.label}</strong>
                          <div style={{ fontSize: 10.5, color: 'var(--text-muted)', marginTop: 2 }}>
                            {PIPELINE_STEP_IDS.has(step.stepId) ? 'Current Bound → Bound + Pipeline' : 'Bound + Pipeline → Target Plan'}
                            {' · '}
                            {step.assumedCount} assumed, {step.hedgeCount} {step.hedgeCount === 1 ? 'hedge' : 'hedges'}
                          </div>
                          <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>{step.detail}</div>
                        </td>
                        <td className="num" style={{ color: bridgeTone('premium', step.grossPremiumM) }}>{signedMoney(step.grossPremiumM, v.currency)}</td>
                        <td className="num" style={{ color: bridgeTone('loss', step.expectedLossM) }}>{signedMoney(step.expectedLossM, v.currency)}</td>
                        <td className="num" style={{ color: bridgeTone('profit', step.expectedProfitM) }}>{signedMoney(step.expectedProfitM, v.currency)}</td>
                        <td className="num" style={{ color: bridgeTone('loss', step.aep100M) }}>{signedMoney(step.aep100M, v.currency)}</td>
                        <td className="num" style={{ color: bridgeTone('loss', step.tvar250M) }}>{signedMoney(step.tvar250M, v.currency)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <PlanEpDriftChart points={v.epCurve} currency={v.currency} />

          {/* Deal-by-Deal Drift Table */}
          <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 6 }}>
            Deal-by-Deal Execution vs. Planned Line &amp; Our Premium
          </div>
          <div className="table-wrap">
            <table className="dense-table" data-testid="variance-deal-table">
              <colgroup>
                <col style={{ width: 36 }} />
                <col style={{ width: '22%' }} />
                <col style={{ width: '10%' }} />
                <col style={{ width: '12%' }} />
                <col style={{ width: '8%' }} />
                <col style={{ width: '8%' }} />
                <col style={{ width: '9%' }} />
                <col style={{ width: '9%' }} />
                <col style={{ width: '8%' }} />
                <col style={{ width: '8%' }} />
                <col style={{ width: '8%' }} />
              </colgroup>
              <thead>
                <tr>
                  <SortableTh column="expand" sort={dealSort} onSort={() => undefined} sortable={false} resizable={false}>{''}</SortableTh>
                  <SortableTh column="programme" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))}>Programme</SortableTh>
                  <SortableTh column="status" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))}>CMS Status</SortableTh>
                  <SortableTh column="drift" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))}>Drift Status</SortableTh>
                  <SortableTh column="boundShare" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num" title="Signed line. A deal that is not bound and has no signed line uses its estimated signed line, else its written line.">Our Share %</SortableTh>
                  <SortableTh column="planShare" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Planned Share %</SortableTh>
                  <SortableTh column="boundGwp" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num" title="Our premium on the same share as Our Limit. Outwards hedges are a cost.">Our Premium</SortableTh>
                  <SortableTh column="planGwp" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Planned Premium</SortableTh>
                  <SortableTh column="delta" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">Δ Premium</SortableTh>
                  <SortableTh column="limit" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num" title="Our limit on the same share as Our Premium.">Our Limit</SortableTh>
                  <SortableTh column="rol" sort={dealSort} onSort={(column) => setDealSort((current) => toggleSort(current, column))} className="num">ROL (Actual / Plan)</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(v.dealRows, dealSort, (r, column) => {
                  if (column === 'programme') return `${r.cedentName} ${r.programmeName}`;
                  if (column === 'status') return r.currentStatus;
                  if (column === 'drift') return r.driftTag;
                  if (column === 'boundShare') return r.currentSignedPct;
                  if (column === 'planShare') return r.plannedSignedPct;
                  if (column === 'boundGwp') return r.currentOurGwpM;
                  if (column === 'planGwp') return r.plannedOurGwpM;
                  if (column === 'delta') return r.deltaGwpM;
                  if (column === 'limit') return r.currentOurLimitM ?? null;
                  if (column === 'rol') return r.currentRolPct;
                  return null;
                }).flatMap((r) => {
                  const open = openProgrammes.has(r.programmeId);
                  const href = programmeHref(r);
                  const layers = r.layers ?? [];
                  const name = (
                    <>
                      <strong>{r.cedentName}</strong> — {r.programmeName}
                    </>
                  );
                  const parent = (
                    <tr key={r.programmeId} data-testid={`deal-row-${r.programmeId}`}>
                      <td>
                        <button
                          type="button"
                          className="btn btn-ghost"
                          aria-expanded={open}
                          aria-label={`${open ? 'Hide' : 'Show'} layers for ${r.cedentName} ${r.programmeName}`}
                          data-testid={`expand-${r.programmeId}`}
                          onClick={() => {
                            setOpenProgrammes((current) => {
                              const next = new Set(current);
                              if (next.has(r.programmeId)) next.delete(r.programmeId);
                              else next.add(r.programmeId);
                              return next;
                            });
                          }}
                          style={{ padding: '0 4px', minWidth: 24 }}
                        >
                          {open ? '▾' : '▸'}
                        </button>
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                          {href ? (
                            <a href={href} data-testid={`programme-link-${r.programmeId}`}>
                              {name}
                            </a>
                          ) : (
                            <span>{name}</span>
                          )}
                          <span className={`badge ${r.isHedge ? 'badge-hedge' : 'badge-long'}`}>
                            {r.isHedge ? 'Outwards hedge' : 'Assumed'}
                          </span>
                        </div>
                      </td>
                      <td><span className="badge">{r.currentStatus}</span></td>
                      <td><DriftBadge tag={r.driftTag} /></td>
                      <td className="num">{r.currentSignedPct.toFixed(1)}%</td>
                      <td className="num">{r.plannedSignedPct.toFixed(1)}%</td>
                      <td className="num">{fmtMoneyM(r.currentOurGwpM, 2, { currency: v.currency })}</td>
                      <td className="num">{fmtMoneyM(r.plannedOurGwpM, 2, { currency: v.currency })}</td>
                      <td className="num" style={{ color: r.deltaGwpM >= 0 ? 'var(--teal)' : 'var(--warning)' }}>
                        {signedMoney(r.deltaGwpM, v.currency)}
                      </td>
                      <td className="num">{r.currentOurLimitM == null ? '—' : fmtMoneyM(r.currentOurLimitM, 2, { currency: v.currency })}</td>
                      <td className="num">
                        {r.currentRolPct.toFixed(1)}% / {r.plannedRolPct.toFixed(1)}%
                      </td>
                    </tr>
                  );
                  if (!open) return [parent];
                  const children = layers.length
                    ? layers.map((layer) => (
                        <tr
                          key={`${r.programmeId}-${layer.layerId}`}
                          data-testid={`layer-${r.programmeId}-${layer.layerId}`}
                          data-parent={r.programmeId}
                        >
                          <td />
                          <td style={{ paddingLeft: 18 }}>
                            <div>{layer.layerName}</div>
                            <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>{layer.structure}</div>
                          </td>
                          <td><span className="badge">Layer</span></td>
                          <td><DriftBadge tag={layer.driftTag} /></td>
                          <td className="num">{layer.currentSharePct.toFixed(1)}%</td>
                          <td className="num">{layer.plannedSharePct.toFixed(1)}%</td>
                          <td className="num">{fmtMoneyM(layer.ourPremiumM, 2, { currency: v.currency })}</td>
                          <td className="num">{fmtMoneyM(layer.plannedOurPremiumM, 2, { currency: v.currency })}</td>
                          <td className="num">{signedMoney(layer.ourPremiumM - layer.plannedOurPremiumM, v.currency)}</td>
                          <td className="num">{fmtMoneyM(layer.ourLimitM, 2, { currency: v.currency })}</td>
                          <td className="num" style={{ color: 'var(--text-muted)' }}>
                            Plan limit {fmtMoneyM(layer.plannedOurLimitM, 2, { currency: v.currency })}
                          </td>
                        </tr>
                      ))
                    : [
                        <tr key={`${r.programmeId}-empty`} data-testid={`layer-empty-${r.programmeId}`} data-parent={r.programmeId}>
                          <td />
                          <td colSpan={10} style={{ color: 'var(--text-muted)' }}>
                            This programme has no layers.
                          </td>
                        </tr>,
                      ];
                  return [parent, ...children];
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
