import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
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
}: {
  node: GraphNodeSpec;
  contractId: string;
  layerNodeId: string;
  allProgrammes: readonly ProgrammeDeal[];
  onParams: (params: Params) => void;
}) {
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
