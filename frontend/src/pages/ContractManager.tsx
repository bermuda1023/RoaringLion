import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useRef, useState } from 'react';
import { api, apiUrl, fetchJson, postJson, type ContractFull, type ProgrammeProfile } from '../api/client';
import { CedentSuggestInput } from '../components/CedentSuggestInput';
import { CreatableCombobox } from '../components/CreatableCombobox';
import { CreditRatingSelect, StrictNameSelect } from '../components/StrictNameSelect';
import { ContractLayersEditor } from '../components/ContractLayersEditor';
import { UwMemoPanel } from '../components/UwMemoPanel';
import { SortableTh } from '../components/SortableTh';
import { ExposureMap, type ExposureMapPoint } from '../components/ExposureMap';
import { ProgrammeIntakePanel } from '../components/ProgrammeIntakePanel';
import { ProgrammeRateChange, type RateChangeComparison } from '../components/ProgrammeRateChange';
import { BurnAndClaims } from './BurnAndClaims';
import { fmtInt, fmtMoneyB, fmtMoneyM, fmtPct, fmtPts, fmtRatioPct } from '../utils/format';
import { displayedProgrammeRarc, NO_LOSS_FILE_NOTE } from '../utils/layerRollup';
import '../styles/kraken-workflows.css';
import { AuditTrail } from '../components/AuditTrail';
import { BindLayersDialog } from '../components/BindLayersDialog';
import { matchesNumberFilter, matchesTextFilter } from '../utils/tableFilter';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { layersLeftOutOfDealTotal, ourShareTitle, previewDealStatusChange, programmeLayerCount, programmeOurAmount } from '../utils/ourShare';
import {
  contactsForBroker,
  getDirectory,
  upsertBrokerCompany,
  upsertBrokerContact,
  withCurrentName,
} from '../settings/directory';
import { programmeBrokerName, programmeBrokerSearchText } from '../utils/programmeBroker';

export type DossierTab = 'profile' | 'layers' | 'notes' | 'pricing' | 'burnclaims' | 'exposure' | 'intake' | 'history';

interface LedgerColumn {
  key: string;
  label: string;
  title?: string;
  kind: 'text' | 'num' | 'select';
  get: (c: ContractFull) => string | number | null | undefined;
}

const layerCount = (c: ContractFull) => programmeLayerCount(c);
const BOUND_DEAL_STATUSES = new Set(['BOUND', 'BOUND_FOR_OPS']);
/** Percent shown in the new-deal form. Existing contracts keep the brokerage already saved. */
const NEW_DEAL_BROKERAGE_PCT = 10;

function isBoundDeal(status: string): boolean {
  return BOUND_DEAL_STATUSES.has(status);
}

function linePercentText(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '';
  return String(Math.round(value * 1000) / 10);
}

function parseEstimatedSignedPercent(raw: string): { ok: true; value: number | null } | { ok: false } {
  const trimmed = raw.trim();
  if (trimmed === '') return { ok: true, value: null };
  const pct = Number(trimmed);
  if (!Number.isFinite(pct) || pct < 0 || pct > 100) return { ok: false };
  return { ok: true, value: Math.round((pct / 100) * 1e6) / 1e6 };
}
const isHedgeContract = (c: { isHedge?: boolean; direction?: string }) =>
  Boolean(c.isHedge) || c.direction === 'EXTERNAL_RETRO' || c.direction === 'INTERNAL_CEDED';

/** Standard inwards UNL is in in-place retro. Inwards retro, ILWs, and outwards hedges are not. */
function retroEligibleDefault(direction: string, inwardsRetro: boolean, structure: string): boolean {
  if (direction === 'EXTERNAL_RETRO' || direction === 'INTERNAL_CEDED') return false;
  if (inwardsRetro || structure === 'ILW') return false;
  return true;
}

function followRetroDefault(
  current: boolean,
  prev: { direction: string; inwards: boolean; structure: string },
  next: { direction: string; inwards: boolean; structure: string },
): boolean {
  const wasDefault = current === retroEligibleDefault(prev.direction, prev.inwards, prev.structure);
  return wasDefault ? retroEligibleDefault(next.direction, next.inwards, next.structure) : current;
}
const contractTypeLabel = (c: {
  structure?: string;
  instrument?: string;
  isHedge?: boolean;
  direction?: string;
  isInwardsRetro?: boolean;
}) => {
  if (c.structure === 'ILW' || c.instrument === 'INDUSTRY_INDEX') return 'ILW';
  if (isHedgeContract(c) || c.isInwardsRetro) return 'Retro UNL';
  return 'UNL';
};

export const WORKFLOW_STAGES: Array<{ value: string; label: string; tip: string }> = [
  { value: 'SUBMISSION_IN', label: 'Submission In', tip: 'Broker pack / slip received and logged.' },
  { value: 'EXPOSURE_QC', label: 'Exposure QC', tip: 'Scrubbing SOV, loss runs, and EDM/CEDE portfolios.' },
  { value: 'MODELING_SENT', label: 'Sent to Modeling', tip: 'Queued with cat modeling team / RMS or AIR job running.' },
  { value: 'MODELING_BACK', label: 'Modeling Back', tip: 'Cat model YELT & EP results returned and loaded.' },
  { value: 'BURN_PARETO_READY', label: 'Burn / Pareto Ready', tip: 'Historical burn trended and Pareto/GPD tail curves fitted.' },
  { value: 'PRICING_COMPLETE', label: 'Pricing Complete', tip: 'DAG layers, technical pricing, and curve skews finalized.' },
  { value: 'NOTES_DONE', label: 'UW Notes Done', tip: '6-section Underwriting Committee memo completed.' },
  { value: 'WAITING_FOR_FOT', label: 'Waiting for FOT', tip: 'Indicative quote out; Firm Order Terms / final pricing not in yet.' },
  { value: 'FOT_RECEIVED', label: 'FOT Received', tip: 'Firm Order Terms received; awaiting line sign-off.' },
  { value: 'READY_TO_BIND', label: 'Ready to Bind', tip: 'Authorised line placed; awaiting final signed line & lock.' },
  { value: 'BOUND_BOOKED', label: 'Bound & Booked', tip: 'Bound live in book with locked EDM/CEDE modeling snapshot.' },
];

const WORKFLOW_STAGE_LABELS: Record<string, string> = Object.fromEntries(
  WORKFLOW_STAGES.map((s) => [s.value, s.label]),
);

function effectiveWorkflowStage(c: ContractFull): string {
  const saved = (c.profile?.workflowStage || '').trim().toUpperCase();
  if (saved && saved in WORKFLOW_STAGE_LABELS) return saved;
  const st = String(c.status || '').toUpperCase();
  if (st === 'BOUND' || st === 'BOUND_FOR_OPS') return 'BOUND_BOOKED';
  if (st === 'FIRM_ORDER') return 'FOT_RECEIVED';
  if (st === 'QUOTED') return 'WAITING_FOR_FOT';
  return 'SUBMISSION_IN';
}

// Numeric filters are entered in the units shown: percentages as 0–100, money in $M.
const LEDGER_COLUMNS: LedgerColumn[] = [
  { key: 'code', label: 'Code', title: 'Unique code', kind: 'text', get: (c) => c.profile?.uniqueCode || c.programmeId },
  { key: 'cedent', label: 'Cedent', kind: 'text', get: (c) => c.cedentName },
  { key: 'programme', label: 'Programme', kind: 'text', get: (c) => c.programmeName },
  { key: 'dir', label: 'Dir', title: 'Long (sell / assumed) vs Hedge (buy / ceded)', kind: 'select', get: (c) => (isHedgeContract(c) ? 'Hedge' : 'Long') },
  { key: 'type', label: 'Type', title: 'Programme basis (UNL, ILW, Retro UNL)', kind: 'select', get: (c) => contractTypeLabel(c) },
  { key: 'period', label: 'Fund', title: 'Renewal period', kind: 'text', get: (c) => c.renewalPeriod },
  {
    key: 'term',
    label: 'Incep / Exp',
    title: 'Programme inception and expiry dates (ISO YYYY-MM-DD)',
    kind: 'text',
    get: (c) => `${c.inceptionDate ?? ''} ${c.expiryDate ?? ''}`.trim(),
  },
  { key: 'uw', label: 'UW', title: 'Underwriter and office', kind: 'text', get: (c) => `${c.underwriter} (${c.office})` },
  { key: 'status', label: 'Status', title: 'Commercial contract status (drives portfolio rollups & capital)', kind: 'select', get: (c) => String(c.status) },
  { key: 'stage', label: 'Stage', title: 'Operational underwriting workflow stage (e.g. Sent to Modeling, Modeling Back, Waiting for FOT)', kind: 'select', get: (c) => WORKFLOW_STAGE_LABELS[effectiveWorkflowStage(c)] ?? effectiveWorkflowStage(c) },
  { key: 'written', label: 'Written', title: 'Written line, percent', kind: 'num', get: (c) => c.writtenLine * 100 },
  {
    key: 'estimated',
    label: 'Estimated signed',
    title: 'Estimated signed line, percent. Empty means unset: a deal that is not bound uses the written line, and a bound deal keeps the signed line.',
    kind: 'num',
    get: (c) => (c.estimatedSignedLine == null ? null : c.estimatedSignedLine * 100),
  },
  { key: 'signed', label: 'Signed', title: 'Signed line, percent', kind: 'num', get: (c) => c.signedLine * 100 },
  { key: 'brokerage', label: 'Brokerage', title: 'Saved brokerage, percent', kind: 'num', get: (c) => c.brokeragePct * 100 },
  { key: 'layers', label: 'Lyr', title: 'Number of layers', kind: 'num', get: (c) => layerCount(c) },
  {
    key: 'limit',
    label: 'Our Limit',
    title: 'Our limit, $M. Each layer’s 100% limit times our share (signed line when the deal is bound, planned, or closed; otherwise the estimated signed line, then a positive signed line, then the written line), summed.',
    kind: 'num',
    get: (c) => programmeOurAmount(c).ourLimit,
  },
  {
    key: 'prem',
    label: 'Our Premium',
    title: 'Our premium, $M. Each layer’s 100% deposit premium times the same share, summed.',
    kind: 'num',
    get: (c) => programmeOurAmount(c).ourPremium,
  },
  { key: 'rol', label: 'ROL', title: 'Rate on line, percent', kind: 'num', get: (c) => c.rol * 100 },
  {
    key: 'rarc',
    label: 'Stored RARC',
    title: 'Stored RARC, the entered rollup of the layers in the deal total. Bound layers once the deal is Bound; open layers otherwise. A leftover layer keeps its own typed rate and is not included. This is not the rate-change headline.',
    kind: 'num',
    get: (c) => displayedProgrammeRarc(c),
  },
];

/** Identifiers stay on so a filtered book can still be named. */
const LEDGER_PINNED = new Set(['code', 'cedent', 'programme']);
/** What fits a laptop screen without clipping the direction menu or the underwriter. */
const LEDGER_DEFAULT = new Set(['code', 'cedent', 'programme', 'dir', 'type', 'status', 'uw', 'limit', 'prem']);

interface NewDealLayer {
  layerCode: string;
  name: string;
  layerType: 'OCC_XL' | 'AGG_XL';
  limit: number | '';
  attachment: number | '';
  rolPct: number | '';
  brokeragePct: number | '';
  writtenPct: number | '';
  signedPct: number | '';
  rarcPct: string;
}

function emptyLayer(layerType: NewDealLayer['layerType'] = 'OCC_XL'): NewDealLayer {
  return {
    layerCode: '',
    name: '',
    layerType,
    limit: '',
    attachment: '',
    rolPct: '',
    brokeragePct: NEW_DEAL_BROKERAGE_PCT,
    writtenPct: '',
    signedPct: '',
    rarcPct: '',
  };
}

function draftNum(raw: string): number | '' {
  if (raw.trim() === '') return '';
  const n = Number(raw);
  return Number.isFinite(n) ? n : '';
}

function numOrNull(value: number | ''): number | null {
  return value === '' || !Number.isFinite(value) ? null : value;
}

interface RenewalChainRow {
  programmeId: string;
  uniqueCode: string;
  programmeName: string;
  treatyYear: number;
  renewalPeriod: string;
  status: string;
  priorContractId?: string | null;
  limit: number;
  attachment: number;
  depositPremium: number;
  rolPct: number;
  signedLine: number;
  rarcTotalPct: number | null;
  yoyLimitDeltaM?: number | null;
  yoyRolDeltaPts?: number | null;
  yoyPremiumDeltaM?: number | null;
  ourLimit?: number | null;
  ourPremium?: number | null;
  yoyOurLimitDeltaM?: number | null;
  yoyOurPremiumDeltaM?: number | null;
  isCurrent: boolean;
}

interface ContractDossier {
  contract: any;
  relatedProgrammes: {
    programmeId: string;
    uniqueCode: string;
    programmeName: string;
    treatyYear: number;
    renewalPeriod: string;
    status: string;
    limit: number;
    rol: number;
  }[];
  renewalChain: RenewalChainRow[];
  notes: {
    noteId: string;
    programmeId: string;
    cedentName: string;
    author: string;
    category: string;
    body: string;
    createdAt: string;
  }[];
  pricingLink: {
    graphId: string;
    graphVersion: number;
    computeMs: number;
    programmeLossRatio?: number | null;
    programmeExpectedLoss?: number | null;
    noLossData?: boolean;
    lossDataIncomplete?: boolean;
    programmeExpectedProfit?: number | null;
    programmeTechnicalPrice?: number | null;
    programmeAdequacyPct?: number | null;
    programmeMarginPct?: number | null;
    unadjustedNodes: any[];
    adjustedNodes: any[];
  };
  exposureLink: {
    programmeId: string;
    cedentName: string;
    programmeName: string;
    edmDatabaseName: string;
    totalTivM: number;
    granularTivM: Record<string, number>;
    serverName: string;
    currency?: string;
    locationCount?: number;
    linkedViaCatModelJob?: string | null;
    geographies?: ExposureMapPoint[];
  } | null;
  modelingLink: {
    simSet: any | null;
    upliftSet: any;
    modelRuns: any[];
  };
  rateChange?: RateChangeComparison | null;
  claimsCount: number;
  recentManifests: {
    manifestId: string;
    runType: string;
    createdAt: string;
    outputHash: string;
    isStale: boolean;
  }[];
}

