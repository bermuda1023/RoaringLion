import { evalPerilModelOnLayer, type FittedPerilModel } from './paretoMath';

export type ElSource = 'unadj' | 'adj' | 'burn' | 'pareto';

export type ElWeights = Record<ElSource, number>;

export const EL_SOURCES: { id: ElSource; short: string; label: string }[] = [
  { id: 'unadj', short: 'U', label: 'Unadjusted' },
  { id: 'adj', short: 'A', label: 'Adjusted' },
  { id: 'burn', short: 'B', label: 'Burn' },
  { id: 'pareto', short: 'P', label: 'Pareto' },
];

export const DEFAULT_EL_WEIGHTS: ElWeights = { unadj: 0, adj: 100, burn: 0, pareto: 0 };

export interface BlendLayerInput {
  layerId: string;
  code: string;
  label: string;
  attachment: number;
  limit: number;
  reinstatements: number | null;
  premium: number;
}

export interface CatElRow {
  layerId: string;
  totalCatEl100M: number;
  byPeril: Record<string, number>;
  unadjustedTotal100M?: number;
  unadjustedByPeril?: Record<string, number>;
}

export interface SavedLayerPerilFit {
  layerId: string;
  peril: string;
  unadjustedWeight?: number;
  catModelWeight?: number;
  histBurnWeight?: number;
  paretoWeight?: number;
  unadjustedEl100M?: number | null;
  catModelEl100M?: number | null;
  histBurnEl100M?: number | null;
  paretoEl100M?: number | null;
  paretoModel?: string | null;
}

export interface BlendFitPayload {
  layerId: string;
  peril: string;
  unadjustedEl100M: number | null;
  catModelEl100M: number | null;
  histBurnEl100M: number | null;
  paretoEl100M: number | null;
  paretoModel: string | null;
  unadjustedWeight: number;
  catModelWeight: number;
  histBurnWeight: number;
  paretoWeight: number;
}

export interface PerilEls {
  unadj: number | null;
  adj: number | null;
  burn: number | null;
  pareto: number | null;
  paretoModel?: string | null;
}

export function weightKey(layerId: string, peril: string): string {
  return `${layerId}::${peril.toUpperCase()}`;
}

export function weightTotal(weights: ElWeights): number {
  return weights.unadj + weights.adj + weights.burn + weights.pareto;
}

/** The mix is used only when the four weights total exactly 100. */
export function blendReady(weights: ElWeights): boolean {
  return weightTotal(weights) === 100;
}

/** One source at 100% or 50%, and the other three at 0. */
export function applySourcePreset(source: ElSource, pct: 50 | 100): ElWeights {
  return { unadj: 0, adj: 0, burn: 0, pareto: 0, [source]: pct };
}

export function blendedEl100(weights: ElWeights, els: PerilEls): number | null {
  if (!blendReady(weights)) return null;
  return (
    (weights.unadj * (els.unadj ?? 0) +
      weights.adj * (els.adj ?? 0) +
      weights.burn * (els.burn ?? 0) +
      weights.pareto * (els.pareto ?? 0)) /
    100
  );
}

export function perilElsFor(
  layer: BlendLayerInput,
  peril: string,
  models: FittedPerilModel[],
  catRows: CatElRow[],
): PerilEls {
  const cat = catRows.find((row) => row.layerId === layer.layerId);
  const code = peril.toUpperCase();
  const unadj = !cat
    ? null
    : code === 'ALL'
      ? (cat.unadjustedTotal100M ?? null)
      : (cat.unadjustedByPeril?.[code] ?? 0);
  const adj = !cat ? null : code === 'ALL' ? cat.totalCatEl100M : (cat.byPeril?.[code] ?? 0);
  const model = models.find((item) => item.peril.toUpperCase() === code) ?? null;
  if (!model) {
    return { unadj, adj, burn: null, pareto: null, paretoModel: null };
  }
  const live = evalPerilModelOnLayer(model, layer.attachment, layer.limit, layer.reinstatements);
  return {
    unadj,
    adj,
    burn: live.histBurnEl100,
    pareto: live.paretoEl100,
    paretoModel: model.modelFamily,
  };
}

export function weightsFromSaved(
  layers: BlendLayerInput[],
  perils: string[],
  saved: SavedLayerPerilFit[],
): Record<string, ElWeights> {
  const next: Record<string, ElWeights> = {};
  for (const layer of layers) {
    for (const peril of perils) {
      const row = saved.find(
        (fit) => fit.layerId === layer.layerId && fit.peril.toUpperCase() === peril.toUpperCase(),
      );
      next[weightKey(layer.layerId, peril)] = row
        ? {
            unadj: Math.round((row.unadjustedWeight ?? 0) * 100),
            adj: Math.round((row.catModelWeight ?? 1) * 100),
            burn: Math.round((row.histBurnWeight ?? 0) * 100),
            pareto: Math.round((row.paretoWeight ?? 0) * 100),
          }
        : { ...DEFAULT_EL_WEIGHTS };
    }
  }
  return next;
}

export function buildFitPayloads(
  layers: BlendLayerInput[],
  perils: string[],
  weights: Record<string, ElWeights>,
  models: FittedPerilModel[],
  catRows: CatElRow[],
): BlendFitPayload[] {
  const payloads: BlendFitPayload[] = [];
  for (const layer of layers) {
    for (const peril of perils) {
      const w = weights[weightKey(layer.layerId, peril)] ?? DEFAULT_EL_WEIGHTS;
      const els = perilElsFor(layer, peril, models, catRows);
      payloads.push({
        layerId: layer.layerId,
        peril: peril.toUpperCase(),
        unadjustedEl100M: els.unadj,
        catModelEl100M: els.adj,
        histBurnEl100M: els.burn,
        paretoEl100M: els.pareto,
        paretoModel: els.paretoModel ?? null,
        unadjustedWeight: w.unadj / 100,
        catModelWeight: w.adj / 100,
        histBurnWeight: w.burn / 100,
        paretoWeight: w.pareto / 100,
      });
    }
  }
  return payloads;
}
