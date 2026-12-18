import { fetchJson } from '../api/client';

export type CurveFamily = 'PARETO' | 'GPD' | 'LOGNORMAL';

export interface FittedPerilModel {
  peril: string;
  modelFamily: CurveFamily;
  thresholdM: number;
  tailCapM: number | null;
  annualFrequencyLambda: number;
  alpha: number | null;
  xi: number | null;
  sigma: number | null;
  mu: number | null;
  numYears: number;
  trendedEvents: Array<{ year: number; lossM: number }>;
  /** Optional blend weights in 0..100 (default 100% Cat Model). */
  catWeightPct: number;
  burnWeightPct: number;
  paretoWeightPct: number;
}

function erfApprox(z: number): number {
  const sign = z < 0 ? -1 : 1;
  const x = Math.abs(z);
  const t = 1 / (1 + 0.3275911 * x);
  const y =
    1 -
    (((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t) *
      Math.exp(-x * x);
  return sign * y;
}

export function normalCdf(z: number): number {
  return 0.5 * (1 + erfApprox(z / Math.SQRT2));
}

function normalPdf(z: number): number {
  return Math.exp(-0.5 * z * z) / Math.sqrt(2 * Math.PI);
}

function millsRatio(a: number): number {
  if (a > 8) return a;
  const tail = Math.max(1e-15, 1 - normalCdf(a));
  return normalPdf(a) / tail;
}

/** Parent (mu, sigma) of a lognormal left-truncated at `threshold`. Matches the backend POT fit. */
export function fitTruncatedLognormal(
  exceedances: number[],
  threshold: number,
): { mu: number; sigma: number } {
  const logs = exceedances.map((x) => Math.log(Math.max(x, 1e-12)));
  const n = logs.length;
  const sampleMean = logs.reduce((s, v) => s + v, 0) / Math.max(1, n);
  const sampleVar =
    n > 1 ? logs.reduce((s, v) => s + (v - sampleMean) ** 2, 0) / (n - 1) : 0.25;
  let mu = sampleMean;
  let sigma = Math.max(0.05, Math.sqrt(Math.max(sampleVar, 1e-8)));
  const c = Math.log(Math.max(threshold, 1e-12));
  for (let i = 0; i < 40; i += 1) {
    const a = (c - mu) / sigma;
    const lam = millsRatio(a);
    const denom = Math.max(1e-6, 1 + a * lam - lam * lam);
    const sigmaNew = Math.max(0.05, Math.sqrt(Math.max(sampleVar, 1e-8) / denom));
    const muNew = sampleMean - sigmaNew * lam;
    mu = 0.5 * mu + 0.5 * muNew;
    sigma = 0.5 * sigma + 0.5 * sigmaNew;
  }
  return { mu, sigma: Math.max(0.05, sigma) };
}

/** E[min(N * severity, cap)] for N ~ Poisson(lambda). A missing cap returns lambda * severity. */
export function cappedAnnualEl(lambda: number, severity: number, annualCap: number | null): number {
  if (annualCap == null || !Number.isFinite(annualCap) || annualCap <= 0 || lambda <= 0 || severity <= 0) {
    return lambda * severity;
  }
  let expect = 0;
  let prob = Math.exp(-lambda);
  const maxK = Math.floor(lambda + 12 * Math.sqrt(Math.max(lambda, 1e-9)) + 20);
  for (let k = 0; k <= maxK; k += 1) {
    expect += Math.min(k * severity, annualCap) * prob;
    prob *= lambda / (k + 1);
    if (prob < 1e-12 && k > lambda) break;
  }
  return expect;
}

/** Evaluate a saved per-peril fitted Pareto/GPD/Lognormal parametrization + historical burn live through any layer. */
export function evalPerilModelOnLayer(
  model: FittedPerilModel,
  attachment: number,
  limit: number,
  reinstatements?: number | null,
): { histBurnEl100: number; paretoEl100: number } {
  const a = Math.max(0, attachment);
  const lim = Math.max(0, limit);
  if (lim <= 1e-9) return { histBurnEl100: 0, paretoEl100: 0 };

  // 1. Historical burn on 100% basis with per-year reinstatement annual cap
  const annualCap =
    reinstatements != null && Number.isFinite(reinstatements)
      ? lim * (1 + Math.max(0, reinstatements))
      : Number.POSITIVE_INFINITY;
  const byYear = new Map<number, number>();
  for (const ev of model.trendedEvents ?? []) {
    const l = Math.min(Math.max(ev.lossM - a, 0), lim);
    if (l > 0) {
      byYear.set(ev.year, Math.min(annualCap, (byYear.get(ev.year) ?? 0) + l));
    }
  }
  let histTotal = 0;
  byYear.forEach((v) => {
    histTotal += v;
  });
  const histBurnEl100 = Number((histTotal / Math.max(1, model.numYears)).toFixed(4));

  // 2. Analytical severity survival integral for the fitted curve
  const u = Math.max(0.01, model.thresholdM);
  const b = model.tailCapM != null ? Math.min(a + lim, model.tailCapM) : a + lim;
  if (b <= a + 1e-9) return { histBurnEl100, paretoEl100: 0 };

  let surv: (x: number) => number;
  if (model.modelFamily === 'PARETO' && model.alpha != null) {
    const al = model.alpha;
    surv = (x) => (x <= u ? 1 : (u / x) ** al);
  } else if (model.modelFamily === 'GPD' && model.xi != null && model.sigma != null) {
    const xi = model.xi;
    const sig = Math.max(1e-4, model.sigma);
    surv = (x) => {
      if (x <= u) return 1;
      const y = x - u;
      if (Math.abs(xi) < 1e-6) return Math.exp(-y / sig);
      const arg = 1 + (xi * y) / sig;
      return arg <= 0 ? 0 : arg ** (-1 / xi);
    };
  } else if (model.modelFamily === 'LOGNORMAL' && model.mu != null && model.sigma != null) {
    const mu = model.mu;
    const sig = Math.max(0.05, model.sigma);
    const rawSurv = (x: number) =>
      0.5 * (1 - erfApprox((Math.log(Math.max(x, 1e-9)) - mu) / (sig * Math.SQRT2)));
    const sU = Math.max(1e-12, rawSurv(u));
    // Conditioned on X >= u (peaks-over-threshold), matching the backend fit.
    surv = (x) => (x <= u ? 1 : Math.min(1, rawSurv(x) / sU));
  } else {
    return { histBurnEl100, paretoEl100: 0 };
  }

  const steps = 160;
  const h = (b - a) / steps;
  let sum = 0.5 * (surv(a) + surv(b));
  for (let i = 1; i < steps; i += 1) sum += surv(a + i * h);
  const integral = sum * h;
  const annualElCap =
    reinstatements != null && Number.isFinite(reinstatements)
      ? lim * (1 + Math.max(0, reinstatements))
      : null;
  const paretoEl100 = Number(cappedAnnualEl(model.annualFrequencyLambda, integral, annualElCap).toFixed(4));
  return { histBurnEl100, paretoEl100 };
}

export async function loadProgrammePerilModels(programmeId: string): Promise<FittedPerilModel[]> {
  try {
    const res = await fetchJson<{ value?: { models?: FittedPerilModel[] } }>(
      `/api/preferences/${encodeURIComponent(`peril_models::${programmeId}`)}`,
    );
    const list = res?.value?.models;
    return Array.isArray(list) ? list : [];
  } catch {
    return [];
  }
}

export async function saveProgrammePerilModels(
  programmeId: string,
  models: FittedPerilModel[],
): Promise<FittedPerilModel[]> {
  await fetchJson(`/api/preferences/${encodeURIComponent(`peril_models::${programmeId}`)}`, {
    method: 'PUT',
    body: JSON.stringify({ value: { models } }),
  });
  return models;
}
