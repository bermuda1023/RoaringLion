/**
 * Shared institutional number, currency, and percentage formatters used across RoaringLion.
 * Guarantees thousands separators, proper negative sign placement (-$12.50m, never $-12.50m),
 * and consistent precision everywhere.
 */

export function fmtNum(value: number | null | undefined, decimals = 2): string {
  if (value == null || !Number.isFinite(value)) return '—';
  return value.toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

export function fmtInt(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—';
  return Math.round(value).toLocaleString('en-US');
}

/** Optimizer capacity from `/api/health`, e.g. "8 cores · 16 GB". Missing values stay blank. */
export function fmtOptimizerCompute(
  cpuCores: number | null | undefined,
  memoryGb: number | null | undefined,
): string | null {
  if (cpuCores == null || memoryGb == null || !Number.isFinite(cpuCores) || !Number.isFinite(memoryGb)) {
    return null;
  }
  const cores = Math.round(cpuCores);
  const memory = Math.round(memoryGb);
  if (cores < 1 || memory < 1) return null;
  const coreWord = cores === 1 ? 'core' : 'cores';
  return `${fmtInt(cores)} ${coreWord} · ${fmtInt(memory)} GB`;
}

/**
 * What stands before an amount. US dollars, or no currency given, keep the dollar sign. Any other
 * currency shows its code, because a bare symbol (kr, $, ¥) can belong to several currencies.
 * XXX is the label of a loss file that did not state its currency: the number stands alone.
 */
export function currencyMark(currency?: string | null): string {
  const code = (currency ?? '').trim().toUpperCase();
  if (code === 'XXX') return '';
  return code === '' || code === 'USD' ? '$' : `${code} `;
}

export function fmtMoneyM(
  value: number | null | undefined,
  decimals = 2,
  opts?: { signed?: boolean; currency?: string | null },
): string {
  if (value == null || !Number.isFinite(value)) return '—';
  // Avoid printing "-$0.00m" for tiny negative rounding residuals (Tier 4).
  const factor = Math.pow(10, decimals);
  const rounded = Math.round(value * factor) / factor;
  const safeVal = Object.is(rounded, -0) || Math.abs(rounded) === 0 ? 0 : value;
  const neg = safeVal < 0;
  const abs = Math.abs(safeVal).toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  const sign = neg ? '-' : opts?.signed && safeVal > 0 ? '+' : '';
  return `${sign}${currencyMark(opts?.currency)}${abs}m`;
}

export function fmtMoneyB(
  value: number | null | undefined,
  decimals = 2,
  opts?: { currency?: string | null },
): string {
  if (value == null || !Number.isFinite(value)) return '—';
  const factor = Math.pow(10, decimals);
  const rounded = Math.round(value * factor) / factor;
  const safeVal = Object.is(rounded, -0) || Math.abs(rounded) === 0 ? 0 : value;
  const neg = safeVal < 0;
  const abs = Math.abs(safeVal).toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return `${neg ? '-' : ''}${currencyMark(opts?.currency)}${abs}B`;
}

export interface MoneyFormat {
  /** What stands before the number: "$", or the code and a space, e.g. "EUR ". */
  mark: string;
  /** Column and field units: "$M" and "$B", or "EUR M" and "EUR B". */
  unitM: string;
  unitB: string;
  fmtMoneyM: (value: number | null | undefined, decimals?: number, opts?: { signed?: boolean; currency?: string | null }) => string;
  fmtMoneyB: (value: number | null | undefined, decimals?: number) => string;
}

const MONEY_FORMATS = new Map<string, MoneyFormat>();

/**
 * The money formatters for one deal or book. A screen takes them once from the currency the API
 * gave it, so no figure on it can fall back to dollars. The same code always gives the same object.
 */
export function moneyIn(currency?: string | null): MoneyFormat {
  const mark = currencyMark(currency);
  let format = MONEY_FORMATS.get(mark);
  if (!format) {
    format = {
      mark,
      unitM: `${mark}M`,
      unitB: `${mark}B`,
      fmtMoneyM: (value, decimals = 2, opts) => fmtMoneyM(value, decimals, { ...opts, currency: opts?.currency ?? currency }),
      fmtMoneyB: (value, decimals = 2) => fmtMoneyB(value, decimals, { currency }),
    };
    MONEY_FORMATS.set(mark, format);
  }
  return format;
}

/** A field unit from `NODE_PARAM_META`, in the deal's currency. Units that are not money stay as they are. */
export function unitIn(unit: string | undefined, currency?: string | null): string | undefined {
  if (unit === '$M') return moneyIn(currency).unitM;
  if (unit === '$B') return moneyIn(currency).unitB;
  return unit;
}

/** Format a value that is already in percentage points (e.g. 20.9 -> "20.90%"). */
export function fmtPct(
  value: number | null | undefined,
  decimals = 2,
  opts?: { signed?: boolean },
): string {
  if (value == null || !Number.isFinite(value)) return '—';
  const sign = opts?.signed && value > 0 ? '+' : '';
  return `${sign}${value.toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}%`;
}

/** Format a 0..1 ratio as a percentage (e.g. 0.2271 -> "22.71%"). */
export function fmtRatioPct(
  ratio: number | null | undefined,
  decimals = 1,
  opts?: { signed?: boolean },
): string {
  if (ratio == null || !Number.isFinite(ratio)) return '—';
  return fmtPct(ratio * 100, decimals, opts);
}

/** Format percentage-point delta (e.g. +1.25 -> "+1.25 pts"). */
export function fmtPts(value: number | null | undefined, decimals = 2): string {
  if (value == null || !Number.isFinite(value)) return '—';
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })} pts`;
}

/** Format ratio as cents per dollar (e.g. 0.367 -> "36.7¢"). */
export function fmtCents(ratio: number | null | undefined, decimals = 1, currency?: string | null): string {
  if (ratio == null || !Number.isFinite(ratio)) return '—';
  // The cent sign belongs to dollars. Elsewhere the ratio is shown per one unit of the currency.
  if (currencyMark(currency) !== '$') return fmtNum(ratio, decimals + 2);
  return `${(ratio * 100).toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}¢`;
}

/** Metadata for DAG node parameters so the inspector displays human labels, units, and % conversion. */
export interface ParamFieldMeta {
  label: string;
  unit?: '$M' | '$B' | '%' | '×' | 'count' | 'day';
  isRatioPct?: boolean; // stored as 0..1 on backend, edited as 0..100% in UI
  placeholder?: string;
}

export const NODE_PARAM_META: Record<string, ParamFieldMeta> = {
  occLimit: { label: 'Occurrence Limit', unit: '$M', placeholder: 'e.g. 50' },
  occAttachment: { label: 'Occurrence Attachment (Xs)', unit: '$M', placeholder: 'e.g. 80' },
  occFranchise: { label: 'Occurrence Franchise', unit: '$M', placeholder: '0' },
  reinstatements: { label: 'Reinstatements', unit: 'count', placeholder: 'e.g. 1' },
  ripRate: { label: 'Reinstatement Premium (RIP) Rate', unit: '%', isRatioPct: true, placeholder: 'e.g. 100' },
  depositPremium: { label: 'Deposit Premium', unit: '$M', placeholder: 'e.g. 11.5' },
  placedShare: { label: 'Placed / Signed Share', unit: '%', isRatioPct: true, placeholder: '100' },
  writtenLine: { label: 'Written Line', unit: '%', isRatioPct: true, placeholder: '100' },
  brokeragePct: { label: 'Brokerage', unit: '%', isRatioPct: true, placeholder: 'e.g. 10' },
  aggLimit: { label: 'Aggregate Limit', unit: '$M', placeholder: 'e.g. 35' },
  aggAttachment: { label: 'Aggregate Attachment (Deductible)', unit: '$M', placeholder: 'e.g. 95' },
  perEventFranchise: { label: 'Per-Event Franchise', unit: '$M', placeholder: '0' },
  perEventCap: { label: 'Per-Event Cap (Optional)', unit: '$M', placeholder: 'No cap' },
  cessionShare: { label: 'Cession Share', unit: '%', isRatioPct: true, placeholder: 'e.g. 25' },
  eventCap: { label: 'Per-Event Cap (Optional)', unit: '$M', placeholder: 'No cap' },
  aggCap: { label: 'Aggregate Cap (Optional)', unit: '$M', placeholder: 'No cap' },
  retentionLine: { label: 'Retention Line', unit: '$M', placeholder: 'e.g. 25' },
  numLines: { label: 'Number of Lines', unit: 'count', placeholder: 'e.g. 4' },
  trigger: { label: 'Industry Loss Trigger', unit: '$B', placeholder: 'e.g. 40' },
  exhaustion: { label: 'Industry Loss Exhaustion', unit: '$B', placeholder: 'Optional' },
  limit: { label: 'Limit', unit: '$M', placeholder: 'e.g. 25' },
  minOrder: { label: 'Min Event Order', unit: 'count', placeholder: '2' },
  maxOrder: { label: 'Max Event Order (Optional)', unit: 'count', placeholder: 'No max' },
  minLossThreshold: { label: 'Min Loss Threshold', unit: '$M', placeholder: '0' },
  startDay: { label: 'Start Day of Year', unit: 'day', placeholder: '1' },
  endDay: { label: 'End Day of Year', unit: 'day', placeholder: '365' },
  minLoss: { label: 'Min Loss', unit: '$M', placeholder: '0' },
  maxLoss: { label: 'Max Loss (Optional)', unit: '$M', placeholder: 'No max' },
  factor: { label: 'Uplift Factor', unit: '×', placeholder: '1.10' },
  additiveLoad: { label: 'Additive Load', unit: '$M', placeholder: '0' },
};
