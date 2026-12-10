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
  const paretoEl100 = Number((model.annualFrequencyLambda * sum * h).toFixed(4));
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
