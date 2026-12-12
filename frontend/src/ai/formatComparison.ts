export function formatServerDeltaPct(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'not available';
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(4)}%`;
}

/** Same quantity text the API uses inside source detail: up to four decimals, no trailing zeros. */
export function formatPlainQuantity(value: number): string {
  const text = value.toFixed(4).replace(/0+$/, '').replace(/\.$/, '');
  if (text === '' || text === '-' || text === '-0') return '0';
  return text;
}

/** Contract money is millions. Matches source detail: USD 50m. */
export function formatMillion(value: number | null | undefined, currency?: string | null): string {
  if (value == null || !Number.isFinite(value)) return 'Missing';
  const sign = value < 0 ? '-' : '';
  const amount = `${formatPlainQuantity(Math.abs(value))}m`;
  const code = (currency || '').trim();
  const body = code ? `${code} ${amount}` : amount;
  return `${sign}${body}`;
}

/** Rate levels are already percentage points. Source detail prints them with a percent sign. */
export function formatRateLevel(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'Missing';
  return `${formatPlainQuantity(value)}%`;
}

/** A rate move is the point change, matching source detail. */
export function formatRateChange(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'not available';
  return `${formatPlainQuantity(value)} percentage points`;
}

export function isRateMeasure(kind: string, unit: string): boolean {
  return kind === 'RATE' || unit === 'PCT';
}

export function formatMeasuredValue(
  value: number | null | undefined,
  kind: string,
  unit: string,
  currency?: string | null,
): string {
  if (value == null || !Number.isFinite(value)) return 'Missing';
  if (kind === 'MONEY' || unit === 'M') return formatMillion(value, currency);
  if (isRateMeasure(kind, unit)) return formatRateLevel(value);
  return formatPlainQuantity(value);
}
