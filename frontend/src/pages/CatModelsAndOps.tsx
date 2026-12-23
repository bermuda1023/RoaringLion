import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { CatModelingMethodology } from '../components/CatModelingMethodology';
import { CatModelRecipeWorkbench } from '../components/CatModelRecipeCard';
import { MasterCatalogCard } from '../components/MasterCatalogCard';
import { SortableTh } from '../components/SortableTh';
import type { ProgrammeDeal } from '../types/contracts';
import { fmtMoneyM, fmtPct, fmtRatioPct } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

const CANONICAL_EDM_BY_PROGRAMME: Record<string, string> = {
  'prog-farmers-us-27': 'EDM_FARMERS_2027_Q1',
  'prog-farmers-us-26': 'EDM_FARMERS_2026_Q1',
  'prog-pacific-eq-27': 'EDM_PACIFIC_EQ_2027',
};

export function resolveEdmDatabaseName(
  programmeId: string,
  eeProgrammes?: { programmeId?: string; edmDatabaseName?: string }[],
  existingJobs?: { programmeId?: string; edmDatabaseName?: string }[],
): string {
  const fromEe = eeProgrammes?.find((p) => p.programmeId === programmeId && p.edmDatabaseName)?.edmDatabaseName;
  if (fromEe) return fromEe;
  const fromJobs = existingJobs?.find((j) => j.programmeId === programmeId && j.edmDatabaseName)?.edmDatabaseName;
  if (fromJobs) return fromJobs;
  if (CANONICAL_EDM_BY_PROGRAMME[programmeId]) return CANONICAL_EDM_BY_PROGRAMME[programmeId];
  return '';
}