export function ContractManager({
  onSelectProgramme,
  onOpenExposure,
  expectedCount,
  activeDossierId,
  activeDossierTab,
  onDossierRouteChange,
  focusNoteId,
}: {
  onSelectProgramme: (id: string) => void;
  onOpenExposure?: (id: string) => void;
  expectedCount?: number;
  activeDossierId?: string | null;
  activeDossierTab?: DossierTab;
  onDossierRouteChange?: (dossierId: string | null, tab: DossierTab) => void;
  focusNoteId?: string | null;
}) {
  const qc = useQueryClient();
  const [search, setSearch] = useState('');
  const [colFilters, setColFilters] = useState<Record<string, string>>({});
  const [shownCols, setShownCols] = useState<Set<string>>(() => new Set(LEDGER_DEFAULT));
  const [sort, setSort] = useState<TableSort | null>({ column: 'code', dir: 'asc' });
  const onLedgerSort = (column: string) => setSort((current) => toggleSort(current, column));
  const [uySort, setUySort] = useState<TableSort | null>(null);
  const [renewalSort, setRenewalSort] = useState<TableSort | null>(null);
  const [pricingSort, setPricingSort] = useState<TableSort | null>(null);
  const [modelSort, setModelSort] = useState<TableSort | null>(null);
  const [exposureSort, setExposureSort] = useState<TableSort | null>(null);
  const [manifestSort, setManifestSort] = useState<TableSort | null>(null);
  const onUySort = (column: string) => setUySort((current) => toggleSort(current, column));
  const onRenewalSort = (column: string) => setRenewalSort((current) => toggleSort(current, column));
  const onPricingSort = (column: string) => setPricingSort((current) => toggleSort(current, column));
  const onModelSort = (column: string) => setModelSort((current) => toggleSort(current, column));
  const onExposureSort = (column: string) => setExposureSort((current) => toggleSort(current, column));
  const onManifestSort = (column: string) => setManifestSort((current) => toggleSort(current, column));
  const [showNew, setShowNew] = useState(false);
  const [cedentName, setCedentName] = useState('');
  const [programmeName, setProgrammeName] = useState('');
  const [newDirection, setNewDirection] = useState<'ASSUMED' | 'EXTERNAL_RETRO'>('ASSUMED');
  const [newInwardsRetro, setNewInwardsRetro] = useState(false);
  const [newRetroEligible, setNewRetroEligible] = useState(true);
  const [newDealBasis, setNewDealBasis] = useState<'UNL' | 'ILW'>('UNL');
  const [newIlwTriggerType, setNewIlwTriggerType] = useState<'BINARY' | 'PRO_RATA' | 'AGGREGATE' | 'SECOND_EVENT'>('BINARY');
  const [newInceptionDate, setNewInceptionDate] = useState('');
  const [newExpiryDate, setNewExpiryDate] = useState('');
  const [newSnapshotDate, setNewSnapshotDate] = useState('');
  const [newLayers, setNewLayers] = useState<NewDealLayer[]>([emptyLayer()]);
  const [regionPeril, setRegionPeril] = useState('');

  // Nothing is open until a row is clicked (or linked via URL). The id is not read from or written to browser storage.
  const [activeId, setActiveIdState] = useState<string | null>(activeDossierId ?? null);
  const [dossierTab, setDossierTabState] = useState<DossierTab>(activeDossierTab ?? 'profile');
  const activeIdRef = useRef(activeId);
  const dossierTabRef = useRef(dossierTab);
  activeIdRef.current = activeId;
  dossierTabRef.current = dossierTab;

  useEffect(() => {
    if (activeDossierId !== undefined && activeDossierId !== activeIdRef.current) {
      activeIdRef.current = activeDossierId;
      setActiveIdState(activeDossierId);
    }
  }, [activeDossierId]);

  useEffect(() => {
    if (activeDossierTab !== undefined && activeDossierTab !== dossierTabRef.current) {
      dossierTabRef.current = activeDossierTab;
      setDossierTabState(activeDossierTab);
    }
  }, [activeDossierTab]);

  const setActiveId = (update: string | null | ((prev: string | null) => string | null)) => {
    const next = typeof update === 'function' ? update(activeIdRef.current) : update;
    if (next === activeIdRef.current) return;
    activeIdRef.current = next;
    setActiveIdState(next);
    onDossierRouteChange?.(next, dossierTabRef.current);
  };

  const setDossierTab = (next: DossierTab) => {
    if (next === dossierTabRef.current) return;
    dossierTabRef.current = next;
    setDossierTabState(next);
    onDossierRouteChange?.(activeIdRef.current, next);
  };
  const [draftProfileState, setDraftProfileState] = useState<{
    programmeId: string;
    profile: ProgrammeProfile;
  } | null>(null);
  const [draftDirection, setDraftDirection] = useState<'ASSUMED' | 'EXTERNAL_RETRO' | 'INTERNAL_CEDED'>('ASSUMED');
  const [draftInwardsRetro, setDraftInwardsRetro] = useState(false);
  const [draftRetroEligible, setDraftRetroEligible] = useState(true);
  const [draftStructure, setDraftStructure] = useState<string>('OCC_XL');
  const [draftStatus, setDraftStatus] = useState<string>('QUOTED');
  const [draftBroker, setDraftBroker] = useState<string>('');
  const [draftUnderwriter, setDraftUnderwriter] = useState<string>('');
  const [newContactEmail, setNewContactEmail] = useState('');
  const [newContactPhone, setNewContactPhone] = useState('');
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; code: string; name: string; status: string } | null>(null);
  const [deleteConfirmText, setDeleteConfirmText] = useState<string>('');
  const [deletePurgeCompletely, setDeletePurgeCompletely] = useState<boolean>(true);
  const [draftInceptionDate, setDraftInceptionDate] = useState<string>('');
  const [draftExpiryDate, setDraftExpiryDate] = useState<string>('');
  const [draftSnapshotDate, setDraftSnapshotDate] = useState<string>('');
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [estimatedDrafts, setEstimatedDrafts] = useState<Record<string, string>>({});

  // Underwriting notes composer
  const [noteScope, setNoteScope] = useState<'programme' | 'cedent'>('programme');
  const [noteCategory, setNoteCategory] = useState('UNDERWRITING');
  const [noteAuthor, setNoteAuthor] = useState('');
  const [noteBody, setNoteBody] = useState('');
  const [modelVendor, setModelVendor] = useState('RMS');

  const resetNewDeal = () => {
    setCedentName('');
    setProgrammeName('');
    setNewDirection('ASSUMED');
    setNewInwardsRetro(false);
    setNewRetroEligible(true);
    setNewDealBasis('UNL');
    setNewIlwTriggerType('BINARY');
    setNewInceptionDate('');
    setNewExpiryDate('');
    setNewSnapshotDate('');
    setNewLayers([emptyLayer()]);
    setRegionPeril('');
  };

  const contractsQ = useQuery({
    queryKey: ['contracts'],
    queryFn: () => api.listContracts(),
    refetchOnMount: 'always',
  });

  const directoryQ = useQuery({
    queryKey: ['directory-settings'],
    queryFn: getDirectory,
    staleTime: 30_000,
  });

  // If the header's programme count updated (e.g. after a backend redeploy or restart),
  // reconcile the contracts ledger immediately so counts never stay stuck on stale cached rows.
  const lastSyncAttemptRef = useRef<string>('');
  useEffect(() => {
    if (
      typeof expectedCount === 'number' &&
      contractsQ.data &&
      contractsQ.data.length !== expectedCount &&
      !contractsQ.isFetching
    ) {
      const key = `${contractsQ.data.length}->${expectedCount}`;
      if (lastSyncAttemptRef.current !== key) {
        lastSyncAttemptRef.current = key;
        contractsQ.refetch();
      }
    }
  }, [expectedCount, contractsQ.data, contractsQ.isFetching, contractsQ.refetch]);

  useEffect(() => {
    const rows = contractsQ.data;
    if (!rows || rows.length === 0 || contractsQ.isFetching) return;
    if (activeId !== null && !rows.some((c) => c.programmeId === activeId)) {
      setActiveId(null);
    }
    const cachedProgs = qc.getQueryData<unknown[]>(['programmes']);
    if (Array.isArray(cachedProgs) && cachedProgs.length !== rows.length) {
      qc.invalidateQueries({ queryKey: ['programmes'] });
    }
  }, [contractsQ.data, contractsQ.isFetching, activeId, qc]);

  const visibleLedgerColumns = LEDGER_COLUMNS.filter((col) => shownCols.has(col.key));
  const ledgerExpanded = LEDGER_COLUMNS.some((col) => shownCols.has(col.key) && !LEDGER_DEFAULT.has(col.key));
  const ledgerColSpan = visibleLedgerColumns.length + 1;
  const toggleLedgerColumn = (key: string) => {
    if (LEDGER_PINNED.has(key)) return;
    setShownCols((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const selectOptionsByCol: Record<string, string[]> = {
    status: Array.from(new Set((contractsQ.data ?? []).map((c) => String(c.status)))).sort(),
    stage: WORKFLOW_STAGES.map((s) => s.label),
    dir: ['Long', 'Hedge'],
    type: ['UNL', 'ILW', 'Retro UNL'],
  };
  const activeFilterCount = Object.values(colFilters).filter((v) => v.trim()).length;
  const visibleContracts = (() => {
    const q = search.trim().toLowerCase();
    const rows = (contractsQ.data ?? []).filter((c) => {
      if (q && !LEDGER_COLUMNS.some((col) => String(col.get(c) ?? '').toLowerCase().includes(q)) &&
        !programmeBrokerSearchText(c).toLowerCase().includes(q)) {
        return false;
      }
      return LEDGER_COLUMNS.every((col) => {
        const f = colFilters[col.key] ?? '';
        if (!f.trim()) return true;
        const v = col.get(c);
        if (col.kind === 'num') return matchesNumberFilter(v as number, f);
        if (col.kind === 'select') return String(v) === f;
        return matchesTextFilter(String(v ?? ''), f);
      });
    });
    return sortBy(rows, sort, (c, column) => {
      if (column === 'actions') return c.status !== 'BOUND' ? 'Bind' : 'Open DAG';
      const col = LEDGER_COLUMNS.find((x) => x.key === column);
      const value = col?.get(c);
      return value === '' ? null : value;
    });
  })();

  const dossierQ = useQuery({
    queryKey: ['contractDossier', activeId],
    queryFn: () => fetchJson<ContractDossier>(`/api/contracts/${activeId}/dossier`),
    enabled: Boolean(activeId),
  });

  const setDraftProfile = (next: ProgrammeProfile | null) => {
    const pid = dossierQ.data?.contract?.programmeId || activeId || '';
    setDraftProfileState(next && pid ? { programmeId: pid, profile: next } : null);
  };

  const draftProfile: ProgrammeProfile | null =
    (draftProfileState && draftProfileState.programmeId === dossierQ.data?.contract?.programmeId
      ? draftProfileState.profile
      : dossierQ.data?.contract?.profile) ?? null;

  useEffect(() => {
    if (dossierQ.data?.contract?.profile) {
      setDraftProfile(dossierQ.data.contract.profile);
      const rawDir = String(dossierQ.data.contract.direction || 'ASSUMED');
      setDraftDirection(
        rawDir === 'INTERNAL_CEDED' || rawDir === 'EXTERNAL_RETRO' ? rawDir : 'ASSUMED',
      );
      const inwards = Boolean(dossierQ.data.contract.isInwardsRetro) && rawDir === 'ASSUMED';
      const structure = String(dossierQ.data.contract.structure || 'OCC_XL');
      setDraftInwardsRetro(inwards);
      setDraftRetroEligible(
        typeof dossierQ.data.contract.retroEligible === 'boolean'
          ? dossierQ.data.contract.retroEligible
          : retroEligibleDefault(rawDir, inwards, structure),
      );
      setDraftStructure(structure);
      setDraftStatus(String(dossierQ.data.contract.status || 'QUOTED'));
      setDraftBroker(programmeBrokerName(dossierQ.data.contract));
      setDraftUnderwriter(String(dossierQ.data.contract.underwriter || ''));
      setNewContactEmail('');
      setNewContactPhone('');
      setDraftInceptionDate(String(dossierQ.data.contract.inceptionDate || `${dossierQ.data.contract.treatyYear || 2027}-01-01`));
      setDraftExpiryDate(String(dossierQ.data.contract.expiryDate || `${dossierQ.data.contract.treatyYear || 2027}-12-31`));
      setDraftSnapshotDate(String(dossierQ.data.contract.portfolioSnapshotDate || dossierQ.data.contract.inceptionDate || '2027-01-01'));
      setSavedMsg(null);
    }
  }, [dossierQ.data?.contract?.programmeId, dossierQ.data?.contract?.version]);

  const layerLimits = newLayers.map((l) => numOrNull(l.limit));
  const layerPremiums = newLayers.map((l) => {
    const limit = numOrNull(l.limit);
    const rol = numOrNull(l.rolPct);
    return limit != null && rol != null ? (limit * rol) / 100 : null;
  });
  const layerAttachments = newLayers.map((l) => numOrNull(l.attachment));
  const newDealTotals = {
    limit: layerLimits.every((v) => v != null) ? layerLimits.reduce((sum, v) => sum + (v ?? 0), 0) : null,
    premium: layerPremiums.every((v) => v != null)
      ? Number(layerPremiums.reduce((sum, v) => sum + (v ?? 0), 0).toFixed(4))
      : null,
    attachment: layerAttachments.every((v) => v != null) ? Math.min(...layerAttachments.map((v) => v ?? 0)) : null,
  };
  const pctOk = (v: number, max = 100) => Number.isFinite(v) && v >= 0 && v <= max;
  const rarcOk = (raw: string) => {
    if (raw.trim() === '') return true;
    const n = Number(raw);
    return Number.isFinite(n) && n >= -100 && n <= 500;
  };
  const newLayerCodesNormalized = newLayers.map((l) => l.layerCode.trim().toLowerCase());
  const newLayerCodesUnique =
    newLayerCodesNormalized.every(Boolean) && new Set(newLayerCodesNormalized).size === newLayerCodesNormalized.length;
  const newDatesFilled = Boolean(newInceptionDate) && Boolean(newExpiryDate);
  const newDateOrderInvalid = newDatesFilled && newExpiryDate < newInceptionDate;
  const newDatesValid = newDatesFilled && !newDateOrderInvalid;
  const draftDatesValid =
    Boolean(draftInceptionDate) && Boolean(draftExpiryDate) && draftExpiryDate >= draftInceptionDate;
  const snapshotRequired = newDealBasis === 'UNL' && newDirection === 'EXTERNAL_RETRO';
  const newDealValid =
    newDatesValid &&
    (!snapshotRequired || Boolean(newSnapshotDate)) &&
    regionPeril !== '' &&
    newLayerCodesUnique &&
    newLayers.every((l) => {
      const limit = numOrNull(l.limit);
      const attachment = numOrNull(l.attachment);
      const rol = numOrNull(l.rolPct);
      const brokerage = numOrNull(l.brokeragePct);
      const written = numOrNull(l.writtenPct);
      const signed = numOrNull(l.signedPct);
      return (
        limit != null &&
        limit > 0 &&
        attachment != null &&
        attachment >= 0 &&
        rol != null &&
        rol >= 0 &&
        brokerage != null &&
        pctOk(brokerage, 90) &&
        written != null &&
        pctOk(written) &&
        signed != null &&
        pctOk(signed) &&
        rarcOk(l.rarcPct)
      );
    }) &&
    cedentName.trim() &&
    programmeName.trim();
  const setNewLayer = (i: number, patch: Partial<NewDealLayer>) =>
    setNewLayers((ls) => ls.map((l, j) => (j === i ? { ...l, ...patch } : l)));

  const createMut = useMutation({
    mutationFn: () => {
      const isIlw = newDealBasis === 'ILW';
      const isHedge = newDirection === 'EXTERNAL_RETRO';
      const rps = regionPeril === 'ALL' ? [] : [regionPeril];
      const treatyYear = Number(newInceptionDate.slice(0, 4));
      return api.createContract({
        cedentName,
        programmeName,
        treatyYear,
        renewalPeriod: `MY${newInceptionDate.slice(2, 4)}`,
        office: 'BDA',
        underwriter: 'Lead Underwriter',
        broker: 'Broker A',
        status: 'QUOTED',
        direction: newDirection,
        isHedge,
        isInwardsRetro: !isHedge && newInwardsRetro,
        retroEligible: newRetroEligible,
        structure: isIlw ? 'ILW' : newLayers[0].layerType,
        instrument: isIlw ? 'INDUSTRY_INDEX' : 'UNL',
        inceptionDate: newInceptionDate,
        expiryDate: newExpiryDate,
        portfolioSnapshotDate: !isIlw && isHedge ? newSnapshotDate || null : null,
        limit: newDealTotals.limit ?? 0,
        attachment: newDealTotals.attachment ?? 0,
        depositPremium: newDealTotals.premium ?? 0,
        rol: newDealTotals.limit ? (newDealTotals.premium ?? 0) / newDealTotals.limit : 0,
        collateralRequired: isHedge
          ? 0
          : Number(
              newLayers
                .reduce((sum, l) => {
                  const lim = numOrNull(l.limit) ?? 0;
                  const prem = (lim * (numOrNull(l.rolPct) ?? 0)) / 100;
                  const share = Math.max(0, (numOrNull(l.signedPct) ?? 0) / 100);
                  return sum + Math.max(0, (lim - prem) * share);
                }, 0)
                .toFixed(4),
            ),
        layers: newLayers.map((l) => {
          const limit = numOrNull(l.limit) ?? 0;
          const attachment = numOrNull(l.attachment) ?? 0;
          const rolPct = numOrNull(l.rolPct) ?? 0;
          const brokeragePct = numOrNull(l.brokeragePct) ?? NEW_DEAL_BROKERAGE_PCT;
          const writtenPct = numOrNull(l.writtenPct) ?? 0;
          const signedPct = numOrNull(l.signedPct) ?? 0;
          return {
            layerCode: l.layerCode.trim() || undefined,
            name: l.name.trim() || undefined,
            layerType: isIlw ? 'ILW_OPTION' : l.layerType,
            limit,
            attachment,
            depositPremium: Number(((limit * rolPct) / 100).toFixed(4)),
            triggerType: isIlw ? newIlwTriggerType : undefined,
            brokeragePct: brokeragePct / 100,
            writtenLine: writtenPct / 100,
            signedLine: signedPct / 100,
            rarcPct: l.rarcPct.trim() === '' ? undefined : Number(l.rarcPct),
          };
        }),
        regionPerils: rps,
        perils: rps.length ? [rps[0].split('-').pop() || 'WS'] : ['WS', 'EQ'],
        ilwSpec: isIlw
          ? {
              industrySimSetId: 'ind-synth-cat-v1-100k',
              regionPerils: rps.length ? rps : ['ALL'],
              triggerType: newIlwTriggerType,
              triggerBn: numOrNull(newLayers[0].attachment) ?? 0,
              limitM: numOrNull(newLayers[0].limit) ?? 0,
              rol: (numOrNull(newLayers[0].rolPct) ?? 0) / 100,
              direction: newDirection,
            }
          : null,
      });
    },
    onSuccess: (created) => {
      setShowNew(false);
      resetNewDeal();
      setActiveId(created.programmeId);
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['graphTemplates'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
    },
  });

  const [bindTarget, setBindTarget] = useState<ContractFull | null>(null);

  const stageMut = useMutation({
    mutationFn: ({ id, workflowStage, version }: { id: string; workflowStage: string; version?: number }) =>
      api.updateContract(id, { workflowStage, expectedVersion: version }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['contractDossier'] });
    },
  });

  const saveEstimatedMut = useMutation({
    mutationFn: ({ id, value, version }: { id: string; value: number | null; version?: number }) =>
      api.updateContract(id, { estimatedSignedLine: value, expectedVersion: version }),
    onSuccess: (_saved, vars) => {
      setEstimatedDrafts((drafts) => {
        if (!(vars.id in drafts)) return drafts;
        const next = { ...drafts };
        delete next[vars.id];
        return next;
      });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['deal-analytics', vars.id] });
      qc.invalidateQueries({ queryKey: ['contractDossier', vars.id] });
    },
  });

  const saveProfileMut = useMutation({
    mutationFn: ({ id, patch }: { id: string; patch: Record<string, unknown> }) =>
      api.updateContract(id, patch),
    onSuccess: (_saved, vars) => {
      setSavedMsg('Programme profile and direction saved.');
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      qc.invalidateQueries({ queryKey: ['dagEval'] });
      qc.invalidateQueries({ queryKey: ['deal-analytics', vars.id] });
      qc.invalidateQueries({ queryKey: ['contractDossier', vars.id] });
    },
  });

  const handleSaveProfile = () => {
    if (!activeId) return;
    const isIlw = draftStructure === 'ILW';
    const isHedge = draftDirection === 'EXTERNAL_RETRO' || draftDirection === 'INTERNAL_CEDED';
    const profileToSave = draftProfile ?? dossierQ.data?.contract.profile ?? null;
    saveProfileMut.mutate({
      id: activeId,
      patch: {
        expectedVersion: dossierQ.data?.contract.version,
        direction: draftDirection,
        isHedge,
        isInwardsRetro: !isHedge && draftInwardsRetro,
        ...(isHedge ? {} : { retroEligible: draftRetroEligible }),
        structure: draftStructure,
        status: draftStatus,
        broker: draftBroker || undefined,
        underwriter: draftUnderwriter || undefined,
        instrument: isIlw ? 'INDUSTRY_INDEX' : 'UNL',
        inceptionDate: draftInceptionDate || null,
        expiryDate: draftExpiryDate || null,
        portfolioSnapshotDate: !isIlw && isHedge ? draftSnapshotDate || draftInceptionDate || '2027-01-01' : null,
        profile: profileToSave
          ? {
              ...profileToSave,
              uniqueCode: dossierQ.data?.contract.profile?.uniqueCode ?? profileToSave.uniqueCode,
              programCode: dossierQ.data?.contract.profile?.programCode ?? profileToSave.programCode,
              brokerGroup: draftBroker.trim() ? draftBroker.trim() : profileToSave.brokerGroup,
            }
          : profileToSave,
      },
    });
  };

  const addNoteMut = useMutation({
    mutationFn: () =>
      postJson(`/api/contracts/${activeId}/notes`, {
        author: noteAuthor,
        category: noteCategory,
        body: noteBody,
      }),
    onSuccess: () => {
      setNoteBody('');
      qc.invalidateQueries({ queryKey: ['contractDossier', activeId] });
    },
  });

  const triggerModelMut = useMutation({
    mutationFn: () => {
      if (!activeId) return Promise.resolve(null);
      return postJson('/api/model-runs', {
        vendor: modelVendor,
        programmeId: activeId,
        edmDatabaseName: dossierQ.data?.exposureLink?.edmDatabaseName || '',
        numTrials: 20000,
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['contractDossier', activeId] });
      qc.invalidateQueries({ queryKey: ['modelRuns'] });
      qc.invalidateQueries({ queryKey: ['simSets'] });
    },
  });

  const linkPriorMut = useMutation({
    mutationFn: (priorContractId: string | null) =>
      postJson(`/api/contracts/${activeId}/link-prior`, { priorContractId }),
    onSuccess: () => {
      setSavedMsg('Year-over-year renewal link updated.');
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['contractDossier', activeId] });
    },
  });

  const deleteProgrammeMut = useMutation({
    mutationFn: ({ id, purgeCompletely, forceBound }: { id: string; purgeCompletely: boolean; forceBound: boolean }) =>
      fetchJson<{ deleted: boolean; programmeId: string }>(
        `/api/contracts/${encodeURIComponent(id)}?purgeCompletely=${purgeCompletely}&forceBound=${forceBound}`,
        { method: 'DELETE' },
      ),
    onSuccess: (_res, vars) => {
      setDeleteTarget(null);
      setDeleteConfirmText('');
      if (activeId === vars.id) {
        setActiveId(null);
      }
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      qc.invalidateQueries({ queryKey: ['optimizerCandidates'] });
      qc.invalidateQueries({ queryKey: ['eeProgs'] });
      qc.invalidateQueries({ queryKey: ['health'] });
    },
  });

  const renewMut = useMutation({
    mutationFn: () => postJson<any>(`/api/contracts/${activeId}/renew`, {}),
    onSuccess: (created) => {
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['ai-drafts'] });
      if (created?.programmeId) {
        setActiveId(created.programmeId);
        setSavedMsg(`Renewed into ${created.treatyYear} (${created.profile?.uniqueCode || created.programmeId}) and linked YoY.`);
      }
    },
  });

  const d = dossierQ.data;
  const dossierOurs = d?.contract ? programmeOurAmount(d.contract) : null;
  const dealStatusPreview = d?.contract ? previewDealStatusChange(d.contract, draftStatus) : null;
  const dossierLeftOut = d?.contract ? layersLeftOutOfDealTotal(d.contract) : [];
  const visibleNotes =
    d?.notes.filter((n) => (noteScope === 'cedent' ? true : n.programmeId === activeId)) ?? [];
  const visibleNoteKey = visibleNotes.map((n) => n.noteId).join('\0');

  useEffect(() => {
    if (!focusNoteId || dossierTab !== 'notes') return;
    const node = document.querySelector(`[data-note-id="${CSS.escape(focusNoteId)}"]`);
    if (node instanceof HTMLElement) node.scrollIntoView({ block: 'nearest' });
  }, [focusNoteId, dossierTab, visibleNoteKey]);

  const termAdjNodes = (d?.pricingLink.adjustedNodes ?? []).filter((n) =>
    ['OCC_XL', 'AGG_XL', 'QUOTA_SHARE', 'AGG_QUOTA_SHARE', 'SURPLUS_SHARE', 'CASCADING_TOWER', 'ILW_OPTION'].includes(n.nodeType),
  );
  const unadjById = Object.fromEntries((d?.pricingLink.unadjustedNodes ?? []).map((n) => [n.nodeId, n]));
  const noLossData = d?.pricingLink.noLossData === true;
  const lossDataIncomplete = d?.pricingLink.lossDataIncomplete === true;
  const statedEl = d?.pricingLink.programmeExpectedLoss;
  const totalAdjEl: number | null = noLossData
    ? null
    : statedEl != null
      ? Number(statedEl)
      : termAdjNodes.reduce((s, n) => s + Number(n.el ?? 0), 0);
  const programmeLossRatio: number | null = noLossData ? null : (d?.pricingLink.programmeLossRatio ?? null);
  const programmeRarc = d?.contract ? displayedProgrammeRarc(d.contract) : null;
  const hasPriorYear = Boolean(d?.contract?.priorContractId);
  const headlineView = d?.rateChange?.views?.ADJUSTED;
  const headlineLabel = d?.rateChange?.headlineLabel || 'Power curve (log EL% vs log ROL%)';
  const headlinePct = hasPriorYear && headlineView?.headlinePct != null ? headlineView.headlinePct : null;
  const headlineDetail = !hasPriorYear
    ? 'No prior year'
    : d?.rateChange?.unavailableReason
      || (headlinePct != null
        ? headlineLabel
        : headlineView?.headlineUnavailable
          || `${headlineLabel} cannot be calculated. No other method was substituted.`);
  const rateNotes = (d?.notes ?? []).filter((note) => /rate change/i.test(note.body ?? ''));

  return (
    <>
      <div className="card kraken-ledger">
        <div className="card-title">
          <span>
            Programme Ledger
            <span className="badge" style={{ marginLeft: 4 }}>
              {visibleContracts.length} of {contractsQ.data?.length ?? 0}
            </span>
          </span>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <input
              placeholder="Search all columns…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ width: 200 }}
            />
            {activeFilterCount > 0 && (
              <button className="btn btn-ghost" onClick={() => setColFilters({})}>
                Clear filters ({activeFilterCount})
              </button>
            )}
            <button
              className="btn"
              onClick={() => {
                if (!showNew) resetNewDeal();
                setShowNew((v) => !v);
              }}
            >
              {showNew ? 'Cancel' : '+ New Deal'}
            </button>
          </div>
        </div>

        {contractsQ.isError && (
          <div className="error-banner" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
            <span>
              Could not load contracts ledger: {String((contractsQ.error as Error)?.message ?? 'Network error')}
              {contractsQ.data?.length ? ` (showing ${contractsQ.data.length} cached)` : ''}
            </span>
            <button className="btn btn-ghost" onClick={() => contractsQ.refetch()}>
              Retry
            </button>
          </div>
        )}

        {(createMut.error || saveEstimatedMut.error || addNoteMut.error || linkPriorMut.error) && (
          <div className="error-banner" role="alert">
            {String(
              ((createMut.error ?? saveEstimatedMut.error ?? addNoteMut.error ?? linkPriorMut.error) as Error)
                .message,
            )}
          </div>
        )}

        {showNew && (
          <div
            style={{
              display: 'flex',
              gap: 8,
              flexWrap: 'wrap',
              padding: 10,
              background: 'var(--surface-sunken)',
              borderRadius: 6,
              marginBottom: 12,
              border: '1px solid var(--border-strong)',
            }}
          >
            <CedentSuggestInput
              value={cedentName}
              onChange={setCedentName}
              storedNames={(contractsQ.data ?? []).map((c) => c.cedentName)}
            />
            <input
              value={programmeName}
              onChange={(e) => setProgrammeName(e.target.value)}
              placeholder="Programme Name"
              autoComplete="off"
              style={{ width: 180 }}
            />
            <select
              aria-label="Deal direction"
              value={newDirection}
              onChange={(e) => {
                const nextDir = e.target.value as 'ASSUMED' | 'EXTERNAL_RETRO';
                const structure = newDealBasis === 'ILW' ? 'ILW' : 'OCC_XL';
                setNewRetroEligible((current) =>
                  followRetroDefault(
                    current,
                    { direction: newDirection, inwards: newInwardsRetro, structure },
                    { direction: nextDir, inwards: nextDir === 'ASSUMED' && newInwardsRetro, structure },
                  ),
                );
                setNewDirection(nextDir);
                if (nextDir === 'EXTERNAL_RETRO' && newDealBasis === 'UNL') {
                  setRegionPeril('ALL');
                }
              }}
            >
              <option value="ASSUMED">Long (Sell / Assumed)</option>
              <option value="EXTERNAL_RETRO">Hedge (Buy / Ceded)</option>
            </select>
            {newDirection === 'ASSUMED' && (
              <select
                aria-label="New programme business type"
                value={newInwardsRetro ? 'INWARDS_RETRO' : 'REINSURANCE'}
                onChange={(e) => {
                  const inwards = e.target.value === 'INWARDS_RETRO';
                  const structure = newDealBasis === 'ILW' ? 'ILW' : 'OCC_XL';
                  setNewRetroEligible((current) =>
                    followRetroDefault(
                      current,
                      { direction: newDirection, inwards: newInwardsRetro, structure },
                      { direction: newDirection, inwards, structure },
                    ),
                  );
                  setNewInwardsRetro(inwards);
                }}
              >
              <option value="REINSURANCE">Reinsurance</option>
              <option value="INWARDS_RETRO">Inwards retro</option>
            </select>
            )}
            {newDirection === 'ASSUMED' && (
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--text-muted)' }}>
                <input
                  type="checkbox"
                  aria-label="New deal eligible for in-place retro"
                  data-testid="new-retro-eligible"
                  checked={newRetroEligible}
                  onChange={(e) => setNewRetroEligible(e.target.checked)}
                />
                Eligible for in-place retro
              </label>
            )}
            <select
              aria-label="Programme basis"
              value={newDealBasis}
              onChange={(e) => {
                const next = e.target.value as 'UNL' | 'ILW';
                const prevStructure = newDealBasis === 'ILW' ? 'ILW' : 'OCC_XL';
                const nextStructure = next === 'ILW' ? 'ILW' : 'OCC_XL';
                setNewRetroEligible((current) =>
                  followRetroDefault(
                    current,
                    { direction: newDirection, inwards: newInwardsRetro, structure: prevStructure },
                    { direction: newDirection, inwards: newInwardsRetro, structure: nextStructure },
                  ),
                );
                setNewDealBasis(next);
              }}
            >
              <option value="UNL">Treaty (UNL)</option>
              <option value="ILW">ILW (Industry Index)</option>
            </select>
            {newDealBasis === 'ILW' && (
              <select
                aria-label="ILW trigger type"
                value={newIlwTriggerType}
                onChange={(e) =>
                  setNewIlwTriggerType(e.target.value as 'BINARY' | 'PRO_RATA' | 'AGGREGATE' | 'SECOND_EVENT')
                }
              >
                <option value="BINARY">Binary Trigger</option>
                <option value="PRO_RATA">Pro-Rata Trigger</option>
                <option value="AGGREGATE">Aggregate Trigger</option>
                <option value="SECOND_EVENT">Second Event</option>
              </select>
            )}
            {newDealBasis === 'UNL' && newDirection === 'EXTERNAL_RETRO' && (
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, color: 'var(--text-muted)' }}>
                UNL Snapshot As-Of
                <input
                  type="date"
                  value={newSnapshotDate}
                  onChange={(e) => setNewSnapshotDate(e.target.value)}
                  style={{ width: 136 }}
                />
              </label>
            )}
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, color: 'var(--text-muted)' }}>
              Inception
              <input
                type="date"
                aria-label="New deal inception date"
                autoComplete="off"
                value={newInceptionDate}
                onChange={(e) => setNewInceptionDate(e.target.value)}
                style={{ width: 132 }}
              />
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, color: 'var(--text-muted)' }}>
              Expiry
              <input
                type="date"
                aria-label="New deal expiry date"
                autoComplete="off"
                value={newExpiryDate}
                onChange={(e) => setNewExpiryDate(e.target.value)}
                style={{ width: 132 }}
              />
            </label>
            {newDateOrderInvalid && (
              <span style={{ fontSize: 11, color: 'var(--negative)', alignSelf: 'center' }}>
                Expiry date must be on or after inception date.
              </span>
            )}
            <select aria-label="Initial region peril filter" value={regionPeril} onChange={(e) => setRegionPeril(e.target.value)}>
              <option value="">Region peril</option>
              <option value="ALL">All Zones &amp; Perils (Unfiltered)</option>
              <option value="US-FL-WS">US-FL-WS</option>
              <option value="US-TX-WS">US-TX-WS</option>
              <option value="US-SE-WS">US-SE-WS</option>
              <option value="US-NE-WS">US-NE-WS</option>
              <option value="US-CA-EQ">US-CA-EQ</option>
              <option value="US-PNW-EQ">US-PNW-EQ</option>
              <option value="US-MW-CS">US-MW-CS</option>
              <option value="US-CA-WF">US-CA-WF</option>
              <option value="EU-DE-WS">EU-DE-WS</option>
              <option value="JP-TY-WS">JP-TY-WS</option>
              <option value="JP-KANTO-EQ">JP-KANTO-EQ</option>
              <option value="AU-QLD-WS">AU-QLD-WS</option>
              <option value="GL-CY-CY">GL-CY-CY</option>
            </select>
            <div style={{ width: '100%', fontSize: 11, color: 'var(--teal)' }}>
              {newDealBasis === 'ILW'
                ? 'DAG Auto-Wire: connects directly to the Industry Loss Run with all industry perils & regions available on the filter.'
                : newDirection === 'EXTERNAL_RETRO'
                  ? `DAG Auto-Wire: connects directly to our own UNL Portfolio Snapshot${newSnapshotDate ? ` as of ${newSnapshotDate}` : ''}.`
                  : 'DAG Auto-Wire: connects to standard cedent UNL Loss Source.'}
            </div>
            <div className="layer-rows">
              {newLayers.map((l, i) => {
                const limit = numOrNull(l.limit);
                const rol = numOrNull(l.rolPct);
                const signed = numOrNull(l.signedPct);
                const written = numOrNull(l.writtenPct);
                const prem = limit != null && rol != null ? (limit * rol) / 100 : null;
                const ours = prem != null && signed != null ? (prem * signed) / 100 : null;
                return (
                <div className="layer-row" key={i}>
                  <label>
                    Layer ID
                    <input
                      value={l.layerCode}
                      placeholder={`L${i + 1}`}
                      autoComplete="off"
                      onChange={(e) => setNewLayer(i, { layerCode: e.target.value })}
                      className="mono"
                      style={{ width: 72 }}
                    />
                  </label>
                  <label>
                    Layer {i + 1}
                    <input
                      value={l.name}
                      placeholder={
                        newDealBasis === 'ILW'
                          ? `${i + 1}${['st', 'nd', 'rd'][i] ?? 'th'} ILW`
                          : `${i + 1}${['st', 'nd', 'rd'][i] ?? 'th'} ${l.layerType === 'AGG_XL' ? 'Agg' : 'Cat'} XL`
                      }
                      autoComplete="off"
                      onChange={(e) => setNewLayer(i, { name: e.target.value })}
                      style={{ width: 150 }}
                    />
                  </label>
                  {newDealBasis !== 'ILW' && (
                    <label>
                      Type
                      <select value={l.layerType} onChange={(e) => setNewLayer(i, { layerType: e.target.value as NewDealLayer['layerType'] })}>
                        <option value="OCC_XL">Occurrence XL</option>
                        <option value="AGG_XL">Aggregate XL</option>
                      </select>
                    </label>
                  )}
                  <label>
                    Limit ($M)
                    <input type="number" value={l.limit} onChange={(e) => setNewLayer(i, { limit: draftNum(e.target.value) })} style={{ width: 72 }} />
                  </label>
                  <label>
                    {newDealBasis === 'ILW' ? 'Trigger ($B)' : 'Xs ($M)'}
                    <input type="number" value={l.attachment} onChange={(e) => setNewLayer(i, { attachment: draftNum(e.target.value) })} style={{ width: 72 }} />
                  </label>
                  <label>
                    ROL (%)
                    <input type="number" step="0.5" value={l.rolPct} onChange={(e) => setNewLayer(i, { rolPct: draftNum(e.target.value) })} style={{ width: 64 }} />
                  </label>
                  <label>
                    Brokerage (%)
                    <input type="number" step="0.5" value={l.brokeragePct} onChange={(e) => setNewLayer(i, { brokeragePct: draftNum(e.target.value) })} style={{ width: 64 }} />
                  </label>
                  <label>
                    Written (%)
                    <input type="number" step="0.5" value={l.writtenPct} onChange={(e) => setNewLayer(i, { writtenPct: draftNum(e.target.value) })} style={{ width: 64 }} />
                  </label>
                  <label>
                    Signed (%)
                    <input type="number" step="0.5" value={l.signedPct} onChange={(e) => setNewLayer(i, { signedPct: draftNum(e.target.value) })} style={{ width: 64 }} />
                  </label>
                  <label>
                    RARC (%)
                    <input type="number" step="0.1" placeholder="0" value={l.rarcPct} onChange={(e) => setNewLayer(i, { rarcPct: e.target.value })} style={{ width: 64 }} />
                  </label>
                  <span style={{ fontSize: 11, color: 'var(--text-muted)', paddingBottom: 8, minWidth: 120, lineHeight: 1.4 }}>
                    Prem {fmtMoneyM(prem, 2)}
                    <br />
                    Our {fmtMoneyM(ours, 2)}
                    {signed != null && written != null && signed > written && <span style={{ color: 'var(--warning, #e0a43a)' }}> · signed &gt; written</span>}
                  </span>
                  <button
                    className="icon-btn"
                    style={{ marginBottom: 3 }}
                    title="Remove layer"
                    aria-label={`Remove layer ${i + 1}`}
                    disabled={newLayers.length <= 1}
                    onClick={() => setNewLayers((ls) => ls.filter((_, j) => j !== i))}
                  >
                    ×
                  </button>
                </div>
                );
              })}
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <button className="btn btn-ghost" onClick={() => setNewLayers((ls) => [...ls, emptyLayer(ls[ls.length - 1]?.layerType)])}>
                  + Add layer
                </button>
                {newLayerCodesNormalized.some(Boolean) && !newLayerCodesUnique && (
                  <span style={{ fontSize: 11, color: 'var(--negative)' }}>Each layer needs a unique Layer ID.</span>
                )}
                <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  {newLayers.length} layer{newLayers.length > 1 ? 's' : ''} · {fmtMoneyM(newDealTotals.limit, 1)} limit ·{' '}
                  {fmtMoneyM(newDealTotals.premium, 2)} premium ·{' '}
                  {newDealTotals.limit && newDealTotals.premium != null
                    ? fmtRatioPct(newDealTotals.premium / newDealTotals.limit, 1)
                    : '—'}{' '}
                  ROL
                </span>
                <button className="btn" style={{ marginLeft: 'auto' }} onClick={() => createMut.mutate()} disabled={!newDealValid || createMut.isPending}>
                  {createMut.isPending ? 'Saving…' : 'Save Contract'}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Operational Workflow Stage Queue Filter Strip */}
        {(contractsQ.data?.length ?? 0) > 0 && (() => {
          const counts: Record<string, number> = {};
          for (const item of contractsQ.data ?? []) {
            const st = effectiveWorkflowStage(item);
            counts[st] = (counts[st] ?? 0) + 1;
          }
          const activeStageFilter = colFilters.stage ?? '';
          return (
            <div
              data-testid="workflow-stage-filter-bar"
              style={{
                display: 'flex',
                gap: 6,
                flexWrap: 'wrap',
                alignItems: 'center',
                marginBottom: 10,
              }}
            >
              <span
                style={{ fontSize: 11, fontWeight: 600, color: 'var(--text-muted)', marginRight: 2 }}
                title="Filter deals by operational platform workflow stage (separate from commercial Status)."
              >
                Workflow Queue:
              </span>
              <button
                type="button"
                className={!activeStageFilter ? 'btn' : 'btn btn-ghost'}
                style={{ fontSize: 10.5, padding: '2px 8px' }}
                onClick={() => setColFilters((f) => ({ ...f, stage: '' }))}
              >
                All ({contractsQ.data?.length ?? 0})
              </button>
              {WORKFLOW_STAGES.filter((s) => (counts[s.value] ?? 0) > 0).map((s) => {
                const isOn = activeStageFilter === s.label;
                return (
                  <button
                    key={s.value}
                    type="button"
                    className={isOn ? 'btn' : 'btn btn-ghost'}
                    style={{ fontSize: 10.5, padding: '2px 8px' }}
                    title={s.tip}
                    onClick={() => setColFilters((f) => ({ ...f, stage: isOn ? '' : s.label }))}
                  >
                    {s.label} ({counts[s.value]})
                  </button>
                );
              })}
            </div>
          );
        })()}

        <details className="ledger-columns">
          <summary>More columns</summary>
          <div className="ledger-column-list" role="group" aria-label="Ledger columns">
            {LEDGER_COLUMNS.map((col) => {
              const pinned = LEDGER_PINNED.has(col.key);
              return (
                <label key={col.key}>
                  <input
                    type="checkbox"
                    checked={shownCols.has(col.key)}
                    disabled={pinned}
                    onChange={() => toggleLedgerColumn(col.key)}
                  />
                  {col.label}
                </label>
              );
            })}
          </div>
        </details>

        <div className="table-wrap">
          <table className={`ledger-table dense-table${ledgerExpanded ? ' ledger-expanded' : ''}`} data-testid="deal-list">
            <colgroup>
              {visibleLedgerColumns.map((col) => (
                <col key={col.key} className={`col-${col.key}`} />
              ))}
              <col className="col-actions" />
            </colgroup>
            <thead>
              <tr>
                {visibleLedgerColumns.map((col) => (
                  <SortableTh
                    key={col.key}
                    column={col.key}
                    sort={sort}
                    onSort={onLedgerSort}
                    className={col.kind === 'num' ? 'num' : undefined}
                    title={col.title}
                  >
                    {col.label}
                  </SortableTh>
                ))}
                <SortableTh column="actions" sort={sort} onSort={onLedgerSort} className="num">
                  Actions
                </SortableTh>
              </tr>
              <tr className="filter-row">
                {visibleLedgerColumns.map((col) => (
                  <th key={col.key} data-col={col.key} data-label={col.label}>
                    {col.kind === 'select' ? (
                      <select
                        className="col-filter"
                        aria-label={`Filter ${col.label}`}
                        value={colFilters[col.key] ?? ''}
                        onChange={(e) => setColFilters((f) => ({ ...f, [col.key]: e.target.value }))}
                      >
                        <option value="">All</option>
                        {(selectOptionsByCol[col.key] ?? []).map((opt) => (
                          <option key={opt} value={opt}>
                            {opt}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        className="col-filter"
                        aria-label={`Filter ${col.label}`}
                        placeholder={col.kind === 'num' ? '> < a-b' : 'Filter'}
                        title={col.kind === 'num' ? 'e.g. >50, <=20, 10-30 or an exact value' : 'Contains…'}
                        value={colFilters[col.key] ?? ''}
                        onChange={(e) => setColFilters((f) => ({ ...f, [col.key]: e.target.value }))}
                        style={col.kind === 'num' ? { textAlign: 'right' } : undefined}
                      />
                    )}
                  </th>
                ))}
                <th data-col="actions" />
              </tr>
            </thead>
            <tbody>
              {visibleContracts.length === 0 && (
                <tr>
                  <td colSpan={ledgerColSpan} className="empty-cell">
                    No programmes match these filters.
                  </td>
                </tr>
              )}
              {visibleContracts.map((c) => {
                const isSelected = c.programmeId === activeId;
                const rarc = displayedProgrammeRarc(c);
                const ours = programmeOurAmount(c);
                const hedge = isHedgeContract(c);
                const typeLbl = contractTypeLabel(c);
                return (
                  <Fragment key={c.programmeId}>
                  <tr
                    onClick={() => setActiveId((prev) => (prev === c.programmeId ? null : c.programmeId))}
                    className={isSelected ? 'row-selected' : undefined}
                    style={{ cursor: 'pointer' }}
                    aria-expanded={isSelected}
                  >
                    {visibleLedgerColumns.map((col) => {
                      switch (col.key) {
                        case 'code':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} className="mono" style={{ color: 'var(--accent-soft)' }}>
                              <span className="row-chevron" aria-hidden="true">{isSelected ? '▾' : '▸'}</span>
                              <button
                                type="button"
                                aria-expanded={isSelected}
                                aria-label={`${isSelected ? 'Close' : 'Open'} dossier for ${c.profile?.uniqueCode || c.programmeId}`}
                                onClick={(event) => {
                                  event.stopPropagation();
                                  setActiveId((prev) => (prev === c.programmeId ? null : c.programmeId));
                                }}
                                style={{ background: 'none', border: 'none', padding: 0, color: 'inherit', font: 'inherit', cursor: 'pointer' }}
                              >
                                {c.profile?.uniqueCode || c.programmeId}
                              </button>
                            </td>
                          );
                        case 'cedent':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} style={{ fontWeight: 600 }} title={c.cedentName}>
                              <span className="ledger-clip">{c.cedentName}</span>
                            </td>
                          );
                        case 'programme':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} title={c.programmeName}>
                              <span className="ledger-clip">{c.programmeName}</span>
                            </td>
                          );
                        case 'dir':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label}>
                              <span className="dir-text">{hedge ? 'Hedge' : 'Long'}</span>
                            </td>
                          );
                        case 'type':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label}>
                              <span className={`badge ${typeLbl === 'ILW' ? 'badge-ilw' : ''}`}>{typeLbl}</span>
                            </td>
                          );
                        case 'period':
                          return <td key={col.key} data-col={col.key} data-label={col.label}>{c.renewalPeriod}</td>;
                        case 'term':
                          return (
                            <td
                              key={col.key}
                              data-col={col.key} data-label={col.label}
                              className="mono"
                              title={`Inception: ${c.inceptionDate || '—'} · Expiry: ${c.expiryDate || '—'}`}
                            >
                              <div>{c.inceptionDate || '—'}</div>
                              <div>{c.expiryDate || '—'}</div>
                            </td>
                          );
                        case 'uw':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} className="ledger-uw" title={`${c.underwriter} (${c.office})`}>
                              <span className="ledger-uw-name">{c.underwriter}</span>
                              <span className="ledger-uw-office">{c.office}</span>
                            </td>
                          );
                        case 'status':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label}>
                              <span className={`badge status-${String(c.status).toLowerCase()}`}>{c.status}</span>
                            </td>
                          );
                        case 'stage':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} onClick={(e) => e.stopPropagation()}>
                              <select
                                aria-label={`Workflow stage for ${c.programmeName}`}
                                value={effectiveWorkflowStage(c)}
                                disabled={stageMut.isPending}
                                title={
                                  WORKFLOW_STAGES.find((s) => s.value === effectiveWorkflowStage(c))?.tip ??
                                  'Operational underwriting workflow stage'
                                }
                                onChange={(e) =>
                                  stageMut.mutate({ id: c.programmeId, workflowStage: e.target.value, version: c.version })
                                }
                              >
                                {WORKFLOW_STAGES.map((st) => (
                                  <option key={st.value} value={st.value}>
                                    {st.label}
                                  </option>
                                ))}
                              </select>
                            </td>
                          );
                        case 'written':
                          return <td key={col.key} data-col={col.key} data-label={col.label} className="num">{fmtRatioPct(c.writtenLine, 1)}</td>;
                        case 'estimated':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} className="num" onClick={(e) => e.stopPropagation()}>
                              <input
                                type="number"
                                min={0}
                                max={100}
                                step={0.1}
                                inputMode="decimal"
                                className="cell-input ledger-line-input"
                                aria-label={`Estimated signed percent for ${c.cedentName}`}
                                data-testid={`estimated-signed-${c.programmeId}`}
                                placeholder="—"
                                title={
                                  c.estimatedSignedLine != null
                                    ? 'Estimated signed line saved on this contract'
                                    : isBoundDeal(String(c.status))
                                      ? 'Unset. This bound deal keeps the signed line.'
                                      : 'Unset. This deal uses the written line until an estimated signed line is saved.'
                                }
                                value={estimatedDrafts[c.programmeId] ?? linePercentText(c.estimatedSignedLine)}
                                disabled={saveEstimatedMut.isPending && saveEstimatedMut.variables?.id === c.programmeId}
                                onChange={(e) => setEstimatedDrafts((drafts) => ({ ...drafts, [c.programmeId]: e.target.value }))}
                                onBlur={() => {
                                  if (!(c.programmeId in estimatedDrafts)) return;
                                  const parsed = parseEstimatedSignedPercent(estimatedDrafts[c.programmeId]);
                                  if (!parsed.ok) {
                                    setEstimatedDrafts((drafts) => {
                                      const next = { ...drafts };
                                      delete next[c.programmeId];
                                      return next;
                                    });
                                    return;
                                  }
                                  const current = c.estimatedSignedLine ?? null;
                                  const nextValue = parsed.value;
                                  const unchanged =
                                    current == null
                                      ? nextValue == null
                                      : nextValue != null && Math.abs(current - nextValue) < 1e-6;
                                  if (unchanged) {
                                    setEstimatedDrafts((drafts) => {
                                      const next = { ...drafts };
                                      delete next[c.programmeId];
                                      return next;
                                    });
                                    return;
                                  }
                                  saveEstimatedMut.mutate({ id: c.programmeId, value: nextValue, version: c.version });
                                }}
                              />
                            </td>
                          );
                        case 'signed':
                          return <td key={col.key} data-col={col.key} data-label={col.label} className="num">{fmtRatioPct(c.signedLine, 1)}</td>;
                        case 'brokerage':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} className="num" data-testid={`brokerage-${c.programmeId}`} title="Saved brokerage">
                              {fmtRatioPct(c.brokeragePct, 1)}
                            </td>
                          );
                        case 'layers':
                          return <td key={col.key} data-col={col.key} data-label={col.label} className="num">{layerCount(c)}</td>;
                        case 'limit':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} className="num" title={ourShareTitle(ours, 'limit')}>
                              {fmtMoneyM(ours.ourLimit, 1)}
                            </td>
                          );
                        case 'prem':
                          return (
                            <td key={col.key} data-col={col.key} data-label={col.label} className="num" title={ourShareTitle(ours, 'premium')}>
                              {fmtMoneyM(ours.ourPremium, 2)}
                            </td>
                          );
                        case 'rol':
                          return <td key={col.key} data-col={col.key} data-label={col.label} className="num">{fmtRatioPct(c.rol, 2)}</td>;
                        case 'rarc':
                          return (
                            <td
                              key={col.key}
                              data-col={col.key}
                              data-label={col.label}
                              className="num"
                              style={{ color: rarc == null ? 'var(--text-muted)' : rarc >= 0 ? 'var(--positive)' : 'var(--negative)', fontWeight: 600 }}
                            >
                              {rarc == null ? 'not entered' : fmtPct(rarc, 1, { signed: true })}
                            </td>
                          );
                        default:
                          return <td key={col.key} data-col={col.key} data-label={col.label} />;
                      }
                    })}
                    <td className="num" data-col="actions" data-label="Actions" onClick={(e) => e.stopPropagation()}>
                      <div className="ledger-actions">
                        {c.status !== 'BOUND' && c.status !== 'BOUND_FOR_OPS' && (
                          <button
                            className="btn"
                            title={`Choose layers to bind on ${c.cedentName} — ${c.programmeName}`}
                            onClick={() => setBindTarget(c)}
                          >
                            Bind
                          </button>
                        )}
                        <button
                          className="btn btn-ghost"
                          onClick={() => onSelectProgramme(c.programmeId)}
                        >
                          Open DAG
                        </button>
                      </div>
                    </td>
                  </tr>
                  {isSelected && (
                    <tr className="dossier-expand-row" data-testid={`dossier-row-${c.programmeId}`}>
                      <td colSpan={ledgerColSpan} className="dossier-expand-cell">
                        {dossierQ.isPending && (!d || d.contract.programmeId !== c.programmeId) ? (
                          <div style={{ color: 'var(--text-muted)', fontSize: 12 }}>Loading programme dossier…</div>
                        ) : d && draftProfile && d.contract.programmeId === c.programmeId ? (
                          <div className="dossier-inline-card">
          <div className="card-title">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ fontFamily: 'var(--mono)', color: 'var(--accent)' }}>
                {draftProfile.uniqueCode || d.contract.programmeId}
              </span>
              <span>
                {d.contract.cedentName} — {d.contract.programmeName}
              </span>
              <span className={`badge ${isHedgeContract(d.contract) ? 'badge-hedge' : 'badge-long'}`}>
                {isHedgeContract(d.contract) ? 'Hedge' : 'Long'}
              </span>
              <span className={`badge ${contractTypeLabel(d.contract) === 'ILW' ? 'badge-ilw' : ''}`}>
                {contractTypeLabel(d.contract)}
              </span>
              <span className={`badge status-${String(d.contract.status).toLowerCase()}`}>{d.contract.status}</span>
              <span className="badge mono" data-testid="dossier-term-dates" title="Inception to Expiry (ISO YYYY-MM-DD)">
                {d.contract.inceptionDate || '—'} → {d.contract.expiryDate || '—'}
              </span>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                {draftProfile.tradingUnit} · {draftProfile.planningClass} · {draftProfile.cedentCreditRating}
              </span>
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <button
                className={`tab ${dossierTab === 'profile' ? 'active' : ''}`}
                onClick={() => setDossierTab('profile')}
              >
                Programme Profile
              </button>
              <button
                className={`tab ${dossierTab === 'layers' ? 'active' : ''}`}
                onClick={() => setDossierTab('layers')}
              >
                Layers &amp; Lines
              </button>
              <button
                className={`tab ${dossierTab === 'notes' ? 'active' : ''}`}
                onClick={() => setDossierTab('notes')}
              >
                Underwriting Notes ({d.notes.length})
              </button>
              <button
                className={`tab ${dossierTab === 'burnclaims' ? 'active' : ''}`}
                onClick={() => setDossierTab('burnclaims')}
              >
                Burn &amp; Claims{d.claimsCount > 0 ? ` (${d.claimsCount})` : ''}
              </button>
              <button
                className={`tab ${dossierTab === 'exposure' ? 'active' : ''}`}
                onClick={() => setDossierTab('exposure')}
              >
                Exposure &amp; Audit
              </button>
              <button
                className={`tab ${dossierTab === 'intake' ? 'active' : ''}`}
                onClick={() => setDossierTab('intake')}
              >
                Files
              </button>
              <button
                className={`tab ${dossierTab === 'history' ? 'active' : ''}`}
                data-testid="dossier-history-tab"
                onClick={() => setDossierTab('history')}
              >
                History
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                data-testid="delete-programme-open-btn"
                style={{ fontSize: 11, padding: '3px 9px', color: 'var(--negative)' }}
                title="Delete this programme (cascades notes, claims, memos & fits; option to completely free unique code)"
                onClick={() => {
                  setDeleteConfirmText('');
                  setDeletePurgeCompletely(true);
                  setDeleteTarget({
                    id: d.contract.programmeId,
                    code: draftProfile.uniqueCode || d.contract.programmeId,
                    name: `${d.contract.cedentName} — ${d.contract.programmeName}`,
                    status: String(d.contract.status),
                  });
                }}
              >
                Delete Programme…
              </button>
            </div>
          </div>

          {deleteTarget && deleteTarget.id === d.contract.programmeId && (() => {
            const isBound = deleteTarget.status === 'BOUND' || deleteTarget.status === 'BOUND_FOR_OPS';
            const confirmedOk =
              !isBound ||
              deleteConfirmText.trim() === deleteTarget.id ||
              deleteConfirmText.trim() === deleteTarget.code;
            return (
              <div
                role="dialog"
                aria-label="Delete Programme Confirmation"
                data-testid="delete-programme-modal"
                style={{
                  padding: 12,
                  marginBottom: 12,
                  borderRadius: 8,
                  background: 'var(--negative-bg)',
                  border: '1px solid var(--negative)',
                }}
              >
                <div style={{ fontWeight: 700, fontSize: 12.5, color: 'var(--negative)', marginBottom: 4 }}>
                  Delete Programme: {deleteTarget.name} ({deleteTarget.code})
                </div>
                <div style={{ fontSize: 11.5, color: 'var(--text)', marginBottom: 8 }}>
                  Cascades and removes all associated layers, underwriting notes, AI memos, claims advices, Pareto/burn fits, and cross-programme pricing links.
                </div>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 11.5, marginBottom: 8, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={deletePurgeCompletely}
                    onChange={(e) => setDeletePurgeCompletely(e.target.checked)}
                  />
                  <span>
                    <strong>Complete Purge</strong> (free unique code <code>{deleteTarget.code}</code> so it can be reused; uncheck to permanently retire the code)
                  </span>
                </label>
                {isBound && (
                  <div style={{ marginBottom: 8 }}>
                    <div style={{ fontSize: 11, color: 'var(--negative)', marginBottom: 4 }}>
                      This deal is currently <strong>{deleteTarget.status}</strong>. Type <code>{deleteTarget.code}</code> or <code>{deleteTarget.id}</code> to confirm live-book removal:
                    </div>
                    <input
                      aria-label="Confirm bound programme code"
                      value={deleteConfirmText}
                      onChange={(e) => setDeleteConfirmText(e.target.value)}
                      placeholder={deleteTarget.code}
                      className="mono"
                      style={{ width: 240 }}
                    />
                  </div>
                )}
                {deleteProgrammeMut.isError && (
                  <div className="error-banner" style={{ marginBottom: 8 }}>
                    {String((deleteProgrammeMut.error as Error).message)}
                  </div>
                )}
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <button
                    type="button"
                    className="btn"
                    data-testid="confirm-delete-programme-btn"
                    style={{ background: 'var(--negative)', borderColor: 'var(--negative)', color: '#fff' }}
                    disabled={!confirmedOk || deleteProgrammeMut.isPending}
                    onClick={() =>
                      deleteProgrammeMut.mutate({
                        id: deleteTarget.id,
                        purgeCompletely: deletePurgeCompletely,
                        forceBound: isBound,
                      })
                    }
                  >
                    {deleteProgrammeMut.isPending ? 'Deleting…' : 'Permanently Delete Programme'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => setDeleteTarget(null)}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            );
          })()}

          {/* Executive Programme KPI Ribbon. The Files tab stays on the files themselves. */}
          {dossierTab !== 'intake' && (
          <>
          <div className="grid-kpi" data-testid="programme-summary-metrics">
            <div className="kpi" title={dossierOurs ? ourShareTitle(dossierOurs, 'limit') : undefined}>
              <div className="kpi-label">Our Limit</div>
              <div className="kpi-val">{fmtMoneyM(dossierOurs?.ourLimit, 1)}</div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                100% limit: {fmtMoneyM(dossierOurs?.limit100, 2)}
              </div>
            </div>
            <div className="kpi" title={dossierOurs ? ourShareTitle(dossierOurs, 'premium') : undefined}>
              <div className="kpi-label">Our Premium</div>
              <div className="kpi-val">{fmtMoneyM(dossierOurs?.ourPremium, 2)}</div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                100% deposit: {fmtMoneyM(dossierOurs?.premium100, 2)}
              </div>
            </div>
            <div className="kpi" title="Rate on Line (Deposit Premium / Limit) alongside Adjusted Expected Loss Ratio (EL / Premium).">
              <div className="kpi-label">ROL / Loss Ratio</div>
              <div className="kpi-val">
                {fmtRatioPct(d.contract.rol, 1)}
                {' / '}
                {noLossData ? 'unknown' : programmeLossRatio != null ? fmtRatioPct(programmeLossRatio, 1) : '—'}
              </div>
            </div>
            <div className="kpi" title={headlineDetail}>
              <div className="kpi-label">Rate change</div>
              <div
                className="kpi-val"
                data-testid="programme-header-rarc"
                style={{ color: headlinePct == null ? 'var(--text-muted)' : headlinePct >= 0 ? 'var(--positive)' : 'var(--negative)' }}
              >
                {headlinePct == null ? 'not available' : fmtPct(headlinePct, 2, { signed: true })}
              </div>
              <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>{headlineDetail}</div>
              <div data-testid="programme-stored-rarc" style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {programmeRarc == null ? 'Stored RARC not entered' : `Stored RARC ${fmtPct(programmeRarc, 2, { signed: true })}`}
              </div>
            </div>
            <div
              className="kpi"
              title={noLossData || lossDataIncomplete ? NO_LOSS_FILE_NOTE : 'Adjusted View Expected Annual Loss (AAL) on our signed/placed share across all priced layers.'}
            >
              <div className="kpi-label">Modelled EL (Adj)</div>
              <div className="kpi-val" data-testid="programme-header-el" style={{ color: totalAdjEl == null ? 'var(--text-muted)' : 'var(--accent)' }}>
                {totalAdjEl == null ? 'unknown' : fmtMoneyM(totalAdjEl, 2)}
              </div>
              {(noLossData || lossDataIncomplete) && (
                <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>{NO_LOSS_FILE_NOTE}</div>
              )}
            </div>
            <div className="kpi" title="Our final Signed Line (%) vs. initial Written / Authorised Line (%) on this treaty.">
              <div className="kpi-label">Signed / Written</div>
              <div className="kpi-val">
                {fmtRatioPct(d.contract.signedLine, 1)} / {fmtRatioPct(d.contract.writtenLine, 1)}
              </div>
            </div>
          </div>
          {dossierLeftOut.length > 0 && (
            <p data-testid="layers-outside-deal-total" style={{ margin: '8px 0 0', fontSize: 12, color: 'var(--text-muted)' }}>
              {String(d.contract.status).toUpperCase() === 'BOUND' || String(d.contract.status).toUpperCase() === 'BOUND_FOR_OPS'
                ? 'Not in the bound total'
                : 'Not in the deal total'}
              {': '}
              {dossierLeftOut
                .map((row) => `${row.label} · ${row.statusLabel} · 100% ${fmtMoneyM(row.limit100, 2)} / ${fmtMoneyM(row.premium100, 2)}`)
                .join('; ')}
            </p>
          )}
          </>
          )}

          {(dossierTab === 'layers' || dossierTab === 'pricing') && (
            <ContractLayersEditor
              programmeId={d.contract.programmeId}
              currency={d.contract.currency}
              dealStatus={d.contract.status}
              onOpenStudio={() => onSelectProgramme(d.contract.programmeId)}
              onSaved={() => {
                qc.invalidateQueries({ queryKey: ['contracts'] });
                qc.invalidateQueries({ queryKey: ['contractDossier', activeId] });
                qc.invalidateQueries({ queryKey: ['programmes'] });
                qc.invalidateQueries({ queryKey: ['portfolio'] });
                qc.invalidateQueries({ queryKey: ['deal-analytics'] });
                qc.invalidateQueries({ queryKey: ['graphTemplates'] });
                qc.invalidateQueries({ queryKey: ['dagEval'] });
              }}
            />
          )}

          {/* ── Sub-tab 1: Programme Profile & RARC ── */}
          {dossierTab === 'profile' && (
            <>
              {savedMsg && (
                <div className="success-banner">
                  {savedMsg}
                </div>
              )}
              <div className="grid-2" style={{ marginBottom: 12 }}>
                <div className="panel">
                  <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 10 }}>
                    Programme Identification, Counterparty &amp; Team
                  </div>
                  <div className="field-grid">
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Direction
                      <select
                        value={draftDirection}
                        onChange={(e) => {
                          const next = e.target.value as 'ASSUMED' | 'EXTERNAL_RETRO' | 'INTERNAL_CEDED';
                          setDraftRetroEligible((current) =>
                            followRetroDefault(
                              current,
                              { direction: draftDirection, inwards: draftInwardsRetro, structure: draftStructure },
                              { direction: next, inwards: next === 'ASSUMED' && draftInwardsRetro, structure: draftStructure },
                            ),
                          );
                          setDraftDirection(next);
                        }}
                        style={{ width: '100%', marginTop: 3 }}
                      >
                        <option value="ASSUMED">Long (Sell / Assumed)</option>
                        <option value="EXTERNAL_RETRO">Hedge — External Retro (Buy)</option>
                        <option value="INTERNAL_CEDED">Hedge — Internal Ceded</option>
                      </select>
                    </label>
                    {draftDirection === 'ASSUMED' && (
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Business
                        <select
                          aria-label="Programme business type"
                          value={draftInwardsRetro ? 'INWARDS_RETRO' : 'REINSURANCE'}
                          onChange={(e) => {
                            const inwards = e.target.value === 'INWARDS_RETRO';
                            setDraftRetroEligible((current) =>
                              followRetroDefault(
                                current,
                                { direction: draftDirection, inwards: draftInwardsRetro, structure: draftStructure },
                                { direction: draftDirection, inwards, structure: draftStructure },
                              ),
                            );
                            setDraftInwardsRetro(inwards);
                          }}
                          style={{ width: '100%', marginTop: 3 }}
                        >
                          <option value="REINSURANCE">Reinsurance</option>
                          <option value="INWARDS_RETRO">Inwards retro</option>
                        </select>
                      </label>
                    )}
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Structure / Basis
                      <select
                        value={draftStructure}
                        onChange={(e) => {
                          const next = e.target.value;
                          setDraftRetroEligible((current) =>
                            followRetroDefault(
                              current,
                              { direction: draftDirection, inwards: draftInwardsRetro, structure: draftStructure },
                              { direction: draftDirection, inwards: draftInwardsRetro, structure: next },
                            ),
                          );
                          setDraftStructure(next);
                        }}
                        style={{ width: '100%', marginTop: 3 }}
                      >
                        <option value="OCC_XL">Occurrence XL (UNL)</option>
                        <option value="AGG_XL">Aggregate XL (UNL)</option>
                        <option value="ILW">ILW (Industry Loss Index)</option>
                        <option value="QUOTA_SHARE">Quota Share (UNL)</option>
                      </select>
                    </label>
                    {draftDirection === 'ASSUMED' && (
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Eligible for in-place retro
                        <span style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 6 }}>
                          <input
                            type="checkbox"
                            aria-label="Eligible for in-place retro"
                            data-testid="retro-eligible"
                            checked={draftRetroEligible}
                            onChange={(e) => setDraftRetroEligible(e.target.checked)}
                          />
                          <span>{draftRetroEligible ? 'Included in in-place UNL retro' : 'Not included in in-place UNL retro'}</span>
                        </span>
                        <span style={{ display: 'block', marginTop: 4, fontSize: 10.5 }}>
                          Standard inwards UNL starts included. Inwards retro and ILWs start excluded. A specific hedge can still include or exclude this programme.
                        </span>
                      </label>
                    )}
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Inception Date
                      <input
                        type="date"
                        aria-label="Inception Date"
                        value={draftInceptionDate}
                        onChange={(e) => setDraftInceptionDate(e.target.value)}
                        style={{ width: '100%', marginTop: 3 }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Expiry Date
                      <input
                        type="date"
                        aria-label="Expiry Date"
                        value={draftExpiryDate}
                        onChange={(e) => setDraftExpiryDate(e.target.value)}
                        style={{ width: '100%', marginTop: 3 }}
                      />
                    </label>
                    {(draftDirection === 'EXTERNAL_RETRO' || draftDirection === 'INTERNAL_CEDED') && draftStructure !== 'ILW' && (
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        UNL Snapshot As-Of
                        <input
                          type="date"
                          value={draftSnapshotDate}
                          onChange={(e) => setDraftSnapshotDate(e.target.value)}
                          style={{ width: '100%', marginTop: 3 }}
                        />
                      </label>
                    )}
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Programme ID
                      <input
                        aria-label="Programme ID"
                        data-testid="programme-id-readonly"
                        value={d.contract.programmeId}
                        readOnly
                        aria-readonly="true"
                        title="Immutable programme identifier — cannot be edited once assigned"
                        className="mono"
                        style={{
                          width: '100%',
                          marginTop: 3,
                          opacity: 0.78,
                          cursor: 'not-allowed',
                          background: 'var(--surface-sunken)',
                        }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Unique Code
                      <input
                        aria-label="Unique Code"
                        data-testid="unique-code-readonly"
                        value={draftProfile.uniqueCode || d.contract.programmeId}
                        readOnly
                        aria-readonly="true"
                        title="Immutable programme unique code — cannot be edited once assigned"
                        className="mono"
                        style={{
                          width: '100%',
                          marginTop: 3,
                          opacity: 0.78,
                          cursor: 'not-allowed',
                          background: 'var(--surface-sunken)',
                        }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Program Code
                      <input
                        aria-label="Program Code"
                        data-testid="program-code-readonly"
                        value={draftProfile.programCode}
                        readOnly
                        aria-readonly="true"
                        title="Programme family code — shared across renewal years and not edited here"
                        className="mono"
                        style={{
                          width: '100%',
                          marginTop: 3,
                          opacity: 0.78,
                          cursor: 'not-allowed',
                          background: 'var(--surface-sunken)',
                        }}
                      />
                    </label>
                    <CreditRatingSelect
                      value={draftProfile.cedentCreditRating}
                      onChange={(cedentCreditRating) => setDraftProfile({ ...draftProfile, cedentCreditRating })}
                    />
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Trading Unit
                      <input
                        value={draftProfile.tradingUnit}
                        onChange={(e) => setDraftProfile({ ...draftProfile, tradingUnit: e.target.value })}
                        style={{ width: '100%', marginTop: 3 }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Status
                      <select
                        aria-label="Deal Status"
                        value={draftStatus}
                        onChange={(e) => setDraftStatus(e.target.value)}
                        style={{ width: '100%', marginTop: 3 }}
                      >
                        {['SUBMISSION', 'INDICATIVE', 'QUOTED', 'AUTHORIZED', 'FIRM_ORDER', 'BOUND', 'BOUND_FOR_OPS', 'DECLINED', 'NTU', 'EXPIRED', 'PLANNED'].map((st) => (
                          <option key={st} value={st} disabled={st === 'BOUND' || st === 'BOUND_FOR_OPS'}>
                            {st === 'BOUND' || st === 'BOUND_FOR_OPS' ? `${st} (use Bind)` : st}
                          </option>
                        ))}
                      </select>
                    </label>
                    <div className="field-grid-pair" data-testid="programme-team-pair">
                      <StrictNameSelect
                        label="Lead Underwriter"
                        value={draftUnderwriter}
                        names={withCurrentName(
                          (directoryQ.data?.underwriters ?? []).map((row) => row.name),
                          draftUnderwriter,
                        )}
                        onChange={setDraftUnderwriter}
                      />
                      <StrictNameSelect
                        label="Pricing Analyst"
                        value={draftProfile.pricingAnalyst ?? ''}
                        names={withCurrentName(
                          (directoryQ.data?.pricingAnalysts ?? []).map((row) => row.name),
                          draftProfile.pricingAnalyst ?? '',
                        )}
                        onChange={(pricingAnalyst) => setDraftProfile({ ...draftProfile, pricingAnalyst })}
                      />
                    </div>
                    <CreatableCombobox
                      label="Broker"
                      value={draftBroker}
                      options={withCurrentName(
                        (directoryQ.data?.brokerCompanies ?? []).map((row) => row.name),
                        draftBroker,
                      )}
                      onChange={(name) => {
                        setDraftBroker(name);
                        setDraftProfile({
                          ...draftProfile,
                          brokerGroup: name || draftProfile.brokerGroup,
                        });
                      }}
                      onCreate={async (name) => {
                        await upsertBrokerCompany(name);
                        void qc.invalidateQueries({ queryKey: ['directory-settings'] });
                      }}
                    />
                    <CreatableCombobox
                      label="Broker Contact"
                      value={draftProfile.brokerContact ?? ''}
                      options={withCurrentName(
                        contactsForBroker(
                          directoryQ.data?.brokerContacts ?? [],
                          directoryQ.data?.brokerCompanies ?? [],
                          draftBroker,
                        ).map((row) => row.name),
                        draftProfile.brokerContact ?? '',
                      )}
                      onChange={(name) => setDraftProfile({ ...draftProfile, brokerContact: name })}
                      onCreate={async (name) => {
                        await upsertBrokerContact({
                          name,
                          companyName: draftBroker.trim() || null,
                          email: newContactEmail.trim() || null,
                          phone: newContactPhone.trim() || null,
                        });
                        setNewContactEmail('');
                        setNewContactPhone('');
                        void qc.invalidateQueries({ queryKey: ['directory-settings'] });
                      }}
                    />
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      New contact email
                      <input
                        aria-label="New contact email"
                        value={newContactEmail}
                        placeholder="Optional, saved with a new contact"
                        onChange={(e) => setNewContactEmail(e.target.value)}
                        style={{ width: '100%', marginTop: 3 }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      New contact phone
                      <input
                        aria-label="New contact phone"
                        value={newContactPhone}
                        placeholder="Optional, saved with a new contact"
                        onChange={(e) => setNewContactPhone(e.target.value)}
                        style={{ width: '100%', marginTop: 3 }}
                      />
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Claim Trigger
                      <select
                        value={draftProfile.claimTrigger}
                        onChange={(e) => setDraftProfile({ ...draftProfile, claimTrigger: e.target.value })}
                        style={{ width: '100%', marginTop: 3 }}
                      >
                        <option value="LOSSES_OCCURRING">Losses Occurring</option>
                        <option value="RISK_ATTACHING">Risk Attaching</option>
                      </select>
                    </label>
                    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Reinstatement Basis
                      <select
                        value={draftProfile.reinstatementBasis}
                        onChange={(e) => setDraftProfile({ ...draftProfile, reinstatementBasis: e.target.value })}
                        style={{ width: '100%', marginTop: 3 }}
                      >
                        <option value="PRO_RATA_AMOUNT">Pro-Rata Amount</option>
                        <option value="PRO_RATA_TIME">Pro-Rata Time</option>
                        <option value="FREE">Free</option>
                      </select>
                    </label>
                  </div>
                  <label style={{ display: 'block', fontSize: 11, color: 'var(--text-muted)', marginTop: 8 }}>
                    Inuring / Wording Summary
                    <input
                      value={draftProfile.inuringNote ?? ''}
                      onChange={(e) => setDraftProfile({ ...draftProfile, inuringNote: e.target.value })}
                      style={{ width: '100%', marginTop: 3 }}
                    />
                  </label>
                  <label style={{ display: 'block', fontSize: 11, color: 'var(--text-muted)', marginTop: 8 }}>
                    External Slip / Document Folder Path
                    <input
                      value={draftProfile.externalFilePath ?? ''}
                      onChange={(e) => setDraftProfile({ ...draftProfile, externalFilePath: e.target.value })}
                      style={{ width: '100%', marginTop: 3 }}
                    />
                  </label>
                </div>

                {/* Right: Risk-Adjusted Rate Change (RARC) & Prior UY Comparison */}
                <div className="panel">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                    <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
                      Rate Change &amp; Prior Year Comparison
                    </span>
                    <span style={{ display: 'flex', alignItems: 'end', gap: 8 }}>
                      <button
                        className="btn"
                        onClick={handleSaveProfile}
                        disabled={!draftDatesValid || saveProfileMut.isPending}
                        title={!draftDatesValid ? 'Expiry date must be on or after inception date' : undefined}
                      >
                        {saveProfileMut.isPending ? 'Saving…' : 'Save Programme Profile'}
                      </button>
                    </span>
                  </div>
                  {dealStatusPreview?.message && (
                    <p
                      data-testid="deal-status-layer-note"
                      role={dealStatusPreview.refused ? 'alert' : undefined}
                      style={{
                        fontSize: 12,
                        margin: '0 0 8px',
                        color: dealStatusPreview.refused ? 'var(--negative)' : 'var(--text-muted)',
                      }}
                    >
                      {dealStatusPreview.message}
                    </p>
                  )}
                  {saveProfileMut.error && (
                    <div className="error-banner" role="alert" ref={(node) => node?.scrollIntoView({ block: 'nearest' })} style={{ marginTop: 8 }}>
                      {String((saveProfileMut.error as Error).message)}
                    </div>
                  )}
                  <div style={{ marginBottom: 12 }}>
                    <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Rate change — {hasPriorYear ? headlineLabel : 'no prior year'}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginTop: 4, flexWrap: 'wrap' }}>
                      <span
                        data-testid="programme-rarc-readonly"
                        style={{
                          fontSize: 18,
                          fontWeight: 700,
                          fontVariantNumeric: 'tabular-nums',
                          color: headlinePct == null ? 'var(--text-muted)' : headlinePct >= 0 ? 'var(--positive)' : 'var(--negative)',
                        }}
                      >
                        {headlinePct == null ? 'not available' : fmtPct(headlinePct, 2, { signed: true })}
                      </span>
                      <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>{headlineDetail}</span>
                      <button
                        type="button"
                        className="btn btn-ghost"
                        style={{ height: 24, padding: '0 8px', fontSize: 11, marginLeft: 'auto' }}
                        onClick={() => setDossierTab('layers')}
                      >
                        Edit per layer →
                      </button>
                    </div>
                    <div style={{ fontSize: 11, color: 'var(--text-faint)', marginTop: 3 }} data-testid="programme-stored-rarc-note">
                      {programmeRarc == null
                        ? 'Stored RARC is not entered. An entered 0% stays 0%. It is not the headline.'
                        : `Stored RARC ${fmtPct(programmeRarc, 2, { signed: true })}. This is the entered layer rollup, not the headline.`}
                    </div>
                    {rateNotes.map((note) => (
                      <div key={note.noteId} data-testid="underwriting-rate-note" style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 6 }}>
                        Underwriting note: {note.body}
                      </div>
                    ))}
                  </div>

                  <div className="table-wrap"><table>
                    <thead>
                      <tr>
                        <SortableTh column="year" sort={uySort} onSort={onUySort}>Underwriting Year</SortableTh>
                        <SortableTh column="limit" sort={uySort} onSort={onUySort} className="num" title="Our limit, $M. Prior year is the stored 100% limit times the stored signed line.">
                          Our Limit
                        </SortableTh>
                        <SortableTh column="gwp" sort={uySort} onSort={onUySort} className="num" title="Our premium, $M, on the same share as Our Limit.">
                          Our Premium
                        </SortableTh>
                        <SortableTh column="rol" sort={uySort} onSort={onUySort} className="num">ROL</SortableTh>
                        <SortableTh column="signed" sort={uySort} onSort={onUySort} className="num">Signed</SortableTh>
                      </tr>
                    </thead>
                    <tbody>
                      {sortBy(
                        [
                          {
                            current: false,
                            label: `Previous UY (${d.contract.treatyYear - 1})`,
                            limit:
                              draftProfile.priorYearLimitM != null && draftProfile.priorYearSignedLine != null
                                ? draftProfile.priorYearLimitM * draftProfile.priorYearSignedLine
                                : null,
                            gwp:
                              draftProfile.priorYearPremiumM != null && draftProfile.priorYearSignedLine != null
                                ? draftProfile.priorYearPremiumM * draftProfile.priorYearSignedLine
                                : null,
                            rol: draftProfile.priorYearRolPct,
                            signed: draftProfile.priorYearSignedLine == null ? null : draftProfile.priorYearSignedLine * 100,
                          },
                          {
                            current: true,
                            label: `Current UY (${d.contract.treatyYear})`,
                            limit: dossierOurs?.ourLimit ?? null,
                            gwp: dossierOurs?.ourPremium ?? null,
                            rol: d.contract.rol * 100,
                            signed: d.contract.signedLine * 100,
                          },
                        ],
                        uySort,
                        (row, column) => {
                          switch (column) {
                            case 'year':
                              return row.label;
                            case 'limit':
                              return row.limit;
                            case 'gwp':
                              return row.gwp;
                            case 'rol':
                              return row.rol;
                            case 'signed':
                              return row.signed;
                            default:
                              return null;
                          }
                        },
                      ).map((row) =>
                        row.current ? (
                          <tr key="current">
                            <td style={{ fontWeight: 600 }}>{row.label}</td>
                            <td className="num" style={{ fontWeight: 600 }}>{fmtMoneyM(row.limit, 1)}</td>
                            <td className="num" style={{ fontWeight: 600 }}>{fmtMoneyM(row.gwp, 2)}</td>
                            <td className="num" style={{ fontWeight: 600 }}>{(d.contract.rol * 100).toFixed(2)}%</td>
                            <td className="num" style={{ fontWeight: 600 }}>{(d.contract.signedLine * 100).toFixed(0)}%</td>
                          </tr>
                        ) : (
                          <tr key="prior">
                            <td style={{ color: 'var(--text-muted)' }}>{row.label}</td>
                            <td className="num">{fmtMoneyM(row.limit, 1)}</td>
                            <td className="num">{fmtMoneyM(row.gwp, 2)}</td>
                            <td className="num">
                              {draftProfile.priorYearRolPct != null ? `${draftProfile.priorYearRolPct.toFixed(2)}%` : '—'}
                            </td>
                            <td className="num">
                              {draftProfile.priorYearSignedLine != null ? `${(draftProfile.priorYearSignedLine * 100).toFixed(0)}%` : '—'}
                            </td>
                          </tr>
                        ),
                      )}
                    </tbody>
                  </table></div>

                  {d.relatedProgrammes.length > 0 && (
                    <div style={{ marginTop: 10 }}>
                      <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>
                        Other Programmes for {d.contract.cedentName}:
                      </div>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {d.relatedProgrammes.map((rp) => (
                          <button
                            key={rp.programmeId}
                            className="btn btn-ghost"
                            style={{ fontSize: 11, padding: '3px 8px' }}
                            onClick={() => setActiveId(rp.programmeId)}
                          >
                            {rp.uniqueCode || rp.programmeId} · {rp.programmeName} ({rp.status})
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {/* Full Year-over-Year Renewal Chain Panel */}
              <div className="panel">
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    gap: 8,
                    marginBottom: 10,
                  }}
                >
                  <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
                    Year-over-Year Renewal Chain ({d.renewalChain?.length ?? 0} linked underwriting years)
                  </span>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', minWidth: 0, maxWidth: '100%' }}>
                    <label
                      style={{ fontSize: 11, color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: 6, minWidth: 0, maxWidth: '100%' }}
                    >
                      Prior Year Link:
                      <select
                        style={{ flex: '1 1 auto', minWidth: 0, width: 260, maxWidth: '100%' }}
                        value={d.contract.priorContractId ?? ''}
                        onChange={(e) => linkPriorMut.mutate(e.target.value || null)}
                        disabled={linkPriorMut.isPending}
                      >
                        <option value="">None (Start of Chain)</option>
                        {(contractsQ.data ?? [])
                          .filter((other) => other.programmeId !== activeId)
                          .map((other) => (
                            <option key={other.programmeId} value={other.programmeId}>
                              {other.treatyYear} · {other.profile?.uniqueCode || other.programmeId} — {other.cedentName} ({other.status})
                            </option>
                          ))}
                      </select>
                    </label>
                    <button
                      className="btn"
                      style={{ background: 'var(--teal-strong)' }}
                      onClick={() => renewMut.mutate()}
                      disabled={renewMut.isPending}
                    >
                      {renewMut.isPending ? 'Renewing…' : `Renew → ${d.contract.treatyYear + 1}`}
                    </button>
                    {renewMut.error && (
                      <div className="error-banner" role="alert" ref={(node) => node?.scrollIntoView({ block: 'nearest' })} style={{ marginTop: 8 }}>
                        {String((renewMut.error as Error).message)}
                      </div>
                    )}
                  </div>
                </div>
                <div className="table-wrap"><table className="dense-table">
                  <thead>
                    <tr>
                      <SortableTh column="uy" sort={renewalSort} onSort={onRenewalSort} title="Underwriting year">UY</SortableTh>
                      <SortableTh column="code" sort={renewalSort} onSort={onRenewalSort} title="Unique code">Code</SortableTh>
                      <SortableTh column="programme" sort={renewalSort} onSort={onRenewalSort}>Programme</SortableTh>
                      <SortableTh column="status" sort={renewalSort} onSort={onRenewalSort}>Status</SortableTh>
                      <SortableTh column="limit" sort={renewalSort} onSort={onRenewalSort} className="num" title="Our limit, $M">Our Limit</SortableTh>
                      <SortableTh column="dlim" sort={renewalSort} onSort={onRenewalSort} className="num" title="Year on year change in our limit, $M">Δ Our Lim</SortableTh>
                      <SortableTh column="gwp" sort={renewalSort} onSort={onRenewalSort} className="num" title="Our premium, $M, on the same share as Our Limit">Our Premium</SortableTh>
                      <SortableTh column="rol" sort={renewalSort} onSort={onRenewalSort} className="num" title="Rate on line">ROL</SortableTh>
                      <SortableTh column="drol" sort={renewalSort} onSort={onRenewalSort} className="num" title="Year on year ROL change, points">Δ ROL</SortableTh>
                      <SortableTh column="sign" sort={renewalSort} onSort={onRenewalSort} className="num" title="Signed line">Sign</SortableTh>
                      <SortableTh column="headline" sort={renewalSort} onSort={onRenewalSort} className="num" title="Rate-change headline for this year. The power curve, unless a method was saved.">Rate change</SortableTh>
                      <SortableTh column="rarc" sort={renewalSort} onSort={onRenewalSort} className="num" title="Stored RARC, the entered layer rollup. Not the headline.">Stored RARC</SortableTh>
                    </tr>
                  </thead>
                  <tbody>
                    {sortBy(d.renewalChain ?? [], renewalSort, (row, column) => {
                      switch (column) {
                        case 'uy':
                          return row.treatyYear;
                        case 'code':
                          return row.uniqueCode;
                        case 'programme':
                          return row.programmeName;
                        case 'status':
                          return String(row.status);
                        case 'limit':
                          return row.ourLimit;
                        case 'dlim':
                          return row.yoyOurLimitDeltaM;
                        case 'gwp':
                          return row.ourPremium;
                        case 'rol':
                          return row.rolPct;
                        case 'drol':
                          return row.yoyRolDeltaPts;
                        case 'sign':
                          return row.signedLine;
                        case 'rarc':
                          return row.rarcTotalPct;
                        case 'headline':
                          return row.programmeId === d.contract.programmeId ? headlinePct : null;
                        default:
                          return null;
                      }
                    }).map((row) => (
                      <tr
                        key={row.programmeId}
                        onClick={() => setActiveId(row.programmeId)}
                        style={{
                          cursor: 'pointer',
                          background: row.isCurrent ? 'rgba(56, 189, 248, 0.10)' : undefined,
                        }}
                      >
                        <td style={{ fontWeight: 700 }}>{row.treatyYear} ({row.renewalPeriod})</td>
                        <td style={{ fontFamily: 'var(--mono)', fontSize: 11, color: 'var(--accent-soft)' }}>{row.uniqueCode}</td>
                        <td>{row.programmeName}</td>
                        <td><span className={`badge status-${String(row.status).toLowerCase()}`}>{row.status}</span></td>
                        <td className="num">{fmtMoneyM(row.ourLimit, 1)}</td>
                        <td className="num" style={{ color: row.yoyOurLimitDeltaM == null ? 'var(--text-faint)' : row.yoyOurLimitDeltaM >= 0 ? 'var(--positive)' : 'var(--negative)' }}>
                          {fmtMoneyM(row.yoyOurLimitDeltaM, 1, { signed: true })}
                        </td>
                        <td className="num">{fmtMoneyM(row.ourPremium, 2)}</td>
                        <td className="num">{fmtPct(row.rolPct, 2)}</td>
                        <td className="num" style={{ color: row.yoyRolDeltaPts == null ? 'var(--text-faint)' : row.yoyRolDeltaPts >= 0 ? 'var(--positive)' : 'var(--negative)' }}>
                          {fmtPts(row.yoyRolDeltaPts, 2)}
                        </td>
                        <td className="num">{fmtRatioPct(row.signedLine, 1)}</td>
                        <td
                          className="num"
                          data-testid={row.isCurrent ? 'chain-headline-rate' : undefined}
                          title={row.programmeId === d.contract.programmeId ? headlineDetail : row.priorContractId ? 'Open this year for its rate-change headline' : 'No prior year'}
                          style={{ color: row.programmeId === d.contract.programmeId && headlinePct != null ? (headlinePct >= 0 ? 'var(--positive)' : 'var(--negative)') : 'var(--text-muted)', fontWeight: 600 }}
                        >
                          {row.programmeId === d.contract.programmeId && headlinePct != null
                            ? fmtPct(headlinePct, 1, { signed: true })
                            : 'not available'}
                        </td>
                        <td className="num" style={{ color: row.rarcTotalPct == null ? 'var(--text-muted)' : row.rarcTotalPct >= 0 ? 'var(--positive)' : 'var(--negative)' }}>
                          {row.rarcTotalPct == null ? 'not entered' : fmtPct(row.rarcTotalPct, 1, { signed: true })}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table></div>
              </div>

              {d.contract.priorContractId ? (
                <ProgrammeRateChange
                  comparison={d.rateChange ?? null}
                  programmeId={d.contract.programmeId}
                  profile={draftProfile ?? d.contract.profile}
                  expectedVersion={d.contract.version}
                  onSaved={(savedProfile) => {
                    if (savedProfile) {
                      setDraftProfile(savedProfile);
                    }
                    qc.invalidateQueries({ queryKey: ['contractDossier', d.contract.programmeId] });
                    qc.invalidateQueries({ queryKey: ['contracts'] });
                    qc.invalidateQueries({ queryKey: ['programmes'] });
                  }}
                />
              ) : null}
            </>
          )}

          {/* ── Sub-tab 2: Underwriting & Discussion Notes ── */}
          {dossierTab === 'notes' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <UwMemoPanel programmeId={d.contract.programmeId} />
              <div className="grid-2">
                <div className="panel">
                <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 8 }}>
                  Add Underwriting / Pricing / Broker Note
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                  <select value={noteCategory} onChange={(e) => setNoteCategory(e.target.value)}>
                    <option value="UNDERWRITING">UNDERWRITING</option>
                    <option value="PRICING">PRICING</option>
                    <option value="BROKER">BROKER</option>
                    <option value="MODELING">MODELING</option>
                    <option value="CLAIMS">CLAIMS</option>
                  </select>
                  <input
                    value={noteAuthor}
                    onChange={(e) => setNoteAuthor(e.target.value)}
                    placeholder="Author"
                    autoComplete="off"
                    style={{ width: 140 }}
                  />
                </div>
                <textarea
                  rows={4}
                  value={noteBody}
                  onChange={(e) => setNoteBody(e.target.value)}
                  placeholder="Record underwriting rationale, broker call notes, attachment/reinstatement negotiations, or model adjustments..."
                  style={{ width: '100%', marginBottom: 8 }}
                />
                <button
                  className="btn"
                  onClick={() => addNoteMut.mutate()}
                  disabled={!noteBody.trim() || addNoteMut.isPending}
                >
                  {addNoteMut.isPending ? 'Posting…' : 'Post Timestamped Note'}
                </button>
              </div>

              <div className="panel">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                  <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>Discussion Trail</span>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <button
                      className={`tab ${noteScope === 'programme' ? 'active' : ''}`}
                      onClick={() => setNoteScope('programme')}
                    >
                      This Programme
                    </button>
                    <button
                      className={`tab ${noteScope === 'cedent' ? 'active' : ''}`}
                      onClick={() => setNoteScope('cedent')}
                    >
                      Same Cedent
                    </button>
                  </div>
                </div>
                {visibleNotes.length === 0 ? (
                  <div style={{ color: 'var(--text-faint)', fontSize: 12 }}>No notes recorded yet.</div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {visibleNotes.map((n) => (
                      <div
                        key={n.noteId}
                        data-note-id={n.noteId}
                        data-note-focus={n.noteId === focusNoteId ? 'true' : 'false'}
                        style={{
                          background: 'var(--surface)',
                          border: '1px solid var(--border-strong)',
                          borderRadius: 6,
                          padding: 10,
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, marginBottom: 4 }}>
                          <span>
                            <span className="badge" style={{ marginRight: 6 }}>
                              {n.category}
                            </span>
                            <strong>{n.author}</strong>
                          </span>
                          <span style={{ color: 'var(--text-faint)' }}>
                            {new Date(n.createdAt).toLocaleString()}
                          </span>
                        </div>
                        <div style={{ fontSize: 12, lineHeight: 1.45 }}>{n.body}</div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
              </div>
            </div>
          )}

          {/* Pricing & Modeling tab merged into Layers & Lines */}

          {dossierTab === 'history' && (
            <AuditTrail programmeId={d.contract.programmeId} heading="Deal history" />
          )}

          {/* ── Sub-tab 4: ExposureEclipse & Audit Linkage ── */}
          {dossierTab === 'exposure' && (
            <div className="grid-2">
              <div className="panel">
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    gap: 8,
                    marginBottom: 10,
                  }}
                >
                  <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
                    Exposure &amp; Map
                  </span>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {onOpenExposure && (
                      <button
                        type="button"
                        className="btn"
                        data-testid="open-exposure-map-btn"
                        onClick={() => onOpenExposure(d.contract.programmeId)}
                      >
                        Open Exposure &amp; Map →
                      </button>
                    )}
                  </div>
                </div>
                {d.exposureLink &&
                (d.exposureLink.totalTivM > 0 ||
                  (d.exposureLink.locationCount ?? 0) > 0 ||
                  (d.exposureLink.geographies?.length ?? 0) > 0) ? (
                  <>
                    <div style={{ fontSize: 12, marginBottom: 8 }}>
                      <strong>EDM:</strong> <code>{d.exposureLink.edmDatabaseName}</code> ·{' '}
                      <strong>Total TIV:</strong> {fmtMoneyB(d.exposureLink.totalTivM / 1000, 2)} ·{' '}
                      <span style={{ color: 'var(--text-muted)' }}>Server: {d.exposureLink.serverName}</span>
                      {d.exposureLink.linkedViaCatModelJob && (
                        <span style={{ color: 'var(--teal)', marginLeft: 8 }}>
                          Linked via {d.exposureLink.linkedViaCatModelJob}
                        </span>
                      )}
                    </div>
                    {d.exposureLink.geographies && d.exposureLink.geographies.length > 0 && (
                      <div style={{ marginBottom: 10 }}>
                        <ExposureMap
                          points={d.exposureLink.geographies}
                          currency={d.exposureLink.currency ?? d.contract.currency}
                          title={`${d.contract.cedentName} — Deal Exposure Map`}
                          height={300}
                        />
                      </div>
                    )}
                    <div className="table-wrap"><table>
                      <thead>
                        <tr>
                          <SortableTh column="rp" sort={exposureSort} onSort={onExposureSort}>Region-Peril</SortableTh>
                          <SortableTh column="tiv" sort={exposureSort} onSort={onExposureSort} className="num">Exposed TIV ($M)</SortableTh>
                          <SortableTh column="share" sort={exposureSort} onSort={onExposureSort} className="num">Share of TIV</SortableTh>
                        </tr>
                      </thead>
                      <tbody>
                        {sortBy(Object.entries(d.exposureLink.granularTivM ?? {}), exposureSort, ([rp, tiv], column) => {
                          switch (column) {
                            case 'rp':
                              return rp;
                            case 'tiv':
                              return Number(tiv);
                            case 'share':
                              return (Number(tiv) / Math.max(d.exposureLink!.totalTivM, 1)) * 100;
                            default:
                              return null;
                          }
                        }).map(([rp, tiv]) => (
                          <tr key={rp}>
                            <td style={{ color: 'var(--accent-soft)', fontWeight: 600 }}>{rp}</td>
                            <td className="num">{fmtMoneyM(Number(tiv), 0)}</td>
                            <td className="num">
                              {fmtPct((Number(tiv) / Math.max(d.exposureLink!.totalTivM, 1)) * 100, 1)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table></div>
                  </>
                ) : (
                  <div data-testid="dossier-no-exposure" style={{ color: 'var(--text-faint)', fontSize: 12 }}>
                    No exposure uploaded for this programme
                  </div>
                )}
              </div>

              <div className="panel">
                <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 10 }}>
                  Audit Trail, Claims ({d.claimsCount}) &amp; Breadcrumb Manifests
                </div>
                {d.recentManifests.length === 0 ? (
                  <div style={{ color: 'var(--text-faint)', fontSize: 12 }}>
                    No persisted run manifests for this programme yet — evaluate in DAG Studio or Burn &amp; Claims.
                  </div>
                ) : (
                  <div className="table-wrap"><table>
                    <thead>
                      <tr>
                        <SortableTh column="id" sort={manifestSort} onSort={onManifestSort}>Manifest ID</SortableTh>
                        <SortableTh column="run" sort={manifestSort} onSort={onManifestSort}>Run Type</SortableTh>
                        <SortableTh column="hash" sort={manifestSort} onSort={onManifestSort}>Output Hash</SortableTh>
                        <SortableTh column="fresh" sort={manifestSort} onSort={onManifestSort} className="num">Freshness</SortableTh>
                      </tr>
                    </thead>
                    <tbody>
                      {sortBy(d.recentManifests, manifestSort, (m, column) => {
                        switch (column) {
                          case 'id':
                            return m.manifestId;
                          case 'run':
                            return m.runType;
                          case 'hash':
                            return `#${m.outputHash.slice(0, 10)}`;
                          case 'fresh':
                            return m.isStale ? 'STALE' : 'FRESH';
                          default:
                            return null;
                        }
                      }).map((m) => (
                        <tr key={m.manifestId}>
                          <td style={{ fontFamily: 'var(--mono)', fontSize: 11 }}>{m.manifestId}</td>
                          <td>{m.runType}</td>
                          <td style={{ fontFamily: 'var(--mono)', fontSize: 11, color: 'var(--text-muted)' }}>
                            #{m.outputHash.slice(0, 10)}
                          </td>
                          <td className={`num ${m.isStale ? 'fail' : 'pass'}`}>{m.isStale ? 'STALE' : 'FRESH'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table></div>
                )}
              </div>
            </div>
          )}

          {dossierTab === 'burnclaims' && (
            <BurnAndClaims
              programme={{
                programmeId: d.contract.programmeId,
                cedentName: d.contract.cedentName,
                programmeName: d.contract.programmeName,
                regionPerils: d.contract.regionPerils ?? [],
                currency: d.contract.currency,
              }}
            />
          )}

          {dossierTab === 'intake' && (
            <ProgrammeIntakePanel
              programmeId={d.contract.programmeId}
              programmeLabel={`${d.contract.cedentName} — ${d.contract.programmeName}`}
              watchedFolder={d.contract.watchedFolder}
              onProgrammeUpdated={() => {
                qc.invalidateQueries({ queryKey: ['contractDossier', activeId] });
                qc.invalidateQueries({ queryKey: ['contracts'] });
              }}
            />
          )}
                          </div>
                        ) : null}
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
      {bindTarget && (
        <BindLayersDialog
          programmeId={bindTarget.programmeId}
          title={`${bindTarget.cedentName} — ${bindTarget.programmeName}`}
          expectedVersion={bindTarget.version}
          onClose={() => setBindTarget(null)}
          onBound={() => {
            setBindTarget(null);
            qc.invalidateQueries({ queryKey: ['contracts'] });
            qc.invalidateQueries({ queryKey: ['programmes'] });
            qc.invalidateQueries({ queryKey: ['portfolio'] });
            qc.invalidateQueries({ queryKey: ['contractDossier'] });
            qc.invalidateQueries({ queryKey: ['contractLayers'] });
          }}
        />
      )}
    </>
  );
}
