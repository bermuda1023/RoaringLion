import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { businessPlanningApi } from '../api/businessPlanning';
import { type CompareCurveMode, PortfolioCompareEpChart } from '../components/PortfolioEpChart';
import { ProfitBuildUp } from '../components/ProfitBuildUp';
import { SortableTh } from '../components/SortableTh';
import type {
  BusinessPlanEvaluateResponse,
  BusinessPlanSpec,
  DealPlanOverride,
  HypotheticalLayerSpec,
  HypotheticalPlanDeal,
  LayerPlanOverride,
  MarketCohortRule,
  PlanDisposition,
  ProjectedDealRow,
} from '../types/businessPlanning';
import type { EpSplitDeltaRow, ViewOfRisk } from '../types/contracts';
import { fmtPct, fmtPts, fmtRatioPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

const REGION_CHOICES = ['ALL', 'US', 'US-FL', 'US-TX', 'US-CA', 'US-SE', 'US-NE', 'US-MW', 'EU-DE', 'JP'];
const PERIL_CHOICES = ['ALL', 'WS', 'EQ', 'CS', 'WF', 'WT', 'FL'];
const REGION_PERIL_CHOICES = [
  'US-FL-WS',
  'US-TX-WS',
  'US-SE-WS',
  'US-NE-WS',
  'US-NE-WT',
  'US-CA-EQ',
  'US-CA-WF',
  'US-MW-CS',
  'EU-DE-WS',
  'JP-EQ',
  'JP-WS',
];

function defaultSpec(totalCapital: number, view: ViewOfRisk): BusinessPlanSpec {
  return {
    snapshotDate: '2027-01-15',
    targetDate: '2028-01-15',
    view,
    baselineCapitalM: totalCapital,
    targetCapitalM: totalCapital,
    includeHedges: true,
    includePipeline: false,
    applyRulesToCarryover: false,
    cohortRules: [],
    dealOverrides: [],
    hypotheticalDeals: [],
  };
}

function makeRuleId(): string {
  return `rule-${Math.random().toString(36).slice(2, 8)}`;
}

function makeDealId(): string {
  return `plan-deal-${Math.random().toString(36).slice(2, 8)}`;
}

function shiftIsoDateMonths(iso: string, months: number): string {
  const parts = iso.split('-').map(Number);
  if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) return iso;
  const d = new Date(Date.UTC(parts[0], parts[1] - 1 + months, parts[2]));
  return d.toISOString().slice(0, 10);
}

const DISPOSITION_LABEL: Record<PlanDisposition, string> = {
  CARRYOVER: 'Carryover',
  RENEWED: 'Auto-Renewed',
  NON_RENEWED: 'Non-Renewed',
  PIPELINE: 'Pipeline',
  NEW_DEAL: 'New Planned',
};

