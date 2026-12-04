/**
 * Which solver rows belong on the frontier results lists.
 *
 * Each frontier point's `layers` is every decision variable the solver tried.
 * That includes the original book and the synthetic retro menu (`retro-mkt-*`,
 * and the Florida ILW candidate). A cover that was priced and then left at a
 * zero line is still in that vector. The joint retro stack is a separate
 * object and only names covers that were actually bought.
 *
 * The results list is the book, including lines cut to zero and hedges already
 * held, plus synthetic hedges this point actually buys. Saved snapshots, fork,
 * and bounds keep the full solver vector. This filter is display-only.
 */

/** A retro weight above this is a purchase. Same cutoff the solver uses. */
export const RECOMMENDED_HEDGE_SHARE = 1e-3;

const ILW_CANDIDATE_KEY = 'cand-retro-ilw-fl';
const RETRO_MARKET_KEY_PREFIX = 'retro-mkt-';

export interface FrontierResultLayer {
  layerKey: string;
  currentShare: number;
  optimalShare: number;
}

/** A cover injected for the solve. It is not a programme on the book. */
export function isSyntheticHedgeCandidate(layer: { layerKey: string }): boolean {
  return layer.layerKey === ILW_CANDIDATE_KEY || layer.layerKey.startsWith(RETRO_MARKET_KEY_PREFIX);
}

/**
 * A synthetic cover this point actually buys. The stored status stays PLANNED.
 * A zero or dust line is not a proposal, and a book hedge is not one of these.
 */
export function isProposedSyntheticHedge(layer: { layerKey: string; optimalShare: number }): boolean {
  return isSyntheticHedgeCandidate(layer) && layer.optimalShare > RECOMMENDED_HEDGE_SHARE;
}

/**
 * Keep an original book line even when its line goes to zero.
 * Keep a synthetic hedge when this point buys it, or when the row already
 * carries a held line (an unwind of that line stays visible).
 */
export function includeInFrontierResults(layer: FrontierResultLayer): boolean {
  if (!isSyntheticHedgeCandidate(layer)) return true;
  return layer.currentShare > RECOMMENDED_HEDGE_SHARE || layer.optimalShare > RECOMMENDED_HEDGE_SHARE;
}

/** Rows for the selected point, in solver order. The source array is left unchanged. */
export function frontierResultLayers<T extends FrontierResultLayer>(layers: readonly T[]): T[] {
  return layers.filter(includeInFrontierResults);
}

/**
 * Legend keys the solver writes into `returnPeriodContributions.byLayer`.
 * Counts and collisions use the full vector, so a dropped candidate does not
 * rename a layer that stays.
 */
export function frontierContributionLabels(
  layers: readonly { layerKey: string; cedentName: string; layerName: string }[],
): string[] {
  const nameCounts = new Map<string, number>();
  for (const layer of layers) {
    nameCounts.set(layer.layerName, (nameCounts.get(layer.layerName) ?? 0) + 1);
  }
  const seen = new Set<string>();
  return layers.map((layer) => {
    const base = layer.layerName;
    let label = (nameCounts.get(base) ?? 0) > 1 ? `${layer.cedentName} · ${base}` : base;
    if (seen.has(label)) label = `${label} (${layer.layerKey})`;
    seen.add(label);
    return label;
  });
}

/** Contribution series for the rows on the results list. Other series stay out of the chart. */
export function frontierResultByLayer(
  layers: readonly (FrontierResultLayer & { cedentName: string; layerName: string })[],
  byLayer: Readonly<Record<string, number>>,
): Record<string, number> {
  const labels = frontierContributionLabels(layers);
  const kept: Record<string, number> = {};
  layers.forEach((layer, index) => {
    if (!includeInFrontierResults(layer)) return;
    const label = labels[index];
    if (Object.prototype.hasOwnProperty.call(byLayer, label)) kept[label] = byLayer[label];
  });
  return kept;
}
