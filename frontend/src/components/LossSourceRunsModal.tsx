import { useEffect, useMemo, useRef, useState } from 'react';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

export type FinancialPerspectiveChoice =
  | 'NetOfPreCATLoss'
  | 'GrossLoss'
  | 'PostCATNetLoss'
  | 'GroundUpLoss'
  | 'TreatyLoss100Participation';

export const FINANCIAL_PERSPECTIVE_OPTIONS: { value: FinancialPerspectiveChoice; label: string }[] = [
  { value: 'NetOfPreCATLoss', label: 'NetOfPreCATLoss' },
  { value: 'GrossLoss', label: 'GrossLoss' },
  { value: 'PostCATNetLoss', label: 'PostCATNetLoss' },
  { value: 'GroundUpLoss', label: 'GroundUpLoss' },
  { value: 'TreatyLoss100Participation', label: 'TreatyLoss100Participation' },
];

export interface DealModelRunOption {
  runKey: string;
  jobId: string;
  vendor: string;
  engineLabel: string;
  modelVersion: string;
  edmDatabaseName: string;
  portfolioName: string;
  perils: string[];
  settingsSummary: string[];
  rpxFilename: string | null;
  status: string; // completed | running | queued | failed
  simSetId: string | null;
  hasExposure: boolean;
}

export interface LossSourceRunsSelection {
  selectedRunKeys: string[];
  perspectiveByRun: Record<string, FinancialPerspectiveChoice>;
  groupingByRun: Record<string, string>;
}

export interface LossSourceRunsModalProps {
  open: boolean;
  programmeLabel: string;
  runs: DealModelRunOption[];
  initialSelectedKeys: string[];
  initialPerspectiveByRun: Record<string, FinancialPerspectiveChoice>;
  initialGroupingByRun: Record<string, string>;
  onApply: (next: LossSourceRunsSelection) => void;
  onClose: () => void;
}

type ColKey = 'use' | 'status' | 'vendor' | 'database' | 'portfolio' | 'perils' | 'rpx' | 'perspective' | 'grouping';

const DEFAULT_COL_WIDTHS: Record<ColKey, number> = {
  use: 40,
  status: 88,
  vendor: 74,
  database: 155,
  portfolio: 120,
  perils: 110,
  rpx: 135,
  perspective: 150,
  grouping: 145,
};

const PERIL_ORDER = ['WS', 'EQ', 'SCS', 'WF', 'WT', 'FL', 'TR'];

/** Collapse raw peril or region-peril codes (e.g. `US-FL-WS`, `US-MW-CS`) into deduplicated peril acronyms. */
function normalizePerilAcronyms(rawPerils: string[]): string[] {
  const found = new Set<string>();
  for (const raw of rawPerils) {
    const clean = String(raw || '').trim().toUpperCase();
    if (!clean) continue;
    const token = clean.includes('-') ? clean.split('-').pop() || '' : clean;
    if (token === 'CY' || token === 'CYBER') continue;
    if (token === 'WS' || token === 'HU' || token === 'TC' || token === 'WIND') found.add('WS');
    else if (token === 'EQ' || token === 'EARTHQUAKE') found.add('EQ');
    else if (token === 'CS' || token === 'SCS' || token === 'ST') found.add('SCS');
    else if (token === 'WF' || token === 'FR' || token === 'WILDFIRE') found.add('WF');
    else if (token === 'WT' || token === 'WINTERSTORM' || token === 'FREEZE') found.add('WT');
    else if (token === 'FL' || token === 'FLOOD') found.add('FL');
    else if (token === 'TR' || token === 'TERRORISM') found.add('TR');
    else if (token.length <= 4) found.add(token);
  }
  return Array.from(found).sort((a, b) => {
    const ia = PERIL_ORDER.indexOf(a);
    const ib = PERIL_ORDER.indexOf(b);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return a.localeCompare(b);
  });
}

function isSelectable(run: DealModelRunOption): boolean {
  return String(run.status || '').toLowerCase() === 'completed' && Boolean(run.simSetId);
}

