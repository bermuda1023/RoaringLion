import { useContext } from 'react';
import type { ConstraintBaselineReadout as Eval } from '../types/contracts';
import {
  baselineHeadroomLabel,
  formatBaselineCurrent,
  formatBaselineTarget,
} from '../utils/optimizerBaseline';
import { BookCurrency } from '../utils/moneyContext';

export function ConstraintBaselineChip({ ev, compact }: { ev: Eval | undefined; compact?: boolean }) {
  const currency = useContext(BookCurrency);
  if (!ev) {
    return (
      <span className="baseline-chip pending" data-testid="baseline-chip-pending">
        Current book…
      </span>
    );
  }

  const pass = ev.status === 'PASS';
  return (
    <span
      className={`baseline-chip ${pass ? 'pass' : 'breach'}`}
      data-testid={`baseline-chip-${ev.key}`}
      title={ev.detail || undefined}
    >
      <span className={`baseline-status ${pass ? 'pass' : 'breach'}`}>{pass ? 'Pass' : 'Breach'}</span>
      {!compact && (
        <span className="baseline-values">
          Book {formatBaselineCurrent(ev, currency)}
          {ev.comparator === '<=' ? ' ≤ ' : ' ≥ '}
          {formatBaselineTarget(ev, currency)}
        </span>
      )}
      <span className="baseline-delta">{baselineHeadroomLabel(ev, currency)}</span>
    </span>
  );
}