import type { DeterministicRunResponse } from '../types/contracts';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson, putJson } from '../api/client';
import { EditableCell } from '../components/EditableCell';
import { ParetoBlendPanel } from '../components/ParetoBlendPanel';
import { SortableTh } from '../components/SortableTh';
import { TechnicalPriceNotice } from '../components/TechnicalPriceNotice';
import {
  intakeApi,
  type DocumentClaimExtractStatus,
  type ExposureTrendBasis,
  type ExtractedClaimRow,
  type IntakeClaimsPullResponse,
  type PcsEventMatch,
  type PcsEventRecord,
  type YearlyExposureFactor,
} from '../api/intake';
import { fmtPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

export interface BurnAndClaimsProgramme {
  programmeId: string;
  cedentName: string;
  programmeName?: string;
  regionPerils: string[];
  currency?: string;
}

interface BurnRunOverrides {
  customRows?: ExtractedClaimRow[];
  useExtracted?: boolean;
  startYear?: number;
  endYear?: number;
  overrideLosses?: Record<number, string>;
  exposureRows?: YearlyExposureFactor[];
  exposureBasis?: ExposureTrendBasis;
  trendRefYear?: number | null;
  /** null omits manual events. An array, including empty, is the manual burn. */
  events?: ManualBurnPayload[] | null;
  /** When set, including an empty list, burn uses these stored rows and nothing else. */
  claimHistory?: ClaimHistoryRow[];
}

interface ManualBurnEvent {
  localId: string;
  year: number;
  eventName: string;
  pcsId: string;
  region: string;
  peril: string;
  industryLoss: string;
  groundUp: string;
}

interface ManualBurnPayload {
  year: number;
  eventName: string;
  region: string;
  peril: string;
  groundUpLoss: number;
  pcsId?: string;
  industryLossM?: number;
}

interface ClaimHistoryRow {
  year: number;
  eventName: string;
  occurrenceDatetime: string;
  regionPerilKey: string;
  groundUpLoss: number;
  ldf?: number;
  overrideLoss?: number;
  sourceRef?: string;
  /** Currency of the amounts; the burn converts them. A `claim:` row takes it from the claim itself. */
  currency?: string;
}

interface ClaimDraft {
  claimNo: string;
  eventName: string;
  occurrenceDate: string;
  regionPerilKey: string;
  currency: string;
  status: string;
  groundUpLoss: string;
  note: string;
}

interface HistoryDraft {
  occurrenceDate: string;
  description: string;
  perilCause: string;
  regionPerilKey: string;
  amountM: string;
  currency: string;
  claimNo: string;
  status: string;
  note: string;
}

const CLAIM_STATUSES = ['ESTIMATE', 'CASE_RESERVE', 'PAID', 'FINAL', 'OPEN'] as const;

function claimStatus(raw: string | null | undefined): string {
  const normalized = (raw || 'ESTIMATE').toUpperCase();
  return (CLAIM_STATUSES as readonly string[]).includes(normalized) ? normalized : 'ESTIMATE';
}

function claimYear(occurrence: string | null | undefined, fallback = 2024): number {
  const year = Number(String(occurrence ?? '').slice(0, 4));
  return Number.isInteger(year) && year >= 1900 && year <= 2100 ? year : fallback;
}

function occurrenceStamp(date: string, year: number): string {
  const day = (date || '').slice(0, 10);
  if (/^\d{4}-\d{2}-\d{2}$/.test(day)) return `${day}T12:00:00Z`;
  return `${year}-09-01T12:00:00Z`;
}

function latestClaimNote(claim: { versions?: { note?: string }[] }): string {
  const versions = claim.versions ?? [];
  if (!versions.length) return '';
  return versions[versions.length - 1]?.note ?? '';
}

function shiftKeyed<T>(source: Record<number, T>, removed: number): Record<number, T> {
  const next: Record<number, T> = {};
  Object.entries(source).forEach(([key, value]) => {
    const index = Number(key);
    if (!Number.isInteger(index) || index === removed) return;
    next[index > removed ? index - 1 : index] = value;
  });
  return next;
}

interface BurnEventResult {
  year: number;
  eventName: string;
  pcsId?: string | null;
  pcsStatus?: 'KNOWN' | 'ESTIMATED' | 'UNMAPPED';
  region: string;
  peril: string;
  industryLossM?: number | null;
  exposureFactor?: number;
  rawGroundUp: number;
  trendedGroundUp: number;
  priorYearRawGroundUp?: number | null;
  structureIncluded?: boolean;
  cededLoss?: number;
  sourceRef?: string | null;
}

/** Why a historical-burn row is left out of the calculation, if it is. */
function burnRowExclusion(
  mark: string,
  row: Pick<BurnEventResult, 'year' | 'region' | 'peril' | 'rawGroundUp' | 'trendedGroundUp' | 'structureIncluded'>,
  windowStart: number,
  windowEnd: number,
): { reason: string; title: string } | null {
  if (!Number.isFinite(row.year) || row.year < windowStart || row.year > windowEnd) {
    return {
      reason: `Excluded · Outside ${windowStart}–${windowEnd}`,
      title: `Year ${row.year} is outside the burn window ${windowStart}–${windowEnd}, so this event is left out of the burn.`,
    };
  }
  if (row.structureIncluded === false) {
    const key = [row.region, row.peril].filter(Boolean).join('-') || 'Region-Peril';
    return {
      reason: `Excluded · Out of scope (${key})`,
      title: `${key} does not pass the programme structure's Region/Peril filter, so this event is left out of the burn.`,
    };
  }
  const raw = Number(row.rawGroundUp ?? 0);
  const trended = Number(row.trendedGroundUp ?? 0);
  if ((!Number.isFinite(raw) || raw === 0) && (!Number.isFinite(trended) || trended === 0)) {
    return {
      reason: `Excluded · ${mark}0 loss`,
      title: `Raw and trended ground-up are both ${mark}0, so this event does not contribute to the burn.`,
    };
  }
  return null;
}

function calendarYear(): number {
  return new Date().getFullYear();
}

/** End year is this calendar year. Start year is the earliest real event, or the same year when there are none. */
function defaultBurnWindow(eventYears: number[]): { startYear: number; endYear: number } {
  const endYear = calendarYear();
  const years = eventYears.filter((year) => Number.isInteger(year) && year >= 1900 && year <= 2100);
  if (!years.length) return { startYear: endYear, endYear };
  const startYear = Math.min(...years);
  if (startYear > endYear) return { startYear, endYear: startYear };
  return { startYear, endYear };
}

interface SavedBurnYearWindow {
  startYear: number;
  endYear: number;
  annualSeverityTrend: number | null;
  credibilityWeightBurn: number | null;
}

function parseBurnYearWindow(data: unknown): SavedBurnYearWindow | null {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
  const row = data as {
    saved?: unknown;
    startYear?: unknown;
    endYear?: unknown;
    annualSeverityTrend?: unknown;
    credibilityWeightBurn?: unknown;
  };
  if (row.saved !== true) return null;
  const startYear = Number(row.startYear);
  const endYear = Number(row.endYear);
  if (!Number.isInteger(startYear) || !Number.isInteger(endYear)) return null;
  if (startYear < 1900 || endYear > 2100 || startYear > endYear) return null;
  const trend = Number(row.annualSeverityTrend);
  const credibility = Number(row.credibilityWeightBurn);
  return {
    startYear,
    endYear,
    annualSeverityTrend: Number.isFinite(trend) ? trend : null,
    credibilityWeightBurn: Number.isFinite(credibility) ? credibility : null,
  };
}

/** Same codes as the structuring region/peril filter. The API list replaces this when it loads. */
const STRUCTURING_REGION_PERILS = [
  'US-FL-WS',
  'US-TX-WS',
  'US-SE-WS',
  'US-CA-EQ',
  'JP-KANTO-EQ',
  'EU-DE-WS',
  'US-NE-WS',
  'US-PNW-EQ',
  'US-MW-CS',
  'US-CA-WF',
  'JP-TY-WS',
  'AU-QLD-WS',
  'US-NE-WT',
];

function structuringPairs(data: unknown): string[] {
  if (data && typeof data === 'object' && !Array.isArray(data)) {
    const keys = (data as { regionPerils?: unknown }).regionPerils;
    if (Array.isArray(keys)) {
      const parsed = keys.filter((key): key is string => typeof key === 'string' && key.includes('-'));
      if (parsed.length > 0) return parsed;
    }
  }
  return STRUCTURING_REGION_PERILS;
}

function regionsOf(pairs: string[]): string[] {
  return [...new Set(pairs.map((key) => key.slice(0, key.lastIndexOf('-'))))].sort();
}

function perilsFor(pairs: string[], region: string): string[] {
  const prefix = `${region}-`;
  return [...new Set(pairs.filter((key) => key.startsWith(prefix)).map((key) => key.slice(prefix.length)))].sort();
}

function splitRegionPeril(key: string): { region: string; peril: string } {
  const at = key.lastIndexOf('-');
  if (at <= 0) return { region: 'US-FL', peril: 'WS' };
  return { region: key.slice(0, at), peril: key.slice(at + 1) };
}

function eventPayload(events: ManualBurnEvent[]): ManualBurnPayload[] {
  return events.map((ev) => {
    const pcs = ev.pcsId.trim();
    const industry = ev.industryLoss.trim();
    const industryN = Number(industry);
    return {
      year: ev.year,
      eventName: ev.eventName.trim(),
      region: ev.region,
      peril: ev.peril,
      groundUpLoss: Number(ev.groundUp),
      ...(pcs ? { pcsId: pcs } : {}),
      ...(industry !== '' && Number.isFinite(industryN) ? { industryLossM: industryN } : {}),
    };
  });
}

function parseStoredEvents(data: unknown): ManualBurnEvent[] {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return [];
  const events = (data as { events?: unknown }).events;
  if (!Array.isArray(events)) return [];
  return events.flatMap((item, index) => {
    if (!item || typeof item !== 'object') return [];
    const row = item as Record<string, unknown>;
    const eventName = typeof row.eventName === 'string' ? row.eventName.trim() : '';
    const region = typeof row.region === 'string' ? row.region : '';
    const peril = typeof row.peril === 'string' ? row.peril : '';
    if (!eventName || !region || !peril) return [];
    const pcs = row.pcsStatus === 'KNOWN' && typeof row.pcsId === 'string' ? row.pcsId : '';
    return [
      {
        localId: `stored-${index}-${eventName}`,
        year: typeof row.year === 'number' ? row.year : 2022,
        eventName,
        pcsId: pcs,
        region,
        peril,
        industryLoss: typeof row.industryLossM === 'number' ? String(row.industryLossM) : '',
        groundUp: typeof row.groundUpLoss === 'number' ? String(row.groundUpLoss) : '0',
      },
    ];
  });
}

function mergeExposureRows(current: YearlyExposureFactor[], incoming: YearlyExposureFactor[]): YearlyExposureFactor[] {
  const byYear = new Map<number, YearlyExposureFactor>();
  for (const row of current) byYear.set(row.year, { ...row });
  for (const row of incoming) {
    const prev = byYear.get(row.year);
    if (!prev) {
      byYear.set(row.year, { ...row });
      continue;
    }
    byYear.set(row.year, {
      ...prev,
      policyCount: row.policyCount ?? prev.policyCount,
      premiumM: row.premiumM ?? prev.premiumM,
      tivM: row.tivM ?? prev.tivM,
      customFactor: row.customFactor ?? prev.customFactor,
      currency: row.currency || prev.currency,
      sourceFilename: row.sourceFilename || prev.sourceFilename,
      sourceDocument: row.sourceDocument || prev.sourceDocument,
      sourcePage: row.sourcePage || prev.sourcePage,
      sourceSnippet: row.sourceSnippet || prev.sourceSnippet,
    });
  }
  return [...byYear.values()].sort((a, b) => a.year - b.year);
}

interface ExposureTrendDocument {
  programmeId: string;
  exposureTrendBasis: ExposureTrendBasis;
  trendReferenceYear: number | null;
  rows: YearlyExposureFactor[];
}

function computeDerivedExposureFactors(
  rows: YearlyExposureFactor[],
  basis: ExposureTrendBasis,
  referenceYear: number | null,
): Record<number, number> {
  if (!rows.length || basis === 'NONE') return {};
  const sorted = [...rows].sort((a, b) => a.year - b.year);
  const byYear = new Map<number, YearlyExposureFactor>(sorted.map((r) => [r.year, r]));

  if (basis === 'CUSTOM') {
    const out: Record<number, number> = {};
    for (const r of sorted) {
      if (r.customFactor != null && Number.isFinite(r.customFactor) && r.customFactor > 0) {
        out[r.year] = Number(r.customFactor.toFixed(4));
      }
    }
    return out;
  }

  const getMetric = (r: YearlyExposureFactor, key: 'tivM' | 'premiumM' | 'policyCount'): number | null => {
    const v = r[key];
    return typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : null;
  };

  const getRef = (key: 'tivM' | 'premiumM' | 'policyCount'): number | null => {
    if (referenceYear != null) {
      const refRow = byYear.get(referenceYear);
      if (refRow) {
        const rv = getMetric(refRow, key);
        if (rv != null) return rv;
      }
    }
    for (let i = sorted.length - 1; i >= 0; i -= 1) {
      const rv = getMetric(sorted[i], key);
      if (rv != null) return rv;
    }
    return null;
  };

  const basisKeyMap: Partial<Record<ExposureTrendBasis, 'tivM' | 'premiumM' | 'policyCount'>> = {
    TIV: 'tivM',
    PREMIUM: 'premiumM',
    POLICY_COUNT: 'policyCount',
  };

  const directKey = basisKeyMap[basis];
  if (directKey) {
    const refVal = getRef(directKey);
    if (refVal == null) return {};
    const out: Record<number, number> = {};
    for (const r of sorted) {
      const v = getMetric(r, directKey);
      if (v != null) out[r.year] = Number((refVal / v).toFixed(4));
    }
    return out;
  }

  // COMBINED: customFactor if set, otherwise geometric mean of available metric ratios
  const refs = {
    tivM: getRef('tivM'),
    premiumM: getRef('premiumM'),
    policyCount: getRef('policyCount'),
  };
  const out: Record<number, number> = {};
  for (const r of sorted) {
    if (r.customFactor != null && Number.isFinite(r.customFactor) && r.customFactor > 0) {
      out[r.year] = Number(r.customFactor.toFixed(4));
      continue;
    }
    const ratios: number[] = [];
    (['tivM', 'premiumM', 'policyCount'] as const).forEach((k) => {
      const rv = refs[k];
      const v = getMetric(r, k);
      if (rv != null && v != null) ratios.push(rv / v);
    });
    if (ratios.length > 0) {
      const prod = ratios.reduce((acc, x) => acc * x, 1);
      out[r.year] = Number(Math.pow(prod, 1 / ratios.length).toFixed(4));
    }
  }
  return out;
}

function parseOverrideInput(raw: string | undefined): number | undefined {
  if (raw == null) return undefined;
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  const n = Number(trimmed);
  if (!Number.isFinite(n) || n < 0) return undefined;
  return n;
}

function formatIndustryLoss(lossM: number | null | undefined): string {
  if (lossM == null || !Number.isFinite(lossM)) return '';
  if (lossM >= 1000) return `$${(lossM / 1000).toFixed(1)}B`;
  return `$${lossM.toFixed(0)}M`;
}

const SCAN_POLL_MS = 400;
const SCAN_POLL_MISSES = 5;

function scanFileLabel(doc: DocumentClaimExtractStatus): { text: string; className: string; title: string } {
  const summary = (doc.readSummary || '').trim();
  const warningText = doc.warnings.join('; ');
  const detail = [summary, doc.error, warningText].filter(Boolean).join(' · ');
  if (doc.status === 'IGNORED') {
    return {
      text: 'Ignored (skipped)',
      className: 'badge status-ignored',
      title: doc.warnings.join('; ') || 'Left out of AI notes and claims scanning.',
    };
  }
  if (doc.status === 'SCANNING') {
    return {
      text: 'Scanning',
      className: 'badge status-scanning',
      title: 'This file is being scanned.',
    };
  }
  if (doc.status === 'EXTRACTED') {
    const exposure = (doc.exposureRowsCount ?? 0) > 0 ? ` · ${doc.exposureRowsCount} exp yrs` : '';
    return {
      text: `${doc.claimsCount} claim${doc.claimsCount === 1 ? '' : 's'}${exposure}`,
      className: 'badge status-bound',
      title: detail || `${doc.claimsCount} claims extracted`,
    };
  }
  if (doc.status === 'FAILED') {
    return {
      text: 'Failed',
      className: 'badge status-declined',
      title: detail || 'This file could not be read.',
    };
  }
  const unread = /not read|failed|rejected/i.test(detail);
  return {
    text: unread ? 'No claims found · page read failed' : 'No claims found',
    className: 'badge status-submission',
    title: detail || 'Scanned. No claims found.',
  };
}

function SourceCite({
  documentName,
  page,
  snippet,
}: {
  documentName?: string | null;
  page?: string | null;
  snippet?: string | null;
}) {
  const doc = (documentName || '').trim();
  const pageText = (page || '').trim();
  const quote = (snippet || '').trim();
  if (!doc && !pageText && !quote) return <span>—</span>;
  const pageLabel = /^\d+$/.test(pageText) ? `p. ${pageText}` : pageText;
  const label = [doc, pageLabel].filter(Boolean).join(' · ');
  if (!quote) return <span title={label}>{label}</span>;
  return (
    <details className="source-cite">
      <summary title={quote}>{label || 'Source'}</summary>
      <p className="source-snippet">{quote}</p>
    </details>
  );
}

function describeScan(res: IntakeClaimsPullResponse): string | null {
  if ((res.documentsScanned ?? 0) === 0) return null;
  const claims = res.claims?.length ?? 0;
  const exposure = res.exposureHistory?.length ?? 0;
  if (claims === 0 && exposure === 0) return 'No claims or exposure tables found.';
  const bits: string[] = [];
  if (claims > 0) bits.push(`${claims} claim${claims === 1 ? '' : 's'}`);
  if (exposure > 0) bits.push(`${exposure} exposure year${exposure === 1 ? '' : 's'}`);
  return `Extracted ${bits.join(' and ')}.`;
}

function readableScanError(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err ?? 'Scanning submissions failed.');
  const cleaned = raw
    .replace(/bearer\s+\S+/gi, 'bearer [redacted]')
    .replace(/\b(?:sk-|xai-|AIza)[A-Za-z0-9_-]{6,}/g, '[redacted]')
    .replace(/\s+/g, ' ')
    .trim();
  return cleaned.slice(0, 240) || 'Scanning submissions failed.';
}

