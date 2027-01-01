/**
 * Our limit and our premium, on one share.
 *
 * Mirrors backend/app/services/our_share.py. A Bound deal counts only layers
 * whose own status is Bound. Before that, the deal counts every open layer and
 * leaves out Declined, NTU, and Expired layers. Bound, planned, declined, NTU,
 * and expired deals use the signed line (a planned book's target is already on
 * the placed share). A stored zero stays zero. Other statuses use the signed
 * line when it is explicitly set (including explicit 0%), otherwise the estimated
 * signed line, otherwise the written line. A null/missing signed line means "not
 * signed yet" (TBD), whereas an explicit 0% signed line stays 0% and does not
 * fall back. A tower on such an open
 * deal has each tranche on its own line. A layer with no line of its own uses the contract line as typed, never the
 * average of the layers.
 * A missing share is not replaced with 100%.
 */

import { currencyMark } from './format';

export type ShareBasis = 'SIGNED' | 'ESTIMATED_SIGNED' | 'WRITTEN';

export interface ShareAmount {
  limit100: number | null;
  premium100: number | null;
  share: number | null;
  basis: ShareBasis;
  basisLabel: string;
  ourLimit: number | null;
  ourPremium: number | null;
  uniformShare: boolean;
}

export interface ShareDeal {
  programmeId?: string | null;
  status?: string | null;
  signedLine?: number | null;
  estimatedSignedLine?: number | null;
  writtenLine?: number | null;
  /** The contract lines as typed. `signedLine` and `writtenLine` are averages of the layers. */
  contractSignedLine?: number | null;
  contractWrittenLine?: number | null;
  /** False when an open deal was created without a signed line (TBD), distinguishing null from explicit 0%. */
  contractSignedLineSet?: boolean | null;
  profile?: { contractSignedLineSet?: boolean | null } | null;
  limit?: number | null;
  depositPremium?: number | null;
  graph?: { nodes?: ShareNode[] | null; edges?: ShareEdge[] | null } | null;
}

export interface ShareNode {
  nodeId?: string | null;
  nodeType?: string | null;
  params?: Record<string, unknown> | null;
}

interface ShareEdge {
  source?: string | null;
  target?: string | null;
}

const CLOSED_LAYER_STATUSES = new Set(['DECLINED', 'NTU', 'EXPIRED']);
const BOUND_DEAL_STATUSES = new Set(['BOUND', 'BOUND_FOR_OPS']);
const BOUND_LAYER_STATUSES = new Set(['BOUND', 'BOUND_FOR_OPS']);

const STATUS_LABEL: Record<string, string> = {
  SUBMISSION: 'Submission',
  INDICATIVE: 'Indicative',
  QUOTED: 'Quoted',
  AUTHORIZED: 'Authorized',
  FIRM_ORDER: 'Firm Order',
  BOUND: 'Bound',
  BOUND_FOR_OPS: 'Bound for ops',
  DECLINED: 'Declined',
  NTU: 'NTU',
  EXPIRED: 'Expired',
  PLANNED: 'Planned',
};

export interface LeftOutLayer {
  nodeId: string;
  label: string;
  status: string;
  statusLabel: string;
  limit100: number | null;
  premium100: number | null;
}

const LAYER_LIMIT_KEYS: Record<string, string> = {
  OCC_XL: 'occLimit',
  AGG_XL: 'aggLimit',
  ILW_OPTION: 'limit',
  QUOTA_SHARE: 'aggCap',
  AGG_QUOTA_SHARE: 'aggCap',
};
const SIGNED_STATUSES = new Set(['BOUND', 'BOUND_FOR_OPS', 'PLANNED', 'DECLINED', 'NTU', 'EXPIRED']);
const DUST = 1e-9;

