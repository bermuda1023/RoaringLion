import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type SortValue, type TableSort } from '../utils/tableSort';

export const WEIGHT_SAVE_MS = 450;
import type { FittedPerilModel } from '../utils/paretoMath';
import { fmtMoneyM } from '../utils/format';
import {
  EL_SOURCES,
  applySourcePreset,
  blendReady,
  blendedEl100,
  buildFitPayloads,
  extraWeightsFromSaved,
  fallbackSecondaryVendorForUnmodelledPeril,
  individualPerils,
  movesOffAdjusted,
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

type Layout = 'matrix' | 'layers';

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
  onWeight,
  onExtraModelWeight,
  onRow,
  onExtraRow,
}: {
  layer: BlendLayerInput;
  peril: string;
  weights: ElWeights;
  extraModelWeights: Record<string, { unadj: number; adj: number }>;
  modelViews: BlendModelViewColumn[];
  models: FittedPerilModel[];
  catRows: CatElRow[];
  onWeight: (source: ElSource, value: number) => void;
  onExtraModelWeight: (modelId: string, kind: 'unadj' | 'adj', value: number) => void;
  onRow: (source: ElSource, pct: 50 | 100) => void;
  onExtraRow: (modelId: string, kind: 'unadj' | 'adj', pct: 50 | 100) => void;
}) {
  const extraModels = modelViews.slice(1);
  const { els, totalPct, blended, usable: ready } = evaluateRowMix(
    layer,
    peril,
    weights,
    extraModelWeights,
    modelViews,
    models,
    catRows,
  );
  const weightsOk = totalPct === 100;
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
        return (
          <td key={source.id} className="el-mix-source-col">
            <div className="el-mix-source">
              <button
                type="button"
                className="el-mix-el"
                title={`Set this row to 100% ${source.label}`}
                aria-label={`${layer.label} ${peril}: 100% ${source.label}`}
                onClick={() => onRow(source.id, 100)}
              >
                {values[source.id] == null ? '—' : fmtMoneyM(values[source.id], 2)}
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
                        title={`Set this row to 100% ${m.label} ${lbl}`}
                        aria-label={`${layer.label} ${peril}: 100% ${m.label} ${lbl}`}
                        onClick={() => onExtraRow(m.id, kind, 100)}
                      >
                        {fmtMoneyM(val, 2)}
                      </button>
                    ) : (
                      <span className="el-mix-el" style={{ cursor: 'default' }}>
                        {val == null ? '—' : fmtMoneyM(val, 2)}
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
        return (
          <td key={source.id} className="el-mix-source-col">
            <div className="el-mix-source">
              <button
                type="button"
                className="el-mix-el"
                title={`Set this row to 100% ${source.label}`}
                aria-label={`${layer.label} ${peril}: 100% ${source.label}`}
                onClick={() => onRow(source.id, 100)}
              >
                {values[source.id] == null ? '—' : fmtMoneyM(values[source.id], 2)}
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
            !weightsOk
              ? 'Weights must total 100% before this mix is used'
              : blended == null
                ? 'Weight placed on an unmodelled source (—); Deal Analytics falls back to the Adjusted cat model until changed'
                : 'This mix is used for expected profit'
          }
        >
          {totalPct}%
        </span>
      </td>
      <td className="num">{blended == null ? '—' : fmtMoneyM(blended, 2)}</td>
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
  modelViews?: BlendModelViewColumn[];
}) {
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
  const [extraWeights, setExtraWeights] = useState<ExtraModelWeightsMap>(() =>
    extraWeightsFromSaved(layers, shownPerils, savedFits, primaryVendorId, catRows, activeSecondaryModels),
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
    weightsFromSaved(layers, shownPerils, savedFits, primaryVendorId, catRows, activeSecondaryModels),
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
  const pendingPayload = useRef<{ weights: Record<string, ElWeights>; extraWeights: ExtraModelWeightsMap } | null>(null);
  const lastEmitted = useRef('');
  const onPersistRef = useRef(onPersist);
  onPersistRef.current = onPersist;
  const contextRef = useRef({ layers, shownPerils, models, catRows, effectiveModelViews, primaryVendorId });
  contextRef.current = { layers, shownPerils, models, catRows, effectiveModelViews, primaryVendorId };

  useEffect(() => {
    if (seenToken.current === syncToken) return;
    seenToken.current = syncToken;
    const next = weightsFromSaved(layers, shownPerils, savedFits, primaryVendorId, catRows, activeSecondaryModels);
    const nextExtra = extraWeightsFromSaved(layers, shownPerils, savedFits, primaryVendorId, catRows, activeSecondaryModels);
    weightsRef.current = next;
    extraWeightsRef.current = nextExtra;
    setWeights(next);
    setExtraWeights(nextExtra);
  }, [syncToken, layers, shownPerils, savedFits, primaryVendorId, catRows, activeSecondaryModels]);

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
      shownPerils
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
    const savedWeights = weightsFromSaved(layers, shownPerils, savedFits, primaryVendorId, catRows, activeSecondaryModels);
    const savedExtraWeights = extraWeightsFromSaved(layers, shownPerils, savedFits, primaryVendorId, catRows, activeSecondaryModels);
    const drafts = buildFitPayloads(
      layers,
      shownPerils,
      savedWeights,
      models,
      catRows,
      activeSecondaryModels.length > 0
        ? { primaryVendor: primaryVendorId, extraWeights: savedExtraWeights, extraModels: activeSecondaryModels }
        : undefined,
    );
    const moved = (saved: number | null | undefined, live: number | null) =>
      live != null && Math.abs((saved ?? 0) - live) >= 0.05;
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

  const emitRef = useRef<(next: Record<string, ElWeights>, nextExtra: ExtraModelWeightsMap) => void>(() => {});
  emitRef.current = (next, nextExtra) => {
    const ctx = contextRef.current;
    const secondaryModels = ctx.effectiveModelViews.slice(1).filter((m) => m.active);
    const payload = buildFitPayloads(
      ctx.layers,
      ctx.shownPerils,
      next,
      ctx.models,
      ctx.catRows,
      secondaryModels.length > 0 || ctx.primaryVendorId
        ? { primaryVendor: ctx.primaryVendorId, extraWeights: nextExtra, extraModels: secondaryModels }
        : undefined,
    );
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

  const persistNow = (next: Record<string, ElWeights>, nextExtra: ExtraModelWeightsMap = extraWeightsRef.current) => {
    clearPending();
    weightsRef.current = next;
    extraWeightsRef.current = nextExtra;
    setWeights(next);
    setExtraWeights(nextExtra);
    emitRef.current(next, nextExtra);
  };

  const persistDebounced = (next: Record<string, ElWeights>, nextExtra: ExtraModelWeightsMap = extraWeightsRef.current) => {
    weightsRef.current = next;
    extraWeightsRef.current = nextExtra;
    setWeights(next);
    setExtraWeights(nextExtra);
    pendingPayload.current = { weights: next, extraWeights: nextExtra };
    if (pendingTimer.current != null) clearTimeout(pendingTimer.current);
    pendingTimer.current = setTimeout(() => {
      pendingTimer.current = null;
      const queued = pendingPayload.current;
      pendingPayload.current = null;
      if (queued) emitRef.current(queued.weights, queued.extraWeights);
    }, WEIGHT_SAVE_MS);
  };

  useEffect(() => {
    return () => {
      if (pendingTimer.current == null) return;
      clearTimeout(pendingTimer.current);
      pendingTimer.current = null;
      const queued = pendingPayload.current;
      pendingPayload.current = null;
      if (queued) emitRef.current(queued.weights, queued.extraWeights);
    };
  }, []);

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
    persistNow(next, nextExtra);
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
    persistNow(next, nextExtra);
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
          // Automatically fill unmodelled peril gaps from an available model so the UI
          // explicitly reflects the exact weights feeding Deal Analytics.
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
    persistNow(next, nextExtra);
  };

  const setRow = (layerId: string, peril: string, source: ElSource, pct: 50 | 100) => {
    const key = weightKey(layerId, peril);
    const nextExtra = { ...extraWeightsRef.current };
    delete nextExtra[key];
    persistNow({ ...weightsRef.current, [key]: applySourcePreset(source, pct) }, nextExtra);
  };

  const setExtraRow = (layerId: string, peril: string, modelId: string, kind: 'unadj' | 'adj', pct: 50 | 100) => {
    const key = weightKey(layerId, peril);
    const nextExtra: ExtraModelWeightsMap = {
      ...extraWeightsRef.current,
      [key]: { [modelId]: { unadj: kind === 'unadj' ? pct : 0, adj: kind === 'adj' ? pct : 0 } },
    };
    persistNow({ ...weightsRef.current, [key]: { unadj: 0, adj: 0, burn: 0, pareto: 0 } }, nextExtra);
  };

  const setCell = (layerId: string, peril: string, source: ElSource, value: number) => {
    const currentWeights = weightsRef.current;
    const key = weightKey(layerId, peril);
    const current = currentWeights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
    persistDebounced({ ...currentWeights, [key]: { ...current, [source]: value } }, extraWeightsRef.current);
  };

  const setExtraCell = (layerId: string, peril: string, modelId: string, kind: 'unadj' | 'adj', value: number) => {
    const key = weightKey(layerId, peril);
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
    persistDebounced(weightsRef.current, nextExtra);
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

  const head = (includeLayer: boolean) => {
    const primarySources = EL_SOURCES.filter((s) => s.id === 'unadj' || s.id === 'adj');
    const expSources = EL_SOURCES.filter((s) => s.id === 'burn' || s.id === 'pareto');
    const extraModels = effectiveModelViews.slice(1);
    return (
      <>
        <tr>
          {includeLayer && (
            <SortableTh column="layer" sort={mixSort} onSort={onMixSort} rowSpan={2} style={{ verticalAlign: 'bottom' }}>Layer</SortableTh>
          )}
          <SortableTh column="peril" sort={mixSort} onSort={onMixSort} rowSpan={2} style={{ verticalAlign: 'bottom' }}>Peril</SortableTh>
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
          <SortableTh column="el" sort={mixSort} onSort={onMixSort} rowSpan={2} className="num" style={{ verticalAlign: 'bottom' }}>Mix EL</SortableTh>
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

  const row = (layer: BlendLayerInput, peril: string, showLayer: boolean) => {
    const key = weightKey(layer.layerId, peril);
    const w = weights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
    const extraForRow = extraWeights[key] ?? {};
    const { usable } = evaluateRowMix(
      layer,
      peril,
      w,
      extraForRow,
      effectiveModelViews,
      models,
      catRows,
    );
    return (
      <tr key={key} className={usable ? undefined : 'el-mix-off'}>
        {showLayer && (
          <td rowSpan={shownPerils.length}>
            <div className="el-mix-layer-name">
              {layer.code && <span className="mono">{layer.code}</span>}
              <span>{layer.label}</span>
            </div>
            <div className="el-mix-structure">
              {fmtMoneyM(layer.limit, 1)} xs {fmtMoneyM(layer.attachment, 1)}
              {layer.placedShare != null && layer.placedShare < 0.9999 && (
                <> · {Math.round(layer.placedShare * 100)}% share</>
              )}
            </div>
            {(() => {
              const cat = catRows.find((r) => r.layerId === layer.layerId);
              if (!cat) return null;
              return (
                <div className="el-mix-structure" style={{ marginTop: 2 }}>
                  100% Total: {fmtMoneyM(cat.unadjustedTotal100M ?? null, 2)} U / {fmtMoneyM(cat.totalCatEl100M, 2)} A
                </div>
              );
            })()}
          </td>
        )}
        <td className="el-mix-peril">{peril}</td>
        <MixCells
          layer={layer}
          peril={peril}
          weights={w}
          extraModelWeights={extraForRow}
          modelViews={effectiveModelViews}
          models={models}
          catRows={catRows}
          onWeight={(source, value) => setCell(layer.layerId, peril, source, value)}
          onExtraModelWeight={(modelId, kind, value) => setExtraCell(layer.layerId, peril, modelId, kind, value)}
          onRow={(source, pct) => setRow(layer.layerId, peril, source, pct)}
          onExtraRow={(modelId, kind, pct) => setExtraRow(layer.layerId, peril, modelId, kind, pct)}
        />
      </tr>
    );
  };

  return (
    <section className="el-mix" data-testid="el-blend-matrix" data-grid={gridKey}>
      <div className="el-mix-head">
        <div>
          <h3>Experience mix</h3>
          <p>Expected profit uses a row at 100%. Anything else stays on the adjusted cat model.</p>
        </div>
        <div className="el-mix-tools">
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
          </div>
          {(saving || saveError) && <span className="el-mix-status">{saving ? 'Saving…' : saveError}</span>}
        </div>
      </div>

      {layout === 'matrix' ? (
        <div className="table-wrap">
          <table className="dense-table el-mix-table">
            <thead>{head(true)}</thead>
            <tbody>
              {sortedLayers.map((layer) => perilsFor(layer).map((peril, index) => row(layer, peril, index === 0)))}
            </tbody>
          </table>
        </div>
      ) : (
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
                      <thead>{head(false)}</thead>
                      <tbody>{perilsFor(layer).map((peril) => row(layer, peril, false))}</tbody>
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
