import { useState } from 'react';

import { fmtRatioPct } from '../utils/format';

/** The percent typed, as a ratio. Null when it is not a number from 0 to 90. */
function typedRate(text: string): number | null {
  if (text.trim() === '') return null;
  const pct = Number(text);
  return Number.isFinite(pct) && pct >= 0 && pct <= 90 ? Number((pct / 100).toFixed(8)) : null;
}

/**
 * The contract's own brokerage rate, shown next to the average over the layers and saved as
 * `contractBrokeragePct`. Give it `key` = programme id and version so a saved value starts afresh.
 */
export function ContractBrokerageField({
  contractRate,
  layerAverage,
  isHedge,
  saving,
  error,
  onSave,
}: {
  contractRate: number | null | undefined;
  layerAverage: number;
  isHedge: boolean;
  saving: boolean;
  error?: string;
  onSave: (rate: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const rate = draft == null ? null : typedRate(draft);
  const note = { fontSize: 10.5, color: 'var(--text-muted)' } as const;
  return (
    <div
      className="kpi"
      data-testid="contract-brokerage"
      title="The contract's own brokerage rate. A layer with no rate of its own is priced at it. Changing a layer does not change it."
    >
      <div className="kpi-label">Contract brokerage</div>
      <div className="kpi-val">{isHedge ? 'none' : fmtRatioPct(contractRate, 2)}</div>
      {isHedge ? (
        <div style={note}>A hedge pays no brokerage.</div>
      ) : (
        <>
          <div style={note}>Used by layers with no rate of their own. Average over the layers: {fmtRatioPct(layerAverage, 2)}</div>
          {draft == null ? (
            <button type="button" className="btn btn-ghost" style={{ fontSize: 10.5, padding: '1px 6px' }} onClick={() => setDraft(contractRate == null ? '' : String(Number((contractRate * 100).toFixed(6))))}>
              Change
            </button>
          ) : (
            <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
              <input
                type="number"
                step="0.5"
                min={0}
                max={90}
                aria-label="Contract brokerage, percent"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                style={{ width: 64 }}
              />
              <button type="button" className="btn" style={{ fontSize: 10.5, padding: '1px 6px' }} disabled={rate == null || saving} onClick={() => rate != null && onSave(rate)}>
                {saving ? 'Saving…' : 'Save rate'}
              </button>
              <button type="button" className="btn btn-ghost" style={{ fontSize: 10.5, padding: '1px 6px' }} onClick={() => setDraft(null)}>
                Cancel
              </button>
            </div>
          )}
          {draft != null && draft.trim() !== '' && rate == null && <div style={{ ...note, color: 'var(--negative)' }}>Enter 0 to 90.</div>}
          {error && <div style={{ ...note, color: 'var(--negative)' }}>{error}</div>}
        </>
      )}
    </div>
  );
}
