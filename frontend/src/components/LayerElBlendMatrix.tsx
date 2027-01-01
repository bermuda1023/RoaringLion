import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type SortValue, type TableSort } from '../utils/tableSort';

export const WEIGHT_SAVE_MS = 450;
import type { FittedPerilModel } from '../utils/paretoMath';
import { moneyIn } from '../utils/format';
import {
  EL_SOURCES,
  applySourcePreset,
  blendedEl100,
  buildFitPayloads,
  collectRegionPerilsByPeril,
  extraWeightsFromSaved,
  fallbackSecondaryVendorForUnmodelledPeril,
  individualPerils,
  isRegionPerilKey,
  movesOffAdjusted,
  parentPerilOf,
  perilElsFor,
  weightKey,
  weightTotal,
  weightsFromSaved,
  type BlendFitPayload,
  type BlendLayerInput,
  type CatElRow,
  type ElSource,
  type ElWeights,
  type ExtraModelWeightsMap,
  type SavedLayerPerilFit,
} from '../utils/experienceBlend';

export interface BlendModelViewColumn {
  id: string;
  label: string;
  active: boolean;
  /** Real Rust-evaluated per-layer-peril ELs (keyed by `weightKey(layerId, peril)`). */
  elByLayerPeril?: Record<string, { unadj: number | null; adj: number | null }>;
}

type Layout = 'matrix' | 'layers' | 'perils' | 'regionPerils';
type DisplayBasis = 'USD_M' | 'LOL_PCT';

function formatElDisplay(valM: number | null, limitM: number, basis: DisplayBasis, currency?: string): string {
  if (valM == null) return '—';
  if (basis === 'LOL_PCT') {
    if (!(limitM > 0)) return '—';
    return `${((valM / limitM) * 100).toFixed(2)}%`;
  }
  return moneyIn(currency).fmtMoneyM(valM, 2);
}

function elTooltipSuffix(valM: number | null, limitM: number, basis: DisplayBasis, currency?: string): string {
  if (valM == null) return '';
  const { fmtMoneyM } = moneyIn(currency);
  if (basis === 'LOL_PCT') return ` (${fmtMoneyM(valM, 2)})`;
  if (limitM > 0) return ` (${((valM / limitM) * 100).toFixed(2)}% of ${fmtMoneyM(limitM, 1)} limit)`;
  return '';
}

function evaluateRowMix(
  layer: BlendLayerInput,
  peril: string,
  weights: ElWeights,
  extraModelWeights: Record<string, { unadj: number; adj: number }>,
  modelViews: BlendModelViewColumn[],
  models: FittedPerilModel[],
  catRows: CatElRow[],
): { els: ReturnType<typeof perilElsFor>; totalPct: number; blended: number | null; usable: boolean } {
  const els = perilElsFor(layer, peril, models, catRows);
  const key = weightKey(layer.layerId, peril);
  const extraModels = modelViews.slice(1);
  let extraWeightSum = 0;
  let hasExternalBaseline = false;
  for (const m of extraModels) {
    if (!m.active) continue;
    const ew = extraModelWeights[m.id];
    extraWeightSum += (ew?.unadj ?? 0) + (ew?.adj ?? 0);
    if (m.elByLayerPeril?.[key]?.adj != null) {
      hasExternalBaseline = true;
    }
  }
  const totalPct = weightTotal(weights) + extraWeightSum;
  if (totalPct !== 100) {
    return { els, totalPct, blended: null, usable: false };
  }
  if (extraWeightSum === 0) {
    const b = blendedEl100(weights, els, hasExternalBaseline);
    return { els, totalPct, blended: b, usable: b != null };
  }
  let sum = 0;
  const add = (pct: number, val: number | null) => {
    if (pct <= 0) return true;
    if (val == null) return false;
    sum += (pct / 100) * val;
    return true;
  };
  if (!add(weights.unadj, els.unadj)) return { els, totalPct, blended: null, usable: false };
  if (!add(weights.adj, els.adj)) return { els, totalPct, blended: null, usable: false };
  if (!add(weights.burn, els.burn)) return { els, totalPct, blended: null, usable: false };
  if (!add(weights.pareto, els.pareto)) return { els, totalPct, blended: null, usable: false };
  for (const m of extraModels) {
    if (!m.active) continue;
    const ew = extraModelWeights[m.id];
    const realEl = m.elByLayerPeril?.[key];
    if (!add(ew?.unadj ?? 0, realEl?.unadj ?? null)) return { els, totalPct, blended: null, usable: false };
    if (!add(ew?.adj ?? 0, realEl?.adj ?? null)) return { els, totalPct, blended: null, usable: false };
  }
  if (movesOffAdjusted(weights) && els.adj == null && !hasExternalBaseline) {
    return { els, totalPct, blended: null, usable: false };
  }
  return { els, totalPct, blended: sum, usable: true };
}

function mixValue(
  layer: BlendLayerInput,
  peril: string,
  column: string,
  weights: Record<string, ElWeights>,
  extraWeights: ExtraModelWeightsMap,
  modelViews: BlendModelViewColumn[],
  models: FittedPerilModel[],
  catRows: CatElRow[],
): SortValue {
  if (column === 'layer') return `${layer.code ?? ''} ${layer.label}`.trim();
  if (column === 'peril') return peril;
  const key = weightKey(layer.layerId, peril);
  const current = weights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
  const extraForRow = extraWeights[key] ?? {};
  const rowEval = evaluateRowMix(layer, peril, current, extraForRow, modelViews, models, catRows);
  if (column === 'total') return rowEval.totalPct;
  if (column === 'unadj' || column === 'adj' || column === 'burn' || column === 'pareto') return current[column];
  if (column === 'el') return rowEval.blended;
  return null;
}

