import type { CSSProperties } from 'react';
import { CREDIT_RATING_GROUPS, CREDIT_RATINGS, withCurrentName } from '../settings/directory';

const fieldLabel: CSSProperties = { fontSize: 11, color: 'var(--text-muted)' };

export function StrictNameSelect({
  label,
  value,
  names,
  onChange,
  allowBlank = true,
}: {
  label: string;
  value: string;
  names: readonly string[];
  onChange: (next: string) => void;
  allowBlank?: boolean;
}) {
  const options = withCurrentName(names, value);
  return (
    <label style={fieldLabel}>
      {label}
      <select
        aria-label={label}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        style={{ width: '100%', marginTop: 3 }}
      >
        {allowBlank ? <option value="">Select</option> : null}
        {options.map((name) => (
          <option key={name} value={name}>{name}</option>
        ))}
      </select>
    </label>
  );
}

export function CreditRatingSelect({
  value,
  onChange,
}: {
  value: string;
  onChange: (next: string) => void;
}) {
  const legacy = value.trim() && !CREDIT_RATINGS.includes(value) ? value : '';
  return (
    <label style={fieldLabel}>
      Credit Rating
      <select
        aria-label="Credit Rating"
        data-testid="credit-rating-select"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        style={{ width: '100%', marginTop: 3 }}
      >
        {!value ? <option value="">Select credit rating</option> : null}
        {legacy ? <option value={legacy}>{legacy}</option> : null}
        {CREDIT_RATING_GROUPS.map((group) => (
          <optgroup key={group.label} label={group.label}>
            {group.options.map((rating) => (
              <option key={rating} value={rating}>{rating}</option>
            ))}
          </optgroup>
        ))}
      </select>
    </label>
  );
}
