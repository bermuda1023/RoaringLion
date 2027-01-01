/**
 * Layer-to-programme rollup calculations shared by CMS UI components.
 * Mirrors backend `compute_weighted_rarc`, `displayed_programme_rarc`, and
 * `compute_programme_loss_ratio` in `backend/app/services/contracts.py`.
 */

import { contractSignedLine, contractWrittenLine, layersCountedInDealTotal, type ShareDeal, type ShareNode } from './ourShare';

export const NO_LOSS_FILE_NOTE = 'No loss file. Expected loss is unknown, not zero.';

/** A blank programme loss file makes a priced zero unknown, unless this node is fed by the industry catalogue or another deal's book. */
export function canvasLossIsUnknown(
  graph: { nodes: Array<{ nodeId: string; nodeType: string }>; edges: Array<{ source: string; target: string }> },
  nodeId: string,
  nodeType: string,
  simSetId: string | null | undefined,
): boolean {
  if (nodeType === 'INDUSTRY_INDEX_SOURCE' || nodeType === 'PORTFOLIO_ROLLUP') return false;
  if ((simSetId || '').trim()) return false;
  const incoming = new Map<string, string[]>();
  for (const edge of graph.edges) {
    const list = incoming.get(edge.target) ?? [];
    list.push(edge.source);
    incoming.set(edge.target, list);
  }
  const byId = new Map(graph.nodes.map((node) => [node.nodeId, node.nodeType]));
  const seen = new Set<string>();
  const stack = [...(incoming.get(nodeId) ?? [])];
  while (stack.length) {
    const id = stack.pop() as string;
    if (seen.has(id)) continue;
    seen.add(id);
    const kind = byId.get(id);
    if (!kind) continue;
    if (kind === 'INDUSTRY_INDEX_SOURCE' || kind === 'PORTFOLIO_ROLLUP') return false;
    if (kind === 'LOSS_SOURCE') continue;
    stack.push(...(incoming.get(id) ?? []));
  }
  return true;
}

