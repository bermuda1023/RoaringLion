import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { apiUrl, fetchJson, postJson } from '../api/client';
import { SortableTh } from './SortableTh';
import type { SimSetDetail } from '../api/client';
import type { GraphNodeSpec, GraphSpec, NodeViewMetrics, NodeYeltSummary, ProgrammeDeal, ViewOfRisk } from '../types/contracts';
import { fmtInt, fmtPct, fmtRatioPct, moneyIn } from '../utils/format';
import { canvasLossIsUnknown } from '../utils/layerRollup';
import { mixSaveInvalidationKeys, percentsFromFractions } from '../utils/experienceBlend';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

type Params = Record<string, unknown>;

function ViewSwitch({ value, onChange }: { value: ViewOfRisk; onChange: (v: ViewOfRisk) => void }) {
  return (
    <div className="seg">
      {(['ADJUSTED', 'UNADJUSTED'] as ViewOfRisk[]).map((v) => (
        <button key={v} type="button" className={v === value ? 'active' : ''} onClick={() => onChange(v)}>
          {v === 'ADJUSTED' ? 'Adjusted' : 'Unadjusted'}
        </button>
      ))}
    </div>
  );
}

function Kv({ k, v, tone }: { k: string; v: string; tone?: 'pos' | 'neg' | 'accent' }) {
  return (
    <div className="econ-row">
      <span>{k}</span>
      <b className={tone ? `tone-${tone}` : undefined}>{v}</b>
    </div>
  );
}

