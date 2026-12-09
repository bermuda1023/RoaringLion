import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { apiUrl, fetchJson, postJson } from '../api/client';
import { SortableTh } from './SortableTh';
import type { SimSetDetail } from '../api/client';
import type { GraphNodeSpec, GraphSpec, NodeViewMetrics, NodeYeltSummary, ProgrammeDeal, ViewOfRisk } from '../types/contracts';
import { fmtInt, fmtMoneyM, fmtPct, fmtRatioPct } from '../utils/format';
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
}: {
  node: GraphNodeSpec;
  programmeId: string;
  saved: boolean;
  versionKey: string;
  onParams: (params: Params) => void;
}) {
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
  premium100,
}: {
  node: GraphNodeSpec;
  contractId: string;
  layerNodeId: string;
  allProgrammes: readonly ProgrammeDeal[];
  onParams: (params: Params) => void;
  modeledEl?: number;
  premium100?: number;
}) {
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
        }>
      >(`/api/contracts/${encodeURIComponent(contractId)}/layers`),
    enabled: Boolean(contractId),
    staleTime: 30_000,
  });
  const targetLayers = Array.isArray(targetLayersQ.data) ? targetLayersQ.data : [];

  const blendsQ = useQuery({
    queryKey: ['layerElBlends', contractId],
    queryFn: async () => {
      try {
        const res = await fetchJson<
          Array<{
            layerId: string;
            catModelWeight: number;
            histBurnWeight: number;
            paretoWeight: number;
            histBurnElM: number | null;
            paretoElM: number | null;
            paretoModel: string | null;
          }>
        >(`/api/programmes/${encodeURIComponent(contractId)}/el-blends`);
        return Array.isArray(res) ? res : [];
      } catch {
        return [];
      }
    },
    enabled: Boolean(contractId && layerNodeId),
    staleTime: 30_000,
  });

  const savedBlend = (blendsQ.data ?? []).find((b) => b.layerId === layerNodeId);
  const [catPct, setCatPct] = useState(100);
  const [burnPct, setBurnPct] = useState(0);
  const [paretoPct, setParetoPct] = useState(0);
  const [blendMsg, setBlendMsg] = useState<string | null>(null);

  useEffect(() => {
    if (savedBlend) {
      setCatPct(Math.round(savedBlend.catModelWeight * 100));
      setBurnPct(Math.round(savedBlend.histBurnWeight * 100));
      setParetoPct(Math.round(savedBlend.paretoWeight * 100));
    } else {
      setCatPct(100);
      setBurnPct(0);
      setParetoPct(0);
    }
    setBlendMsg(null);
  }, [contractId, layerNodeId, savedBlend?.catModelWeight, savedBlend?.histBurnWeight, savedBlend?.paretoWeight]);

  const saveBlendMut = useMutation({
    mutationFn: (weights: { cat: number; burn: number; pareto: number }) => {
      const existing = blendsQ.data ?? [];
      const others = existing.filter((b) => b.layerId !== layerNodeId);
      const next = [
        ...others,
        {
          layerId: layerNodeId,
          catModelWeight: weights.cat / 100,
          histBurnWeight: weights.burn / 100,
          paretoWeight: weights.pareto / 100,
          histBurnElM: savedBlend?.histBurnElM ?? null,
          paretoElM: savedBlend?.paretoElM ?? null,
          paretoModel: savedBlend?.paretoModel ?? null,
        },
      ];
      return fetchJson(`/api/programmes/${encodeURIComponent(contractId)}/el-blends`, {
        method: 'PUT',
        body: JSON.stringify({ blends: next }),
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['layerElBlends', contractId] });
      setBlendMsg('EL blend saved.');
    },
  });

  const wSum = Math.max(1, catPct + burnPct + paretoPct);
  const catElVal = modeledEl ?? 0;
  const burnElVal = savedBlend?.histBurnElM ?? 0;
  const paretoElVal = savedBlend?.paretoElM ?? 0;
  const blendedEl = (catPct * catElVal + burnPct * burnElVal + paretoPct * paretoElVal) / wSum;
  const blendedLr = premium100 && premium100 > 1e-6 ? blendedEl / premium100 : null;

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
              linkedLabel: chosen ? `${chosen.layerCode ? `${chosen.layerCode} · ` : ''}${chosen.label}` : '',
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
            <strong style={{ color: 'var(--accent-soft)' }}>EL Blending (Optional)</strong>
            <span style={{ fontSize: 10, color: 'var(--text-muted)' }}>Default 100% Cat</span>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 4 }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10, color: 'var(--text-muted)' }}>
              Cat %
              <input
                type="number"
                min={0}
                max={100}
                step={5}
                value={catPct}
                onChange={(e) => {
                  setCatPct(Math.max(0, Math.min(100, Number(e.target.value) || 0)));
                  setBlendMsg(null);
                }}
                style={{ width: '100%', textAlign: 'right', fontSize: 11 }}
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10, color: 'var(--text-muted)' }}>
              Burn %
              <input
                type="number"
                min={0}
                max={100}
                step={5}
                value={burnPct}
                onChange={(e) => {
                  setBurnPct(Math.max(0, Math.min(100, Number(e.target.value) || 0)));
                  setBlendMsg(null);
                }}
                style={{ width: '100%', textAlign: 'right', fontSize: 11 }}
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2, fontSize: 10, color: 'var(--text-muted)' }}>
              Pareto %
              <input
                type="number"
                min={0}
                max={100}
                step={5}
                value={paretoPct}
                onChange={(e) => {
                  setParetoPct(Math.max(0, Math.min(100, Number(e.target.value) || 0)));
                  setBlendMsg(null);
                }}
                style={{ width: '100%', textAlign: 'right', fontSize: 11 }}
              />
            </label>
          </div>
          <div style={{ fontSize: 10, color: 'var(--text-muted)' }}>
            Cat {fmtMoneyM(catElVal, 2)} · Burn {savedBlend?.histBurnElM != null ? fmtMoneyM(burnElVal, 2) : '—'} ·{' '}
            {savedBlend?.paretoModel || 'Pareto'} {savedBlend?.paretoElM != null ? fmtMoneyM(paretoElVal, 2) : '—'}
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span>
              Blended EL: <b style={{ color: 'var(--accent)' }}>{fmtMoneyM(blendedEl, 2)}</b>
              {blendedLr != null && <> · LR <b>{fmtRatioPct(blendedLr, 1)}</b></>}
            </span>
          </div>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              type="button"
              className="btn"
              style={{ fontSize: 10, padding: '3px 8px' }}
              disabled={saveBlendMut.isPending}
              onClick={() => saveBlendMut.mutate({ cat: catPct, burn: burnPct, pareto: paretoPct })}
            >
              {saveBlendMut.isPending ? 'Saving…' : 'Save Blend'}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              style={{ fontSize: 10, padding: '3px 8px' }}
              disabled={saveBlendMut.isPending}
              onClick={() => {
                setCatPct(100);
                setBurnPct(0);
                setParetoPct(0);
                saveBlendMut.mutate({ cat: 100, burn: 0, pareto: 0 });
              }}
            >
              100% Cat
            </button>
          </div>
          {blendMsg && <div style={{ fontSize: 10, color: 'var(--positive)' }}>{blendMsg}</div>}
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
  const contractId = typeof node.params.contractId === 'string' ? node.params.contractId : '';
  const layerNodeId = typeof node.params.layerNodeId === 'string' ? node.params.layerNodeId : '';
  const feeder = graph.edges
    .filter((edge) => edge.target === node.nodeId)
    .map((edge) => graph.nodes.find((item) => item.nodeId === edge.source))
    .find((item): item is GraphNodeSpec => Boolean(item));
  const isHedge = Boolean(adjusted?.pricing?.isHedge ?? unadjusted?.pricing?.isHedge);
  const pricing = adjusted?.pricing ?? unadjusted?.pricing;

  const fact = (metrics: NodeViewMetrics | undefined, label: string) => (
    <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
      {label}
      <div style={{ color: 'var(--text)' }}>
        {metrics
          ? `${isHedge ? 'Exp Rec' : 'EL'} ${fmtMoneyM(metrics.el, 2)} · ${isHedge ? 'Rec/Cost' : 'ELR'} ${fmtRatioPct(metrics.elr, 1)}`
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
          premium100={pricing?.premium}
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
          <Kv k="100% Prem" v={fmtMoneyM(pricing.premium, 2)} />
          <Kv k="Written" v={fmtPct((pricing.writtenLine ?? 0) * 100, 1)} />
          <Kv k="Signed" v={fmtPct((pricing.signedLine ?? 0) * 100, 1)} />
          <Kv k="Brokerage" v={fmtPct((pricing.brokeragePct ?? 0) * 100, 1)} />
          <Kv k="Our Prem" v={fmtMoneyM(pricing.ourPremium, 2)} />
          <Kv k="Exp Profit" v={fmtMoneyM(pricing.expectedProfit, 2)} tone={pricing.expectedProfit >= 0 ? 'pos' : 'neg'} />
        </div>
      )}

      {fact(adjusted, 'Adjusted')}
      {fact(unadjusted, 'Unadjusted')}
    </div>
  );
}
