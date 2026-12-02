import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import {
  intakeApi,
  type ExtractedClaimRow,
  type IntakeClaimsPullResponse,
} from '../api/intake';
import { fmtMoneyM, fmtPct } from '../utils/format';

export interface BurnAndClaimsProgramme {
  programmeId: string;
  cedentName: string;
  programmeName?: string;
  regionPerils: string[];
  currency?: string;
}

export function BurnAndClaims({ programme }: { programme: BurnAndClaimsProgramme }) {
  const qc = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [trend, setTrend] = useState(0.035);
  const [credWeight, setCredWeight] = useState(0.3);
  const [useExtractedHistory, setUseExtractedHistory] = useState(false);

  const [claimNo, setClaimNo] = useState('CLM-2027-001');
  const [claimEvent, setClaimEvent] = useState('Hurricane Delta (FL)');
  const [claimLoss, setClaimLoss] = useState(118);

  const [pullResult, setPullResult] = useState<IntakeClaimsPullResponse | null>(null);
  const [importNotice, setImportNotice] = useState<string | null>(null);

  const defaultRp = programme.regionPerils[0] ?? 'US-FL-WS';

  const toCustomHistory = (rows: ExtractedClaimRow[]) =>
    rows
      .filter((r) => r.amountM > 0)
      .map((r, idx) => {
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
          ldf: 1.0,
        };
      });

  const burnMut = useMutation({
    mutationFn: (overrideCustomRows?: ExtractedClaimRow[]) => {
      const sourceRows = overrideCustomRows ?? (useExtractedHistory ? pullResult?.claims ?? [] : []);
      const customOwnHistory = sourceRows.length > 0 ? toCustomHistory(sourceRows) : undefined;
      const years = customOwnHistory?.map((r) => r.year) ?? [];
      // Scope client loss runs strictly to the years they actually cover (never pad with zero years).
      const startYear = years.length > 0 ? Math.min(...years) : 1990;
      const endYear = years.length > 0 ? Math.max(...years) : 2025;
      return postJson<Record<string, any>>('/api/burn-cost/evaluate', {
        programmeId: programme.programmeId,
        startYear,
        endYear,
        annualSeverityTrend: trend,
        credibilityWeightBurn: credWeight,
        ...(customOwnHistory ? { customOwnHistory } : {}),
      });
    },
  });

  const claimsQ = useQuery({
    queryKey: ['claims', programme.programmeId],
    queryFn: () => fetchJson<any[]>(`/api/claims?programmeId=${encodeURIComponent(programme.programmeId)}`),
  });

  const pullClaimsMut = useMutation({
    mutationFn: () =>
      intakeApi.pullClaims({
        programmeId: programme.programmeId,
      }),
    onSuccess: (res) => {
      setPullResult(res);
      setImportNotice(null);
    },
  });

  const uploadClaimsMut = useMutation({
    mutationFn: (file: File) => intakeApi.extractClaimsFile(file, programme.programmeId),
    onSuccess: (res) => {
      setPullResult(res);
      setImportNotice(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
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
      const claimsPayload = rows.map((r) => {
        const yr = r.year ?? (r.occurrenceDate ? Number(r.occurrenceDate.slice(0, 4)) : 2024);
        const safeYr = Number.isFinite(yr) && yr >= 1900 && yr <= 2100 ? yr : 2024;
        const occ = r.occurrenceDate
          ? `${r.occurrenceDate.slice(0, 10)}T12:00:00Z`
          : `${safeYr}-09-01T12:00:00Z`;
        return {
          claimNo: r.claimNo || stableClaimKey(r, safeYr),
          programmeId: programme.programmeId,
          eventName: r.description,
          occurrenceDatetime: occ,
          regionPerilKey: r.regionPerilKey || defaultRp,
          groundUpLoss: r.amountM,
          status: r.status || 'ESTIMATE',
          currency: r.currency || programme.currency || 'USD',
          note: `Extracted from ${r.sourceFilename}${r.perilCause ? ` (${r.perilCause})` : ''}`,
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
    burnMut.mutate(undefined);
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
    importExtractedMut.error;

  return (
    <div data-testid={`burn-claims-${programme.programmeId}`}>
      {activeError && (
        <div className="error-banner">{String((activeError as Error).message)}</div>
      )}
      {importNotice && <div className="success-banner">{importNotice}</div>}

      {/* 1. Submission Claims & Client Loss Upload */}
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
              Pull claims from ingested submission documents for {programme.cedentName}, or upload a client loss run (Excel / PDF / CSV).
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
                      ? `${doc.claimsCount} row${doc.claimsCount === 1 ? '' : 's'}`
                      : doc.status === 'FAILED'
                        ? 'Failed'
                        : 'No claims found'}
                  </span>
                ))}
              </div>
            )}

            {extractedClaims.length > 0 && (
              <>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setUseExtractedHistory(true);
                      burnMut.mutate(extractedClaims);
                    }}
                    disabled={burnMut.isPending}
                  >
                    Trend &amp; Push Through Deal Layers ({extractedClaims.length} rows)
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => importExtractedMut.mutate(extractedClaims)}
                    disabled={importExtractedMut.isPending}
                  >
                    {importExtractedMut.isPending ? 'Importing…' : 'Import to Claims Ledger'}
                  </button>
                </div>
                <div className="table-wrap">
                  <table className="compact-table">
                    <thead>
                      <tr>
                        <th>Date / Year</th>
                        <th>Description</th>
                        <th>Peril / Cause</th>
                        <th className="num">Amount ($M)</th>
                        <th>Source</th>
                      </tr>
                    </thead>
                    <tbody>
                      {extractedClaims.map((row, idx) => (
                        <tr key={`${row.sourceFilename}-${idx}`}>
                          <td className="mono">{row.occurrenceDate || row.year || '—'}</td>
                          <td>{row.description}</td>
                          <td>{row.perilCause || row.regionPerilKey || '—'}</td>
                          <td className="num" style={{ fontWeight: 600 }}>
                            {fmtMoneyM(row.amountM, 2)}
                          </td>
                          <td style={{ fontSize: 11, color: 'var(--text-muted)' }}>{row.sourceFilename}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        )}
      </div>

      {/* 2. As-If Burning Cost pushed through this deal's layer structure */}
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
                ? `Client Loss Run (${extractedClaims.length} rows)`
                : 'Benchmark 1990–2025'}
            </span>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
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
                onClick={() => {
                  setUseExtractedHistory(false);
                  burnMut.mutate([]);
                }}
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
          <div className="grid-kpi" style={{ marginBottom: 0 }}>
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
        )}
      </div>

      {/* 3. Deal Claims Ledger */}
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
                <th>Claim No</th>
                <th>Event</th>
                <th>Region-Peril</th>
                <th>Version</th>
                <th>Status</th>
                <th className="num">Ground-Up ($M)</th>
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
                claimsQ.data?.map((c) => (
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