export function YeltOutputPanel({
  node,
  programmeId,
  saved,
  versionKey,
  onParams,
  currency,
}: {
  node: GraphNodeSpec;
  programmeId: string;
  saved: boolean;
  versionKey: string;
  onParams: (params: Params) => void;
  currency?: string;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  const qc = useQueryClient();
  const view: ViewOfRisk = node.params.view === 'UNADJUSTED' ? 'UNADJUSTED' : 'ADJUSTED';
  const [name, setName] = useState('');
  const [eventSort, setEventSort] = useState<TableSort | null>(null);
  const onEventSort = (column: string) => setEventSort((current) => toggleSort(current, column));
  const base = `/api/programmes/${programmeId}/nodes/${encodeURIComponent(node.nodeId)}/yelt`;

  const summaryQ = useQuery({
    queryKey: ['nodeYelt', programmeId, node.nodeId, view, versionKey],
    queryFn: () => fetchJson<NodeYeltSummary>(`${base}?view=${view}`),
    enabled: saved,
  });

  const saveMut = useMutation({
    mutationFn: () => postJson<SimSetDetail>(`${base}/save`, { view, name: name.trim() || undefined }),
    onSuccess: () => {
      setName('');
      qc.invalidateQueries({ queryKey: ['simSets'] });
    },
  });

  const s = summaryQ.data;
  return (
    <div className="output-panel">
      <div className="output-panel-head">
        <span>YELT</span>
        <ViewSwitch value={view} onChange={(v) => onParams({ ...node.params, view: v })} />
      </div>
      {!saved ? (
        <div className="label-terms muted">Save &amp; Re-Price to build the YELT for the current graph.</div>
      ) : summaryQ.isLoading ? (
        <div className="output-muted">Building YELT…</div>
      ) : summaryQ.error ? (
        <div className="error-banner">{(summaryQ.error as Error).message}</div>
      ) : s ? (
        <>
          <div className="output-muted">
            From {s.inputs.length ? s.inputs.map((i) => i.label).join(' + ') : 'no input — connect a node'}
          </div>
          <div className="econ-grid">
            <Kv k="Loss events" v={fmtInt(s.eventRows)} />
            <Kv k="Years with loss" v={`${fmtInt(s.trialsWithLoss)} / ${fmtInt(s.numTrials)}`} />
            <Kv k="AAL" v={fmtMoneyM(s.aal, 3)} tone="accent" />
            <Kv k="Std dev" v={fmtMoneyM(s.sd, 2)} />
            <Kv k="Max event" v={fmtMoneyM(s.maxEvent, 2)} />
            <Kv k="Max year" v={fmtMoneyM(s.maxYear, 2)} />
          </div>
          {s.topEvents.length > 0 && (
            <div className="table-wrap">
              <table className="compact-table">
                <thead>
                  <tr>
                    <SortableTh column="year" sort={eventSort} onSort={onEventSort}>Year</SortableTh>
                    <SortableTh column="zone" sort={eventSort} onSort={onEventSort}>Zone-peril</SortableTh>
                    <SortableTh column="day" sort={eventSort} onSort={onEventSort} className="num">Day</SortableTh>
                    <SortableTh column="loss" sort={eventSort} onSort={onEventSort} className="num">Loss</SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {sortBy(s.topEvents.slice(0, 5), eventSort, (e, column) => {
                    switch (column) {
                      case 'year':
                        return e.trialId;
                      case 'zone':
                        return e.regionPeril;
                      case 'day':
                        return e.dayOfYear;
                      case 'loss':
                        return e.loss;
                      default:
                        return null;
                    }
                  }).map((e) => (
                    <tr key={`${e.trialId}-${e.eventId}`}>
                      <td>{fmtInt(e.trialId)}</td>
                      <td>{e.regionPeril}</td>
                      <td className="num">{e.dayOfYear}</td>
                      <td className="num">{fmtMoneyM(e.loss, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="output-actions">
            <a className="btn btn-ghost" href={apiUrl(`${base}/export?view=${view}&format=csv`)}>
              Export CSV
            </a>
            <a className="btn btn-ghost" href={apiUrl(`${base}/export?view=${view}&format=parquet`)}>
              Export Parquet
            </a>
          </div>
          <div className="output-save">
            <input value={name} placeholder={node.label} onChange={(e) => setName(e.target.value)} />
            <button className="btn" onClick={() => saveMut.mutate()} disabled={saveMut.isPending || s.eventRows === 0}>
              {saveMut.isPending ? 'Saving…' : 'Save as Simulation Set'}
            </button>
          </div>
          {saveMut.data && (
            <div className="label-terms">
              <span>Saved</span>
              {saveMut.data.name} · {fmtInt(saveMut.data.totalEvents)} events · AAL {fmtMoneyM(saveMut.data.expectedAnnualLoss, 3)}
            </div>
          )}
          {saveMut.error && <div className="error-banner">{(saveMut.error as Error).message}</div>}
        </>
      ) : null}
    </div>
  );
}

function PricingOutputLinkSelectors({
  node,
  contractId,
  layerNodeId,
  allProgrammes,
  onParams,
  modeledEl,
  modeledElCurrency,
  premium100,
  currency,
}: {
  node: GraphNodeSpec;
  contractId: string;
  layerNodeId: string;
  allProgrammes: readonly ProgrammeDeal[];
  onParams: (params: Params) => void;
  modeledEl?: number;
  modeledElCurrency?: string;
  premium100?: number;
  currency?: string;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  const qc = useQueryClient();
  const targetLayersQ = useQuery({
    queryKey: ['contractLayers', contractId],
    queryFn: () =>
      fetchJson<
        Array<{
          nodeId: string;
          layerId?: string;
          layerCode?: string;
          label: string;
          name?: string;
        }>
      >(`/api/contracts/${encodeURIComponent(contractId)}/layers`),
    enabled: Boolean(contractId),
    staleTime: 30_000,
  });
  const targetLayers = Array.isArray(targetLayersQ.data) ? targetLayersQ.data : [];

  const perilFitsQ = useQuery({
    queryKey: ['layerPerilFits', contractId],
    queryFn: async () => {
      try {
        const res = await fetchJson<
          Array<{
            layerId: string;
            peril: string;
            catModelEl100M: number | null;
            histBurnEl100M: number | null;
            paretoEl100M: number | null;
            paretoModel: string | null;
            unadjustedEl100M?: number | null;
            catModelWeight: number;
            histBurnWeight: number;
            paretoWeight: number;
            unadjustedWeight?: number;
            primaryVendor?: string | null;
            extraModels?: Array<{
              vendor?: string;
              unadjustedEl100M?: number | null;
              catModelEl100M?: number | null;
              unadjustedWeight?: number;
              catModelWeight?: number;
            }>;
          }>
        >(`/api/programmes/${encodeURIComponent(contractId)}/peril-el-fits`);
        return Array.isArray(res) ? res : [];
      } catch {
        return [];
      }
    },
    enabled: Boolean(contractId && layerNodeId),
    staleTime: 30_000,
  });

  const layerPerilFits = (perilFitsQ.data ?? []).filter((f) => f.layerId === layerNodeId);
  const [perilWeights, setPerilWeights] = useState<Record<string, { unadj: number; cat: number; burn: number; pareto: number }>>({});
  const [blendMsg, setBlendMsg] = useState<string | null>(null);

  useEffect(() => {
    const next: Record<string, { unadj: number; cat: number; burn: number; pareto: number }> = {};
    for (const f of layerPerilFits) {
      const [unadj, cat, burn, pareto] = percentsFromFractions([
        f.unadjustedWeight ?? 0,
        f.catModelWeight,
        f.histBurnWeight,
        f.paretoWeight,
      ]);
      next[f.peril] = { unadj, cat, burn, pareto };
    }
    setPerilWeights(next);
    setBlendMsg(null);
  }, [contractId, layerNodeId, perilFitsQ.data]);

  const savePerilBlendsMut = useMutation({
    mutationFn: (weightsMap: Record<string, { unadj: number; cat: number; burn: number; pareto: number }>) => {
      const payload = layerPerilFits.map((f) => {
        const w = weightsMap[f.peril] ?? { unadj: 0, cat: 100, burn: 0, pareto: 0 };
        const primarySum = w.unadj + w.cat + w.burn + w.pareto;
        // Preserve secondary vendor weights when primary weights leave room, or zero them if user
        // explicitly set primary weights to 100% (e.g. clicking "100% Cat -> Save") so total never
        // exceeds 100% (`C-10.1`).
        const extras = (f.extraModels ?? []).map((em) =>
          primarySum >= 100 ? { ...em, unadjustedWeight: 0, catModelWeight: 0 } : em,
        );
        return {
          ...f,
          unadjustedWeight: w.unadj / 100,
          catModelWeight: w.cat / 100,
          histBurnWeight: w.burn / 100,
          paretoWeight: w.pareto / 100,
          extraModels: extras,
        };
      });
      return fetchJson(`/api/programmes/${encodeURIComponent(contractId)}/peril-el-fits`, {
        method: 'PUT',
        body: JSON.stringify({ fits: payload }),
      });
    },
    onSuccess: () => {
      for (const queryKey of mixSaveInvalidationKeys(contractId, 'weights')) {
        qc.invalidateQueries({ queryKey: [...queryKey] });
      }
      // The blend moves the layer's expected loss, so every page of the book is out of date.
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      setBlendMsg('Per-peril 100%-basis EL blends saved.');
    },
  });

  const sourcePresent = (weight: number, value: number | null | undefined) => weight <= 0 || value != null;
  const extraPctSum = (f: (typeof layerPerilFits)[number]) =>
    (f.extraModels ?? []).reduce(
      (acc, em) => acc + Math.round(((em.unadjustedWeight ?? 0) + (em.catModelWeight ?? 0)) * 100),
      0,
    );
  const perilBlend = (f: (typeof layerPerilFits)[number], w: { unadj: number; cat: number; burn: number; pareto: number }) => {
    const primarySum = w.unadj + w.cat + w.burn + w.pareto;
    const extras = primarySum >= 100 ? [] : (f.extraModels ?? []);
    const extraTotal = extras.reduce(
      (acc, em) => acc + Math.round(((em.unadjustedWeight ?? 0) + (em.catModelWeight ?? 0)) * 100),
      0,
    );
    const total = primarySum + extraTotal;
    const extrasKnown = extras.every(
      (em) =>
        sourcePresent(em.unadjustedWeight ?? 0, em.unadjustedEl100M) &&
        sourcePresent(em.catModelWeight ?? 0, em.catModelEl100M),
    );
    const known =
      sourcePresent(w.unadj, f.unadjustedEl100M) &&
      sourcePresent(w.cat, f.catModelEl100M) &&
      sourcePresent(w.burn, f.histBurnEl100M) &&
      sourcePresent(w.pareto, f.paretoEl100M) &&
      extrasKnown &&
      (w.unadj + w.burn + w.pareto === 0 || f.catModelEl100M != null || extraTotal > 0);
    if (total !== 100 || !known) return null;
    const extraContrib = extras.reduce(
      (acc, em) =>
        acc +
        (em.unadjustedWeight ?? 0) * (em.unadjustedEl100M ?? 0) +
        (em.catModelWeight ?? 0) * (em.catModelEl100M ?? 0),
      0,
    );
    return (
      (w.unadj * (f.unadjustedEl100M ?? 0) +
        w.cat * (f.catModelEl100M ?? 0) +
        w.burn * (f.histBurnEl100M ?? 0) +
        w.pareto * (f.paretoEl100M ?? 0)) /
        100 +
      extraContrib
    );
  };
  // Exclude parent perils when ready hyphenated region-peril overrides exist so EL is never double-counted (`C-10.1`).
  const readyRpParents = new Set(
    layerPerilFits
      .filter((f) => {
        if (!f.peril.includes('-')) return false;
        const w = perilWeights[f.peril] ?? { unadj: 0, cat: 100, burn: 0, pareto: 0 };
        return perilBlend(f, w) != null;
      })
      .map((f) => f.peril.split('-').pop()!.toUpperCase()),
  );
  const countedFits = layerPerilFits.filter(
    (f) => f.peril.includes('-') || !readyRpParents.has(f.peril.toUpperCase()),
  );
  const totalBlended100 = countedFits.reduce((sum, f) => {
    const w = perilWeights[f.peril] ?? { unadj: 0, cat: 100, burn: 0, pareto: 0 };
    const blended = perilBlend(f, w);
    return blended == null ? sum : sum + blended;
  }, 0);
  const blendRowsReady = countedFits.every((f) => {
    const w = perilWeights[f.peril] ?? { unadj: 0, cat: 100, burn: 0, pareto: 0 };
    return perilBlend(f, w) != null;
  });
  const blendWeightsShort = countedFits.some((f) => {
    const w = perilWeights[f.peril] ?? { unadj: 0, cat: 100, burn: 0, pareto: 0 };
    const primarySum = w.unadj + w.cat + w.burn + w.pareto;
    const total = primarySum >= 100 ? primarySum : primarySum + extraPctSum(f);
    return total !== 100;
  });
  const blendedLr = blendRowsReady && premium100 && premium100 > 1e-6 ? totalBlended100 / premium100 : null;

  return (
    <>
      <label style={{ fontSize: 11, color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: 3 }}>
        Linked CMS Programme (any year)
        <select
          aria-label="Linked CMS programme"
          value={contractId}
          onChange={(e) => {
            const nextCid = e.target.value;
            onParams({
              ...node.params,
              contractId: nextCid,
              layerNodeId: '',
              unlinked: !nextCid,
            });
          }}
          style={{ fontSize: 11 }}
        >
          <option value="">— Unlinked —</option>
          {allProgrammes.map((p) => (
            <option key={p.programmeId} value={p.programmeId}>
              {p.cedentName} · {p.programmeName} ({p.status})
            </option>
          ))}
        </select>
      </label>
      <label style={{ fontSize: 11, color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: 3 }}>
        Linked CMS Layer ID
        <select
          aria-label="Linked CMS layer"
          value={layerNodeId}
          disabled={!contractId}
          onChange={(e) => {
            const nextLid = e.target.value;
            const chosen = targetLayers.find((l) => (l.layerId || l.nodeId) === nextLid || l.nodeId === nextLid);
            onParams({
              ...node.params,
              layerNodeId: nextLid,
              linkedLabel: chosen ? `${chosen.layerCode ? `${chosen.layerCode} · ` : ''}${chosen.name || chosen.label}` : '',
              unlinked: !contractId,
            });
          }}
          style={{ fontSize: 11 }}
        >
          <option value="">— Pick layer —</option>
          {targetLayers.map((l) => {
            const id = l.nodeId;
            return (
              <option key={id} value={id}>
                {l.layerCode ? `${l.layerCode} · ` : ''}{l.label}
              </option>
            );
          })}
          {layerNodeId && !targetLayers.some((l) => l.nodeId === layerNodeId) && (
            <option value={layerNodeId}>{layerNodeId}</option>
          )}
        </select>
      </label>

      {contractId && layerNodeId && (
        <div
          data-testid="pricing-output-el-blend"
          style={{
            padding: '8px',
            borderRadius: 6,
            background: 'var(--surface)',
            border: '1px solid var(--border-strong)',
            display: 'flex',
            flexDirection: 'column',
            gap: 6,
            fontSize: 11,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <strong style={{ color: 'var(--accent-soft)' }}>Per-Peril EL Blending (100% Basis)</strong>
            <span style={{ fontSize: 10, color: 'var(--text-muted)' }}>Default 100% Cat</span>
          </div>
          {layerPerilFits.length === 0 ? (
            <div style={{ fontSize: 10, color: 'var(--text-muted)' }}>
              100% Cat Model ({modeledEl != null ? fmtMoneyM(modeledEl, 2, { currency: modeledElCurrency }) : '—'}). Fit and save one or more perils in Burn &amp; Claims to blend Cat Model, Burn, and Pareto on a 100% basis.
            </div>
          ) : (
            <>
              {layerPerilFits.map((f) => {
                const w = perilWeights[f.peril] ?? { unadj: 0, cat: 100, burn: 0, pareto: 0 };
                const total = w.unadj + w.cat + w.burn + w.pareto + extraPctSum(f);
                const pEl = perilBlend(f, w);
                const ready = pEl != null;
                return (
                  <div
                    key={f.peril}
                    style={{
                      padding: '5px 6px',
                      borderRadius: 4,
                      background: 'var(--surface-2)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 4,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10 }}>
                      <strong>{f.peril} ({f.paretoModel || 'Pareto'})</strong>
                      <span style={{ color: ready ? 'var(--accent)' : 'var(--warning)', fontWeight: 600 }}>
                        {pEl != null ? fmtMoneyM(pEl, 2) : total === 100 ? '—' : `${total}%`}
                      </span>
                    </div>
                    <div style={{ fontSize: 9.5, color: 'var(--text-muted)' }}>
                      Unadj {f.unadjustedEl100M != null ? fmtMoneyM(f.unadjustedEl100M, 2) : '—'} · Adj {f.catModelEl100M != null ? fmtMoneyM(f.catModelEl100M, 2) : '—'} · Burn {f.histBurnEl100M != null ? fmtMoneyM(f.histBurnEl100M, 2) : '—'} · Fit {f.paretoEl100M != null ? fmtMoneyM(f.paretoEl100M, 2) : '—'}
                    </div>
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr 1fr', gap: 4 }}>
                      {([
                        ['unadj', 'Unadj %'],
                        ['cat', 'Adj %'],
                        ['burn', 'Burn %'],
                        ['pareto', 'Pareto %'],
                      ] as const).map(([k, label]) => (
                        <label key={k} style={{ display: 'flex', flexDirection: 'column', gap: 1, fontSize: 9.5, color: 'var(--text-muted)' }}>
                          {label}
                          <input
                            type="number"
                            min={0}
                            max={200}
                            step={5}
                            aria-label={`${f.peril} ${label}`}
                            value={w[k]}
                            onChange={(e) => {
                              const n = Math.max(0, Math.min(200, Number(e.target.value) || 0));
                              setPerilWeights((prev) => ({ ...prev, [f.peril]: { ...w, [k]: n } }));
                              setBlendMsg(null);
                            }}
                            style={{ width: '100%', textAlign: 'right', fontSize: 10.5 }}
                          />
                        </label>
                      ))}
                    </div>
                  </div>
                );
              })}
              <div style={{ fontSize: 10.5 }}>
                {blendRowsReady ? (
                  <>
                    Total blended EL (100%): <b style={{ color: 'var(--accent)' }}>{fmtMoneyM(totalBlended100, 2)}</b>
                    {blendedLr != null && <> · LR <b>{fmtRatioPct(blendedLr, 1)}</b></>}
                  </>
                ) : (
                  <b style={{ color: 'var(--warning)' }}>
                    {blendWeightsShort
                      ? 'Weights must total 100% on each peril before this mix is used.'
                      : 'A weighted source or the adjusted cat loss is missing, so this mix is not used.'}
                  </b>
                )}
              </div>
              <div style={{ display: 'flex', gap: 6 }}>
                <button
                  type="button"
                  className="btn"
                  style={{ fontSize: 10, padding: '3px 8px' }}
                  disabled={savePerilBlendsMut.isPending}
                  onClick={() => savePerilBlendsMut.mutate(perilWeights)}
                >
                  {savePerilBlendsMut.isPending ? 'Saving…' : 'Save Peril Blends'}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  style={{ fontSize: 10, padding: '3px 8px' }}
                  disabled={savePerilBlendsMut.isPending}
                  onClick={() => {
                    const reset: Record<string, { unadj: number; cat: number; burn: number; pareto: number }> = {};
                    layerPerilFits.forEach((f) => {
                      reset[f.peril] = { unadj: 0, cat: 100, burn: 0, pareto: 0 };
                    });
                    setPerilWeights(reset);
                    savePerilBlendsMut.mutate(reset);
                  }}
                >
                  100% Cat
                </button>
              </div>
              {blendMsg && <div style={{ fontSize: 10, color: 'var(--positive)' }}>{blendMsg}</div>}
            </>
          )}
        </div>
      )}
    </>
  );
}

export function PricingOutputPanel({
  node,
  graph,
  adjusted,
  unadjusted,
  allProgrammes,
  onParams,
}: {
  node: GraphNodeSpec;
  graph: GraphSpec;
  adjusted?: NodeViewMetrics;
  unadjusted?: NodeViewMetrics;
  allProgrammes?: readonly ProgrammeDeal[];
  onParams?: (params: Params) => void;
}) {
  const modelCurrency = adjusted?.currency ?? unadjusted?.currency;
  const { fmtMoneyM } = moneyIn(modelCurrency);
  const contractId = typeof node.params.contractId === 'string' ? node.params.contractId : '';
  const layerNodeId = typeof node.params.layerNodeId === 'string' ? node.params.layerNodeId : '';
  const feeder = graph.edges
    .filter((edge) => edge.target === node.nodeId)
    .map((edge) => graph.nodes.find((item) => item.nodeId === edge.source))
    .find((item): item is GraphNodeSpec => Boolean(item));
  const isHedge = Boolean(adjusted?.pricing?.isHedge ?? unadjusted?.pricing?.isHedge);
  const pricing = adjusted?.pricing ?? unadjusted?.pricing;
  // The layer's money is in the currency of the deal that owns it, not of the deal that models it.
  const layerCurrency = pricing?.currency || modelCurrency;
  const { fmtMoneyM: fmtLayerM } = moneyIn(layerCurrency);
  const linkedProgramme = allProgrammes?.find((item) => item.programmeId === contractId);
  const lossUnknown = linkedProgramme
    ? canvasLossIsUnknown(graph, node.nodeId, node.nodeType, linkedProgramme.simSetId)
    : false;

  const fact = (metrics: NodeViewMetrics | undefined, label: string) => (
    <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
      {label}
      <div style={{ color: 'var(--text)' }} title={lossUnknown ? 'No loss file. Expected loss is unknown, not zero.' : undefined}>
        {metrics
          ? lossUnknown
            ? `${isHedge ? 'Exp Rec' : 'EL'} unknown · ${isHedge ? 'Rec/Cost' : 'ELR'} unknown`
            : `${isHedge ? 'Exp Rec' : 'EL'} ${fmtMoneyM(metrics.el, 2)} · ${isHedge ? 'Rec/Cost' : 'ELR'} ${fmtRatioPct(metrics.elr, 1)}`
          : 'Not evaluated'}
      </div>
    </div>
  );
  return (
    <div data-testid="pricing-output-panel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
        <span className={`badge ${isHedge ? 'badge-hedge' : 'badge-long'}`}>
          {isHedge ? 'Hedge (Ceded)' : 'Long (Assumed)'}
        </span>
        <span style={{ fontSize: 10, color: 'var(--text-muted)' }}>
          Commercial terms &amp; contract link
        </span>
      </div>
      <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
        Identity
        <div className="mono" style={{ color: 'var(--text)' }}>{node.nodeId}</div>
      </div>

      {onParams && allProgrammes && allProgrammes.length > 0 ? (
        <PricingOutputLinkSelectors
          node={node}
          contractId={contractId}
          layerNodeId={layerNodeId}
          allProgrammes={allProgrammes}
          onParams={onParams}
          modeledEl={adjusted?.el ?? unadjusted?.el}
          modeledElCurrency={modelCurrency}
          premium100={pricing?.premium}
          currency={layerCurrency}
        />
      ) : (
        <>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            CMS contract
            <div className="mono" style={{ color: 'var(--text)' }}>{contractId || 'Not linked'}</div>
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            CMS layer
            <div className="mono" style={{ color: 'var(--text)' }}>{layerNodeId || 'Not linked'}</div>
          </div>
        </>
      )}

      <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
        Attached graph layer
        <div style={{ color: 'var(--text)' }}>{feeder ? feeder.label : 'Not connected'}</div>
      </div>

      {pricing && (
        <div className="econ-grid" style={{ marginTop: 2 }}>
          <Kv k="100% Prem" v={fmtLayerM(pricing.premium, 2)} />
          <Kv k="Written" v={fmtPct((pricing.writtenLine ?? 0) * 100, 1)} />
          <Kv k="Our line" v={fmtPct((pricing.signedLine ?? 0) * 100, 1)} />
          <Kv k="Brokerage" v={fmtPct((pricing.brokeragePct ?? 0) * 100, 1)} />
          <Kv k="Our Prem" v={fmtLayerM(pricing.ourPremium, 2)} />
          <Kv k="Exp Profit" v={fmtLayerM(pricing.expectedProfit, 2)} tone={pricing.expectedProfit >= 0 ? 'pos' : 'neg'} />
        </div>
      )}

      {fact(adjusted, 'Adjusted')}
      {fact(unadjusted, 'Unadjusted')}
      {onParams && (
        <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
          Model vendor
          <select
            aria-label="Layer model vendor"
            data-testid="layer-model-vendor"
            value={typeof node.params.modelVendor === 'string' ? node.params.modelVendor : ''}
            onChange={(e) => onParams({ ...node.params, modelVendor: e.target.value || undefined })}
          >
            <option value="">Programme view</option>
            <option value="RMS">RMS</option>
            <option value="AIR">AIR</option>
          </select>
        </label>
      )}
    </div>
  );
}
