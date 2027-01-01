import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import type { BusinessPlanSummary } from '../types/businessPlanning';
import type { TailBasisView } from '../types/dealAnalytics';
import { ConstraintBaselineChip } from '../components/ConstraintBaselineReadout';
import { DealStatusBadge, LayerStatusBadge } from '../components/DealStatusBadge';
import {
  OptimizerCandidatesTable,
  type LayerBoundState,
} from '../components/OptimizerCandidatesTable';
import { OptimizerStatusFilter } from '../components/OptimizerStatusFilter';
import { SavedRunComparison } from '../components/SavedRunComparison';
import { SortableTh } from '../components/SortableTh';
import { OptimizerMethodology } from '../components/OptimizerMethodology';
import { OptimizerStabilityPanel } from '../components/OptimizerStabilityPanel';
import {
  PROGRAMME_STATUSES,
  type ConstraintConflict,
  type DealStabilitySummary,
  type OptimizerBaselineResponse,
  type OptimizerCandidatesPage,
  type OptimizerLayerCatalogItem,
  type OptimizerMode,
  type OptimizerObjective,
  type ProgrammeStatus,
  type RocMetricType,
} from '../types/contracts';
import { fmtInt, fmtNum, fmtPct, fmtRatioPct, moneyIn } from '../utils/format';
import { BookCurrency } from '../utils/moneyContext';
import '../styles/kraken-workflows.css';
import { formatReinstatements, industryTriggerBnFromLabel, structureFromLabel, structureNameFromLabel } from '../utils/nodeLabels';
import {
  CONSTRAINT_PERILS,
  CONSTRAINT_REGIONS,
  scopeKey,
  tailConstraintLabel,
  type TailBasis,
  type TailMeasure,
} from '../utils/constraintScope';
import {
  clampSharePct,
  computeAutoBandBound,
  computeLayerDeployedCapitalM,
  boundsPinnedForSolve,
  detectOptimizerConflicts,
  isHedgeDirection,
  isInForceHedgeLayer,
  normalizeLayerBound,
} from '../utils/optimizerConstraints';
import {
  frontierResultByLayer,
  frontierResultLayers,
  isProposedSyntheticHedge,
} from '../utils/optimizerResultLayers';
import {
  candidatesUrl,
  countProgrammesByStatus,
  defaultStatusesForMode,
  isOffRiskStatus,
  layersUrl,
  sameStatuses,
  toggleStatus,
} from '../utils/optimizerStatuses';
import {
  LayerContributionBarChart,
  ParetoFrontierChart,
  PortfolioRadarChart,
  ReturnPeriodStackChart,
  type FrontierExplorerPoint,
  type OptimizedLayerRow,
  type PortfolioMetricsSnapshot,
  type XAxisKey,
  type YAxisKey,
} from '../components/OptimizerCharts';
import {
  FRONTIER_PRESETS,
  X_AXIS_OPTIONS,
  Y_AXIS_OPTIONS,
  axisLabelIn,
  axesForObjective,
  canShowTangent,
  clampFrontierIndex,
  collateralReturnPct,
  detectActivePreset,
  findObjectivePeak,
  formatRatioDual,
  formatRatioHeadline,
  frontierAxisCaption,
  frontierPointLabel,
  frontierShortfallNote,
  getRatioValue,
  navigableFrontier,
  navigableIndexForFrontierSlot,
  objectiveHighlight,
  objectivePeakLabel,
  stepFrontierIndex,
  type FrontierPreset,
} from '../utils/frontierMetrics';
import { indexByKey } from '../utils/optimizerBaseline';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { objectiveDefinition, returnOnCollateralPct } from '../utils/optimizerObjectives';
import {
  buildSavedRunBody,
  sameSolvedInputs,
  solvedInputsFromCall,
  type SavedOptimizerRun,
} from '../utils/savedOptimizerRun';
import { DEFAULT_RETRO_CURVES, fetchRetroCurves, type RetroMarketCurves } from '../utils/retroMarketCurve';
import {
  FrontierRetroStackPanel,
  type RetroApplyResponse,
  type RetroInForceHedge,
  type RetroPackageLayer,
} from '../components/RetroPackageSummary';

interface FrontierExplorerResponse {
  mode: string;
  granularity: string;
  view: string;
  /** Deal statuses the portfolio was built from. */
  includedStatuses?: ProgrammeStatus[];
  fundCapitalM?: number;
  computeMs: number;
  initialPortfolio: PortfolioMetricsSnapshot;
  initialLayers: OptimizedLayerRow[];
  recommendedIndex: number;
  peakReturnToTvar100Index?: number;
  peakReturnToTvar250Index?: number;
  peakReturnToTvar1000Index?: number;
  peakReturnToStdDevIndex?: number;
  frontier: FrontierExplorerPoint[];
  inForceHedges?: RetroInForceHedge[];
  /** Currency every amount is stated in. */
  currency?: string;
  dealStability?: DealStabilitySummary | null;
  conflicts?: ConstraintConflict[];
  /** Axis the solver actually stepped. Older responses omit it and the chart keeps the 1-in-250 caption. */
  sweepAxis?: {
    key: 'tvar_100' | 'tvar_250' | 'tvar_1000' | 'collateral' | 'std_dev';
    label: string;
    anchorMin?: number | null;
    anchorMax?: number | null;
    sharpeSolver?: string | null;
  } | null;
}

type DynamicConstraint =
  | {
      id: string;
      kind: 'TVAR';
      returnPeriod: number;
      maxTvarM: number;
      regionPerilKey: string;
      peril: string;
      region: string;
      measure: TailMeasure;
      basis: TailBasis;
    }
  | { id: string; kind: 'RP_CAP'; regionPerilKey: string; peril: string; region: string; maxLimitM: number }
  | { id: string; kind: 'EL_CAP'; maxRatio: number }
  | { id: string; kind: 'CEDENT_CAP'; maxLimitM: number }
  | { id: string; kind: 'ROC'; metric: RocMetricType; returnPeriod: number | null; minRocPct: number; basis: TailBasis };

type PortfolioPolicyState = {
  maxSingleLayerLimitM: number | null;
  maxSingleLayerCapitalPct: number | null;
  maxAggregateSharePct: number | null;
  maxOccurrenceSharePct: number | null;
  minLayerRolPct: number | null;
  minLayerAdequacyMultiple: number | null;
  minLayerStandaloneRocPct: number | null;
  minAttachmentM: number | null;
  maxAttachmentM: number | null;
};

type WorkbenchObjective = 'RETURN' | 'TAIL' | 'COLLATERAL' | 'SHARPE';
const TAIL_RETURN_PERIODS = [100, 250, 1000] as const;
type TailReturnPeriod = (typeof TAIL_RETURN_PERIODS)[number];

function wireObjective(kind: WorkbenchObjective, period: TailReturnPeriod): OptimizerObjective {
  if (kind === 'RETURN') return 'MAX_EXPECTED_PROFIT';
  if (kind === 'COLLATERAL') return 'MAX_RETURN_ON_COLLATERAL';
  if (kind === 'SHARPE') return 'MAX_RETURN_ON_STD_DEV';
  if (period === 100) return 'MAX_RETURN_ON_TVAR_100';
  if (period === 1000) return 'MAX_RETURN_ON_TVAR_1000';
  return 'MAX_RETURN_ON_TVAR_250';
}

function objectivePeakDetail(
  objective: OptimizerObjective,
  metrics: PortfolioMetricsSnapshot,
  currency: string | undefined,
): string {
  const { fmtMoneyM } = moneyIn(currency);
  if (objective === 'MAX_RETURN_ON_STD_DEV') return formatRatioHeadline(getRatioValue(metrics, 'returnToStdDev'), true);
  if (objective === 'MAX_RETURN_ON_COLLATERAL') return fmtPct(collateralReturnPct(metrics), 2);
  if (objective === 'MAX_RETURN_ON_TVAR_100') return formatRatioHeadline(getRatioValue(metrics, 'returnToTvar100'));
  if (objective === 'MAX_RETURN_ON_TVAR_250') return formatRatioHeadline(getRatioValue(metrics, 'returnToTvar250'));
  if (objective === 'MAX_RETURN_ON_TVAR_1000') return formatRatioHeadline(getRatioValue(metrics, 'returnToTvar1000'));
  if (objective === 'MIN_TVAR_250') return fmtMoneyM(metrics.tvar250M, 1);
  return fmtMoneyM(metrics.expectedProfitM, 2);
}

const EMPTY_PORTFOLIO_POLICY: PortfolioPolicyState = {
  maxSingleLayerLimitM: null,
  maxSingleLayerCapitalPct: null,
  maxAggregateSharePct: null,
  maxOccurrenceSharePct: null,
  minLayerRolPct: null,
  minLayerAdequacyMultiple: null,
  minLayerStandaloneRocPct: null,
  minAttachmentM: null,
  maxAttachmentM: null,
};

const ROC_RETURN_PERIODS = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000];

function optionalPositive(v: number | null | undefined): number | null {
  return v != null && Number.isFinite(v) && v > 0 ? v : null;
}

function newSaveRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `save-${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`;
}

function constraintKindIndex(constraints: DynamicConstraint[], idx: number, kind: DynamicConstraint['kind']): number {
  return constraints.slice(0, idx + 1).filter((c) => c.kind === kind).length - 1;
}

function isPortfolioTvarRow(c: DynamicConstraint): boolean {
  return (
    c.kind === 'TVAR' &&
    c.measure !== 'VAR' &&
    c.basis !== 'OEP' &&
    !c.peril &&
    !c.region &&
    !c.regionPerilKey &&
    (c.returnPeriod === 100 || c.returnPeriod === 250)
  );
}

/** Index of this row in the tvarCaps array that is actually sent. Portfolio-wide 1-in-100 and 1-in-250 rows are not in that array. */
function sentTvarCapIndex(constraints: DynamicConstraint[], idx: number): number {
  return constraints.slice(0, idx + 1).filter((c) => c.kind === 'TVAR' && !isPortfolioTvarRow(c)).length - 1;
}

export type OptimizerSubTab = 'results' | 'config' | 'portfolio' | 'method';
type SubTab = OptimizerSubTab;

interface StoredPortfolioSummary {
  resultId: string;
  savedAt: string;
  label: string;
  objective: string;
  pointIndex: number;
  status: string;
  expectedProfitM: number;
  tvar250M: number;
  meanRocPct: number;
  outOfDate?: boolean;
}

interface StoredPortfolioDetail extends StoredPortfolioSummary {
  point: FrontierExplorerPoint;
}

function formatStoredAt(iso: string): string {
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return iso;
  const text = moment.toLocaleString('en-GB', {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: 'UTC',
  });
  return `${text} UTC`;
}

function ScopeSelects({
  idx,
  peril,
  region,
  perilEmpty,
  regionEmpty,
  onPeril,
  onRegion,
}: {
  idx: number;
  peril: string;
  region: string;
  perilEmpty: string;
  regionEmpty: string;
  onPeril: (code: string) => void;
  onRegion: (code: string) => void;
}) {
  return (
    <>
      <select aria-label={`Constraint peril ${idx + 1}`} value={peril} onChange={(e) => onPeril(e.target.value)}>
        <option value="">{perilEmpty}</option>
        {CONSTRAINT_PERILS.map((option) => (
          <option key={option.code} value={option.code}>
            {option.label}
          </option>
        ))}
      </select>
      <select aria-label={`Constraint region ${idx + 1}`} value={region} onChange={(e) => onRegion(e.target.value)}>
        <option value="">{regionEmpty}</option>
        {CONSTRAINT_REGIONS.map((option) => (
          <option key={option.code} value={option.code}>
            {option.label}
          </option>
        ))}
      </select>
    </>
  );
}

const MODE_LABELS: Record<OptimizerMode, string> = {
  FORWARD_PLANNING: 'Forward-Looking Planning',
  CURRENT: 'Current Portfolio Rebalance',
};

/** Programmes listed per page of the deal table. */
const CANDIDATE_PAGE_SIZE = 25;

/** How many deals of each status a frontier point holds, so declined deals are visible at a glance. */
function PortfolioStatusSummary({ layers, stale }: { layers: OptimizedLayerRow[]; stale: boolean }) {
  const counts = countProgrammesByStatus(layers.filter((l) => l.status));
  const offRisk = counts.filter((c) => isOffRiskStatus(c.status));
  if (counts.length === 0 && !stale) return null;
  return (
    <div className="status-summary">
      {counts.length > 0 && <span>Deals in this portfolio by status:</span>}
      {counts.map((c) => (
        <span key={c.status} className="deal-name">
          <DealStatusBadge status={c.status} /> {fmtInt(c.programmes)}
        </span>
      ))}
      {offRisk.length > 0 && (
        <div className="warning-banner" role="note">
          This portfolio includes deals that are not on risk ({offRisk.map((c) => `${fmtInt(c.programmes)} ${c.status}`).join(', ')}).
          Their rows are marked below.
        </div>
      )}
      {stale && (
        <div className="warning-banner" role="note">
          The status selection changed after this run. Run Frontier Explorer to apply it.
        </div>
      )}
    </div>
  );
}

function structureMoney(value: number | null, currency: string | undefined): string {
  const { fmtMoneyM } = moneyIn(currency);
  if (value == null || !Number.isFinite(value)) return '—';
  return fmtMoneyM(value, Math.abs(value) >= 10 ? 0 : 1);
}

/** Cedent plus the structure name. The terms sentence becomes its own columns. */
function shareRowLabel(row: { cedentName: string; layerName: string }): { cedent: string; structure: string } {
  const structure = structureNameFromLabel(row.layerName);
  if (!structure || structure === row.cedentName) return { cedent: row.cedentName, structure: '' };
  return { cedent: row.cedentName, structure };
}

function treatyAmount(value: number | null | undefined): number | null {
  return value != null && Number.isFinite(value) && value > 1e-9 ? value : null;
}

function structureLimitM(row: {
  layerName: string;
  limit1xM?: number;
  contractLimit1xM?: number | null;
}): number | null {
  const parsed = structureFromLabel(row.layerName).limitM;
  if (parsed != null) return parsed;
  // contractLimit1xM is the treaty limit. limit1xM is the solver limit, which is 0 on a hedge.
  return treatyAmount(row.contractLimit1xM) ?? treatyAmount(row.limit1xM);
}

