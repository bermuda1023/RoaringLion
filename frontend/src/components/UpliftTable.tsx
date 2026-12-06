import { useEffect, useRef, useState } from 'react';
import {
  appliedUpliftFactor,
  perilLabel,
  regionLabel,
  type UpliftDraftRow,
} from '../utils/upliftRows';

function FactorCell({
  label,
  value,
  onCommit,
}: {
  label: string;
  value: number;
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
}: {
  rows: UpliftDraftRow[];
  onChange: (update: (rows: UpliftDraftRow[]) => UpliftDraftRow[]) => void;
  onSave: () => void;
  saving: boolean;
  dirty: boolean;
  error: string | null;
}) {
  const update = (key: string, field: 'growthFactor' | 'itvLoad' | 'leLoad', value: number) => {
    onChange((current) => current.map((row) => (row.regionPerilKey === key ? { ...row, [field]: value } : row)));
  };
  const overCap = rows.some((row) => {
    const applied = appliedUpliftFactor(row.growthFactor, row.itvLoad, row.leLoad);
    return !Number.isFinite(applied) || applied < 0 || applied > 20;
  });

  return (
    <div className="card" data-testid="uplift-table">
      <div className="card-title">
        <span>House uplift by region and peril</span>
        <button className="btn" type="button" onClick={onSave} disabled={saving || !dirty || overCap || rows.length === 0}>
          {saving ? 'Saving uplift…' : 'Save uplift'}
        </button>
      </div>
      <p style={{ margin: '0 0 8px', fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.45 }}>
        Each row is a region and peril on this loss source. Growth or scaling (including a quota share that was not in
        the cat model), the insurance-to-value load, and the loss adjustment expense (LAE) are saved as separate columns. The
        applied uplift is <strong>growth × ITV × LAE</strong>, and that factor is what gets multiplied into the loss. 1
        means that column adds no load.
        {rows.some((row) => row.regionPerilKey === 'ALL')
          ? ' The all-region row is an existing house factor. It stays, and still applies to every pair, until you remove it.'
          : ''}
      </p>
      {rows.length === 0 ? (
        <p style={{ margin: 0, fontSize: 12, color: 'var(--text-muted)' }}>
          This loss source has no region-peril rows. Connect a loss source that lists its loss files.
        </p>
      ) : (
        <div className="table-wrap">
          <table className="dense-table">
            <thead>
              <tr>
                <th>Region</th>
                <th>Peril</th>
                <th className="num">Growth / scale</th>
                <th className="num">ITV</th>
                <th className="num">LAE</th>
                <th className="num">Applied</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const applied = appliedUpliftFactor(row.growthFactor, row.itvLoad, row.leLoad);
                return (
                  <tr key={row.regionPerilKey} data-testid={`uplift-row-${row.regionPerilKey}`}>
                    <td>
                      <div>{regionLabel(row.region)}</div>
                      <div className="mono" style={{ fontSize: 10, color: 'var(--text-faint)' }}>
                        {row.region}
                      </div>
                      {row.note ? (
                        <div style={{ fontSize: 10, color: 'var(--text-muted)', marginTop: 2 }}>{row.note}</div>
                      ) : null}
                    </td>
                    <td>
                      <div>{perilLabel(row.peril)}</div>
                      <div className="mono" style={{ fontSize: 10, color: 'var(--text-faint)' }}>
                        {row.peril}
                      </div>
                    </td>
                    <td className="num">
                      <FactorCell
                        label={`Growth ${row.regionPerilKey}`}
                        value={row.growthFactor}
                        onCommit={(value) => update(row.regionPerilKey, 'growthFactor', value)}
                      />
                    </td>
                    <td className="num">
                      <FactorCell
                        label={`ITV ${row.regionPerilKey}`}
                        value={row.itvLoad}
                        onCommit={(value) => update(row.regionPerilKey, 'itvLoad', value)}
                      />
                    </td>
                    <td className="num">
                      <FactorCell
                        label={`LAE ${row.regionPerilKey}`}
                        value={row.leLoad}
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
      )}
      {overCap && (
        <div className="warning-banner">Combined uplift (growth × ITV × LAE) must stay between 0 and 20.</div>
      )}
      {error && <div className="error-banner">{error}</div>}
    </div>
  );
}
