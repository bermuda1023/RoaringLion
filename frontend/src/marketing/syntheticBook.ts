/**
 * Illustrative annual-maximum severity for a fictional coastal programme.
 * Lomax survival S(x) = (scale / (scale + x)) ** shape, with x in USD millions.
 * Expected layer loss is the integral of that survival across the window.
 * Nothing here is a vendor model, and nothing reads or writes a client book.
 */

export type PerilId = 'WS' | 'EQ' | 'FL' | 'WF' | 'CS';
export type RiskView = 'UNADJUSTED' | 'ADJUSTED';

export interface PerilSpec {
  id: PerilId;
  label: string;
  /** Lomax scale, synthetic programme ground-up, USD millions. */
  scale: number;
  /** Lomax shape. Lower is a heavier tail. */
  shape: number;
}

export const PERILS: readonly PerilSpec[] = [
  { id: 'WS', label: 'Windstorm', scale: 6.91, shape: 1.42 },
  { id: 'EQ', label: 'Earthquake', scale: 5.64, shape: 1.22 },
  { id: 'FL', label: 'Flood', scale: 7.56, shape: 1.55 },
  { id: 'WF', label: 'Wildfire', scale: 4.62, shape: 1.3 },
  { id: 'CS', label: 'Convective storm', scale: 6.98, shape: 1.75 },
];

/** Growth, insurance-to-value, and loss-adjustment expense on the adjusted view. */
export const ADJUSTED_LOADS = { growth: 1.08, itv: 1.05, lae: 1.04 } as const;

export const DEFAULT_ATTACHMENT = 40;
export const DEFAULT_LIMIT = 160;

/** Occurrence retro used only by the homepage hedge picture. */
export const STORY_HEDGE = { attachment: 80, share: 0.7, cap: 90 } as const;

const CURVE_PERIODS = [10, 25, 50, 100, 250, 500] as const;

export function severityFactor(view: RiskView): number {
  if (view === 'UNADJUSTED') return 1;
  const { growth, itv, lae } = ADJUSTED_LOADS;
  return growth * itv * lae;
}

export function groundUpQuantile(spec: PerilSpec, returnPeriod: number, factor = 1): number {
  const period = Math.max(returnPeriod, 1.0001);
  return factor * spec.scale * (Math.pow(period, 1 / spec.shape) - 1);
}

export function layerPayment(groundUp: number, attachment: number, limit: number): number {
  if (limit <= 0) return 0;
  return Math.min(limit, Math.max(0, groundUp - Math.max(0, attachment)));
}

/**
 * E[min(limit, max(0, X - attachment))] for a Lomax annual maximum.
 * Integrates the survival from the attachment to the top of the limit.
 */
export function expectedLayerLoss(
  spec: PerilSpec,
  attachment: number,
  limit: number,
  factor = 1,
): number {
  if (!(limit > 0) || !(factor > 0) || !(spec.shape > 1) || !(spec.scale > 0)) return 0;
  const low = Math.max(0, attachment) / factor;
  const high = Math.max(0, attachment + limit) / factor;
  if (high <= low) return 0;
  const coefficient = Math.pow(spec.scale, spec.shape) / (spec.shape - 1);
  const integral =
    coefficient *
    (Math.pow(spec.scale + low, 1 - spec.shape) - Math.pow(spec.scale + high, 1 - spec.shape));
  return factor * integral;
}

export interface LayerQuote {
  peril: PerilSpec;
  view: RiskView;
  factor: number;
  attachment: number;
  limit: number;
  expectedLoss: number;
  /** Expected layer loss divided by limit. This is loss on line, not premium over limit. */
  lossOnLine: number;
  lossAt100: number;
  lossAt250: number;
  groundUpAt100: number;
  groundUpAt250: number;
}

export function quoteLayer(
  spec: PerilSpec,
  attachment: number,
  limit: number,
  view: RiskView,
): LayerQuote {
  const factor = severityFactor(view);
  const expectedLoss = expectedLayerLoss(spec, attachment, limit, factor);
  const groundUpAt100 = groundUpQuantile(spec, 100, factor);
  const groundUpAt250 = groundUpQuantile(spec, 250, factor);
  return {
    peril: spec,
    view,
    factor,
    attachment,
    limit,
    expectedLoss,
    lossOnLine: limit > 0 ? expectedLoss / limit : 0,
    lossAt100: layerPayment(groundUpAt100, attachment, limit),
    lossAt250: layerPayment(groundUpAt250, attachment, limit),
    groundUpAt100,
    groundUpAt250,
  };
}

export function curvePoints(
  spec: PerilSpec,
  attachment: number,
  limit: number,
  view: RiskView,
): { period: number; loss: number }[] {
  const factor = severityFactor(view);
  return CURVE_PERIODS.map((period) => ({
    period,
    loss: layerPayment(groundUpQuantile(spec, period, factor), attachment, limit),
  }));
}

export function storyHedgeRecovery(layerLoss: number): number {
  const { attachment, share, cap } = STORY_HEDGE;
  return Math.min(cap, Math.max(0, layerLoss - attachment) * share);
}

export function formatMillions(value: number): string {
  const digits = Math.abs(value) >= 100 ? 0 : 1;
  return value.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function formatPercent(rate: number): string {
  return `${(rate * 100).toFixed(1)} percent`;
}

export function layerReadout(quote: LayerQuote): string {
  const at100 =
    quote.lossAt100 >= quote.limit - 0.05
      ? 'At 1-in-100 the layer is exhausted.'
      : `At 1-in-100 the layer pays ${formatMillions(quote.lossAt100)} million.`;
  const at250 =
    quote.lossAt250 >= quote.limit - 0.05
      ? 'At 1-in-250 the layer is exhausted.'
      : `At 1-in-250 the layer pays ${formatMillions(quote.lossAt250)} million.`;
  return `${quote.peril.label} on this window expects ${formatMillions(quote.expectedLoss)} million dollars on the largest event in a year, a loss on line of ${formatPercent(quote.lossOnLine)}. ${at100} ${at250}`;
}