function opt(value: unknown): number | null {
  if (value == null || (typeof value === 'string' && value.trim() === '')) return null;
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

function round6(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

function sumPresent(values: unknown[]): number | null {
  const present = values.map(opt).filter((n): n is number => n != null);
  if (!present.length) return null;
  return present.reduce((sum, n) => sum + n, 0);
}

function paramsOf(node: ShareNode | null | undefined): Record<string, unknown> {
  return node?.params ?? {};
}

function layerHundred(node: ShareNode): { limit100: number | null; premium100: number | null } {
  const kind = node.nodeType ?? '';
  const params = paramsOf(node);
  if (kind === 'CASCADING_TOWER') {
    const subs = Array.isArray(params.layers) ? (params.layers as Record<string, unknown>[]) : [];
    if (!subs.length) {
      return { limit100: opt(params.occLimit || params.limit), premium100: opt(params.depositPremium) };
    }
    return {
      limit100: sumPresent(subs.map((sub) => sub?.occLimit)),
      premium100: sumPresent(subs.map((sub) => sub?.depositPremium)),
    };
  }
  let limit: number | null = null;
  if (kind === 'SURPLUS_SHARE') {
    limit = opt(params.occLimit);
    if (limit == null) limit = opt(params.limit);
    if (limit == null) {
      const retention = opt(params.retentionLine);
      const lines = opt(params.numLines);
      if (retention != null && lines != null) limit = retention * lines;
    }
  } else {
    const key = LAYER_LIMIT_KEYS[kind] ?? 'occLimit';
    limit = opt(params[key]);
    // The event cap is the 100% limit when no aggregate cap is stored.
    if (limit == null && (kind === 'QUOTA_SHARE' || kind === 'AGG_QUOTA_SHARE')) limit = opt(params.eventCap);
    if (limit == null && !(kind in LAYER_LIMIT_KEYS)) limit = opt(params.limit);
  }
  return { limit100: limit, premium100: opt(params.depositPremium) };
}

/** The layer's own signed line. Null when it has none. */
export function placedShare(node: ShareNode | null): number | null {
  if (!node) return null;
  const params = paramsOf(node);
  if ((node.nodeType ?? '') === 'CASCADING_TOWER') {
    const subs = Array.isArray(params.layers) ? (params.layers as Record<string, unknown>[]) : [];
    if (subs.length) return opt(subs[0]?.placedShare);
  }
  return opt(params.placedShare);
}

/** The layer's own written line. Null when it has none. */
export function writtenShare(node: ShareNode | null): number | null {
  if (!node) return null;
  const params = paramsOf(node);
  return opt(params.writtenLine) ?? opt(params.authorizedLine);
}

function isLayerKind(kind: string): boolean {
  return kind in LAYER_LIMIT_KEYS || kind === 'SURPLUS_SHARE' || kind === 'CASCADING_TOWER';
}

/** The signed line typed for the contract. Returns null when explicitly unsigned/TBD (`contractSignedLineSet === false`). */
export function contractSignedLine(deal: ShareDeal): number | null {
  if (deal.contractSignedLineSet === false || deal.profile?.contractSignedLineSet === false) {
    return null;
  }
  return opt(deal.contractSignedLine) ?? opt(deal.signedLine);
}

/** The written line typed for the contract. Same rule as `contractSignedLine`. */
export function contractWrittenLine(deal: ShareDeal): number | null {
  return opt(deal.contractWrittenLine) ?? opt(deal.writtenLine);
}

function statesALine(node: ShareNode): boolean {
  const params = paramsOf(node);
  const subs = (node.nodeType ?? '') === 'CASCADING_TOWER' && Array.isArray(params.layers) ? params.layers : [];
  return [params, ...(subs as Record<string, unknown>[])].some((part) => opt(part?.placedShare) != null);
}

/** The signed line of a layer with none of its own: the contract line as typed. When no layer has
 * a line and the deal's average is zero, the deal was set to hold nothing, so it stays zero. */
function unlinedLayerShare(deal: ShareDeal): number | null {
  const line = contractSignedLine(deal);
  if (line && opt(deal.signedLine) === 0) {
    const layers = (deal.graph?.nodes ?? []).filter((node) => isLayerKind(node.nodeType ?? ''));
    if (!layers.some(statesALine)) return 0;
  }
  return line;
}

/** Bound, planned and closed deals use the signed line only. */
export function usesSignedLineOnly(status: string | null | undefined): boolean {
  return SIGNED_STATUSES.has(String(status ?? ''));
}

function foreignFeederIds(deal: ShareDeal): Set<string> {
  const programmeId = String(deal.programmeId ?? '').trim();
  const nodes = deal.graph?.nodes ?? [];
  const edges = deal.graph?.edges ?? [];
  const foreign = new Set<string>();
  const ownPriced = new Set<string>();
  if (!programmeId) return foreign;
  const byId = new Map(nodes.map((node) => [String(node.nodeId ?? ''), node]));
  for (const node of nodes) {
    if ((node.nodeType ?? '') !== 'PRICING_OUTPUT') continue;
    const params = paramsOf(node);
    const cid = String(params.contractId ?? '').trim();
    const lid = String(params.layerNodeId ?? params.layerId ?? '').trim();
    const pxId = String(node.nodeId ?? '');
    if (cid === programmeId && lid) ownPriced.add(lid);
    else if (!cid && params.unlinked !== true) {
      for (const edge of edges) {
        if (String(edge.target ?? '') !== pxId) continue;
        const src = byId.get(String(edge.source ?? ''));
        if (src && isLayerKind(src.nodeType ?? '')) ownPriced.add(String(src.nodeId ?? ''));
      }
    }
    if (!cid || cid === programmeId) continue;
    for (const edge of edges) {
      if (String(edge.target ?? '') !== pxId) continue;
      const src = byId.get(String(edge.source ?? ''));
      if (src && isLayerKind(src.nodeType ?? '')) foreign.add(String(src.nodeId ?? ''));
    }
  }
  for (const id of ownPriced) foreign.delete(id);
  return foreign;
}

export function programmeLayerCount(deal: ShareDeal): number {
  return layerNodes(deal).length;
}

function layerNodes(deal: ShareDeal): ShareNode[] {
  const skip = foreignFeederIds(deal);
  return (deal.graph?.nodes ?? []).filter((node) => {
    if (skip.has(String(node.nodeId ?? ''))) return false;
    return isLayerKind(node.nodeType ?? '');
  });
}

export interface DealStatusChangePreview {
  changing: number;
  message: string;
  refused: boolean;
}

/** What a deal-status save will do to layers. Mirrors apply_deal_status_to_layers. */
export function previewDealStatusChange(deal: ShareDeal, nextStatus: string | null | undefined): DealStatusChangePreview {
  const current = String(deal.status ?? '').toUpperCase();
  const next = String(nextStatus ?? '').toUpperCase();
  const none = { changing: 0, message: '', refused: false };
  if (!next || next === current) return none;
  const statuses = layerNodes(deal).map((node) => String(paramsOf(node).status ?? '').toUpperCase());
  const boundCount = statuses.filter((status) => BOUND_LAYER_STATUSES.has(status)).length;
  const label = STATUS_LABEL[next] ?? next;
  if (BOUND_DEAL_STATUSES.has(next)) {
    return {
      changing: 0,
      refused: true,
      message: 'Changing the deal status does not bind a layer. Use Bind and choose the layers.',
    };
  }
  if (CLOSED_LAYER_STATUSES.has(next) && boundCount > 0) {
    const noun = boundCount === 1 ? 'layer is' : 'layers are';
    return {
      changing: 0,
      refused: true,
      message: `${boundCount} ${noun} still Bound. Set the deal to an open status to unbind them before marking it ${label}.`,
    };
  }
  const leavingBound = BOUND_DEAL_STATUSES.has(current);
  const changing = statuses.filter((status) => {
    if (CLOSED_LAYER_STATUSES.has(status)) return false;
    if (BOUND_LAYER_STATUSES.has(status) && !leavingBound) return false;
    return status !== next;
  }).length;
  if (changing === 0) {
    return { changing: 0, refused: false, message: 'No open layer changes with this status.' };
  }
  const noun = changing === 1 ? 'layer' : 'layers';
  return {
    changing,
    refused: false,
    message: `Saving will change ${changing} ${noun} to ${label}.`,
  };
}

export function layerStatusCountsInDealTotal(dealStatus: string | null | undefined, layerStatus: string | null | undefined): boolean {
  const deal = String(dealStatus ?? '').toUpperCase();
  const status = String(layerStatus ?? '').toUpperCase();
  if (BOUND_DEAL_STATUSES.has(deal)) {
    if (!status) return true;
    return BOUND_LAYER_STATUSES.has(status);
  }
  if (CLOSED_LAYER_STATUSES.has(deal)) return true;
  if (CLOSED_LAYER_STATUSES.has(status)) return false;
  return true;
}

function layerCountsInDealTotal(dealStatus: string, node: ShareNode): boolean {
  return layerStatusCountsInDealTotal(dealStatus, String(paramsOf(node).status ?? ''));
}

function countingLayerNodes(deal: ShareDeal): ShareNode[] {
  const dealStatus = String(deal.status ?? '').toUpperCase();
  return layerNodes(deal).filter((node) => layerCountsInDealTotal(dealStatus, node));
}

/** Layers in the deal total: bound layers once the deal is Bound, open layers otherwise. */
export function layersCountedInDealTotal(deal: ShareDeal): ShareNode[] {
  return countingLayerNodes(deal);
}

export function layersLeftOutOfDealTotal(deal: ShareDeal): LeftOutLayer[] {
  const dealStatus = String(deal.status ?? '').toUpperCase();
  return layerNodes(deal)
    .filter((node) => !layerCountsInDealTotal(dealStatus, node))
    .map((node) => {
      const params = paramsOf(node);
      const hundred = layerHundred(node);
      const status = String(params.status ?? '').toUpperCase();
      const code = String(params.layerCode ?? '').trim();
      const name = String(params.labelName ?? node.nodeId ?? 'Layer').trim();
      return {
        nodeId: String(node.nodeId ?? ''),
        label: code ? `${code} ${name}` : name,
        status,
        statusLabel: STATUS_LABEL[status] ?? (status || 'No status'),
        limit100: hundred.limit100,
        premium100: hundred.premium100,
      };
    });
}

function effectiveStatus(deal: ShareDeal, node: ShareNode | null): string {
  const dealSt = String(deal.status ?? '').toUpperCase();
  if (node == null) return dealSt;
  if (['PLANNED', 'DECLINED', 'NTU', 'EXPIRED'].includes(dealSt)) return dealSt;
  const layerSt = String(paramsOf(node).status ?? '').toUpperCase();
  if (layerSt) return layerSt;
  return dealSt;
}

/** An open tower: each tranche on its own line, else those typed on the tower. The share is the
 * average by limit. Null for any other layer, and on a bound, planned or closed deal. */
function towerAmounts(
  deal: ShareDeal,
  node: ShareNode | null,
): { share: number; basis: ShareBasis; basisLabel: string; ourPremium: number } | null {
  const params = paramsOf(node);
  if (node?.nodeType !== 'CASCADING_TOWER' || usesSignedLineOnly(effectiveStatus(deal, node)) || !Array.isArray(params.layers)) return null;
  const shared = Object.fromEntries(
    ['estimatedSignedLine', 'writtenLine', 'authorizedLine', 'status'].filter((key) => key in params).map((key) => [key, params[key]]),
  );
  const rows = (params.layers as Record<string, unknown>[]).map((tranche) => {
    const ruled = layerShare(deal, { nodeType: 'OCC_XL', params: { ...shared, ...tranche } });
    return { ruled, share: ruled.share ?? opt(tranche.placedShare) ?? 0, limit: opt(tranche.occLimit) ?? 0, premium: opt(tranche.depositPremium) ?? 0 };
  });
  if (!rows.length || rows.every((row) => row.ruled.share == null)) return null;
  const sum = (pick: (row: (typeof rows)[number]) => number) => rows.reduce((total, row) => total + pick(row), 0);
  const limit = sum((row) => row.limit);
  const premium = sum((row) => row.premium);
  const ourPremium = sum((row) => row.premium * row.share);
  let share = rows[0].share;
  if (rows.some((row) => Math.abs(row.share - share) > 1e-12)) {
    if (limit > 1e-12) share = sum((row) => row.limit * row.share) / limit;
    else if (premium > 1e-12) share = ourPremium / premium;
    else share = sum((row) => row.share) / rows.length;
  }
  const first = rows[0].ruled;
  const oneRule = rows.every((row) => row.ruled.basis === first.basis && row.ruled.basisLabel === first.basisLabel);
  return { share, basis: first.basis, basisLabel: oneRule ? first.basisLabel : 'Our share', ourPremium };
}

export function layerShare(deal: ShareDeal, node: ShareNode | null = null): { share: number | null; basis: ShareBasis; basisLabel: string } {
  const status = effectiveStatus(deal, node);
  const tower = towerAmounts(deal, node);
  if (tower) return tower;
  const params = paramsOf(node);
  const ownPlaced = placedShare(node);
  const explicitUnsignedLayer = node != null && 'placedShare' in params && ownPlaced == null;
  const dealSigned =
    deal.contractSignedLineSet === false || deal.profile?.contractSignedLineSet === false
      ? null
      : opt(deal.signedLine);
  const placed =
    ownPlaced != null
      ? ownPlaced
      : explicitUnsignedLayer
        ? null
        : node
          ? unlinedLayerShare(deal)
          : dealSigned;
  const estimated = (node ? opt(params.estimatedSignedLine) : null) ?? opt(deal.estimatedSignedLine);
  const ownWritten = writtenShare(node);
  const explicitNoWritten = node != null && 'writtenLine' in params && ownWritten == null;
  const written =
    ownWritten != null
      ? ownWritten
      : explicitNoWritten
        ? null
        : node
          ? contractWrittenLine(deal)
          : opt(deal.writtenLine);

  if (usesSignedLineOnly(status)) {
    const boundPlaced =
      ownPlaced != null
        ? ownPlaced
        : explicitUnsignedLayer
          ? 0
          : node
            ? unlinedLayerShare(deal) ?? opt(deal.signedLine)
            : opt(deal.signedLine);
    return { share: boundPlaced, basis: 'SIGNED', basisLabel: status === 'PLANNED' ? 'Planned line' : 'Signed line' };
  }
  // Rule 1 (`C-05`): explicit signed line (including 0.0%) is authoritative; only null/TBD falls back.
  if (placed != null) return { share: placed, basis: 'SIGNED', basisLabel: 'Signed line' };
  if (estimated != null) return { share: estimated, basis: 'ESTIMATED_SIGNED', basisLabel: 'Estimated signed line' };
  if (written != null) return { share: written, basis: 'WRITTEN', basisLabel: 'Written line' };
  if (explicitUnsignedLayer && explicitNoWritten) {
    return { share: 0, basis: 'SIGNED', basisLabel: 'Signed line' };
  }
  return { share: null, basis: 'SIGNED', basisLabel: 'Signed line' };
}

/** The line a layer's losses are priced at, to bring them back to 100%. 1 where there is none to divide by. */
export function shareOfLosses(deal: ShareDeal, node: ShareNode): number {
  const share = layerShare(deal, node).share;
  return share != null && share > 1e-6 ? share : 1;
}

function amount(
  limit100: number | null,
  premium100: number | null,
  picked: { share: number | null; basis: ShareBasis; basisLabel: string },
): ShareAmount {
  return {
    limit100,
    premium100,
    share: picked.share == null ? null : round6(picked.share),
    basis: picked.basis,
    basisLabel: picked.basisLabel,
    ourLimit: limit100 != null && picked.share != null ? round6(limit100 * picked.share) : null,
    ourPremium: premium100 != null && picked.share != null ? round6(premium100 * picked.share) : null,
    uniformShare: true,
  };
}

export function layerOurAmount(deal: ShareDeal, node: ShareNode): ShareAmount {
  const hundred = layerHundred(node);
  const ours = amount(hundred.limit100, hundred.premium100, layerShare(deal, node));
  const tower = towerAmounts(deal, node);
  // The limit-weighted share is not the premium's share when the tranches differ.
  return tower && hundred.premium100 != null ? { ...ours, ourPremium: round6(tower.ourPremium) } : ours;
}

export function programmeOurAmount(deal: ShareDeal): ShareAmount {
  const layers = countingLayerNodes(deal);
  const rows = layers.map((node) => layerOurAmount(deal, node));
  let picked = layerShare(deal, null);
  if (rows.length && new Set(rows.map((row) => row.basis)).size === 1) {
    picked = { share: picked.share, basis: rows[0].basis, basisLabel: rows[0].basisLabel };
  }
  const known = rows.map((row) => row.share).filter((share): share is number => share != null);
  let uniform = known.length > 0 && known.every((share) => Math.abs(share - known[0]) <= DUST) && known.length === rows.length;
  if (!rows.length) uniform = true;

  const limitRows = rows.filter((row) => row.limit100 != null && row.share != null);
  const premiumRows = rows.filter((row) => row.premium100 != null && row.share != null);
  let limit100: number | null;
  let ourLimit: number | null;
  let premium100: number | null;
  let ourPremium: number | null;
  if (limitRows.length) {
    limit100 = round6(limitRows.reduce((sum, row) => sum + (row.limit100 ?? 0), 0));
    ourLimit = round6(limitRows.reduce((sum, row) => sum + (row.ourLimit ?? 0), 0));
  } else {
    limit100 = opt(deal.limit);
    ourLimit = limit100 != null && picked.share != null ? round6(limit100 * picked.share) : null;
  }
  if (premiumRows.length) {
    premium100 = round6(premiumRows.reduce((sum, row) => sum + (row.premium100 ?? 0), 0));
    ourPremium = round6(premiumRows.reduce((sum, row) => sum + (row.ourPremium ?? 0), 0));
  } else {
    premium100 = opt(deal.depositPremium);
    ourPremium = premium100 != null && picked.share != null ? round6(premium100 * picked.share) : null;
  }

  let shown = uniform && known.length ? known[0] : !rows.length ? picked.share : null;
  if (rows.length && !uniform) shown = null;
  let basisLabel = picked.basisLabel;
  if (rows.length && new Set(rows.map((row) => row.basis)).size > 1) basisLabel = 'Our share';
  return {
    limit100,
    premium100,
    share: shown == null ? null : round6(shown),
    basis: picked.basis,
    basisLabel,
    ourLimit,
    ourPremium,
    uniformShare: rows.length ? uniform : true,
  };
}

export function ourShareTitle(amount: ShareAmount, kind: 'limit' | 'premium', currency?: string): string {
  const hundred = kind === 'limit' ? amount.limit100 : amount.premium100;
  const noun = kind === 'limit' ? '100% limit' : '100% premium';
  const money = hundred == null ? 'not stored' : `${currencyMark(currency)}${hundred.toLocaleString('en-US', { maximumFractionDigits: 2 })}m`;
  if (amount.share == null) return `${amount.basisLabel}. ${noun} ${money}.`;
  const pct = `${(amount.share * 100).toLocaleString('en-US', { maximumFractionDigits: 2 })}%`;
  return `${noun} ${money} × ${pct} ${amount.basisLabel}.`;
}
