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
import { fmtMoneyB, fmtMoneyM, fmtPct, moneyIn } from '../utils/format';

type ViewMode = 'UNADJUSTED' | 'ADJUSTED';
type RiskMetric = 'VAR' | 'TVAR';
type CurveBasis = 'OEP' | 'AEP';
type BreakdownMode = 'TOTAL' | 'PERIL' | 'REGION_PERIL';
type LayoutMode = 'COMPACT' | 'HORIZONTAL';

function formatRpLabel(rp: number): string {
  if (Number.isInteger(rp)) return rp.toLocaleString('en-US');
  return String(rp);
}

function cleanPerilName(code: string, rawLabel?: string): string {
  if (!rawLabel) return '';
  const escaped = code.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const stripped = rawLabel.replace(new RegExp(`^${escaped}\\s*[·—:\\-]\\s*`, 'i'), '').trim();
  return stripped && stripped.toUpperCase() !== code.toUpperCase() ? stripped : '';
}

function formatLoss(val: number | null | undefined, currency: string, isBillions = false): string {
  if (val == null || !Number.isFinite(val)) return '—';
  const abs = Math.abs(val);
  const decimals = abs >= 1000 ? 0 : abs >= 100 ? 1 : 2;
  return isBillions ? fmtMoneyB(val, decimals, { currency }) : fmtMoneyM(val, decimals, { currency });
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

function yoyDeltaCell(
  cur: number | null,
  prior: number | null,
  currency: string,
  isBillions = false,
): { text: string; title: string; cls: string } {
  const fmtAmt = (v: number, dec: number, opts?: { signed?: boolean }) =>
    isBillions ? fmtMoneyB(v, dec, { ...opts, currency }) : fmtMoneyM(v, dec, { ...opts, currency });
  if (cur == null || prior == null) {
    return { text: '—', title: 'Missing prior or current model output', cls: 'yoy-ep-delta is-muted' };
  }
  const diff = cur - prior;
  if (Math.abs(prior) <= 1e-6) {
    if (Math.abs(cur) <= 1e-6) {
      return { text: '0.0%', title: `${fmtAmt(0, 2)} change`, cls: 'yoy-ep-delta is-flat' };
    }
    return {
      text: fmtAmt(diff, 2, { signed: true }),
      title: `Prior was ${fmtAmt(0, 2)} (${fmtAmt(diff, 4, { signed: true })})`,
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
    title: `${fmtAmt(diff, 4, { signed: true })} (${fmtAmt(cur, 4)} vs ${fmtAmt(prior, 4)})`,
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
  currency: string;
  isBillions?: boolean;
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
  currency,
  isBillions = false,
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
  const { fmtMoneyM } = moneyIn(currency);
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
        <table className="dense-table yoy-ep-table yoy-ep-compact" data-testid={`yoy-ep-table-${sliceKey}`}>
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
                      title={curVal != null ? `${isBillions ? fmtMoneyB(curVal, 4, { currency }) : fmtMoneyM(curVal, 4)} AAL` : undefined}
                    >
                      {formatLoss(curVal, currency, isBillions)}
                    </td>
                  );
                }
                const delta = yoyDeltaCell(curVal, priVal, currency, isBillions);
                return (
                  <Fragment key={vc.vendor}>
                    <td
                      className="num mono"
                      title={curVal != null ? `${isBillions ? fmtMoneyB(curVal, 4, { currency }) : fmtMoneyM(curVal, 4)} AAL` : undefined}
                    >
                      {formatLoss(curVal, currency, isBillions)}
                    </td>
                    <td
                      className="num mono yoy-ep-prior-val"
                      title={priVal != null ? `${isBillions ? fmtMoneyB(priVal, 4, { currency }) : fmtMoneyM(priVal, 4)} AAL` : undefined}
                    >
                      {formatLoss(priVal, currency, isBillions)}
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
                const diff = yoyDeltaCell(a1, a0, currency, isBillions);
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
                          title={curVal != null ? `${isBillions ? fmtMoneyB(curVal, 4, { currency }) : fmtMoneyM(curVal, 4)} (${basis} ${metric})` : undefined}
                        >
                          {formatLoss(curVal, currency, isBillions)}
                        </td>
                      );
                    }
                    const delta = yoyDeltaCell(curVal, priVal, currency, isBillions);
                    return (
                      <Fragment key={vc.vendor}>
                        <td
                          className="num mono"
                          title={curVal != null ? `${isBillions ? fmtMoneyB(curVal, 4, { currency }) : fmtMoneyM(curVal, 4)} (${basis} ${metric})` : undefined}
                        >
                          {formatLoss(curVal, currency, isBillions)}
                        </td>
                        <td
                          className="num mono yoy-ep-prior-val"
                          title={priVal != null ? `${isBillions ? fmtMoneyB(priVal, 4, { currency }) : fmtMoneyM(priVal, 4)} (${basis} ${metric})` : undefined}
                        >
                          {formatLoss(priVal, currency, isBillions)}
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
                    const diff = yoyDeltaCell(val1, val0, currency, isBillions);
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

interface MultiSliceMatrixProps {
  currency: string;
  isBillions?: boolean;
  vendors: ModelYoyVendorComparison[];
  hasPrior: boolean;
  treatyYear: number;
  priorTreatyYear: number | null;
  returnPeriods: number[];
  basis: CurveBasis;
  metric: RiskMetric;
  breakdown: 'PERIL' | 'REGION_PERIL';
  slices: string[];
  perilLabels: Record<string, string>;
  rpSortDir: 'desc' | 'asc';
  onToggleRpSort: () => void;
  onReplaceRp: (oldRp: number, nextRp: number) => void;
  onRemoveRp: (rp: number) => void;
}

/**
 * Compact side-by-side matrix: Return Periods down the left, all Perils (or Region-Perils)
 * arranged horizontally as tight columns right beside Return Period.
 */
function ModelYoyMultiSliceMatrix({
  currency,
  isBillions = false,
  vendors,
  hasPrior,
  treatyYear,
  priorTreatyYear,
  returnPeriods,
  basis,
  metric,
  breakdown,
  slices,
  perilLabels,
  rpSortDir,
  onToggleRpSort,
  onReplaceRp,
  onRemoveRp,
}: MultiSliceMatrixProps) {
  const { fmtMoneyM } = moneyIn(currency);
  const [editingRp, setEditingRp] = useState<number | null>(null);
  const [draftRpText, setDraftRpText] = useState('');

  const orderedRps = useMemo(
    () => [...returnPeriods].sort((a, b) => (rpSortDir === 'desc' ? b - a : a - b)),
    [returnPeriods, rpSortDir],
  );

  const commitRpEdit = (oldRp: number) => {
    const parsed = parseRpValue(draftRpText);
    setEditingRp(null);
    if (parsed != null && Math.abs(parsed - oldRp) > 1e-6) {
      onReplaceRp(oldRp, parsed);
    }
  };

  // When a prior year is linked, render one compact horizontal multi-peril matrix per vendor
  // so every peril shows [2027 | 2026 | YoY Δ] cleanly side-by-side.
  if (hasPrior) {
    return (
      <div className="yoy-ep-multi-stack">
        {vendors.map((vc, vIdx) => (
          <div key={vc.vendor} className="yoy-ep-table-block">
            <div className="yoy-ep-table-heading">
              <strong>{vc.vendor}</strong>
              <span className="yoy-ep-table-sub">
                {treatyYear} vs {priorTreatyYear ?? 'Prior'}
                {vc.current && !vc.prior ? ` (no ${priorTreatyYear ?? 'prior'} run)` : ''}
              </span>
            </div>
            <div className="table-scroll">
              <table
                className="dense-table yoy-ep-table yoy-ep-compact"
                data-testid={`yoy-ep-matrix-${breakdown}-${vc.vendor}`}
              >
                <thead>
                  <tr>
                    <th
                      rowSpan={2}
                      className="yoy-ep-rp-col yoy-ep-sticky-col"
                      aria-sort={rpSortDir === 'desc' ? 'descending' : 'ascending'}
                    >
                      <button
                        type="button"
                        className="th-sort yoy-ep-rp-sort-btn"
                        onClick={onToggleRpSort}
                        title="Toggle return period order"
                      >
                        Return Period {rpSortDir === 'desc' ? '↓' : '↑'}
                      </button>
                    </th>
                    {slices.map((s) => {
                      const sub = breakdown === 'PERIL' ? cleanPerilName(s, perilLabels[s]) : '';
                      return (
                        <th key={s} colSpan={3} className="yoy-ep-vendor-group">
                          <span className="yoy-ep-col-code">{s}</span>
                          {sub && <span className="yoy-ep-col-sub">{sub}</span>}
                        </th>
                      );
                    })}
                  </tr>
                  <tr>
                    {slices.map((s) => (
                      <Fragment key={s}>
                        <th className="num yoy-ep-sub-col">{treatyYear}</th>
                        <th className="num yoy-ep-sub-col">{priorTreatyYear ?? 'Prior'}</th>
                        <th className="num yoy-ep-sub-col">YoY Δ</th>
                      </Fragment>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  <tr className="yoy-ep-aal-row" data-testid="yoy-ep-row-AAL">
                    <td className="yoy-ep-rp-cell yoy-ep-sticky-col">
                      <span className="yoy-ep-rp-badge is-aal">AAL</span>
                    </td>
                    {slices.map((s) => {
                      const curVal = sliceFor(vc, 'current', breakdown, s)?.aal ?? null;
                      const priVal = sliceFor(vc, 'prior', breakdown, s)?.aal ?? null;
                      const d = yoyDeltaCell(curVal, priVal, currency, isBillions);
                      return (
                        <Fragment key={s}>
                          <td className="num mono yoy-ep-group-start">{formatLoss(curVal, currency, isBillions)}</td>
                          <td className="num mono yoy-ep-prior-val">{formatLoss(priVal, currency, isBillions)}</td>
                          <td className={`num mono ${d.cls}`} title={d.title}>
                            {d.text}
                          </td>
                        </Fragment>
                      );
                    })}
                  </tr>
                  {orderedRps.map((rp) => {
                    const isEditing = vIdx === 0 && editingRp === rp;
                    return (
                      <tr key={rp} data-testid={`yoy-ep-row-${rp}`}>
                        <td className="yoy-ep-rp-cell yoy-ep-sticky-col">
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
                              {vIdx === 0 ? (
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
                              {vIdx === 0 && returnPeriods.length > 1 && (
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
                        {slices.map((s) => {
                          const curS = sliceFor(vc, 'current', breakdown, s);
                          const priS = sliceFor(vc, 'prior', breakdown, s);
                          const curVal = pointValue(
                            curS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                            basis,
                            metric,
                          );
                          const priVal = pointValue(
                            priS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                            basis,
                            metric,
                          );
                          const d = yoyDeltaCell(curVal, priVal, currency, isBillions);
                          return (
                            <Fragment key={s}>
                              <td className="num mono yoy-ep-group-start">{formatLoss(curVal, currency, isBillions)}</td>
                              <td className="num mono yoy-ep-prior-val">{formatLoss(priVal, currency, isBillions)}</td>
                              <td className={`num mono ${d.cls}`} title={d.title}>
                                {d.text}
                              </td>
                            </Fragment>
                          );
                        })}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        ))}
      </div>
    );
  }

  // No prior year: ONE compact horizontal table with Return Period on the left
  // and all perils side-by-side right next to it (grouped by vendor if 2+ vendors).
  return (
    <div className="yoy-ep-table-block">
      <div className="table-scroll">
        <table
          className="dense-table yoy-ep-table yoy-ep-compact"
          data-testid={`yoy-ep-matrix-${breakdown}`}
        >
          <thead>
            <tr>
              <th
                rowSpan={2}
                className="yoy-ep-rp-col yoy-ep-sticky-col"
                aria-sort={rpSortDir === 'desc' ? 'descending' : 'ascending'}
              >
                <button
                  type="button"
                  className="th-sort yoy-ep-rp-sort-btn"
                  onClick={onToggleRpSort}
                  title="Toggle return period order"
                >
                  Return Period {rpSortDir === 'desc' ? '↓' : '↑'}
                </button>
              </th>
              {vendors.map((vc) => (
                <th key={vc.vendor} colSpan={slices.length} className="yoy-ep-vendor-group">
                  {vc.vendor} ({treatyYear})
                </th>
              ))}
            </tr>
            <tr>
              {vendors.map((vc) =>
                slices.map((s, sIdx) => {
                  const sub = breakdown === 'PERIL' ? cleanPerilName(s, perilLabels[s]) : '';
                  return (
                    <th
                      key={`${vc.vendor}-${s}`}
                      className={`num yoy-ep-peril-col${sIdx === 0 ? ' yoy-ep-group-start' : ''}`}
                    >
                      <div className="yoy-ep-col-head">
                        <span className="yoy-ep-col-code">{s}</span>
                        {sub && <span className="yoy-ep-col-sub">{sub}</span>}
                      </div>
                    </th>
                  );
                }),
              )}
            </tr>
          </thead>
          <tbody>
            <tr className="yoy-ep-aal-row" data-testid="yoy-ep-row-AAL">
              <td className="yoy-ep-rp-cell yoy-ep-sticky-col">
                <span className="yoy-ep-rp-badge is-aal">AAL</span>
              </td>
              {vendors.map((vc) =>
                slices.map((s, sIdx) => {
                  const val = sliceFor(vc, 'current', breakdown, s)?.aal ?? null;
                  return (
                    <td
                      key={`${vc.vendor}-${s}`}
                      className={`num mono${sIdx === 0 ? ' yoy-ep-group-start' : ''}`}
                      title={val != null ? `${isBillions ? fmtMoneyB(val, 4, { currency }) : fmtMoneyM(val, 4)} AAL` : undefined}
                    >
                      {formatLoss(val, currency, isBillions)}
                    </td>
                  );
                }),
              )}
            </tr>
            {orderedRps.map((rp) => {
              const isEditing = editingRp === rp;
              return (
                <tr key={rp} data-testid={`yoy-ep-row-${rp}`}>
                  <td className="yoy-ep-rp-cell yoy-ep-sticky-col">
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
                        {returnPeriods.length > 1 && (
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
                  {vendors.map((vc) =>
                    slices.map((s, sIdx) => {
                      const curS = sliceFor(vc, 'current', breakdown, s);
                      const val = pointValue(
                        curS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                        basis,
                        metric,
                      );
                      return (
                        <td
                          key={`${vc.vendor}-${s}`}
                          className={`num mono${sIdx === 0 ? ' yoy-ep-group-start' : ''}`}
                          title={val != null ? `${isBillions ? fmtMoneyB(val, 4, { currency }) : fmtMoneyM(val, 4)} (${basis} ${metric})` : undefined}
                        >
                          {formatLoss(val, currency, isBillions)}
                        </td>
                      );
                    }),
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

interface HorizontalTableProps {
  currency: string;
  isBillions?: boolean;
  vendors: ModelYoyVendorComparison[];
  hasPrior: boolean;
  treatyYear: number;
  priorTreatyYear: number | null;
  returnPeriods: number[];
  basis: CurveBasis;
  metric: RiskMetric;
  breakdown: BreakdownMode;
  slices: string[];
  perilLabels: Record<string, string>;
  rpSortDir: 'desc' | 'asc';
  onToggleRpSort: () => void;
  onReplaceRp: (oldRp: number, nextRp: number) => void;
  onRemoveRp: (rp: number) => void;
}

/**
 * Wide horizontal layout: Return Periods run across the top (AAL, 10,000 yr ... 5 yr),
 * and each Peril / Vendor / Year (2027, 2026, YoY Δ) lines up vertically underneath.
 */
function ModelYoyHorizontalTable({
  currency,
  isBillions = false,
  vendors,
  hasPrior,
  treatyYear,
  priorTreatyYear,
  returnPeriods,
  basis,
  metric,
  breakdown,
  slices,
  perilLabels,
  rpSortDir,
  onToggleRpSort,
  onReplaceRp,
  onRemoveRp,
}: HorizontalTableProps) {
  const [editingRp, setEditingRp] = useState<number | null>(null);
  const [draftRpText, setDraftRpText] = useState('');

  const orderedRps = useMemo(
    () => [...returnPeriods].sort((a, b) => (rpSortDir === 'desc' ? b - a : a - b)),
    [returnPeriods, rpSortDir],
  );

  const commitRpEdit = (oldRp: number) => {
    const parsed = parseRpValue(draftRpText);
    setEditingRp(null);
    if (parsed != null && Math.abs(parsed - oldRp) > 1e-6) {
      onReplaceRp(oldRp, parsed);
    }
  };

  const activeSlices = breakdown === 'TOTAL' ? ['TOTAL'] : slices;
  const showCrossVendorDiff = !hasPrior && vendors.length === 2;

  return (
    <div className="yoy-ep-table-block">
      <div className="table-scroll">
        <table
          className="dense-table yoy-ep-table yoy-ep-wide"
          data-testid={`yoy-ep-horizontal-${breakdown}`}
        >
          <thead>
            <tr>
              <th
                className="yoy-ep-wide-label-col yoy-ep-sticky-col"
                aria-sort={rpSortDir === 'desc' ? 'descending' : 'ascending'}
              >
                <div className="yoy-ep-wide-corner">
                  <span>
                    {breakdown === 'TOTAL'
                      ? 'Model / Year'
                      : breakdown === 'PERIL'
                        ? 'Peril / Model'
                        : 'Region-Peril / Model'}
                  </span>
                  <button
                    type="button"
                    className="th-sort yoy-ep-rp-sort-btn"
                    onClick={onToggleRpSort}
                    title="Flip return period order across columns"
                  >
                    RPs {rpSortDir === 'desc' ? '→↓' : '→↑'}
                  </button>
                </div>
              </th>
              <th className="num yoy-ep-wide-aal-col">AAL</th>
              {orderedRps.map((rp) => {
                const isEditing = editingRp === rp;
                return (
                  <th key={rp} className="num yoy-ep-wide-rp-col" data-testid={`yoy-ep-col-${rp}`}>
                    {isEditing ? (
                      <input
                        type="text"
                        className="yoy-ep-rp-input"
                        style={{ width: 62 }}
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
                      <div className="yoy-ep-rp-display yoy-ep-rp-display-right">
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
                        {returnPeriods.length > 1 && (
                          <button
                            type="button"
                            className="yoy-ep-rp-remove"
                            title={`Remove ${rp}-year column`}
                            aria-label={`Remove ${rp}-year return period`}
                            onClick={() => onRemoveRp(rp)}
                          >
                            ×
                          </button>
                        )}
                      </div>
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {activeSlices.map((sliceKey, sliceIdx) => {
              const subName = breakdown === 'PERIL' ? cleanPerilName(sliceKey, perilLabels[sliceKey]) : '';
              const sliceHeading =
                breakdown === 'TOTAL'
                  ? 'All Perils'
                  : subName
                    ? `${sliceKey} · ${subName}`
                    : sliceKey;
              return (
                <Fragment key={sliceKey}>
                  {vendors.map((vc, vIdx) => {
                    const curS = sliceFor(vc, 'current', breakdown, sliceKey);
                    const priS = sliceFor(vc, 'prior', breakdown, sliceKey);
                    const isSectionStart = sliceIdx > 0 && vIdx === 0;
                    const rowLabelPrefix =
                      breakdown === 'TOTAL'
                        ? vc.vendor
                        : vendors.length > 1
                          ? `${sliceHeading} · ${vc.vendor}`
                          : sliceHeading;

                    const curAal = curS?.aal ?? null;
                    const priAal = priS?.aal ?? null;
                    const aalDelta = yoyDeltaCell(curAal, priAal, currency, isBillions);

                    return (
                      <Fragment key={`${sliceKey}-${vc.vendor}`}>
                        <tr
                          className={isSectionStart ? 'yoy-ep-section-start' : undefined}
                          data-testid={`yoy-ep-hrow-${sliceKey}-${vc.vendor}-cur`}
                        >
                          <td className="yoy-ep-wide-label-cell yoy-ep-sticky-col">
                            <strong>{rowLabelPrefix}</strong>
                            <span className="yoy-ep-row-yr">{treatyYear}</span>
                          </td>
                          <td className="num mono yoy-ep-wide-aal-cell">{formatLoss(curAal, currency, isBillions)}</td>
                          {orderedRps.map((rp) => {
                            const val = pointValue(
                              curS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                              basis,
                              metric,
                            );
                            return (
                              <td key={rp} className="num mono">
                                {formatLoss(val, currency, isBillions)}
                              </td>
                            );
                          })}
                        </tr>
                        {hasPrior && (
                          <>
                            <tr
                              className="yoy-ep-wide-prior-row"
                              data-testid={`yoy-ep-hrow-${sliceKey}-${vc.vendor}-prior`}
                            >
                              <td className="yoy-ep-wide-label-cell yoy-ep-sticky-col">
                                <span className="yoy-ep-prior-val">{rowLabelPrefix}</span>
                                <span className="yoy-ep-row-yr">{priorTreatyYear ?? 'Prior'}</span>
                              </td>
                              <td className="num mono yoy-ep-wide-aal-cell yoy-ep-prior-val">
                                {formatLoss(priAal, currency, isBillions)}
                              </td>
                              {orderedRps.map((rp) => {
                                const val = pointValue(
                                  priS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                                  basis,
                                  metric,
                                );
                                return (
                                  <td key={rp} className="num mono yoy-ep-prior-val">
                                    {formatLoss(val, currency, isBillions)}
                                  </td>
                                );
                              })}
                            </tr>
                            <tr
                              className="yoy-ep-wide-delta-row"
                              data-testid={`yoy-ep-hrow-${sliceKey}-${vc.vendor}-delta`}
                            >
                              <td className="yoy-ep-wide-label-cell yoy-ep-sticky-col">
                                <span className="yoy-ep-delta-label">YoY Δ</span>
                              </td>
                              <td
                                className={`num mono yoy-ep-wide-aal-cell ${aalDelta.cls}`}
                                title={aalDelta.title}
                              >
                                {aalDelta.text}
                              </td>
                              {orderedRps.map((rp) => {
                                const curVal = pointValue(
                                  curS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                                  basis,
                                  metric,
                                );
                                const priVal = pointValue(
                                  priS?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                                  basis,
                                  metric,
                                );
                                const d = yoyDeltaCell(curVal, priVal, currency, isBillions);
                                return (
                                  <td key={rp} className={`num mono ${d.cls}`} title={d.title}>
                                    {d.text}
                                  </td>
                                );
                              })}
                            </tr>
                          </>
                        )}
                      </Fragment>
                    );
                  })}
                  {showCrossVendorDiff && (() => {
                    const s0 = sliceFor(vendors[0], 'current', breakdown, sliceKey);
                    const s1 = sliceFor(vendors[1], 'current', breakdown, sliceKey);
                    const aalDiff = yoyDeltaCell(s1?.aal ?? null, s0?.aal ?? null, currency, isBillions);
                    return (
                      <tr className="yoy-ep-wide-delta-row">
                        <td className="yoy-ep-wide-label-cell yoy-ep-sticky-col">
                          <span className="yoy-ep-delta-label">
                            {vendors[1].vendor} vs {vendors[0].vendor}
                          </span>
                        </td>
                        <td
                          className={`num mono yoy-ep-wide-aal-cell ${aalDiff.cls}`}
                          title={aalDiff.title}
                        >
                          {aalDiff.text}
                        </td>
                        {orderedRps.map((rp) => {
                          const v0 = pointValue(
                            s0?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                            basis,
                            metric,
                          );
                          const v1 = pointValue(
                            s1?.epPoints.find((p) => Math.abs(p.returnPeriod - rp) < 1e-4),
                            basis,
                            metric,
                          );
                          const d = yoyDeltaCell(v1, v0, currency, isBillions);
                          return (
                            <td key={rp} className={`num mono ${d.cls}`} title={d.title}>
                              {d.text}
                            </td>
                          );
                        })}
                      </tr>
                    );
                  })()}
                </Fragment>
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
  const [layoutMode, setLayoutMode] = useState<LayoutMode>('COMPACT');
  // Empty string means "All side-by-side" when multiple perils / region-perils exist.
  const [selectedPeril, setSelectedPeril] = useState<string>('');
  const [selectedRegionPeril, setSelectedRegionPeril] = useState<string>('');
  const [rpPerilFilter, setRpPerilFilter] = useState<string>('ALL');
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
  const isBillions = data?.selectedNodeType === 'INDUSTRY_INDEX_SOURCE';
  const currency = isBillions ? 'USD' : (data?.currency ?? '');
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
    if (selectedPeril && !allPerils.includes(selectedPeril)) {
      setSelectedPeril('');
    }
  }, [allPerils, selectedPeril]);

  useEffect(() => {
    if (selectedRegionPeril && !filteredRegionPerils.includes(selectedRegionPeril)) {
      setSelectedRegionPeril('');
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

  const visiblePerils = selectedPeril ? [selectedPeril] : allPerils;
  const visibleRegionPerils = selectedRegionPeril ? [selectedRegionPeril] : filteredRegionPerils;

  return (
    <div className={`card model-yoy-card${expanded ? ' is-open' : ''}`} data-testid="model-yoy-comparison">
      <div className="uplift-summary" style={{ marginBottom: expanded ? 8 : 0 }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="uplift-toggle"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={expanded}
          >
            Model Comparison · Year-over-Year EP
          </button>
          {yoyQ.isFetching && (
            <span className="studio-calc-pill" role="status" aria-live="polite" data-testid="model-yoy-loading">
              <span className="studio-calc-spinner" aria-hidden="true" />
              Calculating EPs…
            </span>
          )}
        </span>
        <div className="model-yoy-meta">
          {data && (
            <span className="yoy-ep-context-pill">
              {hasPrior
                ? `${data.treatyYear} vs ${data.priorTreatyYear ?? 'Prior'} · ${data.priorProgrammeName ?? data.priorProgrammeId}`
                : `${data.treatyYear} · No linked prior year`}
            </span>
          )}
          {data && (
            <span className="yoy-ep-basis-pill">
              100% Basis · {isBillions ? '$B' : `${data.currency} M`}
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

            <div className="yoy-ep-seg-group" role="group" aria-label="Table orientation">
              <button
                type="button"
                className={layoutMode === 'COMPACT' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setLayoutMode('COMPACT')}
                title="Compact columns: Return Periods down the left, Perils side-by-side"
              >
                Compact
              </button>
              <button
                type="button"
                className={layoutMode === 'HORIZONTAL' ? 'btn' : 'btn btn-ghost'}
                onClick={() => setLayoutMode('HORIZONTAL')}
                title="Wide horizontal table: Return Periods across the top, Perils and YoY stacked below"
              >
                RPs Across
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
              {breakdown === 'PERIL' && allPerils.length > 0 && (
                <div className="yoy-ep-slice-bar">
                  <div className="yoy-ep-slice-pills">
                    {allPerils.length > 1 && (
                      <button
                        type="button"
                        className={!selectedPeril ? 'yoy-ep-slice-pill is-active' : 'yoy-ep-slice-pill'}
                        onClick={() => setSelectedPeril('')}
                      >
                        <span className="yoy-ep-pill-code">All ({allPerils.length})</span>
                      </button>
                    )}
                    {allPerils.map((p) => {
                      const curAal = primaryVendor ? sliceFor(primaryVendor, 'current', 'PERIL', p)?.aal ?? null : null;
                      const priAal = primaryVendor ? sliceFor(primaryVendor, 'prior', 'PERIL', p)?.aal ?? null : null;
                      const d = hasPrior ? yoyDeltaCell(curAal, priAal, currency, isBillions) : null;
                      const active = selectedPeril === p;
                      const cleanName = cleanPerilName(p, perilLabels[p]);
                      return (
                        <button
                          key={p}
                          type="button"
                          className={active ? 'yoy-ep-slice-pill is-active' : 'yoy-ep-slice-pill'}
                          onClick={() => setSelectedPeril((cur) => (cur === p && allPerils.length > 1 ? '' : p))}
                        >
                          <span className="yoy-ep-pill-code">{p}</span>
                          {cleanName && <span className="yoy-ep-pill-name">{cleanName}</span>}
                          {curAal != null && <span className="mono">{formatLoss(curAal, currency, isBillions)}</span>}
                          {d && d.text !== '—' && <span className={`mono ${d.cls}`}>{d.text}</span>}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {breakdown === 'REGION_PERIL' && allRegionPerils.length > 0 && (
                <div className="yoy-ep-slice-bar">
                  {allPerils.length > 1 && (
                    <select
                      aria-label="Filter region-perils by peril"
                      className="yoy-ep-rp-filter-select"
                      value={rpPerilFilter}
                      onChange={(e) => {
                        setRpPerilFilter(e.target.value);
                        setSelectedRegionPeril('');
                      }}
                    >
                      <option value="ALL">All Perils ({allRegionPerils.length})</option>
                      {allPerils.map((p) => {
                        const cleanName = cleanPerilName(p, perilLabels[p]);
                        return (
                          <option key={p} value={p}>
                            {cleanName ? `${p} · ${cleanName}` : p}
                          </option>
                        );
                      })}
                    </select>
                  )}
                  <div className="yoy-ep-slice-pills">
                    {filteredRegionPerils.length > 1 && (
                      <button
                        type="button"
                        className={!selectedRegionPeril ? 'yoy-ep-slice-pill is-active' : 'yoy-ep-slice-pill'}
                        onClick={() => setSelectedRegionPeril('')}
                      >
                        <span className="yoy-ep-pill-code">All ({filteredRegionPerils.length})</span>
                      </button>
                    )}
                    {filteredRegionPerils.map((rp) => {
                      const curAal = primaryVendor
                        ? sliceFor(primaryVendor, 'current', 'REGION_PERIL', rp)?.aal ?? null
                        : null;
                      const priAal = primaryVendor
                        ? sliceFor(primaryVendor, 'prior', 'REGION_PERIL', rp)?.aal ?? null
                        : null;
                      const d = hasPrior ? yoyDeltaCell(curAal, priAal, currency, isBillions) : null;
                      const active = selectedRegionPeril === rp;
                      return (
                        <button
                          key={rp}
                          type="button"
                          className={active ? 'yoy-ep-slice-pill is-active' : 'yoy-ep-slice-pill'}
                          onClick={() =>
                            setSelectedRegionPeril((cur) =>
                              cur === rp && filteredRegionPerils.length > 1 ? '' : rp,
                            )
                          }
                        >
                          <span className="yoy-ep-pill-code">{rp}</span>
                          {curAal != null && <span className="mono">{formatLoss(curAal, currency, isBillions)}</span>}
                          {d && d.text !== '—' && <span className={`mono ${d.cls}`}>{d.text}</span>}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* EP Table(s) */}
              {layoutMode === 'HORIZONTAL' ? (
                breakdown === 'PERIL' && visiblePerils.length === 0 ? (
                  <p className="deal-note">No peril-level event losses on this node.</p>
                ) : breakdown === 'REGION_PERIL' && visibleRegionPerils.length === 0 ? (
                  <p className="deal-note">No region-peril event losses on this node.</p>
                ) : (
                  <ModelYoyHorizontalTable
                    currency={currency}
                    isBillions={isBillions}
                    vendors={vendors}
                    hasPrior={hasPrior}
                    treatyYear={data.treatyYear}
                    priorTreatyYear={data.priorTreatyYear}
                    returnPeriods={data.returnPeriods}
                    basis={basis}
                    metric={metric}
                    breakdown={breakdown}
                    slices={breakdown === 'PERIL' ? visiblePerils : visibleRegionPerils}
                    perilLabels={perilLabels}
                    rpSortDir={rpSortDir}
                    onToggleRpSort={toggleRpSort}
                    onReplaceRp={handleReplaceRp}
                    onRemoveRp={handleRemoveRp}
                  />
                )
              ) : (
                <>
                  {breakdown === 'TOTAL' && (
                    <ModelYoyEpTable
                      currency={currency}
                      isBillions={isBillions}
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

                  {breakdown === 'PERIL' && visiblePerils.length === 1 && (() => {
                    const p = visiblePerils[0];
                    const cleanName = cleanPerilName(p, perilLabels[p]);
                    return (
                      <ModelYoyEpTable
                        currency={currency}
                        isBillions={isBillions}
                        title={cleanName ? `${p} — ${cleanName}` : p}
                        vendors={vendors}
                        hasPrior={hasPrior}
                        treatyYear={data.treatyYear}
                        priorTreatyYear={data.priorTreatyYear}
                        returnPeriods={data.returnPeriods}
                        basis={basis}
                        metric={metric}
                        breakdown="PERIL"
                        sliceKey={p}
                        editableRps
                        rpSortDir={rpSortDir}
                        onToggleRpSort={toggleRpSort}
                        onReplaceRp={handleReplaceRp}
                        onRemoveRp={handleRemoveRp}
                      />
                    );
                  })()}

                  {breakdown === 'PERIL' && visiblePerils.length > 1 && (
                    <ModelYoyMultiSliceMatrix
                      currency={currency}
                      isBillions={isBillions}
                      vendors={vendors}
                      hasPrior={hasPrior}
                      treatyYear={data.treatyYear}
                      priorTreatyYear={data.priorTreatyYear}
                      returnPeriods={data.returnPeriods}
                      basis={basis}
                      metric={metric}
                      breakdown="PERIL"
                      slices={visiblePerils}
                      perilLabels={perilLabels}
                      rpSortDir={rpSortDir}
                      onToggleRpSort={toggleRpSort}
                      onReplaceRp={handleReplaceRp}
                      onRemoveRp={handleRemoveRp}
                    />
                  )}

                  {breakdown === 'REGION_PERIL' && filteredRegionPerils.length === 0 && (
                    <p className="deal-note">No region-peril event losses on this node.</p>
                  )}

                  {breakdown === 'REGION_PERIL' && visibleRegionPerils.length === 1 && (
                    <ModelYoyEpTable
                      currency={currency}
                      isBillions={isBillions}
                      title={visibleRegionPerils[0]}
                      vendors={vendors}
                      hasPrior={hasPrior}
                      treatyYear={data.treatyYear}
                      priorTreatyYear={data.priorTreatyYear}
                      returnPeriods={data.returnPeriods}
                      basis={basis}
                      metric={metric}
                      breakdown="REGION_PERIL"
                      sliceKey={visibleRegionPerils[0]}
                      editableRps
                      rpSortDir={rpSortDir}
                      onToggleRpSort={toggleRpSort}
                      onReplaceRp={handleReplaceRp}
                      onRemoveRp={handleRemoveRp}
                    />
                  )}

                  {breakdown === 'REGION_PERIL' && visibleRegionPerils.length > 1 && (
                    <ModelYoyMultiSliceMatrix
                      currency={currency}
                      isBillions={isBillions}
                      vendors={vendors}
                      hasPrior={hasPrior}
                      treatyYear={data.treatyYear}
                      priorTreatyYear={data.priorTreatyYear}
                      returnPeriods={data.returnPeriods}
                      basis={basis}
                      metric={metric}
                      breakdown="REGION_PERIL"
                      slices={visibleRegionPerils}
                      perilLabels={perilLabels}
                      rpSortDir={rpSortDir}
                      onToggleRpSort={toggleRpSort}
                      onReplaceRp={handleReplaceRp}
                      onRemoveRp={handleRemoveRp}
                    />
                  )}
                </>
              )}

              <p className="yoy-ep-footnote">
                Click any return period to edit it inline, or add a custom return period above.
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
