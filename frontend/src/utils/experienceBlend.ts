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

/** Named perils only. The mix table does not show an ALL row. */
export function individualPerils(codes: Iterable<string>): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const code of codes) {
    const peril = code.trim().toUpperCase();
    if (!peril || peril === 'ALL' || seen.has(peril)) continue;
    seen.add(peril);
    out.push(peril);
  }
  return out;
}

export interface BlendLayerInput {
  layerId: string;
  code: string;
  label: string;
  attachment: number;
  limit: number;
  reinstatements: number | null;
  premium: number;
  placedShare?: number;
}

export interface CatElRow {
  layerId: string;
  totalCatEl100M: number;
  byPeril: Record<string, number>;
  unadjustedTotal100M?: number;
  unadjustedByPeril?: Record<string, number>;
}

export interface ExtraModelBlendEntry {
  vendor: string;
  unadjustedEl100M: number | null;
  catModelEl100M: number | null;
  unadjustedWeight: number;
  catModelWeight: number;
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
  extraModels?: ExtraModelBlendEntry[];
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
  extraModels?: ExtraModelBlendEntry[];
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

export function movesOffAdjusted(weights: ElWeights): boolean {
  return weights.unadj > 0 || weights.burn > 0 || weights.pareto > 0;
}

export function blendedEl100(weights: ElWeights, els: PerilEls): number | null {
  if (!blendReady(weights)) return null;
  const sources: [number, number | null][] = [
    [weights.unadj, els.unadj],
    [weights.adj, els.adj],
    [weights.burn, els.burn],
    [weights.pareto, els.pareto],
  ];
  if (sources.some(([weight, value]) => weight > 0 && value == null)) return null;
  // Profit measures the mix against the stored adjusted cat loss, even at a zero adjusted weight.
  if (movesOffAdjusted(weights) && els.adj == null) return null;
  return sources.reduce((sum, [weight, value]) => sum + (weight * (value ?? 0)) / 100, 0);
}

/** Whole percents that add up to the rounded total, so 0.3333 three times still reads 100. */
export function percentsFromFractions(fractions: number[]): number[] {
  const scaled = fractions.map((value) => value * 100);
  const target = Math.round(scaled.reduce((sum, value) => sum + value, 0));
  const floors = scaled.map((value) => Math.floor(value + 1e-9));
  let remain = target - floors.reduce((sum, value) => sum + value, 0);
  const order = scaled
    .map((value, index) => ({ index, frac: value - Math.floor(value + 1e-9) }))
    .sort((a, b) => b.frac - a.frac || a.index - b.index);
  const out = [...floors];
  let cursor = 0;
  while (remain > 0 && order.length > 0 && cursor < order.length * 4) {
    out[order[cursor % order.length].index] += 1;
    remain -= 1;
    cursor += 1;
  }
  return out;
}

export function perilElsFor(
  layer: BlendLayerInput,
  peril: string,
  models: FittedPerilModel[],
  catRows: CatElRow[],
): PerilEls {
  const cat = catRows.find((row) => row.layerId === layer.layerId);
  const code = peril.toUpperCase();
  const unadjSplit = cat != null && Object.keys(cat.unadjustedByPeril ?? {}).length > 0;
  const adjSplit = cat != null && Object.keys(cat.byPeril ?? {}).length > 0;
  const unadj = !cat
    ? null
    : code === 'ALL'
      ? (cat.unadjustedTotal100M ?? null)
      : unadjSplit
        ? (cat.unadjustedByPeril?.[code] ?? 0)
        : (cat.unadjustedByPeril?.[code] ?? null);
  const adj = !cat
    ? null
    : code === 'ALL'
      ? cat.totalCatEl100M
      : adjSplit
        ? (cat.byPeril?.[code] ?? 0)
        : (cat.byPeril?.[code] ?? null);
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
        ? (() => {
            const [unadj, adj, burn, pareto] = percentsFromFractions([
              row.unadjustedWeight ?? 0,
              row.catModelWeight ?? 1,
              row.histBurnWeight ?? 0,
              row.paretoWeight ?? 0,
            ]);
            return { unadj, adj, burn, pareto };
          })()
        : { ...DEFAULT_EL_WEIGHTS };
    }
  }
  return next;
}

export type ExtraModelWeightsMap = Record<string, Record<string, { unadj: number; adj: number }>>;

export function extraWeightsFromSaved(
  layers: BlendLayerInput[],
  perils: string[],
  saved: SavedLayerPerilFit[],
): ExtraModelWeightsMap {
  const out: ExtraModelWeightsMap = {};
  for (const layer of layers) {
    for (const peril of perils) {
      const row = saved.find(
        (fit) => fit.layerId === layer.layerId && fit.peril.toUpperCase() === peril.toUpperCase(),
      );
      if (!row?.extraModels?.length) continue;
      const key = weightKey(layer.layerId, peril);
      const map: Record<string, { unadj: number; adj: number }> = {};
      for (const em of row.extraModels) {
        const vid = String(em.vendor || '').trim().toUpperCase();
        if (!vid) continue;
        map[vid] = {
          unadj: Math.round((em.unadjustedWeight ?? 0) * 100),
          adj: Math.round((em.catModelWeight ?? 0) * 100),
        };
      }
      if (Object.keys(map).length > 0) out[key] = map;
    }
  }
  return out;
}

export function buildFitPayloads(
  layers: BlendLayerInput[],
  perils: string[],
  weights: Record<string, ElWeights>,
  models: FittedPerilModel[],
  catRows: CatElRow[],
  extraOpts?: {
    extraWeights: ExtraModelWeightsMap;
    extraModels: ReadonlyArray<{
      id: string;
      label: string;
      active: boolean;
      elByLayerPeril?: Record<string, { unadj: number | null; adj: number | null }>;
    }>;
  },
): BlendFitPayload[] {
  const payloads: BlendFitPayload[] = [];
  for (const layer of layers) {
    for (const peril of perils) {
      const rowKey = weightKey(layer.layerId, peril);
      const w = weights[rowKey] ?? DEFAULT_EL_WEIGHTS;
      const els = perilElsFor(layer, peril, models, catRows);
      const extras: ExtraModelBlendEntry[] = [];
      if (extraOpts) {
        const rowExtra = extraOpts.extraWeights[rowKey] ?? {};
        for (const m of extraOpts.extraModels) {
          if (!m.active) continue;
          const ew = rowExtra[m.id] ?? rowExtra[m.label.toUpperCase()];
          const uPct = ew?.unadj ?? 0;
          const aPct = ew?.adj ?? 0;
          if (uPct <= 0 && aPct <= 0) continue;
          const realEl = m.elByLayerPeril?.[rowKey];
          extras.push({
            vendor: m.label.toUpperCase(),
            unadjustedEl100M: realEl?.unadj ?? null,
            catModelEl100M: realEl?.adj ?? null,
            unadjustedWeight: uPct / 100,
            catModelWeight: aPct / 100,
          });
        }
      }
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
        ...(extras.length > 0 ? { extraModels: extras } : {}),
      });
    }
  }
  return payloads;
}

/** What a weight or stored-loss save should refresh. Weight edits change expected profit only. */
export function mixSaveInvalidationKeys(
  programmeId: string,
  kind: 'weights' | 'losses',
): ReadonlyArray<readonly unknown[]> {
  const fits: readonly unknown[] = ['layerPerilFits', programmeId];
  if (kind === 'losses') return [fits];
  return [fits, ['deal-analytics', programmeId], ['deal-analytics']];
}
