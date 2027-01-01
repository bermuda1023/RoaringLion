import { useEffect, useRef, useState } from 'react';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import {
  appliedUpliftFactor,
  paretoCurveSummary,
  perilLabel,
  regionLabel,
  type UpliftDraftRow,
} from '../utils/upliftRows';

function FactorCell({
  label,
  value,
  disabled,
  onCommit,
}: {
  label: string;
  value: number;
  disabled?: boolean;
  onCommit: (next: number) => void;
}) {
  const [raw, setRaw] = useState(String(value));
  const focused = useRef(false);
  useEffect(() => {
    if (!focused.current) setRaw(String(value));
  }, [value]);

  const commit = (text: string) => {
    const next = Number(text);
    if (text.trim() !== '' && Number.isFinite(next) && next >= 0 && next <= 20) {
      onCommit(next);
      return next;
    }
    return null;
  };

  return (
    <input
      aria-label={label}
      type="number"
      min={0}
      max={20}
      step="0.01"
      disabled={disabled}
      value={raw}
      onFocus={() => {
        focused.current = true;
      }}
      onChange={(event) => {
        const text = event.target.value;
        setRaw(text);
        commit(text);
      }}
      onBlur={() => {
        focused.current = false;
        const next = commit(raw);
        setRaw(String(next ?? value));
      }}
      style={{ width: 72 }}
    />
  );
}

