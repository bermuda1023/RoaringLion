import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { SortableTh } from '../components/SortableTh';
import {
  intakeApi,
  type ExposureTrendBasis,
  type ExtractedClaimRow,
  type IntakeClaimsPullResponse,
  type PcsEventMatch,
  type PcsEventRecord,
  type YearlyExposureFactor,
} from '../api/intake';
import { fmtMoneyM, fmtPct } from '../utils/format';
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

export function BurnAndClaims({ programme }: { programme: BurnAndClaimsProgramme }) {
  const qc = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [trend, setTrend] = useState(0.035);
  const [credWeight, setCredWeight] = useState(0.3);
  const [useExtractedHistory, setUseExtractedHistory] = useState(false);

  // Adjustable burn-cost year range (defaults to 1990-2025 for benchmark, min/max claim years for client history)
  const [startYear, setStartYear] = useState(1990);
  const [endYear, setEndYear] = useState(2025);

  // Per-row alternative override loss ($M) keyed by claim row index
  const [overrideLosses, setOverrideLosses] = useState<Record<number, string>>({});

  // Per-row PCS manual override / confirmation keyed by claim row index
  const [pcsOverrides, setPcsOverrides] = useState<Record<number, PcsEventMatch | null>>({});

  // Editable yearly exposure trending factors (AI/heuristic extracted from submissions or manually entered)
  const [exposureRows, setExposureRows] = useState<YearlyExposureFactor[]>([]);
  const [exposureBasis, setExposureBasis] = useState<ExposureTrendBasis>('NONE');
  const [trendRefYear, setTrendRefYear] = useState<number | null>(null);

  const [claimNo, setClaimNo] = useState('CLM-2027-001');
  const [claimEvent, setClaimEvent] = useState('Hurricane Delta (FL)');
  const [claimLoss, setClaimLoss] = useState(118);

  const [pullResult, setPullResult] = useState<IntakeClaimsPullResponse | null>(null);
  const [importNotice, setImportNotice] = useState<string | null>(null);
  const [extractSort, setExtractSort] = useState<TableSort | null>(null);
  const [exposureSort, setExposureSort] = useState<TableSort | null>(null);
  const [burnSort, setBurnSort] = useState<TableSort | null>(null);
  const [claimSort, setClaimSort] = useState<TableSort | null>(null);
  const onExtractSort = (column: string) => setExtractSort((current) => toggleSort(current, column));
  const onExposureSort = (column: string) => setExposureSort((current) => toggleSort(current, column));
  const onBurnSort = (column: string) => setBurnSort((current) => toggleSort(current, column));
  const onClaimSort = (column: string) => setClaimSort((current) => toggleSort(current, column));

  const defaultRp = programme.regionPerils[0] ?? 'US-FL-WS';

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
      const activeUseExtracted = opts?.useExtracted ?? useExtractedHistory;
      const sourceRows =
        opts?.customRows ?? (activeUseExtracted ? pullResult?.claims ?? [] : []);
      const activeOverrides = opts?.overrideLosses ?? overrideLosses;
      const customOwnHistory =
        sourceRows.length > 0 ? toCustomHistory(sourceRows, activeOverrides) : undefined;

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
        ...(customOwnHistory ? { customOwnHistory } : {}),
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
  });

  const claimsQ = useQuery({
    queryKey: ['claims', programme.programmeId],
    queryFn: () => fetchJson<any[]>(`/api/claims?programmeId=${encodeURIComponent(programme.programmeId)}`),
  });

  const applyPullResponse = (res: IntakeClaimsPullResponse) => {
    setPullResult(res);
    setImportNotice(null);
    setOverrideLosses({});
    setPcsOverrides({});

    const pulledExp = res.exposureHistory ?? [];
    if (pulledExp.length > 0) {
      setExposureRows(pulledExp);
      const latestYr = Math.max(...pulledExp.map((r) => r.year));
      setTrendRefYear(latestYr);
      if (exposureBasis === 'NONE') {
        if (pulledExp.some((r) => (r.tivM ?? 0) > 0)) {
          setExposureBasis('TIV');
        } else if (pulledExp.some((r) => (r.premiumM ?? 0) > 0)) {
          setExposureBasis('PREMIUM');
        } else if (pulledExp.some((r) => (r.policyCount ?? 0) > 0)) {
          setExposureBasis('POLICY_COUNT');
        }
      }
    }
  };

  const pullClaimsMut = useMutation({
    mutationFn: () =>
      intakeApi.pullClaims({
        programmeId: programme.programmeId,
      }),
    onSuccess: applyPullResponse,
  });

  const uploadClaimsMut = useMutation({
    mutationFn: (file: File) => intakeApi.extractClaimsFile(file, programme.programmeId),
    onSuccess: (res) => {
      applyPullResponse(res);
      if (fileInputRef.current) fileInputRef.current.value = '';
    },
  });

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
        return {
          claimNo: r.claimNo || stableClaimKey(r, safeYr),
          programmeId: programme.programmeId,
          eventName: r.description,
          occurrenceDatetime: occ,
          regionPerilKey: r.regionPerilKey || defaultRp,
          groundUpLoss: r.amountM,
          status: r.status || 'ESTIMATE',
          currency: r.currency || programme.currency || 'USD',
          note: `Extracted from ${r.sourceFilename}${r.perilCause ? ` (${r.perilCause})` : ''}${pcsTag}`,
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
    },
  });

  const addClaimMut = useMutation({
    mutationFn: () =>
      postJson('/api/claims', {
        claimNo,
        programmeId: programme.programmeId,
        eventName: claimEvent,
        occurrenceDatetime: '2027-09-05T12:00:00Z',
        regionPerilKey: defaultRp,
        groundUpLoss: claimLoss,
        status: 'CASE_RESERVE',
        note: 'Initial cedent bordereaux advice',
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['claims', programme.programmeId] });
      qc.invalidateQueries({ queryKey: ['contractDossier', programme.programmeId] });
    },
  });

  const evalClaimsMut = useMutation({
    mutationFn: () => postJson<any>(`/api/claims/evaluate/${encodeURIComponent(programme.programmeId)}`),
  });

  useEffect(() => {
    setPullResult(null);
    setUseExtractedHistory(false);
    setImportNotice(null);
    setOverrideLosses({});
    setPcsOverrides({});
    setExposureRows([]);
    setExposureBasis('NONE');
    setTrendRefYear(null);
    setStartYear(1990);
    setEndYear(2025);
    burnMut.mutate({
      customRows: [],
      useExtracted: false,
      startYear: 1990,
      endYear: 2025,
      exposureRows: [],
      exposureBasis: 'NONE',
      trendRefYear: null,
    });
  }, [programme.programmeId]);

  const bc = burnMut.data;
  const extractedClaims = pullResult?.claims ?? [];
  const activeError =
    burnMut.error ??
    addClaimMut.error ??
    evalClaimsMut.error ??
    claimsQ.error ??
    pullClaimsMut.error ??
    uploadClaimsMut.error ??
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

  const handleStartYearChange = (val: number) => {
    setStartYear(val);
    if (Number.isInteger(val) && val >= 1900 && val <= 2100 && val <= endYear) {
      burnMut.mutate({ startYear: val, endYear });
    }
  };

  const handleEndYearChange = (val: number) => {
    setEndYear(val);
    if (Number.isInteger(val) && val >= 1900 && val <= 2100 && startYear <= val) {
      burnMut.mutate({ startYear, endYear: val });
    }
  };

  const handlePushExtracted = () => {
    const customHistory = toCustomHistory(extractedClaims, overrideLosses);
    const years = customHistory.map((r) => r.year);
    // Scope client loss runs strictly to the years they actually cover (never pad with zero years).
    const minYr = years.length > 0 ? Math.min(...years) : 1990;
    const maxYr = years.length > 0 ? Math.max(...years) : 2025;
    setUseExtractedHistory(true);
    setStartYear(minYr);
    setEndYear(maxYr);
    burnMut.mutate({
      customRows: extractedClaims,
      useExtracted: true,
      startYear: minYr,
      endYear: maxYr,
      overrideLosses,
    });
  };

  const handleUseBenchmark = () => {
    setUseExtractedHistory(false);
    setStartYear(1990);
    setEndYear(2025);
    burnMut.mutate({
      customRows: [],
      useExtracted: false,
      startYear: 1990,
      endYear: 2025,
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
    const nextRows = exposureRows.map((row, i) => {
      if (i !== idx) return row;
      if (field === 'year') {
        return { ...row, year: num != null ? Math.trunc(num) : row.year };
      }
      return { ...row, [field]: num };
    });
    setExposureRows(nextRows);
    if (exposureBasis !== 'NONE') {
      if (field === 'year' && (num === null || num < 1900 || num > 2100)) return;
      if (field !== 'year' && num !== null && num < 0) return;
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
  };

  const handleRemoveExposureYear = (idx: number) => {
    const nextRows = exposureRows.filter((_, i) => i !== idx);
    setExposureRows(nextRows);
    if (exposureBasis !== 'NONE') {
      burnMut.mutate({ exposureRows: nextRows });
    }
  };

  const handleBasisChange = (nextBasis: ExposureTrendBasis) => {
    setExposureBasis(nextBasis);
    burnMut.mutate({ exposureBasis: nextBasis });
  };

  const handleRefYearChange = (nextRefYear: number | null) => {
    setTrendRefYear(nextRefYear);
    if (exposureBasis !== 'NONE') {
      burnMut.mutate({ trendRefYear: nextRefYear });
    }
  };

  const overriddenCount = Object.keys(overrideLosses).filter(
    (k) => parseOverrideInput(overrideLosses[Number(k)]) !== undefined,
  ).length;

  return (
    <div data-testid={`burn-claims-${programme.programmeId}`}>
      {activeError && (
        <div className="error-banner">{String((activeError as Error).message)}</div>
      )}
      {importNotice && <div className="success-banner">{importNotice}</div>}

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
              onClick={() => pullClaimsMut.mutate()}
              disabled={pullClaimsMut.isPending}
            >
              {pullClaimsMut.isPending ? 'Scanning Submissions…' : 'Pull Claims from Submissions'}
            </button>
            <input
              ref={fileInputRef}
              type="file"
              accept=".xlsx,.xlsm,.pdf,.csv,.txt"
              style={{ display: 'none' }}
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) uploadClaimsMut.mutate(f);
              }}
            />
            <button
              type="button"
              className="btn"
              onClick={() => fileInputRef.current?.click()}
              disabled={uploadClaimsMut.isPending}
            >
              {uploadClaimsMut.isPending ? 'Extracting…' : 'Upload Loss Run (Excel / PDF)'}
            </button>
          </div>
        </div>

        {pullResult && (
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
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
                {pullResult.documents.map((doc, idx) => (
                  <span
                    key={`${doc.draftId ?? doc.filename}-${idx}`}
                    className={`badge ${
                      doc.status === 'EXTRACTED'
                        ? 'status-bound'
                        : doc.status === 'FAILED'
                          ? 'status-declined'
                          : 'status-submission'
                    }`}
                    title={doc.error || doc.warnings.join('; ') || `${doc.claimsCount} claims extracted`}
                  >
                    {doc.filename}:{' '}
                    {doc.status === 'EXTRACTED'
                      ? `${doc.claimsCount} claim${doc.claimsCount === 1 ? '' : 's'}${
                          (doc.exposureRowsCount ?? 0) > 0 ? ` · ${doc.exposureRowsCount} exp yrs` : ''
                        }`
                      : doc.status === 'FAILED'
                        ? 'Failed'
                        : 'No claims found'}
                  </span>
                ))}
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
                  <table className="compact-table">
                    <thead>
                      <tr>
                        <SortableTh column="date" sort={extractSort} onSort={onExtractSort}>Date / Year</SortableTh>
                        <SortableTh column="description" sort={extractSort} onSort={onExtractSort}>Description</SortableTh>
                        <SortableTh column="pcs" sort={extractSort} onSort={onExtractSort}>PCS Event Match</SortableTh>
                        <SortableTh column="peril" sort={extractSort} onSort={onExtractSort}>Peril / Cause</SortableTh>
                        <SortableTh column="reported" sort={extractSort} onSort={onExtractSort} className="num">Reported Loss ($M)</SortableTh>
                        <SortableTh column="override" sort={extractSort} onSort={onExtractSort} className="num">Override Loss ($M)</SortableTh>
                        <SortableTh column="source" sort={extractSort} onSort={onExtractSort}>Source</SortableTh>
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
                        return (
                          <tr key={`${row.sourceFilename}-${idx}`}>
                            <td className="mono">{row.occurrenceDate || row.year || '—'}</td>
                            <td>{row.description}</td>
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
                            <td>{row.perilCause || row.regionPerilKey || '—'}</td>
                            <td
                              className="num"
                              style={{
                                fontWeight: hasOverride ? 400 : 600,
                                textDecoration: hasOverride ? 'line-through' : 'none',
                                color: hasOverride ? 'var(--text-muted)' : undefined,
                              }}
                            >
                              {fmtMoneyM(row.amountM, 2)}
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
                            <td style={{ fontSize: 11, color: 'var(--text-muted)' }}>{row.sourceFilename}</td>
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
              Auto-extracted from submission documents when present, or edit Policy Count, Premium, and TIV by calendar year.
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
            <table className="compact-table">
              <thead>
                <tr>
                  <SortableTh column="year" sort={exposureSort} onSort={onExposureSort}>Year</SortableTh>
                  <SortableTh column="policies" sort={exposureSort} onSort={onExposureSort} className="num">Policy Count</SortableTh>
                  <SortableTh column="premium" sort={exposureSort} onSort={onExposureSort} className="num">Premium ($M)</SortableTh>
                  <SortableTh column="tiv" sort={exposureSort} onSort={onExposureSort} className="num">TIV ($M)</SortableTh>
                  <SortableTh column="custom" sort={exposureSort} onSort={onExposureSort} className="num">Custom Factor</SortableTh>
                  <SortableTh column="derived" sort={exposureSort} onSort={onExposureSort} className="num">Derived Factor</SortableTh>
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
                        <input
                          type="number"
                          aria-label={`Exposure year row ${idx + 1}`}
                          value={row.year}
                          onChange={(e) => handleExposureFieldChange(idx, 'year', e.target.value)}
                          style={{ width: 68 }}
                        />
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          step="1"
                          min="0"
                          aria-label={`Policy count for ${row.year}`}
                          placeholder="—"
                          value={row.policyCount ?? ''}
                          onChange={(e) => handleExposureFieldChange(idx, 'policyCount', e.target.value)}
                          style={{ width: 92, textAlign: 'right' }}
                        />
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          step="0.1"
                          min="0"
                          aria-label={`Premium for ${row.year}`}
                          placeholder="—"
                          value={row.premiumM ?? ''}
                          onChange={(e) => handleExposureFieldChange(idx, 'premiumM', e.target.value)}
                          style={{ width: 88, textAlign: 'right' }}
                        />
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          step="1"
                          min="0"
                          aria-label={`TIV for ${row.year}`}
                          placeholder="—"
                          value={row.tivM ?? ''}
                          onChange={(e) => handleExposureFieldChange(idx, 'tivM', e.target.value)}
                          style={{ width: 96, textAlign: 'right' }}
                        />
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          step="0.01"
                          min="0.01"
                          aria-label={`Custom factor for ${row.year}`}
                          placeholder="—"
                          value={row.customFactor ?? ''}
                          onChange={(e) => handleExposureFieldChange(idx, 'customFactor', e.target.value)}
                          style={{ width: 76, textAlign: 'right' }}
                        />
                      </td>
                      <td className="num mono" style={{ fontWeight: 600, color: factor ? 'var(--accent)' : 'var(--text-muted)' }}>
                        {factor != null ? `${factor.toFixed(3)}×` : '1.000×'}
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
              {useExtractedHistory && extractedClaims.length > 0
                ? `Client Loss Run (${extractedClaims.length} rows · ${startYear}–${endYear})`
                : `Benchmark ${startYear}–${endYear}`}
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
            {useExtractedHistory && (
              <button
                type="button"
                className="btn btn-ghost"
                onClick={handleUseBenchmark}
              >
                Use Benchmark
              </button>
            )}
            <button type="button" className="btn" onClick={() => burnMut.mutate(undefined)}>
              Run Burn Cost
            </button>
          </div>
        </div>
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
                <div className="kpi-val">{fmtMoneyM(bc.modelledElM ?? 0, 2)}</div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Credibility Blended EL</div>
                <div className="kpi-val" style={{ color: 'var(--accent)' }}>
                  {fmtMoneyM(bc.credibilityBlendedElM ?? 0, 2)}
                </div>
              </div>
              <div className="kpi">
                <div className="kpi-label">Rec Technical ROL</div>
                <div className="kpi-val" style={{ color: 'var(--positive)' }}>
                  {fmtPct(bc.recommendedTechnicalRolPct ?? 0, 2)}
                </div>
              </div>
            </div>
            {Array.isArray(bc.yearlyRows) && bc.yearlyRows.length > 0 && (
              <div className="table-wrap" style={{ maxHeight: 220, overflowY: 'auto' }}>
                <table className="compact-table">
                  <thead>
                    <tr>
                      <SortableTh column="year" sort={burnSort} onSort={onBurnSort}>Year</SortableTh>
                      <SortableTh column="events" sort={burnSort} onSort={onBurnSort} className="num">Events</SortableTh>
                      <SortableTh column="factor" sort={burnSort} onSort={onBurnSort} className="num">Exp Factor</SortableTh>
                      <SortableTh column="raw" sort={burnSort} onSort={onBurnSort} className="num">Raw GU ($M)</SortableTh>
                      <SortableTh column="trended" sort={burnSort} onSort={onBurnSort} className="num">Trended GU ($M)</SortableTh>
                      <SortableTh column="ceded" sort={burnSort} onSort={onBurnSort} className="num">Ceded ($M)</SortableTh>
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

      {/* 4. Deal Claims Ledger */}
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
            onChange={(e) => setClaimNo(e.target.value)}
            placeholder="Claim No"
            style={{ width: 120 }}
          />
          <input
            value={claimEvent}
            onChange={(e) => setClaimEvent(e.target.value)}
            placeholder="Event Name"
            style={{ width: 180 }}
          />
          <input
            type="number"
            value={claimLoss}
            onChange={(e) => setClaimLoss(Number(e.target.value))}
            style={{ width: 90 }}
          />
          <button type="button" className="btn btn-ghost" onClick={() => addClaimMut.mutate()}>
            + Log Claim Advice
          </button>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <SortableTh column="claim" sort={claimSort} onSort={onClaimSort}>Claim No</SortableTh>
                <SortableTh column="event" sort={claimSort} onSort={onClaimSort}>Event</SortableTh>
                <SortableTh column="peril" sort={claimSort} onSort={onClaimSort}>Region-Peril</SortableTh>
                <SortableTh column="version" sort={claimSort} onSort={onClaimSort}>Version</SortableTh>
                <SortableTh column="status" sort={claimSort} onSort={onClaimSort}>Status</SortableTh>
                <SortableTh column="loss" sort={claimSort} onSort={onClaimSort} className="num">Ground-Up ($M)</SortableTh>
              </tr>
            </thead>
            <tbody>
              {(claimsQ.data?.length ?? 0) === 0 ? (
                <tr>
                  <td colSpan={6} className="empty-cell">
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
                    case 'peril':
                      return c.regionPerilKey;
                    case 'version':
                      return c.currentVersion;
                    case 'status':
                      return c.latestStatus;
                    case 'loss':
                      return c.latestGroundUpLoss;
                    default:
                      return null;
                  }
                }).map((c) => (
                  <tr key={c.claimId}>
                    <td style={{ fontFamily: 'var(--mono)' }}>{c.claimNo}</td>
                    <td>{c.eventName}</td>
                    <td>{c.regionPerilKey}</td>
                    <td>v{c.currentVersion}</td>
                    <td>
                      <span className={`badge status-${String(c.latestStatus).toLowerCase()}`}>
                        {c.latestStatus}
                      </span>
                    </td>
                    <td className="num">{fmtMoneyM(c.latestGroundUpLoss, 2)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        {evalClaimsMut.data && (
          <div style={{ marginTop: 10, color: 'var(--teal)', fontSize: 12 }}>
            Live Claims Evaluated: Ground-Up {fmtMoneyM(evalClaimsMut.data.totalGroundUp, 2)} → Ceded Recovery{' '}
            {fmtMoneyM(evalClaimsMut.data.totalCeded, 2)} · RIP Due {fmtMoneyM(evalClaimsMut.data.totalRipDue, 2)}
          </div>
        )}
      </div>
    </div>
  );
}