function MixCells({
  layer,
  peril,
  weights,
  extraModelWeights,
  modelViews,
  models,
  catRows,
  displayBasis,
  overrideBlendedEl,
  onWeight,
  onExtraModelWeight,
  onRow,
  onExtraRow,
  currency,
}: {
  layer: BlendLayerInput;
  peril: string;
  weights: ElWeights;
  extraModelWeights: Record<string, { unadj: number; adj: number }>;
  modelViews: BlendModelViewColumn[];
  models: FittedPerilModel[];
  catRows: CatElRow[];
  displayBasis: DisplayBasis;
  overrideBlendedEl?: number | null;
  onWeight: (source: ElSource, value: number) => void;
  onExtraModelWeight: (modelId: string, kind: 'unadj' | 'adj', value: number) => void;
  onRow: (source: ElSource, pct: 50 | 100) => void;
  onExtraRow: (modelId: string, kind: 'unadj' | 'adj', pct: 50 | 100) => void;
  currency?: string;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  const extraModels = modelViews.slice(1);
  const { els, totalPct, blended: rawBlended, usable: rawReady } = evaluateRowMix(
    layer,
    peril,
    weights,
    extraModelWeights,
    modelViews,
    models,
    catRows,
  );
  const blended = overrideBlendedEl !== undefined ? overrideBlendedEl : rawBlended;
  const ready = overrideBlendedEl !== undefined ? overrideBlendedEl != null : rawReady;
  const weightsOk = overrideBlendedEl !== undefined ? true : totalPct === 100;
  const values: Record<ElSource, number | null> = {
    unadj: els.unadj,
    adj: els.adj,
    burn: els.burn,
    pareto: els.pareto,
  };
  const primarySources = EL_SOURCES.filter((s) => s.id === 'unadj' || s.id === 'adj');
  const expSources = EL_SOURCES.filter((s) => s.id === 'burn' || s.id === 'pareto');
  return (
    <>
      {primarySources.map((source) => {
        const active = weights[source.id] > 0;
        const v = values[source.id];
        return (
          <td key={source.id} className="el-mix-source-col">
            <div className="el-mix-source">
              <button
                type="button"
                className="el-mix-el"
                title={`Set this row to 100% ${source.label}${elTooltipSuffix(v, layer.limit, displayBasis, currency)}`}
                aria-label={`${layer.label} ${peril}: 100% ${source.label}`}
                onClick={() => onRow(source.id, 100)}
              >
                {formatElDisplay(v, layer.limit, displayBasis, currency)}
              </button>
              <label className={active ? 'el-mix-weight is-active' : 'el-mix-weight'}>
                <input
                  type="number"
                  min={0}
                  max={200}
                  step={1}
                  inputMode="numeric"
                  aria-label={`${layer.label} ${peril} ${source.label} weight`}
                  value={weights[source.id]}
                  onChange={(event) => {
                    const raw = event.target.value;
                    const next = raw === '' ? 0 : Math.max(0, Math.min(200, Math.round(Number(raw) || 0)));
                    onWeight(source.id, next);
                  }}
                />
                <span className="el-mix-pct" aria-hidden="true">
                  %
                </span>
              </label>
            </div>
          </td>
        );
      })}
      {extraModels.map((m) => {
        const ew = extraModelWeights[m.id] ?? { unadj: 0, adj: 0 };
        const realEl = m.active ? m.elByLayerPeril?.[weightKey(layer.layerId, peril)] : undefined;
        const mUnadj = realEl?.unadj ?? null;
        const mAdj = realEl?.adj ?? null;
        return (
          <Fragment key={m.id}>
            {(['unadj', 'adj'] as const).map((kind) => {
              const val = kind === 'unadj' ? mUnadj : mAdj;
              const pctVal = ew[kind];
              const lbl = kind === 'unadj' ? 'Unadjusted' : 'Adjusted';
              return (
                <td
                  key={`${m.id}-${kind}`}
                  className="el-mix-source-col"
                  style={m.active ? undefined : { opacity: 0.45 }}
                >
                  <div className="el-mix-source">
                    {m.active && val != null ? (
                      <button
                        type="button"
                        className="el-mix-el"
                        title={`Set this row to 100% ${m.label} ${lbl}${elTooltipSuffix(val, layer.limit, displayBasis, currency)}`}
                        aria-label={`${layer.label} ${peril}: 100% ${m.label} ${lbl}`}
                        onClick={() => onExtraRow(m.id, kind, 100)}
                      >
                        {formatElDisplay(val, layer.limit, displayBasis, currency)}
                      </button>
                    ) : (
                      <span className="el-mix-el" style={{ cursor: 'default' }}>
                        {formatElDisplay(val, layer.limit, displayBasis, currency)}
                      </span>
                    )}
                    <label className={pctVal > 0 ? 'el-mix-weight is-active' : 'el-mix-weight'}>
                      <input
                        type="number"
                        min={0}
                        max={200}
                        step={1}
                        disabled={!m.active}
                        inputMode="numeric"
                        aria-label={`${layer.label} ${peril} ${m.label} ${lbl} weight`}
                        value={m.active ? pctVal : 0}
                        onChange={(event) => {
                          const raw = event.target.value;
                          const next = raw === '' ? 0 : Math.max(0, Math.min(200, Math.round(Number(raw) || 0)));
                          onExtraModelWeight(m.id, kind, next);
                        }}
                      />
                      <span className="el-mix-pct" aria-hidden="true">
                        %
                      </span>
                    </label>
                  </div>
                </td>
              );
            })}
          </Fragment>
        );
      })}
      {expSources.map((source) => {
        const active = weights[source.id] > 0;
        const v = values[source.id];
        return (
          <td key={source.id} className="el-mix-source-col">
            <div className="el-mix-source">
              <button
                type="button"
                className="el-mix-el"
                title={`Set this row to 100% ${source.label}${elTooltipSuffix(v, layer.limit, displayBasis, currency)}`}
                aria-label={`${layer.label} ${peril}: 100% ${source.label}`}
                onClick={() => onRow(source.id, 100)}
              >
                {formatElDisplay(v, layer.limit, displayBasis, currency)}
              </button>
              <label className={active ? 'el-mix-weight is-active' : 'el-mix-weight'}>
                <input
                  type="number"
                  min={0}
                  max={200}
                  step={1}
                  inputMode="numeric"
                  aria-label={`${layer.label} ${peril} ${source.label} weight`}
                  value={weights[source.id]}
                  onChange={(event) => {
                    const raw = event.target.value;
                    const next = raw === '' ? 0 : Math.max(0, Math.min(200, Math.round(Number(raw) || 0)));
                    onWeight(source.id, next);
                  }}
                />
                <span className="el-mix-pct" aria-hidden="true">
                  %
                </span>
              </label>
            </div>
          </td>
        );
      })}
      <td className="el-mix-total-col">
        <span
          className={ready ? 'el-mix-total' : 'el-mix-total is-off'}
          data-testid={`el-mix-total-${layer.layerId}-${peril}`}
          title={
            overrideBlendedEl !== undefined
              ? 'Driven by child Region-Peril weights below'
              : !weightsOk
                ? 'Weights must total 100% before this mix is used'
                : blended == null
                  ? 'Weight placed on an unmodelled source (—); Deal Analytics falls back to the Adjusted cat model until changed'
                  : 'This mix is used for expected profit'
          }
        >
          {overrideBlendedEl !== undefined ? 'RP' : `${totalPct}%`}
        </span>
      </td>
      <td className="num" title={blended != null ? `${fmtMoneyM(blended, 2)}${elTooltipSuffix(blended, layer.limit, 'USD_M', currency)}` : undefined}>
        {formatElDisplay(blended, layer.limit, displayBasis, currency)}
      </td>
    </>
  );
}

export function LayerElBlendMatrix({
  layers,
  perils,
  models,
  catRows,
  savedFits,
  saving,
  saveError,
  onPersist,
  onRefreshLosses,
  modelViews,
  currency,
}: {
  layers: BlendLayerInput[];
  perils: string[];
  models: FittedPerilModel[];
  catRows: CatElRow[];
  savedFits: SavedLayerPerilFit[];
  saving: boolean;
  saveError: string | null;
  onPersist: (fits: BlendFitPayload[]) => void;
  onRefreshLosses?: (fits: BlendFitPayload[]) => void;
  /** The deal's currency: every amount here is a figure of that deal. */
  currency?: string;
  modelViews?: BlendModelViewColumn[];
}) {
  const { fmtMoneyM, unitM } = moneyIn(currency);
  const effectiveModelViews: BlendModelViewColumn[] = useMemo(
    () =>
      modelViews && modelViews.length > 0
        ? modelViews
        : [{ id: 'RMS', label: 'RMS', active: true }],
    [modelViews],
  );
  const primaryVendorId = useMemo(
    () => (effectiveModelViews[0]?.id || 'RMS').trim().toUpperCase(),
    [effectiveModelViews],
  );
  const activeSecondaryModels = useMemo(
    () => effectiveModelViews.slice(1).filter((m) => m.active),
    [effectiveModelViews],
  );
  const shownPerils = useMemo(() => individualPerils(perils), [perils]);
  const regionPerilsByPeril = useMemo(
    () => collectRegionPerilsByPeril(catRows, activeSecondaryModels, savedFits),
    [catRows, activeSecondaryModels, savedFits],
  );
  const allRegionPerils = useMemo(() => {
    const out: string[] = [];
    for (const p of shownPerils) {
      for (const rp of regionPerilsByPeril[p] ?? []) out.push(rp);
    }
    return out;
  }, [shownPerils, regionPerilsByPeril]);
  const allTrackableCodes = useMemo(
    () => [...shownPerils, ...allRegionPerils],
    [shownPerils, allRegionPerils],
  );

  const initialRpOverrides = useMemo(() => {
    const set = new Set<string>();
    for (const f of savedFits) {
      if (f.peril && isRegionPerilKey(f.peril)) {
        set.add(weightKey(f.layerId, parentPerilOf(f.peril)));
      }
    }
    return set;
  }, [savedFits]);

  const [rpOverrideParents, setRpOverrideParents] = useState<Set<string>>(() => new Set(initialRpOverrides));
  const rpOverrideParentsRef = useRef(rpOverrideParents);
  rpOverrideParentsRef.current = rpOverrideParents;

  const [expandedPerils, setExpandedPerils] = useState<Record<string, boolean>>({});
  const [displayBasis, setDisplayBasis] = useState<DisplayBasis>('USD_M');

  const [extraWeights, setExtraWeights] = useState<ExtraModelWeightsMap>(() =>
    extraWeightsFromSaved(layers, allTrackableCodes, savedFits, primaryVendorId, catRows, activeSecondaryModels),
  );
  const [layout, setLayout] = useState<Layout>('matrix');
  const [mixSort, setMixSort] = useState<TableSort | null>(null);
  const onMixSort = (column: string) => setMixSort((current) => toggleSort(current, column));
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const savedKey = savedFits
    .map((fit) => {
      const ex = (fit.extraModels ?? [])
        .map((em) => `${em.vendor}:${em.unadjustedWeight}:${em.catModelWeight}`)
        .join(',');
      return `${fit.layerId}:${fit.peril}:${fit.primaryVendor ?? ''}:${fit.unadjustedWeight ?? 0}:${fit.catModelWeight ?? 1}:${fit.histBurnWeight ?? 0}:${fit.paretoWeight ?? 0}:${ex}`;
    })
    .join('|');
  const unsavedFallbackSig = useMemo(() => {
    const savedRowKeys = new Set(savedFits.map((f) => weightKey(f.layerId, f.peril)));
    const parts: string[] = [];
    for (const layer of layers) {
      for (const peril of shownPerils) {
        const rk = weightKey(layer.layerId, peril);
        if (savedRowKeys.has(rk)) continue;
        const fb = fallbackSecondaryVendorForUnmodelledPeril(layer, peril, catRows, activeSecondaryModels) ?? 'PRIMARY';
        parts.push(`${rk}=${fb}`);
      }
    }
    return parts.join(',');
  }, [savedFits, layers, shownPerils, catRows, activeSecondaryModels]);
  const [weights, setWeights] = useState<Record<string, ElWeights>>(() =>
    weightsFromSaved(layers, allTrackableCodes, savedFits, primaryVendorId, catRows, activeSecondaryModels),
  );
  const gridKey = useMemo(
    () => `${primaryVendorId}::` + layers.map((layer) => layer.layerId).join('|') + shownPerils.join('|'),
    [primaryVendorId, layers, shownPerils],
  );
  const syncToken = `${gridKey}@@${savedKey}@@${unsavedFallbackSig}`;
  const seenToken = useRef(syncToken);

  const weightsRef = useRef(weights);
  const extraWeightsRef = useRef(extraWeights);
  const pendingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingPayload = useRef<{
    weights: Record<string, ElWeights>;
    extraWeights: ExtraModelWeightsMap;
    rpParents: Set<string>;
  } | null>(null);
  const lastEmitted = useRef('');
  const onPersistRef = useRef(onPersist);
  onPersistRef.current = onPersist;
  const contextRef = useRef({
    layers,
    shownPerils,
    regionPerilsByPeril,
    models,
    catRows,
    effectiveModelViews,
    primaryVendorId,
  });
  contextRef.current = {
    layers,
    shownPerils,
    regionPerilsByPeril,
    models,
    catRows,
    effectiveModelViews,
    primaryVendorId,
  };

  useEffect(() => {
    if (seenToken.current === syncToken) return;
    seenToken.current = syncToken;
    const next = weightsFromSaved(layers, allTrackableCodes, savedFits, primaryVendorId, catRows, activeSecondaryModels);
    const nextExtra = extraWeightsFromSaved(
      layers,
      allTrackableCodes,
      savedFits,
      primaryVendorId,
      catRows,
      activeSecondaryModels,
    );
    const nextRpParents = new Set(initialRpOverrides);
    weightsRef.current = next;
    extraWeightsRef.current = nextExtra;
    rpOverrideParentsRef.current = nextRpParents;
    setWeights(next);
    setExtraWeights(nextExtra);
    setRpOverrideParents(nextRpParents);
  }, [syncToken, layers, allTrackableCodes, savedFits, primaryVendorId, catRows, activeSecondaryModels, initialRpOverrides]);

  const refreshRef = useRef(onRefreshLosses);
  refreshRef.current = onRefreshLosses;
  const savedElKey = savedFits
    .map((fit) => {
      const exEls = (fit.extraModels ?? [])
        .map((em) => `${em.vendor}:${em.unadjustedEl100M ?? ''}:${em.catModelEl100M ?? ''}`)
        .join(',');
      return `${fit.layerId}:${fit.peril}:${fit.unadjustedEl100M ?? ''}:${fit.catModelEl100M ?? ''}:${fit.histBurnEl100M ?? ''}:${fit.paretoEl100M ?? ''}:${exEls}`;
    })
    .join('|');
  const liveElKey = layers
    .map((layer) =>
      allTrackableCodes
        .map((peril) => {
          const els = perilElsFor(layer, peril, models, catRows);
          const rk = weightKey(layer.layerId, peril);
          const exLive = activeSecondaryModels
            .map((m) => {
              const rel = m.elByLayerPeril?.[rk];
              return `${m.id}:${rel?.unadj ?? ''}:${rel?.adj ?? ''}`;
            })
            .join(',');
          return `${layer.layerId}:${peril}:${layer.attachment}:${layer.limit}:${els.unadj ?? ''}:${els.adj ?? ''}:${els.burn ?? ''}:${els.pareto ?? ''}:${exLive}`;
        })
        .join(','),
    )
    .join('|');

  useEffect(() => {
    if (!savedElKey || (catRows.length === 0 && models.length === 0)) return;
    const savedWeights = weightsFromSaved(layers, allTrackableCodes, savedFits, primaryVendorId, catRows, activeSecondaryModels);
    const savedExtraWeights = extraWeightsFromSaved(layers, allTrackableCodes, savedFits, primaryVendorId, catRows, activeSecondaryModels);
    const drafts = buildFitPayloads(
      layers,
      allTrackableCodes,
      savedWeights,
      models,
      catRows,
      activeSecondaryModels.length > 0
        ? { primaryVendor: primaryVendorId, extraWeights: savedExtraWeights, extraModels: activeSecondaryModels }
        : undefined,
    );
    const moved = (saved: number | null | undefined, live: number | null) =>
      live == null ? saved != null : saved == null || Math.abs(saved - live) >= 1e-4;
    const stale = drafts.filter((draft) => {
      const prev = savedFits.find((fit) => fit.layerId === draft.layerId && fit.peril.toUpperCase() === draft.peril);
      if (!prev) return false;
      const extraMoved = (draft.extraModels ?? []).some((em) => {
        const prevEm = (prev.extraModels ?? []).find(
          (pem) => String(pem.vendor || '').trim().toUpperCase() === em.vendor.toUpperCase(),
        );
        return (
          moved(prevEm?.unadjustedEl100M, em.unadjustedEl100M) ||
          moved(prevEm?.catModelEl100M, em.catModelEl100M)
        );
      });
      return (
        moved(prev.unadjustedEl100M, draft.unadjustedEl100M) ||
        moved(prev.catModelEl100M, draft.catModelEl100M) ||
        moved(prev.histBurnEl100M, draft.histBurnEl100M) ||
        moved(prev.paretoEl100M, draft.paretoEl100M) ||
        extraMoved
      );
    });
    if (stale.length > 0) refreshRef.current?.(stale);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [savedElKey, liveElKey]);

  const emitRef = useRef<
    (next: Record<string, ElWeights>, nextExtra: ExtraModelWeightsMap, nextRpParents: Set<string>) => void
  >(() => {});
  emitRef.current = (next, nextExtra, nextRpParents) => {
    const ctx = contextRef.current;
    const secondaryModels = ctx.effectiveModelViews.slice(1).filter((m) => m.active);
    const extraOpts =
      secondaryModels.length > 0 || ctx.primaryVendorId
        ? { primaryVendor: ctx.primaryVendorId, extraWeights: nextExtra, extraModels: secondaryModels }
        : undefined;
    const payload = buildFitPayloads(ctx.layers, ctx.shownPerils, next, ctx.models, ctx.catRows, extraOpts);
    for (const layer of ctx.layers) {
      for (const peril of ctx.shownPerils) {
        if (!nextRpParents.has(weightKey(layer.layerId, peril))) continue;
        const rps = ctx.regionPerilsByPeril[peril] ?? [];
        if (rps.length > 0) {
          payload.push(...buildFitPayloads([layer], rps, next, ctx.models, ctx.catRows, extraOpts));
        }
      }
    }
    const key = JSON.stringify(payload);
    if (key === lastEmitted.current) return;
    lastEmitted.current = key;
    onPersistRef.current(payload);
  };

  const clearPending = () => {
    if (pendingTimer.current != null) clearTimeout(pendingTimer.current);
    pendingTimer.current = null;
    pendingPayload.current = null;
  };

  const persistNow = (
    next: Record<string, ElWeights>,
    nextExtra: ExtraModelWeightsMap = extraWeightsRef.current,
    nextRpParents: Set<string> = rpOverrideParentsRef.current,
  ) => {
    clearPending();
    weightsRef.current = next;
    extraWeightsRef.current = nextExtra;
    rpOverrideParentsRef.current = nextRpParents;
    setWeights(next);
    setExtraWeights(nextExtra);
    setRpOverrideParents(nextRpParents);
    emitRef.current(next, nextExtra, nextRpParents);
  };

  const persistDebounced = (
    next: Record<string, ElWeights>,
    nextExtra: ExtraModelWeightsMap = extraWeightsRef.current,
    nextRpParents: Set<string> = rpOverrideParentsRef.current,
  ) => {
    weightsRef.current = next;
    extraWeightsRef.current = nextExtra;
    rpOverrideParentsRef.current = nextRpParents;
    setWeights(next);
    setExtraWeights(nextExtra);
    setRpOverrideParents(nextRpParents);
    pendingPayload.current = { weights: next, extraWeights: nextExtra, rpParents: nextRpParents };
    if (pendingTimer.current != null) clearTimeout(pendingTimer.current);
    pendingTimer.current = setTimeout(() => {
      pendingTimer.current = null;
      const queued = pendingPayload.current;
      pendingPayload.current = null;
      if (queued) emitRef.current(queued.weights, queued.extraWeights, queued.rpParents);
    }, WEIGHT_SAVE_MS);
  };

  useEffect(() => {
    return () => {
      if (pendingTimer.current == null) return;
      clearTimeout(pendingTimer.current);
      pendingTimer.current = null;
      const queued = pendingPayload.current;
      pendingPayload.current = null;
      if (queued) emitRef.current(queued.weights, queued.extraWeights, queued.rpParents);
    };
  }, []);

  /** Ensure sibling region-perils for (layerId, parentPeril) inherit parent weights before editing one child. */
  const seedSiblingRegionPerils = (
    layerId: string,
    rpCode: string,
    baseWeights: Record<string, ElWeights>,
    baseExtra: ExtraModelWeightsMap,
    baseRpParents: Set<string>,
  ) => {
    const parent = parentPerilOf(rpCode);
    const parentKey = weightKey(layerId, parent);
    const nextWeights = { ...baseWeights };
    const nextExtra = { ...baseExtra };
    const nextParents = new Set(baseRpParents);
    if (!nextParents.has(parentKey)) {
      const parentW = baseWeights[parentKey] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
      const parentEx = baseExtra[parentKey];
      for (const sibling of regionPerilsByPeril[parent] ?? []) {
        const sk = weightKey(layerId, sibling);
        nextWeights[sk] = { ...parentW };
        if (parentEx) {
          nextExtra[sk] = Object.fromEntries(
            Object.entries(parentEx).map(([k, v]) => [k, { ...v }]),
          );
        } else {
          delete nextExtra[sk];
        }
      }
      nextParents.add(parentKey);
    }
    return { nextWeights, nextExtra, nextParents };
  };

  const setColumn = (source: ElSource, pct: 50 | 100) => {
    const preset = applySourcePreset(source, pct);
    const next: Record<string, ElWeights> = {};
    const nextExtra: ExtraModelWeightsMap = {};
    const zeroPrimary: ElWeights = { unadj: 0, adj: 0, burn: 0, pareto: 0 };
    for (const layer of layers) {
      for (const peril of shownPerils) {
        const rk = weightKey(layer.layerId, peril);
        if (pct === 100 && (source === 'adj' || source === 'unadj')) {
          const els = perilElsFor(layer, peril, models, catRows);
          if (els[source] == null) {
            const fbVendor = fallbackSecondaryVendorForUnmodelledPeril(
              layer,
              peril,
              catRows,
              activeSecondaryModels,
            );
            if (fbVendor) {
              const fbModel = activeSecondaryModels.find((m) => m.id === fbVendor);
              const fbEl = fbModel?.elByLayerPeril?.[rk];
              const useUnadj = source === 'unadj' && fbEl?.unadj != null;
              next[rk] = { ...zeroPrimary };
              nextExtra[rk] = {
                [fbVendor]: { unadj: useUnadj ? 100 : 0, adj: useUnadj ? 0 : 100 },
              };
              continue;
            }
          }
        }
        next[rk] = { ...preset };
      }
    }
    persistNow(next, nextExtra, new Set());
  };

  const setDefaultAdjusted = () => {
    const next: Record<string, ElWeights> = {};
    const nextExtra: ExtraModelWeightsMap = {};
    for (const layer of layers) {
      for (const peril of shownPerils) {
        const rk = weightKey(layer.layerId, peril);
        const fbVendor = fallbackSecondaryVendorForUnmodelledPeril(layer, peril, catRows, activeSecondaryModels);
        if (fbVendor) {
          next[rk] = { unadj: 0, adj: 0, burn: 0, pareto: 0 };
          nextExtra[rk] = { [fbVendor]: { unadj: 0, adj: 100 } };
        } else {
          next[rk] = { unadj: 0, adj: 100, burn: 0, pareto: 0 };
        }
      }
    }
    persistNow(next, nextExtra, new Set());
  };

  const setExtraColumn = (modelId: string, kind: 'unadj' | 'adj', pct: 50 | 100) => {
    const zeroPrimary: ElWeights = { unadj: 0, adj: 0, burn: 0, pareto: 0 };
    const next: Record<string, ElWeights> = {};
    const nextExtra: ExtraModelWeightsMap = {};
    const targetModel = activeSecondaryModels.find((m) => m.id === modelId);
    for (const layer of layers) {
      for (const peril of shownPerils) {
        const rk = weightKey(layer.layerId, peril);
        const targetEl = targetModel?.elByLayerPeril?.[rk]?.[kind] ?? null;
        if (pct === 100 && targetEl == null) {
          const primaryEls = perilElsFor(layer, peril, models, catRows);
          if (primaryEls[kind] != null) {
            next[rk] = applySourcePreset(kind, 100);
            continue;
          }
          if (primaryEls.adj != null) {
            next[rk] = applySourcePreset('adj', 100);
            continue;
          }
          const otherModel = activeSecondaryModels.find(
            (m) => m.id !== modelId && (m.elByLayerPeril?.[rk]?.[kind] ?? m.elByLayerPeril?.[rk]?.adj) != null,
          );
          if (otherModel) {
            const oEl = otherModel.elByLayerPeril?.[rk];
            const useUnadj = kind === 'unadj' && oEl?.unadj != null;
            next[rk] = { ...zeroPrimary };
            nextExtra[rk] = {
              [otherModel.id]: { unadj: useUnadj ? 100 : 0, adj: useUnadj ? 0 : 100 },
            };
            continue;
          }
        }
        next[rk] = { ...zeroPrimary };
        nextExtra[rk] = { [modelId]: { unadj: kind === 'unadj' ? pct : 0, adj: kind === 'adj' ? pct : 0 } };
      }
    }
    persistNow(next, nextExtra, new Set());
  };

  /** Apply a 100% preset across ALL layers for one specific peril or region-peril (By peril / By region-peril views). */
  const setGroupAllLayers = (code: string, target: { kind: 'primary'; source: ElSource } | { kind: 'extra'; modelId: string; mode: 'unadj' | 'adj' }) => {
    let nextWeights = { ...weightsRef.current };
    let nextExtra = { ...extraWeightsRef.current };
    let nextParents = new Set(rpOverrideParentsRef.current);
    const isRp = isRegionPerilKey(code);
    for (const layer of layers) {
      if (isRp) {
        const seeded = seedSiblingRegionPerils(layer.layerId, code, nextWeights, nextExtra, nextParents);
        nextWeights = seeded.nextWeights;
        nextExtra = seeded.nextExtra;
        nextParents = seeded.nextParents;
      } else {
        nextParents.delete(weightKey(layer.layerId, code));
      }
      const rk = weightKey(layer.layerId, code);
      if (target.kind === 'primary') {
        const els = perilElsFor(layer, code, models, catRows);
        if ((target.source === 'adj' || target.source === 'unadj') && els[target.source] == null) {
          const fb = fallbackSecondaryVendorForUnmodelledPeril(layer, code, catRows, activeSecondaryModels);
          if (fb) {
            nextWeights[rk] = { unadj: 0, adj: 0, burn: 0, pareto: 0 };
            nextExtra[rk] = { [fb]: { unadj: target.source === 'unadj' ? 100 : 0, adj: target.source === 'unadj' ? 0 : 100 } };
            continue;
          }
        }
        nextWeights[rk] = applySourcePreset(target.source, 100);
        delete nextExtra[rk];
      } else {
        const m = activeSecondaryModels.find((x) => x.id === target.modelId);
        const mEl = m?.elByLayerPeril?.[rk]?.[target.mode] ?? null;
        if (mEl == null) {
          const pEls = perilElsFor(layer, code, models, catRows);
          if (pEls[target.mode] != null) {
            nextWeights[rk] = applySourcePreset(target.mode, 100);
            delete nextExtra[rk];
            continue;
          }
        }
        nextWeights[rk] = { unadj: 0, adj: 0, burn: 0, pareto: 0 };
        nextExtra[rk] = { [target.modelId]: { unadj: target.mode === 'unadj' ? 100 : 0, adj: target.mode === 'adj' ? 100 : 0 } };
      }
    }
    persistNow(nextWeights, nextExtra, nextParents);
  };

  const setRow = (layerId: string, peril: string, source: ElSource, pct: 50 | 100) => {
    const key = weightKey(layerId, peril);
    if (isRegionPerilKey(peril)) {
      const { nextWeights, nextExtra, nextParents } = seedSiblingRegionPerils(
        layerId,
        peril,
        weightsRef.current,
        extraWeightsRef.current,
        rpOverrideParentsRef.current,
      );
      nextWeights[key] = applySourcePreset(source, pct);
      delete nextExtra[key];
      persistNow(nextWeights, nextExtra, nextParents);
      return;
    }
    const nextExtra = { ...extraWeightsRef.current };
    delete nextExtra[key];
    const nextParents = new Set(rpOverrideParentsRef.current);
    nextParents.delete(key);
    persistNow({ ...weightsRef.current, [key]: applySourcePreset(source, pct) }, nextExtra, nextParents);
  };

  const setExtraRow = (layerId: string, peril: string, modelId: string, kind: 'unadj' | 'adj', pct: 50 | 100) => {
    const key = weightKey(layerId, peril);
    if (isRegionPerilKey(peril)) {
      const { nextWeights, nextExtra, nextParents } = seedSiblingRegionPerils(
        layerId,
        peril,
        weightsRef.current,
        extraWeightsRef.current,
        rpOverrideParentsRef.current,
      );
      nextWeights[key] = { unadj: 0, adj: 0, burn: 0, pareto: 0 };
      nextExtra[key] = { [modelId]: { unadj: kind === 'unadj' ? pct : 0, adj: kind === 'adj' ? pct : 0 } };
      persistNow(nextWeights, nextExtra, nextParents);
      return;
    }
    const nextExtra: ExtraModelWeightsMap = {
      ...extraWeightsRef.current,
      [key]: { [modelId]: { unadj: kind === 'unadj' ? pct : 0, adj: kind === 'adj' ? pct : 0 } },
    };
    const nextParents = new Set(rpOverrideParentsRef.current);
    nextParents.delete(key);
    persistNow({ ...weightsRef.current, [key]: { unadj: 0, adj: 0, burn: 0, pareto: 0 } }, nextExtra, nextParents);
  };

  const setCell = (layerId: string, peril: string, source: ElSource, value: number) => {
    const key = weightKey(layerId, peril);
    if (isRegionPerilKey(peril)) {
      const { nextWeights, nextExtra, nextParents } = seedSiblingRegionPerils(
        layerId,
        peril,
        weightsRef.current,
        extraWeightsRef.current,
        rpOverrideParentsRef.current,
      );
      const current = nextWeights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
      nextWeights[key] = { ...current, [source]: value };
      persistDebounced(nextWeights, nextExtra, nextParents);
      return;
    }
    const currentWeights = weightsRef.current;
    const current = currentWeights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
    const nextParents = new Set(rpOverrideParentsRef.current);
    nextParents.delete(key);
    persistDebounced({ ...currentWeights, [key]: { ...current, [source]: value } }, extraWeightsRef.current, nextParents);
  };

  const setExtraCell = (layerId: string, peril: string, modelId: string, kind: 'unadj' | 'adj', value: number) => {
    const key = weightKey(layerId, peril);
    if (isRegionPerilKey(peril)) {
      const { nextWeights, nextExtra, nextParents } = seedSiblingRegionPerils(
        layerId,
        peril,
        weightsRef.current,
        extraWeightsRef.current,
        rpOverrideParentsRef.current,
      );
      nextExtra[key] = {
        ...(nextExtra[key] ?? {}),
        [modelId]: {
          unadj: nextExtra[key]?.[modelId]?.unadj ?? 0,
          adj: nextExtra[key]?.[modelId]?.adj ?? 0,
          [kind]: value,
        },
      };
      persistDebounced(nextWeights, nextExtra, nextParents);
      return;
    }
    const prev = extraWeightsRef.current;
    const nextExtra: ExtraModelWeightsMap = {
      ...prev,
      [key]: {
        ...(prev[key] ?? {}),
        [modelId]: {
          unadj: prev[key]?.[modelId]?.unadj ?? 0,
          adj: prev[key]?.[modelId]?.adj ?? 0,
          [kind]: value,
        },
      },
    };
    const nextParents = new Set(rpOverrideParentsRef.current);
    nextParents.delete(key);
    persistDebounced(weightsRef.current, nextExtra, nextParents);
  };

  const sortedLayers = useMemo(() => {
    if (!mixSort || mixSort.column === 'peril') return layers;
    return sortBy(layers, mixSort, (layer, column) => {
      if (column === 'layer') {
        return mixValue(layer, shownPerils[0] ?? '', column, weights, extraWeights, effectiveModelViews, models, catRows);
      }
      let sum = 0;
      let any = false;
      for (const peril of shownPerils) {
        const value = mixValue(layer, peril, column, weights, extraWeights, effectiveModelViews, models, catRows);
        if (typeof value === 'number') {
          sum += value;
          any = true;
        }
      }
      return any ? sum : null;
    });
  }, [layers, mixSort, shownPerils, weights, extraWeights, effectiveModelViews, models, catRows]);

  const perilsFor = (layer: BlendLayerInput) => {
    if (!mixSort || mixSort.column === 'layer') return shownPerils;
    return sortBy(shownPerils, mixSort, (peril, column) =>
      mixValue(layer, peril, column, weights, extraWeights, effectiveModelViews, models, catRows),
    );
  };

  if (layers.length === 0 || shownPerils.length === 0) return null;

  const head = (includeLayer: boolean, includePeril = true) => {
    const primarySources = EL_SOURCES.filter((s) => s.id === 'unadj' || s.id === 'adj');
    const expSources = EL_SOURCES.filter((s) => s.id === 'burn' || s.id === 'pareto');
    const extraModels = effectiveModelViews.slice(1);
    return (
      <>
        <tr>
          {includeLayer && (
            <SortableTh column="layer" sort={mixSort} onSort={onMixSort} rowSpan={2} style={{ verticalAlign: 'bottom' }}>Layer</SortableTh>
          )}
          {includePeril && (
            <SortableTh column="peril" sort={mixSort} onSort={onMixSort} rowSpan={2} style={{ verticalAlign: 'bottom' }}>Peril</SortableTh>
          )}
          {effectiveModelViews.map((m) => (
            <th
              key={m.id}
              colSpan={2}
              style={{
                textAlign: 'center',
                borderBottom: '1px solid var(--border-strong)',
                borderLeft: '1px solid var(--border)',
                opacity: m.active ? 1 : 0.5,
                color: m.active ? 'var(--text)' : 'var(--text-muted)',
              }}
            >
              {m.label}
            </th>
          ))}
          <th
            colSpan={2}
            style={{
              textAlign: 'center',
              borderBottom: '1px solid var(--border-strong)',
              borderLeft: '1px solid var(--border)',
            }}
          >
            Experience
          </th>
          <SortableTh column="total" sort={mixSort} onSort={onMixSort} rowSpan={2} className="el-mix-total-col" style={{ verticalAlign: 'bottom', borderLeft: '1px solid var(--border)' }}>Total</SortableTh>
          <SortableTh column="el" sort={mixSort} onSort={onMixSort} rowSpan={2} className="num" style={{ verticalAlign: 'bottom' }}>
            {displayBasis === 'LOL_PCT' ? 'Mix LOL' : 'Mix EL'}
          </SortableTh>
        </tr>
        <tr>
          {primarySources.map((source, idx) => (
            <SortableTh
              key={source.id}
              column={source.id}
              sort={mixSort}
              onSort={onMixSort}
              className="el-mix-source-col"
              splitSort
              style={idx === 0 ? { borderLeft: '1px solid var(--border)' } : undefined}
            >
              <div className="el-mix-colhead">
                <span className="el-mix-coltitle">{source.label}</span>
                <span className="el-mix-pills" role="group" aria-label={`${source.label} for every row`}>
                  <button
                    type="button"
                    aria-label={`Set every layer and peril to 100% ${source.label}`}
                    onClick={() => setColumn(source.id, 100)}
                  >
                    100%
                  </button>
                  <button
                    type="button"
                    aria-label={`Set every layer and peril to 50% ${source.label}`}
                    onClick={() => setColumn(source.id, 50)}
                  >
                    50%
                  </button>
                </span>
              </div>
            </SortableTh>
          ))}
          {extraModels.map((m) => (
            <Fragment key={m.id}>
              <th className="el-mix-source-col" style={{ borderLeft: '1px solid var(--border)', opacity: m.active ? 1 : 0.45 }}>
                <div className="el-mix-colhead">
                  <span className="el-mix-coltitle">Unadjusted</span>
                  {m.active && (
                    <span className="el-mix-pills" role="group" aria-label={`${m.label} Unadjusted for every row`}>
                      <button type="button" aria-label={`Set every layer and peril to 100% ${m.label} Unadjusted`} onClick={() => setExtraColumn(m.id, 'unadj', 100)}>100%</button>
                      <button type="button" aria-label={`Set every layer and peril to 50% ${m.label} Unadjusted`} onClick={() => setExtraColumn(m.id, 'unadj', 50)}>50%</button>
                    </span>
                  )}
                </div>
              </th>
              <th className="el-mix-source-col" style={{ opacity: m.active ? 1 : 0.45 }}>
                <div className="el-mix-colhead">
                  <span className="el-mix-coltitle">Adjusted</span>
                  {m.active && (
                    <span className="el-mix-pills" role="group" aria-label={`${m.label} Adjusted for every row`}>
                      <button type="button" aria-label={`Set every layer and peril to 100% ${m.label} Adjusted`} onClick={() => setExtraColumn(m.id, 'adj', 100)}>100%</button>
                      <button type="button" aria-label={`Set every layer and peril to 50% ${m.label} Adjusted`} onClick={() => setExtraColumn(m.id, 'adj', 50)}>50%</button>
                    </span>
                  )}
                </div>
              </th>
            </Fragment>
          ))}
          {expSources.map((source, idx) => (
            <SortableTh
              key={source.id}
              column={source.id}
              sort={mixSort}
              onSort={onMixSort}
              className="el-mix-source-col"
              splitSort
              style={idx === 0 ? { borderLeft: '1px solid var(--border)' } : undefined}
            >
              <div className="el-mix-colhead">
                <span className="el-mix-coltitle">{source.label}</span>
                <span className="el-mix-pills" role="group" aria-label={`${source.label} for every row`}>
                  <button
                    type="button"
                    aria-label={`Set every layer and peril to 100% ${source.label}`}
                    onClick={() => setColumn(source.id, 100)}
                  >
                    100%
                  </button>
                  <button
                    type="button"
                    aria-label={`Set every layer and peril to 50% ${source.label}`}
                    onClick={() => setColumn(source.id, 50)}
                  >
                    50%
                  </button>
                </span>
              </div>
            </SortableTh>
          ))}
        </tr>
      </>
    );
  };

  const childRpBlendedSum = (layer: BlendLayerInput, peril: string): number | null => {
    const rps = regionPerilsByPeril[peril] ?? [];
    if (rps.length === 0) return null;
    let sum = 0;
    let any = false;
    for (const rp of rps) {
      const rk = weightKey(layer.layerId, rp);
      const cw = weights[rk] ?? weights[weightKey(layer.layerId, peril)] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
      const cEx = extraWeights[rk] ?? extraWeights[weightKey(layer.layerId, peril)] ?? {};
      const res = evaluateRowMix(layer, rp, cw, cEx, effectiveModelViews, models, catRows);
      if (res.blended != null) {
        sum += res.blended;
        any = true;
      }
    }
    return any ? sum : null;
  };

  const renderLayerCell = (layer: BlendLayerInput, rowSpan?: number) => {
    const cat = catRows.find((r) => r.layerId === layer.layerId);
    return (
      <td className="el-mix-layer-cell" rowSpan={rowSpan}>
        <div className="el-mix-layer-name">
          {layer.code && <span className="mono">{layer.code}</span>}
          <span>{layer.label}</span>
        </div>
        <div className="el-mix-structure">
          {layer.nodeType === 'ILW_OPTION'
            ? `${fmtMoneyM(layer.limit, 1)} ILW`
            : (layer.nodeType === 'QUOTA_SHARE' || layer.nodeType === 'AGG_QUOTA_SHARE') && layer.attachment === 0
              ? `${fmtMoneyM(layer.limit, 1)} QS`
              : `${fmtMoneyM(layer.limit, 1)} xs ${fmtMoneyM(layer.attachment, 1)}`}
          {layer.placedShare != null && layer.placedShare < 0.9999 && (
            <> · {Math.round(layer.placedShare * 100)}%</>
          )}
        </div>
        {cat && (
          <div className="el-mix-structure" style={{ marginTop: 1 }}>
            {formatElDisplay(cat.unadjustedTotal100M ?? null, layer.limit, displayBasis, currency)} U /{' '}
            {formatElDisplay(cat.totalCatEl100M, layer.limit, displayBasis, currency)} A
          </div>
        )}
      </td>
    );
  };

  const renderPerilWithChildren = (
    layer: BlendLayerInput,
    peril: string,
    showLayer: boolean,
    layerRowSpan: number,
  ) => {
    const key = weightKey(layer.layerId, peril);
    const w = weights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
    const extraForRow = extraWeights[key] ?? {};
    const childRps = regionPerilsByPeril[peril] ?? [];
    const canExpandRp = childRps.length >= 2;
    const isExpanded = canExpandRp && Boolean(expandedPerils[key]);
    const hasRpOverride = rpOverrideParents.has(key);
    const overrideEl = hasRpOverride ? childRpBlendedSum(layer, peril) : undefined;
    const { usable } = evaluateRowMix(
      layer,
      peril,
      w,
      extraForRow,
      effectiveModelViews,
      models,
      catRows,
    );
    const rowUsable = hasRpOverride ? overrideEl != null : usable;
    return (
      <Fragment key={key}>
        <tr className={rowUsable ? undefined : 'el-mix-off'}>
          {showLayer && renderLayerCell(layer, layerRowSpan)}
          <td className="el-mix-peril">
            <span className="el-mix-peril-cell">
              {canExpandRp && (
                <button
                  type="button"
                  className="el-mix-rp-toggle"
                  aria-expanded={isExpanded}
                  aria-label={`Expand region-perils for ${layer.label} ${peril}`}
                  title={isExpanded ? 'Hide region-peril rows' : `Expand ${childRps.length} region-perils`}
                  onClick={() =>
                    setExpandedPerils((prev) => ({ ...prev, [key]: !prev[key] }))
                  }
                >
                  {isExpanded ? '▾' : '▸'}
                </button>
              )}
              <span>{peril}</span>
              {hasRpOverride && (
                <span className="el-mix-rp-badge" title="Weighted by individual Region-Peril rows below">
                  RP
                </span>
              )}
            </span>
          </td>
          <MixCells
            currency={currency}
            layer={layer}
            peril={peril}
            weights={w}
            extraModelWeights={extraForRow}
            modelViews={effectiveModelViews}
            models={models}
            catRows={catRows}
            displayBasis={displayBasis}
            overrideBlendedEl={overrideEl}
            onWeight={(source, value) => setCell(layer.layerId, peril, source, value)}
            onExtraModelWeight={(modelId, kind, value) => setExtraCell(layer.layerId, peril, modelId, kind, value)}
            onRow={(source, pct) => setRow(layer.layerId, peril, source, pct)}
            onExtraRow={(modelId, kind, pct) => setExtraRow(layer.layerId, peril, modelId, kind, pct)}
          />
        </tr>
        {isExpanded &&
          childRps.map((rp) => {
            const rk = weightKey(layer.layerId, rp);
            const cw = hasRpOverride ? (weights[rk] ?? w) : w;
            const cEx = hasRpOverride ? (extraWeights[rk] ?? {}) : extraForRow;
            const cEval = evaluateRowMix(layer, rp, cw, cEx, effectiveModelViews, models, catRows);
            return (
              <tr
                key={rk}
                className={cEval.usable ? 'el-mix-rp-row' : 'el-mix-rp-row el-mix-off'}
                data-testid={`el-mix-rp-row-${layer.layerId}-${rp}`}
              >
                <td className="el-mix-peril">{rp}</td>
                <MixCells
                  currency={currency}
                  layer={layer}
                  peril={rp}
                  weights={cw}
                  extraModelWeights={cEx}
                  modelViews={effectiveModelViews}
                  models={models}
                  catRows={catRows}
                  displayBasis={displayBasis}
                  onWeight={(source, value) => setCell(layer.layerId, rp, source, value)}
                  onExtraModelWeight={(modelId, kind, value) => setExtraCell(layer.layerId, rp, modelId, kind, value)}
                  onRow={(source, pct) => setRow(layer.layerId, rp, source, pct)}
                  onExtraRow={(modelId, kind, pct) => setExtraRow(layer.layerId, rp, modelId, kind, pct)}
                />
              </tr>
            );
          })}
      </Fragment>
    );
  };

  const renderSingleCodeRow = (layer: BlendLayerInput, code: string) => {
    const key = weightKey(layer.layerId, code);
    const isRp = isRegionPerilKey(code);
    const parentKey = isRp ? weightKey(layer.layerId, parentPerilOf(code)) : key;
    const hasRpOverride = isRp ? rpOverrideParents.has(parentKey) : rpOverrideParents.has(key);
    const w = isRp
      ? hasRpOverride
        ? (weights[key] ?? weights[parentKey] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 })
        : (weights[parentKey] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 })
      : (weights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 });
    const extraForRow = isRp
      ? hasRpOverride
        ? (extraWeights[key] ?? {})
        : (extraWeights[parentKey] ?? {})
      : (extraWeights[key] ?? {});
    const overrideEl = !isRp && hasRpOverride ? childRpBlendedSum(layer, code) : undefined;
    const { usable } = evaluateRowMix(layer, code, w, extraForRow, effectiveModelViews, models, catRows);
    const rowUsable = overrideEl !== undefined ? overrideEl != null : usable;
    return (
      <tr key={key} className={rowUsable ? undefined : 'el-mix-off'}>
        {renderLayerCell(layer)}
        <MixCells
          currency={currency}
          layer={layer}
          peril={code}
          weights={w}
          extraModelWeights={extraForRow}
          modelViews={effectiveModelViews}
          models={models}
          catRows={catRows}
          displayBasis={displayBasis}
          overrideBlendedEl={overrideEl}
          onWeight={(source, value) => setCell(layer.layerId, code, source, value)}
          onExtraModelWeight={(modelId, kind, value) => setExtraCell(layer.layerId, code, modelId, kind, value)}
          onRow={(source, pct) => setRow(layer.layerId, code, source, pct)}
          onExtraRow={(modelId, kind, pct) => setExtraRow(layer.layerId, code, modelId, kind, pct)}
        />
      </tr>
    );
  };

  return (
    <section className="el-mix" data-testid="el-blend-matrix" data-grid={gridKey}>
      <div className="el-mix-head">
        <div>
          <h3>Experience mix</h3>
          <p>
            Expected profit uses a row at 100%. Anything else stays on the adjusted cat model.
            {allRegionPerils.length > 0 && ' Expand any peril (▸) to weight individual region-perils.'}
          </p>
        </div>
        <div className="el-mix-tools">
          <div className="el-mix-layout" role="group" aria-label="EL display basis">
            <button
              type="button"
              aria-pressed={displayBasis === 'USD_M'}
              onClick={() => setDisplayBasis('USD_M')}
              title={`Show 100% expected loss as an amount (${unitM})`}
            >
              {unitM}
            </button>
            <button
              type="button"
              aria-pressed={displayBasis === 'LOL_PCT'}
              onClick={() => setDisplayBasis('LOL_PCT')}
              title="Show Loss on Line (EL ÷ Limit %)"
            >
              % Limit
            </button>
          </div>
          <button type="button" className="el-mix-default" onClick={setDefaultAdjusted}>
            Default 100% Adjusted
          </button>
          <div className="el-mix-layout" role="group" aria-label="Experience mix layout">
            <button type="button" aria-pressed={layout === 'matrix'} onClick={() => setLayout('matrix')}>
              Matrix
            </button>
            <button type="button" aria-pressed={layout === 'layers'} onClick={() => setLayout('layers')}>
              By layer
            </button>
            <button type="button" aria-pressed={layout === 'perils'} onClick={() => setLayout('perils')}>
              By peril
            </button>
            {allRegionPerils.length > 0 && (
              <button type="button" aria-pressed={layout === 'regionPerils'} onClick={() => setLayout('regionPerils')}>
                By region-peril
              </button>
            )}
          </div>
          {(saving || saveError) && <span className="el-mix-status">{saving ? 'Saving…' : saveError}</span>}
        </div>
      </div>

      {layout === 'matrix' ? (
        <div className="table-wrap">
          <table className="dense-table el-mix-table">
            <thead>{head(true, true)}</thead>
            <tbody>
              {sortedLayers.map((layer) => {
                const layerPerils = perilsFor(layer);
                const totalRowsForLayer = layerPerils.reduce((acc, p) => {
                  const rps = regionPerilsByPeril[p] ?? [];
                  const exp = rps.length >= 2 && Boolean(expandedPerils[weightKey(layer.layerId, p)]);
                  return acc + 1 + (exp ? rps.length : 0);
                }, 0);
                return layerPerils.map((peril, index) =>
                  renderPerilWithChildren(layer, peril, index === 0, totalRowsForLayer),
                );
              })}
            </tbody>
          </table>
        </div>
      ) : layout === 'layers' ? (
        <div className="el-mix-layers">
          {sortedLayers.map((layer) => {
            const expanded = open[layer.layerId] ?? true;
            return (
              <section key={layer.layerId}>
                <button
                  type="button"
                  className="el-mix-layer-toggle"
                  aria-expanded={expanded}
                  onClick={() => setOpen((prev) => ({ ...prev, [layer.layerId]: !expanded }))}
                >
                  <span>
                    {layer.code ? `${layer.code} · ` : ''}
                    {layer.label}
                  </span>
                  <span className="el-mix-structure">
                    {fmtMoneyM(layer.limit, 1)} xs {fmtMoneyM(layer.attachment, 1)}
                  </span>
                </button>
                {expanded && (
                  <div className="table-wrap">
                    <table className="dense-table el-mix-table">
                      <thead>{head(false, true)}</thead>
                      <tbody>
                        {perilsFor(layer).map((peril) => renderPerilWithChildren(layer, peril, false, 1))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            );
          })}
        </div>
      ) : (
        <div className="el-mix-layers">
          {(layout === 'perils' ? shownPerils : allRegionPerils).map((code) => {
            const groupKey = `${layout}:${code}`;
            const expanded = open[groupKey] ?? true;
            const primLabel = effectiveModelViews[0]?.label || primaryVendorId;
            return (
              <section key={groupKey}>
                <div className="el-mix-group-header">
                  <button
                    type="button"
                    className="uplift-toggle"
                    aria-expanded={expanded}
                    onClick={() => setOpen((prev) => ({ ...prev, [groupKey]: !expanded }))}
                  >
                    <span className={layout === 'regionPerils' ? 'mono' : undefined}>{code}</span>
                    <span className="el-mix-structure" style={{ fontWeight: 450 }}>
                      ({sortedLayers.length} {sortedLayers.length === 1 ? 'layer' : 'layers'})
                    </span>
                  </button>
                  <span className="el-mix-group-presets" role="group" aria-label={`Apply ${code} across all layers`}>
                    <button
                      type="button"
                      onClick={() => setGroupAllLayers(code, { kind: 'primary', source: 'adj' })}
                      title={`Set ${code} to 100% ${primLabel} Adjusted across all layers`}
                    >
                      100% {primLabel} A
                    </button>
                    {activeSecondaryModels.map((m) => (
                      <button
                        key={m.id}
                        type="button"
                        onClick={() => setGroupAllLayers(code, { kind: 'extra', modelId: m.id, mode: 'adj' })}
                        title={`Set ${code} to 100% ${m.label} Adjusted across all layers`}
                      >
                        100% {m.label} A
                      </button>
                    ))}
                  </span>
                </div>
                {expanded && (
                  <div className="table-wrap">
                    <table className="dense-table el-mix-table">
                      <thead>{head(true, false)}</thead>
                      <tbody>{sortedLayers.map((layer) => renderSingleCodeRow(layer, code))}</tbody>
                    </table>
                  </div>
                )}
              </section>
            );
          })}
        </div>
      )}
    </section>
  );
}
