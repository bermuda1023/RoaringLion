import { useEffect, useMemo, useRef, useState } from 'react';
import type { FittedPerilModel } from '../utils/paretoMath';
import { fmtMoneyM, fmtPct } from '../utils/format';
import {
  EL_SOURCES,
  applySourcePreset,
  blendReady,
  blendedEl100,
  buildFitPayloads,
  perilElsFor,
  weightKey,
  weightTotal,
  weightsFromSaved,
  type BlendFitPayload,
  type BlendLayerInput,
  type CatElRow,
  type ElSource,
  type ElWeights,
  type SavedLayerPerilFit,
} from '../utils/experienceBlend';

type Layout = 'matrix' | 'layers';

function Presets({
  label,
  onPick,
}: {
  label: string;
  onPick: (source: ElSource, pct: 50 | 100) => void;
}) {
  return (
    <div className="el-mix-presets" role="group" aria-label={label}>
      {EL_SOURCES.map((source) => (
        <span key={source.id} className="el-mix-preset-pair">
          <button
            type="button"
            className="btn btn-ghost"
            aria-label={`${label}: 100% ${source.label}`}
            onClick={() => onPick(source.id, 100)}
          >
            {source.short}100
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            aria-label={`${label}: 50% ${source.label}`}
            onClick={() => onPick(source.id, 50)}
          >
            {source.short}50
          </button>
        </span>
      ))}
    </div>
  );
}

