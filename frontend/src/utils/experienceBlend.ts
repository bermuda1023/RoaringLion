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

/** Named top-level perils only. Excludes ALL and hyphenated Region-Peril keys (e.g. US-FL-WS). */
export function individualPerils(codes: Iterable<string>): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const code of codes) {
    const peril = code.trim().toUpperCase();
    if (!peril || peril === 'ALL' || peril.includes('-') || seen.has(peril)) continue;
    seen.add(peril);
    out.push(peril);
  }
  return out;
}

export interface BlendLayerInput {
  layerId: string;
  code: string;
  label: string;
  nodeType?: string;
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
  modelledPerils?: string[];
  byRegionPeril?: Record<string, number>;
  unadjustedByRegionPeril?: Record<string, number>;
  modelledRegionPerils?: string[];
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
  primaryVendor?: string | null;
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
  primaryVendor?: string | null;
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

export function blendedEl100(
  weights: ElWeights,
  els: PerilEls,
  hasExternalBaseline = false,
): number | null {
  if (!blendReady(weights)) return null;
  const sources: [number, number | null][] = [
    [weights.unadj, els.unadj],
    [weights.adj, els.adj],
    [weights.burn, els.burn],
    [weights.pareto, els.pareto],
  ];
  if (sources.some(([weight, value]) => weight > 0 && value == null)) return null;
  // Profit measures the mix against the stored adjusted cat loss, even at a zero adjusted weight.
  if (movesOffAdjusted(weights) && els.adj == null && !hasExternalBaseline) return null;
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

export function parentPerilOf(perilOrRp: string): string {
  const clean = perilOrRp.trim().toUpperCase();
  if (!clean.includes('-')) return clean;
  const tail = clean.split('-').pop() || clean;
  if (tail === 'SCS') return 'CS';
  if (tail === 'FR') return 'WF';
  return tail;
}

export function isRegionPerilKey(code: string): boolean {
  return code.includes('-');
}

export function perilElsFor(
  layer: BlendLayerInput,
  peril: string,
  models: FittedPerilModel[],
  catRows: CatElRow[],
): PerilEls {
  const cat = catRows.find((row) => row.layerId === layer.layerId);
  const code = peril.toUpperCase();
  if (isRegionPerilKey(code)) {
    const hasExplicitRp = Array.isArray(cat?.modelledRegionPerils) && (cat?.modelledRegionPerils?.length ?? 0) > 0;
    const rpModelled = hasExplicitRp
      ? cat!.modelledRegionPerils!.some((r) => r.toUpperCase() === code)
      : null;
    const unadjRpSplit = cat != null && Object.keys(cat.unadjustedByRegionPeril ?? {}).length > 0;
    const adjRpSplit = cat != null && Object.keys(cat.byRegionPeril ?? {}).length > 0;
    const unadj = !cat
      ? null
      : rpModelled === false
        ? null
        : rpModelled === true || unadjRpSplit
          ? (cat.unadjustedByRegionPeril?.[code] ?? 0)
          : (cat.unadjustedByRegionPeril?.[code] ?? null);
    const adj = !cat
      ? null
      : rpModelled === false
        ? null
        : rpModelled === true || adjRpSplit
          ? (cat.byRegionPeril?.[code] ?? 0)
          : (cat.byRegionPeril?.[code] ?? null);
    return { unadj, adj, burn: null, pareto: null, paretoModel: null };
  }
  const hasExplicitModelled = Array.isArray(cat?.modelledPerils) && (cat?.modelledPerils?.length ?? 0) > 0;
  const perilIsModelled = hasExplicitModelled
    ? cat!.modelledPerils!.some((p) => p.toUpperCase() === code)
    : null;
  const unadjSplit = cat != null && Object.keys(cat.unadjustedByPeril ?? {}).length > 0;
  const adjSplit = cat != null && Object.keys(cat.byPeril ?? {}).length > 0;
  const unadj = !cat
    ? null
    : code === 'ALL'
      ? (cat.unadjustedTotal100M ?? null)
      : perilIsModelled === false
        ? null
        : perilIsModelled === true || unadjSplit
          ? (cat.unadjustedByPeril?.[code] ?? 0)
          : (cat.unadjustedByPeril?.[code] ?? null);
  const adj = !cat
    ? null
    : code === 'ALL'
      ? cat.totalCatEl100M
      : perilIsModelled === false
        ? null
        : perilIsModelled === true || adjSplit
          ? (cat.byPeril?.[code] ?? 0)
          : (cat.byPeril?.[code] ?? null);
  const model = models.find((item) => item.peril.toUpperCase() === code) ?? null;
  const nonXlLayer =
    layer.nodeType === 'ILW_OPTION' ||
    layer.nodeType === 'QUOTA_SHARE' ||
    layer.nodeType === 'AGG_QUOTA_SHARE' ||
    layer.nodeType === 'SURPLUS_SHARE' ||
    layer.limit <= 0;
  if (!model || nonXlLayer) {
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

export interface SecondaryModelFallbackView {
  id: string;
  active: boolean;
  elByLayerPeril?: Record<string, { unadj: number | null; adj: number | null }>;
}

export function fallbackSecondaryVendorForUnmodelledPeril(
  layer: BlendLayerInput,
  peril: string,
  catRows?: CatElRow[],
  secondaryModels?: ReadonlyArray<SecondaryModelFallbackView>,
): string | null {
  if (!catRows || catRows.length === 0 || !secondaryModels || secondaryModels.length === 0) return null;
  const cat = catRows.find((r) => r.layerId === layer.layerId);
  if (!cat) return null;
  const pCode = peril.toUpperCase();
  if (isRegionPerilKey(pCode)) {
    const modelledRps = cat.modelledRegionPerils ?? [];
    if (modelledRps.length > 0 && modelledRps.some((r) => r.toUpperCase() === pCode)) return null;
    if (modelledRps.length === 0 && (cat.byRegionPeril?.[pCode] != null || cat.unadjustedByRegionPeril?.[pCode] != null)) {
      return null;
    }
  } else {
    if (!Array.isArray(cat.modelledPerils) || cat.modelledPerils.length === 0) return null;
    if (cat.modelledPerils.some((p) => p.toUpperCase() === pCode)) return null;
  }
  const rk = weightKey(layer.layerId, pCode);
  for (const m of secondaryModels) {
    if (!m.active) continue;
    const rel = m.elByLayerPeril?.[rk];
    if (rel && rel.adj != null) return m.id;
  }
  return null;
}

export function collectRegionPerilsByPeril(
  catRows: CatElRow[],
  secondaryModels?: ReadonlyArray<SecondaryModelFallbackView>,
  savedFits?: ReadonlyArray<SavedLayerPerilFit>,
): Record<string, string[]> {
  const byParent: Record<string, Set<string>> = {};
  const add = (rpRaw: string) => {
    const rp = rpRaw.trim().toUpperCase();
    if (!rp || !rp.includes('-')) return;
    const parent = parentPerilOf(rp);
    if (!parent || parent === 'ALL') return;
    (byParent[parent] ??= new Set()).add(rp);
  };
  for (const row of catRows) {
    for (const rp of row.modelledRegionPerils ?? []) add(rp);
    for (const rp of Object.keys(row.byRegionPeril ?? {})) add(rp);
    for (const rp of Object.keys(row.unadjustedByRegionPeril ?? {})) add(rp);
  }
  for (const m of secondaryModels ?? []) {
    if (!m.active || !m.elByLayerPeril) continue;
    for (const rk of Object.keys(m.elByLayerPeril)) {
      const idx = rk.indexOf('::');
      if (idx >= 0) add(rk.slice(idx + 2));
    }
  }
  for (const f of savedFits ?? []) {
    if (f.peril && f.peril.includes('-')) add(f.peril);
  }
  const out: Record<string, string[]> = {};
  for (const [p, set] of Object.entries(byParent)) {
    out[p] = [...set].sort();
  }
  return out;
}

function splitRowWeightsFromSaved(
  row: SavedLayerPerilFit,
  curPv: string,
): { primary: ElWeights; extras: Record<string, { unadj: number; adj: number }> } {
  const savedPv = (row.primaryVendor || '').trim().toUpperCase();
  const isSwapped = Boolean(curPv && savedPv && curPv !== savedPv && (row.extraModels?.length ?? 0) > 0);
  const swappedIn = isSwapped
    ? row.extraModels?.find((em) => String(em.vendor || '').trim().toUpperCase() === curPv)
    : undefined;

  const extraEntries: Array<{ vid: string; unadjFrac: number; adjFrac: number }> = [];
  for (const em of row.extraModels ?? []) {
    const vid = String(em.vendor || '').trim().toUpperCase();
    if (!vid || (curPv && vid === curPv)) continue;
    extraEntries.push({
      vid,
      unadjFrac: em.unadjustedWeight ?? 0,
      adjFrac: em.catModelWeight ?? 0,
    });
  }
  if (isSwapped && savedPv) {
    extraEntries.push({
      vid: savedPv,
      unadjFrac: row.unadjustedWeight ?? 0,
      adjFrac: row.catModelWeight ?? 1,
    });
  }

  const allFractions: number[] = [
    isSwapped ? (swappedIn?.unadjustedWeight ?? 0) : (row.unadjustedWeight ?? 0),
    isSwapped ? (swappedIn?.catModelWeight ?? 0) : (row.catModelWeight ?? 1),
    row.histBurnWeight ?? 0,
    row.paretoWeight ?? 0,
  ];
  for (const e of extraEntries) {
    allFractions.push(e.unadjFrac, e.adjFrac);
  }
  const pcts = percentsFromFractions(allFractions);
  const primary: ElWeights = {
    unadj: pcts[0] ?? 0,
    adj: pcts[1] ?? 0,
    burn: pcts[2] ?? 0,
    pareto: pcts[3] ?? 0,
  };
  const extras: Record<string, { unadj: number; adj: number }> = {};
  extraEntries.forEach((e, idx) => {
    extras[e.vid] = {
      unadj: pcts[4 + idx * 2] ?? 0,
      adj: pcts[4 + idx * 2 + 1] ?? 0,
    };
  });
  return { primary, extras };
}

export function weightsFromSaved(
  layers: BlendLayerInput[],
  perils: string[],
  saved: SavedLayerPerilFit[],
  currentPrimaryVendor?: string,
  catRows?: CatElRow[],
  secondaryModels?: ReadonlyArray<SecondaryModelFallbackView>,
): Record<string, ElWeights> {
  const next: Record<string, ElWeights> = {};
  const curPv = (currentPrimaryVendor || '').trim().toUpperCase();
  for (const layer of layers) {
    for (const peril of perils) {
      const row = saved.find(
        (fit) => fit.layerId === layer.layerId && fit.peril.toUpperCase() === peril.toUpperCase(),
      );
      if (!row) {
        const fbVendor = fallbackSecondaryVendorForUnmodelledPeril(layer, peril, catRows, secondaryModels);
        next[weightKey(layer.layerId, peril)] = fbVendor
          ? { unadj: 0, adj: 0, burn: 0, pareto: 0 }
          : { ...DEFAULT_EL_WEIGHTS };
        continue;
      }
      next[weightKey(layer.layerId, peril)] = splitRowWeightsFromSaved(row, curPv).primary;
    }
  }
  return next;
}

export type ExtraModelWeightsMap = Record<string, Record<string, { unadj: number; adj: number }>>;

export function extraWeightsFromSaved(
  layers: BlendLayerInput[],
  perils: string[],
  saved: SavedLayerPerilFit[],
  currentPrimaryVendor?: string,
  catRows?: CatElRow[],
  secondaryModels?: ReadonlyArray<SecondaryModelFallbackView>,
): ExtraModelWeightsMap {
  const out: ExtraModelWeightsMap = {};
  const curPv = (currentPrimaryVendor || '').trim().toUpperCase();
  for (const layer of layers) {
    for (const peril of perils) {
      const row = saved.find(
        (fit) => fit.layerId === layer.layerId && fit.peril.toUpperCase() === peril.toUpperCase(),
      );
      const key = weightKey(layer.layerId, peril);
      if (!row) {
        const fbVendor = fallbackSecondaryVendorForUnmodelledPeril(layer, peril, catRows, secondaryModels);
        if (fbVendor) {
          out[key] = { [fbVendor]: { unadj: 0, adj: 100 } };
        }
        continue;
      }
      const { extras } = splitRowWeightsFromSaved(row, curPv);
      if (Object.keys(extras).length > 0) out[key] = extras;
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
    primaryVendor?: string;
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
  const pvClean = extraOpts?.primaryVendor?.trim().toUpperCase() || null;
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
          const mVendor = m.label.replace(/\s*\(.*\)$/, '').trim().toUpperCase();
          const ew = rowExtra[m.id] ?? rowExtra[mVendor];
          const uPct = ew?.unadj ?? 0;
          const aPct = ew?.adj ?? 0;
          const realEl = m.elByLayerPeril?.[rowKey];
          extras.push({
            vendor: mVendor,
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
        ...(pvClean ? { primaryVendor: pvClean } : {}),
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
