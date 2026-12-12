export function formatServerDeltaPct(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'not available';
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(4)}%`;
}

export function formatQuantity(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'Missing';
  return new Intl.NumberFormat('en-GB', { maximumFractionDigits: 4 }).format(value);
}