export function CatModelsAndOps({
  programmes = [],
  selectedProgId = '',
  onSelectProgramme,
  onOpenStructure,
  onOpenExposure,
  subView,
  onSubViewChange,
}: {
  programmes?: ProgrammeDeal[];
  selectedProgId?: string;
  onSelectProgramme?: (id: string) => void;
  onOpenStructure?: (id: string) => void;
  onOpenExposure?: (id: string) => void;
  subView?: 'workbench' | 'method' | null;
  onSubViewChange?: (next: 'workbench' | 'method') => void;
} = {}) {
  const qc = useQueryClient();
  const [localSubTab, setLocalSubTab] = useState<'workbench' | 'method'>(subView === 'method' ? 'method' : 'workbench');
  const activeSubTab: 'workbench' | 'method' = subView === 'method' || subView === 'workbench' ? subView : localSubTab;
  const setSubTab = (next: 'workbench' | 'method') => {
    setLocalSubTab(next);
    onSubViewChange?.(next);
  };
  const [vendor, setVendor] = useState('RMS');
  const [synthRp, setSynthRp] = useState('US-CA-WF');
  const [slipText, setSlipText] = useState('');
  const [jobSort, setJobSort] = useState<TableSort | null>(null);
  const [eeSort, setEeSort] = useState<TableSort | null>(null);
  const [invSort, setInvSort] = useState<TableSort | null>(null);
  const onJobSort = (column: string) => setJobSort((current) => toggleSort(current, column));
  const onEeSort = (column: string) => setEeSort((current) => toggleSort(current, column));
  const onInvSort = (column: string) => setInvSort((current) => toggleSort(current, column));

  const jobsQ = useQuery({ queryKey: ['modelRuns'], queryFn: () => fetchJson<any[]>('/api/model-runs') });
  const eeQ = useQuery({ queryKey: ['eeProgs'], queryFn: () => fetchJson<any[]>('/api/integrations/exposure-eclipse/programmes') });
  const invQ = useQuery({ queryKey: ['investors'], queryFn: () => fetchJson<any[]>('/api/fund-ops/investors') });
  const marksQ = useQuery({ queryKey: ['marks'], queryFn: () => fetchJson<any[]>('/api/market-marks') });
  const jobs = sortBy(jobsQ.data ?? [], jobSort, (j, column) => {
    switch (column) {
      case 'job':
        return j.jobId;
      case 'vendor':
        return `${j.vendor} ${j.modelVersion}`;
      case 'edm':
        return j.edmDatabaseName;
      case 'status':
        return `${j.status} (${j.mode})`;
      case 'simset':
        return j.simSetId;
      default:
        return null;
    }
  });
  const exposures = sortBy(eeQ.data ?? [], eeSort, (p, column) => {
    switch (column) {
      case 'cedent':
        return p.cedentName;
      case 'edm':
        return p.edmDatabaseName;
      case 'tiv':
        return p.totalTivM;
      case 'breakdown':
        return Object.entries(p.granularTivM).map(([k, v]) => `${k}: ${fmtMoneyM(Number(v), 0)}`).join(' · ');
      default:
        return null;
    }
  });
  const investors = sortBy(invQ.data ?? [], invSort, (inv, column) => {
    switch (column) {
      case 'series':
        return inv.seriesId;
      case 'investor':
        return inv.investorName;
      case 'class':
        return inv.shareClass;
      case 'nav':
        return inv.navM;
      case 'pocket':
        return inv.trappedSidePocketM;
      default:
        return null;
    }
  });

  const resolvedEdmName = resolveEdmDatabaseName(selectedProgId, eeQ.data, jobsQ.data);

  const runModelMut = useMutation({
    mutationFn: () =>
      postJson('/api/model-runs', {
        vendor,
        programmeId: selectedProgId,
        edmDatabaseName: resolvedEdmName,
        numTrials: 25000,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['modelRuns'] });
      qc.invalidateQueries({ queryKey: ['simSets'] });
      qc.invalidateQueries({ queryKey: ['exposureDetail', selectedProgId] });
      qc.invalidateQueries({ queryKey: ['dossier', selectedProgId] });
    },
  });

  const synthMut = useMutation({
    mutationFn: () =>
      postJson<any>('/api/synthetic/generate', {
        name: `${synthRp} Synthetic Freq-Sev`,
        regionPerilKey: synthRp,
        numTrials: 20000,
        meanFrequency: 2.0,
        severityDist: 'LOGNORMAL',
        paramMu: 18,
        paramSigma: 24,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['simSets'] }),
  });

  const slipMut = useMutation({
    mutationFn: () => postJson<any>('/api/intake/parse-slip', { rawText: slipText }),
  });

  return (
    <>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          marginBottom: 12,
          flexWrap: 'wrap',
        }}
      >
        <div className="tabs" role="tablist" aria-label="Cat Modeling sections" style={{ marginBottom: 0 }}>
          <button
            type="button"
            role="tab"
            aria-selected={activeSubTab === 'workbench'}
            className={`tab${activeSubTab === 'workbench' ? ' active' : ''}`}
            onClick={() => setSubTab('workbench')}
            data-testid="cat-modeling-tab-workbench"
          >
            Workbench
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeSubTab === 'method'}
            className={`tab${activeSubTab === 'method' ? ' active' : ''}`}
            onClick={() => setSubTab('method')}
            data-testid="cat-modeling-tab-method"
          >
            Method
          </button>
        </div>
        <button
          type="button"
          className={`method-side${activeSubTab === 'method' ? ' active' : ''}`}
          onClick={() => setSubTab(activeSubTab === 'method' ? 'workbench' : 'method')}
        >
          {activeSubTab === 'method' ? '← Back to Workbench' : 'Method'}
        </button>
      </div>

      {activeSubTab === 'method' ? (
        <CatModelingMethodology />
      ) : (
        <>
          <CatModelRecipeWorkbench
            programmes={programmes}
            selectedProgId={selectedProgId}
            onSelectProgramme={onSelectProgramme}
          />

          <MasterCatalogCard />

      <div className="grid-2">
        <div className="card">
          <div className="card-title">
            <span>Cat Model Orchestrator</span>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              {programmes.length > 0 && onSelectProgramme && (
                <select
                  value={selectedProgId}
                  onChange={(e) => {
                    if (e.target.value) onSelectProgramme(e.target.value);
                  }}
                  aria-label="Target programme for cat model run"
                  style={{ maxWidth: 220 }}
                >
                  <option value="">Select a programme</option>
                  {programmes.map((p) => (
                    <option key={p.programmeId} value={p.programmeId}>
                      {p.cedentName} — {p.programmeName}
                    </option>
                  ))}
                </select>
              )}
              <select value={vendor} onChange={(e) => setVendor(e.target.value)}>
                <option value="RMS">Moody&apos;s RMS IRP</option>
                <option value="AIR">Verisk AIR Touchstone</option>
                <option value="KCC">KCC RiskInsight</option>
                <option value="OASIS">Oasis LMF</option>
              </select>
              <button className="btn" onClick={() => runModelMut.mutate()} disabled={!selectedProgId || !resolvedEdmName}>
                Trigger API Run
              </button>
              <select
                aria-label="Synthetic generator region-peril"
                value={synthRp}
                onChange={(e) => setSynthRp(e.target.value)}
                style={{ width: 112 }}
              >
                {['US-CA-WF', 'US-FL-WS', 'US-MW-CS', 'US-CA-EQ', 'EU-DE-WS', 'JP-KANTO-EQ'].map((rp) => (
                  <option key={rp} value={rp}>{rp}</option>
                ))}
              </select>
              <button className="btn btn-ghost" onClick={() => synthMut.mutate()}>
                + Synthetic Freq-Sev
              </button>
              {onOpenStructure && (
                <button className="btn btn-ghost" onClick={() => onOpenStructure(selectedProgId)} disabled={!selectedProgId}>
                  Structure →
                </button>
              )}
              {onOpenExposure && (
                <button className="btn btn-ghost" onClick={() => onOpenExposure(selectedProgId)} disabled={!selectedProgId}>
                  Exposure &amp; Map →
                </button>
              )}
            </div>
          </div>
          <div className="table-wrap"><table>
            <thead>
              <tr>
                <SortableTh column="job" sort={jobSort} onSort={onJobSort}>Job ID</SortableTh>
                <SortableTh column="vendor" sort={jobSort} onSort={onJobSort}>Vendor</SortableTh>
                <SortableTh column="edm" sort={jobSort} onSort={onJobSort}>EDM</SortableTh>
                <SortableTh column="status" sort={jobSort} onSort={onJobSort}>Status</SortableTh>
                <SortableTh column="simset" sort={jobSort} onSort={onJobSort}>Output SimSet</SortableTh>
              </tr>
            </thead>
            <tbody>
              {jobsQ.data?.length === 0 && (
                <tr>
                  <td colSpan={5} className="empty-cell">
                    No model runs yet. Trigger an API run to queue one.
                  </td>
                </tr>
              )}
              {jobs.map((j) => (
                <tr key={j.jobId}>
                  <td style={{ fontFamily: 'var(--mono)' }}>{j.jobId}</td>
                  <td>{j.vendor} {j.modelVersion}</td>
                  <td>{j.edmDatabaseName}</td>
                  <td><span className="pass">{j.status}</span> ({j.mode})</td>
                  <td style={{ fontFamily: 'var(--mono)', color: 'var(--teal)' }}>{j.simSetId}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </div>

        <div className="card">
          <div className="card-title">
            <span>ExposureEclipse Bridge</span>
          </div>
          <div className="table-wrap"><table>
            <thead>
              <tr>
                <SortableTh column="cedent" sort={eeSort} onSort={onEeSort}>Cedent</SortableTh>
                <SortableTh column="edm" sort={eeSort} onSort={onEeSort}>EDM Database</SortableTh>
                <SortableTh column="tiv" sort={eeSort} onSort={onEeSort} className="num">Total TIV ($M)</SortableTh>
                <SortableTh column="breakdown" sort={eeSort} onSort={onEeSort}>Granular TIV Breakdown</SortableTh>
              </tr>
            </thead>
            <tbody>
              {exposures.map((p) => (
                <tr key={p.programmeId}>
                  <td style={{ fontWeight: 600 }}>{p.cedentName}</td>
                  <td style={{ fontFamily: 'var(--mono)', fontSize: 11 }}>{p.edmDatabaseName}</td>
                  <td className="num">{fmtMoneyM(p.totalTivM, 0)}</td>
                  <td className="wrap" style={{ fontSize: 11, color: 'var(--accent-soft)' }}>
                    {Object.entries(p.granularTivM).map(([k, v]) => `${k}: ${fmtMoneyM(Number(v), 0)}`).join(' · ')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-title">
            <span>Fund Operations · NAV & Side Pockets</span>
          </div>
          <div className="table-wrap"><table>
            <thead>
              <tr>
                <SortableTh column="series" sort={invSort} onSort={onInvSort}>Series</SortableTh>
                <SortableTh column="investor" sort={invSort} onSort={onInvSort}>Investor</SortableTh>
                <SortableTh column="class" sort={invSort} onSort={onInvSort}>Class</SortableTh>
                <SortableTh column="nav" sort={invSort} onSort={onInvSort} className="num">NAV ($M)</SortableTh>
                <SortableTh column="pocket" sort={invSort} onSort={onInvSort} className="num">Side Pocket</SortableTh>
              </tr>
            </thead>
            <tbody>
              {investors.map((inv) => (
                <tr key={inv.seriesId}>
                  <td style={{ fontFamily: 'var(--mono)' }}>{inv.seriesId}</td>
                  <td>{inv.investorName}</td>
                  <td><span className="badge">{inv.shareClass}</span></td>
                  <td className="num">{fmtMoneyM(inv.navM, 1)}</td>
                  <td className="num">{fmtMoneyM(inv.trappedSidePocketM, 1)}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
          <div style={{ marginTop: 10, fontSize: 11, color: 'var(--text-muted)' }}>
            Market Marks: {marksQ.data?.map((m) => `${m.name} (${fmtPct(m.indicativeSpreadPct, 2)})`).join(' | ')}
          </div>
        </div>

        <div className="card">
          <div className="card-title">
            <span>Slip Intake</span>
            <button className="btn" disabled={!slipText.trim() || slipMut.isPending} onClick={() => slipMut.mutate()}>
              Extract Draft Terms
            </button>
          </div>
          <textarea
            value={slipText}
            autoComplete="off"
            placeholder="Paste slip wording"
            onChange={(e) => setSlipText(e.target.value)}
            rows={3}
            style={{ width: '100%', background: 'var(--surface-sunken)', color: 'var(--text)', border: '1px solid var(--border-strong)', borderRadius: 6, padding: 8, fontSize: 12 }}
          />
          {slipMut.data && (
            <div style={{ marginTop: 8, padding: 8, background: 'var(--surface-sunken)', borderRadius: 6, fontSize: 12, color: 'var(--teal)' }}>
              Extracted Draft: <strong>{slipMut.data.cedentName}</strong> · {fmtMoneyM(slipMut.data.limitM, 1)} xs {fmtMoneyM(slipMut.data.attachmentM, 1)} · ROL {fmtRatioPct(slipMut.data.rol, 1)} · {slipMut.data.hoursClause}h · {slipMut.data.regionPerils.join(', ')}
            </div>
          )}
        </div>
      </div>
        </>
      )}
    </>
  );
}
