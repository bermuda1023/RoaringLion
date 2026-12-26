import { Fragment, useEffect, useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import {
  DEFAULT_MODEL_YOY_RETURN_PERIODS,
  type ModelYoyEpPoint,
  type ModelYoyEpSlice,
  type ModelYoyNodeOption,
  type ModelYoyVendorComparison,
} from '../types/modelYoyEp';
import { fmtMoneyM, fmtPct } from '../utils/format';

type ViewMode = 'UNADJUSTED' | 'ADJUSTED';
type RiskMetric = 'VAR' | 'TVAR';
type CurveBasis = 'OEP' | 'AEP';
type BreakdownMode = 'TOTAL' | 'PERIL' | 'REGION_PERIL';

function formatRpLabel(rp: number): string {
  if (Number.isInteger(rp)) return rp.toLocaleString('en-US');
  return String(rp);
}

function formatLoss(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return '—';
  const abs = Math.abs(val);
  const decimals = abs >= 1000 ? 0 : abs >= 100 ? 1 : 2;
  return fmtMoneyM(val, decimals);
}

function pointValue(pt: ModelYoyEpPoint | undefined, basis: CurveBasis, metric: RiskMetric): number | null {
  if (!pt) return null;
  if (basis === 'OEP') return metric === 'VAR' ? pt.oep : pt.oepTvar;
  return metric === 'VAR' ? pt.aep : pt.aepTvar;
}

function sliceFor(
  vc: ModelYoyVendorComparison,
  side: 'current' | 'prior',
  breakdown: BreakdownMode,
  key: string,
): ModelYoyEpSlice | null {
  const yr = side === 'current' ? vc.current : vc.prior;
  if (!yr) return null;
  if (breakdown === 'TOTAL') return yr.total;
  const list = breakdown === 'PERIL' ? yr.byPeril : yr.byRegionPeril;
  return list.find((s) => s.key === key) ?? null;
}

function yoyDeltaCell(cur: number | null, prior: number | null): { text: string; title: string; cls: string } {
  if (cur == null || prior == null) {
    return { text: '—', title: 'Missing prior or current model output', cls: 'yoy-ep-delta is-muted' };
  }
  const diff = cur - prior;
  if (Math.abs(prior) <= 1e-6) {
    if (Math.abs(cur) <= 1e-6) {
      return { text: '0.0%', title: '$0.00m change', cls: 'yoy-ep-delta is-flat' };
    }
    return {
      text: fmtMoneyM(diff, 2, { signed: true }),
      title: `Prior was $0.00m (${fmtMoneyM(diff, 4, { signed: true })})`,
      cls: diff > 0 ? 'yoy-ep-delta is-up' : 'yoy-ep-delta is-down',
    };
  }
  const pct = (diff / Math.abs(prior)) * 100;
  const cls =
    Math.abs(pct) < 0.05
      ? 'yoy-ep-delta is-flat'
      : pct > 0
        ? 'yoy-ep-delta is-up'
        : 'yoy-ep-delta is-down';
  return {
    text: fmtPct(pct, 1, { signed: true }),
    title: `${fmtMoneyM(diff, 4, { signed: true })} (${fmtMoneyM(cur, 4)} vs ${fmtMoneyM(prior, 4)})`,
    cls,
  };
}

function nodeOptionLabel(n: ModelYoyNodeOption): string {
  const tag =
    n.kind === 'SOURCE'
      ? 'Loss Source'
      : n.kind === 'FILTER'
        ? 'Filter'
        : n.kind === 'LAYER'
          ? n.nodeType
          : n.nodeType;
  return `${n.label} (${tag})`;
}

function parseRpValue(raw: string): number | null {
  const cleaned = raw.replace(/[,_\s]/g, '').replace(/yr$/i, '').trim();
  if (!cleaned) return null;
  const n = Number(cleaned);
  if (!Number.isFinite(n) || n <= 1 || n > 1_000_000) return null;
  return Math.round(n * 10000) / 10000;
}

function isDefaultRps(rps: number[]): boolean {
  if (rps.length !== DEFAULT_MODEL_YOY_RETURN_PERIODS.length) return false;
  return rps.every((v, i) => Math.abs(v - DEFAULT_MODEL_YOY_RETURN_PERIODS[i]) < 1e-6);
}

interface RpTableProps {
  title?: string;
  subtitle?: string;
  vendors: ModelYoyVendorComparison[];
  hasPrior: boolean;
  treatyYear: number;
  priorTreatyYear: number | null;
  returnPeriods: number[];
  basis: CurveBasis;
  metric: RiskMetric;
  breakdown: BreakdownMode;
  sliceKey: string;
  editableRps: boolean;
  rpSortDir: 'desc' | 'asc';
  onToggleRpSort: () => void;
  onReplaceRp: (oldRp: number, nextRp: number) => void;
  onRemoveRp: (rp: number) => void;
}

function ModelYoyEpTable({
  title,
  subtitle,
  vendors,
  hasPrior,
  treatyYear,
  priorTreatyYear,
  returnPeriods,
  basis,
  metric,
  breakdown,
  sliceKey,
  editableRps,
  rpSortDir,
  onToggleRpSort,
  onReplaceRp,
  onRemoveRp,
}: RpTableProps) {
  const [editingRp, setEditingRp] = useState<number | null>(null);
  const [draftRpText, setDraftRpText] = useState('');

  const orderedRps = useMemo(
    () => [...returnPeriods].sort((a, b) => (rpSortDir === 'desc' ? b - a : a - b)),
    [returnPeriods, rpSortDir],
  );

  const showCrossVendorDiff = !hasPrior && vendors.length === 2;
  const v0 = vendors[0];
  const v1 = vendors[1];

  const commitRpEdit = (oldRp: number) => {
    const parsed = parseRpValue(draftRpText);
    setEditingRp(null);
    if (parsed != null && Math.abs(parsed - oldRp) > 1e-6) {
      onReplaceRp(oldRp, parsed);
    }
  };

  return (
    <div className="yoy-ep-table-block">
      {(title || subtitle) && (
        <div className="yoy-ep-table-heading">
          {title && <strong>{title}</strong>}
          {subtitle && <span className="yoy-ep-table-sub">{subtitle}</span>}
        </div>
      )}
      <div className="table-scroll">
        <table className="dense-table yoy-ep-table" data-testid={`yoy-ep-table-${sliceKey}`}>
          <thead>
            {hasPrior ? (
              <>
                <tr>
                  <th
                    rowSpan={2}
                    className="yoy-ep-rp-col"
                    aria-sort={rpSortDir === 'desc' ? 'descending' : 'ascending'}
                  >
                    <button
                      type="button"
                      className="th-sort yoy-ep-rp-sort-btn"
                      onClick={onToggleRpSort}
                      title={
                        rpSortDir === 'desc'
                          ? 'Sorted high to low — click to sort low to high'
                          : 'Sorted low to high — click to sort high to low'
                      }
                    >
                      Return Period {rpSortDir === 'desc' ? '↓' : '↑'}
                    </button>
                  </th>
                  {vendors.map((vc) => (
                    <th key={vc.vendor} colSpan={3} className="yoy-ep-vendor-group">
                      <span>{vc.vendor}</span>
                      {vc.current && !vc.prior && (
                        <span className="yoy-ep-vendor-note"> (no {priorTreatyYear ?? 'prior'} run)</span>
                      )}
                      {!vc.current && vc.prior && (
                        <span className="yoy-ep-vendor-note"> (prior only)</span>
                      )}
                    </th>
                  ))}
                </tr>
                <tr>
                  {vendors.map((vc) => (
                    <Fragment key={vc.vendor}>
                      <th className="num yoy-ep-sub-col">{treatyYear}</th>
                      <th className="num yoy-ep-sub-col">{priorTreatyYear ?? 'Prior'}</th>
                      <th className="num yoy-ep-sub-col">YoY Δ</th>
                    </Fragment>
                  ))}
                </tr>
              </>
            ) : (
              <tr>
                <th
                  className="yoy-ep-rp-col"
                  aria-sort={rpSortDir === 'desc' ? 'descending' : 'ascending'}
                >
                  <button
                    type="button"
                    className="th-sort yoy-ep-rp-sort-btn"
                    onClick={onToggleRpSort}
                    title={
                      rpSortDir === 'desc'
                        ? 'Sorted high to low — click to sort low to high'
                        : 'Sorted low to high — click to sort high to low'
                    }
                  >
                    Return Period {rpSortDir === 'desc' ? '↓' : '↑'}
                  </button>
                </th>
                {vendors.map((vc) => (
                  <th key={vc.vendor} className="num yoy-ep-single-col">
                    {vc.vendor} ({treatyYear})
                  </th>
                ))}
                {showCrossVendorDiff && (
                  <th className="num yoy-ep-single-col">
                    {v1.vendor} vs {v0.vendor}
                  </th>
                )}
              </tr>
            )}
          </thead>
          <tbody>
            {/* AAL Row */}
            <tr className="yoy-ep-aal-row" data-testid="yoy-ep-row-AAL">
              <td className="yoy-ep-rp-cell">
                <span className="yoy-ep-rp-badge is-aal">AAL</span>
              </td>
              {vendors.map((vc) => {
                const curS = sliceFor(vc, 'current', breakdown, sliceKey);
                const priS = sliceFor(vc, 'prior', breakdown, sliceKey);
                const curVal = curS ? curS.aal : null;
                const priVal = priS ? priS.aal : null;
                if (!hasPrior) {
                  return (
                    <td
                      key={vc.vendor}
                      className="num mono"
                      title={curVal != null ? `${fmtMoneyM(curVal, 4)} AAL` : undefined}
                    >
                      {formatLoss(curVal)}
                    </td>
                  );
                }
                const delta = yoyDeltaCell(curVal, priVal);
                return (
                  <Fragment key={vc.vendor}>
                    <td
                      className="num mono"
                      title={curVal != null ? `${fmtMoneyM(curVal, 4)} AAL` : undefined}
                    >
                      {formatLoss(curVal)}
                    </td>
                    <td
                      className="num mono yoy-ep-prior-val"
                      title={priVal != null ? `${fmtMoneyM(priVal, 4)} AAL` : undefined}
                    >
                      {formatLoss(priVal)}
                    </td>
                    <td className={`num mono ${delta.cls}`} title={delta.title}>
                      {delta.text}
                    </td>
                  </Fragment>
                );
              })}
              {showCrossVendorDiff && (() => {
                const a0 = sliceFor(v0, 'current', breakdown, sliceKey)?.aal ?? null;
                const a1 = sliceFor(v1, 'current', breakdown, sliceKey)?.aal ?? null;
                const diff = yoyDeltaCell(a1, a0);
                return (
                  <td className={`num mono ${diff.cls}`} title={diff.title}>
                    {diff.text}
                  </td>
                );
              })()}
            </tr>

            {/* Return Period Rows */}
            {orderedRps.map((rp) => {
              const isEditing = editableRps && editingRp === rp;
              return (
                <tr key={rp} data-testid={`yoy-ep-row-${rp}`}>
                  <td className="yoy-ep-rp-cell">
                    {isEditing ? (
                      <input
                        type="text"
                        className="yoy-ep-rp-input"
                        autoFocus
                        aria-label={`Edit return period ${rp} years`}
                        value={draftRpText}
                        onChange={(e) => setDraftRpText(e.target.value)}
                        onBlur={() => commitRpEdit(rp)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') commitRpEdit(rp);
                          if (e.key === 'Escape') setEditingRp(null);
                        }}
                      />
                    ) : (
                      <div className="yoy-ep-rp-display">
                        {editableRps ? (
                          <button
                            type="button"
                            className="yoy-ep-rp-btn"
                            title="Click to edit this return period"
                            aria-label={`Edit ${rp}-year return period`}
                            onClick={() => {
                              setEditingRp(rp);
                              setDraftRpText(String(rp));
                            }}
                          >
                            {formatRpLabel(rp)} yr
                          </button>
                        ) : (
                          <span>{formatRpLabel(rp)} yr</span>
                        )}
                        {editableRps && returnPeriods.length > 1 && (
                          <button
                            type="button"
                            className="yoy-ep-rp-remove"
                            title={`Remove ${rp}-year row`}
                            aria-label={`Remove ${rp}-year return period`}
                            onClick={() => onRemoveRp(rp)}
                          >
                            ×
                          </button>
                        )}
                      </div>
                    )}
                  </td>
                  {vendors.map((vc) => {
                    const curS = sliceFor(vc, 'current', breakdown, sliceKey);
                    const priS = sliceFor(vc, 'prior', breakdown, sliceKey);
                    const curPt = curS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4);
                    const priPt = priS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4);
                    const curVal = pointValue(curPt, basis, metric);
                    const priVal = pointValue(priPt, basis, metric);
                    if (!hasPrior) {
                      return (
                        <td
                          key={vc.vendor}
                          className="num mono"
                          title={curVal != null ? `${fmtMoneyM(curVal, 4)} (${basis} ${metric})` : undefined}
                        >
                          {formatLoss(curVal)}
                        </td>
                      );
                    }
                    const delta = yoyDeltaCell(curVal, priVal);
                    return (
                      <Fragment key={vc.vendor}>
                        <td
                          className="num mono"
                          title={curVal != null ? `${fmtMoneyM(curVal, 4)} (${basis} ${metric})` : undefined}
                        >
                          {formatLoss(curVal)}
                        </td>
                        <td
                          className="num mono yoy-ep-prior-val"
                          title={priVal != null ? `${fmtMoneyM(priVal, 4)} (${basis} ${metric})` : undefined}
                        >
                          {formatLoss(priVal)}
                        </td>
                        <td className={`num mono ${delta.cls}`} title={delta.title}>
                          {delta.text}
                        </td>
                      </Fragment>
                    );
                  })}
                  {showCrossVendorDiff && (() => {
                    const c0 = sliceFor(v0, 'current', breakdown, sliceKey);
                    const c1 = sliceFor(v1, 'current', breakdown, sliceKey);
                    const val0 = pointValue(
                      c0?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                      basis,
                      metric,
                    );
                    const val1 = pointValue(
                      c1?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                      basis,
                      metric,
                    );
                    const diff = yoyDeltaCell(val1, val0);
                    return (
                      <td className={`num mono ${diff.cls}`} title={diff.title}>
                        {diff.text}
                      </td>
                    );
                  })()}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function ModelYoyComparison({ programmeId }: { programmeId: string }) {
  const [expanded, setExpanded] = useState(true);
  const [nodeId, setNodeId] = useState<string | null>(null);
  const [priorNodeId, setPriorNodeId] = useState<string | null>(null);
  const [view, setView] = useState<ViewMode>('UNADJUSTED');
  const [metric, setMetric] = useState<RiskMetric>('VAR');
  const [basis, setBasis] = useState<CurveBasis>('OEP');
  const [breakdown, setBreakdown] = useState<BreakdownMode>('TOTAL');
  const [selectedPeril, setSelectedPeril] = useState<string>('');
  const [selectedRegionPeril, setSelectedRegionPeril] = useState<string>('');
  const [rpPerilFilter, setRpPerilFilter] = useState<string>('ALL');
  const [showAllStacked, setShowAllStacked] = useState(false);
  const [returnPeriods, setReturnPeriods] = useState<number[]>(() => [...DEFAULT_MODEL_YOY_RETURN_PERIODS]);
  const [rpSortDir, setRpSortDir] = useState<'desc' | 'asc'>('desc');
  const [addRpInput, setAddRpInput] = useState('');
  const toggleRpSort = () => setRpSortDir((d) => (d === 'desc' ? 'asc' : 'desc'));

  // Reset node selection & slice pickers when switching programmes
  useEffect(() => {
    setNodeId(null);
    setPriorNodeId(null);
    setSelectedPeril('');
    setSelectedRegionPeril('');
    setRpPerilFilter('ALL');
  }, [programmeId]);

  const rpKey = returnPeriods.join(',');

  const yoyQ = useQuery({
    queryKey: ['model-yoy-ep', programmeId, nodeId ?? 'DEFAULT_SOURCE', priorNodeId ?? 'AUTO', view, rpKey],
    queryFn: () =>
      api.getModelYoyEp(programmeId, {
        nodeId,
        priorNodeId,
        view,
        returnPeriods,
      }),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
    enabled: Boolean(programmeId),
  });

  const data = yoyQ.data;
  const hasPrior = Boolean(data?.priorProgrammeId);
  const vendors = data?.vendors ?? [];
  const allPerils = data?.allPerils ?? [];
  const allRegionPerils = data?.allRegionPerils ?? [];
  const perilLabels = data?.perilLabels ?? {};

  const filteredRegionPerils = useMemo(() => {
    if (rpPerilFilter === 'ALL') return allRegionPerils;
    return allRegionPerils.filter((rp) => {
      const tail = rp.includes('-') ? rp.slice(rp.lastIndexOf('-') + 1) : rp;
      return tail.toUpperCase() === rpPerilFilter.toUpperCase();
    });
  }, [allRegionPerils, rpPerilFilter]);

  useEffect(() => {
    if (allPerils.length > 0 && (!selectedPeril || !allPerils.includes(selectedPeril))) {
      setSelectedPeril(allPerils[0]);
    }
  }, [allPerils, selectedPeril]);

  useEffect(() => {
    if (
      filteredRegionPerils.length > 0 &&
      (!selectedRegionPeril || !filteredRegionPerils.includes(selectedRegionPeril))
    ) {
      setSelectedRegionPeril(filteredRegionPerils[0]);
    }
  }, [filteredRegionPerils, selectedRegionPeril]);

  const handleAddRp = () => {
    const parsed = parseRpValue(addRpInput);
    if (parsed == null) return;
    setAddRpInput('');
    setReturnPeriods((prev) => {
      if (prev.some((v) => Math.abs(v - parsed) < 1e-6)) return prev;
      return [...prev, parsed].sort((a, b) => a - b);
    });
  };

  const handleReplaceRp = (oldRp: number, nextRp: number) => {
    setReturnPeriods((prev) => {
      const without = prev.filter((v) => Math.abs(v - oldRp) > 1e-6 && Math.abs(v - nextRp) > 1e-6);
      return [...without, nextRp].sort((a, b) => a - b);
    });
  };

  const handleRemoveRp = (rp: number) => {
    setReturnPeriods((prev) => (prev.length <= 1 ? prev : prev.filter((v) => Math.abs(v - rp) > 1e-6)));
  };

  const handleResetRps = () => {
    setReturnPeriods([...DEFAULT_MODEL_YOY_RETURN_PERIODS]);
  };

  const primaryVendor = vendors[0];
  const activeNodeId = nodeId ?? data?.selectedNodeId ?? '';
  const activePriorNodeId = priorNodeId ?? data?.matchedPriorNodeId ?? '';

  return (
    <div className="card model-yoy-card" data-testid="model-yoy-comparison">
      <div className="card-title model-yoy-header">
        <button
          type="button"
          className="model-yoy-collapse-btn"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
        >
          <span className="model-yoy-caret" aria-hidden="true">
            {expanded ? '▾' : '▸'}
          </span>
          <span>Model Comparison · Year-over-Year EP</span>
        </button>
        <div className="model-yoy-meta">
          {yoyQ.isFetching && (
            <span className="studio-calc-pill" role="status" aria-live="polite" data-testid="model-yoy-loading">
              <span className="studio-calc-spinner" aria-hidden="true" />
              Calculating EPs…
            </span>
          )}
          {data && (
            <span className="yoy-ep-context-pill">
              {hasPrior
                ? `${data.treatyYear} vs ${data.priorTreatyYear ?? 'Prior'} · ${data.priorProgrammeName ?? data.priorProgrammeId}`
                : `${data.treatyYear} · No linked prior year`}
            </span>
          )}
          {data && (
            <span className="yoy-ep-basis-pill">
              100% Basis · {data.currency} M
            </span>
          )}
        </div>
      </div>

      {expanded && (
        <div className="model-yoy-body">
          {/* Controls toolbar */}
          <div className="model-yoy-toolbar">
            <label className="model-yoy-select-label">
              <span>Node</span>
              <select
                aria-label="Model comparison node"
                value={activeNodeId}
                onChange={(e) => {
                  setNodeId(e.target.value || null);
                  setPriorNodeId(null);
                }}
              >
                {(data?.nodes ?? []).map((n) => (
                  <option key={n.nodeId} value={n.nodeId}>
                    {nodeOptionLabel(n)}
                  </option>
                ))}
              </select>
            </label>

            {hasPrior && (data?.priorNodes?.length ?? 0) > 0 && (
              <label className="model-yoy-select-label">
                <span>vs {data?.priorTreatyYear ?? 'Prior'} Node</span>
                <select
                  aria-label="Prior year comparison node"
                  value={activePriorNodeId}
                  onChange={(e) => setPriorNodeId(e.target.value || null)}
                >
                  <option value="">(None / Unmatched)</option>
                  {(data?.priorNodes ?? []).map((n) => (
                    <option key={n.nodeId} value={n.nodeId}>
                      {nodeOptionLabel(n)}
                    </option>
                  ))}
                </select>
              </label>
            )}

            <div className="yoy-ep-seg-group" role="group" aria-label="View of risk">
              <button
                type="button"
                className={view === 'UNADJUSTED' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setView('UNADJUSTED')}
              >
                Unadjusted
              </button>
              <button
                type="button"
                className={view === 'ADJUSTED' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setView('ADJUSTED')}
              >
                Adjusted
              </button>
            </div>

            <div className="yoy-ep-seg-group" role="group" aria-label="Tail metric">
              <button
                type="button"
                className={metric === 'VAR' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setMetric('VAR')}
              >
                VaR
              </button>
              <button
                type="button"
                className={metric === 'TVAR' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setMetric('TVAR')}
              >
                TVaR
              </button>
            </div>

            <div className="yoy-ep-seg-group" role="group" aria-label="EP curve basis">
              <button
                type="button"
                className={basis === 'OEP' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setBasis('OEP')}
              >
                OEP
              </button>
              <button
                type="button"
                className={basis === 'AEP' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setBasis('AEP')}
              >
                AEP
              </button>
            </div>

            <div className="yoy-ep-seg-group" role="group" aria-label="Peril breakdown">
              <button
                type="button"
                className={breakdown === 'TOTAL' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setBreakdown('TOTAL')}
              >
                All Perils
              </button>
              <button
                type="button"
                className={breakdown === 'PERIL' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setBreakdown('PERIL')}
              >
                By Peril
              </button>
              <button
                type="button"
                className={breakdown === 'REGION_PERIL' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setBreakdown('REGION_PERIL')}
              >
                By Region-Peril
              </button>
            </div>

            <div className="yoy-ep-add-rp">
              <input
                type="text"
                className="yoy-ep-add-input"
                placeholder="Add RP (e.g. 75)"
                aria-label="Add return period in years"
                value={addRpInput}
                onChange={(e) => setAddRpInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') handleAddRp();
                }}
              />
              <button
                type="button"
                className="btn btn-ghost"
                onClick={handleAddRp}
                disabled={parseRpValue(addRpInput) == null}
              >
                + Add RP
              </button>
              {!isDefaultRps(returnPeriods) && (
                <button type="button" className="btn btn-ghost" onClick={handleResetRps}>
                  Reset RPs
                </button>
              )}
            </div>
          </div>

          {yoyQ.isError && (
            <div className="error-banner" style={{ marginBottom: 10 }}>
              {yoyQ.error instanceof Error ? yoyQ.error.message : 'Could not load model YoY EP curves.'}
            </div>
          )}

          {yoyQ.isPending && <p style={{ fontSize: 12 }}>Loading raw model EP curves…</p>}

          {data && vendors.length === 0 && (
            <p className="deal-note">No active cat model runs selected on this programme.</p>
          )}

          {data && vendors.length > 0 && (
            <>
              {/* Sub-selector for Peril or Region-Peril */}
              {breakdown === 'PERIL' && (
                <div className="yoy-ep-slice-bar">
                  <div className="yoy-ep-slice-pills">
                    {allPerils.map((p) => {
                      const curAal = primaryVendor ? sliceFor(primaryVendor, 'current', 'PERIL', p)?.aal ?? null : null;
                      const priAal = primaryVendor ? sliceFor(primaryVendor, 'prior', 'PERIL', p)?.aal ?? null : null;
                      const d = hasPrior ? yoyDeltaCell(curAal, priAal) : null;
                      const active = !showAllStacked && selectedPeril === p;
                      return (
                        <button
                          key={p}
                          type="button"
                          className={active ? 'yoy-ep-slice-pill is-active' : 'yoy-ep-slice-pill'}
                          onClick={() => {
                            setShowAllStacked(false);
                            setSelectedPeril(p);
                          }}
                        >
                          <span className="yoy-ep-pill-code">{p}</span>
                          {perilLabels[p] && perilLabels[p] !== p && (
                            <span className="yoy-ep-pill-name">{perilLabels[p]}</span>
                          )}
                          {curAal != null && <span className="mono">{formatLoss(curAal)}</span>}
                          {d && d.text !== '—' && <span className={`mono ${d.cls}`}>{d.text}</span>}
                        </button>
                      );
                    })}
                  </div>
                  {allPerils.length > 1 && (
                    <button
                      type="button"
                      className={showAllStacked ? 'btn' : 'btn btn-ghost'}
                      style={{ fontSize: 11, padding: '3px 9px' }}
                      onClick={() => setShowAllStacked((v) => !v)}
                    >
                      {showAllStacked ? 'Single Peril View' : 'Show All Perils'}
                    </button>
                  )}
                </div>
              )}

              {breakdown === 'REGION_PERIL' && (
                <div className="yoy-ep-slice-bar">
                  {allPerils.length > 1 && (
                    <select
                      aria-label="Filter region-perils by peril"
                      className="yoy-ep-rp-filter-select"
                      value={rpPerilFilter}
                      onChange={(e) => setRpPerilFilter(e.target.value)}
                    >
                      <option value="ALL">All Perils ({allRegionPerils.length})</option>
                      {allPerils.map((p) => (
                        <option key={p} value={p}>
                          {p} · {perilLabels[p] ?? p}
                        </option>
                      ))}
                    </select>
                  )}
                  <div className="yoy-ep-slice-pills">
                    {filteredRegionPerils.map((rp) => {
                      const curAal = primaryVendor
                        ? sliceFor(primaryVendor, 'current', 'REGION_PERIL', rp)?.aal ?? null
                        : null;
                      const priAal = primaryVendor
                        ? sliceFor(primaryVendor, 'prior', 'REGION_PERIL', rp)?.aal ?? null
                        : null;
                      const d = hasPrior ? yoyDeltaCell(curAal, priAal) : null;
                      const active = !showAllStacked && selectedRegionPeril === rp;
                      return (
                        <button
                          key={rp}
                          type="button"
                          className={active ? 'yoy-ep-slice-pill is-active' : 'yoy-ep-slice-pill'}
                          onClick={() => {
                            setShowAllStacked(false);
                            setSelectedRegionPeril(rp);
                          }}
                        >
                          <span className="yoy-ep-pill-code">{rp}</span>
                          {curAal != null && <span className="mono">{formatLoss(curAal)}</span>}
                          {d && d.text !== '—' && <span className={`mono ${d.cls}`}>{d.text}</span>}
                        </button>
                      );
                    })}
                  </div>
                  {filteredRegionPerils.length > 1 && (
                    <button
                      type="button"
                      className={showAllStacked ? 'btn' : 'btn btn-ghost'}
                      style={{ fontSize: 11, padding: '3px 9px' }}
                      onClick={() => setShowAllStacked((v) => !v)}
                    >
                      {showAllStacked ? 'Single Region-Peril' : 'Show All'}
                    </button>
                  )}
                </div>
              )}

              {/* EP Table(s) */}
              {breakdown === 'TOTAL' && (
                <ModelYoyEpTable
                  vendors={vendors}
                  hasPrior={hasPrior}
                  treatyYear={data.treatyYear}
                  priorTreatyYear={data.priorTreatyYear}
                  returnPeriods={data.returnPeriods}
                  basis={basis}
                  metric={metric}
                  breakdown="TOTAL"
                  sliceKey="TOTAL"
                  editableRps
                  rpSortDir={rpSortDir}
                  onToggleRpSort={toggleRpSort}
                  onReplaceRp={handleReplaceRp}
                  onRemoveRp={handleRemoveRp}
                />
              )}

              {breakdown === 'PERIL' && allPerils.length === 0 && (
                <p className="deal-note">No peril-level event losses on this node.</p>
              )}

              {breakdown === 'PERIL' &&
                allPerils.length > 0 &&
                (showAllStacked ? allPerils : [selectedPeril || allPerils[0]]).map((p, idx) => (
                  <ModelYoyEpTable
                    key={p}
                    title={perilLabels[p] && perilLabels[p] !== p ? `${p} — ${perilLabels[p]}` : p}
                    vendors={vendors}
                    hasPrior={hasPrior}
                    treatyYear={data.treatyYear}
                    priorTreatyYear={data.priorTreatyYear}
                    returnPeriods={data.returnPeriods}
                    basis={basis}
                    metric={metric}
                    breakdown="PERIL"
                    sliceKey={p}
                    editableRps={idx === 0}
                    rpSortDir={rpSortDir}
                    onToggleRpSort={toggleRpSort}
                    onReplaceRp={handleReplaceRp}
                    onRemoveRp={handleRemoveRp}
                  />
                ))}

              {breakdown === 'REGION_PERIL' && filteredRegionPerils.length === 0 && (
                <p className="deal-note">No region-peril event losses on this node.</p>
              )}

              {breakdown === 'REGION_PERIL' &&
                filteredRegionPerils.length > 0 &&
                (showAllStacked ? filteredRegionPerils : [selectedRegionPeril || filteredRegionPerils[0]]).map(
                  (rp, idx) => (
                    <ModelYoyEpTable
                      key={rp}
                      title={rp}
                      vendors={vendors}
                      hasPrior={hasPrior}
                      treatyYear={data.treatyYear}
                      priorTreatyYear={data.priorTreatyYear}
                      returnPeriods={data.returnPeriods}
                      basis={basis}
                      metric={metric}
                      breakdown="REGION_PERIL"
                      sliceKey={rp}
                      editableRps={idx === 0}
                      rpSortDir={rpSortDir}
                      onToggleRpSort={toggleRpSort}
                      onReplaceRp={handleReplaceRp}
                      onRemoveRp={handleRemoveRp}
                    />
                  ),
                )}

              <p className="yoy-ep-footnote">
                Click any return period in the first column to edit it inline, or add a custom return period above.
                Showing {view === 'UNADJUSTED' ? 'Unadjusted' : 'Adjusted'} {basis} {metric} at 100% raw modeling basis
                {data.selectedNodeLabel ? ` out of "${data.selectedNodeLabel}"` : ''}.
              </p>
            </>
          )}
        </div>
      )}
    </div>
  );
}
