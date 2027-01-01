import { useQuery } from '@tanstack/react-query';
import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { api, apiUrl } from '../api/client';
import { type EpDimension, type EpMetricKey, PortfolioEpChart } from '../components/PortfolioEpChart';
import { PlanVarianceTrackerCard } from '../components/PlanVarianceTrackerCard';
import { ProfitBuildUp } from '../components/ProfitBuildUp';
import { PortfolioTimelineCompare } from '../components/PortfolioTimelineCompare';
import { RocCdfChart } from '../components/RocCdfChart';
import { SortableTh } from '../components/SortableTh';
import type {
  LayerAllocationRow,
  PortfolioEpPoint,
  PortfolioEpSlice,
  PortfolioHedgeComparisonResponse,
  PortfolioRollupResponse,
  ViewOfRisk,
} from '../types/contracts';
import { fmtCents, fmtPct, fmtPts, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

export type HedgeDisplayMode = 'with' | 'without' | 'compare';
export type PortfolioSubTab = 'live' | 'compare' | 'variance';

const RETURN_PERIOD_ORDER = [10, 25, 50, 100, 200, 250, 500, 1000];
const COTVAR_RETURN_PERIODS = [10, 20, 50, 100, 200, 250, 500, 1000] as const;

function layerCotvarAtRp(row: LayerAllocationRow, rp: number) {
  const pt = row.cotvarByRp?.[String(rp)];
  if (pt) return pt;
  return {
    standaloneTvar: row.standaloneTvar250,
    eulerCotvar: row.eulerCotvar250,
    diversificationCreditPct: row.diversificationCreditPct,
    marginalRocPct: row.marginalRocPct,
    marginalRocNote: row.marginalRocNote ?? null,
  };
}

interface ProgrammeAllocationGroup {
  programmeId: string;
  programmeName: string;
  cedentName: string;
  directionKind: 'Hedge' | 'Long' | 'Mixed';
  isHedge: boolean;
  limit: number;
  premium: number;
  el: number | null;
  noLossData: boolean;
  expectedRip: number;
  standaloneTvar: number;
  eulerCotvar: number;
  diversificationCreditPct: number;
  marginalRocPct: number | null;
  marginalRocNote: string | null;
  layers: Array<{
    row: LayerAllocationRow;
    standaloneTvar: number;
    eulerCotvar: number;
    diversificationCreditPct: number;
    marginalRocPct: number | null;
    marginalRocNote: string | null;
  }>;
}

function epPointAt(points: PortfolioEpPoint[], rp: number): PortfolioEpPoint | undefined {
  return points.find((p) => Math.abs(p.returnPeriod - rp) < 1e-6);
}

const EP_METRIC_LABELS: Record<EpMetricKey, string> = {
  aep: 'AEP',
  oep: 'OEP',
  aepTvar: 'AEP TVaR',
  oepTvar: 'OEP TVaR',
};

function PortfolioSectionTabs({
  subTab,
  onSelect,
}: {
  subTab: PortfolioSubTab;
  onSelect: (next: PortfolioSubTab) => void;
}) {
  return (
    <div className="tabs" role="tablist" aria-label="Portfolio analysis sections" style={{ marginBottom: 14 }}>
      <button type="button" role="tab" aria-selected={subTab === 'live'} className={`tab ${subTab === 'live' ? 'active' : ''}`} onClick={() => onSelect('live')}>
        Live Rollup &amp; EP Curves
      </button>
      <button type="button" role="tab" aria-selected={subTab === 'compare'} className={`tab ${subTab === 'compare' ? 'active' : ''}`} onClick={() => onSelect('compare')}>
        Compare Portfolios (YoY &amp; Plan)
      </button>
      <button type="button" role="tab" aria-selected={subTab === 'variance'} className={`tab ${subTab === 'variance' ? 'active' : ''}`} onClick={() => onSelect('variance')}>
        Current vs. Planned (Live Drift)
      </button>
    </div>
  );
}

export function PortfolioReturnsView({
  data,
  liveError = null,
  portfolioView,
  onChangeView,
  totalCapital,
  onChangeCapital,
  initialSubTab = 'live',
  subTab: controlledSubTab,
  onChangeSubTab,
  refreshKey,
  initialComparePlanId,
  initialComparePresetId = null,
}: {
  data: PortfolioHedgeComparisonResponse | null;
  liveError?: string | null;
  portfolioView: ViewOfRisk;
  onChangeView: (v: ViewOfRisk) => void;
  totalCapital: number;
  onChangeCapital: (cap: number) => void;
  initialSubTab?: PortfolioSubTab;
  subTab?: PortfolioSubTab;
  onChangeSubTab?: (next: PortfolioSubTab) => void;
  refreshKey?: number | string;
  initialComparePlanId?: string | null;
  initialComparePresetId?: string | null;
}) {
  const [subTab, setSubTabState] = useState<PortfolioSubTab>(controlledSubTab ?? initialSubTab);
  const subTabRef = useRef(subTab);
  subTabRef.current = subTab;
  useEffect(() => {
    if (controlledSubTab !== undefined && controlledSubTab !== subTabRef.current) {
      subTabRef.current = controlledSubTab;
      setSubTabState(controlledSubTab);
    }
  }, [controlledSubTab]);
  const setSubTab = (next: PortfolioSubTab) => {
    subTabRef.current = next;
    setSubTabState(next);
    onChangeSubTab?.(next);
  };
  const [mode, setMode] = useState<HedgeDisplayMode>('compare');
  const [epDim, setEpDim] = useState<EpDimension>('TOTAL');
  const [epMetric, setEpMetric] = useState<EpMetricKey>('aep');
  const [selectedSliceKey, setSelectedSliceKey] = useState<string | null>(null);
  const [comparisonSort, setComparisonSort] = useState<TableSort | null>(null);
  const [epSort, setEpSort] = useState<TableSort | null>(null);
  const [sliceSort, setSliceSort] = useState<TableSort | null>(null);
  const [rocSort, setRocSort] = useState<TableSort | null>(null);
  const [allocSort, setAllocSort] = useState<TableSort | null>(null);
  const [allocRp, setAllocRp] = useState<number>(250);
  const [expandedAllocProgs, setExpandedAllocProgs] = useState<Record<string, boolean>>({});
  const onComparisonSort = (column: string) => setComparisonSort((current) => toggleSort(current, column));
  const onEpSort = (column: string) => setEpSort((current) => toggleSort(current, column));
  const onSliceSort = (column: string) => setSliceSort((current) => toggleSort(current, column));
  const onRocSort = (column: string) => setRocSort((current) => toggleSort(current, column));
  const onAllocSort = (column: string) => setAllocSort((current) => toggleSort(current, column));

  const activeLayerAllocations = useMemo(() => {
    if (!data) return [];
    return (mode === 'without' ? data.withoutHedges : data.withHedges).layerAllocations;
  }, [data, mode]);

  const availableCotvarRps = useMemo(() => {
    const keys = new Set<number>();
    for (const row of activeLayerAllocations) {
      if (row.cotvarByRp) {
        for (const k of Object.keys(row.cotvarByRp)) {
          const n = Number(k);
          if (Number.isFinite(n) && n > 0) keys.add(n);
        }
      }
    }
    if (keys.size === 0) return [...COTVAR_RETURN_PERIODS];
    return Array.from(keys).sort((a, b) => a - b);
  }, [activeLayerAllocations]);

  const allocProgrammes = useMemo<ProgrammeAllocationGroup[]>(() => {
    const map = new Map<string, LayerAllocationRow[]>();
    for (const row of activeLayerAllocations) {
      const list = map.get(row.programmeId);
      if (list) list.push(row);
      else map.set(row.programmeId, [row]);
    }
    const groups: ProgrammeAllocationGroup[] = [];
    for (const [programmeId, rows] of map.entries()) {
      const first = rows[0];
      const allHedge = rows.every((r) => Boolean(r.isHedge));
      const anyHedge = rows.some((r) => Boolean(r.isHedge));
      const directionKind: 'Hedge' | 'Long' | 'Mixed' = allHedge ? 'Hedge' : anyHedge ? 'Mixed' : 'Long';
      let limit = 0;
      let premium = 0;
      let elSum = 0;
      let hasKnownEl = false;
      let allUnknownEl = true;
      let expectedRip = 0;
      let standaloneTvar = 0;
      let eulerCotvar = 0;
      let expectedProfit = 0;

      const layers = rows.map((row) => {
        const m = layerCotvarAtRp(row, allocRp);
        limit += row.limit;
        premium += row.premium;
        if (row.el != null) {
          elSum += row.el;
          hasKnownEl = true;
        }
        if (!row.noLossData) allUnknownEl = false;
        expectedRip += row.expectedRip;
        standaloneTvar += m.standaloneTvar;
        eulerCotvar += m.eulerCotvar;
        // The rollup sends each row's profit. This fallback is only for an older saved result,
        // and it takes brokerage off like every other profit figure.
        expectedProfit +=
          row.expectedProfit ?? (row.premium - (row.brokerage ?? 0) + row.expectedRip - (row.el ?? 0));
        return {
          row,
          standaloneTvar: m.standaloneTvar,
          eulerCotvar: m.eulerCotvar,
          diversificationCreditPct: m.diversificationCreditPct,
          marginalRocPct: m.marginalRocPct,
          marginalRocNote: m.marginalRocNote ?? null,
        };
      });

      const saAbs = Math.abs(standaloneTvar);
      const diversificationCreditPct =
        layers.length === 1
          ? layers[0].diversificationCreditPct
          : saAbs > 1e-9
            ? (1 - (allHedge ? Math.abs(eulerCotvar) : eulerCotvar) / saAbs) * 100
            : 0;

      let marginalRocPct: number | null = null;
      let marginalRocNote: string | null = null;
      if (layers.length === 1) {
        marginalRocPct = layers[0].marginalRocPct;
        marginalRocNote = layers[0].marginalRocNote;
      } else {
        const rawMroc = allHedge
          ? eulerCotvar < -1e-9
            ? (expectedProfit / eulerCotvar) * 100
            : 0
          : eulerCotvar > 1e-9
            ? (expectedProfit / eulerCotvar) * 100
            : 0;
        if (Math.abs(rawMroc) >= 100_000) {
          marginalRocPct = null;
          marginalRocNote = 'n/m';
        } else {
          marginalRocPct = Math.round(rawMroc * 100) / 100;
          marginalRocNote = null;
        }
      }

      groups.push({
        programmeId,
        programmeName: (first.programmeName || '').trim() || programmeId,
        cedentName: first.cedentName,
        directionKind,
        isHedge: allHedge,
        limit,
        premium,
        el: hasKnownEl ? elSum : null,
        noLossData: allUnknownEl,
        expectedRip,
        standaloneTvar,
        eulerCotvar,
        diversificationCreditPct,
        marginalRocPct,
        marginalRocNote,
        layers,
      });
    }
    return groups;
  }, [activeLayerAllocations, allocRp]);

  const anyAllocExpanded = allocProgrammes.some((g) => Boolean(expandedAllocProgs[g.programmeId]));
  const toggleAllAllocProgs = () => {
    if (anyAllocExpanded) {
      setExpandedAllocProgs({});
    } else {
      const next: Record<string, boolean> = {};
      for (const g of allocProgrammes) next[g.programmeId] = true;
      setExpandedAllocProgs(next);
    }
  };

  if (subTab !== 'live' || !data) {
    return (
      <>
        <PortfolioSectionTabs subTab={subTab} onSelect={setSubTab} />
        {subTab === 'variance' ? (
          <PlanVarianceTrackerCard
            totalCapital={totalCapital}
            portfolioView={portfolioView}
            initialPlanId={initialComparePlanId}
          />
        ) : subTab === 'compare' ? (
          <PortfolioTimelineCompare
            defaultCapital={totalCapital}
            defaultView={portfolioView}
            refreshKey={refreshKey}
            initialPresetId={initialComparePresetId}
          />
        ) : liveError ? (
          <div className="error-banner">{liveError}</div>
        ) : (
          <div className="card" style={{ color: 'var(--text-muted)' }}>
            Evaluating portfolio rollup (with &amp; without hedges)…
          </div>
        )}
      </>
    );
  }

  const { withHedges, withoutHedges, accretion } = data;
  const { fmtMoneyM, unitM, mark } = moneyIn(withHedges.currency);
  const active: PortfolioRollupResponse = mode === 'without' ? withoutHedges : withHedges;
  const includeHedgesForExport = mode !== 'without';
  const deployedCapitalM = active.deployedCollateral;
  // The box is typed in dollars. The rollup states the same capital in the book's currency.
  const fundCapitalM = active.totalCapital;
  const capitalUtilPct =
    active.capitalUtilizationPct ?? (fundCapitalM > 0 ? (deployedCapitalM / fundCapitalM) * 100 : 0);
  const capitalHeadroomM = active.capitalHeadroomM ?? fundCapitalM - deployedCapitalM;
  const capitalExceeded = active.capitalExceeded ?? deployedCapitalM > fundCapitalM + 1e-6;

  const activeEpCurve: PortfolioEpPoint[] = active.epCurve ?? [];
  const grossEpCurve: PortfolioEpPoint[] = withoutHedges.epCurve ?? [];
  const activeSlices: PortfolioEpSlice[] =
    epDim === 'REGION'
      ? active.epByRegion ?? []
      : epDim === 'PERIL'
        ? active.epByPeril ?? []
        : epDim === 'REGION_PERIL'
          ? active.epByRegionPeril ?? []
          : [];

  const inspectedSlice = selectedSliceKey ? activeSlices.find((s) => s.key === selectedSliceKey) ?? null : null;

  const verdictTone = !accretion.hasHedges
    ? 'neutral'
    : accretion.isAccretive
      ? 'positive'
      : 'negative';

  const comparisonRows: {
    label: string;
    gross: string;
    net: string;
    delta: string;
    grossN: number;
    netN: number;
    deltaN: number;
    good: boolean | null;
  }[] = [
    {
      label: 'Deployed Capital',
      gross: fmtMoneyM(withoutHedges.deployedCollateral, 2),
      net: fmtMoneyM(withHedges.deployedCollateral, 2),
      delta: fmtMoneyM(withHedges.deployedCollateral - withoutHedges.deployedCollateral, 2, { signed: true }),
      grossN: withoutHedges.deployedCollateral,
      netN: withHedges.deployedCollateral,
      deltaN: withHedges.deployedCollateral - withoutHedges.deployedCollateral,
      good: withHedges.deployedCollateral <= withoutHedges.deployedCollateral,
    },
    {
      label: 'Net Premium',
      gross: fmtMoneyM(withoutHedges.grossPremium, 2),
      net: fmtMoneyM(withHedges.netPremium ?? withHedges.grossPremium, 2),
      delta: fmtMoneyM(-accretion.hedgePremiumM, 2, { signed: true }),
      grossN: withoutHedges.grossPremium,
      netN: withHedges.netPremium ?? withHedges.grossPremium,
      deltaN: -accretion.hedgePremiumM,
      good: null,
    },
    {
      label: 'Expected Loss (Net)',
      gross: withoutHedges.lossDataIncomplete ? 'unknown' : fmtMoneyM(withoutHedges.expectedLoss, 2),
      net: withHedges.lossDataIncomplete ? 'unknown' : fmtMoneyM(withHedges.expectedLoss, 2),
      delta: fmtMoneyM(withHedges.expectedLoss - withoutHedges.expectedLoss, 2, { signed: true }),
      grossN: withoutHedges.expectedLoss,
      netN: withHedges.expectedLoss,
      deltaN: withHedges.expectedLoss - withoutHedges.expectedLoss,
      good: withHedges.expectedLoss <= withoutHedges.expectedLoss,
    },
    {
      label: 'Expected Profit',
      gross: fmtMoneyM(withoutHedges.expectedProfit, 2),
      net: fmtMoneyM(withHedges.expectedProfit, 2),
      delta: fmtMoneyM(accretion.deltaExpectedProfitM, 2, { signed: true }),
      grossN: withoutHedges.expectedProfit,
      netN: withHedges.expectedProfit,
      deltaN: accretion.deltaExpectedProfitM,
      good: accretion.deltaExpectedProfitM >= 0,
    },
    {
      label: 'Mean ROC',
      gross: fmtPct(withoutHedges.meanRocPct, 2),
      net: fmtPct(withHedges.meanRocPct, 2),
      delta: fmtPts(accretion.deltaMeanRocPct, 2),
      grossN: withoutHedges.meanRocPct,
      netN: withHedges.meanRocPct,
      deltaN: accretion.deltaMeanRocPct,
      good: accretion.deltaMeanRocPct >= 0,
    },
    {
      label: 'No-Event ROC',
      gross: fmtPct(withoutHedges.noEventRocPct, 2),
      net: fmtPct(withHedges.noEventRocPct, 2),
      delta: fmtPts(accretion.deltaNoEventRocPct, 2),
      grossN: withoutHedges.noEventRocPct,
      netN: withHedges.noEventRocPct,
      deltaN: accretion.deltaNoEventRocPct,
      good: accretion.deltaNoEventRocPct >= 0,
    },
    {
      label: 'Break-Even Prob',
      gross: fmtPct(withoutHedges.breakEvenProbPct, 1),
      net: fmtPct(withHedges.breakEvenProbPct, 1),
      delta: fmtPts(accretion.deltaBreakEvenProbPct, 2),
      grossN: withoutHedges.breakEvenProbPct,
      netN: withHedges.breakEvenProbPct,
      deltaN: accretion.deltaBreakEvenProbPct,
      good: accretion.deltaBreakEvenProbPct >= 0,
    },
    {
      label: '1-in-250 VaR',
      gross: fmtMoneyM(withoutHedges.portfolioVar250, 2),
      net: fmtMoneyM(withHedges.portfolioVar250, 2),
      delta: fmtMoneyM(accretion.deltaVar250M, 2, { signed: true }),
      grossN: withoutHedges.portfolioVar250,
      netN: withHedges.portfolioVar250,
      deltaN: accretion.deltaVar250M,
      good: accretion.deltaVar250M <= 0,
    },
    {
      label: '1-in-250 TVaR',
      gross: fmtMoneyM(withoutHedges.portfolioTvar250, 2),
      net: fmtMoneyM(withHedges.portfolioTvar250, 2),
      delta: fmtMoneyM(accretion.deltaTvar250M, 2, { signed: true }),
      grossN: withoutHedges.portfolioTvar250,
      netN: withHedges.portfolioTvar250,
      deltaN: accretion.deltaTvar250M,
      good: accretion.deltaTvar250M <= 0,
    },
    {
      label: 'Return on 1-in-250 TVaR',
      gross: fmtPct(accretion.grossReturnOnTvarPct, 2),
      net: fmtPct(accretion.netReturnOnTvarPct, 2),
      delta: fmtPts(accretion.deltaReturnOnTvarPct, 2),
      grossN: accretion.grossReturnOnTvarPct,
      netN: accretion.netReturnOnTvarPct,
      deltaN: accretion.deltaReturnOnTvarPct,
      good: accretion.deltaReturnOnTvarPct >= 0,
    },
  ];

  const rocQuantileRows = [
    { label: 'No-Event ROC', gross: withoutHedges.quantiles?.noEvents ?? withoutHedges.noEventRocPct, net: active.quantiles?.noEvents ?? active.noEventRocPct },
    { label: 'Mean ROC', gross: withoutHedges.quantiles?.mean ?? withoutHedges.meanRocPct, net: active.quantiles?.mean ?? active.meanRocPct },
    { label: '50th% (Median)', gross: withoutHedges.quantiles?.['50.0th'], net: active.quantiles?.['50.0th'] },
    { label: '90th% (1-in-10)', gross: withoutHedges.quantiles?.['90.0th'], net: active.quantiles?.['90.0th'] },
    { label: '95th% (1-in-20)', gross: withoutHedges.quantiles?.['95.0th'], net: active.quantiles?.['95.0th'] },
    { label: '98th% (1-in-50)', gross: withoutHedges.quantiles?.['98.0th'], net: active.quantiles?.['98.0th'] },
    { label: '99th% (1-in-100)', gross: withoutHedges.quantiles?.['99.0th'], net: active.quantiles?.['99.0th'] },
    { label: '99.6th% (1-in-250)', gross: withoutHedges.quantiles?.['99.6th'], net: active.quantiles?.['99.6th'] },
  ];

  return (
    <>
      <PortfolioSectionTabs subTab={subTab} onSelect={setSubTab} />
      <>
          <div className="card">
            <div className="card-title">
              <span>{active.portfolioName}</span>
              <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                <div className="seg" role="group" aria-label="Hedge view mode">
                  <button
                    type="button"
                    className={mode === 'compare' ? 'active' : ''}
                    onClick={() => setMode('compare')}
                  >
                    Side-by-Side
                  </button>
                  <button
                    type="button"
                    className={mode === 'with' ? 'active' : ''}
                    onClick={() => setMode('with')}
                  >
                    With Hedges ({withHedges.hedgeCount ?? 0})
                  </button>
                  <button
                    type="button"
                    className={mode === 'without' ? 'active' : ''}
                    onClick={() => setMode('without')}
                  >
                    Without Hedges
                  </button>
                </div>
                <select
                  aria-label="Portfolio view of risk"
                  value={portfolioView}
                  onChange={(e) => onChangeView(e.target.value as ViewOfRisk)}
                >
                  <option value="ADJUSTED">Adjusted view</option>
                  <option value="UNADJUSTED">Unadjusted view</option>
                </select>
                <label style={{ color: 'var(--text-muted)', fontSize: 12 }}>
                  Fund Capital ({moneyIn('USD').unitM})
                  <input
                    type="number"
                    min={1}
                    value={totalCapital}
                    onChange={(e) => {
                      const val = Number(e.target.value);
                      if (Number.isFinite(val) && val > 0) onChangeCapital(val);
                    }}
                    style={{ width: 84, marginLeft: 6 }}
                  />
                </label>
                <span style={{ color: 'var(--text-muted)', fontSize: 11 }}>
                  Rollup: {active.computeMs} ms
                </span>
                <a
                  className="btn btn-ghost"
                  style={{ textDecoration: 'none' }}
                  href={apiUrl(
                    `/api/exports/portfolio-csv?view=${portfolioView}&totalCapital=${totalCapital}&includeHedges=${includeHedgesForExport}`,
                  )}
                  download
                >
                  Export CSV
                </a>
                <a
                  className="btn btn-ghost"
                  style={{ textDecoration: 'none' }}
                  href={apiUrl(
                    `/api/exports/portfolio-tearsheet?view=${portfolioView}&totalCapital=${totalCapital}&includeHedges=${includeHedgesForExport}`,
                  )}
                  target="_blank"
                  rel="noreferrer"
                >
                  Tear Sheet
                </a>
              </div>
            </div>
            {/* Hedge Accretion Summary Strip */}
            <div className={`accretion-banner tone-${verdictTone}`} data-testid="hedge-accretion-banner">
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span
                  className={`badge ${
                    !accretion.hasHedges ? '' : accretion.isAccretive ? 'badge-long' : 'badge-hedge-dilutive'
                  }`}
                >
                  {accretion.accretionVerdict}
                </span>
                <span style={{ fontSize: 12.5, color: 'var(--text-strong)', fontWeight: 500 }}>
                  {accretion.accretionReason}
                </span>
              </div>
              {accretion.hasHedges && (
                <div className="accretion-metrics">
                  <div>
                    <span>RoTVaR Δ</span>
                    <b className={accretion.deltaReturnOnTvarPct >= 0 ? 'delta-pos' : 'delta-neg'}>
                      {fmtPts(accretion.deltaReturnOnTvarPct, 2)}
                    </b>
                  </div>
                  <div>
                    <span>TVaR 250 Saved</span>
                    <b className={accretion.tvar250ReductionM >= 0 ? 'delta-pos' : 'delta-neg'}>
                      {fmtMoneyM(accretion.tvar250ReductionM, 2)}
                    </b>
                  </div>
                  <div>
                    <span>Net Hedge Cost</span>
                    <b>{fmtMoneyM(accretion.netHedgeCostM, 2)}</b>
                  </div>
                  <div>
                    <span>Cost / {mark.trim()} TVaR Saved</span>
                    <b>{fmtCents(accretion.costPerDollarTvarSaved, 1, withHedges.currency)}</b>
                  </div>
                  <div>
                    <span>Mean ROC Δ</span>
                    <b className={accretion.deltaMeanRocPct >= 0 ? 'delta-pos' : 'delta-neg'}>
                      {fmtPts(accretion.deltaMeanRocPct, 2)}
                    </b>
                  </div>
                </div>
              )}
            </div>

            {capitalExceeded && (
              <div className="error-banner" role="alert" data-testid="capital-exceeded-banner">
                <strong>Capital Constraint Violation:</strong> Auto-calculated Deployed Capital (
                <strong>{fmtMoneyM(deployedCapitalM, 2)}</strong>, Σ (Limit − Premium) × Line + Hedge Cost) exceeds Fund Capital (
                <strong>{fmtMoneyM(fundCapitalM, 2)}</strong>) by{' '}
                <strong>{fmtMoneyM(Math.abs(capitalHeadroomM), 2)}</strong> ({fmtPct(capitalUtilPct, 1)} utilization).
                Increase Fund Capital or reduce bound lines.
              </div>
            )}

            <div className="grid-kpi">
              <div className="kpi">
                <div className="kpi-label">Mean ROC</div>
                <div className="kpi-val">{fmtPct(active.meanRocPct, 2)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Return on 1-in-250 TVaR</div>
                <div className="kpi-val">{fmtPct(active.returnOnTvarPct ?? 0, 2)}</div>
              </div>
              <div
                className="kpi"
                data-testid="deployed-capital-kpi"
                title="Assumed layers: max(0, limit − premium) × line. Hedges: premium × line. The same formula with hedges in the book and with hedges left out."
              >
                <div className="kpi-label">
                  {mode === 'without' ? 'Deployed capital, long only' : 'Deployed capital, hedges included'}
                </div>
                <div className="kpi-val" style={{ color: capitalExceeded ? 'var(--negative)' : 'var(--text-strong)' }}>
                  {fmtMoneyM(deployedCapitalM, 2)}
                </div>
                <div className="kpi-sub">
                  {mode === 'without'
                    ? `With hedges ${fmtMoneyM(withHedges.deployedCollateral, 2)}`
                    : `Long only ${fmtMoneyM(withoutHedges.deployedCollateral, 2)}`}
                  {' · '}
                  {fmtPct(capitalUtilPct, 1)} of {fmtMoneyM(fundCapitalM, 0)} ·{' '}
                  {capitalExceeded
                    ? `Over by ${fmtMoneyM(Math.abs(capitalHeadroomM), 1)}`
                    : `${fmtMoneyM(capitalHeadroomM, 1)} headroom`}
                </div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Break-Even Prob</div>
                <div className="kpi-val">{fmtPct(active.breakEvenProbPct, 1)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Expected Profit</div>
                <div className="kpi-val">{fmtMoneyM(active.expectedProfit, 2)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">1-in-250 TVaR</div>
                <div className="kpi-val">{fmtMoneyM(active.portfolioTvar250, 2)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Co-TVaR Sum Err</div>
                <div className="kpi-val" style={{ color: 'var(--positive)' }}>
                  {active.cotvarSumCheckDiff.toExponential(1)}
                </div>
              </div>
            </div>

            <ProfitBuildUp build={active.profitBuildUp} currency={active.currency} />

            {mode === 'compare' && (
              <section className="hedge-compare" data-testid="hedge-comparison-table" aria-label="With hedges against the long-only book">
                <div className="hedge-compare-head">
                  <h2>With hedges against the long-only book</h2>
                  <div className="hedge-compare-sort" role="group" aria-label="Sort comparison">
                    {(
                      [
                        ['metric', 'Metric'],
                        ['gross', 'Without Hedges (Long Only)'],
                        ['net', 'With Hedges (Net)'],
                        ['delta', 'Hedge Impact (Δ)'],
                      ] as const
                    ).map(([column, label]) => {
                      const active = comparisonSort?.column === column;
                      return (
                        <button
                          key={column}
                          type="button"
                          className={active ? 'active' : undefined}
                          aria-pressed={active}
                          onClick={() => onComparisonSort(column)}
                        >
                          {label}
                          {active ? (comparisonSort?.dir === 'asc' ? ' ▲' : ' ▼') : ''}
                        </button>
                      );
                    })}
                  </div>
                </div>
                <div className="hedge-compare-grid">
                  {sortBy(comparisonRows, comparisonSort, (r, column) => {
                    switch (column) {
                      case 'metric':
                        return r.label;
                      case 'gross':
                        return r.grossN;
                      case 'net':
                        return r.netN;
                      case 'delta':
                        return r.deltaN;
                      default:
                        return null;
                    }
                  }).map((r) => (
                    <article key={r.label} className="hedge-compare-card">
                      <h3>{r.label}</h3>
                      <dl>
                        <div>
                          <dt>Long only</dt>
                          <dd>{r.gross}</dd>
                        </div>
                        <div>
                          <dt>Net</dt>
                          <dd>{r.net}</dd>
                        </div>
                        <div>
                          <dt>Impact</dt>
                          <dd className={r.good == null ? undefined : r.good ? 'delta-pos' : 'delta-neg'}>{r.delta}</dd>
                        </div>
                      </dl>
                    </article>
                  ))}
                </div>
              </section>
            )}
          </div>

          {/* Live Rollup Exceedance Probability (OEP / AEP / TVaR) & Splits */}
          <div className="card" data-testid="live-ep-card">
            <div className="card-title">
              <span>
                Live Rollup EP Curves &amp; Return Period Losses ({active.currency} M)
                <span className="badge" style={{ marginLeft: 8 }}>
                  {mode === 'without' ? 'Long Only' : 'Net of Hedges'}
                </span>
              </span>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                <div className="seg" role="group" aria-label="EP split dimension">
                  <button
                    type="button"
                    className={epDim === 'TOTAL' ? 'active' : ''}
                    onClick={() => {
                      setEpDim('TOTAL');
                      setSelectedSliceKey(null);
                    }}
                  >
                    Total Portfolio
                  </button>
                  <button
                    type="button"
                    className={epDim === 'REGION' ? 'active' : ''}
                    onClick={() => {
                      setEpDim('REGION');
                      setSelectedSliceKey(null);
                    }}
                  >
                    By Region ({(active.epByRegion ?? []).length})
                  </button>
                  <button
                    type="button"
                    className={epDim === 'PERIL' ? 'active' : ''}
                    onClick={() => {
                      setEpDim('PERIL');
                      setSelectedSliceKey(null);
                    }}
                  >
                    By Peril ({(active.epByPeril ?? []).length})
                  </button>
                  <button
                    type="button"
                    className={epDim === 'REGION_PERIL' ? 'active' : ''}
                    onClick={() => {
                      setEpDim('REGION_PERIL');
                      setSelectedSliceKey(null);
                    }}
                  >
                    By Region-Peril ({(active.epByRegionPeril ?? []).length})
                  </button>
                </div>

                {epDim !== 'TOTAL' && (
                  <div className="seg" role="group" aria-label="Split EP metric">
                    {(['aep', 'oep', 'aepTvar', 'oepTvar'] as EpMetricKey[]).map((m) => (
                      <button
                        key={m}
                        type="button"
                        className={epMetric === m ? 'active' : ''}
                        onClick={() => setEpMetric(m)}
                      >
                        {EP_METRIC_LABELS[m]}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div className="grid-2" style={{ alignItems: 'start' }}>
              <div>
                {inspectedSlice && (
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      marginBottom: 8,
                      fontSize: 12,
                      color: 'var(--accent-soft)',
                    }}
                  >
                    <span>
                      Inspecting <strong>{inspectedSlice.label}</strong> (OEP · AEP · AEP TVaR)
                    </span>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      style={{ height: 24, padding: '0 8px', fontSize: 11 }}
                      onClick={() => setSelectedSliceKey(null)}
                    >
                      Show all splits
                    </button>
                  </div>
                )}
                <PortfolioEpChart
                  epCurve={activeEpCurve}
                  comparisonEpCurve={mode === 'compare' && accretion.hasHedges ? grossEpCurve : null}
                  slices={activeSlices}
                  dimension={epDim}
                  metric={epMetric}
                  selectedSliceKey={selectedSliceKey}
                  primaryLabel={mode === 'without' ? 'Long Only' : 'Net'}
                  comparisonLabel="Without Hedges"
                  currency={active.currency}
                />
              </div>

              <div data-testid="return-period-numbers-table">
                <div style={{ fontWeight: 600, marginBottom: 8 }}>
                  {epDim === 'TOTAL'
                    ? 'Computed Return Period Losses — Total Portfolio'
                    : inspectedSlice
                      ? `Computed Return Period Losses — ${inspectedSlice.label}`
                      : `Return Period ${EP_METRIC_LABELS[epMetric]} by ${
                          epDim === 'REGION' ? 'Region' : epDim === 'PERIL' ? 'Peril' : 'Region-Peril'
                        }`}
                </div>

                {epDim === 'TOTAL' || inspectedSlice ? (
                  <div className="table-wrap">
                    <table className="dense-table">
                      <thead>
                        <tr>
                          <SortableTh column="rp" sort={epSort} onSort={onEpSort}>Return Period</SortableTh>
                          <SortableTh column="prob" sort={epSort} onSort={onEpSort} className="num">Prob</SortableTh>
                          <SortableTh column="oep" sort={epSort} onSort={onEpSort} className="num">OEP</SortableTh>
                          <SortableTh column="oepTvar" sort={epSort} onSort={onEpSort} className="num">OEP TVaR</SortableTh>
                          <SortableTh column="aep" sort={epSort} onSort={onEpSort} className="num">AEP</SortableTh>
                          <SortableTh column="aepTvar" sort={epSort} onSort={onEpSort} className="num">AEP TVaR</SortableTh>
                          {epDim === 'TOTAL' && mode === 'compare' && accretion.hasHedges && (
                            <SortableTh column="delta" sort={epSort} onSort={onEpSort} className="num">AEP TVaR Δ</SortableTh>
                          )}
                        </tr>
                      </thead>
                      <tbody>
                        {sortBy(inspectedSlice ? inspectedSlice.epPoints : activeEpCurve, epSort, (pt, column) => {
                          const grossPt = epDim === 'TOTAL' ? epPointAt(grossEpCurve, pt.returnPeriod) : undefined;
                          switch (column) {
                            case 'rp':
                              return pt.returnPeriod;
                            case 'prob':
                              return pt.probability;
                            case 'oep':
                              return pt.oep;
                            case 'oepTvar':
                              return pt.oepTvar;
                            case 'aep':
                              return pt.aep;
                            case 'aepTvar':
                              return pt.aepTvar;
                            case 'delta':
                              return grossPt ? pt.aepTvar - grossPt.aepTvar : null;
                            default:
                              return null;
                          }
                        }).map((pt) => {
                          const grossPt = epDim === 'TOTAL' ? epPointAt(grossEpCurve, pt.returnPeriod) : undefined;
                          const deltaTvar = grossPt ? pt.aepTvar - grossPt.aepTvar : 0;
                          return (
                            <tr key={pt.returnPeriod}>
                              <td style={{ fontWeight: pt.returnPeriod === 100 || pt.returnPeriod === 250 ? 600 : 400 }}>
                                1-in-{Math.round(pt.returnPeriod)}
                              </td>
                              <td className="num" style={{ color: 'var(--text-muted)' }}>
                                {(pt.probability * 100).toFixed(pt.returnPeriod >= 1000 ? 1 : pt.returnPeriod >= 250 ? 1 : 0)}%
                              </td>
                              <td className="num">{fmtMoneyM(pt.oep, 2)}</td>
                              <td className="num">{fmtMoneyM(pt.oepTvar, 2)}</td>
                              <td className="num" style={{ fontWeight: 600 }}>
                                {fmtMoneyM(pt.aep, 2)}
                              </td>
                              <td className="num" style={{ fontWeight: 600, color: 'var(--accent-soft)' }}>
                                {fmtMoneyM(pt.aepTvar, 2)}
                              </td>
                              {epDim === 'TOTAL' && mode === 'compare' && accretion.hasHedges && (
                                <td
                                  className={`num ${deltaTvar <= 0 ? 'delta-pos' : 'delta-neg'}`}
                                  style={{ fontWeight: 600 }}
                                >
                                  {fmtMoneyM(deltaTvar, 2, { signed: true })}
                                </td>
                              )}
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div style={{ color: 'var(--text-muted)', fontSize: 12 }}>
                    Click any row in the split table below to inspect its full OEP · AEP · TVaR curve.
                  </div>
                )}
              </div>
            </div>

            {epDim !== 'TOTAL' && (
              <div style={{ marginTop: 14 }} data-testid="ep-splits-table">
                <div style={{ fontWeight: 600, marginBottom: 8 }}>
                  {epDim === 'REGION' ? 'Region' : epDim === 'PERIL' ? 'Peril' : 'Region-Peril'} Return Period Table ({EP_METRIC_LABELS[epMetric]}, {active.currency} M)
                </div>
                <div className="table-wrap">
                  <table className="dense-table">
                    <thead>
                      <tr>
                        <SortableTh column="label" sort={sliceSort} onSort={onSliceSort}>
                          {epDim === 'REGION' ? 'Region' : epDim === 'PERIL' ? 'Peril' : 'Region-Peril'}
                        </SortableTh>
                        <SortableTh column="aal" sort={sliceSort} onSort={onSliceSort} className="num">AAL</SortableTh>
                        <SortableTh column="sd" sort={sliceSort} onSort={onSliceSort} className="num">SD</SortableTh>
                        {RETURN_PERIOD_ORDER.map((rp) => (
                          <SortableTh key={rp} column={`rp-${rp}`} sort={sliceSort} onSort={onSliceSort} className="num">
                            1-in-{rp}
                          </SortableTh>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {activeSlices.length === 0 && (
                        <tr>
                          <td colSpan={3 + RETURN_PERIOD_ORDER.length} className="empty-cell">
                            No active losses in this split.
                          </td>
                        </tr>
                      )}
                      {sortBy(activeSlices, sliceSort, (slice, column) => {
                        if (column === 'label') return slice.label;
                        if (column === 'aal') return slice.aal;
                        if (column === 'sd') return slice.sd;
                        if (column.startsWith('rp-')) {
                          const rp = Number(column.slice(3));
                          const pt = epPointAt(slice.epPoints, rp);
                          return pt ? pt[epMetric] : 0;
                        }
                        return null;
                      }).map((slice) => {
                        const isSelected = selectedSliceKey === slice.key;
                        return (
                          <tr
                            key={slice.key}
                            onClick={() => setSelectedSliceKey(isSelected ? null : slice.key)}
                            style={{
                              cursor: 'pointer',
                              background: isSelected ? 'var(--accent-bg)' : undefined,
                            }}
                            title="Click to inspect OEP, AEP, and TVaR for this split"
                          >
                            <td style={{ fontWeight: 600 }}>{slice.label}</td>
                            <td className="num">{fmtMoneyM(slice.aal, 2)}</td>
                            <td className="num" style={{ color: 'var(--text-muted)' }}>
                              {fmtMoneyM(slice.sd, 2)}
                            </td>
                            {RETURN_PERIOD_ORDER.map((rp) => {
                              const pt = epPointAt(slice.epPoints, rp);
                              const val = pt ? pt[epMetric] : 0;
                              return (
                                <td
                                  key={rp}
                                  className="num"
                                  style={{ fontWeight: rp === 100 || rp === 250 ? 600 : 400 }}
                                >
                                  {fmtMoneyM(val, 2)}
                                </td>
                              );
                            })}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
          {/* ROC Distribution & Return Period ROC Quantiles */}
          <div className="card">
            <div className="card-title">
              <span>Fund Return on Capital (ROC) Distribution &amp; Return Period Quantiles</span>
            </div>
            <div className="grid-2">
              <div>
                <RocCdfChart
                  data={active}
                  comparisonData={mode === 'without' || !accretion.hasHedges ? null : withoutHedges}
                  primaryLabel={mode === 'without' ? `Long Only (${active.view})` : `With Hedges (${active.view})`}
                  comparisonLabel={`Without Hedges (${withoutHedges.view})`}
                />
              </div>
              <div data-testid="return-period-roc-table">
                <div style={{ fontWeight: 600, marginBottom: 8 }}>Computed ROC Distribution Quantiles</div>
                <div className="table-wrap">
                  <table className="dense-table">
                    <thead>
                      <tr>
                        <SortableTh column="label" sort={rocSort} onSort={onRocSort}>Percentile / Return Period</SortableTh>
                        {mode === 'compare' ? (
                          <>
                            <SortableTh column="gross" sort={rocSort} onSort={onRocSort} className="num">Without Hedges</SortableTh>
                            <SortableTh column="net" sort={rocSort} onSort={onRocSort} className="num">With Hedges</SortableTh>
                            <SortableTh column="delta" sort={rocSort} onSort={onRocSort} className="num">Hedge Δ</SortableTh>
                          </>
                        ) : (
                          <SortableTh column="net" sort={rocSort} onSort={onRocSort} className="num">Computed ROC</SortableTh>
                        )}
                      </tr>
                    </thead>
                    <tbody>
                      {sortBy(rocQuantileRows, rocSort, (row, column) => {
                        const delta = row.net != null && row.gross != null ? row.net - row.gross : null;
                        switch (column) {
                          case 'label':
                            return row.label;
                          case 'gross':
                            return row.gross;
                          case 'net':
                            return row.net;
                          case 'delta':
                            return delta;
                          default:
                            return null;
                        }
                      }).map((row) => {
                        const delta =
                          row.net != null && row.gross != null ? row.net - row.gross : null;
                        return (
                          <tr key={row.label}>
                            <td style={{ fontWeight: row.label.includes('1-in-100') || row.label.includes('1-in-250') || row.label === 'Mean ROC' ? 600 : 400 }}>
                              {row.label}
                            </td>
                            {mode === 'compare' ? (
                              <>
                                <td className="num">{fmtPct(row.gross, 2)}</td>
                                <td className="num" style={{ fontWeight: 600 }}>
                                  {fmtPct(row.net, 2)}
                                </td>
                                <td
                                  className={`num ${delta == null ? '' : delta >= 0 ? 'delta-pos' : 'delta-neg'}`}
                                  style={{ fontWeight: 600 }}
                                >
                                  {delta != null ? fmtPts(delta, 2) : '—'}
                                </td>
                              </>
                            ) : (
                              <td className="num" style={{ fontWeight: 600 }}>
                                {fmtPct(row.net, 2)}
                              </td>
                            )}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </div>

          <div className="card" data-testid="euler-capital-allocation">
            <div className="card-title" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>Euler Capital Allocation · Co-TVaR 1-in-{allocRp.toLocaleString()}</span>
                <span className="badge">
                  {mode === 'without' ? 'Long Only' : 'Net of Hedges'}
                </span>
              </span>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontWeight: 400 }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-muted)' }}>
                  <span>Return period</span>
                  <select
                    aria-label="Co-TVaR return period"
                    data-testid="euler-rp-select"
                    value={allocRp}
                    onChange={(e) => setAllocRp(Number(e.target.value))}
                    style={{ height: 26, fontSize: 12, padding: '0 6px' }}
                  >
                    {availableCotvarRps.map((rp) => (
                      <option key={rp} value={rp}>
                        1-in-{rp.toLocaleString()}
                      </option>
                    ))}
                  </select>
                </label>
                {allocProgrammes.length > 0 && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    style={{ fontSize: 11.5, padding: '2px 8px', height: 26 }}
                    onClick={toggleAllAllocProgs}
                    data-testid="euler-expand-all-btn"
                  >
                    {anyAllocExpanded ? 'Collapse layers' : 'Expand layers'}
                  </button>
                )}
              </span>
            </div>
            <div className="table-wrap">
              <table className="dense-table">
                <thead>
                  <tr>
                    <SortableTh column="cedent" sort={allocSort} onSort={onAllocSort}>Cedent</SortableTh>
                    <SortableTh column="layer" sort={allocSort} onSort={onAllocSort}>
                      {anyAllocExpanded ? 'Programme / Layer' : 'Programme'}
                    </SortableTh>
                    <SortableTh column="dir" sort={allocSort} onSort={onAllocSort}>Dir</SortableTh>
                    <SortableTh column="limit" sort={allocSort} onSort={onAllocSort} className="num" title={`Limit (${unitM})`}>
                      Lim
                    </SortableTh>
                    <SortableTh column="prem" sort={allocSort} onSort={onAllocSort} className="num" title="Signed Premium (+ received / − hedge cost)">
                      Prem
                    </SortableTh>
                    <SortableTh column="el" sort={allocSort} onSort={onAllocSort} className="num" title="Expected loss (+ assumed / − hedge recovery)">
                      EL
                    </SortableTh>
                    <SortableTh column="rip" sort={allocSort} onSort={onAllocSort} className="num" title="Expected reinstatement premium">
                      RIP
                    </SortableTh>
                    <SortableTh column="tvar" sort={allocSort} onSort={onAllocSort} className="num" title={`Standalone 1-in-${allocRp.toLocaleString()} TVaR`}>
                      TVaR
                    </SortableTh>
                    <SortableTh column="euler" sort={allocSort} onSort={onAllocSort} className="num" title={`Euler co-TVaR at 1-in-${allocRp.toLocaleString()} (negative = hedge tail relief)`}>
                      Euler
                    </SortableTh>
                    <SortableTh column="div" sort={allocSort} onSort={onAllocSort} className="num" title="Diversification credit / residual basis">
                      Div
                    </SortableTh>
                    <SortableTh column="mroc" sort={allocSort} onSort={onAllocSort} className="num" title="Marginal return on capital (or hedge cost % of TVaR saved)">
                      mROC
                    </SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {allocProgrammes.length === 0 && (
                    <tr>
                      <td colSpan={11} className="empty-cell">
                        No bound layers in this view.
                      </td>
                    </tr>
                  )}
                  {sortBy(allocProgrammes, allocSort, (prog, column) => {
                    switch (column) {
                      case 'cedent':
                        return prog.cedentName;
                      case 'layer':
                        return prog.programmeName;
                      case 'dir':
                        return prog.directionKind;
                      case 'limit':
                        return prog.limit;
                      case 'prem':
                        return prog.premium;
                      case 'el':
                        return prog.el;
                      case 'rip':
                        return prog.expectedRip;
                      case 'tvar':
                        return prog.standaloneTvar;
                      case 'euler':
                        return prog.eulerCotvar;
                      case 'div':
                        return prog.diversificationCreditPct;
                      case 'mroc':
                        return prog.marginalRocPct;
                      default:
                        return null;
                    }
                  }).map((prog) => {
                    const isOpen = Boolean(expandedAllocProgs[prog.programmeId]);
                    return (
                      <Fragment key={prog.programmeId}>
                        <tr
                          data-testid={`euler-prog-row-${prog.programmeId}`}
                          style={{ cursor: 'pointer', background: isOpen ? 'var(--surface-2)' : undefined }}
                          onClick={() =>
                            setExpandedAllocProgs((prev) => ({
                              ...prev,
                              [prog.programmeId]: !prev[prog.programmeId],
                            }))
                          }
                        >
                          <td style={{ fontWeight: 500 }}>
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                              <button
                                type="button"
                                aria-expanded={isOpen}
                                aria-label={`${isOpen ? 'Collapse' : 'Expand'} layers for ${prog.cedentName} ${prog.programmeId}`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setExpandedAllocProgs((prev) => ({
                                    ...prev,
                                    [prog.programmeId]: !prev[prog.programmeId],
                                  }));
                                }}
                                style={{
                                  all: 'unset',
                                  cursor: 'pointer',
                                  width: 14,
                                  textAlign: 'center',
                                  color: 'var(--text-muted)',
                                  fontSize: 11,
                                  flexShrink: 0,
                                }}
                              >
                                {isOpen ? '▾' : '▸'}
                              </button>
                              <span>{prog.cedentName}</span>
                            </span>
                          </td>
                          <td>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                              <span style={{ fontWeight: 500 }}>{prog.programmeName}</span>
                              {prog.programmeName !== prog.programmeId && (
                                <span className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                                  {prog.programmeId}
                                </span>
                              )}
                              <span className="badge" style={{ fontSize: 10, padding: '0 5px' }}>
                                {prog.layers.length} {prog.layers.length === 1 ? 'layer' : 'layers'}
                              </span>
                            </div>
                          </td>
                          <td>
                            <span className={`badge ${prog.isHedge ? 'badge-hedge' : 'badge-long'}`}>
                              {prog.directionKind}
                            </span>
                          </td>
                          <td className="num">{fmtMoneyM(prog.limit, 1)}</td>
                          <td className="num">{fmtMoneyM(prog.premium, 2)}</td>
                          <td className="num" title={prog.noLossData ? 'No loss file. Expected loss is unknown, not zero.' : undefined}>
                            {prog.el == null ? 'unknown' : fmtMoneyM(prog.el, 2)}
                          </td>
                          <td className="num">{fmtMoneyM(prog.expectedRip, 2)}</td>
                          <td className="num">{fmtMoneyM(prog.standaloneTvar, 2)}</td>
                          <td
                            className={`num ${prog.isHedge && prog.eulerCotvar < 0 ? 'delta-pos' : ''}`}
                            style={{ fontWeight: 600 }}
                          >
                            {fmtMoneyM(prog.eulerCotvar, 2)}
                          </td>
                          <td className="num">{fmtPct(prog.diversificationCreditPct, 1)}</td>
                          <td
                            className="num"
                            style={{ color: 'var(--accent)', fontWeight: 600 }}
                            title={prog.marginalRocNote === 'n/m' ? 'Marginal return is not meaningful at this Co-TVaR.' : undefined}
                          >
                            {prog.marginalRocPct == null ? 'n/m' : fmtPct(prog.marginalRocPct, 1)}
                          </td>
                        </tr>
                        {isOpen &&
                          prog.layers.map((layer) => {
                            const row = layer.row;
                            return (
                              <tr
                                key={`${row.programmeId}-${row.layerId}`}
                                data-testid={`euler-layer-row-${row.programmeId}-${row.layerId}`}
                                style={{ background: 'var(--surface-2)', fontSize: 12 }}
                              >
                                <td style={{ paddingLeft: 28, color: 'var(--text-muted)' }}>↳ Layer</td>
                                <td>{row.layerName}</td>
                                <td>
                                  <span className={`badge ${row.isHedge ? 'badge-hedge' : 'badge-long'}`}>
                                    {row.isHedge ? 'Hedge' : 'Long'}
                                  </span>
                                </td>
                                <td className="num">{fmtMoneyM(row.limit, 1)}</td>
                                <td className="num">{fmtMoneyM(row.premium, 2)}</td>
                                <td className="num" title={row.noLossData ? 'No loss file. Expected loss is unknown, not zero.' : undefined}>
                                  {row.el == null ? 'unknown' : fmtMoneyM(row.el, 2)}
                                </td>
                                <td className="num">{fmtMoneyM(row.expectedRip, 2)}</td>
                                <td className="num">{fmtMoneyM(layer.standaloneTvar, 2)}</td>
                                <td
                                  className={`num ${row.isHedge && layer.eulerCotvar < 0 ? 'delta-pos' : ''}`}
                                  style={{ fontWeight: 600 }}
                                >
                                  {fmtMoneyM(layer.eulerCotvar, 2)}
                                </td>
                                <td className="num">{fmtPct(layer.diversificationCreditPct, 1)}</td>
                                <td
                                  className="num"
                                  style={{ color: 'var(--accent)', fontWeight: 600 }}
                                  title={layer.marginalRocNote === 'n/m' ? 'Marginal return is not meaningful at this Co-TVaR.' : undefined}
                                >
                                  {layer.marginalRocPct == null ? 'n/m' : fmtPct(layer.marginalRocPct, 1)}
                                </td>
                              </tr>
                            );
                          })}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
      </>
    </>
  );
}

export function PortfolioReturns({
  portfolioView,
  onChangeView,
  totalCapital,
  onChangeCapital,
  subTab,
  onChangeSubTab,
  refreshKey,
  initialComparePlanId,
  initialComparePresetId = null,
}: {
  portfolioView: ViewOfRisk;
  onChangeView: (v: ViewOfRisk) => void;
  totalCapital: number;
  onChangeCapital: (cap: number) => void;
  subTab?: PortfolioSubTab;
  onChangeSubTab?: (next: PortfolioSubTab) => void;
  refreshKey?: number | string;
  initialComparePlanId?: string | null;
  initialComparePresetId?: string | null;
}) {
  const live = (subTab ?? 'live') === 'live';
  const compQ = useQuery({
    queryKey: ['portfolio', portfolioView, totalCapital, refreshKey],
    queryFn: () => api.getPortfolioComparison(portfolioView, totalCapital),
    enabled: live,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const showFigures = live && !!compQ.data && !compQ.isFetching && !compQ.isError;
  return (
    <PortfolioReturnsView
      data={showFigures ? compQ.data : null}
      liveError={live && compQ.isError ? String((compQ.error as Error).message) : null}
      portfolioView={portfolioView}
      onChangeView={onChangeView}
      totalCapital={totalCapital}
      onChangeCapital={onChangeCapital}
      subTab={subTab}
      onChangeSubTab={onChangeSubTab}
      refreshKey={refreshKey}
      initialComparePlanId={initialComparePlanId}
      initialComparePresetId={initialComparePresetId}
    />
  );
}