export function findOverlappingSameVendorRuns(selectedRuns: DealModelRunOption[]): string[] {
  const warnings: string[] = [];
  const seenMsg = new Set<string>();
  for (let i = 0; i < selectedRuns.length; i += 1) {
    for (let j = i + 1; j < selectedRuns.length; j += 1) {
      const a = selectedRuns[i];
      const b = selectedRuns[j];
      const vA = String(a.vendor || '').trim().toUpperCase();
      const vB = String(b.vendor || '').trim().toUpperCase();
      if (!vA || vA !== vB) continue;
      const pA = String(a.portfolioName || a.edmDatabaseName || '').trim().toUpperCase();
      const pB = String(b.portfolioName || b.edmDatabaseName || '').trim().toUpperCase();
      const dbA = String(a.edmDatabaseName || '').trim().toUpperCase();
      const dbB = String(b.edmDatabaseName || '').trim().toUpperCase();
      const allPortA = !pA || pA === 'ALL PORTFOLIOS';
      const allPortB = !pB || pB === 'ALL PORTFOLIOS';
      const samePortfolio =
        (pA && pA === pB) ||
        (allPortA && allPortB && (!dbA || !dbB || dbA === dbB)) ||
        ((allPortA || allPortB) && dbA && dbA === dbB);
      if (!samePortfolio) continue;
      const perA = normalizePerilAcronyms(a.perils);
      const perB = normalizePerilAcronyms(b.perils);
      const hasAllA = perA.length === 0 || perA.includes('ALL');
      const hasAllB = perB.length === 0 || perB.includes('ALL');
      const sharedPerils = hasAllA
        ? (hasAllB ? ['ALL'] : perB)
        : hasAllB
          ? perA
          : perA.filter((p) => perB.includes(p));
      if (sharedPerils.length === 0) continue;
      const portLabel = (!allPortA ? a.portfolioName : b.portfolioName) || a.edmDatabaseName || 'All Portfolios';
      const msg = `${vA} · ${portLabel} · ${sharedPerils.join('/')}`;
      if (!seenMsg.has(msg)) {
        seenMsg.add(msg);
        warnings.push(msg);
      }
    }
  }
  return warnings;
}