export function BusinessPlanning({
  totalCapital = 450,
  portfolioView = 'ADJUSTED',
  activePlanId = null,
  onChangeActivePlanId,
  onOpenInOptimizer,
  onOpenInCompare,
}: {
  totalCapital?: number;
  portfolioView?: ViewOfRisk;
  activePlanId?: string | null;
  onChangeActivePlanId?: (planId: string | null) => void;
  onOpenInOptimizer?: (planId: string) => void;
  onOpenInCompare?: (planId: string) => void;
}) {
  const qc = useQueryClient();
  const [selectedPlanId, setSelectedPlanIdState] = useState<string | null>(activePlanId);
  const [planName, setPlanName] = useState('2028 1/1 Pro-Forma Business Plan');
  const [planDesc, setPlanDesc] = useState('');
  const [spec, setSpec] = useState<BusinessPlanSpec>(() => defaultSpec(totalCapital, portfolioView));
  const [dirty, setDirty] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [sectionTab, setSectionTab] = useState<'deals' | 'rules' | 'analytics'>('deals');
  const [dealSearch, setDealSearch] = useState('');
  const [dispositionFilter, setDispositionFilter] = useState<PlanDisposition | 'ALL'>('ALL');
  const [expandedDeals, setExpandedDeals] = useState<Record<string, boolean>>({});
  const [dealSort, setDealSort] = useState<TableSort | null>(null);
  const [layerSort, setLayerSort] = useState<TableSort | null>(null);
  const [cohortSort, setCohortSort] = useState<TableSort | null>(null);
  const [splitSort, setSplitSort] = useState<TableSort | null>(null);
  const [curveMode, setCurveMode] = useState<CompareCurveMode>('oep_aep');
  const [splitDim, setSplitDim] = useState<'REGION' | 'PERIL' | 'REGION_PERIL'>('REGION_PERIL');

  // New hypothetical deal composer state
  const [showAddDeal, setShowAddDeal] = useState(false);
  const [hypCedent, setHypCedent] = useState('');
  const [hypProgName, setHypProgName] = useState('');
  const [hypDir, setHypDir] = useState<'ASSUMED' | 'EXTERNAL_RETRO'>('ASSUMED');
  const [hypStruct, setHypStruct] = useState<'OCC_XL' | 'AGG_XL' | 'ILW'>('OCC_XL');
  const [hypPeriod, setHypPeriod] = useState('J28');
  const [hypRp, setHypRp] = useState('US-FL-WS');
  const [hypLinePct, setHypLinePct] = useState(10);
  const [hypLayers, setHypLayers] = useState<HypotheticalLayerSpec[]>([
    { layerCode: 'L1', name: '1st Cat XL', layerType: 'OCC_XL', attachment: 50, limit: 25, rolPct: 18, reinstatements: 1 },
  ]);

  const setSelectedPlanId = (next: string | null) => {
    setSelectedPlanIdState(next);
    onChangeActivePlanId?.(next);
  };

  useEffect(() => {
    if (activePlanId !== undefined && activePlanId !== selectedPlanId) {
      setSelectedPlanIdState(activePlanId);
    }
  }, [activePlanId]);

  const plansQ = useQuery({
    queryKey: ['businessPlans'],
    queryFn: businessPlanningApi.listPlans,
  });

  const planDetailQ = useQuery({
    queryKey: ['businessPlan', selectedPlanId],
    queryFn: () => businessPlanningApi.getPlan(selectedPlanId!),
    enabled: Boolean(selectedPlanId),
  });

  const evalMut = useMutation({
    mutationFn: (nextSpec: BusinessPlanSpec) => businessPlanningApi.evaluatePlan(nextSpec),
  });

  const loadedPlanRef = useRef<string | null>(null);
  useEffect(() => {
    if (planDetailQ.data && planDetailQ.data.planId === selectedPlanId && loadedPlanRef.current !== selectedPlanId) {
      loadedPlanRef.current = selectedPlanId;
      setPlanName(planDetailQ.data.name);
      setPlanDesc(planDetailQ.data.description);
      setSpec(planDetailQ.data.spec);
      setDirty(false);
      evalMut.mutate(planDetailQ.data.spec);
    }
  }, [planDetailQ.data, selectedPlanId]);

  const initialEvaluatedRef = useRef(false);
  useEffect(() => {
    if (!initialEvaluatedRef.current && !selectedPlanId) {
      initialEvaluatedRef.current = true;
      evalMut.mutate(spec);
    }
  }, [selectedPlanId]);

  const updateSpec = (updater: (prev: BusinessPlanSpec) => BusinessPlanSpec, autoEval = false) => {
    setSpec((prev) => {
      const next = updater(prev);
      setDirty(true);
      if (autoEval) {
        evalMut.mutate(next);
      }
      return next;
    });
  };

  const saveMut = useMutation({
    mutationFn: async (asNew: boolean) => {
      const payload = { name: planName.trim() || 'Untitled Business Plan', description: planDesc.trim(), spec };
      if (!asNew && selectedPlanId) {
        return businessPlanningApi.updatePlan(selectedPlanId, payload);
      }
      return businessPlanningApi.createPlan(payload);
    },
    onSuccess: (saved) => {
      loadedPlanRef.current = saved.planId;
      setSelectedPlanId(saved.planId);
      setStatusMsg(`Saved Business Plan "${saved.name}" (${saved.planId}).`);
      qc.invalidateQueries({ queryKey: ['businessPlans'] });
      qc.invalidateQueries({ queryKey: ['businessPlan', saved.planId] });
      qc.invalidateQueries({ queryKey: ['portfolio', 'compare-options'] });
      // A hedge can be priced on a planned book.
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      evalMut.mutate(saved.spec);
    },
  });

  const deleteMut = useMutation({
    mutationFn: (id: string) => businessPlanningApi.deletePlan(id),
    onSuccess: (_, deletedId) => {
      if (selectedPlanId === deletedId) {
        loadedPlanRef.current = null;
        setSelectedPlanId(null);
      }
      setStatusMsg('Deleted saved Business Plan.');
      qc.invalidateQueries({ queryKey: ['businessPlans'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      qc.invalidateQueries({ queryKey: ['portfolio', 'compare-options'] });
    },
  });

  // Override helpers
  const overrideMap = useMemo(() => {
    const map = new Map<string, DealPlanOverride>();
    for (const ov of spec.dealOverrides) map.set(ov.programmeId, ov);
    return map;
  }, [spec.dealOverrides]);

  const upsertDealOverride = (
    programmeId: string,
    patcher: (current: DealPlanOverride) => DealPlanOverride,
    autoEval = false,
  ) => {
    updateSpec((prev) => {
      const existing = prev.dealOverrides.find((d) => d.programmeId === programmeId) ?? {
        programmeId,
        nonRenew: false,
        layerOverrides: [],
      };
      const updated = patcher(existing);
      const others = prev.dealOverrides.filter((d) => d.programmeId !== programmeId);
      const hasAnySetting =
        updated.nonRenew ||
        updated.rateChangePct != null ||
        updated.exposureGrowthPct != null ||
        updated.lineScaleFactor != null ||
        updated.targetSignedLine != null ||
        updated.layerOverrides.length > 0;
      return {
        ...prev,
        dealOverrides: hasAnySetting ? [...others, updated] : others,
      };
    }, autoEval);
  };

  const upsertLayerOverride = (
    programmeId: string,
    nodeId: string,
    patcher: (current: LayerPlanOverride) => LayerPlanOverride,
    autoEval = false,
  ) => {
    upsertDealOverride(
      programmeId,
      (dealOv) => {
        const existingLayer = dealOv.layerOverrides.find((l) => l.nodeId === nodeId) ?? {
          nodeId,
          excluded: false,
        };
        const nextLayer = patcher(existingLayer);
        const otherLayers = dealOv.layerOverrides.filter((l) => l.nodeId !== nodeId);
        const hasLayerSetting =
          nextLayer.excluded ||
          nextLayer.attachment != null ||
          nextLayer.limit != null ||
          nextLayer.rolPct != null ||
          nextLayer.placedShare != null;
        return {
          ...dealOv,
          layerOverrides: hasLayerSetting ? [...otherLayers, nextLayer] : otherLayers,
        };
      },
      autoEval,
    );
  };

  const addCohortRule = (preset?: Partial<MarketCohortRule>) => {
    const rule: MarketCohortRule = {
      ruleId: makeRuleId(),
      label: preset?.label ?? 'Market Rule',
      renewalPeriod: preset?.renewalPeriod ?? 'ALL',
      region: preset?.region ?? 'ALL',
      peril: preset?.peril ?? 'ALL',
      direction: preset?.direction ?? 'ASSUMED',
      rateChangePct: preset?.rateChangePct ?? 10,
      exposureGrowthPct: preset?.exposureGrowthPct ?? 0,
      lineScaleFactor: preset?.lineScaleFactor ?? 1.0,
      attachmentShiftPct: preset?.attachmentShiftPct ?? 0,
    };
    updateSpec((prev) => ({ ...prev, cohortRules: [...prev.cohortRules, rule] }), true);
  };

  const updateCohortRule = (ruleId: string, patch: Partial<MarketCohortRule>) => {
    updateSpec((prev) => ({
      ...prev,
      cohortRules: prev.cohortRules.map((r) => (r.ruleId === ruleId ? { ...r, ...patch } : r)),
    }));
  };

  const removeCohortRule = (ruleId: string) => {
    updateSpec(
      (prev) => ({ ...prev, cohortRules: prev.cohortRules.filter((r) => r.ruleId !== ruleId) }),
      true,
    );
  };

  const handleAddHypotheticalDeal = () => {
    if (!hypCedent.trim() || !hypProgName.trim()) return;
    const newDeal: HypotheticalPlanDeal = {
      dealId: makeDealId(),
      cedentName: hypCedent.trim(),
      programmeName: hypProgName.trim(),
      direction: hypDir,
      structure: hypStruct,
      renewalPeriod: hypPeriod.trim() || 'J28',
      office: 'BDA',
      regionPerils: [hypRp],
      signedLine: Math.min(1, Math.max(0, hypLinePct / 100)),
      layers: hypLayers.map((l, idx) => ({
        ...l,
        layerCode: l.layerCode.trim() || `L${idx + 1}`,
        layerType: hypStruct === 'ILW' ? 'ILW_OPTION' : hypStruct === 'AGG_XL' ? 'AGG_XL' : l.layerType,
      })),
    };
    updateSpec((prev) => ({ ...prev, hypotheticalDeals: [...prev.hypotheticalDeals, newDeal] }), true);
    setHypCedent('');
    setHypProgName('');
    setShowAddDeal(false);
  };

  const removeHypotheticalDeal = (dealId: string) => {
    updateSpec(
      (prev) => ({ ...prev, hypotheticalDeals: prev.hypotheticalDeals.filter((d) => d.dealId !== dealId) }),
      true,
    );
  };

  const evalData: BusinessPlanEvaluateResponse | undefined = evalMut.data;
  const comp = evalData?.comparison;
  const { fmtMoneyM, unitM } = moneyIn(comp?.currency);
  // Plan capital is typed in dollars, whatever currency the book is in.
  const capitalUnit = moneyIn('USD').unitM;
  const proforma = comp?.portfolioA;
  const baseline = comp?.portfolioB;
  const delta = comp?.delta;
  const counts = evalData?.counts;

  const filteredDeals = useMemo(() => {
    const list = evalData?.deals ?? [];
    const term = dealSearch.trim().toLowerCase();
    const matched = list.filter((d) => {
      if (dispositionFilter !== 'ALL' && d.disposition !== dispositionFilter) return false;
      if (!term) return true;
      return (
        d.cedentName.toLowerCase().includes(term) ||
        d.programmeName.toLowerCase().includes(term) ||
        d.programmeId.toLowerCase().includes(term) ||
        d.renewalPeriod.toLowerCase().includes(term) ||
        d.regionPerils.some((rp) => rp.toLowerCase().includes(term))
      );
    });
    return sortBy(matched, dealSort, (d, col) => {
      switch (col) {
        case 'cedent':
          return d.cedentName;
        case 'programme':
          return d.programmeName;
        case 'disp':
          return d.disposition;
        case 'period':
          return d.projectedRenewalPeriod;
        case 'rate':
          return d.effectiveRateChangePct;
        case 'nonRenew':
          return overrideMap.get(d.programmeId)?.nonRenew ? 1 : 0;
        case 'exp':
          return d.effectiveExposureGrowthPct;
        case 'line':
          return d.projectedSignedLine;
        case 'limit':
          return d.projectedOurLimitM;
        case 'prem':
          return d.projectedOurPremiumM;
        case 'rol':
          return d.projectedRolPct;
        default:
          return null;
      }
    });
  }, [evalData?.deals, dealSearch, dispositionFilter, dealSort, overrideMap]);

  const splitRows: EpSplitDeltaRow[] = useMemo(() => {
    if (!comp) return [];
    const raw =
      splitDim === 'REGION'
        ? comp.regionDeltas
        : splitDim === 'PERIL'
          ? comp.perilDeltas
          : comp.regionPerilDeltas;
    return sortBy(raw, splitSort, (r, col) => {
      switch (col) {
        case 'label':
          return r.label;
        case 'elB':
          return r.aalB;
        case 'elA':
          return r.aalA;
        case 'dEl':
          return r.deltaAal;
        case 'aep250B':
          return r.aep250B;
        case 'aep250A':
          return r.aep250A;
        case 'dAep250':
          return r.deltaAep250;
        default:
          return null;
      }
    });
  }, [comp, splitDim, splitSort]);

  return (
    <>
      {/* Saved Plans & Action Header */}
      <div className="card" data-testid="business-planning-header">
        <div className="card-title">
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <span>Saved Business Plans</span>
            <select
              aria-label="Load saved business plan"
              value={selectedPlanId ?? ''}
              onChange={(e) => {
                const nextId = e.target.value || null;
                loadedPlanRef.current = null;
                setSelectedPlanId(nextId);
                setStatusMsg(null);
                if (!nextId) {
                  const fresh = defaultSpec(totalCapital, portfolioView);
                  setPlanName('2028 1/1 Pro-Forma Business Plan');
                  setPlanDesc('');
                  setSpec(fresh);
                  evalMut.mutate(fresh);
                }
              }}
              style={{ minWidth: 220 }}
            >
              <option value="">+ New / Draft Business Plan</option>
              {(plansQ.data ?? []).map((p) => (
                <option key={p.planId} value={p.planId}>
                  {p.name} ({p.snapshotDate} → {p.targetDate})
                </option>
              ))}
            </select>
            <input
              aria-label="Business plan name"
              placeholder="Plan name (e.g. 2028 1/1 Hard Market Plan)"
              value={planName}
              onChange={(e) => setPlanName(e.target.value)}
              style={{ width: 260 }}
            />
            <input
              aria-label="Business plan description"
              placeholder="Optional plan notes…"
              value={planDesc}
              onChange={(e) => setPlanDesc(e.target.value)}
              style={{ width: 220 }}
            />
          </div>

          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn"
              onClick={() => saveMut.mutate(false)}
              disabled={saveMut.isPending}
            >
              {saveMut.isPending ? 'Saving…' : selectedPlanId ? 'Update Plan' : 'Save Plan'}
            </button>
            {selectedPlanId && (
              <>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => saveMut.mutate(true)}
                  disabled={saveMut.isPending}
                >
                  Save Copy
                </button>
                {onOpenInOptimizer && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => onOpenInOptimizer(selectedPlanId)}
                  >
                    Optimize Plan →
                  </button>
                )}
                {onOpenInCompare && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => onOpenInCompare(selectedPlanId)}
                  >
                    Compare →
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-ghost"
                  style={{ color: 'var(--negative)' }}
                  onClick={() => deleteMut.mutate(selectedPlanId)}
                  disabled={deleteMut.isPending}
                >
                  Delete
                </button>
              </>
            )}
          </div>
        </div>
        {statusMsg && <div className="success-banner" style={{ marginTop: 6 }}>{statusMsg}</div>}
        {(evalMut.isError || saveMut.isError) && (
          <div className="error-banner" style={{ marginTop: 6 }}>
            {String(((evalMut.error ?? saveMut.error) as Error)?.message ?? 'Error evaluating plan')}
          </div>
        )}
      </div>

      {/* Snapshot & Target Pro-Forma Date Bar */}
      <div className="card">
        <div className="card-title">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>Snapshot &amp; Pro-Forma Horizon</span>
            {dirty && (
              <span className="badge" style={{ color: 'var(--warning)', borderColor: 'var(--warning)' }}>
                Assumptions modified — click Re-Evaluate Pro-Forma
              </span>
            )}
          </div>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-ghost"
              style={{ height: 26, fontSize: 11 }}
              onClick={() =>
                updateSpec((s) => ({ ...s, targetDate: shiftIsoDateMonths(s.snapshotDate, 6) }), true)
              }
            >
              +6m Mid-Year
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              style={{ height: 26, fontSize: 11 }}
              onClick={() =>
                updateSpec((s) => ({ ...s, targetDate: shiftIsoDateMonths(s.snapshotDate, 12) }), true)
              }
            >
              +1y Renewal
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => evalMut.mutate(spec)}
              disabled={evalMut.isPending}
              data-testid="evaluate-business-plan-btn"
            >
              {evalMut.isPending ? 'Evaluating Rust Kernel…' : 'Re-Evaluate Pro-Forma'}
            </button>
          </div>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(155px, 1fr))',
            gap: 10,
            alignItems: 'end',
          }}
        >
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Snapshot As-Of Date
            <input
              type="date"
              aria-label="Snapshot As-Of Date"
              value={spec.snapshotDate}
              onChange={(e) => updateSpec((s) => ({ ...s, snapshotDate: e.target.value }))}
              style={{ width: '100%', marginTop: 4 }}
            />
          </label>
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Target Pro-Forma Date
            <input
              type="date"
              aria-label="Target Pro-Forma Date"
              value={spec.targetDate}
              onChange={(e) => updateSpec((s) => ({ ...s, targetDate: e.target.value }))}
              style={{ width: '100%', marginTop: 4 }}
            />
          </label>
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            View of Risk
            <select
              aria-label="Plan View of Risk"
              value={spec.view}
              onChange={(e) => updateSpec((s) => ({ ...s, view: e.target.value as ViewOfRisk }), true)}
              style={{ width: '100%', marginTop: 4 }}
            >
              <option value="ADJUSTED">ADJUSTED (House Uplifts)</option>
              <option value="UNADJUSTED">UNADJUSTED (Raw Model)</option>
            </select>
          </label>
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Snapshot Capital ({capitalUnit})
            <input
              type="number"
              min={1}
              aria-label={`Snapshot Capital (${capitalUnit})`}
              value={spec.baselineCapitalM}
              onChange={(e) =>
                updateSpec((s) => ({ ...s, baselineCapitalM: Math.max(1, Number(e.target.value) || 1) }))
              }
              style={{ width: '100%', marginTop: 4 }}
            />
          </label>
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Target Pro-Forma Capital ({capitalUnit})
            <input
              type="number"
              min={1}
              aria-label={`Target Pro-Forma Capital (${capitalUnit})`}
              value={spec.targetCapitalM}
              onChange={(e) =>
                updateSpec((s) => ({ ...s, targetCapitalM: Math.max(1, Number(e.target.value) || 1) }))
              }
              style={{ width: '100%', marginTop: 4 }}
            />
          </label>
        </div>

        <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', marginTop: 10, fontSize: 12 }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={spec.includeHedges}
              onChange={(e) => updateSpec((s) => ({ ...s, includeHedges: e.target.checked }), true)}
            />
            Include Retro &amp; ILW Hedges
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={spec.includePipeline}
              onChange={(e) => updateSpec((s) => ({ ...s, includePipeline: e.target.checked }), true)}
            />
            Include Active Pipeline (Quoted / Firm Order / Authorized / Planned)
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={spec.applyRulesToCarryover}
              onChange={(e) => updateSpec((s) => ({ ...s, applyRulesToCarryover: e.target.checked }), true)}
            />
            Apply Market Rules to Unexpired Carryover Deals
          </label>
        </div>
      </div>

      {/* Pro-Forma Waterfall & KPI Comparison */}
      {counts && proforma && baseline && delta && (
        <div className="card" data-testid="proforma-kpi-summary">
          <div className="card-title">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span>
                Pro-Forma Book Summary ({spec.snapshotDate} → {spec.targetDate})
              </span>
              <span className="badge">Snapshot: {counts.snapshotDeals}</span>
              <span className="badge">Carryover: {counts.carryoverDeals}</span>
              <span className="badge" style={{ color: 'var(--teal)' }}>
                Auto-Renewed: {counts.renewedDeals}
              </span>
              {counts.nonRenewedDeals > 0 && (
                <span className="badge" style={{ color: 'var(--negative)' }}>
                  Non-Renewed: −{counts.nonRenewedDeals}
                </span>
              )}
              {counts.pipelineDeals > 0 && <span className="badge">Pipeline: +{counts.pipelineDeals}</span>}
              {counts.hypotheticalDeals > 0 && (
                <span className="badge" style={{ color: 'var(--accent)' }}>
                  New Planned: +{counts.hypotheticalDeals}
                </span>
              )}
              <span className="badge" style={{ fontWeight: 700, color: 'var(--text-strong)' }}>
                = Pro-Forma: {counts.proformaDeals} deals
              </span>
            </div>
          </div>

          <div className="grid-kpi">
            <div className="kpi">
              <div className="kpi-label">Deployed Collateral</div>
              <div className="kpi-val">{fmtMoneyM(proforma.deployedCollateral, 1, { currency: proforma.currency })}</div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Was {fmtMoneyM(baseline.deployedCollateral, 1, { currency: proforma.currency })} (
                {fmtMoneyM(proforma.deployedCollateral - baseline.deployedCollateral, 1, { signed: true, currency: proforma.currency })})
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Net Written Premium</div>
              <div className="kpi-val">{fmtMoneyM(proforma.netPremium ?? proforma.grossPremium, 2, { currency: proforma.currency })}</div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Was {fmtMoneyM(baseline.netPremium ?? baseline.grossPremium, 2, { currency: proforma.currency })} (
                {fmtMoneyM(delta.deltaNetPremiumM, 2, { signed: true, currency: proforma.currency })})
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Expected Loss</div>
              <div className="kpi-val">
                {proforma.lossDataIncomplete ? 'unknown' : fmtMoneyM(proforma.expectedLoss, 2, { currency: proforma.currency })}
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                {proforma.lossDataIncomplete
                  ? 'A deal in this view has no loss file. Expected loss is unknown, not zero.'
                  : `Was ${fmtMoneyM(baseline.expectedLoss, 2, { currency: proforma.currency })} (${fmtMoneyM(delta.deltaExpectedLossM, 2, { signed: true, currency: proforma.currency })})`}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Expected Profit</div>
              <div
                className="kpi-val"
                style={{ color: delta.deltaExpectedProfitM >= 0 ? 'var(--positive)' : 'var(--text-strong)' }}
              >
                {fmtMoneyM(proforma.expectedProfit, 2, { currency: proforma.currency })}
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Was {fmtMoneyM(baseline.expectedProfit, 2, { currency: proforma.currency })} (
                {fmtMoneyM(delta.deltaExpectedProfitM, 2, { signed: true, currency: proforma.currency })})
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Mean ROC / No-Event ROC</div>
              <div className="kpi-val">
                {fmtPct(proforma.meanRocPct, 2)} / {fmtPct(proforma.noEventRocPct, 1)}
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Δ Mean ROC {fmtPts(delta.deltaMeanRocPct, 2)} · Was {fmtPct(baseline.meanRocPct, 2)}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">1-in-250 TVaR (Tail)</div>
              <div className="kpi-val">{fmtMoneyM(proforma.portfolioTvar250, 1, { currency: proforma.currency })}</div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Was {fmtMoneyM(baseline.portfolioTvar250, 1, { currency: proforma.currency })} ({fmtMoneyM(delta.deltaTvar250M, 1, { signed: true, currency: proforma.currency })})
              </div>
            </div>
          </div>
          <ProfitBuildUp build={proforma.profitBuildUp} currency={comp?.currency} />
        </div>
      )}

      {/* Main Planning Workspace Tabs */}
      <div className="card">
        <div className="card-title">
          <div className="tab-rail" role="tablist" aria-label="Business planning sections">
            <button
              type="button"
              className={`tab ${sectionTab === 'deals' ? 'active' : ''}`}
              onClick={() => setSectionTab('deals')}
            >
              1. Pro-Forma Book, Overrides &amp; Layers ({evalData?.deals.length ?? 0})
            </button>
            <button
              type="button"
              className={`tab ${sectionTab === 'rules' ? 'active' : ''}`}
              onClick={() => setSectionTab('rules')}
            >
              2. Bulk Market &amp; Cohort Rules ({spec.cohortRules.length})
            </button>
            <button
              type="button"
              className={`tab ${sectionTab === 'analytics' ? 'active' : ''}`}
              onClick={() => setSectionTab('analytics')}
            >
              3. Overlaid EP Curves &amp; Peril Splits
            </button>
          </div>

          {sectionTab === 'deals' && (
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn"
                onClick={() => setShowAddDeal((v) => !v)}
              >
                {showAddDeal ? 'Close New Deal Form' : '+ Add Hypothetical Deal'}
              </button>
            </div>
          )}
        </div>

        {/* ── TAB 2: BULK MARKET & COHORT RULES ── */}
        {sectionTab === 'rules' && (
          <div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
              <button type="button" className="btn" onClick={() => addCohortRule()}>
                + Add Market Rule
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() =>
                  addCohortRule({
                    label: 'US Wind +12% Rate / +5% TIV',
                    region: 'US',
                    peril: 'WS',
                    rateChangePct: 12,
                    exposureGrowthPct: 5,
                    lineScaleFactor: 1.1,
                  })
                }
              >
                + Preset: US Wind Hardening (+12% Rate, 1.1× Line)
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() =>
                  addCohortRule({
                    label: 'Quake +8% Rate / +10% Attach',
                    peril: 'EQ',
                    rateChangePct: 8,
                    attachmentShiftPct: 10,
                    lineScaleFactor: 1.0,
                  })
                }
              >
                + Preset: Quake Attachment Push (+8% Rate, +10% Xs)
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() =>
                  addCohortRule({
                    label: 'Scale Assumed Book 1.15×',
                    direction: 'ASSUMED',
                    rateChangePct: 0,
                    lineScaleFactor: 1.15,
                  })
                }
              >
                + Preset: Scale Assumed Lines 1.15×
              </button>
            </div>

            <p style={{ color: 'var(--text-muted)', fontSize: 12.5, marginTop: 8 }}>
              Forward market assumption for the next year. This is not the rate-change headline on a deal.
            </p>
            {spec.cohortRules.length === 0 ? (
              <p style={{ color: 'var(--text-muted)', fontSize: 12.5 }}>
                No bulk market rules yet. Renewing deals roll forward at flat (0%) rate change and 1.0× line share unless
                a market rule or deal/layer override is added.
              </p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <SortableTh column="label" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))}>Label</SortableTh>
                      <SortableTh column="cohort" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))}>Cohort / Season</SortableTh>
                      <SortableTh column="region" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))}>Region</SortableTh>
                      <SortableTh column="peril" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))}>Peril</SortableTh>
                      <SortableTh column="direction" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))}>Direction</SortableTh>
                      <SortableTh column="rate" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))} className="num" title="Forward market assumption for the next year. Not the deal's rate-change headline.">Forward market Δ (%)</SortableTh>
                      <SortableTh column="exp" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))} className="num">Exposure / TIV Δ (%)</SortableTh>
                      <SortableTh column="line" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))} className="num">Our Line Scale (×)</SortableTh>
                      <SortableTh column="attach" sort={cohortSort} onSort={(column) => setCohortSort((current) => toggleSort(current, column))} className="num">Attach Shift (%)</SortableTh>
                      <SortableTh column="remove" sort={cohortSort} onSort={() => undefined} sortable={false} resizable={false}>{''}</SortableTh>
                    </tr>
                  </thead>
                  <tbody>
                    {sortBy(spec.cohortRules, cohortSort, (r, column) => {
                      if (column === 'label') return r.label;
                      if (column === 'cohort') return r.renewalPeriod;
                      if (column === 'region') return r.region;
                      if (column === 'peril') return r.peril;
                      if (column === 'direction') return r.direction;
                      if (column === 'rate') return r.rateChangePct;
                      if (column === 'exp') return r.exposureGrowthPct;
                      if (column === 'line') return r.lineScaleFactor;
                      if (column === 'attach') return r.attachmentShiftPct;
                      return null;
                    }).map((r) => (
                      <tr key={r.ruleId}>
                        <td>
                          <input
                            value={r.label}
                            onChange={(e) => updateCohortRule(r.ruleId, { label: e.target.value })}
                            style={{ width: 170 }}
                          />
                        </td>
                        <td>
                          <select
                            value={r.renewalPeriod}
                            onChange={(e) => updateCohortRule(r.ruleId, { renewalPeriod: e.target.value })}
                          >
                            <option value="ALL">ALL Renewals</option>
                            <option value="J">Jan (1/1 · J)</option>
                            <option value="A">Apr (4/1 · A)</option>
                            <option value="M">Mid-Year (6/1–7/1 · M)</option>
                          </select>
                        </td>
                        <td>
                          <select
                            value={r.region}
                            onChange={(e) => updateCohortRule(r.ruleId, { region: e.target.value })}
                          >
                            {REGION_CHOICES.map((reg) => (
                              <option key={reg} value={reg}>
                                {reg}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <select
                            value={r.peril}
                            onChange={(e) => updateCohortRule(r.ruleId, { peril: e.target.value })}
                          >
                            {PERIL_CHOICES.map((p) => (
                              <option key={p} value={p}>
                                {p}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <select
                            value={r.direction}
                            onChange={(e) =>
                              updateCohortRule(r.ruleId, {
                                direction: e.target.value as MarketCohortRule['direction'],
                              })
                            }
                          >
                            <option value="ASSUMED">Assumed (Long)</option>
                            <option value="HEDGE">Hedges (Retro)</option>
                            <option value="ALL">All</option>
                          </select>
                        </td>
                        <td className="num">
                          <input
                            type="number"
                            step={0.5}
                            className="cell-input"
                            value={r.rateChangePct}
                            onChange={(e) =>
                              updateCohortRule(r.ruleId, { rateChangePct: Number(e.target.value) || 0 })
                            }
                            style={{ width: 74 }}
                          />
                        </td>
                        <td className="num">
                          <input
                            type="number"
                            step={0.5}
                            className="cell-input"
                            value={r.exposureGrowthPct}
                            onChange={(e) =>
                              updateCohortRule(r.ruleId, { exposureGrowthPct: Number(e.target.value) || 0 })
                            }
                            style={{ width: 74 }}
                          />
                        </td>
                        <td className="num">
                          <input
                            type="number"
                            step={0.05}
                            min={0}
                            className="cell-input"
                            value={r.lineScaleFactor}
                            onChange={(e) =>
                              updateCohortRule(r.ruleId, {
                                lineScaleFactor: Math.max(0, Number(e.target.value) || 0),
                              })
                            }
                            style={{ width: 74 }}
                          />
                        </td>
                        <td className="num">
                          <input
                            type="number"
                            step={1}
                            className="cell-input"
                            value={r.attachmentShiftPct}
                            onChange={(e) =>
                              updateCohortRule(r.ruleId, { attachmentShiftPct: Number(e.target.value) || 0 })
                            }
                            style={{ width: 74 }}
                          />
                        </td>
                        <td className="num">
                          <button
                            type="button"
                            className="btn btn-ghost"
                            style={{ height: 24, padding: '0 8px', fontSize: 11 }}
                            onClick={() => removeCohortRule(r.ruleId)}
                          >
                            Remove
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {/* ── TAB 1: PRO-FORMA BOOK, DEAL & LAYER OVERRIDES, HYPOTHETICAL DEALS ── */}
        {sectionTab === 'deals' && (
          <div>
            {showAddDeal && (
              <div className="panel" style={{ marginBottom: 12 }}>
                <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 8, color: 'var(--accent)' }}>
                  Add Hypothetical Planned Programme (Evaluated via Rust Simulation Kernel)
                </div>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(145px, 1fr))',
                    gap: 8,
                    marginBottom: 10,
                  }}
                >
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Cedent / Counterparty
                    <input
                      aria-label="Hypothetical cedent"
                      placeholder="e.g. Gulf Coast Mutual"
                      value={hypCedent}
                      onChange={(e) => setHypCedent(e.target.value)}
                      style={{ width: '100%', marginTop: 3 }}
                    />
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Programme Name
                    <input
                      aria-label="Hypothetical programme name"
                      placeholder="e.g. 2028 Wind Cat XL"
                      value={hypProgName}
                      onChange={(e) => setHypProgName(e.target.value)}
                      style={{ width: '100%', marginTop: 3 }}
                    />
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Direction
                    <select
                      value={hypDir}
                      onChange={(e) => setHypDir(e.target.value as 'ASSUMED' | 'EXTERNAL_RETRO')}
                      style={{ width: '100%', marginTop: 3 }}
                    >
                      <option value="ASSUMED">Assumed (Long)</option>
                      <option value="EXTERNAL_RETRO">External Retro (Hedge)</option>
                    </select>
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Structure
                    <select
                      value={hypStruct}
                      onChange={(e) => setHypStruct(e.target.value as 'OCC_XL' | 'AGG_XL' | 'ILW')}
                      style={{ width: '100%', marginTop: 3 }}
                    >
                      <option value="OCC_XL">Occurrence Cat XL</option>
                      <option value="AGG_XL">Aggregate XL</option>
                      <option value="ILW">ILW (Industry Index)</option>
                    </select>
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Zone-Peril
                    <select
                      value={hypRp}
                      onChange={(e) => setHypRp(e.target.value)}
                      style={{ width: '100%', marginTop: 3 }}
                    >
                      {REGION_PERIL_CHOICES.map((rp) => (
                        <option key={rp} value={rp}>
                          {rp}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Renewal Cohort
                    <input
                      value={hypPeriod}
                      onChange={(e) => setHypPeriod(e.target.value)}
                      style={{ width: '100%', marginTop: 3 }}
                    />
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Target Line (%)
                    <input
                      type="number"
                      min={0}
                      max={100}
                      step={0.5}
                      value={hypLinePct}
                      onChange={(e) => setHypLinePct(Number(e.target.value) || 0)}
                      style={{ width: '100%', marginTop: 3 }}
                    />
                  </label>
                </div>

                <div style={{ fontSize: 11.5, fontWeight: 600, marginBottom: 6 }}>Planned Layers</div>
                {hypLayers.map((lyr, idx) => (
                  <div
                    key={idx}
                    style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 6 }}
                  >
                    <input
                      placeholder="Code"
                      value={lyr.layerCode}
                      onChange={(e) =>
                        setHypLayers((ls) =>
                          ls.map((x, i) => (i === idx ? { ...x, layerCode: e.target.value } : x)),
                        )
                      }
                      style={{ width: 64 }}
                    />
                    <input
                      placeholder="Layer name"
                      value={lyr.name}
                      onChange={(e) =>
                        setHypLayers((ls) => ls.map((x, i) => (i === idx ? { ...x, name: e.target.value } : x)))
                      }
                      style={{ width: 150 }}
                    />
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      {hypStruct === 'ILW' ? 'Trigger ($B)' : `Xs (${unitM})`}{' '}
                      <input
                        type="number"
                        value={lyr.attachment}
                        onChange={(e) =>
                          setHypLayers((ls) =>
                            ls.map((x, i) => (i === idx ? { ...x, attachment: Number(e.target.value) || 0 } : x)),
                          )
                        }
                        style={{ width: 80 }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      100% Limit ({unitM}){' '}
                      <input
                        type="number"
                        value={lyr.limit}
                        onChange={(e) =>
                          setHypLayers((ls) =>
                            ls.map((x, i) => (i === idx ? { ...x, limit: Number(e.target.value) || 1 } : x)),
                          )
                        }
                        style={{ width: 80 }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      ROL (%){' '}
                      <input
                        type="number"
                        step={0.5}
                        value={lyr.rolPct}
                        onChange={(e) =>
                          setHypLayers((ls) =>
                            ls.map((x, i) => (i === idx ? { ...x, rolPct: Number(e.target.value) || 0 } : x)),
                          )
                        }
                        style={{ width: 72 }}
                      />
                    </label>
                    {hypLayers.length > 1 && (
                      <button
                        type="button"
                        className="btn btn-ghost"
                        style={{ height: 24, padding: '0 7px', fontSize: 11 }}
                        onClick={() => setHypLayers((ls) => ls.filter((_, i) => i !== idx))}
                      >
                        ✕
                      </button>
                    )}
                  </div>
                ))}
                <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    style={{ height: 26, fontSize: 11 }}
                    onClick={() =>
                      setHypLayers((ls) => [
                        ...ls,
                        {
                          layerCode: `L${ls.length + 1}`,
                          name: `Layer ${ls.length + 1}`,
                          layerType: hypStruct === 'ILW' ? 'ILW_OPTION' : hypStruct === 'AGG_XL' ? 'AGG_XL' : 'OCC_XL',
                          attachment: (ls[ls.length - 1]?.attachment ?? 50) + (ls[ls.length - 1]?.limit ?? 25),
                          limit: 25,
                          rolPct: 12,
                          reinstatements: 1,
                        },
                      ])
                    }
                  >
                    + Add Layer
                  </button>
                  <button type="button" className="btn" onClick={handleAddHypotheticalDeal}>
                    Add Planned Deal to Pro-Forma
                  </button>
                </div>
              </div>
            )}

            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
              <input
                type="search"
                placeholder="Filter deals by cedent, programme, peril, or cohort…"
                value={dealSearch}
                onChange={(e) => setDealSearch(e.target.value)}
                style={{ width: 300 }}
              />
              <select
                aria-label="Filter by disposition"
                value={dispositionFilter}
                onChange={(e) => setDispositionFilter(e.target.value as PlanDisposition | 'ALL')}
              >
                <option value="ALL">All Dispositions ({evalData?.deals.length ?? 0})</option>
                <option value="RENEWED">Auto-Renewed</option>
                <option value="CARRYOVER">Carryover In-Force</option>
                <option value="NON_RENEWED">Non-Renewed</option>
                <option value="PIPELINE">Pipeline</option>
                <option value="NEW_DEAL">New Planned</option>
              </select>
              <span style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                Click any row chevron (▸) to edit individual layer attachments, limits, ROLs, or drop a layer.
              </span>
            </div>

            <div className="table-wrap">
              <table className="dense-table plan-deals-table">
                <colgroup>
                  <col className="plan-col-cedent" />
                  <col className="plan-col-programme" />
                  <col className="plan-col-action" />
                  <col className="plan-col-term" />
                  <col className="plan-col-nonrenew" />
                  <col className="plan-col-rate" />
                  <col className="plan-col-exp" />
                  <col className="plan-col-line" />
                  <col className="plan-col-limit" />
                  <col className="plan-col-prem" />
                  <col className="plan-col-rol" />
                </colgroup>
                <thead>
                  <tr>
                    <SortableTh column="cedent" sort={dealSort} onSort={(c) => setDealSort((s) => toggleSort(s, c))}>
                      Cedent
                    </SortableTh>
                    <SortableTh column="programme" sort={dealSort} onSort={(c) => setDealSort((s) => toggleSort(s, c))}>
                      Programme
                    </SortableTh>
                    <SortableTh column="disp" sort={dealSort} onSort={(c) => setDealSort((s) => toggleSort(s, c))}>
                      Action / Roll
                    </SortableTh>
                    <SortableTh column="period" sort={dealSort} onSort={(c) => setDealSort((s) => toggleSort(s, c))}>
                      Term
                    </SortableTh>
                    <SortableTh column="nonRenew" sort={dealSort} onSort={(c) => setDealSort((s) => toggleSort(s, c))}>
                      Non-Renew
                    </SortableTh>
                    <SortableTh
                      column="rate"
                      sort={dealSort}
                      onSort={(c) => setDealSort((s) => toggleSort(s, c))}
                      className="num"
                    >
                      Rate Δ (%)
                    </SortableTh>
                    <SortableTh
                      column="exp"
                      sort={dealSort}
                      onSort={(c) => setDealSort((s) => toggleSort(s, c))}
                      className="num"
                    >
                      Exp Δ (%)
                    </SortableTh>
                    <SortableTh
                      column="line"
                      sort={dealSort}
                      onSort={(c) => setDealSort((s) => toggleSort(s, c))}
                      className="num"
                    >
                      Line (% / Scale)
                    </SortableTh>
                    <SortableTh
                      column="limit"
                      sort={dealSort}
                      onSort={(c) => setDealSort((s) => toggleSort(s, c))}
                      className="num"
                    >
                      Our Limit
                    </SortableTh>
                    <SortableTh
                      column="prem"
                      sort={dealSort}
                      onSort={(c) => setDealSort((s) => toggleSort(s, c))}
                      className="num"
                    >
                      Our Prem
                    </SortableTh>
                    <SortableTh
                      column="rol"
                      sort={dealSort}
                      onSort={(c) => setDealSort((s) => toggleSort(s, c))}
                      className="num"
                    >
                      ROL
                    </SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {filteredDeals.map((d: ProjectedDealRow) => {
                    const ov = overrideMap.get(d.programmeId);
                    const expanded = Boolean(expandedDeals[d.programmeId]);
                    const isHyp = d.disposition === 'NEW_DEAL';
                    return (
                      <Fragment key={d.programmeId}>
                        <tr
                          style={{
                            opacity: d.disposition === 'NON_RENEWED' ? 0.55 : 1,
                            background: expanded ? 'var(--surface-2)' : undefined,
                          }}
                        >
                          <td
                            style={{ cursor: 'pointer', fontWeight: 600 }}
                            onClick={() =>
                              setExpandedDeals((prev) => ({ ...prev, [d.programmeId]: !prev[d.programmeId] }))
                            }
                          >
                            <span className="row-chevron" aria-hidden="true">
                              {expanded ? '▾' : '▸'}
                            </span>
                            {d.cedentName}
                          </td>
                          <td
                            style={{ cursor: 'pointer' }}
                            onClick={() =>
                              setExpandedDeals((prev) => ({ ...prev, [d.programmeId]: !prev[d.programmeId] }))
                            }
                          >
                            {d.programmeName}{' '}
                            <span style={{ fontSize: 10.5, color: 'var(--text-faint)' }}>
                              ({d.layers.length} lyr · {d.regionPerils.join(', ')})
                            </span>
                          </td>
                          <td>
                            <span
                              className={`badge ${d.isHedge ? 'badge-hedge' : 'badge-long'}`}
                              title={d.matchedRules.length ? `Rules: ${d.matchedRules.join('; ')}` : undefined}
                            >
                              {DISPOSITION_LABEL[d.disposition]}
                              {d.renewalCycles > 0 ? ` (+${d.renewalCycles}y)` : ''}
                            </span>
                          </td>
                          <td className="mono" style={{ fontSize: 11 }}>
                            {d.projectedRenewalPeriod} · {d.projectedInceptionDate}
                          </td>
                          <td>
                            {isHyp ? (
                              <button
                                type="button"
                                className="btn btn-ghost"
                                style={{ height: 22, padding: '0 6px', fontSize: 10.5, color: 'var(--negative)' }}
                                onClick={() => removeHypotheticalDeal(d.programmeId)}
                              >
                                Remove
                              </button>
                            ) : (
                              <input
                                type="checkbox"
                                aria-label={`Non-renew ${d.cedentName}`}
                                checked={Boolean(ov?.nonRenew)}
                                onChange={(e) =>
                                  upsertDealOverride(
                                    d.programmeId,
                                    (cur) => ({ ...cur, nonRenew: e.target.checked }),
                                    true,
                                  )
                                }
                              />
                            )}
                          </td>
                          <td className="num">
                            {isHyp ? (
                              '—'
                            ) : (
                              <input
                                type="number"
                                step={0.5}
                                className="cell-input"
                                aria-label={`Rate change percent for ${d.cedentName}`}
                                placeholder={d.effectiveRateChangePct.toFixed(1)}
                                value={ov?.rateChangePct ?? ''}
                                onChange={(e) => {
                                  const raw = e.target.value.trim();
                                  upsertDealOverride(d.programmeId, (cur) => ({
                                    ...cur,
                                    rateChangePct: raw === '' ? null : Number(raw),
                                  }));
                                }}
                                style={{ width: 64 }}
                              />
                            )}
                          </td>
                          <td className="num">
                            {isHyp ? (
                              '—'
                            ) : (
                              <input
                                type="number"
                                step={0.5}
                                className="cell-input"
                                aria-label={`Exposure growth percent for ${d.cedentName}`}
                                placeholder={d.effectiveExposureGrowthPct.toFixed(1)}
                                value={ov?.exposureGrowthPct ?? ''}
                                onChange={(e) => {
                                  const raw = e.target.value.trim();
                                  upsertDealOverride(d.programmeId, (cur) => ({
                                    ...cur,
                                    exposureGrowthPct: raw === '' ? null : Number(raw),
                                  }));
                                }}
                                style={{ width: 60 }}
                              />
                            )}
                          </td>
                          <td className="num">
                            {isHyp ? (
                              fmtRatioPct(d.projectedSignedLine, 1)
                            ) : (
                              <input
                                type="number"
                                min={0}
                                max={100}
                                step={0.5}
                                className="cell-input"
                                aria-label={`Target signed line percent for ${d.cedentName}`}
                                placeholder={(d.projectedSignedLine * 100).toFixed(1)}
                                value={
                                  ov?.targetSignedLine != null
                                    ? Math.round(ov.targetSignedLine * 1000) / 10
                                    : ''
                                }
                                onChange={(e) => {
                                  const raw = e.target.value.trim();
                                  upsertDealOverride(d.programmeId, (cur) => ({
                                    ...cur,
                                    targetSignedLine:
                                      raw === '' ? null : Math.min(1, Math.max(0, Number(raw) / 100)),
                                  }));
                                }}
                                style={{ width: 66 }}
                              />
                            )}
                          </td>
                          <td className="num">
                            {fmtMoneyM(d.projectedOurLimitM, 1, { currency: d.currency })}
                            {!isHyp && Math.abs(d.projectedOurLimitM - d.baselineOurLimitM) > 0.05 && (
                              <span style={{ display: 'block', fontSize: 10, color: 'var(--text-faint)' }}>
                                was {fmtMoneyM(d.baselineOurLimitM, 1, { currency: d.currency })}
                              </span>
                            )}
                          </td>
                          <td className="num">
                            {fmtMoneyM(d.projectedOurPremiumM, 2, { currency: d.currency })}
                            {!isHyp && Math.abs(d.projectedOurPremiumM - d.baselineOurPremiumM) > 0.01 && (
                              <span style={{ display: 'block', fontSize: 10, color: 'var(--text-faint)' }}>
                                was {fmtMoneyM(d.baselineOurPremiumM, 2, { currency: d.currency })}
                              </span>
                            )}
                          </td>
                          <td className="num">{fmtPct(d.projectedRolPct, 1)}</td>
                        </tr>

                        {expanded && (
                          <tr className="plan-layer-expand">
                            <td colSpan={11} className="plan-layer-expand-cell">
                              <div className="plan-layer-fit">
                                <div className="plan-layer-title">
                                  Layer Structure &amp; Terms — {d.cedentName} ({d.programmeName})
                                </div>
                                <div className="plan-layer-scroll">
                              <table className="dense-table plan-layer-table">
                                <colgroup>
                                  <col className="plan-layer-col-drop" />
                                </colgroup>
                                <thead>
                                  <tr>
                                    <SortableTh column="drop" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))} resizable={false}>Drop</SortableTh>
                                    <SortableTh column="layer" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))}>Layer</SortableTh>
                                    <SortableTh column="type" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))}>Type</SortableTh>
                                    <SortableTh column="attach" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))} className="num">
                                      {d.layers.every((x) => x.layerType === 'ILW_OPTION') ? 'Trigger ($B)' : `Attachment (${moneyIn(d.dealCurrency).unitM})`}
                                    </SortableTh>
                                    <SortableTh column="limit" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))} className="num">100% Limit ({moneyIn(d.dealCurrency).unitM})</SortableTh>
                                    <SortableTh column="rol" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))} className="num">ROL (%)</SortableTh>
                                    <SortableTh column="line" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))} className="num">Our Line (%)</SortableTh>
                                    <SortableTh column="prem" sort={layerSort} onSort={(c) => setLayerSort((s) => toggleSort(s, c))} className="num">Projected Our Prem</SortableTh>
                                  </tr>
                                </thead>
                                <tbody>
                                  {sortBy(d.layers, layerSort, (lr, column) => {
                                    const lo = ov?.layerOverrides.find((x) => x.nodeId === lr.nodeId);
                                    if (column === 'drop') return lo?.excluded ? 1 : 0;
                                    if (column === 'layer') return `${lr.layerCode} ${lr.layerName}`;
                                    if (column === 'type') return lr.layerType;
                                    if (column === 'attach') return lo?.attachment ?? lr.projectedAttachmentM;
                                    if (column === 'limit') return lo?.limit ?? lr.projectedLimit1xM;
                                    if (column === 'rol') return lo?.rolPct ?? lr.projectedRolPct;
                                    if (column === 'line') return lo?.placedShare ?? lr.projectedShare;
                                    if (column === 'prem') return lr.projectedOurPremiumM;
                                    return null;
                                  }).map((lr) => {
                                    const lo = ov?.layerOverrides.find((x) => x.nodeId === lr.nodeId);
                                    return (
                                      <tr key={lr.nodeId} style={{ opacity: lr.excluded ? 0.5 : 1 }}>
                                        <td>
                                          {!isHyp && (
                                            <input
                                              type="checkbox"
                                              aria-label={`Exclude layer ${lr.layerCode}`}
                                              checked={Boolean(lo?.excluded)}
                                              onChange={(e) =>
                                                upsertLayerOverride(
                                                  d.programmeId,
                                                  lr.nodeId,
                                                  (cur) => ({ ...cur, excluded: e.target.checked }),
                                                  true,
                                                )
                                              }
                                            />
                                          )}
                                        </td>
                                        <td style={{ fontWeight: 600 }}>
                                          {lr.layerCode} · {lr.layerName}
                                        </td>
                                        <td className="mono" style={{ fontSize: 11 }}>
                                          {lr.layerType}
                                        </td>
                                        <td className="num">
                                          {isHyp || lr.projectedAttachmentM === null ? (
                                            lr.projectedAttachmentM == null
                                              ? '—'
                                              : lr.layerType === 'ILW_OPTION'
                                                ? `$${lr.projectedAttachmentM}B`
                                                : fmtMoneyM(lr.projectedAttachmentM, 1, { currency: d.dealCurrency })
                                          ) : (
                                            <input
                                              type="number"
                                              step={1}
                                              className="cell-input"
                                              aria-label={`Attachment for ${lr.layerCode}`}
                                              placeholder={String(lr.projectedAttachmentM)}
                                              value={lo?.attachment ?? ''}
                                              onChange={(e) => {
                                                const raw = e.target.value.trim();
                                                upsertLayerOverride(d.programmeId, lr.nodeId, (cur) => ({
                                                  ...cur,
                                                  attachment: raw === '' ? null : Number(raw),
                                                }));
                                              }}
                                              style={{ width: 78 }}
                                            />
                                          )}
                                        </td>
                                        <td className="num">
                                          {isHyp ? (
                                            fmtMoneyM(lr.projectedLimit1xM, 1, { currency: d.dealCurrency })
                                          ) : (
                                            <input
                                              type="number"
                                              step={1}
                                              min={0.1}
                                              className="cell-input"
                                              aria-label={`Limit for ${lr.layerCode}`}
                                              placeholder={String(lr.projectedLimit1xM)}
                                              value={lo?.limit ?? ''}
                                              onChange={(e) => {
                                                const raw = e.target.value.trim();
                                                upsertLayerOverride(d.programmeId, lr.nodeId, (cur) => ({
                                                  ...cur,
                                                  limit: raw === '' ? null : Number(raw),
                                                }));
                                              }}
                                              style={{ width: 78 }}
                                            />
                                          )}
                                        </td>
                                        <td className="num">
                                          {isHyp ? (
                                            fmtPct(lr.projectedRolPct, 2)
                                          ) : (
                                            <input
                                              type="number"
                                              step={0.25}
                                              min={0}
                                              className="cell-input"
                                              aria-label={`ROL percent for ${lr.layerCode}`}
                                              placeholder={lr.projectedRolPct.toFixed(2)}
                                              value={lo?.rolPct ?? ''}
                                              onChange={(e) => {
                                                const raw = e.target.value.trim();
                                                upsertLayerOverride(d.programmeId, lr.nodeId, (cur) => ({
                                                  ...cur,
                                                  rolPct: raw === '' ? null : Number(raw),
                                                }));
                                              }}
                                              style={{ width: 74 }}
                                            />
                                          )}
                                        </td>
                                        <td className="num">
                                          {isHyp ? (
                                            fmtRatioPct(lr.projectedShare, 1)
                                          ) : (
                                            <input
                                              type="number"
                                              step={0.5}
                                              min={0}
                                              max={100}
                                              className="cell-input"
                                              aria-label={`Line share percent for ${lr.layerCode}`}
                                              placeholder={(lr.projectedShare * 100).toFixed(1)}
                                              value={
                                                lo?.placedShare != null
                                                  ? Math.round(lo.placedShare * 1000) / 10
                                                  : ''
                                              }
                                              onChange={(e) => {
                                                const raw = e.target.value.trim();
                                                upsertLayerOverride(d.programmeId, lr.nodeId, (cur) => ({
                                                  ...cur,
                                                  placedShare:
                                                    raw === ''
                                                      ? null
                                                      : Math.min(1, Math.max(0, Number(raw) / 100)),
                                                }));
                                              }}
                                              style={{ width: 70 }}
                                            />
                                          )}
                                        </td>
                                        <td className="num">{fmtMoneyM(lr.projectedOurPremiumM, 2, { currency: d.dealCurrency })}</td>
                                      </tr>
                                    );
                                  })}
                                </tbody>
                              </table>
                                </div>
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* ── TAB 3: OVERLAID EP CURVES & REGION/PERIL SPLITS ── */}
        {sectionTab === 'analytics' && comp && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
              <div style={{ fontWeight: 600, fontSize: 13 }}>
                Exceedance Probability Comparison: Pro-Forma ({spec.targetDate}) vs Snapshot ({spec.snapshotDate})
              </div>
              <div className="tab-rail">
                <button
                  type="button"
                  className={`tab ${curveMode === 'oep_aep' ? 'active' : ''}`}
                  onClick={() => setCurveMode('oep_aep')}
                >
                  OEP &amp; AEP
                </button>
                <button
                  type="button"
                  className={`tab ${curveMode === 'aep_tvar' ? 'active' : ''}`}
                  onClick={() => setCurveMode('aep_tvar')}
                >
                  AEP &amp; TVaR
                </button>
                <button
                  type="button"
                  className={`tab ${curveMode === 'oep_tvar' ? 'active' : ''}`}
                  onClick={() => setCurveMode('oep_tvar')}
                >
                  OEP &amp; TVaR
                </button>
              </div>
            </div>

            <PortfolioCompareEpChart
              epDeltas={comp.epDeltas}
              labelA={`Pro-Forma (${spec.targetDate})`}
              labelB={`Snapshot (${spec.snapshotDate})`}
              curveMode={curveMode}
              currency={comp.currency}
            />

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, margin: '14px 0 8px' }}>
              <div style={{ fontWeight: 600, fontSize: 13 }}>Risk Shift by Geography &amp; Peril</div>
              <div className="tab-rail">
                <button
                  type="button"
                  className={`tab ${splitDim === 'REGION_PERIL' ? 'active' : ''}`}
                  onClick={() => setSplitDim('REGION_PERIL')}
                >
                  Region-Peril
                </button>
                <button
                  type="button"
                  className={`tab ${splitDim === 'REGION' ? 'active' : ''}`}
                  onClick={() => setSplitDim('REGION')}
                >
                  Region
                </button>
                <button
                  type="button"
                  className={`tab ${splitDim === 'PERIL' ? 'active' : ''}`}
                  onClick={() => setSplitDim('PERIL')}
                >
                  Peril
                </button>
              </div>
            </div>

            <div className="table-wrap">
              <table className="dense-table">
                <thead>
                  <tr>
                    <SortableTh column="label" sort={splitSort} onSort={(c) => setSplitSort((s) => toggleSort(s, c))}>
                      Segment
                    </SortableTh>
                    <SortableTh column="elB" sort={splitSort} onSort={(c) => setSplitSort((s) => toggleSort(s, c))} className="num">
                      Snapshot EL
                    </SortableTh>
                    <SortableTh column="elA" sort={splitSort} onSort={(c) => setSplitSort((s) => toggleSort(s, c))} className="num">
                      Pro-Forma EL
                    </SortableTh>
                    <SortableTh column="dEl" sort={splitSort} onSort={(c) => setSplitSort((s) => toggleSort(s, c))} className="num">
                      Δ EL
                    </SortableTh>
                    <SortableTh column="aep250B" sort={splitSort} onSort={(c) => setSplitSort((s) => toggleSort(s, c))} className="num">
                      Snapshot 1:250 AEP
                    </SortableTh>
                    <SortableTh column="aep250A" sort={splitSort} onSort={(c) => setSplitSort((s) => toggleSort(s, c))} className="num">
                      Pro-Forma 1:250 AEP
                    </SortableTh>
                    <SortableTh column="dAep250" sort={splitSort} onSort={(c) => setSplitSort((s) => toggleSort(s, c))} className="num">
                      Δ 1:250 AEP
                    </SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {splitRows.map((r) => (
                    <tr key={r.key}>
                      <td style={{ fontWeight: 600 }}>{r.label}</td>
                      <td className="num">{fmtMoneyM(r.aalB, 2, { currency: proforma?.currency })}</td>
                      <td className="num">{fmtMoneyM(r.aalA, 2, { currency: proforma?.currency })}</td>
                      <td className="num">{fmtMoneyM(r.deltaAal, 2, { signed: true, currency: proforma?.currency })}</td>
                      <td className="num">{fmtMoneyM(r.aep250B, 1, { currency: proforma?.currency })}</td>
                      <td className="num">{fmtMoneyM(r.aep250A, 1, { currency: proforma?.currency })}</td>
                      <td className="num">{fmtMoneyM(r.deltaAep250, 1, { signed: true, currency: proforma?.currency })}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </>
  );
}