function MixCells({
  layer,
  peril,
  weights,
  models,
  catRows,
  onWeight,
  onRow,
}: {
  layer: BlendLayerInput;
  peril: string;
  weights: ElWeights;
  models: FittedPerilModel[];
  catRows: CatElRow[];
  onWeight: (source: ElSource, value: number) => void;
  onRow: (source: ElSource, pct: 50 | 100) => void;
}) {
  const els = perilElsFor(layer, peril, models, catRows);
  const weightsOk = blendReady(weights);
  const blended = blendedEl100(weights, els);
  const ready = weightsOk && blended != null;
  const lr = ready && blended != null && layer.premium > 1e-6 ? (blended / layer.premium) * 100 : null;
  const values: Record<ElSource, number | null> = {
    unadj: els.unadj,
    adj: els.adj,
    burn: els.burn,
    pareto: els.pareto,
  };
  return (
    <>
      {EL_SOURCES.map((source) => (
        <td key={source.id}>
          <div className="el-mix-el">{values[source.id] == null ? '—' : fmtMoneyM(values[source.id], 2)}</div>
          <input
            type="number"
            min={0}
            max={200}
            step={1}
            aria-label={`${layer.label} ${peril} ${source.label} weight`}
            value={weights[source.id]}
            onChange={(event) => {
              const raw = event.target.value;
              const next = raw === '' ? 0 : Math.max(0, Math.min(200, Math.round(Number(raw) || 0)));
              onWeight(source.id, next);
            }}
          />
        </td>
      ))}
      <td>
        <span
          className={ready ? 'el-mix-total' : 'el-mix-total is-off'}
          data-testid={`el-mix-total-${layer.layerId}-${peril}`}
          title={
            !weightsOk
              ? 'Weights must total 100% before this mix is used'
              : blended == null
                ? 'Not used until the adjusted cat loss and every weighted source are known'
                : 'This mix is used for expected profit'
          }
        >
          {weightTotal(weights)}%
        </span>
      </td>
      <td className="num">{blended == null ? '—' : fmtMoneyM(blended, 2)}</td>
      <td className="num">{lr == null ? '—' : fmtPct(lr, 0)}</td>
      <td>
        <Presets label={`${layer.label} ${peril}`} onPick={onRow} />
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
}) {
  const [layout, setLayout] = useState<Layout>('matrix');
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const savedKey = savedFits
    .map(
      (fit) =>
        `${fit.layerId}:${fit.peril}:${fit.unadjustedWeight ?? 0}:${fit.catModelWeight ?? 1}:${fit.histBurnWeight ?? 0}:${fit.paretoWeight ?? 0}`,
    )
    .join('|');
  const [weights, setWeights] = useState<Record<string, ElWeights>>(() =>
    weightsFromSaved(layers, perils, savedFits),
  );
  const gridKey = useMemo(() => layers.map((layer) => layer.layerId).join('|') + perils.join('|'), [layers, perils]);
  const syncToken = `${gridKey}@@${savedKey}`;
  const seenToken = useRef(syncToken);

  useEffect(() => {
    if (seenToken.current === syncToken) return;
    seenToken.current = syncToken;
    setWeights(weightsFromSaved(layers, perils, savedFits));
  }, [syncToken, layers, perils, savedFits]);

  const refreshRef = useRef(onRefreshLosses);
  refreshRef.current = onRefreshLosses;
  const savedElKey = savedFits
    .map((fit) => `${fit.layerId}:${fit.peril}:${fit.unadjustedEl100M ?? ''}:${fit.catModelEl100M ?? ''}:${fit.histBurnEl100M ?? ''}:${fit.paretoEl100M ?? ''}`)
    .join('|');
  const liveElKey = layers
    .map((layer) =>
      perils
        .map((peril) => {
          const els = perilElsFor(layer, peril, models, catRows);
          return `${layer.layerId}:${peril}:${layer.attachment}:${layer.limit}:${els.unadj ?? ''}:${els.adj ?? ''}:${els.burn ?? ''}:${els.pareto ?? ''}`;
        })
        .join(','),
    )
    .join('|');

  useEffect(() => {
    if (!savedElKey || (catRows.length === 0 && models.length === 0)) return;
    const savedWeights = weightsFromSaved(layers, perils, savedFits);
    const drafts = buildFitPayloads(layers, perils, savedWeights, models, catRows);
    const moved = (saved: number | null | undefined, live: number | null) =>
      live != null && Math.abs((saved ?? 0) - live) >= 0.05;
    const stale = drafts.filter((draft) => {
      const prev = savedFits.find((fit) => fit.layerId === draft.layerId && fit.peril.toUpperCase() === draft.peril);
      if (!prev) return false;
      return (
        moved(prev.unadjustedEl100M, draft.unadjustedEl100M) ||
        moved(prev.catModelEl100M, draft.catModelEl100M) ||
        moved(prev.histBurnEl100M, draft.histBurnEl100M) ||
        moved(prev.paretoEl100M, draft.paretoEl100M)
      );
    });
    // Losses only. The save that writes weights is the user's own edit.
    if (stale.length > 0) refreshRef.current?.(stale);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [savedElKey, liveElKey]);

  const persist = (next: Record<string, ElWeights>) => {
    setWeights(next);
    onPersist(buildFitPayloads(layers, perils, next, models, catRows));
  };

  const setColumn = (source: ElSource, pct: 50 | 100) => {
    const preset = applySourcePreset(source, pct);
    const next: Record<string, ElWeights> = {};
    for (const layer of layers) {
      for (const peril of perils) next[weightKey(layer.layerId, peril)] = { ...preset };
    }
    persist(next);
  };

  const setLayer = (layerId: string, source: ElSource, pct: 50 | 100) => {
    const preset = applySourcePreset(source, pct);
    const next = { ...weights };
    for (const peril of perils) next[weightKey(layerId, peril)] = { ...preset };
    persist(next);
  };

  const setRow = (layerId: string, peril: string, source: ElSource, pct: 50 | 100) => {
    persist({ ...weights, [weightKey(layerId, peril)]: applySourcePreset(source, pct) });
  };

  const setCell = (layerId: string, peril: string, source: ElSource, value: number) => {
    const key = weightKey(layerId, peril);
    const current = weights[key] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
    persist({ ...weights, [key]: { ...current, [source]: value } });
  };

  if (layers.length === 0 || perils.length === 0) return null;

  const head = (
    <tr>
      <th>Layer</th>
      <th>Peril</th>
      {EL_SOURCES.map((source) => (
        <th key={source.id}>{source.label}</th>
      ))}
      <th>Total</th>
      <th className="num">Mix EL</th>
      <th className="num">LR</th>
      <th>This row</th>
    </tr>
  );

  const row = (layer: BlendLayerInput, peril: string, showLayer: boolean) => {
    const w = weights[weightKey(layer.layerId, peril)] ?? { unadj: 0, adj: 100, burn: 0, pareto: 0 };
    const usable = blendReady(w) && blendedEl100(w, perilElsFor(layer, peril, models, catRows)) != null;
    return (
      <tr key={weightKey(layer.layerId, peril)} className={usable ? undefined : 'el-mix-off'}>
        {showLayer && (
          <td rowSpan={layout === 'matrix' ? perils.length : 1}>
            <div className="el-mix-layer-name">
              {layer.code && <span className="mono">{layer.code}</span>}
              <span>{layer.label}</span>
            </div>
            <div className="el-mix-structure">
              {fmtMoneyM(layer.limit, 1)} xs {fmtMoneyM(layer.attachment, 1)}
            </div>
            {perils.length > 1 && (
              <Presets label={`All perils on ${layer.label}`} onPick={(source, pct) => setLayer(layer.layerId, source, pct)} />
            )}
          </td>
        )}
        <td className="el-mix-peril">{peril}</td>
        <MixCells
          layer={layer}
          peril={peril}
          weights={w}
          models={models}
          catRows={catRows}
          onWeight={(source, value) => setCell(layer.layerId, peril, source, value)}
          onRow={(source, pct) => setRow(layer.layerId, peril, source, pct)}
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
            Expected profit and the loss ratio use a row when its weights total 100%. Any other total stays on the
            adjusted cat model for that peril. Rate change stays on the model. Portfolio tails stay on the adjusted curve.
          </p>
        </div>
        <div className="el-mix-layout" role="group" aria-label="Experience mix layout">
          <button type="button" aria-pressed={layout === 'matrix'} onClick={() => setLayout('matrix')}>
            Matrix
          </button>
          <button type="button" aria-pressed={layout === 'layers'} onClick={() => setLayout('layers')}>
            By layer
          </button>
        </div>
      </div>

      <div className="el-mix-columns">
        <span>Every row</span>
        {EL_SOURCES.map((source) => (
          <div key={source.id}>
            <span>{source.label}</span>
            <button type="button" className="btn btn-ghost" aria-label={`Set every layer and peril to 100% ${source.label}`} onClick={() => setColumn(source.id, 100)}>
              100%
            </button>
            <button type="button" className="btn btn-ghost" aria-label={`Set every layer and peril to 50% ${source.label}`} onClick={() => setColumn(source.id, 50)}>
              50%
            </button>
          </div>
        ))}
        <span className="el-mix-status">{saving ? 'Saving…' : saveError ? saveError : 'Saved mixes stay with this programme'}</span>
      </div>
      <p className="el-mix-legend">Row buttons: U unadjusted cat, A adjusted cat, B burn, P Pareto. 50% sets that source and clears the other three.</p>

      {layout === 'matrix' ? (
        <div className="table-wrap">
          <table className="dense-table el-mix-table">
            <thead>{head}</thead>
            <tbody>
              {layers.map((layer) => perils.map((peril, index) => row(layer, peril, index === 0)))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="el-mix-layers">
          {layers.map((layer) => {
            const expanded = open[layer.layerId] ?? true;
            return (
              <section key={layer.layerId}>
                <button
                  type="button"
                  className="uplift-toggle"
                  aria-expanded={expanded}
                  onClick={() => setOpen((prev) => ({ ...prev, [layer.layerId]: !expanded }))}
                >
                  {layer.code ? `${layer.code} · ` : ''}
                  {layer.label}
                  <span>
                    {fmtMoneyM(layer.limit, 1)} xs {fmtMoneyM(layer.attachment, 1)}
                  </span>
                </button>
                {expanded && (
                  <div className="table-wrap">
                    <table className="dense-table el-mix-table">
                      <thead>{head}</thead>
                      <tbody>{perils.map((peril) => row(layer, peril, true))}</tbody>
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