export function LossSourceRunsModal({
  open,
  programmeLabel,
  runs,
  initialSelectedKeys,
  initialPerspectiveByRun,
  initialGroupingByRun,
  onApply,
  onClose,
}: LossSourceRunsModalProps) {
  const [vendorFilter, setVendorFilter] = useState<'ALL' | 'RMS' | 'AIR'>('ALL');
  const [statusFilter, setStatusFilter] = useState<'ALL' | 'COMPLETED' | 'IN_PROGRESS'>('ALL');
  const [selectedKeys, setSelectedKeys] = useState<string[]>(initialSelectedKeys);
  const [perspectiveByRun, setPerspectiveByRun] = useState<Record<string, FinancialPerspectiveChoice>>(
    initialPerspectiveByRun,
  );
  const [groupingByRun, setGroupingByRun] = useState<Record<string, string>>(initialGroupingByRun);
  const [sort, setSort] = useState<TableSort | null>(null);
  const [colWidths, setColWidths] = useState<Record<ColKey, number>>(DEFAULT_COL_WIDTHS);
  const resizeRef = useRef<{ col: ColKey; startX: number; startW: number } | null>(null);

  useEffect(() => {
    if (!open) return;
    setSelectedKeys(initialSelectedKeys);
    setPerspectiveByRun(initialPerspectiveByRun);
    setGroupingByRun(initialGroupingByRun);
  }, [open, initialSelectedKeys, initialPerspectiveByRun, initialGroupingByRun]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  useEffect(() => {
    const onMove = (e: MouseEvent) => {
      const drag = resizeRef.current;
      if (!drag) return;
      const nextW = Math.max(60, drag.startW + (e.clientX - drag.startX));
      setColWidths((prev) => ({ ...prev, [drag.col]: nextW }));
    };
    const onUp = () => {
      resizeRef.current = null;
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
  }, []);

  const startResize = (col: ColKey, e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    resizeRef.current = { col, startX: e.clientX, startW: colWidths[col] };
  };

  const filteredRuns = useMemo(() => {
    return runs.filter((r) => {
      if (vendorFilter !== 'ALL' && r.vendor !== vendorFilter) return false;
      const done = isSelectable(r);
      if (statusFilter === 'COMPLETED' && !done) return false;
      if (statusFilter === 'IN_PROGRESS' && done) return false;
      return true;
    });
  }, [runs, vendorFilter, statusFilter]);

  const sortedRuns = useMemo(() => {
    return sortBy(filteredRuns, sort, (r, col) => {
      switch (col) {
        case 'status':
          return r.status;
        case 'vendor':
          return r.vendor;
        case 'database':
          return r.edmDatabaseName;
        case 'portfolio':
          return r.portfolioName;
        case 'perils':
          return normalizePerilAcronyms(r.perils).join(',');
        case 'rpx':
          return r.rpxFilename ?? '';
        case 'perspective':
          return perspectiveByRun[r.runKey] ?? 'NetOfPreCATLoss';
        case 'grouping':
          return groupingByRun[r.runKey] ?? '';
        default:
          return null;
      }
    });
  }, [filteredRuns, sort, perspectiveByRun, groupingByRun]);

  if (!open) return null;

  const selectedSet = new Set(selectedKeys);
  const selectedRunObjs = runs.filter((r) => isSelectable(r) && selectedSet.has(r.runKey));
  const overlapWarnings = findOverlappingSameVendorRuns(selectedRunObjs);
  const finishedCount = runs.filter(isSelectable).length;
  const inProgressCount = runs.length - finishedCount;
  const onSort = (col: string) => setSort((cur) => toggleSort(cur, col));

  const toggleRun = (run: DealModelRunOption) => {
    if (!isSelectable(run)) return;
    setSelectedKeys((prev) =>
      prev.includes(run.runKey) ? prev.filter((k) => k !== run.runKey) : [...prev, run.runKey],
    );
  };

  const resizeHandleStyle: React.CSSProperties = {
    position: 'absolute',
    right: 0,
    top: 0,
    bottom: 0,
    width: 6,
    cursor: 'col-resize',
    userSelect: 'none',
  };

  return (
    <div
      role="presentation"
      onClick={onClose}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 40,
        background: 'rgba(12, 35, 64, 0.35)',
        display: 'flex',
        justifyContent: 'flex-end',
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="loss-source-runs-title"
        data-testid="loss-source-runs-drawer"
        onClick={(e) => e.stopPropagation()}
        style={{
          width: 'min(1060px, 100vw)',
          maxWidth: '100vw',
          height: '100%',
          boxSizing: 'border-box',
          background: 'var(--surface, #fff)',
          color: 'var(--text, #142033)',
          boxShadow: '-8px 0 24px rgba(12, 35, 64, 0.18)',
          display: 'flex',
          flexDirection: 'column',
          padding: 16,
          gap: 12,
          overflow: 'hidden',
        }}
      >
        {/* Header */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
          <div style={{ minWidth: 0 }}>
            <h3 id="loss-source-runs-title" style={{ margin: 0, fontSize: 16 }}>
              Loss Source · Model Runs &amp; Job Status
            </h3>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 2 }}>
              {programmeLabel} · <strong>{selectedKeys.length}</strong> selected ·{' '}
              <strong>{finishedCount}</strong> finished
              {inProgressCount > 0 ? (
                <>
                  {' '}
                  · <strong style={{ color: 'var(--warning)' }}>{inProgressCount} running / queued</strong>
                </>
              ) : null}
            </div>
          </div>
          <button type="button" className="btn btn-ghost" onClick={onClose} style={{ flexShrink: 0 }}>
            Close
          </button>
        </div>

        {/* Filter Bar */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {(['ALL', 'RMS', 'AIR'] as const).map((vf) => (
              <button
                key={vf}
                type="button"
                className="btn btn-ghost"
                style={{
                  padding: '3px 10px',
                  fontSize: 11.5,
                  borderColor: vendorFilter === vf ? 'var(--teal)' : undefined,
                  color: vendorFilter === vf ? 'var(--teal)' : undefined,
                  fontWeight: vendorFilter === vf ? 700 : 500,
                }}
                onClick={() => setVendorFilter(vf)}
              >
                {vf === 'ALL' ? 'All Vendors' : vf}
              </button>
            ))}
            {(['ALL', 'COMPLETED', 'IN_PROGRESS'] as const).map((sf) => (
              <button
                key={sf}
                type="button"
                className="btn btn-ghost"
                style={{
                  padding: '3px 10px',
                  fontSize: 11.5,
                  borderColor: statusFilter === sf ? 'var(--teal)' : undefined,
                  color: statusFilter === sf ? 'var(--teal)' : undefined,
                  fontWeight: statusFilter === sf ? 700 : 500,
                }}
                onClick={() => setStatusFilter(sf)}
              >
                {sf === 'ALL' ? 'All Jobs' : sf === 'COMPLETED' ? 'Finished' : 'Running / Queued'}
              </button>
            ))}
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Drag column edges to resize · click headers to sort
          </div>
        </div>

        {overlapWarnings.length > 0 && (
          <div
            role="alert"
            data-testid="loss-source-overlap-warning"
            style={{
              padding: '8px 12px',
              borderRadius: 6,
              fontSize: 11.5,
              lineHeight: 1.4,
              background: 'rgba(217, 119, 6, 0.10)',
              border: '1px solid var(--warning, #d97706)',
              color: 'var(--text)',
            }}
          >
            <strong style={{ color: 'var(--warning, #d97706)' }}>! Duplicate portfolio/peril selection:</strong>{' '}
            {overlapWarnings.join('; ')}. This combination is allowed and event losses for these runs will be{' '}
            <strong>summed additively</strong> — untick duplicates unless summing is intentional.
          </div>
        )}

        {/* Resizable & Sortable Table */}
        <div
          className="table-wrap"
          style={{
            flex: 1,
            overflow: 'auto',
            border: '1px solid var(--border)',
            borderRadius: 6,
          }}
        >
          <table className="dense-table" style={{ width: '100%', tableLayout: 'fixed', minWidth: 1020 }}>
            <colgroup>
              <col style={{ width: colWidths.use }} />
              <col style={{ width: colWidths.status }} />
              <col style={{ width: colWidths.vendor }} />
              <col style={{ width: colWidths.database }} />
              <col style={{ width: colWidths.portfolio }} />
              <col style={{ width: colWidths.perils }} />
              <col style={{ width: colWidths.rpx }} />
              <col style={{ width: colWidths.perspective }} />
              <col style={{ width: colWidths.grouping }} />
            </colgroup>
            <thead>
              <tr>
                <th>Use</th>
                <SortableTh column="status" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Status
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('status', e)} />
                </SortableTh>
                <SortableTh column="vendor" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Vendor
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('vendor', e)} />
                </SortableTh>
                <SortableTh column="database" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Database
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('database', e)} />
                </SortableTh>
                <SortableTh column="portfolio" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Portfolio
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('portfolio', e)} />
                </SortableTh>
                <SortableTh column="perils" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Perils
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('perils', e)} />
                </SortableTh>
                <SortableTh column="rpx" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Underlying (.rpx)
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('rpx', e)} />
                </SortableTh>
                <SortableTh column="perspective" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Financial Perspective
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('perspective', e)} />
                </SortableTh>
                <SortableTh column="grouping" sort={sort} onSort={onSort} style={{ position: 'relative' }}>
                  Custom Groupings
                  <span style={resizeHandleStyle} onMouseDown={(e) => startResize('grouping', e)} />
                </SortableTh>
              </tr>
            </thead>
            <tbody>
              {sortedRuns.length === 0 && (
                <tr>
                  <td colSpan={9} className="empty-cell">
                    No RMS or AIR model runs found for this deal yet. Launch a run on the Cat Modeling page.
                  </td>
                </tr>
              )}
              {sortedRuns.map((run) => {
                const selectable = isSelectable(run);
                const checked = selectable && selectedSet.has(run.runKey);
                const statusLower = String(run.status || '').toLowerCase();
                const currentPerspective: FinancialPerspectiveChoice =
                  perspectiveByRun[run.runKey] ?? 'NetOfPreCATLoss';
                const perilAcronyms = normalizePerilAcronyms(run.perils);

                return (
                  <tr
                    key={run.runKey}
                    style={{
                      opacity: selectable ? 1 : 0.72,
                      background: checked ? 'var(--surface-sunken)' : undefined,
                    }}
                  >
                    <td>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!selectable}
                        onChange={() => toggleRun(run)}
                        aria-label={`Select ${run.portfolioName || run.edmDatabaseName}`}
                        title={
                          selectable
                            ? 'Include this finished model run in the Loss Source node'
                            : `Cannot select while job status is "${run.status}"`
                        }
                      />
                    </td>
                    <td>
                      {statusLower === 'completed' ? (
                        <span className="pass" style={{ fontSize: 11, fontWeight: 600 }}>
                          Completed
                        </span>
                      ) : statusLower === 'failed' ? (
                        <span style={{ color: 'var(--negative)', fontSize: 11, fontWeight: 600 }}>Failed</span>
                      ) : (
                        <span
                          className="badge"
                          style={{
                            fontSize: 10.5,
                            background: 'var(--warning-bg, #fef3c7)',
                            color: 'var(--warning, #92400e)',
                            fontWeight: 600,
                          }}
                        >
                          {statusLower === 'running' ? 'Running…' : 'Queued'}
                        </span>
                      )}
                    </td>
                    <td>
                      <span className="badge" style={{ fontSize: 10, fontWeight: 700 }}>
                        {run.vendor}
                      </span>
                    </td>
                    <td
                      style={{
                        fontFamily: 'var(--mono)',
                        fontSize: 11,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                      title={run.edmDatabaseName}
                    >
                      {run.edmDatabaseName}
                    </td>
                    <td
                      style={{
                        fontWeight: 600,
                        fontSize: 11.5,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                      title={run.portfolioName || 'All Portfolios'}
                    >
                      {run.portfolioName && run.portfolioName !== run.edmDatabaseName
                        ? run.portfolioName
                        : 'All Portfolios'}
                    </td>
                    <td>
                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                        {perilAcronyms.length > 0 ? (
                          perilAcronyms.map((p) => (
                            <span key={p} className="badge" style={{ fontSize: 10, fontWeight: 700 }}>
                              {p}
                            </span>
                          ))
                        ) : (
                          <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>ALL</span>
                        )}
                      </div>
                    </td>
                    <td
                      style={{
                        fontFamily: 'var(--mono)',
                        fontSize: 10.5,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                      title={run.rpxFilename || 'None'}
                    >
                      {run.rpxFilename ? (
                        <span className="badge" style={{ fontSize: 10, color: 'var(--teal)' }}>
                          {run.rpxFilename}
                        </span>
                      ) : (
                        <span style={{ color: 'var(--text-muted)' }}>— (None)</span>
                      )}
                    </td>
                    <td>
                      <select
                        value={currentPerspective}
                        onChange={(e) =>
                          setPerspectiveByRun((prev) => ({
                            ...prev,
                            [run.runKey]: e.target.value as FinancialPerspectiveChoice,
                          }))
                        }
                        aria-label={`Financial perspective for ${run.portfolioName || run.edmDatabaseName}`}
                        style={{ fontSize: 11, width: '100%', maxWidth: '100%' }}
                        title="Default is NetOfPreCATLoss (net of inuring Per-Risk/QS/Fac treaties, before CAT XOL). Switch to PostCATNetLoss or GrossLoss when needed."
                      >
                        {FINANCIAL_PERSPECTIVE_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <input
                        type="text"
                        value={groupingByRun[run.runKey] ?? ''}
                        onChange={(e) =>
                          setGroupingByRun((prev) => ({
                            ...prev,
                            [run.runKey]: e.target.value,
                          }))
                        }
                        placeholder="e.g. Personal, Commercial"
                        aria-label={`Custom grouping for ${run.portfolioName || run.edmDatabaseName}`}
                        style={{ fontSize: 11, width: '100%', boxSizing: 'border-box' }}
                        title="Optional free-text label (e.g. Personal, Commercial, Section A) to route or filter this loss run inside downstream Zone / Peril Filter nodes."
                      />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {/* Footer */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
          <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
            Selected runs feed directly into this Loss Source node and preserve their Loss → Exposure lineage breadcrumbs.
          </div>
          <div style={{ display: 'flex', gap: 8, flexShrink: 0 }}>
            <button type="button" className="btn btn-ghost" onClick={onClose}>
              Cancel
            </button>
            <button
              type="button"
              className="btn"
              data-testid="loss-source-runs-apply"
              onClick={() => {
                onApply({ selectedRunKeys: selectedKeys, perspectiveByRun, groupingByRun });
                onClose();
              }}
            >
              Apply Selection ({selectedKeys.length})
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