function formatIndustryTriggerBn(value: number): string {
  const abs = Math.abs(value);
  const digits = abs >= 10 || Number.isInteger(abs) ? 0 : 1;
  const text = abs.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${value < 0 ? '-' : ''}$${text}bn`;
}

function finiteAmount(value: number | null | undefined): number | null {
  return value != null && Number.isFinite(value) ? value : null;
}

/** Industry trigger in billions. The saved field wins. The label is only a fallback, and only for an ILW. */
function structureIndustryTriggerBn(row: {
  layerName: string;
  layerStructure?: string;
  industryTriggerBn?: number | null;
  attachment1xM?: number | null;
}): number | null {
  const saved = finiteAmount(row.industryTriggerBn);
  if (saved != null) return saved;
  if (row.layerStructure !== 'ILW') return null;
  const fromLabel = industryTriggerBnFromLabel(row.layerName);
  if (fromLabel != null) return fromLabel;
  return finiteAmount(row.attachment1xM);
}

function structureAttachmentM(row: {
  layerName: string;
  layerStructure?: string;
  industryTriggerBn?: number | null;
  attachment1xM?: number | null;
}): number | null {
  if (structureIndustryTriggerBn(row) != null) return null;
  const parsed = structureFromLabel(row.layerName).attachmentM;
  if (parsed != null) return parsed;
  const value = row.attachment1xM;
  return value != null && Number.isFinite(value) ? value : null;
}

function DeltaBar({ deltaShare, maxAbsDelta }: { deltaShare: number; maxAbsDelta: number }) {
  const pct = deltaShare * 100;
  const absPct = Math.abs(pct);
  const scale = Math.max(25, maxAbsDelta * 100);
  const widthPct = Math.min(100, (absPct / scale) * 100);

  if (absPct < 0.05) {
    return <span style={{ color: 'var(--text-faint)', fontSize: 11 }}>No Change</span>;
  }

  const isPos = pct > 0;
  return (
    <div className={`delta-bar${isPos ? ' pos' : ' neg'}`}>
      <div className="delta-bar-track" aria-hidden="true">
        <div className="delta-bar-side neg">
          {!isPos && <div className="delta-bar-fill" style={{ width: `${widthPct}%` }} />}
        </div>
        <div className="delta-bar-axis" />
        <div className="delta-bar-side pos">
          {isPos && <div className="delta-bar-fill" style={{ width: `${widthPct}%` }} />}
        </div>
      </div>
      <span className="delta-bar-pct">
        {isPos ? '+' : ''}
        {pct.toFixed(1)}%
      </span>
    </div>
  );
}

export function PortfolioOptimizer({
  totalCapital: controlledCapital,
  onChangeCapital,
  subTab: controlledSubTab,
  onChangeSubTab,
  initialBusinessPlanId = null,
}: {
  totalCapital?: number;
  onChangeCapital?: (cap: number) => void;
  subTab?: OptimizerSubTab;
  onChangeSubTab?: (next: OptimizerSubTab) => void;
  initialBusinessPlanId?: string | null;
} = {}) {
  const qc = useQueryClient();
  const [subTab, setSubTabState] = useState<SubTab>(controlledSubTab ?? 'config');
  const subTabRef = useRef(subTab);
  subTabRef.current = subTab;
  useEffect(() => {
    if (controlledSubTab !== undefined && controlledSubTab !== subTabRef.current) {
      subTabRef.current = controlledSubTab;
      setSubTabState(controlledSubTab);
    }
  }, [controlledSubTab]);
  const setSubTab = (next: SubTab) => {
    subTabRef.current = next;
    setSubTabState(next);
    onChangeSubTab?.(next);
  };
  const [storedPortfolioId, setStoredPortfolioId] = useState<string | null>(null);
  const [businessPlanId, setBusinessPlanId] = useState<string | null>(initialBusinessPlanId);
  useEffect(() => {
    if (initialBusinessPlanId) {
      setBusinessPlanId(initialBusinessPlanId);
    }
  }, [initialBusinessPlanId]);

  const savedPlansQ = useQuery({
    queryKey: ['businessPlans'],
    queryFn: () => fetchJson<BusinessPlanSummary[]>('/api/business-plans'),
    staleTime: 30_000,
  });
  const savedBusinessPlans = Array.isArray(savedPlansQ.data) ? savedPlansQ.data : [];
  const selectedBusinessPlan = businessPlanId
    ? savedBusinessPlans.find((bp) => bp.planId === businessPlanId) ?? null
    : null;

  // Core Optimization Config state
  const [mode, setMode] = useState<OptimizerMode>('FORWARD_PLANNING');
  const [view, setView] = useState<'ADJUSTED' | 'UNADJUSTED'>('ADJUSTED');
  const [tailBasis, setTailBasis] = useState<'AEP' | 'OEP'>('AEP');
  const [objectiveKind, setObjectiveKind] = useState<WorkbenchObjective>('RETURN');
  const [tailReturnPeriod, setTailReturnPeriod] = useState<TailReturnPeriod>(250);
  const objective = wireObjective(objectiveKind, tailReturnPeriod);
  const [localCapital, setLocalCapital] = useState(450);
  const totalCapital = controlledCapital ?? localCapital;
  const setTotalCapital = (next: number) => {
    const clean = Number.isFinite(next) && next > 0 ? next : 1;
    if (onChangeCapital) onChangeCapital(clean);
    else setLocalCapital(clean);
  };
  const [minLine, setMinLine] = useState(0.0);
  const [bandPct, setBandPct] = useState(25);
  const [suggestRetro, setSuggestRetro] = useState(false);
  const [keepInForceHedges, setKeepInForceHedges] = useState(true);
  const [retroCostOfCapital, setRetroCostOfCapital] = useState(10);
  const [buyAggXl, setBuyAggXl] = useState(false);
  const [buyCatXl, setBuyCatXl] = useState(true);
  const [catXlReinstatements, setCatXlReinstatements] = useState(1);
  const [catXlReinstatementPct, setCatXlReinstatementPct] = useState(100);
  const [retroAsOf, setRetroAsOf] = useState('');
  const [retroCurves, setRetroCurves] = useState<RetroMarketCurves>(DEFAULT_RETRO_CURVES);
  const [minRetroPremium, setMinRetroPremium] = useState<number | null>(null);
  const [maxRetroPremium, setMaxRetroPremium] = useState<number | null>(null);
  const [minRetroLayers, setMinRetroLayers] = useState<number | null>(null);
  const [stackRetroLayers, setStackRetroLayers] = useState(false);
  const [minRetroLineShare, setMinRetroLineShare] = useState(0.5);
  const [maxRetroLayers, setMaxRetroLayers] = useState<number | null>(null);
  const [minRetroRol, setMinRetroRol] = useState<number | null>(null);
  const [maxRetroRol, setMaxRetroRol] = useState<number | null>(null);
  const [appliedRetroResult, setAppliedRetroResult] = useState<RetroApplyResponse | null>(null);
  const [numPoints, setNumPoints] = useState(12);
  const [useAllScenarios, setUseAllScenarios] = useState(false);
  const [collateralYieldPct, setCollateralYieldPct] = useState(0);
  const [yieldOverride, setYieldOverride] = useState(false);
  const [includeRetroQuotaShare, setIncludeRetroQuotaShare] = useState(false);
  const [retroQsMaxCessionPct, setRetroQsMaxCessionPct] = useState(25);
  const [retroQsCedingCommissionPct, setRetroQsCedingCommissionPct] = useState(25);
  const [includeRetroMultiPerilIlw, setIncludeRetroMultiPerilIlw] = useState(false);
  const [includeRetroPerilUnl, setIncludeRetroPerilUnl] = useState(false);
  const [retroCollateralCreditPct, setRetroCollateralCreditPct] = useState(0);

  // Nothing is seeded and nothing is written to browser storage. A refresh starts empty.
  const [constraints, setConstraints] = useState<DynamicConstraint[]>([]);
  const [portfolioPolicy, setPortfolioPolicy] = useState<PortfolioPolicyState>(EMPTY_PORTFOLIO_POLICY);
  const [portfolioPolicyOpen, setPortfolioPolicyOpen] = useState(false);

  // Per-layer participation bounds the user has set; any other layer keeps the solver's defaults
  const [layerBounds, setLayerBounds] = useState<Record<string, LayerBoundState>>({});

  // Deal statuses in the portfolio. null follows the horizon mode's defaults.
  const [customStatuses, setCustomStatuses] = useState<ProgrammeStatus[] | null>(null);
  const [search, setSearch] = useState('');
  const [searchTerm, setSearchTerm] = useState('');
  const [offset, setOffset] = useState(0);

  // Frontier Explorer interactive selection & axis selectors
  const [selectedIdx, setSelectedIdx] = useState<number>(0);
  const [xKey, setXKey] = useState<XAxisKey>('tvar250M');
  const [yKey, setYKey] = useState<YAxisKey>('expectedProfitM');
  const [showTangent, setShowTangent] = useState<boolean>(true);
  const [presetBusy, setPresetBusy] = useState(false);
  const [presetError, setPresetError] = useState<string | null>(null);
  const [shareSort, setShareSort] = useState<TableSort | null>(null);
  const [summarySort, setSummarySort] = useState<TableSort | null>(null);
  const [constraintSort, setConstraintSort] = useState<TableSort | null>(null);
  const [layerSort, setLayerSort] = useState<TableSort | null>(null);
  const [storedSort, setStoredSort] = useState<TableSort | null>(null);
  const [forkedBranchMsg, setForkedBranchMsg] = useState<string | null>(null);
  const [lastSolvedConstraintSig, setLastSolvedConstraintSig] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setSearchTerm(search.trim());
      setOffset(0);
    }, 250);
    return () => clearTimeout(timer);
  }, [search]);

  // One page of the deals in the selected statuses (or saved Business Plan); the server filters, searches and pages them.
  const candidatesQ = useQuery({
    queryKey: ['optimizerCandidates', view, mode, customStatuses, businessPlanId, searchTerm, offset],
    queryFn: () =>
      fetchJson<OptimizerCandidatesPage>(
        candidatesUrl({
          view,
          mode,
          includedStatuses: customStatuses,
          businessPlanId,
          search: searchTerm,
          limit: CANDIDATE_PAGE_SIZE,
          offset,
        }),
      ),
    placeholderData: keepPreviousData,
  });
  const candidates = candidatesQ.data;
  // Keys whose stored bounds are omitted while Keep in-force hedges is on. A filtered candidates
  // page cannot decide this: layers are assumed deals, and inForceHedgeLayers lists only hedges
  // still in force, so a departed hedge is in neither array. Search still hides a hedge that is
  // in force. The unpaged catalog is the full book, so it replaces the set either way.
  const inForceKeysRef = useRef(new Set<string>());
  const [inForceKeyGeneration, setInForceKeyGeneration] = useState(0);
  // Current line of every hedge with a share, so a quoted hedge stays locked even when search hides it.
  const hedgeLinesRef = useRef(new Map<string, { currentShare: number; inForce: boolean }>());
  const [hedgeLineGeneration, setHedgeLineGeneration] = useState(0);
  // Catalog reads overlap: the search effect and a preset each fetch /layers. Only the newest
  // read may replace the in-force set, and a solve waits for that read so it does not omit a bound
  // from a key the latest catalog has already dropped. The same read remembers quoted hedge lines.
  const catalogGeneration = useRef(0);
  const catalogPending = useRef<{ generation: number; promise: Promise<void>; resolve: () => void } | null>(null);
  const replaceInForceKeys = useCallback(
    (layers: readonly { layerKey: string; direction: string; status: string; currentShare: number }[]) => {
      const next = new Set<string>();
      for (const layer of layers) {
        if (isInForceHedgeLayer(layer)) next.add(layer.layerKey);
      }
      if (next.size === inForceKeysRef.current.size && [...next].every((key) => inForceKeysRef.current.has(key))) return;
      inForceKeysRef.current = next;
      setInForceKeyGeneration((n) => n + 1);
    },
    [],
  );
  const rememberHedgeLines = useCallback((layers: readonly OptimizerLayerCatalogItem[]) => {
    const next = new Map<string, { currentShare: number; inForce: boolean }>();
    for (const layer of layers) {
      if (layer.layerKey === 'cand-retro-ilw-fl' || !isHedgeDirection(layer.direction) || layer.currentShare <= 1e-9) {
        continue;
      }
      next.set(layer.layerKey, {
        currentShare: layer.currentShare,
        inForce: isInForceHedgeLayer(layer),
      });
    }
    const prev = hedgeLinesRef.current;
    if (
      prev.size === next.size &&
      [...next].every(([key, line]) => {
        const old = prev.get(key);
        return old != null && old.currentShare === line.currentShare && old.inForce === line.inForce;
      })
    ) {
      return;
    }
    hedgeLinesRef.current = next;
    setHedgeLineGeneration((n) => n + 1);
  }, []);
  const claimCatalogGeneration = useCallback(() => {
    const generation = ++catalogGeneration.current;
    const previous = catalogPending.current;
    let resolve = () => {};
    const promise = new Promise<void>((done) => {
      resolve = done;
    });
    catalogPending.current = { generation, promise, resolve };
    previous?.resolve();
    return generation;
  }, []);
  const publishCatalog = useCallback(
    (
      generation: number,
      layers: readonly { layerKey: string; direction: string; status: string; currentShare: number }[],
    ) => {
      if (generation !== catalogGeneration.current) return;
      replaceInForceKeys(layers);
      const pending = catalogPending.current;
      if (pending?.generation === generation) {
        catalogPending.current = null;
        pending.resolve();
      }
    },
    [replaceInForceKeys],
  );
  const abandonCatalog = useCallback((generation: number) => {
    if (generation !== catalogGeneration.current) return;
    const pending = catalogPending.current;
    if (pending?.generation === generation) {
      catalogPending.current = null;
      pending.resolve();
    }
  }, []);
  const waitForInForceCatalog = useCallback(async () => {
    for (;;) {
      const pending = catalogPending.current;
      if (!pending) return;
      await pending.promise;
      if (catalogPending.current === pending) return;
    }
  }, []);
  useEffect(() => {
    if (!candidates) return;
    const generation = claimCatalogGeneration();
    const visible = [
      ...(candidates.inForceHedgeLayers ?? []),
      ...(candidates.openHedgeLayers ?? []),
      ...(candidates.layers ?? []),
    ];
    if (!candidates.search) {
      publishCatalog(generation, visible);
      rememberHedgeLines(visible);
      return;
    }
    // A search hides hedges from this page. The unpaged catalog still has their lines.
    let stale = false;
    fetchJson<OptimizerLayerCatalogItem[]>(layersUrl({ view, mode, includedStatuses: customStatuses, businessPlanId }))
      .then((catalog) => {
        if (stale || generation !== catalogGeneration.current) return;
        publishCatalog(generation, catalog);
        rememberHedgeLines(catalog);
      })
      .catch(() => {
        // Keep the remembered set. A failed catalog read must not start sending bounds for hedges
        // that are still in force and only hidden by this search.
        if (!stale) abandonCatalog(generation);
      });
    return () => {
      stale = true;
      // Drop this read if it is still the latest. A newer claim has already taken the slot.
      abandonCatalog(generation);
    };
  }, [
    abandonCatalog,
    candidates,
    claimCatalogGeneration,
    customStatuses,
    mode,
    publishCatalog,
    rememberHedgeLines,
    view,
  ]);

  const defaultStatuses =
    candidates && candidates.mode === mode ? candidates.defaultStatuses : defaultStatusesForMode(mode);
  const selectedStatuses = customStatuses ?? defaultStatuses;
  const statusCounts = useMemo(
    () =>
      candidates
        ? (Object.fromEntries(candidates.statusCounts.map((c) => [c.status, c.programmes])) as Partial<
            Record<ProgrammeStatus, number>
          >)
        : undefined,
    [candidates],
  );
  const universeProgrammes = statusCounts
    ? selectedStatuses.reduce((n, s) => n + (statusCounts[s] ?? 0), 0)
    : undefined;

  const changeStatuses = (next: ProgrammeStatus[] | null) => {
    setCustomStatuses(next);
    setOffset(0);
  };

  const buildPayload = (opts?: { suggestRetroOverride?: boolean; curvesOverride?: RetroMarketCurves }) => {
    const regionPerilCaps = constraints
      .filter((c): c is Extract<DynamicConstraint, { kind: 'RP_CAP' }> => c.kind === 'RP_CAP')
      .map((c) => ({
        regionPerilKey: scopeKey(c.peril, c.region) || c.regionPerilKey || null,
        peril: c.peril || null,
        region: c.region || null,
        maxLimitM: c.maxLimitM,
      }));

    const tvarRows = constraints.filter((c): c is Extract<DynamicConstraint, { kind: 'TVAR' }> => c.kind === 'TVAR');
    const portfolioTvarCap = (period: number): number | null => {
      const caps = tvarRows
        .filter((c) => isPortfolioTvarRow(c) && c.returnPeriod === period && Number.isFinite(c.maxTvarM) && c.maxTvarM > 0)
        .map((c) => c.maxTvarM);
      return caps.length > 0 ? Math.min(...caps) : null;
    };
    const maxTvar100 = portfolioTvarCap(100);
    const maxTvar250 = portfolioTvarCap(250);
    // Dedicated rows are portfolio-wide AEP TVaR at 1-in-100 and 1-in-250. VaR, OEP, a peril, or a region stays in tvarCaps.
    const tvarCaps = tvarRows
      .filter((c) => Number.isFinite(c.maxTvarM) && c.maxTvarM > 0 && !isPortfolioTvarRow(c))
      .map((c) => ({
        returnPeriod: c.returnPeriod,
        maxTvarM: c.maxTvarM,
        regionPerilKey: scopeKey(c.peril, c.region) || null,
        peril: c.peril || null,
        region: c.region || null,
        ...(c.measure === 'VAR' ? { measure: 'VAR' as const } : {}),
        ...(c.basis === 'OEP' ? { basis: 'OEP' as const } : {}),
      }));

    const rocConstraints = constraints
      .filter((c): c is Extract<DynamicConstraint, { kind: 'ROC' }> => c.kind === 'ROC')
      .map((c) => ({
        metric: c.metric,
        returnPeriod: c.metric === 'EXPECTED' ? null : c.returnPeriod,
        minRocPct: c.minRocPct,
        ...(c.basis === 'OEP' && c.metric !== 'EXPECTED' ? { basis: 'OEP' as const } : {}),
      }));

    const elCap = constraints.find((c): c is Extract<DynamicConstraint, { kind: 'EL_CAP' }> => c.kind === 'EL_CAP');
    const cedCaps = constraints.filter(
      (c): c is Extract<DynamicConstraint, { kind: 'CEDENT_CAP' }> => c.kind === 'CEDENT_CAP',
    );
    const activeCedCapM =
      cedCaps.length > 0 ? Math.min(...cedCaps.map((c) => c.maxLimitM).filter((v) => Number.isFinite(v) && v > 0)) : null;

    const boundsList = Object.entries(layerBounds).flatMap(([layerKey, raw]) => {
      // An explicit bound wins over the solver's keep-in-force lock. Omit a leftover band while
      // the layer is still in force, including when search hides that hedge. A row the user
      // unlocked is a sized decision and is sent. Once the hedge leaves, send the stored bound.
      if (keepInForceHedges && inForceKeysRef.current.has(layerKey) && !raw.sized) return [];
      const b = raw.excluded ? raw : raw.locked ? raw : normalizeLayerBound(raw);
      const minShare = b.excluded ? 0 : Number((clampSharePct(b.minPct) / 100).toFixed(4));
      const maxShare = b.excluded ? 0 : Number((clampSharePct(b.maxPct) / 100).toFixed(4));
      return [
        {
          layerKey,
          minShare,
          maxShare,
          locked: b.locked && !b.excluded,
          excluded: Boolean(b.excluded),
        },
      ];
    });
    const sent = new Set(boundsList.map((bound) => bound.layerKey));
    for (const [layerKey, line] of hedgeLinesRef.current) {
      if (sent.has(layerKey) || Object.prototype.hasOwnProperty.call(layerBounds, layerKey)) continue;
      // In-force hedges stay with the solver lock, or free when Keep in-force hedges is off.
      if (line.inForce) continue;
      const share = Number(Math.min(1, Math.max(0, line.currentShare)).toFixed(4));
      boundsList.push({
        layerKey,
        minShare: share,
        maxShare: share,
        locked: true,
        excluded: false,
      });
    }

    const pol = portfolioPolicy;
    const useRetro = opts?.suggestRetroOverride ?? suggestRetro;
    const curves = opts?.curvesOverride ?? retroCurves;
    return {
      mode,
      ...(businessPlanId ? { businessPlanId } : {}),
      includedStatuses: customStatuses,
      granularity: 'LAYER',
      objective,
      riskAversionLambda: 0.15,
      view,
      totalCapital,
      maxDeployedCollateral: totalCapital,
      maxTvar100M: maxTvar100,
      maxTvar250M: maxTvar250,
      maxElCapitalRatio: elCap ? elCap.maxRatio : null,
      maxSingleCedentLimitM: activeCedCapM && Number.isFinite(activeCedCapM) ? activeCedCapM : null,
      maxSingleLayerLimitM: optionalPositive(pol.maxSingleLayerLimitM),
      maxSingleLayerCapitalPct: optionalPositive(pol.maxSingleLayerCapitalPct),
      maxAggregateSharePct:
        pol.maxAggregateSharePct != null && Number.isFinite(pol.maxAggregateSharePct) ? pol.maxAggregateSharePct : null,
      maxOccurrenceSharePct:
        pol.maxOccurrenceSharePct != null && Number.isFinite(pol.maxOccurrenceSharePct) ? pol.maxOccurrenceSharePct : null,
      minLayerRolPct: optionalPositive(pol.minLayerRolPct),
      minLayerAdequacyMultiple: optionalPositive(pol.minLayerAdequacyMultiple),
      minLayerStandaloneRocPct:
        pol.minLayerStandaloneRocPct != null && Number.isFinite(pol.minLayerStandaloneRocPct)
          ? pol.minLayerStandaloneRocPct
          : null,
      minAttachmentM: optionalPositive(pol.minAttachmentM),
      maxAttachmentM: optionalPositive(pol.maxAttachmentM),
      rocConstraints,
      regionPerilCaps,
      tvarCaps,
      layerBounds: boundsList,
      minLineSizeShare: minLine,
      lockInForceHedges: keepInForceHedges,
      includeRetroIlwCandidate: false,
      suggestRetroFromMarket: useRetro,
      includeRetroAggXl: buyAggXl,
      includeRetroCatXl: buyCatXl,
      catXlReinstatements,
      catXlReinstatementPct,
      retroMarketCurves: useRetro
        ? [
            { structure: 'AGGREGATE' as const, points: curves.aggregate },
            { structure: 'OCCURRENCE' as const, points: curves.occurrence },
          ]
        : [],
      minRetroPremiumM: useRetro ? minRetroPremium : null,
      maxRetroPremiumM: useRetro ? maxRetroPremium : null,
      minRetroLayers: useRetro ? minRetroLayers : null,
      maxRetroLayers: useRetro ? maxRetroLayers : null,
      retroStackLayers: useRetro ? stackRetroLayers : false,
      minRetroLineShare: useRetro ? minRetroLineShare : 0,
      minRetroRolPct: useRetro ? minRetroRol : null,
      maxRetroRolPct: useRetro ? maxRetroRol : null,
      retroCostOfCapitalPct: retroCostOfCapital,
      useAllScenarios,
      ...(yieldOverride ? { collateralYieldPct } : {}),
      includeRetroQuotaShare: useRetro ? includeRetroQuotaShare : false,
      retroQsMaxCessionPct,
      retroQsCedingCommissionPct,
      includeRetroMultiPerilIlw: useRetro ? includeRetroMultiPerilIlw : false,
      includeRetroPerilUnl: useRetro ? includeRetroPerilUnl : false,
      retroCollateralCreditPct: useRetro ? retroCollateralCreditPct : 0,
    };
  };

  const optimizerPayload = useMemo(
    () => buildPayload(),
  // eslint-disable-next-line react-hooks/exhaustive-deps -- buildPayload closes over listed deps only
    [
      mode,
      businessPlanId,
      customStatuses,
      objective,
      view,
      totalCapital,
      minLine,
      constraints,
      layerBounds,
      portfolioPolicy,
      keepInForceHedges,
      inForceKeyGeneration,
      hedgeLineGeneration,
      suggestRetro,
      buyAggXl,
      buyCatXl,
      catXlReinstatements,
      catXlReinstatementPct,
      retroCurves,
      minRetroPremium,
      maxRetroPremium,
      minRetroLayers,
      maxRetroLayers,
      stackRetroLayers,
      minRetroLineShare,
      minRetroRol,
      maxRetroRol,
      retroCostOfCapital,
      useAllScenarios,
      yieldOverride,
      collateralYieldPct,
      includeRetroQuotaShare,
      retroQsMaxCessionPct,
      retroQsCedingCommissionPct,
      includeRetroMultiPerilIlw,
      includeRetroPerilUnl,
      retroCollateralCreditPct,
    ],
  );

  const [baselineKey, setBaselineKey] = useState('');
  useEffect(() => {
    const serialized = JSON.stringify(optimizerPayload);
    const timer = setTimeout(() => setBaselineKey(serialized), 350);
    return () => clearTimeout(timer);
  }, [optimizerPayload]);

  const baselineQ = useQuery({
    queryKey: ['optimizerBaseline', baselineKey],
    queryFn: () => postJson<OptimizerBaselineResponse>('/api/optimizer/baseline', JSON.parse(baselineKey)),
    enabled: baselineKey.length > 2,
    staleTime: 30_000,
    placeholderData: keepPreviousData,
  });

  const baselineEvals = useMemo(
    () => indexByKey(baselineQ.data?.constraintEvaluations),
    [baselineQ.data?.constraintEvaluations],
  );

  const activeSingleCedentCapM = useMemo(() => {
    const vals = constraints
      .filter((c): c is Extract<DynamicConstraint, { kind: 'CEDENT_CAP' }> => c.kind === 'CEDENT_CAP')
      .map((c) => c.maxLimitM)
      .filter((v) => Number.isFinite(v) && v > 0);
    return vals.length > 0 ? Math.min(...vals) : null;
  }, [constraints]);

  const currentConstraintSig = useMemo(
    () =>
      JSON.stringify({
        mode,
        businessPlanId,
        statuses: selectedStatuses,
        totalCapital,
        activeSingleCedentCapM,
        minLine,
        layerBounds,
      }),
    [mode, businessPlanId, selectedStatuses, totalCapital, activeSingleCedentCapM, minLine, layerBounds],
  );

  const exploreMut = useMutation({
    mutationFn: async (opts?: { suggestRetroOverride?: boolean }) => {
      const sig = currentConstraintSig;
      const useRetro = opts?.suggestRetroOverride ?? suggestRetro;
      const loaded = useRetro ? await fetchRetroCurves() : undefined;
      // A saved curve from an older book or engine is kept on the chart and marked
      // out of date. The solve uses the current market, not that saved curve.
      const curves = loaded?.outOfDate ? DEFAULT_RETRO_CURVES : loaded;
      if (curves) setRetroCurves(curves);
      await waitForInForceCatalog();
      const payload = buildPayload({
        suggestRetroOverride: opts?.suggestRetroOverride,
        curvesOverride: curves,
      });
      const saveInputs = solvedInputsFromCall(payload, constraints, portfolioPolicy);
      const res = await postJson<FrontierExplorerResponse>(`/api/optimizer/explore?num_points=${numPoints}`, payload);
      const savePoint =
        findObjectivePeak(res.frontier, payload.objective) ??
        res.frontier[res.recommendedIndex] ??
        res.frontier[0] ??
        null;
      return { res, sig, saveInputs, savePoint };
    },
    onSuccess: ({ res, sig }) => {
      setLastSolvedConstraintSig(sig);
      setForkedBranchMsg(null);
      setStoredPortfolioId(null);
      const nav = navigableFrontier(res.frontier);
      const peak = findObjectivePeak(res.frontier, objective);
      const peakIdx = peak ? nav.indexOf(peak) : -1;
      setSelectedIdx(peakIdx >= 0 ? peakIdx : clampFrontierIndex(res.recommendedIndex, nav.length));
      applyObjectiveAxes(objective);
      qc.invalidateQueries({ queryKey: ['optimizerPortfolios'] });
    },
  });

  const applyObjectiveAxes = (next: OptimizerObjective) => {
    const axes = axesForObjective(next);
    setXKey(axes.xKey);
    setYKey(axes.yKey);
    setShowTangent(canShowTangent(axes.xKey, axes.yKey));
  };

  const applyRetroMut = useMutation({
    mutationFn: ({ layers, status }: { layers: RetroPackageLayer[]; status: 'QUOTED' | 'BOUND' }) =>
      postJson<RetroApplyResponse>('/api/optimizer/retro-apply', {
        layers: layers.map((l) => ({
          structure: l.structure,
          attachmentM: l.attachmentM,
          limitM: l.limitM,
          linePct: l.linePct,
          rolPct: l.rolPct,
          ...(l.structure === 'OCCURRENCE'
            ? {
                reinstatements: l.reinstatements ?? catXlReinstatements,
                reinstatementPct: l.reinstatementPct ?? catXlReinstatementPct,
              }
            : {}),
        })),
        status,
        asOfDate: retroAsOf.trim() || null,
        confirmed: true,
      }),
    onSuccess: (res) => {
      setAppliedRetroResult(res);
      qc.invalidateQueries({ queryKey: ['optimizerCandidates'] });
      qc.invalidateQueries({ queryKey: ['optimizerBaseline'] });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['health'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
    },
  });

  const data = exploreMut.data?.res;
  // Every amount on this page is in the book currency the solver used.
  const currency = data?.currency ?? baselineQ.data?.currency;
  const { fmtMoneyM, unitM, mark } = moneyIn(currency);
  const navPoints = useMemo(() => (data ? navigableFrontier(data.frontier) : []), [data]);
  const pointCount = navPoints.length;
  const safeIdx = clampFrontierIndex(selectedIdx, pointCount);

  // A collateral objective must not keep the fund-capital ROC axis. Mean ROC stays a manual choice.
  // The scrubber index is a position in the navigable list, never a raw pointIndex and never the requested count.
  useEffect(() => {
    applyObjectiveAxes(objective);
    if (!data) return;
    const nav = navigableFrontier(data.frontier);
    const peak = findObjectivePeak(data.frontier, objective);
    const peakIdx = peak ? nav.indexOf(peak) : -1;
    if (peakIdx >= 0) setSelectedIdx(peakIdx);
    else setSelectedIdx((current) => clampFrontierIndex(current, nav.length));
  }, [objective, data]);
  const activePoint: FrontierExplorerPoint | null = pointCount ? navPoints[safeIdx] : null;
  const tailShareKey = activePoint
    ? activePoint.layers.map((layer) => `${layer.programmeId}:${layer.layerId}:${layer.optimalShare}`).join('|')
    : '';
  const tailViewQ = useQuery({
    queryKey: ['optimizer-tail-view', view, tailShareKey, keepInForceHedges],
    enabled: tailBasis === 'OEP' && !!activePoint && activePoint.layers.length > 0,
    queryFn: () =>
      postJson<TailBasisView>('/api/optimizer/tail-view', {
        view,
        includeInForceHedges: keepInForceHedges,
        layers: (activePoint?.layers ?? []).map((layer) => ({
          programmeId: layer.programmeId,
          layerId: layer.layerId,
          share: layer.optimalShare,
        })),
      }),
    staleTime: 60_000,
  });
  const oepReadout = useMemo(() => {
    if (tailBasis !== 'OEP' || !tailViewQ.data) return null;
    const at = (rp: number) =>
      tailViewQ.data?.epCurve.find((point) => Math.abs(point.returnPeriod - rp) < 0.1)?.oepTvar ?? null;
    const profit = tailViewQ.data.expectedProfit;
    const ratio = (rp: number) => {
      const tvar = at(rp);
      return tvar != null && tvar > 1e-9 ? profit / tvar : null;
    };
    return {
      t100: at(100),
      t250: at(250),
      t1000: at(1000),
      r100: ratio(100),
      r250: ratio(250),
      r1000: ratio(1000),
    };
  }, [tailBasis, tailViewQ.data]);

  const activePreset = useMemo(() => detectActivePreset(xKey, yKey), [xKey, yKey]);
  const highlight = objectiveHighlight(objective);
  const collateralObjective = highlight === 'collateral';
  const peakPoint = useMemo(
    () => (data ? findObjectivePeak(data.frontier, objective) : null),
    [data, objective],
  );
  const isAtPeak = !!activePoint && !!peakPoint && activePoint === peakPoint;
  const peakNavIdx = peakPoint ? navPoints.indexOf(peakPoint) : -1;
  const peakDisplay = peakNavIdx >= 0 ? peakNavIdx + 1 : 0;
  const shortfall = data ? frontierShortfallNote(data.frontier.length, pointCount, numPoints) : null;
  const activeFrontierIndex = activePoint && data ? data.frontier.indexOf(activePoint) : -1;

  const applyPreset = (preset: FrontierPreset) => {
    setXKey(preset.xKey);
    setYKey(preset.yKey);
    setShowTangent(preset.defaultTangent);
  };

  // One-click promote selected frontier point into a versioned Portfolio Branch for historical backtesting!
  const forkBranchMut = useMutation({
    mutationFn: async () => {
      if (!activePoint) return null;
      // Aggregate layer shares back to programme signedLine overrides (weighted average by limit)
      const byProg: Record<string, { wLim: number; lim: number; shares: number[] }> = {};
      for (const l of activePoint.layers) {
        if (l.direction !== 'ASSUMED') continue;
        if (!byProg[l.programmeId]) byProg[l.programmeId] = { wLim: 0, lim: 0, shares: [] };
        const baseLim =
          (l as unknown as { limit1xM?: number }).limit1xM ??
          (l.optimalShare > 1e-6 ? l.optimalLimitM / l.optimalShare : 1.0);
        byProg[l.programmeId].wLim += l.optimalShare * baseLim;
        byProg[l.programmeId].lim += baseLim;
        byProg[l.programmeId].shares.push(l.optimalShare);
      }
      const overrides: Record<string, number> = {};
      for (const [pid, acc] of Object.entries(byProg)) {
        const avg = acc.lim > 0 ? acc.wLim / acc.lim : acc.shares[0] ?? 1.0;
        overrides[pid] = Math.min(1.0, Math.max(0.0, Number(avg.toFixed(4))));
      }
      return postJson<{ branchId: string; name: string }>('/api/branches', {
        name: `Frontier #${activePoint.pointIndex + 1} (TVaR ${mark}${activePoint.metrics.tvar250M.toFixed(0)}m / ROC ${activePoint.metrics.meanRocPct}%)`,
        description: `Auto-forked from HiGHS Frontier Explorer (${activePoint.solver})`,
        signedLineOverrides: overrides,
      });
    },
    onSuccess: (br) => {
      if (br) {
        qc.invalidateQueries({ queryKey: ['branches'] });
        setForkedBranchMsg(`Created branch "${br.name}" (${br.branchId}) — open Retro & Forge to backtest across 1990–2025.`);
      }
    },
  });

  // Book lines, including cuts to zero and hedges already held, plus synthetic
  // hedges this point actually buys. The solver vector, the saved snapshot, and
  // fork stay on activePoint.layers.
  const resultLayers = useMemo(
    () => (activePoint ? frontierResultLayers(activePoint.layers) : []),
    [activePoint],
  );

  // Sort layers by deltaShare ascending (biggest cuts on top, biggest upsizes at bottom — matching Analyze Re!)
  const sortedShareRows = useMemo(() => {
    return [...resultLayers].sort((a, b) => a.deltaShare - b.deltaShare);
  }, [resultLayers]);

  const shareValue = (row: (typeof sortedShareRows)[number], column: string) => {
    switch (column) {
      case 'layer':
        return `${row.cedentName} ${row.layerName}`;
      case 'status':
        return row.status;
      case 'share':
        return row.optimalShare;
      case 'delta':
        return row.deltaShare;
      case 'sharpe':
        return activePoint ? getRatioValue(activePoint.metrics, 'returnToStdDev') : null;
      case 'limit':
        return row.optimalLimitM;
      case 'prem':
        return row.optimalPremiumM;
      case 'el':
        return row.optimalElM;
      case 'cotvar':
        return row.coTvar250M;
      case 'tvarpct':
        return row.coTvar250Pct;
      case 'varpct':
        return row.coVar250Pct;
      case 'cedent': {
        const label = shareRowLabel(row);
        return label.structure ? `${label.cedent} ${label.structure}` : label.cedent;
      }
      case 'structLimit':
        return structureLimitM(row);
      case 'xs': {
        const triggerBn = structureIndustryTriggerBn(row);
        if (triggerBn != null) return triggerBn * 1000;
        return structureAttachmentM(row);
      }
      case 'reinst': {
        const terms = structureFromLabel(row.layerName);
        if (terms.reinstatements == null) return null;
        return terms.reinstatements + (terms.reinstatementPct ?? 0) / 1e6;
      }
      default:
        return null;
    }
  };
  const shareTableRows = useMemo(
    () => sortBy(sortedShareRows, shareSort, shareValue),
    [sortedShareRows, shareSort],
  );
  const layerTableRows = useMemo(
    () => sortBy(sortedShareRows, layerSort, shareValue),
    [sortedShareRows, layerSort],
  );

  const maxAbsDelta = useMemo(() => {
    return sortedShareRows.reduce((m, r) => Math.max(m, Math.abs(r.deltaShare)), 0.1);
  }, [sortedShareRows]);

  const addConstraint = (kind: DynamicConstraint['kind']) => {
    const id = `c-${Date.now().toString(36)}`;
    if (kind === 'TVAR') {
      setConstraints((cs) => [
        ...cs,
        { id, kind: 'TVAR', returnPeriod: 500, maxTvarM: 130, regionPerilKey: '', peril: '', region: '', measure: 'TVAR', basis: 'AEP' },
      ]);
    } else if (kind === 'RP_CAP') {
      setConstraints((cs) => [
        ...cs,
        { id, kind: 'RP_CAP', regionPerilKey: 'US-CA-EQ', peril: 'EQ', region: 'US-CA', maxLimitM: 60 },
      ]);
    } else if (kind === 'EL_CAP') {
      setConstraints((cs) => [...cs, { id, kind: 'EL_CAP', maxRatio: 0.35 }]);
    } else if (kind === 'ROC') {
      setConstraints((cs) => [...cs, { id, kind: 'ROC', metric: 'VAR', returnPeriod: 10, minRocPct: 0, basis: 'AEP' }]);
    } else {
      setConstraints((cs) => [...cs, { id, kind: 'CEDENT_CAP', maxLimitM: 85 }]);
    }
  };

  const applyLayerPreset = async (preset: 'band10' | 'band' | 'lockAll') => {
    setPresetBusy(true);
    setPresetError(null);
    const generation = claimCatalogGeneration();
    try {
      const catalog = await fetchJson<OptimizerLayerCatalogItem[]>(
        layersUrl({ view, mode, includedStatuses: customStatuses, businessPlanId }),
      );
      if (generation !== catalogGeneration.current) return;
      const retro = !searchTerm && candidates?.retroCandidate ? [candidates.retroCandidate] : [];
      publishCatalog(generation, catalog);
      rememberHedgeLines(catalog);
      const seen = new Set<string>();
      const targets: OptimizerLayerCatalogItem[] = [];
      for (const layer of [...catalog, ...retro]) {
        if (seen.has(layer.layerKey)) continue;
        seen.add(layer.layerKey);
        if (keepInForceHedges && isInForceHedgeLayer(layer)) continue;
        targets.push(layer);
      }
      const width = preset === 'band10' ? 10 : bandPct;
      setLayerBounds((prev) => {
        const next = { ...prev };
        for (const layer of targets) {
          const cur = clampSharePct(layer.currentShare * 100);
          next[layer.layerKey] =
            preset === 'lockAll'
              ? { minPct: cur, maxPct: cur, locked: true, excluded: false }
              : { ...computeAutoBandBound(layer, width), excluded: false };
        }
        return next;
      });
    } catch (err) {
      if (generation === catalogGeneration.current) {
        abandonCatalog(generation);
        setPresetError(err instanceof Error ? err.message : 'Could not apply bounds to every layer');
      }
    } finally {
      setPresetBusy(false);
    }
  };

  const morePagesThanListed = !!candidates && candidates.matchedProgrammes > candidates.programmeIds.length;
  const resultIsStale =
    !!data?.includedStatuses && !exploreMut.isPending && !sameStatuses(data.includedStatuses, selectedStatuses);

  // Auto-calculated Deployed Capital (read-only): sum of max(0, (limit - premium) * lineShare) for assumed layers
  const currentDeployedCapitalM = useMemo(() => {
    if (data && !resultIsStale) {
      return data.initialPortfolio.deployedCollateralM;
    }
    if (typeof candidates?.universeDeployedCapitalM === 'number') {
      return candidates.universeDeployedCapitalM;
    }
    return Number(
      (candidates?.layers ?? [])
        .reduce((sum, l) => sum + computeLayerDeployedCapitalM(l, l.currentShare), 0)
        .toFixed(2),
    );
  }, [data, resultIsStale, candidates]);

  const isUsdBook = !currency || currency.toUpperCase() === 'USD';
  const fundCapitalInBookM =
    isUsdBook
      ? totalCapital
      : data && !resultIsStale && typeof data.fundCapitalM === 'number'
        ? data.fundCapitalM
        : null;
  const capitalUtilPct =
    fundCapitalInBookM != null && fundCapitalInBookM > 0
      ? (currentDeployedCapitalM / fundCapitalInBookM) * 100
      : 0;
  const capitalHeadroomM = fundCapitalInBookM != null ? fundCapitalInBookM - currentDeployedCapitalM : 0;
  const currentCapitalExceeded = fundCapitalInBookM != null && currentDeployedCapitalM > fundCapitalInBookM + 1e-6;

  // Merge listed page layers (plus retro hedge candidate) with full-portfolio initialLayers (same statuses), preserving 0%-line deals via limit1xM/premium1xM
  const conflictUniverseLayers = useMemo<OptimizerLayerCatalogItem[]>(() => {
    const byKey = new Map<string, OptimizerLayerCatalogItem>();
    if (data && !resultIsStale) {
      for (const l of data.initialLayers) {
        const hedge = isHedgeDirection(l.direction);
        const share = l.currentShare > 1e-6 ? l.currentShare : 0;
        const lim1x =
          typeof l.limit1xM === 'number' && l.limit1xM > 0
            ? l.limit1xM
            : share > 1e-6
              ? l.optimalLimitM / share
              : 0;
        const prem1x =
          typeof l.premium1xM === 'number' && l.premium1xM >= 0
            ? l.premium1xM
            : share > 1e-6
              ? l.optimalPremiumM / share
              : 0;
        const cap1x =
          share > 1e-6 && typeof l.optimalCapitalM === 'number'
            ? l.optimalCapitalM / share
            : hedge
              ? Math.max(0, prem1x)
              : Math.max(0, lim1x - prem1x);
        if (!hedge && lim1x <= 0) continue;
        if (hedge && prem1x <= 0) continue;
        byKey.set(l.layerKey, {
          layerKey: l.layerKey,
          programmeId: l.programmeId,
          layerId: l.layerId,
          cedentName: l.cedentName,
          programmeName: l.programmeName,
          layerName: l.layerName,
          direction: l.direction,
          status: l.status,
          regionPerils: l.regionPerils,
          currentShare: l.currentShare,
          limit1xM: lim1x,
          premium1xM: prem1x,
          capital1xM: cap1x,
          el1xM: share > 1e-6 ? l.optimalElM / share : 0,
          expectedProfit1xM: share > 1e-6 ? l.optimalExpectedProfitM / share : 0,
          rolPct: lim1x > 0 ? (prem1x / lim1x) * 100 : 0,
          defaultMinShare: 0,
          defaultMaxShare: 1.0,
        });
      }
    }
    for (const l of candidates?.layers ?? []) {
      byKey.set(l.layerKey, l);
    }
    for (const l of candidates?.inForceHedgeLayers ?? []) {
      byKey.set(l.layerKey, l);
    }
    for (const l of candidates?.openHedgeLayers ?? []) {
      byKey.set(l.layerKey, l);
    }
    if (candidates?.retroCandidate) {
      byKey.set(candidates.retroCandidate.layerKey, candidates.retroCandidate);
    }
    return [...byKey.values()];
  }, [candidates?.layers, candidates?.inForceHedgeLayers, candidates?.openHedgeLayers, candidates?.retroCandidate, data, resultIsStale]);

  const serverConflictsMatchCurrent =
    !resultIsStale && lastSolvedConstraintSig !== null && lastSolvedConstraintSig === currentConstraintSig;

  const boundsForConflicts = useMemo(
    () => boundsPinnedForSolve(conflictUniverseLayers, layerBounds, keepInForceHedges),
    [conflictUniverseLayers, layerBounds, keepInForceHedges],
  );

  const conflictAnalysis = useMemo(
    () =>
      detectOptimizerConflicts({
        currency,
        layers: conflictUniverseLayers,
        bounds: boundsForConflicts,
        maxSingleCedentLimitM: activeSingleCedentCapM,
        fundCapitalM: fundCapitalInBookM ?? Number.POSITIVE_INFINITY,
        minLineSizeShare: minLine,
        serverConflicts: serverConflictsMatchCurrent ? (data?.conflicts ?? []) : [],
        universeMaxLayerLimit1xM: candidates?.universeMaxLayerLimit1xM,
        universeMaxLayerLabel: candidates?.universeMaxLayerLabel,
        universeMaxCedentLimit1xM: candidates?.universeMaxCedentLimit1xM,
        universeMaxCedentName: candidates?.universeMaxCedentName,
        hasAllUniverseLayers: Boolean(
          (candidates && !morePagesThanListed && !candidates.search) || (data && !resultIsStale),
        ),
      }),
    [
      currency,
      conflictUniverseLayers,
      boundsForConflicts,
      activeSingleCedentCapM,
      fundCapitalInBookM,
      minLine,
      serverConflictsMatchCurrent,
      data?.conflicts,
      resultIsStale,
      candidates,
      morePagesThanListed,
    ],
  );

  const savedRunsQ = useQuery({
    queryKey: ['optimizerSavedRuns'],
    queryFn: () => fetchJson<SavedOptimizerRun[]>('/api/optimizer/runs'),
    staleTime: 15_000,
  });
  const savedRuns = Array.isArray(savedRunsQ.data) ? savedRunsQ.data : [];
  const storedListQ = useQuery({
    queryKey: ['optimizerPortfolios'],
    queryFn: () => fetchJson<StoredPortfolioSummary[]>('/api/optimizer/portfolios'),
    enabled: subTab === 'portfolio',
    staleTime: 15_000,
  });
  const storedList = Array.isArray(storedListQ.data) ? storedListQ.data : [];
  const currentStored = storedList.find((row) => !row.outOfDate);
  const selectedStoredId =
    storedPortfolioId ?? (!activePoint ? (currentStored?.resultId ?? null) : null);
  const storedDetailQ = useQuery({
    queryKey: ['optimizerPortfolio', selectedStoredId],
    queryFn: () => fetchJson<StoredPortfolioDetail>(`/api/optimizer/portfolios/${selectedStoredId}`),
    enabled: subTab === 'portfolio' && !!selectedStoredId,
    staleTime: 60_000,
  });
  const storedPoint =
    storedDetailQ.data && storedDetailQ.data.resultId === selectedStoredId ? storedDetailQ.data.point : null;
  const portfolioPoint = selectedStoredId ? storedPoint : activePoint;
  const portfolioPointNumber = portfolioPoint
    ? portfolioPoint === activePoint
      ? safeIdx + 1
      : portfolioPoint.pointIndex + 1
    : 0;
  const liveInputs = useMemo(
    () => solvedInputsFromCall(optimizerPayload, constraints, portfolioPolicy),
    [optimizerPayload, constraints, portfolioPolicy],
  );
  const solvedInputs = exploreMut.data?.saveInputs ?? null;
  const saveDrifted = solvedInputs != null && !sameSolvedInputs(solvedInputs, liveInputs);
  const savePoint = saveDrifted
    ? (exploreMut.data?.savePoint ?? null)
    : (activePoint ?? exploreMut.data?.savePoint ?? null);
  const portfolioLayers = useMemo(
    () => (portfolioPoint ? frontierResultLayers(portfolioPoint.layers) : []),
    [portfolioPoint],
  );
  const portfolioSorted = useMemo(
    () => [...portfolioLayers].sort((a, b) => a.deltaShare - b.deltaShare),
    [portfolioLayers],
  );
  const portfolioLayerRows = useMemo(
    () => sortBy(portfolioSorted, layerSort, shareValue),
    [portfolioSorted, layerSort],
  );
  const portfolioContributions = useMemo(() => {
    if (!portfolioPoint) return [];
    return portfolioPoint.returnPeriodContributions.map((row) => ({
      ...row,
      byLayer: frontierResultByLayer(portfolioPoint.layers, row.byLayer),
    }));
  }, [portfolioPoint]);
  const portfolioMaxAbsDelta = useMemo(
    () => portfolioSorted.reduce((max, row) => Math.max(max, Math.abs(row.deltaShare)), 0.1),
    [portfolioSorted],
  );

  const saveRunMut = useMutation({
    mutationFn: (label: string) => {
      if (!savePoint || !solvedInputs) throw new Error('Run Frontier Explorer before saving a point');
      return postJson<SavedOptimizerRun>('/api/optimizer/runs', {
        ...buildSavedRunBody({
          label,
          ...solvedInputs,
          point: savePoint,
        }),
        clientRequestId: newSaveRequestId(),
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['optimizerSavedRuns'] });
    },
  });

  const deleteRunMut = useMutation({
    mutationFn: (runId: string) => fetchJson<SavedOptimizerRun>(`/api/optimizer/runs/${runId}`, { method: 'DELETE' }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['optimizerSavedRuns'] });
    },
  });

  return (
    <BookCurrency.Provider value={currency}>
    <>
      <div className="card kraken-optimizer">
        <div className="card-title optimizer-titlebar">
          <div className="optimizer-title">
            <span>Frontier Explorer</span>
            <span className="badge">HiGHS LP / MILP</span>
          </div>
          <div className="optimizer-flow">
            <div className="tab-rail" role="group" aria-label="Optimizer steps">
              <button
                type="button"
                aria-label="1. Optimization Config"
                className={`tab ${subTab === 'config' ? 'active' : ''}`}
                onClick={() => setSubTab('config')}
              >
                Config
              </button>
              <button
                type="button"
                aria-label="2. Results Dashboard"
                className={`tab ${subTab === 'results' ? 'active' : ''}`}
                onClick={() => setSubTab('results')}
              >
                Results
              </button>
              <button
                type="button"
                aria-label="3. Portfolio Dashboard"
                className={`tab ${subTab === 'portfolio' ? 'active' : ''}`}
                onClick={() => setSubTab('portfolio')}
              >
                Portfolio
              </button>
            </div>
            <button
              type="button"
              className="btn"
              onClick={() => {
                exploreMut.mutate();
                if (subTab === 'config') setSubTab('results');
              }}
              disabled={exploreMut.isPending}
            >
              {exploreMut.isPending ? 'Solving Frontier…' : 'Run Frontier Explorer'}
            </button>
          </div>
          <button
            type="button"
            className={`method-side${subTab === 'method' ? ' active' : ''}`}
            onClick={() => setSubTab('method')}
          >
            Method
          </button>
        </div>

        {(exploreMut.error || forkBranchMut.error) && (
          <div className="error-banner" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
            <span>{String(((exploreMut.error ?? forkBranchMut.error) as Error).message)}</span>
            {exploreMut.error && (
              <button type="button" className="btn btn-ghost" onClick={() => exploreMut.mutate()}>
                Retry
              </button>
            )}
          </div>
        )}

        {forkedBranchMsg && (
          <div className="success-banner">
            {forkedBranchMsg}
          </div>
        )}

        {/* ══════════════════ TAB 1: OPTIMIZATION CONFIG ══════════════════ */}
        {subTab === 'config' && (
          <div className="grid-2">
            {/* Left: Objectives & Dynamic Constraints */}
            <div>
              <div
                className="panel" style={{ marginBottom: 12 }}
              >
                <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 10 }}>
                  Objectives & Solver Settings
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)', gridColumn: '1 / -1' }}>
                    Primary objective
                    <select
                      aria-label="Primary objective"
                      value={objectiveKind}
                      onChange={(e) => setObjectiveKind(e.target.value as WorkbenchObjective)}
                      style={{ width: '100%', marginTop: 4 }}
                    >
                      <option value="RETURN">Max expected return</option>
                      <option value="TAIL">Best return per unit of tail</option>
                      <option value="COLLATERAL">Return on trust collateral</option>
                      <option value="SHARPE">Sharpe ratio</option>
                    </select>
                    <span className="objective-definition" data-testid="objective-definition">
                      {objectiveDefinition(objective)}
                    </span>
                  </label>
                  {objectiveKind === 'TAIL' && (
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Tail return period
                      <select
                        aria-label="Tail return period"
                        value={tailReturnPeriod}
                        onChange={(e) => setTailReturnPeriod(Number(e.target.value) as TailReturnPeriod)}
                        style={{ width: '100%', marginTop: 4 }}
                      >
                        {TAIL_RETURN_PERIODS.map((period) => (
                          <option key={period} value={period}>
                            1-in-{period}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Horizon Mode
                    <select
                      value={mode}
                      disabled={Boolean(businessPlanId)}
                      title={
                        businessPlanId
                          ? 'Horizon Mode applies to the Live Book only; the selected Business Plan defines the deal universe.'
                          : 'Forward-Looking Planning widens Live Book statuses to include pipeline deals at stored terms; Current Portfolio includes Quoted, Firm Order & Bound.'
                      }
                      onChange={(e) => {
                        const next = e.target.value as OptimizerMode;
                        setMode(next);
                        // A selection that is exactly the new mode's defaults means "defaults" again.
                        if (customStatuses && sameStatuses(customStatuses, defaultStatusesForMode(next))) {
                          setCustomStatuses(null);
                        }
                        setOffset(0);
                      }}
                      style={{ width: '100%', marginTop: 4 }}
                    >
                      <option value="FORWARD_PLANNING">{MODE_LABELS.FORWARD_PLANNING}</option>
                      <option value="CURRENT">{MODE_LABELS.CURRENT}</option>
                    </select>
                  </label>
                  {savedBusinessPlans.length > 0 && (
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Book Source
                      <select
                        aria-label="Book Source"
                        value={businessPlanId ?? ''}
                        onChange={(e) => {
                          setBusinessPlanId(e.target.value || null);
                          setOffset(0);
                        }}
                        style={{ width: '100%', marginTop: 4 }}
                      >
                        <option value="">Live Book</option>
                        {savedBusinessPlans.map((bp) => (
                          <option key={bp.planId} value={bp.planId}>
                            {bp.name} ({bp.targetDate})
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <label style={{ fontSize: 11, color: 'var(--text-muted)', gridColumn: '1 / -1' }}>
                    Tail basis
                    <select
                      aria-label="Tail basis"
                      data-testid="tail-basis"
                      value={tailBasis}
                      onChange={(e) => setTailBasis(e.target.value as 'AEP' | 'OEP')}
                      style={{ width: '100%', marginTop: 4 }}
                    >
                      <option value="AEP">AEP — full-year total (solver)</option>
                      <option value="OEP">OEP — largest event in the year (view)</option>
                    </select>
                    <span className="objective-definition" data-testid="tail-basis-note">
                      The solver optimizes the aggregate tail. Occurrence reads the same shares and does not re-solve.
                    </span>
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    View of Risk
                    <select
                      value={view}
                      onChange={(e) => {
                        setView(e.target.value as any);
                        setOffset(0);
                      }}
                      style={{ width: '100%', marginTop: 4 }}
                    >
                      <option value="ADJUSTED">ADJUSTED (House Uplifts)</option>
                      <option value="UNADJUSTED">UNADJUSTED (Raw Model)</option>
                    </select>
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Fund Capital ($M)
                    <input
                      type="number"
                      min={1}
                      value={totalCapital}
                      onChange={(e) => setTotalCapital(Number(e.target.value))}
                      style={{ width: '100%', marginTop: 4 }}
                    />
                    {mark !== '$' && (
                      <span className="objective-definition" data-testid="fund-capital-currency-note">
                        Entered in USD ($M), matching Portfolio and Planning, and converted to {currency} at the active FX rate.
                      </span>
                    )}
                  </label>
                  <div
                    className={`capital-readonly-box${currentCapitalExceeded ? ' exceeded' : ''}`}
                    data-testid="optimizer-deployed-capital-readonly"
                    title="Trust collateral for this optimizer book, hedges included. Assumed: max(0, limit − premium) × line. Hedge: premium × line. This is not the bound portfolio's deployed capital."
                  >
                    <div className="capital-readonly-label">
                      Trust collateral, hedges included
                      <span className={`capital-util-pill${currentCapitalExceeded ? ' exceeded' : ''}`}>
                        {fmtPct(capitalUtilPct, 1)} of fund
                      </span>
                    </div>
                    <div className="capital-readonly-val">
                      {fmtMoneyM(currentDeployedCapitalM, 2)}
                      <span className="capital-readonly-sub">
                        {currentCapitalExceeded
                          ? `Over by ${fmtMoneyM(Math.abs(capitalHeadroomM), 1)}`
                          : `${fmtMoneyM(capitalHeadroomM, 1)} headroom`}
                      </span>
                    </div>
                    <div className="capital-readonly-formula">
                      {typeof candidates?.universeDeployedCapitalM === 'number' || (data && !resultIsStale)
                        ? 'Optimizer book, hedges included. Assumed: max(0, limit − premium) × line. Hedge: premium × line. Not the bound portfolio.'
                        : 'Listed layers only. This is not the full optimizer book.'}
                    </div>
                    <div className="constraint-row-baseline" style={{ marginTop: 6 }}>
                      <ConstraintBaselineChip ev={baselineEvals.fund_capital} />
                      {baselineQ.data && (
                        <span className="deal-sub" style={{ alignSelf: 'center' }}>
                          Return on collateral{' '}
                          {fmtPct(
                            baselineQ.data.returnOnCollateralPct ??
                              returnOnCollateralPct(
                                baselineQ.data.expectedProfitM ?? 0,
                                baselineQ.data.deployedCapitalM,
                              ),
                            1,
                          )}
                          {' · '}
                          Return on fund {fmtPct(baselineQ.data.meanRocPct, 1)}
                        </span>
                      )}
                    </div>
                  </div>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Min Line Share % (MILP &gt; 0)
                    <input
                      type="number"
                      step="5"
                      min="0"
                      max="100"
                      value={Number((minLine * 100).toFixed(1))}
                      onChange={(e) => setMinLine(clampSharePct(Number(e.target.value)) / 100)}
                      style={{ width: '100%', marginTop: 4 }}
                    />
                  </label>
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    Frontier Points ({numPoints})
                    <input
                      type="range"
                      min={6}
                      max={18}
                      value={numPoints}
                      onChange={(e) => setNumPoints(Number(e.target.value))}
                      style={{ width: '100%', marginTop: 6 }}
                    />
                  </label>
                  <label
                    style={{ fontSize: 11, color: 'var(--text-muted)' }}
                    title="One-off gross collateral yield for this run. It is not saved to Settings."
                  >
                    <input
                      type="checkbox"
                      checked={yieldOverride}
                      onChange={(e) => setYieldOverride(e.target.checked)}
                    />
                    One-off yield override (%) — not saved
                    <input
                      type="number"
                      aria-label="One-off collateral yield percent"
                      min={0}
                      max={20}
                      step={0.25}
                      disabled={!yieldOverride}
                      value={collateralYieldPct}
                      onChange={(e) => {
                        const v = e.target.value === '' ? 0 : Number(e.target.value);
                        setCollateralYieldPct(Number.isFinite(v) ? Math.min(20, Math.max(0, v)) : 0);
                      }}
                      style={{ width: '100%', marginTop: 4 }}
                    />
                  </label>
                </div>

                <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center', marginTop: 8 }}>
                  <label
                    style={{ fontSize: 11, color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: 6 }}
                    title="Off (recommended): Exact Active-Set CVaR auto-scales to 12,000 tail scenarios on 8-CPU Modal with 4-pass enrichment (mathematically identical to full 100k CVaR, much faster). On: loads every positive-loss trial directly into HiGHS."
                  >
                    <input
                      type="checkbox"
                      data-testid="use-all-scenarios-toggle"
                      checked={useAllScenarios}
                      onChange={(e) => setUseAllScenarios(e.target.checked)}
                    />
                    Solve on all positive-loss scenarios (disable active-set reduction)
                  </label>
                </div>

                {currentCapitalExceeded && (
                  <div className="warning-banner" role="alert" style={{ marginTop: 10, marginBottom: 0 }} data-testid="optimizer-capital-warning">
                    <strong>Current Deployed Capital exceeds Fund Capital:</strong> Initial book deploys{' '}
                    <b>{fmtMoneyM(currentDeployedCapitalM, 2)}</b> against <b>{fmtMoneyM(fundCapitalInBookM ?? totalCapital, 2)}</b> Fund
                    Capital ({fmtPct(capitalUtilPct, 1)} utilization; over by{' '}
                    <b>{fmtMoneyM(Math.abs(capitalHeadroomM), 2)}</b>). The optimizer will scale down lines to stay
                    within Fund Capital unless layer min/locked bounds prevent it.
                  </div>
                )}

                <div
                  style={{
                    display: 'flex',
                    gap: 12,
                    flexWrap: 'wrap',
                    alignItems: 'center',
                    marginTop: 12,
                    paddingTop: 10,
                    borderTop: '1px solid var(--surface-3)',
                  }}
                >
                  <label
                    style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}
                    title="Bound hedges stay at their current line in the frontier, and hedge ideas are sized on what they leave. Untick to let the optimizer drop or resize them."
                  >
                    <input
                      type="checkbox"
                      checked={keepInForceHedges}
                      onChange={(e) => setKeepInForceHedges(e.target.checked)}
                    />
                    Keep in-force hedges in the portfolio
                  </label>
                  <label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}>
                    <input
                      type="checkbox"
                      data-testid="joint-retro-toggle"
                      checked={suggestRetro}
                      onChange={(e) => {
                        const on = e.target.checked;
                        if (on) void fetchRetroCurves().then(setRetroCurves).catch(() => undefined);
                        setSuggestRetro(on);
                        setAppliedRetroResult(null);
                      }}
                    />
                    Optimize retro hedges with the frontier
                  </label>
                  {suggestRetro && (
                    <>
                      <span className="deal-sub">
                        Agg XL and Cat XL covers priced off your retro market curves are optimized jointly with your inwards lines on every frontier point
                        {keepInForceHedges ? ', net of in-force hedges' : ''}. Run Frontier Explorer to see each point&apos;s stack and add it to the book.
                      </span>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Snapshot date
                        <input
                          type="date"
                          aria-label="UNL snapshot date"
                          value={retroAsOf}
                          onChange={(e) => setRetroAsOf(e.target.value)}
                          style={{ marginLeft: 4 }}
                        />
                      </label>
                      <label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}>
                        <input type="checkbox" checked={buyAggXl} onChange={(e) => setBuyAggXl(e.target.checked)} />
                        Aggregate XL
                      </label>
                      <label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}>
                        <input type="checkbox" checked={buyCatXl} onChange={(e) => setBuyCatXl(e.target.checked)} />
                        Catastrophe XL
                      </label>
                      <label
                        style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}
                        title="Co-optimize a whole-account proportional Quota Share / Sidecar cession linearly alongside inwards lines."
                      >
                        <input
                          type="checkbox"
                          checked={includeRetroQuotaShare}
                          onChange={(e) => setIncludeRetroQuotaShare(e.target.checked)}
                        />
                        Quota Share / Sidecar
                      </label>
                      {includeRetroQuotaShare && (
                        <>
                          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                            QS Max Cession %
                            <input
                              type="number"
                              aria-label="Quota share max cession percent"
                              min={1}
                              max={90}
                              step={5}
                              value={retroQsMaxCessionPct}
                              onChange={(e) => {
                                const v = e.target.value === '' ? 25 : Number(e.target.value);
                                setRetroQsMaxCessionPct(Number.isFinite(v) ? Math.min(90, Math.max(1, v)) : 25);
                              }}
                              style={{ width: 56, marginLeft: 4 }}
                            />
                          </label>
                          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                            QS Comm %
                            <input
                              type="number"
                              aria-label="Quota share ceding commission percent"
                              min={0}
                              max={60}
                              step={1}
                              value={retroQsCedingCommissionPct}
                              onChange={(e) => {
                                const v = e.target.value === '' ? 25 : Number(e.target.value);
                                setRetroQsCedingCommissionPct(Number.isFinite(v) ? Math.min(60, Math.max(0, v)) : 25);
                              }}
                              style={{ width: 56, marginLeft: 4 }}
                            />
                          </label>
                        </>
                      )}
                      <label
                        style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}
                        title="Co-optimize 5 peril-specific industry-index binary ILWs (FL WS, TX WS, CA EQ, EU WS, JP EQ) as exact linear variables on the 100k YELT."
                      >
                        <input
                          type="checkbox"
                          checked={includeRetroMultiPerilIlw}
                          onChange={(e) => setIncludeRetroMultiPerilIlw(e.target.checked)}
                        />
                        Multi-Peril ILWs
                      </label>
                      <label
                        style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}
                        title="Co-optimize peril-carved UNL retro covers (US Wind, US Quake, EU Wind, Japan Cat) priced on each peril bucket's assumed losses."
                      >
                        <input
                          type="checkbox"
                          checked={includeRetroPerilUnl}
                          onChange={(e) => setIncludeRetroPerilUnl(e.target.checked)}
                        />
                        Peril-Carved UNL Retro
                      </label>
                      <label
                        style={{ fontSize: 11, color: 'var(--text-muted)' }}
                        title="Share of rated/collateralized UNL retro limit credited toward reducing net deployed collateral (0% = fully collateralized trust, >0% = rated carrier credit)."
                      >
                        Retro Collateral Credit %
                        <input
                          type="number"
                          aria-label="Retro collateral credit percent"
                          min={0}
                          max={100}
                          step={5}
                          value={retroCollateralCreditPct}
                          onChange={(e) => {
                            const v = e.target.value === '' ? 0 : Number(e.target.value);
                            setRetroCollateralCreditPct(Number.isFinite(v) ? Math.min(100, Math.max(0, v)) : 0);
                          }}
                          style={{ width: 56, marginLeft: 4 }}
                        />
                      </label>
                      <label
                        style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}
                        title="Off: covers that share a band can both be bought, as long as their lines add to at most 100%. On: two covers of the same type cannot share a band. The next layer attaches where the one below exhausts. A cover that is bought is at least the minimum line next to this box, or it is not bought."
                      >
                        <input
                          type="checkbox"
                          data-testid="retro-stack-toggle"
                          checked={stackRetroLayers}
                          onChange={(e) => setStackRetroLayers(e.target.checked)}
                        />
                        Stack retro in a non-overlapping tower
                      </label>
                      <label
                        style={{ fontSize: 11, color: 'var(--text-muted)' }}
                        title="A retro cover is not bought, or it is at least this share of the layer. Inwards lines and these covers are chosen in one solve. 0 allows any share."
                      >
                        Min line on a bought cover %
                        <input
                          type="number"
                          aria-label="Min line on a bought cover"
                          min={0}
                          max={100}
                          step={5}
                          value={Number((minRetroLineShare * 100).toFixed(1))}
                          onChange={(e) => {
                            const next = e.target.value === '' ? 0 : Number(e.target.value);
                            const pct = Number.isFinite(next) ? Math.min(100, Math.max(0, next)) : 50;
                            setMinRetroLineShare(pct / 100);
                          }}
                          title={`${Number((minRetroLineShare * 100).toFixed(1))}% of the layer`}
                          style={{ width: 88, marginLeft: 4, boxSizing: 'border-box' }}
                        />
                      </label>
                      {buyCatXl && (
                        <>
                          <label
                            style={{ fontSize: 11, color: 'var(--text-muted)' }}
                            title="How many times the occurrence limit can be paid again. One means at most two limits in a year. Zero means one limit for the year."
                          >
                            Reinstatements
                            <input
                              type="number"
                              aria-label="Cat XL reinstatements"
                              min={0}
                              max={20}
                              step={1}
                              value={catXlReinstatements}
                              onChange={(e) => {
                                const next = e.target.value === '' ? 1 : Number(e.target.value);
                                setCatXlReinstatements(Number.isFinite(next) ? Math.min(20, Math.max(0, next)) : 1);
                              }}
                              style={{ width: 52, marginLeft: 4 }}
                            />
                          </label>
                          <label
                            style={{ fontSize: 11, color: 'var(--text-muted)' }}
                            title="Additional premium as a percent of the original premium, charged pro rata on the limit that is reinstated."
                          >
                            Reinstatement %
                            <input
                              type="number"
                              aria-label="Cat XL reinstatement percent"
                              min={0}
                              max={500}
                              step={1}
                              value={catXlReinstatementPct}
                              onChange={(e) => {
                                const next = e.target.value === '' ? 100 : Number(e.target.value);
                                setCatXlReinstatementPct(Number.isFinite(next) ? Math.min(500, Math.max(0, next)) : 100);
                              }}
                              style={{ width: 58, marginLeft: 4 }}
                            />
                          </label>
                        </>
                      )}
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Min spend {unitM}
                        <input
                          type="number"
                          min={0}
                          value={minRetroPremium ?? ''}
                          placeholder="0"
                          onChange={(e) => setMinRetroPremium(e.target.value === '' ? null : Number(e.target.value))}
                          style={{ width: 64, marginLeft: 4 }}
                        />
                      </label>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Max spend {unitM}
                        <input
                          type="number"
                          min={0}
                          value={maxRetroPremium ?? ''}
                          onChange={(e) => setMaxRetroPremium(e.target.value === '' ? null : Number(e.target.value))}
                          style={{ width: 64, marginLeft: 4 }}
                        />
                      </label>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Min layers
                        <input
                          type="number"
                          min={0}
                          max={12}
                          value={minRetroLayers ?? ''}
                          placeholder="0"
                          onChange={(e) => setMinRetroLayers(e.target.value === '' ? null : Number(e.target.value))}
                          style={{ width: 52, marginLeft: 4 }}
                        />
                      </label>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Max layers
                        <input
                          type="number"
                          min={0}
                          max={12}
                          value={maxRetroLayers ?? ''}
                          onChange={(e) => setMaxRetroLayers(e.target.value === '' ? null : Number(e.target.value))}
                          style={{ width: 52, marginLeft: 4 }}
                        />
                      </label>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Min ROL %
                        <input
                          type="number"
                          min={0}
                          value={minRetroRol ?? ''}
                          onChange={(e) => setMinRetroRol(e.target.value === '' ? null : Number(e.target.value))}
                          style={{ width: 58, marginLeft: 4 }}
                        />
                      </label>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Max ROL %
                        <input
                          type="number"
                          min={0}
                          value={maxRetroRol ?? ''}
                          onChange={(e) => setMaxRetroRol(e.target.value === '' ? null : Number(e.target.value))}
                          style={{ width: 58, marginLeft: 4 }}
                        />
                      </label>
                      <label
                        style={{ fontSize: 11, color: 'var(--text-muted)' }}
                        title="Reference cost of capital for comparing retro net cost against 1-in-250 TVaR relief."
                      >
                        Cost of capital %
                        <input
                          type="number"
                          min={0}
                          max={100}
                          value={retroCostOfCapital}
                          onChange={(e) => {
                            const next = Number(e.target.value);
                            setRetroCostOfCapital(Number.isFinite(next) ? Math.min(100, Math.max(0, next)) : 10);
                          }}
                          style={{ width: 52, marginLeft: 4 }}
                        />
                      </label>
                    </>
                  )}
                </div>
              </div>

              {/* Dynamic Constraints Builder */}
              <div className="panel">
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    gap: 6,
                    marginBottom: 10,
                  }}
                >
                  <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
                    Dynamic Portfolio Constraints ({constraints.length})
                  </span>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <button className="btn btn-ghost" onClick={() => addConstraint('TVAR')}>
                      + TVaR Cap
                    </button>
                    <button className="btn btn-ghost" onClick={() => addConstraint('RP_CAP')}>
                      + Region-Peril Cap
                    </button>
                    <button className="btn btn-ghost" onClick={() => addConstraint('EL_CAP')}>
                      + EL / Capital
                    </button>
                    <button className="btn btn-ghost" onClick={() => addConstraint('CEDENT_CAP')}>
                      + Single Cedent
                    </button>
                    <button className="btn btn-ghost" onClick={() => addConstraint('ROC')}>
                      + Return on Capital
                    </button>
                  </div>
                </div>

              <details
                className="panel portfolio-policy-panel"
                style={{ marginBottom: 12 }}
                open={portfolioPolicyOpen}
                onToggle={(e) => setPortfolioPolicyOpen((e.target as HTMLDetailsElement).open)}
              >
                <summary>Cat Portfolio Policy &amp; Layer Quality Floors</summary>
                <div className="portfolio-policy-grid">
                  {(
                    [
                      {
                        key: 'maxSingleLayerLimitM' as const,
                        label: `Max single layer limit (${unitM})`,
                        evalKey: 'single_layer_limit',
                        step: 1,
                      },
                      {
                        key: 'maxSingleLayerCapitalPct' as const,
                        label: 'Max single layer % of capital',
                        evalKey: 'single_layer_capital_pct',
                        step: 1,
                      },
                      {
                        key: 'maxAggregateSharePct' as const,
                        label: 'Max aggregate mix (% limit)',
                        evalKey: 'max_agg_share',
                        step: 1,
                      },
                      {
                        key: 'maxOccurrenceSharePct' as const,
                        label: 'Max occurrence mix (% limit)',
                        evalKey: 'max_occ_share',
                        step: 1,
                      },
                      {
                        key: 'minLayerRolPct' as const,
                        label: 'Min layer ROL (%)',
                        evalKey: 'min_layer_rol',
                        step: 0.5,
                      },
                      {
                        key: 'minLayerAdequacyMultiple' as const,
                        label: 'Min adequacy (×)',
                        evalKey: 'min_layer_adequacy',
                        step: 0.05,
                      },
                      {
                        key: 'minLayerStandaloneRocPct' as const,
                        label: 'Min standalone RoC (%)',
                        evalKey: 'min_layer_standalone_roc',
                        step: 0.5,
                      },
                      {
                        key: 'minAttachmentM' as const,
                        label: `Min attachment (${unitM})`,
                        evalKey: 'min_attachment',
                        step: 1,
                      },
                      {
                        key: 'maxAttachmentM' as const,
                        label: `Max attachment (${unitM})`,
                        evalKey: 'max_attachment',
                        step: 1,
                      },
                    ] as const
                  ).map((field) => (
                    <label key={field.key} style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      {field.label}
                      <input
                        type="number"
                        step={field.step}
                        min={0}
                        value={portfolioPolicy[field.key] ?? ''}
                        placeholder="off"
                        onChange={(e) => {
                          const raw = e.target.value;
                          const val = raw === '' ? null : Number(raw);
                          setPortfolioPolicy((p) => ({
                            ...p,
                            [field.key]: Number.isFinite(val) ? val : null,
                          }));
                        }}
                        style={{ width: '100%', marginTop: 4 }}
                      />
                      <div className="constraint-row-baseline">
                        <ConstraintBaselineChip
                          ev={portfolioPolicy[field.key] != null ? baselineEvals[field.evalKey] : undefined}
                          compact
                        />
                      </div>
                    </label>
                  ))}
                </div>
              </details>

                {conflictAnalysis.conflicts.length > 0 && (
                  <div
                    className={`conflict-banner ${conflictAnalysis.hasBlockingError ? 'error' : 'warning'}`}
                    role="alert"
                    data-testid="optimizer-conflict-banner"
                  >
                    <div className="conflict-banner-title">
                      {conflictAnalysis.hasBlockingError
                        ? `Constraint Conflict Detected (${conflictAnalysis.conflicts.filter((c) => c.severity === 'ERROR').length} infeasible)`
                        : `Constraint Warning (${conflictAnalysis.conflicts.length})`}
                    </div>
                    <ul className="conflict-list">
                      {conflictAnalysis.conflicts.map((c, i) => (
                        <li key={`${c.kind}-${c.cedentName ?? 'all'}-${i}`}>
                          <span className={`conflict-tag ${c.severity === 'ERROR' ? 'error' : 'warning'}`}>
                            {c.severity === 'ERROR' ? 'CONFLICT' : 'WARNING'}
                          </span>{' '}
                          {c.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {constraints.length === 0 ? (
                  <div style={{ color: 'var(--text-faint)', fontSize: 12 }}>
                    No extra constraints. Deployed capital still has to stay within fund capital.
                  </div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {constraints.map((c, idx) => (
                      <div
                        key={c.id}
                        style={{
                          display: 'flex',
                          gap: 8,
                          flexWrap: 'wrap',
                          alignItems: 'center',
                          background: 'var(--surface)',
                          border: '1px solid var(--border-strong)',
                          borderRadius: 6,
                          padding: '7px 10px',
                        }}
                      >
                        <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--accent)', minWidth: 96 }}>
                          {c.kind === 'TVAR'
                            ? 'Tail VaR'
                            : c.kind === 'RP_CAP'
                              ? 'Region-Peril'
                              : c.kind === 'EL_CAP'
                                ? 'EL / Capital'
                                : c.kind === 'ROC'
                                  ? 'Return on Cap'
                                  : 'Single Cedent'}
                        </span>

                        {c.kind === 'TVAR' && (
                          <>
                            <select
                              aria-label={`TVaR return period ${idx + 1}`}
                              value={c.returnPeriod}
                              onChange={(e) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) => (i === idx && x.kind === 'TVAR' ? { ...x, returnPeriod: Number(e.target.value) } : x)),
                                )
                              }
                            >
                              {[50, 100, 200, 250, 500, 1000].map((rp) => (
                                <option key={rp} value={rp}>
                                  1-in-{rp}
                                </option>
                              ))}
                            </select>
                            <select
                              aria-label={`Constraint tail measure ${idx + 1}`}
                              value={c.measure}
                              onChange={(e) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) =>
                                    i === idx && x.kind === 'TVAR' ? { ...x, measure: e.target.value as TailMeasure } : x,
                                  ),
                                )
                              }
                            >
                              <option value="TVAR">TVaR</option>
                              <option value="VAR">VaR</option>
                            </select>
                            <select
                              aria-label={`Constraint tail basis ${idx + 1}`}
                              value={c.basis}
                              onChange={(e) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) =>
                                    i === idx && x.kind === 'TVAR' ? { ...x, basis: e.target.value as TailBasis } : x,
                                  ),
                                )
                              }
                            >
                              <option value="AEP">AEP — full-year total</option>
                              <option value="OEP">OEP — sum of layer largest events</option>
                            </select>
                            <span data-testid={`constraint-tail-label-${idx}`} style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                              {tailConstraintLabel(c.measure, c.basis)}
                            </span>
                            <ScopeSelects
                              idx={idx}
                              peril={c.peril}
                              region={c.region}
                              perilEmpty="All perils"
                              regionEmpty="All regions"
                              onPeril={(code) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) =>
                                    i === idx && x.kind === 'TVAR'
                                      ? { ...x, peril: code, regionPerilKey: scopeKey(code, x.region) }
                                      : x,
                                  ),
                                )
                              }
                              onRegion={(code) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) =>
                                    i === idx && x.kind === 'TVAR'
                                      ? { ...x, region: code, regionPerilKey: scopeKey(x.peril, code) }
                                      : x,
                                  ),
                                )
                              }
                            />
                            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                              Max {unitM}
                              <input
                                type="number"
                                aria-label={`Max 1-in-${c.returnPeriod} TVaR ${unitM}`}
                                value={c.maxTvarM}
                                onChange={(e) =>
                                  setConstraints((cs) =>
                                    cs.map((x, i) => (i === idx && x.kind === 'TVAR' ? { ...x, maxTvarM: Number(e.target.value) } : x)),
                                  )
                                }
                                style={{ width: 70, marginLeft: 4 }}
                              />
                            </label>
                          </>
                        )}

                        {c.kind === 'RP_CAP' && (
                          <>
                            <ScopeSelects
                              idx={idx}
                              peril={c.peril}
                              region={c.region}
                              perilEmpty="Any peril"
                              regionEmpty="Whole peril"
                              onPeril={(code) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) =>
                                    i === idx && x.kind === 'RP_CAP'
                                      ? { ...x, peril: code, regionPerilKey: scopeKey(code, x.region) }
                                      : x,
                                  ),
                                )
                              }
                              onRegion={(code) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) =>
                                    i === idx && x.kind === 'RP_CAP'
                                      ? { ...x, region: code, regionPerilKey: scopeKey(x.peril, code) }
                                      : x,
                                  ),
                                )
                              }
                            />
                            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                              Max Limit {unitM}
                              <input
                                type="number"
                                value={c.maxLimitM}
                                onChange={(e) =>
                                  setConstraints((cs) =>
                                    cs.map((x, i) => (i === idx && x.kind === 'RP_CAP' ? { ...x, maxLimitM: Number(e.target.value) } : x)),
                                  )
                                }
                                style={{ width: 70, marginLeft: 4 }}
                              />
                            </label>
                          </>
                        )}

                        {c.kind === 'EL_CAP' && (
                          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                            Max Ratio
                            <input
                              type="number"
                              step="0.05"
                              value={c.maxRatio}
                              onChange={(e) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) => (i === idx && x.kind === 'EL_CAP' ? { ...x, maxRatio: Number(e.target.value) } : x)),
                                )
                              }
                              style={{ width: 70, marginLeft: 4 }}
                            />
                          </label>
                        )}

                        {c.kind === 'CEDENT_CAP' && (
                          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                            Max Limit {unitM}
                            <input
                              type="number"
                              value={c.maxLimitM}
                              onChange={(e) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) => (i === idx && x.kind === 'CEDENT_CAP' ? { ...x, maxLimitM: Number(e.target.value) } : x)),
                                )
                              }
                              style={{ width: 70, marginLeft: 4 }}
                            />
                          </label>
                        )}

                        {c.kind === 'ROC' && (
                          <>
                            <select
                              value={c.metric}
                              onChange={(e) =>
                                setConstraints((cs) =>
                                  cs.map((x, i) =>
                                    i === idx && x.kind === 'ROC'
                                      ? {
                                          ...x,
                                          metric: e.target.value as RocMetricType,
                                          returnPeriod: e.target.value === 'EXPECTED' ? null : x.returnPeriod ?? 10,
                                        }
                                      : x,
                                  ),
                                )
                              }
                            >
                              <option value="VAR">VaR RoC</option>
                              <option value="TVAR">TVaR RoC</option>
                              <option value="EXPECTED">Mean RoC</option>
                            </select>
                            {c.metric !== 'EXPECTED' && (
                              <>
                              <select
                                aria-label={`Constraint tail basis ${idx + 1}`}
                                value={c.basis}
                                onChange={(e) =>
                                  setConstraints((cs) =>
                                    cs.map((x, i) =>
                                      i === idx && x.kind === 'ROC' ? { ...x, basis: e.target.value as TailBasis } : x,
                                    ),
                                  )
                                }
                              >
                                <option value="AEP">AEP — full-year total</option>
                                <option value="OEP">OEP — sum of layer largest events</option>
                              </select>
                              <span data-testid={`constraint-tail-label-${idx}`} style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                                {tailConstraintLabel(c.metric === 'VAR' ? 'VAR' : 'TVAR', c.basis)}
                              </span>
                              <select
                                value={c.returnPeriod ?? 10}
                                onChange={(e) =>
                                  setConstraints((cs) =>
                                    cs.map((x, i) =>
                                      i === idx && x.kind === 'ROC' ? { ...x, returnPeriod: Number(e.target.value) } : x,
                                    ),
                                  )
                                }
                              >
                                {ROC_RETURN_PERIODS.map((rp) => (
                                  <option key={rp} value={rp}>
                                    1-in-{rp}
                                  </option>
                                ))}
                              </select>
                              </>
                            )}
                            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                              Min RoC %
                              <input
                                type="number"
                                step="0.5"
                                value={c.minRocPct}
                                onChange={(e) =>
                                  setConstraints((cs) =>
                                    cs.map((x, i) => (i === idx && x.kind === 'ROC' ? { ...x, minRocPct: Number(e.target.value) } : x)),
                                  )
                                }
                                style={{ width: 70, marginLeft: 4 }}
                              />
                            </label>
                          </>
                        )}

                        <div className="constraint-row-baseline">
                          {c.kind === 'TVAR' && isPortfolioTvarRow(c) && (
                            <ConstraintBaselineChip
                              ev={baselineEvals[c.returnPeriod === 100 ? 'max_tvar_100' : 'max_tvar_250']}
                            />
                          )}
                          {c.kind === 'TVAR' && !isPortfolioTvarRow(c) && (
                            <ConstraintBaselineChip ev={baselineEvals[`tvar:${sentTvarCapIndex(constraints, idx)}`]} />
                          )}
                          {c.kind === 'RP_CAP' && (
                            <ConstraintBaselineChip
                              ev={baselineEvals[`rp_cap:${constraintKindIndex(constraints, idx, 'RP_CAP')}`]}
                            />
                          )}
                          {c.kind === 'EL_CAP' && <ConstraintBaselineChip ev={baselineEvals.el_cap} />}
                          {c.kind === 'CEDENT_CAP' && <ConstraintBaselineChip ev={baselineEvals.single_cedent} />}
                          {c.kind === 'ROC' && (
                            <ConstraintBaselineChip ev={baselineEvals[`roc:${constraintKindIndex(constraints, idx, 'ROC')}`]} />
                          )}
                        </div>

                        <button
                          className="btn btn-ghost"
                          style={{ marginLeft: 'auto', color: 'var(--negative)', padding: '3px 8px' }}
                          onClick={() => setConstraints((cs) => cs.filter((x) => x.id !== c.id))}
                        >
                          Remove
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>

            {/* Right: which deals are in the portfolio, and each layer's participation bounds */}
            <div className="panel">
              <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 10 }}>
                Deals in Portfolio
              </div>
              <OptimizerStatusFilter
                modeLabel={MODE_LABELS[mode]}
                selected={selectedStatuses}
                isCustom={customStatuses !== null}
                counts={statusCounts}
                universeProgrammes={universeProgrammes}
                disabled={Boolean(businessPlanId)}
                disabledReason={
                  businessPlanId
                    ? `All deals from ${selectedBusinessPlan?.name ?? 'selected Business Plan'} (Live Book filter disabled)`
                    : undefined
                }
                onToggle={(status) => changeStatuses(toggleStatus(customStatuses, defaultStatuses, status))}
                onSelectAll={() =>
                  changeStatuses(sameStatuses(PROGRAMME_STATUSES, defaultStatuses) ? null : [...PROGRAMME_STATUSES])
                }
                onReset={() => changeStatuses(null)}
              />
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 6,
                  marginBottom: 10,
                }}
              >
                <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
                  Layer Participation Constraints (Min % / Max % ≤ 100% / Lock)
                </span>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                  <button
                    className="btn btn-ghost"
                    onClick={() => void applyLayerPreset('band10')}
                    disabled={presetBusy}
                    title="Relative ±10% around the current line of every layer in the book (a 10% line becomes 9–11%). A 0% line stays 0–100%."
                  >
                    ±10%
                  </button>
                  <span className="band-control-group">
                    <input
                      type="number"
                      aria-label="Auto-band percentage"
                      min={1}
                      max={100}
                      step={5}
                      value={bandPct}
                      onChange={(e) => {
                        const n = Number(e.target.value);
                        if (Number.isFinite(n)) setBandPct(Math.min(100, Math.max(1, n)));
                      }}
                      className="bound-input"
                      style={{ width: 52, height: 28 }}
                      title="Relative ±% band applied to current held lines (capped at 100%)"
                    />
                    <button
                      className="btn btn-ghost"
                      onClick={() => void applyLayerPreset('band')}
                      disabled={presetBusy}
                      title="Relative ±% around the current line of every layer in the book (e.g. 10% ± 25% → 7.5%–12.5%); 0–100% for 0%-line layers; max capped at 100%"
                    >
                      ±{bandPct}% Band
                    </button>
                  </span>
                  <button className="btn btn-ghost" onClick={() => void applyLayerPreset('lockAll')} disabled={presetBusy}>
                    Lock All
                  </button>
                </div>
              </div>
              <div className="deal-sub" style={{ marginBottom: 8 }}>
                ±10%, ±{bandPct}% Band and Lock All set the minimum, maximum, and lock on every layer in the book.
                Layers you have not changed stay open up to 100%.
                {presetBusy ? ' Applying…' : ''}
              </div>
              {presetError && (
                <div className="error-banner" style={{ marginBottom: 8 }}>
                  {presetError}
                </div>
              )}
              <OptimizerCandidatesTable
                page={candidates}
                isPreviousPage={candidatesQ.isPlaceholderData}
                offset={offset}
                pageSize={CANDIDATE_PAGE_SIZE}
                isFetching={candidatesQ.isFetching}
                error={candidatesQ.error}
                onRetry={() => void candidatesQ.refetch()}
                search={search}
                onSearch={setSearch}
                onPage={setOffset}
                bounds={layerBounds}
                onBoundChange={(layerKey, next) => setLayerBounds((prev) => ({ ...prev, [layerKey]: next }))}
                rowConflicts={conflictAnalysis.rowConflictsByLayerKey}
                keepInForceHedges={keepInForceHedges}
              />
            </div>
          </div>
        )}

        {/* ══════════════════ TAB 2: RESULTS DASHBOARD (FRONTIER EXPLORER) ══════════════════ */}
        {subTab === 'results' && (
          <>
            {exploreMut.isPending && !data && (
              <div style={{ color: 'var(--text-muted)', fontSize: 12, padding: 12 }}>
                Sweeping layer-level Pareto Frontier via HiGHS…
              </div>
            )}

            {data && activePoint && (
              <>
                <div className="decision-lead">
                  <div className="decision-head">
                    <div className="decision-objective">
                      <p className="decision-kicker">Active objective</p>
                      <h2 className="decision-title">{objectivePeakLabel(objective)}</h2>
                    </div>
                    {peakPoint && (
                      <p className="decision-result" data-testid="recommended-result">
                        <span className="decision-result-kicker">Recommended</span>
                        <span className="decision-result-value">{objectivePeakDetail(objective, peakPoint.metrics, currency)}</span>
                      </p>
                    )}
                  </div>
                  <p className="decision-rec">
                    {peakPoint && peakDisplay > 0
                      ? `Recommendation is point ${peakDisplay} of ${pointCount}, ${objectivePeakDetail(objective, peakPoint.metrics, currency)}.`
                      : 'Run the frontier to see a recommendation.'}
                  </p>
                </div>
                {/* Interactive Frontier Scrubber + Quick Actions */}
                <div className="frontier-scrub">
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                    <span className="frontier-point" data-testid="frontier-point-label">
                      {frontierPointLabel(safeIdx, pointCount)}
                    </span>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      style={{ height: 30, fontSize: 12 }}
                      aria-label="Previous frontier point"
                      disabled={safeIdx <= 0}
                      onClick={() => setSelectedIdx((current) => stepFrontierIndex(current, -1, pointCount))}
                    >
                      Prev
                    </button>
                    <input
                      type="range"
                      aria-label="Frontier point scrubber"
                      aria-valuemin={0}
                      aria-valuemax={Math.max(0, pointCount - 1)}
                      aria-valuenow={pointCount === 0 ? 0 : safeIdx}
                      aria-valuetext={frontierPointLabel(safeIdx, pointCount)}
                      min={0}
                      max={Math.max(0, pointCount - 1)}
                      step={1}
                      value={pointCount === 0 ? 0 : safeIdx}
                      disabled={pointCount <= 1}
                      onChange={(e) => setSelectedIdx(clampFrontierIndex(Number(e.target.value), pointCount))}
                      onKeyDown={(event) => {
                        if (event.key === 'ArrowRight' || event.key === 'ArrowUp') {
                          event.preventDefault();
                          setSelectedIdx((current) => stepFrontierIndex(current, 1, pointCount));
                        } else if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') {
                          event.preventDefault();
                          setSelectedIdx((current) => stepFrontierIndex(current, -1, pointCount));
                        } else if (event.key === 'Home') {
                          event.preventDefault();
                          setSelectedIdx(0);
                        } else if (event.key === 'End') {
                          event.preventDefault();
                          setSelectedIdx(Math.max(0, pointCount - 1));
                        }
                      }}
                      style={{ width: 160 }}
                    />
                    <button
                      type="button"
                      className="btn btn-ghost"
                      style={{ height: 30, fontSize: 12 }}
                      aria-label="Next frontier point"
                      disabled={pointCount === 0 || safeIdx >= pointCount - 1}
                      onClick={() => setSelectedIdx((current) => stepFrontierIndex(current, 1, pointCount))}
                    >
                      Next
                    </button>
                    <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      {activePoint.solver} · {activePoint.status} · {data.computeMs} ms
                    </span>
                    {shortfall && (
                      <span className="frontier-shortfall" data-testid="frontier-shortfall">
                        {shortfall}
                      </span>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                    {peakPoint && peakDisplay > 0 && (
                      <button
                        type="button"
                        className={`btn btn-peak ${isAtPeak ? 'at-peak' : ''}`}
                        onClick={() => setSelectedIdx(peakNavIdx)}
                        title={`Jump to the frontier point that wins ${objectivePeakLabel(objective)}`}
                      >
                        {`${isAtPeak ? '★ At Peak' : '★ Jump to Peak'} ${objectivePeakLabel(objective)} (#${
                          peakDisplay
                        } · ${objectivePeakDetail(objective, peakPoint.metrics, currency)})`}
                      </button>
                    )}
                    <button
                      className="btn btn-ghost"
                      style={{ height: 30, fontSize: 12 }}
                      onClick={() => forkBranchMut.mutate()}
                      disabled={forkBranchMut.isPending}
                    >
                      {forkBranchMut.isPending ? 'Forking…' : 'Fork Point → Portfolio Branch'}
                    </button>
                  </div>
                </div>

                <PortfolioStatusSummary layers={activePoint.layers} stale={resultIsStale} />

                {(activePoint.status === 'Infeasible' || (data.conflicts && data.conflicts.length > 0)) && (
                  <div
                    className={`conflict-banner ${activePoint.status === 'Infeasible' || data.conflicts?.some((c) => c.severity === 'ERROR') ? 'error' : 'warning'}`}
                    role="alert"
                    data-testid="results-conflict-banner"
                  >
                    <div className="conflict-banner-title">
                      {activePoint.status === 'Infeasible'
                        ? 'Infeasible Portfolio Constraints'
                        : 'Active Constraint Notices'}
                    </div>
                    {data.conflicts && data.conflicts.length > 0 ? (
                      <ul className="conflict-list">
                        {data.conflicts.map((c, i) => (
                          <li key={`res-${c.kind}-${c.cedentName ?? 'all'}-${i}`}>
                            <span className={`conflict-tag ${c.severity === 'ERROR' ? 'error' : 'warning'}`}>
                              {c.severity === 'ERROR' ? 'CONFLICT' : 'WARNING'}
                            </span>{' '}
                            {c.message}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <div>
                        Solver status is <b>Infeasible</b>. Open <b>1. Optimization Config</b> to inspect constraints and
                        highlighted conflicting layers.
                      </div>
                    )}
                  </div>
                )}

                {/* Top KPI Strip (compact single row on desktop) */}
                <div className="grid-kpi">
                  <div
                    className={`kpi${highlight === 'profit' || highlight === 'collateral' ? ' kpi-highlight kpi-lead' : ''}`}
                    data-testid="expected-return-kpi"
                  >
                    <div className="kpi-label-row">
                      <span className="kpi-label">
                        <span>Expected return ({unitM})</span>
                        <span className="kpi-denom">underwriting profit, {unitM}</span>
                      </span>
                      {(highlight === 'profit' || highlight === 'collateral') && isAtPeak && (
                        <span className="kpi-peak-tag">Peak</span>
                      )}
                    </div>
                    <div className="kpi-val" style={{ color: 'var(--positive)' }}>
                      {fmtMoneyM(activePoint.metrics.expectedProfitM, 2)}
                    </div>
                    <div className="kpi-sub">
                      <span
                        data-testid="on-collateral-return"
                        style={collateralObjective ? { color: 'var(--positive)', fontWeight: 700 } : undefined}
                      >
                        On collateral {fmtPct(collateralReturnPct(activePoint.metrics), 2)}
                      </span>
                      {' · '}
                      On fund {fmtPct(activePoint.metrics.meanRocPct, 2)}
                    </div>
                  </div>
                  <div className={`kpi${highlight === 'tvar' ? ' kpi-highlight kpi-lead' : ''}`} data-testid="tail-tvar-kpi">
                    <div className="kpi-label-row">
                      <span className="kpi-label">
                        <span>{oepReadout ? `1-in-250 OEP TVaR (${unitM})` : `1-in-250 AEP TVaR (${unitM})`}</span>
                        <span className="kpi-denom">{oepReadout ? `occurrence tail loss, ${unitM}` : `aggregate tail loss, ${unitM}`}</span>
                      </span>
                      {highlight === 'tvar' && isAtPeak && <span className="kpi-peak-tag">Peak</span>}
                    </div>
                    <div className="kpi-val" style={{ color: 'var(--accent)' }}>
                      {fmtMoneyM(oepReadout?.t250 ?? activePoint.metrics.tvar250M, 1)}
                    </div>
                    <div className="kpi-sub">
                      {tailBasis === 'OEP' && tailViewQ.isPending
                        ? 'Reading the occurrence tail of these shares…'
                        : oepReadout
                          ? `Occurrence view · 100yr ${fmtMoneyM(oepReadout.t100, 1)} · 1000yr ${fmtMoneyM(oepReadout.t1000, 1)}. Stepped on ${data.sweepAxis?.label ?? '1-in-250 AEP TVaR'}.`
                          : `Aggregate, the solver's tail · 100yr ${fmtMoneyM(activePoint.metrics.tvar100M, 1)} · 1000yr ${fmtMoneyM(activePoint.metrics.tvar1000M, 1)}`}
                    </div>
                  </div>
                  <div
                    className={`kpi ${highlight === 'returnToTvar100' ? 'kpi-highlight kpi-lead' : ''}`}
                    title={`Return / TVaR 1-in-100: ${formatRatioDual(getRatioValue(activePoint.metrics, 'returnToTvar100'))}`}
                  >
                    <div className="kpi-label-row">
                      <span className="kpi-label">
                        <span>{oepReadout ? 'Ret / OEP TVaR 100' : 'Ret / TVaR 100'}</span>
                        <span className="kpi-denom">{oepReadout ? `per ${mark.trim()} of 1-in-100 OEP TVaR` : `per ${mark.trim()} of 1-in-100 TVaR`}</span>
                      </span>
                      {highlight === 'returnToTvar100' && isAtPeak && <span className="kpi-peak-tag">Peak</span>}
                    </div>
                    <div className="kpi-val">
                      {formatRatioHeadline(oepReadout ? (oepReadout.r100 ?? Number.NaN) : getRatioValue(activePoint.metrics, 'returnToTvar100'))}
                    </div>
                    <div className="kpi-sub">{fmtNum(oepReadout ? oepReadout.r100 : getRatioValue(activePoint.metrics, 'returnToTvar100'), 3)}× per {mark.trim()} of 1-in-100 {oepReadout ? 'OEP ' : ''}TVaR</div>
                  </div>
                  <div
                    className={`kpi ${highlight === 'returnToTvar250' ? 'kpi-highlight kpi-lead' : ''}`}
                    title={`Return / TVaR 1-in-250: ${formatRatioDual(getRatioValue(activePoint.metrics, 'returnToTvar250'))}`}
                  >
                    <div className="kpi-label-row">
                      <span className="kpi-label">
                        <span>{oepReadout ? 'Ret / OEP TVaR 250' : 'Ret / TVaR 250'}</span>
                        <span className="kpi-denom">{oepReadout ? `per ${mark.trim()} of 1-in-250 OEP TVaR` : `per ${mark.trim()} of 1-in-250 TVaR`}</span>
                      </span>
                      {highlight === 'returnToTvar250' && isAtPeak && <span className="kpi-peak-tag">Peak</span>}
                    </div>
                    <div className="kpi-val" style={collateralObjective ? undefined : { color: 'var(--positive)' }}>
                      {formatRatioHeadline(oepReadout ? (oepReadout.r250 ?? Number.NaN) : getRatioValue(activePoint.metrics, 'returnToTvar250'))}
                    </div>
                    <div className="kpi-sub">{fmtNum(oepReadout ? oepReadout.r250 : getRatioValue(activePoint.metrics, 'returnToTvar250'), 3)}× per {mark.trim()} of 1-in-250 {oepReadout ? 'OEP ' : ''}TVaR</div>
                  </div>
                  <div
                    className={`kpi ${highlight === 'returnToTvar1000' ? 'kpi-highlight kpi-lead' : ''}`}
                    title={`Return / TVaR 1-in-1000: ${formatRatioDual(getRatioValue(activePoint.metrics, 'returnToTvar1000'))}`}
                  >
                    <div className="kpi-label-row">
                      <span className="kpi-label">
                        <span>{oepReadout ? 'Ret / OEP TVaR 1000' : 'Ret / TVaR 1000'}</span>
                        <span className="kpi-denom">{oepReadout ? `per ${mark.trim()} of 1-in-1000 OEP TVaR` : `per ${mark.trim()} of 1-in-1000 TVaR`}</span>
                      </span>
                      {highlight === 'returnToTvar1000' && isAtPeak && <span className="kpi-peak-tag">Peak</span>}
                    </div>
                    <div className="kpi-val">
                      {formatRatioHeadline(oepReadout ? (oepReadout.r1000 ?? Number.NaN) : getRatioValue(activePoint.metrics, 'returnToTvar1000'))}
                    </div>
                    <div className="kpi-sub">{fmtNum(oepReadout ? oepReadout.r1000 : getRatioValue(activePoint.metrics, 'returnToTvar1000'), 3)}× per {mark.trim()} of 1-in-1000 {oepReadout ? 'OEP ' : ''}TVaR</div>
                  </div>
                  <div
                    className={`kpi ${highlight === 'returnToStdDev' ? 'kpi-highlight kpi-lead' : ''}`}
                    title={`Sharpe: expected underwriting profit ÷ std dev of annual profit · EL / Capital ${fmtRatioPct(activePoint.metrics.elCapitalRatio, 1)}`}
                  >
                    <div className="kpi-label-row">
                      <span className="kpi-label">
                        <span>Ret / Std Dev</span>
                        <span className="kpi-denom">per {mark.trim()} of profit std dev</span>
                      </span>
                      {highlight === 'returnToStdDev' && isAtPeak && <span className="kpi-peak-tag">Peak</span>}
                    </div>
                    <div className="kpi-val">
                      {formatRatioHeadline(getRatioValue(activePoint.metrics, 'returnToStdDev'), true)}
                    </div>
                    <div className="kpi-sub">EL / Cap {fmtRatioPct(activePoint.metrics.elCapitalRatio, 1)}</div>
                  </div>
                </div>

                {(activePoint.tail250ShadowPricePct != null ||
                  activePoint.tail100ShadowPricePct != null ||
                  activePoint.capitalShadowPricePct != null ||
                  activePoint.scenariosEvaluated != null) && (
                  <div className="hurdle-strip" data-testid="shadow-hurdle-strip">
                    <strong>Marginal Hurdle Rates (LP Duals)</strong>
                    {activePoint.tail250ShadowPricePct != null && (
                      <span title={`Marginal expected profit per ${mark}1 of 1-in-250 TVaR. Any new deal must earn above this hurdle (or retro must cost less than this) to improve the frontier.`}>
                        1-in-250 TVaR Hurdle: <b>{fmtPct(activePoint.tail250ShadowPricePct, 2)}</b>
                      </span>
                    )}
                    {activePoint.tail100ShadowPricePct != null && (
                      <span title={`Marginal expected profit per ${mark}1 of 1-in-100 TVaR at the binding cap.`}>
                        1-in-100 TVaR Hurdle: <b>{fmtPct(activePoint.tail100ShadowPricePct, 2)}</b>
                      </span>
                    )}
                    {activePoint.capitalShadowPricePct != null && (
                      <span title={`Marginal expected profit per ${mark}1 of deployed fund collateral at the binding Fund Capital cap.`}>
                        Capital Hurdle: <b>{fmtPct(activePoint.capitalShadowPricePct, 2)}</b>
                      </span>
                    )}
                    {activePoint.scenariosEvaluated != null && (
                      <span style={{ marginLeft: 'auto', color: 'var(--text-muted)', fontSize: 11 }}>
                        LP Active Set: <b>{activePoint.scenariosEvaluated.toLocaleString()}</b> scenarios (verified on full YELT)
                      </span>
                    )}
                  </div>
                )}

                {/* Joint Retro Hedge Stack for the active frontier point */}
                {activePoint.retroStack && (
                  <FrontierRetroStackPanel
                    pointIndex={activePoint.pointIndex}
                    pkg={activePoint.retroStack}
                    inForceHedges={data.inForceHedges ?? []}
                    applying={applyRetroMut.isPending}
                    applyError={applyRetroMut.error ? String((applyRetroMut.error as Error).message) : null}
                    appliedResult={appliedRetroResult}
                    onConfirmApply={async (layers, status) => {
                      await applyRetroMut.mutateAsync({ layers, status });
                    }}
                    onResimulate={() => {
                      setSuggestRetro(false);
                      setAppliedRetroResult(null);
                      exploreMut.mutate({ suggestRetroOverride: false });
                    }}
                  />
                )}

                {/* Row 1: Pareto Frontier + Diverging Share Summary */}
                <div className="grid-2" style={{ marginBottom: 14 }}>
                  <div className="panel">
                    <div className="frontier-toolbar">
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
                          Pareto Frontier
                        </span>
                        <div className="seg" role="group" aria-label="Pareto chart view presets">
                          {FRONTIER_PRESETS.map((preset) => (
                            <button
                              key={preset.id}
                              type="button"
                              className={activePreset === preset.id ? 'active' : ''}
                              onClick={() => applyPreset(preset)}
                            >
                              {preset.label}
                            </button>
                          ))}
                        </div>
                      </div>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                        <select
                          aria-label="Y-axis metric"
                          className="frontier-select"
                          value={yKey}
                          onChange={(e) => setYKey(e.target.value as YAxisKey)}
                        >
                          {Y_AXIS_OPTIONS.map((opt) => (
                            <option key={opt.key} value={opt.key}>
                              Y: {axisLabelIn(opt.shortLabel, currency)}
                            </option>
                          ))}
                        </select>
                        <select
                          aria-label="X-axis metric"
                          className="frontier-select"
                          value={xKey}
                          onChange={(e) => setXKey(e.target.value as XAxisKey)}
                        >
                          {X_AXIS_OPTIONS.map((opt) => (
                            <option key={opt.key} value={opt.key}>
                              X: {axisLabelIn(opt.shortLabel, currency)}
                            </option>
                          ))}
                        </select>
                        {canShowTangent(xKey, yKey) && (
                          <label className="frontier-tangent-toggle" title="Show origin iso-ratio tangent line through the peak Return/Risk point">
                            <input
                              type="checkbox"
                              checked={showTangent}
                              onChange={(e) => setShowTangent(e.target.checked)}
                            />
                            Tangent
                          </label>
                        )}
                      </div>
                    </div>
                    <ParetoFrontierChart
                      initial={data.initialPortfolio}
                      frontier={data.frontier}
                      selectedIndex={activeFrontierIndex >= 0 ? activeFrontierIndex : 0}
                      xKey={xKey}
                      yKey={yKey}
                      showTangent={showTangent}
                      onSelectPoint={(frontierIndex) =>
                        setSelectedIdx(navigableIndexForFrontierSlot(data.frontier, frontierIndex))
                      }
                      markedPeak={peakPoint}
                      markedPeakLabel={objectivePeakLabel(objective)}
                      sweepLabel={data.sweepAxis?.label}
                    />
                    <p style={{ fontSize: 11, color: 'var(--text-muted)', margin: '6px 0 0' }} data-testid="frontier-axis-note">
                      {frontierAxisCaption(data.sweepAxis?.label, tailBasis === 'OEP')}
                    </p>
                  </div>

                  {/* Diverging Share Summary */}
                  <div className="panel">
                    <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 8 }}>
                      Share Summary — Proposed vs Initial (Δ)
                    </div>
                    <div
                      className="table-wrap share-summary-scroll"
                      data-testid="share-summary-scroll"
                      style={{ maxHeight: 240, overflowY: 'auto' }}
                    >
                      <table className="dense-table layer-bounds">
                      <colgroup>
                        <col style={{ width: '15%' }} />
                        <col style={{ width: '13%' }} />
                        <col style={{ width: '11%' }} />
                        <col style={{ width: '14%' }} />
                        <col style={{ width: '12%' }} />
                        <col style={{ width: '10%' }} />
                        <col style={{ width: '12%' }} />
                        <col style={{ width: '13%' }} />
                      </colgroup>
                      <thead>
                        <tr>
                          <SortableTh column="cedent" sort={shareSort} onSort={(column) => setShareSort((current) => toggleSort(current, column))}>
                            Cedent
                          </SortableTh>
                          <SortableTh column="status" sort={shareSort} onSort={(column) => setShareSort((current) => toggleSort(current, column))} title="Deal status">
                            Status
                          </SortableTh>
                          <SortableTh column="share" sort={shareSort} onSort={(column) => setShareSort((current) => toggleSort(current, column))} className="num">
                            Share
                          </SortableTh>
                          <SortableTh column="delta" sort={shareSort} onSort={(column) => setShareSort((current) => toggleSort(current, column))}>
                            Δ Share
                          </SortableTh>
                          <SortableTh column="structLimit" sort={shareSort} onSort={(column) => setShareSort((current) => toggleSort(current, column))} className="num" title="Limit">
                            Lim
                          </SortableTh>
                          <SortableTh column="xs" sort={shareSort} onSort={(column) => setShareSort((current) => toggleSort(current, column))} className="num" title="Retention (attachment). An ILW shows its industry trigger in billions.">
                            xs
                          </SortableTh>
                          <SortableTh column="reinst" sort={shareSort} onSort={(column) => setShareSort((current) => toggleSort(current, column))} className="num" title="Reinstatements">
                            Reinst.
                          </SortableTh>
                          <SortableTh
                            column="sharpe"
                            sort={shareSort}
                            onSort={(column) => setShareSort((current) => toggleSort(current, column))}
                            className="num"
                            title="Sharpe: expected underwriting profit ÷ standard deviation of annual profit"
                          >
                            Sharpe
                          </SortableTh>
                        </tr>
                      </thead>
                      <tbody>
                        {shareTableRows.map((r) => {
                          const terms = structureFromLabel(r.layerName);
                          const reinst = formatReinstatements(terms);
                          const triggerBn = structureIndustryTriggerBn(r);
                          const attachmentM = triggerBn == null ? structureAttachmentM(r) : null;
                          const label = shareRowLabel(r);
                          return (
                            <tr key={r.layerKey} className={isOffRiskStatus(r.status) ? 'row-off-risk' : undefined} title={r.layerName}>
                              <td className="deal-cell">
                                <div className="deal-name">
                                  <span className="layer-name-text">
                                    <span>{label.cedent}</span>
                                    {label.structure ? <span> · {label.structure}</span> : null}
                                  </span>
                                </div>
                              </td>
                              <td style={{ whiteSpace: 'nowrap' }}>
                                <LayerStatusBadge
                                  status={r.status}
                                  direction={r.direction}
                                  proposed={isProposedSyntheticHedge(r)}
                                />
                              </td>
                              <td className="num" style={{ fontWeight: 700, color: 'var(--accent)', whiteSpace: 'nowrap' }}>
                                {(r.optimalShare * 100).toFixed(1)}%
                              </td>
                              <td style={{ whiteSpace: 'nowrap' }}>
                                <DeltaBar deltaShare={r.deltaShare} maxAbsDelta={maxAbsDelta} />
                              </td>
                              <td className="num">{structureMoney(structureLimitM(r), currency)}</td>
                              <td className="num" title={triggerBn != null ? 'Industry trigger' : undefined}>
                                {triggerBn != null ? formatIndustryTriggerBn(triggerBn) : structureMoney(attachmentM, currency)}
                              </td>
                              <td className="num" style={{ whiteSpace: 'nowrap' }}>{reinst ?? '—'}</td>
                              <td className="num" style={{ whiteSpace: 'nowrap' }}>
                                {activePoint
                                  ? formatRatioHeadline(getRatioValue(activePoint.metrics, 'returnToStdDev'), true)
                                  : '—'}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table></div>
                  </div>
                </div>

                {/* Row 2: Portfolio Summary Comparison + 6-Axis Radar */}
                <div className="grid-2" style={{ marginBottom: 14 }}>
                  <div className="panel">
                    <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 8 }}>
                      Portfolio Summary — Initial vs Proposed
                    </div>
                    <div className="table-wrap"><table className="compact-table">
                      <thead>
                        <tr>
                          <SortableTh column="metric" sort={summarySort} onSort={(column) => setSummarySort((current) => toggleSort(current, column))}>
                            Metric
                          </SortableTh>
                          <SortableTh column="initial" sort={summarySort} onSort={(column) => setSummarySort((current) => toggleSort(current, column))} className="num">
                            Initial
                          </SortableTh>
                          <SortableTh column="proposed" sort={summarySort} onSort={(column) => setSummarySort((current) => toggleSort(current, column))} className="num">
                            Proposed
                          </SortableTh>
                          <SortableTh column="delta" sort={summarySort} onSort={(column) => setSummarySort((current) => toggleSort(current, column))} className="num">
                            Change (Δ)
                          </SortableTh>
                          <SortableTh column="pct" sort={summarySort} onSort={(column) => setSummarySort((current) => toggleSort(current, column))} className="num">
                            % Δ
                          </SortableTh>
                        </tr>
                      </thead>
                      <tbody>
                        {sortBy([
                          { label: `Expected Return (${unitM})`, a: data.initialPortfolio.expectedProfitM, b: activePoint.metrics.expectedProfitM, goodUp: true, fmt: 'money' as const },
                          { label: 'Return on fund capital (%)', a: data.initialPortfolio.meanRocPct, b: activePoint.metrics.meanRocPct, goodUp: true, fmt: 'pct' as const },
                          {
                            label: 'Return on trust collateral (%)',
                            a: collateralReturnPct(data.initialPortfolio),
                            b: collateralReturnPct(activePoint.metrics),
                            goodUp: true,
                            fmt: 'pct' as const,
                          },
                          {
                            label: 'Return / TVaR 1-in-100',
                            a: getRatioValue(data.initialPortfolio, 'returnToTvar100'),
                            b: getRatioValue(activePoint.metrics, 'returnToTvar100'),
                            goodUp: true,
                            fmt: 'ratio' as const,
                          },
                          {
                            label: 'Return / TVaR 1-in-250',
                            a: getRatioValue(data.initialPortfolio, 'returnToTvar250'),
                            b: getRatioValue(activePoint.metrics, 'returnToTvar250'),
                            goodUp: true,
                            fmt: 'ratio' as const,
                          },
                          {
                            label: 'Return / TVaR 1-in-1000',
                            a: getRatioValue(data.initialPortfolio, 'returnToTvar1000'),
                            b: getRatioValue(activePoint.metrics, 'returnToTvar1000'),
                            goodUp: true,
                            fmt: 'ratio' as const,
                          },
                          {
                            label: 'Return / Std Dev',
                            a: getRatioValue(data.initialPortfolio, 'returnToStdDev'),
                            b: getRatioValue(activePoint.metrics, 'returnToStdDev'),
                            goodUp: true,
                            fmt: 'mult' as const,
                          },
                          { label: `TVaR 1-in-100 (${unitM})`, a: data.initialPortfolio.tvar100M, b: activePoint.metrics.tvar100M, goodUp: false, fmt: 'money' as const },
                          { label: `TVaR 1-in-250 (${unitM})`, a: data.initialPortfolio.tvar250M, b: activePoint.metrics.tvar250M, goodUp: false, fmt: 'money' as const },
                          { label: `TVaR 1-in-500 (${unitM})`, a: data.initialPortfolio.tvar500M, b: activePoint.metrics.tvar500M, goodUp: false, fmt: 'money' as const },
                          { label: `TVaR 1-in-1000 (${unitM})`, a: data.initialPortfolio.tvar1000M, b: activePoint.metrics.tvar1000M, goodUp: false, fmt: 'money' as const },
                          { label: `Loss Std Dev (${unitM})`, a: data.initialPortfolio.stdDevM ?? 0, b: activePoint.metrics.stdDevM ?? 0, goodUp: false, fmt: 'money' as const },
                          { label: `Deployed Capital (${unitM})`, a: data.initialPortfolio.deployedCollateralM, b: activePoint.metrics.deployedCollateralM, goodUp: false, fmt: 'money' as const },
                          ...((data.initialPortfolio.retroPremiumM ?? 0) > 0 || (activePoint.metrics.retroPremiumM ?? 0) > 0
                            ? [
                                {
                                  label: `Retro / Hedge Premium (${unitM})`,
                                  a: data.initialPortfolio.retroPremiumM ?? 0,
                                  b: activePoint.metrics.retroPremiumM ?? 0,
                                  goodUp: false,
                                  fmt: 'money' as const,
                                },
                                {
                                  label: `Retro Expected Recovery (${unitM})`,
                                  a: data.initialPortfolio.retroExpectedRecoveryM ?? 0,
                                  b: activePoint.metrics.retroExpectedRecoveryM ?? 0,
                                  goodUp: true,
                                  fmt: 'money' as const,
                                },
                              ]
                            : []),
                          {
                            label: `Capital Utilization (% of ${fmtMoneyM(data.fundCapitalM ?? totalCapital, 0)})`,
                            a:
                              data.initialPortfolio.capitalUtilizationPct ??
                              ((data.initialPortfolio.deployedCollateralM / Math.max(1, data.fundCapitalM ?? totalCapital)) * 100),
                            b:
                              activePoint.metrics.capitalUtilizationPct ??
                              ((activePoint.metrics.deployedCollateralM / Math.max(1, data.fundCapitalM ?? totalCapital)) * 100),
                            goodUp: false,
                            fmt: 'pct' as const,
                          },
                        ], summarySort, (row, column) => {
                          const diff = row.b - row.a;
                          const pct = Math.abs(row.a) > 1e-6 ? (diff / Math.abs(row.a)) * 100 : 0;
                          if (column === 'metric') return row.label;
                          if (column === 'initial') return row.a;
                          if (column === 'proposed') return row.b;
                          if (column === 'delta') return diff;
                          if (column === 'pct') return pct;
                          return null;
                        }).map((row) => {
                          const diff = row.b - row.a;
                          const pct = Math.abs(row.a) > 1e-6 ? (diff / Math.abs(row.a)) * 100 : 0;
                          const improved = row.goodUp ? diff >= -1e-4 : diff <= 1e-4;
                          const fmtVal = (v: number) => {
                            if (row.fmt === 'ratio') return formatRatioDual(v);
                            if (row.fmt === 'mult') return `${fmtNum(v, 2)}×`;
                            if (row.fmt === 'pct') return fmtPct(v, 2);
                            return fmtMoneyM(v, 2);
                          };
                          const fmtDiff = (d: number) => {
                            const sign = d >= 0 ? '+' : '';
                            if (row.fmt === 'ratio') return `${sign}${(d * 100).toFixed(1)} pts`;
                            if (row.fmt === 'mult') return `${sign}${d.toFixed(2)}×`;
                            if (row.fmt === 'pct') return `${sign}${d.toFixed(2)} pts`;
                            return `${sign}${d.toFixed(2)}`;
                          };
                          return (
                            <tr key={row.label}>
                              <td>{row.label}</td>
                              <td className="num">{fmtVal(row.a)}</td>
                              <td className="num" style={{ fontWeight: 700 }}>
                                {fmtVal(row.b)}
                              </td>
                              <td className="num" style={{ color: improved ? 'var(--positive)' : 'var(--warning)' }}>
                                {fmtDiff(diff)}
                              </td>
                              <td className="num" style={{ color: improved ? 'var(--positive)' : 'var(--warning)' }}>
                                {pct >= 0 ? '+' : ''}
                                {pct.toFixed(1)}%
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table></div>
                  </div>

                  <div className="panel">
                    <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 4 }}>
                      Multi-Metric Risk/Return Radar (% Δ vs Initial)
                    </div>
                    <PortfolioRadarChart initial={data.initialPortfolio} proposed={activePoint.metrics} />
                  </div>
                </div>

                {/* Row 2b: AnalyzeRe-style Frontier Deal Stability & Theme Summary */}
                <OptimizerStabilityPanel stability={data.dealStability} />

                {/* Row 3: Constraint Diagnostics & LP Shadow Prices */}
                <div className="panel">
                  <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 8 }}>
                    Constraint Diagnostics &amp; Shadow Prices (Duals)
                  </div>
                  <div className="table-wrap"><table>
                    <thead>
                      <tr>
                        <SortableTh column="name" sort={constraintSort} onSort={(column) => setConstraintSort((current) => toggleSort(current, column))}>
                          Constraint
                        </SortableTh>
                        <SortableTh column="limit" sort={constraintSort} onSort={(column) => setConstraintSort((current) => toggleSort(current, column))} className="num">
                          Limit
                        </SortableTh>
                        <SortableTh column="actual" sort={constraintSort} onSort={(column) => setConstraintSort((current) => toggleSort(current, column))} className="num">
                          Actual
                        </SortableTh>
                        <SortableTh column="slack" sort={constraintSort} onSort={(column) => setConstraintSort((current) => toggleSort(current, column))} className="num">
                          Slack
                        </SortableTh>
                        <SortableTh column="shadow" sort={constraintSort} onSort={(column) => setConstraintSort((current) => toggleSort(current, column))} className="num">
                          Shadow Price
                        </SortableTh>
                        <SortableTh column="status" sort={constraintSort} onSort={(column) => setConstraintSort((current) => toggleSort(current, column))} className="num">
                          Status
                        </SortableTh>
                      </tr>
                    </thead>
                    <tbody>
                      {sortBy(activePoint.constraints, constraintSort, (c, column) => {
                        if (column === 'name') return c.name;
                        if (column === 'limit') return c.limitValue;
                        if (column === 'actual') return c.actualValue;
                        if (column === 'slack') return c.slack;
                        if (column === 'shadow') return c.shadowPrice;
                        if (column === 'status') return c.binding;
                        return null;
                      }).map((c) => (
                        <tr key={c.name}>
                          <td>{c.name}</td>
                          <td className="num">{c.limitValue.toFixed(2)}</td>
                          <td className="num">{c.actualValue.toFixed(2)}</td>
                          <td className="num">{c.slack.toFixed(2)}</td>
                          <td className="num" style={{ color: 'var(--warning)', fontWeight: 600 }}>
                            {c.shadowPrice != null ? `${mark}${c.shadowPrice.toFixed(4)}m` : '—'}
                          </td>
                          <td className={`num ${c.binding ? 'fail' : 'pass'}`}>{c.binding ? 'BINDING' : 'SLACK'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table></div>
                </div>
              </>
            )}
          </>
        )}

        {/* ══════════════════ TAB 3: PORTFOLIO DASHBOARD (LAYER CONTRIBUTION DEEP-DIVE) ══════════════════ */}
        {subTab === 'portfolio' && (
          <>
            <SavedRunComparison
              runs={savedRuns}
              loadFailed={savedRunsQ.isError}
              canSave={Boolean(savePoint && solvedInputs)}
              saving={saveRunMut.isPending}
              saveError={saveRunMut.isError ? String((saveRunMut.error as Error).message) : null}
              solveNote={
                saveDrifted
                  ? 'This saves the last solve. Changes on the screen since that run are not included.'
                  : null
              }
              onSave={(name) => saveRunMut.mutate(name)}
              onRemove={(runId) => deleteRunMut.mutate(runId)}
            />
            <section className="panel" data-testid="stored-portfolio-panel" style={{ marginBottom: 14 }}>
              <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 4 }}>
                Stored portfolios
              </div>
              <p style={{ fontSize: 11, color: 'var(--text-muted)', margin: '0 0 8px' }}>
                The winning point of each frontier is kept in the application database. A new session reads this list.
              </p>
              {storedListQ.isError && <div className="warning-banner">Stored portfolios could not be loaded.</div>}
              {storedList.length === 0 ? (
                <p data-testid="stored-portfolio-empty" style={{ fontSize: 12, color: 'var(--text-muted)', margin: 0 }}>
                  No stored portfolio yet. Run the frontier. The winning point is kept here.
                </p>
              ) : (
                <div className="table-wrap" data-testid="stored-portfolio-list">
                  <table className="compact-table">
                    <thead>
                      <tr>
                        <SortableTh column="label" sort={storedSort} onSort={(column) => setStoredSort((current) => toggleSort(current, column))}>Portfolio</SortableTh>
                        <SortableTh column="saved" sort={storedSort} onSort={(column) => setStoredSort((current) => toggleSort(current, column))}>Saved</SortableTh>
                        <SortableTh column="profit" sort={storedSort} onSort={(column) => setStoredSort((current) => toggleSort(current, column))} className="num">Exp return</SortableTh>
                        <SortableTh column="tvar" sort={storedSort} onSort={(column) => setStoredSort((current) => toggleSort(current, column))} className="num">TVaR 250</SortableTh>
                      </tr>
                    </thead>
                    <tbody>
                      {sortBy(storedList, storedSort, (row, column) => {
                        if (column === 'label') return row.label;
                        if (column === 'saved') return row.savedAt;
                        if (column === 'profit') return row.expectedProfitM;
                        if (column === 'tvar') return row.tvar250M;
                        return null;
                      }).map((row) => (
                        <tr key={row.resultId} data-testid={`stored-portfolio-${row.resultId}`}>
                          <td>
                            <button
                              type="button"
                              className="btn btn-ghost"
                              style={{ height: 26, fontSize: 12 }}
                              aria-pressed={selectedStoredId === row.resultId}
                              onClick={() => setStoredPortfolioId(row.resultId)}
                            >
                              {row.label}
                            </button>
                          </td>
                          <td>{formatStoredAt(row.savedAt)}</td>
                          <td className="num">{fmtMoneyM(row.expectedProfitM, 2)}</td>
                          <td className="num">{fmtMoneyM(row.tvar250M, 1)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {activePoint && storedPortfolioId && (
                <button
                  type="button"
                  className="btn btn-ghost"
                  style={{ height: 26, fontSize: 12, marginTop: 8 }}
                  onClick={() => setStoredPortfolioId(null)}
                >
                  Show this solve
                </button>
              )}
            </section>
            {portfolioPoint && (
          <>
            <PortfolioStatusSummary layers={portfolioPoint.layers} stale={selectedStoredId ? false : resultIsStale} />
            <div className="panel" style={{ marginBottom: 14 }}>
              <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 8 }}>
                Layer Summary — Frontier Point #{portfolioPointNumber} (TVaR 250: {mark}
                {portfolioPoint.metrics.tvar250M.toFixed(1)}m · Exp Return: {mark}{portfolioPoint.metrics.expectedProfitM.toFixed(2)}m · Ret/TVaR 250:{' '}
                {formatRatioDual(getRatioValue(portfolioPoint.metrics, 'returnToTvar250'))})
              </div>
              <div className="table-wrap"><table className="dense-table">
                <thead>
                  <tr>
                    <SortableTh column="layer" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))}>
                      Layer
                    </SortableTh>
                    <SortableTh column="status" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} title="Deal status">
                      Status
                    </SortableTh>
                    <SortableTh column="share" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num" title="Share">
                      Share
                    </SortableTh>
                    <SortableTh column="delta" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} title="Share change versus the initial portfolio">
                      Δ
                    </SortableTh>
                    <SortableTh column="limit" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num" title={`Limit, ${unitM}`}>
                      Lim
                    </SortableTh>
                    <SortableTh column="prem" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num" title={`Premium, ${unitM}`}>
                      Prem
                    </SortableTh>
                    <SortableTh column="el" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num" title={`Expected loss, ${unitM}`}>
                      EL
                    </SortableTh>
                    <SortableTh column="cotvar" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num" title="Co-TVaR at 1-in-250">
                      CoTVaR
                    </SortableTh>
                    <SortableTh column="tvarpct" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num" title="Share of TVaR">
                      TVaR %
                    </SortableTh>
                    <SortableTh column="varpct" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num" title="Share of VaR">
                      VaR %
                    </SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {portfolioLayerRows.map((r) => (
                    <tr key={r.layerKey} className={isOffRiskStatus(r.status) ? 'row-off-risk' : undefined}>
                      <td>
                        <div style={{ fontWeight: 600, fontSize: 12 }}>{r.cedentName}</div>
                        <div style={{ fontSize: 10, color: 'var(--text-muted)' }}>{r.layerName}</div>
                      </td>
                      <td>
                        <LayerStatusBadge
                          status={r.status}
                          direction={r.direction}
                          proposed={isProposedSyntheticHedge(r)}
                        />
                      </td>
                      <td className="num" style={{ fontWeight: 700, color: 'var(--accent)' }}>
                        {fmtRatioPct(r.optimalShare, 1)}
                      </td>
                      <td>
                        <DeltaBar deltaShare={r.deltaShare} maxAbsDelta={portfolioMaxAbsDelta} />
                      </td>
                      <td className="num">{fmtMoneyM(r.optimalLimitM, 1)}</td>
                      <td className="num">{fmtMoneyM(r.optimalPremiumM, 2)}</td>
                      <td className="num">{fmtMoneyM(r.optimalElM, 2)}</td>
                      <td className="num">{fmtMoneyM(r.coTvar250M, 2)}</td>
                      <td className="num">{fmtPct(r.coTvar250Pct, 1)}</td>
                      <td className="num">{fmtPct(r.coVar250Pct, 1)}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            </div>

            {/* 2x2 ECharts Contribution Analytics (Analyze Re Portfolio Dashboard) */}
            <div className="grid-2" style={{ marginBottom: 14 }}>
              <div className="panel">
                <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 6 }}>
                  Top Layers: Euler Contribution to Return Period (1-in-2 → 1-in-1000)
                </div>
                <ReturnPeriodStackChart rows={portfolioContributions} />
              </div>

              <div className="panel">
                <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 6 }}>
                  Top Layers by Expected Loss ({unitM})
                </div>
                <LayerContributionBarChart
                  labels={[...portfolioLayers]
                    .sort((a, b) => b.optimalElM - a.optimalElM)
                    .map((l) => l.layerName)}
                  values={[...portfolioLayers]
                    .sort((a, b) => b.optimalElM - a.optimalElM)
                    .map((l) => Number(l.optimalElM.toFixed(3)))}
                  unit="$M"
                  color="var(--accent)"
                />
              </div>
            </div>

            <div className="grid-2">
              <div className="panel">
                <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 6 }}>
                  Top Contributing Layers: 1-in-250 TVaR (%)
                </div>
                <LayerContributionBarChart
                  labels={[...portfolioLayers]
                    .sort((a, b) => b.coTvar250Pct - a.coTvar250Pct)
                    .map((l) => l.layerName)}
                  values={[...portfolioLayers]
                    .sort((a, b) => b.coTvar250Pct - a.coTvar250Pct)
                    .map((l) => l.coTvar250Pct)}
                  unit="%"
                  color="#e36b66"
                />
              </div>

              <div className="panel">
                <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 6 }}>
                  Top Contributing Layers: 1-in-250 VaR (%)
                </div>
                <LayerContributionBarChart
                  labels={[...portfolioLayers]
                    .sort((a, b) => b.coVar250Pct - a.coVar250Pct)
                    .map((l) => l.layerName)}
                  values={[...portfolioLayers]
                    .sort((a, b) => b.coVar250Pct - a.coVar250Pct)
                    .map((l) => l.coVar250Pct)}
                  unit="%"
                  color="var(--positive)"
                />
              </div>
            </div>
            </>
            )}
          </>
        )}

        {subTab === 'method' && <OptimizerMethodology />}
      </div>
    </>
    </BookCurrency.Provider>
  );
}