export function UpliftTable({
  rows,
  onChange,
  onSave,
  saving,
  dirty,
  error,
  modelVendors,
  splitByModel,
  onSplitByModelChange,
  activeVendor,
  onActiveVendorChange,
  locked,
  currency,
}: {
  rows: UpliftDraftRow[];
  onChange: (update: (rows: UpliftDraftRow[]) => UpliftDraftRow[]) => void;
  onSave: () => void;
  saving: boolean;
  dirty: boolean;
  error: string | null;
  modelVendors?: string[];
  splitByModel?: boolean;
  onSplitByModelChange?: (split: boolean) => void;
  activeVendor?: string;
  onActiveVendorChange?: (vendor: string) => void;
  locked?: boolean;
  /** Currency of the loss table: the knots of a fitted curve are amounts in it. */
  currency?: string;
}) {
  const multiModel = Boolean(modelVendors && modelVendors.length > 1 && onSplitByModelChange);
  const update = (key: string, field: 'growthFactor' | 'itvLoad' | 'leLoad', value: number) => {
    onChange((current) => current.map((row) => (row.regionPerilKey === key ? { ...row, [field]: value } : row)));
  };
  const overCap = rows.some((row) => {
    const applied = appliedUpliftFactor(row.growthFactor, row.itvLoad, row.leLoad);
    return !Number.isFinite(applied) || applied < 0 || applied > 20;
  });
  const [open, setOpen] = useState(false);
  const [sort, setSort] = useState<TableSort | null>(null);
  const onSort = (column: string) => setSort((current) => toggleSort(current, column));
  const sortedRows = sortBy(rows, sort, (row, column) => {
    if (column === 'region') return regionLabel(row.region);
    if (column === 'peril') return perilLabel(row.peril);
    if (column === 'growth') return row.growthFactor;
    if (column === 'itv') return row.itvLoad;
    if (column === 'lae') return row.leLoad;
    if (column === 'applied') return appliedUpliftFactor(row.growthFactor, row.itvLoad, row.leLoad);
    return null;
  });

  return (
    <div className={`card uplift-panel${open ? ' is-open' : ''}`} data-testid="uplift-table">
      <div className="uplift-summary">
        <button
          type="button"
          className="uplift-toggle"
          aria-expanded={open}
          onClick={() => setOpen((current) => !current)}
        >
          House uplift by region and peril
        </button>
        <button
          className="btn"
          type="button"
          onClick={onSave}
          disabled={Boolean(locked) || saving || !dirty || overCap || rows.length === 0}
          title={locked ? 'Unlock this bound programme to edit house uplifts' : undefined}
        >
          {saving ? 'Saving uplift…' : 'Save uplift'}
        </button>
      </div>
      {open && multiModel ? (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
            padding: '6px 0 10px',
            borderBottom: '1px solid var(--border)',
            marginBottom: 8,
            fontSize: 12,
          }}
        >
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer', color: 'var(--text)' }}>
            <input
              type="checkbox"
              checked={Boolean(splitByModel)}
              disabled={Boolean(locked)}
              onChange={(e) => onSplitByModelChange?.(e.target.checked)}
              data-testid="uplift-split-models-toggle"
            />
            Scale models separately
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              {splitByModel
                ? `(editing ${activeVendor ?? modelVendors?.[0]} independently)`
                : `(scaling ${modelVendors?.join(' & ')} together)`}
            </span>
          </label>
          {splitByModel && modelVendors && onActiveVendorChange ? (
            <div style={{ display: 'inline-flex', gap: 4 }} role="tablist" aria-label="Model vendor uplift tabs">
              {modelVendors.map((v) => {
                const isSelected = (activeVendor ?? modelVendors[0]) === v;
                return (
                  <button
                    key={v}
                    type="button"
                    role="tab"
                    aria-selected={isSelected}
                    className={`btn btn-sm ${isSelected ? '' : 'btn-ghost'}`}
                    onClick={() => onActiveVendorChange(v)}
                  >
                    {v}
                  </button>
                );
              })}
            </div>
          ) : null}
        </div>
      ) : null}
      {open && rows.length === 0 ? (
        <p className="uplift-empty">
          This loss source has no region-peril rows. Connect a loss source that lists its loss files.
        </p>
      ) : null}
      {open && rows.length > 0 ? (
        <div className="table-wrap">
          <table className="dense-table">
            <thead>
              <tr>
                <SortableTh column="region" sort={sort} onSort={onSort}>Region</SortableTh>
                <SortableTh column="peril" sort={sort} onSort={onSort}>Peril</SortableTh>
                <SortableTh column="growth" sort={sort} onSort={onSort} className="num">Growth / scale</SortableTh>
                <SortableTh column="itv" sort={sort} onSort={onSort} className="num">ITV</SortableTh>
                <SortableTh column="lae" sort={sort} onSort={onSort} className="num">LAE</SortableTh>
                <SortableTh column="applied" sort={sort} onSort={onSort} className="num">Applied</SortableTh>
              </tr>
            </thead>
            <tbody>
              {sortedRows.map((row) => {
                const applied = appliedUpliftFactor(row.growthFactor, row.itvLoad, row.leLoad);
                const pareto = row.calibrationSource === 'PARETO';
                const curveNote = paretoCurveSummary(row, currency);
                return (
                  <tr
                    key={row.regionPerilKey}
                    className={pareto ? 'uplift-row-pareto' : undefined}
                    data-testid={`uplift-row-${row.regionPerilKey}`}
                  >
                    <td>
                      <div className="uplift-pair">
                        <span>{regionLabel(row.region)}</span>
                        <span className="mono uplift-code">{row.region}</span>
                      </div>
                    </td>
                    <td>
                      <div className="uplift-pair">
                        <span>
                          {perilLabel(row.peril)}
                          {pareto ? <span className="uplift-pareto-badge">Pareto-fitted</span> : null}
                        </span>
                        <span className="mono uplift-code">{row.peril}</span>
                        {curveNote ? <span className="uplift-curve-note">{curveNote}</span> : null}
                      </div>
                    </td>
                    <td className="num">
                      <FactorCell
                        label={`Growth ${row.regionPerilKey}`}
                        value={row.growthFactor}
                        disabled={Boolean(locked)}
                        onCommit={(value) => update(row.regionPerilKey, 'growthFactor', value)}
                      />
                    </td>
                    <td className="num">
                      <FactorCell
                        label={`ITV ${row.regionPerilKey}`}
                        value={row.itvLoad}
                        disabled={Boolean(locked)}
                        onCommit={(value) => update(row.regionPerilKey, 'itvLoad', value)}
                      />
                    </td>
                    <td className="num">
                      <FactorCell
                        label={`LAE ${row.regionPerilKey}`}
                        value={row.leLoad}
                        disabled={Boolean(locked)}
                        onCommit={(value) => update(row.regionPerilKey, 'leLoad', value)}
                      />
                    </td>
                    <td className="num mono" data-testid={`uplift-applied-${row.regionPerilKey}`}>
                      {applied.toFixed(4)}
                      {row.regionPerilKey === 'ALL' ? (
                        <div>
                          <button
                            type="button"
                            style={{ marginTop: 4, background: 'none', border: 'none', color: 'var(--accent)', fontSize: 10, cursor: 'pointer', padding: 0 }}
                            onClick={() => onChange((current) => current.filter((item) => item.regionPerilKey !== 'ALL'))}
                          >
                            Remove
                          </button>
                        </div>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
      {open && overCap && (
        <div className="warning-banner">Combined uplift (growth × ITV × LAE) must stay between 0 and 20.</div>
      )}
      {open && error && <div className="error-banner">{error}</div>}
    </div>
  );
}