function optNum(value: unknown): number | null {
  if (value == null || (typeof value === 'string' && value.trim() === '')) return null;
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

function countingLayerLimit(node: ShareNode): number | null {
  const kind = node.nodeType ?? '';
  const params = node.params ?? {};
  if (kind === 'CASCADING_TOWER') {
    const subs = Array.isArray(params.layers) ? (params.layers as Record<string, unknown>[]) : [];
    if (!subs.length) return optNum(params.occLimit ?? params.limit);
    const present = subs.map((sub) => optNum(sub?.occLimit)).filter((n): n is number => n != null);
    if (!present.length) return optNum(params.occLimit ?? params.limit);
    return present.reduce((sum, n) => sum + n, 0);
  }
  const key =
    kind === 'AGG_XL' ? 'aggLimit'
    : kind === 'ILW_OPTION' ? 'limit'
    : kind === 'QUOTA_SHARE' || kind === 'AGG_QUOTA_SHARE' ? 'aggCap'
    : 'occLimit';
  let limit = optNum(params[key]);
  if (limit == null && (kind === 'QUOTA_SHARE' || kind === 'AGG_QUOTA_SHARE')) limit = optNum(params.eventCap);
  if (kind === 'SURPLUS_SHARE') {
    limit = optNum(params.occLimit) ?? optNum(params.limit);
    if (limit == null) {
      const retention = optNum(params.retentionLine);
      const lines = optNum(params.numLines);
      if (retention != null && lines != null) limit = retention * lines;
    }
  }
  return limit;
}

function countingLayerSigned(node: ShareNode, dealSigned: number | null | undefined): number {
  const params = node.params ?? {};
  if ((node.nodeType ?? '') === 'CASCADING_TOWER') {
    const subs = Array.isArray(params.layers) ? (params.layers as Record<string, unknown>[]) : [];
    const sub = subs.length ? optNum(subs[0]?.placedShare) : null;
    if (sub != null) return sub;
  }
  const placed = optNum(params.placedShare);
  if (placed != null) return placed;
  return dealSigned ?? 0;
}

function countingLayerWritten(node: ShareNode, dealWritten: number | null | undefined, signed: number): number {
  const params = node.params ?? {};
  const written = optNum(params.writtenLine) ?? optNum(params.authorizedLine);
  if (written != null) return written;
  return Math.max(dealWritten ?? 0, signed);
}

/** Entered RARC on the layers in the deal total.
 * Bound layers once the deal is Bound; open layers otherwise.
 * A typed 0% stays 0%. A layer that does not count does not supply the figure. */
export function displayedProgrammeRarc(contract: ShareDeal | null | undefined): number | null {
  if (!contract) return null;
  const layers = layersCountedInDealTotal(contract).map((node) => {
    const signed = countingLayerSigned(node, contractSignedLine(contract));
    return {
      limit: countingLayerLimit(node),
      signedLine: signed,
      writtenLine: countingLayerWritten(node, contractWrittenLine(contract), signed),
      rarcPct: optNum(node.params?.rarcPct),
    };
  });
  return computeWeightedRarc(layers);
}

export interface LayerRarcWeightInput {
  limit: number | null;
  signedLine: number | null;
  writtenLine: number | null;
  rarcPct: number | null;
}

/**
 * Line-size-weighted average RARC (in percentage points) across layers with RARC set.
 * Weighting hierarchy:
 * 1. Signed line size (`limit * signedLine`, i.e. our placed limit in $M).
 * 2. Written line size (`limit * writtenLine`) if total signed line size is 0.
 * 3. 100% layer limit (`limit`) if both signed and written line sizes are 0.
 */
export function computeWeightedRarc(layers: LayerRarcWeightInput[]): number | null {
  const withRarc = layers.filter((l) => l.rarcPct != null && l.limit != null && l.limit > 0);
  if (withRarc.length === 0) return null;

  const weightFns: Array<(l: LayerRarcWeightInput) => number> = [
    (l) => (l.limit ?? 0) * Math.max(l.signedLine ?? 0, 0),
    (l) => (l.limit ?? 0) * Math.max(l.writtenLine ?? 0, 0),
    (l) => l.limit ?? 0,
  ];

  for (const weightOf of weightFns) {
    let totalW = 0;
    let weightedSum = 0;
    for (const l of withRarc) {
      const w = weightOf(l);
      totalW += w;
      weightedSum += w * (l.rarcPct ?? 0);
    }
    if (totalW > 0) {
      return Number((weightedSum / totalW).toFixed(4));
    }
  }
  return null;
}

export interface LayerLossRatioInput {
  savedExpectedLoss?: number | null;
  savedExpectedRip?: number | null;
  savedLossRatio?: number | null;
  savedDepositPremium: number;
  savedSignedLine: number;
  liveDepositPremium: number;
  liveSignedLine: number | null;
}

/**
 * Read-only layer Loss Ratio = Adjusted Expected Loss / (Deposit Premium + Expected RIP).
 * Re-scales smoothly when deposit premium / ROL is edited in draft before saving.
 */
export function computeLayerLossRatio(input: LayerLossRatioInput): number | null {
  const {
    savedExpectedLoss,
    savedExpectedRip,
    savedLossRatio,
    savedDepositPremium,
    savedSignedLine,
    liveDepositPremium,
  } = input;
  if (liveDepositPremium <= 0) return null;
  if (savedExpectedLoss != null && savedSignedLine > 0) {
    const el100 = savedExpectedLoss / savedSignedLine;
    const rip100 = (savedExpectedRip ?? 0) / savedSignedLine;
    const liveRip100 = savedDepositPremium > 0 ? rip100 * (liveDepositPremium / savedDepositPremium) : rip100;
    const denom = liveDepositPremium + liveRip100;
    return denom > 0 ? el100 / denom : null;
  }
  if (savedLossRatio != null && Math.abs(liveDepositPremium - savedDepositPremium) < 1e-9) {
    return savedLossRatio;
  }
  return null;
}

/**
 * Programme-level Loss Ratio = sum(Our Adjusted EL) / sum(Our Deposit Premium + Our Expected RIP),
 * falling back to 100%-basis when total signed premium is 0.
 */
export function computeTotalLossRatio(layers: LayerLossRatioInput[]): number | null {
  let ourEl = 0;
  let ourIncome = 0;
  let el100Sum = 0;
  let income100Sum = 0;

  for (const l of layers) {
    if (l.savedExpectedLoss == null || l.savedSignedLine <= 0 || l.liveDepositPremium <= 0) continue;
    const el100 = l.savedExpectedLoss / l.savedSignedLine;
    const rip100 = (l.savedExpectedRip ?? 0) / l.savedSignedLine;
    const liveRip100 = l.savedDepositPremium > 0 ? rip100 * (l.liveDepositPremium / l.savedDepositPremium) : rip100;
    const income100 = l.liveDepositPremium + liveRip100;
    el100Sum += el100;
    income100Sum += income100;

    const signed = Math.max(l.liveSignedLine ?? 0, 0);
    if (signed > 0) {
      ourEl += el100 * signed;
      ourIncome += income100 * signed;
    }
  }

  if (ourIncome > 0) return ourEl / ourIncome;
  if (income100Sum > 0) return el100Sum / income100Sum;
  return null;
}