export function BurnAndClaims({ programme }: { programme: BurnAndClaimsProgramme }) {
  const { fmtMoneyM, unitM, mark } = moneyIn(programme.currency);
  const qc = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const scanRun = useRef(0);

  const [trend, setTrend] = useState(0.035);
  const [credWeight, setCredWeight] = useState(0.3);
  const [useExtractedHistory, setUseExtractedHistory] = useState(false);

  // Unsaved programmes use the earliest event year through the current calendar year.
  const [startYear, setStartYear] = useState(calendarYear);
  const [endYear, setEndYear] = useState(calendarYear);

  // Per-row alternative override loss ($M) keyed by claim row index
  const [overrideLosses, setOverrideLosses] = useState<Record<number, string>>({});

  // Per-row PCS manual override / confirmation keyed by claim row index
  const [pcsOverrides, setPcsOverrides] = useState<Record<number, PcsEventMatch | null>>({});

  // Editable yearly exposure trending factors (AI/heuristic extracted from submissions or manually entered)
  const [exposureRows, setExposureRows] = useState<YearlyExposureFactor[]>([]);
  const [exposureBasis, setExposureBasis] = useState<ExposureTrendBasis>('NONE');
  const [trendRefYear, setTrendRefYear] = useState<number | null>(null);

  const [claimNo, setClaimNo] = useState('');
  const [claimEvent, setClaimEvent] = useState('');
  const [claimLoss, setClaimLoss] = useState<number | ''>('');
  const [claimDate, setClaimDate] = useState('2027-09-05');
  const [claimRp, setClaimRp] = useState('');
  const [editingClaimId, setEditingClaimId] = useState<string | null>(null);
  const [claimDraft, setClaimDraft] = useState<ClaimDraft | null>(null);
  const [claimNotice, setClaimNotice] = useState<string | null>(null);
  const [saveStatus, setSaveStatus] = useState<string | null>(null);
  const saveFlash = useRef(false);
  const exposureTouched = useRef(false);
  const exposureSaveSeq = useRef(0);
  const programmeIdRef = useRef(programme.programmeId);
  programmeIdRef.current = programme.programmeId;
  const [historyEditIdx, setHistoryEditIdx] = useState<number | null>(null);
  const [historyDraft, setHistoryDraft] = useState<HistoryDraft | null>(null);
  const [historyClaimIds, setHistoryClaimIds] = useState<Record<number, string>>({});
  const [editSurface, setEditSurface] = useState<'claim-ledger' | 'claim-burn' | 'history-table' | 'history-burn' | null>(null);
  const [asIfEditId, setAsIfEditId] = useState<string | null>(null);
  const [asIfDraft, setAsIfDraft] = useState<ManualBurnEvent | null>(null);

  const [pullResult, setPullResult] = useState<IntakeClaimsPullResponse | null>(null);
  const [scanning, setScanning] = useState<{
    completed: number;
    total: number;
    label: string;
    documents: DocumentClaimExtractStatus[];
  } | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);
  const [scanNotice, setScanNotice] = useState<string | null>(null);
  const [importNotice, setImportNotice] = useState<string | null>(null);
  const [burnSubTab, setBurnSubTab] = useState<'burn' | 'pareto' | 'claims'>('burn');
  const [extractSort, setExtractSort] = useState<TableSort | null>(null);
  const [exposureSort, setExposureSort] = useState<TableSort | null>(null);
  const [burnSort, setBurnSort] = useState<TableSort | null>(null);
  const [claimSort, setClaimSort] = useState<TableSort | null>(null);
  const [eventSort, setEventSort] = useState<TableSort | null>(null);
  const [manualEvents, setManualEvents] = useState<ManualBurnEvent[]>([]);
  const [editorActive, setEditorActive] = useState(false);
  const [draftYear, setDraftYear] = useState<number | ''>('');
  const [draftName, setDraftName] = useState('');
  const [draftPcs, setDraftPcs] = useState('');
  const [draftRegion, setDraftRegion] = useState('');
  const [draftPeril, setDraftPeril] = useState('');
  const [draftIndustry, setDraftIndustry] = useState('');
  const [draftGroundUp, setDraftGroundUp] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const onExtractSort = (column: string) => setExtractSort((current) => toggleSort(current, column));
  const onExposureSort = (column: string) => setExposureSort((current) => toggleSort(current, column));
  const onBurnSort = (column: string) => setBurnSort((current) => toggleSort(current, column));
  const onClaimSort = (column: string) => setClaimSort((current) => toggleSort(current, column));
  const onEventSort = (column: string) => setEventSort((current) => toggleSort(current, column));

  const defaultRp = programme.regionPerils[0] ?? 'US-FL-WS';

  const regionChoicesQ = useQuery({
    // The house list plus the keys of this programme's own loss table (a state-level upload, say).
    queryKey: ['burnRegionPerils', programme.programmeId],
    queryFn: () =>
      fetchJson<unknown>(`/api/burn-cost/region-perils?programmeId=${encodeURIComponent(programme.programmeId)}`),
    staleTime: 5 * 60 * 1000,
  });
  const regionPairs = structuringPairs(regionChoicesQ.data);
  const regionOptions = regionsOf(regionPairs);
  const selectedRegion = regionOptions.includes(draftRegion) ? draftRegion : (regionOptions[0] ?? 'US-FL');
  const perilOptions = perilsFor(regionPairs, selectedRegion);
  const selectedPeril = perilOptions.includes(draftPeril) ? draftPeril : (perilOptions[0] ?? 'WS');

  const pcsCatalogQ = useQuery({
    queryKey: ['pcsEvents'],
    queryFn: () => intakeApi.listPcsEvents(),
    staleTime: 5 * 60 * 1000,
  });
  const pcsCatalog: PcsEventRecord[] = pcsCatalogQ.data ?? [];

  const toCustomHistory = (rows: ExtractedClaimRow[], overrides: Record<number, string>) =>
    rows
      .map((r, idx) => {
        const ov = parseOverrideInput(overrides[idx]);
        if (ov === undefined && r.amountM <= 0) return null;
        const yr =
          r.year ??
          (r.occurrenceDate ? Number(r.occurrenceDate.slice(0, 4)) : 2024);
        const safeYr = Number.isFinite(yr) && yr >= 1900 && yr <= 2100 ? yr : 2024;
        const occ = r.occurrenceDate
          ? `${r.occurrenceDate.slice(0, 10)}T12:00:00Z`
          : `${safeYr}-09-01T12:00:00Z`;
        return {
          year: safeYr,
          eventName: r.description || `Client Claim #${idx + 1}`,
          occurrenceDatetime: occ,
          regionPerilKey: r.regionPerilKey || defaultRp,
          groundUpLoss: r.amountM,
          ...(ov !== undefined ? { overrideLoss: ov } : {}),
          ldf: 1.0,
          sourceRef: `history:${idx}`,
          ...(r.currency ? { currency: r.currency } : {}),
        };
      })
      .filter((item): item is NonNullable<typeof item> => item !== null);

  const effectiveRefYear = useMemo(() => {
    if (trendRefYear != null) return trendRefYear;
    if (!exposureRows.length) return null;
    return Math.max(...exposureRows.map((r) => r.year));
  }, [exposureRows, trendRefYear]);

  const derivedFactors = useMemo(
    () => computeDerivedExposureFactors(exposureRows, exposureBasis, effectiveRefYear),
    [exposureRows, exposureBasis, effectiveRefYear],
  );

  const burnMut = useMutation({
    mutationFn: (opts?: BurnRunOverrides) => {
      const explicitEvents = opts && 'events' in opts ? opts.events : undefined;
      const useManual = explicitEvents !== undefined ? explicitEvents !== null : editorActive;
      const activeUseExtracted = opts?.useExtracted ?? useExtractedHistory;
      const sourceRows = useManual
        ? []
        : (opts?.customRows ?? (activeUseExtracted ? pullResult?.claims ?? [] : []));
      const activeOverrides = opts?.overrideLosses ?? overrideLosses;
      const useClaimLedger = Boolean(opts && 'claimHistory' in opts);
      const customOwnHistory = useClaimLedger
        ? (opts?.claimHistory ?? [])
        : sourceRows.length > 0
          ? toCustomHistory(sourceRows, activeOverrides)
          : undefined;
      const eventsBody = useClaimLedger || !useManual ? undefined : (explicitEvents ?? eventPayload(manualEvents));
      const sendingEvents = Array.isArray(eventsBody);
      const historyBody = sendingEvents
        ? undefined
        : useClaimLedger
          ? (opts?.claimHistory ?? [])
          : customOwnHistory ?? [];

      const sYr = opts?.startYear ?? startYear;
      const eYr = opts?.endYear ?? endYear;
      const safeStart = Math.min(sYr, eYr);
      const safeEnd = Math.max(sYr, eYr);

      const activeExpRows = opts?.exposureRows ?? exposureRows;
      const activeBasis = opts?.exposureBasis ?? exposureBasis;
      const activeRefYr =
        opts?.trendRefYear !== undefined
          ? opts.trendRefYear
          : effectiveRefYear;

      const includeExposure = activeBasis !== 'NONE' && activeExpRows.length > 0;

      return postJson<Record<string, any>>('/api/burn-cost/evaluate', {
        programmeId: programme.programmeId,
        startYear: safeStart,
        endYear: safeEnd,
        annualSeverityTrend: trend,
        credibilityWeightBurn: credWeight,
        ...(historyBody !== undefined ? { customOwnHistory: historyBody } : {}),
        ...(sendingEvents ? { events: eventsBody } : {}),
        ...(includeExposure
          ? {
              exposureTrendBasis: activeBasis,
              ...(activeRefYr != null ? { trendReferenceYear: activeRefYr } : {}),
              yearlyExposureFactors: activeExpRows.map((r) => {
                const allowCustom = activeBasis === 'CUSTOM' || activeBasis === 'COMBINED';
                const safeCustom =
                  allowCustom &&
                  typeof r.customFactor === 'number' &&
                  Number.isFinite(r.customFactor) &&
                  r.customFactor > 0 &&
                  r.customFactor <= 100
                    ? r.customFactor
                    : null;
                return {
                  year: r.year,
                  policyCount: typeof r.policyCount === 'number' && r.policyCount >= 0 ? r.policyCount : null,
                  premiumM: typeof r.premiumM === 'number' && r.premiumM >= 0 ? r.premiumM : null,
                  tivM: typeof r.tivM === 'number' && r.tivM >= 0 ? r.tivM : null,
                  ...(safeCustom !== null ? { customFactor: safeCustom } : {}),
                };
              }),
            }
          : {}),
      });
    },
    onSuccess: () => {
      if (!saveFlash.current) return;
      saveFlash.current = false;
      setSaveStatus('Saved');
    },
    onError: () => {
      if (!saveFlash.current) return;
      saveFlash.current = false;
      setSaveStatus('Could not save');
    },
  });

  const claimsQ = useQuery({
    queryKey: ['claims', programme.programmeId],
    queryFn: () => fetchJson<any[]>(`/api/claims?programmeId=${encodeURIComponent(programme.programmeId)}`),
  });

  const noteSave = () => {
    saveFlash.current = true;
    setSaveStatus('Saving…');
  };

  const persistExposure = async (
    rows: YearlyExposureFactor[],
    basis: ExposureTrendBasis,
    refYear: number | null,
    mode: 'replace' | 'merge',
  ) => {
    exposureTouched.current = true;
    const seq = ++exposureSaveSeq.current;
    const savedFor = programme.programmeId;
    setSaveStatus('Saving…');
    try {
      const saved = await putJson<ExposureTrendDocument>('/api/burn-cost/exposure', {
        programmeId: savedFor,
        mode,
        exposureTrendBasis: basis,
        trendReferenceYear: refYear,
        rows,
      });
      if (seq !== exposureSaveSeq.current || programmeIdRef.current !== savedFor) return;
      if (saved && Array.isArray(saved.rows)) {
        setExposureRows(saved.rows);
        if (saved.exposureTrendBasis) setExposureBasis(saved.exposureTrendBasis);
        setTrendRefYear(saved.trendReferenceYear ?? null);
      }
      setSaveStatus('Saved');
    } catch {
      if (seq !== exposureSaveSeq.current || programmeIdRef.current !== savedFor) return;
      setSaveStatus('Could not save');
    }
  };

  const applyPullResponse = (res: IntakeClaimsPullResponse) => {
    setPullResult(res);
    setImportNotice(null);
    setOverrideLosses({});
    setPcsOverrides({});
    setHistoryEditIdx(null);
    setHistoryDraft(null);
    setHistoryClaimIds({});

    const pulledExp = res.exposureHistory ?? [];
    if (pulledExp.length > 0) {
      let nextBasis: ExposureTrendBasis = exposureBasis;
      if (exposureBasis === 'NONE') {
        if (pulledExp.some((r) => (r.tivM ?? 0) > 0)) nextBasis = 'TIV';
        else if (pulledExp.some((r) => (r.premiumM ?? 0) > 0)) nextBasis = 'PREMIUM';
        else if (pulledExp.some((r) => (r.policyCount ?? 0) > 0)) nextBasis = 'POLICY_COUNT';
      }
      const latestYr = Math.max(...pulledExp.map((r) => r.year));
      setExposureBasis(nextBasis);
      setTrendRefYear(latestYr);
      setExposureRows((prev) => mergeExposureRows(prev, pulledExp));
      void persistExposure(pulledExp, nextBasis, latestYr, 'merge');
    }
  };

  const showScanProgress = (status: IntakeClaimsPullResponse) => {
    setScanning({
      completed: status.completed ?? 0,
      total: status.total ?? 0,
      label: (status.progress || '').trim(),
      documents: status.documents ?? [],
    });
  };

  const finishScan = (run: number, status: IntakeClaimsPullResponse) => {
    if (scanRun.current !== run) return;
    setScanning(null);
    applyPullResponse(status);
    setScanNotice(describeScan(status));
    if (status.providerError) setScanError(status.providerError);
  };

  const waitForScan = async (
    run: number,
    first: IntakeClaimsPullResponse,
    poll: () => Promise<IntakeClaimsPullResponse>,
  ): Promise<IntakeClaimsPullResponse | null> => {
    let status = first;
    let misses = 0;
    while (status.state === 'RUNNING') {
      showScanProgress(status);
      await new Promise((resolve) => setTimeout(resolve, SCAN_POLL_MS));
      if (scanRun.current !== run) return null;
      try {
        status = await poll();
        misses = 0;
      } catch (err) {
        misses += 1;
        if (misses >= SCAN_POLL_MISSES) throw err;
        continue;
      }
      if (scanRun.current !== run) return null;
      if (status.state === 'RUNNING') showScanProgress(status);
      if (status.state === 'IDLE') {
        throw new Error('The submission scan did not finish. Try again.');
      }
    }
    if (status.state === 'FAILED') {
      throw new Error(status.providerError || status.errors?.[0] || 'The submission scan did not finish.');
    }
    return status;
  };

  const onPullClaims = () => {
    const run = ++scanRun.current;
    setScanError(null);
    setScanNotice(null);
    setScanning({ completed: 0, total: 0, label: '', documents: [] });
    void (async () => {
      try {
        const started = await intakeApi.pullClaims({ programmeId: programme.programmeId });
        if (scanRun.current !== run) return;
        const status = await waitForScan(run, started, () =>
          intakeApi.claimsPullStatus(programme.programmeId),
        );
        if (!status) return;
        finishScan(run, status);
      } catch (err) {
        if (scanRun.current !== run) return;
        setScanning(null);
        setScanError(readableScanError(err));
      }
    })();
  };

  const onUploadLossRun = (file: File) => {
    const run = ++scanRun.current;
    setScanError(null);
    setScanNotice(null);
    setScanning({ completed: 0, total: 1, label: `Reading ${file.name}...`, documents: [] });
    void (async () => {
      try {
        const started = await intakeApi.extractClaimsFile(file, programme.programmeId);
        if (scanRun.current !== run) return;
        const status = await waitForScan(run, started, () => {
          if (!started.jobId) {
            throw new Error('The loss run extraction did not finish.');
          }
          return intakeApi.claimsJobStatus(started.jobId);
        });
        if (!status) return;
        if (fileInputRef.current) fileInputRef.current.value = '';
        finishScan(run, status);
      } catch (err) {
        if (scanRun.current !== run) return;
        setScanning(null);
        setScanError(readableScanError(err));
      }
    })();
  };

  const remapPcsMut = useMutation({
    mutationFn: (rows: ExtractedClaimRow[]) =>
      intakeApi.matchPcsEvents(
        rows.map((r) => ({
          occurrenceDate: r.occurrenceDate,
          year: r.year,
          description: r.description,
          perilCause: r.perilCause,
          regionPerilKey: r.regionPerilKey,
          amountM: r.amountM,
        })),
        true,
      ),
    onSuccess: (res) => {
      setPcsOverrides((prev) => {
        const next = { ...prev };
        res.matches.forEach((m, idx) => {
          // Preserve already manually confirmed overrides
          if (next[idx]?.confirmed && next[idx]?.matchMethod === 'MANUAL') return;
          next[idx] = m;
        });
        return next;
      });
    },
  });

  const stableClaimKey = (r: ExtractedClaimRow, yr: number) => {
    const raw = `${r.sourceFilename}|${r.occurrenceDate ?? yr}|${r.description.trim().toLowerCase()}|${r.amountM.toFixed(6)}`;
    let hash = 2166136261;
    for (let i = 0; i < raw.length; i += 1) {
      hash ^= raw.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    return `SUB-${yr}-${(hash >>> 0).toString(36).toUpperCase().slice(0, 6)}`;
  };

  const importExtractedMut = useMutation({
    mutationFn: (rows: ExtractedClaimRow[]) => {
      const claimsPayload = rows.map((r, idx) => {
        const yr = r.year ?? (r.occurrenceDate ? Number(r.occurrenceDate.slice(0, 4)) : 2024);
        const safeYr = Number.isFinite(yr) && yr >= 1900 && yr <= 2100 ? yr : 2024;
        const occ = r.occurrenceDate
          ? `${r.occurrenceDate.slice(0, 10)}T12:00:00Z`
          : `${safeYr}-09-01T12:00:00Z`;
        const activePcs = idx in pcsOverrides ? pcsOverrides[idx] : r.pcsMatch ?? null;
        const pcsTag = activePcs ? ` · ${activePcs.pcsSerial} (${activePcs.eventName})` : '';
        const overrideVal = parseOverrideInput(overrideLosses[idx] ?? '');
        const effectiveLossM = overrideVal !== undefined ? overrideVal : r.amountM;
        return {
          claimNo: r.claimNo || stableClaimKey(r, safeYr),
          programmeId: programme.programmeId,
          eventName: r.description,
          occurrenceDatetime: occ,
          regionPerilKey: r.regionPerilKey || defaultRp,
          groundUpLoss: effectiveLossM,
          status: r.status || 'ESTIMATE',
          currency: r.currency || programme.currency || 'USD',
          note: `Extracted from ${r.sourceFilename}${r.perilCause ? ` (${r.perilCause})` : ''}${pcsTag}`,
          sourceDocument: r.sourceDocument || r.sourceFilename || '',
          sourcePage: r.sourcePage || '',
          sourceSnippet: r.sourceSnippet || '',
        };
      });
      return postJson<{ importedCount: number; skippedCount: number }>('/api/claims/import-batch', {
        programmeId: programme.programmeId,
        claims: claimsPayload,
      });
    },
    onSuccess: ({ importedCount, skippedCount }) => {
      const skipPart = skippedCount > 0 ? ` (${skippedCount} duplicate${skippedCount === 1 ? '' : 's'} skipped)` : '';
      setImportNotice(
        `Imported ${importedCount} extracted claim${importedCount === 1 ? '' : 's'} into this deal's Claims Ledger${skipPart}.`,
      );
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['claims', programme.programmeId] });
      qc.invalidateQueries({ queryKey: ['contractDossier', programme.programmeId] });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
    },
  });

  const claimLossReady = claimLoss !== '' && Number.isFinite(claimLoss) && claimLoss >= 0;
  const addClaimMut = useMutation({
    mutationFn: () =>
      postJson('/api/claims', {
        claimNo,
        programmeId: programme.programmeId,
        eventName: claimEvent,
        occurrenceDatetime: `${(claimDate || '2027-09-05').slice(0, 10)}T12:00:00Z`,
        regionPerilKey: claimRp || defaultRp,
        groundUpLoss: claimLoss,
        currency: programme.currency || 'USD',
        status: 'CASE_RESERVE',
        note: 'Initial cedent bordereaux advice',
      }),
    onSuccess: () => {
      setClaimNo('');
      setClaimEvent('');
      setClaimLoss('');
      qc.invalidateQueries({ queryKey: ['claims', programme.programmeId] });
      qc.invalidateQueries({ queryKey: ['contractDossier', programme.programmeId] });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
    },
  });

  const evalClaimsMut = useMutation({
    mutationFn: () => postJson<DeterministicRunResponse>(`/api/claims/evaluate/${encodeURIComponent(programme.programmeId)}`),
  });

  const editorActiveRef = useRef(false);
  const manualEventsRef = useRef<ManualBurnEvent[]>([]);
  const bootedProgramme = useRef<string | null>(null);
  const yearsCustomisedRef = useRef(false);
  const windowReadyRef = useRef(false);
  const appliedWindowRef = useRef<{ startYear: number; endYear: number } | null>(null);
  editorActiveRef.current = editorActive;
  manualEventsRef.current = manualEvents;

  useEffect(() => {
    const seeded = splitRegionPeril(programme.regionPerils[0] ?? 'US-FL-WS');
    scanRun.current += 1;
    bootedProgramme.current = null;
    editorActiveRef.current = false;
    manualEventsRef.current = [];
    setScanning(null);
    setScanError(null);
    setScanNotice(null);
    setPullResult(null);
    setUseExtractedHistory(false);
    setImportNotice(null);
    setOverrideLosses({});
    setPcsOverrides({});
    exposureTouched.current = false;
    setSaveStatus(null);
    setExposureRows([]);
    setExposureBasis('NONE');
    setTrendRefYear(null);
    yearsCustomisedRef.current = false;
    windowReadyRef.current = false;
    setStartYear(calendarYear());
    setEndYear(calendarYear());
    setManualEvents([]);
    setEditorActive(false);
    setEditingClaimId(null);
    setClaimDraft(null);
    setClaimNotice(null);
    setHistoryEditIdx(null);
    setHistoryDraft(null);
    setHistoryClaimIds({});
    setEditSurface(null);
    setAsIfEditId(null);
    setAsIfDraft(null);
    setFormError(null);
    setDraftYear('');
    setDraftName('');
    setDraftPcs('');
    setDraftIndustry('');
    setDraftGroundUp('');
    setDraftRegion(seeded.region);
    setDraftPeril(seeded.peril);
  }, [programme.programmeId]);

  useEffect(() => {
    if (!claimsQ.isSuccess) return;
    if (bootedProgramme.current === programme.programmeId) return;
    bootedProgramme.current = programme.programmeId;
    if (editorActiveRef.current || manualEventsRef.current.length > 0) return;
    let cancelled = false;
    const claims = claimsQ.data ?? [];
    const programmeId = programme.programmeId;
    Promise.all([
      fetchJson<unknown>(`/api/burn-cost/events?programmeId=${encodeURIComponent(programmeId)}`).catch(() => null),
      fetchJson<unknown>(`/api/burn-cost/year-window?programmeId=${encodeURIComponent(programmeId)}`).catch(() => null),
    ])
      .then(([eventsData, windowData]) => {
        if (cancelled || editorActiveRef.current || manualEventsRef.current.length > 0) return;
        if (programmeIdRef.current !== programmeId) return;
        const saved = parseBurnYearWindow(windowData);
        const stored = parseStoredEvents(eventsData);
        if (saved) {
          yearsCustomisedRef.current = true;
          setStartYear(saved.startYear);
          setEndYear(saved.endYear);
          if (saved.annualSeverityTrend != null) setTrend(saved.annualSeverityTrend);
          if (saved.credibilityWeightBurn != null) setCredWeight(saved.credibilityWeightBurn);
        }
        const claimYears = claims.map((claim) => claimYear(claim.occurrenceDatetime));
        const window = saved ?? defaultBurnWindow([...stored.map((event) => event.year), ...claimYears]);
        if (!saved) {
          setStartYear(window.startYear);
          setEndYear(window.endYear);
        }
        appliedWindowRef.current = { startYear: window.startYear, endYear: window.endYear };
        windowReadyRef.current = true;
        if (stored.length > 0) {
          setManualEvents(stored);
          setEditorActive(true);
          burnMut.mutate({
            events: eventPayload(stored),
            customRows: [],
            useExtracted: false,
            startYear: window.startYear,
            endYear: window.endYear,
          });
          return;
        }
        if (claims.length > 0) {
          const rows = ledgerToHistory(claims);
          setEditorActive(false);
          burnMut.mutate({ claimHistory: rows, events: null, startYear: window.startYear, endYear: window.endYear });
          return;
        }
        burnMut.mutate({
          claimHistory: [],
          events: null,
          customRows: [],
          useExtracted: false,
          startYear: window.startYear,
          endYear: window.endYear,
          exposureRows: [],
          exposureBasis: 'NONE',
          trendRefYear: null,
        });
      })
      .catch(() => {
        if (cancelled) return;
        const window = defaultBurnWindow([]);
        windowReadyRef.current = true;
        setStartYear(window.startYear);
        setEndYear(window.endYear);
        burnMut.mutate({ claimHistory: [], events: null, startYear: window.startYear, endYear: window.endYear });
      });
    return () => {
      cancelled = true;
    };
  }, [programme.programmeId, claimsQ.isSuccess, claimsQ.data]);

  useEffect(() => {
    let cancelled = false;
    fetchJson<ExposureTrendDocument>(
      `/api/burn-cost/exposure?programmeId=${encodeURIComponent(programme.programmeId)}`,
    )
      .then((doc) => {
        if (cancelled || exposureTouched.current) return;
        if (!doc || !Array.isArray(doc.rows)) return;
        if (doc.rows.length === 0 && (doc.exposureTrendBasis ?? 'NONE') === 'NONE' && doc.trendReferenceYear == null) {
          return;
        }
        setExposureRows(doc.rows);
        if (doc.exposureTrendBasis) setExposureBasis(doc.exposureTrendBasis);
        setTrendRefYear(doc.trendReferenceYear ?? null);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [programme.programmeId]);

  const windowForYears = (eventYears: number[]) => {
    if (yearsCustomisedRef.current) return { startYear, endYear };
    const next = defaultBurnWindow(eventYears);
    appliedWindowRef.current = next;
    setStartYear(next.startYear);
    setEndYear(next.endYear);
    return next;
  };

  const addManualEvent = () => {
    const name = draftName.trim();
    const groundUp = Number(draftGroundUp);
    const industry = draftIndustry.trim();
    const industryN = Number(industry);
    if (draftYear === '' || !Number.isFinite(draftYear) || draftYear < 1900 || draftYear > 2100) {
      setFormError('Enter a year from 1900 to 2100.');
      return;
    }
    if (!name) {
      setFormError('Enter an event name.');
      return;
    }
    if (!Number.isFinite(groundUp) || groundUp < 0) {
      setFormError('Enter a raw ground-up of zero or more.');
      return;
    }
    if (industry !== '' && (!Number.isFinite(industryN) || industryN < 0)) {
      setFormError('Industry loss must be blank or zero or more.');
      return;
    }
    if (!selectedRegion || !selectedPeril) {
      setFormError('Choose a region and a peril.');
      return;
    }
    setFormError(null);
    const added: ManualBurnEvent = {
      localId: `manual-${manualEvents.length}-${name}-${Date.now()}`,
      year: draftYear,
      eventName: name,
      pcsId: draftPcs.trim(),
      region: selectedRegion,
      peril: selectedPeril,
      industryLoss: industry,
      groundUp: String(groundUp),
    };
    const next = [...manualEvents, added];
    editorActiveRef.current = true;
    manualEventsRef.current = next;
    setEditorActive(true);
    setManualEvents(next);
    noteSave();
    const window = windowForYears(next.map((event) => event.year));
    burnMut.mutate({ events: eventPayload(next), startYear: window.startYear, endYear: window.endYear });
    setDraftName('');
    setDraftPcs('');
    setDraftIndustry('');
    setDraftGroundUp('');
  };

  const deleteAsIfEvent = (localId: string, name: string) => {
    const next = manualEvents.filter((ev) => ev.localId !== localId);
    editorActiveRef.current = true;
    manualEventsRef.current = next;
    setEditorActive(true);
    setManualEvents(next);
    if (asIfEditId === localId) {
      setAsIfEditId(null);
      setAsIfDraft(null);
    }
    noteSave();
    const window = windowForYears(next.map((event) => event.year));
    burnMut.mutate({ events: eventPayload(next), startYear: window.startYear, endYear: window.endYear });
    setClaimNotice(`Deleted as-if event ${name}.`);
  };

  const commitManualField = (localId: string, field: keyof ManualBurnEvent, raw: string) => {
    const current = manualEvents.find((ev) => ev.localId === localId);
    if (!current) return;
    const updated: ManualBurnEvent = { ...current };
    if (field === 'year') {
      const year = Number(raw);
      if (!Number.isFinite(year) || year < 1900 || year > 2100) {
        setFormError('Enter a year from 1900 to 2100.');
        return;
      }
      updated.year = Math.trunc(year);
    } else if (field === 'eventName') {
      const name = raw.trim();
      if (!name) {
        setFormError('Enter an event name.');
        return;
      }
      updated.eventName = name;
    } else if (field === 'pcsId') {
      updated.pcsId = raw.trim();
    } else if (field === 'region') {
      updated.region = raw;
      const perils = perilsFor(regionPairs, raw);
      if (perils.length > 0 && !perils.includes(updated.peril)) updated.peril = perils[0];
    } else if (field === 'peril') {
      updated.peril = raw;
    } else if (field === 'industryLoss') {
      if (raw.trim() !== '' && (!Number.isFinite(Number(raw)) || Number(raw) < 0)) {
        setFormError('Industry loss must be blank or zero or more.');
        return;
      }
      updated.industryLoss = raw.trim();
    } else if (field === 'groundUp') {
      const groundUp = Number(raw);
      if (!Number.isFinite(groundUp) || groundUp < 0) {
        setFormError('Enter a raw ground-up of zero or more.');
        return;
      }
      updated.groundUp = String(groundUp);
    } else {
      return;
    }
    setFormError(null);
    const next = manualEvents.map((ev) => (ev.localId === localId ? updated : ev));
    editorActiveRef.current = true;
    manualEventsRef.current = next;
    setManualEvents(next);
    setEditorActive(true);
    noteSave();
    const window = windowForYears(next.map((event) => event.year));
    burnMut.mutate({ events: eventPayload(next), startYear: window.startYear, endYear: window.endYear });
  };

  const saveAsIfEdit = () => {
    if (!asIfDraft) return;
    const name = asIfDraft.eventName.trim();
    const groundUp = Number(asIfDraft.groundUp);
    if (!name || !Number.isFinite(groundUp) || groundUp < 0) return;
    const saved = { ...asIfDraft, eventName: name, groundUp: String(groundUp) };
    const next = manualEvents.map((ev) => (ev.localId === saved.localId ? saved : ev));
    setManualEvents(next);
    setEditorActive(true);
    setAsIfEditId(null);
    setAsIfDraft(null);
    noteSave();
    const window = windowForYears(next.map((event) => event.year));
    burnMut.mutate({ events: eventPayload(next), startYear: window.startYear, endYear: window.endYear });
    setClaimNotice(`Saved as-if event ${name}.`);
  };

  const removeManualEvent = (localId: string) => {
    const name = manualEvents.find((ev) => ev.localId === localId)?.eventName ?? 'event';
    deleteAsIfEvent(localId, name);
  };

  const bc = burnMut.data;
  const extractedClaims = pullResult?.claims ?? [];

  useEffect(() => {
    if (!windowReadyRef.current || yearsCustomisedRef.current) return;
    const years = [
      ...manualEvents.map((event) => event.year),
      ...(claimsQ.data ?? []).map((claim) => claimYear(claim.occurrenceDatetime)),
      ...extractedClaims.map((row) => row.year ?? claimYear(row.occurrenceDate)),
    ];
    const next = defaultBurnWindow(years);
    const applied = appliedWindowRef.current;
    if (applied && applied.startYear === next.startYear && applied.endYear === next.endYear) return;
    appliedWindowRef.current = next;
    setStartYear(next.startYear);
    setEndYear(next.endYear);
    if (manualEvents.length > 0) {
      burnMut.mutate({ events: eventPayload(manualEvents), startYear: next.startYear, endYear: next.endYear });
      return;
    }
    if (useExtractedHistory && extractedClaims.length > 0) {
      burnMut.mutate({
        customRows: extractedClaims,
        useExtracted: true,
        overrideLosses,
        events: null,
        startYear: next.startYear,
        endYear: next.endYear,
      });
      return;
    }
    const claims = claimsQ.data ?? [];
    if (claims.length > 0) {
      burnMut.mutate({
        claimHistory: ledgerToHistory(claims),
        events: null,
        startYear: next.startYear,
        endYear: next.endYear,
      });
    }
  }, [manualEvents, claimsQ.data, extractedClaims, programme.programmeId, useExtractedHistory, overrideLosses]);

  const backingForEvent = (row: BurnEventResult) => {
    const ref = row.sourceRef || '';
    if (ref.startsWith('claim:')) {
      const claim = (claimsQ.data ?? []).find((item) => item.claimId === ref.slice('claim:'.length));
      if (claim) return { kind: 'claim' as const, claim };
    }
    if (ref.startsWith('history:')) {
      const idx = Number(ref.slice('history:'.length));
      const history = extractedClaims[idx];
      if (history) return { kind: 'history' as const, idx, row: history };
    }
    const claim = (claimsQ.data ?? []).find(
      (item) => item.eventName === row.eventName && claimYear(item.occurrenceDatetime) === row.year,
    );
    if (claim) return { kind: 'claim' as const, claim };
    const idx = extractedClaims.findIndex(
      (item) => item.description === row.eventName && (item.year === row.year || claimYear(item.occurrenceDate) === row.year),
    );
    if (idx >= 0) return { kind: 'history' as const, idx, row: extractedClaims[idx] };
    const asif = manualEvents.find((ev) => ev.eventName === row.eventName && ev.year === row.year);
    if (asif) return { kind: 'asif' as const, event: asif };
    return null;
  };

  const unifiedBurnEvents = useMemo(() => {
    const burnRows = Array.isArray(bc?.eventRows) ? (bc.eventRows as BurnEventResult[]) : [];
    const covered = (year: number, name: string, sourceRef?: string | null) =>
      burnRows.some(
        (row) =>
          (sourceRef != null && sourceRef !== '' && row.sourceRef === sourceRef) ||
          (row.year === year && row.eventName === name),
      );
    const extras: BurnEventResult[] = [];
    if (manualEvents.length > 0) {
      for (const ev of manualEvents) {
        if (covered(ev.year, ev.eventName)) continue;
        const raw = Number(ev.groundUp);
        const industry = ev.industryLoss.trim() === '' ? null : Number(ev.industryLoss);
        extras.push({
          year: ev.year,
          eventName: ev.eventName,
          pcsId: ev.pcsId.trim() || null,
          pcsStatus: ev.pcsId.trim() ? 'KNOWN' : 'UNMAPPED',
          region: ev.region,
          peril: ev.peril,
          industryLossM: industry != null && Number.isFinite(industry) ? industry : null,
          exposureFactor: 1,
          rawGroundUp: Number.isFinite(raw) ? raw : 0,
          trendedGroundUp: 0,
          sourceRef: null,
        });
      }
    } else if (useExtractedHistory && extractedClaims.length > 0) {
      extractedClaims.forEach((row, idx) => {
        const year = row.year ?? claimYear(row.occurrenceDate);
        const name = row.description || 'Claim';
        const sourceRef = `history:${idx}`;
        if (covered(year, name, sourceRef)) return;
        const parts = splitRegionPeril(String(row.regionPerilKey || defaultRp));
        extras.push({
          year,
          eventName: name,
          pcsId: null,
          pcsStatus: 'UNMAPPED',
          region: parts.region,
          peril: row.perilCause || parts.peril,
          industryLossM: null,
          exposureFactor: 1,
          rawGroundUp: Number(row.amountM) || 0,
          trendedGroundUp: 0,
          sourceRef,
        });
      });
    } else {
      for (const claim of claimsQ.data ?? []) {
        const year = claimYear(claim.occurrenceDatetime);
        const name = String(claim.eventName || 'Claim');
        const sourceRef = `claim:${claim.claimId}`;
        if (covered(year, name, sourceRef)) continue;
        const parts = splitRegionPeril(String(claim.regionPerilKey || defaultRp));
        const raw = Number(claim.latestGroundUpLoss);
        extras.push({
          year,
          eventName: name,
          pcsId: null,
          pcsStatus: 'UNMAPPED',
          region: parts.region,
          peril: parts.peril,
          industryLossM: null,
          exposureFactor: 1,
          rawGroundUp: Number.isFinite(raw) ? raw : 0,
          trendedGroundUp: 0,
          sourceRef,
        });
      }
    }
    return [...burnRows, ...extras];
  }, [bc, manualEvents, useExtractedHistory, extractedClaims, claimsQ.data, defaultRp]);

  const publishClaimHistory = (rows: ClaimHistoryRow[], extra?: Partial<BurnRunOverrides>) => {
    const window = windowForYears(rows.map((row) => row.year));
    setEditorActive(false);
    burnMut.mutate({
      claimHistory: rows,
      events: null,
      startYear: window.startYear,
      endYear: window.endYear,
      ...extra,
    });
  };

  const ledgerToHistory = (claims: any[]): ClaimHistoryRow[] =>
    claims.flatMap((claim) => {
      const loss = Number(claim.latestGroundUpLoss);
      if (!Number.isFinite(loss) || loss < 0) return [];
      const occurrence = String(claim.occurrenceDatetime || '');
      const year = claimYear(occurrence);
      return [
        {
          year,
          eventName: String(claim.eventName || 'Claim'),
          occurrenceDatetime: occurrenceStamp(occurrence, year),
          regionPerilKey: String(claim.regionPerilKey || defaultRp),
          groundUpLoss: loss,
          ldf: 1,
          sourceRef: `claim:${claim.claimId}`,
        },
      ];
    });

  const extractedToHistory = (rows: ExtractedClaimRow[], overrides: Record<number, string>): ClaimHistoryRow[] =>
    toCustomHistory(rows, overrides).map((row) => ({
      year: row.year,
      eventName: row.eventName,
      occurrenceDatetime: row.occurrenceDatetime,
      regionPerilKey: row.regionPerilKey,
      groundUpLoss: row.overrideLoss ?? row.groundUpLoss,
      ldf: row.ldf,
      ...(row.currency ? { currency: row.currency } : {}),
    }));

  const rememberClaims = (next: any[]) => {
    qc.setQueryData(['claims', programme.programmeId], next);
    qc.invalidateQueries({ queryKey: ['claims', programme.programmeId] });
    qc.invalidateQueries({ queryKey: ['contractDossier', programme.programmeId] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['portfolio'] });
  };

  const saveClaimMut = useMutation({
    mutationFn: (args: { claimId: string; body: Record<string, unknown> }) =>
      putJson<any>(`/api/claims/${encodeURIComponent(args.claimId)}`, args.body),
    onSuccess: (saved) => {
      const current = qc.getQueryData<any[]>(['claims', programme.programmeId]) ?? claimsQ.data ?? [];
      const next = current.some((row) => row.claimId === saved.claimId)
        ? current.map((row) => (row.claimId === saved.claimId ? saved : row))
        : [...current, saved];
      rememberClaims(next);
      setEditingClaimId(null);
      setClaimDraft(null);
      setClaimNotice(`Saved claim ${saved.claimNo}.`);
      publishClaimHistory(ledgerToHistory(next));
    },
  });

  const deleteClaimMut = useMutation({
    mutationFn: (claim: { claimId: string; claimNo: string }) =>
      fetchJson<any>(`/api/claims/${encodeURIComponent(claim.claimId)}`, { method: 'DELETE' }),
    onSuccess: (_saved, claim) => {
      const current = qc.getQueryData<any[]>(['claims', programme.programmeId]) ?? claimsQ.data ?? [];
      const next = current.filter((row) => row.claimId !== claim.claimId);
      rememberClaims(next);
      if (editingClaimId === claim.claimId) {
        setEditingClaimId(null);
        setClaimDraft(null);
      }
      setClaimNotice(`Deleted claim ${claim.claimNo}.`);
      publishClaimHistory(ledgerToHistory(next));
    },
  });

  const saveHistoryMut = useMutation({
    mutationFn: (args: { idx: number; row: ExtractedClaimRow; claimId?: string; note: string }) => {
      const year = args.row.year ?? claimYear(args.row.occurrenceDate, 2024);
      const payload = {
        claimNo: args.row.claimNo || stableClaimKey(args.row, year),
        programmeId: programme.programmeId,
        eventName: args.row.description,
        occurrenceDatetime: occurrenceStamp(args.row.occurrenceDate || '', year),
        regionPerilKey: args.row.regionPerilKey || defaultRp,
        groundUpLoss: args.row.amountM,
        status: claimStatus(args.row.status),
        currency: args.row.currency || programme.currency || 'USD',
        note: args.note,
      };
      if (args.claimId) return putJson<any>(`/api/claims/${encodeURIComponent(args.claimId)}`, payload);
      return postJson<any>('/api/claims', payload);
    },
    onSuccess: (saved, args) => {
      const stored = { ...args.row, claimNo: saved.claimNo || args.row.claimNo };
      const claims = (pullResult?.claims ?? []).map((row, idx) => (idx === args.idx ? stored : row));
      setPullResult((prev) => (prev ? { ...prev, claims } : prev));
      setHistoryClaimIds((prev) => ({ ...prev, [args.idx]: saved.claimId }));
      setHistoryEditIdx(null);
      setHistoryDraft(null);
      setClaimNotice(`Saved claim ${saved.claimNo}.`);
      const current = qc.getQueryData<any[]>(['claims', programme.programmeId]) ?? claimsQ.data ?? [];
      rememberClaims(current.some((row) => row.claimId === saved.claimId) ? current.map((row) => (row.claimId === saved.claimId ? saved : row)) : [...current, saved]);
      setUseExtractedHistory(true);
      publishClaimHistory(extractedToHistory(claims, overrideLosses), {
        customRows: claims,
        useExtracted: true,
        overrideLosses,
      });
    },
  });

  const deleteHistoryMut = useMutation({
    mutationFn: async (args: { idx: number; claimId?: string; label: string; nextClaims: ExtractedClaimRow[]; nextOverrides: Record<number, string> }) => {
      if (args.claimId) {
        await fetchJson(`/api/claims/${encodeURIComponent(args.claimId)}`, { method: 'DELETE' });
      }
      return args;
    },
    onSuccess: (args) => {
      const nextPcs = shiftKeyed(pcsOverrides, args.idx);
      setPullResult((prev) => (prev ? { ...prev, claims: args.nextClaims } : prev));
      setOverrideLosses(args.nextOverrides);
      setPcsOverrides(nextPcs);
      setHistoryClaimIds((prev) => shiftKeyed(prev, args.idx));
      if (historyEditIdx === args.idx) {
        setHistoryEditIdx(null);
        setHistoryDraft(null);
      } else if (historyEditIdx != null && historyEditIdx > args.idx) {
        setHistoryEditIdx(historyEditIdx - 1);
      }
      setClaimNotice(`Deleted claim ${args.label}.`);
      setUseExtractedHistory(args.nextClaims.length > 0);
      publishClaimHistory(extractedToHistory(args.nextClaims, args.nextOverrides), {
        customRows: args.nextClaims,
        useExtracted: args.nextClaims.length > 0,
        overrideLosses: args.nextOverrides,
      });
      qc.invalidateQueries({ queryKey: ['claims', programme.programmeId] });
      qc.invalidateQueries({ queryKey: ['contractDossier', programme.programmeId] });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
    },
  });

  const beginClaimEdit = (claim: any, surface: 'claim-ledger' | 'claim-burn' = 'claim-ledger') => {
    setEditSurface(surface);
    setHistoryEditIdx(null);
    setHistoryDraft(null);
    setAsIfEditId(null);
    setAsIfDraft(null);
    setEditingClaimId(claim.claimId);
    setClaimDraft({
      claimNo: claim.claimNo ?? '',
      eventName: claim.eventName ?? '',
      occurrenceDate: String(claim.occurrenceDatetime || '').slice(0, 10),
      regionPerilKey: claim.regionPerilKey || defaultRp,
      currency: claim.currency || programme.currency || 'USD',
      status: claimStatus(claim.latestStatus),
      groundUpLoss: String(claim.latestGroundUpLoss ?? ''),
      note: latestClaimNote(claim),
    });
    setClaimNotice(null);
  };

  const saveClaimEdit = (claimId: string) => {
    if (!claimDraft) return;
    const loss = Number(claimDraft.groundUpLoss);
    if (!claimDraft.claimNo.trim() || !claimDraft.eventName.trim() || !Number.isFinite(loss) || loss < 0) return;
    const year = claimYear(claimDraft.occurrenceDate);
    saveClaimMut.mutate({
      claimId,
      body: {
        claimNo: claimDraft.claimNo.trim(),
        eventName: claimDraft.eventName.trim(),
        occurrenceDatetime: occurrenceStamp(claimDraft.occurrenceDate, year),
        regionPerilKey: claimDraft.regionPerilKey || defaultRp,
        currency: (claimDraft.currency.trim() || 'USD').slice(0, 8),
        groundUpLoss: loss,
        status: claimStatus(claimDraft.status),
        note: claimDraft.note.trim(),
      },
    });
  };

  const beginHistoryEdit = (idx: number, row: ExtractedClaimRow, surface: 'history-table' | 'history-burn' = 'history-table') => {
    setEditSurface(surface);
    setEditingClaimId(null);
    setClaimDraft(null);
    setAsIfEditId(null);
    setAsIfDraft(null);
    const year = row.year ?? claimYear(row.occurrenceDate, 2024);
    setHistoryEditIdx(idx);
    setHistoryDraft({
      occurrenceDate: (row.occurrenceDate || `${year}-09-01`).slice(0, 10),
      description: row.description,
      perilCause: row.perilCause || '',
      regionPerilKey: row.regionPerilKey || defaultRp,
      amountM: String(row.amountM),
      currency: row.currency || programme.currency || 'USD',
      claimNo: row.claimNo || '',
      status: claimStatus(row.status),
      note: '',
    });
    setClaimNotice(null);
  };

  const saveHistoryEdit = (idx: number, row: ExtractedClaimRow) => {
    if (!historyDraft || historyEditIdx !== idx) return;
    const loss = Number(historyDraft.amountM);
    if (!historyDraft.description.trim() || !Number.isFinite(loss) || loss < 0) return;
    const year = claimYear(historyDraft.occurrenceDate, row.year ?? 2024);
    const updated: ExtractedClaimRow = {
      ...row,
      occurrenceDate: historyDraft.occurrenceDate || null,
      year,
      description: historyDraft.description.trim(),
      perilCause: historyDraft.perilCause.trim() || null,
      regionPerilKey: historyDraft.regionPerilKey || row.regionPerilKey || defaultRp,
      amountM: loss,
      currency: (historyDraft.currency.trim() || row.currency || 'USD').slice(0, 8),
      claimNo: historyDraft.claimNo.trim() || row.claimNo,
      status: claimStatus(historyDraft.status),
    };
    saveHistoryMut.mutate({
      idx,
      row: updated,
      claimId: historyClaimIds[idx],
      note: historyDraft.note.trim(),
    });
  };

  const deleteHistoryRow = (idx: number, row: ExtractedClaimRow) => {
    deleteHistoryMut.mutate({
      idx,
      claimId: historyClaimIds[idx],
      label: row.description || row.claimNo || 'claim',
      nextClaims: extractedClaims.filter((_, index) => index !== idx),
      nextOverrides: shiftKeyed(overrideLosses, idx),
    });
  };

  const activeError =
    burnMut.error ??
    addClaimMut.error ??
    saveClaimMut.error ??
    deleteClaimMut.error ??
    saveHistoryMut.error ??
    deleteHistoryMut.error ??
    evalClaimsMut.error ??
    claimsQ.error ??
    remapPcsMut.error ??
    importExtractedMut.error;

  const getActivePcsMatch = (idx: number, row: ExtractedClaimRow): PcsEventMatch | null => {
    if (idx in pcsOverrides) return pcsOverrides[idx];
    return row.pcsMatch ?? null;
  };

  const handleManualPcsSelect = (idx: number, serial: string) => {
    if (!serial) {
      setPcsOverrides((prev) => ({ ...prev, [idx]: null }));
      return;
    }
    const found = pcsCatalog.find((e) => e.pcsSerial === serial);
    if (!found) return;
    setPcsOverrides((prev) => ({
      ...prev,
      [idx]: {
        pcsSerial: found.pcsSerial,
        eventName: found.eventName,
        eventDate: found.startDate,
        year: found.year,
        peril: found.peril,
        states: found.states,
        regionPerilKey: found.regionPerilKey ?? null,
        industryLossM: found.industryLossM ?? null,
        confidence: 1.0,
        matchMethod: 'MANUAL',
        rationale: 'Manually selected from PCS catalog',
        confirmed: true,
      },
    }));
  };

  const handleConfirmPcs = (idx: number, row: ExtractedClaimRow) => {
    const current = getActivePcsMatch(idx, row);
    if (!current) return;
    setPcsOverrides((prev) => ({
      ...prev,
      [idx]: { ...current, confirmed: !current.confirmed },
    }));
  };

  const handleOverrideLossChange = (idx: number, raw: string) => {
    const nextOverrides = { ...overrideLosses, [idx]: raw };
    if (raw === '') delete nextOverrides[idx];
    setOverrideLosses(nextOverrides);
    if (useExtractedHistory && extractedClaims.length > 0) {
      const trimmed = raw.trim();
      if (trimmed === '' || (Number.isFinite(Number(trimmed)) && Number(trimmed) >= 0)) {
        burnMut.mutate({ overrideLosses: nextOverrides });
      }
    }
  };

  const persistYearWindow = (start: number, end: number) => {
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1900 || end > 2100 || start > end) return;
    yearsCustomisedRef.current = true;
    windowReadyRef.current = true;
    appliedWindowRef.current = { startYear: start, endYear: end };
    const savedFor = programme.programmeId;
    void putJson('/api/burn-cost/year-window', {
      programmeId: savedFor,
      startYear: start,
      endYear: end,
      annualSeverityTrend: trend,
      credibilityWeightBurn: credWeight,
    })
      .then(() => {
        if (programmeIdRef.current === savedFor) setSaveStatus('Saved');
      })
      .catch(() => {
        if (programmeIdRef.current === savedFor) setSaveStatus('Could not save');
      });
  };

  const commitYearWindow = (start: number, end: number) => {
    setStartYear(start);
    setEndYear(end);
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1900 || end > 2100 || start > end) return;
    persistYearWindow(start, end);
    burnMut.mutate({ startYear: start, endYear: end });
  };

  const handleStartYearChange = (val: number) => {
    commitYearWindow(val, endYear);
  };

  const handleEndYearChange = (val: number) => {
    commitYearWindow(startYear, val);
  };

  const handlePushExtracted = () => {
    const customHistory = toCustomHistory(extractedClaims, overrideLosses);
    const years = customHistory.map((r) => r.year);
    const window = windowForYears(years);
    setUseExtractedHistory(true);
    setEditorActive(false);
    burnMut.mutate({
      customRows: extractedClaims,
      useExtracted: true,
      startYear: window.startYear,
      endYear: window.endYear,
      overrideLosses,
      events: null,
    });
  };

  const handleExposureFieldChange = (
    idx: number,
    field: 'year' | 'policyCount' | 'premiumM' | 'tivM' | 'customFactor',
    raw: string,
  ) => {
    const trimmed = raw.trim();
    const num = trimmed === '' ? null : Number(trimmed);
    if (num !== null && !Number.isFinite(num)) return;
    if (field === 'year' && (num === null || num < 1900 || num > 2100)) return;
    if (field !== 'year' && num !== null && num < 0) return;
    const nextRows = exposureRows.map((row, i) => {
      if (i !== idx) return row;
      if (field === 'year') {
        return { ...row, year: num != null ? Math.trunc(num) : row.year };
      }
      return { ...row, [field]: num };
    });
    setExposureRows(nextRows);
    void persistExposure(nextRows, exposureBasis, trendRefYear, 'replace');
    if (exposureBasis !== 'NONE') {
      noteSave();
      burnMut.mutate({ exposureRows: nextRows });
    }
  };

  const handleAddExposureYear = () => {
    const nextYear =
      exposureRows.length > 0
        ? Math.max(...exposureRows.map((r) => r.year)) + 1
        : endYear;
    const nextRows: YearlyExposureFactor[] = [
      ...exposureRows,
      {
        year: Math.min(2100, nextYear),
        policyCount: null,
        premiumM: null,
        tivM: null,
        customFactor: null,
        currency: programme.currency || 'USD',
        sourceFilename: 'Manual',
      },
    ];
    setExposureRows(nextRows);
    void persistExposure(nextRows, exposureBasis, trendRefYear, 'replace');
  };

  const handleRemoveExposureYear = (idx: number) => {
    const nextRows = exposureRows.filter((_, i) => i !== idx);
    setExposureRows(nextRows);
    void persistExposure(nextRows, exposureBasis, trendRefYear, 'replace');
    if (exposureBasis !== 'NONE') {
      noteSave();
      burnMut.mutate({ exposureRows: nextRows });
    }
  };

  const handleBasisChange = (nextBasis: ExposureTrendBasis) => {
    setExposureBasis(nextBasis);
    void persistExposure(exposureRows, nextBasis, trendRefYear, 'replace');
    noteSave();
    burnMut.mutate({ exposureBasis: nextBasis });
  };

  const handleRefYearChange = (nextRefYear: number | null) => {
    setTrendRefYear(nextRefYear);
    void persistExposure(exposureRows, exposureBasis, nextRefYear, 'replace');
    if (exposureBasis !== 'NONE') {
      noteSave();
      burnMut.mutate({ trendRefYear: nextRefYear });
    }
  };

  const overriddenCount = Object.keys(overrideLosses).filter(
    (k) => parseOverrideInput(overrideLosses[Number(k)]) !== undefined,
  ).length;

  const paretoEvents = useMemo(() => {
    const rows = Array.isArray(bc?.eventRows) ? (bc.eventRows as BurnEventResult[]) : [];
    if (rows.length > 0) {
      return rows
        .map((e) => ({
          year: e.year,
          eventName: e.eventName,
          peril: (e.peril || 'ALL').toUpperCase(),
          regionPeril: e.region && e.peril ? `${e.region}-${e.peril}` : e.peril || 'ALL',
          lossM: Number(e.trendedGroundUp ?? e.rawGroundUp ?? 0),
          included: Boolean(e.structureIncluded),
        }))
        .filter((ev) => Number.isFinite(ev.lossM) && ev.lossM > 0);
    }
    if ((pullResult?.claims?.length ?? 0) > 0) {
      return (pullResult?.claims ?? [])
        .map((c) => {
          const rp = c.regionPerilKey || 'US-FL-WS';
          const peril = rp.split('-').pop() || 'WS';
          return {
            year: c.year ?? 2024,
            eventName: c.description || c.claimNo || 'Claim',
            peril: peril.toUpperCase(),
            regionPeril: rp,
            lossM: Number(c.amountM ?? 0),
          };
        })
        .filter((ev) => Number.isFinite(ev.lossM) && ev.lossM > 0);
    }
    if (manualEvents.length > 0) {
      return manualEvents
        .map((m) => ({
          year: m.year,
          eventName: m.eventName,
          peril: (m.peril || 'WS').toUpperCase(),
          regionPeril: m.region && m.peril ? `${m.region}-${m.peril}` : m.peril || 'WS',
          lossM: Number(m.groundUp || 0),
        }))
        .filter((ev) => Number.isFinite(ev.lossM) && ev.lossM > 0);
    }
    return (claimsQ.data ?? [])
      .map((c) => {
        const rp = c.regionPerilKey || 'US-FL-WS';
        const peril = rp.split('-').pop() || 'WS';
        return {
          year: Number(String(c.eventName).match(/\b(19|20)\d{2}\b/)?.[0] ?? 2024),
          eventName: c.eventName,
          peril: peril.toUpperCase(),
          regionPeril: rp,
          lossM: Number(c.latestGroundUpLoss ?? 0),
        };
      })
      .filter((ev) => Number.isFinite(ev.lossM) && ev.lossM > 0);
  }, [bc, pullResult, manualEvents, claimsQ.data]);

  const commitClaimCell = (
    claim: any,
    patch: {
      claimNo?: string;
      eventName?: string;
      occurrenceDate?: string;
      regionPerilKey?: string;
      currency?: string;
      status?: string;
      groundUpLoss?: string;
      note?: string;
    },
  ) => {
    const occurrence = patch.occurrenceDate ?? String(claim.occurrenceDatetime || '').slice(0, 10);
    const year = claimYear(occurrence);
    const loss = patch.groundUpLoss != null ? Number(patch.groundUpLoss) : Number(claim.latestGroundUpLoss);
    const claimNo = (patch.claimNo ?? claim.claimNo ?? '').trim();
    const eventName = (patch.eventName ?? claim.eventName ?? '').trim();
    if (!claimNo || !eventName || !Number.isFinite(loss) || loss < 0) return;
    noteSave();
    saveClaimMut.mutate({
      claimId: claim.claimId,
      body: {
        claimNo,
        eventName,
        occurrenceDatetime: occurrenceStamp(occurrence, year),
        regionPerilKey: patch.regionPerilKey ?? claim.regionPerilKey ?? defaultRp,
        currency: String(patch.currency ?? claim.currency ?? programme.currency ?? 'USD').trim().slice(0, 8) || 'USD',
        groundUpLoss: loss,
        status: claimStatus(patch.status ?? claim.latestStatus),
        note: patch.note != null ? patch.note.trim() : latestClaimNote(claim),
      },
    });
  };

  const commitHistoryCell = (
    idx: number,
    row: ExtractedClaimRow,
    patch: Partial<ExtractedClaimRow> & { note?: string },
  ) => {
    const occurrenceDate = patch.occurrenceDate ?? row.occurrenceDate ?? null;
    const year = patch.year ?? row.year ?? claimYear(occurrenceDate, 2024);
    const description = (patch.description ?? row.description).trim();
    const amountM = patch.amountM ?? row.amountM;
    if (!description || !Number.isFinite(amountM) || amountM < 0) return;
    const updated: ExtractedClaimRow = {
      ...row,
      ...patch,
      occurrenceDate,
      year,
      description,
      amountM,
      perilCause: patch.perilCause !== undefined ? patch.perilCause : row.perilCause,
      regionPerilKey: patch.regionPerilKey || row.regionPerilKey || defaultRp,
      currency: (patch.currency || row.currency || programme.currency || 'USD').slice(0, 8),
      claimNo: patch.claimNo !== undefined ? patch.claimNo : row.claimNo,
      status: claimStatus(patch.status ?? row.status),
    };
    noteSave();
    saveHistoryMut.mutate({
      idx,
      row: updated,
      claimId: historyClaimIds[idx],
      note: patch.note ?? `Edited ${description}`,
    });
  };

  const commitBurnField = (
    row: BurnEventResult,
    field: 'year' | 'event' | 'pcs' | 'region' | 'peril' | 'raw' | 'industry',
    raw: string,
  ) => {
    const backing = backingForEvent(row);
    if (!backing) return;
    if (backing.kind === 'asif') {
      const key = {
        year: 'year',
        event: 'eventName',
        pcs: 'pcsId',
        region: 'region',
        peril: 'peril',
        raw: 'groundUp',
        industry: 'industryLoss',
      } as const;
      commitManualField(backing.event.localId, key[field], raw);
      return;
    }
    if (backing.kind === 'claim') {
      const claim = backing.claim;
      const rp = splitRegionPeril(String(claim.regionPerilKey || defaultRp));
      if (field === 'year') {
        const year = Number(raw);
        if (!Number.isFinite(year)) return;
        const date = String(claim.occurrenceDatetime || '').slice(0, 10);
        const monthDay = /^\d{4}-\d{2}-\d{2}$/.test(date) ? date.slice(5) : '01-01';
        commitClaimCell(claim, { occurrenceDate: `${Math.trunc(year)}-${monthDay}` });
      } else if (field === 'event') {
        commitClaimCell(claim, { eventName: raw });
      } else if (field === 'region') {
        commitClaimCell(claim, { regionPerilKey: `${raw}-${rp.peril}` });
      } else if (field === 'peril') {
        commitClaimCell(claim, { regionPerilKey: `${rp.region}-${raw}` });
      } else if (field === 'raw') {
        commitClaimCell(claim, { groundUpLoss: raw });
      }
      return;
    }
    const history = backing.row;
    const rp = splitRegionPeril(String(history.regionPerilKey || defaultRp));
    if (field === 'year') {
      const year = Number(raw);
      if (!Number.isFinite(year)) return;
      const date = String(history.occurrenceDate || '').slice(0, 10);
      const monthDay = /^\d{4}-\d{2}-\d{2}$/.test(date) ? date.slice(5) : '01-01';
      commitHistoryCell(backing.idx, history, {
        year: Math.trunc(year),
        occurrenceDate: `${Math.trunc(year)}-${monthDay}`,
      });
    } else if (field === 'event') {
      commitHistoryCell(backing.idx, history, { description: raw });
    } else if (field === 'region') {
      commitHistoryCell(backing.idx, history, { regionPerilKey: `${raw}-${rp.peril}` });
    } else if (field === 'peril') {
      commitHistoryCell(backing.idx, history, { perilCause: raw });
    } else if (field === 'raw') {
      const loss = Number(raw);
      if (!Number.isFinite(loss)) return;
      commitHistoryCell(backing.idx, history, { amountM: loss });
    }
  };

  return (
    <div data-testid={`burn-claims-${programme.programmeId}`}>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 12 }}>
        <button
          type="button"
          className={`tab ${burnSubTab === 'burn' ? 'active' : ''}`}
          onClick={() => setBurnSubTab('burn')}
        >
          Historical Burn &amp; Trending
        </button>
        <button
          type="button"
          className={`tab ${burnSubTab === 'pareto' ? 'active' : ''}`}
          onClick={() => setBurnSubTab('pareto')}
        >
          Pareto / GPD Curve Fitting ({paretoEvents.length})
        </button>
        <button
          type="button"
          className={`tab ${burnSubTab === 'claims' ? 'active' : ''}`}
          onClick={() => setBurnSubTab('claims')}
        >
          Live Claims Ledger ({claimsQ.data?.length ?? 0})
        </button>
      </div>

      {activeError && (
        <div className="error-banner">{String((activeError as Error).message)}</div>
      )}
      {scanError && (
        <div className="error-banner" data-testid="claims-scan-error" role="alert">
          {scanError}
        </div>
      )}
      {importNotice && <div className="success-banner">{importNotice}</div>}
      {claimNotice && (
        <div className="success-banner" data-testid="claim-action-notice">
          {claimNotice}
        </div>
      )}
      {saveStatus && (
        <div className="deal-sub" data-testid="burn-save-status" style={{ marginBottom: 8 }}>
          {saveStatus}
        </div>
      )}
      {scanNotice && (
        <div className="success-banner" data-testid="claims-scan-notice">
          {scanNotice}
        </div>
      )}

      {burnSubTab === 'burn' && (
        <>
      {/* 1. Submission Claims & Client Loss Upload + PCS Mapping & Override Loss */}
      <div className="panel" style={{ marginBottom: 14 }}>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 8,
            flexWrap: 'wrap',
            marginBottom: 10,
          }}
        >
          <div>
            <div style={{ fontWeight: 600, fontSize: 12.5, color: 'var(--text-strong)' }}>
              Client Loss History &amp; Submission Claims Extraction
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
              Pull claims &amp; yearly exposure tables from ingested submissions for {programme.cedentName}, or upload a client loss run (Excel / PDF / CSV).
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <button
              type="button"
              className="btn btn-ghost"
              data-testid="pull-claims"
              aria-busy={scanning !== null}
              onClick={onPullClaims}
              disabled={scanning !== null}
            >
              {scanning
                ? scanning.label ||
                  `Scanning Submissions…${scanning.total > 0 ? ` ${scanning.completed}/${scanning.total}` : ''}`
                : 'Pull Claims from Submissions'}
            </button>
            <input
              ref={fileInputRef}
              data-testid="upload-loss-run-input"
              type="file"
              accept=".xlsx,.xlsm,.pdf,.csv,.txt,.png,.jpg,.jpeg,.webp,.gif,.tif,.tiff,.bmp"
              style={{ display: 'none' }}
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) onUploadLossRun(f);
              }}
            />
            <button
              type="button"
              className="btn"
              data-testid="upload-loss-run"
              onClick={() => fileInputRef.current?.click()}
              disabled={scanning !== null}
            >
              {scanning?.label ? scanning.label : 'Upload Loss Run (Excel / PDF)'}
            </button>
          </div>
        </div>

        {scanning && scanning.documents.length > 0 && (
          <div
            data-testid="claims-scan-files"
            style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}
          >
            {scanning.documents.map((doc, idx) => {
              const badge = scanFileLabel(doc);
              return (
                <span
                  key={`${doc.draftId ?? doc.filename}-${idx}`}
                  className={badge.className}
                  title={badge.title}
                  data-testid="claims-scan-file"
                >
                  {doc.filename}: {badge.text}
                </span>
              );
            })}
          </div>
        )}

        {pullResult && !scanning && (
          <div>
            {pullResult.errors.length > 0 && (
              <div className="error-banner" role="alert">
                <strong>Document parse error:</strong> {pullResult.errors.join(' · ')}
              </div>
            )}

            {pullResult.documentsScanned === 0 ? (
              <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                No submission documents (Excel, PDF, CSV, or text) are currently ingested for {programme.cedentName}.
                Upload a loss run above or drop a document in Submissions Intake.
              </div>
            ) : (
              <div
                data-testid="claims-scan-files"
                style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}
              >
                {pullResult.documents.map((doc, idx) => {
                  const badge = scanFileLabel(doc);
                  return (
                    <span
                      key={`${doc.draftId ?? doc.filename}-${idx}`}
                      className={badge.className}
                      title={badge.title}
                      data-testid="claims-scan-file"
                    >
                      {doc.filename}: {badge.text}
                    </span>
                  );
                })}
              </div>
            )}

            {extractedClaims.length > 0 && (
              <>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
                  <button
                    type="button"
                    className="btn"
                    onClick={handlePushExtracted}
                    disabled={burnMut.isPending}
                  >
                    Trend &amp; Push Through Deal Layers ({extractedClaims.length} rows)
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => remapPcsMut.mutate(extractedClaims)}
                    disabled={remapPcsMut.isPending}
                  >
                    {remapPcsMut.isPending ? 'Mapping PCS…' : 'Re-map PCS Events'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => importExtractedMut.mutate(extractedClaims)}
                    disabled={importExtractedMut.isPending}
                  >
                    {importExtractedMut.isPending ? 'Importing…' : 'Import to Claims Ledger'}
                  </button>
                  {overriddenCount > 0 && (
                    <span className="badge status-submission">
                      {overriddenCount} override{overriddenCount === 1 ? '' : 's'} active
                    </span>
                  )}
                </div>
                <div className="table-wrap">
                  <table className="compact-table claim-actions-table">
                    <thead>
                      <tr>
                        <SortableTh column="date" sort={extractSort} onSort={onExtractSort}>Date / Year</SortableTh>
                        <SortableTh column="description" sort={extractSort} onSort={onExtractSort}>Description</SortableTh>
                        <SortableTh column="pcs" sort={extractSort} onSort={onExtractSort}>PCS Event Match</SortableTh>
                        <SortableTh column="peril" sort={extractSort} onSort={onExtractSort}>Peril / Cause</SortableTh>
                        <SortableTh column="reported" sort={extractSort} onSort={onExtractSort} className="num">Reported Loss ({unitM})</SortableTh>
                        <SortableTh column="override" sort={extractSort} onSort={onExtractSort} className="num">Override Loss ({unitM})</SortableTh>
                        <SortableTh column="source" sort={extractSort} onSort={onExtractSort}>Source</SortableTh>
                        <SortableTh column="actions" sort={extractSort} onSort={onExtractSort} sortable={false} resizable={false} className="col-actions">Actions</SortableTh>
                      </tr>
                    </thead>
                    <tbody>
                      {sortBy(extractedClaims.map((row, idx) => ({ row, idx })), extractSort, ({ row, idx }, column) => {
                        const pcs = getActivePcsMatch(idx, row);
                        switch (column) {
                          case 'date':
                            return row.occurrenceDate || row.year || null;
                          case 'description':
                            return row.description;
                          case 'pcs':
                            return pcs ? pcs.pcsSerial : 'Unmapped';
                          case 'peril':
                            return row.perilCause || row.regionPerilKey || null;
                          case 'reported':
                            return row.amountM;
                          case 'override':
                            return parseOverrideInput(overrideLosses[idx] ?? '');
                          case 'source':
                            return row.sourceFilename;
                          default:
                            return null;
                        }
                      }).map(({ row, idx }) => {
                        const pcs = getActivePcsMatch(idx, row);
                        const rawOverride = overrideLosses[idx] ?? '';
                        const parsedOverride = parseOverrideInput(rawOverride);
                        const hasOverride = parsedOverride !== undefined;
                        const draft = historyEditIdx === idx && editSurface === 'history-table' ? historyDraft : null;
                        const regionChoices = [draft?.regionPerilKey, row.regionPerilKey, defaultRp, ...(programme.regionPerils ?? [])]
                          .filter((value, index, all): value is string => Boolean(value) && all.indexOf(value) === index);
                        return (
                          <tr key={`${row.sourceFilename}-${idx}`}>
                            <td className="mono">
                              {draft ? (
                                <input
                                  type="date"
                                  aria-label={`Loss history date for ${row.description}`}
                                  value={draft.occurrenceDate}
                                  onChange={(e) => setHistoryDraft({ ...draft, occurrenceDate: e.target.value })}
                                />
                              ) : (
                                <EditableCell
                                  value={(row.occurrenceDate || '').slice(0, 10)}
                                  display={row.occurrenceDate || row.year || '—'}
                                  ariaLabel={`Loss history date for ${row.description}`}
                                  kind="date"
                                  onCommit={(next) => commitHistoryCell(idx, row, { occurrenceDate: next || null, year: claimYear(next, row.year ?? 2024) })}
                                />
                              )}
                            </td>
                            <td>
                              {draft ? (
                                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                                  <input
                                    aria-label={`Loss history description for ${row.description}`}
                                    value={draft.description}
                                    onChange={(e) => setHistoryDraft({ ...draft, description: e.target.value })}
                                  />
                                  <input
                                    aria-label={`Loss history claim number for ${row.description}`}
                                    placeholder="Claim number"
                                    value={draft.claimNo}
                                    onChange={(e) => setHistoryDraft({ ...draft, claimNo: e.target.value })}
                                  />
                                  <select
                                    aria-label={`Loss history status for ${row.description}`}
                                    value={draft.status}
                                    onChange={(e) => setHistoryDraft({ ...draft, status: e.target.value })}
                                  >
                                    {CLAIM_STATUSES.map((status) => (
                                      <option key={status} value={status}>
                                        {status}
                                      </option>
                                    ))}
                                  </select>
                                  <input
                                    aria-label={`Loss history currency for ${row.description}`}
                                    value={draft.currency}
                                    onChange={(e) => setHistoryDraft({ ...draft, currency: e.target.value })}
                                    style={{ width: 72 }}
                                  />
                                  <input
                                    aria-label={`Loss history note for ${row.description}`}
                                    placeholder="Note"
                                    value={draft.note}
                                    onChange={(e) => setHistoryDraft({ ...draft, note: e.target.value })}
                                  />
                                </div>
                              ) : (
                                <EditableCell
                                  value={row.description}
                                  display={row.description}
                                  ariaLabel={`Loss history description for ${row.description}`}
                                  onCommit={(next) => commitHistoryCell(idx, row, { description: next })}
                                />
                              )}
                            </td>
                            <td style={{ minWidth: 220 }}>
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                                {pcs ? (
                                  <div
                                    style={{ display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }}
                                    title={pcs.rationale}
                                  >
                                    <span className={`badge ${pcs.confirmed ? 'status-bound' : 'status-submission'}`}>
                                      {pcs.pcsSerial}
                                    </span>
                                    <span style={{ fontSize: 11.5, fontWeight: 500 }}>
                                      {pcs.eventName}
                                      {pcs.industryLossM != null ? ` (${formatIndustryLoss(pcs.industryLossM)})` : ''}
                                    </span>
                                    <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                                      {Math.round(pcs.confidence * 100)}% · {pcs.matchMethod === 'DETERMINISTIC' ? 'AUTO' : pcs.matchMethod}
                                    </span>
                                    <button
                                      type="button"
                                      className="btn btn-ghost"
                                      style={{ padding: '1px 6px', fontSize: 10.5 }}
                                      onClick={() => handleConfirmPcs(idx, row)}
                                    >
                                      {pcs.confirmed ? 'Confirmed' : 'Confirm'}
                                    </button>
                                  </div>
                                ) : (
                                  <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Unmapped</span>
                                )}
                                <select
                                  aria-label={`PCS event for ${row.description}`}
                                  value={pcs?.pcsSerial ?? ''}
                                  onChange={(e) => handleManualPcsSelect(idx, e.target.value)}
                                  style={{ fontSize: 11, maxWidth: 230 }}
                                >
                                  <option value="">— Unmapped / Select PCS —</option>
                                  {pcs && !pcsCatalog.some((e) => e.pcsSerial === pcs.pcsSerial) && (
                                    <option value={pcs.pcsSerial}>
                                      {pcs.pcsSerial} · {pcs.eventName} ({pcs.year})
                                    </option>
                                  )}
                                  {pcsCatalog.map((ev) => (
                                    <option key={ev.pcsSerial} value={ev.pcsSerial}>
                                      {ev.pcsSerial} · {ev.eventName} ({ev.year})
                                    </option>
                                  ))}
                                </select>
                              </div>
                            </td>
                            <td>
                              {draft ? (
                                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                                  <input
                                    aria-label={`Loss history peril for ${row.description}`}
                                    value={draft.perilCause}
                                    onChange={(e) => setHistoryDraft({ ...draft, perilCause: e.target.value })}
                                  />
                                  <select
                                    aria-label={`Loss history region for ${row.description}`}
                                    value={draft.regionPerilKey}
                                    onChange={(e) => setHistoryDraft({ ...draft, regionPerilKey: e.target.value })}
                                  >
                                    {regionChoices.map((rp) => (
                                      <option key={rp} value={rp}>
                                        {rp}
                                      </option>
                                    ))}
                                  </select>
                                </div>
                              ) : (
                                <EditableCell
                                  value={row.perilCause || ''}
                                  display={row.perilCause || row.regionPerilKey || '—'}
                                  ariaLabel={`Loss history peril for ${row.description}`}
                                  onCommit={(next) => commitHistoryCell(idx, row, { perilCause: next || null })}
                                />
                              )}
                            </td>
                            <td
                              className="num"
                              style={{
                                fontWeight: hasOverride ? 400 : 600,
                                textDecoration: hasOverride ? 'line-through' : 'none',
                                color: hasOverride ? 'var(--text-muted)' : undefined,
                              }}
                            >
                              {draft ? (
                                <input
                                  type="number"
                                  step="0.01"
                                  min="0"
                                  aria-label={`Loss history reported loss for ${row.description}`}
                                  value={draft.amountM}
                                  onChange={(e) => setHistoryDraft({ ...draft, amountM: e.target.value })}
                                  style={{ width: 88, textAlign: 'right' }}
                                />
                              ) : (
                                <EditableCell
                                  value={String(row.amountM)}
                                  display={fmtMoneyM(row.amountM, 2)}
                                  ariaLabel={`Loss history reported loss for ${row.description}`}
                                  kind="number"
                                  step="0.01"
                                  min="0"
                                  inputStyle={{ width: 88, textAlign: 'right' }}
                                  onCommit={(next) => commitHistoryCell(idx, row, { amountM: Number(next) })}
                                />
                              )}
                            </td>
                            <td className="num">
                              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                                <input
                                  type="number"
                                  step="0.01"
                                  min="0"
                                  aria-label={`Override loss for ${row.description}`}
                                  placeholder="—"
                                  value={rawOverride}
                                  onChange={(e) => handleOverrideLossChange(idx, e.target.value)}
                                  style={{
                                    width: 78,
                                    textAlign: 'right',
                                    fontWeight: hasOverride ? 600 : 400,
                                    borderColor: hasOverride ? 'var(--accent)' : undefined,
                                  }}
                                />
                                {hasOverride && (
                                  <button
                                    type="button"
                                    className="btn btn-ghost"
                                    aria-label={`Clear override for ${row.description}`}
                                    title="Clear override and restore reported loss"
                                    style={{ padding: '1px 5px', fontSize: 11 }}
                                    onClick={() => handleOverrideLossChange(idx, '')}
                                  >
                                    ×
                                  </button>
                                )}
                              </div>
                            </td>
                            <td style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                              <SourceCite
                                documentName={row.sourceDocument || row.sourceFilename}
                                page={row.sourcePage}
                                snippet={row.sourceSnippet}
                              />
                            </td>
                            <td className="col-actions">
                              <div className="row-actions">
                              {draft ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn"
                                    aria-label={`Save loss history ${row.description}`}
                                    disabled={saveHistoryMut.isPending || !draft.description.trim()}
                                    onClick={() => saveHistoryEdit(idx, row)}
                                  >
                                    Save
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-ghost"
                                    aria-label={`Cancel loss history ${row.description}`}
                                    onClick={() => {
                                      setHistoryEditIdx(null);
                                      setHistoryDraft(null);
                                      setEditSurface(null);
                                    }}
                                  >
                                    Cancel
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  className="btn btn-ghost"
                                  aria-label={`Edit loss history ${row.description}`}
                                  onClick={() => beginHistoryEdit(idx, row)}
                                >
                                  Edit
                                </button>
                              )}
                              <button
                                type="button"
                                className="btn btn-danger"
                                aria-label={`Delete loss history ${row.description}`}
                                disabled={deleteHistoryMut.isPending}
                                onClick={() => deleteHistoryRow(idx, row)}
                              >
                                Delete
                              </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        )}
      </div>

      {/* 2. Yearly Exposure & Trending Factors (Extracted + Editable) */}
      <div className="panel" style={{ marginBottom: 14 }}>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 8,
            flexWrap: 'wrap',
            marginBottom: 10,
          }}
        >
          <div>
            <div style={{ fontWeight: 600, fontSize: 12.5, color: 'var(--text-strong)' }}>
              Yearly Exposure &amp; Trending Factors
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
              Auto-extracted from submission documents when present. Double-click a cell to edit. Enter or clicking away saves.
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Trend Basis
              <select
                aria-label="Exposure Trend Basis"
                value={exposureBasis}
                onChange={(e) => handleBasisChange(e.target.value as ExposureTrendBasis)}
                style={{ marginLeft: 4 }}
              >
                <option value="NONE">None (Flat Trend)</option>
                <option value="TIV">TIV</option>
                <option value="PREMIUM">Premium</option>
                <option value="POLICY_COUNT">Policy Count</option>
                <option value="COMBINED">Combined (Geo Mean)</option>
                <option value="CUSTOM">Custom Factor</option>
              </select>
            </label>
            {exposureRows.length > 0 && (
              <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Target Year
                <select
                  aria-label="Trend Reference Year"
                  value={effectiveRefYear ?? ''}
                  onChange={(e) => handleRefYearChange(e.target.value ? Number(e.target.value) : null)}
                  style={{ marginLeft: 4 }}
                >
                  {[...exposureRows]
                    .sort((a, b) => b.year - a.year)
                    .map((r) => (
                      <option key={r.year} value={r.year}>
                        {r.year}
                      </option>
                    ))}
                </select>
              </label>
            )}
            <button type="button" className="btn btn-ghost" onClick={handleAddExposureYear}>
              + Add Year
            </button>
          </div>
        </div>

        {exposureRows.length === 0 ? (
          <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
            No yearly exposure table loaded yet. Pull/upload a submission with historical Policy Count, Premium, or TIV, or click &ldquo;+ Add Year&rdquo; to enter factors manually.
          </div>
        ) : (
          <div className="table-wrap">
            <table className="compact-table" data-testid="exposure-factors-table">
              <thead>
                <tr>
                  <SortableTh column="year" sort={exposureSort} onSort={onExposureSort}>Year</SortableTh>
                  <SortableTh column="policies" sort={exposureSort} onSort={onExposureSort} className="num">Policy Count</SortableTh>
                  <SortableTh column="premium" sort={exposureSort} onSort={onExposureSort} className="num">Premium ({unitM})</SortableTh>
                  <SortableTh column="tiv" sort={exposureSort} onSort={onExposureSort} className="num">TIV ({unitM})</SortableTh>
                  <SortableTh column="custom" sort={exposureSort} onSort={onExposureSort} className="num">Custom Factor</SortableTh>
                  <SortableTh column="derived" sort={exposureSort} onSort={onExposureSort} className="num">Derived Factor</SortableTh>
                  <SortableTh column="source" sort={exposureSort} onSort={onExposureSort}>Source</SortableTh>
                  <SortableTh column="remove" sort={exposureSort} onSort={onExposureSort}>{''}</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(exposureRows.map((row, idx) => ({ row, idx })), exposureSort, ({ row }, column) => {
                  const factor = derivedFactors[row.year];
                  switch (column) {
                    case 'year':
                      return row.year;
                    case 'policies':
                      return row.policyCount;
                    case 'premium':
                      return row.premiumM;
                    case 'tiv':
                      return row.tivM;
                    case 'custom':
                      return row.customFactor;
                    case 'derived':
                      return factor ?? 1;
                    case 'source':
                      return row.sourceDocument || row.sourceFilename || row.sourcePage || null;
                    case 'remove':
                      return null;
                    default:
                      return null;
                  }
                }).map(({ row, idx }) => {
                  const factor = derivedFactors[row.year];
                  return (
                    <tr key={`${row.year}-${idx}`}>
                      <td>
                        <EditableCell
                          value={String(row.year)}
                          display={row.year}
                          ariaLabel={`Exposure year row ${idx + 1}`}
                          kind="number"
                          min="1900"
                          inputStyle={{ width: 68 }}
                          onCommit={(next) => handleExposureFieldChange(idx, 'year', next)}
                        />
                      </td>
                      <td className="num">
                        <EditableCell
                          value={row.policyCount == null ? '' : String(row.policyCount)}
                          display={row.policyCount ?? '—'}
                          ariaLabel={`Policy count for ${row.year}`}
                          kind="number"
                          step="1"
                          min="0"
                          inputStyle={{ width: 92, textAlign: 'right' }}
                          onCommit={(next) => handleExposureFieldChange(idx, 'policyCount', next)}
                        />
                      </td>
                      <td className="num">
                        <EditableCell
                          value={row.premiumM == null ? '' : String(row.premiumM)}
                          display={row.premiumM ?? '—'}
                          ariaLabel={`Premium for ${row.year}`}
                          kind="number"
                          step="0.1"
                          min="0"
                          inputStyle={{ width: 88, textAlign: 'right' }}
                          onCommit={(next) => handleExposureFieldChange(idx, 'premiumM', next)}
                        />
                      </td>
                      <td className="num">
                        <EditableCell
                          value={row.tivM == null ? '' : String(row.tivM)}
                          display={row.tivM ?? '—'}
                          ariaLabel={`TIV for ${row.year}`}
                          kind="number"
                          step="1"
                          min="0"
                          inputStyle={{ width: 96, textAlign: 'right' }}
                          onCommit={(next) => handleExposureFieldChange(idx, 'tivM', next)}
                        />
                      </td>
                      <td className="num">
                        <EditableCell
                          value={row.customFactor == null ? '' : String(row.customFactor)}
                          display={row.customFactor ?? '—'}
                          ariaLabel={`Custom factor for ${row.year}`}
                          kind="number"
                          step="0.01"
                          min="0"
                          inputStyle={{ width: 76, textAlign: 'right' }}
                          onCommit={(next) => handleExposureFieldChange(idx, 'customFactor', next)}
                        />
                      </td>
                      <td className="num mono" style={{ fontWeight: 600, color: factor ? 'var(--accent)' : 'var(--text-muted)' }}>
                        {factor != null ? `${factor.toFixed(3)}×` : '1.000×'}
                      </td>
                      <td style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        <SourceCite
                          documentName={row.sourceDocument || row.sourceFilename}
                          page={row.sourcePage}
                          snippet={row.sourceSnippet}
                        />
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <button
                          type="button"
                          className="btn btn-ghost"
                          aria-label={`Remove exposure year ${row.year}`}
                          style={{ padding: '1px 6px', fontSize: 11 }}
                          onClick={() => handleRemoveExposureYear(idx)}
                        >
                          ×
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 3. As-If Burning Cost pushed through this deal's layer structure */}
      <div className="panel" style={{ marginBottom: 14 }}>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 8,
            flexWrap: 'wrap',
            marginBottom: 10,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontWeight: 600, fontSize: 12.5, color: 'var(--text-strong)' }}>
              As-If Burning Cost — {programme.cedentName}
            </span>
            <span className="badge">
              {editorActive
                ? `As-if events (${manualEvents.length})`
                : useExtractedHistory && extractedClaims.length > 0
                  ? `Client Loss Run (${extractedClaims.length} rows · ${startYear}–${endYear})`
                  : (claimsQ.data?.length ?? 0) > 0
                    ? `Programme claims (${claimsQ.data?.length ?? 0})`
                    : 'No loss history'}
            </span>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Start Year
              <input
                type="number"
                aria-label="Start Year"
                min={1900}
                max={2100}
                value={startYear}
                onChange={(e) => handleStartYearChange(Number(e.target.value))}
                onBlur={() => persistYearWindow(startYear, endYear)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') persistYearWindow(startYear, endYear);
                }}
                style={{ width: 68, marginLeft: 4 }}
              />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              End Year
              <input
                type="number"
                aria-label="End Year"
                min={1900}
                max={2100}
                value={endYear}
                onChange={(e) => handleEndYearChange(Number(e.target.value))}
                onBlur={() => persistYearWindow(startYear, endYear)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') persistYearWindow(startYear, endYear);
                }}
                style={{ width: 68, marginLeft: 4 }}
              />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Annual Trend (%)
              <input
                type="number"
                step="0.5"
                value={Number((trend * 100).toFixed(2))}
                onChange={(e) => setTrend(Number(e.target.value) / 100)}
                style={{ width: 65, marginLeft: 4 }}
              />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Burn Credibility (%)
              <input
                type="number"
                step="5"
                value={Number((credWeight * 100).toFixed(1))}
                onChange={(e) => setCredWeight(Number(e.target.value) / 100)}
                style={{ width: 65, marginLeft: 4 }}
              />
            </label>
            <button
              type="button"
              className="btn"
              onClick={() => {
                persistYearWindow(startYear, endYear);
                if (editorActive || manualEvents.length > 0) {
                  burnMut.mutate({ events: eventPayload(manualEvents) });
                  return;
                }
                if (useExtractedHistory && extractedClaims.length > 0) {
                  handlePushExtracted();
                  return;
                }
                burnMut.mutate({ claimHistory: ledgerToHistory(claimsQ.data ?? []), events: null });
              }}
            >
              Run Burn Cost
            </button>
          </div>
        </div>
        <div style={{ marginBottom: 12 }}>
          <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginBottom: 8 }}>
            Enter each event with a name, an optional PCS id, a region, a peril, an optional industry loss, and raw ground-up.
            Double-click a cell to edit it. Enter or clicking away saves. Escape cancels.
            A blank PCS id is estimated only when the industry catalogue has one matching name and year. The catalogue is empty until that download is loaded, so a blank PCS stays unmapped.
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Year
              <input
                type="number"
                aria-label="As-if event year"
                min={1900}
                max={2100}
                value={draftYear}
                onChange={(e) => setDraftYear(e.target.value.trim() === '' ? '' : Number(e.target.value))}
                style={{ width: 72, marginLeft: 4 }}
              />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Event
              <input
                aria-label="As-if event name"
                value={draftName}
                onChange={(e) => setDraftName(e.target.value)}
                placeholder="Hurricane Ian"
                style={{ width: 150, marginLeft: 4 }}
              />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              PCS
              <input
                aria-label="As-if PCS id"
                value={draftPcs}
                onChange={(e) => setDraftPcs(e.target.value)}
                placeholder="Optional"
                style={{ width: 110, marginLeft: 4 }}
              />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Region
              <select
                aria-label="As-if region"
                value={selectedRegion}
                onChange={(e) => {
                  setDraftRegion(e.target.value);
                  const nextPerils = perilsFor(regionPairs, e.target.value);
                  if (!nextPerils.includes(draftPeril)) setDraftPeril(nextPerils[0] ?? '');
                }}
                style={{ marginLeft: 4 }}
              >
                {regionOptions.map((region) => (
                  <option key={region} value={region}>
                    {region}
                  </option>
                ))}
              </select>
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Peril
              <select
                aria-label="As-if peril"
                value={selectedPeril}
                onChange={(e) => setDraftPeril(e.target.value)}
                style={{ marginLeft: 4 }}
              >
                {perilOptions.map((peril) => (
                  <option key={peril} value={peril}>
                    {peril}
                  </option>
                ))}
              </select>
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Industry ($M)
              <input
                type="number"
                aria-label="As-if industry loss"
                min={0}
                value={draftIndustry}
                onChange={(e) => setDraftIndustry(e.target.value)}
                placeholder="Blank"
                style={{ width: 90, marginLeft: 4 }}
              />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Raw GU ({unitM})
              <input
                type="number"
                aria-label="As-if raw ground-up"
                min={0}
                value={draftGroundUp}
                onChange={(e) => setDraftGroundUp(e.target.value)}
                style={{ width: 90, marginLeft: 4 }}
              />
            </label>
            <button type="button" className="btn btn-ghost" onClick={addManualEvent}>
              Add as-if event
            </button>
          </div>
          {formError && (
            <div className="error-banner" style={{ marginTop: 8 }}>
              {formError}
            </div>
          )}
        </div>
        {unifiedBurnEvents.length > 0 ? (
          <>
          <p className="burn-inclusion-legend" data-testid="burn-inclusion-legend">
            Muted rows are left out of the burn. The badge says why: outside {startYear}–{endYear}, a {mark}0 loss, or a Region-Peril the structure does not cover.
          </p>
          <div className="table-wrap table-scroll" style={{ marginTop: 4 }}>
            <table className="compact-table claim-actions-table" data-testid="burn-event-table">
              <thead>
                <tr>
                  <SortableTh column="year" sort={eventSort} onSort={onEventSort}>Year</SortableTh>
                  <SortableTh column="event" sort={eventSort} onSort={onEventSort}>Event</SortableTh>
                  <SortableTh column="pcs" sort={eventSort} onSort={onEventSort}>PCS</SortableTh>
                  <SortableTh column="region" sort={eventSort} onSort={onEventSort}>Region</SortableTh>
                  <SortableTh column="peril" sort={eventSort} onSort={onEventSort}>Peril</SortableTh>
                  <SortableTh column="industry" sort={eventSort} onSort={onEventSort} className="num">Industry ($M)</SortableTh>
                  <SortableTh column="factor" sort={eventSort} onSort={onEventSort} className="num">Exp Factor</SortableTh>
                  <SortableTh column="raw" sort={eventSort} onSort={onEventSort} className="num">Raw GU ({unitM})</SortableTh>
                  {bc?.hasPriorYearBurn === true && (
                    <SortableTh column="prior" sort={eventSort} onSort={onEventSort} className="num">
                      Last year raw GU ({unitM})
                    </SortableTh>
                  )}
                  <SortableTh column="trended" sort={eventSort} onSort={onEventSort} className="num">Trended GU ({unitM})</SortableTh>
                  <SortableTh column="status" sort={eventSort} onSort={onEventSort}>Status</SortableTh>
                  <SortableTh column="actions" sort={eventSort} onSort={onEventSort} sortable={false} resizable={false} className="col-actions">Actions</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(unifiedBurnEvents, eventSort, (row, column) => {
                  switch (column) {
                    case 'year':
                      return row.year;
                    case 'event':
                      return row.eventName;
                    case 'pcs':
                      return row.pcsId || 'Unmapped';
                    case 'region':
                      return row.region;
                    case 'peril':
                      return row.peril;
                    case 'industry':
                      return row.industryLossM;
                    case 'factor':
                      return Number(row.exposureFactor ?? 1);
                    case 'raw':
                      return row.rawGroundUp;
                    case 'prior':
                      return row.priorYearRawGroundUp;
                    case 'trended':
                      return row.trendedGroundUp;
                    case 'status':
                      return burnRowExclusion(mark, row, startYear, endYear)?.reason ?? '';
                    default:
                      return null;
                  }
                }).map((row, index) => {
                  const backing = backingForEvent(row);
                  const claim = backing?.kind === 'claim' ? backing.claim : null;
                  const history = backing?.kind === 'history' ? backing : null;
                  const asif = backing?.kind === 'asif' ? backing.event : null;
                  const claimDraftHere =
                    claim && editingClaimId === claim.claimId && editSurface === 'claim-burn' ? claimDraft : null;
                  const historyDraftHere =
                    history && historyEditIdx === history.idx && editSurface === 'history-burn' ? historyDraft : null;
                  const asIfHere = asif && asIfEditId === asif.localId ? asIfDraft : null;
                  const regionChoices = [
                    claimDraftHere?.regionPerilKey,
                    historyDraftHere?.regionPerilKey,
                    claim?.regionPerilKey,
                    history?.row.regionPerilKey,
                    defaultRp,
                    ...(programme.regionPerils ?? []),
                  ].filter((value, choiceIndex, all): value is string => Boolean(value) && all.indexOf(value) === choiceIndex);
                  const actionName = `${row.year} ${row.eventName}`;
                  const exclusion = burnRowExclusion(mark, row, startYear, endYear);
                  const sourceCite = claim
                    ? {
                        documentName: claim.sourceDocument as string | undefined,
                        page: claim.sourcePage as string | undefined,
                        snippet: claim.sourceSnippet as string | undefined,
                      }
                    : history
                      ? {
                          documentName: (history.row.sourceDocument || history.row.sourceFilename) as string | undefined,
                          page: history.row.sourcePage as string | undefined,
                          snippet: history.row.sourceSnippet as string | undefined,
                        }
                      : null;
                  const showCite = Boolean(
                    sourceCite &&
                      [sourceCite.documentName, sourceCite.page, sourceCite.snippet].some((part) => String(part || '').trim()),
                  );
                  return (
                  <tr
                    key={`${row.year}-${row.eventName}-${index}`}
                    className={exclusion ? 'burn-row-excluded' : undefined}
                    data-inclusion={exclusion ? 'excluded' : 'included'}
                  >
                    <td className="mono">
                      {claimDraftHere ? (
                        <input
                          type="date"
                          aria-label={`Occurrence date for ${claim.claimNo}`}
                          value={claimDraftHere.occurrenceDate}
                          onChange={(e) => setClaimDraft({ ...claimDraftHere, occurrenceDate: e.target.value })}
                        />
                      ) : history && historyDraftHere ? (
                        <input
                          type="date"
                          aria-label={`Loss history date for ${history.row.description}`}
                          value={historyDraftHere.occurrenceDate}
                          onChange={(e) => setHistoryDraft({ ...historyDraftHere, occurrenceDate: e.target.value })}
                        />
                      ) : asIfHere ? (
                        <input
                          type="number"
                          aria-label={`Burn event year for ${actionName}`}
                          value={asIfHere.year}
                          onChange={(e) => setAsIfDraft({ ...asIfHere, year: Number(e.target.value) })}
                          style={{ width: 72 }}
                        />
                      ) : backing ? (
                        <EditableCell
                          value={String(row.year)}
                          display={row.year}
                          ariaLabel={`Burn year ${actionName}`}
                          kind="number"
                          min="1900"
                          inputStyle={{ width: 72 }}
                          onCommit={(next) => commitBurnField(row, 'year', next)}
                        />
                      ) : (
                        row.year
                      )}
                    </td>
                    <td>
                      {claimDraftHere ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <input
                            aria-label={`Event for ${claim.claimNo}`}
                            value={claimDraftHere.eventName}
                            onChange={(e) => setClaimDraft({ ...claimDraftHere, eventName: e.target.value })}
                          />
                          <input
                            aria-label={`Claim number for ${claim.claimNo}`}
                            value={claimDraftHere.claimNo}
                            onChange={(e) => setClaimDraft({ ...claimDraftHere, claimNo: e.target.value })}
                          />
                          <select
                            aria-label={`Status for ${claim.claimNo}`}
                            value={claimDraftHere.status}
                            onChange={(e) => setClaimDraft({ ...claimDraftHere, status: e.target.value })}
                          >
                            {CLAIM_STATUSES.map((status) => (
                              <option key={status} value={status}>{status}</option>
                            ))}
                          </select>
                          <input
                            aria-label={`Note for ${claim.claimNo}`}
                            value={claimDraftHere.note}
                            onChange={(e) => setClaimDraft({ ...claimDraftHere, note: e.target.value })}
                          />
                        </div>
                      ) : history && historyDraftHere ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <input
                            aria-label={`Loss history description for ${history.row.description}`}
                            value={historyDraftHere.description}
                            onChange={(e) => setHistoryDraft({ ...historyDraftHere, description: e.target.value })}
                          />
                          <input
                            aria-label={`Loss history claim number for ${history.row.description}`}
                            value={historyDraftHere.claimNo}
                            onChange={(e) => setHistoryDraft({ ...historyDraftHere, claimNo: e.target.value })}
                          />
                          <select
                            aria-label={`Loss history status for ${history.row.description}`}
                            value={historyDraftHere.status}
                            onChange={(e) => setHistoryDraft({ ...historyDraftHere, status: e.target.value })}
                          >
                            {CLAIM_STATUSES.map((status) => (
                              <option key={status} value={status}>{status}</option>
                            ))}
                          </select>
                          <input
                            aria-label={`Loss history note for ${history.row.description}`}
                            value={historyDraftHere.note}
                            onChange={(e) => setHistoryDraft({ ...historyDraftHere, note: e.target.value })}
                          />
                        </div>
                      ) : asIfHere ? (
                        <input
                          aria-label={`Burn event name for ${actionName}`}
                          value={asIfHere.eventName}
                          onChange={(e) => setAsIfDraft({ ...asIfHere, eventName: e.target.value })}
                        />
                      ) : backing ? (
                        <EditableCell
                          value={row.eventName}
                          display={row.eventName}
                          ariaLabel={
                            backing.kind === 'asif'
                              ? `As-if event name ${row.eventName}`
                              : `Burn event name ${actionName}`
                          }
                          onCommit={(next) => commitBurnField(row, 'event', next)}
                        />
                      ) : (
                        row.eventName
                      )}
                      {showCite && !claimDraftHere && !(history && historyDraftHere) && !asIfHere && sourceCite ? (
                        <div className="burn-event-source">
                          <SourceCite
                            documentName={sourceCite.documentName}
                            page={sourceCite.page}
                            snippet={sourceCite.snippet}
                          />
                        </div>
                      ) : null}
                    </td>
                    <td>
                      {asIfHere ? (
                        <input
                          aria-label={`Burn event PCS for ${actionName}`}
                          value={asIfHere.pcsId}
                          onChange={(e) => setAsIfDraft({ ...asIfHere, pcsId: e.target.value })}
                          style={{ width: 88 }}
                        />
                      ) : backing?.kind === 'asif' ? (
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          <EditableCell
                            value={backing.event.pcsId}
                            display={row.pcsId || '—'}
                            ariaLabel={`Burn event PCS ${actionName}`}
                            onCommit={(next) => commitBurnField(row, 'pcs', next)}
                          />
                          <span className="badge">
                            {row.pcsId && row.pcsStatus === 'ESTIMATED'
                              ? 'Estimated'
                              : row.pcsId && row.pcsStatus !== 'UNMAPPED'
                                ? 'Known'
                                : 'Unmapped'}
                          </span>
                        </span>
                      ) : row.pcsStatus === 'UNMAPPED' || !row.pcsId ? (
                        <span className="badge">Unmapped</span>
                      ) : (
                        <span>
                          <span className="mono" style={{ whiteSpace: 'pre' }}>{row.pcsId}</span>{' '}
                          <span className="badge">{row.pcsStatus === 'ESTIMATED' ? 'Estimated' : 'Known'}</span>
                        </span>
                      )}
                    </td>
                    <td className="mono">
                      {claimDraftHere ? (
                        <select
                          aria-label={`Region peril for ${claim.claimNo}`}
                          value={claimDraftHere.regionPerilKey}
                          onChange={(e) => setClaimDraft({ ...claimDraftHere, regionPerilKey: e.target.value })}
                        >
                          {regionChoices.map((rp) => (
                            <option key={rp} value={rp}>{rp}</option>
                          ))}
                        </select>
                      ) : history && historyDraftHere ? (
                        <select
                          aria-label={`Loss history region for ${history.row.description}`}
                          value={historyDraftHere.regionPerilKey}
                          onChange={(e) => setHistoryDraft({ ...historyDraftHere, regionPerilKey: e.target.value })}
                        >
                          {regionChoices.map((rp) => (
                            <option key={rp} value={rp}>{rp}</option>
                          ))}
                        </select>
                      ) : asIfHere ? (
                        <select
                          aria-label={`Burn event region for ${actionName}`}
                          value={asIfHere.region}
                          onChange={(e) => setAsIfDraft({ ...asIfHere, region: e.target.value })}
                        >
                          {regionsOf(regionPairs).map((region) => (
                            <option key={region} value={region}>{region}</option>
                          ))}
                        </select>
                      ) : backing ? (
                        <EditableCell
                          value={backing.kind === 'asif' ? backing.event.region : row.region}
                          display={row.region}
                          ariaLabel={`Burn region ${actionName}`}
                          kind="select"
                          options={regionOptions.map((region) => ({ value: region, label: region }))}
                          onCommit={(next) => commitBurnField(row, 'region', next)}
                        />
                      ) : (
                        row.region
                      )}
                    </td>
                    <td className="mono">
                      {history && historyDraftHere ? (
                        <input
                          aria-label={`Loss history peril for ${history.row.description}`}
                          value={historyDraftHere.perilCause}
                          onChange={(e) => setHistoryDraft({ ...historyDraftHere, perilCause: e.target.value })}
                        />
                      ) : asIfHere ? (
                        <select
                          aria-label={`Burn event peril for ${actionName}`}
                          value={asIfHere.peril}
                          onChange={(e) => setAsIfDraft({ ...asIfHere, peril: e.target.value })}
                        >
                          {perilsFor(regionPairs, asIfHere.region).map((peril) => (
                            <option key={peril} value={peril}>{peril}</option>
                          ))}
                        </select>
                      ) : backing ? (
                        <EditableCell
                          value={backing.kind === 'asif' ? backing.event.peril : row.peril}
                          display={row.peril}
                          ariaLabel={`Burn peril ${actionName}`}
                          kind="select"
                          options={(backing.kind === 'asif'
                            ? perilsFor(regionPairs, backing.event.region)
                            : [...new Set([row.peril, ...regionChoices.map((key) => splitRegionPeril(key).peril)])]
                          ).map((peril) => ({ value: peril, label: peril }))}
                          onCommit={(next) => commitBurnField(row, 'peril', next)}
                        />
                      ) : (
                        row.peril
                      )}
                    </td>
                    <td className="num">
                      {asIfHere ? (
                        <input
                          type="number"
                          min={0}
                          aria-label={`As-if industry loss for ${asIfHere.eventName}`}
                          value={asIfHere.industryLoss}
                          onChange={(e) => setAsIfDraft({ ...asIfHere, industryLoss: e.target.value })}
                          style={{ width: 90, textAlign: 'right' }}
                        />
                      ) : backing?.kind === 'asif' ? (
                        <EditableCell
                          value={backing.event.industryLoss}
                          display={backing.event.industryLoss === '' ? '—' : backing.event.industryLoss}
                          ariaLabel={`As-if industry loss for ${backing.event.eventName}`}
                          kind="number"
                          min="0"
                          inputStyle={{ width: 90, textAlign: 'right' }}
                          onCommit={(next) => commitBurnField(row, 'industry', next)}
                        />
                      ) : row.industryLossM == null ? (
                        '—'
                      ) : (
                        moneyIn().fmtMoneyM(Number(row.industryLossM), 2)
                      )}
                    </td>
                    <td className="num mono">{Number(row.exposureFactor ?? 1).toFixed(3)}×</td>
                    <td className="num">
                      {claimDraftHere ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, alignItems: 'flex-end' }}>
                          <input
                            type="number"
                            step="0.01"
                            min="0"
                            aria-label={`Ground-up loss for ${claim.claimNo}`}
                            value={claimDraftHere.groundUpLoss}
                            onChange={(e) => setClaimDraft({ ...claimDraftHere, groundUpLoss: e.target.value })}
                            style={{ width: 90, textAlign: 'right' }}
                          />
                          <input
                            aria-label={`Currency for ${claim.claimNo}`}
                            value={claimDraftHere.currency}
                            onChange={(e) => setClaimDraft({ ...claimDraftHere, currency: e.target.value })}
                            style={{ width: 72 }}
                          />
                        </div>
                      ) : history && historyDraftHere ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4, alignItems: 'flex-end' }}>
                          <input
                            type="number"
                            step="0.01"
                            min="0"
                            aria-label={`Loss history reported loss for ${history.row.description}`}
                            value={historyDraftHere.amountM}
                            onChange={(e) => setHistoryDraft({ ...historyDraftHere, amountM: e.target.value })}
                            style={{ width: 88, textAlign: 'right' }}
                          />
                          <input
                            aria-label={`Loss history currency for ${history.row.description}`}
                            value={historyDraftHere.currency}
                            onChange={(e) => setHistoryDraft({ ...historyDraftHere, currency: e.target.value })}
                            style={{ width: 72 }}
                          />
                        </div>
                      ) : asIfHere ? (
                        <input
                          type="number"
                          step="0.01"
                          min="0"
                          aria-label={`Burn event ground-up for ${actionName}`}
                          value={asIfHere.groundUp}
                          onChange={(e) => setAsIfDraft({ ...asIfHere, groundUp: e.target.value })}
                          style={{ width: 88, textAlign: 'right' }}
                        />
                      ) : backing ? (
                        <EditableCell
                          value={String(row.rawGroundUp)}
                          display={fmtMoneyM(row.rawGroundUp, 2)}
                          ariaLabel={
                            backing.kind === 'asif'
                              ? `As-if raw ground-up for ${row.eventName}`
                              : `Burn raw ground-up ${actionName}`
                          }
                          kind="number"
                          step="0.01"
                          min="0"
                          inputStyle={{ width: 88, textAlign: 'right' }}
                          onCommit={(next) => commitBurnField(row, 'raw', next)}
                        />
                      ) : (
                        fmtMoneyM(row.rawGroundUp, 2)
                      )}
                    </td>
                    {bc?.hasPriorYearBurn === true && (
                      <td className="num">{fmtMoneyM(row.priorYearRawGroundUp, 2)}</td>
                    )}
                    <td className="num">{fmtMoneyM(row.trendedGroundUp, 2)}</td>
                    <td>
                      {exclusion ? (
                        <span
                          className="badge burn-exclusion-badge"
                          title={exclusion.title}
                          data-testid="burn-exclusion-badge"
                        >
                          {exclusion.reason}
                        </span>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="col-actions">
                      {backing ? (
                        <div className="row-actions">
                          {claimDraftHere ? (
                            <>
                              <button type="button" className="btn" aria-label={`Save claim ${claim.claimNo}`} onClick={() => saveClaimEdit(claim.claimId)}>Save</button>
                              <button type="button" className="btn btn-ghost" aria-label={`Cancel claim ${claim.claimNo}`} onClick={() => { setEditingClaimId(null); setClaimDraft(null); setEditSurface(null); }}>Cancel</button>
                            </>
                          ) : history && historyDraftHere ? (
                            <>
                              <button type="button" className="btn" aria-label={`Save loss history ${history.row.description}`} onClick={() => saveHistoryEdit(history.idx, history.row)}>Save</button>
                              <button type="button" className="btn btn-ghost" aria-label={`Cancel loss history ${history.row.description}`} onClick={() => { setHistoryEditIdx(null); setHistoryDraft(null); setEditSurface(null); }}>Cancel</button>
                            </>
                          ) : asIfHere ? (
                            <>
                              <button type="button" className="btn" aria-label={`Save burn event ${actionName}`} onClick={saveAsIfEdit}>Save</button>
                              <button type="button" className="btn btn-ghost" aria-label={`Cancel burn event ${actionName}`} onClick={() => { setAsIfEditId(null); setAsIfDraft(null); }}>Cancel</button>
                            </>
                          ) : claim ? (
                            <button type="button" className="btn btn-ghost" aria-label={`Edit burn event ${actionName}`} onClick={() => beginClaimEdit(claim, 'claim-burn')}>Edit</button>
                          ) : history ? (
                            <button type="button" className="btn btn-ghost" aria-label={`Edit burn event ${actionName}`} onClick={() => beginHistoryEdit(history.idx, history.row, 'history-burn')}>Edit</button>
                          ) : asif ? (
                            <button
                              type="button"
                              className="btn btn-ghost"
                              aria-label={`Edit burn event ${actionName}`}
                              onClick={() => {
                                setEditSurface(null);
                                setEditingClaimId(null);
                                setClaimDraft(null);
                                setHistoryEditIdx(null);
                                setHistoryDraft(null);
                                setAsIfEditId(asif.localId);
                                setAsIfDraft(asif);
                              }}
                            >
                              Edit
                            </button>
                          ) : null}
                          {claim ? (
                            <button type="button" className="btn btn-danger" aria-label={`Delete burn event ${actionName}`} title="Remove this event" disabled={deleteClaimMut.isPending} onClick={() => deleteClaimMut.mutate({ claimId: claim.claimId, claimNo: claim.claimNo })}>×</button>
                          ) : history ? (
                            <button type="button" className="btn btn-danger" aria-label={`Delete burn event ${actionName}`} title="Remove this event" disabled={deleteHistoryMut.isPending} onClick={() => deleteHistoryRow(history.idx, history.row)}>×</button>
                          ) : asif ? (
                            <button type="button" className="btn btn-danger" aria-label={`Delete burn event ${actionName}`} title="Remove this event" onClick={() => deleteAsIfEvent(asif.localId, asif.eventName)}>×</button>
                          ) : null}
                        </div>
                      ) : (
                        '—'
                      )}
                    </td>
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          </>
        ) : bc ? (
          <p className="deal-sub" data-testid="burn-events-empty">
            No loss history on this programme. Historical burn and as-if results stay empty until a claim or event is entered.
          </p>
        ) : null}
        {bc && (
          <>
            <div className="grid-kpi" style={{ marginBottom: bc.yearlyRows?.length ? 12 : 0 }}>
              <div className="kpi">
                <div className="kpi-label">Avg Annual Burn ({bc.numYears ?? 36}y)</div>
                <div className="kpi-val">{fmtMoneyM(bc.averageAnnualBurnM, 2)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Ex-Largest Burn</div>
                <div className="kpi-val">{fmtMoneyM(bc.exLargestBurnM, 2)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Burn Rate / Limit</div>
                <div className="kpi-val">{fmtPct(bc.burningCostRatePct, 2)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Modelled EL (Adj)</div>
                <div className="kpi-val">{bc.modelledElM == null ? 'unknown' : fmtMoneyM(bc.modelledElM, 2)}</div>
                {bc.noLossData ? (
                  <div className="kpi-sub">No loss file. Expected loss is unknown, not zero.</div>
                ) : null}
              </div>
              <div className="kpi">
                <div className="kpi-label">Credibility Blended EL</div>
                <div className="kpi-val" style={{ color: 'var(--accent)' }}>
                  {fmtMoneyM(bc.credibilityBlendedElM ?? 0, 2)}
                </div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Rec Technical ROL</div>
                <div
                  className="kpi-val"
                  data-testid="rec-technical-rol"
                  style={{
                    color:
                      bc.recommendedTechnicalRolPct == null || bc.recommendedTechnicalAssumptionsUnset
                        ? 'var(--text-muted)'
                        : 'var(--text)',
                  }}
                >
                  {bc.recommendedTechnicalRolPct == null ? 'unknown' : fmtPct(bc.recommendedTechnicalRolPct, 2)}
                </div>
                {bc.recommendedTechnicalRolPct == null && bc.noLossData ? (
                  <div className="kpi-sub">No loss file. This rate is unknown, not zero.</div>
                ) : null}
              </div>
            </div>
            {bc.recommendedTechnicalRolPct != null &&
            (bc.recommendedTechnicalAssumptions ||
              bc.recommendedTechnicalComponents ||
              bc.recommendedTechnicalAssumptionsUnset) ? (
              <TechnicalPriceNotice
                unset={Boolean(bc.recommendedTechnicalAssumptionsUnset)}
                note={bc.recommendedTechnicalNote}
                assumptions={bc.recommendedTechnicalAssumptions}
                components={bc.recommendedTechnicalComponents}
                money={(value) => fmtMoneyM(value, 2)}
              />
            ) : null}
            {Array.isArray(bc.yearlyRows) && bc.yearlyRows.some((yr: { eventsCount?: number }) => Number(yr.eventsCount) > 0) && (
              <div className="table-wrap table-scroll">
                <table className="compact-table">
                  <thead>
                    <tr>
                      <SortableTh column="year" sort={burnSort} onSort={onBurnSort}>Year</SortableTh>
                      <SortableTh column="events" sort={burnSort} onSort={onBurnSort} className="num">Events</SortableTh>
                      <SortableTh column="factor" sort={burnSort} onSort={onBurnSort} className="num">Exp Factor</SortableTh>
                      <SortableTh column="raw" sort={burnSort} onSort={onBurnSort} className="num">Raw GU ({unitM})</SortableTh>
                      <SortableTh column="trended" sort={burnSort} onSort={onBurnSort} className="num">Trended GU ({unitM})</SortableTh>
                      <SortableTh column="ceded" sort={burnSort} onSort={onBurnSort} className="num">Ceded ({unitM})</SortableTh>
                      <SortableTh column="rate" sort={burnSort} onSort={onBurnSort} className="num">Burn Rate</SortableTh>
                    </tr>
                  </thead>
                  <tbody>
                    {sortBy(bc.yearlyRows as any[], burnSort, (yr: any, column) => {
                      switch (column) {
                        case 'year':
                          return yr.year;
                        case 'events':
                          return yr.eventsCount;
                        case 'factor':
                          return Number(yr.exposureFactor ?? 1);
                        case 'raw':
                          return yr.rawGroundUp;
                        case 'trended':
                          return yr.trendedGroundUp;
                        case 'ceded':
                          return yr.cededLoss;
                        case 'rate':
                          return yr.burningCostRatePct;
                        default:
                          return null;
                      }
                    }).map((yr: any) => (
                      <tr key={yr.year}>
                        <td className="mono">{yr.year}</td>
                        <td className="num">{yr.eventsCount}</td>
                        <td className="num mono">{Number(yr.exposureFactor ?? 1).toFixed(3)}×</td>
                        <td className="num">{fmtMoneyM(yr.rawGroundUp, 2)}</td>
                        <td className="num">{fmtMoneyM(yr.trendedGroundUp, 2)}</td>
                        <td className="num" style={{ fontWeight: yr.cededLoss > 0 ? 600 : 400 }}>
                          {fmtMoneyM(yr.cededLoss, 2)}
                        </td>
                        <td className="num">{fmtPct(yr.burningCostRatePct, 2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
        </>
      )}

      {burnSubTab === 'pareto' && (
        <ParetoBlendPanel
          programmeId={programme.programmeId}
          events={paretoEvents}
          numYears={Math.max(1, endYear - startYear + 1)}
          onRunBurn={() => burnMut.mutate({})}
          burnPending={burnMut.isPending}
          scopeFilterKeys={programme.regionPerils}
          currency={programme.currency}
        />
      )}

      {burnSubTab === 'claims' && (
      /* 4. Deal Claims Ledger */
      <div className="panel">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 8,
            flexWrap: 'wrap',
            marginBottom: 10,
          }}
        >
          <span style={{ fontWeight: 600, fontSize: 12.5, color: 'var(--text-strong)' }}>
            Deal Claims Ledger ({claimsQ.data?.length ?? 0})
          </span>
          <button type="button" className="btn" onClick={() => evalClaimsMut.mutate()}>
            Run Live Claims Recovery
          </button>
        </div>
        <div style={{ display: 'flex', gap: 8, marginBottom: 12, flexWrap: 'wrap' }}>
          <input
            value={claimNo}
            autoComplete="off"
            onChange={(e) => setClaimNo(e.target.value)}
            placeholder="Claim No"
            style={{ width: 120 }}
          />
          <input
            value={claimEvent}
            autoComplete="off"
            onChange={(e) => setClaimEvent(e.target.value)}
            placeholder="Event Name"
            style={{ width: 180 }}
          />
          <input
            type="date"
            aria-label="Claim occurrence date"
            value={claimDate}
            onChange={(e) => setClaimDate(e.target.value)}
            style={{ width: 132 }}
          />
          <select
            aria-label="Claim region peril"
            value={claimRp || defaultRp}
            onChange={(e) => setClaimRp(e.target.value)}
            style={{ width: 120 }}
          >
            {[defaultRp, ...(programme.regionPerils ?? [])]
              .filter((v, i, arr) => Boolean(v) && arr.indexOf(v) === i)
              .map((rp) => (
                <option key={rp} value={rp}>
                  {rp}
                </option>
              ))}
          </select>
          <input
            type="number"
            aria-label="Claim ground-up loss"
            placeholder={`Loss (${unitM})`}
            value={claimLoss}
            onChange={(e) => setClaimLoss(e.target.value.trim() === '' ? '' : Number(e.target.value))}
            style={{ width: 90 }}
          />
          <button
            type="button"
            className="btn btn-ghost"
            disabled={!claimNo.trim() || !claimEvent.trim() || !claimLossReady || addClaimMut.isPending}
            onClick={() => addClaimMut.mutate()}
          >
            + Log Claim Advice
          </button>
        </div>
        <div className="table-wrap">
          <table className="compact-table claim-actions-table" data-testid="claims-ledger-table">
            <thead>
              <tr>
                <SortableTh column="claim" sort={claimSort} onSort={onClaimSort}>Claim No</SortableTh>
                <SortableTh column="event" sort={claimSort} onSort={onClaimSort}>Event</SortableTh>
                <SortableTh column="date" sort={claimSort} onSort={onClaimSort}>Date</SortableTh>
                <SortableTh column="peril" sort={claimSort} onSort={onClaimSort}>Region-Peril</SortableTh>
                <SortableTh column="version" sort={claimSort} onSort={onClaimSort}>Version</SortableTh>
                <SortableTh column="status" sort={claimSort} onSort={onClaimSort}>Status</SortableTh>
                <SortableTh column="loss" sort={claimSort} onSort={onClaimSort} className="num">Ground-Up ({unitM})</SortableTh>
                <SortableTh column="note" sort={claimSort} onSort={onClaimSort}>Note</SortableTh>
                <SortableTh column="source" sort={claimSort} onSort={onClaimSort}>Source</SortableTh>
                <SortableTh column="actions" sort={claimSort} onSort={onClaimSort} sortable={false} resizable={false} className="col-actions">Actions</SortableTh>
              </tr>
            </thead>
            <tbody>
              {(claimsQ.data?.length ?? 0) === 0 ? (
                <tr>
                  <td colSpan={10} className="empty-cell">
                    No claims logged for this programme yet.
                  </td>
                </tr>
              ) : (
                sortBy(claimsQ.data ?? [], claimSort, (c, column) => {
                  switch (column) {
                    case 'claim':
                      return c.claimNo;
                    case 'event':
                      return c.eventName;
                    case 'date':
                      return c.occurrenceDatetime;
                    case 'peril':
                      return c.regionPerilKey;
                    case 'version':
                      return c.currentVersion;
                    case 'status':
                      return c.latestStatus;
                    case 'loss':
                      return c.latestGroundUpLoss;
                    case 'note':
                      return latestClaimNote(c);
                    case 'source':
                      return c.sourceDocument || c.sourcePage || null;
                    default:
                      return null;
                  }
                }).map((c) => {
                  const draft = editingClaimId === c.claimId ? claimDraft : null;
                  const regionChoices = [draft?.regionPerilKey, c.regionPerilKey, defaultRp, ...(programme.regionPerils ?? [])]
                    .filter((value, index, all): value is string => Boolean(value) && all.indexOf(value) === index);
                  return (
                    <tr key={c.claimId}>
                      <td style={{ fontFamily: 'var(--mono)' }}>
                        {draft ? (
                          <input
                            aria-label={`Claim number for ${c.claimNo}`}
                            value={draft.claimNo}
                            onChange={(e) => setClaimDraft({ ...draft, claimNo: e.target.value })}
                            style={{ width: 120 }}
                          />
                        ) : (
                          <EditableCell
                            value={c.claimNo}
                            display={c.claimNo}
                            ariaLabel={`Claim number ${c.claimNo}`}
                            onCommit={(next) => commitClaimCell(c, { claimNo: next })}
                          />
                        )}
                      </td>
                      <td>
                        {draft ? (
                          <input
                            aria-label={`Event for ${c.claimNo}`}
                            value={draft.eventName}
                            onChange={(e) => setClaimDraft({ ...draft, eventName: e.target.value })}
                            style={{ width: 160 }}
                          />
                        ) : (
                          <EditableCell
                            value={c.eventName}
                            display={c.eventName}
                            ariaLabel={`Claim event ${c.claimNo}`}
                            onCommit={(next) => commitClaimCell(c, { eventName: next })}
                          />
                        )}
                      </td>
                      <td className="mono">
                        {draft ? (
                          <input
                            type="date"
                            aria-label={`Occurrence date for ${c.claimNo}`}
                            value={draft.occurrenceDate}
                            onChange={(e) => setClaimDraft({ ...draft, occurrenceDate: e.target.value })}
                          />
                        ) : (
                          <EditableCell
                            value={String(c.occurrenceDatetime || '').slice(0, 10)}
                            display={String(c.occurrenceDatetime || '').slice(0, 10) || '—'}
                            ariaLabel={`Claim date ${c.claimNo}`}
                            kind="date"
                            onCommit={(next) => commitClaimCell(c, { occurrenceDate: next })}
                          />
                        )}
                      </td>
                      <td>
                        {draft ? (
                          <select
                            aria-label={`Region peril for ${c.claimNo}`}
                            value={draft.regionPerilKey}
                            onChange={(e) => setClaimDraft({ ...draft, regionPerilKey: e.target.value })}
                          >
                            {regionChoices.map((rp) => (
                              <option key={rp} value={rp}>
                                {rp}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <EditableCell
                            value={c.regionPerilKey || defaultRp}
                            display={c.regionPerilKey}
                            ariaLabel={`Claim region peril ${c.claimNo}`}
                            kind="select"
                            options={regionChoices.map((rp) => ({ value: rp, label: rp }))}
                            onCommit={(next) => commitClaimCell(c, { regionPerilKey: next })}
                          />
                        )}
                      </td>
                      <td>v{c.currentVersion}</td>
                      <td>
                        {draft ? (
                          <select
                            aria-label={`Status for ${c.claimNo}`}
                            value={draft.status}
                            onChange={(e) => setClaimDraft({ ...draft, status: e.target.value })}
                          >
                            {CLAIM_STATUSES.map((status) => (
                              <option key={status} value={status}>
                                {status}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <EditableCell
                            value={claimStatus(c.latestStatus)}
                            display={
                              <span className={`badge status-${String(c.latestStatus).toLowerCase()}`}>
                                {c.latestStatus}
                              </span>
                            }
                            ariaLabel={`Claim status ${c.claimNo}`}
                            kind="select"
                            options={CLAIM_STATUSES.map((status) => ({ value: status, label: status }))}
                            onCommit={(next) => commitClaimCell(c, { status: next })}
                          />
                        )}
                      </td>
                      <td className="num">
                        {draft ? (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: 4, alignItems: 'flex-end' }}>
                            <input
                              type="number"
                              step="0.01"
                              min="0"
                              aria-label={`Ground-up loss for ${c.claimNo}`}
                              value={draft.groundUpLoss}
                              onChange={(e) => setClaimDraft({ ...draft, groundUpLoss: e.target.value })}
                              style={{ width: 90, textAlign: 'right' }}
                            />
                            <input
                              aria-label={`Currency for ${c.claimNo}`}
                              value={draft.currency}
                              onChange={(e) => setClaimDraft({ ...draft, currency: e.target.value })}
                              style={{ width: 72 }}
                            />
                          </div>
                        ) : (
                          <>
                            <EditableCell
                              value={String(c.latestGroundUpLoss ?? '')}
                              display={moneyIn(c.currency || programme.currency).fmtMoneyM(c.latestGroundUpLoss, 2)}
                              ariaLabel={`Claim ground-up ${c.claimNo}`}
                              kind="number"
                              step="0.01"
                              min="0"
                              inputStyle={{ width: 90, textAlign: 'right' }}
                              onCommit={(next) => commitClaimCell(c, { groundUpLoss: next })}
                            />
                            <EditableCell
                              value={c.currency || 'USD'}
                              display={<span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>{c.currency || 'USD'}</span>}
                              ariaLabel={`Claim currency ${c.claimNo}`}
                              onCommit={(next) => commitClaimCell(c, { currency: next })}
                            />
                          </>
                        )}
                      </td>
                      <td>
                        {draft ? (
                          <input
                            aria-label={`Note for ${c.claimNo}`}
                            value={draft.note}
                            onChange={(e) => setClaimDraft({ ...draft, note: e.target.value })}
                            style={{ width: 160 }}
                          />
                        ) : (
                          <EditableCell
                            value={latestClaimNote(c)}
                            display={latestClaimNote(c) || '—'}
                            ariaLabel={`Claim note ${c.claimNo}`}
                            onCommit={(next) => commitClaimCell(c, { note: next })}
                          />
                        )}
                      </td>
                      <td style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        <SourceCite
                          documentName={c.sourceDocument}
                          page={c.sourcePage}
                          snippet={c.sourceSnippet}
                        />
                      </td>
                      <td className="col-actions">
                        <div className="row-actions">
                        {draft ? (
                          <>
                            <button
                              type="button"
                              className="btn"
                              aria-label={`Save claim ${c.claimNo}`}
                              disabled={
                                saveClaimMut.isPending ||
                                !draft.claimNo.trim() ||
                                !draft.eventName.trim() ||
                                !Number.isFinite(Number(draft.groundUpLoss)) ||
                                Number(draft.groundUpLoss) < 0
                              }
                              onClick={() => saveClaimEdit(c.claimId)}
                            >
                              Save
                            </button>
                            <button
                              type="button"
                              className="btn btn-ghost"
                              aria-label={`Cancel claim ${c.claimNo}`}
                              onClick={() => {
                                setEditingClaimId(null);
                                setClaimDraft(null);
                                setEditSurface(null);
                              }}
                            >
                              Cancel
                            </button>
                          </>
                        ) : (
                          <button type="button" className="btn btn-ghost" aria-label={`Edit claim ${c.claimNo}`} onClick={() => beginClaimEdit(c)}>
                            Edit
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn btn-danger"
                          aria-label={`Delete claim ${c.claimNo}`}
                          disabled={deleteClaimMut.isPending}
                          onClick={() => deleteClaimMut.mutate({ claimId: c.claimId, claimNo: c.claimNo })}
                        >
                          Delete
                        </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
        {evalClaimsMut.data && (
          <div style={{ marginTop: 10, color: 'var(--teal)', fontSize: 12 }}>
            Live Claims Evaluated: Ground-Up {fmtMoneyM(evalClaimsMut.data.totalGroundUp, 2)} →{' '}
            {evalClaimsMut.data.layersInTotal === 0 && evalClaimsMut.data.layerStatements.length > 0 ? (
              <>
                No layer linked to pricing, so there is no programme total. By layer:{' '}
                {evalClaimsMut.data.layerStatements
                  .map((s) => `${s.layerName} ${fmtMoneyM(s.totalCededLoss, 2)}`)
                  .join('; ')}
              </>
            ) : (
              <>
                Ceded Recovery {fmtMoneyM(evalClaimsMut.data.totalCeded, 2)} · RIP Due{' '}
                {fmtMoneyM(evalClaimsMut.data.totalRipDue, 2)}
              </>
            )}
          </div>
        )}
      </div>
      )}
    </div>
  );
}
